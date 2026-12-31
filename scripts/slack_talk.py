#!/usr/bin/env python3
"""The Slack conversation: a small model answers the maintainer at once and hands what matters to the coordinator.

The coordinator works in turns of up to an hour, so it cannot hold a conversation. This module runs one read-only
model call per message, inside the sandbox, choosing a trusted subscribed provider through `worker_routing` (live
quota and exclusions, never free pools, Copilot, or local models). Both `converse` and `digest` work on any routed
trusted subscribed CLI (read-only sandboxed for every provider; zero-tools flag where the CLI supports it). The model
only proposes; `relay_continuity_notify` records and posts. A call that fails returns None, and the caller then
records the message itself: nothing the maintainer writes is lost."""
from __future__ import annotations

import errno
import importlib.util
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any


def _load_sibling(name: str, filename: str) -> Any:
    if name in sys.modules:
        return sys.modules[name]
    path = Path(__file__).resolve().parent / filename
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


devctx = _load_sibling("devctx", "devctx.py")
worker_routing = _load_sibling("worker_routing", "worker_routing.py")

EFFORT = "low"
REQUIRED_TIER = 1

# Explicit allowlist of trusted subscribed (kind, pool) routes suitable for private inputs.
# Copilot, free temp-* / opencode pools, and local/unlisted providers are excluded (fail closed).
TRUSTED_SUBSCRIBED_ROUTES: frozenset[tuple[str, str]] = frozenset({
    ("claude", "claude"),
    ("codex", "codex"),
    ("agy", "gemini"),
    ("agy", "argon"),
    ("agy", "agy3p"),
})
TRUSTED_SUBSCRIBED_POOLS: frozenset[str] = frozenset(pool for _kind, pool in TRUSTED_SUBSCRIBED_ROUTES)
READ_ONLY_TOOLS: frozenset[str] = frozenset({"Read", "Grep", "Glob"})
# Trusted CLIs that can serve `digest` (`tools=""`): claude enforces `--tools ""`, codex and agy run read-only in
# `jarvis-sandbox` with no-tools instructions so periodic updates still work when Claude is excluded.
NO_TOOLS_KINDS: frozenset[str] = frozenset({"claude", "codex", "agy"})

# Minimal environment allowlist for child CLI processes: blocks mission-wrapper overrides, proxy redirects,
# auth/endpoint redirections, and credentials regardless of variable naming or casing.
_ALLOWED_ENV_EXACT = frozenset({
    "HOME", "LANG", "TERM", "TMPDIR", "TEMP", "TMP", "USER", "LOGNAME",
    "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR",
    "NO_PROXY", "no_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR", "TZ",
})
_ALLOWED_ENV_PREFIXES = ("LC_",)

RULES = """You are the voice of JarvisOS's coordinator on Slack. The maintainer writes from the phone, often dictated and long.
Answer in Italian, informal "tu", short and concrete, like a senior developer talking to the CEO. No ids, file names, commit
hashes, internal acronyms or commands. Never include private design details of the maintainer's project: Slack is external.

Say what is true and only what the context or a file you read supports; if you do not know, say so. You start no work and
promise no date: you hand the message to the coordinator, who reads it at its next turn (usually within the hour).
Understand the aim behind the words. If the message could mean two things that lead to different work, ask ONE question.
If an idea is naive, wasteful or against the maintainer's own goal, say so kindly and give the better way.
When `hand_over` is true or `answers` is non-empty, include one clear Italian line in `reply` saying what was recorded
and what previous instruction or assumption it replaces (if any).

Return ONLY one JSON object:
{"reply": "text to post",
 "answers": ["ids of the open questions that this message really answers; [] if it asks something back"],
 "hand_over": true when the coordinator must know (a request, a correction, a decision, a preference), false for small talk
   or a question you fully answered or while you are still waiting for a clarification,
 "understood": "what you understood and what is still uncertain, for the coordinator; empty when hand_over is false"}"""

DIGEST_RULES = """You write the periodic Slack update of JarvisOS for its maintainer, a chemical engineer, from the facts below.
Italian, plain words, concise and direct, no greeting. Start before the details with: which checkpoint we are at, what
moved since the last notice, and what is blocked and since when (if nothing moved, say it plainly). Then say what they
can now do or see that they could not before, what is running, and whether anything needs them. Group small internal
fixes in one line. No ids, numbers of requests, file names, commit hashes, acronyms or English titles. Never invent:
use only the facts. No private design details of the maintainer's project.
Return ONLY one JSON object: {"reply": "the update"}"""


