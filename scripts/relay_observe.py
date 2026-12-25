#!/usr/bin/env python3
"""Read-only semantic view of the spec 201 mission owner (spec 205).

One adapter derives a snapshot of what the owner is doing from its authoritative durable state (mission
definitions and stores, `roadmap.json`, `STOP`, the owner lock and the latest Relay turn state). The host-side
`relay_continuity.py watch` loop turns it into an Italian Slack digest and edge-triggered incident alerts; the
`follow` command renders the live turn stream in a terminal. Nothing here takes a lock, writes owner, mission or
Relay state, or calls a provider. GitHub activity is never read as evidence that the owner is alive.

Standard library only.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import importlib.util
import json
import os
import re
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_RC_PATH = Path(__file__).resolve().parent / "relay_continuity.py"
if "relay_continuity" in sys.modules:
    rc = sys.modules["relay_continuity"]
else:
    _spec = importlib.util.spec_from_file_location("relay_continuity", _RC_PATH)
    assert _spec and _spec.loader
    rc = importlib.util.module_from_spec(_spec)
    sys.modules["relay_continuity"] = rc
    _spec.loader.exec_module(rc)
devctx = rc.devctx

STATES = ("running", "queued", "checkpointed", "verified_complete", "held", "paused", "waiting", "idle", "stopped",
          "unknown")
REPO_URL = "https://github.com/AlbertoRacerro/JarvisOS"
WAIT_ALERT_AFTER = timedelta(hours=6)  # a provider/CI wait becomes an incident only when prolonged
MAX_MESSAGE = 3500

REASON_IT = {
    "effects_uncertain": "un'operazione interrotta potrebbe aver avuto effetti esterni incerti",
    "auth_failure": "errore di autenticazione o permessi del provider",
    "no_provider_available": "nessun provider disponibile da troppo tempo",
    "wait_exceeded": "attesa oltre il limite",
    "task_blocked": "l'agente ha dichiarato il compito bloccato",
    "task_check_failed": "la verifica indipendente del compito non è soddisfatta",
    "task_report_unverified": "l'esito dichiarato dall'agente non è verificabile",
    "permissions_changed": "i permessi di Relay sono cambiati",
    "state_corrupt": "stato del supervisore illeggibile",
    "coordinator_blocked": "il coordinatore ha dichiarato un blocco (RELAY_STATUS blocked)",
    "job_wait": "in attesa dei job registrati; ripresa automatica al loro termine",
    "jobs_ready": "job conclusi; il coordinatore riprende al prossimo controllo del supervisor",
    "jobs_recoverable": "job conclusi con errore recuperabile dal coordinatore; ripresa automatica",
    "job_observation_uncertain": "stato dei job incerto; conservare le evidenze e non duplicare i calcoli",
    "no_progress": "tre cicli senza progressi sui branch remoti",
    "maintainer_stop": "fermata dal maintainer",
    "cycle_cancelled": "ciclo annullato",
    "repl_active": "una sessione REPL interattiva è attiva sul repository",
    "live_work": "c'è lavoro attivo di un altro processo sul repository",
}


# ---------------------------------------------------------------------------
# Bounded, scrubbed text


_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
# Any scheme link, `www.` host or bare domain on a common TLD: Slack would render or auto-link them.
_URL_RE = re.compile(r"(?i)\b(?:[a-z][a-z0-9+.-]{1,15}://\S*|(?:mailto|tel|slack|file):\S+|www\.\S+"
                     r"|(?:[a-z0-9-]+\.)+(?:com|net|org|io|dev|app|ai|co|me|info|biz|xyz|sh|gg|ly|so|site|online|link"
                     r"|cloud|tech|example|eu|us|uk|de|it|fr|ru|cn)\b(?:[/?#]\S*)?)")
_PATH_RE = re.compile(r"(?<![\w.~])(?:~|/(?:home|mnt|root|etc|tmp|run|var|proc))/\S*")
_SLACK_ESCAPES = (("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"))
# All-letter SHAs exist; exempt ordinary Italian words that happen to use only hex letters.
_MACHINE_RE = re.compile(r"(?i)\b(?!(?:accadde|decadde)\b)[0-9a-f]{7,}\b|\b[mj]-20\d\d\w*|\bL20\d\d\w*|`|"
                         r"(?<!\w)(?:[a-z_][\w.-]*[/\\])+[\w.-]+|(?<!\w)/(?:[\w.-]+/)*[a-z_][\w.-]*|"
                         r"\b[\w-]+\.(?:py|mjs|js|tsx?|json|md|toml|ya?ml|sh|ps1|cmd|log)\b")
_ISSUE_REF_RE = re.compile(r"(?<!\w)#\d{1,6}\b")


def machine_marker(text: str) -> bool:
    """Whether text contains a machine reference unsuitable for a maintainer update."""
    return bool(_MACHINE_RE.search(text))


def clean(text: Any, limit: int = 240) -> str | None:
    """Agent-written text made safe for an outbound message: one line, no control characters, links, host paths
    or Slack markup, bounded. None when it is empty or looks like it carries a secret."""
    if not isinstance(text, str):
        return None
    value = re.sub(re.escape(REPO_URL) + r"/(?:issues|pull)/(\d{1,6})\b\S*", r"#\1", _CTRL_RE.sub(" ", text))
    value = _PATH_RE.sub("[path]", _URL_RE.sub("[link]", value))
    for raw, escaped in _SLACK_ESCAPES:  # no `<!channel>`, `<@U…>` or `<url|label>` markup survives
        value = value.replace(raw, escaped)
    value = re.sub(r"\s+", " ", value).strip()
    if not value or devctx.find_secret(value):
        return None
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def links(text: str) -> str:
    """`#123` references in an already cleaned text become links to this repository's issues/PRs."""
    return re.sub(r"(?<![\w/&])#(\d{1,6})\b", lambda m: f"<{REPO_URL}/issues/{m.group(1)}|#{m.group(1)}>", text)


# ---------------------------------------------------------------------------
# Owner liveness without touching its lock


def owner_alive(lock_path: Path, proc_locks: Path = Path("/proc/locks")) -> bool | None:
    """Whether some process holds the owner's flock, read from the kernel lock table (never by locking).
    None when the table is unreadable."""
    try:
        st = lock_path.stat()
    except FileNotFoundError:
        return False
    except OSError:
        return None
    try:
        table = proc_locks.read_text()
    except OSError:
        return None
    ident = f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino}"
    for line in table.splitlines():
        parts = line.split()
        if "FLOCK" in parts and "->" not in parts and any(p.lower() == ident for p in parts):
            return True
    return False


# ---------------------------------------------------------------------------
# Snapshot


