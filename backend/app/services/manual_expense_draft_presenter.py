"""Read-only draft binding and original creation acknowledgement for Web."""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Expense
from app.services.dataset_authority_service import read_dataset_authority
from app.services.expense_service import read_manual_creation_receipt
from app.services.manual_expense_receipt import (
    _manual_request_fingerprint,
    read_manual_creation_receipt_and_fingerprint,
)
from app.tenants import AuthContext


def manual_draft_scope(db: Session, auth: AuthContext) -> dict[str, str]:
    authority = read_dataset_authority(db)
    return {
        "datasetId": authority.dataset_id,
        "clientGeneration": authority.client_generation,
        "accountId": auth.account_public_id,
        "ledgerId": auth.ledger_id,
        "deviceId": auth.device_public_id,
    }


def manual_creation_ack(scope: dict[str, str], client_ref: str, receipt) -> dict:
    return {"scope": scope, "clientRef": client_ref,
        "originalTarget": {"expenseId": receipt.id, "rowVersion": receipt.row_version},
        "uploadMaxBytes": get_settings().max_upload_size_bytes}


def manual_receipt_check_payload(
    *,
    status: str,
    verify_href: str,
    original_href: str = "",
    return_href: str = "",
    return_label: str = "",
    checked_values: str = "",
    request_fingerprint: str | None = None,
    funding_accounts: list[Any] | None = None,
    time_form: dict[str, Any] | None = None,
    initial_values: dict[str, str] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "status": status,
        "verifyHref": verify_href,
        "originalHref": original_href,
        "returnHref": return_href,
        "returnLabel": return_label,
        "checkedValues": checked_values,
        "requestFingerprint": request_fingerprint or "",
    }
    if funding_accounts is not None:
        payload["fundingAccounts"] = funding_accounts
    if time_form is not None:
        payload["timeForm"] = time_form
    if initial_values is not None:
        payload["initialValues"] = initial_values
    return payload


def manual_request_fingerprint(payload) -> str:
    return _manual_request_fingerprint(payload)


def read_manual_receipt_with_fingerprint(
    db: Session, *, tenant_id: str, device_id: int, client_ref: str
) -> tuple[Any, str | None]:
    return read_manual_creation_receipt_and_fingerprint(
        db, tenant_id=tenant_id, device_id=device_id, client_ref=client_ref
    )


def _extract_device_client_ref(auth: AuthContext | None, expense: Expense) -> str | None:
    if auth is None or auth.ledger_id != expense.tenant_id or expense.source != "手动记账":
        return None
    prefix = f"{auth.device_id}:"
    key = expense.draft_idempotency_key or ""
    if not key.startswith(prefix):
        return None
    client_ref = key[len(prefix):]
    return client_ref if re.fullmatch(r"[0-9a-f]{32}", client_ref) else None


def manual_draft_ack(db: Session, auth: AuthContext | None, expense: Expense) -> dict | None:
    client_ref = _extract_device_client_ref(auth, expense)
    if client_ref is None or auth is None:
        return None
    receipt = read_manual_creation_receipt(
        db, tenant_id=auth.ledger_id, device_id=auth.device_id, client_ref=client_ref
    )
    if receipt is None or receipt.id != expense.id:
        return None
    return manual_creation_ack(manual_draft_scope(db, auth), client_ref, receipt)


def manual_draft_receipt_check(db: Session, auth: AuthContext | None, expense: Expense) -> dict[str, str] | None:
    client_ref = _extract_device_client_ref(auth, expense)
    if client_ref is None or auth is None:
        return None
    receipt, stored_fp = read_manual_creation_receipt_and_fingerprint(
        db, tenant_id=auth.ledger_id, device_id=auth.device_id, client_ref=client_ref
    )
    if receipt is None or receipt.id != expense.id:
        return None
    return manual_receipt_check_payload(
        status="unproven",
        verify_href=f"/web/expenses/new/result?ledger_id={auth.ledger_id}",
        original_href=f"/web/expenses/new?ledger_id={auth.ledger_id}#manual-{client_ref}",
        request_fingerprint=stored_fp,
    )
