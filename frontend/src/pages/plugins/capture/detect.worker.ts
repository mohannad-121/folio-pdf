/**
 * Web Worker running the edge detector off the main thread.
 * In:  { id, width, height, data: ArrayBuffer (RGBA) }   Out: { id, quad, score, ms }
 */
import { detectQuad } from './detect'

interface DetectMessage {
  id: number
  width: number
  height: number
  data: ArrayBuffer
}

const scope = self as unknown as {
  onmessage: ((e: MessageEvent<DetectMessage>) => void) | null
  postMessage: (msg: unknown) => void
}

scope.onmessage = (e) => {
  const { id, width, height, data } = e.data
  const t0 = performance.now()
  try {
    const r = detectQuad(new Uint8ClampedArray(data), width, height)
    scope.postMessage({ id, quad: r.quad, score: r.score, ms: performance.now() - t0 })
  } catch {
    scope.postMessage({ id, quad: null, score: 0, ms: performance.now() - t0 })
  }
}
