"""v1.2 follow-up — append-only learning-table retention cleanup.

Three of the v1.2 tables (``algorithm_decisions`` /
``ledger_learning_events`` / ``ocr_facts``) grow monotonically. ADR-0037
flagged this as a known debt; the resolution mirrors the
``budget_advisor_audit_logs.retention_days`` pattern from v1.1:

* Each row carries a ``retention_days`` value (default 180).
* This module's functions delete rows whose ``created_at +
  retention_days`` (or ``extracted_at + retention_days`` for
  ``ocr_facts``) has already elapsed.
* ``retention_days == 0`` means "keep forever" — useful for the
  small number of decisions / facts the owner has flagged as
  historically interesting.

Two safety rules different from the budget audit table:

* ``algorithm_decisions`` rows in ``status='active'`` are NEVER
  pruned, regardless of age — the suggestion is still being shown
  to the user and removing it under their nose is the wrong
  behaviour. Only terminal rows with no surviving feedback or
  supersession references are candidates.
* Each call processes at most ``batch_size`` rows so a giant
  ledger doesn't block the request loop while pruning. The cleanup
  is idempotent; running it twice does nothing extra.

This module commits its own transaction(s) inside the helper. Callers
(e.g. a scheduled task) just call it; rollback / partial-failure
recovery is the next call's job.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import and_, case, cast, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql.elements import ColumnElement

from app.models import AlgorithmDecision, Expense, LedgerLearningEvent, OcrFact
from app.services.time_service import ensure_utc, now_utc

_DEFAULT_BATCH = 500
_MAX_BATCH = 5000


@dataclass(frozen=True)
class CleanupReport:
    """Per-table count of rows actually deleted in this invocation."""

    algorithm_decisions: int
    ledger_learning_events: int
    ocr_facts: int

    @property
    def total(self) -> int:
        return (
            self.algorithm_decisions
            + self.ledger_learning_events
            + self.ocr_facts
        )


def _clamp_batch(batch_size: int) -> int:
    return max(1, min(int(batch_size or _DEFAULT_BATCH), _MAX_BATCH))


def _expired(
    threshold: datetime, anchor: datetime | None, retention_days: int
) -> bool:
    if retention_days <= 0:
        return False
    when = ensure_utc(anchor)
    if when is None:
        return False
    return when + timedelta(days=int(retention_days)) <= threshold


def _unreferenced_decision() -> ColumnElement[bool]:
    """Retained feedback and supersession history keep their parent readable."""
    from app.services.recognition_decision_service import recognition_adoption_predicates

    predecessor = aliased(AlgorithmDecision)
    return ~select(LedgerLearningEvent.id).where(
        LedgerLearningEvent.tenant_id == AlgorithmDecision.tenant_id,
        LedgerLearningEvent.decision_id == AlgorithmDecision.id,
    ).exists() & ~select(predecessor.id).where(
        predecessor.tenant_id == AlgorithmDecision.tenant_id,
        predecessor.superseded_by_id == AlgorithmDecision.id,
    ).exists() & ~select(LedgerLearningEvent.id).where(*recognition_adoption_predicates()).correlate(AlgorithmDecision).exists()


def cleanup_expired_algorithm_decisions(
    db: Session,
    *,
    tenant_id: str | None = None,
    now: datetime | None = None,
    batch_size: int = _DEFAULT_BATCH,
) -> int:
    """Delete unreferenced terminal decisions past their retention.

    ``tenant_id=None`` is the cron / scheduler default — walks every
    tenant. Route handlers MUST pass the current admin's tenant to
    avoid cross-tenant data mutation (PR #124 codex review found this
    as a real leak in the v1.2 maintenance endpoints).
    """

    threshold = now or now_utc()
    stmt = (
        select(AlgorithmDecision)
        .where(AlgorithmDecision.retention_days > 0)
        .where(_unreferenced_decision())
        # All terminal statuses are eligible — superseded (newer
        # version replaced it), withdrawn (algo-version rollback),
        # accepted (user said yes), dismissed (user said no /
        # subject lifecycle closed). Active rows are never pruned.
        .where(
            AlgorithmDecision.status.in_(
                ("superseded", "withdrawn", "accepted", "dismissed")
            )
        )
        .order_by(AlgorithmDecision.created_at.asc())
        .limit(_clamp_batch(batch_size))
    )
    if tenant_id is not None:
        stmt = stmt.where(AlgorithmDecision.tenant_id == tenant_id)
    rows = list(db.scalars(stmt))
    expired = [
        row for row in rows
        if _expired(threshold, row.created_at, row.retention_days)
    ]
    for row in expired:
        db.delete(row)
    if expired:
        db.commit()
    return len(expired)


def cleanup_expired_learning_events(
    db: Session,
    *,
    tenant_id: str | None = None,
    now: datetime | None = None,
    batch_size: int = _DEFAULT_BATCH,
) -> int:
    """Delete learning events past their retention. Events linked to an
    ``active`` decision are pruned with everything else — the decision
    row keeps living, just without the historical reaction trail.

    See ``cleanup_expired_algorithm_decisions`` for the tenant_id
    contract.
    """

    threshold = now or now_utc()
    stmt = (
        select(LedgerLearningEvent)
        .where(LedgerLearningEvent.retention_days > 0)
        .where(_prunable_learning_event())
        .order_by(LedgerLearningEvent.created_at.asc(), LedgerLearningEvent.id.asc())
        .limit(_clamp_batch(batch_size))
    )
    if tenant_id is not None:
        stmt = stmt.where(LedgerLearningEvent.tenant_id == tenant_id)
    rows = list(db.scalars(stmt))
    expired = [
        row for row in rows
        if _expired(threshold, row.created_at, row.retention_days)
    ]
    for row in expired:
        db.delete(row)
    if expired:
        db.commit()
    return len(expired)


def cleanup_expired_ocr_facts(
    db: Session,
    *,
    tenant_id: str | None = None,
    now: datetime | None = None,
    batch_size: int = _DEFAULT_BATCH,
) -> int:
    """Delete unreferenced OCR facts past their retention. Anchors on
    ``extracted_at`` because that's the user-visible "when did OCR run"
    timestamp; ``created_at`` is identical for normal paths but the
    distinction matters when a row is backfilled.

    See ``cleanup_expired_algorithm_decisions`` for the tenant_id
    contract.
    """

    threshold = now or now_utc()
    stmt = (
        select(OcrFact)
        .where(OcrFact.retention_days > 0)
        .where(_unreferenced_ocr_fact())
        .order_by(OcrFact.extracted_at.asc())
        .limit(_clamp_batch(batch_size))
    )
    if tenant_id is not None:
        stmt = stmt.where(OcrFact.tenant_id == tenant_id)
    rows = list(db.scalars(stmt))
    expired = [
        row for row in rows
        if _expired(threshold, row.extracted_at, row.retention_days)
    ]
    for row in expired:
        db.delete(row)
    if expired:
        db.commit()
    return len(expired)


def _jsonb_after_payload(col) -> ColumnElement:
    return cast(
        case((func.pg_input_is_valid(col, "jsonb"), col), else_="{}"),
        JSONB,
    )


def _prunable_learning_event() -> ColumnElement[bool]:
    """Keep active one-off category choices and tombstones over older one-off rows."""
    payload = _jsonb_after_payload(LedgerLearningEvent.after_payload)
    later, prior = aliased(LedgerLearningEvent), aliased(LedgerLearningEvent)
    prior_payload = _jsonb_after_payload(prior.after_payload)
    expense_exists = (
        select(Expense.id)
        .where(
            Expense.tenant_id == LedgerLearningEvent.tenant_id,
            Expense.id == LedgerLearningEvent.subject_id,
        )
        .correlate(LedgerLearningEvent)
        .exists()
    )
    has_later_choice = (
        select(later.id)
        .where(
            later.tenant_id == LedgerLearningEvent.tenant_id,
            later.subject_kind == "expense",
            later.subject_id == LedgerLearningEvent.subject_id,
            func.coalesce(later.signal_type, "") == "category_suggestion",
            func.coalesce(later.event_type, "") != "withdraw",
            later.id > LedgerLearningEvent.id,
        )
        .correlate(LedgerLearningEvent)
        .exists()
    )
    has_prior_one_off = (
        select(prior.id)
        .where(
            prior.tenant_id == LedgerLearningEvent.tenant_id,
            prior.subject_kind == "expense",
            prior.subject_id == LedgerLearningEvent.subject_id,
            func.coalesce(prior.signal_type, "") == "category_suggestion",
            func.coalesce(prior.event_type, "") != "withdraw",
            prior.id < LedgerLearningEvent.id,
            func.coalesce(prior_payload["_category_intent"].astext, "") == "one_off",
        )
        .correlate(LedgerLearningEvent)
        .exists()
    )
    protected = and_(
        LedgerLearningEvent.subject_kind == "expense",
        func.coalesce(LedgerLearningEvent.signal_type, "") == "category_suggestion",
        func.coalesce(LedgerLearningEvent.event_type, "") != "withdraw",
        expense_exists,
        ~has_later_choice,
        or_(
            func.coalesce(payload["_category_intent"].astext, "") == "one_off",
            has_prior_one_off,
        ),
    )
    return protected.is_not(True)


def _unreferenced_ocr_fact() -> ColumnElement[bool]:
    """Keep referenced evidence and its current successor, never revive old feedback."""
    payload = _jsonb_after_payload(LedgerLearningEvent.after_payload)
    referenced, newest = aliased(OcrFact), aliased(OcrFact)
    current_id = select(newest.id).where(
        newest.tenant_id == OcrFact.tenant_id, newest.expense_id == OcrFact.expense_id,
        newest.raw_text.is_not(None), newest.raw_text != "",
    ).order_by(newest.extracted_at.desc(), newest.id.desc()).limit(1).correlate(OcrFact).scalar_subquery()
    return ~select(LedgerLearningEvent.id).join(referenced,
        (referenced.tenant_id == LedgerLearningEvent.tenant_id)
        & (referenced.expense_id == LedgerLearningEvent.subject_id)
        & (referenced.public_id == payload["evidence_public_id"].astext),
    ).where(
        LedgerLearningEvent.tenant_id == OcrFact.tenant_id,
        LedgerLearningEvent.subject_kind == "expense",
        LedgerLearningEvent.subject_id == OcrFact.expense_id,
        LedgerLearningEvent.signal_type.in_(("recognition_time_choice", "recognition_field_choice", "original_text_feedback")),
        payload["source"].astext == "image",
        or_(referenced.id == OcrFact.id, OcrFact.id == current_id),
    ).exists()


def cleanup_expired_learning_tables(
    db: Session,
    *,
    tenant_id: str | None = None,
    now: datetime | None = None,
    batch_size: int = _DEFAULT_BATCH,
) -> CleanupReport:
    """Run all three table cleanups in sequence and return totals.

    See ``cleanup_expired_algorithm_decisions`` for the tenant_id
    contract — None = scheduler/cron (every tenant), value = scoped
    to that tenant.
    """

    # Expired feedback must release its reference before its parent can go.
    events = cleanup_expired_learning_events(
        db, tenant_id=tenant_id, now=now, batch_size=batch_size
    )
    return CleanupReport(
        algorithm_decisions=cleanup_expired_algorithm_decisions(
            db, tenant_id=tenant_id, now=now, batch_size=batch_size
        ),
        ledger_learning_events=events,
        ocr_facts=cleanup_expired_ocr_facts(
            db, tenant_id=tenant_id, now=now, batch_size=batch_size
        ),
    )


__all__ = [
    "CleanupReport",
    "cleanup_expired_algorithm_decisions",
    "cleanup_expired_learning_events",
    "cleanup_expired_learning_tables",
    "cleanup_expired_ocr_facts",
]
