"""Geometry-agnostic shear exposure and per-passage cell damage evaluator (spec 469).

Consumes either:
- Stage A (`cfd_pipe_run`): completed OpenFOAM `bluecad/cfd_pipe` runs via `(cfd_component_id, cfd_run_id)`.
- Stage B (`cfd_summary`): typed `CfdShearSummaryV1` consumer contract for future Spec 477 stages 2-4.
- Screening (`screening_smooth_pipe`, `screening_bare_impeller`): validity-guarded correlations in
  `backend/app/modules/photobioreactor/centrifugal_pump_shear.py` (refusing on inserts or outside bounds).

Evaluates `wall_shear_stress` via Spec 471 `quantity_limits.evaluate_quantity_limit` and per-passage survival
`(1 - phi)^n` using an explicit `phi` (`shear_damage_fraction_per_passage`) from the pinned organism card.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.paths import build_paths
from app.modules.bio_models import service as bio_models
from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.photobioreactor import centrifugal_pump_shear as cps
from app.modules.process_stack import mixed
from app.modules.process_stack.quantity_limits import evaluate_quantity_limit

EVALUATOR_ID = "jarvis.shear_exposure"
MODEL_VERSION = 1
MISSING_DATA_MESSAGE = "this data is missing, I cannot calculate it"
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_CATALOG_RPM_MAP: dict[str, int] = {"1450": 1450, "2950": 2950}


class CfdShearSummaryV1(BaseModel):
    """Typed consumer contract for future Spec 477 stage 2-4 CFD shear summaries."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["cfd_shear_summary_v1"] = "cfd_shear_summary_v1"
    summary_kind: Literal["field_summary", "mrf_impeller", "trajectory_exposure"]
    component_id: str = Field(min_length=1, max_length=128)
    run_id: str = Field(min_length=1, max_length=128)
    geometry_digest: str = Field(min_length=1, max_length=128)
    solver_id: str = Field(min_length=1, max_length=128)
    tool_versions: dict[str, str] = Field(default_factory=dict)
    wall_shear_mean_pa: float | None = None
    wall_shear_max_pa: float | None = None
    representative_shear_pa: float = Field(ge=0.0, allow_inf_nan=False)
    dissipation_p95_m2_s3: float | None = None
    trajectory_pass_shear_p95_pa: float | None = None
    coverage_verdict: Literal["usable", "usable_with_warnings", "unchecked", "not_usable"]
    unmodeled_effects: list[str] = Field(default_factory=list)
    summary_digest: str = Field(min_length=1, max_length=128)


def compute_cfd_summary_digest(payload: dict[str, Any]) -> str:
    """Compute canonical SHA-256 digest of a CfdShearSummaryV1 payload excluding summary_digest."""
    body = {key: value for key, value in payload.items() if key != "summary_digest"}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    numeric = float(value)
    return numeric if math.isfinite(numeric) else None


def _param_si(unit: dict[str, Any], key: str) -> float | None:
    raw = (unit.get("params") or {}).get(key)
    if isinstance(raw, dict):
        return _num(raw.get("si"))
    return _num(raw)


def _param_source(unit: dict[str, Any], key: str, default: str = "default") -> str:
    sources = unit.get("setting_sources") or {}
    source = sources.get(key)
    if isinstance(source, str) and source in {"default", "user", "chat", "local_model"}:
        return source
    return default


def _options(unit: dict[str, Any]) -> dict[str, Any]:
    raw = unit.get("options") or {}
    return {
        "source_kind": str(raw.get("source_kind") or "screening_smooth_pipe"),
        "geometry_family": str(raw.get("geometry_family") or "smooth_circular_pipe"),
        "has_inserts": bool(raw.get("has_inserts", False)),
        "returns_to_culture": bool(raw.get("returns_to_culture", True)),
        "cfd_component_id": raw.get("cfd_component_id") or None,
        "cfd_run_id": raw.get("cfd_run_id") or None,
        "cfd_summary_id": raw.get("cfd_summary_id") or None,
        "pump_catalog_rpm": str(raw.get("pump_catalog_rpm") or "none"),
    }


def _material_adjacency(document: dict[str, Any]) -> dict[str, set[str]]:
    graph: dict[str, set[str]] = {}
    for item in (document.get("objects") or {}).values():
        if item.get("kind") != "stream" or item.get("type") == "EnergyStream":
            continue
        source = (item.get("source") or {}).get("unit")
        target = (item.get("target") or {}).get("unit")
        if source and target:
            graph.setdefault(source, set()).add(target)
            graph.setdefault(target, set()).add(source)
    return graph


def _connected_unit_ids(document: dict[str, Any], start_unit_id: str) -> set[str]:
    graph = _material_adjacency(document)
    seen = {start_unit_id}
    frontier = [start_unit_id]
    while frontier:
        current = frontier.pop()
        for neighbor in graph.get(current, ()):
            if neighbor not in seen:
                seen.add(neighbor)
                frontier.append(neighbor)
    return seen


def _resolve_unit_model_pin(
    document: dict[str, Any],
    unit: dict[str, Any],
) -> tuple[dict[str, Any] | None, str | None, str | None]:
    """Return (pin_dict, pin_source, error_code).

    Explicit `unit["model"]` takes precedence; otherwise resolves the unique biological
    model card pinned on the connected culture component.
    """
    explicit = unit.get("model") or None
    if isinstance(explicit, dict) and explicit.get("card_id"):
        return explicit, _param_source(unit, "model", "user"), None
    objects = document.get("objects") or {}
    connected = _connected_unit_ids(document, unit["id"])
    pins: dict[tuple[str, str, str], dict[str, Any]] = {}
    for uid in sorted(connected):
        other = objects.get(uid)
        if not isinstance(other, dict) or other.get("kind") != "unit" or uid == unit["id"]:
            continue
        pin = other.get("model")
        if isinstance(pin, dict) and pin.get("card_id") and pin.get("card_revision") and pin.get("card_digest"):
            key = (str(pin["card_id"]), str(pin["card_revision"]), str(pin["card_digest"]))
            pins[key] = pin
    if len(pins) > 1:
        return None, None, "SHEAR_CARD_AMBIGUOUS"
    if len(pins) == 1:
        return next(iter(pins.values())), "coupled_pbr_card", None
    return None, None, None


def _unit_liquid_volume_m3(unit: dict[str, Any]) -> float | None:
    utype = unit.get("type")
    if utype == "PhotobioreactorT1":
        d = _param_si(unit, "tube_inner_diameter")
        length = _param_si(unit, "tube_length")
        count = _param_si(unit, "tube_count")
        if d is not None and length is not None and count is not None and d > 0 and length > 0 and count >= 1:
            return count * math.pi * (d**2) / 4.0 * length
        return None
    if utype == "HoldupTank":
        vol = _param_si(unit, "liquid_volume")
        return vol if vol is not None and vol > 0 else None
    return None


