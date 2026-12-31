"""Spec 504 slice 1, offline: tracks, light and exposure on recorded native output and synthetic samples.

``fixtures/light_history`` was recorded with OpenFOAM v2412 ``blockMesh`` and ``postProcess`` through
``execute_tracks`` and ``execute_light``: a 0.06 x 0.04 x 0.04 m box of 96 cells, inlet at x = 0, a
duct-like velocity along x with no-slip walls. Expected light values come from the box geometry.
"""

from __future__ import annotations

import hashlib
import json
import math
import shutil
from pathlib import Path
from threading import Event

import numpy as np
import pytest

from app.modules.bluecad.cfd_pipe import light_execution, light_settings, streamline_case
from app.modules.bluecad.cfd_pipe.boundary_faces import boundary_of
from app.modules.bluecad.cfd_pipe.light_exposure import (
    ExposureError,
    benchmark_verdict,
    distribution,
    expose_tracks,
    exposure,
)
from app.modules.bluecad.cfd_pipe.light_rays import LightRayError, irradiance, ray_results, ray_seeds
from app.modules.bluecad.cfd_pipe.mesh_limits import HostReadings, admit_mesh_limits
from app.modules.bluecad.cfd_pipe.mesh_reading import cell_geometry, face_geometry, read_polymesh
from app.modules.bluecad.cfd_pipe.snappy_execution import POLYMESH_FILES
from app.modules.bluecad.cfd_pipe.streamline_reading import (
    RawTracks,
    TrackReadingError,
    assemble_tracks,
    read_track_vtp,
    single_precision_shift,
)
from app.modules.bluecad.registry import ToolRunResult

FIXTURE = Path(__file__).parent / "fixtures" / "light_history"
RECORDED = json.loads((FIXTURE / "recorded.json").read_text(encoding="utf-8"))
PATCHES = RECORDED["patches"]
POLYMESH = {name: (FIXTURE / "polyMesh" / name).read_bytes() for name in POLYMESH_FILES}
MESH = read_polymesh(FIXTURE / "polyMesh")
BOUNDARY = boundary_of(MESH)
USER = "user"


def limits():
    readings = HostReadings(8 << 30, 100 << 30, 200 << 30, "2026-01-01T00:00:00Z", "test", "test")
    return admit_mesh_limits({"memory_bytes": 1 << 30}, {"memory_bytes": USER}, readings)


def tracks_admission(**changes):
    values = {"seeds": RECORDED["seeds"], "nSubCycle": RECORDED["nSubCycle"], **changes}
    return light_settings.admit_track_settings(values, dict.fromkeys(values, USER))


def light_admission(**changes):
    values = {"window_patches": RECORDED["window_patches"], "beams": RECORDED["beams"],
              "absorption_coefficient_1_m": RECORDED["absorption_coefficient_1_m"], **changes}
    return light_settings.admit_light_settings(values, dict.fromkeys(values, USER), PATCHES)


@pytest.fixture
def flow(tmp_path: Path):
    case = tmp_path / "flow"
    (case / "1").mkdir(parents=True)
    shutil.copyfile(FIXTURE / "U", case / "1" / "U")
    return case, hashlib.sha256((case / "1" / "U").read_bytes()).hexdigest()


@pytest.fixture
def recorded_tool(monkeypatch: pytest.MonkeyPatch):
    """``postProcess`` replaced by the output it produced when the fixtures were recorded."""
    calls: list[Path] = []

    def run_tool(tool_id, args, cwd, timeout, registry_path=None, *, cancel=None, on_stdout=None, limits=None):
        expected_disk = cwd.parent if cwd.name.startswith("beam") else cwd
        assert tool_id == "openfoam_postprocess" and limits is not None and limits.disk_path == expected_disk
        assert args == ["-case", str(cwd), "-latestTime", "-fields", "(U)"]
        calls.append(cwd)
        name = f"rays_{cwd.name}.vtp" if cwd.name.startswith("beam") else "tracks.vtp"
        output = cwd / "postProcessing" / "sets" / "tracks" / "1"
        output.mkdir(parents=True)
        shutil.copyfile(FIXTURE / name, output / "track0.vtp")
        return ToolRunResult(0, "End\n", "")

    monkeypatch.setattr(light_execution, "resolve_tool", lambda *_: {"version_pin": "v2412"})
    monkeypatch.setattr(light_execution, "run_tool", run_tool)
    return calls


