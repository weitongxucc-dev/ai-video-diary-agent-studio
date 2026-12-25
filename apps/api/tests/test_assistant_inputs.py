import json
import sqlite3
from contextlib import closing
from datetime import timedelta
from uuid import uuid4

import pytest
from test_material_tag_navigation import WORKSPACE, create_material_conversation, register, tag_client  # noqa: F401 (shared pytest fixture)

from app import assistant_pi
from app.conversation_repository import ConversationRepository
from app.assistant.inputs import AssistantInputConflict, AssistantInputTurnEnded


def _versioned_material_reference(asset):
    segment = asset.segments[0]
    return {"kind": "material", "label": asset.file_name, "selection": {
        "scope": "segment", "asset_id": asset.id, "segment_id": segment.id,
        "expected_updated_at": asset.updated_at.isoformat(),
        "expected_segment_updated_at": segment.updated_at.isoformat(),
    }}


@pytest.mark.parametrize("change", ["first_selection", "replacement", "multiple", "cleared", "asset_changed", "segment_changed"])
def test_material_turn_consumes_http_queued_selection(tag_client, monkeypatch, change):  # noqa: F811 (shared pytest fixture)
    repo = tag_client.repository
    old_id = register(repo, tag_client.library, "旧素材.mp4", uploader_user_id=tag_client.uploader_user_id, segments=[{}])
    new_id = register(repo, tag_client.library, "新素材.mp4", uploader_user_id=tag_client.uploader_user_id, segments=[{}])
    old = repo.get_asset(WORKSPACE, old_id)
    new = repo.get_asset(WORKSPACE, new_id)
    old_ref, new_ref = _versioned_material_reference(old), _versioned_material_reference(new)
    message = "查看当前素材"
    append = "核对追加选择"
    chat = create_material_conversation(tag_client.client, tag_client.headers, old_id, message)
    route = f"/api/assistant/conversations/{chat['id']}"
    starts_selected = change != "first_selection"

    def request(method, path, **kwargs):
        response = tag_client.client.request(method, path, headers=tag_client.headers, **kwargs)
        assert response.status_code == 200, response.text
        return response.json()

    def select(reference, reference_version):
        return request("PATCH", route + "/reference", json={
            "expected_reference_version": reference_version, "selected_reference": reference,
        })

    if starts_selected:
        select(old_ref, chat["reference_version"])

    def run_model(_settings, *, input_handler, turn_id, material_selection, tool_names, **_kwargs):
        material_tools = {"read_selected_material", "suggest_selected_material_tags", "update_selected_material_tags"}
        allowed = set(tool_names.split(","))
        assert "read_selected_reference" in allowed
        assert allowed & material_tools == (material_tools if starts_selected else set())
        if starts_selected:
            assert material_selection["assetId"] == old.id
            assert material_selection["segmentId"] == old.segments[0].id
        else:
            assert material_selection is None

        references = [new_ref]
        selected = new_ref
        if change == "cleared":
            selected, references = None, []
        elif change == "multiple":
            references = [old_ref, new_ref]
            selected = {"kind": "selection", "items": references}
        current = request("GET", route)
        saved = select(selected, current["reference_version"])
        draft = request("PATCH", route, json={"draft_text": append, "expected_draft_version": current["draft_version"]})
        queued = request("POST", route + "/inputs", json={
            "target_turn_id": turn_id, "client_request_id": str(uuid4()), "message": append, "mode": "steer",
            "expected_reference_version": saved["reference_version"], "expected_draft_version": draft["draft_version"],
        })["input"]
        assert queued["status"] == "accepted"
        # Editing the live selection after enqueue must not change the frozen input.
        select(None if selected is not None else old_ref, saved["reference_version"])
        assert input_handler("next", mode="steer")["input_id"] == queued["input_id"]

        rejection = None
        if change == "asset_changed":
            repo.update_asset_tags(WORKSPACE, new.id, ["另存标签"])
            current_asset = repo.get_asset(WORKSPACE, new.id)
            assert current_asset.updated_at != new.updated_at
            assert current_asset.segments[0].updated_at == new.segments[0].updated_at
            rejection = "所选素材已更新"
        elif change == "segment_changed":
            # The normal edit advances both revisions. Seed only the segment revision
            # in the isolated database so the asset check still passes at consumption.
            with closing(sqlite3.connect(repo.database_path)) as connection, connection:
                connection.execute(
                    "UPDATE material_assets SET payload = json_set(payload, '$.segments[0].updated_at', ?) "
                    "WHERE workspace_id = ? AND id = ?",
                    ((new.segments[0].updated_at + timedelta(seconds=1)).isoformat(), WORKSPACE, new.id),
                )
            current_asset = repo.get_asset(WORKSPACE, new.id)
            assert current_asset.updated_at == new.updated_at
            assert current_asset.segments[0].updated_at != new.segments[0].updated_at
            rejection = "所选片段已更新"

        result = input_handler("consume", queued["input_id"])
        if rejection:
            assert result is None
        else:
            environment = result["environment"]
            frozen = result["frozen_context"]
            assert frozen["kind"] == "home"
            assert frozen["target_snapshot"]["selected_references"] == references
            assert json.loads(environment["AI_VIDEO_DIARY_AGENT_SELECTED_REFERENCES"]) == references
            assert "AI_VIDEO_DIARY_AGENT_BUSINESS_TOOLS" not in environment
            binding = environment["AI_VIDEO_DIARY_AGENT_MATERIAL_SELECTION"]
            if len(references) == 1:
                assert binding, "The verified material reference was missing from the model input"
                assert json.loads(binding) == {
                    "scope": "segment", "assetId": new.id, "segmentId": new.segments[0].id,
                    "expectedUpdatedAt": new.updated_at.isoformat(),
                    "expectedSegmentUpdatedAt": new.segments[0].updated_at.isoformat(),
                }
            else:
                assert binding == ""
            input_handler("complete", queued["input_id"])

        receipts = request("GET", route + "/inputs")["items"]
        receipt = next(row for row in receipts if row["input_id"] == queued["input_id"])
        assert receipt["status"] == ("rejected" if rejection else "completed")
        if rejection:
            assert rejection in receipt["reason"]
        return "已核对。", None

    monkeypatch.setattr(assistant_pi, "_run_turn", run_model)
    response = request("POST", "/api/assistant/material/turn", json={
        "conversation_id": chat["id"], "message": message, "expected_draft_version": chat["draft_version"],
        "client_request_id": str(uuid4()), "selection": old_ref["selection"] if starts_selected else None,
    })
    assert response["reply"] == "已核对。"


