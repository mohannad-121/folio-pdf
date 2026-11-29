/**
 * Full-screen camera with live page detection (~8 fps in a Web Worker), auto-capture when the
 * detected page is steady for one second, manual shutter, torch and camera switching. Falls back to
 * a file input (capture="environment") when there is no camera or no secure context.
 */
import { useCallback, useEffect, useRef, useState, type ChangeEvent } from 'react'
import clsx from 'clsx'
import { ArrowLeft, Check, Images, LoaderCircle, SwitchCamera, Timer, TimerOff, Zap, ZapOff } from 'lucide-react'
import { detect } from './detector'
import { quadDistance, type Quad } from './detect'
import { useCompactLandscape } from './hooks'
import { translate, useT } from '../../../lib/i18n'

export type CaptureMode = 'doc' | 'card'

export interface CameraProps {
  mode: CaptureMode
  onModeChange?: (m: CaptureMode) => void
  pageCount: number
  lastThumb?: string
  onCapture: (blob: Blob, liveQuad: Quad | null, frameAspect: number) => void
  onImport: (files: File[]) => void
  onDone: () => void
  onClose: () => void
  autoCapture: boolean
  onAutoCaptureChange: (v: boolean) => void
}

type CamState = { kind: 'starting' } | { kind: 'live' } | { kind: 'unavailable'; reason: string }

const FRAME_MS = 125 // ~8 fps detection
const STABLE_MS = 1000
const STABLE_EPS = 0.025
const SIG_W = 16
const SIG_H = 12

interface TorchCapabilities extends MediaTrackCapabilities {
  torch?: boolean
}

function cameraSupport(): string | null {
  if (typeof window === 'undefined') return 'No browser'
  if (!window.isSecureContext) return 'The live camera needs a secure (HTTPS) connection. You can still take or choose photos below.'
  if (!navigator.mediaDevices?.getUserMedia) return 'This browser cannot show a live camera. You can still take or choose photos below.'
  return null
}

function errorText(e: unknown): string {
  const name = e instanceof DOMException ? e.name : ''
  if (name === 'NotAllowedError' || name === 'SecurityError') return translate('capture.camera.cameraAccessWasBlockedAllow')
  if (name === 'NotFoundError' || name === 'OverconstrainedError') return translate('capture.camera.noCameraWasFoundOn')
  if (name === 'NotReadableError') return translate('capture.camera.theCameraIsInUse')
  return translate('capture.camera.theCameraCouldNotBe')
}

