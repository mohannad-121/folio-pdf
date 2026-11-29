/**
 * Page layer for the comment tools (mode "comment"): callout, cloud (rectangle or polygon),
 * insert text (caret), replace text, file attachment and sound comments. Each finished shape opens
 * a small composer for its text, then goes to POST /api/comments/add (a new version of the PDF,
 * see docSwap.ts). While the request runs the shape stays on the page as a ghost.
 */
import clsx from 'clsx'
import { Mic, Paperclip, Square as StopIcon, Upload } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { uploadFiles } from '../../lib/api'
import { useT } from '../../lib/i18n'
import { addBody, commentApi, optimisticComment, recordingSupported, recordingToWav, reviewerName } from '../comments'
import { clampRect, cssToPdf, normRect, pdfToCss, roundRect, type PageGeom } from '../coords'
import { blockedByPendingEdits, errorText, runServerChange } from '../docSwap'
import { docStore, useViewer } from '../store'
import type { CommentTool, PointT, RectT } from '../types'
import { usePageSnapper } from '../hooks/usePageSnapper'

type Draft = { kind: 'rect'; start: PointT; current: PointT } | { kind: 'poly'; points: PointT[]; hover: PointT | null }

interface Compose {
  tool: CommentTool
  /** CSS anchor for the composer card. */
  at: PointT
  rect?: RectT
  point?: PointT
  points?: PointT[]
  /** Uploaded attachment / recording. */
  fileId?: string
  fileName?: string
  /** What the user typed (kept when an add is refused or fails, so nothing is lost). */
  text?: string
  saving?: boolean
}

const TEXT_TOOLS = new Set<CommentTool>(['callout', 'insert', 'replace'])

