"""Append-only KPI preferences and revision history for Design projects (spec 410)."""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from collections.abc import Sequence
from contextlib import contextmanager
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from app.core.database import open_sqlite_connection
from app.modules.ai.sensitivity import deterministic_floor_trigger
from app.modules.events.service import utc_now

MAX_OBJECTIVES = 8
MAX_HISTORY_LIMIT = 50
MAX_NOTE_LENGTH = 200
_SENSES = ("minimize", "maximize")
_PATH_RE = re.compile(
    r"(?i:file://)"
    r"|(?<![\w.])\.\.?[\\/]"
    r"|(?:^|[\s(\[{\"'=,:;<])(?:"
    r"[A-Za-z]:[\\/]"
    r"|\\\\[^\s\\]+\\"
    r"|~[\\/]"
    r"|/(?:home|Users|var|etc|tmp|opt|usr|mnt|root|srv|proc|sys|dev|run|bin|sbin|lib|boot|media|private|Volumes|Library)(?:/|$)"
    r")"
)


class DesignProjectNotFoundError(LookupError):
    """Raised when a Design project or preference revision does not exist."""


class InvalidKpiPreferencesError(ValueError):
    """Raised when a KPI preference set or note fails deterministic validation."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason


class KpiPreferenceStaleError(RuntimeError):
    """Raised when the stored revision moved between proposal/read and write."""

    def __init__(self, actual: str, expected: str) -> None:
        super().__init__(f"Current KPI preferences revision is {actual}, not {expected}.")
        self.actual = actual
        self.expected = expected


class KpiObjective(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kpi: str = Field(min_length=1, max_length=200)
    sense: str = Field(max_length=32)
    weight: float = Field(default=1.0, allow_inf_nan=False)


class KpiPreferenceRevision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    revision: int
    objectives: list[KpiObjective]
    digest: str
    origin: Literal["user", "chat"]
    note: str | None = None
    restored_from_revision: int | None = None
    action_id: str | None = None
    created_at: str
    change_summary: str = ""


class KpiPreferencesState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    current: KpiPreferenceRevision | None
    history: list[KpiPreferenceRevision]


class KpiPreferencesPutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    objectives: list[KpiObjective] = Field(max_length=200)
    note: str | None = Field(default=None, max_length=200)


class KpiPreferencesRestoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)


def _secret_like(*texts: str | None) -> bool:
    combined = "\n".join(text for text in texts if text)
    if not combined:
        return False
    trigger = deterministic_floor_trigger(combined)
    return bool(trigger and trigger[0] == "S4")


def _contains_path(text: str | None) -> bool:
    return bool(text and _PATH_RE.search(text))


def _sense_label(sense: str) -> str:
    return "minimise" if sense == "minimize" else "maximise"


def _fmt_weight(weight: float) -> str:
    return f"{float(weight):g}"


def canonical_json(objectives: Sequence[dict[str, Any]]) -> str:
    ordered = sorted(objectives, key=lambda item: str(item.get("kpi", "")))
    return json.dumps(ordered, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def objectives_digest(objectives: Sequence[dict[str, Any]]) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(objectives).encode("utf-8")).hexdigest()


def validate_objectives(objectives: Sequence[dict[str, Any] | BaseModel]) -> list[dict[str, Any]]:
    """Validate and canonicalize KPI objectives with the spec 398 rules."""
    if not objectives:
        raise InvalidKpiPreferencesError("no_objectives", "Choose at least one KPI to save.")
    if len(objectives) > MAX_OBJECTIVES:
        raise InvalidKpiPreferencesError("too_many_objectives", f"At most {MAX_OBJECTIVES} KPIs can be saved at once.")

    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in objectives:
        item = raw.model_dump() if isinstance(raw, BaseModel) else dict(raw)
        kpi = str(item.get("kpi") or "").strip()
        if not kpi:
            raise InvalidKpiPreferencesError("invalid_kpi", "KPI name cannot be empty.")
        if len(kpi) > 200:
            raise InvalidKpiPreferencesError("invalid_kpi", "KPI name must be 200 characters or fewer.")
        if _secret_like(kpi) or _contains_path(kpi):
            raise InvalidKpiPreferencesError("invalid_kpi", "KPI name cannot contain secrets or file paths.")
        sense = item.get("sense")
        if sense not in _SENSES:
            raise InvalidKpiPreferencesError("unknown_sense", f"Sense for {kpi} must be minimize or maximize.")
        weight = item.get("weight", 1.0)
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not math.isfinite(float(weight)) or float(weight) < 0:
            raise InvalidKpiPreferencesError("invalid_weight", f"Weight for {kpi} must be zero or positive.")
        if kpi in seen:
            raise InvalidKpiPreferencesError("duplicate_objective", f"KPI {kpi} is listed twice.")
        seen.add(kpi)
        normalized.append({"kpi": kpi, "sense": str(sense), "weight": float(weight)})

    if not any(item["weight"] > 0 for item in normalized):
        raise InvalidKpiPreferencesError("zero_weights", "At least one weight must be greater than zero.")
    normalized.sort(key=lambda item: item["kpi"])
    return normalized


def validate_note(note: str | None) -> str | None:
    if note is None:
        return None
    cleaned = note.strip()
    if not cleaned:
        return None
    if len(cleaned) > MAX_NOTE_LENGTH:
        raise InvalidKpiPreferencesError("note_too_long", f"Note must be {MAX_NOTE_LENGTH} characters or fewer.")
    if _secret_like(cleaned):
        raise InvalidKpiPreferencesError("secret_detected", "Note cannot contain secret-like content.")
    if _contains_path(cleaned):
        raise InvalidKpiPreferencesError("path_forbidden", "Note cannot contain local file paths.")
    return cleaned


def describe_change(
    previous: Sequence[dict[str, Any] | BaseModel] | None,
    current_objs: Sequence[dict[str, Any] | BaseModel],
    *,
    restored_from_revision: int | None = None,
) -> str:
    """Compute a deterministic one-line summary of changes between two KPI preference sets."""
    curr_list = [o.model_dump() if isinstance(o, BaseModel) else dict(o) for o in current_objs]
    if not curr_list:
        return "cleared"
    if previous is None:
        parts = [
            f"added {o['kpi']} ({_sense_label(o['sense'])}"
            + (f", weight {_fmt_weight(o['weight'])})" if float(o["weight"]) != 1.0 else ")")
            for o in curr_list
        ]
        return "; ".join(parts)

    prev_list = [o.model_dump() if isinstance(o, BaseModel) else dict(o) for o in previous]
    prev_map = {o["kpi"]: o for o in prev_list}
    curr_map = {o["kpi"]: o for o in curr_list}
    parts = []
    for o in curr_list:
        kpi = o["kpi"]
        if kpi not in prev_map:
            parts.append(
                f"added {kpi} ({_sense_label(o['sense'])}"
                + (f", weight {_fmt_weight(o['weight'])})" if float(o["weight"]) != 1.0 else ")")
            )
            continue
        prev = prev_map[kpi]
        if prev["sense"] != o["sense"]:
            parts.append(f"goal of {kpi} {_sense_label(prev['sense'])} → {_sense_label(o['sense'])}")
        if float(prev["weight"]) != float(o["weight"]):
            parts.append(f"weight of {kpi} {_fmt_weight(prev['weight'])} → {_fmt_weight(o['weight'])}")
    for prev in prev_list:
        if prev["kpi"] not in curr_map:
            parts.append(f"removed {prev['kpi']}")
    if not parts:
        if restored_from_revision is not None:
            return f"restored rev {restored_from_revision}"
        return "unchanged"
    return "; ".join(parts)


@contextmanager
def _connection_ctx(connection: sqlite3.Connection | None, *, read_only: bool = False):
    if connection is not None:
        yield connection
        return
    with open_sqlite_connection(read_only=read_only) as conn:
        yield conn


def resolve_design_project_id(connection: sqlite3.Connection, workspace_id: str) -> str:
    """Resolve a Design project id or a version's data workspace id to its Design project id."""
    row = connection.execute(
        "SELECT project_id FROM design_project_versions WHERE data_workspace_id = ? LIMIT 1",
        (workspace_id,),
    ).fetchone()
    if row is None:
        row = connection.execute(
            "SELECT project_id FROM design_project_versions WHERE project_id = ? LIMIT 1",
            (workspace_id,),
        ).fetchone()
    if row is None:
        raise DesignProjectNotFoundError("Design project not found.")
    project_id = str(row["project_id"])
    project = connection.execute(
        "SELECT id FROM workspaces WHERE id = ? AND status != 'design_version'",
        (project_id,),
    ).fetchone()
    if project is None:
        raise DesignProjectNotFoundError("Design project not found.")
    return project_id


