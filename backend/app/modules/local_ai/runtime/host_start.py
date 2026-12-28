"""Host operations request writer and readiness probe for Strata-served models (spec 302)."""
from __future__ import annotations

import errno
import json
import logging
import os
import re
import secrets
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger(__name__)

REQUEST_SCHEMA = "jarvisos.hostops.request.v1"
RECEIPT_SCHEMA = "jarvisos.hostops.receipt.v1"
DEFAULT_STARTUP_TIMEOUT_S = 600.0
SYSTEMD_UNIT_RE = re.compile(r"^[a-zA-Z0-9@._-]+\.service$")
REQUEST_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def get_spool_path() -> Path | None:
    spool_str = os.getenv("JARVISOS_HOSTOPS_SPOOL")
    if not spool_str:
        return None
    p = Path(spool_str)
    return p if p.is_dir() else None


def write_service_control_request(
    spool: Path,
    unit: str,
    action: str,
    *,
    requester: str = "jarvisos-backend",
    now: datetime | None = None,
) -> str:
    """Write exactly one jarvisos.hostops.request.v1 file into spool/requests."""
    if not isinstance(unit, str) or not SYSTEMD_UNIT_RE.fullmatch(unit):
        raise ValueError(f"Invalid unit name: {unit}")
    if action not in ("start", "stop", "restart"):
        raise ValueError(f"Invalid service.control action: {action}")
    request_id = secrets.token_hex(16)
    timestamp = now or datetime.now(UTC)
    ts_str = timestamp.strftime("%Y-%m-%dT%H:%M:%SZ")
    request = {
        "schema": REQUEST_SCHEMA,
        "id": request_id,
        "op": "service.control",
        "args": {"unit": unit, "action": action},
        "sha": None,
        "requested_at": ts_str,
        "requester": requester[:120],
    }
    requests_dir = spool / "requests"
    requests_dir.mkdir(parents=True, exist_ok=True)
    temp_file = requests_dir / f".{request_id}.tmp"
    content = json.dumps(request, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8") + b"\n"
    temp_file.write_bytes(content)
    temp_file.replace(requests_dir / f"{request_id}.json")
    return request_id


def check_receipt(spool: Path, request_id: str) -> tuple[str, str | None] | None:
    """Return (outcome, error) if a receipt exists for request_id, else None."""
    if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
        return None
    receipt_path = spool / "receipts" / f"{request_id}.json"
    if not receipt_path.is_file():
        return None
    try:
        data = json.loads(receipt_path.read_text(encoding="utf-8"))
        if (
            isinstance(data, dict)
            and data.get("schema") == RECEIPT_SCHEMA
            and data.get("request_id") == request_id
        ):
            outcome = data.get("outcome", "unknown")
            error = data.get("error")
            return outcome, error
    except (OSError, ValueError):
        pass
    return None


ALLOWED_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})


def is_loopback_port_silent(host: str, port: int, *, timeout_s: float = 0.5) -> bool:
    """Fail-closed loopback silence check.

    Only definite connection refused on an allowed loopback host is proof of silence.
    Unsupported host, DNS uncertainty, timeout, active connection, and other socket
    errors return False (preventing fallback).
    """
    if host not in ALLOWED_LOOPBACK_HOSTS:
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout_s):
            return False
    except ConnectionRefusedError:
        return True
    except OSError as err:
        if err.errno == errno.ECONNREFUSED:
            return True
        return False
    except Exception:
        return False


def probe_strata_readiness(
    host: str,
    port: int,
    served_model: str,
    *,
    client_factory: Any = httpx.Client,
    timeout_s: float = 2.0,
) -> bool:
    """Loopback GET /v1/models probe; True if served_model is present and not unloaded."""
    origin = f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"
    client_kwargs: dict[str, Any] = {"timeout": timeout_s}
    if client_factory is httpx.Client:
        client_kwargs["trust_env"] = False
        client_kwargs["follow_redirects"] = False
    try:
        with client_factory(**client_kwargs) as client:
            resp = client.get(f"{origin}/v1/models")
            if resp.status_code != 200:
                return False
            body = resp.json()
            data = body.get("data", [])
            for item in data:
                if not isinstance(item, dict) or item.get("id") != served_model:
                    continue
                status = item.get("status")
                if isinstance(status, dict) and status.get("value") is not None:
                    return status.get("value") == "loaded"
                return True
            return False
    except Exception:
        return False


def try_loopback_unload(
    host: str,
    port: int,
    served_model: str,
    *,
    client_factory: Any = httpx.Client,
    timeout_s: float = 30.0,
) -> bool:
    """Safe fail-closed loopback /unload probe.

    Strictly refuses non-loopback hosts and port 8000. Returns True on 200/204, False on 404/403/error.
    """
    if host not in ALLOWED_LOOPBACK_HOSTS or port == 8000:
        return False
    origin = f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"
    client_kwargs: dict[str, Any] = {"timeout": timeout_s}
    if client_factory is httpx.Client:
        client_kwargs["trust_env"] = False
        client_kwargs["follow_redirects"] = False
    try:
        with client_factory(**client_kwargs) as client:
            resp = client.post(f"{origin}/unload", json={"model": served_model})
            return resp.status_code in (200, 204)
    except Exception:
        return False


