"""Typed settings contract for static FEM through FreeCAD (spec 503).

One contract serves the UI, the assistant and the worker: every editable field has native
bounds, a unit, its FreeCAD target (object type and property), a default and a per-field
source (``default``, ``local_model``, ``chat``, ``user``). A value outside its bounds, a
deferred setting and any unknown field are refused with a typed code and a reason, for user
and assistant alike. The caller supplies the source; it is never read from a request body.
Internal units are the FreeCAD ones: mm, N, MPa, tonne/mm^3; Materials Library values are SI.
"""

from __future__ import annotations

import copy
import math
import os
from collections.abc import Mapping
from typing import Any

FREECAD_FEM_SETTINGS_VERSION = "freecad_static_fem_settings_v1"
SOURCES = ("default", "local_model", "chat", "user")
SETTABLE_SOURCES = ("local_model", "chat", "user")

# FreeCAD enumerations as shipped by the pinned FreeCAD version; the worker `probe` checks them.
ALGORITHMS_2D = ("Automatic", "MeshAdapt", "Delaunay", "Frontal", "BAMG", "DelQuad", "Packing Parallelograms", "Quasi-structured Quad")
ALGORITHMS_3D = ("Automatic", "Delaunay", "New Delaunay", "Frontal", "MMG3D", "R-tree", "HXT")
MATRIX_SOLVERS = ("default", "spooles", "iterativescaling", "iterativecholesky")
ELEMENT_ORDERS = (1, 2)

MAX_CONSTRAINTS = 32
MAX_FACES_PER_CONSTRAINT = 64
MAX_FACE_INDEX = 100000
GRAVITY_MAX_M_S2 = 100.0
FORCE_MAX_N = 1.0e9
PRESSURE_MAX_MPA = 1.0e5
MESH_LENGTH_MAX_MM = 1.0e4
TIMEOUT_MIN_S, TIMEOUT_MAX_S = 10, 86400

# object type -> properties the contract writes; `probe` fails when one is missing (drift check).
CONTRACT_PROPERTIES: dict[str, tuple[str, ...]] = {
    "Fem::MaterialCommon": ("Material", "References"),
    "Fem::ConstraintFixed": ("References",),
    "Fem::ConstraintForce": ("Force", "Direction", "Reversed", "References"),
    "Fem::ConstraintPressure": ("Pressure", "Reversed", "References"),
    "Fem::ConstraintSelfWeight": ("GravityAcceleration", "GravityDirection"),
    "Fem::FemMeshGmsh": ("CharacteristicLengthMax", "CharacteristicLengthMin", "ElementOrder", "HighOrderOptimize", "Algorithm2D", "Algorithm3D",
                          "OptimizeStd", "OptimizeNetgen", "Shape"),
    "Fem::SolverCcxTools": ("AnalysisType", "MatrixSolverType", "GeometricalNonlinearity"),
}

# Values of an editable enumeration that FreeCAD offers but are not selectable yet.
DEFERRED_MATRIX_SOLVERS = {"pastix": "solver_matrix_type_pastix", "pardiso": "solver_matrix_type_pardiso"}

