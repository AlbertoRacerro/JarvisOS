"""BLUECAD tool registry loading, resolution, and subprocess execution."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import os
import resource
import shlex
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from threading import Event
from typing import Any

import yaml

REGISTRY_VERSION = "bluecad_tool_registry_v0_1"
REGISTRY_ENV_VAR = "JARVISOS_BLUECAD_TOOL_REGISTRY"
_REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_REGISTRY_PATH = _REPO_ROOT / "configs" / "bluecad_tools.yaml"

_TOOL_KEYS = {
    "id",
    "kind",
    "integration_mode",
    "version_pin",
    "license",
    "enabled",
    "entrypoint",
    "binary_sha256",
    "provenance_url",
    "capabilities",
    "health_check",
}
_LICENSE_KEYS = {"spdx", "boundary", "verified_date"}
_KINDS = {"cad_kernel", "mesher", "fem_solver", "cfd_solver", "viewer"}
_MODES = {"in_process", "subprocess", "container"}
_BOUNDARIES = {"A", "B", "C", "D"}
_HASH_MODES = {"subprocess", "container"}
_MINIMAL_ENV = {
    "PATH": os.environ.get("PATH", ""),
    "PYTHONIOENCODING": "utf-8",
    "OMP_NUM_THREADS": "1",
}


# A descriptor every tool launched in this context inherits: the lock of the CFD run in progress (spec 518).
# A context variable, so the launch sites between a run and its tools need not pass it on and cannot forget it.
TOOL_FD: ContextVar[int | None] = ContextVar("bluecad_tool_fd", default=None)


def _inherited() -> dict[str, Any]:
    fd = TOOL_FD.get()
    return {} if fd is None else {"pass_fds": (fd,)}


@dataclass(frozen=True)
class ToolRegistryError(Exception):
    """Structured error raised for fail-closed registry failures."""

    code: str
    message: str
    detail: dict[str, Any] | None = None

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


@dataclass(frozen=True)
class ToolRunResult:
    """Captured tool process result."""

    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
    code: str | None = None
    limit: dict[str, Any] | None = None
    usage: dict[str, Any] | None = None
    survivors: tuple[int, ...] = ()


@dataclass(frozen=True)
class RunLimits:
    """Application resource limits for one tool run (spec 478, updated by spec 522).

    ``memory_bytes``, ``disk_bytes``/``RLIMIT_FSIZE``, and ``output_bytes`` remain hard safety limits.
    ``wall_seconds`` is optional and warning-only (never triggers a destructive stop).
    """

    memory_bytes: int
    disk_bytes: int
    output_bytes: int
    disk_path: Path
    wall_seconds: float | None = None
    memory_poll_seconds: float = 0.5
    disk_poll_seconds: float = 1.0
    term_grace_seconds: float = 5.0


ToolEntry = dict[str, Any]
Registry = dict[str, Any]


def resolve_registry_path(path: str | Path | None = None) -> Path:
    """Resolve one operator-owned registry path for the whole tool call chain."""
    if path is not None:
        value = str(path).strip()
        if not value:
            raise ToolRegistryError("REGISTRY_PATH_INVALID", "Explicit registry path must not be blank")
        return Path(value)
    configured = os.getenv(REGISTRY_ENV_VAR)
    if configured is not None and configured.strip():
        return Path(configured.strip())
    return DEFAULT_REGISTRY_PATH


def _load_raw_registry(path: Path) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ToolRegistryError("REGISTRY_NOT_FOUND", f"Registry not found: {path}") from exc
    except yaml.YAMLError as exc:
        raise ToolRegistryError("REGISTRY_INVALID", f"Registry is not valid YAML: {exc}") from exc


def _validate_registry(raw: Any) -> Registry:
    if not isinstance(raw, dict):
        raise ToolRegistryError("REGISTRY_INVALID", "Registry root must be an object")
    unknown_root = set(raw) - {"registry_version", "tools"}
    if unknown_root:
        raise ToolRegistryError("UNKNOWN_FIELD", "Registry contains unknown root fields", {"fields": sorted(unknown_root)})
    if raw.get("registry_version") != REGISTRY_VERSION:
        raise ToolRegistryError("REGISTRY_INVALID", "Registry version is unsupported")
    tools = raw.get("tools")
    if not isinstance(tools, list):
        raise ToolRegistryError("REGISTRY_INVALID", "Registry tools must be a list")

    seen: set[str] = set()
    for index, tool in enumerate(tools):
        if not isinstance(tool, dict):
            raise ToolRegistryError("REGISTRY_INVALID", "Tool entry must be an object", {"index": index})
        unknown = set(tool) - _TOOL_KEYS
        if unknown:
            raise ToolRegistryError("UNKNOWN_FIELD", "Tool entry contains unknown fields", {"index": index, "fields": sorted(unknown)})
        required = {"id", "kind", "integration_mode", "version_pin", "license", "enabled", "entrypoint", "capabilities", "health_check"}
        missing = required - set(tool)
        if missing:
            raise ToolRegistryError("REGISTRY_INVALID", "Tool entry is missing required fields", {"index": index, "fields": sorted(missing)})
        tool_id = tool["id"]
        if not isinstance(tool_id, str) or not tool_id:
            raise ToolRegistryError("REGISTRY_INVALID", "Tool id must be a non-empty string", {"index": index})
        if tool_id in seen:
            raise ToolRegistryError("DUPLICATE_TOOL_ID", "Registry contains duplicate tool ids", {"tool_id": tool_id})
        seen.add(tool_id)
        _validate_tool(tool, index)
    return {"registry_version": raw["registry_version"], "tools": tools}


def _validate_tool(tool: ToolEntry, index: int) -> None:
    if tool["kind"] not in _KINDS:
        raise ToolRegistryError("REGISTRY_INVALID", "Tool kind is unsupported", {"index": index})
    if tool["integration_mode"] not in _MODES:
        raise ToolRegistryError("REGISTRY_INVALID", "Tool integration mode is unsupported", {"index": index})
    if not isinstance(tool["enabled"], bool):
        raise ToolRegistryError("REGISTRY_INVALID", "Tool enabled must be boolean", {"index": index})
    version_pin = tool["version_pin"]
    if not isinstance(version_pin, str) or not version_pin or any(marker in version_pin for marker in "<>=~^*"):
        raise ToolRegistryError("REGISTRY_INVALID", "Tool version_pin must be an exact pin", {"index": index})
    _validate_license(tool["license"], index)
    if tool["entrypoint"] is not None and not isinstance(tool["entrypoint"], str):
        raise ToolRegistryError("REGISTRY_INVALID", "Tool entrypoint must be a string or null", {"index": index})
    if not isinstance(tool["capabilities"], list) or not all(isinstance(item, str) and item for item in tool["capabilities"]):
        raise ToolRegistryError("REGISTRY_INVALID", "Tool capabilities must be non-empty strings", {"index": index})
    if len(tool["capabilities"]) != len(set(tool["capabilities"])):
        raise ToolRegistryError("REGISTRY_INVALID", "Tool capabilities must be unique", {"index": index})
    if tool["health_check"] is not None and not isinstance(tool["health_check"], str):
        raise ToolRegistryError("REGISTRY_INVALID", "Tool health_check must be a string or null", {"index": index})
    if tool["integration_mode"] in _HASH_MODES and tool["enabled"]:
        if not tool["entrypoint"]:
            raise ToolRegistryError("UNHASHED_SUBPROCESS_TOOL", "Enabled subprocess/container tool requires entrypoint", {"tool_id": tool["id"]})
        _validate_hash_field(tool.get("binary_sha256"), tool["id"])
        if not tool.get("provenance_url"):
            raise ToolRegistryError("REGISTRY_INVALID", "Enabled subprocess/container tool requires provenance_url", {"tool_id": tool["id"]})
    elif tool.get("binary_sha256") is not None:
        _validate_hash_field(tool.get("binary_sha256"), tool["id"])


def _validate_license(value: Any, index: int) -> None:
    if not isinstance(value, dict):
        raise ToolRegistryError("REGISTRY_INVALID", "Tool license must be an object", {"index": index})
    unknown = set(value) - _LICENSE_KEYS
    if unknown:
        raise ToolRegistryError("UNKNOWN_FIELD", "Tool license contains unknown fields", {"index": index, "fields": sorted(unknown)})
    missing = _LICENSE_KEYS - set(value)
    if missing:
        raise ToolRegistryError("SPDX_REQUIRED", "Tool license is missing SPDX, boundary, or verified_date", {"index": index, "fields": sorted(missing)})
    if not isinstance(value["spdx"], str) or not value["spdx"]:
        raise ToolRegistryError("SPDX_REQUIRED", "Tool license SPDX must be a non-empty string", {"index": index})
    if value["boundary"] not in _BOUNDARIES:
        raise ToolRegistryError("REGISTRY_INVALID", "Tool license boundary is unsupported", {"index": index})
    try:
        date.fromisoformat(value["verified_date"])
    except (TypeError, ValueError) as exc:
        raise ToolRegistryError("REGISTRY_INVALID", "Tool license verified_date must be an ISO date", {"index": index}) from exc


def _validate_hash_field(value: Any, tool_id: str) -> None:
    if not isinstance(value, str) or len(value) != 64 or any(char not in "0123456789abcdefABCDEF" for char in value):
        raise ToolRegistryError("UNHASHED_SUBPROCESS_TOOL", "Subprocess/container tool requires a SHA-256 hash", {"tool_id": tool_id})


def load_registry(path: str | Path | None = None) -> Registry:
    """Load and validate the explicitly selected or operator-configured registry."""
    registry_path = resolve_registry_path(path)
    registry = _validate_registry(_load_raw_registry(registry_path))
    validate_license_boundaries(registry)
    return registry


def validate_license_boundaries(registry: Registry) -> None:
    """Reject in-process integrations for boundary C/D tools."""
    for tool in registry["tools"]:
        if tool["license"]["boundary"] in {"C", "D"} and tool["integration_mode"] == "in_process":
            raise ToolRegistryError(
                "LICENSE_BOUNDARY_VIOLATION",
                "Boundary C/D tools must not use in-process integration",
                {"tool_id": tool["id"]},
            )


def _find_tool(registry: Registry, tool_id: str) -> ToolEntry | None:
    return next((tool for tool in registry["tools"] if tool["id"] == tool_id), None)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_tool(tool_id: str, registry_path: str | Path | None = None) -> ToolEntry:
    """Return an enabled registry entry after fail-closed hash checks."""
    registry = load_registry(registry_path)
    tool = _find_tool(registry, tool_id)
    if tool is None:
        raise ToolRegistryError("TOOL_UNKNOWN", "Tool id is not registered", {"tool_id": tool_id})
    if not tool["enabled"]:
        raise ToolRegistryError("TOOL_DISABLED", "Tool is disabled", {"tool_id": tool_id})
    if tool["integration_mode"] in _HASH_MODES:
        if not tool.get("entrypoint") or not tool.get("binary_sha256"):
            raise ToolRegistryError("UNHASHED_SUBPROCESS_TOOL", "Enabled subprocess/container tool is missing entrypoint or hash", {"tool_id": tool_id})
        entrypoint = Path(tool["entrypoint"])
        if not entrypoint.is_file():
            raise ToolRegistryError("TOOL_BINARY_MISSING", "Tool binary is missing", {"tool_id": tool_id, "entrypoint": str(entrypoint)})
        actual = _sha256_file(entrypoint)
        if actual.lower() != tool["binary_sha256"].lower():
            raise ToolRegistryError("TOOL_HASH_MISMATCH", "Tool binary hash does not match registry", {"tool_id": tool_id})
    return dict(tool)


def _kill_group(process: subprocess.Popen) -> None:
    """SIGKILL the tool's whole process group (it leads its own session), so MPI ranks cannot be orphaned."""
    try:
        if hasattr(os, "killpg"):
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except (ProcessLookupError, PermissionError):
        pass


