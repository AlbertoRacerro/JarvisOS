"""What a compaction must carry word for word, added by the harness after the summary is written.

Hermes ends every summary with sections it writes itself (anchor ids, the user's messages, how to search the session). The
model's own summary is a paraphrase, and a paraphrase of a formula is a different formula: a summary once gave a wrong form
of one and the model had to look for the original again. These sections are copied, not written by a model:

- the numbers the user gave, and the user's current message whole when Hermes had to cut it;
- the code of every calculation as it was last run, with what it printed;
- where the full originals can be reopened: archived results, pages and files read.

A section is only added when its text is not already in the summary, and a second compaction carries the first one's
sections forward instead of rewriting them.
"""

from __future__ import annotations

import json
import re
from typing import Any

NUMBERS_HEADING = "## Numbers You Were Given (the user's own lines, verbatim)"
CURRENT_HEADING = "## The User's Current Message (whole)"
CALCS_HEADING = "## Calculations You Rely On (exact code as last run, and what it printed)"
ORIGINALS_HEADING = "## Where The Originals Are"
CALC_BUDGET_CHARS = 16_000  # the code of the newest calculations; older ones stay as one line each
NUMBERS_BUDGET_CHARS = 8_000
RESULT_CHARS = 1_500
_CALC_TOOLS = ("jarvis_python", "calc_run")
_DIGIT = re.compile(r"\d")
_ARCHIVE = re.compile(r"(?:full result: |Testo completo in )(\S+?)(?=[\s.\])]|$)")
_ENTRY = "### ["
_SYNTHETIC = ("[System:", "[CONTEXT", "[PRIOR CONTEXT", "[IMPORTANT: Background", "[Your active task list",
              "[Planning state preserved", "[ASYNC DELEGATION", "[OUT-OF-BAND", "Cronjob Response:")


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
    return ""


def _real_user_text(turn: dict[str, Any]) -> str | None:
    if turn.get("role") != "user":
        return None
    text = _text(turn.get("content")).strip()
    return None if not text or text.startswith(_SYNTHETIC) or "CONTEXT COMPACTION" in text[:200] else text


def _block(text: str, heading: str) -> str:
    """What an earlier compaction wrote under `heading`."""
    start = text.find(heading)
    if start < 0:
        return ""
    rest = text[start + len(heading):]
    end = re.search(r"\n## ", rest)
    return (rest[:end.start()] if end else rest).strip("\n")


