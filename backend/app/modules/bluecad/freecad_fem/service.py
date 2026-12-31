"""Static FEM through FreeCAD: setup, inspect, run and run record (spec 503).

Runs are synchronous and one at a time. The run record is JSON beside the artifacts under the data root (no SQLite
migration), written as ``running`` before the worker starts; a record that claims to run but is not owned by this
process is reported ``interrupted``. It is the truth; a worker result is a proposal until the equilibrium and mesh-quality checks pass.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sys
import threading
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import HTTPException

from app.core.database import open_sqlite_connection
from app.core.paths import build_paths
from app.modules.bluecad.freecad_bridge import FreecadBridgeError, validate_spreadsheet_edits
from app.modules.bluecad.freecad_fem import execution, results
from app.modules.bluecad.freecad_fem import settings as fem
from app.modules.bluecad.freecad_fem.execution import FemExecutionError
from app.modules.materials import service as materials_service
from app.modules.materials.models import convert_unit_value

RUN_RECORD_VERSION = "freecad_static_fem_run_v1"
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
RUN_ID_RE = re.compile(r"^femrun_[0-9a-f]{12}$")
LOG_KEEP_CHARS = 200_000
MAX_OVERRIDES = 50
_RUN_LOCK = threading.Lock()
_ACTIVE: set[str] = set()  # run ids this process is running
_INTERRUPTED = "Il backend si è fermato durante l'analisi: nessun risultato è stato registrato."
_SETUP_LOCKS: dict[str, threading.Lock] = defaultdict(threading.Lock)
_SETUP_LOCKS_GUARD = threading.Lock()


def _setup_lock(workspace_id: str) -> threading.Lock:
    """One lock per workspace around the setup and undo read-modify-write."""
    with _SETUP_LOCKS_GUARD:
        return _SETUP_LOCKS[workspace_id]


def _digest(payload: Any) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _root(workspace_id: str) -> Path:
    return build_paths().bluecad_freecad_fem_dir(workspace_id)


def _check_sha(file_sha256: Any) -> str:
    if not isinstance(file_sha256, str) or SHA_RE.fullmatch(file_sha256) is None:
        raise FemExecutionError("FREECAD_FILE_INVALID", "Il file FreeCAD non è valido.", 400)
    return file_sha256


def _check_object(object_name: Any) -> str | None:
    if object_name is None:
        return None
    if not isinstance(object_name, str) or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", object_name) is None:
        raise FemExecutionError("FREECAD_OBJECT_NAME_INVALID", "Nome oggetto FreeCAD non valido.", 400)
    return object_name


def _source_file(workspace_id: str, file_sha256: str) -> Path:
    source = build_paths().bluecad_freecad_source_file(workspace_id, _check_sha(file_sha256))
    if source.is_symlink() or source.parent.is_symlink() or not source.is_file():
        raise FemExecutionError("FREECAD_FILE_NOT_FOUND", "File FreeCAD non registrato in questo workspace.", 404)
    if hashlib.sha256(source.read_bytes()).hexdigest() != file_sha256:
        raise FemExecutionError("FREECAD_FILE_INVALID", "La copia del file non è più valida.", 409)
    return source


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


# ---- status and contract -------------------------------------------------------------------------

def status(workspace_id: str) -> dict[str, Any]:
    state: dict[str, Any] = {"ready": False, "code": None, "runtime": None, "tools": {}, "worker_sha256": execution.worker_sha256(),
                             "settings_version": fem.FREECAD_FEM_SETTINGS_VERSION}
    try:
        _, digest = execution.resolve_runtime()
        state["runtime"] = {"sha256": digest}
    except FemExecutionError as exc:
        state["code"] = exc.code
        state["message"] = exc.message
        return state
    try:
        tools = execution.resolve_tools()
    except FemExecutionError as exc:
        state["code"] = exc.code
        state["message"] = exc.message
        return state
    state["tools"] = {name: {"version": tool["version"], "sha256": tool["sha256"]} for name, tool in tools.items()}
    state["ready"] = True
    return state


def contract() -> dict[str, Any]:
    return fem.settings_contract()


# ---- setup -----------------------------------------------------------------------------------------

def _setup_path(workspace_id: str, file_sha256: str) -> Path:
    return _root(workspace_id) / "setups" / f"{_check_sha(file_sha256)}.json"


def _inspect_path(workspace_id: str, file_sha256: str) -> Path:
    return _root(workspace_id) / "setups" / f"{_check_sha(file_sha256)}.inspect.json"


def _known_faces(workspace_id: str, file_sha256: str) -> dict[int, dict[str, Any]] | None:
    cached = _read_json(_inspect_path(workspace_id, file_sha256))
    if not cached or not isinstance(cached.get("faces"), list):
        return None
    return {int(face["face"]): face for face in cached["faces"] if isinstance(face, dict) and "face" in face}


def _stored_setup(workspace_id: str, file_sha256: str) -> tuple[dict[str, Any] | None, bool]:
    """The saved setup, and whether a file is there that cannot be read as one."""
    path = _setup_path(workspace_id, file_sha256)
    stored = _read_json(path)
    if stored is not None and stored.get("version") == fem.FREECAD_FEM_SETTINGS_VERSION and all(
            isinstance(stored.get(part), dict) and set(stored[part]) == set(fem.FIELDS) for part in ("values", "sources")):
        try:  # this host's CPU count is no reason to call a saved setup unreadable
            fem.admit_setup(stored["values"], stored["sources"], host_cpus=sys.maxsize)
        except fem.FemSettingError:
            pass
        else:
            return stored, False
    return None, path.exists()


def _corrupt_setup() -> FemExecutionError:
    return FemExecutionError("FREECAD_FEM_SETUP_CORRUPT",
                             "Le impostazioni salvate non sono leggibili: invia tutte le impostazioni per sostituirle.", 409)


def get_setup(workspace_id: str, file_sha256: str) -> dict[str, Any]:
    _source_file(workspace_id, file_sha256)
    stored, corrupt = _stored_setup(workspace_id, file_sha256)
    if corrupt:
        raise _corrupt_setup()
    if stored is None:
        return {**fem.default_setup(), "file_sha256": file_sha256, "updated_at": None, "undo_token": None}
    saved = _read_json(_undo_path(workspace_id, file_sha256))
    live = saved is not None and saved.get("created_updated_at") == stored.get("updated_at")
    return {**stored, "undo_token": saved["token"] if live and saved else None}


def _fill_faces(patch: dict[str, Any], known: dict[int, dict[str, Any]] | None) -> dict[str, Any]:
    """A face given by index alone takes the area, centroid and normal of the last inspection (the stale-setup check needs them)."""
    out = dict(patch)
    for group in ("fixed", "forces", "pressures"):
        entries = out.get(group)
        if not isinstance(entries, list):
            continue
        filled = []
        for entry in entries:
            faces = entry.get("faces") if isinstance(entry, dict) else None
            if not isinstance(faces, list):
                filled.append(entry)
                continue
            refs = []
            for ref in faces:
                if isinstance(ref, dict) and "face" in ref and (isinstance(ref["face"], bool) or not isinstance(ref["face"], int)):
                    raise FemExecutionError("FREECAD_FEM_FACE_INVALID", "L'indice della faccia deve essere un intero.", 400,
                                            {"field": group})
                face = ref.get("face") if isinstance(ref, dict) else None
                actual = known.get(face) if known and isinstance(face, int) else None
                if actual is not None and set(ref) == {"face"}:
                    ref = {"face": ref["face"], "area_mm2": actual.get("area_mm2"), "centroid_mm": actual.get("centroid_mm"),
                           **({"normal": actual["normal"]} if actual.get("normal") is not None else {})}
                refs.append(ref)
            filled.append({**entry, "faces": refs})
        out[group] = filled
    return out


def put_setup(workspace_id: str, file_sha256: str, patch: dict[str, Any], source: str, *, undo: bool = False) -> dict[str, Any]:
    """Change named fields; ``source`` is supplied by the caller (route or tool), never by a request body.

    ``undo=True`` keeps the previous setup under a one-use token returned as ``undo_token``.
    """
    _source_file(workspace_id, file_sha256)
    with _setup_lock(workspace_id):
        return _put_setup_locked(workspace_id, file_sha256, patch, source, undo)


def _put_setup_locked(workspace_id: str, file_sha256: str, patch: dict[str, Any], source: str, undo: bool) -> dict[str, Any]:
    current, corrupt = _stored_setup(workspace_id, file_sha256)
    if corrupt and set(patch) != set(fem.FIELDS):  # only a whole setup may replace an unreadable one
        raise _corrupt_setup()
    known = _known_faces(workspace_id, file_sha256)
    try:
        admitted = fem.apply_patch(current, _fill_faces(patch, known), source, known_faces=known)
    except fem.FemSettingError as exc:
        status = 422 if exc.code == "SETTING_NOT_FINITE" else 400
        raise FemExecutionError(exc.code, f"{exc.field} {exc.message}", status, {"field": exc.field, **exc.detail}) from exc
    record = {**admitted, "file_sha256": file_sha256, "updated_at": _now()}
    if undo:
        token = uuid4().hex
        _write_json(_undo_path(workspace_id, file_sha256), {"token": token, "previous": current, "created_updated_at": record["updated_at"]})
    _write_json(_setup_path(workspace_id, file_sha256), record)
    return {**record, "undo_token": token} if undo else record


def _undo_path(workspace_id: str, file_sha256: str) -> Path:
    return _root(workspace_id) / "setups" / f"{_check_sha(file_sha256)}.undo.json"


def undo_setup(workspace_id: str, file_sha256: str, token: Any) -> dict[str, Any]:
    """Restore the setup held before a chat change; refused when the token is unknown, used, or a later change superseded it."""
    _source_file(workspace_id, file_sha256)
    with _setup_lock(workspace_id):
        _undo_setup_locked(workspace_id, file_sha256, token)
    return get_setup(workspace_id, file_sha256)


def _undo_setup_locked(workspace_id: str, file_sha256: str, token: Any) -> None:
    saved = _read_json(_undo_path(workspace_id, file_sha256))
    if saved is None or not isinstance(token, str) or saved.get("token") != token:
        raise FemExecutionError("UNDO_TOKEN_NOT_FOUND", "Annullamento non disponibile.", 404)
    current = _read_json(_setup_path(workspace_id, file_sha256))
    if current is None or current.get("updated_at") != saved.get("created_updated_at"):
        raise FemExecutionError("UNDO_SUPERSEDED", "Le impostazioni sono cambiate dopo la modifica: non si può annullare.", 409)
    previous = saved.get("previous")
    if isinstance(previous, dict):
        _write_json(_setup_path(workspace_id, file_sha256), previous)
    else:
        _setup_path(workspace_id, file_sha256).unlink(missing_ok=True)
    _undo_path(workspace_id, file_sha256).unlink(missing_ok=True)


def cached_inspect(workspace_id: str, file_sha256: str) -> dict[str, Any] | None:
    """The last inspection of this part (faces, aliases) without running the worker."""
    _source_file(workspace_id, file_sha256)
    return _read_json(_inspect_path(workspace_id, file_sha256))


def list_files(workspace_id: str) -> list[dict[str, Any]]:
    """Registered FreeCAD parts of this workspace (Spec 327 references), one entry per file hash."""
    with open_sqlite_connection() as connection:
        rows = connection.execute(
            "SELECT fcstd_sha256, document_file_name, MIN(created_at) AS created_at FROM bluecad_freecad_references "
            "WHERE workspace_id = ? GROUP BY fcstd_sha256, document_file_name ORDER BY created_at, document_file_name",
            (workspace_id,),
        ).fetchall()
    return [{"file_sha256": row["fcstd_sha256"], "file_name": row["document_file_name"]} for row in rows]


# ---- run proposal (chat runs wait for the user) -----------------------------------------------------

def _proposal_path(workspace_id: str) -> Path:
    return _root(workspace_id) / "run_proposal.json"


def propose_run(workspace_id: str, file_sha256: str, object_name: Any, overrides: Any) -> dict[str, Any]:
    """Store a chat request to run; nothing starts until the user confirms it in the section.

    Refused now, with the same typed errors as a run, when the runtime, the tools, the setup or the material are not usable.
    """
    _source_file(workspace_id, file_sha256)
    execution.resolve_runtime()
    execution.resolve_tools()
    setup = get_setup(workspace_id, file_sha256)
    _ready_or_raise(setup)
    material = material_inputs(workspace_id, setup["values"]["material_id"])
    proposal = {"proposal_id": f"femprop_{uuid4().hex[:12]}", "file_sha256": file_sha256, "object_name": _check_object(object_name),
                "parameter_overrides": _validated_overrides(overrides, "chat"), "source": "chat", "created_at": _now(),
                "setup_values": setup["values"], "setup_digest": _digest(setup["values"]),
                "material": {"material_id": material["material_id"], "name": material["name"]}, "material_digest": _digest(material)}
    with _setup_lock(workspace_id):
        _write_json(_proposal_path(workspace_id), proposal)
    return proposal


def get_proposal(workspace_id: str) -> dict[str, Any] | None:
    return _read_json(_proposal_path(workspace_id))


def dismiss_proposal(workspace_id: str, proposal_id: Any) -> None:
    with _setup_lock(workspace_id):
        _claim_proposal(workspace_id, proposal_id)


def _claim_proposal(workspace_id: str, proposal_id: Any) -> dict[str, Any]:
    """Read and remove the proposal in one step; the caller holds the setup lock, so only one caller can claim it."""
    proposal = get_proposal(workspace_id)
    if proposal is None or proposal.get("proposal_id") != proposal_id:
        raise FemExecutionError("FREECAD_FEM_PROPOSAL_NOT_FOUND", "Proposta di analisi non trovata.", 404)
    _proposal_path(workspace_id).unlink(missing_ok=True)
    return proposal


def confirm_proposal(workspace_id: str, proposal_id: Any) -> dict[str, Any]:
    """Run the proposed analysis with the confirmed setup; the proposal is consumed unless another analysis is merely running."""
    # The claim, the check and the snapshot share one lock hold: one caller owns the proposal and runs exactly the values it verified.
    with _setup_lock(workspace_id):
        proposal = _claim_proposal(workspace_id, proposal_id)
        file_sha256 = proposal["file_sha256"]
        setup = get_setup(workspace_id, file_sha256)
        if _digest(setup["values"]) != proposal.get("setup_digest"):
            raise FemExecutionError("FREECAD_FEM_PROPOSAL_STALE", "Le impostazioni sono cambiate dopo la proposta: chiedi una nuova proposta.",
                                    409, {"changed": "setup"})
        material = material_inputs(workspace_id, setup["values"]["material_id"])
        if _digest(material) != proposal.get("material_digest"):
            raise FemExecutionError("FREECAD_FEM_PROPOSAL_STALE", "Il materiale è cambiato dopo la proposta: chiedi una nuova proposta.", 409,
                                    {"changed": "material"})
    try:
        return start_run(workspace_id, file_sha256, proposal.get("object_name"),
                         [{"alias": item["alias"], "expression": item["expression"]} for item in proposal.get("parameter_overrides") or []],
                         "chat", _confirmed=(setup, material))
    except FemExecutionError as exc:
        if exc.code == "FREECAD_FEM_BUSY":
            with _setup_lock(workspace_id):
                if get_proposal(workspace_id) is None:
                    _write_json(_proposal_path(workspace_id), proposal)
        raise


# ---- inspect ---------------------------------------------------------------------------------------

def _validated_overrides(raw: Any, source: str) -> list[dict[str, str]]:
    if raw in (None, []):
        return []
    try:
        cleaned = validate_spreadsheet_edits(raw, require_expected=False)
    except FreecadBridgeError as exc:
        raise FemExecutionError(exc.code, str(exc), exc.status_code) from exc
    return [{**item, "source": source} for item in cleaned]


def _stage(run_dir: Path, source: Path) -> str:
    run_dir.mkdir(parents=True, exist_ok=True)
    target = run_dir / execution.PART_FILE
    shutil.copyfile(source, target)
    return hashlib.sha256(target.read_bytes()).hexdigest()


def _worker_error(result: dict[str, Any], run_dir: Path) -> FemExecutionError:
    error = result.get("error") or {}
    return FemExecutionError(str(error.get("code", "FREECAD_FEM_WORKER_FAILED")), _mask(str(error.get("message", "Worker fallito.")), run_dir)[:500], 422)


def inspect_part(workspace_id: str, file_sha256: str, object_name: str | None, overrides: Any, source: str) -> dict[str, Any]:
    source_file = _source_file(workspace_id, file_sha256)
    name = _check_object(object_name)
    cleaned = _validated_overrides(overrides, source)
    runtime, _ = execution.resolve_runtime()
    if not _RUN_LOCK.acquire(blocking=False):
        raise FemExecutionError("FREECAD_FEM_BUSY", "Un'altra analisi è in corso.", 409)
    try:
        run_dir = _root(workspace_id) / "inspect" / f"insp_{uuid4().hex[:12]}"
        try:
            _stage(run_dir, source_file)
            limits = execution.make_limits(run_dir, 120)
            result = execution.run_worker("inspect", run_dir, execution.build_job("inspect", object_name=name, overrides=cleaned), limits, runtime)
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)
    finally:
        _RUN_LOCK.release()
    if not result["ok"]:
        raise _worker_error(result, run_dir)
    payload = {"object": result.get("object"), "solids": result.get("solids", []), "faces": result.get("faces", []),
               "aliases": result.get("aliases", []), "volume_mm3": result.get("volume_mm3"), "file_sha256": file_sha256,
               "parameter_overrides": cleaned, "inspected_at": _now()}
    _write_json(_inspect_path(workspace_id, file_sha256), payload)
    return payload


# ---- material --------------------------------------------------------------------------------------

def material_inputs(workspace_id: str, material_id: str | None) -> dict[str, Any]:
    """Young's modulus, Poisson ratio and density are required ("manca il dato" blocks the run); yield is optional."""
    if not material_id:
        raise FemExecutionError("FREECAD_FEM_MATERIAL_MISSING", f"Materiale: {results.MISSING}.", 409, {"missing": ["material_id"]})
    with open_sqlite_connection() as connection:
        data_workspace = materials_service.resolve_materials_workspace_id(connection, workspace_id)
        try:
            card = materials_service.get_material(connection, data_workspace, material_id)
        except HTTPException as exc:
            raise FemExecutionError("FREECAD_FEM_MATERIAL_NOT_FOUND", "Materiale non trovato nella libreria.", 404) from exc
    values = {key: materials_service._numeric_prop(card, key) for key in ("youngs_modulus", "poisson_ratio", "density", "yield_strength")}
    missing = [key for key in ("youngs_modulus", "poisson_ratio", "density") if values[key] is None]
    if missing:
        raise FemExecutionError("FREECAD_FEM_MATERIAL_INCOMPLETE", f"Materiale: {results.MISSING} ({', '.join(missing)}).", 409, {"missing": missing})
    young, nu, rho = values["youngs_modulus"], values["poisson_ratio"], values["density"]
    assert young is not None and nu is not None and rho is not None
    if young <= 0 or rho <= 0 or not 0.0 <= nu < 0.5:
        raise FemExecutionError("FREECAD_FEM_MATERIAL_INVALID", "Valori del materiale fuori dal dominio fisico.", 409)
    yield_pa = values["yield_strength"]
    return {
        "material_id": material_id,
        "name": card.name,
        "youngs_modulus_mpa": convert_unit_value(young, source_unit="Pa", target_unit="MPa", property_key="youngs_modulus"),
        "poisson_ratio": nu,
        "density_tonne_mm3": convert_unit_value(rho, source_unit="kg/m3", target_unit="tonne/mm^3", property_key="density"),
        "yield_strength_mpa": (convert_unit_value(yield_pa, source_unit="Pa", target_unit="MPa", property_key="yield_strength")
                               if yield_pa and yield_pa > 0 else None),
    }


