"""Read-only expense lookups."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from datetime import date, datetime

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.ledger_scope import ledger_scoped_select
from app.models import Expense, ExpenseOffsetFact, LedgerLearningEvent
from app.schemas import (
    ConfirmedExpenseStreamItem,
    ConfirmedOffsetStreamProjection,
    ExpenseResponse,
)
from app.services.accounting_time_service import accounting_time_snapshot
from app.services.data_quality_service import uncategorized_expense_category_predicate
from app.services.expense_offset_summary import expense_financial_summary
from app.services.expense_query import (  # noqa: F401 — re-exported
    get_expense,
    resolve_expense,
    resolve_expense_for_mutation,
)
from app.services.expense_response_service import (
    expenses_to_responses,
    parse_one_off_category,
)
from app.services.expense_search_query import matches_expense_search
from app.services.spending_contract_service import (
    confirmed_stream_query,
)

__all__ = [
    "fetch_expense_row_version_in_status",
    "filtered_confirmed_stream",
    "get_expense",
    "ledger_has_any_expense",
    "ledger_records_other_currency",
    "list_confirmed",
    "list_expenses_by_ids",
    "list_pending",
    "list_recent_merchants",
    "resolve_expense",
    "resolve_expense_for_mutation",
]


def ledger_has_any_expense(db: Session, tenant_id: str) -> bool:
    """Cheap predicate: does this ledger have *any* expense row ever (any status)?

    Drives the /web dashboard first-day onboarding branch — a brand-new ledger
    with zero lifetime expenses gets directional guidance (where to add the first
    receipt) instead of a screen full of zeros. Lifetime (not this-month) scope is
    deliberate: a ledger that had expenses last month but none this month is NOT
    first-day, so the month-scoped ``confirmed_count`` / ``pending_count`` already
    in the dashboard payload can't answer this. ``LIMIT 1`` keeps it an existence
    probe, not a count over the whole table.
    """
    return (
        db.scalar(
            ledger_scoped_select(Expense, tenant_id)
            .with_only_columns(Expense.id)
            .limit(1)
        )
        is not None
    )


def ledger_records_other_currency(db: Session, tenant_id: str, currency_code: str) -> bool:
    """Display-only predicate: does this ledger hold money in any currency other than [currency_code]?

    Web summaries name their currency code only when it tells the reader something:
    the ledger records more than one currency (expenses or their refunds), or the
    page totals are shown in a currency the records were not kept in. Amounts and
    their sources are untouched. One ``EXISTS`` statement covers both tables.
    """

    return bool(db.scalar(select(or_(
        ledger_scoped_select(Expense, tenant_id).with_only_columns(Expense.id).where(or_(
            Expense.original_currency_code != currency_code, Expense.home_currency_code != currency_code,
        )).exists(),
        ledger_scoped_select(ExpenseOffsetFact, tenant_id).with_only_columns(ExpenseOffsetFact.id).where(or_(
            ExpenseOffsetFact.original_currency_code != currency_code,
            ExpenseOffsetFact.home_currency_code != currency_code,
        )).exists(),
    ))))


def fetch_expense_row_version_in_status(
    db: Session, *, expense_id: int, tenant_id: str, status: str
) -> int | None:
    """ADR-0041: return the row's ``row_version`` if it's in [status] under
    [tenant_id], else None. Used by ``/web/pending`` to seed the undo banner's
    hidden ``expected_row_version`` form field — without it the banner POSTs a
    body the server can't validate.

    Combines "is it still rejected?" with "what's its CAS token?" in one query
    so the ownership check and token read stay consistent (no TOCTOU between the
    predicate and a separate token fetch)."""
    return db.scalar(
        ledger_scoped_select(Expense, tenant_id)
        .with_only_columns(Expense.row_version)
        .where(Expense.id == expense_id)
        .where(Expense.status == status)
        .limit(1)
    )


def list_pending(db: Session, tenant_id: str) -> list[Expense]:
    return list(
        db.scalars(
            ledger_scoped_select(Expense, tenant_id)
            .where(Expense.status == "pending")
            .order_by(Expense.created_at.desc(), Expense.id.desc())
        )
    )


def _recent_merchant_snapshot_rows(
    db: Session, tenant_id: str, limit: int
) -> list[tuple[str, str | None, str | None]]:
    merchant_expr = func.trim(Expense.merchant)
    ts_expr = func.coalesce(Expense.expense_time, Expense.confirmed_at, Expense.created_at)
    ranked_merchants = (
        ledger_scoped_select(Expense, tenant_id)
        .with_only_columns(
            merchant_expr.label("merchant"),
            ts_expr.label("sort_ts"),
            Expense.id.label("sort_id"),
            func.row_number()
            .over(partition_by=merchant_expr, order_by=(ts_expr.desc(), Expense.id.desc()))
            .label("rn"),
        )
        .where(Expense.status == "confirmed", Expense.merchant.is_not(None), merchant_expr != "")
        .subquery()
    )
    top_merchants = (
        select(
            ranked_merchants.c.merchant,
            func.row_number()
            .over(order_by=(ranked_merchants.c.sort_ts.desc(), ranked_merchants.c.sort_id.desc()))
            .label("m_rank"),
        )
        .where(ranked_merchants.c.rn == 1)
        .order_by(ranked_merchants.c.sort_ts.desc(), ranked_merchants.c.sort_id.desc())
        .limit(limit)
        .cte("top_recent_merchants")
    )
    target_expense_ids = (
        ledger_scoped_select(Expense, tenant_id)
        .with_only_columns(Expense.id)
        .where(
            Expense.status == "confirmed",
            Expense.merchant.is_not(None),
            merchant_expr.in_(select(top_merchants.c.merchant)),
        )
    )
    ranked_events = (
        ledger_scoped_select(LedgerLearningEvent, tenant_id)
        .with_only_columns(
            LedgerLearningEvent.subject_id.label("subject_id"),
            LedgerLearningEvent.after_payload.label("after_payload"),
            func.row_number()
            .over(partition_by=LedgerLearningEvent.subject_id, order_by=LedgerLearningEvent.id.desc())
            .label("rn"),
        )
        .where(
            LedgerLearningEvent.subject_kind == "expense",
            LedgerLearningEvent.subject_id.in_(target_expense_ids),
            LedgerLearningEvent.signal_type == "category_suggestion",
            LedgerLearningEvent.event_type != "withdraw",
        )
        .subquery()
    )
    return list(
        db.execute(
            select(top_merchants.c.merchant, Expense.category, ranked_events.c.after_payload)
            .join(
                Expense,
                and_(
                    Expense.tenant_id == tenant_id,
                    Expense.status == "confirmed",
                    Expense.merchant.is_not(None),
                    merchant_expr == top_merchants.c.merchant,
                ),
            )
            .outerjoin(
                ranked_events,
                and_(ranked_events.c.subject_id == Expense.id, ranked_events.c.rn == 1),
            )
            .order_by(top_merchants.c.m_rank.asc(), ts_expr.desc(), Expense.id.desc())
        ).all()
    )


def list_recent_merchants(
    db: Session, tenant_id: str, *, limit: int = 8
) -> list[dict[str, str]]:
    if limit <= 0:
        return []
    rows = _recent_merchant_snapshot_rows(db, tenant_id, limit)
    if not rows:
        return []
    order: list[str] = []
    seen_merchants: set[str] = set()
    category_by_merchant: dict[str, str] = {}
    for raw_merchant, raw_category, after_payload in rows:
        merchant = str(raw_merchant)
        if merchant not in seen_merchants:
            seen_merchants.add(merchant)
            order.append(merchant)
        if merchant in category_by_merchant:
            continue
        row_cat = (raw_category or "").strip() or "其他"
        marked = parse_one_off_category(after_payload)
        if marked is None or (marked != "*" and marked != row_cat):
            category_by_merchant[merchant] = row_cat
    return [
        {"merchant": merchant, "category": category_by_merchant.get(merchant, "")}
        for merchant in order
    ]


def list_expenses_by_ids(
    db: Session, *, tenant_id: str, expense_ids: list[int]
) -> list[Expense]:
    """Fetch ledger-scoped expenses by primary key ids.

    Cross-ledger ids are silently filtered out (caller decides how to surface
    that via len() comparison). The order of results is not guaranteed.
    """
    if not expense_ids:
        return []
    return list(
        db.scalars(
            ledger_scoped_select(Expense, tenant_id).where(Expense.id.in_(expense_ids))
        )
    )


def list_confirmed(
    db: Session,
    *,
    tenant_id: str,
    page: int = 1,
    page_size: int = 50,
    month: str | None = None,
    category: str | None = None,
    tag: str | None = None,
    timezone_name: str | None = None,
    missing_category: bool = False,
    missing_accounting_date: bool = False,
    query_text: str = "",
) -> tuple[list[ConfirmedExpenseStreamItem], int]:
    page = max(page, 1)
    page_size = min(max(page_size, 1), 200)

    stream = _confirmed_stream_locator_query(
        tenant_id=tenant_id,
        month=None if missing_accounting_date else month,
        category=category,
        tag=tag,
        timezone_name=timezone_name,
    )
    if missing_accounting_date:
        stream = select(stream).where(
            stream.c.entry_kind == "expense", stream.c.stream_date.is_(None),
        ).subquery("undated_confirmed")
    if missing_category:
        stream = select(stream).where(
            stream.c.entry_kind == "expense",
            uncategorized_expense_category_predicate(stream.c.category),
        ).subquery("uncategorized_confirmed")
    if query_text.strip():
        matching_roots = ledger_scoped_select(Expense, tenant_id).with_only_columns(Expense.id).where(
            matches_expense_search(db, tenant_id, query_text.strip()))
        stream = select(stream).where(stream.c.root_expense_id.in_(matching_roots)).subquery("searched_confirmed")
    total = int(db.scalar(select(func.count()).select_from(stream)) or 0)
    locators = list(
        db.execute(
            select(stream)
            .order_by(
                stream.c.stream_date.desc(),
                stream.c.sort_time.desc(),
                stream.c.sort_id.desc(),
                stream.c.entry_kind.desc(),
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).mappings()
    )
    return _confirmed_stream_entries(db, tenant_id=tenant_id, locators=locators), total


def filtered_confirmed_stream(
    db: Session,
    *,
    tenant_id: str,
    month: str | None = None,
    category: str | None = None,
    tag: str | None = None,
    timezone_name: str | None = None,
) -> list[ConfirmedExpenseStreamItem]:
    stream = _confirmed_stream_locator_query(
        tenant_id=tenant_id,
        month=month,
        category=category,
        tag=tag,
        timezone_name=timezone_name,
    )
    locators = list(
        db.execute(
            select(stream).order_by(
                stream.c.stream_date.desc(),
                stream.c.sort_time.desc(),
                stream.c.sort_id.desc(),
                stream.c.entry_kind.desc(),
            )
        ).mappings()
    )
    return _confirmed_stream_entries(db, tenant_id=tenant_id, locators=locators)


def _confirmed_stream_locator_query(
    *,
    tenant_id: str,
    month: str | None,
    category: str | None,
    tag: str | None,
    timezone_name: str | None,
):
    return confirmed_stream_query(
        tenant_id=tenant_id,
        month=month,
        category=category,
        tag=tag,
        timezone_name=timezone_name,
    )


def _confirmed_stream_entries(
    db: Session,
    *,
    tenant_id: str,
    locators: list[Mapping[str, object]],
) -> list[ConfirmedExpenseStreamItem]:
    if not locators:
        return []
    roots, offsets = _stream_source_rows(
        db,
        tenant_id=tenant_id,
        locators=locators,
    )
    response_by_id, offsets_by_expense_id = _expense_entry_context(
        db,
        tenant_id=tenant_id,
        roots=roots,
    )

    items: list[ConfirmedExpenseStreamItem] = []
    for locator in locators:
        root_id = int(locator["root_expense_id"])
        root = roots[root_id]
        offset = (
            offsets[int(locator["offset_id"])]
            if locator["entry_kind"] == "offset"
            else None
        )
        items.append(
            _stream_entry(
                root,
                response_by_id[root_id],
                offsets_by_expense_id[root_id],
                offset=offset,
                stream_date=locator["stream_date"],
                stream_sort_time=locator["sort_time"],
                stream_sort_id=int(locator["sort_id"]),
            )
        )
    return items


def _stream_source_rows(
    db: Session,
    *,
    tenant_id: str,
    locators: list[Mapping[str, object]],
) -> tuple[dict[int, Expense], dict[int, ExpenseOffsetFact]]:
    root_ids = {int(row["root_expense_id"]) for row in locators}
    roots = {
        expense.id: expense
        for expense in db.scalars(
            select(Expense)
            .where(Expense.tenant_id == tenant_id)
            .where(Expense.id.in_(root_ids))
        )
    }
    offset_ids = {
        int(row["offset_id"])
        for row in locators
        if row["entry_kind"] == "offset"
    }
    offsets = {
        offset.id: offset
        for offset in db.scalars(
            select(ExpenseOffsetFact)
            .where(ExpenseOffsetFact.tenant_id == tenant_id)
            .where(ExpenseOffsetFact.id.in_(offset_ids))
        )
    }
    return roots, offsets


def _expense_entry_context(
    db: Session,
    *,
    tenant_id: str,
    roots: dict[int, Expense],
) -> tuple[dict[int, ExpenseResponse], dict[int, list[ExpenseOffsetFact]]]:
    response_by_id = {
        response.id: response
        for response in expenses_to_responses(
            db,
            tenant_id=tenant_id,
            expenses=list(roots.values()),
        )
    }
    offsets_by_expense_id: dict[int, list[ExpenseOffsetFact]] = defaultdict(list)
    if roots:
        active_offsets = db.scalars(
            select(ExpenseOffsetFact)
            .where(ExpenseOffsetFact.tenant_id == tenant_id)
            .where(ExpenseOffsetFact.expense_id.in_(roots))
            .where(ExpenseOffsetFact.status == "active")
        )
        for offset in active_offsets:
            offsets_by_expense_id[offset.expense_id].append(offset)
    return response_by_id, offsets_by_expense_id


def _stream_entry(
    root: Expense,
    response: ExpenseResponse,
    active_offsets: list[ExpenseOffsetFact],
    *,
    offset: ExpenseOffsetFact | None,
    stream_date: date | None,
    stream_sort_time: datetime,
    stream_sort_id: int,
) -> ConfirmedExpenseStreamItem:
    summary = expense_financial_summary(root, active_offsets)
    return ConfirmedExpenseStreamItem(
        entry_kind="offset" if offset is not None else "expense",
        stream_date=stream_date,
        stream_sort_time=stream_sort_time,
        stream_sort_id=stream_sort_id,
        stream_amount_cents=(
            0
            if offset is not None and offset.kind == "reversal"
            else -offset.amount_cents
            if offset is not None
            else 0
            if summary.status == "reversed"
            else int(root.amount_cents or 0)
        ),
        root=response,
        offset=_offset_stream_projection(offset) if offset is not None else None,
        lineage_status=summary.status,
        lineage_home_net_cents=summary.lineage_home_net_cents,
    )


def _offset_stream_projection(
    offset: ExpenseOffsetFact,
) -> ConfirmedOffsetStreamProjection:
    return ConfirmedOffsetStreamProjection(
        public_id=offset.public_id,
        kind=offset.kind,
        amount_cents=offset.amount_cents,
        original_amount_minor=offset.original_amount_minor,
        original_currency_code=offset.original_currency_code,
        home_currency_code=offset.home_currency_code,
        category=offset.category,
        exchange_rate_to_cny=offset.exchange_rate_to_cny,
        exchange_rate_date=offset.exchange_rate_date,
        exchange_rate_source=offset.exchange_rate_source,
        accounting_time=accounting_time_snapshot(offset),
    )
