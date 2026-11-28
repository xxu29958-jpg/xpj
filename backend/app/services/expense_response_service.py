"""HTTP response assembly for expenses."""

from __future__ import annotations

import json
from collections.abc import Iterable

from sqlalchemy.orm import Session

from app.ledger_scope import ledger_scoped_select
from app.models import Expense, LedgerLearningEvent, OcrFact
from app.schemas import BackgroundTaskResponse, ExpenseResponse
from app.schemas._recognition_time import RecognitionTimeResponse
from app.services.accounting_time_service import accounting_time_snapshot
from app.services.background_task_response import task_response_dicts
from app.services.learning_service import read_ocr_facts
from app.services.recognition_field_service import recognition_fields, review_fields
from app.services.recognition_time_service import recognition_amount_notes, recognition_time


def _load_payload_dict(raw_payload: str | None) -> dict[str, object] | None:
    try:
        payload = json.loads(raw_payload or "{}")
    except (TypeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def parse_one_off_category(raw_payload: str | None) -> str | None:
    payload = _load_payload_dict(raw_payload)
    if payload is None or payload.get("_category_intent") != "one_off":
        return None
    return str(payload.get("_selected_category") or payload.get("category") or "").strip() or "*"


def _event_source_row_version(payload: dict[str, object]) -> int:
    ctx = payload.get("_source_context")
    ver = ctx.get("row_version") if isinstance(ctx, dict) else None
    return int(ver) if isinstance(ver, int) and not isinstance(ver, bool) else 0


def is_reusable_recent_category(
    expense_id: int, row_cat: str, one_off_map: dict[int, str]
) -> bool:
    marked = one_off_map.get(expense_id)
    return marked is None or (marked != "*" and marked != row_cat)


def _match_versioned_one_off(
    rows: list[tuple[int | None, str | None]], max_ver_by_id: dict[int, int]
) -> dict[int, str]:
    seen_ids: set[int] = set()
    superseded_future: set[int] = set()
    one_off: dict[int, str] = {}
    for subject_id, after_payload in rows:
        if subject_id is None or int(subject_id) in seen_ids:
            continue
        eid = int(subject_id)
        payload = _load_payload_dict(after_payload)
        if payload is None:
            continue
        if _event_source_row_version(payload) > max_ver_by_id[eid]:
            superseded_future.add(eid)
            continue
        seen_ids.add(eid)
        marked = parse_one_off_category(after_payload)
        if marked is not None:
            one_off[eid] = marked
    for eid in superseded_future - seen_ids:
        one_off[eid] = "*"
    return one_off


def expense_one_off_categories_by_id(
    db: Session, *, tenant_id: str, expenses: Iterable[Expense]
) -> dict[int, str]:
    max_ver_by_id = {
        int(item.id): int(item.row_version or 1)
        for item in expenses
        if item.tenant_id == tenant_id and item.status == "confirmed" and item.id is not None
    }
    if not max_ver_by_id:
        return {}
    rows = db.execute(
        ledger_scoped_select(LedgerLearningEvent, tenant_id)
        .with_only_columns(LedgerLearningEvent.subject_id, LedgerLearningEvent.after_payload)
        .where(
            LedgerLearningEvent.subject_kind == "expense",
            LedgerLearningEvent.subject_id.in_(list(max_ver_by_id)),
            LedgerLearningEvent.signal_type == "category_suggestion",
            LedgerLearningEvent.event_type != "withdraw",
        )
        .order_by(LedgerLearningEvent.id.desc())
    ).all()
    return _match_versioned_one_off(rows, max_ver_by_id)


def expense_to_response(
    db: Session,
    *,
    tenant_id: str,
    expense: Expense,
    ocr_facts_by_id: dict[int, OcrFact] | None = None,
    fx_tasks_by_id: dict[int, BackgroundTaskResponse] | None = None,
    notification_times_by_id: dict[str, RecognitionTimeResponse] | None = None,
    one_off_by_id: dict[int, str] | None = None,
) -> ExpenseResponse:
    dto = ExpenseResponse.model_validate(expense)
    dto.accounting_time = accounting_time_snapshot(expense)
    if fx_tasks_by_id is None:
        fx_tasks_by_id = expense_fx_tasks_by_id(db, tenant_id=tenant_id, expenses=[expense])
    dto.fx_task = fx_tasks_by_id.get(expense.id)
    if ocr_facts_by_id is None:
        ocr_facts_by_id = read_ocr_facts(db, tenant_id=tenant_id, expenses=[expense])
    if one_off_by_id is None:
        one_off_by_id = expense_one_off_categories_by_id(db, tenant_id=tenant_id, expenses=[expense])
    row_cat = (expense.category or "").strip() or "其他"
    dto.category_one_off = (
        expense.status == "confirmed"
        and expense.id is not None
        and not is_reusable_recent_category(int(expense.id), row_cat, one_off_by_id)
    )
    fact = ocr_facts_by_id.get(int(expense.id))
    dto.raw_text = fact.raw_text if fact is not None else None
    dto.recognition_time = recognition_time(fact, notification=(notification_times_by_id or {}).get(expense.public_id))
    dto.recognition_notes = recognition_amount_notes(fact)
    dto.recognition_fields = review_fields(fact, recognition_fields(fact))
    return dto


def expenses_to_responses(
    db: Session,
    *,
    tenant_id: str,
    expenses: Iterable[Expense],
) -> list[ExpenseResponse]:
    rows = list(expenses)
    ocr_facts_by_id = read_ocr_facts(db, tenant_id=tenant_id, expenses=rows)
    fx_tasks_by_id = expense_fx_tasks_by_id(db, tenant_id=tenant_id, expenses=rows)
    one_off_by_id = expense_one_off_categories_by_id(db, tenant_id=tenant_id, expenses=rows)
    return [
        expense_to_response(
            db,
            tenant_id=tenant_id,
            expense=expense,
            ocr_facts_by_id=ocr_facts_by_id,
            fx_tasks_by_id=fx_tasks_by_id,
            one_off_by_id=one_off_by_id,
        )
        for expense in rows
    ]


def expense_fx_tasks_by_id(
    db: Session, *, tenant_id: str, expenses: Iterable[Expense],
) -> dict[int, BackgroundTaskResponse]:
    from app.services.pending_fx_task_service import current_pending_expense_fx_tasks

    rows = [expense for expense in expenses if expense.tenant_id == tenant_id and expense.status == "pending"]
    tasks = current_pending_expense_fx_tasks(db, tenant_id=tenant_id, expenses=rows)
    responses = task_response_dicts(db, list(tasks.values()), tenant_id=tenant_id)
    return {item["source_expense_id"]: BackgroundTaskResponse.model_validate(item)
            for item in responses if item["source_expense_id"] is not None}


def expense_ocr_facts_by_id(
    db: Session,
    *,
    tenant_id: str,
    expenses: Iterable[Expense],
) -> dict[int, OcrFact]:
    return read_ocr_facts(db, tenant_id=tenant_id, expenses=list(expenses))
