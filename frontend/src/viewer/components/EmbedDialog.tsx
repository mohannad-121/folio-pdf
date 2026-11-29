/**
 * "Share & embed": builds an <iframe> snippet, a script snippet (public/embed.js) and a direct link
 * for the read-only embedded viewer at /embed/:fileId, with a live preview.
 */
import clsx from 'clsx'
import { Check, Clock, Code2, Copy, Eye, EyeOff, Link2, TriangleAlert } from 'lucide-react'
import { useEffect, useId, useState } from 'react'
import { getJson } from '../../lib/api'
import { embedUrl, iframeSnippet, scriptSnippet, type EmbedOptions, type EmbedTheme } from '../embed/protocol'
import { loadPref, savePref } from '../prefs'
import { useDirtyCount, useViewer } from '../store'
import { btnCls, btnPrimaryCls, Dialog, Field, inputCls, Toggle } from './ui'
import { useT } from '../../lib/i18n'

type Format = 'html' | 'js' | 'link'

interface Prefs {
  toolbar: boolean
  download: boolean
  print: boolean
  search: boolean
  theme: EmbedTheme
  width: string
  height: string
  format: Format
  preview: boolean
}

const PREF_KEY = 'folio.viewer.embed'
const DEFAULTS: Prefs = { toolbar: true, download: true, print: true, search: true, theme: 'auto', width: '100%', height: '600', format: 'html', preview: true }

function loadPrefs(): Prefs {
  const raw = loadPref<Partial<Prefs>>(PREF_KEY, {})
  const p = { ...DEFAULTS, ...(raw && typeof raw === 'object' ? raw : {}) }
  if (!['html', 'js', 'link'].includes(p.format)) p.format = 'html'
  if (!['auto', 'light', 'dark'].includes(p.theme)) p.theme = 'auto'
  return p
}

function cssLength(v: string, fallback: string): string {
  const t = v.trim()
  if (/^\d+(\.\d+)?$/.test(t)) return `${t}px`
  if (/^\d+(\.\d+)?(px|%|vh|vw|rem|em)$/.test(t)) return t
  return fallback
}

function formatTtl(seconds: number): string {
  if (seconds % 86400 === 0) return `${seconds / 86400} day${seconds === 86400 ? '' : 's'}`
  if (seconds >= 3600) return `${Math.round(seconds / 3600)} hours`
  return `${Math.max(1, Math.round(seconds / 60))} minutes`
}

