/**
 * "Redact with codes" workspace: upload a PDF, find terms / patterns / PII, assign codes per hit,
 * preview the marks on rendered pages (and draw extra areas), then apply and download the
 * redacted PDF with its redaction log.
 */
import { useCallback, useMemo, useRef, useState, type FormEvent, type PointerEvent as ReactPointerEvent } from 'react'
import {
  ChevronLeft,
  ChevronRight,
  Eraser,
  FileText,
  Highlighter,
  RotateCcw,
  ScanSearch,
  SquareDashedMousePointer,
  SquareDashed,
  ZoomIn,
  ZoomOut,
} from 'lucide-react'
import clsx from 'clsx'
import { getPdfInfo, renderUrl, uploadFiles, type FileOut, type PdfInfo, type PdfPageInfo, type ToolResult } from '../../../lib/api'
import UploadDropzone from '../../../components/UploadDropzone'
import { Badge, Button, Card, CardHeader, ProgressBar, Skeleton, toast } from '../../../components/ui'
import CodePicker from './CodePicker'
import { redactApply, redactCoded, redactMarks, redactPending, redactSearch, type Appearance, type CodeSet, type LogEntry, type PendingMark, type RedactBody } from './policiesApi'
import { Check, Downloads, Field, Notice, Warnings } from './shared'
import { checkboxCls, inputCls, message } from './sharedUtils'

type Rect = [number, number, number, number]

interface Hit {
  id: string
  page: number
  rect: Rect
  kind: string
  label: string
  context: string
  codes: string[]
  selected: boolean
  wholePage?: boolean
}

const PII: { key: 'emails' | 'phones' | 'ssn' | 'credit_cards' | 'iban'; label: string }[] = [
  { key: 'emails', label: 'Email addresses' },
  { key: 'phones', label: 'Phone numbers' },
  { key: 'ssn', label: 'U.S. Social Security numbers' },
  { key: 'credit_cards', label: 'Credit card numbers' },
  { key: 'iban', label: 'IBANs' },
]

const ZOOMS = [0.5, 0.75, 1, 1.25, 1.5, 2]

/* Coordinates: the API works in the page's unrotated space; the render shows the rotated page. */
function unrotatedSize(p: PdfPageInfo): [number, number] {
  return p.rotation % 180 ? [p.height, p.width] : [p.width, p.height]
}
function toDisplay(p: PdfPageInfo, x: number, y: number): [number, number] {
  const [W, H] = unrotatedSize(p)
  switch (((p.rotation % 360) + 360) % 360) {
    case 90:
      return [H - y, x]
    case 180:
      return [W - x, H - y]
    case 270:
      return [y, W - x]
    default:
      return [x, y]
  }
}
function fromDisplay(p: PdfPageInfo, u: number, v: number): [number, number] {
  const [W, H] = unrotatedSize(p)
  switch (((p.rotation % 360) + 360) % 360) {
    case 90:
      return [v, H - u]
    case 180:
      return [W - u, H - v]
    case 270:
      return [W - v, u]
    default:
      return [u, v]
  }
}
/** CSS box (percent of the rendered page) for an unrotated rect. */
function boxStyle(p: PdfPageInfo, r: number[]) {
  const [ax, ay] = toDisplay(p, r[0], r[1])
  const [bx, by] = toDisplay(p, r[2], r[3])
  const x0 = Math.min(ax, bx)
  const y0 = Math.min(ay, by)
  return { left: `${(x0 / p.width) * 100}%`, top: `${(y0 / p.height) * 100}%`, width: `${(Math.abs(bx - ax) / p.width) * 100}%`, height: `${(Math.abs(by - ay) / p.height) * 100}%` }
}

const round2 = (n: number) => Math.round(n * 100) / 100

