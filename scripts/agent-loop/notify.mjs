import { spawnSync } from 'node:child_process';

export function notify(message, platform = process.platform, warn = console.error) {
  warn('Agent Loop — ' + message);
  if (platform !== 'darwin') return;
  const result = spawnSync('osascript', [
    '-e','on run argv','-e','display notification (item 1 of argv) with title "Agent Loop"',
    '-e','end run','--',message,
  ], {timeout:4000, stdio:'ignore'});
  if (result.status !== 0) warn('Desktop notification unavailable');
}
