"""Before a search leaves for a public engine: the local model makes it generic, then fixed rules check the numbers.

A search is made safer instead of refused, so the work goes on. The one refusal of its own is when the local model,
which alone can tell whether a sentence gives the project away, does not answer.
"""

from __future__ import annotations

import bisect
import json
import logging
import math
import re
import sqlite3
import threading
import time
import urllib.parse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.core import packs, paths
from app.core.database import open_sqlite_connection
from app.modules.ai.execution import run_ai_task
from app.modules.ai.project_sheet import MAX_SHEET_CHARS, project_sheet

logger = logging.getLogger(__name__)

NOT_CHECKED = "outgoing_check_unavailable"
NOT_CHECKED_MESSAGE = (
    "The search did not start: the check of what leaves this computer did not answer. The web is not available now."
)
NOTHING_LEFT = "outgoing_all_private"
NOTHING_LEFT_MESSAGE = (
    "Nothing was searched: the query described only this project. A query on the general problem or kind of device works."
)
_LOCAL_ROUTE = "local:llamacpp"
# A second request of the same session ends the first, so searches asked together used to refuse each other.
_one_check = threading.Lock()
_EARLIER = 15
_SEARCH_FIELDS = frozenset({"q", "query", "search", "s", "k", "keyword", "keywords", "text", "term", "searchterm"})
_SEARCH_PATH = re.compile(r"/(?:search|s|cerca|ricerca|suche|find|wholesale)/([^?]*[^\W\d_]{3,}[^?]*)", re.I)
_INSTRUCTIONS = (
    "A private engineering project needs a web search. The query goes to outside companies, which keep it. Say which pieces "
    "of the query must be cut or widened so that it stays useful for the search and tells nothing about the project.\n"
    "- An ordinary query needs no change: a product, a material, a species, a medium such as seawater, a published method, a standard, a patent, brand or "
    "model number, the climate of a town. Neither does one idea with its field, species or material (\"magnetic brush for "
    "cleaning pipes\"), even if the project uses it too: thousands of people search for that. Most queries are like "
    "this: then `changes` is empty.\n"
    "- Several fields, phenomena, materials and parts named together in general words are fine too (\"pump choice, wave loads "
    "and fouling in floating pipes\"): that only shows which kind of work this is, and it may be known.\n"
    "- What must not leave is the design itself: how the parts of this project are arranged, joined or driven, the solution it "
    "chose or invented told in enough detail to draw it. Widen it to the general problem or the general kind of device.\n"
    "- Numbers of the design become a class or a wide range, as in a catalogue: 4.2 L/min becomes 2.5-7.5 L/min, 127 mm becomes "
    "100-250 mm. The same for the conditions it works in. One standard commercial size may stay when the search is for that "
    "very item. Cut a second dimension, a number of parts, a result obtained.\n"
    "- Cut every name of the project, of its people, of where it is tested, or that it gave to its own parts, and who asks or why (\"for our prototype\").\n"
    "- Look at the queries already sent: cut only a detail of the design that would complete its picture, never a field.\n"
    "`cut`: the exact words of the query to take away. `put`: what goes in their place, usually empty; a wider range, or a "
    "more general word. Never add anything the query does not say."
    "\n\nFirst `tells_the_design`: true only if the query itself describes how this project's own device is made or works, even "
    "one solution of its own (a part doing an unusual job), gives its working numbers, says who asks or why, or holds one of its "
    "names, people or places. False for a product, a software, a model, a material, a standard, a method, a general phenomenon or kind "
    "of device, also when the project uses it. When it is false, `changes` is empty."
)
_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"changes": {"type": "array", "maxItems": 16, "items": {
        "type": "object", "properties": {"cut": {"type": "string"}, "put": {"type": "string"}},
        "required": ["cut", "put"], "additionalProperties": False}}},
    "required": ["changes"], "additionalProperties": False,
}
# Asked only for the pieces to cut, a small model always finds some: "EPDM vs NBR seal lifetime" lost both materials.
_QUERY_SCHEMA: dict[str, object] = {
    **_SCHEMA, "properties": {"tells_the_design": {"type": "boolean"}, **_SCHEMA["properties"]},  # type: ignore[dict-item]
    "required": ["tells_the_design", "changes"],
}
_COMMAND_INSTRUCTIONS = (
    "A command is about to run with the internet, on a computer that holds a private engineering project. It sees no file: "
    "all it can send out is its own text. Say whether that text tells the project.\n"
    "`tells_the_design` is true only if the text itself says how the device of this project is made or works, gives its "
    "sizes, working numbers, results or prices, or holds one of its names, people or places, also inside code, a message or "
    "data to send. It is false for downloading, installing, cloning, reading a page or a manual, asking a public "
    "service, a general calculation, a product, a material, a standard: most commands are like this. "
    "When it is false, `changes` is empty; when it is true, `cut` holds the exact private words and `put` stays empty."
)
_QUESTION_INSTRUCTIONS = (
    "A private engineering project asks outside experts a general question. It goes to outside companies, which keep it. "
    "They may know the field, all of it: the kind of plant and where it works (a closed loop, at sea, floating, in waves), "
    "every phenomenon, the materials, the kinds of parts, several together, what is hard and what is wanted. Leave all "
    "that as it is, and `changes` is empty: the experts need it.\n"
    "They must not know the design itself. Change only:\n"
    "- its numbers: sizes, flows, pressures, working conditions, results become a wide range (4.2 L/min becomes 2.5-7.5 L/min); "
    "how many pieces it has becomes \"several\" or nothing;\n"
    "- how its own parts are arranged, joined or driven, and the particular solution it invented, when told in detail: put "
    "the general kind of device or the function in its place (\"a robot with an inner ring, slanted wheels and bristles\" "
    "becomes \"a mechanical cleaner\"; \"with the pump in the same node as the valve\" becomes nothing);\n"
    "- names of the project, its people, its places, or that it gave to its parts.\n"
    "If none of this is in the question, `changes` is empty: that is the usual case.\n"
    "`cut`: the exact words of the question to take away, as few as possible. `put`: what goes there so that the sentence still reads well, "
    "in the same language. Never add anything the question does not say."
)
_WORD = re.compile(r"[^\W\d_]{3,}")
_N = r"\d+(?:[.,]\d+)*(?:/\d+)?"
_START = r"(?:(?<![\w.,])|(?<=Ø)|(?<=\bOD)|(?<=\bID))"
_LONG_UNIT = r"(?:milli|centi|deci|[kc]h?ilo)?met(?:ri|ro|ers?|res?)"
_LINK = r"\s*(?:-|–|x|×|\*|by|per|to|a)\s*"
_SIZE = re.compile(
    rf"(?:Ø\s*)?{_START}(?:{_N}{_LINK})*(?:{_N}\s*(?:mm|cm|dm|µm|um|km|m|inch(?:es)?|ft|{_LONG_UNIT})(?:\^?[23]|[²³])?(?![\w/·*²³^])"
    rf"|(?:\d+/\d+|\d+[.,]\d+)\s*in\b|{_N}\s*in\b(?!\s+\w))", re.I)