class _ToolProcesses:
    """The live processes of one tool: its session and every descendant, also those in a session of their own.

    An MPI launcher starts its ranks in new sessions, so the session alone misses the whole solver. A process
    seen once stays known by pid and start time after its parent has gone; a reused pid is not mistaken for it.
    A process orphaned into a session of its own between two reads, never seen before, is missed.
    """

    def __init__(self, root: int) -> None:
        self.root = root
        self._known: dict[int, int] = {}  # pid -> start time

    def read(self) -> dict[int, tuple[str, int]]:
        """Live processes as {pid: (state, rss_bytes)}, read from /proc."""
        page = os.sysconf("SC_PAGE_SIZE")
        table: dict[int, tuple[str, int, int, int]] = {}  # pid -> state, parent, start time, rss
        members: set[int] = set()
        for entry in os.scandir("/proc"):
            if not entry.name.isdigit():
                continue
            try:
                raw = Path(entry.path, "stat").read_bytes()
            except OSError:
                continue
            fields = raw[raw.rfind(b")") + 2:].split()
            pid, started = int(entry.name), int(fields[19])
            table[pid] = (fields[0].decode(), int(fields[1]), started, int(fields[21]) * page)
            if int(fields[3]) == self.root or self._known.get(pid) == started:
                members.add(pid)
        children: dict[int, list[int]] = {}
        for pid, (_state, parent, _started, _rss) in table.items():
            children.setdefault(parent, []).append(pid)
        queue = list(members)
        while queue:
            for pid in children.get(queue.pop(), ()):
                if pid not in members:
                    members.add(pid)
                    queue.append(pid)
        self._known = {pid: table[pid][2] for pid in members}
        return {pid: (table[pid][0], table[pid][3]) for pid in members}

    def live(self) -> list[int]:
        return sorted(pid for pid, (state, _rss) in self.read().items() if state != "Z")


