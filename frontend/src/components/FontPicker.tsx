/**
 * The one font picker of the app (viewer text tools, properties panel, tool option forms).
 *
 * A trigger shows the current font in its own face; it opens a popover (portalled, so it works
 * inside the viewer's scrolling toolbar row) with a search box, category chips and a script filter
 * over these sections:
 *
 * - Standard: the three base-14 families (`helv` / `tiro` / `cour`)
 * - My fonts: the families this user downloaded (`gf-<id>`)
 * - Document fonts: fonts embedded in the page / bundled ones (only when `docFonts` is given)
 * - All fonts: the whole catalog (GET /api/fonts), fetched page by page as it scrolls
 *
 * The list is virtualised (fixed row height, only visible rows are in the DOM) and each row is
 * previewed in its own typeface, loaded lazily when the row is rendered. Picking a family that is
 * not downloaded yet installs it (spinner on the row, retry on failure) and then applies it.
 * Keyboard: the search box drives the list (arrows, Page Up/Down, Home/End, Enter, Escape).
 */
import clsx from 'clsx'
import { Check, ChevronDown, Download, LoaderCircle, RotateCcw, Search, WifiOff } from 'lucide-react'
import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent as ReactKeyboardEvent } from 'react'
import { createPortal } from 'react-dom'
import { CATEGORY_NAMES, MAIN_SCRIPTS, libraryFontId, previewFamily, sampleFor, scriptName, type FontCategory, type FontMeta, type LibraryFont } from '../lib/fonts'
import { ensureLibraryFaces, fontError, getFontDetail, getFontMeta, listFonts, loadPreviewFont, useMyFonts } from '../lib/fontsClient'
import { translate, useT } from '../lib/i18n'
import { toast } from './ui'

/** A "Document fonts" entry (embedded in the page's PDF, or bundled with the server). */
export interface PickerDocFont {
  /** Value: `x:<xref>` or `b:<id>`. */
  key: string
  label: string
  family: string
  bold?: boolean
  italic?: boolean
  note?: string
}

export interface FontPickerProps {
  /** `helv` | `tiro` | `cour` | `gf-<id>` (downloaded) | a document font key. */
  value: string
  onChange: (value: string, info: { library?: LibraryFont; doc?: PickerDocFont }) => void
  docFonts?: PickerDocFont[]
  size?: 'sm' | 'md'
  disabled?: boolean
  id?: string
  /** Classes for the trigger (width etc.). */
  className?: string
  title?: string
}

const STANDARD_FONTS: { value: 'helv' | 'tiro' | 'cour'; label: string; css: string }[] = [
  { value: 'helv', label: 'Helvetica', css: 'Helvetica, Arial, sans-serif' },
  { value: 'tiro', label: 'Times', css: '"Times New Roman", Times, serif' },
  { value: 'cour', label: 'Courier', css: '"Courier New", Courier, monospace' },
]

const ROW = 32
const PAGE = 40
const PANEL_W = 340
const OVERSCAN = 6
/** How long the catalog may take before the picker says it is unavailable. */
const CATALOG_TIMEOUT_MS = 15000
const CATEGORIES: FontCategory[] = ['sans-serif', 'serif', 'display', 'handwriting', 'monospace']

type Row =
  | { kind: 'header'; label: string; note?: string }
  | { kind: 'std'; value: string; label: string; css: string }
  | { kind: 'lib'; font: LibraryFont; section: 'mine' | 'all' }
  | { kind: 'doc'; opt: PickerDocFont }
  | { kind: 'slot'; index: number }
  | { kind: 'status'; text: string; tone?: 'warn' | 'error'; detail?: string; retry?: () => void }

const selectable = (r: Row | undefined) => !!r && (r.kind === 'std' || r.kind === 'lib' || r.kind === 'doc')

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value)
  useEffect(() => {
    const t = window.setTimeout(() => setV(value), ms)
    return () => window.clearTimeout(t)
  }, [value, ms])
  return v
}

const matches = (name: string, q: string) => name.toLowerCase().replace(/\s+/g, '').includes(q.toLowerCase().replace(/\s+/g, ''))

