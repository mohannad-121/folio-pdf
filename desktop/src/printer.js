'use strict';
// "AM PDF Editor" virtual printer: print from any app, get a PDF in AM PDF Editor.
//
// The printer writes PostScript into <userData>/spool/. This module watches that folder; when a
// .ps file stops growing it is uploaded to the local engine, converted with the existing
// POST /api/create/postscript endpoint (Ghostscript) and opened in a new viewer tab.
//
// Install:
//   Windows       PowerShell (non-interactive): Add-PrinterPort (a local port that is a file in the
//                 spool folder), Add-PrinterDriver 'Microsoft PS Class Driver' (built into Windows),
//                 Add-Printer -Name 'AM PDF Editor'. If that needs administrator rights, the same script
//                 is offered again elevated (a UAC prompt).
//   macOS/Linux   lpadmin with a file:// device URI pointing at the spool folder and a generic
//                 PostScript PPD. CUPS refuses file: devices unless `FileDevice Yes` is set in
//                 cups-files.conf, so on failure the exact commands are shown instead.
//
// Every failure is reported with a dialog; nothing here throws into the app.

const { spawn } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

const PRINTER_NAME = 'AM PDF Editor';
const CUPS_NAME = 'Folio_PDF';
const PORT_FILE = 'folio-print.ps';
const DRIVER = 'Microsoft PS Class Driver';
const STABLE_CHECKS = 3;
const POLL_MS = 700;
const MAX_PS_BYTES = 400 * 1024 * 1024;

/** A PowerShell single-quoted string literal. */
function psQuote(s) {
  return `'${String(s).replace(/'/g, "''")}'`;
}

function windowsInstallScript(portPath) {
  const port = psQuote(portPath);
  const name = psQuote(PRINTER_NAME);
  const driver = psQuote(DRIVER);
  return [
    "$ErrorActionPreference = 'Stop'",
    `if (-not (Get-PrinterPort -Name ${port} -ErrorAction SilentlyContinue)) { Add-PrinterPort -Name ${port} }`,
    `if (-not (Get-PrinterDriver -Name ${driver} -ErrorAction SilentlyContinue)) { Add-PrinterDriver -Name ${driver} }`,
    `$p = Get-Printer -Name ${name} -ErrorAction SilentlyContinue`,
    `if ($p) { Set-Printer -Name ${name} -PortName ${port} -DriverName ${driver} } else { Add-Printer -Name ${name} -DriverName ${driver} -PortName ${port} }`,
  ].join('; ');
}

function windowsUninstallScript(portPath) {
  const port = psQuote(portPath);
  const name = psQuote(PRINTER_NAME);
  return [
    "$ErrorActionPreference = 'Stop'",
    `if (Get-Printer -Name ${name} -ErrorAction SilentlyContinue) { Remove-Printer -Name ${name} }`,
    `if (Get-PrinterPort -Name ${port} -ErrorAction SilentlyContinue) { Remove-PrinterPort -Name ${port} }`,
  ].join('; ');
}

function encodePs(script) {
  return Buffer.from(script, 'utf16le').toString('base64');
}

