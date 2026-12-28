"""Local PC shell execution actions (``surface="local_shell"``) with 3-tier safety, secret scrubbing, and network isolation.

- ``read_only`` commands (git status/log/diff, systemctl --user status/is-active, journalctl --user,
  ls, rg, grep, ps, nvidia-smi, pytest, ruff, commitments.py read subcommands, etc.) run immediately.
- ``confirm`` commands (service start/stop/restart, git mutations, builds, arbitrary scripts) run at once too. When
  the user asked the chat to ask first, they run with the whole disk read only: what only reads just answers, and what
  tries to write changes nothing and then waits for the click.
- ``irreversible`` commands (recursive removal, git reset --hard, ...) and commands that need the internet always wait
  for the user's click.
- ``blocked`` commands (credential paths, secret env dumps, catastrophic destructive ops, curl|sh)
  are ALWAYS refused even with session bypass ON.
- The one real barrier is the way out: every command runs with no network, without the user's service bus and the
  Windows bridge (either would start a program outside, with the network) and with credentials hidden. Files, git, GPU,
  logs and builds work as usual. ``systemctl --user`` on its own runs outside, on services already installed.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from app.core.database import open_sqlite_connection
from app.modules.ai.sensitivity import deterministic_floor_trigger
from app.modules.workspace_actions.models import (
    ActionOrigin,
    ActionOutcome,
    ActionRequest,
    ChangeLine,
    ShellExecAction,
)

MAX_STDOUT_CHARS = 10_000
MAX_STDERR_CHARS = 8_000
DEFAULT_TIMEOUT_S = 30
MAX_TIMEOUT_S = 120
_LAST_SHELL_RESULTS: dict[str, dict[str, Any]] = {}


def _remember_shell_result(action_id: str, payload: dict[str, Any]) -> None:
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

_BLOCKED_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(?:^|[\s'\"/])(?:\.ssh|\.gnupg|\.aws|\.netrc|\.config/gh)(?:/|\b)"), "Accesso a credenziali di sistema bloccato."),
    (re.compile(r"(?i)/etc/shadow\b"), "Accesso a file di sistema sensibili bloccato."),
    (re.compile(r"(?i)(?:^|[\s;|&])(?:printenv|export\s+-p)\b"), "Dump delle variabili d'ambiente bloccato."),
    (re.compile(r"(?i)(?:^|[;&|]\s*)env(?:\s*$|\s*[;&|])"), "Dump delle variabili d'ambiente bloccato."),
    (re.compile(r"(?i)/proc/\d+/environ\b"), "Lettura environ di processi bloccata."),
    (re.compile(r"(?i)\brm\s+-[a-z]*r[a-z]*f[a-z]*\s+(?:/|~/?|\$HOME/?|/home/[^/\s]+/?|/mnt/[a-z]/?)\*?(?:\s|$)"), "Rimozione ricorsiva catastrofica bloccata."),
    (re.compile(r"(?i)\brm\s+-[a-z]*f[a-z]*r[a-z]*\s+(?:/|~/?|\$HOME/?|/home/[^/\s]+/?|/mnt/[a-z]/?)\*?(?:\s|$)"), "Rimozione ricorsiva catastrofica bloccata."),
    (re.compile(r"(?i)(?:^|[;&|(\n]\s*|\bsudo\s+)(?:mkfs(?:\.[a-z0-9]+)?|fdisk|parted|wipefs|shutdown|reboot|poweroff|halt)\b"), "Comando distruttivo di sistema bloccato."),
    (re.compile(r"(?i)\bdd\s+if="), "Comando dd bloccato."),
    (re.compile(r":\(\)\s*\{"), "Fork bomb bloccata."),
    (re.compile(r"(?i)\b(?:curl|wget)\b[^|\n]*\|\s*(?:ba|z|da)?sh\b"), "Esecuzione remota piped verso shell bloccata."),
    (re.compile(r"(?i)\bchmod\s+-R\s+777\s+/"), "Modifica permessi ricorsiva su root bloccata."),
)

# Where a command starts: a word inside an argument ("grep truncate src") is only read.
_START = r"(?:^|[;&|(\n]\s*|\bsudo\s+|\bxargs\s+(?:-\S+\s+)*)"
_IRREVERSIBLE_RE = re.compile(
    _START + r"(?:rm\s+(?:-\S+\s+)*-(?:[a-zA-Z]*[rR]|-recursive)|find\b[^|;&]*\s-delete\b|(?:shred|truncate)\b"
    r"|git\b[^|;&]*\s(?:reset\s+--hard|clean\s+-(?!\S*n)|checkout\s+(?:\S+\s+)?--\s|restore\s|branch\s+-D"
    r"|stash\s+(?:drop|clear)))"
)
_ONLY_TEMPORARY_RE = re.compile(r"rm\s+-[rRf]+(?:\s+/tmp/(?!\S*\.\.)[\w./-]+)+")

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
    env.setdefault("PAGER", "cat")
    env.setdefault("SYSTEMD_PAGER", "cat")
    return env


def redact_shell_output(text: str, limit: int) -> tuple[str, bool]:
    """Scrub secret-like tokens and cap length for safe return to model and SQLite."""
    cleaned = text
    for pat in _SECRET_OUTPUT_PATTERNS:
        cleaned = pat.sub("[redacted]", cleaned)
    truncated = len(cleaned) > limit
    if truncated:  # the end is where a command says how it went
        left_out = len(cleaned) - limit
        cleaned = (f"{cleaned[:limit // 2]}\n… [{left_out} caratteri tolti qui in mezzo: per leggerli filtra o chiedi "
                   f"meno righe con grep, sed -n o tail]\n{cleaned[-(limit - limit // 2):]}")
    return cleaned, truncated


def local_shell_has_secret(request: ActionRequest) -> bool:
    trigger = deterministic_floor_trigger(
        "\n".join(
            part
            for part in (
                _canonical([action.model_dump(mode="json") for action in request.actions]),
                request.rationale,
            )
            if part
        )
    )
    return bool(trigger and trigger[0] == "S4")


def redact_local_shell_request(request: ActionRequest) -> ActionRequest:
    redacted = [
        action.model_copy(update={"command": "[redacted]", "reason": None})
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


def classify_shell_command(command: str) -> tuple[Literal["blocked", "read_only", "confirm", "irreversible"], str]:
    """Blocked, read_only (immediate), confirm (immediate unless the user wants to be asked) or irreversible (asked)."""
    cmd = command.strip()
    if not cmd:
        return "blocked", "Comando vuoto."
    for pat, reason in _BLOCKED_PATTERNS:
        if pat.search(cmd):
            return "blocked", reason
    if _IRREVERSIBLE_RE.search(cmd) and not _ONLY_TEMPORARY_RE.fullmatch(cmd):
        return "irreversible", "Comando che non si può annullare."
    # Harmless stderr redirects (2>/dev/null, 2>&1) are standard in read-only inspection commands.
    cmd_for_ro = re.sub(r"(?:^|\s)2>(?:/dev/null|&1)(?=\s|$|[|;&])", " ", cmd)
    if _FORBIDDEN_IN_READONLY_RE.search(cmd_for_ro) or "$(" in cmd_for_ro:
        return "confirm", "Comando potenzialmente mutativo o con redirezione."
    # Split on pipes, &&, ||, ;, newlines outside quotes (simple conservative split)
    if any(ch in cmd_for_ro for ch in ("\n", "\r")):
        return "confirm", "Comando multi-riga: richiede conferma o bypass."
    segments = re.split(r"\s*(?:\|\||&&|\||;)\s*", cmd_for_ro)
    if segments and all(_segment_is_readonly(seg) for seg in segments):
        return "read_only", "Comando di sola lettura."
    return "confirm", "Comando operativo/mutativo."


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


def places_run_outside() -> list[Path]:
    """Existing files and folders whose content is later executed outside the sandbox."""
    home = Path.home()
    places = [home / name for name in _RUNS_OUTSIDE]
    if (windows := Path("/mnt/c/Users") / home.name / _WINDOWS_STARTUP).is_dir():
        places.append(windows)
    return [place for place in places if place.exists()]


def _private_places(*, read_only: bool = False) -> list[str]:
    """bwrap arguments that hide the ways out and the credentials, and protect what would run outside later."""
    home = Path.home()
    args: list[str] = []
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
    if read_only:
        return args
    for place in places_run_outside():
        args += ["--ro-bind", str(place.resolve()), str(place.resolve())]
    repository = home / "src" / "JarvisOS" / ".git"
    if repository.is_dir():
        args += ["--bind", str(repository.resolve()), str(repository.resolve())]
        if (repository / "hooks").is_dir():
            args += ["--ro-bind", str((repository / "hooks").resolve()), str((repository / "hooks").resolve())]
    return args


def sandbox_argv(command: str, *, read_only: bool = False) -> list[str]:
    """The command with the whole computer at hand and no way out; ``read_only`` lets it look at everything and change nothing."""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise RuntimeError("Isolamento di rete (bubblewrap) non disponibile su questo host.")
    if read_only:
        # Its own process numbers, under the real /proc: it sees what runs and cannot stop it, and nothing outlives it.
        # Temporary files go to memory.
        return [bwrap, "--ro-bind", "/", "/", "--dev-bind", "/dev", "/dev", "--tmpfs", "/dev/shm", "--unshare-net",
                "--unshare-pid", "--unshare-ipc", "--die-with-parent", *_private_places(read_only=True),
                "--setenv", "TMPDIR", "/dev/shm", "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
                "--setenv", "GIT_OPTIONAL_LOCKS", "0", "--", "bash", "-lc", command]
    return [bwrap, "--dev-bind", "/", "/", "--unshare-net", "--die-with-parent", *_private_places(),
            "--", "bash", "-lc", command]


_TRIED_TO_WRITE_RE = re.compile(
    r"read-only file system|file system in sola lettura|errno 30|erofs|readonly database|unable to open database file",
    re.I)
_STOPS_A_PROCESS_RE = re.compile(_START + r"(?:kill|pkill|killall|renice|skill)\b")
_CHANGES_RE = re.compile(
    _START + r"(?:(?:do|then|else)\s+)?(?:mkdir|touch|rm|rmdir|mv|cp|ln|tee|install|rsync|chmod|chown|make|pip3?|npm|sed\s+(?:-\S+\s+)*-\S*i"
    r"|git\b[^|;&]*\s(?:add|commit|push|pull|merge|rebase|checkout|switch|stash|fetch|cherry-pick|revert|tag\s+\S|worktree\s+(?:add|remove)))\b"
    r"|(?<![0-9&=<-])>>?\s*(?!/dev/null|&|=)[\w./~$\"'-]")
_SILENT_RE = re.compile(r"2>\s*/dev/null|&>|>\s*/dev/null\s+2>&1|\|\|\s*(?:true|:)")


def hides_a_refused_change(command: str) -> bool:
    """It means to change something and would keep quiet about not having managed: it is asked about, not tried."""
    return _SILENT_RE.search(command) is not None and _CHANGES_RE.search(command) is not None


def tried_to_change(result: dict[str, Any]) -> bool:
    """A command run with the disk read only that met it: what it wanted to do needs the user's click."""
    return result.get("met_read_only_disk") is True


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


