"""Uncapped deterministic calculation-watch signals via direct solver-log tailing (spec 522, Slice 3).

Reads solver logs directly by byte offset with no event-count, byte-total, or line-length cap, so
``case_runs.py`` UI caps (20,000 events / 8 MiB / 1,000 chars) never hide late divergence, NaN,
Courant spikes, alpha-bound violations, or temperature clamps.

Evaluates all 14 deterministic signals without AI:
  solver_fatal_or_nonfinite, alpha_bound_violation, temperature_clamp_active,
  residual_divergence, residual_stalled, courant_spike, conservation_drift,
  dt_collapse, disk_pressure, memory_pressure, output_pressure,
  heartbeat_stall, cpu_starvation_suspected, ownership_anomaly.

Pure read-only analysis: never signals, stops, cancels, or modifies solver files.
"""

from __future__ import annotations

import math
import os
import re
import shutil
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.modules.bluecad.cfd_pipe.euler_euler_execution import (
    ALPHA_MAX,
    ALPHA_MIN,
    MAX_GAS_MASS_IMBALANCE,
    MAX_LIQUID_VOLUME_DRIFT,
)
from app.modules.bluecad.fem_adapter_base import _DIVERGED_PATTERN, _ERROR_PATTERN

READ_CHUNK_BYTES = 262_144  # streaming I/O buffer only; loops to EOF with no total-byte limit

SIGNAL_NAMES: tuple[str, ...] = (
    "solver_fatal_or_nonfinite",
    "alpha_bound_violation",
    "temperature_clamp_active",
    "residual_divergence",
    "residual_stalled",
    "courant_spike",
    "conservation_drift",
    "dt_collapse",
    "disk_pressure",
    "memory_pressure",
    "output_pressure",
    "heartbeat_stall",
    "cpu_starvation_suspected",
    "ownership_anomaly",
)

# Severity mapping used for alerting and deterministic corroboration.
CRITICAL_SIGNALS: frozenset[str] = frozenset(
    {
        "solver_fatal_or_nonfinite",
        "alpha_bound_violation",
        "residual_divergence",
        "courant_spike",
        "conservation_drift",
        "disk_pressure",
        "memory_pressure",
        "output_pressure",
        "ownership_anomaly",
    }
)

_FATAL_RE = re.compile(
    r"FOAM FATAL (?:IO )?ERROR|Foam::sigFpe::sigHandler|\bfloating point exception\b|"
    r"\bsigSegv::sigHandler\b|\bsegmentation fault\b",
    re.IGNORECASE,
)
_NONFINITE_RE = re.compile(
    r"(?:Initial|Final)\s+residual\s*=\s*[-+]?(?:nan|inf)\b|"
    r"Min\(alpha\.air\)\s*=\s*[-+]?(?:nan|inf)\b|"
    r"Max\(alpha\.air\)\s*=\s*[-+]?(?:nan|inf)\b|"
    r"UnlimitedT(?:min|max)\s*=\s*[-+]?(?:nan|inf)\b|"
    r"Courant Number[^\n]*\b[-+]?(?:nan|inf)\b|"
    r"time step continuity errors[^\n]*\b[-+]?(?:nan|inf)\b|"
    r"\b-?nan\b",
    re.IGNORECASE,
)
_TIME_RE = re.compile(r"^Time = ([0-9.eE+-]+)\s*$")
_DELTA_T_RE = re.compile(r"^deltaT = ([0-9.eE+-]+)\s*$")
_SOLVE_RE = re.compile(
    r"Solving for ([\w.]+), Initial residual = ([-+]?(?:nan|inf)|[0-9.eE+-]+), "
    r"Final residual = ([-+]?(?:nan|inf)|[0-9.eE+-]+)",
    re.IGNORECASE,
)
_CONTINUITY_RE = re.compile(
    r"time step continuity errors : sum local = ([-+]?(?:nan|inf)|[0-9.eE+-]+), "
    r"global = ([-+]?(?:nan|inf)|[0-9.eE+-]+), cumulative = ([-+]?(?:nan|inf)|[0-9.eE+-]+)",
    re.IGNORECASE,
)
_COURANT_RE = re.compile(
    r"Courant Number mean:\s*[^\s]+\s+max:\s*([-+]?(?:nan|inf)|[0-9.eE+-]+)",
    re.IGNORECASE,
)
_ALPHA_RE = re.compile(
    r"(?:Phase-1|alpha\.air) volume fraction.*?Min\(alpha\.air\)\s*=\s*([-+]?(?:nan|inf)|[0-9.eE+-]+)"
    r"\s+Max\(alpha\.air\)\s*=\s*([-+]?(?:nan|inf)|[0-9.eE+-]+)",
    re.IGNORECASE,
)
_TEMP_LIMIT_RE = re.compile(
    r"^limitTemperature=(\w+)TemperatureLimit,\s*Type=(Lower|Upper),\s*LimitedCells=(\d+)"
    r"(?:.*?Unlimited(?:Tmin|Tmax)=([-+]?(?:nan|inf)|[0-9.eE+-]+))?",
    re.IGNORECASE,
)