def run_tracks(flow, tmp_path: Path, **changes):
    case, sha = flow
    return light_execution.execute_tracks(
        tracks_admission(), patches=PATCHES, mesh=MESH, polymesh=POLYMESH, flow_case_dir=case, velocity_time="1",
        velocity_sha256=sha, inlet_speed_m_s=RECORDED["inlet_speed_m_s"], case_dir=tmp_path / "tracks",
        limits=limits(), **changes)


def run_light(points, tmp_path: Path, **changes):
    return light_execution.execute_light(
        light_admission(), track_points=points, mesh=MESH, polymesh=POLYMESH, case_dir=tmp_path / "light",
        limits=limits(), **changes)


def box_light(points: np.ndarray) -> np.ndarray:
    """G in the recorded box: a beam crossing a side wall before reaching the inlet face leaves it in shadow."""
    total = np.zeros(len(points))
    for beam in RECORDED["beams"]:
        d = np.array(beam["direction"]) / math.hypot(*beam["direction"])
        back = points[:, 0] / d[0]
        entry = points - back[:, None] * d
        lit = ((entry[:, 1:] >= -1e-6) & (entry[:, 1:] <= 0.04 + 1e-6)).all(axis=1)
        total += np.where(lit, beam["flux_w_m2"] * np.exp(-RECORDED["absorption_coefficient_1_m"] * back), 0.0)
    return total


# --- recorded native output -------------------------------------------------------------------------------------------
def test_recorded_tracks_match_seeds_drop_one_and_end_on_outlet_or_wall(flow, tmp_path, recorded_tool):
    result = run_tracks(flow, tmp_path)
    assert result.status == "finished", result.reasons
    assert [t["seed_index"] for t in result.tracks] == [0, 1, 3]
    assert result.dropped_seeds == [{"seed_index": 2, "seed": [0.5, 0.5, 0.5]}]
    assert [(t["end"], t["complete"]) for t in result.tracks] == [("outlet", True), ("outlet", True), ("patch", False)]
    for track in result.tracks[:2]:
        assert (np.diff(track["times"]) > 0).all() and track["points"][-1, 0] == pytest.approx(0.06, abs=1e-6)
        # 48 mm at speeds that stay within the sampled range
        assert 0.048 / track["speeds"].max() <= track["times"][-1] <= 0.048 / track["speeds"].min()
    wall = result.tracks[2]
    assert wall["end_patch"] == "walls" and wall["speeds"].tolist() == [0.0] and len(wall["times"]) == 0
    assert result.stagnation_floor_m_s == pytest.approx(1e-6)
    assert result.velocity["sha256"] == flow[1] and result.polymesh_sha256.keys() == set(POLYMESH_FILES)
    assert result.tool_runs[0]["tool"] == "openfoam_postprocess" and result.files["1/U"] == flow[1]
    assert "mean velocity" in result.notes[0]


def test_recorded_rays_two_beams_add_and_cast_shadow(flow, tmp_path, recorded_tool):
    tracks = run_tracks(flow, tmp_path).tracks
    result = run_light([t["points"] for t in tracks], tmp_path)
    assert result.status == "finished", result.reasons
    assert [path.name for path in recorded_tool[1:]] == ["beam0", "beam1"]
    assert result.field_rays == 96 * 2 and result.field_refusal is None
    face_centres, face_areas = face_geometry(MESH["points"], MESH["faces"])
    centres, _ = cell_geometry(MESH, face_centres, face_areas)
    np.testing.assert_allclose(result.field_g_w_m2, box_light(centres), rtol=1e-5, atol=1e-9)
    assert (result.field_g_w_m2 == 0).any() and (result.field_g_w_m2 > 100).any()
    assert len(result.track_g_w_m2) == len(result.track_shift_m) == 3
    for track, g, shift in zip(tracks[:2], result.track_g_w_m2[:2], result.track_shift_m[:2], strict=True):
        assert len(g) == len(track["points"])
        np.testing.assert_allclose(g, box_light(track["points"]), rtol=1e-4, atol=1e-4)
        assert shift[0] == 0 and shift[-1] == pytest.approx(single_precision_shift(track["points"][-1:])[0])
    # the sample on the wall has light although its track has no time, and its ray was seeded inside
    assert len(result.track_g_w_m2[2]) == 1 and result.track_shift_m[2][0] >= 1e-7

    out = expose_tracks(tracks, result.track_g_w_m2, 10.0, dropped_seeds=1)
    assert out["distribution"]["included"] == 2
    assert out["distribution"]["excluded_reasons"] == {"patch": 1, "seed_dropped": 1}
    again = expose_tracks(tracks, result.track_g_w_m2, 80.0, dropped_seeds=1)
    assert [t["exposure"]["dose_j_m2"] for t in again["tracks"]] == [t["exposure"]["dose_j_m2"] for t in out["tracks"]]


