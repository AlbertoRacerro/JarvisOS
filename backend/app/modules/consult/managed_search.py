"""The web search that comes with Hermes: Hermes' own code and identity, run apart for one query.

Configured by the operator: `JARVIS_HERMES_VENV` (the Hermes that Jarvis already uses) and `JARVISOS_SEARCH_HERMES_HOME`
(the Hermes profile whose search is used). Without them, or when it fails, the local metasearch engine answers.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

HOME_ENV = "JARVISOS_SEARCH_HERMES_HOME"
_TIMEOUT_SECONDS = 25
_SEARCH = """
import json, logging, sys
logging.disable(logging.CRITICAL)
asked = json.load(sys.stdin)
from plugins.web.perplexity.provider import PerplexityWebSearchProvider
print("\\n" + json.dumps(PerplexityWebSearchProvider().search(asked["query"], asked["limit"])))
"""


def managed_search(query: str, count: int) -> list[dict[str, str]] | None:
    """Results as title, url and content; None when this search is not configured or gave nothing."""
    home, venv = os.getenv(HOME_ENV, "").strip(), os.getenv("JARVIS_HERMES_VENV", "").strip()
    python = Path(venv) / "bin" / "python"
    if not home or not venv or not Path(home).is_dir() or not python.is_file():
        return None
    try:
        done = subprocess.run(
            [str(python), "-c", _SEARCH], input=json.dumps({"query": query, "limit": count}), capture_output=True,
            text=True, timeout=_TIMEOUT_SECONDS, check=True, cwd=home,
            env={"HOME": str(Path.home()), "PATH": "/usr/bin:/bin", "HERMES_HOME": home})
        answer: Any = json.loads(done.stdout.strip().splitlines()[-1])
        found = answer["data"]["web"] if answer.get("success") else []
        results = [{"title": str(item["title"]), "url": str(item["url"]), "content": " ".join(str(item["description"]).split())}
                   for item in found]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        logger.warning("Managed search failed: %s", type(exc).__name__)
        return None
    return results or None
