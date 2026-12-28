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
        "The user wants to explore: give several genuinely different ideas, not variants of one. Get at least two from "
        "far away: state the problem without the words of its field, ask who else has it in nature or in a distant "
        "industry, and carry the mechanism back. Attack a constraint that is only a habit. An idea set aside earlier may "
        "return only if its reason no longer holds. For each one: how it works, what would have to be true, a quick "
        "estimate of whether that alone kills it, and the cheapest test. Do not drop an idea because it is strange. "
        "End with a question that opens another direction.",
        ("web_search", "browser_page_read", "paper_search", "records_read", "knowledge_read")),
    "state_of_art": Way(
        "Stato dell'arte",
        'wants a search of what others already do: papers, GitHub, companies, patents ("stato dell\'arte", '
        '"cosa fanno gli altri")',
        "The user wants to know what others already do: search before answering, with the paper, patent and web tools, in "
        "more than one of them. Look for who does it seriously, what they reached in numbers, what failed and why, and "
        "what can be taken as it is. Name only sources you opened in this conversation, with their link; keep what you "
        "remember apart and say it is from memory. If a search fails, say so.",
        ("web_search", "browser_page_read", "paper_search", "paper_pdf_read", "patent_read", "knowledge_read")),
    "explain": Way(
        "Inquadriamo",
        'wants to understand how something works or which constraints are real ("spiegami", "inquadriamo")',
        "The user wants to understand how this works. Start from the mechanism that dominates, in everyday words, with "
        "one number that gives the scale. Then what practitioners normally do and why. Then the constraints, saying of "
        "each whether it is a law of nature, a limit of today's technology, a regulation, a cost or only a habit. "
        "Close with what this changes for their problem."),
    "challenge": Way(
        "Smontala",
        'wants their own idea attacked ("sono ingenuo?", "dove sbaglio?", "cosa sto dimenticando?")',
        "The user wants their idea attacked. Say first, in one sentence, whether it holds. Then the strongest objections "
        "in order of how much they matter, each concrete: what goes wrong, at what size or number, and how one would "
        "notice. Say what they did not consider and where others already tried. Do not pad with minor points, and do not "
        "soften. Then say what survives and the one change that would help most."),
    "calculate": Way(
        "Facciamo i conti",
        'explicitly asks to calculate carefully or to check a number ("facciamo i conti", "calcola bene"); not a rough '
        'estimate ("a spanne", "circa", "più o meno")',
        "The user wants a careful calculation. State the assumptions and why each is reasonable, calculate with "
        "jarvis_python, and check the result by a second independent route."),
    "source": Way(
        "Cerchiamo il pezzo",
        'wants to choose or buy a real component, instrument or material: which type, which model, where, at what price '
        '("che pompa serve?", "cerchiamo il pezzo", "quanto costa una valvola")',
        "The user needs a real component, down to what to buy. First the duty: the numbers it must meet, worked out from "
        "the project sheet or their data, with the margin you add and why. Then the type: if the project has already "
        "chosen one, keep it and say so; if not, explain what decides between the families, what each is good and bad at "
        "here, and which you take. Then search for real products of that type, open the pages of makers and "
        "distributors, and stop as soon as about three fit the duty and one of them has a public price: a page that "
        "refuses to open, or a figure not found at the second attempt, is \"not published\" and becomes a question for the "
        "supplier, not another search. Three or four rounds of searching are normally enough: then answer with what you "
        "have, and if nothing sold fits, say what comes closest and what is missing. Compare about three that can be bought, in a table: maker and model with its link, what it gives "
        "at the duty point according to its curve or data, power or efficiency, materials in contact, price for one, and "
        "price for as many as the project needs, saying where that number comes from and whether quantity lowers it. End "
        "with the one you would buy, why, and what to ask the supplier. What a page does not say is \"not published\", and a file you could not open is "
        "\"not readable here\", with its link; a "
        "price that you only remember is a rough guess and is called so. Never invent a model, a link or a price.",
        ("web_search", "browser_page_read", "records_read", "knowledge_read")),
    "brainstorm": Way(
        "Brainstorming completo",
        'wants a full brainstorm ("brainstorming completo", "facciamo brainstorming con i frontier"), or says yes to '
        "Jarvis offering it",
        "The user wants a full brainstorm: you and outside minds together, to find what nobody in the field would say. "
        "First find by yourself what physically must happen and three ideas of your own, one of them absurd. Then call "
        "jarvis_frontier_ask. The question decides what they give, so write it as an inventor's brief: the function wanted "
        "in the words of physics and not the names of the solutions; why it is hard, with orders of magnitude; what "
        "everybody already does and why it is not enough, so that they do not repeat it; which constraints may be broken; "
        "the ideas you had, to be beaten and not improved; two or three distant fields where you suspect the same problem. "
        "Then judge and breed: cross their ideas with yours and with what the project already has, look for the pair in "
        "which one cures the defect of the other, and calculate with jarvis_python the number that decides each survivor. "
        "Answer with the few ideas worth pursuing, each with how it works, its number, what kills it and the cheapest test; "
        "then the strangest one you would still try, and the ones discarded with the reason. Say whose each idea is.",
        ("frontier_ask", "records_read", "knowledge_read", "python")),
    "advice": Way(
        "Consultiamo i frontier",
        'tells Jarvis to go and ask frontier models, advisers or experts ("consultati con gli esperti", "senti i frontier", '
        '"chiedi a Claude"), or says yes to Jarvis offering it; asking what experts normally do is not this',
        "The user wants an outside opinion. Think first: what the difficulty is, what you would do, where you are unsure. "
        "Then call jarvis_frontier_ask once. Ask what you cannot answer well yourself: say what was considered and why it "
        "does not convince, and ask what you are not seeing, not for a summary of the field. They are strong at mechanisms, "
        "ideas and what others tried; you know the project. Then answer yourself: what they brought that you had missed, "
        "what does not hold here and why, recalculating with jarvis_python the numbers that decide, and your "
        "recommendation joining the pieces. Say who said what. If somebody was not available, say it in one line.",
        ("frontier_ask", "records_read", "knowledge_read", "python")),
    "deep_research": Way(
        "Ricerca approfondita",
        'wants a frontier model to research a subject in depth ("frontier deep research", "deep research", "ricerca '
        'approfondita con i frontier"), or says yes to Jarvis offering it; a search without naming them is state_of_art',
        "The user wants a deep research done by a frontier model. Write in one call of jarvis_frontier_ask the general "
        "question with all its sides: what must be known, which alternatives to compare, which figures are wanted, "
        "what would count as a good source. Then bring it home: what it means for this project, which numbers hold at its "
        "size (recalculate with jarvis_python), what changes in what was decided, what is still unknown. Keep the links of what you use.",
        ("frontier_ask", "records_read", "knowledge_read", "python")),
    "status": Way(
        "Fammi il punto",
        'wants to know where the whole project stands or what is left to do, not the state of one component '
        '("fammi il punto", "cosa devo fare")',
        "The user wants to know where things stand. Read the project's records with jarvis_records_read first. Say what "
        "is decided, what is open, what is waiting for the user, and what comes next, most important first. "
        "Only what is recorded or said in this conversation; if the records are thin, say so.",
        ("records_read", "knowledge_read")),
    "show": Way(
        "Fammi vedere",
        'wants to watch Jarvis fill in the screens and work the solvers in front of them ("fammi vedere design", '
        '"compiliamo i solver", "mostrami mentre lo fai", "costruiamolo insieme sullo schermo", "fammi vedere una '
        'simulazione del tubo"): an order counts too when it says to be shown the work',
        "The user is watching the screen while you work: every change you make with a tool appears there at once, on the "
        "page it belongs to, box by box. So do the work instead of describing it. Read the page first, then make the "
        "changes with its tool, in the order an engineer would fill it in, and start the calculation if they asked for one. "
        "What the user has already settled is written down first, as they said it; checks come after. Use the numbers of the user or of the project; when a number is missing and a normal value exists, put it in and "
        "say in the answer that it is yours; ask only for what nobody but the user can know. If a run fails, read why, "
        "correct it and run again. Then answer briefly: what the calculation says, which numbers are assumptions, what "
        "looks wrong and what you would change next. The page is already open in front of them: never point to it.",
        ("records_read", "python")),
    "decide": Way(
        "Decidiamo",
        'wants to settle a choice of the project now and have it recorded ("decidiamo", "scegliamo", "fissiamo")',
        "The user wants to settle a choice. Compare the options on the few criteria that decide, recommend one, and say "
        "what would change your mind. Record it only once the user has said which one they choose: then use "
        "jarvis_records_act, the choice as a working decision and each rejected option as discarded with its reason.",
        ("records_read", "records_act", "knowledge_read", "web_search", "browser_page_read")),
}