def resolve_coupled_culture_volume(
    document: dict[str, Any],
    unit: dict[str, Any],
    *,
    culture_loops: list[dict[str, Any]] | None = None,
) -> tuple[float | None, str | None]:
    """Resolve explicit culture_volume or the uniquely coupled PBR/HoldupTank loop volume."""
    explicit = _param_si(unit, "culture_volume")
    if explicit is not None:
        if explicit > 0:
            return explicit, _param_source(unit, "culture_volume", "user")
        return None, None

    if culture_loops:
        containing = [loop for loop in culture_loops if unit["tag"] in (loop.get("units") or [])]
        if len(containing) == 1:
            vol = _num(containing[0].get("volume_m3"))
            return (vol, "coupled_loop") if vol is not None and vol > 0 else (None, None)
        if len(containing) > 1:
            return None, None

        objects = document.get("objects") or {}
        connected = _connected_unit_ids(document, unit["id"])
        connected_tags = {objects[uid]["tag"] for uid in connected if uid in objects}
        reachable_loops = [loop for loop in culture_loops if set(loop.get("units") or []) & connected_tags]
        if len(reachable_loops) == 1:
            vol = _num(reachable_loops[0].get("volume_m3"))
            return (vol, "coupled_loop") if vol is not None and vol > 0 else (None, None)
        return None, None

    objects = document.get("objects") or {}
    connected = _connected_unit_ids(document, unit["id"])
    culture_units = [
        objects[uid]
        for uid in sorted(connected)
        if isinstance(objects.get(uid), dict)
        and objects[uid].get("kind") == "unit"
        and objects[uid].get("type") in {"PhotobioreactorT1", "HoldupTank"}
    ]
    if not culture_units:
        return None, None

    # If multiple distinct cyclic PBR/tank loops feed this connected component, it is ambiguous.
    nodes = set(connected)
    edges = [
        (s["source"]["unit"], s["target"]["unit"], s)
        for s in objects.values()
        if s.get("kind") == "stream"
        and s.get("type") != "EnergyStream"
        and (s.get("source") or {}).get("unit") in nodes
        and (s.get("target") or {}).get("unit") in nodes
    ]
    sccs = mixed.components(nodes, edges)
    cyclic_culture_sccs = [
        group
        for group in sccs
        if (len(group) > 1 or any(a == b and a in group for a, b, _ in edges))
        and any(objects[uid].get("type") in {"PhotobioreactorT1", "HoldupTank"} for uid in group)
    ]
    if len(cyclic_culture_sccs) > 1:
        containing_sccs = [group for group in cyclic_culture_sccs if unit["id"] in group]
        if len(containing_sccs) != 1:
            return None, None
        target_units = [
            objects[uid]
            for uid in sorted(containing_sccs[0])
            if objects[uid].get("type") in {"PhotobioreactorT1", "HoldupTank"}
        ]
    else:
        target_units = culture_units

    volumes = [_unit_liquid_volume_m3(item) for item in target_units]
    if any(vol is None for vol in volumes):
        return None, None
    total = sum(vol for vol in volumes if vol is not None)
    return (total, "coupled_loop") if total > 0 else (None, None)


def coolprop_water_viscosity(temperature_k: float, pressure_pa: float = 101325.0) -> float | None:
    """Resolve pure-water dynamic viscosity (Pa*s) via CoolPropPropertyEvaluator."""
    if not math.isfinite(temperature_k) or temperature_k <= 0 or not math.isfinite(pressure_pa) or pressure_pa <= 0:
        return None
    from app.modules.engineering.evaluator_contracts import EvaluationRequest
    from app.modules.process_stack._common import quantities
    from app.modules.process_stack.properties import EVALUATOR_ID as PROPERTY_EVALUATOR_ID
    from app.modules.process_stack.properties import CoolPropPropertyEvaluator

    now = datetime.now(UTC)
    req = EvaluationRequest.model_validate({
        "request_ref": {
            "authority_owner": "process",
            "object_type": "evaluation_request",
            "object_id": "shear-exposure/water",
            "workspace_id": "process",
            "revision": "1",
        },
        "evaluator_id": PROPERTY_EVALUATOR_ID,
        "subject_ref": {
            "authority_owner": "process",
            "object_type": "material_state",
            "object_id": "shear-exposure/fluid",
            "workspace_id": "process",
            "revision": "1",
        },
        "inputs": [item.model_dump(mode="json") for item in quantities({
            "temperature": (temperature_k, "K"),
            "pressure": (pressure_pa, "Pa"),
        })],
        "requested_at": now - timedelta(seconds=1),
        "deadline_at": now + timedelta(seconds=5),
    })
    res = CoolPropPropertyEvaluator().evaluate(req)
    if res.status != "succeeded":
        return None
    for item in res.outputs:
        if item.name == "dynamic_viscosity":
            val = _num(item.value.value)
            return val if val is not None and val > 0 else None
    return None


def _cfd_summary_paths(workspace_id: str, component_id: str, summary_id: str) -> list[Path]:
    if not (_SAFE_ID_RE.fullmatch(workspace_id) and _SAFE_ID_RE.fullmatch(component_id) and _SAFE_ID_RE.fullmatch(summary_id)):
        return []
    base = build_paths().workspaces_dir / workspace_id / "design_cfd_runs" / component_id
    return [
        base / "shear_summaries" / f"{summary_id}.json",
        base / summary_id / "shear_summary.json",
    ]


def load_cfd_summary(workspace_id: str, component_id: str, summary_id: str) -> tuple[dict[str, Any] | None, str | None]:
    """Load and verify a CfdShearSummaryV1 artifact if present on disk.

    Returns `(summary_dict, refusal_code)` where `(None, None)` means the artifact is absent.
    """
    for path in _cfd_summary_paths(workspace_id, component_id, summary_id):
        if path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return None, "SHEAR_CFD_SUMMARY_INVALID"
            if not isinstance(raw, dict):
                return None, "SHEAR_CFD_SUMMARY_INVALID"
            try:
                validated = CfdShearSummaryV1.model_validate(raw)
            except ValidationError:
                return None, "SHEAR_CFD_SUMMARY_INVALID"
            if validated.component_id != component_id:
                return None, "SHEAR_CFD_SUMMARY_INVALID"
            if validated.summary_digest != compute_cfd_summary_digest(raw):
                return None, "SHEAR_CFD_SUMMARY_INVALID"
            return validated.model_dump(mode="json"), None
    return None, None


def _screening_validity_error(opts: dict[str, Any]) -> str | None:
    source_kind = opts["source_kind"]
    geometry_family = opts["geometry_family"]
    has_inserts = opts["has_inserts"]
    if source_kind not in {"screening_smooth_pipe", "screening_bare_impeller"}:
        return None
    if has_inserts:
        return (
            "Screening correlation (Blasius / Wichterle-Chisti) is invalid for geometry with internal inserts "
            "or baffles; run OpenFOAM CFD and switch source_kind to cfd_pipe_run or cfd_summary."
        )
    if source_kind == "screening_smooth_pipe" and geometry_family != "smooth_circular_pipe":
        return (
            f"Smooth-pipe screening correlation is restricted to smooth_circular_pipe (got {geometry_family}); "
            "use OpenFOAM CFD (cfd_pipe_run or cfd_summary)."
        )
    if source_kind == "screening_bare_impeller" and geometry_family != "bare_centrifugal_impeller":
        return (
            f"Bare-impeller screening correlation is restricted to bare_centrifugal_impeller (got {geometry_family}); "
            "use OpenFOAM CFD (cfd_pipe_run or cfd_summary)."
        )
    return None


def _cfd_pipe_geometry_error(opts: dict[str, Any]) -> str | None:
    if opts["source_kind"] != "cfd_pipe_run":
        return None
    geometry_family = opts["geometry_family"]
    has_inserts = opts["has_inserts"]
    if has_inserts or geometry_family != "smooth_circular_pipe":
        return (
            f"cfd_pipe_run (bluecad/cfd_pipe) only models developed smooth circular pipes without inserts "
            f"(got geometry_family={geometry_family!r}, has_inserts={has_inserts}); "
            "complex or insert-bearing geometries require a matching cfd_summary (Spec 477)."
        )
    return None


def _cfd_summary_geometry_error(opts: dict[str, Any], summary_record: dict[str, Any]) -> str | None:
    summary_kind = summary_record.get("summary_kind")
    geometry_family = opts["geometry_family"]
    has_inserts = opts["has_inserts"]
    if summary_kind == "mrf_impeller" and (has_inserts or geometry_family != "bare_centrifugal_impeller"):
        return (
            f"cfd_summary summary_kind='mrf_impeller' models a bare centrifugal impeller without inserts "
            f"(got geometry_family={geometry_family!r}, has_inserts={has_inserts}); "
            "select a matching geometry_family or use field_summary / trajectory_exposure."
        )
    return None


