"""Ephemeral per-process composer session token binding for direct human chat submissions.

Spec 525 (Binding Decision 6): direct human composer intent is proven only when
the request carries both an ``HttpOnly; SameSite=Strict`` session cookie and its
paired HMAC ``X-Jarvis-Composer-Token`` signed with the process-local secret
minted inside ``create_app()``. Cross-site ``Sec-Fetch-Site`` requests are
rejected. A missing secret, missing cookie, missing token, or mismatched HMAC
always fails closed.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from typing import Final

from fastapi import Request
from pydantic import BaseModel

COMPOSER_SESSION_COOKIE: Final = "jarvis_composer_session"
COMPOSER_TOKEN_HEADER: Final = "X-Jarvis-Composer-Token"

ORIGIN_DIRECT_HUMAN_COMPOSER: Final = "direct_human_composer"
ORIGIN_UNVERIFIED_HTTP: Final = "unverified_http"
ORIGIN_SYNTHETIC: Final = "synthetic"
ORIGIN_DOCUMENT_ONLY: Final = "document_only"

_ALLOWED_FETCH_SITES: Final = frozenset({"same-origin", "none"})
_SESSION_ID_RE: Final = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
_MIN_SECRET_BYTES: Final = 32


class ComposerSessionRead(BaseModel):
    token: str
    header_name: str = COMPOSER_TOKEN_HEADER


def mint_composer_secret() -> bytes:
    """Mint a fresh 32-byte per-process HMAC secret."""
    return secrets.token_bytes(_MIN_SECRET_BYTES)


def get_composer_secret(app_state: object | None) -> bytes | None:
    """Return the process composer secret if present and valid; otherwise fail closed (None)."""
    if app_state is None:
        return None
    secret = getattr(app_state, "composer_token_secret", None)
    if not isinstance(secret, (bytes, bytearray)) or len(secret) < _MIN_SECRET_BYTES:
        return None
    return bytes(secret)


def sign_composer_token(secret: bytes, session_id: str) -> str:
    """Compute the paired HMAC-SHA256 hex token for ``session_id``."""
    return hmac.new(secret, session_id.encode("utf-8"), hashlib.sha256).hexdigest()


def is_same_origin_fetch(request: Request) -> bool:
    """Reject cross-site browser requests based on ``Sec-Fetch-Site``."""
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site is None:
        return True
    return fetch_site.strip().lower() in _ALLOWED_FETCH_SITES


def issue_composer_session(secret: bytes, existing_session_id: str | None = None) -> tuple[str, str]:
    """Return ``(session_id, paired_hmac_token)``, reusing a well-formed cookie id if present."""
    if isinstance(existing_session_id, str) and _SESSION_ID_RE.fullmatch(existing_session_id):
        session_id = existing_session_id
    else:
        session_id = secrets.token_urlsafe(32)
    return session_id, sign_composer_token(secret, session_id)


def verify_composer_request(request: Request) -> bool:
    """Verify the paired HttpOnly cookie + HMAC header against the per-process secret."""
    if not is_same_origin_fetch(request):
        return False
    secret = get_composer_secret(getattr(request.app, "state", None))
    if secret is None:
        return False
    session_id = request.cookies.get(COMPOSER_SESSION_COOKIE)
    token = request.headers.get(COMPOSER_TOKEN_HEADER)
    if not isinstance(session_id, str) or not _SESSION_ID_RE.fullmatch(session_id):
        return False
    if not isinstance(token, str) or not token:
        return False
    expected = sign_composer_token(secret, session_id)
    return hmac.compare_digest(expected, token)
