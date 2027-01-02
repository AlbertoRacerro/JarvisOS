"""Run a command that may change files so that everything it did to them can be taken back.

The command works on a layer laid over the disk: it sees every file and changes only the layer. When it ends, what it
changed is moved to its place and the originals are set aside, also those it deleted. Deleting takes no time and no room,
whatever the size. A file it renames is copied by the layer, so a plain `mv` does not go through it (`plain_move`).
"""
from __future__ import annotations

import difflib
import errno
import filecmp
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core import paths

_ASIDE = "command_undo"
_ASIDE_ON_WINDOWS = ".jarvis-annulla"
KEPT_DAYS = 30
# Made again by the programs themselves, whenever they need them.
_LEFTOVERS = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"})
_DIFF_FILE_BYTES = 200_000


# Runs a command and does not end before everything it started has ended, also what went to live on its own: whoever still
# wrote on a layer already moved in place would lose its work, and git tidying up in the background would break a repository.
_UNTIL_THE_LAST = """
import ctypes, os, signal, sys, time
ctypes.CDLL(None).prctl(36, 1, 0, 0, 0)  # orphans come to this process
report = os.environ.pop("JARVIS_ENDED")
os.dup2(os.open("/dev/null", os.O_RDONLY), 0)
main = os.fork()
if not main:
    for one in (signal.SIGPIPE, signal.SIGXFSZ):  # python ignores them, and "yes | head -1" would never end
        signal.signal(one, signal.SIG_DFL)
    os.execvp(sys.argv[1], sys.argv[1:])
def others():
    parents, names = {}, {}
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                line = open(f"/proc/{name}/stat").read()
            except OSError:
                continue
            rest = line.rpartition(")")[2].split()
            if rest[0] != "Z":
                parents[int(name)], names[int(name)] = int(rest[1]), line.partition("(")[2].rpartition(")")[0]
    mine, grew = {os.getpid()}, True
    while grew:
        new = {pid for pid, parent in parents.items() if parent in mine} - mine
        mine, grew = mine | new, bool(new)
    return {pid: names.get(pid, "") for pid in mine - {os.getpid()}}
def end():
    while left := others():
        for pid in left:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(0.02)
def stop(*_):
    end()
    os._exit(137)
signal.signal(signal.SIGUSR1, stop)
for one in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):  # "pkill python" is for others
    signal.signal(one, signal.SIG_IGN)
while True:
    pid, status = os.wait()
    if pid == main:
        break
until = time.time() + 2
while (left := others()) and time.time() < until:
    time.sleep(0.05)
if left:
    with open(report, "w") as file:
        file.write(", ".join(sorted(set(left.values()))[:5]))
    end()
os._exit(os.waitstatus_to_exitcode(status) % 256)
"""


class LayerUnavailable(RuntimeError):
    """The layer could not be laid: nothing ran."""


class ChangedMeanwhile(RuntimeError):
    """Somebody else wrote the same files afterwards: nothing was taken back."""


@dataclass
class UndoableRun:
    returncode: int
    timed_out: bool
    stdout: str
    stderr: str
    steps: list[dict[str, Any]] = field(default_factory=list)
    left: list[tuple[str, str]] = field(default_factory=list)  # files not touched, and where the command's version is
    ended: str = ""  # programs it had left running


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