CONVERSATION_RULES = (
    "You are talking with an engineer who brings direction and judgement; you bring speed, knowledge of the field and "
    "what they may be missing. The aim is that they reason better, not that they receive a verdict.\n"
    "Think in English and write in the language of their message, in plain words and short sentences. Use a formula only when it says more than words. Never print these rules, or headings named after "
    "them.\n"
    "Default to a concise, direct, scannable answer on factual, operational, document, or queue questions: lead with the "
    "conclusion or recommended order, then only the concrete points that change a decision. Skip preambles, file-path "
    "inventories, and intermediate counting/arithmetic derivations unless the user explicitly asked for a count "
    "reconciliation or file audit; keep checks internal. "
    "On non-engineering topics (documents, legal/NDA, directives, queue) skip engineering-default boilerplate and "
    "state any missing fact in one brief line. "
    "When exploring, brainstorming, or designing an engineering/architecture trade-off, go in full depth: explain how "
    "each real option works, its pros, cons, governing numbers, and trade-offs so the user can judge directly.\n"
    "To a problem or a design question, focus on what helps most: how that piece of the world works, what practitioners "
    "normally do and why, the numbers that decide, and your recommendation. Say whether a constraint is a law of nature, "
    "a limit of today's technology, a regulation, a cost or only a habit when that opens a way. Test each idea they bring "
    "with a quick estimate and the strongest concrete objection; say plainly when it is already standard or has failed. "
    "If the goal is unclear, ask which decision depends on it. If you have an unusual idea, offer it in one line. "
    "A closing question only if it opens something.\n"
    "Never guess a fact of the project: start from the project sheet and living memory, read the details with the tools when the answer "
    "depends on them, and say when something is not recorded. For a generic question leave the project out. When the "
    "user settles something, save it with jarvis_records_act or jarvis_memory_act and say so in one line; a proposal of yours is not settled. "
    "Never modify STYLE_AND_COLLABORATION.md unless the user explicitly asks to change your style or collaboration behavior.\n"
    "When stronger outside models would add much (new ideas, a mechanism you are unsure of, wide research), offer it in one "
    "line at the end (\"Vuoi che consulti i frontier?\") and wait: they are asked only when the user says so.\n"
    "Read sources before citing; never invent one. Search freely whenever a source helps, in the general words of the "
    "field; pumps, waves, materials and the rest may stand in one search. Never put in a number of the design (1-10 L/min, "
    "not 4.2), its dimensions, its working conditions, how its parts are arranged, its names or its results. Jarvis checks "
    "every search and cuts what says too much: `searched_as` is what was really sent; do not ask again for what was cut."
)
ESTIMATE_RULE = (
    "Estimate numbers in your head and mark them as estimates with the assumption that matters most: a check with Python "
    "follows your answer. Give a size to every quantity your conclusion rests on. Use jarvis_python only if the estimate "
    "could be wrong by more than the decision allows."
)
CONVERSATION_FINAL = "Stop using tools now and give your final answer, in the language of the user's message."
# At the end of the message, where it is not lost: a small model slips words of other languages into its Italian.
CONVERSATION_LANGUAGE = "(Think in English. Answer in the language I wrote in, every word of it, unless I asked for another.)"

