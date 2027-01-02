"""Unified post-turn background capture: living memory, Development agenda/decisions, and literature/OCR.

Runs asynchronously after local Jarvis turns (never blocking the visible answer) using
the exact ``run_ai_task`` runner signature with ``reasoning_effort="none"`` and strict
JSON output schema.

Only what the user stated is saved, each item with the words that state it; the assistant's own findings are not.

Three safe, deduplicated background channels:
1. **Living memory**: durable factual updates into the 6 factual Markdown files under
   ``~/jarvis-memory/`` (NEVER touches ``STYLE_AND_COLLABORATION.md``), Git-committed + Undo.
2. **Development & Decisions**: dated meetings/deadlines -> ``add_reminder`` (calendar),
   concrete tasks -> ``add_roadmap_item``, settled project choices -> ``record_decision``,
   all deduplicated against existing workspace records and undoable via ``workspace_actions``.
3. **Literature & OCR**:
   - Local PDFs referenced in chat -> registered into workspace Literature + background
     Docling OCR/layout extraction (``structured_view(..., start=True)``) + pointer in
     ``LITERATURE_AND_PATENTS.md`` (100% local, zero egress).
   - Technical/scientific study topics -> sanitized via ``ip_boundary`` (only generic
     scientific phrasing, strictly S0/S1) -> queued via ``research_jobs.submit_job`` with
     deduplication and a completion pointer into ``LITERATURE_AND_PATENTS.md``.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from app.modules.agents.hermes.document_chat import is_pc_access_enabled, pc_document_roots
from app.modules.agents.hermes.ip_boundary import check_sensitivity_floor, sanitize_text
from app.modules.agents.hermes.local_documents import resolve_safe_local_path
from app.modules.agents.hermes.number_check import BEHIND_SESSION, when_free
from app.modules.memory.living_memory import (
    CANONICAL_FILES,
    STYLE_FILE,
    _has_s4_secret,
    _memory_snapshot_for_extractor,
    ensure_living_memory,
    is_living_memory_active,
)

logger = logging.getLogger(__name__)

# Every saved item carries the user's own words: a conclusion of the assistant, once saved, comes back as a fact.
_USER_WORDS: dict[str, Any] = {"type": "string", "minLength": 8, "maxLength": 300}

_CAPTURE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "memory_updates": {
            "type": "array",
            "maxItems": 2,
            "items": {
                "type": "object",
                "properties": {
                    "user_words": _USER_WORDS,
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
                "required": ["user_words", "file", "mode", "content", "reason"],
                "additionalProperties": False,
            },
        },
        "reminders": {
            "type": "array",
            "maxItems": 2,
            "items": {
                "type": "object",
                "properties": {
                    "user_words": _USER_WORDS,
                    "title": {"type": "string", "minLength": 1, "maxLength": 180},
                    "date": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"},
                    "time": {"type": "string", "maxLength": 8},
                    "description": {"type": "string", "maxLength": 500},
                },
                "required": ["user_words", "title", "date"],
                "additionalProperties": False,
            },
        },
        "roadmap_items": {
            "type": "array",
            "maxItems": 2,
            "items": {
                "type": "object",
                "properties": {
                    "user_words": _USER_WORDS,
                    "title": {"type": "string", "minLength": 1, "maxLength": 180},
                    "item_type": {
                        "type": "string",
                        "enum": [
                            "Task",
                            "Work package",
                            "Milestone",
                            "Investigation",
                            "Validation",
                            "Decision",
                            "Procurement",
                            "Manufacturing",
                            "Meeting/Review",
                        ],
                    },
                    "priority": {"type": "string", "enum": ["Critical", "High", "Normal", "Opportunity"]},
                    "description": {"type": "string", "maxLength": 500},
                    "must_finish_before": {"type": "string", "maxLength": 32},
                },
                "required": ["user_words", "title", "item_type"],
                "additionalProperties": False,
            },
        },
        "decisions": {
            "type": "array",
            "maxItems": 1,
            "items": {
                "type": "object",
                "properties": {
                    "user_words": _USER_WORDS,
                    "title": {"type": "string", "minLength": 1, "maxLength": 180},
                    "decision_text": {"type": "string", "minLength": 1, "maxLength": 800},
                    "rationale": {"type": "string", "maxLength": 500},
                },
                "required": ["user_words", "title", "decision_text"],
                "additionalProperties": False,
            },
        },
        "local_pdfs": {
            "type": "array",
            "maxItems": 1,
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "minLength": 1, "maxLength": 512},
                    "title": {"type": "string", "maxLength": 200},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        },
        "literature_studies": {
            "type": "array",
            "maxItems": 1,
            "items": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "minLength": 12, "maxLength": 260},
                },
                "required": ["topic"],
                "additionalProperties": False,
            },
        },
    },
    "required": [
        "memory_updates",
        "reminders",
        "roadmap_items",
        "decisions",
        "local_pdfs",
        "literature_studies",
    ],
    "additionalProperties": False,
}

_CAPTURE_SYSTEM_PROMPT = (
    "You keep the notes of a project. After one conversation turn, save only what the USER stated: facts they gave, "
    "corrections, choices they made, things they commit to doing. Most turns state nothing new: then every array is empty.\n"
    "- A question or a request to the assistant (search this, what is that, how is it going, do this) states nothing.\n"
    "- The assistant's reply is there only to understand the user's words. What it found, computed, concluded or proposed "
    "is not saved, even if it looks useful or true, unless the user accepts it in this message.\n"
    "- What a program is doing right now is not saved: it changes within the hour and can be read live.\n"
    "- `user_words` is copied exactly from the user message: the words that state the item. Without such words, no item.\n"
    "- Write every item in the language of the user.\n"
    "Rules:\n"
    "1. memory_updates: lasting facts, corrections, ideas or superseded items, into the 6 factual Markdown files. "
    "NEVER modify STYLE_AND_COLLABORATION.md. Skip facts already in the memory snapshot.\n"
    "2. reminders: whenever the user mentions a concrete upcoming meeting, call, or deadline with a date "
    "(e.g. '29 dicembre alle 15:00 chiamata con X'), extract ISO date YYYY-MM-DD and 24h HH:MM time if stated.\n"
    "3. roadmap_items: concrete next actions or experiments the user commits to doing.\n"
    "4. decisions: explicit project engineering or strategic choices settled by the user (not AI proposals).\n"
    "5. local_pdfs: exact path of a local .pdf file explicitly discussed/cited that should be ingested into Literature + OCR.\n"
    "6. literature_studies: ONLY when the user discusses a specific scientific/engineering literature topic, correlation, "
    "or phenomenon worth researching in academic papers. Phrase 'topic' in generic public scientific terms "
    "(NEVER include private project names, company/lawyer names, dimensions, or confidential details). Leave empty for "
    "administrative, legal, scheduling, or casual chats.\n"
    "7. NEVER store secrets, passwords, API keys, or tokens.\n"
)


def _stated_by_user(items: Any, user_text: str) -> list[dict[str, Any]]:
    """The items whose quoted words are in the user's message, in the same order (a skipped "well" does not matter)."""
    said = _norm_key(user_text).split()
    kept = []
    for item in items if isinstance(items, list) else []:
        words = _norm_key(str(item.get("user_words") or "")).split() if isinstance(item, dict) else []
        rest = iter(said)
        if len(words) >= 2 and all(word in rest for word in words):
            kept.append(item)
    return kept


