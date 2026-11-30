'use strict';
// AM PDF Editor desktop shell.
//
// The window loads everything from a local FastAPI sidecar (frozen with PyInstaller) that
// also serves the built React app, so the UI, the API, cookies and pdf.js share one origin:
// http://127.0.0.1:<port>/ where the port is stable (FOLIO_DESKTOP_PORT, the saved desktopPort,
// else 47821; see ports.js) so cloud-connector OAuth redirect URIs keep working.

const { app, BrowserWindow, Menu, Notification, dialog, ipcMain, nativeTheme, safeStorage, session, shell, clipboard, screen } =
  require('electron');
const { spawn, spawnSync } = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const log = require('electron-log/main');
const ports = require('./ports');
const { createSync, normalizeServerUrl } = require('./sync');
const { createPrinter } = require('./printer');
const { resolveHosted } = require('./hosted');

const isDev = !app.isPackaged;
const isMac = process.platform === 'darwin';
const isWin = process.platform === 'win32';
const DEV_URL = process.env.FOLIO_DEV_URL || '';
const REPO_URL = 'https://github.com/mohannad-121/folio-pdf';
const HEALTH_TIMEOUT_MS = 60_000;

const dataDir = path.join(app.getPath('userData'), 'data');
const logDir = path.join(dataDir, 'logs');
const CONFIG_FILE = path.join(app.getPath('userData'), 'config.json');
const SYNC_STATE_FILE = path.join(app.getPath('userData'), 'sync-state.json');
const spoolDir = path.join(app.getPath('userData'), 'spool');
fs.mkdirSync(logDir, { recursive: true });

log.transports.file.resolvePathFn = () => path.join(logDir, 'main.log');
log.transports.file.level = 'info';
log.initialize();
log.errorHandler.startCatching({ showDialog: false });
log.info(`AM PDF Editor ${app.getVersion()} starting (${process.platform}/${process.arch}, packaged: ${app.isPackaged})`);

/** @type {import('node:child_process').ChildProcess | null} */
let backend = null;
let baseUrl = '';
/** @type {BrowserWindow | null} */
let mainWindow = null;
/** @type {BrowserWindow | null} */
let splash = null;
/** @type {BrowserWindow | null} */
let componentsWindow = null;
let ready = false;
let quitting = false;
/** Documents with unsaved changes in the main window (reported by the page, see preload `drafts`). */
let unsavedDocs = 0;
/** The user already chose how to leave unsaved changes: let the window close. */
let closeAllowed = false;
let closePrompting = false;
/** Resolves the pending close request when the page answers `folio:close-ready`. */
let closeReply = null;
const pendingFiles = [];
/** folio:// links received before the window was ready. */
const pendingLinks = [];

// ---- single instance + file associations ------------------------------------------------

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', (_event, argv) => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.focus();
    }
    for (const file of pdfArgs(argv)) openPdf(file);
    for (const link of linkArgs(argv)) openLink(link);
  });

  // macOS: folio:// links (the protocol is registered in start()).
  app.on('open-url', (event, link) => {
    event.preventDefault();
    openLink(link);
  });

  // macOS: Finder "Open with", double-click, or a PDF dropped on the Dock icon. Can fire
  // before 'ready', so it only queues until the backend is up.
  app.on('open-file', (event, file) => {
    event.preventDefault();
    openPdf(file);
  });

  app.whenReady().then(start).catch((err) => fatal('AM PDF Editor failed to start.', err));
}

function pdfArgs(argv) {
  // argv[0] is the executable (and argv[1] the app dir in dev). Accept existing *.pdf paths.
  return argv
    .slice(1)
    .filter((a) => !a.startsWith('-') && /\.pdf$/i.test(a))
    .map((a) => path.resolve(a))
    .filter((a) => {
      try {
        return fs.statSync(a).isFile();
      } catch {
        return false;
      }
    });
}

// ---- backend sidecar ------------------------------------------------------------------------

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

function staticDir() {
  if (app.isPackaged) return path.join(process.resourcesPath, 'frontend-dist');
  const built = path.join(__dirname, '..', 'build', 'frontend-dist');
  if (fs.existsSync(path.join(built, 'index.html'))) return built;
  return path.join(__dirname, '..', '..', 'frontend', 'dist');
}

function backendCommand() {
  if (app.isPackaged || process.env.FOLIO_USE_FROZEN_BACKEND === '1') {
    const dir = app.isPackaged ? path.join(process.resourcesPath, 'backend') : path.join(__dirname, '..', 'build', 'backend');
    return { cmd: path.join(dir, isWin ? 'folio-server.exe' : 'folio-server'), args: [] };
  }
  // Dev: run the backend from its virtualenv (or FOLIO_PYTHON).
  const backendDir = path.join(__dirname, '..', '..', 'backend');
  const venvPy = isWin ? path.join(backendDir, '.venv', 'Scripts', 'python.exe') : path.join(backendDir, '.venv', 'bin', 'python');
  const py = process.env.FOLIO_PYTHON || (fs.existsSync(venvPy) ? venvPy : isWin ? 'python' : 'python3');
  return { cmd: py, args: [path.join(backendDir, 'folio_server.py')] };
}

// GUI apps get a minimal PATH (macOS Finder launches don't see Homebrew; the Windows installers
// of Tesseract and Ghostscript don't touch PATH). Add the usual install locations so the
// backend's shutil.which() finds the optional tools.
function toolDirs() {
  const dirs = [];
  const exists = (p) => {
    try {
      return fs.statSync(p).isDirectory();
    } catch {
      return false;
    }
  };
  if (isWin) {
    for (const base of [process.env.ProgramFiles, process.env['ProgramFiles(x86)'], process.env.LOCALAPPDATA && path.join(process.env.LOCALAPPDATA, 'Programs')]) {
      if (!base) continue;
      dirs.push(path.join(base, 'LibreOffice', 'program'), path.join(base, 'Tesseract-OCR'));
      try {
        const gs = path.join(base, 'gs');
        for (const v of fs.readdirSync(gs).sort().reverse()) dirs.push(path.join(gs, v, 'bin'));
      } catch {
        /* no ghostscript here */
      }
    }
  } else if (isMac) {
    dirs.push('/opt/homebrew/bin', '/usr/local/bin', '/opt/local/bin', '/Applications/LibreOffice.app/Contents/MacOS');
  } else {
    dirs.push('/usr/local/bin', '/usr/bin', '/snap/bin');
  }
  return dirs.filter(exists);
}

function backendPath() {
  const current = (process.env.PATH || '').split(path.delimiter).filter(Boolean);
  return [...current, ...toolDirs().filter((d) => !current.includes(d))].join(path.delimiter);
}

function whichIn(names) {
  const dirs = backendPath().split(path.delimiter);
  const exts = isWin ? ['.exe', '.cmd', '.bat', ''] : [''];
  for (const d of dirs) {
    for (const n of names) {
      for (const e of exts) {
        const p = path.join(d, n + e);
        try {
          if (fs.statSync(p).isFile()) return p;
        } catch {
          /* keep looking */
        }
      }
    }
  }
  return null;
}

/**
 * The engine's port: FOLIO_DESKTOP_PORT, then config.json desktopPort, then 47821 (all on
 * 127.0.0.1). A random port (freePort) only when all of them are taken; connectors registered for
 * the stable redirect URI then need re-registering for that session, so we warn.
 */
let portFallback = false;
// Official builds (plans from the AM PDF Editor account): the library syncs automatically with the
// signed-in account (backend app/tools/library_sync.py), so the manual "Connect to server" flow and
// its sync are hidden. Self-built copies without hosted settings keep it.
let hostedEnabled = false;
async function pickPort() {
  const listen = (port) => (port === 0 ? freePort() : ports.netListen(net)(port));
  const res = await ports.pickPort({ env: process.env, config: loadConfig(), listen, warn: (m) => log.warn(m) });
  portFallback = res.fallback;
  return res.port;
}

