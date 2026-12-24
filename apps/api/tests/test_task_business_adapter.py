import json
from dataclasses import dataclass
from datetime import datetime, timezone
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.assistant.task_business import TaskBusiness
from app.assistant.task_business_adapter import TaskBusinessAdapter
from app.assistant.task_business_errors import TaskBusinessRejected, TaskInvocation, TaskOperationRejected


OPTIONS=dict(call_id='call',tool_call_id='tool',source_binding={'turn_id':'turn','session_id':'sdk','input_id':'input'},
    cancel_event=Event(),deadline_monotonic=float('inf'))


def application():
    business=object.__new__(TaskBusiness)
    business.check=lambda *args,**kwargs:(None,SimpleNamespace(id='task'),{},{'input_id':'input'},None)
    business.runtime=lambda:None
    return business


def test_application_returns_domain_value_while_only_host_encodes_the_sdk_result():
    @dataclass
    class Result:
        id: object
        updated_at: datetime
    value=Result(uuid4(),datetime(2026,10,25,tzinfo=timezone.utc))
    business=application()
    business.execute=lambda *args:value
    invocation=TaskInvocation()
    assert business.invoke('read_task_workspace',{},invocation=invocation,**OPTIONS) is value
    assert invocation.owner_entered
    encoded=TaskBusinessAdapter(business)('read_task_workspace',{},**OPTIONS)
    assert encoded=={'ok':True,'value':{'id':str(value.id),'updated_at':value.updated_at.isoformat()}}
    assert not callable(business) and not hasattr(business,'native_call')


@pytest.mark.parametrize('native',[False,True])
@pytest.mark.parametrize('when',['before','commit'])
def test_host_preserves_revocation_guard_and_does_not_claim_unsubmitted_after_owner_entry(native,when):
    business=application()
    revoked=when=='before'
    writes=[]
    def check(*args,**kwargs):
        if revoked:
            raise TaskBusinessRejected('source changed',kind='conflict')
        return None,SimpleNamespace(id='task'),{},{'input_id':'input'},None
    def owner(guard):
        nonlocal revoked
        revoked=True
        guard(None)
        writes.append('must not commit')
    business.check=check
    business.execute=lambda *args:owner(args[-1])
    business.native_case=SimpleNamespace(dispatch=lambda *args,write_guard,**kwargs:owner(write_guard))
    host=TaskBusinessAdapter(business)
    result=(host.native_call if native else host)('read_task_workspace',{},**OPTIONS)
    assert result['ok'] is False and result['failure']['status_code']==409
    assert not writes
    if when=='before':
        assert result['failure']['submission_effect']=='not_submitted'
    else:
        assert result['failure'].get('submission_effect')!='not_submitted'


@pytest.mark.parametrize('with_clip', [True, False])
def test_consumed_task_input_projects_the_verified_clip_material(with_clip):
    item = {'input_id': 'new-input', 'message': '查看片段', 'mode': 'steer', 'target_turn_id': 'turn', 'status': 'accepted'}
    material = {'scope': 'segment', 'asset_id': 'asset', 'segment_id': 'new-segment',
        'expected_updated_at': '2026-12-23T12:00:00Z', 'expected_segment_updated_at': '2026-12-23T12:01:00Z'}
    snapshot = {'timeline_version_id': 'timeline', 'timeline_sequence': 3, 'selected_references': [],
        'material_selection': material if with_clip else None}
    business = application()
    business.conversations = SimpleNamespace(list_inputs=lambda *owner: [item],
        consume_task_goal_input=lambda *args, **kwargs: {
            'goal': {'revision': 2, 'source_input_id': item['input_id'], 'source_input_turn_id': 'turn'},
            'context': {'target_snapshot': snapshot, 'selected_object_refs': ['clip:current'] if with_clip else []},
        })
    handler = business.input_delivery({'conversation_id': 'chat', 'workspace_id': 'w', 'member_id': 'm',
                                       'turn_id': 'turn', 'task_id': 'task'})
    selected = handler('next', mode='steer')
    result = handler('consume', input_id=selected['input_id'])
    environment = result['environment']
    assert 'AI_VIDEO_DIARY_AGENT_BUSINESS_TOOLS' not in environment
    assert result['frozen_context']['target_snapshot'] == snapshot
    assert json.loads(environment['AI_VIDEO_DIARY_AGENT_TASK_VERSION']) == {
        'timeline_version_id': 'timeline', 'timeline_sequence': 3,
    }
    projected = environment['AI_VIDEO_DIARY_AGENT_MATERIAL_SELECTION']
    if with_clip:
        assert json.loads(projected) == {'scope': 'segment', 'assetId': 'asset', 'segmentId': 'new-segment',
            'expectedUpdatedAt': material['expected_updated_at'], 'expectedSegmentUpdatedAt': material['expected_segment_updated_at']}
    else:
        assert projected == ''


@pytest.mark.parametrize('kind,status',[('forbidden',403),('invalid_input',422),('not_found',404),('conflict',409),('unavailable',503)])
def test_semantic_failure_has_no_http_status_until_host_mapping(kind,status):
    business=application()
    error=TaskOperationRejected('rejected',kind=kind)
    def execute(*args): raise error
    business.execute=execute
    with pytest.raises(TaskOperationRejected) as raised:
        business.invoke('read_task_workspace',{},invocation=TaskInvocation(),**OPTIONS)
    assert raised.value is error and not hasattr(error,'status_code')
    result=TaskBusinessAdapter(business)('read_task_workspace',{},**OPTIONS)
    assert result['failure']['status_code']==status
