#!/usr/bin/env python3
"""Generate docs/MODULES.md from the module.toml files (deterministic; CI fails if the committed file differs).

Every module directory under backend/app/modules, plus backend/app/core and the other areas below, carries a
module.toml with: purpose (1-2 lines), status (live | in-development | backlog-candidate), entrypoints (list of
route prefixes or files) and owner. A module directory without one is an error, so the map cannot silently rot.

Backend modules have no entrypoints field: their routes, AI tools and files come from the code (Spec 480, the
capability map). A route or module file that neither the frontend nor an AI tool reaches must be declared in the
module's `[backend_only]` table (key: file path relative to the module, or "METHOD /path"; value: the reason).

    python scripts/gen_modules.py            # rewrite docs/MODULES.md
    python scripts/gen_modules.py --check    # exit 1 if docs/MODULES.md is stale or the capability map fails
    python scripts/gen_modules.py --json     # routes, AI tools and files with state and import chain
"""

from __future__ import annotations

import ast
import json
import logging
import os
import re
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "MODULES.md"
ALPHA_GAPS_PATH = ROOT / "docs" / "alpha_capability_gaps.toml"
STATUSES = ("live", "in-development", "backlog-candidate")
PUBLIC_CASE_VALUES = ("validated", "partial", "unvalidated", "n/a")
ALPHA_TARGET_VALUES = ("meets", "partial", "built_badly", "missing", "n/a")
REQUIRED = ("purpose", "status", "entrypoints", "owner")
# Spec 523: canonical capability slots from docs/strategy/RADAR.md::Slots and batteries.
RADAR_SLOTS: tuple[tuple[str, str], ...] = (
    ("scientific-reasoning", "Scientific reasoning"),
    ("tool-use", "Tool use"),
    ("research-office", "Research/office"),
    ("search-memory", "Search/memory"),
    ("calculation-engines", "Calculation engines"),
    ("inference-structured-output", "Inference/structured output"),
    ("machines", "Machines"),
    ("coordinator-workers", "Coordinator/workers"),
)
RADAR_SLOT_LABELS = dict(RADAR_SLOTS)
# Read-only slot hints for reserved manifests that cannot be edited until ownership is released.
RESERVED_SLOT_HINTS: dict[str, str] = {
    "backend/app/modules/ai": "scientific-reasoning",
    "backend/app/modules/engineering_library": "research-office",
}
ORIGIN_REQUIRED = (
    "slot",
    "implementation",
    "version",
    "licence",
    "tier",
    "admitted",
    "active_implementation",
    "qualification_evidence",
    "outcome_evidence",
)
EXTERNAL_PROVENANCE_VALUES = ("verified", "unverified", "none", "unknown")
RADAR_OUTCOME_VALUES = ("TRIAL", "BORROW", "WATCH", "DROP", "pending")
UNVERIFIED_MARKERS = frozenset({"", "missing", "unknown", "pending", "unverified", "n/a", "none"})
EXCLUDED_BINARIES = frozenset({"git", "python", "python3", "sh", "bash", "env", "ionice", "bwrap"})
# Backend modules get their routes and AI tools from the code (Spec 480), not from a hand-written entrypoints list.
GENERATED_ENTRYPOINTS = "backend/app/modules/"
# Directories whose every child directory must declare a module.toml.
REQUIRED_PARENTS = ("backend/app/modules",)
CODE_SUFFIXES = {".py", ".ts", ".tsx", ".js", ".mjs", ".css", ".sh", ".ps1"}
SKIPPED_DIRS = {"__pycache__", "node_modules", ".venv", "dist", ".git", ".pytest_cache", ".mypy_cache", ".ruff_cache"}


def _is_skipped(path: Path) -> bool:
    return path.name in SKIPPED_DIRS or path.name.startswith(".")


def find_manifests(root: Path = ROOT) -> list[Path]:
    found: list[Path] = []
    stack = [root]
    while stack:
        directory = stack.pop()
        for child in directory.iterdir():
            if child.is_dir() and not _is_skipped(child):
                stack.append(child)
            elif child.name == "module.toml" and child.is_file():
                found.append(child)
    return sorted(found)


def load_manifest(path: Path, root: Path = ROOT) -> dict:
    rel = path.parent.relative_to(root).as_posix() or "."
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    generated = rel.startswith(GENERATED_ENTRYPOINTS)
    missing = [key for key in REQUIRED if key not in data and not (generated and key == "entrypoints")]
    if missing:
        raise ValueError(f"{rel}/module.toml: missing {', '.join(missing)}")
    if generated and "entrypoints" in data:
        raise ValueError(f"{rel}/module.toml: entrypoints are generated from the code; remove the field")
    if data["status"] not in STATUSES:
        raise ValueError(f"{rel}/module.toml: status must be one of {', '.join(STATUSES)}")
    if not generated and (not isinstance(data["entrypoints"], list)
                          or not all(isinstance(item, str) for item in data["entrypoints"])):
        raise ValueError(f"{rel}/module.toml: entrypoints must be a list of strings")
    if not str(data["purpose"]).strip():
        raise ValueError(f"{rel}/module.toml: purpose is empty")
    if generated:
        audit = data.get("audit")
        if not isinstance(audit, dict):
            raise ValueError(f"{rel}/module.toml: missing [audit] table")
        public_case = audit.get("public_case")
        alpha_target = audit.get("alpha_target")
        note = audit.get("note", "")
        if public_case not in PUBLIC_CASE_VALUES:
            raise ValueError(
                f"{rel}/module.toml: audit.public_case must be one of {', '.join(PUBLIC_CASE_VALUES)}"
            )
        if alpha_target not in ALPHA_TARGET_VALUES:
            raise ValueError(
                f"{rel}/module.toml: audit.alpha_target must be one of {', '.join(ALPHA_TARGET_VALUES)}"
            )
        if not isinstance(note, str):
            raise ValueError(f"{rel}/module.toml: audit.note must be a string")
        if (public_case in {"partial", "unvalidated"} or alpha_target not in {"meets", "n/a"}) and not note.strip():
            raise ValueError(
                f"{rel}/module.toml: audit.note is required when public_case={public_case!r} "
                f"or alpha_target={alpha_target!r}"
            )
    if "origin" in data:
        validate_origin(data["origin"], rel)
    return {**data, "path": rel}


def validate_origin(origin: Any, rel: str) -> dict[str, Any]:
    """Validate the [origin] table of a module.toml manifest (Spec 523)."""
    if not isinstance(origin, dict):
        raise ValueError(f"{rel}/module.toml: [origin] must be a table")
    missing = [key for key in ORIGIN_REQUIRED if key not in origin]
    if missing:
        raise ValueError(f"{rel}/module.toml: [origin] missing {', '.join(missing)}")
    for key in ("slot", "implementation", "version", "licence", "qualification_evidence", "outcome_evidence"):
        val = origin[key]
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"{rel}/module.toml: origin.{key} must be a non-empty string")
    tier_val = origin["tier"]
    if isinstance(tier_val, bool) or not isinstance(tier_val, int) or tier_val not in (0, 1, 2):
        raise ValueError(f"{rel}/module.toml: origin.tier must be 0, 1, or 2")
    if not isinstance(origin["admitted"], bool):
        raise ValueError(f"{rel}/module.toml: origin.admitted must be a boolean")
    active = origin["active_implementation"]
    if not isinstance(active, str):
        raise ValueError(f"{rel}/module.toml: origin.active_implementation must be a string")
    ext_prov = origin.get("external_provenance", "none")
    if ext_prov not in EXTERNAL_PROVENANCE_VALUES:
        raise ValueError(
            f"{rel}/module.toml: origin.external_provenance must be one of {', '.join(EXTERNAL_PROVENANCE_VALUES)}"
        )
    local_mods = origin.get("local_modifications", False)
    if not isinstance(local_mods, bool):
        raise ValueError(f"{rel}/module.toml: origin.local_modifications must be a boolean")
    for list_key in ("supported_programs", "program_sources"):
        items = origin.get(list_key)
        if items is not None and (
            not isinstance(items, list) or not all(isinstance(i, str) and i.strip() for i in items)
        ):
            raise ValueError(f"{rel}/module.toml: origin.{list_key} must be a list of non-empty strings")
    candidates = origin.get("candidates", [])
    if not isinstance(candidates, list):
        raise ValueError(f"{rel}/module.toml: origin.candidates must be a list of tables")
    seen_cids: set[str] = set()
    admitted_ids: set[str] = set()
    for idx, cand in enumerate(candidates):
        if not isinstance(cand, dict):
            raise ValueError(f"{rel}/module.toml: origin.candidates[{idx}] must be a table")
        for key in ("id", "implementation", "source", "version", "licence"):
            val = cand.get(key)
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f"{rel}/module.toml: origin.candidates[{idx}].{key} must be a non-empty string")
        cid = cand["id"].strip()
        if cid in seen_cids:
            raise ValueError(f"{rel}/module.toml: duplicate candidate id {cid!r}")
        seen_cids.add(cid)
        c_tier = cand.get("tier")
        if isinstance(c_tier, bool) or not isinstance(c_tier, int) or c_tier not in (0, 1, 2):
            raise ValueError(f"{rel}/module.toml: origin.candidates[{idx}].tier must be 0, 1, or 2")
        c_admitted = cand.get("admitted", False)
        if not isinstance(c_admitted, bool):
            raise ValueError(f"{rel}/module.toml: origin.candidates[{idx}].admitted must be a boolean")
        if c_admitted:
            admitted_ids.add(cid)
        outcome = cand.get("radar_outcome", "pending")
        if outcome not in RADAR_OUTCOME_VALUES:
            raise ValueError(
                f"{rel}/module.toml: origin.candidates[{idx}].radar_outcome must be one of "
                f"{', '.join(RADAR_OUTCOME_VALUES)}"
            )
    if active and candidates and active in seen_cids and active not in admitted_ids:
        raise ValueError(
            f"{rel}/module.toml: origin.active_implementation {active!r} is not admitted (tier never grants admission)"
        )
    if active and not origin["admitted"] and (not candidates or active == origin["implementation"]):
        raise ValueError(
            f"{rel}/module.toml: origin.active_implementation {active!r} cannot be active when admitted=false"
        )
    return origin