def _row_to_revision(row: sqlite3.Row, prev_row: sqlite3.Row | None) -> KpiPreferenceRevision:
    objectives_raw = json.loads(row["objectives_json"])
    prev_raw = json.loads(prev_row["objectives_json"]) if prev_row is not None else None
    restored = int(row["restored_from_revision"]) if row["restored_from_revision"] is not None else None
    summary = describe_change(prev_raw, objectives_raw, restored_from_revision=restored)
    return KpiPreferenceRevision(
        project_id=str(row["project_id"]),
        revision=int(row["revision"]),
        objectives=[KpiObjective.model_validate(item) for item in objectives_raw],
        digest=str(row["digest"]),
        origin=row["origin"],
        note=row["note"],
        restored_from_revision=restored,
        action_id=row["action_id"],
        created_at=str(row["created_at"]),
        change_summary=summary,
    )


def current(project_id: str, *, connection: sqlite3.Connection | None = None) -> KpiPreferenceRevision | None:
    """Return the latest KPI preferences revision for a Design project, or None."""
    with _connection_ctx(connection, read_only=(connection is None)) as conn:
        resolved = resolve_design_project_id(conn, project_id)
        rows = conn.execute(
            "SELECT * FROM design_kpi_preferences WHERE project_id = ? ORDER BY revision DESC LIMIT 2",
            (resolved,),
        ).fetchall()
    if not rows or not json.loads(rows[0]["objectives_json"]):
        return None
    return _row_to_revision(rows[0], rows[1] if len(rows) > 1 else None)


