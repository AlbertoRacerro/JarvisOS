"""Exposure along a timed track (spec 504): dose, mean, dark time, dark spells and transitions.

``G`` is linear in time over each segment. A segment that crosses the threshold is split at the
crossing and equality is light. An instant has no duration, so touching the threshold at one sample
neither splits a dark spell nor counts as a transition.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

METRICS = ("duration_s", "dose_j_m2", "mean_w_m2", "dark_time_s", "longest_dark_s", "transitions")


class ExposureError(ValueError):
    pass


def exposure(times: np.ndarray, irradiance_w_m2: np.ndarray, threshold_w_m2: float) -> dict[str, Any]:
    """``times`` and ``irradiance_w_m2`` of the timed samples; ``mean_w_m2`` is None for zero duration."""
    t = np.asarray(times, dtype=float)
    g = np.asarray(irradiance_w_m2, dtype=float)
    if t.ndim != 1 or t.shape != g.shape:
        raise ExposureError("times and G must be two lists of the same length")
    if not (np.isfinite(t).all() and np.isfinite(g).all() and np.isfinite(threshold_w_m2)):
        raise ExposureError("non-finite time, G or threshold")
    if (g < 0).any() or threshold_w_m2 < 0:
        raise ExposureError("G and the threshold cannot be negative")
    dt = np.diff(t)
    if (dt <= 0).any():
        raise ExposureError("times must increase")

    cumulative = np.concatenate(([0.0], np.cumsum(0.5 * (g[:-1] + g[1:]) * dt))) if len(t) else np.empty(0)
    duration = float(t[-1] - t[0]) if len(t) else 0.0
    dose = float(cumulative[-1]) if len(t) else 0.0
    # Pieces of one state each, in time order: a crossing segment gives two.
    low, high = g[:-1] < threshold_w_m2, g[1:] < threshold_w_m2
    crossing = low != high
    fraction = np.ones(len(dt))
    fraction[crossing] = (threshold_w_m2 - g[:-1][crossing]) / (g[1:][crossing] - g[:-1][crossing])
    length = np.stack((fraction * dt, (1.0 - fraction) * dt), axis=1).reshape(-1)
    dark = np.stack((low, high), axis=1).reshape(-1)
    real = length > 0
    length, dark = length[real], dark[real]
    change = np.concatenate(([True], dark[1:] != dark[:-1])) if len(dark) else np.empty(0, dtype=bool)
    runs = np.add.reduceat(length, np.nonzero(change)[0]) if len(dark) else np.empty(0)
    dark_runs = runs[dark[change]] if len(dark) else runs
    return {
        "duration_s": duration,
        "dose_j_m2": dose,
        "mean_w_m2": dose / duration if duration > 0 else None,
        "dark_time_s": float(dark_runs.sum()),
        "longest_dark_s": float(dark_runs.max()) if len(dark_runs) else 0.0,
        "transitions": max(int(change.sum()) - 1, 0),
        "cumulative_j_m2": cumulative,
    }


def distribution(tracks: Sequence[Mapping[str, Any]], dropped_seeds: int = 0) -> dict[str, Any]:
    """Equal weight per complete track; every other track is counted under why it is left out.

    ``tracks`` carry ``complete``, ``end`` and ``exposure``.
    """
    included = [track["exposure"] for track in tracks if track["complete"]]
    reasons: dict[str, int] = {}
    for track in tracks:
        if not track["complete"]:
            reasons[track["end"]] = reasons.get(track["end"], 0) + 1
    if dropped_seeds:
        reasons["seed_dropped"] = dropped_seeds
    metrics: dict[str, Any] = {}
    for name in METRICS:
        values = sorted(item[name] for item in included if item[name] is not None)
        metrics[name] = {
            "values": values,
            "mean": float(np.mean(values)) if values else None,
            "min": values[0] if values else None,
            "median": float(np.median(values)) if values else None,
            "max": values[-1] if values else None,
        }
    return {"included": len(included), "excluded": sum(reasons.values()), "excluded_reasons": reasons,
            "metrics": metrics}


def expose_tracks(tracks: Sequence[Mapping[str, Any]], sample_irradiance_w_m2: Sequence[np.ndarray],
                  threshold_w_m2: float, dropped_seeds: int = 0) -> dict[str, Any]:
    """Exposure of each track over its timed samples, and the distribution over the complete ones.

    Tracks and ``G`` are only read, so a new threshold changes nothing but these derived values.
    """
    if len(tracks) != len(sample_irradiance_w_m2):
        raise ExposureError("one G history is needed for each track")
    exposed = []
    for track, g in zip(tracks, sample_irradiance_w_m2, strict=True):
        if len(g) != len(track["points"]):
            raise ExposureError("one G value is needed for each track sample")
        times = track["times"]
        exposed.append({"seed_index": track["seed_index"], "end": track["end"], "complete": track["complete"],
                        "exposure": exposure(times, np.asarray(g)[:len(times)], threshold_w_m2)})
    return {"threshold_w_m2": float(threshold_w_m2), "tracks": exposed,
            "distribution": distribution(exposed, dropped_seeds)}


def benchmark_verdict(requested: Mapping[str, Any],
                      checks: Sequence[tuple[str, float | None, float, float]]) -> dict[str, Any]:
    """Compare ``(name, value, reference, allowed absolute difference)`` without touching the requested result.

    A mismatch or a missing value labels the run unvalidated; the requested result is returned as it is.
    """
    rows = []
    for name, value, reference, band in checks:
        difference = None if value is None or not np.isfinite(value) else float(value) - float(reference)
        rows.append({"name": name, "value": value, "reference": reference, "band": band, "difference": difference,
                     "passed": difference is not None and abs(difference) <= band})
    validated = bool(rows) and all(row["passed"] for row in rows)
    return {"requested": requested, "benchmark": rows, "validated": validated,
            "label": "validated" if validated else "unvalidated"}