def _safe_float(raw: str) -> float | None:
    try:
        return float(raw)
    except ValueError:
        return None


def _is_finite_float(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


@dataclass
class WatchSignal:
    name: str
    severity: str  # critical | warning | info
    summary_it: str
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "severity": self.severity,
            "summary_it": self.summary_it,
            "evidence": dict(self.evidence),
        }


@dataclass
class WatchThresholds:
    """Deterministic signal thresholds (physical/operational bounds, never content caps)."""

    courant_warn_ratio: float = 1.5
    courant_absolute_floor: float = 5.0
    continuity_cumulative_warn: float = 1e-2
    liquid_volume_drift_threshold: float = MAX_LIQUID_VOLUME_DRIFT
    gas_mass_imbalance_threshold: float = MAX_GAS_MASS_IMBALANCE
    residual_growth_factor: float = 10.0
    residual_divergence_floor: float = 1.0
    residual_stall_window: int = 8
    residual_stall_target: float = 1e-3
    residual_stall_rel_improvement: float = 0.01
    dt_collapse_ratio: float = 0.05
    disk_free_min_ratio: float = 0.05
    disk_free_min_bytes: int = 1024 * 1024 * 1024  # 1 GiB free space warning floor
    memory_available_min_ratio: float = 0.10
    output_pressure_ratio: float = 0.85
    heartbeat_stall_seconds: float = 180.0


@dataclass
class LogTailState:
    """Incremental byte-offset state for one solver log file (no caps on total bytes or lines)."""

    offset: int = 0
    inode: tuple[int, int] | None = None
    partial_line: bytes = b""
    lines_scanned: int = 0
    bytes_scanned: int = 0
    last_time_value: float | None = None
    previous_time_value: float | None = None
    time_entries_seen: int = 0
    iterations_seen: int = 0
    fatal_hits: int = 0
    nonfinite_hits: int = 0
    fem_error_hits: int = 0
    fem_diverged_hits: int = 0
    first_fatal_byte_offset: int | None = None
    last_fatal_byte_offset: int | None = None
    alpha_min_seen: float | None = None
    alpha_max_seen: float | None = None
    alpha_violations: int = 0
    alpha_nonfinite_hits: int = 0
    temp_clamp_events: int = 0
    temp_max_limited_cells: int = 0
    temp_nonfinite_hits: int = 0
    temp_unlimited_tmin_k: float | None = None
    temp_unlimited_tmax_k: float | None = None
    courant_max_seen: float | None = None
    courant_baseline_sum: float = 0.0
    courant_baseline_count: int = 0
    courant_latest: float | None = None
    courant_nonfinite_hits: int = 0
    delta_t_initial: float | None = None
    delta_t_peak: float | None = None
    delta_t_min: float | None = None
    delta_t_latest: float | None = None
    continuity_cumulative_max_abs: float | None = None
    continuity_cumulative_latest: float | None = None
    continuity_nonfinite_hits: int = 0
    residual_history: dict[str, deque[float]] = field(default_factory=dict)
    residual_last_initial: dict[str, float] = field(default_factory=dict)
    residual_nonfinite_hits: int = 0
    last_reset_reason: str | None = None
    _last_line_offset: int = 0
    _in_step_residual_seen: set[str] = field(default_factory=set)

    def reset_for_replacement(self, reason: str) -> None:
        fresh = LogTailState(last_reset_reason=reason)
        self.__dict__.update(fresh.__dict__)