# ---- runs ------------------------------------------------------------------------------------------

def _run_dir(workspace_id: str, run_id: str) -> Path:
    if RUN_ID_RE.fullmatch(run_id) is None:
        raise FemExecutionError("FREECAD_FEM_RUN_NOT_FOUND", "Analisi non trovata.", 404)
    return _root(workspace_id) / "runs" / run_id


def public_run(record: dict[str, Any]) -> dict[str, Any]:
    """The record without host paths: tool and runtime paths are removed, the run directory is masked in the log."""
    out = json.loads(json.dumps(record))
    for tool in (out.get("tools") or {}).values():
        if isinstance(tool, dict):
            tool.pop("path", None)
    return out


def _ready_or_raise(setup: dict[str, Any]) -> None:
    values = setup["values"]
    missing = []
    if not values["fixed"]:
        missing.append("fixed")
    if not (values["forces"] or values["pressures"] or values["self_weight_enabled"]):
        missing.append("load")
    if missing:
        raise FemExecutionError("FREECAD_FEM_SETUP_INCOMPLETE", f"Impostazione incompleta: {results.MISSING} ({', '.join(missing)}).", 409,
                                {"missing": missing})


def _stale_faces(setup_values: dict[str, Any], faces: list[dict[str, Any]]) -> list[int]:
    now = {int(face["face"]): face for face in faces}
    bad: list[int] = []
    for group in ("fixed", "forces", "pressures"):
        for constraint in setup_values[group]:
            for ref in constraint["faces"]:
                actual = now.get(ref["face"])
                if actual is None or fem.face_is_stale(ref, actual):
                    bad.append(ref["face"])
    return sorted(set(bad))


