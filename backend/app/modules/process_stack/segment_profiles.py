"""Deterministic flow-path segment profiles over persisted Process draft runs (spec 407).

Pure read-only projection over ``results_view.build(run, document)``. Orders material
streams along the flow path (breaking recycle edges deterministically) and reports
per-segment values and worst-point diagnostics for gas/O2 build-up, pH, temperature,
and pressure. Never fabricates values for uncomputed quantities.
"""

from __future__ import annotations

import heapq
import math
from typing import Any

from app.modules.process_stack import draft, results_view

_DISSOLVED_O2_KEYS = ("dissolved_o2", "o2", "oxygen")


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _material_stream_meta(document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Fallback stream endpoints from draft document when results_view.streams is empty."""
    objects = document.get("objects") or {}
    meta: dict[str, dict[str, Any]] = {}
    for item in objects.values():
        if not isinstance(item, dict):
            continue
        if item.get("kind") != "stream" or item.get("type") == "EnergyStream":
            continue
        tag = item.get("tag")
        if not isinstance(tag, str) or not tag:
            continue
        src = item.get("source")
        dst = item.get("target")
        src_obj = objects.get(src.get("unit")) if isinstance(src, dict) else None
        dst_obj = objects.get(dst.get("unit")) if isinstance(dst, dict) else None
        from_tag = src_obj.get("tag") if isinstance(src_obj, dict) else None
        to_tag = dst_obj.get("tag") if isinstance(dst_obj, dict) else None
        role = "feed" if src is None else "product" if dst is None else "internal"
        meta[tag] = {"role": role, "from": from_tag, "to": to_tag}
    return meta


def order_flowsheet_segments(
    document: dict[str, Any],
    streams: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], bool]:
    """Order material streams along the flow path with deterministic recycle breaking.

    Starts from feed streams (``from is None``), advancing through downstream units via
    deterministic BFS/topological traversal (tie-breaking by ``stream_tag``). Recycle
    edges (outlets of ``Recycle`` units, or lowest-indegree remaining stream when a closed
    loop has no external feed) are broken so traversal always terminates.
    """
    stream_map = streams if streams else _material_stream_meta(document)
    if not stream_map:
        return [], False

    objects = document.get("objects") or {}
    recycle_unit_tags = {
        str(item["tag"])
        for item in objects.values()
        if isinstance(item, dict)
        and item.get("kind") == "unit"
        and item.get("type") == "Recycle"
        and item.get("tag")
    }
    has_recycle = bool(recycle_unit_tags)

    unit_inlets: dict[str, list[str]] = {}
    unit_outlets: dict[str, list[str]] = {}
    for tag in sorted(stream_map.keys()):
        entry = stream_map[tag]
        from_unit = entry.get("from")
        to_unit = entry.get("to")
        if isinstance(from_unit, str) and from_unit:
            unit_outlets.setdefault(from_unit, []).append(tag)
        if isinstance(to_unit, str) and to_unit:
            unit_inlets.setdefault(to_unit, []).append(tag)

    # Non-recycle incoming edges block downstream units until visited.
    remaining_inlets: dict[str, int] = {}
    for unit_tag, inlet_tags in unit_inlets.items():
        blocking = sum(
            1
            for t in inlet_tags
            if stream_map[t].get("from") not in recycle_unit_tags
        )
        remaining_inlets[unit_tag] = blocking

    ready_heap: list[str] = []
    queued: set[str] = set()
    visited: set[str] = set()

    def _enqueue(tag: str) -> None:
        if tag not in visited and tag not in queued:
            heapq.heappush(ready_heap, tag)
            queued.add(tag)

    # Seed with feed streams (from is None) and outlets of units with 0 blocking inlets.
    for tag in sorted(stream_map.keys()):
        from_unit = stream_map[tag].get("from")
        if from_unit is None:
            _enqueue(tag)
    for unit_tag, count in sorted(remaining_inlets.items()):
        if count == 0:
            for out_tag in unit_outlets.get(unit_tag, []):
                _enqueue(out_tag)

    ordered_tags: list[str] = []
    all_tags = sorted(stream_map.keys())

    while len(ordered_tags) < len(stream_map):
        if not ready_heap:
            # Closed loop or disconnected cycle without external feed: break deterministically.
            has_recycle = True
            remaining = [t for t in all_tags if t not in visited]
            if not remaining:
                break

            def _cycle_key(tag: str) -> tuple[int, str]:
                from_u = stream_map[tag].get("from")
                if not isinstance(from_u, str) or not from_u:
                    return (0, tag)
                return (remaining_inlets.get(from_u, 0), tag)

            chosen = min(remaining, key=_cycle_key)
            _enqueue(chosen)

        current = heapq.heappop(ready_heap)
        if current in visited:
            continue
        visited.add(current)
        ordered_tags.append(current)

        to_unit = stream_map[current].get("to")
        if isinstance(to_unit, str) and to_unit:
            from_unit = stream_map[current].get("from")
            if from_unit not in recycle_unit_tags and remaining_inlets.get(to_unit, 0) > 0:
                remaining_inlets[to_unit] -= 1
            if remaining_inlets.get(to_unit, 0) <= 0:
                for out_tag in unit_outlets.get(to_unit, []):
                    _enqueue(out_tag)

    segments: list[dict[str, Any]] = []
    for idx, tag in enumerate(ordered_tags, start=1):
        entry = stream_map[tag]
        segments.append({
            "segment_index": idx,
            "segment_label": f"segment {idx} of the flowsheet",
            "stream_tag": tag,
            "role": entry.get("role") or "internal",
            "from_unit": entry.get("from"),
            "to_unit": entry.get("to"),
            "_stream": entry,
        })
    return segments, has_recycle


def _extract_quantity(q: Any, missing_reason: str) -> dict[str, Any]:
    if not isinstance(q, dict):
        return {"value": None, "unit": None, "status": "unavailable", "reason": missing_reason}
    val = _finite_number(q.get("value"))
    if val is None:
        return {
            "value": None,
            "unit": None,
            "status": "unavailable",
            "reason": str(q.get("reason") or missing_reason),
        }
    return {"value": val, "unit": str(q.get("unit") or ""), "status": "available", "reason": None}


def _extract_gas_buildup(stream: dict[str, Any], results_label: str) -> dict[str, Any]:
    culture = stream.get("culture")
    if isinstance(culture, dict):
        for key in _DISSOLVED_O2_KEYS:
            item = culture.get(key)
            if isinstance(item, dict):
                val = _finite_number(item.get("value"))
                if val is not None:
                    return {
                        "value": val,
                        "unit": str(item.get("unit") or ""),
                        "basis": "dissolved_o2",
                        "status": "available",
                        "reason": None,
                    }
    vf = stream.get("vapor_fraction")
    if isinstance(vf, dict):
        val = _finite_number(vf.get("value"))
        if val is not None:
            return {
                "value": val,
                "unit": str(vf.get("unit") or "1"),
                "basis": "vapor_fraction",
                "status": "available",
                "reason": None,
            }
        reason = str(vf.get("reason") or "neither dissolved O2 nor vapor fraction was computed")
    else:
        reason = (
            "run was not solved"
            if results_label == "not_solved"
            else "neither dissolved O2 nor vapor fraction was computed"
        )
    return {"value": None, "unit": None, "basis": "unavailable", "status": "unavailable", "reason": reason}


def _extract_ph(stream: dict[str, Any], results_label: str) -> dict[str, Any]:
    culture = stream.get("culture")
    if isinstance(culture, dict) and "ph" in culture:
        return _extract_quantity(culture.get("ph"), "pH was not computed on this stream")
    reason = "run was not solved" if results_label == "not_solved" else "pH was not computed on this stream"
    return {"value": None, "unit": None, "status": "unavailable", "reason": reason}


def _route_desc(seg: dict[str, Any]) -> str:
    src = seg.get("from_unit") or "feed"
    dst = seg.get("to_unit") or "product"
    return f"{seg['stream_tag']}, {src} -> {dst}"


def _mixed_unit_reason(key: str, segs: list[dict[str, Any]]) -> str:
    units = sorted({s[key]["unit"] or "none" for s in segs})
    return f"{key} values use different units ({', '.join(units)}), so no single worst point is compared"


def _build_worst_points(segments: list[dict[str, Any]], results_label: str) -> dict[str, dict[str, Any]]:
    not_solved_suffix = " (run not solved)" if results_label == "not_solved" else ""
    worst: dict[str, dict[str, Any]] = {}

    # 1. gas_buildup (maximum), one worst point per basis: dissolved O2 and vapor fraction are different quantities.
    gas_segs = [s for s in segments if s["gas_buildup"]["status"] == "available"]
    if not gas_segs:
        worst["gas_buildup"] = {
            "status": "unavailable",
            "criterion": "maximum",
            "reason": f"gas build-up (dissolved O2 or vapor fraction) was not computed on any segment{not_solved_suffix}",
        }
    else:
        by_basis: dict[str, dict[str, Any]] = {}
        for basis in sorted({s["gas_buildup"]["basis"] for s in gas_segs}):
            basis_segs = [s for s in gas_segs if s["gas_buildup"]["basis"] == basis]
            units = sorted({s["gas_buildup"]["unit"] for s in basis_segs})
            if len(units) > 1:
                by_basis[basis] = {
                    "status": "unavailable",
                    "criterion": "maximum",
                    "basis": basis,
                    "reason": f"{basis} values use different units ({', '.join(u or 'none' for u in units)})",
                }
                continue
            top = max(basis_segs, key=lambda s: (s["gas_buildup"]["value"], -s["segment_index"]))
            g = top["gas_buildup"]
            unit_suffix = f" {g['unit']}" if g["unit"] else ""
            by_basis[basis] = {
                "status": "available",
                "criterion": "maximum",
                "basis": basis,
                "segment_index": top["segment_index"],
                "segment_label": top["segment_label"],
                "stream_tag": top["stream_tag"],
                "from_unit": top["from_unit"],
                "to_unit": top["to_unit"],
                "value": g["value"],
                "unit": g["unit"],
                "summary": f"Highest {basis} at {top['segment_label']} ({_route_desc(top)}): {g['value']:g}{unit_suffix}",
            }
        worst["gas_buildup"] = {
            "status": "available" if any(w["status"] == "available" for w in by_basis.values()) else "unavailable",
            "criterion": "maximum",
            "by_basis": by_basis,
            "summary": "; ".join(w.get("summary") or f"{k}: unavailable ({w['reason']})" for k, w in by_basis.items()),
        }
        if worst["gas_buildup"]["status"] == "unavailable":
            worst["gas_buildup"]["reason"] = worst["gas_buildup"].pop("summary")

    # 2. ph (max deviation from 7.0)
    ph_segs = [s for s in segments if s["ph"]["status"] == "available"]
    if not ph_segs:
        worst["ph"] = {
            "status": "unavailable",
            "criterion": "max_deviation_from_neutral",
            "reason": f"pH was not computed on any segment{not_solved_suffix}",
        }
    else:
        top = max(ph_segs, key=lambda s: (abs(s["ph"]["value"] - 7.0), -s["segment_index"]))
        ph_vals = [s["ph"]["value"] for s in ph_segs]
        p = top["ph"]
        min_ph = min(ph_vals)
        max_ph = max(ph_vals)
        worst["ph"] = {
            "status": "available",
            "criterion": "max_deviation_from_neutral",
            "segment_index": top["segment_index"],
            "segment_label": top["segment_label"],
            "stream_tag": top["stream_tag"],
            "from_unit": top["from_unit"],
            "to_unit": top["to_unit"],
            "value": p["value"],
            "unit": p["unit"],
            "deviation_from_neutral": abs(p["value"] - 7.0),
            "min_ph": min_ph,
            "max_ph": max_ph,
            "min_value": min_ph,
            "max_value": max_ph,
            "summary": f"Worst pH deviation at {top['segment_label']} ({_route_desc(top)}): {p['value']:g} (range {min_ph:g}..{max_ph:g})",
        }

    # 3. temperature (maximum)
    temp_segs = [s for s in segments if s["temperature"]["status"] == "available"]
    if not temp_segs:
        worst["temperature"] = {
            "status": "unavailable",
            "criterion": "maximum",
            "reason": f"temperature was not computed on any segment{not_solved_suffix}",
        }
    elif len({s["temperature"]["unit"] for s in temp_segs}) > 1:
        worst["temperature"] = {
            "status": "unavailable",
            "criterion": "maximum",
            "reason": _mixed_unit_reason("temperature", temp_segs),
        }
    else:
        top = max(temp_segs, key=lambda s: (s["temperature"]["value"], -s["segment_index"]))
        t_vals = [s["temperature"]["value"] for s in temp_segs]
        t = top["temperature"]
        unit_suffix = f" {t['unit']}" if t["unit"] else ""
        worst["temperature"] = {
            "status": "available",
            "criterion": "maximum",
            "segment_index": top["segment_index"],
            "segment_label": top["segment_label"],
            "stream_tag": top["stream_tag"],
            "from_unit": top["from_unit"],
            "to_unit": top["to_unit"],
            "value": t["value"],
            "unit": t["unit"],
            "min_value": min(t_vals),
            "max_value": max(t_vals),
            "summary": f"Highest temperature at {top['segment_label']} ({_route_desc(top)}): {t['value']:g}{unit_suffix}",
        }

    # 4. pressure (minimum)
    pres_segs = [s for s in segments if s["pressure"]["status"] == "available"]
    if not pres_segs:
        worst["pressure"] = {
            "status": "unavailable",
            "criterion": "minimum",
            "reason": f"pressure was not computed on any segment{not_solved_suffix}",
        }
    elif len({s["pressure"]["unit"] for s in pres_segs}) > 1:
        worst["pressure"] = {
            "status": "unavailable",
            "criterion": "minimum",
            "reason": _mixed_unit_reason("pressure", pres_segs),
        }
    else:
        top = min(pres_segs, key=lambda s: (s["pressure"]["value"], s["segment_index"]))
        p = top["pressure"]
        inlet_p = segments[0]["pressure"] if segments else None
        delta_from_inlet: float | None = None
        if (
            isinstance(inlet_p, dict)
            and inlet_p.get("status") == "available"
            and inlet_p.get("unit") == p["unit"]
            and inlet_p.get("value") is not None
        ):
            delta_from_inlet = p["value"] - inlet_p["value"]
        unit_suffix = f" {p['unit']}" if p["unit"] else ""
        worst["pressure"] = {
            "status": "available",
            "criterion": "minimum",
            "segment_index": top["segment_index"],
            "segment_label": top["segment_label"],
            "stream_tag": top["stream_tag"],
            "from_unit": top["from_unit"],
            "to_unit": top["to_unit"],
            "value": p["value"],
            "unit": p["unit"],
            "delta_from_inlet": delta_from_inlet,
            "summary": f"Lowest pressure at {top['segment_label']} ({_route_desc(top)}): {p['value']:g}{unit_suffix}",
        }

    return worst


def build_segment_profiles(run: dict[str, Any], document: dict[str, Any]) -> dict[str, Any]:
    """Build deterministic flow-path segment profiles for one persisted draft run."""
    view = results_view.build(run, document)
    results_label = str(view.get("label") or "not_solved")
    view_streams = view.get("streams") or {}
    ordered, has_recycle = order_flowsheet_segments(document, view_streams)

    no_result_reason = "run was not solved" if results_label == "not_solved" else "stream result unavailable"
    segments: list[dict[str, Any]] = []
    for item in ordered:
        raw_stream = item.pop("_stream", {})
        stream_data = view_streams.get(item["stream_tag"], raw_stream)
        segments.append({
            "segment_index": item["segment_index"],
            "segment_label": item["segment_label"],
            "stream_tag": item["stream_tag"],
            "role": item["role"],
            "from_unit": item["from_unit"],
            "to_unit": item["to_unit"],
            "gas_buildup": _extract_gas_buildup(stream_data, results_label),
            "ph": _extract_ph(stream_data, results_label),
            "temperature": _extract_quantity(stream_data.get("temperature"), no_result_reason),
            "pressure": _extract_quantity(stream_data.get("pressure"), no_result_reason),
        })

    worst_points = _build_worst_points(segments, results_label)
    summary_lines = [
        worst_points[key]["summary"]
        if worst_points[key]["status"] == "available"
        else f"{key}: unavailable ({worst_points[key]['reason']})"
        for key in ("gas_buildup", "ph", "temperature", "pressure")
    ]

    return {
        "run_id": view.get("run_id"),
        "draft_revision": view.get("draft_revision"),
        "results_label": results_label,
        "segment_count": len(segments),
        "has_recycle": has_recycle,
        "segments": segments,
        "worst_points": worst_points,
        "summary_lines": summary_lines,
    }


def run_profiles(workspace_id: str, draft_id: str, run_id: str) -> dict[str, Any]:
    """Load persisted run and revision document and return segment profiles."""
    directory = draft.draft_dir(workspace_id, draft_id)
    run = draft.get_run(workspace_id, draft_id, run_id)
    document = draft.load_revision(directory, run["draft_revision"])["document"]
    return build_segment_profiles(run, document)
