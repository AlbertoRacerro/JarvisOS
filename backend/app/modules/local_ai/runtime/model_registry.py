"""Read-only host model registry and serialized llama.cpp selection."""
from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from app.core.paths import build_paths
from app.modules.local_ai.runtime.host_start import SYSTEMD_UNIT_RE
from app.modules.local_ai.runtime.llama_cpp import (
    LlamaCppRuntimeConfig,
    get_llama_cpp_runtime_owner,
    llama_cpp_runtime_config,
    peek_model_sha256,
    validate_loopback_host,
)

_ID = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")
_SHA = re.compile(r"^[a-fA-F0-9]{64}$")
_UNIT = SYSTEMD_UNIT_RE


@dataclass(frozen=True)
class ModelEntry:
    id: str
    label: str
    runtime: str
    qualification: str
    model_path: str = ""
    model_sha256: str = ""
    ctx_size: int | None = None
    n_gpu_layers: int | None = None
    extra_args: tuple[str, ...] | None = None
    thinking: str | None = None
    unit: str | None = None
    port: int | None = None
    served_model: str | None = None
    host: str = "127.0.0.1"
    temperature: float | None = None
    top_p: float | None = None
    top_k: int | None = None
    min_p: float | None = None
    reasoning_effort_analysis: str | None = None
    reasoning_effort_final: str | None = None
    # Set for a server that takes the effort as its own request field, in its own words: low/medium/high -> word (and none, if it has no such thing).
    effort_words: dict[str, str] | None = None
    # The most that Auto may ask of a model whose higher levels cost far more than they give. The user may still ask for them.
    auto_effort_max: str | None = None
    # After this many tokens of reasoning in one step the model writes from what it has thought; none = as long as it likes.
    conclude_after_tokens: int | None = None
    vision: bool | None = None
    # The server reads the request's `tools` and reports the calls the model makes in the format it was trained on.
    native_tools: bool | None = None
    # What this model needs to hear and others do not, such as how to keep its reasoning short. Read with the rules.
    note: str | None = None
    binary_path: str | None = None
    library_dirs: tuple[str, ...] | None = None
    pinned_build_id: str | None = None
    engine: str | None = None


def engine_label_for_entry(entry: ModelEntry) -> str:
    """Human-readable engine/version name for UI info disclosure (never a host path or pinned build id)."""
    if entry.engine:
        return entry.engine
    match = re.search(r"\(([^()]+)\)", entry.label)
    if match:
        candidate = match.group(1).strip()
        if candidate:
            return candidate
    if entry.runtime == "llama_cpp":
        return "llama.cpp"
    return "Strata"


def _has_control_char(value: str) -> bool:
    return any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)


def _validate_abs_path(value: Any, field: str) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or _has_control_char(value)
        or not Path(value).is_absolute()
    ):
        raise ValueError(f"invalid {field}")
    return value


def _validate_short_token(value: Any, field: str) -> str:
    if not isinstance(value, str) or _has_control_char(value) or any(char in value for char in "/\\"):
        raise ValueError(f"invalid {field}")
    stripped = value.strip()
    if not stripped or len(stripped) > 128:
        raise ValueError(f"invalid {field}")
    return stripped


def _get_choice_file() -> Path:
    paths = build_paths()
    if hasattr(paths, "local_model_choice_file"):
        return paths.local_model_choice_file
    parent = getattr(paths, "local_models_file", Path(".")).parent
    return parent / "local_model_choice.json"


def read_stored_model_choice() -> str | None:
    try:
        path = _get_choice_file()
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            choice = data.get("active_model_id") or data.get("model_id")
            if isinstance(choice, str):
                return choice
    except (OSError, ValueError, AttributeError):
        pass
    return None


def save_model_choice(model_id: str) -> None:
    try:
        path = _get_choice_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = path.parent / f".{path.name}.tmp"
        temp_path.write_text(json.dumps({"active_model_id": model_id}), encoding="utf-8")
        temp_path.replace(path)
    except (OSError, ValueError, AttributeError):
        pass


def _configured_model_entry(entries: list[ModelEntry]) -> ModelEntry | None:
    if not entries:
        return None
    default_entry = next((e for e in entries if e.qualification == "default"), None)
    stored_id = read_stored_model_choice()
    stored_entry = next((e for e in entries if e.id == stored_id), None) if stored_id else None
    return (
        stored_entry
        if stored_entry and stored_entry.qualification in ("default", "qualified") and _host_startable(stored_entry)
        else default_entry
    )


def find_fallback_llama_entry(entries: list[ModelEntry]) -> ModelEntry | None:
    for e in entries:
        if e.runtime == "llama_cpp" and e.qualification in ("default", "qualified"):
            if not e.model_path or not Path(e.model_path).is_file():
                continue
            digest, _ = peek_model_sha256(e.model_path)
            if digest is not None and e.model_sha256 and digest.lower() != e.model_sha256.lower():
                continue
            return e
    return None


