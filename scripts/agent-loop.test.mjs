import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseSpec } from './agent-loop/frontmatter.mjs';
import { failureIds, verify } from './agent-loop/gate.mjs';
import { notify } from './agent-loop/notify.mjs';

const scripts = fileURLToPath(new URL('.', import.meta.url));
const entry = join(scripts, 'agent-loop.mjs');
const spec = `---
spec_id: trial
max_rounds: 2
allowed_files:
  - src/
  - apps/
  - AGENTS.md
forbidden_files:
  - apps/
verify_commands:
  - node verify.mjs
---
# Trial`;
const read = (path) => readFileSync(path, 'utf8');
const lines = (path) => existsSync(path) ? read(path).trim().split('\n').map(JSON.parse) : [];

test('strict header, POSIX paths, defaults, no ambiguous authority', () => {
  const parsed = parseSpec(spec.replace('src/', 'src\\'));
  assert.equal(parsed.allowed_files[0], 'src/');
  assert.equal(parsed.baseline_ref, 'origin/main');
  assert.equal(parsed.max_gate_retries, 2);
  for (const field of ['qa_engine: codex', 'executor_engine: other', 'max_rounds: 3',
    'max_gate_retries: 3', 'max_gate_retries: 0', 'spec_id: ../trial',
    'baseline_ref: --help', 'unknown: true', 'allowed_files: []', 'verify_commands: []',
    'allowed_files:\n  - ../escape', 'allowed_files:\n  - C:\\a', 'allowed_files:\n  - /',
    'allowed_files:\n  - :/evil', 'allowed_files:\n  - ./', 'allowed_files:\n  - *alias',
    'verify_commands:\n  - node ok && echo bad', 'max_rounds: "2"']) {
    const key = field.split(':')[0];
    const pattern = new RegExp('^' + key + ':.*(?:\\n  - .*)*', 'm');
    assert.throws(() => parseSpec(pattern.test(spec) ? spec.replace(pattern, field) :
      spec.replace('# Trial', '').replace('\n---', '\n' + field + '\n---')), field);
  }
  for (const bad of ['# no header', spec.replace('max_rounds: 2\n', ''),
    spec.replace('---\n#', ''), spec.replace('trial', 'trial\nspec_id: more')]) {
    assert.throws(() => parseSpec(bad));
  }
});

test('extract exact pytest, TAP and Node spec reporter IDs', () => {
  assert.deepEqual(failureIds('FAILED tests/a.py::test_one[x] - AssertionError\n' +
    'not ok 4 - name with spaces\n✖ a title (3.17ms)\n✖ failing tests:'), [
    'tests/a.py::test_one[x]', 'name with spaces', 'a title',
  ]);
});