export default function CommentToolLayer({ page, geom, cssW, cssH }: { page: number; geom: PageGeom; cssW: number; cssH: number }) {
  const t = useT()
  const tool = useViewer((s) => s.commentTool)
  const color = useViewer((s) => s.style.color)
  const ref = useRef<HTMLDivElement>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const [draft, setDraft] = useState<Draft | null>(null)
  const [compose, setCompose] = useState<Compose | null>(null)
  const snap = usePageSnapper(geom.scale)
  const stroke = tool === 'replace' || tool === 'insert' ? '#2563eb' : color === '#ffd400' ? '#e11d48' : color

  // Switching tools drops what was in progress.
  const [prevTool, setPrevTool] = useState(tool)
  if (prevTool !== tool) {
    setPrevTool(tool)
    setDraft(null)
    if (compose && !compose.saving) setCompose(null)
  }

  const local = (e: React.PointerEvent | React.MouseEvent, snapped = true): PointT => {
    const r = ref.current!.getBoundingClientRect()
    let p: PointT = [e.clientX - r.left, e.clientY - r.top]
    if (snapped && !e.altKey) p = snap.point(p)
    return [Math.max(0, Math.min(cssW, p[0])), Math.max(0, Math.min(cssH, p[1]))]
  }
  const pdf = (p: PointT): PointT => {
    const q = cssToPdf(geom, p)
    return [Math.round(q[0] * 10) / 10, Math.round(q[1] * 10) / 10]
  }

  const finishPolygon = (pts: PointT[]) => {
    setDraft(null)
    if (pts.length < 3) {
      useViewer.getState().notify('info', t('ct.polyNeeds3'))
      return
    }
    setCompose({ tool: 'cloud-polygon', at: pts[pts.length - 1], points: pts.map(pdf) })
  }

  // Polygon clouds: Enter finishes, Escape cancels, Backspace removes the last point.
  useEffect(() => {
    if (draft?.kind !== 'poly') return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        setDraft(null)
      } else if (e.key === 'Enter') {
        e.preventDefault()
        finishPolygon(draft.points)
      } else if (e.key === 'Backspace') {
        e.preventDefault()
        setDraft({ ...draft, points: draft.points.slice(0, -1) })
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  })

  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0 || compose) return
    if (blockedByPendingEdits()) return
    const p = local(e)
    if (tool === 'cloud-polygon') {
      const pts = draft?.kind === 'poly' ? draft.points : []
      // Clicking the first point again closes the shape.
      if (pts.length >= 3 && Math.hypot(pts[0][0] - p[0], pts[0][1] - p[1]) < 8) {
        finishPolygon(pts)
        return
      }
      setDraft({ kind: 'poly', points: [...pts, p], hover: p })
      return
    }
    if (tool === 'insert' || tool === 'file' || tool === 'sound') {
      const point = pdf(p)
      if (tool === 'file') {
        setCompose({ tool, at: p, point })
        requestAnimationFrame(() => fileRef.current?.click())
      } else setCompose({ tool, at: p, point })
      return
    }
    e.currentTarget.setPointerCapture(e.pointerId)
    setDraft({ kind: 'rect', start: p, current: p })
  }
  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!draft) return
    const p = local(e)
    setDraft(draft.kind === 'rect' ? { ...draft, current: p } : { ...draft, hover: p })
  }
  const onPointerUp = () => {
    if (draft?.kind !== 'rect') return
    const d = draft
    setDraft(null)
    let [x0, y0, x1, y1] = normRect(d.start[0], d.start[1], d.current[0], d.current[1])
    const dragged = x1 - x0 > 4 && y1 - y0 > 4
    if (!dragged) {
      if (tool === 'replace') {
        useViewer.getState().notify('info', t('ct.dragReplace'))
        return
      }
      // A click places a default-sized box.
      const w = (tool === 'callout' ? 180 : 120) * geom.scale
      const h = (tool === 'callout' ? 48 : 80) * geom.scale
      x1 = Math.min(cssW, x0 + w)
      y1 = Math.min(cssH, y0 + h)
    }
    const a = pdf([x0, y0])
    const b = pdf([x1, y1])
    const rect = clampRect(geom, roundRect(normRect(a[0], a[1], b[0], b[1])))
    setCompose({ tool, at: [x0, y1], rect })
  }
  const onDoubleClick = () => {
    if (draft?.kind === 'poly') finishPolygon(draft.points.slice(0, -1).length >= 3 ? draft.points.slice(0, -1) : draft.points)
  }

  const submit = async (text: string, extra: Partial<Compose> = {}) => {
    const c = { ...compose!, ...extra, text }
    if (TEXT_TOOLS.has(c.tool) && !text.trim()) return
    if ((c.tool === 'file' || c.tool === 'sound') && !c.fileId) return
    const fileId = useViewer.getState().fileId
    const store = fileId ? docStore(fileId) : undefined
    if (!store) return
    setCompose({ ...c, saving: true })
    const geo = { rect: c.rect, point: c.point, points: c.points, text, color: stroke, author: reviewerName() }
    const body = addBody(c.tool, page, { ...geo, fileId: c.fileId })
    // Shown in the Comments panel right away; the reloaded list replaces it.
    const temp = optimisticComment(c.tool, page, { ...geo, fileName: c.fileName })
    const withoutTemp = () => {
      const cm = store.getState().comments
      store.getState().setComments({ items: cm.items.filter((x) => x.xref !== temp.xref) })
    }
    const r = await runServerChange((id, pw) => commentApi.add(id, pw, body), {
      label: 'ct.busy',
      success: t('ct.added'),
      optimistic: () => store.getState().setComments({ items: [...store.getState().comments.items, temp] }),
      rollback: withoutTemp,
    })
    if (r) setCompose(null)
    else {
      // Refused (unsaved edits) or failed: keep the card open with the text and file as they were.
      setCompose({ ...c, saving: false })
    }
  }

  const pickFile = async (file: File | undefined) => {
    if (!file || !compose) {
      if (!file && compose?.tool === 'file' && !compose.fileId) setCompose(null)
      return
    }
    try {
      const [up] = await uploadFiles([file])
      setCompose((c) => (c ? { ...c, fileId: up.file_id, fileName: file.name } : c))
    } catch (e) {
      useViewer.getState().notify('error', errorText(e))
      setCompose(null)
    }
  }

  const ghostRect = compose?.rect ? toCss(geom, compose.rect) : null
  const polyCss = draft?.kind === 'poly' ? [...draft.points, ...(draft.hover ? [draft.hover] : [])] : compose?.points?.map((p) => pdfToCss(geom, p))
  return (
    <div ref={ref} className="v-comment-layer" onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={() => setDraft(null)} onDoubleClick={onDoubleClick}>
      <svg className="pointer-events-none absolute inset-0 h-full w-full overflow-visible">
        {draft?.kind === 'rect' && <DraftShape tool={tool} start={draft.start} end={draft.current} color={stroke} />}
        {ghostRect && <DraftShape tool={compose!.tool} start={[ghostRect[0], ghostRect[1]]} end={[ghostRect[2], ghostRect[3]]} color={stroke} saving={compose?.saving} />}
        {polyCss && polyCss.length > 0 && (
          <>
            <polygon points={polyCss.map((p) => p.join(',')).join(' ')} fill={`${stroke}14`} stroke={stroke} strokeWidth={1.5} strokeDasharray={draft ? '5 3' : undefined} className={clsx(compose?.saving && 'v-saving')} />
            {draft?.kind === 'poly' && draft.points.map((p, i) => <circle key={i} cx={p[0]} cy={p[1]} r={i === 0 ? 4.5 : 3} fill="#fff" stroke={stroke} strokeWidth={1.5} />)}
          </>
        )}
        {compose?.point && <Marker tool={compose.tool} at={pdfToCss(geom, compose.point)} color={stroke} saving={compose.saving} />}
      </svg>
      {draft?.kind === 'poly' && <span className="v-tool-hint">{t('ct.polyHint')}</span>}
      {compose && !compose.saving && (
        <Composer
          c={compose}
          cssW={cssW}
          onCancel={() => setCompose(null)}
          onSubmit={(text, extra) => void submit(text, extra)}
          onChooseFile={() => fileRef.current?.click()}
        />
      )}
      <input ref={fileRef} type="file" className="hidden" accept={compose?.tool === 'sound' ? 'audio/wav,audio/x-wav,audio/mpeg,.wav,.mp3' : undefined} onChange={(e) => void pickFile(e.target.files?.[0]).then(() => (e.target.value = ''))} />
    </div>
  )
}

