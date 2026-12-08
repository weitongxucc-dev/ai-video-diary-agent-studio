/** Stable public registration entry; selection/CAS expectation has one owner. */
import type {MaterialToolsContext} from './materials/contracts.ts';
import type {ToolRegistrar} from './diary/contracts.ts';
import {createMaterialSelection} from './materials/selection.ts';
import {registerMaterialReads} from './materials/reads.ts';
import {registerMaterialTagCommands} from './materials/tags.ts';
export type {MaterialSelection, MaterialAsset, MaterialToolsContext} from './materials/contracts.ts';

export function registerMaterialTools(pi: ToolRegistrar, context: MaterialToolsContext) {
  const {scopeLabel, boundSelection, selectedObject, verifyVersion, projection, advanceVersion, resolveMaterialReference} = createMaterialSelection(context.selection);
  const {request, searchCutsForInput} = context;
  registerMaterialReads(pi, {request, searchCutsForInput, boundSelection, selectedObject, verifyVersion, projection});
  registerMaterialTagCommands(pi, {request, scopeLabel, boundSelection, selectedObject, verifyVersion, projection, advanceVersion});
  return resolveMaterialReference;
}
