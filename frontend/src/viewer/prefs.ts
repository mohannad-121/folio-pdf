/**
 * Per-user viewer preferences, remembered in localStorage (behind try/catch: a private window
 * or blocked storage just means nothing is remembered). Pure helpers; the shell store uses them.
 */

export function loadPref<T>(key: string, fallback: T): T {
  try {
    const raw = localStorage.getItem(key)
    if (!raw) return fallback
    const parsed = JSON.parse(raw) as unknown
    if (parsed && typeof parsed === 'object' && fallback && typeof fallback === 'object' && !Array.isArray(fallback)) {
      return { ...(fallback as object), ...(parsed as object) } as T
    }
    return parsed as T
  } catch {
    return fallback
  }
}

export function savePref(key: string, value: unknown): void {
  try {
    localStorage.setItem(key, JSON.stringify(value))
  } catch {
    // storage unavailable: the preference simply isn't remembered
  }
}

export function loadSession<T>(key: string, fallback: T): T {
  try {
    const raw = sessionStorage.getItem(key)
    return raw ? (JSON.parse(raw) as T) : fallback
  } catch {
    return fallback
  }
}

export function saveSession(key: string, value: unknown): void {
  try {
    sessionStorage.setItem(key, JSON.stringify(value))
  } catch {
    // ignore
  }
}

/** True when the OS asks for reduced motion (checked at call time so changes are honoured). */
export function prefersReducedMotion(): boolean {
  return typeof window !== 'undefined' && !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
}

// ---- security and trust ------------------------------------------------------------------------

/** What to do when the reader opens or saves an attachment of a given type. */
export type AttachmentTrust = 'allow' | 'ask' | 'never'
/** Web sites links in documents may open without asking ('allow') or never ('block'). */
export type HostTrust = 'allow' | 'block'
/** Document JavaScript: never run, run only in trusted documents, or always (the forms unit reads this). */
export type DocumentJavaScript = 'off' | 'trusted' | 'on'

export interface SecurityPrefs {
  /** Keyed by lower-case extension with the dot (".exe"). */
  attachmentTrust: Record<string, AttachmentTrust>
  /** Keyed by lower-case host name ("example.com"). */
  trustedHosts: Record<string, HostTrust>
  /** Desktop folders whose documents open without Protected View (absolute paths). */
  trustedFolders: string[]
  /** Document fingerprints the reader chose to trust ("Trust this document"). */
  trustedDocs: string[]
  documentJavaScript: DocumentJavaScript
  formAutocomplete: boolean
}

export const RISKY_EXTENSIONS = ['.exe', '.js', '.vbs', '.bat', '.cmd', '.ps1', '.html', '.hta', '.svg', '.lnk', '.scr', '.jar', '.msi'] as const

export const DEFAULT_SECURITY_PREFS: SecurityPrefs = {
  attachmentTrust: Object.fromEntries(RISKY_EXTENSIONS.map((e) => [e, 'ask' as AttachmentTrust])),
  trustedHosts: {},
  trustedFolders: [],
  trustedDocs: [],
  documentJavaScript: 'off',
  formAutocomplete: true,
}

export const SECURITY_KEY = 'folio.viewer.security'

const TRUST_VALUES = new Set(['allow', 'ask', 'never'])
const HOST_VALUES = new Set(['allow', 'block'])

/** Read the stored security preferences, dropping anything malformed (storage is user-editable). */
export function loadSecurityPrefs(): SecurityPrefs {
  const raw = loadPref<Partial<SecurityPrefs>>(SECURITY_KEY, {})
  const out: SecurityPrefs = { ...DEFAULT_SECURITY_PREFS, attachmentTrust: { ...DEFAULT_SECURITY_PREFS.attachmentTrust } }
  if (raw.attachmentTrust && typeof raw.attachmentTrust === 'object') {
    for (const [k, v] of Object.entries(raw.attachmentTrust)) if (/^\.[a-z0-9]{1,12}$/.test(k) && TRUST_VALUES.has(v)) out.attachmentTrust[k] = v
  }
  if (raw.trustedHosts && typeof raw.trustedHosts === 'object') {
    out.trustedHosts = {}
    for (const [k, v] of Object.entries(raw.trustedHosts)) if (/^[a-z0-9.:[\]-]{1,253}$/.test(k) && HOST_VALUES.has(v)) out.trustedHosts[k] = v
  }
  if (Array.isArray(raw.trustedFolders)) out.trustedFolders = raw.trustedFolders.filter((f): f is string => typeof f === 'string' && f.length > 0 && f.length < 1024).slice(0, 100)
  if (Array.isArray(raw.trustedDocs)) out.trustedDocs = raw.trustedDocs.filter((f): f is string => typeof f === 'string' && f.length < 200).slice(-500)
  if (raw.documentJavaScript === 'off' || raw.documentJavaScript === 'trusted' || raw.documentJavaScript === 'on') out.documentJavaScript = raw.documentJavaScript
  if (typeof raw.formAutocomplete === 'boolean') out.formAutocomplete = raw.formAutocomplete
  return out
}

/** Lower-case extension with the dot, or '' ("Report.PDF" -> ".pdf"). */
export function extensionOf(name: string): string {
  const m = /\.([A-Za-z0-9]{1,12})$/.exec(name.trim())
  return m ? `.${m[1].toLowerCase()}` : ''
}

/** Trust setting for an attachment: its stored rule, else 'ask' when the server flagged it risky. */
export function attachmentTrustFor(prefs: SecurityPrefs, name: string, risky = false): AttachmentTrust {
  const rule = prefs.attachmentTrust[extensionOf(name)]
  if (rule) return rule
  return risky ? 'ask' : 'allow'
}