function toCss(geom: PageGeom, r: RectT): RectT {
  const a = pdfToCss(geom, [r[0], r[1]])
  const b = pdfToCss(geom, [r[2], r[3]])
  return normRect(a[0], a[1], b[0], b[1])
}

function cloudPath(x0: number, y0: number, x1: number, y1: number): string {
  // Scalloped rectangle: bumps along each edge (the look of Acrobat's cloud).
  const r = 6
  const pts: PointT[] = []
  const edge = (ax: number, ay: number, bx: number, by: number) => {
    const len = Math.hypot(bx - ax, by - ay)
    const n = Math.max(1, Math.round(len / (r * 2)))
    for (let i = 0; i < n; i++) pts.push([ax + ((bx - ax) * i) / n, ay + ((by - ay) * i) / n])
  }
  edge(x0, y0, x1, y0)
  edge(x1, y0, x1, y1)
  edge(x1, y1, x0, y1)
  edge(x0, y1, x0, y0)
  let d = `M ${pts[0][0]} ${pts[0][1]}`
  for (let i = 1; i <= pts.length; i++) {
    const p = pts[i % pts.length]
    const rr = Math.max(2, Math.hypot(p[0] - pts[i - 1][0], p[1] - pts[i - 1][1]) / 2)
    d += ` A ${rr} ${rr} 0 0 1 ${p[0]} ${p[1]}`
  }
  return d
}

function DraftShape({ tool, start, end, color, saving }: { tool: CommentTool; start: PointT; end: PointT; color: string; saving?: boolean }) {
  const [x0, y0, x1, y1] = normRect(start[0], start[1], end[0], end[1])
  const cls = clsx(saving && 'v-saving')
  if (tool === 'cloud') return <path d={cloudPath(x0, y0, x1, y1)} fill={`${color}14`} stroke={color} strokeWidth={1.5} className={cls} />
  if (tool === 'replace') {
    const y = (y0 + y1) / 2
    return (
      <g className={cls}>
        <rect x={x0} y={y0} width={x1 - x0} height={y1 - y0} fill="rgba(37,99,235,0.12)" />
        <line x1={x0} x2={x1} y1={y} y2={y} stroke="#dc2626" strokeWidth={1.5} />
      </g>
    )
  }
  return (
    <g className={cls}>
      <rect x={x0} y={y0} width={x1 - x0} height={y1 - y0} fill="rgba(255,255,255,0.85)" stroke={color} strokeWidth={1.25} />
      <polyline points={`${x0},${y1} ${x0 - 24},${y1 + 18} ${x0 - 48},${y1 + 18}`} fill="none" stroke={color} strokeWidth={1.25} />
    </g>
  )
}