_MEASURE = re.compile(  # quantities of a design; not volts or gigabytes, and "505L" is a model, "505 L" a volume
    rf"(?:{_START}|(?<=\d-)|(?<=\d–))(\d+(?:[.,]\d+)*)(?=(?:{_LINK}{_N})?"
    rf"(?:\s*(?:°\s?[CF]|(?:[mµ]?m|cm|km|m[lL]|cl|dl|l|k?Pa|m?bar|k?W|k?Wh|k?N|N\s?m|k?g|rpm|K|h|min|s|{_LONG_UNIT}"
    r"|lit(?:ri|ro|ers?|res?))(?:[23²³])?(?:/\w{1,4})?(?![\w])|L/\w)|\s+L\b))")
# Units a design is told in. Single letters keep their case: "da 10 a 20" is not ampere, "316L" is a steel.
_QUANTITY = (
    r"(?:°\s?[CF]\b|°|[\"″](?!\w)|%|(?:(?i:mm|cm|dm|km|µm|um|inch(?:es)?|ft|ml|cl|dl|lt|mc|mq|lpm|gpm|[khmg]?pa|m?bar|psi|atm"
    r"|[km]?wh|[km]w|kn|nm|[kmµu]g|rpm|[km]?hz|mv|kv|ma|ms|min|gradi|degrees|litri|litro|lit(?:er|re)s?|gall?ons?|giri|[mµu]mol"
    r"|(?:milli|centi|deci|[kc]h?ilo)?met(?:ri|ro|ers?|res?))|N\s?m|[mglLWNVAKhst])(?:\^?[23]|[²³])?"
    r"(?:\s?[/·]\s?[a-zA-Zµ]{1,5}(?:\^?-?[1-3]|[²³])?)*(?!\w))"
)
_AND = r"\s*(?:,\s|;|\be\b|\bo\b|\band\b|\bor\b)\s*"
_SCI_N = (r"(?:10(?:\^|\*\*)[+-]?\d+"
          r"|\d+(?:[.,]\d+)*(?:(?:\s*(?:×|x|\*|·)\s*10(?:\^|\*\*)[+-]?\d+)|(?:[eE][+-]?\d+)))")
_SCI_POINT = re.compile(
    rf"(?<![\w.,^/])(?:"
    rf"(-(?=\d))?({_SCI_N})(?:\s*(?:-|–|÷|\bto\b|\ba\b)\s*(-(?=\d))?({_SCI_N}|{_N}))?"
    rf"|(-(?=\d))?({_N})\s*(?:-|–|÷|\bto\b|\ba\b)\s*(-(?=\d))?({_SCI_N})"
    rf")(\s*)({_QUANTITY})"
)
_POINT = re.compile(rf"(?:(?<![\w.,^/])(?<![eE][+-])|(?<=[Øø])|(?<=DN))(-(?=\d))?((?:(?:-(?=\d))?{_N}{_AND})*)(?:((?:-(?=\d))?{_N})\s*(?:-|–|÷|\bto\b|\ba\b)\s*)?(-(?=\d))?({_N})(\s*)({_QUANTITY})")
_BARE_SIZE = re.compile(rf"([Øø]\s*|\bDN\s*)({_N})(?![-–\d]|\s*[-–])")
_PH = re.compile(rf"\bpH\s*(?:di\s|of\s|=\s*)?({_N})(?:\s*[-–]\s*({_N}))?")
_DIMENSIONLESS_N = (r"(?:10(?:\^|\*\*)[+-]?\d+|\d+(?:[.,]\d+)*"
                    r"(?:(?:\s*(?:×|x|\*|·)\s*10(?:\^|\*\*)[+-]?\d+)|(?:[eE][+-]?\d+))?)")
