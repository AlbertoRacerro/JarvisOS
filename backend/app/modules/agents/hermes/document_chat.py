"""Private operator folders for a read-only local chat. Never accept a root from the model."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from app.modules.ai.agent_contracts import CapabilityGrantRef


def document_roots() -> dict[str, Path]:
    """The launcher supplies a private JSON object mapping short names to absolute directories."""
    try:
        raw = json.loads(os.getenv("JARVISOS_DOCUMENT_ROOTS", "{}"))
    except ValueError:
        return {}
    if not isinstance(raw, dict) or len(raw) > 48:
        return {}
    roots: dict[str, Path] = {}
    for alias, value in raw.items():
        if not re.fullmatch(r"[\w-][\w .-]{0,62}", alias) or not isinstance(value, str) or "\0" in value:
            return {}
        path = Path(value)
        if (not path.is_absolute() or len(path.parts) < 3 or ".." in path.parts
                or path.parts[1] in {"dev", "proc", "sys", "run", "etc", "root"}
                or path == Path.home() or (path.parts[1] == "mnt" and len(path.parts) < 4)):
            return {}
        roots[alias] = path
    return roots


def _portable(text: str) -> str:
    text = text.replace("\\", "/")
    text = re.sub(r"(?i)file:/+(?=[a-z]:/)", "", text)
    text = re.sub(r"(?i)(?<!/)(?:file:)?/{2,}wsl[.]localhost/[^/]+/", "/", text)
    text = re.sub(r"(?i)file:/+", "/", text)
    text = re.sub(r"(?i)(?:^|(?<=\s)|(?<=/))([a-z]):/", lambda m: "/mnt/" + m[1].lower() + "/", text)
    return text.replace("~/", Path.home().as_posix() + "/").replace("%20", " ")


def document_request(prompt: str) -> bool:
    roots = document_roots()
    if not roots:
        return False
    text = _portable(prompt).casefold()
    if re.search(r"^/files?\b|\b(?:file locali|documenti locali|local files|file del (?:mio )?pc)\b", text):
        return True
    reading = re.search(r"\b(?:legg\w*|apri\w*|cerca\w*|trova\w*|cartell\w*|file|document\w*|read|folder|find)\b", text)
    for alias, path in roots.items():
        if path.as_posix().casefold() in text:
            return True
        if re.search(rf"(?<![\w-]){re.escape(alias.casefold())}(?![\w-])" + ("" if reading else "/"), text):
            return True
    return False


def relative_document_path(value: str, roots: dict[str, Path]) -> str:
    """Translate a pasted local path only if a configured root contains it. Never open it here."""
    text = _portable(value)
    for alias, path in sorted(roots.items(), key=lambda pair: -len(pair[1].parts)):
        for prefix in (path.as_posix(), alias):
            if text[:len(prefix)].casefold() == prefix.casefold() and text[len(prefix):len(prefix)+1] in {"", "/"}:
                return alias + text[len(prefix):]
    return value


def documents_only(grants: dict[str, CapabilityGrantRef]) -> bool:
    return any(g.constraints.get("local_documents") is True for g in grants.values())


def document_tool(tool: dict[str, Any]) -> dict[str, Any]:
    """Narrow the existing broker schema to the one scope the current grant allows."""
    from copy import deepcopy

    result = deepcopy(tool)
    function = result["function"]
    function["description"] = "Read local documents by folder alias, list names or search content."
    props = function["parameters"]["properties"]
    props.pop("scope", None)
    props.pop("pack_id", None)
    props["op"]["enum"] = ["list", "read", "search"]
    return result
