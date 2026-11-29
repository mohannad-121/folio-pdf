import clsx from 'clsx'
import {
  AlignCenter,
  AlignLeft,
  AlignRight,
  ArrowLeft,
  ArrowUpRight,
  BookmarkPlus,
  BookOpen,
  ShieldCheck,
  Camera,
  Presentation as PresentationIcon,
  TextInitial,
  Circle,
  Download,
  Ellipsis,
  Bot,
  CloudDownload,
  CloudUpload,
  Cloud,
  Code2,
  Library,
  LibraryBig,
  Send,
  Eraser,
  Eye,
  FileKey2,
  FileSignature,
  FormInput,
  Globe,
  Hand,
  HelpCircle,
  Highlighter,
  Image as ImageIcon,
  Info,
  Keyboard,
  LayoutGrid,
  Link2,
  MessageSquarePlus,
  Minus,
  MousePointer2,
  PanelLeft,
  PanelRight,
  Pen,
  Printer,
  Redo2,
  Ruler,
  Save,
  Scissors,
  Search,
  Settings2,
  Share2,
  Sparkles,
  SquarePen,
  SquareMousePointer,
  Square,
  Stamp,
  StickyNote,
  Strikethrough,
  TextCursorInput,
  Type,
  Underline,
  Undo2,
  Volume2,
  WrapText,
} from 'lucide-react'
import { Fragment, useState, type ReactNode } from 'react'
import { useT, type MessageKey, type TFunction } from '../../lib/i18n'
import { useShell } from '../shell'
import { useShortcuts, useShortcutLabel, formatCombo, effectiveKeys, type CommandId, type Bindings } from '../shortcuts'
import { INK_COLORS, MARKUP_COLORS, stampSubtext, useDirtyCount, useViewer, type SnapshotDpi } from '../store'
import { GROUP_LABELS, GROUP_TOOLBAR, TOOLBAR_META, splitToolbar, useToolbarConfig, type ToolbarItemId } from '../toolbarConfig'
import { toolbarHint } from '../toolbarHints'
import { useNarrow, useWorkspace } from '../workspace/store'
import { useW } from '../workspace/text'
import type { Align, MarkupType, Mode, ShapeType } from '../types'
import { openFindReplace, openSpelling } from '../editing'
import TextStyleControls from './TextStyleControls'
import { enterPresentation } from '../presentation'
import { PopoverButton } from './Popover'
import { ColorSwatches, Divider, IconButton, Toggle, inputCls } from './ui'
import ViewMenu, { ViewMenuContent } from './ViewMenu'
import { CommentToolOptions, MeasureToolOptions } from './ToolOptions'
import PrepareFormBar from './PrepareFormBar'
import { CertifyBar } from './CertSign'
import StampLibraryRow from './StampLibrary'
import FillFormBar from './FillFormBar'

export interface ToolbarActions {
  save: () => void
  download: () => void
  print: () => void
  saving: boolean
  // Workspace services (see viewer/services.tsx); a missing one leaves its control disabled.
  saveToLibrary?: () => void
  openFromLibrary?: () => void
  share?: () => void
  requestSignatures?: () => void
  toggleAssistant?: () => void
  openFromCloud?: () => void
  saveToCloud?: () => void
}

const README_URL = 'https://github.com/mohannad-121/folio-pdf#readme'

/** A translated label, or `fallback` while the locale files do not have `key` yet. */
function tx(t: TFunction, key: string, fallback: string): string {
  const s = t(key as MessageKey)
  return s === key ? fallback : s
}

/** One clickable control of a toolbar item (groups like Markup have several). */
interface Entry {
  key: string
  label: string
  icon: ReactNode
  onClick: () => void
  active?: boolean
  disabled?: boolean
  shortcut?: string
}

interface ItemRender {
  entries: Entry[]
  /** Replaces the entries on the toolbar (popover buttons, spacer). */
  node?: ReactNode
  /** Shown inside the "More" menu instead of running an entry (View options). */
  panel?: (close: () => void) => ReactNode
}

