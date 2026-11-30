/**
 * The left "All tools" panel of the viewer workspace. Open whenever a document is open: the list
 * of the main tools (grouped, coloured icon tiles, pinnable), "View more" for the whole catalog
 * with a search field, and tool views that act on the open document in place. Collapses to an
 * icon rail; on narrow windows it is an overlay drawer. Its width is remembered.
 */
import clsx from 'clsx'
import { ArrowUpRight, ChevronsLeft, ChevronsRight, LayoutGrid, Pin, PinOff, Search, X } from 'lucide-react'
import { lazy, Suspense, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { CATEGORY_LABELS, CATEGORY_ORDER } from '../../lib/tools'
import { useViewer } from '../store'
import { PanelLoading } from '../components/panelUi'
import { catalogRows, CONVERT_TARGETS, GROUP_LABELS, OTHER_TARGETS, PANEL_TOOLS, groupRows, rowById, searchRows, sectioned, type WsTool } from './catalog'
import { leavesDocument, rowActive, runRow } from './actions'
import { PanelHeader, Tile } from './parts'
import { PANEL_DEFAULT, PANEL_MAX, PANEL_MIN, useNarrow, useWorkspace } from './store'
import { useW } from './text'

const ConvertPanel = lazy(() => import('./ConvertPanel'))
const CombinePanel = lazy(() => import('./CombinePanel'))
const DocToolPanel = lazy(() => import('./DocToolPanel'))

/** Arrow keys / Home / End move between the rows of a list (roving focus on [data-ws-row]). */
function rowKeys(e: React.KeyboardEvent<HTMLElement>) {
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return
  const rows = Array.from(e.currentTarget.querySelectorAll<HTMLElement>('[data-ws-row]'))
  if (!rows.length) return
  e.preventDefault()
  const i = rows.indexOf(document.activeElement as HTMLElement)
  const n = e.key === 'Home' ? 0 : e.key === 'End' ? rows.length - 1 : e.key === 'ArrowDown' ? Math.min(rows.length - 1, i + 1) : Math.max(0, i - 1)
  rows[n]?.focus()
}

export default function ToolsPanel() {
  const w = useW()
  const collapsed = useWorkspace((s) => s.collapsed)
  const width = useWorkspace((s) => s.width)
  const drawerOpen = useWorkspace((s) => s.drawerOpen)
  const group = useWorkspace((s) => s.group)
  const narrow = useNarrow()
  const ws = useWorkspace.getState

  // Escape closes the drawer on narrow windows.
  useEffect(() => {
    if (!narrow || !drawerOpen) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !e.defaultPrevented) ws().setDrawerOpen(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [narrow, drawerOpen, ws])

  if (narrow) {
    return (
      <>
        <Rail onExpand={() => ws().setDrawerOpen(true)} expandLabel={w('ws.openTools', 'Open tools')} />
        {drawerOpen && (
          <>
            <button type="button" aria-label={w('ws.closeTools', 'Close tools')} className="v-fade-in absolute inset-0 z-40 bg-black/30 backdrop-blur-[1px]" onClick={() => ws().setDrawerOpen(false)} />
            <aside aria-label={GROUP_LABELS[group]} className="v-fade-in absolute inset-y-0 start-0 z-50 flex w-[min(88vw,340px)] flex-col border-e border-neutral-200 bg-white shadow-2xl dark:border-neutral-800 dark:bg-neutral-950">
              <PanelBody onClose={() => ws().setDrawerOpen(false)} closeLabel={w('ws.closeTools', 'Close tools')} />
            </aside>
          </>
        )}
      </>
    )
  }
  if (collapsed) return <Rail onExpand={() => ws().setCollapsed(false)} expandLabel={w('ws.expandTools', 'Show the tools panel')} />
  return (
    <aside aria-label={GROUP_LABELS[group]} className="relative flex h-full shrink-0 flex-col border-e border-neutral-200 bg-white dark:border-neutral-800 dark:bg-neutral-950" style={{ width }}>
      <PanelBody onClose={() => ws().setCollapsed(true)} closeLabel={w('ws.collapseTools', 'Collapse to icons')} collapse />
      <ResizeHandle />
    </aside>
  )
}

/** Header + current view (list, more, tool). */
function PanelBody({ onClose, closeLabel, collapse }: { onClose: () => void; closeLabel: string; collapse?: boolean }) {
  const w = useW()
  const view = useWorkspace((s) => s.view)
  const group = useWorkspace((s) => s.group)
  const ws = useWorkspace.getState
  const closeBtn = (
    <button type="button" onClick={onClose} aria-label={closeLabel} data-tip={closeLabel} data-tip-side="bottom" className="v-tip grid size-7 shrink-0 place-items-center rounded-md text-neutral-500 hover:bg-neutral-100 hover:text-neutral-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 dark:hover:bg-neutral-800 dark:hover:text-white">
      {collapse ? <ChevronsLeft size={16} className="rtl:rotate-180" /> : <X size={15} />}
    </button>
  )
  if (view.kind === 'tool') {
    const row = rowById(view.id)
    if (row) {
      const back = () => ws().setView({ kind: 'list' })
      return (
        <>
          <PanelHeader title={w(`ws.tool.${row.id}`, row.label)} icon={row.icon} category={row.category} onBack={group === 'convert' && row.id === 'convert' ? undefined : back} backLabel={w('ws.backToTools', 'Back to all tools')}>
            {closeBtn}
          </PanelHeader>
          <div className="min-h-0 flex-1 overflow-y-auto">
            <Suspense fallback={<PanelLoading />}>
              <ToolView key={row.id} row={row} />
            </Suspense>
          </div>
        </>
      )
    }
  }
  if (view.kind === 'more') {
    return (
      <>
        <PanelHeader title={w('ws.allTools', 'All tools')} onBack={() => ws().setView({ kind: 'list' })} backLabel={w('ws.back', 'Back')}>
          {closeBtn}
        </PanelHeader>
        <MoreList />
      </>
    )
  }
  return (
    <>
      <PanelHeader title={w(`ws.group.${group}`, GROUP_LABELS[group])}>{closeBtn}</PanelHeader>
      <ToolList />
    </>
  )
}

function ToolView({ row }: { row: WsTool }) {
  const a = row.action
  if (a.kind === 'panel' && a.panel === 'convert') return <ConvertPanel initial={[...CONVERT_TARGETS, ...OTHER_TARGETS].find((t) => `cat:${t.tool}` === row.id)?.id} />
  if (a.kind === 'panel' && a.panel === 'combine') return <CombinePanel />
  if (a.kind === 'doc') return <DocToolPanel row={row} />
  return null
}

function ToolList() {
  const w = useW()
  const group = useWorkspace((s) => s.group)
  const pins = useWorkspace((s) => s.pins)
  const mode = useViewer((s) => s.mode)
  const sections = useMemo(() => (group === 'all' ? sectioned(groupRows('all'), pins) : [{ key: group, label: '', rows: groupRows(group) }]), [group, pins])
  return (
    <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-3 pt-1" onKeyDown={rowKeys}>
      {sections.map((sec) => (
        <section key={sec.key} aria-label={sec.label || undefined} className="mt-2 first:mt-1">
          {sec.label && <h3 className="px-2 pb-1 pt-1 text-[10px] font-semibold uppercase tracking-wider text-neutral-400 dark:text-neutral-500">{w(`ws.section.${sec.key}`, sec.label)}</h3>}
          <ul className="flex flex-col gap-px">
            {sec.rows.map((r) => (
              <li key={r.id}>
                <Row row={r} active={rowActive(r, mode, null)} pinned={pins.includes(r.id)} />
              </li>
            ))}
          </ul>
        </section>
      ))}
      <div className="mt-2 border-t border-neutral-100 pt-2 dark:border-neutral-800">
        <button
          type="button"
          data-ws-row
          onClick={() => useWorkspace.getState().setView({ kind: 'more' })}
          className="flex w-full items-center gap-3 rounded-lg px-2 py-1.5 text-start text-sm font-medium text-brand-700 hover:bg-brand-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 dark:text-brand-300 dark:hover:bg-brand-950/40"
        >
          <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-neutral-100 text-neutral-600 dark:bg-neutral-800 dark:text-neutral-300" aria-hidden>
            <LayoutGrid size={16} />
          </span>
          {w('ws.viewMore', 'View more')}
        </button>
      </div>
    </div>
  )
}

function Row({ row, active, pinned }: { row: WsTool; active: boolean; pinned: boolean }) {
  const w = useW()
  const navigate = useNavigate()
  const label = w(`ws.tool.${row.id}`, row.label)
  const leaves = leavesDocument(row)
  const desc = w(`ws.desc.${row.id}`, row.desc) + (leaves ? ` ${w('ws.leavesHint', '(Opens its own page.)')}` : '')
  return (
    <div className={clsx('group/row relative flex items-center rounded-lg transition-colors', active ? 'bg-brand-50 dark:bg-brand-950/40' : 'hover:bg-neutral-100 dark:hover:bg-neutral-900')}>
      <button
        type="button"
        data-ws-row
        aria-current={active ? 'true' : undefined}
        aria-description={desc}
        onClick={() => runRow(row, navigate)}
        data-tip={label}
        data-tip-desc={desc}
        data-tip-side="right"
        className={clsx('v-tip relative flex min-w-0 flex-1 items-center gap-3 rounded-lg px-2 py-1.5 text-start text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500', active ? 'font-semibold text-brand-800 dark:text-brand-100' : 'text-neutral-800 dark:text-neutral-200')}
      >
        <Tile icon={row.icon} category={row.category} />
        <span className="min-w-0 flex-1 truncate">{label}</span>
        {leaves && <ArrowUpRight size={13} className="shrink-0 text-neutral-400 rtl:-scale-x-100" aria-label={w('ws.leavesShort', 'Opens its own page')} />}
      </button>
      <button
        type="button"
        onClick={() => useWorkspace.getState().togglePin(row.id)}
        aria-label={pinned ? w('ws.unpin', 'Unpin {name}', { name: label }) : w('ws.pin', 'Pin {name} to the top', { name: label })}
        aria-pressed={pinned}
        className={clsx(
          'me-1 grid size-7 shrink-0 place-items-center rounded-md text-neutral-400 transition hover:bg-neutral-200 hover:text-neutral-800 focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 dark:hover:bg-neutral-800 dark:hover:text-white',
          pinned ? 'text-brand-600 opacity-100 dark:text-brand-300' : 'opacity-0 group-hover/row:opacity-100',
        )}
      >
        {pinned ? <PinOff size={13} /> : <Pin size={13} />}
      </button>
    </div>
  )
}

/** "View more": every catalog tool, searchable, grouped by category. */
function MoreList() {
  const w = useW()
  const [q, setQ] = useState('')
  const pins = useWorkspace((s) => s.pins)
  const mode = useViewer((s) => s.mode)
  const all = useMemo(() => catalogRows(), [])
  const searchable = useMemo(() => [...PANEL_TOOLS, ...all], [all])
  const inputRef = useRef<HTMLInputElement>(null)
  useEffect(() => inputRef.current?.focus(), [])
  const found = useMemo(() => (q.trim() ? searchRows(q, searchable, 200) : null), [q, searchable])
  const byCat = useMemo(() => CATEGORY_ORDER.map((c) => ({ c, rows: all.filter((r) => r.category === c) })).filter((g) => g.rows.length), [all])
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="p-2">
        <label className="relative block">
          <span className="sr-only">{w('ws.searchTools', 'Search tools')}</span>
          <Search size={14} className="pointer-events-none absolute start-2.5 top-1/2 -translate-y-1/2 text-neutral-400" />
          <input
            ref={inputRef}
            type="search"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => {
              e.stopPropagation()
              if (e.key === 'ArrowDown') {
                e.preventDefault()
                e.currentTarget.closest('.flex-col')?.querySelector<HTMLElement>('[data-ws-row]')?.focus()
              }
            }}
            placeholder={w('ws.searchToolsPh', 'Search all tools')}
            className="h-8 w-full rounded-lg border border-neutral-300 bg-white ps-8 pe-2 text-xs outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-500/30 dark:border-neutral-700 dark:bg-neutral-900"
          />
        </label>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-3" onKeyDown={rowKeys}>
        {found ? (
          found.length ? (
            <ul className="flex flex-col gap-px">
              {found.map((r) => (
                <li key={r.id}>
                  <Row row={r} active={rowActive(r, mode, null)} pinned={pins.includes(r.id)} />
                </li>
              ))}
            </ul>
          ) : (
            <p className="px-2 py-6 text-center text-xs text-neutral-500">{w('ws.noTools', 'No tools match “{q}”.', { q })}</p>
          )
        ) : (
          <>
          <section className="mt-0">
            <h3 className="px-2 pb-1 pt-1 text-[10px] font-semibold uppercase tracking-wider text-neutral-400 dark:text-neutral-500">{w('ws.panelRows', 'Document panels')}</h3>
            <ul className="flex flex-col gap-px">
              {PANEL_TOOLS.map((r) => (
                <li key={r.id}>
                  <Row row={r} active={false} pinned={pins.includes(r.id)} />
                </li>
              ))}
            </ul>
          </section>
          {byCat.map((g) => (
            <section key={g.c} className="mt-2">
              <h3 className="px-2 pb-1 pt-1 text-[10px] font-semibold uppercase tracking-wider text-neutral-400 dark:text-neutral-500">{CATEGORY_LABELS[g.c]}</h3>
              <ul className="flex flex-col gap-px">
                {g.rows.map((r) => (
                  <li key={r.id}>
                    <Row row={r} active={false} pinned={pins.includes(r.id)} />
                  </li>
                ))}
              </ul>
            </section>
          ))}
          </>
        )}
      </div>
    </div>
  )
}