/** Catalog pages for one query, fetched on demand as rows become visible. */
function useCatalog(open: boolean, q: string, category: string, script: string) {
  const key = `${q}\u0000${category}\u0000${script}`
  const [state, setState] = useState<{ key: string; total: number | null; items: (LibraryFont | undefined)[]; error: string | null }>({ key, total: null, items: [], error: null })
  const inflight = useRef(new Set<string>())
  const cur = state.key === key ? state : { key, total: null, items: [], error: null }
  const fetchPage = useCallback(
    (page: number) => {
      const tag = `${key}#${page}`
      if (inflight.current.has(tag)) return
      inflight.current.add(tag)
      listFonts({ q, category, script, offset: page * PAGE, limit: PAGE }).then(
        (r) =>
          setState((s) => {
            const base = s.key === key ? s : { key, total: null, items: [], error: null }
            const items = base.items.slice()
            r.items.forEach((f, i) => (items[page * PAGE + i] = f))
            return { key, total: r.total, items, error: null }
          }),
        (e: unknown) => {
          inflight.current.delete(tag)
          setState((s) => ({ ...(s.key === key ? s : { key, total: null, items: [] }), key, error: fontError(e) }))
        },
      )
    },
    [key, q, category, script],
  )
  useEffect(() => {
    if (open) fetchPage(0)
  }, [open, fetchPage])
  // A request that never answers would leave skeleton rows forever: give up after a while.
  const [stalled, setStalled] = useState<string | null>(null)
  const waiting = open && cur.total == null && !cur.error
  useEffect(() => {
    if (!waiting) return
    const t = window.setTimeout(() => setStalled(key), CATALOG_TIMEOUT_MS)
    return () => window.clearTimeout(t)
  }, [waiting, key])
  const retry = () => {
    inflight.current.clear()
    setStalled(null)
    setState({ key, total: null, items: [], error: null })
    fetchPage(0)
  }
  return { ...cur, stalled: waiting && stalled === key, fetchPage, retry }
}

export default function FontPicker({ value, onChange, docFonts, size = 'md', disabled, id, className, title }: FontPickerProps) {
  const t = useT()
  const autoId = useId()
  const listId = `${id ?? autoId}-list`
  const [open, setOpen] = useState(false)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const mine = useMyFonts((s) => s.items)
  const seeding = useMyFonts((s) => s.seeding)
  const loadMine = useMyFonts((s) => s.load)
  useEffect(() => {
    void loadMine()
  }, [loadMine])

  // the current font, for the trigger
  const libId = libraryFontId(value)
  const [detail, setDetail] = useState<LibraryFont | null>(null)
  const libFont = libId ? (mine?.find((f) => f.id === libId) ?? (detail?.id === libId ? detail : undefined)) : undefined
  useEffect(() => {
    if (!libId) return
    ensureLibraryFaces(libId)
    if (mine?.some((f) => f.id === libId)) return
    let live = true
    void getFontDetail(libId).then((f) => live && setDetail(f))
    return () => {
      live = false
    }
  }, [libId, mine])
  const std = STANDARD_FONTS.find((f) => f.value === value)
  const doc = docFonts?.find((d) => d.key === value)
  const label = std?.label ?? libFont?.family ?? doc?.label ?? (libId ? libId : value ? t('cmp.fontPicker.documentFont') : 'Helvetica')
  const faceCss: CSSProperties = std
    ? { fontFamily: std.css }
    : libId
      ? { fontFamily: `"${previewFamily(libId)}", system-ui, sans-serif` }
      : doc
        ? { fontFamily: `"${doc.family.replace(/["\\]/g, '')}", system-ui, sans-serif` }
        : {}

  return (
    <>
      <button
        ref={triggerRef}
        id={id}
        type="button"
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-label={`${t('common.font')}: ${label}`}
        title={title ?? label}
        onClick={() => setOpen((o) => !o)}
        onKeyDown={(e) => {
          if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault()
            setOpen(true)
          }
        }}
        className={clsx(
          'inline-flex min-w-0 shrink-0 items-center justify-between gap-1 rounded-md border border-neutral-300 bg-white text-start text-neutral-900 outline-none transition hover:border-neutral-400 focus-visible:border-brand-500 focus-visible:ring-2 focus-visible:ring-brand-500/30 disabled:cursor-not-allowed disabled:opacity-50 dark:border-neutral-600 dark:bg-neutral-800 dark:text-neutral-100',
          size === 'sm' ? 'h-7 w-36 px-2 text-xs' : 'h-9 w-full px-2.5 text-sm',
          className,
        )}
      >
        <span className="min-w-0 flex-1 truncate" style={faceCss}>
          {label}
        </span>
        <ChevronDown size={14} className="shrink-0 opacity-60" aria-hidden />
      </button>
      {open && (
        <FontPopover
          anchor={triggerRef}
          listId={listId}
          value={value}
          mine={mine ?? []}
          seeding={seeding}
          docFonts={docFonts ?? []}
          onClose={(refocus) => {
            setOpen(false)
            if (refocus) triggerRef.current?.focus()
          }}
          onPick={(v, info) => {
            onChange(v, info)
            setOpen(false)
            triggerRef.current?.focus()
          }}
        />
      )}
    </>
  )
}

