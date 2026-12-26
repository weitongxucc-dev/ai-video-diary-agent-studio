#!/usr/bin/env node
import { readFileSync, realpathSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { parseArgs } from 'node:util';
import { parseSpec, commandArgs } from './agent-loop/frontmatter.mjs';
import { git, knownFailures, snapshot } from './agent-loop/gate.mjs';
import { loop } from './agent-loop/loop.mjs';
import { plan } from './agent-loop/runners.mjs';
import { stateDirectory, withState } from './agent-loop/state.mjs';

async function main() {
  const flags = ['dry-run','resume','create-pr'];
  const strings = ['spec','worktree','state-dir','codex-bin','claude-bin','gh-bin','executor-model','qa-model'];
  const {values:options} = parseArgs({options:Object.fromEntries([
    ...flags.map(k => [k,{type:'boolean'}]),
    ...strings.map(k => [k,{type:'string'}]),
  ])});
  if (!options.spec) throw new Error('Required: --spec <path>');
  for (const key of strings.filter(k => /-(bin|model)$/.test(k))) {
    options[key] ??= process.env['AGENT_LOOP_' + key.toUpperCase().replaceAll('-','_')];
    if (key.endsWith('-bin')) options[key] ||= key.slice(0,-4);
  }
  const cwd = realpathSync(options.worktree || '.');
  if (realpathSync(git(cwd,'rev-parse','--show-toplevel').trim()) !== cwd) throw new Error('Expected worktree root');
  const specPath = realpathSync(resolve(cwd,options.spec));
  const source = readFileSync(specPath,'utf8');
  const spec = parseSpec(source);
  const base = git(cwd,'rev-parse','--verify','--end-of-options',spec.baseline_ref + '^{commit}').trim();
  const root = options['state-dir'] ? resolve(options['state-dir']) : join(cwd,'.tmp','agent-loop');
  const dir = stateDirectory(cwd,join(root,spec.spec_id));
  const ctx = { cwd, specPath, source, options, spec, base, dir, known:knownFailures(cwd,spec) };
  ctx.initial = snapshot(ctx);
  ctx.protectedBase = ctx.initial.protectedNow;
  if (options['create-pr'] && (!ctx.initial.branch || ['main','master'].includes(ctx.initial.branch))) {
    throw new Error('Feature branch required');
  }
  if (options['dry-run']) {
    if (ctx.initial.errors.length) throw new Error(JSON.stringify(ctx.initial.errors));
    console.log(JSON.stringify({spec:spec.spec_id, base, dir, files:ctx.initial.files,
      executor:plan(ctx,false), verify:spec.verify_commands.map(commandArgs),
      qa:plan(ctx,true), createPR:!!options['create-pr']},null,2));
    return 0;
  }
  return withState(ctx, (state,save) => loop(ctx,state,save));
}

try {
  process.exitCode = await main();
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
