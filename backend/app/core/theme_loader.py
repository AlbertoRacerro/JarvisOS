"""Operator-configured local theme manifest validation and safe asset resolution (spec 408).

The theme directory is configured strictly via ``JARVISOS_THEME_DIR`` (environment-only).
Manifest entries and requested asset paths fail closed on traversal, escaping symlinks,
remote or scheme URLs, vault overlap, unlisted files, and disallowed extensions.
Host filesystem paths are never exposed in descriptors or HTTP error details.
"""

from __future__ import annotations

import errno
import json
import os
import re
import stat
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.core.config import get_settings

MANIFEST_FILENAME = "theme.json"
THEME_ASSET_URL_PREFIX = "/system/theme/assets/"
VAULT_PATH_ENV = "JARVISOS_VAULT_PATH"
MAX_THEME_ASSET_BYTES = 16 * 1024 * 1024

_THEME_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_SCHEME_PREFIXES = ("http:", "https:", "//", "data:", "javascript:", "file:", "blob:", "vbscript:")

ALLOWED_STYLESHEET_EXTENSIONS = frozenset({".css"})
ALLOWED_PRESENCE_EXTENSIONS = frozenset({".js", ".mjs"})
ALLOWED_ASSET_MEDIA_TYPES: dict[str, str] = {
    ".css": "text/css",
    ".js": "text/javascript",
    ".mjs": "text/javascript",
    ".woff2": "font/woff2",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".json": "application/json",
}
ALLOWED_ASSET_EXTENSIONS = frozenset(ALLOWED_ASSET_MEDIA_TYPES)


def _vault_root() -> Path | None:
    value = os.environ.get(VAULT_PATH_ENV, "").strip()
    if not value:
        return None
    return Path(os.path.realpath(os.path.abspath(os.path.expanduser(value))))


def _touches_vault(path: Path, vault: Path | None) -> bool:
    if vault is None:
        return False
    real = Path(os.path.realpath(os.path.abspath(os.path.expanduser(os.fspath(path)))))
    return real == vault or vault in real.parents or real in vault.parents


def _has_unsafe_path_syntax(raw: str) -> bool:
    if not raw or raw != raw.strip():
        return True
    if "\x00" in raw or "\\" in raw or "?" in raw or "#" in raw or ":" in raw:
        return True
    if any(ord(ch) < 32 for ch in raw):
        return True
    lowered = raw.lower()
    if lowered.startswith(_SCHEME_PREFIXES) or raw.startswith("/"):
        return True
    if PurePosixPath(raw).is_absolute():
        return True
    parts = raw.split("/")
    return any(part in {"", ".", ".."} for part in parts)


def _validate_relative_path(raw: str, allowed_extensions: frozenset[str], field_name: str) -> str:
    if not isinstance(raw, str) or _has_unsafe_path_syntax(raw):
        raise ValueError(f"invalid relative path in {field_name}")
    normalized = "/".join(raw.split("/"))
    suffix = PurePosixPath(normalized).suffix.lower()
    if suffix not in allowed_extensions:
        raise ValueError(f"disallowed extension in {field_name}")
    return normalized