@pytest.mark.parametrize("reserve_first", [False, True], ids=["prioritize-before-pickup", "keep-already-picked-input"])
def test_http_promotes_original_input_without_resending_or_touching_the_draft(tag_client, monkeypatch, reserve_first):  # noqa: F811 (shared pytest fixture)
    assets = [tag_client.repository.get_asset(WORKSPACE, register(
        tag_client.repository, tag_client.library, f"测试素材{index}.mp4",
        uploader_user_id=tag_client.uploader_user_id, segments=[{}],
    )) for index in range(3)]
    references = [_versioned_material_reference(asset) for asset in assets]
    original = "查看素材列表"
    chat = create_material_conversation(tag_client.client, tag_client.headers, assets[0].id, original)
    route = f"/api/assistant/conversations/{chat['id']}"

    def request(method, path, *, status=200, headers=None, **kwargs):
        response = tag_client.client.request(method, path, headers=tag_client.headers if headers is None else headers, **kwargs)
        assert response.status_code == status, response.text
        return response.json()

    def save(message, reference):
        current = request("GET", route)
        selection = request("PATCH", route + "/reference", json={
            "expected_reference_version": current["reference_version"], "selected_reference": reference,
        })
        draft = request("PATCH", route, json={"draft_text": message, "expected_draft_version": current["draft_version"]})
        return {"message": message, "expected_reference_version": selection["reference_version"],
                "expected_draft_version": draft["draft_version"]}

    def run_model(_settings, *, input_handler, turn_id, tool_names, **_kwargs):
        from app.assistant.inputs import latest_consumed_input

        envelopes = []
        for message, reference in zip(("先排第一条", "再排第二条"), references):
            envelope = dict(save(message, reference), target_turn_id=turn_id,
                            client_request_id=str(uuid4()), mode="follow_up")
            assert request("POST", route + "/inputs", json=envelope)["input"]["status"] == "accepted"
            envelopes.append(envelope)
        first, second = envelopes
        first_id, second_id = first["client_request_id"], second["client_request_id"]
        if reserve_first:
            # Deliver the first item before putting the priority request on its safe point.
            assert input_handler("next", mode="any")["input_id"] == first_id
        else:
            assert input_handler("next", mode="steer") is None
        third = save("第三条草稿留在输入框", references[2])
        third_reference = request("GET", route)["selected_reference"]
        promote = f"{route}/inputs/{second_id}/promote"
        other_conversation = create_material_conversation(tag_client.client, tag_client.headers, assets[1].id)
        request("POST", f"/api/assistant/conversations/{other_conversation['id']}/inputs/{second_id}/promote", status=404)
        receipt = request("POST", promote)
        assert receipt["input_id"] == second_id and receipt["mode"] == "follow_up"
        assert receipt["delivery_mode"] == "steer"
        assert request("POST", promote) == receipt
        assert request("POST", route + "/inputs", json=second)["input"] == receipt
        history = request("GET", route)["turns"]
        original_turn = next(turn for turn in history if turn["id"] == turn_id)
        reread = next(item for item in original_turn["events"] if item.get("input_id") == second_id)
        assert (reread["mode"], reread["delivery_mode"]) == ("follow_up", "steer")
        request("POST", route + "/inputs", json={**second, "mode": "steer"}, status=409)
        assert [item["input_id"] for item in request("GET", route + "/inputs")["items"]] == [first_id, second_id]
        delivered = (0, 1) if reserve_first else (1, 0)
        previous = None
        for expected_index in delivered:
            input_id = envelopes[expected_index]["client_request_id"]
            if not reserve_first or expected_index != 0:
                candidate = input_handler("next", mode="any")
                assert (candidate["input_id"], candidate["mode"]) == (input_id, "steer" if expected_index == 1 else "follow_up")
            verified = input_handler("consume", input_id)
            assert verified["frozen_context"]["target_snapshot"]["selected_references"] == [references[expected_index]]
            assert "AI_VIDEO_DIARY_AGENT_BUSINESS_TOOLS" not in verified["environment"]
            if previous:
                input_handler("complete", previous)
            previous = input_id
            turn = next(item for item in request("GET", route)["turns"] if item["id"] == turn_id)
            assert latest_consumed_input(turn["events"])["input_id"] == input_id
        assert "suggest_selected_material_tags" not in tool_names.split(",")
        input_handler("complete", previous)
        assert input_handler("next", mode="any") is None
        request("POST", f"{route}/inputs/{second_id}/withdraw", status=409)
        current = request("GET", route)
        assert current["draft_text"] == third["message"]
        assert current["draft_version"] == third["expected_draft_version"]
        assert current["reference_version"] == third["expected_reference_version"]
        assert current["selected_reference"] == third_reference
        return "已逐条核对。", None

    monkeypatch.setattr(assistant_pi, "_run_turn", run_model)
    response = request("POST", "/api/assistant/material/turn", json={
        "conversation_id": chat["id"], "message": original, "expected_draft_version": chat["draft_version"],
        "client_request_id": str(uuid4()),
    })
    assert response["reply"] == "已逐条核对。"
    assert [item["status"] for item in request("GET", route + "/inputs")["items"]] == ["completed", "completed"]


