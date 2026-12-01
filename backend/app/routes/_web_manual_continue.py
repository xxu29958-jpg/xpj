"""Next-entry continuation and lost-ACK receipt reconciliation for Web manual entry."""

from __future__ import annotations

import contextlib
import json
from dataclasses import replace
from decimal import InvalidOperation
from types import SimpleNamespace
from uuid import uuid4

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.orm import Session
from starlette.responses import Response

from app.errors import AppError
from app.routes._web_accounting_time import time_form_projection, time_form_values
from app.routes._web_expense_return_context import ExpenseReturnContext, edit_context_params, flow_href
from app.routes._web_funding import funding_options, parse_retained_funding
from app.routes.web_common import _web_redirect, _with_ledger
from app.services.currency_common import minor_amount_label, minor_amount_value, normalize_currency_code
from app.services.expense_service import list_recent_merchants, read_manual_creation_receipt, resolve_expense
from app.services.ledger_calendar_service import current_calendar
from app.services.manual_expense_draft_presenter import manual_creation_ack, manual_draft_scope
from app.services.manual_expense_receipt import (
    matches_manual_request_fingerprint,
    read_manual_creation_receipt_and_fingerprint,
)
from app.services.recurring_service import get_recurring_item
from app.services.time_service import now_utc
from app.tenants import AuthContext


def recurring_commitment_values(
    db: Session, selected_id: str, return_context: ExpenseReturnContext
) -> dict[str, str]:
    series_id = (return_context.return_recurring_public_id or "").strip()
    if not series_id:
        return {}
    try:
        item = get_recurring_item(db, tenant_id=selected_id, public_id=series_id)
    except AppError:
        return {}
    values: dict[str, str] = {"merchant": item.merchant_name} if item.merchant_name else {}
    raw_currency = (item.home_currency_code or "").strip()
    if not raw_currency:
        return {**values, "currency_unspecified": "1"}
    try:
        currency = normalize_currency_code(raw_currency)
    except AppError:
        return {**values, "currency_unspecified": "1"}
    values["currency_code"] = currency
    if item.baseline_amount_cents is not None:
        values["amount_major"] = minor_amount_value(item.baseline_amount_cents, currency)
    return values


def _carried_account(public_id: str, accounts: list[dict]) -> dict | None:
    return next(
        (
            row for row in accounts
            if row["public_id"] == public_id and not row.get("archived") and row.get("credit_kind") != "one_off"
        ),
        None,
    )


def _single_saved_account(raw_funding: str, accounts: list[dict]) -> dict | None:
    try:
        rows = json.loads(raw_funding or "[]")
    except ValueError:
        return None
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return None
    return _carried_account(str(rows[0].get("account_public_id") or ""), accounts)


def carried_account_summary(values: dict[str, str], accounts: list[dict]) -> str:
    account = _single_saved_account(values.get("funding_json", "[]"), accounts)
    return f"{account['name']} · {account['currency_code']}" if account else ""


def carried_funding_json(account: dict | None, currency: str) -> str:
    if account is None:
        return "[]"
    row = {
        "component_id": str(uuid4()),
        "account_public_id": account["public_id"],
        "account_row_version": account["row_version"],
        "account_currency": account["currency_code"],
        "account_name": account["name"],
        "expense_currency": currency,
        "expense_amount": "",
        "account_amount": "",
    }
    if account["currency_code"] == currency:
        row["tracks_total"] = True
    return json.dumps([row], ensure_ascii=False, separators=(",", ":"))


def _manual_continue_projection(
    db: Session,
    auth: AuthContext,
    values: dict,
) -> tuple[dict[str, str], list[dict], dict | None]:
    accounts = funding_options(db, auth)
    currency = normalize_currency_code(str(values.get("currency_code") or ""))
    merchant = str(values.get("merchant") or "").strip()
    category = (
        "其他"
        if values.get("category_choice") == "one_off"
        else (str(values.get("category") or "").strip() or "其他")
    )
    account = _single_saved_account(str(values.get("funding_json") or "[]"), accounts)
    return (
        {
            "currency_code": currency,
            "merchant": merchant,
            "category": category,
            "carried_funding_json": carried_funding_json(account, currency),
        },
        accounts,
        account,
    )


def _manual_continue_query(
    *,
    return_fields: dict[str, str],
    projection: dict[str, str],
    account: dict | None,
) -> dict[str, str]:
    query = {
        **return_fields,
        "carried_currency": projection["currency_code"],
        "carried_category": projection["category"],
    }
    if projection["merchant"]:
        query["carried_merchant"] = projection["merchant"][:255]
    if account is not None:
        query["carried_account"] = account["public_id"]
    return query


def initial_manual_form_values(
    request: Request,
    db: Session,
    *,
    selected_id: str,
    return_context: ExpenseReturnContext,
    accounts: list[dict],
    home_currency: str,
) -> dict[str, str]:
    params = request.query_params
    carried: dict[str, str] = {}
    if raw_cur := (params.get("carried_currency") or "").strip():
        with contextlib.suppress(AppError):
            carried["currency_code"] = normalize_currency_code(raw_cur)
    for key, limit in (("merchant", 255), ("category", 64)):
        if raw_val := (params.get("carried_" + key) or "").strip():
            carried[key] = raw_val[:limit]
    if raw_acct := (params.get("carried_account") or "").strip():
        account = _carried_account(raw_acct, accounts)
        if account is not None:
            carried["funding_json"] = carried_funding_json(account, carried.get("currency_code") or home_currency)
    return carried or recurring_commitment_values(db, selected_id, return_context)


