"""Spec 517 tests: honest periodic branch resolution and coexistence uncertainty for inhibitory light forms."""

from __future__ import annotations

import copy
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

from app.modules.bio_models import cylinder
from app.modules.bio_models import service as bio_models
from app.modules.engineering.evaluator_contracts import EvaluationRequest, NamedQuantity
from app.modules.process_stack import mixed_runtime, pbr_unit
from app.modules.process_stack.mixed_runtime import JarvisUnitContext, SegmentFailure
from app.modules.process_stack.pbr_adapter import PbrUnitT1Evaluator
from app.modules.process_stack.pbr_unit import (
    Growth,
    PbrFailure,
    _Clock,
    _full_rhs,
    _integrate,
    _schedule,
    certify,
    solve_periodic,
    thin_growth_rate,
)
from app.modules.workspace_actions import service as workspace_actions
from app.modules.workspace_actions.service import _pbr_brief_rows
from tests.plumbing_170_support import new_workspace, pbr_document


def _clock(seconds: float = 15.0) -> _Clock:
    return _Clock(time.monotonic() + seconds)


def _growth(**changes: object) -> Growth:
    values: dict[str, object] = dict(
        mu_max_h=0.08,
        light_saturation=150.0,
        extinction=50.0,
        nitrogen_half_saturation=0.005,
        nitrogen_quota=0.05,
        oxygen_yield=1.0,
        temperature_form="temperature.isothermal",
        temperature_parameters=(),
        loss_form="loss.first_order",
        loss_parameters=(0.002,),
        diameter=0.05,
        peak_par=2000.0,
        photoperiod_h=24.0,
        diffuse_fraction=0.2,
        temperature_mean=298.15,
        temperature_amplitude=0.0,
        kla_h=2.0,
        oxygen_saturation=0.008,
        dilution_h=0.015,
        inlet=(0.0, 0.2, 0.008),
        light_form="light.steele",
        light_parameters=(150.0,),
    )
    values.update(changes)
    return Growth(**values)  # type: ignore[arg-type]


def _forward_biomass(growth: Growth, x0: float, days: int) -> float:
    rhs = _full_rhs(growth)
    grids = _schedule(growth)
    clock = _clock(30.0)
    state = [x0, growth.z_in - growth.nitrogen_quota * x0, growth.oxygen_saturation, 0.0, 0.0, 0.0, 0.0, 0.0]
    for _ in range(days):
        samples = _integrate(rhs, state, grids, clock)
        state = list(samples[-1][:3]) + [0.0, 0.0, 0.0, 0.0, 0.0]
    return state[0]


def _card_and_unit(
    light_form: str,
    light_params: dict[str, tuple[float, str]],
    *,
    mu_max_h: float = 0.08,
    k_x: float = 50.0,
    k_d: float = 0.002,
    peak_par: float = 2000.0,
    photoperiod_s: float = 86400.0,
) -> tuple[str, dict, dict]:
    workspace_id = new_workspace()
    param_set = bio_models.create_set(workspace_id, f"Set {light_form}")
    all_params = {
        "K_j_0": (0.005, "kg/m3"),
        "k_d": (k_d, "1/hour"),
        "a": (1.8, "1"),
        "b": (0.5, "1"),
        "c": (0.1, "1"),
        "d": (0.01, "1"),
        "w_ash": (0.05, "1"),
        "k_X": (k_x, "m**2/kg"),
        **light_params,
    }
    for symbol, (val, unit) in all_params.items():
        param_set = bio_models.edit_set_value(
            workspace_id, param_set["id"], symbol,
            {"value": val, "unit": unit, "expected_unit": unit},
            param_set["revision"], param_set["digest"],
        )
    factors = {
        "light": light_form,
        "optics": "optics.slab_response_average",
        "temperature": "temperature.isothermal",
        "nutrients": ["nutrient.monod"],
        "combination": "combine.multiplicative",
        "loss": "loss.first_order",
        "stoichiometry": "stoich.photoautotrophic",
    }
    card = bio_models.create_card(workspace_id, f"Card {light_form}", param_set["id"], factors, {"value": mu_max_h, "unit": "1/hour"})
    unit = pbr_document(model=True)["objects"]["pbr"]
    unit["model"] = {"card_id": card["id"], "card_revision": card["revision"], "card_digest": card["digest"]}
    unit["params"]["peak_par"]["si"] = peak_par
    unit["params"]["photoperiod"]["si"] = photoperiod_s
    return workspace_id, card, unit


