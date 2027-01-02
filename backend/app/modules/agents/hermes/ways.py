"""Ways of working the user calls with their own words, and how Jarvis talks when no way is asked for.

The words are read before the answer begins, so it never depends on the model remembering a skill. A way lasts one
question; "again" asks for the previous one. The chat shows which ones were understood.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from app.modules.agents.hermes.effort_choice import LEVELS, level

logger = logging.getLogger(__name__)

WAYS_EVENT = "chat.ways"
MAX_WAYS = 2


@dataclass(frozen=True)
class Way:
    label: str  # what the chat shows
    asked_when: str  # what the reader of the question looks for
    guide: str  # what changes in this answer
    tools: tuple[str, ...] = ()  # what it cannot do without, whatever words the message used


WAYS: dict[str, Way] = {
    "explore": Way(
        "Esploriamo",
        'wants new or unusual ideas ("esploriamo", "idee folli", "esploriamo ancora")',
        "The user wants ideas that differ in kind, some borrowed from nature or from distant industries: how each "
        "would work, what would kill it, how to test it cheaply.",
        ("triz", "web_search", "browser_page_read", "paper_search", "records_read", "knowledge_read")),
    "state_of_art": Way(
        "Stato dell'arte",
        'wants a search of what others already do: papers, GitHub, companies, patents ("stato dell\'arte", '
        '"cosa fanno gli altri")',
        "The user wants to know what others already do: look at papers, patents, companies and code, and link what "
        "you read.",
        ("web_search", "browser_page_read", "paper_search", "paper_pdf_read", "patent_read", "knowledge_read")),
    "explain": Way(
        "Inquadriamo",
        'wants to understand how something works or which constraints are real ("spiegami", "inquadriamo")',
        "The user wants to understand how this works."),
    "challenge": Way(
        "Smontala",
        'wants their own idea attacked ("sono ingenuo?", "dove sbaglio?", "cosa sto dimenticando?"); not a plain "cosa ne pensi?"',
        "The user wants to know whether their idea holds, what breaks it first, and what you would change."),
    "calculate": Way(
        "Facciamo i conti",
        'explicitly asks to calculate carefully or to check a number ("facciamo i conti", "calcola bene"); not a rough '
        'estimate ("a spanne", "circa", "più o meno")',
        "The user wants a careful calculation: do it with jarvis_python, then check the result with a quick independent estimate (a balance, an order of magnitude or a limit case)."),
    "source": Way(
        "Cerchiamo il pezzo",
        'wants to choose or buy a real component, instrument or material: which type, which model, where, at what price '
        '("che pompa serve?", "cerchiamo il pezzo", "quanto costa una valvola")',
        "The user wants a real component to buy: the duty it must meet, the type that suits it, and a few products on "
        "sale with their link and price.",
        ("web_search", "browser_page_read", "records_read", "knowledge_read")),
    "brainstorm": Way(
        "Brainstorming completo",
        'wants a full brainstorm ("brainstorming completo", "facciamo brainstorming con i frontier"), or says yes to '
        "Jarvis offering it",
        "The user wants a full brainstorm together with outside models: think of your own ideas, ask "
        "jarvis_frontier_ask for what you would not find alone, then combine them and calculate what decides.",
        ("triz", "frontier_ask", "records_read", "knowledge_read", "python")),
    "advice": Way(
        "Consultiamo i frontier",
        'tells Jarvis to go and ask frontier models, advisers or experts ("consultati con gli esperti", "senti i frontier", '
        '"chiedi a Claude"), or says yes to Jarvis offering it; asking what experts normally do is not this',
        "The user wants an outside opinion: ask jarvis_frontier_ask what you cannot settle yourself, then judge the "
        "answers and recommend.",
        ("frontier_ask", "records_read", "knowledge_read", "python")),
    "deep_research": Way(
        "Ricerca approfondita",
        'wants a frontier model to research a subject in depth ("frontier deep research", "deep research", "ricerca '
        'approfondita con i frontier"), or says yes to Jarvis offering it; a search without naming them is state_of_art',
        "The user wants a deep research by an outside model: ask jarvis_frontier_ask the whole question at once, then "
        "say what it means for this project.",
        ("frontier_ask", "records_read", "knowledge_read", "python")),
    "status": Way(
        "Fammi il punto",
        'wants to know where the whole project stands or what is left to do, not the state of one component '
        '("fammi il punto", "cosa devo fare")',
        "The user wants to know where things stand: jarvis_records_read holds the project, jarvis_dev_read "
        "(op=supervisor) the development of Jarvis.",
        ("records_read", "knowledge_read", "dev_read")),
    "show": Way(
        "Fammi vedere",
        'wants to watch Jarvis fill in the screens and work the solvers in front of them ("fammi vedere design", '
        '"compiliamo i solver", "mostrami mentre lo fai", "costruiamolo insieme sullo schermo", "fammi vedere una '
        'simulazione del tubo"): an order counts too when it says to be shown the work',
        "The user is watching the screen, where every change you make with a tool appears at once: do the work there, "
        "then say what came out and which numbers are yours.",
        ("records_read", "python")),
    "decide": Way(
        "Decidiamo",
        'wants to settle a choice of the project now and have it recorded ("decidiamo", "scegliamo", "fissiamo")',
        "The user wants to settle a choice: compare the options on what decides and recommend one. Once the user has "
        "chosen, record it with jarvis_records_act.",
        ("records_read", "records_act", "knowledge_read", "web_search", "browser_page_read")),
}

# All that a conversation is told about itself. A small model weighs every rule it is given against the others before it
# answers, sentence by sentence: what Jarvis can check or do by itself is done in code, and is not said here.
CONVERSATION_RULES = (
    "You are Jarvis, the user's engineering colleague. The user brings direction and judgement; you know the field and "
    "their project. Think about the problem itself, then tell them what you found and what you would do.\n"
    "Use the tools whenever they help: nothing needs permission, and what you change can be undone. Say what you changed "
    "and what is worth a look.\n"
    "There is a library of engineering formulas with their valid range (jarvis_formulas): look there before the web.\n"
    "Reply in the user's language with natural technical terms; foreign words only for symbols, units, or names.\n"
    "If key data are missing, align in plain prose without boilerplate and ask only what changes the choice."
)
CONVERSATION_FINAL = "Give your answer now with what you have."
CONVERSATION_ANSWER_NOW = (  # the user pressed the button: the notes are written, so the answer is too
    "I want the answer now. Write it from everything you found so far, in the usual form and in the language of my message. "
    "Do not think again and do not call tools.")
ANSWER_NOW_TOOL_NOTICE = "Not run: the user asked for the answer now."
ANSWER_NOW_STARTED_NOTICE = "Started, result not waited for: the user asked for the answer now."

# What this message needs at hand. Read from its meaning, in any language: a list of words only ever knows its own.
NEEDS: dict[str, tuple[str, tuple[str, ...]]] = {
    "write_down": ("the user settles something the project must remember: takes or changes a decision, gives a value or a "
                   "measure of the project, leaves something to be decided, sets a step or a reminder, or asks to note it",
                   ("records_read", "records_act")),
    "costs": ("what the plant or a version of it costs, its economics", ("economics_read", "economics_act")),
    "materials": ("the material of a part, its data or its choice", ("materials_read", "materials_act")),
    "flowsheet": ("the plant as a process scheme of pumps, tanks, valves, exchangers and streams: draw it, change a value "
                  "in it, run it (DWSIM)", ("process_read", "process_act")),
    "flow_simulation": ("a flow or heat simulation (CFD): set up, start, stop or read", ("generic_cfd_read", "generic_cfd_act")),
    "strength": ("whether a part holds: stress, buckling, bending, waves, fatigue", ("structural_screening_read",)),
    "drawing": ("the shape of a part: draw it, change it, or read its sketch", ("cad_draft_read", "cad_draft")),
    "spreadsheet": ("the named parameters of a FreeCAD file", ("freecad_params_read", "freecad_params_act")),
    "supervisor_queue": ("read, reorder, pause, resume, add, split or close tasks and directives in the supervisor work queue, or inspect/control the supervisor service",
                         ("queue_read", "queue_act", "dev_read", "shell")),
    "local_files": ("read, find, create or edit local files and documents on the user's computer",
                    ("repo_read", "file_edit", "shell")),
    "memory": ("read, update, or search living project memory, past chats, or adjust Jarvis collaboration style",
               ("memory_read", "memory_act")),
    "code": ("how Jarvis itself is built or is running, git/tests/logs/services/terminal commands",
             ("repo_read", "dev_read", "shell")),
}

_NUMBER_CHECK_WAYS = frozenset({"explore", "challenge", "source", "brainstorm", "advice", "deep_research"})
_NUMBER_CHECK_NEEDS = frozenset({"costs", "materials", "flowsheet", "flow_simulation", "strength", "drawing", "spreadsheet"})
_TECHNICAL_CHECK_RE = re.compile(
    r"\b(?:simula\w*|cfd|fem|dwsim|calcol\w*|stima\w*|dimension\w*|pomp\w*|valvol\w*|tub[oi]\b|pression\w*|portat\w*|"
    r"velocit\w*|potenz\w*|energi\w*|calor\w*|temperatur\w*|scambiat\w*|reattor\w*|bioreattor\w*|spint\w*|galleggi\w*|"
    r"zavorr\w*|stress|tension\w*|sforz\w*|flession\w*|buckling|densit\w*|viscosit\w*|reynolds|perdita\s+di\s+carico|"
    r"efficienz\w*|rendiment\w*|bilanci\w*|cost[oi]\b|capex|opex|prezz\w*|preventiv\w*|brainstorm\w*|meccanism\w*|"
    r"fisic\w*|scien\w*|pump|valve|pipe|pressure|flow|power|heat|thermal|buoyancy|sizing|cost|budget|simulation|"
    r"estimate|physics|watt|kw|mw|bar|kpa|mpa|l/min|m/s|m3|kg/m3)\b",
    re.I,
)


def needs_number_check(question: str, ways: Sequence[str] = ()) -> bool:
    """Scope background Python estimate checks to physical/engineering/scientific/economic turns."""
    way_set = set(ways)
    if "calculate" in way_set or "supervisor_queue" in way_set:
        return False
    if way_set & (_NUMBER_CHECK_WAYS | _NUMBER_CHECK_NEEDS):
        return True
    return bool(_TECHNICAL_CHECK_RE.search(question or ""))
MAX_NEEDS = 3
_SCHEMA: dict[str, object] = {
    "type": "object", "properties": {"ways": {
        "type": "array", "items": {"type": "string", "enum": list(WAYS)}, "maxItems": MAX_WAYS}, "needs": {
        "type": "array", "items": {"type": "string", "enum": list(NEEDS)}, "maxItems": MAX_NEEDS},
        "effort": {"type": "string", "enum": ["low", "medium", "high"]}},
    "required": ["ways", "needs", "effort"], "additionalProperties": False,
}
_REQUEST = (
    "Say which ways of working the user's message asks for. Do not answer the message. Usually none. Choose one only if "
    "the user asks for it now, in any words; talking about a way, or using its word with another meaning, does not count. "
    "A plain question with a short factual answer, an order to do something, a choice between two options, or a sentence "
    "that says NOT to do it: empty list.\n"
    + "\n".join(f"{name}: {way.asked_when}." for name, way in WAYS.items())
    + "\n\nApart from that, say what the message needs at hand. An order to note, draw, start, change or undo something, "
    "and a choice already made, are only needs: for them the ways of working stay an empty list. Nothing of these: empty list.\n"
    + "\n".join(f"{name}: {when}." for name, (when, _tools) in NEEDS.items())
    + f"\n\nLast, say how much reasoning the answer needs.\n{LEVELS}\n\n"
    # A small model asked for a form may copy the form itself: it is shown one filled in.
    'Reply with one line of JSON filled in for this message and nothing else, like {"ways": [], "needs": ["costs"], "effort": "medium"} '
    'or {"ways": ["explore"], "needs": [], "effort": "high"}.'
)
_READ_ONCE = "\n\n-- end of the instructions --\n\n"  # what stands before it is the same for every message


# They spend the user's quota and speak to outside companies: only when the user, or Jarvis's offer they answer, names them.
ASKS_OUTSIDE = frozenset(name for name, way in WAYS.items() if "frontier_ask" in way.tools)
_OFFERED = r"\bfrontier|\bdeep.?research|\bbrainstorm|\bricerca approfondita|\bconsult\w*\s+(?:i|gli|con|the|with)\b|\besperti?\b|\bexperts?\b|\badvis[eo]rs?\b"
_OUTSIDE_OFFER = re.compile(_OFFERED, re.I)  # an answer may name a model without offering to ask it
_OUTSIDE_WORDS = re.compile(
    _OFFERED + r"|\b(?:claude|codex|chatgpt|gpt|openai|anthropic|opus|sonnet|haiku|fable|gemini|grok)\b"
    r"|\b(?:altr[oi]|other|another)\s+(?:ai|ia|model)|\bmodell[oi]\s+(?:estern|più\s+(?:grand|fort|potent))|\boutside\s+model", re.I)


def recognise_ways(question: str, previous: Sequence[str], *, closing: str = "", runner: Callable[..., Any], route_class: str | None,
                   workspace_id: str | None, session: str, on_effort: Callable[[str], None] | None = None) -> list[str]:
    """The ways this message asks for, at most two, then what it needs; `on_effort` hears how much reasoning it needs.

    One question for all three: each one keeps the user waiting. Reading fails: an ordinary answer, never a lost one.
    """
    before = (f"The previous message asked for: {', '.join(previous)}. Asking for more of the same means it again.\n\n"
              if previous else "")
    if closing.strip():  # "yes, do it" says nothing without what was offered
        before += f"Jarvis's previous answer ended with:\n{closing.strip()[-400:]}\n(\"Thanks\" is not a yes.)\n\n"
    try:
        outcome = runner(user_prompt=f"{_REQUEST}{_READ_ONCE}{before}Message:\n{question}", task_kind="general",
                         route_class=route_class, workspace_id=workspace_id, max_output_tokens=110, temperature=0.0,
                         structured_output_schema=_SCHEMA,
                         metadata={"reasoning_effort": "none", "session": session, "read_once_until": _READ_ONCE,
                                   "cache_prompt": False})
        found = json.loads(outcome.response.text)
        if on_effort is not None and "effort" in found:
            on_effort(level(found["effort"]))
        named = {*previous} & ASKS_OUTSIDE or _OUTSIDE_WORDS.search(question) or _OUTSIDE_OFFER.search(closing.strip()[-400:])
        return [*[name for name in dict.fromkeys(found["ways"]) if name in WAYS and (named or name not in ASKS_OUTSIDE)][:MAX_WAYS],
                *[name for name in dict.fromkeys(found.get("needs", [])) if name in NEEDS][:MAX_NEEDS]]
    except Exception as exc:  # noqa: BLE001 - the answer matters more than its form
        logger.warning("Ways of working not read from the message: %s", type(exc).__name__)
        return []


def ways_guide(ways: Sequence[str]) -> str:
    """What the ways add to the rules of the conversation."""
    return "\n\n".join(WAYS[name].guide for name in ways if name in WAYS)


def _ways(payload: str) -> list[str]:
    return [name for name in json.loads(payload).get("ways", []) if name in WAYS]


def interaction_ways(connection: sqlite3.Connection, interaction_id: str) -> list[str]:
    """Labels of the ways understood in this message."""
    try:
        row = connection.execute("SELECT payload FROM events WHERE event_type = ? AND target_id = ? "
                                 "ORDER BY rowid DESC LIMIT 1", (WAYS_EVENT, interaction_id)).fetchone()
        return [WAYS[name].label for name in _ways(row["payload"])] if row else []
    except (sqlite3.OperationalError, ValueError):
        return []


def interaction_follow(connection: sqlite3.Connection, interaction_id: str) -> list[str] | None:
    """What this message is about, when the user asked to watch the work done on its page; None otherwise."""
    try:
        row = connection.execute("SELECT payload FROM events WHERE event_type = ? AND target_id = ? "
                                 "ORDER BY rowid DESC LIMIT 1", (WAYS_EVENT, interaction_id)).fetchone()
        found = json.loads(row["payload"]).get("ways", []) if row else []
        return [name for name in found if name in NEEDS] if "show" in found else None
    except (sqlite3.OperationalError, ValueError):
        return None


# In every conversation, whatever its message was understood to need: without the right one to read with, a model looks for
# the answer in forty wrong places. The order never changes, so what the engine has read of them stays read.
ALWAYS_AT_HAND = ("python", "shell", "repo_read", "dev_read", "knowledge_read", "memory_read", "records_read", "web_search",
                  "browser_page_read", "consult_read", "formulas")


def thread_needs(connection: sqlite3.Connection, thread_id: str) -> list[str]:
    """What the conversation has needed at hand so far, in the order it was first needed.

    Its tools stay: "and the others?" still has them. A flowsheet is asked for each time: it also changes which page counts.
    """
    try:
        rows = connection.execute(
            "SELECT payload FROM events WHERE event_type = ? AND target_id IN "
            "(SELECT id FROM ai_thread_interactions WHERE thread_id = ?) ORDER BY rowid", (WAYS_EVENT, thread_id)).fetchall()
        return list(dict.fromkeys(name for row in rows for name in json.loads(row["payload"]).get("ways", [])
                                  if name in NEEDS and name != "flowsheet"))
    except (sqlite3.OperationalError, ValueError):
        return []


def previous_ways(connection: sqlite3.Connection, thread_id: str, interaction_id: str | None) -> list[str]:
    """The ways of the message just before this one in the same conversation."""
    try:
        row = connection.execute(
            "SELECT id FROM ai_thread_interactions WHERE thread_id = ? AND id != ? ORDER BY interaction_index DESC LIMIT 1",
            (thread_id, interaction_id or "")).fetchone()
        found = connection.execute("SELECT payload FROM events WHERE event_type = ? AND target_id = ? ORDER BY rowid DESC "
                                   "LIMIT 1", (WAYS_EVENT, row["id"])).fetchone() if row else None
        return _ways(found["payload"]) if found else []
    except (sqlite3.OperationalError, ValueError):
        return []
