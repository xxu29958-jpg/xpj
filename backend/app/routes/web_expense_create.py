"""Native Web adapter for the existing manual-expense command owner."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import ValidationError
from sqlalchemy.orm import Session
from starlette.responses import Response

from app.config import get_settings
from app.database import get_db
from app.errors import AppError
from app.routes._web_accounting_time import (
    TIME_FIELDS,
    accounting_time_form_fields,
    parse_web_accounting_time,
    submitted_time_form_values,
    time_form_projection,
)
from app.routes._web_draft_binding import require_draft_binding
from app.routes._web_expense_form import (
    parse_amount_yuan,
    parse_expense_time_local,
    web_form_error_status,
)
from app.routes._web_expense_return_context import (
    ExpenseReturnContext,
    edit_context_params,
    expense_return_form_context,
    expense_return_query_context,
    flow_href,
    return_href,
    return_label,
)
from app.routes._web_funding import funding_options, parse_funding
from app.routes._web_manual_continue import (
    carried_account_summary,
    fresh_manual_time_form,
    initial_manual_form_values,
    manual_continue_response,
    post_create_return_fields,
    reconcile_manual_result,
    wants_inline_manual_continue,
)
from app.routes.web_common import (
    LocalOnly,
    _base_ctx,
    _list_ledger_options,
    _require_selected_ledger_write,
    _resolve_selected_ledger_id,
    _sidebar_counts,
    _web_redirect,
    templates,
)
from app.schemas import ExpenseManualCreateRequest
from app.services.category_service import list_ledger_category_options
from app.services.currency_common import (
    minor_amount_label,
    normalize_currency_code,
    supported_currency_codes,
)
from app.services.expense_service import (
    create_manual_expense,
    list_recent_merchants,
    read_manual_creation_receipt,
    resolve_expense,
)
from app.services.manual_expense_draft_presenter import manual_creation_ack, manual_draft_scope
from app.tenants import AuthContext

router = APIRouter(prefix="/web/expenses", tags=["web"])


def _receipt_display_fields(receipt) -> dict:
    if receipt is None:
        return {"receipt_amount": None, "receipt_original": None, "receipt_date": None}
    return {
        "receipt_amount": minor_amount_label(receipt.amount_cents, receipt.home_currency) if receipt.amount_cents is not None else None,
        "receipt_original": minor_amount_label(receipt.original_amount_minor, receipt.original_currency_code) if receipt.original_amount_minor is not None else None,
        "receipt_date": receipt.accounting_time.accounting_date if receipt.accounting_time else None,
    }


@router.get("/new/result", response_class=HTMLResponse, include_in_schema=False)
def web_manual_expense_result(
    request: Request,
    client_ref: str = Query(pattern="^[0-9a-f]{32}$"),
    draft_scope: str = Query(),
    conflict: str = Query(default=""),
    verify: str = Query(default=""),
    ledger_id: str | None = None,
    return_context: ExpenseReturnContext = Depends(expense_return_query_context),
    _local: None = LocalOnly,
    db: Session = Depends(get_db),
) -> HTMLResponse:
    options = _list_ledger_options(db)
    selected_id = _resolve_selected_ledger_id(db, ledger_id, options, request=request)
    auth = require_draft_binding(db, request, ledger_id=selected_id, draft_scope=draft_scope)
    receipt = read_manual_creation_receipt(db, tenant_id=selected_id, device_id=auth.device_id, client_ref=client_ref)
    current = resolve_expense(db, selected_id, f"local:{client_ref}", device_id=auth.device_id)
    is_conflict = conflict == "1"
    has_receipt = receipt is not None and not is_conflict
    is_verify = has_receipt and verify == "1"
    settled = has_receipt and not is_verify
    origin = return_context.as_kwargs()
    original_href = flow_href("/web/expenses/new", ledger_id=selected_id, **origin) + "#manual-" + client_ref
    settled_href = return_href(ledger_id=selected_id, default_path="/web/confirmed", **origin)
    settled_label = return_label(return_context.return_to, default="返回流水")
    ack_payload = manual_creation_ack(json.loads(draft_scope), client_ref, receipt) if has_receipt else None
    context = _base_ctx(request, db=db, options=options, selected_ledger_id=selected_id, page_title="保存结果")
    context.update({
        "receipt": receipt,
        "receipt_conflict": is_conflict,
        "receipt_verify": is_verify,
        **_receipt_display_fields(receipt),
        "manual_draft_ack": ack_payload if settled else None,
        "manual_draft_verify": ack_payload if is_verify else None,
        "manual_original_href": original_href,
        "manual_settled_href": settled_href,
        "manual_settled_label": settled_label,
        "manual_detail_href": flow_href(f"/web/expenses/{current.id}/edit", ledger_id=selected_id, **origin) if current else None,
        "task_return_href": settled_href if settled else original_href,
        "task_return_label": settled_label if settled else "返回原稿",
    })
    return templates.TemplateResponse(
        request=request, name="expense_manual_result.html", context=context, headers={"Cache-Control": "no-store"}
    )


@router.post("/new/result", include_in_schema=False)
def web_manual_expense_reconcile_result(
    request: Request,
    client_ref: str = Form(pattern="^[0-9a-f]{32}$"),
    draft_scope: str = Form(),
    draft_values: str = Form(default="{}"),
    after_save: str = Form(default=""),
    csrf_token: str = Form(default=""),
    ledger_id: str | None = Form(default=None),
    return_context: ExpenseReturnContext = Depends(expense_return_form_context),
    _local: None = LocalOnly,
    db: Session = Depends(get_db),
) -> Response:
    options = _list_ledger_options(db)
    selected_id = _resolve_selected_ledger_id(db, ledger_id or None, options, request=request)
    auth = require_draft_binding(db, request, ledger_id=selected_id, draft_scope=draft_scope)
    try:
        raw_values = json.loads(draft_values or "{}")
    except ValueError as exc:
        raise AppError("invalid_request", status_code=422) from exc
    if not isinstance(raw_values, dict):
        raise AppError("invalid_request", status_code=422)
    return reconcile_manual_result(
        db,
        auth=auth,
        selected_id=selected_id,
        client_ref=client_ref,
        draft_scope_raw=draft_scope,
        raw_values=raw_values,
        payload_builder=_payload_from_saved_values,
        origin=return_context.as_kwargs(),
        continue_entry=after_save == "continue",
    )


def _manual_expense_context(
    request: Request,
    db: Session,
    *,
    options,
    selected_id: str,
    form_ledger_id: str,
    form_device_public_id: str,
    values: dict[str, str] | None = None,
    client_ref: str | None = None,
    error: str | None = None,
    draft_result: str = "",
    review_expense_id: int | None = None,
    return_context: ExpenseReturnContext | None = None,
    accounts: list[dict] | None = None,
) -> dict:
    context = _base_ctx(
        request,
        db=db,
        options=options,
        selected_ledger_id=selected_id,
        page_title="手动记一笔",
        sidebar_counts=_sidebar_counts(db, selected_id),
    )
    home = context["home_currency_code"]
    writer_auth = _session_writer_auth(request, selected_id)
    live_accounts = accounts if accounts is not None else funding_options(db, writer_auth)
    current_values = values or {}
    if draft_result:
        tv = submitted_time_form_values(current_values, wall_time_field="spent_at")
        context["time_form"] = time_form_projection(tv) if tv is not None else None
        default_spent_at = tv["wall_time"] if tv else ""
    else:
        tf = fresh_manual_time_form(db, selected_id)
        context["time_form"] = tf
        default_spent_at = tf["wall_time"] if tf else ""
    origin = (return_context or ExpenseReturnContext()).as_kwargs()
    return_fields = edit_context_params(**origin)
    for name in (
        "return_to", "return_month", "return_recurring_public_id", "return_payment_expense_id",
        "return_filter", "return_page", "return_tag", "return_query", "return_category", "return_home_currency_code",
    ):
        return_fields.setdefault(name, origin.get(name, ""))
    context.update(
        {
            "category_options": list_ledger_category_options(db, tenant_id=selected_id, selected=current_values.get("category")),
            "recent_merchants": list_recent_merchants(db, selected_id),
            "client_ref": client_ref or uuid4().hex,
            "form_home_currency_code": current_values.get("home_currency_code", home),
            "currency_options": [home, *sorted(supported_currency_codes() - {home})],
            "form_error": error,
            "form_ledger_id": form_ledger_id,
            "form_device_public_id": form_device_public_id,
            "manual_draft_scope": manual_draft_scope(db, writer_auth),
            "manual_draft_result": draft_result,
            "funding_accounts": live_accounts,
            "carried_account_summary": carried_account_summary(current_values, live_accounts),
            "max_upload_size_bytes": get_settings().max_upload_size_bytes,
            "manual_review_href": (
                flow_href(
                    f"/web/expenses/{review_expense_id}/edit",
                    ledger_id=selected_id,
                    **replace(return_context or ExpenseReturnContext(), return_payment_expense_id=str(review_expense_id)).as_kwargs(),
                )
                if type(review_expense_id) is int and review_expense_id > 0 else None
            ),
            "spent_at": current_values.get("spent_at", default_spent_at),
            "values": current_values,
            "edit_return_fields": return_fields,
            "manual_create_href": flow_href("/web/expenses/new", ledger_id=selected_id, **origin),
            "edit_return_href": (
                return_href(ledger_id=selected_id, default_path="/web/confirmed", **origin)
                if return_fields else f"/web/confirmed?ledger_id={selected_id}"
            ),
            "edit_return_label": return_label(origin.get("return_to", ""), default="返回流水"),
        }
    )
    return context


def _session_writer_auth(request: Request, selected_id: str) -> AuthContext:
    auth = getattr(request.state, "web_session_auth", None)
    if auth is None:
        raise AppError("invalid_token", "手动记账需要先建立当前浏览器的设备身份。", status_code=401)
    if auth.ledger_id != selected_id:
        raise AppError("permission_denied", status_code=403)
    return auth


def _require_manual_form_binding(auth: AuthContext, *, ledger_id: str, expected_device_public_id: str) -> None:
    if expected_device_public_id != auth.device_public_id:
        raise AppError(
            "session_binding_changed",
            "浏览器身份已更新，这笔支出尚未保存。输入已保留，请先核对已有流水，再打开新表单记账。",
            status_code=409,
        )
    if ledger_id != auth.ledger_id:
        raise AppError(
            "ledger_target_changed",
            "账本已切换，这笔支出尚未保存。输入已保留，请切回原账本后重试。",
            status_code=409,
        )


def _manual_expense_time_payload(spent_at: str, time_fields: dict[str, str] | None) -> dict:
    """Choose one wire representation, preserving the old draft's timestamp alias."""
    if time_fields is not None:
        return {"time_input": parse_web_accounting_time(spent_at, time_fields)}
    parsed_time, time_error = parse_expense_time_local(spent_at)
    if time_error or parsed_time is None:
        raise AppError("invalid_request", time_error or "请填写发生时间。", status_code=422)
    return {"spent_at": parsed_time}


