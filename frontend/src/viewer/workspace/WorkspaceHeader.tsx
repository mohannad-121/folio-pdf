/**
 * Workspace header under the document tabs: mode tabs (All tools / Edit / Convert / E-Sign /
 * Review / Protect), the "Find text, tools, or help" box and Share.
 */
import clsx from 'clsx'
import { BookOpen, FileSearch, Keyboard, Search, Settings2, Share2, Sparkles, X } from 'lucide-react'
import { useId, useMemo, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { useNavigate } from 'react-router-dom'
import { useHeaderSlot } from './headerSlot'
import { useViewer } from '../store'
import { catalogRows, EXTRA_TOOLS, GROUP_LABELS, GROUP_ORDER, searchRows, WORKSPACE_TOOLS, type WsGroup, type WsTool } from './catalog'
import { runRow } from './actions'
import { Tile } from './parts'
import { useWorkspace } from './store'
import { useW } from './text'

const README_URL = 'https://github.com/mohannad-121/folio-pdf#readme'

export default function WorkspaceHeader({ onShare }: { onShare?: () => void }) {
  const w = useW()
  const group = useWorkspace((s) => s.group)
  const listRef = useRef<HTMLDivElement>(null)
  const select = (g: WsGroup) => useWorkspace.getState().setGroup(g)
  const onKey = (e: React.KeyboardEvent, i: number) => {
    let to = -1
    if (e.key === 'ArrowRight') to = (i + 1) % GROUP_ORDER.length
    else if (e.key === 'ArrowLeft') to = (i - 1 + GROUP_ORDER.length) % GROUP_ORDER.length
    else if (e.key === 'Home') to = 0
    else if (e.key === 'End') to = GROUP_ORDER.length - 1
    if (to < 0) return
    e.preventDefault()
    const rtl = getComputedStyle(e.currentTarget).direction === 'rtl'
    if (rtl && (e.key === 'ArrowRight' || e.key === 'ArrowLeft')) to = e.key === 'ArrowRight' ? (i - 1 + GROUP_ORDER.length) % GROUP_ORDER.length : (i + 1) % GROUP_ORDER.length
    select(GROUP_ORDER[to])
    listRef.current?.querySelectorAll<HTMLElement>('[role="tab"]')[to]?.focus()
  }
  // Inside the document tab strip when it exists (one row), otherwise its own bar.
  const slot = useHeaderSlot((s) => s.el)
  const inline = !!slot
  const content = (
    <>
      <div ref={listRef} role="tablist" aria-label={w('ws.modes', 'Workspace')} className="flex min-w-0 shrink items-center gap-0.5 overflow-x-auto [scrollbar-width:none]">
        {GROUP_ORDER.map((g, i) => (
          <button
            key={g}
            type="button"
            role="tab"
            aria-selected={group === g}
            tabIndex={group === g ? 0 : -1}
            onClick={() => select(g)}
            onKeyDown={(e) => onKey(e, i)}
            className={clsx(
              'relative shrink-0 rounded-md transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500',
              inline ? 'h-7 px-2 text-[13px]' : 'h-8 px-2.5 text-sm',
              group === g ? clsx('font-semibold text-neutral-900 after:absolute after:inset-x-2 after:h-0.5 after:rounded-full after:bg-brand-600 dark:text-white dark:after:bg-brand-400', inline ? 'after:-bottom-0.5' : 'after:-bottom-1') : 'text-neutral-600 hover:bg-neutral-200/70 hover:text-neutral-900 dark:text-neutral-400 dark:hover:bg-neutral-800 dark:hover:text-white',
            )}
          >
            {w(`ws.group.${g}`, GROUP_LABELS[g])}
          </button>
        ))}
      </div>
      {!inline && <div className="min-w-0 flex-1" />}
      <FindBox compact={inline} />
      {onShare && (
        <button type="button" onClick={onShare} data-tip={w('ws.share', 'Share')} data-tip-desc={w('ws.shareDesc', 'Share a link to this document or invite people to comment.')} className={clsx('v-tip relative inline-flex shrink-0 items-center gap-1.5 rounded-lg bg-brand-600 font-medium text-white shadow-sm hover:bg-brand-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 focus-visible:ring-offset-1 dark:focus-visible:ring-offset-neutral-950', inline ? 'h-7 px-2.5 text-[13px]' : 'h-8 px-3 text-sm')}>
          <Share2 size={inline ? 14 : 15} />
          <span className="hidden sm:inline">{w('ws.share', 'Share')}</span>
        </button>
      )}
    </>
  )
  if (slot) return createPortal(content, slot)
  return <div className="flex h-10 shrink-0 items-center gap-2 border-b border-neutral-200 bg-white px-2 dark:border-neutral-800 dark:bg-neutral-950">{content}</div>
}

interface Option {
  id: string
  label: string
  hint?: string
  icon: ReactNode
  run: () => void
}

/** Open the Find panel with `q` and run the search. */
function findInDocument(q: string) {
  const s = useViewer.getState()
  s.setReplaceOpen(false)
  // Drop the previous query's hits too, so the panel cannot jump to stale matches.
  s.setSearch({ query: q, hits: [], index: -1, running: false })
  // Remount the panel so it picks up the query, then run it.
  s.setSidebar(false)
  requestAnimationFrame(() => {
    useViewer.getState().setSidebar(true, 'search')
    requestAnimationFrame(() => {
      const input = document.querySelector<HTMLInputElement>('[data-search-input]')
      if (!input) return
      input.focus()
      // A synthetic Enter keydown never submits a form: submit it the way the user would.
      input.form?.requestSubmit()
    })
  })
}

function FindBox({ compact = false }: { compact?: boolean }) {
  const w = useW()
  const navigate = useNavigate()
  const [q, setQ] = useState('')
  const [open, setOpen] = useState(false)
  const [index, setIndex] = useState(0)
  const [expanded, setExpanded] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)
  const listId = useId()
  const rows = useMemo<WsTool[]>(() => [...WORKSPACE_TOOLS, ...EXTRA_TOOLS, ...catalogRows()], [])

  const options = useMemo<Option[]>(() => {
    const text = q.trim()
    const out: Option[] = []
    if (text) out.push({ id: 'find', label: w('ws.findIn', 'Find “{q}” in this document', { q: text }), icon: <FileSearch size={15} />, run: () => findInDocument(text) })
    for (const r of searchRows(text, rows, text ? 7 : 6)) out.push({ id: `tool:${r.id}`, label: w(`ws.tool.${r.id}`, r.label), hint: w(`ws.desc.${r.id}`, r.desc), icon: <Tile icon={r.icon} category={r.category} size="sm" />, run: () => runRow(r, navigate) })
    const help: Option[] = [
      { id: 'help:keys', label: w('ws.helpKeys', 'Keyboard shortcuts'), icon: <Keyboard size={15} />, run: () => useViewer.getState().setDialog('shortcuts') },
      { id: 'help:toolbar', label: w('ws.helpToolbar', 'Customize the toolbar'), icon: <Settings2 size={15} />, run: () => useViewer.getState().setDialog('customize-toolbar') },
      { id: 'help:new', label: w('ws.helpNew', 'What’s new'), icon: <Sparkles size={15} />, run: () => useViewer.getState().setDialog('whats-new') },
      {
        id: 'help:docs',
        label: w('ws.helpDocs', 'Documentation'),
        icon: <BookOpen size={15} />,
        run: () => {
          const bridge = window.folioDesktop
          if (bridge) void bridge.openExternal(README_URL)
          else window.open(README_URL, '_blank', 'noopener')
        },
      },
    ]
    const words = text.toLowerCase().split(/\s+/).filter(Boolean)
    const helpHits = words.length ? help.filter((h) => words.every((x) => `${h.label} help`.toLowerCase().includes(x))) : help.slice(0, 2)
    return [...out, ...helpHits]
  }, [q, rows, navigate, w])

  const choose = (o: Option | undefined) => {
    if (!o) return
    o.run()
    setOpen(false)
    setQ('')
    setExpanded(false)
    inputRef.current?.blur()
  }
  const active = Math.min(index, options.length - 1)

  return (
    <div className={clsx('relative shrink-0', expanded ? 'w-[min(22rem,60vw)]' : compact ? 'w-9 lg:w-44 xl:w-60' : 'w-9 md:w-64 lg:w-80')}>
      <button type="button" aria-label={w('ws.findPh', 'Find text, tools, or help')} onClick={() => (setExpanded(true), requestAnimationFrame(() => inputRef.current?.focus()))} className={clsx('grid place-items-center rounded-md text-neutral-500 hover:bg-neutral-100 dark:hover:bg-neutral-900', compact ? 'size-7 lg:hidden' : 'size-9 md:hidden', expanded && 'hidden')}>
        <Search size={16} />
      </button>
      <div className={clsx('relative', !expanded && (compact ? 'hidden lg:block' : 'hidden md:block'))}>
        <Search size={14} className="pointer-events-none absolute start-2.5 top-1/2 -translate-y-1/2 text-neutral-400" />
        <input
          ref={inputRef}
          type="text"
          role="combobox"
          aria-expanded={open && options.length > 0}
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={open && options[active] ? `${listId}-${active}` : undefined}
          aria-label={w('ws.findPh', 'Find text, tools, or help')}
          placeholder={w('ws.findPh', 'Find text, tools, or help')}
          value={q}
          onChange={(e) => {
            setQ(e.target.value)
            setOpen(true)
            setIndex(0)
          }}
          onFocus={() => setOpen(true)}
          onBlur={() =>
            setTimeout(() => {
              setOpen(false)
              if (!q) setExpanded(false)
            }, 120)
          }
          onKeyDown={(e) => {
            e.stopPropagation()
            if (e.key === 'ArrowDown') {
              e.preventDefault()
              setOpen(true)
              setIndex((i) => Math.min(options.length - 1, i + 1))
            } else if (e.key === 'ArrowUp') {
              e.preventDefault()
              setIndex((i) => Math.max(0, i - 1))
            } else if (e.key === 'Enter') {
              e.preventDefault()
              choose(options[active])
            } else if (e.key === 'Escape') {
              setOpen(false)
              setQ('')
              setExpanded(false)
              e.currentTarget.blur()
            }
          }}
          className={clsx(compact ? 'h-7' : 'h-8', 'w-full rounded-lg border border-neutral-200 bg-neutral-50 ps-8 pe-7 text-xs text-neutral-900 outline-none transition placeholder:text-neutral-400 focus:border-brand-500 focus:bg-white focus:ring-2 focus:ring-brand-500/30 dark:border-neutral-800 dark:bg-neutral-900 dark:text-neutral-100 dark:focus:bg-neutral-950')}
        />
        {q && (
          <button type="button" aria-label={w('ws.clear', 'Clear')} onMouseDown={(e) => e.preventDefault()} onClick={() => setQ('')} className="absolute end-1.5 top-1/2 grid size-5 -translate-y-1/2 place-items-center rounded text-neutral-400 hover:text-neutral-700 dark:hover:text-white">
            <X size={12} />
          </button>
        )}
      </div>
      {open && options.length > 0 && (expanded || window.matchMedia?.('(min-width: 768px)').matches) && (
        <ul id={listId} role="listbox" className="v-fade-in absolute end-0 top-full z-[70] mt-1 max-h-[70vh] w-[min(22rem,92vw)] overflow-y-auto rounded-xl border border-neutral-200 bg-white p-1 shadow-2xl dark:border-neutral-700 dark:bg-neutral-900">
          {options.map((o, i) => {
            const headed = i === 0 || o.id.split(':')[0] !== options[i - 1].id.split(':')[0]
            const kind = o.id.split(':')[0]
            return (
              <li key={o.id} role="presentation">
                {headed && kind !== 'find' && <div className="px-2 pb-0.5 pt-1.5 text-[10px] font-semibold uppercase tracking-wide text-neutral-400">{kind === 'tool' ? w('ws.tools', 'Tools') : w('ws.help', 'Help')}</div>}
                <div
                  id={`${listId}-${i}`}
                  role="option"
                  aria-selected={i === active}
                  onMouseDown={(e) => e.preventDefault()}
                  onMouseEnter={() => setIndex(i)}
                  onClick={() => choose(o)}
                  className={clsx('flex cursor-pointer items-center gap-2.5 rounded-lg px-2 py-1.5 text-xs', i === active ? 'bg-brand-50 text-brand-900 dark:bg-brand-950/50 dark:text-brand-100' : 'text-neutral-700 dark:text-neutral-200')}
                >
                  <span className="grid size-6 shrink-0 place-items-center text-neutral-500">{o.icon}</span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-medium">{o.label}</span>
                    {o.hint && <span className="block truncate text-[11px] text-neutral-500">{o.hint}</span>}
                  </span>
                </div>
              </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}
