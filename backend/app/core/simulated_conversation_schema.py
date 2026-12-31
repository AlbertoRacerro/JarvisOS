SIMULATED_CONVERSATIONS_MIGRATION_ID = "0053_simulated_conversations"
SIMULATED_CONVERSATIONS_MIGRATION_NAME = "Isolated read-only simulated conversations and maintainer feedback"

SIMULATED_CONVERSATION_SCHEMA_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS simulated_conversations (
        id TEXT PRIMARY KEY,
        external_id TEXT UNIQUE,
        workspace_id TEXT,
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
        turn_index INTEGER NOT NULL,
        speaker TEXT NOT NULL CHECK (speaker IN ('supervisor_sim', 'assistant')),
        content TEXT NOT NULL,
        elapsed_ms INTEGER,
        input_tokens INTEGER,
        output_tokens INTEGER,
        tokens_per_second REAL,
        tools_used_json TEXT NOT NULL DEFAULT '[]',
        raw_usage_json TEXT,
        created_at TEXT NOT NULL,
        UNIQUE(conversation_id, turn_index)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS simulated_conversation_feedback (
        id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES simulated_conversations(id) ON DELETE CASCADE,
        turn_index INTEGER,
        author TEXT NOT NULL DEFAULT 'maintainer',
        verdict TEXT,
        note TEXT NOT NULL,
        created_at TEXT NOT NULL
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
]
