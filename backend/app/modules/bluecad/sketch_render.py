"""Subprocess-isolated 2D/3D HLR SVG and STL sketch renderer for BLUECAD chat sketches."""

from __future__ import annotations

import json
import multiprocessing as mp
import queue
import re
import shutil
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import Any, Literal

from app.core.paths import build_paths
from app.modules.bluecad.assembly import assemble_parts
from app.modules.bluecad.models import BluecadError
from app.modules.bluecad.spec import canonicalize_geometry_spec

DEFAULT_TIMEOUT_SECONDS = 30.0
MAX_SKETCHES_PER_WORKSPACE = 100
_WORKER_POLL_SECONDS = 0.1
_WORKER_JOIN_GRACE_SECONDS = 1.0
_SKETCH_ID_RE = re.compile(r"^[0-9a-f]{32}$")

SketchMode = Literal["2d", "3d"]
SketchView = Literal["top", "front", "side"]

_VIEWPORT_CONFIGS: dict[str, tuple[tuple[float, float, float], tuple[float, float, float]]] = {
    "top": ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0)),
    "front": ((0.0, -1.0, 0.0), (0.0, 0.0, 1.0)),
    "side": ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
    "iso": ((1.0, 1.0, 1.0), (0.0, 0.0, 1.0)),
}


@dataclass(frozen=True)
class RenderedSketch:
    sketch_id: str
    mode: SketchMode
    view: SketchView | None
    sketch_dir: Path
    svg_path: Path
    stl_path: Path | None
    meta_path: Path
    canonical_spec: dict[str, Any]


def validate_sketch_id(sketch_id: str) -> str:
    """Validate strict 32-char lowercase hex UUID4 format."""
    if not isinstance(sketch_id, str) or not _SKETCH_ID_RE.fullmatch(sketch_id):
        raise ValueError("Invalid sketch_id format.")
    return sketch_id


def resolve_sketch_dir(workspace_id: str, sketch_id: str) -> Path:
    """Resolve and containment-check a workspace sketch directory."""
    validate_sketch_id(sketch_id)
    sketches_dir = build_paths().workspace_bluecad_sketches_dir(workspace_id).resolve()
    target = (sketches_dir / sketch_id).resolve()
    target.relative_to(sketches_dir)
    return target


def load_sketch_metadata(workspace_id: str, sketch_id: str) -> dict[str, Any]:
    """Load saved sketch.json metadata for a workspace sketch."""
    sketch_dir = resolve_sketch_dir(workspace_id, sketch_id)
    meta_path = (sketch_dir / "sketch.json").resolve()
    meta_path.relative_to(sketch_dir)
    if not meta_path.is_file():
        raise FileNotFoundError(f"Sketch {sketch_id} not found.")
    return json.loads(meta_path.read_text(encoding="utf-8"))


def render_sketch(
    workspace_id: str,
    spec: dict[str, Any],
    *,
    mode: SketchMode = "2d",
    view: SketchView | None = None,
    sources: dict[str, dict[str, Any]] | None = None,
    draft_note: str | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_SECONDS,
    prune: bool = True,
) -> RenderedSketch:
    """Render a GeometrySpec to preview.svg (and model.stl when mode='3d') in a spawned subprocess."""
    if mode not in ("2d", "3d"):
        raise BluecadError("SPEC_INVALID", {"message": f"Unsupported sketch mode: {mode}"})
    resolved_view: SketchView | None = None
    if mode == "2d":
        resolved_view = view or "top"
        if resolved_view not in ("top", "front", "side"):
            raise BluecadError("SPEC_INVALID", {"message": f"Unsupported 2D sketch view: {resolved_view}"})

    canonical = canonicalize_geometry_spec(spec)
    sketch_id = uuid.uuid4().hex
    sketches_root = build_paths().workspace_bluecad_sketches_dir(workspace_id)
    sketches_root.mkdir(parents=True, exist_ok=True)
    sketch_dir = sketches_root / sketch_id
    sketch_dir.mkdir(parents=True, exist_ok=False)

    svg_path = sketch_dir / "preview.svg"
    stl_path = (sketch_dir / "model.stl") if mode == "3d" else None
    meta_path = sketch_dir / "sketch.json"

    try:
        _run_render_subprocess(
            canonical=canonical,
            mode=mode,
            view=resolved_view,
            svg_path=svg_path,
            stl_path=stl_path,
            timeout_s=timeout_s,
        )
        if not svg_path.is_file() or svg_path.stat().st_size == 0:
            raise BluecadError("EXPORT_ERROR", {"message": "Sketch SVG output was not produced."})
        if stl_path is not None and (not stl_path.is_file() or stl_path.stat().st_size == 0):
            raise BluecadError("EXPORT_ERROR", {"message": "Sketch STL output was not produced."})

        metadata = {
            "sketch_id": sketch_id,
            "workspace_id": workspace_id,
            "mode": mode,
            "view": resolved_view,
            "draft_note": draft_note or (canonical.get("draft") or {}).get("note") or canonical.get("name") or "CAD Sketch",
            "spec": canonical,
            "sources": sources or {},
            "created_at": datetime.now(UTC).isoformat(),
        }
        meta_path.write_text(json.dumps(metadata, indent=2, sort_keys=True), encoding="utf-8")
        if prune:
            _prune_old_sketches(sketches_root, keep=MAX_SKETCHES_PER_WORKSPACE, workspace_id=workspace_id)
    except Exception:
        shutil.rmtree(sketch_dir, ignore_errors=True)
        raise

    return RenderedSketch(
        sketch_id=sketch_id,
        mode=mode,
        view=resolved_view,
        sketch_dir=sketch_dir,
        svg_path=svg_path,
        stl_path=stl_path,
        meta_path=meta_path,
        canonical_spec=canonical,
    )