def _manual_expense_payload(
    *,
    amount_major: str,
    currency_code: str,
    merchant: str,
    category: str,
    note: str,
    spent_at: str,
    client_ref: str,
    home_currency: str,
    time_fields: dict[str, str] | None = None,
    category_choice: str | None = None,
) -> ExpenseManualCreateRequest:
    if not home_currency:
        raise AppError(
            "manual_currency_context_required",
            "这份旧草稿缺少记账币种，输入仍保留。请先核对已有流水，再用新表单确认这笔支出。",
            status_code=409,
        )
    home_currency = normalize_currency_code(home_currency)
    code = normalize_currency_code(currency_code)
    amount_minor, amount_error = parse_amount_yuan(amount_major, currency_code=code)
    if amount_error:
        raise AppError("amount_invalid", amount_error, status_code=422)
    if amount_minor is None:
        raise AppError("amount_required", status_code=422)
    time_payload = _manual_expense_time_payload(spent_at, time_fields)
    clean_ref = (client_ref or "").strip()
    if not re.fullmatch(r"[0-9a-f]{32}", clean_ref):
        raise AppError("invalid_request", "这张表单已失效，请刷新页面后重试。", status_code=422)
    common = {
        "merchant": (merchant or "").strip() or None,
        "category": (category or "").strip() or None,
        "note": (note or "").strip() or None,
        **time_payload,
        "client_ref": clean_ref,
        "home_currency_code": home_currency,
    }
    if category_choice:
        common["category_choice"] = category_choice
    if code == home_currency:
        return ExpenseManualCreateRequest(amount_cents=amount_minor, **common)
    return ExpenseManualCreateRequest(original_currency=code, original_amount=Decimal((amount_major or "").strip()), **common)