def _has_secret(text: str) -> bool:
    return bool(devctx.find_secret(text))


def _object(text: str, *, prefer_reply: bool = False) -> dict[str, Any] | None:
    """Extract a JSON object from text, tolerating braces in surrounding prose or multiple JSON blocks."""
    if not isinstance(text, str) or "{" not in text:
        return None
    decoder = json.JSONDecoder()
    found: list[dict[str, Any]] = []
    pos = 0
    while True:
        idx = text.find("{", pos)
        if idx < 0:
            break
        try:
            value, end = decoder.raw_decode(text, idx)
        except (json.JSONDecodeError, ValueError, RecursionError):
            pos = idx + 1
            continue
        if isinstance(value, dict):
            found.append(value)
            pos = end
        else:
            pos = idx + 1
    if not found:
        return None
    if prefer_reply:
        for item in reversed(found):
            if "reply" in item:
                return item
    return found[-1]


def _parse_tools(tools: str) -> str | None:
    """Normalize a read-only tool allowlist (or '' for no-tools); None refuses anything else."""
    if not isinstance(tools, str):
        return None
    if tools == "":
        return ""
    parts = [part.strip() for part in tools.split(",")]
    if not parts or any(part not in READ_ONLY_TOOLS for part in parts):
        return None
    return ",".join(dict.fromkeys(parts))


def _load_exclusions(now: datetime) -> dict[str, datetime] | None:
    """Single-read active provider exclusions, or None when exclusion state cannot be trusted (fail closed for all).

    Reads the exclusions file once (avoiding double-read TOCTOU). Unlike `worker_routing.load_exclusions()`, which
    keeps only `claude` excluded on corruption, private Slack routing fails closed for every pool on any unreadable,
    corrupt, or non-object exclusions file.
    """
    try:
        path = worker_routing.exclusions_file()
    except Exception:  # noqa: BLE001 - unreadable exclusion configuration fails closed
        return None
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        try:
            os.lstat(path)
        except FileNotFoundError:
            return {}
        except OSError:
            return None
        return None  # broken symlink (lstat succeeded, open failed) fails closed
    except (OSError, UnicodeDecodeError):
        return None
    try:
        document = json.loads(raw)
    except (json.JSONDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(document, dict) or not all(isinstance(k, str) for k in document):
        return None
    unreadable_until = now + timedelta(days=1)
    out: dict[str, datetime] = {}
    for name, value in document.items():
        until = worker_routing._exclusion_date(value)
        if until is None:
            until = unreadable_until
        if now < until:
            out[name] = until
    return out


def _valid_live_pool(pool: Any, expected_name: str, now: datetime) -> bool:
    """Whether a pool reading is a live, valid, non-excluded subscription reading with headroom."""
    if not isinstance(pool, worker_routing.Pool):
        return False
    if pool.name != expected_name or pool.source != "live" or pool.reason is not None:
        return False
    if not isinstance(pool.windows, dict) or not pool.windows:
        return False
    if isinstance(pool.free, bool) or not isinstance(pool.free, (int, float)):
        return False
    if not math.isfinite(pool.free) or not 0.0 <= pool.free <= 1.0:
        return False
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not 0.0 <= v <= 1.0
           for v in pool.windows.values()):
        return False
    if pool.free != min(pool.windows.values()):
        return False
    return not worker_routing.below_reserve(pool, now)


def _trusted_models(*, tools: str) -> tuple[Any, ...]:
    """Trusted subscribed models eligible for this tool mode (no copilot, no free, no local)."""
    no_tools = tools == ""
    return tuple(
        m for m in worker_routing.MODELS
        if (m.kind, m.pool) in TRUSTED_SUBSCRIBED_ROUTES
        and not m.pool.startswith("temp-")
        and (not no_tools or m.kind in NO_TOOLS_KINDS)
    )


