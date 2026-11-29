"""Continuous manual-expense entry helpers for /web/expenses/new."""

from __future__ import annotations

import contextlib
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from starlette.responses import Response

from app.errors import AppError
from app.routes._web_accounting_time import time_form_projection, time_form_values
from app.routes._web_expense_return_context import (
    ExpenseReturnContext,
    edit_context_params,
    flow_href,
    return_href,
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


MAX_WEB_GET_URL_LEN = 4096
_DEFAULT_BROWSER_ORIGIN_LEN = 22  # scheme(7) + default-loopback-host(9) + max-port(6)
_MAX_LOOPBACK_ORIGIN_LEN = 28  # scheme(7) + max-ipv4-loopback-host(15) + max-port(6)
_MAX_ORIGIN_HEADER_LEN = 128


def _url_origin_length(request: Request) -> int:
    scheme = request.url.scheme
    netloc = request.url.netloc
    return len(f"{scheme}://{netloc}") if scheme and netloc else 0


def _bridge_origin_length(request: Request) -> int | None:
    from urllib.parse import urlsplit

    raw = (request.headers.get("x-ticketbox-manager-origin") or "").strip().rstrip("/")
    if not raw or len(raw) > _MAX_ORIGIN_HEADER_LEN:
        return None
    parsed = urlsplit(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.path or parsed.query or parsed.fragment:
        return None
    return len(f"{parsed.scheme}://{parsed.netloc}")


def request_origin_length(request: Request) -> int:
    if request.headers.get("x-ticketbox-desktop-bridge") == "v1":
        if (bridge_len := _bridge_origin_length(request)) is not None:
            return bridge_len
        return max(_url_origin_length(request), _MAX_LOOPBACK_ORIGIN_LEN)
    return max(_url_origin_length(request), _DEFAULT_BROWSER_ORIGIN_LEN)


def wire_url_length(href: str, *, origin_len: int) -> int:
    from urllib.parse import quote, urlsplit

    parts = urlsplit(href)
    eff_origin = 0 if parts.scheme else origin_len
    return eff_origin + len(quote(href, safe=":/?&=%+#-._~"))


def bounded_href(href: str, fallback: str, *, origin_len: int) -> str:
    return href if wire_url_length(href, origin_len=origin_len) <= MAX_WEB_GET_URL_LEN else fallback


def bounded_web_redirect(
    path: str,
    selected_id: str,
    *,
    origin_len: int,
    params_candidates: list[dict[str, str]],
) -> Response:
    for params in params_candidates:
        resp = _web_redirect(path, selected_id, **params)
        if wire_url_length(resp.headers["location"], origin_len=origin_len) <= MAX_WEB_GET_URL_LEN:
            return resp
    return _web_redirect(path, selected_id)


def _requests_inline_json(request: Request) -> bool:
    if request.headers.get("x-ticketbox-manual-continue") == "1":
        return True
    accept = (request.headers.get("accept") or "").lower()
    return "application/json" in accept and "text/html" not in accept


def wants_inline_manual_continue(request: Request, after_save: str) -> bool:
    return after_save == "continue" and _requests_inline_json(request)


def manual_continue_error_json(
    *,
    message: str,
    status_code: int,
    draft_result: str,
    review_href: str | None,
    error_code: str = "",
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": message,
            "error_code": error_code,
            "draft_result": draft_result,
            "review_href": review_href,
        },
        headers={"Cache-Control": "no-store"},
    )


def _reusable_carried_account(funding_parts: list[Any] | None, live_accounts: list[Any]) -> str:
    if not funding_parts or len(funding_parts) != 1:
        return ""
    pub_id = getattr(funding_parts[0], "account_public_id", "") or ""
    for acc in live_accounts:
        if acc.get("public_id") == pub_id and not acc.get("archived") and acc.get("credit_kind") != "one_off":
            return str(pub_id)
    return ""


def carried_funding_account_id(request: Request, funding_accounts: list[Any]) -> str:
    raw_account = (request.query_params.get("carried_account") or "").strip()
    if not raw_account:
        return ""
    for acc in funding_accounts:
        if acc.get("public_id") == raw_account and not acc.get("archived") and acc.get("credit_kind") != "one_off":
            return str(raw_account)
    return ""


def _native_continue_redirect_candidates(
    *,
    return_fields: dict[str, str],
    clean_ref: str,
    currency_code: str,
    merchant: str,
    category: str,
    category_choice: str | None,
    carried_account: str = "",
) -> list[dict[str, str]]:
    code = normalize_currency_code(currency_code)
    clean_merchant = (merchant or "").strip()[:255]
    clean_cat = (category or "").strip()[:64] if category_choice != "one_off" else ""
    acct_field = {"carried_account": carried_account} if carried_account else {}
    full = {**return_fields, "carried_currency": code, **acct_field}
    if clean_merchant:
        full["carried_merchant"] = clean_merchant
    if clean_cat:
        full["carried_category"] = clean_cat
    by_ref = {**return_fields, "carried_currency": code, "carried_from_ref": clean_ref, **acct_field}
    if clean_cat:
        by_ref["carried_category"] = clean_cat
    by_ref_no_cat = {**return_fields, "carried_currency": code, "carried_from_ref": clean_ref, **acct_field}
    min_origin = {"return_to": return_fields["return_to"]} if return_fields.get("return_to") else {}
    min_by_ref = {
        **min_origin,
        "carried_currency": code,
        "carried_from_ref": clean_ref,
        **acct_field,
        **({"carried_category": clean_cat} if clean_cat else {}),
    }
    return [full, by_ref, by_ref_no_cat, min_by_ref, min_origin]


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
    funding_parts: list[Any] | None = None,
) -> Response:
    clean_ref = client_ref.strip()
    receipt = read_manual_creation_receipt(
        db, tenant_id=selected_id, device_id=auth.device_id, client_ref=clean_ref
    )
    scope = manual_draft_scope(db, auth)
    ack = manual_creation_ack(scope, clean_ref, receipt) if receipt else None
    origin_len = request_origin_length(request)
    detail_href = bounded_href(
        flow_href(f"/web/expenses/{created.id}/edit", ledger_id=selected_id, **return_fields),
        flow_href(f"/web/expenses/{created.id}/edit", ledger_id=selected_id),
        origin_len=origin_len,
    )
    summary_amount = minor_amount_label(
        created.original_amount_minor, created.original_currency_code
    )
    saved_summary = f"{summary_amount} · {(created.merchant or '').strip() or '未填写商家'}"
    live_accounts = funding_options(db, auth)
    carried_account = _reusable_carried_account(funding_parts, live_accounts)
    next_redirect = bounded_web_redirect(
        "/web/expenses/new",
        selected_id,
        origin_len=origin_len,
        params_candidates=_native_continue_redirect_candidates(
            return_fields=return_fields,
            clean_ref=clean_ref,
            currency_code=currency_code,
            merchant=merchant,
            category=category,
            category_choice=category_choice,
            carried_account=carried_account,
        ),
    )
    if _requests_inline_json(request):
        next_return_href = (
            bounded_href(
                return_href(ledger_id=selected_id, default_path="/web/confirmed", **return_fields),
                f"/web/confirmed?ledger_id={selected_id}",
                origin_len=origin_len,
            )
            if return_fields
            else f"/web/confirmed?ledger_id={selected_id}"
        )
        fresh_time = time_form_projection(
            time_form_values(
                SimpleNamespace(expense_time=now_utc().replace(microsecond=0)),
                current_calendar(db, ledger_id=selected_id),
            )
        )
        return JSONResponse(
            content={
                "ack": ack,
                "next_client_ref": uuid4().hex,
                "continue_href": next_redirect.headers["location"],
                "return_href": next_return_href,
                "return_payment_expense_id": return_fields.get("return_payment_expense_id", ""),
                "spent_at": fresh_time["wall_time"],
                "user_local_date": fresh_time["user_local_date"],
                "time_form": fresh_time,
                "funding_accounts": live_accounts,
                "recent_merchants": list_recent_merchants(db, selected_id),
                "saved_summary": saved_summary,
                "detail_href": detail_href,
            },
            headers={"Cache-Control": "no-store"},
        )
    return next_redirect


