"""Focused real-runtime regression tests for simplified user journeys J1-J5."""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from decimal import Decimal
from html import unescape
from uuid import uuid4

from sqlalchemy import select
from starlette.responses import PlainTextResponse

from app.database import SessionLocal
from app.main import app
from app.middleware.csrf import CSRF_COOKIE_NAME
from app.models import AccountMovement, BackgroundTask, ExchangeRate, Expense, FinancialAccount
from app.routes.web_auth import PAIRING_ATTEMPT_COOKIE_NAME, SESSION_COOKIE_NAME
from app.services import owner_console_service as owner_svc
from app.services.category_preference_service import ensure_category_preference_for_name
from app.services.currency_binding_service import resolve_write_capability
from app.services.duplicate_service import mark_duplicate_status
from app.services.expense_accounting_time_service import refresh_legacy_expense_time
from app.services.expense_service._enrich import (
    _apply_enrichment,
    _enrichment_occ_snapshot,
    _PreparedEnrichment,
)
from app.services.funds_query import account_balance
from app.services.ocr_service._apply import (
    _apply_ocr_home_snapshot,
    _expense_ocr_materialization_money_context,
)
from app.services.ocr_service._models import OcrExtraction, OcrResult, OcrRun
from app.services.receipt_item_service import replace_ocr_draft_items
from app.services.receipt_parse_service import ParsedReceiptItem
from app.services.time_service import now_utc
from tests._journey_test_support import (
    DB_MARKS,
    NEW,
    ORIGIN,
    BrowserPage,
    Journey,
    browser_page,
    hidden,
    installed_web,
    journey,
    seed_pending,
)

__all__ = ["browser_page", "installed_web", "journey"]
pytestmark = DB_MARKS


def _funding_account(journey: Journey, *, name: str, currency: str = "CNY") -> str:
    with SessionLocal() as db:
        resolve_write_capability(db)
        account = FinancialAccount(
            tenant_id=journey.ledger,
            owner_account_id=journey.installed.installation_account_id,
            visibility="ledger",
            name=name,
            kind="bank",
            currency_code=currency,
            balance_known=True,
            opening_date=date(2026, 1, 1),
            opening_source="期初核对",
        )
        db.add(account)
        db.flush()
        db.add(AccountMovement(
            tenant_id=journey.ledger, account_id=account.id, event_public_id=account.public_id,
            component_id="opening", kind="opening", amount_minor=50_000, home_amount_cents=50_000,
            home_currency_code="CNY", occurred_on=date(2026, 1, 1), note="期初",
            actor_account_id=journey.installed.installation_account_id,
        ))
        db.commit()
        return account.public_id


def _select_usd_funding(page: BrowserPage, journey: Journey, account_id: str) -> None:
    spending_date = date.fromisoformat(page.js('document.querySelector("[name=spent_at]").value.slice(0, 10)'))
    with SessionLocal() as db:
        resolve_write_capability(db)
        db.add(ExchangeRate(
            tenant_id=journey.ledger, currency_code="USD", home_currency_code="CNY",
            rate_date=spending_date, rate_to_cny=Decimal("7"),
        ))
        db.commit()
    page.script(
        'document.querySelector("[data-funding-add]").click(); '
        'const sel = f.querySelector("[data-funding-rows] select"); '
        'sel.value = args[0]; sel.dispatchEvent(new Event("change", {bubbles:true}));',
        account_id,
    )


def _lose_continue_response(page: BrowserPage) -> dict:
    page.script("""
        const realFetch = window.fetch.bind(window);
        window.fetch = async (url, init) => {
          const response = await realFetch(url, init);
          if (new Headers(init?.headers).get("X-Ticketbox-Manual-Continue") === "1") {
            window.__acceptedContinue = await response.clone().json();
            throw new TypeError("simulated lost response after commit");
          }
          return response;
        };
        f.querySelector("[data-manual-next-entry]").click();
    """)
    accepted = page.wait("window.__acceptedContinue")
    assert "ack" in accepted, accepted.get("error")
    return accepted


