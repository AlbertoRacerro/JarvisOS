#!/usr/bin/env python3
"""Estimate first-step prompt parts and report saved per-task input-token means."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[3]
_BACKEND_ROOT = _REPO_ROOT / "backend"
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from app.modules.agents.hermes.broker_mcp import _TOOLS  # noqa: E402
from app.modules.agents.hermes.roles import get_role_instructions  # noqa: E402
from app.modules.agents.hermes.supervisor import (  # noqa: E402
    RELAY_TOOL_PROTOCOL,
    compact_tool_schemas,
    scope_frame_knowledge_views,
)
from app.modules.agents.hermes.worker_shim import COMPACT_METHODOLOGY  # noqa: E402
from app.modules.ai.thread_service import _turn_tools  # noqa: E402

_CHARS_PER_TOKEN = 3.5


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _prompt_parts(task: dict[str, Any], role_id: str | None) -> dict[str, float]:
    prompt = task.get("prompt")
    if not isinstance(prompt, str):
        raise TypeError(f"Task {task.get('id', '<unknown>')} has no text prompt")

    surface = task.get("surface", "none")
    if not isinstance(surface, str):
        raise TypeError(f"Task {task.get('id', '<unknown>')} has an invalid surface")
    allowed_tools = _turn_tools(surface, prompt)
    selected_tools = [
        {
            "type": "function",
            "function": {
                "name": "mcp__jarvis__" + tool["name"],
                "description": tool["description"],
                "parameters": tool["inputSchema"],
            },
        }
        for tool in _TOOLS
        if "mcp__jarvis__" + tool["name"] in allowed_tools
    ]
    if len(selected_tools) != len(allowed_tools):
        raise ValueError(f"Could not reconstruct every first-step tool for task {task.get('id')}")

    frame = scope_frame_knowledge_views(
        {"tools": selected_tools, "allowed_tools": allowed_tools},
        question=prompt,
    )
    schemas = compact_tool_schemas(frame["tools"])
    system_text = get_role_instructions(role_id) + "\n\n" + COMPACT_METHODOLOGY
    schema_text = json.dumps(schemas, separators=(",", ":"))
    first_step_prompt = json.dumps(
        {
            "messages": [
                {"role": "system", "content": system_text},
                {"role": "user", "content": prompt},
            ],
            "tools": schemas,
        },
        separators=(",", ":"),
    ) + RELAY_TOOL_PROTOCOL
    framing_chars = len(first_step_prompt) - len(system_text) - len(schema_text) - len(prompt)
    return {
        "instructions": len(system_text) / _CHARS_PER_TOKEN,
        "schemas": len(schema_text) / _CHARS_PER_TOKEN,
        "prompt": (len(prompt) + framing_chars) / _CHARS_PER_TOKEN,
    }


def _later_input_tokens(rep: dict[str, Any], total: float, first: float) -> float:
    metrics = rep.get("step_metrics")
    if isinstance(metrics, dict):
        reported = metrics.get("input_tokens_reread")
        if _number(reported):
            return float(reported)
        steps = metrics.get("steps")
        if isinstance(steps, list):
            if len(steps) == 1:
                return 0.0
            if len(steps) > 1 and all(
                isinstance(step, dict) and _number(step.get("input_tokens"))
                for step in steps[1:]
            ):
                return float(sum(step["input_tokens"] for step in steps[1:]))
    return total - first


def analyze(results: dict[str, Any], task_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Return one measured breakdown per task, with estimates kept distinct from saved metrics."""
    if not isinstance(task_data, dict):
        raise TypeError("Task file must be a JSON object")
    task_source = task_data.get("tasks")
    if not isinstance(task_source, list):
        raise TypeError("Task file must contain a tasks array")
    source_by_id = {
        task["id"]: task for task in task_source
        if isinstance(task, dict) and isinstance(task.get("id"), str)
    }
    saved_tasks = results.get("tasks")
    if not isinstance(saved_tasks, dict):
        raise TypeError("Results file must contain a tasks object")

    rows = []
    for task_id, saved in saved_tasks.items():
        task = source_by_id.get(task_id)
        if task is None:
            raise ValueError(f"Task {task_id} is missing from the task source")
        repetitions = saved.get("repetitions", []) if isinstance(saved, dict) else []
        if not isinstance(repetitions, list):
            raise TypeError(f"Repetitions for task {task_id} must be an array")
        measured = []
        for rep in repetitions:
            if not isinstance(rep, dict):
                continue
            first = rep.get("first_actual_input_tokens")
            total = rep.get("input_tokens")
            if not (_number(first) and _number(total)):
                continue
            parts = _prompt_parts(task, rep.get("role_id"))
            measured.append({
                **parts,
                "first": float(first),
                "total": float(total),
                "later": _later_input_tokens(rep, float(total), float(first)),
            })

        if not measured:
            rows.append({"task_id": task_id, "repetitions": 0, "available": len(repetitions)})
            continue
        count = len(measured)

        prompt_categories = sum(_mean(measured, key) for key in ("instructions", "schemas", "prompt"))
        rows.append({
            "task_id": task_id,
            "repetitions": count,
            "available": len(repetitions),
            "total": _mean(measured, "total"),
            "instructions": _mean(measured, "instructions"),
            "schemas": _mean(measured, "schemas"),
            "prompt": _mean(measured, "prompt"),
            "later": _mean(measured, "later"),
            "remainder": _mean(measured, "total") - prompt_categories - _mean(measured, "later"),
        })
    return rows


