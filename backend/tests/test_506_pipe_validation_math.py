"""Offline tests for the pure math and section measurement of e2e/generic_cfd_single_pipe_validation.py."""

from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "e2e" / "generic_cfd_single_pipe_validation.py"
SPEC = importlib.util.spec_from_file_location("generic_cfd_single_pipe_validation", SCRIPT)
assert SPEC and SPEC.loader
harness = importlib.util.module_from_spec(SPEC)
sys.modules["generic_cfd_single_pipe_validation"] = harness
SPEC.loader.exec_module(harness)


def test_flow_rate_gives_the_reynolds_number() -> None:
    nu, d = 1.004e-6, 0.01
    q = harness.flow_rate_for_reynolds(100.0, nu, d)
    assert 4.0 * q / (math.pi * nu * d) == pytest.approx(100.0)


def test_references_for_a_circular_pipe() -> None:
    d, ls, mu, q = 0.01, 0.18, 1e-3, 1e-6
    area, perimeter = math.pi * d**2 / 4.0, math.pi * d
    assert harness.effective_diameter(area) == pytest.approx(d)
    assert harness.hydraulic_diameter(area, perimeter) == pytest.approx(d)
    dp = harness.reference_pressure_drop(mu, ls, q, d)
    assert dp == pytest.approx(128.0 * mu * ls * q / (math.pi * d**4))
    # Poiseuille wall shear 8 mu U / D equals the force balance dp A / (P L).
    u = q / area
    assert harness.reference_wall_shear(dp, area, perimeter, ls) == pytest.approx(8.0 * mu * u / d)


def test_gci_matches_the_celik_worked_example() -> None:
    # Celik et al. (2008), table 1 example: N = 18000, 8000, 4500 cells, phi = 6.063, 5.972, 5.863 (h = N^-1/2).
    h = [18000.0**-0.5, 8000.0**-0.5, 4500.0**-0.5]
    result = harness.grid_convergence([6.063, 5.972, 5.863], h)
    assert result["monotone"] and result["convergent"]
    assert result["observed_order"] == pytest.approx(1.53, abs=0.02)
    assert result["gci_fine"] == pytest.approx(0.0221, abs=0.001)
    assert result["extrapolated"] == pytest.approx(6.168, abs=0.01)


def test_gci_order_is_bounded() -> None:
    # Error falling by 8 per refinement of 1.5 has an order near 5: the bounded order 2 is used.
    h = [1.0, 1.5, 2.25]
    phi = [1.0, 1.0 + 1.0 / 8.0, 1.0 + 1.0 / 8.0 + 1.0]
    result = harness.grid_convergence(phi, h)
    assert result["observed_order"] > 2.0
    assert result["order_used"] == 2.0
    assert result["gci_fine"] == pytest.approx(1.25 * (0.125 / 1.0) / (1.5**2 - 1.0))


@pytest.mark.parametrize(
    "phi, kind",
    [
        ([1.00, 1.02, 1.01], "non-monotone"),
        ([1.00, 1.05, 1.06], "divergent"),
        ([1.00, 1.00, 1.01], "zero"),
    ],
)
def test_gci_refuses_non_convergent_triples(phi: list[float], kind: str) -> None:
    result = harness.grid_convergence(phi, [1.0, 1.5, 2.25])
    assert not result["convergent"]
    assert result["gci_fine"] is None and result["observed_order"] is None
    assert kind.split("-")[0] in result["reason"] or kind == "zero"
    verdict = harness.judge_quantity(result, phi[0], 0.02, 0.02)
    assert verdict["passed"] is False


def test_bands_are_exactly_the_specified_ones() -> None:
    assert (harness.DP_BAND, harness.TAU_BAND) == (0.02, 0.03)
    assert harness.GCI_CAP == {"dp": 0.02, "tau": 0.03}
    assert harness.SAFETY_FACTOR == 1.25 and harness.ORDER_BOUNDS == (1.0, 2.0)
    assert harness.CONVERGENCE_WINDOW == 100 and harness.CONVERGENCE_DP_CHANGE == 0.001