/** Everything the toolbar can show, built from the current state. */
function useItems(actions: ToolbarActions): Record<ToolbarItemId, ItemRender> {
  const t = useT()
  const mode = useViewer((s) => s.mode)
  const markupType = useViewer((s) => s.markupType)
  const shapeType = useViewer((s) => s.shapeType)
  const propsOpen = useViewer((s) => s.propsOpen)
  const canUndo = useViewer((s) => s.past.length > 0)
  const canRedo = useViewer((s) => s.future.length > 0)
  const hasForms = useViewer((s) => s.info?.has_forms ?? false)
  const readAloud = useViewer((s) => s.dialog === 'readaloud')
  const reflow = useShell((s) => s.reflow)
  const assistantOpen = useShell((s) => s.assistant.open)
  const inLibrary = useShell((s) => !!s.tabs.find((tb) => tb.fileId === s.activeId)?.library)
  const overrides = useShortcuts((s) => s.overrides)
  const showLabels = useToolbarConfig((s) => s.showLabels)
  const narrow = useNarrow()
  // Wide windows: the panel collapses to an icon rail. Narrow windows: it is an overlay drawer.
  const toolsShown = useWorkspace((s) => (narrow ? s.drawerOpen : !s.collapsed))
  const key = (id: CommandId) => keyOf(id, overrides)
  const v = useViewer.getState

  const modeEntry = (target: Mode, label: string, icon: ReactNode, cmd?: CommandId): Entry => ({
    key: target,
    label,
    icon,
    shortcut: cmd ? key(cmd) : undefined,
    active: mode === target,
    onClick: () => v().setMode(target),
  })
  const markupIcons: Record<MarkupType, ReactNode> = {
    highlight: <Highlighter size={17} />,
    underline: <Underline size={17} />,
    strikeout: <Strikethrough size={17} />,
    squiggly: <WrapText size={17} />,
  }
  const markupLabels: Record<MarkupType, string> = { highlight: t('v.highlight'), underline: t('v.underline'), strikeout: t('v.strikeout'), squiggly: t('v.squiggly') }
  const shapes: { t: ShapeType; label: string; icon: ReactNode }[] = [
    { t: 'rect', label: t('v.rect'), icon: <Square size={17} /> },
    { t: 'ellipse', label: t('v.ellipse'), icon: <Circle size={17} /> },
    { t: 'line', label: t('v.line'), icon: <Minus size={17} /> },
    { t: 'arrow', label: t('v.arrow'), icon: <ArrowUpRight size={17} /> },
  ]
  const one = (e: Entry): ItemRender => ({ entries: [e] })
  const noop = () => undefined
  /** A toolbar button that opens a small menu of entries (each entry is also a "More" row). */
  const menu = (key: string, label: string, icon: ReactNode, entries: Entry[]): ItemRender => ({
    entries,
    node: (
      <PopoverButton key={key} label={label} icon={icon} align="right" panelClassName="w-60 p-1.5" desc={toolbarHint(key)} group={GROUP_LABELS.services} showLabel={showLabels}>
        {(close) => (
          <div role="menu" aria-label={label} onKeyDown={menuKeys} className="flex flex-col">
            {entries.map((e) => (
              <MenuRow
                key={e.key}
                icon={e.icon}
                label={e.label}
                disabled={e.disabled}
                onClick={() => {
                  close()
                  e.onClick()
                }}
              />
            ))}
          </div>
        )}
      </PopoverButton>
    ),
  })

  return {
    // The left tools panel (the document panels open from the right rail).
    sidebar: one({ key: 'sidebar', label: tx(t, 'ws.toolsPanel', 'Tools panel'), icon: <PanelLeft size={17} />, active: toolsShown, onClick: () => (narrow ? useWorkspace.getState().setDrawerOpen(!toolsShown) : useWorkspace.getState().setCollapsed(!toolsShown)) }),
    select: one(modeEntry('select', t('v.select'), <MousePointer2 size={17} />, 'tool-select')),
    hand: one(modeEntry('hand', t('v.pan'), <Hand size={17} />, 'tool-hand')),
    markup: {
      entries: (Object.keys(markupLabels) as MarkupType[]).map((m) => ({
        key: `markup-${m}`,
        label: markupLabels[m],
        icon: markupIcons[m],
        shortcut: m === 'highlight' ? key('tool-highlight') : undefined,
        active: mode === 'markup' && markupType === m,
        onClick: () => {
          v().setMarkupType(m)
          v().setMode('markup')
        },
      })),
    },
    draw: one(modeEntry('draw', t('v.draw'), <Pen size={17} />, 'tool-draw')),
    eraser: one(modeEntry('eraser', t('v.eraser'), <Eraser size={17} />)),
    shapes: {
      entries: shapes.map((d) => ({
        key: `shape-${d.t}`,
        label: d.label,
        icon: d.icon,
        active: mode === 'shape' && shapeType === d.t,
        onClick: () => {
          v().setShapeType(d.t)
          v().setMode('shape')
        },
      })),
    },
    text: one(modeEntry('text', t('v.addText'), <Type size={17} />, 'tool-text')),
    // Edit object (vector paths) shares the Edit text item and Snapshot the Measure one, so saved
    // toolbar layouts and the customize dialog keep working without new item ids.
    'edit-text': { entries: [modeEntry('edit-text', t('v.editText'), <TextCursorInput size={17} />, 'tool-edit-text'), modeEntry('edit-object', tx(t, 'v.editObject', 'Edit object'), <SquareMousePointer size={17} />)] },
    note: one(modeEntry('note', t('v.note'), <StickyNote size={17} />, 'tool-note')),
    comment: one(modeEntry('comment', t('v.commentTools'), <MessageSquarePlus size={17} />, 'tool-comment')),
    measure: { entries: [modeEntry('measure', t('v.measure'), <Ruler size={17} />, 'tool-measure'), modeEntry('snapshot', tx(t, 'v.snapshot', 'Snapshot'), <Camera size={17} />)] },
    image: one(modeEntry('image', t('v.image'), <ImageIcon size={17} />, 'tool-image')),
    link: one(modeEntry('link', t('v.link'), <Link2 size={17} />, 'tool-link')),
    redact: one(modeEntry('redact', t('v.redact'), <Scissors size={17} />, 'tool-redact')),
    sign: one(modeEntry('sign', t('v.sign'), <FileSignature size={17} />, 'tool-sign')),
    stamp: one(modeEntry('stamp', t('v.stamp'), <Stamp size={17} />, 'tool-stamp')),
    forms: one(modeEntry('forms', hasForms ? t('v.formsFill') : t('v.formsAdd'), <FormInput size={17} />, 'tool-forms')),
    prepare: one(modeEntry('prepare', t('v.prepareForm'), <SquarePen size={17} />, 'tool-prepare')),
    certify: one(modeEntry('certify', t('v.certify'), <FileKey2 size={17} />, 'tool-certify')),
    organize: one(modeEntry('organize', t('v.organize'), <LayoutGrid size={17} />, 'tool-organize')),
    spacer: { entries: [], node: <span className="min-w-2 flex-1" aria-hidden /> },
    present: one({ key: 'present', label: t('v.present'), icon: <PresentationIcon size={17} />, shortcut: key('present'), onClick: () => void enterPresentation() }),
    reflow: one({ key: 'reflow', label: reflow ? t('v.reflowBack') : t('v.reflow'), icon: <TextInitial size={17} />, active: reflow, onClick: () => useShell.getState().setReflow(!reflow) }),
    bookmark: one({ key: 'bookmark', label: t('v.bookmark'), icon: <BookmarkPlus size={17} />, shortcut: key('bookmark'), onClick: () => v().setDialog('bookmark') }),
    view: {
      entries: [{ key: 'view', label: t('v.viewOptions'), icon: <Eye size={17} />, onClick: () => undefined }],
      node: <ViewMenu desc={toolbarHint('view')} group={GROUP_LABELS.view} showLabel={showLabels} />,
      panel: (close) => <ViewMenuContent close={close} />,
    },
    undo: one({ key: 'undo', label: t('v.undo'), icon: <Undo2 size={17} />, shortcut: key('undo'), disabled: !canUndo, onClick: () => v().undo() }),
    redo: one({ key: 'redo', label: t('v.redo'), icon: <Redo2 size={17} />, shortcut: key('redo'), disabled: !canRedo, onClick: () => v().redo() }),
    search: one({ key: 'search', label: t('v.search'), icon: <Search size={17} />, shortcut: key('find'), onClick: () => v().setSidebar(true, 'search') }),
    readaloud: one({ key: 'readaloud', label: t('v.readAloud'), icon: <Volume2 size={17} />, active: readAloud, onClick: () => v().setDialog(readAloud ? null : 'readaloud') }),
    info: one({ key: 'info', label: t('v.info'), icon: <Info size={17} />, onClick: () => v().setDialog('info') }),
    'open-url': one({ key: 'open-url', label: t('v.openUrl'), icon: <Globe size={17} />, shortcut: formatCombo('Ctrl+Shift+O'), onClick: () => useShell.getState().setUrlDialog({ initial: '' }) }),
    print: one({ key: 'print', label: t('v.print'), icon: <Printer size={17} />, shortcut: key('print'), onClick: actions.print }),
    download: one({ key: 'download', label: t('v.download'), icon: <Download size={17} />, shortcut: key('download'), onClick: actions.download }),
    props: one({ key: 'props', label: t('v.props'), icon: <PanelRight size={17} />, active: propsOpen, onClick: () => v().setPropsOpen(!propsOpen) }),
    ai: one({ key: 'ai', label: t('svc.assistant'), icon: <Bot size={17} />, active: assistantOpen, disabled: !actions.toggleAssistant, onClick: actions.toggleAssistant ?? noop }),
    share: menu('share', t('svc.tbShare'), <Share2 size={17} />, [
      { key: 'share-link', label: t('svc.shareLink'), icon: <Share2 size={17} />, disabled: !actions.share, onClick: actions.share ?? noop },
      { key: 'esign', label: t('svc.requestSignatures'), icon: <Send size={17} />, disabled: !actions.requestSignatures, onClick: actions.requestSignatures ?? noop },
      { key: 'embed', label: t('svc.embed'), icon: <Code2 size={17} />, onClick: () => v().setDialog('embed') },
    ]),
    library: menu('library', t('svc.tbLibrary'), <LibraryBig size={17} />, [
      { key: 'lib-save', label: inLibrary ? t('svc.saveVersion') : t('svc.saveToLibrary'), icon: <Library size={17} />, disabled: !actions.saveToLibrary, onClick: actions.saveToLibrary ?? noop },
      { key: 'lib-open', label: t('svc.openFromLibrary'), icon: <LibraryBig size={17} />, disabled: !actions.openFromLibrary, onClick: actions.openFromLibrary ?? noop },
    ]),
    cloud: menu('cloud', t('svc.tbCloud'), <Cloud size={17} />, [
      { key: 'cloud-open', label: t('svc.openFromCloud'), icon: <CloudDownload size={17} />, disabled: !actions.openFromCloud, onClick: actions.openFromCloud ?? noop },
      { key: 'cloud-save', label: t('svc.saveToCloud'), icon: <CloudUpload size={17} />, disabled: !actions.saveToCloud, onClick: actions.saveToCloud ?? noop },
    ]),
  }
}