def test_j1_expired_owner_entry_preserves_target_ledger_across_reordered_tabs(installed_web) -> None:
    with SessionLocal() as db:
        ledger_a = owner_svc.do_create_ledger(db, name="旅行账本").ledger_id
        ledger_b = owner_svc.do_create_ledger(db, name="装修账本").ledger_id

    owner_page = installed_web.browser.get("/owner/ledgers")
    csrf_cookie = owner_page.cookies.get(CSRF_COOKIE_NAME) or installed_web.browser.cookies.get(CSRF_COOKIE_NAME)
    assert csrf_cookie

    def open_target(target_id: str):
        form_html = next(
            c for c in re.findall(r'<form[^>]*action="/web/auth/ledgers"[^>]*>.*?</form>', owner_page.text, flags=re.DOTALL)
            if f'value="{target_id}"' in c and 'value="/web"' in c
        )
        r1 = installed_web.browser.post(
            "/web/auth/ledgers",
            data={k: unescape(v) for k, v in re.findall(r'name="([^"]+)"[^>]*value="([^"]*)"', form_html)},
            headers={"Cookie": f"{CSRF_COOKIE_NAME}={csrf_cookie}", "Origin": ORIGIN},
            follow_redirects=False,
        )
        assert r1.status_code == 303 and r1.headers["location"].startswith("/web/auth/local")
        local_page = installed_web.browser.get(r1.headers["location"])
        assert f'value="{target_id}" checked' in local_page.text or f'checked value="{target_id}"' in local_page.text
        return local_page, local_page.cookies.get(PAIRING_ATTEMPT_COOKIE_NAME)

    page_a, attempt_a = open_target(ledger_a)
    page_b, attempt_b = open_target(ledger_b)
    assert attempt_a and attempt_b

    # Tab A submits even after Tab B overwrote the shared pairing-attempt cookie with attempt_b:
    confirm_a = installed_web.browser.post(
        "/web/auth/local",
        data={**hidden(page_a), "ledger_id": ledger_a},
        headers={"Cookie": f"{CSRF_COOKIE_NAME}={csrf_cookie}; {PAIRING_ATTEMPT_COOKIE_NAME}={attempt_b}", "Origin": ORIGIN},
        follow_redirects=False,
    )
    assert confirm_a.status_code == 303
    tok_a = confirm_a.cookies.get(SESSION_COOKIE_NAME)
    landed = installed_web.browser.get(confirm_a.headers["location"], headers={"Cookie": f"{SESSION_COOKIE_NAME}={tok_a}"}, follow_redirects=True)
    assert landed.status_code == 200 and "旅行账本" in landed.text


def test_j2_batch_queue_scope_stays_bounded_when_newer_pending_arrives(journey: Journey) -> None:
    with SessionLocal() as db:
        first = seed_pending(db, journey.ledger, "批次一", amount=1100)
        second = seed_pending(db, journey.ledger, "批次二", amount=2200)
        db.commit()
        batch_ids = f"{first.id},{second.id}"
        first_id, second_id = first.id, second.id

    with SessionLocal() as db:
        outsider = seed_pending(db, journey.ledger, "批次外新单", amount=3300)
        db.commit()
        outsider_id = outsider.id

    edit_1 = journey.get(f"/web/expenses/{first_id}/edit", ledger_id=journey.ledger, return_to="pending", return_batch_ids=batch_ids)
    resp_1 = journey.post(
        f"/web/expenses/{first_id}/confirm",
        {**hidden(edit_1), "expected_row_version": "1", "save_before_confirm": "0", "idempotency_key": str(uuid4()), "return_to": "pending", "return_batch_ids": batch_ids},
    )
    assert resp_1.status_code == 303
    done_1 = journey.get(resp_1.headers["location"])
    assert f"/web/expenses/{second_id}/edit" in done_1.text and f"/web/expenses/{outsider_id}/edit" not in done_1.text


