"""Spec 298: one read-only read model of running and recently finished long work.

Each source is read independently; an unreadable source becomes one group marked ``non disponibile`` and never
fails the panel. Nothing here starts, stops or writes anything.
"""

from __future__ import annotations

import functools
import json
import re
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, PrivateAttr

from app.core.database import open_sqlite_connection
from app.modules.coding import commitments_view, control_room, provider_quota, relay_monitor
from app.modules.coding.control_room import RegistryRow, parse_registry, short_title
from app.modules.coding.runtime_truth import CANONICAL_RUNTIME_REPOSITORY
from app.modules.coding.shared_reading import SharedReading
from app.modules.coding.waits import ActivityWait, read_waits
from app.modules.process_stack import dynamic_jobs

MAX_ROWS = 50
SERVER_STARTED = datetime.now(UTC).isoformat()
WINDOW = timedelta(hours=24)
LOG_LINES = 40
LOG_LINE_CHARS = 400
LOG_TAIL_BYTES = 65_536
WORKER_CLIS = frozenset({"claude", "codex", "gemini", "copilot", "agy"})
ACTIVE_MISSION = frozenset({"running", "checkpointed", "queued", "waiting"})
SCAN_FILES = 150

Runner = Literal["supervisione", "modello di lavoro", "motore locale", "lavoro notturno", "Claude"]
State = Literal["running", "done", "failed", "unknown"]
ActivityKind = Literal[
    "supervisor",
    "worker",
    "job",
    "dynamic",
    "research",
    "script",
    "generation",
    "ai_error",
    "download",
]


class ActivityProgress(BaseModel):
    done: float
    total: float
    unit: str
    per_second: float | None = None


class ActivityLink(BaseModel):
    kind: Literal["pr", "run", "file"]
    label: str
    target: str


class ActivityRow(BaseModel):
    # Local chat can use these only after checking ownership. Never serialise raw declarations in the panel.
    _workspace: str | None = PrivateAttr(default=None)
    _reference: str | None = PrivateAttr(default=None)
    _outputs: list[str] = PrivateAttr(default_factory=list)
    _spec: str | None = PrivateAttr(default=None)
    _has_result: bool = PrivateAttr(default=False)

    key: str
    kind: ActivityKind
    title: str
    runner: Runner
    started_at: str | None
    ended_at: str | None
    state: State
    state_word: str
    progress: ActivityProgress | None
    step: str | None
    outcome: str | None
    links: list[ActivityLink]


class ActivityGroup(BaseModel):
    id: str
    title: str
    state: Literal["ok", "non disponibile"]
    reason: str | None


class ActivityQuotaPool(BaseModel):
    label: str
    percent_free: int | None


class ActivityQuota(BaseModel):
    state: Literal["ok", "non disponibile"]
    pools: list[ActivityQuotaPool]


class ActivityRead(BaseModel):
    generated_at: str
    running: int
    rows: list[ActivityRow]
    groups: list[ActivityGroup]
    quota: ActivityQuota
    downloads: list[ActivityRow]
    downloads_empty: str
    waits: list[ActivityWait]


class ActivityDetailRead(BaseModel):
    state: Literal["ok", "refused", "not_found"]
    reason: str | None
    title: str | None
    label: str | None
    lines: list[str]


_ID_LIKE = re.compile(
    r"\b(?:j-\d{8}T\d{6}Z-[0-9a-f]{6}|m-\d{8}T\d{6}Z-[0-9a-f]{6}|L\d{14}-[0-9a-f]{4}|[0-9a-f]{7,40}"
    r"|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b"
)
_COMMAND_LIKE = re.compile(r"(?:^|\s)(?:\$ |python3?\b|git\s|pip\s|npm\s|node\s|bash\s|sh\s|scripts/|--[a-z])")
_SPEC_NUMBER = re.compile(r"\b(\d{3}[a-z]?)\b")