def test_section_business_defers_to_original_dependencies_after_unrelated_head_changes():
    from types import SimpleNamespace
    from threading import Event
    from app.assistant.task_business import TaskBusiness, TaskBusinessRejected
    from app.assistant.task_business_adapter import TaskBusinessAdapter
    case = object.__new__(TaskBusiness)
    binding = {'turn_id':'turn', 'input_id':'input', 'task_version':{'timeline_version_id':'read-version'}}
    original = {'input_id':'input', 'base_version_id':'read-version', 'dependency_digest':'read-target-digest'}
    revoked, target_changed = False, False
    def authorize(source, cancelled, deadline, *, connection=None, check_version=True):
        if revoked:
            raise TaskBusinessRejected('原授权已撤销')
        if check_version:
            raise TaskBusinessRejected('整片HEAD已由另一段发布推进', kind='conflict')
        return None, SimpleNamespace(id='task'), None, {'input_id':'input'}, None
    def owner(operation, args, actor, task, goal, origin, sealed, guard):
        guard(None)
        assert args['payload'] == original  # Preserve the actual read basis.
        if target_changed:
            raise ValueError('目标真实依赖已变化')
        return {'request_id':'original-request', 'status':'queued'}
    case.check, case.execute = authorize, owner
    def invoke(operation):
        return TaskBusinessAdapter(case)(operation, {'payload':dict(original)}, call_id='call', tool_call_id='tool',
            source_binding=binding, cancel_event=Event(), deadline_monotonic=float('inf'))
    assert invoke('revise_narration_segment')['value']['request_id'] == 'original-request'
    assert not invoke('save_assistant_script_draft')['ok']
    target_changed = True
    assert not invoke('revise_narration_segment')['ok']
    revoked = True
    assert not invoke('revise_narration_segment')['ok']