class ThemeManifest(BaseModel):
    """Strict schema for operator-supplied ``theme.json`` manifests."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=80)
    version: str = Field(min_length=1, max_length=32)
    stylesheets: list[str] = Field(default_factory=list, max_length=16)
    assets: list[str] = Field(default_factory=list, max_length=128)
    presence_module: str | None = None

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        if not _THEME_ID_RE.fullmatch(value):
            raise ValueError("invalid theme id")
        return value

    @field_validator("name", "version")
    @classmethod
    def _validate_non_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped

    @field_validator("stylesheets")
    @classmethod
    def _validate_stylesheets(cls, values: list[str]) -> list[str]:
        return [_validate_relative_path(item, ALLOWED_STYLESHEET_EXTENSIONS, "stylesheets") for item in values]

    @field_validator("assets")
    @classmethod
    def _validate_assets(cls, values: list[str]) -> list[str]:
        return [_validate_relative_path(item, ALLOWED_ASSET_EXTENSIONS, "assets") for item in values]

    @field_validator("presence_module")
    @classmethod
    def _validate_presence_module(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_relative_path(value, ALLOWED_PRESENCE_EXTENSIONS, "presence_module")

    def allowed_asset_paths(self) -> set[str]:
        allowed = set(self.stylesheets) | set(self.assets)
        if self.presence_module is not None:
            allowed.add(self.presence_module)
        return allowed


def _raw_theme_dir(theme_dir: str | None) -> str:
    return (get_settings().theme_dir if theme_dir is None else theme_dir).strip()


def _resolve_theme_root(raw_dir: str) -> tuple[Path, Path | None]:
    vault = _vault_root()
    candidate = Path(raw_dir).expanduser()
    if _touches_vault(candidate, vault):
        raise PermissionError("theme directory overlaps private vault")
    root_resolved = candidate.resolve(strict=False)
    if _touches_vault(root_resolved, vault):
        raise PermissionError("theme directory overlaps private vault")
    if not root_resolved.exists() or not root_resolved.is_dir():
        raise LookupError("theme directory unavailable")
    return root_resolved, vault


def _resolve_contained_file(root_resolved: Path, rel_path: str, vault: Path | None) -> Path:
    candidate = root_resolved / rel_path
    resolved = candidate.resolve(strict=False)
    if not resolved.is_relative_to(root_resolved) or _touches_vault(resolved, vault):
        raise PermissionError("theme asset escapes theme directory")
    if not resolved.exists() or not resolved.is_file():
        raise LookupError("theme asset missing")
    return resolved


def _load_manifest(root_resolved: Path, vault: Path | None) -> ThemeManifest:
    manifest_path = _resolve_contained_file(root_resolved, MANIFEST_FILENAME, vault)
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest = ThemeManifest.model_validate(payload)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValidationError) as exc:
        raise ValueError("invalid theme manifest") from exc
    for rel_path in manifest.allowed_asset_paths():
        _resolve_contained_file(root_resolved, rel_path, vault)
    return manifest


def _unavailable_descriptor(*, configured: bool, fallback_reason: str) -> dict[str, Any]:
    return {
        "configured": configured,
        "available": False,
        "id": None,
        "name": None,
        "version": None,
        "stylesheets": [],
        "presence_module": None,
        "fallback_reason": fallback_reason,
    }


def get_theme_descriptor(theme_dir: str | None = None) -> dict[str, Any]:
    """Return a path-free descriptor of the operator-configured local theme."""
    raw_dir = _raw_theme_dir(theme_dir)
    if not raw_dir:
        return _unavailable_descriptor(configured=False, fallback_reason="not_configured")

    try:
        root_resolved, vault = _resolve_theme_root(raw_dir)
    except PermissionError:
        return _unavailable_descriptor(configured=True, fallback_reason="vault_overlap_rejected")
    except LookupError:
        return _unavailable_descriptor(configured=True, fallback_reason="theme_dir_unavailable")

    try:
        manifest = _load_manifest(root_resolved, vault)
    except PermissionError:
        return _unavailable_descriptor(configured=True, fallback_reason="unsafe_asset_path")
    except LookupError:
        return _unavailable_descriptor(configured=True, fallback_reason="manifest_or_asset_missing")
    except ValueError:
        return _unavailable_descriptor(configured=True, fallback_reason="manifest_invalid")

    return {
        "configured": True,
        "available": True,
        "id": manifest.id,
        "name": manifest.name,
        "version": manifest.version,
        "stylesheets": [f"{THEME_ASSET_URL_PREFIX}{item}" for item in manifest.stylesheets],
        "presence_module": (
            f"{THEME_ASSET_URL_PREFIX}{manifest.presence_module}" if manifest.presence_module else None
        ),
        "fallback_reason": None,
    }


def _open_pinned_regular_file(root_resolved: Path, target_resolved: Path) -> bytes:
    """Open and read a file under ``root_resolved`` segment-by-segment with ``O_NOFOLLOW``.

    This eliminates the TOCTOU window between containment checks and file serving: if any
    path component is swapped to a symlink after resolution, ``O_NOFOLLOW`` fails closed
    with ``ELOOP`` -> ``PermissionError``.
    """
    try:
        rel_parts = target_resolved.relative_to(root_resolved).parts
    except ValueError as exc:
        raise PermissionError("theme asset escapes theme directory") from exc
    if not rel_parts:
        raise PermissionError("unsafe theme asset path")

    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    file_flags = os.O_RDONLY | nofollow | getattr(os, "O_CLOEXEC", 0)

    cur_fd: int | None = None
    try:
        try:
            cur_fd = os.open(os.fspath(root_resolved), dir_flags | nofollow)
        except FileNotFoundError as exc:
            raise LookupError("theme directory unavailable") from exc
        except OSError as exc:
            raise PermissionError("theme directory unavailable") from exc

        for segment in rel_parts[:-1]:
            try:
                next_fd = os.open(segment, dir_flags | nofollow, dir_fd=cur_fd)
            except FileNotFoundError as exc:
                raise LookupError("theme asset missing") from exc
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EACCES):
                    raise PermissionError("theme asset escapes theme directory") from exc
                raise LookupError("theme asset unavailable") from exc
            os.close(cur_fd)
            cur_fd = next_fd

        try:
            file_fd = os.open(rel_parts[-1], file_flags, dir_fd=cur_fd)
        except FileNotFoundError as exc:
            raise LookupError("theme asset missing") from exc
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.EISDIR, errno.EACCES):
                raise PermissionError("theme asset escapes theme directory") from exc
            raise LookupError("theme asset unavailable") from exc

        try:
            st = os.fstat(file_fd)
            if not stat.S_ISREG(st.st_mode):
                raise PermissionError("theme asset must be a regular file")
            if st.st_size > MAX_THEME_ASSET_BYTES:
                raise PermissionError("theme asset exceeds size limit")
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(file_fd, 65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_THEME_ASSET_BYTES:
                    raise PermissionError("theme asset exceeds size limit")
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            os.close(file_fd)
    finally:
        if cur_fd is not None:
            os.close(cur_fd)


def read_theme_asset(asset_path: str, theme_dir: str | None = None) -> tuple[bytes, str]:
    """Validate and read a manifest-listed asset through a pinned ``O_NOFOLLOW`` file descriptor."""
    raw_dir = _raw_theme_dir(theme_dir)
    if not raw_dir:
        raise LookupError("theme is not configured")
    root_resolved, _ = _resolve_theme_root(raw_dir)
    resolved, media_type = resolve_theme_asset(asset_path, theme_dir=raw_dir)
    content = _open_pinned_regular_file(root_resolved, resolved)
    return content, media_type


def resolve_theme_asset(asset_path: str, theme_dir: str | None = None) -> tuple[Path, str]:
    """Resolve a manifest-listed asset inside ``theme_dir`` with its allowlisted MIME type."""
    raw_dir = _raw_theme_dir(theme_dir)
    if not raw_dir:
        raise LookupError("theme is not configured")

    if not isinstance(asset_path, str) or _has_unsafe_path_syntax(asset_path):
        raise PermissionError("unsafe theme asset path")

    normalized = "/".join(asset_path.split("/"))
    root_resolved, vault = _resolve_theme_root(raw_dir)
    try:
        manifest = _load_manifest(root_resolved, vault)
    except ValueError as exc:
        raise LookupError("theme manifest invalid") from exc

    if normalized not in manifest.allowed_asset_paths():
        raise LookupError("theme asset not listed in manifest")

    resolved = _resolve_contained_file(root_resolved, normalized, vault)
    suffix = PurePosixPath(normalized).suffix.lower()
    media_type = ALLOWED_ASSET_MEDIA_TYPES.get(suffix)
    if media_type is None:
        raise PermissionError("disallowed theme asset type")
    return resolved, media_type
