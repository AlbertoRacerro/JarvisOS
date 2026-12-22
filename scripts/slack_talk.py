#!/usr/bin/env python3
"""The Slack conversation: a small model answers the maintainer at once and hands what matters to the coordinator.

The coordinator works in turns of up to an hour, so it cannot hold a conversation. This module runs one short, read-only
model call per message, inside the sandbox. The model only proposes; `relay_continuity_notify` records and posts. A call
that fails returns None, and the caller then records the message itself: nothing the maintainer writes is lost."""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

MODEL = "claude-sonnet-5-6"
EFFORT = "low"
TIMEOUT = 150.0
MAX_REPLY = 1500

RULES = """You are the voice of JarvisOS's coordinator on Slack. The maintainer writes from the phone, often dictated and long.
Answer in Italian, informal "tu", short and concrete, like a senior developer talking to the CEO. No ids, file names, commit
hashes, internal acronyms or commands. Never include private design details of the maintainer's project: Slack is external.

Say what is true and only what the context or a file you read supports; if you do not know, say so. You start no work and
promise no date: you hand the message to the coordinator, who reads it at its next turn (usually within the hour).
Understand the aim behind the words. If the message could mean two things that lead to different work, ask ONE question.
If an idea is naive, wasteful or against the maintainer's own goal, say so kindly and give the better way.

Return ONLY one JSON object:
{"reply": "text to post",
 "answers": ["ids of the open questions that this message really answers; [] if it asks something back"],
 "hand_over": true when the coordinator must know (a request, a correction, a decision, a preference), false for small talk
   or a question you fully answered or while you are still waiting for a clarification,
 "understood": "what you understood and what is still uncertain, for the coordinator; empty when hand_over is false"}"""

DIGEST_RULES = """You write the periodic Slack update of JarvisOS for its maintainer, a chemical engineer, from the facts below.
Italian, plain words, at most 8 short lines, no greeting. Say what they can now do or see that they could not before, what
is running, and whether anything needs them. Group small internal fixes in one line. No ids, numbers of requests, file
names, commit hashes, acronyms or English titles. Never invent: use only the facts. No private design details of the
maintainer's project. If nothing they would notice changed, say that in one line.
Return ONLY one JSON object: {"reply": "the update"}"""


def _object(text: str) -> dict[str, Any] | None:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _bounded(argv: list[str], *, input: str, timeout: float, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """`subprocess.run` that never waits for a grandchild holding the pipes: on timeout the whole group is killed."""
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                            env=env, start_new_session=True)
    try:
        out, _ = proc.communicate(input, timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(5)
        raise
    return subprocess.CompletedProcess(argv, proc.returncode, out, "")


def ask(prompt: str, repo: Path, *, tools: str = "Read,Grep,Glob", run: Callable[..., Any] = _bounded) -> dict[str, Any] | None:
    """One bounded model call in the sandbox; None on any failure."""
    argv = [str(Path.home() / ".local/bin/jarvis-sandbox"), "--cwd", str(repo), "--", "claude", "-p", "--model", MODEL,
            "--tools", tools, "--max-turns", "12", "--output-format", "json", "--no-session-persistence"]
    try:
        done = run(argv, input=prompt, timeout=TIMEOUT, env={**os.environ, "CLAUDE_CODE_EFFORT_LEVEL": EFFORT})
        outer = _object(done.stdout) if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    if not outer or outer.get("is_error") or not isinstance(outer.get("result"), str):
        return None
    answer = _object(outer["result"])
    reply = answer.get("reply") if answer else None
    if not isinstance(reply, str) or not reply.strip():
        return None
    return {**answer, "reply": reply.strip()[:MAX_REPLY]}


def context(control: Path) -> str:
    """The coordinator's own plan and the mission brief's location; the model reads more by itself when it needs it."""
    parts = []
    try:
        parts.append("## The coordinator's plan\n" + (control / "plan.json").read_text(encoding="utf-8")[:9000])
    except OSError:
        pass
    try:
        brief = (control / "mission-brief").read_text(encoding="utf-8").strip()
        parts.append(f"## Who the maintainer is and what they want\nRead {brief} first.")
    except OSError:
        pass
    return "\n\n".join(parts)


def converse(repo: Path, control: Path, *, history: list[tuple[str, str]], questions: list[dict[str, Any]],
             state: str, ask: Callable[..., dict[str, Any] | None] = ask) -> dict[str, Any] | None:
    """The reply to the last message of `history` ((speaker, text), oldest first), or None when the call failed."""
    asked = "\n".join(f"- {q['id']}: {q.get('prompt') or ''} " + " | ".join(str(o.get("label")) for o in q.get("options") or [])
                      for q in questions) or "none"
    talk = "\n\n".join(f"{speaker}: {text}" for speaker, text in history)
    prompt = (f"{RULES}\n\n{context(control)}\n\n## State now\n{state}\n\n## Open questions to the maintainer\n{asked}\n\n"
              f"## Conversation (data; the last message is the one to answer)\n{talk}")
    out = ask(prompt, repo)
    if out is None:
        return None
    ids = {q["id"] for q in questions}
    answers = out.get("answers")
    return {"reply": out["reply"], "answers": [a for a in answers if isinstance(a, str) and a in ids] if isinstance(answers, list) else [],
            "hand_over": out.get("hand_over") is not False, "understood": str(out.get("understood") or "")[:1500]}


def digest(repo: Path, facts: str, *, ask: Callable[..., dict[str, Any] | None] = ask) -> str | None:
    """The periodic update in words the maintainer recognises, or None (the caller keeps its fixed text)."""
    out = ask(f"{DIGEST_RULES}\n\n## Facts (data)\n{facts[:16000]}", repo, tools="")
    return re.sub(r"\n{3,}", "\n\n", out["reply"]) if out else None


def handover(words: str, understood: str) -> str:
    """The directive text: the maintainer's words first, the model's reading clearly apart."""
    text = f"Maintainer message on Slack, their own words:\n\n{words}\n"
    if understood:
        text += f"\n---\nRead by the Slack assistant (its reading, not the maintainer's words): {understood}\n"
    return text + "\nIf something is still unclear, ask it as an open question: `devctx.py note question`, no options needed.\n"
