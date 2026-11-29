/** Constants and helpers shared by the security-policy and redaction-code pages. */
import type { CSSProperties } from 'react'
import { ApiError, downloadUrl, formatBytes, type FileOut } from '../../../lib/api'
import { categoryAccent } from '../../../lib/theme'
import { translate } from '../../../lib/i18n'

export const acc = categoryAccent('security')
export const accStyle = acc.style as CSSProperties

export const message = (e: unknown) => (e instanceof ApiError || e instanceof Error ? e.message : String(e))

export const inputCls =
  'w-full rounded-lg border border-border-strong bg-surface px-3 py-2 text-sm text-fg shadow-[0_1px_2px_rgb(15_23_42/0.04)] placeholder:text-muted/70 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand-500 disabled:opacity-60'

export const checkboxCls = 'size-4 shrink-0 rounded border-border-strong accent-[var(--accent,var(--color-brand-600))]'

export const fmtDate = (iso: string | null | undefined, time = false) => {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  return time
    ? d.toLocaleString(undefined, { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
    : d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' })
}

/** Start a browser download of a stored file. */
export function triggerDownload(f: FileOut) {
  const a = document.createElement('a')
  a.href = downloadUrl(f)
  a.download = f.name
  a.rel = 'noopener'
  document.body.appendChild(a)
  a.click()
  a.remove()
}

/** Read a local text file (import dialogs). */
export function readLocalText(file: File, maxBytes = 2 * 1024 * 1024): Promise<string> {
  if (file.size > maxBytes) return Promise.reject(new Error(translate('policies.sharedUtils.nameIsLargerThanBytes', { name: file.name, bytes: formatBytes(maxBytes) })))
  return file.text()
}

export const PRINT_LABELS: Record<string, string> = { get none() { return translate('policies.sharedUtils.notAllowed') }, get low() { return translate('policies.sharedUtils.lowResolution150Dpi') }, get high() { return translate('policies.sharedUtils.highResolution') } }
export const MODIFY_LABELS: Record<string, string> = {
  get none() { return translate('common.none') },
  get assembly() { return translate('policies.sharedUtils.insertingDeletingAndRotatingPages') },
  get forms() { return translate('policies.sharedUtils.fillingInFormsAndSigning') },
  get annotations() { return translate('policies.sharedUtils.commentingFillingInFormsAnd') },
  get all() { return translate('policies.sharedUtils.anyExceptExtractingPages') },
}
export const ENCRYPTION_LABELS: Record<string, string> = {
  get 'aes-256'() { return translate('policies.sharedUtils.aes256AcrobatXAnd') },
  get 'aes-128'() { return translate('policies.sharedUtils.aes128Acrobat7And') },
  get 'rc4-128'() { return translate('policies.sharedUtils.rc4128LegacyReaders') },
}
