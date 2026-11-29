/**
 * View menu (toolbar popover): presentation, reflow, rulers / grid / guides, reading comfort,
 * presentation settings, overprint simulation (opens Output Preview) and "Run action" (runs a saved
 * or organization-shared Action Wizard action on the open document and opens the results in new
 * tabs). Every setting is a per-user preference (see shell.ts).
 */
import { useToolbarConfig } from '../toolbarConfig'
import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import clsx from 'clsx'
import { ChevronDown, ChevronRight, Coffee, Eye, Layers, LoaderCircle, Moon, Presentation as PresentationIcon, Sun, TextInitial, Workflow } from 'lucide-react'
import type { FileOut } from '../../lib/api'
import { handleGatingError } from '../../lib/upgrade'
import { listActions, type SavedAction } from '../../pages/plugins/actions/api'
import { useShell } from '../shell'
import { UNITS, convertSpacing, toPt } from '../snap'
import { useViewer } from '../store'
import type { Unit } from '../types'
import { supportsWakeLock } from '../wakeLock'
import { CheckRow, MenuSection, PopoverButton, Segmented } from './Popover'
import { enterPresentation } from '../presentation'
import { inputCls } from './ui'
import { useShortcutLabel } from '../shortcuts'
import { useT } from '../../lib/i18n'
import { useW } from '../workspace/text'

/** Add a guide through the middle of the current page (keyboard-friendly; arrow keys then move it). */
function addCentreGuide(axis: 'x' | 'y') {
  const s = useViewer.getState()
  const p = s.info?.pages[s.currentPage - 1] ?? { width: 612, height: 792 }
  const swapped = s.viewRotation === 90 || s.viewRotation === 270
  const w = swapped ? p.height : p.width
  const h = swapped ? p.width : p.height
  s.addGuide(axis, axis === 'x' ? w / 2 : h / 2)
  const sh = useShell.getState()
  if (!sh.view.showGuides) sh.setView({ showGuides: true })
  requestAnimationFrame(() => {
    const els = document.querySelectorAll<HTMLElement>(`.v-page[data-page="${s.currentPage}"] .v-guide-${axis}`)
    els[els.length - 1]?.focus()
  })
}

// ---- Run action ------------------------------------------------------------------------------------

/** Open each PDF the action produced in a new tab (the last one becomes active). */
function openOutputs(outs: FileOut[]) {
  const shell = useShell.getState()
  outs.forEach((o, i) => shell.openTab(o.file_id, { title: o.name.replace(/\.pdf$/i, ''), activate: i === outs.length - 1 }))
  useViewer.getState().notify('success', outs.length === 1 ? `Opened ${outs[0].name}` : `Opened ${outs.length} results in new tabs`)
}

/** Run ``action`` on ``fileId`` in its own root (prompts, instruction dialogs and progress outlive the menu). */
async function runActionOnFile(action: SavedAction, fileId: string) {
  try {
    const { ViewerActionRun } = await import('../../pages/plugins/actions/RunPanel')
    const host = document.createElement('div')
    document.body.appendChild(host)
    const root = createRoot(host)
    let closed = false
    const close = () => {
      if (closed) return
      closed = true
      window.setTimeout(() => {
        root.unmount()
        host.remove()
      }, 0)
    }
    root.render(<ViewerActionRun action={action} fileId={fileId} onOutputs={openOutputs} onClose={close} />)
  } catch (e) {
    if (!handleGatingError(e)) useViewer.getState().notify('error', `Could not start the action: ${(e as Error).message}`)
  }
}

