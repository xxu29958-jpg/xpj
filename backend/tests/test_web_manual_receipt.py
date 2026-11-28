"""Only an original creation receipt may acknowledge a browser's saved intent."""

import json
from datetime import timedelta
from html import unescape
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.errors import AppError, app_error_handler
from app.models import ApiIdempotencyKey, Expense
from app.routes import web_expense_create
from app.schemas import ExpenseResponse
from app.services import manual_expense_draft_presenter as presenter
from app.services.manual_expense_receipt import _manual_receipt_key
from tests.web_expense_fact_test_support import confirmation_actor
from tests.web_expense_fact_test_support import confirmation_store as confirmation_store
from tests.web_expense_fact_test_support import confirmation_web as confirmation_web


@pytest.mark.parametrize("receipt_id", [None, 99, 7])
def test_opening_current_fact_requires_matching_original_receipt_before_draft_ack(monkeypatch, receipt_id):
    auth = SimpleNamespace(device_id=41, ledger_id="ledger")
    ref = "a" * 32
    # This is the later current fact, not the first accepted response.
    expense = SimpleNamespace(id=7, tenant_id="ledger", source="手动记账",
        draft_idempotency_key=f"41:{ref}", amount_cents=9900, row_version=4)
    receipt = None if receipt_id is None else SimpleNamespace(id=receipt_id, amount_cents=1200, row_version=1)
    monkeypatch.setattr(presenter, "read_manual_creation_receipt", lambda *_a, **_k: receipt, raising=False)
    scope = {"datasetId": "dataset", "clientGeneration": "generation", "accountId": "account",
        "ledgerId": "ledger", "deviceId": "device"}
    monkeypatch.setattr(presenter, "manual_draft_scope", lambda *_a: scope)

    ack = presenter.manual_draft_ack(object(), auth, expense)

    assert ack == ({"scope": scope, "clientRef": ref,
        "originalTarget": {"expenseId": 7, "rowVersion": 1},
        "uploadMaxBytes": get_settings().max_upload_size_bytes} if receipt_id == expense.id else None)


@pytest.fixture
def manual_receipt_page(confirmation_web, confirmation_store, monkeypatch):
    client, options = confirmation_web
    scope = {"datasetId": "dataset", "clientGeneration": "generation", "accountId": "account",
        "ledgerId": "owner", "deviceId": "browser"}
    with confirmation_store() as db:
        auth = confirmation_actor(db)
    def local(request: web_expense_create.Request):
        request.state.web_session_auth = auth
    client.app.dependency_overrides[web_expense_create.LocalOnly.dependency] = local
    client.app.add_exception_handler(AppError, app_error_handler)
    client.app.include_router(web_expense_create.router)
    monkeypatch.setattr(web_expense_create, "_list_ledger_options", lambda db: options)
    monkeypatch.setattr(web_expense_create, "_resolve_selected_ledger_id", lambda *args, **kwargs: "owner")
    monkeypatch.setattr(presenter, "manual_draft_scope", lambda *args: scope)
    return client, scope, options


def _seed_original(confirmation_store, status):
    with confirmation_store() as db:
        auth = confirmation_actor(db)
        current = db.get(Expense, 42)
        current.source, current.status, current.draft_idempotency_key = "手动记账", status, f"{auth.device_id}:" + "a" * 32
        if status == "pending":
            current.amount_cents, current.fx_status = None, "pending"
        receipt = ExpenseResponse.model_validate(current).model_dump(mode="json")
        db.add(ApiIdempotencyKey(tenant_id="owner", idempotency_key=_manual_receipt_key(auth.device_id, "a" * 32),
            operation="create_manual_expense", request_fingerprint="b" * 64, status="succeeded",
            resource_type="expense", resource_id="42", response_body=receipt,
            expires_at=current.created_at + timedelta(days=30)))
        current.merchant, current.amount_cents, current.row_version, current.status = "后来人工修改", 9900, 9, "confirmed"
        db.commit()
        return receipt


def _result_query(scope):
    return {"ledger_id": "owner", "client_ref": "a" * 32, "draft_scope": json.dumps(scope), "return_to": "confirmed"}


