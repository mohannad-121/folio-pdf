import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react'
import { useSearchParams } from 'react-router-dom'
import { ArrowRight, ChevronLeft, ChevronRight, Eraser, KeyRound, RotateCcw, ScanText, SquareDashed, TriangleAlert, Undo2, X } from 'lucide-react'
import clsx from 'clsx'
import { TOOLS_BY_ID } from '../../../lib/tools'
import { ApiError, getFile, getJson, sendJson, uploadFiles, type FileOut, type ToolResult } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import UploadDropzone from '../../../components/UploadDropzone'
import { Badge, Button, ProgressBar, Skeleton, Switch, toast } from '../../../components/ui'
import ScanShell, { ErrorNote, Section } from './ScanShell'
import { useScanRun } from './run'

const TOOL_ID = 'fix-ocr-text'

interface OcrWord {
  index: number
  text: string
  bbox: [number, number, number, number]
  bbox_px: [number, number, number, number]
  invisible: boolean
  confidence: number
  suspicious: boolean
  reasons: string[]
}

interface PageWords {
  page: number
  page_count: number
  words: OcrWord[]
  has_text_layer: boolean
  scanned: boolean
  dictionary: boolean
  /** Size of the page as displayed (after /Rotate), in points. */
  page_size: [number, number]
  score: number
  status: 'pass' | 'warn' | 'fail'
  suspicious: number
  image: string
  image_size: [number, number]
}

interface QualityRow {
  page: number
  status: 'pass' | 'warn' | 'fail'
  score: number
  words: number
  suspicious: number
  note: string
}

/** A staged change: new text, or null to delete the word. */
interface Change {
  page: number
  index: number
  old: string
  next: string | null
}

const key = (page: number, index: number) => `${page}:${index}`

/** Tesseract language codes offered for re-recognition (any installed code can be typed). */
const OCR_LANGS = ['eng', 'deu', 'fra', 'spa', 'ita', 'por', 'nld', 'rus', 'ara', 'chi_sim', 'jpn']

/** A region on the page image, as fractions (0-1) of its width and height. */
interface Region {
  x0: number
  y0: number
  x1: number
  y1: number
}

const normRegion = (r: Region): Region => ({
  x0: Math.min(r.x0, r.x1),
  y0: Math.min(r.y0, r.y1),
  x1: Math.max(r.x0, r.x1),
  y1: Math.max(r.y0, r.y1),
})