def test_field_above_the_ray_cap_is_refused_with_its_count_and_tracks_still_get_light(monkeypatch, tmp_path):
    monkeypatch.setattr(light_settings, "MAX_FIELD_RAYS", 191)
    seen: list[int] = []

    def refuse_after_counting(self, case_dir, at_time):
        seen.append((case_dir / "system" / "controlDict").read_text().count("\n                ("))
        raise light_execution._Refused("stop here")

    monkeypatch.setattr(light_execution._Runner, "trace", refuse_after_counting)
    result = run_light([np.array([[0.03, 0.02, 0.02], [0.04, 0.02, 0.02]])], tmp_path)
    assert result.field_rays == 192 and "192" in result.field_refusal and seen == [2]


def test_reader_refuses_a_truncated_file(tmp_path):
    data = (FIXTURE / "tracks.vtp").read_bytes()
    broken = tmp_path / "broken.vtp"
    broken.write_bytes(data.replace(b"NumberOfPoints='23'", b"NumberOfPoints='99'"))
    with pytest.raises(TrackReadingError, match="TRACK_FILE_INVALID"):
        read_track_vtp(broken)


def test_a_run_with_every_seed_dropped_has_no_track_file(flow, tmp_path, monkeypatch):
    monkeypatch.setattr(light_execution, "resolve_tool", lambda *_: {"version_pin": "v2412"})
    monkeypatch.setattr(light_execution, "run_tool", lambda *a, **k: ToolRunResult(0, "    Tracks:0\n", ""))
    result = run_tracks(flow, tmp_path)
    assert result.status == "finished" and result.tracks == [] and len(result.dropped_seeds) == 4
    monkeypatch.setattr(light_execution, "run_tool", lambda *a, **k: ToolRunResult(0, "End\n", ""))
    refused = run_tracks(flow, tmp_path / "second")
    assert refused.status == "refused" and "no track file" in refused.reasons[0]


# --- synthetic tracks ---------------------------------------------------------------------------------------------------
def raw_tracks(*tracks: tuple[list, list]) -> RawTracks:
    """Each track is (points, speeds along x)."""
    points = np.concatenate([np.array(p, dtype=float) for p, _ in tracks])
    speeds = np.concatenate([np.array(u, dtype=float) for _, u in tracks])
    stops = np.cumsum([len(p) for p, _ in tracks])
    velocity = np.stack((speeds, np.zeros_like(speeds), np.zeros_like(speeds)), axis=1)
    return RawTracks(points, np.concatenate(([0], stops[:-1])), stops, velocity)


def assemble(raw: RawTracks, life_time: int = 100_000):
    seeds = [raw.points[start].tolist() for start in raw.starts]
    return assemble_tracks(raw, seeds, BOUNDARY, outlet="outlet", life_time=life_time,
                           mean_inlet_speed=0.01)["tracks"]


def line(*xs: float, y: float = 0.02, z: float = 0.02) -> list:
    return [[x, y, z] for x in xs]


def test_times_on_irregular_steps_stop_at_the_last_sample_above_the_floor():
    to_wall = [[0.03, 0.02, 0.02], [0.031, 0.03, 0.02], [0.034, 0.039, 0.02], [0.035, 0.04, 0.02]]
    track = assemble(raw_tracks((to_wall, [0.02, 0.01, 0.005, 0.0])))[0]
    assert track["end"] == "patch" and track["end_patch"] == "walls" and not track["complete"]
    d1, d2 = (math.dist(to_wall[i], to_wall[i + 1]) for i in (0, 1))
    assert track["times"].tolist() == pytest.approx([0, d1 * (50 + 100) / 2, d1 * 75 + d2 * (100 + 200) / 2])
    assert len(track["points"]) == 4 and np.isfinite(track["times"]).all()