def test_input_receipt_consumes_draft_once_keeps_original_target_and_can_be_withdrawn(tmp_path):
    repo = ConversationRepository(tmp_path / "inputs.sqlite")
    chat = repo.create("w", "m", "home", "home")
    repo.save_draft(chat["id"], "w", "m", "第一轮要求", 0)
    turn, _ = repo.create_turn_idempotent(chat["id"], "w", "m", "第一轮要求", "first", 1,
                                         {"kind": "task", "task_id": "t"})
    repo.record_task_execution(turn["id"],"w","m","t",{"task_id":"t","job":{"id":"existing-job","status":"queued"}})
    assert repo.get_task_goal(turn["id"])["status"] == "waiting_result"
    repo.save_draft(chat["id"], "w", "m", "改成第二种字幕", 2, draft_write_id="e31b22c3-891c-4767-92be-45c0fd7935e6")
    values = dict(target_turn_id=turn["id"], client_request_id="second", message="改成第二种字幕",
                  mode="steer", expected_draft_version=3, expected_reference_version=0,
                  request_context={"kind": "task", "task_id": "t", "selected_reference": None})
    receipt, created = repo.enqueue_input(chat["id"], "w", "m", **values)
    assert created and receipt["status"] == "accepted"
    cleared = repo.get(chat["id"], "w", "m")
    assert (cleared["draft_text"], cleared["draft_version"], cleared["draft_write_id"]) == ("", 4, None)
    assert repo.enqueue_input(chat["id"], "w", "m", **values) == (receipt, False)
    with pytest.raises(AssistantInputConflict):
        repo.enqueue_input(chat["id"], "w", "m", **{**values, "message": "不同要求"})
    assert repo.task_turn_source(turn["id"], "w", "m", "t")["raw_command"] == "第一轮要求"
    repo.transition_input(chat["id"], "w", "m", "second", "consumed")
    assert repo.get_task_goal(turn["id"])["status"] == "waiting_result"
    assert repo.get_task_goal(turn["id"])["original_instruction"] == "第一轮要求"
    source = repo.task_turn_source(turn["id"], "w", "m", "t")
    assert source["raw_command"] == "改成第二种字幕" and source["input_id"] == "second"
    assert repo.business_turn_context(turn["id"], "w", "m", "t")["context"] == values["request_context"]
    assert repo.consumed_turn_request_context(turn["id"], chat["id"], "w", "m") == values["request_context"]
    with pytest.raises(AssistantInputConflict):
        repo.transition_input(chat["id"], "w", "m", "second", "withdrawn")
    repo.transition_input(chat["id"], "w", "m", "second", "completed")
    assert ConversationRepository(repo.database_path).list_inputs(chat["id"], "w", "m")[0]["status"] == "completed"
    assert repo.list_inputs(chat["id"], "w", "other") == []
    repo.save_draft(chat["id"], "w", "m", "第三种字幕", 4)
    next_context={"kind":"task", "task_id":"t", "selected_reference":None, "selected_object_refs":["cue:third"]}
    repo.enqueue_input(chat["id"], "w", "m", **{**values, "client_request_id":"third", "message":"第三种字幕",
                       "expected_draft_version":5, "request_context":next_context})
    assert repo.consumed_turn_request_context(turn["id"], chat["id"], "w", "m") == values["request_context"]
    repo.transition_input(chat["id"], "w", "m", "third", "consumed")
    assert repo.business_turn_context(turn["id"], "w", "m", "t")["context"] == next_context
    restarted=ConversationRepository(repo.database_path)
    assert restarted.fail_interrupted_turns() == 1
    assert restarted.list_inputs(chat["id"], "w", "m")[-1]["status"] == "interrupted"


