"""Git-versioned living Markdown memory for local JarvisOS conversations.

Maintains seven structured Markdown files under ``~/jarvis-memory/`` (overridable
via ``JARVISOS_MEMORY_DIR``):
- Two startup-injected files: ``ACTIVE_FOCUS.md`` and ``STYLE_AND_COLLABORATION.md``
  (the latter is editable ONLY on explicit user instruction).
- Five on-demand deep-tech knowledge files indexed in a compact 1-line map.

Every mutation is screened for S4 secrets, committed to local Git for full history,
and undoable via ``workspace_actions`` (``surface="memory"``).
"""
from __future__ import annotations

import difflib
import json
import logging
import os
import re
import subprocess
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.database import open_sqlite_connection
from app.modules.ai.sensitivity import deterministic_floor_trigger

logger = logging.getLogger(__name__)

LIVING_MEMORY_SOURCE = "jarvis:living-memory"
STYLE_FILE = "STYLE_AND_COLLABORATION.md"
ACTIVE_FOCUS_FILE = "ACTIVE_FOCUS.md"

CANONICAL_FILES: dict[str, str] = {
    ACTIVE_FOCUS_FILE: "Current active priorities, projects, near-term deadlines, and immediate next steps.",
    STYLE_FILE: "How Jarvis should communicate, reason, challenge, and collaborate (user-instructed edits only).",
    "ENGINEERING_AND_SIMULATIONS.md": "CFD/FEM/process/bio simulation campaigns, CAD/design iterations, what worked/failed and why, key paths.",
    "LITERATURE_AND_PATENTS.md": "Key scientific papers, quantitative correlations, prior art/patent notes, and source file pointers.",
    "IDEAS_AND_TRADEOFFS.md": "Live concepts, cross-domain inspirations, discarded alternatives with reasons and reopen conditions.",
    "OPERATIONS_IP_AND_PEOPLE.md": "Stakeholders, collaborators, advisors, milestones, administrative/IP status, and document pointers.",
    "LESSONS_AND_SIM.md": "Reusable causal lessons, solver/modeling pitfalls, and validated workflows that survive model switches.",
}

_DEFAULT_TEMPLATES: dict[str, str] = {
    ACTIVE_FOCUS_FILE: (
        "# Active Focus\n\n"
        "## Current Priorities\n"
        "- (Add active project goals and immediate next steps here.)\n\n"
        "## Open Deadlines\n"
        "- (Track near-term milestones and dates here.)\n"
    ),
    STYLE_FILE: (
        "# Style and Collaboration\n\n"
        "## Collaboration Posture\n"
        "- Act as a candid, technically rigorous engineering colleague: bring speed, field knowledge, and blind spots.\n"
        "- Never be sycophantic; state concrete objections early and distinguish laws of nature from habits.\n"
        "- Default to concise, direct answers on factual/operational/document questions; go in full depth "
        "(mechanisms, pros, cons, trade-offs, governing numbers) on exploration, brainstorming, and engineering design.\n"
        "- Keep sanity checks and intermediate accounting internal unless explicitly asked for an audit.\n"
        "- Ask before launching heavy computations when framing or assumptions still need alignment.\n"
    ),
    "ENGINEERING_AND_SIMULATIONS.md": (
        "# Engineering and Simulations\n\n"
        "## Active Campaigns\n"
        "- (Track CFD, FEM, process, and CAD runs, governing numbers, what worked/failed, and file paths.)\n"
    ),
    "LITERATURE_AND_PATENTS.md": (
        "# Literature and Patents\n\n"
        "## Key Correlations and Prior Art\n"
        "- (Track authoritative papers, equations, patent findings, and local PDF/note paths.)\n"
    ),
    "IDEAS_AND_TRADEOFFS.md": (
        "# Ideas and Trade-offs\n\n"
        "## Live Concepts\n"
        "- (Track promising mechanisms, cross-domain sparks, and cheapest discriminating tests.)\n\n"
        "## Discarded With Reopen Conditions\n"
        "- (Record why an idea was shelved and what change would make it worth revisiting.)\n"
    ),
    "OPERATIONS_IP_AND_PEOPLE.md": (
        "# Operations, IP, and People\n\n"
        "## Key Contacts and Milestones\n"
        "- (Track collaborators, advisors, suppliers, milestones, and pointers to authoritative documents.)\n"
    ),
    "LESSONS_AND_SIM.md": (
        "# Lessons and Workflows (SIM)\n\n"
        "## Verified Lessons\n"
        "- (Record causal lessons learned from experiments, simulations, and tool runs.)\n"
    ),
}

