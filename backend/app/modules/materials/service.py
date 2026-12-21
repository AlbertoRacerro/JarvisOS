"""Workspace-scoped Materials Library store, assistant undo, and typed adapters (spec 500)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

from app.core.paths import build_paths
from app.modules.events.service import log_event, utc_now
from app.modules.materials.models import (
    ASSISTANT_PROVENANCE_BADGE,
    CANONICAL_PROPERTIES,
    CANONICAL_PROPERTY_BY_KEY,
    MISSING_DATA_LABEL,
    MaterialCard,
    MaterialCreateRequest,
    MaterialFilledBy,
    MaterialPropertyEntry,
    MaterialPropertyWrite,
    MaterialUpdateRequest,
    WorkspaceMaterialsResponse,
    convert_unit_value,
    normalize_property_value_and_unit,
)
from app.modules.materials.seed import build_default_seed_materials

_STORE_LOCK = threading.RLock()
_LOCK_STATE = threading.local()
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_CALCULIX_SAFE_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def _materials_dir(workspace_id: str) -> Path:
    return build_paths().workspaces_dir / workspace_id


def _library_path(workspace_id: str) -> Path:
    return _materials_dir(workspace_id) / "materials_library.json"


def _undo_path(workspace_id: str) -> Path:
    return _materials_dir(workspace_id) / "materials_undo.json"


@contextmanager
def _workspace_store_lock(workspace_id: str) -> Iterator[None]:
    """Serialize in-process threads and cross-process writers per workspace."""
    with _STORE_LOCK:
        held: set[str] | None = getattr(_LOCK_STATE, "workspaces", None)
        if held is None:
            held = set()
            _LOCK_STATE.workspaces = held
        if workspace_id in held:
            yield
            return
        lock_dir = _materials_dir(workspace_id)
        lock_dir.mkdir(parents=True, exist_ok=True)
        lock_path = lock_dir / "materials.lock"
        with lock_path.open("a+b") as handle:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            held.add(workspace_id)
            try:
                yield
            finally:
                held.discard(workspace_id)
                if fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp_path, path)


def ensure_workspace_exists(connection: sqlite3.Connection, workspace_id: str) -> None:
    row = connection.execute("SELECT id FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
    if row is None:
        raise HTTPException(404, detail="Workspace not found.")


def resolve_materials_workspace_id(connection: sqlite3.Connection, workspace_id: str) -> str:
    """Resolve a Design project or version workspace ID to the active version's data workspace."""
    for query in (
        "SELECT data_workspace_id FROM design_project_versions WHERE data_workspace_id = ? AND active = 1 LIMIT 1",
        "SELECT data_workspace_id FROM design_project_versions WHERE project_id = ? AND active = 1 LIMIT 1",
        "SELECT data_workspace_id FROM design_project_versions WHERE data_workspace_id = ? LIMIT 1",
    ):
        row = connection.execute(query, (workspace_id,)).fetchone()
        if row is not None and row["data_workspace_id"]:
            return str(row["data_workspace_id"])
    return workspace_id


def _slugify_material_id(name: str) -> str:
    slug = _SLUG_RE.sub("-", name.strip().lower()).strip("-")
    return slug[:80] or f"material-{uuid4().hex[:8]}"


def _build_property_entry(
    prop: MaterialPropertyWrite,
    *,
    filled_by: MaterialFilledBy,
    now: str,
) -> MaterialPropertyEntry:
    if filled_by in ("seed", "assistant") and not prop.source.strip():
        raise ValueError(f"Property '{prop.key}' written by {filled_by} requires a non-empty source.")
    normalized_value, normalized_unit = normalize_property_value_and_unit(
        prop.key, prop.value, prop.unit
    )
    canonical = CANONICAL_PROPERTY_BY_KEY.get(prop.key)
    category = canonical.category if canonical is not None else prop.category
    return MaterialPropertyEntry(
        key=prop.key,
        category=category,
        label=prop.label or (canonical.label if canonical is not None else prop.key),
        value=normalized_value,
        unit=normalized_unit,
        source=prop.source,
        filled_by=filled_by,
        conditions=prop.conditions,
        updated_at=now,
    )


