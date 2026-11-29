'use strict';
// Minimal, sandbox-safe bridge exposed to the web app as `window.folioDesktop`.
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('folioDesktop', {
  isDesktop: true,
  platform: process.platform,
  version: ipcRenderer.sendSync('folio:version'),
  openExternal: (url) => ipcRenderer.invoke('folio:open-external', String(url)),
  showItemInFolder: (path) => ipcRenderer.invoke('folio:show-item-in-folder', String(path)),
  /** Called with `{ path, fileId }` after a PDF was opened from the OS (menu, double-click, drop on icon). */
  onOpenFile: (cb) => {
    if (typeof cb !== 'function') return () => {};
    const listener = (_event, payload) => cb(payload);
    ipcRenderer.on('folio:open-file', listener);
    return () => ipcRenderer.removeListener('folio:open-file', listener);
  },
  /** Called with `{ url }` for a folio:// link or File > Open from URL (`url` null = ask). */
  onOpenUrl: (cb) => {
    if (typeof cb !== 'function') return () => {};
    const listener = (_event, payload) => cb(payload);
    ipcRenderer.on('folio:open-url', listener);
    return () => ipcRenderer.removeListener('folio:open-url', listener);
  },
  /** Called for View > Presentation (and F11 on Windows/Linux) while a document is open. */
  onPresent: (cb) => {
    if (typeof cb !== 'function') return () => {};
    const listener = () => cb();
    ipcRenderer.on('folio:present', listener);
    return () => ipcRenderer.removeListener('folio:present', listener);
  },
  /**
   * Called with `{ cmd }` for viewer menu commands: 'close-tab', 'next-tab', 'prev-tab', 'print',
   * 'shortcuts', 'customize-toolbar', 'go-to-page', 'full-screen', 'zoom-in', 'zoom-out', 'zoom-reset'.
   */
  onCommand: (cb) => {
    if (typeof cb !== 'function') return () => {};
    const listener = (_event, payload) => cb(payload);
    ipcRenderer.on('folio:command', listener);
    return () => ipcRenderer.removeListener('folio:command', listener);
  },
  /** File > Open from Library… (`{ action: 'open' }`) and File > Save to Library (`{ action: 'save' }`). */
  onLibrary: (cb) => {
    if (typeof cb !== 'function') return () => {};
    const listener = (_event, payload) => cb(payload);
    ipcRenderer.on('folio:library', listener);
    return () => ipcRenderer.removeListener('folio:library', listener);
  },
  /** Open the OS default-apps settings (Windows), or show how to choose Folio for PDFs. */
  setDefaultPdfApp: () => ipcRenderer.invoke('folio:set-default-pdf-app'),
  /** Add a document opened in the page (upload / URL) to File > Recent files. */
  addRecent: (entry) =>
    ipcRenderer.invoke('folio:add-recent', {
      title: String(entry?.title ?? ''),
      fileId: entry?.fileId ? String(entry.fileId) : undefined,
      url: entry?.url ? String(entry.url) : undefined,
    }),
  // Used by the "Optional components" window.
  getHealth: () => ipcRenderer.invoke('folio:health'),
  copyText: (text) => ipcRenderer.invoke('folio:copy-text', String(text)),
  openLogs: () => ipcRenderer.invoke('folio:open-logs'),
  relaunch: () => ipcRenderer.invoke('folio:relaunch'),
});