def determine_fallback(entries: list[ModelEntry]) -> tuple[bool, ModelEntry | None, str | None]:
    target = _configured_model_entry(entries)
    if target is None or target.runtime != "strata" or not _host_startable(target):
        return False, None, None
    from app.modules.local_ai.runtime.host_start import get_strata_controller, is_loopback_port_silent

    strata_ctrl = get_strata_controller()
    st = strata_ctrl.get_state(target.id, target.host, target.port or 8080, target.served_model or "")
    if st.state != "failed":
        return False, None, None
    port = target.port or 8080
    port_silent = (
        strata_ctrl.is_port_silent(target.host, port)
        if hasattr(strata_ctrl, "is_port_silent")
        else is_loopback_port_silent(target.host, port)
    )
    if not port_silent:
        return False, None, None
    if strata_ctrl.probe(target.host, port, target.served_model or ""):
        return False, None, None
    fallback = find_fallback_llama_entry(entries)
    if fallback is None:
        return False, None, None
    return True, fallback, st.reason or "Modello Strata non avviato"


def _ensure_fallback_started(owner: Any, fallback: ModelEntry, entries: list[ModelEntry]) -> None:
    seen = owner.active_model_id
    strata_ctrl: Any = None
    target = _configured_model_entry(entries)
    if target and target.runtime == "strata":
        from app.modules.local_ai.runtime.host_start import get_strata_controller, is_loopback_port_silent

        strata_ctrl = get_strata_controller()
        port = target.port or 8080
        if strata_ctrl.get_state(target.id, target.host, port, target.served_model or "").state != "failed":
            return
        port_silent = (
            strata_ctrl.is_port_silent(target.host, port)
            if hasattr(strata_ctrl, "is_port_silent")
            else is_loopback_port_silent(target.host, port)
        )
        if not port_silent or strata_ctrl.probe(target.host, port, target.served_model or ""):
            return
    default_entry = next((e for e in entries if e.qualification == "default"), fallback)
    cfg = config_for_entry(fallback)
    lock = getattr(owner, "_lock", None)
    if lock is not None and not lock.acquire(blocking=False):
        return
    try:
        if owner.active_model_id != seen:
            return
        # An activation may have restarted the same Strata model since the unlocked checks above.
        cached_state = getattr(strata_ctrl, "cached_state", None)
        if target and cached_state is not None and cached_state(target.id) not in (None, "failed"):
            return
        if owner.active_model_id != fallback.id:
            owner.active_model_id = fallback.id
            owner.default_model_id = default_entry.id
            owner.config = cfg
            owner._automatic_fallback_id = fallback.id
            if llama_cpp_runtime_config().manage:
                owner.start()
        elif llama_cpp_runtime_config().manage:
            status = owner.status() if hasattr(owner, "status") else {}
            if not status.get("runtime_reachable") and not status.get("model_loaded"):
                owner.config = cfg
                owner.start()
    finally:
        if lock is not None:
            lock.release()


def determine_initial_model(entries: list[ModelEntry]) -> ModelEntry | None:
    return initial_model_selection(entries)[0]


def initial_model_selection(entries: list[ModelEntry]) -> tuple[ModelEntry | None, bool]:
    """Return the initial model and whether it is an automatic fallback for a failed Strata start."""
    target = _configured_model_entry(entries)
    if target is None:
        return None, False

    # Without JARVISOS_HOSTOPS_SPOOL behaviour is exactly as today for llama_cpp-only registries;
    # with a strata default and no spool, start the llama_cpp entry.
    from app.modules.local_ai.runtime.host_start import get_spool_path

    if target.runtime == "strata" and get_spool_path() is None:
        llama_entry = next(
            (e for e in entries if e.runtime == "llama_cpp" and e.qualification in ("default", "qualified")),
            None,
        )
        if llama_entry is not None:
            return llama_entry, False

    if target.runtime == "strata":
        fallback_active, fallback, _ = determine_fallback(entries)
        if fallback_active and fallback:
            return fallback, True

    return target, False


def _host_startable(entry: ModelEntry) -> bool:
    return entry.runtime != "strata" or entry.unit is not None or entry.port is not None or entry.served_model is not None