@pytest.mark.parametrize(
    ("light_form", "light_params", "dilution"),
    [
        ("light.haldane", (50.0, 50.0), 0.01),
        ("light.steele", (150.0,), 0.015),
        ("light.eilers_peeters_steady", (150.0, 0.1), 0.03),
    ],
)
def test_inhibitory_coexistence_resolves_highest_productive_branch(
    light_form: str, light_params: tuple[float, ...], dilution: float
) -> None:
    model = _growth(light_form=light_form, light_parameters=light_params, dilution_h=dilution)
    lambda_h = thin_growth_rate(model)
    assert lambda_h < dilution  # thin culture is photoinhibited below dilution

    sol = solve_periodic(model, _clock())
    assert sol.branch == "productive"
    assert sol.x_star > 0.0
    assert sol.inhibitory_self_shading is True
    assert sol.coexistence_with_washout is True

    orbit = certify(model, sol.x_star, _clock())
    assert all(abs(r) <= t for r, t in zip(orbit.residuals, orbit.tolerances, strict=True))

    # Independent forward integration: x_star is periodic, while very small inoculum decays to 0.
    after_one_day = _forward_biomass(model, sol.x_star, days=1)
    assert after_one_day == pytest.approx(sol.x_star, rel=1e-6)
    decayed = _forward_biomass(model, 1e-5, days=20)
    assert decayed < 1e-6


def test_true_inhibitory_washout_with_exclusion_bound() -> None:
    # Peak attainable growth is <= mu_max - k_d = 0.078 < dilution 0.12.
    model = _growth(light_form="light.steele", light_parameters=(150.0,), dilution_h=0.12)
    assert thin_growth_rate(model) < model.dilution_h
    sol = solve_periodic(model, _clock())
    assert sol.branch == "washout"
    assert sol.x_star == 0.0
    assert sol.inhibitory_self_shading is True
    assert sol.lambda_upper_h is not None and sol.lambda_upper_h < model.dilution_h


def test_expired_clock_preempts_inhibitory_exclusion_washout() -> None:
    model = _growth(inlet=(0.0, 0.0, 0.008), dilution_h=0.12)
    assert thin_growth_rate(model) < model.dilution_h
    assert solve_periodic(model, _clock()).branch == "washout"
    with pytest.raises(TimeoutError):
        solve_periodic(model, _Clock(time.monotonic() - 1.0))


def test_brief_requires_self_shading_and_bound_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    card = {"id": "card-1", "revision": "rev-1", "name": "Test card", "n_source": "NH3",
            "factors": {"light": "light.steele"}}
    monkeypatch.setattr(bio_models, "list_cards", lambda _workspace_id: [card])
    monkeypatch.setattr(workspace_actions, "_verification_summary", lambda _workspace_id, _card: "verified")
    unit = {"tag": "PBR-1", "model": {"card_id": "card-1", "card_revision": "rev-1"}}
    result = {
        "branch": "washout", "reported": {
            "hrt_d": {"value": 1.0, "units": "d"},
            "lambda_h": {"value": 0.005, "units": "1/h"},
            "dilution_h": {"value": 0.015, "units": "1/h"},
        }, "numerics": {},
    }

    def brief() -> str:
        return _pbr_brief_rows("test-workspace", [unit], {
            "status": "completed", "units": {"PBR-1": result},
        })[0]

    assert "legacy result" in brief()
    assert "peak attainable" not in brief()
    result["numerics"]["inhibitory_self_shading"] = False
    assert "no biomass self-shading feedback" in brief()
    assert "peak attainable" not in brief()
    result["numerics"]["inhibitory_self_shading"] = True
    assert "exclusion bound is unavailable" in brief()
    assert "peak attainable" not in brief()
    result["numerics"]["lambda_upper_h"] = {"value": 0.02, "units": "1/h"}
    assert "exclusion bound is unavailable" in brief()
    result["numerics"]["lambda_upper_h"]["value"] = 0.01
    assert "peak attainable self-shaded growth is below D" in brief()


def test_unresolved_narrow_lobe_without_exclusion_bound_never_returns_washout() -> None:
    # Peak attainable growth (~0.076) >= D (0.065), so exclusion bound does NOT hold,
    # while spatial averaging across the cylinder keeps <f_I> below (0.065+0.002)/0.08 = 0.8375.
    model = _growth(
        light_form="light.steele",
        light_parameters=(150.0,),
        mu_max_h=0.08,
        loss_parameters=(0.002,),
        dilution_h=0.065,
        diffuse_fraction=0.0,
        inlet=(0.0, 0.2, 0.008),
    )
    with pytest.raises(PbrFailure) as raised:
        solve_periodic(model, _clock())
    exc = raised.value
    assert exc.code == "PBR_BRANCH_UNRESOLVED"
    msg = str(exc)
    assert len(msg) <= 600
    first_sentence = msg.split(". ")[0]
    assert len(first_sentence) <= 160
    assert "kg/m³" in first_sentence
    assert "pts" in first_sentence and "res" in first_sentence
    assert "uncertain" in first_sentence.lower()
    assert "scan_interval_kg_m3" in exc.detail
    assert "termination_reason" in exc.detail


