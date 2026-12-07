"""Named dynamic state layout and legacy vector order (spec 452)."""

import pytest

from app.modules.process_stack.dynamic_state_layout import CULTURE_FIELDS, StateLayout


@pytest.mark.parametrize("count", [1, 4])
@pytest.mark.parametrize("thermal_mode", ["prescribed", "state"])
@pytest.mark.parametrize("carbon_mode", ["off", "state"])
def test_legacy_positions_and_inert_declaration(count, thermal_mode, carbon_mode):
    layout = StateLayout(count, thermal_mode, carbon_mode)
    tail = "T" if thermal_mode == "state" else "harvest_X"
    for i in range(count):
        for offset, name in enumerate((*CULTURE_FIELDS, "growth_X", "growth_N", "oxygen_transfer", tail)):
            assert layout.unit(i, name) == 7 * i + offset
        if carbon_mode == "state":
            assert layout.unit(i, "dic") == 7 * count + 4 + 2 * i
            assert layout.unit(i, "alkalinity") == 7 * count + 5 + 2 * i
    assert layout.boundary_culture() == tuple(7 * count + j for j in range(3))
    assert layout.boundary("harvest_X") == 7 * count + 3
    assert layout.length == 7 * count + 4 + (2 * count if carbon_mode == "state" else 0)
    assert len(set(layout.names)) == layout.length

    extended = StateLayout(count, thermal_mode, carbon_mode, (*CULTURE_FIELDS, "inert"))
    for i in range(count):
        assert extended.unit(i, "inert") == 8 * i + 3
        assert extended.unit(i, "inert") not in extended.culture(i)[:3]
    assert extended.boundary_culture() == tuple(8 * count + j for j in range(4))
    assert extended.length == layout.length + count + 1
    assert len(set(extended.names)) == extended.length


def test_legacy_one_and_four_unit_trajectory_and_balances(monkeypatch):
    """Reference values were produced by dc189fd2 before the layout refactor."""
    import copy

    import numpy as np

    from app.modules.process_stack import dynamic_engine
    from tests.test_process_dynamic_engine import _minimal_snapshot

    class Growth:
        nitrogen_quota = 0.05
        oxygen_yield = 1.2
        kla_h = 0.5
        oxygen_saturation = 0.02
        extinction = 0.0
        diameter = 0.05

        def rates_at(self, *_args):
            return 0.02, 0.003

    monkeypatch.setattr(dynamic_engine.pbr_unit, "build_growth", lambda *_args: Growth())
    monkeypatch.setattr(dynamic_engine, "_profile_par", lambda *_args: 100.0)
    monkeypatch.setattr(dynamic_engine, "_profile_temperature", lambda *_args: 298.15)
    # X, N, O2 at t = 0, 60, 120 s. Each tuple is a legacy result channel.
    legacy = {
        1: (
            (1.0, 1.000283373476042, 1.0005668272527182),
            (0.2, 0.19998583132619793, 0.199971658637364),
            (0.01, 0.01042162238204052, 0.0108398417911817),
        ),
        4: (
            (1.0, 1.0002833734760364, 1.0005668272526878),
            (0.2, 0.19998583132619818, 0.19997165863736563),
            (0.01, 0.010421622380021485, 0.010839841796391855),
            (1.1, 1.10031171082364, 1.1006235099779573),
            (0.2, 0.19998441445881796, 0.19996882450110215),
            (0.01, 0.01045548591049294, 0.010907297429578966),
            (1.2, 1.2003400481712432, 1.2006801927032245),
            (0.2, 0.19998299759143787, 0.19996599036483872),
            (0.01, 0.010489349440964389, 0.010974753062766067),
            (1.3, 1.300368385518847, 1.3007368754284931),
            (0.2, 0.19998158072405767, 0.19996315622857538),
            (0.01, 0.010523212971435835, 0.011042208695953161),
        ),
    }
    for count, expected in legacy.items():
        payload = copy.deepcopy(_minimal_snapshot().payload)
        payload["units"] = [dict(copy.deepcopy(payload["units"][0]), tag=f"PBR{i + 1}",
                                 unit={"id": f"p{i + 1}"}, state=[1.0 + i * 0.1, 0.2, 0.01])
                            for i in range(count)]
        payload["topology"] = {"units": [], "streams": [], "flows": {}, "feeds": {}}
        result = dynamic_engine.run(dynamic_engine.Snapshot(payload, "proof"),
                                    cancelled=lambda: False, progress=lambda _value: None)
        assert result.status == "succeeded", result.error
        for i in range(count):
            for field, values in zip(CULTURE_FIELDS, expected[3 * i:3 * i + 3], strict=True):
                np.testing.assert_allclose(result.series[f"PBR{i + 1}_{field}"], values,
                                           rtol=payload["scenario"]["rtol"], atol=payload["scenario"]["atol"])
        assert set(result.series) == {"t_s", "par", "temperature", "harvest_X_kg", *(
            f"PBR{i + 1}_{suffix}" for i in range(count)
            for suffix in (*CULTURE_FIELDS, "temperature", "harvest_X_kg", "pass_rate_1_s"))}
        # Legacy aggregate residuals were 0 or roundoff at 2.3e-16 kg; the refactor must not worsen them.
        for balance in result.manifest["balances"]["aggregate"].values():
            assert balance["residual_abs_kg"] <= 2.3e-16