def execute_shell_command(
    command: str,
    *,
    cwd: Path,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    isolate_network: bool = True,
    read_only: bool = False,
) -> dict[str, Any]:
    """Execute a validated command with scrubbed env, optional network namespace isolation, and capped output."""
    env = clean_shell_env()
    clamped_timeout = max(1, min(int(timeout_s), MAX_TIMEOUT_S))
    argv: list[str]
    net_isolated = False
    if read_only:
        argv = sandbox_argv(command, read_only=True)
        net_isolated = True
    elif isolate_network:
        argv = service_argv(command) or sandbox_argv(command)
        net_isolated = True
    else:
        argv = ["bash", "-lc", command]

    try:
        proc = subprocess.run(
            argv,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=clamped_timeout,
            check=False,
        )
        timed_out = False
        exit_code = proc.returncode
        raw_out = proc.stdout or ""
        raw_err = proc.stderr or ""
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        exit_code = -1
        raw_out = (exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""))
        raw_err = (exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or ""))
        raw_err = (raw_err + f"\n[timeout dopo {clamped_timeout}s]").strip()

    met_read_only_disk = read_only and _TRIED_TO_WRITE_RE.search(f"{raw_err}\n{raw_out}") is not None
    if read_only and "lookup self" in f"{raw_err}{raw_out}":
        raw_err += "\n[ps va lanciato da solo, senza altri comandi sulla stessa riga]"
    if net_isolated and "Failed to connect to bus" in raw_err:
        raw_err += "\n[systemctl --user va lanciato da solo, senza altri comandi sulla stessa riga]"
    stdout, out_trunc = redact_shell_output(raw_out, MAX_STDOUT_CHARS)
    stderr, err_trunc = redact_shell_output(raw_err, MAX_STDERR_CHARS)
    return {
        "exit_code": exit_code,
        "timed_out": timed_out,
        "stdout": stdout,
        "stderr": stderr,
        "stdout_truncated": out_trunc,
        "stderr_truncated": err_trunc,
        "cwd": cwd.as_posix(),
        "network_isolated": net_isolated,
        "met_read_only_disk": met_read_only_disk,
    }