def start_run(workspace_id: str, file_sha256: str, object_name: str | None, overrides: Any, source: str,
              _confirmed: tuple[dict[str, Any], dict[str, Any]] | None = None) -> dict[str, Any]:
    """Run one analysis with the stored setup. Fails closed before any directory exists when the runtime or tools are unusable.

    ``_confirmed`` (setup, material) is the snapshot a confirmed proposal verified; it replaces the re-read.
    """
    source_file = _source_file(workspace_id, file_sha256)
    name = _check_object(object_name)
    cleaned = _validated_overrides(overrides, source)
    runtime, runtime_digest = execution.resolve_runtime()
    tools = execution.resolve_tools()
    if _confirmed is not None:
        setup, material = _confirmed
        _ready_or_raise(setup)
    else:
        setup = get_setup(workspace_id, file_sha256)
        _ready_or_raise(setup)
        material = material_inputs(workspace_id, setup["values"]["material_id"])
    if not _RUN_LOCK.acquire(blocking=False):
        raise FemExecutionError("FREECAD_FEM_BUSY", "Un'altra analisi è in corso.", 409)
    try:
        return _execute(workspace_id, file_sha256, source_file, name, cleaned, setup, material, runtime, runtime_digest, tools)
    finally:
        _ACTIVE.clear()  # the run is over, or died: a record still "running" now reads as interrupted
        _RUN_LOCK.release()


