'use strict';
// Minimal, sandbox-safe bridge exposed to the web app as `window.folioDesktop`.
const { contextBridge, ipcRenderer } = require('electron');

function subscribe(channel, cb) {
  if (typeof cb !== 'function') return () => {};
  const listener = (_event, payload) => cb(payload);
  ipcRenderer.on(channel, listener);
  return () => ipcRenderer.removeListener(channel, listener);
}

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
  /** Open the OS default-apps settings (Windows), or show how to choose AM PDF Editor for PDFs. */
  setDefaultPdfApp: () => ipcRenderer.invoke('folio:set-default-pdf-app'),
  /** Add a document opened in the page (upload / URL) to File > Recent files. */
  addRecent: (entry) =>
    ipcRenderer.invoke('folio:add-recent', {
      title: String(entry?.title ?? ''),
      fileId: entry?.fileId ? String(entry.fileId) : undefined,
      url: entry?.url ? String(entry.url) : undefined,
    }),
  /**
   * Connected AM PDF Editor server (File > Connect to AM PDF Editor server…). The token never leaves the main
   * process: `request` proxies GETs of /api/library/... and `openDocument` copies a server library
   * document into the local engine and resolves its FileOut.
   */
  server: {
    info: () => ipcRenderer.invoke('folio:server-info'),
    connect: (url, token) => ipcRenderer.invoke('folio:server-connect', { url: String(url ?? ''), token: String(token ?? '') }),
    disconnect: () => ipcRenderer.invoke('folio:server-disconnect'),
    request: (p) => ipcRenderer.invoke('folio:server-request', String(p)),
    openDocument: (docId) => ipcRenderer.invoke('folio:server-open-document', String(docId)),
    openConnectWindow: () => ipcRenderer.invoke('folio:open-connect'),
    onChange: (cb) => subscribe('folio:server-changed', cb),
  },
  /** "Sync library": push local library documents to the connected server. */
  sync: {
    run: () => ipcRenderer.invoke('folio:sync-now'),
    status: () => ipcRenderer.invoke('folio:sync-status'),
    setInterval: (minutes) => ipcRenderer.invoke('folio:sync-interval', Number(minutes) || 0),
    onStatus: (cb) => subscribe('folio:sync-status', cb),
  },
  /**
   * Open a page image in the default image editor. `onEdited` gets `{ token, fileId, page, xref,
   * bytes }` (PNG bytes) each time the file is saved there.
   */
  editImageExternally: (fileId, page, xref, password) =>
    ipcRenderer.invoke('folio:edit-image-externally', { fileId: String(fileId), page: Number(page), xref: Number(xref), password: password ? String(password) : undefined }),
  stopImageEdit: (token) => ipcRenderer.invoke('folio:stop-image-edit', String(token)),
  onImageEdited: (cb) => subscribe('folio:image-edited', cb),
  /**
   * Unsaved work: report how many documents have unsaved changes; on window close the app asks
   * (Save changes / Keep as draft / Discard), sends `{ choice }` and waits for `closeReady`.
   */
  drafts: {
    setUnsaved: (count) => ipcRenderer.send('folio:unsaved', Number(count) || 0),
    onCloseRequest: (cb) => subscribe('folio:close-request', cb),
    closeReady: (proceed) => ipcRenderer.send('folio:close-ready', proceed === true),
  },
  /** Native printing: the installed printers, and print the current page with options. */
  listPrinters: () => ipcRenderer.invoke('folio:list-printers'),
  print: (opts) => ipcRenderer.invoke('folio:print', opts && typeof opts === 'object' ? { ...opts } : {}),
  // Used by the "Optional components" window.
  getHealth: () => ipcRenderer.invoke('folio:health'),
  copyText: (text) => ipcRenderer.invoke('folio:copy-text', String(text)),
  openLogs: () => ipcRenderer.invoke('folio:open-logs'),
  relaunch: () => ipcRenderer.invoke('folio:relaunch'),
});
