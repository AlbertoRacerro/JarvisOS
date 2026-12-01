"""Tests for Spec 401 — LIMITING-FACTOR-MAP-1."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database
from app.main import app
from app.modules.bio_models import service as bio_models
from app.modules.bio_models import slab
from app.modules.environment import profiles
from app.modules.process_stack import (
    draft,
    dynamic_engine,
    dynamic_jobs,
    limiting_factors,
    pbr_unit,
)
from app.modules.process_stack.draft_models import SetScenario, SetUnitModel
from tests.plumbing_170_support import pbr_ops


def _pbr_unit_snapshot(
    tag: str = "PBR",
    *,
    temperature_form: str = "temperature.ctmi",
    temperature_params: dict[str, float] | None = None,
    k_i: float = 150.0,
    k_n: float = 0.005,
    k_x: float = 100.0,
    mu_max_h: float = 0.1,
    oxygen_saturation: float = 0.008,
    optics_t2: dict[str, Any] | None = None,
) -> dict[str, Any]:
    params_map: dict[str, float] = {
        "K_I": k_i,
        "K_j_0": k_n,
        "k_d": 0.003,
        "a": 1.8,
        "b": 0.5,
        "c": 0.1,
        "d": 0.01,
        "w_ash": 0.05,
        "k_X": k_x,
        "T_min": 278.15,
        "T_opt": 298.15,
        "T_max": 318.15,
    }
    if temperature_params:
        params_map.update(temperature_params)
    unit: dict[str, Any] = {
        "tag": tag,
        "unit": {"id": tag.lower(), "type": "PhotobioreactorT1", "tag": tag},
        "params": {
            "tube_inner_diameter": 0.05,
            "tube_length": 100.0,
            "tube_count": 10.0,
            "liquid_velocity": 0.5,
            "pump_efficiency": 0.6,
            "baffle_friction_multiplier": 1.5,
            "oxygen_kla": 20.0 / 3600.0,
            "oxygen_saturation": oxygen_saturation,
            "peak_par": 1500.0,
            "photoperiod": 12.0 * 3600.0,
            "diffuse_fraction": 0.2,
            "temperature_mean": 298.15,
            "temperature_amplitude": 0.0,
        },
        "model": {
            "mu_max_h": mu_max_h,
            "nitrogen_quota": 0.08,
            "oxygen_yield": 1.2,
            "card": {
                "id": "card-1",
                "revision": "1",
                "digest": "digest-1",
                "factors": {
                    "light": "light.monod",
                    "optics": "optics.slab_response_average",
                    "temperature": temperature_form,
                    "nutrients": ["nutrient.monod"],
                    "combination": "combine.liebig",
                    "loss": "loss.first_order",
                    "stoichiometry": "stoich.photoautotrophic",
                },
            },
            "set": {"digest": "set-digest-1"},
            "parameters": params_map,
        },
        "volume_m3": 1.0,
        "state": [0.5, 0.05, 0.008],
    }
    if optics_t2 is not None:
        unit["optics_t2"] = optics_t2
    return unit


def _holdup_tank_snapshot(tag: str = "TANK") -> dict[str, Any]:
    return {
        "tag": tag,
        "unit": {"id": tag.lower(), "type": "HoldupTank", "tag": tag},
        "params": {"temperature": 298.15, "oxygen_kla": 0.0, "oxygen_saturation": 0.008},
        "growth_template_params": _pbr_unit_snapshot()["params"],
        "model": _pbr_unit_snapshot()["model"],
        "volume_m3": 2.0,
        "state": [0.5, 0.05, 0.008],
    }


def _snapshot(
    units: list[dict[str, Any]],
    *,
    scenario: dict[str, Any] | None = None,
    start_epoch: float = 1_700_000_000.0,
    profile_times: list[float] | None = None,
) -> dict[str, Any]:
    return {
        "scenario_id": "scen-1",
        "start_epoch": start_epoch,
        "end_epoch": start_epoch + 86400.0,
        "snapshot_digest": "snap-digest-1",
        "scenario": {
            "thermal_mode": "prescribed",
            "carbon_mode": "off",
            "co2_half_saturation_mol_m3": 0.0,
            **(scenario or {}),
        },
        "units": units,
        "profiles": [
            {
                "times": profile_times or [start_epoch, start_epoch + 43200.0, start_epoch + 86400.0],
            }
        ],
    }


def test_light_limited_with_dark_steps_and_mu_eff_parity() -> None:
    """AC1: Low PAR / high biomass -> light dominant, night is dark, mu_eff matches Growth.rates_at within 1e-12."""
    unit = _pbr_unit_snapshot("PBR", k_i=300.0, k_x=200.0, mu_max_h=0.12)
    scenario = {
        "wall_transmittance": {"PBR": 0.9},
        "wall_fouling_rate_1_s": {"PBR": 1e-5},
        "wall_fouling_floor": {"PBR": 0.5},
    }
    snap = _snapshot([unit], scenario=scenario)

    t_s = np.array([0.0, 3600.0, 7200.0, 10800.0, 14400.0, 18000.0], dtype=np.float64)
    par = np.array([0.0, 0.0, 40.0, 50.0, 30.0, 0.0], dtype=np.float64)
    temp = np.full_like(t_s, 298.15)
    x = np.full_like(t_s, 3.0)
    n = np.full_like(t_s, 1.0)
    o2 = np.full_like(t_s, 0.008)

    series = {
        "t_s": t_s,
        "par": par,
        "temperature": temp,
        "PBR_temperature": temp,
        "PBR_X": x,
        "PBR_N": n,
        "PBR_O2": o2,
    }
    result = limiting_factors.analyse_run(snap, series, max_points=240)
    assert result["status"] == "ok"
    assert result["unit_count"] == 1
    assert result["dominant_factor"] == "light"

    u = result["units"][0]
    assert u["dominant_daytime_factor"] == "light"
    assert u["daytime_shares"]["light"] == pytest.approx(1.0)
    assert u["daytime_shares"]["none"] == pytest.approx(0.0)
    # Daytime samples are indices 2, 3, 4; trapezoidal weights:
    # t=0: 1800, t=3600: 3600, t=7200: 3600 (day), t=10800: 3600 (day), t=14400: 3600 (day), t=18000: 1800
    assert u["daytime_hours"] == pytest.approx(3.0)
    assert u["dark_hours"] == pytest.approx(2.0)
    assert u["total_hours"] == pytest.approx(5.0)

    dom = u["series"]["dominant"]
    assert dom[0] == "dark" and dom[1] == "dark" and dom[5] == "dark"
    assert dom[2] == "light" and dom[3] == "light" and dom[4] == "light"

    growth = dynamic_engine._growth_for_unit(unit)
    for idx, elapsed in enumerate(t_s):
        wall_factor = slab.wall_transmission_factor(float(elapsed), 0.9, 1e-5, 0.5)
        expected_mu, _ = growth.rates_at(float(par[idx]) * wall_factor, float(temp[idx]), float(x[idx]), float(n[idx]))
        assert abs(u["series"]["mu_eff"][idx] - expected_mu) <= 1e-12


def test_t2_optics_and_downsampling_preserve_endpoints_and_parity() -> None:
    """T2 optics handoff + wall fouling parity with Growth.rates_at and even downsampling."""
    start = 1_700_000_000.0
    times = [start + 1800.0 * i for i in range(21)]
    i0_eq = [0.0 if i < 4 or i > 16 else 80.0 for i in range(21)]
    diffuse_frac = [0.35 for _ in range(21)]
    unit = _pbr_unit_snapshot(
        "PBR",
        optics_t2={"intervals": {"i0_eq": i0_eq, "diffuse_fraction": diffuse_frac}},
    )
    snap = _snapshot([unit], start_epoch=start, profile_times=times)
    t_s = np.linspace(0.0, 36000.0, 100, dtype=np.float64)
    series = {
        "t_s": t_s,
        "par": np.zeros_like(t_s),
        "PBR_temperature": np.full_like(t_s, 298.15),
        "PBR_X": np.full_like(t_s, 1.5),
        "PBR_N": np.full_like(t_s, 0.5),
        "PBR_O2": np.full_like(t_s, 0.008),
    }

    full = limiting_factors.analyse_run(snap, series, max_points=200)
    sampled = limiting_factors.analyse_run(snap, series, max_points=15)

    assert len(sampled["units"][0]["series"]["t_s"]) <= 15
    assert sampled["units"][0]["series"]["t_s"][0] == pytest.approx(0.0)
    assert sampled["units"][0]["series"]["t_s"][-1] == pytest.approx(36000.0)

    growth = dynamic_engine._growth_for_unit(unit)
    snap_obj = dynamic_engine.Snapshot(snap, "snap-digest-1")
    for idx, elapsed in enumerate(full["units"][0]["series"]["t_s"]):
        opt_ix = dynamic_engine._optics_index(snap_obj, elapsed)
        expected_mu, _ = growth.rates_at(i0_eq[opt_ix], 298.15, 1.5, 0.5, diffuse_frac[opt_ix])
        assert abs(full["units"][0]["series"]["mu_eff"][idx] - expected_mu) <= 1e-12


def test_nitrogen_temperature_and_co2_limitation_regimes() -> None:
    """AC2: Nitrogen-limited, CTMI temperature-limited, and state CO2-limited regimes."""
    t_s = np.array([0.0, 3600.0, 7200.0], dtype=np.float64)
    par = np.full_like(t_s, 2500.0)

    # 1. Nitrogen limited (N << K_N)
    u_n = _pbr_unit_snapshot("PBR", k_i=50.0, k_n=0.05, k_x=10.0)
    res_n = limiting_factors.analyse_run(
        _snapshot([u_n]),
        {
            "t_s": t_s,
            "par": par,
            "PBR_temperature": np.full_like(t_s, 298.15),
            "PBR_X": np.full_like(t_s, 0.05),
            "PBR_N": np.full_like(t_s, 0.001),
            "PBR_O2": np.full_like(t_s, 0.008),
        },
    )
    assert res_n["units"][0]["dominant_daytime_factor"] == "nitrogen"

    # 2. CTMI temperature limited (near T_min=278.15 or T_max=318.15)
    u_t = _pbr_unit_snapshot("PBR", k_i=50.0, k_n=0.001, k_x=10.0)
    res_t = limiting_factors.analyse_run(
        _snapshot([u_t]),
        {
            "t_s": t_s,
            "par": par,
            "PBR_temperature": np.full_like(t_s, 280.0),
            "PBR_X": np.full_like(t_s, 0.05),
            "PBR_N": np.full_like(t_s, 0.5),
            "PBR_O2": np.full_like(t_s, 0.008),
        },
    )
    assert res_t["units"][0]["dominant_daytime_factor"] == "temperature"

    # 3. CO2 limited (carbon_mode="state", co2_aq << K_CO2)
    u_c = _pbr_unit_snapshot("PBR", k_i=50.0, k_n=0.001, k_x=10.0)
    res_c = limiting_factors.analyse_run(
        _snapshot([u_c], scenario={"carbon_mode": "state", "co2_half_saturation_mol_m3": 0.1}),
        {
            "t_s": t_s,
            "par": par,
            "PBR_temperature": np.full_like(t_s, 298.15),
            "PBR_X": np.full_like(t_s, 0.05),
            "PBR_N": np.full_like(t_s, 0.5),
            "PBR_O2": np.full_like(t_s, 0.008),
            "PBR_co2_aq_mol_m3": np.full_like(t_s, 0.002),
        },
    )
    assert res_c["units"][0]["factors"]["co2"]["status"] == "active"
    assert res_c["units"][0]["dominant_daytime_factor"] == "co2"

    # 4. Arrhenius > 1.0 above T_ref is clamped for ranking while raw values are preserved
    u_arr = _pbr_unit_snapshot(
        "PBR",
        temperature_form="temperature.arrhenius_ref",
        temperature_params={"T_ref": 293.15, "E_a": 40000.0},
        k_i=50.0,
        k_n=0.001,
        k_x=10.0,
    )
    res_arr = limiting_factors.analyse_run(
        _snapshot([u_arr], scenario={"thermal_mode": "state"}),
        {
            "t_s": t_s,
            "par": par,
            "PBR_T_K": np.full_like(t_s, 303.15),
            "PBR_X": np.full_like(t_s, 0.02),
            "PBR_N": np.full_like(t_s, 0.5),
            "PBR_O2": np.full_like(t_s, 0.008),
        },
    )
    assert res_arr["units"][0]["factors"]["temperature"]["daytime_mean"] > 1.0
    assert res_arr["units"][0]["dominant_daytime_factor"] == "none"


def test_carbon_off_o2_diagnostic_and_holdup_tank_skipped() -> None:
    """AC3 & AC4: carbon_mode='off' -> not_modeled, O2 supersaturation notice, HoldupTank skipped."""
    pbr = _pbr_unit_snapshot("PBR", oxygen_saturation=0.008)
    tank = _holdup_tank_snapshot("TANK")
    snap = _snapshot([pbr, tank], scenario={"carbon_mode": "off"})

    t_s = np.array([0.0, 3600.0, 7200.0], dtype=np.float64)
    base_series = {
        "t_s": t_s,
        "par": np.full_like(t_s, 1000.0),
        "PBR_temperature": np.full_like(t_s, 298.15),
        "PBR_X": np.full_like(t_s, 0.5),
        "PBR_N": np.full_like(t_s, 0.5),
        "TANK_X": np.full_like(t_s, 0.5),
        "TANK_N": np.full_like(t_s, 0.5),
        "TANK_O2": np.full_like(t_s, 0.008),
    }

    below = limiting_factors.analyse_run(snap, {**base_series, "PBR_O2": np.full_like(t_s, 0.015)})
    assert below["unit_count"] == 1
    assert below["skipped_units"] == [{"tag": "TANK", "unit_type": "HoldupTank", "reason": "dark_unit"}]
    u_below = below["units"][0]
    assert u_below["factors"]["co2"]["status"] == "not_modeled"
    assert u_below["factors"]["o2_inhibition"]["status"] == "not_modeled"
    assert u_below["o2_diagnostic"]["supersaturated"] is False
    assert all(val is None for val in u_below["series"]["f_co2"])

    above = limiting_factors.analyse_run(snap, {**base_series, "PBR_O2": np.full_like(t_s, 0.020)})
    u_above = above["units"][0]
    assert u_above["o2_diagnostic"]["supersaturated"] is True
    assert u_above["o2_diagnostic"]["max_saturation_ratio"] == pytest.approx(2.5)
    assert "O2 supersaturated" in u_above["headline"]


def test_real_dynamic_engine_run_parity_and_http_routes(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """AC1 + AC5: Real engine run parity and GET /runs/{job_id}/limiting-factors returns 200 / 409 / 404."""
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data_root"))
    initialize_database()

    with TestClient(app) as client:
        ws = client.post("/workspaces", json={"name": "lf", "slug": f"lf-{time.time_ns()}"})
        ws.raise_for_status()
        wid = ws.json()["id"]

        start_dt = datetime(2026, 1, 1, tzinfo=UTC)
        duration_s = 6 * 3600
        end_dt = start_dt + timedelta(seconds=duration_s)
        stamps = [start_dt + timedelta(seconds=3600 * i) for i in range(7)]
        profile = profiles.create_profile(
            wid,
            name="lf-profile",
            timestamps=[stamp.isoformat().replace("+00:00", "Z") for stamp in stamps],
            channels={"par": [0.0, 0.0, 60.0, 80.0, 60.0, 0.0, 0.0]},
            resolution_minutes=60,
            provenance={"kind": "deterministic_test"},
        )
        pset = bio_models.create_set(wid, "lf-params")
        for symbol, value, unit in (
            ("K_I", 200.0, "umol/(m**2*s)"),
            ("K_j_0", 0.001, "kg/m3"),
            ("k_d", 0.003, "1/hour"),
            ("a", 1.8, "1"),
            ("b", 0.5, "1"),
            ("c", 0.1, "1"),
            ("d", 0.01, "1"),
            ("w_ash", 0.05, "1"),
            ("k_X", 150.0, "m**2/kg"),
            ("T_min", 278.15, "K"),
            ("T_opt", 298.15, "K"),
            ("T_max", 318.15, "K"),
        ):
            pset = bio_models.edit_set_value(
                wid,
                pset["id"],
                symbol,
                {"value": value, "unit": unit, "expected_unit": unit},
                pset["revision"],
                pset["digest"],
            )
        card = bio_models.create_card(
            wid,
            "lf-card",
            pset["id"],
            {
                "light": "light.monod",
                "optics": "optics.slab_response_average",
                "temperature": "temperature.ctmi",
                "nutrients": ["nutrient.monod"],
                "combination": "combine.liebig",
                "loss": "loss.first_order",
                "stoichiometry": "stoich.photoautotrophic",
            },
            {"value": 0.08, "unit": "1/hour"},
        )
        draft_doc = draft.create_draft(wid, "lf-draft")
        draft_doc = draft.patch(wid, draft_doc["draft_id"], draft_doc["revision"], pbr_ops(model=False, flow_kg_s=0.001))
        draft_doc = draft.patch(
            wid,
            draft_doc["draft_id"],
            draft_doc["revision"],
            [
                SetUnitModel(
                    op="set_unit_model",
                    unit="pbr",
                    model={
                        "card_id": card["id"],
                        "card_revision": card["revision"],
                        "card_digest": card["digest"],
                    },
                ),
                SetScenario(
                    op="set_scenario",
                    id="run",
                    value={
                        "units": ["PBR"],
                        "profiles": [{"profile_id": profile["profile_id"], "digest": profile["digest"]}],
                        "start_utc": start_dt.isoformat().replace("+00:00", "Z"),
                        "end_utc": end_dt.isoformat().replace("+00:00", "Z"),
                        "output_cadence_s": 3600,
                        "rtol": 1e-10,
                        "atol": 1e-12,
                        "temperature_source": "unit_mean",
                        "initial": {"PBR": {"X": 1.0, "N": 0.5, "O2": 0.008}},
                    },
                ),
            ],
        )
        did = draft_doc["draft_id"]

        start_resp = client.post(f"/workspaces/{wid}/process/drafts/{did}/dynamic/runs", json={"scenario_id": "run"})
        assert start_resp.status_code == 202
        job_id = start_resp.json()["job_id"]

        for _ in range(400):
            st = client.get(f"/workspaces/{wid}/process/drafts/{did}/dynamic/runs/{job_id}").json()
            if st["status"] == "succeeded":
                break
            time.sleep(0.01)
        else:
            pytest.fail("Dynamic run did not succeed in time")

        resp = client.get(f"/workspaces/{wid}/process/drafts/{did}/dynamic/runs/{job_id}/limiting-factors")
        assert resp.status_code == 200
        body = resp.json()
        assert body["job_id"] == job_id
        assert body["draft_id"] == did
        assert body["scenario_id"] == "run"
        assert body["status"] == "ok"
        assert body["unit_count"] == 1
        assert body["dominant_factor"] == "light"
        assert str(tmp_path) not in json.dumps(body)

        # Verify parity against Growth.rates_at on the persisted input & series
        persisted_input = dynamic_jobs.read_input(wid, did, job_id)
        unit_obj = persisted_input["units"][0]
        growth = pbr_unit.build_growth(unit_obj["params"], unit_obj["model"], (0, 0, 0), 0)
        full_series = dynamic_jobs.read_full_channels(
            wid, did, job_id, ["par", "PBR_temperature", "PBR_X", "PBR_N", "PBR_O2"]
        )
        lf_unit = body["units"][0]
        for idx, t_val in enumerate(lf_unit["series"]["t_s"]):
            s_idx = int(np.argmin(np.abs(full_series["t_s"] - t_val)))
            expected_mu, _ = growth.rates_at(
                float(full_series["par"][s_idx]),
                float(full_series["PBR_temperature"][s_idx]),
                float(full_series["PBR_X"][s_idx]),
                float(full_series["PBR_N"][s_idx]),
            )
            assert abs(lf_unit["series"]["mu_eff"][idx] - expected_mu) <= 1e-12

        # 404 on unknown job / draft / workspace
        assert client.get(f"/workspaces/{wid}/process/drafts/{did}/dynamic/runs/unknown-job/limiting-factors").status_code == 404
        assert client.get(f"/workspaces/{wid}/process/drafts/unknown-draft/dynamic/runs/{job_id}/limiting-factors").status_code == 404
        assert client.get(f"/workspaces/unknown-ws/process/drafts/{did}/dynamic/runs/{job_id}/limiting-factors").status_code == 404

        # 409 on non-succeeded run
        job_dir = dynamic_jobs._job_dir(wid, job_id)
        job_rec = dynamic_jobs._read_json(job_dir / "job.json")
        job_rec["status"] = "failed"
        dynamic_jobs._atomic_json(job_dir / "job.json", job_rec)
        fail_resp = client.get(f"/workspaces/{wid}/process/drafts/{did}/dynamic/runs/{job_id}/limiting-factors")
        assert fail_resp.status_code == 409
        assert fail_resp.json()["detail"]["code"] == "RUN_NOT_SUCCEEDED"