function Marker({ tool, at, color, saving }: { tool: CommentTool; at: PointT; color: string; saving?: boolean }) {
  const [x, y] = at
  if (tool === 'insert') return <path d={`M ${x - 6} ${y + 6} L ${x} ${y - 4} L ${x + 6} ${y + 6}`} fill="none" stroke={color} strokeWidth={2} className={clsx(saving && 'v-saving')} />
  return (
    <g className={clsx(saving && 'v-saving')}>
      <rect x={x} y={y} width={18} height={18} rx={3} fill="#fff" stroke={color} strokeWidth={1.5} />
      <text x={x + 9} y={y + 13} textAnchor="middle" fontSize={11} fill={color}>
        {tool === 'sound' ? '♪' : '⎘'}
      </text>
    </g>
  )
}

function Composer({ c, cssW, onCancel, onSubmit, onChooseFile }: { c: Compose; cssW: number; onCancel: () => void; onSubmit: (text: string, extra?: Partial<Compose>) => void; onChooseFile: () => void }) {
  const t = useT()
  const [text, setText] = useState(c.text ?? '')
  const needsText = TEXT_TOOLS.has(c.tool)
  const label = {
    callout: t('ct.calloutText'),
    cloud: t('ct.note'),
    'cloud-polygon': t('ct.note'),
    insert: t('ct.insertText'),
    replace: t('ct.replaceWith'),
    file: t('ct.fileNote'),
    sound: t('ct.note'),
  }[c.tool]
  const ready = (!needsText || text.trim()) && (c.tool !== 'file' || c.fileId) && (c.tool !== 'sound' || c.fileId)
  const left = Math.max(4, Math.min(c.at[0], cssW - 244))
  return (
    <div
      role="dialog"
      aria-label={label}
      className="v-fade-in absolute z-30 w-60 rounded-lg border border-neutral-200 bg-white p-2 text-xs shadow-xl dark:border-neutral-700 dark:bg-neutral-900"
      style={{ left, top: c.at[1] + 8 }}
      onPointerDown={(e) => e.stopPropagation()}
      onDoubleClick={(e) => e.stopPropagation()}
    >
      {c.tool === 'file' && (
        <button type="button" onClick={onChooseFile} className="mb-2 flex w-full items-center gap-2 rounded-md border border-dashed border-neutral-300 px-2 py-1.5 text-start hover:bg-neutral-50 dark:border-neutral-600 dark:hover:bg-neutral-800">
          <Paperclip size={13} /> <span className="truncate">{c.fileName ?? t('ct.chooseFile')}</span>
        </button>
      )}
      {c.tool === 'sound' && <SoundRecorder fileId={c.fileId} fileName={c.fileName} onReady={(fileId, fileName) => onSubmit(text, { fileId, fileName })} onChooseFile={onChooseFile} />}
      <label className="mb-1 block font-medium text-neutral-600 dark:text-neutral-300">
        {label}
        {!needsText && <span className="ms-1 font-normal text-neutral-400">{t('ct.optional')}</span>}
      </label>
      <textarea
        autoFocus={c.tool !== 'file' && c.tool !== 'sound'}
        rows={c.tool === 'callout' ? 3 : 2}
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          e.stopPropagation()
          if (e.key === 'Escape') onCancel()
          if (e.key === 'Enter' && !e.shiftKey && ready) {
            e.preventDefault()
            onSubmit(text)
          }
        }}
        className="w-full resize-none rounded-md border border-neutral-300 bg-white px-1.5 py-1 text-xs text-neutral-900 outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-500/30 dark:border-neutral-600 dark:bg-neutral-800 dark:text-neutral-100"
      />
      <div className="mt-1.5 flex justify-end gap-1">
        <button type="button" className="rounded px-2 py-1 hover:bg-neutral-100 dark:hover:bg-neutral-800" onClick={onCancel}>
          {t('common.cancel')}
        </button>
        {c.tool !== 'sound' && (
          <button type="button" disabled={!ready} className="rounded bg-brand-600 px-2 py-1 font-medium text-white hover:bg-brand-700 disabled:opacity-50" onClick={() => onSubmit(text)}>
            {t('ct.add')}
          </button>
        )}
      </div>
    </div>
  )
}