def history(
    project_id: str,
    limit: int = MAX_HISTORY_LIMIT,
    *,
    connection: sqlite3.Connection | None = None,
) -> list[KpiPreferenceRevision]:
    """Return KPI preference revisions newest first (at most 50), each with a one-line change summary."""
    bounded = max(1, min(int(limit), MAX_HISTORY_LIMIT))
    with _connection_ctx(connection, read_only=(connection is None)) as conn:
        resolved = resolve_design_project_id(conn, project_id)
        rows = conn.execute(
            "SELECT * FROM design_kpi_preferences WHERE project_id = ? ORDER BY revision DESC LIMIT ?",
            (resolved, bounded + 1),
        ).fetchall()
    items: list[KpiPreferenceRevision] = []
    for index, row in enumerate(rows[:bounded]):
        prev_row = rows[index + 1] if index + 1 < len(rows) else None
        items.append(_row_to_revision(row, prev_row))
    return items


def save(
    project_id: str,
    objectives: Sequence[dict[str, Any] | BaseModel],
    origin: Literal["user", "chat"] = "user",
    note: str | None = None,
    action_id: str | None = None,
    *,
    expected_base_revision: str | None = None,
    connection: sqlite3.Connection | None = None,
) -> KpiPreferenceRevision:
    """Validate and append a new KPI preferences revision; identical to current returns current."""
    if origin not in {"user", "chat"}:
        raise InvalidKpiPreferencesError("invalid_origin", "Origin must be 'user' or 'chat'.")
    normalized = validate_objectives(objectives)
    validated_note = validate_note(note)
    encoded = canonical_json(normalized)
    digest = objectives_digest(normalized)

    owns_conn = connection is None
    with _connection_ctx(connection, read_only=False) as conn:
        if owns_conn:
            conn.execute("BEGIN IMMEDIATE")
        try:
            resolved = resolve_design_project_id(conn, project_id)
            rows = conn.execute(
                "SELECT * FROM design_kpi_preferences WHERE project_id = ? ORDER BY revision DESC LIMIT 2",
                (resolved,),
            ).fetchall()
            latest = rows[0] if rows else None
            latest_is_empty = latest is None or not json.loads(latest["objectives_json"])
            if expected_base_revision is not None:
                actual_base = "none" if latest is None or latest_is_empty else str(latest["revision"])
                if actual_base != expected_base_revision:
                    raise KpiPreferenceStaleError(actual_base, expected_base_revision)
            if latest is not None and not latest_is_empty and latest["digest"] == digest:
                if owns_conn:
                    conn.rollback()
                return _row_to_revision(latest, rows[1] if len(rows) > 1 else None)
            next_rev = int(latest["revision"]) + 1 if latest is not None else 1
            now = utc_now()
            conn.execute(
                """
                INSERT INTO design_kpi_preferences
                    (id, project_id, revision, objectives_json, digest, origin, note, restored_from_revision, action_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (str(uuid4()), resolved, next_rev, encoded, digest, origin, validated_note, action_id, now),
            )
            inserted = conn.execute(
                "SELECT * FROM design_kpi_preferences WHERE project_id = ? AND revision = ?",
                (resolved, next_rev),
            ).fetchone()
            if owns_conn:
                conn.commit()
            assert inserted is not None
            return _row_to_revision(inserted, latest)
        except Exception:
            if owns_conn:
                conn.rollback()
            raise


def restore(
    project_id: str,
    revision: int,
    origin: Literal["user", "chat"] = "user",
    note: str | None = None,
    action_id: str | None = None,
    *,
    expected_result_revision: int | None = None,
    connection: sqlite3.Connection | None = None,
) -> KpiPreferenceRevision:
    """Append a new revision equal to an earlier revision, recording restored_from_revision."""
    if origin not in {"user", "chat"}:
        raise InvalidKpiPreferencesError("invalid_origin", "Origin must be 'user' or 'chat'.")
    if revision < 1:
        raise DesignProjectNotFoundError(f"KPI preference revision {revision} not found.")
    validated_note = validate_note(note)

    owns_conn = connection is None
    with _connection_ctx(connection, read_only=False) as conn:
        if owns_conn:
            conn.execute("BEGIN IMMEDIATE")
        try:
            resolved = resolve_design_project_id(conn, project_id)
            target = conn.execute(
                "SELECT * FROM design_kpi_preferences WHERE project_id = ? AND revision = ?",
                (resolved, revision),
            ).fetchone()
            if target is None:
                raise DesignProjectNotFoundError(f"KPI preference revision {revision} not found.")
            if not json.loads(target["objectives_json"]):
                raise InvalidKpiPreferencesError("cleared_revision", "Cannot restore a cleared KPI preferences revision.")
            latest = conn.execute(
                "SELECT * FROM design_kpi_preferences WHERE project_id = ? ORDER BY revision DESC LIMIT 1",
                (resolved,),
            ).fetchone()
            assert latest is not None
            if expected_result_revision is not None and int(latest["revision"]) != expected_result_revision:
                raise KpiPreferenceStaleError(str(latest["revision"]), str(expected_result_revision))
            next_rev = int(latest["revision"]) + 1
            now = utc_now()
            conn.execute(
                """
                INSERT INTO design_kpi_preferences
                    (id, project_id, revision, objectives_json, digest, origin, note, restored_from_revision, action_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid4()),
                    resolved,
                    next_rev,
                    target["objectives_json"],
                    target["digest"],
                    origin,
                    validated_note,
                    revision,
                    action_id,
                    now,
                ),
            )
            inserted = conn.execute(
                "SELECT * FROM design_kpi_preferences WHERE project_id = ? AND revision = ?",
                (resolved, next_rev),
            ).fetchone()
            if owns_conn:
                conn.commit()
            assert inserted is not None
            return _row_to_revision(inserted, latest)
        except Exception:
            if owns_conn:
                conn.rollback()
            raise


