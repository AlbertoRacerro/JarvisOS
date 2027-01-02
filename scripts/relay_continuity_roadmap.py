"""Roadmap continuation and serve command for relay_continuity (spec 265)."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import signal
import sys
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

if "relay_continuity_common" not in sys.modules:
    _SPEC = importlib.util.spec_from_file_location(
        "relay_continuity_common", Path(__file__).resolve().parent / "relay_continuity_common.py"
    )
    assert _SPEC and _SPEC.loader
    _MOD = importlib.util.module_from_spec(_SPEC)
    sys.modules["relay_continuity_common"] = _MOD
    _SPEC.loader.exec_module(_MOD)
from relay_continuity_common import (  # noqa: E402
    EXIT_RESTART,
    MISSION_SCHEMA,
    ROADMAP_RECHECK_MAX_SECONDS,
    ROADMAP_RECHECK_SECONDS,
    devctx,
    host_ops,
    iso,
    load_sibling,
    now_utc,
    parse_ts,
    relay_connectors,
    relay_jobs,
)

load_sibling("relay_continuity_turns", "relay_continuity_turns.py")
from relay_continuity_turns import (  # noqa: E402
    TurnReport,
    classify_turn,
    last_turn_dir,
)

load_sibling("relay_continuity_state", "relay_continuity_state.py")
from relay_continuity_state import (  # noqa: E402
    Lock,
    StateCorrupt,
    Store,
    default_state,
)

load_sibling("relay_continuity_notify", "relay_continuity_notify.py")
from relay_continuity_notify import (  # noqa: E402
    SAFE_MISSION_FILE_RE,
    Notifier,
)

free_model_monitor = load_sibling("free_model_monitor", "free_model_monitor.py")

load_sibling("relay_continuity_adapters", "relay_continuity_adapters.py")
from relay_continuity_adapters import (  # noqa: E402
    _reap_zombies,
    become_subreaper,
    live_conflicts,
)

load_sibling("relay_continuity_probes", "relay_continuity_probes.py")
from relay_continuity_probes import (  # noqa: E402
    Runner,
    final_relay_status,
    final_text,
    human_input_after,
)

load_sibling("relay_continuity_supervisor", "relay_continuity_supervisor.py")
from relay_continuity_supervisor import (  # noqa: E402
    Supervisor,
    _read_relay_texts,
    check_and_request_release_update,
    control_root,
    default_auth_cred_fingerprint,
    default_auth_probe,
    fast_forward_main_checkout,
    make_host,
    release_sha,
    renewal_check,
    repo_root,
)

load_sibling("relay_continuity_missions", "relay_continuity_missions.py")
from relay_continuity_missions import (  # noqa: E402
    in_sandbox,
    load_missions,
    mission_status,
    mission_store,
    missions_dir,
    serve_step,
    unreadable_mission,
    validate_mission,
    webhook_sender,
    write_json_atomic,
)

# ---------------------------------------------------------------------------
# Roadmap continuation (spec 203): the owner keeps one coordinator cycle queued; the turn chooses the work

ROADMAP_NO_PROGRESS = 1  # a ledger-only cycle must not launch another model turn
ROADMAP_LOCK_WAIT = 120.0  # seconds `roadmap start|stop` waits for an owner step (bounded by its ls-remote)
ROADMAP_TASK = (
    "Roadmap continuation cycle {cycle}. You are the coordinator of docs/PROCESS.md: the senior developer responsible for "
    "JarvisOS. The maintainer is its CEO. They say what they want, why, and what matters most; you decide how, when, in what "
    "order and with whom, and you answer for the whole product, not for a list of items. "
    "Run `devctx.py recover` once at cycle start (never in parallel) and start from its Last cycle handoff and from your "
    "plan; recover existing PRs, worktrees and claims before creating new ones. "
    "Think before you pick. The goal is the program with which an engineer designs a plant from start to end and compares "
    "variants alone; finished designs or variants made for the maintainer are worth nothing. Details are in the operator "
    "mission brief. Ask what brings that closer now, what blocks "
    "the most other work, and what has become pointless. When a request is new, weigh it against the whole plan: what it "
    "unblocks, what already queued it makes urgent, what must come first, what it replaces. The order written in the "
    "register and in older directives is a starting point: change it when you see better, with one reason "
    "(`commitments.py move ... --reason`), pause/resume held items (`commitments.py pause|resume`), and leave in place "
    "only what the maintainer calls binding. When a PR completes only part of a requirement, NEVER mark the whole requirement "
    "`done`—use `commitments.py partial-done <id> --completed ... --remaining ...` so only the finished part moves to `done` "
    "and only the remaining work stays open. Use `commitments.py queue` for the active ordered queue (paused items are hidden). "
    "Do not reshuffle without new information, and finish what is nearly done. "
    "A request is evidence of the goal, not an order to the letter: when a better way to the goal exists, take it and tell the "
    "maintainer why; when a request is naive or wasteful, say so with your recommendation (`devctx.py note question`). Ask "
    "first only if it changes the goal itself or falls under section 7. "
    "Before building a new capability or mechanism, look at how research and professionals solve it; a small fix does not "
    "need that. "
    "Read the whole of what a worker hands in and judge architecture, logic and usefulness; send back what only serves the "
    "case at hand. From medium risk up, a mid-tier model does the line-level pass. "
    "When you do not understand what the maintainer means, ask an open question (`devctx.py note question`, no options "
    "needed): they answer in their own words on Slack. "
    "Keep `plan.json` in the control root as your working memory: the goal, the steps as outcomes the maintainer "
    "would recognise, and in each note why it stands there and what it depends on. Rewrite it when your view changes; the "
    "next session knows only what you wrote. "
    "While useful work is open, somebody is working on it; the supervisor only keeps you running and enforces the safety "
    "limits. "
    "Work on several fronts at once: delegate whole tasks (readiness, implementation, tests, PR, CI fixes) to several "
    "workers, each in its own worktree on files nobody else is editing, and keep choosing, reviewing, integrating and "
    "merging yourself. Launch long runs as registered jobs and go on: a running job or CI blocks only the work that needs "
    "its result, and a problem or a question parks only its own task. In doubt on a reversible choice take the option you "
    "would recommend and note it. Planned product implementation starts from `ready`; readiness is yours to give after "
    "your own critical review (docs/PROCESS.md section 3), and with nothing ready you prepare the next item. "
    "Apply only the maintainer interruption classes in docs/PROCESS.md. Do not submit missions or change roadmap mode. "
    "Before ending, push and record a `devctx.py note` naming the head, what is still running, the remaining items, the "
    "next directive item and next step. End with RELAY_STATUS propose_done when this cycle's work is merged or "
    "checkpointed: the next cycle starts at once. RELAY_STATUS continue keeps this session going; list what you left "
    "running as plain lines `JOB-WAIT: <job id>` or `CI-WAIT: <pr number>@<full 40-character head sha>`, which never "
    "suspend you. Only when nothing useful can proceed, end with RELAY_STATUS continue and a line `NOTHING-ELSE: <why>`: "
    "you then pause until a job or CI finishes or the maintainer writes, and are asked again within minutes. RELAY_STATUS blocked, after a `devctx.py note question` or `blocker`, is for when every remaining "
    "item needs the maintainer."
)


def roadmap_path(root: Path) -> Path:
    return root / "roadmap.json"


def load_roadmap(root: Path) -> dict[str, Any] | None:
    """The roadmap record, None when roadmap mode was never started, or {"corrupt": True}."""
    try:
        data = json.loads(roadmap_path(root).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError):
        return {"corrupt": True}
    return data if isinstance(data, dict) else {"corrupt": True}


def remote_fingerprint(repo: Path, run: Runner = devctx.run) -> str | None:
    """Digest of the remote branch heads; None when they cannot be read."""
    code, out = run(["git", "ls-remote", "--heads", "origin"], cwd=repo, timeout=60)
    return hashlib.sha256(out.encode()).hexdigest()[:16] if code == 0 and out.strip() else None


def roadmap_job_ids(root: Path) -> list[str]:
    """Registered jobs are durable work even before their remote result is committed."""
    return sorted(job["id"] for job in relay_jobs.all_jobs(root))


def roadmap_job_states(root: Path) -> dict[str, str]:
    return {job["id"]: relay_jobs.effective_status(job) for job in relay_jobs.all_jobs(root)}


def roadmap_register_mark(root: Path) -> int:
    """Size of the append-only commitment register: requirements verified or closed are progress too (directive L20261221223750-11e3)."""
    try:
        return (root.parent / "commitments" / "events.jsonl").stat().st_size
    except OSError:
        return 0


def roadmap_pr_ids(repo: Path, run: Runner = devctx.run) -> list[int] | None:
    """Open PR creation is progress even if its branch was pushed in an earlier cycle."""
    code, out = run(["gh", "pr", "list", "--state", "open", "--limit", "1000", "--json", "number"],
                    cwd=repo, timeout=30)
    if code != 0:
        return None
    try:
        rows = json.loads(out)
        return sorted(row["number"] for row in rows) if isinstance(rows, list) else None
    except (json.JSONDecodeError, KeyError, TypeError):
        return None


def roadmap_ci_fingerprint(repo: Path, run: Runner = devctx.run) -> str | None:
    """Read recent CI transitions without launching a model turn."""
    code, out = run(["gh", "run", "list", "--limit", "20", "--json",
                     "databaseId,status,conclusion,updatedAt,headSha"], cwd=repo, timeout=30)
    if code != 0:
        return None
    try:
        rows = json.loads(out)
    except json.JSONDecodeError:
        return None
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()[:16] if isinstance(rows, list) else None


def roadmap_lock(root: Path, wait: float = 0.0) -> Lock | None:
    """Serializes every read-modify-write of roadmap.json (owner step, start, stop). None: still busy after `wait`."""
    lock = Lock(root / "roadmap.lock")
    deadline = time.monotonic() + wait
    while not lock.acquire():
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.5)
    return lock


def _ledger_human_after(repo: Path, paused_at: str | None) -> bool | None:
    """Human ledger input after the pause; None means the ledger could not be read."""
    if not paused_at:
        return False
    try:
        env = devctx.default_env(repo)
        entries = devctx.read_ledger(env)
    except OSError:
        return None
    return human_input_after(entries, paused_at, relay_texts=_read_relay_texts(env),
                             data_root=os.environ.get("JARVISOS_DATA_ROOT"), control=env.control)


def maintainer_or_hostops_after(repo: Path, paused_at: str | None) -> bool:
    """Durable human input or a verified completed host operation wakes a stalled roadmap."""
    ledger_wake = _ledger_human_after(repo, paused_at)
    if ledger_wake is not False:
        return ledger_wake is True
    if not paused_at:
        return False
    try:
        paths = host_ops.Paths(Path.home())
        for path in paths.receipts.iterdir():
            if not host_ops.REQUEST_NAME_RE.fullmatch(path.name):
                continue
            receipt, _ = host_ops.load_receipt(paths, path.name[:-5])
            if (receipt and receipt.get("outcome") in ("ok", "refused", "failed", "cancelled", "timeout")
                    and str(receipt.get("finished_at") or "") > paused_at):
                return True
    except OSError:
        return False
    return False


def roadmap_step(root: Path, repo: Path, *, fingerprint: Callable[[], str | None],
                 submit: Callable[[str, list[dict[str, Any]], str], tuple[dict[str, Any] | None, str | None]],
                 now: Callable[[], datetime] = now_utc) -> str | None:
    """Called only when every mission is complete or cancelled. Settles the last cycle once, then submits the next
    or pauses. None: roadmap mode is off. Otherwise `roadmap:submitted:<id>`, `roadmap:paused:<reason>`,
    `roadmap:waiting:<why>` or `roadmap:corrupt`."""
    lock = roadmap_lock(root)
    if lock is None:
        return "roadmap:waiting:busy"  # a `roadmap start|stop` is changing it
    try:
        return _roadmap_step(root, repo, fingerprint=fingerprint, submit=submit, now=now)
    finally:
        lock.release()


def _roadmap_step(root: Path, repo: Path, *, fingerprint: Callable[[], str | None],
                  submit: Callable[[str, list[dict[str, Any]], str], tuple[dict[str, Any] | None, str | None]],
                  now: Callable[[], datetime]) -> str | None:
    road = load_roadmap(root)
    if road is not None and road.get("corrupt"):
        return "roadmap:corrupt"  # never read as "off": nothing is submitted until it is inspected
    if road is None or not road.get("enabled"):
        return None
    if road.get("paused"):
        waits = road.get("hostops_wait")
        jobs = road.get("job_wait")
        uncertain = []
        observed_jobs = {}
        if isinstance(jobs, list):
            for job_id in jobs:
                if not isinstance(job_id, str) or not relay_jobs.ID_RE.fullmatch(job_id):
                    continue
                job = relay_jobs.load(job_id, root)
                if job is not None:
                    observed_jobs[job_id] = relay_jobs.effective_status(job)
                    if observed_jobs[job_id] == "unknown":
                        uncertain.append(job_id)
        observation_key = None
        if uncertain:
            try:
                observation_key = os.readlink("/proc/self/ns/pid") + ":" + ",".join(sorted(uncertain))
            except OSError:
                pass
        # The first job to finish gives the coordinator something to do; it never waits for the slowest one.
        finished = [i for i in jobs if observed_jobs.get(i) in relay_jobs.TERMINAL
                    and i not in road.get("jobs_told", [])] if isinstance(jobs, list) else []
        recheck = parse_ts(road.get("recheck_at"))
        listen_since = road.get("listen_since") or road.get("paused_at")

        def resume(event: str, *, quiet: bool = False, **fields: Any) -> None:
            road.update(paused=None, paused_at=None)
            for key in ("hostops_wait", "job_wait", "listen_since", "recheck_at"):
                road.pop(key, None)
            if not quiet:
                road.pop("quiet_pauses", None)
            write_json_atomic(roadmap_path(root), road)
            missions_journal(root, {"event": event, "at": iso(now()), **fields})

        if (road["paused"] == "coordinator_blocked" and isinstance(waits, list) and waits
                and all(isinstance(i, str) and host_ops.ID_RE.fullmatch(i)
                        and host_ops.load_receipt(host_ops.Paths(Path.home()), i)[0] for i in waits)):
            resume("roadmap_hostops_resumed", ids=waits)
        elif road["paused"] == "coordinator_blocked" and isinstance(jobs, list) and jobs and (finished or uncertain and all(
                isinstance(i, str) and relay_jobs.ID_RE.fullmatch(i) and (observed_jobs.get(i) in relay_jobs.TERMINAL or i in uncertain) for i in jobs) and (
                not uncertain or observation_key and observation_key not in road.get("job_observations", []))):
            if uncertain and observation_key is not None:
                road.setdefault("job_observations", []).append(observation_key)
            # Each result resumes the roadmap once: a cycle that names a finished job again does not loop on it.
            road["jobs_told"] = [*road.get("jobs_told", []), *finished][-200:]
            resume("roadmap_jobs_resumed", ids=jobs, uncertain=uncertain)
        elif road["paused"] == "coordinator_blocked" and _ledger_human_after(repo, listen_since):
            resume("roadmap_answer_resumed")
        elif road["paused"] == "coordinator_blocked" and recheck is not None and now() >= recheck:
            resume("roadmap_rechecked", quiet=True)
        elif road["paused"] == "no_progress":
            human_wake = (maintainer_or_hostops_after(repo, road.get("paused_at"))
                          or bool(_ledger_human_after(repo, listen_since)))
            heads = fingerprint()
            if heads is None and not human_wake:
                return "roadmap:waiting:remote_unreadable"
            job_states = roadmap_job_states(root)
            wake = (heads != road.get("fingerprint") or job_states != road.get("job_states")
                    or human_wake)
            pr_ids = roadmap_pr_ids(repo)
            if pr_ids is not None and road.get("pr_ids") is not None:
                wake = wake or bool(set(pr_ids) - set(road["pr_ids"]))
            if not wake and (deadline := parse_ts(road.get("wake_at"))) is not None:
                wake = now() >= deadline
            timed = not wake and recheck is not None and now() >= recheck
            last_ci_check = parse_ts(road.get("ci_checked_at"))
            if not wake and (last_ci_check is None or now() - last_ci_check >= timedelta(minutes=1)):
                ci = roadmap_ci_fingerprint(repo)
                road["ci_checked_at"] = iso(now())
                if ci is not None and road.get("ci_fingerprint") is None:
                    road["ci_fingerprint"] = ci
                elif ci is not None and ci != road.get("ci_fingerprint"):
                    wake = True
                write_json_atomic(roadmap_path(root), road)
            if not wake and not timed:
                return "roadmap:paused:no_progress"
            if wake:
                road.pop("quiet_pauses", None)
            road.update(paused=None, paused_at=None, no_progress=0,
                        fingerprint=heads if heads is not None else road.get("fingerprint"),
                        job_ids=sorted(job_states), pr_ids=pr_ids)
            for key in ("job_states", "ci_fingerprint", "ci_checked_at", "wake_at", "recheck_at", "listen_since"):
                road.pop(key, None)
            write_json_atomic(roadmap_path(root), road)
            missions_journal(root, {"event": "roadmap_progress_resumed", "at": iso(now())})
        else:
            return f"roadmap:paused:{road['paused']}"

    def pause(reason: str) -> str:
        road["paused"], road["paused_at"] = reason, iso(now())
        if reason in ("coordinator_blocked", "no_progress"):
            quiet = road.get("quiet_pauses", 0)
            road["quiet_pauses"] = quiet + 1
            # What the maintainer wrote while the last turn ran is new to it.
            last_state = mission_status(mission_store(root, road["last_mission"]))[1] or {}
            road["listen_since"] = last_state.get("directives_seen_at")
            road["recheck_at"] = iso(now() + timedelta(seconds=min(ROADMAP_RECHECK_SECONDS * 2 ** min(quiet, 8),
                                                                   ROADMAP_RECHECK_MAX_SECONDS)))
        if reason == "no_progress":
            road["job_states"] = roadmap_job_states(root)
            road["pr_ids"] = roadmap_pr_ids(repo)
            road["ci_fingerprint"] = roadmap_ci_fingerprint(repo)
            road["ci_checked_at"] = iso(now())
            state = mission_status(mission_store(root, road["last_mission"]))[1] or {}
            future = [u for c in (state.get("cooldowns") or {}).values() if isinstance(c, dict)
                      if (u := parse_ts(c.get("until"))) is not None and u > now()]
            road["wake_at"] = iso(min(future)) if future else None
        write_json_atomic(roadmap_path(root), road)
        missions_journal(root, {"event": "roadmap_paused", "at": iso(now()), "reason": reason,
                                "mission": road.get("last_mission")})
        return f"roadmap:paused:{reason}"

    def queue(mission_id: str) -> str:
        # The cycle's id is recorded before its mission exists, so a crash in between cannot orphan a cycle: a
        # recorded id without a mission file is submitted again under the same id.
        mission, problem = submit(road["authority"], [{"text": ROADMAP_TASK.format(cycle=road["cycle"]),
                                                       "check": {"kind": "coordinator_cycle"}}], mission_id)
        if mission is None:
            return f"roadmap:waiting:refused ({problem})"
        missions_journal(root, {"event": "roadmap_cycle_submitted", "at": iso(now()), "cycle": road["cycle"],
                                "mission": mission_id, "authority": road["authority"]})
        return f"roadmap:submitted:{mission_id}"

    fresh: dict[str, str] = {}

    def remote_readable() -> bool:
        """Every submission needs the remote heads read in this step (spec 203), not a cached reading."""
        if "heads" not in fresh and (current := fingerprint()) is not None:
            fresh["heads"] = current
        return "heads" in fresh

    last = road.get("last_mission")
    if last and not (missions_dir(root) / f"{last}.json").exists():
        return queue(last) if remote_readable() else "roadmap:waiting:remote_unreadable"
    if last and road.get("settled") != last:
        status, state = mission_status(mission_store(root, last))
        if status not in ("complete", "cancelled"):
            return f"roadmap:waiting:{last}"
        road["settled"] = last
        if status == "cancelled":
            return pause("cycle_cancelled")
        if final_relay_status(repo, (state or {}).get("head_session")) == "blocked":
            session = (state or {}).get("head_session")
            turn = last_turn_dir(repo / ".agent-relay/sessions" / session) if session else None
            waits = sorted(set(re.findall(r"HOSTOPS-WAIT: ([0-9a-f]{32})(?![0-9a-f])", final_text(turn)))) if turn else []
            if waits:
                road["hostops_wait"] = waits
            else:
                road.pop("hostops_wait", None)
            jobs = sorted(set(re.findall(r"JOB-WAIT: (j-\d{8}T\d{6}Z-[0-9a-f]{6})(?![0-9a-f])", final_text(turn)))) if turn else []
            if jobs and not waits:
                road["job_wait"] = jobs
            else:
                road.pop("job_wait", None)
            return pause("coordinator_blocked")
        if not remote_readable():
            return "roadmap:waiting:remote_unreadable"  # nothing written: this cycle is settled again later
        jobs = roadmap_job_ids(root)
        previous_jobs = road.get("job_ids", [])
        prs = roadmap_pr_ids(repo)
        previous_prs = road.get("pr_ids")
        register = roadmap_register_mark(root)
        progressed = (register != road.get("register_mark", register) or fresh["heads"] != road.get("fingerprint") or bool(set(jobs) - set(previous_jobs))
                      or (prs is not None and previous_prs is not None and bool(set(prs) - set(previous_prs))))
        road["no_progress"] = 0 if progressed else road.get("no_progress", 0) + 1
        road["fingerprint"] = fresh["heads"]
        road["job_ids"] = jobs
        road["pr_ids"] = prs
        road["register_mark"] = register
        if progressed:
            road.pop("quiet_pauses", None)
        if road["no_progress"] >= ROADMAP_NO_PROGRESS:
            return pause("no_progress")
    if not remote_readable():
        return "roadmap:waiting:remote_unreadable"
    if road.get("fingerprint") is None:
        road["fingerprint"] = fresh["heads"]
        road["job_ids"] = roadmap_job_ids(root)
        road["pr_ids"] = roadmap_pr_ids(repo)
    road.setdefault("register_mark", roadmap_register_mark(root))
    road.update(cycle=road.get("cycle", 0) + 1, last_mission=new_mission_id(now()))
    write_json_atomic(roadmap_path(root), road)
    return queue(road["last_mission"])


def sandbox_provider_env(home: Path) -> dict[str, str]:
    """The sandbox's own provider login state. The owner pins it rather than inheriting whatever its launcher
    (systemd, a Codex shell, a Claude shell) exported: an unset CODEX_HOME sends Codex to the sandbox's empty
    tmpfs `~/.codex`, where it has no login and Relay finds no quota reading. The project-scoped GitHub login
    and its git credential helper are pinned the same way when installed: without them a mission cannot push or
    open a PR, and spec 197's `gh`/`git ls-remote` probes see no authentication."""
    state = home / ".local/share/jarvisos-sandbox/state"
    env = {"CLAUDE_CONFIG_DIR": str(state / "claude"), "CODEX_HOME": str(state / "codex")}
    if (state / "gh" / "hosts.yml").is_file():
        env["GH_CONFIG_DIR"] = str(state / "gh")
    if (state / "gitconfig").is_file():
        env["GIT_CONFIG_GLOBAL"] = str(state / "gitconfig")
    return env


