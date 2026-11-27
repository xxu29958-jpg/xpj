"""Continuous manual-expense entry helpers for /web/expenses/new."""

from __future__ import annotations

import contextlib
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from starlette.responses import Response

from app.errors import AppError
from app.routes._web_accounting_time import time_form_values
from app.routes._web_expense_return_context import (
    ExpenseReturnContext,
    edit_context_params,
    flow_href,
)
from app.routes._web_funding import funding_options
from app.routes.web_common import _web_redirect
from app.services.currency_common import (
    minor_amount_label,
    minor_amount_value,
    normalize_currency_code,
)
from app.services.expense_service import (
    list_recent_merchants,
    read_manual_creation_receipt,
)
from app.services.ledger_calendar_service import current_calendar
from app.services.manual_expense_draft_presenter import (
    manual_creation_ack,
    manual_draft_scope,
)
from app.services.recurring_service import get_recurring_item
from app.services.time_service import now_utc
from app.tenants import AuthContext


def recurring_commitment_values(
    db: Session,
    selected_id: str,
    return_context: ExpenseReturnContext,
) -> dict[str, str]:
    series_id = (return_context.return_recurring_public_id or "").strip()
    if not series_id:
        return {}
    try:
        item = get_recurring_item(db, tenant_id=selected_id, public_id=series_id)
    except AppError:
        return {}
    values: dict[str, str] = {}
    if item.merchant_name:
        values["merchant"] = item.merchant_name
    raw_currency = (item.home_currency_code or "").strip()
    if not raw_currency:
        values["currency_unspecified"] = "1"
        return values
    try:
        currency = normalize_currency_code(raw_currency)
    except AppError:
        values["currency_unspecified"] = "1"
        return values
    values["currency_code"] = currency
    if item.baseline_amount_cents is not None:
        values["amount_major"] = minor_amount_value(item.baseline_amount_cents, currency)
    return values


def wants_inline_manual_continue(request: Request, after_save: str) -> bool:
    return (
        after_save == "continue"
        and request.headers.get("x-ticketbox-manual-continue") == "1"
    )


def manual_continue_error_json(
    *,
    message: str,
    status_code: int,
    draft_result: str,
    review_href: str | None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": message,
            "draft_result": draft_result,
            "review_href": review_href,
        },
        headers={"Cache-Control": "no-store"},
    )


def manual_continue_success_response(
    request: Request,
    db: Session,
    *,
    auth: AuthContext,
    selected_id: str,
    created,
    client_ref: str,
    currency_code: str,
    merchant: str,
    category: str,
    category_choice: str | None,
    return_fields: dict[str, str],
) -> Response:
    clean_ref = client_ref.strip()
    receipt = read_manual_creation_receipt(
        db, tenant_id=selected_id, device_id=auth.device_id, client_ref=clean_ref
    )
    scope = manual_draft_scope(db, auth)
    ack = manual_creation_ack(scope, clean_ref, receipt) if receipt else None
    detail_href = flow_href(
        f"/web/expenses/{created.id}/edit", ledger_id=selected_id, **return_fields
    )
    summary_amount = minor_amount_label(
        created.original_amount_minor, created.original_currency_code
    )
    saved_summary = f"{summary_amount} · {(created.merchant or '').strip() or '未填写商家'}"
    if request.headers.get("x-ticketbox-manual-continue") == "1":
        fresh_time = time_form_values(
            SimpleNamespace(expense_time=now_utc().replace(microsecond=0)),
            current_calendar(db, ledger_id=selected_id),
        )
        return JSONResponse(
            content={
                "ack": ack,
                "next_client_ref": uuid4().hex,
                "spent_at": fresh_time["wall_time"],
                "user_local_date": fresh_time["user_local_date"],
                "funding_accounts": funding_options(db, auth),
                "recent_merchants": list_recent_merchants(db, selected_id),
                "saved_summary": saved_summary,
                "detail_href": detail_href,
            },
            headers={"Cache-Control": "no-store"},
        )
    carried = dict(return_fields)
    carried["carried_currency"] = normalize_currency_code(currency_code)
    if (merchant or "").strip():
        carried["carried_merchant"] = merchant.strip()
    if category_choice != "one_off" and (category or "").strip():
        carried["carried_category"] = category.strip()
    return _web_redirect("/web/expenses/new", selected_id, **carried)


def carried_manual_query_values(request: Request) -> dict[str, str]:
    params = request.query_params
    values: dict[str, str] = {}
    raw_currency = (params.get("carried_currency") or "").strip()
    if raw_currency:
        with contextlib.suppress(AppError):
            values["currency_code"] = normalize_currency_code(raw_currency)
    raw_merchant = (params.get("carried_merchant") or "").strip()
    if raw_merchant:
        values["merchant"] = raw_merchant[:255]
    raw_category = (params.get("carried_category") or "").strip()
    if raw_category:
        values["category"] = raw_category[:64]
    return values


def submitted_manual_values(
    *,
    amount_major: str,
    currency_code: str,
    home_currency_code: str,
    merchant: str,
    category: str,
    category_choice: str | None,
    spent_at: str,
    note: str,
    funding_json: str,
    time_fields: dict[str, str] | None,
) -> dict[str, str]:
    values = {
        "amount_major": amount_major,
        "currency_code": currency_code,
        "home_currency_code": home_currency_code,
        "merchant": merchant,
        "category": category,
        "spent_at": spent_at,
        "note": note,
        "funding_json": funding_json,
    }
    if time_fields is not None:
        values.update(time_fields)
    if category_choice:
        values["category_choice"] = category_choice
    if not currency_code.strip():
        values["currency_unspecified"] = "1"
    return values


def post_create_return_fields(return_context: ExpenseReturnContext, created) -> dict[str, str]:
    return_fields = edit_context_params(**return_context.as_kwargs())
    if return_fields.get("return_to") == "recurring_occurrence":
        return_fields = edit_context_params(
            **replace(return_context, return_payment_expense_id=str(created.id)).as_kwargs()
        )
    if not return_fields:
        return {"return_to": "pending" if created.status == "pending" else "confirmed"}
    return return_fields
