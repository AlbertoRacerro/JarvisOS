"""Deterministic read-only solver runtime estimator from completed workspace runs (spec 402)."""

from __future__ import annotations

import json
import math
import sqlite3
import statistics
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from app.core.paths import build_paths

SolverKind = Literal["cfd", "dynamic", "fem", "runner"]
SUPPORTED_SOLVER_KINDS: tuple[str, ...] = ("cfd", "dynamic", "fem", "runner")

_EXPONENT_MIN = 0.2
_EXPONENT_MAX = 3.0
_SPREAD_MIN = 1.2
_SPREAD_MAX = 5.0
_COMPLETED_STATUSES = frozenset({"succeeded", "completed", "finished"})
_RUNNER_SIZE_KEYS = ("node_count", "element_count", "cell_count", "dof_count")


@dataclass(frozen=True)
class RuntimeSample:
    """Single completed run observation used for runtime scaling."""

    duration_s: float
    size: float | None
    solver_kind: str
    physics_key: str
    run_id: str


def _is_positive_finite(value: Any) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
        and float(value) > 0.0
    )


def _positive_float(value: Any) -> float | None:
    if not isinstance(value, bool) and isinstance(value, (int, float)):
        num = float(value)
        if math.isfinite(num) and num > 0.0:
            return num
    return None


def _round_seconds(value: float) -> float:
    return round(value, 6) if value < 0.01 else round(value, 4)


def _percentile(sorted_values: list[float], fraction: float) -> float:
    if len(sorted_values) == 1:
        return sorted_values[0]
    pos = (len(sorted_values) - 1) * fraction
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_values[lo]
    weight = pos - lo
    return sorted_values[lo] * (1.0 - weight) + sorted_values[hi] * weight