def test_judge_quantity_uses_the_larger_of_band_and_twice_gci() -> None:
    gci = {"convergent": True, "gci_fine": 0.015}
    assert harness.judge_quantity(gci, 1.025, 0.02, 0.02)["passed"]  # 2.5 % <= max(2 %, 3 %)
    assert not harness.judge_quantity(gci, 1.035, 0.02, 0.02)["passed"]
    assert not harness.judge_quantity({"convergent": True, "gci_fine": 0.021}, 1.0, 0.02, 0.02)["passed"]


def channel(nx: int, ny: int, nz: int, length: float, width: float, height: float) -> harness.MeshArrays:
    """A uniform hex channel along x with OpenFOAM face ordering: internal faces, then inlet, outlet and walls."""
    dx, dy, dz = length / nx, width / ny, height / nz

    def cell(i: int, j: int, k: int) -> int:
        return (k * ny + j) * nx + i

    centres = np.array([[(i + 0.5) * dx, (j + 0.5) * dy, (k + 0.5) * dz]
                        for k in range(nz) for j in range(ny) for i in range(nx)])
    internal, boundary = [], {"inlet": [], "outlet": [], "walls": []}
    for k in range(nz):
        for j in range(ny):
            for i in range(nx):
                c = cell(i, j, k)
                if i + 1 < nx:
                    internal.append((c, cell(i + 1, j, k), [(i + 1) * dx, (j + 0.5) * dy, (k + 0.5) * dz], [dy * dz, 0, 0]))
                if j + 1 < ny:
                    internal.append((c, cell(i, j + 1, k), [(i + 0.5) * dx, (j + 1) * dy, (k + 0.5) * dz], [0, dx * dz, 0]))
                if k + 1 < nz:
                    internal.append((c, cell(i, j, k + 1), [(i + 0.5) * dx, (j + 0.5) * dy, (k + 1) * dz], [0, 0, dx * dy]))
    for k in range(nz):
        for j in range(ny):
            boundary["inlet"].append((cell(0, j, k), [0.0, (j + 0.5) * dy, (k + 0.5) * dz], [-dy * dz, 0, 0]))
            boundary["outlet"].append((cell(nx - 1, j, k), [length, (j + 0.5) * dy, (k + 0.5) * dz], [dy * dz, 0, 0]))
    for k in range(nz):
        for i in range(nx):
            x, z = (i + 0.5) * dx, (k + 0.5) * dz
            boundary["walls"].append((cell(i, 0, k), [x, 0.0, z], [0, -dx * dz, 0]))
            boundary["walls"].append((cell(i, ny - 1, k), [x, width, z], [0, dx * dz, 0]))
    for j in range(ny):
        for i in range(nx):
            x, y = (i + 0.5) * dx, (j + 0.5) * dy
            boundary["walls"].append((cell(i, j, 0), [x, y, 0.0], [0, 0, -dx * dy]))
            boundary["walls"].append((cell(i, j, nz - 1), [x, y, height], [0, 0, dx * dy]))
    owner = [c for c, _, _, _ in internal]
    neighbour = [n for _, n, _, _ in internal]
    face_centres = [f for _, _, f, _ in internal]
    face_areas = [a for _, _, _, a in internal]
    patches, start = {}, len(internal)
    for name, faces in boundary.items():
        patches[name] = (start, len(faces))
        start += len(faces)
        owner += [c for c, _, _ in faces]
        face_centres += [f for _, f, _ in faces]
        face_areas += [a for _, _, a in faces]
    return harness.MeshArrays(np.array(owner), np.array(neighbour), np.array(face_centres, dtype=float),
                              np.array(face_areas, dtype=float), centres, np.full(nx * ny * nz, dx * dy * dz), patches)