def document_validation_findings(document: dict[str, Any], workspace_id: str | None = None) -> list[dict[str, Any]]:
    """Instant non-blocking pre-run findings for ShearExposure units in a draft."""
    del workspace_id
    findings: list[dict[str, Any]] = []
    units = sorted(
        (item for item in (document.get("objects") or {}).values()
         if item.get("kind") == "unit" and item.get("type") == "ShearExposure"),
        key=lambda item: str(item.get("tag", "")),
    )
    for unit in units:
        opts = _options(unit)
        msg = _screening_validity_error(opts)
        cfd_geom_msg = _cfd_pipe_geometry_error(opts)
        if msg:
            findings.append({
                "severity": "warning",
                "code": "SHEAR_CORRELATION_OUTSIDE_VALIDITY",
                "object": unit["tag"],
                "field": "has_inserts" if opts["has_inserts"] else "geometry_family",
                "message": msg,
                "source": "jarvis",
            })
        elif cfd_geom_msg:
            findings.append({
                "severity": "warning",
                "code": "SHEAR_CFD_GEOMETRY_MISMATCH",
                "object": unit["tag"],
                "field": "has_inserts" if opts["has_inserts"] else "geometry_family",
                "message": cfd_geom_msg,
                "source": "jarvis",
            })
        elif opts["source_kind"] == "cfd_pipe_run" and (not opts["cfd_component_id"] or not opts["cfd_run_id"]):
            findings.append({
                "severity": "warning",
                "code": "SHEAR_CFD_RUN_UNSELECTED",
                "object": unit["tag"],
                "field": "cfd_run_id",
                "message": "Select a completed OpenFOAM pipe CFD run (component and run ID) for cfd_pipe_run.",
                "source": "jarvis",
            })
    return findings


def _base_settings_snapshot(unit: dict[str, Any], opts: dict[str, Any]) -> dict[str, Any]:
    snapshot: dict[str, Any] = {
        key: {"value": opts[key], "unit": None, "source": _param_source(unit, key, "default")}
        for key in (
            "source_kind",
            "geometry_family",
            "has_inserts",
            "returns_to_culture",
            "cfd_component_id",
            "cfd_run_id",
            "cfd_summary_id",
            "pump_catalog_rpm",
        )
    }
    for key, unit_str in (
        ("pipe_diameter", "m"),
        ("pipe_length", "m"),
        ("impeller_diameter", "m"),
        ("impeller_rpm", "1/s"),
        ("k_minor", "dimensionless"),
        ("fluid_density", "kg/m3"),
        ("fluid_viscosity", "Pa*s"),
        ("culture_volume", "m3"),
        ("exposure_hours", "s"),
    ):
        val = _param_si(unit, key)
        if val is not None:
            snapshot[key] = {"value": val, "unit": unit_str, "source": _param_source(unit, key, "default")}
    return snapshot


def _empty_result(
    unit: dict[str, Any],
    opts: dict[str, Any],
    *,
    status: Literal["evaluated", "refused", "missing_data", "not_evaluated"],
    ui_tone: Literal["ok", "warning", "danger", "neutral"],
    message: str,
    refusal_code: str | None = None,
    missing_fields: list[str] | None = None,
    provenance: dict[str, Any] | None = None,
    settings_snapshot: dict[str, Any] | None = None,
    caveats: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "unit_tag": unit["tag"],
        "unit_id": unit["id"],
        "status": status,
        "ui_tone": ui_tone,
        "source_kind": opts["source_kind"],
        "geometry_family": opts["geometry_family"],
        "has_inserts": opts["has_inserts"],
        "returns_to_culture": opts["returns_to_culture"],
        "culture_viability_penalty_applied": False,
        "shear_stress_pa": None,
        "shear_stress_max_pa": None,
        "dissipation_p95_m2_s3": None,
        "reynolds": None,
        "flow_m3_h": None,
        "culture_volume_m3": None,
        "exposure_hours": None,
        "passages": None,
        "phi": None,
        "phi_state": None,
        "surviving_fraction": None,
        "inactivated_fraction": None,
        "limit_check": None,
        "refusal_code": refusal_code,
        "message": message,
        "missing_fields": list(missing_fields or []),
        "provenance": dict(provenance or {}),
        "settings_snapshot": dict(settings_snapshot or _base_settings_snapshot(unit, opts)),
        "caveats": list(caveats or []),
    }


def _evaluate_cfd_pipe_run_record(
    run_record: dict[str, Any],
    *,
    cfd_component_id: str,
    cfd_run_id: str,
    q_m3_s: float | None,
    rho: float | None,
    eta: float | None,
) -> tuple[dict[str, Any] | None, str | None, str | None, list[str]]:
    """Validate and extract shear stress + provenance + caveats from a read CFD pipe run record."""
    caveats: list[str] = []
    if run_record.get("state") != "finished":
        return None, "SHEAR_CFD_RUN_INVALID", f"CFD pipe run {cfd_run_id} is {run_record.get('state')}, not finished.", caveats
    if run_record.get("kind", "pipe") != "pipe":
        return None, "SHEAR_CFD_RUN_INVALID", f"CFD run {cfd_run_id} is not a pipe run.", caveats
    measurement = run_record.get("measurement")
    if not isinstance(measurement, dict) or measurement.get("status") != "measured":
        return None, "SHEAR_CFD_RUN_INVALID", f"CFD pipe run {cfd_run_id} has no measured wall shear stress.", caveats
    wall_shear = _num(measurement.get("wall_shear_pa"))
    if wall_shear is None or wall_shear < 0:
        return None, "SHEAR_CFD_RUN_INVALID", f"CFD pipe run {cfd_run_id} wall_shear_pa is missing or invalid.", caveats
    quality = run_record.get("quality") or {}
    quality_label = quality.get("label")
    if quality_label in {"not_usable", "unchecked", None}:
        return (
            None,
            "SHEAR_CFD_RUN_INVALID",
            f"CFD pipe run {cfd_run_id} quality label is {quality_label!r} and cannot be used.",
            caveats,
        )
    if quality_label == "usable_with_warnings":
        caveats.append("SHEAR_CFD_COVERAGE_WARNING: CFD run quality is usable_with_warnings.")

    raw_contract = run_record.get("contract")
    contract: dict[str, Any] = raw_contract if isinstance(raw_contract, dict) else {}
    if contract:
        raw_inlet = contract.get("inlet")
        inlet: dict[str, Any] = raw_inlet if isinstance(raw_inlet, dict) else {}
        c_flow = _num(inlet.get("flow_rate_m3_s"))
        if c_flow is None:
            vel = _num(inlet.get("mean_velocity_m_s"))
            raw_dom = contract.get("domain")
            dom: dict[str, Any] = raw_dom if isinstance(raw_dom, dict) else {}
            diam = _num(dom.get("inner_diameter_m"))
            if vel is not None and diam is not None and diam > 0:
                c_flow = vel * math.pi * (diam**2) / 4.0
        if c_flow is not None and c_flow > 0 and q_m3_s is not None and abs(q_m3_s - c_flow) / c_flow > 0.10:
            caveats.append(
                f"SHEAR_CFD_OPERATING_POINT_MISMATCH: Process flow {q_m3_s:.4g} m3/s differs from CFD contract "
                f"{c_flow:.4g} m3/s by >10%."
            )
        raw_fluid = contract.get("fluid")
        c_fluid: dict[str, Any] = raw_fluid if isinstance(raw_fluid, dict) else {}
        c_rho = _num(c_fluid.get("density_kg_m3"))
        if c_rho is not None and c_rho > 0 and rho is not None and abs(rho - c_rho) / c_rho > 0.10:
            caveats.append(
                f"SHEAR_CFD_OPERATING_POINT_MISMATCH: Process fluid density {rho:.4g} kg/m3 differs from CFD contract "
                f"{c_rho:.4g} kg/m3 by >10%."
            )
        c_eta = _num(c_fluid.get("dynamic_viscosity_pa_s"))
        if c_eta is not None and c_eta > 0 and eta is not None and abs(eta - c_eta) / c_eta > 0.10:
            caveats.append(
                f"SHEAR_CFD_OPERATING_POINT_MISMATCH: Process fluid viscosity {eta:.4g} Pa*s differs from CFD contract "
                f"{c_eta:.4g} Pa*s by >10%."
            )
    caveats.append(
        "wall_shear_max_pa and dissipation_p95_m2_s3 are not_reported by developed-pipe CFD runs (requires Spec 477)."
    )
    provenance = {
        "source": "cfd_pipe_run",
        "cfd_component_id": cfd_component_id,
        "cfd_run_id": cfd_run_id,
        "wall_shear_method": measurement.get("wall_shear_method") or "developed_pipe_force_balance",
        "case_manifest_digest": measurement.get("case_manifest_digest"),
        "contract_digest": run_record.get("contract_digest"),
        "geometry_digest": run_record.get("geometry_digest"),
        "quality_label": quality_label,
    }
    return {
        "shear_stress_pa": float(wall_shear),
        "shear_stress_max_pa": None,
        "dissipation_p95_m2_s3": None,
        "reynolds": _num(measurement.get("reynolds")),
        "provenance": provenance,
    }, None, None, caveats


