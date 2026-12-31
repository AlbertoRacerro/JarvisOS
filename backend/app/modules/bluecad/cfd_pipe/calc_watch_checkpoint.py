"""Proven cooperative checkpoint pause/resume for CFD calculations (spec 522, Slice 4).

Supports ONLY proven steady OpenFOAM solvers:
- ``simpleFoam``
- ``buoyantBoussinesqSimpleFoam``

Explicitly unsupported (fail closed, never pretend, never signal/cancel):
- ``twoPhaseEulerFoam`` (``pause_checkpoint_unsupported``: restart-field continuity not yet proven)
- static FEM (``calculix``, ``freecad_fem``) and mesh tools (``gmsh``, ``mesh``, ``snappyHexMesh``)
- any other unknown solver/tool

Properties:
- Independent of delegated cgroup v2 availability.
- Cooperative ``writeNow`` only mutates ``system/controlDict`` via atomic temp + ``fsync`` + ``os.replace``
  when ``runTimeModifiable`` is ``true``.
- Zero bare numeric ``os.kill``, ``killpg``, or ``/proc`` scanning.
- Verifies checkpoint completeness (all required fields for solver mode and turbulence model present,
  non-empty, non-symlink, with ``internalField``), ASCII finiteness (no NaN/Inf tokens), and parallel
  ``processor*`` time-directory consistency (contiguous ``processor0..processor{N-1}`` at the exact same
  latest time directory).
- Persists SHA-256 digests in ``checkpoint_manifest.json`` via atomic temp + ``fsync`` + ``os.replace``.
- Resume verifies ``checkpoint_manifest.json`` SHA-256 digests, completeness, finiteness, and parallel
  consistency fail-closed before switching ``startFrom latestTime; stopAt endTime;``, preserving prior
  ``active_elapsed_s`` and ``paused_elapsed_s`` in ``<run_id>.timing.json``.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from app.modules.bluecad.cfd_pipe import run_timing
from app.modules.bluecad.cfd_pipe.calc_watch_alerts import emit_pause_unsupported_watch_alert
from app.modules.bluecad.cfd_pipe.foam_dict import FoamDictError, fmt_scalar

CHECKPOINT_MANIFEST_FILENAME = "checkpoint_manifest.json"
MANIFEST_SCHEMA_VERSION = 1
CHECKPOINT_UNSUPPORTED_CODE = "pause_checkpoint_unsupported"

SUPPORTED_CHECKPOINT_SOLVERS: frozenset[str] = frozenset(
    {
        "simpleFoam",
        "buoyantBoussinesqSimpleFoam",
    }
)

UNSUPPORTED_CHECKPOINT_DETAILS: dict[str, tuple[str, str]] = {
    "twoPhaseEulerFoam": (
        "restart-field continuity not yet proven",
        "continuità dei campi di riavvio non ancora dimostrata per twoPhaseEulerFoam",
    ),
    "calculix": (
        "static FEM solver does not support cooperative checkpoint pause",
        "il solver FEM statico CalculiX non supporta la pausa cooperativa tramite checkpoint",
    ),
    "gmsh": (
        "mesh tool does not support cooperative checkpoint pause",
        "lo strumento di meshing Gmsh non supporta la pausa cooperativa tramite checkpoint",
    ),
    "freecad_fem": (
        "static FEM tool does not support cooperative checkpoint pause",
        "lo strumento FEM statico FreeCAD non supporta la pausa cooperativa tramite checkpoint",
    ),
    "mesh": (
        "mesh tool does not support cooperative checkpoint pause",
        "la fase di meshing non supporta la pausa cooperativa tramite checkpoint",
    ),
    "snappyHexMesh": (
        "mesh tool does not support cooperative checkpoint pause",
        "lo strumento snappyHexMesh non supporta la pausa cooperativa tramite checkpoint",
    ),
}

_PROC_DIR_RE = re.compile(r"^processor(\d+)$")
_NONFINITE_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_])[-+]?(?:nan|inf|infinity)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_LINE_COMMENT_RE = re.compile(r"//[^\n]*")
_TOP_ENTRY_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?P<key>[A-Za-z_][A-Za-z0-9_]*)(?P<gap>[ \t]+)(?P<val>[^;{}\n]+);(?P<trail>[^\n]*)$"
)
_FOAM_FILE_RE = re.compile(r"\bFoamFile\s*\{")
_INTERNAL_FIELD_RE = re.compile(r"\binternalField\b\s+[^;]+;", re.DOTALL)
_STREAM_CHUNK_BYTES = 262_144  # streaming I/O buffer only; loops to EOF with no total-byte cap


def checkpoint_support(solver_mode: str | None) -> tuple[bool, str | None, str, str]:
    """Return ``(supported, reason_code, detail_en, detail_it)`` for ``solver_mode``."""
    mode = str(solver_mode or "").strip()
    if mode in SUPPORTED_CHECKPOINT_SOLVERS:
        return (
            True,
            None,
            f"cooperative checkpoint pause supported for {mode}",
            f"pausa cooperativa tramite checkpoint supportata per {mode}",
        )
    if mode in UNSUPPORTED_CHECKPOINT_DETAILS:
        detail_en, detail_it = UNSUPPORTED_CHECKPOINT_DETAILS[mode]
        return False, CHECKPOINT_UNSUPPORTED_CODE, detail_en, detail_it
    label = mode or "unknown"
    return (
        False,
        CHECKPOINT_UNSUPPORTED_CODE,
        f"cooperative checkpoint pause not supported for {label}",
        f"pausa cooperativa tramite checkpoint non supportata per {label}",
    )


def required_checkpoint_fields(
    solver_mode: str,
    *,
    simulation_type: str = "RAS",
    ras_model: str | None = "kOmegaSST",
) -> tuple[str, ...]:
    """Required OpenFOAM field files for a complete resumable checkpoint."""
    if solver_mode not in SUPPORTED_CHECKPOINT_SOLVERS:
        raise ValueError(f"{CHECKPOINT_UNSUPPORTED_CODE}: {solver_mode!r}")
    if solver_mode == "buoyantBoussinesqSimpleFoam":
        base = ("U", "p", "p_rgh", "T", "alphat")
    else:
        base = ("U", "p")
    if simulation_type == "laminar":
        return base
    if simulation_type != "RAS":
        raise ValueError(f"unsupported simulation_type for checkpoint: {simulation_type!r}")
    turb = ("k", "omega", "nut") if ras_model == "kOmegaSST" else ("k", "epsilon", "nut")
    return (*base, *turb)


def _strip_comments(text: str) -> str:
    without_block = _BLOCK_COMMENT_RE.sub("", text)
    return _LINE_COMMENT_RE.sub("", without_block)


def _find_matching_brace(text: str, open_idx: int) -> int:
    depth = 0
    for idx in range(open_idx, len(text)):
        ch = text[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return idx
    raise ValueError("unclosed '{' in OpenFOAM file")


def _strip_foam_file_header(text: str) -> str:
    clean = _strip_comments(text)
    match = _FOAM_FILE_RE.search(clean)
    if match is None:
        return clean
    brace_idx = clean.find("{", match.start())
    if brace_idx < 0:
        raise ValueError("malformed FoamFile header")
    close_idx = _find_matching_brace(clean, brace_idx)
    return clean[: match.start()] + clean[close_idx + 1 :]


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_STREAM_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
    return digest.hexdigest(), total


def _fsync_dir(directory: Path) -> None:
    try:
        dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


def _atomic_write_text(path: Path, content: str, *, bump_mtime_s: float | None = None) -> None:
    """Write ``content`` to ``path`` via unique temp file + ``fsync`` + ``os.replace``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if bump_mtime_s is not None:
            base_mtime = path.stat().st_mtime if path.exists() else time.time()
            later = base_mtime + float(bump_mtime_s)
            os.utime(tmp, (later, later))
        os.replace(tmp, path)
        _fsync_dir(path.parent)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    text = json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n"
    _atomic_write_text(path, text)


