"""Public, bounded read-only knowledge view export for the reference arm."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from scripts.benchmarks.agent_eval.new_functions_seed import WORKSPACE_ID, seed_new_functions_workspace

SNAPSHOT_NAME = "public_views.json"
# Task sets whose project cases are answered from the new_functions seed this snapshot exports.
SNAPSHOT_SETS = frozenset({"new_functions_v1", "bench_cases_v1"})
MAX_SNAPSHOT_BYTES = 2_000_000


@contextmanager
def _deterministic_uuid4() -> Iterator[None]:
    """Seed-time ids decide tie order in some views, so draw them from a fixed sequence."""
    original = uuid.uuid4
    counter = iter(range(1, 1_000_000))

    def fixed() -> uuid.UUID:
        return uuid.uuid5(uuid.NAMESPACE_URL, f"jarvisos-public-reference:{next(counter)}")

    def rebind(old: object, new: object) -> None:
        for name, module in list(sys.modules.items()):
            if name.startswith("app.") and getattr(module, "uuid4", None) is old:
                module.uuid4 = new

    rebind(original, fixed)
    uuid.uuid4 = fixed
    try:
        yield
    finally:
        uuid.uuid4 = original
        rebind(fixed, original)  # includes modules first imported while the patch was active


def _call(arguments: dict[str, Any]) -> Any:
    from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall

    now = datetime.now(UTC)
    return StructuredToolCall(
        call_id="public-snapshot", capability_id="jarvis.knowledge_read",
        grant_id="public-snapshot", correlation_id="public-snapshot",
        session_ref=AgentSessionRef(
            jarvis_thread_id="public-snapshot", hermes_session_id="public-snapshot",
            profile_id="isaac", workspace_id=WORKSPACE_ID, generation=1,
            upstream_revision="public-snapshot",
        ),
        arguments=arguments, requested_at=now, deadline_at=now + timedelta(seconds=60),
    )


def _view_arguments(seed: dict[str, Any]) -> list[dict[str, Any]]:
    ws = WORKSPACE_ID
    base = lambda view: {"view": view, "workspace_id": ws}  # noqa: E731
    return [
        base("design_versions"), {**base("memory_records"), "record_type": "decision"},
        base("kpi_preferences"), base("version_pareto"),
        {**base("version_robustness"), "query": '{"metric": "volumetric_productivity"}'},
        {**base("version_diff"), "base_version_id": "ver-v1", "target_version_id": "ver-v2"},
        {**base("version_diff"), "base_version_id": "ver-v1", "target_version_id": "ver-v3"},
        {**base("version_similarity"), "reference_version_id": "ver-v1", "candidate_version_id": "ver-v2"},
        {**base("evidence_distance"), "version_id": "ver-v1"},
        {**base("flowsheet_profiles"), "draft_id": seed["draft_id"], "job_id": seed["run_id"]},
        {**base("balance_closure"), "draft_id": seed["draft_id"], "job_id": seed["dynamic_job_id"]},
        {**base("limiting_factors"), "draft_id": seed["draft_id"], "job_id": seed["dynamic_job_id"]},
        base("site_delta"),
        {**base("parameter_elasticity"), "node_ref": "fluids.pipe_pressure_drop",
         "query": "velocity;velocity=2.0;diameter=0.05;length=10.0"},
        {**base("runtime_estimate"), "solver_kind": "runner", "target_size": 800},
        {**base("runtime_estimate"), "solver_kind": "cfd"},
        {**base("fmea_checklist"), "version_id": "ver-v1", "node_ref": "component:comp-pump-1"},
        {**base("fmea_checklist"), "version_id": "ver-v1", "node_ref": "component:comp-missing-999"},
        {**base("regulation_impact"), "version_id": "ver-v1",
         "node_ref": f"requirement:{seed['requirement_id']}"},
        {**base("engineering_heuristics"), "query": "pressure drop"},
        base("economics_summary"),
        {**base("change_impact"), "node_ref": f"parameter:{seed['parameter_ids']['feed_rate']}"},
        {**base("change_impact"), "node_ref": "parameter:param-missing-999"},
        {**base("upstream_levers"), "node_ref": f"decision:{seed['decision_ids']['flow']}"},
    ]


_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_SHORT_ID = re.compile(r"\b[0-9a-f]{8}\b")
_RUNTIME_TIMESTAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d+\+00:00")
_SEED_FIXED_ID = "00000000-0000-4000-8000-"  # ids the seed fixes; task prompts name them, so they stay as is


def _canonicalize(value: Any, aliases: dict[str, str]) -> Any:
    """Replace seed-time UUIDs and clock stamps so equal seeds give equal bytes."""
    if isinstance(value, dict):
        return {key: _canonicalize(item, aliases) for key, item in value.items()}
    if isinstance(value, list):
        return [_canonicalize(item, aliases) for item in value]
    if isinstance(value, str):
        if _RUNTIME_TIMESTAMP.fullmatch(value):
            return "seed-time"
        value = _UUID.sub(lambda m: m.group(0) if m.group(0).startswith(_SEED_FIXED_ID)
                          else aliases.setdefault(m.group(0), f"id-{len(aliases) + 1:03d}"), value)
        prefixes = {full[:8]: alias for full, alias in aliases.items()}
        return _SHORT_ID.sub(lambda m: prefixes.get(m.group(0), m.group(0)), value)
    return value


def _canonical_views(views: list[dict[str, Any]]) -> list[dict[str, Any]]:
    aliases: dict[str, str] = {}
    _canonicalize(views, aliases)  # first pass fixes alias order so short ids resolve everywhere
    return _canonicalize(views, aliases)


def _reject_paths(value: Any, location: str = "snapshot") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if re.search(r"(?:^|_)(?:root|secret|token|password|credential)(?:$|_)", key, re.I) or key in {"stored_path", "script_path", "artifact_path"}:
                raise ValueError(f"Snapshot contains forbidden field at {location}.{key}")
            _reject_paths(item, f"{location}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _reject_paths(item, f"{location}[{index}]")
    elif isinstance(value, str) and (value.startswith(("/", "~", "file:")) or "../" in value):
        raise ValueError(f"Snapshot contains a host path at {location}")


def build_snapshot(directory: Path, tasks_sha256: str) -> str:
    """Seed a fresh private root and export only selected public dispatcher outputs."""
    from app.modules.agents.hermes.knowledge_read_tool import dispatch_knowledge_read_tool

    if directory.is_symlink() or not directory.is_dir() or any(directory.iterdir()):
        raise ValueError("Snapshot directory must be a clean real directory")
    seed_root = directory.parent / (directory.name + "-seed")
    if seed_root.exists() or seed_root.is_symlink():
        raise ValueError("Seed root already exists")
    with _deterministic_uuid4():
        seed = seed_new_functions_workspace(seed_root)
    from app.core.config import get_settings

    previous = os.environ.get("JARVISOS_DATA_ROOT")
    try:
        os.environ["JARVISOS_DATA_ROOT"] = str(seed_root)
        get_settings.cache_clear()
        views = []
        for args in _view_arguments(seed):
            result, error = dispatch_knowledge_read_tool(_call(args), WORKSPACE_ID, "tool_error")
            if result is None and error not in {"not_found", "node_not_found", "insufficient_data"}:
                raise ValueError(f"Public view {args['view']} failed: {error}")
            if args["view"] == "runtime_estimate" and isinstance(result, dict):
                result.pop("formatted", None)
            views.append({"arguments": args, "result": result, "error": error if result is None else None})
        payload = {"schema": "public-knowledge-views-v1", "source_tasks_sha256": tasks_sha256,
                   "seed_id": "new_functions_v1:bench-loop-v1", "view_names": sorted({v["arguments"]["view"] for v in views}),
                   "views": _canonical_views(views)}
        _reject_paths(payload)
        encoded = (json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode()
        if len(encoded) > MAX_SNAPSHOT_BYTES:
            raise ValueError("Public snapshot exceeds size limit")
        (directory / SNAPSHOT_NAME).write_bytes(encoded)
        return hashlib.sha256(encoded).hexdigest()
    finally:
        if previous is None:
            os.environ.pop("JARVISOS_DATA_ROOT", None)
        else:
            os.environ["JARVISOS_DATA_ROOT"] = previous
        get_settings.cache_clear()


def verify_snapshot(directory: Path, expected_sha256: str) -> None:
    if directory.is_symlink() or {p.name for p in directory.iterdir()} != {SNAPSHOT_NAME}:
        raise ValueError("Snapshot directory contains untracked entries")
    path = directory / SNAPSHOT_NAME
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("Snapshot file must be a regular unlinked file")
    if path.stat().st_size > MAX_SNAPSHOT_BYTES or hashlib.sha256(path.read_bytes()).hexdigest() != expected_sha256:
        raise ValueError("Snapshot hash or size differs")
