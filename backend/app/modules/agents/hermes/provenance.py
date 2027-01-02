"""Deterministic number provenance ledger and verification checker for Hermes turns.

Spec 363 (HERMES-NUMBER-PROVENANCE-1):
Per-turn numeric evidence collection from succeeded tool results and deterministic
answer checking against gathered evidence, reusing numeric parsing from literature_checks.
"""
from __future__ import annotations

import ast
import math
import re
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from app.modules.memory.literature_checks import _NUMBER_TOKEN, _same_number, number_tokens

MAX_ENTRIES = 40
MAX_RAW_LEN = 48
MAX_SOURCE_REF_LEN = 120
MAX_TOOL_NAME_LEN = 80
MAX_ROUTE_HINT_LEN = 120
RELATIVE_ROUNDING_TOLERANCE = 0.01
MAX_REPAIR_ITEMS = 10
PRE_ANSWER_REPAIR_REQUEST = (
    "This is Jarvis's own check of the numbers, not a message of the user, and it can be wrong. Your answer is kept as it "
    "is; look only at the points below, against the question and the tool results. Reply with only the changes, one per line, copying the present words exactly:\n<present words> => <new words>\n"
    "Correct a wrong number, or say in a few words that a value is an estimate or an assumption. If a number is "
    "right as it stands, leave it; if all are, reply only OK. If you need a tool first, call it."
)
# Values anyone can look up: stating one of these is not inventing it.
_COMMON_KNOWLEDGE = (
    9.80665, math.pi, math.e, 8.314462618, 6.02214076e23, 1.380649e-23, 5.670374419e-8, 96485.33212,  # physics
    101325.0, 1.01325, 273.15, 293.15, 298.15, 22.414,  # reference conditions
    998.2, 1.002e-3, 1.0016e-3, 1.004e-6, 4184.0, 4186.0, 1.204, 1.225, 287.05,  # water at 20 °C and air
    735.49875, 745.699872, 3.6e6, 86400.0,  # units
)
_FORMULA_COEFFICIENTS = (0.3164, 0.316, 2.51, 3.7, 5.74, 64.0, 2300.0, 4000.0)  # friction: part of the formula, not a choice
_UNIT_SCALES = (1e3, 1e-3, 1e5, 1e-5)  # kW and W, m and mm, bar and Pa
MAX_SHOWN_ROUNDING = 0.05
_CALLED_ASSUMPTION = re.compile(r"assum|ipot[ei]|stim|suppo|tipic|prudenzial|scelt|impost|estimat|typical|chosen|guess|circa|about|≈|~",
                                re.IGNORECASE)
MISSING_DATA_PHRASES_EN = (
    "data missing", "missing data", "data unavailable", "data is unavailable",
    "not available", "not found", "could not find", "cannot find", "unable to find",
    "no data", "no results",
)
MISSING_DATA_PHRASES_IT = (
    "dati mancanti", "dati non disponibili", "dato non disponibile", "non disponibile",
    "non disponibili", "non trovato", "non trovata", "non trovati", "non trovate",
    "nessun dato", "nessun risultato", "nessuna informazione", "non ho trovato",
)
_IGNORED_OWN_CONSTANTS = frozenset({24.0, 60.0, 3600.0, 1000.0, 1e-3, 1e-6})
_OWN_CONSTANT_CALC_TOOL = "jarvis_python"
_READ_TOOL_NAMES = frozenset({
    "jarvis_context_preview", "context_preview", "jarvis_retrieval_query", "retrieval_query",
    "jarvis_knowledge_read", "knowledge_read", "jarvis_dev_read", "jarvis_repo_read",
    "jarvis_process_read", "jarvis_bluecad_read", "jarvis_freecad_params_read", "jarvis_cad_draft_read", "jarvis_studio_read", "jarvis_versions_read",
    "jarvis_economics_read",
    "jarvis_materials_read",
    "jarvis_generic_cfd_read",
    "jarvis_design_datasheet_read",
    "jarvis_structural_screening_read",
    "jarvis_freecad_fem_read",
    "jarvis_records_read",
    "jarvis_bench_read", "jarvis_paper_search", "paper_search", "jarvis_patent_read", "patent_read",
    "jarvis_browser_page_read", "browser_page_read", "jarvis_paper_pdf_read", "paper_pdf_read",
    "jarvis_consult_read", "jarvis_formulas", "jarvis_triz", "session_search",
})

