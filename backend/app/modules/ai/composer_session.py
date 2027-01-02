"""Ephemeral per-process composer session token binding for direct human chat submissions.

Spec 525 (Binding Decision 6): direct human composer intent is proven only when
the request carries both a server-signed ``HttpOnly; SameSite=Strict`` session
cookie and its paired HMAC ``X-Jarvis-Composer-Token`` signed with the
process-local secret minted inside ``create_app()``. Initial cookie issuance
requires the per-process ``X-Jarvis-Composer-Bootstrap`` header matching
``app.state.composer_bootstrap_token``. Cross-site ``Sec-Fetch-Site`` requests
are rejected. A missing secret, missing bootstrap token, missing/forged cookie,
missing token, or mismatched HMAC always fails closed.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
from typing import Final

from fastapi import Request
from pydantic import BaseModel

COMPOSER_SESSION_COOKIE: Final = "jarvis_composer_session"
COMPOSER_TOKEN_HEADER: Final = "X-Jarvis-Composer-Token"
COMPOSER_BOOTSTRAP_HEADER: Final = "X-Jarvis-Composer-Bootstrap"
COMPOSER_BOOTSTRAP_ENV: Final = "JARVISOS_COMPOSER_BOOTSTRAP_TOKEN"

ORIGIN_DIRECT_HUMAN_COMPOSER: Final = "direct_human_composer"
ORIGIN_UNVERIFIED_HTTP: Final = "unverified_http"
ORIGIN_SYNTHETIC: Final = "synthetic"
ORIGIN_DOCUMENT_ONLY: Final = "document_only"

_ALLOWED_FETCH_SITES: Final = frozenset({"same-origin", "none"})
_SESSION_ID_RE: Final = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
_MIN_SECRET_BYTES: Final = 32
_MIN_BOOTSTRAP_CHARS: Final = 32


class ComposerSessionRead(BaseModel):
    token: str
    header_name: str = COMPOSER_TOKEN_HEADER


def mint_composer_secret() -> bytes:
    """Mint a fresh 32-byte per-process HMAC secret."""
    return secrets.token_bytes(_MIN_SECRET_BYTES)


def read_composer_bootstrap_token() -> str | None:
    """Read the optional per-process bootstrap token from env (None if absent or < 32 chars)."""
    token = os.environ.pop(COMPOSER_BOOTSTRAP_ENV, "").strip()
    if len(token) < _MIN_BOOTSTRAP_CHARS:
        return None
    return token


def get_composer_secret(app_state: object | None) -> bytes | None:
    """Return the process composer secret if present and valid; otherwise fail closed (None)."""
    if app_state is None:
        return None
    secret = getattr(app_state, "composer_token_secret", None)
    if not isinstance(secret, (bytes, bytearray)) or len(secret) < _MIN_SECRET_BYTES:
        return None
    return bytes(secret)


def get_composer_bootstrap_token(app_state: object | None) -> str | None:
    """Return the process bootstrap token if present and valid; otherwise fail closed (None)."""
    if app_state is None:
        return None
    token = getattr(app_state, "composer_bootstrap_token", None)
    if not isinstance(token, str) or len(token) < _MIN_BOOTSTRAP_CHARS:
        return None
    return token


def sign_composer_cookie(secret: bytes, session_id: str) -> str:
    """Return a signed cookie value ``<session_id>.<mac>`` bound to ``secret``."""
    mac = hmac.new(secret, f"cookie:{session_id}".encode(), hashlib.sha256).hexdigest()
    return f"{session_id}.{mac}"


def parse_verified_cookie(secret: bytes, cookie_value: str | None) -> str | None:
    """Verify ``<session_id>.<mac>`` against ``secret`` and return ``session_id`` or None."""
    if not isinstance(cookie_value, str) or "." not in cookie_value:
        return None
    session_id, provided_mac = cookie_value.split(".", 1)
    if not _SESSION_ID_RE.fullmatch(session_id) or not provided_mac:
        return None
    expected_mac = hmac.new(secret, f"cookie:{session_id}".encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected_mac.encode(), provided_mac.encode()):
        return None
    return session_id


def sign_composer_token(secret: bytes, session_id: str) -> str:
    """Compute the paired HMAC-SHA256 hex token for ``session_id``."""
    return hmac.new(secret, f"token:{session_id}".encode(), hashlib.sha256).hexdigest()


def is_same_origin_fetch(request: Request) -> bool:
    """Reject cross-site browser requests based on ``Sec-Fetch-Site``."""
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site is None:
        return True
    return fetch_site.strip().lower() in _ALLOWED_FETCH_SITES


def verify_composer_bootstrap(request: Request) -> bool:
    """Verify the ``X-Jarvis-Composer-Bootstrap`` header against ``app.state.composer_bootstrap_token``."""
    expected = get_composer_bootstrap_token(getattr(request.app, "state", None))
    if expected is None:
        return False
    provided = request.headers.get(COMPOSER_BOOTSTRAP_HEADER)
    if not isinstance(provided, str) or not provided:
        return False
    return hmac.compare_digest(expected.encode(), provided.encode())


def issue_composer_session(secret: bytes, existing_cookie: str | None = None) -> tuple[str, str]:
    """Return ``(signed_cookie_value, paired_hmac_token)``, reusing a verified cookie's session id."""
    verified_session_id = parse_verified_cookie(secret, existing_cookie)
    session_id = verified_session_id if verified_session_id is not None else secrets.token_urlsafe(32)
    return sign_composer_cookie(secret, session_id), sign_composer_token(secret, session_id)


def verify_composer_request(request: Request) -> bool:
    """Verify the signed HttpOnly cookie + paired HMAC header against the per-process secret."""
    if not is_same_origin_fetch(request):
        return False
    secret = get_composer_secret(getattr(request.app, "state", None))
    if secret is None:
        return False
    session_id = parse_verified_cookie(secret, request.cookies.get(COMPOSER_SESSION_COOKIE))
    if session_id is None:
        return False
    token = request.headers.get(COMPOSER_TOKEN_HEADER)
    if not isinstance(token, str) or not token:
        return False
    expected = sign_composer_token(secret, session_id)
    return hmac.compare_digest(expected.encode(), token.encode())
