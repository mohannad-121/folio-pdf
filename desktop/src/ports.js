'use strict';
// Stable port for the local engine.
//
// Cloud connectors (Google Drive, Dropbox, OneDrive, Box) register an OAuth redirect URI such as
// http://127.0.0.1:47821/api/connectors/google/callback, so the desktop backend should listen on
// the same port at every launch. Candidates, in order: FOLIO_DESKTOP_PORT, the saved config value
// `desktopPort`, then DEFAULT_PORT. Only when every candidate is taken (EADDRINUSE, or EACCES for
// Windows' reserved port ranges) do we fall back to a random free port, and the caller logs that
// connectors must be registered again for that session.
//
// Pure (no Electron); `listen` is injected so the logic is unit-testable.

const DEFAULT_PORT = 47821;
const HOST = '127.0.0.1';
const TAKEN = new Set(['EADDRINUSE', 'EACCES']);

/** A TCP port number from a string/number, or null when it is not 1..65535. */
function parsePort(value) {
  if (value === undefined || value === null || value === '') return null;
  const s = String(value).trim();
  if (!/^\d{1,5}$/.test(s)) return null;
  const n = Number(s);
  return n >= 1 && n <= 65535 ? n : null;
}

/** Ordered, de-duplicated candidate ports. */
function portCandidates({ env = {}, config = {} } = {}) {
  const out = [];
  for (const p of [parsePort(env.FOLIO_DESKTOP_PORT), parsePort(config.desktopPort), DEFAULT_PORT]) {
    if (p !== null && !out.includes(p)) out.push(p);
  }
  return out;
}

/**
 * Try the candidates; resolve `{ port, fallback, tried }`. `listen(port)` must resolve when the port
 * can be bound (and released again) and reject with an error carrying `code` otherwise.
 * `listen(0)` must resolve with the random port the OS chose.
 */
async function pickPort({ env = {}, config = {}, listen, warn = () => {} } = {}) {
  if (typeof listen !== 'function') throw new TypeError('pickPort: listen(port) is required');
  const tried = [];
  for (const port of portCandidates({ env, config })) {
    try {
      await listen(port);
      return { port, fallback: false, tried };
    } catch (err) {
      if (!err || !TAKEN.has(err.code)) throw err;
      tried.push({ port, code: err.code });
    }
  }
  const port = await listen(0);
  warn(
    `Ports ${tried.map((t) => t.port).join(', ')} are in use; the engine runs on a random port (${port}) this time. ` +
      'Cloud connectors (Google Drive, Dropbox, OneDrive, Box) must be re-registered for this session, ' +
      'or set FOLIO_DESKTOP_PORT to a free port.',
  );
  return { port, fallback: true, tried };
}

/** listen() for pickPort using node:net (binds 127.0.0.1, then releases the port). */
function netListen(net) {
  return (port) =>
    new Promise((resolve, reject) => {
      const srv = net.createServer();
      srv.unref();
      srv.once('error', reject);
      srv.listen({ port, host: HOST, exclusive: true }, () => {
        const actual = srv.address().port;
        srv.close(() => resolve(actual));
      });
    });
}

function publicUrl(port) {
  return `http://${HOST}:${port}`;
}

// ---- file-open policy ------------------------------------------------------------------------
// Pure helpers (no Electron) so they are unit-testable. main.js decides how to open a saved file
// (downloads, extracted PDF attachments) from this: only an allowlist of passive document and image
// types is ever launched without asking; everything else is shown in its folder or confirmed first.

/** Passive types that are launched directly with their default app. */
const SAFE_OPEN_EXTENSIONS = new Set([
  '.pdf', '.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.tif', '.tiff', '.heic', '.avif',
  '.txt', '.csv', '.tsv', '.json', '.xml', '.md', '.log',
  '.docx', '.xlsx', '.pptx', '.odt', '.ods', '.odp', '.epub',
  '.mp3', '.wav', '.ogg', '.m4a', '.flac', '.mp4', '.m4v', '.webm', '.mov',
]);

/** Types that run code or mount content: they always get a strong warning before opening. */
const RISKY_EXTENSIONS = new Set([
  '.exe', '.com', '.scr', '.pif', '.cpl', '.msi', '.msp', '.msc', '.dll', '.sys', '.drv', '.ocx',
  '.bat', '.cmd', '.ps1', '.psm1', '.psd1', '.ps1xml', '.vbs', '.vbe', '.js', '.jse', '.mjs', '.wsf', '.wsh', '.wsc', '.hta',
  '.html', '.htm', '.xhtml', '.mht', '.mhtml', '.svg', '.chm', '.hlp', '.url', '.lnk', '.website', '.inf', '.reg', '.scf',
  '.appref-ms', '.application', '.appx', '.appxbundle', '.msix', '.msixbundle', '.settingcontent-ms', '.library-ms', '.search-ms', '.searchconnector-ms',
  '.iso', '.img', '.vhd', '.vhdx', '.dmg', '.pkg', '.app', '.command', '.sh', '.bash', '.zsh', '.csh', '.desktop', '.run', '.deb', '.rpm', '.appimage',
  '.jar', '.jnlp', '.class', '.py', '.pyw', '.pyc', '.pyz', '.rb', '.pl', '.php', '.lua', '.tcl',
  '.xll', '.xlam', '.docm', '.dotm', '.xlsm', '.xltm', '.xlsb', '.pptm', '.potm', '.ppam', '.ppsm', '.sldm', '.doc', '.xls', '.ppt', '.rtf',
  '.gadget', '.ins', '.isp', '.its', '.mau', '.mde', '.mdb', '.accde', '.ade', '.adp', '.vsmacros', '.ws', '.xbap', '.diagcab',
]);

/**
 * The extension Windows/macOS would act on: trailing dots and spaces are stripped (Windows drops
 * them, so "a.exe." runs as an .exe) and a dangling NTFS stream suffix is ignored.
 */
function effectiveExtension(filePath) {
  let base = String(filePath).split(/[\\/]/).pop() || '';
  const colon = base.indexOf(':');
  if (colon > 0) base = base.slice(0, colon);
  base = base.replace(/[. ]+$/, '');
  const dot = base.lastIndexOf('.');
  return dot > 0 ? base.slice(dot).toLowerCase() : '';
}

/** 'open' (launch directly), 'confirm' (unknown type: ask) or 'warn' (can run code: ask with a warning). */
function openPolicy(filePath) {
  const ext = effectiveExtension(filePath);
  if (RISKY_EXTENSIONS.has(ext)) return 'warn';
  if (SAFE_OPEN_EXTENSIONS.has(ext)) return 'open';
  return 'confirm';
}

module.exports = {
  DEFAULT_PORT, HOST, parsePort, portCandidates, pickPort, netListen, publicUrl,
  SAFE_OPEN_EXTENSIONS, RISKY_EXTENSIONS, effectiveExtension, openPolicy,
};
