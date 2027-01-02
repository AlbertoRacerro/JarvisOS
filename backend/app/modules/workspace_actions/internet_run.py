"""Run a command that needs the internet where there is nothing private to send.

It sees the programs of the computer and one new empty folder: no home, no other disks, no credentials, no running
programs, and no other command sees its folder until it ends. Its only way out is a small proxy that reaches public addresses, never this computer or the home network. What
it downloads stays in that folder, where every later command can read it.
"""
from __future__ import annotations

import os
import re
import select
import shlex
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.modules.workspace_actions.undoable_run import UndoableRun, _move, created_step

_FOLDER = "Scaricati-Jarvis"
_PORT = 3128
_PORTS_OUTSIDE = frozenset({80, 443})
_URL_RE = re.compile(r"https?://[^\s'\"<>|;)\\]+")
_SYSTEM = ("/usr", "/etc/ssl", "/etc/ca-certificates", "/etc/alternatives", "/etc/ld.so.cache", "/etc/ld.so.conf",
           "/etc/ld.so.conf.d", "/etc/mime.types")
# Inside the sandbox programs speak to this door; it hands each connection to the proxy outside.
_DOOR = """
import socket, sys, threading
def pour(a, b):
    try:
        while data := a.recv(65536):
            b.sendall(data)
    except OSError:
        pass
    finally:
        try:
            b.shutdown(socket.SHUT_WR)
        except OSError:
            pass
door = socket.create_server(("127.0.0.1", int(sys.argv[2])), backlog=64)
while True:
    inside, _ = door.accept()
    outside = socket.socket(socket.AF_UNIX)
    try:
        outside.connect(sys.argv[1])
    except OSError:
        inside.close()
        continue
    threading.Thread(target=pour, args=(inside, outside), daemon=True).start()
    threading.Thread(target=pour, args=(outside, inside), daemon=True).start()
"""


def what_must_not_leave(command: str, workspace_id: str | None, what: str = "command", done: str = "run") -> str | None:
    """All a command can send is its own text: what in it is private, in words the model can act on."""
    from app.core import packs
    from app.modules.agents.hermes.ip_boundary import _KNOWN_SECRET_RE
    from app.modules.consult.outgoing_query import tells_something_private

    seen, text = [command], command
    for _ in range(3):
        text = urllib.parse.unquote_plus(text)
        if text == seen[-1]:
            break
        seen.append(text)
    for form in seen:
        if _KNOWN_SECRET_RE.search(form):
            return f"The {what} contains a key or a password, so it did not {done}. The same {what} without it works."
        if packs.mentions_pack_term(form) or packs.mentions_pack_term(" ".join(form.split())):
            return f"The {what} names the project, so it did not {done}. The same {what} with general words works."
    if not _says_something(seen[-1]):
        return None
    told = tells_something_private(seen[-1], workspace_id)
    if told is None:
        return f"The check of what leaves this computer did not answer, so the {what} did not {done}. It can be tried again."
    if told:
        return f"The {what} tells something of the project ({told}), so it did not {done}. With general words or values it works."
    return None


_WORDS_RE = re.compile(r"[^\W\d_]{3,}")
_TEXT_RE = re.compile(r"<<-?\s*(['\"]?)(\w+)\1(.*?)^\s*\2\s*$|'([^']*)'|\"((?:\\.|[^\"\\])*)\"", re.S | re.M)


_LOCAL = frozenset("ls cat head tail wc grep cd mkdir tar unzip gunzip sha256sum md5sum file sort uniq cut tr true echo printf rm mv "
                   "jq pdftotext du test sed".split())