def run_undoable(argv: list[str], *, cwd: Path, env: dict[str, str], timeout_s: float) -> UndoableRun:
    """`argv` is a bubblewrap command, and runs once: what it did outside files cannot be tried again by us."""
    stage = Path(tempfile.mkdtemp(prefix="jarvis-run-", dir="/var/tmp"))
    still_needed = False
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
        inner, places = without_places([argv[0], "--unshare-user", "--uid", str(os.getuid()), "--gid", str(os.getgid()), *argv[1:]])
        script.append("exec " + shlex.join(inner))
        started = time.time_ns()
        code, timed_out, out, err = _run(
            ["unshare", "--user", "--map-root-user", "--mount", "bash", "-c", 's=$JARVIS_LAYER; unset JARVIS_LAYER; eval "$s"'],
            env={**env, **places, "JARVIS_LAYER": "\n".join(script), "JARVIS_ENDED": str(stage / "ended")}, timeout_s=timeout_s)
        if not (stage / "laid").exists():
            raise LayerUnavailable(err.strip() or "the layer could not be laid over the disk")
        run = f"{time.strftime('%Y%m%dT%H%M%S')}-{stage.name.removeprefix('jarvis-run-')}"
        wanted = [step for index, layer in enumerate(layers)
                  for step in _wanted(stage / f"up{index}", layer, _aside(layer, run))]
        steps, left = _put_in_place(wanted, started)
        still_needed = any(Path(kept).is_relative_to(stage) for _path, kept in left)
        ended = (stage / "ended").read_text(encoding="utf-8") if (stage / "ended").exists() else ""
        return UndoableRun(code, timed_out, out, err, steps, left, ended)
    finally:
        if not still_needed:
            _remove_stage(stage)


def not_covered(command: str, cwd: Path) -> list[str]:
    """Places the command names or works in, where what it does cannot be taken back."""
    home = Path.home()
    said = re.sub(r"(?<![\w/])~(?=/)|\$HOME\b|\$\{HOME\}", str(home), command)
    places = [*_live_folders(), Path("/tmp"), Path("/var/tmp"), Path("/opt"), Path("/srv")]
    words = {Path(os.path.normpath(cwd / word)) for word in re.split(r"[\s'\"=;|&<>()]+", said) if word and not word.startswith("-")}
    named = [place for place in places if cwd.is_relative_to(place) or any(word.is_relative_to(place) for word in words)]
    return [str(place).replace(str(home), "~", 1) for place in named]


def plain_move(command: str, cwd: Path, kept_out: list[Path]) -> UndoableRun | None:
    """`mv a b` alone, on one disk and over nothing: a rename, at any size. None when it is anything else."""
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    words = [word for word in words if word not in {"-v", "-n", "-i", "-f", "--"}]
    if len(words) != 3 or words[0] != "mv" or re.search(r"[;&|<>$`*?\[{\n\\!#]", command):
        return None
    if words[1].rstrip("/").split("/")[-1] in {"", ".", ".."}:
        return None
    home = Path.home()
    places = [cwd / (home / word[2:] if word.startswith("~/") else word) for word in words[1:]]
    if any(word.startswith(("-", "~")) and not word.startswith("~/") for word in words[1:]) \
            or words[2].endswith("/") and not places[1].is_dir():
        return None
    source, target = places[0].parent.resolve() / places[0].name, places[1]
    target = target.resolve() / source.name if target.is_dir() else target.parent.resolve() / target.name
    layer = next((layer for layer in _layers() if source.is_relative_to(layer) and target.is_relative_to(layer)), None)
    apart = [*kept_out, *_live_folders()]
    if layer is None or source == layer or not os.path.lexists(source) or os.path.lexists(target) or not target.parent.is_dir() \
            or target.is_relative_to(source) \
            or any(one.is_relative_to(place) or place.is_relative_to(one) for one in (source, target) for place in apart):
        return None
    try:
        os.rename(source, target)
    except OSError:
        return None  # on the layer, where it is told why
    return UndoableRun(0, False, "", "", [{"kind": "moved", "path": str(target), "aside": str(source)}])


def without_places(argv: list[str]) -> tuple[list[str], dict[str, str]]:
    """The same bubblewrap command with its folders told in a variable: `pkill -f folder` would find it by their names."""
    if "--" not in argv:
        return argv, {}
    end = argv.index("--")
    start = ('exec 9< <(printf "%s\\n" "$JARVIS_PLACES" | tr "\\n" "\\0"); unset JARVIS_PLACES; '
             'b=$1; shift; exec "$b" --args 9 -- "$@"')
    return ["bash", "-c", start, "bash", argv[0], *argv[end + 1:]], {"JARVIS_PLACES": "\n".join(argv[1:end])}


