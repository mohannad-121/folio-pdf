/**
 * Destinations & links panel backed by /api/navigation: named destinations (go to, rename,
 * delete, add at the current view), the page labels editor (ranges with style / prefix / start)
 * and every link with its target (go to, open, remove, detect links in the text).
 */
import clsx from 'clsx'
import { ExternalLink, FileSymlink, Link2, Mail, MapPin, Pencil, Plus, ScanSearch, Signpost, Trash2, X } from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { getJson, runTool, type ToolResult } from '../../lib/api'
import { useT, type TFunction } from '../../lib/i18n'
import { blockedByPendingEdits, errorText, runServerChange } from '../docSwap'
import { openExternal } from '../openExternal'
import { useViewer } from '../store'
import type { RectT } from '../types'
import { BusyBar, DirtyNotice, InlineEdit, PanelError, PanelLoading, PanelTitle, Section, useConfirm } from './panelUi'
import { iconBtn, smallBtn } from './panelStyles'
import { inputCls } from './ui'

interface Destination {
  name: string
  page: number | null
  kind: string
  x: number | null
  y: number | null
  zoom: number | null
  links: number
  bookmarks: number
  status: string
}
interface LinkRow {
  page: number
  xref: number
  kind: string
  target: string
  rect: RectT | null
  uri?: string
  target_page?: number
  status?: string
  /** GoToR: the other file. */
  file?: string
}
type LabelStyle = 'D' | 'R' | 'r' | 'A' | 'a' | 'none'
interface LabelRange {
  start_page: number
  style: LabelStyle
  prefix: string
  first_number: number
}

const qs = (pw?: string) => (pw ? `?password=${encodeURIComponent(pw)}` : '')
const post = (path: string, body: Record<string, unknown>) => (fileId: string, password: string | undefined) => runTool(`/api/navigation/${path}`, { file_id: fileId, password, ...body })

/** Displayed-point y of the top of the viewport on `page` (null when the page is not in view). */
function viewTop(page: number): number | null {
  const el = document.querySelector<HTMLElement>(`.v-page[data-page="${page}"]`)
  const sc = document.querySelector<HTMLElement>('.v-scroll')
  if (!el || !sc) return null
  const s = useViewer.getState()
  if (s.viewRotation !== 0) return 0
  const top = sc.getBoundingClientRect().top - el.getBoundingClientRect().top
  return Math.max(0, Math.round(top / s.zoom))
}

/** Scroll so `y` (displayed points) on `page` is near the top of the view. */
function goToView(page: number, y: number | null) {
  const s = useViewer.getState()
  if (y == null || !s.info) return s.scrollToPage(page)
  const w = s.info.pages[page - 1]?.width ?? 612
  const sc = document.querySelector<HTMLElement>('.v-scroll')
  const h = (sc?.clientHeight ?? 800) / s.zoom
  s.scrollToPage(page, [0, y, w, y + h * 0.9])
}

function toRoman(n: number): string {
  const map: [number, string][] = [[1000, 'm'], [900, 'cm'], [500, 'd'], [400, 'cd'], [100, 'c'], [90, 'xc'], [50, 'l'], [40, 'xl'], [10, 'x'], [9, 'ix'], [5, 'v'], [4, 'iv'], [1, 'i']]
  let out = ''
  for (const [v, s] of map) {
    while (n >= v) {
      out += s
      n -= v
    }
  }
  return out
}
function toLetters(n: number): string {
  const ch = String.fromCharCode(97 + ((n - 1) % 26))
  return ch.repeat(Math.floor((n - 1) / 26) + 1)
}
/** Label of a 1-based page under `ranges` (PDF 32000 12.4.2). */
function labelFor(page: number, ranges: LabelRange[]): string {
  const r = [...ranges].reverse().find((x) => x.start_page <= page)
  if (!r) return String(page)
  const n = r.first_number + (page - r.start_page)
  const num = r.style === 'D' ? String(n) : r.style === 'r' ? toRoman(n) : r.style === 'R' ? toRoman(n).toUpperCase() : r.style === 'a' ? toLetters(n) : r.style === 'A' ? toLetters(n).toUpperCase() : ''
  return r.prefix + num
}