def _iter_top_level_lines(text: str) -> list[tuple[int, str]]:
    """Return ``(depth_before_line, line)`` tracking brace depth across lines outside comments."""
    depth = 0
    in_block = False
    out: list[tuple[int, str]] = []
    for line in text.splitlines(keepends=True):
        out.append((depth, line))
        idx = 0
        length = len(line)
        while idx < length:
            if in_block:
                end = line.find("*/", idx)
                if end < 0:
                    break
                in_block = False
                idx = end + 2
                continue
            if line.startswith("//", idx):
                break
            if line.startswith("/*", idx):
                in_block = True
                idx += 2
                continue
            ch = line[idx]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth = max(depth - 1, 0)
            idx += 1
    return out


def read_control_dict_settings(control_dict_path: Path) -> dict[str, str]:
    """Extract top-level scalar entries from ``system/controlDict`` (refuses symlinks)."""
    if control_dict_path.is_symlink():
        raise ValueError("system/controlDict must not be a symlink")
    text = control_dict_path.read_text(encoding="utf-8")
    settings: dict[str, str] = {}
    for depth, raw_line in _iter_top_level_lines(text):
        if depth != 0:
            continue
        clean = _LINE_COMMENT_RE.sub("", raw_line).rstrip("\r\n")
        match = _TOP_ENTRY_RE.match(clean)
        if match is not None:
            settings[match.group("key")] = match.group("val").strip()
    return settings


def has_run_time_modifiable(control_dict_path: Path) -> bool:
    """True ONLY when top-level ``runTimeModifiable`` is strictly ``true``."""
    try:
        settings = read_control_dict_settings(control_dict_path)
    except (OSError, ValueError):
        return False
    return settings.get("runTimeModifiable", "").strip().lower() == "true"


