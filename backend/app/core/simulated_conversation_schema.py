SIMULATED_CONVERSATIONS_MIGRATION_ID = "0053_simulated_conversations"
SIMULATED_CONVERSATIONS_MIGRATION_NAME = "Isolated read-only simulated conversations and maintainer feedback"

SIMULATED_CONVERSATION_SCHEMA_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS simulated_conversations (
        id TEXT PRIMARY KEY,
        external_id TEXT UNIQUE,
        workspace_id TEXT REFERENCES workspaces(id),
        title TEXT NOT NULL,
        subject TEXT,
        branch_ref TEXT,
        model_id TEXT,
        simulator_model TEXT,
        status TEXT NOT NULL DEFAULT 'completed',
        metadata_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS simulated_conversation_turns (
        id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES simulated_conversations(id) ON DELETE CASCADE,
        turn_index INTEGER NOT NULL CHECK (turn_index >= 0),
        speaker TEXT NOT NULL CHECK (speaker IN ('supervisor_sim', 'assistant')),
        content TEXT NOT NULL,
        elapsed_ms INTEGER CHECK (elapsed_ms IS NULL OR elapsed_ms >= 0),
        input_tokens INTEGER CHECK (input_tokens IS NULL OR input_tokens >= 0),
        output_tokens INTEGER CHECK (output_tokens IS NULL OR output_tokens >= 0),
        tokens_per_second REAL CHECK (tokens_per_second IS NULL OR tokens_per_second >= 0),
        tools_used_json TEXT NOT NULL DEFAULT '[]',
        raw_usage_json TEXT,
        created_at TEXT NOT NULL,
        UNIQUE(conversation_id, turn_index),
        UNIQUE(id, conversation_id, turn_index)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS simulated_conversation_feedback (
        id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES simulated_conversations(id) ON DELETE CASCADE,
        turn_id TEXT,
        turn_index INTEGER CHECK (turn_index IS NULL OR turn_index >= 0),
        author TEXT NOT NULL DEFAULT 'maintainer',
        verdict TEXT,
        note TEXT NOT NULL,
        created_at TEXT NOT NULL,
        CHECK ((turn_id IS NULL) = (turn_index IS NULL)),
        FOREIGN KEY (turn_id, conversation_id, turn_index)
            REFERENCES simulated_conversation_turns(id, conversation_id, turn_index)
            ON DELETE RESTRICT
    )
    """,
]

SIMULATED_CONVERSATION_SCHEMA_INDEX_STATEMENTS = [
    "CREATE INDEX IF NOT EXISTS idx_simulated_conversations_workspace_updated "
    "ON simulated_conversations(workspace_id, updated_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_simulated_conversation_turns_conv_idx "
    "ON simulated_conversation_turns(conversation_id, turn_index ASC)",
    "CREATE INDEX IF NOT EXISTS idx_simulated_conversation_feedback_conv_created "
    "ON simulated_conversation_feedback(conversation_id, created_at ASC)",
    "CREATE INDEX IF NOT EXISTS idx_simulated_conversation_feedback_turn_id "
    "ON simulated_conversation_feedback(turn_id) WHERE turn_id IS NOT NULL",
]