def _apply_carried_receipt_values(
    values: dict[str, str],
    *,
    raw_ref: str,
    db: Session | None,
    selected_id: str,
    auth: AuthContext | None,
) -> None:
    import re

    if not raw_ref or db is None or auth is None or not selected_id:
        return
    if not re.fullmatch(r"[0-9a-f]{32}", raw_ref):
        return
    receipt = read_manual_creation_receipt(
        db, tenant_id=selected_id, device_id=auth.device_id, client_ref=raw_ref
    )
    if receipt is None:
        return
    if "merchant" not in values and receipt.merchant:
        values["merchant"] = receipt.merchant[:255]
    if "currency_code" not in values and receipt.original_currency_code:
        with contextlib.suppress(AppError):
            values["currency_code"] = normalize_currency_code(receipt.original_currency_code)


def carried_manual_query_values(
    request: Request,
    db: Session | None = None,
    *,
    selected_id: str = "",
    auth: AuthContext | None = None,
) -> dict[str, str]:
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
    _apply_carried_receipt_values(
        values,
        raw_ref=params.get("carried_from_ref") or "",
        db=db,
        selected_id=selected_id,
        auth=auth,
    )
    return values


def initial_manual_form_values(
    request: Request,
    db: Session,
    *,
    selected_id: str,
    auth: AuthContext,
    return_context: ExpenseReturnContext,
    funding_accounts: list[Any] | None = None,
) -> dict[str, str]:
    carried = carried_manual_query_values(request, db, selected_id=selected_id, auth=auth)
    if carried:
        return carried
    if funding_accounts is not None and carried_funding_account_id(request, funding_accounts):
        return {}
    return recurring_commitment_values(db, selected_id, return_context)


