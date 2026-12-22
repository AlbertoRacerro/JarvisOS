import importlib.util
from pathlib import Path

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
