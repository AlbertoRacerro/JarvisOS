"""Deterministic residual analysis of a dynamic run channel against measured values (spec 396).

Pure NumPy: no I/O, no model call, no randomness. The finding rule is a screening aid; it says "check", never
"the model is wrong".
"""

from __future__ import annotations

from typing import Any

import numpy as np

MIN_POINTS = 4  # fewer usable points cannot support any statistic below
MIN_POINTS_FOR_FINDING = 8  # below this a rank correlation is too easy to reach by chance
MIN_ABS_RHO = 0.4  # a moderate rank correlation; weaker ones are not worth pointing at
MIN_SPREAD_OVER_RMSE = 0.25  # bin means must differ by a quarter of the typical error to matter in practice
TOD_EDGES = (0.0, 6.0, 12.0, 18.0, 24.0)
BIN_LABELS = ("low", "middle", "high")

_HINTS = {
    "par": "light response",
    "temperature": "temperature response",
    "time_of_day_h": "day/night terms (respiration, photoinhibition recovery)",
    "elapsed_h": "slow drift (fouling, adaptation, a missing loss term)",
}
_NAMES = {"par": "light (PAR)", "temperature": "temperature", "time_of_day_h": "time of day", "elapsed_h": "elapsed time"}


def _refuse(code: str, reason: str) -> dict[str, Any]:
    return {"status": "refused", "code": code, "reason": reason}


def _num(value: float) -> float | None:
    value = float(value)
    return value if np.isfinite(value) else None


def _interpolate(model_t: np.ndarray, values: np.ndarray, at: np.ndarray) -> np.ndarray:
    """Linear interpolation; at a repeated model time the last (post-event) row is used."""
    last = len(model_t) - 1
    idx = np.clip(np.searchsorted(model_t, at, side="right") - 1, 0, last)
    nxt = np.minimum(idx + 1, last)
    span = model_t[nxt] - model_t[idx]
    safe = np.where(span > 0, span, 1.0)
    frac = np.where(span > 0, (at - model_t[idx]) / safe, 0.0)
    return values[idx] + frac * (values[nxt] - values[idx])


def _ranks(values: np.ndarray) -> np.ndarray:
    order = np.argsort(values, kind="stable")
    sorted_values = values[order]
    ranks = np.empty(len(values), dtype=np.float64)
    start = 0
    while start < len(values):
        stop = start
        while stop + 1 < len(values) and sorted_values[stop + 1] == sorted_values[start]:
            stop += 1
        ranks[order[start:stop + 1]] = (start + stop) / 2.0 + 1.0
        start = stop + 1
    return ranks


def _spearman(driver: np.ndarray, residual: np.ndarray) -> float | None:
    if np.ptp(driver) == 0 or np.ptp(residual) == 0:
        return None
    a, b = _ranks(driver) - _ranks(driver).mean(), _ranks(residual) - _ranks(residual).mean()
    denom = float(np.sqrt((a * a).sum() * (b * b).sum()))
    return _num((a * b).sum() / denom) if denom > 0 else None


def _bin(label: str, driver: np.ndarray, residual: np.ndarray) -> dict[str, Any]:
    if not len(residual):
        return {"label": label, "n": 0, "driver_min": None, "driver_max": None, "mean_residual": None}
    return {"label": label, "n": int(len(residual)), "driver_min": _num(driver.min()), "driver_max": _num(driver.max()),
            "mean_residual": _num(residual.mean())}


def _bins(name: str, driver: np.ndarray, residual: np.ndarray) -> list[dict[str, Any]]:
    if name == "time_of_day_h":
        out = []
        for lo, hi in zip(TOD_EDGES[:-1], TOD_EDGES[1:], strict=True):
            mask = (driver >= lo) & (driver < hi)
            out.append(_bin(f"{lo:g}-{hi:g} h", driver[mask], residual[mask]))
        return out
    order = np.argsort(driver, kind="stable")  # equal-count bins; ties in the driver may straddle a boundary
    return [_bin(label, driver[part], residual[part])
            for label, part in zip(BIN_LABELS, np.array_split(order, 3), strict=True)]


def _message(flagged: list[dict[str, Any]], bias: float, rmse: float) -> str:
    if flagged:
        top = flagged[0]
        name = top["driver"]
        return f"The model misses when {_NAMES[name]} is {top['extreme_bin']}: check the {_HINTS[name]}"
    if rmse > 0 and abs(bias) >= MIN_SPREAD_OVER_RMSE * rmse:
        side = "above" if bias > 0 else "below"
        return f"The residual is a constant offset: measured sits {abs(bias):.4g} {side} the model on average"
    return "No structured residual found at this sample size"