def test_j3_continue_carries_single_account_and_refuses_cleared_funding_amount(journey: Journey, browser_page: BrowserPage) -> None:
    acct_pub = _funding_account(journey, name="招行卡")

    # 1. Inline continue carries merchant + refreshed single account row_version, while one_off category resets to 其他:
    form = journey.new_form()
    funding_1 = json.dumps([{
        "component_id": str(uuid4()), "account_public_id": acct_pub, "account_row_version": 1,
        "account_currency": "CNY", "account_name": "招行卡", "expense_currency": "CNY",
        "expense_amount": "18.50", "account_amount": "18.50", "tracks_total": True,
    }])
    r_inline = journey.post(NEW, {**form, "merchant": "瑞幸", "category": "商务招待", "category_choice": "one_off", "funding_json": funding_1, "after_save": "continue"}, inline=True)
    assert r_inline.status_code == 200
    body = r_inline.json()
    assert body["merchant"] == "瑞幸" and body["category"] == "其他"
    carried_rows = json.loads(body["carried_funding_json"])
    assert len(carried_rows) == 1 and carried_rows[0]["account_row_version"] == 2 and carried_rows[0]["tracks_total"] is True

    # 2. Real Edge: explicitly clearing the funding part amount returns 422 without debiting the account:
    browser_page.open_form(ledger_id=journey.ledger)
    browser_page.fill("amount_major", "30.00")
    browser_page.js('document.querySelector("[data-funding-add]").click()')
    browser_page.script(
        'const sel = f.querySelector("[data-funding-rows] select"); sel.value = args[0]; sel.dispatchEvent(new Event("change", {bubbles:true}));',
        acct_pub,
    )
    browser_page.script(
        'const inp = f.querySelector(\'[data-funding-amount-key="expense_amount"]\'); inp.value = ""; inp.dispatchEvent(new Event("input", {bubbles:true}));'
    )
    browser_page.js('document.querySelector("button[data-manual-next-entry]").click()')
    browser_page.wait('!document.querySelector("[data-manual-error]").hidden')
    err_text = browser_page.js('document.querySelector("[data-manual-error]").textContent')
    assert "补填" in err_text or "核对" in err_text
    with SessionLocal() as db:
        live_acct = db.scalar(select(FinancialAccount).where(FinancialAccount.public_id == acct_pub))
        assert account_balance(db, live_acct) == 50_000 - 1850