def _mean(rows: list[dict[str, float]], key: str) -> float:
    return sum(row[key] for row in rows) / len(rows)


def _load_task_data(results: dict[str, Any], requested_path: str | None) -> dict[str, Any]:
    if requested_path:
        path = Path(requested_path)
        raw = path.read_bytes()
        expected_hash = results.get("tasks_sha256")
        if expected_hash and hashlib.sha256(raw).hexdigest() != expected_hash:
            raise ValueError("Task file hash does not match results.json")
        return json.loads(raw.decode("utf-8"))

    expected_hash = results.get("tasks_sha256")
    set_id = results.get("set_id")
    matches = []
    for path in Path(__file__).parent.glob("*.json"):
        try:
            raw = path.read_bytes()
            candidate = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(candidate, dict) or candidate.get("set_id") != set_id:
            continue
        if expected_hash and hashlib.sha256(raw).hexdigest() != expected_hash:
            continue
        matches.append(candidate)
    if len(matches) != 1:
        raise ValueError("Cannot identify the matching task file; pass it with --tasks")
    return matches[0]


def render(rows: list[dict[str, Any]], *, set_id: str) -> str:
    lines = [
        f"Input-token split: set={set_id}, tasks={len(rows)}",
        "Instructions, compact tool schemas, and task prompt are first-step character counts / 3.5 estimates,",
        "using the role + COMPACT_METHODOLOGY and tool selection/schema compaction from the spec 368 guard.",
        "Task prompt plus serialized framing is estimated; injected context blocks are not saved.",
        "tool_path has no result text, so later inputs from step_metrics combine tool results, reread history,",
        "and new context; these cannot be separated in the saved results.",
        "Unallocated remainder includes hidden context and character/token estimate error; it can be negative.",
        "",
        "| Task | Reps | Mean input | Instructions* | Tool schemas* | Prompt/context* | Later inputs† | Unallocated remainder‡ |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in rows:
        if row["repetitions"] == 0:
            lines.append(f"| {row['task_id']} | 0/{row['available']} | n/a | n/a | n/a | n/a | n/a | n/a |")
            continue
        lines.append(
            f"| {row['task_id']} | {row['repetitions']}/{row['available']} | {row['total']:.1f} "
            f"| {row['instructions']:.1f} | {row['schemas']:.1f} | {row['prompt']:.1f} "
            f"| {row['later']:.1f} | {row['remainder']:.1f} |"
        )
    lines.extend((
        "",
        "* Approximate component in tokens. † Saved later-step input total; it combines tool results,",
        "reread history, and new context. ‡ Unallocated first-step remainder. Mean input includes all",
        "saved model inputs; totals need not equal estimated components because of tokenization and omissions.",
    ))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", required=True, help="Saved agent_eval results.json")
    parser.add_argument("--tasks", help="Matching source task-set JSON (auto-matched when omitted)")
    args = parser.parse_args(argv)
    results = json.loads(Path(args.results).read_text(encoding="utf-8"))
    if not isinstance(results, dict):
        raise TypeError("Results file must be a JSON object")
    task_data = _load_task_data(results, args.tasks)
    rows = analyze(results, task_data)
    print(render(rows, set_id=str(results.get("set_id", "unknown"))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