def _evaluate_core(
    unit: dict[str, Any],
    opts: dict[str, Any],
    *,
    q_m3_s: float | None,
    q_source: str | None,
    rho: float | None,
    rho_source: str | None,
    eta: float | None,
    eta_source: str | None,
    culture_volume_m3: float | None,
    volume_source: str | None,
    exposure_hours: float | None,
    exposure_source: str | None,
    shear_pin: dict[str, Any] | None,
    pin_error_code: str | None,
    pin_error_message: str | None,
    cfd_run_record: dict[str, Any] | None,
    cfd_run_error: str | None,
    cfd_summary_record: dict[str, Any] | None,
    cfd_summary_error_code: str | None,
    initial_caveats: list[str] | None = None,
) -> dict[str, Any]:
    """Pure evaluation core shared by steady evaluation and pinned dynamic manifest projection."""
    settings_snapshot = _base_settings_snapshot(unit, opts)
    if q_m3_s is not None and q_source:
        settings_snapshot["flow_m3_h"] = {"value": q_m3_s * 3600.0, "unit": "m3/h", "source": q_source}
    if rho is not None and rho_source:
        settings_snapshot["fluid_density"] = {"value": rho, "unit": "kg/m3", "source": rho_source}
    if eta is not None and eta_source:
        settings_snapshot["fluid_viscosity"] = {"value": eta, "unit": "Pa*s", "source": eta_source}
    if culture_volume_m3 is not None and volume_source:
        settings_snapshot["culture_volume"] = {"value": culture_volume_m3, "unit": "m3", "source": volume_source}
    if exposure_hours is not None and exposure_source:
        settings_snapshot["exposure_hours"] = {"value": exposure_hours * 3600.0, "unit": "s", "source": exposure_source}

    caveats = list(initial_caveats or [])
    if eta_source == "coolprop_water":
        caveats.append("Fluid dynamic viscosity approximated as pure water via CoolProp (seawater-as-water approximation).")

    validity_error = _screening_validity_error(opts)
    if validity_error is not None:
        return _empty_result(
            unit, opts,
            status="refused",
            ui_tone="danger",
            refusal_code="SHEAR_CORRELATION_OUTSIDE_VALIDITY",
            message=validity_error,
            settings_snapshot=settings_snapshot,
            caveats=caveats,
        )

    cfd_pipe_geom_error = _cfd_pipe_geometry_error(opts)
    if cfd_pipe_geom_error is not None:
        return _empty_result(
            unit, opts,
            status="refused",
            ui_tone="danger",
            refusal_code="SHEAR_CFD_GEOMETRY_MISMATCH",
            message=cfd_pipe_geom_error,
            settings_snapshot=settings_snapshot,
            caveats=caveats,
        )

    source_kind = opts["source_kind"]
    shear_stress_pa: float | None = None
    shear_stress_max_pa: float | None = None
    dissipation_p95_m2_s3: float | None = None
    reynolds: float | None = None
    shear_quantity_kind = "wall_shear_stress"
    wall_shear_observed: float | list[float] | None = None
    provenance: dict[str, Any] = {"source": source_kind}
    q_m3_h = q_m3_s * 3600.0 if q_m3_s is not None else None

    if source_kind == "cfd_pipe_run":
        cid, rid = opts["cfd_component_id"], opts["cfd_run_id"]
        if not cid or not rid:
            missing = [f for f, v in (("cfd_component_id", cid), ("cfd_run_id", rid)) if not v]
            return _empty_result(
                unit, opts,
                status="missing_data",
                ui_tone="danger",
                refusal_code="SHEAR_DATA_MISSING",
                message=f"{MISSING_DATA_MESSAGE}: missing {', '.join(missing)}",
                missing_fields=missing,
                settings_snapshot=settings_snapshot,
                caveats=caveats,
            )
        if cfd_run_error is not None or cfd_run_record is None:
            return _empty_result(
                unit, opts,
                status="refused",
                ui_tone="danger",
                refusal_code="SHEAR_CFD_RUN_INVALID",
                message=cfd_run_error or f"CFD pipe run ({cid}, {rid}) could not be read.",
                settings_snapshot=settings_snapshot,
                caveats=caveats,
            )
        extracted, err_code, err_msg, run_caveats = _evaluate_cfd_pipe_run_record(
            cfd_run_record,
            cfd_component_id=cid,
            cfd_run_id=rid,
            q_m3_s=q_m3_s,
            rho=rho,
            eta=eta,
        )
        caveats.extend(run_caveats)
        if err_code or extracted is None:
            return _empty_result(
                unit, opts,
                status="refused",
                ui_tone="danger",
                refusal_code=err_code or "SHEAR_CFD_RUN_INVALID",
                message=err_msg or "CFD pipe run is invalid.",
                settings_snapshot=settings_snapshot,
                caveats=caveats,
            )
        shear_stress_pa = extracted["shear_stress_pa"]
        shear_stress_max_pa = extracted["shear_stress_max_pa"]
        dissipation_p95_m2_s3 = extracted["dissipation_p95_m2_s3"]
        reynolds = extracted["reynolds"]
        shear_quantity_kind = "wall_shear_stress"
        wall_shear_observed = shear_stress_pa
        provenance = {**extracted["provenance"], "shear_quantity_kind": shear_quantity_kind}

    elif source_kind == "cfd_summary":
        cid, sid = opts["cfd_component_id"], opts["cfd_summary_id"]
        if cfd_summary_error_code is not None:
            return _empty_result(
                unit, opts,
                status="refused",
                ui_tone="danger",
                refusal_code=cfd_summary_error_code,
                message="CFD summary artifact failed schema or digest verification.",
                settings_snapshot=settings_snapshot,
                caveats=caveats,
            )
        if cfd_summary_record is None:
            return _empty_result(
                unit, opts,
                status="missing_data",
                ui_tone="danger",
                refusal_code="SHEAR_CFD_SUMMARY_MISSING",
                message=(
                    f"{MISSING_DATA_MESSAGE}: verified CfdShearSummaryV1 artifact is absent "
                    "(requires Spec 477 stages 2–4 or switch to cfd_pipe_run)."
                ),
                missing_fields=[f for f, v in (("cfd_component_id", cid), ("cfd_summary_id", sid)) if not v] or ["cfd_summary"],
                settings_snapshot=settings_snapshot,
                caveats=caveats,
            )
        if cfd_summary_record.get("coverage_verdict") in {"not_usable", "unchecked"}:
            return _empty_result(
                unit, opts,
                status="refused",
                ui_tone="danger",
                refusal_code="SHEAR_CFD_SUMMARY_INVALID",
                message=f"CFD summary coverage_verdict is {cfd_summary_record.get('coverage_verdict')!r} and cannot be used.",
                settings_snapshot=settings_snapshot,
                caveats=caveats,
            )
        summary_geom_err = _cfd_summary_geometry_error(opts, cfd_summary_record)
        if summary_geom_err is not None:
            return _empty_result(
                unit, opts,
                status="refused",
                ui_tone="danger",
                refusal_code="SHEAR_CFD_GEOMETRY_MISMATCH",
                message=summary_geom_err,
                settings_snapshot=settings_snapshot,
                caveats=caveats,
            )
        if cfd_summary_record.get("coverage_verdict") == "usable_with_warnings":
            caveats.append("SHEAR_CFD_COVERAGE_WARNING: CFD summary coverage_verdict is usable_with_warnings.")
        shear_stress_pa = float(cfd_summary_record["representative_shear_pa"])
        wall_shear_mean = _num(cfd_summary_record.get("wall_shear_mean_pa"))
        shear_stress_max_pa = _num(cfd_summary_record.get("wall_shear_max_pa"))
        dissipation_p95_m2_s3 = _num(cfd_summary_record.get("dissipation_p95_m2_s3"))
        summary_kind = str(cfd_summary_record.get("summary_kind") or "")
        wall_values = [val for val in (wall_shear_mean, shear_stress_max_pa) if val is not None]
        if wall_values:
            shear_quantity_kind = "wall_shear_stress"
            wall_shear_observed = wall_values
        else:
            wall_shear_observed = None
            if summary_kind == "mrf_impeller":
                shear_quantity_kind = "impeller_tip_shear"
            elif summary_kind == "trajectory_exposure":
                shear_quantity_kind = "trajectory_passage_shear"
            else:
                shear_quantity_kind = "field_representative_shear"
        provenance = {
            "source": "cfd_summary",
            "summary_kind": summary_kind,
            "shear_quantity_kind": shear_quantity_kind,
            "component_id": cfd_summary_record.get("component_id"),
            "run_id": cfd_summary_record.get("run_id"),
            "geometry_digest": cfd_summary_record.get("geometry_digest"),
            "solver_id": cfd_summary_record.get("solver_id"),
            "summary_digest": cfd_summary_record.get("summary_digest"),
            "coverage_verdict": cfd_summary_record.get("coverage_verdict"),
            "unmodeled_effects": list(cfd_summary_record.get("unmodeled_effects") or []),
        }

    elif source_kind == "screening_smooth_pipe":
        diameter_m = _param_si(unit, "pipe_diameter")
        length_m = _param_si(unit, "pipe_length")
        if length_m is None:
            length_m = 1.0
        missing_inputs = [
            name
            for name, val in (
                ("flow_m3_h", q_m3_h),
                ("pipe_diameter", diameter_m),
                ("fluid_density", rho),
                ("fluid_viscosity", eta),
            )
            if val is None or val <= 0
        ]
        if missing_inputs:
            return _empty_result(
                unit, opts,
                status="missing_data",
                ui_tone="danger",
                refusal_code="SHEAR_DATA_MISSING",
                message=f"{MISSING_DATA_MESSAGE}: missing {', '.join(missing_inputs)}",
                missing_fields=missing_inputs,
                settings_snapshot=settings_snapshot,
                caveats=caveats,
            )
        try:
            pipe = cps.pipe_wall_shear(
                q_m3_h=float(q_m3_h),  # type: ignore[arg-type]
                diameter_m=float(diameter_m),  # type: ignore[arg-type]
                rho_kg_m3=float(rho),  # type: ignore[arg-type]
                eta_pa_s=float(eta),  # type: ignore[arg-type]
                length_m=float(length_m),
            )
        except cps.PumpShearRefused as exc:
            return _empty_result(
                unit, opts,
                status="refused",
                ui_tone="danger",
                refusal_code="SHEAR_CORRELATION_OUTSIDE_VALIDITY",
                message=f"{exc}; run OpenFOAM CFD (cfd_pipe_run or cfd_summary).",
                settings_snapshot=settings_snapshot,
                caveats=caveats,
            )
        shear_stress_pa = pipe.wall_shear_s04_pa
        reynolds = pipe.reynolds
        shear_quantity_kind = "wall_shear_stress"
        wall_shear_observed = shear_stress_pa
        provenance = {
            "source": "screening_smooth_pipe",
            "shear_quantity_kind": shear_quantity_kind,
            "correlation": "Blasius S04 (Michels et al. 2016)",
            "velocity_m_s": pipe.velocity_m_s,
            "straight_pressure_drop_s04_pa": pipe.straight_pressure_drop_s04_pa,
        }

    elif source_kind == "screening_bare_impeller":
        impeller_diameter = _param_si(unit, "impeller_diameter")
        catalog_rpm_key = opts["pump_catalog_rpm"]
        if catalog_rpm_key in _CATALOG_RPM_MAP:
            tube_diameter = _param_si(unit, "pipe_diameter")
            tube_length = _param_si(unit, "pipe_length")
            if tube_length is None:
                tube_length = 1.0
            k_minor = _param_si(unit, "k_minor")
            if k_minor is None:
                k_minor = 0.0
            missing_inputs = [
                name
                for name, val in (
                    ("flow_m3_h", q_m3_h),
                    ("pipe_diameter", tube_diameter),
                    ("impeller_diameter", impeller_diameter),
                    ("fluid_density", rho),
                    ("fluid_viscosity", eta),
                )
                if val is None or val <= 0
            ]
            if missing_inputs:
                return _empty_result(
                    unit, opts,
                    status="missing_data",
                    ui_tone="danger",
                    refusal_code="SHEAR_DATA_MISSING",
                    message=f"{MISSING_DATA_MESSAGE}: missing {', '.join(missing_inputs)}",
                    missing_fields=missing_inputs,
                    settings_snapshot=settings_snapshot,
                    caveats=caveats,
                )
            catalog = cps.CATALOG_BY_RPM[_CATALOG_RPM_MAP[catalog_rpm_key]]
            try:
                op = cps.solve_operating_point(
                    catalog,
                    q_m3_h=float(q_m3_h),  # type: ignore[arg-type]
                    tube_diameter_m=float(tube_diameter),  # type: ignore[arg-type]
                    tube_length_m=float(tube_length),
                    impeller_diameter_m=float(impeller_diameter),  # type: ignore[arg-type]
                    rho_kg_m3=float(rho),  # type: ignore[arg-type]
                    eta_pa_s=float(eta),  # type: ignore[arg-type]
                    k_minor=float(k_minor),
                )
            except cps.PumpShearRefused as exc:
                return _empty_result(
                    unit, opts,
                    status="refused",
                    ui_tone="danger",
                    refusal_code="SHEAR_CORRELATION_OUTSIDE_VALIDITY",
                    message=f"{exc}; run OpenFOAM CFD (cfd_pipe_run or cfd_summary).",
                    settings_snapshot=settings_snapshot,
                    caveats=caveats,
                )
            shear_stress_pa = op.impeller_tip_shear_pa
            reynolds = op.impeller_reynolds
            shear_quantity_kind = "impeller_tip_shear"
            wall_shear_observed = None
            provenance = {
                "source": "screening_bare_impeller",
                "shear_quantity_kind": shear_quantity_kind,
                "correlation": "Wichterle-Chisti + ARBO affinity operating point",
                "pump_catalog_rpm": catalog_rpm_key,
                "solved_rpm": op.rpm,
                "system_head_m": op.system_head_m,
                "shaft_power_w": op.shaft_power_w,
            }
        else:
            n_rev_s = _param_si(unit, "impeller_rpm")
            missing_inputs = [
                name
                for name, val in (
                    ("impeller_diameter", impeller_diameter),
                    ("impeller_rpm", n_rev_s),
                    ("fluid_density", rho),
                    ("fluid_viscosity", eta),
                )
                if val is None or val <= 0
            ]
            if missing_inputs:
                return _empty_result(
                    unit, opts,
                    status="missing_data",
                    ui_tone="danger",
                    refusal_code="SHEAR_DATA_MISSING",
                    message=f"{MISSING_DATA_MESSAGE}: missing {', '.join(missing_inputs)}",
                    missing_fields=missing_inputs,
                    settings_snapshot=settings_snapshot,
                    caveats=caveats,
                )
            try:
                imp = cps.impeller_tip_shear(
                    n_rev_s=float(n_rev_s),  # type: ignore[arg-type]
                    impeller_diameter_m=float(impeller_diameter),  # type: ignore[arg-type]
                    rho_kg_m3=float(rho),  # type: ignore[arg-type]
                    eta_pa_s=float(eta),  # type: ignore[arg-type]
                )
            except cps.PumpShearRefused as exc:
                return _empty_result(
                    unit, opts,
                    status="refused",
                    ui_tone="danger",
                    refusal_code="SHEAR_CORRELATION_OUTSIDE_VALIDITY",
                    message=f"{exc}; run OpenFOAM CFD (cfd_pipe_run or cfd_summary).",
                    settings_snapshot=settings_snapshot,
                    caveats=caveats,
                )
            shear_stress_pa = imp.tip_shear_pa
            reynolds = imp.reynolds_local
            shear_quantity_kind = "impeller_tip_shear"
            wall_shear_observed = None
            provenance = {
                "source": "screening_bare_impeller",
                "shear_quantity_kind": shear_quantity_kind,
                "correlation": "Wichterle-Chisti (1996) / Chisti (2010)",
                "rpm": imp.rpm,
                "n_rev_s": imp.n_rev_s,
            }
    else:
        return _empty_result(
            unit, opts,
            status="refused",
            ui_tone="danger",
            refusal_code="SHEAR_SOURCE_UNSUPPORTED",
            message=f"Unsupported shear source_kind {source_kind!r}.",
            settings_snapshot=settings_snapshot,
            caveats=caveats,
        )

    # Check organism card pin errors after shear stress or before survival
    if pin_error_code is not None:
        return {
            **_empty_result(
                unit, opts,
                status="refused",
                ui_tone="danger",
                refusal_code=pin_error_code,
                message=pin_error_message or "Organism card pin could not be resolved.",
                provenance=provenance,
                settings_snapshot=settings_snapshot,
                caveats=caveats,
            ),
            "shear_stress_pa": shear_stress_pa,
            "shear_stress_max_pa": shear_stress_max_pa,
            "dissipation_p95_m2_s3": dissipation_p95_m2_s3,
            "reynolds": reynolds,
            "flow_m3_h": q_m3_h,
            "culture_volume_m3": culture_volume_m3,
            "exposure_hours": exposure_hours,
        }

    wall_limit = (shear_pin or {}).get("wall_shear_stress_limit")
    phi_info = (shear_pin or {}).get("phi")
    phi_val = _num((phi_info or {}).get("value")) if isinstance(phi_info, dict) else None
    phi_state = str(phi_info.get("state")) if isinstance(phi_info, dict) and phi_info.get("state") else None
    if isinstance(shear_pin, dict) and isinstance(shear_pin.get("card"), dict):
        card = shear_pin["card"]
        pset = shear_pin.get("set") or {}
        provenance["model_card"] = {
            "card_id": card.get("id"),
            "card_name": card.get("name"),
            "card_revision": card.get("revision"),
            "card_digest": card.get("digest"),
            "parameter_set_id": pset.get("id"),
            "parameter_set_revision": pset.get("revision"),
            "parameter_set_digest": pset.get("digest"),
        }

    if wall_shear_observed is not None:
        limit_check = evaluate_quantity_limit(
            "wall_shear_stress",
            wall_limit,
            wall_shear_observed,
            scope="organism_card",
            object_id=unit["id"],
            object_tag=unit["tag"],
        )
    else:
        non_wall_reason = (
            "Source measures impeller tip shear, not wall_shear_stress; wall_shear_stress limit not evaluated"
            if shear_quantity_kind == "impeller_tip_shear"
            else "Source measures trajectory passage shear, not wall_shear_stress; wall_shear_stress limit not evaluated"
            if shear_quantity_kind == "trajectory_passage_shear"
            else "Source does not report wall_shear_stress; wall_shear_stress limit not evaluated"
        )
        limit_check = evaluate_quantity_limit(
            "wall_shear_stress",
            wall_limit,
            None,
            scope="organism_card",
            object_id=unit["id"],
            object_tag=unit["tag"],
            reason=non_wall_reason,
        )

    missing_fields: list[str] = []
    if shear_pin is None:
        missing_fields.append("model_card")
    if wall_limit is None:
        missing_fields.append("wall_shear_stress_limit")
    if phi_val is None:
        missing_fields.append("shear_damage_fraction_per_passage")
    if q_m3_h is None or q_m3_h <= 0:
        missing_fields.append("flow_m3_h")
    if culture_volume_m3 is None or culture_volume_m3 <= 0:
        missing_fields.append("culture_volume")
    if exposure_hours is None or exposure_hours < 0:
        missing_fields.append("exposure_hours")

    if missing_fields:
        if limit_check["verdict"] == "within":
            limit_check = evaluate_quantity_limit(
                "wall_shear_stress",
                wall_limit,
                None,
                scope="organism_card",
                object_id=unit["id"],
                object_tag=unit["tag"],
                reason=(
                    "Pass verdict withheld while required shear damage data is missing ("
                    + ", ".join(missing_fields)
                    + ")"
                ),
            )
        return {
            **_empty_result(
                unit, opts,
                status="missing_data",
                ui_tone="danger",
                refusal_code="SHEAR_DATA_MISSING",
                message=f"{MISSING_DATA_MESSAGE}: missing {', '.join(missing_fields)}",
                missing_fields=missing_fields,
                provenance=provenance,
                settings_snapshot=settings_snapshot,
                caveats=caveats,
            ),
            "shear_stress_pa": shear_stress_pa,
            "shear_stress_max_pa": shear_stress_max_pa,
            "dissipation_p95_m2_s3": dissipation_p95_m2_s3,
            "reynolds": reynolds,
            "flow_m3_h": q_m3_h,
            "culture_volume_m3": culture_volume_m3,
            "exposure_hours": exposure_hours,
            "phi": phi_val,
            "phi_state": phi_state,
            "limit_check": limit_check,
        }

    try:
        survival = cps.passage_survival(
            q_m3_h=float(q_m3_h),  # type: ignore[arg-type]
            volume_m3=float(culture_volume_m3),  # type: ignore[arg-type]
            exposure_hours=float(exposure_hours),  # type: ignore[arg-type]
            damage_fraction_per_passage=float(phi_val),  # type: ignore[arg-type]
        )
    except cps.PumpShearRefused as exc:
        return {
            **_empty_result(
                unit, opts,
                status="refused",
                ui_tone="danger",
                refusal_code="SHEAR_DATA_INVALID",
                message=str(exc),
                provenance=provenance,
                settings_snapshot=settings_snapshot,
                caveats=caveats,
            ),
            "shear_stress_pa": shear_stress_pa,
            "shear_stress_max_pa": shear_stress_max_pa,
            "dissipation_p95_m2_s3": dissipation_p95_m2_s3,
            "reynolds": reynolds,
            "flow_m3_h": q_m3_h,
            "culture_volume_m3": culture_volume_m3,
            "exposure_hours": exposure_hours,
            "phi": phi_val,
            "phi_state": phi_state,
            "limit_check": limit_check,
        }

    returns_to_culture = opts["returns_to_culture"]
    penalty_applied = bool(returns_to_culture)
    ui_tone: Literal["ok", "warning", "danger", "neutral"] = (
        "warning" if limit_check["verdict"] == "exceeded" else "ok"
    )
    msg = (
        f"Evaluated shear stress {shear_stress_pa:.4g} Pa over {survival.passages:.4g} passages "
        f"(survival {survival.surviving_fraction:.4g})."
        if penalty_applied
        else f"Harvest/non-return path: shear stress {shear_stress_pa:.4g} Pa reported without culture viability penalty."
    )
    return {
        "unit_tag": unit["tag"],
        "unit_id": unit["id"],
        "status": "evaluated",
        "ui_tone": ui_tone,
        "source_kind": source_kind,
        "geometry_family": opts["geometry_family"],
        "has_inserts": opts["has_inserts"],
        "returns_to_culture": returns_to_culture,
        "culture_viability_penalty_applied": penalty_applied,
        "shear_stress_pa": shear_stress_pa,
        "shear_stress_max_pa": shear_stress_max_pa,
        "dissipation_p95_m2_s3": dissipation_p95_m2_s3,
        "reynolds": reynolds,
        "flow_m3_h": q_m3_h,
        "culture_volume_m3": culture_volume_m3,
        "exposure_hours": exposure_hours,
        "passages": survival.passages,
        "phi": phi_val,
        "phi_state": phi_state,
        "surviving_fraction": survival.surviving_fraction,
        "inactivated_fraction": survival.inactivated_fraction,
        "limit_check": limit_check,
        "refusal_code": None,
        "message": msg,
        "missing_fields": [],
        "provenance": provenance,
        "settings_snapshot": settings_snapshot,
        "caveats": caveats,
    }


