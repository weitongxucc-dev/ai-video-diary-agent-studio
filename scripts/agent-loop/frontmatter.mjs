import { posix } from 'node:path';

const lists = new Set(['allowed_files', 'forbidden_files', 'verify_commands']);
const limits = new Set(['max_rounds', 'max_gate_retries']);
const keys = new Set([...lists, ...limits, 'spec_id', 'baseline_ref', 'executor_engine',
  'qa_engine', 'baseline_known_failures_file']);

function requireValue(valid, field) {
  if (!valid) throw new Error('Invalid Agent Loop header: ' + field);
}

// Only flat mappings and two-space-indented block sequences. No YAML coercions.
function scalar(value) {
  if (value.startsWith('"')) value = JSON.parse(value);
  else if (value.startsWith("'")) {
    requireValue(/^'(?:[^']|'')*'$/.test(value), value);
    value = value.slice(1,-1).replaceAll("''", "'");
  } else {
    const indicator = /^[!&#*|>@%{[\]}?,\x60]|^[-:](?:\s|$)|:(?:\s|$)|\s#/;
    const nonString = /^(?:null|true|false|~|[-+]?\d+(?:\.\d+)?)$/i;
    requireValue(!indicator.test(value) && !nonString.test(value), value);
  }
  requireValue(typeof value === 'string' && value && value === value.trim() && !/\p{Cc}/u.test(value), value);
  return value;
}

function repoPath(value, fileOnly = false) {
  const path = value.replaceAll('\\', '/');
  const parts = path.split('/');
  if (!fileOnly && path.endsWith('/')) parts.pop();
  requireValue(parts.length && !/[:*?"<>|]/.test(path) && parts.every(part =>
    part && !/[. ]$/.test(part) && part.toLowerCase() !== '.git'), value);
  requireValue(posix.normalize(path) === path, value);
  return path;
}

// No shell, interpolation, pipelines or redirection. Quotes group a whole argument.
export function commandArgs(command) {
  const tokens = command.match(/"[^"]*"|'[^']*'|[^\s"';&|<>$()\x60]+/g);
  requireValue(tokens && tokens.join(' ') === command.replace(/ +/g, ' '), command);
  const argv = tokens.map(t => /^['"]/.test(t) ? t.slice(1,-1) : t);
  const program = posix.basename(argv[0].replaceAll('\\','/')).replace(/\.(?:cmd|exe)$/i,'');
  requireValue(program && !program.startsWith('-') &&
    !/^(?:gh|codex|claude|bash|sh|zsh|cmd|powershell|pwsh)$/i.test(program), command);
  if (/^git$/i.test(program)) requireValue(['diff','status','ls-files'].includes(argv[1]), command);
  return argv;
}

export function parseSpec(source) {
  const lines = source.replaceAll('\r\n','\n').split('\n');
  const end = lines.indexOf('---', 1);
  requireValue(lines[0] === '---' && end > 1, '---');
  const data = Object.create(null);
  let list;
  for (const line of lines.slice(1,end)) {
    if (!line || line.startsWith('#')) continue;
    if (list && line.startsWith('  - ')) {
      data[list].push(scalar(line.slice(4)));
      continue;
    }
    const match = /^([a-z_]+):(?: (.+))?$/.exec(line);
    requireValue(match && keys.has(match[1]) && !(match[1] in data), line);
    const [, key, raw] = match;
    list = null;
    if (lists.has(key)) {
      requireValue(raw === undefined || raw === '[]', key);
      if (raw === undefined) list = key;
      data[key] = [];
    } else if (limits.has(key)) {
      requireValue(/^[12]$/.test(raw), key);
      data[key] = Number(raw);
    } else {
      requireValue(raw, key);
      data[key] = scalar(raw);
    }
  }
  const spec = { baseline_ref:'origin/main', executor_engine:'codex', qa_engine:'claude',
    max_gate_retries:2, forbidden_files:[], ...data };
  requireValue(spec.spec_id && /^[a-z0-9][a-z0-9_-]{0,99}$/i.test(spec.spec_id), 'spec_id');
  requireValue(/^[a-z0-9][a-z0-9_.\/-]*$/i.test(spec.baseline_ref) &&
    !spec.baseline_ref.includes('..'), 'baseline_ref');
  requireValue([spec.executor_engine, spec.qa_engine].sort().join(',') === 'claude,codex', 'engines');
  requireValue(spec.max_rounds, 'max_rounds');
  for (const field of ['allowed_files','verify_commands']) requireValue(spec[field]?.length, field);
  for (const field of ['allowed_files','forbidden_files']) {
    spec[field] = spec[field].map(p => repoPath(p));
  }
  if (spec.baseline_known_failures_file) {
    spec.baseline_known_failures_file = repoPath(spec.baseline_known_failures_file, true);
  }
  spec.verify_commands.forEach(commandArgs);
  return spec;
}
