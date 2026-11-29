"""Regression and invariant tests for user-journey interaction simplifications (J1-J5)."""

from __future__ import annotations

import html
import json
import os
import re
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
import uvicorn
from fastapi.responses import Response
from sqlalchemy import func, select

from app.database import SessionLocal
from app.main import app
from app.middleware.csrf import CSRF_COOKIE_NAME
from app.models import (
    AccountMovement,
    BackgroundTask,
    Expense,
    FinancialAccount,
    LedgerLearningEvent,
)
from app.routes.web_auth import SESSION_COOKIE_NAME, set_session_cookie
from app.services.currency_binding_service import resolve_write_capability
from app.services.expense_accounting_time_service import refresh_legacy_expense_time
from app.services.pending_review_bulk_service import SKIP_REASON_STALE, apply_review_bulk
from app.services.time_service import now_utc
from tests import _web_browser_test_support as browser_runtime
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

    # Native no-JS fallback: checkbox carries category_one_off=1 while hidden category_choice stays ""
    one_off_box = re.search(
        r'<input[^>]*type="checkbox"[^>]*name="([^"]+)"[^>]*value="([^"]+)"[^>]*data-category-one-off',
        page.text,
    )
    assert one_off_box is not None
    assert hidden.get("category_choice", "") == ""
    form_data_2 = {
        **hidden,
        "client_ref": payload["next_client_ref"],
        "amount_major": "19.00",
        "currency_code": "CNY",
        "merchant": "星巴克",
        "category": "商务招待",
        one_off_box.group(1): one_off_box.group(2),
        "spent_at": "2026-09-10T09:35",
        "note": "",
        "after_save": "continue",
    }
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
    next_page = installed_web.browser.get(native_resp.headers["location"], headers=native_headers)
    assert next_page.status_code == 200
    next_cat = re.search(r'<input[^>]*id="manual-expense-category"[^>]*value="([^"]*)"', next_page.text)
    next_merch = re.search(r'<input[^>]*id="manual-expense-merchant"[^>]*value="([^"]*)"', next_page.text)
    assert next_cat is not None and next_cat.group(1) == "其他"
    assert next_merch is not None and next_merch.group(1) == "星巴克"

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

    # R27-A2 + R28-A1: Native "记下，再记一笔" with 64-char tag + 80-char query + 64-char category + 255-char merchant
    # (even backdated to 2020 behind >8 newer merchants, with zero JS / zero Web Locks!) keeps 303 Location <= 4,096 chars
    # AND prefills the visible <input id="manual-expense-merchant"> directly via carried_from_ref!
    from urllib.parse import parse_qs, urlencode, urlsplit

    with SessionLocal() as db:
        resolve_write_capability(db)
        for idx in range(9):
            newer = Expense(
                tenant_id=installed_web.shared_ledger_id,
                merchant=f"更晚近期商家{idx}",
                category="餐饮",
                amount_cents=1000 + idx,
                original_amount_minor=1000 + idx,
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
            refresh_legacy_expense_time(db, newer)
            db.add(newer)
        db.commit()

    heavy_origin_query = urlencode({
        "ledger_id": installed_web.shared_ledger_id,
        "return_to": "confirmed",
        "return_tag": "标" * 64,
        "return_query": "查" * 80,
        "return_category": "类" * 64,
    })
    heavy_entry = installed_web.browser.get(
        f"/web/expenses/new?{heavy_origin_query}",
        headers=native_headers,
    )
    assert heavy_entry.status_code == 200
    heavy_hidden = _unescaped_hidden_fields(heavy_entry.text)
    long_merchant = "商" * 255
    heavy_post = installed_web.browser.post(
        "/web/expenses/new",
        data={
            **heavy_hidden,
            "amount_major": "33.00",
            "currency_code": "CNY",
            "merchant": long_merchant,
            "category": "餐饮",
            "spent_at": "2020-01-01T09:40",
            "note": "",
            "after_save": "continue",
        },
        headers={
            **native_headers,
            "Accept": "text/html,application/xhtml+xml",
        },
        follow_redirects=False,
    )
    assert heavy_post.status_code == 303
    heavy_loc = heavy_post.headers["location"]
    assert len("http://127.0.0.1:54321" + heavy_loc) <= 4096
    heavy_loc_qs = parse_qs(urlsplit(heavy_loc).query)
    assert heavy_loc_qs.get("return_tag") == ["标" * 64]
    assert heavy_loc_qs.get("return_query") == ["查" * 80]
    assert heavy_loc_qs.get("return_category") == ["类" * 64]
    assert heavy_loc_qs.get("carried_currency") == ["CNY"]
    assert heavy_loc_qs.get("carried_category") == ["餐饮"]
    assert heavy_loc_qs.get("carried_from_ref") == [heavy_hidden["client_ref"]]
    assert "carried_merchant" not in heavy_loc_qs
    with SessionLocal() as db:
        long_rows_1 = db.scalars(
            select(Expense).where(
                Expense.tenant_id == installed_web.shared_ledger_id,
                Expense.merchant == long_merchant,
            )
        ).all()
        assert len(long_rows_1) == 1 and long_rows_1[0].amount_cents == 3300

    heavy_next = installed_web.browser.get(heavy_loc, headers=native_headers)
    assert heavy_next.status_code == 200
    heavy_next_merch = re.search(r'<input[^>]*id="manual-expense-merchant"[^>]*value="([^"]*)"', heavy_next.text)
    heavy_next_cat = re.search(r'<input[^>]*id="manual-expense-category"[^>]*value="([^"]*)"', heavy_next.text)
    assert heavy_next_merch is not None and heavy_next_merch.group(1) == long_merchant
    assert heavy_next_cat is not None and heavy_next_cat.group(1) == "餐饮"

    # Submit a second native bill from heavy_next using the prefilled merchant value without retyping:
    heavy_next_hidden = _unescaped_hidden_fields(heavy_next.text)
    heavy_post_2 = installed_web.browser.post(
        "/web/expenses/new",
        data={
            **heavy_next_hidden,
            "amount_major": "44.00",
            "currency_code": "CNY",
            "merchant": heavy_next_merch.group(1),
            "category": heavy_next_cat.group(1),
            "spent_at": "2020-01-01T09:45",
            "note": "",
            "after_save": "",
        },
        headers={
            **native_headers,
            "Accept": "text/html,application/xhtml+xml",
        },
        follow_redirects=False,
    )
    assert heavy_post_2.status_code == 303
    with SessionLocal() as db:
        long_rows_2 = db.scalars(
            select(Expense).where(
                Expense.tenant_id == installed_web.shared_ledger_id,
                Expense.merchant == long_merchant,
            ).order_by(Expense.id.asc())
        ).all()
        assert [r.amount_cents for r in long_rows_2] == [3300, 4400]

    # R29-A1 + Auditor B #1 + NIT #1: Entering from recurring_occurrence ("记录本期付款") prefills planned
    # merchant/currency/amount on initial GET, and native "记下，再记一笔" preserves the user-edited 255-char
    # merchant + currency + category (even >4,096 via carried_from_ref), clears amount_major, keeps the
    # recurring occurrence return link with payment_id, and rejects whitespace-padded carried_from_ref!
    from uuid import uuid4 as _uuid4

    from tests._runtime_protocol import current_protocol_headers

    api_headers = current_protocol_headers({"Authorization": f"Bearer {session_token}"})
    rec_series = installed_web.browser.post(
        "/api/recurring/items",
        headers={**api_headers, "Idempotency-Key": str(_uuid4())},
        json={
            "home_currency_code": "USD",
            "merchant": "海外订阅",
            "baseline_amount_cents": 2000,
            "next_expected_date": "2026-08-15",
        },
    )
    assert rec_series.status_code == 201, rec_series.text
    rec_series_id = rec_series.json()["public_id"]
    rec_query_150 = "固" * 150
    rec_cat_64 = "订" * 64
    rec_long_merchant = "店" * 255
    rec_init_href = (
        "/web/expenses/new?"
        + urlencode({
            "ledger_id": installed_web.shared_ledger_id,
            "return_to": "recurring_occurrence",
            "return_recurring_public_id": rec_series_id,
            "return_month": "2026-08",
            "return_query": rec_query_150,
        })
    )
    rec_init_page = installed_web.browser.get(rec_init_href, headers=native_headers)
    assert rec_init_page.status_code == 200
    assert re.search(r'<input[^>]*id="manual-expense-merchant"[^>]*value="海外订阅"', rec_init_page.text)
    assert re.search(r'<input[^>]*id="manual-expense-amount"[^>]*value="20\.00"', rec_init_page.text)
    assert re.search(r'<option value="USD" selected>', rec_init_page.text)

    rec_init_hidden = _unescaped_hidden_fields(rec_init_page.text)
    rec_post_1 = installed_web.browser.post(
        "/web/expenses/new",
        data={
            **rec_init_hidden,
            "amount_major": "12.00",
            "currency_code": "CNY",
            "merchant": rec_long_merchant,
            "category": rec_cat_64,
            "spent_at": "2026-08-16T10:00",
            "note": "",
            "after_save": "continue",
        },
        headers={**native_headers, "Accept": "text/html,application/xhtml+xml"},
        follow_redirects=False,
    )
    assert rec_post_1.status_code == 303
    rec_loc_1 = rec_post_1.headers["location"]
    assert len("http://127.0.0.1:54321" + rec_loc_1) <= 4096
    rec_loc_1_qs = parse_qs(urlsplit(rec_loc_1).query)
    assert rec_loc_1_qs.get("return_to") == ["recurring_occurrence"]
    assert rec_loc_1_qs.get("return_recurring_public_id") == [rec_series_id]
    assert rec_loc_1_qs.get("carried_currency") == ["CNY"]
    assert rec_loc_1_qs.get("carried_from_ref") == [rec_init_hidden["client_ref"]]
    first_payment_id = rec_loc_1_qs.get("return_payment_expense_id", [""])[0]
    assert first_payment_id.isdigit()

    # Whitespace-padded carried_from_ref must not match receipt (Auditor B NIT #1):
    padded_ref_page = installed_web.browser.get(
        f"/web/expenses/new?ledger_id={installed_web.shared_ledger_id}&carried_from_ref=%20{rec_init_hidden['client_ref']}%20",
        headers=native_headers,
    )
    assert padded_ref_page.status_code == 200
    assert rec_long_merchant not in padded_ref_page.text

    rec_next_page = installed_web.browser.get(rec_loc_1, headers=native_headers)
    assert rec_next_page.status_code == 200
    rec_next_merch = re.search(r'<input[^>]*id="manual-expense-merchant"[^>]*value="([^"]*)"', rec_next_page.text)
    rec_next_amt = re.search(r'<input[^>]*id="manual-expense-amount"[^>]*value="([^"]*)"', rec_next_page.text)
    rec_next_cat = re.search(r'<input[^>]*id="manual-expense-category"[^>]*value="([^"]*)"', rec_next_page.text)
    assert rec_next_merch is not None and rec_next_merch.group(1) == rec_long_merchant
    assert rec_next_amt is not None and rec_next_amt.group(1) == ""
    assert rec_next_cat is not None and rec_next_cat.group(1) == rec_cat_64
    assert re.search(r'<option value="CNY" selected>', rec_next_page.text)
    assert not re.search(r'<option value="USD" selected>', rec_next_page.text)
    assert f"/web/recurring/{rec_series_id}/occurrence?" in rec_next_page.text
    assert f"payment_id={first_payment_id}" in rec_next_page.text

    rec_next_hidden = _unescaped_hidden_fields(rec_next_page.text)
    rec_post_2 = installed_web.browser.post(
        "/web/expenses/new",
        data={
            **rec_next_hidden,
            "amount_major": "55.00",
            "currency_code": "CNY",
            "merchant": rec_next_merch.group(1),
            "category": rec_next_cat.group(1),
            "spent_at": "2026-08-16T10:05",
            "note": "",
            "after_save": "",
        },
        headers={**native_headers, "Accept": "text/html,application/xhtml+xml"},
        follow_redirects=False,
    )
    assert rec_post_2.status_code == 303
    with SessionLocal() as db:
        rec_rows = db.scalars(
            select(Expense).where(
                Expense.tenant_id == installed_web.shared_ledger_id,
                Expense.merchant == rec_long_merchant,
            ).order_by(Expense.id.asc())
        ).all()
        assert [r.amount_cents for r in rec_rows] == [1200, 5500]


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


def _assert_one_off_checkbox_checked(html_text: str) -> tuple[str, str]:
    match = re.search(r"<input\b[^>]*\bname=\"category_one_off\"[^>]*>", html_text)
    assert match is not None, "missing category_one_off checkbox in rendered HTML"
    tag = match.group(0)
    assert re.search(r"\bchecked\b", tag) is not None, f"expected checked checkbox on 422 page, got: {tag}"
    val_match = re.search(r'\bvalue="([^"]*)"', tag)
    assert val_match is not None
    return "category_one_off", val_match.group(1)


def _assert_rendered_next_category(browser, location: str, headers: dict[str, str], expected_category: str) -> str:
    next_page = browser.get(location, headers=headers)
    assert next_page.status_code == 200
    next_cat = re.search(r'<input[^>]*id="manual-expense-category"[^>]*value="([^"]*)"', next_page.text)
    assert next_cat is not None and next_cat.group(1) == expected_category
    return next_page.text


def test_j3_native_one_off_422_toggle_and_continued_category_learning_attribution(
    installed_web: _InstalledWeb,
) -> None:
    session_token = _connect_local_session(
        installed_web, ledger_id=installed_web.shared_ledger_id, next_url="/web/expenses/new"
    )
    session_cookie = f"{SESSION_COOKIE_NAME}={session_token}"
    page = installed_web.browser.get(
        f"/web/expenses/new?ledger_id={installed_web.shared_ledger_id}",
        headers={"Cookie": session_cookie},
    )
    csrf_seed = page.cookies.get(CSRF_COOKIE_NAME) or installed_web.browser.cookies.get(CSRF_COOKIE_NAME)
    native_headers = {"Cookie": f"{session_cookie}; {CSRF_COOKIE_NAME}={csrf_seed}", "Origin": "http://127.0.0.1:8000"}
    hidden_0 = _unescaped_hidden_fields(page.text)

    # 1a. R10-B1 + R11-EG1 + R11-B3 (Branch A: keep visible checked state from 422 HTML with SAME client_ref, follow 303)
    ref_keep = "b" * 32
    err_keep = installed_web.browser.post(
        "/web/expenses/new",
        data={
            **hidden_0,
            "client_ref": ref_keep,
            "amount_major": "bad-amount",
            "currency_code": "CNY",
            "merchant": "独次会所",
            "category": "商务招待",
            "category_one_off": "1",
            "spent_at": "2026-09-10T09:30",
            "note": "",
            "after_save": "continue",
        },
        headers=native_headers,
    )
    assert err_keep.status_code == 422
    hidden_keep = _unescaped_hidden_fields(err_keep.text)
    assert hidden_keep["client_ref"] == ref_keep
    assert hidden_keep["category_choice"] == "one_off"
    assert hidden_keep["category_one_off_present"] == "1"
    cb_name, cb_val = _assert_one_off_checkbox_checked(err_keep.text)
    assert (cb_name, cb_val) == ("category_one_off", "1")

    kept_resp = installed_web.browser.post(
        "/web/expenses/new",
        data={
            **hidden_keep,
            cb_name: cb_val,
            "amount_major": "19.00",
            "currency_code": "CNY",
            "merchant": "独次会所",
            "category": "商务招待",
            "spent_at": "2026-09-10T09:30",
            "note": "",
            "after_save": "continue",
        },
        headers=native_headers,
        follow_redirects=False,
    )
    assert kept_resp.status_code == 303 and "carried_category=" not in kept_resp.headers["location"]
    kept_next_html = _assert_rendered_next_category(
        installed_web.browser, kept_resp.headers["location"], native_headers, "其他"
    )
    # R11-B3 + R12-N1: brand-new merchant saved ONLY as one_off exposes merchant chip with empty data-recent-category,
    # and the recent-merchants container stays hidden in raw HTML until JS + Web Locks activates it.
    assert 'data-recent-merchant="独次会所" data-recent-category=""' in kept_next_html
    assert re.search(r"<div[^>]*\bdata-recent-merchants\b[^>]*\bhidden\b", kept_next_html) is not None

    # 1b. R10-B1 + R11-EG1 + R11-B1 + R12-B2:
    # Start strictly from real rendered hidden_0 (NO synthetic category_manual="1"!).
    def _learning_intents() -> list[str | None]:
        with SessionLocal() as db:
            rows = db.scalars(
                select(LedgerLearningEvent)
                .where(LedgerLearningEvent.tenant_id == installed_web.shared_ledger_id)
                .order_by(LedgerLearningEvent.id.asc())
            ).all()
            return [json.loads(r.after_payload).get("_category_intent") for r in rows]

    assert hidden_0["category_initial"] == "其他"
    assert hidden_0.get("category_manual", "") == ""
    intents_before_b = _learning_intents()
    assert intents_before_b == ["one_off"]

    ref_uncheck = "c" * 32
    err_uncheck = installed_web.browser.post(
        "/web/expenses/new",
        data={
            **hidden_0,
            "client_ref": ref_uncheck,
            "amount_major": "bad-amount",
            "currency_code": "CNY",
            "merchant": "咖啡工坊",
            "category": "商务招待",
            "category_one_off": "1",
            "spent_at": "2026-09-10T09:35",
            "note": "",
            "after_save": "continue",
        },
        headers=native_headers,
    )
    assert err_uncheck.status_code == 422
    hidden_uncheck = _unescaped_hidden_fields(err_uncheck.text)
    assert hidden_uncheck["client_ref"] == ref_uncheck
    assert hidden_uncheck["category_choice"] == "one_off"
    assert hidden_uncheck["category_initial"] == "其他"
    assert hidden_uncheck["category_one_off_present"] == "1"
    _assert_one_off_checkbox_checked(err_uncheck.text)

    unchecked_resp = installed_web.browser.post(
        "/web/expenses/new",
        data={
            **hidden_uncheck,
            "amount_major": "21.00",
            "currency_code": "CNY",
            "merchant": "咖啡工坊",
            "category": "商务招待",
            "spent_at": "2026-09-10T09:35",
            "note": "",
            "after_save": "continue",
        },
        headers=native_headers,
        follow_redirects=False,
    )
    assert unchecked_resp.status_code == 303 and "carried_category=" in unchecked_resp.headers["location"]
    carried_page_html = _assert_rendered_next_category(
        installed_web.browser, unchecked_resp.headers["location"], native_headers, "商务招待"
    )
    assert _learning_intents() == ["one_off", "manual"]

    # 1c. R12-B2 Control group: carried category ("商务招待") on continued native page -> check one_off -> 422 -> uncheck -> 0 events!
    hidden_carried = _unescaped_hidden_fields(carried_page_html)
    assert hidden_carried["category_initial"] == "商务招待"
    ref_carried = "e" * 32
    err_carried = installed_web.browser.post(
        "/web/expenses/new",
        data={
            **hidden_carried,
            "client_ref": ref_carried,
            "amount_major": "bad-amount",
            "currency_code": "CNY",
            "merchant": "咖啡工坊",
            "category": "商务招待",
            "category_one_off": "1",
            "spent_at": "2026-09-10T09:36",
            "note": "",
            "after_save": "continue",
        },
        headers=native_headers,
    )
    assert err_carried.status_code == 422
    hidden_carried_422 = _unescaped_hidden_fields(err_carried.text)
    assert hidden_carried_422["client_ref"] == ref_carried
    _assert_one_off_checkbox_checked(err_carried.text)
    carried_retry = installed_web.browser.post(
        "/web/expenses/new",
        data={
            **hidden_carried_422,
            "amount_major": "22.00",
            "currency_code": "CNY",
            "merchant": "咖啡工坊",
            "category": "商务招待",
            "spent_at": "2026-09-10T09:36",
            "note": "",
            "after_save": "continue",
        },
        headers=native_headers,
        follow_redirects=False,
    )
    assert carried_retry.status_code == 303
    assert _learning_intents() == ["one_off", "manual"]

    # 2. R10-B2 + R11-B3 + R12-B3: Entry #1 explicit manual choice (+1 event); Entry #2 carried "" (+0 events);
    # then 65 intervening confirmed rows of other merchants before Entry #3 one_off -> "连记早餐铺" STILL resolves reusable "餐饮"!
    json_headers = {**native_headers, "X-Ticketbox-Manual-Continue": "1", "Accept": "application/json"}
    r1 = installed_web.browser.post(
        "/web/expenses/new",
        data={
            **hidden_0,
            "client_ref": "d" * 32,
            "amount_major": "15.00",
            "currency_code": "CNY",
            "merchant": "连记早餐铺",
            "category": "餐饮",
            "category_choice": "manual",
            "spent_at": "2026-09-10T08:00",
            "note": "",
            "after_save": "continue",
        },
        headers=json_headers,
    )
    assert r1.status_code == 200
    assert _learning_intents() == ["one_off", "manual", "manual"]

    r2 = installed_web.browser.post(
        "/web/expenses/new",
        data={
            **hidden_0,
            "client_ref": r1.json()["next_client_ref"],
            "amount_major": "18.00",
            "currency_code": "CNY",
            "merchant": "连记早餐铺",
            "category": "餐饮",
            "category_choice": "",
            "spent_at": "2026-09-10T08:05",
            "note": "",
            "after_save": "continue",
        },
        headers=json_headers,
    )
    assert r2.status_code == 200
    assert _learning_intents() == ["one_off", "manual", "manual"]

    with SessionLocal() as db:
        resolve_write_capability(db)
        for idx in range(65):
            mm = f"{10 + (idx // 60):02d}"
            ss = f"{idx % 60:02d}"
            ts = datetime.fromisoformat(f"2026-09-10T09:{mm}:{ss}+08:00")
            db.add(
                Expense(
                    tenant_id=installed_web.shared_ledger_id,
                    amount_cents=1000 + idx,
                    home_currency_code="CNY",
                    original_currency_code="CNY",
                    original_amount_minor=1000 + idx,
                    merchant=f"穿插商户{idx % 5:02d}",
                    category="购物",
                    note="",
                    source="手动记账",
                    status="confirmed",
                    expense_time=ts,
                    created_at=ts,
                    updated_at=ts,
                    confirmed_at=ts,
                )
            )
        db.commit()

    r3_one_off = installed_web.browser.post(
        "/web/expenses/new",
        data={
            **hidden_0,
            "client_ref": r2.json()["next_client_ref"],
            "amount_major": "88.00",
            "currency_code": "CNY",
            "merchant": "连记早餐铺",
            "category": "商务招待",
            "category_choice": "one_off",
            "spent_at": "2026-09-10T10:00",
            "note": "",
            "after_save": "continue",
        },
        headers=json_headers,
    )
    assert r3_one_off.status_code == 200
    assert _learning_intents() == ["one_off", "manual", "manual", "one_off"]
    recent_by_merchant = {item["merchant"]: item["category"] for item in r3_one_off.json()["recent_merchants"]}
    assert recent_by_merchant["独次会所"] == ""
    assert recent_by_merchant["连记早餐铺"] == "餐饮"
    with SessionLocal() as db:
        from app.services.expense_response_service import expenses_to_responses

        second_row = db.scalar(
            select(Expense).where(
                Expense.tenant_id == installed_web.shared_ledger_id,
                Expense.merchant == "连记早餐铺",
                Expense.original_amount_minor == 1800,
            )
        )
        assert second_row is not None and second_row.category == "餐饮"
        target_rows = list(
            db.scalars(
                select(Expense).where(
                    Expense.tenant_id == installed_web.shared_ledger_id,
                    Expense.merchant.in_(("独次会所", "连记早餐铺")),
                )
            )
        )
        by_key = {
            (row.merchant, row.original_amount_minor): row.category_one_off
            for row in expenses_to_responses(db, tenant_id=installed_web.shared_ledger_id, expenses=target_rows)
        }
        assert by_key[("独次会所", 1900)] is True
        assert by_key[("连记早餐铺", 1500)] is False
        assert by_key[("连记早餐铺", 1800)] is False
        assert by_key[("连记早餐铺", 8800)] is True
    _assert_one_off_survives_learning_cleanup(installed_web, native_headers)


def _assert_one_off_survives_learning_cleanup(
    installed_web: _InstalledWeb, native_headers: dict[str, str]
) -> None:
    from datetime import timedelta

    from sqlalchemy import update

    from app.services.expense_response_service import expenses_to_responses
    from app.services.learning_service._maintenance import (
        get_status_overview,
        run_full_maintenance,
    )
    from app.services.time_service import now_utc

    tid = installed_web.shared_ledger_id
    with SessionLocal() as db:
        events = list(
            db.scalars(
                select(LedgerLearningEvent)
                .where(LedgerLearningEvent.tenant_id == tid)
                .order_by(LedgerLearningEvent.id.asc())
            )
        )
        intents_and_retentions = [
            (json.loads(ev.after_payload).get("_category_intent"), ev.retention_days)
            for ev in events
        ]
        assert intents_and_retentions == [
            ("one_off", 0),
            ("manual", 180),
            ("manual", 180),
            ("one_off", 0),
        ]
        # Also cover pre-upgrade historical one_off events that carried retention_days=180.
        events[0].retention_days = 180
        past = now_utc() - timedelta(days=200)
        db.execute(
            update(LedgerLearningEvent)
            .where(LedgerLearningEvent.tenant_id == tid)
            .values(created_at=past)
        )
        db.commit()

        overview = get_status_overview(db, tenant_id=tid)
        assert overview.ledger_learning_events.expired_candidate_rows == 2
        maint = run_full_maintenance(db, tenant_id=tid)
        assert maint.cleanup.ledger_learning_events == 2

        target_rows = list(
            db.scalars(
                select(Expense).where(
                    Expense.tenant_id == tid,
                    Expense.merchant.in_(("独次会所", "连记早餐铺")),
                )
            )
        )
        by_key = {
            (row.merchant, row.original_amount_minor): row.category_one_off
            for row in expenses_to_responses(db, tenant_id=tid, expenses=target_rows)
        }
        assert by_key[("独次会所", 1900)] is True
        assert by_key[("连记早餐铺", 1500)] is False
        assert by_key[("连记早餐铺", 1800)] is False
        assert by_key[("连记早餐铺", 8800)] is True

    after_cleanup_page = installed_web.browser.get(
        f"/web/expenses/new?ledger_id={tid}", headers=native_headers
    )
    assert after_cleanup_page.status_code == 200
    assert 'data-recent-merchant="独次会所" data-recent-category=""' in after_cleanup_page.text
    assert 'data-recent-merchant="连记早餐铺" data-recent-category="餐饮"' in after_cleanup_page.text
    club_id = _assert_same_expense_supersession_cleanup(installed_web, native_headers)
    _assert_null_intent_learning_cleanup(installed_web, native_headers, club_id)


def _assert_same_expense_supersession_cleanup(
    installed_web: _InstalledWeb, native_headers: dict[str, str]
) -> int:
    from datetime import timedelta

    from app.schemas import ExpenseCorrectionRequest
    from app.services.expense_correction_service import correct_expense
    from app.services.expense_response_service import expenses_to_responses
    from app.services.learning_service import cleanup_expired_learning_events
    from app.services.learning_service._maintenance import get_status_overview
    from app.services.time_service import now_utc

    tid = installed_web.shared_ledger_id
    with SessionLocal() as db:
        club_exp = db.scalar(
            select(Expense).where(
                Expense.tenant_id == tid, Expense.merchant == "独次会所", Expense.original_amount_minor == 1900
            )
        )
        assert club_exp is not None
        club_id = int(club_exp.id)
        correct_expense(
            db,
            expense_id=club_id,
            tenant_id=tid,
            payload=ExpenseCorrectionRequest(
                expected_row_version=club_exp.row_version,
                reason="转为日常餐饮",
                category="餐饮",
                category_choice="manual",
            ),
            actor_account_id=installed_web.installation_account_id,
            actor_device_id=None,
            idempotency_key="r15-club-manual-corr",
        )
        club_events = list(
            db.scalars(
                select(LedgerLearningEvent)
                .where(LedgerLearningEvent.tenant_id == tid, LedgerLearningEvent.subject_id == club_id)
                .order_by(LedgerLearningEvent.id.asc())
            )
        )
        assert [
            (json.loads(ev.after_payload).get("_category_intent"), ev.retention_days) for ev in club_events
        ] == [("one_off", 180), ("manual", 180)]
        ev1_id, ev2_id = club_events[0].id, club_events[1].id
        now_anchor = now_utc()
        club_events[0].created_at = now_anchor - timedelta(days=50)
        club_events[1].created_at = now_anchor - timedelta(days=200)
        db.commit()
        assert get_status_overview(db, tenant_id=tid).ledger_learning_events.expired_candidate_rows == 0
        assert cleanup_expired_learning_events(db, tenant_id=tid, batch_size=1) == 0

        db.get(LedgerLearningEvent, ev1_id).created_at = now_anchor - timedelta(days=210)
        db.commit()
        assert get_status_overview(db, tenant_id=tid).ledger_learning_events.expired_candidate_rows == 1
        assert cleanup_expired_learning_events(db, tenant_id=tid, batch_size=1) == 1
        assert db.get(LedgerLearningEvent, ev1_id) is None and db.get(LedgerLearningEvent, ev2_id) is not None
        mid_dto = expenses_to_responses(db, tenant_id=tid, expenses=[db.get(Expense, club_id)])[0]
        assert mid_dto.category == "餐饮" and mid_dto.category_one_off is False

    mid_page = installed_web.browser.get(f"/web/expenses/new?ledger_id={tid}", headers=native_headers)
    assert 'data-recent-merchant="独次会所" data-recent-category="餐饮"' in mid_page.text

    with SessionLocal() as db:
        assert get_status_overview(db, tenant_id=tid).ledger_learning_events.expired_candidate_rows == 1
        assert cleanup_expired_learning_events(db, tenant_id=tid, batch_size=1) == 1
        assert db.get(LedgerLearningEvent, ev2_id) is None
        post_dto = expenses_to_responses(db, tenant_id=tid, expenses=[db.get(Expense, club_id)])[0]
        assert post_dto.category == "餐饮" and post_dto.category_one_off is False

    post_page = installed_web.browser.get(f"/web/expenses/new?ledger_id={tid}", headers=native_headers)
    assert post_page.status_code == 200
    assert 'data-recent-merchant="独次会所" data-recent-category="餐饮"' in post_page.text
    return club_id


def _assert_null_intent_learning_cleanup(
    installed_web: _InstalledWeb, native_headers: dict[str, str], club_id: int
) -> None:
    from datetime import timedelta

    from app.schemas import ExpenseCorrectionRequest
    from app.services.expense_correction_service import correct_expense
    from app.services.expense_response_service import expenses_to_responses
    from app.services.learning_service._maintenance import (
        get_status_overview,
        run_full_maintenance,
    )
    from app.services.time_service import now_utc

    tid = installed_web.shared_ledger_id
    with SessionLocal() as db:
        refreshed_club = db.get(Expense, club_id)
        assert refreshed_club is not None
        correct_expense(
            db,
            expense_id=club_id,
            tenant_id=tid,
            payload=ExpenseCorrectionRequest(
                expected_row_version=refreshed_club.row_version,
                reason="普通分类调整",
                category="交通",
            ),
            actor_account_id=installed_web.installation_account_id,
            actor_device_id=None,
            idempotency_key="r15-club-null-intent-corr",
        )
        ev_null = db.scalar(
            select(LedgerLearningEvent)
            .where(LedgerLearningEvent.tenant_id == tid, LedgerLearningEvent.subject_id == club_id)
            .order_by(LedgerLearningEvent.id.desc())
        )
        assert ev_null is not None
        assert json.loads(ev_null.after_payload).get("_category_intent") is None
        assert ev_null.retention_days == 180
        ev_null_id = ev_null.id
        ev_null.created_at = now_utc() - timedelta(days=200)
        db.commit()

        assert get_status_overview(db, tenant_id=tid).ledger_learning_events.expired_candidate_rows == 1
        maint2 = run_full_maintenance(db, tenant_id=tid)
        assert maint2.cleanup.ledger_learning_events == 1
        assert db.get(LedgerLearningEvent, ev_null_id) is None
        assert get_status_overview(db, tenant_id=tid).ledger_learning_events.expired_candidate_rows == 0
        final_dto = expenses_to_responses(db, tenant_id=tid, expenses=[db.get(Expense, club_id)])[0]
        assert final_dto.category == "交通" and final_dto.category_one_off is False

    final_page = installed_web.browser.get(f"/web/expenses/new?ledger_id={tid}", headers=native_headers)
    assert 'data-recent-merchant="独次会所" data-recent-category="交通"' in final_page.text


def _record_cdp_doc_event(
    event: dict[str, object],
    *,
    frame_id: str,
    url_prefix: str,
    methods_by_req: dict[str, str],
    doc_info: dict[str, tuple[str, int]],
) -> None:
    params = event.get("params")
    if not isinstance(params, dict) or params.get("type") != "Document":
        return
    req_id = str(params["requestId"])
    if event.get("method") == "Network.requestWillBeSent":
        methods_by_req[req_id] = str(params["request"]["method"])
    elif event.get("method") == "Network.responseReceived":
        resp = params["response"]
        if params.get("frameId") == frame_id and str(resp["url"]).startswith(url_prefix):
            doc_info[str(params["loaderId"])] = (methods_by_req.get(req_id, ""), int(resp["status"]))


def _wait_for_document_http_status(page, frame_id: str, url_prefix: str, *, timeout: float) -> tuple[str, int]:
    deadline = time.monotonic() + timeout
    loader_id: str | None = None
    methods_by_req: dict[str, str] = {}
    doc_info: dict[str, tuple[str, int]] = {}
    while (remaining := deadline - time.monotonic()) > 0:
        event = page._next_event(remaining)
        if event is None:
            break
        _record_cdp_doc_event(
            event, frame_id=frame_id, url_prefix=url_prefix, methods_by_req=methods_by_req, doc_info=doc_info
        )
        params = event.get("params")
        if not isinstance(params, dict):
            continue
        if event.get("method") == "Page.frameNavigated":
            frame = params["frame"]
            if frame.get("id") == frame_id:
                loader_id = str(frame["loaderId"]) if str(frame["url"]).startswith(url_prefix) else None
        elif (
            event.get("method") == "Page.lifecycleEvent"
            and loader_id is not None
            and (params.get("frameId"), params.get("loaderId"), params.get("name")) == (frame_id, loader_id, "load")
        ):
            return doc_info.get(loader_id, ("", 0))
    raise AssertionError("Main-document navigation with HTTP status timed out")


def _run_edge_legacy_funding_unlock_probe(
    edge: str, cdp, profile: Path, port: int, fund_pub: str, fund_ver: int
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
        nav = page.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/__test_j3_legacy_funding_session"})
        cdp._wait_for_document(page, nav, f"http://127.0.0.1:{port}/web/expenses/new")

        def poll(expr: str) -> str:
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                ev = cdp._evaluate_script(page, expr)
                if isinstance(ev, dict) and ev.get("value") not in (None, False, ""):
                    return str(ev["value"])
                time.sleep(0.03)
            raise AssertionError(f"Timed out: {expr}")

        poll('document.querySelector("[data-manual-draft-scope]")?.dataset.manualDraftState === "editing"')
        seed_js = f"""
        (() => {{
          const form = document.querySelector("[data-manual-draft-scope]");
          const scope = JSON.parse(form.dataset.manualDraftScope);
          const legacyJson = JSON.stringify([{{
            component_id: "11111111-1111-4111-8111-111111111111",
            account_public_id: {json.dumps(fund_pub)},
            account_row_version: {fund_ver},
            account_currency: "CNY",
            account_name: "人民币卡",
            expense_currency: "USD",
            expense_amount: "12.00",
            account_amount: "12.00"
          }}]);
          const explicitJson = JSON.stringify([{{
            component_id: "22222222-2222-4222-8222-222222222222",
            account_public_id: {json.dumps(fund_pub)},
            account_row_version: {fund_ver},
            account_currency: "CNY",
            account_name: "人民币卡",
            expense_currency: "USD",
            expense_amount: "12.00",
            account_amount: "86.40",
            account_amount_explicit: true
          }}]);
          const legacyManual8640Json = JSON.stringify([{{
            component_id: "44444444-4444-4444-8444-444444444444",
            account_public_id: {json.dumps(fund_pub)},
            account_row_version: {fund_ver},
            account_currency: "CNY",
            account_name: "人民币卡",
            expense_currency: "USD",
            expense_amount: "12.00",
            account_amount: "86.40"
          }}]);
          const base = {{
            amount_major: "12.00", currency_code: "USD", home_currency_code: form.elements.home_currency_code.value,
            merchant: "真实Edge旧稿", category: "餐饮", spent_at: "2026-09-10T09:30", note: ""
          }};
          window.TicketboxManualDrafts.save(scope, "1".repeat(32), "submitted", {{ ...base, funding_json: legacyJson }});
          window.TicketboxManualDrafts.save(scope, "2".repeat(32), "editing", {{ ...base, funding_json: explicitJson }});
          window.TicketboxManualDrafts.save(scope, "3".repeat(32), "editing", {{ ...base, funding_json: legacyJson }});
          window.TicketboxManualDrafts.save(scope, "4".repeat(32), "editing", {{ ...base, funding_json: legacyManual8640Json }});
          window.__legacyExpected = legacyJson;
          return "seeded";
        }})()
        """
        assert poll(seed_js) == "seeded"
        cdp._evaluate_script(page, 'location.hash = "#manual-" + "1".repeat(32); "ok"')
        sub_val = poll(
            'document.querySelector("[data-manual-draft-scope]")?.dataset.manualDraftState === "submitted" '
            '? String(document.querySelector("[name=funding_json]").value === window.__legacyExpected) : ""'
        )
        cdp._evaluate_script(page, 'location.hash = "#manual-" + "2".repeat(32); "ok"')
        exp_val = poll(
            '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
            'const fs = f?.querySelector("[data-manual-edit-fields]"); '
            'const inp = f?.querySelector(\'[data-funding-amount-key="account_amount"]\'); '
            'if (f?.dataset.manualDraftState !== "editing" || fs?.disabled || !inp) return ""; '
            'return JSON.parse(f.elements.funding_json.value)[0].account_amount + "|" + inp.value; })()'
        )
        # R27-A1 + R28-E1 in Real Edge: on the SAME 86.40 CNY draft ("4".repeat(32)),
        # edit ONLY note -> perform a REAL full-page document reload (unload + reload + Web Lock re-acquire)
        # -> submit BEFORE confirming (422 refused, 86.40 still visible!) -> then confirm 86.40!
        cdp._evaluate_script(page, 'location.hash = "#manual-" + "4".repeat(32); "ok"')
        poll(
            '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
            'const btn = f?.querySelector("[data-funding-confirm-legacy]"); '
            'if (f?.dataset.manualDraftState !== "editing" || !btn) return ""; '
            'f.elements.note.value = "只改备注不丢86.40"; '
            'f.elements.note.dispatchEvent(new Event("input", { bubbles: true })); '
            'window.__preReloadSentinel = 1; '
            'return "note_saved"; })()'
        )
        page.request("Page.reload", {"ignoreCache": True})
        assert page.wait_for_document(
            str(nav["frameId"]), f"http://127.0.0.1:{port}/web/expenses/new", timeout=10.0
        )
        poll(
            '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
            'const btn = f?.querySelector("[data-funding-confirm-legacy]"); '
            'const inp = f?.querySelector(\'[data-funding-amount-key="account_amount"]\'); '
            'if (window.__preReloadSentinel !== undefined || f?.dataset.manualDraftState !== "editing" || !btn || !inp) return ""; '
            'if (f.elements.note.value !== "只改备注不丢86.40" || inp.value !== "" || !btn.textContent.includes("86.40 CNY")) return ""; '
            'return "reloaded_ok"; })()'
        )
        page.request("Network.enable")
        page._events.clear()
        cdp._evaluate_script(page, 'document.querySelector("[data-manual-submit]").click(); "clicked_unconfirmed_8640"')
        unconfirmed_method, unconfirmed_status = _wait_for_document_http_status(
            page, str(nav["frameId"]), f"http://127.0.0.1:{port}/web/expenses/new", timeout=10.0
        )
        r27_recovered = poll(
            '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
            'const btn = f?.querySelector("[data-funding-confirm-legacy]"); '
            'const rec = window.TicketboxManualDrafts?.read("4".repeat(32)); '
            'if (!rec || f?.dataset.manualDraftState !== "editing" || !document.body.textContent.includes("金额格式不正确") || !btn) return ""; '
            'const prePart = JSON.parse(rec.values.funding_json)[0]; '
            'if (prePart.account_amount !== "" || prePart.legacy_unconfirmed_account_amount !== "86.40") return ""; '
            'btn.click(); '
            'const inp = f.querySelector(\'[data-funding-amount-key="account_amount"]\'); '
            'const afterBtn = f.querySelector("[data-funding-confirm-legacy]"); '
            'const stored = JSON.parse(window.TicketboxManualDrafts.read("4".repeat(32)).values.funding_json)[0]; '
            'return inp.value + "|" + stored.account_amount + "|" + String(stored.account_amount_explicit) + "|" + String(afterBtn === null); })()'
        )
        cdp._evaluate_script(page, 'location.hash = "#manual-" + "3".repeat(32); "ok"')
        leg_val = poll(
            '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
            'const fs = f?.querySelector("[data-manual-edit-fields]"); '
            'const inp = f?.querySelector(\'[data-funding-amount-key="account_amount"]\'); '
            'if (f?.dataset.manualDraftState !== "editing" || fs?.disabled || !inp) return ""; '
            'return JSON.stringify({ raw: JSON.parse(f.elements.funding_json.value)[0].account_amount, '
            'input: inp.value, hasFieldsetAncestor: Boolean(f.elements.funding_json.closest("fieldset")) }); })()'
        )
        cdp._evaluate_script(page, 'document.querySelector("[data-manual-submit]").click(); "clicked"')
        post_submit = poll(
            '(() => { const rec = window.TicketboxManualDrafts?.read("3".repeat(32)); '
            'if (!rec || !document.body.textContent.includes("金额格式不正确")) return ""; '
            'const part = JSON.parse(rec.values.funding_json)[0]; '
            'return (part.account_amount === "" && part.legacy_unconfirmed_account_amount === "12.00") ? "empty_snapshot_422" : "bad"; })()'
        )
        return {
            "submittedPreserved": sub_val == "true",
            "explicitRestored": exp_val,
            "unconfirmedNativePostHttp": f"{unconfirmed_method}:{unconfirmed_status}",
            "r27RecoveredAfterNoteEdit": r27_recovered,
            "legacyUnlocked": json.loads(leg_val),
            "postSubmit": post_submit,
        }
    finally:
        cdp._stop_edge(proc, page=page, browser_endpoint=browser_ep)


def test_j3_real_edge_legacy_cross_currency_draft_sanitizes_after_web_lock_unlock(
    installed_web: _InstalledWeb, tmp_path: Path
) -> None:
    session_token = _connect_local_session(
        installed_web, ledger_id=installed_web.shared_ledger_id, next_url="/web/expenses/new"
    )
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

    edge = browser_runtime._discover_database_browser()
    cdp = browser_runtime._edge_cdp()
    initial_path = f"/web/expenses/new?ledger_id={installed_web.shared_ledger_id}"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]

        @app.get("/__test_j3_legacy_funding_session")
        def _test_j3_session():
            resp = Response(status_code=303, headers={"Location": initial_path})
            set_session_cookie(resp, session_token)
            return resp

        with (
            patch.dict(os.environ, {"XPJ_EXTRA_LOOPBACK_HOSTS": f"127.0.0.1:{port}"}),
            patch("app.main.start_fx_rate_scheduler", return_value=None),
        ):
            server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
            thread = threading.Thread(target=lambda: server.run(sockets=[listener]), daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 10
                while not server.started and time.monotonic() < deadline:
                    time.sleep(0.02)
                result = _run_edge_legacy_funding_unlock_probe(
                    edge, cdp, tmp_path / "edge-j3-legacy", port, fund_pub, fund_ver
                )
            finally:
                app.routes[:] = [r for r in app.routes if getattr(r, "path", "") != "/__test_j3_legacy_funding_session"]
                server.should_exit = True
                thread.join(timeout=5)

    assert result == {
        "submittedPreserved": True,
        "explicitRestored": "86.40|86.40",
        "unconfirmedNativePostHttp": "POST:422",
        "r27RecoveredAfterNoteEdit": "86.40|86.40|true|true",
        "legacyUnlocked": {"raw": "", "input": "", "hasFieldsetAncestor": True},
        "postSubmit": "empty_snapshot_422",
    }
    with SessionLocal() as db:
        expenses = db.scalars(select(Expense).where(Expense.tenant_id == installed_web.shared_ledger_id)).all()
        movements = db.scalars(select(AccountMovement).where(AccountMovement.account_id == fund_id)).all()
        assert expenses == []
        assert len(movements) == 1 and movements[0].kind == "opening"


def _poll_edge_value(cdp, page, expr: str) -> str:
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        ev = cdp._evaluate_script(page, expr)
        if isinstance(ev, dict) and ev.get("value") not in (None, False, ""):
            return str(ev["value"])
        time.sleep(0.03)
    raise AssertionError(f"Timed out: {expr}")


def _edge_recurring_continue_steps(
    cdp, page, nav_frame_id: str, port: int, ledger_id: str, series_id: str, fund_pub: str
) -> dict[str, object]:
    # 1) R30-E1 + R32-A3 (inline continue): select fund_pub on Bill 1 -> inline JSON continue -> Page.reload BEFORE typing!
    init_snap = _poll_edge_value(
        cdp, page,
        '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
        'if (f?.dataset.manualDraftState !== "editing") return ""; '
        'return [f.elements.merchant.value, f.elements.amount_major.value, f.elements.currency_code.value].join("|"); })()',
    )
    cdp._evaluate_script(
        page,
        f'(() => {{ const f = document.querySelector("[data-manual-draft-scope]"); '
        f'const set = (n, v) => {{ f.elements[n].value = v; f.elements[n].dispatchEvent(new Event("input", {{bubbles: true}})); }}; '
        f'set("merchant", "实际门店"); set("currency_code", "CNY"); set("amount_major", "12.00"); set("category", "通勤"); '
        f'document.querySelector("[data-funding-add]").click(); '
        f'const sel = document.querySelector("[data-funding-rows] select"); sel.value = {json.dumps(fund_pub)}; '
        f'sel.dispatchEvent(new Event("change", {{bubbles: true}})); '
        f'f.querySelector("button[data-manual-next-entry]").click(); return "sent_1"; }})()',
    )
    p1 = _poll_edge_value(
        cdp, page,
        '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
        'const b = document.querySelector("[data-manual-saved-banner]"); '
        'const pid = f?.elements.return_payment_expense_id?.value || ""; '
        'if (f?.dataset.manualDraftState !== "editing" || !b || b.hidden || !pid) return ""; '
        'window.__preRecurringReload = 1; return pid; })()',
    )
    page.request("Page.reload", {"ignoreCache": True})
    assert page.wait_for_document(nav_frame_id, f"http://127.0.0.1:{port}/web/expenses/new", timeout=10.0)
    after_reload_1 = json.loads(_poll_edge_value(
        cdp, page,
        '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
        'const a = document.querySelector("[data-task-return-label]")?.closest("a"); '
        'if (window.__preRecurringReload !== undefined || f?.dataset.manualDraftState !== "editing") return ""; '
        'const parts = JSON.parse(f.elements.funding_json.value || "[]"); '
        'return JSON.stringify({ merchant: f.elements.merchant.value, currency: f.elements.currency_code.value, '
        'category: f.elements.category.value, amount: f.elements.amount_major.value, '
        'carriedAcct: parts[0]?.account_public_id || "", carriedRowVer: parts[0]?.account_row_version || 0, '
        'carriedExpAmt: parts[0]?.expense_amount ?? "missing", carriedAcctAmt: parts[0]?.account_amount ?? "missing", '
        'paymentInput: f.elements.return_payment_expense_id?.value || "", returnHref: a?.getAttribute("href") || "" }); })()',
    ))

    # 2) R30-A1 + R31-B1 + R32-A3: WITHOUT re-selecting fund_pub, submit Bill 2 with lost reply -> reconcile -> Page.reload BEFORE typing Bill 3!
    ref2 = _poll_edge_value(
        cdp, page,
        '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
        'const set = (n, v) => { f.elements[n].value = v; f.elements[n].dispatchEvent(new Event("input", {bubbles: true})); }; '
        'set("merchant", "第二笔门店"); set("amount_major", "35.00"); set("category", "办公"); '
        'const ref = f.elements.client_ref.value; const orig = window.fetch.bind(window); '
        'window.fetch = async (u, init) => { const r = await orig(u, init); '
        'if (String(u).endsWith("/web/expenses/new") && init?.method === "POST") { await r.text(); window.__lost2 = true; throw new TypeError("lost_reply_2"); } '
        'return r; }; '
        'f.querySelector("button[data-manual-next-entry]").click(); return ref; })()',
    )
    _poll_edge_value(cdp, page, 'window.__lost2 && document.querySelector("[data-manual-draft-scope]")?.dataset.manualDraftState === "submitted" ? "lost_ok" : ""')
    bounce = page.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/web/confirmed?ledger_id={ledger_id}"})
    cdp._wait_for_document(page, bounce, f"http://127.0.0.1:{port}/web/confirmed")
    reopen_url = (
        f"http://127.0.0.1:{port}/web/expenses/new?ledger_id={ledger_id}"
        f"&return_to=recurring_occurrence&return_recurring_public_id={series_id}"
        f"&return_month=2026-08&return_payment_expense_id={p1}#manual-{ref2}"
    )
    nav2 = page.request("Page.navigate", {"url": reopen_url})
    cdp._wait_for_document(page, nav2, f"http://127.0.0.1:{port}/web/expenses/new")
    after_reconcile_2 = json.loads(_poll_edge_value(
        cdp, page,
        f'(() => {{ const f = document.querySelector("[data-manual-draft-scope]"); '
        f'const b = document.querySelector("[data-manual-saved-banner]"); '
        f'const a = document.querySelector("[data-task-return-label]")?.closest("a"); '
        f'if (!f || f.dataset.manualDraftState !== "editing" || !b || b.hidden || window.TicketboxManualDrafts.read({json.dumps(ref2)}) !== null) return ""; '
        f'window.__preReconcileReload = 1; '
        f'const parts = JSON.parse(f.elements.funding_json.value || "[]"); '
        f'return JSON.stringify({{ merchant: f.elements.merchant.value, currency: f.elements.currency_code.value, '
        f'category: f.elements.category.value, amount: f.elements.amount_major.value, '
        f'carriedAcct: parts[0]?.account_public_id || "", carriedRowVer: parts[0]?.account_row_version || 0, '
        f'carriedExpAmt: parts[0]?.expense_amount ?? "missing", carriedAcctAmt: parts[0]?.account_amount ?? "missing", '
        f'paymentInput: f.elements.return_payment_expense_id?.value || "", returnHref: a?.getAttribute("href") || "" }}); }})()',
    ))
    page.request("Page.reload", {"ignoreCache": True})
    assert page.wait_for_document(nav_frame_id, f"http://127.0.0.1:{port}/web/expenses/new", timeout=10.0)
    after_reload_2 = json.loads(_poll_edge_value(
        cdp, page,
        '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
        'const a = document.querySelector("[data-task-return-label]")?.closest("a"); '
        'if (window.__preReconcileReload !== undefined || f?.dataset.manualDraftState !== "editing") return ""; '
        'const parts = JSON.parse(f.elements.funding_json.value || "[]"); '
        'return JSON.stringify({ merchant: f.elements.merchant.value, currency: f.elements.currency_code.value, '
        'category: f.elements.category.value, amount: f.elements.amount_major.value, '
        'carriedAcct: parts[0]?.account_public_id || "", carriedRowVer: parts[0]?.account_row_version || 0, '
        'carriedExpAmt: parts[0]?.expense_amount ?? "missing", carriedAcctAmt: parts[0]?.account_amount ?? "missing", '
        'paymentInput: f.elements.return_payment_expense_id?.value || "", returnHref: a?.getAttribute("href") || "" }); })()',
    ))
    return {
        "initSnap": init_snap, "p1": p1, "afterReload1": after_reload_1,
        "afterReconcile2": after_reconcile_2, "afterReload2": after_reload_2,
    }


def _edge_manual_continue_retry_step(cdp, page) -> dict[str, object]:
    # R33-B1: Submit continue bill with lost reply -> click visible primary "继续原提交" ([data-manual-submit]) ->
    # replays idempotent continue in-place (1 DB row, 1 debit) instead of single-save redirect!
    ref_retry = _poll_edge_value(
        cdp, page,
        '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
        'const set = (n, v) => { f.elements[n].value = v; f.elements[n].dispatchEvent(new Event("input", {bubbles: true})); }; '
        'set("merchant", "手动重试连记店"); set("amount_major", "22.00"); set("category", "餐饮"); '
        'const ref = f.elements.client_ref.value; const orig = window.fetch.bind(window); let dropOnce = true; '
        'window.fetch = async (u, init) => { const r = await orig(u, init); '
        'if (dropOnce && String(u).endsWith("/web/expenses/new") && init?.method === "POST") { '
        'dropOnce = false; await r.text(); window.__lostRetry2b = true; throw new TypeError("lost_once_2b"); } '
        'return r; }; '
        'f.querySelector("button[data-manual-next-entry]").click(); return ref; })()',
    )
    _poll_edge_value(
        cdp, page,
        'window.__lostRetry2b && document.querySelector("[data-manual-draft-scope]")?.dataset.manualDraftState === "submitted" && '
        'document.querySelector("[data-manual-submit]") && !document.querySelector("[data-manual-submit]").disabled ? "retry_ready" : ""',
    )
    cdp._evaluate_script(page, 'document.querySelector("[data-manual-submit]").click(); "clicked_manual_retry"')
    return json.loads(_poll_edge_value(
        cdp, page,
        f'(() => {{ const f = document.querySelector("[data-manual-draft-scope]"); '
        f'const b = document.querySelector("[data-manual-saved-banner]"); '
        f'if (!f || f.dataset.manualDraftState !== "editing" || !b || b.hidden || window.TicketboxManualDrafts.read({json.dumps(ref_retry)}) !== null) return ""; '
        f'const parts = JSON.parse(f.elements.funding_json.value || "[]"); '
        f'return JSON.stringify({{ path: location.pathname, merchant: f.elements.merchant.value, '
        f'category: f.elements.category.value, amount: f.elements.amount_major.value, '
        f'carriedAcct: parts[0]?.account_public_id || "", carriedRowVer: parts[0]?.account_row_version || 0, '
        f'paymentInput: f.elements.return_payment_expense_id?.value || "" }}); }})()',
    ))


def _edge_recurring_result_and_single_save_steps(
    cdp, page, nav_frame_id: str, port: int, ledger_id: str, series_id: str
) -> dict[str, object]:
    manual_retry_2b = _edge_manual_continue_retry_step(cdp, page)
    p2b_id_hint = str(manual_retry_2b["paymentInput"])
    # 3) R31-A1 + R32-E1: WITHOUT touching funding picker, submit Bill 3 (long note) -> result POST -> return to occurrence!
    _poll_edge_value(
        cdp, page,
        '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
        'const set = (n, v) => { f.elements[n].value = v; f.elements[n].dispatchEvent(new Event("input", {bubbles: true})); }; '
        'set("merchant", "第三笔长备注店"); set("amount_major", "48.00"); set("note", "长备注核对".repeat(1600)); '
        'const orig = window.fetch.bind(window); '
        'window.fetch = async (u, init) => { const r = await orig(u, init); '
        'if (String(u).endsWith("/web/expenses/new") && init?.method === "POST") { await r.text(); window.__lost3 = true; throw new TypeError("lost_reply_3"); } '
        'return r; }; '
        'f.querySelector("button[data-manual-next-entry]").click(); return "sent_3"; })()',
    )
    _poll_edge_value(cdp, page, 'window.__lost3 && document.querySelector("[data-manual-result]") && !document.querySelector("[data-manual-result]").hidden ? "result_ready" : ""')
    cdp._evaluate_script(page, 'document.querySelector("[data-manual-result]").click(); "clicked_result"')
    assert page.wait_for_document(nav_frame_id, f"http://127.0.0.1:{port}/web/expenses/new/result", timeout=10.0)
    result_3 = json.loads(_poll_edge_value(
        cdp, page,
        '(() => { const s = document.querySelector("[data-manual-result-surface]"); '
        'const h1 = document.querySelector("[data-manual-result-heading]")?.textContent || ""; '
        'if (!s || s.dataset.manualAckState !== "settled" || h1 !== "这笔记录，已保存") return ""; '
        'return JSON.stringify({ primaryHref: document.querySelector("[data-manual-result-primary-action]")?.getAttribute("href") || "", '
        'topbarHref: document.querySelector(".product-topbar a.product-button")?.getAttribute("href") || "", '
        'detailHref: document.querySelector("[data-manual-result-detail]")?.getAttribute("href") || "" }); })()',
    ))
    cdp._evaluate_script(page, 'document.querySelector("[data-manual-result-primary-action]").click(); "clicked_primary_return"')
    assert page.wait_for_document(nav_frame_id, f"http://127.0.0.1:{port}/web/recurring/{series_id}/occurrence", timeout=10.0)
    occurrence_snap = _poll_edge_value(
        cdp, page,
        'document.readyState === "complete" ? (location.search + "|" + String(document.body.textContent.includes("第三笔长备注店"))) : ""',
    )

    # 4) R32-A2 + R32-A1: Normal single-save ("记下这笔支出") lost-ACK reconcile -> Page.reload keeps p4,
    # then normal single-save lands on /web/expenses/<p5>/edit -> click "付款来源" opens /web/expenses/<p5>/funding!
    single_open = (
        f"http://127.0.0.1:{port}/web/expenses/new?ledger_id={ledger_id}"
        f"&return_to=recurring_occurrence&return_recurring_public_id={series_id}"
        f"&return_month=2026-08&return_payment_expense_id={p2b_id_hint}"
    )
    nav4 = page.request("Page.navigate", {"url": single_open})
    cdp._wait_for_document(page, nav4, f"http://127.0.0.1:{port}/web/expenses/new")
    ref4 = _poll_edge_value(
        cdp, page,
        '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
        'if (f?.dataset.manualDraftState !== "editing") return ""; '
        'const set = (n, v) => { f.elements[n].value = v; f.elements[n].dispatchEvent(new Event("input", {bubbles: true})); }; '
        'set("merchant", "第四笔普通丢包店"); set("currency_code", "CNY"); set("amount_major", "15.00"); '
        'const ref = f.elements.client_ref.value; '
        'f.addEventListener("submit", async ev => { ev.preventDefault(); '
        'await fetch(f.action, { method: "POST", body: new FormData(f), redirect: "manual" }); window.__lost4 = true; }, { once: true }); '
        'f.requestSubmit(); return ref; })()',
    )
    _poll_edge_value(cdp, page, 'window.__lost4 ? "lost4_ok" : ""')
    bounce4 = page.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/web/confirmed?ledger_id={ledger_id}"})
    cdp._wait_for_document(page, bounce4, f"http://127.0.0.1:{port}/web/confirmed")
    nav4_re = page.request("Page.navigate", {"url": f"{single_open}#manual-{ref4}"})
    cdp._wait_for_document(page, nav4_re, f"http://127.0.0.1:{port}/web/expenses/new")
    _poll_edge_value(
        cdp, page,
        f'(() => {{ const f = document.querySelector("[data-manual-draft-scope]"); '
        f'const b = document.querySelector("[data-manual-saved-banner]"); '
        f'if (!f || f.dataset.manualDraftState !== "editing" || !b || b.hidden || window.TicketboxManualDrafts.read({json.dumps(ref4)}) !== null) return ""; '
        f'window.__preSingleReload = 1; return "reconciled4"; }})()',
    )
    page.request("Page.reload", {"ignoreCache": True})
    assert page.wait_for_document(nav_frame_id, f"http://127.0.0.1:{port}/web/expenses/new", timeout=10.0)
    after_reload_4 = json.loads(_poll_edge_value(
        cdp, page,
        '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
        'const a = document.querySelector("[data-task-return-label]")?.closest("a"); '
        'if (window.__preSingleReload !== undefined || f?.dataset.manualDraftState !== "editing") return ""; '
        'return JSON.stringify({ merchant: f.elements.merchant.value, currency: f.elements.currency_code.value, '
        'funding: f.elements.funding_json.value, paymentInput: f.elements.return_payment_expense_id?.value || "", '
        'returnHref: a?.getAttribute("href") || "", search: location.search }); })()',
    ))
    # R35-A1 / R35-B1 + R36-A1 / R36-B1 in Real Edge: seed a submitted single-save draft WITH DST offset -14400
    # (absent from initial page's <select name="source_utc_offset_seconds">!), activate via hashchange with fetch 503,
    # verify storage-failure keeps locks, THEN restore storage and verify native "继续原提交" succeeds with -14400 preserved!
    locked_select_check = _poll_edge_value(
        cdp, page,
        '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
        'const d = window.TicketboxManualDrafts; const scope = JSON.parse(f.dataset.manualDraftScope); '
        'const rSub = "6".repeat(32); '
        'if (!window.__seededR35) { window.__seededR35 = 1; '
        'd.save(scope, rSub, "submitted", { amount_major: "18.50", currency_code: "CNY", home_currency_code: "CNY", '
        'merchant: "边缘锁定店", category: "餐饮", spent_at: "2026-11-01T01:30", note: "", '
        'time_precision: "instant", calendar_revision: f.elements.calendar_revision.value, user_local_date: "2026-11-01", '
        'source_timezone: "America/New_York", source_utc_offset_seconds: "-14400", accounting_date: "2026-11-01" }); '
        'window.__origFetchR35 = window.fetch; window.fetch = async () => ({ ok: false, status: 503 }); '
        'location.hash = "#manual-" + rSub; return ""; } '
        'if (f.dataset.manualDraftState !== "submitted" || f.querySelector("[data-manual-submit]").disabled) return ""; '
        'const origSet = Storage.prototype.setItem; '
        'Storage.prototype.setItem = function () { throw new DOMException("quota", "QuotaExceededError"); }; '
        'f.querySelector("[data-manual-submit]").click(); '
        'Storage.prototype.setItem = origSet; '
        'const lockedSnap = [f.dataset.manualDraftState, String(f.elements.currency_code.disabled), '
        'String(f.elements.source_utc_offset_seconds.disabled), f.elements.source_utc_offset_seconds.value, '
        'String(f.elements.amount_major.readOnly)].join("|"); '
        'let retryAllowed = false; f.addEventListener("submit", ev => { ev.preventDefault(); retryAllowed = f.dataset.manualDraftState === "submitting"; }, { once: true }); '
        'f.querySelector("[data-manual-submit]").click(); '
        'const finalSnap = lockedSnap + "|" + String(retryAllowed) + "|" + f.elements.source_utc_offset_seconds.value; '
        'window.fetch = window.__origFetchR35; '
        'd.acknowledge({ scope, clientRef: rSub }); history.replaceState(null, "", location.pathname + location.search); return finalSnap; })()',
    )
    assert locked_select_check == "submitted|true|true|-14400|true|true|-14400", locked_select_check
    page.request("Page.reload", {"ignoreCache": True})
    assert page.wait_for_document(nav_frame_id, f"http://127.0.0.1:{port}/web/expenses/new", timeout=10.0)
    _poll_edge_value(cdp, page, 'document.querySelector("[data-manual-draft-scope]")?.dataset.manualDraftState === "editing" ? "ready_for_p5" : ""')

    # R34-B2 + R32-A1: Native no-fetch continue hitting transient storage error -> user switches to normal "记下这笔支出" ->
    # MUST NOT leak after_save=continue; lands on /web/expenses/<p5>/edit -> draft acked -> click "付款来源" opens /funding!
    ref5 = _poll_edge_value(
        cdp, page,
        '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
        'const set = (n, v) => { f.elements[n].value = v; f.elements[n].dispatchEvent(new Event("input", {bubbles: true})); }; '
        'set("merchant", "第五笔详情页店"); set("currency_code", "CNY"); set("amount_major", "19.00"); set("note", "长备注详情".repeat(1200)); '
        'const savedFetch = window.fetch; delete window.fetch; '
        'const origSetItem = Storage.prototype.setItem; let failOnce = true; '
        'Storage.prototype.setItem = function (k, v) { if (failOnce) { failOnce = false; throw new DOMException("quota", "QuotaExceededError"); } return origSetItem.call(this, k, v); }; '
        'f.querySelector("button[data-manual-next-entry]").click(); '
        'Storage.prototype.setItem = origSetItem; '
        'const ref = f.elements.client_ref.value; '
        'f.querySelector("[data-manual-submit]").click(); '
        'window.fetch = savedFetch; return ref; })()',
    )
    assert page.wait_for_document(nav_frame_id, f"http://127.0.0.1:{port}/web/expenses/", timeout=10.0)
    _poll_edge_value(
        cdp, page,
        f'document.readyState === "complete" && window.TicketboxManualDrafts && window.TicketboxManualDrafts.read({json.dumps(ref5)}) === null ? "acked5" : ""',
    )
    cdp._evaluate_script(page, 'document.querySelector("a.product-entry").click(); "clicked_funding"')
    assert page.wait_for_document(nav_frame_id, f"http://127.0.0.1:{port}/web/expenses/", timeout=10.0)
    funding_landed_path = _poll_edge_value(cdp, page, 'location.pathname.endsWith("/funding") ? location.pathname : ""')
    return {
        "manualRetry2b": manual_retry_2b, "result3": result_3, "occurrenceSnap": occurrence_snap,
        "afterReload4": after_reload_4, "fundingLandedPath": funding_landed_path,
    }


def _run_edge_recurring_reload_and_reconcile_probe(
    edge: str, cdp, profile: Path, port: int, ledger_id: str, series_id: str, fund_pub: str
) -> dict[str, object]:
    profile.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        [
            edge, "--headless=new", "--window-size=1440,900", "--disable-background-networking",
            "--disable-gpu", "--no-first-run", "--remote-allow-origins=*", "--remote-debugging-port=0",
            f"--user-data-dir={profile}", "about:blank",
        ],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    page = browser_ep = None
    try:
        dt_port, browser_path = cdp._wait_for_devtools(profile, proc)
        browser_ep = f"ws://127.0.0.1:{dt_port}{browser_path}"
        page = cdp._WebSocket(cdp._page_websocket(dt_port))
        page.request("Page.enable")
        page.request("Page.setLifecycleEventsEnabled", {"enabled": True})
        nav = page.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/__test_j3_recurring_edge_session"})
        cdp._wait_for_document(page, nav, f"http://127.0.0.1:{port}/web/expenses/new")
        frame_id = str(nav["frameId"])
        part_a = _edge_recurring_continue_steps(cdp, page, frame_id, port, ledger_id, series_id, fund_pub)
        part_b = _edge_recurring_result_and_single_save_steps(cdp, page, frame_id, port, ledger_id, series_id)
        return {**part_a, **part_b}
    finally:
        cdp._stop_edge(proc, page=page, browser_endpoint=browser_ep)


def test_j3_real_edge_recurring_continue_reload_and_lost_ack_reconcile(
    installed_web: _InstalledWeb, tmp_path: Path
) -> None:
    from uuid import uuid4 as _uuid4

    from app.models import ExpenseFunding
    from app.services.funds_query import account_balance
    from tests._runtime_protocol import current_protocol_headers

    ledger_id = installed_web.shared_ledger_id
    with SessionLocal() as db:
        resolve_write_capability(db)
        fund = FinancialAccount(
            tenant_id=ledger_id,
            owner_account_id=installed_web.installation_account_id,
            visibility="ledger",
            name="招行人民币卡",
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
                tenant_id=ledger_id, account_id=fund.id, event_public_id=fund.public_id,
                component_id="opening", kind="opening", amount_minor=90_000, home_amount_cents=90_000,
                home_currency_code="CNY", occurred_on=date(2026, 1, 1), note="期初",
                actor_account_id=installed_web.installation_account_id,
            )
        )
        db.commit()
        fund_id = fund.id
        fund_pub = fund.public_id

    session_token = _connect_local_session(installed_web, ledger_id=ledger_id, next_url="/web/expenses/new")
    session_cookie = f"{SESSION_COOKIE_NAME}={session_token}"
    # Verify <noscript> safety & fail-closed cross-ledger/forged carried_account on GET /web/expenses/new:
    valid_get = installed_web.browser.get(
        f"/web/expenses/new?ledger_id={ledger_id}&carried_currency=CNY&carried_account={fund_pub}",
        headers={"Cookie": session_cookie},
    )
    assert valid_get.status_code == 200
    assert f'data-carried-account="{fund_pub}"' in valid_get.text
    assert 'name="funding_json" value="[]"' in valid_get.text
    forged_get = installed_web.browser.get(
        f"/web/expenses/new?ledger_id={ledger_id}&carried_currency=CNY&carried_account=fa_forged_other_ledger",
        headers={"Cookie": session_cookie},
    )
    assert forged_get.status_code == 200
    assert "data-carried-account=" not in forged_get.text

    api_headers = current_protocol_headers({"Authorization": f"Bearer {session_token}"})
    series_resp = installed_web.browser.post(
        "/api/recurring/items",
        headers={**api_headers, "Idempotency-Key": str(_uuid4())},
        json={"home_currency_code": "USD", "merchant": "海外订阅", "baseline_amount_cents": 2000, "next_expected_date": "2026-08-15"},
    )
    assert series_resp.status_code == 201, series_resp.text
    series_id = series_resp.json()["public_id"]

    edge = browser_runtime._discover_database_browser()
    cdp = browser_runtime._edge_cdp()
    initial_path = f"/web/expenses/new?ledger_id={ledger_id}&return_to=recurring_occurrence&return_recurring_public_id={series_id}&return_month=2026-08"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]

        @app.get("/__test_j3_recurring_edge_session")
        def _test_recurring_edge_session():
            resp = Response(status_code=303, headers={"Location": initial_path})
            set_session_cookie(resp, session_token)
            return resp

        with (
            patch.dict(os.environ, {"XPJ_EXTRA_LOOPBACK_HOSTS": f"127.0.0.1:{port}"}),
            patch("app.main.start_fx_rate_scheduler", return_value=None),
        ):
            server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
            thread = threading.Thread(target=lambda: server.run(sockets=[listener]), daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 10
                while not server.started and time.monotonic() < deadline:
                    time.sleep(0.02)
                outcome = _run_edge_recurring_reload_and_reconcile_probe(
                    edge, cdp, tmp_path / "edge-j3-rec", port, ledger_id, series_id, fund_pub
                )
            finally:
                app.routes[:] = [r for r in app.routes if getattr(r, "path", "") != "/__test_j3_recurring_edge_session"]
                server.should_exit = True
                thread.join(timeout=5)

    with SessionLocal() as db:
        rows = db.scalars(select(Expense).where(Expense.tenant_id == ledger_id).order_by(Expense.id.asc())).all()
        assert [(r.merchant, r.amount_cents) for r in rows] == [
            ("实际门店", 1200), ("第二笔门店", 3500), ("手动重试连记店", 2200),
            ("第三笔长备注店", 4800), ("第四笔普通丢包店", 1500), ("第五笔详情页店", 1900),
        ]
        p1_id, p2_id, p2b_id, p3_id, p4_id, p5_id = [str(r.id) for r in rows]
        # R32-E1 + R33-B1: Verify ExpenseFunding + AccountMovement + account_balance prove each continued bill
        # (including manually retried p2b) debited fund_id ONCE!
        funding_rows = db.scalars(
            select(ExpenseFunding).where(ExpenseFunding.tenant_id == ledger_id).order_by(ExpenseFunding.expense_id.asc())
        ).all()
        assert [(f.expense_id, f.account_id, f.expense_amount_minor, f.account_amount_minor) for f in funding_rows] == [
            (rows[0].id, fund_id, 1200, 1200),
            (rows[1].id, fund_id, 3500, 3500),
            (rows[2].id, fund_id, 2200, 2200),
            (rows[3].id, fund_id, 4800, 4800),
        ]
        movements = db.scalars(
            select(AccountMovement).where(AccountMovement.account_id == fund_id).order_by(AccountMovement.id.asc())
        ).all()
        assert [(m.kind, m.amount_minor) for m in movements] == [
            ("opening", 90_000), ("expense", -1200), ("expense", -3500), ("expense", -2200), ("expense", -4800),
        ]
        refreshed_fund = db.get(FinancialAccount, fund_id)
        assert refreshed_fund is not None and refreshed_fund.row_version == 5
        assert account_balance(db, refreshed_fund) == 90_000 - (1200 + 3500 + 2200 + 4800)

    assert outcome["initSnap"] == "海外订阅|20.00|USD"
    assert outcome["p1"] == p1_id
    assert outcome["afterReload1"]["merchant"] == "实际门店"
    assert outcome["afterReload1"]["currency"] == "CNY"
    assert outcome["afterReload1"]["category"] == "通勤"
    assert outcome["afterReload1"]["amount"] == ""
    assert outcome["afterReload1"]["carriedAcct"] == fund_pub
    assert outcome["afterReload1"]["carriedRowVer"] == 2
    assert outcome["afterReload1"]["carriedExpAmt"] == ""
    assert outcome["afterReload1"]["carriedAcctAmt"] == ""
    assert outcome["afterReload1"]["paymentInput"] == p1_id
    assert f"payment_id={p1_id}" in outcome["afterReload1"]["returnHref"]
    assert outcome["afterReconcile2"]["carriedAcct"] == fund_pub
    assert outcome["afterReconcile2"]["carriedRowVer"] == 3
    assert outcome["afterReload2"]["merchant"] == "第二笔门店"
    assert outcome["afterReload2"]["currency"] == "CNY"
    assert outcome["afterReload2"]["category"] == "办公"
    assert outcome["afterReload2"]["amount"] == ""
    assert outcome["afterReload2"]["carriedAcct"] == fund_pub
    assert outcome["afterReload2"]["carriedRowVer"] == 3
    assert outcome["afterReload2"]["carriedExpAmt"] == ""
    assert outcome["afterReload2"]["carriedAcctAmt"] == ""
    assert outcome["afterReload2"]["paymentInput"] == p2_id
    assert f"payment_id={p2_id}" in outcome["afterReload2"]["returnHref"]
    assert outcome["manualRetry2b"]["path"] == "/web/expenses/new"
    assert outcome["manualRetry2b"]["merchant"] == "手动重试连记店"
    assert outcome["manualRetry2b"]["category"] == "餐饮"
    assert outcome["manualRetry2b"]["amount"] == ""
    assert outcome["manualRetry2b"]["carriedAcct"] == fund_pub
    assert outcome["manualRetry2b"]["carriedRowVer"] == 4
    assert outcome["manualRetry2b"]["paymentInput"] == p2b_id
    assert f"payment_id={p3_id}" in outcome["result3"]["primaryHref"]
    assert f"payment_id={p3_id}" in outcome["result3"]["topbarHref"]
    assert f"return_payment_expense_id={p3_id}" in outcome["result3"]["detailHref"]
    assert f"payment_id={p3_id}" in outcome["occurrenceSnap"]
    assert outcome["occurrenceSnap"].endswith("|true")
    assert outcome["afterReload4"]["merchant"] == "海外订阅"
    assert outcome["afterReload4"]["currency"] == "USD"
    assert outcome["afterReload4"]["funding"] == "[]"
    assert outcome["afterReload4"]["paymentInput"] == p4_id
    assert f"payment_id={p4_id}" in outcome["afterReload4"]["returnHref"]
    assert "carried_" not in outcome["afterReload4"]["search"]
    assert outcome["fundingLandedPath"] == f"/web/expenses/{p5_id}/funding"


def _seed_prefix_crlf_manual_receipt(
    db, *, ledger_id: str, account_id: int, device_id: int, client_ref: str, amount_cents: int, merchant: str, cal_rev: int
) -> int:
    from datetime import timedelta

    from app.models import ApiIdempotencyKey
    from app.routes import web_expense_create
    from app.services.expense_response_service import expense_to_response
    from app.services.expense_service._create import _insert_manual_expense
    from app.services.manual_expense_receipt import (
        _manual_receipt_key,
        _manual_request_fingerprint,
        local_ref_storage_key,
    )
    from app.services.time_service import now_utc

    base_payload = web_expense_create._manual_expense_payload(
        amount_major=f"{amount_cents / 100:.2f}", currency_code="CNY", merchant=merchant,
        category="餐饮", note="meal\ntrain", spent_at="2026-11-01T01:30",
        client_ref=client_ref, home_currency="CNY",
        time_fields={
            "time_precision": "instant", "calendar_revision": str(cal_rev), "user_local_date": "2026-11-01",
            "source_timezone": "America/New_York", "source_utc_offset_seconds": "-14400", "accounting_date": "2026-11-01",
        },
    )
    base_payload.funding = []
    crlf_payload = base_payload.model_copy(update={"note": "meal\r\ntrain"})
    crlf_fp = _manual_request_fingerprint(crlf_payload)
    expense = _insert_manual_expense(
        db, crlf_payload, ledger_id,
        draft_idempotency_key=local_ref_storage_key(device_id, client_ref),
        draft_request_fingerprint=crlf_fp, actor_account_id=account_id, actor_device_id=device_id,
    )
    receipt = expense_to_response(db, tenant_id=ledger_id, expense=expense)
    now = now_utc()
    db.add(ApiIdempotencyKey(
        tenant_id=ledger_id, idempotency_key=_manual_receipt_key(device_id, client_ref),
        operation="create_manual_expense", target_type="expense", resource_type="expense",
        resource_id=str(expense.id), request_fingerprint=crlf_fp, status="succeeded",
        response_body=receipt.model_dump(mode="json"), created_at=now, completed_at=now,
        expires_at=now + timedelta(days=30),
    ))
    db.commit()
    return expense.id


def _seed_march_manual_receipt(
    db, *, ledger_id: str, account_id: int, device_id: int, client_ref: str, cal_rev: int
) -> int:
    from datetime import timedelta

    from app.models import ApiIdempotencyKey
    from app.routes import web_expense_create
    from app.services.expense_response_service import expense_to_response
    from app.services.expense_service._create import _insert_manual_expense
    from app.services.manual_expense_receipt import (
        _manual_receipt_key,
        _manual_request_fingerprint,
        local_ref_storage_key,
    )
    from app.services.time_service import now_utc

    march_payload = web_expense_create._manual_expense_payload(
        amount_major="15.00", currency_code="CNY", merchant="三月连记历史店",
        category="餐饮", note="", spent_at="2026-03-01T09:00",
        client_ref=client_ref, home_currency="CNY",
        time_fields={
            "time_precision": "instant", "calendar_revision": str(cal_rev), "user_local_date": "2026-03-01",
            "source_timezone": "Asia/Shanghai", "source_utc_offset_seconds": "28800", "accounting_date": "2026-03-01",
        },
    )
    march_payload.funding = []
    fp = _manual_request_fingerprint(march_payload)
    expense = _insert_manual_expense(
        db, march_payload, ledger_id,
        draft_idempotency_key=local_ref_storage_key(device_id, client_ref),
        draft_request_fingerprint=fp, actor_account_id=account_id, actor_device_id=device_id,
    )
    receipt = expense_to_response(db, tenant_id=ledger_id, expense=expense)
    now = now_utc()
    db.add(ApiIdempotencyKey(
        tenant_id=ledger_id, idempotency_key=_manual_receipt_key(device_id, client_ref),
        operation="create_manual_expense", target_type="expense", resource_type="expense",
        resource_id=str(expense.id), request_fingerprint=fp, status="succeeded",
        response_body=receipt.model_dump(mode="json"), created_at=now, completed_at=now,
        expires_at=now + timedelta(days=30),
    ))
    db.commit()
    return expense.id


def _seed_legacy_22_manual_receipt(
    db, *, ledger_id: str, account_id: int, device_id: int, client_ref: str, amount_cents: int, merchant: str
) -> int:
    from datetime import timedelta

    from app.models import ApiIdempotencyKey
    from app.routes import web_expense_create
    from app.services.expense_response_service import expense_to_response
    from app.services.expense_service._create import _insert_manual_expense
    from app.services.manual_expense_receipt import (
        _manual_receipt_key,
        _manual_request_fingerprint,
        local_ref_storage_key,
    )
    from app.services.time_service import now_utc

    legacy_payload = web_expense_create._manual_expense_payload(
        amount_major=f"{amount_cents / 100:.2f}", currency_code="CNY", merchant=merchant,
        category="餐饮", note="", spent_at="2026-03-01T09:00",
        client_ref=client_ref, home_currency="CNY", time_fields=None,
    )
    legacy_payload.funding = []
    fp = _manual_request_fingerprint(legacy_payload)
    expense = _insert_manual_expense(
        db, legacy_payload, ledger_id,
        draft_idempotency_key=local_ref_storage_key(device_id, client_ref),
        draft_request_fingerprint=fp, actor_account_id=account_id, actor_device_id=device_id,
    )
    receipt = expense_to_response(db, tenant_id=ledger_id, expense=expense)
    now = now_utc()
    db.add(ApiIdempotencyKey(
        tenant_id=ledger_id, idempotency_key=_manual_receipt_key(device_id, client_ref),
        operation="create_manual_expense", target_type="expense", resource_type="expense",
        resource_id=str(expense.id), request_fingerprint=fp, status="succeeded",
        response_body=receipt.model_dump(mode="json"), created_at=now, completed_at=now,
        expires_at=now + timedelta(days=30),
    ))
    db.commit()
    return expense.id


def _edge_fresh_multiline_reconcile(cdp, page, port: int, ledger_id: str) -> str:
    new_url = f"http://127.0.0.1:{port}/web/expenses/new?ledger_id={ledger_id}"
    ref_fresh = _poll_edge_value(
        cdp, page,
        '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
        'if (f?.dataset.manualDraftState !== "editing") return ""; '
        'const set = (n, v) => { f.elements[n].value = v; f.elements[n].dispatchEvent(new Event("input", {bubbles: true})); }; '
        'set("merchant", "多行新提交店"); set("amount_major", "18.50"); set("category", "餐饮"); set("note", "meal\\ntrain"); '
        'const ref = f.elements.client_ref.value; '
        'f.addEventListener("submit", async ev => { ev.preventDefault(); '
        'await fetch(f.action, { method: "POST", body: new FormData(f), redirect: "manual" }); window.__lostMl = 1; }, { once: true }); '
        'f.requestSubmit(); return ref; })()',
    )
    _poll_edge_value(cdp, page, 'window.__lostMl ? "ok" : ""')
    bounce = page.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/web/confirmed?ledger_id={ledger_id}"})
    cdp._wait_for_document(page, bounce, f"http://127.0.0.1:{port}/web/confirmed")
    nav_re = page.request("Page.navigate", {"url": f"{new_url}#manual-{ref_fresh}"})
    cdp._wait_for_document(page, nav_re, f"http://127.0.0.1:{port}/web/expenses/new")
    return _poll_edge_value(
        cdp, page,
        f'(() => {{ const f = document.querySelector("[data-manual-draft-scope]"); '
        f'const b = document.querySelector("[data-manual-saved-banner]"); '
        f'return f?.dataset.manualDraftState === "editing" && b && !b.hidden && '
        f'window.TicketboxManualDrafts.read({json.dumps(ref_fresh)}) === null ? "reconciled" : ""; }})()',
    )


def _edge_prefix_crlf_reconcile_and_retry(
    cdp, page, nav_frame_id: str, port: int, ledger_id: str, cal_rev: int, ref_crlf_rec: str, ref_crlf_ret: str
) -> dict[str, str]:
    crlf_base = {
        "amount_major": "26.00", "currency_code": "CNY", "home_currency_code": "CNY",
        "merchant": "历史CRLF回执店", "category": "餐饮", "spent_at": "2026-11-01T01:30", "note": "meal\ntrain",
        "time_precision": "instant", "calendar_revision": str(cal_rev), "user_local_date": "2026-11-01",
        "source_timezone": "America/New_York", "source_utc_offset_seconds": "-14400", "accounting_date": "2026-11-01",
    }
    # R38-A1 (1): Start from pre-upgrade persisted blocked/conflict multiline draft -> reopen #manual-<ref> -> auto-retires!
    pre_blocked_rec = _poll_edge_value(
        cdp, page,
        f'(() => {{ const f = document.querySelector("[data-manual-draft-scope]"); '
        f'const d = window.TicketboxManualDrafts; const scope = JSON.parse(f.dataset.manualDraftScope); '
        f'if (!window.__seededPreBlocked) {{ window.__seededPreBlocked = 1; '
        f'd.save(scope, {json.dumps(ref_crlf_rec)}, "blocked", {json.dumps(crlf_base)}, "conflict"); '
        f'location.hash = "#manual-" + {json.dumps(ref_crlf_rec)}; return ""; }} '
        f'return f.dataset.manualDraftState === "editing" && d.read({json.dumps(ref_crlf_rec)}) === null ? "pre_blocked_recovered" : ""; }})()',
    )
    # R38-A1 (2): Start from pre-upgrade persisted blocked/conflict multiline draft -> open /web/expenses/new/result ("查看保存结果") -> matched & retires!
    res_href = _poll_edge_value(
        cdp, page,
        f'(() => {{ const f = document.querySelector("[data-manual-draft-scope]"); '
        f'const d = window.TicketboxManualDrafts; const scope = JSON.parse(f.dataset.manualDraftScope); '
        f'const r = d.save(scope, {json.dumps(ref_crlf_rec)}, "blocked", {json.dumps(crlf_base)}, "conflict"); '
        f'const u = new URL("/web/expenses/new/result", location.href); u.searchParams.set("ledger_id", {json.dumps(ledger_id)}); '
        f'u.searchParams.set("client_ref", {json.dumps(ref_crlf_rec)}); u.searchParams.set("draft_scope", JSON.stringify(scope)); '
        f'u.searchParams.set("draft_values", JSON.stringify(r.values)); return u.href; }})()',
    )
    nav_res = page.request("Page.navigate", {"url": res_href})
    cdp._wait_for_document(page, nav_res, f"http://127.0.0.1:{port}/web/expenses/new/result")
    result_surface_recovered = _poll_edge_value(
        cdp, page,
        f'(() => {{ const h = document.querySelector("[data-manual-result-heading]")?.textContent || ""; '
        f'return h.includes("已保存") && window.TicketboxManualDrafts?.read({json.dumps(ref_crlf_rec)}) === null ? "result_ok" : ""; }})()',
    )
    nav_back = page.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/web/expenses/new?ledger_id={ledger_id}"})
    cdp._wait_for_document(page, nav_back, f"http://127.0.0.1:{port}/web/expenses/new")
    # R38-A1 (3) Negative: Pre-upgrade blocked/conflict with mutated "meal\ntaxi" MUST stay blocked/conflict!
    mutated_js = json.dumps({**crlf_base, "note": "meal\ntaxi"})
    conflict_snap = _poll_edge_value(
        cdp, page,
        f'(() => {{ const f = document.querySelector("[data-manual-draft-scope]"); '
        f'const d = window.TicketboxManualDrafts; const scope = JSON.parse(f.dataset.manualDraftScope); '
        f'if (!window.__seededCrlfMut) {{ window.__seededCrlfMut = 1; d.save(scope, {json.dumps(ref_crlf_rec)}, "blocked", {mutated_js}, "conflict"); '
        f'location.hash = "#manual-" + {json.dumps(ref_crlf_rec)}; return ""; }} '
        f'if (f.dataset.manualReconciling) return ""; '
        f'const rec = d.read({json.dumps(ref_crlf_rec)}); '
        f'if (!rec || rec.serverResult !== "conflict" || f.dataset.manualDraftState !== "blocked") return ""; '
        f'const ackOk = d.acknowledge({{ scope, clientRef: {json.dumps(ref_crlf_rec)} }}); '
        f'localStorage.removeItem(d.key({json.dumps(ref_crlf_rec)})); '
        f'return rec.phase + "|" + rec.serverResult + "|" + String(ackOk); }})()',
    )
    retry_js = json.dumps({**crlf_base, "amount_major": "31.00", "merchant": "历史CRLF重试店"})
    _poll_edge_value(
        cdp, page,
        f'(() => {{ const f = document.querySelector("[data-manual-draft-scope]"); '
        f'const d = window.TicketboxManualDrafts; const scope = JSON.parse(f.dataset.manualDraftScope); '
        f'if (!window.__seededCrlfRet) {{ window.__seededCrlfRet = 1; d.save(scope, {json.dumps(ref_crlf_ret)}, "submitted", {retry_js}); '
        f'window.__origFetchCrlf = window.fetch; window.fetch = async () => ({{ ok: false, status: 503 }}); '
        f'location.hash = "#manual-" + {json.dumps(ref_crlf_ret)}; return ""; }} '
        f'if (f.dataset.manualDraftState !== "submitted" || f.querySelector("[data-manual-submit]").disabled) return ""; '
        f'window.fetch = window.__origFetchCrlf; return "ready_crlf_ret"; }})()',
    )
    _submit_and_wait_edit(cdp, page, nav_frame_id, port)
    crlf_retry_acked = _poll_edge_value(
        cdp, page,
        f'window.TicketboxManualDrafts?.read({json.dumps(ref_crlf_ret)}) === null ? "acked" : ""',
    )
    return {
        "crlfReconciled": pre_blocked_rec, "resultRecovered": result_surface_recovered,
        "conflictSnap": conflict_snap, "crlfRetryAcked": crlf_retry_acked,
    }


def _edge_seed_shelf_and_open_legacy_422(
    cdp, page, nav_frame_id: str, port: int, ledger_id: str, nyc_time: dict[str, str], ref_edit: str, ref_sub: str
) -> str:
    new_url = f"http://127.0.0.1:{port}/web/expenses/new?ledger_id={ledger_id}"
    nav = page.request("Page.navigate", {"url": new_url})
    cdp._wait_for_document(page, nav, f"http://127.0.0.1:{port}/web/expenses/new")
    edit_draft = json.dumps({
        "amount_major": "42.00", "currency_code": "CNY", "home_currency_code": "CNY",
        "merchant": "纽约编辑架店", "category": "餐饮", "spent_at": "2026-11-01T01:30", "note": "初稿", **nyc_time,
    })
    sub_draft = json.dumps({
        "amount_major": "68.00", "currency_code": "CNY", "home_currency_code": "CNY",
        "merchant": "纽约重提架店", "category": "交通", "spent_at": "2026-11-01T01:30", "note": "meal\ntrain", **nyc_time,
    })
    zone_summary = _poll_edge_value(
        cdp, page,
        f'(() => {{ const f = document.querySelector("[data-manual-draft-scope]"); '
        f'const d = window.TicketboxManualDrafts; const scope = JSON.parse(f.dataset.manualDraftScope); '
        f'if (!window.__seededR37Shelf) {{ window.__seededR37Shelf = 1; '
        f'd.save(scope, {json.dumps(ref_edit)}, "editing", {edit_draft}); '
        f'd.save(scope, {json.dumps(ref_sub)}, "submitted", {sub_draft}); '
        f'location.hash = "#manual-" + {json.dumps(ref_edit)}; return ""; }} '
        f'if (f.elements.merchant.value !== "纽约编辑架店") return ""; '
        f'return f.querySelector("[data-manual-time] .product-disclosure > summary")?.textContent.trim() || ""; }})()',
    )
    nav_clean = page.request("Page.navigate", {"url": new_url})
    cdp._wait_for_document(page, nav_clean, f"http://127.0.0.1:{port}/web/expenses/new")
    _poll_edge_value(cdp, page, 'document.querySelector("[data-manual-draft-scope]")?.dataset.manualDraftState === "editing" ? "ok" : ""')
    page._events.clear()
    _poll_edge_value(
        cdp, page,
        '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
        '["time_precision","calendar_revision","user_local_date","source_timezone","source_utc_offset_seconds","accounting_date"]'
        '.forEach(n => f.querySelectorAll(`[name="${n}"]`).forEach(el => el.remove())); '
        'window.__pre422 = 1; f.elements.amount_major.value = "not-a-number"; f.elements.spent_at.value = "2026-11-02T09:00"; '
        'f.submit(); return "posted_legacy_422"; })()',
    )
    assert page.wait_for_document(nav_frame_id, f"http://127.0.0.1:{port}/web/expenses/new", timeout=10.0)
    _wait_ready_422_page(cdp, page)
    return zone_summary


def _wait_ready_422_page(cdp, page) -> None:
    _poll_edge_value(
        cdp, page,
        '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
        'const err = document.querySelector("[data-manual-error]"); '
        'return !window.__pre422 && document.readyState === "complete" && '
        'f?.dataset.manualDraftResult === "rejected" && f?.dataset.manualDraftState === "editing" && '
        'err && !err.hidden ? "ready_422" : ""; })()',
    )


def _submit_and_wait_edit(cdp, page, nav_frame_id: str, port: int) -> None:
    page._events.clear()
    _poll_edge_value(cdp, page, '(() => { document.querySelector("[data-manual-submit]").click(); return "clicked"; })()')
    assert page.wait_for_document(nav_frame_id, f"http://127.0.0.1:{port}/web/expenses/", timeout=10.0)
    _poll_edge_value(cdp, page, 'document.readyState === "complete" && location.pathname.endsWith("/edit") ? "on_edit" : ""')


def _edge_legacy_422_shelf_actions(
    cdp, page, nav_frame_id: str, port: int, ledger_id: str, cal_rev: int
) -> dict[str, object]:
    ref_edit, ref_sub = "8" * 31 + "1", "8" * 31 + "2"
    nyc_time = {
        "time_precision": "instant", "calendar_revision": str(cal_rev), "user_local_date": "2026-11-01",
        "source_timezone": "America/New_York", "source_utc_offset_seconds": "-14400", "accounting_date": "2026-11-01",
    }
    zone_summary = _edge_seed_shelf_and_open_legacy_422(
        cdp, page, nav_frame_id, port, ledger_id, nyc_time, ref_edit, ref_sub
    )
    shelf_edit_saved = json.loads(_poll_edge_value(
        cdp, page,
        f'(() => {{ const f = document.querySelector("[data-manual-draft-scope]"); '
        f'const d = window.TicketboxManualDrafts; if (!f || !d) return ""; '
        f'if (!window.__checkedLegacyDom) {{ window.__initialLegacyHasPrecision = Boolean(f.elements.namedItem("time_precision")); '
        f'window.__checkedLegacyDom = 1; f.elements.amount_major.value = "12.00"; '
        f'f.elements.amount_major.dispatchEvent(new Event("input", {{bubbles: true}})); '
        f'const link = Array.from(document.querySelectorAll("[data-manual-draft-shelf] a"))'
        f'.find(a => a.href.endsWith({json.dumps(ref_edit)})); if (!link) return ""; link.click(); return ""; }} '
        f'if (f.elements.merchant.value !== "纽约编辑架店" || f.dataset.manualDraftState !== "editing") return ""; '
        f'f.elements.note.value = "在旧422页补充"; f.elements.note.dispatchEvent(new Event("input", {{bubbles: true}})); '
        f'return JSON.stringify({{ initialHasPrecision: window.__initialLegacyHasPrecision, sameDoc: window.__checkedLegacyDom === 1, saved: d.read({json.dumps(ref_edit)}).values }}); }})()',
    ))
    _poll_edge_value(
        cdp, page,
        f'(() => {{ const f = document.querySelector("[data-manual-draft-scope]"); '
        f'if (!window.__clickedSubFrom422) {{ window.__clickedSubFrom422 = 1; '
        f'window.__origFetch422 = window.fetch; window.fetch = async () => ({{ ok: false, status: 503 }}); '
        f'const link = Array.from(document.querySelectorAll("[data-manual-draft-shelf] a")).find(a => a.href.endsWith({json.dumps(ref_sub)})); '
        f'if (!link) return ""; link.click(); return ""; }} '
        f'if (f.dataset.manualDraftState !== "submitted" || f.querySelector("[data-manual-submit]").disabled) return ""; '
        f'window.fetch = window.__origFetch422; return "ready_post"; }})()',
    )
    _submit_and_wait_edit(cdp, page, nav_frame_id, port)
    sub_acked = _poll_edge_value(
        cdp, page,
        f'window.TicketboxManualDrafts?.read({json.dumps(ref_sub)}) === null ? "acked_sub" : ""',
    )
    return {
        "zoneSummary": zone_summary, "shelfEditSaved": shelf_edit_saved,
        "subAcked": sub_acked, "refSub": ref_sub, "expectedNycTime": nyc_time,
    }


def _post_legacy_422_page(cdp, page, nav_frame_id: str, port: int, ledger_id: str) -> None:
    new_url = f"http://127.0.0.1:{port}/web/expenses/new?ledger_id={ledger_id}"
    nav_clean = page.request("Page.navigate", {"url": new_url})
    cdp._wait_for_document(page, nav_clean, f"http://127.0.0.1:{port}/web/expenses/new")
    _poll_edge_value(cdp, page, 'document.querySelector("[data-manual-draft-scope]")?.dataset.manualDraftState === "editing" ? "ok" : ""')
    page._events.clear()
    _poll_edge_value(
        cdp, page,
        '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
        '["time_precision","calendar_revision","user_local_date","source_timezone","source_utc_offset_seconds","accounting_date"]'
        '.forEach(n => f.querySelectorAll(`[name="${n}"]`).forEach(el => el.remove())); '
        'window.__pre422 = 1; f.elements.amount_major.value = "not-a-number"; f.elements.spent_at.value = "2026-11-02T09:00"; '
        'f.submit(); return "posted_legacy_422"; })()',
    )
    assert page.wait_for_document(nav_frame_id, f"http://127.0.0.1:{port}/web/expenses/new", timeout=10.0)
    _wait_ready_422_page(cdp, page)


def _edge_r38_date_edit_and_march_continue_from_422(
    cdp, page, nav_frame_id: str, port: int, ledger_id: str, cal_rev: int, ref_march: str
) -> None:
    ref_date_only = "8" * 31 + "3"
    date_draft = json.dumps({
        "amount_major": "51.00", "currency_code": "CNY", "home_currency_code": "CNY",
        "merchant": "跨月改日期店", "category": "办公", "spent_at": "", "note": "",
        "time_precision": "date_only", "calendar_revision": str(cal_rev), "user_local_date": "2026-10-31",
        "source_timezone": "Asia/Shanghai", "source_utc_offset_seconds": "", "accounting_date": "",
    })
    march_draft = json.dumps({
        "amount_major": "15.00", "currency_code": "CNY", "home_currency_code": "CNY",
        "merchant": "三月连记历史店", "category": "餐饮", "spent_at": "2026-03-01T09:00", "note": "",
        "time_precision": "instant", "calendar_revision": str(cal_rev), "user_local_date": "2026-03-01",
        "source_timezone": "Asia/Shanghai", "source_utc_offset_seconds": "28800", "accounting_date": "2026-03-01",
    })
    _post_legacy_422_page(cdp, page, nav_frame_id, port, ledger_id)
    _poll_edge_value(
        cdp, page,
        f'(() => {{ const f = document.querySelector("[data-manual-draft-scope]"); '
        f'const d = window.TicketboxManualDrafts; if (!f || !d) return ""; '
        f'if (!window.__seededR38Date) {{ window.__seededR38Date = 1; const scope = JSON.parse(f.dataset.manualDraftScope); '
        f'd.save(scope, {json.dumps(ref_date_only)}, "editing", {date_draft}); '
        f'd.save(scope, {json.dumps(ref_march)}, "submitted", {march_draft}, "", "continue"); '
        f'f.elements.amount_major.value = "12.00"; f.elements.amount_major.dispatchEvent(new Event("input", {{bubbles: true}})); '
        f'location.hash = "#manual-" + {json.dumps(ref_date_only)}; return ""; }} '
        f'if (f.elements.merchant.value !== "跨月改日期店" || !f.elements.user_local_date || f.elements.user_local_date.type === "hidden") return ""; '
        f'f.elements.user_local_date.value = "2026-11-02"; f.elements.user_local_date.dispatchEvent(new Event("input", {{bubbles: true}})); '
        f'return "ready_date_only"; }})()',
    )
    _submit_and_wait_edit(cdp, page, nav_frame_id, port)
    _poll_edge_value(
        cdp, page,
        f'window.TicketboxManualDrafts?.read({json.dumps(ref_date_only)}) === null ? "acked_date" : ""',
    )
    _post_legacy_422_page(cdp, page, nav_frame_id, port, ledger_id)
    _poll_edge_value(
        cdp, page,
        f'(() => {{ const f = document.querySelector("[data-manual-draft-scope]"); '
        f'const d = window.TicketboxManualDrafts; if (!f || !d) return ""; '
        f'if (!window.__openedMarch422) {{ window.__openedMarch422 = 1; '
        f'f.elements.amount_major.value = "12.00"; f.elements.amount_major.dispatchEvent(new Event("input", {{bubbles: true}})); '
        f'location.hash = "#manual-" + {json.dumps(ref_march)}; return ""; }} '
        f'if (d.read({json.dumps(ref_march)}) !== null || f.dataset.manualDraftState !== "editing") return ""; '
        f'f.elements.amount_major.value = "2.30"; f.elements.amount_major.dispatchEvent(new Event("input", {{bubbles: true}})); '
        f'return "ready_next_230"; }})()',
    )
    _submit_and_wait_edit(cdp, page, nav_frame_id, port)


def _post_dirty_legacy_422_page(cdp, page, nav_frame_id: str, port: int, ledger_id: str) -> None:
    new_url = f"http://127.0.0.1:{port}/web/expenses/new?ledger_id={ledger_id}"
    nav_clean = page.request("Page.navigate", {"url": new_url})
    cdp._wait_for_document(page, nav_clean, f"http://127.0.0.1:{port}/web/expenses/new")
    _poll_edge_value(cdp, page, 'document.querySelector("[data-manual-draft-scope]")?.dataset.manualDraftState === "editing" ? "ok" : ""')
    page._events.clear()
    _poll_edge_value(
        cdp, page,
        '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
        '["time_precision","calendar_revision","user_local_date","source_timezone","source_utc_offset_seconds","accounting_date"]'
        '.forEach(n => f.querySelectorAll(`[name="${n}"]`).forEach(el => el.remove())); '
        'window.__pre422 = 1; f.elements.merchant.value = "四月拒绝稿商家"; f.elements.amount_major.value = "not-a-number"; '
        'f.elements.spent_at.value = "2026-04-02T09:00"; f.submit(); return "posted_dirty_422"; })()',
    )
    assert page.wait_for_document(nav_frame_id, f"http://127.0.0.1:{port}/web/expenses/new", timeout=10.0)
    _wait_ready_422_page(cdp, page)


def _edge_r39_original_handoff_step(
    cdp, page, port: int, ledger_id: str, cal_rev: int, ref_crlf_rec: str
) -> str:
    new_url = f"http://127.0.0.1:{port}/web/expenses/new?ledger_id={ledger_id}"
    confirmed_url = f"http://127.0.0.1:{port}/web/confirmed?ledger_id={ledger_id}"
    nav = page.request("Page.navigate", {"url": new_url})
    cdp._wait_for_document(page, nav, f"http://127.0.0.1:{port}/web/expenses/new")
    base_vals = {
        "amount_major": "26.00", "currency_code": "CNY", "home_currency_code": "CNY",
        "merchant": "历史CRLF回执店", "category": "餐饮", "spent_at": "2026-11-01T01:30", "note": "meal\ntrain",
        "time_precision": "instant", "calendar_revision": str(cal_rev), "user_local_date": "2026-11-01",
        "source_timezone": "America/New_York", "source_utc_offset_seconds": "-14400", "accounting_date": "2026-11-01",
    }
    meta_json = _poll_edge_value(
        cdp, page,
        f'(() => {{ const f = document.querySelector("[data-manual-draft-scope]"); '
        f'const d = window.TicketboxManualDrafts; if (!f || !d || !window.TicketboxManualOriginal) return ""; '
        f'if (!window.__r39SeedNeg) {{ window.__r39SeedNeg = 1; const scope = JSON.parse(f.dataset.manualDraftScope); '
        f'const file = new File([new Uint8Array([255,216,255,217])], "r39.jpg", {{type: "image/jpeg"}}); '
        f'window.TicketboxManualOriginal.retain(scope, {json.dumps(ref_crlf_rec)}, file).then(meta => {{ '
        f'd.save(scope, {json.dumps(ref_crlf_rec)}, "blocked", {{...{json.dumps(base_vals)}, note: "meal\\ntaxi", original_file: meta}}, "conflict"); '
        f'window.__r39MetaOut = meta; }}); return ""; }} return window.__r39MetaOut || ""; }})()',
    )
    cdp._wait_for_document(page, page.request("Page.navigate", {"url": confirmed_url}), f"http://127.0.0.1:{port}/web/confirmed")
    cdp._wait_for_document(page, page.request("Page.navigate", {"url": f"{new_url}#manual-{ref_crlf_rec}"}), f"http://127.0.0.1:{port}/web/expenses/new")
    neg_preserved = _poll_edge_value(
        cdp, page,
        f'(() => {{ const f = document.querySelector("[data-manual-draft-scope]"); '
        f'const d = window.TicketboxManualDrafts; const att = window.TicketboxAttachmentDrafts?.store; '
        f'if (!f || !d || !att || f.dataset.manualReconciling || f.dataset.manualDraftState !== "blocked") return ""; '
        f'if (!window.__r39CheckedNeg) {{ window.__r39CheckedNeg = 1; const scope = JSON.parse(f.dataset.manualDraftScope); '
        f'window.TicketboxManualOriginal.read(scope, {json.dumps(ref_crlf_rec)}, {json.dumps(meta_json)}).then(blob => {{ '
        f'const ok = Boolean(blob) && att.read({json.dumps(ref_crlf_rec)}) === null; '
        f'localStorage.removeItem(d.key({json.dumps(ref_crlf_rec)})); '
        f'd.save(scope, {json.dumps(ref_crlf_rec)}, "blocked", {{...{json.dumps(base_vals)}, original_file: {json.dumps(meta_json)}}}, "conflict"); '
        f'window.__r39NegDone = String(ok); }}); return ""; }} return window.__r39NegDone || ""; }})()',
    )
    cdp._wait_for_document(page, page.request("Page.navigate", {"url": confirmed_url}), f"http://127.0.0.1:{port}/web/confirmed")
    cdp._wait_for_document(page, page.request("Page.navigate", {"url": new_url}), f"http://127.0.0.1:{port}/web/expenses/new")
    no_fetch_ok = _poll_edge_value(
        cdp, page,
        f'(() => {{ const f = document.querySelector("[data-manual-draft-scope]"); '
        f'const act = document.querySelector("[data-manual-draft-actions]"); '
        f'if (!f || !act) return ""; '
        f'if (!window.__r40NoFetchTriggered) {{ if (f.dataset.manualDraftState !== "editing") return ""; '
        f'window.__r40NoFetchTriggered = 1; delete window.fetch; location.hash = "#manual-" + {json.dumps(ref_crlf_rec)}; return ""; }} '
        f'if (f.dataset.manualDraftState !== "blocked") return ""; '
        f'const st = f.querySelector("[data-manual-draft-status]")?.textContent || ""; '
        f'return String(act.hidden && !f.querySelector("[data-manual-result]").hidden && st.includes("待核实") && !st.includes("已被另一笔记录使用")); }})()',
    )
    cdp._wait_for_document(page, page.request("Page.navigate", {"url": confirmed_url}), f"http://127.0.0.1:{port}/web/confirmed")
    cdp._wait_for_document(page, page.request("Page.navigate", {"url": f"{new_url}#manual-{ref_crlf_rec}"}), f"http://127.0.0.1:{port}/web/expenses/new")
    return _poll_edge_value(
        cdp, page,
        f'(() => {{ const f = document.querySelector("[data-manual-draft-scope]"); '
        f'const d = window.TicketboxManualDrafts; const att = window.TicketboxAttachmentDrafts?.store; '
        f'if (!f || !d || !att || f.dataset.manualReconciling || d.read({json.dumps(ref_crlf_rec)}) !== null) return ""; '
        f'const link = document.querySelector("[data-manual-saved-link]"); '
        f'return JSON.stringify({{ negPreserved: {json.dumps(neg_preserved)} === "true", noFetchPending: {json.dumps(no_fetch_ok)} === "true", hasTask: Boolean(att.read({json.dumps(ref_crlf_rec)})), href: link?.getAttribute("href") || "" }}); }})()',
    )


_FULL_LEGACY_22_EMPTY_EXTRAS = {
    "return_to": "", "return_recurring_public_id": "", "return_month": "", "return_payment_expense_id": "",
    "original_file": "", "funding_json": "[]", "category_choice": "", "category_manual": "",
    "return_filter": "", "return_page": "", "return_tag": "", "return_query": "",
    "return_category": "", "return_home_currency_code": "", "return_payment_month": "",
}


def _edge_r39_legacy_22_continue_and_single_from_422(
    cdp, page, nav_frame_id: str, port: int, ledger_id: str, ref_22_cont: str, ref_22_single: str
) -> dict[str, object]:
    d_cont = json.dumps({
        **_FULL_LEGACY_22_EMPTY_EXTRAS,
        "amount_major": "16.00", "currency_code": "CNY", "home_currency_code": "CNY",
        "merchant": "旧22连记历史店", "category": "餐饮", "spent_at": "2026-03-01T09:00", "note": "",
    })
    d_single = json.dumps({
        **_FULL_LEGACY_22_EMPTY_EXTRAS,
        "amount_major": "17.00", "currency_code": "CNY", "home_currency_code": "CNY",
        "merchant": "旧22单笔历史店", "category": "餐饮", "spent_at": "2026-03-01T09:00", "note": "",
    })
    _post_dirty_legacy_422_page(cdp, page, nav_frame_id, port, ledger_id)
    cont_meta = json.loads(_poll_edge_value(
        cdp, page,
        f'(() => {{ const f = document.querySelector("[data-manual-draft-scope]"); '
        f'const err = document.querySelector("[data-manual-error]"); const d = window.TicketboxManualDrafts; if (!f || !d) return ""; '
        f'if (!window.__seededR39_22c) {{ window.__seededR39_22c = 1; const scope = JSON.parse(f.dataset.manualDraftScope); '
        f'const rc = d.save(scope, {json.dumps(ref_22_cont)}, "submitted", {d_cont}, "", "continue"); '
        f'const rs = d.save(scope, {json.dumps(ref_22_single)}, "submitted", {d_single}); '
        f'window.__r40FieldCounts = [Object.keys(rc.values).length, Object.keys(rs.values).length]; '
        f'f.elements.amount_major.value = "12.00"; f.elements.amount_major.dispatchEvent(new Event("input", {{bubbles: true}})); '
        f'location.hash = "#manual-" + {json.dumps(ref_22_cont)}; return ""; }} '
        f'if (d.read({json.dumps(ref_22_cont)}) !== null || f.dataset.manualDraftState !== "editing") return ""; '
        f'f.elements.amount_major.value = "3.40"; f.elements.amount_major.dispatchEvent(new Event("input", {{bubbles: true}})); '
        f'return JSON.stringify({{ counts: window.__r40FieldCounts, errHidden: Boolean(err?.hidden) }}); }})()',
    ))
    _submit_and_wait_edit(cdp, page, nav_frame_id, port)
    _post_dirty_legacy_422_page(cdp, page, nav_frame_id, port, ledger_id)
    _poll_edge_value(
        cdp, page,
        f'(() => {{ const f = document.querySelector("[data-manual-draft-scope]"); '
        f'const d = window.TicketboxManualDrafts; if (!f || !d) return ""; '
        f'if (!window.__openedR39_22s) {{ window.__openedR39_22s = 1; '
        f'f.elements.amount_major.value = "12.00"; f.elements.amount_major.dispatchEvent(new Event("input", {{bubbles: true}})); '
        f'location.hash = "#manual-" + {json.dumps(ref_22_single)}; return ""; }} '
        f'if (d.read({json.dumps(ref_22_single)}) !== null || f.dataset.manualDraftState !== "editing") return ""; '
        f'f.elements.amount_major.value = "4.50"; f.elements.amount_major.dispatchEvent(new Event("input", {{bubbles: true}})); '
        f'return "ready_450"; }})()',
    )
    _submit_and_wait_edit(cdp, page, nav_frame_id, port)
    return cont_meta


def _edge_r40_recurring_unspec_currency_from_422(
    cdp, page, nav_frame_id: str, port: int, ledger_id: str, series_id: str, ref_unspec: str
) -> dict[str, object]:
    rec_url = (
        f"http://127.0.0.1:{port}/web/expenses/new?ledger_id={ledger_id}"
        f"&return_to=recurring_occurrence&return_recurring_public_id={series_id}&return_month=2026-11"
    )
    nav = page.request("Page.navigate", {"url": rec_url})
    cdp._wait_for_document(page, nav, f"http://127.0.0.1:{port}/web/expenses/new")
    _poll_edge_value(cdp, page, 'document.querySelector("[data-manual-draft-scope]")?.dataset.manualDraftState === "editing" ? "ok" : ""')
    page._events.clear()
    _poll_edge_value(
        cdp, page,
        '(() => { const f = document.querySelector("[data-manual-draft-scope]"); '
        'window.__pre422 = 1; f.elements.currency_code.value = "USD"; f.elements.amount_major.value = "not-a-number"; '
        'f.submit(); return "posted_rec_422"; })()',
    )
    assert page.wait_for_document(nav_frame_id, f"http://127.0.0.1:{port}/web/expenses/new", timeout=10.0)
    _wait_ready_422_page(cdp, page)
    draft_unspec = json.dumps({
        "amount_major": "19.00", "currency_code": "USD", "home_currency_code": "CNY",
        "merchant": "未知币种周期订阅", "category": "其他", "spent_at": "2026-03-01T09:00", "note": "",
        "return_to": "recurring_occurrence", "return_recurring_public_id": series_id,
        "return_month": "2026-11", "return_payment_expense_id": "",
    })
    unspec_check = json.loads(_poll_edge_value(
        cdp, page,
        f'(() => {{ const f = document.querySelector("[data-manual-draft-scope]"); '
        f'const d = window.TicketboxManualDrafts; if (!f || !d) return ""; '
        f'if (!window.__seededR40Unspec) {{ window.__seededR40Unspec = 1; const scope = JSON.parse(f.dataset.manualDraftScope); '
        f'd.save(scope, {json.dumps(ref_unspec)}, "submitted", {draft_unspec}); '
        f'f.elements.amount_major.value = "12.00"; f.elements.amount_major.dispatchEvent(new Event("input", {{bubbles: true}})); '
        f'location.hash = "#manual-" + {json.dumps(ref_unspec)}; return ""; }} '
        f'if (d.read({json.dumps(ref_unspec)}) !== null || f.dataset.manualDraftState !== "editing") return ""; '
        f'const initEmpty = f.elements.currency_code.value === "" && f.elements.currency_code.required === true; '
        f'f.elements.amount_major.value = "20.00"; f.elements.amount_major.dispatchEvent(new Event("input", {{bubbles: true}})); '
        f'f.querySelector("[data-manual-submit]").click(); '
        f'const blockedEmpty = f.dataset.manualDraftState === "editing" && d.read(f.elements.client_ref.value)?.phase !== "submitted"; '
        f'f.elements.currency_code.value = "USD"; f.elements.currency_code.dispatchEvent(new Event("change", {{bubbles: true}})); '
        f'return JSON.stringify({{ initEmpty, blockedEmpty }}); }})()',
    ))
    _submit_and_wait_edit(cdp, page, nav_frame_id, port)
    return unspec_check


def _run_edge_r37_probe(
    edge: str, cdp, profile: Path, port: int, ledger_id: str, cal_rev: int,
    ref_crlf_rec: str, ref_crlf_ret: str, ref_march: str, ref_22_cont: str, ref_22_single: str,
    series_id: str, ref_unspec: str,
) -> dict[str, object]:
    profile.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        [
            edge, "--headless=new", "--window-size=1440,900", "--disable-background-networking",
            "--disable-gpu", "--no-first-run", "--remote-allow-origins=*", "--remote-debugging-port=0",
            f"--user-data-dir={profile}", "about:blank",
        ],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    page = browser_ep = None
    try:
        dt_port, browser_path = cdp._wait_for_devtools(profile, proc)
        browser_ep = f"ws://127.0.0.1:{dt_port}{browser_path}"
        page = cdp._WebSocket(cdp._page_websocket(dt_port))
        page.request("Page.enable")
        page.request("Page.setLifecycleEventsEnabled", {"enabled": True})
        nav = page.request("Page.navigate", {"url": f"http://127.0.0.1:{port}/__test_r37_edge_session"})
        cdp._wait_for_document(page, nav, f"http://127.0.0.1:{port}/web/expenses/new")
        frame_id = str(nav["frameId"])
        fresh_reconciled = _edge_fresh_multiline_reconcile(cdp, page, port, ledger_id)
        part_crlf = _edge_prefix_crlf_reconcile_and_retry(
            cdp, page, frame_id, port, ledger_id, cal_rev, ref_crlf_rec, ref_crlf_ret
        )
        part_422 = _edge_legacy_422_shelf_actions(cdp, page, frame_id, port, ledger_id, cal_rev)
        _edge_r38_date_edit_and_march_continue_from_422(cdp, page, frame_id, port, ledger_id, cal_rev, ref_march)
        orig_handoff = json.loads(_edge_r39_original_handoff_step(cdp, page, port, ledger_id, cal_rev, ref_crlf_rec))
        cont_22_meta = _edge_r39_legacy_22_continue_and_single_from_422(
            cdp, page, frame_id, port, ledger_id, ref_22_cont, ref_22_single
        )
        unspec_meta = _edge_r40_recurring_unspec_currency_from_422(
            cdp, page, frame_id, port, ledger_id, series_id, ref_unspec
        )
        return {
            "freshReconciled": fresh_reconciled, "origHandoff": orig_handoff,
            "cont22Meta": cont_22_meta, "unspecMeta": unspec_meta, **part_crlf, **part_422,
        }
    finally:
        cdp._stop_edge(proc, page=page, browser_endpoint=browser_ep)


def _assert_r38_json_api_newline_fingerprint_symmetry(installed_web: _InstalledWeb, session_token: str) -> None:
    from uuid import uuid4 as _uuid4

    from tests._runtime_protocol import current_protocol_headers

    headers = current_protocol_headers({"Authorization": f"Bearer {session_token}"})
    # Order 1: CRLF first (200), exact CRLF replay (200), LF second (422 idempotency_key_reused):
    ref_crlf_first = str(_uuid4())
    r1 = installed_web.browser.post(
        "/api/expenses/manual", headers=headers,
        json={"client_ref": ref_crlf_first, "home_currency_code": "CNY", "amount_cents": 1200, "merchant": "JSON对称A", "category": "餐饮", "note": "meal\r\ntrain"},
    )
    assert r1.status_code == 200, r1.text
    r1_same = installed_web.browser.post(
        "/api/expenses/manual", headers=headers,
        json={"client_ref": ref_crlf_first, "home_currency_code": "CNY", "amount_cents": 1200, "merchant": "JSON对称A", "category": "餐饮", "note": "meal\r\ntrain"},
    )
    assert r1_same.status_code == 200 and r1_same.json()["id"] == r1.json()["id"]
    r1_lf = installed_web.browser.post(
        "/api/expenses/manual", headers=headers,
        json={"client_ref": ref_crlf_first, "home_currency_code": "CNY", "amount_cents": 1200, "merchant": "JSON对称A", "category": "餐饮", "note": "meal\ntrain"},
    )
    assert r1_lf.status_code == 422 and r1_lf.json()["error"] == "idempotency_key_reused"
    # Order 2: LF first (200), CRLF second (422 idempotency_key_reused):
    ref_lf_first = str(_uuid4())
    r2 = installed_web.browser.post(
        "/api/expenses/manual", headers=headers,
        json={"client_ref": ref_lf_first, "home_currency_code": "CNY", "amount_cents": 1300, "merchant": "JSON对称B", "category": "餐饮", "note": "meal\ntrain"},
    )
    assert r2.status_code == 200, r2.text
    r2_crlf = installed_web.browser.post(
        "/api/expenses/manual", headers=headers,
        json={"client_ref": ref_lf_first, "home_currency_code": "CNY", "amount_cents": 1300, "merchant": "JSON对称B", "category": "餐饮", "note": "meal\r\ntrain"},
    )
    assert r2_crlf.status_code == 422 and r2_crlf.json()["error"] == "idempotency_key_reused"


def _assert_r40_db_rows(rows: list[Expense], device_id: int, now_ref: datetime) -> None:
    cont_22_orig = [r for r in rows if r.draft_idempotency_key == f"{device_id}:{'9' * 31}4"][0]
    single_22_orig = [r for r in rows if r.draft_idempotency_key == f"{device_id}:{'9' * 31}5"][0]
    assert cont_22_orig.accounting_date == date(2026, 3, 1)
    assert single_22_orig.accounting_date == date(2026, 3, 1)
    cont_22_next = [r for r in rows if r.merchant == "旧22连记历史店" and r.amount_cents == 340][0]
    assert cont_22_next.time_precision == "instant"
    assert cont_22_next.source_timezone == "Asia/Shanghai"
    assert cont_22_next.source_utc_offset_seconds == 28800
    assert cont_22_next.accounting_date == cont_22_next.user_local_date
    assert abs((cont_22_next.expense_time - now_ref).total_seconds()) < 30
    single_450 = [r for r in rows if r.amount_cents == 450][0]
    assert single_450.merchant is None
    assert single_450.category == "其他"
    assert single_450.time_precision == "instant"
    assert single_450.source_timezone == "Asia/Shanghai"
    assert single_450.source_utc_offset_seconds == 28800
    assert single_450.accounting_date == single_450.user_local_date
    assert abs((single_450.expense_time - now_ref).total_seconds()) < 30
    unspec_rows = [r for r in rows if r.merchant == "未知币种周期订阅"]
    assert [(r.original_currency_code, r.original_amount_minor, r.home_currency_code) for r in unspec_rows] == [
        ("USD", 1900, "CNY"),
        ("USD", 2000, "CNY"),
    ]
    assert abs((unspec_rows[1].expense_time - now_ref).total_seconds()) < 30


def _assert_r37_edge_and_db_outcome(outcome: dict[str, object], ledger_id: str, device_id: int) -> None:
    assert outcome["freshReconciled"] == "reconciled"
    assert outcome["crlfReconciled"] == "pre_blocked_recovered"
    assert outcome["resultRecovered"] == "result_ok"
    assert outcome["conflictSnap"] == "blocked|conflict|false"
    assert outcome["crlfRetryAcked"] == "acked"
    assert outcome["zoneSummary"] == "发生地区与账务归属 · America/New_York"
    assert outcome["shelfEditSaved"]["initialHasPrecision"] is False
    assert outcome["shelfEditSaved"]["sameDoc"] is True
    saved_edit = outcome["shelfEditSaved"]["saved"]
    assert saved_edit["note"] == "在旧422页补充"
    for key, val in outcome["expectedNycTime"].items():
        assert saved_edit[key] == val, f"{key}: {saved_edit.get(key)} != {val}"
    assert outcome["subAcked"] == "acked_sub"
    assert outcome["origHandoff"]["negPreserved"] is True
    assert outcome["origHandoff"]["noFetchPending"] is True
    assert outcome["origHandoff"]["hasTask"] is True
    assert f"#attachment-{'9' * 31}1" in outcome["origHandoff"]["href"]
    assert outcome["cont22Meta"]["counts"] == [22, 22]
    assert outcome["cont22Meta"]["errHidden"] is True
    assert outcome["unspecMeta"] == {"initEmpty": True, "blockedEmpty": True}
    now_ref = now_utc()
    with SessionLocal() as db:
        rows = db.scalars(select(Expense).where(Expense.tenant_id == ledger_id).order_by(Expense.id.asc())).all()
        by_merch = {r.merchant: r for r in rows}
        cny_rows = [
            (r.merchant, r.amount_cents, r.note)
            for r in rows
            if not (r.merchant or "").startswith("JSON对称") and r.merchant != "未知币种周期订阅"
        ]
        assert cny_rows == [
            ("历史CRLF回执店", 2600, "meal\r\ntrain"),
            ("历史CRLF重试店", 3100, "meal\r\ntrain"),
            ("三月连记历史店", 1500, ""),
            ("旧22连记历史店", 1600, ""),
            ("旧22单笔历史店", 1700, ""),
            ("多行新提交店", 1850, "meal\ntrain"),
            ("纽约重提架店", 6800, "meal\ntrain"),
            ("跨月改日期店", 5100, ""),
            ("三月连记历史店", 230, ""),
            ("旧22连记历史店", 340, ""),
            (None, 450, ""),
        ]
        nyc_sub = by_merch["纽约重提架店"]
        assert nyc_sub.draft_idempotency_key == f"{device_id}:{outcome['refSub']}"
        assert nyc_sub.source_timezone == "America/New_York"
        assert nyc_sub.source_utc_offset_seconds == -14400
        assert nyc_sub.accounting_date == date(2026, 11, 1)
        date_edited = by_merch["跨月改日期店"]
        assert date_edited.time_precision == "date_only"
        assert date_edited.user_local_date == date(2026, 11, 2)
        assert date_edited.accounting_date == date(2026, 11, 2)
        march_rows = [r for r in rows if r.merchant == "三月连记历史店"]
        assert [(r.amount_cents, r.accounting_date) for r in march_rows] == [
            (1500, date(2026, 3, 1)),
            (230, march_rows[1].accounting_date),
        ]
        assert march_rows[1].accounting_date != date(2026, 3, 1)
        assert abs((march_rows[1].expense_time - now_ref).total_seconds()) < 30
        _assert_r40_db_rows(rows, device_id, now_ref)


def _seed_unspec_recurring_and_receipt(
    db, *, ledger_id: str, account_id: int, device_id: int, client_ref: str
) -> str:
    from app.models import ApiIdempotencyKey, RecurringItem
    from app.routes import web_expense_create
    from app.services.expense_response_service import expense_to_response
    from app.services.expense_service._create import _insert_manual_expense
    from app.services.manual_expense_receipt import (
        _manual_receipt_key,
        _manual_request_fingerprint,
        local_ref_storage_key,
    )

    resolve_write_capability(db)
    series = RecurringItem(
        tenant_id=ledger_id, merchant_key="未知币种周期订阅", merchant_name="未知币种周期订阅",
        frequency="monthly", home_currency_code="USD", baseline_amount_cents=2000,
        last_amount_cents=2000, status="active",
    )
    db.add(series)
    db.flush()
    payload = web_expense_create._manual_expense_payload(
        amount_major="19.00", currency_code="USD", merchant="未知币种周期订阅",
        category="其他", note="", spent_at="2026-03-01T09:00",
        client_ref=client_ref, home_currency="CNY", time_fields=None,
    )
    payload.funding = []
    fp = _manual_request_fingerprint(payload)
    expense = _insert_manual_expense(
        db, payload, ledger_id,
        draft_idempotency_key=local_ref_storage_key(device_id, client_ref),
        draft_request_fingerprint=fp, actor_account_id=account_id, actor_device_id=device_id,
    )
    receipt = expense_to_response(db, tenant_id=ledger_id, expense=expense)
    now = now_utc()
    db.add(ApiIdempotencyKey(
        tenant_id=ledger_id, idempotency_key=_manual_receipt_key(device_id, client_ref),
        operation="create_manual_expense", target_type="expense", resource_type="expense",
        resource_id=str(expense.id), request_fingerprint=fp, status="succeeded",
        response_body=receipt.model_dump(mode="json"), created_at=now, completed_at=now,
        expires_at=now + timedelta(days=30),
    ))
    db.commit()
    return series.public_id


def _seed_all_r37_receipts(
    ledger_id: str, session_token: str,
    ref_crlf_rec: str, ref_crlf_ret: str, ref_march: str, ref_22_cont: str, ref_22_single: str, ref_unspec: str,
) -> tuple[int, int, str]:
    from app.models import AuthToken
    from app.services.identity_service import hash_secret
    from app.services.ledger_calendar_service import current_calendar

    with SessionLocal() as db:
        resolve_write_capability(db)
        tok = db.scalar(select(AuthToken).where(AuthToken.token_hash == hash_secret(session_token)))
        assert tok is not None and tok.device_id is not None
        cal = current_calendar(db, ledger_id=ledger_id)
        assert cal.timezone_name == "Asia/Shanghai"
        cal_rev, device_id = cal.revision, tok.device_id
        _seed_prefix_crlf_manual_receipt(
            db, ledger_id=ledger_id, account_id=tok.account_id, device_id=device_id,
            client_ref=ref_crlf_rec, amount_cents=2600, merchant="历史CRLF回执店", cal_rev=cal_rev,
        )
        _seed_prefix_crlf_manual_receipt(
            db, ledger_id=ledger_id, account_id=tok.account_id, device_id=device_id,
            client_ref=ref_crlf_ret, amount_cents=3100, merchant="历史CRLF重试店", cal_rev=cal_rev,
        )
        _seed_march_manual_receipt(
            db, ledger_id=ledger_id, account_id=tok.account_id, device_id=device_id,
            client_ref=ref_march, cal_rev=cal_rev,
        )
        _seed_legacy_22_manual_receipt(
            db, ledger_id=ledger_id, account_id=tok.account_id, device_id=device_id,
            client_ref=ref_22_cont, amount_cents=1600, merchant="旧22连记历史店",
        )
        _seed_legacy_22_manual_receipt(
            db, ledger_id=ledger_id, account_id=tok.account_id, device_id=device_id,
            client_ref=ref_22_single, amount_cents=1700, merchant="旧22单笔历史店",
        )
        series_id = _seed_unspec_recurring_and_receipt(
            db, ledger_id=ledger_id, account_id=tok.account_id, device_id=device_id, client_ref=ref_unspec,
        )
        return cal_rev, device_id, series_id


def _serve_and_run_r37_probe(listener, series_id: str, fn) -> dict[str, object]:
    from types import SimpleNamespace

    from app.routes import _web_manual_continue as mc_route

    real_get = mc_route.get_recurring_item

    def _get_item(db, tenant_id: str, public_id: str):
        item = real_get(db, tenant_id=tenant_id, public_id=public_id)
        if public_id == series_id:
            return SimpleNamespace(merchant_name=item.merchant_name, home_currency_code=None, baseline_amount_cents=item.baseline_amount_cents)
        return item

    server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
    with patch.object(mc_route, "get_recurring_item", _get_item):
        thread = threading.Thread(target=lambda: server.run(sockets=[listener]), daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and time.monotonic() < deadline:
                time.sleep(0.02)
            return fn()
        finally:
            app.routes[:] = [r for r in app.routes if getattr(r, "path", "") != "/__test_r37_edge_session"]
            server.should_exit = True
            thread.join(timeout=5)


def test_j5b_real_edge_multiline_note_and_legacy_422_draft_shelf_parity(
    installed_web: _InstalledWeb, tmp_path: Path
) -> None:
    from app.config import get_settings

    ledger_id = installed_web.shared_ledger_id
    session_token = _connect_local_session(installed_web, ledger_id=ledger_id, next_url="/web/expenses/new")
    _assert_r38_json_api_newline_fingerprint_symmetry(installed_web, session_token)
    ref_crlf_rec, ref_crlf_ret, ref_march = "9" * 31 + "1", "9" * 31 + "2", "9" * 31 + "3"
    ref_22_cont, ref_22_single, ref_unspec = "9" * 31 + "4", "9" * 31 + "5", "9" * 31 + "6"
    edge, cdp = browser_runtime._discover_database_browser(), browser_runtime._edge_cdp()
    initial_path = f"/web/expenses/new?ledger_id={ledger_id}"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]

        @app.get("/__test_r37_edge_session")
        def _test_r37_edge_session():
            resp = Response(status_code=303, headers={"Location": initial_path})
            set_session_cookie(resp, session_token)
            return resp

        with (
            patch.dict(os.environ, {"XPJ_EXTRA_LOOPBACK_HOSTS": f"127.0.0.1:{port}", "OCR_DEFAULT_TIMEZONE": "UTC"}),
            patch("app.main.start_fx_rate_scheduler", return_value=None),
        ):
            get_settings.cache_clear()
            try:
                assert get_settings().ocr_default_timezone == "UTC"
                cal_rev, device_id, series_id = _seed_all_r37_receipts(
                    ledger_id, session_token, ref_crlf_rec, ref_crlf_ret, ref_march,
                    ref_22_cont, ref_22_single, ref_unspec,
                )
                outcome = _serve_and_run_r37_probe(
                    listener,
                    series_id,
                    lambda: _run_edge_r37_probe(
                        edge, cdp, tmp_path / "edge-r37", port, ledger_id, cal_rev,
                        ref_crlf_rec, ref_crlf_ret, ref_march, ref_22_cont, ref_22_single,
                        series_id, ref_unspec,
                    ),
                )
            finally:
                get_settings.cache_clear()
    _assert_r37_edge_and_db_outcome(outcome, ledger_id, device_id)
