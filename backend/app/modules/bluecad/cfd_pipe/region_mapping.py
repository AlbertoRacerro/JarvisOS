"""Explicit native-kernel CFD face mapping and geometric admission checks."""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.bluecad.assembly import _frame_placement, assemble_parts
from app.modules.bluecad.spec import SpecValidationError, canonical_json, canonicalize_geometry_spec


class RegionMappingError(ValueError):
    """Repairable refusal with the source identities implicated by the check."""

    def __init__(self, code: str, identities: list[str], message: str) -> None:
        super().__init__(message)
        self.code = code
        self.identities = sorted(set(identities))


@dataclass(frozen=True)
class NativeCadSolid:
    """One kernel solid from a native Design CAD candidate, in declared source units.

    ``shape`` is already placed in candidate coordinates; ``transform`` records the
    placement that produced it. It must not be applied a second time.
    """

    part_id: str
    shape: Any
    units: Literal["mm", "m"]
    transform: tuple[tuple[float, float, float, float], ...]
    units_provenance: str = "source_declared"


class NamedPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    faces: tuple[str, ...] = Field(min_length=1)


class RegionMapping(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal["bluecad_cfd_region_mapping_v1"] = "bluecad_cfd_region_mapping_v1"
    candidate_digest: str = Field(pattern=r"^[a-z0-9_]+:[0-9a-f]{64}$")
    enclosure_id: str = Field(min_length=1)
    solid_id: str = Field(min_length=1)
    inlet: NamedPatch
    outlet: NamedPatch
    enclosure_wall: NamedPatch
    solid_wall: NamedPatch


@dataclass(frozen=True)
class CheckedRegion:
    mapping: RegionMapping
    enclosure: NativeCadSolid
    solid: NativeCadSolid
    faces: dict[str, Any]
    face_sources: dict[str, NativeCadSolid]
    tolerance_m: float
    clearance_m: float
    fluid_volume_m3: float
    kernel_version: str


def metres_per_unit(units: str) -> float:
    """Metres per declared source unit; anything else is unverified."""
    if units == "mm":
        return 0.001
    if units == "m":
        return 1.0
    raise RegionMappingError("units_unverified", [], f"Unsupported or missing units: {units!r}")


def _face_signature(face: Any) -> str:
    bbox = face.bounding_box()
    payload = {
        "type": str(face.geom_type),
        "area": round(float(face.area), 9) + 0.0,
        "center": [round(float(v), 9) + 0.0 for v in face.center()],
        "min": [round(float(v), 9) + 0.0 for v in bbox.min],
        "max": [round(float(v), 9) + 0.0 for v in bbox.max],
    }
    return hashlib.sha256(canonical_json(payload).encode()).hexdigest()[:20]


def face_catalogue(solid: NativeCadSolid) -> dict[str, Any]:
    """Bind names to actual face objects in one source solid, refusing ambiguity."""
    if not solid.part_id:
        raise RegionMappingError("source_unverified", [], "Missing native part identity")
    seen: set[str] = set()
    faces: dict[str, Any] = {}
    for face in solid.shape.faces():
        signature = _face_signature(face)
        identity = f"{solid.part_id}:face:{signature}"
        if identity in seen:
            raise RegionMappingError("ambiguous_face", [identity], "Indistinguishable source faces")
        seen.add(identity)
        faces[identity] = face
    return dict(sorted(faces.items()))


def _validate_solid(solid: NativeCadSolid) -> None:
    try:
        valid = bool(solid.shape.is_valid)
        from OCP.BRep import BRep_Tool
        from OCP.BRepCheck import BRepCheck_Analyzer

        analyzer_valid = bool(BRepCheck_Analyzer(solid.shape.wrapped).IsValid())
        count = len(solid.shape.solids())
        shell_list = solid.shape.shells()
        shells = len(shell_list)
        # is_manifold is False for valid closed solids with degenerate edges (sphere).
        closed = shells == 1 and bool(BRep_Tool.IsClosed_s(shell_list[0].wrapped))
    except Exception as exc:
        raise RegionMappingError("kernel_unverified", [solid.part_id], "Kernel validity check unavailable") from exc
    if not valid or not analyzer_valid or not closed or count != 1 or shells != 1:
        raise RegionMappingError("invalid_solid", [solid.part_id], "Source must be one valid solid with one closed shell")
    if not math.isfinite(float(solid.shape.volume)) or solid.shape.volume <= 0:
        raise RegionMappingError("invalid_solid", [solid.part_id], "Source has no positive finite volume")


def _metre_shape(shape: Any, factor: float, bd: Any) -> Any:
    # build123d scales about the shape location, leaving its translation unchanged.
    position = shape.location.position
    correction = tuple(float(value) * (factor - 1) for value in position)
    return bd.Pos(*correction) * shape.scale(factor)


def check_region(mapping: RegionMapping, enclosure: NativeCadSolid, solid: NativeCadSolid) -> CheckedRegion:
    """Check explicit patch coverage, strict containment and one connected fluid region."""
    import build123d as bd

    if enclosure.part_id == solid.part_id or (mapping.enclosure_id, mapping.solid_id) != (
        enclosure.part_id, solid.part_id
    ):
        raise RegionMappingError("source_mismatch", [mapping.enclosure_id, mapping.solid_id], "Source parts differ")
    for item in (enclosure, solid):
        metres_per_unit(item.units)
        if len(item.transform) != 4 or any(len(row) != 4 or not all(math.isfinite(v) for v in row) for row in item.transform):
            raise RegionMappingError("transform_unverified", [item.part_id], "Missing or invalid source transform")
        _validate_solid(item)
    enclosure_faces = face_catalogue(enclosure)
    solid_faces = face_catalogue(solid)
    all_faces = {**enclosure_faces, **solid_faces}
    face_sources = {**{identity: enclosure for identity in enclosure_faces},
                    **{identity: solid for identity in solid_faces}}
    patches = (mapping.inlet, mapping.outlet, mapping.enclosure_wall, mapping.solid_wall)
    names = [patch.name for patch in patches]
    if len(set(names)) != len(names):
        raise RegionMappingError("duplicate_patch_name", names, "Patch names must be unique")
    assigned: dict[str, str] = {}
    # Inlet and outlet may sit on either part (a sparger or nozzle on an internal body); walls stay on their own part.
    for patch, allowed in zip(patches, (all_faces, all_faces, enclosure_faces, solid_faces), strict=True):
        for identity in patch.faces:
            if identity not in allowed:
                raise RegionMappingError("wrong_or_unknown_face", [identity], f"Face is not on {patch.name}")
            if identity in assigned:
                raise RegionMappingError("overlapping_assignment", [identity], f"Face is also on {assigned[identity]}")
            assigned[identity] = patch.name
    missing = sorted(all_faces.keys() - assigned.keys())
    if missing:
        raise RegionMappingError("missing_assignment", missing, "Every source face needs a patch")

    scale = metres_per_unit(enclosure.units)
    other_scale = metres_per_unit(solid.units)
    box = enclosure.shape.bounding_box()
    coords = [float(v) * scale for v in (*box.min, *box.max)]
    diagonal = math.dist(coords[:3], coords[3:])
    maximum = max(map(abs, coords))
    tolerance = max(1e-7, 1e-6 * max(diagonal, maximum))
    try:
        # Scale independently before Boolean operations; mixed units are explicit.
        outer = _metre_shape(enclosure.shape, scale, bd)
        inner = _metre_shape(solid.shape, other_scale, bd)
        overlap = outer & inner
        clearance = float(outer.shells()[0].distance_to(inner.shells()[0]))
        volume_error = abs(float(overlap.volume) - float(inner.volume))
        volume_slack = 1e-10 * float(inner.volume)
        fluid = outer - inner
        connected = (len(fluid.solids()) == 1 and len(fluid.shells()) == 2
                     and bool(fluid.is_valid) and math.isfinite(float(fluid.volume))
                     and float(fluid.volume) > 0)
    except Exception as exc:
        raise RegionMappingError("kernel_unverified", [enclosure.part_id, solid.part_id], "Containment check unavailable") from exc
    if not math.isfinite(clearance) or clearance <= tolerance or volume_error > volume_slack:
        raise RegionMappingError("containment_unverified", [enclosure.part_id, solid.part_id], "Solid intersects or is too close to enclosure")
    if not connected:
        raise RegionMappingError("disconnected_fluid", [enclosure.part_id, solid.part_id], "Fluid is not one connected region")
    return CheckedRegion(mapping, enclosure, solid, all_faces, face_sources, tolerance, clearance,
                         float(fluid.volume), getattr(bd, "__version__", "unknown"))


def native_candidate_solids(geometry_spec: dict[str, Any]) -> tuple[str, dict[str, NativeCadSolid]]:
    """Rebuild exactly two native Design CAD parts from their stored GeometrySpec."""
    try:
        canonical = canonicalize_geometry_spec(geometry_spec)
    except SpecValidationError as exc:
        raise RegionMappingError("source_unverified", [], "Native candidate GeometrySpec is invalid") from exc
    if len(canonical["parts"]) != 2 or canonical.get("connections"):
        raise RegionMappingError("source_unsupported", [part["part_id"] for part in canonical["parts"]],
                                 "Candidate must contain exactly two unconnected native solids")
    try:
        built = assemble_parts(canonical)
    except Exception as exc:
        raise RegionMappingError("kernel_unverified", [part["part_id"] for part in canonical["parts"]],
                                 "Native candidate cannot be rebuilt") from exc
    sources: dict[str, NativeCadSolid] = {}
    for part in canonical["parts"]:
        # Same yaw-only placement the assembly applied to the built shape.
        rot, (x, y, z) = _frame_placement(part.get("frame"))
        if isinstance(rot, tuple):
            r0, r1, r2 = rot
            transform = (
                (r0[0], r0[1], r0[2], x),
                (r1[0], r1[1], r1[2], y),
                (r2[0], r2[1], r2[2], z),
                (0.0, 0.0, 0.0, 1.0),
            )
        else:
            c, s = math.cos(rot), math.sin(rot)
            transform = ((c, -s, 0.0, x), (s, c, 0.0, y), (0.0, 0.0, 1.0, z),
                         (0.0, 0.0, 0.0, 1.0))
        part_id = part["part_id"]
        sources[part_id] = NativeCadSolid(part_id, built[part_id].shape, "mm", transform,
                                           "bluecad_geometry_spec_v0_1")
    return canonical["spec_id"], sources


def mapped_native_sources(mapping: RegionMapping, geometry_spec: dict[str, Any]) -> tuple[NativeCadSolid, NativeCadSolid]:
    """Return the mapped enclosure and solid, refusing a candidate changed since mapping."""
    digest, sources = native_candidate_solids(geometry_spec)
    if digest != mapping.candidate_digest:
        raise RegionMappingError("source_mismatch", [mapping.enclosure_id, mapping.solid_id],
                                 "Candidate GeometrySpec changed since mapping")
    try:
        return sources[mapping.enclosure_id], sources[mapping.solid_id]
    except KeyError as exc:
        raise RegionMappingError("source_mismatch", [str(exc.args[0])], "Mapped native part is missing") from exc


def check_native_candidate(mapping: RegionMapping, geometry_spec: dict[str, Any]) -> CheckedRegion:
    return check_region(mapping, *mapped_native_sources(mapping, geometry_spec))