/** Collapsed panel: icon tiles of the current group with tooltips, plus expand. */
function Rail({ onExpand, expandLabel }: { onExpand: () => void; expandLabel: string }) {
  const w = useW()
  const navigate = useNavigate()
  const group = useWorkspace((s) => s.group)
  const pins = useWorkspace((s) => s.pins)
  const mode = useViewer((s) => s.mode)
  const rows = useMemo(() => {
    const base = groupRows(group)
    const pinned = pins.map((id) => rowById(id)).filter((r): r is WsTool => !!r && !base.some((b) => b.id === r.id))
    return [...pinned, ...base]
  }, [group, pins])
  return (
    <nav aria-label={w(`ws.group.${group}`, GROUP_LABELS[group])} className="flex h-full w-12 shrink-0 flex-col items-center gap-1 overflow-y-auto border-e border-neutral-200 bg-white py-2 [scrollbar-width:none] dark:border-neutral-800 dark:bg-neutral-950" onKeyDown={rowKeys}>
      <button type="button" onClick={onExpand} aria-label={expandLabel} data-tip={expandLabel} data-tip-side="right" className="v-tip mb-1 grid size-8 shrink-0 place-items-center rounded-md text-neutral-500 hover:bg-neutral-100 hover:text-neutral-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 dark:hover:bg-neutral-800 dark:hover:text-white">
        <ChevronsRight size={16} className="rtl:rotate-180" />
      </button>
      {rows.map((r) => {
        const active = rowActive(r, mode, null)
        return (
          <button
            key={r.id}
            type="button"
            data-ws-row
            onClick={() => runRow(r, navigate)}
            aria-label={w(`ws.tool.${r.id}`, r.label)}
            aria-current={active ? 'true' : undefined}
            data-tip={w(`ws.tool.${r.id}`, r.label)}
            data-tip-desc={w(`ws.desc.${r.id}`, r.desc)}
            data-tip-side="right"
            className={clsx('v-tip grid size-9 shrink-0 place-items-center rounded-lg transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500', active ? 'bg-brand-50 ring-1 ring-brand-300 dark:bg-brand-950/50 dark:ring-brand-800' : 'hover:bg-neutral-100 dark:hover:bg-neutral-900')}
          >
            <Tile icon={r.icon} category={r.category} size="sm" />
          </button>
        )
      })}
    </nav>
  )
}

