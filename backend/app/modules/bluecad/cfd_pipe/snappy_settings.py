"""Typed native settings of the generic checked mesh path (spec 478, native settings inventory).

One contract serves the user and the AI: the same fields, native-domain bounds, defaults
and per-setting source. Deferred native keys are not fields, so neither can select them.
Quality thresholds may take their native disabling values; such checks are listed in
``disabled_checks`` and a result must never describe the mesh as passing them.
``mesh_dictionaries`` writes the four OpenFOAM dictionaries from an admission, the mapped
patch names (four roles with an internal solid, three without; spec 506), the mapped bounds in
metres and an already checked ``locationInMesh``.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from app.modules.bluecad.cfd_pipe.foam_dict import Anonymous, fmt_scalar, render
from app.modules.bluecad.cfd_pipe.mesh_limits import SOURCES

Check = Callable[[Any], bool]


@dataclass(frozen=True)
class SettingField:
    dictionary: str
    default: Any
    unit: str
    kind: str  # "int", "real", "int3", "real3", "int2"
    domain: str  # the native admissible domain, shown with the field
    valid: Check
    disabled: Check | None = None  # True when the value disables a quality check


def _any(_value: float) -> bool:
    return True


def _range(low: float, high: float) -> Check:
    return lambda value: low <= value <= high


SETTING_FIELDS: dict[str, SettingField] = {
    "padding_fraction": SettingField("blockMeshDict", 0.02, "fraction of the bounding-box diagonal", "real",
                                     "0.001 to 0.5", _range(0.001, 0.5)),
    "blocks": SettingField("blockMeshDict", (20, 16, 12), "cells", "int3", "each >= 1", lambda v: v >= 1),
    "simpleGrading": SettingField("blockMeshDict", (1.0, 1.0, 1.0), "dimensionless", "real3", "each > 0",
                                  lambda v: v > 0),
    "includedAngle": SettingField("surfaceFeatureExtractDict", 150.0, "degrees", "real", "0 to 180", _range(0, 180)),
    "maxLocalCells": SettingField("snappyHexMeshDict", 100_000, "cells", "int", ">= 1", lambda v: v >= 1),
    "maxGlobalCells": SettingField("snappyHexMeshDict", 2_000_000, "cells", "int", ">= 1, <= cell limit",
                                   lambda v: v >= 1),
    "minRefinementCells": SettingField("snappyHexMeshDict", 0, "cells", "int", ">= 0", lambda v: v >= 0),
    "nCellsBetweenLevels": SettingField("snappyHexMeshDict", 1, "cell layers", "int", ">= 1", lambda v: v >= 1),
    "featureLevel": SettingField("snappyHexMeshDict", 0, "refinement level", "int", ">= 0", lambda v: v >= 0),
    "surfaceLevel": SettingField("snappyHexMeshDict", (2, 2), "refinement level", "int2", "each >= 0, min <= max",
                                 lambda v: v >= 0),
    "resolveFeatureAngle": SettingField("snappyHexMeshDict", 30.0, "degrees", "real", "0 to 180", _range(0, 180)),
    "nSmoothPatch": SettingField("snappyHexMeshDict", 3, "iterations", "int", ">= 1", lambda v: v >= 1),
    "tolerance": SettingField("snappyHexMeshDict", 1.0, "multiple of local edge length", "real", "> 0",
                              lambda v: v > 0),
    "nSolveIter": SettingField("snappyHexMeshDict", 300, "iterations", "int", ">= 1", lambda v: v >= 1),
    "nRelaxIter": SettingField("snappyHexMeshDict", 5, "iterations", "int", ">= 1", lambda v: v >= 1),
    "nFeatureSnapIter": SettingField("snappyHexMeshDict", 10, "iterations", "int", ">= 1", lambda v: v >= 1),
    "maxNonOrtho": SettingField("meshQualityDict", 65.0, "degrees", "real", "0 to 180; 180 disables",
                                _range(0, 180), lambda v: v >= 180),
    "maxBoundarySkewness": SettingField("meshQualityDict", 20.0, "dimensionless", "real", "any; negative disables",
                                        _any, lambda v: v < 0),
    "maxInternalSkewness": SettingField("meshQualityDict", 4.0, "dimensionless", "real", "any; negative disables",
                                        _any, lambda v: v < 0),
    "maxConcave": SettingField("meshQualityDict", 80.0, "degrees", "real", "0 to 180; 180 disables",
                               _range(0, 180), lambda v: v >= 180),
    "minVol": SettingField("meshQualityDict", 1e-13, "m3", "real", "any; negative admits inverted cells",
                           _any, lambda v: v < 0),
    "minTetQuality": SettingField("meshQualityDict", 1e-15, "dimensionless", "real",
                                  "any; negative admits inverted tets", _any, lambda v: v < 0),
    "minArea": SettingField("meshQualityDict", -1.0, "m2", "real", "any; <= 0 disables", _any, lambda v: v <= 0),
    "minTwist": SettingField("meshQualityDict", 0.02, "dimensionless", "real", "<= 1; -1 or below disables",
                             lambda v: v <= 1, lambda v: v <= -1),  # -1 admits every face, as for minTriangleTwist
    "minDeterminant": SettingField("meshQualityDict", 0.001, "dimensionless", "real", "> 0 to 1",
                                   lambda v: 0 < v <= 1),
    "minFaceWeight": SettingField("meshQualityDict", 0.05, "dimensionless", "real", "0 to 0.5; 0 disables",
                                  _range(0, 0.5), lambda v: v <= 0),
    "minVolRatio": SettingField("meshQualityDict", 0.01, "dimensionless", "real", "0 to 1; 0 disables",
                                _range(0, 1), lambda v: v <= 0),
    "minTriangleTwist": SettingField("meshQualityDict", -1.0, "dimensionless", "real", "-1 to 1; -1 disables",
                                     _range(-1, 1), lambda v: v <= -1),
    "minEdgeLength": SettingField("meshQualityDict", -1.0, "m", "real", "any; <= 0 disables", _any,
                                  lambda v: v <= 0),
}
_LENGTHS = {"int3": 3, "real3": 3, "int2": 2}
PATCH_ROLES = ("inlet", "outlet", "enclosure_wall", "solid_wall")
ENCLOSURE_ONLY_ROLES = ("inlet", "outlet", "enclosure_wall")  # no internal body (spec 506)
LABEL_MAX = 2**31 - 1  # OpenFOAM v2412 labels are 32-bit integers
_WORD = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")  # the region mapping's patch-name rule


class MeshSettingError(ValueError):
    """A setting value that refuses the launch; ``field`` names the setting."""

    def __init__(self, code: str, field: str, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(f"{code}: {field}: {message}")
        self.code = code
        self.field = field
        self.detail = detail or {}


@dataclass(frozen=True)
class MeshSettingsAdmission:
    values: dict[str, Any]
    sources: dict[str, str]
    disabled_checks: tuple[str, ...]


def _number(name: str, value: Any, integer: bool) -> int | float:
    if isinstance(value, bool) or not isinstance(value, int if integer else int | float):
        kind = "an integer" if integer else "a finite number"
        raise MeshSettingError("SETTING_WRONG_TYPE", name, f"must be {kind}", {"value": value})
    if not integer:
        try:
            finite = math.isfinite(value)
        except OverflowError:  # an int too large for a float
            finite = False
        if not finite:
            raise MeshSettingError("SETTING_NOT_FINITE", name, "must be finite", {"value": value})
        return float(value)
    if value > LABEL_MAX:
        raise MeshSettingError("SETTING_OUT_OF_DOMAIN", name, f"exceeds the OpenFOAM label maximum {LABEL_MAX}",
                               {"value": value})
    return value


def _checked(name: str, value: Any, spec: SettingField) -> Any:
    integer = spec.kind.startswith("int")
    if spec.kind in _LENGTHS:
        if not isinstance(value, list | tuple) or len(value) != _LENGTHS[spec.kind]:
            raise MeshSettingError("SETTING_WRONG_TYPE", name, f"must be {_LENGTHS[spec.kind]} numbers",
                                   {"value": value})
        items = tuple(_number(name, item, integer) for item in value)
    else:
        items = (_number(name, value, integer),)
    if not all(spec.valid(item) for item in items) or (spec.kind == "int2" and items[0] > items[1]):
        raise MeshSettingError("SETTING_OUT_OF_DOMAIN", name, f"must be {spec.domain} {spec.unit}",
                               {"value": value, "domain": spec.domain})
    return items if spec.kind in _LENGTHS else items[0]


def admit_mesh_settings(values: Mapping[str, Any] | None, sources: Mapping[str, str] | None) -> MeshSettingsAdmission:
    """Validate every native setting against its native domain; unset fields take their default.

    A set field must name its source (user, chat or local model). Any invalid value
    refuses the whole admission; nothing is clamped or replaced.
    """
    values = dict(values or {})
    sources = dict(sources or {})
    unknown = sorted((set(values) | set(sources)) - set(SETTING_FIELDS))
    if unknown:
        raise MeshSettingError("SETTING_UNKNOWN", unknown[0], "is not an editable mesh setting")
    admitted: dict[str, Any] = {}
    origin: dict[str, str] = {}
    disabled: list[str] = []
    for name, spec in SETTING_FIELDS.items():
        source = sources.get(name, "default" if name not in values else None)
        if source not in SOURCES or (source == "default") != (name not in values):
            raise MeshSettingError("SETTING_SOURCE_INVALID", name,
                                   "a set value needs its source: user, chat or local_model", {"source": source})
        admitted[name] = _checked(name, values.get(name, spec.default), spec)
        origin[name] = source
        if spec.disabled is not None and spec.disabled(admitted[name]):
            disabled.append(name)
    return MeshSettingsAdmission(admitted, origin, tuple(disabled))


def background_vertices(bounds_min: tuple[float, float, float], bounds_max: tuple[float, float, float],
                        padding_fraction: float) -> tuple[tuple[float, float, float], ...]:
    """The single background hex: mapped bounds in metres grown by ``padding_fraction`` of the diagonal."""
    if len(bounds_min) != 3 or len(bounds_max) != 3 or not all(
        isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v) for v in (*bounds_min, *bounds_max)
    ) or not all(high > low for low, high in zip(bounds_min, bounds_max, strict=True)):
        raise MeshSettingError("BOUNDS_INVALID", "vertices", "mapped bounds must be finite with nonzero extents")
    pad = padding_fraction * math.dist(bounds_min, bounds_max)
    if not math.isfinite(pad):
        raise MeshSettingError("BOUNDS_INVALID", "vertices", "mapped bounds are too large for a finite padding")
    lo = tuple(v - pad for v in bounds_min)
    hi = tuple(v + pad for v in bounds_max)
    return ((lo[0], lo[1], lo[2]), (hi[0], lo[1], lo[2]), (hi[0], hi[1], lo[2]), (lo[0], hi[1], lo[2]),
            (lo[0], lo[1], hi[2]), (hi[0], lo[1], hi[2]), (hi[0], hi[1], hi[2]), (lo[0], hi[1], hi[2]))


def background_cells(admission: MeshSettingsAdmission) -> int:
    nx, ny, nz = admission.values["blocks"]
    return nx * ny * nz


def mesh_dictionaries(admission: MeshSettingsAdmission, patches: Mapping[str, str],
                      bounds_min: tuple[float, float, float], bounds_max: tuple[float, float, float],
                      location_in_mesh: tuple[float, float, float]) -> dict[str, str]:
    """Render ``system/`` dictionaries; ``patches`` maps each role to its mapped patch name.

    Each patch surface is ``constant/triSurface/<name>.stl`` from the named export and its
    features the ``<name>.extendedFeatureEdgeMesh`` that surfaceFeatureExtract writes.
    Inlet and outlet are ``patch``; both walls are ``wall``. Without an internal solid the
    ``solid_wall`` role is absent and no surface, feature or refinement entry is written for it.
    """
    roles = next((shape for shape in (PATCH_ROLES, ENCLOSURE_ONLY_ROLES) if set(patches) == set(shape)), None)
    if roles is None:
        raise MeshSettingError("PATCHES_INVALID", "boundary",
                               f"patches must name exactly {PATCH_ROLES} or, without an internal solid, "
                               f"{ENCLOSURE_ONLY_ROLES}")
    names = [patches[role] for role in roles]
    if not all(isinstance(name, str) and _WORD.fullmatch(name) for name in names):
        raise MeshSettingError("PATCHES_INVALID", "boundary", "patch names must be OpenFOAM words: a letter, "
                               "then letters, digits or _", {"names": names})
    if len(set(names)) != len(names) or "background" in names:
        raise MeshSettingError("PATCHES_INVALID", "boundary", "patch names must be unique and not 'background'")
    if len(location_in_mesh) != 3 or not all(math.isfinite(v) for v in location_in_mesh):
        raise MeshSettingError("LOCATION_INVALID", "locationInMesh", "must be a finite point in metres")
    v = admission.values
    quality = {name: v[name] for name, spec in SETTING_FIELDS.items() if spec.dictionary == "meshQualityDict"}
    vertices = background_vertices(bounds_min, bounds_max, v["padding_fraction"])
    block_mesh = {
        "scale": 1,
        "vertices": [tuple(float(x) for x in point) for point in vertices],
        "blocks": [f"hex (0 1 2 3 4 5 6 7) {fmt_scalar(tuple(v['blocks']))} simpleGrading "
                   f"{fmt_scalar(tuple(v['simpleGrading']))}"],
        "edges": [],
        "boundary": [{"background": {"type": "patch", "faces": [
            (0, 4, 7, 3), (1, 2, 6, 5), (0, 1, 5, 4), (3, 7, 6, 2), (0, 3, 2, 1), (4, 5, 6, 7)]}}],
    }
    features = {
        f"{name}.stl": {"extractionMethod": "extractFromSurface", "includedAngle": v["includedAngle"],
                        "writeObj": "yes"}
        for name in names
    }
    patch_type = {"inlet": "patch", "outlet": "patch", "enclosure_wall": "wall", "solid_wall": "wall"}
    snappy = {
        "castellatedMesh": "true", "snap": "true", "addLayers": "false",
        "geometry": {f"{name}.stl": {"type": "triSurfaceMesh", "name": name} for name in names},
        "castellatedMeshControls": {
            "maxLocalCells": v["maxLocalCells"], "maxGlobalCells": v["maxGlobalCells"],
            "minRefinementCells": v["minRefinementCells"], "nCellsBetweenLevels": v["nCellsBetweenLevels"],
            "features": [Anonymous(file=f'"{name}.extendedFeatureEdgeMesh"', level=v["featureLevel"])
                         for name in names],
            "refinementSurfaces": {
                patches[role]: {"level": tuple(v["surfaceLevel"]), "patchInfo": {"type": patch_type[role]}}
                for role in roles
            },
            "resolveFeatureAngle": v["resolveFeatureAngle"],
            "refinementRegions": {},
            "locationInMesh": tuple(float(x) for x in location_in_mesh),
            "allowFreeStandingZoneFaces": "true",
        },
        "snapControls": {
            "nSmoothPatch": v["nSmoothPatch"], "tolerance": v["tolerance"], "nSolveIter": v["nSolveIter"],
            "nRelaxIter": v["nRelaxIter"], "nFeatureSnapIter": v["nFeatureSnapIter"],
            "implicitFeatureSnap": "false", "explicitFeatureSnap": "true", "multiRegionFeatureSnap": "true",
        },
        "addLayersControls": {},
        # The same generated values as meshQualityDict, inlined: the serializer emits no directives.
        "meshQualityControls": {**quality, "nSmoothScale": 4, "errorReduction": 0.75},
        "mergeTolerance": 1e-6,
    }
    return {
        "blockMeshDict": render("dictionary", "system", "blockMeshDict", block_mesh),
        "surfaceFeatureExtractDict": render("dictionary", "system", "surfaceFeatureExtractDict", features),
        "snappyHexMeshDict": render("dictionary", "system", "snappyHexMeshDict", snappy),
        "meshQualityDict": render("dictionary", "system", "meshQualityDict", quality),
    }