JOB_WORDS: dict[str, tuple[State, str]] = {
    "starting": ("running", "in avvio"),
    "running": ("running", "in corso"),
    "orphaned": ("unknown", "da verificare"),
    "unknown": ("unknown", "stato non verificabile da qui"),
    "succeeded": ("done", "completato"),
    "failed": ("failed", "non riuscito"),
    "cancelled": ("failed", "annullato"),
    "timeout": ("failed", "tempo scaduto"),
    "interrupted": ("failed", "interrotto"),
    "lost": ("failed", "perso"),
}
DYNAMIC_WORDS: dict[str, tuple[State, str]] = {
    "queued": ("running", "in coda"),
    "running": ("running", "in corso"),
    "succeeded": ("done", "completato"),
    "failed": ("failed", "non riuscito"),
    "cancelled": ("failed", "annullato"),
}
RUNNER_WORDS: dict[str, tuple[State, str]] = {**DYNAMIC_WORDS, "timeout": ("failed", "tempo scaduto")}
MISSION_WORDS = {
    "running": "in corso",
    "checkpointed": "in corso",
    "queued": "in coda",
    "waiting": "in attesa dei lavori registrati",
    "held": "in attesa di una tua verifica",
    "paused": "in pausa",
    "stopped": "fermo",
    "unknown": "stato non verificabile da qui",
}
AI_ERROR_WORDS = {
    "provider_error": "errore del fornitore",
    "route_unavailable": "nessun percorso disponibile",
    "validation_error": "risposta non valida",
    "config_error": "configurazione non valida",
}
NOT_VERIFIABLE = "stato non verificabile da qui"
UNAVAILABLE: Literal["non disponibile"] = "non disponibile"


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _visible(text: str, fallback: str) -> str:
    """A fixed phrase or readable title that never carries an id, a SHA or a command."""
    return fallback if _ID_LIKE.search(text) or _COMMAND_LIKE.search(text) else text


def _recent(ended: str | None, now: datetime) -> bool:
    moment = _parse(ended)
    return moment is None or now - moment <= WINDOW


def _registry() -> dict[str, RegistryRow]:
    try:
        text = (relay_monitor.REPO_ROOT / "docs" / "specs" / "STATUS.md").read_text(encoding="utf-8")
    except OSError:
        return {}
    return parse_registry(text)[0]


def _spec_id(spec: Any) -> str | None:
    match = _SPEC_NUMBER.search(str(spec or ""))
    return match.group(1) if match else None


def _spec_title(spec: RegistryRow | None, spec_id: str | None) -> str | None:
    if spec is not None:
        return short_title(spec.name)
    if spec_id is None:
        return None
    return control_room.worktree_spec_title(relay_monitor.REPO_ROOT / "docs" / "specs", spec_id)


def _titled(phrase: str, title: str | None) -> str:
    return _visible(f"{phrase}: {title}", phrase) if title else phrase


def _spec_links(spec: RegistryRow | None) -> list[ActivityLink]:
    if spec is None:
        return []
    return [ActivityLink(kind="pr", label="Apri la modifica", target=f"https://github.com/{CANONICAL_RUNTIME_REPOSITORY}/pull/{n}")
            for n in spec.implementation_prs[:2]]


def _supervisor_rows(now: datetime, registry: dict[str, RegistryRow],
                     snapshot: Callable[[], dict[str, Any]] | None = None) -> list[ActivityRow]:
    root = relay_monitor.control_root()
    if not root.is_dir():
        raise OSError("owner_state_missing")
    snap = snapshot() if snapshot else relay_monitor.recent_snapshot(now)
    if snap.get("state") == "refused":
        raise OSError("snapshot_refused")
    mission = snap.get("mission")
    if not isinstance(mission, dict) or not mission.get("task"):
        if snap.get("state") == "unknown" and snap.get("reason"):
            raise OSError(str(snap["reason"]))
        return []
    state = str(snap.get("state") or "unknown")
    word = MISSION_WORDS.get(state, NOT_VERIFIABLE)
    since = snap.get("waiting_since") or (snap.get("turn") or {}).get("at") or snap.get("at")
    rows = [ActivityRow(
        key="mission", kind="supervisor", title="Il supervisore sta portando avanti il lavoro" if state in ACTIVE_MISSION else "Supervisore",
        runner="supervisione", started_at=since, ended_at=None,
        state="running" if state in ACTIVE_MISSION else "unknown", state_word=word, progress=None,
        step=word, outcome=None, links=[])]
    if mission.get("agent") and state in ("running", "checkpointed"):
        rows.append(ActivityRow(
            key="worker", kind="worker", title="Un modello di lavoro sta svolgendo il compito",
            runner="modello di lavoro", started_at=since, ended_at=None, state="running", state_word="in corso",
            progress=None, step="sto lavorando al compito assegnato", outcome=None, links=[]))
    return rows


