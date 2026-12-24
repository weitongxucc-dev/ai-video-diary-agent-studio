#!/usr/bin/env node
/*
 * Materialise the Node runtime and pinned Pi SDK that the packaged desktop
 * ships under Contents/Resources. Both trees must be symlink-free so they can
 * enter the candidate build identity and be copied by electron-builder.
 *
 * The Node distribution is resolved from the host platform. Unsupported
 * platforms fail explicitly: this round packages macOS only and does not
 * pretend to cross-compile for Windows, which has its own milestone.
 */
'use strict';

const fs = require('fs');
const os = require('os');
const path = require('path');
const { execFileSync } = require('child_process');

const REPO_ROOT = path.resolve(__dirname, '..', '..', '..');
const DIST_ROOT = path.join(REPO_ROOT, 'apps', 'desktop', 'dist');

// Must stay in sync with apps/api/app/assistant/runtime_checks.py PI_SDK_VERSION.
const PI_VERSION = '1.10.0';
// Must satisfy the Pi release engines.node requirement (>=22.19.0).
const NODE_VERSION = '22.24.0';
const PI_CODING_AGENT = '@earendil-works/pi-coding-agent';

function runtimeArch() {
  if (process.arch === 'arm64') return 'arm64';
  if (process.arch === 'x64') return 'x64';
  throw new Error(`Unsupported desktop runtime architecture: ${process.arch}`);
}

function runtimePlatform() {
  if (process.platform === 'darwin') return 'darwin';
  throw new Error(
    `Bundled desktop runtime is not implemented for platform "${process.platform}"; ` +
    'this round packages macOS only and does not cross-compile for Windows.',
  );
}

function run(command, args, options = {}) {
  console.log(`[bundle-runtime] ${command} ${args.join(' ')}`);
  return execFileSync(command, args, { stdio: 'inherit', ...options });
}

function assertNoSymlinks(root) {
  const pending = [root];
  while (pending.length) {
    const current = pending.pop();
    const stat = fs.lstatSync(current);
    if (stat.isSymbolicLink()) {
      throw new Error(`Bundled runtime must not contain a symlink: ${current}`);
    }
    if (stat.isDirectory()) {
      for (const name of fs.readdirSync(current)) pending.push(path.join(current, name));
    }
  }
}

function bundleNode({ force }) {
  const destination = path.join(DIST_ROOT, 'node');
  const stamp = path.join(destination, '.bundle-version');
  if (!force && fs.existsSync(stamp) && fs.readFileSync(stamp, 'utf8').trim() === NODE_VERSION) {
    console.log(`[bundle-runtime] Node ${NODE_VERSION} already bundled`);
    return;
  }
  fs.rmSync(destination, { recursive: true, force: true });
  fs.mkdirSync(destination, { recursive: true });

  const tarball = `node-v${NODE_VERSION}-${runtimePlatform()}-${runtimeArch()}.tar.gz`;
  const url = `https://nodejs.org/dist/v${NODE_VERSION}/${tarball}`;
  const archivePath = path.join(DIST_ROOT, tarball);
  console.log(`[bundle-runtime] Fetching ${url}`);
  run('curl', ['-fsSL', '--retry', '3', url, '-o', archivePath]);
  try {
    run('tar', ['-xzf', archivePath, '-C', destination, '--strip-components=1']);
  } finally {
    fs.rmSync(archivePath, { force: true });
  }
  // The official tarball ships npm/npx/corepack as bin symlinks. The packaged
  // app only needs the node binary (Pi runs its own bundled CLI), so drop the
  // npm tooling rather than shipping symlinks into the signed Resources tree.
  for (const name of ['npm', 'npx', 'corepack']) {
    const entry = path.join(destination, 'bin', name);
    if (fs.lstatSync(entry, { throwIfNoEntry: false })?.isSymbolicLink()) fs.unlinkSync(entry);
  }
  assertNoSymlinks(destination);

  const nodeBin = path.join(destination, 'bin', 'node');
  if (!fs.existsSync(nodeBin)) throw new Error(`Bundled node binary missing: ${nodeBin}`);
  const version = execFileSync(nodeBin, ['--version'], { encoding: 'utf8' }).trim();
  if (version !== `v${NODE_VERSION}`) throw new Error(`Bundled node version mismatch: expected v${NODE_VERSION}, got ${version}`);
  fs.writeFileSync(stamp, `${NODE_VERSION}\n`);
  console.log(`[bundle-runtime] Bundled node ${version} at ${destination}`);
}