def test_optical_domain_enforced_in_darkness_and_before_optics_kernel() -> None:
    model = _growth(extinction=50.0, diameter=0.05)
    cap = cylinder.TAU_MAX / (model.extinction * model.diameter)

    # Darkness (par=0.0) must still enforce optical domain before early return!
    with patch("app.modules.bio_models.cylinder.response_average_tau") as mock_cyl:
        with pytest.raises(PbrFailure) as raised_tau:
            model.light(0.0, cap * 1.1)
        assert raised_tau.value.code == "PBR_OPTICS_OUT_OF_RANGE"
        mock_cyl.assert_not_called()

        with pytest.raises(PbrFailure) as raised_neg:
            model.light(0.0, -0.01)
        assert raised_neg.value.code == "PBR_NONPHYSICAL_STATE"
        mock_cyl.assert_not_called()

        with pytest.raises(PbrFailure) as raised_nan:
            model.light(0.0, float("nan"))
        assert raised_nan.value.code == "PBR_NONPHYSICAL_STATE"
        mock_cyl.assert_not_called()

    # Intermediate ODE RHS evaluations in darkness (photoperiod_h=0.0) must also enforce optical domain.
    dark_model = _growth(photoperiod_h=0.0, peak_par=2000.0)
    with pytest.raises(PbrFailure) as raised_rhs:
        dark_model.rates_at(0.0, 298.15, cap * 1.1, 0.05)
    assert raised_rhs.value.code == "PBR_OPTICS_OUT_OF_RANGE"


def test_failed_trial_splits_interval_and_does_not_infer_sign_or_washout() -> None:
    model = _growth(light_form="light.steele", light_parameters=(150.0,), dilution_h=0.015)
    orig_map_call = pbr_unit._Map.__call__

    # Fail one interior trial in the scan; solver must split around it and still resolve or report unresolved,
    # never spanning a bracket across the failed trial.
    call_count = 0

    def flaky_map(self: pbr_unit._Map, x0: float) -> float:
        nonlocal call_count
        call_count += 1
        if call_count == 10:
            raise PbrFailure("PBR_PERIODIC_STEADY_FAILED", "synthetic interior trial failure")
        return orig_map_call(self, x0)

    with patch.object(pbr_unit._Map, "__call__", flaky_map):
        sol = solve_periodic(model, _clock())
        assert sol.branch == "productive"
        assert sol.failed_scan_trials >= 1

    # If all trials fail with nonphysical state, never return washout.
    def always_fail(self: pbr_unit._Map, x0: float) -> float:
        raise PbrFailure("PBR_NONPHYSICAL_STATE", "synthetic failure")

    with patch.object(pbr_unit._Map, "__call__", always_fail):
        with pytest.raises(PbrFailure) as raised:
            solve_periodic(model, _clock())
        assert raised.value.code == "PBR_BRANCH_UNRESOLVED"


def test_clock_timeout_remains_timeout_error_and_maps_to_jarvis_unit_timeout() -> None:
    model = _growth()
    expired = _Clock(time.monotonic() - 1.0)
    with pytest.raises(TimeoutError):
        solve_periodic(model, expired)

    workspace_id, _card, unit = _card_and_unit("light.steele", {"I_opt": (150.0, "umol/(m**2*s)")})
    inlet = {
        "temperature_K": 298.15, "pressure_Pa": 101325.0, "mass_flow_kg_s": 0.05,
        "mass_fractions": {"Water": 1.0}, "vapor_fraction": 0.0,
        "culture": {"biomass": 0.0, "nitrogen": 0.2, "oxygen": 0.008},
    }
    ctx = JarvisUnitContext(1000.0, time.monotonic() - 1.0, {}, False, workspace_id)
    with pytest.raises(SegmentFailure) as raised:
        mixed_runtime._call_evaluator(unit, inlet, ctx)
    assert raised.value.detail["code"] == "JARVIS_UNIT_TIMEOUT"