def _is_native_manual_category(
    *,
    category: str,
    category_initial: str,
    persisted_manual: str,
    native_mode: bool,
) -> bool:
    if persisted_manual == "1":
        return True
    if not native_mode or not category_initial.strip():
        return False
    clean_cat = (category or "").strip() or "其他"
    clean_init = category_initial.strip() or "其他"
    return clean_cat != clean_init


def resolve_manual_category_choice(
    *,
    category: str = "",
    category_initial: str = "",
    category_choice: str | None,
    category_manual: str,
    category_one_off: str,
    category_one_off_present: str,
    inline_continue: bool = False,
) -> tuple[str | None, str, str]:
    clean_choice = (category_choice or "").strip() or None
    clean_init = (category_initial or "").strip()
    persisted_manual = "1" if (category_manual == "1" or clean_choice == "manual") else ""
    native_mode = category_one_off_present == "1" and not inline_continue
    is_manual = _is_native_manual_category(
        category=category,
        category_initial=clean_init,
        persisted_manual=persisted_manual,
        native_mode=native_mode,
    )
    if native_mode:
        if category_one_off == "1":
            return "one_off", persisted_manual, clean_init
        if clean_choice == "one_off":
            return ("manual" if is_manual else None), persisted_manual, clean_init
        return (clean_choice or ("manual" if is_manual else None)), persisted_manual, clean_init
    if category_one_off == "1":
        return "one_off", persisted_manual, clean_init
    return clean_choice, persisted_manual, clean_init


def submitted_manual_values(
    *,
    amount_major: str,
    currency_code: str,
    home_currency_code: str,
    merchant: str,
    category: str,
    category_choice: str | None,
    category_manual: str = "",
    category_initial: str = "",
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
    if category_manual == "1":
        values["category_manual"] = "1"
    if category_initial:
        values["category_initial"] = category_initial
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