def _job_runner(job: dict[str, Any]) -> Runner:
    """A worker model when the job launches a worker CLI, otherwise local computation."""
    argv = " ".join(str(part) for part in job.get("argv") or [])
    return "modello di lavoro" if WORKER_CLIS & set(re.findall(r"[a-z]+", argv)) else "motore locale"


def _job_rows(now: datetime, registry: dict[str, RegistryRow]) -> list[ActivityRow]:
    rj = relay_monitor.observe().rc.relay_jobs
    root = relay_monitor.control_root()
    paths = sorted(rj.jobs_dir(root).glob("j-*.json"), reverse=True)[:SCAN_FILES]
    rows: list[ActivityRow] = []
    for path in paths:
        job = rj.load(path.stem, root)
        if job is None:
            continue
        status = str(rj.effective_status(job))
        kind, word = JOB_WORDS.get(status, ("unknown", NOT_VERIFIABLE))
        if kind != "running" and len(rows) >= MAX_ROWS:  # enough of the ended ones; what still runs may be older
            continue
        ended = job.get("ended_at") if kind in ("done", "failed") else None
        if kind in ("done", "failed") and not _recent(ended or job.get("created_at"), now):
            continue
        spec_id = _spec_id(job.get("spec"))
        spec = registry.get(spec_id) if spec_id else None
        rows.append(ActivityRow(
            key=f"job:{job['id']}", kind="job",
            title=_titled("Un lavoro di calcolo registrato", _spec_title(spec, spec_id)),
            runner=_job_runner(job), started_at=job.get("started_at") or job.get("created_at"), ended_at=ended,
            state=kind, state_word=word, progress=None,
            step="sto elaborando" if kind == "running" else None,
            outcome=word if kind in ("done", "failed") else None, links=_spec_links(spec)))
        rows[-1]._reference = path.stem
        rows[-1]._spec = spec_id
        if isinstance(job.get("outputs"), list):
            rows[-1]._outputs = [ref for ref in job["outputs"][:8] if isinstance(ref, str)]
    return rows


def _dynamic_rows(now: datetime, registry: dict[str, RegistryRow]) -> list[ActivityRow]:
    rows = []
    for record in dynamic_jobs.list_recent(MAX_ROWS):
        kind, word = DYNAMIC_WORDS.get(str(record.get("status")), ("unknown", NOT_VERIFIABLE))
        ended = record.get("finished_at") if kind in ("done", "failed") else None
        if kind in ("done", "failed") and not _recent(ended or record.get("created_at"), now):
            continue
        fraction = record.get("progress")
        progress = (ActivityProgress(done=round(min(1.0, max(0.0, float(fraction))) * 100), total=100, unit="%")
                    if kind == "running" and isinstance(fraction, (int, float)) and not isinstance(fraction, bool) else None)
        rows.append(ActivityRow(
            key=f"dynamic:{record.get('workspace_id')}/{record.get('job_id')}", kind="dynamic",
            title="Una simulazione dinamica", runner="motore locale",
            started_at=record.get("started_at") or record.get("created_at"), ended_at=ended, state=kind,
            state_word=word, progress=progress, step="sto simulando" if kind == "running" else None,
            outcome=word if kind in ("done", "failed") else None,
            links=[ActivityLink(kind="run", label="Apri il processo", target="/design/process")]))
        rows[-1]._workspace = record.get("workspace_id")
        rows[-1]._reference = record.get("job_id")
        rows[-1]._has_result = bool(record.get("artifacts"))
    return rows


