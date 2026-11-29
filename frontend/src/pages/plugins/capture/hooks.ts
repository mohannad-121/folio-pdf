import { useEffect, useState } from 'react'

const COMPACT_LANDSCAPE = '(orientation: landscape) and (max-height: 540px)'

/** True on phones held sideways: camera controls move to the sides. */
export function useCompactLandscape(): boolean {
  const [m, setM] = useState(() => typeof window !== 'undefined' && !!window.matchMedia?.(COMPACT_LANDSCAPE).matches)
  useEffect(() => {
    const mq = window.matchMedia?.(COMPACT_LANDSCAPE)
    if (!mq) return
    const on = () => setM(mq.matches)
    mq.addEventListener('change', on)
    return () => mq.removeEventListener('change', on)
  }, [])
  return m
}

/** Lock page scrolling while a full-screen view is open. */
export function useLockBodyScroll(active = true) {
  useEffect(() => {
    if (!active) return
    const prev = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      document.body.style.overflow = prev
    }
  }, [active])
}
