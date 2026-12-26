import { git, requireSame, snapshot, verify } from './gate.mjs';
import { call, RateLimit, reviewOf, runEngine } from './runners.mjs';
import { notify } from './notify.mjs';

const success = new Set(['QA_PASSED','READY_FOR_HUMAN_MERGE']);
const writes = new Set(['COMMIT','PUSH','CREATE']);

function report(ctx, state) {
  const ok = success.has(state.status);
  const paused = state.status === 'PAUSED_RATE_LIMIT';
  console.log('【给主理人的 3 句话】');
  console.log(ok ? '只读审查已通过。' : paused ? '服务限流，任务已暂停。' : '任务已停下，需要人工核对。');
  console.log('尚未合并，现有成果保留在工作区或提交中。');
  console.log(state.pending ? '请先核实上次写入结果，避免重复操作。' :
    state.status === 'CHECKS_PENDING' ? '请等检查结束后继续查看结果。' :
    paused ? '请待额度恢复后手动继续。' : ok ? '请核对审查意见与验证结果后决定下一步。' : '请交由主控仲裁。');
  console.log('【AI 间技术交接块】');
  console.log(JSON.stringify({spec:ctx.specPath, checkpoint:ctx.dir, ...state},null,2));
  return ok ? 0 : 1;
}

function requireApproval(ctx, state, branch) {
  if (!ctx.options['create-pr'] || reviewOf(state.review).verdict === 'BLOCK') throw new Error('Missing PR approval');
  if (!branch || ['main','master'].includes(branch)) throw new Error('Feature branch required');
}

async function publish(ctx, state) {
  const {cwd, options, spec} = ctx;
  const current = requireSame(ctx,state);
  const branch = current.branch;
  requireApproval(ctx,state,branch);
  const gh = options['gh-bin'];
  switch (state.phase) {
    case 'COMMIT': {
      if (!current.files.length) throw new Error('No changes to publish');
      if (current.dirty.length) {
        const unstaged = new Set([...git(cwd,'diff','--name-only','--no-renames','-z','--').split('\0'),
          ...git(cwd,'ls-files','--others','--exclude-standard','-z').split('\0')]);
        const files = current.dirty.filter(file => unstaged.has(file));
        if (files.length) git(cwd,'add','--',...files);
        const staged = snapshot(ctx);
        if (staged.errors.length || staged.head !== current.head || staged.branch !== branch ||
            staged.contentHash !== current.contentHash ||
            git(cwd,'diff','--name-only','-z','--')) {
          throw new Error('Unexpected staged changes');
        }
        const tree = git(cwd,'write-tree').trim();
        git(cwd,'commit','-m','Agent Loop ' + spec.spec_id);
        const committed = snapshot(ctx);
        if (committed.errors.length || committed.dirty.length || committed.branch !== branch ||
            git(cwd,'rev-parse','HEAD^{tree}').trim() !== tree) throw new Error('Commit differs from staged files');
        state.head = committed.head;
        state.approved = committed.fingerprint;
      }
      state.phase = 'PUSH';
      break;
    }
    case 'PUSH':
      await call(cwd,'git',['push','origin',state.head + ':refs/heads/' + branch]);
      state.phase = 'CREATE';
      break;
    case 'CREATE': {
      const url = await call(cwd,gh,['pr','create','--head',branch,'--base','main','--title',spec.spec_id,
        '--body',state.review.summary_for_owner]);
      if (!/^https?:\/\/[^\s]+\/pull\/\d+$/.test(url)) throw new Error('Could not confirm PR URL');
      state.pr = url;
      state.phase = 'CHECKS';
      break;
    }
    case 'CHECKS': {
      // gh returns 8 for pending checks and 1 for failures. Preserve the actual check list.
      const checks = await call(cwd,gh,['pr','checks',state.pr,'--json','name,bucket,state'],'',[1,8]);
      state.checks = JSON.parse(checks.text);
      if (checks.code === 1 || !Array.isArray(state.checks) || !state.checks.length ||
          !state.checks.every(c => ['pass','skipping','pending'].includes(c.bucket))) {
        throw new Error('PR checks not green');
      }
      state.status = checks.code === 8 || state.checks.some(c => c.bucket === 'pending') ?
        'CHECKS_PENDING' : 'READY_FOR_HUMAN_MERGE';
      break;
    }
    default: throw new Error('Invalid checkpoint phase');
  }
}

