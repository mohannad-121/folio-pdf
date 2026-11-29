'use strict';
// Run: node --test desktop/src/__tests__/*.test.js
const test = require('node:test');
const assert = require('node:assert/strict');
const net = require('node:net');
const { DEFAULT_PORT, parsePort, portCandidates, pickPort, netListen } = require('../ports');

const busy = (code = 'EADDRINUSE') => Object.assign(new Error(code), { code });

test('parsePort accepts 1..65535 only', () => {
  assert.equal(parsePort('8080'), 8080);
  assert.equal(parsePort(47821), 47821);
  for (const bad of ['', '0', '65536', 'abc', '80.5', '-1', null, undefined]) assert.equal(parsePort(bad), null);
});

test('candidates: env, then config, then the default (deduplicated)', () => {
  assert.deepEqual(portCandidates({ env: { FOLIO_DESKTOP_PORT: '5000' }, config: { desktopPort: 6000 } }), [5000, 6000, DEFAULT_PORT]);
  assert.deepEqual(portCandidates({ env: {}, config: {} }), [DEFAULT_PORT]);
  assert.deepEqual(portCandidates({ env: { FOLIO_DESKTOP_PORT: String(DEFAULT_PORT) } }), [DEFAULT_PORT]);
});

test('two launches in a row get the same port', async () => {
  const listen = async (p) => p;
  const a = await pickPort({ listen });
  const b = await pickPort({ listen });
  assert.equal(a.port, DEFAULT_PORT);
  assert.equal(b.port, a.port);
  assert.equal(a.fallback, false);
});

test('a taken port falls through to the next candidate, then to a random port with a warning', async () => {
  const warnings = [];
  const taken = new Set([5000, DEFAULT_PORT]);
  const listen = async (p) => {
    if (p === 0) return 51234;
    if (taken.has(p)) throw busy();
    return p;
  };
  const next = await pickPort({ env: { FOLIO_DESKTOP_PORT: '5000' }, config: { desktopPort: 6000 }, listen, warn: (m) => warnings.push(m) });
  assert.deepEqual([next.port, next.fallback], [6000, false]);
  assert.equal(warnings.length, 0);

  const random = await pickPort({ env: { FOLIO_DESKTOP_PORT: '5000' }, listen, warn: (m) => warnings.push(m) });
  assert.deepEqual([random.port, random.fallback], [51234, true]);
  assert.equal(warnings.length, 1);
  assert.match(warnings[0], /re-registered/);
});

test('unexpected errors are not swallowed', async () => {
  await assert.rejects(pickPort({ listen: async () => Promise.reject(busy('EINVAL')) }), /EINVAL/);
});

test('netListen really detects a busy port', async () => {
  const holder = net.createServer();
  await new Promise((r) => holder.listen(0, '127.0.0.1', r));
  const port = holder.address().port;
  try {
    const listen = netListen(net);
    await assert.rejects(listen(port), (e) => e.code === 'EADDRINUSE' || e.code === 'EACCES');
    const res = await pickPort({ env: { FOLIO_DESKTOP_PORT: String(port) }, config: {}, listen: async (p) => (p === DEFAULT_PORT ? p : listen(p)) });
    assert.equal(res.port, DEFAULT_PORT);
    const free = await listen(0);
    assert.ok(free > 0);
  } finally {
    holder.close();
  }
});

// Windows-style paths built from parts so the backslashes are unambiguous.
const win = (...parts) => ['C:', ...parts].join(String.fromCharCode(92));

test('openPolicy only launches allowlisted passive types directly', () => {
  const { openPolicy } = require('../ports');
  assert.equal(openPolicy(win('Users', 'me', 'Downloads', 'report.pdf')), 'open');
  assert.equal(openPolicy('/home/me/photo.JPG'), 'open');
  for (const bad of ['payload.chm', 'x.url', 'x.cpl', 'x.msc', 'x.vbe', 'x.jse', 'x.psm1', 'x.appref-ms',
    'x.settingcontent-ms', 'x.library-ms', 'x.iso', 'x.img', 'x.vhd', 'x.xll', 'x.docm', 'x.xlsm', 'x.py', 'x.pyw', 'x.exe']) {
    assert.equal(openPolicy(win('tmp', bad)), 'warn', bad);
  }
  assert.equal(openPolicy(win('tmp', 'data.xyz')), 'confirm');
  assert.equal(openPolicy(win('tmp', 'noext')), 'confirm');
});

test('effectiveExtension ignores trailing dots, spaces and stream suffixes', () => {
  const { effectiveExtension, openPolicy } = require('../ports');
  assert.equal(effectiveExtension(win('tmp', 'evil.exe.')), '.exe');
  assert.equal(effectiveExtension(win('tmp', 'evil.exe . .')), '.exe');
  assert.equal(effectiveExtension(win('tmp', 'evil.exe:stream')), '.exe');
  assert.equal(effectiveExtension('/tmp/.bashrc'), '');
  assert.equal(openPolicy(win('tmp', 'evil.pdf.exe')), 'warn');
});

