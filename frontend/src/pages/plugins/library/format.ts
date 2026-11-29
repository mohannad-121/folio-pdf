export { formatBytes } from '../../../lib/api'

const dateFmt = new Intl.DateTimeFormat(undefined, { year: 'numeric', month: 'short', day: 'numeric' })
const timeFmt = new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit' })

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  const now = new Date()
  if (d.toDateString() === now.toDateString()) return `Today, ${timeFmt.format(d)}`
  return dateFmt.format(d)
}

export function relativeTime(iso: string | null | undefined): string {
  if (!iso) return ''
  const d = new Date(iso).getTime()
  if (Number.isNaN(d)) return ''
  const s = Math.round((Date.now() - d) / 1000)
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)} min ago`
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`
  if (s < 7 * 86400) return `${Math.floor(s / 86400)} d ago`
  return dateFmt.format(new Date(d))
}

export const SOURCE_LABELS: Record<string, string> = {
  upload: 'Uploaded',
  save: 'Saved from the editor',
  restore: 'Restored',
  copy: 'Copied',
  share: 'Received via share',
  esign: 'Signed',
}

export function sourceLabel(source: string): string {
  if (source.startsWith('tool:')) return `Created by ${source.slice(5).replace(/[-_]/g, ' ')}`
  return SOURCE_LABELS[source] ?? source
}