def test_nonzero_inlet_multi_sign_change_selects_highest_branch() -> None:
    # X_in > 0 with photoinhibition at low X and self-shading at high X creates (+ -> - -> + -> -).
    model = _growth(
        light_form="light.steele",
        light_parameters=(150.0,),
        dilution_h=0.015,
        inlet=(1e-4, 0.2, 0.008),
    )
    sol = solve_periodic(model, _clock())
    assert sol.branch == "productive"
    assert sol.x_star > 0.5  # highest self-shaded branch, NOT the low photoinhibited branch near 1e-4
    assert len(sol.alternative_branches) >= 1
    orbit = certify(model, sol.x_star, _clock())
    assert all(abs(r) <= t for r, t in zip(orbit.residuals, orbit.tolerances, strict=True))


def test_regression_parity_monotone_no_feedback_nitrogen_only_and_tie() -> None:
    # Monotone light.monod and light.hill with Lambda < D -> washout
    for form, params in [("light.monod", (150.0,)), ("light.hill", (150.0, 2.0))]:
        m = _growth(light_form=form, light_parameters=params, peak_par=50.0, dilution_h=0.05)
        assert thin_growth_rate(m) < m.dilution_h
        sol = solve_periodic(m, _clock())
        assert sol.branch == "washout" and sol.inhibitory_self_shading is False

    # No feedback (q=0, k_X=0) with x_in > 0 and Lambda < D -> linear fixed point
    nf = _growth(light_form="light.steele", light_parameters=(150.0,), nitrogen_quota=0.0,
                 extinction=0.0, dilution_h=0.05, inlet=(0.01, 0.2, 0.008))
    sol_nf = solve_periodic(nf, _clock())
    assert sol_nf.branch == "productive" and sol_nf.map_evaluations == 2

    # Nitrogen-only feedback (q > 0, k_X = 0) with inhibitory light and Lambda < D -> washout
    n_only = _growth(light_form="light.steele", light_parameters=(150.0,), extinction=0.0,
                     dilution_h=0.05, inlet=(0.0, 0.2, 0.008))
    assert thin_growth_rate(n_only) < n_only.dilution_h
    sol_no = solve_periodic(n_only, _clock())
    assert sol_no.branch == "washout" and sol_no.inhibitory_self_shading is False

    # Thin-culture tie guard
    base = _growth()
    lam = thin_growth_rate(base)
    tied = _growth(dilution_h=lam)
    with pytest.raises(PbrFailure) as raised_tie:
        solve_periodic(tied, _clock())
    assert raised_tie.value.code == "PBR_BRANCH_UNRESOLVED"
    assert "numerically tied" in str(raised_tie.value)


