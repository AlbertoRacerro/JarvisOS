"""Fixed headless FreeCAD FEM worker (spec 503). Started by Jarvis with FreeCAD's Python runtime.

Usage: ``<freecad python> freecad_fem_worker.py <probe|inspect|run> job.json result.json``, with the run
directory as working directory. It reads data from the job and writes ``result.json``; it imports nothing
from Jarvis and executes nothing taken from the job (no free-form Python, no CalculiX cards, no Gmsh
script). Unknown job or settings fields are refused. FreeCAD is imported lazily so the module can be
loaded, and its contract tables checked, without FreeCAD installed.
"""

from __future__ import annotations

import glob
import json
import math
import os
import re
import signal
import sys
import traceback
import unicodedata

OPERATIONS = ("probe", "inspect", "run")
JOB_FIELDS = ("operation", "part", "object_name", "parameter_overrides", "settings", "material", "tools",
              "contract_properties")
# Settings the worker consumes; material_id (resolved into `material`) and solver_timeout_s (Jarvis run limit) stay in Jarvis.
ACCEPTED_SETTINGS = ("fixed", "forces", "pressures", "self_weight_enabled", "gravity_m_s2", "mesh_max_length_mm",
                     "mesh_min_length_mm", "mesh_element_order", "mesh_algorithm_2d", "mesh_algorithm_3d",
                     "solver_matrix_type", "solver_cpus")
MATERIAL_FIELDS = ("name", "youngs_modulus_mpa", "poisson_ratio", "density_tonne_mm3")
OBJECT_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
ALIAS = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
PART_NAME = "part.FCStd"
ANALYSIS_NAME = "analysis.FCStd"
WORKDIR = "solver"
MESHDIR = "mesh"  # geometry, Gmsh script and mesh of the run, kept with it
FEM_SOLID = "JarvisFemSolid"  # copy of a contained solid, placed globally, that the analysis refers to


class WorkerError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _has_control_characters(value):
    """A newline in any job string could become a live card in the CalculiX deck or a line of the Gmsh script."""
    if isinstance(value, str):
        return any(unicodedata.category(char) in ("Cc", "Zl", "Zp") for char in value)
    if isinstance(value, dict):
        return any(_has_control_characters(item) for pair in value.items() for item in pair)
    return isinstance(value, list) and any(_has_control_characters(item) for item in value)


def _load_job(path):
    with open(path, encoding="utf-8") as handle:
        job = json.load(handle)
    if not isinstance(job, dict) or set(job) - set(JOB_FIELDS):
        raise WorkerError("FREECAD_FEM_JOB_INVALID", "job holds unknown fields")
    if _has_control_characters(job):
        raise WorkerError("FREECAD_FEM_JOB_INVALID", "job strings must not hold control characters")
    if job.get("operation") not in OPERATIONS:
        raise WorkerError("FREECAD_FEM_JOB_INVALID", "unknown operation")
    if job.get("part", PART_NAME) != PART_NAME:
        raise WorkerError("FREECAD_FEM_JOB_INVALID", "part must be the run-directory copy")
    name = job.get("object_name")
    if name is not None and (not isinstance(name, str) or not OBJECT_NAME.match(name)):
        raise WorkerError("FREECAD_FEM_JOB_INVALID", "object name is not a FreeCAD identifier")
    settings = job.get("settings") or {}
    if set(settings) - set(ACCEPTED_SETTINGS):
        raise WorkerError("FREECAD_FEM_JOB_INVALID", "settings hold fields the worker does not accept")
    material = job.get("material")
    if material is not None and (not isinstance(material, dict) or set(material) - set(MATERIAL_FIELDS)):
        raise WorkerError("FREECAD_FEM_JOB_INVALID", "material holds unknown fields")
    for item in job.get("parameter_overrides") or []:
        if not isinstance(item, dict) or set(item) - {"alias", "expression", "source"} or not ALIAS.match(str(item.get("alias"))):
            raise WorkerError("FREECAD_FEM_JOB_INVALID", "parameter override is malformed")
    return job