def _norm_key(text: str) -> str:
    return " ".join(re.findall(r"[a-zA-ZÀ-ÿ0-9]+", (text or "").casefold()))


def _extract_response_text(outcome: Any) -> str:
    if outcome is None:
        return ""
    resp = getattr(outcome, "response", None)
    if resp is not None and isinstance(getattr(resp, "text", None), str):
        return str(resp.text)
    for attr in ("response_text", "content", "text"):
        val = getattr(outcome, attr, None)
        if isinstance(val, str) and val.strip():
            return val
    return ""


def _invoke_runner(
    runner: Callable[..., Any],
    *,
    prompt: str,
    route_class: str,
    workspace_id: str,
) -> str:
    try:
        outcome = runner(
            user_prompt=f"{_CAPTURE_SYSTEM_PROMPT}\n\n{prompt}",
            task_kind="general",
            route_class=route_class,
            workspace_id=workspace_id,
            metadata={"reasoning_effort": "none", "session": BEHIND_SESSION, "cache_prompt": False},
            structured_output_schema=_CAPTURE_SCHEMA,
        )
    except TypeError:
        # Fallback for simplified test doubles accepting prompt/system_prompt kwargs.
        outcome = runner(
            prompt=prompt,
            system_prompt=_CAPTURE_SYSTEM_PROMPT,
            route_class=route_class,
            workspace_id=workspace_id,
            structured_output_schema=_CAPTURE_SCHEMA,
        )
    return _extract_response_text(outcome)


