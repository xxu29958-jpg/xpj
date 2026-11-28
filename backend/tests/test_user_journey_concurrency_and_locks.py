"""Adversarial concurrency, lock-handoff, and generation-binding tests for J1-J5."""

from __future__ import annotations

import asyncio
import html
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
import uvicorn
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.main import app
from app.middleware.csrf import CSRF_COOKIE_NAME
from app.models import AccountMovement, BackgroundTask, Expense, FinancialAccount, InstallationOwnerClaim
from app.routes.web_auth import PAIRING_ATTEMPT_COOKIE_NAME, SESSION_COOKIE_NAME, set_session_cookie
from app.services.currency_binding_service import resolve_write_capability
from app.services.expense_accounting_time_service import refresh_legacy_expense_time
from app.services.expense_service import _update as expense_update_module
from app.services.expense_service._ocr_facts import has_proven_no_diff_ocr_version_chain
from app.services.time_service import now_utc
from tests import _web_browser_test_support as browser_runtime
from tests._local_web_identity_support import (
    _connect_local_session,
    _InstalledWeb,
    _local_confirmation,
    installed_web_setup,
)
from tests._web_native_form_support import _hidden_fields

pytestmark = [pytest.mark.real_db, pytest.mark.currency_binding_unbound]


@pytest.fixture()
def installed_web() -> Iterator[_InstalledWeb]:
    yield from installed_web_setup()


def _unescaped_hidden(page_html: str) -> dict[str, str]:
    return {k: html.unescape(v) for k, v in _hidden_fields(page_html).items()}


def _seed_pending_expense(
    db: Session, *, ledger_id: str, merchant: str, amount_minor: int, row_version: int = 1, offset_seconds: int = 0
) -> Expense:
    ts = now_utc().replace(microsecond=0) - timedelta(seconds=offset_seconds)
    exp = Expense(
        tenant_id=ledger_id, merchant=merchant, category="餐饮" if amount_minor > 0 else "其他",
        amount_cents=amount_minor, original_amount_minor=amount_minor, original_currency_code="CNY",
        home_currency_code="CNY", fx_status="ready", source="拍照上传", raw_text="",
        status="pending", row_version=row_version, created_at=ts, expense_time=ts,
    )
    refresh_legacy_expense_time(db, exp)
    db.add(exp)
    db.flush()
    return exp


def test_j1_local_confirmation_rejects_rotated_claim_generation(installed_web: _InstalledWeb) -> None:
    preview, csrf_token, cookie_header = _local_confirmation(installed_web)
    hidden = _unescaped_hidden(preview.text)
    assert hidden.get("expected_claim_generation") == "1"

    with SessionLocal() as db:
        claim = db.scalar(select(InstallationOwnerClaim))
        assert claim is not None
        claim.generation += 1
        db.commit()

    origin_headers = {"Origin": "http://127.0.0.1:8000"}
    stale_post = installed_web.browser.post(
        "/web/auth/local",
        data={"csrf_token": csrf_token, "ledger_id": installed_web.shared_ledger_id, "next": "/web/pending",
              "expected_claim_generation": hidden["expected_claim_generation"]},
        headers={"Cookie": cookie_header, **origin_headers}, follow_redirects=False,
    )
    assert stale_post.status_code == 303 and "error=local_identity_target_changed" in stale_post.headers["location"]
    assert stale_post.cookies.get(SESSION_COOKIE_NAME) is None
    assert PAIRING_ATTEMPT_COOKIE_NAME in stale_post.headers.get("set-cookie", "")

    refreshed_preview, refreshed_csrf, refreshed_cookies = _local_confirmation(installed_web)
    assert 'name="expected_claim_generation" value="2"' in refreshed_preview.text
    for bad_extra in ({}, {"expected_claim_generation": "²"}):
        rejected = installed_web.browser.post(
            "/web/auth/local",
            data={"csrf_token": refreshed_csrf, "ledger_id": installed_web.shared_ledger_id, "next": "/web/pending", **bad_extra},
            headers={"Cookie": refreshed_cookies, **origin_headers}, follow_redirects=False,
        )
        assert rejected.status_code == 303 and "error=local_identity_target_changed" in rejected.headers["location"]
        assert rejected.cookies.get(SESSION_COOKIE_NAME) is None


def _submit_manual_continue_entry(
    browser,
    headers: dict[str, str],
    base_hidden: dict[str, str],
    overrides: dict[str, str],
):
    return browser.post(
        "/web/expenses/new",
        data={
            **base_hidden,
            "currency_code": "CNY",
            "merchant": "跨时区茶馆",
            "category": "餐饮",
            "note": "",
            "funding_json": "[]",
            "after_save": "continue",
            **overrides,
        },
        headers=headers,
    )


def test_j3_inline_continue_resets_full_accounting_time_projection_across_timezones(
    installed_web: _InstalledWeb,
) -> None:
    session_token = _connect_local_session(
        installed_web, ledger_id=installed_web.shared_ledger_id, next_url="/web/expenses/new"
    )
    session_cookie = f"{SESSION_COOKIE_NAME}={session_token}"
    new_page = installed_web.browser.get(
        f"/web/expenses/new?ledger_id={installed_web.shared_ledger_id}",
        headers={"Cookie": session_cookie},
    )
    assert new_page.status_code == 200
    hidden = _unescaped_hidden(new_page.text)
    csrf_seed = new_page.cookies.get(CSRF_COOKIE_NAME) or installed_web.browser.cookies.get(CSRF_COOKIE_NAME)
    headers = {
        "Cookie": f"{session_cookie}; {CSRF_COOKIE_NAME}={csrf_seed}",
        "Origin": "http://127.0.0.1:8000",
        "X-Ticketbox-Manual-Continue": "1",
    }
    first_resp = _submit_manual_continue_entry(
        installed_web.browser,
        headers,
        hidden,
        {
            "amount_major": "18.50",
            "spent_at": "2026-11-27T16:30:00",
            "time_precision": "instant",
            "user_local_date": "2026-11-27",
            "source_timezone": "UTC",
            "source_utc_offset_seconds": "0",
            "accounting_date": "2026-11-27",
        },
    )
    assert first_resp.status_code == 200, first_resp.text
    payload = first_resp.json()
    tf = payload["time_form"]
    assert (tf["source_timezone"], tf["source_utc_offset_seconds"], tf["accounting_date"]) == (
        "Asia/Shanghai",
        "28800",
        "",
    )
    before_second = now_utc()
    second_resp = _submit_manual_continue_entry(
        installed_web.browser,
        headers,
        hidden,
        {
            "client_ref": payload["next_client_ref"],
            "amount_major": "26.00",
            "spent_at": tf["wall_time"],
            "time_precision": tf["time_precision"],
            "calendar_revision": tf["calendar_revision"],
            "user_local_date": tf["user_local_date"],
            "source_timezone": tf["source_timezone"],
            "source_utc_offset_seconds": tf["source_utc_offset_seconds"],
            "accounting_date": tf["accounting_date"],
        },
    )
    assert second_resp.status_code == 200, second_resp.text
    with SessionLocal() as db:
        rows = list(
            db.scalars(
                select(Expense)
                .where(Expense.tenant_id == installed_web.shared_ledger_id)
                .order_by(Expense.id.asc())
            )
        )
        assert len(rows) == 2
        assert (rows[0].source_timezone, rows[0].source_utc_offset_seconds) == ("UTC", 0)
        assert (rows[1].source_timezone, rows[1].source_utc_offset_seconds) == ("Asia/Shanghai", 28800)
        assert abs((rows[1].expense_time - before_second).total_seconds()) < 30


def test_j2_filtered_confirmation_receipt_stops_when_filter_exhausted(
    installed_web: _InstalledWeb,
) -> None:
    session_token = _connect_local_session(
        installed_web, ledger_id=installed_web.shared_ledger_id, next_url="/web/pending"
    )
    session_cookie = f"{SESSION_COOKIE_NAME}={session_token}"
    with SessionLocal() as db:
        resolve_write_capability(db)
        ready_exp = _seed_pending_expense(db, ledger_id=installed_web.shared_ledger_id, merchant="就绪小票", amount_minor=1800)
        _seed_pending_expense(db, ledger_id=installed_web.shared_ledger_id, merchant="", amount_minor=0, offset_seconds=10)
        db.commit()
        ready_id = ready_exp.id

    edit_page = installed_web.browser.get(
        f"/web/expenses/{ready_id}/edit?ledger_id={installed_web.shared_ledger_id}&return_to=pending&return_filter=ready",
        headers={"Cookie": session_cookie},
    )
    csrf_seed = edit_page.cookies.get(CSRF_COOKIE_NAME) or installed_web.browser.cookies.get(CSRF_COOKIE_NAME)
    cookie_header = {"Cookie": f"{session_cookie}; {CSRF_COOKIE_NAME}={csrf_seed}"}
    hidden = _unescaped_hidden(edit_page.text)
    confirm = installed_web.browser.post(
        f"/web/expenses/{ready_id}/confirm",
        data={**hidden, "save_before_confirm": "0"},
        headers={**cookie_header, "Origin": "http://127.0.0.1:8000"},
        follow_redirects=False,
    )
    assert confirm.status_code == 303
    receipt = installed_web.browser.get(confirm.headers["location"], headers=cookie_header)
    assert receipt.status_code == 200
    assert "data-confirmation-next-link" not in receipt.text


def test_j2_full_page_batch_confirmation_skips_out_of_batch_and_stops_when_exhausted(
    installed_web: _InstalledWeb,
) -> None:
    session_token = _connect_local_session(
        installed_web, ledger_id=installed_web.shared_ledger_id, next_url="/web/pending"
    )
    session_cookie = f"{SESSION_COOKIE_NAME}={session_token}"
    with SessionLocal() as db:
        resolve_write_capability(db)
        prior_confirmed: list[Expense] = []
        for idx in range(49):
            item = _seed_pending_expense(
                db, ledger_id=installed_web.shared_ledger_id, merchant=f"已审-{idx + 1}", amount_minor=500 + idx, offset_seconds=idx
            )
            item.status = "confirmed"
            prior_confirmed.append(item)
        exp_50 = _seed_pending_expense(
            db, ledger_id=installed_web.shared_ledger_id, merchant="本批第50张", amount_minor=1100, offset_seconds=60
        )
        exp_x = _seed_pending_expense(
            db, ledger_id=installed_web.shared_ledger_id, merchant="批外插队单", amount_minor=2200, offset_seconds=70
        )
        exp_51 = _seed_pending_expense(
            db, ledger_id=installed_web.shared_ledger_id, merchant="本批第51张", amount_minor=3300, offset_seconds=80
        )
        db.commit()
        batch_id_list = [row.id for row in prior_confirmed] + [exp_50.id, exp_51.id]
        id_50, id_x, id_51 = exp_50.id, exp_x.id, exp_51.id

    assert len(batch_id_list) == 51
    batch_ids = ",".join(str(i) for i in batch_id_list)
    edit_50 = installed_web.browser.get(
        f"/web/expenses/{id_50}/edit?ledger_id={installed_web.shared_ledger_id}&return_to=pending&return_batch_ids={batch_ids}",
        headers={"Cookie": session_cookie},
    )
    assert "第 50 / 51 张" in edit_50.text
    hidden_50 = _unescaped_hidden(edit_50.text)
    assert hidden_50.get("return_batch_ids") == batch_ids
    csrf_seed = edit_50.cookies.get(CSRF_COOKIE_NAME) or installed_web.browser.cookies.get(CSRF_COOKIE_NAME)
    headers = {
        "Cookie": f"{session_cookie}; {CSRF_COOKIE_NAME}={csrf_seed}",
        "Origin": "http://127.0.0.1:8000",
    }
    conf_50 = installed_web.browser.post(
        f"/web/expenses/{id_50}/confirm", data={**hidden_50, "save_before_confirm": "0"},
        headers=headers, follow_redirects=False,
    )
    assert conf_50.status_code == 303
    frag_50 = installed_web.browser.get(f"{conf_50.headers['location']}&fragment=1", headers=headers)
    assert f"/web/expenses/{id_51}/edit" in frag_50.text
    rec_50 = installed_web.browser.get(conf_50.headers["location"], headers=headers)
    assert rec_50.status_code == 200
    assert "这张，记好了" in rec_50.text
    assert "本批第50张" in rec_50.text
    assert f"/web/expenses/{id_x}/edit" not in rec_50.text
    next_link_match = re.search(r'<a[^>]*href="([^"]+)"[^>]*data-confirmation-next-link', rec_50.text)
    assert next_link_match is not None
    next_href = html.unescape(next_link_match.group(1))
    assert f"/web/expenses/{id_51}/edit" in next_href

    edit_51 = installed_web.browser.get(next_href, headers=headers)
    assert "第 51 / 51 张" in edit_51.text
    hidden_51 = _unescaped_hidden(edit_51.text)
    assert hidden_51.get("return_batch_ids") == batch_ids
    conf_51 = installed_web.browser.post(
        f"/web/expenses/{id_51}/confirm",
        data={**hidden_51, "csrf_token": hidden_50["csrf_token"], "save_before_confirm": "0"},
        headers=headers, follow_redirects=False,
    )
    assert conf_51.status_code == 303
    rec_51 = installed_web.browser.get(conf_51.headers["location"], headers=headers)
    assert rec_51.status_code == 200
    assert "这张，记好了" in rec_51.text
    assert "本批第51张" in rec_51.text
    assert "33.00" in rec_51.text
    assert "data-confirmation-next-link" not in rec_51.text
    with SessionLocal() as db:
        row_50 = db.get(Expense, id_50)
        row_51 = db.get(Expense, id_51)
        row_x = db.get(Expense, id_x)
        assert row_50 is not None and row_50.status == "confirmed"
        assert row_51 is not None and row_51.status == "confirmed"
        assert row_x is not None and row_x.status == "pending"


