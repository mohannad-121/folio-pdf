'use strict';
// "Sync library": push the desktop's local Document Library to a connected AM PDF Editor server.
//
// - Local documents the server has never seen are uploaded (POST /api/library/documents/upload).
// - Documents synced before whose local copy changed since are pushed as a new version
//   (POST /api/files, then POST /api/library/documents/{id}/versions).
// - When both sides changed since the last sync, nothing is overwritten: the local copy is
//   uploaded as a separate document named "<name> (conflict from this computer, <date>)".
// - Documents with identical bytes on both sides are just linked (no transfer).
// - Changes made only on the server are left alone (open them from the server library).
//
// The diff is pure (`diffLibraries`) and unit-tested in __tests__/sync.test.js; `createSync` does
// the HTTP work with an injected fetch, so nothing here depends on Electron.

const PAGE_SIZE = 200;
const MAX_PAGES = 500;

/** Strip a trailing extension: "a.b.pdf" -> ["a.b", ".pdf"]. */
function splitExt(name) {
  const m = /^(.*?)(\.[A-Za-z0-9]{1,8})?$/.exec(String(name || 'document'));
  return [m[1] || 'document', m[2] || ''];
}

function conflictName(name, date = new Date()) {
  const [stem, ext] = splitExt(name);
  const day = date.toISOString().slice(0, 10);
  return `${stem} (conflict from this computer, ${day})${ext}`.slice(0, 255);
}

/**
 * Decide what to do. `local` / `remote` are library documents ({id, name, sha256, trashed_at});
 * `state.docs` maps local id -> {remoteId, sha256} as of the last successful sync.
 * Returns a list of actions:
 *   {type:'upload', local}                         new on the server
 *   {type:'version', local, remote}                local is newer: push a version
 *   {type:'conflict', local, remote, name}         both changed: keep both (upload a copy)
 *   {type:'link', local, remote}                   same bytes already there: just remember it
 *   {type:'skip', local, remote, reason}           nothing to send
 */
function diffLibraries(local, remote, state = {}) {
  const known = (state && state.docs) || {};
  const byId = new Map();
  const bySha = new Map();
  for (const r of remote || []) {
    if (!r || r.trashed_at) continue;
    byId.set(r.id, r);
    if (r.sha256 && !bySha.has(r.sha256)) bySha.set(r.sha256, r);
  }
  const claimed = new Set();
  const actions = [];
  for (const l of local || []) {
    if (!l || l.trashed_at || !l.id) continue;
    const prev = known[l.id];
    const r = prev ? byId.get(prev.remoteId) : undefined;
    if (prev && r) {
      claimed.add(r.id);
      if (l.sha256 === r.sha256) {
        actions.push({ type: 'skip', local: l, remote: r, reason: 'same' });
        continue;
      }
      const localChanged = l.sha256 !== prev.sha256;
      const remoteChanged = r.sha256 !== prev.sha256;
      if (localChanged && !remoteChanged) actions.push({ type: 'version', local: l, remote: r });
      else if (localChanged && remoteChanged) actions.push({ type: 'conflict', local: l, remote: r, name: conflictName(l.name) });
      else actions.push({ type: 'skip', local: l, remote: r, reason: 'remote-newer' });
      continue;
    }
    // Never synced (or the server copy was deleted): link identical bytes, else upload.
    const same = l.sha256 ? bySha.get(l.sha256) : undefined;
    if (same && !claimed.has(same.id)) {
      claimed.add(same.id);
      actions.push({ type: 'link', local: l, remote: same });
    } else {
      actions.push({ type: 'upload', local: l });
    }
  }
  return actions;
}

function summarize(actions) {
  const out = { upload: 0, version: 0, conflict: 0, link: 0, skip: 0 };
  for (const a of actions) out[a.type] = (out[a.type] || 0) + 1;
  return out;
}

// ---- runner ---------------------------------------------------------------------------------

function trimSlash(u) {
  return String(u || '').replace(/\/+$/, '');
}