_DIMENSIONLESS = re.compile(
    rf"(?<!\w)(?:(Re|Nu|Sh|Pr|Fr|Pe|Ma|Ca|St|Bi|Gr|Ra)(\s*(?:=|≈|~)\s*|\s+is\s+|\s+of\s+|\s+)|(We)(\s*(?:=|≈|~)\s*|\s+is\s+|\s+of\s+))"
    rf"({_DIMENSIONLESS_N})(?:\s*(?:-|–|\bto\b)\s*({_DIMENSIONLESS_N}))?(?!\w|\.\d|\s*(?:%|°))")
_COUNT = re.compile(r"(?<![\w.,/^×*+-])(\d{1,2})\s+(?=[^\W\d_]{3,})(?!(?:mil|bil|volte|times|anni|years|mesi|months|giorni|days|cicli|cycles)\w*)", re.I)
_GRADE = re.compile(r"(?:\b[A-Z][A-Z\d]+|\b(?:nylon|type|tipo|grade|grado|class|classe|schedule|shore|versione?|step|fase))\s$", re.I | re.A)
_TIMES = re.compile(rf"(?:{_N}\s*(?:x|×|\*)\s*)+(?!10(?:\^|\*\*))(?={_N})")
_UNIT = re.compile(r"[^\d\s.,x×*/-]+[²³]?$")
_STEEL = re.compile(r"\s*L\b(?!/)", re.I)
_TOKEN = re.compile(r"[^\W_]+")


# Queries written together reach the check at the same moment: one model call judges them all, a verdict for each.
_GATHER_S = 0.1
_queue_lock = threading.Lock()
_BATCH_NOTE = ("Several queries follow, numbered. Give one verdict for each, judged on its own by the same rules; "
               "`n` is its number.")
_BATCH_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"verdicts": {"type": "array", "items": {
        "type": "object", "properties": {"n": {"type": "integer"}, **_QUERY_SCHEMA["properties"]},  # type: ignore[dict-item]
        "required": ["n", "tells_the_design", "changes"], "additionalProperties": False}}},
    "required": ["verdicts"], "additionalProperties": False,
}


@dataclass(eq=False)
class _Waiting:
    """One query that waits to be judged, with the others written with it."""

    key: tuple[Any, ...]
    query: str
    read_here: str
    answer: dict[str, Any] | None = None
    judged: bool = False


_waiting: list[_Waiting] = []


def _clear_verdict(verdict: Any) -> dict[str, Any] | None:
    """The verdict as the single check gives it, or None when it is not clear."""
    if not isinstance(verdict, dict) or not isinstance(verdict.get("tells_the_design"), bool):
        return None
    changes = verdict.get("changes")
    if not isinstance(changes, list) or any(
            not isinstance(change, dict) or not isinstance(change.get("cut"), str) or not isinstance(change.get("put"), str)
            for change in changes):
        return None
    return {"tells_the_design": verdict["tells_the_design"], "changes": changes}


def _judged_together(me: _Waiting, *, instructions: str, sheet: str, private_words: Sequence[str], earlier: list[str],
                     answer_tokens: int, runner: Callable[..., Any] | None, workspace_id: str | None) -> dict[str, Any] | None:
    """The verdict for this query, made with every query waiting with it by one model call; None when it must be judged alone."""
    with _queue_lock:
        _waiting.append(me)
    time.sleep(_GATHER_S)  # the others written in the same step arrive now
    with _one_check:
        with _queue_lock:
            if me.judged:  # the call of another query judged it
                return me.answer
            group = [other for other in _waiting if other.key == me.key and not other.judged]
            if len(group) < 2:  # nobody with it: judged alone, as before
                if me in _waiting:
                    _waiting.remove(me)
                return None
            for other in group:
                _waiting.remove(other)
        try:
            reads = "\n".join(dict.fromkeys(line for other in group for line in other.read_here.splitlines() if line))
            prompt = "\n\n".join([
                instructions, _BATCH_NOTE,
                *([f"The project, private, only to recognise its design; never cut from here:\n{sheet}"] if sheet else []),
                *([f"Read on this computer, private, only to recognise it; never cut from here:\n{reads}"] if reads else []),
                *([f"Words that never leave: {', '.join(private_words)}"] if private_words else []),
                "Queries already sent in the last day:\n" + ("\n".join(f"- {text}" for text in earlier) or "- none"),
                "Queries to prepare:\n" + "\n".join(f"{number}. {other.query}" for number, other in enumerate(group, 1)),
            ])
            outcome = (runner or run_ai_task)(
                user_prompt=prompt, task_kind="general", route_class=_LOCAL_ROUTE, workspace_id=workspace_id,
                max_output_tokens=answer_tokens * len(group), temperature=0.0, structured_output_schema=_BATCH_SCHEMA,
                metadata={"reasoning_effort": "none", "session": "jarvis-outgoing-query", "give_up_after_s": 120,
                          "cache_prompt": False})
            response = outcome.response
            verdicts = json.loads(response.text or "" if response is not None else "")["verdicts"]
            by_number: dict[int, list[Any]] = {}
            for verdict in verdicts:
                number = verdict.get("n") if isinstance(verdict, dict) else None
                if isinstance(number, int) and not isinstance(number, bool):
                    by_number.setdefault(number, []).append(verdict)
            for number, other in enumerate(group, 1):
                found = by_number.get(number, [])
                other.answer = _clear_verdict(found[0]) if len(found) == 1 else None  # no clear verdict: judged alone
        except Exception as exc:  # noqa: BLE001 - each is then judged alone, as before
            logger.warning("Outgoing queries not checked together: %s", type(exc).__name__)
            for other in group:
                other.answer = None
        for other in group:
            other.judged = True
        return me.answer