def _shared_once_bytes(processes: dict[int, tuple[str, int]]) -> int:
    """Memory of the processes with every shared page counted once, not once per rank; slower to read than RSS."""
    total = 0
    for pid, (_state, rss) in processes.items():
        try:
            rollup = Path(f"/proc/{pid}/smaps_rollup").read_text()
            total += next(int(line.split()[1]) * 1024 for line in rollup.splitlines() if line.startswith("Pss:"))
        except (FileNotFoundError, ProcessLookupError):
            continue  # it has ended since the read
        except (OSError, StopIteration):
            total += rss
    return total


def _tree_bytes(root: Path) -> int:
    """Apparent size of the regular files under root, without following links."""
    total = 0
    for directory, _dirs, files in os.walk(root):
        for name in files:
            try:
                info = os.lstat(os.path.join(directory, name))
            except OSError:
                continue
            if not os.path.islink(os.path.join(directory, name)):
                total += info.st_size
    return total


def _signal_tool(process: subprocess.Popen, processes: _ToolProcesses, sig: int) -> None:
    """Signal the tool's group and every other process it started."""
    targets = processes.live()  # read first: a stopped parent would hide its children
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, sig)
    for pid in targets:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, sig)


def _stop_tool(process: subprocess.Popen, processes: _ToolProcesses, grace: float) -> tuple[int, ...]:
    """SIGTERM the tool's processes, SIGKILL after the grace period, then report any process left."""
    _signal_tool(process, processes, signal.SIGTERM)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline and (process.poll() is None or processes.live()):
        time.sleep(0.05)
    _signal_tool(process, processes, signal.SIGKILL)
    process.wait()
    deadline = time.monotonic() + 2.0
    while (left := processes.live()) and time.monotonic() < deadline:
        _signal_tool(process, processes, signal.SIGKILL)  # a process forked during the first sweep
        time.sleep(0.05)
    return tuple(left)


