import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "e2e" / "euler_deen_validation.py"
SPEC = importlib.util.spec_from_file_location("euler_deen_validation", SCRIPT)
deen = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(deen)


def test_exploratory_near_floor_case_1_cannot_exit_zero_on_bands_alone():
    passing = {"holdup_in_band": True, "upward_liquid_velocity": True}
    assert deen.deen_exit_code(passing, case_1_proven=False) == 1
    assert deen.deen_exit_code(passing, case_1_proven=True) == 0
    assert deen.deen_exit_code({**passing, "holdup_in_band": False}, case_1_proven=True) == 1
