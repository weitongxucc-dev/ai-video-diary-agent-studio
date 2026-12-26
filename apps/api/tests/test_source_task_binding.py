"""Source adoption is bound to a real consumed input and its writer recheck."""
from dataclasses import asdict, replace
from uuid import uuid4

import pytest
from app.assistant.source_task_binding import SourceTaskBinding
from app.conversation_repository import ConversationRepository
from app.creation.source_task_use_case import SourceTaskConflict
from app.creation.request_workflow_use_case import CreationRequestWorkflowRejected
from test_source_task_use_case import source_case as source_case  # noqa: F401


def command_payload(case):
    return {**asdict(case.command), "expected_asset_updated_at": case.command.expected_asset_updated_at.isoformat()}


def home_turn(case, message='保留原声制作'):
    conversations = ConversationRepository(case.repo.database_path)
    conversation = conversations.create('local', case.actor.member_id, 'home', 'home')
    saved = conversations.save_draft(conversation['id'], 'local', case.actor.member_id, message, 0)
    turn, created = conversations.create_turn_idempotent(conversation['id'], 'local', case.actor.member_id,
        message, str(uuid4()), saved['draft_version'], {'kind': 'home', 'target_snapshot': {
            'material_selection': {'scope': 'asset', 'asset_id': case.asset.id}}})
    assert created
    return conversations, turn


def record_discussion(case, key, message):
    case.repo.creation_requests.create_creation_request(
        'local', request_key=key, input_fingerprint=key,
        goal=message, target_count=1, output_relation=None,
        requirements={'creation_intent': {'kind': 'discussion', 'source': {'kind': 'conversation_input',
            'member_id': case.actor.member_id, 'request_id': key}}},
        material_scope={'kind': 'workspace_library'}, clarification_questions=[],
        verified_owner_user_id=case.actor.member_id)


@pytest.mark.parametrize('kind', ['query', 'clarification', 'candidate'])
def test_home_understanding_blocks_direct_creation(source_case, kind):
    case = source_case
    conversations, turn = home_turn(case, '先看可选方案')
    conversations.record_input_understanding(turn['conversation_id'], 'local', case.actor.member_id,
        turn['id'], None, kind=kind, summary=turn['user_message'], target_refs=[])
    with pytest.raises(SourceTaskConflict, match='本轮没有制作委托'):
        SourceTaskBinding(conversations).prepare(turn['id'], None, case.actor,
            case.command.request_id, command_payload(case))
    assert not case.repo.task_records.list_creation_tasks('local')


def test_home_append_only_uses_its_own_discussion_record_and_rechecks_at_write(source_case):
    case = source_case
    conversations, turn = home_turn(case, '先讨论原片')
    owner = (turn['conversation_id'], 'local', case.actor.member_id)
    record_discussion(case, turn['id'], turn['user_message'])
    conversations.record_input_understanding(*owner, turn['id'], None, kind='query',
        summary=turn['user_message'], target_refs=[])
    message, input_id = '这段原片保留原声', str(uuid4())
    draft = conversations.save_draft(*owner, message, conversations.get(*owner)['draft_version'])
    conversations.enqueue_input(*owner, target_turn_id=turn['id'], client_request_id=input_id,
        message=message, mode='steer', expected_draft_version=draft['draft_version'],
        expected_reference_version=0, request_context={'kind': 'home', 'target_snapshot': {
            'material_selection': {'scope': 'asset', 'asset_id': case.asset.id}}})
    conversations.transition_input(*owner, input_id, 'consumed')
    binding = SourceTaskBinding(conversations)
    args = (turn['id'], input_id, case.actor, case.command.request_id, command_payload(case))
    source, guard = binding.prepare(*args)
    assert source['input_id'] == input_id
    record_discussion(case, input_id, message)
    with pytest.raises(SourceTaskConflict, match='本轮没有制作委托'):
        binding.prepare(*args)
    with pytest.raises(SourceTaskConflict, match='本轮没有制作委托'):
        case.use_case.create(case.command, case.actor, source=source, write_guard=guard)
    assert case.use_case.read(case.command.request_id, case.actor) is None
    assert not case.repo.task_records.list_creation_tasks('local')


