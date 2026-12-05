"""Offline validation of the public general-web benchmark set."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.benchmarks.agent_eval import standard  # noqa: E402

CASES = _REPO_ROOT / "scripts/benchmarks/agent_eval/general_web_430.json"


def test_public_cases_are_checkable_and_require_guarded_search():
    data = json.loads(CASES.read_text(encoding="utf-8"))
    assert standard.validate_task_file(data)
    assert data["cloud_ok"] is True
    assert 2 <= len(data["tasks"]) <= 5
    for task in data["tasks"]:
        assert "web" not in task["prompt"].lower()
        assert any(check == {"kind": "tool_called", "tool": "jarvis_web_search"}
                   for check in task["checks"])
        source = urlsplit(task["provenance"]["source"])
        assert source.scheme == "https" and source.hostname in {
            "www.bipm.org", "www.giss.nasa.gov", "www.usgs.gov",
        }
        assert task["provenance"]["source"] in task["reference"]
