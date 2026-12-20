#!/usr/bin/env python3
"""Compare mission turns by the context connectors they ran with (spec 487).

Reads the supervisor journals (`attempts.jsonl` under the control root and each mission directory), joins each
`settle` event to its `launch` by nonce, and groups by agent and connector set. Missing observations stay missing:
a turn without a token reading is counted as missing, never as zero. A group with fewer than MIN_TASKS distinct
tasks is printed as `insufficient`, never as a saving. Task-level rework is the share of a group's (mission, task)
keys that needed more than one settled turn. Workers launched inside a turn run without connectors (the shims give
them only to the relay's own call) and are excluded."""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

MIN_TASKS = 10
DEFAULT_CONTROL = Path.home() / "jarvis-control" / "work" / "continuity"


def journals(root: Path) -> list[Path]:
    return sorted(p for p in [root / "attempts.jsonl", *root.glob("missions/*/attempts.jsonl")] if p.is_file())


def read_events(path: Path) -> Iterable[dict[str, Any]]:
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict):
                yield event


def collect(root: Path, since: str | None = None) -> dict[tuple[str, tuple[str, ...]], dict[str, Any]]:
    groups: dict[tuple[str, tuple[str, ...]], dict[str, Any]] = {}
    for path in journals(root):
        launches: dict[str, dict[str, Any]] = {}
        mission = path.parent.name if path.parent.parent.name == "missions" else ""
        for event in read_events(path):
            nonce = event.get("nonce")
            if event.get("event") == "launch" and isinstance(nonce, str):
                launches[nonce] = event
            if event.get("event") != "settle" or event.get("session") is None:
                continue
            if since and str(event.get("at", "")) < since:
                continue
            launch = launches.get(nonce, {}) if isinstance(nonce, str) else {}
            raw = event.get("connectors")
            if raw is None:
                raw = launch.get("connectors", [])
            connectors = tuple(sorted(str(c) for c in raw)) if isinstance(raw, list) else ()
            group = groups.setdefault((str(event.get("agent", "?")), connectors),
                                      {"turns": 0, "tokens": [], "tokens_missing": 0, "success": 0, "tasks": {}})
            group["turns"] += 1
            tokens = event.get("coordinator_tokens")
            if isinstance(tokens, int) and not isinstance(tokens, bool):
                group["tokens"].append(tokens)
            else:
                group["tokens_missing"] += 1
            if event.get("outcome") == "success":
                group["success"] += 1
            if "task" in launch:
                key = (mission, launch["task"])
                group["tasks"][key] = group["tasks"].get(key, 0) + 1
    return groups


def render(groups: dict[tuple[str, tuple[str, ...]], dict[str, Any]]) -> str:
    lines = ["agent\tconnectors\tturns\ttasks\tmedian_tokens\tmean_tokens\ttokens_n\ttokens_missing\tsuccess_share\trework_share\tverdict"]
    for (agent, connectors), g in sorted(groups.items()):
        tokens = g["tokens"]
        median = f"{statistics.median(tokens):.0f}" if tokens else "-"
        mean = f"{statistics.fmean(tokens):.0f}" if tokens else "-"
        share = f"{g['success'] / g['turns']:.2f}" if g["turns"] else "-"
        rework = f"{sum(n > 1 for n in g['tasks'].values()) / len(g['tasks']):.2f}" if g["tasks"] else "-"
        verdict = "comparable" if len(g["tasks"]) >= MIN_TASKS else "insufficient"
        lines.append("\t".join([agent, ",".join(connectors) or "none", str(g["turns"]), str(len(g["tasks"])), median,
                                mean, str(len(tokens)), str(g["tokens_missing"]), share, rework, verdict]))
    lines.append("quota per accepted task and failed-review share: not observable from the journal (no per-task "
                 "quota reading or review outcome); compare them by task in the ledger before adopting a connector.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--since", help="ISO date; only turns settled at or after it")
    parser.add_argument("--root", type=Path,
                        default=Path(os.environ.get("RELAY_CONTINUITY_DIR") or DEFAULT_CONTROL))
    args = parser.parse_args(argv)
    print(render(collect(args.root, args.since)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
