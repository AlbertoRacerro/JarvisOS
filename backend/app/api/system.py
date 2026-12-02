import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response

from app.core.appearance_profiles import (
    MAX_MULTIPART_BODY_BYTES,
    AppearanceActiveRequest,
    AppearanceNotFoundError,
    AppearancePermissionError,
    AppearanceProfileCreateRequest,
    AppearanceProfileDuplicateRequest,
    AppearanceProfileError,
    AppearanceProfileRenameRequest,
    AppearanceProfileRestoreRequest,
    AppearanceProfileUpdateRequest,
    AppearanceValidationError,
    activate_profile,
    create_profile,
    delete_profile,
    duplicate_profile,
    extract_upload_bytes_and_filename,
    list_profiles,
    read_safe_appearance_asset,
    rename_profile,
    restore_revision,
    update_profile,
    upload_appearance_asset,
)
from app.core.bootstrap import initialize_storage
from app.core.config import get_settings
from app.core.database import get_database_info
from app.core.packs import default_workspace_slug, load_packs
from app.core.paths import build_paths
from app.core.theme_loader import get_theme_descriptor, read_theme_asset
from app.core.vault import vault_status
from app.modules.ai.gateway import AIGateway
from app.modules.ai.settings import ensure_ai_settings

router = APIRouter(prefix="/system", tags=["system"])

BACKUP_STATUS_FILE_ENV = "JARVISOS_BACKUP_STATUS_FILE"
BACKUP_STALE_AFTER = timedelta(hours=48)


def _backup_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def backup_status(now: datetime | None = None) -> dict[str, object]:
    """The host backup's last outcome (spec 379): times and a state only, never a path, key or restic text."""
    override = os.environ.get(BACKUP_STATUS_FILE_ENV, "").strip()
    path = Path(override) if override else Path.home() / ".local" / "state" / "jarvisos-backup" / "status.json"
    empty = {"last_success_at": None, "last_restore_test_at": None, "last_restore_test_ok": None}
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {"state": "never", **empty}
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return {"state": "failed", **empty}
    success, failure = _backup_time(data.get("last_success_at")), _backup_time(data.get("last_failure_at"))
    restore_at = _backup_time(data.get("last_restore_test_at"))
    restore_ok = data.get("last_restore_test_ok")
    if failure and (success is None or failure > success):
        state = "failed"
    elif success is None:
        state = "never"
    elif (now or datetime.now(UTC)) - success > BACKUP_STALE_AFTER:
        state = "stale"
    else:
        state = "ok"
    return {
        "state": state,
        "last_success_at": success.isoformat() if success else None,
        "last_restore_test_at": restore_at.isoformat() if restore_at else None,
        "last_restore_test_ok": restore_ok if isinstance(restore_ok, bool) and restore_at else None,
    }


@router.get("/info")
def system_info() -> dict[str, object]:
    settings = get_settings()
    paths = build_paths(settings)
    database = get_database_info()
    ai_status = AIGateway().status() if database.initialized else None

    return {
        "status": "ok",
        "app_name": settings.app_name,
        "version": settings.app_version,
        "environment": settings.environment,
        "data_root": str(paths.data_root),
        "data_root_exists": paths.data_root_exists,
        "paths": paths.as_strings(),
        "database": {
            "engine": database.engine,
            "database_file": database.database_file,
            "configured": database.configured,
            "ready": database.ready,
            "initialized": database.initialized,
            "bootstrap_required": database.bootstrap_required,
            "bootstrap_action": database.bootstrap_action,
            "schema": {
                "current_migration_id": database.schema_current.migration_id,
                "current_migration_name": database.schema_current.name,
                "current_migration_status": database.schema_current.status,
                "current_migration_applied_at": database.schema_current.applied_at,
                "applied_migration_count": database.applied_migration_count,
            },
        },
        "ai": {
            "provider": ai_status.default_ai_provider if ai_status else settings.ai_provider,
            "gateway_configured": True,
            "provider_configured": bool(
                ai_status
                and (
                    ai_status.active_provider_mode == "fake"
                    or ai_status.scaleway_api_key_configured
                )
            ),
            "provider_calls_enabled": bool(ai_status and ai_status.external_calls_allowed),
            "provider_mode": ai_status.active_provider_mode if ai_status else "not_initialized",
            "monthly_budget_usd": ai_status.monthly_api_budget_usd if ai_status else 0,
            "spend_month_to_date_usd": ai_status.spend_month_to_date_usd if ai_status else 0,
            "scaleway_enabled": ai_status.scaleway_enabled if ai_status else False,
            "scaleway_api_key_configured": ai_status.scaleway_api_key_configured if ai_status else False,
            "scaleway_provider_implementation": ai_status.scaleway_provider_implementation if ai_status else "not_initialized",
            "scaleway_smoke_test_enabled": ai_status.scaleway_smoke_test_enabled if ai_status else False,
            "scaleway_live_smoke_test_enabled": ai_status.scaleway_live_smoke_test_enabled if ai_status else False,
            "scaleway_monthly_token_cap": ai_status.scaleway_monthly_token_cap if ai_status else 0,
            "scaleway_hard_stop_token_cap": ai_status.scaleway_hard_stop_token_cap if ai_status else 0,
            "scaleway_free_tier_reference_tokens": ai_status.scaleway_free_tier_reference_tokens if ai_status else 0,
            "scaleway_input_tokens_month_to_date": ai_status.scaleway_input_tokens_month_to_date if ai_status else 0,
            "scaleway_output_tokens_month_to_date": ai_status.scaleway_output_tokens_month_to_date if ai_status else 0,
            "blocking_reason": ai_status.blocking_reason if ai_status else "database_not_initialized",
        },
        "backup": backup_status(),
    }