def read_registry() -> tuple[list[ModelEntry], bool]:
    path = build_paths().local_models_file
    if not path.exists():
        return [], False
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        rows = raw["models"] if isinstance(raw, dict) else raw
        if not isinstance(rows, list) or not rows:
            raise ValueError("models must be a nonempty list")
        entries = []
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("invalid entry")
            if "extra_args" in row and (
                not isinstance(row["extra_args"], list)
                or not all(isinstance(arg, str) for arg in row["extra_args"])
            ):
                raise ValueError("invalid extra arguments")

            temperature_raw = row.get("temperature")
            temperature: float | None = None
            if temperature_raw is not None:
                if (
                    isinstance(temperature_raw, bool)
                    or not isinstance(temperature_raw, (int, float))
                    or not math.isfinite(temperature_raw)
                    or not (0.0 <= float(temperature_raw) <= 2.0)
                ):
                    raise ValueError("invalid temperature")
                temperature = float(temperature_raw)

            note = row.get("note")
            if note is not None and (not isinstance(note, str) or not note.strip() or len(note) > 1000):
                raise ValueError("invalid note")

            top_p_raw = row.get("top_p")
            top_p: float | None = None
            if top_p_raw is not None:
                if (
                    isinstance(top_p_raw, bool)
                    or not isinstance(top_p_raw, (int, float))
                    or not math.isfinite(top_p_raw)
                    or not (0.0 < float(top_p_raw) <= 1.0)
                ):
                    raise ValueError("invalid top_p")
                top_p = float(top_p_raw)

            top_k_raw = row.get("top_k")
            top_k: int | None = None
            if top_k_raw is not None:
                if (
                    isinstance(top_k_raw, bool)
                    or type(top_k_raw) is not int
                    or top_k_raw < 0
                ):
                    raise ValueError("invalid top_k")
                top_k = top_k_raw

            min_p_raw = row.get("min_p")
            min_p: float | None = None
            if min_p_raw is not None:
                if (
                    isinstance(min_p_raw, bool)
                    or not isinstance(min_p_raw, (int, float))
                    or not math.isfinite(min_p_raw)
                    or not (0.0 <= float(min_p_raw) <= 1.0)
                ):
                    raise ValueError("invalid min_p")
                min_p = float(min_p_raw)

            reasoning_effort_analysis_raw = row.get("reasoning_effort_analysis")
            reasoning_effort_analysis: str | None = None
            if reasoning_effort_analysis_raw is not None:
                if (
                    not isinstance(reasoning_effort_analysis_raw, str)
                    or reasoning_effort_analysis_raw not in {"low", "medium", "high"}
                ):
                    raise ValueError("invalid reasoning_effort_analysis")
                reasoning_effort_analysis = reasoning_effort_analysis_raw

            reasoning_effort_final_raw = row.get("reasoning_effort_final")
            reasoning_effort_final: str | None = None
            if reasoning_effort_final_raw is not None:
                if (
                    not isinstance(reasoning_effort_final_raw, str)
                    or reasoning_effort_final_raw not in {"low", "medium", "high"}
                ):
                    raise ValueError("invalid reasoning_effort_final")
                reasoning_effort_final = reasoning_effort_final_raw

            effort_words = row.get("effort_words")
            if effort_words is not None and (
                not isinstance(effort_words, dict)
                or set(effort_words) - {"none"} != {"low", "medium", "high"}
                or not all(isinstance(word, str) and _ID.fullmatch(word) for word in effort_words.values())
            ):
                raise ValueError("invalid effort_words")
            auto_effort_max = row.get("auto_effort_max")
            if auto_effort_max not in (None, "low", "medium", "high"):
                raise ValueError("invalid auto_effort_max")
            conclude_after_tokens = row.get("conclude_after_tokens")
            if conclude_after_tokens is not None and (
                    isinstance(conclude_after_tokens, bool) or not isinstance(conclude_after_tokens, int) or conclude_after_tokens < 200):
                raise ValueError("invalid conclude_after_tokens")

            vision = row.get("vision")
            if vision is not None and type(vision) is not bool:
                raise ValueError("invalid vision")
            native_tools = row.get("native_tools")
            if native_tools is not None and type(native_tools) is not bool:
                raise ValueError("invalid native_tools")

            ctx_size_raw = row.get("ctx_size")
            if ctx_size_raw is not None and (
                type(ctx_size_raw) is not int or isinstance(ctx_size_raw, bool) or ctx_size_raw <= 0
            ):
                raise ValueError("invalid ctx_size")

            runtime = row["runtime"]
            binary_path_raw = row.get("binary_path")
            library_dirs_raw = row.get("library_dirs")
            pinned_build_id_raw = row.get("pinned_build_id")
            served_model_raw = row.get("served_model")
            engine_raw = row.get("engine")
            engine: str | None = None
            if engine_raw is not None:
                engine = _validate_short_token(engine_raw, "engine")

            binary_path: str | None = None
            library_dirs: tuple[str, ...] | None = None
            pinned_build_id: str | None = None
            served_model: str | None = served_model_raw

            if runtime == "llama_cpp":
                if binary_path_raw is not None:
                    binary_path = _validate_abs_path(binary_path_raw, "binary_path")
                if library_dirs_raw is not None:
                    if not isinstance(library_dirs_raw, list):
                        raise ValueError("invalid library_dirs")
                    validated_dirs: list[str] = []
                    for item in library_dirs_raw:
                        path_str = _validate_abs_path(item, "library_dirs")
                        if os.pathsep in path_str:
                            raise ValueError("invalid library_dirs")
                        validated_dirs.append(path_str)
                    library_dirs = tuple(validated_dirs)
                if pinned_build_id_raw is not None:
                    pinned_build_id = _validate_short_token(pinned_build_id_raw, "pinned_build_id")
                if served_model_raw is not None:
                    served_model = _validate_short_token(served_model_raw, "served_model")
            elif runtime == "strata":
                if (
                    binary_path_raw is not None
                    or library_dirs_raw is not None
                    or pinned_build_id_raw is not None
                ):
                    raise ValueError("invalid strata entry fields")

            entry = ModelEntry(
                id=row["id"],
                label=row["label"],
                runtime=runtime,
                qualification=row["qualification"],
                model_path=row.get("model_path", ""),
                model_sha256=row.get("model_sha256", ""),
                ctx_size=ctx_size_raw,
                n_gpu_layers=row.get("n_gpu_layers"),
                extra_args=tuple(row["extra_args"]) if "extra_args" in row else None,
                thinking=row.get("thinking"),
                unit=row.get("unit"),
                port=row.get("port"),
                served_model=served_model,
                host=row.get("host", "127.0.0.1"),
                temperature=temperature,
                top_p=top_p,
                top_k=top_k,
                min_p=min_p,
                reasoning_effort_analysis=reasoning_effort_analysis,
                reasoning_effort_final=reasoning_effort_final,
                effort_words=effort_words,
                auto_effort_max=auto_effort_max,
                conclude_after_tokens=conclude_after_tokens,
                vision=vision,
                native_tools=native_tools,
                note=note,
                binary_path=binary_path,
                library_dirs=library_dirs,
                pinned_build_id=pinned_build_id,
                engine=engine,
            )
            if (
                not isinstance(entry.id, str)
                or not _ID.fullmatch(entry.id)
                or not isinstance(entry.label, str)
                or not entry.label.strip()
                or len(entry.label) > 120
                or any(char in entry.label for char in "/\\\r\n")
                or entry.runtime not in {"llama_cpp", "strata"}
                or entry.qualification not in {"default", "qualified", "under_qualification"}
            ):
                raise ValueError("invalid entry fields")

            if entry.runtime == "llama_cpp":
                if (
                    not isinstance(entry.model_path, str)
                    or not Path(entry.model_path).is_absolute()
                    or not isinstance(entry.model_sha256, str)
                    or not _SHA.fullmatch(entry.model_sha256)
                    or (entry.ctx_size is not None and (type(entry.ctx_size) is not int or entry.ctx_size <= 0))
                    or (entry.n_gpu_layers is not None and (type(entry.n_gpu_layers) is not int or entry.n_gpu_layers < 0))
                    or (entry.extra_args is not None and not all(isinstance(arg, str) for arg in entry.extra_args))
                    or (entry.thinking is not None and entry.thinking not in {"default", "on", "off"})
                ):
                    raise ValueError("invalid llama_cpp entry fields")
            elif entry.runtime == "strata" and not _host_startable(entry):
                # Registries written before host start (spec 302) list a Strata model by file only; it stays
                # visible and "requires host start", and cannot be the default.
                if (
                    entry.unit is not None
                    or entry.port is not None
                    or entry.served_model is not None
                    or entry.qualification == "default"
                    or not isinstance(entry.model_path, str)
                    or not Path(entry.model_path).is_absolute()
                    or not isinstance(entry.model_sha256, str)
                    or not _SHA.fullmatch(entry.model_sha256)
                    or (entry.ctx_size is not None and (type(entry.ctx_size) is not int or isinstance(entry.ctx_size, bool) or entry.ctx_size <= 0))
                ):
                    raise ValueError("invalid strata entry fields")
            elif entry.runtime == "strata":
                if (
                    not isinstance(entry.unit, str)
                    or not _UNIT.fullmatch(entry.unit)
                    or not isinstance(entry.port, int)
                    or isinstance(entry.port, bool)
                    or entry.port < 1
                    or entry.port > 65535
                    or not isinstance(entry.served_model, str)
                    or not entry.served_model.strip()
                    or not isinstance(entry.host, str)
                    or validate_loopback_host(entry.host) is not None
                    or (entry.model_path and (not isinstance(entry.model_path, str) or not Path(entry.model_path).is_absolute()))
                    or (entry.model_sha256 and (not isinstance(entry.model_sha256, str) or not _SHA.fullmatch(entry.model_sha256)))
                    or (entry.ctx_size is not None and (type(entry.ctx_size) is not int or isinstance(entry.ctx_size, bool) or entry.ctx_size <= 0))
                ):
                    raise ValueError("invalid strata entry fields")

            entries.append(entry)
        if len({entry.id for entry in entries}) != len(entries):
            raise ValueError("duplicate model id")
        if sum(entry.qualification == "default" for entry in entries) != 1:
            raise ValueError("registry requires exactly one default")
        return entries, True
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=503, detail="Local model registry is invalid.") from exc


