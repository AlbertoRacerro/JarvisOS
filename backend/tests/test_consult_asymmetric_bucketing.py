"""Asymmetric fixed bands in outgoing questions: one band, never a symmetric range around the private value."""

from __future__ import annotations

import math
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
import search_guard as guard  # noqa: E402

from app.core import packs  # noqa: E402
from app.modules.consult import gate  # noqa: E402
from app.modules.consult.outgoing_query import _measures, loosen_numbers, prepare_outgoing_query, widen_numbers  # noqa: E402


@pytest.fixture(autouse=True)
def _zephyr_pack():
    packs._load.cache_clear()
    yield
    packs._load.cache_clear()


def _band(text: str) -> tuple[float, float]:
    found = re.search(r"(-?\d+(?:\.\d+)?)(?:\s+to\s+|-)(-?\d+(?:\.\d+)?)", text)
    assert found is not None, text
    return float(found.group(1)), float(found.group(2))


@pytest.mark.parametrize(("written", "sent", "value"), [
    ("pipe 63 cm", "pipe 45-100 cm", 63.0),
    ("tube 42 mm", "tube 15-45 mm", 42.0),
    ("water at 28 °C", "water at 25-45 °C", 28.0),
    ("solution at pH 7.4", "solution at pH 5.5-8", 7.4),
    ("mixture 18%", "mixture 7-20%", 18.0),
])
def test_exact_values_take_fixed_asymmetric_bands(written, sent, value):
    assert widen_numbers(written) == sent
    low, high = _band(sent)
    assert low <= value <= high
    assert abs((low + high) / 2 - value) > 1e-9
    assert abs(math.sqrt(low * high) - value) > 1e-9


def test_a_generic_band_is_never_the_symmetric_half_to_double():
    sent = widen_numbers("pipe 63 cm")
    assert sent == "pipe 45-100 cm"
    assert _band(sent) == (45.0, 100.0)
    assert _band(sent) != (63 / 2, 63 * 2)


@pytest.mark.parametrize(("written_list", "sent"), [
    (["pipe 46 cm", "pipe 63 cm", "pipe 63,5 cm", "pipe 99 cm"], "pipe 45-100 cm"),
    (["tube 16 mm", "tube 42 mm", "tube 44 mm"], "tube 15-45 mm"),
    (["water at 26 °C", "water at 28 °C", "water at 44 °C"], "water at 25-45 °C"),
    (["solution at pH 6", "solution at pH 7.4", "solution at pH 7,4", "solution at pH 7.9"], "solution at pH 5.5-8"),
    (["mixture 8%", "mixture 18%", "mixture 19%"], "mixture 7-20%"),
])
def test_values_in_one_band_collapse_to_the_identical_band(written_list, sent):
    assert [widen_numbers(written) for written in written_list] == [sent] * len(written_list)


@pytest.mark.parametrize("written", [
    "measure 0.05 bar",
    "measure 0.53 bar",
    "measure 1.3 bar",
    "measure 4.2 L/min",
    "measure 9.9 mm",
    "measure 42 mm",
    "measure 63 cm",
    "measure 250 mm",
    "measure 2000 mm",
])
def test_positive_bands_span_at_least_two_and_match_the_search_guard_mask(written):
    sent = widen_numbers(written)
    low, high = _band(sent)
    assert high / low >= 2
    assert (high - low) / low > 0.20
    assert guard._mask_generic_ranges(sent).split() == ["measure"]
    assert gate._wide_range_spans(sent)


@pytest.mark.parametrize(("written", "sent"), [
    ("tube 0.63 cm", "tube 0.45-1 cm"),
    ("tube 63 cm", "tube 45-100 cm"),
    ("tube 6300 cm", "tube 4500-10000 cm"),
    ("fitting Ø63 mm", "fitting Ø45-100 mm"),
    ("fitting Ø63", "fitting Ø45-100"),
    ("tube 40-60 mm", "tube 15-100 mm"),
    ("tube 127-254 mm", "tube 100-750 mm"),
    ("pipes of 10-20 cm and waves of 1-2 m", "pipes of 10-20 cm and waves of 1-2 m"),
])
def test_fixed_bands_scale_and_cover_narrow_ranges(written, sent):
    assert widen_numbers(written) == sent


