"""Bounded generic mesh run with fake pinned tools (spec 478); real-tool proof is separate."""

from pathlib import Path
from threading import Event

import pytest

from app.modules.bluecad.cfd_pipe import snappy_execution
from app.modules.bluecad.cfd_pipe.mesh_limits import GIB, HostReadings, admit_mesh_limits
from app.modules.bluecad.cfd_pipe.snappy_settings import admit_mesh_settings
from app.modules.bluecad.registry import ToolRunResult
from tests.test_478_mesh_location import region

HOST = HostReadings(64 * GIB, 500 * GIB, 1000 * GIB, "2026-12-09T00:00:00+00:00", "test", "test")
OK_CHECK = "Create mesh for time = 2\n\nMesh stats\n    cells:            5000\n\nMesh OK.\n"


def boundary(faces: dict[str, int]) -> str:
    body = "".join(f"    {name}\n    {{\n        type wall;\n        nFaces {count};\n        startFace 9;\n    }}\n"
                   for name, count in faces.items())
    return f"FoamFile\n{{\n    object boundary;\n}}\n\n{len(faces)}\n(\n{body})\n"


FACES = {"background": 0, "inlet": 40, "outlet": 40, "walls": 160, "body_wall": 120}


class FakeTools:
    def __init__(self, faces=None, snappy_log="Writing mesh to time 1\nWriting mesh to time 2\n"
                 "Finished meshing without any errors\n", final=True, check=OK_CHECK, results=None, pins=None):
        self.faces, self.snappy_log, self.final, self.check = faces or FACES, snappy_log, final, check
        self.results, self.pins = results or {}, pins or {}
        self.calls: list[tuple[str, list[str], float]] = []
        self.reading = {"status": "agrees", "reasons": []}

    def read(self, region, polymesh, bands):
        assert polymesh.name == "polyMesh" and polymesh.parent.name == "2"
        return self.reading

    def resolve(self, tool_id, registry_path):
        return {"version_pin": self.pins.get(tool_id, "v2412")}

    def run(self, tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        self.calls.append((tool_id, list(args), limits.wall_seconds))
        assert limits.wall_seconds <= timeout and limits.disk_path == cwd
        if tool_id in self.results:
            return self.results[tool_id]
        if tool_id == "openfoam_surfacecheck":
            return ToolRunResult(0, "Checking self-intersection.\nSurface is not self-intersecting\n", "")
        if tool_id == "openfoam_snappyhexmesh":
            for time in ("1", "2") if self.final else ("1",):
                mesh = Path(cwd) / time / "polyMesh"
                mesh.mkdir(parents=True)
                for name in snappy_execution.POLYMESH_FILES:
                    (mesh / name).write_text(boundary(self.faces) if name == "boundary" else name)
            return ToolRunResult(0, self.snappy_log, "")
        if tool_id == "openfoam_checkmesh":
            return ToolRunResult(0, self.check, "")
        return ToolRunResult(0, "done", "")


def run(monkeypatch, tmp_path, tools: FakeTools, settings=None, limits=None):
    monkeypatch.setattr(snappy_execution, "resolve_tool", tools.resolve)
    monkeypatch.setattr(snappy_execution, "run_tool", tools.run)
    monkeypatch.setattr(snappy_execution, "read_mesh_against_cad", tools.read)
    return snappy_execution.run_snappy_mesh(
        region(), settings or admit_mesh_settings(None, None), limits or admit_mesh_limits(None, None, HOST),
        tmp_path / "case")


def test_runs_the_five_tools_in_order_and_records_the_mesh(monkeypatch, tmp_path: Path) -> None:
    tools = FakeTools()
    result = run(monkeypatch, tmp_path, tools)
    assert result.status == "meshed", result.reasons
    order = [call[0] for call in tools.calls]
    assert order == ["openfoam_surfacecheck"] * 4 + ["openfoam_blockmesh", "openfoam_surfacefeatureextract",
                                                     "openfoam_snappyhexmesh", "openfoam_checkmesh"]
    assert tools.calls[-1][1][-5:] == ["-time", "2", "-allGeometry", "-allTopology", "-meshQuality"]
    assert "-overwrite" not in tools.calls[-2][1]
    assert all(call[2] <= 3600 for call in tools.calls)
    assert result.cells == 5000 and result.patch_faces == FACES
    assert set(result.polymesh_sha256) == set(snappy_execution.POLYMESH_FILES)
    assert result.coverage["disabled_checks"] == ["minArea", "minTriangleTwist", "minEdgeLength"]
    assert result.coverage["independent_cad_reading"] == {"status": "agrees", "reasons": []}
    assert {"system/snappyHexMeshDict", "system/meshQualityDict", "constant/triSurface/body_wall.stl"} <= set(result.files)
    assert result.location is not None and result.location["origin"] == "lattice"
    assert result.settings["sources"]["blocks"] == "default"
    assert (tmp_path / "case" / "snappyHexMesh.log").read_text().endswith("without any errors\n")


def test_a_leak_into_the_background_refuses(monkeypatch, tmp_path: Path) -> None:
    result = run(monkeypatch, tmp_path, FakeTools(faces={**FACES, "background": 12}))
    assert result.status == "refused" and "background patch has 12 faces" in result.reasons[0]


def test_a_mapped_patch_without_faces_refuses(monkeypatch, tmp_path: Path) -> None:
    result = run(monkeypatch, tmp_path, FakeTools(faces={**FACES, "body_wall": 0}))
    assert result.reasons == ("patch body_wall has no faces",)


@pytest.mark.parametrize(
    ("tools", "reason"),
    [
        (FakeTools(snappy_log="Writing mesh to time 1\n", final=False), "did not report"),
        (FakeTools(snappy_log="Writing mesh to time 1\nFinished meshing without any errors\n", final=False),
         "last wrote time 1"),
    ],
)
def test_a_partial_snappy_mesh_never_reaches_checkmesh(monkeypatch, tmp_path: Path, tools, reason) -> None:
    result = run(monkeypatch, tmp_path, tools)
    assert result.status == "refused" and reason in result.reasons[0]
    assert any("2/polyMesh lacks" in item for item in result.reasons)
    assert "openfoam_checkmesh" not in [call[0] for call in tools.calls]


def test_a_limit_stops_the_run_and_is_reported(monkeypatch, tmp_path: Path) -> None:
    fired = {"name": "memory_bytes", "value": 6 * GIB, "measured": 7 * GIB}
    tools = FakeTools(results={"openfoam_snappyhexmesh": ToolRunResult(137, "", "", code="LIMIT", limit=fired)})
    result = run(monkeypatch, tmp_path, tools)
    assert result.reasons == ("openfoam_snappyhexmesh: LIMIT",) and result.limit == fired
    assert tools.calls[-1][0] == "openfoam_snappyhexmesh"


def test_self_intersection_not_excluded_refuses(monkeypatch, tmp_path: Path) -> None:
    tools = FakeTools(results={"openfoam_surfacecheck": ToolRunResult(0, "Surface is self-intersecting at 3 locations", "")})
    result = run(monkeypatch, tmp_path, tools)
    assert result.reasons == ("surfaceCheck.inlet: self-intersection not excluded",)
    assert len(tools.calls) == 1


def test_failed_checks_and_cell_limit_refuse(monkeypatch, tmp_path: Path) -> None:
    check = "Create mesh for time = 2\n    cells:            5000\n ***Zero or negative cell volume detected.\nFailed 1 mesh checks.\n"
    limits = admit_mesh_limits({"cell_limit": 4000}, {"cell_limit": "user"}, HOST)
    settings = admit_mesh_settings({"maxGlobalCells": 4000}, {"maxGlobalCells": "user"})
    result = run(monkeypatch, tmp_path, FakeTools(check=check), settings, limits)
    assert result.reasons[0] == "checkMesh failed 1 checks"
    assert "above the cell limit of 4000" in result.reasons[1]
    assert result.failed_checks == ("Zero or negative cell volume detected.",)


CONCAVE = " ***Concave cells (using face planes) found, number of cells: 931\n"


def test_concave_cells_against_face_planes_are_flagged_not_refused(monkeypatch, tmp_path: Path) -> None:
    check = f"Create mesh for time = 2\n    cells:            5000\n{CONCAVE}Failed 1 mesh checks.\n"
    result = run(monkeypatch, tmp_path, FakeTools(check=check))
    assert result.status == "meshed"
    assert result.failed_checks == ()
    assert result.flagged_checks == ("Concave cells (using face planes) found, number of cells: 931",)
    assert result.coverage["flagged_not_refused"] == ["Concave cells (using face planes)"]
    assert [run["tool"] for run in result.tool_runs][-1] == "openfoam_checkmesh"
    assert all(len(run["log_sha256"]) == 64 for run in result.tool_runs)


def test_a_failure_beside_a_flagged_check_still_refuses(monkeypatch, tmp_path: Path) -> None:
    check = (f"Create mesh for time = 2\n    cells:            5000\n{CONCAVE}"
             " ***Zero or negative cell volume detected.\nFailed 2 mesh checks.\n")
    result = run(monkeypatch, tmp_path, FakeTools(check=check))
    assert result.reasons == ("checkMesh failed 2 checks",)
    assert result.failed_checks == ("Zero or negative cell volume detected.",)
    unlisted = f"Create mesh for time = 2\n    cells:            5000\n{CONCAVE}Failed 2 mesh checks.\n"
    assert run(monkeypatch, tmp_path / "b", FakeTools(check=unlisted)).reasons == ("checkMesh failed 2 checks",)


def test_a_disagreeing_independent_reading_refuses(monkeypatch, tmp_path: Path) -> None:
    tools = FakeTools()
    tools.reading = {"status": "refused", "reasons": ["patch body_wall has no faces"]}
    result = run(monkeypatch, tmp_path, tools)
    assert result.reasons == ("independent reading: patch body_wall has no faces",)
    assert result.coverage["independent_cad_reading"] == tools.reading


def test_a_process_left_in_the_session_refuses(monkeypatch, tmp_path: Path) -> None:
    left = ToolRunResult(0, "done", "", survivors=(4242,))
    result = run(monkeypatch, tmp_path, FakeTools(results={"openfoam_blockmesh": left}))
    assert result.reasons == ("openfoam_blockmesh: processes 4242 were left in its session",)
    assert result.tool_runs[-1]["survivors"] == [4242]


def test_checkmesh_reading_another_time_refuses(monkeypatch, tmp_path: Path) -> None:
    result = run(monkeypatch, tmp_path, FakeTools(check=OK_CHECK.replace("time = 2", "time = 1")))
    assert result.reasons == ("checkMesh did not read time 2",)


def test_preflight_and_pins_refuse_before_writing(monkeypatch, tmp_path: Path) -> None:
    limits = admit_mesh_limits({"cell_limit": 1000}, {"cell_limit": "user"}, HOST)
    tools = FakeTools()
    result = run(monkeypatch, tmp_path, tools, limits=limits)
    assert result.status == "refused" and "background mesh has 3840 cells" in result.reasons[0]
    assert not (tmp_path / "case").exists() and not tools.calls
    result = run(monkeypatch, tmp_path, FakeTools(pins={"openfoam_snappyhexmesh": "v2506"}))
    assert result.reasons == ("mesh tools have different OpenFOAM version pins",)
    assert not (tmp_path / "case").exists()


def test_a_stop_between_tools_launches_no_further_tool(monkeypatch, tmp_path: Path) -> None:
    cancel = Event()
    tools = FakeTools()
    original = tools.run

    def run_then_stop(tool_id, *args, **kwargs):
        result = original(tool_id, *args, **kwargs)
        if tool_id == "openfoam_blockmesh":
            cancel.set()
        return result

    monkeypatch.setattr(snappy_execution, "resolve_tool", tools.resolve)
    monkeypatch.setattr(snappy_execution, "run_tool", run_then_stop)
    result = snappy_execution.run_snappy_mesh(region(), admit_mesh_settings(None, None),
                                              admit_mesh_limits(None, None, HOST), tmp_path / "case", cancel=cancel)
    assert result.status == "refused" and result.reasons == ("stopped before openfoam_surfacefeatureextract",)
    assert [call[0] for call in tools.calls][-1] == "openfoam_blockmesh"
