"""Spec 503 real validation (criterion 8): Case A and Case B on an installed Linux FreeCAD, bands fixed in the spec.

Skipped only when no FreeCAD runtime, ccx or gmsh is configured. Never skipped for a failure. Not run in CI.
Configure with JARVISOS_FREECAD_PYTHON_PATH, JARVISOS_FREECAD_PYTHON_SHA256 and an operator tool registry
(JARVISOS_BLUECAD_TOOL_REGISTRY) holding hash-pinned `gmsh` and `calculix` entries. When JARVISOS_503_EVIDENCE_DIR is set,
the run records and the band tables are written there, also when a band is missed.

Mid-span stress is judged on every outer-fibre node within one finest element length of mid-span, each against the closed
form at its own position; the worst deviation is the measured value.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import textwrap
from pathlib import Path
from typing import Any

import pytest

from app.core.bootstrap import initialize_storage
from app.core.database import open_sqlite_connection
from app.core.paths import build_paths
from app.modules.bluecad.fem_adapter import solve_static_analysis
from app.modules.bluecad.fem_adapter_base import _parse_native_frd
from app.modules.bluecad.fem_verification_battery import cantilever_spec
from app.modules.bluecad.freecad_fem import execution, results
from app.modules.bluecad.freecad_fem import service as fem_service
from app.modules.bluecad.freecad_fem import settings as fem
from app.modules.bluecad.mesh_adapter import mesh_analysis_spec
from app.modules.materials import service as materials_service
from app.modules.materials.models import MaterialCreateRequest

try:
    _RUNTIME = execution.resolve_runtime()
    _TOOLS = execution.resolve_tools()
    _REASON = None
except execution.FemExecutionError as exc:
    _REASON = f"{exc.code}: no usable Linux FreeCAD runtime with registry ccx and gmsh is configured"

pytestmark = pytest.mark.skipif(_REASON is not None, reason=_REASON or "")

FIXTURES = Path(__file__).parent / "bluecad" / "fixtures" / "fem_verification" / "cantilever"
MATERIAL_ID = "steel-503-validation"

GENERATOR = textwrap.dedent(
    """
    import sys, FreeCAD, Part
    kind, out = sys.argv[1], sys.argv[2]
    doc = FreeCAD.newDocument("Case")
    if kind == "A":
        shape = Part.makeBox(200, 10, 10)
    else:
        axis = FreeCAD.Vector(1, 0, 0)
        outer = Part.makeCylinder(30, 1000, FreeCAD.Vector(0, 0, 0), axis)
        shape = outer.cut(Part.makeCylinder(27, 1000, FreeCAD.Vector(0, 0, 0), axis))
    feature = doc.addObject("Part::Feature", "Beam")
    feature.Shape = shape
    doc.recompute()
    doc.saveAs(out)
    """
)


@pytest.fixture
def steel() -> None:
    initialize_storage(seed_default=True)
    properties = [{"key": key, "label": key, "value": value, "unit": unit, "source": "spec 503 validation case"}
                  for key, value, unit in (("youngs_modulus", 2.0e11, "Pa"), ("poisson_ratio", 0.3, "1"), ("density", 7850.0, "kg/m3"))]
    with open_sqlite_connection() as connection:
        workspace = materials_service.resolve_materials_workspace_id(connection, "main")
        materials_service.create_material(connection, workspace,
                                          MaterialCreateRequest(material_id=MATERIAL_ID, name="Steel 503", properties=properties))


def _evidence(name: str, payload: Any) -> None:
    target = os.environ.get("JARVISOS_503_EVIDENCE_DIR")
    if target:
        Path(target).mkdir(parents=True, exist_ok=True)
        (Path(target) / name).write_text(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def _register(tmp_path: Path, kind: str) -> str:
    script = tmp_path / "generate_case.py"
    script.write_text(GENERATOR, encoding="utf-8")
    out = tmp_path / f"case_{kind}.FCStd"
    subprocess.run([str(_RUNTIME[0]), str(script), kind, str(out)], check=True, timeout=300, cwd=tmp_path,  # noqa: S603
                   env=execution._env(tmp_path, _RUNTIME[0]))
    body = out.read_bytes()
    digest = hashlib.sha256(body).hexdigest()
    source = build_paths().bluecad_freecad_source_file("main", digest)
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(body)
    return digest


def _make(tmp_path: Path, name: str, body: str) -> str:
    """Register a part built by ``body`` (FreeCAD Python working on ``doc``)."""
    script, out = tmp_path / f"{name}.py", tmp_path / f"{name}.FCStd"
    script.write_text("import sys, FreeCAD, Part\ndoc = FreeCAD.newDocument('Case')\n" + textwrap.dedent(body)
                      + "\ndoc.recompute()\ndoc.saveAs(sys.argv[1])\n", encoding="utf-8")
    subprocess.run([str(_RUNTIME[0]), str(script), str(out)], check=True, timeout=300, cwd=tmp_path,  # noqa: S603
                   env=execution._env(tmp_path, _RUNTIME[0]))
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    source = build_paths().bluecad_freecad_source_file("main", digest)
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(out.read_bytes())
    return digest


BOX = "f = doc.addObject('Part::Feature', 'Beam'); f.Shape = Part.makeBox(100, 20, 20)"


def _face_at(inspected: dict, axis: int, value: float) -> dict:
    face = next(f for f in inspected["faces"] if f["normal"] and abs(f["normal"][axis]) > 0.99
                and abs(f["centroid_mm"][axis] - value) < 1e-6)
    return {k: face[k] for k in ("face", "area_mm2", "centroid_mm", "normal")}


def _analyse(digest: str, patch: dict, object_name: str | None = None) -> dict:
    base = {"material_id": MATERIAL_ID, "fixed": [], "forces": [], "pressures": [], "self_weight_enabled": False,
            "mesh_max_length_mm": 10.0, "mesh_element_order": 2}
    fem_service.put_setup("main", digest, {**base, **patch}, "user")
    record = fem_service.start_run("main", digest, object_name, None, "user")
    assert record["status"] == "completed", (record["errors"], record["log"][-3000:])
    return record


@pytest.mark.parametrize("load", ["weight h=10", "weight h=5", "force", "pressure", "two supports", "curved support"])
def test_reactions_balance_when_the_load_acts_on_support_nodes(tmp_path: Path, steel: None, load: str) -> None:
    curved = load == "curved support"
    digest = _make(tmp_path, "part", "f = doc.addObject('Part::Feature', 'Beam'); f.Shape = Part.makeCylinder(10, 40)" if curved else BOX)
    inspected = fem_service.inspect_part("main", digest, None, None, "user")
    if curved:  # clamped on the curved side and one end: curved second-order elements and faces carry support nodes
        side = next(f for f in inspected["faces"] if f["surface"] == "Cylinder")
        patch = {"fixed": [{"faces": [{k: side[k] for k in ("face", "area_mm2", "centroid_mm")}]}],
                 "self_weight_enabled": True, "mesh_max_length_mm": 5.0,
                 "pressures": [{"faces": [_face_at(inspected, 2, 40.0)], "magnitude_mpa": 1.0}]}
    else:
        clamp, top = _face_at(inspected, 0, 0.0), _face_at(inspected, 2, 20.0)
        patch = {"fixed": [{"faces": [clamp]}]}
        if load.startswith("weight"):
            patch |= {"self_weight_enabled": True, "mesh_max_length_mm": float(load.split("=")[1])}
        elif load == "force":
            patch["forces"] = [{"faces": [top], "magnitude_n": 1000.0, "direction": [0, 0, -1]}]
        elif load == "pressure":
            patch["pressures"] = [{"faces": [top], "magnitude_mpa": 1.0}]
        else:  # two fixed faces that share an edge
            patch = {"fixed": [{"faces": [clamp]}, {"faces": [_face_at(inspected, 2, 0.0)]}],
                     "pressures": [{"faces": [top], "magnitude_mpa": 1.0}], "self_weight_enabled": True}
    res = _analyse(digest, patch)["results"]
    assert res["equilibrium"]["status"] == "ok" and res["equilibrium"]["residual_relative"] < 1e-3, res["equilibrium"]
    if load == "two supports":
        assert res["reactions"]["per_constraint"][1]["shared_nodes_counted_earlier"] > 0


CONTAINERS = """
    f = doc.addObject('Part::Box', 'Beam'); f.Length, f.Width, f.Height = 100, 20, 20
    f.Placement.Base = FreeCAD.Vector(5, 0, 0)
    inner = doc.addObject('App::Part', 'Inner'); inner.addObject(f)
    inner.Placement = FreeCAD.Placement(FreeCAD.Vector(10, 20, 30), FreeCAD.Rotation(FreeCAD.Vector(0, 1, 0), 90))
    outer = doc.addObject('App::Part', 'Outer'); outer.addObject(inner)
    outer.Placement = FreeCAD.Placement(FreeCAD.Vector(0, 0, 7), FreeCAD.Rotation(FreeCAD.Vector(0, 0, 1), 30))