def _freecad():
    import FreeCAD  # noqa: PLC0415 - only present in the FreeCAD runtime

    return FreeCAD


def _probe(job):
    freecad = _freecad()
    import ObjectsFem  # noqa: PLC0415

    doc = freecad.newDocument("probe")
    makers = {
        "Fem::MaterialCommon": ObjectsFem.makeMaterialSolid,
        "Fem::ConstraintFixed": ObjectsFem.makeConstraintFixed,
        "Fem::ConstraintForce": ObjectsFem.makeConstraintForce,
        "Fem::ConstraintPressure": ObjectsFem.makeConstraintPressure,
        "Fem::ConstraintSelfWeight": ObjectsFem.makeConstraintSelfWeight,
        "Fem::FemMeshGmsh": ObjectsFem.makeMeshGmsh,
        "Fem::SolverCcxTools": ObjectsFem.makeSolverCalculiXCcxTools,
    }
    missing = {}
    made = {}
    for type_name, properties in (job.get("contract_properties") or {}).items():
        maker = makers.get(type_name)
        if maker is None:
            missing[type_name] = ["<object type unknown to the worker>"]
            continue
        obj = made[type_name] = maker(doc)
        gone = [prop for prop in properties if prop not in obj.PropertiesList]
        if gone:
            missing[type_name] = gone
    enums = {}
    for type_name, prop in (("Fem::FemMeshGmsh", "Algorithm2D"), ("Fem::FemMeshGmsh", "Algorithm3D"),
                            ("Fem::FemMeshGmsh", "ElementOrder"), ("Fem::SolverCcxTools", "MatrixSolverType")):
        # keyed by the maker: FreeCAD's TypeId (e.g. a Python feature type) need not match the contract's name
        obj = made.get(type_name)
        if obj is not None and prop in obj.PropertiesList:
            enums[type_name + "." + prop] = list(obj.getEnumerationsOfProperty(prop))
    freecad.closeDocument(doc.Name)
    return {"freecad_version": ".".join(str(part) for part in freecad.Version()[:4]),
            "property_drift": missing, "enumerations": enums, "contract_ok": not missing}


def _dimension(value):
    """Unit signature of a spreadsheet value; None for a plain number or text."""
    unit = getattr(value, "Unit", None)
    signature = None if unit is None else tuple(unit.Signature)
    return signature if signature and any(signature) else None


def _open_copy(job):
    freecad = _freecad()
    if not os.path.isfile(PART_NAME):
        raise WorkerError("FREECAD_FEM_PART_MISSING", "the part copy is missing from the run directory")
    try:
        doc = freecad.openDocument(PART_NAME)
    except Exception as exc:  # FreeCAD raises generic exceptions
        raise WorkerError("FREECAD_FEM_PART_UNREADABLE", f"FreeCAD could not open the part: {exc}") from exc
    overrides = job.get("parameter_overrides") or []
    changed = []
    if overrides:
        doc.recompute()  # the values being replaced
        sheets = [obj for obj in doc.Objects if obj.TypeId == "Spreadsheet::Sheet"]
        for item in overrides:
            cell = None
            for sheet in sheets:
                cell = sheet.getCellFromAlias(item["alias"])
                if cell:
                    changed.append((item["alias"], sheet, cell, _dimension(sheet.get(cell))))
                    sheet.set(cell, item["expression"])
                    break
            if not cell:
                raise WorkerError("FREECAD_ALIAS_NOT_FOUND", "alias not found in any spreadsheet: {}".format(item["alias"]))
    doc.recompute()
    bad = [obj.Name for obj in doc.Objects if "Invalid" in obj.State or "Error" in obj.State]
    if bad:
        raise WorkerError("FREECAD_RECOMPUTE_FAILED", "recompute failed for: {}".format(", ".join(bad[:10])))
    for alias, sheet, cell, before in changed:
        after = _dimension(sheet.get(cell))
        # FreeCAD would read "300 kg" as 300 mm; a plain number takes the unit of whatever uses the parameter.
        if after is not None and after != before:
            hint = ("it is a plain number, so type a number or a formula without a unit: 120, not 120 mm "
                    "(divide a length in a formula by 1 mm)" if before is None
                    else "type a value with the same kind of unit as the current one, or a plain number")
            raise WorkerError("FREECAD_ALIAS_UNIT_MISMATCH",
                              f"the unit of the new value of {alias} does not match the one it replaces: {hint}")
    return doc


