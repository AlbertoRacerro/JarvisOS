"""Commands of the local chat (``surface="local_shell"``): each one runs at once, and nothing is asked first.

- It runs on a layer over the disk (`undoable_run`): the user can take back everything it did to files.
- What needs the internet runs where nothing private is present (`internet_run`).
- A program started to go on by itself runs directly: it would go on writing to a layer already moved in place.
- The one real barrier is the way out: no command that sees the user's files has the network, the user's service bus, the
  Windows bridge (either would start a program outside, with the network) or the credentials.
- A few commands that would destroy the system are refused.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Literal

from app.modules.agents.hermes.ip_boundary import _KNOWN_SECRET_RE, _KV_SECRET_RE, _PRIVATE_KEY_RE
from app.modules.ai.sensitivity import _SECRET_PATTERNS, deterministic_floor_trigger
from app.modules.workspace_actions.internet_run import run_on_internet, way_out_folder, what_must_not_leave
from app.modules.workspace_actions.models import (
    ActionOrigin,
    ActionOutcome,
    ActionRequest,
    ChangeLine,
    ShellExecAction,
)
from app.modules.workspace_actions.undoable_run import (
    ChangedMeanwhile,
    LayerUnavailable,
    UndoableRun,
    forget_old,
    load_steps,
    not_covered,
    plain_move,
    run_undoable,
    save_steps,
    take_back,
    tell_changes,
    without_places,
)

# cap: inline preview size; complete output is written verbatim to /tmp/jarvis-output/*.txt and its path is returned
MAX_STDOUT_CHARS = 16_000
# cap: inline preview size; complete output is written verbatim to /tmp/jarvis-output/*.txt and its path is returned
MAX_STDERR_CHARS = 8_000
DEFAULT_TIMEOUT_S = 600
MAX_TIMEOUT_S = 3600
_LAST_SHELL_RESULTS: dict[str, dict[str, Any]] = {}


def _remember_shell_result(action_id: str, payload: dict[str, Any]) -> None:
    # cap: bounded in-memory handoff cache to prevent RAM leak if callers fail to pop shell results
    if len(_LAST_SHELL_RESULTS) >= 64:
        _LAST_SHELL_RESULTS.pop(next(iter(_LAST_SHELL_RESULTS)))
    _LAST_SHELL_RESULTS[action_id] = payload


def pop_shell_exec_result(action_id: str) -> dict[str, Any]:
    return _LAST_SHELL_RESULTS.pop(action_id, {})

_SECRET_ENV_SUBSTRINGS = (
    "KEY",
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "CREDENTIAL",
    "AUTH",
    "COOKIE",
    "BEARER",
    "PRIVATE",
    "OPENAI_",
    "ANTHROPIC_",
    "GEMINI_",
    "OPENROUTER_",
    "SLACK_",
    "AWS_",
    "AZURE_",
    "GCP_",
    "GH_",
    "GITHUB_",
)
_SAFE_ENV_EXACT = frozenset({
    "HOME",
    "USER",
    "LOGNAME",
    "PATH",
    "LANG",
    "TERM",
    "SHELL",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "JARVISOS_DATA_ROOT",
    "VIRTUAL_ENV",
    "PWD",
    "TZ",
})

_SECRET_OUTPUT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{15,}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{16,}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
)
_UNCLOSED_PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----", re.I)
OMITTED_SECRET_DIFF = "[omitted: secret-like content]"


def _redact_kv_match(match: re.Match[str]) -> str:
    quote, key, delim = match.group(1), match.group(2), match.group(3)
    sep = "=" if delim == "=" else ": "
    return f"{quote}{key}{quote}{sep}[redacted]"


def has_secret_like(*texts: str | None) -> bool:
    """Return True if any text triggers the S4 floor or matches known secret patterns."""
    combined = "\n".join(text for text in texts if text)
    if not combined:
        return False
    trigger = deterministic_floor_trigger(combined)
    if trigger and trigger[0] == "S4":
        return True
    if _PRIVATE_KEY_RE.search(combined) or _KNOWN_SECRET_RE.search(combined) or _UNCLOSED_PRIVATE_KEY_RE.search(combined):
        return True
    return any(pat.search(combined) for pat in _SECRET_OUTPUT_PATTERNS)


def redact_sensitive_text(text: str) -> str:
    """Redact secret blocks, tokens, credentials, and key-value secrets inline."""
    if not text:
        return text
    cleaned = _PRIVATE_KEY_RE.sub("[redacted]", text)
    for pat in _SECRET_OUTPUT_PATTERNS:
        cleaned = pat.sub("[redacted]", cleaned)
    if match := _UNCLOSED_PRIVATE_KEY_RE.search(cleaned):
        cleaned = cleaned[:match.start()] + "[redacted]"
    cleaned = _KNOWN_SECRET_RE.sub("[redacted]", cleaned)
    cleaned = _KV_SECRET_RE.sub(_redact_kv_match, cleaned)
    for pat in _SECRET_PATTERNS:
        cleaned = pat.sub("[redacted]", cleaned)
    return cleaned


def protect_diff(diff: str, *source_texts: str | None) -> str:
    """Protect expanded diff text before persistence or presentation."""
    if has_secret_like(*source_texts, diff):
        return OMITTED_SECRET_DIFF
    return redact_sensitive_text(diff)

_BLOCKED_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(?:^|[\s'\"/])(?:\.ssh|\.gnupg|\.aws|\.netrc|\.config/gh)(?:/|\b)"), "Accesso a credenziali di sistema bloccato."),
    (re.compile(r"(?i)/etc/shadow\b"), "Accesso a file di sistema sensibili bloccato."),
    (re.compile(r"(?i)/proc/\d+/environ\b"), "Lettura environ di processi bloccata."),
    (re.compile(r"(?i)\brm\s+-[a-z]*r[a-z]*f[a-z]*\s+(?:/|~/?|\$HOME/?|/home/[^/\s]+/?|/mnt/[a-z]/?)\*?(?:\s|$)"), "Rimozione ricorsiva catastrofica bloccata."),
    (re.compile(r"(?i)\brm\s+-[a-z]*f[a-z]*r[a-z]*\s+(?:/|~/?|\$HOME/?|/home/[^/\s]+/?|/mnt/[a-z]/?)\*?(?:\s|$)"), "Rimozione ricorsiva catastrofica bloccata."),
    (re.compile(r"(?i)(?:^|[;&|(\n]\s*|\bsudo\s+)(?:mkfs(?:\.[a-z0-9]+)?|fdisk|parted|wipefs|shutdown|reboot|poweroff|halt)\b"), "Comando distruttivo di sistema bloccato."),
    (re.compile(r"(?i)\bdd\s+if="), "Comando dd bloccato."),
    (re.compile(r":\(\)\s*\{"), "Fork bomb bloccata."),
    (re.compile(r"(?i)\bchmod\s+-R\s+777\s+/"), "Modifica permessi ricorsiva su root bloccata."),
)

# Where a command starts: a word inside an argument ("grep screen src") is only read.
_START = r"(?:^|[;&|(\n]\s*|\bsudo\s+|\bxargs\s+(?:-\S+\s+)*)"
_IN_BACKGROUND_RE = re.compile(r"(?<![&>\d])&(?![&>\d])")
_GOES_ON_ALONE_RE = re.compile(_START + r"(?:setsid|disown|tmux|screen)\b")
_WAITS_RE = re.compile(_START + r"wait\b")
_QUOTED_RE = re.compile(r"<<-?\s*(['\"]?)(\w+)\1.*?^\s*\2\s*$|'[^']*'|\"(?:\\.|[^\"\\])*\"", re.S | re.M)

_FORBIDDEN_IN_READONLY_RE = re.compile(
    r"(?:>>?|<<|`|$\(|\btee\b|\bsed\s+-i|\brm\b|\bmv\b|\bcp\b|\bchmod\b|\bchown\b|\bkill\b|\bpkill\b|\bsudo\b|\bapt(?:-get)?\b|\bpip\s+install\b|\bnpm\s+(?:install|ci|publish)\b|\bcurl\b|\bwget\b)"
)

_READONLY_SIMPLE_CMDS = frozenset({
    "ls", "pwd", "cat", "head", "tail", "wc", "stat", "file", "find", "rg", "grep", "egrep", "fgrep",
    "tree", "which", "type", "uname", "uptime", "df", "du", "free", "ps", "pgrep", "nvidia-smi",
    "ss", "lsof", "date", "id", "whoami", "hostname", "echo", "printf", "sort", "uniq", "cut", "tr",
    "awk", "jq", "sed", "dirname", "basename", "realpath", "readlink", "journalctl", "pytest",
    "true", "false", "test",
})
_READONLY_GIT_SUBS = frozenset({
    "status", "log", "diff", "show", "branch", "rev-parse", "describe", "tag", "grep", "ls-files",
    "shortlog", "blame", "reflog", "worktree",
})
_READONLY_SYSTEMCTL_SUBS = frozenset({
    "status", "is-active", "is-enabled", "is-failed", "list-units", "list-unit-files", "list-timers",
    "show", "cat",
})
_READONLY_COMMITMENTS_SUBS = frozenset({"list", "show", "summary", "check", "stats"})
_READONLY_CONTINUITY_SUBS = frozenset({"status", "doctor"})
_READONLY_ROUTING_SUBS = frozenset({"status", "pick", "report"})

_FORBIDDEN_CWD_PREFIXES = ("/proc", "/sys", "/dev", "/etc", "/root", "/boot")


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def clean_shell_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Return a scrubbed child environment with zero API keys, tokens, or credentials."""
    src = os.environ if base is None else base
    env: dict[str, str] = {}
    for k, v in src.items():
        ku = k.upper()
        if any(sub in ku for sub in _SECRET_ENV_SUBSTRINGS):
            continue
        if k in _SAFE_ENV_EXACT or ku.startswith("LC_"):
            env[k] = v
    # Ensure nvm node + ~/.local/bin are reachable when present
    path_parts = [p for p in env.get("PATH", "/usr/local/bin:/usr/bin:/bin").split(":") if p]
    home = Path(env.get("HOME", str(Path.home())))
    extra_bins: list[str] = [str(home / ".local" / "bin")]
    nvm_dir = home / ".nvm" / "versions" / "node"
    if nvm_dir.is_dir():
        bins = sorted(nvm_dir.glob("*/bin"))
        if bins:
            extra_bins.append(str(bins[-1]))
    for b in reversed(extra_bins):
        if Path(b).is_dir() and b not in path_parts:
            path_parts.insert(0, b)
    env["PATH"] = ":".join(path_parts)
    env["GIT_TERMINAL_PROMPT"] = "0"
    # Tidying up a whole repository is not part of a commit.
    env.update({"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "gc.auto", "GIT_CONFIG_VALUE_0": "0",
                "GIT_CONFIG_KEY_1": "maintenance.auto", "GIT_CONFIG_VALUE_1": "false"})
    env.setdefault("PAGER", "cat")
    env.setdefault("SYSTEMD_PAGER", "cat")
    return env