def _recover_configured_strata(owner: Any, entries: list[ModelEntry]) -> None:
    from app.modules.local_ai.runtime.host_start import get_strata_controller

    fallback_id = getattr(owner, "_automatic_fallback_id", None)
    if not fallback_id or owner.active_model_id != fallback_id:
        return
    target = _configured_model_entry(entries)
    fallback = find_fallback_llama_entry(entries)
    if not target or target.runtime != "strata" or not fallback or fallback_id != fallback.id:
        return
    # Probe outside the owner lock so status reads never queue behind it.
    if not get_strata_controller().probe(target.host, target.port or 8080, target.served_model or ""):
        return
    lock = getattr(owner, "_lock", None)
    if lock is not None and not lock.acquire(blocking=False):
        return
    try:
        if getattr(owner, "_automatic_fallback_id", None) != fallback_id or owner.active_model_id != fallback_id:
            return
        # Set the identity before stop(), whose status snapshot re-enters this read path.
        owner.active_model_id = target.id
        owner._automatic_fallback_id = None
        if llama_cpp_runtime_config().manage:
            owner.stop()
    finally:
        if lock is not None:
            lock.release()


def get_active_model_entry() -> ModelEntry | None:
    try:
        entries, present = read_registry()
    except HTTPException:
        return None
    if not present or not entries:
        return None
    owner = get_llama_cpp_runtime_owner()
    _recover_configured_strata(owner, entries)
    active_id = owner.active_model_id
    if active_id:
        entry = next((e for e in entries if e.id == active_id), None)
        if entry:
            if entry.runtime == "strata":
                fallback_active, fallback, _ = determine_fallback(entries)
                if fallback_active and fallback:
                    _ensure_fallback_started(owner, fallback, entries)
                    if owner.active_model_id == fallback.id:
                        return fallback
            return entry
    fallback_active, fallback, _ = determine_fallback(entries)
    if fallback_active and fallback:
        _ensure_fallback_started(owner, fallback, entries)
        if owner.active_model_id == fallback.id:
            return fallback
    return determine_initial_model(entries)




