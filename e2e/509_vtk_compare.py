#!/usr/bin/env python3
"""Independent fail-closed comparator for Spec 509 captured fields-3d payloads vs native OpenFOAM VTK exports.

Uses Python standard library only (never imports backend app modules) to verify:
- Latest time directories under postProcessing/generic_fields_3d_{flow,wall}/<time> match payload time
- Zero unexpected, non-VTK, XML (.vtp), binary, CELL_DATA, or forbidden surface files on disk
- Exact surface set parity and wall-only restriction for wallShearStress / yPlus
- Exact floating-point parity of points, polygons, point arrays, magnitudes, min/max ranges, and native units
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

EXPECTED_UNITS: dict[str, str] = {
    "p": "m2/s2",
    "p_rgh": "m2/s2",
    "U": "m/s",
    "|U|": "m/s",
    "T": "K",
    "wallShearStress": "m2/s2",
    "|wallShearStress|": "m2/s2",
    "yPlus": "dimensionless",
}
SCALAR_FIELDS = {"p", "p_rgh", "T", "yPlus"}
VECTOR_FIELDS = {"U", "wallShearStress"}
WALL_ONLY_FIELDS = {"wallShearStress", "|wallShearStress|", "yPlus"}
ALLOWED_DATASET_METADATA = {"TimeValue", "TIME", "CYCLE"}


class VtkCompareError(AssertionError):
    pass


def _require_number(value: Any, ctx: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise VtkCompareError(f"{ctx}: expected numeric value, got {type(value).__name__}")
    val = float(value)
    if not math.isfinite(val):
        raise VtkCompareError(f"{ctx}: non-finite value {value!r}")
    return val


def _close(a: float, b: float, rel: float = 1e-9, abs_tol: float = 1e-12) -> bool:
    return math.isfinite(a) and math.isfinite(b) and abs(a - b) <= abs_tol + rel * max(abs(a), abs(b))


class _Scanner:
    def __init__(self, text: str) -> None:
        self.tokens = text.split()
        self.pos = 0

    def peek(self) -> str | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def next(self) -> str:
        tok = self.peek()
        if tok is None:
            raise VtkCompareError("VTK ended unexpectedly")
        self.pos += 1
        return tok

    def read_int(self) -> int:
        raw = self.next()
        try:
            val = int(raw)
        except ValueError as exc:
            raise VtkCompareError(f"expected integer token, got {raw!r}") from exc
        if val < 0:
            raise VtkCompareError(f"negative VTK count {val}")
        return val

    def read_floats(self, count: int) -> list[float]:
        if count > len(self.tokens) - self.pos:
            raise VtkCompareError("VTK ended before declared array length")
        chunk = self.tokens[self.pos : self.pos + count]
        self.pos += count
        try:
            vals = [float(item) for item in chunk]
        except ValueError as exc:
            raise VtkCompareError("non-numeric value in VTK array") from exc
        if not all(math.isfinite(v) for v in vals):
            raise VtkCompareError("non-finite value in VTK array")
        return vals


def parse_ascii_legacy_vtk(path: Path) -> dict[str, Any]:
    """Independently parse an ASCII legacy VTK POLYDATA file."""
    text = path.read_text(encoding="utf-8")
    lines = text.split("\n", 3)
    if len(lines) < 4 or not lines[0].startswith("# vtk DataFile"):
        raise VtkCompareError(f"{path.name}: missing '# vtk DataFile' header")
    if lines[2].strip().upper() != "ASCII":
        raise VtkCompareError(f"{path.name}: expected ASCII VTK, found {lines[2].strip()!r}")

    scan = _Scanner(lines[3])
    if (scan.next(), scan.next()) != ("DATASET", "POLYDATA"):
        raise VtkCompareError(f"{path.name}: expected DATASET POLYDATA")

    points: list[list[float]] | None = None
    polygons: list[list[int]] | None = None
    point_arrays: dict[str, list[list[float]]] = {}
    point_count: int | None = None
    in_point_data = False

    def _chunk(flat: list[float], width: int) -> list[list[float]]:
        return [flat[i : i + width] for i in range(0, len(flat), width)]

    while (word := scan.peek()) is not None:
        scan.next()
        key = word.upper()
        if key == "POINTS":
            n = scan.read_int()
            scan.next()  # dataType
            points = _chunk(scan.read_floats(3 * n), 3)
        elif key == "POLYGONS":
            n_polys = scan.read_int()
            total_ints = scan.read_int()
            polygons = []
            consumed = 0
            for _ in range(n_polys):
                k = scan.read_int()
                ids = [scan.read_int() for _ in range(k)]
                polygons.append(ids)
                consumed += 1 + k
            if consumed != total_ints:
                raise VtkCompareError(f"{path.name}: POLYGONS size mismatch ({consumed} vs {total_ints})")
        elif key == "POINT_DATA":
            point_count = scan.read_int()
            in_point_data = True
        elif key == "CELL_DATA":
            raise VtkCompareError(f"{path.name}: CELL_DATA is forbidden; POINT_DATA required")
        elif key == "FIELD":
            block_name = scan.next()
            num_arrays = scan.read_int()
            for _ in range(num_arrays):
                arr_name = scan.next()
                width = scan.read_int()
                rows = scan.read_int()
                scan.next()  # dataType
                if not in_point_data:
                    if (
                        block_name == "FieldData"
                        and arr_name in ALLOWED_DATASET_METADATA
                        and width == 1
                        and rows == 1
                    ):
                        scan.read_floats(1)
                        continue
                    raise VtkCompareError(f"{path.name}: unexpected dataset FIELD array {arr_name!r}")
                if rows != point_count:
                    raise VtkCompareError(f"{path.name}: array {arr_name!r} has {rows} rows, expected {point_count}")
                if arr_name in point_arrays:
                    raise VtkCompareError(f"{path.name}: duplicate array {arr_name!r}")
                point_arrays[arr_name] = _chunk(scan.read_floats(width * rows), width)
        elif key in {"SCALARS", "VECTORS"}:
            if not in_point_data or point_count is None:
                raise VtkCompareError(f"{path.name}: {key} outside POINT_DATA")
            arr_name = scan.next()
            scan.next()  # dataType
            if key == "SCALARS":
                ahead = scan.peek()
                width = scan.read_int() if ahead is not None and ahead.isdigit() else 1
                if (scan.next(), scan.next()) != ("LOOKUP_TABLE", "default"):
                    raise VtkCompareError(f"{path.name}: SCALARS {arr_name!r} missing LOOKUP_TABLE default")
            else:
                width = 3
            if arr_name in point_arrays:
                raise VtkCompareError(f"{path.name}: duplicate array {arr_name!r}")
            point_arrays[arr_name] = _chunk(scan.read_floats(width * point_count), width)
        else:
            raise VtkCompareError(f"{path.name}: unsupported VTK section {word!r}")

    if points is None or polygons is None:
        raise VtkCompareError(f"{path.name}: missing POINTS or POLYGONS")
    if point_count is not None and point_count != len(points):
        raise VtkCompareError(f"{path.name}: POINT_DATA count {point_count} != POINTS {len(points)}")
    n_pts = len(points)
    for poly in polygons:
        if len(poly) < 3 or any(idx < 0 or idx >= n_pts for idx in poly):
            raise VtkCompareError(f"{path.name}: invalid polygon indices")
    return {"points": points, "polygons": polygons, "point_arrays": point_arrays}


def _latest_time_dir(func_dir: Path) -> tuple[str, Path]:
    if not func_dir.is_dir():
        raise VtkCompareError(f"missing postProcessing directory: {func_dir}")
    candidates: list[tuple[float, Path]] = []
    for child in func_dir.iterdir():
        if not child.is_dir() or child.is_symlink():
            continue
        try:
            t = float(child.name)
        except ValueError:
            continue
        if math.isfinite(t):
            candidates.append((t, child))
    if not candidates:
        raise VtkCompareError(f"no numeric time directory under {func_dir}")
    _, latest = max(candidates, key=lambda pair: pair[0])
    return latest.name, latest


def _collect_vtk_files(directory: Path) -> list[Path]:
    entries = sorted(directory.iterdir())
    for p in entries:
        if p.is_symlink() or not p.is_file():
            raise VtkCompareError(f"unexpected non-file entry {p}")
        if p.suffix.lower() != ".vtk":
            raise VtkCompareError(f"unexpected non-VTK file {p.name} in {directory}")
    if not entries:
        raise VtkCompareError(f"no VTK files in {directory}")
    return entries


def _match_surface_stem(stem: str, surface_names: list[str], field_names: list[str]) -> str | None:
    for name in surface_names:
        if stem == name:
            return name
        for fname in field_names:
            if stem in {f"{fname}_{name}", f"{name}_{fname}"}:
                return name
    return None


def _compare_points(name: str, payload_pts: list[list[float]], vtk_pts: list[list[float]]) -> float:
    if len(payload_pts) != len(vtk_pts):
        raise VtkCompareError(f"{name}: point count mismatch (payload {len(payload_pts)} vs VTK {len(vtk_pts)})")
    max_err = 0.0
    for idx, (pa, pb) in enumerate(zip(payload_pts, vtk_pts, strict=True)):
        if not isinstance(pa, list) or len(pa) != 3 or len(pb) != 3:
            raise VtkCompareError(f"{name}: point[{idx}] does not have 3 coordinates")
        for axis in range(3):
            p_val = _require_number(pa[axis], f"{name}.point[{idx}][{axis}]")
            err = abs(p_val - pb[axis])
            if not _close(p_val, pb[axis]):
                raise VtkCompareError(f"{name}: point[{idx}][{axis}] mismatch ({p_val} vs {pb[axis]})")
            max_err = max(max_err, err)
    return max_err


def _compare_polygons(name: str, payload_polys: list[list[int]], vtk_polys: list[list[int]]) -> None:
    if len(payload_polys) != len(vtk_polys):
        raise VtkCompareError(f"{name}: polygon count mismatch (payload {len(payload_polys)} vs VTK {len(vtk_polys)})")
    for idx, (pa, pb) in enumerate(zip(payload_polys, vtk_polys, strict=True)):
        if pa != pb:
            raise VtkCompareError(f"{name}: polygon[{idx}] mismatch ({pa} vs {pb})")


def _merge_vtk_group(surface_name: str, paths: list[Path]) -> dict[str, Any]:
    merged: dict[str, Any] | None = None
    for path in paths:
        parsed = parse_ascii_legacy_vtk(path)
        if merged is None:
            merged = parsed
            continue
        _compare_points(f"{surface_name} ({path.name})", merged["points"], parsed["points"])
        _compare_polygons(f"{surface_name} ({path.name})", merged["polygons"], parsed["polygons"])
        overlap = set(merged["point_arrays"]) & set(parsed["point_arrays"])
        if overlap:
            raise VtkCompareError(f"{surface_name}: duplicate arrays across VTK files: {sorted(overlap)}")
        merged["point_arrays"].update(parsed["point_arrays"])
    assert merged is not None
    return merged


def compare_payload_against_case(
    payload: dict[str, Any],
    case_dir: Path,
    *,
    expect_surfaces: set[str] | None = None,
    forbid_surfaces: set[str] | None = None,
) -> dict[str, Any]:
    if payload.get("status") != "available":
        raise VtkCompareError(f"payload status is {payload.get('status')!r}, expected 'available'")
    if payload.get("coordinate_frame") != "cad_z_up_m":
        raise VtkCompareError(f"coordinate_frame is {payload.get('coordinate_frame')!r}, expected 'cad_z_up_m'")
    if "reflection_operators" in payload:
        raise VtkCompareError("generic CFD payload must not contain reflection_operators")

    surfaces = payload.get("surfaces")
    if not isinstance(surfaces, list) or not surfaces:
        raise VtkCompareError("payload has no surfaces")

    payload_time = str(payload.get("time") or "")
    final_time = payload.get("final_time")
    if not payload_time:
        raise VtkCompareError("payload lacks time")
    if final_time is not None and str(final_time) != payload_time:
        raise VtkCompareError(f"payload time {payload_time!r} != final_time {final_time!r}")

    flow_time, flow_dir = _latest_time_dir(case_dir / "postProcessing" / "generic_fields_3d_flow")
    wall_time, wall_dir = _latest_time_dir(case_dir / "postProcessing" / "generic_fields_3d_wall")
    if flow_time != payload_time or wall_time != payload_time:
        raise VtkCompareError(
            f"VTK export time mismatch (payload={payload_time!r}, flow={flow_time!r}, wall={wall_time!r})"
        )

    flow_files = _collect_vtk_files(flow_dir)
    wall_files = _collect_vtk_files(wall_dir)

    surface_names = [str(s["name"]) for s in surfaces]
    if len(set(surface_names)) != len(surface_names):
        raise VtkCompareError(f"duplicate surface names in payload: {surface_names}")
    if expect_surfaces is not None and set(surface_names) != expect_surfaces:
        raise VtkCompareError(f"surface set mismatch: got {sorted(surface_names)}, expected {sorted(expect_surfaces)}")
    if forbid_surfaces:
        present_forbidden = set(surface_names) & forbid_surfaces
        if present_forbidden:
            raise VtkCompareError(f"forbidden surfaces present in payload: {sorted(present_forbidden)}")
        for vtk_file in (*flow_files, *wall_files):
            for bad in forbid_surfaces:
                if bad in vtk_file.stem:
                    raise VtkCompareError(f"forbidden surface VTK still present on disk: {vtk_file}")

    wall_surface_names = [str(s["name"]) for s in surfaces if s.get("kind") == "wall"]
    flow_fields = [f for f in ("p", "p_rgh", "U", "T")]
    wall_fields = ["wallShearStress", "yPlus"]

    flow_grouped: dict[str, list[Path]] = {name: [] for name in surface_names}
    for path in flow_files:
        matched = _match_surface_stem(path.stem, surface_names, flow_fields)
        if matched is None:
            raise VtkCompareError(f"unmatched flow VTK file on disk: {path.name}")
        flow_grouped[matched].append(path)

    wall_grouped: dict[str, list[Path]] = {name: [] for name in wall_surface_names}
    for path in wall_files:
        matched = _match_surface_stem(path.stem, wall_surface_names, wall_fields)
        if matched is None:
            raise VtkCompareError(f"unmatched or non-wall VTK file in wall dir: {path.name}")
        wall_grouped[matched].append(path)

    max_point_err = 0.0
    max_field_err = 0.0
    total_points = 0
    total_cells = 0
    surface_reports: list[dict[str, Any]] = []
    units_verified: dict[str, str] = {}

    for surf in surfaces:
        name = str(surf["name"])
        kind = surf.get("kind")
        if surf.get("provenance") != "computed":
            raise VtkCompareError(f"{name}: provenance is {surf.get('provenance')!r}, expected 'computed'")
        if not flow_grouped[name]:
            raise VtkCompareError(f"{name}: no flow VTK files found on disk")
        vtk_merged = _merge_vtk_group(name, flow_grouped[name])

        if kind == "wall":
            if not wall_grouped[name]:
                raise VtkCompareError(f"{name}: wall surface missing from generic_fields_3d_wall")
            wall_merged = _merge_vtk_group(f"{name}[wall]", wall_grouped[name])
            _compare_points(f"{name}[flow vs wall]", vtk_merged["points"], wall_merged["points"])
            _compare_polygons(f"{name}[flow vs wall]", vtk_merged["polygons"], wall_merged["polygons"])
            vtk_merged["point_arrays"].update(wall_merged["point_arrays"])
        else:
            for forbidden_wall_field in WALL_ONLY_FIELDS:
                if forbidden_wall_field in (surf.get("fields") or {}):
                    raise VtkCompareError(f"{name} ({kind}): wall-only field {forbidden_wall_field!r} leaked onto non-wall surface")

        pts = surf["points"]
        polys = surf["polygons"]
        if surf.get("point_count") != len(pts) or surf.get("cell_count") != len(polys):
            raise VtkCompareError(f"{name}: surface point_count/cell_count mismatch")
        total_points += len(pts)
        total_cells += len(polys)

        max_point_err = max(max_point_err, _compare_points(name, pts, vtk_merged["points"]))
        _compare_polygons(name, polys, vtk_merged["polygons"])

        payload_fields = surf.get("fields") or {}
        vtk_arrays = vtk_merged["point_arrays"]
        expected_payload_keys = set(vtk_arrays.keys())
        if "U" in vtk_arrays:
            expected_payload_keys.add("|U|")
        if "wallShearStress" in vtk_arrays:
            expected_payload_keys.add("|wallShearStress|")
        if set(payload_fields.keys()) != expected_payload_keys:
            raise VtkCompareError(
                f"{name}: field keys mismatch (payload={sorted(payload_fields)}, expected={sorted(expected_payload_keys)})"
            )

        for fname, fobj in payload_fields.items():
            if fname not in EXPECTED_UNITS:
                raise VtkCompareError(f"{name}: unexpected field {fname!r}")
            if fobj.get("units") != EXPECTED_UNITS[fname]:
                raise VtkCompareError(
                    f"{name}.{fname}: unit {fobj.get('units')!r} != expected {EXPECTED_UNITS[fname]!r}"
                )
            units_verified[fname] = EXPECTED_UNITS[fname]

            if fname in SCALAR_FIELDS or (fname.startswith("|") and fname.endswith("|")):
                if fname in SCALAR_FIELDS:
                    if any(len(row) != 1 for row in vtk_arrays[fname]):
                        raise VtkCompareError(f"{name}.{fname}: expected scalar width 1 in VTK")
                    vtk_vals = [row[0] for row in vtk_arrays[fname]]
                else:
                    base_name = fname[1:-1]
                    vtk_vals = [math.sqrt(v[0] ** 2 + v[1] ** 2 + v[2] ** 2) for v in vtk_arrays[base_name]]
                p_vals = fobj.get("values")
                if not isinstance(p_vals, list) or len(p_vals) != len(vtk_vals):
                    raise VtkCompareError(f"{name}.{fname}: value length mismatch")
                for i, (va, vb) in enumerate(zip(p_vals, vtk_vals, strict=True)):
                    v_num = _require_number(va, f"{name}.{fname}[{i}]")
                    err = abs(v_num - vb)
                    if not _close(v_num, vb):
                        raise VtkCompareError(f"{name}.{fname}[{i}] mismatch ({v_num} vs {vb})")
                    max_field_err = max(max_field_err, err)
                p_min = _require_number(fobj.get("min"), f"{name}.{fname}.min")
                p_max = _require_number(fobj.get("max"), f"{name}.{fname}.max")
                if not _close(p_min, min(vtk_vals)) or not _close(p_max, max(vtk_vals)):
                    raise VtkCompareError(
                        f"{name}.{fname}: range [{p_min}, {p_max}] != [{min(vtk_vals)}, {max(vtk_vals)}]"
                    )
            elif fname in VECTOR_FIELDS:
                vtk_vecs = vtk_arrays[fname]
                if any(len(row) != 3 for row in vtk_vecs):
                    raise VtkCompareError(f"{name}.{fname}: expected vector width 3 in VTK")
                p_vecs = fobj.get("values")
                if not isinstance(p_vecs, list) or len(p_vecs) != len(vtk_vecs):
                    raise VtkCompareError(f"{name}.{fname}: vector length mismatch")
                mags: list[float] = []
                for i, (va, vb) in enumerate(zip(p_vecs, vtk_vecs, strict=True)):
                    if not isinstance(va, list) or len(va) != 3 or len(vb) != 3:
                        raise VtkCompareError(f"{name}.{fname}[{i}] is not vec3")
                    for c in range(3):
                        c_num = _require_number(va[c], f"{name}.{fname}[{i}][{c}]")
                        err = abs(c_num - vb[c])
                        if not _close(c_num, vb[c]):
                            raise VtkCompareError(f"{name}.{fname}[{i}][{c}] mismatch ({c_num} vs {vb[c]})")
                        max_field_err = max(max_field_err, err)
                    mags.append(math.sqrt(vb[0] ** 2 + vb[1] ** 2 + vb[2] ** 2))
                m_min = _require_number(fobj.get("magnitude_min"), f"{name}.{fname}.magnitude_min")
                m_max = _require_number(fobj.get("magnitude_max"), f"{name}.{fname}.magnitude_max")
                if not _close(m_min, min(mags)) or not _close(m_max, max(mags)):
                    raise VtkCompareError(
                        f"{name}.{fname}: magnitude range [{m_min}, {m_max}] != [{min(mags)}, {max(mags)}]"
                    )

        surface_reports.append({
            "name": name,
            "kind": kind,
            "points": len(pts),
            "cells": len(polys),
            "fields": sorted(payload_fields.keys()),
        })

    if payload.get("point_count") != total_points or payload.get("cell_count") != total_cells:
        raise VtkCompareError(
            f"total counts mismatch: payload=({payload.get('point_count')}, {payload.get('cell_count')}) vs ({total_points}, {total_cells})"
        )

    return {
        "passed": True,
        "time": payload_time,
        "coordinate_frame": payload["coordinate_frame"],
        "total_points": total_points,
        "total_cells": total_cells,
        "max_point_abs_error": max_point_err,
        "max_field_abs_error": max_field_err,
        "units_verified": units_verified,
        "surfaces": surface_reports,
    }


def _parse_csv(raw: str | None) -> set[str] | None:
    if not raw:
        return None
    items = {part.strip() for part in raw.split(",") if part.strip()}
    return items or None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--payload", type=Path, required=True, help="Captured fields-3d JSON file")
    parser.add_argument("--case", type=Path, required=True, help="OpenFOAM case directory on disk")
    parser.add_argument("--expect-surfaces", default=None, help="Comma-separated exact surface names expected")
    parser.add_argument("--forbid-surfaces", default=None, help="Comma-separated surface names that must be absent")
    parser.add_argument("--out", type=Path, default=None, help="Optional JSON report output path")
    args = parser.parse_args()

    payload = json.loads(args.payload.read_text(encoding="utf-8"))
    try:
        report = compare_payload_against_case(
            payload,
            args.case.resolve(),
            expect_surfaces=_parse_csv(args.expect_surfaces),
            forbid_surfaces=_parse_csv(args.forbid_surfaces),
        )
    except VtkCompareError as exc:
        failure = {"passed": False, "error": str(exc)}
        if args.out is not None:
            args.out.write_text(json.dumps(failure, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(failure, indent=2), file=sys.stderr)
        return 1

    text = json.dumps(report, indent=2) + "\n"
    if args.out is not None:
        args.out.write_text(text, encoding="utf-8")
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
