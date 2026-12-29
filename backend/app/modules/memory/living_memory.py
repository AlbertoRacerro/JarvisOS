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
import logging
import os
import re
import subprocess
import threading
from collections.abc import Callable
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


def _around(text: str, tokens: list[str], size: int) -> str:
    """The part of a text where most of the words looked for stand together, not always its beginning."""
    flat = " ".join(text.split())
    if len(flat) <= size:
        return flat
    lowered = flat.casefold()
    found = [match.start() for token in tokens for match in re.finditer(re.escape(token), lowered)]
    if not found:
        return f"{flat[:size]}…"
    starts = [max(0, min(at - size // 4, len(flat) - size)) for at in sorted(found)]
    start = max(starts, key=lambda at: sum(token in lowered[at:at + size] for token in tokens))
    return f"{'…' if start else ''}{flat[start:start + size]}{'…' if start + size < len(flat) else ''}"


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
            "user_excerpt": _around(user_text, tokens, 260),
            "assistant_excerpt": _around(assistant_text, tokens, 900),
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
            if not content.strip():
                raise ValueError("content must be non-empty for replace")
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
    """Backward-compatible wrapper delegating to the unified post-turn background capture pipeline."""
    from app.modules.memory.background_capture import schedule_background_capture

    schedule_background_capture(
        interaction_id=interaction_id,
        workspace_id=workspace_id,
        thread_id=thread_id,
        route_class=route_class,
        user_text=user_text,
        assistant_text=assistant_text,
        runner=runner,
    )
