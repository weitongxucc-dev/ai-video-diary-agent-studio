const managementRoutes = new Set([
  '/?mode=manage',
  '/library?mode=manage',
  '/knowledge?mode=manage',
  '/profiles?mode=manage',
  '/templates?mode=manage',
  '/history?mode=manage',
  '/settings?section=runtime',
]);

function installResourceManagementWindows({ owner, BrowserWindow, ipcMain, shell, webOrigin,
  preloadPath, icon, backgroundColor, bindCardMediaEscape }) {
  const channel = 'open-resource-management';
  const windows = new Map();
  ipcMain.handle(channel, async (event, href) => {
    if (event.sender !== owner.webContents || !event.senderFrame || event.senderFrame !== event.sender.mainFrame
      || URL.parse(event.senderFrame.url)?.origin !== webOrigin || !managementRoutes.has(href)) return false;

    const existing = windows.get(href);
    if (existing) {
      if (existing.isMinimized()) existing.restore();
      if (existing.isVisible()) existing.focus();
      return true;
    }

    const window = new BrowserWindow({
      width: 1120, height: 780, minWidth: 960, minHeight: 640,
      title: '曜核AI剪辑', icon, backgroundColor, show: false,
      webPreferences: { preload: preloadPath, contextIsolation: true, nodeIntegration: false },
    });
    windows.set(href, window);
    bindCardMediaEscape(window, ipcMain);
    const requireAppOrigin = (navigation) => {
      if (URL.parse(navigation.url)?.origin !== webOrigin) navigation.preventDefault();
    };
    window.webContents.on('will-navigate', requireAppOrigin);
    window.webContents.on('will-redirect', requireAppOrigin);
    window.webContents.setWindowOpenHandler(({ url }) => {
      const protocol = URL.parse(url)?.protocol;
      if (protocol === 'https:' || protocol === 'http:') void shell.openExternal(url);
      return { action: 'deny' };
    });

    let returnFocus = false;
    window.on('close', () => { returnFocus = window.isFocused(); });
    window.once('closed', () => {
      windows.delete(href);
      if (returnFocus && !owner.isDestroyed()) owner.focus();
    });
    try {
      await window.loadURL(new URL(href, webOrigin).href);
      if (!window.isDestroyed()) window.show();
      return true;
    } catch {
      if (!window.isDestroyed()) window.close();
      return false;
    }
  });
  owner.once('closed', () => {
    ipcMain.removeHandler(channel);
    for (const window of windows.values()) window.close();
  });
}

module.exports = { installResourceManagementWindows };
