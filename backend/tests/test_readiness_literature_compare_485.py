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
    REASON_MISSING_RECORD,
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


def _verdict_payload(**overrides) -> dict:
    payload = {"case_id": "lit-bound-1", "run_id": "run-1", "quantity": "density", "published_value": 1000.0,
               "published_unit": "kg/m^3", "rel_tol": 0.05}
    payload.update(overrides)
    return payload


@pytest.fixture
def verdict_client(seeded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from fastapi.testclient import TestClient

    from app.main import create_app
    from app.modules.engineering import case_verdicts

    case_file = _case_file(tmp_path, LITERATURE_COMPARE)
    monkeypatch.setattr(case_verdicts, "load_case_definitions", lambda: load_case_definitions((case_file,)))
    with TestClient(create_app()) as client:
        yield client, seeded


def test_verdict_takes_the_published_value_only_from_the_accepted_datum(verdict_client) -> None:
    client, (ws_id, source_id) = verdict_client
    url = f"/workspaces/{ws_id}/engineering/case-verdicts"
    missing = client.post(url, json=_verdict_payload())
    assert missing.status_code == 422 and missing.json()["detail"]["code"] == REASON_MISSING_DATUM
    _create_datum(ws_id, source_id, "density", 1000.0, "kg/m^3", 2, 2)
    for override in ({"published_value": 998.0}, {"published_unit": "g/cm^3"}, {"rel_tol": 0.5}):
        refused = client.post(url, json=_verdict_payload(**override))
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "published_mismatch", override
    recorded = client.post(url, json=_verdict_payload())
    assert recorded.status_code in (200, 201), recorded.text
    assert recorded.json()["published_value"] == 1000.0 and recorded.json()["verdict"] == "pass"


def test_verdict_on_an_ambiguous_datum_is_refused(verdict_client) -> None:
    client, (ws_id, source_id) = verdict_client
    _create_datum(ws_id, source_id, "density", 1000.0, "kg/m^3", 2, 2)
    _create_datum(ws_id, source_id, "density", 1010.0, "kg/m^3", 3, 3)
    res = client.post(f"/workspaces/{ws_id}/engineering/case-verdicts", json=_verdict_payload())
    assert res.status_code == 422 and res.json()["detail"]["code"] == REASON_AMBIGUOUS_DATUM


def _identity(path: Path, content_digest: str) -> None:
    import json

    record = json.loads(path.read_text(encoding="utf-8"))
    record["identity"] = {"content_digest": content_digest}
    path.write_text(json.dumps(record), encoding="utf-8")


def test_literature_bound_compare_skips_a_stale_dynamic_run(isolated_data_root: None, tmp_path: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from app.core.paths import build_paths
    from app.main import create_app
    from app.modules.engineering import case_verdicts
    from app.modules.process_stack import draft
    from app.modules.process_stack.draft_models import AddStream
    from tests.test_case_dynamic_compare_441 import _process_draft, _record_dynamic_job

    initialize_storage(seed_default=True)
    ws_id = _seed_workspace("zephyr")
    source_id = _create_source(ws_id, SOURCE, _create_backing_artifact(ws_id, "Line 1: productivity 0.5 g/(L*d)\n"))
    _create_datum(ws_id, source_id, "volumetric_productivity", 0.5, "g/(L*d)", 1, 1)
    compare = ('quantity = "volumetric_productivity"\npublished = "literature"\nrel_tol = 0.05\n'
               'rel_tol_reason = "reported to one significant figure"')
    case_file = _case_file(tmp_path, compare)
    state = _process_draft(ws_id)
    job_id = _record_dynamic_job(ws_id, state["draft_id"], manifest={"productivity": {"volumetric_kg_m3_day": 0.5}})
    job_path = build_paths().data_root / "process_dynamic" / ws_id / job_id / "job.json"

    # A run without a recorded draft digest cannot be shown current, so it is not compared.
    assert compute_readiness_board((case_file,)).cases[0].steps["compare"].reason == REASON_MISSING_RECORD

    _identity(job_path, draft.current_digest(ws_id, state["draft_id"]))
    step = compute_readiness_board((case_file,)).cases[0].steps["compare"]
    assert step.status == "green" and step.comparison.run_id == f"dynamic:{state['draft_id']}:{job_id}"

    monkeypatch.setattr(case_verdicts, "load_case_definitions", lambda: load_case_definitions((case_file,)))
    payload = {"case_id": "lit-bound-1", "run_id": step.comparison.run_id, "quantity": "volumetric_productivity",
               "published_value": 0.5, "published_unit": "g/(L*d)", "rel_tol": 0.05}
    draft.patch(ws_id, state["draft_id"], state["revision"],
                [AddStream(op="add_stream", id="extra", tag="Extra", x=0, y=200)])
    assert compute_readiness_board((case_file,)).cases[0].steps["compare"].reason == REASON_MISSING_RECORD
    with TestClient(create_app()) as client:
        res = client.post(f"/workspaces/{ws_id}/engineering/case-verdicts", json=payload)
    assert res.status_code == 409 and res.json()["detail"]["code"] == "run_stale"