@pytest.mark.parametrize(("written", "sent"), [
    ("water at 28 °C", "water at 25-45 °C"),
    ("air at -10 °C", "air at -15 to 5 °C"),
    ("from -5 to 30 °C", "from -15 to 45 °C"),
    ("gas at 300 K", "gas at 285-305 K"),
    ("air at 68 °F", "air at 41-77 °F"),
])
def test_temperatures_take_fixed_bands(written, sent):
    assert widen_numbers(written) == sent
    low, high = _band(sent)
    step = 36 if "°F" in written else 20
    assert (high - low) >= step and (high - low) % step == 0


def test_edge_cases_no_exact_leaks_or_crashes():
    # Zero as second endpoint emits a band containing 0 without leaking the non-zero endpoint
    pipe_zero = widen_numbers("pipe 100-0 mm")
    assert pipe_zero == "pipe 0-150 mm"
    assert "100" not in pipe_zero
    assert _band(pipe_zero) == (0.0, 150.0)
    assert widen_numbers("pipe 63, 0 cm") == "pipe 0-150 cm"
    # Negative second endpoint must not leak first exact value; uses unambiguous " to "
    assert widen_numbers("temp -5 to -1 °C") == "temp -15 to 5 °C"
    assert widen_numbers("temp 30 to -5 °C") == "temp -15 to 45 °C"
    # Negative non-temp quantities preserve sign
    assert widen_numbers("pressure -5 bar") == "pressure -7.5 to -2.5 bar"
    # Extreme exponents and subnormal / overflow floats emit order-of-magnitude without crashing or leaking
    for extreme in ("Re = 1e308", "Re = 1e309", "Re = 1e-323", "Re = 10^-301", "Re = 10^301", "Re = 10^" + "1" * 5000):
        out = widen_numbers(extreme)
        assert out == "Re = order-of-magnitude", extreme
        assert "inf" not in out.lower()
    # Scientific-notation wide range keeps 2*10^4 intact
    assert widen_numbers("Re = 10^4 to 2*10^4") == "Re = 10^4 to 2*10^4"
    # Ordinary English words do not trigger dimensionless bucketing
    assert widen_numbers("Re: 2026 report") == "Re: 2026 report"
    assert widen_numbers("We 18% of the flow") == "We 7-20% of the flow"


@pytest.mark.parametrize(("written", "sent"), [
    ("mixture 0%", "mixture 0-2%"),
    ("mixture 1%", "mixture 0-2%"),
    ("mixture 18%", "mixture 7-20%"),
    ("mixture 99%", "mixture 50-100%"),
    ("mixture 100%", "mixture 50-100%"),
    ("mixture 10-20%", "mixture 7-20%"),
])
def test_percentages_take_fixed_bands_clamped_to_the_scale(written, sent):
    assert widen_numbers(written) == sent
    low, high = _band(sent)
    assert 0 <= low <= high <= 100


def test_a_percentage_above_the_scale_is_not_clamped_back_into_it():
    assert widen_numbers("mixture 150%") == "mixture 100-250%"


@pytest.mark.parametrize(("written", "sent"), [
    ("solution pH 0.5", "solution pH 0-3"),
    ("solution pH 7.4", "solution pH 5.5-8"),
    ("solution pH 13.5", "solution pH 10.5-14"),
    ("solution pH 14", "solution pH 10.5-14"),
    ("solution pH 2-4", "solution pH 0-5.5"),
])
def test_ph_takes_fixed_bands_clamped_to_the_scale(written, sent):
    assert widen_numbers(written) == sent
    low, high = _band(sent)
    assert 0 <= low <= high <= 14


@pytest.mark.parametrize(("written", "sent"), [
    ("flow at Re = 20000", "flow at Re = 10000-25000"),
    ("flow at Re = 2e4", "flow at Re = 10000-25000"),
    ("flow at Re = 2×10^4", "flow at Re = 10000-25000"),
    ("heat transfer at Nu = 150", "heat transfer at Nu = 100-250"),
    ("mass transfer at Sh 90", "mass transfer at Sh 45-100"),
    ("fluid at Pr = 7.4", "fluid at Pr = 2.5-7.5"),
    ("flow at Fr = 0.8", "flow at Fr = 0.45-1"),
    ("flow at We = 42", "flow at We = 15-45"),
    ("flow at Re = 9000-11000", "flow at Re = 4500-25000"),
])
def test_dimensionless_groups_keep_their_symbol_in_a_fixed_band(written, sent):
    assert widen_numbers(written) == sent
    low, high = _band(sent)
    assert high / low >= 2


