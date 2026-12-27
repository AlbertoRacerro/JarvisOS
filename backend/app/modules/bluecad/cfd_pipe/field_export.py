"""Pressure and velocity field slice of a finished pipe case, read from OpenFOAM's own VTK export (spec 216 contract 6).

The case's ``pipe_fields`` function object writes the ``symmetry_z`` patch (the z = 0 axial section) as ASCII legacy
VTK POLYDATA under ``postProcessing/pipe_fields/<time>/``. This module parses that text strictly and returns a
JSON-safe payload. Only values present in the file are reported: a missing array, a count mismatch or a non-finite
value refuses the whole export, and a slice above the size limits is reported ``too_large`` rather than truncated.
The XML (``.vtp``) and binary variants are not read; they are refused with a plain reason.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from app.modules.bluecad.cfd_pipe.casegen import (
    FIELD_3D_FUNCTION,
    FIELD_3D_PATCHES,
    FIELD_3D_SECTIONS,
    FIELD_FUNCTION,
    FIELD_SURFACE,
)
from app.modules.bluecad.cfd_pipe.generic_flow_settings import (
    GENERIC_FIELDS_3D_FLOW_FUNCTION,
    GENERIC_FIELDS_3D_WALL_FUNCTION,
)

FIELD_DIR = Path("postProcessing") / FIELD_FUNCTION
MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_CELLS = 40000
MAX_POINTS = 80000
PLANE = {"patch": FIELD_SURFACE, "normal": [0.0, 0.0, 1.0], "axis": "x",
         "description": "axial section through the pipe axis (symmetry plane z = 0 of the modelled quarter)"}
_UNITS = {"p": "m2/s2 (kinematic)", "U": "m/s"}
_ARRAYS = {"p": 1, "U": 3}

GENERIC_FIELD_WIDTHS: dict[str, int] = {
    "p": 1,
    "p_rgh": 1,
    "U": 3,
    "T": 1,
    "wallShearStress": 3,
    "yPlus": 1,
}
GENERIC_FIELD_UNITS: dict[str, str] = {
    "p": "m2/s2",
    "p_rgh": "m2/s2",
    "U": "m/s",
    "T": "K",
    "wallShearStress": "m2/s2",
    "yPlus": "dimensionless",
}


class FieldExportError(ValueError):
    pass


class _Tokens:
    def __init__(self, text: str) -> None:
        self.items, self.at = text.split(), 0

    def peek(self) -> str | None:
        return self.items[self.at] if self.at < len(self.items) else None

    def next(self) -> str:
        token = self.peek()
        if token is None:
            raise FieldExportError("VTK file ended unexpectedly")
        self.at += 1
        return token

    def integer(self) -> int:
        try:
            value = int(self.next())
        except ValueError as exc:
            raise FieldExportError("VTK file has a non-integer where a count was expected") from exc
        if value < 0:
            raise FieldExportError("VTK file has a negative count")
        return value

    def numbers(self, count: int) -> list[float]:
        if count > len(self.items) - self.at:
            raise FieldExportError("VTK file has fewer values than declared")
        try:
            values = [float(token) for token in self.items[self.at:self.at + count]]
        except ValueError as exc:
            raise FieldExportError("VTK file has a non-numeric value") from exc
        self.at += count
        if not all(math.isfinite(v) for v in values):
            raise FieldExportError("VTK file has a non-finite value")
        return values


def _rows(flat: list[float], width: int) -> list[list[float]]:
    return [flat[i:i + width] for i in range(0, len(flat), width)]


def parse_legacy_vtk(
    text: str, expected_arrays: Mapping[str, int] | None = None, *,
    strict_arrays: bool = True, allow_cell_data: bool = False,
) -> dict[str, Any]:
    """Parse ASCII legacy VTK POLYDATA into ``points``, ``polygons`` and ``point``/``cell`` arrays (name -> rows)."""
    expected = _ARRAYS if expected_arrays is None else expected_arrays
    lines = text.split("\n", 3)
    if len(lines) < 4 or not lines[0].startswith("# vtk DataFile"):
        raise FieldExportError("not a legacy VTK file")
    if lines[2].strip().upper() != "ASCII":
        raise FieldExportError("only ASCII legacy VTK is read; binary VTK is refused")
    tok = _Tokens(lines[3])
    if (tok.next(), tok.next()) != ("DATASET", "POLYDATA"):
        raise FieldExportError("only DATASET POLYDATA is read")
    points: list[list[float]] | None = None
    polygons: list[list[int]] | None = None
    data: dict[str, dict[str, list[list[float]]]] = {"point": {}, "cell": {}}
    where: str | None = None
    counts: dict[str, int] = {}

    def array(name: str, width: int, rows: int) -> None:
        if where is None:
            raise FieldExportError("VTK array before POINT_DATA or CELL_DATA")
        if rows != counts[where]:
            raise FieldExportError(f"array {name!r} has {rows} entries, expected {counts[where]}")
        if name in data[where]:
            raise FieldExportError(f"array {name!r} appears twice")
        data[where][name] = _rows(tok.numbers(width * rows), width)

    while (word := tok.peek()) is not None:
        tok.next()
        key = word.upper()
        if key == "POINTS":
            n = tok.integer()
            tok.next()
            points = _rows(tok.numbers(3 * n), 3)
        elif key == "POLYGONS":
            n, size = tok.integer(), tok.integer()
            polygons, used = [], 0
            for _ in range(n):
                k = tok.integer()
                ids = [int(v) for v in tok.numbers(k)]
                polygons.append(ids)
                used += k + 1
            if used != size:
                raise FieldExportError("POLYGONS size does not match its connectivity")
        elif key in {"POINT_DATA", "CELL_DATA"}:
            if key == "CELL_DATA" and not allow_cell_data:
                raise FieldExportError("CELL_DATA is not supported; POINT_DATA is required")
            where = key.split("_")[0].lower()
            counts[where] = tok.integer()
        elif key == "FIELD":
            field_block_name = tok.next()
            for _ in range(tok.integer()):
                name, width, rows = tok.next(), tok.integer(), tok.integer()
                tok.next()
                if where is None:
                    if (
                        field_block_name == "FieldData"
                        and name in {"TimeValue", "TIME", "CYCLE"}
                        and width == 1
                        and rows == 1
                    ):
                        tok.numbers(width * rows)
                        continue
                    if strict_arrays:
                        raise FieldExportError(f"unexpected VTK dataset field array {name!r}")
                    tok.numbers(width * rows)
                    continue
                if name in expected:
                    if width != expected[name]:
                        raise FieldExportError(f"array {name!r} has width {width}, expected {expected[name]}")
                    array(name, width, rows)
                else:
                    if strict_arrays:
                        raise FieldExportError(f"unexpected VTK field array {name!r}")
                    tok.numbers(width * rows)
        elif key in {"SCALARS", "VECTORS"}:
            name = tok.next()
            tok.next()
            width = 1
            if key == "SCALARS":
                ahead = tok.peek()
                if ahead is not None and ahead.isdigit():
                    width = tok.integer()
                if (tok.next(), tok.next()) != ("LOOKUP_TABLE", "default"):
                    raise FieldExportError("SCALARS needs LOOKUP_TABLE default")
            else:
                width = 3
            if where is None:
                raise FieldExportError("VTK array before POINT_DATA or CELL_DATA")
            if strict_arrays and name not in expected:
                raise FieldExportError(f"unexpected VTK field array {name!r}")
            array(name, width, counts[where])
        else:
            raise FieldExportError(f"unsupported VTK section {word!r}")
    if points is None or polygons is None:
        raise FieldExportError("VTK file lacks POINTS or POLYGONS")
    if any(len(poly) < 3 or any(i < 0 or i >= len(points) for i in poly) for poly in polygons):
        raise FieldExportError("a polygon is degenerate or indexes a missing point")
    if "point" in counts and counts["point"] != len(points) or "cell" in counts and counts["cell"] != len(polygons):
        raise FieldExportError("data count does not match the geometry")
    return {"points": points, "polygons": polygons, **data}


def _latest_time_dir(root: Path) -> tuple[str, Path] | None:
    times = []
    for directory in root.glob("*") if root.is_dir() else []:
        try:
            times.append((float(directory.name), directory))
        except ValueError:
            continue
    if not times or not all(math.isfinite(t) for t, _ in times):
        return None
    _, directory = max(times, key=lambda item: item[0])
    return directory.name, directory


def _mag(vectors: list[list[float]]) -> list[float]:
    return [math.sqrt(sum(c * c for c in v)) for v in vectors]


def _unavailable(reason: str) -> dict[str, Any]:
    return {"status": "unavailable", "reason": reason}


def read_field_slice(case: Path) -> dict[str, Any]:
    """Payload for the latest-time field export of ``case``; ``unavailable`` / ``too_large`` instead of a guess."""
    try:
        latest = _latest_time_dir(case / FIELD_DIR)
        if latest is None:
            return _unavailable("the case wrote no field export")
        time, directory = latest
        files = sorted(p for p in directory.iterdir() if p.is_file() and not p.is_symlink())
        if any(p.suffix == ".vtp" for p in files) and not any(p.suffix == ".vtk" for p in files):
            return _unavailable("the field export is in XML (vtp) form, which is not read; legacy ASCII VTK is required")
        files = [p for p in files if p.suffix == ".vtk"]
        if not files:
            return _unavailable("the latest field export directory has no VTK file")
        merged: dict[str, Any] | None = None
        for file in files:
            file_bytes = file.stat().st_size
            if file_bytes > MAX_FILE_BYTES:
                return {"status": "too_large", "reason": f"{file.name} exceeds {MAX_FILE_BYTES} bytes", "time": time}
            part = parse_legacy_vtk(file.read_text(encoding="utf-8"), strict_arrays=False, allow_cell_data=True)
            if merged is None:
                merged = {**part, "point": dict(part["point"]), "cell": dict(part["cell"])}
                continue
            if part["points"] != merged["points"] or part["polygons"] != merged["polygons"]:
                raise FieldExportError("VTK files of one export disagree on geometry")
            for assoc in ("point", "cell"):
                if set(part[assoc]) & set(merged[assoc]):
                    raise FieldExportError("VTK files of one export repeat an array")
                merged[assoc].update(part[assoc])
        assert merged is not None
        if len(merged["polygons"]) > MAX_CELLS or len(merged["points"]) > MAX_POINTS:
            return {"status": "too_large", "time": time, "cells": len(merged["polygons"]),
                    "points": len(merged["points"]),
                    "reason": f"the slice exceeds {MAX_CELLS} cells or {MAX_POINTS} points; it is not truncated"}
        association = next((a for a in ("point", "cell") if set(_ARRAYS) <= set(merged[a])), None)
        if association is None:
            return _unavailable("the export lacks a complete pressure p and velocity U array set")
        p, u = merged[association]["p"], merged[association]["U"]
        speed = _mag(u)
        pressure = [row[0] for row in p]
        return {
            "status": "available", "time": time, "plane": PLANE, "association": association,
            "points": merged["points"], "polygons": merged["polygons"],
            "point_count": len(merged["points"]), "cell_count": len(merged["polygons"]),
            "source_files": [f.name for f in files],
            "fields": {
                "p": {"values": pressure, "min": min(pressure), "max": max(pressure), "units": _UNITS["p"]},
                "U": {"values": u, "magnitude_min": min(speed), "magnitude_max": max(speed), "units": _UNITS["U"]},
            },
        }
    except (FieldExportError, OSError, UnicodeDecodeError) as exc:
        return _unavailable(f"the field export could not be read: {exc}")


_SURFACE_KINDS = {"wall": "wall", "symmetry_y": "symmetry_plane", "symmetry_z": "symmetry_plane",
                  **{name: "section" for name, _ in FIELD_3D_SECTIONS}}
REFLECTION_OPERATORS = {
    "y=0": {"position": [1, -1, 1], "vector_field": [1, -1, 1], "scalar": "unchanged"},
    "z=0": {"position": [1, 1, -1], "vector_field": [1, 1, -1], "scalar": "unchanged"},
}


def _surface_name(stem: str) -> str | None:
    """Accept combined and per-field OpenFOAM VTK filenames, only for declared surfaces."""
    for name in _SURFACE_KINDS:
        if stem in {name, f"p_{name}", f"U_{name}", f"{name}_p", f"{name}_U"}:
            return name
    return None


def read_field_surfaces_3d(case: Path) -> dict[str, Any]:
    """Read the six computed surfaces at the latest export time, without partial results."""
    try:
        latest = _latest_time_dir(case / "postProcessing" / FIELD_3D_FUNCTION)
        if latest is None:
            return _unavailable("the case wrote no 3D field export")
        time, directory = latest
        files = sorted(p for p in directory.iterdir() if p.is_file() and not p.is_symlink() and
                       p.suffix.lower() == ".vtk")
        if not files:
            return _unavailable("the latest 3D field export has no legacy VTK files")
        grouped: dict[str, list[Path]] = {name: [] for name in _SURFACE_KINDS}
        for file in files:
            name = _surface_name(file.stem)
            if name is None:
                raise FieldExportError(f"unexpected 3D surface file {file.name}")
            file_bytes = file.stat().st_size
            if file_bytes > MAX_FILE_BYTES:
                return {"status": "too_large", "time": time,
                        "reason": f"{file.name} exceeds {MAX_FILE_BYTES} bytes"}
            grouped[name].append(file)
        missing = [name for name, paths in grouped.items() if not paths]
        if missing:
            return _unavailable(f"the 3D export lacks surfaces: {', '.join(missing)}")
        surfaces: list[dict[str, Any]] = []
        total_points = total_cells = 0
        for name in (*FIELD_3D_PATCHES, *(section for section, _ in FIELD_3D_SECTIONS)):
            merged: dict[str, Any] | None = None
            for file in grouped[name]:
                part = parse_legacy_vtk(file.read_text(encoding="utf-8"), strict_arrays=False, allow_cell_data=True)
                if merged is None:
                    merged = part
                else:
                    if part["points"] != merged["points"] or part["polygons"] != merged["polygons"]:
                        raise FieldExportError(f"VTK files for {name} disagree on geometry")
                    for assoc in ("point", "cell"):
                        if set(part[assoc]) & set(merged[assoc]):
                            raise FieldExportError(f"VTK files for {name} repeat an array")
                        merged[assoc].update(part[assoc])
            assert merged is not None
            points, polygons = merged["points"], merged["polygons"]
            total_points += len(points)
            total_cells += len(polygons)
            if total_points > MAX_POINTS or total_cells > MAX_CELLS:
                return {"status": "too_large", "time": time, "points": total_points, "cells": total_cells,
                        "reason": f"the computed surfaces exceed {MAX_CELLS} cells or {MAX_POINTS} points"}
            if not points or not polygons:
                raise FieldExportError(f"surface {name} has no geometry")
            # A vertex probe and colour map require interpolated values at each vertex.
            arrays = merged["point"]
            if set(_ARRAYS) - set(arrays):
                return _unavailable(f"surface {name} lacks point pressure p or velocity U")
            if any(len(row) != 1 for row in arrays["p"]) or any(len(row) != 3 for row in arrays["U"]):
                raise FieldExportError(f"surface {name} has an invalid p or U array width")
            pressure = [row[0] for row in arrays["p"]]
            velocity = arrays["U"]
            speed = _mag(velocity)
            if not all(math.isfinite(value) for value in speed):
                raise FieldExportError(f"surface {name} has a non-finite speed")
            surfaces.append({
                "name": name, "kind": _SURFACE_KINDS[name], "provenance": "computed",
                "points": points, "polygons": polygons, "point_count": len(points), "cell_count": len(polygons),
                "source_files": [file.name for file in grouped[name]],
                "fields": {
                    "p": {"values": pressure, "min": min(pressure), "max": max(pressure), "units": _UNITS["p"]},
                    "U": {"values": velocity, "magnitude_min": min(speed), "magnitude_max": max(speed),
                          "units": _UNITS["U"]},
                    "|U|": {"values": speed, "min": min(speed), "max": max(speed), "units": _UNITS["U"]},
                },
            })
        return {"status": "available", "time": time, "surfaces": surfaces, "point_count": total_points,
                "cell_count": total_cells, "reflection_operators": REFLECTION_OPERATORS}
    except (FieldExportError, OSError, UnicodeDecodeError) as exc:
        return _unavailable(f"the 3D field export could not be read: {exc}")


def _match_generic_surface(stem: str, surface_names: Iterable[str], field_names: Iterable[str]) -> str | None:
    """Match combined or per-field OpenFOAM VTK filenames strictly against declared surface names."""
    names = list(surface_names)
    if stem in names:
        return stem
    for name in names:
        for field_name in field_names:
            if stem in {f"{field_name}_{name}", f"{name}_{field_name}"}:
                return name
    return None


def _group_generic_vtk_files(
    directory: Path,
    *,
    time: str,
    surface_names: Sequence[str],
    field_names: Sequence[str],
    kind_label: str,
) -> tuple[dict[str, list[Path]] | None, dict[str, Any] | None]:
    entries = sorted(directory.iterdir())
    if any(not p.is_file() or p.is_symlink() for p in entries):
        return None, _unavailable(f"unexpected 3D {kind_label} export entry")
    all_files = entries
    if any(p.suffix.lower() == ".vtp" for p in all_files) and not any(p.suffix.lower() == ".vtk" for p in all_files):
        return None, _unavailable(
            f"the 3D {kind_label} export is in XML (vtp) form, which is not read; legacy ASCII VTK is required"
        )
    files = [p for p in all_files if p.suffix.lower() == ".vtk"]
    if len(files) != len(all_files):
        return None, _unavailable(f"unexpected 3D {kind_label} export file")
    if not files:
        return None, _unavailable(f"the latest 3D {kind_label} export has no legacy VTK files")
    grouped: dict[str, list[Path]] = {name: [] for name in surface_names}
    for file in files:
        name = _match_generic_surface(file.stem, surface_names, field_names)
        if name is None:
            return None, _unavailable(f"unexpected 3D {kind_label} surface file {file.name}")
        if file.stat().st_size > MAX_FILE_BYTES:
            return None, {
                "status": "too_large",
                "time": time,
                "surfaces": [name],
                "reason": f"surface {name} ({file.name}) exceeds {MAX_FILE_BYTES} bytes",
            }
        grouped[name].append(file)
    missing = [name for name, paths in grouped.items() if not paths]
    if missing:
        return None, _unavailable(f"the 3D {kind_label} export lacks surfaces: {', '.join(missing)}")
    return grouped, None


def _merge_generic_surface_files(surface_name: str, paths: Sequence[Path]) -> dict[str, Any]:
    merged: dict[str, Any] | None = None
    for file in paths:
        part = parse_legacy_vtk(
            file.read_text(encoding="utf-8"), expected_arrays=GENERIC_FIELD_WIDTHS, strict_arrays=True,
        )
        if merged is None:
            merged = {"points": part["points"], "polygons": part["polygons"],
                      "point": dict(part["point"]), "cell": dict(part["cell"])}
            continue
        if part["points"] != merged["points"] or part["polygons"] != merged["polygons"]:
            raise FieldExportError(f"VTK files for {surface_name} disagree on geometry")
        for assoc in ("point", "cell"):
            if set(part[assoc]) & set(merged[assoc]):
                raise FieldExportError(f"VTK files for {surface_name} repeat an array")
            merged[assoc].update(part[assoc])
    assert merged is not None
    if not merged["points"] or not merged["polygons"]:
        raise FieldExportError(f"surface {surface_name} has no geometry")
    return merged


def _build_generic_field_payload(name: str, arrays: Mapping[str, list[list[float]]], field_names: Sequence[str]) -> dict[str, Any]:
    extra_fields = set(arrays) - set(field_names)
    if extra_fields:
        raise FieldExportError(f"surface {name} has unexpected POINT_DATA fields: {', '.join(sorted(extra_fields))}")
    missing_fields = [f for f in field_names if f not in arrays]
    if missing_fields:
        raise FieldExportError(f"surface {name} lacks POINT_DATA fields: {', '.join(missing_fields)}")
    fields_out: dict[str, Any] = {}
    for field_name in field_names:
        expected_width = GENERIC_FIELD_WIDTHS[field_name]
        rows = arrays[field_name]
        if any(len(row) != expected_width for row in rows):
            raise FieldExportError(f"surface {name} has invalid width for {field_name}")
        if expected_width == 1:
            values = [row[0] for row in rows]
            fields_out[field_name] = {
                "values": values,
                "min": min(values),
                "max": max(values),
                "units": GENERIC_FIELD_UNITS[field_name],
            }
        else:
            mag = _mag(rows)
            if not all(math.isfinite(v) for v in mag):
                raise FieldExportError(f"surface {name} has a non-finite {field_name} magnitude")
            fields_out[field_name] = {
                "values": rows,
                "magnitude_min": min(mag),
                "magnitude_max": max(mag),
                "units": GENERIC_FIELD_UNITS[field_name],
            }
            fields_out[f"|{field_name}|"] = {
                "values": mag,
                "min": min(mag),
                "max": max(mag),
                "units": GENERIC_FIELD_UNITS[field_name],
            }
    return fields_out


def read_generic_field_surfaces_3d(
    case: Path,
    *,
    solver_mode: str,
    simulation_type: str,
    patches: Mapping[str, str],
    cutting_planes: Sequence[Mapping[str, Any]] = (),
    include_geometry: bool = True,
    final_time: str | None = None,
) -> dict[str, Any]:
    """Read bounded 3D flow and wall surfaces for steady generic CFD in exact CAD Z-up metres."""
    if solver_mode == "twoPhaseEulerFoam":
        return _unavailable("3D surface field export is not supported for twoPhaseEulerFoam yet.")
    if solver_mode not in {"simpleFoam", "buoyantBoussinesqSimpleFoam"}:
        return _unavailable(f"3D surface field export is not supported for solver {solver_mode!r}.")

    if not all(patches.get(k) for k in ("enclosure_wall", "inlet", "outlet")):
        return _unavailable("the run has no recorded patch mapping for 3D surface export")

    try:
        wall_patches = [patches["enclosure_wall"]]
        if "solid_wall" in patches and patches["solid_wall"]:
            wall_patches.append(patches["solid_wall"])
        wall_patch_set = set(wall_patches)
        flow_patches = [*wall_patches, patches["inlet"], patches["outlet"]]
        plane_names = [f"plane_{plane['name']}" for plane in cutting_planes]
        flow_surface_names = [*flow_patches, *plane_names]
        surface_kinds = {
            **{name: ("wall" if name in wall_patch_set else "boundary") for name in flow_patches},
            **{name: "section" for name in plane_names},
        }

        flow_fields = ("p_rgh", "U", "T") if solver_mode == "buoyantBoussinesqSimpleFoam" else ("p", "U")
        wall_fields = ("wallShearStress", "yPlus") if simulation_type == "RAS" else ("wallShearStress",)

        latest_flow = _latest_time_dir(case / "postProcessing" / GENERIC_FIELDS_3D_FLOW_FUNCTION)
        if latest_flow is None:
            return _unavailable("the case wrote no 3D flow surface export")
        latest_wall = _latest_time_dir(case / "postProcessing" / GENERIC_FIELDS_3D_WALL_FUNCTION)
        if latest_wall is None:
            return _unavailable("the case wrote no 3D wall surface export")

        flow_time, flow_dir = latest_flow
        wall_time, wall_dir = latest_wall
        if float(flow_time) != float(wall_time):
            return _unavailable(
                f"3D flow export time ({flow_time}) does not match 3D wall export time ({wall_time})"
            )

        if final_time is not None:
            try:
                expected_time = float(final_time)
            except (TypeError, ValueError):
                return _unavailable("the recorded final solver time is invalid")
            if not math.isfinite(expected_time) or float(flow_time) != expected_time:
                return _unavailable(
                    f"3D export time ({flow_time}) does not match final solver time ({final_time})"
                )

        flow_grouped, flow_err = _group_generic_vtk_files(
            flow_dir, time=flow_time, surface_names=flow_surface_names,
            field_names=flow_fields, kind_label="flow",
        )
        if flow_err is not None:
            return flow_err
        wall_grouped, wall_err = _group_generic_vtk_files(
            wall_dir, time=wall_time, surface_names=wall_patches,
            field_names=wall_fields, kind_label="wall",
        )
        if wall_err is not None:
            return wall_err
        assert flow_grouped is not None and wall_grouped is not None

        surfaces: list[dict[str, Any]] = []
        total_points = total_cells = total_bytes = 0
        for name in flow_surface_names:
            surface_bytes = sum(p.stat().st_size for p in flow_grouped[name])
            if name in wall_patch_set:
                surface_bytes += sum(p.stat().st_size for p in wall_grouped[name])
            total_bytes += surface_bytes
            if total_bytes > MAX_FILE_BYTES:
                return {
                    "status": "too_large",
                    "time": flow_time,
                    "surfaces": [name],
                    "bytes": total_bytes,
                    "reason": f"combined 3D VTK files including {name} exceed {MAX_FILE_BYTES} bytes ({total_bytes} bytes); it is not truncated",
                }
            flow_merged = _merge_generic_surface_files(name, flow_grouped[name])
            points, polygons = flow_merged["points"], flow_merged["polygons"]
            p_count, c_count = len(points), len(polygons)
            if p_count > MAX_POINTS or c_count > MAX_CELLS:
                return {
                    "status": "too_large",
                    "time": flow_time,
                    "surfaces": [name],
                    "points": p_count,
                    "cells": c_count,
                    "reason": f"surface {name} exceeds {MAX_POINTS} points or {MAX_CELLS} cells ({p_count} points, {c_count} cells); it is not truncated",
                }
            total_points += p_count
            total_cells += c_count
            if total_points > MAX_POINTS or total_cells > MAX_CELLS:
                return {
                    "status": "too_large",
                    "time": flow_time,
                    "surfaces": [name],
                    "points": total_points,
                    "cells": total_cells,
                    "reason": f"combined surfaces including {name} exceed {MAX_POINTS} points or {MAX_CELLS} cells ({total_points} points, {total_cells} cells); it is not truncated",
                }

            fields_out = _build_generic_field_payload(name, flow_merged["point"], flow_fields)
            source_files = [p.name for p in flow_grouped[name]]
            if name in wall_patch_set:
                wall_merged = _merge_generic_surface_files(name, wall_grouped[name])
                if wall_merged["points"] != points or wall_merged["polygons"] != polygons:
                    raise FieldExportError(f"wall and flow VTK geometry disagree for {name}")
                fields_out.update(_build_generic_field_payload(name, wall_merged["point"], wall_fields))
                source_files.extend(p.name for p in wall_grouped[name])

            if not include_geometry:
                continue
            surfaces.append({
                "name": name,
                "kind": surface_kinds[name],
                "provenance": "computed",
                "points": points,
                "polygons": polygons,
                "point_count": p_count,
                "cell_count": c_count,
                "source_files": source_files,
                "fields": fields_out,
            })

        if not include_geometry:
            return {
                "status": "available",
                "time": flow_time,
                "coordinate_frame": "cad_z_up_m",
                "exported_fields": [*flow_fields, *wall_fields],
            }

        return {
            "status": "available",
            "time": flow_time,
            "coordinate_frame": "cad_z_up_m",
            "surfaces": surfaces,
            "point_count": total_points,
            "cell_count": total_cells,
            "exported_fields": [*flow_fields, *wall_fields],
        }
    except FieldExportError as exc:
        return _unavailable(f"the 3D field export could not be read: {exc}")
    except UnicodeDecodeError:
        return _unavailable("the 3D field export contains invalid UTF-8")
    except OSError as exc:
        return _unavailable(f"the 3D field export could not be read ({exc.strerror or type(exc).__name__})")
