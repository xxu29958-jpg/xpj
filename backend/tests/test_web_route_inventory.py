"""Static classification of every /web/* route.

Before /web can serve public traffic (Cloudflare Tunnel + Web session,
v1.0 PR-3/4), every existing /web route must be classified along these
axes:

- ``local-only-rendering`` — read/render, including POST that preserves a form,
  that depends on the current
  ``selected_ledger_id`` fallback (which defaults to ``owner``); rendering
  this to an unauthenticated public visitor would leak the owner ledger.
  Only safe to publish after a Web session forces ``selected_ledger_id``
  to the logged-in account's ledger.

- ``writer-only`` — state-changing endpoint that already calls the selected
  ledger guard or the retained-bill owner's atomic writer authorization
  against the resolved ledger. Going public still requires a Web session (so the
  caller is a known account), but the ledger-write boundary is already in
  place.

- ``media`` — protected binary stream (image / thumbnail). Authorisation
  is enforced inside the service layer, not at route level.

- ``auth`` — the cookie session flow itself (login form / submit /
  logout / whoami). These are intentionally NOT gated by
  ``_require_selected_ledger_write`` — login by definition runs without
  any prior session — and they don't depend on the owner-default ledger
  either. Public host is fine.

- ``desktop-installation-owner`` — Desktop bridge entry restricted to the
  installation claim account; authorization is exercised by the currency
  adoption product tests.

- ``principal-read`` — requires a current account/device identity and checks
  selected data access in its service, including owned archived ledgers;
  does not require or select an active ledger for the session.

- ``principal-command`` — manages the authenticated account's own devices
  through the shared device service, independently of ledger-write roles.
  Issuing a connection code additionally requires an active ledger membership.

This file is the **single source of truth** for that classification. The
tests below assert:

1. Every ``/web/*`` route registered on the live FastAPI app appears in
   :data:`_WEB_ROUTE_CLASSIFICATION` (forces a deliberate classification
   whenever a new route is added).
2. No duplicate ``(method, path)`` pair is registered; FastAPI would otherwise
   silently let the first endpoint win.
3. Every ``writer-only`` route endpoint reaches the selected-ledger guard or
   the retained-bill owner's writer guard (so the classification doesn't drift
   away from the code while route adapters reuse the transaction owner).

Adding a route without classifying it = pytest red, which is the entire
point.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from collections import Counter
from collections.abc import Callable
from typing import Literal

import pytest
from fastapi.routing import APIRoute
from starlette.routing import Route

from app.main import app
from scripts.public_surface import route_catalog

Classification = Literal[
    "local-only-rendering",
    "writer-only",
    "media",
    "auth",
    "owner-live-provider",
    "desktop-installation-owner",
    "principal-read",
    "principal-command",
]


# (method, path) -> classification. Keep sorted by path for diff readability.
_WEB_ROUTE_CLASSIFICATION: dict[tuple[str, str], Classification] = {
    ("GET", "/web/envelopes"): "principal-read",
    ("POST", "/web/envelopes/save"): "writer-only",
    ("GET", "/web/funds"): "principal-read",
    ("GET", "/web/funds/conversion"): "principal-read",
    ("POST", "/web/funds/save"): "writer-only",
    ("GET", "/web/expenses/{expense_id}/funding"): "principal-read",
    ("POST", "/web/expenses/{expense_id}/funding"): "writer-only",
    # Cookie session flow — public-host safe by design (login runs before
    # any session exists; logout / whoami carry the cookie themselves).
    ("GET", "/web/auth/join"): "auth",
    ("POST", "/web/auth/join/accept"): "auth",
    ("POST", "/web/auth/join/preview"): "auth",
    ("GET", "/web/auth/ledgers"): "auth",
    ("POST", "/web/auth/ledgers"): "auth",
    ("GET", "/web/auth/local"): "auth",
    ("POST", "/web/auth/local"): "auth",
    ("GET", "/web/auth/login"): "auth",
    ("POST", "/web/auth/login"): "auth",
    ("POST", "/web/auth/logout"): "auth",
    ("GET", "/web/auth/whoami"): "auth",
    # Account-owned device commands; exercised by test_web_settings.py.
    ("GET", "/web/settings"): "principal-read",
    ("POST", "/web/settings/account/name"): "principal-command",
    ("POST", "/web/settings/devices/pairing-codes"): "principal-command",
    ("POST", "/web/settings/devices/{public_id}/delete"): "principal-command",
    ("POST", "/web/settings/devices/{public_id}/rename"): "principal-command",
    ("POST", "/web/settings/devices/{public_id}/revoke"): "principal-command",
    # /web root and slash redirect.
    ("GET", "/web"): "local-only-rendering",
    ("GET", "/web/"): "local-only-rendering",
    ("GET", "/web/library"): "local-only-rendering",
    ("GET", "/web/currency-adoption"): "desktop-installation-owner",
    ("POST", "/web/currency-adoption"): "desktop-installation-owner",
    ("POST", "/web/currency-adoption/change"): "desktop-installation-owner",
    # Account flows
    ("GET", "/web/confirmed"): "local-only-rendering",
    ("POST", "/web/confirmed/batch-update"): "writer-only",
    ("POST", "/web/expenses/{expense_id}/offsets"): "writer-only",
    ("POST", "/web/expenses/{expense_id}/offset-rate"): "writer-only",
    ("POST", "/web/expenses/{expense_id}/offsets/{offset_public_id}/voids"): "writer-only",
    # Budgets
    ("GET", "/web/budgets"): "local-only-rendering",
    ("POST", "/web/budgets/archive"): "writer-only",
    ("GET", "/web/budgets/history"): "local-only-rendering",
    ("POST", "/web/budgets/save"): "writer-only",
    # v1.1 AI budget advisor + income plan (PR-9)
    ("GET", "/web/budget-advise"): "local-only-rendering",
    ("POST", "/web/budget-advise"): "owner-live-provider",
    ("POST", "/web/budget-advise/save"): "writer-only",
    ("GET", "/web/budget-advise/history"): "local-only-rendering",
    ("GET", "/web/budget-advise/rates"): "local-only-rendering",
    ("POST", "/web/budget-advise/rates"): "writer-only",
    ("POST", "/web/budget-advise/rates/reference"): "writer-only",
    ("GET", "/web/income-plans"): "local-only-rendering",
    ("GET", "/web/income-plans/{public_id}/edit"): "local-only-rendering",
    ("GET", "/web/income-plans/{public_id}/history"): "local-only-rendering",
    ("POST", "/web/income-plans/{public_id}/edit"): "writer-only",
    ("POST", "/web/income-plans/create"): "writer-only",
    ("POST", "/web/income-plans/{public_id}/archive"): "writer-only",
    ("POST", "/web/income-plans/{public_id}/restore"): "writer-only",
    # Categories
    ("GET", "/web/categories"): "local-only-rendering",
    ("GET", "/web/categories/uncategorized"): "local-only-rendering",
    ("POST", "/web/categories/preferences/{public_id}/delete"): "writer-only",
    ("POST", "/web/categories/uncategorized/bulk-set"): "writer-only",
    ("GET", "/web/reference/{kind}/new"): "local-only-rendering",
    ("POST", "/web/reference/{kind}/create"): "writer-only",
    # Dashboard
    ("GET", "/web/dashboard/cards"): "local-only-rendering",
    ("POST", "/web/dashboard/cards/save"): "writer-only",
    ("POST", "/web/dashboard/cards/reset"): "writer-only",
    # Data quality
    ("GET", "/web/data-quality"): "local-only-rendering",
    # Debts (ADR-0049 债务域 web 面 slice 1 列表 + slice 2a 只读详情)
    ("GET", "/web/debt-bills"): "principal-read",
    ("GET", "/web/debt-bills/by-key/{capture_key}"): "principal-read",
    ("GET", "/web/debt-bills/{public_id}"): "principal-read",
    ("GET", "/web/debt-bills/{public_id}/original"): "media",
    ("GET", "/web/debt-bills/{public_id}/parse-attempts/{attempt_key}"): "principal-read",
    ("POST", "/web/debt-bills"): "writer-only",
    ("POST", "/web/debt-bills/{public_id}/discard"): "writer-only",
    ("POST", "/web/debt-bills/{public_id}/parse"): "writer-only",
    ("GET", "/web/debts"): "local-only-rendering",
    ("GET", "/web/debts/new"): "local-only-rendering",
    ("GET", "/web/debts/{public_id}"): "local-only-rendering",
    ("GET", "/web/debts/{public_id}/repayments"): "local-only-rendering",
    ("GET", "/web/debts/{public_id}/repayment-proposals"): "local-only-rendering",
    ("POST", "/web/debts"): "writer-only",
    ("POST", "/web/debts/rate"): "writer-only",
    ("POST", "/web/debts/{public_id}/adjustments"): "writer-only",
    ("POST", "/web/debts/{public_id}/forgive"): "writer-only",
    ("POST", "/web/debts/{public_id}/kind"): "writer-only",
    ("POST", "/web/debts/{public_id}/repayment-proposals"): "writer-only",
    ("POST", "/web/debts/{public_id}/repayment-proposals/{proposal_public_id}/confirm"): "writer-only",
    ("POST", "/web/debts/{public_id}/repayment-proposals/{proposal_public_id}/reject"): "writer-only",
    ("POST", "/web/debts/{public_id}/repayment-proposals/{proposal_public_id}/withdraw"): "writer-only",
    ("POST", "/web/debts/{public_id}/repayment-voids"): "writer-only",
    ("POST", "/web/debts/{public_id}/repayments"): "writer-only",
    ("POST", "/web/debts/{public_id}/void"): "writer-only",
    # Debt goals: full create/edit/review/archive lifecycle.
    ("GET", "/web/debt-goals"): "local-only-rendering",
    ("GET", "/web/debt-goals/new"): "local-only-rendering",
    ("GET", "/web/debt-goals/{public_id}/links"): "local-only-rendering",
    ("GET", "/web/debt-goals/{public_id}/target-date"): "local-only-rendering",
    ("POST", "/web/debt-goals/create"): "writer-only",
    ("POST", "/web/debt-goals/{public_id}/archive"): "writer-only",
    ("POST", "/web/debt-goals/{public_id}/links"): "writer-only",
    ("POST", "/web/debt-goals/{public_id}/restore"): "writer-only",
    ("POST", "/web/debt-goals/{public_id}/review/acknowledge"): "writer-only",
    ("POST", "/web/debt-goals/{public_id}/review/remove-voided"): "writer-only",
    ("POST", "/web/debt-goals/{public_id}/target-date"): "writer-only",
    # Repayment drafts (ADR-0049 债务域 web 面 slice C3 还款捕获可操作复核, account-scoped)
    ("GET", "/web/repayment-drafts"): "local-only-rendering",
    ("GET", "/web/repayment-drafts/{public_id}"): "local-only-rendering",
    ("POST", "/web/repayment-drafts/{public_id}/review"): "writer-only",
    ("POST", "/web/payment-captures/{public_id}/decision"): "writer-only",
    # Receivables (ADR-0049 债务域 web 面 ⑤c-3 欠我的/应收只读, account-scoped cross-ledger)
    ("GET", "/web/receivables"): "local-only-rendering",
    # Bilateral split changes retain native input; only the four commands write.
    ("GET", "/web/debts/{public_id}/split-agreement"): "local-only-rendering",
    ("POST", "/web/debts/{public_id}/split-agreement/preview"): "local-only-rendering",
    ("POST", "/web/debts/{public_id}/split-changes"): "writer-only",
    ("POST", "/web/debts/{public_id}/split-changes/{proposal_public_id}/accept"): "writer-only",
    ("POST", "/web/debts/{public_id}/split-changes/{proposal_public_id}/reject"): "writer-only",
    ("POST", "/web/debts/{public_id}/split-changes/{proposal_public_id}/withdraw"): "writer-only",
    # Duplicates
    ("GET", "/web/duplicates"): "local-only-rendering",
    ("GET", "/web/duplicates/{expense_id}/decision"): "local-only-rendering",
    ("POST", "/web/duplicates/{expense_id}/decision"): "writer-only",
    ("POST", "/web/duplicates/{expense_id}/keep"): "writer-only",
    ("POST", "/web/duplicates/{expense_id}/reject-current"): "writer-only",
    ("POST", "/web/duplicates/{expense_id}/reject-original"): "writer-only",
    # Expense edit / confirmed fact correction
    ("GET", "/web/expenses/new"): "local-only-rendering",
    ("GET", "/web/expenses/new/result"): "local-only-rendering",
    ("POST", "/web/expenses/new/result"): "local-only-rendering",
    ("POST", "/web/expenses/new"): "writer-only",
    ("GET", "/web/expenses/{expense_id}/edit"): "local-only-rendering",
    ("GET", "/web/expenses/{expense_id}/confirmation/{command_key}"): "local-only-rendering",
    ("GET", "/web/expenses/{expense_id}/correct"): "local-only-rendering",
    ("POST", "/web/expenses/{expense_id}/save"): "writer-only",
    ("POST", "/web/expenses/{expense_id}/fx"): "writer-only",
    ("GET", "/web/expenses/{expense_id}/ocr/retry"): "local-only-rendering",
    ("POST", "/web/expenses/{expense_id}/ocr/retry"): "writer-only",
    ("GET", "/web/expenses/{expense_id}/ocr/tasks/{public_id}"): "principal-read",
    ("POST", "/web/expenses/{expense_id}/ocr/tasks/{public_id}/cancel"): "writer-only",
    ("GET", "/web/expenses/{expense_id}/recognize-text"): "local-only-rendering",
    ("POST", "/web/expenses/{expense_id}/recognize-text"): "writer-only",
    # Keeps the raw editor draft while reading current saved FX/task state.
    ("POST", "/web/expenses/{expense_id}/fx-status"): "local-only-rendering",
    ("POST", "/web/expenses/{expense_id}/corrections"): "writer-only",
    ("POST", "/web/expenses/{expense_id}/correction-rate"): "writer-only",
    ("POST", "/web/expenses/{expense_id}/confirm"): "writer-only",
    ("POST", "/web/expenses/{expense_id}/items/save"): "writer-only",
    ("POST", "/web/expenses/{expense_id}/items/acknowledge-mismatch"): "writer-only",
    # ADR-0029 bill split UI
    ("POST", "/web/expenses/{expense_id}/split-invite"): "writer-only",
    ("GET", "/web/bill-splits/inbox"): "local-only-rendering",
    ("GET", "/web/bill-splits/sent"): "local-only-rendering",
    ("GET", "/web/bill-splits/{public_id}/accept"): "local-only-rendering",
    # accept / reject 不写 selected_ledger（accept 写 target_ledger
    # 在 service 层 _load_writer_member 校验；reject 不写任何 ledger）
    ("POST", "/web/bill-splits/{public_id}/accept"): "local-only-rendering",
    ("POST", "/web/bill-splits/{public_id}/reject"): "local-only-rendering",
    ("POST", "/web/bill-splits/{public_id}/cancel"): "writer-only",
    ("POST", "/web/expenses/{expense_id}/splits/save"): "writer-only",
    ("POST", "/web/expenses/{expense_id}/reject"): "writer-only",
    # ADR-0038 undo: restore a recently-rejected expense within the 5-min window.
    # Writer-only same as reject (only writers can reject in the first place).
    ("POST", "/web/expenses/{expense_id}/undo"): "writer-only",
    ("GET", "/web/expenses/{expense_id}/undo"): "local-only-rendering",
    # Media — handler is in web_media.py (the duplicate in web_app.py was
    # removed in PR #55). Auth happens inside ensure_image_file /
    # ensure_thumbnail_file via ledger_scoped_select.
    ("GET", "/web/expenses/{expense_id}/image"): "media",
    ("GET", "/web/expenses/{expense_id}/thumbnail"): "media",
    ("GET", "/web/debts/{public_id}/bill-sources/{source_id}/original"): "media",
    # CSV export
    ("GET", "/web/export.csv"): "local-only-rendering",
    ("GET", "/web/export/portable"): "principal-read",
    ("GET", "/web/exports"): "principal-read",
    # Family members and invitations
    ("GET", "/web/family"): "local-only-rendering",
    ("POST", "/web/family/invitations"): "writer-only",
    ("POST", "/web/family/name"): "writer-only",
    ("POST", "/web/family/invitations/{public_id}/revoke"): "writer-only",
    ("POST", "/web/family/members/{member_id}/disable"): "writer-only",
    ("POST", "/web/family/members/{member_id}/role"): "writer-only",
    ("POST", "/web/family/members/{member_id}/transfer-owner"): "writer-only",
    # Goals
    ("GET", "/web/goals"): "local-only-rendering",
    ("GET", "/web/goals/{public_id}/history"): "local-only-rendering",
    ("GET", "/web/goals/{public_id}/edit"): "local-only-rendering",
    ("POST", "/web/goals/{public_id}/edit"): "writer-only",
    ("POST", "/web/goals/create"): "writer-only",
    ("POST", "/web/goals/{public_id}/archive"): "writer-only",
    # CSV import
    ("GET", "/web/import"): "local-only-rendering",
    ("POST", "/web/import/preview"): "writer-only",
    ("GET", "/web/import/{public_id}"): "local-only-rendering",
    ("POST", "/web/import/{public_id}/apply"): "writer-only",
    ("GET", "/web/import/{public_id}/errors.csv"): "local-only-rendering",
    ("GET", "/web/import/{public_id}/rows/{line_number}/review"): "local-only-rendering",
    ("POST", "/web/import/{public_id}/rows/{line_number}/review"): "writer-only",
    ("POST", "/web/import/confirm"): "writer-only",
    # Merchants
    ("GET", "/web/merchants"): "local-only-rendering",
    ("POST", "/web/merchants/catalog/create"): "writer-only",
    ("POST", "/web/merchants/catalog/{public_id}/rename"): "writer-only",
    ("POST", "/web/merchants/catalog/{public_id}/merge"): "writer-only",
    ("POST", "/web/merchants/catalog/{public_id}/toggle"): "writer-only",
    ("POST", "/web/merchants/catalog/{public_id}/delete"): "writer-only",
    ("POST", "/web/merchants/aliases/create"): "writer-only",
    ("POST", "/web/merchants/aliases/{public_id}/toggle"): "writer-only",
    ("POST", "/web/merchants/aliases/{public_id}/delete"): "writer-only",
    ("POST", "/web/merchants/aliases/{public_id}/undo"): "writer-only",
    # Insights overview (218-D S2 洞察域首页)
    ("GET", "/web/overview"): "local-only-rendering",
    # Pending
    ("GET", "/web/pending"): "local-only-rendering",
    ("POST", "/web/pending/upload"): "writer-only",
    ("GET", "/web/originals"): "local-only-rendering",
    ("GET", "/web/expenses/{expense_id}/original"): "local-only-rendering",
    ("GET", "/web/expenses/{expense_id}/original/health"): "local-only-rendering",
    ("POST", "/web/expenses/{expense_id}/original/verify"): "writer-only",
    ("POST", "/web/expenses/{expense_id}/original/attach"): "writer-only",
    ("POST", "/web/expenses/{expense_id}/original/replenish"): "writer-only",
    ("POST", "/web/expenses/{expense_id}/original/cleanup/retry"): "writer-only",
    ("POST", "/web/expenses/{expense_id}/original/cleanup/cancel"): "writer-only",
    ("POST", "/web/pending/batch-reject"): "writer-only",
    ("POST", "/web/pending/batch-undo"): "writer-only",
    ("POST", "/web/review/bulk"): "writer-only",
    # Recurring
    ("GET", "/web/recurring"): "local-only-rendering",
    ("GET", "/web/recurring/{public_id}/history"): "local-only-rendering",
    ("GET", "/web/recurring/{public_id}/occurrence"): "local-only-rendering",
    ("POST", "/web/recurring/{public_id}/occurrence"): "writer-only",
    # A3 manual create/edit: web surface of POST/PATCH /api/recurring/items.
    ("POST", "/web/recurring/create"): "writer-only",
    ("POST", "/web/recurring/{public_id}/edit"): "writer-only",
    ("POST", "/web/recurring/confirm-candidate"): "writer-only",
    ("POST", "/web/recurring/{public_id}/pause"): "writer-only",
    ("POST", "/web/recurring/{public_id}/resume"): "writer-only",
    ("POST", "/web/recurring/{public_id}/archive"): "writer-only",
    ("POST", "/web/recurring/{public_id}/restore"): "writer-only",
    # Recycle bin
    ("GET", "/web/recycle-bin"): "local-only-rendering",
    ("POST", "/web/recycle-bin/restore"): "writer-only",
    # Reports
    ("GET", "/web/reports"): "local-only-rendering",
    ("GET", "/web/reports/export.csv"): "local-only-rendering",
    # Rules
    ("GET", "/web/rules"): "local-only-rendering",
    ("POST", "/web/rules/create"): "writer-only",
    ("GET", "/web/rules/{rule_id}/edit"): "local-only-rendering",  # Read-only users can inspect retained input.
    ("POST", "/web/rules/{rule_id}/edit"): "writer-only",
    ("GET", "/web/rules/applications/{public_id}/rollback"): "local-only-rendering",
    ("POST", "/web/rules/applications/{public_id}/rollback"): "writer-only",
    ("POST", "/web/rules/{rule_id}/toggle"): "writer-only",
    ("POST", "/web/rules/{rule_id}/delete"): "writer-only",
    ("POST", "/web/rules/{rule_id}/undo"): "writer-only",
    ("POST", "/web/rules/apply-pending"): "writer-only",
    ("POST", "/web/rules/apply-confirmed"): "writer-only",
    # Library saved query definitions
    ("GET", "/web/saved-views"): "local-only-rendering",
    ("GET", "/web/saved-views/{public_id}/open"): "local-only-rendering",
    ("POST", "/web/saved-views"): "writer-only",
    ("POST", "/web/saved-views/{public_id}/rename"): "writer-only",
    ("POST", "/web/saved-views/{public_id}/delete"): "writer-only",
    # Search
    ("GET", "/web/search"): "local-only-rendering",
    # Tags (ADR-0043 slice C)
    ("GET", "/web/tags"): "local-only-rendering",
    ("GET", "/web/tags/{public_id}/edit"): "local-only-rendering",
    ("POST", "/web/tags/{public_id}/rename"): "writer-only",
    ("POST", "/web/tags/{public_id}/delete"): "writer-only",
    ("POST", "/web/tags/{public_id}/merge"): "writer-only",
    ("POST", "/web/tags/mutations/{mutation_public_id}/undo"): "writer-only",
}


def _enumerate_web_routes() -> set[tuple[str, str]]:
    """Return (method, path) pairs for every /web/* route on the live app.

    Static (StaticFiles) and ``HEAD``/``OPTIONS`` are skipped — only routes
    with a Python handler that a Web session would need to gate.
    """
    found: set[tuple[str, str]] = set()
    for route in app.routes:
        if not isinstance(route, Route):
            continue
        if not route.path.startswith("/web"):
            continue
        for method in route.methods or ():
            if method in {"HEAD", "OPTIONS"}:
                continue
            found.add((method, route.path))
    return found


def _enumerate_web_route_counts() -> Counter[tuple[str, str]]:
    found: Counter[tuple[str, str]] = Counter()
    for route in app.routes:
        if not isinstance(route, Route):
            continue
        if not route.path.startswith("/web"):
            continue
        for method in route.methods or ():
            if method in {"HEAD", "OPTIONS"}:
                continue
            found[(method, route.path)] += 1
    return found


def _writer_only_paths() -> list[tuple[str, str]]:
    return [key for key, kind in _WEB_ROUTE_CLASSIFICATION.items() if kind == "writer-only"]


def _route_endpoint(method: str, path: str) -> Callable[..., object] | None:
    for route in app.routes:
        if not isinstance(route, Route):
            continue
        if route.path != path:
            continue
        if method in (route.methods or ()):
            return route.endpoint
    return None


def _uses_writer_guard(
    function: Callable[..., object],
    *,
    visited: set[Callable[..., object]] | None = None,
) -> bool:
    """Follow route adapters and the retained-bill owner to their writer guard."""
    seen = visited if visited is not None else set()
    if function in seen:
        return False
    seen.add(function)
    source = inspect.getsource(function)
    if "_require_selected_ledger_write(" in source or "authorize_capture_write(" in source:
        return True

    tree = ast.parse(textwrap.dedent(source))
    called_names = {
        node.func.id for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    for name in called_names:
        helper = function.__globals__.get(name)
        if not inspect.isfunction(helper):
            continue
        if not helper.__module__.startswith(("app.routes.", "app.services.debt_bill_capture_service",
                                             "app.services.debt_bill_source_parse")):
            continue
        if _uses_writer_guard(helper, visited=seen):
            return True
    return False


def test_all_backend_routes_have_reviewed_public_policy() -> None:
    """Backend-only changes must also pass this when Windows build is scoped out."""
    registered = {(method, route.path) for route in app.routes if isinstance(route, APIRoute) for method in route.methods}
    reviewed = [(route.method, route.path) for route in route_catalog()]
    assert len(reviewed) == len(set(reviewed)), "Duplicate public route policy"
    assert set(reviewed) == registered, "Registered routes and reviewed public ingress policy differ"


def test_every_web_route_is_classified() -> None:
    """Every live /web/* route must appear in the classification table.

    Adding a /web route without writing down its classification = test red.
    This forces every Web session / public-host PR (v1.0 PR-3/4) to make
    a deliberate choice instead of inheriting a default.
    """
    live = _enumerate_web_routes()
    classified = set(_WEB_ROUTE_CLASSIFICATION.keys())
    missing_in_table = sorted(live - classified)
    stale_in_table = sorted(classified - live)
    assert not missing_in_table, (
        f"/web routes registered on the app but not classified in _WEB_ROUTE_CLASSIFICATION: {missing_in_table}"
    )
    assert not stale_in_table, f"_WEB_ROUTE_CLASSIFICATION lists routes that no longer exist: {stale_in_table}"


def test_web_routes_are_not_registered_twice() -> None:
    counts = _enumerate_web_route_counts()
    duplicates = sorted(key for key, count in counts.items() if count > 1)
    assert not duplicates, f"duplicate /web route registrations: {duplicates}"


@pytest.mark.parametrize("method,path", _writer_only_paths())
def test_writer_only_routes_actually_check_writer(method: str, path: str) -> None:
    """``writer-only`` classification must be backed by its local call chain."""
    endpoint = _route_endpoint(method, path)
    assert endpoint is not None, f"endpoint not found: {method} {path}"
    assert _uses_writer_guard(endpoint), (
        f"{method} {path} is classified as writer-only but its handler "
        f"({endpoint.__module__}.{endpoint.__name__}) does not reach "
        "the selected-ledger or retained-bill writer guard through its call chain."
    )
