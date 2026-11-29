/**
 * Media playback in the viewer. pdf.js paints only a media annotation's poster; this layer puts an
 * HTML5 <video>/<audio> player over each RichMedia / Screen / Movie / Sound annotation of the page,
 * fed by GET /api/media/{file_id}/stream/{annot_xref} (HTTP Range, so seeking works) or by the
 * linked http(s) address. It honours the annotation's settings: activation (click, page open,
 * page visible), deactivation, controls, autoplay, loop, volume, floating window, trim points,
 * chapter markers (with their go-to-page / web-link actions) and the control skin colour, opacity
 * and auto-hide.
 *
 * Placement mode ("Insert video or sound" in the Media panel): drag a region on a page; the preview
 * box shows where the media goes, then a small form embeds the chosen file there
 * (POST /api/media/embed) as a new version of the document.
 */
import clsx from 'clsx'
import { Clapperboard, Crosshair, Expand, FileVideo, ListVideo, Music, Pause, Play, Plus, Square, Volume2, VolumeX, X } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type PointerEvent as ReactPointerEvent } from 'react'
import { create } from 'zustand'
import { API_BASE, postJson, runTool, uploadFiles, type ToolResult } from '../../lib/api'
import { cssRectToPdf, normRect, pdfRectToCss, roundRect, type PageGeom } from '../coords'
import { blockedByPendingEdits, errorText, runServerChange } from '../docSwap'
import { openExternal } from '../openExternal'
import { useViewer } from '../store'
import type { RectT } from '../types'
import { BusyBar, DirtyNotice, PanelEmpty, PanelError, PanelLoading, PanelTitle } from './panelUi'
import { iconBtn, smallBtn } from './panelStyles'
import { inputCls } from './ui'
import { useT } from '../../lib/i18n'

// ---- data -------------------------------------------------------------------------------------------

export interface ChapterAction {
  type: 'goto' | 'uri'
  page?: number
  uri?: string
}

export interface MediaChapter {
  time_s: number
  title: string
  action: ChapterAction | null
}

export interface MediaRow {
  xref: number
  page: number
  type: string
  kind: 'video' | 'audio' | 'flash' | '3d' | 'unknown'
  title: string
  rect: RectT
  asset: string | null
  source: 'embedded' | 'url' | 'external' | null
  mime: string
  size: number | null
  url: string | null
  activation: 'click' | 'page-open' | 'page-visible' | null
  deactivation: 'click' | 'page-close' | 'page-invisible' | null
  presentation: string | null
  controls: boolean | null
  autoplay: boolean | null
  loop: boolean | null
  volume: number | null
  window?: [number | null, number | null]
  trim_start: number | null
  trim_end: number | null
  chapters: MediaChapter[]
  skin_color: string | null
  skin_opacity: number
  skin_autohide: boolean
  streamable?: boolean
  /** Short-lived token that lets the player stream this media without the PDF password. */
  stream_token?: string
}

interface MediaState {
  fileId: string | null
  rows: MediaRow[] | null
  loading: boolean
  error: string | null
  /** Annotations whose player is active (xref -> true). */
  active: Record<number, boolean>
  /** Placement mode: drawing the region for new media. */
  placing: boolean
  draft: { page: number; rect: RectT } | null
  load: (fileId: string, password?: string, force?: boolean) => Promise<void>
  activate: (xref: number, on: boolean) => void
  startPlacement: () => void
  setDraft: (d: { page: number; rect: RectT } | null) => void
  cancelPlacement: () => void
}

export const useMedia = create<MediaState>()((set, get) => ({
  fileId: null,
  rows: null,
  loading: false,
  error: null,
  active: {},
  placing: false,
  draft: null,
  load: async (fileId, password, force = false) => {
    const s = get()
    if (!force && s.fileId === fileId && (s.rows || s.loading || s.error)) return
    set({ fileId, loading: true, error: null, ...(s.fileId !== fileId ? { rows: null, active: {} } : {}) })
    try {
      // POST keeps the PDF password out of URLs; each row comes back with a stream token.
      const r = await postJson<ToolResult>('/api/media/playback', { file_id: fileId, password: password ?? null })
      if (get().fileId !== fileId) return
      set({ rows: ((r.data as { media?: MediaRow[] })?.media ?? []).filter((m) => Array.isArray(m.rect)), loading: false })
    } catch (e) {
      if (get().fileId !== fileId) return
      set({ loading: false, error: errorText(e), rows: [] })
    }
  },
  activate: (xref, on) => set((s) => ({ active: { ...s.active, [xref]: on } })),
  startPlacement: () => {
    if (blockedByPendingEdits()) return
    set({ placing: true, draft: null })
    useViewer.getState().notify('info', 'Drag a region on the page for the video or sound. Esc cancels.')
  },
  setDraft: (draft) => set({ draft }),
  cancelPlacement: () => set({ placing: false, draft: null }),
}))