def _calls(turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every tool call of the region with its arguments, in order, and the tool's answer when it is there."""
    calls: dict[str, dict[str, Any]] = {}
    ordered: list[dict[str, Any]] = []
    for step, turn in enumerate(turns):
        if turn.get("role") == "assistant":
            for call in turn.get("tool_calls") or []:
                function = call.get("function") if isinstance(call, dict) else None
                if not isinstance(function, dict):
                    continue
                raw = function.get("arguments")
                try:
                    arguments = json.loads(raw) if isinstance(raw, str) and raw.strip() else raw
                except ValueError:
                    arguments = None
                item = {"tool": str(function.get("name") or "").removeprefix("mcp__jarvis__"), "step": step,
                        "arguments": arguments if isinstance(arguments, dict) else {}, "raw": raw, "result": None}
                ordered.append(item)
                if isinstance(call.get("id"), str):
                    calls[call["id"]] = item
        elif turn.get("role") == "tool" and turn.get("tool_call_id") in calls:
            calls[turn["tool_call_id"]]["result"] = _text(turn.get("content"))
    return ordered


def _numbers(turns: list[dict[str, Any]], summary: str) -> str:
    """The user's lines that hold a number, newest first, which the summary does not already carry."""
    lines: list[str] = []
    used = 0
    for turn in reversed(turns):
        text = _real_user_text(turn)
        if text is None:
            continue
        for line in reversed([row.strip() for row in text.splitlines()]):
            if line and _DIGIT.search(line) and line not in summary and line not in lines:
                if used + len(line) > NUMBERS_BUDGET_CHARS:
                    return "\n".join(f"> {row}" for row in lines)
                lines.append(line)
                used += len(line)
    return "\n".join(f"> {row}" for row in lines)


def _current_message(turns: list[dict[str, Any]], summary: str) -> str:
    for turn in reversed(turns):
        text = _real_user_text(turn)
        if text is not None:
            return "" if text in summary else text
    return ""


def _entry(call: dict[str, Any]) -> str:
    code = call["arguments"].get("code")
    body = code if isinstance(code, str) else (call["raw"] if isinstance(call["raw"], str) else json.dumps(call["arguments"]))
    result = (call["result"] or "").strip()
    shown = result[:RESULT_CHARS] + (f" [+{len(result) - RESULT_CHARS} characters in the original]" if len(result) > RESULT_CHARS else "")
    return (f"{_ENTRY}{call['tool']}] step {call['step']}\n~~~~\n{body.strip()}\n~~~~\n"
            + (f"printed: {shown}" if shown else "printed: nothing recorded"))


_TRAILER = "Older runs, not repeated here (the session holds them):"


def _signature(entry: str) -> str:
    return entry.partition("~~~~\n")[2].partition("\n~~~~")[0].strip()


def _label(entry: str) -> str:
    return entry[len(_ENTRY):].split("\n", 1)[0].replace("] step", " step")


def _split(block: str) -> tuple[list[str], list[str]]:
    """A calculations section as an earlier compaction wrote it: its entries, and its one-line older runs."""
    body, _, trailer = block.partition(_TRAILER)
    entries = [chunk.strip() for chunk in re.split(r"\n\n(?=### \[)", body) if chunk.strip().startswith(_ENTRY)]
    return entries, [row for row in trailer.splitlines() if row.startswith("- ")]


def _calculations(turns: list[dict[str, Any]], earlier: str = "") -> str:
    """The newest runs whole, then those of an earlier compaction, each code once; what does not fit is one line."""
    runs = [(call, _entry(call)) for call in reversed([item for item in _calls(turns) if item["tool"].endswith(_CALC_TOOLS)])]
    old_entries, old_lines = _split(earlier)
    candidates = [(_signature(entry), entry) for _call, entry in runs] + [(_signature(entry), entry) for entry in old_entries]
    seen: set[str] = set()
    full: list[str] = []
    lines: list[str] = []
    used = 0
    for signature, entry in candidates:
        if signature in seen:  # the same code again: the last run is the one that counts
            continue
        seen.add(signature)
        if used + len(entry) <= CALC_BUDGET_CHARS or not full:
            full.append(entry)
            used += len(entry)
        else:
            first = next((row.strip() for row in signature.splitlines() if row.strip()), "")
            lines.append(f"- {_label(entry)}: {first[:100]}")
    lines += [row for row in old_lines if row not in lines]
    return "\n\n".join(full) + (f"\n\n{_TRAILER}\n" + "\n".join(lines) if lines else "")


def _originals(turns: list[dict[str, Any]], summary: str) -> str:
    rows: dict[str, str] = {}
    for turn in reversed(turns):
        if turn.get("role") != "tool":
            continue
        text = _text(turn.get("content"))
        found = _ARCHIVE.search(text) if len(text) < 2_000 else None
        if found and found.group(1) not in summary:
            rows.setdefault(found.group(1), " ".join(text.split())[:140])
    for call in reversed(_calls(turns)):
        for key in ("url", "path", "document"):
            where = call["arguments"].get(key)
            if isinstance(where, str) and where.strip() and where.strip() not in summary:
                rows.setdefault(where.strip(), f"{call['tool']}, step {call['step']}: read it again with the same tool")
    return "\n".join(f"- `{where}`: {what}" for where, what in rows.items())


def _older(turns: list[dict[str, Any]], heading: str) -> str:
    """The same section as an earlier compaction wrote it, which is part of this region."""
    return next((block for turn in turns if (block := _block(_text(turn.get("content")), heading))), "")


def work_sections(turns: list[dict[str, Any]], summary: str) -> str:
    """The sections to put after `summary`; "" when it already holds everything."""
    parts: list[str] = []
    if CURRENT_HEADING not in summary and (current := _current_message(turns, summary)):
        parts.append(f"{CURRENT_HEADING}\n{current}")
    if NUMBERS_HEADING not in summary and (numbers := _numbers(turns, summary)):
        parts.append(f"{NUMBERS_HEADING}\n{numbers}")
    if CALCS_HEADING not in summary and (calculations := _calculations(turns, _older(turns, CALCS_HEADING))):
        parts.append(f"{CALCS_HEADING}\n{calculations}")
    if ORIGINALS_HEADING not in summary:
        originals = _originals(turns, summary)
        earlier = _older(turns, ORIGINALS_HEADING)
        if earlier:
            old = [row for row in earlier.splitlines() if row.startswith("- `") and row not in originals]
            originals = "\n".join(row for row in [*originals.splitlines(), *old] if row)
        if originals:
            parts.append(f"{ORIGINALS_HEADING}\n"
                         "Open a file with jarvis_consult_read (id = the file name), a page or file with the tool that read it. "
                         "Do it only for a detail this summary does not have.\n" + originals)
    return "".join(f"\n\n{part}" for part in parts)


def keep_the_work(compressor: Any) -> None:
    """After Hermes has finished a summary, the harness adds what must be exact."""
    if getattr(compressor, "_jarvis_keeps_the_work", False):
        return
    augment = compressor._augment_summary_lean

    def augmented(summary: str, turns: list[dict[str, Any]]) -> str:
        done = augment(summary, turns)
        try:
            return done + work_sections([turn for turn in turns if isinstance(turn, dict)], done)
        except Exception:  # noqa: BLE001 - a summary without these sections is better than no summary
            return done

    compressor._augment_summary_lean = augmented
    compressor._jarvis_keeps_the_work = True