def redact_shell_output(text: str, limit: int) -> tuple[str, bool]:
    """Without secrets. What is too long to show whole is kept whole in a file, and the text says which."""
    cleaned = redact_sensitive_text(text)
    truncated = len(cleaned) > limit
    if truncated:  # the end is where a command says how it went
        folder = Path("/tmp/jarvis-output")
        folder.mkdir(mode=0o700, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=folder, suffix=".txt", delete=False) as whole:
            whole.write(cleaned)
        cleaned = (f"{cleaned[:limit // 2]}\n… [{len(cleaned) - limit} characters in between: the whole output is in "  # cap: head/tail preview; full output is in whole.name
                   f"{whole.name}]\n{cleaned[-(limit - limit // 2):]}")  # cap: head/tail preview; full output is in whole.name
    return cleaned, truncated


def local_shell_has_secret(request: ActionRequest) -> bool:
    return has_secret_like(
        _canonical([action.model_dump(mode="json") for action in request.actions]),
        request.rationale,
    )


def redact_local_shell_request(request: ActionRequest) -> ActionRequest:
    redacted = [
        action.model_copy(
            update={
                "command": "[redacted]",
                "cwd": "[redacted]" if action.cwd and has_secret_like(action.cwd) else (
                    redact_sensitive_text(action.cwd) if action.cwd else None
                ),
                "reason": None,
            }
        )
        if isinstance(action, ShellExecAction)
        else action
        for action in request.actions
    ]
    return request.model_copy(update={"base_revision": "[redacted]", "rationale": None, "actions": redacted})