def _shape_of(obj):
    """The object's own geometry; None for a container (an App::Part or a folder only shows its children), for a
    link-array element (its ``Shape`` lacks the array's placement) and for a FEM mesh object, whose ``Shape`` is a
    link to another object."""
    shape = getattr(obj, "Shape", None)
    if not hasattr(shape, "isNull") or shape.isNull() or any(
            obj.isDerivedFrom(kind) for kind in ("App::Part", "App::DocumentObjectGroup", "App::LinkElement")):
        return None
    return shape


def _global_shape(obj):
    """The solid where FreeCAD places it, containers included: the frame Gmsh meshes it in."""
    shape = obj.Shape.copy()
    if hasattr(obj, "getGlobalPlacement"):
        shape.Placement = obj.getGlobalPlacement()
        return shape
    # An App::Link has no such method: its shape is already where it sits inside its container.
    container = obj.getParentGeoFeatureGroup()
    if container is not None:
        shape.Placement = container.getGlobalPlacement().multiply(shape.Placement)
    return shape


def _solid(doc, name):
    candidates = []
    for obj in doc.Objects:
        shape = _shape_of(obj)
        if shape is None or not shape.Solids:
            continue
        if name is not None and obj.Name != name:
            continue
        candidates.append(obj)
    if name is None:
        # an earlier run's analysis.FCStd also holds our copy of the solid: the original is the part
        candidates = [obj for obj in candidates if not obj.Name.startswith(FEM_SOLID)] or candidates
        # prefer solids no other object consumes (the visible result of the model tree)
        top = [obj for obj in candidates if not [o for o in obj.InList if _shape_of(o) is not None]]
        candidates = top or candidates
    if len(candidates) != 1:
        raise WorkerError("FREECAD_FEM_SOLID_AMBIGUOUS" if candidates else "FREECAD_FEM_SOLID_MISSING",
                          f"exactly one solid is required; found {len(candidates)}")
    obj = candidates[0]
    if len(obj.Shape.Solids) != 1:
        raise WorkerError("FREECAD_FEM_SOLID_AMBIGUOUS", "the part must hold a single solid")
    return obj


def _vec(vector):
    return [float(vector.x), float(vector.y), float(vector.z)]


def _faces(shape):
    out = []
    for index, face in enumerate(shape.Faces, start=1):
        entry = {"face": index, "surface": type(face.Surface).__name__, "area_mm2": float(face.Area),
                 "centroid_mm": _vec(face.CenterOfMass), "normal": None}
        if entry["surface"] == "Plane":
            try:
                u, v = face.Surface.parameter(face.CenterOfMass)
                entry["normal"] = _vec(face.normalAt(u, v))
            except Exception:
                entry["normal"] = None
        out.append(entry)
    return out


def _aliases(doc):
    out = []
    for obj in doc.Objects:
        if obj.TypeId != "Spreadsheet::Sheet":
            continue
        for cell in obj.getUsedCells():
            alias = obj.getAlias(cell)
            if alias:
                out.append({"sheet": obj.Name, "alias": alias, "expression": str(obj.getContents(cell))})
    return out


