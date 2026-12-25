"""A run beside the one before it."""

from __future__ import annotations

import copy

import pytest

from app.modules.process_stack import draft, results_view, run_compare


def _document(pressure: float = 3.0) -> dict:
    return {"name": "Plant", "compounds": ["Water"], "property_package": "NRTL", "objects": {
        "p": {"id": "p", "kind": "unit", "type": "Pump", "tag": "P-1", "mode": "outlet_pressure", "x": 0, "y": 0,
              "params": {"outlet_pressure": {"value": pressure, "unit": "bar", "si": pressure * 1e5}}, "options": {}},
        "f": {"id": "f", "kind": "stream", "type": "MaterialStream", "tag": "FEED", "source": None,
              "target": {"unit": "p", "port": 0}, "spec": {"composition": {"Water": 1.0}}}}}


def _view(run_id: str, pressure: float, flow: float = 2.0, findings: list | None = None) -> dict:
    return {"run_id": run_id, "label": "current", "findings": findings or [], "kpis": [],
            "streams": {"OUT": {"role": "product", "from": "P-1", "to": None, "culture": None, "mass_fractions": {},
                                "pressure": {"value": pressure, "unit": "bar"}, "mass_flow": {"value": flow, "unit": "kg/s"},
                                "temperature": {"value": None, "status": "unavailable", "reason": "x"}}},
            "units": {"P-1": {"type": "Pump", "quantities": {"power": {"value": pressure * 10, "unit": "W"}}}}}


def test_what_moved_has_its_earlier_value_and_what_did_not_has_none() -> None:
    now = _view("b", 4.0, flow=2.0 + 1e-7)
    found = run_compare.compare(now, _document(4.0), _view("a", 3.0), _document(3.0))
    assert now["streams"]["OUT"]["pressure"] == {"value": 4.0, "unit": "bar", "previous": 3.0}
    assert "previous" not in now["streams"]["OUT"]["mass_flow"], "the noise of a solver is not a change"
    assert found["changes"] == ["P-1 outlet pressure: 3 bar → 4 bar"]
    assert sorted(found["moved"]) == ["OUT pressure: 3 → 4 bar", "P-1 power: 30 → 40 W"]
    assert found["same_count"] == 1 and found["moved_count"] == 2


def test_units_added_removed_and_reconnected_are_said() -> None:
    now = _document()
    now["objects"]["v"] = {"id": "v", "kind": "unit", "type": "Valve", "tag": "V-1", "mode": "pressure_drop", "params": {}}
    now["objects"]["f"]["target"] = {"unit": "v", "port": 0}
    said = run_compare.changes(_document(), now)
    assert "FEED to: P-1 → V-1" in said and "V-1: none → in the flowsheet" in said
    assert "V-1: in the flowsheet → none" in run_compare.changes(now, _document())


def test_a_value_shown_in_another_unit_is_not_compared() -> None:
    now, before = _view("b", 4.0), _view("a", 3.0)
    before["streams"]["OUT"]["pressure"]["unit"] = "kPa"
    run_compare.compare(now, _document(4.0), before, _document(3.0))
    assert "previous" not in now["streams"]["OUT"]["pressure"]


def test_only_new_warnings_are_called_new() -> None:
    old = {"severity": "warning", "object": "P-1", "message": "Cavitation"}
    new = {"severity": "warning", "object": "V-1", "message": "Too fast"}
    found = run_compare.compare(_view("b", 4.0, findings=[old, new]), _document(4.0), _view("a", 3.0, findings=[old]), _document())
    assert found["new_warnings"] == ["V-1: Too fast"]


@pytest.fixture
def earlier(monkeypatch: pytest.MonkeyPatch) -> dict:
    documents = {"r1": _document(2.0), "r2": _document(3.0), "r3": copy.deepcopy(_document(4.0)), "r4": _document(4.0)}
    documents["r4"]["objects"]["p"]["x"] = 500  # only moved on the page
    runs = [{"run_id": name, "started_at": name, "action": "run", "draft_revision": name,
             "outcome": {"results_available": "converged" if name != "r3" else "none"}} for name in ("r3", "r2", "r1")]
    monkeypatch.setattr(draft, "list_runs", lambda _directory: copy.deepcopy(runs))
    monkeypatch.setattr(draft, "load_revision", lambda _directory, revision: {"document": documents[revision]})
    monkeypatch.setattr(results_view, "build", lambda run, _document, workspace_id: _view(run["run_id"], int(run["run_id"][1]) + 1))
    return documents


def test_it_is_compared_with_the_last_solved_run_of_another_flowsheet(earlier: dict, tmp_path) -> None:
    view = run_compare.with_previous(tmp_path, {"run_id": "r4", "started_at": "r4"}, _view("r4", 4.0), earlier["r4"], workspace_id="w")
    assert view["previous"]["run_id"] == "r2" and view["streams"]["OUT"]["pressure"]["previous"] == 3
    assert run_compare.for_the_model(view)["against_the_run_before"]["changes"] == ["P-1 outlet pressure: 3 bar → 4 bar"]


def test_the_same_flowsheet_and_an_unsolved_run_have_nothing_beside_them(earlier: dict, tmp_path) -> None:
    first = {"run_id": "r1", "started_at": "r1"}
    assert "previous" not in run_compare.with_previous(tmp_path, first, _view("r1", 2.0), earlier["r1"], workspace_id="w")
    unsolved = {**_view("r4", 4.0), "label": "last_iterate"}
    assert "previous" not in run_compare.with_previous(tmp_path, {"run_id": "r4", "started_at": "r4"}, unsolved, earlier["r4"], workspace_id="w")
    assert run_compare.for_the_model(unsolved) == {}


def test_what_is_not_a_number_of_a_unit_is_said_too_and_a_new_name_is_not_a_change() -> None:
    now = _document()
    now["name"] = "Another name"
    assert run_compare.changes(_document(), now) == []
    now["solver"] = {"method": "wegstein"}
    now["reactions"] = {"r1": {"rate_constant": {"value": 0.2, "unit": "1/s", "si": 0.2}}}
    now["objects"]["p"]["limits"] = {"power": {"max": 100}}
    assert run_compare.changes(_document(), now) == ["P-1 limits power max: none → 100", "solver method: none → wegstein",
                                                     "reactions r1 rate constant: none → 0.2 1/s"]


def test_the_error_of_the_solver_never_counts_as_a_change_of_the_plant() -> None:
    now, before = _view("b", 4.0), _view("a", 4.0)
    now["units"]["P-1"]["quantities"]["mass_flow_error"] = {"value": 4e-9, "unit": "kg/s"}
    before["units"]["P-1"]["quantities"]["mass_flow_error"] = {"value": -1e-9, "unit": "kg/s"}
    assert run_compare.compare(now, _document(), before, _document())["moved"] == []


def test_a_long_list_says_how_much_is_left_out() -> None:
    from app.modules.workspace_actions.service import _first

    assert _first(["a", "b", "c"], 9, 2) == "a; b; and 7 more" and _first([], 0, 6) == "nothing"
