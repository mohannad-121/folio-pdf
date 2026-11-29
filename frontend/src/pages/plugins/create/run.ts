import { useState } from 'react'
import { runTool, type ToolResult } from '../../../lib/api'
import type { ToolDef } from '../../../lib/tools'
import { handleGatingError } from '../../../lib/upgrade'
import { toast } from '../../../components/ui'
import { translate, useT } from '../../../lib/i18n'

export type Phase = 'input' | 'running' | 'done'

/** Run state for a create page: posts a body to an endpoint (sync or job) and keeps the result. */
export function useCreateRun(tool: ToolDef) {
  const t = useT()
  const [phase, setPhase] = useState<Phase>('input')
  const [result, setResult] = useState<ToolResult | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [progress, setProgress] = useState<{ frac: number | null; message: string }>({ frac: null, message: '' })
  const [elapsedMs, setElapsedMs] = useState<number | undefined>()

  const run = async (endpoint: string, body: Record<string, unknown>) => {
    setError(null)
    setPhase('running')
    setProgress({ frac: null, message: t('common.starting2') })
    const started = performance.now()
    try {
      const res = await runTool(endpoint, body, (frac, message) => setProgress({ frac, message }))
      setElapsedMs(performance.now() - started)
      setResult(res)
      setPhase('done')
      window.scrollTo({ top: 0, behavior: 'smooth' })
    } catch (e) {
      setPhase('input')
      if (handleGatingError(e)) return
      const msg = e instanceof Error ? e.message : String(e)
      setError(msg)
      toast.error(t('create.run.nameFailed', { name: tool.name }), msg)
    }
  }

  const reset = () => {
    setResult(null)
    setError(null)
    setPhase('input')
  }

  return { phase, result, error, progress, elapsedMs, run, reset, setError }
}

export const PAPER_OPTIONS = [
  { value: 'A4', label: 'A4' },
  { value: 'Letter', get label() { return translate('create.run.usLetter') } },
  { value: 'Legal', get label() { return translate('create.run.usLegal') } },
  { value: 'A3', label: 'A3' },
  { value: 'A5', label: 'A5' },
  { value: 'Tabloid', get label() { return translate('create.run.tabloid') } },
]

/** Paper size in mm (portrait), for previews. */
export const PAPER_MM: Record<string, [number, number]> = {
  A4: [210, 297],
  Letter: [215.9, 279.4],
  Legal: [215.9, 355.6],
  A3: [297, 420],
  A5: [148, 210],
  Tabloid: [279.4, 431.8],
}
