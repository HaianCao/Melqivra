ALTER TABLE chat_events
    DROP CONSTRAINT chat_events_event_type_check;

ALTER TABLE chat_events
    ADD CONSTRAINT chat_events_event_type_check CHECK (
        event_type IN (
            'user_message',
            'text_delta',
            'text',
            'proposal',
            'diff',
            'approval',
            'result',
            'warning',
            'error',
            'recovery'
        )
    );