/** Record with the microphone (MediaRecorder), convert to WAV and upload; or pick a WAV / MP3 file. */
function SoundRecorder({ fileId, fileName, onReady, onChooseFile }: { fileId?: string; fileName?: string; onReady: (fileId: string, name: string) => void; onChooseFile: () => void }) {
  const t = useT()
  const [state, setState] = useState<'idle' | 'recording' | 'processing' | 'ready'>(fileName ? 'ready' : 'idle')
  const [seconds, setSeconds] = useState(0)
  const [clip, setClip] = useState<{ id: string; name: string; url: string } | null>(null)
  const rec = useRef<{ mr: MediaRecorder; stream: MediaStream; chunks: Blob[]; timer: number } | null>(null)

  useEffect(
    () => () => {
      const r = rec.current
      if (r) {
        window.clearInterval(r.timer)
        r.stream.getTracks().forEach((tr) => tr.stop())
      }
    },
    [],
  )
  useEffect(() => () => void (clip && URL.revokeObjectURL(clip.url)), [clip])

  const start = async () => {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      const mr = new MediaRecorder(stream)
      const chunks: Blob[] = []
      mr.ondataavailable = (e) => e.data.size && chunks.push(e.data)
      mr.onstop = async () => {
        stream.getTracks().forEach((tr) => tr.stop())
        setState('processing')
        try {
          const wav = await recordingToWav(new Blob(chunks, { type: mr.mimeType || 'audio/webm' }))
          const name = `sound-comment-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')}.wav`
          const [up] = await uploadFiles([new File([wav], name, { type: 'audio/wav' })])
          setClip({ id: up.file_id, name, url: URL.createObjectURL(wav) })
          setState('ready')
        } catch (e) {
          useViewer.getState().notify('error', t('ct.recordFailed', { error: errorText(e) }))
          setState('idle')
        }
      }
      mr.start()
      const timer = window.setInterval(() => setSeconds((s) => s + 1), 1000)
      rec.current = { mr, stream, chunks, timer }
      setSeconds(0)
      setState('recording')
    } catch (e) {
      useViewer.getState().notify('error', t('ct.micDenied', { error: errorText(e) }))
    }
  }
  const stop = () => {
    const r = rec.current
    if (!r) return
    window.clearInterval(r.timer)
    rec.current = null
    r.mr.stop()
  }

  return (
    <div className="mb-2 space-y-1.5">
      {state === 'recording' ? (
        <button type="button" onClick={stop} className="flex w-full items-center justify-center gap-2 rounded-md bg-red-600 px-2 py-1.5 font-medium text-white hover:bg-red-700">
          <StopIcon size={12} fill="currentColor" /> {t('ct.stop')} <span className="tabular-nums">{`${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`}</span>
          <span className="size-2 animate-pulse rounded-full bg-white motion-reduce:animate-none" aria-hidden />
        </button>
      ) : (
        <div className="flex gap-1">
          <button type="button" disabled={!recordingSupported() || state === 'processing'} onClick={() => void start()} className="flex flex-1 items-center justify-center gap-1.5 rounded-md border border-neutral-300 px-2 py-1.5 hover:bg-neutral-50 disabled:opacity-50 dark:border-neutral-600 dark:hover:bg-neutral-800">
            <Mic size={13} /> {clip ? t('ct.reRecord') : t('ct.record')}
          </button>
          <button type="button" onClick={onChooseFile} title={t('ct.chooseAudio')} aria-label={t('ct.chooseAudio')} className="grid w-8 place-items-center rounded-md border border-neutral-300 hover:bg-neutral-50 dark:border-neutral-600 dark:hover:bg-neutral-800">
            <Upload size={13} />
          </button>
        </div>
      )}
      {state === 'processing' && <p className="text-neutral-500">{t('ct.processing')}</p>}
      {clip && <audio controls src={clip.url} className="h-8 w-full" />}
      {(clip || fileId) && (
        <button type="button" onClick={() => (clip ? onReady(clip.id, clip.name) : fileId && onReady(fileId, fileName ?? 'sound.wav'))} disabled={!clip && !fileId} className="w-full rounded bg-brand-600 px-2 py-1 font-medium text-white hover:bg-brand-700">
          {t('ct.addSound')}
        </button>
      )}
      {!clip && fileName && <p className="truncate text-neutral-500">{fileName}</p>}
    </div>
  )
}
