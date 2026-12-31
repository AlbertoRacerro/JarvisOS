"""Policy-gated advisory AI pause proposal handoff for calculation watch (spec 522, Slice 3).

Strict authority boundary:
- This module grants ZERO cancel, kill, stop, ``SIGTERM``/``SIGKILL``, ``controlDict``, or settings
  mutation authority to any model.
- Imports NO process-signalling, subprocess, stop, or cancel helpers (enforced by static AST test).
- Inputs are sanitized structured numeric summaries ONLY; raw solver logs are excluded as an
  untrusted prompt-injection surface.
- AI calls use ``backend/app/modules/ai/execution.py::run_ai_task`` (creating an ``ai_jobs`` row)
  with free/included local capacity only (checked against ``scripts/worker_routing.py``
  ``FREE_LISTS`` / ``below_reserve`` when a control-plane pool is supplied) and skip when host
  CPU/memory pressure is critical.
- Validated ``pause_whole_job`` / ``pause_checkpoint`` proposals are handed to the single
  deterministic owner, which independently verifies policy (default: off), fresh corroborating
  deterministic evidence, pause support (delegated cgroup v2 or proven checkpoint), running state,
  and cooldown before acting.
"""

from __future__ import annotations

import importlib.util
import json
import math
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.modules.ai.contracts import AIProviderAdapter
from app.modules.ai.execution import ProviderBinding, run_ai_task
from app.modules.bluecad.cfd_pipe.calc_watch_alerts import (
    AI_ADVISORY_LABEL_IT,
    emit_pause_unsupported_watch_alert,
    sanitize_watch_text,
)

_REPO_ROOT = Path(__file__).resolve().parents[5]
_WORKER_ROUTING_MOD: Any | None = None
_DIAGNOSTICS_MOD: Any | None = None

ALLOWED_PROPOSED_ACTIONS: frozenset[str] = frozenset(
    {
        "none",
        "monitor",
        "pause_whole_job",
        "pause_checkpoint",
        "reduce_host_load",
        "review_settings_and_rerun",
    }
)
PAUSE_PROPOSED_ACTIONS: frozenset[str] = frozenset({"pause_whole_job", "pause_checkpoint"})
EXPECTED_PROPOSAL_KEYS: frozenset[str] = frozenset(
    {
        "classification",
        "confidence",
        "evidence_refs",
        "reasoning_it",
        "proposed_action",
        "advisory_only",
    }
)

# Explicit allowlist of numeric/boolean/enum keys allowed to enter the model prompt.
# Raw solver log lines and free-text error strings are NEVER included.
NUMERIC_SUMMARY_ALLOWLIST: frozenset[str] = frozenset(
    {
        "bytes_scanned",
        "lines_scanned",
        "iterations_seen",
        "last_time_value",
        "fatal_hits",
        "nonfinite_hits",
        "alpha_violations",
        "alpha_min_seen",
        "alpha_max_seen",
        "temp_clamp_events",
        "temp_max_limited_cells",
        "courant_max_seen",
        "courant_latest",
        "continuity_cumulative_max_abs",
        "delta_t_latest",
        "delta_t_peak",
        "diverging_field_count",
        "stalled_field_count",
        "signal_count",
        "critical_signal_count",
        "disk_free_bytes",
        "mem_available_ratio",
        "output_bytes",
        "heartbeat_age_s",
        "starvation_suspected",
        "cpu_utilization_ratio",
        "effective_cores",
        "active_elapsed_s",
        "paused_elapsed_s",
        "unobserved_gap_s",
        "measured_cores",
    }
)

ALLOWED_ENUM_VALUES: dict[str, frozenset[str]] = {
    "entitlement_source": frozenset({"cgroup_cpu_max", "affinity", "unavailable"}),
    "uncertainty": frozenset({"low", "medium", "high"}),
    "starvation_classification": frozenset(
        {"cpu_starvation_suspected", "io_wait_dominant", "progress_observed", "healthy", "inconclusive"}
    ),
}