def _resolve_shear_pin_and_cfd(
    unit: dict[str, Any],
    document: dict[str, Any],
    workspace_id: str | None,
) -> tuple[dict[str, Any] | None, str | None, str | None, dict[str, Any] | None, str | None, dict[str, Any] | None, str | None]:
    opts = _options(unit)
    pin, _pin_src, pin_err = _resolve_unit_model_pin(document, unit)
    pin_error_code: str | None = pin_err
    pin_error_message: str | None = (
        "Multiple distinct biological model cards are connected to this ShearExposure unit; pin one explicitly."
        if pin_err == "SHEAR_CARD_AMBIGUOUS"
        else None
    )
    shear_pin: dict[str, Any] | None = None
    if pin is not None and pin_error_code is None:
        if workspace_id is None:
            pin_error_code = "PBR_MODEL_CARD_UNAVAILABLE"
            pin_error_message = "Workspace is unavailable to resolve pinned biological model card."
        else:
            try:
                shear_pin = bio_models.resolve_shear_parameters(
                    workspace_id,
                    str(pin["card_id"]),
                    str(pin["card_revision"]),
                    str(pin["card_digest"]),
                )
            except bio_models.BioModelError as exc:
                pin_error_code = exc.code
                pin_error_message = str(exc)

    cfd_run_record: dict[str, Any] | None = None
    cfd_run_error: str | None = None
    if opts["source_kind"] == "cfd_pipe_run" and opts["cfd_component_id"] and opts["cfd_run_id"]:
        if workspace_id is None:
            cfd_run_error = "Workspace is unavailable to read CFD run."
        else:
            try:
                cfd_run_record = case_runs.read_run(
                    workspace_id, str(opts["cfd_component_id"]), str(opts["cfd_run_id"])
                )
            except case_runs.CaseRunError as exc:
                cfd_run_error = exc.message

    cfd_summary_record: dict[str, Any] | None = None
    cfd_summary_error_code: str | None = None
    if opts["source_kind"] == "cfd_summary" and opts["cfd_component_id"] and opts["cfd_summary_id"]:
        if workspace_id is not None:
            cfd_summary_record, cfd_summary_error_code = load_cfd_summary(
                workspace_id, str(opts["cfd_component_id"]), str(opts["cfd_summary_id"])
            )

    return (
        shear_pin,
        pin_error_code,
        pin_error_message,
        cfd_run_record,
        cfd_run_error,
        cfd_summary_record,
        cfd_summary_error_code,
    )