def test_stagnation_takes_precedence_over_the_step_limit():
    stagnant, limited, unknown = assemble(raw_tracks(
        (line(0.01, 0.0101, 0.0102), [0.01, 1e-7, 1e-7]),
        (line(0.02, 0.021, 0.022), [0.01, 0.01, 0.01]),
        (line(0.03, 0.031), [0.01, 0.01]),
    ), life_time=3)
    assert (stagnant["end"], limited["end"], unknown["end"]) == ("stagnation", "step_limit", "unexplained")
    assert stagnant["times"].tolist() == [0.0] and not any(t["complete"] for t in (stagnant, limited, unknown))


def test_outlet_track_that_stalled_on_the_way_is_not_complete_and_coincident_samples_add_no_time():
    stalled, clean = assemble(raw_tracks(
        (line(0.04, 0.045, 0.06), [0.01, 1e-7, 0.01]),
        (line(0.04, 0.05, 0.05, 0.06), [0.01, 0.01, 0.01, 0.01]),
    ))
    assert stalled["end"] == "stagnation" and not stalled["complete"]
    assert clean["complete"] and clean["samples"] == 4 and clean["times"].tolist() == pytest.approx([0, 1, 2])


def test_a_track_at_no_seed_is_an_error():
    with pytest.raises(TrackReadingError, match="TRACK_WITHOUT_SEED"):
        assemble_tracks(raw_tracks((line(0.01, 0.02), [0.01, 0.01])), [[0.03, 0.02, 0.02]], BOUNDARY,
                        outlet="outlet", life_time=10, mean_inlet_speed=0.01)


# --- synthetic rays -----------------------------------------------------------------------------------------------------
def rays(*paths: list) -> RawTracks:
    return raw_tracks(*[(path, [1.0] * len(path)) for path in paths])


def test_ray_ends_lit_in_shadow_and_lit_on_an_edge_shared_with_a_window():
    seeds = np.array([[0.03, 0.02, 0.02], [0.03, 0.03, 0.02], [0.03, 0.01, 0.02]], dtype=np.float32).astype(float)
    raw = rays([seeds[0].tolist(), [0.0, 0.02, 0.02]], [seeds[1].tolist(), [0.02, 0.04, 0.02]],
               [seeds[2].tolist(), [0.0, 0.0, 0.02]])
    length, lit = ray_results(raw, seeds, BOUNDARY, ["inlet"])
    assert lit.tolist() == [True, False, True]
    assert length[0] == pytest.approx(0.03) and irradiance(100.0, 20.0, length, lit)[1] == 0.0
    assert irradiance(100.0, 20.0, length, lit)[0] == pytest.approx(100 * math.exp(-0.6))


def test_lost_ray_and_ray_cut_by_the_step_limit_are_errors_never_zero():
    seeds = np.array([[0.03, 0.02, 0.02], [0.03, 0.03, 0.02]], dtype=np.float32).astype(float)
    with pytest.raises(LightRayError, match="RAY_LOST") as lost:
        ray_results(rays([seeds[0].tolist(), [0.0, 0.02, 0.02]]), seeds, BOUNDARY, ["inlet"])
    assert lost.value.count == 1
    cut = rays([seeds[0].tolist(), [0.0, 0.02, 0.02]], [seeds[1].tolist(), [0.015, 0.03, 0.02]])
    with pytest.raises(LightRayError, match="RAY_END_NOT_ON_BOUNDARY") as away:
        ray_results(cut, seeds, BOUNDARY, ["inlet"])
    assert away.value.count == 1


def test_boundary_points_are_moved_inside_off_every_face_they_lie_on():
    points = np.array([[0.03, 0.02, 0.02], [0.03, 0.04, 0.02], [0.0, 0.0, 0.02], [0.03, 0.02, 0.02]])
    moved = ray_seeds(points, BOUNDARY)
    step = single_precision_shift(points)
    assert moved.shift[0] == 0 and len(moved.seeds) == 3
    sent = moved.seeds[moved.inverse]
    assert sent[1, 1] < 0.04 and 0.04 - sent[1, 1] == pytest.approx(step[1], rel=0.2)
    assert sent[2, 0] > 0 and sent[2, 1] > 0
    assert single_precision_shift(np.array([[0.001, 0, 0]]))[0] == 1e-7
    assert single_precision_shift(np.array([[2.0, 0, 0]]))[0] == 4 * np.spacing(np.float32(2.0))


