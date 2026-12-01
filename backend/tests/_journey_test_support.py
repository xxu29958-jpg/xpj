"""Installed Web principals, committed fixtures and a loopback Edge browser session."""

from __future__ import annotations

import json
import socket
import subprocess
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from html import unescape
from pathlib import Path
from urllib.parse import urlencode, urljoin

import pytest
import uvicorn

from app.config import get_settings
from app.database import SessionLocal
from app.main import app
from app.middleware.csrf import CSRF_COOKIE_NAME
from app.models import Expense
from app.routes.web_auth import SESSION_COOKIE_NAME
from app.services.currency_binding_service import resolve_write_capability
from app.services.expense_accounting_time_service import refresh_legacy_expense_time
from app.services.ledger_calendar_service import current_calendar
from app.services.time_service import now_utc
from tests import _web_browser_test_support as browser_runtime
from tests._local_web_identity_support import _connect_local_session, _InstalledWeb, installed_web_setup
from tests._web_native_form_support import _hidden_fields

NEW = "/web/expenses/new"
ORIGIN = "http://127.0.0.1:8000"
DB_MARKS = [pytest.mark.real_db, pytest.mark.currency_binding_unbound]
FORM = 'document.querySelector("[data-manual-draft-scope]")'
EDITING = f'{FORM}?.dataset.manualDraftState === "editing"'


@pytest.fixture
def installed_web():
    yield from installed_web_setup()


def hidden(page) -> dict[str, str]:
    return {name: unescape(value) for name, value in _hidden_fields(page.text).items()}


@dataclass
class Journey:
    installed: _InstalledWeb
    token: str

    @property
    def ledger(self) -> str:
        return self.installed.shared_ledger_id

    def headers(self) -> dict[str, str]:
        cookies = [f"{SESSION_COOKIE_NAME}={self.token}"]
        csrf = self.installed.browser.cookies.get(CSRF_COOKIE_NAME)
        if csrf:
            cookies.append(f"{CSRF_COOKIE_NAME}={csrf}")
        return {"Cookie": "; ".join(cookies), "Origin": ORIGIN}

    def get(self, url: str, **params):
        response = self.installed.browser.get(url, params=params or None, headers=self.headers(), follow_redirects=False)
        assert response.status_code == 200, (url.split("?")[0], response.status_code)
        return response

    def post(self, url: str, data: dict[str, str], *, inline: bool = False):
        headers = self.headers()
        if inline:
            headers.update({"X-Ticketbox-Manual-Continue": "1", "Accept": "application/json"})
        return self.installed.browser.post(url, data=data, headers=headers, follow_redirects=False)

    def new_form(self, **params) -> dict[str, str]:
        page = self.get(NEW, ledger_id=self.ledger, **params)
        return {
            **hidden(page),
            "amount_major": "18.50",
            "currency_code": "CNY",
            "merchant": "茶馆",
            "category": "其他",
            "note": "",
            "funding_json": "[]",
        }


@pytest.fixture
def journey(installed_web: _InstalledWeb) -> Journey:
    return Journey(installed_web, _connect_local_session(installed_web))


def seed_pending(db, ledger: str, merchant: str, amount: int = 1200, version: int = 1) -> Expense:
    resolve_write_capability(db)
    now = now_utc().replace(microsecond=0)
    item = Expense(
        tenant_id=ledger,
        merchant=merchant,
        category="餐饮",
        amount_cents=amount,
        original_amount_minor=amount,
        original_currency_code="CNY",
        home_currency_code="CNY",
        fx_status="ready",
        source="拍照上传",
        raw_text="",
        status="pending",
        row_version=version,
        created_at=now,
        expense_time=now,
    )
    refresh_legacy_expense_time(db, item)
    db.add(item)
    db.flush()
    return item


@contextmanager
def _loopback_server(listener):
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline, "Web server did not start"
            time.sleep(0.02)
        yield
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive()


@dataclass
class BrowserPage:
    cdp: object
    page: object
    origin: str
    debug_port: int

    def goto(self, path: str) -> None:
        url = urljoin(self.origin, path)
        nav = self.page.request("Page.navigate", {"url": url})
        self.cdp._wait_for_document(self.page, nav, url.split("#")[0].split("?")[0])

    def js(self, expression: str):
        ev = self.page.request("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True})
        if "exceptionDetails" in ev:
            details = ev["exceptionDetails"]
            raise AssertionError(f"browser script failed at {details.get('lineNumber')}:{details.get('columnNumber')}")
        return ev["result"].get("value")

    def wait(self, expression: str):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            value = self.js(expression)
            if value:
                return value
            time.sleep(0.03)
        raise AssertionError(f"Browser condition timed out: {expression}")

    def script(self, body: str, *args):
        arguments = ", ".join(json.dumps(arg) for arg in args)
        return self.js(f"(async (...args) => {{ const f = {FORM}; const d = window.TicketboxManualDrafts; {body}\n}})({arguments})")

    def open_form(self, **params) -> None:
        self.goto(NEW + "?" + urlencode(params))
        self.wait(EDITING)

    def fill(self, name: str, value: str, event: str = "input") -> None:
        self.script(
            "const [name, value, type] = args; const el = f.elements.namedItem(name); "
            "el.value = value; el.dispatchEvent(new Event(type, {bubbles:true}));",
            name,
            value,
            event,
        )


@contextmanager
def _browser_process(origin: str, token: str, profile: Path):
    edge = browser_runtime._discover_database_browser()
    cdp = browser_runtime._edge_cdp()
    profile.mkdir()
    startup_log = profile / "browser-startup.log"
    with startup_log.open("wb") as output:
        proc = subprocess.Popen(
            [
                edge, "--headless=new", "--disable-background-networking", "--disable-gpu",
                "--no-first-run", "--remote-allow-origins=*", "--remote-debugging-port=0",
                f"--user-data-dir={profile}", "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=output,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    page = endpoint = None
    try:
        port, browser_path = cdp._wait_for_devtools(profile, proc, timeout=30.0)
        endpoint = f"ws://127.0.0.1:{port}{browser_path}"
        page = cdp._WebSocket(cdp._page_websocket(port))
        page.request("Page.enable")
        page.request("Page.setLifecycleEventsEnabled", {"enabled": True})
        cookie = page.request(
            "Network.setCookie",
            {"name": SESSION_COOKIE_NAME, "value": token, "url": origin, "path": "/", "secure": True, "httpOnly": True, "sameSite": "Strict"},
        )
        assert cookie["success"]
        yield BrowserPage(cdp, page, origin, port)
    except cdp._DevToolsTransportError as error:
        if page is None:
            with startup_log.open("rb") as output:
                output.seek(max(0, startup_log.stat().st_size - 4096))
                error.add_note(output.read().decode("utf-8", errors="replace"))
        raise
    finally:
        cdp._stop_edge(proc, page=page, browser_endpoint=endpoint)


@pytest.fixture
def browser_page(journey: Journey, tmp_path: Path, monkeypatch):
    with SessionLocal() as db:
        assert current_calendar(db, ledger_id=journey.ledger).timezone_name == "Asia/Shanghai"
        db.commit()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        host = f"127.0.0.1:{listener.getsockname()[1]}"
        with monkeypatch.context() as env:
            env.setenv("XPJ_EXTRA_LOOPBACK_HOSTS", host)
            get_settings.cache_clear()
            try:
                with _loopback_server(listener), _browser_process("http://" + host, journey.token, tmp_path / "edge") as page:
                    yield page
            finally:
                get_settings.cache_clear()
