#!/usr/bin/env python3
"""Standalone, callable, offline-testable weekly tier-0 alternative search helper (Spec 523).

Designed to be called by the existing owner loop (`scripts/relay_continuity_roadmap.py::command_serve`)
only after explicit ownership release. NOT a daemon, cron job, or parallel scheduler.

Properties:
- Triggers ONLY for effective tier 0 capabilities across all capability slots.
- Runs on introduction (no recorded search yet) and on a 7-day cadence thereafter; skips inside cadence.
- Builds outbound queries strictly from allowlisted public metadata (slot name, generic capability
  purpose, licence/runtime constraints). Rejects private accounts, project/customer names, personal
  paths, credentials, and raw repo/user text before egress.
- Free-model sources only (zero paid budget).
- Persists negative findings (timestamp, slot, sanitized query/scope, reason) and retryable errors
  without interrupting the caller loop.
- Deduplicates the comparison queue by `(capability_slot, candidate_id, version)` and reopens entries
  when version or outcome changes.
- Stores mutable search state outside committed deterministic repo outputs.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

SEARCH_CADENCE = timedelta(days=7)
STATE_SCHEMA = "tier0-alternative-search.v1"
DEFAULT_STATE_FILENAME = "tier0-alternative-search.json"

ALLOWED_PUBLIC_FIELDS = frozenset({"slot", "capability_purpose", "licence_constraint", "runtime_constraint"})
ALLOWED_TEXT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._:/+-]*$")
UNSAFE_PATTERNS = (
    re.compile(r"(?:^|\s)/(?:home|Users|root|etc|var|opt|mnt)/", re.IGNORECASE),
    re.compile(r"[A-Za-z]:\\", re.IGNORECASE),
    re.compile(r"\b(?:sk-|ghp_|gho_|ghu_|xox[baprs]-|AKIA|Bearer\s+)", re.IGNORECASE),
    re.compile(r"\b(?:token|secret|password|api[_-]?key|credential|private|customer|client|account)\b", re.IGNORECASE),
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
)
ALLOWED_FREE_SOURCES = frozenset({"openrouter_public", "opencode_zen", "huggingface_open", "github_oss"})


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def default_state_path(control_dir: Path | None = None) -> Path:
    """Mutable search state lives outside committed repo files (under control dir or JARVISOS_DATA_ROOT)."""
    override = os.environ.get("JARVISOS_TIER0_SEARCH_STATE")
    if override:
        return Path(override).expanduser()
    if control_dir is not None:
        return control_dir / DEFAULT_STATE_FILENAME
    data_root = os.environ.get("JARVISOS_DATA_ROOT")
    if data_root:
        return Path(data_root) / "coding" / DEFAULT_STATE_FILENAME
    return Path.home() / ".agent-relay" / DEFAULT_STATE_FILENAME


def load_search_state(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {
            "schema": STATE_SCHEMA,
            "last_searches": {},
            "negative_findings": [],
            "comparison_queue": [],
            "errors": [],
        }
    if not isinstance(raw, dict):
        raw = {}
    return {
        "schema": STATE_SCHEMA,
        "last_searches": raw.get("last_searches") if isinstance(raw.get("last_searches"), dict) else {},
        "negative_findings": raw.get("negative_findings") if isinstance(raw.get("negative_findings"), list) else [],
        "comparison_queue": raw.get("comparison_queue") if isinstance(raw.get("comparison_queue"), list) else [],
        "errors": raw.get("errors") if isinstance(raw.get("errors"), list) else [],
    }


def save_search_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as handle:
            tmp_name = handle.name
            json.dump(state, handle, indent=2, sort_keys=True, ensure_ascii=False)
            handle.write("\n")
        os.replace(tmp_name, path)
    finally:
        if tmp_name and os.path.exists(tmp_name):
            os.unlink(tmp_name)


def build_public_query(entry: dict[str, Any]) -> dict[str, str]:
    """Build an outbound search query strictly from allowlisted public metadata.

    Raises ValueError on non-allowlisted fields or unsafe content (paths, accounts, credentials,
    private/project/customer terms, emails).
    """
    unexpected = sorted(set(entry.keys()) - ALLOWED_PUBLIC_FIELDS)
    if unexpected:
        raise ValueError(f"unsafe_query_fields:{','.join(unexpected)}")
    cleaned: dict[str, str] = {}
    for key in sorted(ALLOWED_PUBLIC_FIELDS):
        value = entry.get(key)
        if value is None:
            continue
        if not isinstance(value, str):
            raise ValueError(f"invalid_query_value_type:{key}")
        text = " ".join(value.split())
        if not text:
            continue
        if not ALLOWED_TEXT_RE.fullmatch(text):
            raise ValueError(f"unsafe_query_characters:{key}")
        if any(pattern.search(text) for pattern in UNSAFE_PATTERNS):
            raise ValueError(f"unsafe_query_content:{key}")
        cleaned[key] = text
    if "slot" not in cleaned or "capability_purpose" not in cleaned:
        raise ValueError("missing_required_public_query_fields")
    return cleaned


def queue_key(slot: str, candidate_id: str, version: str) -> tuple[str, str, str]:
    return (slot, candidate_id, version)


def upsert_comparison_queue(
    queue: list[dict[str, Any]],
    *,
    capability_slot: str,
    candidate_id: str,
    version: str,
    source: str,
    outcome: str = "pending",
    active_version: str | None = None,
    active_outcome: str | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Deduplicate by (capability_slot, candidate_id, version); reopen settled entries on change."""
    target = queue_key(capability_slot, candidate_id, version)
    for item in queue:
        if queue_key(
            str(item.get("capability_slot") or ""),
            str(item.get("candidate_id") or ""),
            str(item.get("version") or ""),
        ) == target:
            changed = (
                (active_version is not None and item.get("active_version") != active_version)
                or (active_outcome is not None and item.get("active_outcome") != active_outcome)
                or (item.get("outcome") != outcome)
            )
            if changed and item.get("status") in {"settled", "negative", "drop"}:
                item["status"] = "reopened"
                item["outcome"] = outcome
                if active_version is not None:
                    item["active_version"] = active_version
                if active_outcome is not None:
                    item["active_outcome"] = active_outcome
                return queue, True
            return queue, False
    queue.append({
        "capability_slot": capability_slot,
        "candidate_id": candidate_id,
        "version": version,
        "source": source,
        "outcome": outcome,
        "status": "queued",
        "active_version": active_version,
        "active_outcome": active_outcome,
    })
    return queue, True


