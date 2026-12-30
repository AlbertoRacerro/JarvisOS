"""What the local chat has read on this computer, kept so that none of it leaves.

Inside the computer the local chat may do anything; the one barrier is the way out. A search is rewritten beside the
text read here, an address the chat was not given is checked too, and a conversation that read files stays local.
"""
from __future__ import annotations

import json
import re
import shlex
import sqlite3
import threading
from collections import OrderedDict, deque
from typing import Any

from app.core.database import open_sqlite_connection
from app.modules.ai.agent_contracts import CapabilityGrantRef, StructuredToolCall
from app.modules.events.service import log_event

PRIVATE_READS_EVENT = "chat.private_reads"
MAX_PRIVATE_CHARS = 6_000
_READ_CHARS = 60_000
_PASSAGE_CHARS = 400
_THREADS = 64
_ADDRESS = re.compile(r"https?://[^\s\"'<>\\\]}]+", re.IGNORECASE)
_WRITTEN_ADDRESS = re.compile(r"(?:https?://)?(?:[\w-]+\.)+[a-z]{2,}(?::\d+)?(?:/[^\s\"'<>\\\]}]*)?", re.IGNORECASE)
_ECHOES = frozenset({"query", "searched_as", "removed", "message", "reason"})  # the model's own words, not a finding
_WEB_TOOLS = frozenset({"jarvis.web_search", "jarvis.paper_search", "jarvis.patent_read", "jarvis.browser_page_read"})
_PAGE_TOOLS = frozenset({"jarvis.browser_page_read", "jarvis.paper_pdf_read"})

_LOCK = threading.Lock()
_passages: deque[tuple[str, str]] = deque(maxlen=24)  # (workspace, text), oldest first
_addresses: OrderedDict[str, set[str]] = OrderedDict()


# One article has several addresses, and a search may give only its number. Nothing else may stand in such an address.
_ARTICLE = re.compile(r"(?:(?:www\.)?ncbi\.nlm\.nih\.gov/pmc/articles|pmc\.ncbi\.nlm\.nih\.gov/articles|europepmc\.org/(?:articles?|article/pmc)"
                      r"|(?:www\.)?ebi\.ac\.uk/europepmc/webservices/rest)/pmc(\d{4,9})(?:/fulltextxml)?")
_DOI = re.compile(r"\b10\.\d{4,9}/[^\s\"'<>\\\]}]+", re.IGNORECASE)
_ARTICLE_NUMBER = re.compile(r"\bpmc\d{4,9}\b", re.IGNORECASE)


def _plain(url: str) -> str:
    url = re.sub(r"^https?://", "", url.strip().lower()).split("#", 1)[0]
    while url and (url[-1] in "/.,;:*" or url[-1] == ")" and url.count(")") > url.count("(")):
        url = url[:-1]
    if article := _ARTICLE.fullmatch(url):
        return f"pmc{article[1]}"
    return re.sub(r"^(?:dx\.|www\.)?doi\.org/", "doi.org/", url)


def article_number(url: str) -> str | None:
    """The number of the open article at this address of PubMed Central or Europe PMC."""
    plain = _plain(url)
    return plain[3:] if _ARTICLE_NUMBER.fullmatch(plain) else None