function keyOf(id: CommandId, overrides: Bindings): string | undefined {
  const k = effectiveKeys(id, overrides)[0]
  return k ? formatCombo(k) : undefined
}

export default function Toolbar({ actions }: { actions: ToolbarActions }) {
  const t = useT()
  const dirty = useDirtyCount()
  const order = useToolbarConfig((s) => s.order)
  const hiddenList = useToolbarConfig((s) => s.hidden)
  const showLabels = useToolbarConfig((s) => s.showLabels)
  const group = useWorkspace((s) => s.group)
  const overrides = useShortcuts((s) => s.overrides)
  const items = useItems(actions)
  // A header mode tab (Edit, E-Sign...) narrows the bar to its tools; "All tools" keeps the user's layout.
  const { visible, overflow } = splitToolbar({ order, hidden: hiddenList }, group === 'all' ? null : GROUP_TOOLBAR[group])
  // Consecutive items of one group render together (hover tints the group), with dividers between groups.
  const runs: { ids: ToolbarItemId[]; spacer: boolean }[] = []
  for (const id of visible) {
    const last = runs[runs.length - 1]
    if (id === 'spacer') runs.push({ ids: [id], spacer: true })
    else if (last && !last.spacer && TOOLBAR_META[last.ids[0]].group === TOOLBAR_META[id].group) last.ids.push(id)
    else runs.push({ ids: [id], spacer: false })
  }
  const saveKey = keyOf('save', overrides)

  return (
    <div className="flex flex-col border-b border-neutral-200 bg-white dark:border-neutral-800 dark:bg-neutral-950">
      <div role="toolbar" aria-label={t('v.toolbarLabel')} className={clsx('flex items-center gap-0.5 overflow-x-auto px-2 [scrollbar-width:none]', showLabels ? 'h-14' : 'h-11')}>
        {runs.map((run, i) => {
          if (run.spacer) return <span key="spacer" className="min-w-2 flex-1" aria-hidden />
          const prev = runs[i - 1]
          const g = GROUP_LABELS[TOOLBAR_META[run.ids[0]].group]
          return (
            <Fragment key={run.ids[0]}>
              {prev && !prev.spacer && <Divider />}
              <div role="group" aria-label={g} className="flex shrink-0 items-center gap-0.5 rounded-lg transition-colors hover:bg-neutral-100/80 dark:hover:bg-neutral-900">
                {run.ids.map((id) => {
                  const it = items[id]
                  return <Fragment key={id}>{it.node ?? it.entries.map((e) => <EntryButton key={e.key} e={e} group={g} showLabel={showLabels} />)}</Fragment>
                })}
              </div>
            </Fragment>
          )
        })}
        {!visible.includes('spacer') && <span className="min-w-2 flex-1" aria-hidden />}
        {overflow.length > 0 && <MoreMenu ids={overflow} items={items} t={t} showLabel={showLabels} />}
        <IconButton label={t('v.customize')} desc={toolbarHint('customize')} showLabel={showLabels} onClick={() => useViewer.getState().setDialog('customize-toolbar')}>
          <Settings2 size={17} />
        </IconButton>
        <HelpMenu t={t} shortcutsKey={keyOf('shortcuts', overrides)} showLabel={showLabels} />
        <button
          type="button"
          onClick={actions.save}
          disabled={actions.saving || dirty === 0}
          data-tip={t('v.save')}
          data-tip-key={saveKey}
          data-tip-desc={dirty > 0 ? toolbarHint('save') : tx(t, 'tbh.saveNothing', 'Nothing to save yet: your changes are counted here.')}
          aria-label={t('v.saveTitle', { key: saveKey ?? '' })}
          className={clsx(
            'v-tip relative ms-1 inline-flex h-8 shrink-0 items-center gap-1.5 rounded-md px-3 text-sm font-medium transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 focus-visible:ring-offset-1',
            dirty > 0 ? 'bg-brand-600 text-white hover:bg-brand-700' : 'bg-neutral-100 text-neutral-400 dark:bg-neutral-800 dark:text-neutral-500',
            actions.saving && 'opacity-60',
          )}
        >
          <Save size={15} />
          {actions.saving ? t('v.saving') : dirty > 0 ? t('v.saveN', { count: dirty }) : t('v.save')}
        </button>
      </div>
      <ModeOptions />
    </div>
  )
}