def _parse_timestamp(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num if math.isfinite(num) else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            num = float(text)
            return num if math.isfinite(num) else None
        except ValueError:
            pass
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return dt.timestamp()
        except ValueError:
            return None
    return None


def _read_json_dict(path: Path) -> dict[str, Any] | None:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    return loaded if isinstance(loaded, dict) else None


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            loaded = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return loaded if isinstance(loaded, dict) else {}
    return {}


def format_duration(seconds: float) -> str:
    """Format a duration in seconds as a human-readable engineering string."""
    if isinstance(seconds, bool) or not math.isfinite(seconds) or seconds < 0:
        raise ValueError("seconds must be a finite non-negative number")
    if seconds < 1.0:
        return "< 1 s"
    if seconds < 90.0:
        return f"~{round(seconds)} s"
    if seconds < 5400.0:
        return f"~{seconds / 60.0:.1f} min"
    return f"~{seconds / 3600.0:.1f} h"


def scheduling_hint(seconds: float) -> str:
    """Classify estimated runtime into an execution scheduling hint."""
    if isinstance(seconds, bool) or not math.isfinite(seconds) or seconds < 0:
        raise ValueError("seconds must be a finite non-negative number")
    if seconds <= 60.0:
        return "interactive"
    if seconds <= 900.0:
        return "short_background"
    return "overnight"


def fit_and_predict(
    samples: list[RuntimeSample],
    *,
    target_size: float | None = None,
) -> dict[str, Any]:
    """Predict runtime deterministically using log-log OLS power-law, linear, or median scaling."""
    if target_size is not None and not _is_positive_finite(target_size):
        raise ValueError("target_size must be a positive finite number")

    valid = [sample for sample in samples if _is_positive_finite(sample.duration_s)]
    if not valid:
        return {
            "status": "insufficient_data",
            "sample_count": 0,
            "method": "none",
            "estimated_seconds": None,
            "low_seconds": None,
            "high_seconds": None,
            "formatted": None,
            "scheduling_hint": None,
            "extrapolated": False,
            "exponent": None,
            "message": "No completed past runs for this solver/physics yet",
        }

    sized = [sample for sample in valid if sample.size is not None and _is_positive_finite(sample.size)]
    extrapolated = False
    exponent: float | None = None

    if target_size is not None and len(sized) >= 3 and len({float(s.size) for s in sized if s.size is not None}) >= 2:
        xs = [math.log(float(s.size)) for s in sized if s.size is not None]
        ys = [math.log(float(s.duration_s)) for s in sized]
        mean_x = sum(xs) / len(xs)
        mean_y = sum(ys) / len(ys)
        sxx = sum((x - mean_x) ** 2 for x in xs)
        sxy = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True))
        b = sxy / sxx
        b = max(_EXPONENT_MIN, min(_EXPONENT_MAX, b))
        a = mean_y - b * mean_x

        t_hat = math.exp(a + b * math.log(float(target_size)))
        residuals = [y - (a + b * x) for x, y in zip(xs, ys, strict=True)]
        rms_residual = math.sqrt(sum(r * r for r in residuals) / len(residuals))
        spread = min(_SPREAD_MAX, max(_SPREAD_MIN, math.exp(rms_residual)))

        low_s = t_hat / spread
        high_s = t_hat * spread
        min_size = min(float(s.size) for s in sized if s.size is not None)
        max_size = max(float(s.size) for s in sized if s.size is not None)
        extrapolated = bool(float(target_size) < min_size or float(target_size) > max_size)
        exponent = round(b, 6)
        method = "power_law_scaling"
        used_samples = sized
    elif target_size is not None and len(sized) >= 1:
        rates = sorted(float(s.duration_s) / float(s.size) for s in sized if s.size is not None)
        rate = float(statistics.median(rates))
        t_hat = rate * float(target_size)
        if len(rates) == 1:
            low_s = t_hat * 0.8
            high_s = t_hat * 1.2
        else:
            p25_rate = _percentile(rates, 0.25)
            p75_rate = _percentile(rates, 0.75)
            if p25_rate == p75_rate:
                low_s = t_hat * 0.8
                high_s = t_hat * 1.2
            else:
                low_s = p25_rate * float(target_size)
                high_s = p75_rate * float(target_size)
        min_size = min(float(s.size) for s in sized if s.size is not None)
        max_size = max(float(s.size) for s in sized if s.size is not None)
        extrapolated = bool(float(target_size) < min_size or float(target_size) > max_size)
        method = "linear_scaling"
        used_samples = sized
    else:
        durations = sorted(float(s.duration_s) for s in valid)
        t_hat = float(statistics.median(durations))
        if len(durations) == 1:
            low_s = t_hat * 0.8
            high_s = t_hat * 1.2
        else:
            low_s = _percentile(durations, 0.25)
            high_s = _percentile(durations, 0.75)
        method = "median"
        used_samples = valid

    formatted = format_duration(t_hat)
    hint = scheduling_hint(t_hat)
    sample_count = len(used_samples)
    solver_labels = {s.solver_kind for s in used_samples if s.solver_kind}
    solver_label = next(iter(solver_labels)) if len(solver_labels) == 1 else "solver"
    method_label = {
        "power_law_scaling": "power-law scaling",
        "linear_scaling": "linear scaling",
        "median": "median",
    }[method]
    run_word = "run" if sample_count == 1 else "runs"
    extrap_note = " (extrapolated beyond observed sizes)" if extrapolated else ""
    message = (
        f"Estimated {formatted} ({hint}) from {sample_count} past {solver_label} "
        f"{run_word} via {method_label}{extrap_note}"
    )

    return {
        "status": "ok",
        "sample_count": sample_count,
        "method": method,
        "estimated_seconds": _round_seconds(t_hat),
        "low_seconds": _round_seconds(low_s),
        "high_seconds": _round_seconds(high_s),
        "formatted": formatted,
        "scheduling_hint": hint,
        "extrapolated": extrapolated,
        "exponent": exponent,
        "message": message,
    }