def _script_rows(now: datetime, registry: dict[str, RegistryRow]) -> list[ActivityRow]:
    cutoff = _iso(now - WINDOW)
    with open_sqlite_connection(read_only=True) as connection:
        found = connection.execute(
            "SELECT workspace_id, simulation_run_id, status, created_at, updated_at FROM runner_jobs "
            "WHERE status IN ('queued', 'running') OR updated_at >= ? ORDER BY created_at DESC LIMIT ?",
            (cutoff, MAX_ROWS)).fetchall()
    rows = []
    for index, record in enumerate(found):
        kind, word = RUNNER_WORDS.get(str(record["status"]), ("unknown", NOT_VERIFIABLE))
        rows.append(ActivityRow(
            key=f"script:{index}:{record['created_at']}", kind="script", title="Un'esecuzione di script",
            runner="motore locale", started_at=record["created_at"],
            ended_at=record["updated_at"] if kind in ("done", "failed") else None, state=kind, state_word=word,
            progress=None, step="sto eseguendo lo script" if kind == "running" else None,
            outcome=word if kind in ("done", "failed") else None,
            links=[ActivityLink(kind="run", label="Apri le esecuzioni", target="/runs")]))
        rows[-1]._workspace = record["workspace_id"]
        rows[-1]._reference = record["simulation_run_id"]
    return rows


def _flow_rows(now: datetime, registry: dict[str, RegistryRow]) -> list[ActivityRow]:
    # Answers live in this server: one begun before it started ended with the previous server.
    cutoff = max(_iso(now - WINDOW), SERVER_STARTED)
    with open_sqlite_connection(read_only=True) as connection:
        found = connection.execute(
            "SELECT f.created_at, f.requested_route_class AS route, i.id IS NOT NULL AS in_chat FROM ai_flows f "
            "LEFT JOIN ai_thread_interactions i ON i.flow_id = f.id WHERE f.state = 'running' AND f.created_at >= ? "
            "ORDER BY f.created_at DESC LIMIT ?", (cutoff, MAX_ROWS)).fetchall()
    # The agent answers a chat one step at a time, and the running step has a flow of its own: not another answer.
    steps = sum(1 for record in found if record["in_chat"] and record["route"] == "hermes:agent")
    others = [record for record in found if not record["in_chat"]]
    found = [record for record in found if record["in_chat"]] + others[steps:]
    return [ActivityRow(
        key=f"flow:{index}:{record['created_at']}", kind="generation",
        title="Jarvis risponde in chat" if record["in_chat"] else "Una risposta in generazione",
        runner="motore locale", started_at=record["created_at"], ended_at=None, state="running",
        state_word="in corso", progress=None, step="sto generando il testo", outcome=None, links=[])
        for index, record in enumerate(found)]


def _ai_error_rows(now: datetime, registry: dict[str, RegistryRow]) -> list[ActivityRow]:
    cutoff = _iso(now - WINDOW)
    with open_sqlite_connection(read_only=True) as connection:
        found = connection.execute(
            "SELECT status, created_at FROM ai_jobs WHERE status IN (?, ?, ?, ?) AND created_at >= ? "
            "AND COALESCE(error_type, '') <> 'stopped' "  # by the user, or to give a question the model
            "ORDER BY created_at DESC LIMIT ?",
            (*AI_ERROR_WORDS, cutoff, MAX_ROWS)).fetchall()
    return [ActivityRow(
        key=f"ai:{index}:{record['created_at']}", kind="ai_error", title="Una chiamata AI non è andata a buon fine",
        runner="motore locale", started_at=record["created_at"], ended_at=record["created_at"], state="failed",
        state_word="non riuscito", progress=None, step=None, outcome=AI_ERROR_WORDS.get(str(record["status"])),
        links=[]) for index, record in enumerate(found)]


def _research_rows(now: datetime, _registry: dict[str, RegistryRow]) -> list[ActivityRow]:
    from app.modules.memory import research_jobs

    rows: list[ActivityRow] = []
    for rec in research_jobs.list_recent_for_activity(MAX_ROWS):
        status = str(rec.get("status") or "")
        started = rec.get("started_at") or rec.get("created_at")
        ended = rec.get("ended_at")
        if status not in {"queued", "running"} and not _recent(ended or started, now):
            continue
        if status in {"queued", "running"}:
            state: State = "running"
            state_word = "in coda" if status == "queued" else "in corso"
            outcome: str | None = None
        elif status == "completed":
            state = "done"
            state_word = "completata"
            outcome = "rapporto pronto"
        else:
            state = "failed"
            state_word = "interrotta" if status == "interrupted" else "non riuscita"
            outcome = state_word
        question = _visible(str(rec.get("question") or ""), "Ricerca in secondo piano")
        rows.append(
            ActivityRow(
                key=f"research:{rec['job_id']}",
                kind="research",
                title=f"Ricerca: {question[:90]}",
                runner="motore locale",
                started_at=started if isinstance(started, str) else None,
                ended_at=ended if isinstance(ended, str) else None,
                state=state,
                state_word=state_word,
                progress=None,
                step="raccolta fonti" if status == "running" else None,
                outcome=outcome,
                links=[],
            )
        )
        rows[-1]._workspace = rec.get("workspace_id")
        rows[-1]._reference = rec.get("job_id")
        rows[-1]._has_result = bool(rec.get("brief"))
    return rows


