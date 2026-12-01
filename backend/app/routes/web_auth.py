"""/web/auth/* — local identity confirmation, public pairing and browser logout.

Reuses the existing pairing-code flow (``pair_device(platform='web')``) so
there's no new account / password system. The session token returned by
``pair_device`` is stashed in an ``__Host-session`` HttpOnly Secure cookie
and never exposed in HTML or JS.

Installed loopback Web confirms the installation Account at ``/local``.
Public browsers use the pairing-code entry at ``/login``. Both establish
independent browser sessions; ``/owner`` retains its local-only boundary.

Session boundary: browser cookies are backed by ``AuthToken.scope='app'`` with
``Device.platform='web'`` plus a fixed ``AuthToken.expires_at`` server TTL.
Android app tokens must never be accepted from ``__Host-session`` cookies.
"""

from __future__ import annotations

import contextlib
import secrets
from urllib.parse import urlencode
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.errors import AppError
from app.network_boundary import (
    is_loopback_request,
    pairing_rate_limit_key,
    require_owner_console_local,
)
from app.routes.web_common import _read_ui_theme, _safe_same_site_redirect_path, templates
from app.services.identity_service import (
    ENROLLMENT_PROOF_COOKIE_SECONDS,
    authenticate_web_session_principal,
    authenticate_web_session_token,
    connect_installation_web_identity,
    installation_web_identity_present,
    pair_device,
    preview_installation_web_identity,
)
from app.services.ledger_service import list_ledgers_for_account, switch_ledger
from app.services.session_lifecycle_service import WEB_SESSION_TTL_SECONDS, revoke_web_session_token
from app.version import BACKEND_VERSION, STATIC_ASSET_VERSION

router = APIRouter(prefix="/web/auth", tags=["web"])

SESSION_COOKIE_NAME = "__Host-session"
SESSION_COOKIE_MAX_AGE_SECONDS = WEB_SESSION_TTL_SECONDS  # fixed 8h server-side TTL
PAIRING_ATTEMPT_COOKIE_NAME = "__Secure-pairing-attempt"
PAIRING_ATTEMPT_COOKIE_PATH = "/web/auth"
PAIRING_ATTEMPT_COOKIE_MAX_AGE_SECONDS = ENROLLMENT_PROOF_COOKIE_SECONDS
# `__Host-` prefix demands: Secure, Path=/, no Domain attribute. Browsers
# refuse to honour the cookie if any of these is missing or modified.
# See the MDN cookie-prefix reference for the browser-side invariants.


def set_session_cookie(response: Response, session_token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_token,
        max_age=SESSION_COOKIE_MAX_AGE_SECONDS,
        httponly=True,
        secure=True,
        samesite="strict",
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    # Browsers require matching attributes to honour the delete. The
    # __Host- prefix means: same Secure + Path=/, no Domain.
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        secure=True,
        httponly=True,
        samesite="strict",
    )


def _set_pairing_attempt_cookie(response: Response, value: str) -> None:
    response.set_cookie(
        key=PAIRING_ATTEMPT_COOKIE_NAME,
        value=value,
        max_age=PAIRING_ATTEMPT_COOKIE_MAX_AGE_SECONDS,
        httponly=True,
        secure=True,
        samesite="strict",
        path=PAIRING_ATTEMPT_COOKIE_PATH,
    )


def _clear_pairing_attempt_cookie(response: Response) -> None:
    response.delete_cookie(
        key=PAIRING_ATTEMPT_COOKIE_NAME,
        path=PAIRING_ATTEMPT_COOKIE_PATH,
        secure=True,
        httponly=True,
        samesite="strict",
    )


def _new_pairing_attempt_cookie(claim_generation: int | None = None) -> str:
    base = f"{uuid4()}.{secrets.token_urlsafe(32)}"
    return f"{base}.{claim_generation}" if claim_generation is not None else base


