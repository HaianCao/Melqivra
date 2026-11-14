CREATE TABLE IF NOT EXISTS chat_conversations (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    project_id TEXT NOT NULL UNIQUE REFERENCES projects(id) ON DELETE CASCADE,
    next_turn_sequence BIGINT NOT NULL DEFAULT 1 CHECK (next_turn_sequence > 0),
    next_event_sequence BIGINT NOT NULL DEFAULT 1 CHECK (next_event_sequence > 0),
    active_turn_id TEXT,
    active_lease_token TEXT,
    active_lease_expires_at DOUBLE PRECISION,
    cancel_requested BOOLEAN NOT NULL DEFAULT FALSE,
    created_at DOUBLE PRECISION NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_turns (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES chat_conversations(id) ON DELETE CASCADE,
    sequence BIGINT NOT NULL CHECK (sequence > 0),
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    client_message_id TEXT,
    created_at DOUBLE PRECISION NOT NULL,
    UNIQUE(conversation_id, sequence),
    UNIQUE(conversation_id, client_message_id)
);

CREATE TABLE IF NOT EXISTS chat_events (
    conversation_id TEXT NOT NULL REFERENCES chat_conversations(id) ON DELETE CASCADE,
    sequence BIGINT NOT NULL CHECK (sequence > 0),
    turn_id TEXT NOT NULL REFERENCES chat_turns(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL CHECK (
        event_type IN (
            'user_message',
            'text',
            'proposal',
            'diff',
            'approval',
            'result',
            'warning',
            'error',
            'recovery'
        )
    ),
    payload_json JSONB NOT NULL,
    created_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY(conversation_id, sequence)
);

CREATE INDEX IF NOT EXISTS ix_chat_turns_conversation_created
    ON chat_turns(conversation_id, sequence);
CREATE INDEX IF NOT EXISTS ix_chat_events_conversation_created
    ON chat_events(conversation_id, sequence);

CREATE OR REPLACE FUNCTION reject_chat_history_mutation()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'chat history is immutable';
END;
$$;

DROP TRIGGER IF EXISTS immutable_chat_turns_update ON chat_turns;
CREATE TRIGGER immutable_chat_turns_update
BEFORE UPDATE ON chat_turns
FOR EACH ROW EXECUTE FUNCTION reject_chat_history_mutation();

DROP TRIGGER IF EXISTS immutable_chat_turns_delete ON chat_turns;
CREATE TRIGGER immutable_chat_turns_delete
BEFORE DELETE ON chat_turns
FOR EACH ROW EXECUTE FUNCTION reject_chat_history_mutation();

DROP TRIGGER IF EXISTS immutable_chat_events_update ON chat_events;
CREATE TRIGGER immutable_chat_events_update
BEFORE UPDATE ON chat_events
FOR EACH ROW EXECUTE FUNCTION reject_chat_history_mutation();

DROP TRIGGER IF EXISTS immutable_chat_events_delete ON chat_events;
CREATE TRIGGER immutable_chat_events_delete
BEFORE DELETE ON chat_events
FOR EACH ROW EXECUTE FUNCTION reject_chat_history_mutation();