SOURCES: list[tuple[str, str, Callable[[datetime, dict[str, RegistryRow]], list[ActivityRow]]]] = [
    ("supervisor", "Supervisione", _supervisor_rows),
    ("jobs", "Lavori registrati", _job_rows),
    ("dynamic", "Simulazioni dinamiche", _dynamic_rows),
    ("research", "Ricerche in secondo piano", _research_rows),
    ("scripts", "Esecuzioni di script", _script_rows),
    ("flows", "Generazioni locali", _flow_rows),
    ("ai_errors", "Chiamate AI non riuscite", _ai_error_rows),
]


def _quota() -> ActivityQuota:
    try:
        providers = provider_quota.quotas_soon().get("providers") or []
        pools = []
        for provider in providers:
            free = [w["remaining_percent"] for w in provider.get("windows") or []
                    if isinstance(w.get("remaining_percent"), (int, float)) and not isinstance(w["remaining_percent"], bool)]
            pools.append(ActivityQuotaPool(label=str(provider.get("label") or provider.get("provider")),
                                           percent_free=round(min(free)) if free else None))
        return ActivityQuota(state="ok", pools=pools)
    except Exception:  # noqa: BLE001 - quota is one line; its failure must not fail the panel
        return ActivityQuota(state="non disponibile", pools=[])


def _sort_key(row: ActivityRow) -> datetime:
    return _parse(row.started_at) or _parse(row.ended_at) or datetime.min.replace(tzinfo=UTC)


def _download_rows(now: datetime) -> list[ActivityRow]:
    root = relay_monitor.control_root()
    d_dir = root / "downloads"
    if not d_dir.is_dir():
        return []
    paths = sorted(d_dir.glob("*.json"), reverse=True)[:SCAN_FILES]
    rows: list[ActivityRow] = []
    for path in paths:
        if len(rows) >= MAX_ROWS:
            break
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(data, dict):
            continue
        state = str(data.get("state") or "")
        if state not in ("running", "succeeded", "failed"):
            continue
        ended = data.get("ended_at") if state in ("succeeded", "failed") else None
        if state in ("succeeded", "failed") and not _recent(ended or data.get("started_at"), now):
            continue

        label = str(data.get("label") or data.get("file_name") or "file")
        title = _visible(f"Download di {label}", "Download di un file")

        if state == "running":
            # A running download rewrites its record while bytes arrive; the writer's pid may live in another
            # namespace, so only the age of the last write is evidence, and silence proves nothing either way.
            try:
                is_stale = now - datetime.fromtimestamp(path.stat().st_mtime, tz=UTC) > timedelta(minutes=2)
            except OSError:
                is_stale = True
            if is_stale:
                if not _recent(_iso(datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)), now):
                    continue  # its writer ended without saying so, long ago
                row_state: State = "unknown"
                state_word = "da verificare"
                step = None
                outcome = None
            else:
                row_state = "running"
                state_word = "in corso"
                step = "sto scaricando"
                outcome = None
        elif state == "succeeded":
            row_state = "done"
            state_word = "completato"
            step = None
            outcome = "completato"
        elif state == "failed":
            row_state = "failed"
            state_word = "non riuscito"
            step = None
            reason = str(data.get("reason") or "").strip()
            outcome = _visible(f"non riuscito: {reason}", "non riuscito") if reason else "non riuscito"
        else:
            continue

        bytes_done = data.get("bytes_done")
        bytes_total = data.get("bytes_total")
        progress: ActivityProgress | None = None
        if (
            isinstance(bytes_total, (int, float))
            and not isinstance(bytes_total, bool)
            and bytes_total > 0
        ):
            done_val = (
                float(bytes_done)
                if isinstance(bytes_done, (int, float)) and not isinstance(bytes_done, bool)
                else 0.0
            )
            progress = ActivityProgress(
                done=round(done_val / (1024 * 1024), 1),
                total=round(float(bytes_total) / (1024 * 1024), 1),
                unit="MB",
                per_second=round(float(speed) / (1024 * 1024), 2)
                if row_state == "running" and isinstance(speed := data.get("bytes_per_second"), (int, float)) else None,
            )

        row_id = str(data.get("id") or path.stem)
        rows.append(
            ActivityRow(
                key=f"download:{row_id}",
                kind="download",
                title=title,
                runner="Claude" if data.get("by") == "Claude" else "motore locale",
                started_at=data.get("started_at"),
                ended_at=ended,
                state=row_state,
                state_word=state_word,
                progress=progress,
                step=step,
                outcome=outcome,
                links=[],
            )
        )
    rows.sort(key=_sort_key, reverse=True)
    return rows[:MAX_ROWS]