def test_withdrawn_input_does_not_change_tool_authorization(tmp_path):
    repo = ConversationRepository(tmp_path / "withdrawn.sqlite")
    chat = repo.create("w", "m", "home", "home")
    repo.save_draft(chat["id"], "w", "m", "第一轮要求", 0)
    turn, _ = repo.create_turn_idempotent(chat["id"], "w", "m", "第一轮要求", "first", 1, {"kind": "task", "task_id": "t"})
    repo.save_draft(chat["id"], "w", "m", "完成后再改", 2)
    repo.enqueue_input(chat["id"], "w", "m", target_turn_id=turn["id"], client_request_id="later", message="完成后再改",
                       mode="follow_up", expected_draft_version=3, expected_reference_version=0,
                       request_context={"kind": "task", "task_id": "t", "selected_reference": None})
    repo.transition_input(chat["id"], "w", "m", "later", "withdrawn")
    with pytest.raises(AssistantInputConflict):
        repo.transition_input(chat["id"], "w", "m", "later", "consumed")
    assert repo.task_turn_source(turn["id"], "w", "m", "t")["raw_command"] == "第一轮要求"


def test_pending_input_survives_finished_turn_and_query_preserves_output_checkpoint(tmp_path):
    repo = ConversationRepository(tmp_path / "waiting.sqlite")
    chat = repo.create("w", "m", "task", "t")
    repo.save_draft(chat["id"], "w", "m", "制作视频", 0)
    turn, _ = repo.create_turn_idempotent(chat["id"], "w", "m", "制作视频", "first", 1,
        {"kind":"task","task_id":"t"})
    repo.record_task_execution(turn["id"],"w","m","t",{"task_id":"t","job":{"id":"job","status":"queued"}})
    repo.record_goal_output_checkpoint(turn["id"], {"timeline_version_id":"v1"})
    repo.save_draft(chat["id"], "w", "m", "现在做到哪里了", 2)
    repo.enqueue_input(chat["id"], "w", "m", target_turn_id=turn["id"], client_request_id="query",
        message="现在做到哪里了", mode="steer", expected_draft_version=3, expected_reference_version=0,
        request_context={"kind":"task","task_id":"t","selected_reference":None})
    repo.transition_input(chat["id"], "w", "m", "query", "consumed")
    repo.record_input_understanding(chat["id"],"w","m",turn["id"],"query",kind="query",
        summary="只读取当前制作进度",target_refs=[])
    repo.transition_input(chat["id"], "w", "m", "query", "completed")
    repo.save_draft(chat["id"], "w", "m", "第1段紧凑一点", 4)
    repo.enqueue_input(chat["id"], "w", "m", target_turn_id=turn["id"], client_request_id="later",
        message="第1段紧凑一点", mode="follow_up", expected_draft_version=5, expected_reference_version=0,
        request_context={"kind":"task","task_id":"t","selected_reference":None})
    repo.finish_turn(turn["id"], "completed")
    restarted=ConversationRepository(repo.database_path)
    receipts=restarted.list_inputs(chat["id"],"w","m")
    assert receipts[-1]["status"]=="accepted" and receipts[-1]["reason"]=="waiting_agent"
    goal=restarted.get_task_goal(turn["id"])
    assert goal["original_instruction"]=="制作视频"
    assert goal["completed_output_checkpoint"]=={"timeline_version_id":"v1"}
    assert restarted.transition_input(chat["id"],"w","m","later","withdrawn")["status"]=="withdrawn"