def active_model_reads_images() -> bool:
    """The active model's own setting; without one, the shared llama-server setting."""
    from app.modules.local_ai.runtime import llama_cpp

    entry = get_active_model_entry()
    if entry is not None and entry.vision is not None:
        return entry.vision
    return llama_cpp.llama_cpp_runtime_config().vision


def list_models() -> dict[str, Any]:
    entries, present = read_registry()
    owner = get_llama_cpp_runtime_owner()
    if not present:
        return {"registry_present": False, "models": [], "active_id": None}
    _recover_configured_strata(owner, entries)
    target = _configured_model_entry(entries)
    fallback_active, fallback, fallback_reason = determine_fallback(entries)
    fallback_from_id = target.id if (fallback_active and target) else None

    active_id: str | None
    if fallback_active and fallback:
        _ensure_fallback_started(owner, fallback, entries)
        active_id = owner.active_model_id or (target.id if target else None)
        if active_id != fallback.id:
            fallback_active, fallback_from_id, fallback_reason = False, None, None
    else:
        initial = determine_initial_model(entries)
        active_id = owner.active_model_id or (initial.id if initial else None)
    models = []
    from app.modules.local_ai.runtime.host_start import StrataModelState, get_strata_controller

    strata_ctrl = get_strata_controller()
    for entry in entries:
        if entry.runtime == "strata":
            st = (
                strata_ctrl.get_state(entry.id, entry.host, entry.port or 8080, entry.served_model or "")
                if _host_startable(entry)
                else StrataModelState(state="requires host start", reason="This model requires host start.")
            )
            state = st.state
            installed = Path(entry.model_path).is_file() if entry.model_path else True
            digest, pending = peek_model_sha256(entry.model_path) if (entry.model_path and installed) else (None, False)
            digest_state = (
                "missing" if (entry.model_path and not installed)
                else "hashing" if pending
                else "not_verified" if digest is None or not entry.model_sha256
                else "verified" if digest.lower() == entry.model_sha256.lower()
                else "mismatch"
            )
            model_file = Path(entry.model_path).name if entry.model_path else (entry.served_model or "")
            models.append({
                "id": entry.id,
                "label": entry.label,
                "runtime": entry.runtime,
                "engine": engine_label_for_entry(entry),
                "qualification": entry.qualification,
                "model_file": model_file,
                "served_model": entry.served_model,
                "ctx_size": entry.ctx_size,
                "vision": entry.vision,
                "thinking": entry.thinking,
                "native_tools": entry.native_tools,
                "port": entry.port,
                "unit": entry.unit,
                "installed": installed,
                "digest_state": digest_state,
                "state": state,
                "state_reason": st.reason,
                "elapsed_seconds": st.elapsed_seconds,
            })
        else:
            installed = Path(entry.model_path).is_file()
            digest, pending = peek_model_sha256(entry.model_path) if installed else (None, False)
            digest_state = (
                "missing"
                if not installed
                else "hashing"
                if pending
                else "not_verified"
                if digest is None
                else "verified"
                if digest.lower() == entry.model_sha256.lower()
                else "mismatch"
            )
            if active_id == entry.id:
                owner_status = owner.status() if hasattr(owner, "status") else {}
                if owner_status.get("model_loaded"):
                    state = "ready"
                elif owner_status.get("reason_code") in ("LLAMACPP_LOADING", "LLAMACPP_RECOVERING"):
                    state = "loading"
                elif owner_status.get("reason_code") == "LLAMACPP_CRASH_LOOP" or (
                    owner_status.get("last_exit_code") and not owner_status.get("spawned_by_jarvis")
                ):
                    state = "failed"
                elif owner_status.get("runtime_reachable"):
                    state = "ready"
                else:
                    state = "stopped"
            else:
                state = "stopped"
            shared_cfg = llama_cpp_runtime_config()
            models.append({
                "id": entry.id,
                "label": entry.label,
                "runtime": entry.runtime,
                "engine": engine_label_for_entry(entry),
                "qualification": entry.qualification,
                "model_file": Path(entry.model_path).name,
                "served_model": entry.served_model,
                "ctx_size": entry.ctx_size or getattr(shared_cfg, "ctx_size", None),
                "vision": entry.vision if entry.vision is not None else getattr(shared_cfg, "vision", None),
                "thinking": entry.thinking or getattr(shared_cfg, "thinking", None),
                "native_tools": entry.native_tools,
                "port": getattr(shared_cfg, "port", None),
                "installed": installed,
                "digest_state": digest_state,
                "state": state,
            })
    return {
        "registry_present": True,
        "models": models,
        "active_id": active_id,
        "fallback_active": fallback_active,
        "fallback_from_id": fallback_from_id,
        "fallback_reason": fallback_reason,
    }