function RunActionMenu({ close }: { close: () => void }) {
  const tr = useT()
  const fileId = useViewer((s) => s.fileId)
  const [open, setOpen] = useState(false)
  const [state, setState] = useState<{ status: 'idle' | 'loading' | 'ready' | 'error'; actions: SavedAction[]; error?: string }>({ status: 'idle', actions: [] })
  const load = () => {
    setState((s) => ({ ...s, status: 'loading' }))
    listActions()
      .then((actions) => setState({ status: 'ready', actions }))
      .catch((e: unknown) => setState({ status: 'error', actions: [], error: e instanceof Error ? e.message : String(e) }))
  }
  const toggle = () => {
    const next = !open
    setOpen(next)
    if (next && state.status !== 'ready' && state.status !== 'loading') load()
  }
  const mine = state.actions.filter((a) => !a.read_only)
  const shared = state.actions.filter((a) => a.read_only)
  const item = (a: SavedAction) => (
    <li key={a.id}>
      <button
        type="button"
        disabled={!fileId}
        onClick={() => {
          if (!fileId) return
          close()
          void runActionOnFile(a, fileId)
        }}
        className="flex w-full items-center gap-2 rounded px-1.5 py-1 text-left hover:bg-neutral-50 disabled:opacity-40 dark:hover:bg-neutral-800/60"
        title={a.description || a.name}
      >
        <span className="min-w-0 flex-1 truncate">{a.name}</span>
        <span className="shrink-0 text-[10px] text-neutral-400">
          {tr('viewer.viewMenu.lengthStepValue', { length: a.steps.length, value: a.steps.length === 1 ? '' : 's' })}
        </span>
      </button>
    </li>
  )
  return (
    <MenuSection title={tr('viewer.viewMenu.automation')}>
      <button type="button" aria-expanded={open} onClick={toggle} className="flex items-center gap-2 rounded px-1 py-0.5 text-left hover:bg-neutral-50 dark:hover:bg-neutral-800/60">
        <Workflow size={14} />
        <span className="flex-1">{tr('viewer.viewMenu.runAction')}</span>
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
      </button>
      {open && (
        <div className="pl-5">
          {state.status === 'loading' && (
            <p className="flex items-center gap-1.5 px-1 text-[11px] text-neutral-500" aria-live="polite">
              <LoaderCircle size={12} className="animate-spin" /> {tr('viewer.viewMenu.loadingActions')}
            </p>
          )}
          {state.status === 'error' && (
            <p className="px-1 text-[11px] text-red-600 dark:text-red-400" role="alert">
              {state.error}{' '}
              <button type="button" className="underline" onClick={load}>
                {tr('common.retry')}
              </button>
            </p>
          )}
          {state.status === 'ready' && !state.actions.length && (
            <p className="px-1 text-[11px] text-neutral-500">
              {tr('viewer.viewMenu.noSavedActionsYet')}
              <a href="/actions" target="_blank" rel="noopener noreferrer" className="text-brand-600 underline dark:text-brand-300">
                {tr('viewer.viewMenu.createOne')}
              </a>
            </p>
          )}
          {mine.length > 0 && <ul className="max-h-44 overflow-y-auto">{mine.map(item)}</ul>}
          {shared.length > 0 && (
            <>
              <p className="mt-1 px-1 text-[10px] font-semibold uppercase tracking-wide text-neutral-400">{tr('viewer.viewMenu.fromYourOrganization')}</p>
              <ul className="max-h-36 overflow-y-auto">{shared.map(item)}</ul>
            </>
          )}
          {!fileId && state.status === 'ready' && <p className="px-1 text-[11px] text-neutral-500">{tr('viewer.viewMenu.openADocumentFirst')}</p>}
        </div>
      )}
    </MenuSection>
  )
}

// ---- overprint simulation (Output Preview) -----------------------------------------------------------

let overprintWindow: Window | null = null

function OverprintRow() {
  const tr = useT()
  const fileId = useViewer((s) => s.fileId)
  const page = useViewer((s) => s.currentPage)
  const [on, setOn] = useState(() => !!overprintWindow && !overprintWindow.closed)
  return (
    <div className="flex items-center gap-1">
      <div className="flex-1">
        <CheckRow
          label={tr('viewer.viewMenu.simulateOverprinting')}
          checked={on}
          disabled={!fileId}
          onChange={(b) => {
            if (b && fileId) {
              const url = `/tools/output-preview?file=${encodeURIComponent(fileId)}&page=${page}&simulate_overprint=1`
              overprintWindow = window.open(url, 'folio-output-preview')
              setOn(!!overprintWindow)
            } else {
              overprintWindow?.close()
              overprintWindow = null
              setOn(false)
            }
          }}
        />
      </div>
      <Layers size={13} className="text-neutral-400" aria-hidden="true" />
    </div>
  )
}

export default function ViewMenu({ desc, group, showLabel }: { desc?: string; group?: string; showLabel?: boolean } = {}) {
  const view = useShell((s) => s.view)
  const comfort = useShell((s) => s.comfort)
  const t = useT()
  const active = view.rulers || view.grid || comfort.tint !== 'none' || comfort.wakeLock
  return (
    <PopoverButton label={t('v.viewOptions')} icon={<Eye size={17} />} active={active} desc={desc} group={group} showLabel={showLabel}>
      {(close) => <ViewMenuContent close={close} />}
    </PopoverButton>
  )
}