@dataclass(frozen=True)
class OutgoingQuery:
    """`text` is None when nothing may leave: it could not be checked, or, with `removed`, all of it was private."""

    text: str | None
    removed: str = ""
    told_the_design: bool = False  # the verdict, also when no words were named or found


def _round(number: str) -> str:
    """Two figures at most, written as before: 127.4 says which design it is, 130 only which class."""
    digits = re.sub(r"\D", "", number)
    figures = digits.lstrip("0")
    if len(figures.rstrip("0")) <= 2:
        return number
    step = 10 ** (len(figures) - 2)
    left = list(str((int(digits) + step // 2) // step * step).zfill(len(digits)))
    written = "".join(left.pop() if char.isdigit() else char for char in reversed(number))[::-1]
    written = "".join(left) + written
    whole, separator, decimals = written.rpartition("," if "," in written else ".")
    if separator and (len(decimals) != 3 or not whole.strip("0")):  # 1,250 may be a thousand: its zeros stay
        written = f"{whole}{separator}{decimals.rstrip('0')}".rstrip(".,")
    return written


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
            number, unit = re.search(_N, text), _UNIT.search(text)
            text = f"{number.group(0)} {unit.group(0)}" if number and unit else ""
        return text

    def rounded(match: re.Match[str]) -> str:
        if match.group(1) in ("304", "316", "310", "317") and _STEEL.match(match.string, match.end()):
            return match.group(0)
        return _round(match.group(1))

    return " ".join(_MEASURE.sub(rounded, _SIZE.sub(one_size, query)).split())


def _value(number: str) -> float:
    if number.startswith("-"):
        return -_value(number[1:])
    if "/" in number:
        over, _, under = number.partition("/")
        return _value(over) / (float(under) or 1)
    whole = re.fullmatch(r"[1-9]\d{0,2}(?:[.,]\d{3})+", number)
    return float(re.sub(r"[.,]", "", number) if whole else number.replace(",", "."))


def _figure(value: float) -> str:
    return f"{float(f'{value:.1g}'):.10g}"


_BAND_EDGES = (1.0, 2.5, 7.5, 15.0, 45.0, 100.0)
_ZERO_BAND_EDGES = (1.5, 4.5, 15.0, 45.0, 150.0)
_PERCENT_EDGES = (0.0, 2.0, 7.0, 20.0, 50.0, 100.0)
_PH_EDGES = (0.0, 3.0, 5.5, 8.0, 10.5, 14.0)


def _edge_figure(value: float) -> str:
    """A fixed bucket edge written plainly in the normal range, or compact scientific notation at extremes."""
    if value == 0:
        return "0"
    rounded = float(f"{value:.3g}")
    if abs(rounded) < 1e-6 or abs(rounded) >= 1e9:
        return f"{rounded:.3g}"
    return format(Decimal(str(rounded)).normalize(), "f")


def _join_band(low_text: str, high_text: str) -> str:
    if low_text.startswith("-") or "e" in low_text.lower() or "e" in high_text.lower():
        return f"{low_text} to {high_text}"
    return f"{low_text}-{high_text}"


def _fixed_band(value: float, *, upper: bool = False) -> tuple[float, float] | None:
    """The preset band holding a positive value. The edges repeat every hundredfold (1, 2.5, 7.5, 15, 45, 100), so
    neighbouring values in one band always give the same band, and every band spans at least a factor of two."""
    if not math.isfinite(value) or value <= 0 or value < 1e-300 or value > 1e300:
        return None
    scale = 10.0 ** (math.floor(math.log10(value) * 0.5) * 2)
    mantissa = value / scale
    while mantissa >= 100:
        mantissa /= 100
        scale *= 100
    while mantissa < 1:
        mantissa *= 100
        scale /= 100
    for edge in _BAND_EDGES:
        if math.isclose(mantissa, edge, rel_tol=1e-12, abs_tol=1e-15):
            mantissa = edge
            break
    if upper:
        if mantissa == 1.0:
            mantissa = 100.0
            scale /= 100.0
        index = min(max(bisect.bisect_left(_BAND_EDGES, mantissa) - 1, 0), len(_BAND_EDGES) - 2)
    else:
        index = min(max(bisect.bisect_right(_BAND_EDGES, mantissa) - 1, 0), len(_BAND_EDGES) - 2)
    return _BAND_EDGES[index] * scale, _BAND_EDGES[index + 1] * scale


def _zero_band_edge(value: float) -> float | None:
    """Upper magnitude edge on the offset 100x grid (1.5, 4.5, 15, 45, 150) so zero-endpoint ranges never leak round ends."""
    if not math.isfinite(value) or value <= 0 or value < 1e-300 or value > 1e300:
        return None
    base = _ZERO_BAND_EDGES[0]
    span = _ZERO_BAND_EDGES[-1] / base
    scale = span ** math.floor(math.log(value / base, span))
    mantissa = value / scale
    while mantissa >= _ZERO_BAND_EDGES[-1]:
        mantissa /= span
        scale *= span
    while mantissa < base:
        mantissa *= span
        scale /= span
    for edge in _ZERO_BAND_EDGES:
        if math.isclose(mantissa, edge, rel_tol=1e-12, abs_tol=1e-15):
            mantissa = edge
            break
    if mantissa == base:
        return _ZERO_BAND_EDGES[-1] * (scale / span)
    index = min(max(bisect.bisect_left(_ZERO_BAND_EDGES, mantissa), 0), len(_ZERO_BAND_EDGES) - 1)
    return _ZERO_BAND_EDGES[index] * scale


def _on_repeating_edges(value: float, edges: tuple[float, ...]) -> bool:
    """True when a positive finite value lies on a repeating 100x edge grid."""
    if not math.isfinite(value) or value <= 0 or value < 1e-300 or value > 1e300:
        return False
    base = edges[0]
    span = edges[-1] / base
    scale = span ** math.floor(math.log(value / base, span))
    mantissa = value / scale
    while mantissa >= edges[-1] * (1.0 - 1e-9):
        mantissa /= span
        scale *= span
    while mantissa < base * (1.0 - 1e-9):
        mantissa *= span
        scale /= span
    return any(math.isclose(mantissa, edge, rel_tol=1e-9, abs_tol=1e-12) for edge in edges)


def is_fixed_temp_band(low: float, high: float, unit: str) -> bool:
    """True when [low, high] matches the fixed offset temperature bands (5 + 20k °C/K or 5 + 36k °F)."""
    cleaned = "".join(unit.split())
    if cleaned in {"°C", "°c", "K"}:
        width = 20
    elif cleaned in {"°F", "°f"}:
        width = 36
    else:
        return False
    if not (math.isfinite(low) and math.isfinite(high)) or high < low:
        return False
    if not (float(low).is_integer() and float(high).is_integer()):
        return False
    lo, hi = int(low), int(high)
    return hi - lo >= width and (lo - 5) % width == 0 and (hi - 5) % width == 0


def is_asymmetric_band(low: float, high: float, unit: str = "") -> bool:
    """True when [low, high] is a valid widened band emitted by widen_numbers (temp, zero-endpoint, or zero-crossing)."""
    if not (math.isfinite(low) and math.isfinite(high)):
        return False
    if low > high:
        low, high = high, low
    if unit and is_fixed_temp_band(low, high, unit):
        return True
    cleaned_unit = unit.strip()
    if low == 0 and high > 0:
        if cleaned_unit == "%":
            return any(math.isclose(high, edge, rel_tol=1e-9, abs_tol=1e-12) for edge in _PERCENT_EDGES[1:])
        return _on_repeating_edges(high, _ZERO_BAND_EDGES)
    if low < 0 and high == 0:
        return _on_repeating_edges(abs(low), _ZERO_BAND_EDGES)
    if low < 0 < high:
        return _on_repeating_edges(abs(low), _BAND_EDGES) and _on_repeating_edges(high, _BAND_EDGES)
    return False


def _around(low: float, high: float) -> str:
    """A fixed asymmetric band holding the values, never a band built symmetrically around them."""
    if low > high:
        low, high = high, low
    if not (math.isfinite(low) and math.isfinite(high)):
        return "order-of-magnitude"
    is_range = high > low
    if high == 0 and low == 0:
        return "0"
    if high == 0 and low < 0:
        neg_edge = _zero_band_edge(abs(low))
        return "order-of-magnitude" if neg_edge is None else f"-{_edge_figure(neg_edge)} to 0"
    if low == 0 and high > 0:
        pos_edge = _zero_band_edge(high)
        return "order-of-magnitude" if pos_edge is None else _join_band("0", _edge_figure(pos_edge))
    if high < 0:
        high_band = _fixed_band(abs(low), upper=is_range)
        low_band = _fixed_band(abs(high), upper=False)
        if high_band is None or low_band is None:
            return "order-of-magnitude"
        return f"-{_edge_figure(high_band[1])} to -{_edge_figure(low_band[0])}"
    if low < 0:
        neg_band = _fixed_band(abs(low), upper=True)
        pos_band = _fixed_band(high, upper=True)
        if neg_band is None or pos_band is None:
            return "order-of-magnitude"
        return f"-{_edge_figure(neg_band[1])} to {_edge_figure(pos_band[1])}"
    low_band = _fixed_band(low, upper=False)
    high_band = _fixed_band(high, upper=is_range)
    if low_band is None or high_band is None:
        return "order-of-magnitude"
    return _join_band(_edge_figure(low_band[0]), _edge_figure(high_band[1]))


def _temperature_band(low: float, high: float, unit: str) -> tuple[int, int]:
    """Fixed temperature bands: twenty degrees, or their Fahrenheit width, offset so no band is centred on a common value."""
    width = 36 if "F" in unit.upper() else 20
    start = 5 + math.floor((low - 5) / width) * width
    if high > low:
        end = 5 + math.ceil((high - 5) / width) * width
        if end <= start:
            end = start + width
    else:
        end = start + width
    return int(start), int(end)


def _listed_band(value: float, edges: tuple[float, ...], *, upper: bool = False) -> tuple[float, float]:
    """The preset band holding a value between fixed edges, clamped to the first and last bands."""
    search = bisect.bisect_left(edges, value) if upper else bisect.bisect_right(edges, value)
    index = min(max(search - 1, 0), len(edges) - 2)
    return edges[index], edges[index + 1]


def _parse_exponent(raw: str) -> int | None:
    text = raw.strip()
    negative = text.startswith("-")
    digits = text.lstrip("+-").lstrip("0") or "0"
    try:
        return -int(digits) if negative else int(digits)
    except ValueError:
        return None


def _dimensionless_value(token: str) -> float:
    text = "".join(token.split())
    power = re.fullmatch(r"(?:(\d+(?:[.,]\d+)*)(?:×|x|\*|·)?)?10(?:\^|\*\*)([+-]?\d+)", text)
    if power:
        coefficient = _value(power.group(1)) if power.group(1) else 1.0
        if coefficient == 0:
            return 0.0
        if not math.isfinite(coefficient):
            return math.nan
        exp = _parse_exponent(power.group(2))
        if exp is None:
            return math.nan
        effective_exp = exp + math.floor(math.log10(coefficient))
        if effective_exp > 300 or effective_exp < -300:
            return math.nan
        return float(f"{coefficient}e{exp}")
    sci = re.fullmatch(r"(\d+(?:[.,]\d+)*)[eE]([+-]?\d+)", text)
    if sci:
        coefficient = _value(sci.group(1))
        if coefficient == 0:
            return 0.0
        if not math.isfinite(coefficient):
            return math.nan
        exp = _parse_exponent(sci.group(2))
        if exp is None:
            return math.nan
        effective_exp = exp + math.floor(math.log10(coefficient))
        if effective_exp > 300 or effective_exp < -300:
            return math.nan
        return float(f"{coefficient}e{exp}")
    return _value(text)


def _bucket_dimensionless(match: re.Match[str]) -> str:
    """A dimensionless group keeps its symbol and takes the fixed band of its value; an already wide range stays."""
    sym1, sep1, sym2, sep2, first, second = match.groups()
    symbol = sym1 or sym2
    separator = sep1 if sym1 else sep2
    low = _dimensionless_value(first)
    if not math.isfinite(low):
        return f"{symbol} {separator.strip()} order-of-magnitude" if separator.strip() else f"{symbol} order-of-magnitude"
    if second:
        high = _dimensionless_value(second)
        if not math.isfinite(high):
            return f"{symbol} {separator.strip()} order-of-magnitude" if separator.strip() else f"{symbol} order-of-magnitude"
        if low > 0 and high / low >= 2:
            return match.group(0)
        band = _around(min(low, high), max(low, high))
    elif low > 0:
        band = _around(low, low)
    else:
        return match.group(0)
    words = separator.strip()
    return f"{symbol} {words} {band}" if words else f"{symbol} {band}"


def _plain(number: str) -> str:
    if re.search(r"[.,/]", number):
        value = _value(number)
        return f"{float(f'{value:.2g}'):.10g}"
    return _round(number)


def _format_quantity(ends: list[float], gap: str, unit: str) -> str:
    low_val, high_val = min(ends), max(ends)
    if unit.startswith("°") and unit != "°" or unit == "K":
        start, end = _temperature_band(low_val, high_val, unit)
        return f"{_join_band(str(start), str(end))}{gap}{unit}"
    if unit == "%" and low_val >= 0 and high_val <= 100:
        start = _listed_band(low_val, _PERCENT_EDGES)[0]
        end = _listed_band(high_val, _PERCENT_EDGES, upper=len(ends) > 1)[1]
        if end <= start:
            end = _listed_band(high_val, _PERCENT_EDGES)[1]
        return f"{_join_band(_edge_figure(start), _edge_figure(end))}{gap}{unit}"
    return f"{_around(low_val, high_val)}{gap}{unit}"


def widen_numbers(question: str) -> str:
    """In a question a measure becomes its fixed band: 4.2 L/min is "2.5-7.5 L/min". A wide range stays."""

    def widened_sci(match: re.Match[str]) -> str:
        m1, first1, m2, second1, m3, first2, m4, second2, gap, unit = match.groups()
        if first1 is not None:
            minus_first, first, minus_second, second = m1, first1, m2, second1
        else:
            minus_first, first, minus_second, second = m3, first2, m4, second2
        first_val = _dimensionless_value(first)
        if minus_first and math.isfinite(first_val):
            first_val = -first_val
        if not math.isfinite(first_val):
            return f"order-of-magnitude{gap}{unit}"
        ends = [first_val]
        if second is not None:
            second_val = _dimensionless_value(second)
            if minus_second and math.isfinite(second_val):
                second_val = -second_val
            if not math.isfinite(second_val):
                return f"order-of-magnitude{gap}{unit}"
            ends.append(second_val)
        return _format_quantity(ends, gap, unit)

    def widened(match: re.Match[str]) -> str:
        minus, listed, low, minus_high, high, gap, unit = match.groups()
        before = ""
        if low and re.fullmatch(r"(?:19|20)\d\d", low):  # "in 2026 a 3 m": a year, not the other end
            cut = match.start(4) if minus_high else match.start(5)
            before, low = match.group(0)[: cut - match.start()], None
        values = [_value(number) for number in re.findall(rf"-?{_N}", listed or "")]
        top = _value(high)
        if minus_high:
            top = -top
        if (unit == "L" and not gap and abs(top) >= 100) or (unit == "h" and top == 24):  # 316L; round the clock
            return match.group(0)
        ends = [*values, *([_value(low)] if low else []), top]
        if minus:
            ends[0] = -ends[0]
        if unit.startswith("°") and unit != "°" or unit == "K":
            return f"{before}{_format_quantity(ends, gap, unit)}"
        if unit == "%" and min(ends) >= 0 and max(ends) <= 100:
            return f"{before}{_format_quantity(ends, gap, unit)}"
        if low and not values and not minus and not minus_high and _value(low) > 0 and top / _value(low) >= 2:
            plain_low, plain_high = _plain(low), _plain(high)
            if _value(plain_low) > 0 and _value(plain_high) / _value(plain_low) >= 2:
                return f"{plain_low}-{plain_high}{gap}{unit}"
        if max(ends) > 0 or min(ends) < 0:
            return f"{before}{_format_quantity(ends, gap, unit)}"
        return match.group(0)

    def acid(match: re.Match[str]) -> str:
        ends = [_value(number) for number in match.groups() if number]
        start = _listed_band(min(ends), _PH_EDGES)[0]
        end = _listed_band(max(ends), _PH_EDGES, upper=len(ends) > 1)[1]
        if end <= start:
            end = _listed_band(max(ends), _PH_EDGES)[1]
        return f"pH {_edge_figure(start)}-{_edge_figure(end)}"

    def counted(match: re.Match[str]) -> str:
        return match.group(0) if _GRADE.search(match.string[: match.start()][-14:]) else ""

    text = _DIMENSIONLESS.sub(_bucket_dimensionless, question)
    text = _TIMES.sub("", text)
    text = _SCI_POINT.sub(widened_sci, text)
    text = _POINT.sub(widened, text)
    text = _BARE_SIZE.sub(lambda found: f"{found.group(1)}{_around(_value(found.group(2)), _value(found.group(2)))}", text)
    text = _COUNT.sub(counted, _PH.sub(acid, text))
    text = re.sub(r"\s+([,.;:?!])", r"\1", text)
    return re.sub(r"([,;:])[,;:]+", r"\1", text)  # what a cut leaves behind


def _measures(text: str) -> set[tuple[float, str]]:
    found: set[tuple[float, str]] = set()
    covered: list[tuple[int, int]] = []
    for match in _DIMENSIONLESS.finditer(text):
        covered.append(match.span())
        sym1, _sep1, sym2, _sep2, first, second = match.groups()
        symbol = (sym1 or sym2).lower()
        for token in (first, second):
            if token is not None:
                val = _dimensionless_value(token)
                if math.isfinite(val):
                    found.add((val, symbol))
    for match in _SCI_POINT.finditer(text):
        if any(start <= match.start() < end or start < match.end() <= end for start, end in covered):
            continue
        covered.append(match.span())
        m1, first1, m2, second1, m3, first2, m4, second2, _gap, unit = match.groups()
        pairs = ((m1, first1), (m2, second1)) if first1 is not None else ((m3, first2), (m4, second2))
        unit_key = unit.lower()
        for sign, token in pairs:
            if token is not None:
                val = _dimensionless_value(token)
                if math.isfinite(val):
                    found.add((-val if sign else val, unit_key))
    for match in _POINT.finditer(text):
        if any(start <= match.start() < end or start < match.end() <= end for start, end in covered):
            continue
        unit_key = match.group(7).lower()
        for number in re.findall(rf"-?{_N}", match.group(0)[: match.start(7) - match.start()]):
            found.add((_value(number), unit_key))
    return found


def has_quantity(text: str) -> bool:
    return bool(_measures(text))


def _piece(text: str) -> re.Pattern[str] | None:
    """The same words however they are joined: "4,2 L/min" finds "4.2 l/min", "water jets" finds "water-jets"."""
    words = r"[\W_]*".join(map(re.escape, _TOKEN.findall(text)))
    # "4" is not the beginning of "4.2".
    return re.compile(rf"(?<![^\W_])(?<!\d[.,]){words}(?![^\W_])(?![.,]\d)", re.I) if words else None


def _apply(query: str, changes: list[dict[str, str]], private: str) -> tuple[str, list[str]]:
    """Cut and widen. What stands only in the private sheet never enters: the check must not tell what it protects."""
    original = query
    known = {word.lower() for word in _TOKEN.findall(query)}
    secret = {word.lower() for word in _TOKEN.findall(private)} - known
    done: list[str] = []
    for change in changes:
        cut, put = " ".join(change["cut"].split()), " ".join(change["put"].split())
        piece = _piece(cut)
        if piece is None or cut.lower() in put.lower():  # nothing taken away
            continue
        numbers = [number for number in re.findall(_N, put) if number not in original]
        if numbers and not re.search(rf"{_N}{_LINK}{_N}", put) and any(number in private for number in numbers):
            put = ""
        put = " ".join(word for word in put.split() if not any(
            part.lower() in secret for part in _TOKEN.findall(word) if _WORD.search(part)))
        if piece.search(query):
            query = piece.sub(lambda _found, new=put: new, query)  # type: ignore[misc]
        elif not piece.search(original):  # told in other words: what it names goes, one by one
            words = _TOKEN.findall(cut)
            if sum(word.lower() in known for word in words) < 0.6 * len(words):  # taken from the sheet, not from here
                continue
            named = [word for word in words if word.lower() in known and (len(word) > 3 or word.isdigit())]
            for word in named:
                query = re.sub(rf"(?<![^\W_])(?<!\d[.,]){re.escape(word)}(?![^\W_])(?![.,]\d)", "", query, flags=re.I)
            if not named:
                continue
            cut = " ".join(named)  # only what the text itself said is told back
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
        parts = urllib.parse.urlsplit(url)
        asked = urllib.parse.parse_qsl(parts.query, max_num_fields=64)
    except ValueError:
        return url
    found = [value for name, value in asked if not name.lower().startswith("utm_")
             and (len(_WORD.findall(value)) > 1 or name.lower() in _SEARCH_FIELDS and _WORD.search(value))]
    in_path = _SEARCH_PATH.search(urllib.parse.unquote_plus(parts.path))
    return " ".join(" ".join([*found, *([in_path.group(1)] if in_path else [])]).split())


def _private_sheets(workspace_id: str | None) -> str:
    """The sheet of this project; when the caller does not say which, the sheets of all."""
    if workspace_id:
        return project_sheet(workspace_id) or ""
    with open_sqlite_connection(read_only=True) as connection:
        try:
            known = [str(row[0]) for row in connection.execute("SELECT id FROM workspaces ORDER BY created_at DESC")]
        except sqlite3.OperationalError:
            return ""
    return "\n\n".join(sheet for sheet in map(project_sheet, known) if sheet)[:MAX_SHEET_CHARS]


def _decoded(text: str) -> str:
    """%7A read as the letter it is, or a private word would pass unseen; "30%CaCO3" stays as written."""
    for _ in range(3):
        decoded = urllib.parse.unquote(text)
        if "\ufffd" in decoded:
            break
        text = decoded
    return text


def prepare_outgoing_question(question: str, workspace_id: str | None, *,
                              runner: Callable[..., Any] | None = None) -> OutgoingQuery:
    """A question to outside experts: longer than a search, so its numbers are widened and not taken away.

    Judged on its own words: beside the project sheet, the model also cut the field ("a closed loop at sea"), which may
    be known and without which nobody can advise.
    """
    return prepare_outgoing_query(question, workspace_id, runner=runner, instructions=_QUESTION_INSTRUCTIONS,
                                  soften=widen_numbers, answer_tokens=1500, show_sheet=False)


def prepare_outgoing_query(query: str, workspace_id: str | None, *, runner: Callable[..., Any] | None = None,
                           instructions: str = _INSTRUCTIONS, soften: Callable[[str], str] = loosen_numbers,
                           answer_tokens: int = 300, show_sheet: bool = True) -> OutgoingQuery:
    """The query that may leave. Without a project recorded and without private words there is nothing to protect."""
    query = " ".join(_decoded(query).split())
    from app.modules.agents.hermes.private_reads import recent_private_text

    try:
        recorded = paths.build_paths().database_file.exists()
        sheet = _private_sheets(workspace_id) if recorded else ""
        private_words = packs.sensitivity_terms()
        read_here = recent_private_text(workspace_id, query)
        if show_sheet and not sheet and not private_words and not read_here:
            return OutgoingQuery(query)
        earlier: list[str] = []
        if recorded:
            with open_sqlite_connection(read_only=True) as connection:
                earlier = _already_sent(connection)
    except Exception as exc:  # noqa: BLE001 - what cannot be read cannot be protected
        logger.warning("Outgoing query not prepared: %s", type(exc).__name__)
        return OutgoingQuery(None)
    prompt = "\n\n".join([
        instructions,
        *([f"The project, private, only to recognise its design; never cut from here:\n{sheet}"] if sheet and show_sheet else []),
        *([f"Read on this computer, private, only to recognise it; never cut from here:\n{read_here}"] if read_here and show_sheet else []),
        *([f"Words that never leave: {', '.join(private_words)}"] if private_words else []),
        "Queries already sent in the last day:\n" + ("\n".join(f"- {text}" for text in earlier) or "- none"),
        f"Query to prepare:\n{query}",
    ])
    private = f"{sheet} {read_here} {' '.join(private_words)}"
    together = _Waiting((workspace_id, instructions, answer_tokens, id(runner)), query, read_here) if show_sheet else None
    for _attempt in range(2):
        try:
            answer = None
            if together is not None and _attempt == 0:
                answer = _judged_together(together, instructions=instructions, sheet=sheet, private_words=private_words,
                                          earlier=earlier, answer_tokens=answer_tokens, runner=runner,
                                          workspace_id=workspace_id)
            if answer is None:  # alone, as every query was before
                with _one_check:
                    outcome = (runner or run_ai_task)(user_prompt=prompt, task_kind="general", route_class=_LOCAL_ROUTE, workspace_id=workspace_id,
                                     max_output_tokens=answer_tokens, temperature=0.0,
                                     structured_output_schema=_QUERY_SCHEMA if show_sheet else _SCHEMA,
                                     metadata={"reasoning_effort": "none", "session": "jarvis-outgoing-query", "give_up_after_s": 120,
                                               "cache_prompt": False})
                response = outcome.response
                answer = json.loads(response.text or "" if response is not None else "")
            changes = answer["changes"] if answer.get("tells_the_design", True) else []
            text, done = _apply(query, changes, private)
        except Exception as exc:  # noqa: BLE001 - asked once more, then nothing leaves
            logger.warning("Outgoing query not checked: %s", type(exc).__name__)
            continue
        before = text
        if soften is loosen_numbers and _measures(text) & _measures(private):  # a number of the project, whatever the model says
            text = widen_numbers(text)
        safe = soften(text)
        if safe != text or text != before:
            done.append("numbers made less precise")
        return OutgoingQuery(safe if _TOKEN.search(safe) else None, "; ".join(done),
                             bool(show_sheet and answer.get("tells_the_design", True)))
    return OutgoingQuery(None)


def tells_something_private(command: str, workspace_id: str | None) -> str | None:
    """What a command would tell of the project: nothing (""), or its words. None when the check did not answer."""
    checked = prepare_outgoing_query(command, workspace_id, instructions=_COMMAND_INSTRUCTIONS, soften=lambda text: text)
    if checked.text is None and not checked.removed:
        return None
    return checked.removed or ("its design" if checked.told_the_design else "")