def activate_model(
    model_id: str,
    persist_choice: bool = True,
    *,
    try_fast_switch: bool = False,
) -> dict[str, Any]:
    entries, present = read_registry()
    if not present:
        raise HTTPException(status_code=404, detail="Local model registry is not configured.")
    entry = next((item for item in entries if item.id == model_id), None)
    if entry is None:
        raise HTTPException(status_code=404, detail="Unknown local model id.")

    from contextlib import nullcontext

    from app.modules.local_ai.runtime.host_start import get_spool_path, get_strata_controller
    owner = get_llama_cpp_runtime_owner()
    default = next(item for item in entries if item.qualification == "default")
    lock = getattr(owner, "_lock", None) or nullcontext()

    with lock:
        current_id = getattr(owner, "active_model_id", None) or default.id
        current_entry = next((item for item in entries if item.id == current_id), None)

        if entry.runtime == "strata":
            spool = get_spool_path()
            if spool is None or not _host_startable(entry):
                raise HTTPException(status_code=409, detail="This model requires host start.")
            current = owner.status()
            if current.get("runtime_reachable") and not current.get("spawned_by_jarvis") and (
                current_entry is None or current_entry.runtime == "llama_cpp"
            ):
                raise HTTPException(status_code=409, detail="Externally started llama-server cannot be switched here.")
            owner.stop()
            strata_ctrl = get_strata_controller()
            if current_entry is not None and current_entry.runtime == "strata" and current_entry.id != entry.id:
                # One hot model on the card: a second Strata model cannot load while the first holds the GPU.
                stopped = strata_ctrl.stop(
                    current_entry.id,
                    current_entry.unit or "",
                    current_entry.host,
                    current_entry.port or 8080,
                    current_entry.served_model or "",
                    try_fast_unload=try_fast_switch,
                )
                if stopped.state != "stopped":
                    raise HTTPException(status_code=409, detail="The previous local model has not stopped yet.")
            strata_ctrl.start(
                entry.id,
                entry.unit or "",
                entry.host,
                entry.port or 8080,
                entry.served_model or "",
                try_fast_load=try_fast_switch,
            )
            owner.active_model_id = entry.id
            owner._automatic_fallback_id = None
            if persist_choice:
                save_model_choice(entry.id)
            return owner.status()

        if not Path(entry.model_path).is_file():
            raise HTTPException(status_code=409, detail="Local model file is missing.")
        digest, _ = peek_model_sha256(entry.model_path)
        if digest is not None and digest.lower() != entry.model_sha256.lower():
            raise HTTPException(status_code=409, detail="Local model digest differs from its pinned digest.")

        if current_entry and current_entry.runtime == "strata":
            spool = get_spool_path()
            if spool is None:
                # Without the spool the backend cannot stop Strata; refuse while its port still answers.
                st = get_strata_controller().get_state(
                    current_entry.id, current_entry.host, current_entry.port or 8080, current_entry.served_model or ""
                )
                if st.state == "ready":
                    raise HTTPException(status_code=409, detail="The previous local model has not stopped yet.")
            else:
                strata_ctrl = get_strata_controller()
                stopped = strata_ctrl.stop(
                    current_entry.id,
                    current_entry.unit or "",
                    current_entry.host,
                    current_entry.port or 8080,
                    current_entry.served_model or "",
                )
                # One hot model on the card: never spawn llama-server while the previous model still answers.
                if stopped.state != "stopped":
                    raise HTTPException(status_code=409, detail="The previous local model has not stopped yet.")

        if current_entry and current_entry.runtime == "llama_cpp":
            current = owner.status()
            if current.get("runtime_reachable") and not current.get("spawned_by_jarvis"):
                raise HTTPException(status_code=409, detail="Externally started llama-server cannot be switched here.")

        if current_entry and current_entry.runtime == "strata":
            # Strata is stopped; the owner refuses to spawn llama-server while a Strata entry is active.
            owner.active_model_id = entry.id
        owner._automatic_fallback_id = None
        result = owner.switch_model(config_for_entry(entry), entry.id, default.id)
        if persist_choice:
            save_model_choice(entry.id)
        return result


def config_for_entry(entry: ModelEntry) -> LlamaCppRuntimeConfig:
    shared = llama_cpp_runtime_config()
    overrides: dict[str, Any] = {}
    if entry.model_path:
        overrides["model_path"] = entry.model_path
    if entry.model_sha256:
        overrides["model_sha256"] = entry.model_sha256
    if entry.runtime == "llama_cpp" and entry.served_model:
        overrides["model_id"] = entry.served_model
    elif entry.qualification != "default":
        overrides["model_id"] = entry.id
    for field in (
        "ctx_size",
        "n_gpu_layers",
        "extra_args",
        "thinking",
        "binary_path",
        "library_dirs",
        "pinned_build_id",
    ):
        value = getattr(entry, field, None)
        if value is not None:
            overrides[field] = value
    return replace(shared, **overrides)


def start_configured_model(*, respect_pause: bool = False) -> None:
    if respect_pause and bool(_read_pause_raw(local_workers_pause_path()).get("paused")):
        return
    from app.modules.local_ai.runtime.host_start import get_spool_path, get_strata_controller

    owner = get_llama_cpp_runtime_owner()
    active = get_active_model_entry()
    if active and active.runtime == "strata":
        spool = get_spool_path()
        if spool:
            get_strata_controller().start(
                active.id,
                active.unit or "",
                active.host,
                active.port or 8080,
                active.served_model or "",
            )
            return
    if llama_cpp_runtime_config().manage:
        owner.start()


def restore_default() -> dict[str, Any]:
    entries, present = read_registry()
    if not present:
        raise HTTPException(status_code=404, detail="Local model registry is not configured.")
    default = next(entry for entry in entries if entry.qualification == "default")
    return activate_model(default.id)


