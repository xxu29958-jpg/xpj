"""Tests for the Owner Console (/owner) pages.

Security invariants verified:
- Local access (127.0.0.1) returns 200; remote access returns 403.
- HTML pages must not contain token_hash values.
- Upload-links list shows only /u/*** masked paths, never the full key.
- Full upload URL only appears once in the create/rotate response.
- All pages render without crashing.
- health.owner_console_status is not 'not-implemented'.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from html import escape
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.routes.owner_console import _require_local
from app.version import STATIC_ASSET_VERSION


@contextmanager
def _isolated_runtime_setting(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    baseline: str,
) -> Iterator[None]:
    """Restore the parent environment before clearing the Settings cache."""
    from app import config as app_config

    try:
        with monkeypatch.context() as scoped:
            scoped.setenv(name, baseline)
            app_config.get_settings.cache_clear()
            yield
    finally:
        app_config.get_settings.cache_clear()


def test_isolated_runtime_setting_restores_parent_and_clears_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import config as app_config

    name = "PUBLIC_BASE_URL"
    parent = "https://parent.example"
    monkeypatch.setenv(name, parent)
    with _isolated_runtime_setting(monkeypatch, name, ""):
        os.environ[name] = "https://runtime.example"
        app_config.get_settings.cache_clear()
        assert app_config.get_settings().public_base_url == "https://runtime.example"

    assert os.environ[name] == parent
    assert app_config.get_settings.cache_info().currsize == 0


def _insert_external_console_device() -> str:
    from app.database import SessionLocal
    from app.models import Account, AuthToken, Device, Ledger, LedgerMember
    from app.services.identity_service import hash_secret
    from app.services.time_service import now_utc

    now = now_utc()
    with SessionLocal() as db:
        account = Account(display_name="external console boundary", created_at=now)
        db.add(account)
        db.flush()
        ledger = Ledger(
            ledger_id="external_console_boundary",
            name="external console boundary",
            owner_account_id=account.id,
            created_at=now,
        )
        db.add(ledger)
        db.flush()
        db.add(
            LedgerMember(
                ledger_id=ledger.ledger_id,
                account_id=account.id,
                role="owner",
                created_at=now,
            )
        )
        device = Device(
            account_id=account.id,
            device_name="external console phone",
            platform="android",
            created_at=now,
        )
        db.add(device)
        db.flush()
        db.add(
            AuthToken(
                token_hash=hash_secret("external-console-token"),
                account_id=account.id,
                device_id=device.id,
                ledger_id=ledger.ledger_id,
                scope="app",
                created_at=now,
            )
        )
        db.commit()
        return device.public_id


@pytest.fixture()
def local_client(client: TestClient) -> TestClient:
    """Client with loopback check bypassed (simulates 127.0.0.1 access)."""
    app.dependency_overrides[_require_local] = lambda: None
    yield client
    app.dependency_overrides.pop(_require_local, None)


def test_original_text_version_can_be_quarantined_and_restored_without_changing_saved_facts(local_client, identity):
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import Expense, LedgerLearningEvent
    from app.services.learning_service._algorithm_registry import ORIGINAL_TEXT_FEEDBACK
    from app.services.learning_service._source_eligibility import feedback_assessments
    from tests._runtime_protocol import negotiated_headers
    from tests.test_original_text_feedback import annotation, save, seed_original

    expense_id, digest = seed_original()
    headers = {**negotiated_headers(local_client, identity.app_headers), "Idempotency-Key": str(uuid4())}
    response, _ = save(local_client, headers, expense_id, [annotation(digest)])
    assert response.status_code == 200
    page = local_client.get("/owner/algorithm-versions?ledger_id=owner")
    row = next((section for section in re.findall(r"<h3>原图文字反馈</h3>(.*?)</section>", page.text, re.S)
        if 'name="algorithm_version"' in section), None)
    assert row is not None, "Feedback without an AlgorithmDecision still requires an Owner policy row"
    assert 'name="axis" value="training"' in row
    assert 'name="axis" value="new_suggestions"' not in row, "A transcription record is not a suggestion producer"
    policy = {"ledger_id": "owner", "decision_type": "original_text_feedback", "algorithm_version": ORIGINAL_TEXT_FEEDBACK.current_version}
    with SessionLocal() as db:
        event = db.scalar(select(LedgerLearningEvent).where(LedgerLearningEvent.subject_id == expense_id,
            LedgerLearningEvent.signal_type == "original_text_feedback"))
        event_id, original_payload = event.id, event.after_payload
        before = db.get(Expense, expense_id).row_version
    for enabled, status in (("false", "quarantined"), ("true", "valid")):
        changed = local_client.post("/owner/algorithm-versions/policy", data={**policy, "axis": "training", "enabled": enabled})
        assert changed.status_code == 200, changed.text
        with SessionLocal() as db:
            event = db.get(LedgerLearningEvent, event_id)
            assert feedback_assessments(db, tenant_id="owner", events=[event])[event_id][0] == status
            assert event.after_payload == original_payload and event.decision_id is None
            expense = db.get(Expense, expense_id)
            assert (expense.row_version, expense.original_amount_minor) == (before, 1700)
    assert local_client.post("/owner/algorithm-versions/policy",
        data={**policy, "axis": "new_suggestions", "enabled": "false"}).status_code == 404


@pytest.fixture()
def phone_mobile_endpoint(monkeypatch: pytest.MonkeyPatch):
    from app import config as app_config

    monkeypatch.setenv("PUBLIC_BASE_URL", "https://finance.example.test")
    app_config.get_settings.cache_clear()
    try:
        yield
    finally:
        app_config.get_settings.cache_clear()


def test_owner_index_local_returns_200(local_client: TestClient) -> None:
    resp = local_client.get("/owner")
    assert resp.status_code == 200
    body = resp.text
    assert "小票夹" in body
    assert f"/static/owner/owner.css?v={STATIC_ASSET_VERSION}" in body
    assert f"/static/shared/tokens.css?v={STATIC_ASSET_VERSION}" in body
    assert f"/static/shared/vendor/qrcode.js?v={STATIC_ASSET_VERSION}" in body
    assert f"/static/owner/workspace.css?v={STATIC_ASSET_VERSION}" in body
    for target in ("pairing", "ledgers", "devices", "upload-links", "diagnostics", "originals", "settings/recognition"):
        assert f'href="/owner/{target}"' in body
    assert "绑定你的手机" in body
    assert "本机服务" in body
    assert 'class="owner-sidebar__group owner-sidebar__advanced"' in body
    assert 'class="owner-sidebar__group-label owner-sidebar__advanced-summary"' in body
    assert '<span class="owner-sidebar__advanced-title">高级</span>' in body
    assert '<span class="owner-sidebar__advanced-note">平时不用</span>' in body
    assert '<span class="owner-sidebar__advanced-count" aria-label="2 个入口">2</span>' in body
    assert "/owner/tag-cleanup" not in body
    for legacy_label in [
        "🔑 绑定你的手机",
        "👪 给家人发邀请",
        "📎 给 iPhone 配上传",
        "🩺 数据体检",
        "🧬 重复整理",
    ]:
        assert legacy_label not in body


@pytest.mark.parametrize("path", ["/owner", "/owner/diagnostics?download=true"])
def test_owner_index_remote_returns_403(client: TestClient, path: str) -> None:
    # Default TestClient uses host='testclient', which is NOT in the loopback
    # allowlist, so the dependency must reject it.
    resp = client.get(path)
    assert resp.status_code == 403


def test_owner_html_does_not_contain_token_hash(local_client: TestClient) -> None:
    resp = local_client.get("/owner")
    assert resp.status_code == 200
    # token_hash values are 64-char hex strings; the page must not contain one
    import re

    matches = re.findall(r"\b[0-9a-f]{64}\b", resp.text)
    assert matches == [], f"token_hash leaked in HTML: {matches[:1]}"


def test_owner_devices_page_opens(local_client: TestClient) -> None:
    resp = local_client.get("/owner/devices")
    assert resp.status_code == 200
    assert "设备管理" in resp.text or "设备" in resp.text


def test_owner_devices_page_and_actions_are_ledger_scoped(local_client: TestClient) -> None:
    external_public_id = _insert_external_console_device()

    resp = local_client.get("/owner/devices")
    assert resp.status_code == 200
    assert "external console phone" not in resp.text

    rename = local_client.post(
        f"/owner/devices/{external_public_id}/rename",
        data={"device_name": "should not rename"},
        follow_redirects=False,
    )
    assert rename.status_code == 404
    assert 'value="should not rename" readonly' in rename.text
    assert "external console phone" not in rename.text

    revoke = local_client.post(
        f"/owner/devices/{external_public_id}/revoke",
        follow_redirects=False,
    )
    assert revoke.status_code == 404


@pytest.mark.parametrize("revoked", [False, True])
def test_owner_device_rejected_rename_preserves_draft_and_name(
    local_client: TestClient, revoked: bool,
) -> None:
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import Device
    from app.services import owner_console_service as svc
    from app.services.time_service import now_utc

    with SessionLocal() as db:
        device = db.scalars(select(Device).where(
            Device.account_id == svc.get_owner_account_id(db),
            Device.platform == "android",
        )).first()
        assert device is not None
        public_id, original_name = device.public_id, device.device_name
        if revoked:
            device.revoked_at = now_utc()
            db.commit()
    draft = "我还没有保存的设备名称" * 20
    rejected = local_client.post(
        f"/owner/devices/{public_id}/rename", data={"device_name": draft},
    )
    assert rejected.status_code == 422
    assert f'value="{draft}"' in rejected.text
    assert f'id="device-{public_id}" open' in rejected.text
    if revoked:
        assert "未保存的设备名称" in rejected.text
        assert f'action="/owner/devices/{public_id}/rename"' not in rejected.text
    with SessionLocal() as db:
        assert db.scalar(select(Device.device_name).where(
            Device.public_id == public_id,
        )) == original_name


def test_owner_devices_html_no_token_hash(local_client: TestClient) -> None:
    import re

    resp = local_client.get("/owner/devices")
    assert resp.status_code == 200
    matches = re.findall(r"\b[0-9a-f]{64}\b", resp.text)
    assert matches == [], f"token_hash in /owner/devices: {matches[:1]}"


def test_owner_devices_page_links_to_pairing(local_client: TestClient) -> None:
    # issue #65 slice 7: the device-management page surfaces the add-device flow
    # so an owner can discover how to pair a new phone right where they manage the
    # existing ones (the dedicated multi-ledger pairing page stays the generator).
    resp = local_client.get("/owner/devices")
    assert resp.status_code == 200
    assert "添加设备" in resp.text
    assert 'href="/owner/pairing"' in resp.text


def test_owner_pairing_page_opens(
    local_client: TestClient,
    phone_mobile_endpoint,
) -> None:
    import re

    from sqlalchemy import func, select

    from app.database import SessionLocal
    from app.models import Account, Device, PairingCode

    external_device_id = _insert_external_console_device()
    with SessionLocal() as db:
        owner_account_id = db.scalar(select(Account.id).order_by(Account.id.asc()).limit(1))
        assert owner_account_id is not None
        android_device_id = db.scalar(
            select(Device.public_id)
            .where(Device.account_id == owner_account_id)
            .where(Device.platform == "android")
            .order_by(Device.id.asc())
            .limit(1)
        )
        windows_device_id = db.scalar(
            select(Device.public_id)
            .where(Device.account_id == owner_account_id)
            .where(Device.platform == "windows")
            .order_by(Device.id.asc())
            .limit(1)
        )
    assert android_device_id is not None
    assert windows_device_id is not None

    resp = local_client.get(f"/owner/pairing?recovery_device={android_device_id}")
    assert resp.status_code == 200
    assert "绑定" in resp.text
    assert re.search(
        rf'<option value="{re.escape(android_device_id)}"\s+selected>',
        resp.text,
    )
    assert external_device_id not in resp.text
    assert windows_device_id not in resp.text

    with SessionLocal() as db:
        codes_before = db.scalar(select(func.count()).select_from(PairingCode))
    for blocked_device_id in (external_device_id, windows_device_id):
        stale = local_client.get(f"/owner/pairing?recovery_device={blocked_device_id}")
        assert "要恢复的设备不存在，请重新选择" in stale.text
        assert f'<option value="{blocked_device_id}" selected>' in stale.text
        rejected = local_client.post(
            "/owner/pairing",
            data={
                "ledger_id": "owner",
                "ttl_minutes": "27",
                "recovery_device_public_id": blocked_device_id,
            },
        )
        assert rejected.status_code == 200
        assert "要恢复的设备不存在，请重新选择" in rejected.text
        assert "设备恢复码已生成" not in rejected.text
        assert f'<option value="{blocked_device_id}" selected>' in rejected.text
        assert 'name="ttl_minutes" min="1" max="60" required value="27"' in rejected.text
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(PairingCode)) == codes_before


def test_owner_new_device_result_offers_qr_only_while_code_is_visible(local_client, phone_mobile_endpoint) -> None:
    import re

    created = local_client.post("/owner/pairing", data={"ledger_id": "owner", "ttl_minutes": "15"})
    assert created.status_code == 200, created.text
    code = re.search(r'data-pairing-code>([0-9]{8})</div>', created.text)
    assert code is not None
    assert created.text.count(code.group(1)) == 1
    assert "data-copy-pairing-code" in created.text
    assert 'data-copy-pairing-handoff="https://finance.example.test/web/auth/login#pairing="' in created.text
    assert 'data-qr-source="[data-pairing-code]"' in created.text
    assert 'data-qr-origin="https://finance.example.test"' in created.text
    assert "data-qr-output" not in local_client.get("/owner/pairing").text


def test_owner_upload_links_list_masked(local_client: TestClient) -> None:
    resp = local_client.get("/owner/upload-links")
    assert resp.status_code == 200
    assert "data-owner" in resp.text
    assert 'aria-label="链接列表"' in resp.text
    assert 'workspace-upload-link' in resp.text
    assert "掩码路径" in resp.text
    assert "有效期至" in resp.text
    # Full upload keys start with 'upl_'; must NOT appear in persistent list HTML
    import re

    raw_keys = re.findall(r"upl_[A-Za-z0-9_\-]{20,}", resp.text)
    assert raw_keys == [], f"raw upload key visible in list: {raw_keys[:1]}"


def test_owner_upload_links_tutorial_pins_duplicate_branch(local_client: TestClient) -> None:
    """The Shortcut tutorial card must teach the duplicate_status branch.

    POST /u responds with ``duplicate_status`` computed before the response
    returns; the tutorial wires it into a 获取词典值 + 如果 branch so the
    iPhone notification distinguishes suspected duplicates. Copy must stay
    in lockstep with docs/runbook/IOS_SHORTCUT.md.
    """
    resp = local_client.get("/owner/upload-links")
    assert resp.status_code == 200
    assert "获取词典值" in resp.text
    assert "duplicate_status" in resp.text
    assert "疑似重复" in resp.text


def test_owner_upload_link_limits_can_be_updated(
    local_client: TestClient,
    phone_mobile_endpoint,
) -> None:
    import re

    from app.database import SessionLocal
    from app.models import UploadLink

    create = local_client.post("/owner/upload-links")
    assert create.status_code == 200
    matches = re.findall(r"/owner/upload-links/([0-9a-f\-]{36})/limits", create.text)
    assert matches, create.text
    public_id = matches[0]

    response = local_client.post(
        f"/owner/upload-links/{public_id}/limits",
        data={
            "daily_budget_mb": "1.5",
            "per_remote_min_interval_seconds": "9",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303

    with SessionLocal() as db:
        link = db.query(UploadLink).filter(UploadLink.public_id == public_id).one()
        assert link.daily_byte_budget == 1572864
        assert link.per_remote_min_interval_seconds == 9


@pytest.mark.parametrize("budget,interval", [("-1", "7"), ("2048", "-2")])
def test_owner_upload_link_invalid_limits_keep_draft_and_saved_values(
    local_client: TestClient, phone_mobile_endpoint, budget: str, interval: str,
) -> None:
    import re

    from app.database import SessionLocal
    from app.models import UploadLink

    created = local_client.post("/owner/upload-links")
    public_id = re.findall(r"/owner/upload-links/([0-9a-f\-]{36})/limits", created.text)[0]
    with SessionLocal() as db:
        link = db.query(UploadLink).filter(UploadLink.public_id == public_id).one()
        saved = (link.daily_byte_budget, link.per_remote_min_interval_seconds)
    response = local_client.post(f"/owner/upload-links/{public_id}/limits", data={
        "daily_budget_mb": budget, "per_remote_min_interval_seconds": interval,
    })
    assert response.status_code == 422
    assert re.search(fr'name="daily_budget_mb"[^>]*value="{re.escape(budget)}"', response.text)
    assert re.search(fr'name="per_remote_min_interval_seconds"[^>]*value="{re.escape(interval)}"', response.text)
    assert 'workspace-upload-limits" open' in response.text
    with SessionLocal() as db:
        link = db.query(UploadLink).filter(UploadLink.public_id == public_id).one()
        assert (link.daily_byte_budget, link.per_remote_min_interval_seconds) == saved

    corrected = local_client.post(f"/owner/upload-links/{public_id}/limits", data={
        "daily_budget_mb": "0.5", "per_remote_min_interval_seconds": "9",
    }, follow_redirects=False)
    assert corrected.status_code == 303
    with SessionLocal() as db:
        link = db.query(UploadLink).filter(UploadLink.public_id == public_id).one()
        assert (link.daily_byte_budget, link.per_remote_min_interval_seconds) == (524288, 9)


def test_owner_upload_link_can_be_extended(
    local_client: TestClient,
    phone_mobile_endpoint,
) -> None:
    import re
    from datetime import timedelta

    from app.database import SessionLocal
    from app.models import UploadLink
    from app.services.time_service import ensure_utc, now_utc

    create = local_client.post("/owner/upload-links")
    assert create.status_code == 200
    matches = re.findall(r"/owner/upload-links/([0-9a-f\-]{36})/extend", create.text)
    assert matches, create.text
    public_id = matches[0]
    old_expiry = now_utc() + timedelta(days=1)
    with SessionLocal() as db:
        link = db.query(UploadLink).filter(UploadLink.public_id == public_id).one()
        link.expires_at = old_expiry
        db.commit()

    response = local_client.post(
        f"/owner/upload-links/{public_id}/extend",
        follow_redirects=False,
    )

    assert response.status_code == 303
    with SessionLocal() as db:
        link = db.query(UploadLink).filter(UploadLink.public_id == public_id).one()
        assert ensure_utc(link.expires_at) > ensure_utc(old_expiry + timedelta(days=89))
        link.expires_at = now_utc() - timedelta(seconds=1)
        original = (link.token_hash, link.ledger_id)
        db.commit()
    # The old page may still be open when the link expires. Keep the user in
    # link management with a same-ledger recovery, not a generic error page.
    for action in ("extend", "rotate"):
        denied = local_client.post(f"/owner/upload-links/{public_id}/{action}",
            headers={"Accept": "text/html"})
        assert denied.status_code == 409
        assert "链接已过期" in denied.text and "新建上传链接" in denied.text
        assert f'/owner/upload-links/{public_id}/extend' not in denied.text
        assert f'/owner/upload-links/{public_id}/rotate' not in denied.text
    with SessionLocal() as db:
        link = db.query(UploadLink).filter(UploadLink.public_id == public_id).one()
        assert (link.token_hash, link.ledger_id) == original


def test_owner_upload_links_create_reveals_once(local_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app import config as app_config
    from app.routes.owner_console import _upload_links as upload_links_route
    from app.services import owner_console_service

    monkeypatch.setenv("PUBLIC_BASE_URL", "https://api.zen70.cn")
    app_config.get_settings.cache_clear()
    route_settings_reads = 0

    def route_settings() -> SimpleNamespace:
        nonlocal route_settings_reads
        route_settings_reads += 1
        return SimpleNamespace(
            public_base_url="https://api.zen70.cn",
            ocr_default_timezone="Asia/Shanghai",
        )

    monkeypatch.setattr(upload_links_route, "get_settings", route_settings)
    try:
        resp = local_client.post("/owner/upload-links")
        assert resp.status_code == 200
        assert route_settings_reads == 1
        # Full public URL must appear once in the one-shot reveal section.
        assert "https://api.zen70.cn/u/" in resp.text
        # In the rendered full URL itself, ?tz= must appear exactly once —
        # the relative path already carries the timezone parameter, the
        # template must not append it again.
        import re

        full_urls = re.findall(r"https://api\.zen70\.cn/u/[^\s\"<]+", resp.text)
        assert len(full_urls) == 1, full_urls
        assert full_urls[0].count("?tz=") == 1, full_urls[0]
        # Navigating back to the list must not show raw upload keys.
        list_resp = local_client.get("/owner/upload-links")
        assert route_settings_reads == 2
        assert "/u/***" in list_resp.text
        raw_keys = re.findall(r"upl_[A-Za-z0-9_\-]{20,}", list_resp.text)
        assert raw_keys == [], f"raw upload key visible in list: {raw_keys[:1]}"
        full_urls = re.findall(r"https://api\.zen70\.cn/u/[A-Za-z0-9_\-]+", list_resp.text)
        assert full_urls == [], f"full URL leaked in list: {full_urls[:1]}"
    finally:
        app_config.get_settings.cache_clear()
        # owner_console_service imports get_settings lazily, no cache to clear there.
        _ = owner_console_service


@pytest.mark.parametrize("public_base_url", (None, "api.zen70.cn"))
def test_owner_upload_links_blocks_creation_until_endpoint_configured(
    local_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    public_base_url: str | None,
) -> None:
    import re

    from app import config as app_config
    from app.database import SessionLocal
    from app.models import UploadLink

    if public_base_url is None:
        monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    else:
        monkeypatch.setenv("PUBLIC_BASE_URL", public_base_url)
    app_config.get_settings.cache_clear()
    try:
        with SessionLocal() as db:
            count_before = db.query(UploadLink).count()
        resp = local_client.post("/owner/upload-links")
        assert resp.status_code == 200
        with SessionLocal() as db:
            assert db.query(UploadLink).count() == count_before
        # Owner Console must neither mint a credential nor pretend to provide a usable URL.
        warnings = re.findall(
            r'<div\b[^>]*role="alert"[^>]*>(.*?)</div>',
            resp.text,
            flags=re.S,
        )
        warning = next((message for message in warnings if "手机连接地址" in message), "")
        assert 'href="/owner/settings/public-base-url"' in warning
        assert 'disabled aria-disabled="true"' in resp.text
        # A missing or invalid endpoint must not produce a usable credential URL.
        full_urls = re.findall(r"https?://[^\s\"<]+/u/[A-Za-z0-9_\-]+", resp.text)
        assert full_urls == [], f"unexpected full URL without a valid endpoint: {full_urls[:1]}"
    finally:
        app_config.get_settings.cache_clear()


@pytest.mark.parametrize(
    "public_base_url",
    (
        "https://127.1",
        "https://2130706433",
        "https://0177.0.0.1",
        "https://0x7f000001",
        "https://[::ffff:127.0.0.1]",
        "https://%31%32%37.0.0.1",
        "https://[::ffff:192.168.1.10]",
        "https://\uff11\uff12\uff17\u3002\uff10\u3002\uff10\u3002\uff11",
        "https://fa\u00df.de",
        "https://example\u200c.test",
        "https://finance.example.test:0",
    ),
)
def test_owner_upload_links_rejects_ambiguous_endpoint_before_create(
    local_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    public_base_url: str,
) -> None:
    from app import config as app_config
    from app.database import SessionLocal
    from app.models import UploadLink

    monkeypatch.setenv("PUBLIC_BASE_URL", public_base_url)
    app_config.get_settings.cache_clear()
    try:
        with SessionLocal() as db:
            count_before = db.query(UploadLink).count()

        response = local_client.post("/owner/upload-links")

        assert response.status_code == 200
        assert "可供手机访问的 HTTPS 地址" in response.text
        with SessionLocal() as db:
            assert db.query(UploadLink).count() == count_before
    finally:
        app_config.get_settings.cache_clear()


@pytest.mark.parametrize(
    ("channel", "expected", "excluded"),
    [
        ("development", "bootstrap_dev_owner.ps1", "普通修复不会重建身份"),
        ("managed_host", "普通修复不会重建身份", "bootstrap_dev_owner.ps1"),
        ("operator", "联系部署管理员完成初始化", "bootstrap_dev_owner.ps1"),
    ],
)
def test_owner_upload_links_create_uses_deployment_recovery_capability(
    local_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    channel: str,
    expected: str,
    excluded: str,
) -> None:
    from app.routes.owner_console import _upload_links as upload_links_route

    created: list[bool] = []
    monkeypatch.setattr(upload_links_route.svc, "get_default_ledger_id", lambda _db: None)
    monkeypatch.setattr(upload_links_route.svc, "get_owner_account_id", lambda _db: None)
    monkeypatch.setattr(
        upload_links_route.svc,
        "do_create_upload_link",
        lambda *_args, **_kwargs: created.append(True),
    )
    monkeypatch.setattr(
        upload_links_route,
        "get_settings",
        lambda: SimpleNamespace(
            owner_recovery_channel=channel,
            public_base_url="https://finance.example.test",
            ocr_default_timezone="Asia/Shanghai",
        ),
    )

    response = local_client.post("/owner/upload-links")

    assert response.status_code == 200
    assert expected in response.text
    assert excluded not in response.text
    assert created == []


def test_owner_upload_links_create_checks_installation_owner_before_mutation(
    local_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.routes.owner_console import _upload_links as upload_links_route

    created: list[bool] = []
    monkeypatch.setattr(upload_links_route, "installation_owner_state", lambda _db: "recovery_required")
    monkeypatch.setattr(
        upload_links_route.svc,
        "do_create_upload_link",
        lambda *_args, **_kwargs: created.append(True),
    )
    monkeypatch.setattr(
        upload_links_route,
        "get_settings",
        lambda: SimpleNamespace(
            owner_recovery_channel="managed_host",
            public_base_url="https://finance.example.test",
            ocr_default_timezone="Asia/Shanghai",
        ),
    )

    response = local_client.post("/owner/upload-links")

    assert response.status_code == 200
    assert "普通修复不会重建身份" in response.text
    assert created == []


@pytest.mark.parametrize(
    ("channel", "expected", "excluded"),
    [
        ("development", "bootstrap_dev_owner.ps1", "普通修复不会重建身份"),
        ("managed_host", "普通修复不会重建身份", "bootstrap_dev_owner.ps1"),
        ("operator", "联系部署管理员完成初始化", "bootstrap_dev_owner.ps1"),
    ],
)
def test_owner_upload_links_rotate_uses_deployment_recovery_capability(
    local_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    channel: str,
    expected: str,
    excluded: str,
) -> None:
    from app.routes.owner_console import _upload_links as upload_links_route

    rotated: list[bool] = []
    monkeypatch.setattr(upload_links_route.svc, "get_owner_account_id", lambda _db: None)
    monkeypatch.setattr(
        upload_links_route.svc,
        "do_rotate_upload_link",
        lambda *_args, **_kwargs: rotated.append(True),
    )
    monkeypatch.setattr(
        upload_links_route,
        "get_settings",
        lambda: SimpleNamespace(
            owner_recovery_channel=channel,
            public_base_url="https://finance.example.test",
        ),
    )

    response = local_client.post("/owner/upload-links/missing/rotate")

    assert response.status_code == 200
    assert expected in response.text
    assert excluded not in response.text
    assert rotated == []


def test_owner_upload_links_rotate_checks_installation_owner_before_mutation(
    local_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.routes.owner_console import _upload_links as upload_links_route

    rotated: list[bool] = []
    monkeypatch.setattr(upload_links_route, "installation_owner_state", lambda _db: "recovery_required")
    monkeypatch.setattr(
        upload_links_route.svc,
        "do_rotate_upload_link",
        lambda *_args, **_kwargs: rotated.append(True),
    )
    monkeypatch.setattr(
        upload_links_route,
        "get_settings",
        lambda: SimpleNamespace(
            owner_recovery_channel="managed_host",
            public_base_url="https://finance.example.test",
        ),
    )

    response = local_client.post("/owner/upload-links/missing/rotate")

    assert response.status_code == 200
    assert "普通修复不会重建身份" in response.text
    assert rotated == []


@pytest.mark.parametrize(
    "unusable_endpoint",
    (
        "http://127.0.0.1:8000",
        "https://127.1",
        "https://2130706433",
        "https://0177.0.0.1",
        "https://0x7f000001",
        "https://[::ffff:127.0.0.1]",
        "https://%31%32%37.0.0.1",
        "https://[::ffff:192.168.1.10]",
        "https://\uff11\uff12\uff17\u3002\uff10\u3002\uff10\u3002\uff11",
        "https://fa\u00df.de",
        "https://example\u200c.test",
        "https://finance.example.test:0",
    ),
)
def test_owner_upload_link_rotate_preserves_credential_without_phone_usable_endpoint(
    local_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    unusable_endpoint: str,
) -> None:
    import re

    from app import config as app_config
    from app.database import SessionLocal
    from app.models import UploadLink

    monkeypatch.setenv("PUBLIC_BASE_URL", "https://finance.example.test")
    app_config.get_settings.cache_clear()
    try:
        created = local_client.post("/owner/upload-links")
        public_id = re.search(r"/owner/upload-links/([0-9a-f\-]{36})/rotate", created.text)
        assert public_id is not None
        with SessionLocal() as db:
            token_hash = db.query(UploadLink).filter_by(public_id=public_id.group(1)).one().token_hash

        monkeypatch.setenv("PUBLIC_BASE_URL", unusable_endpoint)
        app_config.get_settings.cache_clear()
        response = local_client.post(f"/owner/upload-links/{public_id.group(1)}/rotate")

        assert response.status_code == 200
        assert "可供手机访问的 HTTPS 地址" in response.text
        with SessionLocal() as db:
            assert db.query(UploadLink).filter_by(public_id=public_id.group(1)).one().token_hash == token_hash
    finally:
        app_config.get_settings.cache_clear()


def test_owner_upload_links_reveal_has_copy_button_and_qr_handoff(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one-shot reveal card carries the copy-button + QR handoff markers.

    The full URL itself must stay single-instance in the HTML (pinned by
    ``test_owner_upload_links_create_reveals_once``), so the handoff script
    reads it from the ``[data-upload-handoff-url]`` text content instead of a
    second attribute — re-asserted here with the new markers in place.
    """
    import re

    from app import config as app_config

    monkeypatch.setenv("PUBLIC_BASE_URL", "https://api.zen70.cn")
    app_config.get_settings.cache_clear()
    try:
        resp = local_client.post("/owner/upload-links")
        assert resp.status_code == 200
        assert "data-upload-handoff-url" in resp.text
        assert "data-copy-upload-url" in resp.text
        assert "复制完整 URL" in resp.text
        assert "data-upload-qr-section" in resp.text
        assert "data-upload-qr" in resp.text
        # Scan handoff copy: long-press → 拷贝, never open the POST-only /u URL.
        assert "拷贝" in resp.text
        assert "不要选「打开」" in resp.text
        full_urls = re.findall(r"https://api\.zen70\.cn/u/[^\s\"<]+", resp.text)
        assert len(full_urls) == 1, full_urls
    finally:
        app_config.get_settings.cache_clear()


