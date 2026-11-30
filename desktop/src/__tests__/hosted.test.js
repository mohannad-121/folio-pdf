'use strict';
// Run: node --test desktop/src/__tests__/*.test.js
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { resolveHosted } = require('../hosted');

const FULL = {
  entitlementUrl: 'https://api.example.com/',
  webUrl: 'https://www.example.com',
  supabaseUrl: 'https://abc.supabase.co',
  supabasePublishableKey: 'sb_publishable_123',
  entitlementPublicKey: 'MCowBQYDK2VwAyEA',
};

test('plans stay off until everything is configured (self-built copies keep today\'s behaviour)', () => {
  const r = resolveHosted({ env: {}, config: { entitlementUrl: 'https://api.example.com' } });
  assert.equal(r.enabled, false);
  assert.match(r.reason, /entitlementPublicKey/);
  assert.deepEqual(r.env, { FOLIO_ENTITLEMENT_URL: '' });
  assert.equal(r.env.FOLIO_BILLING_ENABLED, undefined);
});

test('complete config turns plans on with public values only', () => {
  const r = resolveHosted({ env: {}, config: FULL });
  assert.equal(r.enabled, true);
  assert.equal(r.env.FOLIO_BILLING_ENABLED, 'true');
  assert.equal(r.env.FOLIO_ENTITLEMENT_URL, 'https://api.example.com');
  assert.equal(r.env.FOLIO_HOSTED_WEB_URL, 'https://www.example.com');
  assert.equal(r.env.FOLIO_SUPABASE_PUBLISHABLE_KEY, 'sb_publishable_123');
  assert.equal(r.env.FOLIO_SUPABASE_SECRET_KEY, '');
  assert.equal(r.env.FOLIO_ENTITLEMENT_SIGNING_KEY, '');
});

test('environment variables override the file; =off disables', () => {
  const r = resolveHosted({ env: { FOLIO_ENTITLEMENT_URL: 'https://self.example.org' }, config: FULL });
  assert.equal(r.env.FOLIO_ENTITLEMENT_URL, 'https://self.example.org');
  const off = resolveHosted({ env: { FOLIO_ENTITLEMENT_URL: 'off' }, config: FULL });
  assert.equal(off.enabled, false);
});

test('a secret Supabase key or a non-http URL is refused', () => {
  assert.equal(resolveHosted({ env: {}, config: { ...FULL, supabasePublishableKey: 'sb_secret_x' } }).enabled, false);
  assert.equal(resolveHosted({ env: {}, config: { ...FULL, entitlementUrl: 'file:///etc' } }).enabled, false);
});

test('the shipped hosted-config.json parses and contains no secrets', () => {
  const file = path.join(__dirname, '..', 'hosted-config.json');
  const cfg = require(file);
  for (const v of Object.values(cfg)) assert.doesNotMatch(String(v), /sb_secret_|PRIVATE KEY/);
  assert.equal(typeof resolveHosted({ env: {}, file }).enabled, 'boolean');
});
