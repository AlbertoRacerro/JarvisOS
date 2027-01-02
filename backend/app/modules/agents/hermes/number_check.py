"""After an answer with numbers estimated in the head: recalculate them with Python and question the assumptions.

The answer is already on the screen. The user's next message always comes first and ends the check for good: checks kept for
later piled up, and held the only model for a quarter of an hour after a conversation. What a check finds stands under the
answer and is told to the model in the next question.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.core.database import open_sqlite_connection
from app.modules.ai.live_usage import abort_request
from app.modules.consult.method_sheets import method_sheets_text
from app.modules.events.service import log_event

logger = logging.getLogger(__name__)

NUMBER_CHECK_EVENT = "chat.number_check"
NUMBER_CHECK_SOURCE = "jarvis:number-check"
SESSION = "jarvis-number-check"
BEHIND_SESSION = "jarvis-bg-capture"  # everything else done behind the conversation
MAX_INTERRUPTIONS = 8
BEHIND_TOKENS = 5_000  # nobody sees this work, so nobody can end it: one check once wrote 20,000 tokens in eight minutes
_QUANTITY = re.compile(
    r"[€$]\s?\d|\d[\d.,]*\s*(?:%|‰|€|°\s?[CF]|(?:[kMGTcdmµμn]?(?:Wh|W|J|Pa|V|A|N|g|m|L|l|mol|Hz|s|bar)|K|t|h|min|rpm|cP|psi|ppm"
    r"|or[ae]|giorn[oi]|minut[oi]|second[oi]|metr[oi]|litr[oi]|grad[oi]|watts?|euros?|dollars?|percent|(?:milli|centi|kilo)?met(?:er|re)s?|lit(?:er|re)s?|degrees?|hours?|days?|minutes?|seconds?)"
    r"(?:[²³]|\^?-?[1-9])?(?![A-Za-zÀ-ÿ]))")
_MARKUP = re.compile(r"^\s*(?:[-*]\s*)?\d+[.)]\s+|\\(?:text|mathrm|,|;|!| )|[{}~]|\$(?!\s?\d)", re.M)
_DATA_CHARS = 24_000
_CODE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.S | re.I)
_RECALCULATE = (
    "An engineer asked a question and got an answer whose numbers were estimated in the head. Find out whether its "
    "conclusion holds. Do not calculate anything yourself: the script does it. Do not write a better answer.\n"
    "1. Pick the quantities the conclusion rests on, at most five, and the assumptions that would overturn it if wrong. The "
    "serious mistakes hide there: a phenomenon left out, a deciding quantity without a size, a value unusual for this "
    "case. Use the method sheets if there are any. A datum of the answer that you do not find in what follows is not an "
    "error: take it as given.\n"
    "2. Write one short Python script, standard library only, that calculates those quantities from the data of the "
    "question, with a low and a high value where an input is uncertain, and prints name, value and unit. Put it in a "
    "```python block. Outside it write only the doubtful or wrong assumptions, one line each, with a better value and why."
)
_VERDICT = (
    "Compare the ANSWER with the results of the script. The notes were written before the script ran: where its results "
    "contradict them the notes are wrong, and you do not mention them. A point is `wrong` only if a number of the answer is "
    "outside the recalculated range by more than about a quarter, if an assumption of the answer changes its conclusion, or "
    "if it leaves without a size a quantity that decides; everything else is `right`, and so is a datum of the answer that "
    "you only fail to find in the data. If the script itself is wrong, trust neither. `summary`: one sentence, for someone who read only the answer, on whether its conclusion holds. `points`: "
    "`said` quotes the answer in a few words, `found` is the corrected value or assumption in a few words, `why` one short "
    "sentence. Write in the language of the question, in plain words; never mention notes, script or verdict."
)
_SCHEMA: dict[str, object] = {
    "type": "object", "properties": {
        "conclusion_holds": {"type": "boolean"},
        "summary": {"type": "string"},
        "points": {"type": "array", "maxItems": 6, "items": {
            "type": "object", "properties": {"said": {"type": "string"}, "found": {"type": "string"}, "why": {"type": "string"},
                                             "judgement": {"type": "string", "enum": ["right", "wrong"]}},
            "required": ["said", "found", "why", "judgement"], "additionalProperties": False}}},
    "required": ["points", "conclusion_holds", "summary"], "additionalProperties": False,
}


class NumberFinding(BaseModel):
    said: str
    found: str
    why: str


class NumberCheckRead(BaseModel):
    """`stopped`: another question or a restart came before the end; `failed`: the model or its script gave nothing usable."""

    state: Literal["running", "done", "failed", "stopped"]
    conclusion_holds: bool | None = None
    summary: str = ""
    findings: list[NumberFinding] = Field(default_factory=list)
    script: str = ""
    output: str = ""


@dataclass
class _Job:
    interaction_id: str
    workspace_id: str
    route_class: str | None
    question: str
    answer: str
    runner: Callable[..., Any]
    data: str = ""


class _Interrupted(Exception):
    """The user asked something else meanwhile."""


_state = threading.Condition()
_waiting: deque[_Job] = deque()
_open: set[str] = set()  # answers whose check has not ended yet
_users = 0  # questions of the user being answered now
_asked = 0  # and how many there have been
_current: _Job | None = None
_interrupted = False
_thread: threading.Thread | None = None


@contextmanager
def user_turn() -> Iterator[None]:
    """While a question is answered the model belongs to it."""
    global _users, _asked, _interrupted
    with _state:
        _users += 1
        _asked += 1
        _interrupted = _current is not None
        dropped = list(_waiting)
        _waiting.clear()
    if _interrupted and not abort_request(SESSION):  # its request may be about to start
        threading.Thread(target=_abort_current, daemon=True).start()
    abort_request(BEHIND_SESSION)
    try:
        for job in dropped:
            _close(job, NumberCheckRead(state="stopped"))
        yield
    finally:
        with _state:
            _users -= 1
            _state.notify_all()


def _abort_current() -> None:
    while _interrupted and _current is not None and _users and not abort_request(SESSION):
        time.sleep(0.05)


def when_free(runner: Callable[..., Any]) -> Callable[..., Any]:
    """The same requests, for work nobody waits for: made while no question is being answered, and again if one cut them short."""
    def ask(**request: Any) -> Any:
        request.setdefault("max_output_tokens", BEHIND_TOKENS)
        request["metadata"] = {**(request.get("metadata") or {}), "keeps_limit": "true"}
        for _ in range(MAX_INTERRUPTIONS):
            with _state:
                _state.wait_for(lambda: not _users)
                before = _asked
            outcome = runner(**request)
            if getattr(outcome, "status", "success") == "success" or before == _asked:
                break
        return outcome
    return ask


def has_numbers_to_check(answer: str) -> bool:
    return len(_QUANTITY.findall(_MARKUP.sub(" ", answer))) >= 3


def data_of_answer(worker: Any, thread_id: str, blocks: list[dict[str, Any]], files: list[Any] | None, images: int) -> str:
    """What the answer could rest on besides the question: a check without it would invent the missing data."""
    try:
        return _data_of_answer(worker, thread_id, blocks, files, images)
    except Exception as exc:  # noqa: BLE001 - the answer is already written and must not be lost
        logger.warning("Data for a number check not collected: %s", type(exc).__name__)
        return ""


def _data_of_answer(worker: Any, thread_id: str, blocks: list[dict[str, Any]], files: list[Any] | None, images: int) -> str:
    from app.modules.agents.hermes.supervisor import durable_history

    try:
        with open_sqlite_connection(read_only=True) as connection:
            earlier = durable_history(connection, thread_id)[-4:]
    except sqlite3.OperationalError:
        earlier = []
    parts = [
        *(f"File {item.name}:\n{item.text}" for item in files or []),
        *([f"The answer also used {images} image(s) that you cannot see."] if images else []),
        *(f"Earlier, {item['role']}:\n{item['content'][:4_000]}" for item in earlier if item["content"]),
        *(f"Tool result:\n{json.dumps(item, ensure_ascii=False, default=str)[:3_000]}" for item in worker.turn_tool_outputs[-8:]),
        *(str(item["content"]) for item in blocks if item.get("source") != NUMBER_CHECK_SOURCE),
    ]
    text = "\n\n".join(parts)
    return text if len(text) <= _DATA_CHARS else f"{text[:_DATA_CHARS]}\n[cut here: more data existed]"


def schedule(*, interaction_id: str, workspace_id: str, route_class: str | None, question: str, answer: str,
             runner: Callable[..., Any], data: str = "") -> bool:
    global _thread
    if not has_numbers_to_check(answer):
        return False
    with _state:
        _open.add(interaction_id)
    _record(interaction_id, workspace_id, NumberCheckRead(state="running"))  # before the work can end
    with _state:
        _waiting.append(_Job(interaction_id, workspace_id, route_class, question, answer, runner, data))
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_work, name="number-check", daemon=True)
            _thread.start()
        _state.notify_all()
    return True


def _work() -> None:
    global _current, _interrupted
    while True:
        with _state:
            _state.wait_for(lambda: _waiting and not _users)
            job = _current = _waiting.popleft()
            _interrupted = False
        try:
            result = _check(job)
        except _Interrupted:
            result = NumberCheckRead(state="stopped")
        except Exception as exc:  # noqa: BLE001 - the answer stands; only its check is missing
            logger.warning("Number check of %s failed: %s", job.interaction_id, type(exc).__name__)
            result = NumberCheckRead(state="stopped" if _interrupted else "failed")
        with _state:
            _current = None
        _close(job, result)


def _close(job: _Job, result: NumberCheckRead) -> None:
    _record(job.interaction_id, job.workspace_id, result)
    with _state:
        _open.discard(job.interaction_id)


def _ask(job: _Job, prompt: str, schema: dict[str, object] | None = None, effort: str = "low") -> str:
    if _interrupted:
        raise _Interrupted
    outcome = job.runner(user_prompt=prompt, task_kind="general", route_class=job.route_class, workspace_id=job.workspace_id,
                         max_output_tokens=BEHIND_TOKENS,
                         metadata={"reasoning_effort": effort, "session": SESSION, "keeps_limit": "true",
                                   "cache_prompt": False},
                         **({"structured_output_schema": schema} if schema else {}))
    if _interrupted:
        raise _Interrupted
    if outcome.status != "success" or outcome.response is None or not outcome.response.text:
        raise RuntimeError("no reply from the model")
    if outcome.response.finish_reason == "length":
        raise RuntimeError("the reply was cut at its limit")
    return str(outcome.response.text)


def _check(job: _Job) -> NumberCheckRead:
    from app.modules.agents.hermes.calc_run_tool import run_script

    sheets = method_sheets_text(f"{job.question}\n{job.answer}")
    case = "\n\n".join([*([sheets] if sheets else []), *([f"Data the answer had:\n{job.data}"] if job.data else []), f"Question:\n{job.question}", f"Answer to check:\n{job.answer}"])
    work = _ask(job, f"{_RECALCULATE}\n\n{case}")
    script, output, failed = _run(work, run_script)
    if failed:
        work = _ask(job, f"{_RECALCULATE}\n\n{case}\n\nYour previous attempt:\n{work}\n\nIts script did not run:\n{output}\n\n"
                         "Write the corrected script.")
        script, output, failed = _run(work, run_script)
    if failed:
        return NumberCheckRead(state="failed", script=script, output=output)
    notes = _CODE.sub("", work).strip()
    verdict = json.loads(_ask(job, "\n\n".join([
        case, f"Script:\n{script}", f"Its results:\n{output}", *([f"Notes:\n{notes}"] if notes else []), _VERDICT]), _SCHEMA))
    return NumberCheckRead(state="done", script=script, output=output, summary=verdict["summary"],
                           conclusion_holds=verdict["conclusion_holds"],
                           findings=[NumberFinding(**item) for item in verdict["points"] if item["judgement"] == "wrong"])


def _run(work: str, run_script: Callable[[str], tuple[str, bool]]) -> tuple[str, str, bool]:
    blocks = _CODE.findall(work)
    if not blocks:
        return "", "There was no ```python block.", True
    script = max(blocks, key=len)
    output, ok = run_script(script)
    return script, output, not ok


def _record(interaction_id: str, workspace_id: str, check: NumberCheckRead) -> None:
    try:
        with open_sqlite_connection() as connection:
            log_event(connection, event_type=NUMBER_CHECK_EVENT, actor="jarvis", target_type="ai_thread_interaction",
                      target_id=interaction_id, workspace_id=workspace_id, payload=check.model_dump())
            connection.commit()
    except sqlite3.Error as exc:
        logger.warning("Number check of %s not recorded: %s", interaction_id, type(exc).__name__)


def number_check(connection: sqlite3.Connection, interaction_id: str) -> NumberCheckRead | None:
    try:
        row = connection.execute("SELECT payload FROM events WHERE event_type = ? AND target_id = ? "
                                 "ORDER BY rowid DESC LIMIT 1", (NUMBER_CHECK_EVENT, interaction_id)).fetchone()
        found = NumberCheckRead.model_validate(json.loads(row["payload"])) if row else None
    except (sqlite3.OperationalError, ValueError):
        return None
    if found is not None and found.state == "running":
        with _state:
            lost = interaction_id not in _open
        if lost:
            return NumberCheckRead(state="stopped")
    return found


def checked_block(thread_id: str) -> list[dict[str, str]]:
    """What later checks corrected in this conversation: the old answers are still in it, with their wrong numbers."""
    try:
        with open_sqlite_connection(read_only=True) as connection:
            rows = connection.execute(
                "SELECT id, user_text FROM ai_thread_interactions WHERE thread_id = ? ORDER BY interaction_index DESC LIMIT 6",
                (thread_id,)).fetchall()
            checks = [(row["user_text"], number_check(connection, row["id"])) for row in reversed(rows)]
    except sqlite3.OperationalError:
        return []
    lines = [f"- To “{' '.join(question.split())[:120]}”: said {item.said}; found {item.found}. {item.why}"
             for question, check in checks if check is not None for item in check.findings]
    return [{"source": NUMBER_CHECK_SOURCE, "content": "\n".join([
        "A check with Python after your earlier answers corrected these; use the corrected values and say so if it matters:",
        *lines])}] if lines else []