function EntryButton({ e, group, showLabel }: { e: Entry; group?: string; showLabel?: boolean }) {
  return (
    <IconButton label={e.label} shortcut={e.shortcut} desc={toolbarHint(e.key)} group={group} showLabel={showLabel} active={e.active} disabled={e.disabled} onClick={e.onClick}>
      {e.icon}
    </IconButton>
  )
}

/** Arrow keys move between the rows of a menu panel. */
function menuKeys(e: React.KeyboardEvent<HTMLElement>) {
  if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp' && e.key !== 'Home' && e.key !== 'End') return
  const rows = Array.from(e.currentTarget.querySelectorAll<HTMLElement>('[data-menu-row]:not([disabled])'))
  if (!rows.length) return
  e.preventDefault()
  const i = rows.indexOf(document.activeElement as HTMLElement)
  const next = e.key === 'Home' ? 0 : e.key === 'End' ? rows.length - 1 : e.key === 'ArrowDown' ? (i + 1) % rows.length : (i - 1 + rows.length) % rows.length
  rows[next]?.focus()
}

const rowCls = 'flex w-full items-center gap-2.5 rounded-md px-2 py-1.5 text-start text-xs hover:bg-neutral-100 focus-visible:bg-neutral-100 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-40 dark:hover:bg-neutral-800 dark:focus-visible:bg-neutral-800'

function MenuRow({ icon, label, shortcut, active, disabled, onClick, desc }: { icon: ReactNode; label: string; shortcut?: string; active?: boolean; disabled?: boolean; onClick: () => void; desc?: string }) {
  return (
    <button type="button" data-menu-row aria-pressed={active} disabled={disabled} onClick={onClick} className={clsx(rowCls, active && 'bg-brand-50 text-brand-700 dark:bg-brand-900/40 dark:text-brand-200')}>
      <span className="grid size-5 shrink-0 place-items-center [&>svg]:size-4">{icon}</span>
      <span className="min-w-0 flex-1">
        <span className="block truncate">{label}</span>
        {desc && <span className="block truncate text-[10px] text-neutral-400">{desc}</span>}
      </span>
      {shortcut && <kbd className="rounded border border-neutral-200 px-1 font-sans text-[10px] text-neutral-400 dark:border-neutral-700">{shortcut}</kbd>}
    </button>
  )
}

