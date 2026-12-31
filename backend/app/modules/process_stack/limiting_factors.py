"""Deterministic, read-only limiting-factor map over succeeded dynamic PBR runs (spec 401)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import numpy as np

from app.modules.bio_models import slab
from app.modules.photobioreactor import pbr_core
from app.modules.process_stack import dynamic_engine, pbr_unit

_DAYTIME_THRESHOLD_PAR = 0.0
_UNLIMITED_THRESHOLD = 0.95
_TIE_BREAK_ORDER: tuple[str, ...] = ("light", "co2", "nitrogen", "temperature")
_SHARE_KEYS: tuple[str, ...] = ("light", "temperature", "nitrogen", "co2", "none")
_FACTOR_LABELS: dict[str, str] = {
    "light": "Light",
    "temperature": "Temperature",
    "nitrogen": "Nitrogen",
    "co2": "CO2",
}


def _trapezoidal_weights(t_s: np.ndarray) -> np.ndarray:
    n = len(t_s)
    if n == 0:
        return np.zeros(0, dtype=np.float64)
    if n == 1:
        return np.ones(1, dtype=np.float64)
    dt = np.maximum(0.0, np.diff(t_s))
    weights = np.zeros(n, dtype=np.float64)
    weights[0] = 0.5 * dt[0]
    if n > 2:
        weights[1:-1] = 0.5 * (dt[:-1] + dt[1:])
    weights[-1] = 0.5 * dt[-1]
    return weights


def _downsample_indices(n_samples: int, max_points: int) -> np.ndarray:
    if n_samples <= 0:
        return np.zeros(0, dtype=np.int64)
    capped = max(1, int(max_points))
    if n_samples <= capped:
        return np.arange(n_samples, dtype=np.int64)
    if capped == 1:
        return np.array([0], dtype=np.int64)
    return np.unique(np.round(np.linspace(0, n_samples - 1, capped)).astype(np.int64))


def _clamp01(value: float) -> float:
    return min(1.0, max(0.0, float(value)))


def _not_modeled_factor() -> dict[str, Any]:
    return {
        "status": "not_modeled",
        "daytime_mean": None,
        "daytime_min": None,
        "daytime_max": None,
        "min_at_h": None,
    }


def _active_factor_stats(
    values: np.ndarray,
    t_s: np.ndarray,
    daytime_mask: np.ndarray,
    daytime_weights: np.ndarray,
) -> dict[str, Any]:
    if not np.any(daytime_mask):
        return {
            "status": "active",
            "daytime_mean": None,
            "daytime_min": None,
            "daytime_max": None,
            "min_at_h": None,
        }
    day_vals = values[daytime_mask]
    day_times = t_s[daytime_mask]
    weight_sum = float(np.sum(daytime_weights))
    if weight_sum > 0.0:
        mean_val = float(np.sum(day_vals * daytime_weights) / weight_sum)
    else:
        mean_val = float(np.mean(day_vals))
    min_idx = int(np.argmin(day_vals))
    return {
        "status": "active",
        "daytime_mean": mean_val,
        "daytime_min": float(np.min(day_vals)),
        "daytime_max": float(np.max(day_vals)),
        "min_at_h": float(day_times[min_idx] / 3600.0),
    }


def _pick_dominant(shares: dict[str, float]) -> str:
    best_key = "none"
    best_share = -1.0
    for key in (*_TIE_BREAK_ORDER, "none"):
        val = shares.get(key, 0.0)
        if val > best_share:
            best_share = val
            best_key = key
    return best_key


def _unit_headline(
    tag: str,
    dominant_daytime_factor: str,
    daytime_hours: float,
    total_hours: float,
    daytime_shares: dict[str, float],
    mean_daytime_mu_fraction: float,
    factors: dict[str, dict[str, Any]],
    o2_diagnostic: dict[str, Any],
) -> str:
    if dominant_daytime_factor == "dark":
        text = f"{tag}: no daytime illumination (100% dark across {total_hours:.1f} h)."
    elif dominant_daytime_factor == "none":
        share_pct = daytime_shares["none"] * 100.0
        text = (
            f"{tag}: growth is near capacity for {share_pct:.0f}% of daytime "
            f"({daytime_hours:.1f} h light, mean mu/mu_max {mean_daytime_mu_fraction:.2f})."
        )
    else:
        label = _FACTOR_LABELS.get(dominant_daytime_factor, dominant_daytime_factor)
        share_pct = daytime_shares[dominant_daytime_factor] * 100.0
        info = factors[dominant_daytime_factor]
        mean_val = info["daytime_mean"]
        min_val = info["daytime_min"]
        min_at = info["min_at_h"]
        mean_txt = f"{mean_val:.2f}" if isinstance(mean_val, int | float) else "n/a"
        min_txt = f"{min_val:.2f}" if isinstance(min_val, int | float) else "n/a"
        at_txt = f"{min_at:.1f} h" if isinstance(min_at, int | float) else "n/a"
        text = (
            f"{tag}: {label} is the primary daytime limiting factor "
            f"({share_pct:.0f}% of {daytime_hours:.1f} h light, mean factor {mean_txt}, "
            f"min {min_txt} at {at_txt})."
        )
    if o2_diagnostic.get("supersaturated"):
        ratio = o2_diagnostic.get("max_saturation_ratio")
        ratio_txt = f"{ratio:.1f}x" if isinstance(ratio, int | float) else ">2x"
        text += f" O2 supersaturated (max {ratio_txt} saturation; inhibition not modeled)."
    return text


def _analyse_pbr_unit(
    unit: dict[str, Any],
    snapshot: dynamic_engine.Snapshot,
    scenario: dict[str, Any],
    series: dict[str, np.ndarray],
    t_s: np.ndarray,
    weights_s: np.ndarray,
    max_points: int,
) -> dict[str, Any]:
    tag = str(unit["tag"])
    unit_type = str(dynamic_engine._unit_type(unit))
    growth = dynamic_engine._growth_for_unit(unit, dark=False)
    optics_geometry = scenario.get("optics_geometry", {}).get(tag, "cylinder")
    back_wall_albedo = float(scenario.get("back_wall_albedo", {}).get(tag, 0.0))
    if (optics_geometry != "cylinder" or back_wall_albedo != 0.0) and isinstance(growth, pbr_unit.Growth):
        growth = replace(
            growth,
            optics_geometry=optics_geometry,
            back_wall_albedo=back_wall_albedo,
        )

    n_samples = len(t_s)
    par_arr = (
        np.asarray(series["par"], dtype=np.float64)
        if "par" in series
        else np.zeros(n_samples, dtype=np.float64)
    )
    x_arr = (
        np.asarray(series[f"{tag}_X"], dtype=np.float64)
        if f"{tag}_X" in series
        else np.zeros(n_samples, dtype=np.float64)
    )
    n_arr = (
        np.asarray(series[f"{tag}_N"], dtype=np.float64)
        if f"{tag}_N" in series
        else np.zeros(n_samples, dtype=np.float64)
    )

    thermal_mode = str(scenario.get("thermal_mode", "prescribed"))
    if thermal_mode == "state" and f"{tag}_T_K" in series:
        temp_arr = np.asarray(series[f"{tag}_T_K"], dtype=np.float64)
    elif f"{tag}_temperature" in series:
        temp_arr = np.asarray(series[f"{tag}_temperature"], dtype=np.float64)
    elif "temperature" in series:
        temp_arr = np.asarray(series["temperature"], dtype=np.float64)
    else:
        temp_arr = np.full(n_samples, float(growth.temperature_mean), dtype=np.float64)

    carbon_mode = str(scenario.get("carbon_mode", "off"))
    k_co2 = float(scenario.get("co2_half_saturation_mol_m3", 0.0))
    co2_key = f"{tag}_co2_aq_mol_m3"
    co2_active = carbon_mode == "state" and k_co2 > 0.0 and co2_key in series
    co2_arr = np.asarray(series[co2_key], dtype=np.float64) if co2_active else None

    wall_transmittance = float(scenario.get("wall_transmittance", {}).get(tag, 1.0))
    wall_fouling_rate = float(scenario.get("wall_fouling_rate_1_s", {}).get(tag, 0.0))
    wall_fouling_floor = float(scenario.get("wall_fouling_floor", {}).get(tag, 0.0))

    has_t2 = "optics_t2" in unit
    handoff = unit["optics_t2"]["intervals"] if has_t2 else None

    eff_par_arr = np.zeros(n_samples, dtype=np.float64)
    f_light_arr = np.zeros(n_samples, dtype=np.float64)
    f_temp_arr = np.zeros(n_samples, dtype=np.float64)
    f_n_arr = np.zeros(n_samples, dtype=np.float64)
    f_co2_arr = np.ones(n_samples, dtype=np.float64)
    mu_eff_arr = np.zeros(n_samples, dtype=np.float64)
    mu_frac_arr = np.zeros(n_samples, dtype=np.float64)
    dominant: list[str] = []

    mu_max_h = float(growth.mu_max_h)
    k_n = float(growth.nitrogen_half_saturation)

    for k in range(n_samples):
        elapsed = float(t_s[k])
        wall_factor = slab.wall_transmission_factor(
            elapsed,
            wall_transmittance,
            wall_fouling_rate,
            wall_fouling_floor,
        )
        if has_t2 and handoff is not None:
            optics_step = dynamic_engine._optics_index(snapshot, elapsed)
            effective_par = float(handoff["i0_eq"][optics_step]) * wall_factor
            diffuse_fraction: float | None = float(handoff["diffuse_fraction"][optics_step])
        else:
            effective_par = float(par_arr[k]) * wall_factor
            diffuse_fraction = None

        t_k = float(temp_arr[k])
        x_k = float(x_arr[k])
        n_k = float(n_arr[k])

        f_light = float(growth.light(effective_par, x_k, diffuse_fraction)) if effective_par > 0.0 else 0.0
        f_temperature = float(growth.thermal(t_k))
        f_nitrogen = float(pbr_core.nitrogen_factor(n_k, k_n))

        if co2_active and co2_arr is not None:
            co2_val = max(0.0, float(co2_arr[k]))
            f_co2 = co2_val / (k_co2 + co2_val)
        else:
            f_co2 = 1.0

        if effective_par > 0.0 and f_temperature > 0.0:
            mu_eff = mu_max_h * f_light * f_temperature * f_nitrogen
            if co2_active:
                mu_eff = mu_eff * f_co2
        else:
            mu_eff = 0.0
        mu_fraction = mu_eff / mu_max_h if mu_max_h > 0.0 else 0.0

        eff_par_arr[k] = effective_par
        f_light_arr[k] = f_light
        f_temp_arr[k] = f_temperature
        f_n_arr[k] = f_nitrogen
        f_co2_arr[k] = f_co2
        mu_eff_arr[k] = mu_eff
        mu_frac_arr[k] = mu_fraction

        if effective_par <= _DAYTIME_THRESHOLD_PAR:
            dominant.append("dark")
        else:
            active_clamped: dict[str, float] = {
                "light": _clamp01(f_light),
                "temperature": _clamp01(f_temperature),
                "nitrogen": _clamp01(f_nitrogen),
            }
            if co2_active:
                active_clamped["co2"] = _clamp01(f_co2)
            if all(val >= _UNLIMITED_THRESHOLD for val in active_clamped.values()):
                dominant.append("none")
            else:
                min_name = _TIE_BREAK_ORDER[0]
                min_val = float("inf")
                for factor_name in _TIE_BREAK_ORDER:
                    if factor_name in active_clamped and active_clamped[factor_name] < min_val:
                        min_val = active_clamped[factor_name]
                        min_name = factor_name
                dominant.append(min_name)

    daytime_mask = eff_par_arr > _DAYTIME_THRESHOLD_PAR
    hours_weights = weights_s / 3600.0
    total_hours = float((t_s[-1] - t_s[0]) / 3600.0) if n_samples >= 2 else 0.0
    daytime_hours = float(np.sum(hours_weights[daytime_mask])) if n_samples >= 2 else 0.0
    dark_hours = float(np.sum(hours_weights[~daytime_mask])) if n_samples >= 2 else 0.0

    day_weights = hours_weights[daytime_mask]
    if n_samples == 1 and np.any(daytime_mask):
        day_weights = np.ones(1, dtype=np.float64)
    elif float(np.sum(day_weights)) == 0.0 and np.any(daytime_mask):
        day_weights = np.ones(int(np.sum(daytime_mask)), dtype=np.float64)

    dom_arr = np.asarray(dominant, dtype=object)
    day_dom = dom_arr[daytime_mask]
    day_weight_sum = float(np.sum(day_weights))

    has_daytime = bool(np.any(daytime_mask)) and (n_samples == 1 or daytime_hours > 0.0)
    if has_daytime and day_weight_sum > 0.0:
        daytime_shares = {
            key: float(np.sum(day_weights[day_dom == key]) / day_weight_sum)
            for key in _SHARE_KEYS
        }
        dominant_daytime_factor = _pick_dominant(daytime_shares)
        mean_daytime_mu_fraction = float(np.sum(mu_frac_arr[daytime_mask] * day_weights) / day_weight_sum)
    else:
        daytime_shares = {key: 0.0 for key in _SHARE_KEYS}
        dominant_daytime_factor = "dark"
        mean_daytime_mu_fraction = 0.0

    stats_mask = daytime_mask if has_daytime else np.zeros(n_samples, dtype=bool)
    factors: dict[str, dict[str, Any]] = {
        "light": _active_factor_stats(f_light_arr, t_s, stats_mask, day_weights),
        "temperature": _active_factor_stats(f_temp_arr, t_s, stats_mask, day_weights),
        "nitrogen": _active_factor_stats(f_n_arr, t_s, stats_mask, day_weights),
        "co2": (
            _active_factor_stats(f_co2_arr, t_s, stats_mask, day_weights)
            if co2_active
            else _not_modeled_factor()
        ),
        "o2_inhibition": _not_modeled_factor(),
    }

    o2_key = f"{tag}_O2"
    o2_sat = float(growth.oxygen_saturation)
    max_o2: float | None = None
    if o2_key in series and len(series[o2_key]) > 0:
        o2_arr = np.asarray(series[o2_key], dtype=np.float64)
        finite_o2 = o2_arr[np.isfinite(o2_arr)]
        if len(finite_o2) > 0:
            max_o2 = float(np.max(finite_o2))
    max_ratio: float | None = (max_o2 / o2_sat) if (max_o2 is not None and o2_sat > 0.0) else None
    supersaturated = bool(max_ratio is not None and max_ratio > 2.0)
    o2_diagnostic: dict[str, Any] = {
        "max_o2": max_o2,
        "oxygen_saturation": o2_sat,
        "max_saturation_ratio": max_ratio,
        "supersaturated": supersaturated,
    }

    unit_headline = _unit_headline(
        tag,
        dominant_daytime_factor,
        daytime_hours,
        total_hours,
        daytime_shares,
        mean_daytime_mu_fraction,
        factors,
        o2_diagnostic,
    )

    idx = _downsample_indices(n_samples, max_points)
    downsampled_series: dict[str, list[Any]] = {
        "t_s": [float(t_s[i]) for i in idx],
        "dominant": [dominant[int(i)] for i in idx],
        "f_light": [float(f_light_arr[i]) for i in idx],
        "f_temperature": [float(f_temp_arr[i]) for i in idx],
        "f_nitrogen": [float(f_n_arr[i]) for i in idx],
        "f_co2": [float(f_co2_arr[i]) for i in idx] if co2_active else [None for _ in idx],
        "mu_eff": [float(mu_eff_arr[i]) for i in idx],
        "mu_fraction": [float(mu_frac_arr[i]) for i in idx],
    }

    return {
        "tag": tag,
        "unit_type": unit_type,
        "mu_max_h": mu_max_h,
        "daytime_hours": daytime_hours,
        "dark_hours": dark_hours,
        "total_hours": total_hours,
        "dominant_daytime_factor": dominant_daytime_factor,
        "daytime_shares": daytime_shares,
        "mean_daytime_mu_fraction": mean_daytime_mu_fraction,
        "factors": factors,
        "o2_diagnostic": o2_diagnostic,
        "headline": unit_headline,
        "series": downsampled_series,
    }


def analyse_run(
    snapshot_payload: dict[str, Any],
    series: dict[str, np.ndarray],
    *,
    # cap: chart downsampling target for plot payload; statistics integrate over all t_s samples
    max_points: int = 240,
) -> dict[str, Any]:
    """Compute a read-only limiting-factor map for every PhotobioreactorT1 unit in a run."""
    t_s = np.asarray(series.get("t_s", ()), dtype=np.float64)
    weights_s = _trapezoidal_weights(t_s)
    scenario = dict(snapshot_payload.get("scenario") or {})
    snapshot = dynamic_engine.Snapshot(
        snapshot_payload,
        str(snapshot_payload.get("snapshot_digest", "")),
    )

    unit_results: list[dict[str, Any]] = []
    skipped_units: list[dict[str, str]] = []
    for unit in snapshot_payload.get("units", []):
        tag = str(unit.get("tag", ""))
        unit_type = str(dynamic_engine._unit_type(unit))
        if unit_type != "PhotobioreactorT1":
            skipped_units.append({
                "tag": tag,
                "unit_type": unit_type,
                "reason": "dark_unit",
            })
            continue
        unit_results.append(
            _analyse_pbr_unit(unit, snapshot, scenario, series, t_s, weights_s, max_points)
        )

    if not unit_results:
        dominant_factor = "none"
        headline = "No PhotobioreactorT1 units were analysed in this run."
    elif len(unit_results) == 1:
        dominant_factor = str(unit_results[0]["dominant_daytime_factor"])
        headline = str(unit_results[0]["headline"])
    else:
        total_day_h = sum(float(u["daytime_hours"]) for u in unit_results)
        if total_day_h > 0.0:
            agg_shares = {
                key: sum(float(u["daytime_shares"][key]) * float(u["daytime_hours"]) for u in unit_results) / total_day_h
                for key in _SHARE_KEYS
            }
            dominant_factor = _pick_dominant(agg_shares)
        else:
            dominant_factor = "dark"
        sup_tags = [str(u["tag"]) for u in unit_results if u["o2_diagnostic"].get("supersaturated")]
        headline = (
            f"{len(unit_results)} PBR units analysed; overall dominant daytime factor: "
            f"{_FACTOR_LABELS.get(dominant_factor, dominant_factor)}."
        )
        if sup_tags:
            headline += f" O2 supersaturated in {', '.join(sup_tags)} (inhibition not modeled)."

    return {
        "status": "ok",
        "unit_count": len(unit_results),
        "dominant_factor": dominant_factor,
        "headline": headline,
        "units": unit_results,
        "skipped_units": skipped_units,
    }