def _record_residual(state: LogTailState, field_name: str, initial_val: float, window_size: int) -> None:
    if field_name in state._in_step_residual_seen:
        return
    state._in_step_residual_seen.add(field_name)
    history = state.residual_history.get(field_name)
    if history is None or history.maxlen != window_size:
        existing = list(history) if history is not None else []
        history = deque(existing, maxlen=window_size)
        state.residual_history[field_name] = history
    history.append(initial_val)
    state.residual_last_initial[field_name] = initial_val


def _process_line(state: LogTailState, line: str, line_offset: int, *, stall_window: int) -> None:
    state.lines_scanned += 1
    stripped = line.strip()
    if not stripped:
        return

    if _FATAL_RE.search(stripped):
        state.fatal_hits += 1
        if state.first_fatal_byte_offset is None:
            state.first_fatal_byte_offset = line_offset
        state.last_fatal_byte_offset = line_offset
    if _NONFINITE_RE.search(stripped):
        state.nonfinite_hits += 1
        if state.first_fatal_byte_offset is None:
            state.first_fatal_byte_offset = line_offset
        state.last_fatal_byte_offset = line_offset
    if _ERROR_PATTERN.search(stripped):
        state.fem_error_hits += 1
        if state.first_fatal_byte_offset is None:
            state.first_fatal_byte_offset = line_offset
        state.last_fatal_byte_offset = line_offset
    if _DIVERGED_PATTERN.search(stripped):
        state.fem_diverged_hits += 1

    time_match = _TIME_RE.match(stripped)
    if time_match:
        t_val = _safe_float(time_match.group(1))
        if t_val is not None and math.isfinite(t_val) and t_val >= 0:
            state.previous_time_value = state.last_time_value
            state.last_time_value = t_val
            state.time_entries_seen += 1
            state.iterations_seen += 1
            state._in_step_residual_seen.clear()
        return

    dt_match = _DELTA_T_RE.match(stripped)
    if dt_match:
        dt_val = _safe_float(dt_match.group(1))
        if dt_val is not None and math.isfinite(dt_val) and dt_val > 0:
            if state.delta_t_initial is None:
                state.delta_t_initial = dt_val
            state.delta_t_peak = dt_val if state.delta_t_peak is None else max(state.delta_t_peak, dt_val)
            state.delta_t_min = dt_val if state.delta_t_min is None else min(state.delta_t_min, dt_val)
            state.delta_t_latest = dt_val
        return

    solve_match = _SOLVE_RE.search(stripped)
    if solve_match:
        field_name = solve_match.group(1)
        init_val = _safe_float(solve_match.group(2))
        final_val = _safe_float(solve_match.group(3))
        if init_val is None or final_val is None or not math.isfinite(init_val) or not math.isfinite(final_val):
            state.residual_nonfinite_hits += 1
            state.nonfinite_hits += 1
            if state.first_fatal_byte_offset is None:
                state.first_fatal_byte_offset = line_offset
            state.last_fatal_byte_offset = line_offset
        elif init_val >= 0:
            _record_residual(state, field_name, init_val, stall_window)
        return

    cont_match = _CONTINUITY_RE.search(stripped)
    if cont_match:
        local_v = _safe_float(cont_match.group(1))
        global_v = _safe_float(cont_match.group(2))
        cum_v = _safe_float(cont_match.group(3))
        if any(v is None or not math.isfinite(v) for v in (local_v, global_v, cum_v)):
            state.continuity_nonfinite_hits += 1
            state.nonfinite_hits += 1
        elif cum_v is not None:
            abs_cum = abs(cum_v)
            state.continuity_cumulative_latest = cum_v
            state.continuity_cumulative_max_abs = (
                abs_cum
                if state.continuity_cumulative_max_abs is None
                else max(state.continuity_cumulative_max_abs, abs_cum)
            )
        return

    co_match = _COURANT_RE.search(stripped)
    if co_match:
        co_val = _safe_float(co_match.group(1))
        if co_val is None or not math.isfinite(co_val):
            state.courant_nonfinite_hits += 1
            state.nonfinite_hits += 1
        elif co_val >= 0:
            state.courant_latest = co_val
            state.courant_max_seen = co_val if state.courant_max_seen is None else max(state.courant_max_seen, co_val)
            # Track an early baseline (first 5 samples) to detect sudden relative spikes.
            if state.courant_baseline_count < 5:
                state.courant_baseline_sum += co_val
                state.courant_baseline_count += 1
        return

    alpha_match = _ALPHA_RE.search(stripped)
    if alpha_match:
        amin = _safe_float(alpha_match.group(1))
        amax = _safe_float(alpha_match.group(2))
        if amin is None or amax is None or not math.isfinite(amin) or not math.isfinite(amax):
            state.alpha_nonfinite_hits += 1
            state.alpha_violations += 1
            state.nonfinite_hits += 1
        else:
            state.alpha_min_seen = amin if state.alpha_min_seen is None else min(state.alpha_min_seen, amin)
            state.alpha_max_seen = amax if state.alpha_max_seen is None else max(state.alpha_max_seen, amax)
            if amin < ALPHA_MIN or amax > ALPHA_MAX:
                state.alpha_violations += 1
        return

    temp_match = _TEMP_LIMIT_RE.match(stripped)
    if temp_match:
        cells = int(temp_match.group(3))
        if cells > 0:
            state.temp_clamp_events += 1
            state.temp_max_limited_cells = max(state.temp_max_limited_cells, cells)
        raw_extreme = temp_match.group(4)
        if raw_extreme is not None:
            extreme = _safe_float(raw_extreme)
            if extreme is None or not math.isfinite(extreme):
                state.temp_nonfinite_hits += 1
                state.nonfinite_hits += 1
            elif temp_match.group(2).lower() == "lower":
                state.temp_unlimited_tmin_k = (
                    extreme if state.temp_unlimited_tmin_k is None else min(state.temp_unlimited_tmin_k, extreme)
                )
            else:
                state.temp_unlimited_tmax_k = (
                    extreme if state.temp_unlimited_tmax_k is None else max(state.temp_unlimited_tmax_k, extreme)
                )


