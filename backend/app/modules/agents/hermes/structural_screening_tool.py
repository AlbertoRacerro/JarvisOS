"""Hermes ``jarvis_structural_screening_read`` tool (Spec 501)."""
from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError

from app.modules.ai.agent_contracts import StructuredToolCall
from app.modules.bluecad.structural_screening import (
    StructuralScreeningInput,
    run_workspace_structural_screening,
)


def dispatch_structural_screening_read_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
) -> tuple[dict[str, Any] | None, str]:
    """Run deterministic closed-form structural screening for a workspace."""
    args = dict(call.arguments or {})
    try:
        screening_input = StructuralScreeningInput.model_validate(args)
        result = run_workspace_structural_screening(workspace_id, screening_input)
        return result.model_dump(mode="json"), error
    except (ValidationError, ValueError):
        return None, "invalid_arguments"
    except HTTPException as exc:
        if exc.status_code == 404:
            return None, "not_found"
        if exc.status_code == 422:
            return None, "invalid_arguments"
        return None, "structural_screening_unavailable"
    except (sqlite3.Error, OSError):
        return None, "structural_screening_unavailable"
