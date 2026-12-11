"""A status query must not erase a later answer grounded in actual observations."""
import pytest

from app.assistant.result_projection import project_business_result


def session(*, status='succeeded', stale=False, observed_job='observation', samples=True):
    execution={'task_id':'task','job':{'id':'render','task_id':'task','status':'succeeded'},'video_ready':True}
    observed={'observation_id':observed_job,'task_id':'task','timeline_version_id':'version',
        'samples':[{'time_seconds':1},{'time_seconds':4},{'time_seconds':7}] if samples else [],
        'unavailable':[{'scope':'human_listening','reason':'not available'}]}
    def tool(name,details):
        return {'type':'tool_execution_end','toolName':name,'isError':False,'result':{'details':details}}
    result={'status':'settled','answer':'1、4、7秒已有真实采样；技术音频检查已返回，人耳听感尚未验证。',
        'tool_results':[
            tool('read_creation_execution',{'kind':'execution_result','status':execution}),
            tool('observe_task_output',{'kind':'task_media_job','media_job':{
                'job_id':'observation','result_kind':'observation','status':'queued'}}),
            tool('read_task_observations',{'task_id':'task','timeline_version_id':'version','observations':[
                {'job_id':observed_job,'status':status,'stale':stale,'result':observed}]}),
        ]}
    return result,execution


def test_actual_successful_observation_readback_preserves_final_review_and_execution_identity():
    result,execution=session()
    answer,preview=project_business_result(result)
    assert answer==result['answer']
    assert '听感尚未验证' in answer
    assert preview=={'kind':'execution_result','action':None,'status':execution}


def test_successful_direct_job_without_current_version_readback_cannot_certify_current_review():
    result,_=session()
    page=result['tool_results'].pop()['result']['details']
    job=result['tool_results'][-1]['result']['details']['media_job']
    job.update(status='succeeded',result=page['observations'][0]['result'])
    answer,_=project_business_result(result)
    assert '已查询原制作作业' in answer and '已有真实采样' not in answer


def test_stale_page_cannot_be_overridden_by_a_successful_historical_job_receipt():
    result,_=session(stale=True)
    job=result['tool_results'][1]['result']['details']['media_job']
    job.update(status='succeeded',result=result['tool_results'][-1]['result']['details']['observations'][0]['result'])
    answer,_=project_business_result(result)
    assert '已查询原制作作业' in answer and '已有真实采样' not in answer


@pytest.mark.parametrize('failed', [False, True])
def test_newer_stale_or_failed_read_supersedes_an_earlier_current_observation_read(failed):
    from copy import deepcopy
    result,_=session()
    newer=deepcopy(result['tool_results'][-1])
    newer['result']['details']['observations'][0]['stale']=True
    newer['isError']=failed
    result['tool_results'].append(newer)
    answer,_=project_business_result(result)
    assert '已查询原制作作业' in answer and '已有真实采样' not in answer


@pytest.mark.parametrize('changes',[
    {'status':'queued'},{'status':'failed'},{'stale':True},{'observed_job':'foreign'},{'samples':False},
])
def test_pending_failed_stale_or_unrelated_observations_do_not_preserve_claimed_review(changes):
    result,_=session(**changes)
    answer,_=project_business_result(result)
    assert '已查询原制作作业' in answer
    assert '已有真实采样' not in answer


def readonly_session(**kwargs):
    result,_=session(**kwargs)
    result['tool_results'].pop(0)  # No execution query and no new observation submission.
    read=result['tool_results'][0]
    read['toolName']='read_task_media_job'
    read['result']['details']['media_job']['status']='succeeded'
    return result


def test_readonly_current_observation_keeps_full_analysis_in_terminal_media_branch():
    result=readonly_session()
    answer,preview=project_business_result(result)
    assert answer==result['answer']
    assert preview['kind']=='media_job' and preview['observation_review'] is True
    assert all(item['toolName']!='observe_task_output' for item in result['tool_results'])


@pytest.mark.parametrize('changes', [{'stale':True},{'status':'failed'},{'observed_job':'other'},{'samples':False}])
def test_readonly_terminal_branch_does_not_certify_invalid_observations(changes):
    result=readonly_session(**changes)
    answer,preview=project_business_result(result)
    assert '已有真实采样' not in answer
    assert 'observation_review' not in preview


@pytest.mark.parametrize('current_status',['succeeded','stale','failed'])
def test_terminal_media_finish_rechecks_currentness_before_retaining_analysis(current_status):
    from types import SimpleNamespace
    from app.assistant import task_turn_use_case as turn
    from app.schemas import TaskMediaJobResponse
    result=readonly_session()
    answer,preview=project_business_result(result)
    job=TaskMediaJobResponse(operation='output_observation',input_digest='digest',created_at='2026-11-17T08:00:00Z',
        job_id='observation',status=current_status,result_kind='observation',result_url='/original-observation')
    case=turn.TaskAssistantTurnUseCase(conversations_for=lambda:None,window_case_for=None,
        read_event=None,read_intent=None,list_events=None)
    operation=case.finish('task',SimpleNamespace(conversation_id='conversation',expected_draft_version=1),
        'turn',answer,preview,'montage')
    checkpoint=next(operation)
    while not isinstance(checkpoint,turn.BuildTaskResponse):
        if isinstance(checkpoint,turn.ReadWorkspace):
            value='workspace'
        elif isinstance(checkpoint,(turn.CleanText,turn.SafeText)):
            value=checkpoint.value
        elif isinstance(checkpoint,turn.SelectMediaFinish):
            value=SimpleNamespace(job_id='observation',completed_slot=None)
        elif isinstance(checkpoint,turn.ReadMedia):
            value=job
        elif isinstance(checkpoint,turn.ValidateMedia):
            value=job
        elif isinstance(checkpoint,turn.ReadSettings):
            value=SimpleNamespace(effective_llm_provider='provider',effective_llm_model='model')
        else:
            pytest.fail(f'unexpected checkpoint {checkpoint}')
        checkpoint=operation.send(value)
    reply=checkpoint.fields['reply']
    assert (reply==result['answer'])==(current_status=='succeeded')
    if current_status!='succeeded':
        assert '已有真实采样' not in reply
    operation.close()


def test_read_only_comparison_uses_bound_report_instead_of_unsupported_model_claims():
    result, _ = session()
    compare = result['tool_results'][-1]
    report = '镜头2在3.5秒，预览V3与成片V5。整帧RGB均值差，未核验曝光、饱和度或听感。'
    compare['result']['details']['comparison'] = {'status': 'compared', 'report': report}
    result['tool_results'] = [compare]
    result['answer'] = '我看到了饱和度提升，声音也正常。'

    assert project_business_result(result) == (report, None)

    compare['result']['details']['comparison'] = {'status': 'unavailable', 'report': '缺少同一对象的同刻帧。'}
    assert project_business_result(result) == ('缺少同一对象的同刻帧。', None)


def test_comparison_does_not_replace_accepted_observation_job():
    result, _ = session()
    observe, compare = result['tool_results'][1:]
    compare['result']['details']['comparison'] = {'status': 'compared', 'report': '已核实两侧。'}
    result['tool_results'] = [observe, compare]

    _, preview = project_business_result(result)
    assert preview['media_job']['job_id'] == 'observation'
    assert preview['media_job']['status'] == 'queued'
