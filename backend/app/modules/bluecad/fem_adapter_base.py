"""BLUECAD CalculiX FEM adapter.

The solver deck is assembled only from mesh input plus schema-shaped AnalysisSpec
fields. ``force_total`` loads are approximated in v0 by dividing each component
uniformly across nodes found in the target ``LOAD_<label>`` node set.
Expected units follow BLUECAD v0: geometry in mm, force in N, mass in kg, stress
in MPa; no unit conversion is performed here.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from app.modules.bluecad.export import sha256_file
from app.modules.bluecad.fem_reactions import _parse_reactions

_ERROR_PATTERN = re.compile(r"\*error|error:", re.IGNORECASE)
_DIVERGED_PATTERN = re.compile(r"diverg|non.?conver|no convergence", re.IGNORECASE)
_SUPPORTED_METRICS = {"max_displacement", "max_von_mises"}
_VOLUME_ELEMENT_PREFIXES = ("C3D", "DC3D")


def append_tier3_checks(
    report: dict[str, Any],
    result_summary: dict[str, Any],
    pass_criteria: list[dict[str, Any]] | dict[str, Any],
) -> dict[str, Any]:
    """Append deterministic Tier 3 checks to a validation report."""
    checks = list(report.get("checks", []))
    errors = list(report.get("errors", []))
    criteria = _criteria_list(pass_criteria)
    for item in criteria:
        metric = item["metric"]
        if metric not in _SUPPORTED_METRICS:
            errors.append({"code": "UNKNOWN_METRIC", "detail": {"metric": metric}})
            checks.append({"id": f"T3_{metric.upper()}", "tier": 3, "status": "error", "detail": {"metric": metric}})
            continue
        actual = float(result_summary[metric]["value"])
        expected = float(item["value"])
        op = item["op"]
        passed = _compare(actual, op, expected)
        checks.append(
            {
                "id": f"T3_{metric.upper()}",
                "tier": 3,
                "status": "pass" if passed else "fail",
                "detail": {"metric": metric, "op": op, "actual": actual, "value": expected},
                "hint": f"{metric} must be {op} {expected:.9g}",
            }
        )
    verdict = (
        "error"
        if errors or any(check["status"] == "error" for check in checks)
        else ("fail" if any(check["status"] == "fail" for check in checks) else report.get("verdict", "pass"))
    )
    return {**report, "checks": checks, "errors": errors, "verdict": verdict}


def _parse_outputs(frd_path: Path, dat_path: Path, mesh: dict[str, Any]) -> dict[str, Any]:
    if not frd_path.exists():
        raise ValueError("missing frd output")
    text = frd_path.read_text(encoding="utf-8", errors="replace")
    displacement, stress = _parse_native_frd(text)
    if not displacement or not stress:
        displacement, stress = _parse_legacy_frd(text)
    if not displacement or not stress:
        raise ValueError("frd missing displacement or stress records")

    max_u_node, max_u = max(
        ((node_id, math.sqrt(sum(component * component for component in values[:3]))) for node_id, values in displacement.items()),
        key=lambda item: item[1],
    )
    max_vm_node, max_vm = max(
        ((node_id, _von_mises(values)) for node_id, values in stress.items()),
        key=lambda item: item[1],
    )
    adjacent = sorted(mesh["node_to_elements"].get(max_vm_node, set()))
    if not adjacent:
        raise ValueError(f"stress node {max_vm_node} is not attached to a volume element")
    reactions = _parse_reactions(dat_path) if dat_path.exists() else []
    result = {
        "max_displacement": {"node_id": max_u_node, "value": max_u},
        "max_von_mises": {"element_id": adjacent[0], "node_id": max_vm_node, "value": max_vm},
        "reactions": reactions,
    }
    # Only label a stress when mesh coordinates and a bore surface set prove
    # the physical position. The global maximum has no such location claim.
    samples = _sample_bore_midspan(stress, mesh)
    if samples:
        result["sampled_locations"] = samples
    return result


def _sample_bore_midspan(stress: dict[int, list[float]], mesh: dict[str, Any]) -> list[dict[str, Any]]:
    coords = mesh.get("node_coordinates")
    sets = mesh.get("node_sets")
    if not isinstance(coords, dict) or not isinstance(sets, dict):
        return []
    bore_sets = [nodes for name, nodes in sets.items() if str(name).startswith("LOAD_") and str(name).endswith("_bore")]
    if len(bore_sets) != 1:
        return []
    bore = sorted(node for node in bore_sets[0] if node in stress and node in coords)
    if not bore:
        return []
    try:
        points = {node: tuple(float(value) for value in coords[node][:3]) for node in bore}
        lows = [min(point[i] for point in points.values()) for i in range(3)]
        highs = [max(point[i] for point in points.values()) for i in range(3)]
        # Z is vertical. The tube axis is the longest horizontal extent of the
        # bore; a vertical tube has no "top" and gets no sample.
        axis = 0 if highs[0] - lows[0] >= highs[1] - lows[1] else 1
        side = 1 - axis
        span = highs[axis] - lows[axis]
        if span <= highs[2] - lows[2]:
            return []
        mid = (lows[axis] + highs[axis]) / 2.0
        c_side = (lows[side] + highs[side]) / 2.0
        c_z = (lows[2] + highs[2]) / 2.0
        radii = [math.hypot(point[side] - c_side, point[2] - c_z) for point in points.values()]
        radius = max(radii)
        if span <= 0.0 or radius <= 0.0 or min(radii) < 0.98 * radius:
            return []
        node = min(bore, key=lambda item: (
            abs(points[item][axis] - mid) / span
            + abs(points[item][side] - c_side) / radius
            + abs(points[item][2] - c_z - radius) / radius,
            item,
        ))
        x, y, z = points[node]
        point = points[node]
        if (
            abs(point[axis] - mid) > 0.05 * span
            or abs(point[side] - c_side) > 0.05 * radius
            or abs(point[2] - c_z - radius) > 0.05 * radius
        ):
            return []
        value = _von_mises(stress[node])
        if not math.isfinite(value):
            return []
    except (TypeError, ValueError, IndexError):
        return []
    return [{
        "location": "inner_top",
        "stress_measure": "von_mises",
        "value_mpa": value,
        "node_id": node,
        "coordinates_mm": [x, y, z],
        "selection": "bore surface node nearest the crown at midspan (Z up)",
    }]


def _parse_native_frd(text: str, *, strict_static: bool = False) -> tuple[dict[int, list[float]], dict[int, list[float]]]:
    """Parse CalculiX fixed-width nodal DISP/STRESS result blocks."""
    lines = text.splitlines()
    displacement: dict[int, list[float]] = {}
    stress: dict[int, list[float]] = {}
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        if not stripped.startswith("-4"):
            index += 1
            continue
        fields = stripped.split()
        if len(fields) < 2:
            index += 1
            continue
        block_name = fields[1].upper()
        if strict_static and ((block_name == "DISP" and displacement) or (block_name == "STRESS" and stress)):
            raise ValueError(f"repeated {block_name} block in static analysis")
        index += 1
        components: list[str] = []
        while index < len(lines) and lines[index].strip().startswith("-5"):
            component_fields = lines[index].strip().split()
            if len(component_fields) >= 2 and component_fields[1].upper() != "ALL":
                components.append(component_fields[1].upper())
            index += 1
        records: dict[int, list[float]] = {}
        while index < len(lines):
            current = lines[index].rstrip("\n")
            current_stripped = current.strip()
            if current_stripped == "-3" or current_stripped.startswith("-4") or current_stripped.startswith("100"):
                break
            if current_stripped.startswith("-1"):
                node_id, values = _parse_frd_primary_record(current)
                index += 1
                while index < len(lines) and lines[index].strip().startswith("-2"):
                    values.extend(_parse_frd_continuation(lines[index]))
                    index += 1
                if strict_static and block_name in {"DISP", "STRESS"} and node_id in records:
                    raise ValueError(f"duplicate {block_name} node")
                records[node_id] = values[: len(components) or None]
                continue
            index += 1
        if strict_static and block_name in {"DISP", "STRESS"} and (
            not records or index == len(lines) or lines[index].strip() != "-3"
        ):
            raise ValueError(f"incomplete {block_name} block")
        if block_name == "DISP" and records:
            displacement = records
        elif block_name == "STRESS" and records:
            stress = records
        if index < len(lines) and lines[index].strip() == "-3":
            index += 1
    return displacement, stress


def _parse_frd_primary_record(line: str) -> tuple[int, list[float]]:
    match = re.match(r"^\s*-1\s+(\d+)(.*)$", line)
    if match is None:
        raise ValueError(f"invalid FRD result record: {line!r}")
    node_id = int(match.group(1))
    return node_id, _parse_frd_value_tail(match.group(2))


def _parse_frd_continuation(line: str) -> list[float]:
    match = re.match(r"^\s*-2(.*)$", line)
    if match is None:
        raise ValueError(f"invalid FRD continuation record: {line!r}")
    return _parse_frd_value_tail(match.group(1))


def _parse_frd_value_tail(tail: str) -> list[float]:
    values: list[float] = []
    if not tail:
        return values
    padded = tail.rstrip()
    for offset in range(0, len(padded), 12):
        field = padded[offset : offset + 12].strip()
        if not field:
            continue
        try:
            values.append(float(field))
        except ValueError:
            match = re.fullmatch(r"(.+)([+-])(\d{3})", field)
            if match is None:
                raise ValueError(f"invalid FRD numeric field: {field!r}") from None
            values.append(float(f"{match.group(1)}e{match.group(2)}{match.group(3)}"))
    return values


def _parse_legacy_frd(text: str) -> tuple[dict[int, list[float]], dict[int, list[float]]]:
    displacement: dict[int, list[float]] = {}
    stress: dict[int, list[float]] = {}
    for raw in text.splitlines():
        parts = raw.split()
        if not parts or parts[0].startswith("#"):
            continue
        tag = parts[0].upper()
        if tag == "DISP" and len(parts) == 5:
            displacement[int(parts[1])] = [float(value) for value in parts[2:5]]
        elif tag == "STRESS" and len(parts) >= 4:
            stress[int(parts[2])] = [float(parts[3]), 0.0, 0.0, 0.0, 0.0, 0.0]
    return displacement, stress


def _von_mises(values: list[float]) -> float:
    if len(values) < 6:
        raise ValueError("stress record has fewer than six tensor components")
    s_xx, s_yy, s_zz, s_xy, s_yz, s_zx = values[:6]
    return math.sqrt(
        0.5 * ((s_xx - s_yy) ** 2 + (s_yy - s_zz) ** 2 + (s_zz - s_xx) ** 2)
        + 3.0 * (s_xy**2 + s_yz**2 + s_zx**2)
    )


def _parse_header(line: str) -> tuple[str, dict[str, str]]:
    parts = [part.strip() for part in line[1:].split(",")]
    header = parts[0].upper()
    params: dict[str, str] = {}
    for part in parts[1:]:
        if "=" in part:
            key, value = part.split("=", 1)
            params[key.strip().upper()] = value.strip()
    return header, params


def _integer_values(line: str) -> list[int]:
    values: list[int] = []
    for token in line.split(","):
        stripped = token.strip()
        if not stripped:
            continue
        try:
            values.append(int(stripped))
        except ValueError:
            if values:
                break
    return values


def _criteria_list(value: list[dict[str, Any]] | dict[str, Any]) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return value
    return [{"metric": metric, "op": "<=", "value": limit} for metric, limit in value.items()]


def _compare(actual: float, op: str, expected: float) -> bool:
    return {"<=": actual <= expected, "<": actual < expected, ">=": actual >= expected, ">": actual > expected, "==": actual == expected}[op]


def _require_node_set(mesh: dict[str, Any], name: str) -> None:
    if name not in mesh["node_sets"] or not mesh["node_sets"][name]:
        raise ValueError(f"mesh node set missing or empty: {name}")


def _require_element_set(mesh: dict[str, Any], name: str) -> None:
    if name not in mesh["element_sets"] or not mesh["element_sets"][name]:
        raise ValueError(f"mesh element set missing or empty: {name}")


def _artifact_map(paths: dict[str, Path]) -> dict[str, Any]:
    return {
        role: {"path": str(path), "sha256": sha256_file(path), "bytes": path.stat().st_size}
        for role, path in paths.items()
        if path.exists()
    }


def _error(
    code: str,
    detail: dict[str, Any],
    artifacts: dict[str, Any],
    returncode: int | None = None,
    tool: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": "bluecad_result_summary_v0_1",
        "verdict": "error",
        "errors": [{"code": code, "detail": detail}],
        "solver": {"tool_id": "calculix", "version": (tool or {}).get("version_pin"), "returncode": returncode},
        "artifacts": artifacts,
    }