/** Hidden toolbar items, one click away. */
function MoreMenu({ ids, items, t, showLabel }: { ids: ToolbarItemId[]; items: Record<ToolbarItemId, ItemRender>; t: TFunction; showLabel?: boolean }) {
  const [panel, setPanel] = useState<ToolbarItemId | null>(null)
  const active = ids.some((id) => items[id].entries.some((e) => e.active))
  const label = tx(t, 'v.moreTools', 'More tools')
  return (
    <PopoverButton label={label} text={label} icon={<Ellipsis size={17} />} desc={toolbarHint('more')} showLabel={showLabel} active={active} align="right" panelClassName="w-72 p-1.5" onOpenChange={(o) => !o && setPanel(null)}>
      {(close) => {
        const p = panel ? items[panel].panel : undefined
        if (panel && p) {
          return (
            <div>
              <button type="button" onClick={() => setPanel(null)} className={clsx(rowCls, 'mb-1 font-medium')}>
                <ArrowLeft size={14} className="rtl:rotate-180" /> {t(TOOLBAR_META[panel].label)}
              </button>
              <div className="px-1.5 pb-1.5">
                {p(() => {
                  setPanel(null)
                  close()
                })}
              </div>
            </div>
          )
        }
        return (
          <div role="menu" aria-label={t('v.more')} onKeyDown={menuKeys} className="flex flex-col">
            {ids.map((id, gi) => {
              const it = items[id]
              const heading = gi === 0 || TOOLBAR_META[ids[gi - 1]].group !== TOOLBAR_META[id].group
              return (
                <Fragment key={id}>
                  {heading && (
                    <div className={clsx('px-2 pb-0.5 text-[10px] font-semibold uppercase tracking-wide text-neutral-400', gi > 0 ? 'mt-1.5 border-t border-neutral-100 pt-1.5 dark:border-neutral-800' : 'pt-0.5')} aria-hidden>
                      {GROUP_LABELS[TOOLBAR_META[id].group]}
                    </div>
                  )}
                  {it.panel ? (
                    <MenuRow icon={it.entries[0]?.icon} label={`${t(TOOLBAR_META[id].label)}…`} onClick={() => setPanel(id)} />
                  ) : (
                    it.entries.map((e) => (
                      <MenuRow
                        key={e.key}
                        icon={e.icon}
                        label={e.label}
                        desc={toolbarHint(e.key)}
                        shortcut={e.shortcut}
                        active={e.active}
                        disabled={e.disabled}
                        onClick={() => {
                          close()
                          e.onClick()
                        }}
                      />
                    ))
                  )}
                </Fragment>
              )
            })}
            <div className="my-1 h-px bg-neutral-100 dark:bg-neutral-800" />
            <MenuRow
              icon={<Settings2 />}
              label={t('v.customize')}
              onClick={() => {
                close()
                useViewer.getState().setDialog('customize-toolbar')
              }}
            />
          </div>
        )
      }}
    </PopoverButton>
  )
}

function HelpMenu({ t, shortcutsKey, showLabel }: { t: TFunction; shortcutsKey?: string; showLabel?: boolean }) {
  const open = (d: 'shortcuts' | 'customize-toolbar' | 'whats-new', close: () => void) => {
    close()
    useViewer.getState().setDialog(d)
  }
  return (
    <PopoverButton label={t('v.help')} icon={<HelpCircle size={17} />} align="right" panelClassName="w-60 p-1.5" desc={toolbarHint('help')} showLabel={showLabel}>
      {(close) => (
        <div role="menu" aria-label={t('v.help')} onKeyDown={menuKeys} className="flex flex-col">
          <MenuRow icon={<Keyboard />} label={t('v.shortcuts')} shortcut={shortcutsKey} onClick={() => open('shortcuts', close)} />
          <MenuRow icon={<Settings2 />} label={t('v.customize')} onClick={() => open('customize-toolbar', close)} />
          <MenuRow icon={<Sparkles />} label={t('v.whatsNew')} onClick={() => open('whats-new', close)} />
          <MenuRow
            icon={<ShieldCheck />}
            label={tx(t, 'v.trustManager', 'Trust Manager…')}
            onClick={() => {
              close()
              useShell.getState().setTrustManagerOpen(true)
            }}
          />
          <div className="my-1 h-px bg-neutral-100 dark:bg-neutral-800" />
          <MenuRow
            icon={<BookOpen />}
            label={t('v.docs')}
            onClick={() => {
              close()
              const bridge = window.folioDesktop
              if (bridge) void bridge.openExternal(README_URL)
              else window.open(README_URL, '_blank', 'noopener')
            }}
          />
        </div>
      )}
    </PopoverButton>
  )
}