def _apply_memory_updates(
    workspace_id: str,
    thread_id: str,
    interaction_id: str,
    items: list[dict[str, Any]],
) -> int:
    from app.modules.workspace_actions import service as wa_service
    from app.modules.workspace_actions.models import ActionOrigin, ActionRequest

    actions: list[dict[str, Any]] = []
    for item in items[:2]:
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
            "reason": str(item.get("reason") or "auto-captured from chat")[:140],
            "user_requested_style_change": False,
        }
        if item.get("section"):
            action_dict["section"] = str(item["section"])[:100]
        if item.get("old_text"):
            action_dict["old_text"] = str(item["old_text"])[:400]
        actions.append(action_dict)
    if not actions:
        return 0
    req = ActionRequest.model_validate({
        "surface": "memory",
        "base_revision": "current",
        "actions": actions,
        "rationale": "Aggiornamento automatico della memoria vivente da questa conversazione.",
    })
    out = wa_service.submit(
        workspace_id,
        req,
        ActionOrigin(
            kind="local",
            thread_id=thread_id,
            interaction_id=interaction_id,
            model="background-capture",
        ),
    )
    return len(actions) if out.state == "applied" else 0


def _apply_development_updates(
    workspace_id: str,
    thread_id: str,
    interaction_id: str,
    reminders: list[dict[str, Any]],
    roadmap_items: list[dict[str, Any]],
) -> int:
    from app.modules.development.service import list_calendar_allocations, list_roadmap_items
    from app.modules.workspace_actions import service as wa_service
    from app.modules.workspace_actions.models import ActionOrigin, ActionRequest

    existing_reminders: set[tuple[str, str]] = set()
    try:
        for row in list_calendar_allocations(workspace_id):
            date_part = str(row.get("start_instant") or row.get("start_at") or "")[:10]
            existing_reminders.add((date_part, _norm_key(str(row.get("title") or ""))))
    except Exception:
        pass
    existing_roadmap: set[str] = set()
    try:
        for row in list_roadmap_items(workspace_id):
            existing_roadmap.add(_norm_key(str(row.get("title") or "")))
    except Exception:
        pass

    actions: list[dict[str, Any]] = []
    tz = os.getenv("JARVISOS_OPERATOR_TIMEZONE", "Europe/Rome").strip() or "Europe/Rome"
    for item in reminders[:2]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:180]
        date_str = str(item.get("date") or "").strip()
        if not title or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_str):
            continue
        if _has_s4_secret(title, str(item.get("description") or "")):
            continue
        key = (date_str, _norm_key(title))
        if key in existing_reminders or any(d == date_str and _norm_key(title) in t for d, t in existing_reminders):
            continue
        existing_reminders.add(key)
        raw_time = str(item.get("time") or "").strip()
        clean_time = raw_time if re.fullmatch(r"\d{1,2}:\d{2}", raw_time) else None
        if clean_time and len(clean_time) == 4:
            clean_time = "0" + clean_time
        action: dict[str, Any] = {
            "op": "add_reminder",
            "title": title,
            "date": date_str,
            "timezone": tz,
        }
        if clean_time:
            action["time"] = clean_time
        if item.get("description"):
            action["description"] = str(item["description"]).strip()[:500]
        actions.append(action)

    type_map = {
        "task": "Task",
        "work package": "Work package",
        "milestone": "Milestone",
        "investigation": "Investigation",
        "experiment": "Investigation",
        "validation": "Validation",
        "decision": "Decision",
        "procurement": "Procurement",
        "manufacturing": "Manufacturing",
        "meeting": "Meeting/Review",
        "meeting/review": "Meeting/Review",
        "deadline": "Milestone",
    }
    priority_map = {
        "critical": "Critical",
        "high": "High",
        "normal": "Normal",
        "opportunity": "Opportunity",
        "low": "Opportunity",
    }
    for item in roadmap_items[:2]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:180]
        if not title or _norm_key(title) in existing_roadmap:
            continue
        if _has_s4_secret(title, str(item.get("description") or "")):
            continue
        existing_roadmap.add(_norm_key(title))
        item_type = type_map.get(str(item.get("item_type") or "Task").strip().lower(), "Task")
        priority = priority_map.get(str(item.get("priority") or "Normal").strip().lower(), "Normal")
        action = {
            "op": "add_roadmap_item",
            "title": title,
            "item_type": item_type,
            "priority": priority,
        }
        if item.get("description"):
            action["description"] = str(item["description"]).strip()[:500]
        due = str(item.get("must_finish_before") or "").strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", due):
            action["must_finish_before"] = due
        actions.append(action)

    if not actions:
        return 0
    req = ActionRequest.model_validate({
        "surface": "development",
        "base_revision": "current",
        "actions": actions,
        "rationale": "Appuntamenti e attività estratti automaticamente in background dalla chat.",
    })
    out = wa_service.submit(
        workspace_id,
        req,
        ActionOrigin(
            kind="local",
            thread_id=thread_id,
            interaction_id=interaction_id,
            model="background-capture",
        ),
    )
    return len(actions) if out.state == "applied" else 0