def paper_diagram_svg(interpretation: dict[str, Any], destination: Literal["cad", "process"]) -> str:
    """Labeled nonmetric overlay of what one destination would build."""
    dimensions = interpretation.get("dimensions", [])
    if destination == "cad":
        nodes = interpretation.get("parts", [])
        edges = [f'{item.get("source")} → {item.get("target")}' for item in interpretation.get("cad_connections", [])]
    else:
        nodes = interpretation.get("units", [])
        edges = [f'{item["source"]}.{item["source_port"]} → {item["target"]}.{item["target_port"]}'
                 for item in interpretation.get("connections", [])]
        for item in interpretation.get("endpoints", []):
            tag = f' {item["tag"]}' if item.get("tag") else ""
            port = f'{item["unit"]}.{item["port"]}'
            edges.append(f"feed{tag} → {port}" if item["kind"] == "feed" else f"{port} → product{tag}")
    rows = min(60, max(len(dimensions), len(nodes), 1))
    height = 100 + 28 * (rows + len(edges) + 1)
    labels = [f'<text x="24" y="34" font-size="18">{escape(str(interpretation.get("name", "Paper sketch")))}</text>',
              f'<text x="24" y="57" font-size="12">{escape(str(interpretation.get("view", "top")))} view · nonmetric diagram</text>']
    for index, node in enumerate(nodes[:60]):
        title = node.get("label") or node.get("part_id") or node.get("tag") or "?"
        kind = node.get("kind") or node.get("type") or "part"
        y = 90 + index * 28
        labels.append(f'<rect x="22" y="{y - 17}" width="200" height="23" fill="#eef4fa" stroke="#52677b"/>')
        labels.append(f'<text x="29" y="{y}" font-size="12">{escape(str(title))} ({escape(str(kind))})</text>')
    for index, dim in enumerate(dimensions[:60]):
        y = 90 + index * 28
        unreadable = dim.get("provenance") == "unreadable"
        value = "? UNREADABLE" if unreadable else f"{dim.get('value')} {dim.get('unit')}"
        color = "#b42318" if unreadable else "#182f43"
        labels.append(f'<text x="245" y="{y}" font-size="12" fill="{color}">'
                      f'{escape(str(dim.get("label", dim.get("key", "dimension"))))}: {escape(value)}'
                      f' [{escape(str(dim.get("provenance", "unknown")))}]</text>')
    for index, edge in enumerate(edges):
        y = 95 + (rows + index) * 28
        labels.append(f'<text x="24" y="{y}" font-size="12" fill="#324d67">{escape(edge)}</text>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="850" height="{height}" '
           f'viewBox="0 0 850 {height}" role="img"><rect width="850" height="{height}" fill="white"/>'
           + "".join(labels) + "</svg>")


def render_paper_diagram(workspace_id: str, interpretation: dict[str, Any],
                         revision: str, thread_id: str, *, prune: bool = True) -> RenderedSketch:
    """Labeled nonmetric overlay; no fabricated measurements reach the CAD kernel."""
    sketch_id = uuid.uuid4().hex
    root = build_paths().workspace_bluecad_sketches_dir(workspace_id)
    root.mkdir(parents=True, exist_ok=True)
    directory = root / sketch_id
    directory.mkdir()
    svg = paper_diagram_svg(interpretation, "cad" if interpretation.get("parts") else "process")
    svg_path = directory / "preview.svg"
    svg_path.write_text(svg, encoding="utf-8")
    meta_path = directory / "sketch.json"
    meta_path.write_text(json.dumps({
        "sketch_id": sketch_id, "workspace_id": workspace_id, "paper_revision": revision,
        "paper_thread_id": thread_id, "draft_note": interpretation.get("draft_note"),
        "mode": "2d", "view": interpretation.get("view"), "spec": None,
        "created_at": datetime.now(UTC).isoformat(),
    }, sort_keys=True), encoding="utf-8")
    if prune:
        _prune_old_sketches(root, keep=MAX_SKETCHES_PER_WORKSPACE, workspace_id=workspace_id)
    return RenderedSketch(sketch_id, "2d", interpretation.get("view"), directory,
                          svg_path, None, meta_path, {})