@pytest.mark.parametrize("finish_status", ["stopped", "completed"])
def test_reserved_promoted_input_cannot_consume_after_finish_and_remains_withdrawable(tmp_path, finish_status):
    from app.assistant.input_delivery import AssistantInputDelivery

    repo = ConversationRepository(tmp_path / "finish-race.sqlite")
    chat = repo.create("w", "m", "task", "t")
    owner = (chat["id"], "w", "m")
    context = {"kind": "task", "task_id": "t", "selected_reference": None}
    repo.save_draft(*owner, "首轮", 0)
    turn, _ = repo.create_turn_idempotent(*owner, "首轮", "first", 1, context)
    repo.record_task_execution(turn["id"], "w", "m", "t", {"task_id": "t", "job": {"id": "job", "status": "queued"}})
    repo.save_draft(*owner, "查看当前进度", 2)
    repo.enqueue_input(*owner, target_turn_id=turn["id"], client_request_id="queued", message="查看当前进度",
                       mode="follow_up", expected_draft_version=3, expected_reference_version=0, request_context=context)
    repo.save_draft(*owner, "后续草稿", 4)

    def finish_during_verification(item):
        assert item["mode"] == "follow_up" and item["delivery_mode"] == "steer"
        ConversationRepository(repo.database_path).finish_turn(turn["id"], finish_status)
        return {"frozen_context": context}

    deliver = AssistantInputDelivery(repo, conversation_id=owner[0], workspace_id=owner[1], member_id=owner[2],
                                    turn_id=turn["id"], verify=finish_during_verification)
    assert deliver("next", mode="any")["input_id"] == "queued"
    assert repo.promote_input(*owner, "queued")["delivery_mode"] == "steer"
    assert deliver("next", mode="steer") is None
    assert deliver("consume", "queued") is None
    assert repo.list_inputs(*owner)[0]["status"] == "accepted"
    candidates = repo.pending_input_candidates()
    assert [candidate["input"]["input_id"] for candidate in candidates] == ([] if finish_status == "stopped" else ["queued"])
    with pytest.raises(AssistantInputConflict):
        repo.promote_input(*owner, "queued")
    assert repo.transition_input(*owner, "queued", "withdrawn")["status"] == "withdrawn"
    if candidates:
        def unexpected_claim(*_args):
            pytest.fail("A withdrawn input cannot be claimed or sealed")

        assert repo.claim_pending_goal_input(candidates[0], validate=unexpected_claim, seal=unexpected_claim) is None
    assert repo.pending_input_candidates() == []
    assert repo.get(*owner)["draft_text"] == "后续草稿"
    assert repo.get_turn(turn["id"])["status"] == finish_status