async function startBackend() {
  const port = await pickPort();
  const { cmd, args } = backendCommand();
  // Paid plans: the AM PDF Editor account's plan, checked with the hosted service (see hosted.js).
  // Not configured → billing stays off and every tool is unlocked, as before.
  const hosted = resolveHosted();
  hostedEnabled = hosted.enabled;
  log.info(`Plans: ${hosted.enabled ? 'on' : 'off'} (${hosted.reason})`);
  const env = {
    ...process.env,
    PATH: backendPath(),
    FOLIO_HOST: '127.0.0.1',
    FOLIO_PORT: String(port),
    // Absolute links and OAuth redirect URIs (connectors.py redirect_uri()) use this origin.
    FOLIO_PUBLIC_URL: ports.publicUrl(port),
    FOLIO_PUBLIC_API_URL: process.env.FOLIO_PUBLIC_API_URL || ports.publicUrl(port),
    FOLIO_DATA_DIR: dataDir,
    FOLIO_STATIC_DIR: staticDir(),
    FOLIO_BILLING_ENABLED: 'false',
    FOLIO_FILE_TTL_SECONDS: '604800',
    ...hosted.env,
    // The engine exits when its stdin pipe closes (Electron crashed or was killed). folio_server.py
    // starts this watch after importing the app and polls the pipe on Windows, so it no longer blocks
    // native module loading. Set FOLIO_DESKTOP_STDIN_WATCH=0 to turn it off.
    ...(process.env.FOLIO_DESKTOP_STDIN_WATCH === '0' ? {} : { FOLIO_EXIT_ON_STDIN_EOF: '1' }),
    PYTHONUNBUFFERED: '1',
    PYTHONIOENCODING: 'utf-8',
  };
  log.info(`Starting backend: ${cmd} ${args.join(' ')} on port ${port}`);
  const child = spawn(cmd, args, {
    cwd: dataDir,
    env,
    stdio: ['pipe', 'pipe', 'pipe'],
    windowsHide: true,
    // POSIX: own process group so the whole tree (ocrmypdf workers, soffice...) can be killed.
    detached: !isWin,
  });
  backend = child;
  child.stdout.on('data', (d) => log.info(`[backend] ${String(d).trimEnd()}`));
  child.stderr.on('data', (d) => log.info(`[backend] ${String(d).trimEnd()}`));
  child.on('error', (err) => {
    log.error('Backend failed to spawn', err);
    child.spawnError = err;
  });
  child.on('exit', (code, signal) => {
    log.info(`Backend exited (code ${code}, signal ${signal})`);
    if (backend === child) backend = null;
    if (!quitting && ready) {
      dialog
        .showMessageBox({
          type: 'error',
          title: 'AM PDF Editor',
          message: 'The AM PDF Editor engine stopped unexpectedly.',
          detail: `Restart the app to continue. Logs: ${logDir}`,
          buttons: ['Restart', 'Open logs folder', 'Quit'],
          defaultId: 0,
        })
        .then(({ response }) => {
          if (response === 1) shell.openPath(logDir);
          if (response === 0) app.relaunch();
          app.quit();
        });
    }
  });
  return `http://127.0.0.1:${port}`;
}

async function waitForHealth(url, child) {
  const deadline = Date.now() + HEALTH_TIMEOUT_MS;
  while (Date.now() < deadline) {
    if (child?.spawnError) throw child.spawnError;
    if (child && child.exitCode !== null) throw new Error(`The engine exited early (code ${child.exitCode}).`);
    try {
      const res = await fetch(`${url}/api/health`, { signal: AbortSignal.timeout(2000) });
      if (res.ok) return await res.json();
    } catch {
      // not up yet
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error(`The engine did not answer within ${HEALTH_TIMEOUT_MS / 1000} seconds.`);
}

function killBackend() {
  const child = backend;
  backend = null;
  if (!child || child.exitCode !== null || !child.pid) return;
  log.info(`Stopping backend (pid ${child.pid})`);
  try {
    child.stdin?.end();
  } catch {
    /* ignore */
  }
  try {
    if (isWin) {
      // Kill the whole tree synchronously so no uvicorn/tesseract/soffice is orphaned.
      spawnSync('taskkill', ['/pid', String(child.pid), '/T', '/F'], { windowsHide: true, timeout: 5000 });
    } else {
      try {
        process.kill(-child.pid, 'SIGTERM');
      } catch {
        child.kill('SIGTERM');
      }
      setTimeout(() => {
        try {
          process.kill(-child.pid, 'SIGKILL');
        } catch {
          /* already gone */
        }
      }, 2000).unref();
    }
  } catch (err) {
    log.warn('Failed to stop backend', err);
  }
}

app.on('before-quit', () => {
  quitting = true;
});
app.on('will-quit', killBackend);
process.on('exit', killBackend);
for (const sig of ['SIGINT', 'SIGTERM', 'SIGHUP']) {
  process.on(sig, () => {
    quitting = true;
    killBackend();
    app.exit(0);
  });
}

// ---- windows --------------------------------------------------------------------------------

function themeBackground() {
  return nativeTheme.shouldUseDarkColors ? '#0a0a0f' : '#fafafa';
}

function createSplash() {
  splash = new BrowserWindow({
    width: 440,
    height: 300,
    frame: false,
    resizable: false,
    movable: true,
    show: false,
    center: true,
    skipTaskbar: false,
    backgroundColor: '#080a14',
    title: 'AM PDF Editor',
    icon: appIcon(),
    webPreferences: { contextIsolation: true, sandbox: true, nodeIntegration: false },
  });
  splash.loadFile(path.join(__dirname, 'splash.html'));
  splash.once('ready-to-show', () => splash?.show());
  splash.on('closed', () => {
    splash = null;
  });
}

function appIcon() {
  const p = path.join(__dirname, '..', 'build', isWin ? 'icon.ico' : 'icon.png');
  return fs.existsSync(p) ? p : undefined;
}

const secureWebPreferences = () => ({
  preload: path.join(__dirname, 'preload.js'),
  contextIsolation: true,
  sandbox: true,
  nodeIntegration: false,
  webSecurity: true,
  spellcheck: true,
});

function isAppUrl(url) {
  try {
    return new URL(url).origin === new URL(baseUrl).origin;
  } catch {
    return false;
  }
}

function isSafeExternal(url) {
  try {
    return ['http:', 'https:', 'mailto:'].includes(new URL(url).protocol);
  } catch {
    return false;
  }
}

function createMainWindow() {
  // Default 1360x880, but never larger than the work area of the primary display (small/scaled laptops).
  const workArea = screen.getPrimaryDisplay().workAreaSize;
  mainWindow = new BrowserWindow({
    width: Math.min(1360, workArea.width),
    height: Math.min(880, workArea.height),
    minWidth: 960,
    minHeight: 640,
    show: false,
    title: 'AM PDF Editor',
    icon: appIcon(),
    backgroundColor: themeBackground(),
    titleBarStyle: isMac ? 'hiddenInset' : 'default',
    autoHideMenuBar: false,
    webPreferences: secureWebPreferences(),
  });

  const wc = mainWindow.webContents;

  wc.setWindowOpenHandler(({ url }) => {
    if (isAppUrl(url)) {
      const u = new URL(url);
      // Attachment downloads opened in a new tab -> native download.
      if (/^\/api\/files\/[^/]+\/download$/.test(u.pathname) && !u.searchParams.get('inline')) {
        wc.downloadURL(url);
        return { action: 'deny' };
      }
      return {
        action: 'allow',
        overrideBrowserWindowOptions: {
          width: 1100,
          height: 800,
          backgroundColor: themeBackground(),
          icon: appIcon(),
          webPreferences: secureWebPreferences(),
        },
      };
    }
    if (isSafeExternal(url)) shell.openExternal(url);
    return { action: 'deny' };
  });

  wc.on('will-navigate', (event, url) => {
    if (!isAppUrl(url) && !url.startsWith('blob:')) {
      event.preventDefault();
      if (isSafeExternal(url)) shell.openExternal(url);
    }
  });

  if (isMac) {
    // Hidden inset title bar: make the app header draggable and keep clear of the traffic lights.
    wc.on('did-finish-load', () => {
      wc.insertCSS(`
        header.sticky { -webkit-app-region: drag; }
        header.sticky > div { padding-left: 84px !important; }
        header.sticky a, header.sticky button, header.sticky input, header.sticky select,
        header.sticky [role="button"], header.sticky [role="menu"], header.sticky [role="menuitem"] {
          -webkit-app-region: no-drag;
        }
      `).catch(() => {});
    });
  }

  wc.on('render-process-gone', (_e, details) => {
    log.error('Renderer gone', details);
    unsavedDocs = 0;
  });

  // Unsaved changes. The page keeps drafts of edited documents; on close we ask how to leave them
  // (Save changes / Keep as draft / Discard) instead of closing silently. The page's own
  // beforeunload guard is for browsers: here the native dialog has already asked, so let it go.
  closeAllowed = false;
  unsavedDocs = 0;
  // A reload (Ctrl+R, View > Reload) with unsaved changes: keep the unload blocked until the page
  // has written its drafts (the restore prompt then offers them), then reload for real.
  let reloadAllowed = false;
  let reloadFlushing = false;
  wc.on('will-prevent-unload', (event) => {
    if (closeAllowed || reloadAllowed || unsavedDocs <= 0 || wc.isCrashed()) {
      event.preventDefault();
      return;
    }
    if (reloadFlushing || closePrompting) return;
    reloadFlushing = true;
    void askPage('draft', 5000)
      .catch(() => true)
      .then(() => {
        reloadFlushing = false;
        if (!mainWindow || mainWindow.webContents !== wc) return;
        reloadAllowed = true;
        wc.reload();
      });
  });
  // A full reload starts a new page, which reports its own count.
  wc.on('did-navigate', () => {
    unsavedDocs = 0;
    reloadAllowed = false;
  });
  mainWindow.on('close', (event) => {
    if (closeAllowed || unsavedDocs <= 0 || wc.isCrashed()) return;
    event.preventDefault();
    void confirmClose();
  });

  // Ctrl/Cmd + Plus / Minus / 0: on an open document the page zooms the document itself (the
  // View menu items only show these keys, see buildMenu); everywhere else they zoom the app UI.
  wc.on('before-input-event', (event, input) => {
    if (input.type !== 'keyDown' || input.alt || !(input.control || input.meta)) return;
    const delta = { '=': 1, '+': 1, '-': -1, _: -1, 0: 0 }[input.key];
    if (delta === undefined || viewerHasDocument()) return;
    event.preventDefault();
    zoomUi(delta);
  });

  mainWindow.once('ready-to-show', () => {
    mainWindow?.show();
    splash?.close();
  });
  mainWindow.on('closed', () => {
    mainWindow = null;
  });

  mainWindow.loadURL(`${baseUrl}/`);
}

/** Ask the page to save / keep drafts / discard; resolves whether the window may close. */
function askPage(choice, timeoutMs) {
  return new Promise((resolve) => {
    if (!mainWindow || mainWindow.webContents.isCrashed()) return resolve(true);
    const timer = setTimeout(() => {
      closeReply = null;
      // Drafts are written continuously, so closing after "Keep as draft" / "Discard" is safe;
      // a save that did not finish keeps the window open.
      resolve(choice !== 'save');
    }, timeoutMs);
    closeReply = (proceed) => {
      clearTimeout(timer);
      closeReply = null;
      resolve(proceed);
    };
    mainWindow.webContents.send('folio:close-request', { choice });
  });
}

async function confirmClose() {
  if (closePrompting || !mainWindow) return;
  closePrompting = true;
  const wasQuitting = quitting;
  try {
    const n = unsavedDocs;
    const { response } = await dialog.showMessageBox(mainWindow, {
      type: 'warning',
      title: 'Unsaved changes',
      message: n === 1 ? 'You have unsaved changes in 1 document.' : `You have unsaved changes in ${n} documents.`,
      detail: [
        'Save changes: save the open document (other documents are kept as drafts).',
        'Keep as draft: close now and continue editing next time.',
        'Discard: throw the unsaved changes away.',
      ].join('\n'),
      buttons: ['Save changes', 'Keep as draft', 'Discard', 'Cancel'],
      defaultId: 0,
      cancelId: 3,
      noLink: true,
    });
    const choice = ['save', 'draft', 'discard'][response];
    const proceed = choice ? await askPage(choice, choice === 'save' ? 120000 : 5000) : false;
    if (!proceed) {
      quitting = false;
      return;
    }
    closeAllowed = true;
    mainWindow?.close();
    if (wasQuitting) app.quit();
  } catch (e) {
    log.warn('Close prompt failed', e);
    closeAllowed = true;
    mainWindow?.close();
  } finally {
    closePrompting = false;
  }
}

function openComponentsWindow() {
  if (componentsWindow) {
    componentsWindow.focus();
    return;
  }
  componentsWindow = new BrowserWindow({
    width: 680,
    height: 660,
    minWidth: 520,
    minHeight: 480,
    parent: mainWindow ?? undefined,
    modal: false,
    show: false,
    title: 'Optional components',
    icon: appIcon(),
    backgroundColor: themeBackground(),
    autoHideMenuBar: true,
    minimizable: false,
    webPreferences: secureWebPreferences(),
  });
  componentsWindow.setMenu(null);
  componentsWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (isSafeExternal(url)) shell.openExternal(url);
    return { action: 'deny' };
  });
  componentsWindow.webContents.on('will-navigate', (event, url) => {
    event.preventDefault();
    if (isSafeExternal(url)) shell.openExternal(url);
  });
  componentsWindow.loadFile(path.join(__dirname, 'components.html'));
  componentsWindow.once('ready-to-show', () => componentsWindow?.show());
  componentsWindow.on('closed', () => {
    componentsWindow = null;
  });
}