def _detect_local_modifications(entry_dir: Path, declared: bool) -> bool:
    if declared:
        return True
    if not entry_dir.is_dir():
        return False
    for child in entry_dir.iterdir():
        if child.is_file() and child.suffix in {".patch", ".diff"}:
            return True
    return False


def _evidence_ref_exists(ref: str, root: Path) -> bool:
    cleaned = ref.strip().split("#", 1)[0].split("::", 1)[0]
    if not cleaned or cleaned.lower() in UNVERIFIED_MARKERS:
        return False
    if cleaned.startswith(("https://", "http://")):
        return True
    if "/" in cleaned or cleaned.endswith((".md", ".py", ".json", ".toml")):
        return (root / cleaned).exists()
    return True


def _extract_subprocess_binaries(path: Path) -> list[str]:
    """Extract literal binaries / shutil.which targets / *_BIN env names from a Python file via AST."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
    except (OSError, SyntaxError):
        return []
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn_name = ""
            if isinstance(node.func, ast.Attribute):
                fn_name = node.func.attr
            elif isinstance(node.func, ast.Name):
                fn_name = node.func.id
            if fn_name in {"which", "_host_which", "host_which"} and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    token = arg.value.strip()
                    if token and token not in EXCLUDED_BINARIES and re.fullmatch(r"[A-Za-z0-9._-]+", token):
                        found.add(f"binary:{token}")
            elif fn_name in {"run", "Popen"} and node.args:
                arg = node.args[0]
                if isinstance(arg, (ast.List, ast.Tuple)) and arg.elts:
                    head = arg.elts[0]
                    if isinstance(head, ast.Constant) and isinstance(head.value, str):
                        token = Path(head.value).name
                        if token and token not in EXCLUDED_BINARIES and re.fullmatch(r"[A-Za-z0-9._-]+", token):
                            found.add(f"binary:{token}")
            elif fn_name == "get" and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.endswith("_BIN"):
                    stem = arg.value.removeprefix("JARVISOS_").removesuffix("_BIN").lower().replace("_", "-")
                    if stem and stem not in EXCLUDED_BINARIES:
                        found.add(f"binary:{stem}")
    return sorted(found)


def _extract_adapter_classes(path: Path) -> list[str]:
    """Discover provider/engine adapter classes defined in a Python file via AST."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
    except (OSError, SyntaxError):
        return []
    return sorted(
        node.name
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name.endswith(("Adapter", "Provider"))
    )


def _trace_worker_routing_programs(root: Path) -> list[dict[str, Any]]:
    """Follow worker_routing.py::bare_command branches and referenced wrapper scripts to real targets."""
    router = root / "scripts" / "worker_routing.py"
    if not router.is_file():
        return []
    try:
        tree = ast.parse(router.read_text(encoding="utf-8", errors="replace"), filename=str(router))
    except (OSError, SyntaxError):
        return []
    bare = next(
        (n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "bare_command"),
        None,
    )
    if bare is None:
        return []

    programs: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()

    def add_prog(program: str, kind: str, wrapper_chain: list[str], preflight: list[str] | None = None) -> None:
        key = (program, "->".join(wrapper_chain))
        if key in seen_keys:
            return
        seen_keys.add(key)
        programs.append({
            "program": program,
            "kind": kind,
            "slot": "coordinator-workers",
            "source_file": "scripts/worker_routing.py",
            "wrapper_chain": wrapper_chain,
            "preflight": sorted(set(preflight or [])),
            "via_worker_routing": True,
        })

    # Inspect FREE_LISTS constant if declared.
    free_lists: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == "FREE_LISTS" for t in node.targets):
                if isinstance(node.value, (ast.Tuple, ast.List)):
                    free_lists = [
                        e.value for e in node.value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)
                    ]

    # Collect each `if model.kind == "..."` branch plus the fallback return.
    branches: list[tuple[str, list[ast.AST]]] = []
    for stmt in bare.body:
        if isinstance(stmt, ast.If):
            test = stmt.test
            if (
                isinstance(test, ast.Compare)
                and len(test.ops) == 1
                and isinstance(test.ops[0], ast.Eq)
                and isinstance(test.left, ast.Attribute)
                and test.left.attr == "kind"
                and isinstance(test.comparators[0], ast.Constant)
                and isinstance(test.comparators[0].value, str)
            ):
                branches.append((test.comparators[0].value, list(stmt.body)))
        elif isinstance(stmt, (ast.Assign, ast.Return)):
            branches.append(("default", [stmt]))

    for _branch_label, nodes in branches:
        literals: list[str] = []
        for n in nodes:
            for sub in ast.walk(n):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    literals.append(sub.value)
        joined = " ".join(literals)
        wrappers = sorted(set(re.findall(r"(?:scripts/)?([a-z0-9_]+_worker\.py)", joined)))
        preflights = sorted(
            f"script:{m}" for m in set(re.findall(r"scripts/([a-z0-9_]+\.py)", joined)) if not m.endswith("_worker.py")
        )
        if wrappers:
            for wrapper in wrappers:
                wrapper_rel = f"scripts/{wrapper}"
                wrapper_path = root / wrapper_rel
                chain = ["scripts/worker_routing.py:bare_command", wrapper_rel]
                bins = _extract_subprocess_binaries(wrapper_path) if wrapper_path.is_file() else []
                wrapper_preflights = list(preflights)
                if wrapper == "copilot_worker.py" and "binary:gh" in bins:
                    wrapper_preflights.append("binary:gh")
                    bins = [b for b in bins if b != "binary:gh"]
                if wrapper == "local_worker.py":
                    add_prog(
                        "loopback-openai-compat-engine",
                        "engine",
                        [*chain, "engine:loopback-openai-compat"],
                        wrapper_preflights,
                    )
                for b in bins:
                    add_prog(b, "binary", [*chain, b], wrapper_preflights)
                if wrapper == "opencode_worker.py":
                    for fl in free_lists:
                        add_prog(
                            f"provider:{fl}",
                            "provider_adapter",
                            [*chain, f"provider:{fl}"],
                            wrapper_preflights,
                        )
        else:
            # Direct binary invocation (no *_worker.py wrapper).
            direct_bins: set[str] = set()
            for n in nodes:
                for sub in ast.walk(n):
                    if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and sub.func.attr == "which":
                        if sub.args and isinstance(sub.args[0], ast.Constant) and isinstance(sub.args[0].value, str):
                            direct_bins.add(f"binary:{sub.args[0].value}")
            if not direct_bins:
                for candidate in ("codex", "claude"):
                    if re.search(rf"\b{candidate}\b", joined):
                        direct_bins.add(f"binary:{candidate}")
            for b in sorted(direct_bins):
                add_prog(b, "binary", ["scripts/worker_routing.py:bare_command", b], preflights)

    return programs