function FontPopover({
  anchor,
  listId,
  value,
  mine,
  seeding,
  docFonts,
  onClose,
  onPick,
}: {
  anchor: React.RefObject<HTMLButtonElement | null>
  listId: string
  value: string
  mine: LibraryFont[]
  seeding: boolean
  docFonts: PickerDocFont[]
  onClose: (refocus: boolean) => void
  onPick: FontPickerProps['onChange']
}) {
  const t = useT()
  const panelRef = useRef<HTMLDivElement>(null)
  const listRef = useRef<HTMLDivElement>(null)
  const [pos, setPos] = useState<{ top: number; left: number; width: number; height: number } | null>(null)
  const [q, setQ] = useState('')
  const [category, setCategory] = useState('')
  const [script, setScript] = useState('')
  const [meta, setMeta] = useState<FontMeta | null>(null)
  const [scrollTop, setScrollTop] = useState(0)
  const [active, setActive] = useState(-1)
  const [failed, setFailed] = useState<Record<string, string>>({})
  const [online, setOnline] = useState(() => (typeof navigator === 'undefined' ? true : navigator.onLine))
  const busy = useMyFonts((s) => s.busy)
  const install = useMyFonts((s) => s.install)
  const dq = useDebounced(q.trim(), 200)
  const cat = useCatalog(true, dq, category, script)

  useEffect(() => {
    getFontMeta().then(setMeta, () => undefined)
    const on = () => setOnline(true)
    const off = () => setOnline(false)
    window.addEventListener('online', on)
    window.addEventListener('offline', off)
    return () => {
      window.removeEventListener('online', on)
      window.removeEventListener('offline', off)
    }
  }, [])

  // position: below the trigger (above when there is no room), inside the viewport, RTL-aware
  useLayoutEffect(() => {
    const place = () => {
      const el = anchor.current
      if (!el) return
      const r = el.getBoundingClientRect()
      const vw = window.innerWidth
      const vh = window.innerHeight
      const width = Math.min(PANEL_W, vw - 16)
      const below = vh - r.bottom - 12
      const above = r.top - 12
      const height = Math.min(480, Math.max(below, above))
      const top = below >= Math.min(320, above) ? r.bottom + 4 : Math.max(8, r.top - 4 - height)
      const rtl = getComputedStyle(el).direction === 'rtl'
      const left = Math.min(Math.max(8, rtl ? r.right - width : r.left), vw - width - 8)
      setPos({ top, left, width, height })
    }
    place()
    window.addEventListener('resize', place)
    window.addEventListener('scroll', place, true)
    return () => {
      window.removeEventListener('resize', place)
      window.removeEventListener('scroll', place, true)
    }
  }, [anchor])

  // close on a click outside
  useEffect(() => {
    const down = (e: PointerEvent) => {
      const n = e.target as Node
      if (panelRef.current?.contains(n) || anchor.current?.contains(n)) return
      onClose(false)
    }
    document.addEventListener('pointerdown', down, true)
    return () => document.removeEventListener('pointerdown', down, true)
  }, [anchor, onClose])

  const filtering = !!(dq || category || script)
  const total = meta?.total ?? 0
  const rows = useMemo<Row[]>(() => {
    const out: Row[] = []
    const byFilter = (f: LibraryFont) => (!dq || matches(f.family, dq)) && (!category || f.category === category) && (!script || f.scripts.includes(script))
    if (!category && !script) {
      const std = STANDARD_FONTS.filter((f) => !dq || matches(f.label, dq))
      if (std.length) {
        out.push({ kind: 'header', label: translate('cmp.fontPicker.standard') })
        std.forEach((f) => out.push({ kind: 'std', ...f }))
      }
    }
    const myRows = [...mine].sort((a, b) => (a.rank || 1e9) - (b.rank || 1e9)).filter(byFilter)
    if (myRows.length || (seeding && !filtering)) {
      out.push({ kind: 'header', label: `${translate('common.myFonts')} (${myRows.length})`, note: seeding ? translate('cmp.fontPicker.addingStarterFonts') : undefined })
      myRows.forEach((f) => out.push({ kind: 'lib', font: f, section: 'mine' }))
    }
    if (!category && !script) {
      const docs = docFonts.filter((d) => !dq || matches(d.label, dq))
      if (docs.length) {
        out.push({ kind: 'header', label: translate('cmp.fontPicker.documentFonts') })
        docs.forEach((d) => out.push({ kind: 'doc', opt: d }))
      }
    }
    const n = cat.total
    // The catalog request failed, timed out, or the server has no catalog at all (0 fonts, no filter).
    const unavailable = (n == null && (!!cat.error || cat.stalled)) || (n === 0 && !filtering)
    out.push({
      kind: 'header',
      label: unavailable ? translate('cmp.fontPicker.allFontsPlain') : filtering && n != null ? translate('cmp.fontPicker.matchingFonts', { count: n.toLocaleString() }) : translate('cmp.fontPicker.allFonts', { count: (n ?? total).toLocaleString() }),
    })
    if (!online) out.push({ kind: 'status', tone: 'warn', text: translate('cmp.fontPicker.offline') })
    else if (meta?.offline) out.push({ kind: 'status', tone: 'warn', text: translate('cmp.fontPicker.serverOffline') })
    if (unavailable) out.push({ kind: 'status', tone: 'error', text: translate('cmp.fontPicker.unavailable'), detail: cat.error ?? undefined, retry: cat.retry })
    else if (n == null) for (let i = 0; i < 8; i++) out.push({ kind: 'slot', index: i })
    else if (n === 0) out.push({ kind: 'status', text: translate('cmp.fontPicker.noMatch') })
    else
      for (let i = 0; i < n; i++) {
        const f = cat.items[i]
        out.push(f ? { kind: 'lib', font: f, section: 'all' } : { kind: 'slot', index: i })
      }
    return out
  }, [mine, seeding, docFonts, dq, category, script, filtering, cat.total, cat.items, cat.error, cat.stalled, cat.retry, total, online, meta])

  // the visible window of the virtualised list
  const listH = Math.max(120, (pos?.height ?? 400) - 128)
  const first = Math.max(0, Math.floor(scrollTop / ROW) - OVERSCAN)
  const last = Math.min(rows.length, Math.ceil((scrollTop + listH) / ROW) + OVERSCAN)
  const visible = rows.slice(first, last)

  // fetch the catalog pages that visible placeholder rows belong to
  const { fetchPage } = cat
  useEffect(() => {
    const pages = new Set<number>()
    for (const r of visible) if (r.kind === 'slot' && cat.total != null) pages.add(Math.floor(r.index / PAGE))
    pages.forEach((p) => fetchPage(p))
  }, [visible, fetchPage, cat.total])

  // start on the current font
  const didScroll = useRef(false)
  useEffect(() => {
    if (didScroll.current || !pos) return
    const i = rows.findIndex((r) => rowValue(r) === value)
    if (i < 0) return
    didScroll.current = true
    setActive(i)
    const el = listRef.current
    if (el) el.scrollTop = Math.max(0, i * ROW - ROW * 2)
  }, [rows, value, pos])

  const scrollTo = (i: number) => {
    const el = listRef.current
    if (!el) return
    if (i * ROW < el.scrollTop) el.scrollTop = i * ROW - ROW
    else if ((i + 1) * ROW > el.scrollTop + el.clientHeight) el.scrollTop = (i + 1) * ROW - el.clientHeight + 4
  }
  const move = (from: number, dir: 1 | -1, steps = 1) => {
    let i = from
    let left = steps
    let lastOk = from
    while (left > 0) {
      i += dir
      if (i < 0 || i >= rows.length) break
      if (selectable(rows[i])) {
        lastOk = i
        left--
      }
    }
    if (lastOk !== from || !selectable(rows[from])) {
      setActive(lastOk)
      scrollTo(lastOk)
    }
  }

  const choose = async (r: Row) => {
    if (r.kind === 'std') return onPick(r.value, {})
    if (r.kind === 'doc') return onPick(r.opt.key, { doc: r.opt })
    if (r.kind !== 'lib') return
    const f = r.font
    const have = f.installed || mine.some((m) => m.id === f.id)
    if (have) return onPick(f.font, { library: mine.find((m) => m.id === f.id) ?? f })
    if (busy[f.id]) return
    if (!navigator.onLine) {
      setFailed((s) => ({ ...s, [f.id]: translate('cmp.fontPicker.offline') }))
      toast.error(translate('cmp.fontPicker.couldNotDownload', { family: f.family }), translate('cmp.fontPicker.offline'))
      return
    }
    setFailed((s) => {
      const n = { ...s }
      delete n[f.id]
      return n
    })
    try {
      const got = await install(f.id)
      onPick(got.font, { library: got })
    } catch (e) {
      const msg = e instanceof TypeError ? translate('cmp.fontPicker.offline') : fontError(e)
      setFailed((s) => ({ ...s, [f.id]: msg }))
      toast.error(translate('cmp.fontPicker.couldNotDownload', { family: f.family }), msg)
    }
  }

  const onKey = (e: ReactKeyboardEvent) => {
    const page = Math.max(1, Math.floor(listH / ROW) - 1)
    switch (e.key) {
      case 'ArrowDown':
        e.preventDefault()
        move(active, 1)
        break
      case 'ArrowUp':
        e.preventDefault()
        move(active, -1)
        break
      case 'PageDown':
        e.preventDefault()
        move(active, 1, page)
        break
      case 'PageUp':
        e.preventDefault()
        move(active, -1, page)
        break
      case 'Home':
        if (e.ctrlKey) {
          e.preventDefault()
          move(-1, 1)
        }
        break
      case 'End':
        if (e.ctrlKey) {
          e.preventDefault()
          move(rows.length, -1)
        }
        break
      case 'Enter': {
        e.preventDefault()
        const r = rows[active]
        if (selectable(r)) void choose(r)
        break
      }
      case 'Escape':
        e.preventDefault()
        e.stopPropagation()
        onClose(true)
        break
      case 'Tab':
        break
      default:
        e.stopPropagation() // typing must not trigger viewer shortcuts
    }
  }

  const scriptOptions = meta ? [...MAIN_SCRIPTS.filter((s) => meta.scripts.some((m) => m.id === s)), ...meta.scripts.map((m) => m.id).filter((s) => !MAIN_SCRIPTS.includes(s)).sort()] : MAIN_SCRIPTS
  const chip = (on: boolean) =>
    clsx(
      'shrink-0 rounded-full border px-2 py-0.5 text-[11px] font-medium transition',
      on ? 'border-brand-500 bg-brand-50 text-brand-700 dark:bg-brand-900/40 dark:text-brand-200' : 'border-neutral-300 text-neutral-600 hover:bg-neutral-100 dark:border-neutral-600 dark:text-neutral-300 dark:hover:bg-neutral-800',
    )
  const activeId = active >= 0 && selectable(rows[active]) ? `${listId}-${active}` : undefined

  if (typeof document === 'undefined' || !pos) return null
  return createPortal(
    <div
      ref={panelRef}
      role="dialog"
      aria-label={t('cmp.fontPicker.chooseAFont')}
      className="fixed z-[120] flex flex-col overflow-hidden rounded-lg border border-neutral-200 bg-white text-neutral-900 shadow-xl dark:border-neutral-700 dark:bg-neutral-900 dark:text-neutral-100"
      style={{ top: pos.top, left: pos.left, width: pos.width, height: pos.height }}
      onKeyDown={(e) => {
        if (e.key === 'Escape') {
          e.preventDefault()
          e.stopPropagation()
          onClose(true)
        }
      }}
    >
      <div className="flex flex-col gap-1.5 border-b border-neutral-200 p-2 dark:border-neutral-700">
        <label className="relative block">
          <span className="sr-only">{t('cmp.fontPicker.searchFonts')}</span>
          <Search size={14} className="pointer-events-none absolute start-2 top-1/2 -translate-y-1/2 text-neutral-400" aria-hidden />
          <input
            autoFocus
            type="search"
            role="combobox"
            aria-expanded
            aria-controls={listId}
            aria-autocomplete="list"
            aria-activedescendant={activeId}
            value={q}
            onChange={(e) => {
              setQ(e.target.value)
              setActive(-1)
              if (listRef.current) listRef.current.scrollTop = 0
            }}
            onKeyDown={onKey}
            placeholder={t('cmp.fontPicker.searchCount', { count: (total || 2000).toLocaleString() })}
            className="h-8 w-full rounded-md border border-neutral-300 bg-white ps-7 pe-2 text-sm outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-500/30 dark:border-neutral-600 dark:bg-neutral-800"
          />
        </label>
        <div className="flex flex-wrap items-center gap-1" role="group" aria-label={t('common.category')}>
          <button type="button" aria-pressed={!category} className={chip(!category)} onClick={() => setCategory('')}>
            {t('cmp.fontPicker.all')}
          </button>
          {CATEGORIES.map((c) => (
            <button key={c} type="button" aria-pressed={category === c} className={chip(category === c)} onClick={() => setCategory(category === c ? '' : c)}>
              {CATEGORY_NAMES[c]}
            </button>
          ))}
        </div>
        <div className="flex items-center gap-1">
          <button type="button" aria-pressed={script === 'arabic'} className={chip(script === 'arabic')} onClick={() => setScript(script === 'arabic' ? '' : 'arabic')}>
            {scriptName('arabic')} · عربي
          </button>
          <label className="sr-only" htmlFor={`${listId}-script`}>
            {t('cmp.fontPicker.script')}
          </label>
          <select
            id={`${listId}-script`}
            value={script}
            onChange={(e) => setScript(e.target.value)}
            className="h-6 min-w-0 flex-1 rounded-md border border-neutral-300 bg-white px-1 text-[11px] text-neutral-700 dark:border-neutral-600 dark:bg-neutral-800 dark:text-neutral-200"
          >
            <option value="">{t('cmp.fontPicker.allScripts')}</option>
            {scriptOptions.map((s) => (
              <option key={s} value={s}>
                {scriptName(s)}
              </option>
            ))}
          </select>
        </div>
      </div>
      <div
        ref={listRef}
        id={listId}
        role="listbox"
        aria-label={t('common.fonts')}
        className="relative min-h-0 flex-1 overflow-y-auto overscroll-contain"
        onScroll={(e) => setScrollTop(e.currentTarget.scrollTop)}
      >
        <div style={{ height: rows.length * ROW, position: 'relative' }}>
          {visible.map((r, k) => {
            const i = first + k
            return (
              <div key={rowKey(r, i)} style={{ position: 'absolute', top: i * ROW, height: ROW, insetInline: 0 }}>
                <RowView
                  row={r}
                  id={`${listId}-${i}`}
                  selected={rowValue(r) === value}
                  active={i === active}
                  busy={r.kind === 'lib' && !!busy[r.font.id]}
                  failed={r.kind === 'lib' ? failed[r.font.id] : undefined}
                  installed={r.kind === 'lib' && (r.section === 'mine' || r.font.installed || mine.some((m) => m.id === r.font.id))}
                  script={script}
                  onHover={() => selectable(r) && setActive(i)}
                  onChoose={() => void choose(r)}
                />
              </div>
            )
          })}
        </div>
      </div>
    </div>,
    document.body,
  )
}