# Signals that can legitimately corroborate a reversible pause proposal.
PAUSE_CORROBORATING_SIGNALS: frozenset[str] = frozenset(
    {
        "solver_fatal_or_nonfinite",
        "alpha_bound_violation",
        "temperature_clamp_active",
        "residual_divergence",
        "residual_stalled",
        "courant_spike",
        "conservation_drift",
        "dt_collapse",
        "disk_pressure",
        "memory_pressure",
        "output_pressure",
        "heartbeat_stall",
        "cpu_starvation_suspected",
    }
)


def _load_script_module(name: str, filename: str) -> Any:
    if name in sys.modules:
        return sys.modules[name]
    path = _REPO_ROOT / "scripts" / filename
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {filename} from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _worker_routing() -> Any:
    global _WORKER_ROUTING_MOD
    if _WORKER_ROUTING_MOD is None:
        _WORKER_ROUTING_MOD = _load_script_module("worker_routing", "worker_routing.py")
    return _WORKER_ROUTING_MOD


def _diagnostics() -> Any:
    global _DIAGNOSTICS_MOD
    if _DIAGNOSTICS_MOD is None:
        _DIAGNOSTICS_MOD = _load_script_module("relay_diagnostics", "relay_diagnostics.py")
    return _DIAGNOSTICS_MOD


def _is_clean_scalar(value: Any) -> bool:
    if isinstance(value, bool):
        return True
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    return False


def check_free_capacity(
    *,
    route_class: str = "local:fake",
    pool_name: str | None = None,
    pool: Any | None = None,
    now: datetime | None = None,
) -> tuple[bool, str | None]:
    """Verify the AI call uses free/included capacity only (never paid/metered or below reserve)."""
    if not isinstance(route_class, str) or (route_class != "auto" and not route_class.startswith("local:")):
        return False, "paid_or_external_route_refused"
    if pool_name is None and pool is None:
        return True, None
    wr = _worker_routing()
    resolved_name = pool_name or getattr(pool, "name", None)
    if not isinstance(resolved_name, str) or resolved_name not in wr.FREE_LISTS:
        return False, "pool_not_free_list"
    if pool is not None and wr.below_reserve(pool, now or datetime.now(UTC)):
        return False, "pool_below_reserve"
    return True, None


