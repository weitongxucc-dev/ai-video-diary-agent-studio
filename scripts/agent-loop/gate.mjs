import { createHash } from 'node:crypto';
import { execFileSync, spawnSync } from 'node:child_process';
import { lstatSync, readFileSync, readlinkSync } from 'node:fs';
import { join } from 'node:path';
import { stripVTControlCharacters } from 'node:util';
import { commandArgs } from './frontmatter.mjs';

export const hash = value => createHash('sha256').update(value).digest('hex');
export const maxBuffer = 64 * 1024 * 1024;

function gitOutput(cwd, args, limit) {
  return execFileSync('git', args, { cwd, maxBuffer:limit, encoding:'utf8', stdio:['ignore','pipe','pipe'],
    env:{ ...process.env, GIT_OPTIONAL_LOCKS:'0', GIT_LITERAL_PATHSPECS:args[0] === 'add' ? '1' : '0' } });
}

export function git(cwd, ...args) {
  return gitOutput(cwd,args,maxBuffer);
}

// Only display previews may use partial stdout. Fingerprints and writes always use git().
export function gitPreview(cwd, bytes, ...args) {
  const limit = 2 * bytes + 1; // Even after CRLF normalization the excerpt will show a notice.
  try {
    return gitOutput(cwd,args,limit);
  } catch (error) {
    if (error.code !== 'ENOBUFS' || Buffer.byteLength(error.stdout ?? '') < limit) throw error;
    return error.stdout;
  }
}

export function knownFailures(cwd, spec) {
  if (!spec.baseline_known_failures_file) return [];
  const json = JSON.parse(readFileSync(join(cwd,spec.baseline_known_failures_file),'utf8'));
  const ids = Array.isArray(json) ? json : json?.failed_ids;
  if (!Array.isArray(ids) || ids.some(id => typeof id !== 'string' || !id.trim())) {
    throw new Error('Invalid baseline failure IDs');
  }
  return ids;
}

function matches(path, pattern) {
  return pattern.endsWith('/') ? path.startsWith(pattern) : path === pattern;
}

function forbidden(path, spec) {
  return path.split('/').some(name => /^(?:AGENTS\.md|GEMINI\.md|\.env(?:\..*)?)$/i.test(name)
    && name !== '.env.example') ||
    spec.forbidden_files.some(p => matches(path.toLowerCase(), p.toLowerCase()));
}

function paths(output) {
  if (output.includes('\ufffd')) throw new Error('Unrepresentable Git path');
  return output.split('\0').filter(Boolean);
}

// Local secrets are often ignored. Compare them to their pre-run fingerprints
// without adding their contents to reports, prompts or the Git index.
export function protectedFiles(cwd) {
  const ignored = paths(git(cwd,'ls-files','--others','--ignored','--exclude-standard','-z','--',
    ':(icase,glob)**/.env*', ':(icase,glob)**/AGENTS.md', ':(icase,glob)**/GEMINI.md',
    ':(exclude,glob)**/node_modules/**', ':(exclude,glob)**/.venv/**', ':(exclude).tmp/agent-loop/'));
  const result = {};
  for (const path of ignored.filter(name => forbidden(name,{forbidden_files:[]}))) {
    const full = join(cwd,path);
    const stat = lstatSync(full);
    result[path] = stat.isFile() ? hash(readFileSync(full)) : stat.isSymbolicLink() ? hash(readlinkSync(full)) : 'other';
  }
  return result;
}

function statusPaths(records, errors, untracked) {
  const files = [];
  for (let i = 0; i < records.length; i++) {
    const code = records[i].slice(0,2);
    const path = records[i].slice(3);
    if (code === '??') untracked.add(path);
    if (/U|AA|DD/.test(code)) errors.push({ path, reason:'unmerged' });
    files.push(path);
    // In -z porcelain, destination comes first and source is a separate NUL record.
    if (/[RC]/.test(code)) files.push(records[++i]);
  }
  return files;
}

export function snapshot({cwd, spec, base, protectedBase}, previewUntracked) {
  const errors = [];
  const protectedNow = protectedFiles(cwd);
  if (protectedBase) {
    for (const path of new Set([...Object.keys(protectedBase),...Object.keys(protectedNow)])) {
      if (protectedNow[path] !== protectedBase[path]) errors.push({path, reason:'protected local file changed'});
    }
  }
  const status = paths(git(cwd,'status','--porcelain=v1','-uall','-z','--ignore-submodules=none'))
    .filter(line => !line.startsWith('?? .tmp/agent-loop/'));
  const untracked = new Set();
  const dirty = [...new Set(statusPaths(status,errors,untracked))].sort();
  const changed = paths(git(cwd,'diff','--name-only','--no-renames','-z',base,'--'));
  const files = [...new Set([...dirty, ...changed])].sort();
  const head = git(cwd,'rev-parse','HEAD').trim();
  const branch = git(cwd,'branch','--show-current').trim();
  const digest = createHash('sha256').update(JSON.stringify([head,branch,status,files,protectedNow]));
  const contents = createHash('sha256');
  for (const args of [[], ['--cached']]) {
    digest.update(git(cwd,'diff','--binary','--no-ext-diff','--no-textconv',...args,'--'));
  }
  for (const path of files) {
    let reason;
    if (!path || /[\\\p{Cc}]/u.test(path) || path.endsWith('/') || path.startsWith('.tmp/agent-loop/')) {
      reason = 'unsafe path';
    } else if (forbidden(path,spec)) reason = 'forbidden';
    else if (!spec.allowed_files.some(p => matches(path,p))) reason = 'outside allowed_files';
    const full = join(cwd,path);
    const stat = lstatSync(full,{throwIfNoEntry:false});
    if (stat && !stat.isFile()) reason = 'not a regular file';
    if (reason) errors.push({path,reason});
    // Git diff excludes untracked contents, and status alone misses same-name rewrites.
    contents.update(JSON.stringify([path,stat?.mode,stat?.isSymbolicLink() ? readlinkSync(full) : null]));
    if (stat?.isFile() && !reason) {
      const data = readFileSync(full);
      contents.update(hash(data));
      if (untracked.has(path)) previewUntracked?.(path,data);
    }
  }
  const contentHash = contents.digest('hex');
  return { head, branch, dirty, files, errors, protectedNow, contentHash,
    fingerprint:digest.update(contentHash).digest('hex') };
}

