/**
 * View menu (toolbar popover): presentation, reflow, rulers / grid / guides, reading comfort and
 * presentation settings. Every setting is a per-user preference (see shell.ts).
 */
import clsx from 'clsx'
import { Coffee, Eye, Moon, Presentation as PresentationIcon, Sun, TextInitial } from 'lucide-react'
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

export default function ViewMenu() {
  const view = useShell((s) => s.view)
  const comfort = useShell((s) => s.comfort)
  const t = useT()
  const active = view.rulers || view.grid || comfort.tint !== 'none' || comfort.wakeLock
  return (
    <PopoverButton label={t('v.viewOptions')} icon={<Eye size={17} />} active={active}>
      {(close) => <ViewMenuContent close={close} />}
    </PopoverButton>
  )
}

/** The View menu's settings (also shown inside the toolbar's "More" menu when View is hidden). */
export function ViewMenuContent({ close }: { close: () => void }) {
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
          <MenuSection title="Display">
            <div className="grid grid-cols-2 gap-1.5">
              <button
                type="button"
                onClick={() => {
                  close()
                  void enterPresentation()
                }}
                className="flex items-center justify-center gap-1.5 rounded-md border border-neutral-200 px-2 py-1.5 hover:bg-neutral-50 dark:border-neutral-700 dark:hover:bg-neutral-800"
              >
                <PresentationIcon size={14} /> Present {presentKey && <kbd className="text-[10px] text-neutral-400">{presentKey}</kbd>}
              </button>
              <button
                type="button"
                aria-pressed={reflow}
                onClick={() => sh().setReflow(!reflow)}
                className={clsx('flex items-center justify-center gap-1.5 rounded-md border px-2 py-1.5', reflow ? 'border-brand-300 bg-brand-50 text-brand-700 dark:border-brand-700 dark:bg-brand-900/40 dark:text-brand-200' : 'border-neutral-200 hover:bg-neutral-50 dark:border-neutral-700 dark:hover:bg-neutral-800')}
              >
                <TextInitial size={14} /> Reflow
              </button>
            </div>
          </MenuSection>

          <MenuSection title="Rulers & grid">
            <CheckRow label="Rulers" shortcut={rulersKey} checked={view.rulers} onChange={(b) => sh().setView({ rulers: b })} />
            <label className="flex items-center gap-2 px-1">
              <span className="flex-1">Units</span>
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
            <CheckRow label="Grid" shortcut={gridKey} checked={view.grid} onChange={(b) => sh().setView({ grid: b })} />
            <div className={clsx('grid grid-cols-[1fr_auto] items-center gap-x-2 gap-y-1.5 pl-6 pr-1', !view.grid && 'opacity-50')}>
              <label htmlFor="v-grid-spacing">Spacing ({view.unit})</label>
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
              <label htmlFor="v-grid-subdiv">Subdivisions</label>
              <input id="v-grid-subdiv" type="number" min={1} max={10} value={view.gridSubdiv} onChange={(e) => sh().setView({ gridSubdiv: Math.max(1, Math.min(10, Math.round(Number(e.target.value) || 1))) })} className={clsx(inputCls, 'h-7 w-20 py-0 text-xs')} />
              <label htmlFor="v-grid-color">Colour</label>
              <input id="v-grid-color" type="color" value={view.gridColor} onChange={(e) => sh().setView({ gridColor: e.target.value })} className="h-7 w-20 cursor-pointer rounded border border-neutral-300 bg-transparent p-0.5 dark:border-neutral-600" />
            </div>
            <CheckRow label="Snap to grid" checked={view.snapGrid} disabled={!view.grid} onChange={(b) => sh().setView({ snapGrid: b })} />
          </MenuSection>

          <MenuSection title={`Guides${guides ? ` (${guides})` : ''}`}>
            <p className="px-1 text-[11px] text-neutral-500">{view.rulers ? 'Drag from a ruler onto the page to add a guide; drag it back to remove it.' : 'Turn on the rulers, then drag from a ruler to add guides.'}</p>
            <div className="flex gap-1.5">
              <button type="button" onClick={() => addCentreGuide('y')} className="flex-1 rounded-md border border-neutral-200 px-2 py-1 hover:bg-neutral-50 dark:border-neutral-700 dark:hover:bg-neutral-800">
                + Horizontal
              </button>
              <button type="button" onClick={() => addCentreGuide('x')} className="flex-1 rounded-md border border-neutral-200 px-2 py-1 hover:bg-neutral-50 dark:border-neutral-700 dark:hover:bg-neutral-800">
                + Vertical
              </button>
            </div>
            <CheckRow label="Show guides" checked={view.showGuides} onChange={(b) => sh().setView({ showGuides: b })} />
            <CheckRow label="Snap to guides" checked={view.snapGuides} onChange={(b) => sh().setView({ snapGuides: b })} />
            <CheckRow label="Lock guides" checked={view.lockGuides} onChange={(b) => sh().setView({ lockGuides: b })} />
            <button type="button" disabled={!guides} onClick={() => useViewer.getState().clearGuides()} className="self-start rounded px-1 py-0.5 font-medium text-red-600 hover:bg-red-50 disabled:opacity-40 dark:text-red-400 dark:hover:bg-red-950/40">
              Clear all guides
            </button>
          </MenuSection>

          <MenuSection title="Reading comfort">
            <Segmented
              label="Page colours"
              value={comfort.tint}
              onChange={(tint) => sh().setComfort({ tint })}
              options={[
                { v: 'none', label: 'Normal', icon: <Sun size={13} /> },
                { v: 'night', label: 'Night', icon: <Moon size={13} /> },
                { v: 'sepia', label: 'Sepia', icon: <Coffee size={13} /> },
              ]}
            />
            <CheckRow label="Keep pictures in original colours" checked={comfort.keepImages} disabled={comfort.tint !== 'night'} onChange={(b) => sh().setComfort({ keepImages: b })} />
            <CheckRow label={supportsWakeLock() ? 'Keep screen awake' : 'Keep screen awake (best effort)'} checked={comfort.wakeLock} onChange={(b) => sh().setComfort({ wakeLock: b })} />
          </MenuSection>

          <MenuSection title="Presentation">
            <label className="flex items-center gap-2 px-1">
              <span className="flex-1">Auto-advance (seconds, 0 = off)</span>
              <input type="number" min={0} max={600} value={pres.autoAdvance} onChange={(e) => sh().setPresentationPrefs({ autoAdvance: Math.max(0, Math.min(600, Math.round(Number(e.target.value) || 0))) })} className={clsx(inputCls, 'h-7 w-16 py-0 text-xs')} />
            </label>
            <CheckRow label="Loop after the last page" checked={pres.loop} onChange={(b) => sh().setPresentationPrefs({ loop: b })} />
            <Segmented
              label="Transition"
              value={pres.transition}
              onChange={(transition) => sh().setPresentationPrefs({ transition })}
              options={[
                { v: 'fade', label: 'Fade' },
                { v: 'slide', label: 'Slide' },
                { v: 'none', label: 'None' },
              ]}
            />
          </MenuSection>
        </>
  )
}