def _collect_cfd_samples(workspace_id: str, physics_filter: str | None) -> list[RuntimeSample]:
    paths = build_paths()
    candidates = sorted(
        {
            *(paths.workspaces_dir / workspace_id / "design_cfd_runs").glob("*/*/run.json"),
            *(paths.data_root / "cfd_runs" / workspace_id).glob("*/*/run.json"),
        },
        key=lambda path: path.as_posix(),
    )
    samples: list[RuntimeSample] = []
    seen_ids: set[str] = set()
    for run_path in candidates:
        record = _read_json_dict(run_path)
        if record is None or record.get("state") != "finished":
            continue
        t0 = _parse_timestamp(record.get("started_at"))
        t1 = _parse_timestamp(record.get("finished_at"))
        if t0 is None or t1 is None or t1 <= t0:
            continue
        duration_s = t1 - t0
        if not _is_positive_finite(duration_s):
            continue
        regime = str(record.get("regime") or "").strip()
        if physics_filter is not None and regime != physics_filter:
            continue

        raw_size: Any = None
        measurement = record.get("measurement")
        if isinstance(measurement, dict):
            raw_size = measurement.get("cells")
        if not _is_positive_finite(raw_size):
            contract = record.get("contract")
            if isinstance(contract, dict) and isinstance(contract.get("mesh"), dict):
                raw_size = contract["mesh"].get("cell_count")
        if not _is_positive_finite(raw_size):
            contract_file = _read_json_dict(run_path.parent / "contract.json")
            if contract_file and isinstance(contract_file.get("mesh"), dict):
                raw_size = contract_file["mesh"].get("cell_count")

        run_id = str(record.get("run_id") or run_path.parent.name)
        if run_id in seen_ids:
            continue
        seen_ids.add(run_id)
        samples.append(
            RuntimeSample(
                duration_s=duration_s,
                size=float(raw_size) if _is_positive_finite(raw_size) else None,
                solver_kind="cfd",
                physics_key=regime,
                run_id=run_id,
            )
        )
    return samples


def _collect_dynamic_samples(workspace_id: str, physics_filter: str | None) -> list[RuntimeSample]:
    base = build_paths().data_root / "process_dynamic" / workspace_id
    candidates = sorted(base.glob("*/job.json"), key=lambda path: path.as_posix())
    samples: list[RuntimeSample] = []
    for job_path in candidates:
        record = _read_json_dict(job_path)
        if record is None or record.get("status") != "succeeded":
            continue
        t0 = _parse_timestamp(record.get("started_at"))
        t1 = _parse_timestamp(record.get("finished_at"))
        if t0 is None or t1 is None or t1 <= t0:
            continue
        duration_s = t1 - t0
        if not _is_positive_finite(duration_s):
            continue

        input_data = _read_json_dict(job_path.parent / "input.json") or {}
        raw_scenario = input_data.get("scenario")
        scenario: dict[str, Any] = raw_scenario if isinstance(raw_scenario, dict) else {}
        thermal_mode = str(
            scenario.get("thermal_mode")
            or input_data.get("thermal_mode")
            or record.get("thermal_mode")
            or "prescribed"
        ).strip()
        carbon_mode = str(
            scenario.get("carbon_mode")
            or input_data.get("carbon_mode")
            or record.get("carbon_mode")
            or "off"
        ).strip()
        sample_physics = f"{thermal_mode}_{carbon_mode}"
        if physics_filter is not None and sample_physics != physics_filter:
            continue

        size: float | None = None
        start_epoch = _parse_timestamp(input_data.get("start_epoch") if "start_epoch" in input_data else record.get("start_epoch"))
        end_epoch = _parse_timestamp(input_data.get("end_epoch") if "end_epoch" in input_data else record.get("end_epoch"))
        raw_units = input_data.get("units") if "units" in input_data else record.get("units")
        if isinstance(raw_units, list):
            unit_count = float(len(raw_units))
        else:
            unit_count = _positive_float(raw_units) or 0.0
        if start_epoch is not None and end_epoch is not None and end_epoch > start_epoch and unit_count > 0.0:
            sim_hours = (end_epoch - start_epoch) / 3600.0
            candidate_size = sim_hours * unit_count
            if _is_positive_finite(candidate_size):
                size = candidate_size

        run_id = str(record.get("job_id") or job_path.parent.name)
        samples.append(
            RuntimeSample(
                duration_s=duration_s,
                size=size,
                solver_kind="dynamic",
                physics_key=sample_physics,
                run_id=run_id,
            )
        )
    return samples