/** Drag (or arrow keys) to resize the panel; double-click resets the width. */
function ResizeHandle() {
  const w = useW()
  const width = useWorkspace((s) => s.width)
  const set = useWorkspace.getState().setWidth
  const [drag, setDrag] = useState(false)
  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label={w('ws.resize', 'Resize the tools panel')}
      aria-valuemin={PANEL_MIN}
      aria-valuemax={PANEL_MAX}
      aria-valuenow={width}
      tabIndex={0}
      onKeyDown={(e) => {
        const rtl = getComputedStyle(e.currentTarget).direction === 'rtl'
        const grow = rtl ? 'ArrowLeft' : 'ArrowRight'
        const shrink = rtl ? 'ArrowRight' : 'ArrowLeft'
        if (e.key === grow || e.key === shrink) {
          e.preventDefault()
          set(width + (e.key === grow ? 16 : -16))
        } else if (e.key === 'Home') set(PANEL_MIN)
        else if (e.key === 'End') set(PANEL_MAX)
      }}
      onDoubleClick={() => set(PANEL_DEFAULT)}
      onPointerDown={(e) => {
        e.preventDefault()
        const el = e.currentTarget
        el.setPointerCapture(e.pointerId)
        const aside = el.parentElement
        const rect = aside?.getBoundingClientRect()
        const rtl = getComputedStyle(el).direction === 'rtl'
        setDrag(true)
        const move = (ev: PointerEvent) => {
          if (!rect) return
          set(rtl ? rect.right - ev.clientX : ev.clientX - rect.left)
        }
        const up = () => {
          setDrag(false)
          el.removeEventListener('pointermove', move)
          el.removeEventListener('pointerup', up)
          el.removeEventListener('pointercancel', up)
        }
        el.addEventListener('pointermove', move)
        el.addEventListener('pointerup', up)
        el.addEventListener('pointercancel', up)
      }}
      className={clsx('absolute inset-y-0 -end-1 z-10 w-2 cursor-col-resize outline-none transition-colors focus-visible:bg-brand-500/40', drag ? 'bg-brand-500/40' : 'hover:bg-brand-500/25')}
    />
  )
}
