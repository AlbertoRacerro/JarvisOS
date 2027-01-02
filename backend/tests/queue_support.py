"""Stored composer interaction fixtures for offline queue tests."""

import hashlib

from app.core.database import open_sqlite_connection
from app.modules.ai.composer_session import ORIGIN_DIRECT_HUMAN_COMPOSER
from app.modules.ai.token_flow_service import create_flow_in_transaction

NOW = "2027-01-01T06:00:00Z"


def seed_interaction(
    *,
    thread_id: str = "th-1",
    interaction_id: str = "int-1",
    request_id: str = "req-1",
    user_text: str = "Keep the CFD solver deterministic and report every proof.",
    origin_kind: str | None = ORIGIN_DIRECT_HUMAN_COMPOSER,
    verbatim_sha256: str | None = None,
    verbatim_bytes: int | None = None,
) -> tuple[str, int]:
    raw = user_text.encode("utf-8")
    sha = hashlib.sha256(raw).hexdigest() if verbatim_sha256 is None else verbatim_sha256
    nbytes = len(raw) if verbatim_bytes is None else verbatim_bytes
    with open_sqlite_connection() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO ai_threads (id, workspace_id, title, created_at, last_activity_at) "
            "VALUES (?, 'ws1', 'Thread', ?, ?)",
            (thread_id, NOW, NOW),
        )
        flow_id = create_flow_in_transaction(
            conn,
            task_kind="general",
            requested_route_class="local:llamacpp",
            workspace_id="ws1",
        )
        idx = int(
            conn.execute(
                "SELECT COALESCE(MAX(interaction_index), -1) + 1 FROM ai_thread_interactions WHERE thread_id=?",
                (thread_id,),
            ).fetchone()[0]
        )
        conn.execute(
            "INSERT INTO ai_thread_interactions "
            "(id, thread_id, request_id, request_digest, interaction_index, user_text, flow_id, "
            "persistence_state, origin_kind, verbatim_sha256, verbatim_bytes, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'captured', ?, ?, ?, ?, ?)",
            (
                interaction_id,
                thread_id,
                request_id,
                f"sha256:{sha}",
                idx,
                user_text,
                flow_id,
                origin_kind,
                sha,
                nbytes,
                NOW,
                NOW,
            ),
        )
        conn.commit()
    return sha, nbytes