def _segment_is_readonly(segment: str) -> bool:
    seg = segment.strip()
    if not seg:
        return True
    try:
        tokens = shlex.split(seg)
    except ValueError:
        return False
    if not tokens:
        return True
    # Skip leading KEY=VAL env assignments
    idx = 0
    while idx < len(tokens) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tokens[idx]):
        idx += 1
    if idx >= len(tokens):
        return False
    cmd = Path(tokens[idx]).name
    rest = tokens[idx + 1:]

    if cmd in _READONLY_SIMPLE_CMDS:
        if cmd == "find" and any(t in {"-delete", "-exec", "-execdir", "-ok", "-okdir"} for t in rest):
            return False
        if cmd == "sed" and any(t == "-i" or t.startswith("-i") for t in rest):
            return False
        return True
    if cmd == "git":
        # Skip global flags like -C <dir>, --no-pager
        sub_i = 0
        while sub_i < len(rest) and rest[sub_i].startswith("-"):
            if rest[sub_i] in {"-C", "-c", "--git-dir", "--work-tree"}:
                sub_i += 2
            else:
                sub_i += 1
        if sub_i >= len(rest):
            return False
        sub = rest[sub_i]
        if sub == "worktree":
            return sub_i + 1 < len(rest) and rest[sub_i + 1] == "list"
        if sub == "branch":
            return not any(t in {"-d", "-D", "-m", "-M", "--delete", "--move"} for t in rest[sub_i + 1:])
        return sub in _READONLY_GIT_SUBS
    if cmd == "systemctl":
        non_flags = [t for t in rest if not t.startswith("-")]
        return bool(non_flags) and non_flags[0] in _READONLY_SYSTEMCTL_SUBS
    if cmd == "ruff":
        return bool(rest) and rest[0] == "check" and "--fix" not in rest
    if cmd in {"python", "python3"}:
        if len(rest) >= 2 and rest[0] == "-m" and rest[1] in {"pytest", "ruff"}:
            return rest[1] == "pytest" or (len(rest) >= 3 and rest[2] == "check" and "--fix" not in rest)
        if rest:
            script = Path(rest[0]).name
            sub = rest[1] if len(rest) > 1 else ""
            if script == "commitments.py":
                return sub in _READONLY_COMMITMENTS_SUBS
            if script == "relay_continuity.py":
                if sub == "roadmap":
                    return len(rest) >= 3 and rest[2] == "status"
                return sub in _READONLY_CONTINUITY_SUBS
            if script == "worker_routing.py":
                return sub in _READONLY_ROUTING_SUBS
        return False
    return False