def _execute(workspace_id: str, file_sha256: str, source_file: Path, name: str | None, overrides: list[dict[str, str]],
             setup: dict[str, Any], material: dict[str, Any], runtime: Path, runtime_digest: str,
             tools: dict[str, dict[str, Any]]) -> dict[str, Any]:
    run_id = f"femrun_{uuid4().hex[:12]}"
    run_dir = _run_dir(workspace_id, run_id)
    record: dict[str, Any] = {
        "version": RUN_RECORD_VERSION, "run_id": run_id, "workspace_id": workspace_id, "file_sha256": file_sha256,
        "part_sha256": None, "object_name": name, "created_at": _now(), "finished_at": None, "status": "running",
        "settings": {"version": setup["version"], "values": setup["values"], "sources": setup["sources"]},
        "fixed_native_settings": fem.fixed_native_settings(setup["values"]),
        "parameter_overrides": overrides,
        "material": {k: v for k, v in material.items()},
        "tools": {"freecad": {"runtime_sha256": runtime_digest}, **{n: dict(t) for n, t in tools.items()}},
        "worker_sha256": execution.worker_sha256(), "freecad_version": None,
        "results": None, "verdict": None, "errors": [], "log": "",
    }
    values = setup["values"]
    _ACTIVE.add(run_id)
    try:
        record["part_sha256"] = _stage(run_dir, source_file)
        limits = execution.make_limits(run_dir, int(values["solver_timeout_s"]))
        record["limits"] = {"wall_seconds": limits.wall_seconds, "memory_bytes": limits.memory_bytes, "disk_bytes": limits.disk_bytes}
        _write_json(run_dir / "run.json", record)
        inspected = execution.run_worker("inspect", run_dir, execution.build_job("inspect", object_name=name, overrides=overrides), limits, runtime)
        record["log"] += str(inspected.pop("_log", ""))
        record["inspect_usage"] = inspected.pop("_usage", None)
        if not inspected["ok"]:
            raise _worker_error(inspected, run_dir)
        stale = _stale_faces(values, inspected.get("faces", []))
        if stale:
            raise FemExecutionError("FACE_STALE", "Le facce selezionate non corrispondono più alla parte: ispeziona di nuovo.", 409, {"faces": stale})
        # Pressure resultants depend on live geometry, including the absence of a planar normal.
        faces = {face["face"]: face for face in inspected["faces"]}
        for pressure in values["pressures"]:
            for ref in pressure["faces"]:
                actual = faces[ref["face"]]
                ref["area_mm2"] = actual["area_mm2"]
                ref["normal"] = actual.get("normal") if actual.get("surface") == "Plane" else None
        job = execution.build_job("run", object_name=inspected.get("object") or name, overrides=overrides, setup_values=values,
                                  material=material, tools=tools)
        result = execution.run_worker("run", run_dir, job, limits, runtime)
        record["log"] += str(result.pop("_log", ""))
        record["usage"] = result.pop("_usage", None)
        if not result["ok"]:
            raise _worker_error(result, run_dir)
        record["freecad_version"] = result.get("freecad_version")
        frd = _inside(run_dir, result.get("frd"))
        dat = _inside(run_dir, result.get("dat")) if result.get("dat") else None
        inp = _inside(run_dir, result.get("inp")) if result.get("inp") else None
        try:
            record["results"] = results.evaluate(
                frd_path=frd, dat_path=dat, inp_path=inp, setup_values=values, mesh=dict(result.get("mesh") or {}),
                density_tonne_mm3=material["density_tonne_mm3"], volume_mm3=result.get("volume_mm3"),
                yield_mpa=material["yield_strength_mpa"], fixed_count=len(values["fixed"]),
                fixed_set_names=result.get("fixed_set_names"))
        except results.ResultUnbalancedError as exc:
            raise FemExecutionError("FREECAD_FEM_RESULT_UNBALANCED",
                                    f"Le reazioni non equilibrano il carico, risultati scartati: {exc}", 422) from exc
        except results.ResultParseError as exc:
            raise FemExecutionError("FREECAD_FEM_RESULT_UNREADABLE", f"Risultati non leggibili: {exc}", 422) from exc
        record["verdict"] = record["results"]["verdict"]
        record["status"] = "completed"
        analysis = run_dir / execution.ANALYSIS_NAME
        record["analysis_file"] = analysis.name if (analysis.is_file() and not analysis.is_symlink()) else None
    except FemExecutionError as exc:
        record["status"] = "failed"
        record["errors"].append({"code": exc.code, "message": exc.message, **({"detail": exc.detail} if exc.detail else {})})
    except OSError as exc:
        record["status"] = "failed"
        record["errors"].append({"code": "FREECAD_FEM_RUN_IO_ERROR",
                                 "message": f"Errore di lettura o scrittura durante l'analisi: {exc.strerror or type(exc).__name__}."})
    record["finished_at"] = _now()
    record["log"] = _mask(record["log"], run_dir)[-LOG_KEEP_CHARS:]
    try:
        _write_json(run_dir / "run.json", record)
    except OSError as exc:
        raise FemExecutionError("FREECAD_FEM_RUN_IO_ERROR", "Il record dell'analisi non si può scrivere (disco pieno?).", 507) from exc
    return public_run(record)


