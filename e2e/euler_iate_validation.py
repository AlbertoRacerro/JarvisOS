"""Spec 507 Criteria 2, 3, and 4 validation driver on real installed OpenFOAM v2412.

Drives the product chain in-process on a fresh temporary ``JARVISOS_DATA_ROOT``:
- Preflight: verifies empty-sources encoding (`sources ();` vs zero-coeff fallback),
  Criterion 2 column sizing / cell budget / transit time, and brief RAS Deen check.
- Criterion 2: source-off dilatation limit check (`d_out/d_in` vs `(rho_in/rho_out)^(1/6)`
  and `(1/3)` and `1.0`, 0.4% band, refinement GCI).
- Criterion 3: Deen et al. (2001) bubble column with IATE and tutorial coefficients; if it
  fails, one sources-off run as a diagnosis that cannot pass the criterion.
- Criterion 4: Prades-Mateu et al. (2025) square column at 40 and 100 L/min (0 mg/L),
  inlet fitting at 0.20 m, 0.70 m prediction, base + fine meshes, control runs,
  open-assumption sensitivity runs, and a shown, non-deciding vanLeer comparison.

    PYTHONPATH=backend backend/.venv/bin/python e2e/euler_iate_validation.py <evidence-dir> \\
        --registry <operator registry yaml> [--suite all|preflight|c2|c3|c4] [--processors 1]

An interrupted Criterion 4 suite is continued into a new evidence directory with
``--suite c4 --resume-from <earlier evidence dir>`` (``--resume-data-root <dir>`` if that evidence does not record its
data root). A recorded run is reused only when its candidate, mesh setup and run setup digests equal the current ones,
so pass the same ``--timeout-s``, ``--processors``, ``--log-mb`` and ``--disk-mb``, and when its recorded digest of the
CFD code and tool registry also matches: commits that leave those files unchanged keep it reusable.
"""

from __future__ import annotations

import argparse
import contextlib
import contextvars
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "e2e"))

from euler_deen_validation import (
    CLOSURES,
    MEMORY_LIMIT_MB,
    MIB,
    build_candidate,
    check_host_memory,
    check_wall_time_domain,
    temperature_telemetry_clean,
)

LOG_LIMIT_MB = 64
DISK_LIMIT_MB = 8192
MAX_DIAG_TEXT_LEN = 300
MAX_DIAG_LIST_ITEMS = 16
MAX_OBS_LIST_ITEMS = 32
MIN_SOLVER_WALL_SECONDS = 10.0

_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_TOKEN_PREFIX_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{8,}|gh[pous]_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|AKIA[0-9A-Z]{16})"
)
_SECRET_ASSIGN_RE = re.compile(
    r"(?i)\b(api[_ -]?key|apikey|access_token|refresh_token|token|password|passwd|secret(?:_key)?|"
    r"private_key|authorization|cookie)\s*([:=])\s*"
    r"(?:\"(?:[^\"\\]|\\.)*\"?|'(?:[^'\\]|\\.)*'?|[^\s,;'\"]+)"
)
_URL_CREDS_RE = re.compile(r"(?i)(https?://)([^/\s:@]+):([^/\s@]+)@")
_RAW_LOG_KEYS = frozenset({"stdout", "stderr", "raw_log", "log_text", "solver_log", "output", "env"})


def _utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _sanitize_text(value: Any, *, max_len: int = MAX_DIAG_TEXT_LEN) -> str:
    """Redact common secret patterns, collapse line breaks, and bound text length."""
    text = str(value)
    text = _BEARER_RE.sub("Bearer [redacted]", text)
    text = _TOKEN_PREFIX_RE.sub("[redacted]", text)
    text = _SECRET_ASSIGN_RE.sub(r"\1\2[redacted]", text)
    text = _URL_CREDS_RE.sub(r"\1[redacted]:[redacted]@", text)
    text = " ".join(text.split())
    if len(text) <= max_len:
        return text
    return text[: max(1, max_len - 3)] + "..."


def _sanitize_opt_str(value: Any, *, max_len: int = MAX_DIAG_TEXT_LEN) -> str | None:
    if value is None:
        return None
    text = _sanitize_text(value, max_len=max_len)
    return text or None