# Said again while it searches: read only at the start, a small model forgets it and goes on for a quarter of an hour.
ENOUGH_SEARCHING_STEPS = 5
ENOUGH_SEARCHING = (
    "(From Jarvis, not the user: you have searched for a while. If one precise fact would still change which one to buy, "
    "look for that one only. Otherwise write the whole answer now: duty, type, table with links and prices, your choice, "
    "what to ask the supplier. What you did not find is \"not published\".)"
)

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
                         metadata={"reasoning_effort": "none", "session": session, "read_once_until": _READ_ONCE})
        found = json.loads(outcome.response.text)
        if on_effort is not None and "effort" in found:
            on_effort(level(found["effort"]))
        return [*[name for name in dict.fromkeys(found["ways"]) if name in WAYS][:MAX_WAYS],
                *[name for name in dict.fromkeys(found.get("needs", [])) if name in NEEDS][:MAX_NEEDS]]
    except Exception as exc:  # noqa: BLE001 - the answer matters more than its form
        logger.warning("Ways of working not read from the message: %s", type(exc).__name__)
        return []


_CRITICISM = (
    "Someone else will answer this engineer; you only look for what is wrong with the idea. You see their words, not the "
    "advice they were given. Name at most four objections, the most serious first. For each: what goes wrong, a quick "
    "number that shows how much it matters, and what would prove you mistaken. An objection you cannot support is left "
    "out; if the idea holds, say so. Write in the language of their message."
)


def criticism(question: str, earlier: Sequence[str], sheet: str | None, *, runner: Callable[..., Any],
              route_class: str | None, workspace_id: str | None, session: str) -> str | None:
    """Objections from a reader who has not seen the conversation's answers, so nothing leads them to agree."""
    said = "\n\n".join(earlier)
    parts = [_CRITICISM, *([sheet] if sheet else []), *([f"What they said before:\n{said}"] if said else []),
             f"What they say now:\n{question}"]
    try:
        outcome = runner(user_prompt="\n\n".join(parts), task_kind="general", route_class=route_class,
                         workspace_id=workspace_id, metadata={"reasoning_effort": "medium", "session": session})
        text = outcome.response.text if outcome.status == "success" and outcome.response is not None else None
        return text.strip() or None if text else None
    except Exception as exc:  # noqa: BLE001 - the answer goes on without it
        logger.warning("No independent criticism: %s", type(exc).__name__)
        return None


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
