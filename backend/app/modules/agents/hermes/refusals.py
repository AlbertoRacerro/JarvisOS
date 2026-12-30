"""Why a tool refused, in words the model can act on: which field is wrong and what it may be. Never the value sent."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterable
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError

_MAX_CHARS = 400
_reasons: OrderedDict[str, str] = OrderedDict()


def note_refusal(call_id: str, reason: str | Exception) -> None:
    """Keep the reason of this call until the supervisor answers it."""
    text = reason if isinstance(reason, str) else problem_text(reason)
    if text:
        _reasons[call_id] = text[:_MAX_CHARS]
        while len(_reasons) > 64:  # a call that was stopped never asks for its reason
            _reasons.popitem(last=False)


def note_kept_in(call_id: str, answer: dict[str, Any]) -> None:
    """Something that would have left this computer was stopped here: say why, or at least what to change."""
    note_refusal(call_id, str(answer.get("message") or "") or (
        "Stopped on this computer: the address or the words hold something private (a name of the project, a file "
        "path, a key). Nothing was sent. Ask again with general, public words."))


def take_refusal(call_id: str) -> str | None:
    return _reasons.pop(call_id, None)


def unknown_fields(given: Iterable[str], known: Iterable[str], what: str) -> str | None:
    """A field nobody reads would be lost in silence: say which one, and which exist."""
    names = list(known)
    wrong = [str(key)[:40] for key in given if key not in names]
    return f"{what} has no field {', '.join(wrong[:5])}; its fields are: {', '.join(names)}" if wrong else None


def problem_text(problem: Exception) -> str:
    if isinstance(problem, ValidationError):
        return "; ".join(f"{'.'.join(str(part) for part in item['loc']) or 'arguments'}: {item['msg']}"
                         for item in problem.errors(include_url=False, include_input=False, include_context=False)[:4])
    if isinstance(problem, HTTPException):
        detail: Any = problem.detail
        if isinstance(detail, dict):
            detail = detail.get("message") or detail.get("detail") or detail.get("code")
        return str(detail) if isinstance(detail, str) else ""
    return ""


# Every source failed at once: said plainly, or the model fills the gap from memory as if it had looked.
NO_INTERNET = (
    "Nothing on the internet answers: this computer seems to be offline. Tell the user in the first lines that nothing "
    "could be looked up. What you know by heart still helps, said as such; products, prices and links are only to be checked."
)


_CURL = "jarvis_shell can fetch it itself (curl -sL ADDRESS -o file, then pdftotext file - for a PDF, and grep for the part needed)"
# What can be done instead, by tool and by how the reading ended: said only where another tool really can do the job.
_OTHER_WAYS: dict[str, dict[str, str]] = {
    "jarvis_browser_page_read": {
        "blocked_by_challenge": "The site lets no program read this page. Look for the same content elsewhere with jarvis_web_search.",
        "browser_unavailable": "The page reader is not available here. " + _CURL + ".",
        "timeout": "The page did not load in time. " + _CURL + ", with a longer wait.",
        "error": "The page could not be read. " + _CURL + ".",
        "dns_resolution_failed": "The host name did not resolve: check the address, or search for the page with jarvis_web_search.",
    },
    "jarvis_paper_pdf_read": {
        "no_open_access_pdf": "No open copy of this paper is known. If you have the address of one, jarvis_browser_page_read or jarvis_shell (curl, pdftotext) reads it.",
        "no_text_layer": "The PDF is a scan without text. " + _CURL + ", then an OCR tool if one is installed.",
    },
    "jarvis_patent_read": {
        "source_unavailable": "The patent source did not answer. jarvis_browser_page_read can open the page of the patent (patents.google.com/patent/NUMBER).",
    },
    "jarvis_web_search": {
        "unavailable": "The search did not answer. If you know an address, jarvis_browser_page_read opens it.",
    },
}


def other_way(tool: str, payload: Any) -> str | None:
    """A sentence on why a technical failure happened and which other tool can do the job, when one can."""
    if not isinstance(payload, dict):
        return None
    ways = _OTHER_WAYS.get(tool.removeprefix("mcp__jarvis__"), {})
    return ways.get(str(payload.get("status") or payload.get("error") or ""))