def _payload_from_saved_values(client_ref: str, saved: dict) -> ExpenseManualCreateRequest:
    has_time = "time_precision" in saved and str(saved.get("time_precision") or "") != ""
    time_fields = {k: str(saved.get(k) or "") for k in TIME_FIELDS} if has_time else None
    return _manual_expense_payload(
        amount_major=str(saved.get("amount_major") or ""),
        currency_code=str(saved.get("currency_code") or ""),
        merchant=str(saved.get("merchant") or ""),
        category=str(saved.get("category") or ""),
        note=str(saved.get("note") or ""),
        spent_at=str(saved.get("spent_at") or ""),
        client_ref=client_ref,
        home_currency=str(saved.get("home_currency_code") or ""),
        time_fields=time_fields,
        category_choice=str(saved.get("category_choice") or "") or None,
    )


@router.get("/new", response_class=HTMLResponse, include_in_schema=False)
def web_manual_expense_new(
    request: Request,
    ledger_id: str | None = None,
    return_context: ExpenseReturnContext = Depends(expense_return_query_context),
    _local: None = LocalOnly,
    db: Session = Depends(get_db),
) -> HTMLResponse:
    options = _list_ledger_options(db)
    selected_id = _resolve_selected_ledger_id(db, ledger_id, options, request=request)
    _require_selected_ledger_write(options, selected_id)
    auth = _session_writer_auth(request, selected_id)
    accounts = funding_options(db, auth)
    base_home = _base_ctx(request, db=db, options=options, selected_ledger_id=selected_id)["home_currency_code"]
    initial_values = initial_manual_form_values(
        request, db, selected_id=selected_id, return_context=return_context, accounts=accounts, home_currency=base_home
    )
    return templates.TemplateResponse(
        request=request,
        name="expense_new.html",
        context=_manual_expense_context(
            request,
            db,
            options=options,
            selected_id=selected_id,
            form_ledger_id=selected_id,
            form_device_public_id=auth.device_public_id,
            values=initial_values,
            return_context=return_context,
            accounts=accounts,
        ),
    )


