"""Public user appearance profile store and safe image asset pipeline (spec 414).

User appearance profiles live under ``build_paths().data_root / "appearance_profiles"``
(mode ``0o700``, outside every repository, zero schema migration) and are strictly
isolated from operator-configured themes (``JARVISOS_THEME_DIR``).

Only validated JSON settings and Pillow-verified, re-encoded raster images (PNG, JPEG,
WebP) are stored or served. CSS, JavaScript, HTML, SVG, fonts, and remote URLs are
rejected fail-closed.
"""

from __future__ import annotations

import errno
import io
import json
import os
import re
import stat
import tempfile
import uuid
import warnings
from datetime import UTC, datetime
from email.parser import BytesParser
from email.policy import default as email_default_policy
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.core.paths import build_paths

APPEARANCE_DIRNAME = "appearance_profiles"
APPEARANCE_ASSET_URL_PREFIX = "/system/appearance/assets/"

MAX_APPEARANCE_ASSET_BYTES = 5 * 1024 * 1024
MAX_APPEARANCE_ASSET_DIMENSION = 4096
MAX_APPEARANCE_ASSET_PIXELS = 16_000_000
MAX_MULTIPART_BODY_BYTES = MAX_APPEARANCE_ASSET_BYTES + 256 * 1024

WCAG_AA_TEXT_CONTRAST = 4.5
DEFAULT_LIGHT_BACKGROUND_HEX = "#E8F1E9"
DEFAULT_LIGHT_SURFACE_HEX = "#F7FCF8"
DEFAULT_LIGHT_TEXT_HEX = "#132318"

TEXTURE_AREAS = ("shell_background", "panel_surface", "header_banner")
ALLOWED_TEXT_SCALES = (100, 115, 125, 135, 150)
ALLOWED_PANEL_DENSITIES = ("compact", "comfortable", "spacious")

_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_ASSET_ID_RE = re.compile(r"^[0-9a-f]{32}\.(png|jpg|webp)$")
_PROFILE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")

_FORMAT_TO_EXT_AND_MIME: dict[str, tuple[str, str]] = {
    "PNG": ("png", "image/png"),
    "JPEG": ("jpg", "image/jpeg"),
    "WEBP": ("webp", "image/webp"),
}
_EXT_TO_ALLOWED_FORMAT: dict[str, str] = {
    ".png": "PNG",
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".webp": "WEBP",
}


class AppearanceProfileError(Exception):
    """Base error for user appearance profile operations."""


class AppearanceValidationError(AppearanceProfileError):
    """Raised when user appearance input or upload fails validation (HTTP 400)."""


class AppearanceNotFoundError(AppearanceProfileError):
    """Raised when a requested profile, revision, or asset does not exist (HTTP 404)."""


