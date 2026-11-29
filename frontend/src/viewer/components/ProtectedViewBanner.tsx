/**
 * Protected View and AM PDF Editor policy checks for the viewer.
 *
 * - checkDocumentSecurity() asks the server what active content a file carries (JavaScript,
 *   Launch actions, embedded files), where it came from, and, when an AM PDF Editor-managed security policy
 *   protected it, whether this reader may open it (/api/policies/documents/{id}/status).
 * - <ProtectedViewBanner/> tells the reader what was blocked in a document from the internet, an
 *   attachment or a share link, links to Sanitize, and offers "Trust this document".
 * - <PolicyBlockedScreen/> and <ReadOnlyBanner/> show the policy verdict.
 */
import { Ban, Clock, FileLock2, Lock, ShieldAlert, ShieldCheck, ShieldOff, X } from 'lucide-react'
import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { ApiError, apiFetch, getJson } from '../../lib/api'
import type { FileProvenance } from '../shell'
import type { SecurityPrefs } from '../prefs'
import { btnCls, btnPrimaryCls, Spinner } from './ui'
import { translate, useT } from '../../lib/i18n'

export interface ActiveContent {
  javascript: number
  launch: number
  submit_form: number
  import_data: number
  rich_media: number
  remote_goto: number
  embedded_files: number
  has_active_content: boolean
  policy: { doc_id: string; policy_id: string } | null
  origin: { origin: FileProvenance['source']; detail: string } | null
}

export interface PolicyGate {
  state: 'ok' | 'expired' | 'revoked' | 'forbidden' | 'unverified'
  read_only: boolean
  message: string
  expires_at?: string | null
  policy?: string | null
}

export interface DocumentSecurity {
  active: ActiveContent | null
  gate: PolicyGate | null
}

/** Active content + policy verdict. A network failure of the policy check fails closed. */
export async function checkDocumentSecurity(fileId: string, password?: string): Promise<DocumentSecurity> {
  let active: ActiveContent | null = null
  try {
    if (password) {
      // The open password travels in a header, never in the URL (logs, history).
      const res = await apiFetch(`/api/files/${fileId}/active-content`, { headers: { Accept: 'application/json', 'X-PDF-Password': password } })
      if (!res.ok) throw new Error(translate('viewer.protectedViewBanner.httpStatus', { status: res.status }))
      active = (await res.json()) as ActiveContent
    } else {
      active = await getJson<ActiveContent>(`/api/files/${fileId}/active-content`)
    }
  } catch {
    // An older server without the endpoint: no Protected View details, open normally.
    return { active: null, gate: null }
  }
  const docId = active.policy?.doc_id
  if (!docId || !/^[0-9a-f]{32}$/.test(docId)) return { active, gate: null }
  try {
    const gate = await getJson<PolicyGate>(`/api/policies/documents/${docId}/status`)
    return { active, gate }
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) {
      // Issued by another AM PDF Editor server: this one cannot check it.
      return { active, gate: null }
    }
    const busy = e instanceof ApiError && e.status === 429
    return {
      active,
      gate: {
        state: 'unverified',
        read_only: true,
        message: busy ? translate('viewer.protectedViewBanner.tooManyDocumentChecksRight') : translate('viewer.protectedViewBanner.theSecurityPolicyServerCould'),
      },
    }
  }
}

const RISKY_DOWNLOAD_DIR = /[\\/](downloads|temp|tmp|inetcache|content\.outlook|temporary internet files)[\\/]/i

function inFolder(path: string, folder: string): boolean {
  const norm = (p: string) => p.replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase()
  const p = norm(path)
  const f = norm(folder)
  return !!f && (p === f || p.startsWith(`${f}/`))
}

