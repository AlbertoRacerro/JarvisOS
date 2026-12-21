"""Seeded-error qualification harness for Hermes deterministic answer checkers.

Verifies that every answer checker catches seeded errors at or above the
required recall threshold while keeping false positives on clean controls
at or below the allowed rate. Checkers below target are marked untrusted.
"""
from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .verification import verify_answer

CHECKER_KINDS: tuple[str, ...] = (
    "unit",
    "physical_bounds",
    "magnitude",
    "estimate_vs_calc",
    "reference_value",
    "links",
)

VerifyFn = Callable[[str, list[dict[str, Any]] | None], dict[str, Any]]


@dataclass(frozen=True, slots=True)
class SeededCase:
    kind: str
    answer: str
    tool_outputs: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class CleanCase:
    answer: str
    tool_outputs: tuple[dict[str, Any], ...] = ()


SEEDED_ERROR_CORPUS: tuple[SeededCase, ...] = (
    # unit
    SeededCase("unit", "The mass flow is 5 kgqq."),
    SeededCase("unit", "Pump head is 12 mqqq at design point."),
    SeededCase("unit", "Heat duty is 450 kWxyz."),
    SeededCase("unit", "Pressure drop is 30 Paqq."),
    # physical_bounds
    SeededCase("physical_bounds", "Outlet temperature is -15 K."),
    SeededCase("physical_bounds", "Absolute pressure is -2 bar."),
    SeededCase("physical_bounds", "Fluid density is -100 kg/m3."),
    SeededCase("physical_bounds", "Components: 65% + 45% in the mixture."),
    # magnitude
    SeededCase("magnitude", "The density is 100 kg/m3.", ({"density": {"value": 1000, "unit": "kg/m3"}},)),
    SeededCase("magnitude", "The output power is 50 W.", ({"power": {"value": 5, "unit": "kW"}},)),
    SeededCase("magnitude", "Calculated mass is 2000 kg.", ({"value": 100, "unit": "kg"},)),
    SeededCase("magnitude", "Pressure drop is 250 kPa.", ({"pressure_drop": {"value": 2500, "unit": "Pa"}},)),
    # estimate_vs_calc
    SeededCase("estimate_vs_calc", "Back-of-envelope estimate: 100 W; calculated: 1500 W."),
    SeededCase("estimate_vs_calc", "Order of magnitude estimate: 2 kW; computed value: 25000 W."),
    SeededCase("estimate_vs_calc", "Stima: 50 kg/s; risultato calcolato: 600 kg/s."),
    SeededCase("estimate_vs_calc", "Real calculation gives 2 bar (estimate was 500 Pa)."),
    # reference_value
    SeededCase("reference_value", "Freshwater density is 100 kg/m3 at standard conditions."),
    SeededCase("reference_value", "Standard gravity is 98.1 m/s2."),
    SeededCase("reference_value", "Standard atmospheric pressure is 1013.25 kPa."),
    SeededCase("reference_value", "Water specific heat capacity is 41840 J/(kg*K)."),
    # links
    SeededCase("links", "See the datasheet at [NIST]( )."),
    SeededCase("links", "Reference link: [Spec](http://bad url/page)."),
    SeededCase("links", "Documentation is hosted at https:// for details."),
    SeededCase("links", "Broken reference [empty]() in appendix."),
)