def _inspect(job):
    freecad = _freecad()
    doc = _open_copy(job)
    solids = []
    for obj in doc.Objects:
        shape = _shape_of(obj)
        if shape is not None and shape.Solids:
            solids.append({"object": obj.Name, "label": obj.Label, "solids": len(shape.Solids),
                           "volume_mm3": float(shape.Volume)})
    target = _solid(doc, job.get("object_name"))
    shape = _global_shape(target)
    result = {"solids": solids, "object": target.Name, "faces": _faces(shape), "aliases": _aliases(doc),
              "volume_mm3": float(shape.Volume)}
    freecad.closeDocument(doc.Name)
    return result


def _set_prefs(freecad, tools, cpus):
    # With 1 CPU set, FreeCAD starts ccx with OMP_NUM_THREADS = every host CPU; ccx's own cap keeps the setting true.
    os.environ["NUMBER_OF_CPUS"] = str(int(cpus))
    # Multithreaded SPOOLES in ccx 2.21 now and then returns wrong displacements with exit code 0; one thread does not.
    os.environ["CCX_NPROC_EQUATION_SOLVER"] = "1"
    ccx = freecad.ParamGet("User parameter:BaseApp/Preferences/Mod/Fem/Ccx")
    ccx.SetBool("UseStandardCcxLocation", False)
    ccx.SetString("ccxBinaryPath", tools["ccx"]["path"])
    ccx.SetInt("AnalysisNumCPUs", int(cpus))
    gmsh = freecad.ParamGet("User parameter:BaseApp/Preferences/Mod/Fem/Gmsh")
    gmsh.SetBool("UseStandardGmshLocation", False)
    gmsh.SetString("gmshBinaryPath", tools["gmsh"]["path"])
    gmsh.SetInt("NumOfThreads", int(cpus))  # FreeCAD's default is every host CPU
    gmsh.SetString("LogVerbosity", "4")


def _refs(obj, faces):
    return [(obj, [f"Face{item['face']}"]) for item in faces]


def _mesh_quality(fem_mesh):
    """Minimum normalised tetrahedron quality 6*sqrt(2)*V/l_rms^3 over corner nodes (1 is regular); None if unavailable."""
    try:
        nodes = fem_mesh.Nodes
        worst = None
        for volume_id in fem_mesh.Volumes:
            ids = fem_mesh.getElementNodes(volume_id)[:4]
            if len(ids) < 4:
                continue
            p = [nodes[i] for i in ids]
            a, b, c = p[1] - p[0], p[2] - p[0], p[3] - p[0]
            volume = abs(a.dot(b.cross(c))) / 6.0
            edges = [p[i].distanceToPoint(p[j]) for i in range(4) for j in range(i + 1, 4)]
            rms = math.sqrt(sum(e * e for e in edges) / 6.0)
            if rms <= 0:
                return 0.0
            quality = 6.0 * math.sqrt(2.0) * volume / rms ** 3
            worst = quality if worst is None else min(worst, quality)
        return worst
    except Exception:
        return None


def _request_nodal_reactions(inp_path, fixed_names):
    """FreeCAD asks only for reaction totals; per-support force and moment need the nodal values as well."""
    with open(inp_path, encoding="utf-8") as handle:
        deck = handle.read()
    for name in fixed_names:
        deck = re.sub(r"(?mi)^(\*NODE PRINT, NSET={}), TOTALS=ONLY[ \t]*$".format(re.escape(name)), r"\1", deck)
    with open(inp_path, "w", encoding="utf-8") as handle:
        handle.write(deck)


def _set_self_weight(obj, gravity_mm_s2, vector):
    magnitude = math.sqrt(sum(c * c for c in gravity_mm_s2))
    obj.GravityAcceleration = "{!r} mm/s^2".format(magnitude)
    if magnitude:
        obj.GravityDirection = vector(*(c / magnitude for c in gravity_mm_s2))