def scan_log_from_offset(
    log_path: Path,
    state: LogTailState | None = None,
    *,
    flush_partial: bool = False,
    thresholds: WatchThresholds | None = None,
) -> LogTailState:
    """Incrementally scan ALL unread bytes of ``log_path`` with no byte, event, or line-length cap."""
    cfg = thresholds or WatchThresholds()
    tail = state if state is not None else LogTailState()
    if not log_path.is_file():
        return tail
    try:
        st = log_path.stat()
    except OSError:
        return tail

    current_inode = (st.st_dev, st.st_ino)
    tail.last_reset_reason = None
    if tail.inode is not None and tail.inode != current_inode:
        tail.reset_for_replacement("inode_changed")
    elif st.st_size < tail.offset:
        tail.reset_for_replacement("truncated")
    tail.inode = current_inode

    if st.st_size == tail.offset:
        if flush_partial and tail.partial_line:
            text = tail.partial_line.decode("utf-8", errors="replace")
            _process_line(tail, text, tail._last_line_offset, stall_window=cfg.residual_stall_window)
            tail.partial_line = b""
        return tail

    try:
        with log_path.open("rb") as handle:
            handle.seek(tail.offset)
            while True:
                chunk = handle.read(READ_CHUNK_BYTES)
                if not chunk:
                    break
                chunk_start = tail.offset
                tail.offset += len(chunk)
                tail.bytes_scanned += len(chunk)
                data = tail.partial_line + chunk
                line_start_offset = chunk_start - len(tail.partial_line)
                parts = data.split(b"\n")
                tail.partial_line = parts.pop()
                for raw_line in parts:
                    text = raw_line.rstrip(b"\r").decode("utf-8", errors="replace")
                    _process_line(tail, text, line_start_offset, stall_window=cfg.residual_stall_window)
                    line_start_offset += len(raw_line) + 1
                tail._last_line_offset = line_start_offset
    except OSError:
        return tail

    if flush_partial and tail.partial_line:
        text = tail.partial_line.decode("utf-8", errors="replace")
        _process_line(tail, text, tail._last_line_offset, stall_window=cfg.residual_stall_window)
        tail.partial_line = b""
    return tail


def directory_size_bytes(path: Path) -> int:
    """Compute exact total byte size of regular files under ``path`` without caps."""
    if not path.exists():
        return 0
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += (Path(root) / name).stat(follow_symlinks=False).st_size
            except OSError:
                continue
    return total