def test_dimensionless_values_in_one_band_collapse():
    assert {widen_numbers(f"flow at Re = {value}") for value in (11000, 20000, 24000)} == {
        "flow at Re = 10000-25000"}


def test_dimensionless_regime_thresholds_and_wide_ranges_stay():
    assert widen_numbers("flow is turbulent when Re > 4000") == "flow is turbulent when Re > 4000"
    assert widen_numbers("flow at Re = 1000-10000") == "flow at Re = 1000-10000"


def test_the_search_guard_allows_the_band_and_still_blocks_the_exact_value():
    from app.modules.consult.zone_c_guard import _evaluate_stage1

    widened = widen_numbers("apple tube 50 mm")
    assert widened == "apple tube 45-100 mm"
    assert guard._mask_generic_ranges(widened).split() == ["apple", "tube"]
    assert gate._wide_range_spans(widened)
    assert guard.evaluate_query(widened) == (True, "ok", None)
    assert _evaluate_stage1(widened, None) == (True, "ok", None)

    assert guard.evaluate_query("apple 50 mm") == (False, "protected_dimension", 0)
    assert _evaluate_stage1("apple 50 mm", None) == (False, "protected_dimension", 0)
    assert guard.evaluate_query("alpha beta gamma 45-100 mm")[1] == "exact_combination"
    assert guard.evaluate_query("zephyr apple 45-100 mm")[1] == "pack_term"


# --- High-risk review regressions (PR #824) ---

@pytest.mark.parametrize(("written", "sent"), [
    ("Re = 1,200,000", "Re = 1000000-2500000"),
    ("Re = 1.200.000", "Re = 1000000-2500000"),
    ("Pe = 500", "Pe = 250-750"),
    ("Ma = 0.8", "Ma = 0.45-1"),
    ("Ca = 0.01", "Ca = 0.01-0.025"),
    ("St = 0.2", "St = 0.15-0.45"),
    ("Bi = 0.1", "Bi = 0.075-0.15"),
    ("Gr = 10000", "Gr = 10000-25000"),
    ("Ra = 1e6", "Ra = 1000000-2500000"),
])
def test_dimensionless_thousands_separators_and_expanded_symbols(written, sent):
    assert widen_numbers(written) == sent


@pytest.mark.parametrize(("written", "sent"), [
    ("pressure 2*10^5 Pa", "pressure 150000-450000 Pa"),
    ("pressure 2×10^5 Pa", "pressure 150000-450000 Pa"),
    ("distance 3 x 10^2 m", "distance 250-750 m"),
    ("area 5 x 10^3 mm", "area 4500-10000 mm"),
    ("force 1.5×10^4 N", "force 10000-25000 N"),
    ("pressure 2e5 Pa", "pressure 150000-450000 Pa"),
    ("pressure 1e-323 Pa", "pressure order-of-magnitude Pa"),
    ("pressure 1e308 Pa", "pressure order-of-magnitude Pa"),
    ("pressure 10^-301 Pa", "pressure order-of-magnitude Pa"),
])
def test_scientific_notation_quantities_with_units_are_bucketed(written, sent):
    assert widen_numbers(written) == sent


def test_dimensionless_extreme_exponents_stay_compact_and_safe():
    for text in ("Re = 1e-299", "Re = 1e299"):
        out = widen_numbers(text)
        assert len(out) < 60
        assert "e" in out.lower()
        assert widen_numbers(out) == out
    assert widen_numbers("Re = 10^" + "1" * 5000) == "Re = order-of-magnitude"