// Keep the managed-install layout that runtime_checks.sdk_module() resolves:
// <root>/bin/pi + <root>/install/current-version +
// <root>/install/releases/<version>/node_modules/@earendil-works/pi-coding-agent/dist/index.js
// The launcher executes the bundled node directly (never the PATH-resolved
// global node) and fails closed when the bundled runtime is missing.
const PI_LAUNCHER = `#!/bin/sh
case "$0" in
  */*) pi_launcher="$0" ;;
  *) pi_launcher=$(command -v "$0") || exit 127 ;;
esac
while [ -L "$pi_launcher" ]; do
  pi_link=$(readlink "$pi_launcher") || exit 1
  case "$pi_link" in
    /*) pi_launcher="$pi_link" ;;
    *) pi_launcher=\${pi_launcher%/*}/$pi_link ;;
  esac
done
pi_bin_dir=\${pi_launcher%/*}
pi_agent_dir=\${pi_bin_dir%/*}
pi_current_file=$pi_agent_dir/install/current-version
if ! IFS= read -r pi_current_version < "$pi_current_file"; then
  printf 'Could not read managed Pi version from %s.\\n' "$pi_current_file" >&2
  exit 1
fi
case "$pi_current_version" in
  ""|.|..|*[!0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz._+-]*)
    printf 'Managed Pi version file is invalid: %s\\n' "$pi_current_file" >&2
    exit 1
    ;;
esac
pi_release_dir=$pi_agent_dir/install/releases/$pi_current_version
pi_cli=$pi_release_dir/node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js
pi_node=\${pi_agent_dir}/../node/bin/node
if [ ! -x "$pi_node" ]; then
  printf 'Bundled Node runtime is missing or not executable: %s\\n' "$pi_node" >&2
  exit 1
fi
if [ ! -f "$pi_cli" ]; then
  printf 'Bundled Pi CLI is missing: %s\\n' "$pi_cli" >&2
  exit 1
fi
PI_MANAGED_INSTALL_ROOT=$pi_agent_dir/install
export PI_MANAGED_INSTALL_ROOT
exec "$pi_node" "$pi_cli" "$@"
`;

function bundlePi({ force }) {
  const piRoot = path.join(DIST_ROOT, 'pi');
  const releaseDir = path.join(piRoot, 'install', 'releases', PI_VERSION);
  const sdkIndex = path.join(releaseDir, 'node_modules', PI_CODING_AGENT, 'dist', 'index.js');
  const currentVersion = path.join(piRoot, 'install', 'current-version');
  const launcher = path.join(piRoot, 'bin', 'pi');
  if (!force && fs.existsSync(sdkIndex) && fs.existsSync(currentVersion) && fs.existsSync(launcher)) {
    console.log(`[bundle-runtime] Pi ${PI_VERSION} already bundled`);
    return;
  }

  fs.rmSync(piRoot, { recursive: true, force: true });
  fs.mkdirSync(releaseDir, { recursive: true });
  fs.mkdirSync(path.join(piRoot, 'bin'), { recursive: true });

  const installRoot = {
    name: '@earendil-works/pi-coding-agent-install',
    version: PI_VERSION,
    private: true,
    description: 'Lockfile root for the packaged desktop Pi SDK.',
    dependencies: { [PI_CODING_AGENT]: PI_VERSION },
    overrides: { protobufjs: '7.6.6' },
    engines: { node: '>=22.19.0' },
  };
  fs.writeFileSync(path.join(releaseDir, 'package.json'), `${JSON.stringify(installRoot, null, 2)}\n`);
  run('npm', ['install', '--no-audit', '--no-fund', '--loglevel=error'], { cwd: releaseDir });
  if (!fs.existsSync(sdkIndex)) throw new Error(`Pi SDK module missing after install: ${sdkIndex}`);

  // npm materialises package bin entries as symlinks under node_modules/.bin.
  // The packaged tree cannot ship symlinks (the candidate identity rejects
  // them) and the launcher executes the CLI entrypoint directly, so .bin is
  // not needed at runtime.
  const binDir = path.join(releaseDir, 'node_modules', '.bin');
  fs.rmSync(binDir, { recursive: true, force: true });

  assertNoSymlinks(piRoot);
  fs.writeFileSync(currentVersion, `${PI_VERSION}\n`);
  fs.writeFileSync(launcher, PI_LAUNCHER, { mode: 0o755 });

  // Prove the bundled resources agree with the pinned versions before packaging.
  const nodeBin = path.join(DIST_ROOT, 'node', 'bin');
  const isolatedHome = fs.mkdtempSync(path.join(os.tmpdir(), 'yaohe-pi-check-'));
  try {
    const version = execFileSync(launcher, ['--version'], {
      encoding: 'utf8',
      env: {
        ...process.env,
        PATH: `${nodeBin}${path.delimiter}${process.env.PATH || ''}`,
        HOME: isolatedHome,
        PI_CODING_AGENT_DIR: isolatedHome,
        PI_OFFLINE: '1',
      },
      cwd: isolatedHome,
    }).trim();
    if (version !== PI_VERSION) throw new Error(`Bundled Pi version mismatch: expected ${PI_VERSION}, got ${version}`);
  } finally {
    fs.rmSync(isolatedHome, { recursive: true, force: true });
  }
  console.log(`[bundle-runtime] Bundled Pi ${PI_VERSION} at ${piRoot}`);
}

function main() {
  const force = process.argv.includes('--force');
  fs.mkdirSync(DIST_ROOT, { recursive: true });
  bundleNode({ force });
  bundlePi({ force });
  console.log('[bundle-runtime] OK');
}

main();
