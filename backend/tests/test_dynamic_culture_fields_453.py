"""Declared passive culture transport and closure (spec 453)."""

import copy
import math

import numpy as np
import pytest

from app.modules.process_stack import dynamic_engine, dynamic_state_layout
from app.modules.process_stack.dynamic_models import Schedule
from tests.test_process_dynamic_engine import _minimal_snapshot


class InertGrowth:
    nitrogen_quota = 0.05
    oxygen_yield = 1.0
    kla_h = 0.0
    oxygen_saturation = 0.01
    extinction = 0.0
    diameter = 0.05

    @staticmethod
    def rates_at(*_args):
        return 0.0, 0.0


@pytest.fixture
def tracer(monkeypatch):
    fields = (*dynamic_state_layout.CULTURE_FIELD_DECLARATION,
              dynamic_state_layout.CultureField("tracer", "kg/m3"))
    monkeypatch.setattr(dynamic_state_layout, "CULTURE_FIELD_DECLARATION", fields)
    monkeypatch.setattr(dynamic_engine.pbr_unit, "build_growth", lambda *_args: InertGrowth())
    monkeypatch.setattr(dynamic_engine, "_growth_for_unit", lambda *_args, **_kwargs: InertGrowth())
    monkeypatch.setattr(dynamic_engine, "_profile_par", lambda *_args: 0.0)
    monkeypatch.setattr(dynamic_engine, "_profile_temperature", lambda *_args: 298.15)
    return fields


def _run(payload):
    return dynamic_engine.run(dynamic_engine.Snapshot(payload, "tracer"),
                              cancelled=lambda: False, progress=lambda _value: None)


def test_declaration_sets_field_positions_and_units(tracer):
    layout = dynamic_state_layout.StateLayout(4)
    assert tuple(record.name for record in layout.field_records) == ("X", "N", "O2", "tracer")
    assert [record.coupled for record in layout.field_records] == [True, True, True, False]
    assert layout.field_records[-1].unit == "kg/m3"
    assert layout.culture(0)[-1] == layout.unit(0, "tracer")
    assert layout.boundary_culture()[-1] == layout.boundary("tracer")


def test_tracer_washin_and_action_free_balance(tracer):
    payload = copy.deepcopy(_minimal_snapshot().payload)
    payload["scenario"]["initial"] = {"PBR1": {"tracer": 0.0}}
    payload["topology"]["flows"] = {"feed": 0.001, "product": 0.001}
    payload["topology"]["feeds"] = {"feed": {"X": 1.0, "N": 0.2, "O2": 0.01, "tracer": 2.0}}
    result = _run(payload)
    assert result.status == "succeeded", result.error
    expected = 2.0 * (1.0 - math.exp(-0.001 * 120.0))
    assert result.series["PBR1_tracer"][-1] == pytest.approx(expected, rel=payload["scenario"]["rtol"] * 100)
    assert result.manifest["channels"]["PBR1_tracer"] == "kg/m3"
    assert result.manifest["balances"]["asserted"] is True
    assert result.manifest["balances"]["aggregate"]["tracer"]["residual_abs_kg"] < 1e-8


def test_nonzero_initial_tracer_and_legacy_harvest_balance(tracer):
    payload = copy.deepcopy(_minimal_snapshot().payload)
    payload["scenario"]["initial"] = {"PBR1": {"tracer": 3.0}}
    payload["schedule"]["events"] = [
        {"type": "harvest", "time_s": 60.0, "unit": "PBR1", "fraction": 0.25}]
    result = _run(payload)
    assert result.status == "succeeded", result.error
    assert result.series["PBR1_tracer"][0] == 3.0
    assert result.series["PBR1_tracer"][-1] == pytest.approx(2.25)
    assert result.manifest["balances"]["aggregate"]["tracer"]["residual_abs_kg"] < 1e-8


def test_absent_tracer_in_legacy_thermal_feed_defaults_to_zero(tracer):
    payload = copy.deepcopy(_minimal_snapshot(thermal_mode="state").payload)
    payload["topology"]["feeds"]["feed"] = [1.0, 0.2, 0.01, 298.15]
    result = _run(payload)
    assert result.status == "succeeded", result.error
    assert np.all(result.series["PBR1_tracer"] == 0.0)


def test_four_unit_splitter_transports_tracer(tracer):
    payload = copy.deepcopy(_minimal_snapshot().payload)
    prototype = payload["units"][0]
    payload["units"] = [dict(copy.deepcopy(prototype), tag=f"PBR{i}",
                             unit={"id": f"p{i}", "type": "PhotobioreactorT1"},
                             state=[1.0, 0.2, 0.01, float(i)]) for i in range(1, 5)]
    streams = [{"id": "feed", "tag": "Feed", "source": None, "target": {"unit": "p1"}},
               {"id": "split", "tag": "SplitIn", "source": {"unit": "p1"}, "target": {"unit": "s"}}]
    flows = {"feed": 0.001, "split": 0.001}
    for i, flow in enumerate((0.0004, 0.0003, 0.0003), 2):
        streams.extend(({"id": f"to{i}", "tag": f"To{i}", "source": {"unit": "s", "port": i - 2},
                         "target": {"unit": f"p{i}"}},
                        {"id": f"out{i}", "tag": f"Out{i}", "source": {"unit": f"p{i}"}, "target": None}))
        flows[f"to{i}"] = flow
        flows[f"out{i}"] = flow
    payload["topology"] = {"units": [*(unit["unit"] for unit in payload["units"]),
                                     {"id": "s", "tag": "Splitter", "type": "Splitter"}],
                           "streams": streams, "flows": flows,
                           "feeds": {"feed": {"X": 1.0, "N": 0.2, "O2": 0.01, "tracer": 2.0}}}
    result = _run(payload)
    assert result.status == "succeeded", result.error
    assert all(f"PBR{i}_tracer" in result.series for i in range(1, 5))
    assert result.series["PBR1_tracer"][-1] > 1.0
    assert result.series["PBR2_tracer"][-1] < 2.0
    assert result.manifest["balances"]["aggregate"]["tracer"]["residual_abs_kg"] < 1e-8