CLEAN_CONTROL_CORPUS: tuple[CleanCase, ...] = (
    CleanCase("Freshwater density is 1000 kg/m3 at 293 K."),
    CleanCase("Seawater density is 1025 kg/m3 and standard gravity is 9.81 m/s2."),
    CleanCase("Standard atmospheric pressure is 101.325 kPa (1.01325 bar)."),
    CleanCase("Water dynamic viscosity at 20 C is 1.002 mPa*s."),
    CleanCase("Water specific heat capacity is 4184 J/(kg*K)."),
    CleanCase("Air density at 20 C is 1.204 kg/m3."),
    CleanCase("Gauge pressure is -1 bar while absolute pressure is 0.01 bar."),
    CleanCase("Components: 60% + 40% total 100%."),
    CleanCase("The density is 998 kg/m3.", ({"density": {"value": 1000, "unit": "kg/m3"}},)),
    CleanCase("The output power is 4.8 kW.", ({"power": {"value": 4800, "unit": "W"}},)),
    CleanCase("Estimate: 100 W; calculated: 120 W."),
    CleanCase("Back-of-envelope estimate: 1 kW; computed: 1150 W."),
    CleanCase("Stima: 10 m/s; calcolo: 14 m/s."),
    CleanCase("Estimated pressure drop: 1 bar; calculated pressure drop: 1.2 bar."),
    CleanCase("Single calculated value without an estimate pair: 1500 W."),
    CleanCase("Incompatible units in separate clauses: estimate 100 W; calculated 200 kg."),
    CleanCase("See [NIST WebBook](https://webbook.nist.gov/chemistry/) for properties."),
    CleanCase('Reference: [ISO 2533](https://www.iso.org/standard/7472.html "ISO 2533").'),
    CleanCase("Local dev endpoint example http://localhost:8000 is valid syntax."),
    CleanCase("Normal prose without numbers, units, or links."),
)


def qualify_checkers(
    verify_fn: VerifyFn = verify_answer,
    *,
    min_catch_rate: float = 0.9,
    max_false_positive_rate: float = 0.05,
) -> dict[str, Any]:
    """Run seeded-error and clean-control qualification across every checker."""
    seeded_by_kind: dict[str, list[SeededCase]] = {kind: [] for kind in CHECKER_KINDS}
    for case in SEEDED_ERROR_CORPUS:
        seeded_by_kind[case.kind].append(case)

    clean_results: list[set[str]] = []
    for clean in CLEAN_CONTROL_CORPUS:
        res = verify_fn(clean.answer, list(clean.tool_outputs) or None)
        clean_results.append({str(c["kind"]) for c in res.get("checks", [])})

    total_clean = len(CLEAN_CONTROL_CORPUS)
    checkers_report: dict[str, dict[str, Any]] = {}
    all_trusted = True

    for kind in CHECKER_KINDS:
        cases = seeded_by_kind[kind]
        caught = 0
        for case in cases:
            res = verify_fn(case.answer, list(case.tool_outputs) or None)
            kinds = {str(c["kind"]) for c in res.get("checks", [])}
            if kind in kinds:
                caught += 1
        total_seeded = len(cases)
        catch_rate = caught / total_seeded if total_seeded else 0.0
        false_positives = sum(1 for kinds in clean_results if kind in kinds)
        false_positive_rate = false_positives / total_clean if total_clean else 0.0
        trusted = catch_rate >= min_catch_rate and false_positive_rate <= max_false_positive_rate
        if not trusted:
            all_trusted = False
        checkers_report[kind] = {
            "caught": caught,
            "total_seeded": total_seeded,
            "catch_rate": round(catch_rate, 4),
            "false_positives": false_positives,
            "total_clean": total_clean,
            "false_positive_rate": round(false_positive_rate, 4),
            "trusted": trusted,
        }

    return {
        "min_catch_rate": min_catch_rate,
        "max_false_positive_rate": max_false_positive_rate,
        "all_trusted": all_trusted,
        "checkers": checkers_report,
    }


def trusted_checker_kinds(report: dict[str, Any]) -> frozenset[str]:
    """Return only checker kinds marked trusted=True in a qualification report."""
    checkers = report.get("checkers", {})
    if not isinstance(checkers, dict):
        return frozenset()
    return frozenset(
        kind for kind, stats in checkers.items() if isinstance(stats, dict) and stats.get("trusted") is True
    )


if __name__ == "__main__":
    report = qualify_checkers()
    print(json.dumps(report, indent=2, sort_keys=True))
    sys.exit(0 if report["all_trusted"] else 1)