def test_owner_upload_links_no_handoff_ui_without_public_base_url(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without PUBLIC_BASE_URL the relative path is unusable on iPhone — the
    copy/QR handoff UI must not render around it."""
    from app import config as app_config

    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    app_config.get_settings.cache_clear()
    try:
        resp = local_client.post("/owner/upload-links")
        assert resp.status_code == 200
        assert "data-upload-handoff-url" not in resp.text
        assert "data-copy-upload-url" not in resp.text
        assert "data-upload-qr" not in resp.text
    finally:
        app_config.get_settings.cache_clear()


def test_owner_static_qrcode_vendor_is_self_hosted(local_client: TestClient) -> None:
    """Mirror of test_web_reports_static_echarts_vendor_is_self_hosted for the
    /owner QR encoder: vendored file + license served locally, no CDN."""
    script = local_client.get("/static/shared/vendor/qrcode.js")
    license_file = local_client.get("/static/shared/vendor/qrcode.LICENSE")
    handoff = local_client.get("/static/owner/upload-link-handoff.js")

    assert script.status_code == 200
    assert "QR Code Generator for JavaScript" in script.text[:2000]
    assert "Kazuhiko Arase" in script.text[:2000]
    assert "sourceMappingURL" not in script.text[-2000:]
    assert license_file.status_code == 200
    assert "MIT License" in license_file.text
    assert handoff.status_code == 200
    assert "data-copy-upload-url" in handoff.text
    assert "data-upload-handoff-url" in handoff.text
    assert "cdn.jsdelivr" not in handoff.text
    assert "unpkg.com" not in handoff.text
    # The owner shell loads both via defer — vendor before the handoff binder,
    # so the global `qrcode` exists when the binder runs.
    page = local_client.get("/owner/upload-links")
    assert page.status_code == 200
    vendor_pos = page.text.find("/static/shared/vendor/qrcode.js")
    handoff_pos = page.text.find("/static/owner/upload-link-handoff.js")
    assert vendor_pos != -1
    assert handoff_pos != -1
    assert vendor_pos < handoff_pos


def test_owner_upload_links_expiring_soon_badge(local_client: TestClient) -> None:
    """Active links within 7 days of expiry get the badge-warn countdown;
    fresh 90-day links stay 正常, already-expired keeps 已过期 (no countdown),
    and the extend button reads 续期 (not the old English label)."""
    import re
    from datetime import timedelta

    from app.database import SessionLocal
    from app.models import UploadLink
    from app.services.time_service import now_utc

    create = local_client.post("/owner/upload-links")
    assert create.status_code == 200
    matches = re.findall(r"/owner/upload-links/([0-9a-f\-]{36})/extend", create.text)
    assert matches, create.text
    public_id = matches[0]

    fresh = local_client.get("/owner/upload-links")
    assert "天后过期" not in fresh.text
    assert "续期" in fresh.text
    assert "Extend" not in fresh.text

    with SessionLocal() as db:
        link = db.query(UploadLink).filter(UploadLink.public_id == public_id).one()
        link.expires_at = now_utc() + timedelta(days=3)
        db.commit()

    soon = local_client.get("/owner/upload-links")
    assert "badge-warn" in soon.text
    assert "3 天后过期" in soon.text

    with SessionLocal() as db:
        link = db.query(UploadLink).filter(UploadLink.public_id == public_id).one()
        link.expires_at = now_utc() - timedelta(days=1)
        db.commit()

    expired = local_client.get("/owner/upload-links")
    assert "已过期" in expired.text
    assert "天后过期" not in expired.text


def test_owner_diagnostics_page_opens(local_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routes.owner_console import _diagnostics

    cfg = SimpleNamespace(ocr_provider="empty", ocr_auto_run=True, enable_http_bootstrap=False,
        max_upload_size_mb=12, api_key="PRIVATE_DIAGNOSTIC_KEY", upload_dir="PRIVATE_HOST_PATH")
    monkeypatch.setattr(_diagnostics, "get_settings", lambda: cfg)
    resp = local_client.get("/owner/diagnostics")
    assert resp.status_code == 200
    assert "诊断" in resp.text
    assert "本次读取完成" in resp.text
    assert "目录存在不代表可写或原件完整" in resp.text
    assert "配置已保存不代表识别已成功" in resp.text
    download = local_client.get("/owner/diagnostics?download=true")
    assert download.status_code == 200
    assert download.headers["content-type"].startswith("application/json")
    assert download.headers["content-disposition"].startswith("attachment;")
    assert download.headers["cache-control"] == "no-store"
    data = download.json()
    assert data["database_reads"] == "completed"
    assert data["recognition_configuration"] == {"provider": "empty", "automatic": True, "max_upload_size_mb": 12}
    assert "PRIVATE_DIAGNOSTIC_KEY" not in download.text
    assert "PRIVATE_HOST_PATH" not in download.text
    assert "account_name" not in data
    assert "ledger_name" not in data
    cfg.ocr_auto_run = False
    assert local_client.get("/owner/diagnostics?download=true").json()["recognition_configuration"]["automatic"] is False


def test_owner_settings_page_opens(local_client: TestClient) -> None:
    resp = local_client.get("/owner/settings")
    assert resp.status_code == 200
    assert "公网域名" in resp.text
    # secondary nav must be present
    assert "/owner/settings/public-base-url" in resp.text
    assert "/owner/settings/security" in resp.text
    assert "/owner/settings/api" in resp.text


@pytest.mark.currency_binding_unbound
def test_owner_recovery_pages_remain_available_during_currency_adoption(
    local_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import currency_binding_service
    from app.services.currency_binding_service import CurrencyCapability

    adoption = CurrencyCapability(
        state="ADOPTION_REQUIRED",
        home_currency_code=None,
        minor_unit_exponent=None,
        rounding_mode=None,
        currency_contract_version=1,
        binding_revision=0,
        minimum_writable_currency_contract=1,
        health="adoption_required",
        initialization_offer=None,
    )
    monkeypatch.setattr(
        currency_binding_service,
        "get_capability",
        lambda _db: adoption,
    )

    for path in (
        "/owner",
        "/owner/diagnostics",
        "/owner/settings",
        "/owner/pairing",
    ):
        response = local_client.get(path)
        assert response.status_code == 200, f"{path}: {response.text}"


def test_owner_ai_advisor_panel_opens(local_client: TestClient) -> None:
    import re

    response = local_client.get("/owner/ai-advisor")
    assert response.status_code == 200
    assert "AI 预算顾问" in response.text
    assert "/owner/ai-advisor/settings" in response.text
    active_link = re.search(r'<a\b([^>]*)>设置</a>', response.text)
    assert active_link is not None
    attributes = dict(re.findall(r'([\w-]+)="([^"]*)"', active_link.group(1)))
    assert attributes["href"] == "/owner/settings"
    assert "is-active" in attributes["class"].split()
    assert attributes["aria-current"] == "page"


def test_owner_ai_advisor_confirmation_updates_runtime_projection(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from app import config as app_config
    from app.services import runtime_settings_service as rss

    projection = (tmp_path / "runtime-settings.json").resolve()
    monkeypatch.setattr(rss, "_SETTINGS_PATH", projection)
    monkeypatch.setattr(rss, "_SERVICE_OWNED", False)
    monkeypatch.setattr(app_config, "RUNTIME_SETTINGS_PATH", projection)
    monkeypatch.setattr(app_config, "_RUNTIME_SETTINGS_SERVICE_OWNED", False)
    with _isolated_runtime_setting(
        monkeypatch,
        "BUDGET_ADVISOR_OWNER_CONFIRMED",
        "false",
    ):
        import re

        assert local_client.post("/owner/ai-advisor/settings", data={"provider": "openai_compat",
            "base_url": "http://127.0.0.1:1234/v1", "model": "local-model"}).status_code == 200
        revision = re.search(r'name="connection_revision" value="([^"]+)"', local_client.get("/owner/ai-advisor").text)
        assert revision is not None
        response = local_client.post(
            "/owner/ai-advisor/confirmation",
            data={"confirmed": "on", "connection_revision": revision.group(1)},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert json.loads(projection.read_text(encoding="utf-8"))["budget_advisor_owner_confirmed"] is True
        assert app_config.get_settings().budget_advisor_owner_confirmed is True


def test_owner_algorithm_versions_inventory_and_withdraw(
    local_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy.exc import SQLAlchemyError

    from app.database import SessionLocal
    from app.models import AlgorithmDecision
    from app.services.learning_service import DecisionDraft, record_decision

    with SessionLocal() as db:
        decision = record_decision(
            db,
            DecisionDraft(
                tenant_id="owner",
                decision_type="category_suggestion",
                algorithm_version="category-history-v1",
                subject_kind="expense",
                subject_id=1,
                payload={"category": "餐饮"},
            ),
        )
        db.commit()
        decision_id = decision.id

    page = local_client.get("/owner/algorithm-versions")
    assert page.status_code == 200
    assert "建议版本" in page.text
    assert "category-history-v1" in page.text
    assert "/owner/algorithm-versions/withdraw" in page.text

    def unavailable(*args, **kwargs):
        raise SQLAlchemyError("isolated withdrawal failure")

    with monkeypatch.context() as patch:
        patch.setattr("app.routes.owner_console._algorithm_versions.withdraw_algorithm_version", unavailable)
        failed = local_client.post("/owner/algorithm-versions/withdraw", data={
            "ledger_id": "owner", "decision_type": "category_suggestion", "algorithm_version": "category-history-v1",
        })
    assert failed.status_code == 500
    assert "未能确认撤回结果" in failed.text
    assert 'name="ledger_id" value="owner"' in failed.text
    with SessionLocal() as db:
        assert db.get(AlgorithmDecision, decision_id).status == "active"

    response = local_client.post(
        "/owner/algorithm-versions/withdraw",
        data={
            "decision_type": "category_suggestion",
            "algorithm_version": "category-history-v1",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/owner/algorithm-versions?ledger_id=owner#algorithm-history"

    with SessionLocal() as db:
        row = db.get(AlgorithmDecision, decision_id)
        assert row is not None
        assert row.status == "withdrawn"


def test_owner_current_algorithm_version_comes_from_runtime_registry(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    from app.services.learning_service import ALGORITHM_TYPES, CATEGORY_SUGGESTION

    entry = replace(CATEGORY_SUGGESTION, current_version="category-current-build")
    monkeypatch.setitem(ALGORITHM_TYPES, entry.decision_type, entry)
    for path in ("/owner/algorithm-versions", "/owner/learning-maintenance"):
        page = local_client.get(path)
        assert page.status_code == 200
        assert "category-current-build" in page.text
        assert "分类建议" in page.text


def test_paused_pair_generation_preserves_shown_advice_and_manual_review(local_client, identity):
    from app.database import SessionLocal
    from app.models import AlgorithmDecision
    from app.services.learning_service import DUPLICATE_CANDIDATE
    from tests.test_pending_suggestions import _pending_notification

    client = local_client
    _pending_notification(client, identity=identity, merchant="暂停配对验证店")
    subject = _pending_notification(client, identity=identity, merchant="暂停配对验证店")
    detail = client.get(f"/api/expenses/{subject}", headers=identity.app_headers).json()
    assert detail["duplicate_candidates"]
    policy = {"ledger_id": "owner", "decision_type": "duplicate_candidate", "algorithm_version": DUPLICATE_CANDIDATE.current_version}
    response = client.post("/owner/algorithm-versions/policy", data={**policy, "axis": "new_suggestions", "enabled": "false"})
    assert response.status_code == 200
    with SessionLocal() as db:
        original_count = db.query(AlgorithmDecision).count()
    retained = client.get(f"/api/expenses/{subject}", headers=identity.app_headers).json()
    assert retained["duplicate_candidates"] == detail["duplicate_candidates"]
    newer = _pending_notification(client, identity=identity, merchant="暂停配对验证店")
    assert client.get(f"/api/expenses/{newer}", headers=identity.app_headers).json()["duplicate_candidates"] == []
    with SessionLocal() as db:
        assert db.query(AlgorithmDecision).count() == original_count
    assert client.post("/owner/algorithm-versions/withdraw", data=policy).status_code == 200
    withdrawn = client.get(f"/api/expenses/{subject}", headers=identity.app_headers).json()
    assert withdrawn["duplicate_candidates"] == []
    assert (withdrawn["duplicate_of_id"], withdrawn["amount_cents"], withdrawn["status"]) == (
        detail["duplicate_of_id"], detail["amount_cents"], "pending")


def test_learning_controls_stop_new_work_preserve_existing_advice_and_isolate_feedback(local_client, identity):
    from app.database import SessionLocal
    from app.models import Expense, LedgerLearningEvent
    from app.services.learning_service import CATEGORY_SUGGESTION, compute_category_suggestion
    from app.services.learning_service._source_eligibility import feedback_impact_preview
    from tests.test_pending_suggestions import _confirmed, _pending_notification

    client = local_client
    merchant = "独立开关核对店"
    for day in (1, 2, 3):
        _confirmed(client, identity=identity, merchant=merchant, category="餐饮", day=day)
    rejected_ids = []
    for _ in range(2):
        expense_id = _pending_notification(client, identity=identity, merchant=merchant)
        detail = client.get(f"/api/expenses/{expense_id}", headers=identity.app_headers).json()
        decision_id = detail["category_suggestion"]["decision_public_id"]
        response = client.post(f"/api/expenses/{expense_id}/suggestions/{decision_id}/reject", headers=identity.app_headers)
        assert response.status_code == 200, response.text
        rejected_ids.append(expense_id)
    third = _pending_notification(client, identity=identity, merchant=merchant)
    assert client.get(f"/api/expenses/{third}", headers=identity.app_headers).json()["category_suggestion"] is None
    policy = {"ledger_id": "owner", "decision_type": "category_suggestion", "algorithm_version": CATEGORY_SUGGESTION.current_version}
    with SessionLocal() as db:
        facts = [(row.id, row.category, row.amount_cents, row.status, row.row_version) for row in db.query(Expense).order_by(Expense.id)]
        original = db.query(LedgerLearningEvent).filter_by(subject_id=rejected_ids[0]).one()
        event_id, original_payload = original.public_id, original.after_payload
    response = client.post("/owner/algorithm-versions/policy", data={**policy, "axis": "training", "enabled": "false"})
    assert response.status_code == 200 and "已隔离" in response.text
    with SessionLocal() as db:
        assert feedback_impact_preview(db, tenant_id="owner")["quarantined"] == 2
    third_advice = client.get(f"/api/expenses/{third}", headers=identity.app_headers).json()["category_suggestion"]
    assert third_advice is not None
    response = client.post("/owner/algorithm-versions/policy", data={**policy, "axis": "new_suggestions", "enabled": "false"})
    assert response.status_code == 200
    # Pausing computation does not silently withdraw already displayed advice.
    assert client.get(f"/api/expenses/{third}", headers=identity.app_headers).json()["category_suggestion"] == third_advice
    with SessionLocal() as db:
        assert compute_category_suggestion(db, tenant_id="owner", merchant=merchant) is None
        assert [(row.id, row.category, row.amount_cents, row.status, row.row_version) for row in db.query(Expense).order_by(Expense.id)] == facts
    response = client.post("/owner/algorithm-versions/withdraw", data=policy)
    assert response.status_code == 200
    assert client.get(f"/api/expenses/{third}", headers=identity.app_headers).json()["category_suggestion"] is None
    response = client.post("/owner/algorithm-versions/policy", data={**policy, "axis": "training", "enabled": "true"})
    assert response.status_code == 200
    for _ in range(2):
        response = client.post("/owner/algorithm-versions/withdraw-feedback", data={"ledger_id": "owner", "event_public_id": event_id})
        assert response.status_code == 200, response.text
    response = client.post("/owner/algorithm-versions/policy", data={**policy, "axis": "new_suggestions", "enabled": "true"})
    assert response.status_code == 200
    fourth = _pending_notification(client, identity=identity, merchant=merchant)
    assert client.get(f"/api/expenses/{fourth}", headers=identity.app_headers).json()["category_suggestion"] is not None
    with SessionLocal() as db:
        original = db.query(LedgerLearningEvent).filter_by(public_id=event_id).one()
        assert original.after_payload == original_payload
        withdrawal = db.query(LedgerLearningEvent).filter_by(event_type="withdraw").one()
        assert withdrawal.actor_account_id is None  # The local Owner did not impersonate the original member.
        assert json.loads(withdrawal.after_payload)["_withdraws_event_public_id"] == event_id
        retained = [(row.id, row.category, row.amount_cents, row.status, row.row_version) for row in db.query(Expense).filter(Expense.id != fourth).order_by(Expense.id)]
        assert retained == facts


def test_owner_settings_subpages_open(local_client: TestClient) -> None:
    for slug in ("recognition", "public-base-url", "security", "api", "about"):
        resp = local_client.get(f"/owner/settings/{slug}")
        assert resp.status_code == 200, f"/owner/settings/{slug} failed"


def test_owner_settings_api_inspector_lists_owner_routes(local_client: TestClient) -> None:
    resp = local_client.get("/owner/settings/api")
    assert resp.status_code == 200
    # at least one Owner Console path and one /api/admin path appear
    assert "/owner/devices" in resp.text
    assert "/api/admin" in resp.text


def test_owner_rule_application_audit_is_read_only_and_ledger_scoped(
    local_client: TestClient,
) -> None:
    from app.database import SessionLocal
    from app.models import Account, Ledger, RuleApplicationBatch
    from app.services.time_service import now_utc

    with SessionLocal() as db:
        external = Account(display_name="外部账号", created_at=now_utc())
        db.add(external)
        db.flush()
        db.add(
            Ledger(
                id=-100,
                ledger_id="external_first",
                name="外部账本",
                owner_account_id=external.id,
                created_at=now_utc(),
            )
        )
        db.flush()
        db.add(
            RuleApplicationBatch(
                public_id="00000000-0000-0000-0000-000000000000",
                tenant_id="external_first",
                status="applied_confirmed",
                pending_scanned=99,
                changed_count=99,
                created_at=now_utc(),
            )
        )
        db.add(
            RuleApplicationBatch(
                public_id="11111111-1111-1111-1111-111111111111",
                tenant_id="owner",
                status="applied_confirmed",
                pending_scanned=12,
                changed_count=3,
                created_at=now_utc(),
            )
        )
        db.add(
            RuleApplicationBatch(
                public_id="22222222-2222-2222-2222-222222222222",
                tenant_id="tester_1",
                status="rolled_back",
                pending_scanned=8,
                changed_count=2,
                created_at=now_utc(),
                rolled_back_at=now_utc(),
            )
        )
        db.commit()

    owner_page = local_client.get("/owner/rule-applications?ledger_id=owner")
    assert owner_page.status_code == 200
    assert "规则应用审计" in owner_page.text
    assert "已应用历史" in owner_page.text
    assert "11111111-1111-1111-1111-111111111111" in owner_page.text
    assert "22222222-2222-2222-2222-222222222222" not in owner_page.text
    assert "/rollback" not in owner_page.text
    assert 'method="post"' not in owner_page.text.lower()

    gray_page = local_client.get("/owner/rule-applications?ledger_id=tester_1")
    assert gray_page.status_code == 200
    assert "22222222-2222-2222-2222-222222222222" in gray_page.text
    assert "11111111-1111-1111-1111-111111111111" not in gray_page.text

    dashboard = local_client.get("/owner")
    assert dashboard.status_code == 200
    assert "规则应用审计" in dashboard.text
    assert "/owner/rule-applications" in dashboard.text
    assert "00000000-0000-0000-0000-000000000000" not in dashboard.text
    assert "ledger_id=external_first" not in dashboard.text

    forbidden = local_client.get("/owner/rule-applications?ledger_id=external_first")
    assert forbidden.status_code == 403


def test_owner_dashboard_counts_visible_ledgers_only(local_client: TestClient) -> None:
    from app.database import SessionLocal
    from app.models import Account, Expense, Ledger
    from app.services import owner_console_service as svc
    from app.services.time_service import now_utc

    with SessionLocal() as db:
        baseline = svc.get_index_vm(db)
        now = now_utc()
        external = Account(display_name="外部统计账号", created_at=now)
        db.add(external)
        db.flush()
        db.add(
            Ledger(
                id=-101,
                ledger_id="external_dashboard_counts",
                name="外部统计账本",
                owner_account_id=external.id,
                created_at=now,
            )
        )
        db.flush()
        db.add_all(
            [
                Expense(
                    tenant_id="external_dashboard_counts",
                    amount_cents=100,
                    merchant="外部待确认",
                    status="pending",
                    created_at=now,
                    updated_at=now,
                ),
                Expense(
                    tenant_id="external_dashboard_counts",
                    amount_cents=200,
                    merchant="外部已入账",
                    status="confirmed",
                    created_at=now,
                    updated_at=now,
                    confirmed_at=now,
                ),
            ]
        )
        db.commit()

    with SessionLocal() as db:
        after = svc.get_index_vm(db)

    assert after.pending_count == baseline.pending_count
    assert after.confirmed_count == baseline.confirmed_count

    dashboard = local_client.get("/owner")
    assert dashboard.status_code == 200
    assert "外部统计账本" not in dashboard.text


def test_owner_dashboard_renders_unconfigured_budget_status(local_client: TestClient) -> None:
    body = local_client.get("/owner").text
    assert "预算状态" in body
    assert "未配置" in body
    assert 'name="ledger_id" value="owner"' in body
    assert 'name="next" value="/web/budgets?month=' in body


def test_owner_dashboard_budget_status_uses_primary_visible_ledger(
    local_client: TestClient,
    *,
    identity,
) -> None:
    from app.services.time_service import current_month

    month = current_month("Asia/Shanghai")
    created = local_client.post(
        "/api/expenses/manual",
        headers=identity.app_headers,
        json={
            "client_ref": str(uuid4()),
            "home_currency_code": "CNY", "amount_cents": 12000,
            "merchant": "预算状态餐饮",
            "category": "餐饮",
            "expense_time": f"{month}-05T12:00:00Z",
        },
    )
    assert created.status_code == 200, created.json()
    budget = local_client.put(
        f"/api/budgets/monthly/{month}?timezone=Asia/Shanghai",
        headers={**identity.app_headers, "Idempotency-Key": str(uuid4())},
        json={"home_currency_code": "CNY", "expected_row_version": None,
            "total_amount_cents": 100000,
            "category_budgets": [{"category": "餐饮", "amount_cents": 10000}],
        },
    )
    assert budget.status_code == 200, budget.json()

    body = local_client.get("/owner").text
    assert "预算状态" in body
    assert "¥1000.00" in body
    assert "¥120.00" in body
    assert "¥880.00" in body
    assert "12%" in body
    assert "分类超支" in body
    assert 'name="ledger_id" value="owner"' in body
    assert f'name="next" value="/web/budgets?month={month}"' in body


def test_owner_dashboard_budget_status_hides_external_ledger_budget(
    local_client: TestClient,
) -> None:
    from app.database import SessionLocal
    from app.models import Account, Budget, Ledger
    from app.services.time_service import current_month, now_utc

    month = current_month("Asia/Shanghai")
    with SessionLocal() as db:
        now = now_utc()
        external = Account(display_name="外部预算账号", created_at=now)
        db.add(external)
        db.flush()
        db.add(
            Ledger(
                id=-109,
                ledger_id="external_budget_status",
                name="外部预算账本",
                owner_account_id=external.id,
                created_at=now,
            )
        )
        db.flush()
        db.add(
            Budget(home_currency_code="CNY",
                tenant_id="external_budget_status",
                month=month,
                total_amount_cents=999999,
                created_at=now,
                updated_at=now,
            )
        )
        db.commit()

    body = local_client.get("/owner").text
    assert "预算状态" in body
    assert "外部预算账本" not in body
    assert "9999.99" not in body


def test_owner_upload_links_default_and_list_are_ledger_scoped(
    local_client: TestClient,
    phone_mobile_endpoint,
) -> None:
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import Account, Ledger, LedgerMember, UploadLink
    from app.services import owner_console_service as svc
    from app.services.admin_service import create_upload_link
    from app.services.time_service import now_utc

    with SessionLocal() as db:
        now = now_utc()
        external = Account(display_name="外部上传账号", created_at=now)
        db.add(external)
        db.flush()
        db.add(
            Ledger(
                id=-102,
                ledger_id="external_upload_first",
                name="外部上传账本",
                owner_account_id=external.id,
                created_at=now,
            )
        )
        db.flush()
        db.add(
            LedgerMember(
                ledger_id="external_upload_first",
                account_id=external.id,
                role="owner",
                created_at=now,
            )
        )
        db.flush()
        create_upload_link(
            db,
            ledger_id="external_upload_first",
            admin_account_id=external.id,
            default_timezone="Asia/Shanghai",
            auth=None,
        )
        visible_ids = {ledger.ledger_id for ledger in svc.list_console_ledger_choices(db)}
        before_ids = set(db.scalars(select(UploadLink.public_id)).all())

    list_page = local_client.get("/owner/upload-links")
    assert list_page.status_code == 200
    assert "外部上传账本" not in list_page.text

    created = local_client.post("/owner/upload-links")
    assert created.status_code == 200

    with SessionLocal() as db:
        created_links = [
            link
            for link in db.scalars(select(UploadLink).order_by(UploadLink.id.asc())).all()
            if link.public_id not in before_ids
        ]

    assert len(created_links) == 1
    assert created_links[0].ledger_id in visible_ids
    assert created_links[0].ledger_id != "external_upload_first"


def test_owner_settings_page_remote_rejected(client: TestClient) -> None:
    resp = client.get("/owner/settings")
    assert resp.status_code == 403


def test_owner_settings_save_public_base_url_writes_runtime_projection(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from app import config as app_config
    from app.services import runtime_settings_service as rss

    projection = (tmp_path / "runtime-settings.json").resolve()
    monkeypatch.setattr(rss, "_SETTINGS_PATH", projection)
    monkeypatch.setattr(rss, "_SERVICE_OWNED", False)
    monkeypatch.setattr(app_config, "RUNTIME_SETTINGS_PATH", projection)
    monkeypatch.setattr(app_config, "_RUNTIME_SETTINGS_SERVICE_OWNED", False)
    with _isolated_runtime_setting(monkeypatch, "PUBLIC_BASE_URL", ""):
        rss.update_public_base_url("https://before.example.test")
        original_projection = projection.read_bytes()

        def unavailable(*args, **kwargs):
            raise OSError("isolated settings storage unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(rss, "patch_runtime_settings", unavailable)
            failed = local_client.post(
                "/owner/settings/public-base-url", data={"public_base_url": "https://draft.example.test"},
            )
        assert failed.status_code == 503
        assert 'value="https://draft.example.test"' in failed.text
        saved_address = re.search(r"<dt>当前已保存地址</dt><dd><code>([^<]*)</code>", failed.text)
        assert saved_address is not None
        assert saved_address.group(1) == "https://before.example.test"
        assert "公网连接仍需单独检查" not in failed.text
        assert projection.read_bytes() == original_projection
        resp = local_client.post(
            "/owner/settings/public-base-url",
            data={"public_base_url": "https://api.zen70.cn/"},  # trailing slash dropped
        )
        assert resp.status_code == 200
        assert "已保存" in resp.text
        payload = json.loads(projection.read_text(encoding="utf-8"))
        assert payload["public_base_url"] == "https://api.zen70.cn"
        # cache must be refreshed so subsequent reads see the new value
        assert app_config.get_settings().public_base_url == "https://api.zen70.cn"


def test_owner_settings_rejects_missing_scheme(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from app import config as app_config
    from app.services import runtime_settings_service as rss

    projection = (tmp_path / "runtime-settings.json").resolve()
    monkeypatch.setattr(rss, "_SETTINGS_PATH", projection)
    monkeypatch.setattr(rss, "_SERVICE_OWNED", False)
    monkeypatch.setattr(app_config, "RUNTIME_SETTINGS_PATH", projection)
    monkeypatch.setattr(app_config, "_RUNTIME_SETTINGS_SERVICE_OWNED", False)
    app_config.get_settings.cache_clear()
    try:
        resp = local_client.post(
            "/owner/settings/public-base-url",
            data={"public_base_url": "api.zen70.cn"},
        )
        assert resp.status_code == 200
        assert "http://" in resp.text or "https://" in resp.text
        assert 'value="api.zen70.cn"' in resp.text
        # nothing was written
        assert not projection.exists()
    finally:
        app_config.get_settings.cache_clear()


def test_owner_delete_upload_link_requires_revoke_first(
    local_client: TestClient,
    phone_mobile_endpoint,
) -> None:
    create = local_client.post("/owner/upload-links")
    assert create.status_code == 200
    import re

    pids = re.findall(r"/upload-links/([0-9a-f\-]{36})/(?:rotate|revoke)", create.text)
    assert pids, "expected at least one public_id in the rendered list"
    pid = pids[0]
    # Active link cannot be deleted; service raises invalid_request 409.
    resp = local_client.post(f"/owner/upload-links/{pid}/delete", follow_redirects=False)
    assert resp.status_code == 409


def test_owner_delete_upload_link_after_revoke(
    local_client: TestClient,
    phone_mobile_endpoint,
) -> None:
    create = local_client.post("/owner/upload-links")
    assert create.status_code == 200
    import re

    pids = re.findall(r"/upload-links/([0-9a-f\-]{36})/(?:rotate|revoke)", create.text)
    assert pids
    pid = pids[0]
    rev = local_client.post(f"/owner/upload-links/{pid}/revoke", follow_redirects=False)
    assert rev.status_code in (200, 303)
    delete = local_client.post(f"/owner/upload-links/{pid}/delete", follow_redirects=False)
    assert delete.status_code in (200, 303)
    # Subsequent delete must 404 (link no longer exists).
    again = local_client.post(f"/owner/upload-links/{pid}/delete", follow_redirects=False)
    assert again.status_code == 404


def test_private_status_owner_console_status_not_unimplemented(client: TestClient, *, identity) -> None:
    resp = client.get("/api/status/private", headers=identity.app_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("owner_console_status") not in {None, "not-implemented"}


# ── v0.3-rc1-preflight: Host-header hardening ───────────────────────────────


class _FakeClient:
    def __init__(self, host: str) -> None:
        self.host = host


class _FakeRequest:
    """Minimal stand-in for Starlette ``Request`` used to exercise the
    network boundary helper. We avoid spinning up the full ASGI stack so we
    can vary the TCP peer address (which Starlette's TestClient pins to
    ``testclient``)."""

    def __init__(self, peer: str | None, host_header: str) -> None:
        self.client = _FakeClient(peer) if peer is not None else None
        self.headers = {"host": host_header}


def test_owner_console_local_peer_local_host_allowed() -> None:
    from app.network_boundary import require_owner_console_local

    require_owner_console_local(_FakeRequest("127.0.0.1", "127.0.0.1:8000"))
    require_owner_console_local(_FakeRequest("127.0.0.1", "localhost:8000"))
    require_owner_console_local(_FakeRequest("::1", "[::1]:8000"))


def test_owner_console_local_peer_public_host_rejected() -> None:
    """Cloudflare Tunnel forwards public traffic to 127.0.0.1, so loopback
    peer alone must not grant access. The Host header has to also look
    local, otherwise the boundary rejects with 403."""
    from app.errors import AppError
    from app.network_boundary import require_owner_console_local

    with pytest.raises(AppError) as excinfo:
        require_owner_console_local(_FakeRequest("127.0.0.1", "api.zen70.cn"))
    assert excinfo.value.status_code == 403


def test_owner_console_remote_peer_rejected() -> None:
    from app.errors import AppError
    from app.network_boundary import require_owner_console_local

    with pytest.raises(AppError):
        require_owner_console_local(_FakeRequest("203.0.113.5", "127.0.0.1:8000"))
    with pytest.raises(AppError):
        require_owner_console_local(_FakeRequest("testclient", "testserver"))


# ── PUBLIC_BASE_URL origin-only validation ───────────────────────────────────


@pytest.mark.parametrize(
    "bad_url,expect_fragment",
    [
        ("https://api.example.com/foo", "路径"),
        ("https://api.example.com/foo/", "路径"),
        ("https://api.example.com?x=1", "查询"),
        ("https://api.example.com#abc", "片段"),
        ("https://", "主机"),
        # http:// + public host: upload_key is a credential — refuse downgrade
        ("http://api.example.com", "https"),
        ("http://api.zen70.cn:8000", "https"),
    ],
)
def test_owner_settings_rejects_non_origin_url(
    local_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    bad_url: str,
    expect_fragment: str,
) -> None:
    from app import config as app_config
    from app.services import runtime_settings_service as rss

    projection = (tmp_path / "runtime-settings.json").resolve()
    monkeypatch.setattr(rss, "_SETTINGS_PATH", projection)
    monkeypatch.setattr(rss, "_SERVICE_OWNED", False)
    monkeypatch.setattr(app_config, "RUNTIME_SETTINGS_PATH", projection)
    monkeypatch.setattr(app_config, "_RUNTIME_SETTINGS_SERVICE_OWNED", False)
    app_config.get_settings.cache_clear()
    try:
        resp = local_client.post(
            "/owner/settings/public-base-url",
            data={"public_base_url": bad_url},
        )
        assert resp.status_code == 200, resp.text
        assert expect_fragment in resp.text, f"Expected error hint '{expect_fragment}' not found for input {bad_url!r}"
        assert f'value="{escape(bad_url, quote=True)}"' in resp.text
        assert not projection.exists()
    finally:
        app_config.get_settings.cache_clear()


def test_owner_settings_service_editable_keys_are_explicit() -> None:
    """_EDITABLE_KEYS is the reviewed Owner Console runtime-edit surface."""
    from app.services.runtime_settings_service import _EDITABLE_KEYS

    # Model permission now requires the connection-bound confirmation command;
    # the generic setting writer must no longer bypass that check.
    assert frozenset({"PUBLIC_BASE_URL", "RECOGNITION_PIPELINE"}) == _EDITABLE_KEYS, (
        f"_EDITABLE_KEYS should contain only reviewed keys, got: {_EDITABLE_KEYS}"
    )


def test_owner_recognition_settings_update_the_runtime_pipeline(
    local_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    from app import config as app_config
    from app.services import runtime_settings_service as rss

    projection = (tmp_path / "runtime-settings.json").resolve()
    monkeypatch.setattr(rss, "_SETTINGS_PATH", projection)
    monkeypatch.setattr(rss, "_SERVICE_OWNED", False)
    monkeypatch.setattr(app_config, "RUNTIME_SETTINGS_PATH", projection)
    monkeypatch.setattr(app_config, "_RUNTIME_SETTINGS_SERVICE_OWNED", False)
    app_config.reset_settings_cache()
    try:
        response = local_client.post(
            "/owner/settings/recognition",
            data={
                "ocr_provider": "local_llm",
                "ocr_auto_run": "on",
                "ocr_fallback_provider": "empty",
                "ocr_min_confidence": "0.72",
                "ocr_default_timezone": "Asia/Shanghai",
                "local_llm_base_url": "http://127.0.0.1:1234/v1",
                "local_llm_model": "qwen2.5-vl",
                "local_llm_timeout_seconds": "45",
                "local_llm_max_concurrent": "1",
                "local_llm_queue_timeout_seconds": "3",
                "debt_bill_provider": "local_llm",
            },
        )

        assert response.status_code == 200
        assert "已保存" in response.text
        payload = json.loads(projection.read_text(encoding="utf-8"))
        assert payload["recognition"]["ocr_provider"] == "local_llm"
        assert payload["recognition"]["ocr_auto_run"] is True
        assert payload["recognition"]["debt_bill_provider"] == "local_llm"
        settings = app_config.get_settings()
        assert settings.ocr_provider == "local_llm"
        assert settings.ocr_auto_run is True
        assert settings.local_llm_model == "qwen2.5-vl"
        assert settings.debt_bill_provider == "local_llm"
    finally:
        app_config.reset_settings_cache()


def test_owner_recognition_settings_reject_remote_model_and_preserve_draft(
    local_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    from app import config as app_config
    from app.services import runtime_settings_service as rss

    projection = (tmp_path / "runtime-settings.json").resolve()
    monkeypatch.setattr(rss, "_SETTINGS_PATH", projection)
    monkeypatch.setattr(rss, "_SERVICE_OWNED", False)
    monkeypatch.setattr(app_config, "RUNTIME_SETTINGS_PATH", projection)
    monkeypatch.setattr(app_config, "_RUNTIME_SETTINGS_SERVICE_OWNED", False)
    app_config.reset_settings_cache()
    try:
        response = local_client.post(
            "/owner/settings/recognition",
            data={
                "ocr_provider": "local_llm",
                "ocr_auto_run": "on",
                "ocr_fallback_provider": "empty",
                "ocr_min_confidence": "0.72",
                "ocr_default_timezone": "Asia/Shanghai",
                "local_llm_base_url": "https://models.example/v1",
                "local_llm_model": "keep-this-draft",
                "local_llm_timeout_seconds": "45",
                "local_llm_max_concurrent": "1",
                "local_llm_queue_timeout_seconds": "3",
                "debt_bill_provider": "empty",
            },
        )

        assert response.status_code == 200
        assert "本机" in response.text
        assert "https://models.example/v1" in response.text
        assert "keep-this-draft" in response.text
        assert "手动核对" in response.text
        assert "自动使用本机视觉模型" not in response.text
        assert not projection.exists()
    finally:
        app_config.reset_settings_cache()


def test_owner_settings_trailing_slash_stripped(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Trailing slash should be stripped; path /foo should be rejected."""
    from app import config as app_config
    from app.services import runtime_settings_service as rss

    projection = (tmp_path / "runtime-settings.json").resolve()
    monkeypatch.setattr(rss, "_SETTINGS_PATH", projection)
    monkeypatch.setattr(rss, "_SERVICE_OWNED", False)
    monkeypatch.setattr(app_config, "RUNTIME_SETTINGS_PATH", projection)
    monkeypatch.setattr(app_config, "_RUNTIME_SETTINGS_SERVICE_OWNED", False)
    with _isolated_runtime_setting(monkeypatch, "PUBLIC_BASE_URL", ""):
        # bare trailing slash (no path segment) is accepted and stripped
        resp = local_client.post(
            "/owner/settings/public-base-url",
            data={"public_base_url": "https://api.example.com/"},
        )
        assert resp.status_code == 200
        payload = json.loads(projection.read_text(encoding="utf-8"))
        assert payload["public_base_url"] == "https://api.example.com"