def _protected_paper_sketch_ids(workspace_id: str) -> set[str]:
    import sqlite3

    from app.core.database import open_sqlite_connection

    try:
        with open_sqlite_connection() as conn:
            rows = conn.execute(
                "SELECT r.sketch_id FROM paper_sketch_threads t "
                "JOIN paper_sketch_revisions r ON r.revision = t.current_revision "
                "WHERE t.workspace_id = ? AND t.handoff_state IN ('idle', 'reserved') "
                "AND r.sketch_id IS NOT NULL",
                (workspace_id,),
            ).fetchall()
            return {str(row["sketch_id"]) for row in rows if row["sketch_id"]}
    except sqlite3.OperationalError:
        return set()


def _prune_old_sketches(
    sketches_root: Path, *, keep: int = MAX_SKETCHES_PER_WORKSPACE, workspace_id: str | None = None
) -> None:
    if not sketches_root.is_dir():
        return
    protected = _protected_paper_sketch_ids(workspace_id) if workspace_id else set()
    dirs = [
        entry
        for entry in sketches_root.iterdir()
        if entry.is_dir() and _SKETCH_ID_RE.fullmatch(entry.name) and entry.name not in protected
    ]
    if len(dirs) <= keep:
        return
    dirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for stale in dirs[keep:]:
        shutil.rmtree(stale, ignore_errors=True)


def _run_render_subprocess(
    *,
    canonical: dict[str, Any],
    mode: SketchMode,
    view: SketchView | None,
    svg_path: Path,
    stl_path: Path | None,
    timeout_s: float,
) -> None:
    context = mp.get_context("spawn")
    result_queue = context.Queue(maxsize=1)
    process = context.Process(
        target=_render_worker,
        args=(canonical, mode, view, str(svg_path), str(stl_path) if stl_path is not None else None, result_queue),
        daemon=True,
    )
    try:
        process.start()
    except Exception as exc:
        result_queue.close()
        raise BluecadError("KERNEL_ERROR", {"message": "sketch worker could not start", "type": type(exc).__name__}) from exc

    payload: dict[str, Any] | None = None
    deadline = time.monotonic() + timeout_s
    try:
        while payload is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                break
            try:
                payload = result_queue.get(timeout=min(_WORKER_POLL_SECONDS, remaining))
            except queue.Empty:
                if process.is_alive():
                    continue
                process.join()
                try:
                    payload = result_queue.get(timeout=_WORKER_POLL_SECONDS)
                except queue.Empty:
                    break
        if payload is None:
            if process.is_alive():
                process.kill()
                process.join()
                raise BluecadError("TIMEOUT", {"timeout_s": timeout_s, "message": "Sketch render timed out."})
            raise BluecadError("KERNEL_ERROR", {"message": "sketch worker exited without result", "exitcode": process.exitcode})
        if process.is_alive():
            process.join(timeout=_WORKER_JOIN_GRACE_SECONDS)
            if process.is_alive():
                process.kill()
                process.join()
    finally:
        result_queue.close()
        result_queue.join_thread()

    if not payload.get("ok"):
        err = payload.get("error") or {}
        raise BluecadError(err.get("code", "KERNEL_ERROR"), err.get("detail", {"message": "Sketch render failed."}))


def _render_worker(
    canonical: dict[str, Any],
    mode: SketchMode,
    view: SketchView | None,
    svg_path_str: str,
    stl_path_str: str | None,
    result_queue: Any,
) -> None:
    try:
        import build123d as bd

        placed = assemble_parts(canonical)
        shapes = [part.shape for part in placed.values() if part.shape is not None]
        if not shapes:
            raise BluecadError("KERNEL_ERROR", {"message": "No solid shapes produced for sketch."})
        compound = bd.Compound(children=shapes) if len(shapes) > 1 else shapes[0]

        bbox = compound.bounding_box()
        max_extent = max(
            float(bbox.max.X - bbox.min.X),
            float(bbox.max.Y - bbox.min.Y),
            float(bbox.max.Z - bbox.min.Z),
            1.0,
        )
        scale = 180.0 / max_extent

        view_key = "iso" if mode == "3d" else (view or "top")
        vp_origin, vp_up = _VIEWPORT_CONFIGS[view_key]
        vis, hid = compound.project_to_viewport(vp_origin, viewport_up=vp_up)

        exporter = bd.ExportSVG(scale=scale, margin=12.0)
        exporter.add_layer("visible", line_weight=0.45)
        exporter.add_layer("hidden", line_type=bd.LineType.DASHED, line_weight=0.22)
        if vis:
            exporter.add_shape(vis, layer="visible")
        if hid:
            exporter.add_shape(hid, layer="hidden")
        exporter.write(svg_path_str)

        if stl_path_str is not None:
            bd.export_stl(compound, stl_path_str)

        result_queue.put({"ok": True})
    except BluecadError as exc:
        result_queue.put({"ok": False, "error": exc.as_report_error()})
    except Exception as exc:
        result_queue.put({"ok": False, "error": {"code": "KERNEL_ERROR", "detail": {"message": str(exc), "type": type(exc).__name__}}})
