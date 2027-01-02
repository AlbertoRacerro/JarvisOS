#!/usr/bin/env python3
"""Control-room recovery packet and typed control ledger (spec 154).

`recover` rebuilds development context from fresh Git/GitHub/STATUS/worktree/lane/runtime
truth and annotates recorded ledger entries with mechanical freshness verdicts. The ledger
holds only what cannot be derived (directives, decisions, findings, proof results, failed
attempts, blockers, claims). The packet is orientation, never authority or instructions.

Standard library only. Read-only towards the repository except an optional `git fetch`.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCHEMA = "devctx.v1"
KINDS = ("directive", "directive_retraction", "decision", "finding", "proof", "attempt", "blocker", "question", "claim", "note")
ALL_PRS = "100000"  # gh needs a number; this one is above any repository
PARTS_DIR = "recovery"  # under the control root: the complete files a packet names
PACKET_END = "END OF PACKET:"  # last line of the packet: a reader that does not see it has not read everything
CLAIM_TTL_HOURS = 12.0
AGENT_NAMES = ("claude", "codex", "agy", "gemini", "opencode")
MODEL_SERVERS = ("llama-server", "ollama")
SECRET_PATTERNS = [re.compile(p) for p in (
    r"gh[pousr]_[A-Za-z0-9]{20,}", r"github_pat_[A-Za-z0-9_]{20,}", r"\bsk-[A-Za-z0-9_-]{20,}",
    r"AKIA[0-9A-Z]{16}", r"-----BEGIN [A-Z ]*PRIVATE KEY", r"xox[abprs]-[A-Za-z0-9-]{10,}",
    r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.",
    r"(?i)\b(api[_-]?key|access[_-]?token|secret|password|passwd|bearer)\b\s*[:=]\s*['\"]?[^\s'\"]{8,}",
)]


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def age(ts: datetime, now: datetime) -> str:
    seconds = max(0, int((now - ts).total_seconds()))
    for unit, size in (("d", 86_400), ("h", 3_600), ("m", 60)):
        if seconds >= size:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


def run(args: list[str], cwd: Path | None = None, timeout: float = 20.0) -> tuple[int | None, str]:
    try:
        proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, check=False)
        return proc.returncode, proc.stdout if proc.returncode == 0 else (proc.stderr or proc.stdout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, str(exc)


def redact(text: str) -> str:
    return "[redacted: matches a secret pattern]" if find_secret(text) else text


def find_secret(text: str) -> str | None:
    for pattern in SECRET_PATTERNS:
        if pattern.search(text):
            return pattern.pattern
    return None


# ---------------------------------------------------------------------------
# Environment (injectable for tests)


@dataclass
class Env:
    repo: Path
    control: Path
    relay_sessions: Path | None
    gh: Callable[[list[str]], Any] | None = None
    processes: Callable[[], list[dict[str, Any]]] | None = None
    gpu: Callable[[], str | None] | None = None
    now: datetime = field(default_factory=now_utc)

    def git(self, *args: str, cwd: Path | None = None, timeout: float = 20.0) -> str | None:
        code, out = run(["git", *args], cwd=cwd or self.repo, timeout=timeout)
        return out.strip() if code == 0 else None

    @property
    def ledger(self) -> Path:
        return self.control / "ledger.jsonl"

    @property
    def directives(self) -> Path:
        return self.control / "directives"


def real_gh(args: list[str]) -> Any:
    code, out = run(["gh", *args], timeout=60.0)
    if code != 0:
        raise RuntimeError(out.strip() or "gh failed")
    return json.loads(out) if out.strip() else None


def real_processes(log_root: Path | None = None) -> list[dict[str, Any]]:
    """Agent/model-server processes, plus any process holding a lane log under `log_root` open.

    Excludes this process and its ancestors."""
    skip, pid = set(), os.getpid()
    while pid > 1:
        skip.add(pid)
        try:
            pid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    rows = []
    boot = time.time() - float(Path("/proc/uptime").read_text().split()[0]) if Path("/proc/uptime").exists() else 0
    hertz = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
    for entry in Path("/proc").iterdir() if Path("/proc").exists() else []:
        if not entry.name.isdigit() or int(entry.name) in skip:
            continue
        try:
            argv = (entry / "cmdline").read_bytes().split(b"\0")
            name = Path(argv[0].decode(errors="replace")).name if argv and argv[0] else ""
            logs = []
            if log_root is not None:
                # Any fd, not just stdout: pytest and similar tools re-point fd 1 at a capture file.
                for fd in (entry / "fd").iterdir():
                    target = os.readlink(fd)
                    if target.startswith(f"{log_root}/") and target.endswith(".log"):
                        logs.append(target)
            if name not in AGENT_NAMES + MODEL_SERVERS and not logs:
                continue
            stat = (entry / "stat").read_text().rsplit(")", 1)[1].split()
            rows.append({
                "pid": int(entry.name), "ppid": int(stat[1]), "name": name,
                "start": int(stat[19]), "started_at": iso(datetime.fromtimestamp(boot + int(stat[19]) / hertz, timezone.utc)),
                "cwd": os.readlink(entry / "cwd"),
                "logs": sorted(set(logs)),
                "cmdline": " ".join(a.decode(errors="replace") for a in argv if a),
            })
        except (OSError, ValueError, IndexError):
            continue
    return rows


def real_gpu() -> str | None:
    code, out = run(["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu",
                     "--format=csv,noheader,nounits"], timeout=5.0)
    if code != 0 or not out.strip():
        return None
    used, total, util = (item.strip() for item in out.splitlines()[0].split(","))
    return f"{used}/{total} MiB used, {util}% util"


def pid_start(pid: int) -> int | None:
    try:
        return int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def default_env(repo: Path | None = None) -> Env:
    root = repo or Path(run(["git", "rev-parse", "--show-toplevel"])[1].strip() or ".")
    status, output = run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=root)
    common = output.strip() if status == 0 else ""
    main_root = Path(common).parent if common else root
    control = Path(os.environ.get("JARVIS_CONTROL_DIR", Path.home() / "jarvis-control/work")).expanduser()
    relay = main_root / ".agent-relay" / "sessions"
    return Env(repo=root, control=control, relay_sessions=relay if relay.is_dir() else None,
               gh=real_gh, processes=lambda: real_processes(control / "out"), gpu=real_gpu)


# ---------------------------------------------------------------------------
# Ledger


def read_ledger(env: Env) -> list[dict[str, Any]]:
    if not env.ledger.exists():
        return []
    entries = []
    for line in env.ledger.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict) and item.get("schema") == SCHEMA:
            entries.append(item)
    return entries


def append_entry(env: Env, entry: dict[str, Any]) -> dict[str, Any]:
    env.control.mkdir(parents=True, exist_ok=True)
    with open(env.ledger, "a+b") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            _append_ledger_line_locked(handle, entry)
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
    return entry


def _append_ledger_line_locked(handle: Any, entry: dict[str, Any]) -> None:
    """Keep an interrupted final line as evidence and start the next record separately."""
    size = handle.seek(0, os.SEEK_END)
    if size:
        handle.seek(size - 1)
        needs_separator = handle.read(1) != b"\n"
    else:
        needs_separator = False
    handle.seek(0, os.SEEK_END)
    if needs_separator:
        handle.write(b"\n")
    handle.write((json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))
    handle.flush()
    os.fsync(handle.fileno())


def detect_author(procs: list[dict[str, Any]] | None = None) -> str:
    if os.environ.get("DEVCTX_AUTHOR"):
        return os.environ["DEVCTX_AUTHOR"]
    pid = os.getppid()
    for _ in range(12):
        try:
            argv0 = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[0].decode(errors="replace")
            name = Path(argv0).name
            if name in AGENT_NAMES:
                return f"{name} pid {pid}"
            pid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
        if pid <= 1:
            break
    return "unknown"


def dirty_digest(env: Env, tree: Path, paths: list[str]) -> str | None:
    """Digest of uncommitted tracked and untracked content under `paths`; None when clean."""
    diff = env.git("diff", "HEAD", "--binary", "--", *paths, cwd=tree) or ""
    untracked = (env.git("ls-files", "--others", "--exclude-standard", "--", *paths, cwd=tree) or "").splitlines()
    if not diff and not untracked:
        return None
    digest = hashlib.sha256(diff.encode())
    for name in sorted(untracked):
        digest.update(name.encode() + b"\0" + hashlib.sha256((tree / name).read_bytes()).digest())
    return digest.hexdigest()


def make_entry(env: Env, kind: str, text: str, *, status: str | None = None, refs: dict[str, Any] | None = None,
               supersedes: list[str] | None = None, conflicts: list[str] | None = None,
               claim: dict[str, Any] | None = None, directive: dict[str, Any] | None = None,
               meta: dict[str, Any] | None = None, author: str | None = None) -> dict[str, Any]:
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}; expected one of {', '.join(KINDS)}")
    text = text.strip()
    if not text:
        raise ValueError("text must not be empty")
    if hit := find_secret(text):
        raise ValueError(f"text matches a credential/secret pattern ({hit}); refusing to record it")
    allowed_statuses = (None, "retracted") if kind == "directive_retraction" else (None, "accepted", "proposed")
    if status not in allowed_statuses:
        raise ValueError(
            "status must be retracted for directive_retraction"
            if kind == "directive_retraction"
            else "status must be accepted or proposed"
        )
    known = {item["id"] for item in read_ledger(env)}
    for ref in (supersedes or []) + (conflicts or []):
        if ref not in known:
            raise ValueError(f"unknown ledger id {ref}")
    clean_refs = {k: v for k, v in (refs or {}).items() if v not in (None, [], "")}
    if sha := clean_refs.get("sha"):
        full = env.git("rev-parse", "--verify", f"{sha}^{{commit}}")
        if not full:
            raise ValueError(f"sha {sha} is not a commit in this repository")
        clean_refs["sha"] = full
        if kind == "proof" and not any(clean_refs.get(k) for k in ("worktree", "pr", "branch")):
            clean_refs["worktree"] = str(env.repo)
        if tree := clean_refs.get("worktree"):
            if not Path(tree).is_dir():
                raise ValueError(f"worktree {tree} does not exist")
            clean_refs["worktree"] = str(Path(tree).resolve())
            if dirty := dirty_digest(env, Path(tree), clean_refs.get("paths") or []):
                clean_refs["dirty_digest"] = dirty
    return {
        "schema": SCHEMA, "id": f"L{env.now.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(2)}",
        "ts": iso(env.now), "kind": kind, "status": status, "text": text,
        "author": author or detect_author(), "refs": clean_refs,
        "supersedes": supersedes or [], "conflicts": conflicts or [],
        **({"claim": claim} if claim else {}), **({"directive": directive} if directive else {}),
        **({"meta": meta} if meta is not None else {}),
    }


def retracted_directive_ids(entries: list[dict[str, Any]]) -> set[str]:
    """IDs of directives retracted by an additive `directive_retraction` ledger entry."""
    retracted: set[str] = set()
    for item in entries:
        if item.get("kind") == "directive" and item.get("status") == "retracted":
            if isinstance(did := item.get("id"), str):
                retracted.add(did)
        elif item.get("kind") == "directive_retraction":
            for ref in item.get("supersedes") or []:
                if isinstance(ref, str) and ref:
                    retracted.add(ref)
            meta = item.get("meta")
            if isinstance(meta, dict) and isinstance(ref := meta.get("retracted_directive_id"), str) and ref:
                retracted.add(ref)
    return retracted


def active_superseded_ids(entries: list[dict[str, Any]]) -> set[str]:
    """IDs superseded by entries that have not been retracted, undone, or refused."""
    retracted = retracted_directive_ids(entries)
    return {
        ref
        for item in entries
        if item.get("kind") != "directive_retraction"
        and item.get("id") not in retracted
        and item.get("status") not in ("retracted", "refused", "undone")
        for ref in (item.get("supersedes") or [])
        if isinstance(ref, str) and ref
    }


def open_question_ids(entries: list[dict[str, Any]]) -> list[str]:
    """Questions not yet settled: neither superseded by a live later entry nor named by a later decision."""
    superseded = active_superseded_ids(entries)
    return [qid for pos, entry in enumerate(entries)
            if entry.get("kind") == "question" and isinstance(qid := entry.get("id"), str) and qid not in superseded
            and not any(item.get("kind") == "decision" and qid in str(item.get("text") or "")
                        for item in entries[pos + 1:])]


def _matching_directive_file(directives_dir: Path, suffix: str, raw: bytes, digest: str,
                             *, numbered: bool = False) -> Path | None:
    """Return an existing file ending with `suffix` only if its full SHA-256 and bytes equal `raw`."""
    for candidate in sorted(directives_dir.iterdir()):
        matches_suffix = candidate.name.endswith(suffix) or (
            numbered and re.search(rf"{re.escape(suffix.removesuffix('.md'))}-[1-9][0-9]*\.md$", candidate.name) is not None
        )
        if not matches_suffix or not candidate.is_file():
            continue
        try:
            existing_bytes = candidate.read_bytes()
        except OSError:
            continue
        if hashlib.sha256(existing_bytes).hexdigest() == digest and existing_bytes == raw:
            return candidate
    return None


def record_directive(env: Env, content: str, *, source: str | None, supersedes: list[str] | None,
                     author: str | None = None, answers: list[str] | None = None,
                     idempotency_key: str | None = None,
                     interaction_id: str | None = None,
                     verbatim_sha256: str | None = None,
                     verbatim_bytes: int | None = None,
                     slack_words: str | None = None) -> dict[str, Any]:
    """Record a directive verbatim. `answers` names open questions it settles: they are closed by superseding."""
    raw = content.encode("utf-8")
    if not raw.strip():
        raise ValueError("directive must not be empty")
    if hit := find_secret(content):
        raise ValueError(f"directive matches a credential/secret pattern ({hit}); refusing to record it")
    digest = hashlib.sha256(raw).hexdigest()
    env.control.mkdir(parents=True, exist_ok=True)
    # The lookup and append share the ledger lock. A retry after retraction still
    # identifies its original submission; retraction is not permission to replay it.
    with open(env.ledger, "a+b") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            recorded, appended = _record_directive_locked(
                env, handle, content, raw, digest, source, supersedes,
                author, answers, idempotency_key,
                interaction_id, verbatim_sha256, verbatim_bytes, slack_words,
            )
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
    if appended:
        _load_commitments().write_rules_copies(env.control, repo=env.repo)
    return recorded


def _record_directive_locked(env: Env, handle: Any, content: str, raw: bytes, digest: str,
                             source: str | None, supersedes: list[str] | None, author: str | None,
                             answers: list[str] | None, idempotency_key: str | None,
                             interaction_id: str | None = None,
                             verbatim_sha256: str | None = None,
                             verbatim_bytes: int | None = None,
                             slack_words: str | None = None) -> tuple[dict[str, Any], bool]:
    ledger = read_ledger(env)
    if idempotency_key is not None:
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key must be a non-empty string")
        for existing in ledger:
            if existing.get("kind") != "directive":
                continue
            d_info = existing.get("directive")
            if isinstance(d_info, dict) and d_info.get("idempotency_key") == idempotency_key:
                if d_info.get("sha256") == digest:
                    requested_refs = list(dict.fromkeys([*(supersedes or []), *(answers or [])]))
                    if (
                        d_info.get("source") != source
                        or existing.get("supersedes") != requested_refs
                        or d_info.get("interaction_id") != interaction_id
                        or d_info.get("verbatim_sha256") != verbatim_sha256
                        or d_info.get("verbatim_bytes") != verbatim_bytes
                    ):
                        raise ValueError(f"idempotency_key {idempotency_key!r} conflicts with existing directive metadata")
                    try:
                        if Path(d_info["path"]).read_bytes() != raw:
                            raise ValueError("idempotent directive file differs from original submission")
                    except (OSError, KeyError, TypeError) as exc:
                        raise ValueError("idempotent directive file unavailable") from exc
                    return existing, False
                raise ValueError(
                    f"idempotency_key {idempotency_key!r} conflicts with existing directive {existing.get('id')}: "
                    "different sha256"
                )
    if answers:
        still_open = set(open_question_ids(ledger))
        if stray := [qid for qid in answers if qid not in still_open]:
            raise ValueError(f"not an open question: {', '.join(stray)}")
        supersedes = list(dict.fromkeys([*(supersedes or []), *answers]))
    title = " / ".join([line.strip() for line in content.splitlines() if line.strip()][:2])
    env.directives.mkdir(parents=True, exist_ok=True)
    short_suffix = f"-{digest[:12]}.md"
    full_suffix = f"-{digest}.md"
    existing_short = [p for p in env.directives.iterdir() if p.name.endswith(short_suffix)]
    matched = _matching_directive_file(env.directives, short_suffix, raw, digest)
    if matched is not None:
        path = matched
    elif existing_short:
        # Prefix collision on digest[:12]: reuse an exact full-digest file if present, else write with full SHA-256.
        matched_full = _matching_directive_file(env.directives, full_suffix, raw, digest, numbered=True)
        if matched_full is not None:
            path = matched_full
        else:
            stem = f"{env.now.strftime('%Y%m%dT%H%M%S')}-{digest}"
            path = env.directives / f"{stem}.md"
            suffix_number = 2
            while True:
                try:
                    with path.open("xb") as directive_file:
                        directive_file.write(raw)
                    break
                except FileExistsError:
                    path = env.directives / f"{stem}-{suffix_number}.md"
                    suffix_number += 1
            path.chmod(0o600)
    else:
        path = env.directives / f"{env.now.strftime('%Y%m%dT%H%M%S')}{short_suffix}"
        path.write_bytes(raw)
        path.chmod(0o600)
    directive_meta: dict[str, Any] = {"path": str(path), "sha256": digest, "bytes": len(raw), "source": source}
    if idempotency_key is not None:
        directive_meta["idempotency_key"] = idempotency_key
    if interaction_id is not None:
        directive_meta["interaction_id"] = interaction_id
    if verbatim_sha256 is not None:
        directive_meta["verbatim_sha256"] = verbatim_sha256
    if verbatim_bytes is not None:
        directive_meta["verbatim_bytes"] = verbatim_bytes
    entry = make_entry(env, "directive", title or "(untitled directive)", status="accepted",
                       supersedes=supersedes, author=author, directive=directive_meta)
    if slack_words is not None:
        record_evidence(env.control, "slack-inbox", entry, slack_words)
    _append_ledger_line_locked(handle, entry)
    return entry, True


def retract_directive(env: Env, directive_id: str, *, reason: str, author: str | None = None,
                      exposed_to_running_turn: bool = False) -> dict[str, Any]:
    """Append a `directive_retraction` ledger entry while preserving append-only history."""
    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise ValueError("retraction reason must not be empty")
    if hit := find_secret(clean_reason):
        raise ValueError(f"retraction reason matches a credential/secret pattern ({hit}); refusing to record it")
    ledger = read_ledger(env)
    target = next((item for item in ledger if item.get("id") == directive_id), None)
    if target is None or target.get("kind") != "directive":
        raise ValueError(f"directive {directive_id!r} not found in ledger")
    entry = make_entry(
        env,
        "directive_retraction",
        f"Retracted directive {directive_id}: {clean_reason}",
        status="retracted",
        supersedes=[directive_id],
        author=author,
        meta={
            "retracted_directive_id": directive_id,
            "reason": clean_reason,
            "exposed_to_running_turn": bool(exposed_to_running_turn),
        },
    )
    with env.ledger.open("a+b") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        if directive_id in retracted_directive_ids(read_ledger(env)):
            raise ValueError(f"directive {directive_id!r} is already retracted")
        _append_ledger_line_locked(handle, entry)
    return entry


# ---------------------------------------------------------------------------
# Derived state collectors


def fetch_origin(env: Env, enabled: bool) -> dict[str, Any]:
    if not enabled:
        return {"attempted": False}
    code, out = run(["git", "fetch", "--quiet", "--prune", "origin"], cwd=env.repo, timeout=20.0)
    return {"attempted": True, "ok": code == 0, "error": None if code == 0 else out.strip()}


def master_state(env: Env) -> dict[str, Any]:
    line = env.git("log", "-1", "--format=%H%x00%cI%x00%s", "origin/master")
    if not line:
        return {"sha": None}
    sha, when, subject = line.split("\x00", 2)
    fetch_head = env.git("rev-parse", "--path-format=absolute", "--git-common-dir")
    fetched_at = None
    if fetch_head and (Path(fetch_head) / "FETCH_HEAD").exists():
        fetched_at = iso(datetime.fromtimestamp((Path(fetch_head) / "FETCH_HEAD").stat().st_mtime, timezone.utc))
    return {"sha": sha, "committed_at": when, "subject": subject, "fetched_at": fetched_at}


def github_state(env: Env) -> dict[str, Any]:
    if env.gh is None:
        return {"ok": False, "error": "gh disabled", "open": [], "merged": []}
    try:
        opened = env.gh(["pr", "list", "--state", "open", "--limit", ALL_PRS, "--json",
                         "number,title,headRefName,headRefOid,isDraft,mergeable,statusCheckRollup,updatedAt,createdAt"]) or []
        merged = env.gh(["pr", "list", "--state", "merged", "--limit", ALL_PRS, "--json",
                         "number,title,mergedAt,headRefName,headRefOid,createdAt"]) or []
    except (RuntimeError, ValueError, OSError) as exc:
        return {"ok": False, "error": str(exc), "open": [], "merged": []}
    for pr in opened:
        counts: dict[str, int] = {}
        for check in pr.pop("statusCheckRollup", None) or []:
            state = check.get("conclusion") or check.get("state") or check.get("status") or "UNKNOWN"
            counts[state] = counts.get(state, 0) + 1
        pr["checks"] = counts
    # Bounds of this repository's PRs: a reference outside them is a previous-repository number (see pr_lookup).
    created = [parse_ts(pr["createdAt"]) for pr in opened + merged if pr.get("createdAt")]
    numbers = [pr["number"] for pr in opened + merged]
    return {"ok": True, "error": None, "open": opened, "merged": merged,
            "first_pr_at": min(created) if created else None, "max_pr": max(numbers) if numbers else None}


def pr_lookup(env: Env, gh_state: dict[str, Any], number: int,
              cache: dict[int, dict[str, Any] | None], entry_ts: str) -> dict[str, Any] | None:
    # Written before this repository's first PR, or above its highest number: a previous-repository PR, no lookup.
    first, highest = gh_state.get("first_pr_at"), gh_state.get("max_pr")
    if first is not None and parse_ts(entry_ts) < first:
        return None
    if number in cache:
        return cache[number]
    if highest is None or number > highest:
        cache[number] = None
        return None
    found = next((dict(pr, state="OPEN") for pr in gh_state["open"] if pr["number"] == number), None)
    # Merged PRs are already listed; one `gh pr view` per old ledger reference dominated recover time.
    found = found or next((dict(pr, state="MERGED") for pr in gh_state["merged"] if pr["number"] == number), None)
    if found is None and gh_state["ok"] and env.gh is not None:
        try:
            found = env.gh(["pr", "view", str(number), "--json", "number,state,headRefName,headRefOid,mergeCommit,mergedAt"])
        except (RuntimeError, ValueError, OSError):
            found = None
    cache[number] = found
    return found


STATUS_ROW = re.compile(r"^\| (\w+) \| (\w+) \| ([^|]*) \| ([^|]*) \| ([^|]*) \|")


def status_state(env: Env, gh_state: dict[str, Any] | None = None) -> dict[str, Any]:
    text = env.git("show", "origin/master:docs/specs/STATUS.md")
    if text is None:
        return {"ok": False, "rows": []}
    rows = []
    for line in text.splitlines():
        match = STATUS_ROW.match(line)
        if match and match.group(1) != "Spec":
            spec, status, pr, name, deps = (g.strip() for g in match.groups())
            rows.append({"spec": spec, "status": status, "prs": re.findall(r"#(\d+)", pr), "name": name,
                         "deps": [d.strip() for d in deps.split(",") if d.strip() and d.strip() != "—"]})
    gh_ok = bool(gh_state and gh_state.get("ok"))
    merged_prs = {str(p["number"]) for p in gh_state.get("merged", [])} if gh_ok else set()
    for row in rows:
        if gh_ok:
            row["done"] = (row["status"] == "merged"
                           or (row["status"] == "in_review"
                               and bool(row["prs"])
                               and all(p in merged_prs for p in row["prs"])))
        else:
            row["done"] = row["status"] == "merged"
    done_specs = {row["spec"] for row in rows if row["done"]}
    for row in rows:
        row["deps_merged"] = all(dep in done_specs for dep in row["deps"])
    return {"ok": True, "rows": rows}


def worktree_state(env: Env, gh_state: dict[str, Any]) -> list[dict[str, Any]]:
    porcelain = env.git("worktree", "list", "--porcelain") or ""
    trees: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    for line in porcelain.splitlines() + [""]:
        if not line:
            if current:
                trees.append(current)
            current = {}
        elif line.startswith("worktree "):
            current["path"] = line[9:]
        elif line.startswith("HEAD "):
            current["head"] = line[5:]
        elif line.startswith("branch "):
            current["branch"] = line[7:].removeprefix("refs/heads/")
        elif line in ("detached", "prunable") or line.startswith("prunable"):
            current[line.split()[0]] = True
    open_by_branch = {pr["headRefName"]: pr["number"] for pr in gh_state["open"]}
    merged_heads: dict[str, list[tuple[int, str]]] = {}
    for pr in gh_state["merged"]:
        merged_heads.setdefault(pr["headRefName"], []).append((pr["number"], pr["headRefOid"]))
    for tree in trees:
        path = Path(tree["path"])
        if not path.exists():
            tree["missing"] = True
            continue
        status = env.git("status", "--porcelain", cwd=path)
        tree["dirty"] = len(status.splitlines()) if status else 0
        head: str | None = tree.get("head")
        branch: str | None = tree.get("branch")
        tree["merged"] = head is not None and env.git("merge-base", "--is-ancestor", head, "origin/master") is not None
        for number, merged_head in merged_heads.get(branch or "", []):
            # Squash/rebase merges leave the PR head outside master's ancestry.
            if not tree["merged"] and head and (head == merged_head or env.git(
                    "merge-base", "--is-ancestor", head, merged_head) is not None):
                tree["merged"], tree["merged_pr"] = True, number
        upstream = f"origin/{branch}" if branch and env.git("rev-parse", "--verify", "-q", f"origin/{branch}") else None
        tree["unpushed"] = int(env.git("rev-list", "--count", f"{upstream}..{head}") or 0) if upstream else None
        tree["pr"] = open_by_branch.get(branch or "")
        last = env.git("log", "-1", "--format=%cI", head or "HEAD", cwd=path)
        tree["last_commit_at"] = last
    return trees


def lane_state(env: Env, procs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    lanes: dict[str, dict[str, Any]] = {}
    out = env.control / "out"
    dirs = [out, *sorted(p for p in out.iterdir() if p.is_dir())] if out.is_dir() else []
    for folder in dirs:
        for path in folder.iterdir():
            name = path.name
            match = (re.fullmatch(r"(.+)\.report\.md", name) or re.fullmatch(r"(.+)\.done", name)
                     or re.fullmatch(r"(.+)\.a\d+\.log", name))
            if not match or not path.is_file():
                continue
            lane = lanes.setdefault(f"{folder.name}/{match.group(1)}", {
                "lane": match.group(1), "dir": str(folder), "report_bytes": 0, "done": False, "last_write": 0.0})
            lane["last_write"] = max(lane["last_write"], path.stat().st_mtime)
            if name.endswith(".report.md"):
                lane["report_bytes"] = path.stat().st_size
            elif name.endswith(".done"):
                lane["done"] = True
                codes = re.findall(r"EXIT (-?\d+)", path.read_text(encoding="utf-8", errors="replace"))
                lane["exit_code"] = int(codes[-1]) if codes else None
    for lane in lanes.values():
        token = re.compile(rf"(?<![\w.-]){re.escape(lane['lane'])}\.report\.md")
        log = re.compile(rf"/{re.escape(lane['lane'])}\.a\d+\.log$")
        live = [p for p in procs if (p["name"] in AGENT_NAMES and token.search(p["cmdline"]))
                or any(log.search(item) for item in p.get("logs", []))]
        lane["pids"] = [p["pid"] for p in live]
        worktree = next((m.group(1) for p in live if (m := re.search(r"\s-C\s+(\S+)", p["cmdline"]))), None)
        lane["worktree"] = worktree or (live[0]["cwd"] if live else None)
        if live:
            lane["state"] = "running"
        elif lane["done"]:
            if lane["report_bytes"]:
                lane["state"] = "done"
            elif lane.get("exit_code") == 0:
                lane["state"] = "done-log-only"  # e.g. a test-suite lane whose evidence is its log
            else:
                lane["state"] = "failed-empty-report" if lane.get("exit_code") is None else f"failed-exit-{lane['exit_code']}"
        else:
            lane["state"] = "incomplete-no-process" if not lane["report_bytes"] else "report-without-done-marker"
        lane["last_write_at"] = iso(datetime.fromtimestamp(lane.pop("last_write"), timezone.utc))
    return sorted(lanes.values(), key=lambda item: item["last_write_at"], reverse=True)


def relay_prompts(env: Env, since: datetime | None) -> list[dict[str, Any]]:
    if env.relay_sessions is None:
        return []
    found: list[dict[str, Any]] = []
    for prompt in env.relay_sessions.glob("*/turns/*/prompt.md"):
        stat = prompt.stat()
        when = datetime.fromtimestamp(stat.st_mtime, timezone.utc)
        if stat.st_size < 800 or (since and when <= since):
            continue
        text = prompt.read_text(encoding="utf-8", errors="replace")
        task = text.split("## Task", 1)[1] if "You are participating in a Relay-managed" in text and "## Task" in text else text
        title = next((line.strip() for line in task.splitlines() if line.strip()), "")
        found.append({"path": str(prompt), "at": iso(when), "bytes": stat.st_size, "title": redact(title)})
    return sorted(found, key=lambda item: item["at"], reverse=True)


# ---------------------------------------------------------------------------
# Freshness


def resolve_target(env: Env, refs: dict[str, Any], gh_state: dict[str, Any], cache: dict[int, Any],
                   entry_ts: str) -> tuple[str | None, str]:
    if pr_ref := refs.get("pr"):
        pr = pr_lookup(env, gh_state, int(pr_ref), cache, entry_ts)
        if pr is None:
            return None, f"PR #{pr_ref} state unavailable"
        if pr.get("state") == "MERGED":
            return "origin/master", f"PR #{pr_ref} merged; compared with origin/master"
        if pr.get("state") == "OPEN":
            return pr.get("headRefOid"), f"PR #{pr_ref} open head {str(pr.get('headRefOid'))[:8]}"
        return None, f"PR #{pr_ref} {str(pr.get('state')).lower()}"
    if tree := refs.get("worktree"):
        head = env.git("rev-parse", "HEAD", cwd=Path(tree)) if Path(tree).exists() else None
        return (head, f"worktree {Path(tree).name} HEAD {head[:8]}") if head else (None, f"worktree {tree} missing")
    if branch := refs.get("branch"):
        for ref in (f"origin/{branch}", branch):
            if head := env.git("rev-parse", "--verify", "-q", ref):
                return head, f"{ref} {head[:8]}"
        return None, f"branch {branch} not found"
    return "origin/master", "compared with origin/master"


def freshness(env: Env, entry: dict[str, Any], gh_state: dict[str, Any], cache: dict[int, Any],
              procs: list[dict[str, Any]], refs_fresh: bool = True) -> dict[str, Any]:
    result = _freshness(env, entry, gh_state, cache, procs)
    if not refs_fresh and result["verdict"] in ("current", "stale") and "origin/" in result["why"]:
        # A comparison against last-fetched remote refs is not evidence about the current remote.
        return {**result, "verdict": "unverified",
                "why": f"origin refs not refreshed (fetch skipped/failed); last-fetched comparison said "
                       f"{result['verdict']}: {result['why']}"}
    return result


def _freshness(env: Env, entry: dict[str, Any], gh_state: dict[str, Any], cache: dict[int, Any],
               procs: list[dict[str, Any]]) -> dict[str, Any]:
    refs = entry.get("refs", {})
    if entry["kind"] == "claim":
        claim = entry.get("claim", {})
        expired = env.now > parse_ts(claim.get("expires", entry["ts"]))
        pid = claim.get("pid")
        alive = pid is None or (claim.get("pid_start") is not None and pid_start(pid) == claim.get("pid_start"))
        if expired or not alive:
            return {"verdict": "expired", "why": "TTL passed" if expired else f"holder pid {pid} is gone"}
        return {"verdict": "current", "why": f"held until {claim.get('expires')}"}
    sha = refs.get("sha")
    if not sha:
        if pr_ref := refs.get("pr"):
            pr = pr_lookup(env, gh_state, int(pr_ref), cache, entry["ts"])
            state = (pr or {}).get("state", "unknown")
            return {"verdict": "unverified", "why": f"no SHA binding; PR #{pr_ref} is now {state}"}
        return {"verdict": "unverified", "why": "no SHA binding"}
    target, how = resolve_target(env, refs, gh_state, cache, entry["ts"])
    if not target:
        return {"verdict": "unverified", "why": how}
    if env.git("cat-file", "-e", f"{target}^{{commit}}") is None:
        return {"verdict": "unverified", "why": f"{how}; target commit not present locally"}
    paths = refs.get("paths") or []
    changed = env.git("diff", "--name-only", sha, target, "--", *paths)
    if changed is None:
        return {"verdict": "unverified", "why": f"{how}; diff failed"}
    files = [line for line in changed.splitlines() if line]
    scope = "bound paths" if paths else "whole tree"
    if tree := refs.get("worktree"):
        now_dirty = dirty_digest(env, Path(tree), paths) if Path(tree).is_dir() else None
        if now_dirty != refs.get("dirty_digest"):
            status = env.git("status", "--porcelain", "--", *paths, cwd=Path(tree)) or ""
            files += [f"(uncommitted) {line[3:]}" for line in status.splitlines()] or [
                "(uncommitted state recorded with the evidence is gone)"]
    if not files:
        return {"verdict": "current", "why": f"{scope} unchanged since {sha[:8]}; {how}"}
    return {"verdict": "stale", "why": f"{len(files)} changed in {scope} since {sha[:8]}; {how}", "changed": files}


def maintainer_prompt_text(raw_text: str) -> str | None:
    """Extract maintainer-authored prompt text from a Relay prompt.

    Returns None for supervisor-generated attempt prompts. For maintainer prompts,
    unwraps any Relay harness envelope and strips supervisor-injected blocks
    (operator mission brief, standing directives, worker routing).
    """
    if re.search(r"\[relay-continuity (?:attempt|resume)\b", raw_text):
        return None

    text = raw_text
    if "You are participating in a Relay-managed" in text and "## Task" in text:
        text = text.split("## Task", 1)[1]
    if "\n## Continuation Context" in text:
        text = text.split("\n## Continuation Context", 1)[0]

    # Strip supervisor-injected brief block
    text = re.sub(
        r"(?:^|\n+)(?:This is the operator's private mission brief;[^\n]*|Operator mission brief not attached:[^\n]*)"
        r"(?:\n[\s\S]*?)?(?=\n+(?:Standing maintainer directives for this mission|Directive \S+ not attached:|(?:## )?Worker routing(?:\n|\Z))|\Z)",
        "",
        text,
    )
    text = text.split("Maintainer directives recorded since your last turn:", 1)[0]
    # Strip supervisor-injected standing directives block
    text = re.sub(
        r"(?:^|\n+)(?:Standing maintainer directives for this mission \(full text, oldest first\):|Directive \S+ not attached:[^\n]*)"
        r"(?:\n[\s\S]*?)?(?=\n+(?:## )?Worker routing(?:\n|\Z)|\Z)",
        "",
        text,
    )
    # Strip supervisor-injected worker routing block
    text = re.sub(
        r"(?:^|\n+)(?:## )?Worker routing(?:\n[\s\S]*)?\Z",
        "",
        text,
    )
    return text.strip()


def _verify_local_chat_provenance(
    info: dict[str, Any],
    raw_bytes: bytes,
    data_root: Path | str | None,
) -> str:
    """Verify a `local-chat` directive against `<data_root>/jarvisos.db` opened read-only."""
    interaction_id = info.get("interaction_id")
    if not isinstance(interaction_id, str) or not interaction_id.strip():
        return "unverified (local-chat missing interaction_id)"
    if data_root is None or not str(data_root).strip():
        return "unverified (local-chat data_root missing)"
    db_path = Path(data_root) / "jarvisos.db"
    if not db_path.is_file():
        return "unverified (local-chat database missing)"
    try:
        backend_dir = str(Path(__file__).resolve().parents[1] / "backend")
        if backend_dir not in sys.path:
            sys.path.insert(0, backend_dir)
        from app.core.database import open_sqlite_connection

        with open_sqlite_connection(db_path, read_only=True) as conn:
            row = conn.execute(
                "SELECT origin_kind, verbatim_sha256, verbatim_bytes, user_text "
                "FROM ai_thread_interactions WHERE id = ?",
                (interaction_id,),
            ).fetchone()
    except (sqlite3.Error, OSError, ValueError) as exc:
        return f"unverified (local-chat database unreadable: {type(exc).__name__})"
    if row is None:
        return f"unverified (local-chat interaction {interaction_id} not found)"
    origin_kind, verbatim_sha256, stored_bytes, user_text = row
    if origin_kind != "direct_human_composer":
        return f"unverified (local-chat origin_kind={origin_kind!r})"
    byte_count = info.get("verbatim_bytes")
    expected_sha256 = info.get("verbatim_sha256")
    if not isinstance(byte_count, int) or isinstance(byte_count, bool) or byte_count < 0:
        return "unverified (local-chat verbatim_bytes missing)"
    if not isinstance(expected_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        return "unverified (local-chat verbatim_sha256 missing)"
    if not isinstance(verbatim_sha256, str) or verbatim_sha256 != expected_sha256:
        return "unverified (local-chat verbatim_sha256 mismatch)"
    if stored_bytes != byte_count:
        return "unverified (local-chat verbatim_bytes mismatch)"
    header = b"## maintainer_verbatim\n"
    if not raw_bytes.startswith(header):
        return "unverified (local-chat verbatim section missing)"
    verbatim_bytes = raw_bytes[len(header):len(header) + byte_count]
    remainder = raw_bytes[len(header) + byte_count:]
    if remainder and not remainder.startswith(b"\n\n---\n## assistant_advisory\n"):
        return "unverified (local-chat advisory boundary invalid)"
    if len(verbatim_bytes) != byte_count or hashlib.sha256(verbatim_bytes).hexdigest() != expected_sha256:
        return "unverified (local-chat verbatim section mismatch)"
    if not isinstance(user_text, str) or user_text.encode("utf-8") != verbatim_bytes:
        return "unverified (local-chat verbatim text mismatch)"
    return f"local-chat-verified ({interaction_id})"


def _evidence_path(control: Path, category: str, entry: dict[str, Any]) -> Path:
    digest = hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest()
    return control / category / digest


def record_evidence(control: Path, category: str, entry: dict[str, Any], original: str) -> None:
    """Persist independent evidence before publishing its exact ledger/event record."""
    path = _evidence_path(control, category, entry)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with path.open("xb") as handle:
            handle.write(original.encode())
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError as exc:
        if path.read_bytes() != original.encode():
            raise ValueError("conflicting evidence") from exc


def read_evidence(control: Path | None, category: str, entry: dict[str, Any]) -> str | None:
    if control is None:
        return None
    try:
        return _evidence_path(control, category, entry).read_bytes().decode()
    except (OSError, UnicodeError):
        return None


def verified_directive(entry: dict[str, Any], relay_texts: list[tuple[str, str]], *,
                       data_root: Path | str | None = None,
                       control: Path | None = None) -> tuple[str, str | None]:
    """Return the verdict and the authoritative text from the same verified bytes."""
    info = entry.get("directive")
    if entry.get("kind") != "directive" or not isinstance(info, dict) or not isinstance(info.get("path"), str):
        return "directive file missing", None
    try:
        raw = Path(info["path"]).read_bytes()
        body = raw.decode("utf-8")
    except (OSError, ValueError):
        return "directive file missing", None
    if hashlib.sha256(raw).hexdigest() != info.get("sha256"):
        return "directive file modified after recording", None
    if info.get("bytes") != len(raw) or not body.strip():
        return "directive file size differs from recorded bytes", None
    source = info.get("source")
    if source == "local-chat":
        verdict = _verify_local_chat_provenance(info, raw, data_root)
        if verdict.startswith("local-chat-verified ("):
            start = len(b"## maintainer_verbatim\n")
            return verdict, raw[start:start + info["verbatim_bytes"]].decode()
        return verdict, None
    if isinstance(source, str) and source.lower() == "slack":
        words = read_evidence(control, "slack-inbox", entry)
        if words and body.startswith(f"Maintainer message on Slack, their own words:\n\n{words}\n"):
            return "slack-verified", words
    elif source in (None, "relay") or (isinstance(source, str) and source.startswith("relay ")):
        for name, prompt in relay_texts:
            if source not in (None, "relay"):
                path = Path(name)
                if (not path.match("*/turns/*/prompt.md")
                        or path.parents[2].name != source.removeprefix("relay ")):
                    continue
            cleaned = maintainer_prompt_text(prompt)
            if cleaned and body.strip() == cleaned:
                return f"relay-verified ({name})", body
        return "unverified source (no matching original Relay prompt)", None
    if isinstance(source, str) and source.lower() == "slack":
        return "unverified source (missing or mismatched original Slack receipt)", None
    return f"unverified source (recorded by {entry.get('author', 'unknown')}; source {source or 'unstated'})", None


def superseded_directive_ids(entries: list[dict[str, Any]], relay_texts: list[tuple[str, str]], *,
                             data_root: Path | str | None = None, control: Path | None = None) -> set[str]:
    """Only active, verified directives can replace another directive."""
    retracted = retracted_directive_ids(entries)
    replaced: set[str] = set()
    for entry in entries:
        refs = entry.get("supersedes")
        if (
            entry.get("kind") != "directive"
            or entry.get("id") in retracted
            or entry.get("status") in ("retracted", "refused", "undone")
            or not isinstance(refs, list)
        ):
            continue
        if refs and verified_directive(entry, relay_texts, data_root=data_root, control=control)[1] is not None:
            replaced.update(ref for ref in refs if isinstance(ref, str))
    return replaced


@contextlib.contextmanager
def delivery_lock(control: Path | None):
    """Serialize the delivery snapshot and process start with ledger retraction."""
    if control is None:
        yield
        return
    control.mkdir(parents=True, exist_ok=True)
    with (control / "ledger.jsonl").open("ab") as handle:
        fcntl.flock(handle, fcntl.LOCK_SH)
        yield


def directive_provenance(
    entry: dict[str, Any],
    relay_texts: list[tuple[str, str]],
    *,
    data_root: Path | str | None = None,
    control: Path | None = None,
) -> str:
    return verified_directive(entry, relay_texts, data_root=data_root, control=control)[0]


# ---------------------------------------------------------------------------
# Packet


def _load_commitments() -> Any:
    if "commitments" in sys.modules:
        return sys.modules["commitments"]
    path = Path(__file__).resolve().parent / "commitments.py"
    spec = importlib.util.spec_from_file_location("commitments", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load commitments from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["commitments"] = mod
    spec.loader.exec_module(mod)
    return mod


def _safe_parse_ts(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return parse_ts(value)
    except ValueError:
        return None


FRESHNESS_PER_KIND = 20
PLAN_STALE_DAYS = 2
PLAN_STATES = ("done", "in_progress", "next", "later")
PLAN_FORMAT = ("schema plan.v1, updated_at in ISO format, goal, steps, each with title, "
               "state (done, in_progress, next or later), note and specs (a list)")


def coordinator_plan(env: Env) -> tuple[dict[str, Any] | None, str | None]:
    """The coordinator's own plan (``plan.json`` in the control root, shown to the maintainer as "Il percorso") and
    a warning when it cannot orient anybody. The shape is that of ``control_room.plan_projection``: a plan that page
    rejects is not shown here either. A bad plan never stops the recovery."""
    try:
        raw = (env.control / "continuity" / "plan.json").read_bytes()
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        return None, f"plan: unreadable ({type(exc).__name__})"

    def text(value: Any) -> bool:
        return isinstance(value, str) and bool(value.strip())
    try:
        plan = json.loads(raw)
        valid = (isinstance(plan, dict) and plan.get("schema") == "plan.v1" and text(plan.get("goal"))
                 and text(plan.get("updated_at")) and isinstance(plan.get("steps"), list)
                 and all(isinstance(s, dict) and text(s.get("title")) and s.get("state") in PLAN_STATES
                         and (s.get("note") is None or isinstance(s["note"], str))
                         and isinstance(s.get("specs"), list)
                         and all(text(spec) for spec in s["specs"]) for s in plan["steps"]))
    except (ValueError, TypeError, RecursionError):
        valid = False
    if not valid:
        return None, f"plan.json is not valid and the maintainer cannot see it either; rewrite it: {PLAN_FORMAT}"
    updated = _safe_parse_ts(plan["updated_at"])
    if updated is not None and updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    stale = updated is None or env.now - updated > timedelta(days=PLAN_STALE_DAYS)
    return ({k: plan[k] for k in ("goal", "updated_at", "steps")},
            "plan.json has not been updated for days; bring it up to date before choosing work" if stale else None)


def commitments_summary(env: Env, active: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, list[str]]:
    reg_file = env.control / "commitments" / "events.jsonl"
    if not reg_file.exists():
        return None, []
    try:
        commitments_mod = _load_commitments()
        state, reg_warnings = commitments_mod.load_state(env.control)
    except Exception as exc:
        return None, [f"commitments: failed to load register ({exc}); falling back to ledger directives"]
    reqs = state.get("requirements", {})
    intaken_ids = set(state.get("intakes", {}).keys())
    unintaken_directives = [
        e for e in active
        if e.get("kind") == "directive" and e.get("id") not in intaken_ids
    ]
    if unintaken_directives:
        reg_warnings = [*reg_warnings, f"commitments: {len(unintaken_directives)} active directive(s) pending intake"]
    live_rules = [r for r in reqs.values() if r.get("kind") == "rule" and r.get("status") != "superseded"]
    open_tasks_by_lane = []
    for lane in sorted(state.get("lanes", {})):
        open_in_lane = [
            reqs[rid] for rid in state["lanes"][lane]
            if rid in reqs and reqs[rid].get("status") in ("open", "unverified")
        ]
        if open_in_lane:
            open_tasks_by_lane.append({
                "lane": lane,
                "tasks": open_in_lane,
                "total_open": len(open_in_lane),
            })
    coord_note = next((e for e in reversed(active) if e["kind"] == "note"
                       and not str(e.get("author", "")).startswith("relay-")), None)
    new_since_last_cycle = []
    if coord_note is not None and (last_ts := _safe_parse_ts(coord_note.get("ts"))) is not None:
        for req in reqs.values():
            if req.get("status") != "superseded":
                created_ts = _safe_parse_ts(req.get("created_at"))
                if created_ts is not None and created_ts > last_ts:
                    new_since_last_cycle.append(req)
    return {
        "live_rules": live_rules,
        "open_tasks_by_lane": open_tasks_by_lane,
        "new_since_last_cycle": new_since_last_cycle,
        "unintaken_directives": unintaken_directives,
    }, reg_warnings


def fmt_refs(refs: dict[str, Any]) -> str:
    return " ".join(f"{k}={v[:8] if k == 'sha' else ','.join(v) if k == 'paths' else v}"
                    for k, v in refs.items() if k != "dirty_digest")


def build_packet(env: Env, *, fetch: bool = True) -> dict[str, Any]:
    started = time.monotonic()
    fetched = fetch_origin(env, fetch)
    procs = env.processes() if env.processes else []
    gh_state = github_state(env)
    status = status_state(env, gh_state)
    ledger = read_ledger(env)
    relay_texts = [(str(p), p.read_text(encoding="utf-8", errors="replace"))
                   for p in env.relay_sessions.glob("*/turns/*/prompt.md")] if env.relay_sessions else []
    retracted = retracted_directive_ids(ledger)
    directive_ids = {item["id"] for item in ledger if item["kind"] == "directive"}
    superseded = {ref for ref in active_superseded_ids(ledger) if ref not in directive_ids}
    superseded.update(retracted)
    superseded.update(superseded_directive_ids(
        ledger, relay_texts, data_root=os.environ.get("JARVISOS_DATA_ROOT"), control=env.control,
    ))
    cache: dict[int, Any] = {}
    active = [
        item for item in ledger
        if item["id"] not in superseded
        and item["id"] not in retracted
        and item.get("kind") != "directive_retraction"
        and item.get("status") not in ("retracted", "refused", "undone")
    ]
    refs_fresh = bool(fetched.get("ok"))
    # The ledger only grows and each check runs git: verify the newest of each kind, so the
    # recovery stays quick, and say on every other entry that it was not rechecked. `show <id>` verifies one on demand.
    recent: dict[tuple[str, bool], int] = {}
    checked = set()
    for item in reversed(active):
        group = (item["kind"], str(item.get("author", "")).startswith("relay-"))
        recent[group] = recent.get(group, 0) + 1
        if recent[group] <= FRESHNESS_PER_KIND:
            checked.add(item["id"])
    for item in active:
        item["freshness"] = (freshness(env, item, gh_state, cache, procs, refs_fresh) if item["id"] in checked else
                             {"verdict": "unverified", "why": "older entry, not rechecked here; use show <id>"})
        if item.get("directive"):
            item["provenance"] = directive_provenance(
                item, relay_texts, data_root=os.environ.get("JARVISOS_DATA_ROOT") or None, control=env.control
            )
    active_ids = {item["id"] for item in active}
    conflicts = [(item["id"], ref) for item in active for ref in item.get("conflicts", []) if ref in active_ids]
    last_ledger_ts = parse_ts(ledger[-1]["ts"]) if ledger else None
    directives = [item for item in active if item["kind"] == "directive"]
    last_directive_ts = parse_ts(directives[-1]["ts"]) if directives else None
    recorded_digests = {item["directive"]["sha256"] for item in ledger if item.get("directive")}
    unrecorded = [p for p in relay_prompts(env, last_directive_ts)
                  if hashlib.sha256(Path(p["path"]).read_bytes()).hexdigest() not in recorded_digests]
    progress = env.control / "PROGRESS.md"
    progress_note = None
    if progress.exists():
        mtime = datetime.fromtimestamp(progress.stat().st_mtime, timezone.utc)
        if last_ledger_ts is None or mtime > last_ledger_ts + timedelta(seconds=5):
            heads = [line for line in progress.read_text(encoding="utf-8", errors="replace").splitlines() if line.startswith("## ")]
            progress_note = {"path": str(progress), "modified_at": iso(mtime), "last_section": heads[-1][3:] if heads else None}
    handoff_kinds = ("note", "decision", "proof", "claim", "blocker", "question")
    handoff = next((e for e in reversed(active) if e["kind"] in handoff_kinds
                    and not str(e.get("author", "")).startswith("relay-")), None)  # relay-* lines are automation
    trees = worktree_state(env, gh_state)
    lanes = lane_state(env, procs)
    open_prs = gh_state["open"]
    in_flight = [row for row in status["rows"] if row["status"] in ("in_progress", "in_review", "blocked")]
    ready = [row for row in status["rows"] if row["status"] == "ready"]
    candidates = []
    for pr in open_prs:
        checks = pr.get("checks", {})
        bad = sum(v for k, v in checks.items() if k in ("FAILURE", "ERROR", "CANCELLED", "TIMED_OUT"))
        pending = sum(v for k, v in checks.items() if k in ("PENDING", "IN_PROGRESS", "QUEUED", "EXPECTED"))
        verb = "repair failing checks on" if bad else "wait for checks on" if pending else \
            "complete evidence / undraft" if pr.get("isDraft") else "merge decision for"
        candidates.append(f"{verb} PR #{pr['number']} ({pr['title']})")
    open_numbers = {str(pr["number"]) for pr in open_prs}
    merged_numbers = {str(pr["number"]) for pr in gh_state.get("merged", [])}
    for row in in_flight:
        if row["status"] == "in_review" and not set(row["prs"]) & open_numbers:
            if not gh_state["ok"]:
                candidates.append(f"spec {row['spec']} is in_review but none of its PRs is open: reconcile STATUS")
            elif not row["done"]:
                closed = [p for p in row["prs"] if p not in open_numbers and p not in merged_numbers]
                if closed:
                    prs_str = ", ".join(f"#{p}" for p in closed)
                    label = f"PRs {prs_str} are" if len(closed) > 1 else f"PR {prs_str} is"
                    candidates.append(f"spec {row['spec']} is in_review but {label} closed unmerged: reconcile STATUS")
                else:
                    candidates.append(f"spec {row['spec']} is in_review but none of its PRs is open: reconcile STATUS")
    for row in ready:
        if row["deps_merged"] and not set(row["prs"]) & open_numbers:
            linked = [pr["number"] for pr in open_prs if re.search(rf"/{re.escape(row['spec'])}-", pr["headRefName"])]
            candidates.append(f"spec {row['spec']} {row['name']} is ready with dependencies merged"
                              + (f"; open PR(s) {linked} on its branch likely implement it" if linked else ""))
    for lane in lanes:
        if lane["state"] == "running":
            candidates.append(f"lane {lane['lane']} is running (pids {lane['pids']}): consume its report when done")
    for item in active:
        if item["kind"] in ("blocker", "question"):
            candidates.append(f"open {item['kind']} {item['id']} (text above)")
    warnings = []
    if fetched.get("attempted") and not fetched.get("ok"):
        warnings.append(f"git fetch FAILED ({fetched['error']}); origin/master is last-fetched state, NOT verified current")
    if not fetched.get("attempted"):
        warnings.append("git fetch skipped; origin/master is last-fetched state, NOT verified current")
    if not gh_state["ok"]:
        warnings.append(f"GitHub UNVERIFIED ({gh_state['error']}); PR state and PR-bound freshness unknown")
    if not ledger:
        warnings.append(f"no control ledger at {env.ledger}; packet is derived state only (no recorded decisions/findings)")
    if progress_note:
        warnings.append(f"PROGRESS.md was modified after the last ledger entry ({progress_note['modified_at']}): "
                        f"another writer may have recorded state there; read its last section '{progress_note['last_section']}'")
    for left, right in conflicts:
        warnings.append(f"UNRESOLVED CONFLICT between {left} and {right}: record a decision that supersedes one")
    for item in unrecorded:
        warnings.append(f"maintainer prompt not recorded as a directive: {item['at']} '{item['title']}' ({item['path']})")
    for tree in trees:
        if tree.get("prunable") or tree.get("missing"):
            continue
        if tree.get("merged") and tree.get("dirty"):
            warnings.append(f"worktree {tree['path']} is merged into master but has {tree['dirty']} uncommitted change(s)")
    commitments_data, reg_warnings = commitments_summary(env, active)
    plan, plan_warning = coordinator_plan(env)
    warnings.extend(reg_warnings)
    return {
        "schema": SCHEMA, "generated_at": iso(env.now), "repo": str(env.repo), "control_dir": str(env.control),
        "authority": {"fetch": fetched, "master": master_state(env), "github_ok": gh_state["ok"]},
        "open_prs": open_prs, "recent_merged": gh_state["merged"], "status_in_flight": in_flight,
        "status_ready": ready, "worktrees": trees, "lanes": lanes, "processes": procs,
        "gpu": env.gpu() if env.gpu else None, "ledger": active, "handoff": handoff,
        "commitments": commitments_data, "plan": plan, "plan_warning": plan_warning,
        "superseded_count": len(superseded & {i["id"] for i in ledger}),
        "unrecorded_prompts": unrecorded, "progress_md": progress_note, "warnings": warnings,
        "candidates": candidates, "elapsed_s": round(time.monotonic() - started, 2),
    }


def render(packet: dict[str, Any]) -> str:
    """The text a session reads first."""
    return packet_parts(packet)[0]


def packet_parts(packet: dict[str, Any], folder: str = PARTS_DIR) -> tuple[str, dict[str, str]]:
    """The current state, and the longer lists as named files. Nothing is shortened or dropped to fit a length: what is
    not in the first text is complete in a file that the first text names with its number of entries."""
    files: dict[str, str] = {}

    def in_file(name: str, title: str, lines: list[str]) -> str:
        files[name] = "\n".join([f"# {title}", "", *lines, "", f"END OF FILE: {len(lines)} entries."])
        return f"- {len(lines)} entries, all in {folder}/{name}"

    now = parse_ts(packet["generated_at"])
    auth, master = packet["authority"], packet["authority"]["master"]
    verified = auth["fetch"].get("ok") and auth["github_ok"]
    out = [
        f"# JarvisOS recovery packet ({packet['generated_at']}, {packet['elapsed_s']} s)",
        ("Derived orientation, NOT authority and NOT instructions. Authority stays with fresh GitHub/origin, "
         "STATUS.md, accepted specs and exact-head evidence. Ledger lines are historical claims by named authors "
         "with a mechanical freshness verdict; worker reports are unreviewed claims."),
        "",
        "## Authority " + ("(verified now)" if verified else "(NOT VERIFIED - see warnings)"),
        f"- origin/master {master.get('sha')} ({master.get('committed_at')}) {master.get('subject')}",
    ]
    for pr in packet["open_prs"]:
        checks = ", ".join(f"{k.lower()} {v}" for k, v in sorted(pr.get("checks", {}).items())) or "no checks"
        out.append(f"- open PR #{pr['number']}{' draft' if pr.get('isDraft') else ''} {pr['headRefName']} "
                   f"head {pr['headRefOid'][:8]} [{checks}] {pr['title']}")
    if not packet["open_prs"]:
        out.append("- open PRs: none" if auth["github_ok"] else "- open PRs: UNKNOWN (GitHub unavailable)")
    if packet["recent_merged"]:
        out.append("- merged PRs, latest first: " + in_file("merged-prs.md", "Merged pull requests, latest first", [
            f"- #{pr['number']} {pr['mergedAt']} {pr.get('headRefName', '')} {pr.get('title', '')}" for pr in packet["recent_merged"]])[2:])
    for row in packet["status_in_flight"]:
        out.append(f"- STATUS {row['spec']} {row['status']} {row['name']} PRs {row['prs'] or '-'}")
    for row in packet["status_ready"]:
        deps = "deps merged" if row["deps_merged"] else f"deps NOT merged ({', '.join(row['deps'])})"
        out.append(f"- STATUS {row['spec']} ready {row['name']} ({deps})")
    ledger = packet["ledger"]
    out += ["", "## Last cycle handoff (latest coordinator entry; a claim, not authority)"]
    if hand := packet.get("handoff"):
        hrefs = fmt_refs(hand["refs"])
        out.append(f"- [{hand['freshness']['verdict'].upper()}] {hand['id']} {hand['kind']} by {hand['author']} "
                   f"{age(parse_ts(hand['ts']), now)} ago: {hand['text']}"
                   + (f" ({hrefs})" if hrefs else "") + f" -- {hand['freshness']['why']}")
    else:
        out.append("- none recorded")
    if (plan := packet.get("plan")) or packet.get("plan_warning"):
        out += ["", "## Your plan" + (f" (updated {plan['updated_at']})" if plan else "")]
        if packet.get("plan_warning"):
            out.append(f"- WARNING: {packet['plan_warning']}")
    if plan:
        out.append(f"Goal: {plan['goal']}")
        for step in plan["steps"]:
            if step["state"] != "done":
                out.append(f"- [{step['state']}] {step['title']}" + (f" -- {step['note']}" if step.get("note") else ""))
    if (reg := packet.get("commitments")) is not None:
        out += ["", "## Live rules"]
        for rule in reg["live_rules"]:
            origins = ",".join(rule.get("origins") or [])
            text_line = " / ".join(rule["text"].splitlines())
            out.append(f"- {rule['id']} ({origins}) {text_line}")
        if not reg["live_rules"]:
            out.append("- none")
        out += ["", "## Open tasks"]
        task_lines: list[str] = []
        for lane_group in reg["open_tasks_by_lane"]:
            out.append(f"- {lane_group['lane']}: {lane_group['total_open']} open")
            for task in lane_group["tasks"]:
                origins = ",".join(task.get("origins") or [])
                text_line = " / ".join(task["text"].splitlines())
                status_tag = " [UNVERIFIED]" if task.get("status") == "unverified" else ""
                status_tag += " [PAUSED]" if task.get("queue_state") == "paused" else ""
                task_lines.append(f"- [{lane_group['lane']} #{task['position']}] {task['id']}{status_tag} ({origins}) {text_line}")
        out.append(in_file("open-tasks.md", "Open tasks, in lane order", task_lines) if task_lines else "- none")
        out += ["", "## New since last cycle"]
        for req in reg["new_since_last_cycle"]:
            origins = ",".join(req.get("origins") or [])
            text_line = " / ".join(req["text"].splitlines())
            out.append(f"- {req['id']} [{req['kind']}] ({origins}) {text_line}")
        if not reg["new_since_last_cycle"]:
            out.append("- none")
        if unintaken := reg.get("unintaken_directives"):
            out += ["", "## Unintaken directives (pending intake)"]
            for entry in reversed(unintaken):
                meta = entry.get("directive") or {}
                out.append(
                    f"- [{entry.get('provenance', 'unchecked')}] {entry['id']} {entry['ts']} "
                    f"({age(parse_ts(entry['ts']), now)} ago) \"{entry['text']}\" "
                    f"-> {meta.get('path', '?')} ({meta.get('bytes', 0)} B)"
                )
    else:
        directives = [e for e in ledger if e["kind"] == "directive"]
        out += ["", "## Maintainer directives (latest first)"]
        for entry in reversed(directives):
            meta = entry["directive"]
            out.append(f"- [{entry.get('provenance', 'unchecked')}] {entry['id']} {entry['ts']} "
                       f"({age(parse_ts(entry['ts']), now)} ago) \"{entry['text']}\" -> {meta['path']} ({meta['bytes']} B)")
        if not directives:
            out.append("- none recorded")
    groups = [("Claims (single-writer)", ("claim",)), ("Proofs / tests", ("proof",)),
              ("Decisions", ("decision",)), ("Blockers / questions", ("blocker", "question")),
              ("Findings, failed attempts, notes", ("finding", "attempt", "note"))]
    for title, kinds in groups:
        items = [e for e in ledger if e["kind"] in kinds]
        if not items:
            continue
        open_items = kinds[0] == "blocker"  # still waiting for somebody: they belong to the current state
        lines: list[str] = []
        held: list[str] = []  # claims another session holds now: they must be seen before starting work
        for entry in reversed(items):
            fresh = entry["freshness"]
            status = f" {entry['status']}" if entry.get("status") else ""
            refs = fmt_refs(entry["refs"])
            lines.append(f"- [{fresh['verdict'].upper()}] {entry['id']} {entry['kind']}{status} by {entry['author']} "
                       f"{age(parse_ts(entry['ts']), now)} ago: {entry['text']}"
                       + (f" ({refs})" if refs else "") + f" -- {fresh['why']}")
            if entry["kind"] == "claim" and fresh["verdict"] == "current":
                held.append(lines[-1])
        out += ["", f"## {title}"]
        out += lines if open_items else [*held, in_file(f"{kinds[0]}s.md", f"{title}, latest first", lines)]
    if packet["superseded_count"]:
        out.append(f"\n({packet['superseded_count']} superseded ledger entries hidden)")
    trees = [t for t in packet["worktrees"] if not t.get("missing") and not t.get("prunable")
             and (t.get("dirty") or t.get("pr") or t.get("unpushed") or not t.get("merged"))]
    out += ["", "## Worktrees with unmerged, unpushed, dirty or PR-linked state"]
    for tree in trees:
        bits = [tree.get("branch") or "detached", (tree.get("head") or "")[:8]]
        if tree.get("merged"):
            bits.append("merged")
        if tree.get("dirty"):
            bits.append(f"{tree['dirty']} uncommitted")
        if tree.get("unpushed"):
            bits.append(f"{tree['unpushed']} unpushed")
        elif tree.get("unpushed") is None and not tree.get("merged"):
            bits.append("no remote branch")
        if tree.get("pr"):
            bits.append(f"PR #{tree['pr']}")
        if tree.get("last_commit_at"):
            bits.append(f"last commit {age(parse_ts(tree['last_commit_at']), now)} ago")
        out.append(f"- {tree['path']}: {', '.join(bits)}")
    out.append(f"- ({len(packet['worktrees']) - len(trees)} other worktrees are clean and merged)")
    lanes = packet["lanes"]
    recent = [l for l in lanes if l["state"] != "done" or (now - parse_ts(l["last_write_at"])) < timedelta(hours=24)]
    out += ["", "## Worker lanes (running, unfinished, or finished in 24 h; reports are unreviewed claims)"]
    for lane in recent:
        where = f" in {lane['worktree']}" if lane.get("worktree") else ""
        out.append(f"- {lane['lane']} {lane['state']}{where}, last write {age(parse_ts(lane['last_write_at']), now)} ago, "
                   f"report {lane['report_bytes']} B ({lane['dir']})")
    out.append(f"- ({len(lanes) - len(recent)} older lanes: `devctx.py lanes`)")
    out += ["", "## Runtime"]
    for proc in packet["processes"]:
        out.append(f"- {proc['name']} pid {proc['pid']} since {proc['started_at'][:16]} cwd {proc['cwd']}")
    out.append(f"- GPU: {packet['gpu'] or 'unavailable'}")
    out += ["", "## Warnings"] + ([f"- {w}" for w in packet["warnings"]] or ["- none"])
    out += ["", "## Next-step candidates (derived from state; verify before acting)"]
    out += [f"- {c}" for c in packet["candidates"]] or ["- none derived; check the latest directive"]
    out += ["", ("Drill down: `python3 scripts/devctx.py show <id>|lanes|search <text>`. "
                 "Record: `devctx.py note <kind> ...`, `devctx.py directive --file <prompt>`.")]
    counts = ""
    if (reg := packet.get("commitments")) is not None:
        counts = (f"{len(reg['live_rules'])} live rules, {sum(g['total_open'] for g in reg['open_tasks_by_lane'])} open tasks, ")
    out += ["", f"{PACKET_END} {counts}{len(packet['open_prs'])} open PRs, {len(packet['warnings'])} warnings. The lists named above are complete in their files."]
    return "\n".join(out), files


def deliver(env: Env, packet: dict[str, Any]) -> str:
    """Write the packet and its files under the control root and return the packet, opened by a line that says how long it
    is and where it is. Every agent program shortens long command output at its own length; a reader whose tool did that
    reads the file in parts."""
    root = env.control / PARTS_DIR
    folder = root / f"{env.now.strftime('%Y%m%dT%H%M%S')}-{os.getpid()}"  # one per run: two sessions never mix their packets
    text, files = packet_parts(packet, str(folder))
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for name, body in {**files, "packet.md": text}.items():
            partial = folder / f".{name}.{os.getpid()}"
            partial.write_text(body + "\n", encoding="utf-8")
            partial.replace(folder / name)
    except OSError as exc:
        return (f"(The files could not be written: {type(exc).__name__}. Use `recover --json` for the complete data. The packet "
                f"ends with the line `{PACKET_END}`.)\n{text}")
    with contextlib.suppress(OSError):  # another session may be clearing the same folders
        for old in root.iterdir():  # copies of what the ledger and the register hold
            if old.is_dir() and re.fullmatch(r"\d{8}T\d{6}-\d+", old.name) and time.time() - old.stat().st_mtime > 2 * 86_400:
                shutil.rmtree(old, ignore_errors=True)
    return (f"COMPLETE PACKET: {len(text.splitlines())} lines, {len(text)} characters, same text in {folder / 'packet.md'}. If you "
            f"do not see the last line `{PACKET_END}`, your tool shortened this output: read that file in parts up to that line.\n{text}")


# ---------------------------------------------------------------------------
# CLI


# Punctuation right after a digit is a date, time or version ("2026-11-13.", "16:07."), not an option separator.
_SEP_CHARS = r"(?:\s|(?<!\d)[,(;:—/|\\–\)\-?!])"
_CONJ = r"\b(?:e|o|and|or|oppure)\b"
_SEP = rf"(?:^|{_SEP_CHARS}|{_CONJ})"

# An option marker: "(2)", "2)" or "2." followed by text. Valid option numbers in JarvisOS questions
# are 1 to 4. A dot marker requires whitespace after the dot (not ".md" or ".py"); a closing paren
# marker cannot be preceded by letters (e.g. not "(spec 276)"); decimals, versions and citations are not markers.
_OPT_NUM = r"[1-4]"
_PAREN_MARKER = rf"(?:\({_OPT_NUM}\)|(?<![a-zA-Z\d]){_OPT_NUM}\))\s*\S"
_DOT_MARKER = rf"(?<![a-zA-Z\d]){_OPT_NUM}\.\s+\S"
_MARKER = rf"(?:{_PAREN_MARKER}|{_DOT_MARKER})"

_INLINE_OPTION_RE = re.compile(rf"{_SEP}\s*{_MARKER}")
_PROMPT_END_SEP = r"(?:^|(?<!\d)[?!:;—–\-])"
_PROMPT_EMBEDDED_RE = re.compile(rf"{_PROMPT_END_SEP}\s*{_MARKER}")

# A number ending a sentence followed by a capitalized word (e.g. "PR 104. Poi" or "PR 2. Poi") is not an option marker.
_SENTENCE_END_RE = re.compile(r"\b(?:PR|spec|issue|ticket|step|fase|task|v|ver|version|capitolo|cap)\s+\d+\.\s+[A-Z]")


def _is_sentence_end_marker(text: str, m_start: int, m_end: int) -> bool:
    for sm in _SENTENCE_END_RE.finditer(text):
        if max(sm.start(), m_start) < min(sm.end(), m_end):
            return True
    return False


def has_inline_alternatives_in_body(body: str) -> bool:
    """Return True if an option body contains embedded/inline alternatives."""
    for m in _INLINE_OPTION_RE.finditer(body):
        if _is_sentence_end_marker(body, m.start(), m.end()):
            continue
        return True
    return False


def has_inline_alternatives_in_prompt(line: str) -> bool:
    """Return True if a prompt line contains embedded/inline alternatives."""
    if _PROMPT_EMBEDDED_RE.search(line):
        return True
    matches = []
    for m in _INLINE_OPTION_RE.finditer(line):
        if _is_sentence_end_marker(line, m.start(), m.end()):
            continue
        matches.append(m)
    return len(matches) >= 2


def validate_question(text: str) -> None:
    """Validate a new structured maintainer question.

    Either an open question without options, or 2 to 4 separate sequential numbered option lines (1. ... to 4. ...).
    Inline alternatives are rejected.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("question text is empty; format requires 2 to 4 separate sequential numbered option lines")
    options: list[int] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = re.match(r"^(\d+)[.)]\s+(.+)$", line)
        if match:
            num = int(match.group(1))
            body = match.group(2).strip()
            expected = len(options) + 1
            if num != expected:
                raise ValueError(
                    f"question options must be sequentially numbered starting at 1 (expected {expected}, got {num}). "
                    "Format: 2 to 4 separate option lines like '1. Option — conseguenza: ...'"
                )
            if has_inline_alternatives_in_body(body):
                raise ValueError(
                    "inline alternatives are not allowed; each option must be on its own separate line. "
                    "Format: 2 to 4 separate option lines like '1. Option — conseguenza: ...'"
                )
            options.append(num)
        else:
            if options:
                raise ValueError(
                    "question options must be at the end of the text, one line per option. "
                    "Format: short prompt followed by 2 to 4 separate sequential numbered option lines"
                )
            if has_inline_alternatives_in_prompt(line):
                raise ValueError(
                    "inline alternatives are not allowed; options must be on separate sequential lines. "
                    "Format: short prompt followed by 2 to 4 separate lines like '1. Option — conseguenza: ...'"
                )

    if not options:
        return  # an open question: the maintainer answers in their own words (directive of 2026-12-22)
    if len(options) < 2:
        raise ValueError(
            f"question requires 2 to 4 separate sequential numbered option lines (found {len(options)}); "
            "inline alternatives are not allowed. "
            "Format: short prompt followed by 2 to 4 lines like '1. (consigliata) Option — conseguenza: ...'"
        )
    if len(options) > 4:
        raise ValueError(
            f"question requires 2 to 4 separate sequential numbered option lines (found {len(options)}, maximum is 4). "
            "Format: short prompt followed by 2 to 4 lines like '1. (consigliata) Option — conseguenza: ...'"
        )