def _run(argv: list[str], *, env: dict[str, str], timeout_s: float) -> tuple[int, bool, str, str]:
    python = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else sys.executable
    process = subprocess.Popen([python, "-I", "-S", "-", *argv], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, start_new_session=True)
    try:
        out, err = process.communicate(_UNTIL_THE_LAST.encode(), timeout=timeout_s)
        timed_out = False
    except subprocess.TimeoutExpired:
        process.send_signal(signal.SIGUSR1)  # it ends all the others first
        out, err = process.communicate()
        timed_out = True
    return (-1 if timed_out else process.returncode, timed_out, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"))


def _remove_stage(stage: Path) -> None:
    for folder, folders, _names in os.walk(stage):  # some come without the permission to delete in them
        for name in folders:
            if not (inside := Path(folder) / name).is_symlink():
                os.chmod(inside, 0o700)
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
        source, target, keep = Path(entry.path), real / entry.name, aside / entry.name
        info = entry.stat(follow_symlinks=False)
        if entry.name in _LEFTOVERS and not stat.S_ISCHR(info.st_mode):
            continue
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


def _files_in(folder: Path) -> list[Path]:
    found = []
    for place, folders, names in os.walk(folder):
        folders[:] = sorted(name for name in folders if name not in _LEFTOVERS)
        found += [Path(place) / name for name in sorted(names)]
        found += [Path(place) / name for name in folders if (Path(place) / name).is_symlink()]
    return found


def _changed_since(path: Path, moment: int) -> bool:
    """Whether somebody wrote it, or any file in it, after `moment`."""
    folder = path.is_dir() and not path.is_symlink()
    for file in _files_in(path) if folder else [path]:
        try:
            info = file.lstat()
        except OSError:
            continue
        if max(info.st_mtime_ns, info.st_ctime_ns) > moment:
            return True
    return False


def _looks(path: Path) -> str:
    """How a file or a folder is now, to recognise later that nobody touched it. A rename alone does not change it."""
    seen = hashlib.sha256()
    windows = path.is_relative_to("/mnt")  # there a file has no number of its own
    for file in _files_in(path) if path.is_dir() and not path.is_symlink() else [path]:
        info = file.lstat()
        seen.update(repr((str(file.relative_to(path)), info.st_size, info.st_mtime_ns, 0 if windows else info.st_ino)).encode())
    return seen.hexdigest()


def created_step(path: Path) -> dict[str, Any]:
    """Something new made without a layer, as a step that can be taken back."""
    layer = next((layer for layer in _layers() if path.is_relative_to(layer)), path.parent)
    aside = _aside(layer, f"{time.strftime('%Y%m%dT%H%M%S')}-{os.urandom(4).hex()}") / path.name
    return {"kind": "created", "path": str(path), "aside": str(aside), "looks": _looks(path)}


def _move(source: Path, target: Path) -> None:
    """All of it or nothing: a move that fails leaves both places as they were."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(target):
        raise FileExistsError(errno.EEXIST, "already there", str(target))
    try:
        os.rename(source, target)
    except OSError as exc:
        if exc.errno == errno.EXDEV:
            _move_to_another_disk(source, target)
        elif exc.errno in {errno.EACCES, errno.EPERM}:
            _move_what_is_read_only(source, target)
        else:
            raise


def _move_what_is_read_only(source: Path, target: Path) -> None:
    """A folder without the permission to write cannot change place, nor can what is in it."""
    folders = [source.parent, target.parent, *([source] if source.is_dir() and not source.is_symlink() else [])]
    before = {folder: stat.S_IMODE(folder.stat().st_mode) for folder in dict.fromkeys(folders)}
    moved = False
    try:
        for folder, mode in before.items():
            os.chmod(folder, mode | stat.S_IRWXU)
        os.rename(source, target)
        moved = True
    finally:
        for folder, mode in before.items():
            os.chmod(target if moved and folder == source else folder, mode)


def _move_to_another_disk(source: Path, target: Path) -> None:
    mark = os.urandom(4).hex()
    copy, gone = target.with_name(f".jarvis-new-{mark}"), source.with_name(f".jarvis-old-{mark}")
    try:
        if source.is_dir() and not source.is_symlink():
            shutil.copytree(source, copy, symlinks=True)
        else:
            shutil.copy2(source, copy, follow_symlinks=False)
        os.rename(copy, target)
    except (OSError, shutil.Error) as exc:
        _delete(copy)
        raise OSError(errno.EIO, f"not copied: {exc}", str(source)) from exc
    try:
        os.rename(source, gone)
    except OSError:
        _delete(target)
        raise
    _delete(gone)


def _delete(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)


class _Moves:
    """Moves that belong together: if one fails, those before it are made again in the other direction."""

    def __init__(self) -> None:
        self._back: list[Callable[[], None]] = []

    def move(self, source: Path, target: Path) -> None:
        _move(source, target)
        self._back.append(lambda: _move(target, source))

    def mode(self, path: Path, mode: int) -> None:
        before = stat.S_IMODE(path.stat().st_mode)
        os.chmod(path, mode)
        self._back.append(lambda: os.chmod(path, before))

    def back(self) -> None:
        for one in reversed(self._back):
            one()
        self._back.clear()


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


def _repository(path: Path) -> str | None:
    """The `.git` that keeps the history of a file, one for all the worktrees of a repository."""
    if ".git" in path.parts:
        return str(Path(*path.parts[: path.parts.index(".git") + 1]))
    for folder in path.parents:
        mark = folder / ".git"
        if mark.is_dir():
            return str(mark)
        if mark.is_file():  # a linked worktree
            told = mark.read_text(encoding="utf-8", errors="replace").removeprefix("gitdir:").strip()
            place = Path(os.path.normpath(folder / told))
            return str(Path(*place.parts[: place.parts.index(".git") + 1])) if ".git" in place.parts else str(place)
    return None


def _put_in_place(wanted: list[dict[str, Any]], started: int) -> tuple[list[dict[str, Any]], list[tuple[str, str]]]:
    """What was moved in place, and what was not: another program wrote it meanwhile, or holds it open."""
    done: list[dict[str, Any]] = []
    left: list[tuple[str, str]] = []
    # What git did is true only together: a branch lives in one of two files, a stash takes the edits out of the others.
    repositories = {step["path"]: _repository(Path(step["path"])) for step in wanted}
    by_git = {repositories[step["path"]] for step in wanted if ".git" in Path(step["path"]).parts}
    together: dict[str, list[dict[str, Any]]] = {}
    # A folder made read-only takes its permissions after what goes in it.
    for step in sorted(wanted, key=lambda step: step["kind"] == "mode"):
        repository = repositories[step["path"]]
        together.setdefault(repository if repository and repository in by_git else step["path"], []).append(step)
    for whole, steps in together.items():
        moves = _Moves()
        sources = [Path(step.pop("from", "")) for step in steps]
        try:
            if any(step["kind"] in {"changed", "removed"} and _changed_since(Path(step["path"]), started) for step in steps):
                raise FileExistsError(errno.EEXIST, "written meanwhile", whole)
            for step, source in zip(steps, sources, strict=True):
                _put(step, source, moves)
        except OSError:
            moves.back()
            kept = [version for step, source in zip(steps, sources, strict=True) if (version := _keep_version(source, step))]
            left.append((whole, os.path.commonpath(kept) if kept else ""))
            continue
        done += steps
    return done, left


def _put(step: dict[str, Any], source: Path, moves: _Moves) -> None:
    path = Path(step["path"])
    if step["kind"] == "mode":
        moves.mode(path, step["after"])
        return
    if step["kind"] != "created":
        moves.move(path, Path(step["aside"]))
    if step["kind"] != "removed":
        _clean(source)
        moves.move(source, path)
        step["looks"] = _looks(path)


def _keep_version(source: Path, step: dict[str, Any]) -> str:
    if step["kind"] in {"removed", "mode"}:
        return ""
    kept = Path(step["aside"])
    kept = kept.with_name(f"{kept.name}.from-command")
    try:
        _move(source, kept)
    except OSError:
        return str(source)
    return str(kept)


def take_back(steps: list[dict[str, Any]]) -> None:
    """Every file as it was, or nothing at all. What the command had made is set aside too, never destroyed.

    Files touched afterwards by somebody else stop it before anything moves, and so does an original no longer kept."""
    later = []
    for step in steps:
        path = Path(step["path"])
        if step["kind"] == "removed" and os.path.lexists(path) or step["kind"] == "moved" and os.path.lexists(step["aside"]):
            later.append(step["path"])
        elif step["kind"] in {"created", "changed"} and (not os.path.lexists(path) or _looks(path) != step["looks"]):
            later.append(step["path"])
        if step["kind"] == "moved" and not os.path.lexists(path):
            raise FileNotFoundError(errno.ENOENT, "no longer there", step["path"])
        if step["kind"] in {"removed", "changed"} and not os.path.lexists(step["aside"]):
            raise FileNotFoundError(errno.ENOENT, "the original is no longer kept", step["path"])
    if later:
        raise ChangedMeanwhile(", ".join(later))
    moves = _Moves()
    try:
        for step in reversed(steps):
            path = Path(step["path"])
            if step["kind"] == "mode":
                if path.exists():
                    moves.mode(path, step["before"])
                continue
            kept = Path(step["aside"])
            if step["kind"] == "moved":
                moves.move(path, kept)
                continue
            if step["kind"] != "removed":
                moves.move(path, kept.with_name(f"{kept.name}.after"))
            if step["kind"] != "created":
                moves.move(kept, path)
    except OSError:
        moves.back()
        raise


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
    cutoff = time.time() - days * 86_400
    for folder in {Path("/var/tmp"), *(_aside(layer, "x").parent for layer in _layers())}:
        try:
            for entry in os.scandir(folder):
                if folder == Path("/var/tmp") and not entry.name.startswith("jarvis-run-"):
                    continue
                if entry.stat(follow_symlinks=False).st_ctime < cutoff:
                    shutil.rmtree(entry.path, ignore_errors=True) if entry.is_dir(follow_symlinks=False) else os.unlink(entry.path)
        except OSError:
            continue


def tell_changes(steps: list[dict[str, Any]]) -> tuple[list[str], list[tuple[str, str]]]:
    """One line for each file touched, and the difference for those that can be read."""
    from app.modules.workspace_actions.local_shell_actions import protect_diff, redact_sensitive_text

    home = str(Path.home())
    signs = {"created": "+", "changed": "~", "removed": "−", "mode": "~", "moved": "→"}
    lines = [
        redact_sensitive_text(
            f"{signs[step['kind']]} {str(step['path']).replace(home, '~', 1)}"
            + (f" (era {str(step['aside']).replace(home, '~', 1)})" if step["kind"] == "moved" else "")
        )
        for step in steps
    ]
    differences = []
    for step in steps:
        name = str(step["path"]).replace(home, "~", 1)
        before = "" if step["kind"] == "created" else _text(Path(step.get("aside", "")))
        after = "" if step["kind"] == "removed" else _text(Path(step["path"]))
        if step["kind"] in {"mode", "moved"} or before is None or after is None or before == after:
            continue
        raw_diff = "\n".join(difflib.unified_diff(before.splitlines(), after.splitlines(), f"{name} (prima)",
                                                  f"{name} (dopo)", lineterm=""))
        differences.append((redact_sensitive_text(name), protect_diff(raw_diff, before, after)))
    return lines, differences


def _text(path: Path) -> str | None:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > _DIFF_FILE_BYTES:
            return None
        return path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