_FORBIDDEN_PATH_OR_SECRET = re.compile(
    r"(?:/home/|/tmp/|/var/|/usr/|/etc/|[A-Za-z]:[/\\]|\b(?:secret|password|credential|token|api_key|private_key)\b)",
    re.IGNORECASE,
)
_SAFE_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}\Z")
_METADATA_KEYS = frozenset({
    "id", "run_id", "source_id", "call_id", "tool_call_id", "doi", "url", "uri",
    "pub_no", "publication_number", "year", "created_at", "updated_at",
    "timestamp", "date", "title", "key", "source_ref", "route_hint", "log",
})

_ISO_DATE_PATTERN = re.compile(
    r"\b\d{4}[-/]\d{2}(?:[-/]\d{2})?(?:[T\s]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?\b"
)

_MONTH = (r"(?:[Gg]ennaio|[Ff]ebbraio|[Mm]arzo|[Aa]prile|[Mm]aggio|[Gg]iugno|[Ll]uglio|[Aa]gosto|[Ss]ettembre|[Oo]ttobre|"
          r"[Nn]ovembre|[Dd]icembre|January|February|March|April|May|June|July|August|September|October|November|December)")

_YEAR_CITATION_PATTERN = re.compile(
    r"(?:\((?:[A-Za-z\s.,]+)?(?:19|20)\d{2}\)|\b(?:in|year|since|dated|published)\s+(?:19|20)\d{2}\b)",
    re.IGNORECASE,
)

_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
_DAY_AND_MONTH_PATTERN = re.compile(  # "26–28 dicembre", "dal 3 al 5 maggio 2026", "December 28"
    rf"\b{_DAY}(?:\s*(?:[-–—/,]|al|e|to|and)\s*{_DAY})*\s+(?:di\s+|of\s+)?{_MONTH}(?:\s+(?:19|20)\d{{2}})?\b"
    rf"|\b{_MONTH}\s+{_DAY}(?:\s*[-–—]\s*{_DAY})?(?:,?\s+(?:19|20)\d{{2}})?\b(?![.,]\d)")

_CODE_PATTERN = re.compile(  # a revision or a hash, and the number of a standard
    r"\b(?=[0-9a-f]*[a-f])(?=[0-9a-f]*\d)[0-9a-f]{8,}\b|\b(?:ISO|EN|UNI|DIN|ASTM|ASME|IEC|NFPA|API)(?:[ -]+[A-Z]{1,4})*[ -]*\d[\d.:-]*")
_LINK_PATTERN = re.compile(r"https?://[^\s)>\]|]+|\bdoi:\s*[^\s|]+|\b10\.\d{4,9}/[^\s)>\]|]+", re.IGNORECASE)
_FORMULA_MARKS = (  # how formulas write a number, and how prose does
    (re.compile(r"\{,\}"), ","),
    (re.compile(r"\\+[,;:!]|\\ |~|\u200a|&(?:nbsp|thinsp);"), "\u202f"),
    (re.compile(r"\\(?:cdot|times)(?![A-Za-z])\s*"), "×"),
    (re.compile(r"\^\{\s*([-+−]?\d+)\s*\}"), r"^\1"),
    (re.compile(r"(?<![\d.,])(?<!DN )(?<!PN )(\d{1,3})((?:[ \u00a0\u2009\u202f]\d{3})+)(?![\d])"),
     lambda m: m[1] + re.sub(r"\s", "", m[2])),
    (re.compile(r"(?<![\d.,])\d{1,3}(?:(?:\.\d{3}){2,}|(?:,\d{3}){2,})(?![\d])"), lambda m: re.sub(r"[.,]", "", m[0])),
)
_SAID_LESS = re.compile(r"\b(?:in meno|inferior|più bass|riduzion|ridott|cal[oai]\b|diminu|perdit|less|lower|below|drop|decreas|reduc|loss)",
                        re.IGNORECASE)
_HUNDREDTHS = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:%|cm\b)")
_EXPONENT_PATTERN = re.compile(r"\^[-+−]?\d+")
_THOUSANDS = re.compile(r"\d{1,3}(?:[.,]\d{3})+")

_HEADING_LINE_PATTERN = re.compile(r"^\s*#{1,6}\s+.*$", re.MULTILINE)
_LIST_INDEX_PATTERN = re.compile(r"^\s*(\d+(?:\.\d+)?)(?:[\.\)]\s+)", re.MULTILINE)


@dataclass(frozen=True)
class NumericEvidence:
    value: float
    source_ref: str
    tool_name: str
    tool_call_id: str
    route_hint: str | None = None
    own_constants: tuple[str, ...] = ()