@pytest.mark.parametrize("status", ["confirmed", "pending"])
def test_reading_manual_first_result_after_later_edits_is_read_only_even_for_viewer(
    manual_receipt_page, confirmation_store, status,
):
    client, scope, options = manual_receipt_page
    receipt = _seed_original(confirmation_store, status)
    options[0].role = "viewer"
    response = client.get("/web/expenses/new/result", params=_result_query(scope))
    assert response.status_code == 200, response.text
    body = unescape(response.text)
    assert "首次便利店" in body and "后来人工修改" not in body and "99.00" not in body
    assert "JPY" in body and "2,850" in body
    assert ("创建时已入账" if status == "confirmed" else "创建时待核对，尚未入账") in body
    assert ("128.60" in body) == (status == "confirmed")
    assert 'data-manual-draft-ack=' in body and '"clientRef": "' + "a" * 32 + '"' in body
    assert '"originalTarget": {"expenseId": 42, "rowVersion": 4}' in body
    assert "当前草稿尚未核实保存结果" in body and "这笔记录，已保存" not in body
    assert "/web/expenses/new?ledger_id=owner&return_to=confirmed#manual-" + "a" * 32 in body
    assert "/web/expenses/42/edit?ledger_id=owner&return_to=confirmed" in body
    assert response.headers["cache-control"] == "no-store"
    with confirmation_store() as db:
        current = db.get(Expense, 42)
        assert (current.merchant, current.amount_cents, current.row_version) == ("后来人工修改", 9900, 9)
        assert db.scalar(select(ApiIdempotencyKey)).response_body == receipt


def test_post_manual_result_verifies_long_note_without_exceeding_request_line(
    manual_receipt_page, confirmation_store
):
    client, scope, _ = manual_receipt_page
    long_note = "长备注核实" * 1600
    ref = "c" * 32
    payload = web_expense_create._manual_expense_payload(
        amount_major="36.80",
        currency_code="CNY",
        merchant="长备注茶社",
        category="餐饮",
        note=long_note,
        spent_at="2026-09-05T12:30",
        client_ref=ref,
        home_currency="CNY",
    )
    payload.funding = []
    fp = presenter.manual_request_fingerprint(payload)
    with confirmation_store() as db:
        auth = confirmation_actor(db)
        current = db.get(Expense, 42)
        current.source, current.status, current.draft_idempotency_key = "手动记账", "confirmed", f"{auth.device_id}:{ref}"
        current.note = long_note
        receipt = ExpenseResponse.model_validate(current).model_dump(mode="json")
        db.add(ApiIdempotencyKey(
            tenant_id="owner",
            idempotency_key=_manual_receipt_key(auth.device_id, ref),
            operation="create_manual_expense",
            request_fingerprint=fp,
            status="succeeded",
            resource_type="expense",
            resource_id="42",
            response_body=receipt,
            expires_at=current.created_at + timedelta(days=30),
        ))
        db.commit()
    draft_values = json.dumps({
        "amount_major": "36.80",
        "currency_code": "CNY",
        "home_currency_code": "CNY",
        "merchant": "长备注茶社",
        "category": "餐饮",
        "spent_at": "2026-09-05T12:30",
        "note": long_note,
    })
    response = client.post(
        "/web/expenses/new/result?ledger_id=owner&return_to=confirmed",
        data={"client_ref": ref, "draft_scope": json.dumps(scope), "draft_values": draft_values},
    )
    assert response.status_code == 200, response.text
    body = unescape(response.text)
    assert "这笔记录，已保存" in body and '"status": "matched"' in body
    retry_match = [part for part in body.splitlines() if "data-manual-result-retry" in part]
    assert retry_match and "draft_values=" not in retry_match[0]

    # R26-A1 + R26-B-EG1: Exact 4,096 vs 4,097 browser-resolved boundary when backend sees 4-digit Host
    # ("127.0.0.1:8000", 21-char origin) while Manager serves HTML on a 5-digit port ("http://127.0.0.1:54321", 22-char origin).
    import re

    manager_origin = "http://127.0.0.1:54321"
    backend_host = "127.0.0.1:8000"
    compact_scope = json.dumps(scope, ensure_ascii=False, separators=(",", ":"))
    base_rel = web_expense_create._build_result_retry_href(
        "/web/expenses/new/result?ledger_id=owner",
        origin_len=len(manager_origin),
        selected_id="owner",
        client_ref=ref,
        draft_scope=compact_scope,
        draft_values=None,
    )
    exact_4096_pad_len = 4096 - len(manager_origin) - len(base_rel) - len("&draft_values=")
    assert exact_4096_pad_len > 3000

    def _extract_retry_href(resp_html: str) -> str:
        match = re.search(r'data-manual-result-retry[^>]*href="([^"]*)"', resp_html)
        assert match is not None, resp_html
        return unescape(match.group(1))

    resp_4096 = client.get(
        "/web/expenses/new/result",
        params={"ledger_id": "owner", "client_ref": ref, "draft_scope": compact_scope, "draft_values": "x" * exact_4096_pad_len},
        headers={
            "Host": backend_host,
            "X-Ticketbox-Desktop-Bridge": "v1",
            "X-Ticketbox-Manager-Origin": manager_origin,
        },
    )
    assert resp_4096.status_code == 200
    retry_4096 = _extract_retry_href(resp_4096.text)
    assert f"draft_values={'x' * exact_4096_pad_len}" in retry_4096
    assert len(retry_4096) == 4096 - len(manager_origin)  # 4,074 relative chars
    assert len(manager_origin + retry_4096) == 4096

    # Adding 1 char makes relative candidate 4,075 chars (21 + 4,075 == 4,096 on backend :8000,
    # 4,075 <= 4,096 without origin, but 22 + 4,075 == 4,097 on Manager :54321!):
    for hdrs in (
        {"Host": backend_host, "X-Ticketbox-Desktop-Bridge": "v1", "X-Ticketbox-Manager-Origin": manager_origin},
        {"Host": backend_host},
    ):
        resp_4097 = client.get(
            "/web/expenses/new/result",
            params={"client_ref": ref, "draft_scope": compact_scope, "draft_values": "x" * (exact_4096_pad_len + 1)},
            headers=hdrs,
        )
        assert resp_4097.status_code == 200
        retry_4097 = _extract_retry_href(resp_4097.text)
        assert "draft_values=" not in retry_4097
        assert retry_4097 == base_rel
        assert len(manager_origin + retry_4097) < 400

    # Whitespace-bloated draft_scope JSON is canonicalized to compact JSON so min_url never exceeds 4,096:
    bloated_scope = "{\n" + (" " * 4500) + json.dumps(scope)[1:]
    resp_bloated = client.post(
        "/web/expenses/new/result?ledger_id=owner",
        data={"client_ref": ref, "draft_scope": bloated_scope},
        headers={"Host": backend_host},
    )
    assert resp_bloated.status_code == 200
    retry_bloated = _extract_retry_href(resp_bloated.text)
    assert retry_bloated == base_rel
    assert len(manager_origin + retry_bloated) < 400

    huge_origin_href = web_expense_create._build_result_retry_href(
        "/web/expenses/new/result?ledger_id=owner&return_to=confirmed&return_query=" + ("茶" * 512),
        origin_len=len(manager_origin),
        selected_id="owner",
        client_ref=ref,
        draft_scope=bloated_scope,
        draft_values=None,
    )
    assert "return_query=" not in huge_origin_href
    assert huge_origin_href == base_rel
    assert len(manager_origin) + len(huge_origin_href) < 400


