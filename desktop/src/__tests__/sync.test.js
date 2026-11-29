'use strict';
// Run: node --test desktop/src/__tests__/*.test.js
const test = require('node:test');
const assert = require('node:assert/strict');
const { diffLibraries, conflictName, createSync, normalizeServerUrl } = require('../sync');

const doc = (id, sha, extra = {}) => ({ id, name: `${id}.pdf`, sha256: sha, trashed_at: null, mime: 'application/pdf', ...extra });
const types = (actions) => actions.map((a) => [a.type, a.local.id, a.remote?.id ?? null]);

test('new local documents are uploaded; identical ones are linked', () => {
  const actions = diffLibraries([doc('a', 'h1'), doc('b', 'h2')], [doc('r1', 'h2')], {});
  assert.deepEqual(types(actions), [
    ['upload', 'a', null],
    ['link', 'b', 'r1'],
  ]);
});

test('a newer local version is pushed as a version', () => {
  const state = { docs: { a: { remoteId: 'r1', sha256: 'old' } } };
  const actions = diffLibraries([doc('a', 'new')], [doc('r1', 'old')], state);
  assert.deepEqual(types(actions), [['version', 'a', 'r1']]);
});

test('conflicts keep both copies', () => {
  const state = { docs: { a: { remoteId: 'r1', sha256: 'base' } } };
  const [a] = diffLibraries([doc('a', 'mine')], [doc('r1', 'theirs')], state);
  assert.equal(a.type, 'conflict');
  assert.match(a.name, /^a \(conflict from this computer, \d{4}-\d{2}-\d{2}\)\.pdf$/);
});

test('unchanged, remote-only changes and trashed documents send nothing', () => {
  const state = { docs: { a: { remoteId: 'r1', sha256: 'h' }, b: { remoteId: 'r2', sha256: 'h2' } } };
  const actions = diffLibraries([doc('a', 'h'), doc('b', 'h2'), doc('t', 'x', { trashed_at: '2026-01-01' })], [doc('r1', 'h'), doc('r2', 'changed')], state);
  assert.deepEqual(
    actions.map((x) => [x.type, x.reason]),
    [
      ['skip', 'same'],
      ['skip', 'remote-newer'],
    ],
  );
});

test('a deleted server copy is uploaded again; one remote copy links one local doc', () => {
  const state = { docs: { a: { remoteId: 'gone', sha256: 'h' } } };
  assert.deepEqual(types(diffLibraries([doc('a', 'h')], [], state)), [['upload', 'a', null]]);
  assert.deepEqual(types(diffLibraries([doc('a', 'h'), doc('b', 'h')], [doc('r', 'h')], {})), [
    ['link', 'a', 'r'],
    ['upload', 'b', null],
  ]);
});

test('conflictName keeps the extension', () => {
  assert.equal(conflictName('Report.final.pdf', new Date('2026-03-04T10:00:00Z')), 'Report.final (conflict from this computer, 2026-03-04).pdf');
  assert.equal(conflictName('notes', new Date('2026-03-04T10:00:00Z')), 'notes (conflict from this computer, 2026-03-04)');
});

test('normalizeServerUrl rejects non-http(s) and credentials', () => {
  assert.equal(normalizeServerUrl(' https://folio.example.com/ '), 'https://folio.example.com');
  assert.equal(normalizeServerUrl('http://10.0.0.2:8000/folio/?x=1#y'), 'http://10.0.0.2:8000/folio');
  for (const bad of ['file:///etc/passwd', 'javascript:alert(1)', 'ftp://x', 'https://u:p@host', 'not a url']) {
    assert.throws(() => normalizeServerUrl(bad));
  }
});

test('createSync uploads, versions and remembers mappings', async () => {
  const calls = [];
  let saved = null;
  const local = [doc('a', 'h-a'), doc('b', 'h-b2')];
  const remote = [doc('r-b', 'h-b1')];
  const json = (body) => new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
  const fakeFetch = async (url, init = {}) => {
    const u = new URL(url);
    calls.push([init.method || 'GET', u.origin, u.pathname, init.headers.get('Authorization')]);
    if (u.pathname === '/api/library/documents') return json({ items: u.origin.includes('local') ? local : remote, total: 1 });
    if (u.pathname.endsWith('/download')) return new Response(new Uint8Array([37, 80, 68, 70]));
    if (u.pathname === '/api/library/documents/upload') return json({ id: 'r-a', sha256: 'h-a' });
    if (u.pathname === '/api/files') return json([{ file_id: 'f'.repeat(32) }]);
    if (u.pathname === '/api/library/documents/r-b/versions') return json({ document: { id: 'r-b', sha256: 'h-b2' } });
    return new Response('nope', { status: 404 });
  };
  const sync = createSync({
    localBase: () => 'http://local.test',
    server: () => ({ url: 'https://remote.test/', token: 'tok' }),
    loadState: () => ({ docs: { b: { remoteId: 'r-b', sha256: 'h-b1' } } }),
    saveState: (s) => {
      saved = s;
    },
    fetch: fakeFetch,
  });
  const status = await sync.run();
  assert.equal(status.state, 'idle', status.message);
  assert.equal(status.lastResult.upload, 1);
  assert.equal(status.lastResult.version, 1);
  assert.deepEqual(saved.docs, { a: { remoteId: 'r-a', sha256: 'h-a' }, b: { remoteId: 'r-b', sha256: 'h-b2' } });
  // The token only goes to the server, never to the local engine.
  for (const [, origin, , auth] of calls) assert.equal(auth, origin === 'https://remote.test' ? 'Bearer tok' : null);
});

test('createSync reports a missing server without throwing', async () => {
  const sync = createSync({ localBase: () => 'http://x', server: () => null, loadState: () => ({}), saveState: () => {} });
  const status = await sync.run();
  assert.equal(status.state, 'error');
  assert.match(status.message, /No AM PDF Editor server/);
});
