#!/usr/bin/env python3
"""Run bounded temporary OpenAI-compatible pools through the OpenCode CLI."""

from __future__ import annotations

import argparse
import email.utils
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

SCHEMA = "opencode-worker.v1"
KEY_ENV = "TEMP_POOL_API_KEY"
ZEN = "opencode_zen"
ZEN_PROVIDER = "opencode"  # OpenCode's built-in Zen provider id
DEFAULT_RETRY_AFTER_SECONDS = 15.0  # used only when the provider gives no Retry-After; the provider's own value is never clamped

_PAYMENT_402_RE = re.compile(
    r"(?:\b(?:http(?:/\d(?:\.\d)?)?|status(?:_?code)?|code|error)\s*[\"']?\s*[:=]?\s*[\"']?402\b"
    r"|\b402\s+payment\s+required\b"
    r"|\bpayment[\s_-]+required\b"
    r"|\binsufficient[\s_-]+(?:balance|funds|credits?)\b)",
    re.IGNORECASE,
)

_SERVER_5XX_RE = re.compile(
    r"\b(?:http(?:/\d(?:\.\d)?)?|status(?:_?code)?|code|error)\s*[\"']?\s*[:=]?\s*[\"']?50\d\b",
    re.IGNORECASE,
)

_RATE_LIMIT_SIGNAL_RE = re.compile(
    r"(?:\b(?:http(?:/\d(?:\.\d)?)?|status(?:_?code)?|code|error)\s*[\"']?\s*[:=]?\s*[\"']?429\b"
    r"|\b429\s+too\s+many\s+requests\b"
    r"|\btoo\s+many\s+requests\b"
    r"|\brate[\s_-]*limit(?:ed|ing|s|_exceeded|_error|_reached)?\b"
    r"|\bthrottl(?:e|ed|ing|er|es|ingexception)\b)",
    re.IGNORECASE,
)

_RETRY_AFTER_JSON_MS_RE = re.compile(
    r'["\']retry[-_]?after[-_]?ms["\']\s*:\s*["\']?(\d+(?:\.\d+)?)["\']?',
    re.IGNORECASE,
)

_RETRY_AFTER_JSON_RE = re.compile(
    r'["\']retry[-_]?after(?:[-_]?seconds?)?["\']\s*:\s*["\']?(\d+(?:\.\d+)?)\s*(?:s|sec|secs|seconds?)?["\']?',
    re.IGNORECASE,
)

_RETRY_AFTER_TEXT_RE = re.compile(
    r"\bretry[-_\s]+after\s*(?:[:=]\s*|\s+in\s+|\s+)(\d+(?:\.\d+)?)\s*(?:s|sec|secs|seconds?)?\b",
    re.IGNORECASE,
)

_RETRY_AFTER_HTTP_DATE_RE = re.compile(
    r"\bretry-after\s*:\s*([A-Za-z]{3},\s+\d{1,2}\s+[A-Za-z]{3}\s+\d{4}\s+\d{2}:\d{2}:\d{2}\s+[A-Za-z0-9+-]+)",
    re.IGNORECASE,
)


def _extract_retry_after(text: str) -> float | None:
    if m := _RETRY_AFTER_JSON_MS_RE.search(text):
        return float(m.group(1)) / 1000.0
    if m := _RETRY_AFTER_JSON_RE.search(text):
        return float(m.group(1))
    if m := _RETRY_AFTER_TEXT_RE.search(text):
        return float(m.group(1))
    if m := _RETRY_AFTER_HTTP_DATE_RE.search(text):
        try:
            dt = email.utils.parsedate_to_datetime(m.group(1))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return max(0.0, round((dt.astimezone(UTC) - datetime.now(UTC)).total_seconds(), 3))
        except (TypeError, ValueError):
            pass
    return None


_SPENT_RE = re.compile(r"free usage limit reached|daily limit|per[ -]?day", re.IGNORECASE)
_QUOTA_MESSAGE_RE = re.compile(r"RESOURCE_EXHAUSTED|exceeded your current quota|Quota exceeded for metric", re.IGNORECASE)
_RETRY_DELAY_RE = re.compile(r'retryDelay\\?"\s*:\s*\\?"([0-9hms.]+)', re.IGNORECASE)
_RETRY_IN_RE = re.compile(r"retry in ([0-9hms.]+)", re.IGNORECASE)
_DURATION_RE = re.compile(r"(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m(?!s))?(?:(\d+(?:\.\d+)?)s)?")
_LIMIT_RE = re.compile(r"limit: (\d+)")
WAIT_HEARTBEAT_SECONDS = 30.0  # how often a long wait prints a line the job service can see; not a limit on the wait


