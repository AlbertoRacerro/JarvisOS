"""Standalone, source-free STEP verifier and fluid-geometry measurer (spec 519).

Run ONLY as an isolated subprocess (``python -I step_verifier.py``) reading a JSON
request on stdin and writing a strict JSON response on stdout. Never executes
user-authored source and never imports ``app.*``.
"""

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import resource
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any

# Exit codes matching studio_runtime/worker.py and fluid_measurements._VERIFIER_EXIT_LIMITS.
EXIT_MEMORY, EXIT_FILE, EXIT_SCRATCH = 3, 4, 5

# cap: OS/IPC safety limit on STEP file size streamed into isolated OCCT verifier
MAX_STEP_BYTES = 64 * 1024 * 1024
# cap: OS/IPC safety limit on JSON request payload read by isolated STEP verifier
MAX_REQUEST_BYTES = 1024 * 1024
# cap: OS/IPC safety limit on JSON response emitted by isolated STEP verifier (refuses rather than truncates)
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
# cap: OS RLIMIT_AS memory ceiling applied before importing OCP to prevent host OOM
MAX_MEMORY_BYTES = 4 * 1024 * 1024 * 1024
MAX_CPU_SECONDS = 120
# cap: OS RLIMIT_FSIZE file ceiling for isolated STEP verifier subprocess (matches MAX_STEP_BYTES + 1 MiB)
MAX_FILE_BYTES = MAX_STEP_BYTES + 1024 * 1024
DEFAULT_LINEAR_REL_TOL = 1e-6
DEFAULT_AREA_REL_TOL = 1e-5
DEFAULT_VOLUME_REL_TOL = 1e-5
DEFAULT_NORMAL_TOL = 1e-6
DEFAULT_ABS_LENGTH_TOL_M = 1e-9

# Canonical SI unit expectations matching region_mapping.py::metres_per_unit.
_EXPECTED_UNITS: dict[str, tuple[float, str]] = {
    "mm": (0.001, "millimetre"),
    "m": (1.0, "metre"),
}

_KNOWN_CONVERSION_UNITS_M: dict[str, float] = {
    "MM": 0.001,
    "MILLIMETRE": 0.001,
    "MILLIMETER": 0.001,
    "CM": 0.01,
    "CENTIMETRE": 0.01,
    "CENTIMETER": 0.01,
    "M": 1.0,
    "METRE": 1.0,
    "METER": 1.0,
    "INCH": 0.0254,
    "IN": 0.0254,
    "FOOT": 0.3048,
    "FT": 0.3048,
    "YARD": 0.9144,
    "YD": 0.9144,
}