function gate(ctx, state) {
  const before = snapshot(ctx);
  if (before.branch !== state.branch || before.head !== state.head) throw new Error('Unexpected branch or commit');
  state.reports = before.errors.length ? [] : verify(ctx);
  const after = snapshot(ctx);
  const failures = [...before.errors, ...state.reports.filter(r => r.failed)];
  if (before.fingerprint !== after.fingerprint) failures.push({reason:'Verification modified files',errors:after.errors});
  if (failures.length) {
    state.feedback = failures;
    if (state.retries >= ctx.spec.max_gate_retries) throw new Error('Gate retry budget exhausted');
    state.retries++;
    state.phase = 'EXEC';
    return;
  }
  state.approved = after.fingerprint;
  state.phase = 'QA';
}

async function review(ctx, state) {
  let result;
  try {
    result = await runEngine(ctx,state,true);
  } finally {
    // Check even if the reviewer failed or reported a rate limit.
    requireSame(ctx,state);
  }
  state.review = result;
  state.lessons = [...new Set([...state.lessons,...result.lessons])];
  if (result.verdict === 'BLOCK') {
    state.feedback = result.issues;
    if (state.round >= ctx.spec.max_rounds) throw new Error('QA round budget exhausted');
    state.round++;
    state.phase = 'EXEC';
  } else if (state.publish) {
    state.phase = 'COMMIT';
  } else {
    state.status = 'QA_PASSED';
  }
}

async function runPhase(ctx, state) {
  const phase = state.phase;
  if (phase === 'GATE') return gate(ctx,state);
  const label = phase === 'EXEC' ? `EXEC (${ctx.spec.executor_engine})` :
    phase === 'QA' ? `QA (${ctx.spec.qa_engine})` : phase;
  process.stderr.write(label + ' start\n');
  const start = performance.now();
  const priorReview = state.review;
  let outcome = 'STOP';
  try {
    if (phase === 'EXEC') {
      await runEngine(ctx,state,false);
      state.phase = 'GATE';
    } else if (phase === 'QA') {
      await review(ctx,state);
    } else {
      await publish(ctx,state);
    }
    outcome = phase === 'CHECKS' ? state.status : 'done';
  } finally {
    if (phase === 'QA' && state.review !== priorReview) outcome = state.review.verdict;
    process.stderr.write(`${label} ${outcome} ${Math.round(performance.now() - start)}ms\n`);
  }
}

export async function loop(ctx, state, save) {
  if (success.has(state.status)) {
    const current = requireSame(ctx,state);
    if (state.status !== 'QA_PASSED' || state.publish || !ctx.options['create-pr']) return report(ctx,state);
    requireApproval(ctx,state,current.branch);
    state.publish = true;
    state.status = 'RUNNING';
    state.phase = 'COMMIT';
  }
  if (state.status === 'PAUSE_HUMAN') return report(ctx,state);
  try {
    if (state.pending) throw new Error('Unconfirmed operation: ' + state.pending);
    if (state.branch !== ctx.initial.branch || state.head !== ctx.initial.head ||
        (state.pausedAt && state.pausedAt !== ctx.initial.fingerprint)) throw new Error('Checkpoint worktree mismatch');
    if (ctx.initial.errors.length && state.phase === 'EXEC' && !state.retries) {
      state.feedback = ctx.initial.errors;
      throw new Error('Pre-existing out-of-scope changes');
    }
    state.status = 'RUNNING';
    delete state.error;
    delete state.pausedAt;
    let round;
    while (state.status === 'RUNNING') {
      if (state.round !== round) {
        round = state.round;
        process.stderr.write(`round ${round}/${ctx.spec.max_rounds}\n`);
      }
      if (writes.has(state.phase)) state.pending = state.phase;
      save();
      await runPhase(ctx,state);
      delete state.pending;
    }
  } catch (err) {
    state.error = err.message;
    state.status = err instanceof RateLimit ? 'PAUSED_RATE_LIMIT' : 'PAUSE_HUMAN';
    if (err instanceof RateLimit) state.pausedAt = snapshot(ctx).fingerprint;
  }
  save();
  if (state.status !== 'QA_PASSED') notify(state.status + ' — ' + ctx.spec.spec_id);
  return report(ctx,state);
}
