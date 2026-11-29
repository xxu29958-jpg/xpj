"""Native Web adapter for the existing manual-expense command owner."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace
from uuid import uuid4

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse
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
    time_form_values,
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
    MAX_WEB_GET_URL_LEN,
    bounded_href,
    bounded_web_redirect,
    carried_funding_account_id,
    initial_manual_form_values,
    manual_continue_error_json,
    manual_continue_success_response,
    post_create_return_fields,
    recurring_commitment_values,
    request_origin_length,
    resolve_manual_category_choice,
    submitted_manual_values,
    wants_inline_manual_continue,
    wire_url_length,
)
from app.routes.web_common import (
    LocalOnly,
    _base_ctx,
    _list_ledger_options,
    _require_selected_ledger_write,
    _resolve_selected_ledger_id,
    _sidebar_counts,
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
    create_manual_expense as _service_create_manual_expense,
)
from app.services.expense_service import (
    list_recent_merchants,
    resolve_expense,
)
from app.services.ledger_calendar_service import current_calendar
from app.services.manual_expense_draft_presenter import (
    manual_creation_ack,
    manual_draft_scope,
    manual_receipt_check_payload,
    read_manual_receipt_with_fingerprint,
)
from app.services.manual_expense_receipt import matches_manual_request_fingerprint
from app.services.time_service import now_utc
from app.tenants import AuthContext

router = APIRouter(prefix="/web/expenses", tags=["web"])


def create_manual_expense(db: Session, payload: ExpenseManualCreateRequest, auth: AuthContext):
    return _service_create_manual_expense(db, payload, auth, allow_legacy_web_crlf_note=True)


def _fresh_manual_time_form_if_available(db: Session, selected_id: str) -> dict[str, object] | None:
    rule = current_calendar(db, ledger_id=selected_id)
    if rule is None:
        return None
    vals = time_form_values(SimpleNamespace(expense_time=now_utc().replace(microsecond=0)), rule)
    vals["accounting_date"] = ""
    return time_form_projection(vals)


def _clean_single_save_defaults(
    db: Session, *, selected_id: str, home_currency: str, return_context: ExpenseReturnContext
) -> dict[str, str]:
    rec = recurring_commitment_values(db, selected_id, return_context)
    unspecified = rec.get("currency_unspecified") == "1"
    return {
        "currency_code": "" if unspecified else (rec.get("currency_code") or home_currency),
        "currency_unspecified": "1" if unspecified else "",
        "home_currency_code": home_currency,
        "merchant": rec.get("merchant") or "",
        "category": rec.get("category") or "其他",
    }


def _reconstruct_saved_manual_payload(
    db: Session,
    *,
    auth: AuthContext,
    selected_id: str,
    client_ref: str,
    saved: dict[str, object],
) -> ExpenseManualCreateRequest:
    time_fields = (
        {name: str(saved[name]) for name in TIME_FIELDS if name in saved}
        if any(name in saved for name in TIME_FIELDS)
        else None
    )
    choice = str(saved.get("category_choice") or "").strip() or None
    currency_code = str(saved.get("currency_code") or "")
    payload = _manual_expense_payload(
        amount_major=str(saved.get("amount_major") or ""),
        currency_code=currency_code,
        merchant=str(saved.get("merchant") or ""),
        category=str(saved.get("category") or ""),
        note=str(saved.get("note") or ""),
        spent_at=str(saved.get("spent_at") or ""),
        client_ref=client_ref,
        home_currency=str(saved.get("home_currency_code") or ""),
        time_fields=time_fields,
        category_choice=choice,
    )
    payload.funding = parse_funding(
        db,
        ledger_id=selected_id,
        actor_account_id=auth.account_id,
        raw=str(saved.get("funding_json") or "[]"),
        currency_code=currency_code,
    )
    return payload


def _verify_saved_manual_draft_values(
    db: Session,
    *,
    auth: AuthContext,
    selected_id: str,
    client_ref: str,
    raw_draft_values: str | None,
    stored_fingerprint: str | None,
) -> str:
    if not stored_fingerprint or not raw_draft_values:
        return "unproven"
    try:
        saved = json.loads(raw_draft_values)
    except ValueError:
        return "unproven"
    if not isinstance(saved, dict):
        return "unproven"
    try:
        payload = _reconstruct_saved_manual_payload(
            db, auth=auth, selected_id=selected_id, client_ref=client_ref, saved=saved
        )
    except AppError as exc:
        return "conflict" if exc.status_code == 422 else "unproven"
    except (ValidationError, InvalidOperation):
        return "conflict"
    return "matched" if matches_manual_request_fingerprint(payload, stored_fingerprint) else "conflict"


def _manual_receipt_display_fields(receipt) -> dict[str, object]:
    if not receipt:
        return {"receipt_amount": None, "receipt_original": None, "receipt_date": None}
    return {
        "receipt_amount": minor_amount_label(receipt.amount_cents, receipt.home_currency)
        if receipt.amount_cents is not None
        else None,
        "receipt_original": minor_amount_label(receipt.original_amount_minor, receipt.original_currency_code)
        if receipt.original_amount_minor is not None
        else None,
        "receipt_date": receipt.accounting_time.accounting_date if receipt.accounting_time else None,
    }


_MAX_RESULT_RETRY_URL_LEN = MAX_WEB_GET_URL_LEN


def _resolve_receipt_view_state(receipt, check_status: str) -> str:
    if not receipt:
        return "missing"
    if check_status == "conflict":
        return "conflict"
    if check_status != "matched":
        return "unproven"
    return "matched"


def _request_origin_length(request: Request) -> int:
    return request_origin_length(request)


def _wire_url_len(href: str, *, origin_len: int) -> int:
    return wire_url_length(href, origin_len=origin_len)


def _bounded_href(href: str, fallback: str, *, origin_len: int) -> str:
    return bounded_href(href, fallback, origin_len=origin_len)


def _compact_draft_scope(raw_draft_scope: str) -> str:
    return json.dumps(json.loads(raw_draft_scope), ensure_ascii=False, separators=(",", ":"))


def _build_result_retry_href(
    verify_href: str,
    *,
    origin_len: int,
    selected_id: str,
    client_ref: str,
    draft_scope: str,
    draft_values: str | None,
) -> str:
    from urllib.parse import quote, urlencode, urlsplit, urlunsplit

    parts = urlsplit(verify_href)
    compact_scope = _compact_draft_scope(draft_scope)
    base_pairs = [("client_ref", client_ref), ("draft_scope", compact_scope)]
    encoded_existing = quote(parts.query, safe="=&%+-._~")
    base_query = f"{encoded_existing}&{urlencode(base_pairs)}" if encoded_existing else urlencode(base_pairs)
    base_url = urlunsplit((parts.scheme, parts.netloc, parts.path, base_query, ""))
    if _wire_url_len(base_url, origin_len=origin_len) > _MAX_RESULT_RETRY_URL_LEN:
        min_query = urlencode([("ledger_id", selected_id), *base_pairs])
        base_url = urlunsplit((parts.scheme, parts.netloc, parts.path, min_query, ""))
    if _wire_url_len(base_url, origin_len=origin_len) > _MAX_RESULT_RETRY_URL_LEN:
        ledger_only = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode([("ledger_id", selected_id)]), ""))
        return ledger_only if _wire_url_len(ledger_only, origin_len=origin_len) <= _MAX_RESULT_RETRY_URL_LEN else parts.path
    if not draft_values:
        return base_url
    sep = "&" if urlsplit(base_url).query else ""
    candidate = f"{base_url}{sep}{urlencode([('draft_values', draft_values)])}"
    return candidate if _wire_url_len(candidate, origin_len=origin_len) <= _MAX_RESULT_RETRY_URL_LEN else base_url


def _result_matched_origin(
    return_context: ExpenseReturnContext, receipt, *, matched: bool
) -> dict[str, str]:
    if matched and receipt is not None and return_context.return_to == "recurring_occurrence":
        return replace(return_context, return_payment_expense_id=str(receipt.id)).as_kwargs()
    return return_context.as_kwargs()


def _render_manual_expense_result(
    request: Request,
    db: Session,
    *,
    client_ref: str,
    draft_scope: str,
    draft_values: str | None,
    ledger_id: str | None,
    return_context: ExpenseReturnContext,
) -> HTMLResponse:
    from urllib.parse import urlencode as _urlencode_q

    options = _list_ledger_options(db)
    selected_id = _resolve_selected_ledger_id(db, ledger_id, options, request=request)
    auth = require_draft_binding(db, request, ledger_id=selected_id, draft_scope=draft_scope)
    receipt, stored_fp = read_manual_receipt_with_fingerprint(
        db, tenant_id=selected_id, device_id=auth.device_id, client_ref=client_ref
    )
    # A legacy current fact is a navigation target, never a substitute receipt.
    current = resolve_expense(db, selected_id, f"local:{client_ref}", device_id=auth.device_id)
    origin = return_context.as_kwargs()
    origin_len = _request_origin_length(request)
    canonical_scope = json.loads(draft_scope)
    compact_scope = json.dumps(canonical_scope, ensure_ascii=False, separators=(",", ":"))
    verify_href = _bounded_href(
        flow_href("/web/expenses/new/result", ledger_id=selected_id, **origin),
        flow_href("/web/expenses/new/result", ledger_id=selected_id),
        origin_len=origin_len,
    )
    original_href = _bounded_href(
        flow_href("/web/expenses/new", ledger_id=selected_id, **origin) + "#manual-" + client_ref,
        flow_href("/web/expenses/new", ledger_id=selected_id) + "#manual-" + client_ref,
        origin_len=origin_len,
    )
    check_status = _verify_saved_manual_draft_values(
        db, auth=auth, selected_id=selected_id, client_ref=client_ref,
        raw_draft_values=draft_values, stored_fingerprint=stored_fp,
    )
    view_state = _resolve_receipt_view_state(receipt, check_status)
    return_to_draft = view_state != "matched"
    settled_origin = _result_matched_origin(return_context, receipt, matched=not return_to_draft)
    default_return_href = _bounded_href(
        return_href(ledger_id=selected_id, default_path="/web/confirmed", **settled_origin),
        f"/web/confirmed?{_urlencode_q({'ledger_id': selected_id})}",
        origin_len=origin_len,
    )
    default_return_label = return_label(return_context.return_to, default="返回流水")
    detail_href = (
        _bounded_href(
            flow_href(f"/web/expenses/{current.id}/edit", ledger_id=selected_id, **settled_origin),
            flow_href(f"/web/expenses/{current.id}/edit", ledger_id=selected_id),
            origin_len=origin_len,
        )
        if current
        else None
    )
    retry_href = _build_result_retry_href(
        verify_href,
        origin_len=origin_len,
        selected_id=selected_id,
        client_ref=client_ref,
        draft_scope=compact_scope,
        draft_values=draft_values,
    )
    context = _base_ctx(request, db=db, options=options, selected_ledger_id=selected_id, page_title="保存结果")
    context.update(_manual_receipt_display_fields(receipt))
    context.update({
        "receipt": receipt,
        "receipt_conflict": view_state == "conflict",
        "receipt_view_state": view_state,
        "manual_result_retry_href": retry_href,
        "manual_receipt_check": (
            manual_receipt_check_payload(
                status=check_status,
                verify_href=verify_href,
                original_href=original_href,
                return_href=default_return_href,
                return_label=default_return_label,
                checked_values=draft_values or "",
                request_fingerprint=stored_fp,
                funding_accounts=funding_options(db, auth) if not return_to_draft else None,
                time_form=_fresh_manual_time_form_if_available(db, selected_id) if not return_to_draft else None,
                initial_values=(
                    _clean_single_save_defaults(
                        db,
                        selected_id=selected_id,
                        home_currency=context["home_currency_code"],
                        return_context=ExpenseReturnContext(**settled_origin),
                    )
                    if not return_to_draft
                    else None
                ),
            )
            if receipt
            else None
        ),
        "manual_draft_ack": manual_creation_ack(canonical_scope, client_ref, receipt) if receipt else None,
        "manual_detail_href": detail_href,
        "task_return_href": original_href if return_to_draft else default_return_href,
        "task_return_label": "返回原稿" if return_to_draft else default_return_label,
    })
    return templates.TemplateResponse(request=request, name="expense_manual_result.html", context=context,
        headers={"Cache-Control": "no-store"})


@router.get("/new/result", response_class=HTMLResponse, include_in_schema=False)
def web_manual_expense_result(
    request: Request,
    client_ref: str = Query(pattern="^[0-9a-f]{32}$"),
    draft_scope: str = Query(),
    draft_values: str | None = Query(default=None),
    ledger_id: str | None = None,
    return_context: ExpenseReturnContext = Depends(expense_return_query_context),
    _local: None = LocalOnly,
    db: Session = Depends(get_db),
) -> HTMLResponse:
    return _render_manual_expense_result(
        request,
        db,
        client_ref=client_ref,
        draft_scope=draft_scope,
        draft_values=draft_values,
        ledger_id=ledger_id,
        return_context=return_context,
    )


@router.post("/new/result", response_class=HTMLResponse, include_in_schema=False)
def web_manual_expense_result_post(
    request: Request,
    client_ref: str = Form(pattern="^[0-9a-f]{32}$"),
    draft_scope: str = Form(),
    draft_values: str | None = Form(default=None),
    csrf_token: str = Form(default=""),
    ledger_id: str | None = None,
    return_context: ExpenseReturnContext = Depends(expense_return_query_context),
    _local: None = LocalOnly,
    db: Session = Depends(get_db),
) -> HTMLResponse:
    _ = csrf_token
    return _render_manual_expense_result(
        request,
        db,
        client_ref=client_ref,
        draft_scope=draft_scope,
        draft_values=draft_values,
        ledger_id=ledger_id,
        return_context=return_context,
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
    error_code: str = "",
    draft_result: str = "",
    review_expense_id: int | None = None,
    return_context: ExpenseReturnContext | None = None,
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
    current_values = values or {}
    fresh_time_values = time_form_values(
        SimpleNamespace(expense_time=now_utc().replace(microsecond=0)),
        current_calendar(db, ledger_id=selected_id),
    )
    fresh_time_values["accounting_date"] = ""
    fresh_time_form = time_form_projection(fresh_time_values)
    context["fresh_time_form"] = fresh_time_form
    context["clean_initial_defaults"] = _clean_single_save_defaults(
        db, selected_id=selected_id, home_currency=home, return_context=return_context or ExpenseReturnContext()
    )
    if draft_result:
        time_values = submitted_time_form_values(current_values, wall_time_field="spent_at")
        context["time_form"] = time_form_projection(time_values) if time_values is not None else None
    else:
        time_values = fresh_time_values
        context["time_form"] = fresh_time_form
    origin = (return_context or ExpenseReturnContext()).as_kwargs()
    return_fields = edit_context_params(**origin)
    for name in (
        "return_to",
        "return_month",
        "return_recurring_public_id",
        "return_payment_expense_id",
        "return_payment_month",
        "return_filter", "return_page", "return_tag", "return_query", "return_category", "return_home_currency_code",
    ):
        return_fields.setdefault(name, "")
    origin_len = _request_origin_length(request)
    writer_auth = _session_writer_auth(request, selected_id)
    live_accounts = funding_options(db, writer_auth)
    context.update(
        {
            "category_options": list_ledger_category_options(
                db,
                tenant_id=selected_id,
                selected=current_values.get("category"),
            ),
            "client_ref": client_ref or uuid4().hex,
            "form_home_currency_code": current_values.get("home_currency_code", home),
            "currency_options": [
                home,
                *sorted(supported_currency_codes() - {home}),
            ],
            "form_error": error,
            "form_ledger_id": form_ledger_id,
            "form_device_public_id": form_device_public_id,
            "manual_draft_scope": manual_draft_scope(db, writer_auth),
            "manual_draft_result": draft_result,
            "manual_draft_error_code": error_code,
            "funding_accounts": live_accounts,
            "carried_funding_account": "" if draft_result else carried_funding_account_id(request, live_accounts),
            "recent_merchants": list_recent_merchants(db, selected_id),
            "max_upload_size_bytes": get_settings().max_upload_size_bytes,
            "manual_review_href": (
                _bounded_href(
                    flow_href(
                        f"/web/expenses/{review_expense_id}/edit",
                        ledger_id=selected_id,
                        **replace(return_context or ExpenseReturnContext(), return_payment_expense_id=str(review_expense_id)).as_kwargs(),
                    ),
                    flow_href(f"/web/expenses/{review_expense_id}/edit", ledger_id=selected_id),
                    origin_len=origin_len,
                )
                if type(review_expense_id) is int and review_expense_id > 0 else None
            ),
            "spent_at": current_values.get("spent_at", time_values["wall_time"] if time_values else ""),
            "values": current_values,
            "edit_return_fields": return_fields,
            "manual_create_href": _bounded_href(
                flow_href("/web/expenses/new", ledger_id=selected_id, **origin),
                flow_href("/web/expenses/new", ledger_id=selected_id),
                origin_len=origin_len,
            ),
            "edit_return_href": (
                _bounded_href(
                    return_href(ledger_id=selected_id, default_path="/web/confirmed", **origin),
                    f"/web/confirmed?ledger_id={selected_id}",
                    origin_len=origin_len,
                )
                if return_fields else f"/web/confirmed?ledger_id={selected_id}"
            ),
            "edit_return_label": return_label(origin.get("return_to", ""), default="返回流水"),
        }
    )
    return context


def _session_writer_auth(request: Request, selected_id: str) -> AuthContext:
    auth = getattr(request.state, "web_session_auth", None)
    if auth is None:
        raise AppError(
            "invalid_token",
            "手动记账需要先建立当前浏览器的设备身份。",
            status_code=401,
        )
    if auth.ledger_id != selected_id:
        raise AppError("permission_denied", status_code=403)
    return auth


def _require_manual_form_binding(
    auth: AuthContext,
    *,
    ledger_id: str,
    expected_device_public_id: str,
) -> None:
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
        raise AppError(
            "invalid_request",
            time_error or "请填写发生时间。",
            status_code=422,
        )
    return {"spent_at": parsed_time}


def _canonical_manual_note(note: str) -> str | None:
    cleaned = (note or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    return cleaned or None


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
        raise AppError("manual_currency_context_required", "这份旧草稿缺少记账币种，输入仍保留。请先核对已有流水，再用新表单确认这笔支出。", status_code=409)
    home_currency = normalize_currency_code(home_currency)
    code = normalize_currency_code(currency_code)
    amount_minor, amount_error = parse_amount_yuan(
        amount_major,
        currency_code=code,
    )
    if amount_error:
        raise AppError("amount_invalid", amount_error, status_code=422)
    if amount_minor is None:
        raise AppError("amount_required", status_code=422)
    time_payload = _manual_expense_time_payload(spent_at, time_fields)
    clean_ref = (client_ref or "").strip()
    if not re.fullmatch(r"[0-9a-f]{32}", clean_ref):
        raise AppError(
            "invalid_request",
            "这张表单已失效，请刷新页面后重试。",
            status_code=422,
        )
    common = {
        "merchant": (merchant or "").strip() or None,
        "category": (category or "").strip() or None,
        "note": _canonical_manual_note(note),
        **time_payload,
        "client_ref": clean_ref,
        "home_currency_code": home_currency,
    }
    if category_choice:
        common["category_choice"] = category_choice
    if code == home_currency:
        return ExpenseManualCreateRequest(
            amount_cents=amount_minor,
            **common,
        )
    return ExpenseManualCreateRequest(
        original_currency=code,
        original_amount=Decimal((amount_major or "").strip()),
        **common,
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
    selected_id = _resolve_selected_ledger_id(
        db,
        ledger_id,
        options,
        request=request,
    )
    _require_selected_ledger_write(options, selected_id)
    auth = _session_writer_auth(request, selected_id)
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
            values=initial_manual_form_values(
                request,
                db,
                selected_id=selected_id,
                auth=auth,
                return_context=return_context,
                funding_accounts=funding_options(db, auth),
            ),
            return_context=return_context,
        ),
    )


def _manual_expense_failure(exc: AppError | ValidationError | InvalidOperation) -> tuple[str, int, str]:
    """Only a definite validation refusal reopens an immutable submitted draft."""
    if not isinstance(exc, AppError):
        return "请检查金额、币种和发生时间。", 422, "rejected"
    status = web_form_error_status(exc)
    result = "rejected" if status == 422 and exc.error != "idempotency_key_reused" else "blocked"
    return exc.message, status, result


def _manual_create_error_response(
    request: Request,
    db: Session,
    exc: Exception,
    *,
    selected_id: str,
    values: dict[str, str],
    client_ref: str,
    ledger_id: str,
    expected_device_public_id: str,
    after_save: str,
    return_context: ExpenseReturnContext,
) -> Response:
    message, status_code, draft_result = _manual_expense_failure(exc)
    error_code = exc.error if isinstance(exc, AppError) else ""
    review_id = (
        (exc.details or {}).get("expense_id")
        if isinstance(exc, AppError) and exc.error == "manual_create_original_requires_review"
        else None
    )
    if wants_inline_manual_continue(request, after_save):
        review_href = (
            flow_href(
                f"/web/expenses/{review_id}/edit",
                ledger_id=selected_id,
                **replace(return_context, return_payment_expense_id=str(review_id)).as_kwargs(),
            )
            if type(review_id) is int and review_id > 0
            else None
        )
        return manual_continue_error_json(
            message=message,
            status_code=status_code,
            draft_result=draft_result,
            review_href=review_href,
            error_code=error_code,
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
            error_code=error_code,
            form_ledger_id=ledger_id,
            form_device_public_id=expected_device_public_id,
            draft_result=draft_result,
            review_expense_id=review_id,
            return_context=return_context,
        ),
        status_code=status_code,
    )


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
    category_manual: str = Form(default=""),
    category_initial: str = Form(default=""),
    category_one_off: str = Form(default=""),
    category_one_off_present: str = Form(default=""),
    spent_at: str = Form(default=""),
    note: str = Form(default=""),
    funding_json: str = Form(default="[]"),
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
    effective_category_choice, manual_flag, initial_cat = resolve_manual_category_choice(
        category=category,
        category_initial=category_initial,
        category_choice=category_choice,
        category_manual=category_manual,
        category_one_off=category_one_off,
        category_one_off_present=category_one_off_present,
        inline_continue=wants_inline_manual_continue(request, after_save),
    )
    values = submitted_manual_values(
        amount_major=amount_major, currency_code=currency_code, home_currency_code=home_currency_code,
        merchant=merchant, category=category, category_choice=effective_category_choice,
        category_manual=manual_flag, category_initial=initial_cat, spent_at=spent_at,
        note=note, funding_json=funding_json, time_fields=time_fields,
    )
    try:
        _require_manual_form_binding(auth, ledger_id=ledger_id, expected_device_public_id=expected_device_public_id)
        _require_selected_ledger_write(options, selected_id)
        payload = _manual_expense_payload(
            amount_major=amount_major, currency_code=currency_code, merchant=merchant,
            category=category, note=note, spent_at=spent_at, client_ref=client_ref,
            home_currency=home_currency_code, time_fields=time_fields, category_choice=effective_category_choice,
        )
        payload.funding = parse_funding(
            db, ledger_id=auth.ledger_id, actor_account_id=auth.account_id, raw=funding_json, currency_code=currency_code
        )
        created = create_manual_expense(db, payload, auth)
    except (AppError, ValidationError, InvalidOperation) as exc:
        db.rollback()
        return _manual_create_error_response(
            request, db, exc, selected_id=selected_id, values=values, client_ref=client_ref,
            ledger_id=ledger_id, expected_device_public_id=expected_device_public_id,
            after_save=after_save, return_context=return_context,
        )
    return_fields = post_create_return_fields(return_context, created)
    if after_save == "continue":
        return manual_continue_success_response(
            request, db, auth=auth, selected_id=selected_id, created=created, client_ref=client_ref,
            currency_code=currency_code, merchant=merchant, category=category,
            category_choice=effective_category_choice, return_fields=return_fields,
            funding_parts=payload.funding,
        )
    min_return = {"return_to": return_fields["return_to"]} if return_fields.get("return_to") else {}
    return bounded_web_redirect(
        f"/web/expenses/{created.id}/edit",
        selected_id,
        origin_len=_request_origin_length(request),
        params_candidates=[return_fields, min_return],
    )