class VerificationError(ValueError):
    def __init__(self, code: str, message: str, identities: list[str] | None = None,
                 detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.identities = sorted(set(identities or ()))
        self.detail = detail or {}


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _apply_resource_limits() -> None:
    """Apply fixed resource ceilings before importing OCP, without raising tighter inherited limits."""
    # RLIMIT_NPROC is per-UID on Linux outside a user namespace, so it is intentionally not set here.
    for kind, desired in (
        (resource.RLIMIT_AS, MAX_MEMORY_BYTES),
        (resource.RLIMIT_CPU, MAX_CPU_SECONDS),
        (resource.RLIMIT_FSIZE, MAX_FILE_BYTES),
    ):
        soft, hard = resource.getrlimit(kind)
        target = desired
        if hard != resource.RLIM_INFINITY:
            target = min(target, hard)
        if soft != resource.RLIM_INFINITY:
            target = min(target, soft)
        resource.setrlimit(kind, (target, target))


def _finite(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, ValueError):
        return False


def _norm_vec(v: tuple[float, float, float]) -> float:
    return math.hypot(float(v[0]), float(v[1]), float(v[2]))


def _dot(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _sub(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _unit_vec(v: tuple[float, float, float]) -> tuple[float, float, float]:
    n = _norm_vec(v)
    if not math.isfinite(n) or n <= 0.0:
        raise VerificationError("invalid_geometry", "Zero or non-finite direction vector.")
    return (v[0] / n, v[1] / n, v[2] / n)


def _open_regular_file_nofollow(step_path: str, *, root_dir: str | None = None) -> int:
    if not isinstance(step_path, str) or not step_path:
        raise VerificationError("step_file_invalid", "STEP path must be a non-empty string.")
    path = Path(step_path)
    if not path.is_absolute() or ".." in path.parts or "." in path.parts:
        raise VerificationError("step_file_invalid", "STEP path must be a normalized absolute path.")

    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
    nofollow = os.O_NOFOLLOW
    file_flags = os.O_RDONLY | nofollow | os.O_NONBLOCK | os.O_CLOEXEC

    if root_dir is not None:
        if not isinstance(root_dir, str) or not root_dir:
            raise VerificationError("step_file_invalid", "STEP root_dir must be a non-empty string.")
        root = Path(root_dir)
        if not root.is_absolute() or ".." in root.parts or "." in root.parts:
            raise VerificationError("step_file_invalid", "STEP root_dir must be a normalized absolute path.")
        try:
            rel = path.relative_to(root)
        except ValueError as exc:
            raise VerificationError("step_file_invalid", "STEP path is outside the pinned root directory.") from exc
        if not rel.parts:
            raise VerificationError("step_file_invalid", "STEP path must name a file inside root_dir.")
        anchor = os.fspath(root)
        segments = rel.parts
    else:
        if len(path.parts) < 2:
            raise VerificationError("step_file_invalid", "STEP path must name a regular file.")
        anchor = "/"
        segments = path.parts[1:]

    cur_fd: int | None = None
    try:
        cur_fd = os.open(anchor, dir_flags)
        for segment in segments[:-1]:
            next_fd = os.open(segment, dir_flags | nofollow, dir_fd=cur_fd)
            os.close(cur_fd)
            cur_fd = next_fd
        file_fd = os.open(segments[-1], file_flags, dir_fd=cur_fd)
    except OSError as exc:
        raise VerificationError("step_file_invalid", f"STEP file cannot be opened safely: {exc}") from exc
    finally:
        if cur_fd is not None:
            os.close(cur_fd)
    return file_fd


def _copy_pinned_step(step_path: str, expected_sha256: str, dst_path: Path, *, root_dir: str | None = None) -> None:
    """Stream hash-pinned STEP bytes into an isolated regular file without full in-memory buffering."""
    if not isinstance(expected_sha256, str) or len(expected_sha256) != 64:
        raise VerificationError("step_hash_mismatch", "Expected STEP SHA-256 digest is invalid.")
    header_magic = b"ISO-10303-21;"
    fd = _open_regular_file_nofollow(step_path, root_dir=root_dir)
    dst_fd: int | None = None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise VerificationError("step_file_invalid", "STEP path is not a regular file.")
        if info.st_size == 0:
            raise VerificationError("step_file_invalid", "STEP file is empty.")
        if info.st_size > MAX_STEP_BYTES:
            raise VerificationError("step_file_invalid", f"STEP file exceeds {MAX_STEP_BYTES} byte limit.")
        dst_fd = os.open(dst_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        digest = hashlib.sha256()
        header = b""
        header_checked = False
        total = 0
        while True:
            chunk = os.read(fd, min(1 << 20, MAX_STEP_BYTES + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_STEP_BYTES:
                raise VerificationError("step_file_invalid", f"STEP file exceeds {MAX_STEP_BYTES} byte limit.")
            if not header_checked:
                header += chunk[: max(0, len(header_magic) - len(header))]
                if len(header) >= len(header_magic):
                    if not header.startswith(header_magic):
                        raise VerificationError("step_parse_failed", "STEP file does not start with ISO-10303-21 header.")
                    header_checked = True
            digest.update(chunk)
            view = memoryview(chunk)
            while view:
                view = view[os.write(dst_fd, view):]
    finally:
        if dst_fd is not None:
            os.close(dst_fd)
        os.close(fd)
    if total == 0:
        raise VerificationError("step_file_invalid", "STEP file is empty.")
    if not header_checked:
        raise VerificationError("step_parse_failed", "STEP file does not start with ISO-10303-21 header.")
    actual = digest.hexdigest()
    if actual != expected_sha256:
        raise VerificationError(
            "step_hash_mismatch",
            "STEP bytes do not match the pinned SHA-256 digest.",
            detail={"expected_sha256": expected_sha256, "actual_sha256": actual},
        )


def _si_prefix_table() -> dict[Any, tuple[str, float, str]]:
    from OCP.StepBasic import StepBasic_SiPrefix

    return {
        StepBasic_SiPrefix.StepBasic_spMilli: ("mm", 1e-3, "millimetre"),
        StepBasic_SiPrefix.StepBasic_spCenti: ("cm", 1e-2, "centimetre"),
        StepBasic_SiPrefix.StepBasic_spDeci: ("dm", 1e-1, "decimetre"),
        StepBasic_SiPrefix.StepBasic_spMicro: ("um", 1e-6, "micrometre"),
        StepBasic_SiPrefix.StepBasic_spNano: ("nm", 1e-9, "nanometre"),
        StepBasic_SiPrefix.StepBasic_spKilo: ("km", 1e3, "kilometre"),
    }


def _is_length_unit(unit: Any) -> bool:
    from OCP.StepBasic import (
        StepBasic_ConversionBasedUnitAndLengthUnit,
        StepBasic_LengthUnit,
        StepBasic_SiUnitAndLengthUnit,
    )

    return isinstance(
        unit,
        (StepBasic_LengthUnit, StepBasic_SiUnitAndLengthUnit, StepBasic_ConversionBasedUnitAndLengthUnit),
    ) or hasattr(unit, "LengthUnit")


def _resolve_length_unit_entity(
    unit: Any,
    *,
    si_prefixes: dict[Any, tuple[str, float, str]],
    visited: list[Any] | None = None,
    conversion_base_units: list[Any] | None = None,
    depth: int = 0,
) -> tuple[str, float, str, bool]:
    """Return ``(token, metres_per_unit, name, is_conversion_based)`` for a STEP length unit."""
    from OCP.StepBasic import (
        StepBasic_ConversionBasedUnit,
        StepBasic_ConversionBasedUnitAndLengthUnit,
        StepBasic_LengthUnit,
        StepBasic_SiUnit,
        StepBasic_SiUnitAndLengthUnit,
        StepBasic_SiUnitName,
    )

    if depth > 4:
        raise VerificationError("step_unit_invalid", "STEP unit conversion chain is too deep.")
    seen: list[Any] = [] if visited is None else visited
    if any(unit is item for item in seen):
        raise VerificationError("step_unit_invalid", "Cyclic STEP unit conversion definition.")
    seen.append(unit)

    if isinstance(unit, StepBasic_SiUnitAndLengthUnit) or (
        isinstance(unit, StepBasic_SiUnit) and isinstance(unit, StepBasic_LengthUnit)
    ):
        if unit.Name() != StepBasic_SiUnitName.StepBasic_sunMetre:
            raise VerificationError(
                "step_unit_unsupported",
                f"STEP LENGTH_UNIT SI name is not METRE ({unit.Name()}).",
            )
        if not unit.HasPrefix():
            return ("m", 1.0, "metre", False)
        prefix = unit.Prefix()
        if prefix not in si_prefixes:
            raise VerificationError("step_unit_unsupported", f"Unsupported STEP SI prefix: {prefix}.")
        token, factor, label = si_prefixes[prefix]
        return (token, factor, label, False)

    if isinstance(unit, StepBasic_ConversionBasedUnitAndLengthUnit) or (
        isinstance(unit, StepBasic_ConversionBasedUnit) and isinstance(unit, StepBasic_LengthUnit)
    ):
        dims = unit.Dimensions()
        exponents = (
            float(dims.LengthExponent()),
            float(dims.MassExponent()),
            float(dims.TimeExponent()),
            float(dims.ElectricCurrentExponent()),
            float(dims.ThermodynamicTemperatureExponent()),
            float(dims.AmountOfSubstanceExponent()),
            float(dims.LuminousIntensityExponent()),
        )
        if exponents != (1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0):
            raise VerificationError(
                "step_unit_unsupported",
                f"STEP CONVERSION_BASED_UNIT has non-length dimensional exponents: {exponents}.",
            )
        label_str = unit.Name().ToCString().strip()
        if not label_str:
            raise VerificationError("step_unit_invalid", "STEP CONVERSION_BASED_UNIT has empty name.")
        factor_entity = unit.ConversionFactor()
        if factor_entity is None:
            raise VerificationError("step_unit_invalid", "STEP CONVERSION_BASED_UNIT missing conversion factor.")
        try:
            raw_val = float(factor_entity.ValueComponent())
        except Exception as exc:
            raise VerificationError("step_unit_invalid", "STEP conversion factor is not numeric.") from exc
        if not _finite(raw_val) or raw_val <= 0.0:
            raise VerificationError("step_unit_invalid", "STEP conversion factor must be finite and positive.")
        unit_comp = factor_entity.UnitComponent()
        if unit_comp is None:
            raise VerificationError("step_unit_invalid", "STEP conversion factor missing base unit.")
        base_unit = unit_comp.NamedUnit()
        if base_unit is None or not _is_length_unit(base_unit):
            raise VerificationError("step_unit_unsupported", "STEP conversion base unit is not a LENGTH_UNIT.")
        if conversion_base_units is not None:
            conversion_base_units.append(base_unit)
        _base_tok, base_m, _base_name, _base_conv = _resolve_length_unit_entity(
            base_unit,
            si_prefixes=si_prefixes,
            visited=seen,
            conversion_base_units=conversion_base_units,
            depth=depth + 1,
        )
        total_m = raw_val * base_m
        if not _finite(total_m) or total_m <= 0.0:
            raise VerificationError("step_unit_invalid", "Resolved STEP length factor is not finite and positive.")
        known = _KNOWN_CONVERSION_UNITS_M.get(label_str.upper())
        if known is not None and not math.isclose(total_m, known, rel_tol=1e-9, abs_tol=0.0):
            raise VerificationError(
                "step_unit_inconsistent",
                f"STEP CONVERSION_BASED_UNIT {label_str!r} claims {total_m!r} m instead of {known!r} m.",
            )
        return (label_str.lower(), total_m, label_str, True)

    raise VerificationError("step_unit_unsupported", f"Unsupported STEP LENGTH_UNIT entity: {type(unit).__name__}.")


def _verify_step_units(reader: Any, expected_unit: str) -> dict[str, Any]:
    from OCP.TColStd import TColStd_SequenceOfAsciiString

    if expected_unit not in _EXPECTED_UNITS:
        raise VerificationError("unit_unverified", f"Unsupported or missing expected unit: {expected_unit!r}")
    expected_m, expected_label = _EXPECTED_UNITS[expected_unit]

    model = reader.StepModel()
    if model is None:
        raise VerificationError("step_parse_failed", "STEP model unavailable after reading file.")

    si_prefixes = _si_prefix_table()
    context_units: list[tuple[str, float, str, bool]] = []
    conversion_base_units: list[Any] = []
    context_count = 0
    seen_context_units: list[Any] = []

    for idx in range(1, model.NbEntities() + 1):
        ent = model.Value(idx)
        if not hasattr(ent, "GlobalUnitAssignedContext"):
            continue
        context_count += 1
        guac = ent.GlobalUnitAssignedContext()
        found_in_ctx: list[tuple[str, float, str, bool]] = []
        for j in range(1, guac.NbUnits() + 1):
            u = guac.UnitsValue(j)
            if _is_length_unit(u):
                seen_context_units.append(u)
                found_in_ctx.append(
                    _resolve_length_unit_entity(
                        u, si_prefixes=si_prefixes, conversion_base_units=conversion_base_units
                    )
                )
        if not found_in_ctx:
            raise VerificationError("step_unit_missing", "A STEP unit context has no LENGTH_UNIT entry.")
        if len(found_in_ctx) > 1:
            raise VerificationError("step_unit_ambiguous", "A STEP unit context declares multiple LENGTH_UNIT entries.")
        context_units.append(found_in_ctx[0])

    if context_count == 0:
        raise VerificationError("step_unit_missing", "STEP file has no GLOBAL_UNIT_ASSIGNED_CONTEXT.")

    first_tok, first_m, first_name, first_is_conv = context_units[0]
    for tok, factor, name, is_conv in context_units[1:]:
        if tok != first_tok or is_conv != first_is_conv or not math.isclose(
            factor, first_m, rel_tol=1e-12, abs_tol=0.0
        ):
            raise VerificationError(
                "step_unit_ambiguous",
                f"Conflicting STEP LENGTH_UNIT contexts: {first_name!r} ({first_m}) vs {name!r} ({factor}).",
            )

    # Check for stray LENGTH_UNIT entities not attached to a context and not referenced as a conversion base.
    for idx in range(1, model.NbEntities() + 1):
        ent = model.Value(idx)
        if _is_length_unit(ent) and not any(ent is item for item in seen_context_units):
            if any(ent is item for item in conversion_base_units):
                continue
            tok, factor, name, is_conv = _resolve_length_unit_entity(ent, si_prefixes=si_prefixes)
            if tok != first_tok or is_conv != first_is_conv or not math.isclose(
                factor, first_m, rel_tol=1e-12, abs_tol=0.0
            ):
                raise VerificationError(
                    "step_unit_ambiguous",
                    f"Stray STEP LENGTH_UNIT disagrees with context unit: {name!r} ({factor}) vs {first_name!r} ({first_m}).",
                )

    # Cross-check against OCCT's own FileUnits parser.
    len_units = TColStd_SequenceOfAsciiString()
    ang_units = TColStd_SequenceOfAsciiString()
    sol_units = TColStd_SequenceOfAsciiString()
    reader.FileUnits(len_units, ang_units, sol_units)
    raw_file_units = [len_units.Value(i).ToCString() for i in range(1, len_units.Length() + 1)]
    normalized_file_units = {item.strip().lower() for item in raw_file_units if item.strip()}
    if not raw_file_units or len(normalized_file_units) != 1:
        raise VerificationError(
            "step_unit_inconsistent",
            f"OCCT FileUnits reported missing or ambiguous length units: {raw_file_units!r}.",
        )
    reported = next(iter(normalized_file_units))
    if reported != first_name.strip().lower():
        raise VerificationError(
            "step_unit_inconsistent",
            f"OCCT FileUnits ({reported!r}) disagrees with parsed STEP entity unit ({first_name!r}).",
        )

    # Conversion-based wrappers are not accepted for canonical SI mm/m declarations.
    if first_is_conv:
        raise VerificationError(
            "step_unit_mismatch",
            f"STEP file uses conversion-based unit {first_name!r}; expected canonical SI {expected_label!r} ({expected_unit}).",
            detail={"parsed_unit": first_name, "parsed_factor_m": first_m, "expected_unit": expected_unit},
        )
    if first_tok != expected_unit or not math.isclose(first_m, expected_m, rel_tol=1e-12, abs_tol=0.0):
        raise VerificationError(
            "step_unit_mismatch",
            f"STEP length unit {first_name!r} ({first_tok}) does not match declared expected unit {expected_label!r} ({expected_unit}).",
            detail={"parsed_unit": first_tok, "parsed_factor_m": first_m, "expected_unit": expected_unit},
        )

    return {
        "parsed_step_unit": first_tok,
        "parsed_step_unit_name": first_name,
        "declared_unit": expected_unit,
        "expected_unit": expected_unit,
        "length_to_m_factor": expected_m,
        "area_to_m2_factor": expected_m ** 2,
        "volume_to_m3_factor": expected_m ** 3,
        "occt_system_length_unit_mm": float(reader.SystemLengthUnit()),
        "file_units_raw": raw_file_units,
        "unit_context_count": context_count,
    }


def _surface_type_name(stype: Any) -> str:
    from OCP.GeomAbs import (
        GeomAbs_BezierSurface,
        GeomAbs_BSplineSurface,
        GeomAbs_Cone,
        GeomAbs_Cylinder,
        GeomAbs_OffsetSurface,
        GeomAbs_OtherSurface,
        GeomAbs_Plane,
        GeomAbs_Sphere,
        GeomAbs_SurfaceOfExtrusion,
        GeomAbs_SurfaceOfRevolution,
        GeomAbs_Torus,
    )

    mapping = {
        GeomAbs_Plane: "PLANE",
        GeomAbs_Cylinder: "CYLINDER",
        GeomAbs_Cone: "CONE",
        GeomAbs_Sphere: "SPHERE",
        GeomAbs_Torus: "TORUS",
        GeomAbs_BezierSurface: "BEZIER",
        GeomAbs_BSplineSurface: "BSPLINE",
        GeomAbs_SurfaceOfRevolution: "REVOLUTION",
        GeomAbs_SurfaceOfExtrusion: "EXTRUSION",
        GeomAbs_OffsetSurface: "OFFSET",
        GeomAbs_OtherSurface: "OTHER",
    }
    return mapping.get(stype, str(stype))


def _round_coord(value: float) -> float:
    return round(float(value), 12) + 0.0


def _face_signature(surface_type: str, area_m2: float, center_m: tuple[float, float, float],
                    bbox_min_m: tuple[float, float, float], bbox_max_m: tuple[float, float, float]) -> str:
    payload = {
        "type": surface_type,
        "area_m2": round(float(area_m2), 15) + 0.0,
        "center_m": [_round_coord(v) for v in center_m],
        "min_m": [_round_coord(v) for v in bbox_min_m],
        "max_m": [_round_coord(v) for v in bbox_max_m],
    }
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()[:20]


def _inspect_solid(raw_shape: Any, scale_to_m: float, domain_id: str) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, dict[str, Any]]]:
    from OCP.Bnd import Bnd_Box
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepGProp import BRepGProp
    from OCP.BRepTools import BRepTools
    from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Cylinder, GeomAbs_Plane
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import (
        TopAbs_EDGE,
        TopAbs_FACE,
        TopAbs_REVERSED,
        TopAbs_SHELL,
        TopAbs_SOLID,
        TopAbs_VERTEX,
        TopAbs_WIRE,
    )
    from OCP.TopExp import TopExp, TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape

    if raw_shape.IsNull():
        raise VerificationError("invalid_solid", "STEP transfer produced a null shape.")

    solids = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(raw_shape, TopAbs_SOLID, solids)
    if solids.Extent() == 0:
        raise VerificationError("invalid_solid", "STEP contains no closed solid.")
    if solids.Extent() > 1:
        raise VerificationError(
            "multiple_solids",
            f"Expected exactly one solid; found {solids.Extent()}.",
            detail={"solid_count": solids.Extent()},
        )

    solid = TopoDS.Solid_s(solids.FindKey(1))

    # Reject loose shells, faces, edges or vertices outside the single solid.
    for to_find, to_avoid, label in (
        (TopAbs_SHELL, TopAbs_SOLID, "shells outside solid"),
        (TopAbs_FACE, TopAbs_SHELL, "faces outside shell"),
        (TopAbs_EDGE, TopAbs_FACE, "edges outside face"),
        (TopAbs_VERTEX, TopAbs_EDGE, "vertices outside edge"),
    ):
        if TopExp_Explorer(raw_shape, to_find, to_avoid).More():
            raise VerificationError("open_domain", f"STEP shape contains loose {label}.")

    shells = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(solid, TopAbs_SHELL, shells)
    if shells.Extent() != 1:
        raise VerificationError(
            "invalid_solid",
            f"Expected exactly one closed shell; found {shells.Extent()}.",
            detail={"shell_count": shells.Extent()},
        )
    shell = TopoDS.Shell_s(shells.FindKey(1))
    if not bool(BRep_Tool.IsClosed_s(shell)):
        raise VerificationError("open_domain", "Solid shell is not closed.")
    if not bool(BRepCheck_Analyzer(raw_shape).IsValid()) or not bool(BRepCheck_Analyzer(solid).IsValid()):
        raise VerificationError("invalid_solid", "OCCT BRepCheck_Analyzer rejected the solid.")

    vp = GProp_GProps()
    BRepGProp.VolumeProperties_s(solid, vp, 1e-9, True)
    volume_m3 = float(vp.Mass()) * (scale_to_m ** 3)
    if not _finite(volume_m3) or volume_m3 <= 0.0:
        raise VerificationError("invalid_solid", "Solid volume must be positive and finite.")

    sp_total = GProp_GProps()
    BRepGProp.SurfaceProperties_s(solid, sp_total, 1e-9, True)
    solid_surface_m2 = float(sp_total.Mass()) * (scale_to_m ** 2)
    if not _finite(solid_surface_m2) or solid_surface_m2 <= 0.0:
        raise VerificationError("invalid_solid", "Solid surface area must be positive and finite.")

    solid_box = Bnd_Box()
    BRepBndLib.AddOptimal_s(solid, solid_box, False, False)
    sxmin, symin, szmin, sxmax, symax, szmax = solid_box.Get()
    bbox_min_m = (sxmin * scale_to_m, symin * scale_to_m, szmin * scale_to_m)
    bbox_max_m = (sxmax * scale_to_m, symax * scale_to_m, szmax * scale_to_m)
    if not all(_finite(v) for v in (*bbox_min_m, *bbox_max_m)):
        raise VerificationError("invalid_solid", "Solid bounding box contains non-finite values.")

    fmap = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(solid, TopAbs_FACE, fmap)
    if fmap.Extent() == 0:
        raise VerificationError("invalid_solid", "Solid has no faces.")

    faces_public: list[dict[str, Any]] = []
    faces_meta: dict[str, dict[str, Any]] = {}
    seen_ids: set[str] = set()
    summed_area_m2 = 0.0

    for idx in range(1, fmap.Extent() + 1):
        face = TopoDS.Face_s(fmap.FindKey(idx))
        surf = BRepAdaptor_Surface(face, True)
        stype = surf.GetType()
        stype_name = _surface_type_name(stype)

        sp = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, sp, 1e-9, True)
        area_m2 = float(sp.Mass()) * (scale_to_m ** 2)
        if not _finite(area_m2) or area_m2 <= 0.0:
            raise VerificationError("invalid_solid", "Face area must be positive and finite.")
        c = sp.CentreOfMass()
        center_m = (float(c.X()) * scale_to_m, float(c.Y()) * scale_to_m, float(c.Z()) * scale_to_m)

        fbox = Bnd_Box()
        BRepBndLib.AddOptimal_s(face, fbox, False, False)
        xmin, ymin, zmin, xmax, ymax, zmax = fbox.Get()
        fmin_m = (xmin * scale_to_m, ymin * scale_to_m, zmin * scale_to_m)
        fmax_m = (xmax * scale_to_m, ymax * scale_to_m, zmax * scale_to_m)
        if not all(_finite(v) for v in (*center_m, *fmin_m, *fmax_m)):
            raise VerificationError("invalid_solid", "Face geometry contains non-finite values.")

        sig = _face_signature(stype_name, area_m2, center_m, fmin_m, fmax_m)
        face_id = f"{domain_id}:face:{sig}"
        if face_id in seen_ids:
            raise VerificationError(
                "ambiguous_face",
                "Indistinguishable faces detected on the solid; cannot verify explicit face assignment.",
                identities=[face_id],
            )
        seen_ids.add(face_id)
        summed_area_m2 += area_m2

        wmap = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(face, TopAbs_WIRE, wmap)
        wire_count = int(wmap.Extent())

        is_planar = stype == GeomAbs_Plane
        plane_origin_m: list[float] | None = None
        outward_normal: list[float] | None = None
        is_single_circle = False
        circle_radius_m: float | None = None
        circle_center_m: list[float] | None = None
        cylinder_info: dict[str, Any] | None = None

        ori = face.Orientation()
        sign = -1.0 if ori == TopAbs_REVERSED else 1.0

        if is_planar:
            pln = surf.Plane()
            ploc = pln.Location()
            pdir = pln.Axis().Direction()
            nvec = _unit_vec((sign * pdir.X(), sign * pdir.Y(), sign * pdir.Z()))
            plane_origin_m = [float(ploc.X()) * scale_to_m, float(ploc.Y()) * scale_to_m, float(ploc.Z()) * scale_to_m]
            outward_normal = list(nvec)

            if wire_count == 1:
                outer = BRepTools.OuterWire_s(face)
                emap = TopTools_IndexedMapOfShape()
                TopExp.MapShapes_s(outer, TopAbs_EDGE, emap)
                if emap.Extent() == 1:
                    edge = TopoDS.Edge_s(emap.FindKey(1))
                    curve = BRepAdaptor_Curve(edge)
                    if curve.GetType() == GeomAbs_Circle:
                        circ = curve.Circle()
                        rad_m = float(circ.Radius()) * scale_to_m
                        cc = circ.Location()
                        # Confirm closed full circle (2*pi parameter span).
                        span = abs(float(curve.LastParameter()) - float(curve.FirstParameter()))
                        if _finite(rad_m) and rad_m > 0.0 and math.isclose(span, 2.0 * math.pi, rel_tol=1e-6):
                            is_single_circle = True
                            circle_radius_m = rad_m
                            circle_center_m = [
                                float(cc.X()) * scale_to_m,
                                float(cc.Y()) * scale_to_m,
                                float(cc.Z()) * scale_to_m,
                            ]
        elif stype == GeomAbs_Cylinder:
            cyl = surf.Cylinder()
            ax = cyl.Axis()
            aloc = ax.Location()
            adir = ax.Direction()
            cylinder_info = {
                "radius_m": float(cyl.Radius()) * scale_to_m,
                "axis_origin_m": (
                    float(aloc.X()) * scale_to_m,
                    float(aloc.Y()) * scale_to_m,
                    float(aloc.Z()) * scale_to_m,
                ),
                "axis_direction": _unit_vec((adir.X(), adir.Y(), adir.Z())),
            }

        pub = {
            "face_id": face_id,
            "surface_type": stype_name,
            "area_m2": area_m2,
            "center_m": list(center_m),
            "plane_origin_m": plane_origin_m,
            "outward_normal": outward_normal,
            "is_planar": is_planar,
            "is_single_circle": is_single_circle,
            "circle_radius_m": circle_radius_m,
            "circle_center_m": circle_center_m,
            "wire_count": wire_count,
        }
        faces_public.append(pub)
        faces_meta[face_id] = {**pub, "cylinder": cylinder_info}

    if abs(summed_area_m2 - solid_surface_m2) > DEFAULT_AREA_REL_TOL * max(summed_area_m2, solid_surface_m2):
        raise VerificationError("invalid_solid", "Sum of face areas disagrees with solid surface area.")

    faces_public.sort(key=lambda item: item["face_id"])
    summary = {
        "solid_count": 1,
        "shell_count": 1,
        "volume_m3": volume_m3,
        "total_surface_area_m2": summed_area_m2,
        "bbox_min_m": list(bbox_min_m),
        "bbox_max_m": list(bbox_max_m),
    }
    return summary, faces_public, faces_meta


def _check_straight_circular_bore(
    *,
    inlet_ids: list[str],
    outlet_ids: list[str],
    wall_ids: list[str],
    faces_meta: dict[str, dict[str, Any]],
    inlet_area_m2: float,
    outlet_area_m2: float,
    wetted_wall_area_m2: float,
    volume_m3: float,
) -> dict[str, Any]:
    def fail(code: str, reason: str, **extra: Any) -> dict[str, Any]:
        return {
            "verified": False,
            "code": code,
            "reason": reason,
            "diameter_m": None,
            "radius_m": None,
            "length_m": None,
            "axis_origin_m": None,
            "axis_direction": None,
            "inlet_normal_dot_axis": extra.get("inlet_normal_dot_axis"),
            "outlet_normal_dot_axis": extra.get("outlet_normal_dot_axis"),
            "inlet_outlet_normal_dot": extra.get("inlet_outlet_normal_dot"),
            "inlet_outlet_area_rel_diff": extra.get("inlet_outlet_area_rel_diff"),
            "wall_area_rel_error": extra.get("wall_area_rel_error"),
            "volume_rel_error": extra.get("volume_rel_error"),
        }

    area_rel_diff = abs(inlet_area_m2 - outlet_area_m2) / max(inlet_area_m2, outlet_area_m2)
    if len(inlet_ids) != 1 or len(outlet_ids) != 1:
        return fail(
            "multi_face_end_cap",
            "Straight circular bore requires exactly one planar circular face for inlet and one for outlet.",
            inlet_outlet_area_rel_diff=area_rel_diff,
        )

    f_in = faces_meta[inlet_ids[0]]
    f_out = faces_meta[outlet_ids[0]]
    if not f_in["is_planar"] or not f_out["is_planar"]:
        return fail(
            "non_planar_end_cap",
            "Inlet and outlet faces must both be planar for a straight circular bore.",
            inlet_outlet_area_rel_diff=area_rel_diff,
        )

    n_in = tuple(f_in["outward_normal"])
    n_out = tuple(f_out["outward_normal"])
    nn_dot = _dot(n_in, n_out)

    if not f_in["is_single_circle"] or not f_out["is_single_circle"]:
        return fail(
            "non_circular_section",
            "Inlet and outlet faces must each be bounded by a single full circle with no inner holes.",
            inlet_outlet_normal_dot=nn_dot,
            inlet_outlet_area_rel_diff=area_rel_diff,
        )

    r_in = float(f_in["circle_radius_m"])
    r_out = float(f_out["circle_radius_m"])
    c_in = tuple(float(v) for v in f_in["circle_center_m"])
    c_out = tuple(float(v) for v in f_out["circle_center_m"])
    r_avg = 0.5 * (r_in + r_out)

    if abs(r_in - r_out) > max(DEFAULT_ABS_LENGTH_TOL_M, DEFAULT_LINEAR_REL_TOL * max(r_in, r_out)):
        return fail(
            "section_radius_mismatch",
            "Inlet and outlet circular radii differ; tapered or asymmetric domains have no single bore length.",
            inlet_outlet_normal_dot=nn_dot,
            inlet_outlet_area_rel_diff=area_rel_diff,
        )

    if area_rel_diff > DEFAULT_AREA_REL_TOL:
        return fail(
            "section_area_mismatch",
            "Inlet and outlet cross-sectional areas disagree beyond tolerance.",
            inlet_outlet_normal_dot=nn_dot,
            inlet_outlet_area_rel_diff=area_rel_diff,
        )

    expected_cap_area = math.pi * r_avg * r_avg
    for label, actual_area in (("inlet", inlet_area_m2), ("outlet", outlet_area_m2)):
        if abs(actual_area - expected_cap_area) > DEFAULT_AREA_REL_TOL * max(actual_area, expected_cap_area):
            return fail(
                "section_area_inconsistent",
                f"{label.title()} face area disagrees with circular area pi*r^2.",
                inlet_outlet_normal_dot=nn_dot,
                inlet_outlet_area_rel_diff=area_rel_diff,
            )

    if nn_dot > -1.0 + DEFAULT_NORMAL_TOL:
        return fail(
            "unaligned_end_planes",
            "Inlet and outlet planes are not parallel with opposed outward normals.",
            inlet_outlet_normal_dot=nn_dot,
            inlet_outlet_area_rel_diff=area_rel_diff,
        )

    axis_vec = _sub(c_out, c_in)
    length_m = _norm_vec(axis_vec)
    if not _finite(length_m) or length_m <= DEFAULT_ABS_LENGTH_TOL_M:
        return fail(
            "degenerate_bore_length",
            "Distance between inlet and outlet circle centers is not positive.",
            inlet_outlet_normal_dot=nn_dot,
            inlet_outlet_area_rel_diff=area_rel_diff,
        )
    axis_dir = (axis_vec[0] / length_m, axis_vec[1] / length_m, axis_vec[2] / length_m)
    in_dot_axis = _dot(n_in, axis_dir)
    out_dot_axis = _dot(n_out, axis_dir)

    if out_dot_axis < 1.0 - DEFAULT_NORMAL_TOL or in_dot_axis > -1.0 + DEFAULT_NORMAL_TOL:
        return fail(
            "skewed_end_planes",
            "End planes are not orthogonal to the axis connecting the inlet and outlet centers.",
            inlet_normal_dot_axis=in_dot_axis,
            outlet_normal_dot_axis=out_dot_axis,
            inlet_outlet_normal_dot=nn_dot,
            inlet_outlet_area_rel_diff=area_rel_diff,
        )

    axis_line_tol = max(DEFAULT_ABS_LENGTH_TOL_M, DEFAULT_LINEAR_REL_TOL * r_avg)
    rad_tol = max(DEFAULT_ABS_LENGTH_TOL_M, DEFAULT_LINEAR_REL_TOL * r_avg)
    for wid in wall_ids:
        wmeta = faces_meta[wid]
        cyl = wmeta.get("cylinder")
        if cyl is None:
            return fail(
                "non_cylindrical_wall",
                f"Wall face {wid} is {wmeta['surface_type']}, not a cylindrical bore wall.",
                inlet_normal_dot_axis=in_dot_axis,
                outlet_normal_dot_axis=out_dot_axis,
                inlet_outlet_normal_dot=nn_dot,
                inlet_outlet_area_rel_diff=area_rel_diff,
            )
        if abs(cyl["radius_m"] - r_avg) > rad_tol:
            return fail(
                "wall_radius_mismatch",
                "Cylindrical wall radius disagrees with inlet/outlet radius.",
                inlet_normal_dot_axis=in_dot_axis,
                outlet_normal_dot_axis=out_dot_axis,
                inlet_outlet_normal_dot=nn_dot,
                inlet_outlet_area_rel_diff=area_rel_diff,
            )
        cyl_dir = cyl["axis_direction"]
        if abs(_dot(cyl_dir, axis_dir)) < 1.0 - DEFAULT_NORMAL_TOL:
            return fail(
                "wall_axis_misaligned",
                "Cylindrical wall axis is not parallel to the bore axis.",
                inlet_normal_dot_axis=in_dot_axis,
                outlet_normal_dot_axis=out_dot_axis,
                inlet_outlet_normal_dot=nn_dot,
                inlet_outlet_area_rel_diff=area_rel_diff,
            )
        offset = _sub(c_in, cyl["axis_origin_m"])
        perp_dist = _norm_vec(_cross(offset, cyl_dir))
        if perp_dist > axis_line_tol:
            return fail(
                "wall_axis_offset",
                "Cylindrical wall axis does not pass through the inlet circle center.",
                inlet_normal_dot_axis=in_dot_axis,
                outlet_normal_dot_axis=out_dot_axis,
                inlet_outlet_normal_dot=nn_dot,
                inlet_outlet_area_rel_diff=area_rel_diff,
            )

    expected_wall_area = 2.0 * math.pi * r_avg * length_m
    wall_rel_err = abs(wetted_wall_area_m2 - expected_wall_area) / max(wetted_wall_area_m2, expected_wall_area)
    if wall_rel_err > DEFAULT_AREA_REL_TOL:
        return fail(
            "wall_area_inconsistent",
            "Wetted wall area disagrees with 2*pi*r*L for a straight constant circular bore.",
            inlet_normal_dot_axis=in_dot_axis,
            outlet_normal_dot_axis=out_dot_axis,
            inlet_outlet_normal_dot=nn_dot,
            inlet_outlet_area_rel_diff=area_rel_diff,
            wall_area_rel_error=wall_rel_err,
        )

    expected_volume = math.pi * r_avg * r_avg * length_m
    vol_rel_err = abs(volume_m3 - expected_volume) / max(volume_m3, expected_volume)
    if vol_rel_err > DEFAULT_VOLUME_REL_TOL:
        return fail(
            "volume_inconsistent",
            "Fluid volume disagrees with pi*r^2*L for a straight constant circular bore.",
            inlet_normal_dot_axis=in_dot_axis,
            outlet_normal_dot_axis=out_dot_axis,
            inlet_outlet_normal_dot=nn_dot,
            inlet_outlet_area_rel_diff=area_rel_diff,
            wall_area_rel_error=wall_rel_err,
            volume_rel_error=vol_rel_err,
        )

    return {
        "verified": True,
        "code": None,
        "reason": None,
        "diameter_m": 2.0 * r_avg,
        "radius_m": r_avg,
        "length_m": length_m,
        "axis_origin_m": list(c_in),
        "axis_direction": list(axis_dir),
        "inlet_normal_dot_axis": in_dot_axis,
        "outlet_normal_dot_axis": out_dot_axis,
        "inlet_outlet_normal_dot": nn_dot,
        "inlet_outlet_area_rel_diff": area_rel_diff,
        "wall_area_rel_error": wall_rel_err,
        "volume_rel_error": vol_rel_err,
    }


def _geometry_identity(step_sha256: str, parsed_unit: str, summary: dict[str, Any], face_ids: list[str]) -> str:
    payload = {
        "version": "step_solid_v1",
        "step_sha256": step_sha256,
        "parsed_unit": parsed_unit,
        "solid_count": summary["solid_count"],
        "shell_count": summary["shell_count"],
        "volume_m3": round(float(summary["volume_m3"]), 15) + 0.0,
        "total_surface_area_m2": round(float(summary["total_surface_area_m2"]), 15) + 0.0,
        "faces": sorted(face_ids),
    }
    return "step_solid_v1:" + hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _check_assignment(
    inlet_faces: list[str],
    outlet_faces: list[str],
    wall_faces: list[str],
    all_face_ids: set[str],
) -> None:
    assigned: dict[str, str] = {}
    for role, group in (("inlet", inlet_faces), ("outlet", outlet_faces), ("wall", wall_faces)):
        if not group:
            raise VerificationError("missing_assignment", f"Role {role!r} must assign at least one face.")
        for fid in group:
            if fid not in all_face_ids:
                raise VerificationError("wrong_or_unknown_face", f"Face {fid!r} is not present on the STEP solid.", [fid])
            if fid in assigned:
                raise VerificationError(
                    "overlapping_assignment",
                    f"Face {fid!r} is assigned to both {assigned[fid]!r} and {role!r}.",
                    [fid],
                )
            assigned[fid] = role
    missing = sorted(all_face_ids - set(assigned))
    if missing:
        raise VerificationError(
            "missing_assignment",
            f"Every solid face must be assigned to inlet, outlet, or wall; unassigned: {missing}.",
            missing,
        )


def _handle_request(request: dict[str, Any]) -> dict[str, Any]:
    import OCP
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader

    mode = request.get("mode")
    if mode not in ("inspect", "measure"):
        raise VerificationError("invalid_request", f"Unsupported verifier mode: {mode!r}")

    step_path = request.get("step_path")
    root_dir = request.get("root_dir")
    expected_sha256 = request.get("expected_step_sha256")
    expected_unit = request.get("expected_unit")
    domain_id = request.get("domain_id") or "fluid"

    if not isinstance(step_path, str) or not step_path:
        raise VerificationError("invalid_request", "Missing step_path.")
    if root_dir is not None and (not isinstance(root_dir, str) or not root_dir):
        raise VerificationError("invalid_request", "root_dir must be a non-empty string when provided.")
    if not isinstance(domain_id, str) or not domain_id:
        raise VerificationError("invalid_request", "Missing domain_id.")

    with tempfile.TemporaryDirectory(prefix="jarvis-step-verify-") as temp_dir:
        pinned_copy = Path(temp_dir) / "pinned.step"
        _copy_pinned_step(step_path, expected_sha256, pinned_copy, root_dir=root_dir)
        reader = STEPControl_Reader()
        if hasattr(reader, "SetSystemLengthUnit"):
            reader.SetSystemLengthUnit(1.0)
        status = reader.ReadFile(str(pinned_copy))
        if status != IFSelect_RetDone:
            raise VerificationError("step_parse_failed", "OCCT STEPControl_Reader failed to parse STEP file.")
        unit_evidence = _verify_step_units(reader, expected_unit)
        sys_len_mm = float(reader.SystemLengthUnit())
        if not _finite(sys_len_mm) or sys_len_mm <= 0.0:
            raise VerificationError("step_parse_failed", "OCCT SystemLengthUnit is invalid.")
        # OCCT converts parsed STEP geometry to SystemLengthUnit millimetres.
        occt_scale_to_m = sys_len_mm * 0.001
        transferred = reader.TransferRoots()
        if transferred <= 0:
            raise VerificationError("step_parse_failed", "STEP file transferred no roots.")
        raw_shape = reader.OneShape()

    summary, faces_public, faces_meta = _inspect_solid(raw_shape, occt_scale_to_m, domain_id)
    face_ids = [item["face_id"] for item in faces_public]
    geom_id = _geometry_identity(expected_sha256, unit_evidence["parsed_step_unit"], summary, face_ids)
    kernel_version = f"occt-{getattr(OCP, '__version__', 'unknown')}"

    result: dict[str, Any] = {
        "ok": True,
        "kernel_version": kernel_version,
        "geometry_identity": geom_id,
        "unit_conversion": unit_evidence,
        "summary": summary,
        "faces": faces_public,
    }
    if mode == "inspect":
        return result

    inlet_faces = request.get("inlet_faces")
    outlet_faces = request.get("outlet_faces")
    wall_faces = request.get("wall_faces")
    if not all(isinstance(g, list) and all(isinstance(x, str) for x in g)
               for g in (inlet_faces, outlet_faces, wall_faces)):
        raise VerificationError("invalid_request", "Face assignment lists must be string arrays.")

    _check_assignment(inlet_faces, outlet_faces, wall_faces, set(face_ids))

    inlet_surface_area_m2 = sum(float(faces_meta[fid]["area_m2"]) for fid in inlet_faces)
    outlet_surface_area_m2 = sum(float(faces_meta[fid]["area_m2"]) for fid in outlet_faces)
    wetted_wall_area_m2 = sum(float(faces_meta[fid]["area_m2"]) for fid in wall_faces)
    volume_m3 = float(summary["volume_m3"])

    inlet_section_area_m2 = (
        float(faces_meta[inlet_faces[0]]["area_m2"])
        if len(inlet_faces) == 1 and faces_meta[inlet_faces[0]]["is_planar"]
        else None
    )
    outlet_section_area_m2 = (
        float(faces_meta[outlet_faces[0]]["area_m2"])
        if len(outlet_faces) == 1 and faces_meta[outlet_faces[0]]["is_planar"]
        else None
    )

    bore = _check_straight_circular_bore(
        inlet_ids=inlet_faces,
        outlet_ids=outlet_faces,
        wall_ids=wall_faces,
        faces_meta=faces_meta,
        inlet_area_m2=inlet_surface_area_m2,
        outlet_area_m2=outlet_surface_area_m2,
        wetted_wall_area_m2=wetted_wall_area_m2,
        volume_m3=volume_m3,
    )

    result["measurements"] = {
        "inlet_surface_area_m2": inlet_surface_area_m2,
        "outlet_surface_area_m2": outlet_surface_area_m2,
        "inlet_section_area_m2": inlet_section_area_m2,
        "outlet_section_area_m2": outlet_section_area_m2,
        "wetted_wall_area_m2": wetted_wall_area_m2,
        "fluid_volume_m3": volume_m3,
        "flow_path_length_m": bore["length_m"] if bore["verified"] else None,
    }
    result["straight_circular_bore"] = bore
    return result


def main() -> int:
    try:
        _apply_resource_limits()
        raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
        if len(raw) > MAX_REQUEST_BYTES:
            raise VerificationError("invalid_request", "Verifier request exceeds size limit.")
        payload = json.loads(raw.decode("utf-8"), parse_constant=lambda _: float("nan"))
        if not isinstance(payload, dict):
            raise VerificationError("invalid_request", "Verifier request must be a JSON object.")
        response = _handle_request(payload)
    except VerificationError as exc:
        response = {
            "ok": False,
            "error": {
                "code": exc.code,
                "message": exc.message,
                "identities": exc.identities,
                "detail": exc.detail,
            },
        }
    except MemoryError:
        sys.stderr.write("MemoryError: the memory limit was reached\n")
        sys.stderr.flush()
        return EXIT_MEMORY
    except OSError as exc:
        if exc.errno in (errno.EFBIG, errno.ENOSPC):
            sys.stderr.write(f"{type(exc).__name__}: {exc}\n")
            sys.stderr.flush()
            return EXIT_FILE if exc.errno == errno.EFBIG else EXIT_SCRATCH
        response = {
            "ok": False,
            "error": {
                "code": "verifier_internal_error",
                "message": f"{type(exc).__name__}: {exc}",
                "identities": [],
                "detail": {},
            },
        }
    except Exception as exc:  # noqa: BLE001 - bounded JSON error boundary
        response = {
            "ok": False,
            "error": {
                "code": "verifier_internal_error",
                "message": f"{type(exc).__name__}: {exc}",
                "identities": [],
                "detail": {},
            },
        }
    encoded = (_canonical_json(response) + "\n").encode("utf-8")
    if len(encoded) > MAX_RESPONSE_BYTES:
        response = {
            "ok": False,
            "error": {
                "code": "worker_output_limit",
                "message": f"Verifier response exceeds {MAX_RESPONSE_BYTES} byte limit.",
                "identities": [],
                "detail": {"limit": "stdout_bytes", "limit_value": MAX_RESPONSE_BYTES, "actual_bytes": len(encoded)},
            },
        }
        encoded = (_canonical_json(response) + "\n").encode("utf-8")
    sys.stdout.buffer.write(encoded)
    sys.stdout.buffer.flush()
    return 0 if response.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