def test_finished_turn_input_claim_is_once_only_and_does_not_require_a_new_media_job(tmp_path):
    repo = ConversationRepository(tmp_path / 'queued.sqlite')
    chat=repo.create('w','m','task','t')
    repo.save_draft(chat['id'],'w','m','制作视频',0)
    context={'kind':'task','task_id':'t','selected_reference':None,
        'target_snapshot':{'timeline_version_id':'v1','timeline_sequence':1}}
    turn,_=repo.create_turn_idempotent(chat['id'],'w','m','制作视频','first',1,context)
    repo.record_task_execution(turn['id'],'w','m','t',{'task_id':'t','job':{'id':'original','status':'queued'}})
    repo.save_draft(chat['id'],'w','m','只查进度',2)
    repo.enqueue_input(chat['id'],'w','m',target_turn_id=turn['id'],client_request_id='query',message='只查进度',
        mode='steer',expected_draft_version=3,expected_reference_version=0,request_context=context)
    repo.finish_turn(turn['id'],'completed')
    repo.save_draft(chat['id'],'w','m','还有多少没完成',4)
    with pytest.raises(AssistantInputTurnEnded):
        repo.enqueue_input(chat['id'],'w','m',target_turn_id=turn['id'],client_request_id='late',
            message='还有多少没完成', mode='steer',expected_draft_version=5,
            expected_reference_version=0,request_context=context)
    assert repo.get(chat['id'],'w','m')['draft_text']=='还有多少没完成'
    assert [item['input_id'] for item in repo.list_inputs(chat['id'],'w','m')]==['query']
    candidate=repo.pending_input_candidates()[0]
    seals=[]
    claim=repo.claim_pending_goal_input(candidate,validate=lambda conn,item,goal:item['request_context'],
        seal=lambda conn,old,new,ctx:seals.append(new['source_input_id']))
    assert claim['event']['phase']=='input' and claim['event']['message']=='只查进度'
    assert seals==['query'] and repo.pending_input_candidates()==[]
    assert repo.claim_pending_goal_input(candidate,validate=lambda *args:None,seal=lambda *args:None) is None
    assert repo.task_turn_source(claim['turn_id'],'w','m','t')['raw_command']=='只查进度'
    repo.record_input_understanding(chat['id'],'w','m',claim['turn_id'],'query',kind='query',summary='只读取进度',target_refs=[])
    repo.finish_turn(claim['turn_id'],'completed')
    receipt=repo.list_inputs(chat['id'],'w','m')[0]
    assert receipt['target_turn_id']==turn['id'] and receipt['delivery_turn_id']==claim['turn_id']
    assert receipt['status']=='completed' and receipt['understanding']['kind']=='query'
    assert repo.get_task_goal(claim['turn_id'])['original_instruction']=='制作视频'
    assert repo.get_task_goal(claim['turn_id'])['retained_business_sources']==[{'input_id':None,'input_turn_id':None}]


@pytest.mark.parametrize('kind,mode,changed',[('candidate','candidate',False),('effective_modification','apply',True)])
def test_only_committed_effect_changes_latest_requirement_checkpoint(tmp_path,kind,mode,changed):
    repo=ConversationRepository(tmp_path/'effects.sqlite')
    chat=repo.create('w','m','task','t')
    repo.save_draft(chat['id'],'w','m','制作原视频',0)
    turn,_=repo.create_turn_idempotent(chat['id'],'w','m','制作原视频','first',1,{'kind':'task','task_id':'t'})
    repo.record_task_execution(turn['id'],'w','m','t',{'task_id':'t','job':{'id':'job','status':'queued'}})
    repo.record_goal_output_checkpoint(turn['id'],{'timeline_version_id':'v1'})
    repo.save_draft(chat['id'],'w','m','第1段紧凑一点',2)
    repo.enqueue_input(chat['id'],'w','m',target_turn_id=turn['id'],client_request_id='edit',message='第1段紧凑一点',
        mode='steer',expected_draft_version=3,expected_reference_version=0,request_context={'kind':'task','task_id':'t','selected_reference':None})
    repo.transition_input(chat['id'],'w','m','edit','consumed')
    repo.record_input_understanding(chat['id'],'w','m',turn['id'],'edit',kind=kind,summary='按当前原文处理本段',target_refs=['section:first'])
    with pytest.raises(RuntimeError):
        with repo._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            repo.record_input_business_effect(turn['id'],'w','m',input_id='edit',request_id='revision',status='queued',adoption_mode=mode,connection=conn)
            raise RuntimeError('owner commit rejected')
    assert repo.get_task_goal(turn['id'])['completed_output_checkpoint']=={'timeline_version_id':'v1'}
    assert repo.list_inputs(chat['id'],'w','m')[0]['business_effect'] is None
    with repo._connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        repo.record_input_business_effect(turn['id'],'w','m',input_id='edit',request_id='revision',status='queued',adoption_mode=mode,connection=conn)
    assert ('completed_output_checkpoint' not in repo.get_task_goal(turn['id'])) is changed
    assert repo.list_inputs(chat['id'],'w','m')[0]['business_effect']=={'request_id':'revision','status':'queued'}