DEFERRED_SETTINGS: dict[str, str] = {
    "geometric_nonlinearity": "needs convergence handling and a second validation case",
    "material_nonlinearity": "needs convergence handling and a second validation case",
    "iterations": "iteration and time-step controls need convergence handling and a second validation case",
    "time_step": "iteration and time-step controls need convergence handling and a second validation case",
    "displacement_constraint": "prescribed displacement is needed for the thick-cylinder case, which stays out of this slice",
    "symmetry_constraint": "symmetry and roller constraints are needed for the thick-cylinder case, which stays out of this slice",
    "transform_constraint": "transform constraints are needed for the thick-cylinder case, which stays out of this slice",
    "contact": "contact is outside the static single-part scope",
    "tie": "tie constraints are outside the static single-part scope",
    "spring": "springs are outside the static single-part scope",
    "centrifugal": "centrifugal loads are outside the static single-part scope",
    "temperature": "thermo-mechanical analysis is outside the static single-part scope",
    "heat_flux": "heat flux is outside the static single-part scope",
    "analysis_type": "only static analysis is supported; modal and thermo-mechanical solvers are outside the static single-part scope",
    "beam_geometry": "beam, shell and fluid-section element geometries: solid parts only",
    "shell_geometry": "beam, shell and fluid-section element geometries: solid parts only",
    "fluid_section": "beam, shell and fluid-section element geometries: solid parts only",
    "ccx_cards": "arbitrary CalculiX keyword cards: free text would reopen arbitrary execution",
    "gmsh_script": "Gmsh script text: free text would reopen arbitrary execution",
    "equation_solver_threads": "fixed at 1: multithreaded SPOOLES in CalculiX 2.21 gave wrong displacements in 2 of 12 identical runs",
    "mesher": "only Gmsh is supported; Netgen has no verified effect on the validation cases yet",
    "mesh_refinement": "per-face refinement and other Gmsh options have no verified effect on the validation cases yet",
    "mesh_recombination": "Gmsh optimisation, recombination and curvature sizing have no verified effect on the validation cases yet",
    "mesh_optimisation": ("not selectable yet: high-order optimisation is fixed to 'Optimization' for second-order meshes so curved "
                          "elements stay valid (shown with each run's mesh), other optimisation passes keep FreeCAD's defaults"),
    "solver_matrix_type_pastix": "matrix solver 'pastix': the verified CalculiX 2.21 build is not linked with PaStiX and stops with an error",
    "solver_matrix_type_pardiso": "matrix solver 'pardiso': the verified CalculiX 2.21 build is not linked with PARDISO and stops with an error",
    "high_order_optimize": ("Gmsh HighOrderOptimize, fixed to 'Optimization' for second-order meshes: without it curved elements on a "
                            "thin wall come out inverted and CalculiX refuses the mesh"),
    "gmsh_optimize_std": "Gmsh Mesh.Optimize, fixed on (FreeCAD's default): the validation cases are not checked without it",
    "gmsh_optimize_netgen": "Gmsh Mesh.OptimizeNetgen, fixed off (FreeCAD's default): the validation cases are not checked with it",
    "gmsh_threads": "Gmsh General.NumThreads follows solver_cpus, so one setting bounds the CPUs of mesher and solver",
    "materials": "multiple materials per part and assemblies: one solid, one material",
    "assembly": "multiple materials per part and assemblies: one solid, one material",
}


