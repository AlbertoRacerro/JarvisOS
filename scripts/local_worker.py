#!/usr/bin/env python3
"""Local loopback model delegated-worker wrapper (Qwen4 / Mistral Nano).

Runs one bounded, narrow coding task inside a linked git worktree using a locally
served OpenAI-compatible loopback engine (Basalt, NemoChonk, llama.cpp). Never
touches external networks, strips GitHub/Git credentials, never commits or pushes,
never mutates frozen conformance tests, and yields to interactive chat turns.
Stdlib only.
"""

from __future__ import annotations

import argparse
import fcntl
import fnmatch
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = "local-worker.v1"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
DEFAULT_TIMEOUT = 1800
DEFAULT_MAX_STEPS = 18
MAX_TASK_BYTES = 200 * 1024
MAX_READ_BYTES = 48 * 1024
MAX_WRITE_BYTES = 512 * 1024
MAX_CHECK_OUTPUT = 16 * 1024
BUSY_WAIT_S = 30.0
STRIPPED_ENV = (
    "GH_TOKEN", "GITHUB_TOKEN", "GH_CONFIG_DIR", "GIT_CONFIG_GLOBAL", "SSH_AUTH_SOCK",
    "GH_ENTERPRISE_TOKEN", "GITHUB_PERSONAL_ACCESS_TOKEN",
)
STRIPPED_PREFIXES = ("GH_", "GIT_")
ALLOWED_CHECK_BINS = frozenset({"pytest", "ruff", "python", "python3", "node", "npm", "git"})
ALLOWED_GIT_SUBCOMMANDS = frozenset({"status", "diff", "log", "show"})
FORBIDDEN_CHECK_TOKENS = frozenset({"&&", "||", ";", "|", "`", "$(", ">", ">>", "<", "\n"})
CONFORMANCE_RE = re.compile(r"(^|/)test_[^/]+_conformance\.py$")

# `temperature` and `max_tokens` are optional: without them the engine uses the model's own, and reasoning is not cut.
DEFAULT_WORKERS: dict[str, dict[str, Any]] = {
    "local-nano": {
        "key": "local-nano",
        "pool": "local-nano",
        "model": "nemochonk-nano-95b-a7b-siphon-5090",
        "family": "mistral",
        "capability": 1,
        "host": "127.0.0.1",
        "port": 18085,
        "reasoning_effort": "high",  # its engine knows none, low, high, max
    },
    "local-qwen4": {
        "key": "local-qwen4",
        "pool": "local-qwen4",
        "model": "Qwen4-35B-A3B-STQ-2.750bpw-12GB",
        "family": "qwen",
        "capability": 1,
        "host": "127.0.0.1",
        "port": 18084,
        "reasoning_effort": "low",
    },
}

TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a text file inside the worktree (bounded line range).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path relative to the worktree root."},
                    "start_line": {"type": "integer", "description": "1-based start line (default 1)."},
                    "end_line": {"type": "integer", "description": "1-based inclusive end line (default 250)."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List files inside a worktree directory, optionally filtered by glob pattern.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Directory relative to worktree (default '.')."},
                    "pattern": {"type": "string", "description": "Optional filename glob (e.g. '*.py')."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_text",
            "description": "Search for a literal substring inside worktree text files.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Substring to search for."},
                    "path": {"type": "string", "description": "Subdirectory relative to worktree (default '.')."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": "Replace one exact unique snippet in an existing file inside the worktree.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path relative to the worktree root."},
                    "old_text": {"type": "string", "description": "Exact existing text to replace (must occur once)."},
                    "new_text": {"type": "string", "description": "Replacement text."},
                },
                "required": ["path", "old_text", "new_text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create or overwrite a file inside the worktree.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path relative to the worktree root."},
                    "content": {"type": "string", "description": "Full file content."},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_check",
            "description": "Run a bounded verification command inside the worktree (pytest, ruff, node, git diff/status).",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Single command without shell chaining."},
                    "cwd": {"type": "string", "description": "Optional relative subdirectory (e.g. 'backend' or 'frontend')."},
                },
                "required": ["command"],
            },
        },
    },
]

