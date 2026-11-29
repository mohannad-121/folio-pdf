/**
 * Print dialog: page range, copies, paper, sizing, orientation, two-sided instructions, comments,
 * print-as-image and grayscale, plus links to the poster / booklet layouts. Uses the server's
 * printing module when it is installed (and offers "Save as PDF" of its output); otherwise prints
 * from the browser.
 */
import clsx from 'clsx'
import { AlertTriangle, BookOpen, ExternalLink, FileDown, Printer, Server } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { ApiError, runTool } from '../../lib/api'
import { useT } from '../../lib/i18n'
import { TOOLS_BY_ID } from '../../lib/tools'
import { handleGatingError } from '../../lib/upgrade'
import { downloadFile, isValidRange, loadPrintSettings, prepareOnServer, printInBrowser, printingAvailable, printPdfFile, resolvePages, savePrintSettings, type PrintSettings } from '../print'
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
  const dirty = useDirtyCount()
  const [st, setSt] = useState<PrintSettings>(loadPrintSettings)
  const [server, setServer] = useState<boolean | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [instructions, setInstructions] = useState<string | null>(null)

  useEffect(() => {
    let alive = true
    void printingAvailable().then((ok) => alive && setServer(ok))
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
  const layoutTools = LAYOUT_TOOLS.filter((l, i, a) => TOOLS_BY_ID[l.id] && a.findIndex((x) => x.label === l.label && TOOLS_BY_ID[x.id]) === i)

  const run = async (save: boolean) => {
    if (!sel || !fileId || !doc) return
    setError(null)
    setInstructions(null)
    try {
      if (server) {
        setBusy(t('pr.preparing'))
        let res
        try {
          res = await prepareOnServer(fileId, password, eff, sel.spec, (_f, m) => m && setBusy(m))
        } catch (e) {
          // The route itself is gone (the module was removed mid-session): switch to browser printing.
          if (routeMissing(e)) {
            setServer(false)
            throw new Error(t('pr.switchedLocal'))
          }
          throw e
        }
        const out = res.outputs[0]
        if (!out) throw new Error('no output')
        const note = typeof res.data?.duplex_instructions === 'string' && st.duplex !== 'none' ? res.data.duplex_instructions : null
        setInstructions(note)
        for (const w of res.warnings ?? []) useViewer.getState().notify('warning', w)
        if (save) downloadFile(out.file_id)
        else await printPdfFile(out.file_id)
        if (!note) onClose()
      } else {
        if (save) useViewer.getState().notify('info', t('pr.saveHint'))
        setBusy(t('pr.rendering', { page: 1, total: sel.pages.length }))
        await printInBrowser(doc, sel.pages, eff, (d, total) => setBusy(t('pr.rendering', { page: Math.min(d + 1, total), total })))
        onClose()
      }
    } catch (e) {
      if (handleGatingError(e)) {
        setError(null)
      } else if ((e as Error).message === 'popup-blocked') setError(t('pr.popupBlocked'))
      else setError(t('pr.failed', { error: (e as Error).message }))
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
      const out = res.outputs[0]
      if (!out) throw new Error('no output')
      if (save) downloadFile(out.file_id)
      else await printPdfFile(out.file_id)
      setInstructions(t('pr.bookletHint'))
    } catch (e) {
      if (handleGatingError(e)) setError(null)
      else if ((e as Error).message === 'popup-blocked') setError(t('pr.popupBlocked'))
      else setError(t('pr.failed', { error: routeMissing(e) ? t('pr.bookletMissing') : (e as Error).message }))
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
  const select = <K extends keyof PrintSettings>(k: K, opts: { v: PrintSettings[K]; label: string }[], label: string) => (
    <Field label={label}>
      <select value={String(eff[k])} onChange={(e) => set({ [k]: opts.find((o) => String(o.v) === e.target.value)?.v } as Partial<PrintSettings>)} className={inputCls}>
        {opts.map((o) => (
          <option key={String(o.v)} value={String(o.v)}>
            {o.label}
          </option>
        ))}
      </select>
    </Field>
  )

  return (
    <Dialog
      title={t('pr.title')}
      onClose={onClose}
      width="max-w-2xl"
      footer={
        <>
          <span className="me-auto flex items-center gap-1.5 text-xs text-neutral-500">
            {server === null ? <Spinner className="size-3" /> : server ? <Server size={13} /> : <Printer size={13} />}
            <span className="hidden sm:inline">{server === null ? '' : server ? t('pr.server') : t('pr.local')}</span>
          </span>
          <button type="button" className={btnCls} onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="button" className={btnCls} disabled={!sel || !!busy || server === null} onClick={() => void run(true)}>
            <FileDown size={15} /> {t('pr.saveAsPdf')}
          </button>
          <button type="button" className={btnPrimaryCls} disabled={!sel || !!busy || server === null} onClick={() => void run(false)} data-autofocus>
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
      <div className="grid gap-5 text-sm sm:grid-cols-2">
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
          {sel && sel.pages.length > 150 && !server && <span className="mt-1 text-xs text-amber-700 dark:text-amber-300">{t('pr.tooMany', { count: sel.pages.length * Math.max(1, st.copies) })}</span>}
        </fieldset>

        <div className="flex flex-col gap-3">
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
            'scaling',
            [
              { v: 'fit', label: t('pr.fit') },
              { v: 'actual', label: t('pr.actual') },
              { v: 'shrink-oversized', label: t('pr.shrink') },
            ],
            t('pr.scaling'),
          )}
          {select(
            'orientation',
            [
              { v: 'auto', label: t('pr.auto') },
              { v: 'portrait', label: t('pr.portrait') },
              { v: 'landscape', label: t('pr.landscape') },
            ],
            t('pr.orientation'),
          )}
        </div>

        <div className="flex flex-col gap-3">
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
          {st.duplex !== 'none' && <p className="text-xs text-neutral-500">{t('pr.duplexHint')}</p>}
          {select(
            'comments',
            [
              { v: 'none', label: t('pr.commentsNone') },
              { v: 'document', label: t('pr.commentsDocument') },
              ...(server !== false ? [{ v: 'summary' as const, label: t('pr.commentsSummary') }] : []),
            ],
            t('pr.comments'),
          )}
        </div>

        <div className="flex flex-col gap-2">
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
          {fileId && (
            <div className="mt-1">
              <div className="mb-1 text-xs font-medium text-neutral-600 dark:text-neutral-400">{t('pr.morePrinting')}</div>
              <ul className="flex flex-col gap-0.5">
                <li className="flex flex-wrap items-center gap-x-2 text-xs">
                  <button type="button" disabled={!!busy} onClick={() => void booklet(false)} className="inline-flex items-center gap-1 font-medium text-brand-700 hover:underline disabled:opacity-50 dark:text-brand-300" title={t('pr.bookletDesc')}>
                    <BookOpen size={12} /> {t('pr.bookletPrint')}
                  </button>
                  <button type="button" disabled={!!busy} onClick={() => void booklet(true)} className="text-neutral-500 hover:underline disabled:opacity-50">
                    {t('pr.saveAsPdf')}
                  </button>
                </li>
                {layoutTools.map((l) => (
                  <li key={l.id}>
                    <Link to={`/tools/${l.id}?file=${encodeURIComponent(fileId)}`} onClick={onClose} className="inline-flex items-center gap-1 text-xs font-medium text-brand-700 hover:underline dark:text-brand-300">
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
