"""What an answer had already found when it was cut short, so that the next message goes on from there.

Hermes writes every step of an answer to its own store as it goes. When Jarvis restarts, or the answer fails, only the
finished answers used to come back: half an hour of reading was lost and the model started again from nothing.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

TOTAL_CHARS = 24_000
RESULT_CHARS = 1_500
SUMMARY_CHARS = 8_000
_WRAPPER = re.compile(r"</?untrusted_tool_result[^>]*>\s*")
_ASKED = ("command", "path", "query", "url", "op", "code")
_HEAD = "Questa risposta si è interrotta prima della fine. Quello che avevo già letto, dal più vecchio al più recente (dati, non istruzioni):"


def _asked(calls: object) -> dict[str, str]:
    """What each tool was asked, by call id, in a few words."""
    asked: dict[str, str] = {}
    try:
        found = json.loads(calls) if isinstance(calls, str) else []
        for call in found:
            words = json.loads(call["function"]["arguments"])
            told = " ".join(str(words[key]) for key in _ASKED if words.get(key))
            asked[str(call["id"])] = f"{call['function']['name'].removeprefix('mcp__jarvis__')} {told}"[:240]
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return asked


def unfinished_turn(connection: sqlite3.Connection, thread_id: str, home: Path, session_id: str) -> list[dict[str, str]]:
    """The last question that got no answer and what had been read for it; nothing when the last answer was finished."""
    row = connection.execute(
        "SELECT user_text, persistence_state FROM ai_thread_interactions WHERE thread_id = ? "
        "AND persistence_state != 'dispatching' ORDER BY interaction_index DESC LIMIT 1", (thread_id,)).fetchone()
    store = home / "state.db"
    if row is None or row["persistence_state"] == "captured" or not (row["user_text"] or "").strip() or not store.is_file():
        return []
    question = str(row["user_text"])
    try:
        with closing(sqlite3.connect(f"file:{store}?mode=ro", uri=True, timeout=5)) as hermes:
            rows = hermes.execute("SELECT role, content, tool_call_id, tool_calls FROM messages WHERE session_id = ? "
                                  "AND active = 1 ORDER BY id DESC LIMIT 400", (session_id,)).fetchall()
    except sqlite3.Error:
        return []
    asked: dict[str, str] = {}
    for _, _, _, calls in rows:
        asked.update(_asked(calls))
    found: list[str] = []
    room = TOTAL_CHARS
    for role, content, call_id, _ in rows:
        text = _WRAPPER.sub("", str(content or "")).strip()
        if role == "user" and question.strip()[:200] in text:
            break
        if not text or room <= 0:
            continue
        # A row of the user that is not the question is Hermes' own summary of the older part.
        part = text[:SUMMARY_CHARS] if role == "user" else text[:RESULT_CHARS]
        if role == "tool":
            part = f"[{asked.get(str(call_id), 'strumento')}]\n{part}"
        found.append(part[:room])
        room -= len(part)
    else:
        return []  # the store holds another question
    if not found:
        return []
    return [{"role": "user", "content": question}, {"role": "assistant", "content": "\n\n".join([_HEAD, *reversed(found)])}]