/** The View menu's settings (also shown inside the toolbar's "More" menu when View is hidden). */
export function ViewMenuContent({ close }: { close: () => void }) {
  const tr = useT()
  const view = useShell((s) => s.view)
  const comfort = useShell((s) => s.comfort)
  const pres = useShell((s) => s.presentation)
  const reflow = useShell((s) => s.reflow)
  const guides = useViewer((s) => s.guides.length)
  const rulersKey = useShortcutLabel('rulers')
  const gridKey = useShortcutLabel('grid')
  const presentKey = useShortcutLabel('present')
  const sh = useShell.getState

  return (
        <>
          <MenuSection title={tr('viewer.viewMenu.display')}>
            <div className="grid grid-cols-2 gap-1.5">
              <button
                type="button"
                onClick={() => {
                  close()
                  void enterPresentation()
                }}
                className="flex items-center justify-center gap-1.5 rounded-md border border-neutral-200 px-2 py-1.5 hover:bg-neutral-50 dark:border-neutral-700 dark:hover:bg-neutral-800"
              >
                <PresentationIcon size={14} /> {tr('viewer.viewMenu.present')} {presentKey && <kbd className="text-[10px] text-neutral-400">{presentKey}</kbd>}
              </button>
              <button
                type="button"
                aria-pressed={reflow}
                onClick={() => sh().setReflow(!reflow)}
                className={clsx('flex items-center justify-center gap-1.5 rounded-md border px-2 py-1.5', reflow ? 'border-brand-300 bg-brand-50 text-brand-700 dark:border-brand-700 dark:bg-brand-900/40 dark:text-brand-200' : 'border-neutral-200 hover:bg-neutral-50 dark:border-neutral-700 dark:hover:bg-neutral-800')}
              >
                <TextInitial size={14} /> {tr('viewer.viewMenu.reflow')}
              </button>
            </div>
            <OverprintRow />
            <p className="px-1 text-[11px] text-neutral-500">{tr('viewer.viewMenu.opensOutputPreviewForThe')}</p>
          </MenuSection>

          <ToolbarSection />

          <MenuSection title={tr('viewer.viewMenu.rulersGrid')}>
            <CheckRow label={tr('viewer.viewMenu.rulers')} shortcut={rulersKey} checked={view.rulers} onChange={(b) => sh().setView({ rulers: b })} />
            <label className="flex items-center gap-2 px-1">
              <span className="flex-1">{tr('viewer.viewMenu.units')}</span>
              <select value={view.unit} onChange={(e) => {
                  const unit = e.target.value as Unit
                  sh().setView({ unit, gridSpacing: convertSpacing(view.gridSpacing, view.unit, unit) })
                }} className={clsx(inputCls, 'h-7 w-32 py-0 text-xs')}>
                {UNITS.map((u) => (
                  <option key={u.v} value={u.v}>
                    {u.label} ({u.v})
                  </option>
                ))}
              </select>
            </label>
            <CheckRow label={tr('common.grid')} shortcut={gridKey} checked={view.grid} onChange={(b) => sh().setView({ grid: b })} />
            <div className={clsx('grid grid-cols-[1fr_auto] items-center gap-x-2 gap-y-1.5 pl-6 pr-1', !view.grid && 'opacity-50')}>
              <label htmlFor="v-grid-spacing">{tr('viewer.viewMenu.spacingUnit', { unit: view.unit })}</label>
              <input
                id="v-grid-spacing"
                type="number"
                min={view.unit === 'pt' ? 2 : view.unit === 'mm' ? 1 : 0.1}
                step={view.unit === 'pt' ? 1 : view.unit === 'mm' ? 1 : view.unit === 'cm' ? 0.1 : 0.125}
                value={view.gridSpacing}
                onChange={(e) => {
                  const n = Number(e.target.value)
                  if (n > 0 && toPt(n, view.unit) >= 2 && toPt(n, view.unit) <= 720) sh().setView({ gridSpacing: n })
                }}
                className={clsx(inputCls, 'h-7 w-20 py-0 text-xs')}
              />
              <label htmlFor="v-grid-subdiv">{tr('viewer.viewMenu.subdivisions')}</label>
              <input id="v-grid-subdiv" type="number" min={1} max={10} value={view.gridSubdiv} onChange={(e) => sh().setView({ gridSubdiv: Math.max(1, Math.min(10, Math.round(Number(e.target.value) || 1))) })} className={clsx(inputCls, 'h-7 w-20 py-0 text-xs')} />
              <label htmlFor="v-grid-color">{tr('common.colour')}</label>
              <input id="v-grid-color" type="color" value={view.gridColor} onChange={(e) => sh().setView({ gridColor: e.target.value })} className="h-7 w-20 cursor-pointer rounded border border-neutral-300 bg-transparent p-0.5 dark:border-neutral-600" />
            </div>
            <CheckRow label={tr('viewer.viewMenu.snapToGrid')} checked={view.snapGrid} disabled={!view.grid} onChange={(b) => sh().setView({ snapGrid: b })} />
          </MenuSection>

          <MenuSection title={tr('viewer.viewMenu.guidesValue', { value: guides ? ` (${guides})` : '' })}>
            <p className="px-1 text-[11px] text-neutral-500">{view.rulers ? tr('viewer.viewMenu.dragFromARulerOnto') : tr('viewer.viewMenu.turnOnTheRulersThen')}</p>
            <div className="flex gap-1.5">
              <button type="button" onClick={() => addCentreGuide('y')} className="flex-1 rounded-md border border-neutral-200 px-2 py-1 hover:bg-neutral-50 dark:border-neutral-700 dark:hover:bg-neutral-800">
                {tr('viewer.viewMenu.horizontal')}
              </button>
              <button type="button" onClick={() => addCentreGuide('x')} className="flex-1 rounded-md border border-neutral-200 px-2 py-1 hover:bg-neutral-50 dark:border-neutral-700 dark:hover:bg-neutral-800">
                {tr('viewer.viewMenu.vertical')}
              </button>
            </div>
            <CheckRow label={tr('viewer.viewMenu.showGuides')} checked={view.showGuides} onChange={(b) => sh().setView({ showGuides: b })} />
            <CheckRow label={tr('viewer.viewMenu.snapToGuides')} checked={view.snapGuides} onChange={(b) => sh().setView({ snapGuides: b })} />
            <CheckRow label={tr('viewer.viewMenu.lockGuides')} checked={view.lockGuides} onChange={(b) => sh().setView({ lockGuides: b })} />
            <button type="button" disabled={!guides} onClick={() => useViewer.getState().clearGuides()} className="self-start rounded px-1 py-0.5 font-medium text-red-600 hover:bg-red-50 disabled:opacity-40 dark:text-red-400 dark:hover:bg-red-950/40">
              {tr('viewer.viewMenu.clearAllGuides')}
            </button>
          </MenuSection>

          <MenuSection title={tr('viewer.viewMenu.readingComfort')}>
            <Segmented
              label={tr('viewer.viewMenu.pageColours')}
              value={comfort.tint}
              onChange={(tint) => sh().setComfort({ tint })}
              options={[
                { v: 'none', label: tr('viewer.viewMenu.normal'), icon: <Sun size={13} /> },
                { v: 'night', label: tr('viewer.viewMenu.night'), icon: <Moon size={13} /> },
                { v: 'sepia', label: tr('viewer.viewMenu.sepia'), icon: <Coffee size={13} /> },
              ]}
            />
            <CheckRow label={tr('viewer.viewMenu.keepPicturesInOriginalColours')} checked={comfort.keepImages} disabled={comfort.tint !== 'night'} onChange={(b) => sh().setComfort({ keepImages: b })} />
            <CheckRow label={supportsWakeLock() ? tr('viewer.viewMenu.keepScreenAwake') : tr('viewer.viewMenu.keepScreenAwakeBestEffort')} checked={comfort.wakeLock} onChange={(b) => sh().setComfort({ wakeLock: b })} />
          </MenuSection>

          <MenuSection title={tr('viewer.viewMenu.presentation')}>
            <label className="flex items-center gap-2 px-1">
              <span className="flex-1">{tr('viewer.viewMenu.autoAdvanceSeconds0Off')}</span>
              <input type="number" min={0} max={600} value={pres.autoAdvance} onChange={(e) => sh().setPresentationPrefs({ autoAdvance: Math.max(0, Math.min(600, Math.round(Number(e.target.value) || 0))) })} className={clsx(inputCls, 'h-7 w-16 py-0 text-xs')} />
            </label>
            <CheckRow label={tr('viewer.viewMenu.loopAfterTheLastPage')} checked={pres.loop} onChange={(b) => sh().setPresentationPrefs({ loop: b })} />
            <Segmented
              label={tr('viewer.viewMenu.transition')}
              value={pres.transition}
              onChange={(transition) => sh().setPresentationPrefs({ transition })}
              options={[
                { v: 'fade', label: tr('viewer.viewMenu.fade') },
                { v: 'slide', label: tr('viewer.viewMenu.slide') },
                { v: 'none', label: tr('common.none') },
              ]}
            />
          </MenuSection>

          <RunActionMenu close={close} />
        </>
  )
}

/** View > Toolbar section. */
function ToolbarSection() {
  const w = useW()
  return (
    <MenuSection title={w('v.toolbarSection', 'Toolbar')}>
      <ToolbarLabelsRow />
    </MenuSection>
  )
}

/** View > Toolbar > Show labels (also in Customize toolbar). */
function ToolbarLabelsRow() {
  const showLabels = useToolbarConfig((s) => s.showLabels)
  const w = useW()
  return <CheckRow label={w('cust.showLabelsLong', 'Show labels under toolbar icons')} checked={showLabels} onChange={(b) => useToolbarConfig.getState().setShowLabels(b)} />
}