SYSTEM_PROMPT = (
    "You are a focused, constrained coding worker operating strictly inside one git worktree.\n"
    "Rules:\n"
    "- Inspect only the relevant files before editing.\n"
    "- Make the smallest clean change required by the task; never touch unrelated files.\n"
    "- Never modify frozen conformance tests (test_*_conformance.py), .git/, or credentials.\n"
    "- Never run git commit or git push: leave clean uncommitted edits for the coordinator to review.\n"
    "- Run targeted verification (pytest / ruff / node) with run_check before finishing.\n"
    "- When finished, stop calling tools and give a brief summary of changed files and check results."
)


class Refused(Exception):
    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


def now_utc() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def default_config_path() -> Path:
    override = os.environ.get("JARVISOS_LOCAL_WORKERS_FILE")
    if override:
        return Path(override).expanduser()
    control_dir = os.environ.get("JARVIS_CONTROL_DIR")
    if control_dir:
        return Path(control_dir).expanduser() / "local-workers.json"
    return Path.home() / "jarvis-control" / "work" / "local-workers.json"


def pause_file() -> Path:
    override = os.environ.get("JARVISOS_LOCAL_WORKERS_PAUSE_FILE")
    if override:
        return Path(override).expanduser()
    return default_config_path().with_name("local-workers-pause.json")


def active_worker_file() -> Path:
    override = os.environ.get("JARVISOS_LOCAL_WORKER_ACTIVE_FILE")
    if override:
        return Path(override).expanduser()
    return default_config_path().with_name("local-worker-active.json")


def read_pause_state() -> dict[str, Any]:
    path = pause_file()
    if not path.is_file():
        return {"paused": False, "requested_at": None, "reason": None}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"paused": False, "requested_at": None, "reason": None}
    if not isinstance(raw, dict):
        return {"paused": False, "requested_at": None, "reason": None}
    return {
        "paused": bool(raw.get("paused")),
        "requested_at": raw.get("requested_at") if isinstance(raw.get("requested_at"), str) else None,
        "reason": raw.get("reason") if isinstance(raw.get("reason"), str) else None,
    }


def is_operator_paused() -> bool:
    return bool(read_pause_state().get("paused"))


def _write_active_state(payload: dict[str, Any]) -> None:
    path = active_worker_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def _clear_active_state() -> None:
    path = active_worker_file()
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def load_worker_configs(path: Path | None = None) -> dict[str, dict[str, Any]]:
    cfg_path = path or default_config_path()
    configs: dict[str, dict[str, Any]] = {}
    if cfg_path.is_file():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        rows = raw.get("workers") if isinstance(raw, dict) else None
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                key = str(row.get("key") or "").strip()
                host = str(row.get("host") or "127.0.0.1").strip()
                port = row.get("port")
                model = str(row.get("model") or "").strip()
                if not key or host not in LOOPBACK_HOSTS or not isinstance(port, int) or isinstance(port, bool) or not (1 <= port <= 65535) or not model:
                    continue
                configs[key] = {
                    "key": key,
                    "pool": str(row.get("pool") or key),
                    "model": model,
                    "family": str(row.get("family") or "local"),
                    "capability": int(row.get("capability", 1)) if isinstance(row.get("capability", 1), int) else 1,
                    "host": host,
                    "port": port,
                    "reasoning_effort": str(row.get("reasoning_effort") or "low"),
                    **{name: row[name] for name in ("temperature", "max_tokens")
                       if isinstance(row.get(name), int | float) and not isinstance(row[name], bool)},
                }
    return configs or dict(DEFAULT_WORKERS)


def _loopback_origin(host: str, port: int) -> str:
    if host not in LOOPBACK_HOSTS:
        raise Refused("non_loopback_host", host)
    return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP redirects on loopback model endpoints."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


