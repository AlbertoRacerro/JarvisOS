"""Spec 473 (PROCESS-LIMITING-SCAN-1): quick bounds on every draft revision, offline."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.modules.agents.hermes import broker_mcp
from app.modules.agents.hermes.knowledge_read_tool import dispatch_knowledge_read_tool
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall
from app.modules.bio_models import service as bio_models
from app.modules.photobioreactor.axial_oxygen import max_run_length
from app.modules.process_stack import draft, pbr_unit, quick_bounds
from app.modules.process_stack.draft_models import (
    AddUnit,
    Delete,
    ScanQuantity,
    SetScanSettings,
    SetUnitModel,
    SetUnitParams,
)
from tests.plumbing_170_support import new_workspace, pbr_ops, pbr_quantities, pin_of

SETTINGS = {
    "inlet_oxygen_fraction": (1.0, "dimensionless"),
    "oxygen_limit_fraction": (3.0, "dimensionless"),
    "peak_volumetric_productivity": (1.2, "kg/(m3*d)"),
    "available_head": (2.0, "bar"),
}


def _settings_op(unit: str | None = None, **values: tuple[float, str] | None) -> SetScanSettings:
    return SetScanSettings(op="set_scan_settings", unit=unit, values={
        key: None if item is None else ScanQuantity(value=item[0], unit=item[1]) for key, item in values.items()})


def _make_card(workspace_id: str) -> dict[str, Any]:
    """A card the PBR unit can resolve: a complete parameter set (synthetic values) and T1-supported forms."""
    parameter_set = bio_models.create_set(workspace_id, "scan parameters")
    for symbol, value, unit in (
        ("K_I", 150.0, "umol/(m**2*s)"), ("K_j_0", 0.001, "kg/m3"), ("k_d", 0.003, "1/hour"),
        ("a", 1.8, "1"), ("b", 0.5, "1"), ("c", 0.1, "1"), ("d", 0.01, "1"),
        ("w_ash", 0.05, "1"), ("k_X", 150.0, "m**2/kg"), ("T_min", 278.15, "K"),
        ("T_opt", 298.15, "K"), ("T_max", 318.15, "K"),
    ):
        parameter_set = bio_models.edit_set_value(
            workspace_id, parameter_set["id"], symbol, {"value": value, "unit": unit, "expected_unit": unit},
            parameter_set["revision"], parameter_set["digest"])
    return bio_models.create_card(
        workspace_id, "scan card", parameter_set["id"],
        {"light": "light.monod", "optics": "optics.slab_response_average", "temperature": "temperature.ctmi",
         "nutrients": ["nutrient.monod"], "combination": "combine.liebig", "loss": "loss.first_order",
         "stoichiometry": "stoich.photoautotrophic"},
        {"value": 0.08, "unit": "1/hour"})


def _draft(*, pinned: bool = True, settings: bool = True) -> tuple[str, str, dict[str, Any]]:
    """A workspace with one photobioreactor draft: (workspace, draft id, card)."""
    workspace_id = new_workspace()
    card = _make_card(workspace_id)
    ops = pbr_ops()
    if pinned:
        ops.append(SetUnitModel(op="set_unit_model", unit="pbr", model=pin_of(card)))  # type: ignore[arg-type]
    if settings:
        ops.append(_settings_op(**SETTINGS))
    created = draft.create_draft(workspace_id, "scan")
    state = draft.patch(workspace_id, created["draft_id"], created["revision"], ops)
    return workspace_id, state["draft_id"], card


def _by_check(scan: dict[str, Any], check: str, unit_id: str = "pbr") -> dict[str, Any]:
    return next(item for item in scan["checks"] if item["check"] == check and item["unit_id"] == unit_id)


def _yield_of(workspace_id: str, card: dict[str, Any]) -> float:
    pin = pin_of(card)
    return float(bio_models.resolve_growth_model(
        workspace_id, pin["card_id"], pin["card_revision"], pin["card_digest"])["oxygen_yield"])


def test_oxygen_length_limit_matches_the_closed_form_and_max_run_length() -> None:
    workspace_id, draft_id, card = _draft()
    y_o2 = _yield_of(workspace_id, card)
    check = _by_check(quick_bounds.limiting_scan(workspace_id, draft_id), "oxygen_length")
    u, c_sat = 0.5, 0.008
    expected = u * (3.0 - 1.0) * c_sat / (1.2 / 86400.0 * y_o2)
    assert check["limit"] == pytest.approx(expected, rel=1e-9)
    assert check["limit"] == pytest.approx(max_run_length(
        c_in_mol_m3=1.0 * c_sat, c_out_mol_m3=3.0 * c_sat, u_l_m_s=u, r_o2_mol_m3_s=1.2 / 86400.0 * y_o2), rel=1e-9)
    assert check["value"] == 100.0 and check["unit"] == "m"
    assert check["utilisation"] == pytest.approx(100.0 / expected)
    assert check["margin"] == pytest.approx(1.0 - 100.0 / expected)
    sources = {item["name"]: item["source"] for item in check["inputs"]}
    assert sources == {"tube_length": "draft", "liquid_velocity": "draft", "oxygen_saturation": "draft",
                       "inlet_oxygen_fraction": "assumption", "oxygen_limit_fraction": "assumption",
                       "peak_volumetric_productivity": "assumption", "oxygen_yield": "model_card"}
    assert next(item for item in check["inputs"] if item["name"] == "oxygen_yield")["ref"]["card_id"] == card["id"]


def test_oxygen_length_is_exceeded_only_beyond_the_limit() -> None:
    workspace_id, draft_id, _card = _draft()
    limit = _by_check(quick_bounds.limiting_scan(workspace_id, draft_id), "oxygen_length")["limit"]
    for length, verdict in ((limit * 0.999, "ok"), (limit, "ok"), (limit * 1.001, "exceeded")):
        state = draft.projection(workspace_id, draft_id)
        draft.patch(workspace_id, draft_id, state["revision"], [SetUnitParams(
            op="set_unit_params", unit="pbr", values=pbr_quantities(tube_length=(length, "m")))])
        item = _by_check(quick_bounds.limiting_scan(workspace_id, draft_id), "oxygen_length")
        assert item["verdict"] == verdict, length


def test_unpinned_unit_and_absent_settings_are_missing_and_named() -> None:
    workspace_id, draft_id, _card = _draft(pinned=False, settings=False)
    scan = quick_bounds.limiting_scan(workspace_id, draft_id)
    oxygen, head = _by_check(scan, "oxygen_length"), _by_check(scan, "loop_head")
    assert oxygen["verdict"] == "missing" and oxygen["value"] is None and oxygen["limit"] is None
    assert oxygen["reason"]["missing"] == ["inlet_oxygen_fraction", "oxygen_limit_fraction",
                                           "peak_volumetric_productivity", "model_card"]
    assert head["verdict"] == "missing" and head["reason"]["missing"] == ["available_head"]
    assert scan["binding"] is None and not any(item["binding"] for item in scan["checks"])
    only_card = quick_bounds.limiting_scan(*_draft(pinned=False)[:2])
    assert _by_check(only_card, "oxygen_length")["reason"]["missing"] == ["model_card"]
    assert _by_check(only_card, "loop_head")["verdict"] != "missing"


def test_missing_draft_parameter_is_named_not_passed() -> None:
    workspace_id, draft_id, _card = _draft()
    directory = draft.draft_dir(workspace_id, draft_id)
    document = draft.load_revision(directory, draft._head(directory)["revision"])["document"]
    del document["objects"]["pbr"]["params"]["liquid_velocity"]
    scan = quick_bounds.scan_document(document, workspace_id)
    assert _by_check(scan, "oxygen_length")["reason"]["missing"] == ["liquid_velocity"]
    assert _by_check(scan, "loop_head")["reason"]["missing"] == ["liquid_velocity"]


def test_loop_head_matches_hydraulics_and_allowed_length() -> None:
    workspace_id, draft_id, _card = _draft()
    check = _by_check(quick_bounds.limiting_scan(workspace_id, draft_id), "loop_head")
    hydro = pbr_unit.hydraulics({
        "temperature_mean": 298.15, "liquid_velocity": 0.5, "tube_inner_diameter": 0.05, "tube_length": 100.0,
        "baffle_friction_multiplier": 1.5, "pump_efficiency": 0.6, "tube_count": 10.0})
    assert check["value"] == hydro["pressure_drop"] > 0.0
    assert check["limit"] == pytest.approx(200000.0, rel=1e-12)
    assert check["derived"]["allowed_length"] == pytest.approx(100.0 * 200000.0 / hydro["pressure_drop"], rel=1e-9)
    assert check["derived"]["regime"] == hydro["regime"]
    assert check["utilisation"] == pytest.approx(hydro["pressure_drop"] / 200000.0)
    assert {item["name"]: item["source"] for item in check["inputs"]}["available_head"] == "assumption"
    assert not any(key == "allowed_length" for key in _by_check(
        quick_bounds.limiting_scan(workspace_id, draft_id), "oxygen_length")["derived"])


def test_transitional_and_failed_hydraulics_are_missing_with_their_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    workspace_id, draft_id, _card = _draft()
    state = draft.projection(workspace_id, draft_id)
    draft.patch(workspace_id, draft_id, state["revision"], [SetUnitParams(
        op="set_unit_params", unit="pbr", values=pbr_quantities(liquid_velocity=(0.06, "m/s")))])
    transitional = _by_check(quick_bounds.limiting_scan(workspace_id, draft_id), "loop_head")
    assert transitional["verdict"] == "missing" and transitional["value"] is None
    assert transitional["reason"]["code"] == "PRESSURE_DROP_UNAVAILABLE"
    assert "transitional_regime" in transitional["reason"]["message"]

    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise pbr_unit.PbrFailure("PBR_HYDRAULICS_UNAVAILABLE", "coolprop said no")

    monkeypatch.setattr(pbr_unit, "hydraulics", fail)
    failed = _by_check(quick_bounds.limiting_scan(workspace_id, draft_id), "loop_head")
    assert failed["verdict"] == "missing" and failed["reason"]["code"] == "PBR_HYDRAULICS_UNAVAILABLE"
    assert failed["reason"]["message"] == "coolprop said no"


def test_ranking_orders_by_utilisation_with_ties_in_registry_order(monkeypatch: pytest.MonkeyPatch) -> None:
    workspace_id, draft_id, _card = _draft()
    real = quick_bounds.limiting_scan(workspace_id, draft_id)
    computed = [item for item in real["checks"] if item["verdict"] != "missing"]
    assert [item["utilisation"] for item in computed] == sorted((item["utilisation"] for item in computed), reverse=True)
    assert computed[0]["binding"] is True and real["binding"] == {"check": computed[0]["check"], "unit_id": "pbr"}

    def fake(check_id: str, utilisation: float | None) -> quick_bounds.Check:
        def run(document: dict[str, Any], unit: dict[str, Any], _workspace: str) -> dict[str, Any]:
            inputs = quick_bounds._inputs(document, unit)
            if utilisation is None:
                inputs.missing.append("nothing")
                return quick_bounds._missing(check_id, unit, "q", "m", inputs, "missing_input", "x")
            return quick_bounds._result(check_id, unit, "q", "m", inputs, value=utilisation, limit=1.0)
        return quick_bounds.Check(check_id, ("PhotobioreactorT1",), run)

    monkeypatch.setattr(quick_bounds, "CHECKS", (
        fake("a_missing", None), fake("b_low", 0.2), fake("c_tie", 0.8), fake("d_tie", 0.8), fake("e_over", 1.5)))
    directory = draft.draft_dir(workspace_id, draft_id)
    document = draft.load_revision(directory, draft._head(directory)["revision"])["document"]
    scan = quick_bounds.scan_document(document, workspace_id)
    assert [item["check"] for item in scan["checks"]] == ["e_over", "c_tie", "d_tie", "b_low", "a_missing"]
    assert [item["binding"] for item in scan["checks"]] == [True, False, False, False, False]
    assert [item["verdict"] for item in scan["checks"]] == ["exceeded", "ok", "ok", "ok", "missing"]
    monkeypatch.setattr(quick_bounds, "CHECKS", (fake("only_missing", None),))
    assert quick_bounds.scan_document(document, workspace_id)["binding"] is None


def test_settings_unit_scope_wins_and_units_are_converted() -> None:
    workspace_id, draft_id, card = _draft()
    y_o2 = _yield_of(workspace_id, card)
    state = draft.projection(workspace_id, draft_id)
    draft.patch(workspace_id, draft_id, state["revision"], [
        _settings_op("pbr", available_head=(50.0, "kPa"), peak_volumetric_productivity=(0.05, "kg/(m**3*h)"))])
    scan = quick_bounds.limiting_scan(workspace_id, draft_id)
    head, oxygen = _by_check(scan, "loop_head"), _by_check(scan, "oxygen_length")
    assert head["limit"] == pytest.approx(50000.0)
    assert {item["name"]: item["ref"]["scope"] for item in head["inputs"] if "ref" in item}["available_head"] == "unit"
    assert oxygen["limit"] == pytest.approx(0.5 * 2.0 * 0.008 / (0.05 / 3600.0 * y_o2), rel=1e-9)
    scopes = {item["name"]: item["ref"]["scope"] for item in oxygen["inputs"] if "ref" in item and "scope" in item["ref"]}
    assert scopes == {"inlet_oxygen_fraction": "draft", "oxygen_limit_fraction": "draft",
                      "peak_volumetric_productivity": "unit"}
    assert scan["settings"]["units"]["pbr"]["available_head"] == {"value": 50.0, "unit": "kPa"}


@pytest.mark.parametrize(("unit", "values", "code"), [
    ("nope", {"available_head": (1.0, "bar")}, "object_not_found"),
    (None, {"available_head": (1.0, "m")}, "unit_unsupported"),
    (None, {"available_head": (0.0, "bar")}, "scan_setting_out_of_range"),
    (None, {"available_head": (-1.0, "bar")}, "scan_setting_out_of_range"),
    (None, {"peak_volumetric_productivity": (0.0, "kg/(m3*d)")}, "scan_setting_out_of_range"),
    (None, {"inlet_oxygen_fraction": (-0.1, "dimensionless")}, "scan_setting_out_of_range"),
    (None, {"inlet_oxygen_fraction": (2.0, "dimensionless"), "oxygen_limit_fraction": (2.0, "dimensionless")},
     "scan_setting_out_of_range"),
    (None, {"bogus": (1.0, "bar")}, "scan_setting_unsupported"),
])
def test_scan_settings_refusals(unit: str | None, values: dict[str, Any], code: str) -> None:
    document = draft.apply_ops(draft.empty_document("v"), pbr_ops())
    with pytest.raises(draft.DraftError) as excinfo:
        draft.apply_ops(document, [_settings_op(unit, **values)])
    assert excinfo.value.code == code


def test_oxygen_fraction_order_is_checked_across_scopes() -> None:
    document = draft.apply_ops(draft.empty_document("v"), pbr_ops())
    document = draft.apply_ops(document, [_settings_op(oxygen_limit_fraction=(0.5, "dimensionless"))])
    with pytest.raises(draft.DraftError) as excinfo:
        draft.apply_ops(document, [_settings_op("pbr", inlet_oxygen_fraction=(0.9, "dimensionless"))])
    assert excinfo.value.code == "scan_setting_out_of_range"
    document = draft.apply_ops(document, [_settings_op("pbr", inlet_oxygen_fraction=(0.2, "dimensionless"))])
    with pytest.raises(draft.DraftError) as excinfo:
        draft.apply_ops(document, [_settings_op(oxygen_limit_fraction=(0.1, "dimensionless"))])
    assert excinfo.value.code == "scan_setting_out_of_range"


def test_non_positive_limit_or_negative_value_is_missing_not_ok() -> None:
    unit = {"id": "u", "tag": "U-1"}
    inputs = quick_bounds._Inputs(unit, {}, {}, [], [])
    for value, limit in ((-1.0, 10.0), (1.0, 0.0), (float("nan"), 1.0)):
        result = quick_bounds._result("c", unit, "q", "m", inputs, value=value, limit=limit)
        assert result["verdict"] == "missing" and result["reason"]["code"] == "value_out_of_range"


def test_scan_settings_wire_validation_refuses_non_finite_and_unknown_fields() -> None:
    with pytest.raises(ValueError):
        ScanQuantity(value=math.inf, unit="bar")
    with pytest.raises(ValueError):
        ScanQuantity.model_validate({"value": 1.0, "unit": "bar", "source": "x"})
    with pytest.raises(ValueError):
        SetScanSettings(op="set_scan_settings", values={})


def test_settings_keep_digest_runs_current_and_clearing_removes_the_key() -> None:
    base = draft.apply_ops(draft.empty_document("d"), pbr_ops(model=True))
    assert "scan_settings" not in base
    digest, content = draft._digest(base), draft.content_digest(base)
    with_settings = draft.apply_ops(base, [_settings_op(**SETTINGS), _settings_op("pbr", available_head=(1.0, "bar"))])
    assert draft._digest(with_settings) != digest
    assert set(with_settings["scan_settings"]) == {"draft", "units"}
    # process fingerprints read the draft objects only, so a settings edit leaves existing runs current
    from app.modules.process_stack.draft_compiler import expected, fingerprint, process_view, result_fingerprint

    def fingerprints(document: dict[str, Any]) -> tuple[str, str]:
        return (fingerprint(process_view(expected(document)), dwsim_version="v", mcp_sha256="m"),
                result_fingerprint(document, dwsim_version="v", mcp_sha256="m"))

    assert fingerprints(with_settings) == fingerprints(base)
    # the layout-free content digest (dynamic run currency, compare digests) ignores scan settings too
    assert draft.content_digest(with_settings) == content
    cleared = draft.apply_ops(with_settings, [
        _settings_op("pbr", available_head=None),
        _settings_op(**{key: None for key in SETTINGS})])
    assert "scan_settings" not in cleared
    assert draft._digest(cleared) == digest and draft.content_digest(cleared) == content
    # clearing something never set leaves no empty object behind
    assert "scan_settings" not in draft.apply_ops(base, [_settings_op(available_head=None)])
    partial = draft.apply_ops(with_settings, [_settings_op(**{key: None for key in SETTINGS})])
    assert set(partial["scan_settings"]) == {"units"}


def test_settings_edit_is_a_new_revision_and_deleting_the_unit_drops_its_settings() -> None:
    workspace_id, draft_id, _card = _draft(settings=False)
    before = draft.projection(workspace_id, draft_id)
    after = draft.patch(workspace_id, draft_id, before["revision"], [_settings_op("pbr", available_head=(1.0, "bar"))])
    assert after["revision"] != before["revision"] and after["seq"] == before["seq"] + 1
    document = draft.load_revision(draft.draft_dir(workspace_id, draft_id), after["revision"])["document"]
    removed = draft.apply_ops(document, [Delete(op="delete", id="pbr")])
    assert "scan_settings" not in removed


def test_only_photobioreactors_are_scanned() -> None:
    document = draft.apply_ops(draft.empty_document("d"), [
        AddUnit(op="add_unit", id="h1", type="Heater", tag="H1", x=0, y=0)])
    assert quick_bounds.scan_document(document, "ws") == {"checks": [], "binding": None, "settings": {}}


def test_route_and_assistant_view_return_the_same_result() -> None:
    workspace_id, draft_id, _card = _draft()
    with TestClient(app) as client:
        response = client.get(f"/workspaces/{workspace_id}/process/drafts/{draft_id}/limiting-scan")
        assert response.status_code == 200
        routed = response.json()
        assert client.get(f"/workspaces/{workspace_id}/process/drafts/{'x' * 3}/limiting-scan").status_code == 404
        patched = client.post(f"/workspaces/{workspace_id}/process/drafts/{draft_id}/patch", json={
            "expected_revision": routed["revision"], "ops": [{"op": "set_scan_settings", "values": {
                "available_head": {"value": 3.0, "unit": "bar"}}}]})
        assert patched.status_code == 200
        refused = client.post(f"/workspaces/{workspace_id}/process/drafts/{draft_id}/patch", json={
            "expected_revision": patched.json()["revision"], "ops": [{"op": "set_scan_settings", "values": {
                "available_head": {"value": 3.0, "unit": "furlong"}}}]})
        assert refused.status_code == 422 and refused.json()["detail"]["code"] == "unit_unsupported"
        routed = client.get(f"/workspaces/{workspace_id}/process/drafts/{draft_id}/limiting-scan").json()
    assert _by_check(routed, "loop_head")["limit"] == pytest.approx(300000.0)

    now = datetime.now(UTC)

    def call(arguments: dict[str, Any]) -> StructuredToolCall:
        return StructuredToolCall(
            call_id=str(uuid4()), capability_id="jarvis.knowledge_read", grant_id="g-473", correlation_id="c-473",
            session_ref=AgentSessionRef(
                jarvis_thread_id="t-473", hermes_session_id="h-473", profile_id="isaac", workspace_id=workspace_id,
                generation=1, upstream_revision="2bd378ed1b8d6bf2192cb26e0a55ff3091e6bd19"),
            arguments=arguments, requested_at=now, deadline_at=now + timedelta(seconds=60))

    result, error = dispatch_knowledge_read_tool(
        call({"grant_id": "g-473", "view": "limiting_scan", "draft_id": draft_id}), workspace_id, "err")
    assert error == "err" and result is not None and result["view"] == "limiting_scan"
    viewed = {key: value for key, value in result.items()
              if key not in {"view", "truncated", "withheld_count", "egress_mode", "sanitized"}}
    assert viewed == routed
    assert dispatch_knowledge_read_tool(
        call({"grant_id": "g-473", "view": "limiting_scan"}), workspace_id, "err") == (None, "invalid_arguments")
    assert dispatch_knowledge_read_tool(
        call({"grant_id": "g-473", "view": "limiting_scan", "draft_id": "nope"}), workspace_id, "err") == (None, "not_found")
    schema = next(tool for tool in broker_mcp._TOOLS if tool["name"] == "jarvis_knowledge_read")["inputSchema"]
    assert "limiting_scan" in schema["properties"]["view"]["enum"]