def analyse(model_t_s: Any, model_values: Any, measured_t_s: Any, measured_values: Any,
            drivers: dict[str, Any], start_epoch: float, utc_offset_hours: float) -> dict[str, Any]:
    try:
        mt, mv = np.asarray(model_t_s, dtype=np.float64), np.asarray(model_values, dtype=np.float64)
        ot, ov = np.asarray(measured_t_s, dtype=np.float64), np.asarray(measured_values, dtype=np.float64)
        grid = {str(k): np.asarray(v, dtype=np.float64) for k, v in drivers.items()}
        start, offset = float(start_epoch), float(utc_offset_hours)
    except (TypeError, ValueError):
        return _refuse("INVALID_INPUT", "The model or measured values are not numeric")
    if mt.ndim != 1 or mv.ndim != 1 or ot.ndim != 1 or ov.ndim != 1:
        return _refuse("LENGTH_MISMATCH", "Times and values must be flat lists")
    if len(mt) != len(mv) or len(ot) != len(ov) or any(v.shape != mt.shape for v in grid.values()):
        return _refuse("LENGTH_MISMATCH", "Times and values must have the same length")
    if not len(mt) or not np.all(np.isfinite(mt)) or not np.all(np.isfinite(ot)):
        return _refuse("NONFINITE_TIME", "Every time must be a finite number of seconds")
    if not (np.isfinite(start) and np.isfinite(offset)) or np.any(np.diff(mt) < 0):
        return _refuse("INVALID_INPUT", "The run times are not usable")

    inside = (ot >= mt[0]) & (ot <= mt[-1])
    n_outside = int((~inside).sum())
    ot, ov = ot[inside], ov[inside]
    model_at = _interpolate(mt, mv, ot)
    driver_at = {name: _interpolate(mt, values, ot) for name, values in grid.items()}
    driver_at["time_of_day_h"] = np.mod((start + ot) / 3600.0 + offset, 24.0)
    driver_at["elapsed_h"] = ot / 3600.0
    ok = np.isfinite(ov) & np.isfinite(model_at)
    for values in driver_at.values():
        ok &= np.isfinite(values)
    n_nonfinite = int((~ok).sum())
    ot, ov, model_at = ot[ok], ov[ok], model_at[ok]
    driver_at = {name: values[ok] for name, values in driver_at.items()}
    if len(ot) < MIN_POINTS:
        return _refuse("TOO_FEW_POINTS", f"At least {MIN_POINTS} measured points inside the run are needed; "
                       f"{len(ot)} usable ({n_outside} outside the run, {n_nonfinite} not finite)")

    order = np.argsort(ot, kind="stable")
    ot, ov, model_at = ot[order], ov[order], model_at[order]
    driver_at = {name: values[order] for name, values in driver_at.items()}
    r = ov - model_at
    n = len(r)
    bias, rmse, mae = float(r.mean()), float(np.sqrt((r * r).mean())), float(np.abs(r).mean())
    mean_abs = float(np.abs(ov).mean())
    centred = r - bias
    denom = float((centred * centred).sum())
    lag1 = _num((centred[:-1] * centred[1:]).sum() / denom) if n >= 3 and denom > 0 else None
    summary = {"n_used": n, "n_dropped_outside": n_outside, "n_dropped_nonfinite": n_nonfinite,
               "bias": bias, "rmse": rmse, "mae": mae,
               "relative_bias": bias / mean_abs if mean_abs > 0 else None, "lag1_autocorrelation": lag1}

    rows: list[dict[str, Any]] = []
    for name in (*grid, "time_of_day_h", "elapsed_h"):
        bins = _bins(name, driver_at[name], r)
        rho = _spearman(driver_at[name], r)
        means = [b["mean_residual"] for b in bins if b["mean_residual"] is not None]
        spread = max(means) - min(means) if means else 0.0
        flagged = (n >= MIN_POINTS_FOR_FINDING and rho is not None and abs(rho) >= MIN_ABS_RHO
                   and rmse > 0 and spread >= MIN_SPREAD_OVER_RMSE * rmse)
        row: dict[str, Any] = {"driver": name, "spearman_rho": rho, "bins": bins, "bin_spread": spread,
                               "flagged": bool(flagged), "hint": _HINTS.get(name)}
        if flagged:
            # The extreme bin is the one with the largest |mean residual|; for the three-bin drivers only the
            # outer bins count, so the wording is "high" or "low" for the driver.
            pool = bins if name == "time_of_day_h" else [bins[0], bins[2]]
            pool = [b for b in pool if b["mean_residual"] is not None]
            extreme = max(pool, key=lambda b: abs(b["mean_residual"]))
            row["extreme_bin"] = extreme["label"]
            row["direction"] = "measured above model" if extreme["mean_residual"] > 0 else "measured below model"
        rows.append(row)
    flagged_rows = sorted((row for row in rows if row["flagged"]), key=lambda row: -abs(row["spearman_rho"]))
    return {"status": "ok", "summary": summary, "drivers": rows,
            "flagged": [row["driver"] for row in flagged_rows],
            "message": _message(flagged_rows, bias, rmse)}
