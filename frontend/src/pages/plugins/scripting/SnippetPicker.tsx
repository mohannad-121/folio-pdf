/** A searchable list of the server's snippet library (GET /api/scripting/snippets). */
import { BookOpen, Search } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { Button, Dialog } from '../../../components/ui'
import { errorMessage, getSnippets, type Snippet } from './scriptingApi'
import { useT } from '../../../lib/i18n'

export default function SnippetPicker({ open, onClose, onPick }: { open: boolean; onClose: () => void; onPick: (s: Snippet) => void }) {
  const t = useT()
  const [items, setItems] = useState<Snippet[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [q, setQ] = useState('')

  useEffect(() => {
    if (!open || items) return
    getSnippets().then(setItems, (e: unknown) => setError(errorMessage(e)))
  }, [open, items])

  const shown = useMemo(() => {
    const needle = q.trim().toLowerCase()
    return (items ?? []).filter((s) => !needle || `${s.name} ${s.description} ${s.attach_to}`.toLowerCase().includes(needle))
  }, [items, q])

  return (
    <Dialog open={open} onClose={onClose} title={t('scripting.snippetPicker.insertASnippet')} description={t('scripting.snippetPicker.commonSafeAcrobatJavascriptIt')} size="lg">
      <label className="relative mb-3 block">
        <span className="sr-only">{t('scripting.snippetPicker.searchSnippets')}</span>
        <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted" aria-hidden />
        <input data-autofocus className="h-10 w-full rounded-lg border border-border bg-surface pr-3 pl-9 text-sm text-fg outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-500/30" placeholder={t('scripting.snippetPicker.searchSumDateRequired')} value={q} onChange={(e) => setQ(e.target.value)} />
      </label>
      {error && <p className="text-sm text-red-600 dark:text-red-400">{error}</p>}
      {!items && !error && <p className="py-6 text-center text-sm text-muted">{t('scripting.snippetPicker.loadingSnippets')}</p>}
      {items && shown.length === 0 && <p className="py-6 text-center text-sm text-muted">{t('scripting.snippetPicker.noSnippetMatchesQ', { q })}</p>}
      <ul className="max-h-[55vh] space-y-2 overflow-auto pr-1">
        {shown.map((s) => (
          <li key={s.id} className="rounded-xl border border-border p-3">
            <div className="flex items-start gap-2">
              <BookOpen className="mt-0.5 size-4 shrink-0 text-brand-600 dark:text-brand-300" aria-hidden />
              <div className="min-w-0 flex-1">
                <p className="text-sm font-medium text-fg">{s.name}</p>
                <p className="text-xs text-muted">{s.description}</p>
                <p className="mt-0.5 text-[11px] text-muted">{t('scripting.snippetPicker.attachToAttachTo', { attach_to: s.attach_to })}</p>
              </div>
              <Button size="xs" variant="secondary" onClick={() => onPick(s)}>
                {t('scripting.snippetPicker.insert')}
              </Button>
            </div>
            <pre className="mt-2 max-h-28 overflow-auto rounded-lg bg-surface-2 p-2 text-[11px] leading-snug text-fg">{s.code}</pre>
          </li>
        ))}
      </ul>
    </Dialog>
  )
}