def _apply_decision_updates(
    workspace_id: str,
    thread_id: str,
    interaction_id: str,
    decisions: list[dict[str, Any]],
) -> int:
    from app.modules.modeling.service import list_decisions
    from app.modules.workspace_actions import service as wa_service
    from app.modules.workspace_actions.models import ActionOrigin, ActionRequest

    existing: set[str] = set()
    try:
        for dec in list_decisions(workspace_id):
            existing.add(_norm_key(dec.title))
    except Exception:
        pass

    actions: list[dict[str, Any]] = []
    for item in decisions[:1]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:180]
        text = str(item.get("decision_text") or "").strip()[:800]
        if not title or not text or _norm_key(title) in existing:
            continue
        if _has_s4_secret(title, text, str(item.get("rationale") or "")):
            continue
        action: dict[str, Any] = {
            "op": "record_decision",
            "title": title,
            "decision_text": text,
            "ledger_state": "working",
        }
        if item.get("rationale"):
            action["rationale"] = str(item["rationale"]).strip()[:500]
        actions.append(action)

    if not actions:
        return 0
    req = ActionRequest.model_validate({
        "surface": "decisions",
        "base_revision": "current",
        "actions": actions,
        "rationale": "Decisione estratta automaticamente in background dalla chat.",
    })
    out = wa_service.submit(
        workspace_id,
        req,
        ActionOrigin(
            kind="local",
            thread_id=thread_id,
            interaction_id=interaction_id,
            model="background-capture",
        ),
    )
    return len(actions) if out.state == "applied" else 0