def test_evaluate_pbr_adapter_and_brief_reporting() -> None:
    workspace_id, card, unit = _card_and_unit("light.steele", {"I_opt": (150.0, "umol/(m**2*s)")})
    volume = (unit["params"]["tube_count"]["si"] * 3.141592653589793
              * unit["params"]["tube_inner_diameter"]["si"] ** 2
              * unit["params"]["tube_length"]["si"] / 4.0)
    # Choose mass_flow so dilution_h = 0.015 1/h
    mass_flow = 0.015 / 3600.0 * volume * 1000.0
    inlet = {
        "temperature_K": 298.15, "pressure_Pa": 101325.0, "mass_flow_kg_s": mass_flow,
        "mass_fractions": {"Water": 1.0}, "vapor_fraction": 0.0,
        "culture": {"biomass": 0.0, "nitrogen": 0.2 / 1000.0, "oxygen": 0.008 / 1000.0},
    }
    ctx = JarvisUnitContext(1000.0, time.monotonic() + 30.0, {}, False, workspace_id)
    evaluation = pbr_unit.evaluate_pbr(unit, inlet, ctx)
    res = evaluation.result
    assert res["branch"] == "productive"
    assert res["numerics"]["inhibitory_self_shading"] is True
    assert res["numerics"]["coexistence_with_washout"] is True
    assert "scan_interval" in res["numerics"]
    assert any(f["code"] == "PBR_BRANCH_COEXISTENCE" for f in res["findings"])
    assert any("Photoinhibitory self-shading" in c for c in res["caveats"])

    # Brief row on successful coexistence run
    brief = _pbr_brief_rows(workspace_id, [unit], {"status": "completed", "units": {unit["tag"]: res}})[0]
    assert "coexists with washout" in brief

    # Unresolved failure propagation through PbrUnitT1Evaluator and _pbr_brief_rows
    unresolved_flow = 0.065 / 3600.0 * volume * 1000.0
    unit_unresolved = copy.deepcopy(unit)
    unit_unresolved["params"]["diffuse_fraction"]["si"] = 0.0
    inlet_unresolved = copy.deepcopy(inlet)
    inlet_unresolved["mass_flow_kg_s"] = unresolved_flow
    inlet_unresolved["culture"]["nitrogen"] = 0.2 / 1000.0
    with pytest.raises(PbrFailure) as raised:
        pbr_unit.evaluate_pbr(unit_unresolved, inlet_unresolved, ctx)
    assert raised.value.code == "PBR_BRANCH_UNRESOLVED"

    # Adapter EvaluationRefusal
    now = datetime.now(UTC)
    req = EvaluationRequest(
        request_ref={"authority_owner": "test", "object_type": "evaluation_request",
                     "object_id": "req-1", "workspace_id": workspace_id, "revision": "1"},
        evaluator_id=pbr_unit.EVALUATOR_ID,
        subject_ref={"authority_owner": "test", "object_type": "dynamic_model",
                     "object_id": "m-1", "workspace_id": workspace_id, "revision": "1"},
        backend_options={"card_id": card["id"], "card_revision": card["revision"], "card_digest": card["digest"]},
        inputs=[
            NamedQuantity(name=k, value={"value": float(v["si"]), "unit": "1"})
            if k in {"tube_count", "baffle_friction_multiplier", "diffuse_fraction"}
            else NamedQuantity(name=k, value={"value": float(v["si"]), "unit": u})
            for k, u in {
                "tube_inner_diameter": "m", "tube_length": "m", "tube_count": "1", "liquid_velocity": "m/s",
                "pump_efficiency": "percent", "baffle_friction_multiplier": "1", "oxygen_kla": "1/s",
                "oxygen_saturation": "kg/m3", "peak_par": "umol/(m**2*s)", "photoperiod": "s",
                "diffuse_fraction": "1", "temperature_mean": "K", "temperature_amplitude": "K",
            }.items()
            for v in [unit_unresolved["params"][k]]
        ] + [
            NamedQuantity(name="mass_flow", value={"value": unresolved_flow, "unit": "kg/s"}),
            NamedQuantity(name="inlet_density", value={"value": 1000.0, "unit": "kg/m3"}),
            NamedQuantity(name="inlet_temperature", value={"value": 298.15, "unit": "K"}),
            NamedQuantity(name="biomass_in", value={"value": 0.0, "unit": "kg/m3"}),
            NamedQuantity(name="nitrogen_in", value={"value": 0.2, "unit": "kg/m3"}),
            NamedQuantity(name="oxygen_in", value={"value": 0.008, "unit": "kg/m3"}),
        ],
        requested_at=now,
        deadline_at=now + timedelta(seconds=30),
    )
    eval_res = PbrUnitT1Evaluator().evaluate(req)
    assert eval_res.status == "refused"
    assert eval_res.failure.backend_code == "PBR_BRANCH_UNRESOLVED"
    assert "Scan [" in eval_res.failure.message

    # Brief row on unresolved failure
    failed_brief = _pbr_brief_rows(workspace_id, [unit], {
        "status": "segment_failed",
        "units": {},
        "mixed_solve": {
            "failed_segment": unit["tag"],
            "failed_units": [],
            "errors": {"code": raised.value.code, "message": str(raised.value)},
        },
    })[0]
    assert "PBR_BRANCH_UNRESOLVED" in failed_brief
    assert "Scan [" in failed_brief
    assert "uncertain" in failed_brief


def test_zero_feed_nitrogen_provable_washout_runs_exclusion_before_resolution_guard() -> None:
    """Zero/tiny feed nitrogen with peak growth < D must certify washout instead of failing."""
    g = _growth(
        light_form="light.steele",
        light_parameters=(120.0,),
        extinction=50.0,
        nitrogen_quota=0.05,
        dilution_h=0.015,
        inlet=(0.0, 0.0, 0.008),
    )
    sol = pbr_unit.solve_periodic(g, _Clock(time.monotonic() + 30.0))
    assert sol.branch == "washout"
    assert sol.x_star == 0.0
    assert sol.lambda_upper_h is not None and sol.lambda_upper_h < g.dilution_h