def test_section_measurement_and_pressure_on_a_synthetic_channel() -> None:
    d = 0.01
    length, width, height = 30.0 * d, 0.01, 0.02
    mesh = channel(60, 3, 4, length, width, height)
    section = harness.measure_section(mesh, 0, "inlet", "outlet", "walls", d)
    assert section["area_m2"] == pytest.approx(width * height)
    assert section["perimeter_m"] == pytest.approx(2.0 * (width + height))
    assert section["section_length_m"] == pytest.approx(18.0 * d)
    assert section["plane_a"]["x_m"] == pytest.approx(10.0 * d)
    assert section["plane_b"]["x_m"] == pytest.approx(28.0 * d)
    assert section["hydraulic_diameter_m"] == pytest.approx(4.0 * width * height / (2.0 * (width + height)))

    gradient = 50.0  # Pa/m, kinematic
    p_cells = -gradient * mesh.cell_centres[:, 0]
    dp = harness.plane_pressure(mesh, section["plane_faces_a"], p_cells) \
        - harness.plane_pressure(mesh, section["plane_faces_b"], p_cells)
    assert dp == pytest.approx(gradient * section["section_length_m"])
    profile = harness.pressure_profile(mesh, section, p_cells)
    assert profile["max_deviation_from_line_over_dp"] < 1e-9

    start, count = mesh.patches["walls"]
    shear = np.tile([0.0, 0.0, 0.3], (count, 1))
    assert harness.mean_wall_shear(mesh, "walls", shear, section["wall_faces_in_section"]) == pytest.approx(0.3)


def test_missing_wall_shear_shape_is_an_error() -> None:
    mesh = channel(60, 3, 4, 0.3, 0.01, 0.02)
    section = harness.measure_section(mesh, 0, "inlet", "outlet", "walls", 0.01)
    with pytest.raises(harness.HarnessError):
        harness.mean_wall_shear(mesh, "walls", np.zeros((3, 3)), section["wall_faces_in_section"])


def test_wrong_pipe_length_is_an_error() -> None:
    mesh = channel(60, 3, 4, 0.2, 0.01, 0.02)
    with pytest.raises(harness.HarnessError):
        harness.measure_section(mesh, 0, "inlet", "outlet", "walls", 0.01)


def test_first_converged_iteration() -> None:
    class Row:
        def __init__(self, iteration: int, p: float) -> None:
            self.iteration, self.initial = iteration, {"p": p, "Ux": p}

    rows = [Row(i, 1e-2 if i < 10 else 1e-6) for i in range(1, 30)]
    assert harness.first_converged_iteration(rows, ("Ux", "p"), 1e-4) == 14
    assert harness.first_converged_iteration(rows[:12], ("Ux", "p"), 1e-4) is None


def test_probe_time_must_be_a_written_time() -> None:
    harness.check_probe_is_written(4000)
    for bad in (4050, 4001):
        with pytest.raises(harness.HarnessError):
            harness.check_probe_is_written(bad)
    with pytest.raises(harness.HarnessError):
        harness.check_probe_is_written(4000, write_interval=300)


def test_refinement_series_is_odd_and_systematic() -> None:
    assert harness.nearest_odd(19.0) == 19 and harness.nearest_odd(28.5) == 29 and harness.nearest_odd(42.75) == 43
    assert harness.nearest_odd(27.9) == 27 and harness.nearest_odd(28.0) == 29 and harness.nearest_odd(30.1) == 31
    assert harness.refinement_series(19, 1.5) == [19, 29, 43]
    for bad in (18, 1):
        with pytest.raises(harness.HarnessError):
            harness.refinement_series(bad, 1.5)
    # Near-cubic background cells over the 1.5 mm padded box; the coarse mesh keeps at least 2 cells of padding.
    assert harness.background_blocks(19, harness.MESH_PADDING_FRACTION) == [443, 19, 19]
    assert harness.background_blocks(43, harness.MESH_PADDING_FRACTION) == [1002, 43, 43]
    assert harness.padding_cells(19) >= harness.MIN_PADDING_CELLS > harness.padding_cells(17)


def test_mesh_series_settings_are_uniform_and_declared() -> None:
    assert harness.MESH_SURFACE_LEVEL == (0, 0) and harness.MESH_FEATURE_LEVEL == 0
    assert harness.REFINEMENT_RATIO_WINDOW == (1.3, 1.7)


