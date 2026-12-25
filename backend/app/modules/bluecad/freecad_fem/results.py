"""Results of a FreeCAD FEM run (spec 503): parse CalculiX output with the existing parsers and gate the verdict.

Units: mm, N, MPa. Nothing is a ``pass`` unless the equilibrium check and the mesh-quality check were both
evaluated and are within their limits; a missing one is ``not_evaluated`` and the verdict is ``incomplete``.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from app.modules.bluecad.fem_adapter_base import _parse_frd_primary_record, _parse_native_frd, _von_mises
from app.modules.bluecad.fem_reactions import _reaction_float
from app.modules.bluecad.freecad_fem.deck_loads import UncorrectableLoad, external_loads

EQUILIBRIUM_WARN_RELATIVE = 1.0e-3  # 0.1 %
EQUILIBRIUM_FAIL_RELATIVE = 0.1  # more than a coarse mesh can lose: the solution itself is wrong
MIN_QUALITY_WARN = 0.05
MISSING = "manca il dato"
_SET_HEADER = re.compile(r"^\s*forces\s*\(fx,\s*fy,\s*fz\)\s+for\s+set\s+(\S+)", re.IGNORECASE)


class ResultParseError(ValueError):
    pass


class ResultUnbalancedError(ValueError):
    """The reactions do not carry the applied load, so no displacement or stress of the run can be shown."""


def _norm(vector: list[float]) -> float:
    return math.sqrt(sum(c * c for c in vector))


def _cross(a: list[float], b: list[float]) -> list[float]:
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def parse_frd_nodes(text: str) -> dict[int, list[float]]:
    """Node coordinates from the ``2C`` block of a CalculiX .frd file."""
    nodes: dict[int, list[float]] = {}
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        if lines[index].strip().startswith("2C"):
            expected = int(lines[index].split()[1])
            index += 1
            while index < len(lines) and lines[index].strip() != "-3":
                if lines[index].strip().startswith("-1"):
                    node_id, values = _parse_frd_primary_record(lines[index])
                    if node_id in nodes:
                        raise ValueError("duplicate FRD node")
                    nodes[node_id] = values[:3]
                index += 1
            if len(nodes) != expected or index == len(lines):
                raise ValueError("incomplete FRD node block")
        index += 1
    return nodes


def parse_reaction_sets(dat_path: Path) -> dict[str, list[dict[str, Any]]]:
    """Reaction blocks keyed by node-set name (CalculiX prints one block per ``*NODE PRINT`` set)."""
    sets: dict[str, list[dict[str, Any]]] = {}
    current: str | None = None
    for raw in dat_path.read_text(encoding="utf-8", errors="replace").splitlines():
        header = _SET_HEADER.match(raw)
        if header:
            current = header.group(1).upper()
            if current in sets:
                return {}
            sets[current] = []
            continue
        parts = raw.split()
        if not parts:
            continue
        if not parts[0].isdigit():
            current = None
        if current is not None:
            if len(parts) != 4:
                return {}
            try:
                sets[current].append({"node_id": int(parts[0]), "force": [_reaction_float(v) for v in parts[1:4]]})
            except ValueError:
                return {}
    return {name: records for name, records in sets.items() if records}


def applied_load(values: dict[str, Any], density_tonne_mm3: float | None, volume_mm3: float | None) -> dict[str, Any]:
    """Resultant of the applied loads, or ``evaluable: false`` with the reason. Pressure on a non-planar face is not evaluable.

    ``scale_n`` adds the magnitude of every load on its own: opposed loads cancel in the resultant, not in the scale.
    """
    total = [0.0, 0.0, 0.0]
    scale_n = 0.0
    for force in values.get("forces") or []:
        direction = force["direction"]
        scale = force["magnitude_n"] / _norm(direction) * (-1.0 if force.get("reversed") else 1.0)
        total = [t + scale * d for t, d in zip(total, direction, strict=True)]
        scale_n += force["magnitude_n"]
    for pressure in values.get("pressures") or []:
        for ref in pressure["faces"]:
            if not ref.get("normal") or not ref.get("area_mm2"):
                return {"evaluable": False, "reason": "pressione su una faccia non piana: risultante non calcolabile",
                        "force_n": None, "scale_n": None}
            # A positive pressure presses onto the face, against its outward normal; reversed flips it.
            sign = 1.0 if pressure.get("reversed") else -1.0
            total = [t + sign * pressure["magnitude_mpa"] * ref["area_mm2"] * n for t, n in zip(total, ref["normal"], strict=True)]
            scale_n += pressure["magnitude_mpa"] * ref["area_mm2"]
    if values.get("self_weight_enabled"):
        if density_tonne_mm3 is None or volume_mm3 is None:
            return {"evaluable": False, "reason": "peso proprio senza densità o volume", "force_n": None, "scale_n": None}
        mass_tonne = density_tonne_mm3 * volume_mm3
        gravity_mm_s2 = [c * 1000.0 for c in values["gravity_m_s2"]]
        total = [t + mass_tonne * g for t, g in zip(total, gravity_mm_s2, strict=True)]
        scale_n += mass_tonne * _norm(gravity_mm_s2)
    return {"evaluable": True, "reason": None, "force_n": total, "scale_n": scale_n}


def evaluate(
    *,
    frd_path: Path,
    dat_path: Path | None,
    inp_path: Path | None,
    setup_values: dict[str, Any],
    mesh: dict[str, Any],
    density_tonne_mm3: float | None,
    volume_mm3: float | None,
    yield_mpa: float | None,
    fixed_count: int,
    fixed_set_names: list[str] | None,
) -> dict[str, Any]:
    if not frd_path.is_file():
        raise ResultParseError("missing frd output")
    text = frd_path.read_text(encoding="utf-8", errors="replace")
    try:
        displacement, stress = _parse_native_frd(text, strict_static=True)
        nodes = parse_frd_nodes(text)
    except (ValueError, IndexError) as exc:
        raise ResultParseError(f"unreadable frd output: {exc}") from exc
    if not re.search(r"(?m)^\s*-3\s+9999\s*\Z", text) or not nodes:
        raise ResultParseError("missing FRD terminator or nodes")
    if mesh.get("nodes", len(nodes)) != len(nodes):
        raise ResultParseError("FRD node count differs from mesh")
    for field, width in ((nodes, 3), (displacement, 3), (stress, 6)):
        if field.keys() != nodes.keys() or any(
            len(row) != width or not all(map(math.isfinite, row)) for row in field.values()
        ):
            raise ResultParseError("incomplete or non-finite FRD field")
    try:
        max_u_node, max_u = max(((n, _norm(v)) for n, v in displacement.items()), key=lambda item: item[1])
        max_vm_node, max_vm = max(((n, _von_mises(v)) for n, v in stress.items()), key=lambda item: item[1])
    except (ValueError, OverflowError) as exc:
        raise ResultParseError("invalid FRD result values") from exc
    if not (math.isfinite(max_u) and math.isfinite(max_vm)):
        raise ResultParseError("non-finite result values")

    reactions = _reactions(dat_path, inp_path, nodes, fixed_count, fixed_set_names)
    applied = applied_load(setup_values, density_tonne_mm3, volume_mm3)
    equilibrium: dict[str, Any] = {"status": "not_evaluated", "reason": applied.get("reason") or reactions["reason"],
                                   "residual_relative": None, "applied_force_n": applied.get("force_n"),
                                   "reaction_force_n": reactions["total_force_n"], "load_scale_n": applied.get("scale_n")}
    if applied["evaluable"] and reactions["total_force_n"] is not None:
        applied_n = applied["force_n"]
        # Never add the reactions to the scale: a wrong one would shrink its own error.
        scale_n = applied["scale_n"]
        if scale_n > 0.0:
            residual = _norm([a + r for a, r in zip(applied_n, reactions["total_force_n"], strict=True)]) / scale_n
            if residual > EQUILIBRIUM_FAIL_RELATIVE:
                raise ResultUnbalancedError(f"reactions {reactions['total_force_n']} N, applied {applied_n} N, "
                                            f"relative residual {residual:.3g} of {scale_n:.6g} N of loads")
            equilibrium.update({"status": "ok" if residual <= EQUILIBRIUM_WARN_RELATIVE else "warning",
                                "residual_relative": residual, "reason": None})
        else:
            equilibrium["reason"] = "carico applicato nullo"

    quality = mesh.get("min_quality")
    mesh_quality: dict[str, Any]
    if isinstance(quality, int | float) and not isinstance(quality, bool) and math.isfinite(quality):
        mesh_quality = {"status": "ok" if quality >= MIN_QUALITY_WARN else "warning", "min_quality": float(quality),
                        "limit": MIN_QUALITY_WARN, "measure": "6*sqrt(2)*V/l_rms^3 over corner nodes (1 = regular tetrahedron)"}
    else:
        mesh_quality = {"status": "not_evaluated", "min_quality": None, "limit": MIN_QUALITY_WARN}

    if "not_evaluated" in (equilibrium["status"], mesh_quality["status"]):
        verdict = "incomplete"
    elif "warning" in (equilibrium["status"], mesh_quality["status"]):
        verdict = "warning"
    else:
        verdict = "pass"
    utilisation: dict[str, Any] = {"status": "not_evaluated", "reason": MISSING, "value": None}
    if yield_mpa:
        utilisation = {"status": "ok", "reason": None, "value": max_vm / yield_mpa, "yield_mpa": yield_mpa}
    return {
        "verdict": verdict,
        "max_displacement": {"value_mm": max_u, "node_id": max_u_node, "location_mm": nodes.get(max_u_node)},
        "max_von_mises": {"value_mpa": max_vm, "node_id": max_vm_node, "location_mm": nodes.get(max_vm_node)},
        "reactions": reactions,
        "equilibrium": equilibrium,
        "mesh": {**mesh, "quality": mesh_quality},
        "utilisation": utilisation,
        "units": {"length": "mm", "force": "N", "moment": "N*mm", "stress": "MPa"},
    }


def _reactions(dat_path: Path | None, inp_path: Path | None, nodes: dict[int, list[float]], fixed_count: int,
               names: list[str] | None) -> dict[str, Any]:
    """Reaction per fixed constraint: CalculiX's RF minus the external load the deck applies to the same node.

    A node held by two constraints is counted once, in the first of them.
    """
    def unavailable(reason: str) -> dict[str, Any]:
        return {"per_constraint": [], "total_force_n": None, "total_moment_n_mm": None, "reason": reason}

    missing = "reazioni non disponibili"
    if dat_path is None or not dat_path.is_file():
        return unavailable(missing)
    by_set = parse_reaction_sets(dat_path)
    # Only the worker knows the actual FreeCAD object names and their setup order.
    if (not isinstance(names, list) or not names or len(names) != fixed_count
            or not all(isinstance(name, str) and by_set.get(name) for name in names)
            or len(set(names)) != fixed_count):
        return unavailable(missing)
    owned: list[list[dict[str, Any]]] = []
    seen: set[int] = set()
    for name in names:
        ids = [record["node_id"] for record in by_set[name]]
        if len(set(ids)) != len(ids) or not set(ids).issubset(nodes):
            return unavailable(missing)
        owned.append([record for record in by_set[name] if record["node_id"] not in seen])
        seen.update(ids)
    if not all(owned):
        return unavailable("due vincoli fissi sugli stessi nodi: le reazioni non si possono attribuire")
    if inp_path is None:
        return unavailable("file di input di CalculiX assente: carico sui nodi vincolati sconosciuto")
    try:
        loads = external_loads(inp_path, seen)
    except UncorrectableLoad as exc:
        return unavailable(str(exc))

    def summarise(records: list[dict[str, Any]]) -> dict[str, Any]:
        force, moment = [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
        for record in records:
            node = record["node_id"]
            reaction = [rf - load for rf, load in zip(record["force"], loads[node], strict=True)]
            force = [f + r for f, r in zip(force, reaction, strict=True)]
            moment = [m + c for m, c in zip(moment, _cross(nodes[node], reaction), strict=True)]
        return {"force_n": force, "moment_n_mm": moment}

    per = [{"set": name, "constraint_index": index, "shared_nodes_counted_earlier": len(by_set[name]) - len(records),
            **summarise(records)}
           for index, (name, records) in enumerate(zip(names, owned, strict=True))]
    total = summarise([record for records in owned for record in records])
    return {"per_constraint": per, "total_force_n": total["force_n"], "total_moment_n_mm": total["moment_n_mm"], "reason": None}