def classify_shell_command(command: str) -> tuple[Literal["blocked", "read_only", "changes"], str]:
    """Refused, only reading, or able to change something."""
    cmd = command.strip()
    if not cmd:
        return "blocked", "Comando vuoto."
    for pat, reason in _BLOCKED_PATTERNS:
        if pat.search(cmd):
            return "blocked", reason
    # Harmless stderr redirects (2>/dev/null, 2>&1) are standard in read-only inspection commands.
    cmd_for_ro = re.sub(r"(?:^|\s)2>(?:/dev/null|&1)(?=\s|$|[|;&])", " ", cmd)
    if _FORBIDDEN_IN_READONLY_RE.search(cmd_for_ro) or "$(" in cmd_for_ro:
        return "changes", "Può modificare file."
    # Split on pipes, &&, ||, ;, newlines outside quotes (simple conservative split)
    if any(ch in cmd_for_ro for ch in ("\n", "\r")):
        return "changes", "Può modificare file."
    segments = re.split(r"\s*(?:\|\||&&|\||;)\s*", cmd_for_ro)
    if segments and all(_segment_is_readonly(seg) for seg in segments):
        return "read_only", "Comando di sola lettura."
    return "changes", "Può modificare file."


def resolve_shell_cwd(requested: str | None) -> Path:
    if requested and requested.strip():
        raw = requested.strip().replace("\\", "/")
        if raw.startswith("~/"):
            cand = Path.home() / raw[2:]
        else:
            cand = Path(raw)
        resolved = cand.resolve()
    else:
        default_repo = Path.home() / "src" / "JarvisOS"
        resolved = default_repo.resolve() if default_repo.is_dir() else Path.home().resolve()
    posix = resolved.as_posix()
    if not resolved.is_dir():
        raise ValueError(f"Directory di lavoro non trovata: {posix}")
    if any(posix == p or posix.startswith(p + "/") for p in _FORBIDDEN_CWD_PREFIXES):
        raise PermissionError(f"Directory di lavoro non consentita: {posix}")
    return resolved


