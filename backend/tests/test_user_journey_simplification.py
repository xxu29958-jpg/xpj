"""Regression and invariant tests for user-journey interaction simplifications (J1-J5)."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Iterator
from datetime import date, timedelta

import pytest
from sqlalchemy import func, select

from app.database import SessionLocal
from app.middleware.csrf import CSRF_COOKIE_NAME
from app.models import (
    AccountMovement,
    BackgroundTask,
    Expense,
    FinancialAccount,
    LedgerLearningEvent,
)
from app.routes.web_auth import SESSION_COOKIE_NAME
from app.services.currency_binding_service import resolve_write_capability
from app.services.expense_accounting_time_service import refresh_legacy_expense_time
from app.services.pending_review_bulk_service import SKIP_REASON_STALE, apply_review_bulk
from app.services.time_service import now_utc
from tests._local_web_identity_support import (
    _connect_local_session,
    _InstalledWeb,
    installed_web_setup,
)
from tests._web_native_form_support import _hidden_fields

pytestmark = [pytest.mark.real_db, pytest.mark.currency_binding_unbound]


@pytest.fixture()
def installed_web() -> Iterator[_InstalledWeb]:
    yield from installed_web_setup()


def _unescaped_hidden_fields(page_html: str) -> dict[str, str]:
    return {k: html.unescape(v) for k, v in _hidden_fields(page_html).items()}


def test_j1_expired_ledger_switch_preserves_valid_target_and_ignores_foreign_hint(
    installed_web: _InstalledWeb,
) -> None:
    login_page = installed_web.browser.get("/web/auth/login")
    csrf_cookie = login_page.cookies.get(CSRF_COOKIE_NAME) or installed_web.browser.cookies.get(CSRF_COOKIE_NAME)
    csrf_token = re.search(r'name="csrf_token" value="([^"]+)"', login_page.text).group(1)

    resp = installed_web.browser.post(
        "/web/auth/ledgers",
        data={
            "csrf_token": csrf_token,
            "ledger_id": installed_web.shared_ledger_id,
            "next": "/web/pending",
        },
        headers={
            "Cookie": f"{CSRF_COOKIE_NAME}={csrf_cookie}",
            "Origin": "http://127.0.0.1:8000",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    local_page = installed_web.browser.get(resp.headers["location"])
    assert local_page.status_code == 200
    checked = re.search(r'<input[^>]*name="ledger_id"[^>]*value="([^"]+)"[^>]*checked', local_page.text)
    assert checked is not None and checked.group(1) == installed_web.shared_ledger_id

    foreign_page = installed_web.browser.get("/web/auth/local?ledger_id=foreign_nonmember&next=/web/pending")
    assert foreign_page.status_code == 200
    fallback_checked = re.search(
        r'<input[^>]*name="ledger_id"[^>]*value="([^"]+)"[^>]*checked', foreign_page.text
    )
    assert fallback_checked is not None and fallback_checked.group(1) != "foreign_nonmember"


def test_j2_full_page_confirmation_receipt_offers_next_pending_until_queue_empty(
    installed_web: _InstalledWeb,
) -> None:
    session_token = _connect_local_session(
        installed_web, ledger_id=installed_web.shared_ledger_id, next_url="/web/pending"
    )
    session_cookie = f"{SESSION_COOKIE_NAME}={session_token}"
    now = now_utc().replace(microsecond=0)
    with SessionLocal() as db:
        resolve_write_capability(db)
        first = Expense(
            tenant_id=installed_web.shared_ledger_id,
            merchant="第一家店",
            category="餐饮",
            amount_cents=1200,
            original_amount_minor=1200,
            original_currency_code="CNY",
            home_currency_code="CNY",
            fx_status="ready",
            source="拍照上传",
            raw_text="",
            status="pending",
            created_at=now,
            expense_time=now,
        )
        second = Expense(
            tenant_id=installed_web.shared_ledger_id,
            merchant="第二家店",
            category="购物",
            amount_cents=2500,
            original_amount_minor=2500,
            original_currency_code="CNY",
            home_currency_code="CNY",
            fx_status="ready",
            source="拍照上传",
            raw_text="",
            status="pending",
            created_at=now - timedelta(seconds=10),
            expense_time=now - timedelta(seconds=10),
        )
        refresh_legacy_expense_time(db, first)
        refresh_legacy_expense_time(db, second)
        db.add_all([first, second])
        db.commit()
        first_id, second_id = first.id, second.id

    edit_1 = installed_web.browser.get(
        f"/web/expenses/{first_id}/edit?ledger_id={installed_web.shared_ledger_id}&return_to=pending",
        headers={"Cookie": session_cookie},
    )
    csrf_seed = edit_1.cookies.get(CSRF_COOKIE_NAME) or installed_web.browser.cookies.get(CSRF_COOKIE_NAME)
    cookie_header = {"Cookie": f"{session_cookie}; {CSRF_COOKIE_NAME}={csrf_seed}"}
    headers = {**cookie_header, "Origin": "http://127.0.0.1:8000"}
    hidden_1 = _unescaped_hidden_fields(edit_1.text)
    confirm_1 = installed_web.browser.post(
        f"/web/expenses/{first_id}/confirm",
        data={**hidden_1, "save_before_confirm": "0"},
        headers=headers,
        follow_redirects=False,
    )
    assert confirm_1.status_code == 303
    receipt_1 = installed_web.browser.get(confirm_1.headers["location"], headers=cookie_header)
    assert receipt_1.status_code == 200
    assert f"/web/expenses/{second_id}/edit" in html.unescape(receipt_1.text)
    assert "data-confirmation-next-link" in receipt_1.text

    edit_2 = installed_web.browser.get(
        f"/web/expenses/{second_id}/edit?ledger_id={installed_web.shared_ledger_id}&return_to=pending",
        headers=cookie_header,
    )
    hidden_2 = _unescaped_hidden_fields(edit_2.text)
    confirm_2 = installed_web.browser.post(
        f"/web/expenses/{second_id}/confirm",
        data={**hidden_2, "save_before_confirm": "0"},
        headers=headers,
        follow_redirects=False,
    )
    assert confirm_2.status_code == 303
    receipt_2 = installed_web.browser.get(confirm_2.headers["location"], headers=cookie_header)
    assert receipt_2.status_code == 200
    assert "data-confirmation-next-link" not in receipt_2.text


def test_j3_manual_continue_and_recent_merchants_keep_ledger_and_idempotency_boundaries(
    installed_web: _InstalledWeb,
) -> None:
    session_token = _connect_local_session(
        installed_web, ledger_id=installed_web.shared_ledger_id, next_url="/web/expenses/new"
    )
    session_cookie = f"{SESSION_COOKIE_NAME}={session_token}"
    now = now_utc().replace(microsecond=0)
    with SessionLocal() as db:
        resolve_write_capability(db)
        own_confirmed = Expense(
            tenant_id=installed_web.shared_ledger_id,
            merchant="星巴克",
            category="餐饮",
            amount_cents=3200,
            original_amount_minor=3200,
            original_currency_code="CNY",
            home_currency_code="CNY",
            fx_status="ready",
            source="手动记账",
            raw_text="",
            status="confirmed",
            confirmed_at=now,
            created_at=now,
            expense_time=now,
        )
        unconfirmed_pending = Expense(
            tenant_id=installed_web.shared_ledger_id,
            merchant="未确认干扰项",
            category="购物",
            amount_cents=1000,
            original_amount_minor=1000,
            original_currency_code="CNY",
            home_currency_code="CNY",
            fx_status="ready",
            source="拍照上传",
            raw_text="",
            status="pending",
            created_at=now,
            expense_time=now,
        )
        fund = FinancialAccount(
            tenant_id=installed_web.shared_ledger_id,
            owner_account_id=installed_web.installation_account_id,
            visibility="ledger",
            name="日常卡",
            kind="bank",
            currency_code="CNY",
            balance_known=True,
            opening_date=date(2026, 1, 1),
            opening_source="期初",
        )
        refresh_legacy_expense_time(db, own_confirmed)
        refresh_legacy_expense_time(db, unconfirmed_pending)
        db.add_all([own_confirmed, unconfirmed_pending, fund])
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

    page = installed_web.browser.get(
        f"/web/expenses/new?ledger_id={installed_web.shared_ledger_id}",
        headers={"Cookie": session_cookie},
    )
    assert page.status_code == 200
    assert 'data-recent-merchant="星巴克"' in page.text
    assert "未确认干扰项" not in page.text

    csrf_seed = page.cookies.get(CSRF_COOKIE_NAME) or installed_web.browser.cookies.get(CSRF_COOKIE_NAME)
    hidden = _unescaped_hidden_fields(page.text)
    form_data = {
        **hidden,
        "amount_major": "35.00",
        "currency_code": "CNY",
        "merchant": "星巴克",
        "category": "商务招待",
        "category_choice": "one_off",
        "spent_at": "2026-09-10T09:30",
        "note": "",
        "after_save": "continue",
    }
    headers = {
        "Cookie": f"{session_cookie}; {CSRF_COOKIE_NAME}={csrf_seed}",
        "Origin": "http://127.0.0.1:8000",
        "X-Ticketbox-Manual-Continue": "1",
        "Accept": "application/json",
    }
    resp = installed_web.browser.post("/web/expenses/new", data=form_data, headers=headers)
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["ack"]["clientRef"] == hidden["client_ref"]
    assert payload["next_client_ref"] != hidden["client_ref"]
    assert len(payload["funding_accounts"]) == 1

    # Native no-JS fallback with one_off category must NOT carry the one_off category forward
    form_data_2 = {**form_data, "client_ref": payload["next_client_ref"], "amount_major": "19.00"}
    native_headers = {
        "Cookie": f"{session_cookie}; {CSRF_COOKIE_NAME}={csrf_seed}",
        "Origin": "http://127.0.0.1:8000",
    }
    native_resp = installed_web.browser.post(
        "/web/expenses/new", data=form_data_2, headers=native_headers, follow_redirects=False
    )
    assert native_resp.status_code == 303
    assert "carried_merchant=" in native_resp.headers["location"]
    assert "carried_category=" not in native_resp.headers["location"]

    with SessionLocal() as db:
        count = db.scalar(
            select(func.count())
            .select_from(Expense)
            .where(
                Expense.tenant_id == installed_web.shared_ledger_id,
                Expense.merchant == "星巴克",
            )
        )
        assert count == 3


def test_j4_owner_pairing_exposes_csp_safe_copy_controls(installed_web: _InstalledWeb) -> None:
    owner_page = installed_web.browser.get("/owner/pairing")
    csrf_token = re.search(r'name="csrf-token" content="([^"]+)"', owner_page.text).group(1)
    csrf_cookie = owner_page.cookies.get(CSRF_COOKIE_NAME) or installed_web.browser.cookies.get(CSRF_COOKIE_NAME)
    default_ledger = re.search(r'<option value="([^"]+)"[^>]*selected', owner_page.text).group(1)

    generated = installed_web.browser.post(
        "/owner/pairing",
        data={"ledger_id": default_ledger, "recovery_device_public_id": "", "ttl_minutes": "15"},
        headers={
            "Cookie": f"{CSRF_COOKIE_NAME}={csrf_cookie}",
            "Origin": "http://127.0.0.1:8000",
            "X-CSRF-Token": csrf_token,
        },
    )
    assert generated.status_code == 200
    assert "data-copy-pairing-code=" in generated.text
    assert "<script>" not in generated.text


def test_j5_nodiff_ocr_version_bump_absorbs_cleanly_while_real_changes_still_conflict(
    installed_web: _InstalledWeb,
) -> None:
    session_token = _connect_local_session(
        installed_web, ledger_id=installed_web.shared_ledger_id, next_url="/web/pending"
    )
    session_cookie = f"{SESSION_COOKIE_NAME}={session_token}"
    now = now_utc().replace(microsecond=0)
    with SessionLocal() as db:
        resolve_write_capability(db)
        rows = [
            Expense(
                tenant_id=installed_web.shared_ledger_id,
                merchant=f"小票{i}",
                category="购物",
                amount_cents=1000 + i * 100,
                original_amount_minor=1000 + i * 100,
                original_currency_code="CNY",
                home_currency_code="CNY",
                fx_status="ready",
                source="拍照上传",
                raw_text="",
                status="pending",
                row_version=2,
                created_at=now,
                expense_time=now,
            )
            for i in range(4)
        ]
        for row in rows:
            refresh_legacy_expense_time(db, row)
        db.add_all(rows)
        db.flush()
        nodiff_web, nodiff_bulk, updated_ocr, human_edited = rows

        for idx, target in enumerate((nodiff_web, nodiff_bulk, human_edited)):
            db.add(
                BackgroundTask(
                    public_id=f"nodiff-task-{idx}",
                    tenant_id=installed_web.shared_ledger_id,
                    task_type="expense_enrichment",
                    status="completed",
                    source_expense_id=target.id,
                    input_payload_json=json.dumps({"expected_row_version": 1}),
                    result_summary_json=json.dumps({"outcome": "no_result", "row_version": 2}),
                )
            )
        db.add(
            BackgroundTask(
                public_id="updated-ocr-task",
                tenant_id=installed_web.shared_ledger_id,
                task_type="expense_enrichment",
                status="completed",
                source_expense_id=updated_ocr.id,
                input_payload_json=json.dumps({"expected_row_version": 1}),
                result_summary_json=json.dumps({"outcome": "updated", "row_version": 2}),
            )
        )
        db.add(
            LedgerLearningEvent(
                tenant_id=installed_web.shared_ledger_id,
                subject_kind="expense",
                subject_id=human_edited.id,
                event_type="edit",
                signal_type="category",
                actor_account_id=installed_web.installation_account_id,
            )
        )
        db.commit()
        ids = (nodiff_web.id, nodiff_bulk.id, updated_ocr.id, human_edited.id)

    # 1. Single-item Web confirm + replay at stale expected_row_version=1 succeeds for no_result OCR
    edit_page = installed_web.browser.get(
        f"/web/expenses/{ids[0]}/edit?ledger_id={installed_web.shared_ledger_id}&return_to=pending",
        headers={"Cookie": session_cookie},
    )
    csrf_seed = edit_page.cookies.get(CSRF_COOKIE_NAME) or installed_web.browser.cookies.get(CSRF_COOKIE_NAME)
    headers = {"Cookie": f"{session_cookie}; {CSRF_COOKIE_NAME}={csrf_seed}", "Origin": "http://127.0.0.1:8000"}
    hidden = _unescaped_hidden_fields(edit_page.text)
    idem_key = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    post_data = {**hidden, "expected_row_version": "1", "save_before_confirm": "0", "idempotency_key": idem_key}

    first_confirm = installed_web.browser.post(
        f"/web/expenses/{ids[0]}/confirm", data=post_data, headers=headers, follow_redirects=False
    )
    replay_confirm = installed_web.browser.post(
        f"/web/expenses/{ids[0]}/confirm", data=post_data, headers=headers, follow_redirects=False
    )
    assert first_confirm.status_code == 303
    assert replay_confirm.status_code == 303
    assert replay_confirm.headers["location"] == first_confirm.headers["location"]

    # 2. Bulk confirm_ready absorbs no_result OCR (ids[1]) while skipping updated OCR (ids[2]) & human edit (ids[3])
    with SessionLocal() as db:
        resolve_write_capability(db)
        bulk = apply_review_bulk(
            db,
            tenant_id=installed_web.shared_ledger_id,
            action="confirm_ready",
            expense_ids=[ids[1], ids[2], ids[3]],
            expected_row_version_by_id={ids[1]: 1, ids[2]: 1, ids[3]: 1},
            actor_account_id=installed_web.installation_account_id,
        )
        assert bulk.success_ids == [ids[1]]
        assert bulk.skipped_reasons == {SKIP_REASON_STALE: 2}