def test_j3_lost_continue_response_keeps_reusable_defaults_and_result_offers_explicit_next_entry(
    journey: Journey, browser_page: BrowserPage
) -> None:
    page = browser_page
    acct_pub = _funding_account(journey, name="境外卡", currency="USD")
    page.open_form(
        ledger_id=journey.ledger,
        return_to="confirmed",
        return_month="2026-11",
        return_page="2",
        return_query="咖啡",
    )
    ref = page.js('document.querySelector("[name=client_ref]").value')
    page.fill("currency_code", "USD", "change")
    page.fill("merchant", "境外咖啡")
    page.fill("category", "餐饮")
    page.fill("amount_major", "12.30")
    _select_usd_funding(page, journey, acct_pub)
    accepted = _lose_continue_response(page)
    assert accepted["ack"]["clientRef"] == ref
    assert (accepted["currency_code"], accepted["merchant"], accepted["category"]) == ("USD", "境外咖啡", "餐饮")
    accepted_funding = json.loads(accepted["carried_funding_json"])
    assert len(accepted_funding) == 1 and accepted_funding[0]["account_row_version"] == 2
    assert page.js(
        f'(() => {{ const r = window.TicketboxManualDrafts.read({json.dumps(ref)}); '
        'return [r.phase, r.afterSave ?? "ordinary"]; })()'
    ) == ["submitted", "continue"]

    page.goto(f"/web/confirmed?ledger_id={journey.ledger}")
    page.goto(f"{NEW}?ledger_id={journey.ledger}#manual-{ref}")
    page.wait(
        f'!window.TicketboxManualDrafts.read({json.dumps(ref)}) '
        '&& document.querySelector("[data-manual-draft-scope]")?.dataset.manualDraftState === "editing"'
    )
    next_values = page.js(
        '[document.querySelector("[name=currency_code]").value, '
        'document.querySelector("[name=merchant]").value, '
        'document.querySelector("[name=category]").value, '
        'document.querySelector("[name=amount_major]").value, '
        'document.querySelector("[name=funding_json]").value]'
    )
    with SessionLocal() as db:
        rows = db.scalars(
            select(Expense).where(
                Expense.tenant_id == journey.ledger,
                Expense.source == "手动记账",
                Expense.draft_idempotency_key.endswith(f":{ref}"),
            )
        ).all()
        assert [(row.original_currency_code, row.merchant) for row in rows] == [("USD", "境外咖啡")]
    reopened_funding = json.loads(next_values[4])
    assert next_values[:4] == ["USD", "境外咖啡", "餐饮", ""]
    assert len(reopened_funding) == 1
    assert reopened_funding[0]["account_public_id"] == acct_pub
    assert reopened_funding[0]["account_row_version"] == 2
    assert reopened_funding[0]["expense_amount"] == reopened_funding[0]["account_amount"] == ""

    # A second lost acknowledgement takes the existing “view save result” path.
    # Verification must not navigate away; the user explicitly chooses the trusted next form.
    next_ref = page.js('document.querySelector("[name=client_ref]").value')
    page.fill("amount_major", "4.20")
    page.fill("merchant", "机场咖啡")
    page.fill("category", "差旅")
    page.script(
        'const oneOff = document.querySelector("[data-category-one-off]"); '
        'oneOff.checked = true; const event = new Event("input", {bubbles:true}); '
        'event.ticketboxUserPick = true; oneOff.dispatchEvent(event);'
    )
    assert _lose_continue_response(page)["ack"]["clientRef"] == next_ref
    page.wait('!document.querySelector("[data-manual-result]").hidden')
    result_href = page.js('document.querySelector("[data-manual-result]").getAttribute("href")')
    page.goto(result_href)
    page.wait(
        'document.querySelector("[data-manual-result-heading]")?.textContent === "这笔记录，已保存" '
        '&& document.querySelector("[data-manual-result-continue]") '
        '&& !document.querySelector("[data-manual-result-continue]").hidden'
    )
    result_state = page.js("""(() => {
        const next = document.querySelector("[data-manual-result-continue]");
        const primary = document.querySelector("[data-manual-result-primary-action]");
        const detail = document.querySelector(".product-entry");
        return {
          path: location.pathname,
          nextText: next.textContent.trim(), nextHref: next.href,
          primaryText: primary.textContent.trim(), primaryHref: primary.href,
          detailHref: detail?.href || "",
        };
    })()""")
    assert result_state["path"] == "/web/expenses/new/result"
    assert result_state["nextText"] == "继续记下一笔"
    assert result_state["primaryText"] == "完成并返回"
    assert "/web/confirmed?" in result_state["primaryHref"]
    assert "/web/expenses/" in result_state["detailHref"] and "/edit?" in result_state["detailHref"]
    next_query = page.js(
        '(() => Object.fromEntries(new URL(document.querySelector("[data-manual-result-continue]").href).searchParams))()'
    )
    assert next_query == {
        "ledger_id": journey.ledger,
        "return_to": "confirmed",
        "return_month": "2026-11",
        "return_page": "2",
        "return_query": "咖啡",
        "carried_currency": "USD",
        "carried_merchant": "机场咖啡",
        "carried_category": "其他",
        "carried_account": acct_pub,
    }
    page.js('document.querySelector("[data-manual-result-continue]").click(); true')
    page.wait(
        'location.pathname === "/web/expenses/new" '
        '&& document.querySelector("[data-manual-draft-scope]")?.dataset.manualDraftState === "editing"'
    )
    clicked_values = page.js(
        '[document.querySelector("[name=currency_code]").value, '
        'document.querySelector("[name=merchant]").value, '
        'document.querySelector("[name=category]").value, '
        'document.querySelector("[name=amount_major]").value, '
        'document.querySelector("[name=funding_json]").value]'
    )
    clicked_funding = json.loads(clicked_values[4])
    assert clicked_values[:4] == ["USD", "机场咖啡", "其他", ""]
    assert len(clicked_funding) == 1 and clicked_funding[0]["account_row_version"] == 3
    assert clicked_funding[0]["expense_amount"] == clicked_funding[0]["account_amount"] == ""
    assert page.js(f'window.TicketboxManualDrafts.read({json.dumps(next_ref)})') is None