def parse_duration(text: str) -> float | None:
    """Seconds from a Go-style duration as Google writes it: 39786s, 20s, 10h22m48.06s."""
    match = _DURATION_RE.fullmatch(text.strip().rstrip("."))
    if not match or not any(match.groups()):
        return None
    hours, minutes, seconds = (float(g) if g else 0.0 for g in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def classify_429(stdout: str, stderr: str) -> tuple[str, float | None]:
    """("spent", reset seconds or None) | ("wait", seconds) | ("unknown", None), from what the provider says.

    Gemini names the window in its quota id ("...PerDay...") or message ("requests per day limit exceeded") and gives the
    reset as retryDelay or "retry in 10h22m48s": a per-day window is spent whatever the delay, a per-minute one is
    waited for, and a quota error without any delay is spent. A 429 with a Retry-After waits that long. OpenCode Zen's
    "Free usage limit reached" is a spent allowance with no reset given. OpenCode's own error `type` (provider.quota)
    is not used: it labels per-minute limits too."""
    text = f"{stderr or ''}\n{stdout or ''}"
    delay_match = _RETRY_DELAY_RE.search(text) or _RETRY_IN_RE.search(text)
    delay = parse_duration(delay_match.group(1)) if delay_match else None
    if delay is None:
        delay = _extract_retry_after(text)
    if _SPENT_RE.search(text):
        return "spent", delay
    if _QUOTA_MESSAGE_RE.search(text):
        return ("wait", delay) if delay is not None else ("spent", None)
    if detect_rate_limit(stdout, stderr)[0]:
        return "wait", delay
    return "unknown", None


def daily_limit(stdout: str, stderr: str) -> int | None:
    """The per-day request limit a 429 states ("limit: 20 ... requests per day"), or None."""
    text = f"{stderr or ''}\n{stdout or ''}"
    if not re.search(r"per[ -]?day", text, re.IGNORECASE):
        return None
    match = _LIMIT_RE.search(text)
    return int(match.group(1)) if match else None


def quota_exhausted(stdout: str, stderr: str) -> bool:
    return classify_429(stdout, stderr)[0] == "spent"


def _failure_signature(stdout: str, stderr: str) -> str:
    """The error the provider gave, without ids and times, to tell the same failure repeating from a new one."""
    message = ""
    for line in (stdout or "").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "error":
            error = event.get("error")
            message = json.dumps(error, sort_keys=True) if isinstance(error, dict) else str(error)
    return re.sub(r"[0-9]+", "#", message or (stderr or "")[-300:])


def detect_rate_limit(stdout: str, stderr: str) -> tuple[bool, float | None]:
    """Inspect stderr and stdout for HTTP 429 / rate-limit throttling and optional Retry-After seconds."""
    combined = f"{stderr or ''}\n{stdout or ''}"
    if not combined.strip():
        return False, None
    if _PAYMENT_402_RE.search(combined):
        return False, None
    retry_after = _extract_retry_after(combined)
    if _RATE_LIMIT_SIGNAL_RE.search(combined):
        return True, retry_after
    if retry_after is not None and not _SERVER_5XX_RE.search(combined):
        return True, retry_after
    return False, None


class Refused(Exception):
    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


def iso(now: datetime) -> str:
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def control_dir() -> Path:
    return Path(os.environ.get("RELAY_CONTINUITY_DIR",
                               Path.home() / "jarvis-control" / "work" / "continuity")).expanduser()


def temp_pools_file() -> Path:
    override = os.environ.get("TEMP_POOLS_FILE")
    if override:
        return Path(override).expanduser()
    return control_dir().parent / "temp-pools.json"


def load_pools() -> list[dict[str, Any]]:
    try:
        data = json.loads(temp_pools_file().read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return []
    entries = data if isinstance(data, list) else data.get("pools") if isinstance(data, dict) else None
    return [entry for entry in entries or [] if isinstance(entry, dict)]


def find_pool(name: str) -> dict[str, Any]:
    for entry in load_pools():
        if entry.get("name") == name:
            return entry
    raise Refused("pool_not_found", name)


def parse_expiry(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def validate_pool(entry: dict[str, Any]) -> tuple[Path | None, str | None, str, str, str]:
    """(key path, base URL, model, provider, free list). OpenCode's built-in Zen provider needs neither key nor URL."""
    if entry.get("expires_at") is not None:
        expires = parse_expiry(entry.get("expires_at"))
        if expires is None:
            raise Refused("invalid_pool")
        if datetime.now(UTC) >= expires:
            raise Refused("pool_expired")
    free_list = entry.get("free_list")
    if free_list not in ("openai_models", "openrouter_public", "opencode_zen", "gemini_free"):
        raise Refused("invalid_free_list")
    model = entry.get("model")
    provider = entry.get("provider")
    if not isinstance(model, str) or not model.strip():
        raise Refused("invalid_model")
    if not isinstance(provider, str) or not provider.strip():
        raise Refused("invalid_provider")
    if free_list == ZEN:
        return None, None, model.strip(), provider.strip(), free_list
    base_url = entry.get("base_url")
    key_file = entry.get("key_file")
    if not isinstance(base_url, str) or not base_url.startswith("https://"):
        raise Refused("invalid_base_url")
    if not isinstance(key_file, str) or not Path(key_file).is_absolute():
        raise Refused("invalid_key_file")
    key_path = Path(key_file).expanduser()
    if key_path.is_symlink():
        raise Refused("invalid_key_file", "symlink")
    if not key_path.is_file():
        raise Refused("key_missing")
    if key_path.resolve().is_relative_to(repo_root().resolve()):
        raise Refused("invalid_key_file", "inside repository")
    return key_path, base_url, model.strip(), provider.strip(), free_list


def git(worktree: Path, *args: str, check: bool = True) -> str:
    try:
        proc = subprocess.run(["git", "-C", str(worktree), *args], capture_output=True,
                              text=True, check=False)
    except OSError as error:
        raise Refused("git_failed", str(error)) from error
    if check and proc.returncode != 0:
        raise Refused("git_failed", proc.stderr.strip())
    return proc.stdout


def check_worktree(worktree: Path) -> tuple[str, list[str]]:
    if not worktree.is_dir():
        raise Refused("worktree_missing")
    if not (worktree / ".git").is_file():
        raise Refused("not_linked_worktree")
    # V2 appends project rules after global rules. A project config could allow
    # shell or network tools again, so do not run with one in the worktree.
    if any((worktree / name).exists() or (worktree / name).is_symlink()
           for name in ("opencode.json", "opencode.jsonc", ".opencode")):
        raise Refused("project_config_present")
    common = git(worktree, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    git_dir = git(worktree, "rev-parse", "--path-format=absolute", "--git-dir").strip()
    if not common or common == git_dir:
        raise Refused("main_checkout")
    try:
        common_resolved = Path(common).resolve()
        source_common = git(repo_root(), "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
        if not source_common or common_resolved != Path(source_common).resolve():
            raise Refused("outside_repository") from None
    except OSError:
        raise Refused("outside_repository") from None
    head = git(worktree, "rev-parse", "HEAD").strip()
    status = git(worktree, "status", "--porcelain", "--untracked-files=all")
    changed = [line[3:] for line in status.splitlines() if len(line) >= 4]
    return head, changed


def read_task(path: Path) -> str:
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise Refused("task_unreadable", str(error)) from error
    text = raw.decode("utf-8", errors="replace")
    if not text.strip():
        raise Refused("task_empty")
    return text


def evidence_dir() -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    # The pid keeps two runs started in the same second (parallel smoke runs) apart.
    return control_dir().parent / "evidence" / f"opencode-worker-{stamp}-{os.getpid()}"


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def child_env(scratch: Path, key: str | None) -> dict[str, str]:
    """Home and config live in a scratch directory outside the control directory, so the child sees no evidence."""
    home = scratch / "home"
    config = scratch / "xdg-config"
    data = scratch / "xdg-data"
    for path in (home, config, data):
        path.mkdir(parents=True, exist_ok=True)
        path.chmod(0o700)
    path = os.environ.get("PATH", "/usr/bin:/bin")
    return {
        "PATH": path,
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(config),
        "XDG_DATA_HOME": str(data),
        "LANG": "C.UTF-8",
        **({KEY_ENV: key} if key is not None else {}),
    }


def sandbox_argv(binary: str, worktree: Path, scratch: Path) -> list[str]:
    """Expose only runtime files, the public worktree, Git metadata and scratch to the child."""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise Refused("sandbox_missing", "bubblewrap (bwrap) is required")
    common = Path(git(worktree, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()).resolve()
    own_git_dir = Path(git(worktree, "rev-parse", "--path-format=absolute", "--git-dir").strip()).resolve()
    package = Path(binary).resolve().parent.parent
    home = Path.home().resolve()
    if package == home or home.is_relative_to(package) or (
            package.is_relative_to(home) and not _is_opencode_package(package)):
        # A loose binary under the home would bind back a whole private subtree.
        raise Refused("package_unrecognised", str(package))
    # OpenCode's grep/glob permissions match patterns, not search paths. A read-only bind of
    # the host root would still let those tools disclose non-home host files to the provider.
    argv = [bwrap, "--die-with-parent", "--unshare-pid", "--tmpfs", "/",
            "--dev", "/dev", "--proc", "/proc", "--ro-bind", "/usr", "/usr"]
    for path in ("/lib", "/lib64", "/bin", "/sbin", "/etc/ssl/certs", "/etc/pki/tls/certs",
                 "/etc/resolv.conf", "/etc/hosts", "/etc/nsswitch.conf"):
        if Path(path).exists():
            argv += ["--ro-bind", path, path]
    argv += ["--ro-bind", str(package), str(package), "--ro-bind", str(common), str(common),
             "--ro-bind", str(own_git_dir), str(own_git_dir), "--bind", str(scratch), str(scratch), "--bind", str(worktree.resolve()), str(worktree.resolve()),
             "--chdir", str(worktree.resolve()), "--"]
    return argv


def probe_sandbox_argv(binary: str, scratch: Path) -> list[str]:
    """Isolate a Zen admission probe from host files while retaining network access."""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise Refused("sandbox_missing", "bubblewrap (bwrap) is required")
    executable = Path(binary).resolve()
    package = executable.parent.parent
    if not executable.is_file() or not _is_opencode_package(package):
        raise Refused("package_unrecognised")
    scratch = scratch.resolve()
    if not scratch.is_dir() or not scratch.is_relative_to(Path("/tmp")):
        raise Refused("scratch_unrecognised")
    argv = [bwrap, "--die-with-parent", "--unshare-pid", "--tmpfs", "/",
            "--dev", "/dev", "--proc", "/proc", "--ro-bind", "/usr", "/usr"]
    for path in ("/lib", "/lib64", "/bin", "/sbin", "/etc/ssl/certs", "/etc/pki/tls/certs",
                 "/etc/resolv.conf", "/etc/hosts", "/etc/nsswitch.conf"):
        if Path(path).exists():
            argv += ["--ro-bind", path, path]
    argv += ["--ro-bind", str(package), str(package), "--bind", str(scratch), str(scratch),
             "--chdir", str(scratch), "--"]
    return argv


def _is_opencode_package(package: Path) -> bool:
    try:
        name = json.loads((package / "package.json").read_text(encoding="utf-8")).get("name")
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, AttributeError):
        return False
    return isinstance(name, str) and name.startswith("@opencode/")


def host_which(command: str) -> str | None:
    """Resolve a CLI as the Relay gateway does: a service does not inherit the login PATH, and OpenCode is installed
    under the user's nvm node, which only a login shell puts on PATH."""
    entries = [str(Path.home() / ".local" / "bin")]
    entries += sorted(glob.glob(str(Path.home() / ".nvm" / "versions" / "node" / "*" / "bin")), reverse=True)
    entries.append(os.environ.get("PATH", "/usr/bin:/bin"))
    return shutil.which(command, path=os.pathsep.join(entries))


def opencode_binary() -> str:
    configured = os.environ.get("JARVISOS_OPENCODE_BIN")
    found = shutil.which(configured) if configured else host_which("opencode")
    if not found:
        raise Refused("opencode_missing")
    return str(Path(found).resolve())  # the sandbox binds the package, not the launcher symlink


GEMINI_THINKING_LEVEL = "xhigh"  # the highest level Gemini's API accepts (checked 2026-12-30: xhigh and max answer 200)


def _model_entry(model: str, free_list: str) -> dict[str, Any]:
    """Gemini thinks at the highest level the API takes: the index it is admitted by (Helium 55) is its Xhigh variant."""
    entry: dict[str, Any] = {"name": model}
    if free_list == "gemini_free":
        entry["options"] = {"thinkingConfig": {"thinkingLevel": GEMINI_THINKING_LEVEL}}
    return entry


def provider_package(free_list: str) -> str:
    """OpenCode's openai-compatible provider sends `store: false`, which Gemini's OpenAI endpoint rejects with HTTP 400
    ("Unknown name store", measured 2026-12-30), so Gemini goes through its own provider package and native API."""
    return "@ai-sdk/google" if free_list == "gemini_free" else "@ai-sdk/openai-compatible"


def build_config(scratch: Path, name: str, provider: str, base_url: str | None, model: str,
                 *, probe: bool = False, free_list: str = "") -> Path:
    """OpenCode V2 config. The probe needs no tools; workers need only repository file tools."""
    config_dir = scratch / "xdg-config" / "opencode"
    config_dir.mkdir(parents=True, exist_ok=True)
    agent = "jarvis_probe" if probe else "jarvis_worker"
    # OpenCode answers through the free gateway only when `read` is allowed: with every action denied the request
    # is refused as "Free usage limit reached" (measured 2026-12-30: deny-all plus allow read passes, plus allow any
    # other action fails). The probe runs in an empty scratch directory inside the sandbox, so read exposes nothing.
    permissions = [{"action": "read", "resource": "*", "effect": "allow"}] if probe else [
        *(
            {"action": action, "resource": "*", "effect": "allow"}
            for action in ("read", "grep", "glob", "edit")
        ),
        *(
            {"action": "edit", "resource": path, "effect": "deny"}
            for path in ("opencode.json", "opencode.jsonc", ".opencode/*")
        ),
    ]
    document: dict[str, Any] = {
        "$schema": "https://opencode.ai/config.json",
        "autoupdate": False,
        "share": "disabled",
        "default_agent": agent,
        "permissions": [{"action": "*", "resource": "*", "effect": "deny"}],
        "agents": {agent: {"mode": "primary", "permissions": permissions}},
    }
    if base_url is not None:
        document["provider"] = {
            re_safe(name): {
                "npm": provider_package(free_list),
                "name": provider,
                "options": {"baseURL": base_url.removesuffix("/openai") if free_list == "gemini_free" else base_url,
                            "apiKey": "{env:" + KEY_ENV + "}"},
                "models": {model: _model_entry(model, free_list)},
            }
        }
    else:
        document["provider"] = {ZEN_PROVIDER: {"models": {model: {"name": model}}}}
    path = config_dir / "opencode.json"
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def redact(text: str, key: str | None) -> str:
    return text.replace(key, "[REDACTED]") if key else text


def re_safe(value: str) -> str:
    result = "".join(ch if ch.isascii() and (ch.isalnum() or ch in "-_") else "-" for ch in value)
    return result.strip("-") or "temp"


def parse_timestamp(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) / 1000.0 if value > 1e11 else float(value)
    if isinstance(value, str):
        val = value.strip()
        if not val:
            return None
        try:
            num = float(val)
            return num / 1000.0 if num > 1e11 else num
        except ValueError:
            pass
        try:
            if val.endswith("Z"):
                val = val[:-1] + "+00:00"
            dt = datetime.fromisoformat(val)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.timestamp()
        except (ValueError, TypeError):
            return None
    return None


def compute_steps(transcript: str | Path | None) -> dict[str, Any]:
    default = {"started": 0, "finished": 0, "max_gap_seconds": 0.0}
    if transcript is None:
        return default
    if isinstance(transcript, Path):
        try:
            text = transcript.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return default
    elif isinstance(transcript, str):
        text = transcript
    else:
        return default

    started = 0
    finished = 0
    timestamps: list[float] = []

    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(event, dict):
            continue
        event_type = event.get("type")
        if event_type in ("step_start", "step-start"):
            started += 1
        elif event_type in ("step_finish", "step-finish"):
            finished += 1
        else:
            continue
        raw_ts = event.get("timestamp")
        if raw_ts is None:
            raw_ts = event.get("time")
        ts = parse_timestamp(raw_ts)
        if ts is not None:
            timestamps.append(ts)

    if len(timestamps) < 2:
        max_gap = 0.0
    else:
        gaps = [timestamps[i] - timestamps[i - 1] for i in range(1, len(timestamps))]
        max_gap = max(gaps) if gaps else 0.0

    return {
        "started": started,
        "finished": finished,
        "max_gap_seconds": round(max(0.0, max_gap), 3),
    }


def changed_files(worktree: Path) -> list[str]:
    try:
        status = git(worktree, "status", "--porcelain", "--untracked-files=all")
    except Refused:
        return []
    return [line[3:] for line in status.splitlines() if len(line) >= 4]


def smoke_tasks() -> list[dict[str, str]]:
    base = repo_root() / "scripts" / "temp_pool_qualification"
    return [
        {"id": "tempsmoke-tier1-add", "task": str(base / "tier1-add" / "task.md"),
         "check": str(base / "tier1-add" / "check.py"), "tier": "1"},
        {"id": "tempsmoke-tier1-even", "task": str(base / "tier1-even" / "task.md"),
         "check": str(base / "tier1-even" / "check.py"), "tier": "1"},
        {"id": "tempsmoke-tier2-merge", "task": str(base / "tier2-merge" / "task.md"),
         "check": str(base / "tier2-merge" / "check.py"), "tier": "2"},
    ]


def execute_smoke(args: argparse.Namespace) -> int:
    try:
        entry = find_pool(args.pool)
        validate_pool(entry)
    except Refused as refusal:
        sys.stderr.write(f"smoke refused: {refusal.reason}\n")
        return 2

    sys.path.insert(0, str(repo_root() / "scripts"))
    import worker_routing as routing

    evidence_root = evidence_dir() / "smoke"
    evidence_root.mkdir(parents=True, exist_ok=True)
    base = repo_root()
    outcomes: list[dict[str, Any]] = []
    for task in smoke_tasks():
        tempdir = Path(tempfile.mkdtemp(prefix="temp-pool-", dir=evidence_root))
        worktree = tempdir / "worktree"
        worktree.parent.mkdir(parents=True, exist_ok=True)
        try:
            ref = "origin/master"
            probe = subprocess.run(["git", "-C", str(base), "rev-parse", "--verify", ref],
                                   capture_output=True, text=True, check=False)
            if probe.returncode != 0:
                ref = "HEAD"
            add = subprocess.run(["git", "-C", str(base), "worktree", "add", "--detach",
                                  str(worktree), ref], capture_output=True, text=True, check=False)
            if add.returncode != 0:
                raise Refused("worktree_create_failed", add.stderr.strip())
            task_args = argparse.Namespace(pool=args.pool, task_file=task["task"], worktree=str(worktree),
                                           timeout=args.timeout,
                                           evidence_dir=str(tempdir / "evidence"))
            _, run_result = execute_run(task_args)
            check = subprocess.run([sys.executable, "-B", task["check"]], cwd=worktree,
                                   env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONPATH": str(worktree)},
                                   capture_output=True, text=True, check=False)
            outcome = {"task": task["id"], "passed": run_result["status"] == "succeeded" and check.returncode == 0,
                       "run_status": run_result["status"], "check_exit": check.returncode,
                       "throttled": run_result["status"] == "throttled"}
        except (Refused, OSError) as error:
            outcome = {"task": task["id"], "passed": False, "run_status": "failed",
                       "check_exit": getattr(error, "returncode", None), "throttled": False}
        finally:
            subprocess.run(["git", "-C", str(base), "worktree", "remove", "--force", str(worktree)],
                           capture_output=True, text=True, check=False)
        outcomes.append(outcome)
        if not outcome["throttled"]:
            result_file = tempdir / "evidence" / "result.json"
            # A run that did not finish is the bridge's failure (harness), never the model's; nothing here sets a tier.
            failure = "harness" if outcome["run_status"] != "succeeded" else "none" if outcome["passed"] else "model"
            routing.record(task=task["id"], kind="tests", worker=f"temp-{args.pool}", tier=int(task["tier"]),
                           ci_first_pass="pass" if outcome["passed"] else "fail", failure=failure,
                           evidence=result_file if result_file.is_file() else None,
                           record_file=getattr(args, "record_file", None))

    if all(item["passed"] for item in outcomes):
        bridge = "ok"
        routing.set_bridge_state(f"temp-{args.pool}", bridge)
    elif any(not item["passed"] and not item["throttled"] for item in outcomes):
        bridge = "suspect"
        routing.set_bridge_state(f"temp-{args.pool}", bridge)
    else:
        bridge = "throttled"
    write_json(evidence_root / "smoke.json", {"pool": args.pool, "bridge": bridge, "outcomes": outcomes})
    print(f"pool: temp-{args.pool}")
    print(f"bridge: {bridge}")
    return 0


def next_pacific_midnight(now: datetime) -> datetime:
    """The next midnight in America/Los_Angeles (DST aware), where Google's free-tier daily quotas reset."""
    from zoneinfo import ZoneInfo
    pacific = ZoneInfo("America/Los_Angeles")
    local = now.astimezone(pacific)
    following = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return following.astimezone(UTC)


def _mark_exhausted(pool: str, reset_seconds: float | None, per_day: int | None = None) -> None:
    """Take a spent pool out of routing until its reset (or until a later proof answers when no reset is given)."""
    try:
        sys.path.insert(0, str(repo_root() / "scripts"))
        import worker_routing as routing
        mine = next((e for e in load_pools() if e.get("name") == pool), {})
        if reset_seconds is None and mine.get("free_list") == "gemini_free":
            until = next_pacific_midnight(datetime.now(UTC))  # Google's daily quota resets then; nothing else would clear it
        else:
            until = None if reset_seconds is None else datetime.now(UTC) + timedelta(seconds=float(reset_seconds))
        names = [pool]
        if mine.get("free_list") == ZEN:
            # Measured 2026-12-30: after DeepSeek was refused ("Free usage limit reached"), Muse was refused on its first
            # request minutes later: Zen's free allowance is shared by every free model, not kept per model.
            names = [e["name"] for e in load_pools() if e.get("free_list") == ZEN and isinstance(e.get("name"), str)]
        for name in names:
            routing.set_bridge_state(f"temp-{name}", "exhausted", until=until)
        if per_day is not None:
            routing.set_pool_limit(f"temp-{pool}", per_day)
    except Exception:  # noqa: BLE001 - the record is a convenience; the result file still says quota_exhausted
        pass


def usage_file() -> Path:
    return temp_pools_file().parent / "free-usage.jsonl"


def append_usage(pool: str, result: dict[str, Any], requests: int | None = None) -> None:
    """One line per run: the requests it made, so pick can count a day's allowance from our own records. Every started
    step is a request to the provider (a step that ended in a 429 is counted: the safe side for an allowance)."""
    used = int(result.get("steps", {}).get("started", 0)) if requests is None else requests
    line = {"pool": pool, "at": iso(datetime.now(UTC)), "requests": used, "status": result.get("status")}
    try:
        with usage_file().open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, sort_keys=True) + "\n")
    except OSError:
        pass


def _wait(delay: float, attempt: int, sleep_fn: Callable[[float], None]) -> None:
    """Wait as long as the provider said, printing a line every WAIT_HEARTBEAT_SECONDS so the job service sees life."""
    remaining = delay
    print(f"opencode-worker: rate limited, waiting {delay:.0f}s before attempt {attempt + 1}", flush=True)
    while remaining > 0:
        chunk = min(remaining, WAIT_HEARTBEAT_SECONDS)
        sleep_fn(chunk)
        remaining -= chunk
        if remaining > 0:
            print(f"opencode-worker: still waiting, {remaining:.0f}s left", flush=True)


def execute_run(args: argparse.Namespace,
                sleep: Callable[[float], None] | None = None) -> tuple[Path | None, dict[str, Any]]:
    started = datetime.now(UTC)
    worktree = Path(args.worktree).expanduser()
    evidence = Path(args.evidence_dir).expanduser() if args.evidence_dir else evidence_dir()
    result: dict[str, Any] = {
        "schema": SCHEMA, "pool": args.pool, "model": None, "status": "refused",
        "reason": None, "exit_code": None, "started_at": iso(started),
        "finished_at": None, "duration_seconds": 0, "changed_files": [],
        "steps": {"started": 0, "finished": 0, "max_gap_seconds": 0.0},
        "throttle_retries": 0, "retry_after_seconds": None,
    }
    try:
        evidence.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        result["reason"] = f"evidence_dir_uncreatable: {error}"
        return None, result
    try:
        if os.environ.get("JARVISOS_PACK_PATH"):
            raise Refused("private_pack_visible")
        entry = find_pool(args.pool)
        key_path, base_url, model, provider, free_list = validate_pool(entry)
        key: str | None = None
        if key_path is not None:
            try:
                key = key_path.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeDecodeError) as error:
                raise Refused("key_unreadable") from error
            if not key:
                raise Refused("key_missing")
        task = read_task(Path(args.task_file))
        start_head, _ = check_worktree(worktree)
        if args.timeout is not None and args.timeout <= 0:
            raise Refused("timeout_out_of_range")
        binary = opencode_binary()
        scratch = Path(tempfile.mkdtemp(prefix="opencode-worker-"))
        try:
            config = build_config(scratch, args.pool, provider, base_url, model, free_list=free_list)
            shutil.copyfile(config, evidence / "opencode.json")
            env = child_env(scratch, key)
            sandbox = sandbox_argv(binary, worktree, scratch)
        except BaseException:
            shutil.rmtree(scratch, ignore_errors=True)
            raise
        # --standalone: a private server in this environment, never the user's background service.
        model_ref = f"{ZEN_PROVIDER}/{model}" if free_list == ZEN else f"{re_safe(args.pool)}/{model}"
        argv = sandbox + [binary, "run", "--standalone", "--print-logs", "--log-level", "info",
                          "--model", model_ref, "--agent", "jarvis_worker", "--format", "json", task]
        result["model"] = model
        started_monotonic = time.monotonic()
        warned = False
        sleep_fn = sleep or time.sleep
        attempt = 0
        last_signature: str | None = None
        spawned = False
        stdout = ""
        stderr = ""
        try:
            while True:
                try:
                    proc = subprocess.Popen(argv, cwd=worktree, env=env, stdout=subprocess.PIPE,
                                            stderr=subprocess.PIPE, text=True, start_new_session=True)
                except OSError as error:
                    result.update(status="failed", reason=f"spawn_failed: {error}", exit_code=None)
                    break
                spawned = True
                remaining = None if args.timeout is None or warned else args.timeout - (time.monotonic() - started_monotonic)
                if remaining is not None and remaining <= 0:
                    warned = True
                    result["wall_warning_emitted"] = True
                    print(f"warning: worker elapsed {time.monotonic() - started_monotonic:.1f}s (threshold {args.timeout}s)", file=sys.stderr)
                    remaining = None
                try:
                    stdout, stderr = proc.communicate(timeout=remaining)
                except subprocess.TimeoutExpired:
                    warned = True
                    result["wall_warning_emitted"] = True
                    print(f"warning: worker elapsed {time.monotonic() - started_monotonic:.1f}s (threshold {args.timeout}s)", file=sys.stderr)
                    try:
                        stdout, stderr = proc.communicate()
                    except KeyboardInterrupt:
                        os.killpg(proc.pid, signal.SIGINT)
                        proc.communicate()
                        raise
                except KeyboardInterrupt:
                    os.killpg(proc.pid, signal.SIGINT)
                    proc.communicate()
                    raise
                result["exit_code"] = proc.returncode
                if proc.returncode == 0:
                    result["status"] = "succeeded"
                    result["reason"] = None
                    break
                kind, wait_seconds = classify_429(stdout or "", stderr or "")
                if kind == "spent":
                    result.update(status="throttled", reason="quota_exhausted", quota_reset_seconds=wait_seconds,
                                  quota_per_day=daily_limit(stdout or "", stderr or ""))
                    break
                if kind != "unknown" or detect_rate_limit(stdout or "", stderr or "")[0]:
                    signature = _failure_signature(stdout or "", stderr or "")
                    progressed = compute_steps(stdout or "")["finished"] > 0
                    if signature == last_signature and not progressed:
                        result.update(status="throttled", reason="same_failure_repeating")
                        break
                    last_signature = signature
                    delay = max(1.0, float(wait_seconds if wait_seconds is not None else DEFAULT_RETRY_AFTER_SECONDS))
                    result["retry_after_seconds"] = delay
                    attempt += 1
                    result["throttle_retries"] = attempt
                    _wait(delay, attempt, sleep_fn)
                    continue
                result.update(status="failed", reason=f"exit_code_{proc.returncode}")
                break
            if result.get("reason") == "quota_exhausted":
                _mark_exhausted(args.pool, result.get("quota_reset_seconds"), result.get("quota_per_day"))
            if spawned:
                (evidence / "transcript.json").write_text(redact(stdout or "", key), encoding="utf-8")
                (evidence / "stderr.txt").write_text(redact(stderr or "", key), encoding="utf-8")
                result["steps"] = compute_steps(stdout or "")
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        result["duration_seconds"] = round(time.monotonic() - started_monotonic, 3)
        result["elapsed_s"] = result["duration_seconds"]
        if args.timeout is not None and result["elapsed_s"] >= args.timeout and not warned:
            result["wall_warning_emitted"] = True
            print(f"warning: worker elapsed {result['elapsed_s']:.1f}s (threshold {args.timeout}s)", file=sys.stderr)
        try:
            end_head = git(worktree, "rev-parse", "HEAD").strip()
            if end_head != start_head:
                result.update(status="failed", reason="worker_commit_detected")
        except Refused:
            result.update(status="failed", reason="git_verification_failed")
        result["changed_files"] = changed_files(worktree)
        append_usage(args.pool, result)
    except Refused as refusal:
        result.update(status="refused",
                      reason=refusal.reason + (f": {refusal.detail}" if refusal.detail else ""))
    finished = datetime.now(UTC)
    result["finished_at"] = iso(finished)
    result["duration_seconds"] = result.get("duration_seconds") or round((finished - started).total_seconds(), 3)
    path = evidence / "result.json"
    write_json(path, result)
    return path, result


def _routing() -> Any:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import worker_routing
    return worker_routing


def execute_review(args: argparse.Namespace, post: Callable[..., tuple[int, Any]] | None = None) -> tuple[Path, dict[str, Any]]:
    """One request, no tools: the task file (the whole diff and files inline) goes to the model as the prompt and its
    answer is saved as evidence. Made for allowances counted in requests (Gemini free: 20 a day), where an agentic job
    that spends one request per step is the wrong use. Only pools with their own endpoint and key (not Zen)."""
    import urllib.error
    import urllib.request

    started = time.monotonic()
    evidence = Path(args.evidence_dir) if args.evidence_dir else evidence_dir()
    evidence.mkdir(parents=True, exist_ok=True)
    result: dict[str, Any] = {"pool": args.pool, "mode": "review", "status": "failed", "reason": None, "steps": {"started": 0}}
    try:
        key_path, base_url, model, _provider, _free_list = validate_pool(find_pool(args.pool))
        if key_path is None or base_url is None:
            raise Refused("review_needs_own_endpoint")
        key = key_path.read_text(encoding="utf-8").strip()
        prompt = read_task(Path(args.task_file))
        result["model"] = model
        payload = {"model": model, "messages": [{"role": "user", "content": prompt}]}
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {key}", "User-Agent": "jarvisos-worker/1"}
        result["steps"]["started"] = 1
        if post is not None:
            code, body = post(f"{base_url.rstrip('/')}/chat/completions", headers, payload)
        else:
            request = urllib.request.Request(f"{base_url.rstrip('/')}/chat/completions", data=json.dumps(payload).encode("utf-8"),
                                             headers=headers, method="POST")
            opener = _routing().keepalive_opener()  # no redirect; a dead peer is found by keepalive, a slow answer is never cut
            with opener.open(request, timeout=args.timeout) as response:  # timeout only when the caller asks for one
                code, body = response.status, json.loads(response.read().decode("utf-8"))
        answer = ((body.get("choices") or [{}])[0].get("message") or {}).get("content") if isinstance(body, dict) else None
        if code == 200 and isinstance(answer, str) and answer.strip():
            (evidence / "answer.md").write_text(redact(answer, key) + "\n", encoding="utf-8")
            result.update(status="succeeded", answer=str(evidence / "answer.md"))
        else:
            result.update(reason="no_answer")
    except urllib.error.HTTPError as http:
        text = http.read().decode("utf-8", "replace")
        kind, wait_seconds = classify_429(text, "") if http.code == 429 else ("unknown", None)
        if kind == "spent" or (kind == "wait" and wait_seconds is not None):
            result.update(status="throttled", reason="quota_exhausted" if kind == "spent" else "rate_limited_429",
                          quota_reset_seconds=wait_seconds, quota_per_day=daily_limit(text, ""))
            if kind == "spent":
                _mark_exhausted(args.pool, wait_seconds, result["quota_per_day"])
        else:
            result.update(reason=f"http_{http.code}")
    except Refused as refusal:
        result.update(reason=refusal.reason)
    except Exception as error:  # noqa: BLE001 - recorded, not hidden
        result.update(reason=type(error).__name__)
    result["duration_seconds"] = round(time.monotonic() - started, 3)
    append_usage(args.pool, result)
    path = evidence / "result.json"
    write_json(path, result)
    return path, result


def cmd_review(args: argparse.Namespace) -> int:
    path, result = execute_review(args)
    print(f"result: {path}")
    if result.get("answer"):
        print(f"answer: {result['answer']}")
    print(f"status: {result['status']}" + (f" ({result['reason']})" if result["reason"] else ""))
    return 0 if result["status"] == "succeeded" else 2


def cmd_run(args: argparse.Namespace) -> int:
    path, result = execute_run(args)
    print(f"result: {path}")
    print(f"status: {result['status']}" + (f" ({result['reason']})" if result["reason"] else ""))
    return 0 if result["status"] == "succeeded" else 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--pool", required=True)
    run.add_argument("--task-file", required=True)
    run.add_argument("--worktree", required=True)
    run.add_argument("--timeout", type=int, default=None)
    run.add_argument("--evidence-dir")
    run.set_defaults(func=cmd_run)
    review = sub.add_parser("review", help="one request, no tools; the answer is saved as evidence")
    review.add_argument("--pool", required=True)
    review.add_argument("--task-file", required=True)
    review.add_argument("--worktree")  # accepted so the job service passes the same arguments as for run
    review.add_argument("--timeout", type=int, default=None)
    review.add_argument("--evidence-dir")
    review.set_defaults(func=cmd_review)
    smoke = sub.add_parser("smoke")
    smoke.add_argument("--pool", required=True)
    smoke.add_argument("--timeout", type=int, default=None)
    smoke.set_defaults(func=execute_smoke)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    value = args.func(args)
    return int(value)


if __name__ == "__main__":
    sys.exit(main())