# --- exposure -------------------------------------------------------------------------------------------------------------
def test_two_dark_seconds_a_fast_rise_and_one_lit_second():
    out = exposure(np.array([0.0, 2.0, 2.000001, 3.000001]), np.array([0.0, 0.0, 60.0, 60.0]), 60.0)
    assert out["dose_j_m2"] == pytest.approx(60, rel=1e-4)
    assert out["mean_w_m2"] == pytest.approx(20, rel=1e-4)
    assert out["dark_time_s"] == pytest.approx(2, rel=1e-4)
    assert out["longest_dark_s"] == pytest.approx(2, rel=1e-4) and out["transitions"] == 1


def test_crossings_are_split_and_equal_doses_differ_in_dark_spells():
    # irregular steps: dark 0-0.5, light 0.5-2, dark 2-4, light from 4 (equality is light)
    t = np.array([0.0, 1.0, 1.5, 2.5, 3.5, 4.5])
    g = np.array([0.0, 20.0, 20.0, 0.0, 0.0, 20.0])
    out = exposure(t, g, 10.0)
    assert out["dark_time_s"] == pytest.approx(2.5) and out["longest_dark_s"] == pytest.approx(2.0)
    assert out["transitions"] == 3 and out["dose_j_m2"] == pytest.approx(40.0)
    assert out["cumulative_j_m2"].tolist() == pytest.approx([0, 10, 20, 30, 30, 40])
    touching = exposure(np.array([0.0, 1.0, 2.0]), np.array([5.0, 10.0, 5.0]), 10.0)
    assert touching["longest_dark_s"] == 2.0 and touching["transitions"] == 0
    one_spell = exposure(np.array([0.0, 2.0, 2.001, 4.0]), np.array([0.0, 0.0, 20.0, 20.0]), 10.0)
    two_spells = exposure(np.array([0.0, 1.0, 1.001, 2.0, 2.001, 3.0, 3.001, 4.0]),
                          np.array([0.0, 0.0, 20.0, 20.0, 0.0, 0.0, 20.0, 20.0]), 10.0)
    assert one_spell["dose_j_m2"] == pytest.approx(two_spells["dose_j_m2"], rel=1e-3)
    assert one_spell["longest_dark_s"] > 1.9 > 1.1 > two_spells["longest_dark_s"]


def test_exposure_without_time_and_the_equal_weight_distribution():
    empty = exposure(np.empty(0), np.empty(0), 5.0)
    assert empty["dose_j_m2"] == 0 and empty["mean_w_m2"] is None
    short, long = (exposure(np.array([0.0, d]), np.array([g, g]), 5.0) for d, g in ((1.0, 10.0), (9.0, 30.0)))
    out = distribution([{"complete": True, "end": "outlet", "exposure": short},
                        {"complete": True, "end": "outlet", "exposure": long},
                        {"complete": False, "end": "step_limit", "exposure": long}])
    assert out["metrics"]["mean_w_m2"]["mean"] == 20.0 and out["excluded_reasons"] == {"step_limit": 1}


@pytest.mark.parametrize("times,g,threshold", [
    ([0, 0], [1, 1], 1), ([1, 0], [1, 1], 1), ([0, 1], [-1, 1], 1), ([0, 1], [1, float("nan")], 1),
    ([0, 1], [1], 1), ([0, 1], [1, 1], -1),
])
def test_exposure_refuses_invalid_input(times, g, threshold):
    with pytest.raises(ExposureError):
        exposure(np.array(times, dtype=float), np.array(g, dtype=float), threshold)


def test_a_failed_benchmark_keeps_the_requested_result():
    requested = {"dose_j_m2": [30.0]}
    out = benchmark_verdict(requested, [("dose", 30.0, 26.75, 0.27), ("missing", None, 1.0, 0.1)])
    assert out["requested"] is requested and out["label"] == "unvalidated"
    assert out["benchmark"][0]["difference"] == pytest.approx(3.25) and not out["benchmark"][1]["passed"]
    assert benchmark_verdict(requested, [("dose", 26.75, 26.75, 0.27)])["validated"]


# --- settings -------------------------------------------------------------------------------------------------------------
def test_defaults_sources_and_digests():
    admission = light_settings.admit_track_settings({"seeds": [[0, 0, 0]]}, {"seeds": "chat"})
    assert admission.values["nSubCycle"] == 5 and admission.values["lifeTime"] == 100_000
    assert admission.values["interpolationScheme"] == "cellPoint"
    assert admission.sources == {"seeds": "chat", "nSubCycle": "default", "lifeTime": "default",
                                 "interpolationScheme": "default"}
    assert light_admission().digest == light_admission().digest != light_admission(
        absorption_coefficient_1_m=21.0).digest
    assert light_settings.READ_ONLY_SETTINGS["ray_nSubCycle"]["value"] == 2