class FemSettingError(Exception):
    def __init__(self, code: str, field: str, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(f"{code}: {field} {message}")
        self.code = code
        self.field = field
        self.message = message
        self.detail = detail or {}


def host_cpu_ceiling() -> int:
    return max(1, os.cpu_count() or 1)


# name -> contract entry (kind, unit, FreeCAD target, default, domain); bounds enforced in _check_*.
FIELDS: dict[str, dict[str, Any]] = {
    "material_id": {"section": "material", "kind": "string", "unit": "", "default": None,
                    "target": "Fem::MaterialCommon.Material", "domain": "Materials Library id; E, nu, density read from the card"},
    "fixed": {"section": "constraints", "kind": "constraint_list", "unit": "", "default": [],
              "target": "Fem::ConstraintFixed.References", "domain": f"0 to {MAX_CONSTRAINTS} constraints, face references"},
    "forces": {"section": "constraints", "kind": "constraint_list", "unit": "N", "default": [],
               "target": "Fem::ConstraintForce.Force/Direction/Reversed/References",
               "domain": f"0 to {MAX_CONSTRAINTS}; magnitude 0 to {FORCE_MAX_N:g} N, non-zero direction vector"},
    "pressures": {"section": "constraints", "kind": "constraint_list", "unit": "MPa", "default": [],
                  "target": "Fem::ConstraintPressure.Pressure/Reversed/References",
                  "domain": f"0 to {MAX_CONSTRAINTS}; magnitude 0 to {PRESSURE_MAX_MPA:g} MPa"},
    "self_weight_enabled": {"section": "constraints", "kind": "bool", "unit": "", "default": False,
                            "target": "Fem::ConstraintSelfWeight", "domain": "true or false"},
    "gravity_m_s2": {"section": "constraints", "kind": "real3", "unit": "m/s2", "default": (0.0, 0.0, -9.81),
                     "target": "Fem::ConstraintSelfWeight.GravityAcceleration/GravityDirection", "domain": f"3 finite numbers, magnitude 0 to {GRAVITY_MAX_M_S2:g}"},
    "mesh_max_length_mm": {"section": "mesh", "kind": "real", "unit": "mm", "default": 10.0, "minimum": 0.05, "maximum": MESH_LENGTH_MAX_MM,
                           "target": "Fem::FemMeshGmsh.CharacteristicLengthMax", "domain": f"0.05 to {MESH_LENGTH_MAX_MM:g}"},
    "mesh_min_length_mm": {"section": "mesh", "kind": "real", "unit": "mm", "default": 0.0, "minimum": 0.0, "maximum": MESH_LENGTH_MAX_MM,
                           "target": "Fem::FemMeshGmsh.CharacteristicLengthMin", "domain": f"0 to maximum length (at most {MESH_LENGTH_MAX_MM:g})"},
    "mesh_element_order": {"section": "mesh", "kind": "enum", "unit": "", "default": 2, "choices": list(ELEMENT_ORDERS),
                           "target": "Fem::FemMeshGmsh.ElementOrder", "domain": "1 or 2"},
    "mesh_algorithm_2d": {"section": "mesh", "kind": "enum", "unit": "", "default": "Automatic", "choices": list(ALGORITHMS_2D),
                          "target": "Fem::FemMeshGmsh.Algorithm2D", "domain": "FreeCAD enumeration"},
    "mesh_algorithm_3d": {"section": "mesh", "kind": "enum", "unit": "", "default": "Automatic", "choices": list(ALGORITHMS_3D),
                          "target": "Fem::FemMeshGmsh.Algorithm3D", "domain": "FreeCAD enumeration"},
    "solver_matrix_type": {"section": "solver", "kind": "enum", "unit": "", "default": "default", "choices": list(MATRIX_SOLVERS),
                           "target": "Fem::SolverCcxTools.MatrixSolverType", "domain": "FreeCAD enumeration"},
    "solver_cpus": {"section": "solver", "kind": "int", "unit": "cpus", "default": 1, "minimum": 1,
                    "target": "FreeCAD preference Mod/Fem/Ccx AnalysisNumCPUs", "domain": "1 to the host CPU count; Gmsh meshing, matrix assembly and stresses (equation solver fixed at 1)"},
    "solver_timeout_s": {"section": "solver", "kind": "int", "unit": "s", "default": 600, "minimum": TIMEOUT_MIN_S, "maximum": TIMEOUT_MAX_S,
                         "target": "Jarvis RunLimits wall time (kills the whole process group)", "domain": f"{TIMEOUT_MIN_S} to {TIMEOUT_MAX_S}"},
}
EDITABLE_FIELDS = tuple(FIELDS)


def _is_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # an integer too large for a float
        return False


def _real(name: str, value: Any, low: float, high: float, *, low_open: bool = False) -> float:
    if not _is_number(value):
        raise FemSettingError("SETTING_NOT_FINITE", name, "must be a finite number", {"value": repr(value)[:40]})
    if value < low or value > high or (low_open and value == low):
        raise FemSettingError("SETTING_OUT_OF_BOUNDS", name, f"must be between {low:g} and {high:g}", {"minimum": low, "maximum": high})
    return float(value)


def _vector(name: str, value: Any) -> list[float]:
    if not isinstance(value, list | tuple) or len(value) != 3:
        raise FemSettingError("SETTING_INVALID", name, "must be three numbers")
    out = []
    for item in value:
        if not _is_number(item):
            raise FemSettingError("SETTING_NOT_FINITE", name, "must be three finite numbers")
        out.append(float(item))
    return out


def _faces(name: str, value: Any, known: Mapping[int, Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_FACES_PER_CONSTRAINT:
        raise FemSettingError("SETTING_INVALID", name, f"faces must list 1 to {MAX_FACES_PER_CONSTRAINT} face references")
    out: list[dict[str, Any]] = []
    for ref in value:
        if not isinstance(ref, dict) or set(ref) - {"face", "area_mm2", "centroid_mm", "normal"} or "face" not in ref:
            raise FemSettingError("SETTING_UNKNOWN", name, "a face reference holds face, area_mm2, centroid_mm and optional normal only")
        face = ref["face"]
        if isinstance(face, bool) or not isinstance(face, int) or not 1 <= face <= MAX_FACE_INDEX:
            raise FemSettingError("FACE_UNKNOWN", name, "face index must be an integer of 1 or more", {"face": repr(face)[:20]})
        item: dict[str, Any] = {"face": face}
        if "area_mm2" in ref:
            item["area_mm2"] = _real(name, ref["area_mm2"], 0.0, 1e12, low_open=True)
        if "centroid_mm" in ref:
            item["centroid_mm"] = _vector(name, ref["centroid_mm"])
        if ref.get("normal") is not None:
            item["normal"] = _vector(name, ref["normal"])
        if known is not None:
            actual = known.get(face)
            if actual is None:
                raise FemSettingError("FACE_UNKNOWN", name, "face index is not in the inspected part", {"face": face})
            if "area_mm2" in item and "centroid_mm" in item and face_is_stale(item, actual):
                raise FemSettingError("FACE_STALE", name, "face area or centroid no longer matches the part; inspect again", {"face": face})
        out.append(item)
    if len({item["face"] for item in out}) != len(out):
        raise FemSettingError("SETTING_INVALID", name, "a face is listed twice in one constraint")
    return out


def face_is_stale(ref: Mapping[str, Any], actual: Mapping[str, Any]) -> bool:
    """Stale-setup check: the recorded area and centroid must match the part now."""
    area, now_area = ref.get("area_mm2"), actual.get("area_mm2")
    centroid, now_centroid = ref.get("centroid_mm"), actual.get("centroid_mm")
    if not (_is_number(area) and _is_number(now_area) and centroid and now_centroid):
        return True
    area_mm2, now_mm2 = float(area or 0.0), float(now_area or 0.0)
    if abs(area_mm2 - now_mm2) > 1e-3 * max(abs(now_mm2), 1e-9):
        return True
    return any(abs(a - b) > 1e-3 + 1e-4 * abs(b) for a, b in zip(centroid, now_centroid, strict=True))


def _constraint_list(name: str, value: Any, known: Mapping[int, Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    if not isinstance(value, list) or len(value) > MAX_CONSTRAINTS:
        raise FemSettingError("SETTING_INVALID", name, f"must be a list of at most {MAX_CONSTRAINTS} constraints")
    allowed = {"fixed": {"faces"}, "forces": {"faces", "magnitude_n", "direction", "reversed"},
               "pressures": {"faces", "magnitude_mpa", "reversed"}}[name]
    out: list[dict[str, Any]] = []
    for entry in value:
        if not isinstance(entry, dict) or set(entry) - allowed:
            raise FemSettingError("SETTING_UNKNOWN", name, f"a constraint holds {', '.join(sorted(allowed))} only")
        item: dict[str, Any] = {"faces": _faces(name, entry.get("faces"), known)}
        if name == "forces":
            item["magnitude_n"] = _real(name, entry.get("magnitude_n"), 0.0, FORCE_MAX_N, low_open=True)
            direction = _vector(name, entry.get("direction"))
            if not 1e-12 <= math.sqrt(sum(c * c for c in direction)) < math.inf:
                raise FemSettingError("SETTING_OUT_OF_BOUNDS", name, "direction must be a usable non-zero vector")
            item["direction"] = direction
        if name == "pressures":
            item["magnitude_mpa"] = _real(name, entry.get("magnitude_mpa"), 0.0, PRESSURE_MAX_MPA, low_open=True)
        if name in ("forces", "pressures"):
            reversed_flag = entry.get("reversed", False)
            if not isinstance(reversed_flag, bool):
                raise FemSettingError("SETTING_INVALID", name, "reversed must be true or false")
            item["reversed"] = reversed_flag
        out.append(item)
    return out


def _check_field(name: str, value: Any, known: Mapping[int, Mapping[str, Any]] | None, cpus: int) -> Any:
    spec = FIELDS[name]
    kind = spec["kind"]
    if name == "material_id":
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip() or len(value) > 128 or any(ord(c) < 32 for c in value):
            raise FemSettingError("SETTING_INVALID", name, "must be a Materials Library id of up to 128 characters")
        return value.strip()
    if kind == "constraint_list":
        return _constraint_list(name, value, known)
    if kind == "bool":
        if not isinstance(value, bool):
            raise FemSettingError("SETTING_INVALID", name, "must be true or false")
        return value
    if kind == "real3":
        vector = _vector(name, value)
        if math.sqrt(sum(c * c for c in vector)) > GRAVITY_MAX_M_S2:
            raise FemSettingError("SETTING_OUT_OF_BOUNDS", name, f"magnitude must be at most {GRAVITY_MAX_M_S2:g} m/s2")
        return vector
    if kind == "real":
        return _real(name, value, spec["minimum"], spec["maximum"])
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise FemSettingError("SETTING_INVALID", name, "must be an integer")
        high = cpus if name == "solver_cpus" else spec["maximum"]
        if value < spec["minimum"] or value > high:
            raise FemSettingError("SETTING_OUT_OF_BOUNDS", name, f"must be between {spec['minimum']} and {high}",
                                  {"minimum": spec["minimum"], "maximum": high})
        return value
    if name == "solver_matrix_type" and isinstance(value, str) and value in DEFERRED_MATRIX_SOLVERS:
        reason = DEFERRED_SETTINGS[DEFERRED_MATRIX_SOLVERS[value]]
        raise FemSettingError("SETTING_DEFERRED", name, reason, {"reason": reason})
    if isinstance(value, bool) or value not in spec["choices"] or type(value) is not type(spec["choices"][0]):
        raise FemSettingError("SETTING_OUT_OF_BOUNDS", name, "is not one of the allowed values", {"choices": spec["choices"]})
    return value


def _default(name: str) -> Any:
    value = FIELDS[name]["default"]
    return list(value) if isinstance(value, tuple) else copy.deepcopy(value)


def default_setup() -> dict[str, Any]:
    return {"version": FREECAD_FEM_SETTINGS_VERSION,
            "values": {name: _default(name) for name in FIELDS},
            "sources": {name: "default" for name in FIELDS}}


def admit_setup(
    values: Mapping[str, Any],
    sources: Mapping[str, str],
    *,
    known_faces: Mapping[int, Mapping[str, Any]] | None = None,
    host_cpus: int | None = None,
) -> dict[str, Any]:
    """Validate a complete setup (values plus per-field sources); any invalid field refuses the whole setup."""
    cpus = host_cpu_ceiling() if host_cpus is None else host_cpus
    for key in sorted(set(values) | set(sources)):
        if key in DEFERRED_SETTINGS:
            raise FemSettingError("SETTING_DEFERRED", key, DEFERRED_SETTINGS[key], {"reason": DEFERRED_SETTINGS[key]})
        if key not in FIELDS:
            raise FemSettingError("SETTING_UNKNOWN", key, "is not an editable static FEM setting")
    out_values: dict[str, Any] = {}
    out_sources: dict[str, str] = {}
    for name in FIELDS:
        source = sources.get(name, "default")
        if source not in SOURCES:
            raise FemSettingError("SETTING_SOURCE_INVALID", name, "source must be default, local_model, chat or user")
        out_values[name] = _check_field(name, values[name] if name in values else _default(name), known_faces, cpus)
        out_sources[name] = source
    if out_values["mesh_min_length_mm"] > out_values["mesh_max_length_mm"]:
        raise FemSettingError("SETTING_INCONSISTENT", "mesh_min_length_mm", "must not exceed mesh_max_length_mm")
    return {"version": FREECAD_FEM_SETTINGS_VERSION, "values": out_values, "sources": out_sources}


def apply_patch(
    current: Mapping[str, Any] | None,
    patch: Mapping[str, Any],
    source: str,
    *,
    known_faces: Mapping[int, Mapping[str, Any]] | None = None,
    host_cpus: int | None = None,
) -> dict[str, Any]:
    """Change the named fields only; each changed field takes ``source``, the rest keep theirs."""
    if source not in SETTABLE_SOURCES:
        raise FemSettingError("SETTING_SOURCE_INVALID", "source", "a changed value needs the source user, chat or local_model")
    base = dict(current) if current else default_setup()
    values, sources = dict(base["values"]), dict(base["sources"])
    for key in patch:
        if key in DEFERRED_SETTINGS:
            raise FemSettingError("SETTING_DEFERRED", key, DEFERRED_SETTINGS[key], {"reason": DEFERRED_SETTINGS[key]})
        if key not in FIELDS:
            raise FemSettingError("SETTING_UNKNOWN", key, "is not an editable static FEM setting")
        values[key] = patch[key]
        sources[key] = source
    return admit_setup(values, sources, known_faces=known_faces, host_cpus=host_cpus)


def settings_contract(host_cpus: int | None = None) -> dict[str, Any]:
    """The single list the contract endpoint, the chat tool, the UI and the worker check against."""
    cpus = host_cpu_ceiling() if host_cpus is None else host_cpus
    editable: dict[str, Any] = {}
    for name, spec in FIELDS.items():
        entry = {key: (list(value) if isinstance(value, tuple) else value) for key, value in spec.items()}
        if name == "solver_cpus":
            entry["maximum"] = cpus
        editable[name] = entry
    return {
        "version": FREECAD_FEM_SETTINGS_VERSION,
        "editable": editable,
        "not_yet_editable": dict(DEFERRED_SETTINGS),
        "sources": list(SOURCES),
        "analysis_type": "static",
        "contract_properties": {kind: list(props) for kind, props in CONTRACT_PROPERTIES.items()},
    }


def fixed_native_settings(values: Mapping[str, Any]) -> dict[str, Any]:
    """Native settings the worker fixes for a run: recorded with it, also when it fails; see DEFERRED_SETTINGS."""
    return {
        "Fem::FemMeshGmsh.HighOrderOptimize": "Optimization" if values["mesh_element_order"] == 2 else "None",
        "Fem::FemMeshGmsh.OptimizeStd": True,
        "Fem::FemMeshGmsh.OptimizeNetgen": False,
        "gmsh General.NumThreads": values["solver_cpus"],
        "ccx equation-solver threads": 1,
    }


# Unit boundary: Materials Library is SI, FreeCAD quantities are mm, N, MPa, tonne/mm^3.
def pa_to_mpa(value: float) -> float:
    return value / 1.0e6


def kg_m3_to_tonne_mm3(value: float) -> float:
    return value * 1.0e-12


def m_s2_to_mm_s2(value: float) -> float:
    return value * 1000.0