def _inside(run_dir: Path, relative: Any) -> Path:
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute() or ".." in Path(relative).parts:
        raise FemExecutionError("FREECAD_FEM_WORKER_PROTOCOL_ERROR", "Percorso risultato non valido.", 502)
    path = (run_dir / relative)
    if path.is_symlink() or run_dir.resolve() not in path.resolve().parents:
        raise FemExecutionError("FREECAD_FEM_WORKER_PROTOCOL_ERROR", "Percorso risultato non valido.", 502)
    return path


def _mask(text: str, run_dir: Path) -> str:
    data_root = str(build_paths().data_root)
    text = text.replace(str(run_dir), "<run>").replace(data_root, "<data>")
    text = text.replace(str(execution.WORKER_SCRIPT), "<worker>")
    return re.sub(r"""(?<![\w>])/(?:[^/\s"']+/)+[^\s"']+""", "<path>", text)


def _settled(run_dir: Path, record: dict[str, Any]) -> dict[str, Any]:
    """A record claiming to run that this process does not run was cut off: say so, invent nothing."""
    if record.get("status") != "running" or record.get("run_id") in _ACTIVE:
        return record
    record = _read_json(run_dir / "run.json") or record  # the run may have finished since the caller's read
    if record.get("status") != "running":
        return record
    record = {**record, "status": "interrupted", "finished_at": _now(),
              "errors": [*record.get("errors", []), {"code": "FREECAD_FEM_RUN_INTERRUPTED", "message": _INTERRUPTED}]}
    try:
        _write_json(run_dir / "run.json", record)
    except OSError:
        pass  # still reported as interrupted; the next read tries again
    return record


