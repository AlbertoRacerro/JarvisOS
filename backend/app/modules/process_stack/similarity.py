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