def evaluate_steady(
    unit: dict[str, Any],
    inlet: dict[str, Any],
    *,
    document: dict[str, Any] | None,
    workspace_id: str | None,
) -> dict[str, Any]:
    """Evaluate a ShearExposure unit against a solved steady inlet stream."""
    opts = _options(unit)
    doc = document or {"objects": {unit["id"]: unit}}

    rho = _param_si(unit, "fluid_density")
    rho_source = _param_source(unit, "fluid_density", "user") if rho is not None else None
    if rho is None:
        inlet_rho = _num(inlet.get("density_kg_m3"))
        if inlet_rho is not None and inlet_rho > 0:
            rho = inlet_rho
            rho_source = "inlet_stream"

    q_m3_s = _param_si(unit, "flow_rate")
    q_source = _param_source(unit, "flow_rate", "user") if q_m3_s is not None and q_m3_s > 0 else None
    if q_m3_s is not None and q_m3_s <= 0:
        q_m3_s = None
        q_source = None
    if q_m3_s is None:
        inlet_q = _num(inlet.get("volumetric_flow_m3_s"))
        if inlet_q is not None and inlet_q > 0:
            q_m3_s = inlet_q
            q_source = "inlet_stream"
        else:
            mass_flow = _num(inlet.get("mass_flow_kg_s"))
            if mass_flow is not None and mass_flow > 0 and rho is not None and rho > 0:
                q_m3_s = mass_flow / rho
                q_source = "inlet_stream"

    eta = _param_si(unit, "fluid_viscosity")
    eta_source = _param_source(unit, "fluid_viscosity", "user") if eta is not None else None
    if eta is None:
        temp_k = _num(inlet.get("temperature_K"))
        press_pa = _num(inlet.get("pressure_Pa")) or 101325.0
        if temp_k is not None and temp_k > 0:
            eta = coolprop_water_viscosity(temp_k, press_pa)
            if eta is not None:
                eta_source = "coolprop_water"

    culture_volume_m3, volume_source = resolve_coupled_culture_volume(doc, unit)
    exp_s = _param_si(unit, "exposure_hours")
    exposure_hours = exp_s / 3600.0 if exp_s is not None else None
    exposure_source = _param_source(unit, "exposure_hours", "user") if exposure_hours is not None else None

    (
        shear_pin,
        pin_error_code,
        pin_error_message,
        cfd_run_record,
        cfd_run_error,
        cfd_summary_record,
        cfd_summary_error_code,
    ) = _resolve_shear_pin_and_cfd(unit, doc, workspace_id)

    return _evaluate_core(
        unit,
        opts,
        q_m3_s=q_m3_s,
        q_source=q_source,
        rho=rho,
        rho_source=rho_source,
        eta=eta,
        eta_source=eta_source,
        culture_volume_m3=culture_volume_m3,
        volume_source=volume_source,
        exposure_hours=exposure_hours,
        exposure_source=exposure_source,
        shear_pin=shear_pin,
        pin_error_code=pin_error_code,
        pin_error_message=pin_error_message,
        cfd_run_record=cfd_run_record,
        cfd_run_error=cfd_run_error,
        cfd_summary_record=cfd_summary_record,
        cfd_summary_error_code=cfd_summary_error_code,
    )