function run(cmd, args, { timeout = 60_000 } = {}) {
  return new Promise((resolve) => {
    let out = '';
    let err = '';
    let child;
    try {
      child = spawn(cmd, args, { windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
    } catch (e) {
      resolve({ code: -1, out: '', err: String(e?.message ?? e) });
      return;
    }
    const t = setTimeout(() => child.kill(), timeout);
    child.stdout.on('data', (d) => (out += d));
    child.stderr.on('data', (d) => (err += d));
    child.on('error', (e) => {
      clearTimeout(t);
      resolve({ code: -1, out, err: String(e?.message ?? e) });
    });
    child.on('close', (code) => {
      clearTimeout(t);
      resolve({ code: code ?? -1, out, err });
    });
  });
}

function powershell(script) {
  return run('powershell.exe', ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', encodePs(script)], { timeout: 120_000 });
}

/** Run a script elevated (UAC). Resolves with the exit code of the elevated process. */
function powershellElevated(script) {
  const inner = encodePs(script);
  const outer = [
    "$ErrorActionPreference = 'Stop'",
    `$p = Start-Process -FilePath 'powershell.exe' -Verb RunAs -Wait -PassThru -WindowStyle Hidden -ArgumentList @('-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-EncodedCommand','${inner}')`,
    'exit $p.ExitCode',
  ].join('; ');
  return powershell(outer);
}

function cupsPpdArgs() {
  if (process.platform === 'darwin') {
    const generic = '/System/Library/Frameworks/ApplicationServices.framework/Versions/A/Frameworks/PrintCore.framework/Resources/Generic.ppd';
    return fs.existsSync(generic) ? ['-P', generic] : ['-m', 'drv:///sample.drv/generic.ppd'];
  }
  return ['-m', 'drv:///sample.drv/generic.ppd'];
}

/**
 * @param {object} o
 * @param {string} o.spoolDir
 * @param {Electron.Dialog} o.dialog
 * @param {Electron.Clipboard} [o.clipboard]
 * @param {() => string} o.baseUrl                 the local engine
 * @param {(fileId: string, title: string) => void} o.openFileId
 * @param {() => Electron.BrowserWindow | undefined} o.parent
 * @param {{info: Function, warn: Function, error: Function}} o.log
 */
function createPrinter(o) {
  const { spoolDir, dialog, log } = o;
  const portPath = path.join(spoolDir, PORT_FILE);
  let watcher = null;
  const pending = new Map();
  const busy = new Set();

  const show = (type, message, detail, buttons) =>
    dialog.showMessageBox(o.parent() ?? undefined, { type, title: 'AM PDF Editor printer', message, detail, buttons: buttons ?? ['OK'], defaultId: 0, noLink: true }).catch(() => ({ response: -1 }));

  function ensureSpool() {
    fs.mkdirSync(spoolDir, { recursive: true });
    // CUPS writes as the lp user on Linux; it needs to be able to create the file.
    if (process.platform === 'linux') {
      try {
        fs.chmodSync(spoolDir, 0o1777);
      } catch {
        /* best effort */
      }
    }
  }

  async function installWindows() {
    const script = windowsInstallScript(portPath);
    let r = await powershell(script);
    if (r.code !== 0) {
      log.warn(`Printer install (user) failed: ${r.err.trim()}`);
      const { response } = await show(
        'warning',
        'Installing a printer needs administrator rights.',
        'Windows will ask for permission to add the "AM PDF Editor" printer. Nothing else on your system is changed.',
        ['Continue', 'Cancel'],
      );
      if (response !== 0) return false;
      r = await powershellElevated(script);
    }
    if (r.code !== 0) {
      await show('error', 'The AM PDF Editor printer could not be installed.', (r.err || r.out || `Exit code ${r.code}`).trim().slice(0, 1500));
      return false;
    }
    return true;
  }

  async function installCups() {
    const uri = `file://${portPath}`;
    const args = ['-p', CUPS_NAME, '-E', '-v', uri, ...cupsPpdArgs(), '-D', PRINTER_NAME, '-o', 'printer-is-shared=false'];
    const r = await run('lpadmin', args);
    if (r.code === 0) return true;
    log.warn(`lpadmin failed: ${r.err.trim()}`);
    const cmd = `sudo lpadmin ${args.map((a) => (/\s/.test(a) ? `'${a}'` : a)).join(' ')}`;
    const { response } = await show(
      'info',
      'Set up the AM PDF Editor printer in a terminal',
      [
        'CUPS did not let AM PDF Editor add the printer automatically.',
        r.err ? `\nCUPS said: ${r.err.trim().slice(0, 300)}\n` : '',
        'CUPS only prints to files when "FileDevice Yes" is set in cups-files.conf:',
        process.platform === 'darwin' ? '  /etc/cups/cups-files.conf' : '  /etc/cups/cups-files.conf (then: sudo systemctl restart cups)',
        '',
        'Then run:',
        `  ${cmd}`,
        '',
        `AM PDF Editor watches ${spoolDir} and opens every printed document.`,
      ].join('\n'),
      ['Copy command', 'Close'],
    );
    if (response === 0) o.clipboard?.writeText(cmd);
    return false;
  }

  async function install() {
    try {
      ensureSpool();
      const ok = process.platform === 'win32' ? await installWindows() : await installCups();
      if (!ok) return { ok: false };
      startWatching();
      await show('info', 'The "AM PDF Editor" printer is ready.', 'Print from any app and choose "AM PDF Editor": the document opens here as a PDF. Converting needs Ghostscript (Help > Optional components).');
      return { ok: true };
    } catch (err) {
      log.error('Printer install failed', err);
      await show('error', 'The AM PDF Editor printer could not be installed.', String(err?.message ?? err));
      return { ok: false };
    }
  }

  async function uninstall() {
    try {
      let r;
      if (process.platform === 'win32') {
        r = await powershell(windowsUninstallScript(portPath));
        if (r.code !== 0) r = await powershellElevated(windowsUninstallScript(portPath));
      } else {
        r = await run('lpadmin', ['-x', CUPS_NAME]);
      }
      if (r.code !== 0) {
        await show('error', 'The AM PDF Editor printer could not be removed.', (r.err || r.out || `Exit code ${r.code}`).trim().slice(0, 1500));
        return { ok: false };
      }
      stopWatching();
      await show('info', 'The "AM PDF Editor" printer was removed.');
      return { ok: true };
    } catch (err) {
      log.error('Printer uninstall failed', err);
      await show('error', 'The AM PDF Editor printer could not be removed.', String(err?.message ?? err));
      return { ok: false };
    }
  }

  // ---- spool watching ---------------------------------------------------------------------

  function waitStable(file) {
    if (pending.has(file) || busy.has(file)) return;
    let last = -1;
    let same = 0;
    const tick = () => {
      let size;
      try {
        size = fs.statSync(file).size;
      } catch {
        pending.delete(file);
        return;
      }
      if (size > 0 && size === last) same++;
      else same = 0;
      last = size;
      if (same >= STABLE_CHECKS) {
        pending.delete(file);
        void processFile(file);
        return;
      }
      pending.set(file, setTimeout(tick, POLL_MS));
    };
    pending.set(file, setTimeout(tick, POLL_MS));
  }

  async function processFile(file) {
    busy.add(file);
    // Move the job aside first so the printer port can write the next one.
    const job = path.join(spoolDir, `job-${Date.now()}-${Math.random().toString(36).slice(2, 8)}.ps`);
    try {
      try {
        fs.renameSync(file, job);
      } catch (err) {
        log.warn(`Could not take the print job ${file}`, err);
        return;
      }
      const size = fs.statSync(job).size;
      if (size > MAX_PS_BYTES) throw new Error(`The print job is too large (${Math.round(size / 1048576)} MB).`);
      const base = o.baseUrl();
      const bytes = await fs.promises.readFile(job);
      const form = new FormData();
      form.append('files', new Blob([bytes], { type: 'application/postscript' }), 'Printed document.ps');
      const up = await fetch(`${base}/api/files`, { method: 'POST', body: form });
      if (!up.ok) throw new Error(`Upload failed (HTTP ${up.status})`);
      const [stored] = await up.json();
      const res = await fetch(`${base}/api/create/postscript`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ file_id: stored.file_id, paper: 'auto' }),
      });
      if (res.status === 501) {
        const { response } = await show(
          'warning',
          'Ghostscript is needed to turn printed documents into PDFs.',
          'Install Ghostscript (free, from ghostscript.com), restart AM PDF Editor and print again. Help > Optional components shows whether AM PDF Editor finds it.',
          ['Get Ghostscript', 'Close'],
        );
        if (response === 0) o.openExternal?.('https://ghostscript.com/releases/gsdnld.html');
        return;
      }
      if (!res.ok) {
        let detail = `HTTP ${res.status}`;
        try {
          const b = await res.json();
          detail = typeof b.detail === 'string' ? b.detail : (b.detail?.message ?? detail);
        } catch {
          /* not JSON */
        }
        throw new Error(detail);
      }
      let out = await res.json();
      const deadline = Date.now() + 10 * 60_000;
      while (out && out.job_id && out.state !== 'done') {
        if (out.state === 'error') throw new Error(out.error || 'Conversion failed');
        if (Date.now() > deadline) throw new Error('Conversion timed out');
        await new Promise((r) => setTimeout(r, 600));
        out = await (await fetch(`${base}/api/jobs/${encodeURIComponent(out.job_id)}`)).json();
      }
      const pdf = (out.result ?? out).outputs?.[0];
      if (!pdf?.file_id) throw new Error('The conversion produced no PDF.');
      o.openFileId(pdf.file_id, 'Printed document.pdf');
    } catch (err) {
      log.error('Print job failed', err);
      await show('error', 'The printed document could not be opened.', String(err?.message ?? err));
    } finally {
      busy.delete(file);
      fs.promises.rm(job, { force: true }).catch(() => undefined);
    }
  }

  function scan() {
    let names = [];
    try {
      names = fs.readdirSync(spoolDir);
    } catch {
      return;
    }
    for (const n of names) {
      if (n === PORT_FILE || (/\.ps$/i.test(n) && !n.startsWith('job-'))) waitStable(path.join(spoolDir, n));
    }
  }

  function startWatching() {
    if (watcher) return;
    try {
      ensureSpool();
      watcher = fs.watch(spoolDir, { persistent: false }, (_event, name) => {
        if (!name) return scan();
        const n = String(name);
        if (n === PORT_FILE || (/\.ps$/i.test(n) && !n.startsWith('job-'))) waitStable(path.join(spoolDir, n));
      });
      watcher.on('error', (err) => {
        log.warn('Spool watcher error', err);
        stopWatching();
      });
      scan();
      log.info(`Watching ${spoolDir} for print jobs`);
    } catch (err) {
      log.warn('Could not watch the spool folder', err);
      watcher = null;
    }
  }

  function stopWatching() {
    try {
      watcher?.close();
    } catch {
      /* ignore */
    }
    watcher = null;
    for (const t of pending.values()) clearTimeout(t);
    pending.clear();
  }

  /** Watch only when a printer was installed before (spool folder exists). */
  function resume() {
    if (fs.existsSync(spoolDir)) startWatching();
  }

  return { install, uninstall, startWatching, stopWatching, resume, spoolDir, portPath };
}

module.exports = { createPrinter, windowsInstallScript, windowsUninstallScript, psQuote, PRINTER_NAME };