_MEMORY_LOCK = threading.Lock()
_MAX_FILE_CHARS = 40_000
_MAX_ACTIVE_FOCUS_CHARS = 12_000
_MAX_BRIEF_CHARS = 3_600

_EXTRACT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "updates": {
            "type": "array",
            "maxItems": 2,
            "items": {
                "type": "object",
                "properties": {
                    "file": {
                        "type": "string",
                        "enum": [name for name in CANONICAL_FILES if name != STYLE_FILE],
                    },
                    "mode": {"type": "string", "enum": ["append_bullet", "replace"]},
                    "section": {"type": "string", "maxLength": 100},
                    "old_text": {"type": "string", "maxLength": 400},
                    "content": {"type": "string", "maxLength": 500},
                    "reason": {"type": "string", "maxLength": 140},
                },
                "required": ["file", "mode", "content", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["updates"],
    "additionalProperties": False,
}

_EXTRACT_PROMPT = (
    "You maintain a concise, factual engineering memory across 6 Markdown files. "
    "Given the user message and assistant reply from one turn, decide whether the USER revealed a NEW durable fact, "
    "settled decision, simulation result, idea/trade-off, stakeholder/milestone update, or superseded an old fact. "
    "Rules:\n"
    "- Return {\"updates\": []} for ordinary Q&A, greetings, clarifications, or facts already present in the snapshot.\n"
    "- NEVER store secrets, passwords, API keys, or temporary chat chatter.\n"
    "- NEVER edit STYLE_AND_COLLABORATION.md.\n"
    "- Keep each entry to 1 crisp factual sentence with date/path if stated by the user.\n"
    "- Use mode='replace' with exact old_text only when superseding an outdated bullet shown in the snapshot.\n"
)


def memory_dir() -> Path:
    override = os.getenv("JARVISOS_MEMORY_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / "jarvis-memory"


def is_living_memory_active() -> bool:
    """True when living memory is explicitly configured or PC coworking mode is enabled."""
    if os.getenv("JARVISOS_MEMORY_DIR", "").strip():
        return True
    from app.modules.agents.hermes.document_chat import is_pc_access_enabled

    return is_pc_access_enabled()


def _has_s4_secret(*texts: str | None) -> bool:
    joined = "\n".join(text for text in texts if text)
    if not joined:
        return False
    trigger = deterministic_floor_trigger(joined)
    return bool(trigger and trigger[0] == "S4")


def _run_git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        timeout=8,
        check=False,
    )


def _ensure_git_repo(root: Path) -> None:
    if not (root / ".git").exists():
        _run_git(root, "init")
    _run_git(root, "config", "user.name", "JarvisOS")
    _run_git(root, "config", "user.email", "jarvis@local")


def _git_commit(root: Path, filename: str | None, message: str) -> str | None:
    try:
        if filename:
            _run_git(root, "add", "--", filename)
        else:
            _run_git(root, "add", "-A")
        status = _run_git(root, "status", "--porcelain")
        if not status.stdout.strip():
            head = _run_git(root, "rev-parse", "--short", "HEAD")
            return head.stdout.strip() or None
        clean_msg = " ".join(message.split())[:140] or "memory update"
        _run_git(root, "commit", "-m", clean_msg)
        head = _run_git(root, "rev-parse", "--short", "HEAD")
        return head.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def ensure_living_memory(root: Path | None = None) -> Path:
    """Initialize the local Git memory directory and any missing canonical Markdown files."""
    target = (root or memory_dir()).expanduser()
    with _MEMORY_LOCK:
        target.mkdir(parents=True, exist_ok=True)
        _ensure_git_repo(target)
        created = False
        for name, template in _DEFAULT_TEMPLATES.items():
            path = target / name
            if not path.exists():
                path.write_text(template, encoding="utf-8")
                created = True
        head = _run_git(target, "rev-parse", "--verify", "HEAD")
        if created or head.returncode != 0:
            _git_commit(target, None, "memory: initialize canonical living memory files")
    return target


def _safe_file_path(filename: str, root: Path | None = None) -> tuple[str, Path]:
    name = (filename or "").strip()
    if name not in CANONICAL_FILES:
        raise ValueError(f"Unknown living memory file: {name!r}. Allowed: {', '.join(CANONICAL_FILES)}")
    base = ensure_living_memory(root)
    return name, base / name


def list_memory_files(root: Path | None = None) -> list[dict[str, Any]]:
    base = ensure_living_memory(root)
    items: list[dict[str, Any]] = []
    for name, description in CANONICAL_FILES.items():
        path = base / name
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        items.append({
            "file": name,
            "description": description,
            "lines": len(text.splitlines()),
            "chars": len(text),
            "startup_injected": name in {ACTIVE_FOCUS_FILE, STYLE_FILE},
            "explicit_user_request_only": name == STYLE_FILE,
        })
    return items


def read_memory_file(filename: str, root: Path | None = None) -> dict[str, Any]:
    name, path = _safe_file_path(filename, root)
    content = path.read_text(encoding="utf-8")
    return {
        "file": name,
        "description": CANONICAL_FILES[name],
        "content": content,
        "lines": len(content.splitlines()),
        "explicit_user_request_only": name == STYLE_FILE,
    }


def search_memory(query: str, root: Path | None = None, *, limit: int = 20) -> list[dict[str, Any]]:
    base = ensure_living_memory(root)
    tokens = [tok.casefold() for tok in re.findall(r"[a-zA-ZÀ-ÿ0-9_.-]{2,}", query or "")]
    if not tokens:
        return []
    hits: list[dict[str, Any]] = []
    for name in CANONICAL_FILES:
        path = base / name
        if not path.exists():
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            lowered = line.casefold()
            if all(tok in lowered for tok in tokens) or (len(tokens) > 2 and sum(tok in lowered for tok in tokens) >= max(2, len(tokens) - 1)):
                hits.append({"file": name, "line": lineno, "snippet": line.strip()[:260]})
                if len(hits) >= max(1, min(40, limit)):
                    return hits
    return hits


def search_past_chats(
    query: str,
    *,
    workspace_id: str | None = None,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Search earlier JarvisOS chat turns stored in SQLite (local routes only)."""
    tokens = [tok.casefold() for tok in re.findall(r"[a-zA-ZÀ-ÿ0-9_.-]{2,}", query or "")][:6]
    if not tokens:
        return []
    capped = max(1, min(25, limit))
    like_clauses = " AND ".join(
        ["(LOWER(i.user_text) LIKE ? OR LOWER(COALESCE(i.assistant_text, '')) LIKE ?)"] * len(tokens)
    )
    params: list[Any] = []
    for tok in tokens:
        pattern = f"%{tok}%"
        params.extend([pattern, pattern])
    where = f"i.persistence_state = 'captured' AND {like_clauses}"
    if workspace_id:
        where += " AND t.workspace_id = ?"
        params.append(workspace_id)
    params.append(capped)
    try:
        with open_sqlite_connection(read_only=True) as db:
            rows = db.execute(
                f"""
                SELECT t.id AS thread_id, t.title AS thread_title, t.workspace_id,
                       i.id AS interaction_id, i.created_at, i.user_text, i.assistant_text
                FROM ai_thread_interactions i
                JOIN ai_threads t ON t.id = i.thread_id
                WHERE {where}
                ORDER BY i.created_at DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
    except Exception:
        return []
    results: list[dict[str, Any]] = []
    for row in rows:
        user_text = str(row["user_text"] or "")
        assistant_text = str(row["assistant_text"] or "")
        if _has_s4_secret(user_text, assistant_text):
            continue
        results.append({
            "thread_id": str(row["thread_id"]),
            "thread_title": str(row["thread_title"] or "(untitled)"),
            "created_at": str(row["created_at"] or ""),
            "user_excerpt": " ".join(user_text.split())[:260],
            "assistant_excerpt": " ".join(assistant_text.split())[:420],
        })
    return results


def living_memory_brief(root: Path | None = None) -> list[dict[str, str]]:
    """Build the compact startup memory block injected into local chat turns."""
    if root is None and not is_living_memory_active():
        return []
    base = ensure_living_memory(root)
    active = (base / ACTIVE_FOCUS_FILE).read_text(encoding="utf-8").strip()
    active_lines = active.splitlines()[:120]
    active_text = "\n".join(active_lines)[:1500]
    style_text = (base / STYLE_FILE).read_text(encoding="utf-8").strip()[:1200]
    index_lines = [
        f"- {name}: {desc}"
        for name, desc in CANONICAL_FILES.items()
        if name not in {ACTIVE_FOCUS_FILE, STYLE_FILE}
    ]
    body = (
        "Living Git-versioned local memory (authoritative continuity across chats).\n\n"
        f"[ACTIVE_FOCUS.md]\n{active_text}\n\n"
        f"[STYLE_AND_COLLABORATION.md]\n{style_text}\n\n"
        "On-demand memory files (read with jarvis_memory_read, update with jarvis_memory_act):\n"
        + "\n".join(index_lines)
        + "\nAlso available via jarvis_memory_read(op='search_chats'): search past conversations.\n"
        "Rule: update factual files autonomously when the user gives durable new facts or supersedes old ones; "
        "NEVER modify STYLE_AND_COLLABORATION.md unless the user explicitly asks to change your style."
    )[:_MAX_BRIEF_CHARS]
    return [{"source": LIVING_MEMORY_SOURCE, "content": body}]


def _apply_section_replace(text: str, section: str, new_body: str) -> str:
    heading_re = re.compile(rf"(?im)^##\s+{re.escape(section.strip())}\s*$")
    match = heading_re.search(text)
    cleaned_body = new_body.strip()
    if not match:
        sep = "\n\n" if text.rstrip() else ""
        return f"{text.rstrip()}{sep}## {section.strip()}\n{cleaned_body}\n"
    start = match.end()
    next_heading = re.search(r"(?m)^##\s+", text[start:])
    end = start + next_heading.start() if next_heading else len(text)
    prefix = text[:start].rstrip()
    suffix = text[end:].lstrip("\n")
    joined = f"{prefix}\n{cleaned_body}\n"
    if suffix:
        joined += f"\n{suffix}"
    return joined


def _append_bullet(text: str, content: str, section: str | None) -> str:
    line = content.strip()
    if not line.startswith("- "):
        line = f"- {line}"
    if section and section.strip():
        heading_re = re.compile(rf"(?im)^##\s+{re.escape(section.strip())}\s*$")
        match = heading_re.search(text)
        if match:
            start = match.end()
            next_heading = re.search(r"(?m)^##\s+", text[start:])
            end = start + next_heading.start() if next_heading else len(text)
            block = text[start:end].rstrip()
            if line in block:
                return text
            suffix = text[end:]
            insertion = f"{block}\n{line}\n"
            return text[:start] + insertion + (f"\n{suffix.lstrip()}" if suffix.strip() else "")
        sep = "\n\n" if text.rstrip() else ""
        return f"{text.rstrip()}{sep}## {section.strip()}\n{line}\n"
    if line in text:
        return text
    return f"{text.rstrip()}\n{line}\n"


def apply_memory_update(
    *,
    filename: str,
    mode: str,
    content: str = "",
    old_text: str | None = None,
    section: str | None = None,
    reason: str = "",
    user_requested_style_change: bool = False,
    root: Path | None = None,
) -> dict[str, Any]:
    """Apply a guarded, Git-committed mutation to one of the 7 living memory files."""
    name, path = _safe_file_path(filename, root)
    if name == STYLE_FILE and not user_requested_style_change:
        raise PermissionError(
            "STYLE_AND_COLLABORATION.md può essere modificato solo su richiesta esplicita dell'utente."
        )
    if _has_s4_secret(content, old_text, reason):
        raise ValueError("Rilevato contenuto sensibile o segreto (S4): scrittura in memoria bloccata.")

    with _MEMORY_LOCK:
        before = path.read_text(encoding="utf-8")
        if mode == "append_bullet":
            if not content.strip():
                raise ValueError("content is required for append_bullet")
            after = _append_bullet(before, content, section)
        elif mode == "replace":
            if not old_text or not old_text.strip():
                raise ValueError("old_text is required for replace")
            count = before.count(old_text)
            if count == 0:
                raise ValueError("old_text was not found in the target memory file")
            if count > 1:
                raise ValueError("old_text matched multiple places; provide more surrounding context")
            after = before.replace(old_text, content, 1)
            after = re.sub(r"\n{3,}", "\n\n", after).rstrip() + "\n"
        elif mode == "overwrite_section":
            if not section or not section.strip():
                raise ValueError("section is required for overwrite_section")
            after = _apply_section_replace(before, section, content)
        elif mode == "set_content":
            if not content.strip():
                raise ValueError("content is required for set_content")
            after = content.rstrip() + "\n"
        else:
            raise ValueError(f"Unsupported memory update mode: {mode!r}")

        max_chars = _MAX_ACTIVE_FOCUS_CHARS if name == ACTIVE_FOCUS_FILE else _MAX_FILE_CHARS
        if len(after) > max_chars:
            raise ValueError(f"{name} exceeds the {max_chars}-character cap; consolidate before adding more.")

        changed = after != before
        diff_lines = list(
            difflib.unified_diff(
                before.splitlines(),
                after.splitlines(),
                fromfile=f"a/{name}",
                tofile=f"b/{name}",
                lineterm="",
                n=2,
            )
        )
        diff_text = "\n".join(diff_lines[:80])
        commit_sha: str | None = None
        if changed:
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(after, encoding="utf-8")
            os.replace(tmp, path)
            commit_sha = _git_commit(path.parent, name, f"memory({name}): {reason or mode}")
        return {
            "file": name,
            "changed": changed,
            "before_text": before,
            "after_text": after,
            "commit_sha": commit_sha,
            "diff": diff_text,
        }


def restore_memory_snapshot(
    *,
    filename: str,
    before_text: str,
    reason: str = "undo memory update",
    root: Path | None = None,
) -> dict[str, Any]:
    """Restore an earlier snapshot of a living memory file and commit the undo to Git."""
    name, path = _safe_file_path(filename, root)
    with _MEMORY_LOCK:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(before_text, encoding="utf-8")
        os.replace(tmp, path)
        commit_sha = _git_commit(path.parent, name, f"memory-undo({name}): {reason}")
    return {"file": name, "commit_sha": commit_sha, "restored": True}


def _memory_snapshot_for_extractor(root: Path) -> str:
    parts: list[str] = []
    for name in CANONICAL_FILES:
        if name == STYLE_FILE:
            continue
        path = root / name
        if not path.exists():
            continue
        snippet = path.read_text(encoding="utf-8").strip()[:900]
        parts.append(f"=== {name} ===\n{snippet}")
    return "\n\n".join(parts)[:5500]


def schedule_memory_update(
    *,
    interaction_id: str,
    workspace_id: str,
    thread_id: str,
    route_class: str | None,
    user_text: str,
    assistant_text: str,
    runner: Callable[..., Any] | None,
) -> None:
    """Asynchronously extract durable new facts into the 6 factual living-memory files (never STYLE)."""
    if not is_living_memory_active() or runner is None:
        return
    if not route_class or not route_class.startswith("local:"):
        return
    cleaned_user = " ".join((user_text or "").split())
    if len(cleaned_user) < 30 or _has_s4_secret(cleaned_user):
        return

    def _run() -> None:
        try:
            root = ensure_living_memory()
            snapshot = _memory_snapshot_for_extractor(root)
            today = datetime.now(UTC).strftime("%Y-%m-%d")
            prompt = (
                f"Today: {today}\n\n"
                f"Current memory excerpts:\n{snapshot}\n\n"
                f"User message:\n{cleaned_user[:1800]}\n\n"
                f"Assistant reply:\n{(assistant_text or '')[:1800]}"
            )
            outcome = runner(
                task_kind="memory_extract",
                prompt=prompt,
                system_prompt=_EXTRACT_PROMPT,
                route_class=route_class,
                workspace_id=workspace_id,
                reasoning_effort="none",
                max_tokens=360,
                temperature=0.0,
                response_format={"type": "json_schema", "json_schema": {"name": "memory_extract", "strict": True, "schema": _EXTRACT_SCHEMA}},
            )
            raw = getattr(outcome, "response_text", None) or getattr(outcome, "content", None) or ""
            if not isinstance(raw, str) or not raw.strip():
                return
            parsed = json.loads(raw)
            updates = parsed.get("updates") if isinstance(parsed, dict) else None
            if not isinstance(updates, list) or not updates:
                return
            actions: list[dict[str, Any]] = []
            for item in updates[:2]:
                if not isinstance(item, dict):
                    continue
                target_file = str(item.get("file") or "").strip()
                if target_file == STYLE_FILE or target_file not in CANONICAL_FILES:
                    continue
                mode = str(item.get("mode") or "append_bullet")
                content = str(item.get("content") or "").strip()
                if not content or _has_s4_secret(content):
                    continue
                action_dict: dict[str, Any] = {
                    "op": "memory_update",
                    "file": target_file,
                    "mode": mode if mode in {"append_bullet", "replace"} else "append_bullet",
                    "content": content,
                    "reason": str(item.get("reason") or "auto-extracted from chat")[:140],
                    "user_requested_style_change": False,
                }
                if item.get("section"):
                    action_dict["section"] = str(item["section"])[:100]
                if item.get("old_text"):
                    action_dict["old_text"] = str(item["old_text"])[:400]
                actions.append(action_dict)
            if not actions:
                return
            from app.modules.workspace_actions import service as wa_service
            from app.modules.workspace_actions.models import ActionOrigin, ActionRequest

            req = ActionRequest.model_validate({
                "surface": "memory",
                "base_revision": "current",
                "actions": actions,
                "rationale": "Aggiornamento automatico della memoria da questa conversazione.",
            })
            wa_service.submit(
                workspace_id,
                req,
                ActionOrigin(
                    kind="local",
                    thread_id=thread_id,
                    interaction_id=interaction_id,
                    model="memory-extractor",
                ),
            )
        except Exception as exc:
            logger.debug("Background living-memory extractor skipped for %s: %s", interaction_id, type(exc).__name__)

    threading.Thread(target=_run, daemon=True, name=f"living-memory-{interaction_id[:8]}").start()