def _rewrite_control_dict_keys(text: str, updates: Mapping[str, Any]) -> str:
    """Replace top-level scalar entries in ``system/controlDict`` while preserving all other text."""
    formatted: dict[str, str] = {}
    for key, raw_val in updates.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise FoamDictError(f"unsafe controlDict key: {key!r}")
        formatted[key] = fmt_scalar(raw_val)

    lines_out: list[str] = []
    replaced: set[str] = set()
    for depth, raw_line in _iter_top_level_lines(text):
        if depth == 0:
            ending = "\r\n" if raw_line.endswith("\r\n") else ("\n" if raw_line.endswith("\n") else "")
            body = raw_line[: len(raw_line) - len(ending)] if ending else raw_line
            match = _TOP_ENTRY_RE.match(body)
            if match is not None and match.group("key") in formatted:
                key = match.group("key")
                replaced.add(key)
                lines_out.append(
                    f"{match.group('indent')}{key}{match.group('gap')}{formatted[key]};{match.group('trail')}{ending}"
                )
                continue
        lines_out.append(raw_line)

    missing = [key for key in formatted if key not in replaced]
    if missing:
        raise ValueError(f"controlDict missing top-level keys: {', '.join(missing)}")
    return "".join(lines_out)


def request_write_now(
    case_dir: Path,
    *,
    expected_solver_mode: str | None = None,
    bump_mtime_s: float = 3600.0,
) -> tuple[bool, str | None]:
    """Atomically write ``stopAt writeNow;`` into ``system/controlDict``.

    Only mutates ``system/controlDict`` when ``runTimeModifiable`` is strictly ``true`` and the solver
    is in ``SUPPORTED_CHECKPOINT_SOLVERS``. Bumps ``mtime`` past OpenFOAM's ``fileModificationSkew``
    (10 s) so the running solver reads the update between iterations. Never signals any process.
    """
    control_path = Path(case_dir) / "system" / "controlDict"
    if control_path.is_symlink():
        return False, "control_dict_symlink"
    if not control_path.is_file():
        return False, "control_dict_missing"
    try:
        raw_text = control_path.read_text(encoding="utf-8")
        settings = read_control_dict_settings(control_path)
    except (OSError, ValueError):
        return False, "control_dict_unreadable"

    app = settings.get("application", "").strip()
    effective_solver = expected_solver_mode or app
    supported, reason_code, _en, _it = checkpoint_support(effective_solver)
    if not supported:
        return False, reason_code
    if app and expected_solver_mode and app != expected_solver_mode:
        return False, "control_dict_solver_mismatch"
    if settings.get("runTimeModifiable", "").strip().lower() != "true":
        return False, "run_time_modifiable_false"
    if "stopAt" not in settings:
        return False, "control_dict_missing_stop_at"

    try:
        updated = _rewrite_control_dict_keys(raw_text, {"stopAt": "writeNow"})
        _atomic_write_text(control_path, updated, bump_mtime_s=bump_mtime_s)
    except (OSError, ValueError):
        return False, "control_dict_write_failed"
    return True, None


def prepare_latest_time_resume(
    case_dir: Path,
    *,
    expected_solver_mode: str | None = None,
    end_time: int | float | None = None,
    bump_mtime_s: float = 3600.0,
) -> tuple[bool, str | None]:
    """Atomically set ``startFrom latestTime; stopAt endTime;`` in ``system/controlDict``."""
    control_path = Path(case_dir) / "system" / "controlDict"
    if control_path.is_symlink():
        return False, "control_dict_symlink"
    if not control_path.is_file():
        return False, "control_dict_missing"
    try:
        raw_text = control_path.read_text(encoding="utf-8")
        settings = read_control_dict_settings(control_path)
    except (OSError, ValueError):
        return False, "control_dict_unreadable"

    app = settings.get("application", "").strip()
    effective_solver = expected_solver_mode or app
    supported, reason_code, _en, _it = checkpoint_support(effective_solver)
    if not supported:
        return False, reason_code
    if app and expected_solver_mode and app != expected_solver_mode:
        return False, "control_dict_solver_mismatch"

    updates: dict[str, Any] = {"startFrom": "latestTime", "stopAt": "endTime"}
    if end_time is not None:
        updates["endTime"] = end_time
    try:
        updated = _rewrite_control_dict_keys(raw_text, updates)
        _atomic_write_text(control_path, updated, bump_mtime_s=bump_mtime_s)
    except (OSError, ValueError):
        return False, "control_dict_write_failed"
    return True, None


