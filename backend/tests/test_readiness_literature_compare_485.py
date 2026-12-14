"""Spec 485 criterion 5: a literature-bound comparison uses the accepted source datum and one current run.

With `compare.published = "literature"` the case file names the quantity and a justified tolerance but no number.
The board resolves exactly one accepted, checked datum on the case source and exactly one current dynamic run
(bench and steady runs are never taken), and stays red when either is missing, ambiguous or stale. Recording a
verdict re-resolves both on the server. Cases that type the value keep their path.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.bootstrap import initialize_storage
from app.core.paths import build_paths
from app.main import create_app
from app.modules.engineering import case_verdicts
from app.modules.engineering.readiness_board import (
    REASON_AMBIGUOUS_DATUM,
    REASON_AMBIGUOUS_RUN,
    REASON_MISSING_DATUM,
    REASON_MISSING_RECORD,
    REASON_OUT_OF_TOLERANCE,
    compute_readiness_board,
    load_case_definitions,
)
from app.modules.process_stack import draft
from app.modules.process_stack.draft_models import AddStream
from tests.test_case_dynamic_compare_441 import _process_draft, _record_dynamic_job
from tests.test_readiness_board_303 import _create_backing_artifact, _create_datum, _create_source, _seed_workspace
from tests.test_readiness_compare_305 import _create_bench_run

SOURCE = "Literature Bound Study"
QTY = "volumetric_productivity"
PAPER = "Line 1: Header\nLine 2: productivity 0.5 g/(L*d)\nLine 3: productivity 0.6 g/(L*d)\nLine 4: zero 0 g/(L*d)\n"
MANIFEST = {"productivity": {"volumetric_kg_m3_day": 0.49}}
LITERATURE_COMPARE = (f'quantity = "{QTY}"\npublished = "literature"\nrel_tol = 0.05\n'
                      'rel_tol_reason = "paper reports one significant figure"')


def _case_file(tmp_path: Path, compare: str = LITERATURE_COMPARE) -> Path:
    path = tmp_path / "cases.toml"
    path.write_text(
        f'[[cases]]\nid = "lit-bound-1"\ntitle = "Literature bound case"\nworkspace = "zephyr"\n'
        f'source_title = "{SOURCE}"\nfacts = ["{QTY}"]\n\n[cases.compare]\n{compare}\n',
        encoding="utf-8",
    )
    return path


def _dynamic_run(ws_id: str, *, name: str = "Linea 1", scenario_id: str = "scenario-1",
                 current: bool = True) -> tuple[dict, str]:
    state = _process_draft(ws_id, name)
    job_id = _record_dynamic_job(ws_id, state["draft_id"], scenario_id=scenario_id, manifest=MANIFEST)
    if current:
        path = build_paths().data_root / "process_dynamic" / ws_id / job_id / "job.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        record["identity"] = {"content_digest": draft.current_digest(ws_id, state["draft_id"])}
        path.write_text(json.dumps(record), encoding="utf-8")
    return state, f"dynamic:{state['draft_id']}:{job_id}"


@pytest.fixture
def seeded(isolated_data_root: None) -> tuple[str, str]:
    initialize_storage(seed_default=True)
    ws_id = _seed_workspace("zephyr")
    source_id = _create_source(ws_id, SOURCE, _create_backing_artifact(ws_id, PAPER))
    # A usable bench run carrying the quantity: never taken for a literature-bound case.
    _create_bench_run(ws_id, "bench-1", "any.card", "usable",
                      outputs=[{"name": QTY, "value": {"value": 0.5, "unit": "g/(L*d)"}}])
    return ws_id, source_id


def _compare(tmp_path: Path, compare: str = LITERATURE_COMPARE):
    board = compute_readiness_board((_case_file(tmp_path, compare),))
    assert not board.errors, board.errors
    return board.cases[0].steps["compare"]


def test_published_value_and_run_come_from_the_datum_and_the_current_run(seeded, tmp_path: Path) -> None:
    ws_id, source_id = seeded
    entry_id = _create_datum(ws_id, source_id, QTY, 0.5, "g/(L*d)", 2, 2)
    _, run_ref = _dynamic_run(ws_id)
    step = _compare(tmp_path)
    assert step.status == "green", step
    assert (step.comparison.published.value, step.comparison.published.unit) == (0.5, "g/(L*d)")
    assert step.comparison.published_entry_id == entry_id
    assert step.comparison.run_id == run_ref
    assert step.comparison.rel_tol_reason == "paper reports one significant figure"


def test_bench_run_alone_never_satisfies_a_literature_bound_case(seeded, tmp_path: Path) -> None:
    ws_id, source_id = seeded
    _create_datum(ws_id, source_id, QTY, 0.5, "g/(L*d)", 2, 2)
    step = _compare(tmp_path)
    assert step.status == "red" and step.reason == REASON_MISSING_RECORD and step.comparison is None


def test_missing_unaccepted_or_unlocated_datum_keeps_compare_red(seeded, tmp_path: Path) -> None:
    ws_id, source_id = seeded
    _dynamic_run(ws_id)
    assert _compare(tmp_path).reason == REASON_MISSING_DATUM
    _create_datum(ws_id, source_id, QTY, 0.5, "g/(L*d)", 2, 2, status="review")
    assert _compare(tmp_path).reason == REASON_MISSING_DATUM
    # Accepted, but the located line does not carry the number: check_datum rejects it.
    _create_datum(ws_id, source_id, QTY, 0.5, "g/(L*d)", 1, 1)
    step = _compare(tmp_path)
    assert step.reason == REASON_MISSING_DATUM and step.comparison is None


def test_two_accepted_data_are_ambiguous(seeded, tmp_path: Path) -> None:
    ws_id, source_id = seeded
    _dynamic_run(ws_id)
    _create_datum(ws_id, source_id, QTY, 0.5, "g/(L*d)", 2, 2)
    _create_datum(ws_id, source_id, QTY, 0.6, "g/(L*d)", 3, 3)
    step = _compare(tmp_path)
    assert step.reason == REASON_AMBIGUOUS_DATUM and step.comparison is None


def test_zero_datum_cannot_take_a_relative_tolerance(seeded, tmp_path: Path) -> None:
    ws_id, source_id = seeded
    _dynamic_run(ws_id)
    _create_datum(ws_id, source_id, QTY, 0.0, "g/(L*d)", 4, 4)
    step = _compare(tmp_path)
    assert step.reason == REASON_MISSING_DATUM and step.comparison is None


def test_stale_unknown_and_ambiguous_runs_are_not_compared(seeded, tmp_path: Path) -> None:
    ws_id, source_id = seeded
    _create_datum(ws_id, source_id, QTY, 0.5, "g/(L*d)", 2, 2)
    _dynamic_run(ws_id, current=False)  # no recorded draft digest: currency unknown
    assert _compare(tmp_path).reason == REASON_MISSING_RECORD
    state, _ = _dynamic_run(ws_id, name="Linea 2")
    assert _compare(tmp_path).status == "green"
    _dynamic_run(ws_id, name="Linea 3")
    assert _compare(tmp_path).reason == REASON_AMBIGUOUS_RUN
    draft.patch(ws_id, state["draft_id"], state["revision"], [AddStream(op="add_stream", id="x", tag="X", x=0, y=200)])
    step = _compare(tmp_path)
    assert step.status == "green" and "Linea 3" in (step.comparison.run_label or "")


def test_rerun_of_the_same_draft_and_scenario_is_not_ambiguous(seeded, tmp_path: Path) -> None:
    ws_id, source_id = seeded
    _create_datum(ws_id, source_id, QTY, 0.5, "g/(L*d)", 2, 2)
    state, _ = _dynamic_run(ws_id)
    job_id = _record_dynamic_job(ws_id, state["draft_id"], manifest=MANIFEST, finished_at="2026-12-06T02:00:00Z")
    path = build_paths().data_root / "process_dynamic" / ws_id / job_id / "job.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    record["identity"] = {"content_digest": draft.current_digest(ws_id, state["draft_id"])}
    path.write_text(json.dumps(record), encoding="utf-8")
    step = _compare(tmp_path)
    assert step.status == "green" and step.comparison.run_id.endswith(job_id)


def test_out_of_band_against_the_datum_is_red(seeded, tmp_path: Path) -> None:
    ws_id, source_id = seeded
    _dynamic_run(ws_id)
    _create_datum(ws_id, source_id, QTY, 0.5, "g/(L*d)", 2, 2)
    step = _compare(tmp_path, LITERATURE_COMPARE.replace("0.05", "0.001"))
    assert step.reason == REASON_OUT_OF_TOLERANCE and step.comparison.published_entry_id is not None


def test_case_typed_value_keeps_its_path(seeded, tmp_path: Path) -> None:
    step = _compare(tmp_path, f'quantity = "{QTY}"\nvalue = 0.5\nunit = "g/(L*d)"\nrel_tol = 0.05')
    assert step.status == "green" and step.comparison.run_id == "bench-1"
    assert step.comparison.published_entry_id is None


@pytest.mark.parametrize(
    ("compare", "message"),
    [
        (LITERATURE_COMPARE + "\nvalue = 0.5", "come from the accepted datum"),
        (LITERATURE_COMPARE + '\nunit = "g/(L*d)"', "come from the accepted datum"),
        (f'quantity = "{QTY}"\npublished = "literature"\nrel_tol = 0.05', "rel_tol_reason"),
        (f'quantity = "{QTY}"\npublished = "paper"\nrel_tol = 0.05', "compare.published"),
    ],
)
def test_literature_mode_refuses_typed_numbers_and_unjustified_tolerance(tmp_path: Path, compare: str, message: str) -> None:
    definitions, errors = load_case_definitions((_case_file(tmp_path, compare),))
    assert definitions == []
    assert len(errors) == 1 and message in errors[0].message


@pytest.fixture
def verdict_client(seeded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    case_file = _case_file(tmp_path)
    monkeypatch.setattr(case_verdicts, "load_case_definitions", lambda: load_case_definitions((case_file,)))
    with TestClient(create_app()) as client:
        yield client, seeded, case_file


def _payload(run_id: str, **overrides) -> dict:
    payload = {"case_id": "lit-bound-1", "run_id": run_id, "quantity": QTY, "published_value": 0.5,
               "published_unit": "g/(L*d)", "rel_tol": 0.05}
    payload.update(overrides)
    return payload


def test_verdict_takes_the_datum_and_the_selected_run_only(verdict_client) -> None:
    client, (ws_id, source_id), _ = verdict_client
    url = f"/workspaces/{ws_id}/engineering/case-verdicts"
    state, run_ref = _dynamic_run(ws_id)
    missing = client.post(url, json=_payload(run_ref))
    assert missing.status_code == 422 and missing.json()["detail"]["code"] == REASON_MISSING_DATUM
    _create_datum(ws_id, source_id, QTY, 0.5, "g/(L*d)", 2, 2)
    for override in ({"published_value": 0.49}, {"published_unit": "kg/(m^3*d)"}, {"rel_tol": 0.5}):
        refused = client.post(url, json=_payload(run_ref, **override))
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "published_mismatch", override
    bench = client.post(url, json=_payload("bench-1"))
    assert bench.status_code == 409 and bench.json()["detail"]["code"] == "run_not_selected"
    # A value that survived a JSON round trip still matches.
    recorded = client.post(url, json=_payload(run_ref, published_value=json.loads(json.dumps(0.5))))
    assert recorded.status_code in (200, 201), recorded.text
    assert recorded.json()["published_value"] == 0.5 and recorded.json()["verdict"] == "pass"
    draft.patch(ws_id, state["draft_id"], state["revision"], [AddStream(op="add_stream", id="x", tag="X", x=0, y=200)])
    stale = client.post(url, json=_payload(run_ref))
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "run_not_selected"


def test_verdict_on_an_ambiguous_datum_or_invalid_case_is_refused(verdict_client, tmp_path: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    client, (ws_id, source_id), _ = verdict_client
    url = f"/workspaces/{ws_id}/engineering/case-verdicts"
    _, run_ref = _dynamic_run(ws_id)
    _create_datum(ws_id, source_id, QTY, 0.5, "g/(L*d)", 2, 2)
    _create_datum(ws_id, source_id, QTY, 0.6, "g/(L*d)", 3, 3)
    res = client.post(url, json=_payload(run_ref))
    assert res.status_code == 422 and res.json()["detail"]["code"] == REASON_AMBIGUOUS_DATUM
    invalid = _case_file(tmp_path / "bad" if (tmp_path / "bad").mkdir() is None else tmp_path,
                         LITERATURE_COMPARE.replace("rel_tol = 0.05", "rel_tol = 2.0"))
    monkeypatch.setattr(case_verdicts, "load_case_definitions", lambda: load_case_definitions((invalid,)))
    res = client.post(url, json=_payload(run_ref))
    assert res.status_code == 422 and res.json()["detail"]["code"] == "case_invalid"


def test_current_dynamic_run_wins_over_a_bench_run_and_units_convert(seeded, tmp_path: Path) -> None:
    ws_id, source_id = seeded
    _create_datum(ws_id, source_id, QTY, 0.5, "g/(L*d)", 2, 2)
    _, run_ref = _dynamic_run(ws_id)
    step = _compare(tmp_path)
    assert step.comparison.run_id == run_ref
    # The run reports kg/(m^3*d); the deviation is taken in the datum's unit.
    assert step.comparison.computed_in_published_unit == pytest.approx(0.49)
    assert step.comparison.deviation == pytest.approx(0.02)


def test_duplicate_case_ids_are_board_errors(tmp_path: Path) -> None:
    path = _case_file(tmp_path)
    path.write_text(path.read_text(encoding="utf-8") * 2, encoding="utf-8")
    definitions, errors = load_case_definitions((path,))
    assert [d.id for d in definitions] == ["lit-bound-1"]
    assert any("duplicate case id" in e.message for e in errors)


def test_case_typed_verdict_keeps_its_path(seeded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws_id, _ = seeded
    case_file = _case_file(tmp_path, f'quantity = "{QTY}"\nvalue = 0.5\nunit = "g/(L*d)"\nrel_tol = 0.05')
    monkeypatch.setattr(case_verdicts, "load_case_definitions", lambda: load_case_definitions((case_file,)))
    with TestClient(create_app()) as client:
        res = client.post(f"/workspaces/{ws_id}/engineering/case-verdicts", json=_payload("bench-1", published_value=0.51))
    assert res.status_code in (200, 201), res.text
    assert res.json()["published_value"] == 0.51
