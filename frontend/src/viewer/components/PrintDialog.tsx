/**
 * Print dialog: page range, copies, paper, sizing (fit, actual size, shrink oversized, custom %,
 * several pages per sheet with order and borders), orientation, two-sided printing, comments
 * (document, document and stamps, document and markups, summary), layers (print state or "as
 * shown"), print-as-image and grayscale, with a live preview of the first sheet. Uses the server's
 * printing module when it is installed (and offers "Save as PDF" of its output); otherwise prints
 * from the browser. Also: booklet, poster and with-comments layouts and print separations.
 *
 * On the desktop app (when the Electron bridge lists printers) it shows a printer picker and sends
 * the prepared PDF straight to that printer, with real copies and duplex.
 */
import clsx from 'clsx'
import { AlertTriangle, BookOpen, ExternalLink, FileDown, Layers, Palette, Printer, Server } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { ApiError, runTool, type ToolResult } from '../../lib/api'
import { useT } from '../../lib/i18n'
import { TOOLS_BY_ID } from '../../lib/tools'
import { handleGatingError } from '../../lib/upgrade'
import {
  PAGES_PER_SHEET,
  composeSheet,
  downloadFile,
  isValidRange,
  listDesktopPrinters,
  loadPrintSettings,
  prepareOnServer,
  printInBrowser,
  printLayerConfig,
  printOnDesktop,
  printingAvailable,
  printPdfFile,
  resolvePages,
  savePrintSettings,
  separationsOnServer,
  sheetGroups,
  type DesktopPrinter,
  type PagesPerSheet,
  type PrintOutcome,
  type PrintSettings,
} from '../print'
import { useDirtyCount, useViewer } from '../store'
import { Dialog, Field, Spinner, btnCls, btnPrimaryCls, inputCls } from './ui'

/** Tools that lay pages out differently for print, shown when the catalog has them. */
const LAYOUT_TOOLS: { id: string; label: 'pr.poster' | 'pr.withComments' }[] = [
  { id: 'poster-print', label: 'pr.poster' },
  { id: 'print-with-comments', label: 'pr.withComments' },
]

/** FastAPI's answer for a route that does not exist (404) or exists only for another method (405). */
function routeMissing(e: unknown): boolean {
  return e instanceof ApiError && ((e.status === 404 && e.message.trim() === 'Not Found') || e.status === 405)
}

