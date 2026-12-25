"""Deterministic message budget for local Hermes relay steps (specs 372, 369, 370).

Pure functions over the OpenAI-shaped message list. Spec 372: the system message, the first user message and the
saved plan stay whole, the last 4 tool results stay whole and every older one is cut to 700 characters. Only when
a step still exceeds the budget does the fallback of specs 369 and 370 run: older assistant steps become short
digests, earlier tool results are shortened oldest first, and only then are the oldest complete steps dropped.
"""
from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Iterator
from typing import Any

from app.modules.agents.hermes.worker_shim import _PLAN_HEADER, shrink_tool_history
from app.modules.ai.agent_contracts import MAX_PROMPT_CHARS

LOCAL_STEP_TOKEN_BUDGET = 6000  # target of actual input tokens: estimated envelope + measured overhead
DEFAULT_STEP_OVERHEAD = 2500  # tokens the runtime adds outside the envelope, until one is measured
MAX_STEP_OVERHEAD = 4000
KEEP_WHOLE_TOOL_RESULTS = 4
TOOL_RESULT_LIMIT = 700
TRIMMED_MARKER = " …[trimmed]"
STEP_CONTENT_LIMIT = 300
STEP_ARGUMENTS_LIMIT = 200
CONTENT_MARKER = " [older step shortened]"
ARGUMENTS_MARKER = " [arguments shortened]"
PLAN_RESULT_MARKER = "[plan result omitted; the saved plan in the system message carries it]"
_PLAN_TOOL = "jarvis_turn_plan"


def estimate_tokens(chars: int) -> int:
    return math.ceil(chars / 3.5)


def measured_overhead(actual_input_tokens: int, estimated_tokens: int) -> int:
    """Tokens the runtime added beyond the estimated envelope (chat template, schema, wrapping), clamped."""
    return min(MAX_STEP_OVERHEAD, max(0, actual_input_tokens - estimated_tokens))


def corrected(estimate: int, seen: tuple[int, int]) -> int:
    """The estimate, less what it was too high by for the part the model has already read.

    `seen` is an earlier request as (estimated, really read). New text keeps the full estimate: a table of numbers after
    pages of prose takes far more than the prose did. An estimate that runs high for the whole conversation would give
    up earlier reasoning while a third of the memory is still free."""
    estimated, read = seen
    if estimated <= read or estimated <= 0:
        return estimate
    return estimate - math.floor((estimated - read) * min(estimate, estimated) / estimated)


def _call_name(call: Any) -> str:
    function = call.get("function") if isinstance(call, dict) else None
    name = function.get("name") if isinstance(function, dict) else None
    return name if isinstance(name, str) else ""


def _arguments_digest(arguments: str) -> str:
    keys: list[str] = []
    try:
        parsed = json.loads(arguments)
    except ValueError:
        parsed = None
    room = STEP_ARGUMENTS_LIMIT - len(ARGUMENTS_MARKER)
    if isinstance(parsed, dict):
        head = ""
        for key in parsed:
            candidate = ", ".join([*keys, str(key)])
            if len(candidate) > room:
                break
            keys.append(str(key))
            head = candidate
    else:
        head = arguments[:room]
    return head + ARGUMENTS_MARKER


def _digest_assistant(message: dict[str, Any], plan_ids: set[str]) -> dict[str, Any]:
    result = dict(message)
    content = result.get("content")
    if isinstance(content, str) and len(content) > STEP_CONTENT_LIMIT:
        result["content"] = content[: STEP_CONTENT_LIMIT - len(CONTENT_MARKER)] + CONTENT_MARKER
    calls = result.get("tool_calls")
    if isinstance(calls, list):
        digested = []
        for call in calls:
            function = call.get("function") if isinstance(call, dict) else None
            arguments = function.get("arguments") if isinstance(function, dict) else None
            if isinstance(function, dict) and isinstance(arguments, str) and (
                    len(arguments) > STEP_ARGUMENTS_LIMIT or _PLAN_TOOL in _call_name(call)):
                if _PLAN_TOOL in _call_name(call) and isinstance(call.get("id"), str):
                    plan_ids.add(call["id"])
                call = {**call, "function": {**function, "arguments": _arguments_digest(arguments)}}
            digested.append(call)
        result["tool_calls"] = digested
    return result