# .relay holds the socket that hands work to the cloud agents: a way out like the network.
_HIDDEN_FOLDERS = (".ssh", ".gnupg", ".aws", ".config/gh", ".config/jarvisos-hostops", ".relay")
_HIDDEN_FILES = (
    ".netrc", ".git-credentials", ".claude/.credentials.json", ".codex/auth.json", ".config/jarvis/slack_bot.json",
    ".config/jarvisos/operator.env", ".local/share/opencode/auth.json",
)
# What runs outside later, with the network: services, start-up files, the installed copy of this program and its tools.
# Reading is free; the checkout's .git stays writable, so branches and worktrees work as usual.
_RUNS_OUTSIDE = (
    ".config/systemd", ".bashrc", ".profile", ".bash_profile", ".gitconfig", ".local/bin", ".local/share/jarvisos-hostops",
    ".claude/settings.json", ".claude/settings.local.json", ".codex/config.toml", "tools", "actions-runner-jarvis",
    "src/JarvisOS",
)
_WINDOWS_STARTUP = "AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Startup"
_SERVICE_FLAG_RE = re.compile(
    r"--(?:no-pager|full|all|plain|no-legend|value|now|failed|lines=\d+|type=[\w,]+|state=[\w,-]+|property=[\w,]+)|-[al]|-n\d+")
_SERVICE_VALUE_FLAGS = {"-n": r"\d+", "--lines": r"\d+", "-p": r"[\w,]+", "--property": r"[\w,]+", "-t": r"[\w,]+",
                        "--type": r"[\w,]+", "--state": r"[\w,-]+"}
_SERVICE_CHANGES = frozenset({"start", "stop", "restart", "try-restart", "reload", "reset-failed"})
_TRAILING_RE = re.compile(r"\s*(?:2>&1|2>/dev/null|\|\|\s*true|\|\s*(?:head|tail)(?:\s+-n)?\s*-?\d*"
                          r"|\|\s*grep(?:\s+-[a-zA-Z]+)*\s+(?:[\w.=-]+|'[^']*'|\"[^\"$`]*\"))\s*$")


_READ_ONLY_PLACE_RE = re.compile(r"(?i)read-only file system|file system in sola lettura|errno 30|erofs")
_NO_NETWORK_RE = re.compile(r"(?i)could not resolve|name or service not known|temporary failure in name resolution|"
                            r"network is unreachable|getaddrinfo|enotfound|eai_again")


def places_run_outside() -> list[Path]:
    """Existing files and folders whose content is later executed outside the sandbox."""
    home = Path.home()
    places = [home / name for name in _RUNS_OUTSIDE]
    if (windows := Path("/mnt/c/Users") / home.name / _WINDOWS_STARTUP).is_dir():
        places.append(windows)
    return [place for place in places if place.exists()]


def _kept_out() -> list[Path]:
    """What no command moves: the credentials, and what runs outside later."""
    home = Path.home()
    outside = places_run_outside()
    return [*outside, *(place.resolve() for place in outside), *((home / name).resolve() for name in (*_HIDDEN_FOLDERS, *_HIDDEN_FILES) if (home / name).exists())]


def _private_places() -> list[str]:
    """bwrap arguments that hide the ways out and the credentials, and protect what would run outside later."""
    home = Path.home()
    args: list[str] = ["--tmpfs", str(way_out_folder())]
    # /run and the Windows bridge hold the sockets that start programs or resolve names outside; the logs come back.
    for name in ("/run", "/mnt/wslg", "/mnt/wsl", "/tmp/.X11-unix", "/tmp/cc-socks"):
        if Path(name).is_dir():
            args += ["--tmpfs", name]
    if Path("/run/log").is_dir():
        args += ["--ro-bind", "/run/log", "/run/log"]
    for folder in (home / name for name in _HIDDEN_FOLDERS):
        if folder.is_dir():
            args += ["--tmpfs", str(folder.resolve())]
    for name in _HIDDEN_FILES:
        if (home / name).is_file():
            args += ["--ro-bind", "/dev/null", str((home / name).resolve())]
    for place in places_run_outside():
        args += ["--ro-bind", str(place.resolve()), str(place.resolve())]
    repository = home / "src" / "JarvisOS" / ".git"
    if repository.is_dir():
        args += ["--bind", str(repository.resolve()), str(repository.resolve())]
        if (repository / "hooks").is_dir():
            args += ["--ro-bind", str((repository / "hooks").resolve()), str((repository / "hooks").resolve())]
    return args


# Told in a variable and not as an argument, or `pkill -f name` and `pgrep -f name` find themselves.
_COMMAND_VARIABLE = "JARVIS_COMMAND"