def test_source_adoption_records_actual_home_input(source_case):
    case = source_case
    conversations, turn = home_turn(case)
    source, guard = SourceTaskBinding(conversations).prepare(turn['id'], None, case.actor, case.command.request_id, command_payload(case))
    assert source['selected_asset_id'] == case.asset.id
    assert source['turn_id'] == turn['id'] and source['member_id'] == case.actor.member_id
    receipt = case.use_case.create(case.command, case.actor, source=source, write_guard=guard)
    plan = case.repo.plan_records.get_creation_plan('local', receipt['plan_id'])
    assert plan.adoption['kind'] == 'delegated_system'
    assert plan.adoption['authorization_source'] == source
    assert case.use_case.create(case.command, case.actor, source=source, write_guard=guard) == receipt
    with pytest.raises(SourceTaskConflict):
        case.use_case.create(case.command, case.actor)


@pytest.mark.parametrize('change', ['stopped', 'instruction', 'wrong_member', 'wrong_input', 'discussion'])
def test_source_adoption_never_uses_stale_or_unbound_input(source_case, change):
    case = source_case
    conversations, turn = home_turn(case, '先讨论一下怎么剪，不要开始制作' if change == 'discussion' else '保留原声制作')
    binding = SourceTaskBinding(conversations)
    if change == 'discussion':
        record_discussion(case, turn['id'], turn['user_message'])
        with pytest.raises(SourceTaskConflict, match='本轮没有制作委托'):
            binding.prepare(turn['id'], None, case.actor, case.command.request_id, command_payload(case))
    elif change in {'wrong_member', 'wrong_input'}:
        other = replace(case.actor, member_id='not-the-owner') if change == 'wrong_member' else case.actor
        with pytest.raises((SourceTaskConflict, CreationRequestWorkflowRejected)):
            binding.prepare(turn['id'], 'unknown-input' if change == 'wrong_input' else None, other, case.command.request_id, command_payload(case))
    else:
        source, guard = binding.prepare(turn['id'], None, case.actor, case.command.request_id, command_payload(case))
        def observe(actor):
            with case.repo._connect() as conn:
                if change == 'stopped':
                    conn.execute("UPDATE assistant_conversation_turns SET status='stopped' WHERE id=?", (turn['id'],))
                else:
                    conn.execute("UPDATE assistant_conversation_turns SET user_message='不要制作' WHERE id=?", (turn['id'],))
            return 'ready'
        case.use_case.verify_identity = observe
        with pytest.raises((SourceTaskConflict, CreationRequestWorkflowRejected)):
            case.use_case.create(case.command, case.actor, source=source, write_guard=guard)
    assert case.use_case.read(case.command.request_id, case.actor) is None
    assert not case.repo.task_records.list_creation_tasks('local')


def test_phone_source_replacement_preserving_size_and_mtime_cannot_be_adopted(source_case):
    import os

    case = source_case
    conversations = ConversationRepository(case.repo.database_path)
    member = case.actor.member_id
    chat = conversations.create('local', member, 'home', 'home')
    message = '保留原声制作'
    draft = conversations.save_draft(chat['id'], 'local', member, message, 0)
    before = case.path.stat()
    context = {'kind': 'home', 'companion_device_id': 'phone', 'transfer_request_ids': [str(uuid4())],
               'transfer_revisions': {case.asset.id: case.repo.material_source_files.material_copy_revision(before)},
               'target_snapshot': {'selected_references': [{'kind': 'material', 'selection': {
                   'scope': 'asset', 'asset_id': case.asset.id, 'expected_updated_at': case.asset.updated_at.isoformat()}}]}}
    turn, _ = conversations.create_turn_idempotent(chat['id'], 'local', member, message, str(uuid4()),
                                                   draft['draft_version'], context)
    binding = SourceTaskBinding(conversations, read_asset=case.repo.get_asset)
    args = (turn['id'], None, case.actor, case.command.request_id, command_payload(case))
    source, guard = binding.prepare(*args)
    changed = case.path.with_name('changed.mp4')
    changed.write_bytes(b'x' * before.st_size)
    os.utime(changed, ns=(before.st_atime_ns, before.st_mtime_ns))
    changed.replace(case.path)
    with pytest.raises(SourceTaskConflict, match='选片来源已变化'):
        binding.prepare(*args)
    with pytest.raises(SourceTaskConflict, match='选片来源已变化'):
        case.use_case.create(case.command, case.actor, source=source, write_guard=guard)
    assert not case.repo.task_records.list_creation_tasks('local')
