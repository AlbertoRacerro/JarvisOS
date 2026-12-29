"""Run a command that needs the internet where there is nothing private to send.

It sees the programs of the computer and one new empty folder: no home, no other disks, no credentials, no running
programs. Its only way out is a small proxy that reaches public addresses, never this computer or the home network. What
it downloads stays in that folder, where every later command can read it.
"""
from __future__ import annotations

import os
import re
import select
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

from app.modules.workspace_actions.undoable_run import UndoableRun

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


def what_must_not_leave(command: str, workspace_id: str | None) -> str | None:
    """The text of the command leaves too, in its addresses: what in it is private, in words the model can act on."""
    from app.core import packs
    from app.modules.agents.hermes.ip_boundary import _KNOWN_SECRET_RE
    from app.modules.consult.outgoing_query import prepare_outgoing_query, search_words_in

    seen, text = [command], command
    for _ in range(3):
        text = urllib.parse.unquote_plus(text)
        if text == seen[-1]:
            break
        seen.append(text)
    for form in seen:
        if _KNOWN_SECRET_RE.search(form):
            return "The command contains a key or a password, so it did not run. The same command without it works."
        if packs.mentions_pack_term(form) or packs.mentions_pack_term(" ".join(form.split())):
            return "The command names the project, so it did not run. The same command with general words works."
    for url in _URL_RE.findall(command):
        asked = search_words_in(url)
        if asked and prepare_outgoing_query(asked, workspace_id).text != " ".join(asked.split()):
            return "An address in the command searches for something too close to the project, so it did not run. General words work."
    return None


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


def run_on_internet(command: str, *, env: dict[str, str], timeout_s: float,
                    connect: Callable[[str, int], socket.socket] = _connect) -> tuple[UndoableRun, Path]:
    """The run and the folder where it worked. An empty folder is not left behind."""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise RuntimeError("bubblewrap is missing: a command cannot reach the internet safely")
    folder = Path.home() / _FOLDER / time.strftime("%Y%m%d-%H%M%S")
    while folder.exists():
        folder = folder.with_name(f"{folder.name}b")
    folder.mkdir(parents=True)
    stage = Path(tempfile.mkdtemp(prefix="jarvis-net-", dir="/var/tmp"))
    proxy = _Proxy(stage / "way-out", connect)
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
        (stage / "door.py").write_text(_DOOR, encoding="utf-8")
        argv += ["--ro-bind", str(stage), "/tmp/way", "--bind", str(folder), str(folder), "--chdir", str(folder)]
        through = f"http://127.0.0.1:{_PORT}"
        inside = {**{name: value for name, value in env.items() if name in {"PATH", "LANG", "TERM", "TZ"}},
                  "HOME": "/tmp/home", "PYTHONUNBUFFERED": "1", "GIT_TERMINAL_PROMPT": "0", "PAGER": "cat",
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
    finally:
        proxy.close()
        shutil.rmtree(stage, ignore_errors=True)
        if not any(folder.iterdir()):
            folder.rmdir()
    steps: list[dict[str, Any]] = []
    if folder.exists():
        from app.modules.workspace_actions.undoable_run import set_aside_place

        steps = [{"kind": "created", "path": str(folder), "aside": str(set_aside_place(folder)), "at": time.time_ns()}]
    return UndoableRun(-1 if timed_out else process.returncode, timed_out, out.decode("utf-8", "replace"),
                       err.decode("utf-8", "replace"), steps), folder