def _format_preview(action: ShellExecAction, cwd: Path, result: dict[str, Any] | None = None) -> str:
    header = f"$ {action.command}\n# cwd: {cwd.as_posix()}" + ("" if action.isolate_network else " · usa internet")
    if result is None:
        return header
    parts = [header, f"# exit_code: {result['exit_code']}"]
    if result["stdout"]:
        parts.append(result["stdout"][:4000])
    if result["stderr"]:
        parts.append(f"[stderr]\n{result['stderr'][:1500]}")
    return "\n".join(parts)


def submit_local_shell(workspace_id: str, request: ActionRequest, origin: ActionOrigin) -> ActionOutcome:
    from app.modules.workspace_actions.service import _outcome, _store

    if local_shell_has_secret(request):
        redacted = redact_local_shell_request(request)
        return _store(
            _outcome(
                workspace_id, redacted, origin, "refused", "none",
                "Comando shell rifiutato.",
                reason="Rilevato contenuto sensibile o segreto (S4).",
                reason_code="secret_detected",
            ),
            redacted, origin,
        )

    if origin.kind != "local":
        return _store(
            _outcome(
                workspace_id, request, origin, "refused", "none",
                "Shell locale consentita solo su chat locale.",
                reason="I comandi shell sul PC possono essere eseguiti solo da modelli locali.",
                reason_code="local_only",
            ),
            request, origin,
        )

    action = request.actions[0]
    if not isinstance(action, ShellExecAction):
        return _store(
            _outcome(
                workspace_id, request, origin, "refused", "none",
                "Azione shell non valida.",
                reason="Azione non supportata su local_shell.",
                reason_code="shell_command_refused",
            ),
            request, origin,
        )

    kind, reason = classify_shell_command(action.command)
    if kind == "blocked":
        return _store(
            _outcome(
                workspace_id, request, origin, "refused", "none",
                "Comando bloccato dalla policy di sicurezza.",
                reason=reason,
                reason_code="shell_command_refused",
            ),
            request, origin,
        )

    try:
        cwd = resolve_shell_cwd(action.cwd)
    except (ValueError, PermissionError, OSError) as exc:
        return _store(
            _outcome(
                workspace_id, request, origin, "refused", "none",
                "Directory di lavoro non valida.",
                reason=str(exc),
                reason_code="shell_cwd_refused",
            ),
            request, origin,
        )

    # What leaves the computer and what cannot be undone wait for the user; the rest is as free as the user set it.
    immediate = action.isolate_network and (kind == "read_only" or (kind == "confirm" and action.bypass_confirm))
    looks_first = (action.isolate_network and kind == "confirm" and not action.bypass_confirm
                   and service_argv(action.command) is None and not _STOPS_A_PROCESS_RE.search(action.command)
                   and not hides_a_refused_change(action.command))
    exec_result: dict[str, Any] | None = None
    if immediate or looks_first:
        try:
            exec_result = execute_shell_command(
                action.command,
                cwd=cwd,
                timeout_s=action.timeout_s,
                isolate_network=action.isolate_network,
                read_only=looks_first,
            )
        except RuntimeError as exc:
            if not looks_first:
                return _store(
                    _outcome(
                        workspace_id, request, origin, "refused", "none",
                        "Esecuzione shell non disponibile.",
                        reason=str(exc),
                        reason_code="shell_isolation_unavailable",
                    ),
                    request, origin,
                )
    if exec_result is not None and not (looks_first and tried_to_change(exec_result)):
        if looks_first:
            exec_result["disk"] = "read only: this command changed nothing"
        summary = (
            f"Comando eseguito{' a disco in sola lettura' if looks_first else ''} (exit {exec_result['exit_code']}): {action.command[:100]}"
            if not exec_result["timed_out"]
            else f"Comando scaduto per timeout: {action.command[:100]}"
        )
        changes = [ChangeLine(label=cwd.as_posix(), before=None, after=_format_preview(action, cwd, exec_result))]
        outcome = _outcome(
            workspace_id, request, origin, "applied", "immediate",
            summary,
            changes=changes,
        )
        outcome.result_revision = f"exit:{exec_result['exit_code']}"
        outcome.undo_available = False
        stored = _store(outcome, request, origin)
        _remember_shell_result(stored.action_id, {**exec_result, "classification": kind})
        return stored

    changes = [ChangeLine(label=cwd.as_posix(), before=None, after=_format_preview(action, cwd))]
    why = "usa internet" if not action.isolate_network else "non si può annullare" if kind == "irreversible" else ""
    summary = f"Comando da confermare{f' ({why})' if why else ''}: {action.command[:100]}"
    outcome = _outcome(
        workspace_id, request, origin, "proposed", "confirm",
        summary,
        changes=changes,
    )
    outcome.undo_available = False
    stored = _store(outcome, request, origin)
    _remember_shell_result(
        stored.action_id,
        {"classification": kind, "cwd": cwd.as_posix(), "network_isolated": action.isolate_network},
    )
    return stored


