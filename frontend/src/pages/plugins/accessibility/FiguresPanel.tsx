/**
 * Figures: every Figure tag and untagged image with a thumbnail, an alt text field and a
 * "decorative" switch (decorative images become artifacts). Saves all edits in one /alt-text call.
 */
import { useEffect, useState } from 'react'
import { ImageOff, Images, LocateFixed } from 'lucide-react'
import clsx from 'clsx'
import { handleGatingError } from '../../../lib/upgrade'
import { Badge, Button, EmptyState, Segmented, Switch } from '../../../components/ui'
import { fetchFigures, inputCls, message, type Figure } from './a11yApi'
import { useWorkspace } from './context'
import { ErrorNote, Hint, Loading, PanelHeading } from './common'

interface Draft {
  alt: string
  decorative: boolean
}

type Filter = 'all' | 'missing' | 'page'

export default function FiguresPanel() {
  const ws = useWorkspace()
  const { fileId, version, setHighlight } = ws
  const [figs, setFigs] = useState<Figure[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [drafts, setDrafts] = useState<Record<string, Draft>>({})
  const [filter, setFilter] = useState<Filter>('all')

  useEffect(() => {
    let alive = true
    setFigs(null)
    setError(null)
    setDrafts({})
    fetchFigures(fileId).then(
      (r) => alive && setFigs(r.figures),
      (e: unknown) => {
        if (!alive) return
        setError(handleGatingError(e) ? 'Your plan does not include this feature.' : message(e))
      },
    )
    return () => {
      alive = false
    }
  }, [fileId, version])

  useEffect(() => () => setHighlight(null), [setHighlight])

  if (error) return <ErrorNote>{error}</ErrorNote>
  if (!figs) return <Loading label="Finding images…" />
  if (figs.length === 0) return <EmptyState compact icon={<Images />} title="No images" description="This PDF has no images or Figure tags, so nothing needs alternate text." />

  const missing = figs.filter((f) => !(f.alt || f.actual_text)).length
  const shown = figs.filter((f) => (filter === 'missing' ? !(f.alt || f.actual_text) : filter === 'page' ? f.page === ws.page : true))
  const draftOf = (f: Figure): Draft => drafts[f.id] ?? { alt: f.alt ?? '', decorative: false }
  const changed = figs.filter((f) => {
    const d = drafts[f.id]
    return d && (d.decorative || d.alt.trim() !== (f.alt ?? '').trim())
  })

  const save = () => {
    if (!changed.length) return
    const items = changed.map((f) => {
      const d = draftOf(f)
      return d.decorative ? { id: f.id, decorative: true } : { id: f.id, alt: d.alt.trim() }
    })
    void ws.apply('/api/a11y/alt-text', { items, tag_untagged: true }, `Alt text for ${items.length} image${items.length === 1 ? '' : 's'}`)
  }

  const locate = (f: Figure) => {
    if (f.page) ws.setPage(f.page)
    if (f.tagged) ws.select(f.id)
    setHighlight(f.page && f.bbox ? { page: f.page, bbox: f.bbox } : null)
  }

  return (
    <div className="space-y-3">
      <PanelHeading title="Figures">
        <Badge tone={missing ? 'warning' : 'success'}>{missing ? `${missing} without alt text` : 'All described'}</Badge>
      </PanelHeading>
      <Hint>Describe what each image conveys in a sentence or two. Mark purely decorative images (borders, flourishes) so screen readers skip them.</Hint>
      <Segmented<Filter>
        size="sm"
        aria-label="Show"
        value={filter}
        onChange={setFilter}
        options={[
          { value: 'all', label: `All (${figs.length})` },
          { value: 'missing', label: `Missing (${missing})` },
          { value: 'page', label: `Page ${ws.page}` },
        ]}
      />
      {shown.length === 0 && <p className="py-4 text-center text-xs text-muted">No images in this view.</p>}
      <ul className="grid gap-2 sm:grid-cols-2 lg:grid-cols-1 xl:grid-cols-2">
        {shown.map((f) => {
          const d = draftOf(f)
          const inputId = `fig-${f.number}`
          return (
            <li key={f.id} className={clsx('rounded-xl border p-2', drafts[f.id] ? 'border-[var(--accent)]' : 'border-border')}>
              <button
                type="button"
                onClick={() => locate(f)}
                onMouseEnter={() => f.page && f.bbox && setHighlight({ page: f.page, bbox: f.bbox })}
                onMouseLeave={() => setHighlight(null)}
                className="group relative mb-2 grid h-28 w-full place-items-center overflow-hidden rounded-lg bg-surface-2 focus-visible:outline-2 focus-visible:outline-brand-500"
                aria-label={`Show image ${f.number} on page ${f.page ?? '?'}`}
              >
                {f.thumbnail ? <img src={f.thumbnail} alt="" className="max-h-full max-w-full object-contain" /> : <ImageOff size={22} className="text-muted" aria-hidden="true" />}
                <span className="absolute left-1 top-1 rounded bg-black/60 px-1 text-[10px] font-semibold text-white">#{f.number}</span>
                <span className="absolute right-1 top-1 grid size-5 place-items-center rounded bg-black/50 text-white opacity-0 transition group-hover:opacity-100 group-focus-visible:opacity-100">
                  <LocateFixed size={12} aria-hidden="true" />
                </span>
              </button>
              <div className="mb-1 flex flex-wrap items-center gap-1 text-[11px] text-muted">
                <span>Page {f.page ?? '?'}</span>
                <Badge tone={f.tagged ? 'info' : 'neutral'}>{f.tagged ? 'Figure tag' : 'Untagged'}</Badge>
                {!(f.alt || f.actual_text) && <Badge tone="warning">No alt</Badge>}
              </div>
              <label htmlFor={inputId} className="sr-only">
                Alternate text for image {f.number}
              </label>
              <textarea
                id={inputId}
                rows={2}
                className={inputCls}
                value={d.decorative ? '' : d.alt}
                disabled={d.decorative || ws.busy}
                placeholder={d.decorative ? 'Decorative: hidden from screen readers' : 'Describe the image'}
                maxLength={2000}
                onChange={(e) => setDrafts({ ...drafts, [f.id]: { ...d, alt: e.target.value } })}
              />
              <Switch size="sm" className="mt-1.5" checked={d.decorative} disabled={ws.busy} onChange={(v) => setDrafts({ ...drafts, [f.id]: { ...d, decorative: v } })} label="Decorative" />
            </li>
          )
        })}
      </ul>
      {changed.length > 0 && (
        <div className="sticky bottom-0 flex items-center justify-between gap-2 rounded-xl border border-border bg-surface p-2 shadow-card">
          <span className="text-xs text-muted">
            {changed.length} unsaved change{changed.length === 1 ? '' : 's'}
          </span>
          <div className="flex gap-2">
            <Button size="sm" variant="ghost" onClick={() => setDrafts({})}>
              Discard
            </Button>
            <Button size="sm" onClick={save} disabled={ws.busy}>
              Save alt text
            </Button>
          </div>
        </div>
      )}
    </div>
  )
}