def _list_numeric_time_dirs(base: Path, *, allow_zero: bool = False) -> tuple[list[tuple[float, str, Path]], str | None]:
    if not base.is_dir():
        return [], f"missing_dir:{base.name}"
    items: list[tuple[float, str, Path]] = []
    for entry in base.iterdir():
        if entry.is_symlink():
            try:
                val = float(entry.name)
            except ValueError:
                continue
            if math.isfinite(val) and (allow_zero or val > 0.0):
                return [], f"symlink_time_dir:{entry.name}"
            continue
        if not entry.is_dir():
            continue
        try:
            value = float(entry.name)
        except ValueError:
            continue
        if math.isfinite(value) and (allow_zero or value > 0.0):
            items.append((value, entry.name, entry))
    items.sort(key=lambda item: item[0])
    return items, None


def _parallel_processor_dirs(case_dir: Path) -> tuple[list[Path], str | None]:
    """Return contiguous ``processor0..processor{N-1}`` directories or an error code."""
    numbered: list[tuple[int, Path]] = []
    for entry in case_dir.iterdir():
        match = _PROC_DIR_RE.fullmatch(entry.name)
        if match is None:
            continue
        if entry.is_symlink() or not entry.is_dir():
            return [], f"invalid_processor_dir:{entry.name}"
        numbered.append((int(match.group(1)), entry))
    if not numbered:
        return [], None
    numbered.sort(key=lambda item: item[0])
    expected_indices = list(range(len(numbered)))
    actual_indices = [idx for idx, _ in numbered]
    if actual_indices != expected_indices:
        return [], f"non_contiguous_processors:{','.join(str(i) for i in actual_indices)}"
    return [path for _, path in numbered], None


def check_field_file_finite(path: Path, *, require_internal_field: bool = True) -> tuple[bool, str | None]:
    """Verify a field file is non-symlink, non-empty, valid UTF-8, and free of NaN/Inf tokens."""
    if path.is_symlink():
        return False, "symlink_file"
    if not path.is_file():
        return False, "missing_file"
    try:
        size = path.stat().st_size
    except OSError:
        return False, "unreadable_file"
    if size <= 0:
        return False, "empty_file"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False, "unreadable_or_binary_file"
    if not text.strip():
        return False, "empty_file"
    try:
        body = _strip_foam_file_header(text)
    except ValueError:
        return False, "malformed_foam_header"
    match = _NONFINITE_TOKEN_RE.search(body)
    if match is not None:
        return False, f"nonfinite_token:{match.group(0)}"
    if require_internal_field and _INTERNAL_FIELD_RE.search(body) is None:
        return False, "missing_internal_field"
    return True, None