// Every engine and hosting call is redirected to this local fixture.
const stub = String.raw`
import { appendFileSync, readFileSync, writeFileSync, existsSync } from 'node:fs';
import { basename } from 'node:path';
const [, file, ...args] = process.argv;
const bin = basename(file, '.mjs');
const role = bin === 'gh' ? args[1] : args.includes('--json-schema') || args.includes('--output-schema') ? 'qa' : 'exec';
const prompt = bin === 'gh' ? '' : readFileSync(0, 'utf8');
const { LOG, CASE } = process.env;
const n = existsSync(LOG) ? readFileSync(LOG, 'utf8').trim().split('\n').map(JSON.parse).filter(c => c.role === role).length : 0;
appendFileSync(LOG, JSON.stringify({role, bin, args, prompt}) + '\n');
function stop(signal) { console.error(signal); process.exit(1); }
if (role === 'create') {
  if (CASE === 'ambiguous') stop('HTTP 429');
  console.log('https://example.invalid/pull/4');
} else if (role === 'checks') {
  if (CASE === 'checks-rate' && !n) stop('rate_limit');
  if (CASE === 'pending' && !n) {
    console.log('[{"name":"test","bucket":"pending"}]');
    process.exit(8);
  }
  console.log('[{"name":"test","bucket":"pass"}]');
} else if (role === 'exec') {
  if (!n && CASE === 'rate') stop('HTTP 429');
  if (!n && CASE === 'quota') stop('quota_exhausted');
  if (!n && CASE === 'stream') {
    console.log(JSON.stringify({type:'error',message:'HTTP 429'}));
    setTimeout(() => writeFileSync('unexpected-retry','bad'), 3000);
  }
  if (CASE === 'repair' && !n) writeFileSync('rogue','bad');
  if (CASE === 'repair' && n) writeFileSync('rogue','old');
  if (CASE === 'env-example') writeFileSync('src/.env.example','allowed');
  writeFileSync('src/main', 'new:' + n);
  if (CASE === 'long-line') writeFileSync('src/main', '变更'.repeat(10000) + 'hidden-tail');
  if (CASE === 'many-lines') writeFileSync('src/main', 'x\n'.repeat(900) + 'hidden-tail');
  writeFileSync('src/new 中文 [1]', 'new');
  if (['apps/x', 'AGENTS.md', 'rogue', 'untitled.excalidraw', 'src/.env.secret', 'src/GEMINI.md'].includes(CASE)) writeFileSync(CASE, 'bad');
  if (CASE === 'rename') {
    const {execFileSync} = await import('node:child_process');
    if (!n) execFileSync('git', ['mv', 'rogue', 'src/moved']);
  }
  console.log('{"result":"done"}');
} else {
  if (!n && CASE === 'qa-rate') stop('overloaded');
  if (CASE === 'tamper') writeFileSync('src/new 中文 [1]', 'bad');
  if (CASE === 'tracked') writeFileSync('src/main', 'bad');
  const verdict = CASE === 'block' || (CASE === 'retry' && !n) ? 'BLOCK' : CASE === 'notes' ? 'PASS WITH NOTES' : 'PASS';
  const review = {verdict, summary_for_owner:'checked', issues:verdict === 'BLOCK' ? ['src/main:12 fix it'] : [], lessons:['keep boundaries']};
  if (CASE === 'bad-json') delete review.issues;
  if (bin === 'codex') {
    JSON.parse(readFileSync(args[args.indexOf('--output-schema')+1]));
    writeFileSync(args[args.indexOf('-o')+1], JSON.stringify(review));
  } else {
    JSON.parse(args[args.indexOf('--json-schema')+1]);
    console.log(JSON.stringify({structured_output:review}));
  }
}
`;

