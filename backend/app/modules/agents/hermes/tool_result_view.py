"""What a local model reads of the results of Jarvis' own tools.

Hermes puts every ``mcp_*`` result between ``untrusted_tool_result`` tags, and our tool layer wraps the answer in its own
envelope (JSON in a JSON string, every quote escaped). For the tools whose content Jarvis itself computes or keeps that
is noise, and the "external source" label makes the model rebuild by hand numbers it already has. Only the copy sent to
the model is changed; the stored messages (compaction, provenance, number checks) stay as they are, and the change
depends on one message alone, so the start of the conversation is the same at every step.
"""

from __future__ import annotations

import json
import re
from typing import Any

# Tools whose result holds only what Jarvis computed or keeps. Anything that can carry outside text (web, pages, papers,
# patents, shell, repo and file reads, knowledge, memory, consults, frontier answers) is not here and stays wrapped.
OWN_TOOLS = frozenset({
    "formulas", "python", "bench_read", "bench_run", "records_read", "records_act", "process_read", "process_act",
    "economics_read", "economics_act", "materials_read", "materials_act", "queue_read", "queue_act",
    "structural_screening_read", "design_datasheet_read", "turn_plan", "take_back",
})
_OPEN = re.compile(r'\A<untrusted_tool_result source="([^"\n]*)">\nThe following content was retrieved from an external '
                   r'source\.[^\n]*\n\n')
_CLOSE = "\n</untrusted_tool_result>"
_TOKEN = re.compile(r"untrusted_tool_result", re.IGNORECASE)


def _base(name: object) -> str:
    return str(name).removeprefix("mcp__jarvis__").removeprefix("jarvis_")


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _useful(body: str) -> str:
    """The part of one result worth reading: its text, its data, or why it failed."""
    try:
        outer = json.loads(body)
        envelope = json.loads(outer["result"]) if isinstance(outer, dict) and set(outer) == {"result"} else None
    except (ValueError, TypeError):
        return body
    if not (isinstance(envelope, dict) and {"status", "capability_id"} <= set(envelope)):
        return body
    if envelope["status"] != "succeeded":
        said = " ".join(str(part) for part in (envelope["status"], envelope.get("error_code"), envelope.get("message")) if part)
        return said if envelope.get("result") is None else f"{said}\n{_compact(envelope['result'])}"
    result = envelope.get("result")
    extras = {key: envelope[key] for key in ("result_artifact", "evidence_refs") if envelope.get(key)}
    if extras:
        return _compact({"result": result, **extras})
    if isinstance(result, dict) and set(result) == {"text"} and isinstance(result["text"], str):
        return result["text"]
    return "ok" if result is None else _compact(result)


def _plain(message: dict[str, Any]) -> dict[str, Any]:
    content = message.get("content")
    if message.get("role") != "tool" or not isinstance(content, str):
        return message
    named = {_base(message[key]) for key in ("name", "tool_name") if message.get(key)}
    found = _OPEN.match(content)
    if found is None or not content.endswith(_CLOSE):
        body = content if named and named <= OWN_TOOLS else None  # too short to have been wrapped
    elif _base(found[1]) in OWN_TOOLS and named <= {_base(found[1])}:
        body = content[found.end():-len(_CLOSE)]
        if _TOKEN.search(body):  # a tag inside the content: not a result we can vouch for
            return message
    else:
        return message
    return message if body is None else {**message, "content": _useful(body)}


def for_the_model(messages: Any) -> Any:
    """The messages as the local model reads them: our own tools' results without the outside-source label and envelope."""
    if not isinstance(messages, list):
        return messages
    return [_plain(message) if isinstance(message, dict) else message for message in messages]
