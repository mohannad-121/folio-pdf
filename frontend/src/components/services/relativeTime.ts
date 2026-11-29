/** "3 min ago" / "yesterday" in the interface language; a date after a week. */
export function relativeTime(iso: string | null | undefined, lang: string, now = Date.now()): string {
  if (!iso) return ''
  const d = new Date(iso).getTime()
  if (Number.isNaN(d)) return ''
  const s = Math.round((d - now) / 1000)
  const abs = Math.abs(s)
  if (abs >= 7 * 86400) return new Intl.DateTimeFormat(lang, { dateStyle: 'medium' }).format(new Date(d))
  const rtf = new Intl.RelativeTimeFormat(lang, { numeric: 'auto' })
  if (abs < 60) return rtf.format(0, 'second')
  if (abs < 3600) return rtf.format(Math.trunc(s / 60), 'minute')
  if (abs < 86400) return rtf.format(Math.trunc(s / 3600), 'hour')
  return rtf.format(Math.trunc(s / 86400), 'day')
}