def fresh_manual_time_form(db: Session, selected_id: str) -> dict | None:
    values = time_form_values(
        SimpleNamespace(expense_time=now_utc().replace(microsecond=0)),
        current_calendar(db, ledger_id=selected_id),
    )
    values["accounting_date"] = ""
    return time_form_projection(values)


def wants_inline_manual_continue(request: Request) -> bool:
    if request.headers.get("x-ticketbox-manual-continue") == "1":
        return True
    accept = request.headers.get("accept", "").casefold()
    return "application/json" in accept and "text/html" not in accept


def post_create_return_fields(return_context: ExpenseReturnContext, created) -> dict[str, str]:
    fields = edit_context_params(**return_context.as_kwargs())
    if fields.get("return_to") == "recurring_occurrence":
        return edit_context_params(**replace(return_context, return_payment_expense_id=str(created.id)).as_kwargs())
    return fields or {"return_to": "pending" if created.status == "pending" else "confirmed"}


def manual_continue_response(
    request: Request,
    db: Session,
    *,
    auth: AuthContext,
    selected_id: str,
    created,
    client_ref: str,
    values: dict[str, str],
    return_fields: dict[str, str],
) -> Response:
    projection, accounts, account = _manual_continue_projection(db, auth, values)
    if not wants_inline_manual_continue(request):
        return _web_redirect(
            "/web/expenses/new",
            selected_id,
            **_manual_continue_query(return_fields=return_fields, projection=projection, account=account),
        )
    ref = client_ref.strip()
    receipt = read_manual_creation_receipt(db, tenant_id=selected_id, device_id=auth.device_id, client_ref=ref)
    ack = manual_creation_ack(manual_draft_scope(db, auth), ref, receipt) if receipt else None
    tf = fresh_manual_time_form(db, selected_id)
    label = minor_amount_label(created.original_amount_minor, created.original_currency_code)
    detail_href = flow_href(f"/web/expenses/{created.id}/edit", ledger_id=selected_id, **return_fields)
    return JSONResponse(
        headers={"Cache-Control": "no-store"},
        content={
            "ack": ack,
            "next_client_ref": uuid4().hex,
            **projection,
            "spent_at": tf["wall_time"] if tf else "",
            "time_form": tf,
            "funding_accounts": accounts,
            "recent_merchants": list_recent_merchants(db, selected_id),
            "saved_summary": f"{label} · {(created.merchant or '').strip() or '未填写商家'}",
            "detail_href": detail_href,
        },
    )


def reconcile_manual_result(
    db: Session,
    *,
    auth: AuthContext,
    selected_id: str,
    client_ref: str,
    draft_scope_raw: str,
    raw_values: dict,
    payload_builder,
    origin: dict[str, str],
    continue_entry: bool,
) -> JSONResponse:
    receipt, stored_fp = read_manual_creation_receipt_and_fingerprint(
        db, tenant_id=selected_id, device_id=auth.device_id, client_ref=client_ref
    )
    if receipt is None:
        return JSONResponse({"status": "missing"}, headers={"Cache-Control": "no-store"})
    try:
        payload = payload_builder(client_ref, raw_values)
        payload.funding = parse_retained_funding(
            raw=str(raw_values.get("funding_json") or "[]"),
            currency_code=str(raw_values.get("currency_code") or ""),
            default_total_major=str(raw_values.get("amount_major") or ""),
        )
    except (AppError, ValidationError, InvalidOperation, ValueError, TypeError):
        return JSONResponse({"status": "conflict"}, headers={"Cache-Control": "no-store"})
    if not matches_manual_request_fingerprint(payload, stored_fp):
        return JSONResponse({"status": "conflict"}, headers={"Cache-Control": "no-store"})
    current = resolve_expense(db, selected_id, f"local:{client_ref}", device_id=auth.device_id)
    detail_href = flow_href(f"/web/expenses/{current.id}/edit", ledger_id=selected_id, **origin) if current else None
    continued_values = {}
    if continue_entry:
        continued_values, _, account = _manual_continue_projection(db, auth, raw_values)
        return_fields = post_create_return_fields(ExpenseReturnContext(**origin), receipt)
        continued_values["continue_href"] = _with_ledger(
            "/web/expenses/new", selected_id,
            **_manual_continue_query(return_fields=return_fields, projection=continued_values, account=account),
        )
    tf = fresh_manual_time_form(db, selected_id)
    label = minor_amount_label(receipt.original_amount_minor, receipt.original_currency_code)
    return JSONResponse(
        headers={"Cache-Control": "no-store"},
        content={
            "status": "matched",
            "ack": manual_creation_ack(json.loads(draft_scope_raw), client_ref, receipt),
            "next_client_ref": uuid4().hex,
            **continued_values,
            "spent_at": tf["wall_time"] if tf else "",
            "time_form": tf,
            "saved_summary": f"{label} · {(receipt.merchant or '').strip() or '未填写商家'}",
            "detail_href": detail_href,
        },
    )
