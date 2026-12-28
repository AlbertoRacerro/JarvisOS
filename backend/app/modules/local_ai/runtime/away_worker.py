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
REPLY_S = 300  # and for a reply the lent model is writing in the chat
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

_NO_LOAN: dict[str, Any] = {"id": None, "since": 0.0, "ready": False, "leaving": None, "back": 0, "blind": 0, "silent": 0}
_loan: dict[str, Any] = {**_NO_LOAN, "failed_at": None}


def on_loan() -> bool:
    return _loan["id"] is not None


def loan_path() -> Path:
    return registry._local_workers_control_dir() / "local-model-loan.json"


def _keep(**changes: Any) -> None:
    """Change the loan and leave it on file, so a restart of JarvisOS finds it."""
    _loan.update(changes)
    if on_loan():
        registry._write_pause_file(loan_path(), {key: _loan[key] for key in ("id", "since", "ready", "leaving")})
    else:
        loan_path().unlink(missing_ok=True)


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
    """Seconds since Jarvis last worked on a conversation, whatever device it came from; 0 while it is answering."""
    from app.core.database import open_sqlite_connection

    with open_sqlite_connection(read_only=True) as connection:
        row = connection.execute("SELECT MAX(updated_at) FROM ai_thread_interactions").fetchone()
        for (moved,) in connection.execute(
            "SELECT updated_at FROM ai_thread_interactions WHERE persistence_state IN ('reserved', 'dispatching')"
        ):
            at = registry._parse_iso_utc(moved)
            if at is not None and (datetime.now(UTC) - at).total_seconds() < 6 * 3600:  # older ones were cut off
                return 0.0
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


def _answers(entry: Any) -> bool:
    from app.modules.local_ai.runtime.host_start import get_strata_controller

    return bool(get_strata_controller().probe(entry.host, entry.port or 8080, entry.served_model or ""))


def _pause() -> dict[str, Any]:
    return registry._read_pause_raw(registry.local_workers_pause_path())


def _user_paused() -> bool:
    pause = _pause()
    return bool(pause.get("paused")) and pause.get("reason") != BACK_REASON


def _clear_own_pause() -> None:
    if _pause().get("reason") == BACK_REASON:
        registry.set_local_worker_pause(paused=False)


def _switch_to(model_id: str) -> None:
    registry.activate_model(model_id, persist_choice=False)
    if _user_paused():  # the user freed the card while the models were changing
        registry.unload_active_model()


def end_loan() -> None:
    """Forget the loan and let the local workers go on; what is on the card stays as it is."""
    _keep(**_NO_LOAN)
    _clear_own_pause()


def recover() -> bool:
    """After a restart of JarvisOS: take up the loan that was under way. True if there was one, and then the loan, not
    the startup, brings the chat's model back."""
    try:
        saved = json.loads(loan_path().read_text(encoding="utf-8"))
        entries, present = registry.read_registry()
        home = registry._configured_model_entry(entries) if present else None
        lent = next((e for e in entries if e.id == saved["id"]), None)
        if home is not None and lent is not None and lent.id != home.id:
            _loan.update({**_NO_LOAN, "id": lent.id, "since": float(saved["since"]), "ready": bool(saved["ready"]),
                          "leaving": saved["leaving"]})
            if _loan["leaving"] is None and not _answers(lent):
                _loan["leaving"] = time.time()
            registry.get_llama_cpp_runtime_owner().active_model_id = home.id if _answers(home) else lent.id
            return True
    except FileNotFoundError:
        pass
    except Exception:  # noqa: BLE001 - whatever is on file, JarvisOS starts
        logger.warning("The loan on file cannot be taken up", exc_info=True)
    end_loan()
    return False