/** Second row: contextual options for the current mode. */
function ModeOptions() {
  const tr = useT()
  const mode = useViewer((s) => s.mode)
  const style = useViewer((s) => s.style)
  const setStyle = useViewer((s) => s.setStyle)
  const textBaked = useViewer((s) => s.textBaked)
  const signPlacement = useViewer((s) => s.signPlacement)
  const activeSignature = useViewer((s) => s.activeSignature)
  const pendingImage = useViewer((s) => s.pendingImage)
  const redactCount = useViewer((s) => s.ops.filter((p) => p.op.type === 'redact').length)
  const w = useW()

  const row = 'flex h-9 items-center gap-3 overflow-x-auto border-t border-neutral-100 px-3 text-xs text-neutral-600 dark:border-neutral-800/80 dark:text-neutral-300 [scrollbar-width:none]'
  const hint = (t: string) => <span className="truncate text-neutral-400">{t}</span>

  switch (mode) {
    case 'markup':
      return (
        <div className={row}>
          <span className="font-medium">{tr('common.color')}</span>
          <ColorSwatches colors={MARKUP_COLORS} value={style.color} onChange={(c) => setStyle({ color: c })} />
          <OpacityControl />
          {hint(tr('viewer.toolbar.selectTextOnThePage'))}
        </div>
      )
    case 'draw':
    case 'shape':
      return (
        <div className={row}>
          <span className="font-medium">{mode === 'draw' ? tr('viewer.toolbar.pen') : tr('viewer.toolbar.stroke')}</span>
          <ColorSwatches colors={INK_COLORS} value={style.color} onChange={(c) => setStyle({ color: c })} />
          <label className="flex items-center gap-1">
            {tr('common.width')}
            <input type="range" min={0.5} max={12} step={0.5} value={style.strokeWidth} onChange={(e) => setStyle({ strokeWidth: Number(e.target.value) })} className="w-24 accent-brand-600" />
            <span className="w-8 tabular-nums">{tr('viewer.toolbar.strokewidthPt', { strokeWidth: style.strokeWidth })}</span>
          </label>
          {mode === 'shape' && (
            <label className="flex items-center gap-1">
              <input type="checkbox" checked={style.fill != null} onChange={(e) => setStyle({ fill: e.target.checked ? '#ffd400' : null })} className="accent-brand-600" />
              {tr('common.fill')}
              {style.fill != null && <input type="color" value={style.fill} onChange={(e) => setStyle({ fill: e.target.value })} className="h-5 w-6 cursor-pointer rounded border-0 bg-transparent p-0" />}
            </label>
          )}
          <OpacityControl />
          {hint(mode === 'draw' ? tr('viewer.toolbar.drawFreehandUseTheEraser') : tr('viewer.toolbar.dragOnThePageTo'))}
        </div>
      )
    case 'eraser':
      return <div className={row}>{hint(tr('viewer.toolbar.clickOrDragOverYour'))}</div>
    case 'text':
      return (
        <div className={row}>
          <FontControls />
          <span className="shrink-0 whitespace-nowrap">
            <Toggle checked={textBaked} onChange={(b) => useViewer.getState().setTextBaked(b)} label={textBaked ? tr('viewer.toolbar.bakeIntoPage') : tr('viewer.toolbar.asAnnotation')} />
          </span>
          {hint(tr('viewer.toolbar.clickOnThePageTo'))}
        </div>
      )
    case 'edit-text':
      return <EditTextOptions row={row} hint={hint} />
    case 'edit-object':
      return (
        <div className={row}>
          {hint(w('v.editObjectHint', 'Click a vector object (line, shape, fill) to select it: drag to move, drag a handle to resize, arrow keys nudge, Delete removes. Colours and width are in the Properties panel.'))}
        </div>
      )
    case 'snapshot':
      return <SnapshotOptions row={row} hint={hint} />
    case 'note':
      return <div className={row}>{hint(tr('viewer.toolbar.clickOnThePageTo2'))}</div>
    case 'comment':
      return <CommentToolOptions row={row} />
    case 'measure':
      return <MeasureToolOptions row={row} />
    case 'image':
      return (
        <div className={row}>
          <button type="button" className="rounded-md border border-neutral-300 px-2 py-0.5 hover:bg-neutral-50 dark:border-neutral-600 dark:hover:bg-neutral-800" onClick={() => document.getElementById('v-image-input')?.click()}>
            {pendingImage ? tr('viewer.toolbar.chooseAnotherImage') : tr('viewer.toolbar.chooseImage')}
          </button>
          {pendingImage ? hint(tr('viewer.toolbar.clickOrDragOnThe')) : hint(tr('viewer.toolbar.pickAnImageFilePng'))}
        </div>
      )
    case 'link':
      return <div className={row}>{hint(tr('viewer.toolbar.dragARectangleToCreate'))}</div>
    case 'redact':
      return (
        <div className={row}>
          <button type="button" className="rounded-md border border-neutral-300 px-2 py-0.5 hover:bg-neutral-50 dark:border-neutral-600 dark:hover:bg-neutral-800" onClick={() => useViewer.getState().setDialog('redact-search')}>
            {tr('viewer.toolbar.searchRedact')}
          </button>
          {redactCount > 0 && <span className="rounded bg-red-100 px-1.5 py-0.5 font-medium text-red-700 dark:bg-red-950/50 dark:text-red-300">{tr('viewer.toolbar.redactcountPending', { redactCount })}</span>}
          {hint(tr('viewer.toolbar.dragRectanglesOverContentTo'))}
        </div>
      )
    case 'sign': {
      const seg = (v: typeof signPlacement, label: string) => (
        <button key={v} type="button" onClick={() => useViewer.getState().setSignPlacement(v)} className={clsx('rounded-md px-2 py-0.5', signPlacement === v ? 'bg-brand-100 font-medium text-brand-700 dark:bg-brand-900/50 dark:text-brand-200' : 'hover:bg-neutral-100 dark:hover:bg-neutral-800')}>
          {label}
        </button>
      )
      return (
        <div className={row}>
          <div className="flex items-center gap-0.5 rounded-md border border-neutral-200 p-0.5 dark:border-neutral-700">
            {seg('signature', 'Signature')}
            {seg('initials', 'Initials')}
            {seg('date', 'Date')}
          </div>
          <button type="button" className="inline-flex items-center gap-1.5 rounded-md border border-neutral-300 px-2 py-0.5 hover:bg-neutral-50 dark:border-neutral-600 dark:hover:bg-neutral-800" onClick={() => useViewer.getState().setDialog('signature')}>
            {activeSignature ? <img src={activeSignature.preview} alt="" className="h-5 max-w-16 object-contain" /> : null}
            {activeSignature ? tr('viewer.toolbar.changeSignature') : tr('viewer.toolbar.createSignature')}
          </button>
          {hint(signPlacement === 'date' ? tr('viewer.toolbar.clickToStampTodaysDate') : activeSignature ? tr('viewer.toolbar.clickOnThePageTo3') : tr('viewer.toolbar.createASignatureToStart'))}
        </div>
      )
    }
    case 'stamp':
      return (
        <div className={row}>
          <StampLibraryRow textControls={<StampControls />} />
        </div>
      )
    case 'prepare':
      return <PrepareFormBar row={row} />
    case 'certify':
      return <CertifyBar row={row} />
    case 'forms':
      return <FillFormBar row={row} />
    default:
      return null
  }
}

