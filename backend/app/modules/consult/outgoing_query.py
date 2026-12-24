"""Before a search leaves for a public engine: the local model makes it generic, then fixed rules check the numbers.

A search is made safer instead of refused, so the work goes on. The one refusal of its own is when the local model,
which alone can tell whether a sentence gives the project away, does not answer.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.core import packs, paths
from app.core.database import open_sqlite_connection
from app.modules.ai.execution import run_ai_task
from app.modules.ai.project_sheet import project_sheet

logger = logging.getLogger(__name__)

NOT_CHECKED = "outgoing_check_unavailable"
NOT_CHECKED_MESSAGE = (
    "The local model that checks what leaves this computer did not answer, so nothing was searched. "
    "Try once more; if it happens again, go on without the web and say so."
)
_LOCAL_ROUTE = "local:llamacpp"
_EARLIER = 15
_SEARCH_FIELDS = frozenset({"q", "query", "search", "s", "k", "keyword", "keywords", "text", "term", "searchterm"})
_INSTRUCTIONS = (
    "A private engineering project needs a web search. The query goes to outside companies, which keep it. Say which pieces "
    "of the query must be cut or widened so that it stays useful for the search and tells nothing about the project.\n"
    "- An ordinary query needs no change: a product, a material, a species, a published method, a standard, a patent, brand or "
    "model number, the climate of a town. Neither does one idea with its field, species or material (\"magnetic brush for "
    "cleaning pipes\"), even if the project uses it too: thousands of people search for that. Most queries are like "
    "this: then `changes` is empty.\n"
    "- One idea per query. Two or more solutions that together describe this project's design (its layout, how its parts are "
    "arranged, joined or driven, what it combines) never travel together: keep the one the search needs and cut the others.\n"
    "- Numbers of the design become a class or a wide range, as in a catalogue: 4.2 L/min becomes 1-10 L/min, 127 mm becomes "
    "100-150 mm. One standard commercial size may stay when the search is for that very item. Cut a second dimension, a "
    "number of parts, a result obtained.\n"
    "- Cut every name of the project, of its people, of where it is tested, or that it gave to its own parts, and who asks or why (\"for our prototype\").\n"
    "- Look at the queries already sent: cut the piece that would complete the picture.\n"
    "`cut`: the exact words of the query to take away. `put`: what goes in their place, usually empty; a wider range, or a "
    "more general word. Never add anything the query does not say."
)
_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"changes": {"type": "array", "maxItems": 8, "items": {
        "type": "object", "properties": {"cut": {"type": "string"}, "put": {"type": "string"}},
        "required": ["cut", "put"], "additionalProperties": False}}},
    "required": ["changes"], "additionalProperties": False,
}
_WORD = re.compile(r"[^\W\d_]{3,}")
_N = r"\d+(?:[.,]\d+)?"
_SIZE = re.compile(
    rf"(?<![\w.,])(?:{_N}\s*(?:-|–|x|×|\*|by|per|to|a)\s*)*{_N}\s*(?:mm|cm|dm|µm|um|km|m|in|inch(?:es)?|ft|metri|metres?|meters?)"
    r"(?:\^?[23]|[²³])?(?![\w/·*²³^])", re.I)
_MEASURE = re.compile(  # quantities of a design; not volts or gigabytes, and "505L" is a model, "505 L" a volume
    r"(?<![\w.,-])(\d+(?:[.,]\d+)?)(?=\s*(?:°\s?[CF]|(?:[mµ]?m|cm|km|m[lL]|cl|dl|l|k?Pa|m?bar|k?W|k?Wh|k?N|N\s?m|k?g|rpm|K|h|min|s)"
    r"(?:[23²³])?(?:/\w{1,4})?(?![\w])|L/\w)|\s+L\b)")
_UNIT = re.compile(r"[^\d\s.,x×*-]+[²³]?$")
_STEEL = re.compile(r"\s*L\b(?!/)")


@dataclass(frozen=True)
class OutgoingQuery:
    """`text` is None when it could not be checked, and then nothing may leave."""

    text: str | None
    removed: str = ""


def _round(number: str) -> str:
    """Two figures at most: 127.4 says which design it is, 130 only which class."""
    digits = number.replace(",", ".")
    if len(digits.replace(".", "").strip("0")) <= 2:
        return number
    return f"{float(f'{float(digits):.1e}'):g}"


def loosen_numbers(query: str) -> str:
    """At most one size, and no measure finer than two figures. Steel grades and model numbers are not measures."""
    seen = False

    def one_size(match: re.Match[str]) -> str:
        nonlocal seen
        if seen:
            return ""
        seen = True
        text = match.group(0)
        if re.search(r"[x×*]|\bby\b|\bper\b", text):  # 100 x 5 x 2000 mm: the first is the one that finds the item
            number, unit = re.match(_N, text), _UNIT.search(text)
            text = f"{number.group(0)} {unit.group(0)}" if number and unit else ""
        return text

    def rounded(match: re.Match[str]) -> str:
        if match.group(1) in ("304", "316", "310", "317") and _STEEL.match(match.string, match.end()):
            return match.group(0)
        return _round(match.group(1))

    return " ".join(_MEASURE.sub(rounded, _SIZE.sub(one_size, query)).split())


def _apply(query: str, changes: list[dict[str, str]], private: str) -> tuple[str, list[str]]:
    """Cut and widen. A new word that stands in the private sheet is dropped: the check must not tell what it protects."""
    known = {word.lower() for word in _WORD.findall(query)}
    secret = {word.lower() for word in _WORD.findall(private)} - known
    done: list[str] = []
    for change in changes:
        cut, put = " ".join(change["cut"].split()), " ".join(change["put"].split())
        found = re.search(rf"(?<!\w){re.escape(cut)}(?!\w)", query, re.I) if cut else None
        if found is None or cut.lower() in put.lower():  # nothing taken away
            continue
        put = " ".join(word for word in put.split() if not any(part.lower() in secret for part in _WORD.findall(word)))
        query = f"{query[:found.start()]}{put}{query[found.end():]}"
        done.append(f"{cut} → {put}" if put else cut)
    return " ".join(query.split()), done


def _already_sent(connection: sqlite3.Connection) -> list[str]:
    try:
        rows = connection.execute(
            "SELECT query_text FROM zone_c_query_history WHERE decision = 'allowed' AND kind IN ('web_search', 'paper_search') "
            "AND created_at >= strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '-1 day') ORDER BY created_at DESC LIMIT ?",
            (_EARLIER,)).fetchall()
    except sqlite3.OperationalError:
        return []
    return list(dict.fromkeys(str(row[0]) for row in rows))


def search_words_in(url: str) -> str:
    """What a page address asks a site to search for: a search too, by another door."""
    try:
        asked = urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query, max_num_fields=64)
    except ValueError:
        return url
    return " ".join(value for name, value in asked if name.lower() in _SEARCH_FIELDS and _WORD.search(value))


def prepare_outgoing_query(query: str, workspace_id: str | None, *,
                           runner: Callable[..., Any] | None = None) -> OutgoingQuery:
    """The query that may leave. Without a project recorded and without private words there is nothing to protect."""
    for _ in range(3):  # %7A read as the letter it is, or a private word would pass unseen
        query = urllib.parse.unquote(query)
    query = " ".join(query.split())
    try:
        recorded = paths.build_paths().database_file.exists()
        sheet = project_sheet(workspace_id) if workspace_id and recorded else None
        private_words = packs.sensitivity_terms()
        if not sheet and not private_words:
            return OutgoingQuery(query)
        earlier: list[str] = []
        if recorded:
            with open_sqlite_connection(read_only=True) as connection:
                earlier = _already_sent(connection)
    except Exception as exc:  # noqa: BLE001 - what cannot be read cannot be protected
        logger.warning("Outgoing query not prepared: %s", type(exc).__name__)
        return OutgoingQuery(None)
    prompt = "\n\n".join([
        _INSTRUCTIONS,
        *([f"The project, private:\n{sheet}"] if sheet else []),
        *([f"Words that never leave: {', '.join(private_words)}"] if private_words else []),
        "Queries already sent in the last day:\n" + ("\n".join(f"- {text}" for text in earlier) or "- none"),
        f"Query to prepare:\n{query}",
    ])
    for _attempt in range(2):
        try:
            outcome = (runner or run_ai_task)(user_prompt=prompt, task_kind="general", route_class=_LOCAL_ROUTE, workspace_id=workspace_id,
                             max_output_tokens=300, temperature=0.0, structured_output_schema=_SCHEMA,
                             metadata={"reasoning_effort": "none", "session": "jarvis-outgoing-query"})
            answer = json.loads(outcome.response.text)
            text, done = _apply(query, answer["changes"], f"{sheet or ''} {' '.join(private_words)}")
        except Exception as exc:  # noqa: BLE001 - asked once more, then nothing leaves
            logger.warning("Outgoing query not checked: %s", type(exc).__name__)
            continue
        safe = loosen_numbers(text)
        if safe != text:
            done.append("numbers made less precise")
        return OutgoingQuery(safe if _WORD.search(safe) else None, "; ".join(done))
    return OutgoingQuery(None)
