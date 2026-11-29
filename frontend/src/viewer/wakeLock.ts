/**
 * Keep the screen awake while reading. Uses the Screen Wake Lock API, re-acquiring it when the tab
 * becomes visible again; falls back to a silent looping video (the "NoSleep" trick) on browsers
 * without the API.
 */

interface WakeLockSentinelLike {
  release: () => Promise<void>
  addEventListener?: (type: 'release', cb: () => void) => void
}

export interface WakeLockHandle {
  release: () => void
  /** 'api' | 'video' | 'unsupported' */
  method: 'api' | 'video' | 'unsupported'
}

type Navigator2 = Navigator & { wakeLock?: { request: (type: 'screen') => Promise<WakeLockSentinelLike> } }

export function supportsWakeLock(): boolean {
  return typeof navigator !== 'undefined' && !!(navigator as Navigator2).wakeLock
}

export async function acquireWakeLock(onLost?: () => void): Promise<WakeLockHandle> {
  const nav = navigator as Navigator2
  if (nav.wakeLock) {
    let sentinel: WakeLockSentinelLike | null = null
    let released = false
    const request = async () => {
      if (released || document.visibilityState !== 'visible') return
      try {
        sentinel = await nav.wakeLock!.request('screen')
        sentinel.addEventListener?.('release', () => {
          sentinel = null
          if (!released && document.visibilityState === 'visible') onLost?.()
        })
      } catch {
        // denied (low battery, background tab): retry on the next visibility change
      }
    }
    const onVis = () => void request()
    document.addEventListener('visibilitychange', onVis)
    await request()
    return {
      method: 'api',
      release: () => {
        released = true
        document.removeEventListener('visibilitychange', onVis)
        void sentinel?.release().catch(() => undefined)
        sentinel = null
      },
    }
  }
  // Fallback: play a tiny silent looping video drawn from a canvas. Playing media keeps most
  // mobile browsers from dimming the screen.
  try {
    const canvas = document.createElement('canvas')
    canvas.width = 2
    canvas.height = 2
    const ctx = canvas.getContext('2d')
    const cap = (canvas as HTMLCanvasElement & { captureStream?: (fps?: number) => MediaStream }).captureStream
    if (!ctx || !cap) return { method: 'unsupported', release: () => undefined }
    const video = document.createElement('video')
    video.muted = true
    video.setAttribute('playsinline', '')
    video.loop = true
    video.style.cssText = 'position:fixed;width:1px;height:1px;opacity:0;pointer-events:none;left:-10px;bottom:0'
    video.srcObject = cap.call(canvas, 1)
    document.body.appendChild(video)
    let frame = 0
    const timer = window.setInterval(() => {
      ctx.fillStyle = frame++ % 2 ? '#000' : '#010101'
      ctx.fillRect(0, 0, 2, 2)
    }, 1000)
    await video.play().catch(() => undefined)
    return {
      method: 'video',
      release: () => {
        window.clearInterval(timer)
        video.pause()
        video.srcObject = null
        video.remove()
      },
    }
  } catch {
    return { method: 'unsupported', release: () => undefined }
  }
}
