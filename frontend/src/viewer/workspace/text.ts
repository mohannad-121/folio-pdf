/**
 * Workspace strings: `w(key, english, vars)` translates `key` when the locale files have it and
 * falls back to the English text otherwise (the i18n phase adds the keys later).
 */
import { translate, useT, type MessageKey } from '../../lib/i18n'

export type Vars = Record<string, string | number>

function fill(s: string, vars?: Vars): string {
  if (!vars) return s
  return s.replace(/\{(\w+)\}/g, (m, k: string) => (k in vars ? String(vars[k]) : m))
}

export type WFunction = (key: string, english: string, vars?: Vars) => string

export function useW(): WFunction {
  const t = useT()
  return (key, english, vars) => {
    const v = t(key as MessageKey, vars)
    return v === key ? fill(english, vars) : v
  }
}

/** Non-hook variant (event handlers, toasts). */
export const w: WFunction = (key, english, vars) => {
  const v = translate(key as MessageKey, vars)
  return v === key ? fill(english, vars) : v
}