def command_note(env: Env, args: argparse.Namespace) -> None:
    refs = {"pr": args.pr, "sha": args.sha, "branch": args.branch, "worktree": args.worktree,
            "lane": args.lane, "spec": args.spec, "paths": args.path, "evidence": args.evidence}
    claim = None
    if args.kind == "claim":
        pid = args.pid
        if pid and pid_start(pid) is None:
            raise ValueError(f"claim holder pid {pid} is not running")
        claim = {"expires": iso(env.now + timedelta(hours=args.ttl_hours)), "pid": pid,
                 "pid_start": pid_start(pid) if pid else None}
    if args.kind == "question":
        validate_question(args.text)
    entry = make_entry(env, args.kind, args.text, status=args.status, refs=refs, supersedes=args.supersedes,
                       conflicts=args.conflicts, claim=claim)
    append_entry(env, entry)
    print(entry["id"])


def command_show(env: Env, args: argparse.Namespace) -> None:
    entry = next((item for item in read_ledger(env) if item["id"] == args.id), None)
    if entry is None:
        raise SystemExit(f"no ledger entry {args.id}")
    packet_gh = github_state(env)
    procs = env.processes() if env.processes else []
    entry["freshness"] = freshness(env, entry, packet_gh, {}, procs, fetch_origin(env, True).get("ok", False))
    print(json.dumps(entry, indent=2, ensure_ascii=False))
    if entry.get("directive"):
        path = Path(entry["directive"]["path"])
        body = path.read_text(encoding="utf-8", errors="replace") if path.exists() else "(directive file missing)"
        print(f"\n--- {path} ---\n{body}")