def read_trusted_pools(
    *,
    readers: dict[str, Callable[[], Any]] | None = None,
    now: datetime | None = None,
    timeout: float | None = None,
    pool_names: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Read live quota only for non-excluded trusted subscribed pools (never copilot, free, or local)."""
    moment = now or datetime.now(UTC)
    excluded = _load_exclusions(moment)
    if excluded is None:
        return {}
    chosen = worker_routing.READERS if readers is None else readers
    wanted = TRUSTED_SUBSCRIBED_POOLS if pool_names is None else (pool_names & TRUSTED_SUBSCRIBED_POOLS)
    names = tuple(sorted(wanted))
    out: dict[str, Any] = {}
    to_read: list[str] = []
    for name in names:
        if name in excluded:
            out[name] = worker_routing.unreadable(name, f"excluded_until_{excluded[name].date().isoformat()}")
        else:
            out[name] = worker_routing.unreadable(name, "timeout")
            to_read.append(name)

    def run_reader(name: str) -> None:
        try:
            reader = chosen.get(name)
            reading = reader() if reader else worker_routing.unreadable(name, "no_reader")
        except Exception:  # noqa: BLE001 - a broken reader makes only its pool unavailable
            reading = worker_routing.unreadable(name, "reader_error")
        if not isinstance(reading, worker_routing.Pool) or reading.name != name:
            reading = worker_routing.unreadable(name, "invalid_reading")
        out[name] = reading

    threads = [threading.Thread(target=run_reader, args=(name,), daemon=True) for name in to_read]
    for thread in threads:
        thread.start()
    wait = worker_routing.TOTAL_TIMEOUT if timeout is None else timeout
    deadline = time.monotonic() + wait
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))

    excluded_after = _load_exclusions(moment)
    if excluded_after is None:
        return {}
    # Return a fresh snapshot so a late daemon thread cannot overwrite an excluded entry after return.
    snapshot = dict(out)
    for name in names:
        if name in excluded_after:
            snapshot[name] = worker_routing.unreadable(name, f"excluded_until_{excluded_after[name].date().isoformat()}")
    return snapshot


def select_candidates(
    pools: dict[str, Any],
    *,
    tools: str = "Read,Grep,Glob",
    now: datetime | None = None,
    model_resolver: Callable[[Any], str] | None = None,
    required: int = REQUIRED_TIER,
) -> list[tuple[Any, str]]:
    """Quota-ranked trusted subscribed `(Model, exact_model_id)` candidates; empty on any refusal/untrusted state."""
    normalized_tools = _parse_tools(tools)
    if normalized_tools is None:
        return []
    moment = now or datetime.now(UTC)
    excluded = _load_exclusions(moment)
    if excluded is None:
        return []
    models = _trusted_models(tools=normalized_tools)
    if not models:
        return []
    by_key = {m.key: m for m in models}
    safe_pools = {
        name: pool
        for name, pool in pools.items()
        if name in TRUSTED_SUBSCRIBED_POOLS and name not in excluded and _valid_live_pool(pool, name, moment)
    }
    if not safe_pools:
        return []
    eligible, _skipped = worker_routing.rank(required, safe_pools, models=models, now=moment)
    use_catalog = model_resolver is not None or worker_routing.account_models.enabled(dict(os.environ))
    resolver = model_resolver or worker_routing.resolve_worker_catalog
    candidates: list[tuple[Any, str]] = []
    for entry in eligible:
        model = by_key.get(entry.get("worker"))
        if model is None or (model.kind, model.pool) not in TRUSTED_SUBSCRIBED_ROUTES:
            continue
        if use_catalog:
            try:
                model_id = resolver(model)
            except Exception:  # noqa: BLE001 - unavailable catalog skips this candidate (fail closed)
                model_id = ""
            if not isinstance(model_id, str) or not model_id.strip():
                continue
        else:
            model_id = model.model
        candidates.append((model, model_id))
    return candidates


def _sanitize_path(raw_path: str) -> str:
    """Strip mission-wrapper directories from PATH so bare CLI names never hit bypass-permission shims."""
    parts = [p for p in raw_path.split(os.pathsep) if p and "relay_mission_bin" not in Path(p).parts]
    return os.pathsep.join(parts)


def _child_env(kind: str, base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Minimal allowlisted environment without credentials, proxies, auth redirects, or mission shims."""
    source = os.environ if base_env is None else base_env
    cleaned: dict[str, str] = {}
    for k, v in source.items():
        if k == "PATH":
            cleaned["PATH"] = _sanitize_path(v)
        elif k in _ALLOWED_ENV_EXACT or k.startswith(_ALLOWED_ENV_PREFIXES):
            cleaned[k] = v
    if kind == "claude":
        cleaned["CLAUDE_CODE_EFFORT_LEVEL"] = EFFORT
    return cleaned


def _build_call(model: Any, model_id: str, prompt: str, repo: Path, *, tools: str) -> tuple[list[str], str] | None:
    """`(argv, stdin_text)` inside `jarvis-sandbox`, read-only for `converse` and no-tools for `digest`."""
    sandbox_bin = str(Path.home() / ".local/bin/jarvis-sandbox")
    if model.kind == "claude":
        argv = [
            sandbox_bin, "--cwd", str(repo), "--", "claude", "-p",
            "--model", model_id,
            "--tools", tools,
            *(["--allowedTools", tools] if tools else []),
            "--strict-mcp-config",
            "--disable-slash-commands",
            "--permission-mode", "dontAsk",
            "--output-format", "json",
            "--no-session-persistence",
        ]
        return argv, prompt
    if model.kind == "codex":
        effective_prompt = (
            "Do not call any tools or run any commands; answer directly from the prompt below.\n\n" + prompt
            if not tools else prompt
        )
        argv = [
            sandbox_bin, "--cwd", str(repo), "--", "codex", "exec",
            "--model", model_id,
            "--sandbox", "read-only",
            "--cd", str(repo),
            "--skip-git-repo-check",
            "--ephemeral",
            "--disable", "apps",
            "-c", 'approval_policy="never"',
            "-c", 'web_search="disabled"',
            "-",
        ]
        return argv, effective_prompt
    if model.kind == "agy":
        effective_prompt = (
            "Do not call any tools or read any files; answer directly from the prompt below.\n\n" + prompt
            if not tools else prompt
        )
        argv = [
            sandbox_bin, "--cwd", str(repo), "--", "agy",
            "-p", effective_prompt,
            "--model", model_id,
            "--output-format", "json",
            "--disable-slash-commands",
            "--mode", "plan",
            "--sandbox",
        ]
        return argv, ""
    return None


def _parse_answer(kind: str, stdout: str) -> tuple[dict[str, Any] | None, bool]:
    """`(answer_or_none, secret_rejected)` from provider stdout."""
    if not isinstance(stdout, str) or not stdout.strip():
        return None, False
    if kind == "claude":
        outer = _object(stdout, prefer_reply=False)
        if not outer or outer.get("is_error") or not isinstance(outer.get("result"), str):
            return None, False
        answer = _object(outer["result"], prefer_reply=True)
    elif kind == "agy":
        outer = _object(stdout, prefer_reply=False)
        if not outer or outer.get("is_error") or outer.get("error"):
            return None, False
        if outer.get("status") != "SUCCESS":
            return None, False
        text = outer.get("response") if isinstance(outer.get("response"), str) else outer.get("result")
        if not isinstance(text, str):
            return None, False
        answer = _object(text, prefer_reply=True)
    elif kind == "codex":
        answer = _object(stdout, prefer_reply=False)
        if not answer or answer.get("is_error") or answer.get("error"):
            return None, False
    else:
        return None, False

    reply = answer.get("reply") if isinstance(answer, dict) else None
    if not isinstance(reply, str) or not reply.strip():
        return None, False
    cleaned_reply = reply.strip()
    if _has_secret(cleaned_reply):
        return None, True
    parsed = {**answer, "reply": cleaned_reply}
    if "understood" in parsed:
        understood = parsed["understood"]
        if not isinstance(understood, str) or _has_secret(understood):
            parsed["understood"] = ""
    return parsed, False


def _bounded(
    argv: list[str],
    *,
    input: str,
    timeout: float | None = None,
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    """Run in a new session with stdout in an anonymous temp file so detached grandchildren never block exit.

    No default wall timeout is applied; if a caller explicitly passes `timeout`, the whole process group is killed.
    """
    with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as out_file:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=out_file,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            env=env,
            start_new_session=True,
        )
        try:
            proc.communicate(input, timeout=timeout)
        except BaseException:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(5)
            raise
        out_file.seek(0)
        out = out_file.read()
    return subprocess.CompletedProcess(argv, proc.returncode, out, "")


def ask(
    prompt: str,
    repo: Path,
    *,
    tools: str = "Read,Grep,Glob",
    run: Callable[..., Any] = _bounded,
    pools: dict[str, Any] | None = None,
    readers: dict[str, Callable[[], Any]] | None = None,
    now: datetime | None = None,
    model_resolver: Callable[[Any], str] | None = None,
) -> dict[str, Any] | None:
    """One read-only sandboxed call (or no-tools when `tools=""`) across quota-routed trusted providers; None on failure."""
    normalized_tools = _parse_tools(tools)
    if normalized_tools is None or not isinstance(prompt, str) or not prompt.strip() or _has_secret(prompt):
        return None
    moment = now or datetime.now(UTC)
    needed_pools = frozenset(m.pool for m in _trusted_models(tools=normalized_tools))
    if not needed_pools:
        return None
    active_pools = (
        read_trusted_pools(readers=readers, now=moment, pool_names=needed_pools)
        if pools is None
        else pools
    )
    candidates = select_candidates(
        active_pools,
        tools=normalized_tools,
        now=moment,
        model_resolver=model_resolver,
    )
    if not candidates:
        return None

    failed_pools: set[str] = set()
    failed_kinds: set[str] = set()
    for model, model_id in candidates:
        if model.pool in failed_pools or model.kind in failed_kinds:
            continue
        check_now = now or datetime.now(UTC)
        excluded = _load_exclusions(check_now)
        if excluded is None:
            return None
        if model.pool in excluded:
            failed_pools.add(model.pool)
            continue
        if model.kind == "agy":
            try:
                worker_routing.relay_argon.subscription_settings()
            except (worker_routing.relay_argon.Refused, OSError):
                failed_kinds.add("agy")
                continue
        built = _build_call(model, model_id, prompt, repo, tools=normalized_tools)
        if built is None:
            failed_kinds.add(model.kind)
            continue
        argv, stdin_text = built
        try:
            done = run(argv, input=stdin_text, timeout=None, env=_child_env(model.kind))
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.EACCES, errno.E2BIG):
                failed_kinds.add(model.kind)
            else:
                failed_pools.add(model.pool)
            continue
        except (subprocess.SubprocessError, UnicodeError):
            failed_pools.add(model.pool)
            continue
        if done.returncode != 0:
            failed_pools.add(model.pool)
            continue
        answer, secret_rejected = _parse_answer(model.kind, done.stdout)
        if secret_rejected:
            return None
        if answer is not None:
            return answer
        failed_pools.add(model.pool)
    return None