def _turn_state(repo: Path, session: str | None) -> dict[str, Any]:
    turn = rc.last_turn_dir(repo / ".agent-relay" / "sessions" / session) if session else None
    if turn is None:
        return {}
    try:
        data = json.loads((turn / "state.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"turn": turn.name, "running": True}
    except (OSError, json.JSONDecodeError):
        return {"turn": turn.name}
    out = {"turn": turn.name, "status": data.get("status") if data.get("status") in ("continue", "propose_done",
                                                                                     "blocked") else None,
           "at": data.get("captured_at") if isinstance(data.get("captured_at"), str) else None,
           "reason": clean(data.get("reason")), "next_step": clean(data.get("next_step"))}
    verification = data.get("verification") if isinstance(data.get("verification"), list) else []
    out["verification"] = [v for v in (clean(x, 160) for x in verification[:3]) if v]
    return out


def live_session(repo: Path, state: dict[str, Any] | None) -> str | None:
    """The session of the mission's current attempt: the chain head, or, before the first turn of an attempt is
    recorded, the newest session whose last turn prompt carries the pending attempt's nonce."""
    state = state or {}
    nonce = (state.get("pending") or {}).get("nonce")
    sessions = repo / ".agent-relay" / "sessions"
    if isinstance(nonce, str) and sessions.is_dir():
        for session in sorted((p for p in sessions.iterdir() if p.is_dir()), reverse=True)[:20]:
            if session.name == state.get("head_session"):
                break
            turn = rc.last_turn_dir(session)
            try:
                with open(turn / "prompt.md", encoding="utf-8", errors="replace") as handle:  # type: ignore[operator]
                    if nonce in handle.read(8192):
                        return session.name
            except (OSError, TypeError):
                continue
    return state.get("head_session")


ROADMAP_LABEL = "sviluppo autonomo di JarvisOS dalla coda delle specifiche"


def _task_label(text: Any) -> str | None:
    if isinstance(text, str) and re.match(r"Roadmap continuation cycle \d+", text):
        return ROADMAP_LABEL
    first = text.split("\n", 1)[0] if isinstance(text, str) else None
    return clean(first, 200)


def _ledger(repo: Path) -> list[dict[str, Any]]:
    try:
        return devctx.read_ledger(devctx.default_env(repo))
    except Exception:  # noqa: BLE001 - the ledger only enriches the summary
        return []


def parse_open_questions(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Extract unsettled structured maintainer questions and their bounded, cleaned choices from the ledger."""
    still_open = set(devctx.open_question_ids(entries))
    result = []
    for entry in entries:
        qid = entry.get("id")
        if entry.get("kind") != "question" or qid not in still_open:
            continue
        prompt_lines = []
        options = []
        misleading = False
        for line in str(entry.get("text") or "").splitlines():
            line_str = line.strip()
            if not line_str:
                continue
            match = re.match(r"^\s*(\d+)[.)]\s+(.+?)\s*$", line)
            if not match:
                if not options:
                    if devctx.has_inline_alternatives_in_prompt(line_str):
                        misleading = True
                    prompt_lines.append(line_str)
                else:
                    misleading = True
                continue
            body = match.group(2).strip()
            if devctx.has_inline_alternatives_in_body(body):
                misleading = True
            recommended = bool(re.match(r"^\((?:consigliata|recommended)\)\s*", body, re.IGNORECASE))
            body = re.sub(r"^\((?:consigliata|recommended)\)\s*", "", body, flags=re.IGNORECASE)
            parts = re.split(r"\s+—\s+|\s+(?:--|-)\s+(?=(?:conseguenza|consequence)\s*:)", body, maxsplit=1, flags=re.IGNORECASE)
            consequence = re.sub(r"^(?:conseguenza|consequence)\s*:\s*", "", parts[1], flags=re.IGNORECASE) if len(parts) > 1 else ""
            options.append({"index": int(match.group(1)), "label": clean(parts[0], 200),
                            "recommended": recommended, "consequence": clean(consequence, 240)})
        if misleading:
            options = []
        prompt = clean(" ".join(prompt_lines), 1200) if options else clean(str(entry.get("text") or ""), 1200)
        result.append({"id": qid, "at": entry.get("ts"), "prompt": prompt or "",
                       "options": options})
    return result


def question_text(question: dict[str, Any]) -> str:
    """The same bounded question and choices exposed to the Jarvis UI, in ledger order."""
    lines = [question.get("prompt") or "Domanda per te:"]
    for option in question.get("options") or []:
        label = option.get("label") or "opzione"
        mark = " (consigliata)" if option.get("recommended") else ""
        consequence = option.get("consequence") or "non specificata"
        lines.append(f"{option['index']}. {label}{mark} — conseguenza: {consequence}")
    lines.append("Puoi rispondere qui in testo libero, nel thread di questa domanda.")
    return "\n".join(lines)


def record_answer(root: Path, repo: Path, question_id: str, answer: str, *, source: str,
                  author: str) -> dict[str, Any]:
    """Serialize a UI or Slack answer with roadmap changes and recheck the open question."""
    if devctx.find_secret(answer):
        return {"state": "refused", "reason": "secret_detected"}
    lock = rc.roadmap_lock(root, wait=5.0)
    if lock is None:
        return {"state": "refused", "reason": "roadmap_busy"}
    try:
        env = devctx.default_env(repo)
        if not any(q["id"] == question_id for q in parse_open_questions(devctx.read_ledger(env))):
            return {"state": "refused", "reason": "question_not_open"}
        entry = devctx.make_entry(env, "decision", f"Maintainer answer to question {question_id} (via {source}): {answer}",
                                  status="accepted", supersedes=[question_id], author=author)
        devctx.append_entry(env, entry)
        road = rc.load_roadmap(root)
        if (road and not road.get("corrupt") and road.get("paused") in ("coordinator_blocked", "no_progress")
                and not road.get("hostops_wait") and not road.get("job_wait")):
            road.update(paused=None, paused_at=None, no_progress=0)
            rc.write_json_atomic(rc.roadmap_path(root), road)
            rc.missions_journal(root, {"event": "roadmap_question_answered", "at": rc.iso(rc.now_utc()),
                                       "question_id": question_id})
        return {"state": "ok", "decision_id": entry["id"], "question_id": question_id}
    finally:
        lock.release()


def _latest(entries: list[dict[str, Any]], kinds: tuple[str, ...], since: str | None) -> str | None:
    for entry in reversed(entries):
        if entry.get("kind") in kinds and (not since or str(entry.get("ts") or "") >= since):
            return clean(entry.get("text"), 220)
    return None


def _maintainer_update(entries: list[dict[str, Any]], since: str | None) -> tuple[str | None, str | None]:
    eligible = (e for e in entries if e.get("kind") == "note" and (e.get("refs") or {}).get("lane") == "maintainer"
                and (not since or str(e.get("ts") or "") >= since))
    latest = max(eligible, key=lambda e: str(e.get("ts") or ""), default=None)
    raw = latest.get("text") if latest else None
    if not isinstance(raw, str) or machine_marker(raw) or _ISSUE_REF_RE.search(raw):
        return None, None
    parts = re.split(r"\s+Prossimo:\s*", raw, maxsplit=1)
    update = clean(parts[0])
    next_step = clean(parts[1]) if len(parts) == 2 else None
    return update, next_step


def _session_start(item: dict[str, Any] | None) -> str | None:
    session = item.get("session") if item else None
    if isinstance(session, str) and (match := re.match(r"^(\d{8})-(\d{6})-", session)):
        try:
            return rc.iso(datetime.strptime("".join(match.groups()), "%Y%m%d%H%M%S").replace(tzinfo=rc.UTC))
        except ValueError:
            pass
    return item.get("at") if item else None


def snapshot(root: Path, repo: Path, now: datetime, *, alive: Callable[[Path], bool | None] = owner_alive,
             ledger: Callable[[Path], list[dict[str, Any]]] = _ledger) -> dict[str, Any]:
    """The owner's current semantic state. Every field derives from durable owner state, never from GitHub."""
    stop_path = root / "STOP"
    stop = stop_path.exists()
    try:
        if stop:
            with stop_path.open("r", encoding="utf-8") as marker:
                recorded = rc.parse_ts(marker.read(64).strip())
            stop_since = rc.iso(recorded or datetime.fromtimestamp(stop_path.stat().st_mtime, UTC))
        else:
            stop_since = None
    except OSError:
        stop_since = None
    snap: dict[str, Any] = {"at": rc.iso(now), "owner": alive(root / "serve.lock"), "stop": stop,
                            "stop_since": stop_since, "restart": (root / "RESTART").exists(),
                            "state": "unknown", "mission": None, "reason": None, "turn": {}, "delivered": [],
                            "problems": [], "launch_error": None}
    entries = ledger(repo)
    snap["open_questions"] = parse_open_questions(entries)
    paths = rc.host_ops.Paths(Path.home())
    try:
        stale = any(rc.host_ops.REQUEST_NAME_RE.fullmatch(p.name) and
                    now.timestamp() - p.lstat().st_mtime > 120 for p in paths.requests.iterdir())
    except OSError:
        stale = False
    beat = rc.host_ops._heartbeat(paths)
    at = rc.parse_ts((beat or {}).get("at"))
    if stale and (at is None or now - at > timedelta(minutes=2)):
        snap["problems"].append("hostops_down")
    road = rc.load_roadmap(root)
    if road and not road.get("corrupt"):
        snap["roadmap"] = {"enabled": bool(road.get("enabled")), "cycle": road.get("cycle"),
                           "paused": road.get("paused") if road.get("paused") in rc.ROADMAP_PAUSES else None}
    elif road:
        snap["problems"].append("roadmap_corrupt")
    try:
        missions = rc.load_missions(root)
    except OSError:
        snap["problems"].append("missions_unreadable")
        return snap
    active = None
    for mission, mission_id, _ in missions:
        if mission is None:
            snap["problems"].append("mission_corrupt")
            snap["mission"] = {"id": mission_id}
            return snap
        status, state = rc.mission_status(rc.mission_store(root, mission_id))
        if status == "corrupt":
            snap["problems"].append("mission_corrupt")
            snap["mission"] = {"id": mission_id}
            return snap
        rec = (state or {}).get("mission") or {}
        tasks = mission["tasks"]
        for done in rec.get("done") or []:
            index = done.get("task")
            text = tasks[index].get("text") if isinstance(index, int) and 0 <= index < len(tasks) else None
            snap["delivered"].append({"mission": mission_id, "session": done.get("session"), "at": done.get("at"),
                                      "outcome": rc.task_outcome(done), "label": _task_label(text)})
        if status not in ("complete", "cancelled") and active is None:
            active = (mission, status, state)
    if active is None:
        snap["launch_error"] = _read_root_launch_error(root)
        paused = (snap.get("roadmap") or {}).get("paused")
        last = max(snap["delivered"], key=lambda d: d.get("at") or "", default=None)
        snap["update"], snap["update_next"] = _maintainer_update(entries, _session_start(last))
        verified = last is not None and last["outcome"] == "verified"
        snap["state"] = ("stopped" if snap["stop"] else "paused" if paused else "unknown" if snap["owner"] is None
                         else "verified_complete" if verified else "idle")
        snap["reason"] = "maintainer_stop" if snap["stop"] else paused
        if snap["state"] in ("idle", "verified_complete") and snap["owner"] is False and (snap.get("roadmap") or {}).get("enabled"):
            snap["state"] = "stopped"  # roadmap mode is on, but no owner is there to queue its next cycle
            snap["problems"].append("owner_down")
        snap["turn"] = _turn_state(repo, last.get("session")) if last else {}
        if paused == "coordinator_blocked":
            job_ids = road.get("job_wait") if road and road.get("enabled") else None
            if isinstance(job_ids, list) and job_ids and all(
                    isinstance(j, str) and rc.relay_jobs.ID_RE.fullmatch(j) for j in job_ids):
                jobs = []
                for job_id in job_ids:
                    job = rc.relay_jobs.load(job_id, root)
                    jobs.append({"id": job_id, "status": rc.relay_jobs.effective_status(job) if job else "unknown",
                                 "exit_code": job.get("exit_code") if job else None})
                snap["jobs"], snap["wait_kind"] = jobs, "jobs"
                statuses = {j["status"] for j in jobs}
                if statuses <= set(rc.relay_jobs.TERMINAL):
                    reason = "jobs_ready" if statuses == {"succeeded"} else "jobs_recoverable"
                elif statuses - set(rc.relay_jobs.ACTIVE) - set(rc.relay_jobs.TERMINAL):
                    reason = "job_observation_uncertain"
                else:
                    reason = "job_wait"
                snap["state"], snap["reason"] = "waiting", reason
                if snap["stop"]:
                    snap["state"], snap["reason"] = "stopped", "maintainer_stop"
                elif snap["owner"] is False:
                    snap["state"] = "stopped"
                    snap["problems"].append("owner_down")
                elif snap["owner"] is None:
                    snap["state"] = "unknown"
            else:
                snap["question"] = _latest(entries, ("question", "blocker"), last.get("at") if last else None)
        return snap
    mission, status, state = active
    state = state or {}
    snap["launch_error"] = _clean_launch_error(state.get("last_launch_error"))
    snap["update"], snap["update_next"] = _maintainer_update(entries, mission.get("submitted_at"))
    rec = state.get("mission") or {}
    index = rec.get("next", 0)
    task = mission["tasks"][index] if index < len(mission["tasks"]) else {}
    snap["mission"] = {"id": mission["id"], "task": f"{min(index + 1, len(mission['tasks']))}/{len(mission['tasks'])}",
                       "label": _task_label(task.get("text")), "authority": mission.get("authority"),
                       "agent": state.get("agent") if state.get("agent") in rc.AGENTS else None}
    snap["turn"] = _turn_state(repo, live_session(repo, state))
    snap["focus"] = _latest(entries, ("claim",), mission.get("submitted_at"))
    snap["question"] = _latest(entries, ("question", "blocker"), mission.get("submitted_at"))
    if status in ("held", "waiting") and snap["owner"] is False and not snap["stop"]:
        snap["problems"].append("owner_down")  # nothing will resume the wait or pick up a release
    if snap["stop"]:
        snap["state"], snap["reason"] = "stopped", "maintainer_stop"
    elif status == "held":
        snap["state"], snap["reason"] = "held", (state.get("hold") or {}).get("reason")
    elif status == "waiting":
        snap["state"], snap["reason"] = "waiting", None
        since = rc.parse_ts(state.get("waiting_since"))
        snap["waiting_since"] = rc.iso(since) if since else None
        if state.get("network_outage"):
            snap["wait_kind"] = "network"
        else:
            ends = [until for c in (state.get("cooldowns") or {}).values()
                    if isinstance(c, dict) and (until := rc.parse_ts(c.get("until"))) and until > now]
            if ends:
                snap["wait_kind"], snap["wait_until"] = "quota", rc.iso(min(ends))
    elif snap["owner"] is False:
        snap["state"], snap["reason"] = "stopped", None
        snap["problems"].append("owner_down")
    elif snap["owner"] is None:
        snap["state"] = "unknown"
    elif state.get("pending"):
        snap["state"] = "running"
    elif state.get("chain"):
        snap["state"] = "checkpointed"
    else:
        snap["state"] = "queued"
    return snap


# ---------------------------------------------------------------------------
# Incidents (edge-triggered) and the digest


def incidents(snap: dict[str, Any], now: datetime) -> dict[str, str]:
    """Actionable incidents now present: stable key -> Italian one-line description."""
    found: dict[str, str] = {}
    mission = (snap.get("mission") or {}).get("id") or "-"
    reason = snap.get("reason")
    if snap["state"] == "held":
        found[f"held|{mission}|{reason}"] = "il lavoro è fermo in attesa di una tua verifica: scrivi a Claude in chat per decidere come proseguire"
    if snap.get("stop") and (since := rc.parse_ts(snap.get("stop_since"))) and now - since >= timedelta(minutes=30):
        found[f"stopped|{rc.iso(since)}"] = "il supervisore è fermo perché hai premuto Ferma supervisore: premi Riavvia supervisore per farlo ripartire o Riprendi supervisore per annullare l'arresto"
    if snap["state"] == "paused" and not (reason == "coordinator_blocked" and snap.get("open_questions")):
        question = snap.get("question")
        found[f"paused|{reason}"] = (question if reason == "coordinator_blocked" and isinstance(question, str)
                                        and not machine_marker(question) and not _ISSUE_REF_RE.search(question) else
                                        "c'è una domanda per te: rispondi a Claude in chat" if reason == "coordinator_blocked"
                                        else f"lo sviluppo è in pausa: {REASON_IT.get(reason, 'serve una tua verifica')}")
    if "owner_down" in snap["problems"]:
        found[f"owner_down|{mission}"] = "il supervisore che porta avanti lo sviluppo non è attivo: premi Riavvia supervisore in Coding → Runtime o scrivi a Claude in chat per riavviarlo"
    if snap["state"] == "waiting" and snap.get("wait_kind") != "jobs" and (since := rc.parse_ts(snap.get("waiting_since"))) and now - since >= WAIT_ALERT_AFTER:
        found[f"waiting|{mission}|{rc.iso(since)}"] = "il lavoro è in attesa da oltre sei ore: scrivi a Claude in chat"
    for problem in snap["problems"]:
        if problem != "owner_down":
            found[f"problem|{problem}"] = {"mission_corrupt": "lo stato del lavoro non è leggibile: scrivi a Claude in chat",
                                           "roadmap_corrupt": "il piano di sviluppo non è leggibile: scrivi a Claude in chat",
                                           "hostops_down": "le operazioni richieste sono ferme da oltre due minuti: scrivi a Claude in chat",
                                           "missions_unreadable": "i lavori programmati non sono leggibili: scrivi a Claude in chat"}.get(problem, "lo stato dello sviluppo richiede una verifica: scrivi a Claude in chat")
    if snap["state"] == "unknown" and not snap["problems"]:
        found["unknown|owner"] = "non riesco a verificare se lo sviluppo è attivo: scrivi a Claude in chat"
    return found


def _local(ts: str | None) -> str:
    when = rc.parse_ts(ts)
    if when is None:
        return "?"
    try:
        return when.astimezone(ZoneInfo("Europe/Rome")).strftime("%d/%m %H:%M")
    except ZoneInfoNotFoundError:
        return when.strftime("%d/%m %H:%M UTC")


def digest_text(snap: dict[str, Any], *, since: str | None, merges: list[str],
                delivery_failures: int = 0, doing: list[str] | None = None,
                register_lines: list[str] | None = None) -> str:
    """Plain Italian progress, delivery, next action and intervention need."""
    lines = [f"*JarvisOS — aggiornamento delle {_local(snap['at'])}*"]
    mission = snap.get("mission") or {}
    state = snap["state"]
    label = mission.get("label")
    if isinstance(label, str):
        label = re.sub(r"\s+", " ", _ISSUE_REF_RE.sub("", label)).strip()
    if label and label != ROADMAP_LABEL:
        # The queue item is the maintainer's own wording; it is framed, never replaced by the turn's English notes.
        fallback = "sviluppo di JarvisOS" if machine_marker(label) else f"il compito che hai messo in coda: {label}"
    else:
        fallback = ROADMAP_LABEL if label or (snap.get("roadmap") or {}).get("enabled") else "nessun lavoro attivo"
    state_word = {"held": "in pausa", "paused": "in pausa", "waiting": "in attesa di lavori lunghi in corso" if snap.get("wait_kind") == "jobs" else "in attesa",
                  "stopped": "fermo", "unknown": "da verificare"}.get(state)
    update = snap.get("update")
    current = (update if isinstance(update, str) and not machine_marker(update) and not _ISSUE_REF_RE.search(update)
               else fallback)
    if current is update:
        current = re.sub(r"^\s*\**\s*Sto facendo:\s*\**\s*", "", current, flags=re.IGNORECASE).strip() or fallback
    if doing:  # the purpose of the specs being worked on (spec 490); the notes above stay the fallback
        current = "; ".join(line.rstrip(". ") for line in doing)
    lines.append(f"*Sto facendo:* {current}" + (f" ({state_word})" if state_word else ""))
    done = [d for d in snap.get("delivered") or [] if not since or (d.get("at") or "") > since]
    lines.append("*Fatto:*")
    # A settled roadmap cycle says nothing by itself: its merged PRs below carry the content.
    labels = [d.get("label") for d in done if d.get("label") != ROADMAP_LABEL]
    labels = [re.sub(r"\s+", " ", _ISSUE_REF_RE.sub("", label)).strip()
              if isinstance(label, str) and not machine_marker(label) else "lavoro completato" for label in labels]
    labels = [label or "lavoro completato" for label in labels]
    for label in list(dict.fromkeys(labels))[-4:]:
        lines.append(f"  • {label}")
    for line in merges:  # already plain Italian (`done_lines`)
        lines.append(f"  • {line[:1].upper() + line[1:]}")
    if lines[-1] == "*Fatto:*":
        lines.append("  • nessuna novità")
    next_step = snap.get("update_next")
    if isinstance(next_step, str) and not machine_marker(next_step) and not _ISSUE_REF_RE.search(next_step):
        lines.append(f"*Prossimo:* {next_step}")
    asks = list(incidents(snap, rc.parse_ts(snap["at"]) or rc.now_utc()).values())
    if questions := len(snap.get("open_questions") or []):
        # An open question is always a need for the maintainer, whether or not the work is paused (directive 3a25).
        asks.append(("una domanda aperta per te" if questions == 1 else f"{questions} domande aperte per te")
                    + ": rispondi nel thread della domanda o a Claude in chat")
    if delivery_failures:
        asks.append(f"{delivery_failures} invii Slack falliti dall'ultimo aggiornamento")
    lines.append("*Serve il tuo intervento:* " + ("; ".join(asks) if asks else "no."))
    safe_register = [value for raw in register_lines or [] if (value := clean(raw, 220))
                     and not machine_marker(value) and not _ISSUE_REF_RE.search(value)
                     and not re.search(r"\b(?:R-[A-Za-z0-9-]+|req-[0-9a-f]+|contra-[0-9a-f]+)\b", value)]
    if safe_register:
        lines.append("*Registro richieste:*")
        lines.extend(f"  • {line}" for line in safe_register[:6])
    text = "\n".join(lines)
    return text if len(text) <= MAX_MESSAGE else text[: MAX_MESSAGE - 1] + "…"


def commitments_digest_lines(control_dir: Path, repo: Path, now: datetime, state: dict[str, Any]) -> list[str]:
    """Best-effort register observations; state is the watcher's durable observer dictionary."""
    import importlib.util
    path = control_dir / "commitments" / "events.jsonl"
    lines: list[str] = []
    try:
        if not path.is_file():
            return []
        spec = importlib.util.spec_from_file_location("commitments", Path(__file__).with_name("commitments.py"))
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        today = now.astimezone(UTC).date().isoformat()
        if state.get("last_guard_check_date") != today:
            reopened = module.verify_guards(control_dir, repo, apply=True, now=now)
            state["last_guard_check_date"] = today
            if reopened:
                lines.append(f"{len(reopened)} richieste riaperte: la prova automatica non è più presente")
        reg, _ = module.load_state(control_dir)
        since = str(state.get("last_digest") or state.get("digest_checked_at") or "")
        disagreements = [d for review in reg["reviews"] if review.get("verdict") == "disagree"
                         and (not since or review.get("ts", "") > since)
                         for d in review.get("disagreements", [])
                         if not d.get("new_id") or reg["requirements"].get(d["new_id"], {}).get("status") in ("open", "unverified")]
        if disagreements:
            lines.append(f"{len(disagreements)} punti della revisione richiedono ancora attenzione")
        moves = [m["reason"] for m in reg["moves"] if m["ts"] > (since or rc.iso(now - timedelta(days=1)))]
        reasons = [text for reason in dict.fromkeys(moves) if (text := clean(reason, 180))
                   and not machine_marker(text) and not _ISSUE_REF_RE.search(text)]
        lines += [f"Ordine dei lavori cambiato: {text}" for text in reasons[-3:]]
        if len(reasons) > 3:
            lines.append(f"Ordine dei lavori cambiato anche per altri {len(reasons) - 3} motivi")
        untraced = module.trace_check(control_dir, repo, since=since or None)
        if untraced:
            lines.append(f"{len(untraced)} lavori conclusi senza collegamento a una richiesta")
        mig_summary = module.migration_summary_it(reg)
        if mig_summary.get("has_migration") or mig_summary.get("contradictions_it"):
            for mline in module.format_migration_summary_lines_it(mig_summary, max_groups=2, max_contradictions=2):
                cleaned = clean(mline, 220)
                if cleaned and not machine_marker(cleaned) and not _ISSUE_REF_RE.search(cleaned):
                    lines.append(cleaned)
        last_stale = rc.parse_ts(state.get("last_stale_digest_at"))
        if last_stale is None or now - last_stale >= timedelta(days=7):
            stale = module.stale_tasks(control_dir, repo, now=now)
            state["last_stale_digest_at"] = rc.iso(now)
            if stale:
                lines.append(f"{len(stale)} richieste ferme da oltre 4 settimane")
                for item in stale[:3]:
                    proposal = clean(item["proposal"], 180)
                    if proposal and not machine_marker(proposal) and not _ISSUE_REF_RE.search(proposal):
                        lines.append(proposal)
    except (OSError, ValueError, TypeError):
        return []
    return lines


def alert_text(description: str, snap: dict[str, Any]) -> str:
    if machine_marker(description) or _ISSUE_REF_RE.search(description):
        description = "c'è una domanda per te: rispondi a Claude in chat"
    end = "" if description.endswith((".", "?", "!")) else "."
    return f":red_circle: *JarvisOS — serve il tuo intervento* ({_local(snap['at'])})\n{description}{end}"


class Merge(NamedTuple):
    pr: str
    branch: str
    title: str
    sha: str


# Spec 490: "Fatto" says what each merged piece of work is for, from the purpose sentence its spec carries.
SUPERVISOR_PATH_RE = re.compile(r"^(?:scripts/(?:relay_[^/]*|devctx\.py|worker_routing\.py)"
                                r"|backend/tests/test_(?:relay_|devctx|worker_routing)[^/]*)$")
_BRANCH_SPEC_RE = re.compile(r"^[a-z]+/(\d{3}[a-z]?)-")
_SPEC_TOKEN_RE = re.compile(r"(?i)\bspec\s*\d")
MAX_MERGES = 20
DIGEST_ACTIVE_STATES = ("running", "checkpointed", "queued", "waiting")
SUPERVISOR_LINE_MAX = 300


def merges_since(repo: Path, since: str | None, run: Callable[..., tuple[int, str]] = devctx.run) -> list[Merge]:
    """PRs merged to origin/master since `since`, from the local remote-tracking ref (the watcher fetches it). Only
    first-parent commits are read: merge commits and squash commits (`type(NNN): title (#PR)`)."""
    if not since:
        return []
    code, out = run(["git", "log", "--first-parent", f"--since={since}", "--format=%H%x1f%s%x1f%b%x1e",
                     "origin/master"], cwd=repo, timeout=30)
    found = []
    for record in out.split("\x1e") if code == 0 else []:
        sha, _, rest = record.strip().partition("\x1f")
        subject, _, body = rest.partition("\x1f")
        if m := re.match(r"Merge pull request #(\d+) from [^/\s]+/(\S+)", subject):
            found.append(Merge(m.group(1), m.group(2), clean(body.strip().split("\n", 1)[0], 120) or "", sha))
        elif m := re.match(r"([a-z]+)(?:\((\d{3}[a-z]?)\))?.*\(#(\d+)\)$", subject):
            kind = "spec" if m.group(1) == "docs" else "impl"
            branch = f"{kind}/{m.group(2)}-squash" if m.group(2) else f"{kind}/squash"
            found.append(Merge(m.group(3), branch, clean(subject, 160) or "", sha))
    return list(reversed(found))


def spec_purpose(repo: Path, spec: str, run: Callable[..., tuple[int, str]] = devctx.run,
                 cache: dict[str, Any] | None = None) -> tuple[str | None, str | None]:
    """(purpose sentence, registry state) of a spec on origin/master; None for what cannot be read or is unsafe."""
    cache = {} if cache is None else cache
    if "status" not in cache:
        code, out = run(["git", "show", "origin/master:docs/specs/STATUS.md"], cwd=repo, timeout=10)
        cache["status"] = out if code == 0 else ""
    row = re.search(rf"^\|\s*{re.escape(spec)}\s*\|\s*([a-z_]+)\s*\|.*?\]\(([\w.-]+\.md)\)", cache["status"], re.MULTILINE)
    if row:
        state, name = row.group(1), row.group(2)
    else:  # a merged spec's row is pruned at reconciliation; its file stays
        if "spec_files" not in cache:
            code, out = run(["git", "ls-tree", "--name-only", "origin/master", "docs/specs/"], cwd=repo, timeout=10)
            cache["spec_files"] = [Path(line).name for line in out.splitlines()] if code == 0 else []
        name = next((f for f in cache["spec_files"] if f.startswith(f"{spec}-") and f.endswith(".md")), None)
        if name is None:
            return None, None
        state = None
    if name not in cache:
        code, out = run(["git", "show", f"origin/master:docs/specs/{name}"], cwd=repo, timeout=10)
        paragraph = re.search(r"^Per il maintainer:[ \t]*(.+?)(?:\n[ \t]*\n|\Z)", out, re.MULTILINE | re.DOTALL) if code == 0 else None
        sentence = clean(paragraph.group(1), 200) if paragraph else None
        unsafe = sentence is None or machine_marker(sentence) or _ISSUE_REF_RE.search(sentence) \
            or _SPEC_TOKEN_RE.search(sentence)
        cache[name] = None if unsafe else sentence
    return cache[name], state


_CLAIM_SPEC_RE = re.compile(r"(?i)^\s*(?:spec\s*)?(\d{3}[a-z]?)\b")
OPEN_STATES = ("planned", "ready", "in_progress", "in_review", "blocked")


def doing_lines(repo: Path, now: datetime, run: Callable[..., tuple[int, str]] = devctx.run,
                entries: list[dict[str, Any]] | None = None) -> list[str]:
    """"Sto facendo": the purpose sentences of the open specs named by current ledger claims (devctx's rule: TTL not
    passed, holder pid alive, not superseded), newest claim first, at most three."""
    cache: dict[str, Any] = {}
    found: list[str] = []
    seen: set[str] = set()
    ledger = _ledger(repo) if entries is None else entries
    superseded = {ref for item in ledger for ref in item.get("supersedes") or []}  # as devctx recover
    for entry in reversed(ledger):
        if entry.get("kind") != "claim" or entry.get("id") in superseded or len(found) >= 3:
            continue
        claim = entry.get("claim") or {}
        expires = rc.parse_ts(claim.get("expires") or entry.get("ts"))
        pid = claim.get("pid")
        if expires is None or now > expires or (pid is not None and (
                claim.get("pid_start") is None or devctx.pid_start(pid) != claim.get("pid_start"))):
            continue
        m = _CLAIM_SPEC_RE.match(str((entry.get("refs") or {}).get("spec") or ""))
        if not m or m.group(1).lower() in seen:
            continue
        seen.add(m.group(1).lower())
        sentence, state = spec_purpose(repo, m.group(1).lower(), run, cache)
        if sentence and state in OPEN_STATES:
            found.append(sentence)
    return found


def done_lines(repo: Path, since: str | None, run: Callable[..., tuple[int, str]] = devctx.run) -> list[str]:
    """Plain-Italian "Fatto" lines for the PRs merged since `since`: no number, SHA, id, file name or PR title."""
    merges = merges_since(repo, since, run)
    extra, merges = max(0, len(merges) - MAX_MERGES), merges[-MAX_MERGES:]
    cache: dict[str, Any] = {}
    lines: list[str] = []
    supervisor: list[str] = []
    fixes = 0
    for merge in merges:
        code, out = run(["git", "diff", "--name-only", f"{merge.sha}^1", merge.sha], cwd=repo, timeout=10)
        files = [line.strip() for line in out.splitlines() if line.strip()] if code == 0 else []
        if files == ["docs/specs/STATUS.md"]:
            continue  # registry bookkeeping
        spec = m.group(1) if (m := _BRANCH_SPEC_RE.match(merge.branch)) else None
        sentence = spec_purpose(repo, spec, run, cache)[0] if spec else None
        if sentence is None:
            fixes += 1
        elif files and all(SUPERVISOR_PATH_RE.match(f) for f in files):
            supervisor.append(sentence)
        else:
            lines.append(f"piano pronto: {sentence}" if merge.branch.startswith("spec/") else sentence)
    lines = list(dict.fromkeys(lines))
    if supervisor:
        kept: list[str] = []
        for sentence in dict.fromkeys(supervisor):
            if len("Supervisore: " + "; ".join([*kept, sentence])) > SUPERVISOR_LINE_MAX:
                while kept and len("Supervisore: " + "; ".join([*kept, "e altro"])) > SUPERVISOR_LINE_MAX:
                    kept.pop()
                kept.append("e altro")
                break
            kept.append(sentence)
        lines.append("Supervisore: " + "; ".join(kept))
    if fixes:
        lines.append("una correzione" if fixes == 1 else f"{fixes} correzioni")
    if extra:
        lines.append(f"e altre {extra} modifiche")
    return lines


# ---------------------------------------------------------------------------
# Watch-loop integration: one observation step


def readable_update(rewrite: Callable[[str], str | None], text: str, repo: Path | None, since: str | None) -> str | None:
    """The fixed digest rewritten in the maintainer's words. None keeps the fixed text: no answer, or one that carries a
    machine reference or a secret. The line on what needs him always stays the fixed one."""
    titles = [m.title for m in merges_since(repo, since)] if repo else []
    try:
        body = rewrite(text + "\n\nTitles of the changes delivered (English, internal):\n" + "\n".join(titles))
    except Exception:  # noqa: BLE001 - the fixed text is always there
        return None
    lines = [clean(raw, 400) for raw in (body or "").splitlines() if raw.strip()]
    if not lines or any(line is None or machine_marker(line) or _ISSUE_REF_RE.search(line) for line in lines):
        return None
    head = text.split("\n", 1)[0]
    at = text.find("*Serve il tuo intervento:*")
    tail = text[at:] if at >= 0 else ""  # what needs the maintainer and the register lines stay word for word
    return "\n".join([head, "\n".join(lines)[: max(0, MAX_MESSAGE - len(head) - len(tail) - 2)], tail])


def observe_step(obs: dict[str, Any], snap: dict[str, Any], now: datetime, *, send: Callable[[str, str], bool],
                 digest_every: timedelta, merges: Callable[[str | None], list[str]],
                 failures: int = 0, question_send: Callable[[str, str], str | None] | None = None,
                 doing: Callable[[], list[str]] | None = None,
                 control_dir: Path | None = None, repo: Path | None = None,
                 rewrite: Callable[[str], str | None] | None = None) -> None:
    """Send alerts for incidents that appeared since the last step, and the digest when due. `obs` is the
    watcher's durable record (`active` incidents, `last_digest`, `failures_reported`); an incident is announced
    once until it clears, also across watcher restarts. `send(kind, text)` must never raise."""
    sent = obs.setdefault("sent_questions", {})
    for question in snap.get("open_questions") or []:
        qid = question["id"]
        if qid in sent:
            continue
        message = question_text(question)
        if question_send is not None:
            ts = question_send(qid, message)
            if ts:
                sent[qid] = ts
        elif send(f"question|{qid}", message):
            sent[qid] = "webhook"
    active = obs.setdefault("active", {})
    onsets = obs.setdefault("onset", {})
    current = incidents(snap, now)
    for key, description in current.items():
        if key not in active:
            # The onset makes each occurrence a distinct notifier key, so a recurrence is not swallowed by the
            # notifier's time-based dedupe; resends of one undelivered occurrence still share it.
            onset = onsets.setdefault(key, rc.iso(now))
            if send(f"alert|{key}|{onset}", alert_text(description, snap)):
                active[key] = rc.iso(now)
    for key in [k for k in active if k not in current]:
        del active[key]
    for key in [k for k in onsets if k not in current]:
        del onsets[key]
    last = rc.parse_ts(obs.get("last_digest"))
    checked = rc.parse_ts(obs.get("digest_checked_at"))
    reference = max((t for t in (last, checked) if t is not None), default=None)
    if reference is None or now - reference >= digest_every:
        failed = max(0, failures - int(obs.get("failures_reported") or 0))
        since = obs.get("last_digest") or obs.get("digest_checked_at") or rc.iso(now - digest_every)  # a first digest covers one interval
        done = merges(since)
        register_lines = commitments_digest_lines(control_dir, repo, now, obs) if control_dir and repo else []
        delivered = [d for d in snap.get("delivered") or [] if (d.get("at") or "") > since]
        asks = set(current) | {f"question|{q['id']}" for q in snap.get("open_questions") or []}
        new_asks = asks - set(obs.get("digest_asks") or [])
        # Spec 490: sent only while work is under way or when something changed; an ask already reported in an
        # earlier digest does not trigger another. A quiet interval keeps `last_digest`, so nothing is lost.
        if snap["state"] in DIGEST_ACTIVE_STATES or done or delivered or new_asks or failed or register_lines:
            text = digest_text(snap, since=since, merges=done, delivery_failures=failed,
                               doing=doing() if doing is not None else None, register_lines=register_lines)
            if rewrite is not None and (update := readable_update(rewrite, text, repo, since)):
                text = update
            if send(f"digest|{rc.iso(now)}", text):
                obs["last_digest"] = rc.iso(now)
                obs["failures_reported"] = failures
                obs["digest_asks"] = sorted(asks)
                obs.pop("digest_checked_at", None)
        else:
            obs["digest_checked_at"] = rc.iso(now)


# ---------------------------------------------------------------------------
# Terminal monitor


class Tail:
    """Incremental JSONL reader: whole lines only, so a torn final line is read once it is complete."""

    def __init__(self, path: Path, offset: int = 0):
        self.path = path
        self.offset = offset
        self.buffer = b""

    def read(self) -> list[dict[str, Any]]:
        try:
            with open(self.path, "rb") as handle:
                handle.seek(self.offset)
                chunk = handle.read(1 << 20)
        except OSError:
            return []
        self.offset += len(chunk)
        self.buffer += chunk
        *complete, self.buffer = self.buffer.split(b"\n")
        events = []
        for raw in complete:
            try:
                event = json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if isinstance(event, dict):
                events.append(event)
        return events


_WEBHOOK_RE = re.compile(r"https://hooks\.slack\.com/\S+")
_LAUNCH_AUTH_RE = re.compile(r"(?i)(?:authorization[ \t]*:[ \t]*(?:bearer|basic)|\bbearer)[ \t]+[^\s\"']+")
_LAUNCH_KV_RE = re.compile(
    r"(?i)(['\"]?[A-Za-z0-9_-]*(?:api[_-]?key|token|password|passwd|secret|authorization|cookie)['\"]?)"
    r"[ \t]*([=:])[ \t]*(?:\"[^\"\n]*\"|'[^'\n]*'|[^\s,;}\]]+)"
)
_LAUNCH_TOKEN_RE = re.compile(
    r"(?i)\b(?:sk-[A-Za-z0-9_-]+|(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]+|AIza[0-9A-Za-z_-]{20,})"
)
_BROWSER_PATH_RE = re.compile(
    r"(?<![\w./\\])(?:[A-Za-z]:[\\/]|\\\\[\w.-]+\\[\w.-]+\\|~?/(?!/))(?:[^\s\"'<>])*"
)
DETAIL_LIMIT = 2000


def _clean_launch_error(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    raw_msg = raw.get("message")
    if not isinstance(raw_msg, str):
        return None
    scrubbed = _LAUNCH_AUTH_RE.sub("[redacted]", raw_msg)
    scrubbed = _LAUNCH_KV_RE.sub(r"\1\2[redacted]", scrubbed)
    scrubbed = _LAUNCH_TOKEN_RE.sub("[redacted]", scrubbed)
    msg = _redact(scrubbed, 220)
    if not msg or devctx.find_secret(msg):
        return None
    out: dict[str, Any] = {"message": msg}
    if isinstance(raw.get("attempt_id"), str) and raw["attempt_id"].strip():
        attempt_id = _redact(raw["attempt_id"], 80)
        if attempt_id and not devctx.find_secret(attempt_id):
            out["attempt_id"] = attempt_id
    if isinstance(raw.get("ts"), str) and raw["ts"].strip():
        ts = _redact(raw["ts"], 40)
        if ts and not devctx.find_secret(ts):
            out["ts"] = ts
    return out


def _read_root_launch_error(root: Path) -> dict[str, Any] | None:
    store = rc.Store(root)
    if not store.state_path.exists():
        return None
    try:
        return _clean_launch_error(store.load().get("last_launch_error"))
    except (rc.StateCorrupt, OSError):
        return None


def _redact(text: Any, limit: int, *, paths: bool = False, lines: bool = False) -> str:
    """Secrets (and, for the browser, host paths beyond their last component) removed, bounded. `lines` keeps
    line breaks for an on-demand detail; otherwise the value is one line."""
    value = _CTRL_RE.sub(" ", str(text or "")).strip()
    for pattern in (*devctx.SECRET_PATTERNS, _WEBHOOK_RE):
        value = pattern.sub("[redacted]", value)
    if paths:
        value = _BROWSER_PATH_RE.sub(
            lambda m: "…/" + re.split(r"[\\/]", m.group(0).rstrip("/\\"))[-1], value
        )
    value = re.sub(r"[ \t]+", " ", value) if lines else re.sub(r"\s+", " ", value)
    return value if len(value) <= limit else value[: limit - 1] + "…"


def event_items(event: dict[str, Any], *, paths: bool = False) -> list[dict[str, Any]]:
    """One Claude, Codex or native Argon event as timeline items: what the stream states, including the reasoning
    the provider writes out (most of it arrives empty). `says` is the model's own words for a command, and `agent`
    marks an item of a subagent. Each item has a kind, a terminal mark, a bounded one-line text and, when that line was shortened, a bounded
    multi-line detail. `paths` scrubs host paths (browser)."""
    def item(kind: str, mark: str, raw: Any, limit: int, *, wrap: str = "{}", failed: bool = False) -> dict[str, Any]:
        text = wrap.format(_redact(raw, limit, paths=paths))
        out: dict[str, Any] = {"kind": kind, "mark": mark, "text": text}
        full = _redact(raw, DETAIL_LIMIT, paths=paths, lines=True)
        if len(re.sub(r"\s+", " ", full)) > limit or "\n" in full.strip():
            out["detail"] = full
        if failed:
            out["failed"] = True
        return out

    native = event.get("event")
    if native == "step_update":
        step = event.get("step_update")
        if not isinstance(step, dict) or step.get("step_type") != "tool":
            return []
        info = step.get("tool_info")
        info = info if isinstance(info, dict) else {}
        params = info.get("parameters")
        params = params if isinstance(params, dict) else {}
        name = _redact(step.get("tool_name"), 60, paths=paths)
        if step.get("state") == "ACTIVE":
            detail = params.get("CommandLine") or params.get("TargetFile") or params.get("AbsolutePath") or ""
            return [item("tool", "⏺", detail, 200, wrap=name.replace("{", "{{").replace("}", "}}") + "({})")]
        if step.get("state") in ("DONE", "ERROR", "CANCELLED") and info.get("output"):
            failed = step.get("state") != "DONE" or bool(step.get("error") or info.get("error"))
            exit_match = re.match(r"Command exited with code (-?\d+)\.", str(info["output"]))
            failed = failed or bool(exit_match and int(exit_match[1]) != 0)
            return [item("output", "✗" if failed else "⎿", info["output"], 240, failed=failed)]
        return []
    if native == "result":
        result = event.get("result")
        if not isinstance(result, dict):
            return [item("error", "✗", "Risultato Argon non leggibile", 240)]
        response = result.get("response")
        failed = (result.get("status") != "SUCCESS" or bool(result.get("denied_actions"))
                  or not isinstance(response, str) or not response.strip())
        entries = [item("message", "●", response, 600)] if isinstance(response, str) and response.strip() else []
        entries.append({"kind": "done", "mark": "✓", "text": "Argon: " + _redact(result.get("status"), 60, paths=paths),
                        **({"failed": True} if failed else {})})
        return entries
    kind = event.get("type")
    out: list[dict[str, Any]] = []
    if kind == "assistant":
        nested = {"agent": True} if event.get("parent_tool_use_id") else {}
        for block in (event.get("message") or {}).get("content") or []:
            thought = block.get("type") == "thinking"
            words = block.get("thinking" if thought else "text")
            if thought or nested:
                if isinstance(words, str) and words.strip():
                    out.append(item("thinking" if thought else "message", "◦" if thought else "●", words, 600) | nested)
            elif block.get("type") == "text":
                out.append(item("message", "●", words, 600))
            elif block.get("type") == "tool_use":
                args = block.get("input") or {}
                detail = args.get("command") or args.get("file_path") or args.get("pattern") or args.get("description") or ""
                name = _redact(block.get("name"), 60, paths=paths)
                says = {"says": _redact(args["description"], 200, paths=paths)} if args.get("description") else {}
                out.append(item("tool", "⏺", detail, 200, wrap=name.replace("{", "{{").replace("}", "}}") + "({})") | says)
    elif kind == "system" and event.get("subtype") == "task_started" and event.get("task_type") == "local_agent":
        out.append(item("agent", "◆", event.get("description") or "subagent", 200))
    elif kind == "user":
        for block in (event.get("message") or {}).get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                content = block.get("content")
                if isinstance(content, list):
                    content = " ".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
                failed = bool(block.get("is_error"))
                out.append(item("output", "✗" if failed else "⎿", content, 240, failed=failed))
    elif kind == "result":
        out.append({"kind": "done", "mark": "✓", "text": _redact(event.get("subtype") or "result", 60, paths=paths)}
                   | ({"failed": True} if event.get("is_error") else {}))
    elif kind in ("item.started", "item.completed"):
        entry = event.get("item") or {}
        if entry.get("type") == "command_execution":
            if kind == "item.started":
                out.append(item("tool", "⏺", entry.get("command"), 200, wrap="Bash({})"))
            else:
                failed = entry.get("exit_code") not in (0, None)
                out.append(item("output", "✗" if failed else "⎿", entry.get("aggregated_output"), 240, failed=failed))
        elif entry.get("type") == "agent_message" and kind == "item.completed":
            out.append(item("message", "●", entry.get("text"), 600))
        elif entry.get("type") == "reasoning" and kind == "item.completed" and entry.get("text"):
            out.append(item("thinking", "◦", entry["text"], 600))
        elif entry.get("type") == "file_change" and kind == "item.completed":
            changed = ", ".join(_redact(c.get("path"), 80, paths=paths) for c in entry.get("changes") or []
                                if isinstance(c, dict))
            out.append({"kind": "edit", "mark": "⏺", "text": f"Edit({changed})"})
    elif kind == "turn.failed" or kind == "error":
        out.append(item("error", "✗", (event.get("error") or {}).get("message") or event.get("message"), 240))
    return out


def render_event(event: dict[str, Any]) -> list[str]:
    """Terminal lines for one provider event: the coordinator's words and commands, without reasoning or subagents."""
    lines = []
    for entry in event_items(event):
        if entry["kind"] in ("thinking", "agent") or entry.get("agent"):
            continue
        if entry["kind"] == "done":
            lines.append(f"✓ turno terminato: {entry['text']}" + (" (errore)" if entry.get("failed") else ""))
        elif entry["kind"] == "error":
            lines.append(f"✗ errore: {entry['text']}")
        else:
            lines.append(("  " if entry["kind"] == "output" else "") + f"{entry['mark']} {entry['text']}")
    return lines


TRANSCRIPT_TAIL = 1 << 19
WORKER_NOTES = 4


def _claude_transcript(job: dict[str, Any], home: Path) -> Path | None:
    """The session file Claude writes while a worker runs; the job log holds only the final result."""
    config = Path(rc.sandbox_provider_env(home)["CLAUDE_CONFIG_DIR"])
    started = rc.parse_ts(job.get("started_at") or job.get("created_at"))
    found = []
    for path in (config / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(job.get("cwd")))).glob("*.jsonl"):
        try:
            found.append((path.stat().st_mtime, path))
        except OSError:
            continue
    mtime, path = max(found, default=(0.0, None))
    return path if path and started and mtime >= started.timestamp() else None


def workers(root: Path, now: datetime, home: Path | None = None) -> list[dict[str, Any]]:
    """Every job running now: what it was asked, for how long, and the last things its model wrote. Read-only."""
    out = []
    for job in rc.relay_jobs.all_jobs(root):
        if rc.relay_jobs.effective_status(job) not in rc.relay_jobs.ACTIVE:
            continue
        is_worker = job.get("job_type") == "worker"
        label = re.sub(r"^\d+\s+", "", str(job.get("label") or ""))  # the cycle number says nothing to a reader
        entry: dict[str, Any] = {"id": job["id"], "label": _redact(label, 100, paths=True), "spec": job.get("spec"),
                                 "worker": job.get("worker") if is_worker else None, "calculation": not is_worker,
                                 "started_at": job.get("started_at") or job.get("created_at"),
                                 "last_at": None, "notes": []}
        path = _claude_transcript(job, home or Path.home()) if is_worker else None
        try:
            if path:
                with path.open("rb") as handle:
                    size = os.fstat(handle.fileno()).st_size
                    handle.seek(max(0, size - TRANSCRIPT_TAIL))
                    lines = handle.read().splitlines()[1 if size > TRANSCRIPT_TAIL else 0:]
                    entry["last_at"] = rc.iso(datetime.fromtimestamp(os.fstat(handle.fileno()).st_mtime, UTC))
                for raw in lines:
                    try:
                        event = json.loads(raw)
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        continue
                    if isinstance(event, dict) and event.get("type") == "assistant":
                        entry["notes"] += [i["text"] for i in event_items(event, paths=True)
                                           if i["kind"] in ("message", "thinking")]
                entry["notes"] = entry["notes"][-WORKER_NOTES:]
        except OSError:
            pass
        out.append(entry)
    return sorted(out, key=lambda e: str(e["started_at"]))


def _current_mission(root: Path) -> tuple[str | None, dict[str, Any] | None]:
    """(id, state) of the mission the owner is executing, else of the latest valid one."""
    chosen: tuple[str | None, dict[str, Any] | None] = (None, None)
    for mission, mission_id, _ in rc.load_missions(root):
        status, state = rc.mission_status(rc.mission_store(root, mission_id))
        if mission is None or status == "corrupt":
            continue
        chosen = (mission_id, state)
        if status not in ("complete", "cancelled"):
            break
    return chosen


def active_turn(root: Path, repo: Path) -> tuple[str | None, Path | None, dict[str, Any] | None]:
    """(mission id, latest turn dir, mission state) of the mission the owner is executing, else the latest one."""
    mission_id, state = _current_mission(root)
    if mission_id is None:
        return None, None, None
    session = live_session(repo, state)
    turn = rc.last_turn_dir(repo / ".agent-relay" / "sessions" / session) if session else None
    return mission_id, turn, state


# ---------------------------------------------------------------------------
# Timeline pages (spec 206): the events `follow` shows, as bounded items after an opaque cursor


_SESSION_RE = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")
_TURN_RE = re.compile(r"turn-(\d{1,6})")
_MISSION_RE = re.compile(r"m-[0-9A-Za-z-]{1,60}")
PAGE_ITEMS = 200
PAGE_CHARS = 120_000  # item text and detail per page
PAGE_READ = 1 << 20  # raw JSONL bytes read per page


class CursorInvalid(ValueError):
    pass


def encode_cursor(mission: str, session: str | None, turn: str | None, offset: int, item: int = 0) -> str:
    raw = json.dumps([mission, session, turn, offset, item], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(text: str) -> tuple[str, str | None, str | None, int, int]:
    """A cursor names only a mission id, a session id, a turn name and a byte offset, each strictly validated:
    it can never address a file outside the repository's relay session tree."""
    try:
        decoded = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
        mission, session, turn, offset, item = (*decoded, 0) if len(decoded) == 4 else decoded
    except (ValueError, TypeError, binascii.Error) as exc:
        raise CursorInvalid("cursor_invalid") from exc
    valid = (isinstance(mission, str) and _MISSION_RE.fullmatch(mission)
             and (session is None and turn is None and offset == 0
                  or isinstance(session, str) and _SESSION_RE.fullmatch(session)
                  and isinstance(turn, str) and _TURN_RE.fullmatch(turn))
             and type(offset) is int and 0 <= offset < 1 << 40
             and type(item) is int and 0 <= item < 1 << 20)
    if not valid:
        raise CursorInvalid("cursor_invalid")
    return mission, session, turn, offset, item


def mission_turns(repo: Path, state: dict[str, Any] | None) -> list[tuple[str, str]]:
    """(session, turn) of a mission in execution order: its session chain, then the live session if newer."""
    sessions = [*((state or {}).get("chain") or []), live_session(repo, state)]
    out: list[tuple[str, str]] = []
    for session in dict.fromkeys(s for s in sessions if isinstance(s, str) and _SESSION_RE.fullmatch(s)):
        try:
            names = [p.name for p in (repo / ".agent-relay" / "sessions" / session / "turns").iterdir() if p.is_dir()]
        except OSError:
            continue
        found = sorted((int(m.group(1)), name) for name in names if (m := _TURN_RE.fullmatch(name)))
        out.extend((session, name) for _, name in found)
    return out


def _mission_state(root: Path, mission_id: str) -> dict[str, Any] | None:
    status, state = rc.mission_status(rc.mission_store(root, mission_id))
    return None if status == "corrupt" else state


def _marker(kind: str, text: str, session: str | None = None, turn: str | None = None) -> dict[str, Any]:
    return {"kind": kind, "mark": "──", "text": text, "session": session, "turn": turn, "offset": 0}


def _mission_marker(mission_id: str, state: dict[str, Any] | None) -> dict[str, Any]:
    state = state or {}
    rec = state.get("mission") or {}
    nxt, total = rec.get("next"), rec.get("total")
    task = f"{min(nxt + 1, total)}/{total}" if isinstance(nxt, int) and isinstance(total, int) else "?"
    agent = state.get("agent") if state.get("agent") in rc.AGENTS else "?"
    return _marker("mission", f"{mission_id} · task {task} · {clean(state.get('phase'), 40) or '?'} · {agent}")


def timeline_page(root: Path, repo: Path, cursor: str | None = None, *, start: str = "turn",
                  limit: int = PAGE_ITEMS) -> dict[str, Any]:
    """The next bounded page of the owner's timeline after `cursor` (or from the start of the live turn, or of
    the live mission when `start` is "mission"), and the cursor to resume from. Whole JSONL lines only, so a torn
    final line is returned once it is complete. A handoff to the next turn or session, or the start of the next
    mission, appears as a marker in order. Nothing is locked or written."""
    limit = max(1, min(limit, PAGE_ITEMS))
    current, current_state = _current_mission(root)
    items: list[dict[str, Any]] = []
    if cursor is None:
        if current is None:
            return {"mission": None, "items": [], "cursor": None, "more": False}
        turns = mission_turns(repo, current_state)
        mission_id, state = current, current_state
        items.append(_mission_marker(current, current_state))
        if not turns:
            return {"mission": current, "items": items, "cursor": encode_cursor(current, None, None, 0), "more": False}
        session, turn = turns[0] if start == "mission" else turns[-1]
        offset, item_index = 0, 0
        items.append(_marker("turn", f"{session}/{turn}", session, turn))
    else:
        mission_id, session, turn, offset, item_index = decode_cursor(cursor)
        state = current_state if mission_id == current else _mission_state(root, mission_id)
        turns = mission_turns(repo, state)
        if session is not None and (session, turn) not in turns:
            # the cursor's turn is gone: resume at the live turn and say so rather than guess
            items.append(_marker("gap", "the earlier position is no longer available"))
            mission_id, state, turns = current or mission_id, current_state, mission_turns(repo, current_state)
            session, turn, offset = (*turns[-1], 0) if turns else (None, None, 0)
            item_index = 0
            if session:
                items.append(_marker("turn", f"{session}/{turn}", session, turn))
    chars = sum(len(i["text"]) for i in items)
    more = False
    while True:
        if session is None:
            if not turns:
                break
            session, turn, offset = (*turns[0], 0)
            item_index = 0
            items.append(_marker("turn", f"{session}/{turn}", session, turn))
            continue
        path = repo / ".agent-relay" / "sessions" / session / "turns" / str(turn) / "output.jsonl"
        try:
            with open(path, "rb") as handle:
                handle.seek(offset)
                chunk = handle.read(PAGE_READ)
        except OSError:
            chunk = b""
        complete = chunk[: chunk.rfind(b"\n") + 1]
        if not complete and len(chunk) == PAGE_READ:  # one event beyond the read bound: skip it, say so
            items.append({**_marker("gap", "an oversized event was skipped", session, turn), "offset": offset})
            offset += len(chunk)  # the rest of that line fails to parse and is skipped like a corrupt line
            more = True
            break
        for raw in complete.splitlines(keepends=True):
            try:
                event = json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                event = None
            found = [{**i, "session": session, "turn": turn, "offset": offset}
                     for i in (event_items(event, paths=True) if isinstance(event, dict) else [])]
            if item_index > len(found):
                raise CursorInvalid("cursor_invalid")
            for index in range(item_index, len(found)):
                entry = found[index]
                size = len(entry["text"]) + len(entry.get("detail", ""))
                if len(items) >= limit or chars + size > PAGE_CHARS:
                    item_index = index
                    more = True
                    break
                items.append(entry)
                chars += size
            if more:
                break
            offset += len(raw)
            item_index = 0
        if more or len(chunk) == PAGE_READ:
            more = True
            break
        position = turns.index((session, turn)) if (session, turn) in turns else len(turns)
        if position + 1 < len(turns):
            session, turn = turns[position + 1]
            offset = 0
            item_index = 0
            items.append(_marker("turn", f"{session}/{turn}", session, turn))
        elif mission_id != current and current is not None:
            mission_id, state, turns = current, current_state, mission_turns(repo, current_state)
            session, turn, offset = None, None, 0
            item_index = 0
            items.append(_mission_marker(current, current_state))
        else:
            break
        if len(items) >= limit:
            more = True
            break
    return {"mission": mission_id, "items": items, "cursor": encode_cursor(mission_id, session, turn, offset, item_index),
            "more": more}


def follow(root: Path, repo: Path, *, write: Callable[[str], None], poll: float = 1.0,
           stop: Callable[[], bool] = lambda: False, replay: bool = True) -> None:
    """Follow the owner's live turn. A new turn or session (handoff, provider switch, next task) is announced and
    followed; nothing is locked or written."""
    current: Path | None = None
    tail: Tail | None = None
    last_state = None
    while not stop():
        mission_id, turn, state = active_turn(root, repo)
        snap_state = ((state or {}).get("phase"), (state or {}).get("agent"), ((state or {}).get("mission") or {}).get("next"))
        if snap_state != last_state and state is not None:
            phase, agent, nxt = snap_state
            write(f"── missione {mission_id} · compito {(nxt or 0) + 1}/{((state or {}).get('mission') or {}).get('total', '?')}"
                  f" · {phase} · {agent or '?'}")
            last_state = snap_state
        if turn is not None and turn != current:
            current = turn
            write(f"── {turn.parent.parent.name}/{turn.name}")
            path = turn / "output.jsonl"
            tail = Tail(path, 0 if replay else (path.stat().st_size if path.exists() else 0))
            replay = True  # later turns are always shown from their start
        for event in tail.read() if tail else []:
            for line in render_event(event):
                write(line)
        time.sleep(poll)


# ---------------------------------------------------------------------------
# CLI


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="relay_observe.py", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("status", help="print the semantic snapshot as JSON")
    sub.add_parser("digest", help="print the Italian digest that the watcher would send now (nothing is sent)")
    p = sub.add_parser("follow", help="follow the owner's live turn in this terminal (read-only; Ctrl-C closes)")
    p.add_argument("--poll", type=float, default=1.0)
    p.add_argument("--no-replay", action="store_true", help="start at the end of the current turn")
    args = parser.parse_args(argv)
    root, repo, now = rc.control_root(), rc.repo_root(), rc.now_utc()
    if args.action == "status":
        snap = snapshot(root, repo, now)
        print(json.dumps({**snap, "incidents": incidents(snap, now)}, indent=1, ensure_ascii=False))
    elif args.action == "digest":
        since = rc.iso(now - timedelta(hours=2))
        print(digest_text(snapshot(root, repo, now), since=since, merges=done_lines(repo, since),
                          doing=doing_lines(repo, now)))
    else:
        try:
            follow(root, repo, write=lambda line: print(line, flush=True), poll=args.poll, replay=not args.no_replay)
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
