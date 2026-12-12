const { contextBridge, ipcRenderer } = require('electron');
// A navigation/reload must not retain the previous document's focused card.
ipcRenderer.send('set-card-media-escape', null);

contextBridge.exposeInMainWorld('electronAPI', {
  // App info
  platform: process.platform,
  isElectron: true,

  // API server info
  getApiPort: () => ipcRenderer.invoke('get-api-port'),
  getServiceStatus: () => ipcRenderer.invoke('get-service-status'),

  setPendingTimelineDrafts: (scopes) => ipcRenderer.send('pending-timeline-drafts', scopes),
  companionStatus: () => ipcRenderer.invoke('companion-status'),
  configureCompanion: (input) => ipcRenderer.invoke('companion-configure', input),
  disableCompanion: () => ipcRenderer.invoke('companion-disable'),
  companionInvitation: (input) => ipcRenderer.invoke('companion-invitation', input),

  // File system
  openDirectory: () => ipcRenderer.invoke('open-directory'),
  openFile: () => ipcRenderer.invoke('open-file'),
  openWavFile: () => ipcRenderer.invoke('open-wav-file'),
  // No path argument: the shell resolves the destination from the controlled
  // intake binding, so the renderer cannot name a write target.
  importMaterials: (identity) => ipcRenderer.invoke('import-materials', identity),
  openPath: (filePath) => ipcRenderer.invoke('open-path', filePath),
  saveRenderedVideo: (taskId, expectedVersionId) => ipcRenderer.invoke('save-rendered-video', taskId, expectedVersionId),
  saveCoverImage: (taskId, coverId) => ipcRenderer.invoke('save-cover-image', taskId, coverId),
  saveSubtitleFile: (selection) => ipcRenderer.invoke('save-subtitle-file', selection),
  confirmSectionCandidate: (taskId, proposalId) => ipcRenderer.invoke('confirm-section-candidate', taskId, proposalId),
  querySectionCandidateConfirmation: (taskId, proposalId) => ipcRenderer.invoke('query-section-candidate-confirmation', taskId, proposalId),

  // Help
  onOpenHelp: (callback) => ipcRenderer.on('open-help', callback),
  openResourceManagement: (href) => ipcRenderer.invoke('open-resource-management', href),
  setCardMediaEscape: (cardId) => ipcRenderer.send('set-card-media-escape', cardId),
  onCardMediaEscape: (callback) => {
    const listener = (_event, cardId) => callback(cardId);
    ipcRenderer.on('card-media-escape', listener);
    return () => ipcRenderer.removeListener('card-media-escape', listener);
  },

  // App lifecycle
  getVersion: () => ipcRenderer.invoke('get-version'),
  quit: () => ipcRenderer.invoke('quit'),
});