def _read_pairing_attempt_parts(request: Request) -> tuple[str, str, int | None] | None:
    raw = request.cookies.get(PAIRING_ATTEMPT_COOKIE_NAME, "").strip()
    parts = raw.split(".")
    if len(parts) not in {2, 3}:
        return None
    attempt_id, attempt_secret = parts[0], parts[1]
    if len(attempt_secret) != 43 or not all(
        char.isascii() and (char.isalnum() or char in "_-") for char in attempt_secret
    ):
        return None
    try:
        canonical_id = str(UUID(attempt_id))
    except ValueError:
        return None
    if canonical_id != attempt_id:
        return None
    if len(parts) == 2:
        return canonical_id, attempt_secret, None
    if not (parts[2].isascii() and parts[2].isdigit()):
        return None
    return canonical_id, attempt_secret, int(parts[2])


def _read_pairing_attempt(request: Request) -> tuple[str, str] | None:
    parsed = _read_pairing_attempt_parts(request)
    return (parsed[0], parsed[1]) if parsed is not None else None


def _resolve_local_claim_generation(cookie_gen: int | None, form_gen: str) -> int | None:
    cleaned = (form_gen or "").strip()
    if cookie_gen is None or not cleaned or not (cleaned.isascii() and cleaned.isdigit()):
        return None
    parsed_form = int(cleaned)
    return parsed_form if cookie_gen == parsed_form else None


def _live_claim_generation(db: Session) -> int | None:
    with contextlib.suppress(AppError):
        return preview_installation_web_identity(db).claim_generation
    return None


def read_session_token(request: Request) -> str | None:
    raw = request.cookies.get(SESSION_COOKIE_NAME, "").strip()
    return raw or None


