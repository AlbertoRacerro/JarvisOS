"""Bounded control-area register for reviewed agent-evaluation failures."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
import unicodedata
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

REGISTER_NAME = "bench-failure-register.json"
REGISTER_SCHEMA = "bench-failure-register-v1"
MAX_REGISTER_BYTES = 2_097_152
MAX_REGISTER_ROWS = 2_000
REGISTER_VIEW_ROWS = 100
MAX_EXAMPLE_CHARS = 240
FAILURE_CLASSES = frozenset(
    {
        "wrong_or_missing_tool",
        "wrong_arguments",
        "numbers_not_from_tool",
        "invented_data",
        "no_final_answer",
        "too_slow",
    }
)
_STATUSES = frozenset({"open", "fixed_verified", "wont_fix"})
# Reviewed rows may name classes the provisional classifier does not produce.
_CLASS_NAME = re.compile(r"[a-z][a-z0-9_]{0,79}")
# runner.check_outcome's note for a check that needs a backend thread the run did not have.
_UNEVALUABLE_CHECK = ": requires --data-root and a backend thread"
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_POSIX_PATH = re.compile(r"(?<![A-Za-z0-9])/(?:[^/\s]+/)*[^/\s]*")
_WINDOWS_PATH = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/](?:[^\\/\s]+[\\/])*[^\\/\s]*")


class RegisterDataError(ValueError):
    """The register is malformed or cannot safely be updated."""


def default_control_root() -> Path:
    return Path(
        os.environ.get(
            "RELAY_CONTINUITY_DIR",
            str(Path.home() / "jarvis-control" / "work" / "continuity"),
        )
    ).expanduser()


def _safe_register_path(root: Path) -> Path:
    resolved_root = root.resolve()
    path = root / REGISTER_NAME
    try:
        resolved_path = path.resolve(strict=False)
    except OSError as exc:
        raise RegisterDataError("register_path_unreadable") from exc
    if path.is_symlink() and not resolved_path.is_relative_to(resolved_root):
        raise RegisterDataError("register_symlink_outside_control_root")
    if not resolved_path.is_relative_to(resolved_root):
        raise RegisterDataError("register_path_outside_control_root")
    return resolved_path


def _read_document(root: Path) -> dict[str, Any] | None:
    path = _safe_register_path(root)
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_REGISTER_BYTES + 1)
    except FileNotFoundError:
        return None
    if len(raw) > MAX_REGISTER_BYTES:
        raise RegisterDataError("register_oversized")
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RegisterDataError("register_invalid_json") from exc
    _validate_document(document)
    return document


def _text(value: object, field: str, limit: int, *, empty: bool = False) -> str:
    if not isinstance(value, str) or len(value) > limit or (not empty and not value.strip()):
        raise RegisterDataError(f"register_invalid_{field}")
    return value


def _row_field(row: Mapping[str, Any], *names: str) -> object:
    for name in names:
        if name in row:
            return row[name]
    return None


def _validate_row(row: object) -> None:
    if not isinstance(row, dict):
        raise RegisterDataError("register_invalid_row")
    _text(row.get("id"), "row_id", 128)
    failure_class = _row_field(row, "failure_class", "class")
    if not isinstance(failure_class, str) or not _CLASS_NAME.fullmatch(failure_class):
        raise RegisterDataError("register_invalid_failure_class")
    _text(_row_field(row, "task_id", "task"), "task", 160)
    _text(row.get("arm"), "arm", 160)
    _text(row.get("example"), "example", MAX_EXAMPLE_CHARS, empty=True)
    _text(row.get("probable_cause"), "probable_cause", 1_000, empty=True)
    _text(row.get("proposed_fix"), "proposed_fix", 1_000, empty=True)
    _text(_row_field(row, "verification_case", "verification_variant"), "verification_case", 1_000, empty=True)
    status = row.get("status")
    if not isinstance(status, str) or status not in _STATUSES:
        raise RegisterDataError("register_invalid_status")
    if status == "wont_fix":
        _text(_row_field(row, "wont_fix_reason", "reason"), "wont_fix_reason", 1_000)
    if "review_state" in row:
        _text(row["review_state"], "review_state", 80)
    source = row.get("source")
    if not isinstance(source, (str, dict)):
        raise RegisterDataError("register_invalid_source")


def _validate_document(document: object) -> dict[str, Any]:
    if not isinstance(document, dict) or document.get("schema") != REGISTER_SCHEMA:
        raise RegisterDataError("register_invalid_schema")
    rows = document.get("entries")
    if not isinstance(rows, list) or len(rows) > MAX_REGISTER_ROWS:
        raise RegisterDataError("register_invalid_rows")
    ids: set[str] = set()
    for row in rows:
        _validate_row(row)
        row_id = row["id"]
        if row_id in ids:
            raise RegisterDataError("register_duplicate_id")
        ids.add(row_id)
    return document


def _clean_example(answer: object) -> str:
    if not isinstance(answer, str):
        return "(no final answer)"
    cleaned = "".join(
        " " if unicodedata.category(char) in {"Cc", "Cf", "Cs"} else char
        for char in answer
    )
    cleaned = _CONTROL_CHARS.sub(" ", cleaned)
    cleaned = _POSIX_PATH.sub("[path]", cleaned)
    cleaned = _WINDOWS_PATH.sub("[path]", cleaned)
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return "(no final answer)"
    if len(cleaned) > MAX_EXAMPLE_CHARS:
        cleaned = cleaned[: MAX_EXAMPLE_CHARS - 3].rstrip() + "..."
    return cleaned


def _only_unevaluable_checks_failed(rep: Mapping[str, Any]) -> bool:
    """A run without a backend (a reference arm) cannot evaluate tool checks; that alone is not a failure."""
    notes = [str(note) for note in rep.get("check_notes") or [] if note]
    total, passed = rep.get("checks_total"), rep.get("checks_passed")
    return (bool(notes) and all(note.endswith(_UNEVALUABLE_CHECK) for note in notes)
            and isinstance(total, int) and isinstance(passed, int) and passed + len(notes) == total)


def _failure_id(label: str, tasks_sha256: str, task_id: str, repetition: int) -> str:
    identity = json.dumps(
        [label, tasks_sha256, task_id, repetition],
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("ascii")
    return "bfr-" + hashlib.sha256(identity).hexdigest()


def _atomic_write(path: Path, document: dict[str, Any]) -> None:
    encoded = json.dumps(document, ensure_ascii=False, indent=2).encode("utf-8")
    if len(encoded) > MAX_REGISTER_BYTES:
        raise RegisterDataError("register_oversized")
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def _new_row(
    *,
    task_id: str,
    arm: str,
    repetition: int,
    label: str,
    tasks_sha256: str,
    rep: dict[str, Any],
    failure_class: str,
) -> dict[str, Any]:
    return {
        "id": _failure_id(label, tasks_sha256, task_id, repetition),
        "failure_class": failure_class,
        "task_id": task_id,
        "arm": arm,
        "example": _clean_example(rep.get("answer")),
        "probable_cause": "Provisional class only; tool-trace evidence is unavailable and imported task context may be incomplete.",
        "proposed_fix": "Pending coordinator review.",
        "verification_case": "Pending coordinator review.",
        "status": "open",
        "source": {
            "run_label": label,
            "tasks_sha256": tasks_sha256,
            "task_id": task_id,
            "repetition": repetition,
        },
        "review_state": "pending_review",
    }


def _lock_file(root: Path) -> int:
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    return os.open(root / ".bench-failure-register.lock", flags, 0o600)


def ingest_failed_repetitions(
    results: dict[str, Any],
    *,
    control_root: Path | None = None,
    tasks_by_id: Mapping[str, dict[str, Any]] | None = None,
    classifier: Callable[..., str | None] | None = None,
) -> int:
    """Append absent failed repetitions, preserving every existing coordinator field."""
    label = _text(results.get("label"), "run_label", 160)
    tasks_sha256 = _text(results.get("tasks_sha256"), "tasks_sha256", 64)
    if not re.fullmatch(r"[0-9a-f]{64}", tasks_sha256):
        raise RegisterDataError("register_invalid_tasks_sha256")
    tasks = results.get("tasks")
    if not isinstance(tasks, dict):
        raise RegisterDataError("results_invalid_tasks")
    if classifier is None:
        from scripts.benchmarks.agent_eval.new_functions_report import classify_repetition_failure

        classifier = classify_repetition_failure

    root = control_root or default_control_root()
    root.mkdir(parents=True, exist_ok=True)
    lock_fd = _lock_file(root)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        path = _safe_register_path(root)
        document = _read_document(root)
        if document is None:
            document = {"schema": REGISTER_SCHEMA, "entries": []}
        rows = document["entries"]
        known_ids = {row["id"] for row in rows}
        additions: list[dict[str, Any]] = []
        for task_id, task_result in tasks.items():
            if not isinstance(task_id, str) or not isinstance(task_result, dict):
                raise RegisterDataError("results_invalid_task")
            repetitions = task_result.get("repetitions")
            if not isinstance(repetitions, list):
                raise RegisterDataError("results_invalid_repetitions")
            task = tasks_by_id.get(task_id) if tasks_by_id is not None else None
            for rep in repetitions:
                if not isinstance(rep, dict) or isinstance(rep.get("rep"), bool) or not isinstance(rep.get("rep"), int):
                    raise RegisterDataError("results_invalid_repetition")
                if rep["rep"] < 0:
                    raise RegisterDataError("results_invalid_repetition")
                failure_class = classifier(rep, task=task)
                if failure_class is None or _only_unevaluable_checks_failed(rep):
                    continue
                if not isinstance(failure_class, str) or failure_class not in FAILURE_CLASSES:
                    raise RegisterDataError("classifier_returned_unknown_failure_class")
                row = _new_row(
                    task_id=task_id,
                    arm=_text(results.get("arm", label), "arm", 160),
                    repetition=rep["rep"],
                    label=label,
                    tasks_sha256=tasks_sha256,
                    rep=rep,
                    failure_class=failure_class,
                )
                if row["id"] not in known_ids:
                    additions.append(row)
                    known_ids.add(row["id"])
        if additions:
            if len(rows) + len(additions) > MAX_REGISTER_ROWS:
                raise RegisterDataError("register_row_limit_exceeded")
            rows.extend(additions)
            _atomic_write(path, document)
        return len(additions)
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def read_register_projection(control_root: Path) -> dict[str, Any]:
    """Read only allow-listed, bounded text for the Runtime screen."""
    try:
        document = _read_document(control_root)
    except OSError:
        return {"status": "unavailable", "total": 0, "entries": []}
    except RegisterDataError:
        return {"status": "invalid", "total": 0, "entries": []}
    if document is None:
        return {"status": "absent", "total": 0, "entries": []}

    def display(value: object, limit: int) -> str:
        if not isinstance(value, str):
            return ""
        clean = _POSIX_PATH.sub("[path]", value)
        clean = _WINDOWS_PATH.sub("[path]", clean)
        clean = _CONTROL_CHARS.sub(" ", clean)
        clean = " ".join(clean.split())
        from app.modules.coding.relay_monitor import observe

        return observe()._redact(clean, limit)

    rows = document["entries"]
    entries = []
    for row in rows[-REGISTER_VIEW_ROWS:]:
        entries.append(
            {
                "failure_class": display(_row_field(row, "failure_class", "class"), 80),
                "task": display(_row_field(row, "task_id", "task"), 160),
                "arm": display(row.get("arm"), 120),
                "example": display(row.get("example"), MAX_EXAMPLE_CHARS),
                "proposed_fix": display(row.get("proposed_fix"), 1_000),
                "verification_case": display(
                    _row_field(row, "verification_case", "verification_variant"), 1_000
                ),
                "status": row["status"],
                # Rows seeded before automatic ingestion were reviewed when they were written.
                "review_state": display(row.get("review_state", "reviewed"), 80),
            }
        )
    return {"status": "available", "total": len(rows), "entries": entries}
