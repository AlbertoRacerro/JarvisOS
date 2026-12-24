"""An agent step as real conversation turns, so a local engine continues from the step before.

A step travels through Jarvis as one text: `{"messages": [...], "tools": [...]}` and the reply
protocol. Sent like that, everything after the first change is read again at every step. As turns, what never changes
(instructions, tools, protocol) comes first and each step only adds to the end; the model also finds its own earlier
reasoning where it is used to having it.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

PLAN_HEADER = "[Active turn plan]"
PROTOCOL_END = 'or {"answer":"<final answer>"}.'


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _step(prompt: str) -> tuple[list[dict[str, Any]], list[Any], str] | None:
    try:  # only from the very start: the same words quoted further on are content, never a conversation
        body, end = json.JSONDecoder().raw_decode(prompt)
    except ValueError:
        return None
    messages, tools = (body.get("messages"), body.get("tools") or []) if isinstance(body, dict) else (body, [])
    if not isinstance(messages, list) or not all(isinstance(item, dict) and "role" in item for item in messages):
        return None
    return messages, tools, prompt[end:].strip()


def _native_call(call: dict[str, Any]) -> dict[str, Any]:
    """A server refuses the whole conversation for one call whose arguments are not an object, such as a shortened one."""
    function = call.get("function") or {}
    arguments = function.get("arguments")
    try:
        parsed = json.loads(arguments) if isinstance(arguments, str) else arguments
    except ValueError:
        parsed = arguments
    if not isinstance(parsed, dict):
        parsed = {"shortened": str(parsed)} if parsed else {}
    return {"type": "function", **call, "function": {**function, "arguments": _compact(parsed)}}


def _native_assistant(message: dict[str, Any]) -> dict[str, Any]:
    turn = {"role": "assistant", "content": message.get("content") or ""}
    if message.get("tool_calls"):
        turn["tool_calls"] = [_native_call(call) for call in message["tool_calls"]]
    if message.get("reasoning_content"):
        turn["reasoning_content"] = message["reasoning_content"]
    return turn


def _one_schema(variants: list[dict[str, Any]]) -> dict[str, Any]:
    """A tool with one schema per view, as the single one a `tools` field has room for: every view stays on offer."""
    if len(variants) == 1:
        return variants[0]
    properties: dict[str, list[Any]] = {}
    for variant in variants:
        for name, value in (variant.get("properties") or {}).items():
            if value not in properties.setdefault(name, []):
                properties[name].append(value)
    merged: dict[str, Any] = {}
    for name, values in properties.items():
        if all(isinstance(value, dict) and "const" in value for value in values):
            merged[name] = {"enum": [value["const"] for value in values]}
        else:
            merged[name] = values[0] if len(values) == 1 else {"anyOf": values}
    required = [name for name in variants[0].get("required") or []
                if all(name in (variant.get("required") or []) for variant in variants)]
    return {"type": "object", "properties": merged, "required": required}


def native_tools(prompt: str, schema: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The step's tools as the request field of a model that calls them in its own format; arguments as in the schema."""
    parsed = _step(prompt)
    try:
        branches = (schema or {})["oneOf"][1]["properties"]["tool_calls"]["items"]["anyOf"]
        found: dict[str, list[dict[str, Any]]] = {}
        for branch in branches:
            found.setdefault(branch["properties"]["name"]["const"], []).append(branch["properties"]["arguments"])
        arguments = {name: _one_schema(variants) for name, variants in found.items()}
    except (KeyError, IndexError, TypeError):
        arguments = {}
    return [{"type": "function", "function": {
        "name": tool["name"], "description": tool.get("description") or "",
        "parameters": arguments.get(tool["name"]) or {
            "type": "object", "properties": {name: {"description": str(kind)}
                                             for name, kind in (tool.get("parameters") or {}).items()},
            "required": tool.get("required") or []},
    }} for tool in (parsed[1] if parsed else []) if isinstance(tool, dict) and tool.get("name")]


def _assistant(message: dict[str, Any]) -> dict[str, Any]:
    calls = []
    for call in message.get("tool_calls") or []:
        function = call.get("function") or {}
        arguments = function.get("arguments")
        try:
            arguments = json.loads(arguments) if isinstance(arguments, str) else arguments
        except ValueError:
            pass
        calls.append({"name": function.get("name"), "arguments": arguments})
    said = message.get("content") or ""
    turn = {"role": "assistant", "content": _compact({"tool_calls": calls}) if calls else said}
    if calls and said:
        turn["content"] = f"{said}\n{turn['content']}"
    if message.get("reasoning_content"):
        turn["reasoning_content"] = message["reasoning_content"]
    return turn


def with_native_calls(text: str, calls: Any) -> str:
    """Tool calls a model made in its own format, written the way the agent reads them: the calls and nothing else, as
    words beside them would hide them from it."""
    if not isinstance(calls, list) or not calls:
        return text
    written = _assistant({"tool_calls": [call for call in calls if isinstance(call, dict)]})
    return str(written["content"])


def conversation_turns(
    prompt: str, images: Sequence[dict[str, Any]] = (), native: bool = False,
) -> list[dict[str, Any]] | None:
    """The same step as turns, nothing left out; None when the text is not an agent step. Images go with the question:
    the last thing the user said before the work on it began. `native`: tools and calls travel in their own fields."""
    parsed = _step(prompt)
    if parsed is None:
        return None
    messages, tools, protocol = parsed
    fixed: list[str] = []
    plan, question, working = "", None, False
    turns: list[dict[str, Any]] = []
    for message in messages:
        role, content = message["role"], message.get("content") or ""
        if role in {"system", "developer"}:
            content, header, saved = content.partition(PLAN_HEADER)  # it changes as the work goes on: it goes last
            plan = f"{header}{saved}" if header else plan
            if not turns:
                fixed.append(content.strip())
            elif content.strip():
                turns.append({"role": "user", "content": f"[Jarvis] {content.strip()}"})
        elif role == "assistant":
            working = bool(message.get("tool_calls"))
            turns.append(_native_assistant(message) if native else _assistant(message))
        elif role == "tool":
            turns.append({"role": "tool", "tool_call_id": str(message.get("tool_call_id") or "call"), "content": content})
        else:
            if not working:
                question = len(turns)
            turns.append({"role": "user", "content": content})
    if question is None:
        return None
    if images:
        turns[question]["content"] = [{"type": "text", "text": turns[question]["content"]}, *images]
    if tools and not native:
        fixed.append(f"Tools: {_compact(tools)}")
    rules, end, asked = protocol.partition(PROTOCOL_END)
    fixed.append(rules + end if end and not native else "")
    # What is added for this step alone, such as a note or a request to go on, stays the last thing read.
    if last := "\n\n".join(part for part in (plan.strip(), (asked if end else protocol).strip()) if part):
        turns.append({"role": "user", "content": last})
    return [{"role": "system", "content": "\n\n".join(part for part in fixed if part)}, *turns]