class AppearancePermissionError(AppearanceProfileError):
    """Raised when path containment or symlink checks fail (HTTP 403)."""


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _validate_hex_or_none(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Colour value must be a #RRGGBB hex string")
    stripped = value.strip()
    if not _HEX_COLOR_RE.fullmatch(stripped):
        raise ValueError("Colour value must be a strict #RRGGBB hex string")
    return stripped.upper()


def _validate_asset_id_or_none(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _ASSET_ID_RE.fullmatch(value):
        raise ValueError("Texture reference must be a valid local image asset_id or null")
    return value


def _validate_profile_name(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Profile name must be a string")
    stripped = value.strip()
    if not stripped or len(stripped) > 80:
        raise ValueError("Profile name must be between 1 and 80 characters")
    return stripped


def _reject_bool_int(value: Any, *, field_name: str) -> Any:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be an integer, not a boolean")
    return value


class AppearanceSettings(BaseModel):
    """Strict visual settings stored in a user appearance profile."""

    model_config = ConfigDict(extra="forbid")

    background_hex: str | None = None
    surface_hex: str | None = None
    text_hex: str | None = None
    accent_hex: str | None = None
    text_scale: Literal[100, 115, 125, 135, 150] = 100
    sidebar_width_px: int | None = Field(default=None, ge=180, le=360)
    sidecar_width_px: int | None = Field(default=None, ge=300, le=640)
    panel_density: Literal["compact", "comfortable", "spacious"] = "comfortable"

    @field_validator("background_hex", "surface_hex", "text_hex", "accent_hex", mode="before")
    @classmethod
    def _check_hex(cls, value: Any) -> str | None:
        return _validate_hex_or_none(value)

    @field_validator("text_scale", "sidebar_width_px", "sidecar_width_px", mode="before")
    @classmethod
    def _check_int_not_bool(cls, value: Any, info: Any) -> Any:
        return _reject_bool_int(value, field_name=info.field_name)


class AppearanceTextures(BaseModel):
    """Named-area texture map pointing only to validated local image asset ids."""

    model_config = ConfigDict(extra="forbid")

    shell_background: str | None = None
    panel_surface: str | None = None
    header_banner: str | None = None

    @field_validator("shell_background", "panel_surface", "header_banner", mode="before")
    @classmethod
    def _check_asset_id(cls, value: Any) -> str | None:
        return _validate_asset_id_or_none(value)


class AppearanceRevision(BaseModel):
    """Append-only revision snapshot within a user appearance profile."""

    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)
    saved_at: str
    settings: AppearanceSettings
    textures: AppearanceTextures


class AppearanceProfile(BaseModel):
    """Persisted user appearance profile with append-only revision history."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    created_at: str
    updated_at: str
    settings: AppearanceSettings
    textures: AppearanceTextures
    revisions: list[AppearanceRevision] = Field(min_length=1)

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        if not _PROFILE_ID_RE.fullmatch(value):
            raise ValueError("Invalid profile id")
        return value

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        return _validate_profile_name(value)


class AppearanceStateFile(BaseModel):
    """Active and last-working profile pointers."""

    model_config = ConfigDict(extra="forbid")

    active_profile_id: str | None = None
    last_working_profile_id: str | None = None

    @field_validator("active_profile_id", "last_working_profile_id")
    @classmethod
    def _check_optional_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _PROFILE_ID_RE.fullmatch(value):
            raise ValueError("Invalid profile id in appearance state")
        return value


class AppearanceProfileCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    settings: AppearanceSettings = Field(default_factory=AppearanceSettings)
    textures: AppearanceTextures = Field(default_factory=AppearanceTextures)
    activate: bool = False

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        return _validate_profile_name(value)

    @field_validator("settings", mode="before")
    @classmethod
    def _default_settings_if_none(cls, value: Any) -> Any:
        return {} if value is None else value

    @field_validator("textures", mode="before")
    @classmethod
    def _default_textures_if_none(cls, value: Any) -> Any:
        return {} if value is None else value


class AppearanceProfileUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    settings: AppearanceSettings = Field(default_factory=AppearanceSettings)
    textures: AppearanceTextures = Field(default_factory=AppearanceTextures)

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_profile_name(value)

    @field_validator("settings", mode="before")
    @classmethod
    def _default_settings_if_none(cls, value: Any) -> Any:
        return {} if value is None else value

    @field_validator("textures", mode="before")
    @classmethod
    def _default_textures_if_none(cls, value: Any) -> Any:
        return {} if value is None else value


class AppearanceProfileDuplicateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    activate: bool = False

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        return _validate_profile_name(value)


class AppearanceProfileRenameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        return _validate_profile_name(value)


class AppearanceProfileRestoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)

    @field_validator("revision", mode="before")
    @classmethod
    def _check_revision(cls, value: Any) -> Any:
        return _reject_bool_int(value, field_name="revision")


class AppearanceActiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile_id: str | None = None

    @field_validator("profile_id")
    @classmethod
    def _check_profile_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _PROFILE_ID_RE.fullmatch(value):
            raise ValueError("Invalid profile id")
        return value


def _srgb_channel_to_linear(channel: int) -> float:
    normalized = channel / 255.0
    if normalized <= 0.04045:
        return normalized / 12.92
    return ((normalized + 0.055) / 1.055) ** 2.4


def _relative_luminance(hex_color: str) -> float:
    r = _srgb_channel_to_linear(int(hex_color[1:3], 16))
    g = _srgb_channel_to_linear(int(hex_color[3:5], 16))
    b = _srgb_channel_to_linear(int(hex_color[5:7], 16))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def wcag_contrast_ratio(first_hex: str, second_hex: str) -> float:
    """Compute WCAG 2.1 contrast ratio between two ``#RRGGBB`` colours."""
    first = _relative_luminance(first_hex)
    second = _relative_luminance(second_hex)
    lighter = max(first, second)
    darker = min(first, second)
    return (lighter + 0.05) / (darker + 0.05)


def evaluate_profile_contrast(settings: AppearanceSettings | dict[str, Any]) -> dict[str, Any]:
    """Evaluate WCAG 2.1 AA (4.5:1) contrast for text on background and text on surface."""
    parsed = settings if isinstance(settings, AppearanceSettings) else AppearanceSettings.model_validate(settings)
    warnings_list: list[str] = []

    text_on_background_ratio: float | None = None
    if parsed.text_hex is not None or parsed.background_hex is not None:
        text_hex = parsed.text_hex or DEFAULT_LIGHT_TEXT_HEX
        bg_hex = parsed.background_hex or DEFAULT_LIGHT_BACKGROUND_HEX
        ratio = wcag_contrast_ratio(text_hex, bg_hex)
        text_on_background_ratio = round(ratio, 2)
        if ratio < WCAG_AA_TEXT_CONTRAST:
            warnings_list.append(
                f"Contrasto testo/sfondo {text_on_background_ratio:.2f}:1 inferiore al minimo WCAG AA (4.5:1)."
            )

    text_on_surface_ratio: float | None = None
    if parsed.text_hex is not None or parsed.surface_hex is not None:
        text_hex = parsed.text_hex or DEFAULT_LIGHT_TEXT_HEX
        surface_hex = parsed.surface_hex or DEFAULT_LIGHT_SURFACE_HEX
        ratio = wcag_contrast_ratio(text_hex, surface_hex)
        text_on_surface_ratio = round(ratio, 2)
        if ratio < WCAG_AA_TEXT_CONTRAST:
            warnings_list.append(
                f"Contrasto testo/superficie {text_on_surface_ratio:.2f}:1 inferiore al minimo WCAG AA (4.5:1)."
            )

    return {
        "threshold": WCAG_AA_TEXT_CONTRAST,
        "text_on_background_ratio": text_on_background_ratio,
        "text_on_surface_ratio": text_on_surface_ratio,
        "below_wcag_aa": bool(warnings_list),
        "warnings": warnings_list,
    }


def _storage_root(data_root: Path | None = None) -> Path:
    base = data_root if data_root is not None else build_paths().data_root
    return base / APPEARANCE_DIRNAME


def _ensure_private_dir(path: Path) -> Path:
    if path.is_symlink():
        raise AppearancePermissionError("Appearance storage directory cannot be a symlink.")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def _ensure_storage_tree(data_root: Path | None = None) -> tuple[Path, Path, Path, Path]:
    root = _ensure_private_dir(_storage_root(data_root))
    profiles_dir = _ensure_private_dir(root / "profiles")
    assets_dir = _ensure_private_dir(root / "assets")
    originals_dir = _ensure_private_dir(assets_dir / "originals")
    safe_dir = _ensure_private_dir(assets_dir / "safe")
    return root, profiles_dir, originals_dir, safe_dir


def _atomic_write_bytes(target: Path, payload: bytes) -> None:
    if target.is_symlink():
        raise AppearancePermissionError("Target file cannot be a symlink.")
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=target.parent)
    tmp_path = Path(tmp_name)
    try:
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _atomic_write_json(target: Path, data: dict[str, Any]) -> None:
    encoded = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    _atomic_write_bytes(target, encoded)


def _open_pinned_regular_file(
    root_dir: Path,
    rel_parts: tuple[str, ...],
    *,
    max_bytes: int,
) -> bytes:
    """Open and read a regular file under ``root_dir`` segment-by-segment with ``O_NOFOLLOW``."""
    if not rel_parts:
        raise AppearancePermissionError("Unsafe appearance file path.")

    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    file_flags = os.O_RDONLY | nofollow | getattr(os, "O_CLOEXEC", 0)

    cur_fd: int | None = None
    try:
        try:
            cur_fd = os.open(os.fspath(root_dir), dir_flags | nofollow)
        except FileNotFoundError as exc:
            raise AppearanceNotFoundError("Appearance asset not found.") from exc
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EACCES):
                raise AppearancePermissionError("Appearance storage directory is unsafe.") from exc
            raise AppearanceNotFoundError("Appearance storage unavailable.") from exc

        for segment in rel_parts[:-1]:
            try:
                next_fd = os.open(segment, dir_flags | nofollow, dir_fd=cur_fd)
            except FileNotFoundError as exc:
                raise AppearanceNotFoundError("Appearance asset not found.") from exc
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EACCES):
                    raise AppearancePermissionError("Appearance asset path escapes storage root.") from exc
                raise AppearanceNotFoundError("Appearance asset unavailable.") from exc
            os.close(cur_fd)
            cur_fd = next_fd

        try:
            file_fd = os.open(rel_parts[-1], file_flags, dir_fd=cur_fd)
        except FileNotFoundError as exc:
            raise AppearanceNotFoundError("Appearance asset not found.") from exc
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.EISDIR, errno.EACCES):
                raise AppearancePermissionError("Appearance asset symlink or non-regular file rejected.") from exc
            raise AppearanceNotFoundError("Appearance asset unavailable.") from exc

        try:
            st = os.fstat(file_fd)
            if not stat.S_ISREG(st.st_mode):
                raise AppearancePermissionError("Appearance asset must be a regular file.")
            if st.st_size > max_bytes:
                raise AppearancePermissionError("Appearance asset exceeds size limit.")
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(file_fd, 65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise AppearancePermissionError("Appearance asset exceeds size limit.")
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            os.close(file_fd)
    finally:
        if cur_fd is not None:
            os.close(cur_fd)


def extract_upload_bytes_and_filename(
    body: bytes,
    *,
    content_type: str = "",
    header_filename: str | None = None,
    query_filename: str | None = None,
) -> tuple[bytes, str | None]:
    """Extract raw image bytes and filename from multipart/form-data or raw binary body."""
    if len(body) > MAX_MULTIPART_BODY_BYTES:
        raise AppearanceValidationError("Uploaded image exceeds maximum size of 5 MiB.")

    lowered_ct = content_type.strip().lower()
    if lowered_ct.startswith("multipart/form-data"):
        raw_message = (
            b"Content-Type: "
            + content_type.encode("latin-1", errors="ignore")
            + b"\r\nMIME-Version: 1.0\r\n\r\n"
            + body
        )
        msg = BytesParser(policy=email_default_policy).parsebytes(raw_message)
        if not msg.is_multipart():
            raise AppearanceValidationError("Malformed multipart image upload.")
        selected_bytes: bytes | None = None
        selected_name: str | None = None
        for part in msg.iter_parts():
            field_name = part.get_param("name", header="content-disposition")
            part_filename = part.get_filename()
            payload = part.get_payload(decode=True)
            if not isinstance(payload, bytes):
                continue
            if field_name == "file" or part_filename is not None:
                selected_bytes = payload
                selected_name = part_filename
                break
            if selected_bytes is None:
                selected_bytes = payload
                selected_name = part_filename
        if selected_bytes is None:
            raise AppearanceValidationError("No image file found in multipart upload.")
        return selected_bytes, selected_name or header_filename or query_filename

    return body, header_filename or query_filename


def _validate_filename_extension(filename: str | None, detected_format: str) -> None:
    if not filename:
        return
    clean_name = filename.strip()
    if not clean_name:
        return
    suffix = PurePosixPath(clean_name.replace("\\", "/")).suffix.lower()
    if not suffix:
        return
    expected_format = _EXT_TO_ALLOWED_FORMAT.get(suffix)
    if expected_format is None:
        raise AppearanceValidationError(
            "Unsupported file extension; only PNG, JPEG, and WebP images are allowed."
        )
    if expected_format != detected_format:
        raise AppearanceValidationError(
            "File extension does not match actual image contents."
        )


def _reencode_safe_image(content: bytes, pil_format: str) -> bytes:
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(content)) as img:
            img.load()
            if pil_format == "JPEG":
                if img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info):
                    rgba = img.convert("RGBA")
                    background = Image.new("RGB", rgba.size, (255, 255, 255))
                    background.paste(rgba, mask=rgba.split()[3])
                    converted = background
                else:
                    converted = img.convert("RGB")
            else:
                if img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info):
                    converted = img.convert("RGBA")
                elif img.mode == "L":
                    converted = img.copy()
                else:
                    converted = img.convert("RGB")

            clean = Image.new(converted.mode, converted.size)
            clean.paste(converted)

            out = io.BytesIO()
            if pil_format == "PNG":
                clean.save(out, format="PNG", optimize=True)
            elif pil_format == "JPEG":
                clean.save(out, format="JPEG", quality=92, optimize=True)
            elif pil_format == "WEBP":
                clean.save(out, format="WEBP", quality=90)
            else:
                raise AppearanceValidationError("Unsupported image format.")
            return out.getvalue()


