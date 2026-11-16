const { contextBridge, ipcRenderer } = require('electron');

const platform = { win32: 'windows', darwin: 'macos' }[process.platform] || 'linux';
let deepLinkHandler = null;
ipcRenderer.on('deep-link', (_e, p) => { if (typeof p === 'string' && deepLinkHandler) deepLinkHandler(p); });

// Matches NativeBridge in frontend/src/lib/platform/runtime.ts
contextBridge.exposeInMainWorld('aiAgentNative', {
  kind: 'electron',
  platform,
  secureGet: (k) => ipcRenderer.invoke('secure:get', k),
  secureSet: (k, v) => ipcRenderer.invoke('secure:set', k, v),
  secureRemove: (k) => ipcRenderer.invoke('secure:remove', k),
  notify: (title, body, url) => ipcRenderer.send('notify', title, body, url),
  onDeepLink: (handler) => { deepLinkHandler = handler; },
});
