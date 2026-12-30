"""The one place where a text that does not fit the model's window is shortened.

Everything that fits arrives whole; only the window of the loaded model, read from the engine, bounds a step. When one
text cannot fit even after the older parts were compacted, as much of it as fits is given, the notice says how much is
missing and why, and the whole original is kept in a file the model can search (shell grep) or open in parts
(jarvis_consult_read, id = the file name). New results that do not fit are read in parts first (batch_reading).
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from app.core.paths import build_paths

TRIMMED_MARKER = " \u2026[trimmed]"
_KEPT_IN = re.compile(r"id = ([0-9a-f]{32}\.txt)\)\.")


def spillover_folder() -> Path:
    folder = build_paths().data_root / "hermes" / "cache" / "spillover"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def save_whole(text: str) -> str:
    """Keep the original in a file, and say where it is and how to search or open it."""
    name = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:32] + ".txt"
    try:
        path = spillover_folder() / name
        if not path.exists():
            path.write_text(text, encoding="utf-8")
    except OSError:
        return "The whole text could not be saved to a file."
    return (f"Whole text, {len(text)} characters: {path} (search it with jarvis_shell grep, or open it in parts with "
            f"jarvis_consult_read, id = {name}).")


def _original(text: str) -> str:
    """The text itself or, when it was shortened here before, the original: a second cut must not pass for the whole."""
    for name in _KEPT_IN.findall(text) if TRIMMED_MARKER in text else ():
        try:
            whole = (spillover_folder() / name).read_text(encoding="utf-8")
        except OSError:
            continue
        if whole.startswith(text.partition(TRIMMED_MARKER)[0]):
            return whole
    return text


def keep_whole(text: str, limit: int, *, middle: bool = False) -> str:
    """`text` cut to `limit` characters (a beginning and an end when `middle`), its full original saved in a file."""
    text = _original(text)
    where = save_whole(text)

    def build(keep: int) -> str:
        head = text[:keep * 2 // 3] if middle else text[:keep]
        tail = text[-(keep // 3):] if middle and keep >= 3 else ""
        note = (f"{TRIMMED_MARKER} {len(text) - len(head) - len(tail)} of {len(text)} characters are not shown: "
                f"they do not fit the model's window. {where}")
        return f"{head}{note}\n{tail}" if tail else f"{head}{note}"

    result = build(limit)
    return build(max(0, limit - (len(result) - limit))) if len(result) > limit else result
