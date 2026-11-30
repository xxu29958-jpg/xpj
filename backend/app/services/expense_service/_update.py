"""Update / lifecycle: field edits, batch updates, confirm, reject, undo-reject."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import case, update
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import Expense
from app.schemas import ExpenseUpdateRequest
from app.services.cleanup_service import cleanup_after_confirm
from app.services.currency_binding_service import (
    authorize_currency_metadata_write,
    resolve_write_capability,
)
from app.services.duplicate_service import clear_duplicate_references_to
from app.services.expense_accounting_time_service import refresh_legacy_expense_time
from app.services.expense_funding_service import apply_funding_correction, funding_money_identity
from app.services.expense_revision_service import record_confirmation_revision
from app.services.expense_service._field_mutation import apply_expense_fields_to_claimed_row
from app.services.expense_service._helpers import (
    _ensure_pending_expense_can_confirm,
)
from app.services.expense_service._ocr_facts import (
    choices_match_current_ocr_fact,
    has_proven_no_diff_ocr_version_chain,
)
from app.services.expense_service._query import get_expense, resolve_expense
from app.services.expense_split_service import validate_current_expense_split_allocation
from app.services.optimistic_concurrency import claim_row_with_token
from app.services.original_text_feedback_service import record_original_text_feedback
from app.services.pending_suggestion_service import record_category_choice
from app.services.recognition_choice_service import record_time_choice
from app.services.recognition_field_service import record_field_choices
from app.services.recognition_miss_service import record_unmatched_saves, saved_readings
from app.services.resource_audit import record_resource_action
from app.services.soft_delete_policy import SOFT_DELETE_RETENTION
from app.services.tag_service import sync_expense_tags
from app.services.time_service import now_utc

__all__ = [
    "confirm_expense",
    "reject_expense",
    "undo_reject_expense",
    "update_expense",
]


def _claim_expense_for_update(
    db: Session,
    *,
    expense_id: int,
    tenant_id: str,
    expected_row_version: int,
    claimed_at: datetime,
    field_choices=None,
    time_choice=None,
) -> Expense:
    """ADR-0038 atomic optimistic-concurrency claim for ``PATCH /api/expenses/{id}``.

    Atomically sets ``updated_at = claimed_at`` only when the row's
    ``(id, tenant_id, status = pending, row_version)``
    matches the client's snapshot. ``rowcount == 0`` disambiguates:
    missing / non-editable row → ``expense_not_found`` 404; else →
    ``state_conflict`` 409. The claim becomes part of the same
    transaction the business-logic updates commit, so stale writes
    never reach the row.

    tz normalisation lives in ``optimistic_concurrency.row_version_predicate``.
    """
    rowcount = claim_row_with_token(
        db,
        Expense,
        pk_id=expense_id,
        tenant_id=tenant_id,
        expected_row_version=expected_row_version,
        set_values={"updated_at": claimed_at},
        extra_where=(Expense.status == "pending",),
        synchronize_session=False,
    )
    if rowcount != 1:
        db.expire_all()
        current = resolve_expense(db, tenant_id, expense_id)
        if current is None or current.status == "rejected":
            raise AppError("expense_not_found", status_code=404)
        if current.status == "confirmed":
            raise AppError("expense_correction_required", status_code=409)
        if has_proven_no_diff_ocr_version_chain(
            db,
            current,
            from_row_version=expected_row_version,
            to_row_version=current.row_version,
        ) and choices_match_current_ocr_fact(
            db,
            current,
            field_choices=field_choices,
            time_choice=time_choice,
        ):
            rebased = claim_row_with_token(
                db,
                Expense,
                pk_id=expense_id,
                tenant_id=tenant_id,
                expected_row_version=current.row_version,
                set_values={"updated_at": claimed_at},
                extra_where=(Expense.status == "pending",),
                synchronize_session=False,
            )
            if rebased == 1:
                db.expire_all()
                return get_expense(db, expense_id, tenant_id)
        raise AppError("state_conflict", status_code=409)
    db.expire_all()
    return get_expense(db, expense_id, tenant_id)


def update_expense(
    db: Session,
    expense_id: int,
    tenant_id: str,
    payload: ExpenseUpdateRequest,
    *,
    commit: bool = True,
    actor_account_id: int | None = None,
) -> Expense:
    # ADR-0038: atomic UPDATE WHERE id, tenant_id, status, updated_at =
    # expected. Race-rejected at the DB layer (rowcount=0 → 404/409),
    # so two clients that both read the same updated_at can't both
    # silently overwrite the row.
    #
    # ADR-0042 §4.5: ``commit=False`` lets the idempotent PATCH route fold the
    # idempotency-key claim, this OCC claim + field edits, and the
    # ``mark_idempotency_succeeded`` flip into a SINGLE ``db.commit()`` — so
    # "mutation committed but key not recorded" (and the inverse) can't happen.
    # The other 3 callers (/web edit, category recat, pending-review bulk) keep
    # the default and commit per-row.
    authorize_currency_metadata_write(db)
    expense = _claim_expense_for_update(
        db,
        expense_id=expense_id,
        tenant_id=tenant_id,
        expected_row_version=payload.expected_row_version,
        claimed_at=now_utc(),
        field_choices=payload.recognition_field_choices,
        time_choice=payload.recognition_time_choice,
    )
    amount_before = expense.amount_cents
    original_before = funding_money_identity(expense)
    category_before, merchant_before = expense.category, expense.merchant
    readings_before = saved_readings(expense)

    apply_expense_fields_to_claimed_row(
        db,
        expense=expense,
        tenant_id=tenant_id,
        payload=payload,
    )
    apply_funding_correction(db, expense=expense, before_money=original_before,
        payload=payload, actor_account_id=actor_account_id)
    if expense.amount_cents != amount_before:
        validate_current_expense_split_allocation(db, expense=expense)
    if payload.category is not None:
        record_category_choice(db, expense=expense, previous_category=category_before, previous_merchant=merchant_before,
            actor_account_id=actor_account_id, choice=payload.category_choice, decision_public_id=payload.category_decision_public_id)
    time_recorded = record_time_choice(db, expense=expense, choice=payload.recognition_time_choice, actor_account_id=actor_account_id)
    fields_recorded = record_field_choices(db, expense=expense, choices=payload.recognition_field_choices, actor_account_id=actor_account_id)
    record_unmatched_saves(db, expense=expense, before=readings_before, actor_account_id=actor_account_id,
        recorded_fields=fields_recorded | ({"expense_time"} if time_recorded else set()))
    record_original_text_feedback(db, expense=expense, annotations=payload.original_text_feedback, actor_account_id=actor_account_id)

    if commit:
        db.commit()
        db.refresh(expense)
    else:
        # Caller (idempotent PATCH route) owns the commit: it still needs the
        # edits flushed so a follow-on read in the same transaction sees them.
        db.flush()
    return expense


def _claim_pending_confirmation(
    db: Session,
    *,
    expense_id: int,
    tenant_id: str,
    expected_row_version: int,
) -> tuple[Expense, bool]:
    if expected_row_version == 0:
        raise AppError("state_conflict", status_code=409)
    expense = get_expense(db, expense_id, tenant_id)
    if expense.status == "confirmed":
        return expense, False
    if expense.status != "pending":
        raise AppError("expense_not_found", status_code=404)
    _ensure_pending_expense_can_confirm(expense)
    validate_current_expense_split_allocation(db, expense=expense)
    db.flush()
    now = now_utc()
    claimed = claim_row_with_token(
        db,
        Expense,
        pk_id=expense_id,
        tenant_id=tenant_id,
        expected_row_version=expected_row_version,
        set_values={"status": "confirmed", "confirmed_at": now, "updated_at": now},
        extra_where=(Expense.status == "pending", Expense.amount_cents.is_not(None)),
        synchronize_session=False,
    )
    if claimed == 1:
        db.expire_all()
        return get_expense(db, expense_id, tenant_id), True
    db.expire_all()
    latest = get_expense(db, expense_id, tenant_id)
    if latest.status == "confirmed":
        return latest, False
    if latest.status == "pending":
        _ensure_pending_expense_can_confirm(latest)
        if has_proven_no_diff_ocr_version_chain(
            db,
            latest,
            from_row_version=expected_row_version,
            to_row_version=latest.row_version,
        ):
            rebased = claim_row_with_token(
                db,
                Expense,
                pk_id=expense_id,
                tenant_id=tenant_id,
                expected_row_version=latest.row_version,
                set_values={"status": "confirmed", "confirmed_at": now, "updated_at": now},
                extra_where=(Expense.status == "pending", Expense.amount_cents.is_not(None)),
                synchronize_session=False,
            )
            if rebased == 1:
                db.expire_all()
                return get_expense(db, expense_id, tenant_id), True
        raise AppError("state_conflict", status_code=409)
    raise AppError("expense_not_found", status_code=404)


def _publish_confirmation(
    db: Session,
    expense: Expense,
    *,
    actor_account_id: int | None,
    actor_device_id: int | None,
    commit: bool,
    funding=(),
) -> Expense:
    """Publish confirmation before cleanup; deferred callers own that first commit."""
    refresh_legacy_expense_time(db, expense)
    sync_expense_tags(db, expense)
    from app.services.learning_service import close_active_decisions_for_subject

    # Confirming an automatically prefilled field is not an explicit category verdict.

    close_active_decisions_for_subject(
        db,
        tenant_id=expense.tenant_id,
        subject_kind="expense",
        subject_id=expense.id,
    )
    from app.services.expense_confirmation_funding import resolve_confirmation_funding
    from app.services.expense_funding_service import publish_expense_funding

    funding = resolve_confirmation_funding(db, expense=expense, selections=funding, actor_account_id=actor_account_id)
    publish_expense_funding(db, expense=expense, parts=funding, actor_account_id=actor_account_id)
    record_confirmation_revision(
        db,
        expense,
        actor_account_id=actor_account_id,
        actor_device_id=actor_device_id,
    )
    if not commit:
        db.flush()
        return expense
    from app.services.expense_funding_service import expense_funding_account_ids
    from app.services.goal_debt_repayment_achievement import stage_debt_goal_achievements
    stage_debt_goal_achievements(db, account_ids=expense_funding_account_ids(db, expense.id))
    db.commit()
    db.refresh(expense)
    cleanup_after_confirm(db, expense)
    return expense


def confirm_expense(
    db: Session,
    expense_id: int,
    tenant_id: str,
    *,
    expected_row_version: int,
    actor_account_id: int | None = None,
    actor_device_id: int | None = None,
    commit: bool = True,
    funding=(),
) -> Expense:
    """ADR-0038 PR-2b: confirm with optimistic concurrency.

    Idempotency on terminal states is preserved: confirming an already
    ``confirmed`` row returns 200 with a known nonzero token. An unknown
    zero basis cannot start a new command; accepted keys replay in the caller.
    A stale snapshot against a still-``pending`` row → 409 ``state_conflict``
    via the DB-level ``row_version = expected`` predicate, unless every
    intervening step is a proven zero-diff OCR revision chain, in which case one
    conditional rebase claim against the latest ``row_version`` is attempted.

    ADR-0042: ``commit=False`` lets the idempotent confirm route fold the
    key claim + this status flip + ``mark_idempotency_succeeded`` into ONE
    commit (§4.5). After that financial commit, the caller delegates to the same
    ``cleanup_after_confirm`` owner used here; cleanup publishes its own durable
    request and result in separate transactions.
    """
    resolve_write_capability(db)
    expense, newly_confirmed = _claim_pending_confirmation(
        db,
        expense_id=expense_id,
        tenant_id=tenant_id,
        expected_row_version=expected_row_version,
    )
    if not newly_confirmed:
        if funding:
            raise AppError("expense_correction_required", "消费已确认，请从付款来源补充或更正。", status_code=409)
        return expense
    if expense.status != "confirmed":
        raise AppError("server_error", status_code=500)
    return _publish_confirmation(
        db,
        expense,
        actor_account_id=actor_account_id,
        actor_device_id=actor_device_id,
        commit=commit,
        funding=funding,
    )


def reject_expense(
    db: Session,
    expense_id: int,
    tenant_id: str,
    *,
    expected_row_version: int,
    commit: bool = True,
    cleanup_duplicate_references: bool = True,
) -> Expense:
    """Reject with OCC; an already rejected row requires its current reviewed token.
    Stale requests fail with 409. ``commit=False`` lets the caller own the
    transaction, including any deferred duplicate-reference cleanup.
    """
    resolve_write_capability(db)
    if expected_row_version == 0:
        raise AppError("state_conflict", status_code=409)
    now = now_utc()
    rowcount = claim_row_with_token(
        db,
        Expense,
        pk_id=expense_id,
        tenant_id=tenant_id,
        expected_row_version=expected_row_version,
        set_values={"status": "rejected", "rejected_at": now, "updated_at": now},
        extra_where=(Expense.status == "pending",),
        synchronize_session=False,
    )
    if rowcount != 1:
        db.expire_all()
        existing = get_expense(db, expense_id, tenant_id)
        if existing.status == "rejected":
            if existing.row_version != expected_row_version:
                raise AppError("state_conflict", status_code=409)
            return existing
        if existing.status == "confirmed":
            raise AppError("expense_reversal_required", status_code=409)
        if existing.status == "pending":
            raise AppError("state_conflict", status_code=409)
        raise AppError("expense_not_found", status_code=404)

    db.expire_all()
    expense = get_expense(db, expense_id, tenant_id)
    if cleanup_duplicate_references:
        clear_duplicate_references_to(db, tenant_id=tenant_id, duplicate_of_id=expense.id)
    # v1.2 ops: rejected → no UI shows suggestions for this expense
    # again either; close them.
    from app.services.learning_service import close_active_decisions_for_subject

    close_active_decisions_for_subject(
        db,
        tenant_id=tenant_id,
        subject_kind="expense",
        subject_id=expense.id,
    )
    if commit:
        db.commit()
        db.refresh(expense)
    else:
        db.flush()
    return expense


def undo_reject_expense(
    db: Session,
    expense_id: int,
    tenant_id: str,
    expected_row_version: int,
    *,
    actor_account_id: int | None = None,
) -> Expense:
    """ADR-0038 undo: restore a recently-rejected expense within retention window.

    The submission or Web caller owns commit/rollback of the restored row and audit.

    Atomic ``UPDATE WHERE id, tenant_id, status='rejected',
    rejected_at >= cutoff, row_version = expected_row_version`` + ``rowcount=1``
    判定避免 SELECT-then-write race(memory feedback_adr_implementation
    _atomicity)。rowcount=0 → 404 (already restored / never rejected /
    past 5min window / cross-tenant / **stale undo for a row that's been
    re-rejected since the banner was shown**).

    The OCC token (expected_row_version) is the v1.3 PR-A addition. Without
    it, a stale /undo request from a cached banner could un-do a NEW reject
    the user just made: T0 reject A → T+3s undo → T+10s re-reject A (this
    time intentionally) → T+15s stale /undo arrives → server sees
    status='rejected' AND rejected_at>=cutoff and undoes the **second**
    reject (the intentional one). The token-check rejects this because A's
    updated_at was bumped by the second reject.

    Restore values: confirmed rows return to ``confirmed``; all others return
    to ``pending``. ``rejected_at`` is cleared, ``updated_at`` moves forward,
    and audit action ``undo`` is appended.

    **Child-resource /undo contract (ADR-0040)**: undo ONLY flips the parent
    Expense row. Splits, items, suggestion decisions, bill_split invitations
    and item-level acknowledge-mismatch are not rolled back; restoring the
    child subtree would be new ADR-covered behavior.

    **ABA (resolved, ADR-0041)**: the CAS token here is the monotonic
    ``row_version`` int (``WHERE row_version = expected``), which strictly
    increments per guarded UPDATE. This closes the old ``updated_at`` ABA
    window — two operations within ~15ms could write equal ``updated_at``
    values and defeat the OCC check; an integer that only ever goes up can't.
    """
    resolve_write_capability(db)
    now = now_utc()
    cutoff = now - SOFT_DELETE_RETENTION
    stmt = (
        update(Expense)
        .where(Expense.id == expense_id)
        .where(Expense.tenant_id == tenant_id)
        .where(Expense.status == "rejected")
        .where(Expense.rejected_at.is_not(None))
        .where(Expense.rejected_at >= cutoff)
        .where(Expense.row_version == expected_row_version)
        .values(
            status=case(
                (Expense.confirmed_at.is_not(None), "confirmed"),
                else_="pending",
            ),
            rejected_at=None,
            updated_at=now,
            row_version=Expense.row_version + 1,
        )
    )
    result = db.execute(stmt)
    if result.rowcount != 1:
        # 不区分 not_found / past_window / never_rejected / stale_token:
        # 四种状态下 row 都不再 undo-able,暴露区别给客户端 = 暴露 ledger
        # 内部状态 + 也无法给用户决策 (无论哪种原因, 都得让用户重新看一眼
        # 最新状态)。OCC stale_token 走同一 404 而不是 409 是因为在 retention
        # 窗口外/外 tenant 等场景下区分意义不大,统一 404 = "refetch 最新状态"。
        raise AppError("expense_not_found", status_code=404)
    db.expire_all()
    expense = get_expense(db, expense_id, tenant_id)
    record_resource_action(
        db,
        ledger_id=tenant_id,
        action="undo",
        resource_type="expense",
        resource_public_id=expense.public_id,
        actor_account_id=actor_account_id,
    )
    db.flush()
    return expense