def upload_appearance_asset(
    content: bytes,
    filename: str | None = None,
    *,
    data_root: Path | None = None,
) -> dict[str, Any]:
    """Validate an uploaded image, save verbatim original and safe re-encoded copy."""
    if not isinstance(content, (bytes, bytearray)) or len(content) == 0:
        raise AppearanceValidationError("Uploaded image file is empty.")
    raw_bytes = bytes(content)
    if len(raw_bytes) > MAX_APPEARANCE_ASSET_BYTES:
        raise AppearanceValidationError("Uploaded image exceeds maximum size of 5 MiB.")

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw_bytes)) as probe:
                pil_format = (probe.format or "").upper()
                if pil_format not in _FORMAT_TO_EXT_AND_MIME:
                    raise AppearanceValidationError(
                        "Unsupported image format; only PNG, JPEG, and WebP images are allowed."
                    )
                width, height = probe.size
                if width < 1 or height < 1:
                    raise AppearanceValidationError("Image dimensions must be positive.")
                if width > MAX_APPEARANCE_ASSET_DIMENSION or height > MAX_APPEARANCE_ASSET_DIMENSION:
                    raise AppearanceValidationError("Image dimensions exceed maximum of 4096x4096 pixels.")
                if width * height > MAX_APPEARANCE_ASSET_PIXELS:
                    raise AppearanceValidationError("Image pixel count exceeds maximum of 16,000,000 pixels.")
                probe.verify()
    except AppearanceValidationError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning, SyntaxError, ValueError, OSError, EOFError) as exc:
        raise AppearanceValidationError(
            "Invalid or corrupted image file; only valid PNG, JPEG, and WebP images are allowed."
        ) from exc

    _validate_filename_extension(filename, pil_format)

    try:
        safe_bytes = _reencode_safe_image(raw_bytes, pil_format)
    except AppearanceValidationError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning, ValueError, OSError, EOFError) as exc:
        raise AppearanceValidationError("Image could not be safely decoded and re-encoded.") from exc

    ext, media_type = _FORMAT_TO_EXT_AND_MIME[pil_format]
    asset_id = f"{uuid.uuid4().hex}.{ext}"

    _, _, originals_dir, safe_dir = _ensure_storage_tree(data_root)
    original_path = originals_dir / asset_id
    safe_path = safe_dir / asset_id

    _atomic_write_bytes(original_path, raw_bytes)
    try:
        _atomic_write_bytes(safe_path, safe_bytes)
    except Exception:
        try:
            original_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return {
        "asset_id": asset_id,
        "media_type": media_type,
        "width": width,
        "height": height,
        "url": f"{APPEARANCE_ASSET_URL_PREFIX}{asset_id}",
    }