function linkArgs(argv) {
  return argv.slice(1).filter((a) => /^folio:\/\//i.test(a));
}

/**
 * folio://open?url=<https URL> (or folio://<https URL>): open a PDF from the web. The URL is
 * shown in the app's "Open from URL" dialog for confirmation; the backend does the download
 * with its SSRF protections.
 */
function urlFromLink(link) {
  try {
    const u = new URL(link);
    let target = u.searchParams.get('url');
    if (!target) target = decodeURIComponent(link.replace(/^folio:\/\/(open\/?)?/i, ''));
    const t = new URL(target);
    return t.protocol === 'http:' || t.protocol === 'https:' ? t.toString() : null;
  } catch {
    return null;
  }
}

/** True when the main window currently shows the viewer (which keeps documents in tabs). */
function onViewer() {
  try {
    return mainWindow ? new URL(mainWindow.webContents.getURL()).pathname.startsWith('/view') : false;
  } catch {
    return false;
  }
}

/**
 * Forward a menu command to the viewer page (tabs, presentation). Returns false when the window
 * is not showing a document, so the caller can fall back to the window-level action.
 */
function sendViewerCommand(cmd) {
  if (!viewerHasDocument()) return false;
  if (cmd) mainWindow.webContents.send('folio:command', { cmd });
  return true;
}

/** Is the main window showing a document in the viewer? */
function viewerHasDocument() {
  if (!mainWindow || !onViewer()) return false;
  try {
    return /^\/view\/[0-9a-f]{32}/.test(new URL(mainWindow.webContents.getURL()).pathname);
  } catch {
    return false;
  }
}

/**
 * File > Open from Library… / Save to Library: handled by the page (preload `onLibrary`). Open
 * goes to the library page; Save adds the open document (or a new version of it) to the library,
 * and the page explains what to do when no document is open.
 */
function sendLibraryCommand(action) {
  if (!ready || !mainWindow) return;
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.focus();
  mainWindow.webContents.send('folio:library', { action });
}

/** Zoom the app's UI (not a document): `delta` 1 / -1 steps, 0 resets. */
function zoomUi(delta) {
  if (!mainWindow) return;
  const wc = mainWindow.webContents;
  wc.setZoomLevel(delta === 0 ? 0 : Math.max(-4, Math.min(4, wc.getZoomLevel() + delta * 0.5)));
}

/** View > Zoom items: the document's zoom on a document, the UI's zoom elsewhere. */
function zoomFromMenu(delta) {
  const cmd = delta === 0 ? 'zoom-reset' : delta > 0 ? 'zoom-in' : 'zoom-out';
  if (!sendViewerCommand(cmd)) zoomUi(delta);
}

/** Ask the viewer to show "Open from URL" (pre-filled with `url`, or empty). */
async function openUrlInViewer(url) {
  if (!ready || !mainWindow) {
    pendingLinks.push(url);
    return;
  }
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.focus();
  if (onViewer()) {
    mainWindow.webContents.send('folio:open-url', { url });
    return;
  }
  const q = url ? `?url=${encodeURIComponent(url)}` : '';
  await mainWindow.loadURL(`${baseUrl}/view${q}`);
  if (!url) mainWindow.webContents.send('folio:open-url', { url: null });
}

function openLink(link) {
  const url = urlFromLink(link);
  if (!url) {
    log.warn(`Ignoring unsupported link ${link}`);
    return;
  }
  log.info(`Opening link ${url}`);
  openUrlInViewer(url);
}

// ---- recent files ----------------------------------------------------------------------------
//
// Our own list (File > Recent files on every platform) next to the OS one (app.addRecentDocument:
// the Windows jump list and the macOS Dock menu). Local files reopen from their path; documents
// opened in the browser part of the app (uploads, URLs) reopen by file id while the server keeps
// them (24 hours).

const RECENT_FILE = path.join(dataDir, 'recent.json');
const RECENT_MAX = 12;
const RECENT_TTL_MS = 24 * 60 * 60 * 1000;
/** File ids of local files we uploaded (already listed by path, so the page must not add them again). */
const localFileIds = new Set();

function loadRecent() {
  try {
    const list = JSON.parse(fs.readFileSync(RECENT_FILE, 'utf8'));
    return Array.isArray(list) ? list.filter((r) => r && typeof r.title === 'string' && (r.path || r.fileId || r.url)) : [];
  } catch {
    return [];
  }
}

function saveRecent(list) {
  try {
    fs.writeFileSync(RECENT_FILE, JSON.stringify(list.slice(0, RECENT_MAX), null, 2));
  } catch (err) {
    log.warn('Could not save the recent files list', err);
  }
}

/** Entries that can still be opened (paths that exist, server files inside their lifetime). */
function freshRecent() {
  const now = Date.now();
  return loadRecent().filter((r) => (r.path ? fs.existsSync(r.path) : r.url ? true : now - (r.ts || 0) < RECENT_TTL_MS));
}

function addRecent(entry) {
  const key = (r) => r.path || r.url || r.fileId;
  const item = { title: String(entry.title || '').slice(0, 200) || 'Document', ts: Date.now() };
  if (entry.path) item.path = entry.path;
  else if (entry.url) item.url = entry.url;
  else if (entry.fileId) item.fileId = entry.fileId;
  else return;
  const rest = loadRecent().filter((r) => key(r) !== key(item));
  saveRecent([item, ...rest]);
  if (item.path) app.addRecentDocument(item.path);
  buildMenu();
}

function clearRecent() {
  saveRecent([]);
  app.clearRecentDocuments();
  buildMenu();
}

function openRecent(r) {
  if (r.path) openPdf(r.path);
  else if (r.url) openUrlInViewer(r.url);
  else if (r.fileId && mainWindow) {
    if (onViewer()) mainWindow.webContents.send('folio:open-file', { fileId: r.fileId });
    else mainWindow.loadURL(`${baseUrl}/view/${encodeURIComponent(r.fileId)}`);
  }
}

function recentSubmenu() {
  const list = freshRecent();
  /** @type {Electron.MenuItemConstructorOptions[]} */
  const items = list.map((r, i) => ({
    label: `${i < 9 && !isMac ? `&${i + 1} ` : ''}${r.title.replace(/&/g, '&&')}`,
    sublabel: r.path || r.url || undefined,
    toolTip: r.path || r.url || undefined,
    click: () => openRecent(r),
  }));
  if (!items.length) items.push({ label: 'No recent files', enabled: false });
  items.push({ type: 'separator' }, { label: isMac ? 'Clear Menu' : '&Clear recent files', enabled: list.length > 0, click: () => clearRecent() });
  return items;
}

// ---- default PDF app ---------------------------------------------------------------------------

/**
 * Operating systems no longer let apps make themselves the default silently: open the place where
 * the user chooses (Windows Settings > Default apps), or explain how (macOS, Linux).
 */
async function setAsDefaultPdfApp() {
  const parent = mainWindow ?? undefined;
  if (isWin) {
    try {
      await shell.openExternal('ms-settings:defaultapps');
      dialog.showMessageBox(parent, {
        type: 'info',
        title: 'Default PDF app',
        message: 'Choose AM PDF Editor for .pdf files',
        detail: 'In Settings > Default apps, search for ".pdf" (or find AM PDF Editor in the list) and pick AM PDF Editor.',
      });
      return { ok: true };
    } catch (err) {
      log.warn('Could not open Default apps settings', err);
      return { ok: false, message: String(err?.message ?? err) };
    }
  }
  if (isMac) {
    dialog.showMessageBox(parent, {
      type: 'info',
      title: 'Default PDF app',
      message: 'Make AM PDF Editor open your PDFs',
      detail:
        'In Finder, select any PDF and choose File > Get Info (Cmd+I). Under "Open with", pick AM PDF Editor, then click "Change All..." and confirm.',
    });
    return { ok: true };
  }
  const desktopFile = process.env.FOLIO_DESKTOP_FILE || 'folio-pdf.desktop';
  const cmd = `xdg-mime default ${desktopFile} application/pdf`;
  const r = spawnSync('xdg-mime', ['default', desktopFile, 'application/pdf'], { encoding: 'utf8', timeout: 10_000 });
  const ok = r.status === 0;
  dialog
    .showMessageBox(parent, {
      type: ok ? 'info' : 'warning',
      title: 'Default PDF app',
      message: ok ? 'AM PDF Editor now opens PDF files' : 'Set AM PDF Editor as the default PDF app',
      detail: ok ? `Ran: ${cmd}` : `Run this in a terminal (or use your desktop's Default Applications settings):\n\n${cmd}`,
      buttons: ok ? ['OK'] : ['Copy command', 'Close'],
    })
    .then(({ response }) => {
      if (!ok && response === 0) clipboard.writeText(cmd);
    });
  return { ok, message: ok ? undefined : cmd };
}

/** Print: the viewer's own Print dialog on a document, else the page as it is. */
function printFromMenu() {
  if (!sendViewerCommand('print')) mainWindow?.webContents.print();
}

/** Presentation: the viewer listens on its own channel (see preload onPresent). */
function presentFromMenu() {
  if (!sendViewerCommand(null)) return false;
  mainWindow.webContents.send('folio:present');
  return true;
}

// ---- open PDF (menu, file association, second instance, dock drop) --------------------------

async function openPdf(file) {
  if (!ready || !mainWindow) {
    pendingFiles.push(file);
    return;
  }
  try {
    log.info(`Opening ${file}`);
    const bytes = await fs.promises.readFile(file);
    const form = new FormData();
    form.append('files', new Blob([bytes], { type: 'application/pdf' }), path.basename(file));
    const res = await fetch(`${baseUrl}/api/files`, { method: 'POST', body: form });
    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      try {
        detail = (await res.json()).detail ?? detail;
      } catch {
        /* not JSON */
      }
      throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
    }
    const [out] = await res.json();
    localFileIds.add(out.file_id);
    if (onViewer()) {
      // The viewer opens it in a new tab next to the documents already open.
      mainWindow.webContents.send('folio:open-file', { path: file, fileId: out.file_id });
    } else {
      await mainWindow.loadURL(`${baseUrl}/view/${encodeURIComponent(out.file_id)}`);
    }
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.focus();
    addRecent({ path: file, title: path.basename(file) });
  } catch (err) {
    log.error(`Failed to open ${file}`, err);
    dialog.showMessageBox(mainWindow, {
      type: 'error',
      title: 'AM PDF Editor',
      message: `Could not open ${path.basename(file)}`,
      detail: String(err?.message ?? err),
    });
  }
}

