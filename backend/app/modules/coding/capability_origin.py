"""Read-only three-plane capability origin projection for Coding -> Runtime -> Sviluppo (Spec 523).

Reads:
1. Deterministic repo plane: `scripts/gen_modules.py::evaluate_origin_entries` over all `module.toml`
   manifests and wrapper-derived execution programs (never writes, never calls models).
2. Host-local installed plane: optional offline executable/package version check (never affects CI).
3. Mutable search plane: `tier0_alternative_search.load_search_state` read-only from outside repo.
"""

from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path
from typing import Any

from app.modules.coding import relay_monitor

ROOT = Path(__file__).resolve().parents[4]


def _load_script_module(name: str, path: Path) -> Any:
    cached = sys.modules.get(name)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def _host_local_plane(derived_programs: list[dict[str, Any]]) -> dict[str, Any]:
    """Offline host-local presence check for derived binaries (never fails repo checks)."""
    items: list[dict[str, Any]] = []
    seen_bins: set[str] = set()
    for prog in derived_programs:
        name = str(prog.get("program") or "")
        if not name.startswith("binary:") or name in seen_bins:
            continue
        seen_bins.add(name)
        binary = name.removeprefix("binary:")
        found = shutil.which(binary)
        items.append({
            "program": name,
            "binary": binary,
            "present": found is not None,
            "version": "unknown",
            "licence": "unverified",
        })
    return {
        "plane": "host_local",
        "checked_in_ci": False,
        "items": sorted(items, key=lambda item: item["program"]),
    }


def _mutable_search_plane(control_dir: Path | None) -> dict[str, Any]:
    search_mod = _load_script_module(
        "coding_tier0_alternative_search",
        ROOT / "scripts" / "tier0_alternative_search.py",
    )
    state_path = search_mod.default_state_path(control_dir)
    if not state_path.is_file():
        return {
            "plane": "mutable_search",
            "checked_in_ci": False,
            "state_status": "absent",
            "last_searches": {},
            "negative_findings": [],
            "comparison_queue": [],
            "errors": [],
        }
    state = search_mod.load_search_state(state_path)
    return {
        "plane": "mutable_search",
        "checked_in_ci": False,
        "state_status": "available",
        "last_searches": state["last_searches"],
        "negative_findings": state["negative_findings"],
        "comparison_queue": state["comparison_queue"],
        "errors": state["errors"],
    }


def read_capability_origin_projection(
    *,
    root: Path | None = None,
    control_dir: Path | None = None,
    include_host_local: bool = True,
) -> dict[str, Any]:
    """Assemble the read-only three-plane capability origin projection across all slots."""
    repo_root = (root or ROOT).resolve()
    gm = _load_script_module("coding_gen_modules", repo_root / "scripts" / "gen_modules.py")
    manifests = [gm.load_manifest(path, repo_root) for path in gm.find_manifests(repo_root)]
    deterministic = gm.evaluate_origin_entries(manifests, repo_root)
    host_local = (
        _host_local_plane(deterministic["derived_supported_programs"])
        if include_host_local
        else {"plane": "host_local", "checked_in_ci": False, "items": []}
    )
    resolved_control = control_dir
    if resolved_control is None:
        try:
            resolved_control = relay_monitor.control_root()
        except Exception:  # noqa: BLE001 - absent control root yields empty mutable plane
            resolved_control = None
    mutable_search = _mutable_search_plane(resolved_control)

    return {
        "schema": "capability-origin.v1",
        "deterministic_repo": deterministic,
        "host_local": host_local,
        "mutable_search": mutable_search,
        "selection_boundary": {
            "single_target_enforced": [
                "scripts/worker_routing.py:decide",
                "scripts/worker_routing.py:launch_command",
                "scripts/worker_routing.py:admitted_worker_command",
            ],
            "gated_pending_ownership_release": [
                "backend/app/modules/agents/hermes/supervisor.py:dispatch_tool",
                "scripts/relay_continuity_adapters.py:RelayAdapter.start",
                "scripts/relay_continuity_roadmap.py:command_serve",
            ],
            "model_can_mutate_active": False,
        },
        "exclusive_subscription_exceptions": [],
    }