/** Where the document came from, if that warrants Protected View (null = trusted location). */
export function protectedSource(opts: { provenance?: FileProvenance; serverOrigin?: ActiveContent['origin']; library?: boolean; fingerprint?: string | null; prefs: SecurityPrefs }): FileProvenance['source'] | null {
  const { provenance, serverOrigin, library, fingerprint, prefs } = opts
  if (library || provenance?.source === 'library') return null
  if (fingerprint && prefs.trustedDocs.includes(fingerprint)) return null
  if (provenance?.source === 'desktop') {
    const path = provenance.path ?? ''
    if (prefs.trustedFolders.some((f) => inFolder(path, f))) return null
    return RISKY_DOWNLOAD_DIR.test(path) ? 'internet' : null
  }
  const source = provenance?.source ?? serverOrigin?.origin ?? null
  return source === 'internet' || source === 'attachment' || source === 'share' ? source : null
}

const SOURCE_TEXT: Record<string, string> = {
  get internet() { return translate('viewer.protectedViewBanner.thisFileCameFromThe') },
  get attachment() { return translate('viewer.protectedViewBanner.thisFileWasAttachedTo') },
  get share() { return translate('viewer.protectedViewBanner.thisFileCameFromA') },
}

export function ProtectedViewBanner({ fileId, source, active, onTrust, onDismiss, onSettings }: { fileId: string; source: string; active: ActiveContent; onTrust: () => void; onDismiss: () => void; onSettings?: () => void }) {
  const t = useT()
  const blocked: { icon: ReactNode; text: string }[] = []
  if (active.javascript) blocked.push({ icon: <ShieldOff size={13} />, text: t('viewer.protectedViewBanner.javascriptJavascriptWasNotRun', { javascript: active.javascript }) })
  if (active.launch) blocked.push({ icon: <Ban size={13} />, text: t('viewer.protectedViewBanner.launchActionValueThatStart', { launch: active.launch, value: active.launch === 1 ? '' : 's' }) })
  if (active.embedded_files) blocked.push({ icon: <FileLock2 size={13} />, text: t('viewer.protectedViewBanner.embeddedFilesEmbeddedFileValue', { embedded_files: active.embedded_files, value: active.embedded_files === 1 ? '' : 's' }) })
  if (active.submit_form || active.import_data) blocked.push({ icon: <Ban size={13} />, text: t('viewer.protectedViewBanner.formSubmissionAndDataImport') })
  return (
    <div role="region" aria-label={t('viewer.protectedViewBanner.protectedView')} className="flex flex-wrap items-start gap-x-3 gap-y-1.5 border-b border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-950 dark:border-amber-900/60 dark:bg-amber-950/40 dark:text-amber-100">
      <ShieldAlert size={16} className="mt-0.5 shrink-0 text-amber-600 dark:text-amber-400" />
      <div className="min-w-0 flex-1">
        <p className="font-semibold">
          {t('viewer.protectedViewBanner.protectedView')} <span className="font-normal">{t('viewer.protectedViewBanner.valueActiveContentThatCould', { value: SOURCE_TEXT[source] ?? '' })}</span>
        </p>
        {blocked.length > 0 && (
          <ul className="mt-1 flex flex-wrap gap-x-4 gap-y-0.5 text-amber-900/90 dark:text-amber-200/90">
            {blocked.map((b) => (
              <li key={b.text} className="flex items-center gap-1">
                {b.icon} {b.text}
              </li>
            ))}
          </ul>
        )}
      </div>
      <div className="flex shrink-0 flex-wrap items-center gap-1.5">
        {onSettings && (
          <button type="button" onClick={onSettings} className="rounded-md px-2 py-1 font-medium underline-offset-2 hover:underline">
            {t('viewer.protectedViewBanner.trustManager')}
          </button>
        )}
        <Link to={`/tools/sanitize?file=${fileId}`} className="rounded-md border border-amber-300 bg-white/70 px-2 py-1 font-medium hover:bg-white dark:border-amber-800 dark:bg-amber-900/30 dark:hover:bg-amber-900/60">
          {t('viewer.protectedViewBanner.sanitizeACopy')}
        </Link>
        <button type="button" onClick={onTrust} className="inline-flex items-center gap-1 rounded-md bg-amber-600 px-2 py-1 font-medium text-white hover:bg-amber-700">
          <ShieldCheck size={13} /> {t('viewer.protectedViewBanner.trustThisDocument')}
        </button>
        <button type="button" onClick={onDismiss} aria-label={t('common.dismiss')} title={t('common.dismiss')} className="grid size-6 place-items-center rounded-md text-amber-700 hover:bg-amber-100 dark:text-amber-300 dark:hover:bg-amber-900/50">
          <X size={14} />
        </button>
      </div>
    </div>
  )
}