export default function DestinationsPanel() {
  const t = useT()
  return (
    <div className="flex min-h-full flex-col text-sm">
      <PanelTitle title={t('nv.title')} />
      <BusyBar />
      <DirtyNotice />
      <DestinationsSection />
      <PageLabelsSection />
      <LinksSection />
    </div>
  )
}

function useNavData<T>(path: string): { data: T | null; error: string | null; reload: () => void } {
  const fileId = useViewer((s) => s.fileId)
  const password = useViewer((s) => s.password)
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const reload = useCallback(() => {
    if (!fileId) return
    getJson<T>(`/api/navigation/${path}/${fileId}${qs(password)}`)
      .then((r) => {
        if (useViewer.getState().fileId !== fileId) return
        setError(null)
        setData(r)
      })
      .catch((e) => setError(errorText(e)))
  }, [fileId, password, path])
  useEffect(() => reload(), [reload])
  return { data, error, reload }
}

// ---- named destinations ---------------------------------------------------------------------

function DestinationsSection() {
  const t = useT()
  const { data, error, reload } = useNavData<{ destinations: Destination[] }>('destinations')
  const [adding, setAdding] = useState(false)
  const [renaming, setRenaming] = useState<string | null>(null)
  const [confirmNode, ask] = useConfirm()
  const list = data?.destinations ?? []

  const add = (name: string) => {
    setAdding(false)
    const s = useViewer.getState()
    const page = s.currentPage
    const y = viewTop(page)
    void runServerChange(post('destinations', { name, page, kind: 'XYZ', x: 0, y: y ?? 0, zoom: Math.round(s.zoom * 100) / 100 }), { label: 'nv.busy.dest', success: t('nv.destAdded', { name }) })
  }
  const rename = (d: Destination, name: string) => {
    setRenaming(null)
    if (name === d.name) return
    void runServerChange(post('destinations/rename', { name: d.name, new_name: name }), { label: 'nv.busy.dest', rollback: reload })
  }
  const remove = async (d: Destination) => {
    if (blockedByPendingEdits()) return
    const used = d.links + d.bookmarks
    if (await ask({ title: t('nv.destDeleteTitle', { name: d.name }), body: used ? t('nv.destDeleteUsed', { count: used }) : t('nv.destDeleteBody'), confirm: t('nv.delete'), danger: true })) {
      void runServerChange(post('destinations/remove', { names: [d.name] }), { label: 'nv.busy.dest' })
    }
  }
  return (
    <Section
      title={t('nv.destinations')}
      count={list.length}
      actions={
        <button type="button" className={iconBtn} aria-label={t('nv.destAdd')} title={t('nv.destAdd')} onClick={() => setAdding(true)}>
          <Plus size={14} />
        </button>
      }
    >
      {adding && (
        <div className="px-3 pb-2">
          <InlineEdit value={t('nv.destDefault', { page: useViewer.getState().currentPage })} label={t('nv.destName')} onSave={add} onCancel={() => setAdding(false)} />
          <p className="mt-1 text-[10px] text-neutral-400">{t('nv.destAddHint')}</p>
        </div>
      )}
      {error ? (
        <PanelError text={error} onRetry={reload} />
      ) : !data ? (
        <PanelLoading />
      ) : !list.length ? (
        <p className="px-3 py-1 text-[11px] text-neutral-500">{t('nv.destEmpty')}</p>
      ) : (
        <ul>
          {list.map((d) => (
            <li key={d.name} className="group flex items-center gap-1.5 px-3 py-1 hover:bg-neutral-50 dark:hover:bg-neutral-900">
              <Signpost size={13} className="shrink-0 text-neutral-400" />
              {renaming === d.name ? (
                <div className="flex-1">
                  <InlineEdit value={d.name} label={t('nv.rename')} onSave={(v) => rename(d, v)} onCancel={() => setRenaming(null)} />
                </div>
              ) : (
                <button type="button" className="min-w-0 flex-1 text-start" disabled={d.page == null} onClick={() => d.page && goToView(d.page, d.y)}>
                  <span className="block truncate text-xs">{d.name}</span>
                  <span className="block truncate text-[10px] text-neutral-500">
                    {d.page ? t('nv.pageN', { page: d.page }) : t('nv.noPage')}
                    {d.links + d.bookmarks > 0 ? ` · ${t('nv.usedBy', { count: d.links + d.bookmarks })}` : ` · ${t('nv.unused')}`}
                  </span>
                </button>
              )}
              <span className="flex shrink-0 opacity-0 focus-within:opacity-100 group-hover:opacity-100">
                <button type="button" className={clsx(iconBtn, 'size-6')} aria-label={t('nv.rename')} title={t('nv.rename')} onClick={() => setRenaming(d.name)}>
                  <Pencil size={12} />
                </button>
                <button type="button" className={clsx(iconBtn, 'size-6 hover:text-red-600')} aria-label={t('nv.delete')} title={t('nv.delete')} onClick={() => void remove(d)}>
                  <Trash2 size={12} />
                </button>
              </span>
            </li>
          ))}
        </ul>
      )}
      {confirmNode}
    </Section>
  )
}

