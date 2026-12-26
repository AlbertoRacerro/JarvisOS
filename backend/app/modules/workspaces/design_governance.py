"""Design governance for a project version: HOLD list, design freeze & change impact, and deterministic validation level.

Reads calculated numbers and requirement verdicts from ``design_requirements`` without duplicating calculation
adapters, and stores project governance state in ``design_governance.json`` under the workspace data directory.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import tempfile
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.core.database import open_sqlite_connection
from app.core.paths import build_paths
from app.modules.workspaces import design_requirements

router = APIRouter(prefix="/workspaces/{project_id}/design-versions/{version_id}/governance", tags=["design"])

HoldCategory = Literal["geometry", "process", "material", "solver", "prototype"]
HoldStatus = Literal["open", "resolved"]
AutoHoldSeverity = Literal["violated", "missing", "stale"]
ImpactSummary = Literal["clean", "changed", "regressed"]
ValidationLevelId = Literal["L0_concept", "L1_screening", "L2_field_checked", "L3_frozen_clean"]

VALIDATION_LABELS: dict[ValidationLevelId, str] = {
    "L0_concept": "L0 · Concetto",
    "L1_screening": "L1 · Screening",
    "L2_field_checked": "L2 · Verificato su campo",
    "L3_frozen_clean": "L3 · Congelato e pulito",
}

REL_TOLERANCE = 1e-9
ABS_TOLERANCE = 1e-12


class HoldItem(BaseModel):
    id: str
    title: str = Field(min_length=1, max_length=200)
    category: HoldCategory
    owner: str = ""
    impact: str = ""
    status: HoldStatus = "open"
    resolution_note: str = ""
    created_at: str
    updated_at: str
    resolved_at: str | None = None


class HoldCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    category: HoldCategory
    owner: str = Field(default="", max_length=120)
    impact: str = Field(default="", max_length=500)

    @field_validator("title")
    @classmethod
    def _strip_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Il titolo non può essere vuoto.")
        return cleaned


class HoldUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=200)
    category: HoldCategory | None = None
    owner: str | None = Field(default=None, max_length=120)
    impact: str | None = Field(default=None, max_length=500)
    status: HoldStatus | None = None
    resolution_note: str | None = Field(default=None, max_length=1000)

    @field_validator("title")
    @classmethod
    def _strip_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Il titolo non può essere vuoto.")
        return cleaned


class AutoHoldItem(BaseModel):
    key: str
    title: str
    reason: str
    source: Literal["requirement"] = "requirement"
    severity: AutoHoldSeverity


class FreezeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(default="", max_length=120)
    note: str = Field(default="", max_length=1000)


class FreezeSnapshot(BaseModel):
    version_id: str
    label: str
    note: str
    frozen_at: str
    snapshot_digest: str
    numbers: list[dict[str, Any]]
    requirement_verdicts: dict[str, str]
    open_hold_count: int


class FreezeHistoryEntry(BaseModel):
    event: Literal["frozen", "unfrozen"]
    version_id: str
    at: str
    label: str = ""
    note: str = ""
    snapshot_digest: str | None = None


class ChangedNumber(BaseModel):
    key: str
    label: str
    where: str
    unit: str
    frozen_value: float
    current_value: float | None
    rel_delta: float | None
    status: Literal["changed", "removed", "stale"]


class NewNumber(BaseModel):
    key: str
    label: str
    where: str
    unit: str
    current_value: float


class RequirementRegression(BaseModel):
    id: str
    key: str
    label: str
    frozen_verdict: str
    current_verdict: str


class ChangeImpact(BaseModel):
    impact_summary: ImpactSummary
    changed_numbers: list[ChangedNumber] = Field(default_factory=list)
    new_numbers: list[NewNumber] = Field(default_factory=list)
    requirement_regressions: list[RequirementRegression] = Field(default_factory=list)


class ValidationLevelRead(BaseModel):
    level: ValidationLevelId
    label: str
    reasons: list[str]
    blockers: list[str]


class DesignGovernanceRead(BaseModel):
    project_id: str
    version_id: str
    holds: list[HoldItem]
    auto_holds: list[AutoHoldItem]
    freeze: FreezeSnapshot | None
    change_impact: ChangeImpact | None
    freeze_history: list[FreezeHistoryEntry]
    validation_level: ValidationLevelRead
    unreadable: list[str] = Field(default_factory=list)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _governance_file(project_id: str) -> Path:
    return build_paths().workspaces_dir / project_id / "design_governance.json"


def _empty_store() -> dict[str, Any]:
    return {"holds": [], "freezes": {}, "freeze_history": []}


_STORE_LOCKS_GUARD = threading.Lock()
_STORE_LOCKS: dict[str, threading.Lock] = {}


def _project_lock(project_id: str) -> threading.Lock:
    with _STORE_LOCKS_GUARD:
        lock = _STORE_LOCKS.get(project_id)
        if lock is None:
            lock = threading.Lock()
            _STORE_LOCKS[project_id] = lock
        return lock


def _load_store(project_id: str, *, allow_corrupt_read: bool = False) -> tuple[dict[str, Any], bool]:
    path = _governance_file(project_id)
    if not path.exists():
        return _empty_store(), False
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("governance store root must be an object")
        raw_holds = raw.get("holds")
        raw_freezes = raw.get("freezes")
        raw_history = raw.get("freeze_history")
        holds = [] if raw_holds is None else raw_holds
        freezes = {} if raw_freezes is None else raw_freezes
        history = [] if raw_history is None else raw_history
        if not isinstance(holds, list) or not isinstance(freezes, dict) or not isinstance(history, list):
            raise ValueError("governance store fields have invalid types")
        for item in holds:
            if not isinstance(item, dict):
                raise ValueError("hold entry must be an object")
            HoldItem(**item)
        for snap in freezes.values():
            if not isinstance(snap, dict):
                raise ValueError("freeze snapshot must be an object")
            FreezeSnapshot(**snap)
        for entry in history:
            if not isinstance(entry, dict):
                raise ValueError("freeze history entry must be an object")
            FreezeHistoryEntry(**entry)
    except (OSError, TypeError, ValueError, ValidationError) as exc:
        if allow_corrupt_read:
            return _empty_store(), True
        raise HTTPException(
            500,
            detail={
                "code": "governance_store_corrupt",
                "message": "Archivio governance illeggibile o corrotto: operazione annullata per evitare perdita di dati.",
            },
        ) from exc
    return {
        "holds": list(holds),
        "freezes": dict(freezes),
        "freeze_history": list(history),
    }, False


def _save_store(project_id: str, store: dict[str, Any]) -> None:
    path = _governance_file(project_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(store, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".design_governance.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _derive_auto_holds(requirements: list[design_requirements.RequirementCheck]) -> list[AutoHoldItem]:
    items: list[AutoHoldItem] = []
    for req in requirements:
        if req.verdict == "violated":
            items.append(AutoHoldItem(
                key=req.key,
                title=f"{req.where} · {req.label}",
                reason="Requisito violato: valore fuori dal limite",
                severity="violated",
            ))
        elif req.verdict in {"no_result", "unit_mismatch"}:
            reason = (
                "Unità del risultato cambiata rispetto al requisito"
                if req.verdict == "unit_mismatch"
                else "Risultato non ancora calcolato per questo requisito"
            )
            items.append(AutoHoldItem(
                key=req.key,
                title=f"{req.where} · {req.label}",
                reason=reason,
                severity="missing",
            ))
        elif req.stale:
            items.append(AutoHoldItem(
                key=req.key,
                title=f"{req.where} · {req.label}",
                reason="Risultato precedente all'ultima modifica del progetto",
                severity="stale",
            ))
    return items


def _snapshot_numbers(numbers: list[design_requirements.DesignNumber]) -> list[dict[str, Any]]:
    return [
        {
            "key": item.key,
            "source": item.source,
            "where": item.where,
            "label": item.label,
            "value": item.value,
            "unit": item.unit,
            "calculated_at": item.calculated_at,
        }
        for item in sorted(numbers, key=lambda n: n.key)
    ]


def _snapshot_digest(numbers: list[dict[str, Any]], verdicts: dict[str, str]) -> str:
    canonical = json.dumps(
        {
            "numbers": [
                {"key": n["key"], "value": n["value"], "unit": n["unit"]}
                for n in sorted(numbers, key=lambda item: item["key"])
            ],
            "requirement_verdicts": dict(sorted(verdicts.items())),
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _compute_change_impact(
    snapshot: FreezeSnapshot,
    current_numbers: list[design_requirements.DesignNumber],
    current_requirements: list[design_requirements.RequirementCheck],
) -> ChangeImpact:
    current_by_key = {item.key: item for item in current_numbers}
    frozen_keys: set[str] = set()
    changed_numbers: list[ChangedNumber] = []

    for frozen in snapshot.numbers:
        key = str(frozen["key"])
        frozen_keys.add(key)
        frozen_val = float(frozen["value"])
        frozen_unit = str(frozen.get("unit") or "")
        current = current_by_key.get(key)
        if current is None:
            changed_numbers.append(ChangedNumber(
                key=key,
                label=str(frozen.get("label") or key),
                where=str(frozen.get("where") or ""),
                unit=frozen_unit,
                frozen_value=frozen_val,
                current_value=None,
                rel_delta=None,
                status="removed",
            ))
            continue

        unit_changed = current.unit != frozen_unit
        value_changed = unit_changed or not math.isclose(
            frozen_val, current.value, rel_tol=REL_TOLERANCE, abs_tol=ABS_TOLERANCE
        )
        rel_delta: float | None = None
        if not unit_changed and frozen_val != 0.0:
            rel_delta = (current.value - frozen_val) / abs(frozen_val)
        elif not unit_changed and not value_changed:
            rel_delta = 0.0

        if current.stale:
            changed_numbers.append(ChangedNumber(
                key=key,
                label=current.label,
                where=current.where,
                unit=current.unit,
                frozen_value=frozen_val,
                current_value=current.value,
                rel_delta=rel_delta,
                status="stale",
            ))
        elif value_changed:
            changed_numbers.append(ChangedNumber(
                key=key,
                label=current.label,
                where=current.where,
                unit=current.unit,
                frozen_value=frozen_val,
                current_value=current.value,
                rel_delta=rel_delta,
                status="changed",
            ))

    new_numbers = [
        NewNumber(
            key=item.key,
            label=item.label,
            where=item.where,
            unit=item.unit,
            current_value=item.value,
        )
        for item in sorted(current_numbers, key=lambda n: n.key)
        if item.key not in frozen_keys
    ]

    req_by_id = {item.id: item for item in current_requirements}
    regressions: list[RequirementRegression] = []
    for req_id, frozen_verdict in sorted(snapshot.requirement_verdicts.items()):
        current_req = req_by_id.get(req_id)
        if current_req is None:
            if frozen_verdict in {"met", "at_limit"}:
                regressions.append(RequirementRegression(
                    id=req_id,
                    key=req_id,
                    label=f"Requisito rimosso ({req_id})",
                    frozen_verdict=frozen_verdict,
                    current_verdict="removed",
                ))
            continue
        cv = current_req.verdict
        if (frozen_verdict == "met" and cv != "met") or (
            frozen_verdict == "at_limit" and cv in {"violated", "no_result", "unit_mismatch"}
        ):
            regressions.append(RequirementRegression(
                id=req_id,
                key=current_req.key,
                label=f"{current_req.where} · {current_req.label}",
                frozen_verdict=frozen_verdict,
                current_verdict=cv,
            ))

    if regressions:
        summary: ImpactSummary = "regressed"
    elif changed_numbers or new_numbers:
        summary = "changed"
    else:
        summary = "clean"

    return ChangeImpact(
        impact_summary=summary,
        changed_numbers=changed_numbers,
        new_numbers=new_numbers,
        requirement_regressions=regressions,
    )


def _compute_validation_level(
    numbers: list[design_requirements.DesignNumber],
    requirements: list[design_requirements.RequirementCheck],
    holds: list[HoldItem],
    freeze: FreezeSnapshot | None,
    change_impact: ChangeImpact | None,
    unreadable: list[str] | None = None,
) -> ValidationLevelRead:
    if not numbers:
        return ValidationLevelRead(
            level="L0_concept",
            label=VALIDATION_LABELS["L0_concept"],
            reasons=["Nessun risultato numerico calcolato in questa versione"],
            blockers=["Esegui almeno un calcolo (impianto, fluido, strutture o costi) per passare a L1"],
        )

    field_fresh = [item for item in numbers if item.source in {"flow", "structure"} and not item.stale]
    violated_reqs = [req for req in requirements if req.verdict == "violated"]

    if not field_fresh or violated_reqs:
        reasons = [f"{len(numbers)} risultati numerici calcolati"]
        if field_fresh:
            reasons.append(f"{len(field_fresh)} risultati CFD/FEM aggiornati")
        blockers: list[str] = []
        if not field_fresh:
            blockers.append("Serve almeno un risultato CFD o FEM aggiornato (non obsoleto) per passare a L2")
        if violated_reqs:
            count = len(violated_reqs)
            blockers.append(f"{count} {'requisito violato' if count == 1 else 'requisiti violati'} da risolvere per passare a L2")
        return ValidationLevelRead(
            level="L1_screening",
            label=VALIDATION_LABELS["L1_screening"],
            reasons=reasons,
            blockers=blockers,
        )

    open_holds = [item for item in holds if item.status == "open"]
    missing_reqs = [req for req in requirements if req.verdict in {"no_result", "unit_mismatch"}]
    stale_reqs = [req for req in requirements if req.stale]
    unreadable_sources = list(unreadable or [])
    is_frozen_clean = freeze is not None and change_impact is not None and change_impact.impact_summary == "clean"

    if is_frozen_clean and not open_holds and not missing_reqs and not stale_reqs and not unreadable_sources:
        return ValidationLevelRead(
            level="L3_frozen_clean",
            label=VALIDATION_LABELS["L3_frozen_clean"],
            reasons=[
                f"{len(field_fresh)} risultati CFD/FEM aggiornati",
                "Nessun requisito violato o mancante",
                "Versione congelata senza variazioni rispetto alla baseline",
                "Nessun HOLD aperto",
            ],
            blockers=[],
        )

    reasons = [
        f"{len(field_fresh)} risultati CFD/FEM aggiornati",
        "Nessun requisito violato",
    ]
    blockers = []
    if freeze is None:
        blockers.append("Congela la versione per attestare la baseline (L3)")
    elif change_impact is not None and change_impact.impact_summary != "clean":
        blockers.append("Aggiorna o ri-congela la versione: ci sono modifiche dopo il congelamento")
    if open_holds:
        count = len(open_holds)
        blockers.append(f"{count} {'HOLD aperto' if count == 1 else 'HOLD aperti'} da chiudere")
    if missing_reqs:
        count = len(missing_reqs)
        blockers.append(f"{count} {'requisito senza risultato o con unità cambiata' if count == 1 else 'requisiti senza risultato o con unità cambiata'}")
    if stale_reqs:
        count = len(stale_reqs)
        blockers.append(f"{count} {'requisito basato su un risultato obsoleto' if count == 1 else 'requisiti basati su risultati obsoleti'}")
    if unreadable_sources:
        blockers.append(f"Fonti non leggibili: {', '.join(unreadable_sources)}")

    return ValidationLevelRead(
        level="L2_field_checked",
        label=VALIDATION_LABELS["L2_field_checked"],
        reasons=reasons,
        blockers=blockers,
    )


def _build_response(
    connection: sqlite3.Connection,
    project_id: str,
    version_id: str,
    store: dict[str, Any] | None = None,
    *,
    store_corrupt: bool = False,
    req_data: design_requirements.DesignRequirements | None = None,
) -> DesignGovernanceRead:
    if req_data is None:
        req_data = design_requirements.read(connection, project_id, version_id)
    if store is None:
        loaded, corrupt = _load_store(project_id, allow_corrupt_read=True)
    else:
        loaded, corrupt = store, store_corrupt
    unreadable = list(req_data.unreadable)
    if corrupt and "governance" not in unreadable:
        unreadable.append("governance")
    holds = [HoldItem(**item) for item in loaded["holds"]]
    auto_holds = _derive_auto_holds(req_data.requirements)

    raw_freeze = loaded["freezes"].get(version_id)
    freeze = FreezeSnapshot(**raw_freeze) if raw_freeze else None
    change_impact = _compute_change_impact(freeze, req_data.numbers, req_data.requirements) if freeze else None
    freeze_history = [FreezeHistoryEntry(**entry) for entry in loaded["freeze_history"] if entry.get("version_id") == version_id]
    validation_level = _compute_validation_level(
        req_data.numbers, req_data.requirements, holds, freeze, change_impact, unreadable=unreadable
    )

    return DesignGovernanceRead(
        project_id=project_id,
        version_id=version_id,
        holds=holds,
        auto_holds=auto_holds,
        freeze=freeze,
        change_impact=change_impact,
        freeze_history=freeze_history,
        validation_level=validation_level,
        unreadable=unreadable,
    )


def _require_version(connection: sqlite3.Connection, project_id: str, version_id: str) -> None:
    design_requirements._version(connection, project_id, version_id)


@router.get("", response_model=DesignGovernanceRead)
def read_governance(project_id: str, version_id: str) -> DesignGovernanceRead:
    with open_sqlite_connection(read_only=True) as connection:
        return _build_response(connection, project_id, version_id)


@router.post("/holds", response_model=DesignGovernanceRead, status_code=201)
def create_hold(project_id: str, version_id: str, payload: HoldCreate) -> DesignGovernanceRead:
    with open_sqlite_connection(read_only=True) as connection:
        _require_version(connection, project_id, version_id)
        with _project_lock(project_id):
            store, _ = _load_store(project_id)
            now = _now_iso()
            item = HoldItem(
                id=f"hold-{uuid.uuid4().hex[:12]}",
                title=payload.title,
                category=payload.category,
                owner=payload.owner.strip(),
                impact=payload.impact.strip(),
                status="open",
                resolution_note="",
                created_at=now,
                updated_at=now,
                resolved_at=None,
            )
            store["holds"].append(item.model_dump())
            _save_store(project_id, store)
        return _build_response(connection, project_id, version_id, store)


@router.patch("/holds/{hold_id}", response_model=DesignGovernanceRead)
def update_hold(project_id: str, version_id: str, hold_id: str, payload: HoldUpdate) -> DesignGovernanceRead:
    with open_sqlite_connection(read_only=True) as connection:
        _require_version(connection, project_id, version_id)
        with _project_lock(project_id):
            store, _ = _load_store(project_id)
            idx = next((i for i, item in enumerate(store["holds"]) if item.get("id") == hold_id), None)
            if idx is None:
                raise HTTPException(404, detail={"code": "hold_not_found", "message": "Questo HOLD non esiste."})
            current = HoldItem(**store["holds"][idx])
            now = _now_iso()
            updates = payload.model_dump(exclude_unset=True, exclude_none=True)
            if "owner" in updates:
                updates["owner"] = updates["owner"].strip()
            if "impact" in updates:
                updates["impact"] = updates["impact"].strip()
            if "resolution_note" in updates:
                updates["resolution_note"] = updates["resolution_note"].strip()

            new_status = updates.get("status", current.status)
            if new_status == "resolved" and current.status != "resolved":
                updates["resolved_at"] = now
            elif new_status == "open":
                updates["resolved_at"] = None

            updated = HoldItem.model_validate({**current.model_dump(), **updates, "updated_at": now})
            store["holds"][idx] = updated.model_dump()
            _save_store(project_id, store)
        return _build_response(connection, project_id, version_id, store)


@router.delete("/holds/{hold_id}", response_model=DesignGovernanceRead)
def delete_hold(project_id: str, version_id: str, hold_id: str) -> DesignGovernanceRead:
    with open_sqlite_connection(read_only=True) as connection:
        _require_version(connection, project_id, version_id)
        with _project_lock(project_id):
            store, _ = _load_store(project_id)
            before = len(store["holds"])
            store["holds"] = [item for item in store["holds"] if item.get("id") != hold_id]
            if len(store["holds"]) == before:
                raise HTTPException(404, detail={"code": "hold_not_found", "message": "Questo HOLD non esiste."})
            _save_store(project_id, store)
        return _build_response(connection, project_id, version_id, store)


@router.post("/freeze", response_model=DesignGovernanceRead, status_code=201)
def freeze_version(project_id: str, version_id: str, payload: FreezeRequest | None = None) -> DesignGovernanceRead:
    req = payload or FreezeRequest()
    with open_sqlite_connection(read_only=True) as connection:
        req_data = design_requirements.read(connection, project_id, version_id)
        with _project_lock(project_id):
            store, _ = _load_store(project_id)
            now = _now_iso()
            numbers = _snapshot_numbers(req_data.numbers)
            verdicts: dict[str, str] = {item.id: item.verdict for item in req_data.requirements}
            digest = _snapshot_digest(numbers, verdicts)
            open_holds = sum(1 for item in store["holds"] if item.get("status", "open") == "open")
            label = req.label.strip() or f"Freeze {now[:10]}"
            note = req.note.strip()
            snapshot = FreezeSnapshot(
                version_id=version_id,
                label=label,
                note=note,
                frozen_at=now,
                snapshot_digest=digest,
                numbers=numbers,
                requirement_verdicts=verdicts,
                open_hold_count=open_holds,
            )
            store["freezes"][version_id] = snapshot.model_dump()
            store["freeze_history"].append(FreezeHistoryEntry(
                event="frozen",
                version_id=version_id,
                at=now,
                label=label,
                note=note,
                snapshot_digest=digest,
            ).model_dump())
            _save_store(project_id, store)
        return _build_response(connection, project_id, version_id, store)


@router.delete("/freeze", response_model=DesignGovernanceRead)
def unfreeze_version(project_id: str, version_id: str) -> DesignGovernanceRead:
    with open_sqlite_connection(read_only=True) as connection:
        _require_version(connection, project_id, version_id)
        with _project_lock(project_id):
            store, _ = _load_store(project_id)
            removed = store["freezes"].pop(version_id, None)
            if removed is not None:
                store["freeze_history"].append(FreezeHistoryEntry(
                    event="unfrozen",
                    version_id=version_id,
                    at=_now_iso(),
                    label=str(removed.get("label") or ""),
                    note="",
                    snapshot_digest=removed.get("snapshot_digest"),
                ).model_dump())
                _save_store(project_id, store)
        return _build_response(connection, project_id, version_id, store)