def _found_addresses(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set().union(*(_found_addresses(item) for name, item in value.items() if name not in _ECHOES))
    if isinstance(value, list):
        return set().union(*map(_found_addresses, value))
    if not isinstance(value, str):
        return set()
    return ({_plain(url) for url in _ADDRESS.findall(value)} | {_plain(f"doi.org/{doi}") for doi in _DOI.findall(value)}
            | {number.lower() for number in _ARTICLE_NUMBER.findall(value)})


def _is_private(call: StructuredToolCall, grant: CapabilityGrantRef | None, result: dict[str, Any]) -> bool:
    if call.capability_id == "jarvis.shell_exec":
        return bool(result.get("executed") and (result.get("stdout") or result.get("stderr")))
    if call.capability_id == "jarvis.file_edit":
        return bool(result.get("changes"))
    if call.capability_id == "jarvis.memory_read":
        return result.get("matches") != []  # a search that found nothing read nothing
    if call.capability_id != "jarvis.repo_read":
        return False
    arguments = call.arguments if isinstance(call.arguments, dict) else {}
    return (bool(grant is not None and grant.constraints.get("local_documents") is True)
            or arguments.get("scope") in {"local", "pack"} or arguments.get("op") == "find")


def note_result(call: StructuredToolCall, grant: CapabilityGrantRef | None, workspace_id: str, result: dict[str, Any]) -> None:
    """Remember what a tool brought back: private text to recognise later, or public addresses that may be opened."""
    thread_id = call.session_ref.jarvis_thread_id if call.session_ref is not None else ""
    if call.capability_id in _WEB_TOOLS:
        with _LOCK:
            known = _addresses.setdefault(thread_id, set())
            _addresses.move_to_end(thread_id)
            known.update(_found_addresses(result))
            while len(_addresses) > _THREADS:
                _addresses.popitem(last=False)
        return
    if not _is_private(call, grant, result):
        return
    text = json.dumps(result, ensure_ascii=False, default=str)
    with _LOCK:
        _passages.append((workspace_id, text[:_READ_CHARS]))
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


def _marked_conversations(workspace_id: str | None) -> list[str]:
    """What was said in the conversations that read files: it holds after a restart, when the passages are gone."""
    try:
        with open_sqlite_connection(read_only=True) as connection:
            rows = connection.execute(
                "SELECT i.user_text, i.assistant_text FROM ai_thread_interactions i JOIN ai_threads t ON t.id = i.thread_id "
                "WHERE (? IS NULL OR t.workspace_id = ?) AND i.thread_id IN (SELECT target_id FROM events WHERE "
                "target_type='ai_thread' AND event_type IN (?, 'chat.local_documents')) ORDER BY i.created_at DESC LIMIT 12",
                (workspace_id, workspace_id, PRIVATE_READS_EVENT)).fetchall()
    except sqlite3.OperationalError:
        return []
    return [f"{row[0] or ''}\n{row[1] or ''}"[:_READ_CHARS] for row in rows]


def recent_private_text(workspace_id: str | None, query: str = "") -> str:
    """The passages read here that speak of the same things as the query, then the newest ones; of every project when
    the caller does not say which."""
    with _LOCK:
        texts = [text for owner, text in reversed(_passages) if workspace_id is None or owner == workspace_id]
    texts += _marked_conversations(workspace_id)
    pieces = [text[start:start + _PASSAGE_CHARS + 80] for text in texts for start in range(0, len(text), _PASSAGE_CHARS)]
    words = {word for word in re.findall(r"\w{3,}", query.lower())}
    ranked = sorted(pieces, key=lambda piece: -len(words & set(re.findall(r"\w{3,}", piece.lower()))))
    return "\n".join(ranked)[:MAX_PRIVATE_CHARS]


def address_refusal(call: StructuredToolCall) -> dict[str, Any] | None:
    """After private files were read, an address the model wrote from memory could carry away what it read. A plain one
    opens; one that says something is judged by the same local check as a command that uses the internet."""
    if call.capability_id not in _PAGE_TOOLS or call.session_ref is None or not isinstance(call.arguments, dict):
        return None
    thread_id = call.session_ref.jarvis_thread_id
    urls = [value for value in call.arguments.values() if isinstance(value, str) and _ADDRESS.match(value.strip())]
    if not urls or not has_private_reads(thread_id):
        return None
    with _LOCK:
        known = set(_addresses.get(thread_id, ()))
    known.update(_plain(url) for url in _WRITTEN_ADDRESS.findall(_user_words(thread_id)))
    from app.modules.workspace_actions.internet_run import what_must_not_leave

    told = next((said for url in urls if _plain(url.strip()) not in known
                 and (said := what_must_not_leave(
                     f"curl {shlex.quote(url.strip())}", call.session_ref.workspace_id, "address", "open"))), None)
    if told is None:
        return None
    return {
        "status": "error", "error": "egress_blocked_private_content", "reason_code": "address_not_given",
        "message": told,
    }


def _user_words(thread_id: str) -> str:
    try:
        with open_sqlite_connection(read_only=True) as connection:
            rows = connection.execute("SELECT user_text FROM ai_thread_interactions WHERE thread_id=? "
                                      "ORDER BY interaction_index DESC LIMIT 40", (thread_id,)).fetchall()
    except sqlite3.OperationalError:
        return ""
    return "\n".join(str(row[0]) for row in rows)