/** `onSave` saves the pending edits; the viewer reopens this dialog on the saved file afterwards. */
export default function PrintDialog({ onClose, onSave, saving = false }: { onClose: () => void; onSave: () => void; saving?: boolean }) {
  const t = useT()
  const fileId = useViewer((s) => s.fileId)
  const doc = useViewer((s) => s.doc)
  const password = useViewer((s) => s.password)
  const pageCount = useViewer((s) => s.info?.page_count ?? 0)
  const currentPage = useViewer((s) => s.currentPage)
  const bookmarks = useViewer((s) => s.bookmarks)
  const outline = useViewer((s) => s.info?.outline)
  const layerVisibility = useViewer((s) => s.layerVisibility)
  const hasLayerOverrides = Object.keys(layerVisibility).length > 0
  const dirty = useDirtyCount()
  const [st, setSt] = useState<PrintSettings>(loadPrintSettings)
  const [server, setServer] = useState<boolean | null>(null)
  const [printers, setPrinters] = useState<DesktopPrinter[] | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [instructions, setInstructions] = useState<string | null>(null)

  useEffect(() => {
    let alive = true
    void printingAvailable().then((ok) => alive && setServer(ok))
    void listDesktopPrinters().then((list) => alive && setPrinters(list && list.length ? list : null))
    return () => {
      alive = false
    }
  }, [])

  const set = (patch: Partial<PrintSettings>) => {
    setSt((o) => {
      const n = { ...o, ...patch }
      savePrintSettings(n)
      return n
    })
    setError(null)
  }

  // "Bookmarked" covers the user's own bookmarks and the PDF's outline (bookmarks panel).
  const bookmarked = [...bookmarks.map((b) => b.page), ...(outline ?? []).map((o) => o.page)].filter((p) => p >= 1 && p <= pageCount)
  // Comment summaries need the server module; a remembered "summary" prints as shown without it.
  const eff: PrintSettings = server === false && st.comments === 'summary' ? { ...st, comments: 'document' } : st
  const sel = resolvePages(eff, { currentPage, pageCount, bookmarked })
  const customBad = st.range === 'custom' && st.custom.trim() !== '' && !isValidRange(st.custom)
  const percentBad = st.scaling === 'custom' && !(st.percent >= 1 && st.percent <= 1000)
  const layoutTools = LAYOUT_TOOLS.filter((l, i, a) => TOOLS_BY_ID[l.id] && a.findIndex((x) => x.label === l.label && TOOLS_BY_ID[x.id]) === i)
  const desktop = !!printers
  const desktopJob = { printer: st.printer || undefined, copies: st.copies, duplex: st.duplex, grayscale: st.grayscale }
  const printerName = printers?.find((p) => p.name === st.printer)?.displayName ?? (st.printer || 'the default printer')
  /** Report a desktop print job; throws on a real failure so the dialog shows it. */
  const reportDesktop = (r: PrintOutcome): boolean => {
    if (r.ok) {
      useViewer.getState().notify('success', `Sent to ${printerName}`)
      return true
    }
    if (r.cancelled) return false
    throw new Error(r.reason || t('viewer.printDialog.thePrinterDidNotAccept'))
  }
  const sheets = sel ? Math.ceil(sel.pages.length / eff.pagesPerSheet) : 0

  /** Print or save a server output (desktop printer, browser frame or download). False: the user cancelled. */
  const deliver = async (res: ToolResult, save: boolean): Promise<boolean> => {
    const out = res.outputs[0]
    if (!out) throw new Error(t('viewer.printDialog.noOutput'))
    for (const w of res.warnings ?? []) useViewer.getState().notify('warning', w)
    if (save) {
      downloadFile(out.file_id)
      return true
    }
    if (desktop) {
      setBusy(t('pr.rendering', { page: 1, total: 1 }))
      const r = await printOnDesktop(out.file_id, desktopJob, (d, total) => setBusy(t('pr.rendering', { page: Math.min(d + 1, total), total })))
      return reportDesktop(r)
    }
    await printPdfFile(out.file_id)
    return true
  }

  const fail = (e: unknown) => {
    if (handleGatingError(e)) setError(null)
    else if ((e as Error).message === 'popup-blocked') setError(t('pr.popupBlocked'))
    else setError(t('pr.failed', { error: (e as Error).message }))
  }

  const run = async (save: boolean) => {
    if (!sel || !fileId || !doc || percentBad) return
    setError(null)
    setInstructions(null)
    try {
      if (server) {
        setBusy(t('pr.preparing'))
        let res
        try {
          res = await prepareOnServer(fileId, password, eff, sel.spec, (_f, m) => m && setBusy(m), { layerVisibility, deviceHandlesCopies: desktop && !save })
        } catch (e) {
          // The route itself is gone (the module was removed mid-session): switch to browser printing.
          if (routeMissing(e)) {
            setServer(false)
            throw new Error(t('pr.switchedLocal'))
          }
          throw e
        }
        const note = typeof res.data?.duplex_instructions === 'string' && st.duplex !== 'none' && !(desktop && !save && (st.duplex === 'long-edge' || st.duplex === 'short-edge')) ? res.data.duplex_instructions : null
        setInstructions(note)
        const delivered = await deliver(res, save)
        if (!note && delivered) onClose()
      } else {
        if (save) useViewer.getState().notify('info', t('pr.saveHint'))
        setBusy(t('pr.rendering', { page: 1, total: sheets }))
        const r = await printInBrowser(doc, sel.pages, eff, (d, total) => setBusy(t('pr.rendering', { page: Math.min(d + 1, total), total })), layerVisibility, desktop && !save ? desktopJob : undefined)
        if (desktop && !save ? reportDesktop(r) : true) onClose()
      }
    } catch (e) {
      fail(e)
    } finally {
      setBusy(null)
    }
  }

  /** Saddle-stitch booklet (POST /api/organize/booklet), then print or save it. */
  const booklet = async (save: boolean) => {
    if (!fileId) return
    setError(null)
    setInstructions(null)
    setBusy(t('pr.preparing'))
    try {
      const res = await runTool('/api/organize/booklet', { file_id: fileId, password: password ?? null }, (_f, m) => m && setBusy(m))
      await deliver(res, save)
      setInstructions(t('pr.bookletHint'))
    } catch (e) {
      if (routeMissing(e)) setError(t('pr.failed', { error: t('pr.bookletMissing') }))
      else fail(e)
    } finally {
      setBusy(null)
    }
  }

  /** One grayscale sheet per ink plate per page (POST /api/printing/separations). */
  const separations = async (save: boolean) => {
    if (!fileId || !sel) return
    setError(null)
    setInstructions(null)
    setBusy(t('pr.preparing'))
    try {
      const res = await separationsOnServer(fileId, password, sel.spec, (_f, m) => m && setBusy(m))
      await deliver(res, save)
      setInstructions(t('viewer.printDialog.separationsOneSheetPerInk'))
    } catch (e) {
      if (routeMissing(e)) setError(t('pr.failed', { error: t('viewer.printDialog.printSeparationsNeedsThePrinting') }))
      else fail(e)
    } finally {
      setBusy(null)
    }
  }

  const radio = (v: PrintSettings['range'], label: string, disabled = false) => (
    <label className={clsx('flex items-center gap-2 py-0.5', disabled && 'opacity-40')}>
      <input type="radio" name="pr-range" value={v} checked={st.range === v} disabled={disabled} onChange={() => set({ range: v })} className="accent-brand-600" />
      {label}
    </label>
  )
  const select = <K extends keyof PrintSettings>(k: K, opts: { v: PrintSettings[K]; label: string }[], label: string, disabled = false) => (
    <Field label={label}>
      <select value={String(eff[k])} disabled={disabled} onChange={(e) => set({ [k]: opts.find((o) => String(o.v) === e.target.value)?.v } as Partial<PrintSettings>)} className={inputCls}>
        {opts.map((o) => (
          <option key={String(o.v)} value={String(o.v)}>
            {o.label}
          </option>
        ))}
      </select>
    </Field>
  )
  const linkBtn = 'inline-flex items-center gap-1 font-medium text-brand-700 hover:underline disabled:opacity-50 dark:text-brand-300'

  return (
    <Dialog
      title={t('pr.title')}
      onClose={onClose}
      width="max-w-3xl"
      footer={
        <>
          <span className="me-auto flex items-center gap-1.5 text-xs text-neutral-500">
            {server === null ? <Spinner className="size-3" /> : server ? <Server size={13} /> : <Printer size={13} />}
            <span className="hidden sm:inline">{server === null ? '' : desktop ? t('viewer.printDialog.printsOnThisComputer') : server ? t('pr.server') : t('pr.local')}</span>
          </span>
          <button type="button" className={btnCls} onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="button" className={btnCls} disabled={!sel || !!busy || server === null || percentBad} onClick={() => void run(true)}>
            <FileDown size={15} /> {t('pr.saveAsPdf')}
          </button>
          <button type="button" className={btnPrimaryCls} disabled={!sel || !!busy || server === null || percentBad} onClick={() => void run(false)} data-autofocus>
            {busy ? <Spinner className="size-3.5 border-white/40 border-t-white" /> : <Printer size={15} />} {busy ?? t('pr.print')}
          </button>
        </>
      }
    >
      {dirty > 0 && (
        <div className="mb-3 flex items-center gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:border-amber-900/60 dark:bg-amber-950/40 dark:text-amber-200">
          <AlertTriangle size={14} className="shrink-0" />
          <span className="flex-1">{t('pr.unsaved')}</span>
          <button type="button" onClick={onSave} disabled={saving} className="inline-flex items-center gap-1 rounded bg-amber-600 px-2 py-0.5 font-medium text-white hover:bg-amber-700 disabled:opacity-60">
            {saving && <Spinner className="size-3 border-white/40 border-t-white" />}
            {t('pr.saveFirst')}
          </button>
        </div>
      )}
      <div className="grid gap-5 text-sm md:grid-cols-[1fr_1fr_12rem]">
        <div className="flex flex-col gap-4">
          {desktop && printers && (
            <Field label={t('viewer.printDialog.printer')}>
              <select value={st.printer} onChange={(e) => set({ printer: e.target.value })} className={inputCls}>
                <option value="">{t('viewer.printDialog.systemDefault')}{printers.find((p) => p.isDefault) ? ` (${printers.find((p) => p.isDefault)!.displayName ?? printers.find((p) => p.isDefault)!.name})` : ''}</option>
                {printers.map((p) => (
                  <option key={p.name} value={p.name}>
                    {p.displayName || p.name}
                  </option>
                ))}
              </select>
            </Field>
          )}
          <fieldset className="flex flex-col gap-0.5">
            <legend className="mb-1 text-xs font-medium text-neutral-600 dark:text-neutral-400">{t('pr.pages')}</legend>
            {radio('all', t('pr.all'))}
            {radio('current', t('pr.current', { page: currentPage }))}
            {radio('odd', t('pr.odd'))}
            {radio('even', t('pr.even'), pageCount < 2)}
            {radio('bookmarked', t('pr.bookmarked', { count: new Set(bookmarked).size }), !bookmarked.length)}
            {radio('custom', t('pr.custom'))}
            <input
              value={st.custom}
              onChange={(e) => set({ custom: e.target.value, range: 'custom' })}
              onFocus={() => st.range !== 'custom' && set({ range: 'custom' })}
              placeholder={t('pr.customPlaceholder')}
              aria-label={t('pr.custom')}
              aria-invalid={customBad}
              className={clsx(inputCls, 'ms-6 mt-0.5 w-auto', customBad && 'border-red-500')}
            />
            {customBad && <span className="ms-6 text-xs text-red-600">{t('pr.invalidRange')}</span>}
            {sel && sheets > 150 && !server && <span className="mt-1 text-xs text-amber-700 dark:text-amber-300">{t('pr.tooMany', { count: sheets * Math.max(1, st.copies) })}</span>}
          </fieldset>
          <div className="grid grid-cols-2 gap-3">
            <Field label={t('pr.copies')}>
              <input type="number" min={1} max={100} value={st.copies} onChange={(e) => set({ copies: Math.max(1, Math.min(100, Math.round(Number(e.target.value)) || 1)) })} className={inputCls} />
            </Field>
            {select(
              'paper',
              (['A4', 'Letter', 'Legal', 'A3', 'A5', 'Tabloid'] as const).map((p) => ({ v: p, label: p })),
              t('pr.paper'),
            )}
          </div>
          {select(
            'duplex',
            [
              { v: 'none', label: t('pr.duplexNone') },
              { v: 'long-edge', label: t('pr.duplexLong') },
              { v: 'short-edge', label: t('pr.duplexShort') },
              { v: 'manual-front', label: t('pr.duplexManualFront') },
              { v: 'manual-back', label: t('pr.duplexManualBack') },
            ],
            t('pr.duplex'),
          )}
          {st.duplex !== 'none' && <p className="-mt-2 text-xs text-neutral-500">{desktop && (st.duplex === 'long-edge' || st.duplex === 'short-edge') ? t('viewer.printDialog.thePrinterPrintsBothSides') : t('pr.duplexHint')}</p>}
        </div>

        <div className="flex flex-col gap-3">
          <div className="grid grid-cols-2 gap-3">
            {select(
              'scaling',
              [
                { v: 'fit', label: t('pr.fit') },
                { v: 'actual', label: t('pr.actual') },
                { v: 'shrink-oversized', label: t('pr.shrink') },
                { v: 'custom', label: t('viewer.printDialog.customScale') },
              ],
              t('pr.scaling'),
            )}
            {st.scaling === 'custom' ? (
              <Field label={t('viewer.printDialog.scale')}>
                <input type="number" min={1} max={1000} step={5} value={st.percent} onChange={(e) => set({ percent: Number(e.target.value) })} aria-invalid={percentBad} className={clsx(inputCls, percentBad && 'border-red-500')} />
              </Field>
            ) : (
              select(
                'orientation',
                [
                  { v: 'auto', label: t('pr.auto') },
                  { v: 'portrait', label: t('pr.portrait') },
                  { v: 'landscape', label: t('pr.landscape') },
                ],
                t('pr.orientation'),
              )
            )}
          </div>
          {st.scaling === 'custom' &&
            select(
              'orientation',
              [
                { v: 'auto', label: t('pr.auto') },
                { v: 'portrait', label: t('pr.portrait') },
                { v: 'landscape', label: t('pr.landscape') },
              ],
              t('pr.orientation'),
            )}
          <div className="grid grid-cols-2 gap-3">
            <Field label={t('viewer.printDialog.pagesPerSheet')}>
              <select value={st.pagesPerSheet} onChange={(e) => set({ pagesPerSheet: Number(e.target.value) as PagesPerSheet })} className={inputCls}>
                {PAGES_PER_SHEET.map((n) => (
                  <option key={n} value={n}>
                    {n}
                  </option>
                ))}
              </select>
            </Field>
            {select(
              'nupOrder',
              [
                { v: 'horizontal', label: t('viewer.printDialog.horizontal') },
                { v: 'horizontal-reversed', label: t('viewer.printDialog.horizontalReversed') },
                { v: 'vertical', label: t('viewer.printDialog.vertical') },
                { v: 'vertical-reversed', label: t('viewer.printDialog.verticalReversed') },
              ],
              'Page order',
              st.pagesPerSheet === 1,
            )}
          </div>
          {st.pagesPerSheet > 1 && (
            <label className="-mt-1 flex items-center gap-2">
              <input type="checkbox" checked={st.nupBorders} onChange={(e) => set({ nupBorders: e.target.checked })} className="accent-brand-600" /> {t('viewer.printDialog.printPageBorders')}
            </label>
          )}
          {select(
            'comments',
            [
              { v: 'none', label: t('pr.commentsNone') },
              { v: 'document', label: t('pr.commentsDocument') },
              { v: 'document-and-stamps', label: t('viewer.printDialog.documentAndStamps') },
              { v: 'document-and-markups', label: t('viewer.printDialog.documentAndMarkups') },
              ...(server !== false ? [{ v: 'summary' as const, label: t('pr.commentsSummary') }] : []),
            ],
            t('pr.comments'),
          )}
          <label className="flex items-start gap-2">
            <input type="checkbox" checked={st.layersAsShown} onChange={(e) => set({ layersAsShown: e.target.checked })} className="mt-0.5 accent-brand-600" />
            <span>
              {t('viewer.printDialog.printLayersAsShown')}
              <span className="block text-xs text-neutral-500">{hasLayerOverrides ? t('viewer.printDialog.usesTheLayersYouHave') : t('viewer.printDialog.offEachLayerPrintsAccording')}</span>
            </span>
          </label>
          <label className="flex items-start gap-2">
            <input type="checkbox" checked={st.grayscale} onChange={(e) => set({ grayscale: e.target.checked })} className="mt-0.5 accent-brand-600" />
            {t('pr.grayscale')}
          </label>
          <label className="flex items-start gap-2">
            <input type="checkbox" checked={st.asImage || server === false} disabled={server === false} onChange={(e) => set({ asImage: e.target.checked })} className="mt-0.5 accent-brand-600" />
            <span>
              {t('pr.asImage')}
              <span className="block text-xs text-neutral-500">{t('pr.asImageHint')}</span>
            </span>
          </label>
        </div>

        <div className="flex flex-col gap-3">
          <SheetPreview settings={eff} pages={sel?.pages ?? []} layerVisibility={layerVisibility} />
          <p className="text-center text-xs tabular-nums text-neutral-500" aria-live="polite">
            {sel ? t('viewer.printDialog.sheetsSheetValueValue2', { sheets, value: sheets === 1 ? '' : 's', value2: st.copies > 1 ? t('viewer.printDialog.copiesCopies', { copies: st.copies }) : '' }) : ''}
          </p>
          {fileId && (
            <div>
              <div className="mb-1 text-xs font-medium text-neutral-600 dark:text-neutral-400">{t('pr.morePrinting')}</div>
              <ul className="flex flex-col gap-1 text-xs">
                <li className="flex flex-wrap items-center gap-x-2">
                  <button type="button" disabled={!!busy} onClick={() => void booklet(false)} className={linkBtn} title={t('pr.bookletDesc')}>
                    <BookOpen size={12} /> {t('pr.bookletPrint')}
                  </button>
                  <button type="button" disabled={!!busy} onClick={() => void booklet(true)} className="text-neutral-500 hover:underline disabled:opacity-50">
                    {t('pr.saveAsPdf')}
                  </button>
                </li>
                {server !== false && (
                  <li className="flex flex-wrap items-center gap-x-2">
                    <button type="button" disabled={!!busy || !sel} onClick={() => void separations(false)} className={linkBtn} title={t('viewer.printDialog.oneGrayscaleSheetPerInk')}>
                      <Palette size={12} /> {t('viewer.printDialog.printSeparations')}
                    </button>
                    <button type="button" disabled={!!busy || !sel} onClick={() => void separations(true)} className="text-neutral-500 hover:underline disabled:opacity-50">
                      {t('pr.saveAsPdf')}
                    </button>
                  </li>
                )}
                {layoutTools.map((l) => (
                  <li key={l.id}>
                    <Link to={`/tools/${l.id}?file=${encodeURIComponent(fileId)}`} onClick={onClose} className={linkBtn}>
                      {t(l.label)} <ExternalLink size={11} className="rtl:-scale-x-100" />
                    </Link>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      </div>

      {instructions && (
        <div role="status" className="mt-4 rounded-lg border border-brand-200 bg-brand-50 px-3 py-2 text-xs text-brand-900 dark:border-brand-800 dark:bg-brand-950/40 dark:text-brand-100">
          <div className="mb-0.5 font-semibold">{t('pr.instructions')}</div>
          {instructions}
        </div>
      )}
      {error && (
        <p role="alert" className="mt-3 text-xs text-red-600">
          {error}
        </p>
      )}
    </Dialog>
  )
}

/** Live preview of the first output sheet (composed with pdf.js like browser printing). */
function SheetPreview({ settings, pages, layerVisibility }: { settings: PrintSettings; pages: number[]; layerVisibility: Record<string, boolean> }) {
  const tr = useT()
  const doc = useViewer((s) => s.doc)
  const ref = useRef<HTMLCanvasElement>(null)
  const [state, setState] = useState<'loading' | 'ready' | 'error'>('loading')
  const group = sheetGroups(pages, settings.pagesPerSheet)[0] ?? null
  const key = JSON.stringify({ group, p: settings.paper, sc: settings.scaling, pc: settings.percent, o: settings.orientation, n: settings.pagesPerSheet, no: settings.nupOrder, b: settings.nupBorders, c: settings.comments, g: settings.grayscale, l: settings.layersAsShown })

  useEffect(() => {
    const canvas = ref.current
    if (!doc || !canvas || !group) return
    let cancelled = false
    const timer = setTimeout(() => {
      setState('loading')
      const work = document.createElement('canvas')
      composeSheet(doc, group, settings, work, 0.9, { layerConfig: printLayerConfig(doc, settings, layerVisibility), isCancelled: () => cancelled })
        .then((ok) => {
          if (!ok || cancelled) return
          canvas.width = work.width
          canvas.height = work.height
          canvas.getContext('2d')?.drawImage(work, 0, 0)
          work.width = work.height = 0
          setState('ready')
        })
        .catch(() => !cancelled && setState('error'))
    }, 150)
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
    // `key` covers the settings that change the sheet.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [doc, key, layerVisibility])

  return (
    <figure className="flex flex-col items-center gap-1">
      <div className="relative grid min-h-40 w-full place-items-center rounded-lg bg-neutral-100 p-3 dark:bg-neutral-800">
        <canvas ref={ref} role="img" aria-label={tr('viewer.printDialog.previewOfTheFirstSheet')} className={clsx('max-h-56 max-w-full bg-white shadow ring-1 ring-black/10', state !== 'ready' && 'opacity-40')} />
        {state === 'loading' && group && <Spinner className="absolute size-4" />}
        {state === 'error' && <span className="absolute text-xs text-red-600">{tr('viewer.printDialog.previewUnavailable')}</span>}
        {!group && <span className="absolute text-xs text-neutral-500">{tr('viewer.printDialog.noPagesSelected')}</span>}
      </div>
      <figcaption className="flex items-center gap-1 text-[11px] text-neutral-500">
        {settings.layersAsShown && <Layers size={11} aria-hidden />} {tr('viewer.printDialog.firstSheet')}
      </figcaption>
    </figure>
  )
}