def read_safe_appearance_asset(
    asset_id: str,
    *,
    data_root: Path | None = None,
) -> tuple[bytes, str]:
    """Read a safe re-encoded appearance asset using strict id validation and ``O_NOFOLLOW``."""
    if not isinstance(asset_id, str) or not _ASSET_ID_RE.fullmatch(asset_id):
        raise AppearancePermissionError("Invalid appearance asset identifier.")

    root = _storage_root(data_root)
    if not root.exists():
        raise AppearanceNotFoundError("Appearance asset not found.")
    if root.is_symlink():
        raise AppearancePermissionError("Appearance storage directory is unsafe.")

    content = _open_pinned_regular_file(
        root,
        ("assets", "safe", asset_id),
        max_bytes=MAX_APPEARANCE_ASSET_BYTES,
    )
    suffix = PurePosixPath(asset_id).suffix.lower()
    media_type = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".webp": "image/webp",
    }.get(suffix)
    if media_type is None:
        raise AppearancePermissionError("Invalid appearance asset type.")
    return content, media_type


def _serialize_profile(profile: AppearanceProfile) -> dict[str, Any]:
    payload = profile.model_dump()
    payload["contrast"] = evaluate_profile_contrast(profile.settings)
    return payload


def _read_state_file(data_root: Path | None = None) -> tuple[AppearanceStateFile, bool]:
    root = _storage_root(data_root)
    state_path = root / "state.json"
    if not root.exists() or not state_path.exists():
        return AppearanceStateFile(), False
    if root.is_symlink() or state_path.is_symlink():
        return AppearanceStateFile(), True
    try:
        raw = _open_pinned_regular_file(root, ("state.json",), max_bytes=256 * 1024)
        parsed = json.loads(raw.decode("utf-8"))
        return AppearanceStateFile.model_validate(parsed), False
    except (AppearanceProfileError, UnicodeDecodeError, json.JSONDecodeError, ValidationError, OSError):
        return AppearanceStateFile(), True