def _ingest_local_pdfs_and_ocr(
    workspace_id: str,
    thread_id: str,
    interaction_id: str,
    local_pdfs: list[dict[str, Any]],
) -> int:
    """Register referenced local PDFs into Literature, trigger Docling OCR in background, and note in memory."""
    from app.modules.memory.literature_models import LiteratureSourceCreate
    from app.modules.memory.literature_service import (
        LiteratureError,
        create_literature_source,
        list_literature_sources,
        store_literature_file,
    )
    from app.modules.memory.structured_pdf import structured_view

    roots = pc_document_roots()
    if not roots:
        return 0
    existing_titles: set[str] = set()
    try:
        for src in list_literature_sources(workspace_id, limit=100).items:
            existing_titles.add(_norm_key(src.title))
    except Exception:
        pass

    ingested = 0
    for item in local_pdfs[:1]:
        if not isinstance(item, dict):
            continue
        raw_path = str(item.get("path") or "").strip()
        if not raw_path or not raw_path.lower().endswith(".pdf"):
            continue
        resolved = resolve_safe_local_path(raw_path, roots, allow_missing_leaf=False)
        if resolved is None:
            continue
        alias_path, target = resolved
        if not target.is_file() or target.stat().st_size > 20 * 1024 * 1024:
            continue
        title = str(item.get("title") or target.stem).strip()[:180]
        if _norm_key(title) in existing_titles:
            continue
        try:
            raw_bytes = target.read_bytes()
            digest = hashlib.sha256(raw_bytes).hexdigest()[:16]
            stored = store_literature_file(workspace_id, target.name, raw_bytes)
            source = create_literature_source(
                workspace_id,
                LiteratureSourceCreate(
                    title=title,
                    source_kind="paper",
                    state="raw",
                    artifact_id=str(stored["artifact_id"]),
                    citation=f"Local PDF: {alias_path}",
                    request_key=f"bg-pdf-{digest}",
                ),
            )
            # Trigger Docling layout/table/OCR extraction asynchronously on its background pool.
            structured_view(workspace_id, source.id, start=True)
            _apply_memory_updates(
                workspace_id,
                thread_id,
                interaction_id,
                [{
                    "file": "LITERATURE_AND_PATENTS.md",
                    "mode": "append_bullet",
                    "section": "Key Correlations and Prior Art",
                    "content": f"PDF registrato in Letteratura ({source.id[:8]}, OCR/Docling avviato): `{alias_path}` — {title}",
                    "reason": "auto-ingested local PDF",
                }],
            )
            ingested += 1
        except (LiteratureError, OSError, ValueError) as exc:
            logger.debug("Background local PDF ingest skipped for %s: %s", alias_path, exc)
    return ingested


def _launch_sanitized_literature_studies(
    workspace_id: str,
    thread_id: str,
    interaction_id: str,
    route_class: str,
    studies: list[dict[str, Any]],
) -> int:
    """Queue at most 1 sanitized scientific background research job per turn (never sends private/IP terms)."""
    from app.modules.memory import research_jobs

    existing_topics: set[str] = set()
    try:
        for job in research_jobs.list_jobs(workspace_id, limit=30).items:
            existing_topics.add(_norm_key(job.question))
    except Exception:
        pass

    launched = 0
    for item in studies[:1]:
        if not isinstance(item, dict):
            continue
        raw_topic = " ".join(str(item.get("topic") or "").split()).strip()
        if len(raw_topic) < 12 or _has_s4_secret(raw_topic):
            continue
        sanitized = sanitize_text(raw_topic).strip()
        if len(sanitized) < 12 or "[redacted" in sanitized.lower():
            continue
        if check_sensitivity_floor(sanitized) not in {None, "S0", "S1"}:
            continue
        if _norm_key(sanitized) in existing_topics:
            continue
        try:
            detail = research_jobs.submit_job(
                workspace_id,
                sanitized,
                thread_id=thread_id,
                include_public_search=True,
                route_class=route_class,
                dispatch=True,
            )
            _apply_memory_updates(
                workspace_id,
                thread_id,
                interaction_id,
                [{
                    "file": "LITERATURE_AND_PATENTS.md",
                    "mode": "append_bullet",
                    "section": "Key Correlations and Prior Art",
                    "content": f"Studio letteratura avviato in background ({detail.job_id}): {sanitized}",
                    "reason": "auto-queued literature study",
                }],
            )
            launched += 1
        except Exception as exc:
            logger.debug("Background literature study skipped: %s", type(exc).__name__)
    return launched


