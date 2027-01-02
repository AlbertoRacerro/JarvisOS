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
from app.modules.consult.outgoing_query import widen_numbers  # noqa: E402


@pytest.fixture(autouse=True)
def _zephyr_pack():
    packs._load.cache_clear()
    yield
    packs._load.cache_clear()


def _band(text: str) -> tuple[float, float]:
    found = re.search(r"(-?\d+(?:\.\d+)?)-(-?\d+(?:\.\d+)?)", text)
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
    ("air at -10 °C", "air at -15-5 °C"),
    ("from -5 to 30 °C", "from -15-45 °C"),
    ("gas at 300 K", "gas at 285-305 K"),
    ("air at 68 °F", "air at 41-77 °F"),
])
def test_temperatures_take_fixed_bands(written, sent):
    assert widen_numbers(written) == sent
    low, high = _band(sent)
    step = 36 if "°F" in written else 20
    assert (high - low) >= step and (high - low) % step == 0


def test_edge_cases_no_exact_leaks_or_crashes():
    # P0 #2: zero as second endpoint must not leak the first exact value
    assert "100" not in widen_numbers("pipe 100-0 mm") or "75-" in widen_numbers("pipe 100-0 mm") or "1-" in widen_numbers("pipe 100-0 mm")
    assert widen_numbers("pipe 100-0 mm") != "pipe 100-0 mm"
    assert widen_numbers("pipe 63, 0 cm") != "pipe 63, 0 cm"
    # P1 #3: negative second endpoint must not leak first exact value
    assert widen_numbers("temp -5 to -1 °C") == "temp -15-5 °C"
    assert widen_numbers("temp 30 to -5 °C") == "temp -15-45 °C"
    # P1 #4: negative non-temp quantities preserve sign
    assert widen_numbers("pressure -5 bar") == "pressure -7.5 to -2.5 bar"
    # P1 #5: subnormal / overflow floats never crash or emit Infinity
    assert "Infinity" not in widen_numbers("Re = 1e308")
    assert "inf" not in widen_numbers("Re = 1e309").lower()
    assert widen_numbers("Re = 1e-323")  # no ZeroDivisionError
    # P1 #6: scientific-notation wide range keeps 2*10^4 intact
    assert widen_numbers("Re = 10^4 to 2*10^4") == "Re = 10^4 to 2*10^4"
    # P2 #8: ordinary English words do not trigger dimensionless bucketing
    assert widen_numbers("Re: 2026 report") == "Re: 2026 report"
    assert widen_numbers("We 18% of the flow") == "We 7-20% of the flow"


@pytest.mark.parametrize(("written", "sent"), [
    ("mixture 0%", "mixture 0-2%"),
    ("mixture 1%", "mixture 0-2%"),
    ("mixture 18%", "mixture 7-20%"),
    ("mixture 99%", "mixture 50-100%"),
    ("mixture 100%", "mixture 50-100%"),
    ("mixture 10-20%", "mixture 7-50%"),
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
