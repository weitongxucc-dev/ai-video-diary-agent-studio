#!/usr/bin/env node
/*
 * Regression for the packaged runtime pin. A packaged build sets
 * AI_VIDEO_DIARY_PI_NODE_EXECUTABLE to the bundled node; when that binary is
 * missing the API must report pi_node=missing instead of resolving a global
 * node from PATH. Drives the real apps/api runtime_checks through the venv.
 */
'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const REPO_ROOT = path.resolve(__dirname, '..', '..', '..');
const API_DIR = path.join(REPO_ROOT, 'apps', 'api');
const VENV_PYTHON = path.join(API_DIR, '.venv', 'bin', 'python');

const SCRIPT = `
import json, os
from pathlib import Path
from app.assistant.runtime_checks import runtime_checks, _pi_executable, _node_executable, _runtime_node_pinned
from app.assistant.runtime_paths import extension_path
from app.assistant.pi_model_catalog import model_catalog
from app.assistant.context_capacity import _command
from app.assistant.preflight import read_task_before_pi
from app.assistant.failures import AssistantUnavailable

extension = extension_path().absolute()
checks = runtime_checks(extension, _pi_executable)

catalog_len = -1
try:
    catalog_len = len(model_catalog())
except Exception:
    catalog_len = -1

command_node = None
command_unavailable = False
try:
    command_node = _command()[3][0]
except AssistantUnavailable:
    command_unavailable = True

preflight_node = None
preflight_blocked = False
def record_run_process(cmd, **kwargs):
    global preflight_node
    preflight_node = cmd[0]
    raise RuntimeError("recorded")
try:
    read_task_before_pi(extension, {"PATH": os.environ.get("PATH", "")}, Path.cwd(), run_process=record_run_process)
except AssistantUnavailable:
    preflight_blocked = True
except RuntimeError:
    pass

print(json.dumps({
  "pinned": _runtime_node_pinned(),
  "node": _node_executable(_pi_executable(), os.environ.get("PATH", "")),
  "catalog_len": catalog_len,
  "command_node": command_node,
  "command_unavailable": command_unavailable,
  "preflight_node": preflight_node,
  "preflight_blocked": preflight_blocked,
  "checks": [{"id": c["id"], "status": c["status"], "version": c.get("version"),
              "reason": c.get("reason"), "repair_action": c.get("repair_action"),
              "fix_command": c.get("fix_command")} for c in checks],
}, ensure_ascii=False))
`;

function runChecks(env) {
  const result = spawnSync(VENV_PYTHON, ['-c', SCRIPT], {
    cwd: API_DIR, env: { ...process.env, ...env }, encoding: 'utf8', timeout: 30_000,
  });
  assert.equal(result.status, 0, `runtime_checks failed:\n${result.stderr}`);
  const line = result.stdout.trim().split('\n').pop();
  return JSON.parse(line);
}

function assertPackagedCopyPlain(checks) {
  const forbidden = ['npm', 'node --version', 'pi --version', 'AI_VIDEO_DIARY', 'SDK',
                     'agent_runtime', 'HTTP', 'Node.js', '模块'];
  for (const check of checks) {
    for (const field of ['reason', 'repair_action', 'fix_command']) {
      const value = check[field];
      if (typeof value !== 'string') continue;
      for (const token of forbidden) {
        assert.ok(!value.includes(token),
          `${check.id}.${field} leaks engineering language "${token}": ${value}`);
      }
    }
  }
}

function main() {
  let venvReady = false;
  try { fs.accessSync(VENV_PYTHON, fs.constants.X_OK); venvReady = true; } catch (_) {}
  if (!venvReady) {
    console.log('runtime node pin regression: SKIP (apps/api/.venv/bin/python unavailable)');
    return;
  }

  const extension = path.join(API_DIR, 'agent_tools', 'diary_tools.ts');
  const missingNode = path.join(REPO_ROOT, 'apps', 'desktop', 'dist', 'node', 'bin', 'node-missing');
  const base = { AI_VIDEO_DIARY_PI_EXTENSION: extension };

  // A missing bundled node must fail closed even when a real node is on PATH.
  const broken = runChecks({
    ...base,
    AI_VIDEO_DIARY_PI_NODE_EXECUTABLE: missingNode,
    AI_VIDEO_DIARY_PI_EXECUTABLE: path.join(REPO_ROOT, 'apps', 'desktop', 'dist', 'pi', 'bin', 'pi'),
  });
  assert.equal(broken.pinned, true, 'the packaged node pin must be recognised');
  assert.equal(broken.node, null, 'a missing bundled node must never resolve to a global node');
  assert.equal(broken.checks.find((check) => check.id === 'pi_node').status, 'missing',
    'pi_node must report missing when the bundled node is missing');
  assert.equal(broken.catalog_len, 0,
    'model_catalog must not execute a global node when the bundled node is missing');
  assert.equal(broken.command_unavailable, true,
    'context_capacity must fail closed when the bundled node is missing');
  assert.equal(broken.command_node, null,
    'context_capacity must not resolve a global node');
  assert.equal(broken.preflight_blocked, true,
    'preflight must fail closed before running the host when the bundled node is missing');
  assert.equal(broken.preflight_node, null,
    'preflight must not resolve a global node');
  assertPackagedCopyPlain(broken.checks);

  // A usable pinned node must be honoured end to end.
  const pinned = runChecks({
    ...base,
    AI_VIDEO_DIARY_PI_NODE_EXECUTABLE: process.execPath,
    AI_VIDEO_DIARY_PI_EXECUTABLE: path.join(REPO_ROOT, 'apps', 'desktop', 'dist', 'pi', 'bin', 'pi'),
  });
  assert.equal(pinned.node, process.execPath, 'the pinned node must be used when executable');
  assert.equal(pinned.checks.find((check) => check.id === 'pi_node').status, 'ready',
    'a pinned node must pass the version check');
  assert.equal(pinned.catalog_len > 0, true,
    'model_catalog must resolve with the pinned node');
  assert.equal(pinned.command_unavailable, false,
    'context_capacity must resolve the pinned node');
  assert.equal(pinned.command_node, process.execPath,
    'context_capacity must use the pinned node');
  assert.equal(pinned.preflight_blocked, false,
    'preflight must resolve the pinned node');
  assert.equal(pinned.preflight_node, process.execPath,
    'preflight must use the pinned node');
  assertPackagedCopyPlain(pinned.checks);

  console.log('runtime node pin regression: PASS (missing bundled node fails closed across runtime_checks/model_catalog/context_capacity/preflight; pinned node honoured; packaged copy plain)');
}

main();