def _emit_wall_warning(callback: Callable[[float, float], None] | None, threshold: float, elapsed: float) -> None:
    if callback is not None:
        with contextlib.suppress(Exception):
            callback(threshold, round(elapsed, 3))


def _run_limited(
    command: list[str],
    cwd: str | Path,
    env: dict[str, str],
    limits: RunLimits,
    cancel: Event | None,
    on_stdout: Callable[[str], None] | None,
    lifeline: bool = False,
    on_wall_warning: Callable[[float, float], None] | None = None,
) -> ToolRunResult:
    """Run one tool in its own session under memory, disk, output limits and explicit cancellation.

    ``limits.wall_seconds`` (when set) emits a soft warning only via ``on_wall_warning`` and never kills
    the tool (spec 522). Memory is the resident total of the tool and all its descendants, MPI ranks
    included, with pages they share counted once before the limit may fire; disk is the size of
    ``limits.disk_path`` with ``RLIMIT_FSIZE`` as a per-file backstop; output is the byte
    total of stdout and stderr, whose capture stops at the limit.
    """
    if not Path("/proc/self/stat").exists() or not hasattr(os, "killpg"):
        raise ToolRegistryError("RUN_MONITOR_UNAVAILABLE", "Bounded tool runs need /proc and process groups")

    started = time.monotonic()
    process = subprocess.Popen(  # noqa: S603 - registry-pinned and hash-verified.
        command, cwd=Path(cwd), env=env, shell=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        stdin=subprocess.PIPE if lifeline else None, start_new_session=True, **_inherited(),
    )
    # Set from outside rather than with preexec_fn, which can deadlock in a threaded server;
    # the polled directory size stays the primary disk check.
    with contextlib.suppress(ProcessLookupError):
        resource.prlimit(process.pid, resource.RLIMIT_FSIZE, (limits.disk_bytes, limits.disk_bytes))
    lock = threading.Lock()
    captured = {"stdout": bytearray(), "stderr": bytearray()}
    state: dict[str, Any] = {"output": 0, "limit": None, "callback_error": None}

    def fire(name: str, value: float | int | None, measured: float | int | None) -> None:
        """Record the first stop reason only; a cancellation is recorded as ``cancelled``."""
        with lock:
            if state["limit"] is None:
                state["limit"] = {"name": name, "value": value, "measured": measured}

    def drain(stream, key: str, callback: Callable[[str], None] | None) -> None:
        pending = b""
        try:
            while chunk := stream.read1(65536):
                with lock:
                    room = max(0, limits.output_bytes - len(captured["stdout"]) - len(captured["stderr"]))
                    captured[key] += chunk[:room]
                    state["output"] += len(chunk)
                    total = state["output"]
                if total > limits.output_bytes:
                    fire("output_bytes", limits.output_bytes, total)
                if callback is not None and state["callback_error"] is None:
                    pending += chunk[:room]
                    *lines, pending = pending.split(b"\n")
                    for line in lines:
                        callback(line.decode(errors="replace") + "\n")
            if callback is not None and pending and state["callback_error"] is None:
                callback(pending.decode(errors="replace"))
        except Exception as exc:  # a failing callback stops the run like the unbounded path
            state["callback_error"] = exc
        finally:
            stream.close()

    assert process.stdout is not None and process.stderr is not None
    readers = (
        threading.Thread(target=drain, args=(process.stdout, "stdout", on_stdout), daemon=True),
        threading.Thread(target=drain, args=(process.stderr, "stderr", None), daemon=True),
    )
    for reader in readers:
        reader.start()
    processes = _ToolProcesses(process.pid)
    peak_memory = peak_disk = 0
    next_memory = next_disk = started
    wall_warned = False
    while process.poll() is None and state["limit"] is None and state["callback_error"] is None:
        now = time.monotonic()
        if cancel is not None and cancel.is_set():
            fire("cancelled", None, None)
            break
        if limits.wall_seconds is not None and not wall_warned and now - started >= limits.wall_seconds:
            wall_warned = True
            _emit_wall_warning(on_wall_warning, limits.wall_seconds, now - started)
        if now >= next_memory:
            running = processes.read()
            used = sum(rss for _state, rss in running.values())
            if used > limits.memory_bytes:
                used = _shared_once_bytes(running)
            peak_memory = max(peak_memory, used)
            next_memory = now + limits.memory_poll_seconds
            if used > limits.memory_bytes:
                fire("memory_bytes", limits.memory_bytes, used)
                break
        if now >= next_disk:
            size = _tree_bytes(limits.disk_path)
            peak_disk = max(peak_disk, size)
            next_disk = now + limits.disk_poll_seconds
            if size >= limits.disk_bytes:
                fire("disk_bytes", limits.disk_bytes, size)
                break
        time.sleep(0.02)
    stopped = state["limit"] is not None or state["callback_error"] is not None
    survivors = _stop_tool(process, processes, limits.term_grace_seconds if stopped else 0.0)
    if process.stdin is not None:
        process.stdin.close()
    for reader in readers:
        reader.join(timeout=5.0)  # a process out of reach can still hold the pipes
    if state["callback_error"] is not None:
        raise state["callback_error"]
    size = _tree_bytes(limits.disk_path)
    peak_disk = max(peak_disk, size)
    if state["limit"] is None and (size >= limits.disk_bytes or process.returncode == -signal.SIGXFSZ):
        fire("disk_bytes", limits.disk_bytes, size)
    limit = state["limit"]
    usage = {
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "peak_memory_bytes": peak_memory,
        "peak_disk_bytes": peak_disk,
        "output_bytes": state["output"],
        "output_open": any(reader.is_alive() for reader in readers),
        "wall_warning_emitted": wall_warned,
    }
    with lock:
        stdout = captured["stdout"].decode(errors="replace")
        stderr = captured["stderr"].decode(errors="replace")
    if limit is not None and limit["name"] == "cancelled":
        return ToolRunResult(130, stdout, stderr, code="CANCELLED", usage=usage, survivors=survivors)
    if limit is not None:
        return ToolRunResult(137, stdout, stderr, timed_out=False, code="LIMIT",
                             limit=limit, usage=usage, survivors=survivors)
    return ToolRunResult(process.returncode, stdout, stderr, usage=usage, survivors=survivors)


