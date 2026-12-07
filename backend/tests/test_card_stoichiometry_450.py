"""Spec 450: one card-derived biomass stoichiometry vector for steady and dynamic reactors."""

from __future__ import annotations

import inspect
import random
from typing import Any

import pytest

from app.modules.bio_models import forms
from app.modules.bio_models import service as bio_models
from app.modules.process_stack import carbonate, dynamic_engine, pbr_unit
from app.modules.process_stack.dynamic_engine import Snapshot
from tests.plumbing_170_support import new_workspace
from tests.test_process_dynamic_engine import _real_scenario


def _snapshot_with_n_source(workspace_id: str, duration_s: int, n_source: str) -> Snapshot:
    from app.modules.process_stack import draft
    from app.modules.process_stack.draft_models import SetUnitModel

    state, snapshot = _real_scenario(workspace_id, duration_s, cadence_s=300)
    original_model = snapshot.payload["units"][0]["model"]
    card = bio_models.create_card(
        workspace_id,
        f"stoichiometry test {n_source}",
        original_model["set"]["id"],
        original_model["card"]["factors"],
        original_model["card"]["mu_max"],
        n_source=n_source,
    )
    state = draft.patch(workspace_id, state["draft_id"], state["revision"], [
        SetUnitModel(
            op="set_unit_model",
            unit="pbr",
            model={"card_id": card["id"], "card_revision": card["revision"], "card_digest": card["digest"]},
        ),
    ])
    return dynamic_engine.prepare(workspace_id, state["draft_id"], "run")


def _carbon_run(snapshot: Snapshot, *, carbon_fraction: float = 0.50) -> Any:
    payload = dict(snapshot.payload)
    t_0, dic_0 = 298.15, 5.0
    alk_0 = carbonate.alkalinity_from_ph(dic_0, 8.0, t_0)
    payload["scenario"] = dict(
        payload["scenario"],
        carbon_mode="state",
        carbon_kla_h={"PBR": 0.0},
        biomass_carbon_fraction=carbon_fraction,
        co2_half_saturation_mol_m3=0.0,
        initial={"PBR": {"X": 0.2, "N": 0.5, "O2": 0.008, "dic": dic_0, "alkalinity": alk_0}},
    )
    payload["topology"] = dict(payload["topology"], flows={"feed": 0.0, "product": 0.0})
    return dynamic_engine.run(Snapshot(payload=payload, digest=snapshot.digest),
                              cancelled=lambda: False, progress=lambda _progress: None)


@pytest.mark.parametrize("n_source", ["NH3", "HNO3"])
def test_random_formula_vectors_close_element_balances_and_carbon_fraction(n_source: str) -> None:
    rng = random.Random(450)
    for _ in range(50):
        a = rng.uniform(0.2, 3.0)
        b = rng.uniform(0.1, 1.2)
        c = rng.uniform(0.01, 0.3)
        d = rng.uniform(0.0, 0.05)
        w_ash = rng.uniform(0.0, 0.3)
        vector = forms.per_biomass_stoichiometry(a, b, c, d, w_ash, n_source)
        balanced = vector.balanced_stoichiometry
        assert all(abs(residual) <= 1e-12 for residual in balanced["elemental_residuals_mol"].values())
        total_g = (
            12.011 + 1.008 * a + 15.999 * b + 14.007 * c + 30.974 * d
        ) / (1.0 - w_ash)
        assert vector.carbon_fraction == pytest.approx(12.011 / total_g, rel=1e-15)
        assert vector.carbon_mol == pytest.approx(vector.carbon_fraction / forms.MOLAR_MASS_KG_PER_MOL["C"])


def test_alkalinity_coefficient_uses_nitrogen_source_and_phosphate() -> None:
    total_g = (12.011 + 1.008 * 1.8 + 15.999 * 0.5 + 14.007 * 0.15 + 30.974 * 0.01) / 0.9
    nh3 = forms.per_biomass_stoichiometry(1.8, 0.5, 0.15, 0.01, 0.1, "NH3")
    hno3 = forms.per_biomass_stoichiometry(1.8, 0.5, 0.15, 0.01, 0.1, "HNO3")
    assert nh3.alkalinity_mol == pytest.approx((-0.15 + 0.01) / total_g * 1000.0, rel=1e-15)
    assert hno3.alkalinity_mol == pytest.approx((+0.15 + 0.01) / total_g * 1000.0, rel=1e-15)