def _local_workers_control_dir() -> Path:
    override = os.environ.get("JARVIS_CONTROL_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / "jarvis-control" / "work"


def local_workers_pause_path() -> Path:
    override = os.environ.get("JARVISOS_LOCAL_WORKERS_PAUSE_FILE")
    if override:
        return Path(override).expanduser()
    return _local_workers_control_dir() / "local-workers-pause.json"


def local_worker_active_path() -> Path:
    override = os.environ.get("JARVISOS_LOCAL_WORKER_ACTIVE_FILE")
    if override:
        return Path(override).expanduser()
    return _local_workers_control_dir() / "local-worker-active.json"


def _pid_is_alive(pid: Any) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _worker_lock_held() -> bool | None:
    """Whether a local worker holds its lock; None if none ever took one. A worker in the sandbox has a process number
    that means nothing here, while the lock is seen from both sides."""
    import fcntl

    try:
        with local_worker_active_path().with_suffix(".lock").open("rb") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
    except BlockingIOError:
        return True
    except OSError:
        return None


def _read_active_local_worker() -> dict[str, Any] | None:
    path = local_worker_active_path()
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    pid = raw.get("pid")
    held = _worker_lock_held()
    if held is False or (held is None and pid is not None and not _pid_is_alive(pid)):
        # Ignore stale heartbeat from a dead process so the operator is never stuck waiting.
        return None
    return {
        "worker": str(raw.get("worker") or ""),
        "model": str(raw.get("model") or ""),
        "step": int(raw.get("step") or 0),
        "max_steps": int(raw.get("max_steps") or 0),
        "state": str(raw.get("state") or "running"),
        "started_at": raw.get("started_at"),
        "updated_at": raw.get("updated_at"),
    }


def unload_active_model() -> dict[str, Any]:
    """Stop any loaded local model (llama.cpp or Strata) so VRAM is freed for external GPU apps."""
    from contextlib import nullcontext

    from app.modules.local_ai.runtime.host_start import get_spool_path, get_strata_controller

    owner = get_llama_cpp_runtime_owner()
    lock = getattr(owner, "_lock", None) or nullcontext()
    stopped_ids: list[str] = []
    with lock:
        owner.stop()
        entries, present = read_registry()
        if present and get_spool_path() is not None:
            strata_ctrl = get_strata_controller()
            for entry in entries:
                if entry.runtime != "strata" or not _host_startable(entry):
                    continue
                st = strata_ctrl.get_state(entry.id, entry.host, entry.port or 8080, entry.served_model or "")
                if st.state in ("ready", "loading"):
                    strata_ctrl.stop(
                        entry.id,
                        entry.unit or "",
                        entry.host,
                        entry.port or 8080,
                        entry.served_model or "",
                    )
                    stopped_ids.append(entry.id)
            # What starts next is the user's choice, not a model that had the card for a while.
            chosen = _configured_model_entry(entries)
            if chosen is not None and chosen.runtime == "strata" and getattr(owner, "active_model_id", None) in {
                e.id for e in entries if e.runtime == "strata"
            }:
                owner.active_model_id = chosen.id
    return {"unloaded": True, "stopped_models": stopped_ids}


DEFAULT_AUTO_RESUME_IDLE_SECONDS = 300
GPU_IDLE_UTIL_MAX_PCT = 5
GPU_IDLE_VRAM_MAX_MIB = 1024


def auto_resume_idle_seconds() -> int:
    raw = os.environ.get("JARVISOS_GPU_AUTO_RESUME_SECONDS", "").strip()
    if not raw:
        return DEFAULT_AUTO_RESUME_IDLE_SECONDS
    try:
        return max(0, int(raw))
    except ValueError:
        return DEFAULT_AUTO_RESUME_IDLE_SECONDS


def probe_gpu_idle() -> dict[str, Any]:
    """Read live GPU utilization, VRAM usage, and active compute processes via nvidia-smi.

    Fails closed (`idle: False`) when nvidia-smi is unavailable so an unreadable GPU never
    triggers an unexpected reload over an external process.
    """
    import subprocess

    try:
        gpu_proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if gpu_proc.returncode != 0 or not gpu_proc.stdout.strip():
            return {"available": False, "idle": False, "reason": "nvidia_smi_unavailable"}
        first_line = gpu_proc.stdout.strip().splitlines()[0]
        parts = [part.strip() for part in first_line.split(",")]
        if len(parts) < 2:
            return {"available": False, "idle": False, "reason": "nvidia_smi_unparseable"}
        gpu_util = int(float(parts[0]))
        vram_mib = int(float(parts[1]))

        apps_proc = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        compute_apps = 0
        if apps_proc.returncode == 0:
            compute_apps = sum(1 for ln in apps_proc.stdout.splitlines() if ln.strip())

        is_idle = (
            gpu_util <= GPU_IDLE_UTIL_MAX_PCT
            and vram_mib < GPU_IDLE_VRAM_MAX_MIB
            and compute_apps == 0
        )
        return {
            "available": True,
            "gpu_util_pct": gpu_util,
            "vram_used_mib": vram_mib,
            "compute_apps": compute_apps,
            "idle": is_idle,
        }
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"available": False, "idle": False, "reason": "nvidia_smi_error"}