def derive_supported_programs(root: Path = ROOT, manifests: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Derive actual supported execution programs across ALL slots by following wrappers to real targets.

    Deterministic and offline; inspects both scripts/worker_routing.py and execution layers outside it
    (no hardcoded six-kind list).
    """
    programs: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    def add(item: dict[str, Any]) -> None:
        key = (item["slot"], item["program"], "->".join(item["wrapper_chain"]))
        if key not in seen:
            seen.add(key)
            programs.append(item)

    # 1. Inside scripts/worker_routing.py (following wrappers to binaries/engines/providers).
    for item in _trace_worker_routing_programs(root):
        add(item)

    # 2. Outside worker_routing.py: relay_continuity_adapters.py (read-only AST inspection).
    rca = root / "scripts" / "relay_continuity_adapters.py"
    if rca.is_file():
        rca_text = rca.read_text(encoding="utf-8", errors="replace")
        rca_bins = _extract_subprocess_binaries(rca)
        if "agent-relay" in rca_text and "binary:agent-relay" not in rca_bins:
            rca_bins.append("binary:agent-relay")
        if "CLAUDE_COORDINATOR_MODEL" in rca_text and "binary:claude" not in rca_bins:
            rca_bins.append("binary:claude")
        for b in sorted(set(rca_bins)):
            add({
                "program": b,
                "kind": "binary",
                "slot": "coordinator-workers",
                "source_file": "scripts/relay_continuity_adapters.py",
                "wrapper_chain": ["scripts/relay_continuity_adapters.py:RelayAdapter.start", b],
                "preflight": (
                    ["scripts/relay_argon.py"] if b == "binary:agy" else []
                ),
                "via_worker_routing": False,
            })

    # 3. Outside worker_routing.py: backend/app/modules/ai/providers/*.py (read-only AST inspection).
    providers_dir = root / "backend" / "app" / "modules" / "ai" / "providers"
    if providers_dir.is_dir():
        for py in sorted(providers_dir.glob("*.py")):
            rel = py.relative_to(root).as_posix()
            for cls in _extract_adapter_classes(py):
                add({
                    "program": f"adapter:{cls}",
                    "kind": "provider_adapter",
                    "slot": "scientific-reasoning",
                    "source_file": rel,
                    "wrapper_chain": ["backend/app/modules/ai/execution.py:run_ai_task", rel, f"adapter:{cls}"],
                    "preflight": [],
                    "via_worker_routing": False,
                })

    # 4. Outside worker_routing.py: relay_gateway, local_ai, voice, runner, studio_runtime, freecad_fem,
    #    plus any extra program_sources declared in manifests.
    default_sources: list[tuple[str, str]] = [
        ("backend/app/modules/relay_gateway/service.py", "coordinator-workers"),
        ("backend/app/modules/local_ai/runtime/llama_cpp.py", "inference-structured-output"),
        ("backend/app/modules/local_ai/runtime/lifecycle.py", "inference-structured-output"),
        ("backend/app/modules/local_ai/ollama_generate.py", "inference-structured-output"),
        ("backend/app/modules/voice/service.py", "inference-structured-output"),
        ("backend/app/modules/runner/local_python.py", "machines"),
        ("backend/app/modules/studio_runtime/runtime.py", "machines"),
        ("backend/app/modules/bluecad/freecad_fem/service.py", "calculation-engines"),
    ]
    declared_sources: list[tuple[str, str]] = []
    if manifests:
        for entry in manifests:
            origin = entry.get("origin")
            if isinstance(origin, dict):
                slot = str(origin.get("slot") or "platform")
                for src in origin.get("program_sources") or []:
                    if src not in {"scripts/worker_routing.py", "scripts/relay_continuity_adapters.py"}:
                        declared_sources.append((src, slot))
    seen_sources: set[tuple[str, str]] = set()
    for rel, slot in [*default_sources, *declared_sources]:
        if (rel, slot) in seen_sources:
            continue
        seen_sources.add((rel, slot))
        path = root / rel
        if not path.is_file():
            continue
        for b in _extract_subprocess_binaries(path):
            add({
                "program": b,
                "kind": "binary",
                "slot": slot,
                "source_file": rel,
                "wrapper_chain": [rel, b],
                "preflight": [],
                "via_worker_routing": False,
            })
        if rel.endswith("ollama_generate.py"):
            add({
                "program": "engine:ollama",
                "kind": "engine",
                "slot": slot,
                "source_file": rel,
                "wrapper_chain": [rel, "engine:ollama"],
                "preflight": [],
                "via_worker_routing": False,
            })
        if rel.endswith("llama_cpp.py"):
            add({
                "program": "engine:llama.cpp",
                "kind": "engine",
                "slot": slot,
                "source_file": rel,
                "wrapper_chain": [rel, "engine:llama.cpp"],
                "preflight": [],
                "via_worker_routing": False,
            })
        if rel.endswith("studio_runtime/runtime.py"):
            add({
                "program": "engine:bubblewrap-python",
                "kind": "python_runner",
                "slot": slot,
                "source_file": rel,
                "wrapper_chain": [rel, "engine:bubblewrap-python"],
                "preflight": [],
                "via_worker_routing": False,
            })
        if rel.endswith("runner/local_python.py"):
            add({
                "program": "engine:local-python-runner",
                "kind": "python_runner",
                "slot": slot,
                "source_file": rel,
                "wrapper_chain": [rel, "engine:local-python-runner"],
                "preflight": [],
                "via_worker_routing": False,
            })

    return sorted(programs, key=lambda p: (p["slot"], p["via_worker_routing"], p["program"], p["source_file"]))


def evaluate_origin_entries(
    manifests: list[dict[str, Any]],
    root: Path = ROOT,
    derived_programs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build the deterministic repo-plane origin projection with evidence-backed effective tiers."""
    programs = derive_supported_programs(root, manifests) if derived_programs is None else derived_programs
    by_slot: dict[str, list[dict[str, Any]]] = {}
    for p in programs:
        by_slot.setdefault(p["slot"], []).append(p)

    entries: list[dict[str, Any]] = []
    radar_coverage: dict[str, list[str]] = {slot_id: [] for slot_id, _ in RADAR_SLOTS}
    unmapped_capabilities: list[str] = []

    for entry in sorted(manifests, key=lambda e: e["path"]):
        rel = entry["path"]
        origin = entry.get("origin")
        if not isinstance(origin, dict):
            reserved_slot = RESERVED_SLOT_HINTS.get(rel)
            flags = [
                "origin_manifest:missing (reserved)" if reserved_slot else "origin_manifest:missing",
                "licence:unknown",
                "qualification_evidence:missing",
                "outcome_evidence:missing",
            ]
            slot = reserved_slot or "unmapped"
            if reserved_slot and reserved_slot in radar_coverage:
                radar_coverage[reserved_slot].append(rel)
            else:
                unmapped_capabilities.append(rel)
            entries.append({
                "path": rel,
                "status": entry["status"],
                "origin_status": "missing",
                "slot": slot,
                "implementation": "unknown",
                "version": "unknown",
                "licence": "unknown",
                "declared_tier": 0,
                "effective_tier": 0,
                "tier_downgraded": False,
                "admitted": False,
                "active_implementation": "",
                "qualification_evidence": "missing",
                "outcome_evidence": "missing",
                "external_provenance": "unknown",
                "local_modifications": False,
                "supported_programs": [p["program"] for p in by_slot.get(slot, [])],
                "evidence_flags": flags,
                "candidates": [],
                "weekly_search_eligible": True,
            })
            continue

        slot = origin["slot"].strip()
        declared_tier = int(origin["tier"])
        ext_prov = str(origin.get("external_provenance", "none"))
        local_mods = _detect_local_modifications(root / rel, bool(origin.get("local_modifications", False)))
        qual = origin["qualification_evidence"].strip()
        outcome = origin["outcome_evidence"].strip()
        licence = origin["licence"].strip()
        version = origin["version"].strip()
        flags: list[str] = []

        if licence.lower() in UNVERIFIED_MARKERS:
            flags.append(f"licence:{licence.lower() or 'missing'}")
        if version.lower() in {"", "unknown", "missing", "unverified"}:
            flags.append(f"version:{version.lower() or 'missing'}")
        if qual.lower() in UNVERIFIED_MARKERS:
            flags.append(f"qualification_evidence:{qual.lower() or 'missing'}")
        elif not _evidence_ref_exists(qual, root):
            flags.append("qualification_evidence:unverified_path")
        if outcome.lower() in UNVERIFIED_MARKERS:
            flags.append(f"outcome_evidence:{outcome.lower() or 'missing'}")
        if ext_prov in {"unverified", "unknown"}:
            flags.append(f"external_provenance:{ext_prov}")
        if local_mods:
            flags.append("local_modifications:detected")

        # Evidence-backed effective tier: downgrades unsupported claims to 0 without failing --check.
        effective_tier = 0
        if not local_mods:
            if declared_tier == 2:
                if qual.lower() not in UNVERIFIED_MARKERS and _evidence_ref_exists(qual, root):
                    effective_tier = 2
                else:
                    flags.append("effective_tier:downgraded_missing_qualification_evidence")
            elif declared_tier == 1:
                if (
                    ext_prov == "verified"
                    and version.lower() not in {"local", "unknown", "missing", "unverified", ""}
                    and licence.lower() not in UNVERIFIED_MARKERS
                ):
                    effective_tier = 1
                else:
                    flags.append("effective_tier:downgraded_unverified_external_provenance")

        if slot in radar_coverage:
            radar_coverage[slot].append(rel)

        slot_programs = sorted({
            *(origin.get("supported_programs") or []),
            *(p["program"] for p in by_slot.get(slot, [])),
        })
        entries.append({
            "path": rel,
            "status": entry["status"],
            "origin_status": "declared",
            "slot": slot,
            "implementation": origin["implementation"].strip(),
            "version": version,
            "licence": licence,
            "declared_tier": declared_tier,
            "effective_tier": effective_tier,
            "tier_downgraded": effective_tier < declared_tier,
            "admitted": bool(origin["admitted"]),
            "active_implementation": origin["active_implementation"].strip(),
            "qualification_evidence": qual,
            "outcome_evidence": outcome,
            "external_provenance": ext_prov,
            "local_modifications": local_mods,
            "supported_programs": slot_programs,
            "evidence_flags": sorted(set(flags)),
            "candidates": list(origin.get("candidates") or []),
            "weekly_search_eligible": effective_tier == 0,
        })

    unmapped_radar_slots = [slot_id for slot_id, mods in radar_coverage.items() if not mods]
    return {
        "plane": "deterministic_repo",
        "radar_slots": [
            {"slot": slot_id, "label": label, "modules": radar_coverage[slot_id], "mapped": bool(radar_coverage[slot_id])}
            for slot_id, label in RADAR_SLOTS
        ],
        "unmapped_radar_slots": unmapped_radar_slots,
        "unmapped_capabilities": sorted(unmapped_capabilities),
        "derived_supported_programs": programs,
        "entries": entries,
    }


def load_alpha_gaps(root: Path = ROOT) -> list[dict[str, str]]:
    """Load and validate docs/alpha_capability_gaps.toml (required in the real repo)."""
    path = root / "docs" / "alpha_capability_gaps.toml"
    if not path.is_file():
        if root.resolve() == ROOT.resolve():
            raise ValueError("missing docs/alpha_capability_gaps.toml")
        return []
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    raw_gaps = data.get("gap")
    if not isinstance(raw_gaps, list):
        raise ValueError("docs/alpha_capability_gaps.toml: 'gap' must be a list of [[gap]] tables")
    seen_ids: set[str] = set()
    gaps: list[dict[str, str]] = []
    for index, item in enumerate(raw_gaps):
        if not isinstance(item, dict):
            raise ValueError(f"docs/alpha_capability_gaps.toml: gap[{index}] must be a table")
        for key in ("id", "area", "summary"):
            val = item.get(key)
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f"docs/alpha_capability_gaps.toml: gap[{index}].{key} must be a non-empty string")
        if item.get("status") != "missing":
            raise ValueError(f"docs/alpha_capability_gaps.toml: gap[{index}].status must be 'missing'")
        gap_id = item["id"].strip()
        if gap_id in seen_ids:
            raise ValueError(f"docs/alpha_capability_gaps.toml: duplicate gap id {gap_id!r}")
        seen_ids.add(gap_id)
        gaps.append({
            "id": gap_id,
            "area": item["area"].strip(),
            "summary": item["summary"].strip(),
            "status": "missing",
        })
    return gaps