def _set_mesh(mesh, part, settings):
    mesh.Shape = part
    mesh.CharacteristicLengthMax = "{!r} mm".format(float(settings.get("mesh_max_length_mm", 10.0)))
    mesh.CharacteristicLengthMin = "{!r} mm".format(float(settings.get("mesh_min_length_mm", 0.0)))
    second_order = int(settings.get("mesh_element_order", 2)) == 2
    mesh.ElementOrder = "2nd" if second_order else "1st"
    # Without it curved second-order elements on a thin wall come out inverted and CalculiX refuses the mesh.
    mesh.HighOrderOptimize = "Optimization" if second_order else "None"
    mesh.Algorithm2D = settings.get("mesh_algorithm_2d", "Automatic")
    mesh.Algorithm3D = settings.get("mesh_algorithm_3d", "Automatic")
    mesh.ElementDimension = "3D"
    mesh.OptimizeStd = True
    mesh.OptimizeNetgen = False


def _make_mesh(tool):
    """FreeCAD's ``create_mesh`` works in the system temp directory, discards Gmsh's output and ignores its errors."""
    tool.update_mesh_data()
    tool.get_tmp_file_paths(os.path.abspath(MESHDIR), True)
    tool.get_gmsh_command()
    tool.write_gmsh_input_files()
    process = tool.compute()
    finished = process.waitForFinished(-1)
    output = "".join(bytes(channel.data()).decode("utf-8", "replace")
                     for channel in (process.readAllStandardOutput(), process.readAllStandardError()))
    print(output, flush=True)
    errors = [line.strip() for line in output.splitlines() if line.startswith("Error")]
    crashed = not finished or process.exitStatus() != type(process).ExitStatus.NormalExit
    if crashed or process.exitCode() != 0 or errors:
        reason = errors[0] if errors else "it did not finish" if crashed else f"exit code {process.exitCode()}"
        raise WorkerError("FREECAD_FEM_MESH_FAILED", f"Gmsh failed: {reason}")


def _solve_and_load(fea):
    try:
        status = fea.ccx_run()
    except Exception as exc:
        raise WorkerError("FREECAD_FEM_SOLVER_FAILED", "CalculiX execution failed") from exc
    finally:
        # FreeCAD keeps the solver's output to itself; the run log must hold it.
        print(getattr(fea, "ccx_stdout", ""), getattr(fea, "ccx_stderr", ""), sep="\n", flush=True)
    if status != 0:
        raise WorkerError("FREECAD_FEM_SOLVER_FAILED", f"CalculiX returned {status}")
    try:
        fea.load_results()
    except Exception as exc:
        raise WorkerError("FREECAD_FEM_RESULT_LOAD_FAILED", "FreeCAD could not load solver results") from exc
    if not fea.results_present:
        raise WorkerError("FREECAD_FEM_RESULT_LOAD_FAILED", "FreeCAD loaded no solver results")