export default function RedactWorkspace({ sets, codeSetId, onCodeSetChange }: { sets: CodeSet[] | null; codeSetId: string; onCodeSetChange: (id: string) => void }) {
  /* document */
  const [file, setFile] = useState<FileOut | null>(null)
  const [info, setInfo] = useState<PdfInfo | null>(null)
  const [password, setPassword] = useState('')
  const [pwDraft, setPwDraft] = useState('')
  const [needsPassword, setNeedsPassword] = useState(false)
  const [loading, setLoading] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [pending, setPending] = useState<PendingMark[]>([])

  /* search */
  const [terms, setTerms] = useState('')
  const [regex, setRegex] = useState('')
  const [pii, setPii] = useState<Record<string, boolean>>({})
  const [caseSensitive, setCaseSensitive] = useState(false)
  const [wholeWords, setWholeWords] = useState(false)
  const [pages, setPages] = useState('all')
  const [searching, setSearching] = useState(false)
  const [searchError, setSearchError] = useState<string | null>(null)

  /* hits + codes */
  const [hits, setHits] = useState<Hit[]>([])
  const [defaultCodes, setDefaultCodes] = useState<string[]>([])
  const [activeHit, setActiveHit] = useState<string | null>(null)

  /* preview */
  const [page, setPage] = useState(1)
  const [zoom, setZoom] = useState(1)
  const [drawMode, setDrawMode] = useState(false)
  const [draft, setDraft] = useState<{ x0: number; y0: number; x1: number; y1: number } | null>(null)
  const [imgDone, setImgDone] = useState<{ src: string; ok: boolean } | null>(null)
  const overlay = useRef<HTMLDivElement>(null)

  /* output */
  const [ap, setAp] = useState<Appearance>({ fill: '#000000', overlay_text: 'codes', custom_text: '', text_color: '#FFFFFF', font_size: 10, use_code_descriptions: false })
  const [reason, setReason] = useState('')
  const [author, setAuthor] = useState('')
  const [addLogPage, setAddLogPage] = useState(true)
  const [exportLog, setExportLog] = useState(true)
  const [running, setRunning] = useState<'apply' | 'mark' | null>(null)
  const [result, setResult] = useState<{ mode: 'apply' | 'mark'; res: ToolResult } | null>(null)
  const [runError, setRunError] = useState<string | null>(null)

  const set = sets?.find((s) => s.id === codeSetId) ?? sets?.[0] ?? null
  const codes = useMemo(() => set?.codes ?? [], [set])
  const pageInfo = info?.pages[page - 1] ?? null
  const selected = hits.filter((h) => h.selected)

  /* ---- loading */
  const loadInfo = useCallback(async (f: FileOut, pw: string) => {
    const i = await getPdfInfo(f.file_id, pw || undefined)
    if (i.encrypted && i.page_count === 0) {
      setNeedsPassword(true)
      if (pw) throw new Error('That password is not correct.')
      return
    }
    setNeedsPassword(false)
    setPassword(pw)
    setInfo(i)
    setPage(1)
    try {
      setPending(await redactPending(f.file_id, pw || undefined))
    } catch {
      setPending([])
    }
  }, [])

  const onFiles = async (files: File[]) => {
    const f = files[0]
    if (!f) return
    reset()
    setLoading(true)
    try {
      const [up] = await uploadFiles([f])
      setFile(up)
      await loadInfo(up, '')
    } catch (e) {
      setLoadError(message(e))
    } finally {
      setLoading(false)
    }
  }

  const unlock = async (e: FormEvent) => {
    e.preventDefault()
    if (!file) return
    setLoading(true)
    setLoadError(null)
    try {
      await loadInfo(file, pwDraft)
    } catch (err) {
      setLoadError(message(err))
    } finally {
      setLoading(false)
    }
  }

  function reset() {
    setFile(null)
    setInfo(null)
    setPassword('')
    setPwDraft('')
    setNeedsPassword(false)
    setLoadError(null)
    setPending([])
    setHits([])
    setResult(null)
    setRunError(null)
    setSearchError(null)
    setActiveHit(null)
    setDrawMode(false)
  }

  /* ---- search */
  const runSearch = async (e: FormEvent) => {
    e.preventDefault()
    if (!file) return
    const anyPii = PII.some((p) => pii[p.key])
    if (!terms.trim() && !regex.trim() && !anyPii) return setSearchError('Enter words, a regular expression or pick a PII pattern.')
    setSearching(true)
    setSearchError(null)
    try {
      const r = await redactSearch({
        file_id: file.file_id,
        password: password || undefined,
        terms: terms.trim() || undefined,
        regex: regex.trim() || undefined,
        ...Object.fromEntries(PII.map((p) => [p.key, !!pii[p.key]])),
        case_sensitive: caseSensitive,
        whole_words: wholeWords,
        pages: pages.trim() || 'all',
      })
      let added = 0
      setHits((cur) => {
        const known = new Set(cur.map((h) => h.id))
        const fresh = r.occurrences
          .filter((o) => !known.has(o.id))
          .map((o): Hit => ({ id: o.id, page: o.page, rect: o.rect, kind: o.kind, label: o.text || o.match, context: o.context, codes: [...defaultCodes], selected: true }))
        added = fresh.length
        return [...cur, ...fresh].sort((a, b) => a.page - b.page || a.rect[1] - b.rect[1] || a.rect[0] - b.rect[0])
      })
      setResult(null)
      if (!r.count) toast.info('No matches found')
      else {
        toast.success(`${r.count} match${r.count === 1 ? '' : 'es'} found`, added < r.count ? `${r.count - added} already in the list` : undefined)
        const first = r.occurrences[0]
        if (first) setPage(first.page)
      }
    } catch (err) {
      setSearchError(message(err))
    } finally {
      setSearching(false)
    }
  }

  /* ---- drawing areas */
  const pointFrac = (e: ReactPointerEvent) => {
    const box = overlay.current!.getBoundingClientRect()
    return { x: Math.min(1, Math.max(0, (e.clientX - box.left) / box.width)), y: Math.min(1, Math.max(0, (e.clientY - box.top) / box.height)) }
  }
  const onDown = (e: ReactPointerEvent) => {
    if (!drawMode || e.button !== 0) return
    e.preventDefault()
    ;(e.target as Element).setPointerCapture?.(e.pointerId)
    const p = pointFrac(e)
    setDraft({ x0: p.x, y0: p.y, x1: p.x, y1: p.y })
  }
  const onMove = (e: ReactPointerEvent) => {
    if (!draft) return
    const p = pointFrac(e)
    setDraft((d) => (d ? { ...d, x1: p.x, y1: p.y } : d))
  }
  const onUp = () => {
    if (!draft || !pageInfo) return setDraft(null)
    const d = draft
    setDraft(null)
    const [ax, ay] = fromDisplay(pageInfo, d.x0 * pageInfo.width, d.y0 * pageInfo.height)
    const [bx, by] = fromDisplay(pageInfo, d.x1 * pageInfo.width, d.y1 * pageInfo.height)
    const rect: Rect = [round2(Math.min(ax, bx)), round2(Math.min(ay, by)), round2(Math.max(ax, bx)), round2(Math.max(ay, by))]
    if (rect[2] - rect[0] < 3 || rect[3] - rect[1] < 3) return
    const id = `area:${page}:${rect.join(':')}`
    const hit: Hit = { id, page, rect, kind: 'region', label: 'Drawn area', context: '', codes: [...defaultCodes], selected: true }
    setHits((cur) => [...cur, hit].sort((a, b) => a.page - b.page || a.rect[1] - b.rect[1]))
    setActiveHit(id)
  }
  const addWholePage = () => {
    if (!pageInfo) return
    const [W, H] = unrotatedSize(pageInfo)
    const id = `page:${page}`
    if (hits.some((h) => h.id === id)) return toast.info('This page is already marked')
    const hit: Hit = { id, page, rect: [0, 0, round2(W), round2(H)], kind: 'page', label: `Whole page ${page}`, context: '', codes: [...defaultCodes], selected: true, wholePage: true }
    setHits((cur) => [...cur, hit].sort((a, b) => a.page - b.page || a.rect[1] - b.rect[1]))
  }

  /* ---- hit editing */
  const patchHit = (id: string, patch: Partial<Hit>) => setHits((cur) => cur.map((h) => (h.id === id ? { ...h, ...patch } : h)))
  const setAllSelected = (v: boolean) => setHits((cur) => cur.map((h) => ({ ...h, selected: v })))
  const codesToSelected = () => {
    setHits((cur) => cur.map((h) => (h.selected ? { ...h, codes: [...defaultCodes] } : h)))
    toast.success(`Codes set on ${selected.length} hit${selected.length === 1 ? '' : 's'}`)
  }
  const removeUnselected = () => setHits((cur) => cur.filter((h) => h.selected))
  const focusHit = (h: Hit) => {
    setActiveHit(h.id)
    setPage(h.page)
  }

  /* ---- apply */
  const body = (): RedactBody | null => {
    if (!file) return null
    const builtin = set?.builtin
    return {
      file_id: file.file_id,
      password: password || undefined,
      items: selected.map((h) => (h.wholePage ? { page: h.page, whole_page: true, codes: h.codes } : { page: h.page, rects: [h.rect], codes: h.codes })),
      code_set: set && builtin ? set.id : undefined,
      custom_code_set_id: set && !builtin ? set.id : undefined,
      reason: reason.trim() || undefined,
      author: author.trim() || undefined,
      appearance: { ...ap, custom_text: ap.overlay_text === 'custom' ? ap.custom_text : undefined },
      add_log_page: addLogPage,
      export_log: exportLog,
    }
  }
  const run = async (mode: 'apply' | 'mark') => {
    const b = body()
    if (!b) return
    if (!b.items.length && !(mode === 'apply' && pending.length)) return setRunError('Select at least one hit or area to redact.')
    if (ap.overlay_text === 'custom' && !ap.custom_text?.trim()) return setRunError('Enter the custom overlay text, or choose another overlay.')
    setRunning(mode)
    setRunError(null)
    setResult(null)
    try {
      const res =
        mode === 'mark'
          ? await redactMarks(b)
          : b.items.length
            ? await redactCoded(b)
            : await redactApply({ file_id: b.file_id, password: b.password, code_set: b.code_set, custom_code_set_id: b.custom_code_set_id, add_log_page: b.add_log_page, export_log: b.export_log })
      setResult({ mode, res })
      toast.success(mode === 'apply' ? 'Redactions applied' : 'Marked for redaction')
    } catch (e) {
      setRunError(message(e))
    } finally {
      setRunning(null)
    }
  }

  const imgSrc = file ? renderUrl(file.file_id, page, Math.min(3, 1.5 * zoom), password || undefined) : ''
  const imgState = imgDone?.src === imgSrc ? (imgDone.ok ? 'ok' : 'error') : 'loading'

  const pageHits = hits.filter((h) => h.page === page)
  const pagePending = pending.filter((m) => m.page === page)
  const hitsPerPage = useMemo(() => {
    const m = new Map<number, number>()
    for (const h of hits) if (h.selected) m.set(h.page, (m.get(h.page) ?? 0) + 1)
    return m
  }, [hits])

  /* ---------------------------------------------------------------- render */

  if (!file || !info) {
    return (
      <Card padding="lg">
        <CardHeader icon={<SquareDashedMousePointer size={18} />} title="Redact with codes" description="Upload a PDF, find what to remove, label each redaction with an exemption code, then apply. The redaction log lists every box with its codes and reason, never the removed text." />
        <div className="space-y-4">
          {!needsPassword && <UploadDropzone onFiles={(f) => void onFiles(f)} accept={{ 'application/pdf': ['.pdf'] }} multiple={false} title="Drop a PDF to redact" hint="or click to choose a file" label="Choose a PDF to redact" disabled={loading} />}
          {loading && (
            <div aria-live="polite">
              <p className="mb-1 text-xs text-muted">Opening document…</p>
              <ProgressBar value={null} label="Opening document" />
            </div>
          )}
          {needsPassword && file && (
            <form onSubmit={unlock} className="mx-auto max-w-sm space-y-3 rounded-xl border border-border p-4">
              <p className="text-sm">
                <strong>{file.name}</strong> is password protected.
              </p>
              <Field label="Document password">
                <input type="password" autoComplete="off" className={inputCls} value={pwDraft} onChange={(e) => setPwDraft(e.target.value)} autoFocus />
              </Field>
              <div className="flex justify-end gap-2">
                <Button variant="ghost" onClick={reset}>
                  Cancel
                </Button>
                <Button type="submit" loading={loading} disabled={!pwDraft}>
                  Open
                </Button>
              </div>
            </form>
          )}
          {loadError && <Notice tone="error">{loadError}</Notice>}
        </div>
      </Card>
    )
  }

  return (
    <div className="space-y-6">
      <Card padding="sm" className="flex flex-wrap items-center gap-3">
        <FileText size={18} className="ml-1 shrink-0 text-muted" aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <div className="truncate text-sm font-medium">{file.name}</div>
          <div className="text-xs text-muted">
            {info.page_count} page{info.page_count === 1 ? '' : 's'} · {selected.length} of {hits.length} redaction{hits.length === 1 ? '' : 's'} selected
            {!info.has_text && ' · No text layer: draw areas or run OCR first'}
          </div>
        </div>
        <Button size="sm" variant="ghost" leftIcon={<RotateCcw />} onClick={reset}>
          Another PDF
        </Button>
      </Card>

      {pending.length > 0 && (
        <Notice tone="info">
          This PDF already has {pending.length} pending redaction mark{pending.length === 1 ? '' : 's'} (shown dashed in red). Applying will apply them too and list them first in the log.
        </Notice>
      )}

      <div className="grid gap-6 xl:grid-cols-[22rem_1fr]">
        {/* -------- left: search + hits */}
        <div className="min-w-0 space-y-6">
          <Card padding="md" as="section" aria-labelledby="find-head">
            <h2 id="find-head" className="mb-3 flex items-center gap-2 text-sm font-semibold">
              <ScanSearch size={16} aria-hidden="true" /> Find text to redact
            </h2>
            <form onSubmit={runSearch} className="space-y-3">
              <Field label="Words or phrases" help="One per line.">
                <textarea className={clsx(inputCls, 'min-h-20')} value={terms} onChange={(e) => setTerms(e.target.value)} placeholder={'Jane Doe\nProject Falcon'} />
              </Field>
              <Field label="Regular expression (optional)" help="Python syntax, e.g. \bCASE-\d{6}\b">
                <input className={clsx(inputCls, 'font-mono text-xs')} value={regex} onChange={(e) => setRegex(e.target.value)} spellCheck={false} />
              </Field>
              <fieldset>
                <legend className="mb-1.5 flex w-full items-center text-sm font-medium">
                  <span className="mr-auto">Personal data</span>
                  <button type="button" className="text-xs font-normal text-brand-600 hover:underline dark:text-brand-300" onClick={() => setPii(Object.fromEntries(PII.map((p) => [p.key, !PII.every((x) => pii[x.key])])))}>
                    {PII.every((x) => pii[x.key]) ? 'None' : 'All'}
                  </button>
                </legend>
                <div className="space-y-1.5">
                  {PII.map((p) => (
                    <Check key={p.key} checked={!!pii[p.key]} onChange={(v) => setPii((cur) => ({ ...cur, [p.key]: v }))} label={p.label} />
                  ))}
                </div>
              </fieldset>
              <div className="grid grid-cols-2 gap-2">
                <Check checked={caseSensitive} onChange={setCaseSensitive} label="Match case" />
                <Check checked={wholeWords} onChange={setWholeWords} label="Whole words" />
              </div>
              <Field label="Pages">
                <input className={inputCls} value={pages} onChange={(e) => setPages(e.target.value)} placeholder="all, or 1-3,5" />
              </Field>
              {searchError && <Notice tone="error">{searchError}</Notice>}
              <Button type="submit" block loading={searching} leftIcon={<ScanSearch />}>
                Find
              </Button>
            </form>
          </Card>

          <Card padding="md" as="section" aria-labelledby="codes-head">
            <h2 id="codes-head" className="mb-3 text-sm font-semibold">
              Redaction codes
            </h2>
            <div className="space-y-3">
              <Field label="Code set">
                <select className={inputCls} value={set?.id ?? ''} onChange={(e) => onCodeSetChange(e.target.value)} disabled={!sets}>
                  {(sets ?? []).map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.name}
                      {s.builtin ? '' : ' (yours)'}
                    </option>
                  ))}
                </select>
              </Field>
              <div>
                <span className="mb-1 block text-sm font-medium">Codes for new hits</span>
                <CodePicker codes={codes} value={defaultCodes} onChange={setDefaultCodes} label="Default codes" size="sm" placeholder="Choose codes" />
              </div>
              <Button size="sm" variant="secondary" block disabled={!selected.length} onClick={codesToSelected}>
                Use these codes on the {selected.length} selected
              </Button>
            </div>
          </Card>

          <Card padding="md" as="section" aria-labelledby="hits-head">
            <div className="mb-2 flex flex-wrap items-center gap-2">
              <h2 id="hits-head" className="mr-auto text-sm font-semibold">
                Redactions <span className="font-normal text-muted">({hits.length})</span>
              </h2>
              {hits.length > 0 && (
                <>
                  <button type="button" className="text-xs text-brand-600 hover:underline dark:text-brand-300" onClick={() => setAllSelected(selected.length !== hits.length)}>
                    {selected.length === hits.length ? 'Select none' : 'Select all'}
                  </button>
                  {selected.length < hits.length && (
                    <button type="button" className="text-xs text-muted hover:text-fg hover:underline" onClick={removeUnselected}>
                      Remove unselected
                    </button>
                  )}
                </>
              )}
            </div>
            {hits.length ? (
              <ul className="-mx-1 max-h-[32rem] space-y-1 overflow-y-auto px-1" aria-label="Redactions">
                {hits.map((h, i) => (
                  <li key={h.id} className={clsx('rounded-lg border p-2 transition', h.id === activeHit ? 'border-[var(--accent)] bg-[color-mix(in_oklab,var(--accent)_6%,var(--color-surface))]' : 'border-border')}>
                    <div className="flex items-start gap-2">
                      <input type="checkbox" className={clsx(checkboxCls, 'mt-1')} checked={h.selected} onChange={(e) => patchHit(h.id, { selected: e.target.checked })} aria-label={`Redact ${h.label} on page ${h.page}`} />
                      <button type="button" className="min-w-0 flex-1 rounded text-left focus-visible:outline-2 focus-visible:outline-brand-500" onClick={() => focusHit(h)}>
                        <span className="flex items-center gap-1.5">
                          <span className="truncate text-sm font-medium">{h.label}</span>
                          <Badge className="shrink-0">p.{h.page}</Badge>
                        </span>
                        {h.context && <span className="mt-0.5 line-clamp-2 block text-xs text-muted">{h.context}</span>}
                        <span className="mt-0.5 block text-[11px] text-muted capitalize">{h.kind === 'pii' ? 'Personal data' : h.kind}</span>
                      </button>
                    </div>
                    <div className="mt-1.5 flex items-center justify-between gap-2 pl-6">
                      <CodePicker codes={codes} value={h.codes} onChange={(v) => patchHit(h.id, { codes: v })} label={`Codes for redaction ${i + 1}`} />
                      {(h.kind === 'region' || h.kind === 'page') && (
                        <button type="button" className="text-xs text-muted hover:text-red-600" onClick={() => setHits((cur) => cur.filter((x) => x.id !== h.id))}>
                          Remove
                        </button>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="rounded-lg border border-dashed border-border px-3 py-6 text-center text-sm text-muted">Run a search, or draw areas on the page preview.</p>
            )}
          </Card>
        </div>

        {/* -------- right: preview + output */}
        <div className="min-w-0 space-y-6">
          <Card padding="none" as="section" aria-label="Page preview" className="overflow-hidden">
            <div className="flex flex-wrap items-center gap-2 border-b border-border px-3 py-2">
              <div className="flex items-center gap-1">
                <Button size="xs" variant="ghost" onClick={() => setPage((p) => Math.max(1, p - 1))} disabled={page <= 1} aria-label="Previous page">
                  <ChevronLeft className="rtl:rotate-180" />
                </Button>
                <label className="flex items-center gap-1 text-xs text-muted">
                  <span className="sr-only">Page</span>
                  <input
                    type="number"
                    min={1}
                    max={info.page_count}
                    value={page}
                    onChange={(e) => {
                      const n = Number(e.target.value)
                      if (Number.isFinite(n)) setPage(Math.min(info.page_count, Math.max(1, Math.round(n))))
                    }}
                    className="h-7 w-14 rounded-md border border-border-strong bg-surface px-1.5 text-center text-xs text-fg"
                  />
                  / {info.page_count}
                </label>
                <Button size="xs" variant="ghost" onClick={() => setPage((p) => Math.min(info.page_count, p + 1))} disabled={page >= info.page_count} aria-label="Next page">
                  <ChevronRight className="rtl:rotate-180" />
                </Button>
              </div>
              <div className="flex items-center gap-1">
                <Button size="xs" variant="ghost" onClick={() => setZoom((z) => ZOOMS[Math.max(0, ZOOMS.indexOf(z) - 1)])} disabled={zoom <= ZOOMS[0]} aria-label="Zoom out">
                  <ZoomOut />
                </Button>
                <span className="w-10 text-center text-xs text-muted tabular-nums">{Math.round(zoom * 100)}%</span>
                <Button size="xs" variant="ghost" onClick={() => setZoom((z) => ZOOMS[Math.min(ZOOMS.length - 1, ZOOMS.indexOf(z) + 1)])} disabled={zoom >= ZOOMS[ZOOMS.length - 1]} aria-label="Zoom in">
                  <ZoomIn />
                </Button>
              </div>
              <div className="ml-auto flex items-center gap-1">
                <Button size="xs" variant={drawMode ? 'primary' : 'secondary'} leftIcon={<SquareDashed />} aria-pressed={drawMode} onClick={() => setDrawMode((d) => !d)}>
                  {drawMode ? 'Drawing: drag on page' : 'Draw area'}
                </Button>
                <Button size="xs" variant="secondary" onClick={addWholePage}>
                  Whole page
                </Button>
              </div>
            </div>
            {hitsPerPage.size > 0 && (
              <div className="flex gap-1 overflow-x-auto border-b border-border px-3 py-1.5" aria-label="Pages with redactions">
                {[...hitsPerPage.entries()]
                  .sort((a, b) => a[0] - b[0])
                  .map(([p, n]) => (
                    <button key={p} type="button" onClick={() => setPage(p)} className={clsx('shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium ring-1 ring-inset', p === page ? 'bg-fg text-surface ring-fg' : 'bg-surface-2 text-muted ring-border hover:text-fg')}>
                      p.{p} · {n}
                    </button>
                  ))}
              </div>
            )}
            <div className="max-h-[80vh] overflow-auto bg-surface-2 p-4">
              {pageInfo && (
                <div className="@container relative mx-auto bg-white shadow-card" style={{ width: `${zoom * 100}%`, maxWidth: zoom <= 1 ? `${Math.round(pageInfo.width * 1.6 * zoom)}px` : undefined, aspectRatio: `${pageInfo.width} / ${pageInfo.height}` }}>
                  {imgState === 'loading' && <Skeleton className="absolute inset-0 rounded-none" />}
                  {imgState === 'error' && <p className="absolute inset-0 grid place-items-center text-sm text-muted">Could not render this page.</p>}
                  <img
                    key={imgSrc}
                    src={imgSrc}
                    alt={`Page ${page}`}
                    className={clsx('absolute inset-0 size-full select-none', imgState !== 'ok' && 'opacity-0')}
                    draggable={false}
                    onLoad={() => setImgDone({ src: imgSrc, ok: true })}
                    onError={() => setImgDone({ src: imgSrc, ok: false })}
                  />
                  <div
                    ref={overlay}
                    className={clsx('absolute inset-0', drawMode && 'cursor-crosshair touch-none')}
                    onPointerDown={onDown}
                    onPointerMove={onMove}
                    onPointerUp={onUp}
                    onPointerCancel={() => setDraft(null)}
                  >
                    {pagePending.map((m, i) => (
                      <span key={`pending-${i}`} className="pointer-events-none absolute border-2 border-dashed border-red-500 bg-red-500/10" style={boxStyle(pageInfo, m.rect)} title={`Existing mark: ${m.codes.join(', ') || m.overlay_text || 'no code'}`} />
                    ))}
                    {pageHits.map((h) => (
                      <button
                        key={h.id}
                        type="button"
                        tabIndex={drawMode ? -1 : 0}
                        onClick={(e) => {
                          if (drawMode) return
                          e.stopPropagation()
                          setActiveHit(h.id)
                          patchHit(h.id, { selected: !h.selected })
                        }}
                        aria-label={`${h.selected ? 'Unselect' : 'Select'} ${h.label}`}
                        aria-pressed={h.selected}
                        className={clsx(
                          'absolute flex items-center justify-center overflow-hidden transition focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand-500',
                          drawMode && 'pointer-events-none',
                          h.selected ? 'opacity-90' : 'border border-dashed border-sky-500 bg-sky-400/15',
                          h.id === activeHit && 'ring-2 ring-[var(--accent)] ring-offset-1',
                        )}
                        style={{ ...boxStyle(pageInfo, h.rect), ...(h.selected ? { background: ap.fill, color: ap.text_color } : {}) }}
                        title={`${h.label}${h.codes.length ? ` — ${h.codes.join(', ')}` : ''}`}
                      >
                        {h.selected && ap.overlay_text !== 'none' && (
                          <span className="truncate px-0.5 font-sans leading-none" style={{ fontSize: `clamp(6px, ${(ap.font_size / pageInfo.width) * 100}cqw, 14px)` }}>
                            {ap.overlay_text === 'custom' ? ap.custom_text : ap.use_code_descriptions ? h.codes.map((c) => codes.find((x) => x.code === c)?.description || c).join(', ') : h.codes.join(', ')}
                          </span>
                        )}
                      </button>
                    ))}
                    {draft && (
                      <span
                        className="pointer-events-none absolute border-2 border-[var(--accent)] bg-[color-mix(in_oklab,var(--accent)_20%,transparent)]"
                        style={{ left: `${Math.min(draft.x0, draft.x1) * 100}%`, top: `${Math.min(draft.y0, draft.y1) * 100}%`, width: `${Math.abs(draft.x1 - draft.x0) * 100}%`, height: `${Math.abs(draft.y1 - draft.y0) * 100}%` }}
                      />
                    )}
                  </div>
                </div>
              )}
            </div>
            <p className="border-t border-border px-3 py-2 text-xs text-muted">Solid boxes will be redacted; dashed blue boxes are found but not selected. Click a box to toggle it.</p>
          </Card>

          <Card padding="md" as="section" aria-labelledby="out-head">
            <h2 id="out-head" className="mb-3 text-sm font-semibold">
              Appearance and log
            </h2>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="Overlay text">
                <select className={inputCls} value={ap.overlay_text} onChange={(e) => setAp((a) => ({ ...a, overlay_text: e.target.value as Appearance['overlay_text'] }))}>
                  <option value="codes">Redaction codes</option>
                  <option value="custom">Custom text</option>
                  <option value="none">None (plain box)</option>
                </select>
              </Field>
              {ap.overlay_text === 'custom' ? (
                <Field label="Custom overlay text">
                  <input className={inputCls} value={ap.custom_text ?? ''} maxLength={200} onChange={(e) => setAp((a) => ({ ...a, custom_text: e.target.value }))} placeholder="WITHHELD" />
                </Field>
              ) : (
                <div className="sm:pt-7">
                  <Check checked={ap.use_code_descriptions} disabled={ap.overlay_text !== 'codes'} onChange={(v) => setAp((a) => ({ ...a, use_code_descriptions: v }))} label="Show descriptions instead of codes" />
                </div>
              )}
              <div className="flex gap-3">
                <Field label="Box colour">
                  <input type="color" className="h-9 w-14 cursor-pointer rounded-md border border-border-strong bg-surface p-0.5" value={ap.fill} onChange={(e) => setAp((a) => ({ ...a, fill: e.target.value }))} />
                </Field>
                <Field label="Text colour">
                  <input type="color" className="h-9 w-14 cursor-pointer rounded-md border border-border-strong bg-surface p-0.5" value={ap.text_color} onChange={(e) => setAp((a) => ({ ...a, text_color: e.target.value }))} />
                </Field>
                <Field label="Font size">
                  <input
                    type="number"
                    min={3}
                    max={72}
                    step={0.5}
                    className={clsx(inputCls, 'w-20')}
                    value={ap.font_size}
                    onChange={(e) => {
                      const n = Number(e.target.value)
                      if (Number.isFinite(n)) setAp((a) => ({ ...a, font_size: Math.min(72, Math.max(3, n)) }))
                    }}
                  />
                </Field>
              </div>
              <Field label="Reason (for the log)">
                <input className={inputCls} value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} placeholder="Third-party personal data" />
              </Field>
              <Field label="Reviewer name (optional)" help="Defaults to your account name.">
                <input className={inputCls} value={author} maxLength={200} onChange={(e) => setAuthor(e.target.value)} />
              </Field>
              <div className="space-y-2 sm:pt-6">
                <Check checked={addLogPage} onChange={setAddLogPage} label="Append a redaction log page" />
                <Check checked={exportLog} onChange={setExportLog} label="Also export the log as CSV" />
              </div>
            </div>
            {runError && <Notice tone="error" className="mt-4">{runError}</Notice>}
            <div className="mt-4 flex flex-wrap items-center justify-end gap-2 border-t border-border pt-4">
              <span className="mr-auto text-xs text-muted">Applying removes the text, images and graphics under each box permanently.</span>
              <Button variant="secondary" leftIcon={<Highlighter />} loading={running === 'mark'} disabled={!!running || !selected.length} onClick={() => void run('mark')}>
                Mark only
              </Button>
              <Button variant="danger" leftIcon={<Eraser />} loading={running === 'apply'} disabled={!!running || (!selected.length && !pending.length)} onClick={() => void run('apply')}>
                Apply {selected.length + pending.length || ''} redaction{selected.length + pending.length === 1 ? '' : 's'}
              </Button>
            </div>
          </Card>

          {result && <ResultView mode={result.mode} res={result.res} />}
        </div>
      </div>
    </div>
  )
}

function ResultView({ mode, res }: { mode: 'apply' | 'mark'; res: ToolResult }) {
  const data = res.data as { redactions?: number; marked?: number; by_code?: Record<string, number>; log?: LogEntry[]; marks?: LogEntry[]; log_pages?: number; pages_redacted?: number }
  const log = data.log ?? data.marks ?? []
  return (
    <Card padding="md" as="section" aria-labelledby="result-head" className="space-y-4">
      <div>
        <h2 id="result-head" className="text-sm font-semibold">
          {mode === 'apply' ? `${data.redactions ?? log.length} redaction${(data.redactions ?? log.length) === 1 ? '' : 's'} applied` : `${data.marked ?? log.length} mark${(data.marked ?? log.length) === 1 ? '' : 's'} added`}
        </h2>
        <p className="text-xs text-muted">
          {mode === 'apply'
            ? `${data.pages_redacted ?? 0} page${data.pages_redacted === 1 ? '' : 's'} changed${data.log_pages ? `, ${data.log_pages} log page${data.log_pages === 1 ? '' : 's'} appended` : ''}.`
            : 'Nothing has been removed yet. Review the marks in any PDF editor, then apply them here or with Apply Redaction Marks.'}
        </p>
      </div>
      <Warnings items={res.warnings} />
      <Downloads files={res.outputs} />
      {data.by_code && Object.keys(data.by_code).length > 0 && (
        <div className="flex flex-wrap gap-1.5" aria-label="Redactions by code">
          {Object.entries(data.by_code).map(([c, n]) => (
            <Badge key={c} tone="neutral" size="md">
              <span className="font-mono">{c}</span> · {n}
            </Badge>
          ))}
        </div>
      )}
      {log.length > 0 && (
        <div className="overflow-x-auto rounded-xl border border-border">
          <table className="w-full min-w-[36rem] text-left text-sm">
            <caption className="sr-only">Redaction log</caption>
            <thead className="bg-surface-2 text-xs text-muted">
              <tr>
                <th scope="col" className="px-3 py-2 font-medium">#</th>
                <th scope="col" className="px-3 py-2 font-medium">Page</th>
                <th scope="col" className="px-3 py-2 font-medium">Codes</th>
                <th scope="col" className="px-3 py-2 font-medium">Description</th>
                <th scope="col" className="px-3 py-2 font-medium">Reason</th>
                <th scope="col" className="px-3 py-2 font-medium">Type</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {log.map((e) => (
                <tr key={e.n}>
                  <td className="px-3 py-1.5 text-muted tabular-nums">{e.n}</td>
                  <td className="px-3 py-1.5 tabular-nums">{e.page}</td>
                  <td className="px-3 py-1.5 font-mono text-xs">{e.codes || '—'}</td>
                  <td className="px-3 py-1.5 text-xs text-muted">{e.descriptions || '—'}</td>
                  <td className="px-3 py-1.5 text-xs">{e.reason || '—'}</td>
                  <td className="px-3 py-1.5 text-xs text-muted capitalize">{e.kind}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}
