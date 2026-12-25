"""Run the Process flowsheet for the chat: the same background solve as the page's Run button, then its results."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from app.modules.process_stack import draft, run_compare, solve_jobs

logger = logging.getLogger(__name__)


def _values(rows: dict[str, Any]) -> dict[str, str]:
    """Only what was computed, as value and unit; what is missing is said once by the state."""
    return {name: f"{item['value']:.6g} {item.get('unit') or ''}".strip() for name, item in rows.items()
            if isinstance(item, dict) and isinstance(item.get("value"), (int, float))}


def solve_and_read(workspace_id: str, draft_id: str, revision: str, *, stopped: Callable[[], bool]) -> dict[str, Any]:
    """What this run gave, or why it did not run; an edit made before it stays made whatever happens here."""
    try:
        head = draft.projection(workspace_id, draft_id)["revision"]
        if revision != head:
            return {"state": "not_run", "reason": f"the flowsheet has moved on: read it again and use revision {head}"}
        solve = solve_jobs.start(workspace_id, draft_id, revision)
        run_id = solve["run_id"]
        while solve["live"]:
            if stopped():
                solve_jobs.stop(workspace_id, draft_id, run_id)
                return {"run_id": run_id, "state": "stopped"}
            time.sleep(0.3)
            solve = solve_jobs.status(workspace_id, draft_id, run_id)
        view = draft.run_results(workspace_id, draft_id, run_id)
    except draft.DraftError as exc:
        return {"state": "not_run", "reason": str(exc)}
    except Exception as exc:  # noqa: BLE001 - reported to the model, never lost with the edit before it
        logger.exception("The flowsheet run asked in chat failed")
        return {"state": "failed", "reason": f"{type(exc).__name__}: {exc}"[:500]}
    streams = {tag: {"from": row["from"], "to": row["to"], **_values(row),
                     "mass_fractions": _values(row["mass_fractions"]), "culture": _values(row["culture"] or {})}
               for tag, row in view["streams"].items()}
    units = {tag: {"type": row["type"], **({"error": row["error"]} if row["error"] else {}), **_values(row["quantities"])}
             for tag, row in view["units"].items()}
    outcome = view["outcome"]
    return {"run_id": run_id, "revision": revision, "state": outcome["state"], "message": outcome.get("message"),
            **({"values": "last iterate, not a solution"} if outcome["state"] != "converged" else {}),
            **({"culture_failure": view["culture_failure"]} if view.get("culture_failure") else {}),
            **run_compare.for_the_model(view), "streams": streams, "units": units,
            "findings": [f"{item.get('object') or 'flowsheet'}: {item['message']}" for item in view["findings"]
                         if item.get("severity") in {"blocker", "error", "warning"}]}
