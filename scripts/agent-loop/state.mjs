import { existsSync, lstatSync, mkdirSync, readFileSync, realpathSync, renameSync, unlinkSync, writeFileSync } from 'node:fs';
import { dirname, join, relative, sep, isAbsolute } from 'node:path';
import { hash } from './gate.mjs';

function inside(parent, child) {
  const path = relative(parent,child);
  return path !== '..' && !path.startsWith('..' + sep) && !isAbsolute(path);
}

export function stateDirectory(cwd, dir) {
  if (!inside(cwd,dir)) {
    // e.g. macOS /var/folders resolves under /private/var.
    let parent = dir;
    while (!existsSync(parent) && dirname(parent) !== parent) parent = dirname(parent);
    dir = join(realpathSync(parent),relative(parent,dir));
  }
  if (inside(cwd,dir) && !inside(join(cwd,'.tmp','agent-loop'),dir)) {
    throw new Error('Use .tmp/agent-loop or an external --state-dir');
  }
  for (let path = dir; path !== dirname(path); path = dirname(path)) {
    if (lstatSync(path,{throwIfNoEntry:false})?.isSymbolicLink()) {
      throw new Error('Unsafe state directory: ' + path);
    }
  }
  return dir;
}

export async function withState(ctx, run) {
  const {dir, options, spec, base, cwd, specPath, known} = ctx;
  const file = join(dir, 'state.json');
  const lock = join(dir, 'run.lock');
  mkdirSync(dir,{recursive:true,mode:0o700});
  if (existsSync(lock)) {
    const pid = Number(readFileSync(lock,'utf8'));
    try {
      process.kill(pid,0);
      throw new Error('Agent Loop already running');
    } catch (err) {
      if (err.code !== 'ESRCH') throw err;
      unlinkSync(lock);
    }
  }
  writeFileSync(lock,String(process.pid),{flag:'wx'});
  try {
    const identity = hash(JSON.stringify({cwd,specPath,spec,base,known,protected:ctx.protectedBase}));
    const publish = !!options['create-pr'];
    const state = options.resume ? JSON.parse(readFileSync(file,'utf8')) : {
      identity, publish, status:'RUNNING', phase:'EXEC', round:1, retries:0, lessons:[], feedback:[],
      branch:ctx.initial.branch, head:ctx.initial.head,
    };
    if (!options.resume && existsSync(file)) throw new Error('Checkpoint exists. Use --resume');
    const upgrade = state.status === 'QA_PASSED' && state.publish === false && publish;
    if (state.identity !== identity || (state.publish !== publish && !upgrade)) {
      throw new Error('Checkpoint mismatch: verify spec, baseline and --create-pr');
    }
    if (!Number.isInteger(state.round) || state.round < 1 || state.round > spec.max_rounds ||
        !Number.isInteger(state.retries) || state.retries < 0 || state.retries > spec.max_gate_retries) {
      throw new Error('Invalid checkpoint counters');
    }
    function save() {
      const temp = file + '.' + process.pid;
      writeFileSync(temp, JSON.stringify(state,null,2) + '\n',{mode:0o600,flag:'wx',flush:true});
      renameSync(temp,file);
    }
    return await run(state, save);
  } finally {
    unlinkSync(lock);
  }
}
