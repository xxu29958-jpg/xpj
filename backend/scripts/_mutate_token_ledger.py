"""Structured risk ledger for the mutate-token-coverage audit.

This is the data + schema half of the ADR-0038 mutate-token lane;
:file:`_audit_mutate_token_coverage.py` is the logic half that imports
this module and gates CI. It is deliberately NOT named ``_audit_*`` so
the release-audit aggregator does not run it as a standalone lane and
the generic allowlist-reason lane does not double-scan it. The entries
here are validated by :func:`validate_ledger`, which the coverage lane
calls — with checks far stricter than the free-text reason lane:
controlled ``reason_code`` / ``owner`` / ``risk`` vocabularies,
``touched_tables`` cross-checked against the live ``__tablename__``
rows, and a reason_code↔touched_tables consistency rule that makes a
false "read-only" claim impossible to express.

Each entry answers, for one mutating route that does NOT carry an
``expected_row_version`` token: why is the exemption safe, who owns it,
how risky is it, when must it be re-reviewed, and which tables does it
actually write. See ADR-0038.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

# --- Controlled vocabularies ------------------------------------------------

# reason_code is the reviewed invariant, not free text: it names *why*
# the route needs no optimistic-concurrency token.
REASON_CODES: frozenset[str] = frozenset(
    {
        "create_row",            # inserts a brand-new row; no prior version exists
        "append_only_fact",      # appends to an append-only log / event table
        "terminal_flag_flip",    # flips a status/archived flag; state machine guards races
        "upsert_bucket",         # replaces a tenant/account-keyed bucket; single writer
        "batch_db_write",        # touches many rows; owns its own batch / preview contract
        "governance_action",     # permission-gated membership / invitation / role write
        "session_rotation",      # mints / rotates / consumes auth + identity rows
        "admin_single_writer",   # owner/admin single-writer edit/toggle (rename/rotate/extend/limits/ledger archive)
        "enqueue_task",          # inserts a background_tasks row; the worker does the real write
        "external_side_effect",  # writes filesystem / .env / network only — NO db row
        "read_only_compute",     # preview / computation — NO write at all
    }
)

# reason_codes whose routes write NO database row. For these
# touched_tables MUST be empty; for every other reason_code it MUST be
# non-empty. That pair of rules is the teeth: a route that writes a row
# cannot be parked as read_only_compute with no tables — the audit
# rejects the mismatch, so the "/web/import/preview said read-only but
# creates a batch" class of drift can no longer be expressed.
EMPTY_TABLE_REASON_CODES: frozenset[str] = frozenset(
    {"external_side_effect", "read_only_compute"}
)

# Owning subsystem (maps to a service / route family), so an exemption
# always has a clear "who reviews this".
OWNERS: frozenset[str] = frozenset(
    {
        "identity",
        "expenses",
        "imports",
        "rules",
        "recurring",
        "goals",
        "debts",
        "funds",
        "budget",
        "bill_split",
        "learning",
        "merchants",
        "maintenance",
        "owner_console",
        "exchange_rates",
        "saved_views",
        "reference_library",
        "tasks",
    }
)

RISKS: frozenset[str] = frozenset({"low", "medium", "high"})

# Review cadence is risk-tiered, not a fabricated per-route date: low is
# reviewed annually, medium semi-annually, high quarterly. The audit
# FAILS once a tier's date lapses, forcing the ledger to be re-walked
# instead of silently aging. Bump these forward when you do the review.
RISK_REVIEW_BY: dict[str, date] = {
    "low": date(2027, 5, 31),
    # 2026-12-01: defensively re-walked all 5 high / 42 medium routes through
    # their registered handlers, shared service invariants, and live table owners.
    "medium": date(2027, 5, 31),
    "high": date(2027, 2, 28),
}


@dataclass(frozen=True)
class Exempt:
    """One row of the mutate-token exemption risk ledger.

    Positional order is fixed so the entries below stay scannable:
    ``Exempt(reason_code, owner, touched_tables, risk="low")``.
    ``touched_tables`` are the real ``__tablename__`` rows the route is
    known to write (verified primary targets; not guaranteed to list
    every downstream cascade). ``review_by`` is derived from ``risk``.
    """

    reason_code: str
    owner: str
    touched_tables: tuple[str, ...]
    risk: str = "low"

    @property
    def review_by(self) -> date:
        return RISK_REVIEW_BY[self.risk]


# Shared table-set constants keep entries on one line and DRY repeated
# blast radii. Every name is a SQLAlchemy ``__tablename__`` value and is
# cross-checked against the live metadata by :func:`validate_ledger`.
_PAIR_BIND = (
    "devices",
    "auth_tokens",
    "upload_links",
    "pairing_codes",
    "pairing_attempt_failures",
    "device_enrollment_attempts",
    "desktop_activation_attempts",
)
_DESKTOP_ACTIVATE = ("auth_tokens", "devices", "desktop_activation_attempts")
_BOOTSTRAP_OWNER = (
    "accounts",
    "ledgers",
    "ledger_members",
    "devices",
    "auth_tokens",
    "upload_links",
    "pairing_codes",
    "invitations",
    "bootstrap_secret_consumptions",
)
_INSTALLATION_OWNER_BOOTSTRAP = (
    "accounts",
    "ledgers",
    "ledger_members",
    "devices",
    "pairing_codes",
    "bootstrap_secret_consumptions",
    "installation_owner_claims",
)
_ACCEPT_INVITE = (
    "accounts",
    "devices",
    "auth_tokens",
    "device_enrollment_attempts",
    "ledger_members",
    "invitations",
    "ledger_audit_logs",
)
_SWITCH = ("auth_tokens", "devices")
_DEVICE_REVOKE = ("devices", "auth_tokens", "upload_links", "pairing_codes")
_DEVICE_CLEANUP = (
    "devices",
    "auth_tokens",
    "upload_links",
    "pairing_codes",
    "upload_link_daily_usage",
    "upload_link_remote_attempts",
)
_PUBLIC_UPLOAD = ("expenses", "background_tasks", "upload_link_daily_usage", "upload_link_remote_attempts")
_UPLOAD_LINKS = ("upload_links",)
_IMPORT_CREATE = ("csv_import_batches", "csv_import_rows")
_IMPORT_APPLY = (
    "expenses",
    "csv_import_batches",
    "csv_import_rows",
    "csv_import_events",
    "tags",
    "expense_tags",
    "background_tasks",
)
_RULES_APPLY = ("expenses", "expense_revisions", "rule_application_batches", "rule_application_changes")
_LEARNING_PRUNE = ("algorithm_decisions", "ledger_learning_events", "ocr_facts", "app_meta")
_SUGGESTION_EVENT = ("algorithm_decisions", "ledger_learning_events")
_ADVISOR_WRITE = ("budget_advisor_audit_logs", "budget_advisor_quota_locks", "app_meta")
_LEDGER_CREATE = ("ledgers", "ledger_members")
_LEDGER_ARCHIVE = ("ledgers", "ledger_audit_logs")
_OWNER_TRANSFER = ("ledger_members", "ledgers", "ledger_audit_logs")
_ALGO_DECISIONS = ("algorithm_decisions",)
_INCOME_PLAN = ("monthly_income_plans",)
_RECURRING = ("recurring_items",)
_MERCHANT_CATALOG = ("merchant_catalog",)
_BILL_SPLIT_TRANSITION = ("bill_split_invitations", "ledger_audit_logs")
_BILL_SPLIT_ACCEPT = (
    "bill_split_invitations",
    "expenses",
    "expense_revisions",
    "ledger_audit_logs",
    "debts",
)
_SPLIT_CHANGE_RESOLUTION = ("bill_split_change_proposals", "api_idempotency_keys")
_DASHBOARD = ("dashboard_card_preferences",)
_DEBTS = ("debts",)
_MEMBER_REPAYMENT_PROPOSAL = ("member_repayment_proposals",)
_REPAYMENT_DRAFTS = ("repayment_drafts",)

# Key format: ``"METHOD PATH"`` exactly as FastAPI registers it.
ALLOWLIST: dict[str, Exempt] = {
    # --- /api create routes (collection POST → new row, no prior version) ---
    "POST /api/auth/pair": Exempt("session_rotation", "identity", _PAIR_BIND, "medium"),
    "POST /api/auth/refresh": Exempt("session_rotation", "identity", ("auth_tokens",)),
    # Two-phase desktop credential: the only route that accepts a staged
    # desktop_pending proof. Promotes the staged row in place, supersedes the
    # predecessor with rotation grace, and commits the activation receipt.
    "POST /api/auth/desktop/activate": Exempt("session_rotation", "identity", _DESKTOP_ACTIVATE, "medium"),
    "POST /api/app/upload-screenshot": Exempt("create_row", "expenses", ("expenses",)),
    "POST /api/bootstrap/owner": Exempt("session_rotation", "identity", _BOOTSTRAP_OWNER, "medium"),
    "POST /api/bootstrap/installation-owner": Exempt(
        "session_rotation", "identity", _INSTALLATION_OWNER_BOOTSTRAP, "medium"
    ),
    "POST /api/bootstrap/pairing-codes": Exempt("create_row", "identity", ("pairing_codes",)),
    # ADR-0049 slice 1: external/manual Debt create. No prior row to version;
    # safe replay rests on the [[0042]] Idempotency-Key the route requires, not
    # an expected_row_version token.
    "POST /api/debts": Exempt("create_row", "debts", _DEBTS),
    # Original capture has no predecessor row; the original key/body claim and receipt commit together.
    "POST /api/debt-bills": Exempt("create_row", "debts", ("debt_bill_captures", "api_idempotency_keys")),
    # New account identity has no predecessor token. Existing Debt adoption
    # additionally carries and locks its reviewed Debt version in AccountCreate.
    "POST /api/funds/accounts": Exempt(
        "create_row", "funds",
        ("financial_accounts", "account_movements", "credit_facilities", "debts", "goals", "api_idempotency_keys"),
        "high",
    ),
    # ADR-0049 §D: debt-bill OCR transient parse — reads the uploaded screenshot,
    # runs the vision provider, returns suggested repayment terms to prefill the
    # create-debt form. Pure read-modify-emit: writes NO db row (the image is not
    # even stored — slice 1 is parse-only), so no expected_row_version token.
    "POST /api/debts/parse-bill": Exempt("read_only_compute", "debts", ()),
    # ADR-0049 slice 3: debtor proposes "I paid" (§3.2). Inserts a brand-new
    # pending proposal row — no prior version to fence; safe replay rests on the
    # [[0042]] Idempotency-Key the route requires + the one-pending partial UNIQUE
    # index. NOT fold-changing (a pending proposal is an intent, not a fact).
    "POST /api/debts/{public_id}/repayment-proposals": Exempt(
        "create_row", "debts", _MEMBER_REPAYMENT_PROPOSAL
    ),
    # ADR-0049 §杠杆③ (slice 3a): the NLS captures a repayment notification and posts a
    # brand-new PENDING RepaymentDraft row — no prior version to fence; safe replay rests
    # on the per-account content+identity dedup key (uq_repayment_drafts_idem over
    # tenant + created_by_account_id + key, issue #224 C3), not an
    # expected_row_version token. NOT fold-changing (a captured draft is a review intent,
    # not a Repayment fact — the confirm route below IS fold-changing and carries the token).
    "POST /api/repayment-drafts": Exempt("create_row", "debts", _REPAYMENT_DRAFTS),
    "POST /api/payment-captures": Exempt("create_row", "debts", ("payment_captures", "expenses", "repayment_drafts")),
    "POST /api/payment-captures/batch": Exempt("create_row", "debts", ("payment_captures", "expenses", "repayment_drafts")),
    # Locks the pending draft and shared original identity; creates only a pending expense.
    "POST /api/repayment-drafts/{public_id}/as-expense": Exempt("terminal_flag_flip", "debts",
        ("payment_captures", "repayment_drafts", "expenses", "api_idempotency_keys")),
    "POST /api/expenses/manual": Exempt("create_row", "expenses", ("expenses",)),
    # Explicit unused references have no predecessor version. The shared command
    # requires an idempotency key and keeps the original receipt; a duplicate
    # live/deleted name is rejected, never an implicit restore or rename.
    "POST /api/expenses/categories/preferences": Exempt(
        "create_row", "reference_library", ("category_preferences", "api_idempotency_keys", "ledger_audit_logs")
    ),
    "POST /api/tags": Exempt(
        "create_row", "reference_library", ("tags", "api_idempotency_keys", "ledger_audit_logs")
    ),
    "POST /web/reference/{kind}/create": Exempt(
        "create_row", "reference_library", ("category_preferences", "tags", "api_idempotency_keys", "ledger_audit_logs")
    ),
    "POST /api/expenses/notification-drafts": Exempt("create_row", "expenses", ("expenses",)),
    "POST /api/goals": Exempt("create_row", "goals", ("goals",)),
    "POST /api/imports/csv": Exempt("create_row", "imports", _IMPORT_CREATE),
    "POST /api/income-plans": Exempt("create_row", "budget", _INCOME_PLAN),
    "POST /api/invitations/preview": Exempt("read_only_compute", "identity", ()),
    "POST /api/invitations/accept": Exempt("session_rotation", "identity", _ACCEPT_INVITE, "medium"),
    "POST /api/ledgers": Exempt("create_row", "identity", _LEDGER_CREATE),
    "POST /api/ledgers/{ledger_id}/invitations": Exempt("create_row", "identity", ("invitations",)),
    # issue #65 slice 6a: owner-facing "My Devices" (app-token, owner-only). Same
    # operations + OCC-justification as the loopback /api/admin/devices entries
    # above, just account-owner-scoped instead of admin-scoped. Device rows have
    # no row_version: rename is a single-writer name update, revoke latches
    # revoked_at, pairing-codes mints a new row — none is fold-changing.
    "POST /api/ledgers/{ledger_id}/devices/{public_id}/rename": Exempt("admin_single_writer", "identity", ("devices",)),
    "POST /api/ledgers/{ledger_id}/devices/{public_id}/revoke": Exempt("terminal_flag_flip", "identity", _DEVICE_REVOKE, "medium"),
    # issue #65 slice A: owner-facing app-token twin of the loopback
    # /owner/devices/{public_id}/delete entry below. Hard-deletes a REVOKED
    # device, its auth/link rows and link throttle children, and clears terminal
    # recovery-pairing references — hence _DEVICE_CLEANUP, not _DEVICE_REVOKE. Device
    # has no row_version; the revoked-first precondition is re-asserted at delete
    # time, so there is no fold to fence → exempt.
    "POST /api/ledgers/{ledger_id}/devices/{public_id}/delete": Exempt("terminal_flag_flip", "identity", _DEVICE_CLEANUP, "medium"),
    "POST /api/ledgers/{ledger_id}/devices/pairing-codes": Exempt("create_row", "identity", ("pairing_codes",)),
    # Web self-service delegates to the exact same Account-scoped device commands.
    # Name updates have no financial predecessor; revoke/delete retain the shared
    # locked credential and terminal-state guards; pairing issues a new capability.
    # Account-owned labels: one shared writer, credential lifecycle lock, and
    # expected_name field CAS. A stale, different value returns 409; identical
    # assignment retries are harmless. No financial row/version is involved.
    "POST /api/settings/account": Exempt("admin_single_writer", "identity", ("accounts",)),
    "POST /web/settings/account/name": Exempt("admin_single_writer", "identity", ("accounts",)),
    # Ledger labels share one Owner command, credential/ledger locks and
    # expected_name CAS. Replays of the accepted label add no second audit.
    "POST /api/ledgers/{ledger_id}/name": Exempt("admin_single_writer", "identity", ("ledgers", "ledger_audit_logs")),
    "POST /web/family/name": Exempt("admin_single_writer", "identity", ("ledgers", "ledger_audit_logs")),
    "POST /owner/ledgers/{ledger_id}/name": Exempt("admin_single_writer", "owner_console", ("ledgers", "ledger_audit_logs")),
    "POST /web/settings/devices/{public_id}/rename": Exempt("admin_single_writer", "identity", ("devices",)),
    "POST /web/settings/devices/{public_id}/revoke": Exempt("terminal_flag_flip", "identity", _DEVICE_REVOKE, "medium"),
    "POST /web/settings/devices/{public_id}/delete": Exempt("terminal_flag_flip", "identity", _DEVICE_CLEANUP, "medium"),
    "POST /web/settings/devices/pairing-codes": Exempt("create_row", "identity", ("pairing_codes",)),
    "POST /api/merchants/aliases": Exempt("create_row", "merchants", ("merchant_aliases",)),
    "POST /api/merchants/catalog": Exempt("create_row", "merchants", _MERCHANT_CATALOG),
    "POST /api/merchants/aliases/{public_id}/undo": Exempt(
        "terminal_flag_flip", "merchants", ("merchant_aliases", "ledger_audit_logs")
    ),
    # A3 manual fixed-expense create inserts a brand-new recurring_items row.
    # There is no predecessor revision to fence; durable replay is owned by the
    # required Idempotency-Key in the shared recurring command service.
    "POST /api/recurring/items": Exempt("create_row", "recurring", _RECURRING),
    "POST /api/recurring/from-candidate": Exempt("create_row", "recurring", _RECURRING),
    "POST /api/rules/categories": Exempt("create_row", "rules", ("category_rules",)),
    "POST /api/rules/categories/{rule_id}/undo": Exempt(
        "terminal_flag_flip", "rules", ("category_rules", "ledger_audit_logs")
    ),
    "POST /u/{upload_key}": Exempt("create_row", "expenses", _PUBLIC_UPLOAD, "medium"),

    # --- /api admin devices / upload-links (account-scoped owner admin) ---
    "POST /api/admin/devices/{public_id}/rename": Exempt("admin_single_writer", "identity", ("devices",)),
    "POST /api/admin/devices/{public_id}/revoke": Exempt("terminal_flag_flip", "identity", _DEVICE_REVOKE, "medium"),
    "POST /api/admin/upload-links": Exempt("create_row", "identity", _UPLOAD_LINKS),
    "POST /api/admin/upload-links/{public_id}/revoke": Exempt("terminal_flag_flip", "identity", _UPLOAD_LINKS),
    "POST /api/admin/upload-links/{public_id}/rotate": Exempt("admin_single_writer", "identity", _UPLOAD_LINKS, "medium"),
    "POST /api/admin/upload-links/{public_id}/extend": Exempt("admin_single_writer", "identity", _UPLOAD_LINKS),

    # --- /api lifecycle terminal / append-only flows ---
    "POST /api/bill-splits/{public_id}/accept": Exempt("terminal_flag_flip", "bill_split", _BILL_SPLIT_ACCEPT, "medium"),
    "POST /api/bill-splits/{public_id}/reject": Exempt("terminal_flag_flip", "bill_split", _BILL_SPLIT_TRANSITION),
    "POST /api/bill-splits/{public_id}/cancel": Exempt("terminal_flag_flip", "bill_split", _BILL_SPLIT_TRANSITION),
    "POST /api/expenses/{expense_id}/suggestions/{decision_public_id}/accept": Exempt(
        "append_only_fact", "learning", _SUGGESTION_EVENT
    ),
    "POST /api/expenses/{expense_id}/suggestions/{decision_public_id}/reject": Exempt(
        "append_only_fact", "learning", _SUGGESTION_EVENT
    ),
    "POST /api/goals/{public_id}/archive": Exempt("terminal_flag_flip", "goals", ("goals",)),
    # ADR-0049 slice 3: debtor withdraws / creditor rejects a pending member
    # repayment proposal (§3.2). Each flips the single ``pending`` proposal to a
    # terminal status (withdrawn / rejected) via a guarded status check; not
    # fold-changing (no Repayment committed), so no expected_row_version. (CONFIRM
    # IS fold-changing and carries the token — it is auto-detected, not here.)
    "POST /api/debts/{public_id}/repayment-proposals/{proposal_public_id}/withdraw": Exempt(
        "terminal_flag_flip", "debts", _MEMBER_REPAYMENT_PROPOSAL
    ),
    "POST /api/debts/{public_id}/repayment-proposals/{proposal_public_id}/reject": Exempt(
        "terminal_flag_flip", "debts", _MEMBER_REPAYMENT_PROPOSAL
    ),
    # Shared split-change resolutions lock the agreement, check the party and
    # latch pending -> terminal. They preserve both debt balances and versions;
    # only the proposal state and the original idempotent receipt are written.
    "POST /api/debts/{public_id}/split-change-proposals/{proposal_public_id}/reject": Exempt(
        "terminal_flag_flip", "bill_split", _SPLIT_CHANGE_RESOLUTION
    ),
    "POST /api/debts/{public_id}/split-change-proposals/{proposal_public_id}/withdraw": Exempt(
        "terminal_flag_flip", "bill_split", _SPLIT_CHANGE_RESOLUTION
    ),
    "POST /web/debts/{public_id}/split-changes/{proposal_public_id}/reject": Exempt(
        "terminal_flag_flip", "bill_split", _SPLIT_CHANGE_RESOLUTION
    ),
    "POST /web/debts/{public_id}/split-changes/{proposal_public_id}/withdraw": Exempt(
        "terminal_flag_flip", "bill_split", _SPLIT_CHANGE_RESOLUTION
    ),
    # Same read owner as GET split-agreement; only the retained form is rendered.
    "POST /web/debts/{public_id}/split-agreement/preview": Exempt(
        "read_only_compute", "bill_split", ()
    ),
    # Web form twins of the API entries above (same shared command service;
    # the Idempotency-Key travels as a hidden per-render form field).
    "POST /web/debts": Exempt("create_row", "debts", _DEBTS),
    # Web adapter uses the same new-source claim and receipt as POST /api/debt-bills.
    "POST /web/debt-bills": Exempt("create_row", "debts", ("debt_bill_captures", "api_idempotency_keys")),
    "POST /web/debts/{public_id}/repayment-proposals": Exempt(
        "create_row", "debts", _MEMBER_REPAYMENT_PROPOSAL
    ),
    "POST /web/debts/{public_id}/repayment-proposals/{proposal_public_id}/withdraw": Exempt(
        "terminal_flag_flip", "debts", _MEMBER_REPAYMENT_PROPOSAL
    ),
    "POST /web/debts/{public_id}/repayment-proposals/{proposal_public_id}/reject": Exempt(
        "terminal_flag_flip", "debts", _MEMBER_REPAYMENT_PROPOSAL
    ),
    # ADR-0049 §杠杆③ (slice 3a): user dismisses a pending repayment draft. Flips the
    # status to a terminal ``dismissed`` via a ``SELECT ... FOR UPDATE`` + status guard
    # (the draft row serializes concurrent resolutions); commits no Repayment, so no
    # expected_row_version. (CONFIRM IS fold-changing — it records a Repayment and carries
    # the token — and is auto-detected as a carrier, not listed here.)
    "POST /api/repayment-drafts/{public_id}/dismiss": Exempt(
        "terminal_flag_flip", "debts", _REPAYMENT_DRAFTS
    ),
    "POST /api/recurring/items/{public_id}/archive": Exempt("terminal_flag_flip", "recurring", _RECURRING),
    "POST /api/tasks/{public_id}/cancel": Exempt("terminal_flag_flip", "tasks", ("background_tasks",)),

    # --- /api batch / maintenance / preview / advisor / session ---
    "POST /api/budget/advise": Exempt("append_only_fact", "budget", _ADVISOR_WRITE, "high"),
    "POST /api/imports/csv/{public_id}/apply": Exempt("batch_db_write", "imports", _IMPORT_APPLY, "medium"),
    "POST /api/ledgers/{ledger_id}/switch": Exempt("session_rotation", "identity", _SWITCH),
    # 218-E two-phase desktop switch: stages the client-derived desktop_pending
    # credential + its activation receipt (hard-superseding any stale staging);
    # replay safety rests on the attempt proof, not an expected_row_version token.
    "POST /api/ledgers/{ledger_id}/switch/prepare": Exempt(
        "session_rotation", "identity", _DESKTOP_ACTIVATE, "medium"
    ),
    "POST /api/maintenance/cleanup-ai-advisor-audit": Exempt(
        "batch_db_write", "maintenance", ("budget_advisor_audit_logs",)
    ),
    "POST /api/maintenance/cleanup-devices": Exempt("batch_db_write", "maintenance", _DEVICE_CLEANUP, "medium"),
    "POST /api/maintenance/cleanup-images": Exempt("batch_db_write", "maintenance", ("expenses",)),
    "POST /api/maintenance/cleanup-learning": Exempt("batch_db_write", "maintenance", _LEARNING_PRUNE, "medium"),
    "POST /api/maintenance/cleanup-orphans": Exempt("external_side_effect", "maintenance", ()),
    "POST /api/maintenance/cleanup-rejected": Exempt("batch_db_write", "maintenance", ("expenses",)),
    "POST /api/rules/apply-confirmed": Exempt("batch_db_write", "rules", _RULES_APPLY + ("api_idempotency_keys",), "medium"),
    "POST /api/rules/apply-pending": Exempt("batch_db_write", "rules", _RULES_APPLY + ("api_idempotency_keys",), "medium"),
    "POST /api/rules/apply-pending/preview": Exempt("read_only_compute", "rules", ()),
    "POST /api/rules/applications/{public_id}/rollback": Exempt("batch_db_write", "rules", _RULES_APPLY, "medium"),
    "POST /api/rules/preview": Exempt("read_only_compute", "rules", ()),

    # --- /api governance (permission-gated membership / invitations / rates) ---
    "POST /api/ledgers/{ledger_id}/invitations/{public_id}/revoke": Exempt(
        "governance_action", "identity", ("invitations",)
    ),
    "POST /api/ledgers/{ledger_id}/members/{member_id}/disable": Exempt(
        "governance_action", "identity", ("ledger_members", "ledger_audit_logs"), "medium"
    ),
    "POST /api/ledgers/{ledger_id}/members/{member_id}/role": Exempt(
        "governance_action", "identity", ("ledger_members", "ledger_audit_logs"), "medium"
    ),
    "POST /api/ledgers/{ledger_id}/members/{member_id}/transfer-owner": Exempt(
        "governance_action", "identity", _OWNER_TRANSFER, "high"
    ),

    # --- /api upsert / replace-all / lifecycle (tenant/account-keyed bucket) ---
    "PUT /api/dashboard/cards": Exempt("upsert_bucket", "budget", _DASHBOARD),

    # --- /web mutate forms / create / batch / terminal ---
    "POST /web/bill-splits/{public_id}/accept": Exempt("terminal_flag_flip", "bill_split", _BILL_SPLIT_ACCEPT, "medium"),
    "POST /web/bill-splits/{public_id}/cancel": Exempt("terminal_flag_flip", "bill_split", _BILL_SPLIT_TRANSITION),
    "POST /web/bill-splits/{public_id}/reject": Exempt("terminal_flag_flip", "bill_split", _BILL_SPLIT_TRANSITION),
    "POST /web/dashboard/cards/reset": Exempt("upsert_bucket", "budget", _DASHBOARD),
    "POST /web/dashboard/cards/save": Exempt("upsert_bucket", "budget", _DASHBOARD),
    "POST /web/family/invitations": Exempt("create_row", "identity", ("invitations",)),
    "POST /web/family/invitations/{public_id}/revoke": Exempt(
        "governance_action", "identity", ("invitations",)
    ),
    "POST /web/family/members/{member_id}/disable": Exempt(
        "governance_action", "identity", ("ledger_members", "ledger_audit_logs"), "medium"
    ),
    "POST /web/family/members/{member_id}/role": Exempt(
        "governance_action", "identity", ("ledger_members", "ledger_audit_logs"), "medium"
    ),
    "POST /web/family/members/{member_id}/transfer-owner": Exempt(
        "governance_action", "identity", _OWNER_TRANSFER, "high"
    ),
    "POST /web/goals/create": Exempt("create_row", "goals", ("goals",)),
    "POST /web/goals/{public_id}/archive": Exempt("terminal_flag_flip", "goals", ("goals",)),
    # 218-C4: debt-goal create stages a brand-new Goal + its frozen DebtGoalLink
    # batch in one transaction; no prior version exists, so no OCC token. The
    # six fold-changing siblings (links/target-date/review/archive/restore)
    # CARRY expected_row_version and are auto-detected carriers.
    "POST /web/debt-goals/create": Exempt("create_row", "goals", ("goals", "debt_goal_links")),
    "POST /web/import/preview": Exempt("create_row", "imports", _IMPORT_CREATE),
    # Deprecated compatibility submit: validates ledger write scope, discards
    # the legacy payload, and redirects to the server-owned batch upload.
    "POST /web/import/confirm": Exempt("read_only_compute", "imports", (), "medium"),
    "POST /web/import/{public_id}/apply": Exempt("batch_db_write", "imports", _IMPORT_APPLY, "medium"),
    "POST /web/income-plans/create": Exempt("create_row", "budget", _INCOME_PLAN),
    # ADR-0038 create_row: this creates a named query with no predecessor token.
    # Name uniqueness and the original actor/key receipt prevent replacement;
    # subsequent edits/deletes carry the existing SavedView row_version.
    "POST /web/saved-views": Exempt("create_row", "saved_views", ("saved_views", "api_idempotency_keys")),
    "POST /api/saved-views": Exempt("create_row", "saved_views", ("saved_views", "api_idempotency_keys")),
    "POST /web/merchants/catalog/create": Exempt("create_row", "merchants", _MERCHANT_CATALOG),
    "POST /web/merchants/aliases/create": Exempt("create_row", "merchants", ("merchant_aliases",)),
    "POST /web/merchants/aliases/{public_id}/undo": Exempt(
        "terminal_flag_flip", "merchants", ("merchant_aliases", "ledger_audit_logs")
    ),
    # Native Inbox capture creates a new pending expense after the selected
    # ledger's writer guard; there is no pre-existing row to version-fence.
    "POST /web/pending/upload": Exempt("create_row", "expenses", ("expenses",)),
    # Explicit review only reads the current pair and prepares a new browser
    # command. It writes neither Expense nor a receipt; the subsequent keep /
    # reject commands still consume their original OCC and idempotency key.
    "POST /web/duplicates/{expense_id}/decision": Exempt("read_only_compute", "expenses", ()),
    # 218-C5a: POST /web/pending/batch-reject 与 POST /web/review/bulk 现在携带
    # 页面快照 expected_row_version(fail-closed 409),schema 自动判定为 carrier,
    # 不再占用 batch_db_write 豁免。
    "POST /web/recurring/create": Exempt("create_row", "recurring", _RECURRING),
    "POST /web/recurring/confirm-candidate": Exempt("create_row", "recurring", _RECURRING),
    "POST /web/recurring/{public_id}/archive": Exempt("terminal_flag_flip", "recurring", _RECURRING),
    "POST /web/rules/applications/{public_id}/rollback": Exempt("batch_db_write", "rules", _RULES_APPLY, "medium"),
    "POST /web/rules/apply-confirmed": Exempt("batch_db_write", "rules", _RULES_APPLY + ("api_idempotency_keys",), "medium"),
    "POST /web/rules/apply-pending": Exempt("batch_db_write", "rules", _RULES_APPLY + ("api_idempotency_keys",), "medium"),
    "POST /web/rules/create": Exempt("create_row", "rules", ("category_rules",)),
    "POST /web/rules/{rule_id}/undo": Exempt(
        "terminal_flag_flip", "rules", ("category_rules", "ledger_audit_logs")
    ),
    # --- /owner console (loopback-only admin / single-writer / batch) ---
    "POST /owner/ai-advisor/confirmation": Exempt("external_side_effect", "owner_console", (), "medium"),
    # Runtime choices use the protected file's atomic read/merge/publish lock;
    # model changes revoke consent, and confirmation checks its saved revision.
    "POST /owner/ai-advisor/settings": Exempt("external_side_effect", "owner_console", (), "medium"),
    # Explicit fixed-sample model request; does not read or mutate financial rows.
    "POST /owner/ai-advisor/test": Exempt("external_side_effect", "owner_console", (), "medium"),
    "POST /owner/algorithm-versions/withdraw": Exempt("batch_db_write", "learning", _ALGO_DECISIONS, "medium"),
    # Local owner sets one ledger/type/version/axis key by atomic upsert; no financial row is edited.
    "POST /owner/algorithm-versions/policy": Exempt("admin_single_writer", "learning", ("app_meta",), "medium"),
    # Locks the original event and appends one withdrawal; retries do not edit or duplicate it.
    "POST /owner/algorithm-versions/withdraw-feedback": Exempt("append_only_fact", "learning", ("ledger_learning_events",), "medium"),
    "POST /owner/devices/{public_id}/delete": Exempt("terminal_flag_flip", "owner_console", _DEVICE_CLEANUP, "medium"),
    "POST /owner/devices/{public_id}/rename": Exempt("admin_single_writer", "owner_console", ("devices",)),
    "POST /owner/devices/{public_id}/revoke": Exempt("terminal_flag_flip", "owner_console", _DEVICE_REVOKE),
    # ADR-0027: idempotent upsert of the ECB reference-rate bucket (keyed by
    # source/home/currency/date). Two writers (daily scheduler + this loopback
    # trigger) but no row_version to guard — concurrency safety rests on the
    # upsert being idempotent (same data either way), not on single-writer.
    "POST /owner/fx/refresh": Exempt("upsert_bucket", "exchange_rates", ("fx_rates",)),
    # Save-and-fetch also writes the same reference cache; it never writes an ExchangeRate or financial fact.
    "POST /owner/fx/settings": Exempt("upsert_bucket", "exchange_rates", ("fx_rates",)),
    "POST /api/exchange-rates/reference": Exempt("upsert_bucket", "exchange_rates", ("fx_rates",)),
    "POST /web/budget-advise/rates/reference": Exempt("upsert_bucket", "exchange_rates", ("fx_rates",)),
    "POST /owner/learning-maintenance/dismiss-decision": Exempt(
        "terminal_flag_flip", "learning", _ALGO_DECISIONS
    ),
    "POST /owner/learning-maintenance/run": Exempt("batch_db_write", "learning", _LEARNING_PRUNE, "medium"),
    "POST /owner/ledgers": Exempt("create_row", "owner_console", _LEDGER_CREATE),
    # ADR-0038 PR-D (原 PR-A.1): /owner loopback single-admin reversible toggle,
    # already atomic UPDATE WHERE archived_at — admin_single_writer fits better
    # than terminal_flag_flip (no concurrent writer to guard against on loopback).
    "POST /owner/ledgers/{ledger_id}/archive": Exempt("admin_single_writer", "owner_console", _LEDGER_ARCHIVE, "medium"),
    "POST /owner/ledgers/{ledger_id}/unarchive": Exempt("admin_single_writer", "owner_console", _LEDGER_ARCHIVE),
    "POST /owner/pairing": Exempt("create_row", "owner_console", ("pairing_codes",)),
    # Inspection creates a read-only task. Disposal/continuation freezes exact
    # candidates once per original parent; cancel only requests cooperative stop.
    # Identity serialization, conditional task claims and per-file snapshot/ref
    # checks guard this work; no mutable financial row or row-version token exists.
    "POST /owner/originals/inspect": Exempt("enqueue_task", "maintenance", ("background_tasks",)),
    "POST /owner/originals/tasks/{public_id}/{action}": Exempt("enqueue_task", "maintenance", ("background_tasks",), "high"),
    "POST /owner/settings/{settings_group}": Exempt("external_side_effect", "owner_console", ()),
    # Protected runtime file publication, with explicit cleanup impact consent;
    # these routes do not delete rows or change issued link expiry timestamps.
    "POST /owner/settings/uploads": Exempt("external_side_effect", "owner_console", ()),
    "POST /owner/settings/maintenance": Exempt("external_side_effect", "owner_console", (), "medium"),
    # Explicitly confirmed, bounded retention cleanup through the existing domain
    # commands. Devices recheck eligibility under the identity lifecycle lock;
    # AI rows use their own stored retention window. No editable row-version fact.
    "POST /owner/settings/maintenance/run": Exempt(
        "batch_db_write", "maintenance", _DEVICE_CLEANUP + ("budget_advisor_audit_logs",), "medium",
    ),
    "POST /owner/upload-links": Exempt("create_row", "owner_console", _UPLOAD_LINKS),
    "POST /owner/upload-links/{public_id}/delete": Exempt("terminal_flag_flip", "owner_console", _UPLOAD_LINKS),
    "POST /owner/upload-links/{public_id}/limits": Exempt("admin_single_writer", "owner_console", _UPLOAD_LINKS),
    "POST /owner/upload-links/{public_id}/revoke": Exempt("terminal_flag_flip", "owner_console", _UPLOAD_LINKS),
    "POST /owner/upload-links/{public_id}/rotate": Exempt("admin_single_writer", "owner_console", _UPLOAD_LINKS, "medium"),
    "POST /owner/upload-links/{public_id}/extend": Exempt("admin_single_writer", "owner_console", _UPLOAD_LINKS),
}


def validate_entries(entries: dict[str, Exempt], real_table_names: set[str]) -> list[str]:
    """Return human-readable problems with ``entries``; empty list == OK.

    Enforces the structured contract that free text could not: known
    ``reason_code`` / ``owner`` / ``risk``, ``touched_tables`` that name
    only real tables, and the empty-iff-no-write consistency rule. Pure
    over its arguments so it can be exercised with crafted bad entries.
    """
    problems: list[str] = []
    for key, entry in entries.items():
        if entry.reason_code not in REASON_CODES:
            problems.append(f"{key}: unknown reason_code {entry.reason_code!r}")
        if entry.owner not in OWNERS:
            problems.append(f"{key}: unknown owner {entry.owner!r}")
        if entry.risk not in RISKS:
            problems.append(f"{key}: unknown risk {entry.risk!r}")
        for table in entry.touched_tables:
            if table not in real_table_names:
                problems.append(f"{key}: touched_tables names unknown table {table!r}")
        is_empty = len(entry.touched_tables) == 0
        must_be_empty = entry.reason_code in EMPTY_TABLE_REASON_CODES
        if must_be_empty and not is_empty:
            problems.append(
                f"{key}: reason_code {entry.reason_code!r} writes no row - touched_tables must be empty"
            )
        if not must_be_empty and is_empty:
            problems.append(
                f"{key}: reason_code {entry.reason_code!r} writes rows - touched_tables must list >=1 table"
            )
        path = key.split(" ", 1)[1] if " " in key else ""
        if entry.owner == "owner_console" and not path.startswith("/owner/"):
            problems.append(f"{key}: owner 'owner_console' is only valid for /owner routes")
    return problems


def validate_ledger(real_table_names: set[str]) -> list[str]:
    """Validate the module-level :data:`ALLOWLIST` against the live tables."""
    return validate_entries(ALLOWLIST, real_table_names)


def review_overdue(today: date | None = None) -> list[str]:
    """Return overdue review tiers (review_by < today), newest policy first."""
    today = today or date.today()
    return [
        f"risk '{risk}': review_by {when.isoformat()} has lapsed - re-walk the ledger and bump RISK_REVIEW_BY"
        for risk, when in sorted(RISK_REVIEW_BY.items())
        if when < today
    ]


def risk_histogram() -> dict[str, int]:
    """Count exemptions per risk tier for the audit's OK summary line."""
    counts = dict.fromkeys(RISKS, 0)
    for entry in ALLOWLIST.values():
        counts[entry.risk] = counts.get(entry.risk, 0) + 1
    return counts