/** Start the "draw media region" interaction (also used by the media tool entry points). */
export function startMediaPlacement(): void {
  useMedia.getState().startPlacement()
}

function streamUrl(fileId: string, xref: number, token?: string): string {
  const q = token ? `?t=${encodeURIComponent(token)}` : ''
  return `${API_BASE}/api/media/${fileId}/stream/${xref}${q}`
}

/** Where the player gets its bytes: the stream endpoint for embedded media, else a web address. */
function sourceOf(row: MediaRow, fileId: string): string | null {
  if (row.streamable || (row.source === 'embedded' && (row.kind === 'video' || row.kind === 'audio'))) return streamUrl(fileId, row.xref, row.stream_token)
  if (row.source === 'url' && row.url && /^https?:\/\//i.test(row.url)) return row.url
  return null
}


function fmtTime(t: number): string {
  if (!Number.isFinite(t) || t < 0) t = 0
  const h = Math.floor(t / 3600)
  const m = Math.floor((t % 3600) / 60)
  const s = Math.floor(t % 60)
  return h ? `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}` : `${m}:${String(s).padStart(2, '0')}`
}

function runChapterAction(a: ChapterAction | null) {
  if (!a) return
  if (a.type === 'goto' && a.page) useViewer.getState().scrollToPage(a.page)
  else if (a.type === 'uri' && a.uri) void openExternal(a.uri, { source: 'annotation' })
}

// ---- the page layer -----------------------------------------------------------------------------------

export default function MediaLayer({ page, geom, cssW, cssH, visible = true }: { page: number; geom: PageGeom; cssW: number; cssH: number; visible?: boolean }) {
  const fileId = useViewer((s) => s.fileId)
  const password = useViewer((s) => s.password)
  const mode = useViewer((s) => s.mode)
  const rows = useMedia((s) => s.rows)
  const active = useMedia((s) => s.active)
  const placing = useMedia((s) => s.placing)
  const draft = useMedia((s) => s.draft)

  useEffect(() => {
    if (fileId) void useMedia.getState().load(fileId, password)
  }, [fileId, password])

  const all = useMemo(() => (rows ?? []).filter((r) => r.page === page && (r.kind === 'video' || r.kind === 'audio')), [rows, page])
  // Off screen, only players that keep going until clicked stay mounted (page-close / page-invisible
  // players unmount, which stops them).
  const mine = useMemo(() => (visible ? all : all.filter((r) => active[r.xref] && r.deactivation === 'click')), [visible, all, active])
  // Read-only modes only: while editing, clicks on the page belong to the editing tools.
  const interactive = mode === 'select' || mode === 'hand'

  if (!fileId || (!mine.length && !(visible && placing) && !(visible && draft?.page === page))) return null
  return (
    <div className={clsx('pointer-events-none absolute inset-0', placing ? 'z-[26]' : 'z-[7]')}>
      {interactive &&
        mine.map((row) => {
          const src = sourceOf(row, fileId)
          const css = pdfRectToCss(geom, row.rect)
          return <MediaSlot key={row.xref} row={row} src={src} css={css} active={!!active[row.xref]} />
        })}
      {visible && placing && <PlacementSurface page={page} geom={geom} cssW={cssW} cssH={cssH} />}
      {visible && draft && draft.page === page && <InsertPreview geom={geom} draft={draft} />}
    </div>
  )
}

function MediaSlot({ row, src, css, active }: { row: MediaRow; src: string | null; css: { left: number; top: number; width: number; height: number }; active: boolean }) {
  const tr = useT()
  const startsOnOpen = row.activation === 'page-open' || row.activation === 'page-visible'
  // Page-open / page-visible media activate as soon as the page is shown (this layer mounts then).
  useEffect(() => {
    if (startsOnOpen && src) useMedia.getState().activate(row.xref, true)
    return () => {
      // page-close / page-invisible: the player stops when the page leaves the view.
      if (row.deactivation !== 'click') useMedia.getState().activate(row.xref, false)
    }
  }, [startsOnOpen, src, row.xref, row.deactivation])

  const box: CSSProperties = { left: css.left, top: css.top, width: css.width, height: css.height }
  const label = row.title || (row.kind === 'audio' ? tr('viewer.mediaLayer.sound') : tr('viewer.mediaLayer.video'))
  if (!src) {
    return (
      <div className="v-media-slot pointer-events-auto" style={box} title={row.source === 'url' ? tr('viewer.mediaLayer.thisStreamUrlCannotPlay', { url: row.url ?? '' }) : tr('viewer.mediaLayer.thisMediaIsNotEmbedded')}>
        <span className="v-media-note">{row.source === 'url' ? tr('viewer.mediaLayer.streamNotPlayableHere') : tr('viewer.mediaLayer.mediaNotEmbedded')}</span>
      </div>
    )
  }
  if (!active) {
    return (
      <button type="button" className="v-media-slot v-media-poster pointer-events-auto" style={box} aria-label={tr('viewer.mediaLayer.playLabel', { label })} title={tr('viewer.mediaLayer.playLabel', { label })} onClick={() => useMedia.getState().activate(row.xref, true)}>
        <span className="v-media-play" aria-hidden>
          {row.kind === 'audio' ? <Music size={18} /> : <Play size={20} />}
        </span>
      </button>
    )
  }
  const floating = row.presentation === 'floating window'
  return <MediaPlayer row={row} src={src} box={box} floating={floating} userStarted={!startsOnOpen} onClose={() => useMedia.getState().activate(row.xref, false)} />
}

function MediaPlayer({ row, src, box, floating, userStarted, onClose }: { row: MediaRow; src: string; box: CSSProperties; floating: boolean; userStarted: boolean; onClose: () => void }) {
  const tr = useT()
  const ref = useRef<HTMLVideoElement & HTMLAudioElement>(null)
  const wrapRef = useRef<HTMLDivElement>(null)
  const [playing, setPlaying] = useState(false)
  const [time, setTime] = useState(row.trim_start ?? 0)
  const [duration, setDuration] = useState(0)
  const [muted, setMuted] = useState(false)
  const [volume, setVolume] = useState(Math.max(0, Math.min(1, (row.volume ?? 100) / 100)))
  const [blocked, setBlocked] = useState(false)
  const [idle, setIdle] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const lastTime = useRef(0)
  // A chapter's web link reached during playback is offered as a button: opening it needs a click.
  const [pendingLink, setPendingLink] = useState<string | null>(null)
  const idleTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const start = Math.max(0, row.trim_start ?? 0)
  const end = row.trim_end && row.trim_end > start ? row.trim_end : duration || 0
  const chapters = useMemo(() => [...(row.chapters ?? [])].sort((a, b) => a.time_s - b.time_s), [row.chapters])
  const showControls = row.controls !== false
  const isVideo = row.kind === 'video'

  const play = useCallback(async () => {
    const el = ref.current
    if (!el) return
    try {
      await el.play()
      setBlocked(false)
    } catch {
      setBlocked(true) // autoplay policy: wait for a click
    }
  }, [])

  // Start: clicks play right away; page-open / page-visible media play when autoplay is set.
  useEffect(() => {
    const el = ref.current
    if (!el) return
    el.volume = volume
    if (userStarted || row.autoplay)
      el.play().then(
        () => setBlocked(false),
        () => setBlocked(true), // autoplay policy: wait for a click
      )
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const onLoaded = () => {
    const el = ref.current
    if (!el) return
    setDuration(el.duration || 0)
    if (start > 0 && el.currentTime < start) el.currentTime = start
  }
  const onTime = () => {
    const el = ref.current
    if (!el) return
    const t = el.currentTime
    // Chapter actions run when playback reaches a chapter (not when the user jumps past it).
    const prev = lastTime.current
    if (t > prev && t - prev < 1.5) {
      for (const c of chapters) {
        if (!(c.time_s > prev && c.time_s <= t) || !c.action) continue
        if (c.action.type === 'uri' && c.action.uri) setPendingLink(c.action.uri)
        else runChapterAction(c.action)
      }
    }
    lastTime.current = t
    setTime(t)
    if (row.trim_end && t >= row.trim_end) {
      if (row.loop) el.currentTime = start
      else {
        el.pause()
        el.currentTime = row.trim_end
      }
    }
  }
  const onEnded = () => {
    const el = ref.current
    if (el && row.loop) {
      el.currentTime = start
      void play()
    }
  }
  const seek = (t: number) => {
    const el = ref.current
    if (!el) return
    el.currentTime = Math.max(start, Math.min(end || t, t))
    lastTime.current = el.currentTime
    setTime(el.currentTime)
  }
  const toggle = () => {
    const el = ref.current
    if (!el) return
    if (el.paused) void play()
    else el.pause()
  }
  const poke = () => {
    if (!row.skin_autohide) return
    setIdle(false)
    if (idleTimer.current) clearTimeout(idleTimer.current)
    idleTimer.current = setTimeout(() => setIdle(true), 2200)
  }
  useEffect(() => () => {
    if (idleTimer.current) clearTimeout(idleTimer.current)
  }, [])

  const onKey = (e: React.KeyboardEvent) => {
    if ((e.target as HTMLElement).tagName === 'INPUT') return
    if (e.key === ' ' || e.key === 'k') {
      e.preventDefault()
      e.stopPropagation()
      toggle()
    } else if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
      e.preventDefault()
      e.stopPropagation()
      seek(time + (e.key === 'ArrowLeft' ? -5 : 5))
    } else if (e.key === 'Escape' && row.deactivation !== 'page-close') {
      e.stopPropagation()
      onClose()
    }
  }

  const skinBg = row.skin_color ?? '#111827'
  const barStyle: CSSProperties = { backgroundColor: hexToRgba(skinBg, row.skin_opacity ?? 1) }
  const hideBar = row.skin_autohide && playing && idle
  const span = Math.max(0.001, (end || 0) - start)
  const ww = row.window?.[0] ?? 640
  const wh = row.window?.[1] ?? 360
  const frame: CSSProperties = floating ? { position: 'fixed', left: '50%', top: '50%', width: `min(${ww}px, 92vw)`, height: isVideo ? `min(${wh}px, 80vh)` : 'auto', transform: 'translate(-50%, -50%)', zIndex: 60 } : box

  return (
    <div
      ref={wrapRef}
      className={clsx('v-media-player pointer-events-auto', floating && 'v-media-floating', !isVideo && 'v-media-audio')}
      style={frame}
      onPointerMove={poke}
      onPointerDown={(e) => e.stopPropagation()}
      onKeyDown={onKey}
      tabIndex={-1}
      role="region"
      aria-label={`${row.kind === 'audio' ? tr('viewer.mediaLayer.sound') : tr('viewer.mediaLayer.video')}: ${row.title || 'media'}`}
    >
      {isVideo ? (
        <video ref={ref} src={src} className="h-full w-full bg-black object-contain" playsInline preload="metadata" muted={muted} onClick={toggle} onLoadedMetadata={onLoaded} onTimeUpdate={onTime} onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)} onEnded={onEnded} onError={() => setError(tr('viewer.mediaLayer.theVideoCouldNotBe'))} controls={false} />
      ) : (
        <audio ref={ref} src={src} preload="metadata" muted={muted} onLoadedMetadata={onLoaded} onTimeUpdate={onTime} onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)} onEnded={onEnded} onError={() => setError(tr('viewer.mediaLayer.theSoundCouldNotBe'))} />
      )}
      {error && <div className="v-media-error" role="alert">{error}</div>}
      {blocked && !playing && !error && (
        <button type="button" className="v-media-blocked" onClick={() => void play()} aria-label={tr('viewer.mediaLayer.playTitle', { title: row.title || 'media' })}>
          <Play size={22} />
        </button>
      )}
      {(showControls || !isVideo) && (
        <div className={clsx('v-media-bar', hideBar && 'v-media-bar-hidden')} style={barStyle}>
          <button type="button" className="v-media-btn" aria-label={playing ? tr('common.pause') : tr('common.play')} onClick={toggle}>
            {playing ? <Pause size={14} /> : <Play size={14} />}
          </button>
          <span className="v-media-time tabular-nums">{fmtTime(time - start)}</span>
          <div className="v-media-seek">
            <input type="range" min={start} max={end || start + 1} step={0.1} value={Math.min(time, end || time)} onChange={(e) => seek(Number(e.target.value))} aria-label={tr('viewer.mediaLayer.seek')} aria-valuetext={tr('viewer.mediaLayer.timeOfTime2', { time: fmtTime(time - start), time2: fmtTime(span) })} />
            {chapters.map((c, i) =>
              c.time_s >= start && (!end || c.time_s <= end) ? (
                <button
                  key={i}
                  type="button"
                  className="v-media-chapter"
                  style={{ left: `${((c.time_s - start) / span) * 100}%` }}
                  title={`${c.title || tr('viewer.mediaLayer.chapterCount', { count: i + 1 })} (${fmtTime(c.time_s - start)})`}
                  aria-label={tr('viewer.mediaLayer.chapterTitleAtTime', { title: c.title || i + 1, time: fmtTime(c.time_s - start) })}
                  onClick={() => {
                    seek(c.time_s)
                    runChapterAction(c.action)
                    void play()
                  }}
                />
              ) : null,
            )}
          </div>
          <span className="v-media-time tabular-nums opacity-70">{fmtTime(span)}</span>
          <button type="button" className="v-media-btn" aria-label={muted ? tr('viewer.mediaLayer.unmute') : tr('viewer.mediaLayer.mute')} onClick={() => setMuted(!muted)}>
            {muted || volume === 0 ? <VolumeX size={14} /> : <Volume2 size={14} />}
          </button>
          <input
            type="range"
            min={0}
            max={1}
            step={0.05}
            value={muted ? 0 : volume}
            className="v-media-volume"
            aria-label={tr('viewer.mediaLayer.volume')}
            onChange={(e) => {
              const v = Number(e.target.value)
              setVolume(v)
              setMuted(v === 0)
              if (ref.current) ref.current.volume = v
            }}
          />
          {chapters.length > 0 && <ChapterMenu chapters={chapters} onPick={(c) => (seek(c.time_s), runChapterAction(c.action), void play())} />}
          {isVideo && (
            <button type="button" className="v-media-btn" aria-label={tr('viewer.mediaLayer.fullScreen')} onClick={() => void wrapRef.current?.requestFullscreen?.().catch(() => undefined)}>
              <Expand size={13} />
            </button>
          )}
          <button type="button" className="v-media-btn" aria-label={tr('common.stop')} title={tr('common.stop')} onClick={onClose}>
            {floating ? <X size={14} /> : <Square size={12} />}
          </button>
        </div>
      )}
      {!showControls && isVideo && (
        <button type="button" className="v-media-close" aria-label={tr('common.stop')} onClick={onClose}>
          <X size={13} />
        </button>
      )}
      {pendingLink && (
        <div className="pointer-events-auto absolute left-1 top-1 z-10 flex max-w-[90%] items-center gap-1 rounded bg-black/75 px-2 py-1 text-xs text-white" role="status">
          <button
            type="button"
            className="truncate underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-white"
            title={pendingLink}
            onClick={() => {
              const u = pendingLink
              setPendingLink(null)
              void openExternal(u, { source: 'annotation' })
            }}
          >
            {tr('viewer.mediaLayer.openLink')}
          </button>
          <button type="button" aria-label={tr('viewer.mediaLayer.dismissLink')} className="opacity-80 hover:opacity-100" onClick={() => setPendingLink(null)}>
            <X size={12} />
          </button>
        </div>
      )}
    </div>
  )
}