def test_refinement_ratio_window_refuses_the_gci() -> None:
    assert harness.check_refinement_ratios([1.0, 1.5, 2.25]) == {"r21": 1.5, "r32": 1.5}
    # The first real run (product default surfaceLevel (2 2)): r21 1.349, r32 1.282.
    with pytest.raises(harness.HarnessError, match="r32"):
        harness.check_refinement_ratios([0.35076364e-3, 0.47314706e-3, 0.60649740e-3])
    for h in ([1.0, 1.8, 2.7], [1.0, 1.5, 1.5 * 1.71], [1.0, math.nan, 2.0], [1.0, 1.2, 1.8]):
        with pytest.raises(harness.HarnessError):
            harness.check_refinement_ratios(h)


CONTROL = """FoamFile
{{
    object controlDict;
}}
application simpleFoam;
stopAt endTime;
endTime {end};
writeControl timeStep;
writeInterval {write};
purgeWrite 1;
functions
{{
    wallShearStress1
    {{
        type wallShearStress;
        endTime 7;
        writeControl writeTime;
    }}
}}
"""


def make_case(root: Path, end: int, write: int = 100, solution: str = "relax 0.7;", extra: bool = False) -> Path:
    for rel, text in (("0/U", "internalField uniform (0 0 0);"), ("0/p", "internalField uniform 0;"),
                      ("constant/transportProperties", "nu 1.004e-06;"), ("constant/polyMesh/points", "3 (a b c)"),
                      ("system/fvSolution", solution), ("system/controlDict", CONTROL.format(end=end, write=write))):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    if extra:
        (root / "system" / "setFieldsDict").write_text("x;")
    (root / "4000").mkdir()  # a time directory is not a case input
    (root / "4000" / "p").write_text("solution")
    return root


def test_probe_guard_accepts_the_same_case_with_only_end_time_changed(tmp_path: Path) -> None:
    main = harness.case_input_digests(make_case(tmp_path / "main", 4000))
    probe = harness.case_input_digests(make_case(tmp_path / "probe", 3900))
    assert main["endTime"] == "4000" and probe["endTime"] == "3900" and main["writeInterval"] == "100"
    assert not any(name.startswith("4000/") for name in main["files"])
    result = harness.compare_probe_case(main, probe, 4000, 3900)
    assert result["identical_except_end_time"] is True
    assert result["files_compared"] == 6 and result["differing_files"] == []
    assert result["compared"] == ["0/", "constant/", "system/"]


@pytest.mark.parametrize(
    "probe_kwargs, ends, reason",
    [
        ({"end": 3900, "solution": "relax 0.5;"}, (4000, 3900), "differing"),
        ({"end": 3900, "extra": True}, (4000, 3900), "only_probe"),
        ({"end": 3900, "write": 50}, (4000, 3900), "write"),
        ({"end": 3800}, (4000, 3900), "end"),
        ({"end": 3900}, (4100, 4000), "end"),
    ],
)
def test_probe_guard_refuses_any_other_difference(tmp_path: Path, probe_kwargs: dict[str, Any], ends: tuple[int, int],
                                                  reason: str) -> None:
    main = harness.case_input_digests(make_case(tmp_path / "main", 4000))
    probe = harness.case_input_digests(make_case(tmp_path / "probe", **probe_kwargs))
    result = harness.compare_probe_case(main, probe, *ends)
    assert result["identical_except_end_time"] is False
    if reason == "differing":
        assert result["differing_files"] == ["system/fvSolution"]
    elif reason == "only_probe":
        assert result["only_in_probe"] == ["system/setFieldsDict"]
    elif reason == "write":
        assert result["write_interval"]["equal"] is False and result["differing_files"] == ["system/controlDict"]
    else:
        assert result["end_time"]["as_expected"] is False


def test_probe_guard_needs_one_top_level_end_time(tmp_path: Path) -> None:
    case = make_case(tmp_path / "case", 4000)
    control = case / "system" / "controlDict"
    control.write_text(control.read_text() + "endTime 5000;\n")
    with pytest.raises(harness.HarnessError, match="endTime"):
        harness.case_input_digests(case)
    control.write_text(CONTROL.format(end=4000, write=100).replace("endTime 4000;\n", ""))
    with pytest.raises(harness.HarnessError, match="endTime"):
        harness.case_input_digests(case)