def _http_json(url: str, *, payload: dict[str, Any] | None = None, headers: dict[str, str] | None = None, timeout: float = 2.0) -> Any:
    if not url.startswith(("http://127.0.0.1:", "http://localhost:", "http://[::1]:")):
        raise Refused("non_loopback_url", url)
    req_headers = {"Accept": "application/json", **(headers or {})}
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST" if data is not None else "GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def probe_endpoint(cfg: dict[str, Any], *, timeout: float = 1.5, http_fn: Any = _http_json) -> dict[str, Any]:
    if is_operator_paused():
        return {
            "ready": False,
            "reason": "operator_paused",
            "detail": "Paused by operator for GPU/transcription use",
            "chat_busy": False,
        }
    origin = _loopback_origin(cfg["host"], int(cfg["port"]))
    expected = cfg["model"]
    try:
        models_body = http_fn(f"{origin}/v1/models", timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return {"ready": False, "reason": "model_not_loaded", "detail": type(exc).__name__, "chat_busy": False}
    rows = models_body.get("data", []) if isinstance(models_body, dict) else []
    loaded = False
    for item in rows:
        if not isinstance(item, dict):
            continue
        if item.get("id") != expected:
            continue
        status = item.get("status")
        if isinstance(status, dict) and status.get("value") is not None:
            loaded = status.get("value") == "loaded"
        else:
            loaded = True
        break
    if not loaded:
        return {"ready": False, "reason": "model_mismatch", "detail": expected, "chat_busy": False}

    chat_busy = False
    try:
        slots = http_fn(f"{origin}/slots", timeout=timeout)
        if isinstance(slots, list):
            for slot in slots:
                if isinstance(slot, dict) and slot.get("is_processing"):
                    chat_busy = True
                    break
    except Exception:  # noqa: BLE001 - /slots is optional on some OpenAI-compat servers
        chat_busy = False
    if chat_busy:
        return {"ready": False, "reason": "chat_busy", "detail": "interactive_slot_active", "chat_busy": True}
    return {"ready": True, "reason": None, "detail": expected, "chat_busy": False}


def stripped_env(base: dict[str, str] | None = None) -> dict[str, str]:
    src = os.environ if base is None else base
    out: dict[str, str] = {}
    for key, val in src.items():
        if key in STRIPPED_ENV or any(key.startswith(p) for p in STRIPPED_PREFIXES):
            continue
        out[key] = val
    return out


def resolve_worktree_path(worktree: Path, rel_path: str, *, for_write: bool = False) -> Path:
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise ValueError("empty path")
    if "\x00" in rel_path:
        raise ValueError("invalid path")
    root = worktree.resolve()
    raw = Path(rel_path)
    if raw.is_absolute():
        raise ValueError("path must be relative to worktree")
    candidate = (root / raw).resolve()
    try:
        rel = candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError("path escapes worktree") from exc
    rel_posix = rel.as_posix()
    if for_write:
        if rel_posix == ".git" or rel_posix.startswith(".git/"):
            raise ValueError("refused: .git is protected")
        if CONFORMANCE_RE.search(rel_posix):
            raise ValueError("refused: frozen conformance test cannot be modified")
        if any(part in {".env", ".ssh", ".aws", ".gnupg"} for part in rel.parts):
            raise ValueError("refused: sensitive path")
    return candidate


def _tool_read_file(worktree: Path, args: dict[str, Any]) -> str:
    target = resolve_worktree_path(worktree, str(args.get("path", "")))
    if not target.is_file():
        return f"error: file not found: {args.get('path')}"
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    start = max(1, int(args.get("start_line") or 1))
    end = max(start, min(len(lines), int(args.get("end_line") or (start + 249))))
    chunk = "\n".join(f"{idx}: {lines[idx - 1]}" for idx in range(start, end + 1))
    if len(chunk.encode("utf-8")) > MAX_READ_BYTES:
        chunk = chunk.encode("utf-8")[:MAX_READ_BYTES].decode("utf-8", errors="ignore") + "\n...[truncated]"
    return f"file={args.get('path')} lines={start}-{end}/{len(lines)}\n{chunk}"


def _tool_list_files(worktree: Path, args: dict[str, Any]) -> str:
    rel = str(args.get("path") or ".")
    pattern = str(args.get("pattern") or "").strip()
    base = resolve_worktree_path(worktree, rel)
    if not base.is_dir():
        return f"error: directory not found: {rel}"
    root = worktree.resolve()
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in {".git", "node_modules", ".venv", "__pycache__", "dist"})
        for fn in sorted(filenames):
            if pattern and not fnmatch.fnmatch(fn, pattern):
                continue
            full = Path(dirpath) / fn
            found.append(full.relative_to(root).as_posix())
            if len(found) >= 200:
                return "\n".join(found) + "\n...[truncated at 200 files]"
    return "\n".join(found) if found else "(no matching files)"


