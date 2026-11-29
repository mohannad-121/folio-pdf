/** Promise wrapper around the detection Web Worker (falls back to the main thread). */
import { detectQuad, type DetectResult, type Quad } from './detect'

let worker: Worker | null | undefined
let seq = 0
const pending = new Map<number, (r: DetectResult) => void>()

function getWorker(): Worker | null {
  if (worker !== undefined) return worker
  try {
    worker = new Worker(new URL('./detect.worker.ts', import.meta.url), { type: 'module' })
    worker.onmessage = (e: MessageEvent<{ id: number; quad: Quad | null; score: number }>) => {
      const cb = pending.get(e.data.id)
      pending.delete(e.data.id)
      cb?.({ quad: e.data.quad, score: e.data.score })
    }
    worker.onerror = () => {
      for (const cb of pending.values()) cb({ quad: null, score: 0 })
      pending.clear()
      worker?.terminate()
      worker = null
    }
  } catch {
    worker = null
  }
  return worker
}

/** Detect the page in `img` (its buffer is transferred to the worker and becomes unusable). */
export function detect(img: ImageData): Promise<DetectResult> {
  const w = getWorker()
  if (!w) return Promise.resolve(detectQuad(img.data, img.width, img.height))
  const id = ++seq
  return new Promise((resolve) => {
    pending.set(id, resolve)
    w.postMessage({ id, width: img.width, height: img.height, data: img.data.buffer }, [img.data.buffer])
  })
}

/** Detect on any drawable source by first downscaling to ~`size` px on the long side. */
export function detectIn(src: CanvasImageSource, width: number, height: number, size = 360): Promise<DetectResult> {
  const s = Math.min(1, size / Math.max(width, height))
  const c = document.createElement('canvas')
  c.width = Math.max(16, Math.round(width * s))
  c.height = Math.max(16, Math.round(height * s))
  const ctx = c.getContext('2d', { willReadFrequently: true })!
  ctx.drawImage(src, 0, 0, c.width, c.height)
  return detect(ctx.getImageData(0, 0, c.width, c.height))
}