export function requireSame(ctx, state, previewUntracked) {
  const current = snapshot(ctx,previewUntracked);
  if (current.errors.length || current.fingerprint !== state.approved) {
    throw new Error('Worktree changed after verification: ' + JSON.stringify(current.errors));
  }
  return current;
}

function parseFailures(output) {
  const ids = new Set();
  const unresolved = new Set();
  // Node spec repeats each failure in its final detail section.
  const seen = { FAILED:new Set(), ERROR:new Set(), node:new Set() };
  const totals = { FAILED:0, ERROR:0, node:0 };
  let tapDiagnostic = false;
  for (const raw of stripVTControlCharacters(output).split(/\r?\n/)) {
    const line = raw.trim();
    if (line === '---') tapDiagnostic = true;
    if (line === '...') tapDiagnostic = false;
    if (tapDiagnostic && /^\s+/.test(raw)) continue;
    if (line === '✖ failing tests:' || /^✖\s+\d+\s+problems?\s+\(/.test(line)) continue;

    // Only top-level pytest markers are structural. Collection errors have no test ID.
    if (/^(?:FAILED|ERROR)(?:$|\s*:|\s+collecting\b|\s*$)/.test(raw) || /^INTERNALERROR\b/.test(raw)) {
      unresolved.add(line);
      continue;
    }
    const pytest = /^(FAILED|ERROR)\s+(\S+)(?:\s+-\s+.*)?$/.exec(raw);
    const tap = tapDiagnostic ? null : /^not ok\s+\d+\s+-\s+(.+)$/.exec(line);
    const node = /^✖\s+(.+?)(?:\s+\([\d.]+(?:ms|s)\))?$/.exec(line);
    const id = pytest?.[2] ?? tap?.[1] ?? node?.[1];
    if (id) {
      ids.add(id);
      seen[pytest?.[1] ?? 'node'].add(id);
    } else if ((!tapDiagnostic && /^not ok\b/.test(line)) || /^✖\s*$/.test(line)) {
      unresolved.add(line);
    } else if (/^=*\s*\d+\s+(?:failed|passed|errors?|skipped|deselected|warnings?)\b/.test(line)) {
      for (const [, n, label] of line.matchAll(/\b(\d+)\s+(failed|errors?)\b/g)) {
        const key = label === 'failed' ? 'FAILED' : 'ERROR';
        totals[key] = Math.max(totals[key], Number(n));
      }
    } else {
      const nodeTotal = /^(?:#|ℹ)\s+fail\s+(\d+)$/.exec(line);
      if (nodeTotal) totals.node = Math.max(totals.node, Number(nodeTotal[1]));
    }
  }
  for (const key of Object.keys(totals)) {
    if (seen[key].size < totals[key]) unresolved.add(key + ': parsed ' + seen[key].size + '/' + totals[key]);
  }
  return {ids:[...ids], unresolved:[...unresolved]};
}

export function failureIds(output) {
  return parseFailures(output).ids;
}

export function verify(ctx) {
  const reports = [];
  const commands = ctx.spec.verify_commands;
  for (const [index,command] of commands.entries()) {
    const [program,...args] = commandArgs(command);
    const label = `GATE ${index + 1}/${commands.length} ${command}`;
    process.stderr.write(label + '\n');
    const start = performance.now();
    const result = spawnSync(program,args,{cwd:ctx.cwd,encoding:'utf8',maxBuffer});
    const report = {command, exit:result.status, ids:[], added:[], unresolved:[], failed:false};
    if (result.error || result.signal || result.status !== 0) {
      const output = result.stdout + '\n' + result.stderr;
      const {ids, unresolved} = parseFailures(output);
      const added = ids.filter(id => !ctx.known.includes(id));
      const failed = !!result.error || !!result.signal || added.length > 0 || !ids.length || unresolved.length > 0;
      Object.assign(report,{ids, added, unresolved, failed});
      if (failed) report.detail = result.error?.message || result.signal || output.slice(-2000);
    }
    const outcome = report.failed ? 'FAIL' : report.exit === 0 ? 'PASS' : 'KNOWN';
    process.stderr.write(`${label} ${outcome} ${Math.round(performance.now() - start)}ms\n`);
    reports.push(report);
    if (report.failed) break;
  }
  return reports;
}
