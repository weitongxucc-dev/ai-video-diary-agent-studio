import type {ActionSource, BusinessRequest, TaskVersion, ToolRegistrar} from './contracts.ts';

export function registerSemanticTrimTools(pi: ToolRegistrar, {request, taskId, selectedTaskVersion, verifyTaskVersion,
  readActionSource, typedRequestId, hasPreview, markPreview, hasCreationAction, hasEditControlWrite}: {
  request: BusinessRequest; taskId: string; selectedTaskVersion: TaskVersion | null;
  verifyTaskVersion: (value: any) => void; readActionSource: () => ActionSource;
  typedRequestId: (turn: string, call: string) => string; hasPreview: () => boolean; markPreview: () => void;
  hasCreationAction: () => boolean; hasEditControlWrite: () => boolean;
}) {
  const root = `/api/creation-tasks/${encodeURIComponent(taskId)}`;
  pi.registerTool({
    name: 'build_compact_speech_document', label: '读取口播文稿',
    description: '一次读取当前作品的完整口播文稿、句段编号和时间。用于查看原文或检查精剪建议。',
    parameters: {type: 'object', properties: {}, additionalProperties: false},
    execute: async () => {
      const details = await request(`${root}/skills/compact-speech-document`);
      verifyTaskVersion({task: {current_timeline_version_id: details.timeline_version_id, timeline_sequence: details.timeline_sequence}});
      const document = {...details, columns: ['id', 'text', 'start_ms', 'end_ms', 'pause_before_ms', 'pause_after_ms'],
        sections: details.sections.map(({id, text, start_ms, end_ms, pause_before_ms, pause_after_ms}: {
          id: number; text: string; start_ms: number; end_ms: number; pause_before_ms: number; pause_after_ms: number;
        }) => [id, text, start_ms, end_ms, pause_before_ms, pause_after_ms])};
      return {content: [{type: 'text', text: JSON.stringify(document)}], details};
    },
  });
  pi.registerTool({
    name: 'run_semantic_trim', label: '准备口播精剪',
    description: '用户委托把当前原声口播精简到目标时长时调用。一次准备待审片方案，返回实际时长、删段和原因。填目标毫秒，无需先分页读取原片词语，也无需再提交编辑。已有剪辑方案时先检查原结果。',
    parameters: {type: 'object', properties: {target_duration_ms: {type: 'integer', minimum: 500}},
      required: ['target_duration_ms'], additionalProperties: false},
    execute: async (callId: string, {target_duration_ms}: {target_duration_ms: number}) => {
      if (!Number.isSafeInteger(target_duration_ms) || target_duration_ms < 500)
        throw new Error('请提供至少半秒的目标时长。');
      if (!selectedTaskVersion) throw new Error('请先打开已有故事板的口播作品。');
      if (hasPreview() || hasCreationAction() || hasEditControlWrite())
        throw new Error('这次已有修改或制作安排，请先查看结果。');
      const source = readActionSource();
      if (!source.turnId || !source.userInstruction || !callId) throw new Error('请在作品中重新提出精剪要求。');
      const requestId = typedRequestId(source.turnId, callId);
      markPreview();
      const result = await request(`${root}/skills/semantic-trim`, {method: 'POST', body: JSON.stringify({
        target_duration_ms, request_id: requestId,
        expected_timeline_version_id: selectedTaskVersion.timeline_version_id,
        expected_timeline_sequence: selectedTaskVersion.timeline_sequence,
        assistant_turn_id: source.turnId,
      })});
      const review = result.semantic_trim;
      if (result.request_id !== requestId || !review || (result.preview !== null && !result.preview?.proposal?.id))
        throw new Error('暂时无法确认这次精剪的结果，请先查看原请求。');
      const query = `${root}/assistant/edit-requests/${requestId}?phase=preview`;
      const details = result.preview?.proposal?.id
        ? {kind: 'edit_preview', preview: {...result.preview, semantic_trim: review, request_id: requestId, request_query_url: query}}
        : {kind: 'semantic_trim_review', semantic_trim: review};
      const {retained_segments, ...summary} = review;
      const proposalReady = details.kind === 'edit_preview';
      return {
        content: [{
          type: 'text',
          text: JSON.stringify({
            ...summary,
            proposal_ready: proposalReady,
            ...(proposalReady ? {
              next_action: '已生成待审片精剪提案，请立即结束本轮并用中文向用户汇报删减方案，等待用户在工作台确认，不要再调用 apply_typed_edit 或其他工具。',
            } : {}),
          }),
        }],
        details,
      };
    },
  });
}