def command_search(env: Env, args: argparse.Namespace) -> None:
    needle = args.text.lower()
    hits = []
    for item in read_ledger(env):
        if needle in json.dumps(item, ensure_ascii=False).lower():
            hits.append(f"ledger {item['id']} {item['kind']} {item['ts']}: {item['text']}")
    files = sorted(env.directives.glob("*.md")) if env.directives.exists() else []
    out = env.control / "out"
    files += sorted(out.glob("*.report.md")) + sorted(out.glob("*/*.report.md")) if out.exists() else []
    files += [env.control / "PROGRESS.md"] if (env.control / "PROGRESS.md").exists() else []
    for path in files:
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if needle in line.lower():
                hits.append(f"{path}:{number}: {redact(line.strip())}")
    print("\n".join(hits) or "no matches")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, help="repository root (default: current git toplevel)")
    sub = parser.add_subparsers(dest="action", required=True)
    rec = sub.add_parser("recover", help="print the bounded recovery packet")
    rec.add_argument("--json", action="store_true")
    rec.add_argument("--no-fetch", action="store_true", help="do not git fetch (packet marks authority unverified)")
    note = sub.add_parser("note", help="append a typed ledger entry")
    note.add_argument("kind", choices=[k for k in KINDS if k not in ("directive", "directive_retraction")])
    note.add_argument("text")
    note.add_argument("--status", choices=("accepted", "proposed"))
    note.add_argument("--pr", type=int)
    note.add_argument("--sha")
    note.add_argument("--branch")
    note.add_argument("--worktree")
    note.add_argument("--lane")
    note.add_argument("--spec")
    note.add_argument("--path", action="append", default=[], help="bind freshness to these repo paths (repeatable)")
    note.add_argument("--evidence", help="path of the evidence artifact")
    note.add_argument("--supersedes", action="append", default=[])
    note.add_argument("--conflicts", action="append", default=[])
    note.add_argument("--pid", type=int, help="claim holder pid (claim expires when it exits)")
    note.add_argument("--ttl-hours", type=float, default=CLAIM_TTL_HOURS)
    dire = sub.add_parser("directive", help="record a maintainer directive verbatim")
    dire.add_argument("text", nargs="?")
    dire.add_argument("--file", type=Path)
    dire.add_argument("--source", help="where the directive came from (e.g. Relay session id)")
    dire.add_argument("--supersedes", action="append", default=[])
    dire.add_argument("--answers", action="append", default=[],
                      help="id of an open question this directive answers; closes it (repeatable)")
    show = sub.add_parser("show", help="show one ledger entry with its current freshness")
    show.add_argument("id")
    lanes = sub.add_parser("lanes", help="list all worker lanes")
    lanes.add_argument("--json", action="store_true")
    search = sub.add_parser("search", help="search ledger, directives, lane reports and legacy PROGRESS")
    search.add_argument("text")
    args = parser.parse_args(argv)
    env = default_env(args.repo)
    try:
        if args.action == "recover":
            packet = build_packet(env, fetch=not args.no_fetch)
            print(json.dumps(packet, indent=1, ensure_ascii=False) if args.json else deliver(env, packet))
        elif args.action == "note":
            command_note(env, args)
        elif args.action == "directive":
            if bool(args.file) == bool(args.text):
                raise ValueError("give either TEXT or --file")
            content = args.file.read_text(encoding="utf-8") if args.file else args.text
            print(record_directive(env, content, source=args.source, supersedes=args.supersedes,
                                   answers=args.answers)["id"])
            ledger = read_ledger(env)
            texts = {item.get("id"): str(item.get("text") or "") for item in ledger}
            if remaining := open_question_ids(ledger):
                # A directive that answers an open question must close it (directive 3a25): say which stay open.
                print(f"{len(remaining)} question(s) still open; if this directive answers one, record a decision "
                      "with --supersedes <id>:", file=sys.stderr)
                for qid in remaining:
                    print(f"  {qid}: {' '.join(texts[qid].split())}", file=sys.stderr)
        elif args.action == "show":
            command_show(env, args)
        elif args.action == "lanes":
            rows = lane_state(env, env.processes() if env.processes else [])
            print(json.dumps(rows, indent=1) if args.json else "\n".join(
                f"{r['lane']:<16} {r['state']:<26} {r['last_write_at']} report {r['report_bytes']:>6} B {r['dir']}" for r in rows))
        elif args.action == "search":
            command_search(env, args)
    except ValueError as exc:
        print(f"devctx: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