def clear(
    project_id: str,
    expected_result_revision: int,
    origin: Literal["user", "chat"] = "chat",
    note: str | None = None,
    action_id: str | None = None,
    *,
    connection: sqlite3.Connection | None = None,
) -> KpiPreferenceRevision:
    """Append an empty KPI preferences revision to clear the active head."""
    if origin not in {"user", "chat"}:
        raise InvalidKpiPreferencesError("invalid_origin", "Origin must be 'user' or 'chat'.")
    validated_note = validate_note(note)
    encoded = canonical_json([])
    digest = objectives_digest([])

    owns_conn = connection is None
    with _connection_ctx(connection, read_only=False) as conn:
        if owns_conn:
            conn.execute("BEGIN IMMEDIATE")
        try:
            resolved = resolve_design_project_id(conn, project_id)
            latest = conn.execute(
                "SELECT * FROM design_kpi_preferences WHERE project_id = ? ORDER BY revision DESC LIMIT 1",
                (resolved,),
            ).fetchone()
            if latest is None or not json.loads(latest["objectives_json"]):
                raise KpiPreferenceStaleError("none", str(expected_result_revision))
            if int(latest["revision"]) != expected_result_revision:
                raise KpiPreferenceStaleError(str(latest["revision"]), str(expected_result_revision))
            next_rev = int(latest["revision"]) + 1
            now = utc_now()
            conn.execute(
                """
                INSERT INTO design_kpi_preferences
                    (id, project_id, revision, objectives_json, digest, origin, note, restored_from_revision, action_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (str(uuid4()), resolved, next_rev, encoded, digest, origin, validated_note, action_id, now),
            )
            inserted = conn.execute(
                "SELECT * FROM design_kpi_preferences WHERE project_id = ? AND revision = ?",
                (resolved, next_rev),
            ).fetchone()
            if owns_conn:
                conn.commit()
            assert inserted is not None
            return _row_to_revision(inserted, latest)
        except Exception:
            if owns_conn:
                conn.rollback()
            raise
