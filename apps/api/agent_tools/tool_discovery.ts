import type {ToolRegistrar} from './diary/contracts.ts';
import type {readAgentContext} from './diary/trusted-context.ts';

export const discoveryToolName = 'tool_search';

type ToolName = {name: string};
type SystemToolChanges = {role: string; toolsAdded?: ToolName[]; toolsRemoved?: ToolName[]};
type SearchRegistrar = ToolRegistrar & {
  getAllTools(): ToolName[];
  getActiveTools(): string[];
  setActiveTools(names: string[]): void;
};

export type DiscoveryOptions = {mode: 'codemode'} | {
  mode: 'tool_search';
  createToolSearchExtension(): (agent: SearchRegistrar) => void;
};

const workspaceBootstrapTools = new Set([
  'read_workspace_context', 'read_material_library_status', 'search_material_library',
  'read_selected_material', 'read_selected_profile', 'read_selected_knowledge', 'read_selected_reference',
  'find_evidence_cuts', 'create_evidence_source_task', 'create_source_task', 'read_source_task',
]);

export function workspaceToolNeedsDiscovery(name: string) {
  return !workspaceBootstrapTools.has(name);
}

type InputContext = ReturnType<typeof readAgentContext>;

function hasMaterialBinding(context: InputContext, segmentOnly = false) {
  const selection = context.readMaterialSelection();
  return Boolean(selection?.assetId && (selection.scope !== 'segment' || selection.segmentId)
    && (!segmentOnly || selection.scope === 'segment')
    && (!context.taskId || (context.selectedRefs.length === 1 && context.selectedRefs[0].startsWith('clip:'))));
}

// These definitions are registered even without a selected object. Mirror only
// their unconditional binding requirements. Argument and version checks stay in the tool.
const requiredBindings = new Map<string, (context: InputContext) => boolean>([
  ['read_selected_reference', context => context.selectedReferences.length > 0],
  ['read_selected_profile', context => Boolean(context.selectedProfile)],
  ['read_selected_knowledge', context => Boolean(context.selectedKnowledge)],
  ['read_selected_material', hasMaterialBinding],
  ['suggest_selected_material_tags', context => hasMaterialBinding(context, true)],
  ['update_selected_material_tags', hasMaterialBinding],
]);

export function isInputBoundTool(name: string) {
  return requiredBindings.has(name);
}

export function hasRequiredToolBinding(name: string, context: InputContext) {
  return requiredBindings.get(name)?.(context) ?? true;
}

export function registerScopedToolSearch(agent: SearchRegistrar, create: () => (api: SearchRegistrar) => void,
  available: (name: string) => boolean, loaded: (name: string) => void) {
  create()({
    registerTool: tool => agent.registerTool(tool),
    getAllTools: () => agent.getAllTools().filter(tool => available(tool.name)),
    getActiveTools: () => agent.getActiveTools(),
    setActiveTools: names => {
      const active = agent.getActiveTools();
      const next = [...new Set([...active, ...names.filter(available)])];
      agent.setActiveTools(next);
      for (const name of agent.getActiveTools()) {
        if (available(name)) loaded(name);
      }
    },
  });
}

/** Scope the in-flight request, leaving stored tool changes and receipts intact. */
export function projectToolDeclarations<T extends SystemToolChanges>(messages: T[], permits: (name: string) => boolean): T[] {
  return messages.map(message => {
    if (message.role !== 'system') return message;
    const {toolsAdded, toolsRemoved, ...rest} = message;
    const added = toolsAdded?.filter(tool => permits(tool.name));
    const removed = toolsRemoved?.filter(tool => permits(tool.name));
    if (added?.length === toolsAdded?.length && removed?.length === toolsRemoved?.length) return message;
    return {...rest, ...(added?.length ? {toolsAdded: added} : {}), ...(removed?.length ? {toolsRemoved: removed} : {})} as T;
  });
}
