"""Translate retained major-unit funding inputs; the command owns all accounting."""
import json

from fastapi import Request
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.errors import AppError
from app.schemas.funds import FundingPart, RefundDestination
from app.services.currency_common import major_amount_to_minor, normalize_currency_code
from app.services.funds_query import get_account, list_accounts


def funding_options(db, auth):
    return [row.model_dump(mode="json") for row in list_accounts(db, ledger_id=auth.ledger_id,
        actor_account_id=auth.account_id) if not row.archived]


def _resolve_part_amounts(
    rows: list, item: dict, expense_currency: str, account_currency: str, default_total_major: str = ""
) -> tuple[str, str]:
    exp_amt = item["expense_amount"]
    acct_amt = item["account_amount"]
    if (
        len(rows) == 1
        and item.get("tracks_total") is True
        and exp_amt == ""
        and acct_amt == ""
        and default_total_major.strip()
        and expense_currency == account_currency
    ):
        return default_total_major, default_total_major
    return exp_amt, acct_amt


def parse_funding(db: Session, *, ledger_id: str, actor_account_id: int,
        raw: str, currency_code: str, default_total_major: str = "") -> list[FundingPart]:
    try:
        rows = json.loads(raw or "[]")
        if not isinstance(rows, list) or len(rows) > 8:
            raise ValueError("funding_parts")
        if rows and actor_account_id is None:
            raise AppError("invalid_token", "请先登录原身份再核对资金来源。", status_code=401)
        parts = []
        for item in rows:
            account = get_account(db, ledger_id=ledger_id, actor_account_id=actor_account_id,
                public_id=item["account_public_id"])
            if account.currency_code != item["account_currency"] or item["expense_currency"] != currency_code:
                raise AppError("state_conflict", "付款组成的原币种已变化，请保留原输入并核对。", status_code=409)
            exp_amt, acct_amt = _resolve_part_amounts(rows, item, currency_code, account.currency_code, default_total_major)
            if not str(exp_amt).strip() or not str(acct_amt).strip():
                raise AppError("invalid_request", "请核对并补填每项付款的账户、币种和金额。原输入已保留。", status_code=422)
            parts.append(FundingPart(component_id=item["component_id"], account_public_id=account.public_id,
                account_row_version=item["account_row_version"],
                expense_amount_minor=major_amount_to_minor(exp_amt, currency_code),
                account_amount_minor=major_amount_to_minor(acct_amt, account.currency_code),
                expense_currency_code=currency_code, account_currency_code=account.currency_code,
                included_in_opening=item.get("included_in_opening", False)))
        return parts
    except (ValueError, TypeError, KeyError, ValidationError) as exc:
        raise AppError("invalid_request", "请核对每项付款的账户、币种和金额。原输入已保留。", status_code=422) from exc


def parse_manual_create_funding(
    db: Session, *, ledger_id: str, actor_account_id: int,
    raw: str, currency_code: str, default_total_major: str = "",
) -> list[FundingPart]:
    try:
        rows = json.loads(raw or "[]")
    except ValueError as exc:
        raise AppError("invalid_request", "请核对每项付款的账户、币种和金额。原输入已保留。", status_code=422) from exc
    norm_currency = (currency_code or "").strip().upper()
    if isinstance(rows, list) and len(rows) <= 8:
        for item in rows:
            if isinstance(item, dict) and item.get("expense_currency") not in (None, norm_currency):
                raise AppError(
                    "funding_currency_mismatch",
                    "本笔币种与沿用的付款账户币种不一致：请勾选“本笔不沿用此付款账户”，或改回原币种（启用脚本后也可填写账户实际扣款金额）。",
                    status_code=422,
                )
    return parse_funding(
        db,
        ledger_id=ledger_id,
        actor_account_id=actor_account_id,
        raw=raw,
        currency_code=norm_currency,
        default_total_major=default_total_major,
    )


def parse_retained_funding(*, raw: str, currency_code: str, default_total_major: str = "") -> list[FundingPart]:
    try:
        rows = json.loads(raw or "[]")
        if not isinstance(rows, list) or len(rows) > 8:
            raise ValueError("funding_parts")
        expense_currency = normalize_currency_code(currency_code) if rows else ""
        parts = []
        for item in rows:
            account_currency = normalize_currency_code(item["account_currency"])
            if normalize_currency_code(item["expense_currency"]) != expense_currency:
                raise ValueError("expense_currency_mismatch")
            exp_amt, acct_amt = _resolve_part_amounts(rows, item, expense_currency, account_currency, default_total_major)
            parts.append(FundingPart(
                component_id=item["component_id"], account_public_id=item["account_public_id"],
                account_row_version=item["account_row_version"],
                expense_amount_minor=major_amount_to_minor(exp_amt, expense_currency),
                account_amount_minor=major_amount_to_minor(acct_amt, account_currency),
                expense_currency_code=expense_currency, account_currency_code=account_currency,
                included_in_opening=item.get("included_in_opening", False),
            ))
        return parts
    except (ValueError, TypeError, KeyError, ValidationError, AppError) as exc:
        raise AppError("invalid_request", "请核对每项付款的账户、币种和金额。原输入已保留。", status_code=422) from exc


def parse_refund_destinations(db, auth, raw, currency_code):
    return [RefundDestination(account_public_id=part.account_public_id, account_row_version=part.account_row_version,
        original_amount_minor=part.expense_amount_minor, received_amount_minor=part.account_amount_minor)
        for part in parse_funding(db, ledger_id=auth.ledger_id, actor_account_id=auth.account_id,
            raw=raw, currency_code=currency_code)] or None


def review_funding_values(db, auth, raw, currency_code):
    parse_funding(db, ledger_id=auth.ledger_id, actor_account_id=auth.account_id, raw=raw, currency_code=currency_code)
    rows = json.loads(raw or "[]")
    for row in rows:
        account = get_account(db, ledger_id=auth.ledger_id, actor_account_id=auth.account_id, public_id=row["account_public_id"])
        row["account_row_version"] = account.row_version
    return json.dumps(rows, ensure_ascii=False)


def funding_form_context(db: Session, request: Request, ledger_id: str, values: dict | None) -> dict:
    auth = getattr(request.state, "web_session_auth", None)
    return {"funding_accounts": funding_options(db, auth) if auth and auth.ledger_id == ledger_id else [],
        "funding_json": (values or {}).get("funding_json", "[]")}