def test_grid_point_on_root_does_not_report_duplicate_alternative_branch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When a scan grid point lands directly on a single root, no fake lower alternative is reported."""
    g = _growth(
        light_form="light.steele",
        light_parameters=(120.0,),
        extinction=50.0,
        nitrogen_quota=0.05,
        dilution_h=0.005,
        inlet=(0.0, 0.2, 0.008),
    )
    baseline = pbr_unit.solve_periodic(g, _Clock(time.monotonic() + 30.0))
    assert baseline.branch == "productive"
    x_star = baseline.x_star

    orig_grid = pbr_unit._inhibitory_scan_grid

    def grid_hitting_root(x_in: float, x_low: float, x_domain_max: float) -> list[float]:
        pts = orig_grid(x_in, x_low, x_domain_max)
        pts.append(x_star)
        pts.sort()
        return pts

    monkeypatch.setattr(pbr_unit, "_inhibitory_scan_grid", grid_hitting_root)
    sol = pbr_unit.solve_periodic(g, _Clock(time.monotonic() + 30.0))
    assert sol.branch == "productive"
    assert abs(sol.x_star - x_star) <= 1e-5
    assert sol.alternative_branches == ()


def test_unstable_washout_with_multi_crossing_map_does_not_report_coexistence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A (+ -> - -> + -> -) map with Λ > D has unstable washout, so coexistence_with_washout is False."""
    g = _growth(
        light_form="light.steele",
        light_parameters=(150.0,),
        extinction=50.0,
        nitrogen_quota=0.05,
        dilution_h=0.005,
        inlet=(0.0, 0.2, 0.008),
    )
    assert thin_growth_rate(g) > g.dilution_h

    # Piecewise-linear map with sign pattern (+ -> - -> + -> -) over [X_res, 4.0]:
    # roots at 0.1 (stable), 0.5 (unstable), 2.0 (stable).
    def synthetic_map(self: pbr_unit._Map, x0: float) -> float:
        value = -(x0 - 0.1) * (x0 - 0.5) * (x0 - 2.0)
        self.points.append((x0, value))
        return value

    monkeypatch.setattr(pbr_unit._Map, "__call__", synthetic_map)
    sol = solve_periodic(g, _clock())
    assert sol.branch == "productive"
    assert sol.x_star == pytest.approx(2.0, abs=1e-4)
    assert sol.unstable_threshold_bracket is not None
    assert len(sol.alternative_branches) == 1
    assert sol.coexistence_with_washout is False


def test_coarse_to_exact_near_zero_grid_point_bridges_to_negative_neighbor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When fast(x_b) is within tol and exact(x_b) > tol, bracket spans [x_a, x_c] and resolves the root."""
    g = _growth(
        light_form="light.steele",
        light_parameters=(150.0,),
        extinction=50.0,
        nitrogen_quota=0.05,
        dilution_h=0.015,
        inlet=(0.0, 0.2, 0.008),
    )
    x_fast_root = 1.0
    x_exact_root = 1.0 + 1e-6

    monkeypatch.setattr(
        pbr_unit,
        "_inhibitory_scan_grid",
        lambda _x_in, _x_low, _x_max: [0.5, x_fast_root, 1.5],
    )

    def shifted_map(self: pbr_unit._Map, x0: float) -> float:
        value = (x_fast_root if self.fast else x_exact_root) - x0
        self.points.append((x0, value))
        return value

    monkeypatch.setattr(pbr_unit._Map, "__call__", shifted_map)
    sol = solve_periodic(g, _clock())
    assert sol.branch == "productive"
    assert sol.x_star == pytest.approx(x_exact_root, abs=1e-9)
    assert sol.alternative_branches == ()


def test_coarse_to_exact_leading_near_zero_grid_point_refines_against_negative_neighbor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When not prev_positive, |fast(x_a)| <= tol, and fast(x_b) < -tol, exact refinement brackets [x_a, x_b]."""
    g = _growth(
        light_form="light.steele",
        light_parameters=(150.0,),
        extinction=50.0,
        nitrogen_quota=0.05,
        dilution_h=0.015,
        inlet=(0.0, 0.2, 0.008),
    )
    x_fast_root = 1.0
    x_exact_root = 1.0 + 1e-6

    monkeypatch.setattr(
        pbr_unit,
        "_inhibitory_scan_grid",
        lambda _x_in, _x_low, _x_max: [x_fast_root, 1.5],
    )

    def shifted_map(self: pbr_unit._Map, x0: float) -> float:
        value = (x_fast_root if self.fast else x_exact_root) - x0
        self.points.append((x0, value))
        return value

    monkeypatch.setattr(pbr_unit._Map, "__call__", shifted_map)
    sol = solve_periodic(g, _clock())
    assert sol.branch == "productive"
    assert sol.x_star == pytest.approx(x_exact_root, abs=1e-9)


