"""Spec 485 slice 1: the published comparison value comes from the accepted, located datum of the case source.

With `compare.published = "literature"` the case file names the quantity and a justified tolerance but no number.
The board resolves exactly one accepted, checked datum on the case source, records its entry id, and stays red
when the datum is missing, unlocated, ambiguous or zero. Cases that type the value keep their path.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.bootstrap import initialize_storage
from app.modules.engineering.readiness_board import (
    REASON_AMBIGUOUS_DATUM,
    REASON_MISSING_DATUM,
    REASON_OUT_OF_TOLERANCE,
    compute_readiness_board,
    load_case_definitions,
)
from tests.test_readiness_board_303 import _create_backing_artifact, _create_datum, _create_source, _seed_workspace
from tests.test_readiness_compare_305 import _create_bench_run

SOURCE = "Literature Bound Study"
PAPER = "Line 1: Header\nLine 2: density is 1000 kg/m^3\nLine 3: density is 1010 kg/m^3\nLine 4: zero is 0 kg/m^3\n"


def _case_file(tmp_path: Path, compare: str) -> Path:
    path = tmp_path / "cases.toml"
    path.write_text(
        f"""
[[cases]]
id = "lit-bound-1"
title = "Literature bound case"
workspace = "zephyr"
source_title = "{SOURCE}"
facts = ["density"]

[cases.compare]
{compare}
""",
        encoding="utf-8",
    )
    return path


LITERATURE_COMPARE = 'quantity = "density"\npublished = "literature"\nrel_tol = 0.05\nrel_tol_reason = "paper reports two significant figures"'


@pytest.fixture
def seeded(isolated_data_root: None) -> tuple[str, str]:
    initialize_storage(seed_default=True)
    ws_id = _seed_workspace("zephyr")
    source_id = _create_source(ws_id, SOURCE, _create_backing_artifact(ws_id, PAPER))
    _create_bench_run(ws_id, "run-1", "fluid.props", "usable", outputs=[{"name": "density", "value": {"value": 998.0, "unit": "kg/m^3"}}])
    return ws_id, source_id


def _compare(tmp_path: Path, compare: str = LITERATURE_COMPARE):
    board = compute_readiness_board((_case_file(tmp_path, compare),))
    assert not board.errors, board.errors
    return board.cases[0].steps["compare"]


def test_published_value_and_identity_come_from_the_accepted_datum(seeded, tmp_path: Path) -> None:
    ws_id, source_id = seeded
    entry_id = _create_datum(ws_id, source_id, "density", 1000.0, "kg/m^3", 2, 2)
    step = _compare(tmp_path)
    assert step.status == "green"
    assert step.comparison.published.value == 1000.0
    assert step.comparison.published.unit == "kg/m^3"
    assert step.comparison.published_entry_id == entry_id
    assert step.comparison.rel_tol_reason == "paper reports two significant figures"


def test_missing_unaccepted_or_unlocated_datum_keeps_compare_red(seeded, tmp_path: Path) -> None:
    ws_id, source_id = seeded
    assert _compare(tmp_path).reason == REASON_MISSING_DATUM
    _create_datum(ws_id, source_id, "density", 1000.0, "kg/m^3", 2, 2, status="review")
    assert _compare(tmp_path).reason == REASON_MISSING_DATUM
    # Accepted, but the located line does not carry the number: check_datum rejects it.
    _create_datum(ws_id, source_id, "density", 1000.0, "kg/m^3", 1, 1)
    step = _compare(tmp_path)
    assert step.status == "red" and step.reason == REASON_MISSING_DATUM and step.comparison is None


def test_two_accepted_data_are_ambiguous(seeded, tmp_path: Path) -> None:
    ws_id, source_id = seeded
    _create_datum(ws_id, source_id, "density", 1000.0, "kg/m^3", 2, 2)
    _create_datum(ws_id, source_id, "density", 1010.0, "kg/m^3", 3, 3)
    step = _compare(tmp_path)
    assert step.status == "red" and step.reason == REASON_AMBIGUOUS_DATUM and step.comparison is None


def test_zero_datum_cannot_take_a_relative_tolerance(seeded, tmp_path: Path) -> None:
    ws_id, source_id = seeded
    _create_datum(ws_id, source_id, "density", 0.0, "kg/m^3", 4, 4)
    step = _compare(tmp_path)
    assert step.status == "red" and step.reason == REASON_MISSING_DATUM and step.comparison is None


def test_out_of_band_against_the_datum_is_red(seeded, tmp_path: Path) -> None:
    ws_id, source_id = seeded
    _create_datum(ws_id, source_id, "density", 1000.0, "kg/m^3", 2, 2)
    step = _compare(tmp_path, LITERATURE_COMPARE.replace("0.05", "0.001"))
    assert step.reason == REASON_OUT_OF_TOLERANCE
    assert step.comparison.published_entry_id is not None


def test_case_typed_value_keeps_its_path(seeded, tmp_path: Path) -> None:
    step = _compare(tmp_path, 'quantity = "density"\nvalue = 1000.0\nunit = "kg/m^3"\nrel_tol = 0.05')
    assert step.status == "green"
    assert step.comparison.published_entry_id is None


@pytest.mark.parametrize(
    ("compare", "message"),
    [
        (LITERATURE_COMPARE + "\nvalue = 1000.0", "come from the accepted datum"),
        (LITERATURE_COMPARE + '\nunit = "kg/m^3"', "come from the accepted datum"),
        ('quantity = "density"\npublished = "literature"\nrel_tol = 0.05', "rel_tol_reason"),
        ('quantity = "density"\npublished = "paper"\nrel_tol = 0.05', "compare.published"),
    ],
)
def test_literature_mode_refuses_typed_numbers_and_unjustified_tolerance(tmp_path: Path, compare: str, message: str) -> None:
    definitions, errors = load_case_definitions((_case_file(tmp_path, compare),))
    assert definitions == []
    assert len(errors) == 1 and message in errors[0].message
