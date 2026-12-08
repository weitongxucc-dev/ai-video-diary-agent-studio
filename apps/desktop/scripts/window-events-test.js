const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { createDesktopWindow } = require('../runtime/desktop-window');

const ipcMain = new EventEmitter();
const handlers = new Map();
ipcMain.handle = (channel, handler) => { assert(!handlers.has(channel)); handlers.set(channel, handler); };
ipcMain.removeHandler = (channel) => handlers.delete(channel);
const sent = [];
const external = [];
const windows = [];
let currentWindow;
class BrowserWindow extends EventEmitter {
  constructor(options) {
    super();
    this.options = options;
    this.webContents = new EventEmitter();
    this.webContents.mainFrame = {};
    this.webContents.send = (...args) => sent.push(args);
    this.webContents.setWindowOpenHandler = handler => { this.openExternal = handler; };
    windows.push(this);
  }
  loadURL(url) {
    if (this.options.show) assert.equal(currentWindow, this, 'the application owns the window before navigation starts');
    this.url = url;
    this.webContents.mainFrame.url = url;
  }
  isDestroyed() { return !!this.destroyed; }
  isVisible() { return !!this.visible; }
  isMinimized() { return false; }
  isFocused() { return !!this.focused; }
  show() { this.visible = true; this.focus(); }
  focus() { this.focused = true; }
  close() { this.emit('close'); this.destroyed = true; this.emit('closed'); }
}
const options = {
  app: { dock: { setIcon: icon => { assert.ok(require('node:fs').existsSync(icon)); } } },
  BrowserWindow, ipcMain, nativeTheme: { shouldUseDarkColors: false }, preloadPath: '/fixture/preload.js', webOrigin: 'http://localhost:32101', isDev: false,
  shell: { openExternal: url => external.push(url) },
  onCreated: window => { currentWindow = window; },
  onClosed: window => { if (currentWindow === window) currentWindow = null; },
};
const first = createDesktopWindow(options);
assert.equal(first.options.backgroundColor, '#efeff1');
assert.equal(first.options.webPreferences.contextIsolation, true);
assert.equal(first.options.webPreferences.nodeIntegration, false);
assert.ok(require('node:fs').existsSync(first.options.icon), 'the native window uses a shipped brand icon');
assert.equal(first.url, options.webOrigin);
let prevented = 0;
const escape = () => first.webContents.emit('before-input-event', { preventDefault: () => { prevented += 1; } }, { type: 'keyDown', key: 'Escape' });
ipcMain.emit('set-card-media-escape', { sender: {} }, 'foreign-card');
escape();
assert.equal(prevented, 0, 'a foreign renderer cannot arm Escape');
ipcMain.emit('set-card-media-escape', { sender: first.webContents }, 'current-card');
escape();
assert.equal(prevented, 1);
assert.deepEqual(sent, [['card-media-escape', 'current-card']]);
first.webContents.emit('enter-html-full-screen');
escape();
assert.equal(prevented, 1, 'native fullscreen keeps its normal Escape');
ipcMain.emit('set-card-media-escape', { sender: first.webContents }, 'current-card');
ipcMain.emit('set-card-media-escape', { sender: first.webContents }, null);
escape();
assert.equal(prevented, 1, 'focus/reload disarms the card');
assert.deepEqual(first.openExternal({ url: 'https://fixture.invalid' }), { action: 'deny' });
assert.deepEqual(external, ['https://fixture.invalid']);
first.emit('closed');
assert.equal(currentWindow, null);
assert.equal(ipcMain.listenerCount('set-card-media-escape'), 0);
options.nativeTheme.shouldUseDarkColors = true;
const second = createDesktopWindow(options);
assert.equal(second.options.backgroundColor, '#202024');
ipcMain.emit('set-card-media-escape', { sender: first.webContents }, 'stale-card');
second.webContents.emit('before-input-event', { preventDefault: () => { prevented += 1; } }, { type: 'keyDown', key: 'Escape' });
assert.equal(prevented, 1, 'a closed window cannot arm its replacement');
second.emit('closed');
assert.equal(ipcMain.listenerCount('set-card-media-escape'), 0);
async function verifyResourceWindows() {
  const owner = createDesktopWindow(options);
  const open = handlers.get('open-resource-management');
  const event = { sender: owner.webContents, senderFrame: owner.webContents.mainFrame };
  assert.equal(await open(event, 'https://fixture.invalid/library?mode=manage'), false);
  assert.equal(await open(event, '/tasks/work'), false);
  assert.equal(await open({ ...event, senderFrame: { url: options.webOrigin } }, '/library?mode=manage'), false);
  assert.equal(await open({ ...event, senderFrame: null }, '/library?mode=manage'), false);
  assert.equal(await open(event, '/library?mode=manage'), true);
  const child = windows.at(-1);
  assert.notEqual(child, owner);
  assert.equal(owner.url, options.webOrigin);
  assert.equal(child.url, options.webOrigin + '/library?mode=manage');
  assert.equal(child.options.webPreferences.preload, options.preloadPath);
  const count = windows.length;
  await open(event, '/library?mode=manage');
  assert.equal(windows.length, count, 'reopening the same route focuses the existing native window');
  const childEvent = { sender: child.webContents, senderFrame: child.webContents.mainFrame };
  assert.equal(await open(childEvent, '/knowledge?mode=manage'), false);
  let navigated = true;
  child.webContents.emit('will-redirect', { url: 'https://fixture.invalid', preventDefault: () => { navigated = false; } });
  assert.equal(navigated, false);
  child.close();
  assert(owner.isFocused(), 'closing a focused management window returns focus to the workspace');
  await open(event, '/knowledge?mode=manage');
  const other = windows.at(-1);
  owner.close();
  assert(other.isDestroyed(), 'closing the owner closes its management windows');
  assert.equal(handlers.size, 0);
  assert.equal(ipcMain.listenerCount('set-card-media-escape'), 0);
}

verifyResourceWindows().then(() => {
  console.log('desktop window events: PASS (management routes, lifecycle, focus, and media Escape boundaries)');
}).catch(error => { console.error(error); process.exitCode = 1; });