def test_j3_cross_currency_funding_requires_explicit_account_amount_before_debit(
    installed_web: _InstalledWeb,
) -> None:
    session_token = _connect_local_session(
        installed_web, ledger_id=installed_web.shared_ledger_id, next_url="/web/expenses/new"
    )
    session_cookie = f"{SESSION_COOKIE_NAME}={session_token}"
    with SessionLocal() as db:
        resolve_write_capability(db)
        fund = FinancialAccount(
            tenant_id=installed_web.shared_ledger_id,
            owner_account_id=installed_web.installation_account_id,
            visibility="ledger",
            name="人民币卡",
            kind="bank",
            currency_code="CNY",
            balance_known=True,
            opening_date=date(2026, 1, 1),
            opening_source="期初",
        )
        db.add(fund)
        db.flush()
        db.add(
            AccountMovement(
                tenant_id=installed_web.shared_ledger_id,
                account_id=fund.id,
                event_public_id=fund.public_id,
                component_id="opening",
                kind="opening",
                amount_minor=50_000,
                home_amount_cents=50_000,
                home_currency_code="CNY",
                occurred_on=date(2026, 1, 1),
                note="期初",
                actor_account_id=installed_web.installation_account_id,
            )
        )
        db.commit()
        fund_id, fund_pub, fund_ver = fund.id, fund.public_id, fund.row_version

    page = installed_web.browser.get(
        f"/web/expenses/new?ledger_id={installed_web.shared_ledger_id}",
        headers={"Cookie": session_cookie},
    )
    csrf_seed = page.cookies.get(CSRF_COOKIE_NAME) or installed_web.browser.cookies.get(CSRF_COOKIE_NAME)
    hidden = _unescaped_hidden(page.text)
    unverified_cross_funding = json.dumps([{
        "component_id": "11111111-1111-4111-8111-111111111111",
        "account_public_id": fund_pub,
        "account_row_version": fund_ver,
        "expense_currency": "USD",
        "expense_amount": "12.00",
        "account_currency": "CNY",
        "account_amount": "",
    }])
    resp = installed_web.browser.post(
        "/web/expenses/new",
        data={
            **hidden,
            "amount_major": "12.00",
            "currency_code": "USD",
            "merchant": "跨境咖啡",
            "category": "餐饮",
            "spent_at": "2026-09-10T09:30",
            "note": "",
            "funding_json": unverified_cross_funding,
            "after_save": "continue",
        },
        headers={
            "Cookie": f"{session_cookie}; {CSRF_COOKIE_NAME}={csrf_seed}",
            "Origin": "http://127.0.0.1:8000",
            "X-Ticketbox-Manual-Continue": "1",
            "Accept": "application/json",
        },
    )
    assert resp.status_code == 422
    payload = resp.json()
    assert payload["draft_result"] == "rejected"
    assert "金额" in payload["error"]
    with SessionLocal() as db:
        expenses = db.scalars(select(Expense).where(Expense.tenant_id == installed_web.shared_ledger_id)).all()
        movements = db.scalars(select(AccountMovement).where(AccountMovement.account_id == fund_id)).all()
        assert expenses == []
        assert len(movements) == 1 and movements[0].kind == "opening"


def test_j5a_second_cas_rejects_concurrent_write_after_nodiff_chain_proof(
    installed_web: _InstalledWeb, monkeypatch: pytest.MonkeyPatch
) -> None:
    session_token = _connect_local_session(
        installed_web, ledger_id=installed_web.shared_ledger_id, next_url="/web/pending"
    )
    session_cookie = f"{SESSION_COOKIE_NAME}={session_token}"
    with SessionLocal() as db:
        resolve_write_capability(db)
        exp = _seed_pending_expense(
            db, ledger_id=installed_web.shared_ledger_id, merchant="原门店", amount_minor=2100, row_version=2
        )
        db.add(
            BackgroundTask(
                public_id="race-nodiff-task",
                tenant_id=installed_web.shared_ledger_id,
                task_type="expense_enrichment",
                status="completed",
                source_expense_id=exp.id,
                input_payload_json=json.dumps({"expected_row_version": 1}),
                result_summary_json=json.dumps({"outcome": "no_result", "row_version": 2}),
            )
        )
        db.commit()
        exp_id = exp.id

    edit_page = installed_web.browser.get(
        f"/web/expenses/{exp_id}/edit?ledger_id={installed_web.shared_ledger_id}&return_to=pending",
        headers={"Cookie": session_cookie},
    )
    csrf_seed = edit_page.cookies.get(CSRF_COOKIE_NAME) or installed_web.browser.cookies.get(CSRF_COOKIE_NAME)
    headers = {"Cookie": f"{session_cookie}; {CSRF_COOKIE_NAME}={csrf_seed}", "Origin": "http://127.0.0.1:8000"}
    hidden = _unescaped_hidden(edit_page.text)

    def _interleaved_chain_check(db, current, *, from_row_version: int, to_row_version: int) -> bool:
        proven = has_proven_no_diff_ocr_version_chain(
            db, current, from_row_version=from_row_version, to_row_version=to_row_version
        )
        if proven:
            with SessionLocal() as other_db:
                resolve_write_capability(other_db)
                other_row = other_db.get(Expense, exp_id)
                assert other_row is not None
                other_row.merchant = "并发人工改动"
                other_row.row_version = 3
                other_db.commit()
        return proven

    monkeypatch.setattr(expense_update_module, "has_proven_no_diff_ocr_version_chain", _interleaved_chain_check)
    conflict_resp = installed_web.browser.post(
        f"/web/expenses/{exp_id}/confirm",
        data={**hidden, "expected_row_version": "1", "save_before_confirm": "0"},
        headers=headers,
        follow_redirects=False,
    )
    assert conflict_resp.status_code == 409
    with SessionLocal() as db:
        latest = db.get(Expense, exp_id)
        assert latest is not None
        assert latest.status == "pending"
        assert latest.merchant == "并发人工改动"
        assert latest.row_version == 3