def evaluate_signals(
    tail: LogTailState,
    *,
    thresholds: WatchThresholds | None = None,
    courant_setting: float | None = None,
    conservation_metrics: dict[str, Any] | None = None,
    disk_path: Path | None = None,
    disk_usage_snapshot: dict[str, Any] | None = None,
    memory_snapshot: dict[str, Any] | None = None,
    output_dir: Path | None = None,
    output_bytes: int | None = None,
    output_bytes_limit: int | None = None,
    heartbeat_age_s: float | None = None,
    starvation: dict[str, Any] | None = None,
    ownership: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate all 14 deterministic signals and build a numeric-only summary dictionary."""
    cfg = thresholds or WatchThresholds()
    signals: list[WatchSignal] = []

    # 1. solver_fatal_or_nonfinite
    if tail.fatal_hits > 0 or tail.nonfinite_hits > 0 or tail.fem_error_hits > 0:
        signals.append(
            WatchSignal(
                name="solver_fatal_or_nonfinite",
                severity="critical",
                summary_it="Rilevato errore fatale del solver o valore non finito (NaN/Inf) nel log.",
                evidence={
                    "fatal_hits": tail.fatal_hits,
                    "nonfinite_hits": tail.nonfinite_hits,
                    "fem_error_hits": tail.fem_error_hits,
                    "first_fatal_byte_offset": tail.first_fatal_byte_offset,
                    "last_fatal_byte_offset": tail.last_fatal_byte_offset,
                    "bytes_scanned": tail.bytes_scanned,
                },
            )
        )

    # 2. alpha_bound_violation
    if tail.alpha_violations > 0 or tail.alpha_nonfinite_hits > 0:
        signals.append(
            WatchSignal(
                name="alpha_bound_violation",
                severity="critical",
                summary_it="Frazione volumica alpha.air fuori dai limiti fisici ammessi o non finita.",
                evidence={
                    "alpha_violations": tail.alpha_violations,
                    "alpha_nonfinite_hits": tail.alpha_nonfinite_hits,
                    "alpha_min_seen": tail.alpha_min_seen,
                    "alpha_max_seen": tail.alpha_max_seen,
                    "alpha_min_bound": ALPHA_MIN,
                    "alpha_max_bound": ALPHA_MAX,
                },
            )
        )

    # 3. temperature_clamp_active
    if tail.temp_clamp_events > 0 or tail.temp_nonfinite_hits > 0:
        signals.append(
            WatchSignal(
                name="temperature_clamp_active",
                severity="warning" if tail.temp_nonfinite_hits == 0 else "critical",
                summary_it="Limitazione attiva della temperatura (limitTemperature) su una o più celle.",
                evidence={
                    "temp_clamp_events": tail.temp_clamp_events,
                    "temp_max_limited_cells": tail.temp_max_limited_cells,
                    "temp_nonfinite_hits": tail.temp_nonfinite_hits,
                    "temp_unlimited_tmin_k": tail.temp_unlimited_tmin_k,
                    "temp_unlimited_tmax_k": tail.temp_unlimited_tmax_k,
                },
            )
        )

    # 4. residual_divergence
    diverging_fields: dict[str, dict[str, float]] = {}
    for field_name, history in tail.residual_history.items():
        values = list(history)
        if len(values) >= 3:
            first, latest = values[0], values[-1]
            if latest >= cfg.residual_divergence_floor and latest > max(first, 1e-12) * cfg.residual_growth_factor:
                diverging_fields[field_name] = {"start": round(first, 8), "latest": round(latest, 8)}
            elif len(values) >= 4 and all(values[i + 1] > values[i] for i in range(len(values) - 3, len(values) - 1)):
                if values[-1] >= cfg.residual_divergence_floor * 0.5 and values[-1] > max(values[0], 1e-12) * 3.0:
                    diverging_fields[field_name] = {"start": round(first, 8), "latest": round(latest, 8)}
    if diverging_fields or tail.fem_diverged_hits > 0 or tail.residual_nonfinite_hits > 0:
        signals.append(
            WatchSignal(
                name="residual_divergence",
                severity="critical",
                summary_it="Divergenza dei residui rilevata negli ultimi passi del calcolo.",
                evidence={
                    "diverging_field_count": len(diverging_fields),
                    "fem_diverged_hits": tail.fem_diverged_hits,
                    "residual_nonfinite_hits": tail.residual_nonfinite_hits,
                    "max_latest_residual": max(
                        (v for v in tail.residual_last_initial.values() if _is_finite_float(v)),
                        default=None,
                    ),
                },
            )
        )

    # 5. residual_stalled
    stalled_fields: list[str] = []
    if not diverging_fields and cfg.residual_stall_window >= 2:
        for field_name, history in tail.residual_history.items():
            values = list(history)
            if len(values) >= cfg.residual_stall_window:
                first, latest = values[0], values[-1]
                if latest >= cfg.residual_stall_target and first > 0:
                    rel_improvement = (first - latest) / first
                    if rel_improvement < cfg.residual_stall_rel_improvement:
                        stalled_fields.append(field_name)
    if stalled_fields and not diverging_fields:
        signals.append(
            WatchSignal(
                name="residual_stalled",
                severity="warning",
                summary_it="Residui bloccati senza miglioramento apprezzabile sulla finestra osservata.",
                evidence={
                    "stalled_field_count": len(stalled_fields),
                    "stall_window": cfg.residual_stall_window,
                    "max_latest_residual": max(
                        (tail.residual_last_initial[f] for f in stalled_fields if f in tail.residual_last_initial),
                        default=None,
                    ),
                },
            )
        )

    # 6. courant_spike
    baseline_co = (
        (tail.courant_baseline_sum / tail.courant_baseline_count)
        if tail.courant_baseline_count > 0
        else None
    )
    co_limit = (
        max(cfg.courant_absolute_floor, float(courant_setting) * cfg.courant_warn_ratio)
        if _is_finite_float(courant_setting) and float(courant_setting) > 0
        else cfg.courant_absolute_floor
    )
    co_spiked = False
    if tail.courant_nonfinite_hits > 0:
        co_spiked = True
    elif tail.courant_max_seen is not None and tail.courant_max_seen > co_limit:
        co_spiked = True
    elif (
        baseline_co is not None
        and baseline_co > 0
        and tail.courant_latest is not None
        and tail.courant_latest > max(baseline_co * 5.0, 1.0)
    ):
        co_spiked = True
    if co_spiked:
        signals.append(
            WatchSignal(
                name="courant_spike",
                severity="critical",
                summary_it="Picco del numero di Courant oltre la soglia di stabilità numerica.",
                evidence={
                    "courant_max_seen": tail.courant_max_seen,
                    "courant_latest": tail.courant_latest,
                    "courant_baseline": round(baseline_co, 6) if baseline_co is not None else None,
                    "courant_threshold": round(co_limit, 6),
                    "courant_nonfinite_hits": tail.courant_nonfinite_hits,
                },
            )
        )

    # 7. conservation_drift
    cons = conservation_metrics or {}
    liq_drift = cons.get("liquid_volume_drift")
    gas_imbal = cons.get("gas_mass_imbalance")
    cont_exceeded = (
        tail.continuity_cumulative_max_abs is not None
        and tail.continuity_cumulative_max_abs > cfg.continuity_cumulative_warn
    )
    liq_exceeded = _is_finite_float(liq_drift) and abs(float(liq_drift)) > cfg.liquid_volume_drift_threshold
    gas_exceeded = _is_finite_float(gas_imbal) and abs(float(gas_imbal)) > cfg.gas_mass_imbalance_threshold
    if cont_exceeded or liq_exceeded or gas_exceeded or tail.continuity_nonfinite_hits > 0:
        signals.append(
            WatchSignal(
                name="conservation_drift",
                severity="critical",
                summary_it="Deriva di conservazione (continuità, volume liquido o bilancio massa gas).",
                evidence={
                    "continuity_cumulative_max_abs": tail.continuity_cumulative_max_abs,
                    "continuity_nonfinite_hits": tail.continuity_nonfinite_hits,
                    "liquid_volume_drift": float(liq_drift) if _is_finite_float(liq_drift) else None,
                    "liquid_volume_drift_threshold": cfg.liquid_volume_drift_threshold,
                    "gas_mass_imbalance": float(gas_imbal) if _is_finite_float(gas_imbal) else None,
                    "gas_mass_imbalance_threshold": cfg.gas_mass_imbalance_threshold,
                },
            )
        )

    # 8. dt_collapse
    dt_ref = tail.delta_t_peak if tail.delta_t_peak is not None else tail.delta_t_initial
    if (
        dt_ref is not None
        and dt_ref > 0
        and tail.delta_t_latest is not None
        and tail.delta_t_latest < dt_ref * cfg.dt_collapse_ratio
    ):
        signals.append(
            WatchSignal(
                name="dt_collapse",
                severity="warning",
                summary_it="Forte riduzione del passo temporale deltaT rispetto al valore di riferimento.",
                evidence={
                    "delta_t_initial": tail.delta_t_initial,
                    "delta_t_peak": tail.delta_t_peak,
                    "delta_t_latest": tail.delta_t_latest,
                    "delta_t_ratio": round(tail.delta_t_latest / dt_ref, 8),
                    "dt_collapse_ratio_threshold": cfg.dt_collapse_ratio,
                },
            )
        )

    # 9. disk_pressure
    disk_free_bytes: int | None = None
    disk_total_bytes: int | None = None
    if isinstance(disk_usage_snapshot, dict):
        if isinstance(disk_usage_snapshot.get("free_bytes"), int):
            disk_free_bytes = disk_usage_snapshot["free_bytes"]
        if isinstance(disk_usage_snapshot.get("total_bytes"), int):
            disk_total_bytes = disk_usage_snapshot["total_bytes"]
    elif disk_path is not None and disk_path.exists():
        try:
            usage = shutil.disk_usage(disk_path)
            disk_free_bytes = int(usage.free)
            disk_total_bytes = int(usage.total)
        except OSError:
            pass
    if disk_free_bytes is not None:
        free_ratio = (disk_free_bytes / disk_total_bytes) if (disk_total_bytes and disk_total_bytes > 0) else None
        low_bytes = disk_free_bytes < cfg.disk_free_min_bytes
        low_ratio = free_ratio is not None and free_ratio < cfg.disk_free_min_ratio
        if low_bytes or low_ratio:
            signals.append(
                WatchSignal(
                    name="disk_pressure",
                    severity="critical",
                    summary_it="Spazio disco residuo basso sul volume del calcolo.",
                    evidence={
                        "disk_free_bytes": disk_free_bytes,
                        "disk_total_bytes": disk_total_bytes,
                        "disk_free_ratio": round(free_ratio, 4) if free_ratio is not None else None,
                    },
                )
            )

    # 10. memory_pressure
    if isinstance(memory_snapshot, dict):
        mem_ratio = memory_snapshot.get("mem_available_ratio")
        oom_events = int(memory_snapshot.get("oom_events") or 0)
        cg_ratio = memory_snapshot.get("cgroup_memory_ratio")
        if (
            oom_events > 0
            or (_is_finite_float(mem_ratio) and float(mem_ratio) < cfg.memory_available_min_ratio)
            or (_is_finite_float(cg_ratio) and float(cg_ratio) >= 0.90)
        ):
            signals.append(
                WatchSignal(
                    name="memory_pressure",
                    severity="critical",
                    summary_it="Pressione di memoria elevata sull'host o nel cgroup del calcolo.",
                    evidence={
                        "mem_available_ratio": float(mem_ratio) if _is_finite_float(mem_ratio) else None,
                        "cgroup_memory_ratio": float(cg_ratio) if _is_finite_float(cg_ratio) else None,
                        "oom_events": oom_events,
                    },
                )
            )

    # 11. output_pressure
    measured_output_bytes = output_bytes
    if measured_output_bytes is None and output_dir is not None:
        measured_output_bytes = directory_size_bytes(output_dir)
    if (
        measured_output_bytes is not None
        and isinstance(output_bytes_limit, int)
        and output_bytes_limit > 0
    ):
        out_ratio = measured_output_bytes / output_bytes_limit
        if out_ratio >= cfg.output_pressure_ratio:
            signals.append(
                WatchSignal(
                    name="output_pressure",
                    severity="critical",
                    summary_it="Dimensione dei file di output vicina al limite di sicurezza configurato.",
                    evidence={
                        "output_bytes": measured_output_bytes,
                        "output_bytes_limit": output_bytes_limit,
                        "output_ratio": round(out_ratio, 4),
                    },
                )
            )

    # 12. heartbeat_stall
    if _is_finite_float(heartbeat_age_s) and float(heartbeat_age_s) > cfg.heartbeat_stall_seconds:
        signals.append(
            WatchSignal(
                name="heartbeat_stall",
                severity="warning",
                summary_it="Nessun battito o avanzamento osservato entro la soglia morbida di osservazione.",
                evidence={
                    "heartbeat_age_s": round(float(heartbeat_age_s), 3),
                    "heartbeat_stall_threshold_s": cfg.heartbeat_stall_seconds,
                },
            )
        )

    # 13. cpu_starvation_suspected
    if isinstance(starvation, dict) and starvation.get("starvation_suspected") is True:
        signals.append(
            WatchSignal(
                name="cpu_starvation_suspected",
                severity="warning",
                summary_it="Sospetta saturazione CPU rispetto alla quota effettiva assegnata al processo.",
                evidence={
                    "entitlement_source": str(starvation.get("entitlement_source") or "unavailable"),
                    "effective_cores": starvation.get("effective_cores"),
                    "measured_cores": starvation.get("measured_cores"),
                    "utilization_ratio": starvation.get("utilization_ratio"),
                    "uncertainty": str(starvation.get("uncertainty") or "high"),
                    "runnable_thread_count": int(starvation.get("runnable_thread_count") or 0),
                    "io_wait_thread_count": int(starvation.get("io_wait_thread_count") or 0),
                },
            )
        )

    # 14. ownership_anomaly
    if isinstance(ownership, dict):
        own_status = str(ownership.get("ownership_status") or "")
        run_state = str(ownership.get("state") or "")
        certainty = str(ownership.get("liveness_certainty") or "")
        cg_anomaly = bool(ownership.get("cgroup_foreign_member") or ownership.get("cgroup_escape_detected"))
        if (
            run_state == "orphaned"
            or own_status == "legacy_unverified"
            or certainty == "uncertain"
            or cg_anomaly
        ):
            signals.append(
                WatchSignal(
                    name="ownership_anomaly",
                    severity="critical",
                    summary_it="Anomalia di ownership o liveness incerta: il processo non viene interrotto.",
                    evidence={
                        "is_orphaned": run_state == "orphaned",
                        "is_legacy_unverified": own_status == "legacy_unverified",
                        "liveness_uncertain": certainty == "uncertain",
                        "cgroup_anomaly": cg_anomaly,
                    },
                )
            )

    signal_map = {sig.name: sig.to_dict() for sig in signals}
    numeric_summary: dict[str, int | float | bool | None] = {
        "bytes_scanned": tail.bytes_scanned,
        "lines_scanned": tail.lines_scanned,
        "iterations_seen": tail.iterations_seen,
        "last_time_value": tail.last_time_value,
        "fatal_hits": tail.fatal_hits,
        "nonfinite_hits": tail.nonfinite_hits,
        "alpha_violations": tail.alpha_violations,
        "alpha_min_seen": tail.alpha_min_seen,
        "alpha_max_seen": tail.alpha_max_seen,
        "temp_clamp_events": tail.temp_clamp_events,
        "temp_max_limited_cells": tail.temp_max_limited_cells,
        "courant_max_seen": tail.courant_max_seen,
        "courant_latest": tail.courant_latest,
        "continuity_cumulative_max_abs": tail.continuity_cumulative_max_abs,
        "delta_t_latest": tail.delta_t_latest,
        "delta_t_peak": tail.delta_t_peak,
        "diverging_field_count": len(diverging_fields),
        "stalled_field_count": len(stalled_fields),
        "signal_count": len(signals),
        "critical_signal_count": sum(1 for s in signals if s.severity == "critical"),
    }
    if disk_free_bytes is not None:
        numeric_summary["disk_free_bytes"] = disk_free_bytes
    if isinstance(memory_snapshot, dict) and _is_finite_float(memory_snapshot.get("mem_available_ratio")):
        numeric_summary["mem_available_ratio"] = round(float(memory_snapshot["mem_available_ratio"]), 4)
    if measured_output_bytes is not None:
        numeric_summary["output_bytes"] = measured_output_bytes
    if _is_finite_float(heartbeat_age_s):
        numeric_summary["heartbeat_age_s"] = round(float(heartbeat_age_s), 3)
    if isinstance(starvation, dict):
        numeric_summary["starvation_suspected"] = bool(starvation.get("starvation_suspected"))
        if _is_finite_float(starvation.get("utilization_ratio")):
            numeric_summary["cpu_utilization_ratio"] = round(float(starvation["utilization_ratio"]), 4)
        if _is_finite_float(starvation.get("effective_cores")):
            numeric_summary["effective_cores"] = round(float(starvation["effective_cores"]), 4)

    return {
        "signals": [sig.to_dict() for sig in signals],
        "signal_names": [sig.name for sig in signals],
        "signals_by_name": signal_map,
        "has_critical": any(sig.severity == "critical" for sig in signals),
        "numeric_summary": numeric_summary,
        "log_offset": tail.offset,
    }
