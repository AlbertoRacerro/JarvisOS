"""Run a command that may change files so that everything it did to them can be taken back.

The command works on a layer laid over the disk: it sees every file and changes only the layer. When it ends, what it
changed is moved to its place and the originals are set aside, also those it deleted. Moving is a rename on the same disk:
a folder of any size takes no time and no room. Taking back is the same in the other direction.
"""
from __future__ import annotations

import difflib
import filecmp
import json
import os
import shlex
import shutil
import signal
import stat
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core import paths

_ASIDE = "command_undo"
_ASIDE_ON_WINDOWS = ".jarvis-annulla"
KEPT_DAYS = 30
# Made again by the programs themselves, whenever they need them.
_LEFTOVERS = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"})
_SHOWN_FILES = 40
_DIFF_FILES = 20
_DIFF_FILE_BYTES = 200_000


class LayerUnavailable(RuntimeError):
    """The layer could not be laid: nothing ran."""


class ChangedMeanwhile(RuntimeError):
    """Something else wrote the same files while the command ran: nothing was moved in place."""


@dataclass
class UndoableRun:
    returncode: int
    timed_out: bool
    stdout: str
    stderr: str
    steps: list[dict[str, Any]] = field(default_factory=list)


def _layers() -> list[Path]:
    return [Path.home().resolve(), *(drive for drive in (Path("/mnt/c"), Path("/mnt/d")) if os.path.ismount(drive))]


def _live_folders() -> list[Path]:
    """What running programs keep writing: a database copied to a layer and moved back would lose what they wrote."""
    home = Path.home()
    return [place.resolve() for place in (paths.build_paths().database_file.parent, home / "jarvis-control", home / ".cache")
            if place.is_dir()]


def _aside(layer: Path, run: str) -> Path:
    home = Path.home()
    if layer == home.resolve():
        return paths.build_paths().database_file.parent / _ASIDE / run
    if (user := layer / "Users" / home.name).is_dir():
        return user / _ASIDE_ON_WINDOWS / run
    return layer / _ASIDE_ON_WINDOWS / run


def set_aside_place(path: Path) -> Path:
    """Where `path` goes when it is taken back."""
    layer = next((layer for layer in _layers() if path.is_relative_to(layer)), path.parent)
    return _aside(layer, f"{time.strftime('%Y%m%dT%H%M%S')}-{os.urandom(4).hex()}") / path.name


def run_undoable(argv: list[str], *, cwd: Path, env: dict[str, str], timeout_s: float) -> UndoableRun:
    """`argv` is a bubblewrap command, and runs once: what it did outside files cannot be tried again by us."""
    stage = Path(tempfile.mkdtemp(prefix="jarvis-run-", dir="/var/tmp"))
    try:
        layers = _layers()
        script = ["set -e"]
        live = [place for place in _live_folders() if any(place.is_relative_to(layer) for layer in layers)]
        for index, place in enumerate(live):
            (stage / f"live{index}").mkdir()
            script.append(f"mount --bind {shlex.quote(str(place))} {stage}/live{index}")
        for index, layer in enumerate(layers):
            (stage / f"up{index}").mkdir()
            (stage / f"work{index}").mkdir()
            script.append(f"mount -t overlay jarvis -o lowerdir={layer},upperdir={stage}/up{index},"
                          f"workdir={stage}/work{index},userxattr {layer}")
        script += [f"mount --bind {stage}/live{index} {shlex.quote(str(place))}" for index, place in enumerate(live)]
        script += [f"touch {stage}/laid", f"cd {shlex.quote(str(cwd))}"]
        inner = [argv[0], "--unshare-user", "--uid", str(os.getuid()), "--gid", str(os.getgid()), *argv[1:]]
        script.append("exec " + shlex.join(inner))
        started = time.time_ns()
        code, timed_out, out, err = _run(["unshare", "--user", "--map-root-user", "--mount", "bash", "-c", "\n".join(script)],
                                         env=env, timeout_s=timeout_s)
        if not (stage / "laid").exists():
            raise LayerUnavailable(err.strip()[-300:] or "the layer could not be laid over the disk")
        run = f"{time.strftime('%Y%m%dT%H%M%S')}-{stage.name.removeprefix('jarvis-run-')}"
        wanted = [step for index, layer in enumerate(layers)
                  for step in _wanted(stage / f"up{index}", layer, _aside(layer, run))]
        busy = [step["path"] for step in wanted if _changed_since(Path(step["path"]), started, deep=False)]
        if busy:
            raise ChangedMeanwhile(", ".join(busy[:3]))
        return UndoableRun(code, timed_out, out, err, _put_in_place(wanted))
    finally:
        _remove_stage(stage)


