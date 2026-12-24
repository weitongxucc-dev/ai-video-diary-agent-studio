import json
from uuid import uuid4

import pytest

from app.assistant.context_compaction_repository import (
    ContextCompactionSourceUnavailable,
    begin_context_compaction,
    finish_context_compaction,
    read_context_compaction,
    recover_interrupted_context_compaction,
)
from app.assistant.model_budget import _goal
from app.conversation_repository import ConversationRepository, ConversationTurnAlreadyRunning, ConversationTurnRequestConflict


def test_compaction_reuses_the_consumed_source_and_recovers_the_original_request(tmp_path):
    repository = ConversationRepository(tmp_path / 'test.db')
    conversation = repository.current_or_create('workspace', 'member', 'home', '')
    scope = dict(workspace_id='workspace', member_id='member', conversation_id=conversation['id'])
    request_id = str(uuid4())
    request = dict(request_id=request_id, session_id='session', before_entry_id='head',
                   source_entry_id='assistant', binding={'model': 'model'})
    with repository._connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        with pytest.raises(ContextCompactionSourceUnavailable):
            begin_context_compaction(conn, **scope, **request)
        original_id = str(uuid4())
        conn.execute("INSERT INTO assistant_conversation_turns VALUES(?,?,1,'message','answer','completed','[]',?,'1','1')",
                     (original_id, conversation['id'], json.dumps(dict(session_id='session', context_source_entry_id='assistant'))))
        conn.execute("INSERT INTO assistant_conversation_request_receipts VALUES(?,?,?,?,'home','','message',0,'{}','consumed',?,'1')",
                     (str(uuid4()), conversation['id'], 'workspace', 'member', original_id))
        receipt, created = begin_context_compaction(conn, **scope, **request)
        assert created
        assert _goal(conn, ('workspace', 'member', conversation['id'], receipt['turn_id'])) == (original_id, None)
        assert begin_context_compaction(conn, **scope, **request) == (receipt, False)
        with pytest.raises(ConversationTurnRequestConflict):
            begin_context_compaction(conn, **scope, **{**request, 'binding': {'model': 'other'}})
        recover_interrupted_context_compaction(conn, turn_id=receipt['turn_id'])
    with repository._connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        assert read_context_compaction(conn, **scope)['result']['outcome'] == 'unknown'
        unresolved = finish_context_compaction(conn, **scope, request_id=request_id, outcome='completed', compaction_entry_id='summary')
        assert unresolved['result']['outcome'] == 'unknown'
        conn.execute("UPDATE assistant_conversation_turns SET result_json=json_set(result_json,'$.model_attempts',json(?)) WHERE id=?",
                     (json.dumps([dict(id='synthetic', status='succeeded')]), receipt['turn_id']))
        outcome = finish_context_compaction(conn, **scope, request_id=request_id, outcome='completed', compaction_entry_id='summary')
        assert outcome['result']['compaction_entry_id'] == 'summary'
        assert begin_context_compaction(conn, **scope, **request) == (outcome, False)


def test_unresolved_compaction_blocks_only_its_original_source_even_after_a_later_receipt(tmp_path):
    repository = ConversationRepository(tmp_path / 'test.db')
    conversation = repository.current_or_create('workspace', 'member', 'home', '')
    scope = dict(workspace_id='workspace', member_id='member', conversation_id=conversation['id'])

    def completed_reply(source):
        row = repository.get(conversation['id'], 'workspace', 'member')
        draft = repository.save_draft(conversation['id'], 'workspace', 'member', 'message', row['draft_version'])
        turn, created = repository.create_turn_idempotent(conversation['id'], 'workspace', 'member', 'message',
                                                          str(uuid4()), draft['draft_version'])
        assert created
        repository.finish_turn(turn['id'], 'completed', 'answer', dict(session_id='session', context_source_entry_id=source))

    def attempt(source):
        return dict(request_id=str(uuid4()), session_id='session', before_entry_id=source,
                    source_entry_id=source, binding={'model': 'model'})

    completed_reply('first')
    first, created = repository.begin_context_compaction(**scope, **attempt('first'))
    assert created
    repository.finish_context_compaction(**scope, request_id=first['request_id'], outcome='unknown')
    completed_reply('second')
    second, created = repository.begin_context_compaction(**scope, **attempt('second'))
    assert created
    repository.finish_context_compaction(**scope, request_id=second['request_id'], outcome='failed')

    with repository._connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        assert read_context_compaction(conn, **scope)['request_id'] == second['request_id']
        with pytest.raises(ConversationTurnAlreadyRunning):
            begin_context_compaction(conn, **scope, **attempt('first'))
        assert read_context_compaction(conn, **scope, session_id='session', source_entry_id='first')['request_id'] == first['request_id']
        assert read_context_compaction(conn, **scope, session_id='session', source_entry_id='second') is None
