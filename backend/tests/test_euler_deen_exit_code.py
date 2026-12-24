import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "e2e" / "euler_deen_validation.py"
SPEC = importlib.util.spec_from_file_location("euler_deen_validation", SCRIPT)
deen = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(deen)


PASSING = {"holdup_in_band": True, "upward_liquid_velocity": True}
NEAR_FLOOR = "case_1_near_floor_sparger"
ELEVATED = "exploratory_elevated_inlet"


def test_exploratory_near_floor_case_1_cannot_exit_zero_on_bands_alone():
    assert deen.deen_exit_code(PASSING, case_1_proven=False) == 1
    assert deen.deen_exit_code(PASSING, case_1_proven=True) == 0
    assert deen.deen_exit_code({**PASSING, "holdup_in_band": False}, case_1_proven=True) == 1


def test_near_floor_with_bands_passing_proves_case_1_and_exits_zero():
    assert deen.case_1_proven(PASSING, NEAR_FLOOR) is True
    assert deen.deen_exit_code(PASSING, deen.case_1_proven(PASSING, NEAR_FLOOR)) == 0


def test_elevated_inlet_with_bands_passing_is_not_case_1_and_exits_one():
    assert deen.case_1_proven(PASSING, ELEVATED) is False
    assert deen.deen_exit_code(PASSING, deen.case_1_proven(PASSING, ELEVATED)) == 1


def test_near_floor_with_a_band_failing_exits_one():
    failing = {**PASSING, "upward_liquid_velocity": False}
    assert deen.case_1_proven(failing, NEAR_FLOOR) is False
    assert deen.deen_exit_code(failing, deen.case_1_proven(failing, NEAR_FLOOR)) == 1


def test_unknown_classification_exits_one():
    assert deen.case_1_proven(PASSING, "case_1_floor_sparger_stub") is False
    assert deen.deen_exit_code(PASSING, deen.case_1_proven(PASSING, "case_1_floor_sparger_stub")) == 1
    assert deen.case_1_proven(PASSING, "") is False


def test_alpha_roundoff_tolerance_is_the_spec_floating_point_bound():
    assert deen.ALPHA_MIN_ROUNDOFF_TOL == 1e-12


def test_clamp_events_or_missing_temperature_telemetry_fail_no_divergence():
    clean = {"temperature_limit": {"phases": {"air": {"clamp_events": 0}, "water": {"clamp_events": 0}}}}
    assert deen.temperature_telemetry_clean(clean) is True
    assert deen.temperature_telemetry_clean({}) is True  # limiter off
    clamped = {"temperature_limit": {"phases": {"air": {"clamp_events": 2}, "water": {"clamp_events": 0}}}}
    assert deen.temperature_telemetry_clean(clamped) is False
    assert deen.temperature_telemetry_clean({"temperature_limit": {"phases": {}}}) is False
    assert deen.temperature_telemetry_clean({"temperature_limit": {"phases": {"air": {"clamp_events": 0}}}}) is False


def test_wall_time_beyond_the_setting_domain_is_refused_early():
    refused = []
    deen.check_wall_time_domain(3600.0, refused.append)
    assert refused == []
    for bad in (5.0, 43201.0, 4 * 3600 * 4):
        deen.check_wall_time_domain(bad, refused.append)
    assert len(refused) == 3 and "wall_seconds" in refused[0]


def test_host_memory_below_the_need_is_refused_clearly() -> None:
    enough = 2 * deen.MEMORY_LIMIT_MB * deen.MIB
    deen.check_host_memory(enough, deen.MEMORY_LIMIT_MB * deen.MIB, 4)
    with pytest.raises(RuntimeError, match="needs a 1024 MiB memory limit, but the host now allows only 1023 MiB"):
        deen.check_host_memory(enough, deen.MEMORY_LIMIT_MB * deen.MIB - 1, 1)
    with pytest.raises(RuntimeError, match="16 solver ranks need about 3200 MiB, but the host has only 2048 MiB"):
        deen.check_host_memory(enough, deen.MEMORY_LIMIT_MB * deen.MIB, 16)