def _write_state_file(state: AppearanceStateFile, *, data_root: Path | None = None) -> None:
    root, _, _, _ = _ensure_storage_tree(data_root)
    _atomic_write_json(root / "state.json", state.model_dump())


def _load_profile(profile_id: str, *, data_root: Path | None = None) -> AppearanceProfile:
    if not isinstance(profile_id, str) or not _PROFILE_ID_RE.fullmatch(profile_id):
        raise AppearanceValidationError("Invalid profile identifier.")
    root = _storage_root(data_root)
    if not root.exists():
        raise AppearanceNotFoundError("Appearance profile not found.")
    if root.is_symlink():
        raise AppearancePermissionError("Appearance storage directory is unsafe.")
    raw = _open_pinned_regular_file(
        root,
        ("profiles", f"{profile_id}.json"),
        max_bytes=4 * 1024 * 1024,
    )
    try:
        payload = json.loads(raw.decode("utf-8"))
        return AppearanceProfile.model_validate(payload)
    except (UnicodeDecodeError, json.JSONDecodeError, ValidationError) as exc:
        raise AppearanceValidationError("Appearance profile data is corrupt or invalid.") from exc


def _write_profile(profile: AppearanceProfile, *, data_root: Path | None = None) -> None:
    _, profiles_dir, _, _ = _ensure_storage_tree(data_root)
    _atomic_write_json(profiles_dir / f"{profile.id}.json", profile.model_dump())


