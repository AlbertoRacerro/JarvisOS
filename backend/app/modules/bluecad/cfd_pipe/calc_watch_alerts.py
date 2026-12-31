"""Sanitized plain-Italian Slack alerts for calculation watch (spec 522, Slice 3).

Routes all alerts through ``scripts/relay_continuity_notify.py::Notifier`` without modifying
that file. Respects Spec 490 ``PAGER_EVENTS`` / ``QUIET_EVENTS`` semantics, splits messages
cleanly past Slack's 40,000-character limit via ``message_parts``, and scrubs secrets,
absolute paths, IPv4 addresses, and Slack markup before delivery.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[5]
_NOTIFY_MOD: Any | None = None

_BEARER_RE = re.compile(r"(?i)\bBearer\s*[:=]?\s*[A-Za-z0-9._~+/=-]+")
_TOKEN_PREFIX_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|"
    r"AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]*)"
)
_PEM_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:.*?-----END [A-Z ]*PRIVATE KEY-----|.*)",
    re.DOTALL,
)
_SECRET_ASSIGN_RE = re.compile(
    r"(?i)\b(?:api[_ -]?key|apikey|access[_ -]?token|refresh[_ -]?token|token|password|passwd|secret(?:_key)?|"
    r"private_key|authorization|bearer)\s*[:=]\s*(?:\"(?:[^\"\\]|\\.)*\"?|'(?:[^'\\]|\\.)*'?|[^\s,;'\"]+)"
)
_PATH_TEXT_RE = re.compile(
    r"(?:[A-Za-z]:[\\/][^\s'\"]+|\\\\[^\s'\"]+|"
    r"(?<![A-Za-z0-9._-])/(?:[^\s'\"/]+/)+[^\s'\"]*|"
    r"(?<![A-Za-z0-9._-])/[A-Za-z0-9._-]+(?![A-Za-z0-9._/-]))"
)
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

AI_ADVISORY_LABEL_IT = "valutazione automatica consultiva — non annulla il calcolo"

# Explicit Spec 490 pager vs quiet classification for calculation-watch events.
WATCH_PAGER_EVENTS: frozenset[str] = frozenset(
    {
        "watch_critical",
        "watch_pause_executed",
        "watch_pause_unsupported",
        "watch_ownership_anomaly",
    }
)
WATCH_QUIET_EVENTS: frozenset[str] = frozenset(
    {
        "watch_warning",
        "watch_digest",
        "watch_healthy",
        "watch_ai_advisory",
    }
)


def _load_notify_module() -> Any:
    global _NOTIFY_MOD
    if _NOTIFY_MOD is not None:
        return _NOTIFY_MOD
    if "relay_continuity_notify" in sys.modules:
        _NOTIFY_MOD = sys.modules["relay_continuity_notify"]
        return _NOTIFY_MOD
    notify_path = _REPO_ROOT / "scripts" / "relay_continuity_notify.py"
    spec = importlib.util.spec_from_file_location("relay_continuity_notify", notify_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load relay_continuity_notify from {notify_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["relay_continuity_notify"] = module
    spec.loader.exec_module(module)
    _NOTIFY_MOD = module
    return module


def notify_event_classification() -> dict[str, frozenset[str]]:
    """Expose upstream Spec 490 pager/quiet sets alongside watch event classification."""
    notify_mod = _load_notify_module()
    return {
        "upstream_pager_events": notify_mod.PAGER_EVENTS,
        "upstream_quiet_events": notify_mod.QUIET_EVENTS,
        "watch_pager_events": WATCH_PAGER_EVENTS,
        "watch_quiet_events": WATCH_QUIET_EVENTS,
    }


def is_pager_watch_event(watch_event: str) -> bool:
    """True when the watch event must page immediately instead of going to the quiet digest."""
    return watch_event in WATCH_PAGER_EVENTS


def sanitize_watch_text(value: Any) -> str:
    """Scrub secrets, absolute paths, IPv4 addresses, control characters, and Slack markup."""
    text = str(value or "")
    text = _CONTROL_RE.sub("", text)
    text = _PEM_RE.sub("[redacted]", text)
    text = _BEARER_RE.sub("Bearer [redacted]", text)
    text = _TOKEN_PREFIX_RE.sub("[redacted]", text)
    text = _SECRET_ASSIGN_RE.sub("[redacted]", text)
    text = _PATH_TEXT_RE.sub("<path>", text)
    text = _IPV4_RE.sub("<ip>", text)
    text = text.replace("<", "‹").replace(">", "›").replace("@", "(at)").replace("\r", " ").replace("\n", " ")
    return " ".join(text.split())


def split_alert_parts(text: str) -> list[str]:
    """Split text using ``relay_continuity_notify.message_parts`` (Slack 40,000-char API rule)."""
    return list(_load_notify_module().message_parts(text))


def _fmt_seconds(value: Any) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value:g}s"
    return "n/d"


def _fmt_num(value: Any) -> str:
    if isinstance(value, bool):
        return "sì" if value else "no"
    if isinstance(value, float):
        return f"{value:.6g}"
    if isinstance(value, int):
        return str(value)
    return sanitize_watch_text(value) if value is not None else "n/d"


def format_watch_alert_it(
    *,
    run_id: str,
    watch_event: str,
    title_it: str,
    status_it: str,
    signals: list[dict[str, Any]] | None = None,
    timing: dict[str, Any] | None = None,
    numeric_summary: dict[str, Any] | None = None,
    starvation: dict[str, Any] | None = None,
    ai_proposal: dict[str, Any] | None = None,
    action_taken_it: str | None = None,
    recovery_options_it: list[str] | None = None,
) -> str:
    """Compose a sanitized plain-Italian calculation-watch alert with evidence and recovery options."""
    safe_id = sanitize_watch_text(run_id) or "run"
    safe_title = sanitize_watch_text(title_it) or "Sorveglianza calcolo"
    safe_status = sanitize_watch_text(status_it) or "osservato"
    lines = [
        f"[{safe_title}] ({safe_id}) — Stato: {safe_status}",
    ]

    what_parts: list[str] = []
    for sig in signals or ():
        if isinstance(sig, dict):
            name = sanitize_watch_text(sig.get("name"))
            desc = sanitize_watch_text(sig.get("summary_it"))
            sev = sanitize_watch_text(sig.get("severity") or "info")
            what_parts.append(f"- {name} ({sev}): {desc}")
    if what_parts:
        lines.append("Cosa succede:")
        lines.extend(what_parts)
    else:
        lines.append("Cosa succede: nessuna anomalia deterministica attiva.")

    if isinstance(ai_proposal, dict):
        cls = sanitize_watch_text(ai_proposal.get("classification") or "n/d")
        action = sanitize_watch_text(ai_proposal.get("proposed_action") or "none")
        reasoning = sanitize_watch_text(ai_proposal.get("reasoning_it") or "")
        conf = ai_proposal.get("confidence")
        conf_txt = f"{float(conf):.2f}" if isinstance(conf, (int, float)) and not isinstance(conf, bool) else "n/d"
        lines.append(
            f"Nota AI ({AI_ADVISORY_LABEL_IT}): classificazione={cls}, confidenza={conf_txt}, "
            f"azione_proposta={action}. {reasoning}".strip()
        )

    lines.append("Prove misurate:")
    if isinstance(timing, dict):
        lines.append(
            f"- Tempi: attivo {_fmt_seconds(timing.get('active_elapsed_s'))}, "
            f"in pausa {_fmt_seconds(timing.get('paused_elapsed_s'))}, "
            f"non osservato {_fmt_seconds(timing.get('unobserved_gap_s'))}"
        )
    if isinstance(numeric_summary, dict):
        evidence_bits = []
        for key in (
            "iterations_seen",
            "last_time_value",
            "bytes_scanned",
            "courant_max_seen",
            "delta_t_latest",
            "alpha_min_seen",
            "alpha_max_seen",
            "temp_clamp_events",
            "continuity_cumulative_max_abs",
            "disk_free_bytes",
            "mem_available_ratio",
            "output_bytes",
            "heartbeat_age_s",
        ):
            if numeric_summary.get(key) is not None:
                evidence_bits.append(f"{key}={_fmt_num(numeric_summary[key])}")
        if evidence_bits:
            lines.append("- Indicatori: " + ", ".join(evidence_bits))
    if isinstance(starvation, dict):
        lines.append(
            f"- CPU: classificazione={sanitize_watch_text(starvation.get('classification'))}, "
            f"entitlement_source={sanitize_watch_text(starvation.get('entitlement_source'))}, "
            f"effective_cores={_fmt_num(starvation.get('effective_cores'))}, "
            f"measured_cores={_fmt_num(starvation.get('measured_cores'))}, "
            f"uncertainty={sanitize_watch_text(starvation.get('uncertainty'))}"
        )

    action_txt = sanitize_watch_text(
        action_taken_it
        or (
            "Nessuna interruzione automatica: osservazione attiva senza modificare il calcolo."
            if watch_event != "watch_pause_executed"
            else "Pausa reversibile verificata eseguita dal controllore deterministico."
        )
    )
    lines.append(f"Azione già presa: {action_txt}")

    options = recovery_options_it or [
        "Verificare gli indicatori misurati e lasciare proseguire il calcolo in osservazione.",
        "Richiedere una pausa reversibile (cgroup v2 delegato o checkpoint dimostrato, se supportati).",
        "Solo se necessario, eseguire un Arresto esplicito dell'utente (Stop) tramite il proprietario verificato.",
    ]
    lines.append("Opzioni di recupero:")
    for idx, opt in enumerate(options, start=1):
        lines.append(f"{idx}. {sanitize_watch_text(opt)}")
    return "\n".join(lines)


def build_kind(watch_event: str, run_id: str, detail: str = "") -> str:
    """Build a ``relay_continuity_notify`` kind prefix (``alert|...`` pages with ``mention_urgent``)."""
    prefix = "alert" if is_pager_watch_event(watch_event) else "digest"
    safe_event = re.sub(r"[^A-Za-z0-9._-]", "_", str(watch_event))
    safe_run = re.sub(r"[^A-Za-z0-9._-]", "_", str(run_id))
    safe_detail = re.sub(r"[^A-Za-z0-9._-]", "_", str(detail)) if detail else "summary"
    return f"{prefix}|{safe_event}|{safe_run}|{safe_detail}"


def emit_watch_alert(
    *,
    run_id: str,
    watch_event: str,
    text: str,
    detail: str = "",
    notifier: Any | None = None,
    notify_sender: Callable[[str], str | None] | None = None,
    notify_log: Callable[[str], None] | None = None,
    bot: dict[str, str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Deliver a sanitized Italian alert through ``relay_continuity_notify.Notifier``."""
    if watch_event not in WATCH_PAGER_EVENTS and watch_event not in WATCH_QUIET_EVENTS:
        raise ValueError(f"unclassified watch_event {watch_event!r}")
    notify_mod = _load_notify_module()
    kind = build_kind(watch_event, run_id, detail)
    pager = is_pager_watch_event(watch_event)
    payload_text = notify_mod.mention_urgent(kind, text, bot) if pager else text

    active_notifier = notifier
    if active_notifier is None and notify_sender is not None:
        state: dict[str, Any] = {"notify": {"sent": {}, "window": []}}
        active_notifier = notify_mod.Notifier(
            state,
            sender=notify_sender,
            log=notify_log or (lambda _msg: None),
        )
    if active_notifier is None:
        return {
            "sent": False,
            "kind": kind,
            "pager": pager,
            "text": payload_text,
            "parts_count": len(notify_mod.message_parts(payload_text)),
        }
    try:
        sent = bool(active_notifier.send_text(kind, payload_text, now or datetime.now(UTC)))
    except Exception:  # noqa: BLE001 - Slack delivery failures must never disturb live compute
        sent = False
    return {
        "sent": sent,
        "kind": kind,
        "pager": pager,
        "text": payload_text,
        "parts_count": len(notify_mod.message_parts(payload_text)),
    }