def _panel_rows(now: datetime, snapshot: Callable[[], dict[str, Any]]) -> tuple[list[ActivityRow], list[ActivityGroup]]:
    registry = _registry()
    rows: list[ActivityRow] = []
    groups: list[ActivityGroup] = []
    for source_id, title, reader in SOURCES:
        try:
            rows.extend(_supervisor_rows(now, registry, snapshot) if source_id == "supervisor" else reader(now, registry))
            groups.append(ActivityGroup(id=source_id, title=title, state="ok", reason=None))
        except Exception:  # noqa: BLE001 - one unreadable source never fails the whole panel
            reason = "stato del supervisore non leggibile" if source_id == "supervisor" else "lettura non riuscita"
            groups.append(ActivityGroup(id=source_id, title=title, state=UNAVAILABLE, reason=reason))
    rows.sort(key=_sort_key, reverse=True)
    # What still runs is never cut away by what ended after it started.
    room = MAX_ROWS - sum(1 for row in rows if row.state == "running")
    kept = {id(row) for row in [row for row in rows if row.state != "running"][:max(0, room)]}
    return [row for row in rows if row.state == "running" or id(row) in kept][:MAX_ROWS], groups


def _work_items(rows: list[ActivityRow], workspace_id: str) -> list[dict[str, Any]]:
    """Only native references belonging to the current workspace, plus host-wide Relay job IDs."""
    items: list[dict[str, Any]] = []
    for row in sorted(rows, key=lambda r: r.state != "running"):
        if row.kind not in {"job", "dynamic", "research", "script"}:
            continue
        if row.kind != "job" and row._workspace != workspace_id:
            continue
        ref = row._reference
        # Only the actual producer identifier formats may enter model context.
        pattern = (r"j-\d{8}T\d{6}Z-[0-9a-f]{6}" if row.kind == "job" else
                   r"res-[0-9a-f]{16}" if row.kind == "research" else
                   r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
        if not isinstance(ref, str) or not re.fullmatch(pattern, ref):
            continue
        item: dict[str, Any] = {"kind": row.kind, "id": ref, "state": row.state}
        if row.progress:
            item["progress_percent"] = row.progress.done
        if row.kind == "job":
            item["declared_outputs"] = row._outputs
            if row._spec:
                item["spec"] = row._spec
        elif row.kind == "script":
            item["simulation_run"] = "/runs"
        elif row._has_result:
            item["recorded_result"] = "dynamic artifacts" if row.kind == "dynamic" else "research brief"
        items.append(item)
    return items


_OFFLINE = SharedReading()


def local_evidence(workspace_id: str | None = None) -> dict[str, Any]:
    """Offline Adesso aggregates for private chat. Exclude titles, logs, quota and wait refreshes."""
    now = datetime.now(UTC)
    supervisor = "unknown"

    def offline_snapshot() -> dict[str, Any]:
        nonlocal supervisor
        root = relay_monitor.control_root()
        if not any((root / name).exists() for name in ("serve.lock", "missions", "STOP", "roadmap.json")):
            raise OSError("owner_state_missing")
        # The panel's full monitor resolves the checkout and enriches the ledger via Git.
        snap = _OFFLINE.get(str(root), lambda: relay_monitor.observe().snapshot(
            root, relay_monitor.REPO_ROOT, now, ledger=lambda _: []))
        if snap is None:
            raise OSError("owner_state_slow")
        state = snap.get("state")
        if state in MISSION_WORDS or state in ("idle", "verified_complete"):
            supervisor = state
        if snap.get("stop") and snap.get("owner") is True:
            supervisor = "stop_requested"
        return snap

    rows, groups = _panel_rows(now, offline_snapshot)
    missing = {group.id for group in groups if group.state != "ok"}
    if supervisor == "unknown":
        missing.add("supervisor")
    try:
        root = relay_monitor.control_root()
        if not (root / "jobs").is_dir():
            missing.add("jobs")
        if not (root / "downloads").is_dir():
            missing.add("downloads")
        downloads = _download_rows(now)
    except Exception:  # noqa: BLE001 - separate from the main panel
        missing.add("downloads")
        downloads = []

    running = Counter(row.kind for row in rows if row.state == "running")
    items = _work_items(rows, workspace_id) if workspace_id else []
    return {
        "work_items": items,
        "adesso": {
            "generated_at": _iso(now), "window_hours": int(WINDOW.total_seconds() // 3600),
            "row_limit": MAX_ROWS, "visible_rows": len(rows),
            "running": sum(running.values()), "running_by_kind": dict(running),
            "by_state": dict(Counter(row.state for row in rows)),
            "supervisor": supervisor, "unavailable_sources": sorted(missing),
            "downloads_by_state": dict(Counter(row.state for row in downloads)),
            "scope": "Bounded panel rows, active or recently ended. Counts overlap, running includes generation "
                     "which may be this answer. Downloads counted separately. Individual references are scoped and limited. Absence is inconclusive.",
        },
        "commitments": commitments_view.local_counts(),
    }


def read(now: datetime | None = None) -> ActivityRead:
    now = now or datetime.now(UTC)
    snapshot = functools.cache(lambda: relay_monitor.recent_snapshot(now))  # read once for the rows and for the waits
    rows, groups = _panel_rows(now, snapshot)
    downloads: list[ActivityRow] = []
    try:
        downloads = _download_rows(now)
    except Exception:  # noqa: BLE001
        downloads = []

    return ActivityRead(
        generated_at=_iso(now),
        running=sum(1 for r in rows if r.state == "running"),
        rows=rows,
        groups=groups,
        quota=_quota(),
        downloads=downloads,
        downloads_empty="nessun download registrato",
        waits=read_waits(now, snapshot),
    )


def _log_path(job: dict[str, Any], root: Path) -> Path | None:
    """The job's log, only when it lives inside the jobs directory."""
    try:
        path = Path(str(job.get("log"))).resolve()
        return path if path.parent == relay_monitor.observe().rc.relay_jobs.jobs_dir(root).resolve() else None
    except (OSError, ValueError):
        return None


def detail(key: str, now: datetime | None = None) -> ActivityDetailRead:
    """The last log lines of one registered job, refused on a secret and with host paths scrubbed."""
    empty = ActivityDetailRead(state="not_found", reason=None, title=None, label=None, lines=[])
    if not key.startswith("job:"):
        return empty
    rj = relay_monitor.observe().rc.relay_jobs
    root = relay_monitor.control_root()
    job_id = key[4:]
    if not rj.ID_RE.fullmatch(job_id) or (job := rj.load(job_id, root)) is None:
        return empty
    lines: list[str] = []
    path = _log_path(job, root)
    if path is not None:
        try:
            with path.open("rb") as handle:
                handle.seek(max(0, path.stat().st_size - LOG_TAIL_BYTES))
                tail = handle.read().decode("utf-8", errors="replace")
            lines = [line[:LOG_LINE_CHARS] for line in tail.splitlines()[-LOG_LINES:]]
        except OSError:
            lines = []
    checked = relay_monitor._checked({"label": str(job.get("label") or ""), "lines": lines}, snapshot_paths=True)
    if checked.get("state") == "refused":
        return ActivityDetailRead(state="refused", reason=str(checked.get("reason")), title=None, label=None, lines=[])
    spec_id = _spec_id(job.get("spec"))
    spec = _registry().get(spec_id) if spec_id else None
    return ActivityDetailRead(state="ok", reason=None,
                              title=_titled("Un lavoro di calcolo registrato", _spec_title(spec, spec_id)),
                              label=checked["label"] or None, lines=checked["lines"])