# Commands that only fetch, with the options that add nothing to what leaves: those with a value, then those without.
_FETCH: tuple[tuple[str, str, str], ...] = (
    ("curl", r"-[sSLfOIkvig#]*[om]|--(?:output|max-time|connect-timeout|retry|output-dir)",
     r"-[sSLfOIkvig#]+|--(?:compressed|location|silent|fail|show-error|head|remote-name|create-dirs)"),
    ("wget", r"-[qcN]*[OPTt]|--(?:timeout|tries)", r"-(?:[qcN]+|nv|nc)|--(?:quiet|no-verbose|show-progress|timeout=\d+|tries=\d+)"),
    ("git clone", r"--(?:depth|branch|filter)|-b", r"-q|--(?:quiet|single-branch|recursive|recurse-submodules|bare|depth=\d+|filter=[\w:]+)"),
    ("git ls-remote", r"(?!)", r"-[qht]|--(?:tags|heads|quiet|refs)"),
    ("pip", r"-[dt]|--(?:target|dest)", r"-[qU]+|--(?:quiet|upgrade|user|no-deps|break-system-packages|no-cache-dir|only-binary=:all:)"),
    ("npm", r"(?!)", r"-[gDs]|--(?:silent|global|no-audit|no-fund)"),
)
_ADDRESS_RE = re.compile(r"(?:https?://)?[\w-]+(?:\.[\w-]+)+(?::\d+)?(?:/[^\s?#@]*)?(?:#[\w-]*)?")
_PACKAGE_RE = re.compile(r"@?[\w.-]+(?:/[\w.-]+)?(?:\[[\w,]+\])?(?:(?:==|>=|<=|~=|@)[\w.^~]+)?")


def _expands(command: str) -> bool:
    """Whether the shell could build other text from this one: `$`, backticks, heredocs, an escape. Inside single quotes
    nothing expands, and in double quotes a backslash before an ordinary character is only itself (`grep -E "\\bNu\\b"`)."""
    single = double = False
    for index, char in enumerate(command):
        if single:
            single = char != "'"
        elif char == "'" and not double:
            single = True
        elif char == '"':
            double = not double
        elif char == "`" or command.startswith("<<", index) or (
                char == "$" and re.match(r"[\w{(?!@*#$-]", command[index + 1:index + 2])):  # a closing "$" is only itself
            return True
        elif char == "\\" and not (double and command[index + 1:index + 2] not in {"$", "`", '"', "\\", "\n", ""}):
            return True
    return False


def _says_something(command: str) -> bool:
    """False only for fetching from plain addresses and installing by name. Anything else may carry words or numbers."""
    if _expands(command):
        return True
    try:
        reader = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=True)
        reader.whitespace_split = True
        reader.commenters = ""
        words = list(reader)
    except ValueError:
        return True
    part: list[str] = []
    arrow = False
    for word in [*words, ";"]:
        if arrow or re.fullmatch(r"&?[<>]+&?", word):  # where the output goes, here
            if not arrow and part and part[-1] in {"1", "2"}:
                part.pop()
            arrow = not arrow
            continue
        if not re.fullmatch(r"[;&|()]+", word):
            part.append(word)
            continue
        if part and part[0] not in _LOCAL and not _only_fetches(part):
            return True
        part = []
    return False


def _only_fetches(words: list[str]) -> bool:
    if len(words) >= 3 and words[0] in ("python3", "python") and words[1] == "-m" and words[2] == "pip":
        words = words[2:]
    name = " ".join(words[:2]) if words[0] == "git" else words[0].replace("pip3", "pip")
    known = next((entry for entry in _FETCH if entry[0] == name), None)
    if known is None:
        return False
    rest = words[2:] if words[0] in {"git", "pip", "pip3", "npm"} else words[1:]
    if name in {"pip", "npm"} and (words[1:2] or [""])[0] not in {"install", "download", "view", "pack", "ci"}:
        return False
    plain: list[str] = []
    values = iter(rest)
    for word in values:
        if not word.startswith("-"):
            plain.append(word)
        elif re.fullmatch(known[1], word):
            next(values, None)
        elif not re.fullmatch(known[2], word):
            return False
    if name == "git clone":
        plain = plain[:1]  # then comes the name of the folder here
    return all(_PACKAGE_RE.fullmatch(word) if name in {"pip", "npm"} else _plain_address(word) for word in plain)


def _plain_address(word: str) -> bool:
    if not _ADDRESS_RE.fullmatch(word):
        return False
    from app.modules.consult.outgoing_query import has_quantity, search_words_in

    if search_words_in(word if "://" in word else f"https://{word}") or has_quantity(re.sub(r"[-_+/]", " ", word)):
        return False
    path = re.sub(r"^(?:https?://)?[^/]+", "", word)
    numbers = [piece for piece in path.split("/") if re.fullmatch(r"[\d.,-]+", piece)]
    return len(numbers) < 2 and len(re.findall(r"[^\W\d_]{3,}", path)) < 8