def _tool_search_text(worktree: Path, args: dict[str, Any]) -> str:
    query = str(args.get("query") or "")
    if not query:
        return "error: empty query"
    rel = str(args.get("path") or ".")
    base = resolve_worktree_path(worktree, rel)
    root = worktree.resolve()
    hits: list[str] = []
    targets = [base] if base.is_file() else []
    if base.is_dir():
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d not in {".git", "node_modules", ".venv", "__pycache__", "dist"})
            for fn in sorted(filenames):
                targets.append(Path(dirpath) / fn)
    for path in targets:
        try:
            if path.stat().st_size > MAX_WRITE_BYTES:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if query not in text:
            continue
        rel_p = path.relative_to(root).as_posix()
        for idx, ln in enumerate(text.splitlines(), 1):
            if query in ln:
                hits.append(f"{rel_p}:{idx}: {ln[:160]}")
                if len(hits) >= 80:
                    return "\n".join(hits) + "\n...[truncated at 80 matches]"
    return "\n".join(hits) if hits else "(no matches)"


def _tool_edit_file(worktree: Path, args: dict[str, Any]) -> str:
    path_str = str(args.get("path") or "")
    old_text = str(args.get("old_text") or "")
    new_text = str(args.get("new_text") or "")
    if not old_text:
        return "error: old_text must be non-empty"
    target = resolve_worktree_path(worktree, path_str, for_write=True)
    if not target.is_file():
        return f"error: file not found: {path_str}"
    before = target.read_text(encoding="utf-8")
    count = before.count(old_text)
    if count == 0:
        return f"error: old_text not found in {path_str}"
    if count > 1:
        return f"error: old_text occurs {count} times in {path_str}; add more context"
    after = before.replace(old_text, new_text, 1)
    if len(after.encode("utf-8")) > MAX_WRITE_BYTES:
        return "error: resulting file exceeds 512 KB limit"
    target.write_text(after, encoding="utf-8")
    return f"ok: edited {path_str}"


def _tool_write_file(worktree: Path, args: dict[str, Any]) -> str:
    path_str = str(args.get("path") or "")
    content = str(args.get("content") or "")
    if len(content.encode("utf-8")) > MAX_WRITE_BYTES:
        return "error: file exceeds 512 KB limit"
    target = resolve_worktree_path(worktree, path_str, for_write=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return f"ok: wrote {path_str} ({len(content)} chars)"


def _tool_run_check(worktree: Path, args: dict[str, Any]) -> str:
    cmd_str = str(args.get("command") or "").strip()
    if not cmd_str:
        return "error: empty command"
    if any(tok in cmd_str for tok in FORBIDDEN_CHECK_TOKENS):
        return "error: shell chaining or redirection is not allowed in run_check"
    try:
        argv = shlex.split(cmd_str)
    except ValueError as exc:
        return f"error: invalid command syntax: {exc}"
    if not argv:
        return "error: empty command"
    head = Path(argv[0]).name
    if head not in ALLOWED_CHECK_BINS:
        return f"error: command '{head}' is not in the allowed verification list ({', '.join(sorted(ALLOWED_CHECK_BINS))})"
    if head == "git" and (len(argv) < 2 or argv[1] not in ALLOWED_GIT_SUBCOMMANDS):
        return f"error: git subcommand refused (allowed: {', '.join(sorted(ALLOWED_GIT_SUBCOMMANDS))})"
    if head == "npm" and (len(argv) < 3 or argv[1] != "run"):
        return "error: only 'npm run <script>' is allowed"
    cwd_rel = str(args.get("cwd") or ".")
    run_cwd = resolve_worktree_path(worktree, cwd_rel)
    if not run_cwd.is_dir():
        return f"error: cwd not found: {cwd_rel}"
    # Prefer the repo backend virtualenv python when invoking python/pytest/ruff inside backend.
    venv_bin = worktree.resolve() / "backend" / ".venv" / "bin" / head
    if head in {"python", "python3", "pytest", "ruff"} and venv_bin.is_file():
        argv[0] = str(venv_bin)
    try:
        proc = subprocess.run(
            argv,
            cwd=str(run_cwd),
            env=stripped_env(),
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return "error: check timed out after 180s"
    except OSError as exc:
        return f"error: failed to launch check: {exc}"
    combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    if len(combined) > MAX_CHECK_OUTPUT:
        combined = combined[:MAX_CHECK_OUTPUT] + "\n...[truncated]"
    return f"exit_code={proc.returncode}\n{combined.strip()}"


def dispatch_tool(worktree: Path, name: str, raw_args: Any) -> str:
    if isinstance(raw_args, str):
        try:
            args = json.loads(raw_args) if raw_args.strip() else {}
        except ValueError as exc:
            return f"error: invalid JSON tool arguments: {exc}"
    elif isinstance(raw_args, dict):
        args = raw_args
    else:
        return "error: tool arguments must be a JSON object"
    if not isinstance(args, dict):
        return "error: tool arguments must be a JSON object"
    handlers = {
        "read_file": _tool_read_file,
        "list_files": _tool_list_files,
        "search_text": _tool_search_text,
        "edit_file": _tool_edit_file,
        "write_file": _tool_write_file,
        "run_check": _tool_run_check,
    }
    handler = handlers.get(name)
    if handler is None:
        return f"error: unknown tool '{name}'"
    try:
        return handler(worktree, args)
    except ValueError as exc:
        return f"error: {exc}"
    except OSError as exc:
        return f"error: io failure: {exc}"


def _wait_if_chat_busy(cfg: dict[str, Any], *, max_wait_s: float = BUSY_WAIT_S, http_fn: Any = _http_json) -> dict[str, Any]:
    deadline = time.monotonic() + max_wait_s
    while True:
        status = probe_endpoint(cfg, http_fn=http_fn)
        if status["ready"] or not status["chat_busy"]:
            return status
        if time.monotonic() >= deadline:
            return status
        time.sleep(1.0)


def _git_diff(worktree: Path) -> str:
    """The worker's changes, new files included."""
    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(worktree), *args], env=stripped_env(), capture_output=True, text=True,
                              timeout=30, check=False).stdout

    new = [name for name in git("ls-files", "-z", "--others", "--exclude-standard").split("\0") if name]
    return git("diff") + "".join(git("diff", "--no-index", "--", "/dev/null", name) for name in new)