def _parse_iso_utc(raw: Any) -> Any:
    from datetime import UTC, datetime

    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    try:
        dt = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _write_pause_file(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read_pause_raw(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def tick_local_worker_auto_resume(
    *,
    gpu_probe: Any = probe_gpu_idle,
    now_fn: Any = None,
    start_model_fn: Any = None,
) -> dict[str, Any]:
    """Auto-resume local workers & reload the configured model after continuous GPU idle.

    Never kills or interrupts external GPU apps (e.g. Whisper transcription): it only counts
    time while GPU utilization <= 5%, VRAM < 1024 MiB, and zero compute processes are present.
    """
    from datetime import UTC, datetime

    now = now_fn() if now_fn is not None else datetime.now(UTC).replace(microsecond=0)
    now_iso = now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    threshold_s = auto_resume_idle_seconds()
    path = local_workers_pause_path()
    raw = _read_pause_raw(path)
    if not bool(raw.get("paused")) or threshold_s <= 0:
        return {"action": "noop", "reason": "not_paused"}
    if _read_active_local_worker() is not None:
        return {"action": "noop", "reason": "checkpointing"}
    if bool(raw.get("auto_unload")):
        unload_active_model()
        raw["auto_unload"] = False
        _write_pause_file(path, raw)

    probe = gpu_probe()
    if not probe.get("available") or not probe.get("idle"):
        if raw.get("gpu_idle_since") is not None:
            raw["gpu_idle_since"] = None
            _write_pause_file(path, raw)
        return {"action": "busy", "gpu": probe}

    idle_since = _parse_iso_utc(raw.get("gpu_idle_since"))
    if idle_since is None:
        raw["gpu_idle_since"] = now_iso
        _write_pause_file(path, raw)
        return {"action": "waiting", "idle_seconds": 0, "remaining_s": threshold_s, "gpu": probe}

    elapsed_s = max(0, int((now - idle_since).total_seconds()))
    if elapsed_s < threshold_s:
        return {
            "action": "waiting",
            "idle_seconds": elapsed_s,
            "remaining_s": threshold_s - elapsed_s,
            "gpu": probe,
        }

    _write_pause_file(
        path,
        {
            "paused": False,
            "requested_at": None,
            "reason": "auto_resumed_gpu_idle",
            "auto_unload": False,
            "gpu_idle_since": None,
            "auto_resumed_at": now_iso,
        },
    )
    reload_fn = start_model_fn if start_model_fn is not None else start_configured_model
    try:
        reload_fn()
    except Exception:  # noqa: BLE001 - worker resume must succeed even if model reload is deferred
        pass
    return {"action": "resumed", "resumed_at": now_iso, "idle_seconds": elapsed_s}


def get_local_worker_pause_status() -> dict[str, Any]:
    from datetime import UTC, datetime

    path = local_workers_pause_path()
    raw = _read_pause_raw(path)
    paused = bool(raw.get("paused"))
    requested_at = raw.get("requested_at") if isinstance(raw.get("requested_at"), str) else None
    reason = raw.get("reason") if isinstance(raw.get("reason"), str) else None
    auto_unload = bool(raw.get("auto_unload"))
    gpu_idle_since = raw.get("gpu_idle_since") if isinstance(raw.get("gpu_idle_since"), str) else None
    auto_resumed_at = raw.get("auto_resumed_at") if isinstance(raw.get("auto_resumed_at"), str) else None

    active = _read_active_local_worker()
    unloaded_now = False
    if paused and auto_unload and active is None:
        unload_active_model()
        unloaded_now = True
        auto_unload = False
        _write_pause_file(
            path,
            {
                "paused": True,
                "requested_at": requested_at,
                "reason": reason,
                "auto_unload": False,
                "gpu_idle_since": gpu_idle_since,
            },
        )
    models_info = list_models()
    loaded_ids = [
        m["id"]
        for m in models_info.get("models", [])
        if isinstance(m, dict) and m.get("state") in ("ready", "loading")
    ]
    threshold_s = auto_resume_idle_seconds()
    auto_resume_in_s: int | None = None
    if paused and active is None and threshold_s > 0 and gpu_idle_since:
        idle_dt = _parse_iso_utc(gpu_idle_since)
        if idle_dt is not None:
            elapsed = max(0, int((datetime.now(UTC) - idle_dt).total_seconds()))
            auto_resume_in_s = max(0, threshold_s - elapsed)
    return {
        "paused": paused,
        "requested_at": requested_at,
        "reason": reason,
        "active_worker": active,
        "checkpointing": paused and active is not None,
        "safe_to_use_gpu": paused and active is None,
        "model_loaded": bool(loaded_ids),
        "loaded_model_ids": loaded_ids,
        "unloaded": unloaded_now,
        "auto_resume_after_s": threshold_s,
        "gpu_idle_since": gpu_idle_since,
        "auto_resume_in_s": auto_resume_in_s,
        "auto_resumed_at": auto_resumed_at,
    }


def set_local_worker_pause(*, paused: bool, reason: str | None = None, unload_model: bool = False) -> dict[str, Any]:
    from datetime import UTC, datetime

    path = local_workers_pause_path()
    now_iso = datetime.now(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")
    active_now = _read_active_local_worker()
    pending_auto_unload = bool(paused and unload_model and active_now is not None)
    _write_pause_file(
        path,
        {
            "paused": bool(paused),
            "requested_at": now_iso if paused else None,
            "reason": (reason or "operator_pause") if paused else None,
            "auto_unload": pending_auto_unload,
            "gpu_idle_since": None,
        },
    )

    unloaded = False
    if paused and unload_model and active_now is None:
        unload_active_model()
        unloaded = True

    status = get_local_worker_pause_status()
    status["unloaded"] = bool(status.get("unloaded") or unloaded)
    return status