const GATE_TITLE: Record<PolicyGate['state'], string> = {
  get ok() { return translate('viewer.protectedViewBanner.protectedDocument') },
  get expired() { return translate('viewer.protectedViewBanner.thisDocumentHasExpired') },
  get revoked() { return translate('viewer.protectedViewBanner.accessToThisDocumentWas') },
  get forbidden() { return translate('viewer.protectedViewBanner.thisDocumentWasNotIssued') },
  get unverified() { return translate('viewer.protectedViewBanner.thisDocumentCouldNotBe') },
}

export function PolicyBlockedScreen({ gate, onRetry, onClose, retrying }: { gate: PolicyGate; onRetry: () => void; onClose: () => void; retrying?: boolean }) {
  const t = useT()
  const icon = gate.state === 'expired' ? <Clock size={30} /> : gate.state === 'revoked' ? <Ban size={30} /> : <Lock size={30} />
  return (
    <div className="flex h-full items-center justify-center p-8">
      <div role="alert" className="flex w-full max-w-md flex-col items-center gap-3 rounded-2xl border border-neutral-200 bg-white p-8 text-center shadow-lg dark:border-neutral-700 dark:bg-neutral-900">
        <span className="grid size-14 place-items-center rounded-full bg-red-50 text-red-600 dark:bg-red-950/50 dark:text-red-400">{icon}</span>
        <h1 className="text-lg font-semibold">{GATE_TITLE[gate.state]}</h1>
        <p className="text-sm text-neutral-600 dark:text-neutral-300">{gate.message || t('viewer.protectedViewBanner.theSecurityPolicyOnThis')}</p>
        {gate.policy && <p className="text-xs text-neutral-500">{t('viewer.protectedViewBanner.policyPolicy', { policy: gate.policy })}</p>}
        <p className="text-[11px] text-neutral-400">{t('viewer.protectedViewBanner.folioChecksThisPolicyEvery')}</p>
        <div className="mt-1 flex gap-2">
          <button type="button" className={btnCls} onClick={onClose}>
            {t('viewer.protectedViewBanner.closeTab')}
          </button>
          <button type="button" className={btnPrimaryCls} onClick={onRetry} disabled={retrying}>
            {retrying ? <Spinner /> : null} {t('viewer.protectedViewBanner.checkAgain')}
          </button>
        </div>
      </div>
    </div>
  )
}

export function ReadOnlyBanner({ gate }: { gate: PolicyGate }) {
  const t = useT()
  const text = gate.state === 'expired' ? gate.message || t('viewer.protectedViewBanner.thisDocumentExpiredAndCan') : t('viewer.protectedViewBanner.itsSecurityPolicyAllowsViewing')
  return (
    <div role="status" className="flex h-8 items-center gap-2 border-b border-sky-200 bg-sky-50 px-3 text-xs text-sky-900 dark:border-sky-900/60 dark:bg-sky-950/40 dark:text-sky-100">
      <Lock size={13} className="shrink-0" />
      <span className="truncate">
        <strong className="font-semibold">{t('viewer.protectedViewBanner.readOnly')}</strong> {text}
        {gate.expires_at && gate.state === 'ok' ? t('viewer.protectedViewBanner.expiresValue', { value: new Date(gate.expires_at).toLocaleString() }) : ''}
      </span>
    </div>
  )
}