function SnapshotOptions({ row, hint }: { row: string; hint: (t: string) => ReactNode }) {
  const tr = useT()
  const dpi = useViewer((s) => s.snapshotDpi)
  return (
    <div className={row}>
      <span className="font-medium">{tr('common.resolution')}</span>
      <div className="flex items-center gap-0.5 rounded-md border border-neutral-200 p-0.5 dark:border-neutral-700" role="radiogroup" aria-label={tr('viewer.toolbar.snapshotResolution')}>
        {([72, 150, 300] as SnapshotDpi[]).map((d) => (
          <button
            key={d}
            type="button"
            role="radio"
            aria-checked={dpi === d}
            onClick={() => useViewer.getState().setSnapshotDpi(d)}
            className={clsx('rounded-md px-2 py-0.5', dpi === d ? 'bg-brand-100 font-medium text-brand-700 dark:bg-brand-900/50 dark:text-brand-200' : 'hover:bg-neutral-100 dark:hover:bg-neutral-800')}
          >
            {tr('viewer.toolbar.dDpi', { d })}
          </button>
        ))}
      </div>
      {hint(tr('viewer.toolbar.dragARectangleOnThe'))}
    </div>
  )
}

const STAMP_COLORS = ['#16a34a', '#dc2626', '#2563eb', '#7c3aed', '#0891b2', '#525252']

function StampControls() {
  const tr = useT()
  const st = useViewer((s) => s.stamp)
  const set = useViewer((s) => s.setStamp)
  const sub = stampSubtext(st)
  return (
    <>
      <input
        aria-label={tr('common.stampText')}
        value={st.text}
        maxLength={60}
        onChange={(e) => set({ text: e.target.value.toUpperCase() })}
        onKeyDown={(e) => e.stopPropagation()}
        placeholder={tr('viewer.toolbar.yourStampText')}
        className={clsx(inputCls, 'h-7 w-36 max-w-36 shrink-0 py-0 text-xs font-semibold uppercase')}
      />
      <ColorSwatches colors={STAMP_COLORS} value={st.color} onChange={(c) => set({ color: c })} size="sm" />
      <label className="flex shrink-0 items-center gap-1">
        <input type="checkbox" checked={st.date} onChange={(e) => set({ date: e.target.checked })} className="accent-brand-600" />
        {tr('common.date')}
      </label>
      <input
        aria-label={tr('viewer.toolbar.nameOnStamp')}
        value={st.name}
        maxLength={40}
        onChange={(e) => set({ name: e.target.value })}
        onKeyDown={(e) => e.stopPropagation()}
        placeholder={tr('viewer.toolbar.nameOptional')}
        className={clsx(inputCls, 'h-7 w-32 max-w-32 shrink-0 py-0 text-xs')}
      />
      <label className="flex shrink-0 items-center gap-1">
        {tr('viewer.toolbar.tilt')}
        <input type="range" min={-30} max={30} step={1} value={st.rotate} onChange={(e) => set({ rotate: Number(e.target.value) })} className="w-20 accent-brand-600" />
        <span className="w-8 tabular-nums">{st.rotate}°</span>
      </label>
      <span className="truncate text-neutral-400">{st.text.trim() ? tr('viewer.toolbar.clickThePageToStamp', { value: sub ? ` (${sub})` : '' }) : tr('viewer.toolbar.typeTheStampText')}</span>
    </>
  )
}

function OpacityControl() {
  const tr = useT()
  const style = useViewer((s) => s.style)
  const setStyle = useViewer((s) => s.setStyle)
  return (
    <label className="flex items-center gap-1">
      {tr('viewer.toolbar.opacity')}
      <input type="range" min={0.1} max={1} step={0.05} value={style.opacity} onChange={(e) => setStyle({ opacity: Number(e.target.value) })} className="w-20 accent-brand-600" />
      <span className="w-8 tabular-nums">{Math.round(style.opacity * 100)}%</span>
    </label>
  )
}