def _public_addresses(host: str, port: int) -> list[tuple[Any, ...]]:
    from app.modules.agents.hermes.browser_page_tool import _is_safe_global_ip

    found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not found or any(not _is_safe_global_ip(str(item[4][0])) for item in found):
        raise OSError("not a public address")
    return [(item[0], item[4]) for item in found]


def _connect(host: str, port: int) -> socket.socket:
    if port not in _PORTS_OUTSIDE:
        raise OSError("only web addresses")
    problem: OSError = OSError("no address")
    for family, address in _public_addresses(host, port):
        reached = socket.socket(family, socket.SOCK_STREAM)
        reached.settimeout(20)
        try:
            reached.connect(address)  # the address just checked, not the name again
            reached.settimeout(None)
            return reached
        except OSError as exc:
            reached.close()
            problem = exc
    raise problem


def _pour(one: socket.socket, other: socket.socket) -> None:
    ends = {one: other, other: one}
    while ends:
        ready, _, _ = select.select(list(ends), [], [], 600)
        if not ready:
            return
        for end in ready:
            data = end.recv(65_536)
            if data:
                ends[end].sendall(data)
            else:
                target = ends.pop(end)
                try:
                    target.shutdown(socket.SHUT_WR)
                except OSError:
                    return


def _serve(client: socket.socket, connect: Callable[[str, int], socket.socket]) -> None:
    outside: socket.socket | None = None
    try:
        client.settimeout(60)
        head = b""
        while b"\r\n\r\n" not in head:
            data = client.recv(65_536)
            # cap: prevents unbounded memory growth waiting for the HTTP header terminator (256 KiB exceeds standard HTTP headers)
            if not data or len(head) > 262_144:
                return
            head += data
        client.settimeout(None)
        first, _, rest = head.partition(b"\r\n")
        method, target, version = first.decode("latin-1").split(" ", 2)
        try:
            if method.upper() == "CONNECT":
                host, _, port = target.rpartition(":")
                outside = connect(host.strip("[]"), int(port))
                client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                if after := rest.partition(b"\r\n\r\n")[2]:
                    outside.sendall(after)
            else:
                parts = urllib.parse.urlsplit(target)
                outside = connect(parts.hostname or "", parts.port or 80)
                path = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
                # One request for each connection: the next might be for another site.
                headers, _, body = rest.partition(b"\r\n\r\n")
                kept = [line for line in headers.split(b"\r\n") if not line.lower().startswith((b"proxy-", b"connection:"))]
                outside.sendall(b"\r\n".join([f"{method} {path} {version}".encode("latin-1"), *kept, b"Connection: close"])
                                + b"\r\n\r\n" + body)
        except (OSError, ValueError) as exc:
            client.sendall(f"HTTP/1.1 502 Not reached\r\nContent-Length: 0\r\nX-Reason: {type(exc).__name__}\r\n\r\n".encode())
            return
        _pour(client, outside)
    except (OSError, ValueError):
        return
    finally:
        client.close()
        if outside is not None:
            outside.close()