def _collect_checkpoint_time_files(
    case_root: Path,
    time_dir: Path,
    required_fields: tuple[str, ...],
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Verify required fields and collect SHA-256 metadata for every file in ``time_dir``."""
    errors: list[str] = []
    entries: dict[str, dict[str, Any]] = {}
    required_set = set(required_fields)

    for field_name in required_fields:
        fpath = time_dir / field_name
        ok, err = check_field_file_finite(fpath, require_internal_field=True)
        if not ok:
            rel = fpath.relative_to(case_root).as_posix()
            errors.append(f"required_field_invalid:{rel}:{err}")

    if not time_dir.is_dir():
        return entries, errors

    for item in sorted(time_dir.rglob("*")):
        rel = item.relative_to(case_root).as_posix()
        if item.is_symlink():
            errors.append(f"symlink_in_checkpoint:{rel}")
            continue
        if item.is_dir():
            continue
        resolved = item.resolve()
        if not resolved.is_relative_to(case_root):
            errors.append(f"path_escape:{rel}")
            continue
        if item.parent == time_dir:
            ok, err = check_field_file_finite(item, require_internal_field=item.name in required_set)
            if not ok:
                errors.append(f"field_invalid:{rel}:{err}")
                continue
        else:
            # Files under e.g. uniform/ must still be non-empty and free of NaN/Inf if text.
            try:
                if item.stat().st_size <= 0:
                    errors.append(f"empty_auxiliary_file:{rel}")
                    continue
                try:
                    aux_text = item.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    aux_text = None
                if aux_text is not None:
                    aux_body = _strip_comments(aux_text)
                    nf = _NONFINITE_TOKEN_RE.search(aux_body)
                    if nf is not None:
                        errors.append(f"nonfinite_auxiliary:{rel}:{nf.group(0)}")
                        continue
            except OSError:
                errors.append(f"unreadable_auxiliary_file:{rel}")
                continue
        digest, size = _sha256_file(item)
        entries[rel] = {"sha256": digest, "size": size}
    return entries, errors


def inspect_checkpoint(
    case_dir: Path,
    *,
    solver_mode: str,
    simulation_type: str = "RAS",
    ras_model: str | None = "kOmegaSST",
) -> dict[str, Any]:
    """Inspect a case directory's latest checkpoint without modifying anything."""
    supported, reason_code, detail_en, _detail_it = checkpoint_support(solver_mode)
    if not supported:
        return {"ok": False, "reason": reason_code, "details": [detail_en]}

    case_root = Path(case_dir).resolve()
    if not case_root.is_dir():
        return {"ok": False, "reason": "case_dir_missing", "details": ["case directory does not exist"]}

    try:
        req_fields = required_checkpoint_fields(
            solver_mode,
            simulation_type=simulation_type,
            ras_model=ras_model,
        )
    except ValueError as exc:
        return {"ok": False, "reason": "invalid_checkpoint_config", "details": [str(exc)]}

    proc_dirs, proc_err = _parallel_processor_dirs(case_root)
    if proc_err is not None:
        return {"ok": False, "reason": "processor_layout_invalid", "details": [proc_err]}

    all_files: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    if proc_dirs:
        latest_per_proc: dict[str, tuple[str, Path]] = {}
        for pdir in proc_dirs:
            times, terr = _list_numeric_time_dirs(pdir, allow_zero=False)
            if terr is not None:
                return {"ok": False, "reason": "checkpoint_time_invalid", "details": [f"{pdir.name}:{terr}"]}
            if not times:
                return {
                    "ok": False,
                    "reason": "checkpoint_time_missing",
                    "details": [f"{pdir.name} has no non-zero checkpoint time directory"],
                }
            _val, name, path = times[-1]
            latest_per_proc[pdir.name] = (name, path)

        unique_times = {name for name, _ in latest_per_proc.values()}
        if len(unique_times) != 1:
            summary = ", ".join(f"{pname}={tname}" for pname, (tname, _) in sorted(latest_per_proc.items()))
            return {
                "ok": False,
                "reason": "processor_time_mismatch",
                "details": [f"parallel processor time directories disagree: {summary}"],
            }
        checkpoint_time = next(iter(unique_times))
        for _pname, (_tname, tpath) in sorted(latest_per_proc.items()):
            fmap, ferrs = _collect_checkpoint_time_files(case_root, tpath, req_fields)
            all_files.update(fmap)
            errors.extend(ferrs)
        parallel = True
        processor_count = len(proc_dirs)
    else:
        times, terr = _list_numeric_time_dirs(case_root, allow_zero=False)
        if terr is not None:
            return {"ok": False, "reason": "checkpoint_time_invalid", "details": [terr]}
        if not times:
            return {
                "ok": False,
                "reason": "checkpoint_time_missing",
                "details": ["case directory has no non-zero checkpoint time directory"],
            }
        _val, checkpoint_time, tpath = times[-1]
        fmap, ferrs = _collect_checkpoint_time_files(case_root, tpath, req_fields)
        all_files.update(fmap)
        errors.extend(ferrs)
        parallel = False
        processor_count = 1

    if errors:
        return {
            "ok": False,
            "reason": "checkpoint_incomplete_or_nonfinite",
            "details": errors,
            "checkpoint_time": checkpoint_time,
        }

    return {
        "ok": True,
        "reason": None,
        "details": [],
        "solver_mode": solver_mode,
        "simulation_type": simulation_type,
        "ras_model": ras_model,
        "parallel": parallel,
        "processor_count": processor_count,
        "checkpoint_time": checkpoint_time,
        "required_fields": list(req_fields),
        "files": dict(sorted(all_files.items())),
    }


def resolve_manifest_path(case_dir: Path, manifest_dir: Path | None = None) -> Path:
    base = Path(manifest_dir) if manifest_dir is not None else Path(case_dir)
    return base / CHECKPOINT_MANIFEST_FILENAME


def write_checkpoint_manifest(
    case_dir: Path,
    *,
    solver_mode: str,
    simulation_type: str = "RAS",
    ras_model: str | None = "kOmegaSST",
    manifest_dir: Path | None = None,
    timing: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify checkpoint completeness/finiteness/consistency and atomically write ``checkpoint_manifest.json``."""
    report = inspect_checkpoint(
        case_dir,
        solver_mode=solver_mode,
        simulation_type=simulation_type,
        ras_model=ras_model,
    )
    if not report["ok"]:
        return {
            "ok": False,
            "reason": report["reason"],
            "details": report["details"],
            "manifest_path": None,
            "manifest": None,
        }

    case_root = Path(case_dir).resolve()
    control_path = case_root / "system" / "controlDict"
    control_sha: str | None = None
    if control_path.is_file() and not control_path.is_symlink():
        control_sha, _ = _sha256_file(control_path)

    manifest: dict[str, Any] = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "solver_mode": solver_mode,
        "simulation_type": simulation_type,
        "ras_model": ras_model,
        "parallel": bool(report["parallel"]),
        "processor_count": int(report["processor_count"]),
        "checkpoint_time": report["checkpoint_time"],
        "required_fields": list(report["required_fields"]),
        "created_at": run_timing.now_iso(),
        "active_elapsed_s": timing.get("active_elapsed_s") if isinstance(timing, Mapping) else None,
        "paused_elapsed_s": float(timing.get("paused_elapsed_s") or 0.0) if isinstance(timing, Mapping) else 0.0,
        "unobserved_gap_s": float(timing.get("unobserved_gap_s") or 0.0) if isinstance(timing, Mapping) else 0.0,
        "control_dict_sha256": control_sha,
        "files": report["files"],
    }
    manifest_path = resolve_manifest_path(case_root, manifest_dir)
    _atomic_write_json(manifest_path, manifest)
    return {
        "ok": True,
        "reason": None,
        "details": [],
        "manifest_path": str(manifest_path),
        "manifest": manifest,
    }


def verify_checkpoint_manifest(
    case_dir: Path,
    *,
    manifest_path: Path | None = None,
    manifest_dir: Path | None = None,
    expected_solver_mode: str | None = None,
) -> dict[str, Any]:
    """Fail-closed verification of ``checkpoint_manifest.json``, SHA-256 digests, completeness, and finiteness."""
    case_root = Path(case_dir).resolve()
    target = Path(manifest_path) if manifest_path is not None else resolve_manifest_path(case_root, manifest_dir)
    if target.is_symlink():
        return {"ok": False, "reason": "manifest_symlink", "details": ["checkpoint_manifest.json must not be a symlink"]}
    if not target.is_file():
        return {"ok": False, "reason": "manifest_missing", "details": ["checkpoint_manifest.json is missing"]}
    try:
        manifest = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "reason": "manifest_unreadable", "details": [str(exc)]}
    if not isinstance(manifest, dict):
        return {"ok": False, "reason": "manifest_invalid", "details": ["manifest root must be a JSON object"]}
    if manifest.get("schema_version") != MANIFEST_SCHEMA_VERSION:
        return {"ok": False, "reason": "manifest_schema_unsupported", "details": ["unexpected schema_version"]}

    solver_mode = manifest.get("solver_mode")
    supported, reason_code, detail_en, _detail_it = checkpoint_support(solver_mode)
    if not supported:
        return {"ok": False, "reason": reason_code, "details": [detail_en]}
    if expected_solver_mode is not None and solver_mode != expected_solver_mode:
        return {
            "ok": False,
            "reason": "manifest_solver_mismatch",
            "details": [f"expected {expected_solver_mode}, found {solver_mode}"],
        }

    simulation_type = str(manifest.get("simulation_type") or "RAS")
    ras_model = manifest.get("ras_model")
    parallel = bool(manifest.get("parallel"))
    processor_count = manifest.get("processor_count")
    checkpoint_time = manifest.get("checkpoint_time")
    files = manifest.get("files")

    if not isinstance(processor_count, int) or isinstance(processor_count, bool) or processor_count < 1:
        return {"ok": False, "reason": "manifest_invalid", "details": ["invalid processor_count"]}
    if not isinstance(checkpoint_time, str) or not checkpoint_time.strip():
        return {"ok": False, "reason": "manifest_invalid", "details": ["invalid checkpoint_time"]}
    if not isinstance(files, dict) or not files:
        return {"ok": False, "reason": "manifest_invalid", "details": ["manifest files map is empty"]}
    control_sha = manifest.get("control_dict_sha256")
    control_path = case_root / "system" / "controlDict"
    if not isinstance(control_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", control_sha):
        return {"ok": False, "reason": "manifest_invalid", "details": ["invalid control_dict_sha256"]}
    if control_path.is_symlink() or not control_path.is_file():
        return {"ok": False, "reason": "control_dict_missing", "details": ["system/controlDict is missing or a symlink"]}
    try:
        actual_sha, _ = _sha256_file(control_path)
    except OSError:
        return {"ok": False, "reason": "control_dict_unreadable", "details": ["system/controlDict is unreadable"]}
    if actual_sha != control_sha:
        return {"ok": False, "reason": "control_dict_sha256_mismatch", "details": ["system/controlDict changed after checkpoint"]}

    # Validate current on-disk checkpoint structure, required fields, finiteness, and parallel consistency.
    live = inspect_checkpoint(
        case_root,
        solver_mode=str(solver_mode),
        simulation_type=simulation_type,
        ras_model=str(ras_model) if ras_model is not None else None,
    )
    if not live["ok"]:
        return {"ok": False, "reason": live["reason"], "details": live["details"]}
    if bool(live["parallel"]) != parallel or int(live["processor_count"]) != processor_count:
        return {
            "ok": False,
            "reason": "processor_layout_mismatch",
            "details": [
                f"manifest expects parallel={parallel} count={processor_count}, "
                f"found parallel={live['parallel']} count={live['processor_count']}"
            ],
        }
    if live["checkpoint_time"] != checkpoint_time:
        return {
            "ok": False,
            "reason": "checkpoint_time_mismatch",
            "details": [
                f"manifest expects checkpoint_time={checkpoint_time}, found {live['checkpoint_time']}"
            ],
        }

    expected_req = required_checkpoint_fields(
        str(solver_mode),
        simulation_type=simulation_type,
        ras_model=str(ras_model) if ras_model is not None else None,
    )
    required_rel_paths: list[str] = []
    if parallel:
        for idx in range(processor_count):
            for field_name in expected_req:
                required_rel_paths.append(f"processor{idx}/{checkpoint_time}/{field_name}")
    else:
        for field_name in expected_req:
            required_rel_paths.append(f"{checkpoint_time}/{field_name}")

    errors: list[str] = []
    for rel in required_rel_paths:
        if rel not in files:
            errors.append(f"manifest_missing_required_field:{rel}")

    live_files: dict[str, dict[str, Any]] = live["files"]
    for rel, meta in sorted(files.items()):
        if not isinstance(rel, str) or not isinstance(meta, dict):
            errors.append(f"manifest_entry_invalid:{rel!r}")
            continue
        expected_sha = meta.get("sha256")
        expected_size = meta.get("size")
        if not isinstance(expected_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
            errors.append(f"manifest_digest_invalid:{rel}")
            continue
        if not isinstance(expected_size, int) or isinstance(expected_size, bool) or expected_size <= 0:
            errors.append(f"manifest_size_invalid:{rel}")
            continue
        current = live_files.get(rel)
        if current is None:
            errors.append(f"file_missing:{rel}")
            continue
        if current["size"] != expected_size:
            errors.append(f"size_mismatch:{rel}")
            continue
        if current["sha256"] != expected_sha:
            errors.append(f"sha256_mismatch:{rel}")

    extra_files = sorted(set(live_files.keys()) - set(files.keys()))
    for rel in extra_files:
        errors.append(f"unexpected_checkpoint_file:{rel}")

    if errors:
        return {
            "ok": False,
            "reason": "checkpoint_verification_failed",
            "details": errors,
        }

    return {
        "ok": True,
        "reason": None,
        "details": [],
        "manifest": manifest,
        "manifest_path": str(target),
        "checkpoint_time": checkpoint_time,
        "files_verified": len(files),
    }


def _read_boot_id() -> str | None:
    try:
        value = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        return value or None
    except OSError:
        return None


def pause_with_checkpoint(
    case_dir: Path,
    *,
    run_id: str,
    solver_mode: str,
    simulation_type: str = "RAS",
    ras_model: str | None = "kOmegaSST",
    manifest_dir: Path | None = None,
    timing_dir: Path | None = None,
    timing_id: str | None = None,
    wait_for_exit: Callable[[], bool] | None = None,
    paused_at_mono: float | None = None,
    notifier: Any | None = None,
    notify_sender: Callable[[str], str | None] | None = None,
    notify_log: Callable[[str], None] | None = None,
    bot: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Cooperatively pause a supported solver via ``writeNow``, verify checkpoint, and write manifest.

    For unsupported solvers (``twoPhaseEulerFoam``, static FEM, mesh tools), leaves the run completely
    untouched, never modifies ``controlDict``, never signals any process, and emits the explicit safe
    Italian unsupported alert.
    """
    timing_snapshot: dict[str, Any] | None = None
    if timing_dir is not None and timing_id is not None:
        timing_snapshot = run_timing.read_timing(timing_dir, timing_id)

    supported, reason_code, detail_en, detail_it = checkpoint_support(solver_mode)
    if not supported:
        alert = emit_pause_unsupported_watch_alert(
            run_id=run_id,
            reason_code=reason_code or CHECKPOINT_UNSUPPORTED_CODE,
            reason_it=detail_it,
            timing=timing_snapshot,
            checkpoint_available=False,
            notifier=notifier,
            notify_sender=notify_sender,
            notify_log=notify_log,
            bot=bot,
        )
        return {
            "paused": False,
            "pause_method": None,
            "pause_unsupported_reason": reason_code or CHECKPOINT_UNSUPPORTED_CODE,
            "reason": detail_en,
            "solver_mode": solver_mode,
            "checkpoint_time": None,
            "manifest_path": None,
            "manifest": None,
            "alert_sent": bool(alert.get("sent")),
            "alert_text": alert.get("text"),
        }

    ok, write_err = request_write_now(case_dir, expected_solver_mode=solver_mode)
    if not ok:
        reason_code = write_err or "control_dict_write_failed"
        alert = emit_pause_unsupported_watch_alert(
            run_id=run_id,
            reason_code=reason_code,
            reason_it=f"impossibile richiedere writeNow su system/controlDict ({reason_code})",
            timing=timing_snapshot,
            checkpoint_available=True,
            notifier=notifier,
            notify_sender=notify_sender,
            notify_log=notify_log,
            bot=bot,
        )
        return {
            "paused": False,
            "pause_method": None,
            "pause_unsupported_reason": reason_code,
            "reason": reason_code,
            "solver_mode": solver_mode,
            "checkpoint_time": None,
            "manifest_path": None,
            "manifest": None,
            "alert_sent": bool(alert.get("sent")),
            "alert_text": alert.get("text"),
        }

    if wait_for_exit is not None and not wait_for_exit():
        return {
            "paused": False,
            "pause_method": None,
            "pause_unsupported_reason": "solver_did_not_exit_cleanly",
            "reason": "solver did not exit cleanly after writeNow",
            "solver_mode": solver_mode,
            "checkpoint_time": None,
            "manifest_path": None,
            "manifest": None,
            "alert_sent": False,
            "alert_text": None,
        }

    if timing_dir is not None and timing_id is not None:
        pause_mono = float(paused_at_mono if paused_at_mono is not None else time.monotonic())
        timing_snapshot = run_timing.record_pause_started(
            timing_dir,
            timing_id,
            paused_at_mono=pause_mono,
            boot_id=_read_boot_id(),
        )

    manifest_res = write_checkpoint_manifest(
        case_dir,
        solver_mode=solver_mode,
        simulation_type=simulation_type,
        ras_model=ras_model,
        manifest_dir=manifest_dir,
        timing=timing_snapshot,
    )
    if not manifest_res["ok"]:
        return {
            "paused": False,
            "pause_method": None,
            "pause_unsupported_reason": str(manifest_res["reason"]),
            "reason": "; ".join(manifest_res["details"]) or str(manifest_res["reason"]),
            "solver_mode": solver_mode,
            "checkpoint_time": None,
            "manifest_path": None,
            "manifest": None,
            "details": manifest_res["details"],
            "alert_sent": False,
            "alert_text": None,
        }

    return {
        "paused": True,
        "pause_method": "checkpoint",
        "pause_unsupported_reason": None,
        "reason": None,
        "solver_mode": solver_mode,
        "checkpoint_time": manifest_res["manifest"]["checkpoint_time"],
        "manifest_path": manifest_res["manifest_path"],
        "manifest": manifest_res["manifest"],
        "timing": timing_snapshot,
        "alert_sent": False,
        "alert_text": None,
    }


def resume_from_checkpoint(
    case_dir: Path,
    *,
    solver_mode: str,
    manifest_path: Path | None = None,
    manifest_dir: Path | None = None,
    end_time: int | float | None = None,
    timing_dir: Path | None = None,
    timing_id: str | None = None,
    resumed_at_mono: float | None = None,
) -> dict[str, Any]:
    """Fail-closed resume verification + ``startFrom latestTime;`` + timing preservation."""
    supported, reason_code, detail_en, _detail_it = checkpoint_support(solver_mode)
    if not supported:
        return {
            "resumed": False,
            "reason": reason_code or CHECKPOINT_UNSUPPORTED_CODE,
            "details": [detail_en],
            "manifest": None,
            "timing": None,
        }

    verified = verify_checkpoint_manifest(
        case_dir,
        manifest_path=manifest_path,
        manifest_dir=manifest_dir,
        expected_solver_mode=solver_mode,
    )
    if not verified["ok"]:
        return {
            "resumed": False,
            "reason": verified["reason"],
            "details": verified["details"],
            "manifest": None,
            "timing": None,
        }

    ok, write_err = prepare_latest_time_resume(
        case_dir,
        expected_solver_mode=solver_mode,
        end_time=end_time,
    )
    if not ok:
        return {
            "resumed": False,
            "reason": write_err or "control_dict_write_failed",
            "details": [write_err or "failed to update system/controlDict for latestTime resume"],
            "manifest": None,
            "timing": None,
        }

    timing_snapshot: dict[str, Any] | None = None
    if timing_dir is not None and timing_id is not None:
        resume_mono = float(resumed_at_mono if resumed_at_mono is not None else time.monotonic())
        prior = run_timing.read_timing(timing_dir, timing_id)
        boot_id = _read_boot_id()
        if boot_id is None or prior.get("pause_boot_id") is None or prior.get("pause_boot_id") != boot_id:
            run_timing.record_unobserved_gap(timing_dir, timing_id)
            run_timing.update_timing(timing_dir, timing_id, pause_started_mono=None)
        timing_snapshot = run_timing.record_pause_resumed(
            timing_dir,
            timing_id,
            resumed_at_mono=resume_mono,
            boot_id=boot_id,
        )

    return {
        "resumed": True,
        "reason": None,
        "details": [],
        "checkpoint_time": verified["checkpoint_time"],
        "manifest": verified["manifest"],
        "manifest_path": verified["manifest_path"],
        "files_verified": verified["files_verified"],
        "timing": timing_snapshot,
    }