function FontControls() {
  const tr = useT()
  const style = useViewer((s) => s.style)
  const setStyle = useViewer((s) => s.setStyle)
  const textBaked = useViewer((s) => s.textBaked)
  const docFont = useViewer((s) => s.textDocFont)
  const currentPage = useViewer((s) => s.currentPage)
  const [size, setSize] = useState(String(style.fontSize))
  const [prevSize, setPrevSize] = useState(style.fontSize)
  if (prevSize !== style.fontSize) {
    setPrevSize(style.fontSize)
    setSize(String(style.fontSize))
  }
  const commitSize = () => {
    const n = Number(size)
    if (n >= 4 && n <= 144) setStyle({ fontSize: n })
    else setSize(String(style.fontSize))
  }
  const aligns: [Align, ReactNode, string][] = [
    ['left', <AlignLeft size={14} key="l" />, tr('viewer.toolbar.alignLeft')],
    ['center', <AlignCenter size={14} key="c" />, tr('viewer.toolbar.alignCenter')],
    ['right', <AlignRight size={14} key="r" />, tr('viewer.toolbar.alignRight')],
  ]
  return (
    <div className="flex shrink-0 items-center gap-2">
      <TextStyleControls
        size="sm"
        // text boxes (annotations) take standard and downloaded fonts; fonts embedded in this PDF
        // can only be reused by text written into the page ("bake")
        value={{ font: style.font, underline: style.underline, strike: style.strike, font_xref: textBaked ? docFont?.font_xref : undefined, fontfile: docFont?.fontfile }}
        onChange={(p) => setStyle(p)}
        page={currentPage}
        documentFonts={textBaked}
        onDocFont={(ref, label) => useViewer.getState().setTextDocFont(ref ? { ...ref, label: label ?? tr('viewer.toolbar.documentFont') } : null)}
      />
      <input
        type="number"
        min={4}
        max={144}
        value={size}
        onChange={(e) => setSize(e.target.value)}
        onBlur={commitSize}
        onKeyDown={(e) => {
          e.stopPropagation()
          if (e.key === 'Enter') commitSize()
        }}
        className="h-7 w-14 shrink-0 rounded-md border border-neutral-300 bg-white px-1.5 py-0 text-xs text-neutral-900 tabular-nums outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-500/30 dark:border-neutral-600 dark:bg-neutral-800 dark:text-neutral-100"
        aria-label={tr('common.fontSize')}
        title={tr('common.fontSize')}
      />
      <ColorSwatches colors={['#000000', '#1f3df5', '#e11d48', '#16a34a', '#525252']} value={style.color} onChange={(c) => setStyle({ color: c })} size="sm" />
      <div className="flex shrink-0 items-center gap-0.5" role="group" aria-label={tr('viewer.toolbar.textAlignment')}>
        {aligns.map(([a, icon, label]) => {
          const on = style.align === a
          return (
            <button
              key={a}
              type="button"
              aria-label={label}
              aria-pressed={on}
              title={label}
              onClick={() => setStyle({ align: a })}
              className={clsx(
                'grid h-7 w-7 shrink-0 place-items-center rounded-md border transition',
                on ? 'border-brand-500 bg-brand-50 text-brand-700 dark:bg-brand-900/40 dark:text-brand-200' : 'border-neutral-300 text-neutral-700 hover:bg-neutral-50 dark:border-neutral-600 dark:text-neutral-200 dark:hover:bg-neutral-800',
              )}
            >
              {icon}
            </button>
          )
        })}
      </div>
    </div>
  )
}

function EditTextOptions({ row, hint }: { row: string; hint: (t: string) => React.ReactNode }) {
  const unit = useViewer((s) => s.textEditUnit)
  const setUnit = useViewer((s) => s.setTextEditUnit)
  const spelling = useViewer((s) => s.spelling.status)
  const t = useT()
  const frKey = useShortcutLabel('find-replace')
  const seg = (v: typeof unit, label: string, tip: string) => (
    <button
      key={v}
      type="button"
      aria-pressed={unit === v}
      title={tip}
      onClick={() => setUnit(v)}
      className={clsx('rounded-md px-2 py-0.5', unit === v ? 'bg-brand-100 font-medium text-brand-700 dark:bg-brand-900/50 dark:text-brand-200' : 'hover:bg-neutral-100 dark:hover:bg-neutral-800')}
    >
      {label}
    </button>
  )
  const btn = 'shrink-0 rounded-md border border-neutral-300 px-2 py-0.5 hover:bg-neutral-50 dark:border-neutral-600 dark:hover:bg-neutral-800'
  return (
    <div className={row}>
      <div className="flex shrink-0 items-center gap-0.5 rounded-md border border-neutral-200 p-0.5 dark:border-neutral-700" role="group" aria-label={t('viewer.toolbar.editUnit')}>
        {seg('line', 'Line', 'Click a line to retype it')}
        {seg('block', 'Paragraph', 'Click a paragraph to edit it as a whole (keeps line breaks and lists)')}
      </div>
      <button type="button" className={btn} onClick={openFindReplace} title={frKey ? `${t('v.findReplace')} (${frKey})` : t('v.findReplace')}>
        {t('v.findReplace')}…
      </button>
      <button type="button" className={btn} onClick={() => openSpelling(true)} disabled={spelling === 'running'} title={t('viewer.toolbar.checkTheSpellingOfThe')}>
        {spelling === 'running' ? t('viewer.toolbar.checking') : t('viewer.toolbar.checkSpelling')}
      </button>
      {hint(unit === 'line' ? t('viewer.toolbar.clickALineOfText') : t('viewer.toolbar.clickAParagraphToEdit'))}
    </div>
  )
}