@pytest.mark.parametrize("values,code", [
    ({}, "SETTING_REQUIRED"),
    ({"seeds": []}, "SETTING_OUT_OF_DOMAIN"),
    ({"seeds": [[0, 0, 0]] * 2}, "SEEDS_EQUAL"),
    ({"seeds": [[1.0, 0, 0], [1.0 + 1e-9, 0, 0]]}, "SEEDS_EQUAL"),
    ({"seeds": [[0.0, 0, 0], [-0.0, 0, 0]]}, "SEEDS_EQUAL"),
    ({"seeds": [[i, 0, 0] for i in range(201)]}, "SETTING_OUT_OF_DOMAIN"),
    ({"seeds": [[0, 0, float("inf")]]}, "SETTING_NOT_FINITE"),
    ({"seeds": [[0, 0]]}, "SETTING_WRONG_TYPE"),
    ({"seeds": [[0, 0, 0]], "nSubCycle": 1}, "SETTING_OUT_OF_DOMAIN"),
    ({"seeds": [[0, 0, 0]], "lifeTime": 999}, "SETTING_OUT_OF_DOMAIN"),
    ({"seeds": [[0, 0, 0]], "lifeTime": 1e5}, "SETTING_WRONG_TYPE"),
    ({"seeds": [[0, 0, 0]], "interpolationScheme": "cellPointFace"}, "SETTING_OUT_OF_DOMAIN"),
    ({"seeds": [[0, 0, 0]], "trackLength": 1.0}, "SETTING_READ_ONLY"),
    ({"seeds": [[0, 0, 0]], "other": 1}, "SETTING_UNKNOWN"),
])
def test_track_settings_refusals(values, code):
    with pytest.raises(light_settings.LightSettingError) as error:
        light_settings.admit_track_settings(values, dict.fromkeys(values, USER))
    assert error.value.code == code


@pytest.mark.parametrize("changes,code", [
    ({"window_patches": ["body_wall"]}, "WINDOW_OPAQUE"),
    ({"window_patches": ["background"]}, "WINDOW_UNKNOWN"),
    ({"window_patches": []}, "SETTING_OUT_OF_DOMAIN"),
    ({"beams": []}, "SETTING_OUT_OF_DOMAIN"),
    ({"beams": [{"direction": [0, 0, 0], "flux_w_m2": 1}]}, "SETTING_OUT_OF_DOMAIN"),
    ({"beams": [{"direction": [1, 0, 0], "flux_w_m2": 0}]}, "SETTING_OUT_OF_DOMAIN"),
    ({"beams": [{"direction": [1, 0, 0], "flux_w_m2": 5001}]}, "SETTING_OUT_OF_DOMAIN"),
    ({"beams": [{"direction": [1, 0, 0], "flux_w_m2": 1}] * 9}, "SETTING_OUT_OF_DOMAIN"),
    ({"beams": [{"direction": [1, 0, 0]}]}, "SETTING_WRONG_TYPE"),
    ({"absorption_coefficient_1_m": -1}, "SETTING_OUT_OF_DOMAIN"),
    ({"absorption_coefficient_1_m": 10_001}, "SETTING_OUT_OF_DOMAIN"),
])
def test_light_settings_refusals(changes, code):
    patches = {**PATCHES, "solid_wall": "body_wall"}
    values = {"window_patches": ["inlet"], "beams": RECORDED["beams"], "absorption_coefficient_1_m": 1.0, **changes}
    with pytest.raises(light_settings.LightSettingError) as error:
        light_settings.admit_light_settings(values, dict.fromkeys(values, USER), patches)
    assert error.value.code == code


def test_a_set_value_needs_its_source_and_threshold_bounds():
    with pytest.raises(light_settings.LightSettingError, match="SETTING_SOURCE_INVALID"):
        light_settings.admit_exposure_settings({"dark_threshold_w_m2": 1}, {})
    with pytest.raises(light_settings.LightSettingError, match="SETTING_OUT_OF_DOMAIN"):
        light_settings.admit_exposure_settings({"dark_threshold_w_m2": 5001}, {"dark_threshold_w_m2": USER})