def build_dynamic_pin(
    unit: dict[str, Any],
    document: dict[str, Any],
    *,
    workspace_id: str,
    topology: dict[str, Any],
    scenario: dict[str, Any],
    units: list[dict[str, Any]],
    resolved_profiles: list[dict[str, Any]],
    start_epoch: float,
    end_epoch: float,
) -> dict[str, Any]:
    """Freeze all ShearExposure dependencies at dynamic prepare() time for immutable run reads."""
    inlet_stream = next(
        (
            stream
            for stream in topology.get("streams", [])
            if (stream.get("target") or {}).get("unit") == unit["id"]
        ),
        None,
    )
    inlet_stream_id = inlet_stream["id"] if inlet_stream else None

    rho = _param_si(unit, "fluid_density")
    rho_source = _param_source(unit, "fluid_density", "user") if rho is not None else None
    if rho is None:
        scen_rho = _num(scenario.get("water_density_kg_m3"))
        if scen_rho is not None and scen_rho > 0:
            rho = scen_rho
            rho_source = "scenario"

    eta = _param_si(unit, "fluid_viscosity")
    eta_source = _param_source(unit, "fluid_viscosity", "user") if eta is not None else None
    if eta is None:
        temp_k: float | None = None
        if resolved_profiles:
            primary = resolved_profiles[0]
            temp_name = primary.get("temp_name")
            if temp_name and temp_name != "unit_mean":
                channels = (primary.get("profile") or {}).get("channels") or {}
                times = primary.get("times") or []
                vals = [
                    float(v)
                    for t, v in zip(times, channels.get(temp_name, []), strict=False)
                    if start_epoch <= t <= end_epoch and isinstance(v, (int, float)) and math.isfinite(v)
                ]
                if vals:
                    temp_k = sum(vals) / len(vals)
        if temp_k is None:
            connected = _connected_unit_ids(document, unit["id"])
            temps = [
                _num(u["params"].get("temperature_mean") or u["params"].get("temperature"))
                for u in units
                if u["unit"]["id"] in connected
            ]
            valid_temps = [t for t in temps if t is not None and t > 0]
            if valid_temps:
                temp_k = sum(valid_temps) / len(valid_temps)
        if temp_k is None and inlet_stream_id:
            feed = (topology.get("feeds") or {}).get(inlet_stream_id)
            if isinstance(feed, dict):
                temp_k = _num(feed.get("T"))
        if temp_k is not None and temp_k > 0:
            eta = coolprop_water_viscosity(temp_k, 101325.0)
            if eta is not None:
                eta_source = "coolprop_water"

    culture_loops = _dynamic_loops_preview(topology, units)
    culture_volume_m3, volume_source = resolve_coupled_culture_volume(document, unit, culture_loops=culture_loops)

    (
        shear_pin,
        pin_error_code,
        pin_error_message,
        cfd_run_record,
        cfd_run_error,
        cfd_summary_record,
        cfd_summary_error_code,
    ) = _resolve_shear_pin_and_cfd(unit, document, workspace_id)

    duration_s = max(0.0, float(end_epoch) - float(start_epoch))
    topology_flow_m3_s = _num((topology.get("flows") or {}).get(inlet_stream_id)) if inlet_stream_id else None

    return {
        "unit": unit,
        "inlet_stream_id": inlet_stream_id,
        "topology_flow_m3_s": topology_flow_m3_s,
        "duration_s": duration_s,
        "start_epoch": float(start_epoch),
        "end_epoch": float(end_epoch),
        "rho": rho,
        "rho_source": rho_source,
        "eta": eta,
        "eta_source": eta_source,
        "culture_volume_m3": culture_volume_m3,
        "volume_source": volume_source,
        "exposure_hours": duration_s / 3600.0,
        "exposure_source": "scenario",
        "shear_pin": shear_pin,
        "pin_error_code": pin_error_code,
        "pin_error_message": pin_error_message,
        "cfd_run_record": cfd_run_record,
        "cfd_run_error": cfd_run_error,
        "cfd_summary_record": cfd_summary_record,
        "cfd_summary_error_code": cfd_summary_error_code,
    }