def run_tool(
    tool_id: str,
    args: list[str],
    cwd: str | Path,
    timeout: float | None = None,
    registry_path: str | Path | None = None,
    *,
    cancel: Event | None = None,
    on_stdout: Callable[[str], None] | None = None,
    limits: RunLimits | None = None,
    on_wall_warning: Callable[[float, float], None] | None = None,
) -> ToolRunResult:
    """Run a pinned tool with captured output, monotonic elapsed usage, and optional live stdout lines.

    No clock-triggered destructive stop is performed, even when ``timeout`` or ``limits.wall_seconds``
    is provided (spec 522): those values only fire ``on_wall_warning`` once when reached. Explicit
    ``cancel``, ``memory_bytes``, ``disk_bytes``/``RLIMIT_FSIZE``, and ``output_bytes`` remain enforced.
    """
    tool = resolve_tool(tool_id, registry_path)
    if tool["integration_mode"] not in _HASH_MODES:
        raise ToolRegistryError("TOOL_NOT_SUBPROCESS", "Tool is not configured for subprocess execution", {"tool_id": tool_id})
    command = [tool["entrypoint"], *args]
    env = dict(_MINIMAL_ENV)
    if tool_id == "openfoam" or tool_id.startswith("openfoam_"):
        prefix = Path(tool["entrypoint"]).resolve().parent.parent
        env.update({
            "PATH": str(prefix / "bin"),
            "LD_LIBRARY_PATH": str(prefix / "lib"),
            "WM_PROJECT_DIR": str(prefix),
            "FOAM_CONFIG_ETC": str(prefix / "etc"),
            "WM_PROJECT_VERSION": tool["version_pin"],
            "PWD": str(Path(cwd).resolve()),
        })
    if limits is not None:
        warn_candidates = [v for v in (timeout, limits.wall_seconds) if v is not None]
        warn_after = min(warn_candidates) if warn_candidates else None
        if warn_after != limits.wall_seconds:
            limits = replace(limits, wall_seconds=warn_after)
        return _run_limited(command, cwd, env, limits, cancel, on_stdout, on_wall_warning=on_wall_warning)
    started = time.monotonic()
    wall_warned = False
    if on_stdout is not None:
        process = subprocess.Popen(  # noqa: S603 - registry-pinned and hash-verified.
            command, cwd=Path(cwd), env=env, shell=False, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=1, start_new_session=True, **_inherited(),
        )
        output: list[str] = []
        errors: list[str] = []
        callback_errors: list[Exception] = []

        def kill_running() -> None:
            _kill_group(process)

        def drain(stream, captured: list[str], callback: Callable[[str], None] | None = None) -> None:
            try:
                for line in stream:
                    captured.append(line)
                    if callback is not None and not callback_errors:
                        callback(line)
            except Exception as exc:
                callback_errors.append(exc)
                kill_running()
            finally:
                stream.close()

        assert process.stdout is not None and process.stderr is not None
        readers = (
            threading.Thread(target=drain, args=(process.stdout, output, on_stdout), daemon=True),
            threading.Thread(target=drain, args=(process.stderr, errors), daemon=True),
        )
        for reader in readers:
            reader.start()
        code = None
        while process.poll() is None:
            if callback_errors or (cancel is not None and cancel.is_set()):
                code = "CANCELLED" if not callback_errors else None
                kill_running()
                break
            elapsed = time.monotonic() - started
            if timeout is not None and not wall_warned and elapsed >= timeout:
                wall_warned = True
                _emit_wall_warning(on_wall_warning, timeout, elapsed)
            try:
                process.wait(timeout=0.1)
            except subprocess.TimeoutExpired:
                pass
        process.wait()
        if code == "CANCELLED" or callback_errors:
            _kill_group(process)  # only on explicit cancel or callback failure
        for reader in readers:
            reader.join()
        if callback_errors:
            raise callback_errors[0]
        usage = {"elapsed_seconds": round(time.monotonic() - started, 3), "wall_warning_emitted": wall_warned}
        return ToolRunResult(130 if code == "CANCELLED" else process.returncode,
                             "".join(output), "".join(errors), timed_out=False, code=code, usage=usage)
    if cancel is not None:
        process = subprocess.Popen(  # noqa: S603 - registry-pinned and hash-verified.
            command, cwd=Path(cwd), env=env, shell=False, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True, **_inherited(),
        )
        while True:
            if cancel.is_set():
                _kill_group(process)
                stdout, stderr = process.communicate()
                usage = {"elapsed_seconds": round(time.monotonic() - started, 3), "wall_warning_emitted": wall_warned}
                return ToolRunResult(130, stdout, stderr, timed_out=False, code="CANCELLED", usage=usage)
            elapsed = time.monotonic() - started
            if timeout is not None and not wall_warned and elapsed >= timeout:
                wall_warned = True
                _emit_wall_warning(on_wall_warning, timeout, elapsed)
            try:
                stdout, stderr = process.communicate(timeout=0.1)
                usage = {"elapsed_seconds": round(time.monotonic() - started, 3), "wall_warning_emitted": wall_warned}
                return ToolRunResult(process.returncode, stdout, stderr, usage=usage)
            except subprocess.TimeoutExpired:
                continue
    if timeout is None or on_wall_warning is None:
        completed = subprocess.run(  # noqa: S603 - command is registry-pinned and hash-verified.
            command,
            cwd=Path(cwd),
            env=env,
            shell=False,
            text=True,
            capture_output=True,
            timeout=None,
            check=False,
            **_inherited(),
        )
        usage = {"elapsed_seconds": round(time.monotonic() - started, 3), "wall_warning_emitted": False}
        return ToolRunResult(returncode=completed.returncode, stdout=completed.stdout, stderr=completed.stderr, usage=usage)
    process = subprocess.Popen(  # noqa: S603 - command is registry-pinned and hash-verified.
        command,
        cwd=Path(cwd),
        env=env,
        shell=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        **_inherited(),
    )
    while True:
        elapsed = time.monotonic() - started
        if not wall_warned and elapsed >= timeout:
            wall_warned = True
            _emit_wall_warning(on_wall_warning, timeout, elapsed)
        try:
            stdout, stderr = process.communicate(timeout=0.1)
            usage = {"elapsed_seconds": round(time.monotonic() - started, 3), "wall_warning_emitted": wall_warned}
            return ToolRunResult(returncode=process.returncode, stdout=stdout, stderr=stderr, usage=usage)
        except subprocess.TimeoutExpired:
            continue