@pytest.mark.parametrize("legacy", [False, True])
def test_missing_manual_receipt_keeps_unknown_result_and_original_return(manual_receipt_page, confirmation_store, legacy):
    client, scope, _ = manual_receipt_page
    if legacy:
        _seed_original(confirmation_store, "confirmed")
        with confirmation_store() as db:
            db.scalar(select(ApiIdempotencyKey)).response_body = None
            db.commit()
    response = client.get("/web/expenses/new/result", params=_result_query(scope))
    assert response.status_code == 200, response.text
    body = unescape(response.text)
    assert "不能据此判断没有保存" in body and "data-manual-draft-ack=" not in body
    assert "/web/expenses/new?ledger_id=owner&return_to=confirmed#manual-" + "a" * 32 in body
    assert ("/web/expenses/42/edit" in body) == legacy
    assert "后来人工修改" not in body


@pytest.mark.parametrize("axis", ["deviceId", "clientGeneration"])
def test_manual_result_refuses_changed_binding_before_exposing_first_result(manual_receipt_page, confirmation_store, axis):
    client, scope, _ = manual_receipt_page
    _seed_original(confirmation_store, "confirmed")
    response = client.get("/web/expenses/new/result", params=_result_query({**scope, axis: "changed"}))
    assert response.status_code == 409, response.text
    assert "首次便利店" not in response.text and "data-manual-draft-ack=" not in response.text
