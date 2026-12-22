"""Spec 503 real validation (criterion 8): Case A and Case B on an installed Linux FreeCAD, bands fixed in the spec.

Skipped only when no FreeCAD runtime, ccx or gmsh is configured. Never skipped for a failure. Not run in CI.

UNFINISHED and never executed (no FreeCAD here): the probe test and Case A scaffold need a real run to debug; Case A expects a
Materials Library card `steel_a` (E 200 GPa, nu 0.3, density 7850) to exist; Case B (tube, self-weight) is not written yet.
"""

from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

import pytest

from app.modules.bluecad.freecad_fem import execution
from app.modules.bluecad.freecad_fem import service as fem_service

try:
    _RUNTIME = execution.resolve_runtime()
    _TOOLS = execution.resolve_tools()
    _REASON = None
except execution.FemExecutionError as exc:
    _REASON = f"{exc.code}: no usable Linux FreeCAD runtime with registry ccx and gmsh is configured"

pytestmark = pytest.mark.skipif(_REASON is not None, reason=_REASON or "")

GENERATOR = textwrap.dedent(
    """
    import sys, FreeCAD, Part
    kind, out = sys.argv[1], sys.argv[2]
    doc = FreeCAD.newDocument("Case")
    if kind == "A":
        shape = Part.makeBox(200, 10, 10)
    else:
        outer = Part.makeCylinder(30, 1000, FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(1, 0, 0))
        shape = outer.cut(Part.makeCylinder(27, 1000, FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(1, 0, 0)))
    feature = doc.addObject("Part::Feature", "Beam")
    feature.Shape = shape
    doc.recompute()
    doc.saveAs(out)
    """
)


def _register(tmp_path: Path, kind: str) -> str:
    import hashlib

    from app.core.paths import build_paths

    script = tmp_path / "generate_case.py"
    script.write_text(GENERATOR, encoding="utf-8")
    out = tmp_path / f"case_{kind}.FCStd"
    subprocess.run([str(_RUNTIME[0]), str(script), kind, str(out)], check=True, timeout=300)  # noqa: S603
    body = out.read_bytes()
    digest = hashlib.sha256(body).hexdigest()
    source = build_paths().bluecad_freecad_source_file("main", digest)
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(body)
    return digest


def _end_faces(inspected: dict) -> tuple[dict, dict]:
    planar = [f for f in inspected["faces"] if f["normal"] and abs(f["normal"][0]) > 0.99]
    return min(planar, key=lambda f: f["centroid_mm"][0]), max(planar, key=lambda f: f["centroid_mm"][0])


def test_probe_drift_check_passes_on_the_installed_version(tmp_path: Path) -> None:
    from app.modules.bluecad.freecad_fem import settings as fem

    run_dir = tmp_path / "probe"
    run_dir.mkdir()
    job = execution.build_job("probe", object_name=None, overrides=[])
    result = execution.run_worker("probe", run_dir, job, execution.make_limits(run_dir, 120), _RUNTIME[0])
    assert result["ok"], result.get("error")
    assert result["contract_ok"], result["property_drift"]
    for prop, choices in (("Fem::FemMeshGmsh.Algorithm2D", fem.ALGORITHMS_2D), ("Fem::FemMeshGmsh.Algorithm3D", fem.ALGORITHMS_3D),
                          ("Fem::SolverCcxTools.MatrixSolverType", fem.MATRIX_SOLVERS)):
        assert set(choices) <= set(result["enumerations"][prop])


def _ladder(digest: str, lengths: list[float], base: dict) -> list[dict]:
    out = []
    for length in lengths:
        fem_service.put_setup("main", digest, {**base, "mesh_max_length_mm": length, "mesh_element_order": 2}, "user")
        record = fem_service.start_run("main", digest, "Beam", None, "user")
        assert record["status"] == "completed", record["errors"]
        out.append(record)
    return out


def test_case_a_end_loaded_cantilever_bands(tmp_path: Path) -> None:
    digest = _register(tmp_path, "A")
    inspected = fem_service.inspect_part("main", digest, "Beam", None, "user")
    clamp, tip = _end_faces(inspected)
    ref = lambda f: {"face": f["face"], "area_mm2": f["area_mm2"], "centroid_mm": f["centroid_mm"], "normal": f["normal"]}  # noqa: E731
    base = {"material_id": "steel_a", "fixed": [{"faces": [ref(clamp)]}],
            "forces": [{"faces": [ref(tip)], "magnitude_n": 100.0, "direction": [0, 0, -1]}]}
    runs = _ladder(digest, [5.0, 2.5, 1.25], base)
    tips = [r["results"]["max_displacement"]["value_mm"] for r in runs]
    assert abs(tips[-1] - 1.603) / 1.603 <= 0.02
    assert abs(tips[-1] - tips[-2]) / tips[-1] < 0.01
    assert runs[-1]["results"]["equilibrium"]["residual_relative"] <= 1e-3