export default function EmbedDialog({ onClose }: { onClose: () => void }) {
  const tr = useT()
  const id = useId()
  const fileId = useViewer((s) => s.fileId)
  const fileName = useViewer((s) => s.info?.file.name ?? '')
  const currentPage = useViewer((s) => s.currentPage)
  const pageCount = useViewer((s) => s.info?.page_count ?? 0)
  const dirty = useDirtyCount()
  const [prefs, setPrefs] = useState<Prefs>(loadPrefs)
  const [startPage, setStartPage] = useState(String(currentPage))
  const [copied, setCopied] = useState(false)
  const [ttl, setTtl] = useState<number | null>(null)

  useEffect(() => savePref(PREF_KEY, prefs), [prefs])
  useEffect(() => {
    let alive = true
    getJson<{ file_ttl_seconds?: number }>('/api/developer/info')
      .then((r) => alive && typeof r.file_ttl_seconds === 'number' && setTtl(r.file_ttl_seconds))
      .catch(() => undefined)
    return () => {
      alive = false
    }
  }, [])

  const set = <K extends keyof Prefs>(k: K, v: Prefs[K]) => setPrefs((p) => ({ ...p, [k]: v }))
  const base = typeof window !== 'undefined' ? window.location.origin : ''
  const webOrigin = /^https?:/.test(base)
  const page = Math.min(Math.max(1, Number.parseInt(startPage, 10) || 1), Math.max(1, pageCount || 1))
  const options: Partial<EmbedOptions> = { toolbar: prefs.toolbar, download: prefs.download, print: prefs.print, search: prefs.search, theme: prefs.theme, page }
  const size = { width: cssLength(prefs.width, '100%'), height: cssLength(prefs.height, '600px'), title: fileName || tr('viewer.embedDialog.pdfDocument') }
  const url = fileId ? embedUrl(base, fileId, options) : ''
  const code = !fileId ? '' : prefs.format === 'html' ? iframeSnippet(url, size) : prefs.format === 'js' ? scriptSnippet(base, fileId, options, size) : url

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(code)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1800)
    } catch {
      const el = document.getElementById(`${id}-code`)
      if (el) window.getSelection()?.selectAllChildren(el)
    }
  }

  const formats: { id: Format; label: string; icon: React.ReactNode }[] = [
    { id: 'html', label: 'HTML', icon: <Code2 size={14} /> },
    { id: 'js', label: 'JavaScript', icon: <Code2 size={14} /> },
    { id: 'link', label: tr('common.link'), icon: <Link2 size={14} /> },
  ]

  return (
    <Dialog
      title={tr('viewer.embedDialog.shareEmbed')}
      onClose={onClose}
      width="max-w-3xl"
      footer={
        <>
          <a href="/developers#embed" target="_blank" rel="noopener" className="me-auto text-xs font-medium text-brand-700 hover:underline dark:text-brand-300">
            {tr('viewer.embedDialog.embedApiReference')}
          </a>
          <button type="button" className={btnCls} onClick={onClose}>
            {tr('common.close')}
          </button>
          <button type="button" className={btnPrimaryCls} onClick={() => void copy()} disabled={!code}>
            {copied ? <Check size={15} /> : <Copy size={15} />}
            {copied ? tr('common.copied') : tr('viewer.embedDialog.copyCode')}
          </button>
        </>
      }
    >
      {!fileId ? (
        <p className="text-sm text-neutral-500">{tr('viewer.embedDialog.openADocumentFirst')}</p>
      ) : (
        <div className="grid gap-4 md:grid-cols-[minmax(0,15rem)_minmax(0,1fr)]">
          <div className="flex flex-col gap-3">
            <fieldset className="flex flex-col gap-2">
              <legend className="mb-1 text-xs font-semibold text-neutral-700 dark:text-neutral-300">{tr('viewer.embedDialog.viewer')}</legend>
              <Toggle checked={prefs.toolbar} onChange={(b) => set('toolbar', b)} label={tr('viewer.embedDialog.showToolbar')} />
              <Toggle checked={prefs.search} onChange={(b) => set('search', b)} label={tr('viewer.embedDialog.searchBox')} />
              <Toggle checked={prefs.download} onChange={(b) => set('download', b)} label={tr('common.allowDownload')} />
              <Toggle checked={prefs.print} onChange={(b) => set('print', b)} label={tr('common.allowPrinting')} />
            </fieldset>
            <Field label={tr('viewer.embedDialog.startOnPage')}>
              <input type="number" min={1} max={pageCount || undefined} value={startPage} onChange={(e) => setStartPage(e.target.value)} onKeyDown={(e) => e.stopPropagation()} className={inputCls} />
            </Field>
            <Field label={tr('common.theme')}>
              <select value={prefs.theme} onChange={(e) => set('theme', e.target.value as EmbedTheme)} className={inputCls}>
                <option value="auto">{tr('viewer.embedDialog.matchTheVisitorsSystem')}</option>
                <option value="light">{tr('common.light')}</option>
                <option value="dark">{tr('common.dark')}</option>
              </select>
            </Field>
            <div className="grid grid-cols-2 gap-2">
              <Field label={tr('common.width')}>
                <input value={prefs.width} onChange={(e) => set('width', e.target.value)} onKeyDown={(e) => e.stopPropagation()} className={inputCls} placeholder="100%" />
              </Field>
              <Field label={tr('viewer.embedDialog.height')}>
                <input value={prefs.height} onChange={(e) => set('height', e.target.value)} onKeyDown={(e) => e.stopPropagation()} className={inputCls} placeholder="600" />
              </Field>
            </div>
          </div>

          <div className="flex min-w-0 flex-col gap-3">
            <div role="radiogroup" aria-label={tr('viewer.embedDialog.snippetFormat')} className="inline-flex self-start rounded-lg border border-neutral-200 bg-neutral-100 p-0.5 dark:border-neutral-700 dark:bg-neutral-800">
              {formats.map((f) => (
                <button
                  key={f.id}
                  type="button"
                  role="radio"
                  aria-checked={prefs.format === f.id}
                  onClick={() => set('format', f.id)}
                  className={clsx('inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition', prefs.format === f.id ? 'bg-white text-neutral-900 shadow-sm dark:bg-neutral-950 dark:text-white' : 'text-neutral-600 hover:text-neutral-900 dark:text-neutral-400 dark:hover:text-white')}
                >
                  {f.icon}
                  {f.label}
                </button>
              ))}
            </div>
            <pre id={`${id}-code`} tabIndex={0} aria-label={tr('viewer.embedDialog.embedCode')} className="max-h-56 min-h-24 overflow-auto rounded-lg border border-neutral-200 bg-neutral-50 p-3 font-mono text-[12px] leading-relaxed whitespace-pre-wrap break-all text-neutral-800 dark:border-neutral-700 dark:bg-neutral-950 dark:text-neutral-200">
              {code}
            </pre>
            {prefs.format === 'js' && (
              <p className="text-xs text-neutral-500">
                {tr('viewer.embedDialog.theScriptExposes')} <code className="font-mono">FolioEmbed.create(el, options)</code>{tr('viewer.embedDialog.theReturnedViewerEmits')} <code className="font-mono">ready</code>, <code className="font-mono">page</code> {tr('viewer.embedDialog.and')} <code className="font-mono">selection</code> {tr('viewer.embedDialog.eventsAndAccepts')} <code className="font-mono">goto(page)</code> {tr('viewer.embedDialog.and')} <code className="font-mono">search(q)</code>.
              </p>
            )}

            <div className="flex flex-col gap-1.5 rounded-lg border border-amber-300/70 bg-amber-50 p-3 text-xs text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200">
              <p className="flex items-start gap-2">
                <Clock size={14} className="mt-0.5 shrink-0" aria-hidden />
                <span>
                  {tr('viewer.embedDialog.anyoneWithThisCodeCan')} {ttl ? tr('viewer.embedDialog.ttlAfterUpload', { ttl: formatTtl(ttl) }) : tr('viewer.embedDialog.automaticallyAfterAWhile')}{tr('viewer.embedDialog.andTheEmbedStopsWorking')}
                </span>
              </p>
              {dirty > 0 && (
                <p className="flex items-start gap-2">
                  <TriangleAlert size={14} className="mt-0.5 shrink-0" aria-hidden />
                  <span>{tr('viewer.embedDialog.youHaveDirtyUnsavedChange', { dirty, value: dirty === 1 ? '' : 's' })}</span>
                </p>
              )}
              {!webOrigin && (
                <p className="flex items-start gap-2">
                  <TriangleAlert size={14} className="mt-0.5 shrink-0" aria-hidden />
                  <span>{tr('viewer.embedDialog.thisCopyOfFolioIs')}</span>
                </p>
              )}
            </div>

            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-neutral-700 dark:text-neutral-300">{tr('common.preview')}</span>
              <button type="button" onClick={() => set('preview', !prefs.preview)} className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-xs text-neutral-600 hover:bg-neutral-100 dark:text-neutral-400 dark:hover:bg-neutral-800" aria-pressed={prefs.preview}>
                {prefs.preview ? <EyeOff size={13} /> : <Eye size={13} />}
                {prefs.preview ? tr('viewer.embedDialog.hide') : tr('common.show')}
              </button>
            </div>
            {prefs.preview && <iframe key={url} src={url} title={tr('viewer.embedDialog.embedPreview')} className="h-64 w-full rounded-lg border border-neutral-200 bg-neutral-100 dark:border-neutral-700 dark:bg-neutral-900" />}
          </div>
        </div>
      )}
    </Dialog>
  )
}