# --- the source field and the run -------------------------------------------------------------------------------------------
def source_records(case: Path):
    digests = {name: hashlib.sha256(data).hexdigest() for name, data in POLYMESH.items()}
    mesh_record = {"run_id": "mesh1", "component_id": "c1", "candidate_digest": "sha256:aa",
                   "mesh": {"polymesh_sha256": digests}}
    flow_record = {"kind": "generic_flow", "state": "finished", "status": "finished", "residual_converged": True,
                   "solver_mode": "simpleFoam", "mesh_run_id": "mesh1", "component_id": "c1",
                   "candidate_digest": "sha256:aa", "final_time": "1",
                   "velocity": streamline_case.velocity_record(case, "1", digests)}
    return flow_record, mesh_record


def refusal(flow_record, case, mesh_record) -> str:
    with pytest.raises(streamline_case.VelocityError) as error:
        streamline_case.read_source_velocity(flow_record, case, mesh_record)
    return error.value.code


def test_serial_and_reconstructed_parallel_velocity_digests(flow):
    case, sha = flow
    flow_record, mesh_record = source_records(case)
    assert flow_record["velocity"]["sha256"] == sha
    (case / "processor0" / "1").mkdir(parents=True)
    (case / "processor0" / "1" / "U").write_bytes(b"part of a field")
    assert streamline_case.velocity_record(case, "1", mesh_record["mesh"]["polymesh_sha256"])["sha256"] == sha
    assert streamline_case.read_source_velocity(flow_record, case, mesh_record)[0] == (case / "1" / "U").read_bytes()
    (case / "1" / "U").unlink()
    assert refusal(flow_record, case, mesh_record) == "VELOCITY_PROCESSOR_ONLY"
    shutil.rmtree(case / "processor0")
    assert refusal(flow_record, case, mesh_record) == "VELOCITY_MISSING"


def test_legacy_tampered_and_foreign_sources_are_refused(flow):
    case, _ = flow
    flow_record, mesh_record = source_records(case)
    legacy = {key: value for key, value in flow_record.items() if key != "velocity"}
    assert refusal(legacy, case, mesh_record) == "VELOCITY_NOT_RECORDED"
    assert "velocity" not in legacy  # nothing is hashed into trust on first use
    for changes, code in (
        ({"mesh_run_id": "other"}, "SOURCE_FOREIGN"), ({"component_id": "other"}, "SOURCE_FOREIGN"),
        ({"candidate_digest": "sha256:bb"}, "SOURCE_FOREIGN"), ({"state": "failed"}, "SOURCE_NOT_FINISHED"),
        ({"residual_converged": False}, "SOURCE_NOT_CONVERGED"),
        ({"solver_mode": "twoPhaseEulerFoam"}, "SOURCE_NOT_SINGLE_PHASE"),
        ({"final_time": "2"}, "VELOCITY_TIME_INVALID"),
        ({"velocity": {**flow_record["velocity"], "polymesh_sha256": {}}}, "SOURCE_FOREIGN"),
        ({"velocity": {**flow_record["velocity"], "time": "../1"}, "final_time": "../1"}, "VELOCITY_TIME_INVALID"),
    ):
        assert refusal({**flow_record, **changes}, case, mesh_record) == code
    (case / "1" / "U").write_bytes((case / "1" / "U").read_bytes() + b"\n")
    assert refusal(flow_record, case, mesh_record) == "VELOCITY_MODIFIED"


def test_tampered_velocity_refuses_the_track_run_before_any_tool(flow, tmp_path, recorded_tool):
    (flow[0] / "1" / "U").write_bytes(b"changed")
    result = run_tracks(flow, tmp_path)
    assert result.status == "refused" and "VELOCITY_MODIFIED" in result.reasons[0] and recorded_tool == []
    assert not (tmp_path / "tracks").exists()


def test_cancellation_before_and_during_the_tool(flow, tmp_path, recorded_tool, monkeypatch):
    stop = Event()
    stop.set()
    before = run_tracks(flow, tmp_path, cancel=stop)
    assert before.status == "refused" and before.reasons == ("CANCELLED",) and recorded_tool == []
    light = run_light([np.array([[0.03, 0.02, 0.02]])], tmp_path, cancel=stop)
    assert light.status == "refused" and light.field_g_w_m2 is None and light.track_g_w_m2 == []

    monkeypatch.setattr(light_execution, "run_tool",
                        lambda *a, **k: ToolRunResult(130, "", "", code="CANCELLED"))
    during = run_tracks(flow, tmp_path / "during", cancel=Event())
    assert during.status == "refused" and "CANCELLED" in during.reasons[0] and during.tracks == []
    assert during.tool_runs[0]["code"] == "CANCELLED"


