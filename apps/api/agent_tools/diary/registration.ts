import {AsyncLocalStorage} from 'node:async_hooks';
import type {ToolRegistrar, ActionSource} from './contracts.ts';
import {operationEditCapabilities} from './schemas.ts';

const inputBoundActions = new Set([
  'import_audio_resource','read_audio_resource_request','read_audio_resource_import','read_audio_resource_history',
  'create_source_task', 'create_evidence_source_task', 'read_source_task',
  'save_visual_template', 'update_visual_template',
  'run_semantic_trim', 'apply_typed_edit', 'preview_typed_edit', 'preview_media_script', 'preview_media_script_tool',
  'continue_task_quality_check', 'observe_task_output', 'save_media_script_tool', 'update_media_script_tool', 'revoke_media_script_tool',
  'start_creation_execution', 'resume_creation_execution', 'cancel_creation_execution',
  'read_creation_execution', 'read_segment_visual_decision', 'read_execution_capabilities', 'read_script_sections',
  'prepare_device_resources', 'read_device_preparation', 'finalize_device_preparation',
  'start_script_window', 'patch_script_sections', 'confirm_saved_script', 'read_script_window_request',
  'regenerate_storyboard', 'read_storyboard_regeneration',
  'select_narration_voice',
  'preview_edit_selection', 'discard_edit_proposal', 'undo_last_edit', 'redo_last_edit',
]);

export function createToolCallScope(readActionSource: () => ActionSource) {
  const call = new AsyncLocalStorage<{signal: AbortSignal | undefined; toolCallId: string}>();
  return {
    getSignal: () => call.getStore()?.signal,
    getToolCallId: () => call.getStore()?.toolCallId,
    bind: (agent: ToolRegistrar): ToolRegistrar => new Proxy(agent,{get(target,property) {
      if (property !== 'registerTool') {
        const value=Reflect.get(target,property);
        return typeof value === 'function' ? value.bind(target) : value;
      }
      return (tool: any) => target.registerTool({...tool,
      ...(tool.name === 'read_task_edit_capabilities' ? {
        description: '读取当前作品的真实编辑能力。指定 operation_type 查看这一项的完整参数、约束和单位。',
        parameters: {...tool.parameters, properties: {operation_type: {type: 'string'}}},
      } : {}),
      outputSchema: {type: "object", additionalProperties: true},
      execute: (...args: any[]) => call.run({signal: args[2], toolCallId: call.getStore()?.toolCallId ?? args[0]}, async () => {
        const source = readActionSource();
        let result = await tool.execute(...args);
        if (tool.name === 'read_task_edit_capabilities' && !result.isError && args[1]?.operation_type) {
          const capabilities = operationEditCapabilities(result.details, args[1].operation_type);
          result = {...result, details: capabilities, content: [{type: 'text', text: JSON.stringify(capabilities)}]};
        }
        const details = {...result.details, invocation_input_id: source.inputId || source.turnId || null,
          ...(inputBoundActions.has(tool.name)
            ? {input_id: source.inputId ?? null, input_turn_id: source.inputTurnId ?? null} : {})};
        return {...result, details, structuredContent: details};
      }),
      });
    }}),
  };
}