/** Query string for the GET endpoints (the password only when one was given). */
const qs = (params: Record<string, string | number | undefined>) =>
  Object.entries(params)
    .filter(([, v]) => v !== undefined && v !== '')
    .map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`)
    .join('&')

const STATUS_TONE = { pass: 'success', warn: 'warning', fail: 'danger' } as const
const STATUS_CHIP = {
  pass: 'bg-emerald-500/80 hover:bg-emerald-500',
  warn: 'bg-amber-500/80 hover:bg-amber-500',
  fail: 'bg-red-500/80 hover:bg-red-500',
} as const

export default function OcrFixPage() {
  const tool = TOOLS_BY_ID[TOOL_ID]
  const state = useScanRun(tool)
  const [params, setParams] = useSearchParams()
  const [file, setFile] = useState<FileOut | null>(null)
  const [uploading, setUploading] = useState<number | null>(null)
  const [page, setPage] = useState(1)
  const [loaded, setLoaded] = useState<{ key: string; data: PageWords | null; error: string | null; locked: boolean } | null>(null)
  const [quality, setQuality] = useState<QualityRow[]>([])
  const [selected, setSelected] = useState<number | null>(null)
  const [draft, setDraft] = useState('')
  const [changes, setChanges] = useState<Record<string, Change>>({})
  const [showAll, setShowAll] = useState(false)
  const [rerunning, setRerunning] = useState(false)
  const [password, setPassword] = useState('')
  const [pwDraft, setPwDraft] = useState('')
  const [regionMode, setRegionMode] = useState(false)
  const [region, setRegion] = useState<Region | null>(null)
  const [lang, setLang] = useState('eng')
  const dragging = useRef(false)
  const inputRef = useRef<HTMLInputElement>(null)
  const imageRef = useRef<HTMLDivElement>(null)

  // Hand-over from another tool: ?file=<id>
  useEffect(() => {
    const id = params.get('file')
    if (!id) return
    getFile(id)
      .then((f) => setFile(f))
      .catch(() => toast.error('Could not open the handed-over file'))
    params.delete('file')
    setParams(params, { replace: true })
  }, [params, setParams])

  // Words + page image for the current page; `loaded.key` tells which page the data belongs to.
  const viewKey = file ? `${file.file_id}:${page}:${password}` : ''
  useEffect(() => {
    if (!file) return
    let cancelled = false
    const k = `${file.file_id}:${page}:${password}`
    getJson<PageWords>(`/api/scan/ocr-words/${file.file_id}/${page}?${qs({ dpi: 120, password })}`)
      .then((d) => !cancelled && setLoaded({ key: k, data: d, error: null, locked: false }))
      .catch((e: unknown) => {
        if (cancelled) return
        const locked = e instanceof ApiError && e.status === 401
        if (!locked) handleGatingError(e)
        setLoaded({ key: k, data: null, error: e instanceof Error ? e.message : String(e), locked })
      })
    return () => {
      cancelled = true
    }
  }, [file, page, password])
  const current = loaded?.key === viewKey ? loaded : null
  const locked = !!current?.locked
  const loading = !!file && !current
  const data = current?.data ?? null
  const loadErr = locked ? null : (current?.error ?? null)

  const goTo = (p: number) => {
    setSelected(null)
    setRegion(null)
    setPage(p)
  }

  useEffect(() => {
    if (!file) return
    getJson<{ pages: QualityRow[] }>(`/api/scan/ocr-quality/${file.file_id}?${qs({ password })}`)
      .then((q) => setQuality(q.pages))
      .catch(() => setQuality([]))
  }, [file, password])

  const onFiles = async (picked: File[]) => {
    setUploading(0)
    try {
      const [out] = await uploadFiles(picked.slice(0, 1), (frac) => setUploading(frac))
      setFile(out)
      setPage(1)
      setChanges({})
      setPassword('')
      setPwDraft('')
      setRegion(null)
    } catch (e) {
      if (!handleGatingError(e)) toast.error('Upload failed', e instanceof Error ? e.message : String(e))
    } finally {
      setUploading(null)
    }
  }

  const words = useMemo(() => data?.words ?? [], [data])
  const word = selected !== null ? words[selected] : null
  const suspicious = useMemo(() => words.filter((w) => w.suspicious && w.invisible), [words])
  const pageCount = data?.page_count ?? file?.page_count ?? 1
  const pending = Object.values(changes)

  const select = (i: number | null) => {
    setSelected(i)
    if (i === null) return
    const w = words[i]
    const staged = changes[key(page, i)]
    setDraft(staged ? (staged.next ?? '') : w.text)
    window.setTimeout(() => inputRef.current?.select(), 0)
  }

  const nextSuspicious = (from: number | null) => {
    const after = suspicious.find((w) => from === null || w.index > from) ?? suspicious[0]
    if (after) select(after.index)
  }

  const stage = (next: string | null) => {
    if (!word) return
    const k = key(page, word.index)
    setChanges((cur) => {
      const copy = { ...cur }
      if (next !== null && next.trim() === word.text) delete copy[k]
      else copy[k] = { page, index: word.index, old: word.text, next: next === null ? null : next.trim() || null }
      return copy
    })
  }

  const revert = (k: string) =>
    setChanges((cur) => {
      const copy = { ...cur }
      delete copy[k]
      return copy
    })

  const onKey = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') {
      e.preventDefault()
      stage(draft)
      nextSuspicious(word?.index ?? null)
    } else if (e.key === 'Escape') {
      select(null)
    }
  }

  const apply = () => {
    if (!file || !pending.length) return
    void state.run('/api/scan/ocr-words', {
      file_id: file.file_id,
      password: password || undefined,
      edits: pending.filter((c) => c.next !== null).map((c) => ({ page: c.page, index: c.index, new_text: c.next })),
      delete: pending.filter((c) => c.next === null).map((c) => ({ page: c.page, index: c.index })),
    })
  }

  const rerun = async () => {
    if (!file) return
    setRerunning(true)
    const r = region && data ? normRegion(region) : null
    const [pw, ph] = data?.page_size ?? [0, 0]
    try {
      const res = await sendJson<ToolResult>('POST', '/api/scan/ocr-words/re-run', {
        file_id: file.file_id,
        page,
        password: password || undefined,
        lang: lang.trim() || 'eng',
        // The region is drawn on the displayed page, so it is sent in displayed-page points.
        ...(r ? { rect: [r.x0 * pw, r.y0 * ph, r.x1 * pw, r.y1 * ph], visible_rect: true } : {}),
      })
      const out = res.outputs[0]
      if (out) {
        // Continue editing the re-recognised document; staged changes referred to the old word list.
        // The output is saved unencrypted, so the password is no longer needed.
        setChanges((cur) => Object.fromEntries(Object.entries(cur).filter(([, c]) => c.page !== page)))
        setSelected(null)
        setRegion(null)
        setRegionMode(false)
        setPassword('')
        setFile(out)
        toast.success(r ? `Region on page ${page} recognised again` : `Page ${page} recognised again`)
      }
    } catch (e) {
      if (!handleGatingError(e)) toast.error('Re-recognition failed', e instanceof Error ? e.message : String(e))
    } finally {
      setRerunning(false)
    }
  }

  const pointFrac = (e: PointerEvent<HTMLDivElement>) => {
    const box = imageRef.current?.getBoundingClientRect()
    if (!box || !box.width || !box.height) return { x: 0, y: 0 }
    const clamp = (v: number) => Math.min(1, Math.max(0, v))
    return { x: clamp((e.clientX - box.left) / box.width), y: clamp((e.clientY - box.top) / box.height) }
  }
  const onDown = (e: PointerEvent<HTMLDivElement>) => {
    if (!regionMode) return
    e.preventDefault()
    e.currentTarget.setPointerCapture(e.pointerId)
    dragging.current = true
    const p = pointFrac(e)
    setRegion({ x0: p.x, y0: p.y, x1: p.x, y1: p.y })
  }
  const onMove = (e: PointerEvent<HTMLDivElement>) => {
    if (!regionMode || !dragging.current) return
    const p = pointFrac(e)
    setRegion((cur) => (cur ? { ...cur, x1: p.x, y1: p.y } : cur))
  }
  const onUp = () => {
    if (!dragging.current) return
    dragging.current = false
    setRegion((cur) => {
      if (!cur) return cur
      const n = normRegion(cur)
      return n.x1 - n.x0 < 0.01 || n.y1 - n.y0 < 0.005 ? null : n
    })
  }

  if (!file) {
    return (
      <ScanShell toolId={TOOL_ID} state={state}>
        <Section title="Open a scanned PDF">
          <UploadDropzone onFiles={onFiles} accept={{ 'application/pdf': ['.pdf'] }} multiple={false} title="Drop an OCR'd PDF" hint="A scanned PDF with a searchable (OCR) text layer." label="Choose a PDF" />
          {uploading !== null && <ProgressBar value={uploading} size="sm" className="mt-3" />}
        </Section>
      </ScanShell>
    )
  }

  const [iw, ih] = data?.image_size ?? [1, 1]

  if (locked) {
    return (
      <ScanShell toolId={TOOL_ID} state={state}>
        <Section title="This PDF is password protected">
          <form
            className="flex flex-wrap items-end gap-3"
            onSubmit={(e) => {
              e.preventDefault()
              setPassword(pwDraft)
            }}
          >
            <label className="min-w-0 flex-1 text-sm">
              <span className="mb-1 block font-medium">Password for {file.name}</span>
              <input type="password" value={pwDraft} onChange={(e) => setPwDraft(e.target.value)} className="field" autoComplete="off" autoFocus />
            </label>
            <Button type="submit" variant="accent" leftIcon={<KeyRound />} disabled={!pwDraft}>
              Unlock
            </Button>
            <Button variant="ghost" onClick={() => setFile(null)}>
              Choose another file
            </Button>
          </form>
          {password && <p className="mt-3 text-sm text-red-600 dark:text-red-400">That password did not open the PDF.</p>}
        </Section>
      </ScanShell>
    )
  }

  return (
    <ScanShell toolId={TOOL_ID} state={state} wide>
      <div className="flex flex-wrap items-center gap-3 rounded-2xl border border-border bg-surface px-4 py-3 shadow-card">
        <span className="min-w-0 truncate text-sm font-semibold">{file.name}</span>
        <div className="flex items-center gap-1">
          <Button size="sm" variant="ghost" onClick={() => goTo(Math.max(1, page - 1))} disabled={page <= 1} aria-label="Previous page">
            <ChevronLeft />
          </Button>
          <span className="text-sm tabular-nums">
            Page {page} of {pageCount}
          </span>
          <Button size="sm" variant="ghost" onClick={() => goTo(Math.min(pageCount, page + 1))} disabled={page >= pageCount} aria-label="Next page">
            <ChevronRight />
          </Button>
        </div>
        {data && (
          <Badge tone={STATUS_TONE[data.status]}>
            Quality {data.score} · {data.suspicious} suspicious
          </Badge>
        )}
        <Switch size="sm" checked={showAll} onChange={setShowAll} label="Show all word boxes" />
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            variant={regionMode ? 'accent' : 'ghost'}
            onClick={() => {
              setRegionMode((m) => !m)
              setRegion(null)
            }}
            leftIcon={<SquareDashed />}
            aria-pressed={regionMode}
            title="Drag a box on the page to re-recognise only that region"
          >
            Select region
          </Button>
          <label className="flex items-center gap-1.5 text-xs text-muted">
            Language
            <input
              list="scan-ocr-langs"
              value={lang}
              onChange={(e) => setLang(e.target.value)}
              className="field h-8 w-24 font-mono text-xs"
              title="Tesseract language code, e.g. eng or eng+deu"
            />
            <datalist id="scan-ocr-langs">
              {OCR_LANGS.map((l) => (
                <option key={l} value={l} />
              ))}
            </datalist>
          </label>
          <Button
            size="sm"
            variant="secondary"
            onClick={() => void rerun()}
            loading={rerunning}
            leftIcon={<ScanText />}
            title={region ? 'Recognise the selected region again with Tesseract' : 'Recognise this page again with Tesseract'}
          >
            {region ? 'Re-run OCR on region' : 'Re-run OCR'}
          </Button>
          <Button size="sm" variant="accent" onClick={apply} disabled={!pending.length} rightIcon={<ArrowRight />}>
            Apply {pending.length || ''} change{pending.length === 1 ? '' : 's'}
          </Button>
        </div>
      </div>

      {quality.length > 1 && (
        <div className="flex flex-wrap items-center gap-1" aria-label="OCR quality by page">
          <span className="mr-2 text-xs text-muted">Quality by page</span>
          {quality.map((q) => (
            <button
              key={q.page}
              type="button"
              onClick={() => goTo(q.page)}
              title={`Page ${q.page}: score ${q.score}, ${q.suspicious} suspicious of ${q.words}${q.note ? ` (${q.note})` : ''}`}
              className={clsx('h-5 min-w-5 rounded px-1 text-[10px] font-semibold text-white tabular-nums transition', STATUS_CHIP[q.status], q.page === page && 'ring-2 ring-fg')}
            >
              {q.page}
            </button>
          ))}
        </div>
      )}

      {loadErr && <ErrorNote message={loadErr} />}

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_340px]">
        <div className="min-w-0 rounded-2xl border border-border bg-surface-2 p-3 shadow-card">
          {data && !loading ? (
            <div
              ref={imageRef}
              className={clsx('relative mx-auto w-full max-w-[900px] select-none', regionMode && 'cursor-crosshair touch-none')}
              style={{ aspectRatio: `${iw} / ${ih}` }}
              onPointerDown={onDown}
              onPointerMove={onMove}
              onPointerUp={onUp}
              onPointerCancel={onUp}
            >
              <img src={data.image} alt={`Page ${page}`} className="absolute inset-0 size-full rounded-md bg-white shadow" draggable={false} />
              {words.map((w) => {
                const c = changes[key(page, w.index)]
                const isSel = selected === w.index
                if (!showAll && !w.suspicious && !c && !isSel) return null
                const [x0, y0, x1, y1] = w.bbox_px
                return (
                  <button
                    key={w.index}
                    type="button"
                    onClick={() => select(w.index)}
                    title={`${w.text}${c ? ` → ${c.next ?? '(deleted)'}` : ''}${w.reasons.length ? ` · ${w.reasons.join(', ')}` : ''}`}
                    tabIndex={regionMode ? -1 : undefined}
                    className={clsx(
                      'absolute rounded-[2px] border transition',
                      regionMode && 'pointer-events-none',
                      isSel
                        ? 'z-10 border-[var(--accent)] bg-[color-mix(in_oklab,var(--accent)_22%,transparent)] ring-2 ring-[var(--accent)]'
                        : c
                          ? c.next === null
                            ? 'border-red-500 bg-red-500/25'
                            : 'border-emerald-500 bg-emerald-500/25'
                          : w.suspicious
                            ? 'border-amber-500 bg-amber-400/25 hover:bg-amber-400/40'
                            : 'border-sky-500/40 hover:bg-sky-500/15',
                    )}
                    style={{
                      left: `${(x0 / iw) * 100}%`,
                      top: `${(y0 / ih) * 100}%`,
                      width: `${((x1 - x0) / iw) * 100}%`,
                      height: `${((y1 - y0) / ih) * 100}%`,
                    }}
                    aria-label={`Word ${w.text}`}
                  />
                )
              })}
              {region && (
                <div
                  className="pointer-events-none absolute z-20 rounded-sm border-2 border-dashed border-[var(--accent)] bg-[color-mix(in_oklab,var(--accent)_14%,transparent)]"
                  style={{
                    left: `${Math.min(region.x0, region.x1) * 100}%`,
                    top: `${Math.min(region.y0, region.y1) * 100}%`,
                    width: `${Math.abs(region.x1 - region.x0) * 100}%`,
                    height: `${Math.abs(region.y1 - region.y0) * 100}%`,
                  }}
                  aria-hidden="true"
                />
              )}
            </div>
          ) : (
            <Skeleton className="mx-auto aspect-[3/4] w-full max-w-[900px] rounded-md" />
          )}
          {regionMode && (
            <p className="mt-3 flex flex-wrap items-center gap-2 text-sm text-muted">
              <SquareDashed size={16} />
              {region ? 'Region selected. Re-run OCR replaces only the hidden words inside it.' : 'Drag a box around the text to recognise again.'}
              {region && (
                <Button size="xs" variant="ghost" onClick={() => setRegion(null)} leftIcon={<X />}>
                  Clear region
                </Button>
              )}
            </p>
          )}
          {data && !data.has_text_layer && !loading && (
            <p className="mt-3 flex items-center gap-2 text-sm text-amber-700 dark:text-amber-300">
              <TriangleAlert size={16} /> This page has no hidden OCR text. Run OCR first (or Re-run OCR here when Tesseract is installed).
            </p>
          )}
        </div>

        <aside className="space-y-4 lg:sticky lg:top-20 lg:self-start">
          <Section title={word ? 'Edit word' : 'Select a word'}>
            {word ? (
              <div className="space-y-3">
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <span className="font-mono">{word.text}</span>
                  <Badge tone={word.confidence >= 0.85 ? 'success' : word.confidence >= 0.6 ? 'warning' : 'danger'}>{Math.round(word.confidence * 100)}%</Badge>
                </div>
                {word.reasons.length > 0 && <p className="text-xs text-muted">{word.reasons.join(' · ')}</p>}
                {word.invisible ? (
                  <>
                    <input
                      ref={inputRef}
                      value={draft}
                      onChange={(e) => setDraft(e.target.value)}
                      onKeyDown={onKey}
                      className="field font-mono"
                      aria-label="Corrected text"
                      autoFocus
                    />
                    <div className="flex flex-wrap gap-2">
                      <Button
                        size="sm"
                        variant="accent"
                        onClick={() => {
                          stage(draft)
                          nextSuspicious(word.index)
                        }}
                      >
                        Save &amp; next
                      </Button>
                      <Button size="sm" variant="secondary" onClick={() => stage(null)} leftIcon={<Eraser />}>
                        Delete word
                      </Button>
                      {changes[key(page, word.index)] && (
                        <Button size="sm" variant="ghost" onClick={() => revert(key(page, word.index))} leftIcon={<Undo2 />}>
                          Revert
                        </Button>
                      )}
                    </div>
                    <p className="text-xs text-muted">Enter saves and jumps to the next suspicious word. Only the hidden text changes; the scan image stays as it is.</p>
                  </>
                ) : (
                  <p className="text-sm text-muted">This is visible text, not OCR. Use Find &amp; Replace or Edit PDF to change it.</p>
                )}
              </div>
            ) : (
              <p className="text-sm text-muted">
                Click a highlighted word on the page. Amber boxes are words that look like recognition mistakes
                {data?.dictionary ? ' (dictionary and character checks)' : ' (character checks)'}.
              </p>
            )}
          </Section>

          <Section
            title={`Suspicious on this page (${suspicious.length})`}
            actions={
              suspicious.length > 0 && (
                <Button size="xs" variant="ghost" onClick={() => nextSuspicious(selected)}>
                  Next
                </Button>
              )
            }
          >
            {suspicious.length ? (
              <ul className="max-h-64 space-y-1 overflow-y-auto pr-1 text-sm">
                {suspicious.map((w) => {
                  const c = changes[key(page, w.index)]
                  return (
                    <li key={w.index}>
                      <button
                        type="button"
                        onClick={() => select(w.index)}
                        className={clsx('flex w-full items-center gap-2 rounded-lg px-2 py-1 text-left hover:bg-surface-2', selected === w.index && 'bg-surface-2')}
                      >
                        <span className={clsx('font-mono', c && 'text-muted line-through')}>{w.text}</span>
                        {c && <span className="font-mono text-emerald-600 dark:text-emerald-400">{c.next ?? '∅'}</span>}
                        <span className="ml-auto truncate text-xs text-muted">{w.reasons[0]}</span>
                      </button>
                    </li>
                  )
                })}
              </ul>
            ) : (
              <p className="text-sm text-muted">{loading ? 'Loading…' : 'Nothing suspicious here.'}</p>
            )}
          </Section>

          {pending.length > 0 && (
            <Section
              title={`Changes (${pending.length})`}
              actions={
                <Button size="xs" variant="ghost" onClick={() => setChanges({})} leftIcon={<RotateCcw />}>
                  Clear
                </Button>
              }
            >
              <ul className="max-h-56 space-y-1 overflow-y-auto pr-1 text-sm">
                {pending
                  .slice()
                  .sort((a, b) => a.page - b.page || a.index - b.index)
                  .map((c) => (
                    <li key={key(c.page, c.index)} className="flex items-center gap-2">
                      <button type="button" className="text-xs text-muted hover:underline" onClick={() => goTo(c.page)}>
                        p{c.page}
                      </button>
                      <span className="font-mono text-muted line-through">{c.old}</span>
                      <span className="font-mono">{c.next ?? '(deleted)'}</span>
                      <button type="button" className="ml-auto rounded p-0.5 text-muted hover:text-fg" onClick={() => revert(key(c.page, c.index))} aria-label="Revert change">
                        <Undo2 size={14} />
                      </button>
                    </li>
                  ))}
              </ul>
            </Section>
          )}
        </aside>
      </div>
    </ScanShell>
  )
}