def _collect_runner_samples(
    connection: sqlite3.Connection,
    workspace_id: str,
    solver_kind: Literal["fem", "runner"],
    physics_filter: str | None,
) -> list[RuntimeSample]:
    try:
        rows = connection.execute(
            """
            SELECT rj.runner_type, rj.implementation_kind, rj.status AS job_status,
                   rj.created_at AS job_created_at, rj.updated_at AS job_updated_at,
                   sr.id AS run_id, sr.status AS run_status, sr.started_at, sr.completed_at,
                   sr.created_at, sr.input_payload, sr.output_payload
            FROM runner_jobs rj
            JOIN simulation_runs sr ON sr.id = rj.simulation_run_id
            WHERE rj.workspace_id = ? AND sr.workspace_id = ?
            ORDER BY sr.created_at ASC, sr.id ASC
            """,
            (workspace_id, workspace_id),
        ).fetchall()
    except sqlite3.OperationalError:
        return []

    samples: list[RuntimeSample] = []
    for row in rows:
        job_status = str(row["job_status"] or "").strip().lower()
        run_status = str(row["run_status"] or "").strip().lower()
        if job_status not in _COMPLETED_STATUSES or run_status not in _COMPLETED_STATUSES:
            continue

        runner_type = str(row["runner_type"] or "").strip()
        if solver_kind == "fem":
            runner_lower = runner_type.lower()
            if "fem" not in runner_lower and "calculix" not in runner_lower:
                continue

        t0 = _parse_timestamp(row["started_at"] or row["created_at"] or row["job_created_at"])
        t1 = _parse_timestamp(row["completed_at"] or row["job_updated_at"])
        if t0 is None or t1 is None or t1 <= t0:
            continue
        duration_s = t1 - t0
        if not _is_positive_finite(duration_s):
            continue

        in_payload = _parse_json_dict(row["input_payload"])
        out_payload = _parse_json_dict(row["output_payload"])
        impl_kind = str(row["implementation_kind"] or "").strip()
        sample_physics = str(
            in_payload.get("physics_key")
            or in_payload.get("regime")
            or impl_kind
            or runner_type
            or solver_kind
        ).strip()
        if physics_filter is not None and physics_filter not in {sample_physics, impl_kind, runner_type}:
            continue

        size: float | None = None
        for payload in (out_payload, in_payload):
            for key in _RUNNER_SIZE_KEYS:
                size = _positive_float(payload.get(key))
                if size is not None:
                    break
            if size is not None:
                break

        samples.append(
            RuntimeSample(
                duration_s=duration_s,
                size=size,
                solver_kind=solver_kind,
                physics_key=sample_physics,
                run_id=str(row["run_id"]),
            )
        )
    return samples


def collect_samples(
    connection: sqlite3.Connection,
    workspace_id: str,
    solver_kind: str,
    *,
    physics_key: str | None = None,
) -> list[RuntimeSample]:
    """Collect completed runtime samples for a workspace and solver kind."""
    if solver_kind not in SUPPORTED_SOLVER_KINDS:
        raise ValueError(f"Unsupported solver_kind: {solver_kind}")
    physics_filter = physics_key.strip() if isinstance(physics_key, str) and physics_key.strip() else None

    if solver_kind == "cfd":
        return _collect_cfd_samples(workspace_id, physics_filter)
    if solver_kind == "dynamic":
        return _collect_dynamic_samples(workspace_id, physics_filter)
    if solver_kind == "fem":
        return _collect_runner_samples(connection, workspace_id, "fem", physics_filter)
    return _collect_runner_samples(connection, workspace_id, "runner", physics_filter)


def estimate_runtime(
    connection: sqlite3.Connection,
    workspace_id: str,
    solver_kind: str,
    *,
    physics_key: str | None = None,
    target_size: float | None = None,
) -> dict[str, Any]:
    """Return a path-free, deterministic runtime estimate for a workspace solver."""
    if solver_kind not in SUPPORTED_SOLVER_KINDS:
        raise ValueError(f"Unsupported solver_kind: {solver_kind}")
    if target_size is not None and not _is_positive_finite(target_size):
        raise ValueError("target_size must be a positive finite number")
    clean_physics = physics_key.strip() if isinstance(physics_key, str) and physics_key.strip() else None
    samples = collect_samples(connection, workspace_id, solver_kind, physics_key=clean_physics)
    prediction = fit_and_predict(samples, target_size=target_size)
    return {
        "workspace_id": workspace_id,
        "solver_kind": solver_kind,
        "physics_key": clean_physics,
        "target_size": float(target_size) if target_size is not None else None,
        **prediction,
    }