def _health_check_args(tool: ToolEntry) -> list[str]:
    health_check = tool.get("health_check")
    if not health_check:
        return []
    command = shlex.split(health_check)
    if not command:
        return []
    entrypoint = str(tool["entrypoint"])
    first = command[0]
    if first == entrypoint or Path(first).name == Path(entrypoint).name:
        return command[1:]
    raise ToolRegistryError(
        "HEALTH_CHECK_ENTRYPOINT_MISMATCH",
        "Subprocess health_check must start with the registered entrypoint",
        {"tool_id": tool["id"]},
    )


def _run_in_process_health_check(command: str) -> ToolRunResult:
    completed = subprocess.run(  # noqa: S603 - admin-authored in-process health check, shell disabled.
        shlex.split(command),
        env=_MINIMAL_ENV,
        shell=False,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    return ToolRunResult(returncode=completed.returncode, stdout=completed.stdout, stderr=completed.stderr)


def _run_health_check(tool: ToolEntry, registry_path: str | Path | None) -> ToolRunResult | None:
    health_check = tool.get("health_check")
    if not health_check:
        return None
    if tool["integration_mode"] in _HASH_MODES:
        resolved_path = resolve_registry_path(registry_path)
        return run_tool(tool["id"], _health_check_args(tool), resolved_path.parent, 10, resolved_path)
    return _run_in_process_health_check(health_check)


def check_registry(registry_path: str | Path | None = None) -> tuple[int, str]:
    resolved_path = resolve_registry_path(registry_path)
    registry = load_registry(resolved_path)
    rows = [f"registry\t{resolved_path}", "tool\tenabled\thash\thealth"]
    exit_code = 0
    for tool in registry["tools"]:
        hash_status = "not-required"
        health_status = "skipped"
        if tool["enabled"]:
            try:
                resolved = resolve_tool(tool["id"], resolved_path)
                if resolved["integration_mode"] in _HASH_MODES:
                    hash_status = "ok"
                health_result = _run_health_check(resolved, resolved_path)
                if health_result is None:
                    health_status = "not-configured"
                else:
                    health_status = "ok" if health_result.returncode == 0 else f"failed({health_result.returncode})"
                    if health_result.returncode != 0:
                        exit_code = 1
            except (ToolRegistryError, subprocess.TimeoutExpired, OSError) as exc:
                exit_code = 1
                if isinstance(exc, ToolRegistryError) and exc.code in {"TOOL_HASH_MISMATCH", "TOOL_BINARY_MISSING"}:
                    hash_status = exc.code
                health_status = str(exc)
        rows.append(f"{tool['id']}\t{tool['enabled']}\t{hash_status}\t{health_status}")
    return exit_code, "\n".join(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BLUECAD tool registry utilities")
    subparsers = parser.add_subparsers(dest="command", required=True)
    check_parser = subparsers.add_parser("check", help="Check registry tool availability")
    check_parser.add_argument("--registry", type=Path, default=None)
    args = parser.parse_args(argv)
    if args.command == "check":
        exit_code, output = check_registry(args.registry)
        print(output)
        return exit_code
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