def test_a_run_limit_is_reported_with_its_measurement(flow, tmp_path, recorded_tool, monkeypatch):
    limit = {"name": "disk_bytes", "value": 1, "measured": 2}
    monkeypatch.setattr(light_execution, "run_tool",
                        lambda *a, **k: ToolRunResult(137, "", "", code="LIMIT", limit=limit))
    result = run_tracks(flow, tmp_path)
    assert result.status == "refused" and result.limit == limit


# --- Slice 1 P2/P3 cleanups ---------------------------------------------------------------------------------------------
def test_coincident_slow_or_zero_speed_sample_is_never_erased_or_marked_complete():
    # Zero speed at a coincident point on the outlet: must NOT be erased and misclassified as complete.
    at_outlet = assemble(raw_tracks(
        (line(0.04, 0.06, 0.06), [0.01, 0.01, 0.0]),
        (line(0.04, 0.05, 0.05, 0.06), [0.01, 0.01, 0.0, 0.01]),
    ))
    assert at_outlet[0]["end"] == "outlet" and not at_outlet[0]["complete"]
    assert len(at_outlet[0]["times"]) == 1
    assert at_outlet[1]["end"] == "stagnation" and not at_outlet[1]["complete"]
    assert len(at_outlet[1]["times"]) == 1


def test_boundary_of_guards_multiscale_high_aspect_ratio_mesh():
    # Mix tiny 1e-5 m triangles with a 10 m triangle so naive median cell_size would explode voxel count.
    pts = []
    faces = []
    owner = []
    idx = 0
    for i in range(12):
        x0 = i * 2e-5
        pts.extend([[x0, 0.0, 0.0], [x0 + 1e-5, 0.0, 0.0], [x0, 1e-5, 0.0], [x0, 0.0, 1e-5]])
        faces.extend([[idx, idx + 1, idx + 2], [idx, idx + 2, idx + 3], [idx, idx + 3, idx + 1], [idx + 1, idx + 3, idx + 2]])
        owner.extend([i, i, i, i])
        idx += 4
    # Add one giant 10 m cell
    pts.extend([[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [0.0, 10.0, 0.0], [0.0, 0.0, 10.0]])
    faces.extend([[idx, idx + 1, idx + 2], [idx, idx + 2, idx + 3], [idx, idx + 3, idx + 1], [idx + 1, idx + 3, idx + 2]])
    owner.extend([12, 12, 12, 12])
    mesh = {
        "points": np.array(pts, dtype=float),
        "faces": faces,
        "owner": np.array(owner, dtype=np.int64),
        "neighbour": np.empty(0, dtype=np.int64),
        "patches": {"inlet": (0, 48), "outlet": (48, 4)},
    }
    bnd = boundary_of(mesh)
    assert len(bnd.keys) <= 5_000_000
    hit_pts, hit_tris = bnd.hits(np.array([[5.0, 0.0, 0.0]]))
    assert set(hit_pts.tolist()) == {0} and len(hit_tris) == 2


@pytest.mark.parametrize("bad_time", [" 1 ", "1\n", "\t1", True, False, "1_0", 1])
def test_field_path_rejects_whitespace_boolean_or_invalid_time(flow, bad_time):
    case, _ = flow
    with pytest.raises(streamline_case.VelocityError, match="VELOCITY_TIME_INVALID"):
        streamline_case._field_path(case, bad_time)  # type: ignore[arg-type]


def test_read_track_vtp_rejects_zero_lines_with_positive_points(tmp_path):
    data = (FIXTURE / "tracks.vtp").read_bytes()
    broken = tmp_path / "zero_lines.vtp"
    broken.write_bytes(data.replace(b"NumberOfLines='3'", b"NumberOfLines='0'"))
    with pytest.raises(TrackReadingError, match="TRACK_FILE_INVALID"):
        read_track_vtp(broken)


def test_ray_results_empty_seeds_with_nonempty_raw_raises_ray_without_seed():
    raw = rays([[0.03, 0.02, 0.02], [0.0, 0.02, 0.02]])
    with pytest.raises(LightRayError, match="RAY_WITHOUT_SEED"):
        ray_results(raw, np.empty((0, 3), dtype=float), BOUNDARY, ["inlet"])
