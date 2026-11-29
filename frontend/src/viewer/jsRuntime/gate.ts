/**
 * Whether document JavaScript may run, from the viewer's security preferences
 * (viewer/prefs.ts `SecurityPrefs`, held by the shell store and edited in the trust settings):
 *
 *   documentJavaScript: 'off' | 'trusted' | 'on'   (default 'off')
 *   formAutocomplete: boolean                      (default true)
 *   trustedDocs: string[]                          (fingerprints of documents the reader trusts)
 *
 * 'trusted' runs scripts only for documents in trustedDocs. Anything malformed falls back to
 * the defaults (scripts off), so nothing runs by accident.
 */
import type { SecurityPrefs } from '../prefs'
import { useShell } from '../shell'

export type DocumentJavaScript = 'off' | 'trusted' | 'on'

export interface JsPrefs {
  documentJavaScript: DocumentJavaScript
  formAutocomplete: boolean
  trustedDocuments: string[]
}

const DEFAULTS: JsPrefs = { documentJavaScript: 'off', formAutocomplete: true, trustedDocuments: [] }

function normalise(sec: Partial<SecurityPrefs> | null | undefined): JsPrefs {
  if (!sec || typeof sec !== 'object') return DEFAULTS
  const dj = sec.documentJavaScript
  return {
    documentJavaScript: dj === 'on' || dj === 'trusted' ? dj : 'off',
    formAutocomplete: sec.formAutocomplete !== false,
    trustedDocuments: Array.isArray(sec.trustedDocs) ? sec.trustedDocs.filter((x): x is string => typeof x === 'string') : [],
  }
}

/** Reactive JavaScript preferences. */
export function useJsPrefs(): JsPrefs {
  return normalise(useShell((s) => s.security))
}

/** Non-reactive read (event handlers). */
export function readJsPrefs(): JsPrefs {
  return normalise(useShell.getState().security)
}

export function isTrusted(p: JsPrefs, ids: (string | null | undefined)[]): boolean {
  return ids.some((id) => !!id && p.trustedDocuments.includes(id))
}

/** May this document's JavaScript run? */
export function jsAllowed(p: JsPrefs, ids: (string | null | undefined)[]): boolean {
  return p.documentJavaScript === 'on' || (p.documentJavaScript === 'trusted' && isTrusted(p, ids))
}