def is_due(entry_key: str, state: dict[str, Any], now: datetime, *, cadence: timedelta = SEARCH_CADENCE) -> bool:
    """True on introduction (no prior search) or once the 7-day cadence has elapsed."""
    last = state.get("last_searches", {}).get(entry_key)
    if not isinstance(last, dict):
        return True
    last_at = _parse_iso(last.get("at"))
    if last_at is None:
        return True
    return now - last_at >= cadence


def run_weekly_tier0_search(
    capabilities: list[dict[str, Any]],
    *,
    state_path: Path | None = None,
    search_fn: Callable[[dict[str, str], list[str]], dict[str, Any]] | None = None,
    sources: list[str] | None = None,
    now: datetime | None = None,
    cadence: timedelta = SEARCH_CADENCE,
    cost_budget: float = 0.0,
) -> dict[str, Any]:
    """Run tier-0-only weekly free-model alternative search. Never raises on retryable search errors.

    Parameters
    ----------
    capabilities:
        Capability origin entries (e.g. from `gen_modules.evaluate_origin_entries()["entries"]`).
        Only entries with `effective_tier == 0` trigger search; tier 1 and 2 are always skipped.
    search_fn:
        Injectable offline/live searcher receiving `(public_query, free_sources)` and returning
        `{"candidates": [...], "negative_reason": str | None}`.
    """
    now = now or datetime.now(UTC)
    if cost_budget != 0.0:
        raise ValueError("tier0_search_requires_zero_paid_budget")
    active_sources = list(sources if sources is not None else sorted(ALLOWED_FREE_SOURCES))
    disallowed = [s for s in active_sources if s not in ALLOWED_FREE_SOURCES]
    if disallowed:
        raise ValueError(f"non_free_or_disallowed_sources:{','.join(sorted(disallowed))}")

    path = state_path or default_state_path()
    state = load_search_state(path)
    now_str = _iso(now)

    checked: list[str] = []
    skipped_tier: list[str] = []
    skipped_cadence: list[str] = []
    errors: list[dict[str, Any]] = []
    new_negative_findings: list[dict[str, Any]] = []
    queued_count = 0

    for cap in capabilities:
        if not isinstance(cap, dict):
            continue
        cap_id = str(cap.get("path") or cap.get("implementation") or cap.get("slot") or "")
        if not cap_id:
            continue
        eff_tier = cap.get("effective_tier")
        if eff_tier != 0:
            skipped_tier.append(cap_id)
            continue
        if not is_due(cap_id, state, now, cadence=cadence):
            skipped_cadence.append(cap_id)
            continue

        slot = str(cap.get("slot") or "")
        raw_query: dict[str, Any] = {
            "slot": slot,
            "capability_purpose": str(cap.get("capability_purpose") or f"open alternative for {slot}"),
        }
        if cap.get("licence_constraint"):
            raw_query["licence_constraint"] = str(cap["licence_constraint"])
        if cap.get("runtime_constraint"):
            raw_query["runtime_constraint"] = str(cap["runtime_constraint"])
        if isinstance(cap.get("extra_query_fields"), dict):
            raw_query.update(cap["extra_query_fields"])

        try:
            public_query = build_public_query(raw_query)
        except ValueError as exc:
            err = {"at": now_str, "capability": cap_id, "slot": slot, "reason": str(exc), "retryable": False}
            state["errors"].append(err)
            errors.append(err)
            continue

        checked.append(cap_id)
        if search_fn is None:
            finding = {
                "at": now_str,
                "capability": cap_id,
                "slot": slot,
                "query": public_query,
                "sources": active_sources,
                "reason": "no_search_provider_configured",
            }
            state["negative_findings"].append(finding)
            new_negative_findings.append(finding)
            state["last_searches"][cap_id] = {"at": now_str, "status": "negative", "slot": slot}
            continue

        try:
            response = search_fn(public_query, active_sources)
        except Exception as exc:  # noqa: BLE001 - retryable failure must never interrupt caller loop
            err = {
                "at": now_str,
                "capability": cap_id,
                "slot": slot,
                "reason": f"retryable_error:{type(exc).__name__}",
                "retryable": True,
            }
            state["errors"].append(err)
            errors.append(err)
            continue

        candidates = response.get("candidates") if isinstance(response, dict) else None
        if not candidates:
            reason = str(
                (response.get("negative_reason") if isinstance(response, dict) else None)
                or "no_free_alternative_found"
            )
            finding = {
                "at": now_str,
                "capability": cap_id,
                "slot": slot,
                "query": public_query,
                "sources": active_sources,
                "reason": reason,
            }
            state["negative_findings"].append(finding)
            new_negative_findings.append(finding)
            state["last_searches"][cap_id] = {"at": now_str, "status": "negative", "slot": slot}
            continue

        for cand in candidates:
            if not isinstance(cand, dict):
                continue
            src = str(cand.get("source") or "")
            if src not in ALLOWED_FREE_SOURCES:
                continue
            cid = str(cand.get("id") or "").strip()
            ver = str(cand.get("version") or "unknown").strip()
            if not cid:
                continue
            _, changed = upsert_comparison_queue(
                state["comparison_queue"],
                capability_slot=slot,
                candidate_id=cid,
                version=ver,
                source=src,
                outcome=str(cand.get("outcome") or "pending"),
                active_version=str(cap.get("version") or "local"),
                active_outcome=str(cap.get("outcome_evidence") or "pending"),
            )
            if changed:
                queued_count += 1
        state["last_searches"][cap_id] = {"at": now_str, "status": "candidates_found", "slot": slot}

    save_search_state(path, state)
    return {
        "schema": STATE_SCHEMA,
        "at": now_str,
        "state_path": str(path),
        "checked": checked,
        "skipped_tier": skipped_tier,
        "skipped_cadence": skipped_cadence,
        "queued_count": queued_count,
        "negative_findings": state["negative_findings"],
        "new_negative_findings": new_negative_findings,
        "comparison_queue": state["comparison_queue"],
        "errors": errors,
        "sources": active_sources,
    }