def emit_pause_unsupported_watch_alert(
    *,
    run_id: str,
    reason_code: str,
    reason_it: str,
    timing: dict[str, Any] | None = None,
    numeric_summary: dict[str, Any] | None = None,
    checkpoint_available: bool = False,
    notifier: Any | None = None,
    notify_sender: Callable[[str], str | None] | None = None,
    notify_log: Callable[[str], None] | None = None,
    bot: dict[str, str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Emit the explicit safe Italian alert when whole-job or checkpoint pause is refused."""
    checkpoint_option = (
        "Usare la pausa cooperativa tramite checkpoint verificato (supportata per questo solver)."
        if checkpoint_available
        else "Pausa cooperativa tramite checkpoint non disponibile o non ancora dimostrata per questo solver."
    )
    text = format_watch_alert_it(
        run_id=run_id,
        watch_event="watch_pause_unsupported",
        title_it="Pausa sicura non supportata",
        status_it="calcolo lasciato attivo senza interruzione",
        timing=timing,
        numeric_summary=numeric_summary,
        action_taken_it=(
            f"Pausa rifiutata in sicurezza ({sanitize_watch_text(reason_it)}; codice: "
            f"{sanitize_watch_text(reason_code)}). Nessun segnale inviato; nessun fallback di scansione "
            "procfs o pidfd né escalation dei privilegi."
        ),
        recovery_options_it=[
            checkpoint_option,
            "Continuare l'osservazione del calcolo attivo senza intervenire.",
            "Eseguire un Arresto esplicito dell'utente (Stop) tramite il proprietario verificato.",
        ],
    )
    return emit_watch_alert(
        run_id=run_id,
        watch_event="watch_pause_unsupported",
        text=text,
        detail=reason_code,
        notifier=notifier,
        notify_sender=notify_sender,
        notify_log=notify_log,
        bot=bot,
        now=now,
    )