def list_runs(workspace_id: str, limit: int | None = 50, *, settle: bool = True) -> list[dict[str, Any]]:
    base = _root(workspace_id) / "runs"
    records = []
    if base.is_dir():
        for entry in base.iterdir():
            record = _read_json(entry / "run.json") if RUN_ID_RE.fullmatch(entry.name) else None
            if record is not None:
                records.append(_settled(entry, record) if settle else record)
            elif not settle and RUN_ID_RE.fullmatch(entry.name):
                raise FemExecutionError("FREECAD_FEM_RUN_UNREADABLE", "FEM run record is unreadable.")
    records.sort(key=lambda r: str(r.get("created_at")), reverse=True)
    return [{k: r.get(k) for k in ("run_id", "file_sha256", "status", "verdict", "created_at", "finished_at", "errors")}
            for r in records[: max(1, min(limit, 200)) if limit is not None else None]]


def get_run(workspace_id: str, run_id: str, *, settle: bool = True) -> dict[str, Any]:
    run_dir = _run_dir(workspace_id, run_id)
    record = _read_json(run_dir / "run.json")
    if record is None:
        raise FemExecutionError("FREECAD_FEM_RUN_NOT_FOUND", "Analisi non trovata.", 404)
    return public_run(_settled(run_dir, record) if settle else record)


def get_run_analysis_file(workspace_id: str, run_id: str) -> Path:
    """Return the saved analysis.FCStd path inside the run directory, refusing missing files or escapes."""
    run_dir = _run_dir(workspace_id, run_id)
    record = _read_json(run_dir / "run.json")
    if record is None:
        raise FemExecutionError("FREECAD_FEM_RUN_NOT_FOUND", "Analisi non trovata.", 404)
    if record.get("analysis_file") != execution.ANALYSIS_NAME:
        raise FemExecutionError("FREECAD_FEM_ANALYSIS_NOT_FOUND", "File di analisi FreeCAD non disponibile.", 404)
    path = run_dir / execution.ANALYSIS_NAME
    resolved_dir = run_dir.resolve()
    if run_dir.is_symlink() or path.is_symlink() or not path.is_file() or resolved_dir not in path.resolve().parents:
        raise FemExecutionError("FREECAD_FEM_ANALYSIS_NOT_FOUND", "File di analisi FreeCAD non disponibile.", 404)
    return path
