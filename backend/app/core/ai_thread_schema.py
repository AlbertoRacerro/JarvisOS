from app.core.schema import SCHEMA_BUBU_TURN_EXTRAS_MIGRATION_ID, SCHEMA_BUBU_TURN_EXTRAS_MIGRATION_NAME

AI_THREAD_SCHEMA_MIGRATION_ID = "0013_ai_threads_0"
AI_THREAD_SCHEMA_MIGRATION_NAME = "Workspace AI thread persistence and canonical flow linkage"
AI_THREAD_SCHEMA_MIGRATION_RECORD = {
    "migration_id": AI_THREAD_SCHEMA_MIGRATION_ID,
    "name": AI_THREAD_SCHEMA_MIGRATION_NAME,
    "checksum": None,
}

# BUBU-2: the per-turn page description / screenshot table is its own additive step.
AI_THREAD_TURN_EXTRAS_MIGRATION_RECORD = {
    "migration_id": SCHEMA_BUBU_TURN_EXTRAS_MIGRATION_ID,
    "name": SCHEMA_BUBU_TURN_EXTRAS_MIGRATION_NAME,
    "checksum": None,
}

PAPER_SKETCH_MIGRATION_RECORD = {
    "migration_id": "0051_paper_sketch_chat",
    "name": "Conversation-bound paper sketch revisions and confirmation",
    "checksum": None,
}

AI_THREAD_SCHEMA_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS paper_sketch_threads (
        workspace_id TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        current_revision TEXT NOT NULL,
        confirmed_revision TEXT,
        destination TEXT CHECK (destination IN ('cad', 'process')),
        handoff_state TEXT NOT NULL DEFAULT 'idle'
            CHECK (handoff_state IN ('idle', 'reserved', 'done', 'dismissed', 'failed')),
        handoff_result TEXT,
        base_revision TEXT,
        draft_id TEXT,
        expires_at TEXT NOT NULL,
        PRIMARY KEY (workspace_id, thread_id),
        FOREIGN KEY (workspace_id) REFERENCES workspaces(id),
        FOREIGN KEY (thread_id) REFERENCES ai_threads(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS paper_sketch_revisions (
        revision TEXT PRIMARY KEY,
        workspace_id TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        source_interaction_id TEXT NOT NULL,
        parent_revision TEXT,
        sketch_id TEXT,
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        FOREIGN KEY (workspace_id, thread_id) REFERENCES paper_sketch_threads(workspace_id, thread_id),
        FOREIGN KEY (source_interaction_id) REFERENCES ai_thread_interactions(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_threads (
        id TEXT PRIMARY KEY,
        workspace_id TEXT NOT NULL,
        title TEXT,
        created_at TEXT NOT NULL,
        last_activity_at TEXT NOT NULL,
        FOREIGN KEY (workspace_id) REFERENCES workspaces(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_thread_interactions (
        id TEXT PRIMARY KEY,
        thread_id TEXT NOT NULL,
        request_id TEXT NOT NULL,
        request_digest TEXT NOT NULL,
        interaction_index INTEGER NOT NULL CHECK (interaction_index >= 0),
        user_text TEXT NOT NULL,
        assistant_text TEXT,
        assistant_text_truncated INTEGER NOT NULL DEFAULT 0
            CHECK (assistant_text_truncated IN (0, 1)),
        flow_id TEXT NOT NULL,
        persistence_state TEXT NOT NULL CHECK (
            persistence_state IN ('reserved', 'dispatching', 'captured', 'capture_failed')
        ),
        persistence_error TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY (thread_id) REFERENCES ai_threads(id),
        FOREIGN KEY (flow_id) REFERENCES ai_flows(id),
        UNIQUE(thread_id, request_id),
        UNIQUE(thread_id, interaction_index),
        UNIQUE(flow_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_thread_surface_context (
        interaction_id TEXT PRIMARY KEY,
        summary TEXT NOT NULL,
        digest TEXT NOT NULL,
        brief_json TEXT NOT NULL,
        technical_details TEXT,
        FOREIGN KEY (interaction_id) REFERENCES ai_thread_interactions(id)
    )
    """,
    # Bubu: page description and screenshot references per turn (additive; rows only when supplied).
    """
    CREATE TABLE IF NOT EXISTS ai_thread_turn_extras (
        interaction_id TEXT PRIMARY KEY,
        ui_context_json TEXT,
        image_artifact_ids_json TEXT,
        image_count INTEGER NOT NULL DEFAULT 0,
        images_unsupported INTEGER NOT NULL DEFAULT 0 CHECK (images_unsupported IN (0, 1)),
        FOREIGN KEY (interaction_id) REFERENCES ai_thread_interactions(id)
    )
    """,
]

AI_THREAD_SCHEMA_INDEX_STATEMENTS = [
    """
    CREATE INDEX IF NOT EXISTS idx_ai_threads_workspace_activity
    ON ai_threads(workspace_id, last_activity_at DESC, id ASC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_ai_thread_interactions_thread_index
    ON ai_thread_interactions(thread_id, interaction_index)
    """,
]