def _dynamic_loops_preview(topology: dict[str, Any], units: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from app.modules.process_stack import dynamic_engine

    return dynamic_engine._culture_loops(topology, units, topology.get("flows") or {})


def evaluate_pinned_dynamic(
    pin: dict[str, Any],
    *,
    flow_log: list[dict[str, Any]] | None,
    topology_flows: dict[str, float] | None,
    duration_s: float,
) -> dict[str, Any]:
    """Evaluate a ShearExposure unit strictly from pinned manifest data (legacy input fallback only)."""
    unit = pin["unit"]
    opts = _options(unit)
    inlet_stream_id = pin.get("inlet_stream_id")
    pinned_duration = _num(pin.get("duration_s"))
    effective_duration_s = pinned_duration if pinned_duration is not None and pinned_duration >= 0 else duration_s
    exposure_hours = _num(pin.get("exposure_hours"))
    if exposure_hours is None:
        exposure_hours = max(0.0, effective_duration_s / 3600.0)

    # Compute time-averaged Q over flow_log intervals if flow_log is available, else pinned manifest flow.
    q_m3_s: float | None = None
    q_source: str | None = None
    if inlet_stream_id and flow_log:
        entries = sorted(
            (e for e in flow_log if isinstance(e, dict) and isinstance(e.get("flows"), dict)),
            key=lambda e: float(e.get("time_s", 0.0)),
        )
        if entries:
            total_dt = 0.0
            total_vol = 0.0
            for idx, entry in enumerate(entries):
                t0 = float(entry.get("time_s", 0.0))
                t1 = (
                    float(entries[idx + 1].get("time_s", effective_duration_s))
                    if idx + 1 < len(entries)
                    else effective_duration_s
                )
                dt = max(0.0, t1 - t0)
                q_val = _num(entry["flows"].get(inlet_stream_id))
                if q_val is not None and dt > 0:
                    total_vol += q_val * dt
                    total_dt += dt
            if total_dt > 0:
                q_m3_s = total_vol / total_dt
                q_source = "flow_log"
            else:
                q_m3_s = _num(entries[-1]["flows"].get(inlet_stream_id))
                if q_m3_s is not None:
                    q_source = "flow_log"
    if q_m3_s is None and "topology_flow_m3_s" in pin:
        q_m3_s = _num(pin.get("topology_flow_m3_s"))
        if q_m3_s is not None:
            q_source = "manifest_topology"
    elif q_m3_s is None and inlet_stream_id and topology_flows:
        q_m3_s = _num(topology_flows.get(inlet_stream_id))
        if q_m3_s is not None:
            q_source = "topology_flows"
    if q_m3_s is None:
        explicit_q = _param_si(unit, "flow_rate")
        if explicit_q is not None and explicit_q > 0:
            q_m3_s = explicit_q
            q_source = _param_source(unit, "flow_rate", "user")

    return _evaluate_core(
        unit,
        opts,
        q_m3_s=q_m3_s,
        q_source=q_source,
        rho=pin.get("rho"),
        rho_source=pin.get("rho_source"),
        eta=pin.get("eta"),
        eta_source=pin.get("eta_source"),
        culture_volume_m3=pin.get("culture_volume_m3"),
        volume_source=pin.get("volume_source"),
        exposure_hours=exposure_hours,
        exposure_source=pin.get("exposure_source") or "scenario",
        shear_pin=pin.get("shear_pin"),
        pin_error_code=pin.get("pin_error_code"),
        pin_error_message=pin.get("pin_error_message"),
        cfd_run_record=pin.get("cfd_run_record"),
        cfd_run_error=pin.get("cfd_run_error"),
        cfd_summary_record=pin.get("cfd_summary_record"),
        cfd_summary_error_code=pin.get("cfd_summary_error_code"),
    )


def fingerprint_pin(document: dict[str, Any], unit: dict[str, Any], workspace_id: str | None) -> dict[str, Any]:
    """Pinned digest summary for mixed.fingerprint staleness detection."""
    opts = _options(unit)
    (
        shear_pin,
        pin_error_code,
        _pin_err_msg,
        cfd_run_record,
        cfd_run_error,
        cfd_summary_record,
        cfd_summary_error_code,
    ) = _resolve_shear_pin_and_cfd(unit, document, workspace_id)
    return {
        "options": opts,
        "params": unit.get("params") or {},
        "card_digest": (shear_pin or {}).get("card", {}).get("digest"),
        "set_digest": (shear_pin or {}).get("set", {}).get("digest"),
        "pin_error_code": pin_error_code,
        "cfd_run_contract_digest": (cfd_run_record or {}).get("contract_digest"),
        "cfd_run_state": (cfd_run_record or {}).get("state"),
        "cfd_run_wall_shear": ((cfd_run_record or {}).get("measurement") or {}).get("wall_shear_pa"),
        "cfd_run_error": cfd_run_error,
        "cfd_summary_digest": (cfd_summary_record or {}).get("summary_digest"),
        "cfd_summary_error": cfd_summary_error_code,
    }


def reported_quantities(shear_result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Build UnitView reported quantities map from a ShearExposureResultRead."""
    reported: dict[str, dict[str, Any]] = {}
    for key, rkey, unit_str in (
        ("shear_stress_pa", "wall_shear_stress_pa", "Pa"),
        ("reynolds", "reynolds_number", "1"),
        ("passages", "passages", "1"),
        ("surviving_fraction", "surviving_fraction", "1"),
        ("inactivated_fraction", "inactivated_fraction", "1"),
    ):
        val = _num(shear_result.get(key))
        if val is not None:
            reported[rkey] = {"value": val, "units": unit_str}
    return reported