def _read_undo_snapshot(workspace_id: str) -> dict[str, Any] | None:
    path = _undo_path(workspace_id)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _payload_digest(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _read_library_payload_locked(workspace_id: str) -> dict[str, Any] | None:
    path = _library_path(workspace_id)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _clear_card_undo_tokens(cards: list[MaterialCard]) -> list[MaterialCard]:
    return [
        card.model_copy(update={"undo_token": None}) if card.undo_token is not None else card
        for card in cards
    ]


def _sanitize_card_undo_token(card: MaterialCard, active_token: str | None) -> MaterialCard:
    if card.undo_token is not None and card.undo_token != active_token:
        return card.model_copy(update={"undo_token": None})
    return card


def _active_undo_token_locked(workspace_id: str) -> str | None:
    snapshot = _read_undo_snapshot(workspace_id)
    if snapshot is None:
        return None
    token = snapshot.get("undo_token")
    expected_sha256 = snapshot.get("after_sha256")
    if not isinstance(token, str) or not token:
        return None
    if not isinstance(expected_sha256, str) or not expected_sha256:
        return None
    current_payload = _read_library_payload_locked(workspace_id)
    if current_payload is None:
        return None
    if _payload_digest(current_payload) != expected_sha256:
        return None
    return token


def _write_undo_snapshot_locked(
    workspace_id: str,
    *,
    undo_token: str,
    created_at: str,
    previous_exists: bool,
    previous_payload: dict[str, Any] | None,
    after_payload: dict[str, Any],
) -> None:
    snapshot: dict[str, Any] = {
        "undo_token": undo_token,
        "created_at": created_at,
        "previous_exists": previous_exists,
        "previous_payload": previous_payload,
        "previous_state_sha256": _payload_digest(
            {"previous_exists": previous_exists, "previous_payload": previous_payload}
        ),
        "after_sha256": _payload_digest(after_payload),
    }
    if previous_exists and isinstance(previous_payload, dict):
        snapshot["previous_sha256"] = _payload_digest(previous_payload)
    _write_json_atomic(_undo_path(workspace_id), snapshot)


def _validate_previous_state_or_abort(
    workspace_id: str,
    snapshot: dict[str, Any],
) -> tuple[bool, dict[str, Any] | None]:
    raw_prev_exists = snapshot.get("previous_exists")
    previous_payload = snapshot.get("previous_payload")
    expected_state_sha = snapshot.get("previous_state_sha256")
    state_digest_ok = (
        isinstance(raw_prev_exists, bool)
        and isinstance(expected_state_sha, str)
        and bool(expected_state_sha)
        and _payload_digest({"previous_exists": raw_prev_exists, "previous_payload": previous_payload})
        == expected_state_sha
    )
    if state_digest_ok and raw_prev_exists is False:
        if previous_payload is None and "previous_sha256" not in snapshot:
            return False, None
    elif state_digest_ok and raw_prev_exists is True:
        expected_prev_sha = snapshot.get("previous_sha256")
        schema_version = previous_payload.get("schema_version") if isinstance(previous_payload, dict) else None
        valid = (
            isinstance(previous_payload, dict)
            and isinstance(schema_version, int)
            and not isinstance(schema_version, bool)
            and schema_version == 1
            and previous_payload.get("workspace_id") == workspace_id
            and isinstance(previous_payload.get("materials"), list)
            and isinstance(expected_prev_sha, str)
            and bool(expected_prev_sha)
            and _payload_digest(previous_payload) == expected_prev_sha
        )
        if valid and isinstance(previous_payload, dict):
            try:
                for item in previous_payload["materials"]:
                    MaterialCard.model_validate(item)
                return True, previous_payload
            except (ValidationError, ValueError, TypeError):
                pass
    _undo_path(workspace_id).unlink(missing_ok=True)
    raise HTTPException(409, detail="Materials undo snapshot is corrupted.")


def _load_or_seed_locked(workspace_id: str) -> tuple[list[MaterialCard], str]:
    path = _library_path(workspace_id)
    if not path.is_file():
        now = utc_now()
        cards = build_default_seed_materials()
        payload = {
            "schema_version": 1,
            "workspace_id": workspace_id,
            "updated_at": now,
            "materials": [card.model_dump(mode="json") for card in cards],
        }
        _write_json_atomic(path, payload)
        return cards, now
    raw = json.loads(path.read_text(encoding="utf-8"))
    cards = [MaterialCard.model_validate(item) for item in raw.get("materials", [])]
    updated_at = str(raw.get("updated_at") or utc_now())
    return cards, updated_at


def _save_cards_locked(
    workspace_id: str,
    cards: list[MaterialCard],
    *,
    updated_at: str | None = None,
) -> tuple[str, dict[str, Any]]:
    now = updated_at or utc_now()
    payload: dict[str, Any] = {
        "schema_version": 1,
        "workspace_id": workspace_id,
        "updated_at": now,
        "materials": [card.model_dump(mode="json") for card in cards],
    }
    _write_json_atomic(_library_path(workspace_id), payload)
    return now, payload


def _build_response(workspace_id: str, cards: list[MaterialCard], updated_at: str | None) -> WorkspaceMaterialsResponse:
    active_token = _active_undo_token_locked(workspace_id)
    sanitized_cards = [_sanitize_card_undo_token(card, active_token) for card in cards]
    return WorkspaceMaterialsResponse(
        workspace_id=workspace_id,
        materials=sanitized_cards,
        canonical_properties=list(CANONICAL_PROPERTIES),
        missing_label=MISSING_DATA_LABEL,
        updated_at=updated_at,
        undo_token=active_token,
    )


def list_materials(connection: sqlite3.Connection, workspace_id: str) -> WorkspaceMaterialsResponse:
    ensure_workspace_exists(connection, workspace_id)
    with _workspace_store_lock(workspace_id):
        cards, updated_at = _load_or_seed_locked(workspace_id)
        return _build_response(workspace_id, cards, updated_at)


def get_material(connection: sqlite3.Connection, workspace_id: str, material_id: str) -> MaterialCard:
    ensure_workspace_exists(connection, workspace_id)
    with _workspace_store_lock(workspace_id):
        cards, _ = _load_or_seed_locked(workspace_id)
        active_token = _active_undo_token_locked(workspace_id)
        for card in cards:
            if card.material_id == material_id:
                return _sanitize_card_undo_token(card, active_token)
    raise HTTPException(404, detail=f"Material '{material_id}' not found.")


def find_material_by_id_or_name(cards: list[MaterialCard], identifier: str) -> MaterialCard | None:
    target = identifier.strip().lower()
    for card in cards:
        if card.material_id.lower() == target or card.name.strip().lower() == target:
            return card
    return None


def create_material(
    connection: sqlite3.Connection,
    workspace_id: str,
    payload: MaterialCreateRequest,
    *,
    written_by: Literal["user", "assistant"] = "user",
) -> tuple[MaterialCard, str | None]:
    ensure_workspace_exists(connection, workspace_id)
    with _workspace_store_lock(workspace_id):
        path = _library_path(workspace_id)
        previous_exists = path.is_file()
        previous_payload = json.loads(path.read_text(encoding="utf-8")) if previous_exists else None
        cards, _ = _load_or_seed_locked(workspace_id)
        material_id = payload.material_id.strip() if payload.material_id else _slugify_material_id(payload.name)
        if any(card.material_id == material_id for card in cards):
            raise HTTPException(409, detail=f"Material '{material_id}' already exists.")
        now = utc_now()
        props: dict[str, MaterialPropertyEntry] = {}
        for prop_write in payload.properties:
            entry = _build_property_entry(prop_write, filled_by=written_by, now=now)
            props[entry.key] = entry
        undo_token = uuid4().hex if written_by == "assistant" else None
        cards = _clear_card_undo_tokens(cards)
        card = MaterialCard(
            material_id=material_id,
            name=payload.name,
            family=payload.family,
            notes=payload.notes,
            properties=props,
            provenance_badge=ASSISTANT_PROVENANCE_BADGE if written_by == "assistant" else None,
            undo_token=undo_token,
            updated_at=now,
        )
        cards.append(card)
        _, saved_payload = _save_cards_locked(workspace_id, cards, updated_at=now)
        if undo_token is not None:
            _write_undo_snapshot_locked(
                workspace_id,
                undo_token=undo_token,
                created_at=now,
                previous_exists=previous_exists,
                previous_payload=previous_payload,
                after_payload=saved_payload,
            )
        log_event(
            connection,
            event_type="MaterialCreated",
            actor="assistant" if written_by == "assistant" else "local-user",
            target_type="MaterialCard",
            target_id=card.material_id,
            workspace_id=workspace_id,
            payload={"material_id": card.material_id, "name": card.name, "written_by": written_by},
        )
        connection.commit()
        return card, undo_token


def update_material(
    connection: sqlite3.Connection,
    workspace_id: str,
    material_id: str,
    payload: MaterialUpdateRequest,
    *,
    written_by: Literal["user", "assistant"] = "user",
) -> tuple[MaterialCard, str | None]:
    ensure_workspace_exists(connection, workspace_id)
    with _workspace_store_lock(workspace_id):
        path = _library_path(workspace_id)
        previous_exists = path.is_file()
        previous_payload = json.loads(path.read_text(encoding="utf-8")) if previous_exists else None
        cards, _ = _load_or_seed_locked(workspace_id)
        idx = next((i for i, c in enumerate(cards) if c.material_id == material_id), None)
        if idx is None:
            raise HTTPException(404, detail=f"Material '{material_id}' not found.")
        current = cards[idx]
        now = utc_now()
        updated_props = dict(current.properties)
        for key in payload.remove_property_keys:
            updated_props.pop(key.strip(), None)
        for prop_write in payload.upsert_properties:
            entry = _build_property_entry(prop_write, filled_by=written_by, now=now)
            updated_props[entry.key] = entry
        undo_token = uuid4().hex if written_by == "assistant" else None
        cards = _clear_card_undo_tokens(cards)
        updated_card = current.model_copy(
            update={
                "name": payload.name if payload.name is not None else current.name,
                "family": payload.family if payload.family is not None else current.family,
                "notes": payload.notes if payload.notes is not None else current.notes,
                "properties": updated_props,
                "provenance_badge": ASSISTANT_PROVENANCE_BADGE if written_by == "assistant" else None,
                "undo_token": undo_token,
                "updated_at": now,
            }
        )
        cards[idx] = updated_card
        _, saved_payload = _save_cards_locked(workspace_id, cards, updated_at=now)
        if undo_token is not None:
            _write_undo_snapshot_locked(
                workspace_id,
                undo_token=undo_token,
                created_at=now,
                previous_exists=previous_exists,
                previous_payload=previous_payload,
                after_payload=saved_payload,
            )
        log_event(
            connection,
            event_type="MaterialUpdated",
            actor="assistant" if written_by == "assistant" else "local-user",
            target_type="MaterialCard",
            target_id=updated_card.material_id,
            workspace_id=workspace_id,
            payload={
                "material_id": updated_card.material_id,
                "upserted": [p.key for p in payload.upsert_properties],
                "removed": payload.remove_property_keys,
                "written_by": written_by,
            },
        )
        connection.commit()
        return updated_card, undo_token


def delete_material(connection: sqlite3.Connection, workspace_id: str, material_id: str) -> WorkspaceMaterialsResponse:
    ensure_workspace_exists(connection, workspace_id)
    with _workspace_store_lock(workspace_id):
        cards, _ = _load_or_seed_locked(workspace_id)
        remaining = [card for card in cards if card.material_id != material_id]
        if len(remaining) == len(cards):
            raise HTTPException(404, detail=f"Material '{material_id}' not found.")
        remaining = _clear_card_undo_tokens(remaining)
        now, _ = _save_cards_locked(workspace_id, remaining)
        log_event(
            connection,
            event_type="MaterialDeleted",
            actor="local-user",
            target_type="MaterialCard",
            target_id=material_id,
            workspace_id=workspace_id,
            payload={"material_id": material_id},
        )
        connection.commit()
        return _build_response(workspace_id, remaining, now)


def seed_default_materials(connection: sqlite3.Connection, workspace_id: str) -> WorkspaceMaterialsResponse:
    ensure_workspace_exists(connection, workspace_id)
    with _workspace_store_lock(workspace_id):
        cards, updated_at = _load_or_seed_locked(workspace_id)
        existing_ids = {card.material_id for card in cards}
        added = [card for card in build_default_seed_materials() if card.material_id not in existing_ids]
        if added:
            cards = _clear_card_undo_tokens([*cards, *added])
            updated_at, _ = _save_cards_locked(workspace_id, cards)
            log_event(
                connection,
                event_type="MaterialsSeeded",
                actor="local-user",
                target_type="WorkspaceMaterials",
                target_id=workspace_id,
                workspace_id=workspace_id,
                payload={"added_ids": [card.material_id for card in added]},
            )
            connection.commit()
        return _build_response(workspace_id, cards, updated_at)


def undo_materials_edit(
    connection: sqlite3.Connection,
    workspace_id: str,
    undo_token: str,
) -> WorkspaceMaterialsResponse:
    ensure_workspace_exists(connection, workspace_id)
    with _workspace_store_lock(workspace_id):
        snapshot = _read_undo_snapshot(workspace_id)
        if snapshot is None or not undo_token or snapshot.get("undo_token") != undo_token:
            raise HTTPException(404, detail="Materials undo snapshot not found.")
        expected_sha256 = snapshot.get("after_sha256")
        current_payload = _read_library_payload_locked(workspace_id)
        if (
            not isinstance(expected_sha256, str)
            or not expected_sha256
            or current_payload is None
            or _payload_digest(current_payload) != expected_sha256
        ):
            _undo_path(workspace_id).unlink(missing_ok=True)
            raise HTTPException(
                409,
                detail="Materials undo snapshot is stale because newer edits exist.",
            )
        lib_path = _library_path(workspace_id)
        previous_exists, previous_payload = _validate_previous_state_or_abort(workspace_id, snapshot)
        if previous_exists:
            assert previous_payload is not None
            _write_json_atomic(lib_path, previous_payload)
        else:
            lib_path.unlink(missing_ok=True)
        _undo_path(workspace_id).unlink(missing_ok=True)
        cards, updated_at = _load_or_seed_locked(workspace_id)
        log_event(
            connection,
            event_type="MaterialsEditUndone",
            actor="local-user",
            target_type="WorkspaceMaterials",
            target_id=workspace_id,
            workspace_id=workspace_id,
            payload={"undone_token": undo_token, "restored_exists": previous_exists},
        )
        connection.commit()
        return _build_response(workspace_id, cards, updated_at)


def _numeric_prop(card: MaterialCard, key: str) -> float | None:
    entry = card.properties.get(key)
    if entry is None:
        return None
    normalized_value, _ = normalize_property_value_and_unit(key, entry.value, entry.unit)
    if normalized_value is None or isinstance(normalized_value, str):
        return None
    return float(normalized_value)


def to_calculix_material(card: MaterialCard) -> dict[str, Any]:
    """Extract a CalculiX mm-N-s FEM material dict matching ``bluecad.models._AnalysisMaterial``."""
    required = {
        "youngs_modulus": "E",
        "poisson_ratio": "nu",
        "density": "rho",
        "yield_strength": "yield_strength",
    }
    extracted: dict[str, float] = {}
    missing: list[str] = []
    for prop_key, target_key in required.items():
        val = _numeric_prop(card, prop_key)
        if val is None:
            missing.append(prop_key)
        else:
            extracted[target_key] = val
    if missing:
        raise ValueError(
            f"Material '{card.name}' is missing required CalculiX properties: {', '.join(missing)}."
        )
    for positive_key in ("E", "rho", "yield_strength"):
        if extracted[positive_key] <= 0:
            raise ValueError(
                f"Material '{card.name}' has non-positive CalculiX property '{positive_key}'."
            )
    safe_name = _CALCULIX_SAFE_RE.sub("_", card.name.strip()).strip("_") or card.material_id
    return {
        "name": safe_name,
        "E": convert_unit_value(
            extracted["E"],
            source_unit="Pa",
            target_unit="MPa",
            property_key="youngs_modulus",
        ),
        "nu": extracted["nu"],
        "rho": convert_unit_value(
            extracted["rho"],
            source_unit="kg/m3",
            target_unit="tonne/mm^3",
            property_key="density",
        ),
        "yield_strength": convert_unit_value(
            extracted["yield_strength"],
            source_unit="Pa",
            target_unit="MPa",
            property_key="yield_strength",
        ),
    }


def to_economics_material(card: MaterialCard) -> dict[str, float | None]:
    """Extract density (kg/m3) and price_per_kg (EUR/kg) for TEA raw-material floor calculations."""
    return {
        "density_kg_m3": _numeric_prop(card, "density"),
        "price_per_kg": _numeric_prop(card, "unit_price_kg"),
    }


def to_optics_material(card: MaterialCard) -> dict[str, float | None]:
    """Extract PAR transmittance and refractive index for optical / photobioreactor calculations."""
    return {
        "par_transmittance": _numeric_prop(card, "par_transmittance"),
        "refractive_index": _numeric_prop(card, "refractive_index"),
    }