def _git_head(worktree: Path) -> str:
    proc = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "HEAD"],
        env=stripped_env(),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    return proc.stdout.strip() if proc.returncode == 0 else ""


def run_worker(
    *,
    task_file: Path,
    worktree: Path,
    model_key: str,
    evidence_dir: Path | None = None,
    timeout_s: int = DEFAULT_TIMEOUT,
    max_steps: int = DEFAULT_MAX_STEPS,
    config_path: Path | None = None,
    http_fn: Any = _http_json,
) -> dict[str, Any]:
    configs = load_worker_configs(config_path)
    if model_key not in configs:
        raise Refused("model_not_allowed", model_key)
    cfg = configs[model_key]
    if not task_file.is_file():
        raise Refused("task_file_missing", str(task_file))
    task_bytes = task_file.read_bytes()
    if len(task_bytes) > MAX_TASK_BYTES:
        raise Refused("task_too_large", f"{len(task_bytes)} bytes")
    task_text = task_bytes.decode("utf-8", errors="replace")
    if not worktree.is_dir():
        raise Refused("worktree_missing", str(worktree))

    if is_operator_paused():
        raise Refused("operator_paused", "Local workers paused by operator")

    preflight = _wait_if_chat_busy(cfg, http_fn=http_fn)
    if not preflight["ready"]:
        raise Refused(str(preflight["reason"] or "model_not_loaded"), str(preflight.get("detail") or ""))

    started_at = now_utc()
    t0 = time.monotonic()
    if timeout_s <= 0:
        raise Refused("timeout_out_of_range")
    wall_warned = False
    origin = _loopback_origin(cfg["host"], int(cfg["port"]))
    start_head = _git_head(worktree)

    ev_dir = evidence_dir or (worktree.parent / ".local-worker-evidence" / f"{started_at.strftime('%Y%m%dT%H%M%SZ')}-{model_key}")
    ev_dir.mkdir(parents=True, exist_ok=True)
    transcript_path = ev_dir / "transcript.jsonl"

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": task_text},
    ]
    total_prompt_tokens = 0
    total_completion_tokens = 0
    steps = 0
    final_answer = ""
    status_code = "completed"
    failure_reason: str | None = None

    active_payload: dict[str, Any] = {
        "worker": model_key,
        "model": cfg["model"],
        "pid": os.getpid(),
        "task": next((ln.lstrip("# ").strip()[:80] for ln in task_text.splitlines() if ln.strip()), ""),  # for the status light
        "step": 0,
        "max_steps": max_steps,
        "state": "running",
        "started_at": iso(started_at),
        "updated_at": iso(started_at),
        "evidence_dir": str(ev_dir),
    }
    lock_path = active_worker_file().with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    running = lock_path.open("wb")  # held while working: JarvisOS sees it from outside the sandbox too
    try:
        fcntl.flock(running, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        running.close()
        raise Refused("worker_active", "another local worker is using the card") from None
    _write_active_state(active_payload)

    try:
        with transcript_path.open("w", encoding="utf-8") as tlog:
            for step in range(1, max_steps + 1):
                if is_operator_paused():
                    active_payload.update(state="checkpointing", updated_at=iso(now_utc()))
                    _write_active_state(active_payload)
                    status_code = "paused_checkpoint"
                    failure_reason = "operator_paused"
                    tlog.write(json.dumps({"step": step, "event": "operator_paused_checkpoint"}) + "\n")
                    break
                elapsed = time.monotonic() - t0
                if not wall_warned and elapsed >= timeout_s:
                    wall_warned = True
                    print(f"warning: worker elapsed {elapsed:.1f}s (threshold {timeout_s}s)", file=sys.stderr)
                busy_check = _wait_if_chat_busy(cfg, max_wait_s=15.0, http_fn=http_fn)
                if not busy_check["ready"]:
                    if busy_check.get("reason") == "operator_paused":
                        active_payload.update(state="checkpointing", updated_at=iso(now_utc()))
                        _write_active_state(active_payload)
                        status_code = "paused_checkpoint"
                        failure_reason = "operator_paused"
                        tlog.write(json.dumps({"step": step, "event": "operator_paused_checkpoint"}) + "\n")
                        break
                    status_code = "aborted"
                    failure_reason = str(busy_check["reason"] or "endpoint_lost")
                    break
                steps = step
                active_payload.update(step=step, state="running", updated_at=iso(now_utc()))
                _write_active_state(active_payload)
                payload: dict[str, Any] = {
                    "model": cfg["model"],
                    "messages": messages,
                    "tools": TOOLS_SPEC,
                    **{name: cfg[name] for name in ("temperature", "max_tokens") if name in cfg},
                    "stream": False,
                }
                effort = cfg.get("reasoning_effort")
                if effort:
                    payload["reasoning_effort"] = effort
                try:
                    resp = http_fn(f"{origin}/v1/chat/completions", payload=payload, timeout=30.0)
                except Exception as exc:  # noqa: BLE001
                    if is_operator_paused():  # the user came back and took the card: the work so far stays
                        status_code, failure_reason = "paused_checkpoint", "operator_paused"
                    else:
                        status_code, failure_reason = "failed", f"http_error:{type(exc).__name__}"
                    tlog.write(json.dumps({"step": step, "error": str(exc)}) + "\n")
                    break

                usage = resp.get("usage") if isinstance(resp, dict) else None
                if isinstance(usage, dict):
                    total_prompt_tokens += int(usage.get("prompt_tokens") or 0)
                    total_completion_tokens += int(usage.get("completion_tokens") or 0)

                choices = resp.get("choices") if isinstance(resp, dict) else None
                msg = choices[0].get("message", {}) if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
                content = msg.get("content") if isinstance(msg.get("content"), str) else ""
                tool_calls = msg.get("tool_calls") if isinstance(msg.get("tool_calls"), list) else []
                tlog.write(json.dumps({"step": step, "content": content[:2000], "tool_calls": tool_calls, "usage": usage}, ensure_ascii=False) + "\n")
                tlog.flush()

                assistant_msg: dict[str, Any] = {"role": "assistant", "content": content}
                if tool_calls:
                    assistant_msg["tool_calls"] = tool_calls
                messages.append(assistant_msg)

                if not tool_calls:
                    final_answer = content
                    if choices and choices[0].get("finish_reason") == "length":
                        status_code, failure_reason = "failed", "cut_by_token_limit"
                    elif not content.strip():
                        status_code, failure_reason = "failed", "empty_answer"
                    break

                for tc in tool_calls:
                    tc_id = str(tc.get("id") or f"call_{step}")
                    fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                    fn_name = str(fn.get("name") or "")
                    fn_args = fn.get("arguments")
                    tool_out = dispatch_tool(worktree, fn_name, fn_args)
                    tlog.write(json.dumps({"step": step, "tool_result": fn_name, "output": tool_out[:2000]}, ensure_ascii=False) + "\n")
                    messages.append({"role": "tool", "tool_call_id": tc_id, "name": fn_name, "content": tool_out})
                if is_operator_paused():
                    active_payload.update(state="checkpointing", updated_at=iso(now_utc()))
                    _write_active_state(active_payload)
                    status_code = "paused_checkpoint"
                    failure_reason = "operator_paused"
                    tlog.write(json.dumps({"step": step, "event": "operator_paused_after_tools"}) + "\n")
                    break
            else:
                status_code = "max_steps"
                failure_reason = "max_steps_reached"
    finally:
        _clear_active_state()
        running.close()

    elapsed_s = round(time.monotonic() - t0, 2)
    if elapsed_s >= timeout_s and not wall_warned:
        wall_warned = True
        print(f"warning: worker elapsed {elapsed_s:.1f}s (threshold {timeout_s}s)", file=sys.stderr)
    diff_text = _git_diff(worktree)
    (ev_dir / "diff.patch").write_text(diff_text, encoding="utf-8")
    result = {
        "schema": SCHEMA,
        "worker": model_key,
        "model": cfg["model"],
        "family": cfg["family"],
        "status": status_code,
        "failure_reason": failure_reason,
        "started_at": iso(started_at),
        "ended_at": iso(now_utc()),
        "elapsed_s": elapsed_s,
        "wall_warning_emitted": wall_warned or elapsed_s >= timeout_s,
        "steps": steps,
        "prompt_tokens": total_prompt_tokens,
        "completion_tokens": total_completion_tokens,
        "tok_per_s": round(total_completion_tokens / elapsed_s, 1) if elapsed_s > 0 and total_completion_tokens > 0 else None,
        "task_sha256": hashlib.sha256(task_bytes).hexdigest(),
        "start_head": start_head,
        "diff_bytes": len(diff_text.encode("utf-8")),
        "final_answer": final_answer[:4000],
        "evidence_dir": str(ev_dir),
    }
    (ev_dir / "result.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return result


def be_gentle() -> None:
    """The PC stays usable while the worker and its checks run: lowest CPU and disk priority, at most half the cores.
    Children inherit all three."""
    os.nice(19)
    cores = sorted(os.sched_getaffinity(0))
    os.sched_setaffinity(0, cores[: max(1, len(cores) // 2)])
    subprocess.run(["ionice", "-c", "3", "-p", str(os.getpid())], capture_output=True, check=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bounded local LLM delegated worker (Qwen4 / Mistral Nano).")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_probe = sub.add_parser("probe", help="Check readiness of configured local worker endpoints")
    p_probe.add_argument("--model", default=None, help="Specific local worker key (optional)")
    p_probe.add_argument("--config", type=Path, default=None)

    p_run = sub.add_parser("run", help="Run one bounded task in a linked git worktree")
    p_run.add_argument("--task-file", type=Path, required=True)
    p_run.add_argument("--worktree", type=Path, required=True)
    p_run.add_argument("--model", required=True)
    p_run.add_argument("--evidence-dir", type=Path, default=None)
    p_run.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    p_run.add_argument("--max-steps", type=int, default=DEFAULT_MAX_STEPS)
    p_run.add_argument("--config", type=Path, default=None)

    args = parser.parse_args(argv)
    if args.cmd == "probe":
        configs = load_worker_configs(args.config)
        keys = [args.model] if args.model else list(configs.keys())
        out = {}
        for k in keys:
            if k not in configs:
                out[k] = {"ready": False, "reason": "unknown_model"}
            else:
                out[k] = probe_endpoint(configs[k])
        print(json.dumps(out, indent=2))
        return 0 if any(v.get("ready") for v in out.values()) else 3

    be_gentle()
    try:
        res = run_worker(
            task_file=args.task_file,
            worktree=args.worktree,
            model_key=args.model,
            evidence_dir=args.evidence_dir,
            timeout_s=args.timeout,
            max_steps=args.max_steps,
            config_path=args.config,
        )
    except Refused as exc:
        print(json.dumps({"schema": SCHEMA, "status": "refused", "reason": exc.reason, "detail": exc.detail}))
        return 3
    print(json.dumps(res, indent=2, ensure_ascii=False))
    if res["status"] == "completed":
        return 0
    if res["status"] == "paused_checkpoint":
        return 4
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