function fixture(t, scenario = '', header = spec) {
  const root = mkdtempSync(join(tmpdir(), 'agent loop '));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const cwd = join(root, 'repo');
  const bin = name => join(root, name + '.mjs');
  const env = { ...process.env, CASE: scenario, LOG: join(root, 'calls'), GIT_TRACE2_EVENT: join(root, 'trace'),
    GIT_CONFIG_NOSYSTEM: '1', GIT_CONFIG_GLOBAL: join(root, 'empty'),
    AGENT_LOOP_CODEX_BIN: bin('codex'), AGENT_LOOP_CLAUDE_BIN: bin('claude'),
    AGENT_LOOP_GH_BIN: bin('gh'), AGENT_LOOP_QA_MODEL: 'qa-test', AGENT_LOOP_EXECUTOR_MODEL: 'exec-test',
    PATH: root + (process.platform === 'win32' ? ';' : ':') + process.env.PATH };
  for (const key of ['GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'NODE_TEST_CONTEXT']) delete env[key];
  for (const name of ['codex', 'claude', 'gh']) writeFileSync(bin(name), stub);
  writeFileSync(join(root, 'osascript'), '#!/bin/sh\nexit 0\n', { mode: 0o755 });
  const git = (...args) => execFileSync('git', args, { cwd, env, encoding:'utf8', stdio:['ignore','pipe','pipe'] }).trim();
  for (const dir of ['src', 'apps']) mkdirSync(join(cwd, dir), { recursive:true });
  const put = (name, data) => writeFileSync(join(cwd, name), data);
  put('.gitignore', (scenario === 'visible-state' ? '' : '.tmp/\n') + '.env\n.env.*\n!.env.example\n');
  put('spec.md', header);
  put('known.json', JSON.stringify({failed_ids:['tests/x.py::test_a', 'old test']}));
  if (scenario === 'mixed-summary') {
    put('known.json', JSON.stringify(['tests/x.py::test_a','tests/setup.py::test_known','old test']));
  }
  put('verify.mjs', `
    import {appendFileSync} from 'node:fs';
    const mode = process.env.CASE;
    appendFileSync(process.env.LOG, JSON.stringify({role:'verify'})+'\\n');
    if (mode === 'verify-write') appendFileSync('src/main','changed');
    if (mode === 'unknown') process.exit(2);
    if (mode === 'warnings') console.log('✖ 5 problems (0 errors, 5 warnings)');
    if (mode === 'success-log') console.log('not ok 1 - quoted log\\n# fail 2');
    if (mode === 'lint-error') {
      console.error('✖ 2 problems (1 error, 1 warning)');
      process.exitCode = 1;
    }
    if (mode === 'mixed-summary') {
      console.log('FAILED tests/x.py::test_a - assertion');
      console.error(process.env.EXTRA_SUMMARY);
      process.exitCode = 1;
    }
    if (['known','new'].includes(mode)) {
      console.log('FAILED tests/x.py::test_a - assertion\\nnot ok 1 - old test');
      if (mode === 'new') console.log('not ok 2 - regression');
      process.exit(1);
    }
  `);
  for (const name of ['src/main', 'rogue', 'AGENTS.md', 'apps/x']) put(name, 'old');
  git('init', '-q', '-b', 'feature');
  git('config','user.name','Loop Test');
  git('config','user.email','test@example.invalid');
  git('add', '--', 'src/main', 'apps/x', 'AGENTS.md', 'rogue', 'spec.md', '.gitignore', 'verify.mjs', 'known.json');
  git('commit', '-qm', 'base');
  git('update-ref','refs/remotes/origin/main','HEAD');
  git('init','--bare','-q',join(root,'bare'));
  git('remote','add','origin',join(root,'bare'));
  const statePath = join(cwd,'.tmp/agent-loop/trial/state.json');
  const run = (...extra) => spawnSync(process.execPath, [entry, '--worktree', cwd, '--spec', 'spec.md',
    '--executor-model','override', ...extra], {cwd:root, env, encoding:'utf8', timeout:30000});
  const calls = role => lines(env.LOG).filter(c => c.role === role);
  const check = (result, status, ok = false, path = statePath) => {
    assert.equal(result.status, ok ? 0 : 1, result.error?.message || result.stdout + result.stderr);
    const state = JSON.parse(read(path));
    assert.equal(state.status, status, result.stdout + result.stderr);
    return state;
  };
  return { root, cwd, run, calls, check, git, put, env, statePath };
}

for (const mode of ['pass', 'notes', 'retry', 'checks-rate', 'pending']) {
  test('publish only reviewed paths to local bare repo: ' + mode, t => {
    const f = fixture(t, mode, mode === 'notes' ? spec.replace('max_rounds:', 'executor_engine: claude\nqa_engine: codex\nmax_rounds:') : spec);
    let result = f.run('--create-pr');
    if (mode === 'checks-rate' || mode === 'pending') {
      f.check(result, mode === 'pending' ? 'CHECKS_PENDING' : 'PAUSED_RATE_LIMIT');
      result = f.run('--resume', '--create-pr');
    }
    const s = f.check(result, 'READY_FOR_HUMAN_MERGE', true);
    assert.deepEqual(s.lessons, ['keep boundaries']);
    assert.equal(s.checks[0].bucket,'pass');
    assert.equal(f.git('rev-parse','HEAD'), f.git('rev-parse','origin/feature'));
    assert.equal(f.git('rev-list','--count','HEAD'), '2');
    assert.equal(f.calls('create').length, 1);
    const adds = lines(f.env.GIT_TRACE2_EVENT).filter(c => c.event === 'start' && c.argv[1] === 'add');
    assert.deepEqual(adds.at(-1).argv.slice(1), ['add','--','src/main','src/new 中文 [1]']);
    const [exec] = f.calls('exec'), [qa] = f.calls('qa');
    assert.ok(exec.args.includes('override') && qa.args.includes('qa-test'));
    assert.ok(exec.args.includes(mode === 'notes' ? 'acceptEdits' : 'workspace-write'));
    assert.ok(qa.args.includes(mode === 'notes' ? 'read-only' : 'Edit,Write,NotebookEdit'));
    if (mode === 'retry') assert.match(f.calls('exec')[1].prompt, /src\/main:12/);
    f.check(f.run('--resume','--create-pr'), 'READY_FOR_HUMAN_MERGE', true);
    assert.equal(f.calls('create').length, 1);
    assert.equal(f.calls('qa').length, mode === 'retry' ? 2 : 1);
  });
}

for (const mode of ['apps/x','AGENTS.md','rogue','untitled.excalidraw','src/.env.secret','src/GEMINI.md','rename']) {
  test('scope before verification and QA: ' + mode, t => {
    const f = fixture(t, mode);
    const result = f.run('--create-pr');
    f.check(result, 'PAUSE_HUMAN');
    assert.equal(f.calls('exec').length, 3);
    assert.ok(f.calls('exec')[1].prompt.includes(mode === 'rename' ? 'rogue' : mode));
    for (const role of ['qa','verify','create']) assert.equal(f.calls(role).length, 0);
    assert.match(result.stdout + result.stderr, /【给主理人的 3 句话】[\s\S]*【AI 间技术交接块】/);
  });
}

for (const mode of ['known','new','unknown']) {
  test('known failure delta: ' + mode, t => {
    const f = fixture(t, mode, spec.replace('max_rounds:', 'baseline_known_failures_file: known.json\nmax_rounds:'));
    const pass = mode === 'known';
    f.check(f.run(), pass ? 'QA_PASSED' : 'PAUSE_HUMAN', pass);
    assert.equal(f.calls('qa').length, pass ? 1 : 0);
    if (mode === 'new') assert.match(f.calls('exec')[1].prompt, /regression/);
  });
}

function mixedSummary(t, extra) {
  const f = fixture(t, 'mixed-summary', spec.replace('max_rounds:', 'baseline_known_failures_file: known.json\nmax_rounds:'));
  f.env.EXTRA_SUMMARY = extra;
  return f;
}

test('mixed summary: a known FAILED cannot mask a new pytest ERROR', t => {
  const id = 'tests/setup.py::test_new[param]';
  const f = mixedSummary(t, '\x1b[31mERROR\x1b[0m ' + id + ' - fixture unavailable');
  const result = f.run();
  assert.equal(f.calls('qa').length, 0);
  const state = f.check(result, 'PAUSE_HUMAN');
  assert.deepEqual(state.feedback[0].ids, ['tests/x.py::test_a', id]);
  assert.deepEqual(state.feedback[0].added, [id]);
  assert.equal(state.feedback[0].failed, true);
  assert.ok(f.calls('exec')[1].prompt.includes(id));
});

test('mixed summary: a fully known pytest ERROR is allowed', t => {
  const f = mixedSummary(t, 'ERROR tests/setup.py::test_known - fixture unavailable\n1 failed, 1 error in 0.2s');
  const state = f.check(f.run(), 'QA_PASSED', true);
  assert.deepEqual(state.reports[0].ids, ['tests/x.py::test_a','tests/setup.py::test_known']);
  assert.equal(f.calls('qa').length, 1);
});

test('mixed summary: a known TAP diagnostic is not a separate failure', t => {
  const f = mixedSummary(t, 'not ok 1 - old test\n  ---\n  error: old assertion\n  ...\n# fail 1');
  const state = f.check(f.run(), 'QA_PASSED', true);
  assert.deepEqual(state.reports[0].ids, ['tests/x.py::test_a','old test']);
  assert.equal(f.calls('qa').length, 1);
});

for (const extra of ['ERROR', 'ERROR: runner stopped', 'INTERNALERROR> plugin crashed', 'not ok 2',
  '1 failed, 1 error in 0.2s', '# fail 1']) {
  test('mixed summary: fail closed on incomplete failure output ' + extra, t => {
    const f = mixedSummary(t, extra);
    const result = f.run();
    assert.equal(f.calls('qa').length, 0);
    const state = f.check(result, 'PAUSE_HUMAN');
    assert.equal(state.feedback[0].failed, true);
    assert.ok(state.feedback[0].detail.includes(extra));
  });
}

// Exercise the gate with nonzero exits even when every reported ID is known.
function checkSummary(t, output) {
  const cwd = mkdtempSync(join(tmpdir(), 'loop-summary-'));
  t.after(() => rmSync(cwd, {recursive:true, force:true}));
  writeFileSync(join(cwd, 'summary.mjs'), 'console.log(' + JSON.stringify(output) + '); process.exitCode = 1;');
  const [report] = verify({cwd, known:['old test','tests/x.py::test_a'],
    spec:{verify_commands:['node summary.mjs']}});
  assert.equal(report.exit, 1);
  return report;
}

const repeatedSpec = [
  '✖ old test (0.3ms)', 'ℹ fail 1', '✖ failing tests:', 'test at sample.mjs:1:1',
  '✖ old test (0.3ms)', '  Error: boom', '      at TestContext.run (sample.mjs:2:1)',
].join('\n');

test('reporters: spec repetition and stack frames leave a known failure eligible', t => {
  const report = checkSummary(t,repeatedSpec);
  assert.equal(report.failed,false);
  assert.deepEqual(report.ids,['old test']);
  assert.deepEqual(report.added,[]);
  assert.deepEqual(report.unresolved,[]);
});

test('reporters: a new spec failure is added even alongside repeated output', t => {
  const report = checkSummary(t,repeatedSpec.replace('fail 1','fail 2') + '\n✖ new test (0.2ms)');
  assert.equal(report.failed,true);
  assert.deepEqual(report.added,['new test']);
  assert.deepEqual(report.unresolved,[]);
});

test('reporters: duplicate known IDs cannot hide missing spec or pytest nodes', t => {
  for (const output of [repeatedSpec.replace('fail 1','fail 2'),
    'FAILED tests/x.py::test_a\nFAILED tests/x.py::test_a\n2 failed',
    'ERROR tests/x.py::test_a\nERROR tests/x.py::test_a\n2 errors']) {
    const report = checkSummary(t,output);
    assert.deepEqual(report.added,[]);
    assert.equal(report.unresolved.length,1);
    assert.match(report.unresolved[0],/1\/2/);
    assert.equal(report.failed,true);
  }
});

for (const regression of [false,true]) {
  test('reporters: real node --test --test-reporter=spec, new failure ' + regression, t => {
    const header = spec.replace('max_rounds:', 'baseline_known_failures_file: known.json\nmax_rounds:')
      .replace('node verify.mjs','node --test --test-reporter=spec src/spec.test.mjs');
    const f = fixture(t,'',header);
    f.put('src/spec.test.mjs', [
      "import test from 'node:test';",
      "test('old test', () => { throw new Error('boom'); });",
      regression ? "test('new test', () => { throw new Error('regression'); });" : '',
    ].join('\n'));
    const state = f.check(f.run(),regression ? 'PAUSE_HUMAN' : 'QA_PASSED', !regression);
    const [report] = state.reports;
    assert.equal(report.exit,1);
    assert.deepEqual(report.ids,regression ? ['old test','new test'] : ['old test']);
    assert.deepEqual(report.added,regression ? ['new test'] : []);
    assert.deepEqual(report.unresolved,[]);
    assert.equal(report.failed,regression);
    assert.equal(f.calls('qa').length,regression ? 0 : 1);
  });
}

const knownPytest = 'FAILED tests/x.py::test_a - assertion\n';
test('reporters: captured logs and indented pytest details are not summary records', t => {
  const report = checkSummary(t,knownPytest + [
    'Error: logged by known failing test','  Error: boom','    at run (test.py:1)',
    '  FAILED tests/logged.py::example','  ERROR: logged detail','  INTERNALERROR> detail',
    '1 failed in 0.1s',
  ].join('\n'));
  assert.equal(report.failed,false);
  assert.deepEqual(report.ids,['tests/x.py::test_a']);
  assert.deepEqual(report.added,[]);
  assert.deepEqual(report.unresolved,[]);
});

test('reporters: pytest setup failures have IDs and collection errors remain unresolved', t => {
  const id = 'tests/setup.py::test_new[param]';
  const setup = checkSummary(t,knownPytest + 'ERROR ' + id);
  assert.equal(setup.failed,true);
  assert.deepEqual(setup.added,[id]);
  const collection = 'ERROR collecting tests/broken.py';
  const broken = checkSummary(t,knownPytest + collection);
  assert.equal(broken.failed,true);
  assert.deepEqual(broken.ids,['tests/x.py::test_a']);
  assert.deepEqual(broken.unresolved,[collection]);
});

test('reporters: TAP diagnostics stay inside their block and parsing resumes after it', t => {
  const tap = ['not ok 1 - old test','  ---','  error: boom',"  failureType: 'testCodeFailure'",
    '  stack: |-','    Error: boom','    not ok 2','    ✖ nested log','    at run (sample.mjs:1:1)',
    '  ...','# fail 1'].join('\n');
  const report = checkSummary(t,tap);
  assert.equal(report.failed,false);
  assert.deepEqual(report.ids,['old test']);
  assert.deepEqual(report.unresolved,[]);
  const next = checkSummary(t,tap + '\nnot ok 2 - new test');
  assert.equal(next.failed,true);
  assert.deepEqual(next.added,['new test']);
});

test('reporters: crashes without IDs and incomplete reporter records fail closed', t => {
  const crash = checkSummary(t,'runner stopped without a summary');
  assert.deepEqual(crash.ids,[]);
  assert.equal(crash.failed,true);
  for (const marker of ['ERROR: runner stopped','INTERNALERROR> plugin crashed','not ok 2','✖','FAILED']) {
    const report = checkSummary(t,knownPytest + marker);
    assert.deepEqual(report.unresolved,[marker]);
    assert.equal(report.failed,true);
  }
});

for (const mode of ['tamper','tracked','bad-json','block','ambiguous']) {
  test('stop safely: ' + mode, t => {
    const f = fixture(t, mode);
    f.check(f.run('--create-pr'), mode === 'ambiguous' ? 'PAUSED_RATE_LIMIT' : 'PAUSE_HUMAN');
    f.run('--create-pr','--resume');
    assert.equal(f.calls('qa').length, mode === 'block' ? 2 : 1);
    assert.equal(f.calls('create').length, mode === 'ambiguous' ? 1 : 0);
    assert.equal(f.calls('exec').length, mode === 'block' ? 2 : 1);
  });
}

for (const mode of ['rate','quota','qa-rate','stream']) {
  test('explicit resume from rate limit: ' + mode, t => {
    const f = fixture(t, mode);
    const stateDir = join(f.root, 'outside');
    const path = join(stateDir,'trial/state.json');
    const args = ['--state-dir', stateDir];
    f.check(f.run(...args), 'PAUSED_RATE_LIMIT', false, path);
    assert.ok(!existsSync(join(f.cwd,'unexpected-retry')));
    assert.equal(f.calls('exec').length, 1);
    f.check(f.run(...args, '--resume'), 'QA_PASSED', true, path);
    assert.equal(f.calls('exec').length, mode === 'qa-rate' ? 1 : 2);
    assert.equal(f.calls('create').length, 0);
    assert.ok(!existsSync(f.statePath));
  });
}

test('verification cannot change reviewed work', t => {
  const f = fixture(t, 'verify-write');
  f.check(f.run(), 'PAUSE_HUMAN');
  assert.equal(f.calls('qa').length,0);
});

test('configured one-round budgets also stop early', t => {
  const header = spec.replace('max_rounds: 2','max_rounds: 1\nmax_gate_retries: 1');
  const blocked = fixture(t,'block',header);
  blocked.check(blocked.run(), 'PAUSE_HUMAN');
  assert.equal(blocked.calls('qa').length,1);
  const dirty = fixture(t,'rogue',header);
  dirty.check(dirty.run(), 'PAUSE_HUMAN');
  assert.equal(dirty.calls('exec').length,2);
  assert.equal(dirty.calls('qa').length,0);
});

test('pre-existing staged changes and unrelated files are preserved without starting an engine', t => {
  const f = fixture(t);
  f.put('rogue','in progress');
  f.git('add','--','rogue');
  f.put('untitled.excalidraw','draft');
  f.check(f.run('--create-pr'), 'PAUSE_HUMAN');
  assert.equal(f.git('show',':rogue'),'in progress');
  assert.equal(read(join(f.cwd,'untitled.excalidraw')),'draft');
  assert.ok(!existsSync(f.env.LOG));
});

test('a resumed checkpoint cannot escalate publication rights or bypass limits', t => {
  const f = fixture(t,'qa-rate');
  const state = f.check(f.run(),'PAUSED_RATE_LIMIT');
  assert.notEqual(f.run('--resume','--create-pr').status,0);
  writeFileSync(f.statePath, JSON.stringify({...state,round:3}));
  assert.notEqual(f.run('--resume').status,0);
  assert.equal(f.calls('qa').length,1);
  assert.equal(f.calls('create').length,0);
});

test('a repaired violation passes and existing local secrets stay untouched', t => {
  const f = fixture(t,'repair');
  f.put('.env','keep');
  f.check(f.run(), 'QA_PASSED',true);
  assert.equal(f.calls('exec').length,2);
  assert.equal(read(join(f.cwd,'.env')),'keep');
});

test('the example file is allowed, stale approval cannot be replayed', t => {
  const f = fixture(t,'env-example');
  f.check(f.run(), 'QA_PASSED',true);
  f.put('src/main','unreviewed');
  assert.notEqual(f.run('--resume').status,0);
  assert.equal(f.calls('qa').length,1);
});

test('dry-run checks scope and plans commands with no calls or state', t => {
  const f = fixture(t);
  const before = f.git('status','--porcelain');
  const result = f.run('--dry-run','--claude-bin','my-qa');
  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stdout,/my-qa/);
  assert.equal(f.git('status','--porcelain'), before);
  f.put('untitled.excalidraw','other');
  assert.notEqual(f.run('--dry-run').status,0);
  assert.ok(!existsSync(join(f.cwd,'.tmp')));
  assert.ok(!existsSync(f.env.LOG));
});

for (const mode of ['warnings','success-log','lint-error']) {
  test('gate respects process status and excludes lint totals: ' + mode, t => {
    const f = fixture(t,mode);
    const failed = mode === 'lint-error';
    const result = f.run();
    const state = f.check(result,failed ? 'PAUSE_HUMAN' : 'QA_PASSED',!failed);
    const [report] = state.reports;
    assert.equal(report.exit,failed ? 1 : 0);
    assert.equal(report.failed,failed);
    assert.deepEqual(report.ids,[]);
    assert.deepEqual(report.added,[]);
    assert.deepEqual(report.unresolved,[]);
    assert.equal(f.calls('qa').length,failed ? 0 : 1);
    if (failed) {
      assert.match(report.detail,/2 problems/);
      assert.match(result.stderr,/GATE 1\/1.*FAIL.*\d+ms/);
    } else assert.equal(f.calls('exec').length,1);
  });
}

test('progress stays on stderr and stdout contains exactly the owner report and JSON', t => {
  const f = fixture(t,'retry',spec.replace('node verify.mjs','node verify.mjs\n  - node --version'));
  const result = f.run();
  f.check(result,'QA_PASSED',true);
  const {stderr,stdout} = result;
  assert.match(stderr,/round 1\/2[\s\S]*round 2\/2/);
  assert.match(stderr,/EXEC \(codex\).*\d+ms/);
  assert.match(stderr,/GATE 1\/2.*node verify\.mjs.*PASS.*\d+ms/);
  assert.match(stderr,/GATE 2\/2.*node --version.*PASS.*\d+ms/);
  assert.match(stderr,/QA \(claude\).*BLOCK.*\d+ms[\s\S]*QA \(claude\).*PASS.*\d+ms/);
  assert.match(stdout,/^【给主理人的 3 句话】\n(?:[^\n]+\n){3}【AI 间技术交接块】\n\{/);
  assert.equal(JSON.parse(stdout.split('【AI 间技术交接块】\n')[1]).status,'QA_PASSED');
});

test('approved checkpoint publishes once on explicit upgrade without rerunning work', t => {
  const f = fixture(t,'notes');
  const before = f.check(f.run(),'QA_PASSED',true);
  assert.equal(before.publish,false);
  const result = f.run('--resume','--create-pr');
  const after = f.check(result,'READY_FOR_HUMAN_MERGE',true);
  assert.equal(after.publish,true);
  assert.equal(before.identity,after.identity);
  assert.match(result.stderr,/COMMIT[\s\S]*PUSH[\s\S]*CREATE[\s\S]*CHECKS/);
  assert.equal(f.git('rev-parse','HEAD'),f.git('rev-parse','origin/feature'));
  assert.equal(f.git('rev-list','--count','HEAD'),'2');
  f.check(f.run('--resume','--create-pr'),'READY_FOR_HUMAN_MERGE',true);
  assert.match(f.run('--resume').stderr,/Checkpoint mismatch/);
  for (const role of ['exec','verify','qa','create','checks']) assert.equal(f.calls(role).length,1,role);
});

for (const change of ['spec','base','tracked','untracked','review','main','master']) {
  test('upgrade refuses changed approval inputs: ' + change, t => {
    const f = fixture(t);
    if (change === 'main' || change === 'master') f.git('branch','-m',change);
    const state = f.check(f.run(),'QA_PASSED',true);
    if (change === 'spec') f.put('spec.md',spec.replace('max_rounds: 2','max_rounds: 1'));
    if (change === 'base') {
      const other = f.git('commit-tree','HEAD^{tree}','-m','other base');
      f.git('update-ref','refs/remotes/origin/main',other);
    }
    if (change === 'tracked') f.put('src/main','unreviewed');
    if (change === 'untracked') f.put('src/new 中文 [1]','unreviewed');
    if (change === 'review') {
      state.review.verdict = 'BLOCK';
      state.review.issues = ['unresolved'];
      writeFileSync(f.statePath,JSON.stringify(state));
    }
    const saved = read(f.statePath);
    const result = f.run('--resume','--create-pr');
    assert.equal(result.status,1);
    assert.match(result.stderr,change === 'spec' || change === 'base' ? /Checkpoint mismatch/ :
      change === 'review' ? /Missing PR approval/ : change === 'main' || change === 'master' ?
        /Feature branch required/ : /Worktree changed/);
    assert.equal(read(f.statePath),saved);
    assert.equal(f.git('rev-parse','HEAD'),state.head);
    assert.equal(f.calls('create').length,0);
  });
}

for (const mode of ['block','pending']) {
  test('publication flag remains locked while stopped: ' + mode, t => {
    const f = fixture(t,mode);
    const pending = mode === 'pending';
    f.check(pending ? f.run('--create-pr') : f.run(),pending ? 'CHECKS_PENDING' : 'PAUSE_HUMAN');
    const saved = read(f.statePath);
    const result = pending ? f.run('--resume') : f.run('--resume','--create-pr');
    assert.equal(result.status,1);
    assert.match(result.stderr,/Checkpoint mismatch/);
    assert.equal(read(f.statePath),saved);
  });
}

test('only QA gets tracked changes and approved untracked previews, excluding secrets and state', t => {
  const f = fixture(t,'visible-state');
  f.put('src/.env','private-value');
  f.put('src/.env.local','private-local');
  f.put('src/preview.txt','approved body');
  f.put('src/big.txt','a'.repeat(50000) + 'untracked-tail');
  f.put('src/binary',Buffer.from('\0binary-data'));
  f.check(f.run(),'QA_PASSED',true);
  assert.match(f.git('status','--short','--untracked-files=all'),/\.tmp\/agent-loop/);
  assert.doesNotMatch(f.calls('exec')[0].prompt,/git status --short/);
  const {prompt} = f.calls('qa')[0];
  assert.match(prompt,/git status --short --untracked-files=all[\s\S]* M src\/main/);
  assert.match(prompt,/git diff --stat --no-ext-diff[\s\S]*src\/main\s+\|/);
  assert.match(prompt,/diff --git a\/src\/main b\/src\/main[\s\S]*-old[\s\S]*\+new:0/);
  assert.match(prompt,/src\/preview\.txt\napproved body/);
  assert.match(prompt,/\[truncated: /);
  assert.doesNotMatch(prompt,/private-value|private-local|\.env|\.tmp\/agent-loop|untracked-tail|binary-data/);
});

for (const mode of ['long-line','many-lines']) {
  test('QA summary caps UTF-8 bytes and lines including truncation notice: ' + mode, t => {
    const f = fixture(t,mode);
    f.check(f.run(),'QA_PASSED',true);
    const {prompt} = f.calls('qa')[0];
    const summary = prompt.slice(prompt.indexOf(spec) + spec.length + 1);
    assert.match(summary,/diff --git[\s\S]*\[truncated: /);
    assert.doesNotMatch(summary,/hidden-tail|\ufffd/);
    assert.ok(Buffer.byteLength(summary) <= 24 * 1024);
    assert.ok(summary.split('\n').length <= 600);
  });
}

test('no merge or bulk staging commands in any loop source, terminal notification fallback', () => {
  const dir = join(scripts,'agent-loop');
  const files = [entry, fileURLToPath(import.meta.url), ...readdirSync(dir,{recursive:true})
    .filter(p => p.endsWith('.mjs')).map(p => resolve(dir,p))];
  const normalized = files.map(read).join('\n').replace(/['"\x60,]+/g, ' ').replace(/\s+/g,' ');
  assert.doesNotMatch(normalized, /\bgh\s+pr\s+merge\b|\bgit\s+add\s+(?:-A|--all|\.)/);
  assert.doesNotMatch(normalized, /\bpr\s+merge\b|\badd\s+(?:-A|--all|\.(?:\s|$))/);
  for (const os of ['win32','linux']) {
    const warnings = [];
    notify('pause', os, message => warnings.push(message));
    assert.equal(warnings.length,1);
  }
});
