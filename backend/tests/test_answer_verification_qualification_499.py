"""Tests for Spec 499: estimate_vs_calc, verified reference values, links, and checker qualification."""
from __future__ import annotations

from typing import Any

from app.modules.agents.hermes.checker_qualification import (
    CHECKER_KINDS,
    qualify_checkers,
    trusted_checker_kinds,
)
from app.modules.agents.hermes.verification import VERIFIED_REFERENCE_VALUES, verify_answer


def _kinds(result: dict[str, Any]) -> set[str]:
    return {check["kind"] for check in result["checks"]}


def _assert_event_safe(result: dict[str, Any]) -> None:
    for check in result["checks"]:
        assert len(check["summary"]) <= 200
        assert "/" not in check["summary"]


def test_estimate_vs_calc_flags_10x_and_passes_agreeing_pairs() -> None:
    # 10x+ discrepancy with unit conversion (1 kW vs 15000 W -> 15x)
    res = verify_answer("Back-of-envelope estimate: 1 kW; calculated power: 15000 W.")
    assert res["status"] == "warnings"
    assert "estimate_vs_calc" in _kinds(res)
    _assert_event_safe(res)

    # <= 0.1x discrepancy (2 bar = 200 kPa vs 2500 Pa -> 0.0125x)
    res_low = verify_answer("Estimated pressure drop: 2 bar; real calculation: 2500 Pa.")
    assert "estimate_vs_calc" in _kinds(res_low)
    _assert_event_safe(res_low)

    # Italian markers: stima vs calcolo / risultato
    res_it = verify_answer("Stima: 50 kg/s; risultato calcolato: 600 kg/s.")
    assert "estimate_vs_calc" in _kinds(res_it)
    _assert_event_safe(res_it)

    # Clean agreeing estimate (< 10x) with unit conversion (1 kW vs 1200 W -> 1.2x)
    clean_agree = verify_answer("Estimate: 1 kW; calculated: 1200 W.")
    assert clean_agree["status"] == "passed"

    # Clean single number without estimate pair
    clean_single = verify_answer("The calculated power is 1500 W.")
    assert clean_single["status"] == "passed"

    # Incompatible units (W vs kg) must not trigger false positive
    clean_incompat = verify_answer("Estimate: 100 W; calculated mass: 1500 kg.")
    assert "estimate_vs_calc" not in _kinds(clean_incompat)


def test_estimate_vs_calc_pairs_results_without_crossing_quantities() -> None:
    for answer in (
        "Estimate: 1 W; calculated: 1 W. Estimate: 100 W; calculated: 100 W.",
        "Estimated pump power: 1 W; calculated motor power: 120 W.",
        "Calculated pump power: 1200 W; estimated pump power: 1 kW.",
        "Potenza pompa calcolata: 1200 W; potenza pompa stimata: 1 kW.",
    ):
        assert "estimate_vs_calc" not in _kinds(verify_answer(answer)), answer

    for answer in (
        "Estimate: 1 W; calculated: 1 W. Estimate: 100 W; calculated: 1000 W.",
        "Estimated pump power: 1 W; calculated pump power: 120 W.",
        "Calculated pump power: 12000 W; estimated pump power: 1 kW.",
        "Potenza pompa calcolata: 12000 W; potenza pompa stimata: 1 kW.",
    ):
        assert "estimate_vs_calc" in _kinds(verify_answer(answer)), answer


def test_verified_reference_values_and_checks() -> None:
    required_names = {
        "freshwater_density",
        "seawater_density",
        "water_dynamic_viscosity_20c",
        "standard_atmospheric_pressure",
        "standard_gravity",
        "water_specific_heat",
        "air_density_20c",
    }
    present_names = {entry["name"] for entry in VERIFIED_REFERENCE_VALUES}
    assert required_names <= present_names
    for entry in VERIFIED_REFERENCE_VALUES:
        assert isinstance(entry["source"], str) and entry["source"].strip()
        assert entry["tolerance_factor"] > 1.0
        assert entry["aliases"]

    # Clean textbook values pass (including adjacent comma-separated constants with same units)
    clean = verify_answer(
        "Freshwater density is 1000 kg/m3, air density is 1.204 kg/m3, "
        "seawater density is 1025 kg/m3, standard gravity is 9.81 m/s2, "
        "standard atmospheric pressure is 101.325 kPa, and "
        "water specific heat capacity is 4184 J/(kg*K)."
    )
    assert clean["status"] == "passed"

    # 10x wrong water density, gravity, atmospheric pressure flagged
    for bad_text in (
        "Freshwater density is 100 kg/m3.",
        "Standard gravity is 98.1 m/s2.",
        "Standard atmospheric pressure is 1013.25 kPa.",
        "Water dynamic viscosity is 0.1 Pa*s.",
    ):
        res = verify_answer(bad_text)
        assert "reference_value" in _kinds(res), f"Expected reference_value warning for: {bad_text}"
        _assert_event_safe(res)


def test_links_check() -> None:
    clean = verify_answer("See [NIST WebBook](https://webbook.nist.gov/chemistry/) for details.")
    assert clean["status"] == "passed"

    for bad_text in (
        "Broken [empty]().",
        "Broken [space](http://bad url/page).",
        "Broken bare URL https:// in text.",
    ):
        res = verify_answer(bad_text)
        assert "links" in _kinds(res), f"Expected links warning for: {bad_text}"
        _assert_event_safe(res)


def test_qualify_checkers_passes_builtin_and_rejects_weakened_checker() -> None:
    report = qualify_checkers()
    assert report["all_trusted"] is True
    assert set(report["checkers"]) == set(CHECKER_KINDS)
    for kind, stats in report["checkers"].items():
        assert stats["catch_rate"] >= 0.9, f"{kind} catch_rate too low: {stats}"
        assert stats["false_positive_rate"] <= 0.05, f"{kind} fpr too high: {stats}"
        assert stats["trusted"] is True
    assert trusted_checker_kinds(report) == frozenset(CHECKER_KINDS)

    # Deliberately weaken the 'links' checker so it misses all seeded link errors
    def weakened_verify(answer: str, tool_outputs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        res = verify_answer(answer, tool_outputs)
        filtered = [c for c in res["checks"] if c["kind"] != "links"]
        return {"status": "warnings" if filtered else "passed", "warning_count": len(filtered), "checks": filtered}

    degraded_report = qualify_checkers(weakened_verify)
    assert degraded_report["all_trusted"] is False
    assert degraded_report["checkers"]["links"]["trusted"] is False
    assert degraded_report["checkers"]["links"]["catch_rate"] == 0.0
    assert "links" not in trusted_checker_kinds(degraded_report)
    assert "estimate_vs_calc" in trusted_checker_kinds(degraded_report)