export default function Camera(props: CameraProps) {
  const tr = useT()
  const { mode, onModeChange, pageCount, lastThumb, onCapture, onImport, onDone, onClose, autoCapture, onAutoCaptureChange } = props
  const videoRef = useRef<HTMLVideoElement>(null)
  const streamRef = useRef<MediaStream | null>(null)
  const [state, setState] = useState<CamState>(() => {
    const why = cameraSupport()
    return why ? { kind: 'unavailable', reason: why } : { kind: 'starting' }
  })
  const [facing, setFacing] = useState<'environment' | 'user'>('environment')
  const [torch, setTorch] = useState(false)
  const [hasTorch, setHasTorch] = useState(false)
  const [multiCam, setMultiCam] = useState(false)
  const [quad, setQuad] = useState<Quad | null>(null)
  const [dims, setDims] = useState({ w: 1280, h: 720 })
  const dimsRef = useRef(dims)
  const [stableFrac, setStableFrac] = useState(0)
  const [flash, setFlash] = useState(false)
  const [busy, setBusy] = useState(false)
  const compact = useCompactLandscape()
  const fileRef = useRef<HTMLInputElement>(null)
  const cameraFileRef = useRef<HTMLInputElement>(null)

  // live-loop state kept in refs (no re-render per frame)
  const history = useRef<{ t: number; q: Quad }[]>([])
  const armed = useRef(true)
  const sigAtCapture = useRef<Float32Array | null>(null)
  const quadRef = useRef<Quad | null>(null)
  const capturing = useRef(false)

  // ---- start / stop the stream ----
  useEffect(() => {
    if (cameraSupport()) return
    let cancelled = false
    setState({ kind: 'starting' })
    const start = async () => {
      try {
        const stream = await navigator.mediaDevices.getUserMedia({
          audio: false,
          video: {
            facingMode: { ideal: facing },
            width: { ideal: 3840 },
            height: { ideal: 2160 },
            // continuous autofocus where supported
            ...({ focusMode: { ideal: 'continuous' } } as MediaTrackConstraints),
          },
        })
        if (cancelled) {
          stream.getTracks().forEach((t) => t.stop())
          return
        }
        streamRef.current = stream
        const v = videoRef.current
        if (v) {
          v.srcObject = stream
          await v.play().catch(() => undefined)
        }
        const track = stream.getVideoTracks()[0]
        const caps = (track.getCapabilities?.() ?? {}) as TorchCapabilities
        setHasTorch(!!caps.torch)
        setTorch(false)
        const devices = await navigator.mediaDevices.enumerateDevices().catch(() => [])
        setMultiCam(devices.filter((d) => d.kind === 'videoinput').length > 1)
        setState({ kind: 'live' })
      } catch (e) {
        if (!cancelled) setState({ kind: 'unavailable', reason: errorText(e) })
      }
    }
    void start()
    return () => {
      cancelled = true
      streamRef.current?.getTracks().forEach((t) => t.stop())
      streamRef.current = null
    }
  }, [facing])

  // Pause the camera while the app is in the background (saves battery, frees the camera).
  useEffect(() => {
    const onVis = () => {
      const s = streamRef.current
      if (!s) return
      s.getVideoTracks().forEach((t) => (t.enabled = document.visibilityState === 'visible'))
    }
    document.addEventListener('visibilitychange', onVis)
    return () => document.removeEventListener('visibilitychange', onVis)
  }, [])

  const toggleTorch = async () => {
    const track = streamRef.current?.getVideoTracks()[0]
    if (!track) return
    try {
      await track.applyConstraints({ advanced: [{ torch: !torch } as MediaTrackConstraintSet] })
      setTorch(!torch)
    } catch {
      setHasTorch(false)
    }
  }

  // ---- capture ----
  const capture = useCallback(async () => {
    const v = videoRef.current
    if (!v || !v.videoWidth || capturing.current) return
    capturing.current = true
    setBusy(true)
    setFlash(true)
    window.setTimeout(() => setFlash(false), 160)
    navigator.vibrate?.(25)
    try {
      const live = quadRef.current
      const aspect = v.videoWidth / v.videoHeight
      let blob: Blob | null = null
      const track = streamRef.current?.getVideoTracks()[0]
      const IC = (window as unknown as { ImageCapture?: new (t: MediaStreamTrack) => { takePhoto: () => Promise<Blob> } }).ImageCapture
      if (IC && track) {
        // Full sensor resolution where supported (Chrome on Android); the frame grab is the fallback.
        blob = await Promise.race([
          new IC(track).takePhoto().catch(() => null),
          new Promise<null>((r) => window.setTimeout(() => r(null), 2500)),
        ])
      }
      if (!blob) {
        const c = document.createElement('canvas')
        c.width = v.videoWidth
        c.height = v.videoHeight
        c.getContext('2d')!.drawImage(v, 0, 0)
        blob = await new Promise<Blob | null>((r) => c.toBlob(r, 'image/jpeg', 0.92))
      }
      if (blob) onCapture(blob, live, aspect)
    } finally {
      capturing.current = false
      setBusy(false)
      history.current = []
      setStableFrac(0)
    }
  }, [onCapture])

  // ---- detection loop ----
  useEffect(() => {
    if (state.kind !== 'live') return
    const small = document.createElement('canvas')
    const sctx = small.getContext('2d', { willReadFrequently: true })!
    const sig = document.createElement('canvas')
    sig.width = SIG_W
    sig.height = SIG_H
    const sigCtx = sig.getContext('2d', { willReadFrequently: true })!
    let inFlight = false
    let stopped = false

    const signature = (v: HTMLVideoElement) => {
      sigCtx.drawImage(v, 0, 0, SIG_W, SIG_H)
      const d = sigCtx.getImageData(0, 0, SIG_W, SIG_H).data
      const out = new Float32Array(SIG_W * SIG_H)
      for (let i = 0; i < out.length; i++) out[i] = (d[i * 4] + d[i * 4 + 1] + d[i * 4 + 2]) / 3
      return out
    }

    const tick = async () => {
      const v = videoRef.current
      if (stopped || inFlight || !v || v.readyState < 2 || !v.videoWidth || document.visibilityState !== 'visible') return
      inFlight = true
      try {
        if (dimsRef.current.w !== v.videoWidth || dimsRef.current.h !== v.videoHeight) {
          dimsRef.current = { w: v.videoWidth, h: v.videoHeight }
          setDims(dimsRef.current)
        }
        const s = 320 / Math.max(v.videoWidth, v.videoHeight)
        small.width = Math.round(v.videoWidth * s)
        small.height = Math.round(v.videoHeight * s)
        sctx.drawImage(v, 0, 0, small.width, small.height)
        const res = await detect(sctx.getImageData(0, 0, small.width, small.height))
        if (stopped) return
        const q = res.score > 0.35 ? res.quad : null
        quadRef.current = q
        setQuad(q)

        // Auto-capture re-arms once the scene changed (page turned) after the last shot.
        const now = performance.now()
        if (!armed.current) {
          const cur = signature(v)
          const prev = sigAtCapture.current
          let diff = 0
          if (prev) for (let i = 0; i < cur.length; i++) diff += Math.abs(cur[i] - prev[i])
          if (!prev || diff / cur.length > 14) armed.current = true
        }
        if (!q) {
          history.current = []
          setStableFrac(0)
          return
        }
        const h = history.current.filter((e) => now - e.t <= STABLE_MS + 200 && quadDistance(e.q, q) < STABLE_EPS)
        h.push({ t: now, q })
        history.current = h
        const span = now - h[0].t
        const frac = Math.min(1, span / STABLE_MS)
        setStableFrac(autoCapture && armed.current && mode === 'doc' ? frac : 0)
        if (autoCapture && mode === 'doc' && armed.current && frac >= 1 && h.length >= 5) {
          armed.current = false
          sigAtCapture.current = signature(v)
          void capture()
        }
      } finally {
        inFlight = false
      }
    }
    const id = window.setInterval(() => void tick(), FRAME_MS)
    return () => {
      stopped = true
      window.clearInterval(id)
    }
  }, [state.kind, autoCapture, mode, capture])

  const onFiles = (e: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files ?? []).filter((f) => f.type.startsWith('image/') || /\.(jpe?g|png|webp|heic|heif|bmp|gif|tiff?)$/i.test(f.name))
    e.target.value = ''
    if (files.length) onImport(files)
  }

  // keyboard: Space/Enter = shutter (when the shutter button is not focused it still works), Esc = close
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement | null)?.tagName
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || tag === 'BUTTON') return
      if ((e.key === ' ' || e.key === 'Enter') && state.kind === 'live') {
        e.preventDefault()
        void capture()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [capture, state.kind])

  const ctrlBtn =
    'inline-flex size-12 items-center justify-center rounded-full bg-black/45 text-white backdrop-blur transition hover:bg-black/60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-white disabled:opacity-40 [&_svg]:size-6'
  const pts = quad ? quad.map(([x, y]) => `${x * dims.w},${y * dims.h}`).join(' ') : ''
  const R = 34
  const C = 2 * Math.PI * R

  return (
    <div className={clsx('fixed inset-0 z-50 flex bg-black text-white', compact ? 'flex-row' : 'flex-col')}>
      <input ref={fileRef} type="file" accept="image/*" multiple className="hidden" onChange={onFiles} />
      <input ref={cameraFileRef} type="file" accept="image/*" capture="environment" className="hidden" onChange={onFiles} />

      {/* top bar */}
      <div
        className={clsx(
          'z-10 flex items-center justify-between gap-2',
          compact ? 'order-first flex-col py-[max(0.75rem,env(safe-area-inset-top))] pl-[max(0.75rem,env(safe-area-inset-left))] pr-2' : 'px-3 pt-[max(0.75rem,env(safe-area-inset-top))] pb-2',
        )}
      >
        <button type="button" className={ctrlBtn} onClick={onClose} aria-label={tr('capture.camera.closeCamera')}>
          <ArrowLeft aria-hidden="true" />
        </button>
        {onModeChange && (
          <div role="radiogroup" aria-label={tr('capture.camera.whatToScan')} className={clsx('flex rounded-full bg-black/45 p-1 backdrop-blur', compact && 'flex-col')}>
            {(['doc', 'card'] as const).map((m) => (
              <button
                key={m}
                type="button"
                role="radio"
                aria-checked={mode === m}
                onClick={() => onModeChange(m)}
                className={clsx(
                  'min-h-10 rounded-full px-4 text-sm font-semibold transition focus-visible:outline-2 focus-visible:outline-white',
                  mode === m ? 'bg-white text-black' : 'text-white/85 hover:text-white',
                )}
              >
                {m === 'doc' ? tr('common.document') : tr('capture.camera.businessCard')}
              </button>
            ))}
          </div>
        )}
        <div className={clsx('flex gap-2', compact && 'flex-col')}>
          {mode === 'doc' && (
            <button
              type="button"
              className={ctrlBtn}
              onClick={() => onAutoCaptureChange(!autoCapture)}
              aria-pressed={autoCapture}
              aria-label={autoCapture ? tr('capture.camera.autoCaptureOn') : tr('capture.camera.autoCaptureOff')}
              title={autoCapture ? tr('capture.camera.autoCaptureOn') : tr('capture.camera.autoCaptureOff')}
            >
              {autoCapture ? <Timer aria-hidden="true" /> : <TimerOff aria-hidden="true" />}
            </button>
          )}
          {hasTorch && (
            <button type="button" className={ctrlBtn} onClick={() => void toggleTorch()} aria-pressed={torch} aria-label={torch ? tr('capture.camera.torchOn') : tr('capture.camera.torchOff')}>
              {torch ? <Zap aria-hidden="true" /> : <ZapOff aria-hidden="true" />}
            </button>
          )}
          {multiCam && (
            <button type="button" className={ctrlBtn} onClick={() => setFacing((f) => (f === 'environment' ? 'user' : 'environment'))} aria-label={tr('capture.camera.switchCamera')}>
              <SwitchCamera aria-hidden="true" />
            </button>
          )}
        </div>
      </div>

      {/* viewfinder */}
      <div className="relative min-h-0 min-w-0 flex-1 overflow-hidden">
        {state.kind !== 'unavailable' ? (
          <>
            <video ref={videoRef} className="absolute inset-0 size-full object-cover" playsInline muted autoPlay aria-label={tr('capture.camera.cameraPreview')} />
            <svg className="pointer-events-none absolute inset-0 size-full" viewBox={`0 0 ${dims.w} ${dims.h}`} preserveAspectRatio="xMidYMid slice" aria-hidden="true">
              {quad && (
                <polygon
                  points={pts}
                  fill="rgb(53 92 255 / 0.18)"
                  stroke={stableFrac >= 1 ? '#22c55e' : '#7b93ff'}
                  strokeWidth={Math.max(dims.w, dims.h) / 220}
                  strokeLinejoin="round"
                  style={{ transition: 'all 120ms linear' }}
                />
              )}
            </svg>
            {state.kind === 'starting' && (
              <div className="absolute inset-0 grid place-items-center">
                <LoaderCircle className="size-10 animate-spin text-white/80" aria-label={tr('capture.camera.startingCamera')} />
              </div>
            )}
            <p className="pointer-events-none absolute inset-x-0 bottom-3 text-center text-sm font-medium text-white drop-shadow" aria-live="polite">
              {state.kind === 'live' &&
                (mode === 'card'
                  ? tr('capture.camera.fillTheFrameWithThe')
                  : quad
                    ? autoCapture
                      ? tr('capture.camera.holdSteady')
                      : tr('capture.camera.pageFoundTapTheShutter')
                    : tr('capture.camera.pointTheCameraAtA'))}
            </p>
            {flash && <div className="pointer-events-none absolute inset-0 bg-white/70" />}
          </>
        ) : (
          <div className="flex size-full flex-col items-center justify-center gap-4 p-6 text-center">
            <p className="max-w-sm text-base text-white/90">{state.reason}</p>
            <div className="flex flex-wrap justify-center gap-3">
              <button
                type="button"
                className="min-h-12 rounded-xl bg-white px-5 font-semibold text-black focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-white"
                onClick={() => cameraFileRef.current?.click()}
              >
                {tr('capture.camera.takeAPhoto')}
              </button>
              <button
                type="button"
                className="min-h-12 rounded-xl border border-white/40 px-5 font-semibold text-white focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-white"
                onClick={() => fileRef.current?.click()}
              >
                {tr('capture.camera.choosePhotos')}
              </button>
            </div>
          </div>
        )}
      </div>

      {/* bottom bar */}
      <div
        className={clsx(
          'z-10 flex items-center justify-between',
          compact
            ? 'flex-col-reverse py-[max(0.75rem,env(safe-area-inset-top))] pr-[max(0.75rem,env(safe-area-inset-right))] pl-2'
            : 'px-6 pt-3 pb-[max(1.25rem,env(safe-area-inset-bottom))]',
        )}
      >
        <button type="button" className={ctrlBtn} onClick={() => fileRef.current?.click()} aria-label={tr('capture.camera.importPhotos')}>
          <Images aria-hidden="true" />
        </button>

        <button
          type="button"
          onClick={() => void capture()}
          disabled={state.kind !== 'live' || busy}
          aria-label={tr('capture.camera.takePhoto')}
          className="relative grid size-20 place-items-center rounded-full focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-white disabled:opacity-40"
        >
          <svg className="absolute inset-0 size-full -rotate-90" viewBox="0 0 80 80" aria-hidden="true">
            <circle cx="40" cy="40" r={R} fill="none" stroke="white" strokeOpacity="0.9" strokeWidth="5" />
            {stableFrac > 0 && (
              <circle cx="40" cy="40" r={R} fill="none" stroke="#22c55e" strokeWidth="5" strokeDasharray={C} strokeDashoffset={C * (1 - stableFrac)} strokeLinecap="round" />
            )}
          </svg>
          <span className={clsx('block size-14 rounded-full bg-white transition-transform', busy && 'scale-90')} />
        </button>

        {mode === 'doc' ? (
          <button
            type="button"
            onClick={onDone}
            disabled={!pageCount}
            className="relative size-12 overflow-hidden rounded-xl border-2 border-white/80 bg-black/45 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-white disabled:opacity-40"
            aria-label={pageCount ? tr('capture.camera.reviewPagecountPageValue', { pageCount, value: pageCount === 1 ? '' : 's' }) : tr('capture.camera.noPagesYet')}
          >
            {lastThumb ? <img src={lastThumb} alt="" className="size-full object-cover" /> : <Check className="m-auto size-6" aria-hidden="true" />}
            {pageCount > 0 && (
              <span className="absolute -top-0 -right-0 min-w-5 rounded-bl-lg bg-brand-600 px-1 text-xs font-bold leading-5 text-white">{pageCount}</span>
            )}
          </button>
        ) : (
          <span className="size-12" aria-hidden="true" />
        )}
      </div>
    </div>
  )
}