def link_relay_claude_credentials(config_dir: Path, home: Path) -> None:
    """Relay 0.7.7 reads Claude's usage token only from `~/.claude/.credentials.json`, which the sandbox's
    private tmpfs home lacks. Without a Claude reading, a return to Claude after a Codex takeover is never
    confirmed. Point that one path at the sandbox's own login; never replace an existing file or link."""
    link, target = home / ".claude" / ".credentials.json", config_dir / ".credentials.json"
    if link.exists() or link.is_symlink():
        if not target.is_file() or not link.is_file() or not link.samefile(target):
            raise ValueError("Relay and Claude CLI credential paths differ")
        return
    if not target.exists():
        return
    if not target.is_file():
        raise ValueError("Relay and Claude CLI credential paths differ")
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)


def command_serve(args: argparse.Namespace) -> int:
    root = control_root()
    if not in_sandbox():
        print("serve runs only inside the certified jarvis-sandbox boundary (spec 201 D1); refusing", file=sys.stderr)
        return 2
    if (root / "STOP").exists() and not args.clear_stop:
        print("mission owner is stopped; use serve --clear-stop to resume explicitly", file=sys.stderr)
        return 0
    if not become_subreaper():
        print("cannot own the processes a turn leaves behind (PR_SET_CHILD_SUBREAPER failed); refusing", file=sys.stderr)
        return 2
    owner = Lock(root / "serve.lock")
    if not owner.acquire():
        print("another mission owner is serving; refusing to start", file=sys.stderr)
        return 3
    restart_path = root / "RESTART"
    if restart_path.exists():
        restart_path.unlink()
        missions_journal(root, {"event": "owner_restarted", "at": iso(now_utc())})
    repo = repo_root()
    stop = {"flag": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.update(flag=True))
    signal.signal(signal.SIGINT, lambda *_: stop.update(flag=True))
    if args.clear_stop:
        (root / "STOP").unlink(missing_ok=True)
    provider_env = sandbox_provider_env(Path.home())
    try:
        link_relay_claude_credentials(Path(provider_env["CLAUDE_CONFIG_DIR"]), Path.home())
    except ValueError as exc:
        print(f"mission owner cannot start: {exc}", file=sys.stderr)
        owner.release()
        return 2
    os.environ.update(provider_env)  # the read-only probes inherit it too
    sender = None if args.no_notify else webhook_sender()
    # Relay's headless runner pins Claude to `default` and ignores the REPL permission-mode variable.
    # Its mission-only entrypoint removes that flag and adds bypassPermissions inside the OS boundary.
    claude = shutil.which("claude")
    if claude is None:
        print("Claude CLI is unavailable inside the sandbox", file=sys.stderr)
        owner.release()
        return 2
    mission_bin = Path(__file__).resolve().parent / "relay_mission_bin"
    relay_env = {"AGENT_RELAY_CLAUDE_PERMISSION_MODE": "bypassPermissions", **provider_env,
                 "JARVISOS_MISSION_PROFILE": "1", "RELAY_CLAUDE_REAL_BIN": claude,
                 "PATH": str(mission_bin) + os.pathsep + os.environ["PATH"]}
    # Always set, so a stale inherited value never reaches the shim; empty makes the shim refuse with a clear error.
    relay_env["RELAY_CODEX_REAL_BIN"] = shutil.which("codex") or ""
    # Spec 487: the connector selection is decided once here, inside the sandbox; the shims and the launch record
    # read these same variables. A switch change takes an owner restart.
    relay_env.update(relay_connectors.to_env(relay_connectors.select(os.environ)))
    serve_store = Store(root / "serve")
    curr_sha = release_sha()

    def log(msg: str) -> None:
        print(f"{iso(now_utc())} {msg}", file=sys.stderr, flush=True)

    def load_serve_state() -> dict[str, Any]:
        try:
            return serve_store.load()
        except StateCorrupt as exc:
            log(f"serve: state corrupt ({exc}); using defaults")
            return default_state()

    reported_release = False
    unreadable_logged: set[str] = set()

    def maybe_report_release() -> None:
        nonlocal reported_release
        if reported_release or not curr_sha:
            return
        bad_id = unreadable_mission(root)
        if bad_id is not None:
            if bad_id not in unreadable_logged:
                unreadable_logged.add(bad_id)
                log(f"owner: release {curr_sha[:12]} not reported: mission {bad_id} unreadable")
            alert_key = f"{curr_sha}:{bad_id}"
            state = load_serve_state()
            if alert_key not in state.setdefault("unreadable_alerts", []):
                safe_mission = bad_id if SAFE_MISSION_FILE_RE.fullmatch(bad_id) else "m-unreadable"
                bad_hash = hashlib.sha256(bad_id.encode("utf-8")).hexdigest()[:20]
                if Notifier(state, sender=sender, log=log).send(
                    "release_withheld", now_utc(),
                    dedupe_key=f"unreadable|{curr_sha}|{bad_hash}",
                    owner="control-plane", mission=safe_mission, sha=curr_sha,
                ):
                    state["unreadable_alerts"].append(alert_key)
                    serve_store.save(state, now_utc())
            return
        state = load_serve_state()
        state["release_sha"] = curr_sha
        state["release_updated_at"] = iso(now_utc())
        serve_store.save(state, now_utc())
        reported_release = True

    maybe_report_release()

    def factory(store: Store, mission: dict[str, Any]) -> Supervisor:
        host = make_host(
            repo, relay_env,
            auth_probe=default_auth_probe,
            auth_cred_fingerprint=default_auth_cred_fingerprint,
        )
        supervisor = Supervisor(store, host, turns=args.turns, sender=sender, control_dir=root)
        signal.signal(signal.SIGTERM, lambda *_: (stop.update(flag=True), setattr(supervisor, "signalled", True)))
        signal.signal(signal.SIGINT, lambda *_: (stop.update(flag=True), setattr(supervisor, "signalled", True)))
        return supervisor

    def check_claude_renewal() -> None:
        active_store = Store(root)
        for _, mission_id, _ in load_missions(root):
            candidate = mission_store(root, mission_id)
            status, _ = mission_status(candidate)
            if status not in ("complete", "cancelled"):
                active_store = candidate
                break
        host = make_host(repo, relay_env, auth_probe=default_auth_probe,
                         auth_cred_fingerprint=default_auth_cred_fingerprint)
        supervisor = Supervisor(active_store, host, sender=sender, control_dir=root)
        supervisor.state = active_store.load()
        supervisor.notifier = Notifier(supervisor.state, sender=sender, log=host.log)

        def auth_failed(expiry: int) -> None:
            supervisor.set_cooldown("claude", TurnReport(outcome="auth", agent="claude",
                                                          detail="Claude renewal authentication failed",
                                                          turn_id=f"renewal:{expiry}"))

        renewal_check(root, host, safe=True, on_auth_failed=auth_failed)

    log(f"mission owner serving {missions_dir(root)} (pid {os.getpid()})")
    previous = None
    last_ff_saved = load_serve_state().get("last_ff_logged_sha")
    last_ff_logged: dict[str, str | None] = {"sha": last_ff_saved}
    try:
        while not stop["flag"] and not (root / "STOP").exists() and not restart_path.exists():
            _reap_zombies()  # adopted durable wrappers also finish while the owner is idle
            try:
                def send_free_model(kind: str, message: str) -> bool:
                    state = load_serve_state()
                    sent = Notifier(state, sender=sender, log=log).send_text(kind, message, now_utc())
                    serve_store.save(state, now_utc())
                    return sent
                free_model_monitor.maybe_run_daily(
                    control_dir=root, notify_fn=send_free_model if sender is not None else None, log=log)
            except Exception:  # noqa: BLE001 - monitoring must never interrupt the mission owner
                log("free model monitor: supervisor hook failed")
            if check_and_request_release_update(repo, root, log=log):
                log("owner: release install requested; stopping at task boundary without taking a new task")
                return 0
            fast_forward_main_checkout(repo, log=log, last_logged=last_ff_logged)
            if last_ff_logged.get("sha") != last_ff_saved:
                state = load_serve_state()
                state["last_ff_logged_sha"] = last_ff_logged.get("sha")
                serve_store.save(state, now_utc())
                last_ff_saved = last_ff_logged.get("sha")
            maybe_report_release()
            outcome = serve_step(root, factory, conflicts=lambda: live_conflicts(repo, {os.getpid()}), log=log,
                                 renewal=check_claude_renewal, repo=repo)
            if outcome == "empty":
                outcome = roadmap_step(root, repo, fingerprint=lambda: remote_fingerprint(repo),
                                       submit=lambda authority, tasks, mid: submit_mission(root, repo, authority, tasks,
                                                                                           mission_id=mid,
                                                                                           coordinator_profile="specialist"),
                                       ) or outcome
            if outcome != previous:
                log(f"owner: {outcome}")
                # Pauses and waits are not posted (spec 490): the observer pages a pause, the digest reports a wait.
            previous = outcome
            if outcome.endswith((":stopped", ":signal")) or args.once:
                break
            if (outcome.startswith("ran:") and outcome.endswith(":idle")) or outcome.startswith("roadmap:submitted:"):
                continue  # the mission completed, or a roadmap cycle was queued: take the next one now
            for _ in range(int(args.interval)):
                if stop["flag"] or (root / "STOP").exists() or restart_path.exists():
                    break
                time.sleep(1)
        if restart_path.exists() and not (root / "STOP").exists() and not stop["flag"]:
            missions_journal(root, {"event": "owner_restart_exiting", "at": iso(now_utc())})
            return EXIT_RESTART
        log("mission owner stopped")
        return 0
    finally:
        owner.release()