@router.post("/initialize")
def initialize_system() -> dict[str, object]:
    database = initialize_storage(seed_default=True)
    ai_settings = ensure_ai_settings()
    return {
        "status": "ok",
        "database": {
            "engine": database.engine,
            "database_file": database.database_file,
            "ready": database.ready,
            "initialized": database.initialized,
            "bootstrap_required": database.bootstrap_required,
            "bootstrap_action": database.bootstrap_action,
            "schema": {
                "current_migration_id": database.schema_current.migration_id,
                "current_migration_name": database.schema_current.name,
                "current_migration_status": database.schema_current.status,
                "current_migration_applied_at": database.schema_current.applied_at,
                "applied_migration_count": database.applied_migration_count,
            },
        },
        "default_workspace": default_workspace_slug(),
        "packs": [{"id": pack.id, "ui_labels": pack.ui_labels} for pack in load_packs()],
        "vault": vault_status(),
        "ai_settings": {
            "monthly_api_budget_usd": ai_settings.monthly_api_budget_usd,
            "provider_mode": ai_settings.provider_mode,
        },
    }


@router.get("/theme")
def system_theme() -> dict[str, Any]:
    return get_theme_descriptor()


@router.get("/theme/assets/{asset_path:path}")
def system_theme_asset(asset_path: str) -> Response:
    try:
        content, media_type = read_theme_asset(asset_path)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail="Theme asset forbidden") from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Theme asset not found") from exc
    return Response(
        content=content,
        media_type=media_type,
        headers={"X-Content-Type-Options": "nosniff"},
    )


def _appearance_http_error(exc: AppearanceProfileError) -> HTTPException:
    if isinstance(exc, AppearancePermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, AppearanceNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, AppearanceValidationError):
        return HTTPException(status_code=400, detail=str(exc))
    return HTTPException(status_code=400, detail="Appearance operation failed.")


@router.get("/appearance/profiles")
def system_list_appearance_profiles() -> dict[str, Any]:
    return list_profiles()


@router.post("/appearance/profiles", status_code=201)
def system_create_appearance_profile(payload: AppearanceProfileCreateRequest) -> dict[str, Any]:
    try:
        return create_profile(
            name=payload.name,
            settings=payload.settings,
            textures=payload.textures,
            activate=payload.activate,
        )
    except AppearanceProfileError as exc:
        raise _appearance_http_error(exc) from exc


@router.put("/appearance/profiles/{profile_id}")
def system_update_appearance_profile(
    profile_id: str,
    payload: AppearanceProfileUpdateRequest,
) -> dict[str, Any]:
    try:
        return update_profile(
            profile_id,
            name=payload.name,
            settings=payload.settings,
            textures=payload.textures,
        )
    except AppearanceProfileError as exc:
        raise _appearance_http_error(exc) from exc


@router.delete("/appearance/profiles/{profile_id}")
def system_delete_appearance_profile(profile_id: str) -> dict[str, Any]:
    try:
        return delete_profile(profile_id)
    except AppearanceProfileError as exc:
        raise _appearance_http_error(exc) from exc


@router.post("/appearance/profiles/{profile_id}/duplicate", status_code=201)
def system_duplicate_appearance_profile(
    profile_id: str,
    payload: AppearanceProfileDuplicateRequest,
) -> dict[str, Any]:
    try:
        return duplicate_profile(profile_id, name=payload.name, activate=payload.activate)
    except AppearanceProfileError as exc:
        raise _appearance_http_error(exc) from exc


@router.post("/appearance/profiles/{profile_id}/rename")
def system_rename_appearance_profile(
    profile_id: str,
    payload: AppearanceProfileRenameRequest,
) -> dict[str, Any]:
    try:
        return rename_profile(profile_id, name=payload.name)
    except AppearanceProfileError as exc:
        raise _appearance_http_error(exc) from exc


@router.post("/appearance/profiles/{profile_id}/restore")
def system_restore_appearance_profile_revision(
    profile_id: str,
    payload: AppearanceProfileRestoreRequest,
) -> dict[str, Any]:
    try:
        return restore_revision(profile_id, payload.revision)
    except AppearanceProfileError as exc:
        raise _appearance_http_error(exc) from exc


@router.post("/appearance/active")
def system_activate_appearance_profile(payload: AppearanceActiveRequest) -> dict[str, Any]:
    try:
        return activate_profile(payload.profile_id)
    except AppearanceProfileError as exc:
        raise _appearance_http_error(exc) from exc


@router.post("/appearance/assets", status_code=201)
async def system_upload_appearance_asset(
    request: Request,
    filename: str | None = Query(default=None),
) -> dict[str, Any]:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_MULTIPART_BODY_BYTES:
        raise HTTPException(status_code=400, detail="Uploaded image exceeds maximum size of 5 MiB.")
    chunks: list[bytes] = []
    total_bytes = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total_bytes += len(chunk)
        if total_bytes > MAX_MULTIPART_BODY_BYTES:
            raise HTTPException(status_code=400, detail="Uploaded image exceeds maximum size of 5 MiB.")
        chunks.append(chunk)
    body = b"".join(chunks)
    try:
        raw_bytes, resolved_name = extract_upload_bytes_and_filename(
            body,
            content_type=request.headers.get("content-type", ""),
            header_filename=request.headers.get("x-filename"),
            query_filename=filename,
        )
        return upload_appearance_asset(raw_bytes, resolved_name)
    except AppearanceProfileError as exc:
        raise _appearance_http_error(exc) from exc


@router.get("/appearance/assets/{asset_id}")
def system_get_appearance_asset(asset_id: str) -> Response:
    try:
        content, media_type = read_safe_appearance_asset(asset_id)
    except AppearanceProfileError as exc:
        raise _appearance_http_error(exc) from exc
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=300",
        },
    )