def test_coarse_to_exact_accepts_exact_root_at_left_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When fast(x_a) > tol, fast(x_b) <= tol, and |exact(x_a)| <= tol, x_a is returned instead of dropped."""
    g = _growth(
        light_form="light.steele",
        light_parameters=(150.0,),
        extinction=50.0,
        nitrogen_quota=0.05,
        dilution_h=0.015,
        inlet=(0.0, 0.2, 0.008),
    )
    x_a, x_b = 1.0, 1.5
    x_fast_root = 1.25

    monkeypatch.setattr(
        pbr_unit,
        "_inhibitory_scan_grid",
        lambda _x_in, _x_low, _x_max: [x_a, x_b],
    )

    def left_endpoint_map(self: pbr_unit._Map, x0: float) -> float:
        value = (x_fast_root if self.fast else x_a) - x0
        self.points.append((x0, value))
        return value

    monkeypatch.setattr(pbr_unit._Map, "__call__", left_endpoint_map)
    sol = solve_periodic(g, _clock())
    assert sol.branch == "productive"
    assert sol.x_star == x_a
    assert abs(sol.root_residual) <= pbr_unit._residual_tolerance(x_a)


def test_refinement_pbr_failure_code_is_recorded_in_unresolved_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A PbrFailure during exact refinement is recorded in failed_codes and affects termination_reason."""
    g = _growth(
        light_form="light.steele",
        light_parameters=(150.0,),
        extinction=50.0,
        nitrogen_quota=0.05,
        dilution_h=0.015,
        inlet=(0.0, 0.2, 0.008),
    )
    monkeypatch.setattr(
        pbr_unit,
        "_inhibitory_scan_grid",
        lambda _x_in, _x_low, _x_max: [0.5, 1.5],
    )

    def fail_on_refine(self: pbr_unit._Map, x0: float) -> float:
        if not self.fast:
            raise PbrFailure("PBR_PERIODIC_STEADY_FAILED", "synthetic refinement failure")
        value = 1.0 - x0
        self.points.append((x0, value))
        return value

    monkeypatch.setattr(pbr_unit._Map, "__call__", fail_on_refine)
    with pytest.raises(PbrFailure) as raised:
        solve_periodic(g, _clock())
    exc = raised.value
    assert exc.code == "PBR_BRANCH_UNRESOLVED"
    assert exc.detail["failed_scan_trials"] == 1
    assert exc.detail["failed_codes"] == ["PBR_PERIODIC_STEADY_FAILED"]
    assert exc.detail["termination_reason"] == "scan truncated by failed trials"


@pytest.mark.parametrize("x_exact_root", [1.25, 1.75])
def test_consecutive_near_zero_points_bridge_without_spurious_alternative(
    monkeypatch: pytest.MonkeyPatch,
    x_exact_root: float,
) -> None:
    """Two consecutive near-zero points (+ -> 0 -> 0 -> -) bridge to one bracket covering the full run."""
    g = _growth(
        light_form="light.steele",
        light_parameters=(150.0,),
        extinction=50.0,
        nitrogen_quota=0.05,
        dilution_h=0.015,
        inlet=(0.0, 0.2, 0.008),
    )
    fast_values = {0.5: 0.1, 1.0: 0.0, 1.5: 0.0, 2.0: -0.1}
    monkeypatch.setattr(
        pbr_unit,
        "_inhibitory_scan_grid",
        lambda _x_in, _x_low, _x_max: [0.5, 1.0, 1.5, 2.0],
    )

    def flat_map(self: pbr_unit._Map, x0: float) -> float:
        value = fast_values[x0] if self.fast else x_exact_root - x0
        self.points.append((x0, value))
        return value

    monkeypatch.setattr(pbr_unit._Map, "__call__", flat_map)
    sol = solve_periodic(g, _clock())
    assert sol.branch == "productive"
    assert sol.x_star == pytest.approx(x_exact_root, abs=1e-9)
    assert sol.alternative_branches == ()