def _run(argv: list[str], *, env: dict[str, str], timeout_s: float) -> tuple[int, bool, str, str]:
    process = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               start_new_session=True)
    try:
        out, err = process.communicate(timeout=timeout_s)
        timed_out = False
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        out, err = process.communicate()
        timed_out = True
    try:  # nothing it started goes on writing to a layer that is about to be moved
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    return (-1 if timed_out else process.returncode, timed_out, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"))


def _remove_stage(stage: Path) -> None:
    for folder in stage.glob("work*/work"):  # the layer leaves it without permissions
        os.chmod(folder, 0o700)
    shutil.rmtree(stage, ignore_errors=True)


def _attribute(path: Path, name: str) -> bytes | None:
    try:
        return os.getxattr(path, name, follow_symlinks=False)
    except OSError:
        return None


def _wanted(up: Path, real: Path, aside: Path) -> list[dict[str, Any]]:
    """What the layer changed under `real`, as moves still to be made."""
    steps: list[dict[str, Any]] = []
    for entry in sorted(os.scandir(up), key=lambda item: item.name):
        if entry.name in _LEFTOVERS:
            continue
        source, target, keep = Path(entry.path), real / entry.name, aside / entry.name
        info = entry.stat(follow_symlinks=False)
        exists = os.path.lexists(target)
        if stat.S_ISCHR(info.st_mode) and info.st_rdev == 0:  # how a layer writes "deleted"
            if exists:
                steps.append({"kind": "removed", "path": str(target), "aside": str(keep)})
            continue
        if not exists:
            if stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or stat.S_ISDIR(info.st_mode):
                steps.append({"kind": "created", "path": str(target), "from": str(source), "aside": str(keep)})
            continue
        if stat.S_ISDIR(info.st_mode) and target.is_dir() and not target.is_symlink() \
                and _attribute(source, "user.overlay.opaque") != b"y":
            before = stat.S_IMODE(target.lstat().st_mode)
            if before != (after := stat.S_IMODE(info.st_mode)):
                steps.append({"kind": "mode", "path": str(target), "before": before, "after": after})
            steps += _wanted(source, target, keep)
            continue
        if _same(source, info, target):
            continue
        steps.append({"kind": "changed", "path": str(target), "from": str(source), "aside": str(keep)})
    return steps


def _same(source: Path, info: os.stat_result, target: Path) -> bool:
    there = target.lstat()
    if stat.S_ISLNK(info.st_mode) and stat.S_ISLNK(there.st_mode):
        return os.readlink(source) == os.readlink(target)
    return (stat.S_ISREG(info.st_mode) and stat.S_ISREG(there.st_mode) and info.st_size == there.st_size
            and stat.S_IMODE(info.st_mode) == stat.S_IMODE(there.st_mode) and filecmp.cmp(source, target, shallow=False))


def _changed_since(path: Path, moment: int, *, deep: bool) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    if not stat.S_ISDIR(info.st_mode):
        return max(info.st_mtime_ns, info.st_ctime_ns) > moment
    if not deep:
        return False
    return any(_changed_since(Path(folder) / name, moment, deep=False) for folder, _folders, names in os.walk(path) for name in names)


def _move(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.rename(source, target)
    except OSError:  # another disk
        shutil.move(str(source), str(target))


def _clean(path: Path) -> None:
    """Without the marks of the layer and what programs make again by themselves."""
    if path.is_dir() and not path.is_symlink():
        for folder, folders, names in os.walk(path):
            for name in [name for name in folders if name in _LEFTOVERS]:
                shutil.rmtree(Path(folder) / name, ignore_errors=True)
                folders.remove(name)
            for name in ("", *names):
                _unmark(Path(folder) / name if name else Path(folder))
    else:
        _unmark(path)


def _unmark(path: Path) -> None:
    if path.is_symlink():
        return
    try:
        for name in os.listxattr(path):
            if name.startswith("user.overlay."):
                os.removexattr(path, name)
    except OSError:
        pass


def _put_in_place(wanted: list[dict[str, Any]]) -> list[dict[str, Any]]:
    done: list[dict[str, Any]] = []
    try:
        for step in wanted:
            path = Path(step["path"])
            if step["kind"] == "mode":
                os.chmod(path, step["after"])
            else:
                if step["kind"] != "created":
                    _move(path, Path(step["aside"]))
                done.append(step)
                if step["kind"] != "removed":
                    source = Path(step.pop("from"))
                    _clean(source)
                    _move(source, path)
                continue
            done.append(step)
    except OSError:
        take_back(done, force=True)
        raise
    moment = time.time_ns()
    for step in done:
        step["at"] = moment
    return done


def take_back(steps: list[dict[str, Any]], *, force: bool = False) -> None:
    """Every file as it was. What the command had made is set aside too, never destroyed.

    Without `force`, files touched afterwards by somebody else stop it before anything moves."""
    if not force:
        later = [step["path"] for step in steps if step["kind"] in {"created", "changed"}
                 and _changed_since(Path(step["path"]), step["at"], deep=True)]
        later += [step["path"] for step in steps if step["kind"] == "removed" and os.path.lexists(step["path"])]
        if later:
            raise ChangedMeanwhile(", ".join(later[:3]))
    for step in reversed(steps):
        path = Path(step["path"])
        if step["kind"] == "mode":
            os.chmod(path, step["before"])
            continue
        kept = Path(step["aside"])
        if step["kind"] != "removed" and os.path.lexists(path):
            _move(path, kept.with_name(f"{kept.name}.after"))
        if step["kind"] != "created" and os.path.lexists(kept):
            _move(kept, path)


def save_steps(steps: list[dict[str, Any]]) -> str:
    """The list of moves beside the originals: a command may touch thousands of files."""
    folder = paths.build_paths().database_file.parent / _ASIDE
    folder.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix="steps-", suffix=".json", dir=folder)
    with os.fdopen(handle, "w", encoding="utf-8") as file:
        json.dump(steps, file)
    return name


def load_steps(name: str) -> list[dict[str, Any]]:
    folder = (paths.build_paths().database_file.parent / _ASIDE).resolve()
    file = Path(name).resolve()
    if file.parent != folder:
        raise ValueError("not a list of moves")
    found = json.loads(file.read_text(encoding="utf-8"))
    if not isinstance(found, list):
        raise ValueError("not a list of moves")
    return found


def forget_old(days: int = KEPT_DAYS) -> None:
    """Originals set aside longer ago than a month are let go, like a bin."""
    limit = time.time() - days * 86_400
    for folder in {_aside(layer, "x").parent for layer in _layers()}:
        try:
            for entry in os.scandir(folder):
                if entry.stat(follow_symlinks=False).st_ctime < limit:
                    shutil.rmtree(entry.path, ignore_errors=True) if entry.is_dir(follow_symlinks=False) else os.unlink(entry.path)
        except OSError:
            continue


def tell_changes(steps: list[dict[str, Any]]) -> tuple[list[str], list[tuple[str, str]]]:
    """One line for each file touched, and the difference for those that can be read."""
    home = str(Path.home())
    signs = {"created": "+", "changed": "~", "removed": "−", "mode": "~"}
    lines = [f"{signs[step['kind']]} {str(step['path']).replace(home, '~', 1)}" for step in steps[:_SHOWN_FILES]]
    if len(steps) > _SHOWN_FILES:
        lines.append(f"… and {len(steps) - _SHOWN_FILES} more")
    differences = []
    for step in steps[:_DIFF_FILES]:
        name = str(step["path"]).replace(home, "~", 1)
        before = "" if step["kind"] == "created" else _text(Path(step.get("aside", "")))
        after = "" if step["kind"] == "removed" else _text(Path(step["path"]))
        if step["kind"] == "mode" or before is None or after is None or before == after:
            continue
        differences.append((name, "\n".join(difflib.unified_diff(before.splitlines(), after.splitlines(), f"{name} (prima)",
                                                                 f"{name} (dopo)", lineterm=""))))
    return lines, differences


def _text(path: Path) -> str | None:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > _DIFF_FILE_BYTES:
            return None
        return path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