class _Proxy:
    def __init__(self, path: Path, connect: Callable[[str, int], socket.socket]) -> None:
        self._listener = socket.socket(socket.AF_UNIX)
        self._listener.bind(str(path))
        self._listener.listen(64)
        self._connect = connect
        threading.Thread(target=self._accept, name="jarvis-internet-run", daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                client, _ = self._listener.accept()
            except OSError:
                return
            threading.Thread(target=_serve, args=(client, self._connect), daemon=True).start()

    def close(self) -> None:
        try:
            self._listener.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._listener.close()


def way_out_folder() -> Path:
    """Where commands with the internet work. The others see it empty: a file laid here by them would find the way out."""
    folder = Path("/var/tmp") / f"jarvis-internet-{os.getuid()}"
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink() or folder.stat().st_uid != os.getuid():
        raise RuntimeError(f"{folder} belongs to somebody else")
    return folder


def _new_folder(parent: Path) -> Path:
    """Made at once, so that two commands started together do not choose the same one."""
    parent.mkdir(exist_ok=True)
    name = time.strftime("%Y%m%d-%H%M%S")
    while True:
        try:
            (parent / name).mkdir()
            return parent / name
        except FileExistsError:
            name += "b"


def _pdf_reader_folders() -> list[Path]:
    """The folders of pypdfium2, the library that reads every PDF here: public code, mounted read-only."""
    import importlib.util

    found = importlib.util.find_spec("pypdfium2")
    if found is None or not found.origin:
        return []
    packages = Path(found.origin).resolve().parent.parent
    return [folder for name in ("pypdfium2", "pypdfium2_raw", "pypdfium2_cfg") if (folder := packages / name).is_dir()]


def run_on_internet(command: str, *, env: dict[str, str], timeout_s: float,
                    connect: Callable[[str, int], socket.socket] = _connect) -> tuple[UndoableRun, Path]:
    """The run and the folder where it worked. An empty folder is not left behind."""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise RuntimeError("bubblewrap is missing: a command cannot reach the internet safely")
    folder = _new_folder(Path.home() / _FOLDER)
    stage = Path(tempfile.mkdtemp(dir=way_out_folder()))
    work, way = stage / "work", stage / "way"
    work.mkdir()
    way.mkdir()
    proxy = _Proxy(way / "way-out", connect)
    try:
        argv = [bwrap, "--unshare-all", "--die-with-parent", "--new-session", "--proc", "/proc", "--dev", "/dev",
                "--tmpfs", "/tmp", "--dir", "/tmp/home"]
        for name in _SYSTEM:
            if Path(name).exists():
                argv += ["--ro-bind", name, name]
        for name in ("/bin", "/sbin", "/lib", "/lib64"):
            argv += ["--symlink", f"usr{name}", name]
        node = Path.home() / ".nvm" / "versions"
        if node.is_dir():
            argv += ["--ro-bind", str(node), str(node)]
        readers = _pdf_reader_folders()
        for reader in readers:  # the PDF reader this program uses, read-only: nothing to install before opening a paper
            argv += ["--ro-bind", str(reader), f"/tmp/readers/{reader.name}"]
        (way / "door.py").write_text(_DOOR, encoding="utf-8")
        argv += ["--ro-bind", str(way), "/tmp/way", "--bind", str(work), str(folder), "--chdir", str(folder)]
        through = f"http://127.0.0.1:{_PORT}"
        inside = {**{name: value for name, value in env.items() if name in {"PATH", "LANG", "TERM", "TZ"}},
                  "HOME": "/tmp/home", "PYTHONUNBUFFERED": "1", **({"PYTHONPATH": "/tmp/readers"} if readers else {}), "GIT_TERMINAL_PROMPT": "0", "PAGER": "cat",
                  **{name: through for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")}}
        argv += ["--clearenv", *(part for name, value in inside.items() for part in ("--setenv", name, value))]
        start = (f"/usr/bin/python3 -I /tmp/way/door.py /tmp/way/way-out {_PORT} </dev/null >/dev/null 2>&1 & "
                 f"for _ in $(seq 50); do (exec 3<>/dev/tcp/127.0.0.1/{_PORT}) 2>/dev/null && break; sleep 0.05; done; "
                 'exec bash -c "$1"')
        argv += ["--", "bash", "-c", start, "jarvis", command]
        process = subprocess.Popen(argv, env={"PATH": "/usr/bin:/bin"}, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, start_new_session=True)
        try:
            out, err = process.communicate(timeout=timeout_s)
            timed_out = False
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            out, err = process.communicate()
            timed_out = True
        if any(work.iterdir()):
            _move(work, folder.with_name(f".{folder.name}"))
            os.rename(folder.with_name(f".{folder.name}"), folder)  # onto the empty one kept for it
    finally:
        proxy.close()
        shutil.rmtree(stage, ignore_errors=True)
        if not any(folder.iterdir()):
            folder.rmdir()
    steps = [created_step(folder)] if folder.exists() else []
    return UndoableRun(-1 if timed_out else process.returncode, timed_out, out.decode("utf-8", "replace"),
                       err.decode("utf-8", "replace"), steps), folder