def apply_local_shell(workspace_id: str, outcome: ActionOutcome, request: ActionRequest) -> ActionOutcome:
    from app.modules.workspace_actions.service import ActionError, _save_outcome

    with open_sqlite_connection() as connection:
        claimed = connection.execute(
            "UPDATE workspace_actions SET state='applying' WHERE id=? AND workspace_id=? AND state='proposed'",
            (outcome.action_id, workspace_id),
        ).rowcount == 1
        connection.commit()
    if not claimed:
        raise ActionError("action_not_applicable", "Questo comando non è più in attesa di conferma.", 409)

    action = request.actions[0]
    if not isinstance(action, ShellExecAction):
        raise ActionError("invalid_action", "Azione non supportata su local_shell.", 400)
    kind, reason = classify_shell_command(action.command)
    if kind == "blocked":
        raise ActionError("shell_command_refused", reason, 403)
    try:
        cwd = resolve_shell_cwd(action.cwd)
        exec_result = execute_shell_command(
            action.command,
            cwd=cwd,
            timeout_s=action.timeout_s,
            isolate_network=action.isolate_network,
        )
    except (ValueError, PermissionError, RuntimeError, OSError) as exc:
        with open_sqlite_connection() as connection:
            connection.execute(
                "UPDATE workspace_actions SET state='proposed' WHERE id=? AND workspace_id=? AND state='applying'",
                (outcome.action_id, workspace_id),
            )
            connection.commit()
        raise ActionError("shell_exec_failed", str(exc), 400) from exc

    now = datetime.now(UTC).isoformat()
    updated = outcome.model_copy(
        update={
            "state": "applied",
            "summary": f"Comando eseguito (exit {exec_result['exit_code']}): {action.command[:100]}",
            "changes": [ChangeLine(label=cwd.as_posix(), before=None, after=_format_preview(action, cwd, exec_result))],
            "result_revision": f"exit:{exec_result['exit_code']}",
            "undo_available": False,
            "updated_at": now,
        }
    )
    _save_outcome(updated)
    return updated