def digest_older_steps(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Items 1-2: shorten every assistant step older than the latest one and its saved-plan results."""
    latest = max((i for i, m in enumerate(messages) if m.get("role") == "assistant"), default=-1)
    plan_ids: set[str] = set()
    result = [_digest_assistant(m, plan_ids) if i < latest and m.get("role") == "assistant" else m
              for i, m in enumerate(messages)]
    for i in range(latest):
        message = result[i]
        if message.get("role") == "tool" and message.get("tool_call_id") in plan_ids:
            result[i] = {**message, "content": PLAN_RESULT_MARKER}
    return result


def _prompt_chars(messages: list[dict[str, Any]], tools: list[dict[str, Any]], protocol: str) -> int:
    # Mirrors infer_envelope's local serialisation.
    if not tools:
        return len(json.dumps(messages, ensure_ascii=False, separators=(",", ":")))
    return len(json.dumps({"messages": messages, "tools": tools}, ensure_ascii=False,
                          separators=(",", ":"))) + len(protocol)


def _steps(messages: list[dict[str, Any]], start: int, stop: int) -> list[tuple[int, int]]:
    """Complete steps in [start, stop): an assistant message with the tool messages that follow it."""
    steps = []
    i = start
    while i < stop:
        if messages[i].get("role") == "assistant":
            end = i + 1
            while end < stop and messages[end].get("role") == "tool":
                end += 1
            steps.append((i, end))
            i = end
        else:
            i += 1
    return steps


def _shorten_tool_results(messages: list[dict[str, Any]], count: int, stop: int) -> tuple[list[dict[str, Any]], set[int]]:
    """Item 3: shorten the first `count` tool results before index `stop` that are long enough to change.

    Returns the messages and the ids of the replaced ones. Each result is cut by `shrink_tool_history` with
    `keep_recent=0`, so the form and marker are the existing 180-char one.
    """
    result = list(messages)
    changed: set[int] = set()
    for i, message in enumerate(messages[:stop]):
        if len(changed) >= count:
            break
        if message.get("role") == "tool":
            shortened = shrink_tool_history([message], keep_recent=0)[0]
            if shortened is not message:
                result[i] = shortened
                changed.add(id(shortened))
    return result, changed


def _compaction_line(count: int) -> dict[str, str]:
    return {"role": "system",
            "content": f"[{count} earlier steps were compacted to fit the local budget; see the saved plan above]"}


def _length(value: Any) -> int:
    return len(value) if isinstance(value, str) else 0


def size_breakdown(messages: list[dict[str, Any]], tools: list[dict[str, Any]], protocol: str) -> dict[str, int]:
    """Char counts by category of what infer_envelope will send; counts only, never text."""
    sizes = dict.fromkeys(("system", "plan", "user", "assistant", "tool_args", "tool_results"), 0)
    for message in messages:
        role, content = message.get("role"), message.get("content")
        if role in ("system", "developer"):
            text = content if isinstance(content, str) else ""
            head, header, plan = text.partition(_PLAN_HEADER)
            sizes["system"] += len(head)
            sizes["plan"] += len(header) + len(plan)
        elif role == "user":
            sizes["user"] += _length(content)
        elif role == "assistant":
            sizes["assistant"] += _length(content)
            for call in message.get("tool_calls") or []:
                function = call.get("function") if isinstance(call, dict) else None
                sizes["tool_args"] += _length(function.get("arguments") if isinstance(function, dict) else None)
        elif role == "tool":
            sizes["tool_results"] += _length(content)
    if thought := sum(_length(message.get("reasoning_content")) for message in messages):
        sizes["reasoning"] = thought
    sizes["tools"] = len(json.dumps(tools, ensure_ascii=False, separators=(",", ":"))) if tools else 0
    sizes["protocol"] = len(protocol) if tools else 0
    return sizes


PATENT_CLAIM_KEEP = 300
_PATENT_KEEP_KEYS = ("publication_number", "title", "applicants", "priority_date", "filing_date", "publication_date")


def _trim_patent_result(content: str) -> str | None:
    """Spec 374 item 5: an older `jarvis_patent_read` result keeps its bibliographic fields, claim 1's first 300
    characters and the register sentence; None when the content is not such a result."""
    try:
        data = json.loads(content)
    except ValueError:
        return None
    if not isinstance(data, dict) or "claim_1" not in data or "legal_status_note" not in data:
        return None
    kept = {key: str(data[key])[:120] for key in _PATENT_KEEP_KEYS if key in data}
    kept["claim_1"] = str(data["claim_1"])[:PATENT_CLAIM_KEEP]
    kept["legal_status_note"] = str(data["legal_status_note"])[:200]
    return json.dumps(kept, ensure_ascii=False, separators=(",", ":")) + TRIMMED_MARKER


def trim_old_tool_results(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Spec 372 item 5: cut every tool result but the last 4 (and any in the latest step) to 700 chars + marker."""
    tool_indexes = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    latest = max((i for i, m in enumerate(messages) if m.get("role") == "assistant"), default=-1)
    whole = {*tool_indexes[-KEEP_WHOLE_TOOL_RESULTS:], *(i for i in tool_indexes if i > latest)}
    result = list(messages)
    for i in tool_indexes:
        content = messages[i].get("content")
        if i not in whole and isinstance(content, str) and len(content) > TOOL_RESULT_LIMIT:
            patent = _trim_patent_result(content)
            result[i] = {**messages[i], "content": patent or content[:TOOL_RESULT_LIMIT] + TRIMMED_MARKER}
    return result


def _trimmed_count(messages: list[dict[str, Any]]) -> int:
    """Tool results in what is sent that carry the 700-char cut (the fallback may shorten or drop some)."""
    return sum(1 for m in messages if m.get("role") == "tool" and str(m.get("content", "")).endswith(TRIMMED_MARKER))


def _lost_text_chars(original: list[dict[str, Any]], sent: list[dict[str, Any]],
                     tools: list[dict[str, Any]], protocol: str) -> int:
    before = size_breakdown(original, tools, protocol)
    after = size_breakdown(sent, tools, protocol)
    return max(0, sum(before[key] - after[key] for key in ("assistant", "tool_args", "tool_results")))


def fit_to_budget(
    messages: Any, tools: list[dict[str, Any]], protocol: str, overhead: int = DEFAULT_STEP_OVERHEAD,
    budget: int = LOCAL_STEP_TOKEN_BUDGET,
) -> tuple[Any, dict[str, Any] | None]:
    """The spec 369/370 reductions, now the fallback: digests, 180-char shortening oldest first, whole-step drop.

    `tools` are the local tool summaries and `protocol` the suffix the envelope appends when tools are admitted.
    `overhead` is the measured (or default) token count the runtime adds outside the envelope; the budget is a
    target of actual input tokens, so steps are compacted while estimated + overhead exceeds it.
    """
    if not isinstance(messages, list) or not messages or not all(isinstance(m, dict) for m in messages):
        return messages, None
    working = digest_older_steps(messages)
    first_user = next((i for i, m in enumerate(working) if m.get("role") == "user"), None)
    latest = max((i for i, m in enumerate(working) if m.get("role") == "assistant"), default=None)
    steps = _steps(working, first_user + 1, latest) if first_user is not None and latest is not None else []

    def without_oldest(count: int) -> list[dict[str, Any]]:
        if not count or first_user is None:
            return working
        dropped = {i for start, end in steps[:count] for i in range(start, end)}
        kept = [m for i, m in enumerate(working) if i not in dropped]
        return [*kept[: first_user + 1], _compaction_line(count), *kept[first_user + 1:]]

    def over(candidate: list[dict[str, Any]]) -> bool:
        return estimate_tokens(_prompt_chars(candidate, tools, protocol)) + overhead > budget

    shortenable = sum(1 for m in working[: latest or 0] if m.get("role") == "tool")
    shrunk_ids: set[int] = set()
    for shortened in range(shortenable + 1):
        candidate, shrunk_ids = _shorten_tool_results(working, shortened, latest or 0)
        if not over(candidate):
            break
    working = candidate
    compacted = 0
    while compacted < len(steps) and over(without_oldest(compacted)):
        compacted += 1
    working = without_oldest(compacted)
    estimated = estimate_tokens(_prompt_chars(working, tools, protocol))
    payload: dict[str, Any] = {
        **size_breakdown(working, tools, protocol),
        "estimated_tokens": estimated, "compacted_steps": compacted, "overhead": overhead,
        "over_budget": estimated + overhead > budget,
        "shrunk_tool_results": sum(1 for m in working if id(m) in shrunk_ids),
    }
    return working, payload


def compact_local_messages(
    messages: Any, tools: list[dict[str, Any]], protocol: str, overhead: int = DEFAULT_STEP_OVERHEAD,
    budget: int = LOCAL_STEP_TOKEN_BUDGET,
) -> tuple[Any, dict[str, Any] | None]:
    """Spec 372 item 5: returns the messages to send and the `hermes.step_size` payload (None when not a list).

    Older tool results are trimmed first; the 369/370 fallback runs only when that step still exceeds the budget.
    """
    if not isinstance(messages, list) or not messages or not all(isinstance(m, dict) for m in messages):
        return messages, None
    trimmed = trim_old_tool_results(messages)
    estimated = estimate_tokens(_prompt_chars(trimmed, tools, protocol))
    if estimated + overhead <= budget:
        payload: dict[str, Any] = {
            **size_breakdown(trimmed, tools, protocol),
            "estimated_tokens": estimated, "compacted_steps": 0, "overhead": overhead, "over_budget": False,
            "shrunk_tool_results": 0,
        }
        return trimmed, {**payload, "trimmed_tool_results": _trimmed_count(trimmed),
                         "lost_text_chars": _lost_text_chars(messages, trimmed, tools, protocol)}
    working, fallback = fit_to_budget(trimmed, tools, protocol, overhead, budget)
    assert fallback is not None
    return working, {**fallback, "trimmed_tool_results": _trimmed_count(working),
                     "lost_text_chars": _lost_text_chars(messages, working, tools, protocol)}


def preserve_local_messages(
    messages: Any, tools: list[dict[str, Any]], protocol: str, overhead: int = DEFAULT_STEP_OVERHEAD,
    budget: int | None = None,
) -> tuple[Any, dict[str, Any] | None]:
    """Bench path: keep every message byte; compare with the selected model's input capacity. Only reasoning gives way."""
    if not isinstance(messages, list) or not messages or not all(isinstance(m, dict) for m in messages):
        return messages, None
    estimated = estimate_tokens(_prompt_chars(messages, tools, protocol))
    if budget is not None:
        for fewer in _giving_up_reasoning(messages, budget - overhead):
            if estimated + overhead <= budget:
                break
            messages = fewer
            estimated = estimate_tokens(_prompt_chars(messages, tools, protocol))
    sizes = size_breakdown(messages, tools, protocol)
    payload = {**sizes, "estimated_tokens": estimated, "compacted_steps": 0,
               "overhead": overhead, "over_budget": budget is not None and estimated + overhead > budget,
               "shrunk_tool_results": 0, "trimmed_tool_results": 0, "lost_text_chars": 0}
    return messages, payload


MAX_STEP_CHARS = MAX_PROMPT_CHARS - 2_000  # what one inference request may carry
_DIGIT = re.compile(r"\d")
_MARK = re.compile(r"[^\w\s]")


def dense_tokens(text: str) -> int:
    """Token estimate that holds for tables of numbers too: local tokenizers spend about one token per digit or mark."""
    digits, marks = len(_DIGIT.findall(text)), len(_MARK.findall(text))
    return math.ceil(digits + marks + (len(text) - digits - marks) / 3.5)


def _prompt_text(messages: list[dict[str, Any]], tools: list[dict[str, Any]], protocol: str) -> str:
    if not tools:
        return json.dumps(messages, ensure_ascii=False, separators=(",", ":"))
    return json.dumps({"messages": messages, "tools": tools}, ensure_ascii=False, separators=(",", ":")) + protocol


def carry_reasoning(messages: Any, *, local: bool) -> Any:
    """Each earlier step goes back with its reasoning, once, and only to a model on this computer."""
    if not isinstance(messages, list):
        return messages
    carried = []
    for message in messages:
        if isinstance(message, dict) and message.get("role") == "assistant":
            thought = message.get("reasoning_content")
            message = {key: value for key, value in message.items()
                       if key not in {"reasoning", "reasoning_details", "reasoning_content"}}
            if local and isinstance(thought, str) and thought.strip():
                message["reasoning_content"] = thought
        carried.append(message)
    return carried


def newest_part(text: str, tokens: int) -> str:
    """The end of a text that fits in this many tokens."""
    if tokens <= 0:
        return ""
    while (needed := dense_tokens(text)) > tokens:
        kept = int(len(text) * tokens / needed * 0.98)
        if not kept:
            return ""
        text = text[-kept:]
    return text


def _giving_up_reasoning(messages: list[dict[str, Any]], room: int) -> Iterator[list[dict[str, Any]]]:
    """Reasoning gives way before results: the oldest first, and the latest step keeps the end of its own."""
    thinking = [i for i, m in enumerate(messages) if m.get("role") == "assistant" and m.get("reasoning_content")]
    latest_step = max((i for i, m in enumerate(messages) if m.get("role") == "assistant"), default=-1)
    for i in thinking:
        message = {key: value for key, value in messages[i].items() if key != "reasoning_content"}
        if i == latest_step and (kept := newest_part(messages[i]["reasoning_content"], room // 3)):
            message["reasoning_content"] = kept
        messages = [*messages[:i], message, *messages[i + 1:]]
        yield messages


def _cut_results(messages: list[dict[str, Any]], indexes: list[int], room: int,
                 cut: Callable[[str, int], str] = lambda text, limit: text[:limit] + TRIMMED_MARKER) -> list[dict[str, Any]]:
    """Cut the longest of these results until together they take at most `room` characters."""
    lengths = sorted(_length(messages[i].get("content")) for i in indexes)
    limit, left = 0, room
    for position, length in enumerate(lengths):
        limit = left // (len(lengths) - position)
        if length > limit:
            break
        left -= length
    limit = max(TOOL_RESULT_LIMIT, limit - len(TRIMMED_MARKER))
    return [{**m, "content": cut(m["content"], limit)}
            if i in indexes and _length(m.get("content")) > limit + len(TRIMMED_MARKER) else m
            for i, m in enumerate(messages)]


def _without_middle(text: str, limit: int) -> str:
    """A long pasted text keeps its beginning and its end, where the question usually is."""
    return f"{text[:limit * 2 // 3]}{TRIMMED_MARKER}\n{text[-(limit // 3):]}"


def fit_local_messages(
    messages: Any, tools: list[dict[str, Any]], protocol: str, overhead: int = DEFAULT_STEP_OVERHEAD,
    capacity: int | None = None, seen: tuple[int, int] = (0, 0),
) -> tuple[Any, dict[str, Any] | None]:
    """Chat path: send everything while it fits the selected model, shorten only when it does not.

    `capacity` is the model's window minus the reserved answer; unknown keeps the fixed local budget. An unchanged
    beginning also lets the model server reuse what it already read at the previous step. `seen`
    corrects the estimate with what the previous step really took.
    """
    if not isinstance(messages, list) or not messages or not all(isinstance(m, dict) for m in messages):
        return messages, None
    if capacity is not None and capacity <= LOCAL_STEP_TOKEN_BUDGET:
        capacity = None  # too small to plan with: the fixed budget keeps its behaviour
    budget = capacity or LOCAL_STEP_TOKEN_BUDGET

    def rough(text: str) -> int:
        return math.ceil(dense_tokens(text) * 1.05)

    def count(text: str) -> int:
        # The fixed budget was set in plain characters; only a real window needs the closer count.
        return corrected(rough(text), seen) if capacity is not None else estimate_tokens(len(text))

    def measured(sent: list[dict[str, Any]], payload: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        text = _prompt_text(sent, tools, protocol)
        tokens = count(text)
        return sent, {**payload, **size_breakdown(sent, tools, protocol), "estimated_tokens": tokens,
                      **({"rough_tokens": rough(text)} if capacity is not None else {}),
                      "over_budget": tokens + overhead > budget or len(text) > MAX_STEP_CHARS,
                      "trimmed_tool_results": _trimmed_count(sent),
                      "lost_text_chars": _lost_text_chars(messages, sent, tools, protocol)}

    _, whole = preserve_local_messages(messages, tools, protocol, overhead, budget)
    assert whole is not None
    sent, payload = measured(messages, whole)
    if capacity is not None and not payload["over_budget"]:
        return sent, payload

    for fewer in _giving_up_reasoning(messages, budget - overhead):
        messages = fewer
        sent, payload = measured(messages, whole)
        if capacity is not None and not payload["over_budget"]:
            return sent, payload

    def room_chars(current: list[dict[str, Any]]) -> int:
        """Characters this mix of text and numbers may take within the budget."""
        text = _prompt_text(current, tools, protocol)
        return min(MAX_STEP_CHARS, int(max(0, budget - overhead) * len(text) / max(1, count(text))))

    def settle(current: list[dict[str, Any]], sizes: dict[str, Any], role: str = "tool",
               cut: Callable[[str, int], str] = lambda text, limit: text[:limit] + TRIMMED_MARKER,
               ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        question = max((i for i, m in enumerate(current) if m.get("role") == "user"), default=-1)
        for _ in range(16):  # a little at a time: what remains can be denser than the whole was
            long_results = [i for i, m in enumerate(current) if m.get("role") == role and i != question
                            and _length(m.get("content")) > TOOL_RESULT_LIMIT]
            if not sizes["over_budget"] or not long_results:
                break
            kept = sum(_length(current[i]["content"]) for i in long_results)
            excess = max(len(_prompt_text(current, tools, protocol)) - MAX_STEP_CHARS,
                         sizes["estimated_tokens"] + overhead - budget, 0)
            current, sizes = measured(_cut_results(current, long_results, max(0, kept - excess - 200), cut), sizes)
        return current, sizes

    # Long results are cut first, so none pushes out what the turn already found. With a real window every result
    # shares the room; the small fixed budget keeps its own rules for the older ones.
    latest = max((i for i, m in enumerate(messages) if m.get("role") == "assistant"), default=-1)
    results = [i for i, m in enumerate(messages) if m.get("role") == "tool" and (capacity is not None or i > latest)]
    working = messages
    if results and payload["over_budget"]:
        room = room_chars(working)
        size = len(_prompt_text(working, tools, protocol))
        if size > room:
            others = size - sum(_length(messages[i].get("content")) for i in results)
            working = _cut_results(working, results, max(room - others - 300, int(room * 0.4)))
            if capacity is not None:
                sent, payload = settle(*measured(working, whole))
                if not payload["over_budget"]:
                    return sent, payload
                working = sent
    compacted, reduced = compact_local_messages(working, tools, protocol, overhead,
                                                estimate_tokens(room_chars(working)) + overhead)
    assert reduced is not None
    sent, payload = settle(*measured(compacted, reduced))
    if capacity is None:
        return sent, payload
    return settle(sent, payload, "user", _without_middle)  # last, the long texts of earlier questions