async function showOpenDialog() {
  const { canceled, filePaths } = await dialog.showOpenDialog(mainWindow ?? undefined, {
    title: 'Open PDF',
    properties: ['openFile', 'multiSelections'],
    filters: [
      { name: 'PDF documents', extensions: ['pdf'] },
      { name: 'All files', extensions: ['*'] },
    ],
  });
  if (canceled) return;
  for (const f of filePaths) await openPdf(f);
}

// ---- config (userData/config.json) -----------------------------------------------------------
//
// { desktopPort?, server?: { url, token | tokenEnc, encrypted, user, connectedAt }, syncIntervalMinutes? }
// The server token is encrypted with the OS keychain (safeStorage) when available.

function loadConfig() {
  try {
    const c = JSON.parse(fs.readFileSync(CONFIG_FILE, 'utf8'));
    return c && typeof c === 'object' && !Array.isArray(c) ? c : {};
  } catch {
    return {};
  }
}

function saveConfig(patch) {
  const next = { ...loadConfig(), ...patch };
  for (const k of Object.keys(next)) if (next[k] === undefined) delete next[k];
  try {
    fs.mkdirSync(path.dirname(CONFIG_FILE), { recursive: true });
    const tmp = `${CONFIG_FILE}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify(next, null, 2), { mode: 0o600 });
    fs.renameSync(tmp, CONFIG_FILE);
  } catch (err) {
    log.warn('Could not save config.json', err);
  }
  return next;
}

function encryptToken(token) {
  try {
    if (safeStorage.isEncryptionAvailable()) return { tokenEnc: safeStorage.encryptString(token).toString('base64'), encrypted: true };
  } catch (err) {
    log.warn('safeStorage encryption failed; storing the server token unencrypted', err);
  }
  return { token, encrypted: false };
}

/** The connected server with its decrypted token, or null. */
function connectedServer() {
  const s = loadConfig().server;
  if (!s || typeof s.url !== 'string') return null;
  let token = '';
  try {
    token = s.encrypted && s.tokenEnc ? safeStorage.decryptString(Buffer.from(s.tokenEnc, 'base64')) : String(s.token || '');
  } catch (err) {
    log.warn('Could not decrypt the server token', err);
    return null;
  }
  return { url: s.url, token, user: s.user ?? null, connectedAt: s.connectedAt ?? null };
}

function serverInfo() {
  const s = connectedServer();
  const c = loadConfig();
  return {
    connected: !!s,
    url: s?.url ?? null,
    user: s?.user ?? null,
    connectedAt: s?.connectedAt ?? null,
    encrypted: !!c.server?.encrypted,
    syncIntervalMinutes: Number(c.syncIntervalMinutes) || 0,
    sync: sync.status(),
    port: baseUrl ? Number(new URL(baseUrl).port) || null : null,
    portFallback,
  };
}

/** GET <url>/api/auth/me with the token; resolves the /me body or throws a readable error. */
async function checkServer(url, token) {
  let res;
  try {
    res = await fetch(`${url}/api/auth/me`, {
      headers: { Accept: 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      redirect: 'error',
      signal: AbortSignal.timeout(15_000),
    });
  } catch (err) {
    throw new Error(`Could not reach ${url}: ${err?.cause?.message ?? err?.message ?? err}`);
  }
  if (res.status === 401) throw new Error('The server did not accept this sign-in token.');
  if (res.status === 402) throw new Error('API access needs the Max plan on this server.');
  if (!res.ok) throw new Error(`The server answered HTTP ${res.status}. Is this an AM PDF Editor server?`);
  let me;
  try {
    me = await res.json();
  } catch {
    throw new Error('That address did not answer like an AM PDF Editor server.');
  }
  if (!me || typeof me !== 'object' || !('plan' in me)) throw new Error('That address did not answer like an AM PDF Editor server.');
  if (me.accounts_enabled && !me.user) throw new Error('Sign-in token missing or expired. Paste an API key (folio_…) from Account > API keys.');
  return me;
}

async function connectServer(rawUrl, rawToken) {
  const url = normalizeServerUrl(rawUrl);
  const token = String(rawToken || '').trim();
  if (token.length > 4096 || /\s/.test(token)) throw new Error('The token looks malformed.');
  if (baseUrl && new URL(url).origin === new URL(baseUrl).origin) throw new Error('That is this app’s own engine. Enter the address of an AM PDF Editor server.');
  const me = await checkServer(url, token);
  const user = me.user ? { id: me.user.id, email: me.user.email, name: me.user.name ?? null } : null;
  saveConfig({ server: { url, ...encryptToken(token), user, connectedAt: new Date().toISOString() } });
  try {
    fs.rmSync(SYNC_STATE_FILE, { force: true });
  } catch {
    /* ignore */
  }
  sync.reset();
  sync.schedule(loadConfig().syncIntervalMinutes);
  buildMenu();
  broadcast('folio:server-changed', serverInfo());
  log.info(`Connected to AM PDF Editor server ${url}${user ? ` as ${user.email}` : ''}`);
  return serverInfo();
}

function disconnectServer() {
  saveConfig({ server: undefined });
  sync.stop();
  sync.reset();
  buildMenu();
  broadcast('folio:server-changed', serverInfo());
  log.info('Disconnected from the AM PDF Editor server');
  return serverInfo();
}

function broadcast(channel, payload) {
  for (const w of BrowserWindow.getAllWindows()) {
    try {
      if (!w.isDestroyed()) w.webContents.send(channel, payload);
    } catch {
      /* window going away */
    }
  }
}

// ---- library sync (sync.js) -------------------------------------------------------------------

const sync = createSync({
  localBase: () => baseUrl,
  server: () => connectedServer(),
  loadState: () => {
    try {
      const s = JSON.parse(fs.readFileSync(SYNC_STATE_FILE, 'utf8'));
      return s && typeof s === 'object' ? s : {};
    } catch {
      return {};
    }
  },
  saveState: (state) => {
    try {
      fs.writeFileSync(SYNC_STATE_FILE, JSON.stringify(state, null, 2));
    } catch (err) {
      log.warn('Could not save the sync state', err);
    }
  },
  log,
  onStatus: (status) => broadcast('folio:sync-status', status),
});

async function syncFromMenu() {
  if (!connectedServer()) {
    openConnectWindow();
    return;
  }
  const status = await sync.run();
  if (status.state === 'error') {
    dialog.showMessageBox(mainWindow ?? undefined, { type: 'warning', title: 'Sync library', message: 'The library could not be fully synced.', detail: status.message ?? '' }).catch(() => {});
  } else if (Notification.isSupported()) {
    new Notification({ title: 'Library synced', body: status.message ?? 'Done', silent: true }).show();
  }
}

/** GET a JSON path on the connected server (only /api/library/... and /api/auth/me). */
async function serverRequest(p) {
  const s = connectedServer();
  if (!s) throw new Error('No AM PDF Editor server is connected.');
  if (typeof p !== 'string' || !/^\/api\/(library\/[A-Za-z0-9/_.?=&%-]*|auth\/me)$/.test(p) || p.includes('..')) throw new Error('Path not allowed');
  const res = await fetch(`${s.url}${p}`, { headers: { Accept: 'application/json', Authorization: `Bearer ${s.token}` }, redirect: 'error', signal: AbortSignal.timeout(30_000) });
  const body = await res.json().catch(() => null);
  if (!res.ok) throw new Error((body && (typeof body.detail === 'string' ? body.detail : body.detail?.message)) || `HTTP ${res.status}`);
  return body;
}

/** Download a server library document and put it in the local store; returns the local FileOut. */
async function openServerDocument(docId) {
  const s = connectedServer();
  if (!s) throw new Error('No AM PDF Editor server is connected.');
  if (typeof docId !== 'string' || !/^[0-9a-f-]{36}$/i.test(docId)) throw new Error('Invalid document id');
  const meta = await serverRequest(`/api/library/documents/${docId}`);
  const res = await fetch(`${s.url}/api/library/documents/${docId}/download`, { headers: { Authorization: `Bearer ${s.token}` }, redirect: 'error', signal: AbortSignal.timeout(300_000) });
  if (!res.ok) throw new Error(`Download failed (HTTP ${res.status})`);
  const form = new FormData();
  form.append('files', new Blob([await res.arrayBuffer()], { type: meta.mime || 'application/pdf' }), meta.name || 'document.pdf');
  const up = await fetch(`${baseUrl}/api/files`, { method: 'POST', body: form });
  if (!up.ok) throw new Error(`Could not open the document (HTTP ${up.status})`);
  const [out] = await up.json();
  return out;
}

/** File > Connect to AM PDF Editor server… */
let connectWindow = null;
function openConnectWindow() {
  if (connectWindow) {
    connectWindow.focus();
    return;
  }
  connectWindow = new BrowserWindow({
    width: 560,
    height: 640,
    minWidth: 460,
    minHeight: 520,
    parent: mainWindow ?? undefined,
    show: false,
    title: 'Connect to an AM PDF Editor server',
    icon: appIcon(),
    backgroundColor: themeBackground(),
    autoHideMenuBar: true,
    minimizable: false,
    webPreferences: secureWebPreferences(),
  });
  connectWindow.setMenu(null);
  connectWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (isSafeExternal(url)) shell.openExternal(url);
    return { action: 'deny' };
  });
  connectWindow.webContents.on('will-navigate', (event, url) => {
    event.preventDefault();
    if (isSafeExternal(url)) shell.openExternal(url);
  });
  connectWindow.loadFile(path.join(__dirname, 'connect.html'));
  connectWindow.once('ready-to-show', () => connectWindow?.show());
  connectWindow.on('closed', () => {
    connectWindow = null;
  });
}

// ---- virtual printer (printer.js) -------------------------------------------------------------

const printer = createPrinter({
  spoolDir,
  dialog,
  clipboard,
  log,
  baseUrl: () => baseUrl,
  parent: () => mainWindow ?? undefined,
  openExternal: (url) => shell.openExternal(url),
  openFileId: (fileId) => openFileIdInViewer(fileId),
});

/** Open a store file in a new viewer tab (or navigate the window to it). */
function openFileIdInViewer(fileId) {
  if (!mainWindow) return;
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.focus();
  if (onViewer()) mainWindow.webContents.send('folio:open-file', { fileId });
  else mainWindow.loadURL(`${baseUrl}/view/${encodeURIComponent(fileId)}`);
}

// ---- opening files safely -----------------------------------------------------------------------

/**
 * shell.openPath for files AM PDF Editor saved (downloads, attachments extracted from a PDF). Only passive
 * document/image types on the allowlist in ports.js open directly; anything that can run code gets
 * a warning, and unknown types a confirmation. Returns '' on success or an error message.
 */
async function safeOpenPath(p, parent = mainWindow) {
  if (typeof p !== 'string' || !path.isAbsolute(p) || !fs.existsSync(p)) return 'File not found';
  const policy = ports.openPolicy(p);
  if (policy !== 'open') {
    const warn = policy === 'warn';
    const { response } = await dialog.showMessageBox(parent ?? undefined, {
      type: 'warning',
      title: 'Open file?',
      message: warn
        ? `“${path.basename(p)}” can run programs or scripts on your computer.`
        : `AM PDF Editor does not recognise the type of “${path.basename(p)}”.`,
      detail: 'Files attached to PDFs can be harmful. Open it only if you trust the person who sent the document.',
      buttons: ['Show in folder', 'Open anyway', 'Cancel'],
      defaultId: 0,
      cancelId: 2,
      noLink: true,
    });
    if (response === 0) {
      shell.showItemInFolder(p);
      return '';
    }
    if (response !== 1) return 'Cancelled';
  }
  return shell.openPath(p);
}

// ---- edit an image in an external app --------------------------------------------------------------

const MAX_EDIT_BYTES = 60 * 1024 * 1024;
const imageEdits = new Map();

/**
 * Download a page image to a temp PNG, open it in the default image editor, and send the bytes
 * back to the page (folio:image-edited) every time the file is saved.
 */
async function editImageExternally(sender, req) {
  const fileId = typeof req?.fileId === 'string' && /^[0-9a-f]{32}$/.test(req.fileId) ? req.fileId : null;
  const page = Number.isInteger(req?.page) && req.page >= 1 && req.page < 100000 ? req.page : null;
  const xref = Number.isInteger(req?.xref) && req.xref > 0 && req.xref < 10_000_000 ? req.xref : null;
  if (!fileId || page === null || xref === null) throw new Error('Invalid image reference');
  const q = typeof req.password === 'string' && req.password ? `?password=${encodeURIComponent(req.password)}` : '';
  const res = await fetch(`${baseUrl}/api/edit/image/${fileId}/${page}/${xref}${q}`, { signal: AbortSignal.timeout(60_000) });
  if (!res.ok) throw new Error(`Could not export the image (HTTP ${res.status})`);
  const bytes = Buffer.from(await res.arrayBuffer());
  const token = crypto.randomBytes(12).toString('hex');
  const dir = path.join(os.tmpdir(), 'folio-image-edit', token);
  fs.mkdirSync(dir, { recursive: true });
  const file = path.join(dir, `image-p${page}-${xref}.png`);
  fs.writeFileSync(file, bytes);
  let lastMtime = fs.statSync(file).mtimeMs;
  let debounce = null;
  const onChange = () => {
    clearTimeout(debounce);
    debounce = setTimeout(() => {
      try {
        const st = fs.statSync(file);
        if (st.mtimeMs === lastMtime || st.size === 0 || st.size > MAX_EDIT_BYTES) return;
        lastMtime = st.mtimeMs;
        const data = fs.readFileSync(file);
        if (!sender.isDestroyed()) sender.send('folio:image-edited', { token, fileId, page, xref, bytes: new Uint8Array(data) });
      } catch (err) {
        log.warn('Could not read the edited image', err);
      }
    }, 600);
  };
  let watcher = null;
  try {
    // Watch the folder: many editors save by writing a new file and renaming it over the old one.
    watcher = fs.watch(dir, { persistent: false }, onChange);
  } catch (err) {
    log.warn('Could not watch the edited image', err);
  }
  const stop = () => {
    clearTimeout(debounce);
    try {
      watcher?.close();
    } catch {
      /* ignore */
    }
    imageEdits.delete(token);
    setTimeout(() => fs.rm(dir, { recursive: true, force: true }, () => {}), 5000).unref?.();
  };
  const ttl = setTimeout(stop, 2 * 60 * 60 * 1000);
  ttl.unref?.();
  imageEdits.set(token, stop);
  sender.once('destroyed', stop);
  const err = await shell.openPath(file);
  if (err) {
    stop();
    throw new Error(`No app could open the image: ${err}`);
  }
  return { token, path: file };
}

// ---- native printing ---------------------------------------------------------------------------

async function listPrinters(sender) {
  const list = await sender.getPrintersAsync();
  return list.map((p) => ({
    name: p.name,
    displayName: p.displayName || p.name,
    description: p.description || '',
    isDefault: !!p.isDefault,
    status: p.status ?? 0,
  }));
}

function printWith(sender, opts = {}) {
  const o = {};
  if (typeof opts.deviceName === 'string' && opts.deviceName.length < 300) o.deviceName = opts.deviceName;
  if (['simplex', 'shortEdge', 'longEdge'].includes(opts.duplexMode)) o.duplexMode = opts.duplexMode;
  if (Number.isInteger(opts.copies) && opts.copies >= 1 && opts.copies <= 999) o.copies = opts.copies;
  if (typeof opts.landscape === 'boolean') o.landscape = opts.landscape;
  if (Array.isArray(opts.pageRanges)) {
    const ranges = opts.pageRanges
      .filter((r) => r && Number.isInteger(r.from) && Number.isInteger(r.to) && r.from >= 0 && r.to >= r.from)
      .slice(0, 500)
      .map((r) => ({ from: r.from, to: r.to }));
    if (ranges.length) o.pageRanges = ranges;
  }
  if (typeof opts.color === 'boolean') o.color = opts.color;
  // Never silent: the OS dialog (or at least the printer) is always the user's choice.
  o.silent = false;
  o.printBackground = true;
  return new Promise((resolve) => {
    try {
      sender.print(o, (ok, reason) => resolve({ ok, reason: ok ? null : reason || 'failed' }));
    } catch (err) {
      resolve({ ok: false, reason: String(err?.message ?? err) });
    }
  });
}

// ---- downloads ------------------------------------------------------------------------------

function setupDownloads() {
  session.defaultSession.on('will-download', (_event, item) => {
    item.setSaveDialogOptions({
      title: 'Save as',
      defaultPath: path.join(app.getPath('downloads'), item.getFilename()),
    });
    item.once('done', (_e, state) => {
      if (state !== 'completed') {
        if (state === 'interrupted') log.warn(`Download interrupted: ${item.getFilename()}`);
        return;
      }
      const saved = item.getSavePath();
      log.info(`Saved ${saved}`);
      if (Notification.isSupported()) {
        // Downloads can be attachments extracted from a PDF: only passive types on the allowlist
        // (PDF, images, text...) are opened on click; everything else is only shown in its folder.
        const openable = ports.openPolicy(saved) === 'open';
        const n = new Notification({
          title: 'Download complete',
          body: `${path.basename(saved)}: click to ${openable ? 'open' : 'show in folder'}`,
          silent: true,
        });
        n.on('click', () => (openable ? void safeOpenPath(saved) : shell.showItemInFolder(saved)));
        n.show();
      }
    });
  });
}

// ---- IPC (preload API) ------------------------------------------------------------------------

function setupIpc() {
  ipcMain.on('folio:version', (e) => {
    e.returnValue = app.getVersion();
  });
  ipcMain.on('folio:unsaved', (e, count) => {
    if (!mainWindow || e.sender !== mainWindow.webContents) return;
    const n = Number(count);
    unsavedDocs = Number.isFinite(n) ? Math.max(0, Math.min(1000, Math.floor(n))) : 0;
  });
  ipcMain.on('folio:close-ready', (e, proceed) => {
    if (!mainWindow || e.sender !== mainWindow.webContents || !closeReply) return;
    closeReply(proceed === true);
  });
  ipcMain.handle('folio:open-external', (_e, url) => {
    if (typeof url === 'string' && isSafeExternal(url)) return shell.openExternal(url);
    throw new Error('Only http(s) and mailto links can be opened.');
  });
  ipcMain.handle('folio:show-item-in-folder', (_e, p) => {
    if (typeof p === 'string' && path.isAbsolute(p) && fs.existsSync(p)) shell.showItemInFolder(p);
  });
  ipcMain.handle('folio:health', async () => {
    if (!baseUrl) throw new Error('Engine not started');
    const res = await fetch(`${baseUrl}/api/health`, { signal: AbortSignal.timeout(5000) });
    const health = await res.json();
    // /api/health does not report Ghostscript; look it up the same way the backend does.
    if (health.ghostscript === undefined) health.ghostscript = Boolean(whichIn(['gs', 'gswin64c', 'gswin32c']));
    return health;
  });
  ipcMain.handle('folio:copy-text', (_e, text) => {
    if (typeof text === 'string' && text.length < 2000) clipboard.writeText(text);
  });
  ipcMain.handle('folio:open-logs', () => shell.openPath(logDir));
  ipcMain.handle('folio:set-default-pdf-app', () => setAsDefaultPdfApp());
  ipcMain.handle('folio:add-recent', (_e, entry) => {
    if (!entry || typeof entry !== 'object') return;
    const fileId = typeof entry.fileId === 'string' && /^[0-9a-f]{32}$/.test(entry.fileId) ? entry.fileId : undefined;
    const url = typeof entry.url === 'string' && /^https?:\/\//i.test(entry.url) ? entry.url : undefined;
    // Paths only come from the main process (openPdf), never from the page.
    if (fileId && localFileIds.has(fileId)) return;
    if (fileId || url) addRecent({ title: typeof entry.title === 'string' ? entry.title : 'Document', fileId: url ? undefined : fileId, url });
  });
  ipcMain.handle('folio:relaunch', () => {
    app.relaunch();
    app.quit();
  });

  // AM PDF Editor server connection + library sync (connect.html and the app's library pages).
  ipcMain.handle('folio:server-info', (e) => {
    trusted(e);
    return serverInfo();
  });
  ipcMain.handle('folio:server-connect', async (e, req) => {
    trusted(e);
    return connectServer(req?.url, req?.token);
  });
  ipcMain.handle('folio:server-disconnect', (e) => {
    trusted(e);
    return disconnectServer();
  });
  ipcMain.handle('folio:server-request', (e, p) => {
    trusted(e);
    return serverRequest(p);
  });
  ipcMain.handle('folio:server-open-document', (e, docId) => {
    trusted(e);
    return openServerDocument(docId);
  });
  ipcMain.handle('folio:sync-now', (e) => {
    trusted(e);
    return sync.run();
  });
  ipcMain.handle('folio:sync-status', (e) => {
    trusted(e);
    return sync.status();
  });
  ipcMain.handle('folio:sync-interval', (e, minutes) => {
    trusted(e);
    const m = Math.max(0, Math.min(24 * 60, Math.round(Number(minutes) || 0)));
    saveConfig({ syncIntervalMinutes: m });
    sync.schedule(connectedServer() ? m : 0);
    return serverInfo();
  });
  ipcMain.handle('folio:open-connect', (e) => {
    trusted(e);
    openConnectWindow();
  });

  // Images edited in an external app (ImageEditor "Edit in external app").
  ipcMain.handle('folio:edit-image-externally', (e, req) => {
    trusted(e);
    return editImageExternally(e.sender, req);
  });
  ipcMain.handle('folio:stop-image-edit', (e, token) => {
    trusted(e);
    imageEdits.get(String(token))?.();
  });

  // Native printing (the viewer's Print dialog).
  ipcMain.handle('folio:list-printers', (e) => {
    trusted(e);
    return listPrinters(e.sender);
  });
  ipcMain.handle('folio:print', (e, opts) => {
    trusted(e);
    return printWith(e.sender, opts && typeof opts === 'object' ? opts : {});
  });
}

const LOCAL_PAGES = new Set(['connect.html', 'components.html'].map((f) => pathToFileURL(path.join(__dirname, f)).href.toLowerCase()));

/** IPC from our own pages only: the app origin or a bundled file (connect.html). */
function trusted(e) {
  const url = String(e?.senderFrame?.url || '').split(/[?#]/)[0];
  if (url && isAppUrl(url)) return;
  if (url && LOCAL_PAGES.has(url.toLowerCase())) return;
  throw new Error('Not allowed from this page');
}

// ---- menu -------------------------------------------------------------------------------------

function hostOf(url) {
  try {
    return new URL(url).host;
  } catch {
    return 'server';
  }
}

function buildMenu() {
  /** @type {Electron.MenuItemConstructorOptions[]} */
  const template = [];
  const server = connectedServer();
  if (isMac) {
    template.push({
      label: app.name,
      submenu: [
        { role: 'about' },
        { label: 'Check for Updates…', click: () => checkForUpdates(true) },
        { type: 'separator' },
        { role: 'services' },
        { type: 'separator' },
        { role: 'hide' },
        { role: 'hideOthers' },
        { role: 'unhide' },
        { type: 'separator' },
        { role: 'quit' },
      ],
    });
  }
  template.push(
    {
      label: isMac ? 'File' : '&File',
      submenu: [
        { label: isMac ? 'Open PDF…' : '&Open PDF…', accelerator: 'CmdOrCtrl+O', click: () => showOpenDialog() },
        { label: isMac ? 'Open from URL…' : 'Open from &URL…', accelerator: 'CmdOrCtrl+Shift+O', click: () => openUrlInViewer(null) },
        { label: isMac ? 'Open from Library…' : 'Open from &Library…', accelerator: 'CmdOrCtrl+Shift+L', click: () => sendLibraryCommand('open') },
        { label: isMac ? 'Recent Files' : '&Recent files', submenu: recentSubmenu() },
        { label: 'Home', accelerator: 'CmdOrCtrl+Shift+H', click: () => mainWindow?.loadURL(`${baseUrl}/`) },
        { type: 'separator' },
        { label: isMac ? 'Save to Library' : 'Save to Li&brary', accelerator: 'CmdOrCtrl+Shift+B', click: () => sendLibraryCommand('save') },
        { type: 'separator' },
        // Signed-in official builds sync the library with the account automatically (Library page).
        ...(hostedEnabled
          ? []
          : [
              { label: isMac ? 'Connect to AM PDF Editor Server…' : 'Co&nnect to AM PDF Editor server…', click: () => openConnectWindow() },
              { label: isMac ? 'Sync Library' : 'S&ync library', enabled: server !== null, click: () => void syncFromMenu() },
              ...(server ? [{ label: `Disconnect from ${hostOf(server.url)}`, click: () => disconnectServer() }] : []),
            ]),
        { type: 'separator' },
        { label: isMac ? 'Print…' : '&Print…', accelerator: 'CmdOrCtrl+P', click: () => printFromMenu() },
        { label: isMac ? 'Install AM PDF Editor Printer…' : 'Install AM PDF Editor printer…', click: () => void printer.install() },
        { label: isMac ? 'Uninstall AM PDF Editor Printer' : 'Uninstall AM PDF Editor printer', click: () => void printer.uninstall() },
        { type: 'separator' },
        { label: isMac ? 'Set AM PDF Editor as Default PDF App…' : 'Set AM PDF Editor as &default PDF app…', click: () => setAsDefaultPdfApp() },
        { type: 'separator' },
        // Ctrl/Cmd+W closes the viewer tab (the viewer leaves that key to this menu item in the
        // desktop app); the window itself closes with Ctrl/Cmd+Shift+W.
        {
          label: isMac ? 'Close Tab' : 'Close &tab',
          accelerator: 'CmdOrCtrl+W',
          click: () => {
            if (!sendViewerCommand('close-tab') && isMac) mainWindow?.close();
          },
        },
        { role: 'close', label: isMac ? 'Close Window' : 'Close &window', accelerator: 'CmdOrCtrl+Shift+W' },
        ...(isMac ? [] : [{ role: 'quit' }]),
      ],
    },
    { role: 'editMenu', label: isMac ? 'Edit' : '&Edit' },
    {
      label: isMac ? 'View' : '&View',
      submenu: [
        { role: 'reload' },
        { role: 'forceReload' },
        ...(isDev ? [{ role: 'toggleDevTools' }] : []),
        { type: 'separator' },
        // Not the resetZoom / zoomIn / zoomOut roles: their accelerators run before the page (macOS)
        // and would zoom the UI instead of the document. The keys reach the page, which zooms the
        // document, or before-input-event zooms the UI when no document is open.
        { label: isMac ? 'Actual Size' : '&Actual size', accelerator: 'CmdOrCtrl+0', registerAccelerator: false, click: () => zoomFromMenu(0) },
        { label: isMac ? 'Zoom In' : 'Zoom &in', accelerator: 'CmdOrCtrl+Plus', registerAccelerator: false, click: () => zoomFromMenu(1) },
        { label: isMac ? 'Zoom Out' : 'Zoom &out', accelerator: 'CmdOrCtrl+-', registerAccelerator: false, click: () => zoomFromMenu(-1) },
        { type: 'separator' },
        // F5 is handled by the page itself; the accelerator is only shown here.
        { label: isMac ? 'Presentation' : '&Presentation', accelerator: 'F5', registerAccelerator: false, click: () => presentFromMenu() },
        { label: isMac ? 'Full Screen (Keep Tools)' : 'F&ull screen (keep tools)', accelerator: 'CmdOrCtrl+L', registerAccelerator: false, click: () => sendViewerCommand('full-screen') },
        { label: isMac ? 'Go to Page…' : '&Go to page…', accelerator: 'CmdOrCtrl+Shift+N', registerAccelerator: false, click: () => sendViewerCommand('go-to-page') },
        { label: isMac ? 'Customize Toolbar…' : 'Customize &toolbar…', click: () => sendViewerCommand('customize-toolbar') },
        {
          label: isMac ? 'Trust Manager…' : 'T&rust Manager…',
          click: () => {
            // A fixed script: the viewer listens for this event and opens its Trust Manager dialog.
            if (mainWindow) mainWindow.webContents.executeJavaScript("window.dispatchEvent(new Event('folio:trust-manager'))").catch(() => {});
          },
        },
        { label: isMac ? 'Next Tab' : 'Ne&xt tab', accelerator: 'Ctrl+Tab', registerAccelerator: false, click: () => sendViewerCommand('next-tab') },
        { label: isMac ? 'Previous Tab' : 'Pre&vious tab', accelerator: 'Ctrl+Shift+Tab', registerAccelerator: false, click: () => sendViewerCommand('prev-tab') },
        { type: 'separator' },
        // On a document, F11 starts the presentation (one page, full screen) instead of only
        // enlarging the window; macOS keeps its native full-screen shortcut.
        isMac
          ? { role: 'togglefullscreen' }
          : {
              label: 'Toggle &full screen',
              accelerator: 'F11',
              click: () => {
                if (!presentFromMenu() && mainWindow) mainWindow.setFullScreen(!mainWindow.isFullScreen());
              },
            },
      ],
    },
    // Explicit window menu: the default one binds "Close" to Ctrl+W, which is "close tab" here.
    isMac
      ? { role: 'windowMenu' }
      : { label: '&Window', submenu: [{ role: 'minimize' }, { role: 'close', accelerator: 'Ctrl+Shift+W' }] },
    {
      role: 'help',
      label: isMac ? 'Help' : '&Help',
      submenu: [
        { label: isMac ? 'Keyboard Shortcuts…' : '&Keyboard shortcuts…', accelerator: 'Shift+/', registerAccelerator: false, click: () => sendViewerCommand('shortcuts') },
        { type: 'separator' },
        { label: isMac ? 'Optional Components…' : 'Optional &components…', click: () => openComponentsWindow() },
        { label: 'Open logs folder', click: () => shell.openPath(logDir) },
        { type: 'separator' },
        { label: 'AM PDF Editor on GitHub', click: () => shell.openExternal(REPO_URL) },
        { label: 'Report an issue', click: () => shell.openExternal(`${REPO_URL}/issues`) },
        ...(isMac ? [] : [{ type: 'separator' }, { label: 'Check for updates…', click: () => checkForUpdates(true) }]),
      ],
    },
  );
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

// ---- auto-update -----------------------------------------------------------------------------

let updater = null;
function getUpdater() {
  if (updater) return updater;
  const { autoUpdater } = require('electron-updater');
  autoUpdater.logger = log;
  autoUpdater.autoDownload = true;
  autoUpdater.autoInstallOnAppQuit = true;
  autoUpdater.on('update-downloaded', async (info) => {
    const { response } = await dialog.showMessageBox(mainWindow ?? undefined, {
      type: 'info',
      title: 'Update ready',
      message: `AM PDF Editor ${info.version} is ready to install.`,
      detail: 'Restart now to update, or it will be installed the next time you quit.',
      buttons: ['Restart now', 'Later'],
      defaultId: 0,
      cancelId: 1,
    });
    if (response === 0) {
      quitting = true;
      killBackend();
      autoUpdater.quitAndInstall();
    }
  });
  autoUpdater.on('error', (err) => log.warn('Auto-update error', err?.message ?? err));
  updater = autoUpdater;
  return updater;
}

function updatesSupported() {
  // Portable Windows builds and dev runs cannot self-update.
  return app.isPackaged && !process.env.PORTABLE_EXECUTABLE_DIR;
}

async function checkForUpdates(manual) {
  if (!updatesSupported()) {
    if (manual) {
      dialog.showMessageBox(mainWindow ?? undefined, {
        type: 'info',
        title: 'Updates',
        message: 'Automatic updates are not available for this build.',
        detail: `Download the latest version from ${REPO_URL}/releases`,
      });
    }
    return;
  }
  try {
    const result = await getUpdater().checkForUpdates();
    if (!manual) return;
    const latest = result?.updateInfo?.version;
    if (!result?.isUpdateAvailable) {
      dialog.showMessageBox(mainWindow ?? undefined, {
        type: 'info',
        title: 'Updates',
        message: 'AM PDF Editor is up to date.',
        detail: `Version ${app.getVersion()}${latest ? ` (latest: ${latest})` : ''}`,
      });
    } else {
      dialog.showMessageBox(mainWindow ?? undefined, {
        type: 'info',
        title: 'Updates',
        message: `Downloading AM PDF Editor ${latest}…`,
        detail: 'You will be asked to restart when it is ready.',
      });
    }
  } catch (err) {
    log.warn('Update check failed', err);
    if (manual) {
      dialog.showMessageBox(mainWindow ?? undefined, {
        type: 'warning',
        title: 'Updates',
        message: 'Could not check for updates.',
        detail: String(err?.message ?? err),
      });
    }
  }
}

// ---- startup --------------------------------------------------------------------------------

function blockedHint(err) {
  if (!/UNKNOWN|EPERM|EACCES/.test(String(err?.code ?? err))) return '';
  return (
    '\n\nThe engine executable was blocked from running. Security software (for example ' +
    'Windows Smart App Control or an antivirus) may have blocked it; allow it and start AM PDF Editor again.'
  );
}

function fatal(message, err) {
  log.error(message, err);
  dialog.showErrorBox('AM PDF Editor', `${message}\n\n${err?.message ?? err ?? ''}\n\nLogs: ${logDir}`);
  quitting = true;
  killBackend();
  app.exit(1);
}

async function start() {
  if (isWin) app.setAppUserModelId('com.folio.pdf');
  setupIpc();
  setupDownloads();
  hostedEnabled = !DEV_URL && resolveHosted().enabled;
  buildMenu();
  createSplash();

  for (const f of pdfArgs(process.argv)) pendingFiles.push(f);
  for (const l of linkArgs(process.argv)) {
    const u = urlFromLink(l);
    if (u) pendingLinks.push(u);
  }
  // folio:// links open in AM PDF Editor (in development, register the electron binary + app path).
  try {
    if (process.defaultApp && process.argv.length >= 2) app.setAsDefaultProtocolClient('folio', process.execPath, [path.resolve(process.argv[1])]);
    else app.setAsDefaultProtocolClient('folio');
  } catch (err) {
    log.warn('Could not register the folio:// protocol', err);
  }

  try {
    // FOLIO_DEV_URL: use an already running Vite dev server (it proxies /api to your backend).
    baseUrl = DEV_URL ? DEV_URL.replace(/\/+$/, '') : await startBackend();
    const health = await waitForHealth(baseUrl, backend);
    log.info(`Backend ready at ${baseUrl}`, health);
  } catch (err) {
    log.error('Backend failed to start', err);
    splash?.close();
    const { response } = await dialog.showMessageBox({
      type: 'error',
      title: 'AM PDF Editor',
      message: 'AM PDF Editor could not start its local engine.',
      detail: `${err?.message ?? err}${blockedHint(err)}\n\nDetails are in the log files:\n${logDir}`,
      buttons: ['Open logs folder', 'Quit'],
      defaultId: 0,
    });
    if (response === 0) await shell.openPath(logDir);
    quitting = true;
    killBackend();
    app.exit(1);
    return;
  }

  createMainWindow();
  ready = true;
  mainWindow.webContents.once('did-finish-load', () => {
    for (const f of pendingFiles.splice(0)) openPdf(f);
    for (const u of pendingLinks.splice(0)) openUrlInViewer(u);
  });
  // Resume the print-job watcher (when the printer was installed) and the periodic sync.
  printer.resume();
  if (connectedServer() && !hostedEnabled) sync.schedule(loadConfig().syncIntervalMinutes);

  if (!isDev) setTimeout(() => checkForUpdates(false), 8000);
}

app.on('activate', () => {
  if (ready && BrowserWindow.getAllWindows().length === 0) createMainWindow();
});

app.on('window-all-closed', () => {
  if (!isMac) app.quit();
});
