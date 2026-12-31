"""Minimal honest monotonic timing sidecar for CFD runs (spec 522).

Persists ``<run_dir>/<run_id>.timing.json`` via atomic temp + ``fsync`` + ``os.replace`` without altering
``run.json`` readability for legacy readers. Durations use ``CLOCK_MONOTONIC``; UTC ISO timestamps are for
display only and never subtracted for active time.
"""

from __future__ import annotations

import json
import os
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def parse_iso(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def timing_path(run_dir: Path, run_id: str) -> Path:
    return run_dir / f"{run_id}.timing.json"


def _write_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        with tmp.open("x", encoding="utf-8") as handle:
            json.dump(data, handle, sort_keys=True, allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


_OPTIONAL_PAUSE_KEYS = ("pause_started_mono", "pause_started_at", "pause_boot_id", "run_started_mono", "run_boot_id")


def write_timing(run_dir: Path, run_id: str, timing: dict[str, Any]) -> dict[str, Any]:
    """Atomically write the monotonic timing sidecar for ``run_id``."""
    payload: dict[str, Any] = {
        "clock_basis": "CLOCK_MONOTONIC",
        "active_elapsed_s": timing.get("active_elapsed_s"),
        "paused_elapsed_s": float(timing.get("paused_elapsed_s") or 0.0),
        "unobserved_gap_s": float(timing.get("unobserved_gap_s") or 0.0),
        "started_at": timing.get("started_at"),
        "last_observed_at": timing.get("last_observed_at"),
        "ended_at": timing.get("ended_at"),
    }
    for key in _OPTIONAL_PAUSE_KEYS:
        if timing.get(key) is not None:
            payload[key] = timing[key]
    _write_atomic(timing_path(run_dir, run_id), payload)
    return payload


def read_timing(run_dir: Path, run_id: str, record: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read the timing sidecar, or honestly mark legacy records without fabricating ``active_elapsed_s``."""
    path = timing_path(run_dir, run_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("clock_basis") == "CLOCK_MONOTONIC":
            return {**data, "timing_source": "monotonic_sidecar"}
    except (OSError, ValueError):
        pass
    rec = record or {}
    return {
        "timing_source": "legacy_wall_clock_estimate",
        "clock_basis": None,
        "active_elapsed_s": None,
        "paused_elapsed_s": 0.0,
        "unobserved_gap_s": 0.0,
        "started_at": rec.get("started_at") or rec.get("created_at"),
        "last_observed_at": rec.get("finished_at") or rec.get("started_at") or rec.get("created_at"),
        "ended_at": rec.get("finished_at"),
    }


def update_timing(run_dir: Path, run_id: str, **updates: Any) -> dict[str, Any]:
    """Update fields in an existing timing sidecar (or create one) atomically."""
    current = read_timing(run_dir, run_id)
    base = (
        {
            "active_elapsed_s": current.get("active_elapsed_s"),
            "paused_elapsed_s": float(current.get("paused_elapsed_s") or 0.0),
            "unobserved_gap_s": float(current.get("unobserved_gap_s") or 0.0),
            "started_at": current.get("started_at"),
            "last_observed_at": current.get("last_observed_at"),
            "ended_at": current.get("ended_at"),
            **{k: current[k] for k in _OPTIONAL_PAUSE_KEYS if k in current},
        }
        if current.get("timing_source") == "monotonic_sidecar"
        else {
            "active_elapsed_s": 0.0,
            "paused_elapsed_s": 0.0,
            "unobserved_gap_s": 0.0,
            "started_at": None,
            "last_observed_at": None,
            "ended_at": None,
        }
    )
    base.update(updates)
    return write_timing(run_dir, run_id, base)


def record_pause_started(
    run_dir: Path,
    run_id: str,
    *,
    paused_at_mono: float,
    paused_at: str | None = None,
    boot_id: str | None = None,
) -> dict[str, Any]:
    """Freeze ``active_elapsed_s`` and mark the start of a verified cgroup v2 pause cycle."""
    current = read_timing(run_dir, run_id)
    paused_done = float(current.get("paused_elapsed_s") or 0.0)
    run_start_mono = current.get("run_started_mono")
    run_boot = current.get("run_boot_id")
    updates: dict[str, Any] = {
        "paused_elapsed_s": round(paused_done, 3),
        "pause_started_mono": float(paused_at_mono),
        "pause_started_at": paused_at or now_iso(),
        "pause_boot_id": boot_id,
        "last_observed_at": paused_at or now_iso(),
    }
    if isinstance(run_start_mono, (int, float)) and (boot_id is None or run_boot is None or run_boot == boot_id):
        updates["active_elapsed_s"] = round(max((float(paused_at_mono) - float(run_start_mono)) - paused_done, 0.0), 3)
    return update_timing(run_dir, run_id, **updates)


def record_pause_resumed(
    run_dir: Path,
    run_id: str,
    *,
    resumed_at_mono: float,
    resumed_at: str | None = None,
    boot_id: str | None = None,
) -> dict[str, Any]:
    """Close a verified cgroup v2 pause cycle, adding its monotonic duration to ``paused_elapsed_s``."""
    current = read_timing(run_dir, run_id)
    prev_paused = float(current.get("paused_elapsed_s") or 0.0)
    pause_mono = current.get("pause_started_mono")
    pause_boot = current.get("pause_boot_id")
    cycle_s = 0.0
    if isinstance(pause_mono, (int, float)) and (boot_id is None or pause_boot is None or pause_boot == boot_id):
        cycle_s = max(float(resumed_at_mono) - float(pause_mono), 0.0)
    return update_timing(
        run_dir,
        run_id,
        paused_elapsed_s=round(prev_paused + cycle_s, 3),
        pause_started_mono=None,
        pause_started_at=None,
        pause_boot_id=None,
        last_observed_at=resumed_at or now_iso(),
    )


def record_unobserved_gap(run_dir: Path, run_id: str, record: dict[str, Any] | None = None) -> dict[str, Any]:
    """Accumulate ``unobserved_gap_s`` without advancing frozen ``active_elapsed_s``."""
    current = read_timing(run_dir, run_id, record)
    if current.get("timing_source") != "monotonic_sidecar":
        return current
    last_obs = parse_iso(current.get("last_observed_at") or (record or {}).get("started_at"))
    now = parse_iso(now_iso())
    gap = float(current.get("unobserved_gap_s") or 0.0)
    if last_obs is not None and now is not None:
        gap += max((now - last_obs).total_seconds(), 0.0)
    return write_timing(
        run_dir,
        run_id,
        {
            **current,
            "unobserved_gap_s": round(gap, 3),
            "ended_at": None,
        },
    )