def _sanitize_text_list(
    items: Any,
    *,
    max_items: int = MAX_DIAG_LIST_ITEMS,
    max_len: int = MAX_DIAG_TEXT_LEN,
) -> list[str]:
    if items is None:
        return []
    if isinstance(items, str | bytes) or not isinstance(items, Sequence | set | tuple | list):
        items = [items]
    out: list[str] = []
    for item in items:
        if len(out) >= max_items:
            break
        cleaned = _sanitize_text(item, max_len=max_len)
        if cleaned:
            out.append(cleaned)
    return out


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _sanitize_json_value(
    value: Any,
    *,
    max_str: int = MAX_DIAG_TEXT_LEN,
    max_items: int = MAX_OBS_LIST_ITEMS,
) -> Any:
    """Recursively sanitize values for safe, finite, bounded JSON serialization."""
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, np.floating | np.integer):
        return _sanitize_json_value(value.item(), max_str=max_str, max_items=max_items)
    if isinstance(value, Path):
        return _sanitize_text(str(value), max_len=max_str)
    if isinstance(value, str | bytes):
        raw = value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value
        return _sanitize_text(raw, max_len=max_str)
    if isinstance(value, Mapping):
        clean: dict[str, Any] = {}
        for k, v in value.items():
            key = _sanitize_text(k, max_len=128)
            if key.lower() in _RAW_LOG_KEYS:
                continue
            clean[key] = _sanitize_json_value(v, max_str=max_str, max_items=max_items)
        return clean
    if isinstance(value, Sequence | set | tuple | list):
        items = list(value)[:max_items]
        return [_sanitize_json_value(item, max_str=max_str, max_items=max_items) for item in items]
    return _sanitize_text(value, max_len=max_str)


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    """Atomically write bounded finite JSON via same-directory temp file + fsync + replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    clean_payload = _sanitize_json_value(payload, max_items=256)
    encoded = json.dumps(clean_payload, indent=2, sort_keys=True, allow_nan=False)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise


def _sanitize_tool_runs(tool_runs: Any, *, max_items: int = MAX_DIAG_LIST_ITEMS) -> list[dict[str, Any]]:
    if not isinstance(tool_runs, Sequence) or isinstance(tool_runs, str | bytes):
        return []
    out: list[dict[str, Any]] = []
    for entry in tool_runs[:max_items]:
        if not isinstance(entry, Mapping):
            continue
        usage = entry.get("usage")
        survivors = entry.get("survivors")
        out.append({
            "tool": _sanitize_opt_str(entry.get("tool")),
            "returncode": entry.get("returncode") if isinstance(entry.get("returncode"), int) else None,
            "code": _sanitize_opt_str(entry.get("code")),
            "log": _sanitize_opt_str(entry.get("log")),
            "log_sha256": _sanitize_opt_str(entry.get("log_sha256"), max_len=128),
            "usage": _sanitize_json_value(usage) if isinstance(usage, Mapping) else None,
            "survivors": (
                _sanitize_json_value(list(survivors)[:max_items])
                if isinstance(survivors, Sequence) and not isinstance(survivors, str | bytes)
                else []
            ),
        })
    return out


def _extract_run_diagnostics(
    detail: Mapping[str, Any] | None,
    *,
    run_id: str | None = None,
    component_id: str | None = None,
    mesh_id: str | None = None,
) -> dict[str, Any]:
    """Extract safe, bounded failure reasons, observable errors, termination details, and run identifiers."""
    src = detail if isinstance(detail, Mapping) else {}
    obs = src.get("observables") if isinstance(src.get("observables"), Mapping) else {}
    state = _sanitize_opt_str(src.get("state"))
    message = _sanitize_opt_str(src.get("message"))
    reasons = _sanitize_text_list(src.get("reasons"))
    if not reasons and message and state != "finished":
        reasons = [message]
    observable_errors = _sanitize_text_list(src.get("observable_errors"))
    limit = src.get("limit")
    if isinstance(limit, Mapping):
        clean_limit: Any = _sanitize_json_value(limit)
    else:
        clean_limit = _sanitize_opt_str(limit)
    return {
        "run_identifiers": {
            "run_id": _sanitize_opt_str(src.get("run_id") or run_id),
            "component_id": _sanitize_opt_str(src.get("component_id") or component_id),
            "mesh_run_id": _sanitize_opt_str(src.get("mesh_run_id") or mesh_id),
            "setup_digest": _sanitize_opt_str(src.get("setup_digest"), max_len=128),
            "candidate_digest": _sanitize_opt_str(src.get("candidate_digest"), max_len=128),
            "mesh_setup_digest": _sanitize_opt_str(src.get("mesh_setup_digest"), max_len=128),
        },
        "failure_reasons": reasons,
        "observable_errors": observable_errors,
        "termination": {
            "state": state,
            "status": _sanitize_opt_str(src.get("status")),
            "message": message,
            "limit": clean_limit,
            "final_time": _sanitize_opt_str(src.get("final_time")),
            "final_time_s": _finite_float(obs.get("final_time_s")),
            "wall_time_s": _finite_float(_run_wall_time_s(src)),
            "started_at": _sanitize_opt_str(src.get("started_at")),
            "finished_at": _sanitize_opt_str(src.get("finished_at")),
            "user_stopped_kept": src.get("user_stopped_kept") if isinstance(src.get("user_stopped_kept"), bool) else None,
            "residual_converged": src.get("residual_converged") if isinstance(src.get("residual_converged"), bool) else None,
            "events_truncated": src.get("events_truncated") if isinstance(src.get("events_truncated"), bool) else None,
            "stale": src.get("stale") if isinstance(src.get("stale"), bool) else None,
            "stale_reasons": _sanitize_text_list(src.get("stale_reasons")),
            "tool_runs": _sanitize_tool_runs(src.get("tool_runs")),
        },
    }


class SuiteBudgetExhausted(RuntimeError):
    """Raised when the optional overall suite wall-clock time budget is exhausted."""

    def __init__(self, message: str, *, active_context: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.active_context: dict[str, Any] | None = (
            _sanitize_json_value(active_context, max_items=64)
            if isinstance(active_context, Mapping)
            else None
        )


class MeshRunTimeoutError(RuntimeError):
    """Raised when a mesh run exceeds its timeout without exhausting the suite budget."""

    def __init__(self, message: str, *, active_context: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.active_context: dict[str, Any] | None = (
            _sanitize_json_value(active_context, max_items=64)
            if isinstance(active_context, Mapping)
            else None
        )


class SuiteBudget:
    """Optional overall suite wall-clock time budget with per-call timeout ceiling."""

    def __init__(
        self,
        overall_budget_s: float | None,
        per_call_ceiling_s: float,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if overall_budget_s is not None and (not math.isfinite(overall_budget_s) or overall_budget_s <= 0):
            raise ValueError("overall_budget_s must be positive and finite")
        if not math.isfinite(per_call_ceiling_s) or per_call_ceiling_s <= 0:
            raise ValueError("per_call_ceiling_s must be positive and finite")
        self.overall_budget_s = float(overall_budget_s) if overall_budget_s is not None else None
        self.per_call_ceiling_s = float(per_call_ceiling_s)
        self.clock = time.monotonic if clock is None else clock
        self.started_at_monotonic = float(self.clock())
        self.deadline_monotonic = (
            self.started_at_monotonic + self.overall_budget_s
            if self.overall_budget_s is not None
            else None
        )
        self.exhausted_flag = False

    def elapsed_s(self) -> float:
        return max(0.0, float(self.clock()) - self.started_at_monotonic)

    def remaining_s(self) -> float | None:
        if self.deadline_monotonic is None:
            return None
        rem = max(0.0, self.deadline_monotonic - float(self.clock()))
        if rem <= 0.0:
            self.exhausted_flag = True
        return rem

    def exhausted(self) -> bool:
        rem = self.remaining_s()
        return rem is not None and rem <= 0.0

    def check(self, context: str = "suite step") -> None:
        if self.exhausted():
            raise SuiteBudgetExhausted(
                f"suite time budget ({self.overall_budget_s:g}s) exhausted before {context}"
            )

    def next_call_timeout_s(self, requested_s: float | None = None, *, context: str = "solver call") -> float:
        base = self.per_call_ceiling_s if requested_s is None else min(float(requested_s), self.per_call_ceiling_s)
        if self.deadline_monotonic is None:
            return base
        rem = self.remaining_s()
        if rem is None:
            return base
        if rem <= 0.0:
            raise SuiteBudgetExhausted(
                f"suite time budget ({self.overall_budget_s:g}s) exhausted before {context}"
            )
        return min(base, rem)

    def snapshot(self) -> dict[str, Any]:
        rem = self.remaining_s()
        return {
            "overall_budget_s": self.overall_budget_s,
            "per_call_ceiling_s": self.per_call_ceiling_s,
            "elapsed_s": round(self.elapsed_s(), 6),
            "remaining_s": round(rem, 6) if rem is not None else None,
            "exhausted": self.exhausted_flag or (rem is not None and rem <= 0.0),
        }


_ACTIVE_BUDGET: contextvars.ContextVar[SuiteBudget | None] = contextvars.ContextVar(
    "euler_iate_active_budget", default=None
)
_ACTIVE_RUN_OBSERVER: contextvars.ContextVar[Callable[[dict[str, Any]], None] | None] = contextvars.ContextVar(
    "euler_iate_active_run_observer", default=None
)


@contextlib.contextmanager
def _budget_scope(budget: SuiteBudget | None) -> Iterator[None]:
    if budget is None:
        yield
        return
    token = _ACTIVE_BUDGET.set(budget)
    try:
        yield
    finally:
        _ACTIVE_BUDGET.reset(token)


@contextlib.contextmanager
def _active_run_scope(observer: Callable[[dict[str, Any]], None] | None) -> Iterator[None]:
    if observer is None:
        yield
        return
    token = _ACTIVE_RUN_OBSERVER.set(observer)
    try:
        yield
    finally:
        _ACTIVE_RUN_OBSERVER.reset(token)


def _notify_active_run(payload: Mapping[str, Any]) -> None:
    observer = _ACTIVE_RUN_OBSERVER.get()
    if observer is not None:
        observer(_sanitize_json_value(payload, max_items=64))


def _resolve_budget(args: argparse.Namespace, budget: SuiteBudget | None = None) -> SuiteBudget:
    if budget is not None:
        return budget
    active = _ACTIVE_BUDGET.get()
    if active is not None:
        return active
    return SuiteBudget(getattr(args, "suite_budget_s", None), float(args.timeout_s))

# Prades-Mateu et al. (2025), Water 17(24):3473 (0 mg/L surfactant)
PRADES_DATA: dict[int, dict[str, float]] = {
    20: {"d32_020_mm": 2.343, "se_020": 0.032, "d32_070_mm": 2.503, "se_070": 0.054, "holdup": 0.0104},
    40: {"d32_020_mm": 2.355, "se_020": 0.033, "d32_070_mm": 2.704, "se_070": 0.067, "holdup": 0.0155},
    60: {"d32_020_mm": 2.667, "se_020": 0.074, "d32_070_mm": 2.813, "se_070": 0.059, "holdup": 0.0247},
    80: {"d32_020_mm": 2.907, "se_020": 0.062, "d32_070_mm": 2.754, "se_070": 0.085, "holdup": 0.0310},
    100: {"d32_020_mm": 3.255, "se_020": 0.095, "d32_070_mm": 3.212, "se_070": 0.086, "holdup": 0.0412},
}
PRADES_BAND_REL = 0.06
PRADES_INLET_VELOCITIES: dict[int, float] = {40: 0.03259, 100: 0.08146}
PRADES_FLOOR_GAP_M = 0.04
PRADES_SPARGER_H_M = 0.02
PRADES_SPARGER_TOP_M = PRADES_FLOOR_GAP_M + PRADES_SPARGER_H_M  # 0.06 m (2-cell base floor gap)
PRADES_COL_HEIGHT_M = PRADES_SPARGER_TOP_M + 1.00  # 1.06 m (preserves 1.00 m above sparger top)
PRADES_PLANE_020_M = PRADES_SPARGER_TOP_M + 0.20  # 0.26 m
PRADES_PLANE_070_M = PRADES_SPARGER_TOP_M + 0.70  # 0.76 m
C2_BASE_BLOCKS = [10, 10, 110]
C2_FINE_BLOCKS = [15, 15, 165]  # 1.5x in all three directions, so the GCI also covers the vertical
PRADES_SUPPORTING_FLOWS = (20, 60, 80)
PRADES_BASE_BLOCKS = [22, 22, 55]
PRADES_FINE_BLOCKS = [44, 44, 110]


def _c2_geometry(height_m: float = 2.20, sparger_h_m: float = 0.02, floor_gap_m: float = 0.02) -> dict[str, Any]:
    sx, sy, sz = 150.0, 150.0, height_m * 1000.0
    sh = sparger_h_m * 1000.0
    fg = floor_gap_m * 1000.0
    return {
        "spec_version": "bluecad_geometry_spec_v0_1",
        "name": "iate_c2_dilatation_column",
        "parts": [
            {
                "part_id": "column",
                "kind": "draft_body",
                "label": "column",
                "params": {"shape": "box", "size_x": sx, "size_y": sy, "size_z": sz},
                "frame": {"origin": [0.0, 0.0, sz / 2.0], "direction": [1.0, 0.0, 0.0]},
            },
            {
                "part_id": "sparger",
                "kind": "draft_body",
                "label": "sparger",
                "params": {"shape": "box", "size_x": 30.0, "size_y": 30.0, "size_z": sh},
                "frame": {"origin": [0.0, 0.0, fg + sh / 2.0], "direction": [1.0, 0.0, 0.0]},
            },
        ],
        "connections": [],
    }


def _prades_geometry(*, sparger_side_m: float = 0.20) -> dict[str, Any]:
    """Spec 507 Criterion 4 geometry: 0.4 x 0.4 x 1.06 m column, sparger base 0.04 m above floor (2 base cells), top at 0.06 m."""
    col_mm = 400.0
    col_h_mm = PRADES_COL_HEIGHT_M * 1000.0
    sp_mm = sparger_side_m * 1000.0
    sp_h_mm = PRADES_SPARGER_H_M * 1000.0
    sp_z_mm = PRADES_FLOOR_GAP_M * 1000.0 + sp_h_mm / 2.0
    return {
        "spec_version": "bluecad_geometry_spec_v0_1",
        "name": "prades_mateu_2025_square_column",
        "parts": [
            {
                "part_id": "column",
                "kind": "draft_body",
                "label": "column",
                "params": {"shape": "box", "size_x": col_mm, "size_y": col_mm, "size_z": col_h_mm},
                "frame": {"origin": [0.0, 0.0, col_h_mm / 2.0], "direction": [1.0, 0.0, 0.0]},
            },
            {
                "part_id": "sparger",
                "kind": "draft_body",
                "label": "sparger",
                "params": {"shape": "box", "size_x": sp_mm, "size_y": sp_mm, "size_z": sp_h_mm},
                "frame": {"origin": [0.0, 0.0, sp_z_mm], "direction": [1.0, 0.0, 0.0]},
            },
        ],
        "connections": [],
    }


def _prades_inlet_velocity(flow_l_min: float, *, inlet_alpha: float = 0.5, sparger_side_m: float = 0.20,
                           liquid_level_m: float = 0.74) -> float:
    q_normal_m3_s = (flow_l_min / 1000.0) / 60.0
    p_in = 101325.0 + 999.4 * 9.81 * liquid_level_m
    area = sparger_side_m * sparger_side_m
    return q_normal_m3_s * (286.15 / 273.15) * (101325.0 / p_in) / (area * inlet_alpha)


def _setup_and_mesh(
    *,
    data_ws: str,
    project_id: str,
    version_id: str,
    geometry: dict[str, Any],
    label: str,
    blocks: list[int],
    mesh_overrides: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str]:
    from app.modules.bluecad.cfd_pipe.mesh_limits import LIMIT_FIELDS
    from app.modules.workspaces.design_components import (
        ComponentCreate,
        GeometryAttachment,
        attach_component_geometry,
        create_design_component,
        list_design_components,
    )
    from app.modules.workspaces.design_mesh import (
        MeshSetupSet,
        component_mesh_faces,
        get_component_mesh_run,
        set_component_mesh_setup,
        start_component_mesh_run,
    )

    active_budget = _ACTIVE_BUDGET.get()
    if active_budget is not None:
        active_budget.check(f"mesh setup {label}")

    comp = create_design_component(
        project_id,
        version_id,
        ComponentCreate(name=label, parent_id=None, expected_active_version_id=version_id),
    ).model_dump()
    candidate_id = build_candidate(data_ws, geometry, label)
    comp = attach_component_geometry(
        project_id,
        version_id,
        comp["id"],
        GeometryAttachment(
            candidate_id=candidate_id,
            expected_revision=comp["revision"],
            expected_active_version_id=version_id,
        ),
    ).model_dump()
    faces = component_mesh_faces(project_id, version_id, comp["id"])
    by_part = {solid["part_id"]: solid["faces"] for solid in faces["solids"]}
    column_top = max(by_part["column"], key=lambda f: f["center"][2])
    sparger_top = max(by_part["sparger"], key=lambda f: f["center"][2])
    mapping = {
        "candidate_digest": faces["candidate_digest"],
        "enclosure_id": "column",
        "solid_id": "sparger",
        "inlet": {"name": "inlet", "faces": [sparger_top["id"]]},
        "outlet": {"name": "outlet", "faces": [column_top["id"]]},
        "enclosure_wall": {"name": "walls", "faces": sorted(f["id"] for f in by_part["column"] if f is not column_top)},
        "solid_wall": {"name": "sparger_wall", "faces": sorted(f["id"] for f in by_part["sparger"] if f is not sparger_top)},
    }
    mesh_timeout_s = (
        active_budget.next_call_timeout_s(1800.0, context=f"mesh setup {label}")
        if active_budget is not None
        else 1800.0
    )
    wall_field = LIMIT_FIELDS["wall_seconds"]
    wall_min = float(wall_field.minimum)
    wall_max = float(wall_field.maximum) if wall_field.maximum is not None else float(mesh_timeout_s)
    # Keep the native setup stable across resumes; the poll deadline still enforces
    # the remaining suite budget and requests a stop when it expires.
    nominal_mesh_wall_s = min(
        1800.0,
        active_budget.per_call_ceiling_s if active_budget is not None else 1800.0,
        active_budget.overall_budget_s if active_budget is not None and active_budget.overall_budget_s is not None else 1800.0,
    )
    admitted_wall_s = min(max(nominal_mesh_wall_s, wall_min), wall_max)
    wall_bound_clamped = float(mesh_timeout_s) < wall_min
    limits_values: dict[str, Any] = {
        "memory_bytes": MEMORY_LIMIT_MB * MIB,
        "wall_seconds": admitted_wall_s,
    }
    mesh_values: dict[str, Any] = {"blocks": blocks, **(mesh_overrides or {})}
    set_component_mesh_setup(
        project_id,
        version_id,
        comp["id"],
        MeshSetupSet.model_validate({
            "mapping": mapping,
            "settings": {"values": mesh_values, "sources": {k: "user" for k in mesh_values}},
            "limits": {"values": limits_values, "sources": {k: "user" for k in limits_values}},
            "expected_revision": comp["revision"],
            "expected_active_version_id": version_id,
        }),
    )
    if active_budget is not None:
        active_budget.check(f"mesh setup {label}")
    comp = next(item.model_dump() for item in list_design_components(project_id, version_id) if item.id == comp["id"])
    mesh_run = start_component_mesh_run(project_id, version_id, comp["id"])
    mesh_id = mesh_run["run_id"]
    mesh_settings_snapshot = _sanitize_json_value(
        {"label": label, "blocks": blocks, **(mesh_overrides or {}), "limits": limits_values},
        max_items=64,
    )
    _notify_active_run({
        "kind": "mesh",
        "active": True,
        "state": _sanitize_opt_str(mesh_run.get("state")) or "queued",
        "identifiers": {
            "run_id": _sanitize_opt_str(mesh_id),
            "component_id": _sanitize_opt_str(comp.get("id")),
            "mesh_run_id": _sanitize_opt_str(mesh_id),
            "setup_digest": _sanitize_opt_str(mesh_run.get("setup_digest"), max_len=128),
            "candidate_digest": _sanitize_opt_str(mesh_run.get("candidate_digest"), max_len=128),
            "mesh_setup_digest": _sanitize_opt_str(mesh_run.get("setup_digest"), max_len=128),
        },
        "settings": mesh_settings_snapshot,
        "termination": {
            "state": _sanitize_opt_str(mesh_run.get("state")) or "queued",
            "active": True,
            "started_at": _sanitize_opt_str(mesh_run.get("started_at")),
        },
    })
    clock = active_budget.clock if active_budget is not None else time.monotonic
    deadline = clock() + float(mesh_timeout_s)
    if active_budget is not None and active_budget.deadline_monotonic is not None:
        deadline = min(deadline, active_budget.deadline_monotonic)
    while True:
        mesh = get_component_mesh_run(project_id, version_id, comp["id"], mesh_id)
        if mesh["state"] not in ("queued", "running", "stopping"):
            break
        if clock() >= deadline:
            stop_requested = False
            stop_response: dict[str, Any] | None = None
            stop_error: str | None = None
            try:
                from app.modules.workspaces.design_components import (
                    stop_component_cfd_run,
                )

                raw_stop = stop_component_cfd_run(project_id, version_id, comp["id"], mesh_id)
                stop_requested = True
                if isinstance(raw_stop, Mapping):
                    stop_response = dict(raw_stop)
            except Exception as exc:  # noqa: BLE001 - report unavailable/failed stop without killing OS processes
                stop_error = _sanitize_text(f"{type(exc).__name__}: {exc}")

            merged_mesh = {**(mesh_run if isinstance(mesh_run, Mapping) else {}), **dict(mesh), **(stop_response or {})}
            if stop_requested and merged_mesh.get("state") in ("queued", "running", "stopping"):
                settle_end = time.monotonic() + 2.0
                for _ in range(10):
                    if merged_mesh.get("state") not in ("queued", "running", "stopping"):
                        break
                    if time.monotonic() >= settle_end:
                        break
                    time.sleep(0.2)
                    try:
                        latest = get_component_mesh_run(project_id, version_id, comp["id"], mesh_id)
                        if isinstance(latest, Mapping):
                            merged_mesh = {**merged_mesh, **dict(latest)}
                    except Exception as exc:  # noqa: BLE001
                        stop_error = stop_error or _sanitize_text(f"{type(exc).__name__}: {exc}")
                        break

            final_state = _sanitize_opt_str(merged_mesh.get("state"))
            still_active = final_state in ("queued", "running", "stopping")
            limitations: list[str] = []
            if wall_bound_clamped:
                limitations.append(
                    f"mesh wall_seconds minimum is {wall_min:g}s; requested timeout {mesh_timeout_s:g}s enforced by poll and stop"
                )
            if stop_error is not None:
                limitations.append(f"supported mesh cancellation unavailable or failed: {stop_error}")
            elif not stop_requested:
                limitations.append("supported mesh cancellation was not requested")
            if stop_response and stop_response.get("stop") == "noop" and still_active:
                limitations.append("stop_component_cfd_run returned noop while mesh remained active")
            if still_active:
                limitations.append(
                    f"mesh run remains active (state={final_state}) after timeout; no OS process killed"
                )

            budget_exhausted = active_budget is not None and active_budget.exhausted()
            mesh_diag = _extract_run_diagnostics(
                {**merged_mesh, "mesh_run_id": merged_mesh.get("run_id") or mesh_id},
                run_id=mesh_id,
                component_id=comp.get("id"),
                mesh_id=mesh_id,
            )
            timeout_reason = (
                f"suite_budget_exhausted: {active_budget.overall_budget_s:g}s"
                if budget_exhausted
                else f"mesh_timeout_exceeded: {mesh_timeout_s:g}s"
            )
            active_mesh_ctx: dict[str, Any] = {
                "kind": "mesh",
                "active": still_active,
                "state": final_state,
                "status": _sanitize_opt_str(merged_mesh.get("status")),
                "live": bool(merged_mesh.get("live")) if isinstance(merged_mesh.get("live"), bool) else still_active,
                "stop_requested": stop_requested,
                "stop_status": _sanitize_opt_str(stop_response.get("stop")) if stop_response else None,
                "stop_error": stop_error,
                "limitations": limitations,
                "identifiers": mesh_diag["run_identifiers"],
                "settings": mesh_settings_snapshot,
                "failure_reasons": _sanitize_text_list([*mesh_diag["failure_reasons"], timeout_reason, *limitations]),
                "observable_errors": mesh_diag["observable_errors"],
                "termination": {
                    **mesh_diag["termination"],
                    "active": still_active,
                    "stop_requested": stop_requested,
                    "stop_status": _sanitize_opt_str(stop_response.get("stop")) if stop_response else None,
                    "stop_requested_at": _sanitize_opt_str(merged_mesh.get("stop_requested_at")),
                    "stop_mode": _sanitize_opt_str(merged_mesh.get("stop_mode")),
                    "limit": mesh_diag["termination"].get("limit") or {
                        "name": "suite_budget_s" if budget_exhausted else "mesh_timeout_s",
                        "value": active_budget.overall_budget_s if budget_exhausted else float(mesh_timeout_s),
                    },
                },
            }
            _notify_active_run(active_mesh_ctx)
            if budget_exhausted:
                raise SuiteBudgetExhausted(
                    f"suite time budget exhausted during mesh run "
                    f"(component_id={comp['id']} mesh_run_id={mesh_id} state={final_state} active={still_active})",
                    active_context=active_mesh_ctx,
                )
            raise MeshRunTimeoutError(
                f"mesh run timed out (component_id={comp['id']} mesh_run_id={mesh_id} "
                f"state={final_state} active={still_active})",
                active_context=active_mesh_ctx,
            )
        time.sleep(2)
    if mesh["state"] != "finished" or (mesh.get("mesh") or {}).get("status") != "meshed":
        msg = _sanitize_text(mesh.get("message") or "")
        mesh_diag = _extract_run_diagnostics(
            {**(mesh_run if isinstance(mesh_run, Mapping) else {}), **dict(mesh), "mesh_run_id": mesh_id},
            run_id=mesh_id,
            component_id=comp.get("id"),
            mesh_id=mesh_id,
        )
        _notify_active_run({
            "kind": "mesh",
            "active": False,
            "state": _sanitize_opt_str(mesh.get("state")) or "failed",
            "status": _sanitize_opt_str((mesh.get("mesh") or {}).get("status")),
            "identifiers": mesh_diag["run_identifiers"],
            "settings": mesh_settings_snapshot,
            "failure_reasons": _sanitize_text_list([*mesh_diag["failure_reasons"], msg] if msg else mesh_diag["failure_reasons"]),
            "observable_errors": mesh_diag["observable_errors"],
            "termination": {**mesh_diag["termination"], "active": False},
        })
        raise RuntimeError(f"mesh failed (component_id={comp['id']} mesh_run_id={mesh_id}): {mesh.get('state')} {msg}")
    _notify_active_run({
        "kind": "mesh",
        "active": False,
        "state": "finished",
        "status": "meshed",
        "identifiers": {
            "run_id": _sanitize_opt_str(mesh_id),
            "component_id": _sanitize_opt_str(comp.get("id")),
            "mesh_run_id": _sanitize_opt_str(mesh_id),
        },
        "termination": {"state": "finished", "active": False},
    })
    comp = next(item.model_dump() for item in list_design_components(project_id, version_id) if item.id == comp["id"])
    return comp, mesh_id


def _run_cfd(
    *,
    project_id: str,
    version_id: str,
    component: dict[str, Any],
    mesh_id: str,
    values: dict[str, Any],
    timeout_s: float,
) -> tuple[dict[str, Any], Path]:
    from app.modules.bluecad.cfd_pipe.case_runs import _run_dir
    from app.modules.workspaces.design_components import list_design_components
    from app.modules.workspaces.design_generic_cfd import (
        GenericCfdSetupSet,
        get_component_generic_cfd_run,
        set_component_generic_cfd_setup,
        start_component_generic_cfd_run,
    )

    active_budget = _ACTIVE_BUDGET.get()
    if active_budget is not None:
        try:
            effective_timeout = active_budget.next_call_timeout_s(timeout_s, context="cfd run")
        except SuiteBudgetExhausted as exc:
            pre_ctx = {
                "kind": "generic_flow",
                "active": False,
                "state": "not_started",
                "stop_requested": False,
                "limitations": [],
                "identifiers": {
                    "run_id": None,
                    "component_id": _sanitize_opt_str(component.get("id")),
                    "mesh_run_id": _sanitize_opt_str(mesh_id),
                    "setup_digest": None,
                    "candidate_digest": None,
                    "mesh_setup_digest": None,
                },
                "settings": _sanitize_json_value(values, max_items=64),
                "failure_reasons": [_sanitize_text(str(exc))],
                "observable_errors": [],
                "termination": {
                    "state": "not_started",
                    "active": False,
                    "message": _sanitize_opt_str(str(exc)),
                    "limit": {"name": "suite_budget_s", "value": active_budget.overall_budget_s},
                },
            }
            raise SuiteBudgetExhausted(str(exc), active_context=pre_ctx) from exc
    else:
        effective_timeout = float(timeout_s)
    run_values = _nominal_run_values(values, timeout_s=timeout_s, budget=active_budget)

    set_component_generic_cfd_setup(
        project_id,
        version_id,
        component["id"],
        GenericCfdSetupSet.model_validate({
            "mesh_run_id": mesh_id,
            "settings": {"values": run_values, "sources": {k: "user" for k in run_values}},
            "expected_revision": component["revision"],
            "expected_active_version_id": version_id,
        }),
    )
    run = start_component_generic_cfd_run(project_id, version_id, component["id"])
    run_id = run["run_id"]
    clean_settings = _sanitize_json_value(run_values, max_items=64)
    _notify_active_run({
        "kind": "generic_flow",
        "active": True,
        "state": _sanitize_opt_str(run.get("state")) or "queued",
        "identifiers": {
            "run_id": _sanitize_opt_str(run_id),
            "component_id": _sanitize_opt_str(run.get("component_id") or component.get("id")),
            "mesh_run_id": _sanitize_opt_str(run.get("mesh_run_id") or mesh_id),
            "setup_digest": _sanitize_opt_str(run.get("setup_digest"), max_len=128),
            "candidate_digest": _sanitize_opt_str(run.get("candidate_digest"), max_len=128),
            "mesh_setup_digest": _sanitize_opt_str(run.get("mesh_setup_digest"), max_len=128),
        },
        "settings": clean_settings,
        "failure_reasons": [],
        "observable_errors": [],
        "termination": {
            "state": _sanitize_opt_str(run.get("state")) or "queued",
            "active": True,
            "started_at": _sanitize_opt_str(run.get("started_at")),
        },
    })
    clock = active_budget.clock if active_budget is not None else time.monotonic
    call_start = clock()
    if active_budget is not None and active_budget.deadline_monotonic is not None:
        deadline = min(call_start + effective_timeout, active_budget.deadline_monotonic)
    else:
        deadline = call_start + effective_timeout + 600.0
    timed_out = False
    stop_requested = False
    stop_response: dict[str, Any] | None = None
    stop_error: str | None = None
    while True:
        detail = get_component_generic_cfd_run(project_id, version_id, component["id"], run_id)
        if detail["state"] not in ("queued", "running", "stopping"):
            break
        if clock() >= deadline:
            timed_out = True
            try:
                from app.modules.workspaces.design_generic_cfd import (
                    stop_component_generic_cfd_run,
                )

                raw_stop = stop_component_generic_cfd_run(project_id, version_id, component["id"], run_id)
                stop_requested = True
                if isinstance(raw_stop, Mapping):
                    stop_response = dict(raw_stop)
            except Exception as exc:  # noqa: BLE001
                stop_error = _sanitize_text(f"{type(exc).__name__}: {exc}")
            break
        time.sleep(5)
    comp_after = next(
        item.model_dump()
        for item in list_design_components(project_id, version_id)
        if item.id == component["id"]
    )
    component.update(comp_after)
    with open_data_ws(project_id, version_id) as data_ws:
        case_dir = _run_dir(data_ws, component["id"], run_id) / "case"
    merged_detail: dict[str, Any] = {
        **(run if isinstance(run, Mapping) else {}),
        **(detail if isinstance(detail, Mapping) else {}),
        **(stop_response or {}),
    }
    merged_detail.setdefault("run_id", run_id)
    merged_detail.setdefault("component_id", component.get("id"))
    merged_detail.setdefault("mesh_run_id", mesh_id)
    if timed_out:
        if stop_requested and isinstance(stop_response, Mapping) and merged_detail.get("state") in (
            "queued",
            "running",
            "stopping",
        ):
            settle_end = time.monotonic() + 2.0
            for _ in range(10):
                if merged_detail.get("state") not in ("queued", "running", "stopping"):
                    break
                if time.monotonic() >= settle_end:
                    break
                time.sleep(0.2)
                try:
                    latest = get_component_generic_cfd_run(project_id, version_id, component["id"], run_id)
                    if isinstance(latest, Mapping):
                        merged_detail = {**merged_detail, **dict(latest)}
                except Exception as exc:  # noqa: BLE001
                    stop_error = stop_error or _sanitize_text(f"{type(exc).__name__}: {exc}")
                    break

        diag = _extract_run_diagnostics(
            merged_detail,
            run_id=run_id,
            component_id=str(component.get("id") or "") or None,
            mesh_id=mesh_id,
        )
        final_state = diag["termination"].get("state")
        still_active = final_state in ("queued", "running", "stopping")
        limitations: list[str] = []
        if stop_error is not None:
            limitations.append(f"supported CFD cancellation unavailable or failed: {stop_error}")
        elif not stop_requested:
            limitations.append("supported CFD cancellation was not requested")
        if still_active:
            limitations.append(
                f"CFD run remains active (state={final_state}) after supported stop request; no OS process killed"
            )
        if active_budget is not None and active_budget.exhausted():
            budget_reason = f"suite_budget_exhausted: {active_budget.overall_budget_s:g}s"
            active_cfd_ctx: dict[str, Any] = {
                "kind": "generic_flow",
                "active": still_active,
                "state": final_state,
                "status": diag["termination"].get("status"),
                "live": bool(merged_detail.get("live")) if isinstance(merged_detail.get("live"), bool) else still_active,
                "stop_requested": stop_requested,
                "stop_status": _sanitize_opt_str(stop_response.get("stop")) if stop_response else None,
                "stop_error": stop_error,
                "limitations": limitations,
                "identifiers": diag["run_identifiers"],
                "settings": clean_settings,
                "failure_reasons": _sanitize_text_list([*diag["failure_reasons"], budget_reason, *limitations]),
                "observable_errors": diag["observable_errors"],
                "termination": {
                    **diag["termination"],
                    "active": still_active,
                    "stop_requested": stop_requested,
                    "stop_status": _sanitize_opt_str(stop_response.get("stop")) if stop_response else None,
                    "stop_requested_at": _sanitize_opt_str(merged_detail.get("stop_requested_at")),
                    "stop_mode": _sanitize_opt_str(merged_detail.get("stop_mode")),
                    "limit": diag["termination"].get("limit") or {
                        "name": "suite_budget_s",
                        "value": active_budget.overall_budget_s,
                    },
                },
            }
            _notify_active_run(active_cfd_ctx)
            raise SuiteBudgetExhausted(
                f"suite time budget exhausted while waiting for run_id={run_id} component_id={component['id']}",
                active_context=active_cfd_ctx,
            )
        detail_out = {
            **merged_detail,
            "state": "failed",
            "status": "refused",
            "active": still_active,
            "stop_requested": stop_requested,
            "stop_status": _sanitize_opt_str(stop_response.get("stop")) if stop_response else None,
            "stop_error": stop_error,
            "limitations": limitations,
            "reasons": [*_sanitize_text_list(merged_detail.get("reasons")), f"per_call_ceiling_exceeded: {effective_timeout:g}s"],
            "limit": {"name": "per_call_ceiling_s", "value": effective_timeout},
            "run_id": merged_detail.get("run_id") or run_id,
            "component_id": merged_detail.get("component_id") or component.get("id"),
            "mesh_run_id": merged_detail.get("mesh_run_id") or mesh_id,
        }
        return detail_out, case_dir
    return merged_detail, case_dir


class open_data_ws:
    def __init__(self, project_id: str, version_id: str) -> None:
        self.project_id = project_id
        self.version_id = version_id
        self.data_ws = ""

    def __enter__(self) -> str:
        from app.core.database import open_sqlite_connection

        with open_sqlite_connection(read_only=True) as conn:
            row = conn.execute(
                "SELECT data_workspace_id FROM design_project_versions WHERE id = ? AND project_id = ?",
                (self.version_id, self.project_id),
            ).fetchone()
            self.data_ws = str(row[0])
            return self.data_ws

    def __exit__(self, *_args: object) -> None:
        return None


def _measure_rho_in_out(case_dir: Path, inlet_patch: str, z_fs: float | None, z_in: float, d_slice: float,
                        start: float, end: float, interval: float) -> tuple[float, float, dict[str, Any]]:
    """Compute time-averaged inlet and comparison-slab gas densities from solver p and T.air fields."""
    from app.modules.bluecad.cfd_pipe.euler_euler_execution import (
        BUBBLY_ALPHA_MAX,
        BUBBLY_ALPHA_MIN,
        _numeric_dir,
        _window_time_weights,
    )
    from app.modules.bluecad.cfd_pipe.generic_flow_execution import parse_foam_field
    from app.modules.bluecad.cfd_pipe.mesh_reading import (
        cell_geometry,
        face_geometry,
        read_polymesh,
    )

    if z_fs is None or not math.isfinite(float(z_fs)):
        raise ValueError("comparison slab unavailable: free surface height z_fs is missing")
    if not math.isfinite(float(d_slice)) or float(d_slice) <= 0.0:
        raise ValueError("comparison slab unavailable: slice thickness d_slice must be positive")
    z_fs_f = float(z_fs)
    d_slice_f = float(d_slice)

    mesh = read_polymesh(case_dir / "constant" / "polyMesh")
    fc, fa = face_geometry(mesh["points"], mesh["faces"])
    cc, vols = cell_geometry(mesh, fc, fa)
    if len(vols) == 0:
        raise ValueError("comparison slab unavailable: mesh has no cells")
    thermo = (case_dir / "constant" / "thermophysicalProperties.air").read_text(encoding="utf-8")
    mol_match = re.search(r"\bmolWeight\s+([0-9.eE+-]+)\s*;", thermo)
    if mol_match is None:
        raise ValueError("molWeight missing")
    mol_weight = float(mol_match.group(1))
    if not math.isfinite(mol_weight) or mol_weight <= 0.0:
        raise ValueError("molWeight must be positive and finite")
    r_spec = 8314.46261815324 / mol_weight
    inlet_start, inlet_count = mesh["patches"][inlet_patch]
    if inlet_count <= 0:
        raise ValueError(f"inlet patch {inlet_patch!r} has no faces")
    inlet_areas = np.linalg.norm(fa[inlet_start:inlet_start + inlet_count], axis=1)

    aerated_h = z_fs_f - float(z_in)
    if aerated_h <= 0.0 or 0.1 * aerated_h < d_slice_f:
        raise ValueError("comparison slab unavailable: 0.1 H < D")
    z_slab = z_fs_f - 0.1 * aerated_h
    slab_geom = np.abs(cc[:, 2] - z_slab) <= 0.5 * d_slice_f + 1e-12
    if not slab_geom.any():
        raise ValueError("comparison slab unavailable: no mesh cells in slab")

    time_dirs = sorted(
        (p for p in case_dir.iterdir() if p.is_dir() and (t := _numeric_dir(p)) is not None and start <= t <= end and t > 0),
        key=lambda p: _numeric_dir(p) or 0.0,
    )
    times = [_numeric_dir(p) or 0.0 for p in time_dirs]
    weights_t = _window_time_weights(times, start, end, interval)
    if weights_t is None:
        raise ValueError("insufficient written time coverage for rho_in / rho_out")

    rho_in_num = rho_in_den = 0.0
    rho_out_num = rho_out_den = 0.0
    rho_in_vals: list[np.ndarray] = []
    rho_out_vals: list[np.ndarray] = []

    def arr(tdir: Path, name: str, count: int, *, patch: str | None = None) -> np.ndarray:
        parsed = parse_foam_field((tdir / name).read_text(encoding="utf-8"))
        node = parsed["boundaryField"][patch]["value"] if patch else parsed["internalField"]
        kind, data = node
        out = np.full(count, float(data), dtype=float) if kind == "uniform" else np.asarray(data, dtype=float)
        return out

    for w_t, tdir in zip(weights_t, time_dirs, strict=True):
        a_in = arr(tdir, "alpha.air", inlet_count, patch=inlet_patch)
        p_in = arr(tdir, "p", inlet_count, patch=inlet_patch)
        t_in = arr(tdir, "T.air", inlet_count, patch=inlet_patch)
        if (t_in <= 0).any() or not (np.isfinite(a_in).all() and np.isfinite(p_in).all() and np.isfinite(t_in).all()):
            raise ValueError("non-finite or non-positive inlet field values for rho_in")
        rho_i = p_in / (r_spec * t_in)
        w_i = w_t * np.maximum(a_in, 0.0) * inlet_areas
        if float(np.sum(w_i)) > 0.0:
            rho_in_num += float(np.sum(w_i * rho_i))
            rho_in_den += float(np.sum(w_i))
            rho_in_vals.append(rho_i)

        a_c = arr(tdir, "alpha.air", len(vols))
        p_c = arr(tdir, "p", len(vols))
        t_c = arr(tdir, "T.air", len(vols))
        mask = (
            slab_geom
            & (a_c >= BUBBLY_ALPHA_MIN)
            & (a_c <= BUBBLY_ALPHA_MAX)
            & (cc[:, 2] < z_fs_f)
            & np.isfinite(p_c)
            & np.isfinite(t_c)
            & (t_c > 0.0)
        )
        if mask.any():
            rho_c = p_c[mask] / (r_spec * t_c[mask])
            w_o = w_t * a_c[mask] * vols[mask]
            rho_out_num += float(np.sum(w_o * rho_c))
            rho_out_den += float(np.sum(w_o))
            rho_out_vals.append(rho_c)

    if rho_in_den <= 0.0 or not rho_in_vals:
        raise ValueError("inlet has no positive gas-volume weight for rho_in")
    if rho_out_den <= 0.0 or not rho_out_vals:
        raise ValueError("comparison slab has no bubbly-region cells for rho_out")

    rho_in = rho_in_num / rho_in_den
    rho_out = rho_out_num / rho_out_den
    if not (math.isfinite(rho_in) and rho_in > 0.0 and math.isfinite(rho_out) and rho_out > 0.0):
        raise ValueError("measured rho_in or rho_out is non-finite or non-positive")
    spread = {
        "rho_in_min": float(min(v.min() for v in rho_in_vals)),
        "rho_in_max": float(max(v.max() for v in rho_in_vals)),
        "rho_out_min": float(min(v.min() for v in rho_out_vals)),
        "rho_out_max": float(max(v.max() for v in rho_out_vals)),
    }
    return rho_in, rho_out, spread


def _roache_gci(
    coarse_val: float | None,
    fine_val: float | None,
    ref_ratio: float | None,
    *,
    p: float = 1.0,
    safety_factor: float = 1.25,
) -> float | None:
    """Compute 2-grid Roache GCI ``Fs * |r1 - r0| / (|r1| * (ref_ratio**p - 1))``."""
    if (
        coarse_val is None
        or fine_val is None
        or ref_ratio is None
        or fine_val == 0.0
        or ref_ratio <= 1.0
        or p <= 0.0
    ):
        return None
    denom = abs(fine_val) * (ref_ratio**p - 1.0)
    if denom <= 0.0:
        return None
    return float(safety_factor * abs(fine_val - coarse_val) / denom)


def _mesh_cell_count(detail: Mapping[str, Any]) -> int | None:
    """Extract a checked mesh cell count; requested blocks are not mesh evidence."""
    cells = ((detail.get("coverage") or {}).get("scope") or {}).get("domain", {}).get("cells")
    if isinstance(cells, int) and not isinstance(cells, bool) and cells > 0:
        return cells
    return None


def _run_wall_time_s(detail: Mapping[str, Any]) -> float | None:
    """Compute wall-clock duration in seconds from run timestamps."""
    started_at, finished_at = detail.get("started_at"), detail.get("finished_at")
    if not started_at or not finished_at:
        return None
    try:
        return (datetime.fromisoformat(str(finished_at)) - datetime.fromisoformat(str(started_at))).total_seconds()
    except (ValueError, TypeError):
        return None


def _check_euler_run(
    detail: Mapping[str, Any],
    case_dir: Path | None,
    *,
    end_time_s: float,
    check_deen_bands: bool = False,
) -> dict[str, Any]:
    """Verify solver log completion, alpha bounds, temperature telemetry, and optional Deen bands."""
    from app.modules.bluecad.cfd_pipe.euler_euler_execution import parse_euler_log
    from euler_deen_validation import (
        ALPHA_MIN_ROUNDOFF_TOL,
        HOLDUP_BAND,
        MAX_LIQUID_DRIFT,
        MIN_UPWARD_LIQUID_M_S,
    )

    log_path = (case_dir / "twoPhaseEulerFoam.log") if case_dir is not None else None
    solver_log = log_path.read_text(errors="replace") if (log_path is not None and log_path.is_file()) else ""
    log_time, _, alpha_min, log_alpha_max, _, log_complete = parse_euler_log(solver_log)
    delta_ts = re.findall(r"^\s*deltaT = ([0-9.eE+-]+)", solver_log, re.MULTILINE)
    last_delta_t = float(delta_ts[-1]) if delta_ts else None
    end_tol = 0.5 * last_delta_t if last_delta_t is not None else 1e-8
    obs = detail.get("observables") or {}
    final_time = obs.get("final_time_s")
    max_gas_holdup = obs.get("max_gas_holdup")
    holdup = obs.get("dispersion_gas_holdup")
    drift = obs.get("liquid_volume_drift_rel")
    upward = obs.get("mean_upward_liquid_velocity_m_s")

    checks: dict[str, bool] = {
        "completed": (
            detail.get("state") == "finished"
            and log_complete
            and final_time is not None
            and final_time >= end_time_s - end_tol
            and log_time is not None
            and log_time >= end_time_s - end_tol
        ),
        "no_divergence": (
            not detail.get("observable_errors")
            and not detail.get("reasons")
            and temperature_telemetry_clean(obs)
        ),
        "alpha_bounds": (
            alpha_min is not None
            and alpha_min >= -ALPHA_MIN_ROUNDOFF_TOL
            and log_alpha_max is not None
            and log_alpha_max <= 1.001
            and max_gas_holdup is not None
            and max_gas_holdup <= 1.001
        ),
    }
    if check_deen_bands:
        checks.update({
            "holdup_in_band": holdup is not None and HOLDUP_BAND[0] <= holdup <= HOLDUP_BAND[1],
            "liquid_volume_drift": drift is not None and abs(drift) <= MAX_LIQUID_DRIFT,
            "upward_liquid_velocity": upward is not None and upward > MIN_UPWARD_LIQUID_M_S,
        })
    diag = _extract_run_diagnostics(detail)
    return {
        "passed": all(checks.values()),
        "state": diag["termination"]["state"],
        "status": diag["termination"]["status"],
        "checks": checks,
        "alpha_min": alpha_min,
        "log_alpha_max": log_alpha_max,
        "log_complete": log_complete,
        "log_time": log_time,
        "final_time_s": final_time,
        "end_tol": end_tol,
        "obs": _sanitize_json_value(obs),
        "run_identifiers": diag["run_identifiers"],
        "failure_reasons": diag["failure_reasons"],
        "observable_errors": diag["observable_errors"],
        "termination": diag["termination"],
    }


def _measure_gas_rise_velocity(
    case_dir: Path,
    z_fs: float | None,
    start: float,
    end: float,
    *,
    gravity: tuple[float, float, float] = (0.0, 0.0, -9.81),
) -> float | None:
    """Measure gas-volume-weighted rise velocity of ``U.air`` in the bubbly region."""
    from app.modules.bluecad.cfd_pipe.euler_euler_execution import (
        BUBBLY_ALPHA_MAX,
        BUBBLY_ALPHA_MIN,
        _numeric_dir,
    )
    from app.modules.bluecad.cfd_pipe.generic_flow_execution import parse_foam_field
    from app.modules.bluecad.cfd_pipe.mesh_reading import (
        cell_geometry,
        face_geometry,
        read_polymesh,
    )

    mesh = read_polymesh(case_dir / "constant" / "polyMesh")
    fc, fa = face_geometry(mesh["points"], mesh["faces"])
    cc, vols = cell_geometry(mesh, fc, fa)
    if len(vols) == 0:
        return None
    g = np.asarray(gravity, dtype=float)
    axis = -g / float(np.linalg.norm(g))
    cell_s = cc @ axis
    below_fs = np.ones(len(vols), dtype=bool) if z_fs is None else (cell_s < z_fs)

    num = den = 0.0
    for p in sorted(case_dir.iterdir(), key=lambda x: _numeric_dir(x) or -1.0):
        t = _numeric_dir(p)
        if t is None or not (start <= t <= end) or t <= 0:
            continue
        if not (p / "alpha.air").is_file() or not (p / "U.air").is_file():
            continue
        a_p = parse_foam_field((p / "alpha.air").read_text(encoding="utf-8"))["internalField"]
        u_p = parse_foam_field((p / "U.air").read_text(encoding="utf-8"), vector=True)["internalField"]
        a_arr = np.full(len(vols), float(a_p[1])) if a_p[0] == "uniform" else np.asarray(a_p[1], dtype=float)
        u_arr = np.broadcast_to(np.asarray(u_p[1], dtype=float), (len(vols), 3)) if u_p[0] == "uniform" else np.asarray(u_p[1], dtype=float)
        mask = (
            below_fs
            & (a_arr >= BUBBLY_ALPHA_MIN)
            & (a_arr <= BUBBLY_ALPHA_MAX)
            & np.isfinite(a_arr)
            & np.isfinite(u_arr).all(axis=1)
        )
        if mask.any():
            u_rise = u_arr[mask] @ axis
            w = a_arr[mask] * vols[mask]
            num += float(np.sum(w * u_rise))
            den += float(np.sum(w))
    return float(num / den) if (den > 0.0 and math.isfinite(num / den)) else None


def _window_write_tol(settings: Mapping[str, Any]) -> float:
    """Bounded OpenFOAM runTime write-jitter tolerance derived from max_delta_t_s."""
    interval = float(settings["write_interval_s"])
    if not math.isfinite(interval) or interval <= 0.0:
        return 0.0
    max_dt = max(0.0, float(settings.get("max_delta_t_s") or 0.0))
    if not math.isfinite(max_dt):
        max_dt = 0.0
    return min(0.25 * interval, max(1e-7, max_dt + 1e-6))


def _plane_d32(
    case_dir: Path,
    z_plane_m: float,
    d_slice: float,
    start: float,
    end: float,
    *,
    inlet_patch: str = "inlet",
    gravity: tuple[float, float, float] = (0.0, 0.0, -9.81),
    time_tol: float = 0.0,
) -> dict[str, Any]:
    """Compute Spec 507 Criterion 4 pooled d32 at plane z_plane_m (central +/-0.10 m and full cross-section)."""
    from app.modules.bluecad.cfd_pipe.euler_euler_execution import (
        BUBBLY_ALPHA_MAX,
        BUBBLY_ALPHA_MIN,
        _numeric_dir,
        detect_free_surface,
    )
    from app.modules.bluecad.cfd_pipe.generic_flow_execution import parse_foam_field
    from app.modules.bluecad.cfd_pipe.mesh_reading import (
        cell_geometry,
        face_geometry,
        read_polymesh,
    )

    if not math.isfinite(float(d_slice)) or float(d_slice) <= 0.0:
        return {
            "central_d32_m": None,
            "full_section_d32_m": None,
            "half1_d32_m": None,
            "half2_d32_m": None,
            "half_window_rel_diff": None,
            "z_fs_m": None,
            "bubbly_cell_count": 0,
            "central_empty": True,
            "full_section_empty": True,
            "slab_reason": "invalid_slice_thickness",
        }
    mesh = read_polymesh(case_dir / "constant" / "polyMesh")
    fc, fa = face_geometry(mesh["points"], mesh["faces"])
    cc, vols = cell_geometry(mesh, fc, fa)
    if len(vols) == 0:
        return {
            "central_d32_m": None,
            "full_section_d32_m": None,
            "half1_d32_m": None,
            "half2_d32_m": None,
            "half_window_rel_diff": None,
            "z_fs_m": None,
            "bubbly_cell_count": 0,
            "central_empty": True,
            "full_section_empty": True,
            "slab_reason": "empty_mesh",
        }
    g = np.asarray(gravity, dtype=float)
    axis = -g / float(np.linalg.norm(g))
    cell_s = cc @ axis

    tol = max(0.0, float(time_tol)) if math.isfinite(float(time_tol)) else 0.0
    time_samples: list[tuple[float, np.ndarray, np.ndarray]] = []
    for p in sorted(case_dir.iterdir(), key=lambda x: _numeric_dir(x) or -1.0):
        t = _numeric_dir(p)
        if t is None or not (start - tol <= t <= end + tol) or t <= 0:
            continue
        if not (p / "alpha.air").is_file() or not (p / "d.air").is_file():
            raise ValueError(f"incomplete C4 write at time {p.name}")
        a_p = parse_foam_field((p / "alpha.air").read_text(encoding="utf-8"))["internalField"]
        d_p = parse_foam_field((p / "d.air").read_text(encoding="utf-8"))["internalField"]
        a_arr = np.full(len(vols), float(a_p[1])) if a_p[0] == "uniform" else np.asarray(a_p[1], dtype=float)
        d_arr = np.full(len(vols), float(d_p[1])) if d_p[0] == "uniform" else np.asarray(d_p[1], dtype=float)
        if a_arr.shape != (len(vols),) or d_arr.shape != (len(vols),) or not np.isfinite(a_arr).all():
            raise ValueError(f"invalid C4 field at time {p.name}")
        time_samples.append((t, a_arr, d_arr))

    z_fs: float | None = None
    if time_samples:
        mean_alpha = np.mean([a for _, a, _ in time_samples], axis=0)
        z_fs, _d_mesh, _ = detect_free_surface(mesh, cc, vols, inlet_patch, axis, mean_alpha)
    below_fs = np.ones(len(vols), dtype=bool) if z_fs is None else (cell_s < z_fs)

    in_z = (np.abs(cell_s - z_plane_m) <= 0.5 * d_slice + 1e-6) & below_fs
    in_center = in_z & (np.abs(cc[:, 0]) <= 0.10) & (np.abs(cc[:, 1]) <= 0.10)

    def pool(mask_base: np.ndarray, t_lo: float, t_hi: float, *, include_hi: bool = True) -> float | None:
        if not mask_base.any():
            return None
        num = den = 0.0
        for t, a_arr, d_arr in time_samples:
            if not (t_lo <= t <= t_hi if include_hi else t_lo <= t < t_hi):
                continue
            m = mask_base & (a_arr >= BUBBLY_ALPHA_MIN) & (a_arr <= BUBBLY_ALPHA_MAX) & np.isfinite(a_arr)
            if m.any():
                if not np.isfinite(d_arr[m]).all() or (d_arr[m] <= 0.0).any():
                    return None
                w = a_arr[m] * vols[m]
                num += float(np.sum(w))
                den += float(np.sum(w / d_arr[m]))
        if den <= 0.0 or num <= 0.0:
            return None
        val = num / den
        return float(val) if math.isfinite(val) else None

    any_bubbly = np.zeros(len(vols), dtype=bool)
    for _, a_arr, _ in time_samples:
        any_bubbly |= in_center & (a_arr >= BUBBLY_ALPHA_MIN) & (a_arr <= BUBBLY_ALPHA_MAX)

    mid = 0.5 * (start + end)
    c_all = pool(in_center, start - tol, end + tol, include_hi=True)
    c_h1 = pool(in_center, start - tol, mid, include_hi=False)
    c_h2 = pool(in_center, mid, end + tol, include_hi=True)
    f_all = pool(in_z, start - tol, end + tol, include_hi=True)
    steady_diff = abs(c_h1 - c_h2) / c_all if (c_all and c_h1 and c_h2) else None
    slab_reason: str | None = None
    if not time_samples:
        slab_reason = "no_time_samples"
    elif c_all is None:
        slab_reason = "empty_bubbly_slab"
    return {
        "central_d32_m": c_all,
        "full_section_d32_m": f_all,
        "half1_d32_m": c_h1,
        "half2_d32_m": c_h2,
        "half_window_rel_diff": steady_diff,
        "z_fs_m": z_fs,
        "bubbly_cell_count": int(np.count_nonzero(any_bubbly)),
        "central_empty": c_all is None,
        "full_section_empty": f_all is None,
        "slab_reason": slab_reason,
    }


def _run_preflight(
    project_id: str,
    version_id: str,
    data_ws: str,
    args: argparse.Namespace,
    *,
    budget: SuiteBudget | None = None,
) -> dict[str, Any]:
    """Run Spec 507 preflight: empty-sources test, C2 column sizing/budget/transit time, and brief RAS Deen check."""
    from app.modules.bluecad.cfd_pipe.mesh_limits import LIMIT_FIELDS
    from euler_deen_validation import (
        LIQUID_HEIGHT_M,
        SUPERFICIAL_GAS_M_S,
        geometry_spec,
    )

    active_budget = _resolve_budget(args, budget)
    with _budget_scope(active_budget):
        c2_eval: dict[str, Any] = {}
        obs: dict[str, Any] = {}
        cell_budget = int(LIMIT_FIELDS["cell_limit"].default)
        base_cells = 0
        fine_est_cells = 0
        cell_budget_ok = False
        empty_sources_accepted = False
        sources_off_ok = False
        eps: Any = None
        eps_ok = False
        rise_velocity_m_s: float | None = None
        h_aerated = 1.80
        transit_time_s: float | None = None
        c2_averaging_start_s = 25.0
        transit_ok = False
        deen_eval: dict[str, Any] = {}

        try:
            active_budget.check("preflight c2")
            c2_comp, c2_mesh_id = _setup_and_mesh(
                data_ws=data_ws, project_id=project_id, version_id=version_id,
                geometry=_c2_geometry(height_m=2.20), label="preflight_c2_col",
                blocks=C2_BASE_BLOCKS,
            )
            c2_preflight_vals = {
                "solver_mode": "twoPhaseEulerFoam",
                "diameter_model": "IATE",
                "gravity_m_s2": [0.0, 0.0, -9.81],
                "bubble_diameter_m": 0.004,
                "iate_source_wake_entrainment": "no",
                "iate_source_random_coalescence": "no",
                "iate_source_turbulent_breakup": "no",
                **CLOSURES,
                "inlet_alpha_gas": 0.5,
                "inlet_gas_velocity_m_s": 0.125,
                "initial_liquid_fill_fraction": round(1.66 / 2.20, 6),
                "end_time_s": 12.0,
                "averaging_start_s": 6.0,
                "write_interval_s": 1.0,
                "delta_t_s": 1e-4,
                "max_delta_t_s": 0.02,
                "n_outer_correctors": 1,
                "n_correctors": 3,
                "processors": args.processors,
                "wall_seconds": int(args.timeout_s),
                "memory_mb": MEMORY_LIMIT_MB,
                "log_mb": int(args.log_mb),
                "disk_mb": int(args.disk_mb),
            }
            c2_call_timeout = active_budget.next_call_timeout_s(args.timeout_s, context="preflight c2")
            c2_detail, c2_case_dir = _run_cfd(
                project_id=project_id, version_id=version_id, component=c2_comp, mesh_id=c2_mesh_id,
                values=c2_preflight_vals, timeout_s=c2_call_timeout,
            )
            c2_eval = _check_euler_run(c2_detail, c2_case_dir, end_time_s=12.0)
            obs = c2_detail.get("observables") or {}
            sources_off_ok = c2_eval["passed"]
            empty_sources_accepted = sources_off_ok and obs.get("iate_sources_encoding") != "zero_coefficients"

            base_cells = _mesh_cell_count(c2_detail) or math.prod(C2_BASE_BLOCKS)
            # Upper estimate: every cell scales with the block ratio in three directions.
            fine_est_cells = math.ceil(base_cells * math.prod(C2_FINE_BLOCKS) / math.prod(C2_BASE_BLOCKS))
            cell_budget_ok = base_cells <= cell_budget and fine_est_cells <= cell_budget

            eps = obs.get("dispersion_gas_holdup")
            z_fs = obs.get("free_surface_height_m")
            rise_velocity_m_s = _measure_gas_rise_velocity(c2_case_dir, z_fs, 6.0, 12.0) if sources_off_ok else None
            h_aerated = (z_fs - 0.04) if z_fs is not None else 1.80
            transit_time_s = (h_aerated / rise_velocity_m_s) if (rise_velocity_m_s and rise_velocity_m_s > 0) else None
            transit_ok = transit_time_s is not None and c2_averaging_start_s >= 3.0 * transit_time_s
            eps_ok = eps is not None and eps <= 0.1

            # Brief RAS Deen check (Spec 507 Design constraints: shipped IATE tutorial is laminar, so test RAS Deen briefly)
            active_budget.check("preflight ras deen")
            deen_comp, deen_mesh_id = _setup_and_mesh(
                data_ws=data_ws, project_id=project_id, version_id=version_id,
                geometry=geometry_spec(10.0, 10.0), label="preflight_ras_deen", blocks=[15, 15, 55],
            )
            u_gas_deen = SUPERFICIAL_GAS_M_S * (0.15 * 0.15) / (0.5 * 0.03 * 0.03)
            deen_brief_vals = {
                "solver_mode": "twoPhaseEulerFoam",
                "diameter_model": "IATE",
                "gravity_m_s2": [0.0, 0.0, -9.81],
                "bubble_diameter_m": 0.004,
                **CLOSURES,
                "operating_temp_k": 293.15,
                "inlet_alpha_gas": 0.5,
                "inlet_gas_velocity_m_s": round(u_gas_deen, 6),
                "inlet_liquid_velocity_m_s": 0.0,
                "initial_liquid_fill_fraction": round(LIQUID_HEIGHT_M / 0.55, 6),
                "end_time_s": 2.0,
                "averaging_start_s": 1.0,
                "write_interval_s": 0.5,
                "delta_t_s": 1e-4,
                "max_delta_t_s": 0.01,
                "n_outer_correctors": 1,
                "n_correctors": 3,
                "processors": args.processors,
                "wall_seconds": int(args.timeout_s),
                "memory_mb": MEMORY_LIMIT_MB,
                "log_mb": int(args.log_mb),
                "disk_mb": int(args.disk_mb),
            }
            deen_call_timeout = active_budget.next_call_timeout_s(args.timeout_s, context="preflight ras deen")
            deen_detail, deen_case_dir = _run_cfd(
                project_id=project_id, version_id=version_id, component=deen_comp, mesh_id=deen_mesh_id,
                values=deen_brief_vals, timeout_s=deen_call_timeout,
            )
            deen_eval = _check_euler_run(deen_detail, deen_case_dir, end_time_s=2.0)
        except SuiteBudgetExhausted as exc:
            ctx = exc.active_context if isinstance(exc.active_context, Mapping) else None
            c2_ids = c2_eval.get("run_identifiers") or (
                ctx.get("identifiers") if ctx and not c2_eval else None
            )
            c2_term = c2_eval.get("termination") or (
                ctx.get("termination") if ctx and not c2_eval else None
            )
            c2_reasons = c2_eval.get("failure_reasons") or (
                ctx.get("failure_reasons", []) if ctx and not c2_eval else []
            )
            c2_obs_errs = c2_eval.get("observable_errors") or (
                ctx.get("observable_errors", []) if ctx and not c2_eval else []
            )
            deen_ids = deen_eval.get("run_identifiers") or (
                ctx.get("identifiers") if ctx and c2_eval else None
            )
            deen_term = deen_eval.get("termination") or (
                ctx.get("termination") if ctx and c2_eval else None
            )
            deen_reasons = deen_eval.get("failure_reasons") or (
                ctx.get("failure_reasons", []) if ctx and c2_eval else []
            )
            deen_obs_errs = deen_eval.get("observable_errors") or (
                ctx.get("observable_errors", []) if ctx and c2_eval else []
            )
            out: dict[str, Any] = {
                "passed": False,
                "partial": True,
                "stopped_reason": "suite_budget_exhausted",
                "error": _sanitize_text(str(exc)),
                "budget": active_budget.snapshot(),
                "empty_sources_accepted": empty_sources_accepted,
                "sources_encoding": _sanitize_opt_str(obs.get("iate_sources_encoding")),
                "detail_state": c2_eval.get("state") or (c2_term.get("state") if isinstance(c2_term, Mapping) else None),
                "reasons": c2_reasons,
                "run_identifiers": c2_ids,
                "failure_reasons": c2_reasons,
                "observable_errors": c2_obs_errs,
                "termination": c2_term,
                "cell_budget": cell_budget,
                "c2_base_cells": base_cells,
                "c2_fine_est_cells": fine_est_cells,
                "cell_budget_ok": cell_budget_ok,
                "eps": eps,
                "eps_within_0_1_sizing": eps_ok,
                "rise_velocity_m_s": rise_velocity_m_s,
                "h_aerated_m": h_aerated,
                "transit_time_s": transit_time_s,
                "c2_averaging_start_s": c2_averaging_start_s,
                "transit_ok": transit_ok,
                "ras_deen_brief_check": {
                    "passed": bool(deen_eval.get("passed", False)),
                    "checks": deen_eval.get("checks", {}),
                    "alpha_min": deen_eval.get("alpha_min"),
                    "final_time_s": deen_eval.get("final_time_s"),
                    "run_identifiers": deen_ids,
                    "failure_reasons": deen_reasons,
                    "observable_errors": deen_obs_errs,
                    "termination": deen_term,
                },
            }
            if ctx is not None:
                key = "active_mesh" if ctx.get("kind") == "mesh" else "active_run"
                out[key] = _sanitize_json_value(ctx, max_items=64)
                if ctx.get("limitations"):
                    out["limitations"] = _sanitize_text_list(ctx["limitations"])
            return out

        passed = sources_off_ok and cell_budget_ok and transit_ok and deen_eval["passed"]
        return {
            "passed": passed,
            "partial": False,
            "empty_sources_accepted": empty_sources_accepted,
            "sources_encoding": _sanitize_opt_str(obs.get("iate_sources_encoding")),
            "detail_state": c2_eval["state"],
            "reasons": c2_eval["failure_reasons"],
            "run_identifiers": c2_eval["run_identifiers"],
            "failure_reasons": c2_eval["failure_reasons"],
            "observable_errors": c2_eval["observable_errors"],
            "termination": c2_eval["termination"],
            "cell_budget": cell_budget,
            "c2_base_cells": base_cells,
            "c2_fine_est_cells": fine_est_cells,
            "cell_budget_ok": cell_budget_ok,
            "eps": eps,
            "eps_within_0_1_sizing": eps_ok,
            "rise_velocity_m_s": rise_velocity_m_s,
            "h_aerated_m": h_aerated,
            "transit_time_s": transit_time_s,
            "c2_averaging_start_s": c2_averaging_start_s,
            "transit_ok": transit_ok,
            "ras_deen_brief_check": {
                "passed": deen_eval["passed"],
                "checks": deen_eval["checks"],
                "alpha_min": deen_eval["alpha_min"],
                "final_time_s": deen_eval["final_time_s"],
                "run_identifiers": deen_eval["run_identifiers"],
                "failure_reasons": deen_eval["failure_reasons"],
                "observable_errors": deen_eval["observable_errors"],
                "termination": deen_eval["termination"],
            },
        }


def _run_c2(
    project_id: str,
    version_id: str,
    data_ws: str,
    args: argparse.Namespace,
    *,
    budget: SuiteBudget | None = None,
) -> dict[str, Any]:
    """Run Spec 507 Criterion 2 on base and refined H=2.20 m column with sources off."""
    from app.modules.bluecad.cfd_pipe.euler_euler_execution import criterion2_verdict

    active_budget = _resolve_budget(args, budget)
    results: list[dict[str, Any]] = []
    mesh_cells: dict[str, int | None] = {}
    partial = False
    stopped_reason: str | None = None
    active_interrupted_ctx: dict[str, Any] | None = None

    with _budget_scope(active_budget):
        for label, blocks in (("base", C2_BASE_BLOCKS), ("fine", C2_FINE_BLOCKS)):
            try:
                active_budget.check(f"c2 {label}")
                comp, mesh_id = _setup_and_mesh(
                    data_ws=data_ws, project_id=project_id, version_id=version_id,
                    geometry=_c2_geometry(height_m=2.20), label=f"c2_{label}", blocks=blocks,
                )
                vals = {
                    "solver_mode": "twoPhaseEulerFoam",
                    "diameter_model": "IATE",
                    "gravity_m_s2": [0.0, 0.0, -9.81],
                    "bubble_diameter_m": 0.004,
                    "iate_source_wake_entrainment": "no",
                    "iate_source_random_coalescence": "no",
                    "iate_source_turbulent_breakup": "no",
                    **CLOSURES,
                    "inlet_alpha_gas": 0.5,
                    "inlet_gas_velocity_m_s": 0.125,
                    "initial_liquid_fill_fraction": round(1.66 / 2.20, 6),
                    "end_time_s": 40.0,
                    "averaging_start_s": 25.0,
                    "write_interval_s": 1.0,
                    "delta_t_s": 1e-4,
                    "max_delta_t_s": 0.02,
                    "n_outer_correctors": 1,
                    "n_correctors": 3,
                    "processors": args.processors,
                    "wall_seconds": int(args.timeout_s),
                    "memory_mb": MEMORY_LIMIT_MB,
                    "log_mb": int(args.log_mb),
                    "disk_mb": int(args.disk_mb),
                }
                call_timeout = active_budget.next_call_timeout_s(args.timeout_s, context=f"c2 {label}")
                detail, case_dir = _run_cfd(
                    project_id=project_id, version_id=version_id, component=comp, mesh_id=mesh_id,
                    values=vals, timeout_s=call_timeout,
                )
            except SuiteBudgetExhausted as exc:
                partial = True
                stopped_reason = "suite_budget_exhausted"
                active_interrupted_ctx = exc.active_context
                break

            mesh_cells[label] = _mesh_cell_count(detail)
            run_eval = _check_euler_run(detail, case_dir, end_time_s=40.0, check_deen_bands=False)
            obs = detail.get("observables") or {}
            clean_obs = _sanitize_json_value(obs)
            d_in = obs.get("inlet_sauter_diameter_m")
            d_out = obs.get("comparison_slab_d32_m")
            z_fs = obs.get("free_surface_height_m")
            d_slice = obs.get("slice_thickness_d_m")
            base_diag = {
                "mesh": label,
                "cells": mesh_cells[label],
                "run_eval": run_eval,
                "run_identifiers": run_eval["run_identifiers"],
                "failure_reasons": run_eval["failure_reasons"],
                "observable_errors": run_eval["observable_errors"],
                "termination": run_eval["termination"],
                "obs": clean_obs,
            }
            if not run_eval["passed"]:
                results.append({
                    **base_diag,
                    "verdict": {"passed": False, "attribution": "solver_check_failed"},
                })
            elif d_in and d_out and z_fs and d_slice:
                try:
                    rho_in, rho_out, spread = _measure_rho_in_out(
                        case_dir, "inlet", z_fs, 0.04, d_slice, 25.0, 40.0, 1.02
                    )
                    verdict = criterion2_verdict(d_out / d_in, rho_in, rho_out, band_rel=0.004)
                    results.append({
                        **base_diag,
                        "d_in": d_in,
                        "d_out": d_out,
                        "rho_in": rho_in,
                        "rho_out": rho_out,
                        "spread": spread,
                        "verdict": verdict,
                    })
                except (ValueError, ZeroDivisionError, KeyError, FileNotFoundError) as exc:
                    slab_reason = _sanitize_text(str(exc))
                    results.append({
                        **base_diag,
                        "failure_reasons": _sanitize_text_list([*run_eval["failure_reasons"], slab_reason]),
                        "verdict": {"passed": False, "attribution": "slab_unavailable", "reason": slab_reason},
                    })
            else:
                slab_reason = _sanitize_text(str(obs.get("comparison_slab_status") or "slab_unavailable"))
                results.append({
                    **base_diag,
                    "verdict": {"passed": False, "attribution": "slab_unavailable", "reason": slab_reason},
                })

    gci = None
    ref_ratio = None
    p_order = 1.0
    if len(results) == 2 and results[0]["verdict"].get("observed_ratio") and results[1]["verdict"].get("observed_ratio"):
        r0 = results[0]["verdict"]["observed_ratio"]
        r1 = results[1]["verdict"]["observed_ratio"]
        if mesh_cells.get("fine") and mesh_cells.get("base") and mesh_cells["fine"] > mesh_cells["base"]:
            ref_ratio = (mesh_cells["fine"] / mesh_cells["base"]) ** (1.0 / 3.0)
            gci = _roache_gci(r0, r1, ref_ratio, p=p_order, safety_factor=1.25)
    passed = (
        not partial
        and len(results) == 2
        and all(r["verdict"].get("passed") for r in results)
        and gci is not None
        and gci <= 0.004
    )
    out: dict[str, Any] = {
        "runs": results,
        "gci": gci,
        "gci_details": {
            "ref_ratio": ref_ratio,
            "formal_order_p": p_order,
            "safety_factor": 1.25,
            "cells_base": mesh_cells.get("base"),
            "cells_fine": mesh_cells.get("fine"),
            "band_limit": 0.004,
        },
        "partial": partial,
        "passed": passed,
    }
    if stopped_reason is not None:
        out["stopped_reason"] = stopped_reason
        out["budget"] = active_budget.snapshot()
    if active_interrupted_ctx is not None:
        key = "active_mesh" if active_interrupted_ctx.get("kind") == "mesh" else "active_run"
        out[key] = _sanitize_json_value(active_interrupted_ctx, max_items=64)
        if active_interrupted_ctx.get("limitations"):
            out["limitations"] = _sanitize_text_list(active_interrupted_ctx["limitations"])
    return out


_C3_SOURCES = ("iate_source_wake_entrainment", "iate_source_random_coalescence", "iate_source_turbulent_breakup")
# Spec 507 Criterion 3: only the first attempt can pass; the second diagnoses a failure.
C3_STEPS: tuple[tuple[str, dict[str, Any]], ...] = (
    ("tutorial_defaults", {}),
    ("diagnosis_sources_off", dict.fromkeys(_C3_SOURCES, "no")),
)


def _run_c3(
    project_id: str,
    version_id: str,
    data_ws: str,
    args: argparse.Namespace,
    *,
    budget: SuiteBudget | None = None,
) -> dict[str, Any]:
    """Run Spec 507 Criterion 3: Deen 2001 with IATE, plus the sources-off diagnosis on failure."""
    from euler_deen_validation import (
        LIQUID_HEIGHT_M,
        SUPERFICIAL_GAS_M_S,
        geometry_spec,
    )

    active_budget = _resolve_budget(args, budget)
    history: list[dict[str, Any]] = []
    scheme = "upwind"
    step = C3_STEPS[0][0]
    comp: dict[str, Any] | None = None
    mesh_id: str | None = None

    with _budget_scope(active_budget):
        try:
            active_budget.check("c3 setup")
            comp, mesh_id = _setup_and_mesh(
                data_ws=data_ws, project_id=project_id, version_id=version_id,
                geometry=geometry_spec(10.0, 10.0), label="c3_deen_iate", blocks=[15, 15, 55],
            )
            u_gas = SUPERFICIAL_GAS_M_S * (0.15 * 0.15) / (0.5 * 0.03 * 0.03)
            base_vals = {
                "solver_mode": "twoPhaseEulerFoam",
                "diameter_model": "IATE",
                "iate_convection_scheme": scheme,
                "gravity_m_s2": [0.0, 0.0, -9.81],
                "bubble_diameter_m": 0.004,
                **CLOSURES,
                "operating_temp_k": 293.15,
                "inlet_alpha_gas": 0.5,
                "inlet_gas_velocity_m_s": round(u_gas, 6),
                "inlet_liquid_velocity_m_s": 0.0,
                "initial_liquid_fill_fraction": round(LIQUID_HEIGHT_M / 0.55, 6),
                "end_time_s": 40.0,
                "averaging_start_s": 15.0,
                "write_interval_s": 1.0,
                "delta_t_s": 1e-4,
                "max_delta_t_s": 0.02,
                "n_outer_correctors": 1,
                "n_correctors": 3,
                "processors": args.processors,
                "wall_seconds": int(args.timeout_s),
                "memory_mb": MEMORY_LIMIT_MB,
                "log_mb": int(args.log_mb),
                "disk_mb": int(args.disk_mb),
            }
            for step, overrides in C3_STEPS:
                call_timeout = active_budget.next_call_timeout_s(args.timeout_s, context=f"c3 {step}")
                detail, case_dir = _run_cfd(
                    project_id=project_id, version_id=version_id, component=comp, mesh_id=mesh_id,
                    values={**base_vals, **overrides}, timeout_s=call_timeout,
                )
                evaluation = _check_euler_run(detail, case_dir, end_time_s=40.0, check_deen_bands=True)
                history.append({
                    "step": step,
                    "settings_overrides": dict(overrides),
                    **{key: evaluation[key] for key in (
                        "state", "passed", "checks", "alpha_min", "final_time_s", "obs", "run_identifiers",
                        "failure_reasons", "observable_errors", "termination",
                    )},
                })
                if evaluation["passed"]:
                    break
        except SuiteBudgetExhausted as exc:
            ctx = exc.active_context if isinstance(exc.active_context, Mapping) else None
            out = {
                "passed": False,
                "partial": True,
                "used_step": None,
                "failed_at": step,
                "convection_scheme": scheme,
                "stopped_reason": "suite_budget_exhausted",
                "error": _sanitize_text(str(exc)),
                "budget": active_budget.snapshot(),
                "history": history,
            }
            out["run_identifiers"] = {
                "run_id": None,
                "component_id": comp.get("id") if comp else None,
                "mesh_run_id": mesh_id,
            }
            out["failure_reasons"] = [_sanitize_text(str(exc))]
            out["observable_errors"] = []
            out["termination"] = {"state": "not_started", "active": False,
                                  "limit": {"name": "suite_budget_s", "value": active_budget.overall_budget_s}}
            if ctx is not None:
                key = "active_mesh" if ctx.get("kind") == "mesh" else "active_run"
                out[key] = _sanitize_json_value(ctx, max_items=64)
                out["run_identifiers"] = ctx.get("identifiers") or out["run_identifiers"]
                out["failure_reasons"] = ctx.get("failure_reasons", out["failure_reasons"])
                out["observable_errors"] = ctx.get("observable_errors", [])
                out["termination"] = ctx.get("termination") or out["termination"]
                if ctx.get("limitations"):
                    out["limitations"] = _sanitize_text_list(ctx["limitations"])
            return out

    decisive = history[0]
    passed = decisive["passed"]
    out = {
        "passed": passed,
        "partial": False,
        "used_step": decisive["step"] if passed else None,
        "convection_scheme": scheme,
        "run_identifiers": decisive["run_identifiers"],
        "termination": decisive["termination"],
        "history": history,
    }
    if not passed:
        sources_off_passed = history[-1]["passed"]
        out.update({
            "failed_at": decisive["step"],
            "failure_reasons": decisive["failure_reasons"],
            "observable_errors": decisive["observable_errors"],
            "sources_off_passed": sources_off_passed,
            "diagnosis": (
                "only the sources-off diagnosis run passed; this is not a pass of criterion 3"
                if sources_off_passed else "the sources-off diagnosis run also failed"
            ),
        })
    return out


def _git_head() -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], check=False, cwd=ROOT, capture_output=True,
                          text=True).stdout.strip()


def _generation_fingerprint() -> str:
    """Digest of the code and tool registry that turn digested settings into written fields."""
    workspaces = ROOT / "backend/app/modules/workspaces"
    files = {
        path.relative_to(ROOT).as_posix(): path
        for path in (
            *(ROOT / "backend/app/modules/bluecad").rglob("*.py"),
            *(workspaces / name for name in ("design_components.py", "design_mesh.py", "design_generic_cfd.py")),
        )
    }
    if registry := os.environ.get("JARVISOS_BLUECAD_TOOL_REGISTRY"):
        files["tool_registry"] = Path(registry)
    digest = hashlib.sha256()
    for name, path in sorted(files.items()):
        digest.update(f"{name}\0{hashlib.sha256(path.read_bytes()).hexdigest()}\n".encode())
    return f"sha256:{digest.hexdigest()}"


def _current_mesh(project_id: str, version_id: str, component: Mapping[str, Any], mesh_id: str) -> dict[str, Any]:
    from app.modules.workspaces.design_mesh import get_component_mesh_run

    run = get_component_mesh_run(project_id, version_id, component["id"], mesh_id)
    return {
        "candidate_digest": run.get("candidate_digest"),
        "mesh_setup_digest": run.get("setup_digest"),
        "cells": (run.get("mesh") or {}).get("cells"),
    }


def _nominal_run_values(
    values: Mapping[str, Any], *, timeout_s: float, budget: SuiteBudget | None,
) -> dict[str, Any]:
    """Use stable native limits; remaining time is enforced by the poll deadline."""
    result = dict(values)
    if "wall_seconds" in result:
        ceiling = budget.per_call_ceiling_s if budget is not None else timeout_s
        if budget is not None and budget.overall_budget_s is not None:
            ceiling = min(ceiling, budget.overall_budget_s)
        result["wall_seconds"] = max(int(MIN_SOLVER_WALL_SECONDS), int(min(float(result["wall_seconds"]), ceiling)))
    return result


def _expected_setup_digest(
    values: Mapping[str, Any], *, timeout_s: float | None = None, budget: SuiteBudget | None = None,
) -> str:
    """The run setup digest the current code gives the settings ``_run_cfd`` would save."""
    from app.modules.bluecad.cfd_pipe.generic_flow_settings import (
        admit_generic_flow_settings,
    )

    native = _nominal_run_values(values, timeout_s=timeout_s, budget=budget) if timeout_s is not None else values
    return admit_generic_flow_settings(native, {key: "user" for key in native}).setup_digest


def _complete_plane(plane: Any) -> bool:
    return isinstance(plane, Mapping) and "central_d32_m" in plane and "half_window_rel_diff" in plane


def _case_complete(case_dir: Path, settings: Mapping[str, Any]) -> bool:
    """True when the case still holds its mesh and every write of the averaging window."""
    from app.modules.bluecad.cfd_pipe.euler_euler_execution import _numeric_dir

    if not (case_dir / "constant" / "polyMesh" / "points").is_file():
        return False
    start, end = float(settings["averaging_start_s"]), float(settings["end_time_s"])
    interval = float(settings["write_interval_s"])
    if not (math.isfinite(start) and math.isfinite(end) and math.isfinite(interval) and interval > 0.0):
        return False
    steps = round((end - start) / interval)
    if steps < 1 or not math.isclose(start + steps * interval, end, abs_tol=1e-7):
        return False
    tol = _window_write_tol(settings)
    written = [
        t for path in case_dir.iterdir()
        if (t := _numeric_dir(path)) is not None and start - tol <= t <= end + tol
        and (path / "alpha.air").is_file() and (path / "d.air").is_file()
    ]
    return all(any(math.isclose(t, start + index * interval, abs_tol=tol) for t in written)
               for index in range(steps + 1))


def _c4_case_error(case: Path, settings: Mapping[str, Any]) -> str | None:
    """Report missing writes and invalid native IATE fields before using a plane."""
    if not _case_complete(case, settings):
        return "incomplete averaging window"
    from app.modules.bluecad.cfd_pipe.euler_euler_execution import (
        validate_iate_written_fields,
    )
    from app.modules.bluecad.cfd_pipe.generic_flow_settings import (
        admit_generic_flow_settings,
    )
    from app.modules.bluecad.cfd_pipe.mesh_reading import read_polymesh

    mesh = read_polymesh(case / "constant" / "polyMesh")
    admitted = admit_generic_flow_settings(settings, {key: "user" for key in settings}).values
    errors = validate_iate_written_fields(
        case, mesh, "inlet", (float(admitted["iate_d_min_m"]), float(admitted["iate_d_max_m"]))
    )
    return f"invalid IATE fields: {_sanitize_text(errors[0])}" if errors else None


class ResumeSource:
    """Read-only view of an earlier suite's Criterion 4 runs, matched by three digests and the generation code."""

    _ID_RE = re.compile(r"[A-Za-z0-9_-]+")
    _DIGESTS = ("candidate_digest", "mesh_setup_digest", "setup_digest")

    def __init__(self, evidence: Path, data_root: Path | None = None) -> None:
        checkpoint = json.loads((evidence / "c4_checkpoint.json").read_text(encoding="utf-8"))
        summary_path = evidence / "summary.json"
        summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
        if not isinstance(checkpoint, dict) or not isinstance(summary, dict):
            raise TypeError("checkpoint and summary must be JSON objects")
        self.name = evidence.name
        self.head = str(checkpoint.get("head") or summary.get("head") or "unknown")
        recorded = checkpoint.get("data_root") or summary.get("data_root")
        self.data_roots = [Path(root) for root in (recorded, data_root) if root]
        self._runs: dict[tuple[str, ...], dict[str, Any]] = {}
        self._positions: dict[tuple[Any, int], Mapping[str, Any]] = {}
        trials = [(trial, True) for trial in checkpoint.get("completed_trials") or []]
        if isinstance(checkpoint.get("active_trial"), Mapping):
            trials.append((checkpoint["active_trial"], False))
        for trial, completed in trials:
            iterations = trial.get("fit_iterations") or []
            for index, record in enumerate(iterations):
                self._positions[(trial.get("trial_id"), index)] = record
                if record.get("data_root"):
                    self.data_roots.append(Path(record["data_root"]))
                ids = record.get("identifiers") or {}
                digests = tuple(ids.get(name) for name in self._DIGESTS)
                if not all(digests):
                    continue
                last = completed and index == len(iterations) - 1
                entry = {
                    "record": record,
                    "completed_at": trial.get("completed_at") if last else None,
                    "plane_070": (trial.get("measured") or {}).get("plane_070") if last else None,
                }
                if digests not in self._runs or last:
                    self._runs[digests] = entry
        self.data_roots = list(dict.fromkeys(root.resolve() for root in self.data_roots))

    def recorded_plane_070(self, record: Mapping[str, Any]) -> Mapping[str, Any] | None:
        ids = record.get("identifiers") or {}
        entry = self._runs.get(tuple(ids.get(name) for name in self._DIGESTS))
        return entry["plane_070"] if entry else None

    def _why_not(self, trial_id: str, iteration: int, digests: Sequence[str], settings: Mapping[str, Any]) -> str:
        old = self._positions.get((trial_id, iteration))
        if old is None:
            return "no finished run is recorded for this iteration"
        ids = old.get("identifiers") or {}
        differs = [
            label for label, name, now in zip(
                ("candidate", "mesh setup", "run setup"), self._DIGESTS, digests, strict=True)
            if ids.get(name) != now
        ]
        was, now_values = old.get("settings") or {}, _sanitize_json_value(settings, max_items=64)
        changed = sorted(key for key in set(was) | set(now_values) if was.get(key) != now_values.get(key))
        reason = f"{', '.join(differs) or 'recorded'} digest differs"
        return f"{reason} (settings: {', '.join(changed)})" if changed else reason

    def _find_case(self, record: Mapping[str, Any]) -> tuple[Path | None, Path | None]:
        ids = record.get("identifiers") or {}
        component_id, run_id = ids.get("component_id"), ids.get("run_id")
        if not all(isinstance(item, str) and self._ID_RE.fullmatch(item) for item in (component_id, run_id)):
            return None, None
        own = [Path(record["data_root"])] if record.get("data_root") else []
        for root in (*own, *self.data_roots):
            for case in sorted(root.glob(f"workspaces/*/design_cfd_runs/{component_id}/{run_id}/case")):
                return case, root
        return None, None

    def reuse(
        self,
        *,
        trial_id: str,
        iteration: int,
        digests: tuple[str, str, str],
        settings: Mapping[str, Any],
        d_slice: float,
        cells: int | None,
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Return the reusable run for these digests, or ``None`` and why it has to be run again."""
        entry = self._runs.get(digests)
        if entry is None:
            return None, self._why_not(trial_id, iteration, digests, settings)
        record = entry["record"]
        if record.get("state") != "finished":
            return None, f"the recorded run did not finish (state {record.get('state')})"
        if record.get("failure_reasons") or record.get("observable_errors"):
            return None, "the recorded run has failure reasons or observable errors"
        if record.get("generation") != _generation_fingerprint():
            return None, "the generation code or tool registry differs from the recorded run, or was not recorded"
        case, root = self._find_case(record)
        if case is None:
            return None, "the case is not retained; written fields cannot be validated"
        try:
            case_error = _c4_case_error(case, settings)
            if case_error:
                return None, f"the retained case has an {case_error}" if case_error.startswith("incomplete") else f"the retained case has {case_error}"
            plane_020 = _plane_d32(
                case, PRADES_PLANE_020_M, d_slice,
                float(settings["averaging_start_s"]), float(settings["end_time_s"]),
                time_tol=_window_write_tol(settings),
            )
        except (OSError, ValueError, KeyError, IndexError) as exc:
            return None, f"the retained case cannot be validated: {_sanitize_text(str(exc))}"
        data_root = record.get("data_root") or (str(root) if root else None) or (
            str(self.data_roots[0]) if self.data_roots else None)
        reused = {
            **{key: value for key, value in record.items() if key != "rerun_reason"},
            "plane_020": _sanitize_json_value(plane_020),
            "cells": record.get("cells") or cells,
            "head": record.get("head") or self.head,
            "data_root": data_root,
            "reused_from": {"evidence": self.name, "head": self.head},
            "fields_from": "retained_case",
            "trial_completed_at": entry["completed_at"],
        }
        return {
            "record": reused,
            "case_dir": case,
            "plane_020": plane_020,
            "plane_070": entry["plane_070"] if _complete_plane(entry["plane_070"]) else None,
        }, None


def _next_diameter_guess(
    history: Sequence[tuple[float, float]],
    target_020: float,
    d_min: float = 1e-4,
    d_max: float = 0.01,
) -> float:
    """Compute the next ``bubble_diameter_m`` guess from ``(d_in, d_020)`` pairs."""
    d_curr, y_curr = history[-1]
    below = [(d, y) for d, y in history if y <= target_020]
    above = [(d, y) for d, y in history if y >= target_020]
    if len(history) >= 2:
        d_prev, y_prev = history[-2]
        if abs(y_curr - y_prev) > 1e-12:
            secant = d_curr + (target_020 - y_curr) * (d_curr - d_prev) / (y_curr - y_prev)
            if below and above:
                lo = max(d for d, _ in below)
                hi = min(d for d, _ in above)
                if lo < secant < hi:
                    return float(round(min(max(secant, d_min), d_max), 7))
                return float(round(min(max(0.5 * (lo + hi), d_min), d_max), 7))
            if d_min <= secant <= d_max:
                return float(round(secant, 7))
    if below and above:
        lo = max(d for d, _ in below)
        hi = min(d for d, _ in above)
        return float(round(min(max(0.5 * (lo + hi), d_min), d_max), 7))
    scaled = d_curr * (target_020 / y_curr) if y_curr > 0 else d_curr
    return float(round(min(max(scaled, d_min), d_max), 7))


def _fit_stops_at(
    pairs: Sequence[tuple[float, float]],
    iteration: int,
    max_iters: int,
    d_in: float,
    d_020: float | None,
    target_020: float,
    d_min: float,
    d_max: float,
) -> bool:
    """Whether the fit ends on this iteration, which then also needs the 0.70 m plane."""
    if d_020 is None or target_020 <= 0 or abs(d_020 - target_020) / target_020 <= 0.01 or iteration == max_iters - 1:
        return True
    return _next_diameter_guess([*pairs, (d_in, d_020)], target_020, d_min=d_min, d_max=d_max) == d_in


def _fit_inlet_diameter(
    *,
    project_id: str,
    version_id: str,
    component: dict[str, Any],
    mesh_id: str,
    base_settings: Mapping[str, Any],
    target_020: float,
    d_slice: float,
    timeout_s: float,
    max_iters: int = 6,
    on_iteration: Callable[[dict[str, Any]], None] | None = None,
    on_active_iteration: Callable[[dict[str, Any]], None] | None = None,
    budget: SuiteBudget | None = None,
    lookup: Callable[[int, Mapping[str, Any]], tuple[dict[str, Any] | None, str | None]] | None = None,
    record_meta: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Adjust ``bubble_diameter_m`` until 0.20 m central ``d32`` matches ``target_020`` within 1%."""
    d_min = float(base_settings.get("iate_d_min_m", 1e-4))
    d_max = float(base_settings.get("iate_d_max_m", 0.01))
    d_guess = float(round(min(max(target_020, d_min), d_max), 7))
    start = float(base_settings["averaging_start_s"])
    end = float(base_settings["end_time_s"])
    history: list[dict[str, Any]] = []
    pairs: list[tuple[float, float]] = []

    detail: dict[str, Any] = {}
    case_dir = Path()
    p020: dict[str, Any] | None = None
    rel_err: float | None = None
    executed_d = d_guess
    active_budget = budget or _ACTIVE_BUDGET.get()
    comp_id = str(component.get("id") or "") or None

    def result(converged: bool) -> dict[str, Any]:
        last = history[-1]
        return {
            "converged": converged, "detail": detail, "case_dir": case_dir,
            "bubble_diameter_m": executed_d, "plane_020": p020, "rel_err_020": rel_err,
            "history": history,
            "run_identifiers": last["identifiers"],
            "failure_reasons": last["failure_reasons"],
            "observable_errors": last["observable_errors"],
            "termination": last["termination"],
        }

    for iteration in range(max_iters):
        executed_d = d_guess
        vals = {**base_settings, "bubble_diameter_m": executed_d}
        clean_vals = _sanitize_json_value(vals, max_items=64)
        base_ids = {
            "run_id": None,
            "component_id": _sanitize_opt_str(comp_id),
            "mesh_run_id": _sanitize_opt_str(mesh_id),
            "setup_digest": None,
            "candidate_digest": None,
            "mesh_setup_digest": None,
        }
        hit: dict[str, Any] | None = None
        rerun_reason: str | None = None
        if lookup is not None:
            hit, rerun_reason = lookup(iteration, vals)
            if (hit is not None and hit["case_dir"] is None and hit["plane_070"] is None
                    and _fit_stops_at(pairs, iteration, max_iters, executed_d, hit["plane_020"]["central_d32_m"],
                                      target_020, d_min, d_max)):
                hit, rerun_reason = None, "the case is not retained and the 0.70 m plane was not recorded"
        if hit is not None:
            iter_record = {**hit["record"], "iter": iteration}
            termination = iter_record.get("termination") or {}
            detail = {
                "state": iter_record["state"], "status": iter_record.get("status"),
                "observables": iter_record.get("obs") or {},
                "started_at": termination.get("started_at"), "finished_at": termination.get("finished_at"),
                "coverage": {"scope": {"domain": {"cells": iter_record.get("cells")}}},
            }
            case_dir = hit["case_dir"] or Path()  # never read when the case is gone
            p020 = hit["plane_020"]
            reasons = list(iter_record.get("failure_reasons") or [])
        else:
            if on_active_iteration is not None:
                on_active_iteration({
                    "iter": iteration,
                    "bubble_diameter_m": executed_d,
                    "settings": clean_vals,
                    "identifiers": base_ids,
                    "started_at": _utc_now(),
                })
            try:
                if active_budget is not None:
                    call_timeout = active_budget.next_call_timeout_s(
                        timeout_s, context=f"fit iteration {iteration}"
                    )
                else:
                    call_timeout = float(timeout_s)
                detail, case_dir = _run_cfd(
                    project_id=project_id, version_id=version_id, component=component, mesh_id=mesh_id,
                    values=vals, timeout_s=call_timeout,
                )
            except SuiteBudgetExhausted as exc:
                if exc.active_context is None:
                    fallback_ctx = {
                        "kind": "generic_flow",
                        "active": False,
                        "state": "not_started",
                        "stop_requested": False,
                        "limitations": [],
                        "identifiers": base_ids,
                        "settings": clean_vals,
                        "failure_reasons": [_sanitize_text(str(exc))],
                        "observable_errors": [],
                        "termination": {
                            "state": "not_started",
                            "active": False,
                            "message": _sanitize_opt_str(str(exc)),
                            "limit": (
                                {"name": "suite_budget_s", "value": active_budget.overall_budget_s}
                                if active_budget is not None
                                else None
                            ),
                        },
                    }
                    raise SuiteBudgetExhausted(str(exc), active_context=fallback_ctx) from exc
                raise
            diag = _extract_run_diagnostics(
                detail,
                component_id=comp_id,
                mesh_id=mesh_id,
            )
            finished = detail.get("state") == "finished"
            reasons = list(diag["failure_reasons"])
            p020 = None
            if finished and not reasons and not diag["observable_errors"]:
                try:
                    case_error = _c4_case_error(case_dir, vals)
                    if case_error is None:
                        p020 = _plane_d32(case_dir, PRADES_PLANE_020_M, d_slice, start, end,
                                          time_tol=_window_write_tol(vals))
                    else:
                        reasons = _sanitize_text_list([*reasons, f"c4_case:{case_error}"])
                except (OSError, ValueError, KeyError, IndexError) as exc:
                    reasons = _sanitize_text_list([*reasons, f"c4_case:{_sanitize_text(str(exc))}"])
            if p020 is not None and p020["central_d32_m"] is None and p020.get("slab_reason"):
                reasons = _sanitize_text_list([*reasons, f"plane_020:{p020['slab_reason']}"])
            iter_record = {
                "iter": iteration,
                "bubble_diameter_m": executed_d,
                "settings": clean_vals,
                "identifiers": diag["run_identifiers"],
                "state": diag["termination"]["state"],
                "status": diag["termination"]["status"],
                "failure_reasons": reasons,
                "observable_errors": diag["observable_errors"],
                "termination": diag["termination"],
                "plane_020": _sanitize_json_value(p020),
                "obs": _sanitize_json_value(detail.get("observables") or {}),
                "cells": ((detail.get("coverage") or {}).get("scope") or {}).get("domain", {}).get("cells"),
                "checkpointed_at": _utc_now(),
                **(record_meta or {}),
            }
            if rerun_reason is not None:
                iter_record["rerun_reason"] = rerun_reason
        d_020 = p020["central_d32_m"] if p020 else None
        rel_err = abs(d_020 - target_020) / target_020 if (d_020 is not None and target_020 > 0) else None
        iter_record["d32_020_m"] = d_020
        iter_record["rel_err_020"] = rel_err
        iter_record["failure_reasons"] = reasons
        history.append(iter_record)
        if on_iteration is not None:
            on_iteration(iter_record)
        if d_020 is None or rel_err is None or reasons or iter_record.get("observable_errors"):
            return result(False)
        if rel_err <= 0.01:
            return result(True)
        pairs.append((executed_d, d_020))
        next_guess = _next_diameter_guess(pairs, target_020, d_min=d_min, d_max=d_max)
        if next_guess == executed_d:
            break
        d_guess = next_guess

    return result(False)


def _criterion4_flow_verdict(
    *,
    flow: int,
    target_070: float,
    fit_base_ok: bool,
    fit_fine_ok: bool,
    p070_base: Mapping[str, Any] | None,
    p070_fine: Mapping[str, Any] | None,
    control_d32_070: float | None,
    control_fit_ok: bool,
    sensitivities: Mapping[str, Mapping[str, Any]] | None,
) -> dict[str, Any]:
    """Evaluate Spec 507 Criterion 4 3-way verdict: ``pass``, ``miss``, or ``does not decide``."""
    lo = target_070 * (1.0 - PRADES_BAND_REL)
    hi = target_070 * (1.0 + PRADES_BAND_REL)
    d_b = p070_base.get("central_d32_m") if p070_base else None
    d_f = p070_fine.get("central_d32_m") if p070_fine else None
    hw_b = p070_base.get("half_window_rel_diff") if p070_base else None
    hw_f = p070_fine.get("half_window_rel_diff") if p070_fine else None
    steady_b = hw_b is not None and hw_b < 0.03
    steady_f = hw_f is not None and hw_f < 0.03
    mesh_rel_diff = abs(d_f - d_b) / d_f if (d_b is not None and d_f) else None
    mesh_close = mesh_rel_diff is not None and mesh_rel_diff < 0.03
    both_inside = bool(d_b is not None and d_f is not None and lo <= d_b <= hi and lo <= d_f <= hi)
    both_outside_same_side = bool(
        d_b is not None and d_f is not None and ((d_b < lo and d_f < lo) or (d_b > hi and d_f > hi))
    )
    control_inside_band = bool(control_d32_070 is not None and lo <= control_d32_070 <= hi)
    sensitivity_required = flow == 40 or d_b is None or (
        target_070 * (1 - 2 * PRADES_BAND_REL) <= d_b
        <= target_070 * (1 + 2 * PRADES_BAND_REL)
    )
    sensitivity_exceeds_half_band = bool(
        sensitivities
        and any(
            (not s.get("fit_converged"))
            or s.get("rel_shift_from_base") is None
            or s["rel_shift_from_base"] > 0.03
            for s in sensitivities.values()
        )
    )

    if not (fit_base_ok and fit_fine_ok):
        verdict, reason = "does not decide", "0.20 m fit did not converge within 1%"
    elif d_b is None or d_f is None:
        verdict, reason = "does not decide", "0.70 m d32 unavailable"
    elif not (steady_b and steady_f):
        verdict, reason = "does not decide", "half-window relative drift >= 3%"
    elif not control_fit_ok or control_d32_070 is None:
        verdict, reason = "does not decide", "sources-off control failed or unavailable"
    elif flow == 40 and control_inside_band:
        verdict, reason = "does not decide", "40 L/min sources-off control landed inside band or failed"
    elif sensitivity_required and (not sensitivities or len(sensitivities) != 5):
        verdict, reason = "does not decide", "required open-assumption sensitivities unavailable"
    elif both_outside_same_side:
        if sensitivity_exceeds_half_band:
            verdict, reason = "does not decide", "open-assumption sensitivity moved d32 by > 3%"
        else:
            verdict, reason = "miss", "both meshes outside band on the same side"
    elif not mesh_close:
        verdict, reason = "does not decide", "base/fine mesh difference >= 3%"
    elif both_inside:
        if sensitivity_exceeds_half_band:
            verdict, reason = "does not decide", "open-assumption sensitivity moved d32 by > 3%"
        else:
            verdict, reason = "pass", "both meshes in band with < 3% mesh diff and steady/control/sensitivity checks met"
    else:
        verdict, reason = "does not decide", "mixed-mesh result (not both inside or both outside on same side)"

    return {
        "verdict": verdict,
        "reason": reason,
        "band_m": [lo, hi],
        "mesh_rel_diff": mesh_rel_diff,
        "steady_ok": steady_b and steady_f,
        "control_inside_band": control_inside_band,
        "sensitivity_exceeds_half_band": sensitivity_exceeds_half_band,
    }


def _prades_base_settings(
    flow: float,
    args: argparse.Namespace,
    *,
    inlet_alpha: float = 0.5,
    sparger_side_m: float = 0.20,
    liquid_level_m: float = 0.74,
) -> dict[str, Any]:
    """Build Spec 507 Criterion 4 run settings for a Prades-Mateu condition."""
    use_pinned = (
        flow in PRADES_INLET_VELOCITIES
        and inlet_alpha == 0.5
        and sparger_side_m == 0.20
        and liquid_level_m == 0.74
    )
    u_in = (
        PRADES_INLET_VELOCITIES[int(flow)]
        if use_pinned
        else round(_prades_inlet_velocity(
            flow, inlet_alpha=inlet_alpha, sparger_side_m=sparger_side_m, liquid_level_m=liquid_level_m,
        ), 6)
    )
    fill_frac = round((PRADES_SPARGER_TOP_M + liquid_level_m) / PRADES_COL_HEIGHT_M, 6)
    return {
        "solver_mode": "twoPhaseEulerFoam",
        "diameter_model": "IATE",
        "iate_convection_scheme": "upwind",
        "gravity_m_s2": [0.0, 0.0, -9.81],
        "bubble_diameter_m": PRADES_DATA.get(int(flow), {}).get("d32_020_mm", 2.5) / 1000.0,
        **CLOSURES,
        "operating_temp_k": 286.15,
        "liquid_rho0_kg_m3": 999.4,
        "liquid_mu_pa_s": 1.20e-3,
        "surface_tension_n_m": 0.0738,
        "inlet_alpha_gas": inlet_alpha,
        "inlet_gas_velocity_m_s": u_in,
        "initial_liquid_fill_fraction": fill_frac,
        "end_time_s": 60.0,
        "averaging_start_s": 20.0,
        "write_interval_s": 0.5,
        "delta_t_s": 1e-4,
        "max_delta_t_s": 0.02,
        "n_outer_correctors": 1,
        "n_correctors": 3,
        "processors": args.processors,
        "wall_seconds": int(args.timeout_s),
        "memory_mb": MEMORY_LIMIT_MB,
        "log_mb": int(args.log_mb),
        "disk_mb": int(args.disk_mb),
    }


def _suite_outcome(results: Mapping[str, Any]) -> str:
    """Outcome of a suite that ran to completion: a recorded miss is not a failure to run."""
    failed = {key: value for key, value in results.items() if not value.get("passed")}
    if not failed:
        return "completed_pass"
    for key, value in failed.items():
        if key == "criterion_4":
            if any(flow.get("verdict") == "miss" for flow in (value.get("flows") or {}).values()):
                return "completed_miss"
        elif key == "criterion_2":
            attributions = {run["verdict"].get("attribution") for run in value.get("runs") or []}
            if attributions & {"missing_term_1_0", "textbook_1_3", "none_matched"}:
                return "completed_miss"
        else:
            return "completed_miss"
    return "completed_undecided"


def _run_c4(
    project_id: str,
    version_id: str,
    data_ws: str,
    args: argparse.Namespace,
    *,
    include_other_flows: bool = True,
    checkpoint_path: Path | None = None,
    on_checkpoint: Callable[[dict[str, Any]], None] | None = None,
    budget: SuiteBudget | None = None,
    resume: ResumeSource | None = None,
) -> dict[str, Any]:
    """Run Spec 507 Criterion 4 on Prades-Mateu et al. (2025) with fitting, controls, sensitivities, and GCI."""
    active_budget = _resolve_budget(args, budget)
    mesh_overrides = {"surfaceLevel": [0, 0], "padding_fraction": 0.016646}
    completed_trials: list[dict[str, Any]] = []
    verdicts: dict[int, dict[str, Any]] = {}
    other_flows: dict[int, dict[str, Any]] = {}
    head = _git_head()
    generation = _generation_fingerprint()
    data_root = os.environ.get("JARVISOS_DATA_ROOT")
    checkpoint_state: dict[str, Any] = {
        "spec": "507",
        "criterion": "criterion_4",
        "status": "in_progress",
        "partial": True,
        "passed": False,
        "outcome": "incomplete",
        "head": head,
        "generation": generation,
        "data_root": data_root,
        "updated_at": _utc_now(),
        "completed_trials": completed_trials,
        "active_trial": None,
        "flows": verdicts,
        "other_flows": other_flows,
        "budget": active_budget.snapshot(),
        "error": None,
    }
    resume_record: dict[str, Any] | None = None
    if resume is not None:
        resume_record = {
            "from": resume.name,
            "source_head": resume.head,
            "heads": [head],
            "reused_iterations": 0,
            "reused_trials": [],
            "rerun": [],
        }
        checkpoint_state["resume"] = resume_record

    def flush_checkpoint() -> None:
        checkpoint_state["updated_at"] = _utc_now()
        checkpoint_state["budget"] = active_budget.snapshot()
        if checkpoint_path is not None:
            _atomic_write_json(checkpoint_path, checkpoint_state)
        if on_checkpoint is not None:
            on_checkpoint(_sanitize_json_value(checkpoint_state, max_items=256))

    def _merge_active_trial_ctx(ctx: Mapping[str, Any]) -> None:
        trial = checkpoint_state.get("active_trial")
        if not isinstance(trial, dict):
            return
        if isinstance(ctx.get("identifiers"), Mapping):
            trial["identifiers"] = {**dict(trial.get("identifiers") or {}), **dict(ctx["identifiers"])}
        if isinstance(ctx.get("settings"), Mapping):
            trial["settings"] = dict(ctx["settings"])
        if ctx.get("failure_reasons") is not None:
            trial["failure_reasons"] = _sanitize_text_list(ctx.get("failure_reasons"))
        if ctx.get("observable_errors") is not None:
            trial["observable_errors"] = _sanitize_text_list(ctx.get("observable_errors"))
        if isinstance(ctx.get("termination"), Mapping):
            trial["termination"] = dict(ctx["termination"])
        if ctx.get("limitations"):
            trial["limitations"] = _sanitize_text_list(ctx["limitations"])
        active_iter = trial.get("active_iteration")
        if not isinstance(active_iter, dict):
            active_iter = {
                "iter": len(trial.get("fit_iterations") or []),
                "bubble_diameter_m": (trial.get("settings") or {}).get("bubble_diameter_m"),
                "started_at": trial.get("started_at"),
            }
            trial["active_iteration"] = active_iter
        active_iter["identifiers"] = dict(trial.get("identifiers") or {})
        if isinstance(trial.get("settings"), Mapping):
            active_iter["settings"] = dict(trial["settings"])
            if trial["settings"].get("bubble_diameter_m") is not None:
                active_iter["bubble_diameter_m"] = trial["settings"]["bubble_diameter_m"]
        active_iter["failure_reasons"] = list(trial.get("failure_reasons") or [])
        active_iter["observable_errors"] = list(trial.get("observable_errors") or [])
        if isinstance(trial.get("termination"), Mapping):
            active_iter["termination"] = dict(trial["termination"])
        if ctx.get("limitations"):
            active_iter["limitations"] = _sanitize_text_list(ctx["limitations"])

    def on_active_run(payload: dict[str, Any]) -> None:
        if payload.get("kind") == "mesh":
            if payload.get("active") is False and payload.get("state") == "finished":
                checkpoint_state.pop("active_mesh", None)
            else:
                checkpoint_state["active_mesh"] = payload
            if payload.get("limitations"):
                checkpoint_state["limitations"] = _sanitize_text_list(payload["limitations"])
            flush_checkpoint()
            return
        if checkpoint_state.get("active_trial") is not None:
            _merge_active_trial_ctx(payload)
            flush_checkpoint()

    def _apply_interruption_context(exc: BaseException, *, stopped_reason: str) -> None:
        ctx = getattr(exc, "active_context", None)
        if isinstance(ctx, Mapping):
            if ctx.get("kind") == "mesh":
                checkpoint_state["active_mesh"] = _sanitize_json_value(ctx, max_items=64)
            else:
                checkpoint_state["active_run"] = _sanitize_json_value(ctx, max_items=64)
                _merge_active_trial_ctx(ctx)
            if ctx.get("limitations"):
                checkpoint_state["limitations"] = _sanitize_text_list(ctx["limitations"])
        trial = checkpoint_state.get("active_trial")
        if isinstance(trial, dict) and trial.get("termination") is None:
            term_state = "interrupted" if isinstance(exc, KeyboardInterrupt) else stopped_reason
            term: dict[str, Any] = {
                "state": term_state,
                "message": _sanitize_opt_str(f"{type(exc).__name__}: {exc}") or stopped_reason,
            }
            if isinstance(exc, SuiteBudgetExhausted):
                term["limit"] = {"name": "suite_budget_s", "value": active_budget.overall_budget_s}
            trial["termination"] = term
            if isinstance(trial.get("active_iteration"), dict) and trial["active_iteration"].get("termination") is None:
                trial["active_iteration"]["termination"] = dict(term)

    def run_fitted_trial(
        *,
        trial_id: str,
        flow: int,
        role: str,
        variant: str | None,
        component: dict[str, Any],
        mesh_id: str,
        settings: Mapping[str, Any],
        target_020: float,
        d_slice: float,
        d_base_070: float | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        active_trial: dict[str, Any] = {
            "trial_id": trial_id,
            "flow": flow,
            "role": role,
            "variant": variant,
            "identifiers": {
                "run_id": None,
                "component_id": _sanitize_opt_str(component.get("id")),
                "mesh_run_id": _sanitize_opt_str(mesh_id),
                "setup_digest": None,
                "candidate_digest": None,
                "mesh_setup_digest": None,
            },
            "settings": _sanitize_json_value(settings, max_items=64),
            "failure_reasons": [],
            "observable_errors": [],
            "termination": None,
            "started_at": _utc_now(),
            "active_iteration": None,
            "fit_iterations": [],
        }
        checkpoint_state["active_trial"] = active_trial

        def on_active_iter(active_iter: dict[str, Any]) -> None:
            active_trial["active_iteration"] = active_iter
            if isinstance(active_iter.get("settings"), Mapping):
                active_trial["settings"] = dict(active_iter["settings"])
            if isinstance(active_iter.get("identifiers"), Mapping):
                active_trial["identifiers"] = {**active_trial["identifiers"], **dict(active_iter["identifiers"])}
            active_trial["failure_reasons"] = []
            active_trial["observable_errors"] = []
            active_trial["termination"] = None

        def on_iter(iter_record: dict[str, Any]) -> None:
            # Code edited while the suite runs leaves this run's origin unprovable.
            if "reused_from" not in iter_record and _generation_fingerprint() != generation:
                iter_record.pop("generation", None)
            if resume_record is not None:
                if "reused_from" in iter_record:
                    resume_record["reused_iterations"] += 1
                    resume_record["heads"] = sorted({*resume_record["heads"], iter_record["head"]})
                elif "rerun_reason" in iter_record:
                    resume_record["rerun"].append(
                        {"trial_id": trial_id, "iter": iter_record["iter"], "reason": iter_record["rerun_reason"]})
            active_trial["fit_iterations"].append(iter_record)
            active_trial["active_iteration"] = None
            active_trial["identifiers"] = dict(iter_record["identifiers"])
            active_trial["settings"] = dict(iter_record["settings"])
            active_trial["failure_reasons"] = list(iter_record["failure_reasons"])
            active_trial["observable_errors"] = list(iter_record["observable_errors"])
            active_trial["termination"] = dict(iter_record["termination"])
            flush_checkpoint()

        lookup = None
        if resume is not None:
            mesh_now = _current_mesh(project_id, version_id, component, mesh_id)

            def lookup(iteration: int, vals: Mapping[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
                return resume.reuse(
                    trial_id=trial_id,
                    iteration=iteration,
                    digests=(mesh_now["candidate_digest"], mesh_now["mesh_setup_digest"],
                             _expected_setup_digest(vals, timeout_s=args.timeout_s, budget=active_budget)),
                    settings=vals,
                    d_slice=d_slice,
                    cells=mesh_now["cells"],
                )

        fit = _fit_inlet_diameter(
            lookup=lookup,
            record_meta={"head": head, "generation": generation, "data_root": data_root},
            project_id=project_id,
            version_id=version_id,
            component=component,
            mesh_id=mesh_id,
            base_settings=settings,
            target_020=target_020,
            d_slice=d_slice,
            timeout_s=args.timeout_s,
            on_iteration=on_iter,
            on_active_iteration=on_active_iter,
            budget=active_budget,
        )
        detail = fit["detail"]
        final = fit["history"][-1]
        if final.get("fields_from") == "recorded_numbers":
            p070 = resume.recorded_plane_070(final) if resume is not None else None
        elif detail.get("state") == "finished" and not fit["failure_reasons"] and not fit["observable_errors"]:
            try:
                p070 = _plane_d32(fit["case_dir"], PRADES_PLANE_070_M, d_slice, 20.0, 60.0,
                                  time_tol=_window_write_tol(settings))
            except (OSError, ValueError, KeyError, IndexError) as exc:
                fit["failure_reasons"] = _sanitize_text_list([*fit["failure_reasons"], f"plane_070:{_sanitize_text(str(exc))}"])
                final["failure_reasons"] = fit["failure_reasons"]
                active_trial["failure_reasons"] = fit["failure_reasons"]
                p070 = None
        else:
            p070 = None
        d_070 = p070["central_d32_m"] if p070 else None
        rel_shift = abs(d_070 - d_base_070) / d_base_070 if (d_070 is not None and d_base_070) else None
        final_settings = _sanitize_json_value({**settings, "bubble_diameter_m": fit["bubble_diameter_m"]}, max_items=64)
        trial_record: dict[str, Any] = {
            "trial_id": trial_id,
            "flow": flow,
            "role": role,
            "variant": variant,
            "settings": final_settings,
            "identifiers": fit["run_identifiers"],
            "state": detail.get("state"),
            "status": detail.get("status"),
            "failure_reasons": fit["failure_reasons"],
            "observable_errors": fit["observable_errors"],
            "termination": fit["termination"],
            "fit_converged": fit["converged"],
            "fitted_bubble_diameter_m": fit["bubble_diameter_m"],
            "fit_rel_err_020": fit["rel_err_020"],
            "fit_iterations": fit["history"],
            "measured": {
                "plane_020": _sanitize_json_value(fit["plane_020"]),
                "plane_070": _sanitize_json_value(p070),
                "obs": _sanitize_json_value(detail.get("observables") or {}),
            },
            "completed_at": _utc_now(),
        }
        if d_base_070 is not None:
            trial_record["measured"]["rel_shift_from_base"] = rel_shift
        reused = [item for item in fit["history"] if "reused_from" in item]
        if resume_record is not None:
            trial_record["reused_iterations"] = len(reused)
            if "fields_from" in final:
                trial_record["plane_070_from"] = final["fields_from"]
            if len(reused) == len(fit["history"]) and final.get("trial_completed_at"):
                trial_record["reused_from"] = final["reused_from"]
                trial_record["head"] = final["head"]
                trial_record["completed_at"] = final["trial_completed_at"]
                resume_record["reused_trials"].append(trial_id)
        completed_trials.append(trial_record)
        checkpoint_state["active_trial"] = None
        checkpoint_state.pop("active_mesh", None)
        checkpoint_state.pop("active_run", None)
        flush_checkpoint()
        return fit, p070

    with _budget_scope(active_budget), _active_run_scope(on_active_run):
        try:
            active_budget.check("c4 base mesh setup")
            base_comp, base_mesh = _setup_and_mesh(
                data_ws=data_ws, project_id=project_id, version_id=version_id,
                geometry=_prades_geometry(), label="c4_prades_base",
                blocks=PRADES_BASE_BLOCKS, mesh_overrides=mesh_overrides,
            )
            active_budget.check("c4 fine mesh setup")
            fine_comp, fine_mesh = _setup_and_mesh(
                data_ws=data_ws, project_id=project_id, version_id=version_id,
                geometry=_prades_geometry(), label="c4_prades_fine",
                blocks=PRADES_FINE_BLOCKS, mesh_overrides=mesh_overrides,
            )
            sparger_meshes: dict[float, tuple[dict[str, Any], str]] = {}

            def get_sparger_mesh(side_m: float) -> tuple[dict[str, Any], str]:
                if side_m not in sparger_meshes:
                    active_budget.check(f"c4 sparger mesh {side_m:g}")
                    sparger_meshes[side_m] = _setup_and_mesh(
                        data_ws=data_ws, project_id=project_id, version_id=version_id,
                        geometry=_prades_geometry(sparger_side_m=side_m),
                        label=f"c4_prades_sparger_{round(side_m * 100):02d}",
                        blocks=PRADES_BASE_BLOCKS, mesh_overrides=mesh_overrides,
                    )
                return sparger_meshes[side_m]

            def run_sensitivity_set(flow: int, d_base_070: float | None) -> dict[str, dict[str, Any]]:
                target_020 = PRADES_DATA[flow]["d32_020_mm"] / 1000.0
                specs = (
                    ("sparger_side_012", {"sparger_side_m": 0.12}),
                    ("sparger_side_032", {"sparger_side_m": 0.32}),
                    ("liquid_level_072", {"liquid_level_m": 0.72}),
                    ("liquid_level_078", {"liquid_level_m": 0.78}),
                    ("inlet_alpha_007", {"inlet_alpha": 0.07}),
                )
                out: dict[str, dict[str, Any]] = {}
                for name, kw in specs:
                    side = float(kw.get("sparger_side_m", 0.20))
                    comp, mid = (base_comp, base_mesh) if side == 0.20 else get_sparger_mesh(side)
                    settings = _prades_base_settings(
                        flow, args,
                        inlet_alpha=float(kw.get("inlet_alpha", 0.5)),
                        sparger_side_m=side,
                        liquid_level_m=float(kw.get("liquid_level_m", 0.74)),
                    )
                    fit, p070 = run_fitted_trial(
                        trial_id=f"flow_{flow}_sens_{name}",
                        flow=flow,
                        role="sensitivity",
                        variant=name,
                        component=comp,
                        mesh_id=mid,
                        settings=settings,
                        target_020=target_020,
                        d_slice=0.02,
                        d_base_070=d_base_070,
                    )
                    d_sens = p070["central_d32_m"] if p070 else None
                    rel_shift = abs(d_sens - d_base_070) / d_base_070 if (d_sens is not None and d_base_070) else None
                    out[name] = {
                        "state": fit["detail"].get("state"),
                        "run_identifiers": fit["run_identifiers"],
                        "failure_reasons": fit["failure_reasons"],
                        "observable_errors": fit["observable_errors"],
                        "termination": fit["termination"],
                        "fitted_bubble_diameter_m": fit["bubble_diameter_m"],
                        "fit_converged": fit["converged"],
                        "fit_rel_err_020": fit["rel_err_020"],
                        "plane_020": fit["plane_020"],
                        "plane_070": p070,
                        "rel_shift_from_base": rel_shift,
                        "exceeds_half_band": rel_shift is None or rel_shift > 0.03,
                    }
                return out

            for flow in (40, 100):
                target_020 = PRADES_DATA[flow]["d32_020_mm"] / 1000.0
                target_070 = PRADES_DATA[flow]["d32_070_mm"] / 1000.0
                common = _prades_base_settings(flow, args)

                fit_base, p070_base = run_fitted_trial(
                    trial_id=f"flow_{flow}_base",
                    flow=flow,
                    role="base",
                    variant=None,
                    component=base_comp,
                    mesh_id=base_mesh,
                    settings=common,
                    target_020=target_020,
                    d_slice=0.02,
                )
                base_detail = fit_base["detail"]

                fit_fine, p070_fine = run_fitted_trial(
                    trial_id=f"flow_{flow}_fine",
                    flow=flow,
                    role="fine",
                    variant=None,
                    component=fine_comp,
                    mesh_id=fine_mesh,
                    settings=common,
                    target_020=target_020,
                    d_slice=0.01,
                )
                fine_detail = fit_fine["detail"]

                # Sources-off control run at this flow (base mesh)
                ctrl_settings = {
                    **common,
                    "iate_source_wake_entrainment": "no",
                    "iate_source_random_coalescence": "no",
                    "iate_source_turbulent_breakup": "no",
                }
                fit_ctrl, p070_ctrl = run_fitted_trial(
                    trial_id=f"flow_{flow}_control_sources_off",
                    flow=flow,
                    role="control_sources_off",
                    variant=None,
                    component=base_comp,
                    mesh_id=base_mesh,
                    settings=ctrl_settings,
                    target_020=target_020,
                    d_slice=0.02,
                )
                d_ctrl = p070_ctrl["central_d32_m"] if p070_ctrl else None

                d_b = p070_base["central_d32_m"] if p070_base else None
                d_f = p070_fine["central_d32_m"] if p070_fine else None
                cells_base = _mesh_cell_count(base_detail)
                cells_fine = _mesh_cell_count(fine_detail)
                ref_ratio = ((cells_fine / cells_base) ** (1.0 / 3.0)
                             if cells_base and cells_fine and cells_fine > cells_base else None)
                gci = _roache_gci(d_b, d_f, ref_ratio, p=1.0, safety_factor=1.25)

                # Sensitivity set: always at 40 L/min; at 100 L/min only if base run lies within 1 band (6%) of an edge.
                within_one_band_of_edge = bool(
                    d_b is not None
                    and target_070 * (1.0 - 2.0 * PRADES_BAND_REL) <= d_b <= target_070 * (1.0 + 2.0 * PRADES_BAND_REL)
                )
                sensitivities = run_sensitivity_set(flow, d_b) if (flow == 40 or d_b is None or within_one_band_of_edge) else None

                judged = _criterion4_flow_verdict(
                    flow=flow,
                    target_070=target_070,
                    fit_base_ok=fit_base["converged"],
                    fit_fine_ok=fit_fine["converged"],
                    p070_base=p070_base,
                    p070_fine=p070_fine,
                    control_d32_070=d_ctrl,
                    control_fit_ok=fit_ctrl["converged"],
                    sensitivities=sensitivities,
                )
                base_obs = base_detail.get("observables") or {}
                fine_obs = fine_detail.get("observables") or {}
                verdicts[flow] = {
                    **judged,
                    "base_state": base_detail.get("state"),
                    "fine_state": fine_detail.get("state"),
                    "base_fit": {
                        "converged": fit_base["converged"],
                        "bubble_diameter_m": fit_base["bubble_diameter_m"],
                        "rel_err_020": fit_base["rel_err_020"],
                        "run_identifiers": fit_base["run_identifiers"],
                        "failure_reasons": fit_base["failure_reasons"],
                        "observable_errors": fit_base["observable_errors"],
                        "termination": fit_base["termination"],
                        "history": fit_base["history"],
                    },
                    "fine_fit": {
                        "converged": fit_fine["converged"],
                        "bubble_diameter_m": fit_fine["bubble_diameter_m"],
                        "rel_err_020": fit_fine["rel_err_020"],
                        "run_identifiers": fit_fine["run_identifiers"],
                        "failure_reasons": fit_fine["failure_reasons"],
                        "observable_errors": fit_fine["observable_errors"],
                        "termination": fit_fine["termination"],
                        "history": fit_fine["history"],
                    },
                    "plane_020_base": fit_base["plane_020"],
                    "plane_020_fine": fit_fine["plane_020"],
                    "plane_070_base": p070_base,
                    "plane_070_fine": p070_fine,
                    "gci": gci,
                    "gci_details": {
                        "ref_ratio": ref_ratio,
                        "formal_order_p": 1.0,
                        "safety_factor": 1.25,
                        "cells_base": cells_base,
                        "cells_fine": cells_fine,
                    },
                    "control_sources_off": {
                        "state": fit_ctrl["detail"].get("state"),
                        "run_identifiers": fit_ctrl["run_identifiers"],
                        "failure_reasons": fit_ctrl["failure_reasons"],
                        "observable_errors": fit_ctrl["observable_errors"],
                        "termination": fit_ctrl["termination"],
                        "fit_converged": fit_ctrl["converged"],
                        "bubble_diameter_m": fit_ctrl["bubble_diameter_m"],
                        "rel_err_020": fit_ctrl["rel_err_020"],
                        "plane_070": p070_ctrl,
                        "control_inside_band": judged["control_inside_band"],
                        "note": (
                            "40 L/min control expected below band (~2.373 mm); landing inside invalidates pass"
                            if flow == 40
                            else "100 L/min control expected inside band (~3.280 mm); flow only rejects excessive growth"
                        ),
                    },
                    "sensitivities": sensitivities,
                    "sensitivities_skipped_reason": (
                        None if sensitivities is not None else "100 L/min base run farther than 6% outside band edge"
                    ),
                    "shown_not_decisive": {
                        "measured_holdup": PRADES_DATA[flow]["holdup"],
                        "base_holdup": base_obs.get("dispersion_gas_holdup"),
                        "fine_holdup": fine_obs.get("dispersion_gas_holdup"),
                        "base_liquid_drift": base_obs.get("liquid_volume_drift_rel"),
                        "fine_liquid_drift": fine_obs.get("liquid_volume_drift_rel"),
                        "base_wall_time_s": _run_wall_time_s(base_detail),
                        "fine_wall_time_s": _run_wall_time_s(fine_detail),
                    },
                }
                flush_checkpoint()

            if include_other_flows:
                for flow in PRADES_SUPPORTING_FLOWS:
                    target_020 = PRADES_DATA[flow]["d32_020_mm"] / 1000.0
                    target_070 = PRADES_DATA[flow]["d32_070_mm"] / 1000.0
                    settings = _prades_base_settings(flow, args)
                    fit, p070 = run_fitted_trial(
                        trial_id=f"other_flow_{flow}",
                        flow=flow,
                        role="other_flow",
                        variant=None,
                        component=base_comp,
                        mesh_id=base_mesh,
                        settings=settings,
                        target_020=target_020,
                        d_slice=0.02,
                    )
                    d_070 = p070["central_d32_m"] if p070 else None
                    obs = fit["detail"].get("observables") or {}
                    other_flows[flow] = {
                        "verdict": "does not decide",
                        "state": fit["detail"].get("state"),
                        "run_identifiers": fit["run_identifiers"],
                        "failure_reasons": fit["failure_reasons"],
                        "observable_errors": fit["observable_errors"],
                        "termination": fit["termination"],
                        "fit_converged": fit["converged"],
                        "comparison_status": "fitted" if fit["converged"] else "unfitted",
                        "bubble_diameter_m": fit["bubble_diameter_m"],
                        "rel_err_020": fit["rel_err_020"],
                        "plane_020": fit["plane_020"],
                        "plane_070": p070,
                        "target_070_m": target_070,
                        "rel_deviation": ((d_070 - target_070) / target_070) if d_070 is not None else None,
                        "measured_holdup": PRADES_DATA[flow]["holdup"],
                        "gas_holdup": obs.get("dispersion_gas_holdup"),
                        "liquid_drift": obs.get("liquid_volume_drift_rel"),
                        "wall_time_s": _run_wall_time_s(fit["detail"]),
                    }
                    flush_checkpoint()

            # Shown only, run last: neither its result nor its failure can change a verdict.
            d_upwind = (verdicts[40].get("plane_070_base") or {}).get("central_d32_m")
            comparison: dict[str, Any] = {
                "decides": False,
                "flow": 40,
                "mesh": "base",
                "convection_scheme": "vanLeer",
                "upwind_d32_070_m": d_upwind,
            }
            checkpoint_state["scheme_comparison"] = comparison
            try:
                fit, p070 = run_fitted_trial(
                    trial_id="flow_40_sens_convection_vanleer",
                    flow=40,
                    role="sensitivity",
                    variant="convection_vanleer",
                    component=base_comp,
                    mesh_id=base_mesh,
                    settings={**_prades_base_settings(40, args), "iate_convection_scheme": "vanLeer"},
                    target_020=PRADES_DATA[40]["d32_020_mm"] / 1000.0,
                    d_slice=0.02,
                    d_base_070=d_upwind,
                )
                d_vanleer = p070["central_d32_m"] if p070 else None
                comparison.update({
                    "state": fit["detail"].get("state"),
                    "run_identifiers": fit["run_identifiers"],
                    "failure_reasons": fit["failure_reasons"],
                    "observable_errors": fit["observable_errors"],
                    "termination": fit["termination"],
                    "fit_converged": fit["converged"],
                    "fitted_bubble_diameter_m": fit["bubble_diameter_m"],
                    "fit_rel_err_020": fit["rel_err_020"],
                    "plane_070": p070,
                    "rel_shift_from_upwind": (
                        abs(d_vanleer - d_upwind) / d_upwind if (d_vanleer is not None and d_upwind) else None
                    ),
                })
            except Exception as exc:  # noqa: BLE001 - a shown run must not discard recorded verdicts
                comparison["error"] = _sanitize_text(f"{type(exc).__name__}: {exc}")
                _apply_interruption_context(exc, stopped_reason="failed")
                comparison["interrupted_trial"] = checkpoint_state["active_trial"]
                for key in ("active_mesh", "active_run"):
                    if key in checkpoint_state:
                        comparison[key] = checkpoint_state.pop(key)
                checkpoint_state["active_trial"] = None
            flush_checkpoint()

            # Supporting flows must be shown; what they show never enters a verdict.
            missing = [
                flow for flow in PRADES_SUPPORTING_FLOWS
                if other_flows.get(flow, {}).get("rel_deviation") is None
            ]
            unfitted = [
                flow for flow in PRADES_SUPPORTING_FLOWS
                if flow not in missing and not other_flows.get(flow, {}).get("fit_converged")
            ]
            incomplete_flows = missing + unfitted
            passed = (
                not incomplete_flows
                and set(verdicts.keys()) == {40, 100}
                and all(v["verdict"] == "pass" for v in verdicts.values())
            )
            incomplete = (
                {"stopped_reason": "supporting_flows_incomplete",
                 "supporting_flows_not_shown": missing, "supporting_flows_unfitted": unfitted}
                if unfitted else ({"stopped_reason": "supporting_flows_not_shown",
                                   "supporting_flows_not_shown": missing} if missing else {})
            )
            checkpoint_state.update(incomplete)
            checkpoint_state["status"] = "partial_supporting_flows" if incomplete_flows else "completed"
            checkpoint_state["partial"] = bool(incomplete_flows)
            checkpoint_state["passed"] = passed
            outcome = "incomplete" if incomplete_flows else _suite_outcome(
                {"criterion_4": {"passed": passed, "flows": verdicts}})
            checkpoint_state["outcome"] = outcome
            flush_checkpoint()
            return {
                "outcome": outcome,
                **({"resume": resume_record} if resume_record is not None else {}),
                "flows": verdicts,
                "other_flows": other_flows,
                "scheme_comparison": comparison,
                "completed_trials": completed_trials,
                "partial": bool(incomplete_flows),
                "passed": passed,
                **incomplete,
            }
        except SuiteBudgetExhausted as exc:
            checkpoint_state["status"] = "partial_budget_exhausted"
            checkpoint_state["partial"] = True
            checkpoint_state["passed"] = False
            checkpoint_state["stopped_reason"] = "suite_budget_exhausted"
            checkpoint_state["error"] = _sanitize_text(str(exc))
            _apply_interruption_context(exc, stopped_reason="suite_budget_exhausted")
            flush_checkpoint()
            out: dict[str, Any] = {
                "outcome": "incomplete",
                **({"resume": resume_record} if resume_record is not None else {}),
                "flows": verdicts,
                "other_flows": other_flows,
                "completed_trials": completed_trials,
                "active_trial": checkpoint_state["active_trial"],
                "partial": True,
                "passed": False,
                "stopped_reason": "suite_budget_exhausted",
                "error": checkpoint_state["error"],
                "budget": checkpoint_state["budget"],
            }
            if checkpoint_state.get("active_mesh") is not None:
                out["active_mesh"] = checkpoint_state["active_mesh"]
            if checkpoint_state.get("active_run") is not None:
                out["active_run"] = checkpoint_state["active_run"]
            if checkpoint_state.get("limitations"):
                out["limitations"] = checkpoint_state["limitations"]
            return out
        except BaseException as exc:
            status = "interrupted" if isinstance(exc, KeyboardInterrupt) else "failed"
            checkpoint_state["status"] = status
            checkpoint_state["partial"] = True
            checkpoint_state["passed"] = False
            checkpoint_state["stopped_reason"] = type(exc).__name__
            checkpoint_state["error"] = _sanitize_text(f"{type(exc).__name__}: {exc}")
            _apply_interruption_context(exc, stopped_reason=status)
            flush_checkpoint()
            raise


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("evidence")
    parser.add_argument("--registry", required=True)
    parser.add_argument("--suite", choices=("all", "preflight", "c2", "c3", "c4"), default="all")
    parser.add_argument("--processors", type=int, default=1)
    parser.add_argument("--timeout-s", type=float, default=4 * 3600)
    parser.add_argument("--suite-budget-s", type=float, default=None,
                        help="optional overall suite wall-clock time budget in seconds")
    parser.add_argument("--log-mb", type=int, default=LOG_LIMIT_MB, help="captured solver log limit in MiB")
    parser.add_argument("--disk-mb", type=int, default=DISK_LIMIT_MB, help="case disk limit in MiB")
    parser.add_argument("--skip-other-flows", action="store_true",
                        help="skip the 20/60/80 L/min runs; Criterion 4 then stays incomplete")
    parser.add_argument("--resume-from", default=None,
                        help="Criterion 4 only: evidence directory of an earlier interrupted suite")
    parser.add_argument("--resume-data-root", default=None,
                        help="data root of that suite, when its evidence does not record it")
    args = parser.parse_args()
    check_wall_time_domain(args.timeout_s, parser.error)
    if args.suite_budget_s is not None and (not math.isfinite(args.suite_budget_s) or args.suite_budget_s <= 0):
        parser.error("--suite-budget-s must be a positive finite number")

    evidence = Path(args.evidence).resolve()
    resume: ResumeSource | None = None
    if args.resume_data_root and not args.resume_from:
        parser.error("--resume-data-root requires --resume-from")
    if args.resume_from:
        if args.suite != "c4":
            parser.error("--resume-from applies to --suite c4 only")
        earlier = Path(args.resume_from).resolve()
        earlier_root = Path(args.resume_data_root).resolve() if args.resume_data_root else None
        if earlier_root is not None and not earlier_root.is_dir():
            parser.error("--resume-data-root is not a directory")
        try:
            resume = ResumeSource(earlier, earlier_root)
        except (OSError, TypeError, ValueError) as exc:
            parser.error(f"--resume-from has no readable c4_checkpoint.json: {exc}")
        if any(evidence.is_relative_to(path) for path in (earlier, *resume.data_roots)):
            parser.error("the evidence directory must be outside the earlier evidence directory and data root")
    evidence.mkdir(parents=True, exist_ok=True)
    registry = evidence / "operator_registry.yaml"
    shutil.copyfile(args.registry, registry)
    data_root = Path(tempfile.mkdtemp(prefix="jarvisos-507-val-"))
    (data_root / "host").mkdir(mode=0o700)
    os.environ.update({
        "JARVISOS_DATA_ROOT": str(data_root),
        "JARVISOS_BLUECAD_TOOL_REGISTRY": str(registry),
        "XDG_STATE_HOME": str(data_root / "host"),
        "LOCALAPPDATA": str(data_root / "host"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    })

    from app.core.database import initialize_database, open_sqlite_connection
    from app.modules.bluecad.cfd_pipe.mesh_limits import host_ceilings, read_host
    from app.modules.workspaces.design_versions import list_design_versions
    from app.modules.workspaces.models import WorkspaceCreate
    from app.modules.workspaces.routes import create_workspace_endpoint

    initialize_database()
    readings = read_host(data_root)
    check_host_memory(readings.available_memory_bytes, int(host_ceilings(readings)["memory_bytes"]), args.processors)

    ws = create_workspace_endpoint(WorkspaceCreate(name="Spec 507 Validation", slug=f"s507-{uuid.uuid4().hex[:8]}")).model_dump()
    version_id = list_design_versions(ws["id"]).model_dump()["active_version_id"]
    with open_sqlite_connection(read_only=True) as conn:
        data_ws = str(conn.execute("SELECT data_workspace_id FROM design_project_versions WHERE id = ?",
                                   (version_id,)).fetchone()[0])

    budget = SuiteBudget(args.suite_budget_s, float(args.timeout_s))
    summary: dict[str, Any] = {
        "spec": "507",
        "head": _git_head(),
        "data_root": str(data_root),
        "suite": args.suite,
        "partial": True,
        "passed": False,
        "outcome": "incomplete",
        "resumed": resume is not None,
        "budget": budget.snapshot(),
        "results": {},
    }

    def persist_summary() -> None:
        summary["budget"] = budget.snapshot()
        _atomic_write_json(evidence / "summary.json", summary)

    if resume is not None:
        summary["resume"] = {"from": resume.name, "source_head": resume.head, "heads": [summary["head"]]}

    def on_c4_checkpoint(snap: dict[str, Any]) -> None:
        summary["results"]["criterion_4"] = snap
        if "resume" in snap:
            summary["resume"] = snap["resume"]
        persist_summary()

    suite_steps: list[tuple[str, str]] = []
    if args.suite in ("all", "preflight"):
        suite_steps.append(("preflight", "preflight"))
    if args.suite in ("all", "c2"):
        suite_steps.append(("c2", "criterion_2"))
    if args.suite in ("all", "c3"):
        suite_steps.append(("c3", "criterion_3"))
    if args.suite in ("all", "c4"):
        suite_steps.append(("c4", "criterion_4"))

    persist_summary()
    try:
        with _budget_scope(budget):
            for step_name, result_key in suite_steps:
                if budget.exhausted():
                    summary["stopped_reason"] = "suite_budget_exhausted"
                    break
                if step_name == "preflight":
                    summary["results"][result_key] = _run_preflight(
                        ws["id"], version_id, data_ws, args, budget=budget
                    )
                elif step_name == "c2":
                    summary["results"][result_key] = _run_c2(
                        ws["id"], version_id, data_ws, args, budget=budget
                    )
                elif step_name == "c3":
                    summary["results"][result_key] = _run_c3(
                        ws["id"], version_id, data_ws, args, budget=budget
                    )
                elif step_name == "c4":
                    summary["results"][result_key] = _run_c4(
                        ws["id"], version_id, data_ws, args,
                        include_other_flows=not args.skip_other_flows,
                        checkpoint_path=evidence / "c4_checkpoint.json",
                        on_checkpoint=on_c4_checkpoint,
                        budget=budget,
                        resume=resume,
                    )
                persist_summary()
                if summary["results"][result_key].get("partial"):
                    summary["stopped_reason"] = summary["results"][result_key].get(
                        "stopped_reason", "suite_budget_exhausted"
                    )
                    break

        any_partial = bool(summary.get("stopped_reason")) or any(
            bool(v.get("partial")) for v in summary["results"].values()
        )
        all_expected_present = all(k in summary["results"] for _, k in suite_steps)
        summary["partial"] = any_partial or not all_expected_present
        summary["passed"] = (
            not summary["partial"]
            and bool(summary["results"])
            and all(bool(v.get("passed")) for v in summary["results"].values())
        )
        if not summary["partial"]:
            summary["outcome"] = _suite_outcome(summary["results"])
        return 0 if summary["passed"] else 1
    except SuiteBudgetExhausted as exc:
        summary["partial"] = True
        summary["passed"] = False
        summary["stopped_reason"] = "suite_budget_exhausted"
        summary["error"] = _sanitize_text(str(exc))
        if isinstance(exc.active_context, Mapping):
            key = "active_mesh" if exc.active_context.get("kind") == "mesh" else "active_run"
            summary[key] = _sanitize_json_value(exc.active_context, max_items=64)
            if exc.active_context.get("limitations"):
                summary["limitations"] = _sanitize_text_list(exc.active_context["limitations"])
        return 1
    except KeyboardInterrupt:
        summary["partial"] = True
        summary["passed"] = False
        summary["stopped_reason"] = "interrupted"
        summary["error"] = "KeyboardInterrupt"
        return 130
    except Exception as exc:  # noqa: BLE001 - persist bounded partial summary on any validation driver error
        summary["partial"] = True
        summary["passed"] = False
        summary["stopped_reason"] = type(exc).__name__
        summary["error"] = _sanitize_text(f"{type(exc).__name__}: {exc}")
        ctx = getattr(exc, "active_context", None)
        if isinstance(ctx, Mapping):
            key = "active_mesh" if ctx.get("kind") == "mesh" else "active_run"
            summary[key] = _sanitize_json_value(ctx, max_items=64)
            if ctx.get("limitations"):
                summary["limitations"] = _sanitize_text_list(ctx["limitations"])
        return 1
    finally:
        persist_summary()


if __name__ == "__main__":
    raise SystemExit(main())