def get_active_appearance_state(*, data_root: Path | None = None) -> dict[str, Any]:
    """Return active appearance profile with automatic fallback to last working profile or default."""
    state, state_corrupt = _read_state_file(data_root)
    if state_corrupt:
        return {
            "active_profile_id": None,
            "last_working_profile_id": None,
            "active_profile": None,
            "fallback_used": True,
            "fallback_reason": "state_corrupt",
        }

    if state.active_profile_id is None:
        return {
            "active_profile_id": None,
            "last_working_profile_id": state.last_working_profile_id,
            "active_profile": None,
            "fallback_used": False,
            "fallback_reason": None,
        }

    try:
        active = _load_profile(state.active_profile_id, data_root=data_root)
        return {
            "active_profile_id": active.id,
            "last_working_profile_id": state.last_working_profile_id,
            "active_profile": _serialize_profile(active),
            "fallback_used": False,
            "fallback_reason": None,
        }
    except AppearanceProfileError:
        pass

    fallback_id = state.last_working_profile_id
    if fallback_id and fallback_id != state.active_profile_id:
        try:
            fallback = _load_profile(fallback_id, data_root=data_root)
            return {
                "active_profile_id": fallback.id,
                "last_working_profile_id": fallback.id,
                "active_profile": _serialize_profile(fallback),
                "fallback_used": True,
                "fallback_reason": "active_profile_invalid_fallback_to_last_working",
            }
        except AppearanceProfileError:
            pass

    return {
        "active_profile_id": None,
        "last_working_profile_id": None,
        "active_profile": None,
        "fallback_used": True,
        "fallback_reason": "active_and_fallback_unavailable",
    }