def test_j3_lost_native_primary_response_reopens_fresh_defaults(
    journey: Journey, browser_page: BrowserPage, monkeypatch
) -> None:
    page = browser_page
    acct_pub = _funding_account(journey, name="普通保存卡", currency="USD")
    page.open_form(ledger_id=journey.ledger)
    ref = page.js('document.querySelector("[name=client_ref]").value')
    result_href = page.js("""(() => {
        const url = new URL("/web/expenses/new/result", location.origin);
        url.searchParams.set("ledger_id", document.querySelector("[name=ledger_id]").value);
        url.searchParams.set("client_ref", document.querySelector("[name=client_ref]").value);
        url.searchParams.set("draft_scope", document.querySelector("[data-manual-draft-scope]").dataset.manualDraftScope);
        url.searchParams.set("verify", "1");
        return url.pathname + url.search;
    })()""")
    observed_fields = (
        '["currency_code", "merchant", "category", "amount_major", "funding_json"].map('
        'name => document.querySelector("[name=" + name + "]").value)'
    )
    fresh = page.js(observed_fields)
    page.fill("currency_code", "USD", "change")
    page.fill("merchant", "普通保存对照")
    page.fill("category", "普通分类")
    page.fill("amount_major", "12.30")
    _select_usd_funding(page, journey, acct_pub)

    dispatch = app.middleware_stack

    async def lose_detail_response(scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "GET" and scope["path"].endswith("/edit"):
            await PlainTextResponse("test lost detail response", status_code=503)(scope, receive, send)
            return
        await dispatch(scope, receive, send)

    with monkeypatch.context() as patch:
        patch.setattr(app, "middleware_stack", lose_detail_response)
        page.js("setTimeout(() => document.querySelector('[data-manual-submit]').click(), 0); true")
        page.wait('document.body?.textContent.includes("test lost detail response")')

    stored = page.js(
        f'(() => {{ const r = JSON.parse(localStorage.getItem('
        f'{json.dumps("ticketbox:manual-draft:v1:" + ref)})); '
        'return [r.phase, r.afterSave ?? "ordinary"]; })()'
    )
    assert stored == ["submitted", "ordinary"]
    with SessionLocal() as db:
        rows = db.scalars(
            select(Expense).where(
                Expense.tenant_id == journey.ledger,
                Expense.draft_idempotency_key.endswith(f":{ref}"),
            )
        ).all()
        assert [(row.original_currency_code, row.original_amount_minor, row.merchant, row.category) for row in rows] == [
            ("USD", 1230, "普通保存对照", "普通分类")
        ]

    page.goto(result_href)
    page.wait(
        f'!window.TicketboxManualDrafts.read({json.dumps(ref)}) '
        '&& document.querySelector("[data-manual-result-heading]")?.textContent === "这笔记录，已保存"'
    )
    assert page.js('document.querySelector("[data-manual-result-continue]")') is None
    assert page.js('document.querySelector("[data-manual-result-primary-action]").textContent.trim()') == "完成并返回"
    assert page.js('Boolean(document.querySelector(".product-entry"))') is True
    matched_detail_href = page.js('document.querySelector("[data-manual-result-surface] a.product-entry").href')
    page.goto(matched_detail_href)
    page.wait('!!document.querySelector("[data-manual-draft-ack]")')
    assert page.js(f'window.TicketboxManualDrafts.read({json.dumps(ref)})') is None
    assert page.js('document.querySelector("[data-manual-draft-ack-status]").hidden') is True
    assert page.js('document.body.innerText.includes("12.30")')
    page.goto(f"{NEW}?ledger_id={journey.ledger}")
    page.wait('document.querySelector("[data-manual-draft-scope]")?.dataset.manualDraftState === "editing"')
    assert page.js(observed_fields) == fresh

    missing_ref = uuid4().hex
    missing_href = page.js(f"""(() => {{
        const url = new URL("/web/expenses/new/result", location.origin);
        url.searchParams.set("ledger_id", document.querySelector("[name=ledger_id]").value);
        url.searchParams.set("client_ref", {json.dumps(missing_ref)});
        url.searchParams.set("draft_scope", document.querySelector("[data-manual-draft-scope]").dataset.manualDraftScope);
        url.searchParams.set("verify", "1");
        return url.pathname + url.search;
    }})()""")
    page.goto(missing_href)
    assert page.js('document.querySelector("[data-manual-result-heading]").textContent') == "还未核实保存结果"
    assert page.js('document.querySelector("[data-manual-result-continue]")') is None


def test_j5_ocr_item_diff_keeps_occ_and_edge_lost_ack_reconciles_or_blocks_conflict(journey: Journey, browser_page: BrowserPage) -> None:
    now = now_utc().replace(microsecond=0)
    same_text = "便利蜂\n合计 ¥12.80"
    changed_items_text = "便利蜂\n可颂 10.00\n生椰 8.50\n合计 18.50"
    actor_id = journey.installed.installation_account_id
    with SessionLocal() as db:
        resolve_write_capability(db)
        ensure_category_preference_for_name(db, tenant_id=journey.ledger, name="购物")
        exp_same = Expense(
            tenant_id=journey.ledger, merchant="便利蜂", category="购物", amount_cents=1280,
            original_amount_minor=1280, original_currency_code="CNY", home_currency_code="CNY",
            fx_status="ready", source="拍照上传", raw_text=same_text, confidence=0.95,
            ocr_draft_fields="[]", status="pending", row_version=1, created_at=now, expense_time=now,
        )
        exp_item_diff = Expense(
            tenant_id=journey.ledger, merchant="便利蜂", category="购物", amount_cents=1850,
            original_amount_minor=1850, original_currency_code="CNY", home_currency_code="CNY",
            fx_status="ready", source="拍照上传", raw_text=changed_items_text, confidence=0.95,
            ocr_draft_fields="[]", status="pending", row_version=1, created_at=now - timedelta(minutes=1), expense_time=now,
        )
        for row in (exp_same, exp_item_diff):
            refresh_legacy_expense_time(db, row)
            _apply_ocr_home_snapshot(row, _expense_ocr_materialization_money_context(row))
        db.add_all([exp_same, exp_item_diff])
        db.flush()
        replace_ocr_draft_items(db, exp_item_diff, (ParsedReceiptItem(kind="product", name="旧商品", amount_cents=1850),))
        mark_duplicate_status(db, exp_same)
        mark_duplicate_status(db, exp_item_diff)
        db.flush()
        before_header, before_items = _enrichment_occ_snapshot(exp_item_diff, db)
        t_same = BackgroundTask(
            public_id=uuid4().hex, tenant_id=journey.ledger, task_type="expense_enrichment",
            status="running", source_expense_id=exp_same.id, initiated_by_account_id=actor_id,
            input_payload_json=json.dumps({"expense_id": exp_same.id, "tenant_id": journey.ledger, "expected_row_version": 1}),
        )
        t_diff = BackgroundTask(
            public_id=uuid4().hex, tenant_id=journey.ledger, task_type="expense_enrichment",
            status="running", source_expense_id=exp_item_diff.id, initiated_by_account_id=actor_id,
            input_payload_json=json.dumps({"expense_id": exp_item_diff.id, "tenant_id": journey.ledger, "expected_row_version": 1}),
        )
        db.add_all([t_same, t_diff])
        db.commit()
        same_id, same_tid, diff_id, diff_tid = exp_same.id, t_same.id, exp_item_diff.id, t_diff.id

    edit_same = journey.get(f"/web/expenses/{same_id}/edit", ledger_id=journey.ledger, return_to="pending")
    edit_diff = journey.get(f"/web/expenses/{diff_id}/edit", ledger_id=journey.ledger, return_to="pending")

    run_same = OcrRun(extractions=(OcrExtraction("rapidocr", "v1", OcrResult(raw_text=same_text, amount_cents=1280, merchant="便利蜂", category="购物", confidence=0.95)),), notice=None)
    run_diff = OcrRun(extractions=(OcrExtraction("rapidocr", "v1", OcrResult(raw_text=changed_items_text, amount_cents=1850, merchant="便利蜂", category="购物", confidence=0.95)),), notice=None)
    assert _apply_enrichment(same_id, journey.ledger, "Asia/Shanghai", _PreparedEnrichment(1, None, None, False, run_same), None, None, same_tid).outcome == "no_result"
    res_diff = _apply_enrichment(diff_id, journey.ledger, "Asia/Shanghai", _PreparedEnrichment(1, None, None, False, run_diff), None, None, diff_tid)
    assert res_diff.outcome == "updated" and res_diff.row_version == 2
    with SessionLocal() as db:
        after_header, after_items = _enrichment_occ_snapshot(db.get(Expense, diff_id), db)
        assert after_header == before_header
        assert [r[2] for r in before_items] == ["旧商品"] and [r[2] for r in after_items] == ["可颂", "生椰"]
        db.get(BackgroundTask, same_tid).status = "completed"
        db.get(BackgroundTask, diff_tid).status = "completed"
        db.commit()

    # Zero-diff OCR confirms cleanly (303), while item-only OCR diff enforces 409 OCC and stays pending:
    ok_resp = journey.post(f"/web/expenses/{same_id}/confirm", {**hidden(edit_same), "expected_row_version": "1", "save_before_confirm": "0", "idempotency_key": str(uuid4()), "return_to": "pending"})
    assert ok_resp.status_code == 303
    occ_resp = journey.post(f"/web/expenses/{diff_id}/confirm", {**hidden(edit_diff), "expected_row_version": "1", "save_before_confirm": "0", "idempotency_key": str(uuid4()), "return_to": "pending"})
    assert occ_resp.status_code == 409
    with SessionLocal() as db:
        assert db.get(Expense, diff_id).status == "pending"

    # J5b in real Edge: lost-ACK submitted draft auto-reconciles on reopen, while a conflicting reuse stays blocked:
    browser_page.open_form(ledger_id=journey.ledger)
    ref = browser_page.js('document.querySelector("[name=client_ref]").value')
    browser_page.fill("amount_major", "15.50")
    browser_page.fill("merchant", "全家")
    browser_page.script(
        'f.addEventListener("submit", async ev => { ev.preventDefault(); await fetch(f.action, {method:"POST", body:new FormData(f), redirect:"manual"}); window.__dropped = true; }, {once:true}); f.requestSubmit();'
    )
    browser_page.wait("window.__dropped === true")
    browser_page.goto(f"/web/confirmed?ledger_id={journey.ledger}")
    browser_page.goto(f"{NEW}?ledger_id={journey.ledger}#manual-{ref}")
    browser_page.wait(f'!window.TicketboxManualDrafts.read({json.dumps(ref)}) && document.querySelector("[data-manual-draft-scope]")?.dataset.manualDraftState === "editing"')
    assert browser_page.js('!document.querySelector("[data-manual-saved-banner]").hidden') is True

    # Submit a conflicting 22.00 draft under the accepted ref and drop its real
    # 422 reply. Its optional original must remain local until the stored
    # request fingerprint, not merely the ref/scope, is proven to match.
    conflict = browser_page.script(
        """
        const [ref] = args;
        const scope = JSON.parse(f.dataset.manualDraftScope);
        const base = Object.fromEntries(
          d.fields.filter(name => f.elements.namedItem(name))
            .map(name => [name, f.elements.namedItem(name).value || ""])
        );
        const file = new File([new Uint8Array([21, 34, 55, 89])], "conflicting-original.jpg", {type: "image/jpeg"});
        const originalFile = await window.TicketboxManualOriginal.retain(scope, ref, file);
        const values = {...base, amount_major: "22.00", currency_code: "CNY", merchant: "全家",
          category: "餐饮", original_file: originalFile};
        d.save(scope, ref, "submitted", values, "", "continue");
        const body = new FormData(f);
        d.fields.forEach(name => {
          if (values[name] !== undefined) body.set(name, values[name]);
        });
        body.set("client_ref", ref);
        body.set("after_save", "continue");
        let observed = null;
        try {
          const response = await fetch(f.action, {method: "POST", body,
            headers: {"X-Ticketbox-Manual-Continue": "1", Accept: "application/json"}});
          const reply = await response.clone().json();
          observed = [response.status, reply.error_code];
          throw new TypeError("simulated dropped conflict reply");
        } catch (error) {
          if (!observed) throw error;
        }
        return [...observed, originalFile];
        """,
        ref,
    )
    assert conflict[:2] == [422, "idempotency_key_reused"]
    original_file = conflict[2]
    hook = browser_page.page.request(
        "Page.addScriptToEvaluateOnNewDocument",
        {"source": (
            "const _origFetch = window.fetch.bind(window);"
            "window.__reconcileGate = new Promise((resolve, reject) => {"
            "  window.__releaseReconcile = resolve;"
            "  window.__failReconcile = () => reject(new TypeError('simulated unknown verification result'));"
            "});"
            "window.fetch = async (u, init) => {"
            "  const target = new URL(String(u), location.href);"
            "  if (target.pathname === '/web/expenses/new/result' && init?.method === 'POST') {"
            "    const body = init.body;"
            "    const values = JSON.parse(body.get('draft_values'));"
            "    const scope = JSON.parse(body.get('draft_scope'));"
            "    window.__reconcileRequest = [target.pathname, target.searchParams.get('ledger_id'),"
            "      body.get('ledger_id'), body.get('client_ref'), scope.ledgerId, values.amount_major];"
            "    window.__reconcileRequested = true; await window.__reconcileGate;"
            "  }"
            "  return _origFetch(u, init);"
            "};"
        )},
    )["identifier"]
    try:
        browser_page.goto(f"/web/confirmed?ledger_id={journey.ledger}")
        browser_page.goto(f"{NEW}?ledger_id={journey.ledger}#manual-{ref}")
        browser_page.wait('document.querySelector("[data-manual-draft-scope]")?.dataset.manualDraftState === "submitted" '
            '&& !document.querySelector("[data-manual-result]").hidden')
        result_href = browser_page.js('document.querySelector("[data-manual-result]").getAttribute("href")')
        browser_page.goto(result_href)
        browser_page.wait("window.__reconcileRequested === true")
        assert browser_page.js("window.__reconcileRequest") == [
            "/web/expenses/new/result", journey.ledger, journey.ledger, ref, journey.ledger, "22.00"
        ]
        assert browser_page.js('document.querySelector("[data-manual-draft-ack]")') is None
        assert browser_page.js('document.querySelector("[data-manual-result-heading]").textContent') != "这笔记录，已保存"
        detail_href = browser_page.js('document.querySelector("[data-manual-result-surface] a.product-entry").href')
        browser_page.goto(detail_href)
        browser_page.wait("window.__reconcileRequested === true")
        assert browser_page.js("window.__reconcileRequest") == [
            "/web/expenses/new/result", journey.ledger, journey.ledger, ref, journey.ledger, "22.00"
        ]
        assert browser_page.js(f'window.TicketboxManualDrafts.read({json.dumps(ref)})?.values.amount_major') == "22.00"
        assert browser_page.js('document.querySelector("[data-manual-draft-ack-status]").textContent').startswith("正在核对本地原稿")
        assert browser_page.js(
            f'(async () => {{ const record = window.TicketboxManualDrafts.read({json.dumps(ref)}); '
            'const file = await window.TicketboxDraftFiles.get(window.TicketboxManualDrafts.key(record.clientRef), '
            'record.scope, JSON.parse(record.values.original_file), window.TicketboxManualDrafts.matches); '
            'return [file.name, file.size, window.TicketboxAttachmentDrafts.store.read(record.clientRef)]; })()'
        ) == ["conflicting-original.jpg", 4, None]

        # An unknown verification result retains everything and offers a real retry.
        browser_page.js("window.__failReconcile(); true")
        browser_page.wait('document.querySelector("[data-manual-original-continue]").textContent === "重试核对保存结果"')
        assert browser_page.js(f'window.TicketboxManualDrafts.read({json.dumps(ref)})?.values.original_file') == original_file
        retry_href = browser_page.js('document.querySelector("[data-manual-original-continue]").href')
        browser_page.goto(retry_href)
        browser_page.wait("window.__reconcileRequested === true")
        browser_page.js("window.__releaseReconcile(); true")
        browser_page.wait(f'window.TicketboxManualDrafts.read({json.dumps(ref)})?.serverResult === "conflict"')
        assert browser_page.js('document.querySelector("[data-manual-draft-ack-status]").textContent').startswith("当前账单已保存，但同编号")
        conflict_return = browser_page.js(
            '(() => { const u = new URL(document.querySelector("[data-manual-original-continue]").href); '
            'return [u.pathname, u.searchParams.get("ledger_id"), u.hash, '
            'document.querySelector("[data-manual-original-continue]").textContent]; })()'
        )
        assert conflict_return == ["/web/expenses/new", journey.ledger, f"#manual-{ref}", "返回未保存原稿"]
        assert browser_page.js(
            f'(async () => {{ const record = window.TicketboxManualDrafts.read({json.dumps(ref)}); '
            'const file = await window.TicketboxDraftFiles.get(window.TicketboxManualDrafts.key(record.clientRef), '
            'record.scope, JSON.parse(record.values.original_file), window.TicketboxManualDrafts.matches); '
            'return [file.name, window.TicketboxAttachmentDrafts.store.read(record.clientRef)]; })()'
        ) == ["conflicting-original.jpg", None]
    finally:
        browser_page.page.request("Page.removeScriptToEvaluateOnNewDocument", {"identifier": hook})

    browser_page.goto(f"{NEW}?ledger_id={journey.ledger}#manual-{ref}")
    browser_page.wait('document.querySelector("[data-manual-draft-scope]")?.dataset.manualDraftState === "blocked"')
    assert browser_page.js(f'window.TicketboxManualDrafts.read({json.dumps(ref)})?.values.amount_major') == "22.00"
    assert browser_page.js(f'window.TicketboxManualDrafts.read({json.dumps(ref)})?.values.original_file') == original_file
    assert browser_page.js('document.querySelector("[data-manual-saved-banner]").hidden') is True
    with SessionLocal() as db:
        rows = db.scalars(select(Expense).where(
            Expense.tenant_id == journey.ledger, Expense.source == "手动记账"
        )).all()
        assert [(row.amount_cents, row.merchant) for row in rows] == [(1550, "全家")]