@pytest.mark.parametrize(("n_source", "sign"), [("NH3", -1.0), ("HNO3", 1.0)])
def test_dynamic_alkalinity_tracks_card_stoichiometry(n_source: str, sign: float) -> None:
    workspace_id = new_workspace()
    snapshot = _snapshot_with_n_source(workspace_id, 7200, n_source)
    result = _carbon_run(snapshot)
    assert result.status == "succeeded", result.error

    item = snapshot.payload["units"][0]
    growth = pbr_unit.build_growth(item["params"], item["model"], (0.0, 0.0, 0.0), 0.0)
    assert growth.stoichiometry is not None
    biomass_change = float(result.series["PBR_X"][-1] - result.series["PBR_X"][0])
    assert biomass_change > 0.0
    alk_series = [
        carbonate.alkalinity_from_ph(float(dic), float(ph), 298.15)
        for dic, ph in zip(result.series["PBR_dic_mol_m3"], result.series["PBR_pH"], strict=True)
    ]
    expected_change = growth.stoichiometry.alkalinity_mol * biomass_change
    assert alk_series[-1] - alk_series[0] == pytest.approx(expected_change, rel=1e-6)
    assert sign * (alk_series[-1] - alk_series[0]) > 0.0


def test_dynamic_manifest_warns_only_when_scenario_carbon_fraction_differs() -> None:
    workspace_id = new_workspace()
    snapshot = _snapshot_with_n_source(workspace_id, 7200, "NH3")
    result = _carbon_run(snapshot)
    assert result.status == "succeeded", result.error

    evidence = result.manifest["carbon_stoichiometry"]
    card_fraction = evidence["card_biomass_carbon_fraction_by_unit"]["PBR"]
    assert evidence["scenario_biomass_carbon_fraction"] == 0.50
    assert card_fraction != pytest.approx(0.50, rel=0.01)
    mismatch = [item for item in result.manifest["findings"]
                if item["code"] == "PBR_BIOMASS_CARBON_FRACTION_MISMATCH"]
    assert len(mismatch) == 1
    assert mismatch[0]["severity"] == "warning"

    equal_result = _carbon_run(snapshot, carbon_fraction=card_fraction)
    assert equal_result.status == "succeeded", equal_result.error
    assert equal_result.manifest["carbon_stoichiometry"]["scenario_biomass_carbon_fraction"] == card_fraction
    assert not any(item["code"] == "PBR_BIOMASS_CARBON_FRACTION_MISMATCH"
                   for item in equal_result.manifest["findings"])


def test_growth_vector_preserves_steady_and_dynamic_nitrogen_oxygen_rates() -> None:
    vector = forms.per_biomass_stoichiometry(1.8, 0.5, 0.1, 0.01, 0.05, "NH3")
    rates = {
        "nitrogen": vector.balanced_stoichiometry["yields"]["N_consumed_kg_per_kg_total_dry"],
        "oxygen": vector.balanced_stoichiometry["yields"]["O2_produced_kg_per_kg_total_dry"],
    }
    growth = pbr_unit.Growth(
        mu_max_h=0.1, light_saturation=100.0, extinction=1.0, nitrogen_half_saturation=0.01,
        nitrogen_quota=rates["nitrogen"], oxygen_yield=rates["oxygen"],
        temperature_form="temperature.isothermal", temperature_parameters=(),
        loss_form="loss.first_order", loss_parameters=(0.0,), diameter=0.05,
        peak_par=0.0, photoperiod_h=12.0, diffuse_fraction=0.0,
        temperature_mean=298.15, temperature_amplitude=0.0, kla_h=0.0,
        oxygen_saturation=0.0, dilution_h=0.0, inlet=(0.0, 0.0, 0.0),
        stoichiometry=vector,
    )
    rate = 0.123
    assert pbr_unit.growth_stoichiometric_rates(growth, rate) == (
        rate, -rates["nitrogen"] * rate, rates["oxygen"] * rate,
    )
    assert vector.nitrogen_kg == rates["nitrogen"]
    assert vector.oxygen_kg == rates["oxygen"]


def test_rhs_files_do_not_duplicate_stoichiometric_coefficients_or_molar_masses() -> None:
    dynamic_source = inspect.getsource(dynamic_engine)
    pbr_source = inspect.getsource(pbr_unit)
    for source in (dynamic_source, pbr_source):
        assert "0.012011" not in source
        assert "0.0140067" not in source
        assert "nitrogen_quota * rx" not in source
        assert "oxygen_yield * rx" not in source