def run_background_capture_now(
    *,
    interaction_id: str,
    workspace_id: str,
    thread_id: str,
    route_class: str,
    user_text: str,
    assistant_text: str,
    runner: Callable[..., Any],
    allow_external_research: bool = True,
) -> dict[str, int]:
    """Execute one bounded post-turn capture pass synchronously (called by background thread or tests)."""
    root = ensure_living_memory()
    snapshot = _memory_snapshot_for_extractor(root)
    now = datetime.now(UTC)
    today = now.strftime("%Y-%m-%d (%A)")
    cleaned_user = " ".join((user_text or "").split())
    prompt = (
        f"Today: {today}\n\n"
        f"Current living memory snapshot:\n{snapshot}\n\n"
        f"User message:\n{cleaned_user[:2200]}\n\n"
        f"Assistant reply:\n{(assistant_text or '')[:1800]}"
    )
    raw = _invoke_runner(runner, prompt=prompt, route_class=route_class, workspace_id=workspace_id)
    if not raw or not raw.strip():
        return {"memory": 0, "development": 0, "decisions": 0, "local_pdfs": 0, "studies": 0}
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        return {"memory": 0, "development": 0, "decisions": 0, "local_pdfs": 0, "studies": 0}

    stated = {name: _stated_by_user(parsed.get(name), cleaned_user)
              for name in ("memory_updates", "reminders", "roadmap_items", "decisions")}
    mem_n = _apply_memory_updates(
        workspace_id,
        thread_id,
        interaction_id,
        stated["memory_updates"],
    )
    dev_n = _apply_development_updates(
        workspace_id,
        thread_id,
        interaction_id,
        stated["reminders"],
        stated["roadmap_items"],
    )
    dec_n = _apply_decision_updates(workspace_id, thread_id, interaction_id, stated["decisions"])
    pdf_n = _ingest_local_pdfs_and_ocr(workspace_id, thread_id, interaction_id, parsed.get("local_pdfs") or [])
    study_n = (
        _launch_sanitized_literature_studies(
            workspace_id,
            thread_id,
            interaction_id,
            route_class,
            parsed.get("literature_studies") or [],
        )
        if allow_external_research
        else 0
    )
    return {
        "memory": mem_n,
        "development": dev_n,
        "decisions": dec_n,
        "local_pdfs": pdf_n,
        "studies": study_n,
    }


def schedule_background_capture(
    *,
    interaction_id: str,
    workspace_id: str,
    thread_id: str,
    route_class: str | None,
    user_text: str,
    assistant_text: str,
    runner: Callable[..., Any] | None,
    allow_external_research: bool = True,
) -> bool:
    """Schedule non-blocking post-turn capture (memory + agenda/development + literature/OCR)."""
    if not (is_living_memory_active() or is_pc_access_enabled()) or runner is None:
        return False
    if not route_class or not route_class.startswith("local:"):
        return False
    cleaned_user = " ".join((user_text or "").split())
    if len(cleaned_user) < 25 or _has_s4_secret(cleaned_user):
        return False

    def _run() -> None:
        try:
            run_background_capture_now(
                interaction_id=interaction_id,
                workspace_id=workspace_id,
                thread_id=thread_id,
                route_class=route_class,
                user_text=user_text,
                assistant_text=assistant_text,
                runner=when_free(runner),
                allow_external_research=allow_external_research,
            )
        except Exception as exc:
            logger.warning("Background capture failed for %s: %s: %s", interaction_id, type(exc).__name__, exc)

    threading.Thread(target=_run, daemon=True, name=f"bg-capture-{interaction_id[:8]}").start()
    return True