def try_loopback_load(
    host: str,
    port: int,
    served_model: str,
    *,
    client_factory: Any = httpx.Client,
    timeout_s: float = 180.0,
) -> bool:
    """Safe fail-closed loopback /load probe.

    Strictly refuses non-loopback hosts and port 8000. Returns True on 200/204, False on 404/403/error.
    Strata /load is synchronous and blocks until weights are loaded, so timeout_s defaults to 180s.
    """
    if host not in ALLOWED_LOOPBACK_HOSTS or port == 8000:
        return False
    origin = f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"
    client_kwargs: dict[str, Any] = {"timeout": timeout_s}
    if client_factory is httpx.Client:
        client_kwargs["trust_env"] = False
        client_kwargs["follow_redirects"] = False
    try:
        with client_factory(**client_kwargs) as client:
            resp = client.post(f"{origin}/load", json={"model": served_model})
            return resp.status_code in (200, 204)
    except Exception:
        return False


@dataclass
class StrataModelState:
    state: str  # "stopped", "loading", "ready", "failed", "requires host start"
    elapsed_seconds: int = 0
    reason: str | None = None
    last_request_id: str | None = None
    last_action: str | None = None
    last_request_time: float | None = None
    last_error: str | None = None


class StrataRuntimeController:
    """Tracks state and interacts with host spool and loopback probe for Strata models."""

    def __init__(
        self,
        *,
        probe_fn: Callable[[str, int, str], bool] | None = None,
        clock_fn: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        timeout_s: float = DEFAULT_STARTUP_TIMEOUT_S,
        port_silence_probe_fn: Callable[[str, int], bool] | None = None,
        poll_interval_s: float = 0.1,
        unload_fn: Callable[[str, int, str], bool] | None = None,
        load_fn: Callable[[str, int, str], bool] | None = None,
        enable_fast_path: bool = False,
    ) -> None:
        self._probe_fn = probe_fn or probe_strata_readiness
        self._clock_fn = clock_fn or time.monotonic
        self._sleep_fn = sleep_fn or time.sleep
        self._timeout_s = timeout_s
        self._port_silence_probe_fn = port_silence_probe_fn or is_loopback_port_silent
        self._poll_interval_s = poll_interval_s
        self._unload_fn = unload_fn or try_loopback_unload
        self._load_fn = load_fn or try_loopback_load
        self.enable_fast_path = bool(enable_fast_path)
        self._states: dict[str, StrataModelState] = {}
        self.last_stop_duration_s: float = 0.0
        self.last_start_dispatch_s: float = 0.0
        self.last_switch_mode: str = "hostops"

    def cached_state(self, model_id: str) -> str | None:
        """Last known state without probing; cheap enough to read under the runtime owner lock."""
        st = self._states.get(model_id)
        return st.state if st is not None else None

    def probe(self, host: str, port: int, served_model: str) -> bool:
        return self._probe_fn(host, port, served_model)

    def is_port_silent(self, host: str, port: int) -> bool:
        return self._port_silence_probe_fn(host, port)

    def try_loopback_unload(self, host: str, port: int, served_model: str) -> bool:
        return self._unload_fn(host, port, served_model)

    def try_loopback_load(self, host: str, port: int, served_model: str) -> bool:
        return self._load_fn(host, port, served_model)

    def get_state(self, model_id: str, host: str, port: int, served_model: str) -> StrataModelState:
        st = self._states.setdefault(model_id, StrataModelState(state="stopped"))
        ready = self._probe_fn(host, port, served_model)
        if ready:
            st.state = "ready"
            st.reason = None
            st.last_error = None
            st.last_action = None
            st.last_request_time = None
            st.last_request_id = None
            st.elapsed_seconds = 0
            return st

        spool = get_spool_path()
        if spool is None:
            return StrataModelState(state="requires host start", reason="This model requires host start.")

        if st.last_action in ("start", "load") and st.last_request_time is not None:
            elapsed = int(self._clock_fn() - st.last_request_time)
            st.elapsed_seconds = max(0, elapsed)
            if st.last_request_id:
                receipt = check_receipt(spool, st.last_request_id)
                if receipt is not None:
                    outcome, err = receipt
                    if outcome == "refused":
                        st.state = "stopped"
                        st.last_error = err or "Host operation refused"
                        st.reason = err or "Host operation refused"
                        st.last_action = None
                        st.last_request_time = None
                        return st
                    if outcome not in ("ok", "timeout"):
                        st.state = "failed"
                        st.last_error = err or f"Host operation failed ({outcome})"
                        st.reason = err or f"Host operation failed ({outcome})"
                        st.last_action = None
                        st.last_request_time = None
                        return st

            if elapsed > self._timeout_s:
                st.state = "failed"
                st.reason = "Model startup timed out."
                st.last_error = "Model startup timed out."
                return st

            st.state = "loading"
            st.reason = f"Strata is loading the model ({elapsed}s elapsed)."
            return st

        if st.state != "failed":
            st.state = "stopped"
        return st

    def start(
        self,
        model_id: str,
        unit: str,
        host: str,
        port: int,
        served_model: str,
        *,
        try_fast_load: bool | None = None,
    ) -> StrataModelState:
        t_start = self._clock_fn()
        st = self._states.setdefault(model_id, StrataModelState(state="stopped"))

        if self._probe_fn(host, port, served_model):
            st.state = "ready"
            st.reason = None
            st.last_error = None
            st.last_action = None
            st.last_request_time = None
            self.last_start_dispatch_s = 0.0
            return st

        use_fast = self.enable_fast_path if try_fast_load is None else try_fast_load
        if use_fast and self._load_fn(host, port, served_model):
            st.last_request_id = None
            st.last_error = None
            if self._probe_fn(host, port, served_model):
                st.state = "ready"
                st.reason = None
                st.last_action = None
                st.last_request_time = None
            else:
                st.last_action = "load"
                st.last_request_time = self._clock_fn()
                st.state = "loading"
                st.reason = "Strata fast load requested."
            st.elapsed_seconds = 0
            self.last_start_dispatch_s = round(self._clock_fn() - t_start, 3)
            self.last_switch_mode = "loopback_unload"
            return st

        spool = get_spool_path()
        if spool is None:
            st.state = "requires host start"
            st.reason = "This model requires host start."
            return st

        req_id = write_service_control_request(spool, unit, "start")
        st.last_request_id = req_id
        st.last_action = "start"
        st.last_request_time = self._clock_fn()
        st.state = "loading"
        st.elapsed_seconds = 0
        st.reason = "Strata is loading the model (0s elapsed)."
        self.last_start_dispatch_s = round(self._clock_fn() - t_start, 3)
        self.last_switch_mode = "hostops"
        st.last_error = None

        receipt = check_receipt(spool, req_id)
        if receipt is not None:
            outcome, err = receipt
            if outcome == "refused":
                st.state = "stopped"
                st.last_error = err or "Host operation refused"
                st.reason = err or "Host operation refused"
                st.last_action = None
                st.last_request_time = None
                return st
            if outcome not in ("ok", "timeout"):
                st.state = "failed"
                st.last_error = err or f"Host operation failed ({outcome})"
                st.reason = err or f"Host operation failed ({outcome})"
                st.last_action = None
                st.last_request_time = None
                return st

        return st

    def stop(
        self,
        model_id: str,
        unit: str,
        host: str,
        port: int,
        served_model: str,
        wait_timeout_s: float = 120.0,
        *,
        try_fast_unload: bool | None = None,
    ) -> StrataModelState:
        t_stop_start = self._clock_fn()
        st = self._states.setdefault(model_id, StrataModelState(state="stopped"))

        use_fast = self.enable_fast_path if try_fast_unload is None else try_fast_unload
        if use_fast and self._unload_fn(host, port, served_model):
            deadline = self._clock_fn() + wait_timeout_s
            while self._probe_fn(host, port, served_model):
                if self._clock_fn() >= deadline:
                    st.state = "failed"
                    st.reason = "The model did not unload in time."
                    return st
                self._sleep_fn(self._poll_interval_s)
            st.state = "stopped"
            st.reason = None
            st.last_action = "unload"
            self.last_stop_duration_s = round(self._clock_fn() - t_stop_start, 3)
            self.last_switch_mode = "loopback_unload"
            return st

        spool = get_spool_path()
        if spool is None:
            st.state = "requires host start"
            return st

        req_id = write_service_control_request(spool, unit, "stop")
        st.last_request_id = req_id
        st.last_action = "stop"
        st.last_request_time = self._clock_fn()

        # A loading model does not answer the probe yet still holds the card, so "stopped" needs the
        # host's ok receipt for this stop request as well as a silent port.
        deadline = self._clock_fn() + wait_timeout_s
        while True:
            receipt = check_receipt(spool, req_id)
            if receipt is not None and receipt[0] != "ok":
                st.state = "failed"
                st.last_error = receipt[1] or f"Host operation failed ({receipt[0]})"
                st.reason = receipt[1] or f"Host operation failed ({receipt[0]})"
                return st
            if receipt is not None and not self._probe_fn(host, port, served_model):
                break
            if self._clock_fn() >= deadline:
                # A stop carried out later would unload a model that is wanted again by then.
                (spool / "requests" / f"{req_id}.json").unlink(missing_ok=True)
                st.state = "failed"
                st.reason = "The model did not stop in time."
                return st
            self._sleep_fn(self._poll_interval_s)

        st.state = "stopped"
        st.reason = None
        self.last_stop_duration_s = round(self._clock_fn() - t_stop_start, 3)
        self.last_switch_mode = "hostops"
        return st


_STRATA_CONTROLLER: StrataRuntimeController | None = None


def get_strata_controller() -> StrataRuntimeController:
    global _STRATA_CONTROLLER
    if _STRATA_CONTROLLER is None:
        _STRATA_CONTROLLER = StrataRuntimeController()
    return _STRATA_CONTROLLER


def reset_strata_controller(controller: StrataRuntimeController | None = None) -> None:
    global _STRATA_CONTROLLER
    _STRATA_CONTROLLER = controller
