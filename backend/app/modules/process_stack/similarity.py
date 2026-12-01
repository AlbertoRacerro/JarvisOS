"""Dimensionless groups of a ``PhotobioreactorT1`` unit and a group-by-group similarity comparison (spec 399).

Pure functions: the caller supplies the parsed SI parameters and the water properties, so Re and its regime come from
the same source as ``pbr_unit.hydraulics`` (``pbr_unit.water_properties``).
"""
from __future__ import annotations

import math
from typing import Any, Final

from fluids.friction import LAMINAR_TRANSITION_PIPE

from app.modules.process_stack.correlations import TURBULENT_RE_MIN

GRAVITY: Final = 9.80665
GROUP_ORDER: Final = ("reynolds", "froude", "aspect_ratio", "oxygen_removal_number")
_NEAR_LOG_LIMIT: Final = math.log(1.25)
_MODERATE_LOG_LIMIT: Final = math.log(2.0)


def reynolds_regime(reynolds: float) -> str:
    if reynolds < LAMINAR_TRANSITION_PIPE:
        return "laminar"
    return "transitional_regime" if reynolds < TURBULENT_RE_MIN else "turbulent"


def unit_groups(params: dict[str, float], props: dict[str, float]) -> dict[str, dict[str, Any]]:
    """Dimensionless groups of one tubular unit from its SI parameters and water ``density`` / ``dynamic_viscosity``."""
    diameter, length, velocity = params["tube_inner_diameter"], params["tube_length"], params["liquid_velocity"]
    reynolds = velocity * diameter * props["density"] / props["dynamic_viscosity"]
    return {
        "reynolds": {"value": reynolds, "formula": "rho*v*D/mu", "regime": reynolds_regime(reynolds)},
        "froude": {"value": velocity / math.sqrt(GRAVITY * diameter), "formula": "v/sqrt(g*D)", "regime": None},
        "aspect_ratio": {"value": length / diameter, "formula": "L/D", "regime": None},
        "oxygen_removal_number": {"value": params["oxygen_kla"] * length / velocity, "formula": "kLa*L/v",
                                  "regime": None},
    }


def compare_groups(reference: dict[str, dict[str, Any]], candidate: dict[str, dict[str, Any]],
                   tolerance: float) -> list[dict[str, Any]]:
    """Per group: both values, candidate/reference ratio and whether the group is preserved.

    A group is preserved when the ratio lies in [1/(1+tolerance), 1+tolerance] and, for a group with a regime, the
    regime is the same. Groups whose regime changed come first.
    """
    rows: list[dict[str, Any]] = []
    for name in GROUP_ORDER:
        if name not in reference or name not in candidate:
            continue
        ref, cand = reference[name], candidate[name]
        ref_value, cand_value = float(ref["value"]), float(cand["value"])
        ratio = cand_value / ref_value if ref_value != 0.0 else None
        within = cand_value == 0.0 if ratio is None else 1.0 / (1.0 + tolerance) <= ratio <= 1.0 + tolerance
        regime_changed = ref.get("regime") is not None and ref.get("regime") != cand.get("regime")
        if regime_changed:
            reason = f"{ref['regime']} against {cand['regime']}"
        elif not within:
            reason = "ratio undefined, reference is 0" if ratio is None else f"ratio {ratio:.3g}"
        else:
            reason = None
        rows.append({"group": name, "formula": ref["formula"], "reference": ref_value, "candidate": cand_value,
                     "ratio": ratio, "reference_regime": ref.get("regime"), "candidate_regime": cand.get("regime"),
                     "regime_changed": regime_changed, "preserved": reason is None, "reason": reason})
    rows.sort(key=lambda row: not row["regime_changed"])
    return rows


def comparison_message(rows: list[dict[str, Any]]) -> str:
    kept = sum(1 for row in rows if row["preserved"])
    text = f"{kept} of {len(rows)} groups preserved."
    lost = [f"{row['group']} ({row['reason']})" for row in rows if not row["preserved"]]
    return f"{text} Not preserved: {', '.join(lost)}." if lost else text


