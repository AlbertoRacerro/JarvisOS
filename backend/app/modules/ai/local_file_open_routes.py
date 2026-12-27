"""Localhost-only operator endpoints to open or reveal allowed local files on user click.

Never exposed as an LLM tool: only called by the frontend when the user clicks
a file link chip in chat. Every path is validated against ``pc_document_roots()``
and the deterministic denylist + symlink containment check.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.modules.agents.hermes.document_chat import is_pc_access_enabled, pc_document_roots
from app.modules.agents.hermes.local_documents import resolve_safe_local_path

router = APIRouter(prefix="/local-files", tags=["local-files"])

_LOCAL_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})


class LocalFileOpenRequest(BaseModel):
    path: str = Field(min_length=1, max_length=1024)


class LocalFileOpenResponse(BaseModel):
    ok: bool = True
    action: Literal["open", "reveal"]
    alias_path: str


class LocalFileRootsResponse(BaseModel):
    enabled: bool
    aliases: list[str]


def _require_loopback(request: Request) -> None:
    host = request.client.host if request.client else ""
    if host not in _LOCAL_HOSTS:
        raise HTTPException(status_code=403, detail="Local file actions are only available from localhost.")


def _to_windows_path(target: Path) -> str | None:
    if sys.platform == "win32":
        return str(target)
    wslpath = shutil.which("wslpath")
    if not wslpath:
        return None
    try:
        proc = subprocess.run([wslpath, "-w", str(target)], capture_output=True, text=True, timeout=3, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    value = proc.stdout.strip()
    return value if proc.returncode == 0 and value else None


_WSL_INTEROP_RE = re.compile(r"^(\d+)_interop$")


def _is_live_wsl_interop_socket(sock_path: str) -> bool:
    if not sock_path:
        return False
    p = Path(sock_path)
    if not p.exists():
        return False
    match = _WSL_INTEROP_RE.match(p.name)
    if not match:
        return True
    pid = match.group(1)
    # In WSL2, /run/WSL/<pid>_interop stays valid while its owning /proc/<pid> process is alive.
    return Path(f"/proc/{pid}").is_dir()


def _live_wsl_interop_env() -> dict[str, str]:
    """Ensure WSL_INTEROP points to a live /run/WSL/*_interop socket even for detached servers."""
    env = os.environ.copy()
    current = env.get("WSL_INTEROP", "")
    if current and _is_live_wsl_interop_socket(current):
        return env
    wsl_dir = Path("/run/WSL")
    if not wsl_dir.is_dir():
        return env
    candidates = sorted(
        (p for p in wsl_dir.glob("*_interop") if p.exists()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for candidate in candidates:
        cand_str = str(candidate)
        if _is_live_wsl_interop_socket(cand_str):
            env["WSL_INTEROP"] = cand_str
            return env
    return env


def _find_windows_binary(name: str, fallback: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    candidate = Path(fallback)
    return str(candidate) if candidate.is_file() else None


def _launch_local_file(target: Path, *, reveal: bool) -> None:
    if sys.platform == "win32":
        if reveal:
            subprocess.Popen(["explorer.exe", f"/select,{target}"], close_fds=True)  # noqa: S603, S607
        else:
            os.startfile(str(target))  # type: ignore[attr-defined]
        return
    explorer = _find_windows_binary("explorer.exe", "/mnt/c/Windows/explorer.exe")
    cmd_exe = _find_windows_binary("cmd.exe", "/mnt/c/Windows/System32/cmd.exe")
    if explorer or cmd_exe:
        win_path = _to_windows_path(target)
        if not win_path:
            raise HTTPException(status_code=500, detail="Could not translate path for Windows Explorer.")
        env = _live_wsl_interop_env()
        if reveal and explorer:
            args = [explorer, f"/select,{win_path}"]
        elif not reveal and cmd_exe:
            args = [cmd_exe, "/c", "start", "", win_path]
        else:
            args = [explorer or cmd_exe or "explorer.exe", win_path]
        subprocess.Popen(args, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)  # noqa: S603
        return
    opener = shutil.which("xdg-open")
    if opener:
        open_target = str(target.parent if reveal and target.is_file() else target)
        subprocess.Popen([opener, open_target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)  # noqa: S603
        return
    raise HTTPException(status_code=501, detail="No local file opener available in this environment.")


@router.get("/roots", response_model=LocalFileRootsResponse)
def list_local_file_roots(request: Request) -> LocalFileRootsResponse:
    _require_loopback(request)
    roots = pc_document_roots()
    return LocalFileRootsResponse(enabled=bool(roots) or is_pc_access_enabled(), aliases=sorted(roots.keys()))


@router.post("/open", response_model=LocalFileOpenResponse)
def open_local_file(payload: LocalFileOpenRequest, request: Request) -> LocalFileOpenResponse:
    _require_loopback(request)
    roots = pc_document_roots()
    resolved = resolve_safe_local_path(payload.path, roots, allow_missing_leaf=False)
    if resolved is None:
        raise HTTPException(status_code=403, detail="Path is outside allowed local roots or blocked by security policy.")
    alias_path, target = resolved
    _launch_local_file(target, reveal=False)
    return LocalFileOpenResponse(ok=True, action="open", alias_path=alias_path)


@router.post("/reveal", response_model=LocalFileOpenResponse)
def reveal_local_file(payload: LocalFileOpenRequest, request: Request) -> LocalFileOpenResponse:
    _require_loopback(request)
    roots = pc_document_roots()
    resolved = resolve_safe_local_path(payload.path, roots, allow_missing_leaf=False)
    if resolved is None:
        raise HTTPException(status_code=403, detail="Path is outside allowed local roots or blocked by security policy.")
    alias_path, target = resolved
    _launch_local_file(target, reveal=True)
    return LocalFileOpenResponse(ok=True, action="reveal", alias_path=alias_path)