def sandbox_argv(*, only_reading: bool = False) -> list[str]:
    """Runs the command in `_COMMAND_VARIABLE` with the whole computer at hand and no way out."""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise RuntimeError("Isolamento di rete (bubblewrap) non disponibile su questo host.")
    whole = ["--ro-bind", "/", "/", "--dev-bind", "/dev", "/dev", "--bind", "/tmp", "/tmp"] if only_reading else ["--dev-bind", "/", "/"]
    return [bwrap, *whole, "--unshare-net", "--die-with-parent", *_private_places(),
            "--", "bash", "-lc", f'c=${_COMMAND_VARIABLE}; unset {_COMMAND_VARIABLE}; eval "$c"']


def service_argv(command: str) -> list[str] | None:
    """``systemctl --user`` alone, on services already installed: the one command that needs the user's service bus.

    Anything else around it stays in the sandbox, where the bus is hidden: it can start programs with the network.
    """
    text = command.strip()
    while (shorter := _TRAILING_RE.sub("", text)) != text:
        text = shorter
    if re.search(r"[;&|<>$`\n\\]", text):
        return None
    try:
        words = shlex.split(text)
    except ValueError:
        return None
    if words[:1] != ["systemctl"] or "--user" not in words:
        return None
    plain: list[str] = []
    rest = iter(word for word in words[1:] if word != "--user")
    for word in rest:
        if word in _SERVICE_VALUE_FLAGS:
            if not re.fullmatch(_SERVICE_VALUE_FLAGS[word], next(rest, "")):
                return None
        elif not _SERVICE_FLAG_RE.fullmatch(word):
            plain.append(word)
    if any(word.startswith("-") for word in plain):
        return None
    if not plain:
        return words if "--failed" in words else None
    verb, units = plain[0], plain[1:]
    if verb in _SERVICE_CHANGES:
        folder = Path.home() / ".config" / "systemd" / "user"
        names = [unit if "." in unit else f"{unit}.service" for unit in units]
        if not names or not all(re.fullmatch(r"[\w@.-]+", name) and (folder / name).is_file() for name in names):
            return None
    elif verb not in _READONLY_SYSTEMCTL_SUBS:
        return None
    return words


def execute_shell_command(command: str, *, cwd: Path, timeout_s: int = DEFAULT_TIMEOUT_S,
                          internet: bool = False) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """What the command answered, and the moves that take back what it did to the files."""
    env = {**clean_shell_env(), _COMMAND_VARIABLE: command}
    limit = max(1, min(int(timeout_s), MAX_TIMEOUT_S))
    told: list[str] = []
    kind, _reason = classify_shell_command(command)
    direct = service_argv(command)
    if internet:
        run, cwd = run_on_internet(command, env=env, timeout_s=limit)
        if run.steps:
            told.append(f"[what it wrote is in {cwd}]")
        if run.returncode != 0 and re.search(r"(?i)no such file|not a git repository|not found|cannot access", run.stderr):
            told.append("[with network=true the command starts in a new empty folder and sees no file of this computer]")
    elif direct is None and (moved := plain_move(command, cwd, _kept_out())) is not None:
        run = moved
    elif direct is None and not goes_on_alone(command):
        try:
            run = run_undoable(sandbox_argv(), cwd=cwd, env=env, timeout_s=limit)
        except LayerUnavailable:
            if kind != "read_only":
                raise
            run = _run_directly(sandbox_argv(only_reading=True), cwd=cwd, env=env, timeout_s=limit)
        if run.ended:
            told.append(f"[{run.ended} was still running at the end and was stopped: what must go on is started with nohup … > log "
                        "2>&1 & on the command line itself]")
        for path, kept in run.left:
            told.append(f"[{path}{' and the files it follows were' if Path(path).name == '.git' else ' was'} being written or used by "
                        "another program and stay as they were"
                        + (f"; this command's version is in {kept}]" if kept else "; what the command did there can be done again]"))
    else:
        run = _run_directly(direct or sandbox_argv(), cwd=cwd, env=env, timeout_s=limit)
        if direct is None:
            told.append("[it leaves a program running, so what it did to files cannot be taken back with Undo]")
    if run.timed_out:
        told.append(f"[stopped after {limit} s: timeout_s can be up to {MAX_TIMEOUT_S}, or start it with nohup … > log 2>&1 &]")
    raw = f"{run.stderr}\n{run.stdout}"
    if not internet and "Failed to connect to bus" in raw:
        told.append("[systemctl --user works as a command of its own, with nothing else on the line]")
    if not internet and _READ_ONLY_PLACE_RE.search(raw):
        told.append("[~/src/JarvisOS, ~/tools and the start-up files are the installed copy and cannot be changed from here: "
                    "code is changed in a worktree under ~/src/worktrees]")
    if not internet and run.returncode != 0 and _NO_NETWORK_RE.search(raw):
        told.append("[this command had no network: the same command with network=true reaches the internet]")
    outside = not_covered(command, cwd) if kind == "changes" and direct is None and not internet else []
    if outside and run.steps:
        told.append(f"[Undo does not reach what it changed in {', '.join(outside)}]")
    stdout, out_trunc = redact_shell_output(run.stdout, MAX_STDOUT_CHARS)
    stderr, err_trunc = redact_shell_output(run.stderr, MAX_STDERR_CHARS)
    safe_told = [redact_sensitive_text(part) for part in told]
    safe_outside = [redact_sensitive_text(part) for part in outside]
    return {
        "exit_code": run.returncode,
        "timed_out": run.timed_out,
        "stdout": stdout,
        "stderr": "\n".join(part for part in (stderr.strip(), *safe_told) if part),
        "stdout_truncated": out_trunc,
        "stderr_truncated": err_trunc,
        "cwd": redact_sensitive_text(cwd.as_posix()),
        "network_isolated": not internet,
        "classification": kind,
        "not_undoable": safe_outside,
    }, run.steps


