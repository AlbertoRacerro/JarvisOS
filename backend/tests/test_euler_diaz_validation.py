import importlib
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "e2e"))
diaz = importlib.import_module("euler_diaz_validation")
deen = importlib.import_module("euler_deen_validation")


def _wave(period: float, amplitude: float, end: float = 150.0) -> list[tuple[float, float]]:
    return [(t / 2, amplitude * math.sin(math.pi * t / period)) for t in range(60, int(end * 2) + 1)]


def test_bands_and_mesh_pair_are_the_declared_ones() -> None:
    assert [round(v, 6) for v in diaz.HOLDUP_BAND] == [0.006141, 0.007659]
    assert [round(v, 4) for v in diaz.PERIOD_BAND_S] == [8.8764, 13.8836]
    for blocks in diaz.MESHES.values():
        nx, ny, nz = map(int, blocks.split())
        cells = (diaz.COLUMN_WIDTH_MM / nx, diaz.COLUMN_DEPTH_MM / ny, diaz.COLUMN_HEIGHT_MM / nz)
        assert min(cells) >= diaz.BUBBLE_DIAMETER_M * 1000
    assert diaz.DiazCase.geometry([25, 5, 75]) == diaz.DiazCase.geometry([35, 7, 106])


def test_both_meshes_keep_two_cells_between_the_sparger_box_and_each_wall() -> None:
    column, sparger = diaz.DiazCase.geometry([])["parts"]
    for blocks in diaz.MESHES.values():
        for axis, (name, count) in enumerate(zip(("size_x", "size_y", "size_z"), map(int, blocks.split()),
                                                 strict=True)):
            size = column["params"][name]
            low = 0.0 if axis == 2 else -size / 2
            cell = (size + 2 * diaz.PADDING_MM) / count
            centres = [low - diaz.PADDING_MM + (k + 0.5) * cell for k in range(count)]
            half = sparger["params"][name] / 2
            middle = sparger["frame"]["origin"][axis]
            assert sum(c < middle - half for c in centres) >= 2, (blocks, name)
            assert sum(c > middle + half for c in centres) >= 2, (blocks, name)


def test_case_takes_the_case_1_closures_unchanged_and_the_published_gas_flow() -> None:
    values = diaz.DiazCase.settings(None, [25, 5, 75])
    assert not set(values) & set(deen.CLOSURES)
    assert values["bubble_diameter_m"] == 0.00505
    area = diaz.SPARGER_X_MM * diaz.SPARGER_Y_MM / 1e6
    assert math.isclose(values["inlet_gas_velocity_m_s"] * diaz.INLET_ALPHA * area, 0.0024 * 0.2 * 0.04, rel_tol=1e-4)


def test_plume_period_needs_a_clear_repeated_oscillation() -> None:
    found = diaz.plume_period(_wave(11.38, 0.15))
    assert math.isclose(found["period_s"], 11.38, rel_tol=0.01)
    assert found["periods"] >= 9 and found["start_s"] >= 30 and found["end_s"] <= 150
    assert diaz.plume_period(_wave(11.38, 0.01)) is None  # below the declared rms
    assert diaz.plume_period(_wave(11.38, 0.15, end=80)) is None  # fewer than five periods
    assert diaz.plume_period([(t / 2, 0.0) for t in range(300)]) is None


def test_mesh_pair_must_agree_and_the_fine_mesh_must_meet_the_bands() -> None:
    def summary(mesh: str, holdup: float, period: float | None, met: bool = True) -> dict:
        return {"geometry": {}, "head": "abc", "blocks": diaz.MESHES[mesh],
                "acceptance": {"values": {"holdup": holdup, "plume_period_s": period}, "bands_met": met}}

    fine = summary("fine", 0.0070, 11.0)
    assert diaz.compare_meshes(summary("coarse", 0.0072, 10.5), fine)["case_3_proven"]
    assert not diaz.compare_meshes(summary("coarse", 0.0079, 10.5), fine)["case_3_proven"]
    assert not diaz.compare_meshes(summary("coarse", 0.0072, None), fine)["case_3_proven"]
    assert not diaz.compare_meshes(summary("coarse", 0.0072, 10.5), summary("fine", 0.007, 11, False))["case_3_proven"]
    assert not diaz.compare_meshes(fine, fine)["case_3_proven"]