def _manual_expense_failure(exc: AppError | ValidationError | InvalidOperation) -> tuple[str, int, str]:
    """Only a definite validation refusal reopens an immutable submitted draft."""
    if not isinstance(exc, AppError):
        return "请检查金额、币种和发生时间。", 422, "rejected"
    status = web_form_error_status(exc)
    if exc.error == "idempotency_key_reused":
        return exc.message, status, "conflict"
    result = "rejected" if status == 422 else "blocked"
    return exc.message, status, result


@router.post("/new", include_in_schema=False)
def web_manual_expense_create(
    request: Request,
    ledger_id: str = Form(default=""),
    expected_device_public_id: str = Form(default=""),
    client_ref: str = Form(default=""),
    amount_major: str = Form(default=""),
    currency_code: str = Form(default=""),
    home_currency_code: str = Form(default=""),
    merchant: str = Form(default=""),
    category: str = Form(default=""),
    category_choice: str | None = Form(default=None),
    spent_at: str = Form(default=""),
    note: str = Form(default=""),
    funding_json: str = Form(default="[]"),
    clear_carried_funding: str = Form(default=""),
    after_save: str = Form(default=""),
    csrf_token: str = Form(default=""),
    return_context: ExpenseReturnContext = Depends(expense_return_form_context),
    time_fields: dict[str, str] | None = Depends(accounting_time_form_fields),
    _local: None = LocalOnly,
    db: Session = Depends(get_db),
) -> Response:
    options = _list_ledger_options(db)
    selected_id = _resolve_selected_ledger_id(db, ledger_id or None, options, request=request)
    auth = _session_writer_auth(request, selected_id)
    effective_funding = "[]" if clear_carried_funding == "1" else funding_json
    values = {
        "amount_major": amount_major,
        "currency_code": currency_code,
        "home_currency_code": home_currency_code,
        "merchant": merchant,
        "category": category,
        "spent_at": spent_at,
        "note": note,
        "funding_json": effective_funding,
        **(time_fields or {}),
    }
    if category_choice:
        values["category_choice"] = category_choice
    if not currency_code.strip():
        values["currency_unspecified"] = "1"
    try:
        _require_manual_form_binding(auth, ledger_id=ledger_id, expected_device_public_id=expected_device_public_id)
        _require_selected_ledger_write(options, selected_id)
        payload = _manual_expense_payload(
            amount_major=amount_major,
            currency_code=currency_code,
            merchant=merchant,
            category=category,
            note=note,
            spent_at=spent_at,
            client_ref=client_ref,
            home_currency=home_currency_code,
            time_fields=time_fields,
            category_choice=category_choice,
        )
        payload.funding = parse_funding(
            db,
            ledger_id=auth.ledger_id,
            actor_account_id=auth.account_id,
            raw=effective_funding,
            currency_code=normalize_currency_code(currency_code),
            default_total_major=amount_major,
        )
        created = create_manual_expense(db, payload, auth)
    except (AppError, ValidationError, InvalidOperation) as exc:
        db.rollback()
        message, status_code, draft_result = _manual_expense_failure(exc)
        review_id = (
            (exc.details or {}).get("expense_id")
            if isinstance(exc, AppError) and exc.error == "manual_create_original_requires_review" else None
        )
        if after_save == "continue" and wants_inline_manual_continue(request):
            return JSONResponse(
                status_code=status_code,
                headers={"Cache-Control": "no-store"},
                content={
                    "error": message,
                    "error_code": exc.error if isinstance(exc, AppError) else "invalid_request",
                    "draft_result": draft_result,
                },
            )
        return templates.TemplateResponse(
            request=request,
            name="expense_new.html",
            context=_manual_expense_context(
                request,
                db,
                options=_list_ledger_options(db),
                selected_id=selected_id,
                values=values,
                client_ref=client_ref,
                error=message,
                form_ledger_id=ledger_id,
                form_device_public_id=expected_device_public_id,
                draft_result=draft_result,
                review_expense_id=review_id,
                return_context=return_context,
            ),
            status_code=status_code,
        )
    return_fields = post_create_return_fields(return_context, created)
    if after_save == "continue":
        return manual_continue_response(
            request,
            db,
            auth=auth,
            selected_id=selected_id,
            created=created,
            client_ref=client_ref,
            values=values,
            return_fields=return_fields,
        )
    return _web_redirect(f"/web/expenses/{created.id}/edit", selected_id, **return_fields)