def _number_literals(text: str) -> list[tuple[str, float]]:
    literals: list[tuple[str, float]] = []
    tree = ast.parse(text)
    numeric_nodes = sorted(
        (node for node in ast.walk(tree) if isinstance(node, ast.Constant)),
        key=lambda node: (node.lineno, node.col_offset),
    )
    for node in numeric_nodes:
        numeric_value = node.value
        if isinstance(numeric_value, bool) or not isinstance(numeric_value, (int, float)):
            continue
        raw = ast.get_source_segment(text, node)
        if raw is None:
            continue
        parsed = number_tokens(raw)
        try:
            value = parsed[0] if len(parsed) == 1 and _same_number(parsed[0], float(numeric_value)) else float(numeric_value)
        except (OverflowError, ValueError):
            continue
        if math.isfinite(value):
            literals.append((raw, value))
    return literals


def _is_exempt_own_constant(value: float) -> bool:
    if not math.isfinite(value):
        return True
    absolute = abs(value)
    if absolute.is_integer() and absolute <= 10:
        return True
    if absolute in _IGNORED_OWN_CONSTANTS:
        return True
    if absolute == 0:
        return False
    exponent = round(math.log10(absolute))
    return math.isclose(absolute, 10.0**exponent, rel_tol=1e-12, abs_tol=0.0)


_ANSWER_LABEL = re.compile(r"\s*(?:Answer|Risposta)\s*:\s*", re.IGNORECASE)


def _is_plain_number(text: str) -> bool:
    try:
        return math.isfinite(float(text))
    except ValueError:
        return False


def own_script_constants(
    code: str,
    evidence_ledger: Sequence[NumericEvidence],
) -> tuple[str, ...]:
    """Return non-trivial script literals the model chose by itself: not in the prompt nor in an earlier
    result, in any unit."""
    constants: list[str] = []
    seen: set[float] = set()
    for raw, value in _number_literals(code):
        if _is_exempt_own_constant(value) or value in seen:
            continue
        if any(_same_in_a_unit(value, evidence.value) for evidence in evidence_ledger):
            continue
        seen.add(value)
        constants.append(raw[:MAX_RAW_LEN])
    return tuple(constants)


def extract_prompt_numeric_evidence(prompt: str) -> list[NumericEvidence]:
    """Treat numeric values in the assembled user/context prompt as supplied evidence."""
    values = [*_all_numbers(prompt), *(value / 100 for share in _HUNDREDTHS.findall(prompt) for value in number_tokens(share))]
    return [
        NumericEvidence(
            value=value,
            source_ref="prompt",
            tool_name="prompt",
            tool_call_id="prompt",
        )
        for value in values
    ]


def _is_read_tool(tool_name: str) -> bool:
    return normalize_tool_name(tool_name) in _READ_TOOL_NAMES


def _has_missing_data_phrase(answer_text: str) -> bool:
    text = answer_text.casefold()
    return any(phrase in text for phrase in (*MISSING_DATA_PHRASES_EN, *MISSING_DATA_PHRASES_IT))


def _digits(raw: str) -> tuple[str, str]:
    """The significant digits a number shows, and the same without the zeros that may only fill its places."""
    digits = re.sub(r"\D", "", re.split(r"[×x·eE]", raw, maxsplit=1)[0]).lstrip("0")
    return digits, digits if re.search(r"[.,]", raw) else digits.rstrip("0")


def _plain(text: str) -> str:
    """The text with its numbers written the plain way."""
    for pattern, written in _FORMULA_MARKS:
        text = pattern.sub(written, text)
    return text


def _all_numbers(text: str) -> list[float]:
    """The numbers of a source, read both as they stand and the plain way."""
    values = number_tokens(text)
    plain = _plain(text)
    return values if plain == text else [*values, *number_tokens(plain)]


def _same_in_a_unit(value: float, known: float) -> bool:
    return any(_same_number(value, known * scale) for scale in (1.0, *_UNIT_SCALES))


class _Known:
    """The known numbers in order of size: an answer is compared with the few near its own, not with every one."""

    def __init__(self, ledger: Sequence[NumericEvidence]) -> None:
        ordered = sorted((evidence.value, place) for place, evidence in enumerate(ledger) if math.isfinite(evidence.value))
        self.ledger, self.values, self.places = ledger, [value for value, _ in ordered], [place for _, place in ordered]

    def near(self, value: float, scales: Sequence[float] = (1.0, *_UNIT_SCALES)) -> list[NumericEvidence]:
        """In the order of the ledger: all those that rounding, or a larger or smaller unit, may turn into this value."""
        places: set[int] = set()
        for scale in scales:
            low, high = sorted((value / scale / (1 + 2 * MAX_SHOWN_ROUNDING), value / scale * (1 + 2 * MAX_SHOWN_ROUNDING)))
            places.update(self.places[bisect_left(self.values, low):bisect_right(self.values, high)])
        return [self.ledger[place] for place in sorted(places)]