def test_j3_and_j5_js_guards_reject_unacknowledged_continue_and_stale_reconcile() -> None:
    node = shutil.which("node")
    assert node is not None
    static_dir = Path(__file__).resolve().parents[1] / "app" / "static" / "web"
    fixture = Path(__file__).resolve().parent / "fixtures" / "journey_js_invariants_probe.cjs"
    proc = subprocess.run(
        [
            node,
            str(fixture),
            str(static_dir / "manual-drafts.js"),
            str(static_dir / "manual-entry.js"),
            str(static_dir / "desktop" / "drawer.js"),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def _poll_tab_expr(cdp, ws, expression: str, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    last_ev = None
    while time.monotonic() < deadline:
        last_ev = cdp._evaluate_script(ws, expression)
        if isinstance(last_ev, dict) and last_ev.get("value") not in (None, False, ""):
            return last_ev["value"]
        time.sleep(0.03)
    diag = cdp._evaluate_script(
        ws,
        'JSON.stringify({href: location.href, ready: document.readyState, ackState: document.querySelector("[data-manual-result-surface]")?.dataset?.manualAckState, h1: document.querySelector("[data-manual-result-heading]")?.textContent})',
    )
    raise AssertionError(f"Timed out waiting for expression: {expression} | last_ev={last_ev} | diag={diag}")


def _run_two_tab_lock_probe(edge: str, cdp, profile: Path, port: int, ledger: str) -> dict[str, str]:
    profile.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        [
            edge, "--headless=new", "--disable-background-networking", "--disable-gpu",
            "--no-first-run", "--remote-allow-origins=*", "--remote-debugging-port=0",
            f"--user-data-dir={profile}", "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    tab1 = tab2 = None
    browser_ep = None
    try:
        dt_port, browser_path = cdp._wait_for_devtools(profile, proc)
        browser_ep = f"ws://127.0.0.1:{dt_port}{browser_path}"
        tab1_ws_url = cdp._page_websocket(dt_port)
        tab1_target_id = tab1_ws_url.rsplit("/", 1)[-1]
        tab1 = cdp._WebSocket(tab1_ws_url)
        tab1.request("Page.enable")
        tab1.request("Page.setLifecycleEventsEnabled", {"enabled": True})
        nav1 = tab1.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/__test_lock_handoff_session"})
        cdp._wait_for_document(tab1, nav1, f"http://127.0.0.1:{port}/web/expenses/new")
        _poll_tab_expr(cdp, tab1, 'document.querySelector("[data-manual-draft-scope]")?.dataset.manualDraftState === "editing"')
        shared_ref = _poll_tab_expr(
            cdp,
            tab1,
            '(() => { const m = document.querySelector("[name=merchant]"); m.value = "跨标签页手记"; m.dispatchEvent(new Event("input", {bubbles: true})); return document.querySelector("[name=client_ref]")?.value || ""; })()',
        )
        tab2_url = f"http://127.0.0.1:{port}/web/expenses/new?ledger_id={ledger}#manual-{shared_ref}"
        created = tab1.request("Target.createTarget", {"url": tab2_url})
        tab2 = cdp._WebSocket(f"ws://127.0.0.1:{dt_port}/devtools/page/{created['targetId']}")
        tab2.request("Page.enable")
        locked_state = _poll_tab_expr(
            cdp, tab2, 'document.querySelector("[data-manual-draft-scope]")?.dataset.manualDraftState === "locked" ? "locked" : ""'
        )
        tab2.request("Target.closeTarget", {"targetId": tab1_target_id})
        tab1.close()
        tab1 = None
        promoted_state = _poll_tab_expr(
            cdp, tab2, 'document.querySelector("[data-manual-draft-scope]")?.dataset.manualDraftState === "editing" ? "editing" : ""'
        )
        merchant_val = _poll_tab_expr(cdp, tab2, 'document.querySelector("[name=merchant]")?.value || ""')
        return {"lockedState": locked_state, "promotedState": promoted_state, "promotedMerchant": merchant_val}
    finally:
        if tab2 is not None:
            tab2.close()
        cdp._stop_edge(proc, page=tab1, browser_endpoint=browser_ep)


def test_j5c_real_edge_two_context_web_lock_automatic_handoff(
    installed_web: _InstalledWeb, tmp_path: Path
) -> None:
    session_token = _connect_local_session(
        installed_web, ledger_id=installed_web.shared_ledger_id, next_url="/web/expenses/new"
    )
    edge = browser_runtime._discover_database_browser()
    cdp = browser_runtime._edge_cdp()
    ledger = installed_web.shared_ledger_id

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        initial_path = f"/web/expenses/new?ledger_id={ledger}"

        @app.get("/__test_lock_handoff_session")
        def _test_lock_session():
            resp = Response(status_code=303, headers={"Location": initial_path})
            set_session_cookie(resp, session_token)
            return resp

        with patch("app.main.start_fx_rate_scheduler", return_value=None):
            server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
            thread = threading.Thread(target=lambda: server.run(sockets=[listener]), daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 10
                while not server.started and time.monotonic() < deadline:
                    time.sleep(0.02)
                parsed = _run_two_tab_lock_probe(edge, cdp, tmp_path / "edge-lock-handoff", port, ledger)
            finally:
                app.routes[:] = [r for r in app.routes if getattr(r, "path", "") != "/__test_lock_handoff_session"]
                server.should_exit = True
                thread.join(timeout=5)

    assert parsed == {
        "lockedState": "locked",
        "promotedState": "editing",
        "promotedMerchant": "跨标签页手记",
    }


def _probe_j4_clipboard_promises(edge: str, cdp, profile: Path, port: int) -> dict[str, object]:
    profile.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        [
            edge, "--headless=new", "--window-size=1440,900", "--disable-background-networking",
            "--disable-gpu", "--no-first-run", "--remote-allow-origins=*", "--remote-debugging-port=0",
            f"--user-data-dir={profile}", "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    page = browser_ep = None
    try:
        dt_port, browser_path = cdp._wait_for_devtools(profile, proc)
        browser_ep = f"ws://127.0.0.1:{dt_port}{browser_path}"
        page = cdp._WebSocket(cdp._page_websocket(dt_port))
        page.request("Page.enable")
        page.request("Page.setLifecycleEventsEnabled", {"enabled": True})
        nav = page.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/owner/pairing"})
        cdp._wait_for_document(page, nav, f"http://127.0.0.1:{port}/owner/pairing")
        cdp._evaluate_script(page, 'document.querySelector(\'form[action="/owner/pairing"] button[type="submit"]\').click()')
        _poll_tab_expr(cdp, page, 'Boolean(document.querySelector("[data-copy-pairing-code]"))')
        raw = _poll_tab_expr(
            cdp,
            page,
            """
            (() => {
              if (!window.__j4ClipProbeStarted) {
                window.__j4ClipProbeStarted = true;
                (async () => {
                  const btn = document.querySelector("[data-copy-pairing-code]");
                  const urlBtn = document.querySelector("[data-copy-server-url]");
                  const code = document.querySelector("[data-pairing-code]").textContent.trim();
                  let settle, store = "";
                  Object.defineProperty(navigator.clipboard, "writeText", {
                    configurable: true,
                    value: txt => new Promise((res, rej) => { settle = { res, rej, txt }; }),
                  });
                  btn.click();
                  const firstPendingLabel = btn.textContent.trim();
                  store = String(settle.txt);
                  settle.res();
                  await new Promise(r => setTimeout(r, 20));
                  const firstCopiedLabel = btn.textContent.trim();

                  urlBtn.click();
                  const codeResetOnUrlClick = btn.textContent.trim();
                  const urlPendingLabel = urlBtn.textContent.trim();
                  store = String(settle.txt);
                  settle.res();
                  await new Promise(r => setTimeout(r, 20));
                  const urlCopiedLabel = urlBtn.textContent.trim();

                  btn.click();
                  const reclickPendingLabel = btn.textContent.trim();
                  const urlResetOnReclick = urlBtn.textContent.trim();
                  const storeDuringPendingReclick = store;
                  settle.rej(new Error("ClipboardDenied"));
                  await new Promise(r => setTimeout(r, 20));
                  const rejectedLabel = btn.textContent.trim();

                  btn.click();
                  const retryPendingLabel = btn.textContent.trim();
                  store = String(settle.txt);
                  settle.res();
                  await new Promise(r => setTimeout(r, 20));
                  window.__j4ClipProbeDone = JSON.stringify({
                    firstPendingLabel,
                    firstCopiedLabel,
                    codeResetOnUrlClick,
                    urlPendingLabel,
                    urlCopiedLabel,
                    reclickPendingLabel,
                    urlResetOnReclick,
                    storeDuringPendingReclick,
                    rejectedLabel,
                    retryPendingLabel,
                    fulfilledLabel: btn.textContent.trim(),
                    fulfilledMatchesCode: store.trim() === code && /^\\d{8}$/.test(code),
                  });
                })();
              }
              return window.__j4ClipProbeDone || "";
            })()
            """,
        )
        return json.loads(raw)
    finally:
        cdp._stop_edge(proc, page=page, browser_endpoint=browser_ep)


def test_j4_real_edge_copy_button_handles_rejected_and_fulfilled_clipboard_promises(
    installed_web: _InstalledWeb, tmp_path: Path
) -> None:
    edge = browser_runtime._discover_database_browser()
    cdp = browser_runtime._edge_cdp()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        with (
            patch.dict(os.environ, {"XPJ_EXTRA_LOOPBACK_HOSTS": f"127.0.0.1:{port}"}),
            patch("app.main.start_fx_rate_scheduler", return_value=None),
            patch("app.routes.owner_console._pairing.configured_mobile_endpoint_url", return_value="https://ticketbox.example.test"),
        ):
            server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
            thread = threading.Thread(target=lambda: server.run(sockets=[listener]), daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 10
                while not server.started and time.monotonic() < deadline:
                    time.sleep(0.02)
                result = _probe_j4_clipboard_promises(edge, cdp, tmp_path / "edge-j4-clip", port)
            finally:
                server.should_exit = True
                thread.join(timeout=5)
    assert result == {
        "firstPendingLabel": "正在复制…",
        "firstCopiedLabel": "已复制",
        "codeResetOnUrlClick": "复制连接码",
        "urlPendingLabel": "正在复制…",
        "urlCopiedLabel": "已复制",
        "reclickPendingLabel": "正在复制…",
        "urlResetOnReclick": "复制地址",
        "storeDuringPendingReclick": "https://ticketbox.example.test",
        "rejectedLabel": "请手动复制",
        "retryPendingLabel": "正在复制…",
        "fulfilledLabel": "已复制",
        "fulfilledMatchesCode": True,
    }


def _correct_confirmed_category(
    expense_id: int,
    tenant_id: str,
    actor_id: int,
    category: str,
    choice: str,
    idem_key: str,
) -> int:
    from app.schemas import ExpenseCorrectionRequest
    from app.services.expense_correction_service import correct_expense

    with SessionLocal() as writer_db:
        current = writer_db.get(Expense, expense_id)
        assert current is not None
        updated, _ = correct_expense(
            writer_db,
            expense_id=expense_id,
            tenant_id=tenant_id,
            payload=ExpenseCorrectionRequest(
                expected_row_version=current.row_version,
                reason=f"并发更正-{idem_key}",
                category=category,
                category_choice=choice,
            ),
            actor_account_id=actor_id,
            actor_device_id=None,
            idempotency_key=idem_key,
        )
        return int(updated.row_version)


def _assert_api_mid_read_concurrent_correction(
    installed_web: _InstalledWeb, monkeypatch: pytest.MonkeyPatch, exp_id: int
) -> None:
    from app.models import LedgerLearningEvent
    from app.services import expense_response_service
    from app.services.expense_service._query import list_confirmed
    from app.services.learning_service import cleanup_expired_learning_events
    from app.services.time_service import now_utc

    tid = installed_web.shared_ledger_id
    actor_id = installed_web.installation_account_id
    orig_fn = expense_response_service.expense_one_off_categories_by_id
    fired = {"step1": False, "step2": False}

    def _interleave_one_off_corr(db: Session, *, tenant_id: str, expenses):
        rows = list(expenses)
        if not fired["step1"] and any(r.id == exp_id for r in rows):
            fired["step1"] = True
            _correct_confirmed_category(exp_id, tid, actor_id, "交通", "one_off", "r15-race-1")
        return orig_fn(db, tenant_id=tenant_id, expenses=rows)

    monkeypatch.setattr(expense_response_service, "expense_one_off_categories_by_id", _interleave_one_off_corr)
    with SessionLocal() as reader_db:
        items_stale, _ = list_confirmed(reader_db, tenant_id=tid)
    stale_root = next(it.root for it in items_stale if it.root.id == exp_id)
    assert fired["step1"] is True
    assert stale_root.row_version == 1
    assert stale_root.category == "商务招待"
    assert stale_root.category_one_off is True

    monkeypatch.setattr(expense_response_service, "expense_one_off_categories_by_id", orig_fn)
    with SessionLocal() as fresh_db:
        items_v2, _ = list_confirmed(fresh_db, tenant_id=tid)
    v2_root = next(it.root for it in items_v2 if it.root.id == exp_id)
    assert v2_root.row_version == 2
    assert v2_root.category == "交通"
    assert v2_root.category_one_off is True

    # Also interleave v2 ("交通" / one_off) -> v3 ("餐饮" / manual) + prune v1/v2 before reader queries events.
    def _interleave_manual_and_prune(db: Session, *, tenant_id: str, expenses):
        rows = list(expenses)
        if not fired["step2"] and any(r.id == exp_id for r in rows):
            fired["step2"] = True
            _correct_confirmed_category(exp_id, tid, actor_id, "餐饮", "manual", "r15-race-2")
            with SessionLocal() as maint_db:
                past = now_utc() - timedelta(days=200)
                for ev in maint_db.scalars(
                    select(LedgerLearningEvent).where(LedgerLearningEvent.subject_id == exp_id)
                ):
                    if json.loads(ev.after_payload).get("_category_intent") == "one_off":
                        ev.created_at = past
                maint_db.commit()
                assert cleanup_expired_learning_events(maint_db, tenant_id=tid, batch_size=10) == 2
        return orig_fn(db, tenant_id=tenant_id, expenses=rows)

    monkeypatch.setattr(expense_response_service, "expense_one_off_categories_by_id", _interleave_manual_and_prune)
    with SessionLocal() as reader_db2:
        items_stale2, _ = list_confirmed(reader_db2, tenant_id=tid)
    stale_root2 = next(it.root for it in items_stale2 if it.root.id == exp_id)
    assert fired["step2"] is True
    assert stale_root2.row_version == 2
    assert stale_root2.category == "交通"
    assert stale_root2.category_one_off is True

    monkeypatch.setattr(expense_response_service, "expense_one_off_categories_by_id", orig_fn)
    with SessionLocal() as fresh_db2:
        items_v3, _ = list_confirmed(fresh_db2, tenant_id=tid)
    v3_root = next(it.root for it in items_v3 if it.root.id == exp_id)
    assert v3_root.row_version == 3
    assert v3_root.category == "餐饮"
    assert v3_root.category_one_off is False


def _assert_web_concurrent_recent_merchants_reads(
    installed_web: _InstalledWeb, headers: dict[str, str], exp_id: int
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from app.services.expense_service._query import list_recent_merchants

    tid = installed_web.shared_ledger_id
    actor_id = installed_web.installation_account_id
    stop = threading.Event()

    def _writer() -> None:
        try:
            for idx in range(16):
                cat = "交通" if idx % 2 == 0 else "商务招待"
                _correct_confirmed_category(exp_id, tid, actor_id, cat, "one_off", f"r15-web-loop-{idx}")
        finally:
            stop.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(_writer)
        reads = 0
        while not stop.is_set() or reads < 8:
            with SessionLocal() as read_db:
                snap = {row["merchant"]: row["category"] for row in list_recent_merchants(read_db, tid)}
            assert snap.get("并发切换店") == ""
            page = installed_web.browser.get(f"/web/expenses/new?ledger_id={tid}", headers=headers)
            assert page.status_code == 200
            assert 'data-recent-merchant="并发切换店" data-recent-category=""' in page.text
            reads += 1
        fut.result(timeout=10)


def test_j3_concurrent_correction_between_reads_preserves_one_off_consistency(
    installed_web: _InstalledWeb, monkeypatch: pytest.MonkeyPatch
) -> None:
    tid = installed_web.shared_ledger_id
    session_token = _connect_local_session(installed_web, ledger_id=tid, next_url="/web/expenses/new")
    session_cookie = f"{SESSION_COOKIE_NAME}={session_token}"
    page = installed_web.browser.get(f"/web/expenses/new?ledger_id={tid}", headers={"Cookie": session_cookie})
    csrf_seed = page.cookies.get(CSRF_COOKIE_NAME) or installed_web.browser.cookies.get(CSRF_COOKIE_NAME)
    headers = {
        "Cookie": f"{session_cookie}; {CSRF_COOKIE_NAME}={csrf_seed}",
        "Origin": "http://127.0.0.1:8000",
        "X-Ticketbox-Manual-Continue": "1",
        "Accept": "application/json",
    }
    hidden = _unescaped_hidden(page.text)
    r_api = installed_web.browser.post(
        "/web/expenses/new",
        data={
            **hidden,
            "client_ref": "a1" * 16,
            "amount_major": "36.00",
            "currency_code": "CNY",
            "merchant": "并发独次店",
            "category": "商务招待",
            "category_choice": "one_off",
            "spent_at": "2026-09-10T09:00",
            "note": "",
            "after_save": "continue",
        },
        headers=headers,
    )
    assert r_api.status_code == 200
    r_web = installed_web.browser.post(
        "/web/expenses/new",
        data={
            **hidden,
            "client_ref": r_api.json()["next_client_ref"],
            "amount_major": "42.00",
            "currency_code": "CNY",
            "merchant": "并发切换店",
            "category": "商务招待",
            "category_choice": "one_off",
            "spent_at": "2026-09-10T09:05",
            "note": "",
            "after_save": "continue",
        },
        headers=headers,
    )
    assert r_web.status_code == 200
    with SessionLocal() as db:
        api_exp = db.scalar(select(Expense).where(Expense.tenant_id == tid, Expense.merchant == "并发独次店"))
        web_exp = db.scalar(select(Expense).where(Expense.tenant_id == tid, Expense.merchant == "并发切换店"))
        assert api_exp is not None and web_exp is not None
        api_exp_id, web_exp_id = api_exp.id, web_exp.id

    _assert_api_mid_read_concurrent_correction(installed_web, monkeypatch, api_exp_id)
    _assert_web_concurrent_recent_merchants_reads(
        installed_web, {"Cookie": f"{session_cookie}; {CSRF_COOKIE_NAME}={csrf_seed}"}, web_exp_id
    )


def _seed_two_cny_accounts(db: Session, *, ledger_id: str, owner_account_id: int) -> tuple[str, str]:
    resolve_write_capability(db)
    acct_a = FinancialAccount(
        tenant_id=ledger_id, owner_account_id=owner_account_id, visibility="ledger",
        name="招商储蓄卡", kind="bank", currency_code="CNY", balance_known=True,
        opening_date=date(2026, 1, 1), opening_source="期初核对",
    )
    acct_b = FinancialAccount(
        tenant_id=ledger_id, owner_account_id=owner_account_id, visibility="ledger",
        name="工商储蓄卡", kind="bank", currency_code="CNY", balance_known=True,
        opening_date=date(2026, 1, 1), opening_source="期初核对",
    )
    db.add_all([acct_a, acct_b])
    db.flush()
    for acc in (acct_a, acct_b):
        db.add(AccountMovement(
            tenant_id=ledger_id, account_id=acc.id, event_public_id=acc.public_id,
            component_id="opening", kind="opening", amount_minor=100_000,
            home_amount_cents=100_000, home_currency_code="CNY", occurred_on=date(2026, 1, 1),
            note="期初余额", actor_account_id=owner_account_id,
        ))
    db.commit()
    return acct_a.public_id, acct_b.public_id


def _submit_real_lost_reply_in_edge(
    cdp, page, *, port: int, ledger: str, amount: str, merchant: str, acct_pub_id: str = ""
) -> str:
    nav = page.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/web/expenses/new?ledger_id={ledger}"})
    cdp._wait_for_document(page, nav, f"http://127.0.0.1:{port}/web/expenses/new")
    _poll_tab_expr(cdp, page, 'document.querySelector("[data-manual-draft-scope]")?.dataset.manualDraftState === "editing"')
    submit_js = f"""
    (() => {{
      window.__lostReplyRef = "";
      const f = document.querySelector("[data-manual-draft-scope]");
      const ref = f.elements.namedItem("client_ref").value;
      const setField = (n, v) => {{
        const el = f.elements.namedItem(n);
        el.value = v;
        el.dispatchEvent(new Event("input", {{ bubbles: true }}));
      }};
      setField("amount_major", {json.dumps(amount)});
      setField("merchant", {json.dumps(merchant)});
      setField("category", "餐饮");
      const acctId = {json.dumps(acct_pub_id)};
      if (acctId) {{
        document.querySelector("[data-funding-add]").click();
        const sel = document.querySelector("[data-funding-rows] select");
        sel.value = acctId;
        sel.dispatchEvent(new Event("change", {{ bubbles: true }}));
      }}
      f.addEventListener("submit", async ev => {{
        ev.preventDefault();
        const resp = await fetch(f.action, {{ method: "POST", body: new FormData(f), redirect: "manual" }});
        if (resp.type !== "opaqueredirect" && !resp.ok) throw new Error("unexpected_status");
        window.__lostReplyRef = ref;
      }}, {{ once: true }});
      f.requestSubmit();
      return "started";
    }})()
    """
    assert _poll_tab_expr(cdp, page, submit_js) == "started"
    return str(_poll_tab_expr(cdp, page, "window.__lostReplyRef || ''"))


def _snapshot_result_surface_js(ref_acct: str, required_heading: str) -> str:
    return f"""(() => {{
      const r = window.TicketboxManualDrafts?.read({json.dumps(ref_acct)});
      const h1 = document.querySelector("[data-manual-result-heading]")?.textContent || "";
      if (!r || h1 !== {json.dumps(required_heading)}) return "";
      const mark = document.querySelector("[data-manual-result-mark]");
      const notice = document.querySelector("[data-manual-result-conflict-notice]");
      const caption = document.querySelector("[data-manual-result-receipt-caption]");
      const retry = document.querySelector("[data-manual-result-retry]");
      const btn = document.querySelector("[data-manual-result-primary-action]");
      const topbar = document.querySelector(".product-topbar a.product-button");
      const topLabel = topbar?.querySelector("[data-task-return-label]")?.textContent.trim() || "";
      const ackSt = document.querySelector("[data-manual-draft-ack-status]");
      const detail = document.querySelector("a.product-entry");
      const draftSuffix = "#manual-" + {json.dumps(ref_acct)};
      return JSON.stringify({{
        pathname: location.pathname,
        phase: r.phase,
        serverResult: r.serverResult || "",
        acct: JSON.parse(r.values.funding_json)[0].account_public_id,
        heading: h1,
        markHidden: Boolean(mark && mark.hidden),
        noticeVisible: Boolean(notice && !notice.hidden),
        captionVisible: Boolean(caption && !caption.hidden),
        retryVisible: Boolean(retry && !retry.hidden && retry.textContent.trim() === "重试核实"),
        firstReceiptShown: Boolean(document.querySelector(".money-value")?.textContent.includes("15.50")),
        detailLinkVisible: Boolean(detail && detail.getAttribute("href")?.includes("/web/expenses/")),
        ackStatusHidden: Boolean(ackSt && ackSt.hidden && !ackSt.textContent.includes("账单已保存")),
        primaryText: btn ? btn.textContent.trim() : "",
        primaryToDraft: Boolean(btn && btn.href.endsWith(draftSuffix)),
        topbarText: topLabel,
        topbarToDraft: Boolean(topbar && topbar.href.endsWith(draftSuffix))
      }});
    }})()"""


def _verify_503_lock_wait_and_retry_journey(
    cdp,
    page,
    *,
    dt_port: int,
    port: int,
    ledger: str,
    ref_acct: str,
    orig_raw: str,
    stale_a_href: str,
    swap_js: str,
    fail_verify_state: dict[str, object],
) -> dict[str, object]:
    _poll_tab_expr(cdp, page, f"localStorage.setItem(window.TicketboxManualDrafts.key({json.dumps(ref_acct)}), {json.dumps(orig_raw)}); 'restored'")
    _poll_tab_expr(cdp, page, swap_js)
    fail_verify_state["503_for_b"] = True
    fail_verify_state["hold_b_verify"] = False
    fail_verify_state["in_flight_b"] = False
    fail_verify_state["b_503_hits"] = 0
    holder = holder_target_id = None
    try:
        # 1) Open real production editor in Tab 1 holding the exclusive Web Lock on ref_acct:
        holder_url = f"http://127.0.0.1:{port}/web/expenses/new?ledger_id={ledger}#manual-{ref_acct}"
        created = page.request("Target.createTarget", {"url": holder_url})
        holder_target_id = created["targetId"]
        holder = cdp._WebSocket(f"ws://127.0.0.1:{dt_port}/devtools/page/{holder_target_id}")
        holder.request("Page.enable")
        _poll_tab_expr(
            cdp, holder,
            'document.querySelector("[data-manual-draft-scope]")?.dataset.manualDraftState === "submitted" && '
            'document.querySelector("[data-manual-draft-scope]")?.dataset.manualReconciling !== "1"',
        )
        # Reconcile on holder hit 1x 503; reset counter before Tab 2 navigates to stale_a_href:
        fail_verify_state["hold_b_verify"] = False
        time.sleep(0.05)
        fail_verify_state["b_503_hits"] = 0
        fail_verify_state["in_flight_b"] = False
        fail_verify_state["hold_b_verify"] = True

        # 2) Navigate Tab 2 (`page`) to stale_a_href WHILE Tab 1 (`holder`) holds the Web Lock!
        nav_503 = page.request("Page.navigate", {"url": stale_a_href})
        cdp._wait_for_document(page, nav_503, f"http://127.0.0.1:{port}/web/expenses/new/result")
        while_lock_held = json.loads(_poll_tab_expr(cdp, page, _snapshot_result_surface_js(ref_acct, "正在核实当前草稿保存结果")))
        while_lock_held["bHitsDuringLock"] = int(fail_verify_state["b_503_hits"])

        # 3) Close Tab 1 -> Tab 2 acquires lock and sends secondary fetch (held in-flight by server):
        page.request("Target.closeTarget", {"targetId": holder_target_id})
        holder.close()
        holder = holder_target_id = None
        wait_deadline = time.monotonic() + 5.0
        while not fail_verify_state["in_flight_b"] and time.monotonic() < wait_deadline:
            time.sleep(0.02)
        assert fail_verify_state["in_flight_b"] is True, "Secondary verification request never entered server!"
        while_fetch_in_flight = json.loads(_poll_tab_expr(cdp, page, _snapshot_result_surface_js(ref_acct, "正在核实当前草稿保存结果")))

        # 4) Release in-flight request -> returns first HTTP 503:
        fail_verify_state["hold_b_verify"] = False
        after_first_503 = json.loads(_poll_tab_expr(cdp, page, _snapshot_result_surface_js(ref_acct, "当前草稿尚未核实保存结果")))

        # 5) Persistent 503: click [data-manual-result-retry] while 503 is STILL active!
        hits_before_retry = int(fail_verify_state["b_503_hits"])
        cdp._evaluate_script(page, 'document.querySelector("[data-manual-result-retry]").click(); "clicked"')
        wait_deadline = time.monotonic() + 5.0
        while int(fail_verify_state["b_503_hits"]) <= hits_before_retry and time.monotonic() < wait_deadline:
            time.sleep(0.02)
        assert int(fail_verify_state["b_503_hits"]) == hits_before_retry + 1
        after_persistent_503_retry = json.loads(
            _poll_tab_expr(cdp, page, _snapshot_result_surface_js(ref_acct, "当前草稿尚未核实保存结果"))
        )

        # 6) Clear 503 fault and click [data-manual-result-retry] again -> resolves terminal conflict in-place!
        fail_verify_state["503_for_b"] = False
        cdp._evaluate_script(page, 'document.querySelector("[data-manual-result-retry]").click(); "clicked"')
        after_recovered_retry = json.loads(
            _poll_tab_expr(cdp, page, _snapshot_result_surface_js(ref_acct, "这份草稿与已保存回执不一致，尚未保存"))
        )
        return {
            "whileLockHeld": while_lock_held,
            "whileFetchInFlight": while_fetch_in_flight,
            "afterFirst503": after_first_503,
            "afterPersistent503Retry": after_persistent_503_retry,
            "afterRecoveredRetry": after_recovered_retry,
        }
    finally:
        fail_verify_state["hold_b_verify"] = False
        fail_verify_state["503_for_b"] = False
        if holder is not None:
            holder.close()
        if holder_target_id is not None:
            page.request("Target.closeTarget", {"targetId": holder_target_id})


def _verify_stale_conflict_and_unproven_controls(
    cdp,
    page,
    *,
    dt_port: int,
    port: int,
    ledger: str,
    ref_acct: str,
    orig_raw: str,
    stale_a_href: str,
    swap_js: str,
    fail_verify_state: dict[str, object],
) -> dict[str, object]:
    # R19-B2 + R19-N1 + R19-EG1 ("旧冲突→当前匹配"): URL carries Account B (SSR conflict), in-lock holds Account A!
    _poll_tab_expr(cdp, page, swap_js)
    stale_b_href = str(_poll_tab_expr(
        cdp, page,
        f"""(() => {{
          const rec = window.TicketboxManualDrafts.read({json.dumps(ref_acct)});
          const u = new URL("/web/expenses/new/result", location.origin);
          u.searchParams.set("ledger_id", {json.dumps(ledger)});
          u.searchParams.set("client_ref", {json.dumps(ref_acct)});
          u.searchParams.set("draft_scope", JSON.stringify(rec.scope));
          u.searchParams.set("draft_values", JSON.stringify(rec.values));
          return u.href;
        }})()""",
    ))
    _poll_tab_expr(cdp, page, f"localStorage.setItem(window.TicketboxManualDrafts.key({json.dumps(ref_acct)}), {json.dumps(orig_raw)}); 'restored'")
    nav_b2a = page.request("Page.navigate", {"url": stale_b_href})
    cdp._wait_for_document(page, nav_b2a, f"http://127.0.0.1:{port}/web/expenses/new/result")
    stale_conflict_to_matched = json.loads(_poll_tab_expr(
        cdp, page,
        f"""(() => {{
          const r = window.TicketboxManualDrafts?.read({json.dumps(ref_acct)});
          const h1 = document.querySelector("[data-manual-result-heading]")?.textContent || "";
          if (r !== null || h1 !== "这笔记录，已保存") return "";
          const notice = document.querySelector("[data-manual-result-conflict-notice]");
          const mark = document.querySelector("[data-manual-result-mark]");
          const btn = document.querySelector("[data-manual-result-primary-action]");
          const topbar = document.querySelector(".product-topbar a.product-button");
          const topLabel = topbar?.querySelector("[data-task-return-label]")?.textContent.trim() || "";
          const expectedEnd = "/web/confirmed?ledger_id=" + {json.dumps(ledger)};
          return JSON.stringify({{
            draftCleared: r === null,
            heading: h1,
            markVisible: Boolean(mark && !mark.hidden),
            noticeHidden: Boolean(notice && notice.hidden),
            firstReceiptShown: Boolean(document.querySelector(".money-value")?.textContent.includes("15.50")),
            primaryText: btn ? btn.textContent.trim() : "",
            primaryToConfirmed: Boolean(btn && btn.href.endsWith(expectedEnd)),
            topbarText: topLabel,
            topbarToConfirmed: Boolean(topbar && topbar.href.endsWith(expectedEnd))
          }});
        }})()""",
    ))

    journey_503 = _verify_503_lock_wait_and_retry_journey(
        cdp, page, dt_port=dt_port, port=port, ledger=ledger, ref_acct=ref_acct,
        orig_raw=orig_raw, stale_a_href=stale_a_href, swap_js=swap_js, fail_verify_state=fail_verify_state,
    )

    away = page.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/web/confirmed?ledger_id={ledger}"})
    cdp._wait_for_document(page, away, f"http://127.0.0.1:{port}/web/confirmed")
    _poll_tab_expr(cdp, page, swap_js)
    inj = page.request(
        "Page.addScriptToEvaluateOnNewDocument",
        {"source": "const _f = window.fetch; window.fetch = (u, o) => String(u).includes('/new/result') ? Promise.reject(new TypeError('net_down')) : _f(u, o);"},
    )
    script_id = inj["identifier"]
    try:
        nav_net = page.request("Page.navigate", {"url": stale_a_href})
        cdp._wait_for_document(page, nav_net, f"http://127.0.0.1:{port}/web/expenses/new/result")
        stale_matched_to_net_err = json.loads(
            _poll_tab_expr(cdp, page, _snapshot_result_surface_js(ref_acct, "当前草稿尚未核实保存结果"))
        )
    finally:
        page.request("Page.removeScriptToEvaluateOnNewDocument", {"identifier": script_id})

    away2 = page.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/web/confirmed?ledger_id={ledger}"})
    cdp._wait_for_document(page, away2, f"http://127.0.0.1:{port}/web/confirmed")
    r21_edges = _verify_empty_and_foreign_result_edges(
        cdp, page, dt_port=dt_port, port=port, ledger=ledger,
        ref_acct=ref_acct, orig_raw=orig_raw, stale_b_href=stale_b_href,
        fail_verify_state=fail_verify_state,
    )
    return {
        "staleConflictToMatched": stale_conflict_to_matched,
        "staleMatched503Journey": journey_503,
        "staleMatchedToNetErr": stale_matched_to_net_err,
        **r21_edges,
    }


def _verify_concurrent_retire_503_retry_in_edge(
    cdp,
    page,
    *,
    dt_port: int,
    port: int,
    ledger: str,
    ref_acct: str,
    orig_raw: str,
    stale_b_href: str,
    fail_verify_state: dict[str, object],
) -> dict[str, object]:
    draft_key = f"ticketbox:manual-draft:v1:{ref_acct}"
    _poll_tab_expr(cdp, page, f"localStorage.setItem({json.dumps(draft_key)}, {json.dumps(orig_raw)}); 'seeded_a'")
    holder_url = f"http://127.0.0.1:{port}/web/confirmed?ledger_id={ledger}"
    created = page.request("Target.createTarget", {"url": holder_url})
    holder_id = created["targetId"]
    holder = cdp._WebSocket(f"ws://127.0.0.1:{dt_port}/devtools/page/{holder_id}")
    fail_verify_state["503_for_a"] = True
    fail_verify_state["a_verify_hits"] = 0
    try:
        holder.request("Page.enable")
        _poll_tab_expr(cdp, holder, 'location.pathname === "/web/confirmed"')
        cdp._evaluate_script(
            holder,
            f"""navigator.locks.request({json.dumps(draft_key)}, () => new Promise(r => {{
              window.__retireAndRelease = () => {{ localStorage.removeItem({json.dumps(draft_key)}); r(); }};
              window.__holderReady = true;
            }})); "req" """,
        )
        _poll_tab_expr(cdp, holder, "window.__holderReady === true")
        nav_b = page.request("Page.navigate", {"url": stale_b_href})
        cdp._wait_for_document(page, nav_b, f"http://127.0.0.1:{port}/web/expenses/new/result")
        _poll_tab_expr(cdp, page, 'document.querySelector("[data-manual-result-heading]")?.textContent === "正在核实当前草稿保存结果"')
        q_deadline = time.monotonic() + 5.0
        queued = False
        while time.monotonic() < q_deadline:
            q_res = page.request(
                "Runtime.evaluate",
                {
                    "expression": f"(async () => (await navigator.locks.query()).pending?.some(l => l.name === {json.dumps(draft_key)}) || false)()",
                    "awaitPromise": True,
                    "returnByValue": True,
                },
            )
            if q_res.get("result", {}).get("value") is True:
                queued = True
                break
            time.sleep(0.02)
        assert queued is True, "Result tab never entered Web Lock pending queue!"
        cdp._evaluate_script(holder, 'window.__retireAndRelease(); "released"')
        page.request("Target.closeTarget", {"targetId": holder_id})
        holder.close()
        holder = holder_id = None
        page.request("Page.bringToFront")
        first_503_ui = json.loads(_poll_tab_expr(
            cdp, page,
            f"""(() => {{
              const s = document.querySelector("[data-manual-result-surface]");
              if (!s || s.dataset.manualAckState !== "settled") return "";
              const mark = document.querySelector("[data-manual-result-mark]");
              const retry = document.querySelector("[data-manual-result-retry]");
              if (retry && !retry.hidden) retry.scrollIntoView({{ block: "center" }});
              const rect = retry ? retry.getBoundingClientRect() : {{ left: 0, top: 0, width: 0, height: 0 }};
              const style = retry ? getComputedStyle(retry) : {{ display: "none", visibility: "hidden" }};
              const cx = Math.round(rect.left + rect.width / 2);
              const cy = Math.round(rect.top + rect.height / 2);
              const hit = rect.width > 0 && rect.height > 0 ? document.elementFromPoint(cx, cy) : null;
              return JSON.stringify({{
                heading: document.querySelector("[data-manual-result-heading]")?.textContent || "",
                markHidden: Boolean(mark && mark.hidden),
                retryVisible: Boolean(
                  retry && !retry.hidden && retry.textContent.trim() === "重试核实" &&
                  style.display !== "none" && style.visibility !== "hidden" &&
                  rect.width > 0 && rect.height > 0 && hit && retry.contains(hit)
                ),
                draftNull: localStorage.getItem({json.dumps(draft_key)}) === null,
                cx,
                cy
              }});
            }})()""",
        ))
        hits_after_first = int(fail_verify_state["a_verify_hits"])
        cx = int(first_503_ui.pop("cx"))
        cy = int(first_503_ui.pop("cy"))
        assert first_503_ui == {
            "heading": "当前草稿尚未核实保存结果",
            "markHidden": True,
            "retryVisible": True,
            "draftNull": True,
        }
        # R24-B-EG1: Click 1 via real CDP pointer event WHILE 503_for_a is STILL active (1 -> 2, stays unproven):
        cdp._evaluate_script(page, 'document.querySelector("[data-manual-result-surface]").dataset.manualAckState = "waiting"; "armed_503"')
        page.request("Input.dispatchMouseEvent", {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1})
        page.request("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1})
        persistent_503_ui = json.loads(_poll_tab_expr(
            cdp, page,
            f"""(() => {{
              const s = document.querySelector("[data-manual-result-surface]");
              if (!s || s.dataset.manualAckState !== "settled") return "";
              const mark = document.querySelector("[data-manual-result-mark]");
              const notice = document.querySelector("[data-manual-result-conflict-notice]");
              const retry = document.querySelector("[data-manual-result-retry]");
              const btn = document.querySelector("[data-manual-result-primary-action]");
              const topbar = document.querySelector(".product-topbar a.product-button");
              const expectedEnd = "/web/confirmed?ledger_id=" + {json.dumps(ledger)};
              if (retry && !retry.hidden) retry.scrollIntoView({{ block: "center" }});
              const rect = retry ? retry.getBoundingClientRect() : {{ left: 0, top: 0, width: 0, height: 0 }};
              const style = retry ? getComputedStyle(retry) : {{ display: "none", visibility: "hidden" }};
              const cx2 = Math.round(rect.left + rect.width / 2);
              const cy2 = Math.round(rect.top + rect.height / 2);
              const hit = rect.width > 0 && rect.height > 0 ? document.elementFromPoint(cx2, cy2) : null;
              return JSON.stringify({{
                heading: document.querySelector("[data-manual-result-heading]")?.textContent || "",
                markHidden: Boolean(mark && mark.hidden),
                retiredNotice: Boolean(notice && !notice.hidden && notice.textContent.includes("另一标签页已收起本地草稿")),
                secondaryToConfirmed: Boolean(
                  btn && btn.textContent.trim() === "返回流水" && btn.href.endsWith(expectedEnd) &&
                  topbar && topbar.querySelector("[data-task-return-label]")?.textContent.trim() === "返回流水" && topbar.href.endsWith(expectedEnd)
                ),
                retryPrimaryVisible: Boolean(
                  retry && !retry.hidden && retry.textContent.trim() === "重试核实" &&
                  retry.classList.contains("product-button--primary") &&
                  style.display !== "none" && style.visibility !== "hidden" &&
                  rect.width > 0 && rect.height > 0 && hit && retry.contains(hit)
                ),
                draftNull: localStorage.getItem({json.dumps(draft_key)}) === null,
                cx2,
                cy2
              }});
            }})()""",
        ))
        hits_after_persistent = int(fail_verify_state["a_verify_hits"])
        cx2 = int(persistent_503_ui.pop("cx2"))
        cy2 = int(persistent_503_ui.pop("cy2"))
        assert persistent_503_ui == {
            "heading": "当前草稿尚未核实保存结果",
            "markHidden": True,
            "retiredNotice": True,
            "secondaryToConfirmed": True,
            "retryPrimaryVisible": True,
            "draftNull": True,
        }
        # Click 2 via real CDP pointer event AFTER clearing 503_for_a (2 -> 3, resolves to saved):
        fail_verify_state["503_for_a"] = False
        cdp._evaluate_script(page, 'document.querySelector("[data-manual-result-surface]").dataset.manualAckState = "waiting"; "armed_ok"')
        page.request("Input.dispatchMouseEvent", {"type": "mousePressed", "x": cx2, "y": cy2, "button": "left", "clickCount": 1})
        page.request("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": cx2, "y": cy2, "button": "left", "clickCount": 1})
        settled_after_retry = json.loads(_poll_tab_expr(
            cdp, page,
            f"""(() => {{
              const s = document.querySelector("[data-manual-result-surface]");
              if (!s || s.dataset.manualAckState !== "settled") return "";
              const mark = document.querySelector("[data-manual-result-mark]");
              const notice = document.querySelector("[data-manual-result-conflict-notice]");
              const retry = document.querySelector("[data-manual-result-retry]");
              const btn = document.querySelector("[data-manual-result-primary-action]");
              const topbar = document.querySelector(".product-topbar a.product-button");
              const expectedEnd = "/web/confirmed?ledger_id=" + {json.dumps(ledger)};
              return JSON.stringify({{
                heading: document.querySelector("[data-manual-result-heading]")?.textContent || "",
                markVisible: Boolean(mark && !mark.hidden),
                noticeHidden: Boolean(notice && notice.hidden),
                retryHidden: Boolean(retry && retry.hidden),
                firstReceiptShown: Boolean(document.querySelector(".money-value")?.textContent.includes("15.50")),
                primaryToConfirmed: Boolean(btn && btn.textContent.trim() === "完成并返回" && btn.href.endsWith(expectedEnd)),
                topbarToConfirmed: Boolean(topbar && topbar.querySelector("[data-task-return-label]")?.textContent.trim() === "返回流水" && topbar.href.endsWith(expectedEnd)),
                draftNull: localStorage.getItem({json.dumps(draft_key)}) === null
              }});
            }})()""",
        ))
        settled_after_retry["first503"] = first_503_ui
        settled_after_retry["persistent503Click"] = persistent_503_ui
        settled_after_retry["aHitsFirst"] = hits_after_first
        settled_after_retry["aHitsDuring503"] = hits_after_persistent
        settled_after_retry["aHitsAfterRecovery"] = int(fail_verify_state["a_verify_hits"])
        return settled_after_retry
    finally:
        fail_verify_state["503_for_a"] = False
        if holder is not None:
            holder.close()
        if holder_id is not None:
            page.request("Target.closeTarget", {"targetId": holder_id})


def _verify_empty_and_foreign_result_edges(
    cdp,
    page,
    *,
    dt_port: int,
    port: int,
    ledger: str,
    ref_acct: str,
    orig_raw: str,
    stale_b_href: str,
    fail_verify_state: dict[str, object],
) -> dict[str, object]:
    concur_retire_retry = _verify_concurrent_retire_503_retry_in_edge(
        cdp, page, dt_port=dt_port, port=port, ledger=ledger,
        ref_acct=ref_acct, orig_raw=orig_raw, stale_b_href=stale_b_href,
        fail_verify_state=fail_verify_state,
    )
    away_prep = page.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/web/confirmed?ledger_id={ledger}"})
    cdp._wait_for_document(page, away_prep, f"http://127.0.0.1:{port}/web/confirmed")
    draft_key = f"ticketbox:manual-draft:v1:{ref_acct}"
    # 1) R21-B1 + R21-EG1 ("空稿释放锁"): local draft is empty, Tab 1 holds lock on #manual-<ref>,
    # Tab 2 opens stale_b_href (SSR conflict) -> after Tab 1 releases lock, conflict heading stays (NOT "已保存")!
    _poll_tab_expr(cdp, page, f"localStorage.removeItem({json.dumps(draft_key)}); 'cleared'")
    holder_url = f"http://127.0.0.1:{port}/web/expenses/new?ledger_id={ledger}#manual-{ref_acct}"
    created = page.request("Target.createTarget", {"url": holder_url})
    holder_id = created["targetId"]
    holder = cdp._WebSocket(f"ws://127.0.0.1:{dt_port}/devtools/page/{holder_id}")
    try:
        holder.request("Page.enable")
        _poll_tab_expr(cdp, holder, 'document.querySelector("[data-manual-draft-scope]")?.dataset.manualDraftState === "blocked"')
        nav_emp = page.request("Page.navigate", {"url": stale_b_href})
        cdp._wait_for_document(page, nav_emp, f"http://127.0.0.1:{port}/web/expenses/new/result")
        _poll_tab_expr(cdp, page, 'document.querySelector("[data-manual-result-heading]")?.textContent === "正在核实当前草稿保存结果"')
        page.request("Target.closeTarget", {"targetId": holder_id})
        holder.close()
        holder = holder_id = None
        empty_lock_release = json.loads(_poll_tab_expr(
            cdp, page,
            f"""(() => {{
              const s = document.querySelector("[data-manual-result-surface]");
              if (!s || s.dataset.manualAckState !== "settled") return "";
              const mark = document.querySelector("[data-manual-result-mark]");
              const retry = document.querySelector("[data-manual-result-retry]");
              const btn = document.querySelector("[data-manual-result-primary-action]");
              const topbar = document.querySelector(".product-topbar a.product-button");
              const loads = performance.getEntriesByType("resource").filter(e => e.name.includes("/expenses/new/result")).length;
              const draftSuffix = "#manual-" + {json.dumps(ref_acct)};
              return JSON.stringify({{
                heading: document.querySelector("[data-manual-result-heading]")?.textContent || "",
                markHidden: Boolean(mark && mark.hidden),
                retryHidden: Boolean(retry && retry.hidden),
                primaryToDraft: Boolean(btn && btn.textContent.trim() === "返回原稿" && btn.href.endsWith(draftSuffix)),
                topbarToDraft: Boolean(topbar && topbar.querySelector("[data-task-return-label]")?.textContent.trim() === "返回原稿" && topbar.href.endsWith(draftSuffix)),
                secondaryLoads: loads,
                draftNull: localStorage.getItem({json.dumps(draft_key)}) === null
              }});
            }})()""",
        ))
    finally:
        if holder is not None:
            holder.close()
        if holder_id is not None:
            page.request("Target.closeTarget", {"targetId": holder_id})

    # 2) R21-B1 + R21-EG1 ("空稿点击重试"): SSR unproven (legacy draft_values missing home_currency_code), local empty ->
    # clicking "重试核实" keeps "当前草稿尚未核实保存结果" + retry visible!
    unproven_href = str(_poll_tab_expr(
        cdp, page,
        f"""(() => {{
          const rec = JSON.parse({json.dumps(orig_raw)});
          const legacyVals = {{ ...rec.values, home_currency_code: "" }};
          const u = new URL("/web/expenses/new/result", location.origin);
          u.searchParams.set("ledger_id", {json.dumps(ledger)});
          u.searchParams.set("client_ref", {json.dumps(ref_acct)});
          u.searchParams.set("draft_scope", JSON.stringify(rec.scope));
          u.searchParams.set("draft_values", JSON.stringify(legacyVals));
          return u.href;
        }})()""",
    ))
    nav_unp = page.request("Page.navigate", {"url": unproven_href})
    cdp._wait_for_document(page, nav_unp, f"http://127.0.0.1:{port}/web/expenses/new/result")
    _poll_tab_expr(cdp, page, 'document.querySelector("[data-manual-result-surface]")?.dataset.manualAckState === "settled"')
    cdp._evaluate_script(
        page,
        'document.querySelector("[data-manual-result-surface]").dataset.manualAckState = "waiting"; '
        'document.querySelector("[data-manual-result-retry]").click(); "clicked"',
    )
    empty_unproven_retry = json.loads(_poll_tab_expr(
        cdp, page,
        f"""(() => {{
          const s = document.querySelector("[data-manual-result-surface]");
          if (!s || s.dataset.manualAckState !== "settled") return "";
          const mark = document.querySelector("[data-manual-result-mark]");
          const retry = document.querySelector("[data-manual-result-retry]");
          const btn = document.querySelector("[data-manual-result-primary-action]");
          const topbar = document.querySelector(".product-topbar a.product-button");
          const loads = performance.getEntriesByType("resource").filter(e => e.name.includes("/expenses/new/result")).length;
          const draftSuffix = "#manual-" + {json.dumps(ref_acct)};
          return JSON.stringify({{
            heading: document.querySelector("[data-manual-result-heading]")?.textContent || "",
            markHidden: Boolean(mark && mark.hidden),
            retryVisible: Boolean(retry && !retry.hidden),
            primaryToDraft: Boolean(btn && btn.textContent.trim() === "返回原稿" && btn.href.endsWith(draftSuffix)),
            topbarToDraft: Boolean(topbar && topbar.querySelector("[data-task-return-label]")?.textContent.trim() === "返回原稿" && topbar.href.endsWith(draftSuffix)),
            secondaryLoads: loads,
            draftNull: localStorage.getItem({json.dumps(draft_key)}) === null
          }});
        }})()""",
    ))

    # 3) R21-B2 + R21-EG1 ("异绑定在 /result 点击重试"): foreign-scope draft in localStorage + SSR unproven ->
    # clicking "重试核实" issues 0 requests, preserves foreign draft, and keeps retry + return-to-draft usable!
    away = page.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/web/confirmed?ledger_id={ledger}"})
    cdp._wait_for_document(page, away, f"http://127.0.0.1:{port}/web/confirmed")
    seed_fk_res = f"""(() => {{
      const rec = JSON.parse({json.dumps(orig_raw)});
      rec.scope = {{ ...rec.scope, clientGeneration: "old_gen_001" }};
      rec.values = {{ ...rec.values, note: "异绑定保留备注" }};
      localStorage.setItem({json.dumps(draft_key)}, JSON.stringify(rec));
      return "seeded";
    }})()"""
    assert _poll_tab_expr(cdp, page, seed_fk_res) == "seeded"
    nav_fk_res = page.request("Page.navigate", {"url": unproven_href})
    cdp._wait_for_document(page, nav_fk_res, f"http://127.0.0.1:{port}/web/expenses/new/result")
    _poll_tab_expr(cdp, page, 'document.querySelector("[data-manual-result-surface]")?.dataset.manualAckState === "settled"')
    cdp._evaluate_script(
        page,
        'document.querySelector("[data-manual-result-surface]").dataset.manualAckState = "waiting"; '
        'document.querySelector("[data-manual-result-retry]").click(); "clicked"',
    )
    foreign_result_retry = json.loads(_poll_tab_expr(
        cdp, page,
        f"""(() => {{
          const s = document.querySelector("[data-manual-result-surface]");
          if (!s || s.dataset.manualAckState !== "settled") return "";
          const r = window.TicketboxManualDrafts?.read({json.dumps(ref_acct)});
          const mark = document.querySelector("[data-manual-result-mark]");
          const notice = document.querySelector("[data-manual-result-conflict-notice]");
          const retry = document.querySelector("[data-manual-result-retry]");
          const btn = document.querySelector("[data-manual-result-primary-action]");
          const topbar = document.querySelector(".product-topbar a.product-button");
          const loads = performance.getEntriesByType("resource").filter(e => e.name.includes("/expenses/new/result")).length;
          const draftSuffix = "#manual-" + {json.dumps(ref_acct)};
          return JSON.stringify({{
            heading: document.querySelector("[data-manual-result-heading]")?.textContent || "",
            markHidden: Boolean(mark && mark.hidden),
            retryVisible: Boolean(retry && !retry.hidden),
            foreignNotice: Boolean(notice && !notice.hidden && notice.textContent.includes("其他账号、账本或数据版本")),
            primaryToDraft: Boolean(btn && btn.textContent.trim() === "返回原稿" && btn.href.endsWith(draftSuffix)),
            topbarToDraft: Boolean(topbar && topbar.querySelector("[data-task-return-label]")?.textContent.trim() === "返回原稿" && topbar.href.endsWith(draftSuffix)),
            secondaryLoads: loads,
            gen: r ? r.scope.clientGeneration : "",
            note: r ? r.values.note : ""
          }});
        }})()""",
    ))
    # 4) R24-B-B2 ("无 draft_values 的旧结果链接 + 无 Web Locks"): SSR renders unproven (NEVER "这笔记录，已保存")
    # while keeping first receipt visible and preserving any conflicting local draft untouched!
    snapshotless_href = str(_poll_tab_expr(
        cdp, page,
        f"""(() => {{
          const rec = JSON.parse({json.dumps(orig_raw)});
          const u = new URL("/web/expenses/new/result", location.origin);
          u.searchParams.set("ledger_id", {json.dumps(ledger)});
          u.searchParams.set("client_ref", {json.dumps(ref_acct)});
          u.searchParams.set("draft_scope", JSON.stringify(rec.scope));
          return u.href;
        }})()""",
    ))
    no_locks_script = page.request(
        "Page.addScriptToEvaluateOnNewDocument",
        {"source": "Object.defineProperty(Navigator.prototype, 'locks', { get: () => undefined, configurable: true });"},
    )["identifier"]
    try:
        nav_nolocks = page.request("Page.navigate", {"url": snapshotless_href})
        cdp._wait_for_document(page, nav_nolocks, f"http://127.0.0.1:{port}/web/expenses/new/result")
        snapshotless_no_locks = json.loads(_poll_tab_expr(
            cdp, page,
            f"""(() => {{
              if (document.readyState !== "complete") return "";
              const mark = document.querySelector("[data-manual-result-mark]");
              const btn = document.querySelector("[data-manual-result-primary-action]");
              const r = window.TicketboxManualDrafts?.read({json.dumps(ref_acct)});
              const draftSuffix = "#manual-" + {json.dumps(ref_acct)};
              return JSON.stringify({{
                locksUndefined: navigator.locks === undefined,
                heading: document.querySelector("[data-manual-result-heading]")?.textContent || "",
                markHidden: Boolean(mark && mark.hidden),
                firstReceiptShown: Boolean(document.querySelector(".money-value")?.textContent.includes("15.50")),
                primaryToDraft: Boolean(btn && btn.textContent.trim() === "返回原稿" && btn.href.endsWith(draftSuffix)),
                preservedNote: r ? r.values.note : ""
              }});
            }})()""",
        ))
    finally:
        page.request("Page.removeScriptToEvaluateOnNewDocument", {"identifier": no_locks_script})
    away_end = page.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/web/confirmed?ledger_id={ledger}"})
    cdp._wait_for_document(page, away_end, f"http://127.0.0.1:{port}/web/confirmed")
    return {
        "concurrentRetire503ThenRetry": concur_retire_retry,
        "emptyDraftLockRelease": empty_lock_release,
        "emptyDraftUnprovenRetry": empty_unproven_retry,
        "foreignScopeResultRetry": foreign_result_retry,
        "snapshotlessNoLocks": snapshotless_no_locks,
    }


def _verify_stale_link_and_foreign_scope(
    cdp,
    page,
    *,
    dt_port: int,
    port: int,
    ledger: str,
    ref_acct: str,
    acct_a_exp_id: int,
    stale_a_href: str,
    swap_js: str,
    fail_verify_state: dict[str, object],
) -> dict[str, object]:
    # R18-B2 + R18-EG1: Cross-binding draft under same clientRef on /edit issues 0 /result requests!
    orig_raw = str(_poll_tab_expr(cdp, page, f"localStorage.getItem(window.TicketboxManualDrafts.key({json.dumps(ref_acct)}))"))
    seed_foreign_js = f"""(() => {{
      const rec = JSON.parse({json.dumps(orig_raw)});
      rec.scope = {{ ...rec.scope, clientGeneration: "old_gen_001" }};
      rec.phase = "submitted";
      delete rec.serverResult;
      localStorage.setItem(window.TicketboxManualDrafts.key({json.dumps(ref_acct)}), JSON.stringify(rec));
      return "foreign_seeded";
    }})()"""
    assert _poll_tab_expr(cdp, page, seed_foreign_js) == "foreign_seeded"
    nav_fk = page.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/web/expenses/{acct_a_exp_id}/edit?ledger_id={ledger}"})
    cdp._wait_for_document(page, nav_fk, f"http://127.0.0.1:{port}/web/expenses/{acct_a_exp_id}/edit")
    time.sleep(0.12)
    foreign_res = json.loads(_poll_tab_expr(
        cdp, page,
        f"""(() => {{
          const r = window.TicketboxManualDrafts?.read({json.dumps(ref_acct)});
          const verifyLoads = performance.getEntriesByType("resource").filter(e => e.name.includes("/expenses/new/result")).length;
          return JSON.stringify({{ gen: r ? r.scope.clientGeneration : "", verifyLoads }});
        }})()""",
    ))
    _poll_tab_expr(cdp, page, f"localStorage.setItem(window.TicketboxManualDrafts.key({json.dumps(ref_acct)}), {json.dumps(orig_raw)}); 'restored'")

    extra_controls = _verify_stale_conflict_and_unproven_controls(
        cdp, page, dt_port=dt_port, port=port, ledger=ledger, ref_acct=ref_acct,
        orig_raw=orig_raw, stale_a_href=stale_a_href, swap_js=swap_js, fail_verify_state=fail_verify_state,
    )

    # R18-B1 + R18-B3 + R18-EG1 + R19-N1: Stale Account-A result URL while in-lock draft is unmarked Account B!
    _poll_tab_expr(cdp, page, swap_js)
    nav_stale = page.request("Page.navigate", {"url": stale_a_href})
    cdp._wait_for_document(page, nav_stale, f"http://127.0.0.1:{port}/web/expenses/new/result")
    stale_res = json.loads(_poll_tab_expr(
        cdp, page,
        f"""(() => {{
          const r = window.TicketboxManualDrafts?.read({json.dumps(ref_acct)});
          const h1 = document.querySelector("[data-manual-result-heading]")?.textContent || "";
          const notice = document.querySelector("[data-manual-result-conflict-notice]");
          const btn = document.querySelector("[data-manual-result-primary-action]");
          const topbar = document.querySelector(".product-topbar a.product-button");
          const topLabel = topbar?.querySelector("[data-task-return-label]")?.textContent.trim() || "";
          const draftSuffix = "#manual-" + {json.dumps(ref_acct)};
          if (!r || r.serverResult !== "conflict" || !h1.includes("不一致")) return "";
          return JSON.stringify({{
            acct: JSON.parse(r.values.funding_json)[0].account_public_id,
            heading: h1,
            noticeVisible: Boolean(notice && !notice.hidden),
            returnText: btn ? btn.textContent.trim() : "",
            returnsToDraft: Boolean(btn && btn.href.endsWith(draftSuffix)),
            topbarText: topLabel,
            topbarToDraft: Boolean(topbar && topbar.href.endsWith(draftSuffix)),
            firstReceiptShown: Boolean(document.querySelector(".money-value")?.textContent.includes("15.50"))
          }});
        }})()""",
    ))
    return {"foreignScope": foreign_res, **extra_controls, "staleMatchedUrl": stale_res}


def _verify_account_mismatch_preserved(
    cdp,
    page,
    *,
    dt_port: int,
    port: int,
    ledger: str,
    ref_acct: str,
    acct_a_exp_id: int,
    acct_b_id: str,
    fail_verify_state: dict[str, object],
) -> dict[str, object]:
    draft_storage_key = f"ticketbox:manual-draft:v1:{ref_acct}"
    orig_snapshot_raw = str(_poll_tab_expr(cdp, page, f"localStorage.getItem({json.dumps(draft_storage_key)})"))
    stale_a_href = str(_poll_tab_expr(
        cdp, page,
        f"""(() => {{
          const rec = window.TicketboxManualDrafts.read({json.dumps(ref_acct)});
          const u = new URL("/web/expenses/new/result", location.origin);
          u.searchParams.set("ledger_id", {json.dumps(ledger)});
          u.searchParams.set("client_ref", {json.dumps(ref_acct)});
          u.searchParams.set("draft_scope", JSON.stringify(rec.scope));
          u.searchParams.set("draft_values", JSON.stringify(rec.values));
          return u.href;
        }})()""",
    ))
    swap_js = f"""
    (() => {{
      const rec = JSON.parse({json.dumps(orig_snapshot_raw)});
      const parts = JSON.parse(rec.values.funding_json);
      parts[0].account_public_id = {json.dumps(acct_b_id)};
      parts[0].account_name = "工商储蓄卡";
      const swapped = {{ ...rec, phase: "submitted", values: {{ ...rec.values, funding_json: JSON.stringify(parts) }} }};
      delete swapped.serverResult;
      localStorage.setItem({json.dumps(draft_storage_key)}, JSON.stringify(swapped));
      return JSON.stringify(rec.scope);
    }})()
    """
    stale_and_foreign = _verify_stale_link_and_foreign_scope(
        cdp, page, dt_port=dt_port, port=port, ledger=ledger, ref_acct=ref_acct,
        acct_a_exp_id=acct_a_exp_id, stale_a_href=stale_a_href, swap_js=swap_js,
        fail_verify_state=fail_verify_state,
    )
    scope_raw = str(_poll_tab_expr(cdp, page, swap_js))
    nav_edit = page.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/web/expenses/{acct_a_exp_id}/edit?ledger_id={ledger}"})
    cdp._wait_for_document(page, nav_edit, f"http://127.0.0.1:{port}/web/expenses/{acct_a_exp_id}/edit")
    after_edit = json.loads(_poll_tab_expr(
        cdp, page,
        f"""(() => {{
          const r = window.TicketboxManualDrafts?.read({json.dumps(ref_acct)});
          if (!r || r.serverResult !== "conflict") return "";
          return JSON.stringify({{ phase: r.phase, acct: JSON.parse(r.values.funding_json)[0].account_public_id }});
        }})()""",
    ))
    _poll_tab_expr(cdp, page, swap_js)
    res_q = f"ledger_id={ledger}&client_ref={ref_acct}&draft_scope={scope_raw}"
    nav_res = page.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/web/expenses/new/result?{res_q}"})
    cdp._wait_for_document(page, nav_res, f"http://127.0.0.1:{port}/web/expenses/new/result")
    after_res = json.loads(_poll_tab_expr(
        cdp, page,
        f"""(() => {{
          const r = window.TicketboxManualDrafts?.read({json.dumps(ref_acct)});
          const h1 = document.querySelector("[data-manual-result-heading]")?.textContent || "";
          if (!r || r.serverResult !== "conflict" || !h1.includes("不一致")) return "";
          return JSON.stringify({{ phase: r.phase, acct: JSON.parse(r.values.funding_json)[0].account_public_id, heading: h1 }});
        }})()""",
    ))
    _poll_tab_expr(cdp, page, swap_js)
    nav_re = page.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/web/expenses/new?ledger_id={ledger}#manual-{ref_acct}"})
    cdp._wait_for_document(page, nav_re, f"http://127.0.0.1:{port}/web/expenses/new")
    after_reopen = json.loads(_poll_tab_expr(
        cdp, page,
        f"""(() => {{
          const f = document.querySelector("[data-manual-draft-scope]");
          const r = window.TicketboxManualDrafts?.read({json.dumps(ref_acct)});
          if (!f || f.dataset.manualDraftState !== "blocked" || f.dataset.manualReconciling === "1" || !r) return "";
          return JSON.stringify({{
            state: f.dataset.manualDraftState,
            acct: JSON.parse(r.values.funding_json)[0].account_public_id,
            amount: f.elements.namedItem("amount_major").value,
            bannerHidden: document.querySelector("[data-manual-saved-banner]").hidden
          }});
        }})()""",
    ))
    return {**stale_and_foreign, "afterEdit": after_edit, "afterResult": after_res, "afterReopen": after_reopen}


def _reopen_manual_draft_full_page(cdp, page, *, port: int, ledger: str, ref: str) -> None:
    away = page.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/web/confirmed?ledger_id={ledger}"})
    cdp._wait_for_document(page, away, f"http://127.0.0.1:{port}/web/confirmed")
    back = page.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/web/expenses/new?ledger_id={ledger}#manual-{ref}"})
    cdp._wait_for_document(page, back, f"http://127.0.0.1:{port}/web/expenses/new")


def _run_edge_conflict_reopen_probe(
    edge: str,
    cdp,
    profile: Path,
    port: int,
    ledger: str,
    ref_conflict: str,
    acct_a_id: str,
    acct_b_id: str,
    fail_verify_state: dict[str, bool],
) -> dict[str, object]:
    profile.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        [
            edge, "--headless=new", "--window-size=1440,900", "--disable-background-networking",
            "--disable-gpu", "--no-first-run", "--remote-allow-origins=*", "--remote-debugging-port=0",
            f"--user-data-dir={profile}", "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    page = browser_ep = None
    try:
        dt_port, browser_path = cdp._wait_for_devtools(profile, proc)
        browser_ep = f"ws://127.0.0.1:{dt_port}{browser_path}"
        page = cdp._WebSocket(cdp._page_websocket(dt_port))
        page.request("Page.enable")
        page.request("Page.setLifecycleEventsEnabled", {"enabled": True})
        nav0 = page.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/__test_j5b_conflict_session"})
        cdp._wait_for_document(page, nav0, f"http://127.0.0.1:{port}/web/expenses/new")

        # 1. Real lost-ACK positive control with Account A: exact submitted snapshot auto-recovers + shows detail link!
        ref_match = _submit_real_lost_reply_in_edge(
            cdp, page, port=port, ledger=ledger, amount="15.50", merchant="一致便利店", acct_pub_id=acct_a_id
        )
        _reopen_manual_draft_full_page(cdp, page, port=port, ledger=ledger, ref=ref_match)
        match_res = json.loads(_poll_tab_expr(
            cdp, page,
            f"""(() => {{
              const f = document.querySelector("[data-manual-draft-scope]");
              if (!f || f.dataset.manualReconciling === "1" || f.dataset.manualDraftState !== "editing" || window.TicketboxManualDrafts.read({json.dumps(ref_match)})) return "";
              const link = document.querySelector("[data-manual-saved-link]");
              return JSON.stringify({{
                cleared: !window.TicketboxManualDrafts.read({json.dumps(ref_match)}),
                state: f.dataset.manualDraftState,
                bannerShown: !document.querySelector("[data-manual-saved-banner]").hidden,
                linkVisible: Boolean(link && !link.hidden && link.href.includes("/web/expenses/"))
              }});
            }})()""",
        ))

        # 2. R17-B1 + R17-EG1 + R19-B2 + R19-B3 + R19-EG1: Same amount/merchant/category/time, ONLY funding account changed
        ref_acct = _submit_real_lost_reply_in_edge(
            cdp, page, port=port, ledger=ledger, amount="15.50", merchant="同额便利店", acct_pub_id=acct_a_id
        )
        with SessionLocal() as db:
            acct_a_exp_id = int(
                db.scalar(
                    select(Expense.id).where(Expense.tenant_id == ledger, Expense.merchant == "同额便利店")
                )
            )
        acct_mismatch = _verify_account_mismatch_preserved(
            cdp, page, dt_port=dt_port, port=port, ledger=ledger, ref_acct=ref_acct,
            acct_a_exp_id=acct_a_exp_id, acct_b_id=acct_b_id, fail_verify_state=fail_verify_state,
        )

        # 3. R17-B2: Non-conflict blocked draft (e.g. 409 in_progress) reopens and auto-recovers via 1 GET!
        ref_transient = _submit_real_lost_reply_in_edge(
            cdp, page, port=port, ledger=ledger, amount="18.00", merchant="恢复茶社", acct_pub_id=acct_a_id
        )
        _poll_tab_expr(
            cdp, page,
            f"""(() => {{
              const r = window.TicketboxManualDrafts.read({json.dumps(ref_transient)});
              window.TicketboxManualDrafts.save(r.scope, {json.dumps(ref_transient)}, "blocked", r.values);
              return "blocked";
            }})()""",
        )
        _reopen_manual_draft_full_page(cdp, page, port=port, ledger=ledger, ref=ref_transient)
        transient_res = json.loads(_poll_tab_expr(
            cdp, page,
            f"""(() => {{
              const f = document.querySelector("[data-manual-draft-scope]");
              if (!f || f.dataset.manualReconciling === "1" || f.dataset.manualDraftState !== "editing" || window.TicketboxManualDrafts.read({json.dumps(ref_transient)})) return "";
              return JSON.stringify({{
                cleared: !window.TicketboxManualDrafts.read({json.dumps(ref_transient)}),
                bannerShown: !document.querySelector("[data-manual-saved-banner]").hidden
              }});
            }})()""",
        ))

        # 4. Explicit 422 idempotency_key_reused (22.00 reusing 11.00 ref_conflict) hides previous banner & stays blocked!
        seed_22 = f"""(() => {{
          const f = document.querySelector("[data-manual-draft-scope]");
          const scope = JSON.parse(f.dataset.manualDraftScope);
          const base = Object.fromEntries(
            window.TicketboxManualDrafts.fields.filter(n => f.elements.namedItem(n))
              .map(n => [n, f.elements.namedItem(n).value || ""])
          );
          window.TicketboxManualDrafts.save(scope, {json.dumps(ref_conflict)}, "editing", {{
            ...base, amount_major: "22.00", currency_code: "CNY", merchant: "冲突早餐铺", category: "餐饮"
          }});
          location.hash = "#manual-" + {json.dumps(ref_conflict)};
          return "seeded";
        }})()"""
        assert _poll_tab_expr(cdp, page, seed_22) == "seeded"
        _poll_tab_expr(cdp, page, 'document.querySelector("[name=amount_major]")?.value === "22.00"')
        cdp._evaluate_script(page, 'document.querySelector("button[data-manual-next-entry]").click(); "clicked"')
        explicit_422 = json.loads(_poll_tab_expr(
            cdp, page,
            f"""(() => {{
              const f = document.querySelector("[data-manual-draft-scope]");
              const r = window.TicketboxManualDrafts.read({json.dumps(ref_conflict)});
              if (f?.dataset.manualDraftState !== "blocked" || !r) return "";
              return JSON.stringify({{
                serverResult: r.serverResult || "",
                amount: r.values.amount_major,
                bannerHidden: document.querySelector("[data-manual-saved-banner]").hidden,
                acctBStillHeld: JSON.parse(window.TicketboxManualDrafts.read({json.dumps(ref_acct)}).values.funding_json)[0].account_public_id
              }});
            }})()""",
        ))
        return {
            "match": match_res,
            "acctMismatch": acct_mismatch,
            "transientBlocked": transient_res,
            "explicit422": explicit_422,
        }
    finally:
        cdp._stop_edge(proc, page=page, browser_endpoint=browser_ep)


def test_j5b_real_edge_conflicted_draft_preserves_local_input_across_reopen(
    installed_web: _InstalledWeb, tmp_path: Path
) -> None:
    tid = installed_web.shared_ledger_id
    with SessionLocal() as db:
        acct_a_id, acct_b_id = _seed_two_cny_accounts(
            db, ledger_id=tid, owner_account_id=installed_web.installation_account_id
        )
    session_token = _connect_local_session(installed_web, ledger_id=tid, next_url="/web/expenses/new")
    session_cookie = f"{SESSION_COOKIE_NAME}={session_token}"
    init_page = installed_web.browser.get(f"/web/expenses/new?ledger_id={tid}", headers={"Cookie": session_cookie})
    csrf_seed = init_page.cookies.get(CSRF_COOKIE_NAME) or installed_web.browser.cookies.get(CSRF_COOKIE_NAME)
    headers = {
        "Cookie": f"{session_cookie}; {CSRF_COOKIE_NAME}={csrf_seed}",
        "Origin": "http://127.0.0.1:8000",
        "X-Ticketbox-Manual-Continue": "1",
        "Accept": "application/json",
    }
    hidden = _unescaped_hidden(init_page.text)
    ref_conflict = "b1" * 16
    r11 = installed_web.browser.post(
        "/web/expenses/new",
        data={
            **hidden, "client_ref": ref_conflict, "amount_major": "11.00", "currency_code": "CNY",
            "merchant": "冲突早餐铺", "category": "餐饮", "spent_at": "2026-09-10T08:10", "note": "", "after_save": "continue",
        },
        headers=headers,
    )
    assert r11.status_code == 200

    edge = browser_runtime._discover_database_browser()
    cdp = browser_runtime._edge_cdp()
    initial_path = f"/web/expenses/new?ledger_id={tid}"
    fail_verify_state: dict[str, object] = {
        "503_for_b": False,
        "hold_b_verify": False,
        "in_flight_b": False,
        "b_503_hits": 0,
        "503_for_a": False,
        "a_verify_hits": 0,
    }
    acct_a_bytes = acct_a_id.encode("utf-8")
    acct_b_bytes = acct_b_id.encode("utf-8")

    async def fault_app(scope, receive, send):
        if scope["type"] == "http" and scope.get("path") == "/web/expenses/new/result":
            qs = scope.get("query_string", b"")
            if acct_a_bytes in qs:
                fail_verify_state["a_verify_hits"] = int(fail_verify_state["a_verify_hits"]) + 1
                if fail_verify_state["503_for_a"]:
                    await Response("service unavailable", status_code=503)(scope, receive, send)
                    return
            if fail_verify_state["503_for_b"] and acct_b_bytes in qs:
                fail_verify_state["in_flight_b"] = True
                hold_deadline = time.monotonic() + 8.0
                while fail_verify_state["hold_b_verify"] and time.monotonic() < hold_deadline:
                    await asyncio.sleep(0.02)
                fail_verify_state["b_503_hits"] = int(fail_verify_state["b_503_hits"]) + 1
                await Response("service unavailable", status_code=503)(scope, receive, send)
                return
        await app(scope, receive, send)

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]

        @app.get("/__test_j5b_conflict_session")
        def _test_j5b_conflict_session():
            resp = Response(status_code=303, headers={"Location": initial_path})
            set_session_cookie(resp, session_token)
            return resp

        with (
            patch.dict(os.environ, {"XPJ_EXTRA_LOOPBACK_HOSTS": f"127.0.0.1:{port}"}),
            patch("app.main.start_fx_rate_scheduler", return_value=None),
        ):
            server = uvicorn.Server(uvicorn.Config(fault_app, log_level="error", lifespan="off"))
            thread = threading.Thread(target=lambda: server.run(sockets=[listener]), daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 10
                while not server.started and time.monotonic() < deadline:
                    time.sleep(0.02)
                outcome = _run_edge_conflict_reopen_probe(
                    edge, cdp, tmp_path / "edge-j5b-conflict", port, tid,
                    ref_conflict, acct_a_id, acct_b_id, fail_verify_state,
                )
            finally:
                app.routes[:] = [r for r in app.routes if getattr(r, "path", "") != "/__test_j5b_conflict_session"]
                server.should_exit = True
                thread.join(timeout=5)

    def _expected_surface(
        heading: str, *, phase: str = "submitted", server_result: str = "", retry_visible: bool = False
    ) -> dict[str, object]:
        return {
            "pathname": "/web/expenses/new/result",
            "phase": phase,
            "serverResult": server_result,
            "acct": acct_b_id,
            "heading": heading,
            "markHidden": True,
            "noticeVisible": True,
            "captionVisible": True,
            "retryVisible": retry_visible,
            "firstReceiptShown": True,
            "detailLinkVisible": True,
            "ackStatusHidden": True,
            "primaryText": "返回原稿",
            "primaryToDraft": True,
            "topbarText": "返回原稿",
            "topbarToDraft": True,
        }

    assert outcome == {
        "match": {"cleared": True, "state": "editing", "bannerShown": True, "linkVisible": True},
        "acctMismatch": {
            "foreignScope": {"gen": "old_gen_001", "verifyLoads": 0},
            "staleConflictToMatched": {
                "draftCleared": True,
                "heading": "这笔记录，已保存",
                "markVisible": True,
                "noticeHidden": True,
                "firstReceiptShown": True,
                "primaryText": "完成并返回",
                "primaryToConfirmed": True,
                "topbarText": "返回流水",
                "topbarToConfirmed": True,
            },
            "staleMatched503Journey": {
                "whileLockHeld": {**_expected_surface("正在核实当前草稿保存结果"), "bHitsDuringLock": 0},
                "whileFetchInFlight": _expected_surface("正在核实当前草稿保存结果"),
                "afterFirst503": _expected_surface("当前草稿尚未核实保存结果", retry_visible=True),
                "afterPersistent503Retry": _expected_surface("当前草稿尚未核实保存结果", retry_visible=True),
                "afterRecoveredRetry": _expected_surface(
                    "这份草稿与已保存回执不一致，尚未保存", phase="blocked", server_result="conflict", retry_visible=False
                ),
            },
            "staleMatchedToNetErr": _expected_surface("当前草稿尚未核实保存结果", retry_visible=True),
            "concurrentRetire503ThenRetry": {
                "first503": {
                    "heading": "当前草稿尚未核实保存结果",
                    "markHidden": True,
                    "retryVisible": True,
                    "draftNull": True,
                },
                "persistent503Click": {
                    "heading": "当前草稿尚未核实保存结果",
                    "markHidden": True,
                    "retiredNotice": True,
                    "secondaryToConfirmed": True,
                    "retryPrimaryVisible": True,
                    "draftNull": True,
                },
                "heading": "这笔记录，已保存",
                "markVisible": True,
                "noticeHidden": True,
                "retryHidden": True,
                "firstReceiptShown": True,
                "primaryToConfirmed": True,
                "topbarToConfirmed": True,
                "draftNull": True,
                "aHitsFirst": 1,
                "aHitsDuring503": 2,
                "aHitsAfterRecovery": 3,
            },
            "emptyDraftLockRelease": {
                "heading": "这份草稿与已保存回执不一致，尚未保存",
                "markHidden": True,
                "retryHidden": True,
                "primaryToDraft": True,
                "topbarToDraft": True,
                "secondaryLoads": 0,
                "draftNull": True,
            },
            "emptyDraftUnprovenRetry": {
                "heading": "当前草稿尚未核实保存结果",
                "markHidden": True,
                "retryVisible": True,
                "primaryToDraft": True,
                "topbarToDraft": True,
                "secondaryLoads": 1,
                "draftNull": True,
            },
            "foreignScopeResultRetry": {
                "heading": "当前草稿尚未核实保存结果",
                "markHidden": True,
                "retryVisible": True,
                "foreignNotice": True,
                "primaryToDraft": True,
                "topbarToDraft": True,
                "secondaryLoads": 0,
                "gen": "old_gen_001",
                "note": "异绑定保留备注",
            },
            "snapshotlessNoLocks": {
                "locksUndefined": True,
                "heading": "当前草稿尚未核实保存结果",
                "markHidden": True,
                "firstReceiptShown": True,
                "primaryToDraft": True,
                "preservedNote": "异绑定保留备注",
            },
            "staleMatchedUrl": {
                "acct": acct_b_id,
                "heading": "这份草稿与已保存回执不一致，尚未保存",
                "noticeVisible": True,
                "returnText": "返回原稿",
                "returnsToDraft": True,
                "topbarText": "返回原稿",
                "topbarToDraft": True,
                "firstReceiptShown": True,
            },
            "afterEdit": {"phase": "blocked", "acct": acct_b_id},
            "afterResult": {
                "phase": "blocked",
                "acct": acct_b_id,
                "heading": "这份草稿与已保存回执不一致，尚未保存",
            },
            "afterReopen": {"state": "blocked", "acct": acct_b_id, "amount": "15.50", "bannerHidden": True},
        },
        "transientBlocked": {"cleared": True, "bannerShown": True},
        "explicit422": {"serverResult": "conflict", "amount": "22.00", "bannerHidden": True, "acctBStillHeld": acct_b_id},
    }
    with SessionLocal() as db:
        amounts = sorted(
            r.original_amount_minor for r in db.scalars(select(Expense).where(Expense.tenant_id == tid))
        )
        assert amounts == [1100, 1550, 1550, 1800]