async function errorText(res) {
  try {
    const body = await res.json();
    const d = body && body.detail;
    if (typeof d === 'string') return d;
    if (d && typeof d.message === 'string') return d.message;
  } catch {
    /* not JSON */
  }
  return `HTTP ${res.status}`;
}

/**
 * @param {object} deps
 * @param {() => string} deps.localBase         e.g. http://127.0.0.1:47821
 * @param {() => ({url: string, token: string} | null)} deps.server
 * @param {() => object} deps.loadState          persisted {docs: {...}}
 * @param {(state: object) => void} deps.saveState
 * @param {typeof fetch} [deps.fetch]
 * @param {{info: Function, warn: Function}} [deps.log]
 * @param {(status: object) => void} [deps.onStatus]
 */
function createSync(deps) {
  const doFetch = deps.fetch || globalThis.fetch;
  const log = deps.log || { info() {}, warn() {} };
  let status = { state: 'idle', lastRun: null, lastResult: null, message: null, progress: null };
  let running = null;
  let timer = null;

  const setStatus = (patch) => {
    status = { ...status, ...patch };
    try {
      deps.onStatus?.(status);
    } catch {
      /* listener errors never break sync */
    }
  };

  async function call(base, path, init = {}, token) {
    const headers = new Headers(init.headers || {});
    if (token) headers.set('Authorization', `Bearer ${token}`);
    if (!headers.has('Accept')) headers.set('Accept', 'application/json');
    const res = await doFetch(`${base}${path}`, { ...init, headers, redirect: 'error', signal: AbortSignal.timeout(120_000) });
    if (!res.ok) throw new Error(`${path}: ${await errorText(res)}`);
    return res;
  }

  async function listAll(base, token) {
    const out = [];
    for (let page = 1; page <= MAX_PAGES; page++) {
      const res = await call(base, `/api/library/documents?page=${page}&page_size=${PAGE_SIZE}&sort=updated&order=asc`, {}, token);
      const body = await res.json();
      const items = Array.isArray(body.items) ? body.items : [];
      out.push(...items);
      if (items.length < PAGE_SIZE || out.length >= (body.total || 0)) break;
    }
    return out;
  }

  async function localBytes(base, doc) {
    const res = await call(base, `/api/library/documents/${encodeURIComponent(doc.id)}/download`, { headers: { Accept: '*/*' } });
    return new Blob([await res.arrayBuffer()], { type: doc.mime || 'application/octet-stream' });
  }

  async function uploadNew(server, blob, name) {
    const form = new FormData();
    form.append('file', blob, name);
    const res = await call(server.url, '/api/library/documents/upload', { method: 'POST', body: form }, server.token);
    return res.json();
  }

  async function pushVersion(server, remoteId, blob, name) {
    const form = new FormData();
    form.append('files', blob, name);
    const up = await call(server.url, '/api/files', { method: 'POST', body: form }, server.token);
    const [stored] = await up.json();
    const res = await call(
      server.url,
      `/api/library/documents/${encodeURIComponent(remoteId)}/versions`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ file_id: stored.file_id, note: 'Synced from AM PDF Editor desktop', source: 'save' }),
      },
      server.token,
    );
    return (await res.json()).document;
  }

  async function runOnce() {
    const server = deps.server();
    if (!server || !server.url) throw new Error('No AM PDF Editor server is connected.');
    const base = trimSlash(deps.localBase());
    const remote = { url: trimSlash(server.url), token: server.token };
    setStatus({ state: 'running', message: 'Comparing libraries', progress: 0 });
    const [localDocs, remoteDocs] = await Promise.all([listAll(base), listAll(remote.url, remote.token)]);
    const state = deps.loadState() || {};
    const docs = { ...state.docs };
    const actions = diffLibraries(localDocs, remoteDocs, state);
    const result = { ...summarize(actions), errors: [] };
    const work = actions.filter((a) => a.type !== 'skip');
    let done = 0;
    for (const a of actions) {
      const l = a.local;
      try {
        if (a.type === 'skip') {
          docs[l.id] = { remoteId: a.remote.id, sha256: a.reason === 'same' ? l.sha256 : docs[l.id]?.sha256 };
          continue;
        }
        setStatus({ message: `${a.type === 'version' ? 'Updating' : 'Uploading'} ${l.name}`, progress: work.length ? done / work.length : 1 });
        if (a.type === 'link') {
          docs[l.id] = { remoteId: a.remote.id, sha256: l.sha256 };
        } else if (a.type === 'upload') {
          const created = await uploadNew(remote, await localBytes(base, l), l.name);
          docs[l.id] = { remoteId: created.id, sha256: created.sha256 || l.sha256 };
        } else if (a.type === 'version') {
          const updated = await pushVersion(remote, a.remote.id, await localBytes(base, l), l.name);
          docs[l.id] = { remoteId: a.remote.id, sha256: (updated && updated.sha256) || l.sha256 };
        } else if (a.type === 'conflict') {
          // Keep both: the server copy stays, the local one is uploaded next to it. From now on the
          // local document follows the new copy.
          const created = await uploadNew(remote, await localBytes(base, l), a.name);
          docs[l.id] = { remoteId: created.id, sha256: created.sha256 || l.sha256 };
        }
        done++;
      } catch (err) {
        log.warn(`Sync: ${a.type} of ${l.name} failed`, err);
        result.errors.push({ id: l.id, name: l.name, action: a.type, message: String(err?.message ?? err) });
      }
    }
    // Forget mappings for local documents that no longer exist.
    const live = new Set(localDocs.map((d) => d.id));
    for (const id of Object.keys(docs)) if (!live.has(id)) delete docs[id];
    deps.saveState({ ...state, docs, lastSync: new Date().toISOString(), server: remote.url });
    return result;
  }

  async function run() {
    if (running) return running;
    running = (async () => {
      try {
        const result = await runOnce();
        const n = result.upload + result.version + result.conflict;
        const msg = result.errors.length
          ? `${result.errors.length} document(s) could not be synced`
          : n
            ? `Synced ${n} document(s)${result.conflict ? `, ${result.conflict} conflict copy(ies) kept` : ''}`
            : 'Everything is up to date';
        setStatus({ state: result.errors.length ? 'error' : 'idle', lastRun: new Date().toISOString(), lastResult: result, message: msg, progress: null });
        log.info(`Sync finished: ${JSON.stringify({ ...result, errors: result.errors.length })}`);
        return status;
      } catch (err) {
        log.warn('Sync failed', err);
        setStatus({ state: 'error', lastRun: new Date().toISOString(), message: String(err?.message ?? err), progress: null });
        return status;
      } finally {
        running = null;
      }
    })();
    return running;
  }

  /** Re-arm the periodic sync (minutes <= 0 turns it off). */
  function schedule(minutes) {
    if (timer) clearInterval(timer);
    timer = null;
    const m = Number(minutes);
    if (Number.isFinite(m) && m > 0) {
      timer = setInterval(() => {
        if (deps.server()) void run();
      }, Math.max(5, m) * 60_000);
      timer.unref?.();
    }
  }

  return {
    run,
    schedule,
    status: () => status,
    stop: () => schedule(0),
    reset: () => setStatus({ state: 'idle', lastRun: null, lastResult: null, message: null, progress: null }),
  };
}

/** Accept only http(s) server URLs without credentials; returns the normalised origin + path. */
function normalizeServerUrl(raw) {
  let u;
  try {
    u = new URL(String(raw || '').trim());
  } catch {
    throw new Error('Enter a valid URL, for example https://folio.example.com');
  }
  if (u.protocol !== 'http:' && u.protocol !== 'https:') throw new Error('Only http:// and https:// server URLs are supported.');
  if (u.username || u.password) throw new Error('Do not put a user name or password in the URL.');
  u.hash = '';
  u.search = '';
  return trimSlash(u.toString());
}

module.exports = { diffLibraries, summarize, conflictName, createSync, normalizeServerUrl };
