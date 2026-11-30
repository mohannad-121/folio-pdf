'use strict';
// Paid plans in the desktop app: which hosted AM PDF Editor service the local engine asks for the
// signed-in account's plan (backend/app/desktop_plan.py).
//
// Values come from environment variables first, then src/hosted-config.json (shipped inside the
// app). Every value is PUBLIC: the hosted API and website URLs, the Supabase project URL and its
// publishable key (the browser sees those anyway), and the Ed25519 PUBLIC key that verifies plans.
// Never put the Supabase secret key or the entitlement signing (private) key here.
//
// Plans are on only when all of entitlementUrl, entitlementPublicKey, supabaseUrl and
// supabasePublishableKey are set. Otherwise the engine starts exactly as before (billing off,
// everything unlocked, no accounts), which is what self-built / open-source copies get.
// FOLIO_ENTITLEMENT_URL=off forces that.

const fs = require('node:fs');
const path = require('node:path');

const DEFAULT_FILE = path.join(__dirname, 'hosted-config.json');
// Plans off: make sure a stray FOLIO_ENTITLEMENT_URL in the environment cannot half-enable them.
const OFF_ENV = Object.freeze({ FOLIO_ENTITLEMENT_URL: '' });

const FIELDS = {
  entitlementUrl: 'FOLIO_ENTITLEMENT_URL',
  entitlementPublicKey: 'FOLIO_ENTITLEMENT_PUBLIC_KEY',
  webUrl: 'FOLIO_HOSTED_WEB_URL',
  supabaseUrl: 'FOLIO_SUPABASE_URL',
  supabasePublishableKey: 'FOLIO_SUPABASE_PUBLISHABLE_KEY',
};

function readConfigFile(file) {
  try {
    const data = JSON.parse(fs.readFileSync(file, 'utf8'));
    return data && typeof data === 'object' ? data : {};
  } catch {
    return {};
  }
}

function httpUrl(value) {
  try {
    const u = new URL(value);
    return u.protocol === 'https:' || u.protocol === 'http:' ? value.replace(/\/+$/, '') : '';
  } catch {
    return '';
  }
}

/**
 * Resolve the hosted settings. Returns `{ enabled, reason, env }` where `env` holds the FOLIO_*
 * variables to pass to the engine (empty when plans are off).
 */
function resolveHosted({ env = process.env, file = DEFAULT_FILE, config } = {}) {
  const fromFile = config ?? readConfigFile(file);
  const pick = (key) => {
    const v = env[FIELDS[key]];
    return String(v !== undefined && v !== '' ? v : (fromFile[key] ?? '')).trim();
  };
  const values = Object.fromEntries(Object.keys(FIELDS).map((k) => [k, pick(k)]));
  if (/^(off|0|false|none)$/i.test(values.entitlementUrl)) return { enabled: false, reason: 'turned off (FOLIO_ENTITLEMENT_URL=off)', env: OFF_ENV };
  values.entitlementUrl = httpUrl(values.entitlementUrl);
  values.supabaseUrl = httpUrl(values.supabaseUrl);
  values.webUrl = httpUrl(values.webUrl);
  const missing = ['entitlementUrl', 'entitlementPublicKey', 'supabaseUrl', 'supabasePublishableKey'].filter((k) => !values[k]);
  if (missing.length) return { enabled: false, reason: `not configured (missing ${missing.join(', ')})`, env: OFF_ENV };
  if (/^sb_secret_/i.test(values.supabasePublishableKey)) {
    return { enabled: false, reason: 'supabasePublishableKey is a SECRET key; refusing to use it', env: OFF_ENV };
  }
  return {
    enabled: true,
    reason: `plans from ${values.entitlementUrl}`,
    env: {
      FOLIO_BILLING_ENABLED: 'true',
      FOLIO_ENTITLEMENT_URL: values.entitlementUrl,
      FOLIO_ENTITLEMENT_PUBLIC_KEY: values.entitlementPublicKey,
      FOLIO_HOSTED_WEB_URL: values.webUrl,
      FOLIO_SUPABASE_URL: values.supabaseUrl,
      FOLIO_SUPABASE_PUBLISHABLE_KEY: values.supabasePublishableKey,
      // The engine never needs (and must never get) these.
      FOLIO_SUPABASE_SECRET_KEY: '',
      FOLIO_ENTITLEMENT_SIGNING_KEY: '',
    },
  };
}

module.exports = { resolveHosted, FIELDS };
