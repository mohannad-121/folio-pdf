import clsx from 'clsx'
import { BookOpen, ChevronLeft, ChevronRight, Columns2, Maximize, MoveHorizontal, RotateCcw, RotateCw, Rows3, ZoomIn, ZoomOut } from 'lucide-react'
import { useState } from 'react'
import { resolvePageInput } from '../pageLabels'
import { usePageOrder, useViewer } from '../store'
import type { LayoutMode, ViewRotation } from '../types'
import { IconButton } from './ui'
import { useShortcutLabel } from '../shortcuts'
import { useT } from '../../lib/i18n'

const ZOOM_PRESETS = [0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 3, 4]
/**
 * Zoom 1 draws one PDF point as one CSS pixel. "Actual size" is the printed size instead: a CSS
 * inch is 96 px and a PDF inch is 72 pt, so an A4 page measures 210 mm on a calibrated screen.
 */
const ACTUAL_SIZE_ZOOM = 96 / 72

export default function StatusBar() {
  const t = useT()
  const zoomInKey = useShortcutLabel('zoom-in')
  const zoomOutKey = useShortcutLabel('zoom-out')
  const rotCwKey = useShortcutLabel('rotate-cw')
  const rotCcwKey = useShortcutLabel('rotate-ccw')
  const pageCount = useViewer((s) => s.info?.page_count ?? 0)
  // `s.currentPage` is a physical page number; the box, progress and arrows use its position in
  // the display order (pages may have been dragged into a new order).
  const order = usePageOrder()
  const physicalPage = useViewer((s) => s.currentPage)
  const currentPage = Math.max(1, order.indexOf(physicalPage) + 1)
  const zoom = useViewer((s) => s.zoom)
  const fitMode = useViewer((s) => s.fitMode)
  const layout = useViewer((s) => s.layout)
  const viewRotation = useViewer((s) => s.viewRotation)
  const labels = useViewer((s) => s.pageLabels)
  const physical = order[currentPage - 1] ?? physicalPage
  const label = labels?.[physical - 1]
  const showLabel = !!label && label !== String(currentPage)
  const progress = pageCount > 1 ? (currentPage - 1) / (pageCount - 1) : 1
  const rotate = (d: number) => useViewer.getState().setViewRotation((((viewRotation + d + 360) % 360) as ViewRotation))
  const [pageInput, setPageInput] = useState(String(currentPage))
  const [prevPage, setPrevPage] = useState(currentPage)
  if (prevPage !== currentPage) {
    setPrevPage(currentPage)
    setPageInput(String(currentPage))
  }

  const go = (p: number) => {
    const n = Math.min(pageCount, Math.max(1, Math.round(p)))
    if (Number.isFinite(n) && order[n - 1]) useViewer.getState().scrollToPage(order[n - 1])
  }
  const goInput = () => {
    const n = resolvePageInput(pageInput, order, labels)
    if (n == null) setPageInput(String(currentPage))
    else go(n)
  }

  const layouts: { v: LayoutMode; label: string; icon: React.ReactNode }[] = [
    { v: 'continuous', label: t('viewer.statusBar.continuous'), icon: <Rows3 size={15} /> },
    { v: 'single', label: t('viewer.statusBar.singlePage'), icon: <BookOpen size={15} /> },
    { v: 'spread', label: t('viewer.statusBar.twoPageSpread'), icon: <Columns2 size={15} /> },
  ]

  return (
    <div className="relative flex h-9 items-center gap-1 overflow-x-auto border-t border-neutral-200 bg-white px-2 text-xs text-neutral-700 [scrollbar-width:none] dark:border-neutral-800 dark:bg-neutral-950 dark:text-neutral-300">
      <div className="pointer-events-none absolute inset-x-0 top-0 h-0.5 bg-neutral-100 dark:bg-neutral-800" role="progressbar" aria-label={t('viewer.statusBar.readingProgress')} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(progress * 100)}>
        <div className="h-full origin-left bg-brand-500 transition-transform duration-200 motion-reduce:transition-none" style={{ transform: `scaleX(${progress})` }} />
      </div>
      <IconButton label={t('common.previousPage')} tipSide="top" disabled={currentPage <= 1} onClick={() => go(currentPage - 1)} className="h-7 w-7">
        <ChevronLeft size={15} />
      </IconButton>
      <form
        className="flex items-center gap-1"
        onSubmit={(e) => {
          e.preventDefault()
          goInput()
        }}
      >
        <input
          aria-label={t('common.pageNumber')}
          data-page-input
          value={pageInput}
          onChange={(e) => setPageInput(e.target.value)}
          onBlur={goInput}
          onFocus={(e) => e.target.select()}
          title={labels ? t('viewer.statusBar.typeAPageNumberOr') : t('viewer.statusBar.typeAPageNumber')}
          className="h-6 w-10 shrink-0 rounded border border-neutral-300 bg-white text-center tabular-nums outline-none focus:border-brand-500 dark:border-neutral-600 dark:bg-neutral-800"
        />
        <span className="shrink-0 text-neutral-500">/ {pageCount}</span>
        {showLabel && (
          <span className="ml-1 shrink-0 rounded bg-neutral-100 px-1.5 py-0.5 font-medium text-neutral-600 dark:bg-neutral-800 dark:text-neutral-300" title={t('viewer.statusBar.pageLabelLabelPageCurrentpage', { label, currentPage, pageCount, value: physical !== currentPage ? t('viewer.statusBar.originallyPagePhysical', { physical }) : '' })}>
            {label}
          </span>
        )}
      </form>
      <IconButton label={t('common.nextPage')} tipSide="top" disabled={currentPage >= pageCount} onClick={() => go(currentPage + 1)} className="h-7 w-7">
        <ChevronRight size={15} />
      </IconButton>

      <span className="ml-2 hidden shrink-0 tabular-nums text-neutral-400 sm:inline" aria-hidden>
        {Math.round(progress * 100)}%
      </span>
      <span className="flex-1" />

      <IconButton label={t('common.zoomOut')} shortcut={zoomOutKey} tipSide="top" onClick={() => useViewer.getState().setZoom(zoom / 1.2)} className="h-7 w-7">
        <ZoomOut size={15} />
      </IconButton>
      <select
        aria-label={t('common.zoom')}
        value={fitMode ?? 'custom'}
        onChange={(e) => {
          const v = e.target.value
          if (v === 'width' || v === 'page') useViewer.getState().setFitMode(v)
          else if (v === 'actual') useViewer.getState().setZoom(ACTUAL_SIZE_ZOOM)
          else if (v !== 'custom') useViewer.getState().setZoom(Number(v))
        }}
        className="h-6 rounded border border-neutral-300 bg-white px-1 tabular-nums outline-none dark:border-neutral-600 dark:bg-neutral-800"
      >
        <option value="custom">{Math.round(zoom * 100)}%</option>
        <option value="width">{t('common.fitWidth')}</option>
        <option value="page">{t('common.fitPage')}</option>
        <option value="actual">{t('viewer.statusBar.actualSizePrintSize')}</option>
        {ZOOM_PRESETS.map((z) => (
          <option key={z} value={z}>
            {Math.round(z * 100)}%
          </option>
        ))}
      </select>
      <IconButton label={t('common.zoomIn')} shortcut={zoomInKey} tipSide="top" onClick={() => useViewer.getState().setZoom(zoom * 1.2)} className="h-7 w-7">
        <ZoomIn size={15} />
      </IconButton>
      <IconButton label={t('common.fitWidth')} tipSide="top" active={fitMode === 'width'} onClick={() => useViewer.getState().setFitMode('width')} className="h-7 w-7">
        <MoveHorizontal size={15} />
      </IconButton>
      <IconButton label={t('common.fitPage')} tipSide="top" active={fitMode === 'page'} onClick={() => useViewer.getState().setFitMode('page')} className="h-7 w-7">
        <Maximize size={15} />
      </IconButton>
      <span className="mx-1 h-5 w-px bg-neutral-200 dark:bg-neutral-700" />
      <IconButton label={t('viewer.statusBar.rotateViewLeft')} shortcut={rotCcwKey} tipSide="top" onClick={() => rotate(-90)} className="h-7 w-7">
        <RotateCcw size={15} />
      </IconButton>
      <IconButton label={t('viewer.statusBar.rotateViewRightValue', { value: viewRotation ? t('viewer.statusBar.nowViewrotation', { viewRotation }) : '' })} shortcut={rotCwKey} tipSide="top" onClick={() => rotate(90)} className="h-7 w-7">
        <RotateCw size={15} />
      </IconButton>
      <div className="ml-1 flex items-center rounded-md border border-neutral-200 p-0.5 dark:border-neutral-700">
        {layouts.map((l) => (
          <button
            key={l.v}
            type="button"
            aria-label={l.label}
            data-tip={l.label}
            data-tip-side="top"
            onClick={() => useViewer.getState().setLayout(l.v)}
            className={clsx('v-tip relative grid h-6 w-7 place-items-center rounded', layout === l.v ? 'bg-brand-100 text-brand-700 dark:bg-brand-900/50 dark:text-brand-200' : 'hover:bg-neutral-100 dark:hover:bg-neutral-800')}
          >
            {l.icon}
          </button>
        ))}
      </div>
    </div>
  )
}