def group_distance(reference: dict[str, dict[str, Any]], candidate: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """RMS log-ratio distance and reliability band across shared dimensionless groups (spec 400)."""
    rows: list[dict[str, Any]] = []
    for name in GROUP_ORDER:
        if name not in reference or name not in candidate:
            continue
        ref, cand = reference[name], candidate[name]
        ref_value, cand_value = float(ref["value"]), float(cand["value"])
        regime_changed = ref.get("regime") is not None and ref.get("regime") != cand.get("regime")
        ratio: float | None = None
        log_distance: float | None = None
        comparable = False
        if math.isfinite(ref_value) and math.isfinite(cand_value):
            if ref_value > 0.0 and cand_value > 0.0:
                candidate_ratio = cand_value / ref_value
                if math.isfinite(candidate_ratio) and candidate_ratio > 0.0:
                    ratio = candidate_ratio
                    log_distance = abs(math.log(candidate_ratio))
                    comparable = True
            elif ref_value == 0.0 and cand_value == 0.0:
                ratio = 1.0
                log_distance = 0.0
                comparable = True
        rows.append({
            "group": name,
            "formula": ref.get("formula"),
            "reference": ref_value,
            "candidate": cand_value,
            "ratio": ratio,
            "log_distance": log_distance,
            "comparable": comparable,
            "reference_regime": ref.get("regime"),
            "candidate_regime": cand.get("regime"),
            "regime_changed": regime_changed,
        })

    any_regime_changed = any(row["regime_changed"] for row in rows)
    all_comparable = bool(rows) and all(row["comparable"] for row in rows)
    if all_comparable:
        log_distances = [float(row["log_distance"]) for row in rows]
        rms = math.sqrt(sum(d**2 for d in log_distances) / len(log_distances))
        rms_log_distance: float | None = rms
        effective_factor: float | None = math.exp(rms)
        score = math.exp(-rms)
    else:
        rms_log_distance = None
        effective_factor = None
        score = 0.0

    if any_regime_changed or rms_log_distance is None or rms_log_distance > _MODERATE_LOG_LIMIT:
        reliability = "extrapolated"
    elif rms_log_distance <= _NEAR_LOG_LIMIT:
        reliability = "near_validated"
    else:
        reliability = "moderate_extrapolation"

    largest_gap_group: str | None = None
    if rows:
        regime_row = next((row for row in rows if row["regime_changed"]), None)
        uncomparable_row = next((row for row in rows if not row["comparable"]), None)
        if regime_row is not None:
            largest_gap_group = str(regime_row["group"])
        elif uncomparable_row is not None:
            largest_gap_group = str(uncomparable_row["group"])
        else:
            largest_gap_group = str(max(rows, key=lambda row: float(row["log_distance"]))["group"])

    return {
        "rms_log_distance": rms_log_distance,
        "effective_factor": effective_factor,
        "score": score,
        "regime_changed": any_regime_changed,
        "reliability": reliability,
        "largest_gap_group": largest_gap_group,
        "group_distances": rows,
    }


def _distance_message(nearest_case: dict[str, Any], distance: dict[str, Any]) -> str:
    label = f"{nearest_case['case_id']} ({nearest_case['unit']})"
    reliability = distance["reliability"]
    score = distance["score"]
    factor = distance["effective_factor"]
    gap = distance["largest_gap_group"]
    if reliability == "near_validated":
        return f"Near validated case {label}: effective factor {factor:.2f}x (score {score:.2f}), same regime."
    if reliability == "moderate_extrapolation":
        return (
            f"Moderate extrapolation from validated case {label}: "
            f"effective factor {factor:.2f}x (score {score:.2f}), largest gap in {gap}."
        )
    if distance["regime_changed"]:
        regime_row = next((row for row in distance["group_distances"] if row["regime_changed"]), None)
        regime_detail = (
            f"{regime_row['group']} ({regime_row['reference_regime']} against {regime_row['candidate_regime']})"
            if regime_row is not None
            else str(gap)
        )
        factor_text = f", effective factor {factor:.2f}x" if factor is not None else ""
        return (
            f"Extrapolated from validated case {label}: regime change on {regime_detail}"
            f"{factor_text} (score {score:.2f})."
        )
    if factor is None:
        return f"Extrapolated from validated case {label}: uncomparable group {gap} (score {score:.2f})."
    return (
        f"Extrapolated from validated case {label}: "
        f"effective factor {factor:.2f}x (score {score:.2f}), largest gap in {gap}."
    )


def nearest_validated(candidate: dict[str, dict[str, Any]], references: list[dict[str, Any]]) -> dict[str, Any]:
    """Select the nearest validated reference unit deterministically and derive reliability (spec 400)."""
    if not references:
        return {
            "reliability": "unvalidated",
            "score": None,
            "rms_log_distance": None,
            "effective_factor": None,
            "regime_changed": False,
            "largest_gap_group": None,
            "nearest_case": None,
            "group_distances": [],
            "message": "No validated cases with tubular photobioreactor units were found; reliability is unvalidated.",
        }

    best: tuple[tuple[bool, bool, float, str, str, str], dict[str, Any], dict[str, Any]] | None = None
    for ref in references:
        dist = group_distance(ref["groups"], candidate)
        rms = dist["rms_log_distance"]
        key = (
            rms is None,
            bool(dist["regime_changed"]),
            rms if rms is not None else math.inf,
            str(ref["case_id"]),
            str(ref["unit"]),
            str(ref["verdict_id"]),
        )
        if best is None or key < best[0]:
            best = (key, ref, dist)

    assert best is not None
    _, chosen, distance = best
    nearest_case = {
        "case_id": chosen["case_id"],
        "verdict_id": chosen["verdict_id"],
        "workspace_name": chosen["workspace_name"],
        "unit": chosen["unit"],
        "run_id": chosen["run_id"],
        "deviation": chosen["deviation"],
    }
    return {
        **distance,
        "nearest_case": nearest_case,
        "message": _distance_message(nearest_case, distance),
    }
