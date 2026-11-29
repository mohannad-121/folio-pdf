/**
 * Draw rectangles on a page to exclude them from the comparison (headers, stamps, dates...).
 * Coordinates are stored in displayed page space (points, top-left origin), which is what the
 * backend expects and what the render endpoint draws.
 */
import { useRef, useState, type PointerEvent as RPointerEvent } from 'react'
import { ChevronLeft, ChevronRight, Trash, X } from 'lucide-react'
import clsx from 'clsx'
import { renderUrl } from '../../../lib/api'
import { Button, Segmented, Switch } from '../../../components/ui'
import type { DocSlot, IgnoreRegion, Rect } from './compareApi'

interface Props {
  old: DocSlot
  new: DocSlot
  regions: IgnoreRegion[]
  onChange: (r: IgnoreRegion[]) => void
}

let seq = 0
const MIN_PT = 4

export function RegionEditor({ old: oldSlot, new: newSlot, regions, onChange }: Props) {
  const [side, setSide] = useState<'old' | 'new'>('new')
  const [page, setPage] = useState(1)
  const [allPages, setAllPages] = useState(true)
  const [bothDocs, setBothDocs] = useState(true)
  const [draft, setDraft] = useState<Rect | null>(null)
  const [loaded, setLoaded] = useState<string | null>(null)
  const start = useRef<[number, number] | null>(null)
  const box = useRef<HTMLDivElement>(null)

  const slot = side === 'old' ? oldSlot : newSlot
  const count = slot.pages.length
  const p = Math.min(Math.max(1, page), Math.max(1, count))
  const info = slot.pages[p - 1]
  const src = renderUrl(slot.file.file_id, p, 1, slot.password)
  const w = info?.width ?? 612
  const h = info?.height ?? 792

  const visible = regions.filter((r) => (r.doc === 'both' || r.doc === side) && (r.page === null || r.page === p))

  const toPt = (e: RPointerEvent): [number, number] => {
    const el = box.current!.getBoundingClientRect()
    const x = Math.min(Math.max(0, (e.clientX - el.left) / el.width), 1) * w
    const y = Math.min(Math.max(0, (e.clientY - el.top) / el.height), 1) * h
    return [x, y]
  }

  const onDown = (e: RPointerEvent) => {
    if (e.button !== 0) return
    e.currentTarget.setPointerCapture(e.pointerId)
    const pt = toPt(e)
    start.current = pt
    setDraft([pt[0], pt[1], pt[0], pt[1]])
  }
  const onMove = (e: RPointerEvent) => {
    if (!start.current) return
    const [x, y] = toPt(e)
    const [sx, sy] = start.current
    setDraft([Math.min(sx, x), Math.min(sy, y), Math.max(sx, x), Math.max(sy, y)])
  }
  const onUp = () => {
    if (draft && draft[2] - draft[0] >= MIN_PT && draft[3] - draft[1] >= MIN_PT) {
      onChange([...regions, { key: `r${++seq}`, doc: bothDocs ? 'both' : side, page: allPages ? null : p, rect: draft }])
    }
    start.current = null
    setDraft(null)
  }

  const pct = (r: Rect) => ({ left: `${(r[0] / w) * 100}%`, top: `${(r[1] / h) * 100}%`, width: `${((r[2] - r[0]) / w) * 100}%`, height: `${((r[3] - r[1]) / h) * 100}%` })

  return (
    <div className="grid gap-4 md:grid-cols-[minmax(0,1fr)_16rem]">
      <div className="min-w-0">
        <div className="mb-2 flex flex-wrap items-center gap-2">
          <Segmented
            size="sm"
            aria-label="Document to draw on"
            value={side}
            onChange={(v) => {
              setSide(v)
              setPage(1)
            }}
            options={[
              { value: 'old', label: 'Old' },
              { value: 'new', label: 'New' },
            ]}
          />
          <div className="ml-auto flex items-center gap-1 text-sm">
            <Button variant="ghost" size="xs" aria-label="Previous page" disabled={p <= 1} onClick={() => setPage(p - 1)}>
              <ChevronLeft />
            </Button>
            <span className="tabular-nums text-muted">
              Page {p} / {count}
            </span>
            <Button variant="ghost" size="xs" aria-label="Next page" disabled={p >= count} onClick={() => setPage(p + 1)}>
              <ChevronRight />
            </Button>
          </div>
        </div>
        <div className="flex justify-center rounded-xl border border-border bg-surface-2 p-3">
          <div
            ref={box}
            className="relative w-full max-w-md cursor-crosshair touch-none select-none bg-white shadow-card"
            style={{ aspectRatio: `${w} / ${h}` }}
            onPointerDown={onDown}
            onPointerMove={onMove}
            onPointerUp={onUp}
            onPointerCancel={onUp}
            role="application"
            aria-label="Drag on the page to add an area to ignore"
          >
            {loaded !== src && <div className="absolute inset-0 animate-pulse bg-surface-3" aria-hidden="true" />}
            <img src={src} alt={`${side === 'old' ? 'Old' : 'New'} page ${p}`} className="absolute inset-0 size-full" draggable={false} onLoad={() => setLoaded(src)} />
            {visible.map((r) => (
              <div key={r.key} className="absolute border-2 border-dashed border-slate-600 bg-slate-500/25" style={pct(r.rect)} />
            ))}
            {draft && <div className="absolute border-2 border-dashed border-brand-600 bg-brand-500/20" style={pct(draft)} />}
          </div>
        </div>
      </div>
      <div className="flex flex-col gap-3">
        <p className="text-xs text-muted">Drag on the page to mark an area to ignore, such as a date stamp, header or page number.</p>
        <Switch size="sm" checked={allPages} onChange={setAllPages} label="Apply to every page" />
        <Switch size="sm" checked={bothDocs} onChange={setBothDocs} label="Apply to both versions" />
        <div className="flex items-center justify-between">
          <h4 className="text-xs font-semibold tracking-wide text-muted uppercase">Ignored areas ({regions.length})</h4>
          {regions.length > 0 && (
            <Button variant="ghost" size="xs" leftIcon={<Trash />} onClick={() => onChange([])}>
              Clear
            </Button>
          )}
        </div>
        {regions.length === 0 ? (
          <p className="text-xs text-muted">None yet.</p>
        ) : (
          <ul className="flex max-h-56 flex-col gap-1 overflow-auto">
            {regions.map((r, i) => (
              <li key={r.key} className={clsx('flex items-center gap-2 rounded-lg border border-border px-2 py-1 text-xs', visible.includes(r) && 'bg-surface-2')}>
                <span className="min-w-0 flex-1 truncate">
                  {i + 1}. {r.doc === 'both' ? 'Both' : r.doc === 'old' ? 'Old' : 'New'} · {r.page ? `page ${r.page}` : 'all pages'} ·{' '}
                  <span className="tabular-nums text-muted">
                    {Math.round(r.rect[2] - r.rect[0])}×{Math.round(r.rect[3] - r.rect[1])} pt
                  </span>
                </span>
                <button
                  type="button"
                  className="rounded p-0.5 text-muted hover:bg-surface-3 hover:text-fg focus-visible:outline-2 focus-visible:outline-brand-500"
                  aria-label={`Remove ignored area ${i + 1}`}
                  onClick={() => onChange(regions.filter((x) => x !== r))}
                >
                  <X size={14} />
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  )
}