def test_dimensionless_numbers_are_included_in_measures_and_trigger_widening(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from app.core.database import initialize_database
    from app.modules.consult import outgoing_query

    assert (20000.0, "re") in _measures("flow at Re = 20000")
    assert (20000.0, "re") in _measures("flow at Re = 2e4")
    assert (200000.0, "pa") in _measures("pressure 2*10^5 Pa")

    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path))
    initialize_database()
    monkeypatch.setattr(outgoing_query, "project_sheet", lambda _workspace: "Operates at Re = 20000.")
    monkeypatch.setattr(packs, "sensitivity_terms", lambda: ())

    def ordinary(**_request):
        return SimpleNamespace(response=SimpleNamespace(text='{"tells_the_design": false, "changes": []}'))

    sent = prepare_outgoing_query("heat transfer at Re = 20000", "w", runner=ordinary, soften=loosen_numbers)
    assert sent.text == "heat transfer at Re = 10000-25000"
    assert sent.removed


@pytest.mark.parametrize(("written", "sent"), [
    ("in 2026 a -3 °C", "in 2026 a -15 to 5 °C"),
    ("in 2026 a -5 bar", "in 2026 a -7.5 to -2.5 bar"),
    ("in 2026 a 3 m", "in 2026 a 2.5-7.5 m"),
    ("temp -5, -1, 10 °C", "temp -15 to 25 °C"),
])
def test_year_prefix_and_negative_list_values(written, sent):
    assert widen_numbers(written) == sent
    assert "--" not in sent


@pytest.mark.parametrize(("written", "sent", "nonzero"), [
    ("pressure -10 to 0 bar", "pressure -15 to 0 bar", -10.0),
    ("pressure -5 to 0 bar", "pressure -15 to 0 bar", -5.0),
    ("pipe 63-0 cm", "pipe 0-150 cm", 63.0),
    ("Re = 0-10000", "Re = 0-15000", 10000.0),
    ("pipe 100-0 mm", "pipe 0-150 mm", 100.0),
])
def test_zero_endpoint_ranges_contain_zero_without_leaking_nonzero_end(written, sent, nonzero):
    assert widen_numbers(written) == sent
    low, high = _band(sent)
    assert low <= 0 <= high
    assert low <= nonzero <= high
    assert low != nonzero and high != nonzero


@pytest.mark.parametrize(("raw", "expected_band", "protected_value", "unit"), [
    ("gas 300 K", "gas 285-305 K", 300.0, "K"),
    ("fluid 130 °C", "fluid 125-145 °C", 130.0, "°C"),
    ("air -25 °C", "air -35 to -15 °C", 15.0, "°C"),
    ("pressure -5 bar", "pressure -7.5 to -2.5 bar", 2.5, "bar"),
    ("pressure -5 to 3 bar", "pressure -7.5 to 7.5 bar", 7.5, "bar"),
    ("mixture 1%", "mixture 0-2%", 2.0, "%"),
    ("fitting Ø50 mm", "fitting Ø45-100 mm", 50.0, "mm"),
    ("pipe 63-0 cm", "pipe 0-150 cm", 150.0, "cm"),
    ("pressure -10 to 0 bar", "pressure -15 to 0 bar", 15.0, "bar"),
])
def test_roundtrip_compatibility_with_search_guard_and_gate(raw, expected_band, protected_value, unit):
    widened = widen_numbers(raw)
    assert widened == expected_band
    cfg = packs.SearchGuardConfig(
        groups=(("gas", "fluid", "air", "pressure", "mixture", "fitting", "pipe"),),
        protected_dimensions=(packs.ProtectedDimension(value=protected_value, unit=unit, tolerance_rel=0.02),),
        allow_generic_ranges=True,
    )
    assert guard._matches_protected_dimension(widened, cfg) is None
    taint, offending, _, _ = gate.number_taint(widened, gate.GateSources(protected_values=(protected_value,)))
    assert taint.result == "pass", f"{widened!r} flagged {offending}"