@router.get("/local", response_class=HTMLResponse, include_in_schema=False)
def local_web_identity_form(
    request: Request,
    next: str | None = None,  # noqa: A002 - matches `?next=` convention
    ledger_id: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Show the installed Account and live ledger roles before enrollment."""

    require_owner_console_local(request)
    preview = preview_installation_web_identity(db, preferred_ledger_id=ledger_id)
    response = templates.TemplateResponse(
        request=request,
        name="auth/local.html",
        context={
            "identity": preview,
            "page_title": "确认本机身份",
            "card_aria_label": "确认本机身份",
            "card_title": "确认本机身份",
            "hint_prefix": "将以",
            "hint_suffix": "连接这个浏览器。权限取自所选账本当前的成员角色。",
            "form_action": "/web/auth/local",
            "submit_label": "确认并进入",
            "footnote": "不会把本机位置当作身份，也不会因此提升你在账本中的角色。",
            "next_url": _safe_next_url(next),
            "error_message": _ERROR_MESSAGES.get(error or "", ""),
            "backend_version": BACKEND_VERSION,
            "asset_version": STATIC_ASSET_VERSION,
            "ui_theme": _read_ui_theme(request),
        },
    )
    existing_attempt = _read_pairing_attempt_parts(request)
    if existing_attempt is None or (
        existing_attempt[2] is not None and existing_attempt[2] != preview.claim_generation
    ):
        _set_pairing_attempt_cookie(
            response, _new_pairing_attempt_cookie(preview.claim_generation)
        )
    elif existing_attempt[2] is None:
        _set_pairing_attempt_cookie(
            response,
            f"{existing_attempt[0]}.{existing_attempt[1]}.{preview.claim_generation}",
        )
    return response


@router.post("/local", response_class=HTMLResponse, include_in_schema=False)
def local_web_identity_submit(
    request: Request,
    ledger_id: str = Form(default=""),
    next: str = Form(default=""),  # noqa: A002 - matches `?next=` convention
    expected_claim_generation: str = Form(default=""),
    db: Session = Depends(get_db),
) -> Response:
    require_owner_console_local(request)
    attempt = _read_pairing_attempt_parts(request)
    if attempt is None:
        redirect = _redirect_local(next=next, error="pairing_attempt_expired", ledger_id=ledger_id)
        _clear_pairing_attempt_cookie(redirect)
        return redirect
    resolved_gen = _resolve_local_claim_generation(attempt[2], expected_claim_generation)
    if resolved_gen is None:
        redirect = _redirect_local(next=next, error="local_identity_target_changed", ledger_id=ledger_id)
        if _live_claim_generation(db) is None:
            _clear_pairing_attempt_cookie(redirect)
        return redirect
    try:
        result = connect_installation_web_identity(
            db,
            ledger_id=(ledger_id or "").strip(),
            pairing_attempt_id=attempt[0],
            pairing_attempt_secret=attempt[1],
            expected_claim_generation=resolved_gen,
        )
    except AppError as exc:
        redirect = _redirect_local(
            next=next,
            error=exc.error,
            ledger_id="" if exc.error == "local_identity_target_unavailable" else ledger_id,
        )
        if exc.error in {
            "local_identity_target_changed",
            "pairing_attempt_expired",
            "pairing_attempt_closed",
        }:
            live_gen = _live_claim_generation(db)
            if live_gen is None or resolved_gen == live_gen:
                _clear_pairing_attempt_cookie(redirect)
        return redirect
    redirect = RedirectResponse(url=_safe_next_url(next) or "/web", status_code=303)
    set_session_cookie(redirect, result.session_token)
    _clear_pairing_attempt_cookie(redirect)
    return redirect


@router.get("/ledgers", response_class=HTMLResponse, include_in_schema=False)
def web_ledger_picker(
    request: Request,
    next: str | None = None,  # noqa: A002 - matches `?next=` convention
    error: str | None = None,
    db: Session = Depends(get_db),
) -> Response:
    """List the live ledger memberships of the authenticated Web Account."""

    token = read_session_token(request)
    if token is None:
        return _redirect_session_entry(request, db, next=next or "", error="invalid_token")
    try:
        principal = authenticate_web_session_principal(
            db,
            token,
            ttl_seconds=SESSION_COOKIE_MAX_AGE_SECONDS,
        )
    except AppError:
        redirect = _redirect_session_entry(request, db, next=next or "", error="invalid_token")
        clear_session_cookie(redirect)
        return redirect

    ledgers = list_ledgers_for_account(db, account_id=principal.account_id)
    error_message = _ERROR_MESSAGES.get(error or "", "")
    if not ledgers:
        error_message = _ERROR_MESSAGES["account_no_live_ledgers"]
    identity = {
        "account_name": principal.account_name,
        "ledgers": ledgers,
        "selected_ledger_id": ledgers[0].ledger_id if ledgers else "",
    }
    return templates.TemplateResponse(
        request=request,
        name="auth/local.html",
        context={
            "identity": identity,
            "page_title": "选择账本",
            "card_aria_label": "选择账本",
            "card_title": "选择账本",
            "hint_prefix": "当前账户是",
            "hint_suffix": "。这里只列出仍然有效的账本成员关系。",
            "form_action": "/web/auth/ledgers",
            "submit_label": "进入所选账本",
            "footnote": "切换账本不会创建新账户、设备或浏览器令牌。",
            "portable_export_url": "/web/exports",
            "account_settings_url": "/web/settings",
            "next_url": _safe_next_url(next),
            "error_message": error_message,
            "backend_version": BACKEND_VERSION,
            "asset_version": STATIC_ASSET_VERSION,
            "ui_theme": _read_ui_theme(request),
        },
        status_code=200 if ledgers else 409,
    )


@router.post("/ledgers", response_class=HTMLResponse, include_in_schema=False)
def web_ledger_switch(
    request: Request,
    ledger_id: str = Form(default=""),
    next: str = Form(default=""),  # noqa: A002 - matches `?next=` convention
    db: Session = Depends(get_db),
) -> Response:
    """Move the existing Web session to another live membership."""

    token = read_session_token(request)
    if token is None:
        return _redirect_session_entry(
            request, db, next=next, error="invalid_token", ledger_id=ledger_id
        )
    try:
        principal = authenticate_web_session_principal(
            db,
            token,
            ttl_seconds=SESSION_COOKIE_MAX_AGE_SECONDS,
        )
        switch_ledger(
            db,
            principal=principal,
            current_token_value=token,
            account_id=principal.account_id,
            device_id=principal.device_id,
            target_ledger_id=(ledger_id or "").strip(),
        )
    except AppError as exc:
        if exc.error == "invalid_token":
            redirect = _redirect_session_entry(
                request, db, next=next, error="invalid_token", ledger_id=ledger_id
            )
            clear_session_cookie(redirect)
            return redirect
        return _redirect_ledgers(next=next, error="ledger_target_unavailable")
    return RedirectResponse(url=_safe_next_url(next) or "/web", status_code=303)


@router.get("/login", response_class=HTMLResponse, include_in_schema=False)
def web_login_form(
    request: Request,
    next: str | None = None,  # noqa: A002 - matches `?next=` convention
    error: str | None = None,
) -> HTMLResponse:
    error_message = ""
    if error:
        error_message = _ERROR_MESSAGES.get(error, _GENERIC_ERROR_MESSAGE)
    response = templates.TemplateResponse(
        request=request,
        name="auth/login.html",
        context={
            "next_url": _safe_next_url(next),
            "error_message": error_message,
            "backend_version": BACKEND_VERSION,
            "asset_version": STATIC_ASSET_VERSION,
            "ui_theme": _read_ui_theme(request),
        },
    )
    if _read_pairing_attempt(request) is None:
        _set_pairing_attempt_cookie(response, _new_pairing_attempt_cookie())
    return response


@router.post("/login", response_class=HTMLResponse, include_in_schema=False)
def web_login_submit(
    request: Request,
    pairing_code: str = Form(default=""),
    device_name: str = Form(default=""),
    next: str = Form(default=""),  # noqa: A002 - matches `?next=` convention
    db: Session = Depends(get_db),
) -> Response:
    code = (pairing_code or "").strip()
    if not code or not code.isdigit() or len(code) != 8:
        return _redirect_login(next=next, error="invalid_pairing_code")
    attempt = _read_pairing_attempt(request)
    if attempt is None:
        redirect = _redirect_login(next=next, error="pairing_attempt_expired")
        _clear_pairing_attempt_cookie(redirect)
        return redirect
    cleaned_device_name = _clean_device_name(device_name)
    remote_id = pairing_rate_limit_key(request)
    try:
        result = pair_device(
            db,
            pairing_code=code,
            pairing_attempt_id=attempt[0],
            pairing_attempt_secret=attempt[1],
            device_name=cleaned_device_name,
            platform="web",
            remote_id=remote_id,
        )
    except AppError as exc:
        redirect = _redirect_login(next=next, error=exc.error)
        if exc.error in {"pairing_attempt_expired", "pairing_attempt_closed"}:
            _clear_pairing_attempt_cookie(redirect)
        return redirect
    redirect = RedirectResponse(url=_safe_next_url(next) or "/web", status_code=303)
    set_session_cookie(redirect, result.session_token)
    _clear_pairing_attempt_cookie(redirect)
    return redirect


@router.post("/logout", response_class=HTMLResponse, include_in_schema=False)
def web_logout(
    request: Request,
    db: Session = Depends(get_db),
) -> Response:
    token = read_session_token(request)
    redirect = _redirect_session_entry(request, db, next="", error="")
    if token:
        # Revoke the backing AuthToken (only if it actually maps to a
        # platform="web" scope="app" row) so the cookie value, if ever
        # leaked or replayed, is dead server-side.
        revoke_web_session_token(db, token_value=token)
    clear_session_cookie(redirect)
    return redirect


@router.get("/whoami", include_in_schema=False)
def web_whoami(
    request: Request,
    db: Session = Depends(get_db),
) -> Response:
    """Diagnostic endpoint: returns 200 + masked account info when the
    current cookie maps to an active AuthToken, 401 otherwise. Useful for
    the public Host /web smoke test before flipping LocalOnly off in PR-4."""

    token = read_session_token(request)
    if not token:
        raise AppError("invalid_token", status_code=401)
    result = authenticate_web_session_token(
        db,
        token,
        ttl_seconds=SESSION_COOKIE_MAX_AGE_SECONDS,
    )
    auth = result.auth
    response = Response(
        content=(
            '{"account_name":"' + _escape(auth.account_name) + '",'
            '"ledger_id":"' + _escape(auth.ledger_id) + '",'
            '"role":"' + _escape(auth.role) + '"}'
        ),
        media_type="application/json; charset=utf-8",
    )
    return response


# ── helpers ─────────────────────────────────────────────────────────────────


_ERROR_MESSAGES = {
    "invalid_pairing_code": "连接码不正确，请重新输入 8 位数字。",
    "invalid_token": "连接已失效，请重新输入连接码。",
    "pairing_attempt_expired": "连接页面已过期，请刷新后重新输入连接码。",
    "pairing_attempt_closed": "这次连接已经结束，请重新获取连接码。",
    "rate_limited": "请求过于频繁，请稍后再试。",
    "installation_identity_recovery_required": "当前安装的本机身份需要修复，暂时无法连接浏览器。",
    "local_identity_target_changed": "这次确认已用于另一身份或账本，请刷新后重试。",
    "local_identity_target_unavailable": "所选账本已不可用，请重新选择。",
    "ledger_target_unavailable": "所选账本已不可用，请重新选择。",
    "account_no_live_ledgers": "当前账户没有可访问的账本，请联系账本拥有者恢复成员关系。",
}
_GENERIC_ERROR_MESSAGE = "暂时无法连接，请重新获取连接码后再试。"


def _redirect_login(*, next: str, error: str) -> RedirectResponse:  # noqa: A002
    target = "/web/auth/login"
    params: dict[str, str] = {}
    safe_next = _safe_next_url(next)
    if safe_next:
        params["next"] = safe_next
    if error:
        params["error"] = error
    if params:
        target = f"{target}?{urlencode(params)}"
    return RedirectResponse(url=target, status_code=303)


def _safe_ledger_hint(raw: str | None) -> str:
    cleaned = (raw or "").strip()
    if len(cleaned) > 64 or not all(ch.isalnum() or ch in "_-" for ch in cleaned):
        return ""
    return cleaned


def _redirect_local(*, next: str, error: str, ledger_id: str = "") -> RedirectResponse:  # noqa: A002
    target = "/web/auth/local"
    params: dict[str, str] = {}
    safe_next = _safe_next_url(next)
    safe_ledger = _safe_ledger_hint(ledger_id)
    if safe_next:
        params["next"] = safe_next
    if safe_ledger:
        params["ledger_id"] = safe_ledger
    if error:
        params["error"] = error
    if params:
        target = f"{target}?{urlencode(params)}"
    return RedirectResponse(url=target, status_code=303)


def _redirect_ledgers(*, next: str, error: str) -> RedirectResponse:  # noqa: A002
    target = "/web/auth/ledgers"
    params: dict[str, str] = {}
    safe_next = _safe_next_url(next)
    if safe_next:
        params["next"] = safe_next
    if error:
        params["error"] = error
    if params:
        target = f"{target}?{urlencode(params)}"
    return RedirectResponse(url=target, status_code=303)


def _redirect_session_entry(
    request: Request,
    db: Session,
    *,
    next: str,  # noqa: A002 - matches `?next=` convention
    error: str,
    ledger_id: str = "",
) -> RedirectResponse:
    if is_loopback_request(request) and installation_web_identity_present(db):
        return _redirect_local(next=next, error=error, ledger_id=ledger_id)
    return _redirect_login(next=next, error=error)


def _safe_next_url(raw: str | None) -> str:
    """Only allow same-site /web/... redirects after login. Reject anything
    that could redirect off-site (open-redirect class vulnerability)."""
    return _safe_same_site_redirect_path(raw, allowed_roots=("/web",), fallback="")


def _clean_device_name(raw: str) -> str:
    cleaned = (raw or "").strip()
    if cleaned:
        return cleaned[:120]
    return "浏览器"


def _escape(value: str) -> str:
    return (
        value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r")
    )
