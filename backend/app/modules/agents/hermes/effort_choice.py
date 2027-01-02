"""Auto: the loaded model says how much reasoning a question needs before it starts to answer."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Sequence
from typing import Any

logger = logging.getLogger(__name__)

IN_DOUBT = "medium"
_ANSWER_SCHEMA: dict[str, object] = {
    "type": "object", "properties": {"effort": {"type": "string", "enum": ["low", "medium", "high"]}},
    "required": ["effort"], "additionalProperties": False,
}
LEVELS = (
    "low: thanks, a greeting, opening a page.\n"
    "medium: a fact, a definition, a unit conversion, a summary, one formula.\n"
    "high: design choices, comparisons, brainstorming, diagnosis, criticism, several coupled calculations.\n"
    "If in doubt between two levels, choose the higher one. Judge a short follow-up by the conversation it continues."
)
_REQUEST = f"Choose how much reasoning the next answer needs. Do not answer the question.\n{LEVELS}"
_EARLIER_CHARS = 800  # the conversation only tells what a short follow-up refers to


def level(answer: object) -> str:
    """A model that says `low` gets `medium`: only greetings, known beforehand, stay low."""
    return "high" if answer == "high" else IN_DOUBT


def at_most(effort: str, ceiling: str | None) -> str:
    """The level chosen by Auto, within what its model is worth being asked."""
    order = ("low", "medium", "high")
    return ceiling if ceiling in order and effort in order and order.index(effort) > order.index(ceiling) else effort


def choose_effort(question: str, earlier: Sequence[dict[str, str]], *, runner: Callable[..., Any],
                  route_class: str | None, workspace_id: str | None, session: str) -> str:
    """The level for this question, asked by itself. In a conversation it is read together with the ways of working."""
    before = "\n".join(f"{item['role']}: {item['content'][:_EARLIER_CHARS]}" for item in earlier[-2:])
    prompt = f"{_REQUEST}\n\n" + (f"Conversation so far:\n{before}\n\n" if before else "") + f"Question:\n{question}"
    try:
        outcome = runner(user_prompt=prompt, task_kind="general", route_class=route_class, workspace_id=workspace_id,
                         max_output_tokens=32, temperature=0.0, structured_output_schema=_ANSWER_SCHEMA,
                         metadata={"reasoning_effort": "none", "session": session, "cache_prompt": False})
        answer = json.loads(outcome.response.text)["effort"]
    except Exception as exc:  # noqa: BLE001 - the answer matters more than its level
        logger.warning("Reasoning level not chosen by the model: %s", type(exc).__name__)
        return IN_DOUBT
    return level(answer)