def _run(job):
    freecad = _freecad()
    import ObjectsFem  # noqa: PLC0415
    from femmesh.gmshtools import GmshTools  # noqa: PLC0415
    from femtools import ccxtools  # noqa: PLC0415

    drift = _probe({"contract_properties": job.get("contract_properties") or {}})
    if not drift["contract_ok"]:
        raise WorkerError("FREECAD_FEM_CONTRACT_DRIFT", "FreeCAD lacks declared properties: {}".format(json.dumps(drift["property_drift"])))
    settings, material, tools = job.get("settings") or {}, job.get("material"), job.get("tools") or {}
    if not material or set(MATERIAL_FIELDS) - set(material):
        raise WorkerError("FREECAD_FEM_JOB_INVALID", "material is required")
    if not settings.get("fixed"):
        raise WorkerError("FREECAD_FEM_JOB_INVALID", "at least one fixed constraint is required")
    if "ccx" not in tools or "gmsh" not in tools:
        raise WorkerError("FREECAD_FEM_JOB_INVALID", "ccx and gmsh are required")
    _set_prefs(freecad, tools, settings.get("solver_cpus", 1))

    doc = _open_copy(job)
    source = part = _solid(doc, job.get("object_name"))
    if source.getParentGeoFeatureGroup() is not None or not hasattr(source, "getGlobalPlacement"):
        # FreeCAD's mesher and constraint writers read the object's local shape, not where its container puts it.
        part = doc.addObject("Part::Feature", FEM_SOLID)
        part.Shape = _global_shape(source)
    faces_now = {item["face"] for item in _faces(part.Shape)}
    for group in ("fixed", "forces", "pressures"):
        for constraint in settings.get(group) or []:
            for ref in constraint["faces"]:
                if ref["face"] not in faces_now:
                    raise WorkerError("FACE_UNKNOWN", f"face {ref['face']} does not exist")
    analysis = ObjectsFem.makeAnalysis(doc, "Analysis")
    solver = ObjectsFem.makeSolverCalculiXCcxTools(doc)
    solver.AnalysisType = "static"
    solver.GeometricalNonlinearity = "linear"
    solver.MatrixSolverType = settings.get("solver_matrix_type", "default")
    solver.WorkingDir = os.path.abspath(WORKDIR)
    analysis.addObject(solver)
    mat = ObjectsFem.makeMaterialSolid(doc, "Material")
    mat.Material = {
        "Name": str(material["name"]),
        "YoungsModulus": "{!r} MPa".format(float(material["youngs_modulus_mpa"])),
        "PoissonRatio": "{!r}".format(float(material["poisson_ratio"])),
        "Density": "%r kg/m^3" % (float(material["density_tonne_mm3"]) * 1.0e12),
    }
    mat.References = [(part, ["Solid1"])]
    analysis.addObject(mat)
    fixed_set_names = []
    for constraint in settings.get("fixed") or []:
        obj = ObjectsFem.makeConstraintFixed(doc, "Fixed")
        fixed_set_names.append(obj.Name.upper())
        obj.References = _refs(part, constraint["faces"])
        analysis.addObject(obj)
    for constraint in settings.get("forces") or []:
        obj = ObjectsFem.makeConstraintForce(doc, "Force")
        obj.Force = "{!r} N".format(float(constraint["magnitude_n"]))
        obj.Reversed = bool(constraint.get("reversed", False))
        obj.References = _refs(part, constraint["faces"])
        vx, vy, vz = constraint["direction"]
        norm = math.sqrt(vx * vx + vy * vy + vz * vz)
        line = doc.addObject("Part::Line", "ForceDirection")
        line.X1, line.Y1, line.Z1 = 0.0, 0.0, 0.0
        line.X2, line.Y2, line.Z2 = vx / norm, vy / norm, vz / norm
        doc.recompute()
        obj.Direction = (line, ["Edge1"])
        analysis.addObject(obj)
    for constraint in settings.get("pressures") or []:
        obj = ObjectsFem.makeConstraintPressure(doc, "Pressure")
        obj.Pressure = "{!r} MPa".format(float(constraint["magnitude_mpa"]))
        obj.Reversed = bool(constraint.get("reversed", False))
        obj.References = _refs(part, constraint["faces"])
        analysis.addObject(obj)
    if settings.get("self_weight_enabled"):
        obj = ObjectsFem.makeConstraintSelfWeight(doc, "SelfWeight")
        _set_self_weight(obj, [float(c) for c in settings["gravity_m_s2"]], freecad.Vector)
        analysis.addObject(obj)
    mesh = ObjectsFem.makeMeshGmsh(doc, "Mesh")
    _set_mesh(mesh, part, settings)
    analysis.addObject(mesh)
    doc.recompute()
    os.makedirs(WORKDIR, exist_ok=True)

    mesh.WorkingDirectory = os.path.abspath(MESHDIR)
    os.makedirs(MESHDIR, exist_ok=True)
    _make_mesh(GmshTools(mesh))
    fem_mesh = mesh.FemMesh
    if not fem_mesh.VolumeCount:
        raise WorkerError("FREECAD_FEM_MESH_FAILED", "Gmsh produced no volume elements")
    mesh_info = {"nodes": int(fem_mesh.NodeCount), "volumes": int(fem_mesh.VolumeCount),
                 "min_quality": _mesh_quality(fem_mesh), "element_order": int(settings.get("mesh_element_order", 2)),
                 "high_order_optimize": str(mesh.HighOrderOptimize)}

    fea = ccxtools.FemToolsCcx(analysis, solver)
    fea.update_objects()
    fea.setup_working_dir(os.path.abspath(WORKDIR))
    fea.setup_ccx()
    problem = fea.check_prerequisites()
    if problem:
        raise WorkerError("FREECAD_FEM_PREREQUISITES", f"FreeCAD prerequisites failed: {problem}")
    fea.purge_results()
    fea.write_inp_file()
    _request_nodal_reactions(fea.inp_file_name, fixed_set_names)
    _solve_and_load(fea)
    frd = sorted(glob.glob(os.path.join(WORKDIR, "*.frd")))
    dat = sorted(glob.glob(os.path.join(WORKDIR, "*.dat")))
    if not frd:
        raise WorkerError("FREECAD_FEM_SOLVER_FAILED", "the solver wrote no .frd result file")
    doc.saveAs(os.path.abspath(ANALYSIS_NAME))
    result = {"object": source.Name, "mesh": mesh_info, "fixed_set_names": fixed_set_names, "volume_mm3": float(part.Shape.Volume),
              "frd": frd[0], "dat": dat[0] if dat else None, "inp": os.path.relpath(fea.inp_file_name),
              "analysis_file": ANALYSIS_NAME,
              "freecad_version": ".".join(str(p) for p in freecad.Version()[:4])}
    freecad.closeDocument(doc.Name)
    return result