@pytest.mark.parametrize('submission_state',['not_submitted','submitted','result_unknown'])
def test_restart_reconciles_original_input_request_without_replaying_it(tmp_path,submission_state):
    from types import SimpleNamespace
    from app.assistant_goal_continuation import GoalContinuationService
    from app.assistant.task_business import TaskBusiness
    repo=ConversationRepository(tmp_path/'input-recovery.sqlite')
    chat=repo.create('w','m','task','t')
    repo.save_draft(chat['id'],'w','m','制作视频',0)
    context={'kind':'task','task_id':'t','selected_reference':None,
        'target_snapshot':{'timeline_version_id':'v1','timeline_sequence':1}}
    turn,_=repo.create_turn_idempotent(chat['id'],'w','m','制作视频','first',1,context)
    repo.record_task_execution(turn['id'],'w','m','t',{'task_id':'t','job':{'id':'original','status':'queued'}})
    repo.save_draft(chat['id'],'w','m','第1段紧凑一点',2)
    repo.enqueue_input(chat['id'],'w','m',target_turn_id=turn['id'],client_request_id='edit',message='第1段紧凑一点',
        mode='steer',expected_draft_version=3,expected_reference_version=0,request_context=context)
    repo.finish_turn(turn['id'],'completed')
    claim=repo.claim_pending_goal_input(repo.pending_input_candidates()[0],
        validate=lambda conn,item,goal:item['request_context'],seal=lambda *args:None)
    repo.record_input_understanding(chat['id'],'w','m',claim['turn_id'],'edit',
        kind='effective_modification',summary='按真实原文改写本段',target_refs=['section:first'])
    if submission_state!='not_submitted':
        repo.record_input_submission(claim['turn_id'],'w','m',input_id='edit',request_id='original-revision',section_id='first')
    if submission_state=='submitted':
        with repo._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            repo.record_input_business_effect(claim['turn_id'],'w','m',input_id='edit',
                request_id='original-revision',status='queued',adoption_mode='apply',connection=conn)
    restarted=ConversationRepository(repo.database_path)
    assert restarted.fail_interrupted_turns()==1
    restarted.settle_input_round(claim)
    item=restarted.list_inputs(chat['id'],'w','m')[0]
    if submission_state=='not_submitted':
        assert item['status']=='interrupted' and restarted.pending_input_candidates()==[]
        return
    assert item['status']=='consumed' and item['reason']=='read_original_input_request'
    with restarted._connect() as conn:
        assert restarted._goal_origin_current(conn,restarted._goal_root(conn,claim['turn_id']))
    reads=[]
    observed={'available':submission_state!='result_unknown','status':'queued'}
    def read_request(ws,task,request_id,actor):
        reads.append(request_id)
        if not observed['available']:
            raise KeyError(request_id)
        return {'task_id':task,'request_id':request_id,'input_id':'edit','section_id':'first',
            'job_id':'original-revision-job','status':observed['status']}
    bound=SimpleNamespace(original=lambda goal:(object(),SimpleNamespace(workspace_id='w',id='t'),{}),
        segments=SimpleNamespace(read_request=read_request))
    business=SimpleNamespace(read_input_submission=lambda candidate:TaskBusiness.read_input_submission(bound,candidate))
    def no_model(*args): raise AssertionError('must query the original request instead of replaying input')
    service=GoalContinuationService(restarted,verify_current_goal=lambda *_:{'status':'ready','business':business},run_goal_turn=no_model)
    service.reconcile()
    assert reads==['original-revision']
    assert len(restarted.list_turns(chat['id']))==2
    assert restarted.list_inputs(chat['id'],'w','m')[0]['status']=='consumed'
    if submission_state=='submitted':
        assert restarted.get_task_goal(turn['id'])['status']=='waiting_result'
    else:
        assert restarted.get_task_goal(turn['id'])['status']=='waiting_unknown'
    observed.update(available=True,status='succeeded')
    candidate=restarted.pending_input_candidates()[0]
    assert candidate['reconcile_only']
    actual=business.read_input_submission(candidate)
    assert restarted.reconcile_input_submission(candidate,actual)
    assert reads==['original-revision','original-revision']
    assert len(restarted.list_turns(chat['id']))==2
    assert restarted.list_inputs(chat['id'],'w','m')[0]['status']=='completed'
    assert restarted.pending_input_candidates()==[]
    result=restarted.get_turn(claim['turn_id'])['events'][-1]
    assert result['phase']=='segment_revision' and result['job_id']=='original-revision-job'
    assert result['status']=='succeeded' and result['request_id']=='original-revision'