def list_profiles(*, data_root: Path | None = None) -> dict[str, Any]:
    """List valid stored appearance profiles together with active state and fallback metadata."""
    root = _storage_root(data_root)
    profiles_dir = root / "profiles"
    profiles: list[dict[str, Any]] = []
    if profiles_dir.exists() and not root.is_symlink() and not profiles_dir.is_symlink():
        for entry in sorted(profiles_dir.iterdir(), key=lambda p: p.name):
            if entry.suffix != ".json" or entry.is_symlink() or not entry.is_file():
                continue
            profile_id = entry.stem
            if not _PROFILE_ID_RE.fullmatch(profile_id):
                continue
            try:
                loaded = _load_profile(profile_id, data_root=data_root)
                profiles.append(_serialize_profile(loaded))
            except AppearanceProfileError:
                continue

    profiles.sort(key=lambda item: (item["updated_at"], item["id"]), reverse=True)
    active_state = get_active_appearance_state(data_root=data_root)
    return {
        "profiles": profiles,
        **active_state,
    }


def create_profile(
    name: str,
    settings: AppearanceSettings | dict[str, Any] | None = None,
    textures: AppearanceTextures | dict[str, Any] | None = None,
    *,
    activate: bool = False,
    data_root: Path | None = None,
) -> dict[str, Any]:
    """Create a named appearance profile with initial revision 1."""
    clean_name = _validate_profile_name(name)
    parsed_settings = (
        settings
        if isinstance(settings, AppearanceSettings)
        else AppearanceSettings.model_validate({} if settings is None else settings)
    )
    parsed_textures = (
        textures
        if isinstance(textures, AppearanceTextures)
        else AppearanceTextures.model_validate({} if textures is None else textures)
    )
    now = _utc_now_iso()
    profile = AppearanceProfile(
        id=uuid.uuid4().hex,
        name=clean_name,
        created_at=now,
        updated_at=now,
        settings=parsed_settings,
        textures=parsed_textures,
        revisions=[
            AppearanceRevision(
                revision=1,
                saved_at=now,
                settings=parsed_settings,
                textures=parsed_textures,
            )
        ],
    )
    _write_profile(profile, data_root=data_root)
    if activate:
        state, _ = _read_state_file(data_root)
        prev_working = _resolve_previous_working_id(state, new_active_id=profile.id, data_root=data_root)
        _write_state_file(
            AppearanceStateFile(
                active_profile_id=profile.id,
                last_working_profile_id=prev_working,
            ),
            data_root=data_root,
        )
    return _serialize_profile(profile)


def update_profile(
    profile_id: str,
    *,
    name: str | None = None,
    settings: AppearanceSettings | dict[str, Any],
    textures: AppearanceTextures | dict[str, Any] | None = None,
    data_root: Path | None = None,
) -> dict[str, Any]:
    """Update a profile's settings/textures and append an immutable revision snapshot."""
    existing = _load_profile(profile_id, data_root=data_root)
    clean_name = _validate_profile_name(name) if name is not None else existing.name
    parsed_settings = (
        settings
        if isinstance(settings, AppearanceSettings)
        else AppearanceSettings.model_validate(settings)
    )
    parsed_textures = (
        textures
        if isinstance(textures, AppearanceTextures)
        else AppearanceTextures.model_validate({} if textures is None else textures)
    )
    now = _utc_now_iso()
    next_rev = max(rev.revision for rev in existing.revisions) + 1
    new_revision = AppearanceRevision(
        revision=next_rev,
        saved_at=now,
        settings=parsed_settings,
        textures=parsed_textures,
    )
    updated = AppearanceProfile(
        id=existing.id,
        name=clean_name,
        created_at=existing.created_at,
        updated_at=now,
        settings=parsed_settings,
        textures=parsed_textures,
        revisions=[*existing.revisions, new_revision],
    )
    _write_profile(updated, data_root=data_root)

    # Saving the active profile keeps a distinct fallback; it only fills an empty one.
    state, _ = _read_state_file(data_root)
    if state.active_profile_id == updated.id and state.last_working_profile_id is None:
        _write_state_file(
            AppearanceStateFile(
                active_profile_id=updated.id,
                last_working_profile_id=updated.id,
            ),
            data_root=data_root,
        )
    return _serialize_profile(updated)