def count_lines(directory: Path, nested: set[Path]) -> int:
    """Physical lines of code files under directory, not counting nested directories that have their own manifest."""
    total = 0
    stack = [directory]
    while stack:
        current = stack.pop()
        for child in current.iterdir():
            if child.is_dir():
                if not _is_skipped(child) and child not in nested:
                    stack.append(child)
            elif child.suffix in CODE_SUFFIXES:
                with child.open("rb") as handle:
                    total += sum(1 for _ in handle)
    return total


def loc_label(lines: int) -> str:
    """Rounded to 100 so that ordinary edits do not make the committed table stale."""
    return "<100" if lines < 100 else str(int(round(lines, -2)))


def missing_manifests(root: Path = ROOT) -> list[str]:
    missing: list[str] = []
    for parent in REQUIRED_PARENTS:
        base = root / parent
        for child in sorted(base.iterdir()):
            if child.is_dir() and not _is_skipped(child) and not (child / "module.toml").is_file():
                missing.append(child.relative_to(root).as_posix())
    return missing


def _cell(text: str) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


# --- Capability map (Spec 480) ------------------------------------------------------------------------------------
# Which backend routes and module files have a frontend or AI-tool consumer. Coarse by design: reaching a file by import
# counts even when the imported function is never called, so `wired` can over-report; `orphan` must not.

FRONTEND_SUFFIXES = (".ts", ".tsx", ".js", ".mjs")
PENDING_REASON = "pending maintainer decision (480)"
_IDENT = r"[A-Za-z_$][\w$]*"
_HELPER_CONST = re.compile(rf"\bconst\s+({_IDENT})\s*(?::[^=;]+)?=(?!=)\s*")
_HELPER_ARROW = re.compile(rf"^(?:\([^)]*\)|{_IDENT})\s*(?::[^=]+?)?=>\s*")
_HELPER_FUNCTION = re.compile(rf"\bfunction\s+({_IDENT})\s*\([^)]*\)[^{{]*\{{\s*return\s+")


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    file: str  # repository-relative endpoint file


@dataclass
class CapabilityMap:
    routes: dict[tuple[str, str], dict[str, Any]]
    ai_tools: dict[str, list[str]]  # capability id -> every file it reaches
    files: dict[str, dict[str, Any]]
    ai_branches: dict[str, list[str]]  # capability id -> files its dispatcher branch imports directly
    tested_files: dict[str, list[str]] | None = None  # backend module path -> sorted test files
    e2e_walks: dict[str, list[str]] | None = None  # backend module path -> sorted e2e/*.mjs walks


def _template_end(text: str, start: int) -> int:
    """Index just past the template literal opening at text[start] == '`', honouring nested ${...}."""
    index, depth = start + 1, 0
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if depth == 0 and char == "`":
            return index + 1
        if char == "$" and text.startswith("${", index):
            depth += 1
            index += 2
            continue
        if depth and char == "}":
            depth -= 1
        elif depth and char == "`":
            index = _template_end(text, index)
            continue
        index += 1
    return len(text)


def _literals(text: str) -> list[str]:
    """Bodies of string and template literals, comments skipped; template bodies keep their ${...} parts."""
    found: list[str] = []
    index = 0
    while index < len(text):
        char = text[index]
        if text.startswith("//", index):
            index = text.find("\n", index)
            if index < 0:
                break
            continue
        if text.startswith("/*", index):
            end = text.find("*/", index + 2)
            index = len(text) if end < 0 else end + 2
            continue
        if char == "`":
            end = _template_end(text, index)
            found.append(text[index + 1:end - 1])
            index = end
            continue
        if char in "'\"":
            end = index + 1
            while end < len(text) and text[end] not in (char, "\n"):
                end += 2 if text[end] == "\\" else 1
            found.append(text[index + 1:end])
            index = end + 1
            continue
        index += 1
    return found


def _interpolations(literal: str) -> list[tuple[int, int, str]]:
    """(start, end, expression) of every top-level ${...} in a template body."""
    parts: list[tuple[int, int, str]] = []
    index = 0
    while True:
        start = literal.find("${", index)
        if start < 0:
            return parts
        depth, end = 1, start + 2
        while end < len(literal) and depth:
            depth += {"{": 1, "}": -1}.get(literal[end], 0)
            end += 1
        parts.append((start, end, literal[start + 2:end - 1].strip()))
        index = end


def _helpers(text: str) -> dict[str, str | None]:
    """Module-level path helpers: `const x = \\`...\\``, `const f = (a) => \\`...\\``, `function f(a) { return \\`...\\` }`.

    The value is the template body, or None for a constant that is not a path (an API host prefix such as
    `API_BASE_URL = import.meta.env...`), which a leading interpolation may then drop."""
    helpers: dict[str, str | None] = {}
    for match in _HELPER_CONST.finditer(text):
        name, rest = match.group(1), text[match.end():match.end() + 2000]
        arrow = _HELPER_ARROW.match(rest)
        body = rest[arrow.end():] if arrow else rest
        body = body.lstrip()
        if body.startswith("`"):
            value = body[1:_template_end(body, 0) - 1]
            helpers[name] = value if value.startswith(("/", "${")) else None
        elif not arrow and name.isupper() and "URL" in name:
            helpers[name] = None
    for match in _HELPER_FUNCTION.finditer(text):
        body = text[match.end():].lstrip()
        if body.startswith("`"):
            value = body[1:_template_end(body, 0) - 1]
            if value.startswith(("/", "${")):
                helpers[match.group(1)] = value
    return helpers


def _resolve(literal: str, helpers: dict[str, str | None], depth: int = 0) -> tuple[str, bool]:
    """Inline helper interpolations; returns (path template, leading interpolation resolved)."""
    if depth > 6:
        return literal, False
    out, cursor, leading_ok = [], 0, True
    for start, end, expr in _interpolations(literal):
        name = re.match(rf"^({_IDENT})\s*(\(.*\))?$", expr, re.S)
        key = name.group(1) if name else None
        out.append(literal[cursor:start])
        if key is not None and key in helpers:
            value = helpers[key]
            if value is None:
                if start != 0:
                    out.append(literal[start:end])
            else:
                inner, ok = _resolve(value, helpers, depth + 1)
                out.append(inner)
                leading_ok = leading_ok and (ok or start != 0)
        else:
            out.append(literal[start:end])
            if start == 0:
                leading_ok = False
        cursor = end
    out.append(literal[cursor:])
    return "".join(out), leading_ok


HOLE = "${}"  # an interpolation after helpers are inlined; its text is dropped so a `?` inside it cannot split


def _holes(literal: str) -> str:
    out, cursor = [], 0
    for start, end, _expr in _interpolations(literal):
        out += [literal[cursor:start], HOLE]
        cursor = end
    return "".join(out) + literal[cursor:]


def _segments(path: str) -> list[str]:
    return [part for part in path.split("?", 1)[0].split("/") if part != ""]


def _segment_matches(literal_segment: str, route_segment: str, *, anchored: bool = True) -> bool:
    if literal_segment == HOLE or (anchored and route_segment.startswith("{")):
        # A whole interpolated segment stands for one value; a static route segment is accepted too (the value may be
        # an action name), which over-reports `ui` rather than hiding a consumer.
        return True
    if HOLE in literal_segment:
        pattern = "[^/]*".join(re.escape(part) for part in literal_segment.split(HOLE))
        return re.fullmatch(pattern, route_segment) is not None
    return literal_segment == route_segment