def _watch_lifeline():
    """Kill the whole run when Jarvis dies: its limits die with it, and Gmsh and ccx would go on.

    Jarvis holds the write end of our stdin and never writes. The watcher is a process, not a thread,
    because FreeCAD may keep the interpreter lock while it waits for a tool.
    """
    if os.environ.pop("JARVIS_FEM_LIFELINE", None) != "stdin":
        return
    if os.fork() == 0:
        try:
            while os.read(0, 4096):
                pass
        finally:
            os.killpg(0, signal.SIGKILL)  # the group Jarvis started for this run, this process included
            os._exit(1)
    devnull = os.open(os.devnull, os.O_RDONLY)  # Gmsh and ccx need not see the pipe
    os.dup2(devnull, 0)
    os.close(devnull)


def main(argv):
    if len(argv) != 4 or argv[1] not in OPERATIONS:
        sys.stderr.write("usage: freecad_fem_worker.py <probe|inspect|run> job.json result.json\n")
        return 2
    operation, job_path, result_path = argv[1:4]
    _watch_lifeline()  # before FreeCAD is imported: forking is safe only while there is one thread
    result = {"operation": operation, "ok": False, "error": None}
    try:
        job = _load_job(job_path)
        if job["operation"] != operation:
            raise WorkerError("FREECAD_FEM_JOB_INVALID", "operation does not match the command line")
        result.update({"probe": _probe, "inspect": _inspect, "run": _run}[operation](job))
        result["ok"] = True
    except WorkerError as exc:
        result["error"] = {"code": exc.code, "message": exc.message}
    except Exception as exc:
        traceback.print_exc()
        result["error"] = {"code": "FREECAD_FEM_WORKER_FAILED", "message": f"{type(exc).__name__}: {exc}"}
    with open(result_path, "w", encoding="utf-8") as handle:
        json.dump(result, handle)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