def test_leading_consecutive_near_zero_points_bridge_to_negative_neighbor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Leading consecutive near-zero points (0 -> 0 -> -) bridge into a single bracket."""
    g = _growth(
        light_form="light.steele",
        light_parameters=(150.0,),
        extinction=50.0,
        nitrogen_quota=0.05,
        dilution_h=0.015,
        inlet=(0.0, 0.2, 0.008),
    )
    fast_values = {0.5: 0.0, 1.0: 0.0, 1.5: -0.1}
    monkeypatch.setattr(
        pbr_unit,
        "_inhibitory_scan_grid",
        lambda _x_in, _x_low, _x_max: [0.5, 1.0, 1.5],
    )

    def flat_map(self: pbr_unit._Map, x0: float) -> float:
        value = fast_values[x0] if self.fast else 1.25 - x0
        self.points.append((x0, value))
        return value

    monkeypatch.setattr(pbr_unit._Map, "__call__", flat_map)
    sol = solve_periodic(g, _clock())
    assert sol.branch == "productive"
    assert sol.x_star == pytest.approx(1.25, abs=1e-9)
    assert sol.alternative_branches == ()


@pytest.mark.parametrize(
    ("grid", "fast_values", "exact_values", "failed_x", "fail_exact_only"),
    [
        ([0.5, 1.0], {0.5: 0.1, 1.0: 0.0}, {1.0: 0.0}, None, False),
        ([0.5, 1.0, 1.5], {0.5: 0.1, 1.0: 0.0, 1.5: 0.1}, {1.0: 0.0}, None, False),
        ([0.5, 1.0], {0.5: 0.0, 1.0: -0.1}, {0.5: 0.0}, None, False),
        ([0.5, 1.0, 1.5], {0.5: 0.1, 1.0: 0.0, 1.5: -0.1}, {}, 1.0, False),
        ([0.5, 1.0, 1.5], {0.5: 0.1, 1.0: 0.0, 1.5: -0.1}, {}, 1.0, True),
        ([0.5, 1.0], {0.5: 0.1, 1.0: -0.1}, {0.5: 0.0, 1.0: 0.05}, None, False),
        ([0.5, 1.0], {0.5: 0.1, 1.0: -0.1}, {0.5: -0.05, 1.0: 0.0}, None, False),
        ([0.5, 1.0], {0.5: 0.1, 1.0: -0.1}, {0.5: 0.0, 1.0: 0.0}, None, False),
    ],
)
def test_near_zero_or_failed_trial_cannot_certify_stable_crossing(
    monkeypatch: pytest.MonkeyPatch,
    grid: list[float],
    fast_values: dict[float, float],
    exact_values: dict[float, float],
    failed_x: float | None,
    fail_exact_only: bool,
) -> None:
    """A scan needs resolved positive and negative samples in one valid segment."""
    g = _growth()
    monkeypatch.setattr(pbr_unit, "_inhibitory_scan_grid", lambda *_args: grid)

    def synthetic_map(self: pbr_unit._Map, x0: float) -> float:
        if x0 == failed_x and (not fail_exact_only or not self.fast):
            raise PbrFailure("PBR_PERIODIC_STEADY_FAILED", "synthetic gap")
        value = fast_values[x0] if self.fast else exact_values.get(x0, fast_values[x0])
        self.points.append((x0, value))
        return value

    monkeypatch.setattr(pbr_unit._Map, "__call__", synthetic_map)
    with pytest.raises(PbrFailure) as raised:
        solve_periodic(g, _clock())
    assert raised.value.code == "PBR_BRANCH_UNRESOLVED"
    assert raised.value.detail["scan_interval_kg_m3"] == [grid[0], grid[-1]]
    assert raised.value.detail["domain_limit"] == "nitrogen_cap"
    assert raised.value.detail["failed_scan_trials"] == (1 if failed_x is not None else 0)


@pytest.mark.parametrize("fast_values", [
    {0.5: 0.25, 1.0: 0.0},
    {0.5: 0.25, 1.0: 0.0, 1.5: 0.25},
])
def test_exact_negative_near_zero_sample_resolves_real_stable_crossing(
    monkeypatch: pytest.MonkeyPatch, fast_values: dict[float, float],
) -> None:
    """Exact evaluation can expose the negative side hidden by fast-map tolerance."""
    g = _growth()
    grid = list(fast_values)
    monkeypatch.setattr(pbr_unit, "_inhibitory_scan_grid", lambda *_args: grid)

    def synthetic_map(self: pbr_unit._Map, x0: float) -> float:
        value = fast_values[x0] if self.fast else (0.75 - x0 if len(grid) == 2 else (x0 - 0.75) * (x0 - 1.25))
        self.points.append((x0, value))
        return value

    monkeypatch.setattr(pbr_unit._Map, "__call__", synthetic_map)
    sol = solve_periodic(g, _clock())
    assert sol.branch == "productive"
    assert sol.x_star == pytest.approx(0.75, abs=1e-6)
    assert sol.alternative_branches == ()
    assert sol.scan_interval == (grid[0], grid[-1])
    assert sol.domain_limit == "nitrogen_cap"