function ChapterMenu({ chapters, onPick }: { chapters: MediaChapter[]; onPick: (c: MediaChapter) => void }) {
  const tr = useT()
  const [open, setOpen] = useState(false)
  return (
    <div className="relative">
      <button type="button" className="v-media-btn" aria-label={tr('viewer.mediaLayer.chapters')} aria-expanded={open} onClick={() => setOpen(!open)}>
        <ListVideo size={14} />
      </button>
      {open && (
        <ul role="menu" className="v-media-chapters" onKeyDown={(e) => e.key === 'Escape' && (e.stopPropagation(), setOpen(false))}>
          {chapters.map((c, i) => (
            <li key={i}>
              <button
                type="button"
                role="menuitem"
                autoFocus={i === 0}
                onClick={() => {
                  setOpen(false)
                  onPick(c)
                }}
              >
                <span className="tabular-nums opacity-70">{fmtTime(c.time_s)}</span> {c.title || tr('viewer.mediaLayer.chapterCount', { count: i + 1 })}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

function hexToRgba(hex: string, alpha: number): string {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex)
  if (!m) return `rgba(17, 24, 39, ${alpha})`
  const n = parseInt(m[1], 16)
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${Math.max(0.1, Math.min(1, alpha))})`
}

// ---- placement ("draw media region") --------------------------------------------------------------------

function PlacementSurface({ page, geom, cssW, cssH }: { page: number; geom: PageGeom; cssW: number; cssH: number }) {
  const tr = useT()
  const ref = useRef<HTMLDivElement>(null)
  const [drag, setDrag] = useState<{ x0: number; y0: number; x1: number; y1: number } | null>(null)

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') useMedia.getState().cancelPlacement()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  const local = (e: ReactPointerEvent) => {
    const r = ref.current!.getBoundingClientRect()
    return { x: Math.max(0, Math.min(cssW, e.clientX - r.left)), y: Math.max(0, Math.min(cssH, e.clientY - r.top)) }
  }
  return (
    <div
      ref={ref}
      className="pointer-events-auto absolute inset-0 cursor-crosshair"
      onPointerDown={(e) => {
        if (e.button !== 0) return
        e.preventDefault()
        e.stopPropagation()
        ref.current?.setPointerCapture(e.pointerId)
        const p = local(e)
        setDrag({ x0: p.x, y0: p.y, x1: p.x, y1: p.y })
        useMedia.getState().setDraft(null)
      }}
      onPointerMove={(e) => drag && setDrag({ ...drag, ...((p) => ({ x1: p.x, y1: p.y }))(local(e)) })}
      onPointerUp={() => {
        if (!drag) return
        const n = normRect(drag.x0, drag.y0, drag.x1, drag.y1)
        setDrag(null)
        // A click without a drag places a 16:9 region of 40 % of the page width there.
        let css = { left: n[0], top: n[1], width: n[2] - n[0], height: n[3] - n[1] }
        if (css.width < 12 || css.height < 12) {
          const w = cssW * 0.4
          css = { left: Math.min(n[0], cssW - w), top: Math.min(n[1], cssH - (w * 9) / 16), width: w, height: (w * 9) / 16 }
        }
        const rect = roundRect(cssRectToPdf(geom, css))
        useMedia.setState({ placing: false, draft: { page, rect } })
      }}
      onPointerCancel={() => setDrag(null)}
      role="application"
      aria-label={tr('viewer.mediaLayer.dragToPlaceTheVideo')}
    >
      {drag && (
        <div className="v-media-preview" style={{ left: Math.min(drag.x0, drag.x1), top: Math.min(drag.y0, drag.y1), width: Math.abs(drag.x1 - drag.x0), height: Math.abs(drag.y1 - drag.y0) }}>
          <Clapperboard size={18} />
          <span className="tabular-nums">
            {tr('viewer.mediaLayer.roundRound2Pt', { round: Math.round(Math.abs(drag.x1 - drag.x0) / geom.scale), round2: Math.round(Math.abs(drag.y1 - drag.y0) / geom.scale) })}
          </span>
        </div>
      )}
    </div>
  )
}

const MEDIA_ACCEPT = '.mp4,.m4v,.mov,.webm,.mp3,.m4a,.wav,video/mp4,video/webm,video/quicktime,audio/mpeg,audio/mp4,audio/wav'

function InsertPreview({ geom, draft }: { geom: PageGeom; draft: { page: number; rect: RectT } }) {
  const tr = useT()
  const css = pdfRectToCss(geom, draft.rect)
  const [file, setFile] = useState<File | null>(null)
  const [title, setTitle] = useState('')
  const [activation, setActivation] = useState<'click' | 'page-open' | 'page-visible'>('click')
  const [controls, setControls] = useState(true)
  const [autoplay, setAutoplay] = useState(false)
  const [loop, setLoop] = useState(false)
  const [fallback, setFallback] = useState(false)
  const [busy, setBusy] = useState(false)
  const pageH = geom.rotation === 90 || geom.rotation === 270 ? geom.width * geom.scale : geom.height * geom.scale
  const below = css.top + css.height + 230 < pageH

  const insert = async () => {
    if (!file) return
    setBusy(true)
    const s = useViewer.getState()
    try {
      s.setServerBusy('Uploading…')
      const [up] = await uploadFiles([file])
      s.setServerBusy(null)
      const r = await runServerChange(
        (fileId, password) =>
          runTool('/api/media/embed', {
            file_id: fileId,
            password: password ?? null,
            media_file_id: up.file_id,
            page: draft.page,
            rect: draft.rect,
            title: title.trim() || file.name.replace(/\.[^.]+$/, ''),
            activation,
            controls,
            autoplay,
            loop,
            fallback,
            poster: 'auto',
          }),
        { label: 'viewer.mediaLayer.embeddingMedia', contentChanged: true, success: tr('viewer.mediaLayer.mediaAdded') },
      )
      if (r) {
        useMedia.getState().cancelPlacement()
        const id = useViewer.getState().fileId
        if (id) void useMedia.getState().load(id, useViewer.getState().password, true)
      }
    } catch (e) {
      s.setServerBusy(null)
      s.notify('error', errorText(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <div className="v-media-preview v-media-preview-set" style={{ left: css.left, top: css.top, width: css.width, height: css.height }} aria-hidden>
        <Clapperboard size={20} />
        <span className="max-w-full truncate px-1">{file?.name ?? tr('viewer.mediaLayer.newMedia')}</span>
      </div>
      <form
        className="v-media-insert pointer-events-auto"
        style={{ left: Math.max(4, css.left), top: below ? css.top + css.height + 8 : Math.max(4, css.top - 238) }}
        onPointerDown={(e) => e.stopPropagation()}
        onKeyDown={(e) => {
          e.stopPropagation()
          if (e.key === 'Escape') useMedia.getState().cancelPlacement()
        }}
        onSubmit={(e) => {
          e.preventDefault()
          void insert()
        }}
        aria-label={tr('viewer.mediaLayer.insertVideoOrSound')}
      >
        <label className="block">
          <span className="mb-0.5 block font-medium">{tr('viewer.mediaLayer.videoOrAudioFile')}</span>
          <input type="file" accept={MEDIA_ACCEPT} onChange={(e) => setFile(e.target.files?.[0] ?? null)} className="block w-full text-[11px]" autoFocus />
        </label>
        <label className="block">
          <span className="mb-0.5 block font-medium">{tr('common.title')}</span>
          <input value={title} onChange={(e) => setTitle(e.target.value)} maxLength={300} placeholder={file?.name.replace(/\.[^.]+$/, '') ?? tr('viewer.mediaLayer.productDemo')} className={clsx(inputCls, 'h-7 py-0 text-xs')} />
        </label>
        <label className="block">
          <span className="mb-0.5 block font-medium">{tr('viewer.mediaLayer.startPlaying')}</span>
          <select value={activation} onChange={(e) => setActivation(e.target.value as typeof activation)} className={clsx(inputCls, 'h-7 py-0 text-xs')}>
            <option value="click">{tr('viewer.mediaLayer.whenClicked')}</option>
            <option value="page-open">{tr('viewer.mediaLayer.whenThePageOpens')}</option>
            <option value="page-visible">{tr('viewer.mediaLayer.whenThePageIsVisible')}</option>
          </select>
        </label>
        <div className="grid grid-cols-2 gap-x-2 gap-y-1">
          <label className="flex items-center gap-1">
            <input type="checkbox" checked={controls} onChange={(e) => setControls(e.target.checked)} className="accent-brand-600" /> {tr('viewer.mediaLayer.controls')}
          </label>
          <label className="flex items-center gap-1">
            <input type="checkbox" checked={autoplay} onChange={(e) => setAutoplay(e.target.checked)} className="accent-brand-600" /> {tr('viewer.mediaLayer.autoplay')}
          </label>
          <label className="flex items-center gap-1">
            <input type="checkbox" checked={loop} onChange={(e) => setLoop(e.target.checked)} className="accent-brand-600" /> {tr('viewer.mediaLayer.loop')}
          </label>
          <label className="flex items-center gap-1" title={tr('viewer.mediaLayer.addsAPdf15')}>
            <input type="checkbox" checked={fallback} onChange={(e) => setFallback(e.target.checked)} className="accent-brand-600" /> {tr('viewer.mediaLayer.legacyFallback')}
          </label>
        </div>
        <div className="flex justify-end gap-1 pt-1">
          <button type="button" className="rounded px-2 py-1 hover:bg-neutral-100 dark:hover:bg-neutral-800" onClick={() => useMedia.getState().cancelPlacement()}>
            {tr('common.cancel')}
          </button>
          <button type="button" className="rounded px-2 py-1 hover:bg-neutral-100 dark:hover:bg-neutral-800" onClick={() => useMedia.getState().startPlacement()} title={tr('viewer.mediaLayer.drawTheRegionAgain')}>
            <Crosshair size={12} className="inline" /> {tr('viewer.mediaLayer.redraw')}
          </button>
          <button type="submit" disabled={!file || busy} className="rounded bg-brand-600 px-2 py-1 font-medium text-white hover:bg-brand-700 disabled:opacity-50">
            {busy ? tr('viewer.mediaLayer.inserting') : tr('viewer.mediaLayer.insert')}
          </button>
        </div>
      </form>
    </>
  )
}

// ---- sidebar panel ----------------------------------------------------------------------------------------

/** The Media sidebar tab: every video and sound in the document, plus "Insert video or sound". */
export function MediaPanel() {
  const tr = useT()
  const fileId = useViewer((s) => s.fileId)
  const password = useViewer((s) => s.password)
  const rows = useMedia((s) => s.rows)
  const error = useMedia((s) => s.error)
  const placing = useMedia((s) => s.placing)
  const active = useMedia((s) => s.active)

  useEffect(() => {
    if (fileId) void useMedia.getState().load(fileId, password)
  }, [fileId, password])

  const playable = (rows ?? []).filter((r) => r.kind === 'video' || r.kind === 'audio')
  const other = (rows ?? []).filter((r) => r.kind !== 'video' && r.kind !== 'audio')
  const go = (r: MediaRow, play: boolean) => {
    const s = useViewer.getState()
    if (play && s.mode !== 'select' && s.mode !== 'hand') s.setMode('select')
    s.scrollToPage(r.page, r.rect)
    if (play) useMedia.getState().activate(r.xref, true)
  }

  return (
    <div className="flex min-h-full flex-col text-sm">
      <PanelTitle title={tr('viewer.mediaLayer.media')} count={playable.length}>
        <button type="button" className={iconBtn} aria-label={tr('viewer.mediaLayer.insertVideoOrSound')} title={tr('viewer.mediaLayer.insertVideoOrSound')} onClick={() => (placing ? useMedia.getState().cancelPlacement() : useMedia.getState().startPlacement())} aria-pressed={placing}>
          <Plus size={15} />
        </button>
      </PanelTitle>
      <BusyBar />
      <DirtyNotice />
      {placing && (
        <div role="status" className="flex items-center gap-2 border-b border-sky-200 bg-sky-50 px-3 py-1.5 text-[11px] text-sky-900 dark:border-sky-900/60 dark:bg-sky-950/40 dark:text-sky-200">
          <Crosshair size={13} className="shrink-0" />
          <span className="flex-1">{tr('viewer.mediaLayer.dragARegionOnA')}</span>
          <button type="button" className={clsx(iconBtn, 'size-6')} aria-label={tr('common.cancel')} onClick={() => useMedia.getState().cancelPlacement()}>
            <X size={12} />
          </button>
        </div>
      )}
      {error ? (
        <PanelError text={tr('viewer.mediaLayer.couldNotReadTheMedia', { error })} onRetry={() => fileId && void useMedia.getState().load(fileId, password, true)} />
      ) : !rows ? (
        <PanelLoading />
      ) : !rows.length ? (
        <PanelEmpty icon={<FileVideo size={18} />} text={tr('viewer.mediaLayer.noVideoOrSoundIn')}>
          <button type="button" className={smallBtn} onClick={() => useMedia.getState().startPlacement()}>
            <Plus size={13} /> {tr('viewer.mediaLayer.insertVideoOrSound')}
          </button>
        </PanelEmpty>
      ) : (
        <ul className="py-1">
          {playable.map((r) => (
            <li key={r.xref} className="group flex items-center gap-1 px-2 hover:bg-neutral-50 dark:hover:bg-neutral-900">
              <span className="ms-1 shrink-0 text-neutral-400" aria-hidden>
                {r.kind === 'audio' ? <Music size={14} /> : <FileVideo size={14} />}
              </span>
              <button type="button" className="min-w-0 flex-1 py-1.5 text-start" onClick={() => go(r, false)} title={tr('viewer.mediaLayer.goToTheMedia')}>
                <span className="block truncate text-xs font-medium">{r.title || r.asset || (r.kind === 'audio' ? tr('viewer.mediaLayer.sound') : tr('viewer.mediaLayer.video'))}</span>
                <span className="block truncate text-[11px] text-neutral-500">
                  p. {r.page} · {r.source === 'url' ? 'streamed' : r.source === 'embedded' ? 'embedded' : 'external'}
                  {r.chapters?.length ? tr('viewer.mediaLayer.lengthChapterValue', { length: r.chapters.length, value: r.chapters.length === 1 ? '' : 's' }) : ''}
                  {r.trim_start || r.trim_end ? tr('viewer.mediaLayer.trimmed') : ''}
                </span>
              </button>
              <button type="button" className={clsx(iconBtn, 'size-6')} aria-label={active[r.xref] ? tr('viewer.mediaLayer.stopTitle', { title: r.title || 'media' }) : tr('viewer.mediaLayer.playTitle', { title: r.title || 'media' })} onClick={() => (active[r.xref] ? useMedia.getState().activate(r.xref, false) : go(r, true))} disabled={!sourceOf(r, fileId ?? '')}>
                {active[r.xref] ? <Square size={12} /> : <Play size={13} />}
              </button>
            </li>
          ))}
          {other.length > 0 && <li className="px-3 pt-2 text-[11px] text-neutral-500">{tr('viewer.mediaLayer.lengthOtherItemSFlash', { length: other.length })}</li>}
        </ul>
      )}
    </div>
  )
}