def _path_matches(literal_segments: list[str], route_path: str, *, tail: bool) -> bool:
    """Same segment count (for an unresolved prefix: the route's last segments). `{x:path}` takes 1+ segments; a last
    literal segment ending in an interpolation after static text (`bio-models${path}`) may continue the path."""
    route_segments = _segments(route_path)
    if not literal_segments:
        return False
    open_end = literal_segments[-1].endswith(HOLE) and literal_segments[-1] != HOLE
    candidates = [route_segments]
    if route_segments and route_segments[-1].endswith(":path}"):
        candidates = [route_segments[:-1] + ["{path}"] * count for count in range(1, len(literal_segments) + 1)]
    for segments in candidates:
        if tail:
            if len(literal_segments) > len(segments):
                continue
            segments = segments[len(segments) - len(literal_segments):]
        else:
            if len(segments) < len(literal_segments) or (len(segments) > len(literal_segments) and not open_end):
                continue
            segments = segments[:len(literal_segments)]
        # Without a resolved prefix a static segment must meet a static one, or `cfd-runs/${id}` would match any route
        # ending in `{param}/{param}`.
        if all(_segment_matches(a, b, anchored=not tail) for a, b in zip(literal_segments, segments, strict=True)):
            return True
    return False


def scan_path_literals(directory: Path, root: Path, *, exclude: tuple[str, ...] = (),
                       suffixes: tuple[str, ...] = FRONTEND_SUFFIXES) -> list[tuple[str, list[str], bool]]:
    """(repository-relative file, segments, resolved) for every literal that is a backend path, sorted."""
    found: list[tuple[str, list[str], bool]] = []
    if not directory.is_dir():
        return found
    texts: dict[str, str] = {}
    for path in sorted(directory.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if (path.is_file() and path.suffix in suffixes and not any(part in "/" + rel for part in exclude)
                and not any(_is_skipped(Path(part)) for part in path.relative_to(directory).parts[:-1])):
            texts[rel] = path.read_text(encoding="utf-8", errors="replace")
    # Exported helpers (`export const API_BASE_URL`, shared path builders) are visible to importing files.
    exported: dict[str, str | None] = {}
    for text in texts.values():
        exported.update({name: value for name, value in _helpers(text).items()
                         if re.search(rf"\bexport\s+(?:const|function)\s+{re.escape(name)}\b", text)})
    for rel, text in texts.items():
        helpers = {**exported, **_helpers(text)}
        for literal in _literals(text):
            if not literal.startswith(("/", "${")) or literal.startswith("//"):
                continue
            resolved, leading_ok = _resolve(literal, helpers)
            resolved = _holes(resolved)
            if not resolved.startswith("/"):
                if not resolved.startswith(HOLE + "/"):
                    continue  # UI text such as `${count} min ago`, not a path
                leading_ok = False
            segments = _segments(resolved)
            if resolved.split("?", 1)[0].endswith("/"):
                segments.append(HOLE)  # a prefix such as "/system/theme/assets/" continues with a value
            if not any(part.replace(HOLE, "") for part in segments):
                continue
            if segments[0] == HOLE:
                leading_ok = False  # `/${id}/activate` has no static anchor: its base comes from a caller-side helper
            if not leading_ok:
                # Keep only the static tail after the unresolved leading interpolation.
                first = next(i for i, part in enumerate(segments) if part.replace(HOLE, ""))
                segments = segments[first:]
            found.append((rel, segments, leading_ok))
    return found


def _module_name(path: Path, backend: Path) -> str:
    parts = list(path.relative_to(backend).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


class ImportGraph:
    """Edges between Python files of backend/app (plus scripts/ as importers), from the AST only."""

    def __init__(self, root: Path):
        self.root = root
        self.backend = root / "backend"
        self.modules: dict[str, Path] = {}
        for path in sorted((self.backend / "app").rglob("*.py")):
            if not any(_is_skipped(Path(part)) for part in path.relative_to(self.backend).parts):
                self.modules[_module_name(path, self.backend)] = path
        self.trees: dict[Path, ast.Module] = {}

    def rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def tree(self, path: Path) -> ast.Module:
        if path not in self.trees:
            self.trees[path] = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        return self.trees[path]

    def _package(self, path: Path) -> str:
        if path.is_relative_to(self.backend):
            name = _module_name(path, self.backend)
            return name if path.name == "__init__.py" else name.rpartition(".")[0]
        return ""

    def _targets(self, name: str) -> list[Path]:
        """The module file and its parent packages' __init__ files."""
        found: list[Path] = []
        parts = name.split(".")
        for size in range(1, len(parts) + 1):
            module = self.modules.get(".".join(parts[:size]))
            if module is not None:
                found.append(module)
        return found

    def edges_of(self, path: Path, nodes: list[ast.AST] | None = None) -> set[Path]:
        package = self._package(path)
        found: set[Path] = set()
        for node in nodes if nodes is not None else [self.tree(path)]:
            for item in ast.walk(node):
                if isinstance(item, ast.Import):
                    for alias in item.names:
                        found.update(self._targets(alias.name))
                elif isinstance(item, ast.ImportFrom):
                    base = item.module or ""
                    if item.level:
                        anchor = package.split(".") if package else []
                        anchor = anchor[:len(anchor) - (item.level - 1)] if item.level > 1 else anchor
                        base = ".".join([*anchor, base] if base else anchor)
                    found.update(self._targets(base))
                    for alias in item.names:
                        found.update(t for t in self._targets(f"{base}.{alias.name}") if t not in found)
                elif isinstance(item, ast.Constant) and isinstance(item.value, str):
                    value = item.value
                    if value.endswith(".py") and "/" not in value and path.parent.is_relative_to(self.backend):
                        # Path(__file__).with_name("x.py"), parent / "x.py" or parent / "examples" / "x.py"
                        found.update(sorted(path.parent.rglob(value)))
                    elif re.fullmatch(r"app(\.\w+)+", value):
                        # importlib.import_module("app....") or "-m", "app...." (a package runs its __main__)
                        found.update(self._targets(value))
                        main = self.modules.get(value + ".__main__")
                        if main is not None:
                            found.add(main)
        found.discard(path)
        return found

    def edges(self, path: Path) -> set[Path]:
        return self.edges_of(path)


def _dispatch_branches(graph: ImportGraph, dispatcher: Path, function: str) -> dict[str, set[Path]]:
    """Capability id -> files reached by its branch in the dispatcher function (local helpers followed)."""
    tree = graph.tree(dispatcher)
    defs = {node.name: node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    target = defs.get(function)
    if target is None:
        raise ValueError(f"{graph.rel(dispatcher)}: no function {function}")

    def ids(test: ast.expr) -> set[str]:
        found: set[str] = set()
        for node in ast.walk(test):
            if isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], (ast.Eq, ast.In)):
                left, right = node.left, node.comparators[0]
                if isinstance(left, ast.Attribute) and left.attr == "capability_id":
                    if isinstance(right, ast.Constant) and isinstance(right.value, str):
                        found.add(right.value)
                    elif isinstance(right, (ast.Set, ast.Tuple, ast.List)):
                        found.update(e.value for e in right.elts if isinstance(e, ast.Constant)
                                     and isinstance(e.value, str))
        return found

    def reached(nodes: list[ast.stmt], seen: set[str]) -> set[Path]:
        files = graph.edges_of(dispatcher, list(nodes))
        for node in (n for stmt in nodes for n in ast.walk(stmt)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in defs \
                    and node.func.id not in seen and node.func.id != function:
                seen.add(node.func.id)
                files |= reached(defs[node.func.id].body, seen)
        return files

    branches: dict[str, set[Path]] = {}
    for node in ast.walk(target):
        if isinstance(node, ast.If):
            for capability in ids(node.test):
                branches.setdefault(capability, set()).update(reached(node.body, set()))
    return branches


def _bfs(graph: ImportGraph, roots: dict[Path, str]) -> dict[Path, list[str]]:
    """Shortest chain (consumer label, then files) from any root to every reachable file."""
    chains: dict[Path, list[str]] = {}
    queue: list[Path] = []
    for path, label in sorted(roots.items(), key=lambda item: (item[1], str(item[0]))):
        if path not in chains:
            chains[path] = [label, graph.rel(path)]
            queue.append(path)
    while queue:
        current = queue.pop(0)
        for nxt in sorted(graph.edges(current)):
            if nxt not in chains:
                chains[nxt] = [*chains[current], graph.rel(nxt)]
                queue.append(nxt)
    return chains


def _app_routes(root: Path) -> list[Route]:
    """Routes of the created app, with a throwaway data root and fake providers."""
    backend = root / "backend"
    if str(backend) not in sys.path:
        sys.path.insert(0, str(backend))
    with tempfile.TemporaryDirectory() as data_root:
        saved = dict(os.environ)
        for key in [k for k in os.environ if k.startswith("JARVISOS_")]:
            del os.environ[key]
        os.environ.update({"JARVISOS_DATA_ROOT": data_root, "JARVISOS_AI_PROVIDER": "fake"})
        try:
            logging.disable(logging.CRITICAL)
            from app.main import create_app

            app = create_app()
        finally:
            logging.disable(logging.NOTSET)
            os.environ.clear()
            os.environ.update(saved)
    routes: set[Route] = set()
    for route in app.routes:
        methods = getattr(route, "methods", None)
        endpoint = getattr(route, "endpoint", None)
        module = sys.modules.get(getattr(endpoint, "__module__", ""), None)
        file = getattr(module, "__file__", None)
        if not methods or file is None or route.path in {"/openapi.json", "/docs", "/redoc", "/docs/oauth2-redirect"}:
            continue
        rel = Path(file).resolve().relative_to(root.resolve()).as_posix()
        for method in methods - {"HEAD", "OPTIONS"}:
            routes.add(Route(method, route.path, rel))
    return sorted(routes, key=lambda r: (r.path, r.method))


def _unique_route_prefixes(
    route_map: dict[tuple[str, str], dict[str, Any]], owners: list[str]
) -> dict[tuple[str, ...], str]:
    """Route segment prefixes that unambiguously belong to a single backend module."""
    prefix_owners: dict[tuple[str, ...], set[str]] = {}
    for item in route_map.values():
        owner = _owner(item["file"], owners)
        if not owner:
            continue
        segs = tuple(HOLE if seg.startswith("{") else seg for seg in _segments(item["path"]))
        for length in range(1, len(segs) + 1):
            prefix_owners.setdefault(segs[:length], set()).add(owner)
    return {prefix: next(iter(p_owners)) for prefix, p_owners in prefix_owners.items() if len(p_owners) == 1}


def _prefix_matches(literal_segments: list[str], prefix_segments: tuple[str, ...]) -> bool:
    if len(literal_segments) < len(prefix_segments):
        return False
    return all(
        (p == HOLE or a == p)
        for a, p in zip(literal_segments[:len(prefix_segments)], prefix_segments, strict=True)
    )


def _detect_tested_files(
    root: Path,
    owners: list[str],
    route_map: dict[tuple[str, str], dict[str, Any]],
    unique_prefixes: dict[tuple[str, ...], str],
) -> dict[str, list[str]]:
    """Count backend/tests/**/*.py files directly referencing each backend module via AST imports or strings."""
    tested: dict[str, set[str]] = {owner: set() for owner in owners}
    tests_dir = root / "backend" / "tests"
    if not tests_dir.is_dir() or not owners:
        return {owner: [] for owner in owners}

    mod_patterns = {
        owner: (
            f"app.modules.{owner.removeprefix(GENERATED_ENTRYPOINTS).replace('/', '.')}",
            re.compile(
                rf"\bapp\.modules\.{re.escape(owner.removeprefix(GENERATED_ENTRYPOINTS).replace('/', '.'))}(?:\b|\.)"
            ),
        )
        for owner in owners
    }
    routes_by_owner: dict[str, list[str]] = {owner: [] for owner in owners}
    for item in route_map.values():
        owner = _owner(item["file"], owners)
        if owner:
            routes_by_owner[owner].append(item["path"])

    for path in sorted(tests_dir.rglob("*.py")):
        if any(_is_skipped(Path(part)) for part in path.relative_to(tests_dir).parts[:-1]):
            continue
        rel = path.relative_to(root).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
        except SyntaxError:
            continue
        imported: set[str] = set()
        strings: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                base = node.module or ""
                if base:
                    imported.add(base)
                    imported.update(f"{base}.{alias.name}" for alias in node.names)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                strings.append(node.value)
            elif isinstance(node, ast.JoinedStr):
                parts = [
                    v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else HOLE
                    for v in node.values
                ]
                strings.append("".join(parts))

        path_segs = [_segments(s) for s in strings if s.startswith("/")]
        for owner in owners:
            mod_name, mod_re = mod_patterns[owner]
            if any(imp == mod_name or imp.startswith(mod_name + ".") for imp in imported):
                tested[owner].add(rel)
                continue
            if any(mod_re.search(s) for s in strings):
                tested[owner].add(rel)
                continue
            owner_routes = routes_by_owner[owner]
            matched = False
            for segs in path_segs:
                if not segs:
                    continue
                if any(_path_matches(segs, r_path, tail=False) for r_path in owner_routes):
                    matched = True
                    break
                if any(p_owner == owner and _prefix_matches(segs, prefix)
                       for prefix, p_owner in unique_prefixes.items()):
                    matched = True
                    break
            if matched:
                tested[owner].add(rel)
    return {owner: sorted(files) for owner, files in tested.items()}


def _detect_e2e_walks(
    root: Path,
    owners: list[str],
    route_map: dict[tuple[str, str], dict[str, Any]],
    unique_prefixes: dict[tuple[str, ...], str],
    e2e_literals: list[tuple[str, list[str], bool]],
) -> dict[str, list[str]]:
    """Count e2e/*.mjs walks exercising each backend module via route literals, route prefixes, or module refs."""
    walks: dict[str, set[str]] = {owner: set() for owner in owners}
    e2e_dir = root / "e2e"
    if not e2e_dir.is_dir() or not owners:
        return {owner: [] for owner in owners}

    for rel, segs, ok in e2e_literals:
        if not rel.endswith(".mjs"):
            continue
        for route in route_map.values():
            owner = _owner(route["file"], owners)
            if owner and _path_matches(segs, route["path"], tail=not ok):
                walks[owner].add(rel)
        if ok and segs:
            for prefix, p_owner in unique_prefixes.items():
                if _prefix_matches(segs, prefix):
                    walks[p_owner].add(rel)

    mod_patterns = {
        owner: re.compile(
            rf"\bapp\.modules\.{re.escape(owner.removeprefix(GENERATED_ENTRYPOINTS).replace('/', '.'))}(?:\b|\.)"
        )
        for owner in owners
    }
    for path in sorted(e2e_dir.rglob("*.mjs")):
        if any(_is_skipped(Path(part)) for part in path.relative_to(e2e_dir).parts[:-1]):
            continue
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        for owner, pattern in mod_patterns.items():
            if pattern.search(text):
                walks[owner].add(rel)
    return {owner: sorted(files) for owner, files in walks.items()}


def build_map(root: Path = ROOT, routes: list[Route] | None = None) -> CapabilityMap:
    graph = ImportGraph(root)
    routes = _app_routes(root) if routes is None else routes
    exclude = ("/generated/", "/tests/", ".test.", ".spec.")
    frontend = scan_path_literals(root / "frontend" / "src", root, exclude=exclude)
    others = [(kind, scan_path_literals(root / kind, root, suffixes=(*FRONTEND_SUFFIXES, ".py")))
              for kind in ("e2e", "scripts")]
    route_map: dict[tuple[str, str], dict[str, Any]] = {}
    for route in routes:
        state, callers = "none", []
        resolved = [f for f, segs, ok in frontend if ok and _path_matches(segs, route.path, tail=False)]
        probable = [f for f, segs, ok in frontend if not ok and _path_matches(segs, route.path, tail=True)]
        if resolved:
            state, callers = "ui", resolved
        elif probable:
            state, callers = "ui-probable", probable
        else:
            for kind, literals in others:
                hits = [f for f, segs, ok in literals if _path_matches(segs, route.path, tail=not ok)]
                if hits:
                    state, callers = f"backend-only ({kind})", hits
                    break
        route_map[(route.method, route.path)] = {
            "method": route.method, "path": route.path, "file": route.file, "state": state,
            "callers": sorted(set(callers))}
    dispatcher = root / "backend/app/modules/agents/hermes/supervisor.py"
    branches = _dispatch_branches(graph, dispatcher, "dispatch_tool") if dispatcher.is_file() else {}
    wired_roots: dict[Path, str] = {dispatcher: "ai:dispatch_tool"} if branches else {}
    for capability, files in sorted(branches.items()):
        for path in files:
            wired_roots.setdefault(path, f"ai:{capability}")
    other_roots: dict[Path, str] = {}
    for item in route_map.values():
        path = root / item["file"]
        label = f"route:{item['method']} {item['path']}"
        if item["state"] in {"ui", "ui-probable"}:
            wired_roots.setdefault(path, label)
        else:
            other_roots.setdefault(path, label)
    app_dir = root / "backend" / "app"
    for path in graph.modules.values():
        if path == app_dir / "main.py" or path.is_relative_to(app_dir / "core"):
            other_roots.setdefault(path, "startup:" + graph.rel(path))
    for path in sorted((root / "scripts").rglob("*.py")) if (root / "scripts").is_dir() else []:
        for target in graph.edges(path):
            other_roots.setdefault(target, "script:" + graph.rel(path))
    wired = _bfs(graph, wired_roots)
    other = _bfs(graph, other_roots)
    files: dict[str, dict[str, Any]] = {}
    modules_dir = app_dir / "modules"
    for path in graph.modules.values():
        if not path.is_relative_to(modules_dir) or "tests" in path.relative_to(modules_dir).parts:
            continue
        if path.name == "__init__.py" and not graph.tree(path).body:
            continue
        rel = graph.rel(path)
        if path in wired:
            files[rel] = {"state": "wired", "chain": wired[path]}
        elif path in other:
            files[rel] = {"state": "backend-only", "chain": other[path]}
        else:
            files[rel] = {"state": "orphan", "chain": []}
    # Every file each AI capability reaches, so a module lists all the tools that use it, not only the first chain.
    ai_tools = {cap: sorted(graph.rel(p) for p in _bfs(graph, {p: cap for p in found}))
                for cap, found in sorted(branches.items())}
    ai_branches = {cap: sorted(graph.rel(p) for p in found) for cap, found in sorted(branches.items())}
    owners = sorted(
        p.parent.relative_to(root).as_posix()
        for p in find_manifests(root)
        if p.parent.relative_to(root).as_posix().startswith(GENERATED_ENTRYPOINTS)
    )
    unique_prefixes = _unique_route_prefixes(route_map, owners)
    tested_files = _detect_tested_files(root, owners, route_map, unique_prefixes)
    e2e_walks = _detect_e2e_walks(root, owners, route_map, unique_prefixes, others[0][1])
    return CapabilityMap(
        route_map,
        ai_tools,
        dict(sorted(files.items())),
        ai_branches,
        tested_files=tested_files,
        e2e_walks=e2e_walks,
    )


def _owner(rel: str, owners: list[str]) -> str | None:
    """The nearest backend module directory with a manifest that contains rel."""
    found = [owner for owner in owners if rel.startswith(owner + "/")]
    return max(found, key=len) if found else None


def _declaration_problems(map_: CapabilityMap, manifests: list[dict]) -> list[str]:
    """Every non-wired item of a backend module is declared with a reason; every declaration names a non-wired item."""
    owners = [entry["path"] for entry in manifests if entry["path"].startswith(GENERATED_ENTRYPOINTS)]
    problems: list[str] = []
    declared: dict[str, dict[str, Any]] = {}
    for entry in manifests:
        table = entry.get("backend_only", {})
        if not isinstance(table, dict):
            problems.append(f"{entry['path']}/module.toml: [backend_only] must be a table")
            continue
        for key, reason in sorted(table.items()):
            if not isinstance(reason, str) or not reason.strip():
                problems.append(f"{entry['path']}/module.toml: backend_only {key!r} has an empty reason")
        declared[entry["path"]] = table
    needed: dict[str, set[str]] = {}
    for item in map_.routes.values():
        owner = _owner(item["file"], owners)
        if owner and item["state"] not in {"ui", "ui-probable"}:
            needed.setdefault(owner, set()).add(f"{item['method']} {item['path']}")
    for rel, item in map_.files.items():
        owner = _owner(rel, owners)
        if owner and item["state"] != "wired":
            needed.setdefault(owner, set()).add(rel[len(owner) + 1:])
    for owner in sorted(set(needed) | set(declared)):
        have, want = set(declared.get(owner, {})), needed.get(owner, set())
        for key in sorted(want - have):
            problems.append(f"{owner}: {key!r} has neither a frontend nor an AI-tool consumer; wire it, or declare it "
                            f"in [backend_only] of {owner}/module.toml with the reason")
        for key in sorted(have - want):
            problems.append(f"{owner}/module.toml: stale backend_only declaration {key!r} (gone or now wired)")
    return problems


def _route_label(item: dict[str, Any]) -> str:
    return f"{item['method']} {item['path']}"


def _count_label(count: int) -> str:
    return f"yes ({count})" if count >= 1 else "no (0)"


def _compute_audit(
    map_: CapabilityMap,
    backend: list[dict],
    gaps: list[dict[str, str]],
) -> dict[str, Any]:
    """Compute per-module audit metrics and the four-bucket classification."""
    owners = [entry["path"] for entry in backend]
    modules_audit: dict[str, dict[str, Any]] = {}
    built_badly: list[str] = []
    built_but_not_wired: list[str] = []
    missing: list[str] = [f"gap:{gap['id']}" for gap in gaps]
    fine: list[str] = []

    for entry in backend:
        path = entry["path"]
        audit = entry["audit"]
        tested_count = len((map_.tested_files or {}).get(path, []))
        e2e_count = len((map_.e2e_walks or {}).get(path, []))
        routes = [r for r in map_.routes.values() if _owner(r["file"], owners) == path]
        non_ui_routes = sum(1 for r in routes if r["state"] not in {"ui", "ui-probable"})
        files = [f for rel, f in map_.files.items() if _owner(rel, owners) == path]
        backend_only_files = sum(1 for f in files if f["state"] == "backend-only")
        orphan_files = sum(1 for f in files if f["state"] == "orphan")

        modules_audit[path] = {
            "tested_files": tested_count,
            "e2e_walks": e2e_count,
            "public_case": audit["public_case"],
            "alpha_target": audit["alpha_target"],
            "note": audit.get("note", ""),
            "non_ui_routes": non_ui_routes,
            "backend_only_files": backend_only_files,
            "orphan_files": orphan_files,
        }

        if audit["alpha_target"] == "built_badly" or audit["public_case"] in {"partial", "unvalidated"}:
            built_badly.append(path)
        if (non_ui_routes + backend_only_files + orphan_files) > 0:
            built_but_not_wired.append(path)
        if audit["alpha_target"] in {"missing", "partial"}:
            missing.append(path)
        if (
            orphan_files == 0
            and tested_count >= 1
            and audit["alpha_target"] == "meets"
            and audit["public_case"] in {"validated", "n/a"}
        ):
            fine.append(path)

    return {
        "modules": modules_audit,
        "gaps": gaps,
        "buckets": {
            "built_badly": built_badly,
            "built_but_not_wired": built_but_not_wired,
            "missing": missing,
            "fine": fine,
        },
    }


def render(root: Path = ROOT, map_: CapabilityMap | None = None) -> str:
    missing = missing_manifests(root)
    if missing:
        raise ValueError("directories without a module.toml: " + ", ".join(missing))
    manifests = [load_manifest(path, root) for path in find_manifests(root)]
    gaps = load_alpha_gaps(root)
    map_ = build_map(root) if map_ is None else map_
    problems = _declaration_problems(map_, manifests)
    if problems:
        raise ValueError("capability map:\n  " + "\n  ".join(problems))
    directories = {root / entry["path"] for entry in manifests}
    backend = sorted((e for e in manifests if e["path"].startswith(GENERATED_ENTRYPOINTS)), key=lambda e: e["path"])
    others = sorted((e for e in manifests if not e["path"].startswith(GENERATED_ENTRYPOINTS)), key=lambda e: e["path"])
    owners = [entry["path"] for entry in backend]
    audit_data = _compute_audit(map_, backend, gaps)

    def loc(entry: dict) -> str:
        nested = {d for d in directories if d != root / entry["path"]}
        return loc_label(count_lines(root / entry["path"], nested))

    lines = [
        "# Modules",
        "",
        "Generated by `scripts/gen_modules.py` from the `module.toml` file in each module directory and, for backend",
        "modules, from the code (Spec 480). Do not edit; change the `module.toml` or the code and rerun the script. CI fails",
        "when this file is stale or a backend route or module file has neither a frontend nor an AI-tool consumer and is",
        "not declared in its module's `[backend_only]` table with a reason. Status: `live` is reachable from the running",
        "app or a supported tool; `in-development` is being built toward a decided direction; `backlog-candidate` has no",
        "current consumer and should be implemented, rethought or deleted. LOC counts code files in the directory, not in",
        "nested modules listed separately, rounded to the nearest 100.",
        "",
        "## Backend modules: capability map",
        "",
        "Routes come from the created app; a route is `ui` when a path literal in `frontend/src` matches it (`ui-probable`",
        "when only its tail matches because the literal starts with an unresolved prefix). AI capabilities are the",
        "`dispatch_tool` branches that import a file of the module directly; \"+N through imports\" counts the other",
        "branches that reach one. A file is `wired` when an import chain reaches it from a route file with a UI caller or",
        "from an AI tool branch, `backend-only` when it is reached only from",
        "startup, `core`, scripts or routes without UI callers, and `orphan` when nothing reaches it. Precision is coarse",
        "by design: importing a file counts even when the imported function is never called, and a route matches by path",
        "whatever its HTTP method, so `wired` can over-report; `orphan` must not. `python scripts/gen_modules.py --json` prints every route, tool and file with its chain.",
        "",
        "| Path | Status | Purpose | Routes (UI / all) | AI capabilities | Files wired / backend-only / orphan | Tested | E2E flow | Public case | Alpha target | LOC |",
        "| --- | --- | --- | ---: | --- | ---: | --- | --- | --- | --- | ---: |",
    ]
    for entry in backend:
        path = entry["path"]
        routes = [r for r in map_.routes.values() if _owner(r["file"], owners) == path]
        ui = sum(1 for r in routes if r["state"] in {"ui", "ui-probable"})
        files = [f for rel, f in map_.files.items() if _owner(rel, owners) == path]
        counts = [sum(1 for f in files if f["state"] == state) for state in ("wired", "backend-only", "orphan")]
        direct = sorted(cap for cap, files_ in map_.ai_branches.items() if any(_owner(r, owners) == path for r in files_))
        indirect = sum(1 for cap, reached in map_.ai_tools.items()
                       if cap not in direct and any(_owner(r, owners) == path for r in reached))
        tool_cell = ", ".join(f"`{cap.removeprefix('jarvis.')}`" for cap in direct) or "—"
        if indirect:
            tool_cell += f" (+{indirect} through imports)"
        mod_audit = audit_data["modules"][path]
        lines.append(
            f"| `{path}` | {entry['status']} | {_cell(entry['purpose'])} | {ui} / {len(routes)} | {tool_cell} "
            f"| {' / '.join(map(str, counts))} | {_count_label(mod_audit['tested_files'])} "
            f"| {_count_label(mod_audit['e2e_walks'])} | {mod_audit['public_case']} "
            f"| {mod_audit['alpha_target']} | {loc(entry)} |"
        )
    lines += ["", "### Not wired: backend-only and orphan items", "",
              "Each item is declared in its module's `[backend_only]` table; the reason is the declaration's.",
              "", "| Item | State | Reason | Reached from |", "| --- | --- | --- | --- |"]
    declared = {entry["path"]: entry.get("backend_only", {}) for entry in backend}
    rows: list[tuple[str, str, str, str]] = []
    for item in map_.routes.values():
        owner = _owner(item["file"], owners)
        if owner and item["state"] not in {"ui", "ui-probable"}:
            reached = ", ".join(f"`{c}`" for c in item["callers"]) or "—"
            rows.append((f"`{_route_label(item)}`", item["state"], declared[owner].get(_route_label(item), ""), reached))
    for rel, item in map_.files.items():
        owner = _owner(rel, owners)
        if owner and item["state"] != "wired":
            chain = " → ".join(f"`{step}`" for step in item["chain"]) or "—"
            rows.append((f"`{rel}`", item["state"], declared[owner].get(rel[len(owner) + 1:], ""), chain))
    lines += [f"| {item} | {state} | {_cell(reason)} | {_cell(reached)} |" for item, state, reason, reached in rows]

    buckets = audit_data["buckets"]
    modules_audit = audit_data["modules"]
    lines += ["", "## Capability audit report", "", "### Built badly", ""]
    if buckets["built_badly"]:
        for path in buckets["built_badly"]:
            m = modules_audit[path]
            note = f": {_cell(m['note'])}" if m["note"] else ""
            lines.append(f"- `{path}` (`alpha_target={m['alpha_target']}`, `public_case={m['public_case']}`){note}")
    else:
        lines.append("- None.")

    lines += ["", "### Built but not wired", "",
              "See `### Not wired: backend-only and orphan items` above for item-level details.", ""]
    if buckets["built_but_not_wired"]:
        for path in buckets["built_but_not_wired"]:
            m = modules_audit[path]
            lines.append(
                f"- `{path}`: {m['non_ui_routes']} non-UI route(s), "
                f"{m['backend_only_files']} backend-only file(s), {m['orphan_files']} orphan file(s)"
            )
    else:
        lines.append("- None.")

    lines += ["", "### Missing", ""]
    if buckets["missing"]:
        for gap in gaps:
            lines.append(f"- `gap:{gap['id']}` (`{gap['area']}`): {_cell(gap['summary'])}")
        for path in buckets["missing"]:
            if not path.startswith("gap:"):
                m = modules_audit[path]
                note = f": {_cell(m['note'])}" if m["note"] else ""
                lines.append(f"- `{path}` (`alpha_target={m['alpha_target']}`){note}")
    else:
        lines.append("- None.")

    lines += ["", "### Fine", ""]
    if buckets["fine"]:
        for path in buckets["fine"]:
            m = modules_audit[path]
            lines.append(
                f"- `{path}` (`tested={_count_label(m['tested_files'])}`, `e2e={_count_label(m['e2e_walks'])}`, "
                f"`public_case={m['public_case']}`, `alpha_target={m['alpha_target']}`)"
            )
    else:
        lines.append("- None.")

    lines += [
        "",
        "## Other areas",
        "",
        "| Path | Status | Purpose | Entrypoints | LOC |",
        "| --- | --- | --- | --- | ---: |",
    ]
    for entry in others:
        entrypoints = ", ".join(f"`{_cell(item)}`" for item in entry["entrypoints"])
        lines.append(f"| `{entry['path']}` | {entry['status']} | {_cell(entry['purpose'])} | {entrypoints} | {loc(entry)} |")

    origin = evaluate_origin_entries(manifests, root)
    lines += [
        "",
        "## Capability origin and derived execution programs (Spec 523)",
        "",
        "Deterministic repository plane only: host-local installed versions/licences and mutable weekly tier-0",
        "search outcomes live outside committed repo outputs and never fail `scripts/gen_modules.py --check`.",
        "Effective tier is evidence-backed (`2` requires cited `qualification_evidence`; `1` requires verified",
        "external provenance without local modifications; otherwise downgraded to `0` with explicit flags).",
        "",
        "### RADAR slot coverage",
        "",
        "| Slot | Label | Mapped | Modules |",
        "| --- | --- | --- | --- |",
    ]
    for slot_info in origin["radar_slots"]:
        mods = ", ".join(f"`{m}`" for m in slot_info["modules"]) or "—"
        mapped_label = "yes" if slot_info["mapped"] else "unmapped"
        lines.append(f"| `{slot_info['slot']}` | {slot_info['label']} | {mapped_label} | {mods} |")
    if origin["unmapped_capabilities"]:
        lines += ["", "Unmapped capabilities: " + ", ".join(f"`{m}`" for m in origin["unmapped_capabilities"]) + "."]

    lines += [
        "",
        "### Origin, admission, and effective tier",
        "",
        "| Module | Slot | Implementation | Version | Licence | Tier (decl/eff) | Admitted | Active | Flags |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in origin["entries"]:
        tier_label = f"{item['declared_tier']} / {item['effective_tier']}"
        if item["tier_downgraded"]:
            tier_label += " (downgraded)"
        flags_label = ", ".join(f"`{f}`" for f in item["evidence_flags"]) or "—"
        active_label = f"`{_cell(item['active_implementation'])}`" if item["active_implementation"] else "—"
        lines.append(
            f"| `{item['path']}` | `{_cell(item['slot'])}` | `{_cell(item['implementation'])}` "
            f"| `{_cell(item['version'])}` | `{_cell(item['licence'])}` | {tier_label} "
            f"| {'yes' if item['admitted'] else 'no'} | {active_label} | {flags_label} |"
        )

    lines += [
        "",
        "### Derived supported execution programs",
        "",
        "Derived by following wrappers, shims, and adapters to real binaries, local engines, or provider backends",
        "(including programs outside `scripts/worker_routing.py`; no fixed six-kind list).",
        "",
        "| Slot | Program | Kind | Via worker_routing | Wrapper chain | Preflight |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for prog in origin["derived_supported_programs"]:
        chain = " → ".join(f"`{step}`" for step in prog["wrapper_chain"])
        preflight = ", ".join(f"`{p}`" for p in prog["preflight"]) or "—"
        lines.append(
            f"| `{prog['slot']}` | `{prog['program']}` | {prog['kind']} "
            f"| {'yes' if prog['via_worker_routing'] else 'no'} | {chain} | {preflight} |"
        )

    counts = {status: sum(1 for entry in manifests if entry["status"] == status) for status in STATUSES}
    lines += ["", "Totals: " + ", ".join(f"{counts[status]} {status}" for status in STATUSES) + ".", ""]
    return "\n".join(lines)


def map_json(map_: CapabilityMap, root: Path = ROOT) -> str:
    manifests = [load_manifest(path, root) for path in find_manifests(root)]
    backend = sorted((e for e in manifests if e["path"].startswith(GENERATED_ENTRYPOINTS)), key=lambda e: e["path"])
    gaps = load_alpha_gaps(root)
    audit_data = _compute_audit(map_, backend, gaps)
    origin_data = evaluate_origin_entries(manifests, root)
    return json.dumps({
        "routes": sorted(map_.routes.values(), key=lambda r: (r["path"], r["method"])),
        "ai_tools": {cap: {"branch_imports": map_.ai_branches[cap], "reaches": reached}
                     for cap, reached in map_.ai_tools.items()},
        "files": map_.files,
        "audit": audit_data,
        "origin": origin_data,
        "planes": {
            "deterministic_repo": origin_data,
            "host_local": {
                "plane": "host_local",
                "checked_in_ci": False,
                "note": "Host-local installed versions/licences are inspected separately and never fail --check.",
            },
            "mutable_search": {
                "plane": "mutable_search",
                "checked_in_ci": False,
                "note": "Weekly tier-0 search findings and deduplicated queue live outside committed repo outputs.",
            },
        },
    }, indent=2, sort_keys=True)


def main(argv: list[str]) -> int:
    try:
        if "--json" in argv:
            print(map_json(build_map(), ROOT))
            return 0
        text = render()
    except ValueError as exc:
        print(f"gen_modules: {exc}", file=sys.stderr)
        return 1
    if "--check" in argv:
        current = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else ""
        if current != text:
            print("gen_modules: docs/MODULES.md is stale; run python scripts/gen_modules.py", file=sys.stderr)
            return 1
        return 0
    OUTPUT.write_text(text, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
