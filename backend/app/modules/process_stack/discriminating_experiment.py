"""Deterministic ranking of measurements that distinguish completed dynamic runs."""

from __future__ import annotations

import itertools
from typing import Any

import numpy as np

from app.modules.process_stack.residual_analysis import _interpolate

CLEAR_SCORE = 3.0  # Three standard deviations is a clear single-measurement separation.
MIN_SEPARABLE_SCORE = 2.0  # Below two standard deviations is not a useful single measurement.


def _refuse(code: str, reason: str) -> dict[str, Any]:
    return {"status": "refused", "code": code, "reason": reason}


def _clock_hour(start_epoch: float, elapsed_s: float, offset: float) -> float:
    return float(np.mod((start_epoch + elapsed_s) / 3600.0 + offset, 24.0))


def _rank(runs: list[dict[str, Any]], noise: dict[str, dict[str, float]], default_rel: float) -> dict[str, Any]:
    if len(runs) < 2:
        return _refuse("TOO_FEW_RUNS", "At least two succeeded runs are needed")
    if len(runs) > 6:
        return _refuse("TOO_MANY_RUNS", "At most six succeeded runs can be compared")
    if not np.isfinite(default_rel) or not 0 <= default_rel <= 1:
        return _refuse("INVALID_NOISE", "Relative measurement noise must be between zero and one")

    times: list[np.ndarray] = []
    values_by_run: list[dict[str, np.ndarray]] = []
    channels: set[str] | None = None
    for run in runs:
        t = np.asarray(run["t_s"], dtype=np.float64)
        if t.ndim != 1 or len(t) == 0 or not np.all(np.isfinite(t)) or np.any(np.diff(t) < 0):
            return _refuse("INVALID_RUN", "Run times must be a non-empty, finite, ordered series")
        values: dict[str, np.ndarray] = {}
        for name, source in run.items():
            if name in {"t_s", "label", "job_id", "start_epoch", "utc_offset_hours"}:
                continue
            array = np.asarray(source, dtype=np.float64)
            if array.ndim != 1 or array.shape != t.shape:
                return _refuse("INVALID_RUN", "Every run channel must match its time series")
            values[str(name)] = array
        times.append(t)
        values_by_run.append(values)
        channels = set(values) if channels is None else channels.intersection(values)

    common = sorted(channels or set())
    if not common:
        return _refuse("NO_COMMON_CHANNEL", "The runs have no channel in common")

    common_start = max(float(t[0]) for t in times)
    common_end = min(float(t[-1]) for t in times)
    if common_start > common_end:
        return _refuse("NO_COMMON_SPAN", "The runs do not overlap in time")
    grid = times[0][(times[0] >= common_start) & (times[0] <= common_end)]
    if len(grid) < 2:
        return _refuse("NO_COMMON_SPAN", "The common time span has fewer than two points on the first run's grid")

    try:
        start_epoch = float(runs[0].get("start_epoch", 0.0))
        offset = float(runs[0].get("utc_offset_hours", 0.0))
        if not np.isfinite(start_epoch) or not np.isfinite(offset):
            return _refuse("INVALID_RUN", "The run start time or UTC offset is not finite")
        noise_config: dict[str, tuple[float, float, bool]] = {}
        for channel in common:
            specification = noise.get(channel, {})
            if not isinstance(specification, dict):
                return _refuse("INVALID_NOISE", "Noise settings must provide abs and/or rel numbers per channel")
            # A channel the user describes uses exactly what was given; only undescribed channels take the default.
            assumed = channel not in noise
            absolute = float(specification.get("abs", 0.0))
            relative = float(specification.get("rel", default_rel if assumed else 0.0))
            if (not np.isfinite(absolute) or not np.isfinite(relative) or absolute < 0
                    or not 0 <= relative <= 1):
                return _refuse("INVALID_NOISE", "Absolute noise must be non-negative and relative noise between zero and one")
            noise_config[channel] = (absolute, relative, assumed)

        interpolated = {
            channel: [_interpolate(t, values[channel], grid) for t, values in zip(times, values_by_run, strict=True)]
            for channel in common
        }
        run_labels = [str(run.get("label") or f"Run {index + 1}") for index, run in enumerate(runs)]
        pair_indices = list(itertools.combinations(range(len(runs)), 2))
        best_pairs: dict[tuple[int, int], dict[str, Any] | None] = {pair: None for pair in pair_indices}
        best_channels: list[dict[str, Any]] = []

        for channel in common:
            absolute, relative, assumed = noise_config[channel]
            predicted = np.vstack(interpolated[channel])  # (runs, grid)
            with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
                sigma = np.hypot(absolute, relative * np.abs(predicted).mean(axis=0))
                separations = np.vstack([np.abs(predicted[left] - predicted[right]) / sigma
                                         for left, right in pair_indices])  # (pairs, grid)
            valid = (np.all(np.isfinite(predicted), axis=0) & np.isfinite(sigma) & (sigma > 0)
                     & np.all(np.isfinite(separations), axis=0))
            if not valid.any():
                continue
            scores = np.where(valid, separations.min(axis=0), -np.inf)
            at_index = int(np.argmax(scores))  # first maximum: the earliest time on ties
            at = float(grid[at_index])
            best_channels.append({
                "channel": channel,
                "t_s": at,
                "elapsed_h": at / 3600.0,
                "clock_h": _clock_hour(start_epoch, at, offset),
                "values": [{"label": label, "job_id": runs[index].get("job_id"),
                            "value": float(predicted[index, at_index])} for index, label in enumerate(run_labels)],
                "sigma": float(sigma[at_index]),
                "noise_assumed": assumed,
                "score": float(scores[at_index]),
                "pairs": [{"run_a": run_labels[left], "run_b": run_labels[right],
                           "separation": float(separations[number, at_index])}
                          for number, (left, right) in enumerate(pair_indices)],
            })
            for number, pair in enumerate(pair_indices):
                row = np.where(valid, separations[number], -np.inf)
                pair_index = int(np.argmax(row))
                separation = float(row[pair_index])
                previous = best_pairs[pair]
                if previous is None or separation > previous["separation"]:
                    best_pairs[pair] = {
                        "run_a": run_labels[pair[0]], "run_b": run_labels[pair[1]],
                        "channel": channel, "t_s": float(grid[pair_index]), "separation": separation,
                        "separable": separation >= MIN_SEPARABLE_SCORE,
                    }

        if not best_channels:
            return _refuse("NO_CANDIDATES", "No measurement point has finite predictions and positive finite noise")

        best_channels.sort(key=lambda candidate: (-candidate["score"], candidate["channel"]))
        candidates = best_channels[:10]
        top = candidates[0]
        score = top["score"]
        repeats_needed = int(np.ceil((CLEAR_SCORE / score) ** 2)) if 0 < score < CLEAR_SCORE else None
        minutes = int(round(top["clock_h"] * 60)) % 1440
        clock = f"{minutes // 60:02d}:{minutes % 60:02d}"
        if score >= CLEAR_SCORE:
            verdict = "clear"
            message = (f"Measure {top['channel']} at about {top['elapsed_h']:.3g} h "
                       f"(clock {clock}): the hypotheses differ there "
                       f"by at least {score:.3g}σ")
        elif score >= MIN_SEPARABLE_SCORE:
            verdict = "marginal"
            message = (f"Measure {top['channel']} at about {top['elapsed_h']:.3g} h "
                       f"(clock {clock}): the hypotheses differ there "
                       f"by at least {score:.3g}σ")
        else:
            verdict = "not separable by one measurement"
            weakest = min(top["pairs"], key=lambda pair: pair["separation"])
            message = (f"No single measurement separates {weakest['run_a']} and {weakest['run_b']} "
                       f"at the stated noise (best is {score:.3g}σ)")
        return {
            "status": "ok",
            "candidates": candidates,
            "pairs": [best_pairs[pair] or {
                "run_a": run_labels[pair[0]], "run_b": run_labels[pair[1]], "channel": None,
                "t_s": None, "separation": 0.0, "separable": False,
            } for pair in pair_indices],
            "verdict": verdict,
            "repeats_needed": repeats_needed,
            "message": message,
        }
    except Exception:
        return _refuse("INVALID_INPUT", "The runs, channels or noise settings are not usable")


def rank(runs: list[dict[str, Any]], noise: dict[str, dict[str, float]], default_rel: float) -> dict[str, Any]:
    """Rank existing channel/time points without allowing malformed input to escape as an exception."""
    try:
        if not isinstance(runs, list) or not isinstance(noise, dict):
            return _refuse("INVALID_INPUT", "Runs and noise settings must be lists and mappings")
        return _rank(runs, noise, float(default_rel))
    except Exception:
        return _refuse("INVALID_INPUT", "The runs, channels or noise settings are not usable")