function rowValue(r: Row): string | null {
  if (r.kind === 'std') return r.value
  if (r.kind === 'lib') return r.font.font
  if (r.kind === 'doc') return r.opt.key
  return null
}

function rowKey(r: Row, i: number): string {
  if (r.kind === 'lib') return `${r.section}:${r.font.id}`
  if (r.kind === 'std') return `std:${r.value}`
  if (r.kind === 'doc') return `doc:${r.opt.key}`
  return `${r.kind}:${i}`
}

function RowView({
  row,
  id,
  selected,
  active,
  busy,
  failed,
  installed,
  script,
  onHover,
  onChoose,
}: {
  row: Row
  id: string
  selected: boolean
  active: boolean
  busy: boolean
  failed?: string
  installed: boolean
  script: string
  onHover: () => void
  onChoose: () => void
}) {
  const t = useT()
  const font = row.kind === 'lib' ? row.font : null
  const [ready, setReady] = useState(false)
  useEffect(() => {
    if (!font) return
    let live = true
    void loadPreviewFont(font).then((ok) => live && setReady(ok))
    return () => {
      live = false
    }
  }, [font])

  if (row.kind === 'header')
    return (
      <div className="flex h-full items-end justify-between gap-2 px-3 pb-1 text-[10px] font-semibold tracking-wide text-neutral-500 uppercase dark:text-neutral-400">
        <span className="truncate">{row.label}</span>
        {row.note && (
          <span className="flex shrink-0 items-center gap-1 font-normal normal-case">
            <LoaderCircle size={11} className="animate-spin" aria-hidden /> {row.note}
          </span>
        )}
      </div>
    )
  if (row.kind === 'slot')
    return (
      <div className="flex h-full items-center px-3" aria-hidden>
        <span className="h-3 w-2/5 animate-pulse rounded bg-neutral-200 dark:bg-neutral-700" />
      </div>
    )
  if (row.kind === 'status')
    return (
      <div className={clsx('flex h-full items-center gap-2 px-3 text-[11px]', row.tone === 'warn' ? 'text-amber-700 dark:text-amber-300' : row.tone === 'error' ? 'text-red-600 dark:text-red-400' : 'text-neutral-500')}>
        {row.tone === 'warn' && <WifiOff size={12} className="shrink-0" aria-hidden />}
        <span className="min-w-0 flex-1 truncate" title={row.detail ? `${row.text} (${row.detail})` : row.text} data-font-status>
          {row.text}
        </span>
        {row.retry && (
          <button type="button" onClick={row.retry} className="shrink-0 rounded border border-current px-1.5 py-0.5 font-medium" data-font-retry>
            {t('cmp.fontPicker.retry')}
          </button>
        )}
      </div>
    )

  const name = row.kind === 'std' ? row.label : row.kind === 'doc' ? row.opt.label : row.font.family
  const css: CSSProperties =
    row.kind === 'std'
      ? { fontFamily: row.css }
      : row.kind === 'doc'
        ? { fontFamily: `"${row.opt.family.replace(/["\\]/g, '')}", system-ui`, fontWeight: row.opt.bold ? 700 : 400, fontStyle: row.opt.italic ? 'italic' : 'normal' }
        : ready
          ? { fontFamily: `"${previewFamily(row.font.id)}", system-ui` }
          : {}
  // a short sample for families whose main script is not Latin (their names render in a fallback)
  const sample = font && (script ? script !== 'latin' : !font.scripts.includes('latin')) ? sampleFor(font, script).slice(0, 14) : ''
  return (
    <div
      id={id}
      role="option"
      aria-selected={selected}
      aria-busy={busy || undefined}
      onPointerMove={onHover}
      onPointerDown={(e) => e.preventDefault()}
      onClick={onChoose}
      title={failed ?? (font && !installed ? t('cmp.fontPicker.clickToDownload', { family: name }) : name)}
      className={clsx(
        'flex h-full cursor-pointer items-center gap-2 px-3 text-[15px]',
        active ? 'bg-brand-50 dark:bg-brand-900/30' : 'hover:bg-neutral-50 dark:hover:bg-neutral-800',
      )}
    >
      <span className={clsx('min-w-0 flex-1 truncate leading-tight', font && !ready && 'opacity-50')} style={css}>
        {name}
        {sample && (
          <span className="ms-2 inline-block text-neutral-500 dark:text-neutral-400">
            <bdi>{sample}</bdi>
          </span>
        )}
      </span>
      {row.kind === 'doc' && row.opt.note && <span className="shrink-0 text-[10px] text-neutral-400">{row.opt.note}</span>}
      {busy ? (
        <LoaderCircle size={14} className="shrink-0 animate-spin text-brand-600" aria-label={t('common.downloading')} />
      ) : failed ? (
        <span className="flex shrink-0 items-center gap-1 text-[10px] text-red-600 dark:text-red-400">
          <RotateCcw size={13} aria-hidden /> {t('common.tryAgain')}
        </span>
      ) : selected ? (
        <Check size={14} className="shrink-0 text-brand-600 dark:text-brand-400" aria-hidden />
      ) : font && !installed ? (
        <Download size={13} className="shrink-0 text-neutral-400" aria-label={t('cmp.fontPicker.notDownloaded')} />
      ) : null}
    </div>
  )
}