def duplicate_profile(
    profile_id: str,
    name: str,
    *,
    activate: bool = False,
    data_root: Path | None = None,
) -> dict[str, Any]:
    """Duplicate an existing profile under a new name with fresh revision 1."""
    source = _load_profile(profile_id, data_root=data_root)
    return create_profile(
        name=name,
        settings=source.settings.model_copy(),
        textures=source.textures.model_copy(),
        activate=activate,
        data_root=data_root,
    )


def rename_profile(
    profile_id: str,
    name: str,
    *,
    data_root: Path | None = None,
) -> dict[str, Any]:
    """Rename an existing profile without altering revision history."""
    existing = _load_profile(profile_id, data_root=data_root)
    clean_name = _validate_profile_name(name)
    updated = AppearanceProfile(
        id=existing.id,
        name=clean_name,
        created_at=existing.created_at,
        updated_at=_utc_now_iso(),
        settings=existing.settings,
        textures=existing.textures,
        revisions=existing.revisions,
    )
    _write_profile(updated, data_root=data_root)
    return _serialize_profile(updated)


def restore_revision(
    profile_id: str,
    revision: int,
    *,
    data_root: Path | None = None,
) -> dict[str, Any]:
    """Restore a prior revision snapshot by appending a new head revision."""
    existing = _load_profile(profile_id, data_root=data_root)
    target = next((rev for rev in existing.revisions if rev.revision == revision), None)
    if target is None:
        raise AppearanceNotFoundError("Requested appearance revision not found.")
    return update_profile(
        profile_id,
        settings=target.settings.model_copy(),
        textures=target.textures.model_copy(),
        data_root=data_root,
    )


def delete_profile(profile_id: str, *, data_root: Path | None = None) -> dict[str, Any]:
    """Delete a stored appearance profile and reset active state to default if needed."""
    _load_profile(profile_id, data_root=data_root)
    _, profiles_dir, _, _ = _ensure_storage_tree(data_root)
    target = profiles_dir / f"{profile_id}.json"
    if target.is_symlink():
        raise AppearancePermissionError("Profile path cannot be a symlink.")
    target.unlink(missing_ok=True)

    state, _ = _read_state_file(data_root)
    next_active = None if state.active_profile_id == profile_id else state.active_profile_id
    next_last = None if state.last_working_profile_id == profile_id else state.last_working_profile_id
    if next_active != state.active_profile_id or next_last != state.last_working_profile_id:
        _write_state_file(
            AppearanceStateFile(active_profile_id=next_active, last_working_profile_id=next_last),
            data_root=data_root,
        )

    return {
        "deleted_profile_id": profile_id,
        **get_active_appearance_state(data_root=data_root),
    }


def _resolve_previous_working_id(
    state: AppearanceStateFile,
    *,
    new_active_id: str,
    data_root: Path | None = None,
) -> str:
    """Keep the prior valid active profile as last_working when switching profiles."""
    for candidate in (state.active_profile_id, state.last_working_profile_id):
        if candidate and candidate != new_active_id:
            try:
                _load_profile(candidate, data_root=data_root)
                return candidate
            except AppearanceProfileError:
                continue
    return new_active_id


def activate_profile(profile_id: str | None, *, data_root: Path | None = None) -> dict[str, Any]:
    """Activate a validated profile, or pass ``None`` to reset to the default look."""
    state, _ = _read_state_file(data_root)
    if profile_id is None:
        last_working: str | None = None
        for candidate in (state.active_profile_id, state.last_working_profile_id):
            if candidate is not None:
                try:
                    _load_profile(candidate, data_root=data_root)
                    last_working = candidate
                    break
                except AppearanceProfileError:
                    continue
        _write_state_file(
            AppearanceStateFile(active_profile_id=None, last_working_profile_id=last_working),
            data_root=data_root,
        )
        return get_active_appearance_state(data_root=data_root)

    profile = _load_profile(profile_id, data_root=data_root)
    prev_working = _resolve_previous_working_id(state, new_active_id=profile.id, data_root=data_root)
    _write_state_file(
        AppearanceStateFile(active_profile_id=profile.id, last_working_profile_id=prev_working),
        data_root=data_root,
    )
    return get_active_appearance_state(data_root=data_root)