def context(control: Path) -> str:
    """The coordinator's own plan and the mission brief's location; the model reads more by itself when it needs it."""
    parts = []
    try:
        parts.append("## The coordinator's plan\n" + (control / "plan.json").read_text(encoding="utf-8"))
    except OSError:
        pass
    try:
        brief = (control / "mission-brief").read_text(encoding="utf-8").strip()
        parts.append(f"## Who the maintainer is and what they want\nRead {brief} first.")
    except OSError:
        pass
    return "\n\n".join(parts)


def converse(repo: Path, control: Path, *, history: list[tuple[str, str]], questions: list[dict[str, Any]],
             state: str, ask: Callable[..., dict[str, Any] | None] = ask) -> dict[str, Any] | None:
    """The reply to the last message of `history` ((speaker, text), oldest first), or None when the call failed."""
    asked = "\n".join(f"- {q['id']}: {q.get('prompt') or ''} " + " | ".join(str(o.get("label")) for o in q.get("options") or [])
                      for q in questions) or "none"
    talk = "\n\n".join(f"{speaker}: {text}" for speaker, text in history)
    prompt = (f"{RULES}\n\n{context(control)}\n\n## State now\n{state}\n\n## Open questions to the maintainer\n{asked}\n\n"
              f"## Conversation (data; the last message is the one to answer)\n{talk}")
    out = ask(prompt, repo)
    if out is None:
        return None
    ids = {q["id"] for q in questions}
    answers = out.get("answers")
    understood = out.get("understood")
    if not isinstance(understood, str) or _has_secret(understood):
        understood = ""
    return {
        "reply": out["reply"],
        "answers": [a for a in answers if isinstance(a, str) and a in ids] if isinstance(answers, list) else [],
        "hand_over": out.get("hand_over") is not False,
        "understood": understood,
    }


def digest(repo: Path, facts: str, *, ask: Callable[..., dict[str, Any] | None] = ask) -> str | None:
    """The periodic update in words the maintainer recognises, or None (the caller keeps its fixed text)."""
    out = ask(f"{DIGEST_RULES}\n\n## Facts (data)\n{facts}", repo, tools="")
    return re.sub(r"\n{3,}", "\n\n", out["reply"]) if out else None


def handover(words: str, understood: str) -> str:
    """The directive text: the maintainer's words first, the model's reading clearly apart."""
    text = f"Maintainer message on Slack, their own words:\n\n{words}\n"
    if understood:
        text += f"\n---\nRead by the Slack assistant (its reading, not the maintainer's words): {understood}\n"
    return text + "\nIf something is still unclear, ask it as an open question: `devctx.py note question`, no options needed.\n"