def new_mission_id(now: datetime) -> str:
    return f"m-{now.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"


def submit_mission(root: Path, repo: Path, authority: Any, tasks: Any, *, session: str | None = None,
                   now: datetime | None = None, mission_id: str | None = None,
                   coordinator_profile: str = "standard") -> tuple[dict[str, Any] | None, str | None]:
    """Validate and durably queue a mission before any owner can see it. (mission, None) or (None, problem)."""
    now = now or now_utc()
    mission = {"schema": MISSION_SCHEMA, "id": mission_id or new_mission_id(now),
               "authority": authority, "tasks": tasks, "submitted_at": iso(now), "session": session, "repo": str(repo)}
    if coordinator_profile != "standard":
        mission["coordinator_profile"] = coordinator_profile
    if problem := validate_mission(mission):
        return None, problem
    env = devctx.default_env(repo)
    if not any(e.get("id") == mission["authority"] and e.get("kind") == "directive" for e in devctx.read_ledger(env)):
        return None, f"{mission['authority']} is not a recorded maintainer directive"
    if session:
        turn = last_turn_dir(repo / ".agent-relay" / "sessions" / session)
        if turn is None or classify_turn(turn).outcome != "success":
            return None, "the session's last turn is not a completed successful turn"
    write_json_atomic(missions_dir(root) / f"{mission['id']}.json", mission)  # durable before any owner sees it
    missions_journal(root, {"event": "mission_submitted", "at": iso(now), "mission": mission["id"],
                            "authority": mission["authority"], "tasks": len(mission["tasks"])})
    try:
        devctx.append_entry(env, devctx.make_entry(
            env, "note", f"relay-continuity: mission {mission['id']} submitted under {mission['authority']} "
                         f"({len(mission['tasks'])} task(s)); owner: `relay_continuity.py serve`.",
            refs={"spec": "201"}, author=f"relay-continuity pid {os.getpid()}"))
    except Exception as exc:  # noqa: BLE001 - the mission file is the record; the ledger note is a courtesy
        print(f"ledger append failed: {type(exc).__name__}", file=sys.stderr)
    return mission, None


def missions_journal(root: Path, record: dict[str, Any]) -> None:
    missions_dir(root).mkdir(parents=True, exist_ok=True)
    with open(missions_dir(root) / "journal.jsonl", "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Records of a JSONL journal; unreadable lines are skipped (callers only look for positive evidence)."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict):
            out.append(record)
    return out