def test_search_guard_and_gate_still_block_exact_and_narrow_symmetric_ranges():
    cfg_mm = packs.SearchGuardConfig(
        groups=(("apple", "fitting"),),
        protected_dimensions=(packs.ProtectedDimension(value=50.0, unit="mm", tolerance_rel=0.02),),
        allow_generic_ranges=True,
    )
    for blocked in ("apple 50 mm", "fitting Ø50 mm", "apple 49-51 mm", "apple 50 to 50.5 mm", "apple 0-50 mm"):
        assert guard._matches_protected_dimension(blocked, cfg_mm) == 0, blocked
        taint, _, _, _ = gate.number_taint(blocked, gate.GateSources(protected_values=(50.0,)))
        assert taint.result == "rewrite_required", blocked

    cfg_k = packs.SearchGuardConfig(
        groups=(("gas",),),
        protected_dimensions=(packs.ProtectedDimension(value=300.0, unit="K", tolerance_rel=0.02),),
        allow_generic_ranges=True,
    )
    for blocked in ("gas 300 K", "gas 299-301 K"):
        assert guard._matches_protected_dimension(blocked, cfg_k) == 0, blocked
        taint, _, _, _ = gate.number_taint(blocked, gate.GateSources(protected_values=(300.0,)))
        assert taint.result == "rewrite_required", blocked
    # A symmetric non-offset band around 300 K must NOT be masked as a fixed asymmetric band
    assert guard._mask_generic_ranges("gas 290-310 K") == "gas 290-310 K"
    assert gate._wide_range_spans("gas 290-310 K") == []

    cfg_c = packs.SearchGuardConfig(
        groups=(("fluid",),),
        protected_dimensions=(packs.ProtectedDimension(value=130.0, unit="°C", tolerance_rel=0.02),),
        allow_generic_ranges=True,
    )
    for blocked in ("fluid 130 °C", "fluid 129-131 °C"):
        assert guard._matches_protected_dimension(blocked, cfg_c) == 0, blocked
        taint, _, _, _ = gate.number_taint(blocked, gate.GateSources(protected_values=(130.0,)))
        assert taint.result == "rewrite_required", blocked
    # A symmetric non-offset band around 130 °C must NOT be masked as a fixed asymmetric band
    assert guard._mask_generic_ranges("fluid 120-140 °C") == "fluid 120-140 °C"
    assert gate._wide_range_spans("fluid 120-140 °C") == []

    cfg_bar = packs.SearchGuardConfig(
        groups=(("pressure",),),
        protected_dimensions=(packs.ProtectedDimension(value=50.0, unit="bar", tolerance_rel=0.02),),
        allow_generic_ranges=True,
    )
    assert guard._matches_protected_dimension("pressure -50.5 to -50 bar", cfg_bar) == 0
    assert gate.number_taint("pressure -50.5 to -50 bar", gate.GateSources(protected_values=(50.0,)))[0].result == "rewrite_required"


@pytest.mark.parametrize("text", [
    "flow of 4.2 L/min",
    "water at 28 °C",
    "air at -10 °C",
    "solution at pH 7.4",
    "mixture 18%",
    "pressure -5 bar",
    "pressure -10 to 0 bar",
    "pressure -5 to 3 bar",
    "pipe 63-0 cm",
    "pipe 100-0 mm",
    "Re = 20000",
    "Re = 0-10000",
    "Re = 1,200,000",
    "pressure 2*10^5 Pa",
    "pressure 1e-7 Pa",
    "length 5e-8 m",
    "pressure 2e9 Pa",
    "pipe -1e-05 mm",
    "pipe 0 to 1e-05 mm",
    "fitting Ø63 mm",
    "gas at 300 K",
])
def test_widen_numbers_is_idempotent(text):
    once = widen_numbers(text)
    assert widen_numbers(once) == once


def test_sci_unit_bands_not_corrupted_by_point_and_overflow_coeff_safe():
    out_small = widen_numbers("pressure 1e-7 Pa")
    assert out_small == "pressure 7.5e-08 to 1.5e-07 Pa"
    out_large = widen_numbers("pressure 2e9 Pa")
    assert out_large == "pressure 1.5e+09 to 4.5e+09 Pa"
    out_overflow = widen_numbers("Re = " + "1" + "0" * 400 + "e-395")
    assert out_overflow == "Re = order-of-magnitude"


def test_private_endpoints_share_widening_parser():
    assert _measures("40-63 mm") == {(40, "mm"), (63, "mm")}
    assert _measures("-40--23 °C") == {(-40, "°c"), (-23, "°c")}
    assert _measures("0.00000012e5 Pa") == {(0.012, "pa")}
    assert _measures("2e5, 3e5 Pa") == {(200000, "pa"), (300000, "pa")}
    assert widen_numbers("2e5, 3e5 Pa") == widen_numbers("200000, 300000 Pa")
