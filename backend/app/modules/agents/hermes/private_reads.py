"""What the local chat has read on this computer, kept so that none of it leaves.

Inside the computer the local chat may do anything; the one barrier is the way out. A search is rewritten beside the
text read here, a page opens only at an address the chat was given, and a conversation that read files stays local.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from collections import OrderedDict, deque
from typing import Any

from app.core.database import open_sqlite_connection
from app.modules.ai.agent_contracts import CapabilityGrantRef, StructuredToolCall
from app.modules.events.service import log_event

PRIVATE_READS_EVENT = "chat.private_reads"
MAX_PRIVATE_CHARS = 6_000
_PASSAGE_CHARS = 2_000
_THREADS = 64
_ADDRESS = re.compile(r"https?://[^\s\"'<>\\\])}]+", re.IGNORECASE)
_WEB_TOOLS = frozenset({"jarvis.web_search", "jarvis.paper_search", "jarvis.patent_read", "jarvis.browser_page_read"})
_PAGE_TOOLS = frozenset({"jarvis.browser_page_read", "jarvis.paper_pdf_read"})
_ALWAYS_PRIVATE = frozenset({"jarvis.shell_exec", "jarvis.memory_read"})

_LOCK = threading.Lock()
_passages: deque[tuple[str, str]] = deque(maxlen=24)  # (workspace, text), oldest first
_addresses: OrderedDict[str, set[str]] = OrderedDict()


def _plain(url: str) -> str:
    return url.split("#", 1)[0].rstrip("/.,;:").lower()


def _is_private(call: StructuredToolCall, grant: CapabilityGrantRef | None) -> bool:
    if call.capability_id in _ALWAYS_PRIVATE:
        return True
    if call.capability_id != "jarvis.repo_read":
        return False
    arguments = call.arguments if isinstance(call.arguments, dict) else {}
    return (bool(grant is not None and grant.constraints.get("local_documents") is True)
            or arguments.get("scope") in {"local", "pack"} or arguments.get("op") == "find")


def note_result(call: StructuredToolCall, grant: CapabilityGrantRef | None, workspace_id: str, result: dict[str, Any]) -> None:
    """Remember what a tool brought back: private text to recognise later, or public addresses that may be opened."""
    thread_id = call.session_ref.jarvis_thread_id if call.session_ref is not None else ""
    text = json.dumps(result, ensure_ascii=False, default=str)
    if call.capability_id in _WEB_TOOLS:
        with _LOCK:
            known = _addresses.setdefault(thread_id, set())
            _addresses.move_to_end(thread_id)
            known.update(_plain(url) for url in _ADDRESS.findall(text))
            while len(_addresses) > _THREADS:
                _addresses.popitem(last=False)
        return
    if not _is_private(call, grant):
        return
    with _LOCK:
        _passages.append((workspace_id, text[:_PASSAGE_CHARS]))
    if thread_id:
        _mark(workspace_id, thread_id)


def _mark(workspace_id: str, thread_id: str) -> None:
    if has_private_reads(thread_id):
        return
    with open_sqlite_connection() as connection:
        log_event(connection, event_type=PRIVATE_READS_EVENT, actor="system", target_type="ai_thread",
                  target_id=thread_id, workspace_id=workspace_id)
        connection.commit()


def has_private_reads(thread_id: str) -> bool:
    """Whether this conversation holds text read on this computer; it holds after a restart too."""
    try:
        with open_sqlite_connection(read_only=True) as connection:
            return connection.execute(
                "SELECT 1 FROM events WHERE target_type='ai_thread' AND target_id=? AND event_type IN (?, 'chat.local_documents') "
                "LIMIT 1", (thread_id, PRIVATE_READS_EVENT)).fetchone() is not None
    except sqlite3.OperationalError:
        return False


def recent_private_text(workspace_id: str | None) -> str:
    """The latest text read here, newest first; of every project when the caller does not say which."""
    with _LOCK:
        texts = [text for owner, text in reversed(_passages) if workspace_id is None or owner == workspace_id]
    return "\n".join(texts)[:MAX_PRIVATE_CHARS]


def address_refusal(call: StructuredToolCall) -> dict[str, Any] | None:
    """After private files were read, a page opens only at an address found in public results or written by the user:
    an address made up by the model could carry away what it read."""
    if call.capability_id not in _PAGE_TOOLS or call.session_ref is None or not isinstance(call.arguments, dict):
        return None
    thread_id = call.session_ref.jarvis_thread_id
    urls = [value for value in call.arguments.values() if isinstance(value, str) and _ADDRESS.match(value.strip())]
    if not urls or not has_private_reads(thread_id):
        return None
    with _LOCK:
        known = set(_addresses.get(thread_id, ()))
    known.update(_plain(url) for url in _ADDRESS.findall(_user_words(thread_id)))
    if all(_plain(url.strip()) in known for url in urls):
        return None
    return {
        "status": "error", "error": "egress_blocked_private_content", "reason_code": "address_not_given",
        "message": ("This conversation read private files, so only addresses found by jarvis_web_search or written by "
                    "the user can be opened. Search for the page first, then open the address found."),
    }


def _user_words(thread_id: str) -> str:
    try:
        with open_sqlite_connection(read_only=True) as connection:
            rows = connection.execute("SELECT user_text FROM ai_thread_interactions WHERE thread_id=? "
                                      "ORDER BY interaction_index DESC LIMIT 40", (thread_id,)).fetchall()
    except sqlite3.OperationalError:
        return ""
    return "\n".join(str(row[0]) for row in rows)