def _states(raw: str, value: float, known: float, *, other_units: bool = True,
            rounding: float = MAX_SHOWN_ROUNDING) -> bool:
    """Whether a number is a known one as shown: rounded to the digits written, or in a larger or smaller unit."""
    if not value or not known or not math.isfinite(known):
        return value == known
    if (value < 0) != (known < 0):
        return False
    shown, sure = _digits(raw)
    for size in {len(shown), len(sure)} - {0}:
        rounded = float(f"{known:.{min(size, 17) - 1}e}")
        if abs(rounded - known) > rounding * abs(known):
            continue
        precise = size > 2 or re.search(r"[×x·]\s*10", raw)
        scales = () if not other_units or size < 2 and not precise else _UNIT_SCALES if precise else _UNIT_SCALES[:2]
        if any(math.isclose(value, rounded * scale, rel_tol=1e-9) for scale in (1.0, *scales)):
            return True
    return False


def _readings(raw: str, value: float) -> list[tuple[str, float]]:
    """`1.450` is one and a half in one language and over a thousand in another."""
    if _THOUSANDS.fullmatch(raw):
        joined = re.sub(r"[.,]", "", raw)
        return [(raw, value), (joined, float(joined))]
    return [(raw, value)]


def pre_answer_findings(
    answer_text: str,
    evidence_ledger: Sequence[NumericEvidence],
    tool_outcomes: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Numbers with no source, values a calculation assumed without the answer saying so, and reads that failed."""
    findings: list[dict[str, Any]] = []
    seen: set[str] = set()
    plain = _plain(answer_text)
    stated = [reading for number in extract_assistant_numbers(answer_text) for reading in _readings(*number)]
    assumed = {constant: float(constant) for evidence in evidence_ledger for constant in evidence.own_constants
               if _is_plain_number(constant)}

    def common(raw: str, value: float) -> bool:
        return any(_states(raw, value, known, other_units=False, rounding=0.01) for known in _COMMON_KNOWLEDGE)

    def around(words: re.Pattern[str], raw: str, before: int, after: int) -> bool:
        return any(words.search(plain[max(0, found.start() - before):found.end() + after])
                   for found in re.finditer(re.escape(raw), plain))

    def called_assumption(raw: str) -> bool:
        """The words around the number say that it was chosen."""
        return around(_CALLED_ASSUMPTION, raw, 80, 60)

    def told(constant: str) -> bool:
        value = assumed[constant]
        return common(constant, value) or value in _FORMULA_COEFFICIENTS or any(
            _states(raw, number, value) for raw, number in stated)

    known_numbers = _Known(evidence_ledger)
    for number in extract_assistant_numbers(answer_text):
        raw = number[0]
        if raw in seen or _is_exempt_own_constant(number[1]):
            continue
        seen.add(raw)
        readings = _readings(*number)
        if number[1] > 0 and around(_SAID_LESS, raw, 30, 30):  # "2,4% in meno" shows a result of -2.4
            readings = [*readings, *((shown, -value) for shown, value in readings)]
        matches = [evidence for shown, value in readings for evidence in known_numbers.near(value)
                   if _states(shown, value, evidence.value)]
        if any(common(*reading) for reading in readings):
            continue
        if any(_states(shown, value, own) for shown, value in readings for own in assumed.values()) and all(
                evidence.own_constants for evidence in matches):
            if not called_assumption(raw):
                findings.append({"kind": "own_choice", "raw": raw})
        elif not matches:
            findings.append({"kind": "untraced_number", "raw": raw})
        elif all(evidence.own_constants for evidence in matches):
            silent = [constant for constant in dict.fromkeys(
                constant for evidence in matches for constant in evidence.own_constants
            ) if constant in assumed and constant not in seen and not told(constant)]
            if silent:
                seen.update(silent)
                findings.append({"kind": "own_constant_calculation", "raw": raw,
                                 "own_constants": silent})

    if _has_missing_data_phrase(answer_text):
        outcomes = [item for item in tool_outcomes if isinstance(item, dict)]
        succeeded_tools = {
            normalize_tool_name(str(item.get("tool_name", "")))
            for item in outcomes
            if item.get("status") == "succeeded"
        }
        for item in outcomes:
            tool_name = item.get("tool_name")
            status = item.get("status")
            if (
                not isinstance(tool_name, str)
                or not _is_read_tool(tool_name)
                or status not in {"refused", "failed"}
                or normalize_tool_name(tool_name) in succeeded_tools
            ):
                continue
            error_code = item.get("error_code")
            safe_error_code = (
                re.sub(r"[^A-Za-z0-9_-]", "", error_code)[:48]
                if isinstance(error_code, str) else "unknown"
            ) or "unknown"
            findings.append({
                "kind": "refused_read",
                "tool_name": normalize_tool_name(tool_name)[:MAX_TOOL_NAME_LEN],
                "error_code": safe_error_code,
            })
    return findings


def pre_answer_repair_items(findings: Sequence[dict[str, Any]]) -> list[str]:
    """Render bounded, value-free tool refusal details and raw flagged numbers."""
    items: list[str] = []
    for finding in findings:
        if finding.get("kind") == "refused_read":
            tool_name = finding.get("tool_name")
            error_code = finding.get("error_code")
            if isinstance(tool_name, str) and isinstance(error_code, str):
                safe_tool = re.sub(r"[^A-Za-z0-9_.-]", "", tool_name)[:MAX_TOOL_NAME_LEN]
                safe_error = re.sub(r"[^A-Za-z0-9_-]", "", error_code)[:48]
                if safe_tool:
                    items.append(f"refused {safe_tool} ({safe_error or 'unknown'})")
        else:
            raw = finding.get("raw")
            if isinstance(raw, str):
                assumed = finding.get("own_constants")
                doubt = (f"calculated with values the answer does not mention ({', '.join(assumed)})" if assumed else
                         "your own choice; say that it is an assumption" if finding.get("kind") == "own_choice" else
                         "not in the prompt nor in a tool result")
                items.append(f"{raw[:MAX_RAW_LEN]}: {doubt}")
    return items


def pre_answer_repair_message(items: Sequence[str]) -> str:
    bounded = list(items)
    return f"{PRE_ANSWER_REPAIR_REQUEST}\n" + "\n".join(f"- {item}" for item in bounded)


def corrected_answer(draft: str, reply: str) -> str:
    """The draft with the changes the model asked for. Only a reply that says it is a new answer takes its place."""
    changes = []
    for line in reply.splitlines():
        old, arrow, new = re.sub(r"^(?:[-*•]|\d+[.)])\s+", "", _ANSWER_LABEL.sub("", line).strip()).partition("=>")
        if arrow and _unquoted(old) and _unquoted(new):
            changes.append((_unquoted(old), _unquoted(new)))
    for old, new in changes:
        # Not inside a longer number: `5 L/s` is not part of `15 L/s`.
        start = r"(?<![\d.,])" if old[0].isdigit() else ""
        end = r"(?![.,]?\d)" if old[-1].isdigit() else ""
        draft = re.sub(start + re.escape(old) + end, lambda _, new=new: new, draft)  # type: ignore[misc]
    if changes or not _ANSWER_LABEL.match(reply):
        return draft
    words = _ANSWER_LABEL.sub("", reply).strip()
    return draft if not words or re.match(r"\W*(?:ok\b|no changes?\b|nessuna modifica)", words, re.IGNORECASE) else reply


def _unquoted(words: str) -> str:
    words = words.strip()
    pairs = ('""', "``", "“”", "«»", "<>")
    return words[1:-1] if len(words) > 1 and words[0] + words[-1] in pairs else words


def normalize_tool_name(tool_name: str) -> str:
    """Normalize tool names by stripping MCP prefixes."""
    if tool_name.startswith("mcp__jarvis__"):
        return tool_name[len("mcp__jarvis__") :]
    return tool_name


def _is_safe_string(val: str) -> bool:
    """Check if string is safe to use in a source ref (no secrets, no paths)."""
    if not isinstance(val, str) or not _SAFE_REF.fullmatch(val):
        return False
    if _FORBIDDEN_PATH_OR_SECRET.search(val):
        return False
    return True


def derive_source_ref_and_route(
    tool_name: str,
    call_id: str,
    arguments: dict[str, Any] | None = None,
    item_context: dict[str, Any] | None = None,
) -> tuple[str, str | None]:
    """Derive safe source_ref and route_hint for a tool call or sub-item."""
    norm_name = normalize_tool_name(tool_name)
    call_id = call_id if _is_safe_string(call_id) else "unknown"
    args = arguments or {}
    ctx = item_context or {}

    # Bench tools -> /runs
    if norm_name in {"jarvis_bench_run", "jarvis_bench_read", "bench_run", "bench_read"}:
        run_id = ctx.get("run_id") or args.get("run_id") or args.get("run_id_a") or ctx.get("id")
        if isinstance(run_id, str) and _is_safe_string(run_id):
            return f"bench:{run_id}"[:MAX_SOURCE_REF_LEN], "/runs"
        return f"bench:{call_id}"[:MAX_SOURCE_REF_LEN], "/runs"

    # Literature / Paper tools -> /memory/literature
    if norm_name in {"jarvis_paper_search", "paper_search", "jarvis_paper_pdf_read", "paper_pdf_read"}:
        doi = ctx.get("doi") or args.get("doi")
        if isinstance(doi, str) and _is_safe_string(doi):
            return f"doi:{doi}"[:MAX_SOURCE_REF_LEN], "/memory/literature"
        source_id = ctx.get("source_id") or args.get("source_id") or ctx.get("id")
        if isinstance(source_id, str) and _is_safe_string(source_id):
            return f"literature:{source_id}"[:MAX_SOURCE_REF_LEN], "/memory/literature"
        return f"tool:{call_id}"[:MAX_SOURCE_REF_LEN], "/memory/literature"

    # Patent tools -> /memory/literature
    if norm_name in {"jarvis_patent_read", "patent_read"}:
        pub_no = (
            ctx.get("pub_no")
            or ctx.get("publication_number")
            or args.get("pub_no")
            or args.get("publication_number")
        )
        if isinstance(pub_no, str) and _is_safe_string(pub_no):
            return f"patent:{pub_no}"[:MAX_SOURCE_REF_LEN], "/memory/literature"
        return f"patent:{call_id}"[:MAX_SOURCE_REF_LEN], "/memory/literature"

    # Knowledge read tools
    if norm_name in {"jarvis_knowledge_read", "knowledge_read"}:
        view = args.get("view") or ctx.get("view")
        source_id = ctx.get("source_id") or args.get("source_id")
        if isinstance(source_id, str) and _is_safe_string(source_id):
            return f"literature:{source_id}"[:MAX_SOURCE_REF_LEN], "/memory/literature"
        if view in {"literature_sources", "literature_data"}:
            return f"literature:{call_id}"[:MAX_SOURCE_REF_LEN], "/memory/literature"
        # other knowledge views -> /memory/search
        safe_view = view if isinstance(view, str) and _is_safe_string(view) else call_id
        return f"knowledge:{safe_view}"[:MAX_SOURCE_REF_LEN], "/memory/search"

    # Turn plan
    if norm_name in {"jarvis_turn_plan", "turn_plan"}:
        sref = ctx.get("source_ref")
        if isinstance(sref, str) and _is_safe_string(sref):
            route = (
                "/runs"
                if sref.startswith("bench:")
                else "/memory/literature"
                if sref.startswith(("doi:", "literature:", "patent:"))
                else None
            )
            return sref[:MAX_SOURCE_REF_LEN], route
        return f"tool:{call_id}"[:MAX_SOURCE_REF_LEN], None

    # Context preview / retrieval query -> /memory/search
    if norm_name in {
        "jarvis_context_preview",
        "context_preview",
        "jarvis_retrieval_query",
        "retrieval_query",
    }:
        return f"tool:{call_id}"[:MAX_SOURCE_REF_LEN], "/memory/search"

    # Economics tools -> /design/project
    if norm_name in {"jarvis_economics_read", "jarvis_economics_act"}:
        return f"economics:{call_id}"[:MAX_SOURCE_REF_LEN], "/design/project"

    # Materials tools -> /design/project
    if norm_name in {"jarvis_materials_read", "jarvis_materials_act"}:
        return f"materials:{call_id}"[:MAX_SOURCE_REF_LEN], "/design/project"

    # Generic CFD tools -> /design/project
    if norm_name in {"jarvis_generic_cfd_read", "jarvis_generic_cfd_act"}:
        return f"generic_cfd:{call_id}"[:MAX_SOURCE_REF_LEN], "/design/project"
    if norm_name == "jarvis_design_datasheet_read":
        return f"design_datasheet:{call_id}"[:MAX_SOURCE_REF_LEN], "/design/project"

    # Structural screening tool -> /design/project
    if norm_name == "jarvis_structural_screening_read":
        return f"structural_screening:{call_id}"[:MAX_SOURCE_REF_LEN], "/design/project"

    # Static FEM tools -> /design/project
    if norm_name in {"jarvis_freecad_fem_read", "jarvis_freecad_fem_act"}:
        return f"freecad_fem:{call_id}"[:MAX_SOURCE_REF_LEN], "/design/project"

    # Records tools -> /development/roadmap/timeline
    if norm_name in {"jarvis_records_read", "jarvis_records_act"}:
        return f"records:{call_id}"[:MAX_SOURCE_REF_LEN], "/development/roadmap/timeline"

    # FreeCAD spreadsheet tools -> /design/bluecad
    if norm_name in {"jarvis_freecad_params_read", "jarvis_freecad_params_act"}:
        return f"freecad:{call_id}"[:MAX_SOURCE_REF_LEN], "/design/bluecad"

    # Default fallback
    return f"tool:{call_id}"[:MAX_SOURCE_REF_LEN], None


def extract_tool_numeric_evidence(
    *,
    tool_name: str,
    call_id: str,
    arguments: dict[str, Any] | None = None,
    result: Any = None,
) -> list[NumericEvidence]:
    """Extract bounded numeric tokens from a succeeded tool result into evidence entries."""
    if result is None:
        return []

    norm_name = normalize_tool_name(tool_name)
    if not norm_name.startswith("jarvis_") and f"jarvis_{norm_name}" not in _READ_TOOL_NAMES | {"jarvis_bench_run", "jarvis_turn_plan"}:
        return []

    evidence: list[NumericEvidence] = []
    default_ref, default_route = derive_source_ref_and_route(norm_name, call_id, arguments)

    # 1. Special handling for turn plan findings
    if norm_name in {"jarvis_turn_plan", "turn_plan"} and isinstance(result, dict):
        findings = result.get("findings")
        if isinstance(findings, list):
            for finding in findings:
                if not isinstance(finding, dict):
                    continue
                f_sref, f_route = derive_source_ref_and_route(norm_name, call_id, arguments, finding)
                val = finding.get("value")
                if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
                    evidence.append(
                        NumericEvidence(
                            value=float(val),
                            source_ref=f_sref,
                            tool_name=norm_name[:MAX_TOOL_NAME_LEN],
                            tool_call_id=call_id,
                            route_hint=f_route,
                        )
                    )
                elif isinstance(val, str):
                    for tok in number_tokens(val):
                        evidence.append(
                            NumericEvidence(
                                value=tok,
                                source_ref=f_sref,
                                tool_name=norm_name[:MAX_TOOL_NAME_LEN],
                                tool_call_id=call_id,
                                route_hint=f_route,
                            )
                        )

    # 2. General recursive walker for other structures
    def walk(obj: Any, current_ref: str, current_route: str | None) -> None:
        if isinstance(obj, dict):
            # Check for item-specific identifier
            item_ref, item_route = derive_source_ref_and_route(norm_name, call_id, arguments, obj)
            effective_ref = item_ref if item_ref != f"tool:{call_id}" else current_ref
            effective_route = item_route or current_route

            for k, v in obj.items():
                k_lower = str(k).lower()
                # Skip secret or forbidden keys
                if k_lower in _METADATA_KEYS or any(
                    bad in k_lower for bad in ("password", "secret", "token", "credential", "private_key", "path")
                ):
                    continue
                walk(v, effective_ref, effective_route)

        elif isinstance(obj, (list, tuple)):
            for item in obj:
                walk(item, current_ref, current_route)

        elif isinstance(obj, (int, float)) and not isinstance(obj, bool) and math.isfinite(obj):
            evidence.append(
                NumericEvidence(
                    value=float(obj),
                    source_ref=current_ref[:MAX_SOURCE_REF_LEN],
                    tool_name=norm_name[:MAX_TOOL_NAME_LEN],
                    tool_call_id=call_id,
                    route_hint=current_route[:MAX_ROUTE_HINT_LEN] if current_route else None,
                )
            )

        elif isinstance(obj, str):
            # Only values are kept, never the words: a path in a long result must not hide the numbers around it.
            for tok in _all_numbers(_FORBIDDEN_PATH_OR_SECRET.sub(" ", obj)):
                evidence.append(
                    NumericEvidence(
                        value=tok,
                        source_ref=current_ref[:MAX_SOURCE_REF_LEN],
                        tool_name=norm_name[:MAX_TOOL_NAME_LEN],
                        tool_call_id=call_id,
                        route_hint=current_route[:MAX_ROUTE_HINT_LEN] if current_route else None,
                    )
                )

    walk(result, default_ref, default_route)
    return evidence


def extract_assistant_numbers(text: str) -> list[tuple[str, float]]:
    """Extract numeric values from assistant prose, skipping trivial structural tokens."""
    if not text:
        return []

    text = _plain(text)

    # Identify spans to skip:
    skip_spans: list[tuple[int, int]] = []

    # 1. Markdown headings
    for match in _HEADING_LINE_PATTERN.finditer(text):
        skip_spans.append((match.start(), match.end()))

    # 2. List indices (e.g. "1. ", "2) ", "1.1 ")
    for match in _LIST_INDEX_PATTERN.finditer(text):
        # Only the numeric index part should be skipped as a structural token
        skip_spans.append((match.start(1), match.end(1)))

    # 3. ISO dates/timestamps
    for match in _ISO_DATE_PATTERN.finditer(text):
        skip_spans.append((match.start(), match.end()))

    # 4. Citations and standalone years in date context
    for match in (*_YEAR_CITATION_PATTERN.finditer(text), *_DAY_AND_MONTH_PATTERN.finditer(text)):
        skip_spans.append((match.start(), match.end()))

    # 5. Codes, addresses, and the powers of a unit or of a variable
    for match in (*_CODE_PATTERN.finditer(text), *_LINK_PATTERN.finditer(text)):
        skip_spans.append((match.start(), match.end()))
    powers = [(match.start(), match.end()) for match in _EXPONENT_PATTERN.finditer(text)]

    def is_skipped(start: int, end: int) -> bool:
        if any(p_start <= start and end <= p_end for p_start, p_end in powers):
            return True
        for s_start, s_end in skip_spans:
            if not (end <= s_start or start >= s_end):
                return True
        return False

    candidates: list[tuple[str, float]] = []
    for match in _NUMBER_TOKEN.finditer(text):
        start, end = match.start(), match.end()
        if is_skipped(start, end):
            continue
        raw = match.group(0)
        parsed = number_tokens(raw)
        if parsed:
            candidates.append((raw, parsed[0]))

    return candidates


def match_number(
    raw: str,
    value: float,
    evidence_ledger: Sequence[NumericEvidence],
) -> tuple[Literal["verified", "unverified"], NumericEvidence | None]:
    """Match an extracted number against the turn's numeric evidence ledger.

    Prefer exact matches using `_same_number`. When not exact, allow bounded
    rounding tolerance up to 1% relative when the evidence value rounds to the
    displayed precision.
    """
    # 1. Exact match pass
    for ev in evidence_ledger:
        if not math.isfinite(ev.value):
            continue
        if _same_number(value, ev.value):
            return "verified", ev

    # 2. Bounded rounding tolerance up to 1% relative
    best_ev: NumericEvidence | None = None
    best_rel_err: float = float("inf")

    cleaned = raw.replace(",", ".")
    if "." in cleaned and "e" not in cleaned.lower() and "×" not in cleaned:
        decimals = len(cleaned.split(".", 1)[1])
    else:
        decimals = 0

    for ev in evidence_ledger:
        if not math.isfinite(ev.value):
            continue
        rounded_ev = round(ev.value, decimals)
        if _same_number(rounded_ev, value):
            if ev.value == 0:
                rel_err = abs(value - ev.value)
            else:
                rel_err = abs(value - ev.value) / abs(ev.value)
            if rel_err <= RELATIVE_ROUNDING_TOLERANCE + 1e-9:
                if rel_err < best_rel_err:
                    best_rel_err = rel_err
                    best_ev = ev

    if best_ev is not None:
        return "verified", best_ev

    return "unverified", None


def compute_number_provenance(
    assistant_text: str | None,
    evidence_ledger: Sequence[NumericEvidence],
    *,
    interaction_id: str,
    workspace_id: str,
) -> dict[str, Any]:
    """Deterministic answer checker: produce the bounded hermes.number_provenance payload."""
    if not assistant_text:
        return {
            "interaction_id": interaction_id,
            "workspace_id": workspace_id,
            "verified_count": 0,
            "unverified_count": 0,
            "entries": [],
        }

    raw_candidates = extract_assistant_numbers(assistant_text)
    entries: list[dict[str, Any]] = []

    known_numbers = _Known(evidence_ledger)
    for raw, value in raw_candidates:
        status, ev = match_number(raw, value, known_numbers.near(value, (1.0,)))
        if ev is None:
            ev = next((known for reading in _readings(raw, value) for known in known_numbers.near(reading[1])
                       if _states(*reading, known.value)), None)
            status = "verified" if ev is not None else status
        entry: dict[str, Any] = {
            "raw": raw[:MAX_RAW_LEN],
            "value": value,
            "status": status,
        }
        if status == "verified" and ev is not None:
            if ev.source_ref:
                entry["source_ref"] = ev.source_ref[:MAX_SOURCE_REF_LEN]
            if ev.tool_name:
                entry["tool_name"] = ev.tool_name[:MAX_TOOL_NAME_LEN]
            if ev.route_hint:
                entry["route_hint"] = ev.route_hint[:MAX_ROUTE_HINT_LEN]
            if ev.own_constants:
                entry["own_constants"] = [value[:MAX_RAW_LEN] for value in ev.own_constants[:MAX_REPAIR_ITEMS]]

        entries.append(entry)
        if len(entries) >= MAX_ENTRIES:
            break

    verified_count = sum(1 for e in entries if e["status"] == "verified")
    unverified_count = sum(1 for e in entries if e["status"] == "unverified")

    return {
        "interaction_id": interaction_id,
        "workspace_id": workspace_id,
        "verified_count": verified_count,
        "unverified_count": unverified_count,
        "entries": entries,
    }