def _bring_back(home: Any, active: str | None, now: float, chat_s: float) -> str:
    """One step of the return. The loan ends when the chat's model answers, not when it was asked to start."""
    waited = now - _loan["leaving"]
    worker = registry._read_active_local_worker()
    if active == getattr(registry.get_llama_cpp_runtime_owner(), "_automatic_fallback_id", None) is not None:
        end_loan()  # the chat already has its spare model, and its own way back from it
        return "returned"
    if not _pause().get("paused"):
        registry.set_local_worker_pause(paused=True, reason=BACK_REASON)  # whoever is working saves; nobody starts
    if active != home.id:
        if (worker and waited < CHECKPOINT_S) or (chat_s == 0 and waited < REPLY_S):
            return "leaving"
        logger.info("The chat's model comes back")
        _switch_to(home.id)
        return "leaving"
    if home.runtime == "strata" and not _answers(home):
        from app.modules.local_ai.runtime.host_start import get_strata_controller

        state = get_strata_controller().get_state(home.id, home.host, home.port or 8080, home.served_model or "")
        if state.state in ("failed", "stopped"):
            _switch_to(home.id)
        return "leaving"
    if worker:
        return "leaving"  # it finds the pause at its next step and saves
    end_loan()
    return "returned"


def tick(
    *,
    now: Callable[[], float] = time.time,
    no_input: Callable[[], float | None] = seconds_without_input,
    no_chat: Callable[[], float] = seconds_without_chat,
    card_is_free: Callable[[], bool] = _card_is_free,
) -> str:
    """One step of the loan; returns what it did, in one word."""
    entries, present = registry.read_registry()
    home = registry._configured_model_entry(entries) if present else None
    if home is None:
        return "off"
    active = getattr(registry.get_llama_cpp_runtime_owner(), "active_model_id", None)

    if not on_loan():
        wanted = requested_model()
        target = next((e for e in entries if e.runtime == "strata" and e.served_model == wanted), None) if wanted else None
        if (target is None or home.runtime != "strata" or target.id == home.id or active not in (None, home.id) or _user_paused()
                or registry._read_active_local_worker()):
            return "idle"
        if _loan["failed_at"] is not None and now() - _loan["failed_at"] < RETRY_S:
            return "idle"
        away = no_input()
        if away is None or away < AWAY_S or no_chat() < AWAY_S or not card_is_free() or _user_paused():
            return "present"
        logger.info("Nobody at the computer: %s takes the card for the supervisor", target.id)
        _keep(**{**_NO_LOAN, "id": target.id, "since": now()})
        try:
            _switch_to(target.id)
        except Exception:  # noqa: BLE001 - whatever stopped the change, the chat's model must come back
            logger.warning("%s did not start; the chat's model comes back", target.id, exc_info=True)
            _keep(leaving=now(), failed_at=now())
            return "failed"
        return "lent"

    if _user_paused():  # the card is the user's, so nothing lent stays on it
        if active == _loan["id"] and not _pause().get("auto_unload") and not registry._read_active_local_worker():
            registry.unload_active_model()
        return "waiting"
    if _loan["leaving"] is not None:
        return _bring_back(home, active, now(), no_chat())
    if home.id in (active, _loan["id"]):  # the user chose a model, or freed the card
        _keep(**_NO_LOAN)
        return "ended"
    if active != _loan["id"]:
        return "waiting"  # a consult has the card for a moment

    lent = next((e for e in entries if e.id == _loan["id"]), None)
    if lent is not None and _answers(lent):
        _loan["silent"] = 0
        if not _loan["ready"]:
            _keep(ready=True)
    else:
        _loan["silent"] += 1
    away, chat_s = no_input(), no_chat()
    # Windows sometimes does not say; only a long silence counts as somebody being there.
    _loan["blind"] = _loan["blind"] + 1 if away is None else 0
    here = (away is not None and away < 60) or chat_s < 60 or _loan["blind"] >= 8
    _loan["back"] = _loan["back"] + 1 if here else 0

    failed = _loan["silent"] >= 4 if _loan["ready"] else now() - _loan["since"] > START_S
    if failed:
        logger.warning("%s does not answer; the chat's model comes back", _loan["id"])
        _keep(leaving=now(), failed_at=now())
    elif _loan["back"] >= 2 or not (registry._read_active_local_worker() or requested_model() or not _loan["ready"]):
        _keep(leaving=now())  # two looks: one touch of the mouse is not a return
    else:
        return "lent"
    done = _bring_back(home, active, now(), chat_s)
    return "failed" if failed else done