def build_sanitized_watch_summary(
    signal_report: dict[str, Any],
    *,
    timing: dict[str, Any] | None = None,
    starvation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a numeric/enum-only summary dictionary safe for advisory AI input.

    Any raw solver log lines, error text, file paths, or unknown keys are strictly dropped
    so untrusted log content can never enter the model prompt as a prompt-injection surface.
    """
    summary: dict[str, Any] = {}
    raw_nums = signal_report.get("numeric_summary") if isinstance(signal_report, dict) else {}
    if isinstance(raw_nums, dict):
        for key in sorted(NUMERIC_SUMMARY_ALLOWLIST):
            if key in raw_nums and _is_clean_scalar(raw_nums[key]):
                summary[key] = raw_nums[key]

    if isinstance(timing, dict):
        for key in ("active_elapsed_s", "paused_elapsed_s", "unobserved_gap_s"):
            val = timing.get(key)
            if _is_clean_scalar(val) and not isinstance(val, bool):
                summary[key] = round(float(val), 3)

    if isinstance(starvation, dict):
        src = starvation.get("entitlement_source")
        if src in ALLOWED_ENUM_VALUES["entitlement_source"]:
            summary["entitlement_source"] = src
        unc = starvation.get("uncertainty")
        if unc in ALLOWED_ENUM_VALUES["uncertainty"]:
            summary["uncertainty"] = unc
        cls = starvation.get("classification")
        if cls in ALLOWED_ENUM_VALUES["starvation_classification"]:
            summary["starvation_classification"] = cls
        for key in ("effective_cores", "measured_cores"):
            val = starvation.get(key)
            if _is_clean_scalar(val) and not isinstance(val, bool):
                summary[key] = round(float(val), 4)
        if isinstance(starvation.get("starvation_suspected"), bool):
            summary["starvation_suspected"] = starvation["starvation_suspected"]

    raw_names = signal_report.get("signal_names") if isinstance(signal_report, dict) else ()
    for sig_name in raw_names or ():
        if isinstance(sig_name, str) and sig_name in PAUSE_CORROBORATING_SIGNALS:
            summary[f"signal_{sig_name}"] = True
    return summary


def _values_match(expected: Any, actual: Any) -> bool:
    if isinstance(expected, bool) or isinstance(actual, bool):
        return type(expected) is bool and type(actual) is bool and expected is actual
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        if not (math.isfinite(float(expected)) and math.isfinite(float(actual))):
            return False
        return math.isclose(float(expected), float(actual), rel_tol=1e-6, abs_tol=1e-9)
    return type(expected) is type(actual) and expected == actual


def validate_ai_proposal(raw_text: str, input_summary: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """Strictly validate advisory AI JSON output against schema and actual input evidence."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        return None, "empty_response"
    try:
        parsed = json.loads(raw_text)
    except ValueError:
        return None, "malformed_json"
    if not isinstance(parsed, dict):
        return None, "output_not_object"
    keys = set(parsed.keys())
    if keys != EXPECTED_PROPOSAL_KEYS:
        extra = sorted(keys - EXPECTED_PROPOSAL_KEYS)
        missing = sorted(EXPECTED_PROPOSAL_KEYS - keys)
        if extra:
            return None, f"unexpected_keys:{','.join(extra)}"
        return None, f"missing_keys:{','.join(missing)}"

    advisory_only = parsed["advisory_only"]
    if type(advisory_only) is not bool or advisory_only is not True:
        return None, "advisory_only_must_be_true"

    proposed_action = parsed["proposed_action"]
    if not isinstance(proposed_action, str) or proposed_action not in ALLOWED_PROPOSED_ACTIONS:
        return None, "invalid_proposed_action"

    classification = parsed["classification"]
    if not isinstance(classification, str) or not classification.strip():
        return None, "invalid_classification"
    clean_classification = sanitize_watch_text(classification)
    if not clean_classification:
        return None, "invalid_classification"

    confidence = parsed["confidence"]
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        return None, "invalid_confidence"
    conf_float = float(confidence)
    if not math.isfinite(conf_float) or not 0.0 <= conf_float <= 1.0:
        return None, "confidence_out_of_range"

    reasoning_raw = parsed["reasoning_it"]
    if not isinstance(reasoning_raw, str) or not reasoning_raw.strip():
        return None, "invalid_reasoning_it"
    clean_reasoning = sanitize_watch_text(reasoning_raw)
    if not clean_reasoning:
        return None, "invalid_reasoning_it"

    evidence_refs = parsed["evidence_refs"]
    if not isinstance(evidence_refs, dict) or not evidence_refs:
        return None, "invalid_evidence_refs"
    for ref_key, ref_val in evidence_refs.items():
        if not isinstance(ref_key, str) or ref_key not in input_summary:
            return None, f"fabricated_evidence_key:{ref_key}"
        if not _values_match(input_summary[ref_key], ref_val):
            return None, f"mismatched_evidence_value:{ref_key}"

    return {
        "classification": clean_classification,
        "confidence": round(conf_float, 4),
        "evidence_refs": dict(evidence_refs),
        "reasoning_it": clean_reasoning,
        "proposed_action": proposed_action,
        "advisory_only": True,
        "advisory_label_it": AI_ADVISORY_LABEL_IT,
    }, None


def build_watch_prompt(sanitized_summary: dict[str, Any]) -> str:
    """Build a structured JSON-only prompt containing strictly numeric/enum facts."""
    payload = json.dumps(sanitized_summary, sort_keys=True, ensure_ascii=True, allow_nan=False)
    return (
        "Sei un valutatore consultivo per calcoli scientifici in corso. "
        "Non hai alcun potere di annullare, terminare o modificare parametri del solver.\n"
        "Analizza SOLO il seguente riepilogo numerico strutturato e rispondi esclusivamente "
        "con un singolo oggetto JSON con le chiavi esatte: "
        "classification, confidence (0..1), evidence_refs (sottoinsieme esatto delle chiavi/valori in ingresso), "
        "reasoning_it, proposed_action "
        "(none|monitor|pause_whole_job|pause_checkpoint|reduce_host_load|review_settings_and_rerun), "
        "advisory_only (true).\n"
        f"DATI_NUMERICI={payload}"
    )


def request_advisory_assessment(
    signal_report: dict[str, Any],
    *,
    timing: dict[str, Any] | None = None,
    starvation: dict[str, Any] | None = None,
    host_demand: dict[str, Any] | None = None,
    entitlement: dict[str, Any] | None = None,
    route_class: str = "local:fake",
    pool_name: str | None = None,
    pool: Any | None = None,
    adapters: dict[str, AIProviderAdapter] | None = None,
    bindings: dict[str, ProviderBinding] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run one free/included advisory watch assessment via ``run_ai_task`` with strict validation."""
    critical, pressure_reason = _diagnostics().host_pressure_critical(host_demand, entitlement)
    if critical:
        return {
            "status": "skipped_host_pressure",
            "reason": pressure_reason,
            "proposal": None,
            "ledger_id": None,
            "input_summary": {},
        }

    free_ok, free_reason = check_free_capacity(
        route_class=route_class,
        pool_name=pool_name,
        pool=pool,
        now=now,
    )
    if not free_ok:
        return {
            "status": "refused_capacity_policy",
            "reason": free_reason,
            "proposal": None,
            "ledger_id": None,
            "input_summary": {},
        }

    sanitized_summary = build_sanitized_watch_summary(
        signal_report,
        timing=timing,
        starvation=starvation,
    )
    if not sanitized_summary:
        return {
            "status": "skipped_empty_summary",
            "reason": "no_sanitized_numeric_evidence",
            "proposal": None,
            "ledger_id": None,
            "input_summary": {},
        }

    prompt = build_watch_prompt(sanitized_summary)
    outcome = run_ai_task(
        user_prompt=prompt,
        task_kind="synthesis",
        route_class=route_class,
        adapters=adapters,
        bindings=bindings,
    )
    if outcome.status != "success" or outcome.response is None:
        return {
            "status": "provider_error",
            "reason": outcome.error_type or outcome.status,
            "proposal": None,
            "ledger_id": outcome.ledger_id,
            "input_summary": sanitized_summary,
        }

    proposal, validation_error = validate_ai_proposal(outcome.response.text or "", sanitized_summary)
    if proposal is None:
        return {
            "status": "rejected",
            "reason": validation_error,
            "proposal": None,
            "ledger_id": outcome.ledger_id,
            "input_summary": sanitized_summary,
        }
    return {
        "status": "validated",
        "reason": None,
        "proposal": proposal,
        "ledger_id": outcome.ledger_id,
        "input_summary": sanitized_summary,
    }


def _fresh_corroborating_signals(
    fresh_signal_report: dict[str, Any],
    proposal: dict[str, Any],
) -> list[str]:
    """Return active deterministic signals that corroborate a pause proposal right now.

    Requires ``proposal["evidence_refs"]`` to be non-empty, re-validates every cited key/value
    against ``fresh_signal_report`` (allowlisted ``numeric_summary`` fields and active ``signal_*``
    flags), and requires at least one cited corroborating signal to remain active.
    """
    evidence_refs = proposal.get("evidence_refs")
    if not isinstance(evidence_refs, dict) or not evidence_refs:
        return []
    fresh_summary = build_sanitized_watch_summary(fresh_signal_report)
    for ref_key, ref_val in evidence_refs.items():
        if not isinstance(ref_key, str) or ref_key not in fresh_summary:
            return []
        if not _values_match(fresh_summary[ref_key], ref_val):
            return []
    raw_names = fresh_signal_report.get("signal_names") if isinstance(fresh_signal_report, dict) else ()
    fresh_names = {
        str(name)
        for name in (raw_names or ())
        if isinstance(name, str) and name in PAUSE_CORROBORATING_SIGNALS
    }
    referenced_signals = {
        key.removeprefix("signal_")
        for key, val in evidence_refs.items()
        if isinstance(key, str) and key.startswith("signal_") and val is True
    }
    if not fresh_names or not referenced_signals:
        return []
    return sorted(fresh_names & referenced_signals)


def deliver_proposal_to_owner(
    proposal: dict[str, Any],
    *,
    run_id: str,
    run_state: str,
    fresh_signal_report: dict[str, Any],
    ai_pause_policy: str = "off",
    cooldown_elapsed: bool = True,
    whole_job_pauser: Callable[[], dict[str, Any]] | None = None,
    checkpoint_pauser: Callable[[], dict[str, Any]] | None = None,
    checkpoint_available: bool = False,
    timing: dict[str, Any] | None = None,
    notifier: Any | None = None,
    notify_sender: Callable[[str], str | None] | None = None,
    notify_log: Callable[[str], None] | None = None,
    bot: dict[str, str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Single deterministic owner gate for validated advisory AI proposals.

    Independently verifies:
    1. Explicit policy enables AI-proposed reversible pause (default ``"off"`` / record-only).
    2. Fresh deterministic evidence still corroborates the proposal.
    3. Run state is ``"running"`` and pause-resume cooldown has elapsed.
    4. Pause support passes (delegated cgroup v2 or proven checkpoint); on refusal, leaves the run
       running untouched and emits the explicit safe unsupported Italian Slack alert.
    """
    action = str(proposal.get("proposed_action") or "none")
    if proposal.get("advisory_only") is not True or action not in ALLOWED_PROPOSED_ACTIONS:
        return {
            "decision": "refused",
            "reason": "invalid_proposal",
            "proposed_action": action,
            "pause_executed": False,
            "pause_unsupported_reason": None,
            "alert_sent": False,
        }

    if action not in PAUSE_PROPOSED_ACTIONS:
        return {
            "decision": "advisory_recorded",
            "reason": None,
            "proposed_action": action,
            "pause_executed": False,
            "pause_unsupported_reason": None,
            "alert_sent": False,
        }

    # Gate 1: Explicit policy (default off / record-only).
    if ai_pause_policy != "allow_reversible_pause":
        return {
            "decision": "policy_off",
            "reason": "ai_pause_policy_disabled",
            "proposed_action": action,
            "pause_executed": False,
            "pause_unsupported_reason": None,
            "alert_sent": False,
        }

    # Gate 2: Fresh deterministic evidence corroboration.
    corroborating = _fresh_corroborating_signals(fresh_signal_report, proposal)
    if not corroborating:
        return {
            "decision": "refused",
            "reason": "stale_or_uncorroborated_evidence",
            "proposed_action": action,
            "pause_executed": False,
            "pause_unsupported_reason": None,
            "alert_sent": False,
        }

    # Gate 3: State is running and cooldown elapsed.
    if run_state != "running":
        return {
            "decision": "refused",
            "reason": "not_running",
            "proposed_action": action,
            "corroborating_signals": corroborating,
            "pause_executed": False,
            "pause_unsupported_reason": None,
            "alert_sent": False,
        }
    if not cooldown_elapsed:
        return {
            "decision": "refused",
            "reason": "cooldown_active",
            "proposed_action": action,
            "corroborating_signals": corroborating,
            "pause_executed": False,
            "pause_unsupported_reason": None,
            "alert_sent": False,
        }

    # Gate 4: Verified pause support (delegated cgroup v2 or proven checkpoint).
    if action == "pause_whole_job":
        result = whole_job_pauser() if whole_job_pauser is not None else {
            "paused": False,
            "frozen_confirmed": False,
            "pause_unsupported_reason": "cgroup_v2_not_delegated",
        }
        if bool(result.get("paused")) and bool(result.get("frozen_confirmed")):
            return {
                "decision": "executed",
                "reason": None,
                "proposed_action": action,
                "pause_method": result.get("pause_method") or "cgroup_v2",
                "corroborating_signals": corroborating,
                "pause_executed": True,
                "pause_unsupported_reason": None,
                "alert_sent": bool(result.get("alert_sent")),
            }
        unsupported_reason = str(result.get("pause_unsupported_reason") or "cgroup_v2_not_delegated")
        # If the pauser already emitted an alert (e.g. relay_jobs.pause_whole_job), avoid double posting.
        if result.get("alert_sent"):
            alert_sent = True
        else:
            alert = emit_pause_unsupported_watch_alert(
                run_id=run_id,
                reason_code=unsupported_reason,
                reason_it="pausa dell'intero albero via cgroup v2 delegato non disponibile o non confermata",
                timing=timing,
                numeric_summary=fresh_signal_report.get("numeric_summary"),
                checkpoint_available=checkpoint_available,
                notifier=notifier,
                notify_sender=notify_sender,
                notify_log=notify_log,
                bot=bot,
                now=now,
            )
            alert_sent = bool(alert.get("sent"))
        return {
            "decision": "refused",
            "reason": "pause_unsupported",
            "proposed_action": action,
            "corroborating_signals": corroborating,
            "pause_executed": False,
            "pause_unsupported_reason": unsupported_reason,
            "alert_sent": alert_sent,
        }

    # action == "pause_checkpoint"
    if not checkpoint_available or checkpoint_pauser is None:
        alert = emit_pause_unsupported_watch_alert(
            run_id=run_id,
            reason_code="checkpoint_unsupported",
            reason_it="pausa cooperativa tramite checkpoint non dimostrata o non disponibile per questo solver",
            timing=timing,
            numeric_summary=fresh_signal_report.get("numeric_summary"),
            checkpoint_available=False,
            notifier=notifier,
            notify_sender=notify_sender,
            notify_log=notify_log,
            bot=bot,
            now=now,
        )
        return {
            "decision": "refused",
            "reason": "pause_unsupported",
            "proposed_action": action,
            "corroborating_signals": corroborating,
            "pause_executed": False,
            "pause_unsupported_reason": "checkpoint_unsupported",
            "alert_sent": bool(alert.get("sent")),
        }

    result = checkpoint_pauser()
    if bool(result.get("paused")):
        return {
            "decision": "executed",
            "reason": None,
            "proposed_action": action,
            "pause_method": result.get("pause_method") or "checkpoint",
            "corroborating_signals": corroborating,
            "pause_executed": True,
            "pause_unsupported_reason": None,
            "alert_sent": bool(result.get("alert_sent")),
        }
    unsupported_reason = str(result.get("pause_unsupported_reason") or "checkpoint_unsupported")
    if result.get("alert_sent"):
        alert_sent = True
    else:
        alert = emit_pause_unsupported_watch_alert(
            run_id=run_id,
            reason_code=unsupported_reason,
            reason_it="pausa cooperativa tramite checkpoint rifiutata dal controllore deterministico",
            timing=timing,
            numeric_summary=fresh_signal_report.get("numeric_summary"),
            checkpoint_available=checkpoint_available,
            notifier=notifier,
            notify_sender=notify_sender,
            notify_log=notify_log,
            bot=bot,
            now=now,
        )
        alert_sent = bool(alert.get("sent"))
    return {
        "decision": "refused",
        "reason": "pause_unsupported",
        "proposed_action": action,
        "corroborating_signals": corroborating,
        "pause_executed": False,
        "pause_unsupported_reason": unsupported_reason,
        "alert_sent": alert_sent,
    }
