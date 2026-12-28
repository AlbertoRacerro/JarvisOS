"""While the user is away, the local model the supervisor asked for takes the card; the chat's model returns with the user.

The supervisor's router leaves a request when a simple task would have gone to a local model that is not loaded. The
stored model choice is never changed: a restart, or the user picking a model, ends the loan.
"""

from __future__ import annotations

import json
import logging
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.modules.local_ai.runtime import model_registry as registry

logger = logging.getLogger(__name__)

AWAY_S = 600  # nobody at the keyboard or in the chat for this long; a locked screen counts at once
REQUEST_S = 1800  # a request older than this is no longer needed
START_S = 420  # a model that is not ready by then goes back
RETRY_S = 3600
CHECKPOINT_S = 60  # how long the user waits, at most, for the worker to finish its step
BACK_REASON = "maintainer_back"

_POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
_LAST_INPUT = r"""$ErrorActionPreference = 'Stop'
if (Get-Process LogonUI -ErrorAction SilentlyContinue) { 'locked'; exit 0 }
Add-Type -Namespace W -Name U -MemberDefinition '[StructLayout(LayoutKind.Sequential)] public struct L { public uint s; public uint t; } [DllImport("user32.dll")] public static extern bool GetLastInputInfo(ref L l);'
$l = New-Object W.U+L; $l.s = 8
if (-not [W.U]::GetLastInputInfo([ref]$l)) { exit 1 }
$ms = ([long][Environment]::TickCount -band 0xffffffffL) - [long]$l.t
if ($ms -lt 0) { $ms += 0x100000000L }
[math]::Floor($ms / 1000)"""

_loan: dict[str, Any] = {"id": None, "since": 0.0, "back": 0, "leaving": None, "failed_at": None}


def on_loan() -> bool:
    return _loan["id"] is not None


def seconds_without_input() -> float | None:
    """Seconds since the last key or mouse movement in Windows; None when it cannot be read (then nobody is away)."""
    from app.modules.ai.local_file_open_routes import _live_wsl_interop_env

    try:
        out = subprocess.run([_POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", _LAST_INPUT],
                             env=_live_wsl_interop_env(), capture_output=True, text=True, timeout=20, check=False)
        text = out.stdout.strip()
        return float("inf") if text == "locked" else float(text) if out.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def seconds_without_chat() -> float:
    """Seconds since Jarvis last worked on a conversation, whatever device it came from."""
    from app.core.database import open_sqlite_connection

    with open_sqlite_connection(read_only=True) as connection:
        row = connection.execute("SELECT MAX(updated_at) FROM ai_thread_interactions").fetchone()
    last = registry._parse_iso_utc(row[0]) if row and row[0] else None
    return (datetime.now(UTC) - last).total_seconds() if last else float("inf")


def request_path() -> Path:
    return registry._local_workers_control_dir() / "local-worker-wanted.json"


def requested_model() -> str | None:
    """The served name of the local model the supervisor asked for lately."""
    try:
        raw = json.loads(request_path().read_text(encoding="utf-8"))
        asked = registry._parse_iso_utc(raw["at"])
        fresh = asked is not None and 0 <= (datetime.now(UTC) - asked).total_seconds() < REQUEST_S
        return str(raw["model"]) if fresh else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _card_is_free() -> bool:
    """No request running on the loaded model and nobody else, such as a transcription, computing on the card."""
    from app.modules.local_ai.runtime.live_requests import running_slot

    probe = registry.probe_gpu_idle()
    return bool(probe.get("available")) and probe["gpu_util_pct"] <= registry.GPU_IDLE_UTIL_MAX_PCT and running_slot() is None


def _give_back(home: str) -> None:
    registry.activate_model(home, persist_choice=False)
    if registry._read_pause_raw(registry.local_workers_pause_path()).get("reason") == BACK_REASON:
        registry.set_local_worker_pause(paused=False)
    _loan.update(id=None, back=0, leaving=None)


def tick(
    *,
    now: Callable[[], float] = time.monotonic,
    no_input: Callable[[], float | None] = seconds_without_input,
    no_chat: Callable[[], float] = seconds_without_chat,
    card_is_free: Callable[[], bool] = _card_is_free,
) -> str:
    """One step of the loan; returns what it did, in one word."""
    entries, present = registry.read_registry()
    home = registry._configured_model_entry(entries) if present else None
    if home is None:
        return "off"
    pause = registry._read_pause_raw(registry.local_workers_pause_path())
    paused = bool(pause.get("paused")) and pause.get("reason") != BACK_REASON
    worker = registry._read_active_local_worker()
    active = getattr(registry.get_llama_cpp_runtime_owner(), "active_model_id", None)

    if not on_loan():
        wanted = requested_model()
        target = next((e for e in entries if e.runtime == "strata" and e.served_model == wanted), None) if wanted else None
        if target is None or paused or worker or target.id == home.id or active not in (None, home.id):
            return "idle"
        if _loan["failed_at"] is not None and now() - _loan["failed_at"] < RETRY_S:
            return "idle"
        away = no_input()
        if away is None or away < AWAY_S or no_chat() < AWAY_S or not card_is_free():
            return "present"
        logger.info("Nobody at the computer: %s takes the card for the supervisor", target.id)
        try:
            registry.activate_model(target.id, persist_choice=False)
        except Exception:  # noqa: BLE001 - whatever stopped the change, the chat's model must come back
            logger.warning("%s did not start; the chat's model comes back", target.id, exc_info=True)
            _loan.update(id=target.id, leaving=now(), failed_at=now())  # until it is back, every step tries again
            _give_back(home.id)
            return "failed"
        _loan.update(id=target.id, since=now(), back=0, leaving=None)
        return "lent"

    if paused or (_loan["leaving"] is None and active != _loan["id"]):  # the user freed the card or chose a model: that choice stands
        _loan.update(id=None, back=0, leaving=None)
        return "ended"
    if _loan["leaving"] is None:
        away = no_input()
        here = away is None or away < 60 or no_chat() < 60
        _loan["back"] = _loan["back"] + 1 if here else 0
        lent = next((e for e in entries if e.id == _loan["id"]), None)
        ready = lent is not None and _answers(lent)
        if _loan["back"] < 2:  # one touch of the mouse is not a return
            if not ready and now() - _loan["since"] > START_S:
                logger.warning("%s was not ready in time; the chat's model comes back", _loan["id"])
                _loan.update(leaving=now(), failed_at=now())
                _give_back(home.id)
                return "failed"
            if worker or requested_model() or not ready:
                return "lent"
        _loan["leaving"] = now()
        if worker:
            registry.set_local_worker_pause(paused=True, reason=BACK_REASON)
    if worker and now() - _loan["leaving"] < CHECKPOINT_S:
        return "leaving"
    logger.info("The chat's model comes back")
    _give_back(home.id)
    return "returned"


def _answers(entry: Any) -> bool:
    from app.modules.local_ai.runtime.host_start import get_strata_controller

    return bool(get_strata_controller().probe(entry.host, entry.port or 8080, entry.served_model or ""))