// ---- page labels --------------------------------------------------------------------------------

function labelProblem(ranges: LabelRange[] | null, count: number, t: TFunction): string | null {
  if (!ranges?.length) return null
  if (ranges[0].start_page !== 1) return t('nv.labelsFirst')
  for (let i = 1; i < ranges.length; i++) if (ranges[i].start_page <= ranges[i - 1].start_page) return t('nv.labelsAscending')
  if (ranges[ranges.length - 1].start_page > count) return t('nv.labelsBeyond', { count })
  return null
}

function PageLabelsSection() {
  const t = useT()
  const count = useViewer((s) => s.info?.page_count ?? 1)
  const { data, error, reload } = useNavData<{ has_labels: boolean; ranges: LabelRange[] }>('page-labels')
  const [ranges, setRanges] = useState<LabelRange[] | null>(null)
  const [prevData, setPrevData] = useState(data)
  if (prevData !== data) {
    setPrevData(data)
    setRanges(data ? (data.ranges.length ? data.ranges.map((r) => ({ ...r, style: (r.style || 'none') as LabelStyle })) : [{ start_page: 1, style: 'D', prefix: '', first_number: 1 }]) : null)
  }
  const dirty = useMemo(() => !!data && !!ranges && JSON.stringify(ranges) !== JSON.stringify(data.ranges.length ? data.ranges : [{ start_page: 1, style: 'D', prefix: '', first_number: 1 }]), [data, ranges])
  const problem = labelProblem(ranges, count, t)
  const set = (i: number, patch: Partial<LabelRange>) => setRanges((r) => r && r.map((x, j) => (j === i ? { ...x, ...patch } : x)))
  const save = () => {
    if (!ranges || problem) return
    void runServerChange(post('page-labels', { mode: 'ranges', ranges }), { label: 'nv.busy.labels', success: t('nv.labelsSaved') })
  }
  const clear = () => void runServerChange(post('page-labels', { mode: 'clear' }), { label: 'nv.busy.labels', success: t('nv.labelsCleared') })
  const styles: { v: LabelStyle; label: string }[] = [
    { v: 'D', label: '1, 2, 3' },
    { v: 'r', label: 'i, ii, iii' },
    { v: 'R', label: t('viewer.destinationsPanel.iIiIii') },
    { v: 'a', label: 'a, b, c' },
    { v: 'A', label: 'A, B, C' },
    { v: 'none', label: t('nv.styleNone') },
  ]
  return (
    <Section title={t('nv.labels')} count={data?.ranges.length} defaultOpen={false}>
      {error ? (
        <PanelError text={error} onRetry={reload} />
      ) : !ranges ? (
        <PanelLoading />
      ) : (
        <div className="space-y-2 px-3">
          {ranges.map((r, i) => (
            <div key={i} className="rounded-md border border-neutral-200 p-2 dark:border-neutral-700">
              <div className="mb-1.5 flex items-center gap-1 text-[11px] text-neutral-500">
                <span className="flex-1">{t('nv.rangeN', { n: i + 1 })}</span>
                {i > 0 && (
                  <button type="button" className={clsx(iconBtn, 'size-5')} aria-label={t('nv.removeRange')} onClick={() => setRanges(ranges.filter((_, j) => j !== i))}>
                    <X size={12} />
                  </button>
                )}
              </div>
              <div className="grid grid-cols-2 gap-1.5 text-[11px]">
                <label className="flex flex-col gap-0.5">
                  {t('nv.fromPage')}
                  <input type="number" min={1} max={count} disabled={i === 0} value={r.start_page} onChange={(e) => set(i, { start_page: Math.max(1, Number(e.target.value) || 1) })} onKeyDown={(e) => e.stopPropagation()} className={clsx(inputCls, 'h-7 py-0 text-xs')} />
                </label>
                <label className="flex flex-col gap-0.5">
                  {t('nv.style')}
                  <select value={r.style} onChange={(e) => set(i, { style: e.target.value as LabelStyle })} className={clsx(inputCls, 'h-7 py-0 text-xs')}>
                    {styles.map((s) => (
                      <option key={s.v} value={s.v}>
                        {s.label}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="flex flex-col gap-0.5">
                  {t('nv.prefix')}
                  <input value={r.prefix} maxLength={40} onChange={(e) => set(i, { prefix: e.target.value })} onKeyDown={(e) => e.stopPropagation()} className={clsx(inputCls, 'h-7 py-0 text-xs')} />
                </label>
                <label className="flex flex-col gap-0.5">
                  {t('nv.startAt')}
                  <input type="number" min={1} value={r.first_number} onChange={(e) => set(i, { first_number: Math.max(1, Number(e.target.value) || 1) })} onKeyDown={(e) => e.stopPropagation()} className={clsx(inputCls, 'h-7 py-0 text-xs')} />
                </label>
              </div>
            </div>
          ))}
          <button type="button" className={smallBtn} onClick={() => setRanges([...ranges, { start_page: Math.min(count, (ranges[ranges.length - 1]?.start_page ?? 0) + 1), style: 'D', prefix: '', first_number: 1 }])} disabled={ranges[ranges.length - 1]?.start_page >= count}>
            <Plus size={12} /> {t('nv.addRange')}
          </button>
          <p className="text-[11px] text-neutral-500">
            {t('nv.preview')}:{' '}
            <span className="text-neutral-700 dark:text-neutral-200">
              {Array.from({ length: Math.min(count, 8) }, (_, i) => labelFor(i + 1, ranges)).join(', ')}
              {count > 8 ? ', …' : ''}
            </span>
          </p>
          {problem && <p className="text-[11px] text-red-600 dark:text-red-400">{problem}</p>}
          <div className="flex gap-1.5 pb-1">
            <button type="button" className="rounded-md bg-brand-600 px-2 py-1 text-xs font-medium text-white hover:bg-brand-700 disabled:opacity-50" disabled={!dirty || !!problem} onClick={save}>
              {t('nv.applyLabels')}
            </button>
            {data?.has_labels && (
              <button type="button" className={smallBtn} onClick={clear}>
                {t('nv.clearLabels')}
              </button>
            )}
          </div>
        </div>
      )}
    </Section>
  )
}

// ---- links ------------------------------------------------------------------------------------------

function LinksSection() {
  const t = useT()
  const { data, error, reload } = useNavData<{ links: LinkRow[] }>('links')
  const [confirmNode, ask] = useConfirm()
  const links = data?.links ?? []
  const detect = () =>
    void runServerChange(post('autolink', { pages: 'all', urls: true, emails: true }), {
      label: 'nv.busy.detect',
      success: (r: ToolResult) => {
        // /api/navigation/autolink returns `created` as a count (older builds: a list).
        const created = (r.data as { created?: unknown; count?: unknown } | undefined)?.created ?? (r.data as { count?: unknown } | undefined)?.count
        const n = Array.isArray(created) ? created.length : typeof created === 'number' && Number.isFinite(created) ? created : 0
        return n ? t('nv.detected', { count: n }) : t('nv.detectedNone')
      },
    })
  const open = (l: LinkRow) => {
    if (l.kind === 'remote') {
      // A link into another PDF: a web address can be opened (Acrobat's #page= jumps there);
      // a file on the author's disk cannot be reached from here.
      const file = l.file ?? ''
      if (/^https?:/i.test(file)) void openExternal(l.target_page ? `${file}#page=${l.target_page}` : file, { source: 'destination' })
      else useViewer.getState().notify('info', t('nv.remoteFile', { file: file || l.target }))
      return
    }
    if (l.target_page) {
      useViewer.getState().scrollToPage(l.target_page)
      return
    }
    const uri = l.uri ?? (l.kind === 'uri' || l.kind === 'mailto' ? l.target : null)
    if (uri) void openExternal(uri, { source: 'link' })
    else useViewer.getState().notify('info', t('nv.cannotOpen'))
  }
  const remove = async (l: LinkRow) => {
    if (blockedByPendingEdits()) return
    if (await ask({ title: t('nv.linkDeleteTitle'), body: l.target || l.kind, confirm: t('nv.delete'), danger: true })) {
      void runServerChange(post('links/remove', { xrefs: [l.xref], page: l.page }), { label: 'nv.busy.links' })
    }
  }
  const icon = (k: string) => (k === 'mailto' ? <Mail size={13} /> : k === 'page' || k === 'named' ? <MapPin size={13} /> : k === 'remote' ? <FileSymlink size={13} /> : <Link2 size={13} />)
  return (
    <Section
      title={t('nv.links')}
      count={links.length}
      actions={
        <button type="button" className={iconBtn} aria-label={t('nv.detect')} title={t('nv.detect')} onClick={detect}>
          <ScanSearch size={14} />
        </button>
      }
    >
      {error ? (
        <PanelError text={error} onRetry={reload} />
      ) : !data ? (
        <PanelLoading />
      ) : !links.length ? (
        <div className="px-3 py-1 text-[11px] text-neutral-500">
          <p>{t('nv.linksEmpty')}</p>
          <button type="button" className={clsx(smallBtn, 'mt-2')} onClick={detect}>
            <ScanSearch size={12} /> {t('nv.detect')}
          </button>
        </div>
      ) : (
        <ul>
          {links.map((l) => (
            <li key={`${l.page}-${l.xref}`} className="group flex items-center gap-1.5 px-3 py-1 hover:bg-neutral-50 dark:hover:bg-neutral-900">
              <span className={clsx('shrink-0', l.status === 'dangling' ? 'text-red-500' : 'text-neutral-400')}>{icon(l.kind)}</span>
              <button type="button" className="min-w-0 flex-1 text-start" onClick={() => (l.rect ? useViewer.getState().focusRect(l.page, l.rect) : useViewer.getState().scrollToPage(l.page))} title={t('nv.goToLink')}>
                <span className="block truncate text-xs">{l.target || l.kind}</span>
                <span className="block truncate text-[10px] text-neutral-500">
                  {t('nv.onPage', { page: l.page })}
                  {l.status === 'dangling' ? ` · ${t('nv.broken')}` : ''}
                </span>
              </button>
              <span className="flex shrink-0 opacity-0 focus-within:opacity-100 group-hover:opacity-100">
                <button type="button" className={clsx(iconBtn, 'size-6')} aria-label={t('nv.openTarget')} title={t('nv.openTarget')} onClick={() => open(l)}>
                  <ExternalLink size={12} />
                </button>
                <button type="button" className={clsx(iconBtn, 'size-6 hover:text-red-600')} aria-label={t('nv.delete')} title={t('nv.delete')} onClick={() => void remove(l)}>
                  <Trash2 size={12} />
                </button>
              </span>
            </li>
          ))}
        </ul>
      )}
      {confirmNode}
    </Section>
  )
}