def test_four_unit_mixer_and_splitter_weight_tracer_by_flow(tracer):
    layout = dynamic_state_layout.StateLayout(4)
    units = [{"tag": f"PBR{i}", "unit": {"id": f"p{i}"}, "growth": InertGrowth()}
             for i in range(1, 5)]
    state = np.zeros(layout.length)
    for i, concentration in enumerate((1.0, 2.0, 0.0, 0.0)):
        state[layout.unit(i, "tracer")] = concentration
    streams = [
        {"id": "a", "source": {"unit": "p1"}, "target": {"unit": "mix"}},
        {"id": "b", "source": {"unit": "p2"}, "target": {"unit": "mix"}},
        {"id": "mixed", "source": {"unit": "mix"}, "target": {"unit": "split"}},
        {"id": "c", "source": {"unit": "split", "port": 0}, "target": {"unit": "p3"}},
        {"id": "d", "source": {"unit": "split", "port": 1}, "target": {"unit": "p4"}},
    ]
    topology = {"units": [{"id": "mix", "type": "Mixer"}, {"id": "split", "type": "Splitter"}],
                "streams": streams, "feeds": {}}
    flows = {"a": 0.4, "b": 0.6, "mixed": 1.0, "c": 0.5, "d": 0.5}
    runtime = dynamic_engine._network_runtime(topology, flows, units)
    concentrations = dynamic_engine._network_concentrations(topology, runtime, state, units, flows, layout=layout)
    for stream in ("mixed", "c", "d"):
        assert concentrations[f"stream:{stream}"][3] == pytest.approx(1.6)


def test_campaign_actions_carry_tracer(tracer):
    layout = dynamic_state_layout.StateLayout(1)
    unit = {"tag": "Tank", "unit": {"id": "tank", "type": "HoldupTank"},
            "volume_m3": 1.0, "growth": InertGrowth(),
            "growth_template_params": {}, "params": {}, "model": {}}
    state = np.zeros(layout.length)
    state[list(layout.culture(0))] = [1.0, 0.2, 0.01, 4.0]
    event = {"time_s": 60.0, "actions": [
        {"type": "draw", "tank": "Tank", "volume_m3": 0.2},
        {"type": "separate", "recovery": 0.5, "concentration_factor": 2.0, "return_to": "Tank"},
        {"type": "refill", "tank": "Tank", "volume_m3": 0.1,
         "medium": {"N": 0.2, "O2": 0.01, "tracer": 8.0}},
        {"type": "inoculate", "tank": "Tank", "volume_m3": 0.1,
         "culture": {"X": 1.0, "N": 0.2, "O2": 0.01, "tracer": 6.0}}]}
    log = []
    result = dynamic_engine._apply_actions(state, (0, event), [unit], log, 0,
                                           {"culture_loops": []}, dynamic_engine._campaign_ledger(layout), layout)
    assert result[layout.unit(0, "tracer")] > 4.0
    assert abs(log[0]["balance"]["closure"]["tracer_kg"]) < 1e-12
    assert "tracer_kg" in log[0]["inventory_deltas"]["added"]


def test_campaign_run_closes_tracer_balance(tracer):
    payload = copy.deepcopy(_minimal_snapshot().payload)
    payload["units"][0].update(tag="Tank", unit={"id": "tank", "type": "HoldupTank"},
                                params={"temperature": 298.15}, growth_template_params={})
    payload["scenario"]["initial"] = {"Tank": {"tracer": 4.0}}
    payload["topology"]["units"] = [payload["units"][0]["unit"]]
    payload["topology"]["streams"][0]["target"]["unit"] = "tank"
    payload["topology"]["streams"][1]["source"]["unit"] = "tank"
    payload["topology"]["feeds"] = {"feed": {"X": 1.0, "N": 0.2, "O2": 0.01, "tracer": 4.0}}
    payload["schedule"]["events"] = [{"type": "actions", "time_s": 60.0, "actions": [
        {"type": "draw", "tank": "Tank", "volume_m3": 0.2},
        {"type": "separate", "recovery": 0.5, "concentration_factor": 2.0, "return_to": "Tank"},
        {"type": "refill", "tank": "Tank", "volume_m3": 0.1,
         "medium": {"N": 0.2, "O2": 0.01, "tracer": 8.0}},
        {"type": "inoculate", "tank": "Tank", "volume_m3": 0.1,
         "culture": {"X": 1.0, "N": 0.2, "O2": 0.01, "tracer": 6.0}}]}]
    Schedule.model_validate({"id": "tracer", "events": payload["schedule"]["events"]})
    result = _run(payload)
    assert result.status == "succeeded", result.error
    assert result.manifest["balances"]["asserted"] is True
    assert result.manifest["balances"]["aggregate"]["tracer"]["residual_abs_kg"] < 1e-8
    assert "tracer_kg" in result.manifest["campaign"]["ledger"]["added"]


def test_action_free_open_balance_is_rejected(tracer, monkeypatch):
    original = dynamic_engine._balance_components

    def opened(*args):
        initial, boundary, generated, impulses, residual = original(*args)
        residual[0] += 1.0
        return initial, boundary, generated, impulses, residual

    monkeypatch.setattr(dynamic_engine, "_balance_components", opened)
    result = _run(copy.deepcopy(_minimal_snapshot().payload))
    assert result.status == "failed"
    assert result.error["code"] == "BALANCE_NOT_CLOSED"