"""


FOLDER = BOX + "; folder = doc.addObject('App::DocumentObjectGroup', 'Folder'); folder.addObject(f)"
LINKED = BOX + """
link = doc.addObject('App::Link', 'Instance'); link.LinkedObject = f
holder = doc.addObject('App::Part', 'Holder'); holder.addObject(link)
link.Placement = FreeCAD.Placement(FreeCAD.Vector(200, 0, 0), FreeCAD.Rotation(FreeCAD.Vector(0, 0, 1), 90))
holder.Placement.Base = FreeCAD.Vector(0, 0, 500)
"""


@pytest.mark.parametrize(("body", "solid", "end", "centre"), [
    (FOLDER, "Beam", (0, 0.0), [0.0, 10.0, 10.0]),
    (LINKED, "Instance", (1, 0.0), [190.0, 0.0, 510.0]),
], ids=["plain folder", "link in a placed part"])
def test_a_solid_in_a_folder_or_behind_a_link_runs_where_freecad_shows_it(
        tmp_path: Path, steel: None, body: str, solid: str, end: tuple[int, float], centre: list[float]) -> None:
    digest = _make(tmp_path, "indirect", body)
    inspected = fem_service.inspect_part("main", digest, None, None, "user")
    assert inspected["object"] == solid
    clamp = _face_at(inspected, *end)
    assert clamp["centroid_mm"] == pytest.approx(centre, abs=1e-6)
    far = _face_at(inspected, end[0], 100.0)
    record = _analyse(digest, {"fixed": [{"faces": [clamp]}],
                               "forces": [{"faces": [far], "magnitude_n": 100.0, "direction": [0, 0, -1]}]})
    assert record["results"]["equilibrium"]["status"] == "ok", record["results"]["equilibrium"]


def test_a_solid_inside_containers_is_inspected_and_run_where_freecad_places_it(tmp_path: Path, steel: None) -> None:
    digest = _make(tmp_path, "contained", CONTAINERS)
    inspected = fem_service.inspect_part("main", digest, None, None, "user")
    # FreeCAD's own global shape of the outermost container, computed independently of the worker
    truth = tmp_path / "truth.py"
    truth.write_text(
        "import sys, json, FreeCAD, Part\n"
        "doc = FreeCAD.openDocument(sys.argv[1])\n"
        "shape = Part.getShape(doc.getObject('Outer'))\n"
        "faces = [{'area': f.Area, 'centroid': list(f.CenterOfMass)} for f in shape.Faces]\n"
        "open(sys.argv[2], 'w').write(json.dumps({'volume': shape.Volume, 'centroid': list(shape.Solids[0].CenterOfMass),"
        " 'faces': faces}))\n", encoding="utf-8")
    subprocess.run([str(_RUNTIME[0]), str(truth), str(tmp_path / "contained.FCStd"), str(tmp_path / "truth.json")],  # noqa: S603
                   check=True, timeout=300, cwd=tmp_path, env=execution._env(tmp_path, _RUNTIME[0]))
    real = json.loads((tmp_path / "truth.json").read_text(encoding="utf-8"))
    assert inspected["object"] == "Beam" and inspected["volume_mm3"] == pytest.approx(real["volume"])
    for face, expected in zip(inspected["faces"], real["faces"], strict=True):
        assert face["area_mm2"] == pytest.approx(expected["area"])
        assert face["centroid_mm"] == pytest.approx(expected["centroid"], abs=1e-6)

    # clamp one end, push 1 MPa on a long side face: the resultant follows the rotated face normal
    ends = sorted((f for f in inspected["faces"] if f["area_mm2"] < 500), key=lambda f: f["face"])
    side = next(f for f in inspected["faces"] if f["area_mm2"] > 500)
    keys = ("face", "area_mm2", "centroid_mm", "normal")
    record = _analyse(digest, {"fixed": [{"faces": [{k: ends[0][k] for k in keys}]}],
                               "pressures": [{"faces": [{k: side[k] for k in keys}], "magnitude_mpa": 1.0}]})
    res = record["results"]
    assert res["equilibrium"]["applied_force_n"] == pytest.approx([-2000.0 * n for n in side["normal"]], abs=1e-6)
    assert res["equilibrium"]["status"] == "ok", res["equilibrium"]
    nodes, _ = _fields(record)
    centre = [sum(c) / len(nodes) for c in zip(*nodes.values(), strict=True)]
    assert centre == pytest.approx(real["centroid"], abs=0.5)


def test_a_part_that_already_holds_a_fem_mesh_is_inspected_and_run(tmp_path: Path, steel: None) -> None:
    for name, body in (("plain", BOX), ("contained", CONTAINERS)):
        digest = _make(tmp_path, name, body)
        first = fem_service.inspect_part("main", digest, None, None, "user")
        keys = ("face", "area_mm2", "centroid_mm", "normal")
        ends = [{k: f[k] for k in keys} for f in first["faces"] if f["area_mm2"] < 500]
        setup = {"fixed": [{"faces": [ends[0]]}], "pressures": [{"faces": [ends[1]], "magnitude_mpa": 1.0}]}
        record = _analyse(digest, setup)
        analysis = build_paths().bluecad_freecad_fem_dir("main") / "runs" / record["run_id"] / record["analysis_file"]
        again = hashlib.sha256(analysis.read_bytes()).hexdigest()
        source = build_paths().bluecad_freecad_source_file("main", again)
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(analysis.read_bytes())
        inspected = fem_service.inspect_part("main", again, None, None, "user")
        assert inspected["object"] == "Beam" and inspected["volume_mm3"] == pytest.approx(40000.0)
        rerun = _analyse(again, setup)
        assert rerun["results"]["max_displacement"]["value_mm"] == pytest.approx(
            record["results"]["max_displacement"]["value_mm"], rel=0.05)


def test_gmsh_works_in_the_run_directory_with_the_chosen_threads_and_is_logged(tmp_path: Path, steel: None) -> None:
    digest = _make(tmp_path, "part", BOX)
    inspected = fem_service.inspect_part("main", digest, None, None, "user")
    record = _analyse(digest, {"fixed": [{"faces": [_face_at(inspected, 0, 0.0)]}], "self_weight_enabled": True})
    run_dir = build_paths().bluecad_freecad_fem_dir("main") / "runs" / record["run_id"]
    geo = (run_dir / "mesh" / "shape2mesh.geo").read_text(encoding="utf-8")
    for line in ("General.NumThreads = 1;", "Mesh.Optimize = 1;", "Mesh.OptimizeNetgen = 0;", "Mesh.HighOrderOptimize = 1;"):
        assert line in geo
    assert list((run_dir / "mesh").glob("*.brep")) and list((run_dir / "mesh").glob("*.unv"))
    assert not (run_dir / "tmp").exists()
    assert "Info    : Meshing 3D" in record["log"]


def test_an_override_of_another_unit_dimension_is_refused(tmp_path: Path, steel: None) -> None:
    digest = _make(tmp_path, "parametric", """
        sheet = doc.addObject('Spreadsheet::Sheet', 'Params')
        sheet.set('A1', '100 mm'); sheet.setAlias('A1', 'Length')
        box = doc.addObject('Part::Box', 'Beam'); box.Width = box.Height = 20
        box.setExpression('Length', 'Params.Length')
    """)
    for expression, volume in (("150 mm", 60000.0), ("150", 60000.0), ("0.3 m", 120000.0)):
        inspected = fem_service.inspect_part("main", digest, None, [{"alias": "Length", "expression": expression}], "user")
        assert inspected["volume_mm3"] == pytest.approx(volume), expression
    for expression in ("300 kg", "300 deg", "300 s"):
        with pytest.raises(execution.FemExecutionError) as refused:
            fem_service.inspect_part("main", digest, None, [{"alias": "Length", "expression": expression}], "user")
        assert refused.value.code == "FREECAD_ALIAS_UNIT_MISMATCH", expression


def _end_faces(inspected: dict) -> tuple[dict, dict]:
    planar = [f for f in inspected["faces"] if f["normal"] and abs(f["normal"][0]) > 0.99]
    low, high = min(planar, key=lambda f: f["centroid_mm"][0]), max(planar, key=lambda f: f["centroid_mm"][0])
    keys = ("face", "area_mm2", "centroid_mm", "normal")
    return {k: low[k] for k in keys}, {k: high[k] for k in keys}


def _ladder(digest: str, lengths: list[float], base: dict) -> list[dict]:
    out = []
    for length in lengths:
        fem_service.put_setup("main", digest, {**base, "mesh_max_length_mm": length, "mesh_element_order": 2}, "user")
        record = fem_service.start_run("main", digest, "Beam", None, "user")
        _evidence(f"run_{record['run_id']}_h{length:g}.json", record)
        assert record["status"] == "completed", (record["errors"], record["log"][-3000:])
        out.append(record)
    return out


def _fields(record: dict) -> tuple[dict, dict]:
    solver = build_paths().bluecad_freecad_fem_dir("main") / "runs" / record["run_id"] / "solver"
    (frd,) = solver.glob("*.frd")
    text = frd.read_text(encoding="utf-8", errors="replace")
    _, stress = _parse_native_frd(text, strict_static=True)
    return results.parse_frd_nodes(text), stress


def _axial_stress_check(record: dict, mid_x: float, window: float, on_outer_fibre, expected) -> dict:
    nodes, stress = _fields(record)
    samples = [(expected(p), stress[n][0]) for n, p in nodes.items() if abs(p[0] - mid_x) <= window and on_outer_fibre(p)]
    assert any(e > 0 for e, _ in samples) and any(e < 0 for e, _ in samples), "outer fibre is not sampled on both sides"
    deviations = [abs(measured - exact) / abs(exact) for exact, measured in samples]
    ratios = [measured / exact for exact, measured in samples]
    return {"nodes": len(samples), "worst_deviation": max(deviations), "mean_ratio": sum(ratios) / len(ratios),
            "min_ratio": min(ratios), "max_ratio": max(ratios)}


def _summary(length: float, record: dict) -> dict:
    res = record["results"]
    return {"h_mm": length, "run_id": record["run_id"], "nodes": res["mesh"]["nodes"], "tetrahedra": res["mesh"]["volumes"],
            "min_quality": res["mesh"]["min_quality"], "max_displacement_mm": res["max_displacement"]["value_mm"],
            "max_von_mises_mpa": res["max_von_mises"]["value_mpa"], "reaction_force_n": res["reactions"]["total_force_n"],
            "equilibrium_residual": res["equilibrium"]["residual_relative"], "verdict": record["verdict"]}


def _band(quantity: str, measured: Any, limit: str, ok: bool) -> dict:
    return {"quantity": quantity, "measured": measured, "band": limit, "pass": bool(ok)}


def _common_bands(runs: list[dict], target_mm: float, tolerance: float) -> list[dict]:
    tips = [r["results"]["max_displacement"]["value_mm"] for r in runs]
    deviation = (tips[-1] - target_mm) / target_mm
    change = abs(tips[-1] - tips[-2]) / tips[-1]
    steps = [b - a for a, b in zip(tips, tips[1:], strict=False)]
    return [
        _band(f"tip displacement, finest mesh vs {target_mm} mm (relative)", deviation, f"+-{tolerance}", abs(deviation) <= tolerance),
        _band("change between the two finest meshes (relative)", change, "< 0.01", change < 0.01),
        _band("tip displacement over h, h/2, h/4 (mm)", tips, "monotonic", all(s >= 0 for s in steps) or all(s <= 0 for s in steps)),
    ]


def _assert_bands(bands: list[dict]) -> None:
    missed = [b for b in bands if not b["pass"]]
    assert not missed, json.dumps(missed, indent=2)


def test_probe_drift_check_passes_on_the_installed_version(tmp_path: Path) -> None:
    initialize_storage(seed_default=True)
    run_dir = tmp_path / "probe"
    run_dir.mkdir()
    job = execution.build_job("probe", object_name=None, overrides=[])
    result = execution.run_worker("probe", run_dir, job, execution.make_limits(run_dir, 120), _RUNTIME[0])
    assert result["ok"], result.get("error")
    result.pop("_log", None)
    result.pop("_usage", None)
    _evidence("probe.json", result)
    assert result["contract_ok"], result["property_drift"]
    for prop, choices in (("Fem::FemMeshGmsh.Algorithm2D", fem.ALGORITHMS_2D), ("Fem::FemMeshGmsh.Algorithm3D", fem.ALGORITHMS_3D),
                          ("Fem::SolverCcxTools.MatrixSolverType", fem.MATRIX_SOLVERS)):
        assert set(choices) <= set(result["enumerations"][prop]), prop


def test_case_a_end_loaded_cantilever_bands(tmp_path: Path, steel: None) -> None:
    digest = _register(tmp_path, "A")
    clamp, tip = _end_faces(fem_service.inspect_part("main", digest, "Beam", None, "user"))
    base = {"material_id": MATERIAL_ID, "fixed": [{"faces": [clamp]}],
            "forces": [{"faces": [tip], "magnitude_n": 100.0, "direction": [0, 0, -1]}]}
    lengths = [5.0, 2.5, 1.25]
    runs = _ladder(digest, lengths, base)

    # M c / I with M = F (L - x), c = 5 mm, I = b h^3 / 12; the load is -z, so the top fibre (z = 10) is in tension.
    inertia = 10.0 * 10.0 ** 3 / 12.0
    stress = [_axial_stress_check(record, 100.0, lengths[-1], lambda p: min(abs(p[2]), abs(p[2] - 10.0)) < 1e-6,
                                  lambda p: 100.0 * (200.0 - p[0]) * (p[2] - 5.0) / inertia)
              for record in runs]

    spec = cantilever_spec(FIXTURES / "model.step", FIXTURES / "manifest.json", target_size=lengths[-1], analysis_id="503-direct")
    mesh = mesh_analysis_spec(spec, tmp_path / "direct", timeout_s=900.0)
    assert mesh["verdict"] != "error" and not mesh["errors"], mesh["errors"]
    direct = solve_static_analysis(spec, mesh, tmp_path / "direct", timeout_s=900.0)
    assert direct["verdict"] == "pass", direct["errors"]
    displacement, _ = _parse_native_frd(Path(direct["artifacts"]["frd"]["path"]).read_text(encoding="utf-8"), strict_static=True)
    direct_tip = max(math.sqrt(sum(c * c for c in v)) for v in displacement.values())
    difference = abs(runs[-1]["results"]["max_displacement"]["value_mm"] - direct_tip) / direct_tip

    residual = runs[-1]["results"]["equilibrium"]["residual_relative"]
    bands = _common_bands(runs, 1.603, 0.02) + [
        _band("mid-span outer-fibre axial stress vs M c / I, finest mesh (worst relative deviation)",
              stress[-1]["worst_deviation"], "<= 0.05", stress[-1]["worst_deviation"] <= 0.05),
        _band("sum of reactions vs applied force (relative residual)", residual, "<= 0.001", residual is not None and residual <= 1e-3),
        _band(f"tip displacement vs direct solve_static_analysis ({direct_tip} mm, relative)", difference, "<= 0.02", difference <= 0.02),
    ]
    _evidence("case_a.json", {"bands": bands, "mid_span_stress": stress, "direct_tip_mm": direct_tip,
                              "ladder": [_summary(h, r) for h, r in zip(lengths, runs, strict=True)]})
    _assert_bands(bands)


def test_case_b_tube_cantilever_under_self_weight_bands(tmp_path: Path, steel: None) -> None:
    digest = _register(tmp_path, "B")
    clamp, _ = _end_faces(fem_service.inspect_part("main", digest, "Beam", None, "user"))
    base = {"material_id": MATERIAL_ID, "fixed": [{"faces": [clamp]}], "self_weight_enabled": True,
            "gravity_m_s2": [0.0, 0.0, -9.81], "solver_cpus": min(8, fem.host_cpu_ceiling()), "solver_timeout_s": 3600}
    lengths = [10.0, 5.0, 2.5]
    runs = _ladder(digest, lengths, base)

    # M(x) z / I with M = q (L - x)^2 / 2, on the outer surface within about 8 degrees of the top and bottom fibres.
    q, inertia = 0.04137, 218780.0
    stress = [_axial_stress_check(record, 500.0, lengths[-1],
                                  lambda p: abs(math.hypot(p[1], p[2]) - 30.0) < 0.01 and abs(p[2]) >= 0.99 * 30.0,
                                  lambda p: q * (1000.0 - p[0]) ** 2 / 2.0 * p[2] / inertia)
              for record in runs]

    reaction = runs[-1]["results"]["reactions"]["total_force_n"]
    off = None if reaction is None else abs(math.sqrt(sum(c * c for c in reaction)) - 41.37) / 41.37
    bands = _common_bands(runs, 0.1192, 0.03) + [
        _band("mid-span outer-fibre axial stress vs M c / I, finest mesh (worst relative deviation)",
              stress[-1]["worst_deviation"], "<= 0.05", stress[-1]["worst_deviation"] <= 0.05),
        _band("reaction sum vs 41.37 N (relative)", off, "<= 0.001", off is not None and off <= 1e-3),
    ]
    _evidence("case_b.json", {"bands": bands, "mid_span_stress": stress,
                              "ladder": [_summary(h, r) for h, r in zip(lengths, runs, strict=True)]})
    _assert_bands(bands)