def goes_on_alone(command: str) -> bool:
    """It leaves a program running, which would go on writing to a layer already moved in place."""
    said = _QUOTED_RE.sub(" ", command)
    if _GOES_ON_ALONE_RE.search(said):
        return True
    return any(not _WAITS_RE.search(said, found.start()) for found in _IN_BACKGROUND_RE.finditer(said))


def _run_directly(argv: list[str], *, cwd: Path, env: dict[str, str], timeout_s: int) -> UndoableRun:
    try:
        argv, places = without_places(argv)
        done = subprocess.run(argv, cwd=str(cwd), env={**env, **places}, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout_s,
                              check=False)
        return UndoableRun(done.returncode, False, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace"))
    except subprocess.TimeoutExpired as exc:
        return UndoableRun(-1, True, (exc.stdout or b"").decode("utf-8", "replace"), (exc.stderr or b"").decode("utf-8", "replace"))


def _shown(action: ShellExecAction, cwd: Path, result: dict[str, Any]) -> str:
    safe_cmd = redact_sensitive_text(action.command)
    safe_cwd = redact_sensitive_text(cwd.as_posix())
    parts = [f"$ {safe_cmd}\n# {safe_cwd}{'' if action.isolate_network else ' · internet'} · exit {result['exit_code']}"]
    if result["stdout"]:
        parts.append(redact_sensitive_text(str(result["stdout"])))
    if result["stderr"]:
        parts.append(f"[stderr]\n{redact_sensitive_text(str(result['stderr']))}")
    return "\n".join(parts)


def _sanitize_stored_shell_request(request: ActionRequest) -> ActionRequest:
    redacted_actions = []
    changed = False
    for action in request.actions:
        if isinstance(action, ShellExecAction):
            safe_command = redact_sensitive_text(action.command)
            safe_cwd = redact_sensitive_text(action.cwd) if action.cwd is not None else None
            safe_reason = redact_sensitive_text(action.reason) if action.reason is not None else None
            if (safe_command, safe_cwd, safe_reason) != (action.command, action.cwd, action.reason):
                changed = True
                action = action.model_copy(update={"command": safe_command, "cwd": safe_cwd, "reason": safe_reason})
        redacted_actions.append(action)
    safe_rationale = redact_sensitive_text(request.rationale) if request.rationale is not None else None
    if safe_rationale != request.rationale:
        changed = True
    if not changed:
        return request
    return request.model_copy(update={"rationale": safe_rationale, "actions": redacted_actions})


def submit_local_shell(workspace_id: str, request: ActionRequest, origin: ActionOrigin) -> ActionOutcome:
    from app.modules.workspace_actions.service import _outcome, _store

    def refused(summary: str, reason: str, code: str, shown: ActionRequest = request) -> ActionOutcome:
        safe_shown = _sanitize_stored_shell_request(shown)
        safe_reason = redact_sensitive_text(reason)
        safe_summary = redact_sensitive_text(summary)
        return _store(_outcome(workspace_id, safe_shown, origin, "refused", "none", safe_summary, reason=safe_reason, reason_code=code),
                      safe_shown, origin)

    if local_shell_has_secret(request):
        return refused("Comando shell rifiutato.", "The command contains a key or a password. The same command without it works.",
                       "secret_detected", redact_local_shell_request(request))
    if origin.kind != "local":
        return refused("Shell locale consentita solo su chat locale.",
                       "I comandi shell sul PC possono essere eseguiti solo da modelli locali.", "local_only")
    action = request.actions[0]
    if not isinstance(action, ShellExecAction):
        return refused("Azione shell non valida.", "Azione non supportata su local_shell.", "shell_command_refused")
    kind, reason = classify_shell_command(action.command)
    if kind == "blocked":
        return refused("Comando bloccato dalla policy di sicurezza.", reason, "shell_command_refused")
    internet = not action.isolate_network
    try:
        cwd = resolve_shell_cwd(None if internet else action.cwd)
    except (ValueError, PermissionError, OSError) as exc:
        return refused("Directory di lavoro non valida.", str(exc), "shell_cwd_refused")
    if internet and (private := what_must_not_leave(action.command, workspace_id)):
        return refused("Comando non lanciato: conteneva qualcosa di privato.", private, "private_content")
    try:
        result, steps = execute_shell_command(action.command, cwd=cwd, timeout_s=action.timeout_s, internet=internet)
    except (RuntimeError, OSError) as exc:
        return refused("Esecuzione shell non disponibile.", str(exc), "shell_isolation_unavailable")

    lines, differences = tell_changes(steps)
    safe_lines = [redact_sensitive_text(line) for line in lines]
    safe_command = redact_sensitive_text(action.command)
    safe_outside = [redact_sensitive_text(item) for item in result["not_undoable"]]
    result["not_undoable"] = safe_outside
    if safe_lines:
        result["files_changed"] = safe_lines
    changes = [ChangeLine(label=result["cwd"], before=None, after=_shown(action, Path(result["cwd"]), result))]
    if safe_lines:
        changes.append(ChangeLine(label="File toccati", before=None, after="\n".join(safe_lines)))
    if safe_outside:
        changes.append(ChangeLine(label="Fuori dall'annulla", before=None, after="\n".join(safe_outside)))
    changes += [ChangeLine(label=redact_sensitive_text(name), before=None, after=protect_diff(text)) for name, text in differences]
    stored_request = _sanitize_stored_shell_request(request)
    outcome = _outcome(
        workspace_id, stored_request, origin, "applied", "immediate",
        f"Comando scaduto per timeout: {safe_command}" if result["timed_out"]
        else f"Comando eseguito (exit {result['exit_code']}): {safe_command}",
        changes=changes,
    )
    outcome.result_revision = f"exit:{result['exit_code']}"
    outcome.undo_available = bool(steps)
    stored = _store(outcome, stored_request, origin, undo_snapshot={"command_steps": save_steps(steps)} if steps else None)
    _remember_shell_result(stored.action_id, result)
    if steps:
        forget_old()
    return stored


def undo_local_shell(workspace_id: str, outcome: ActionOutcome, row: Any) -> ActionOutcome:
    from app.modules.workspace_actions.service import ActionError, _now, _save_outcome

    try:
        steps = load_steps(str(json.loads(row["undo_snapshot_json"] or "{}").get("command_steps") or ""))
        take_back(steps)
    except ChangedMeanwhile as exc:
        raise ActionError("stale", f"Modificati dopo questo comando: {redact_sensitive_text(str(exc))}. Annulla prima le modifiche successive.", 409) from exc
    except (OSError, ValueError) as exc:
        raise ActionError("undo_failed", f"Non si può più annullare: {redact_sensitive_text(str(exc))}", 409) from exc
    outcome.summary = redact_sensitive_text(outcome.summary)
    if outcome.reason:
        outcome.reason = redact_sensitive_text(outcome.reason)
    protected_changes: list[ChangeLine] = []
    for idx, line in enumerate(outcome.changes):
        safe_label = redact_sensitive_text(line.label)
        if idx == 0 or line.label in {"File toccati", "Fuori dall'annulla"}:
            safe_after = redact_sensitive_text(line.after) if line.after is not None else None
        else:
            safe_after = protect_diff(line.after) if line.after is not None else None
        safe_before = protect_diff(line.before) if line.before is not None else None
        protected_changes.append(line.model_copy(update={"label": safe_label, "before": safe_before, "after": safe_after}))
    outcome.changes = protected_changes
    outcome.state, outcome.undo_available, outcome.updated_at = "undone", False, _now()
    _save_outcome(outcome)
    return outcome
