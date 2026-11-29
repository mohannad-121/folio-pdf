import { useState } from 'react'
import type { ToolDef } from '../../../lib/tools'
import { runTool, type ToolResult } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { toast } from '../../../components/ui'
import { useT } from '../../../lib/i18n'

export type Phase = 'input' | 'running' | 'done'

/** Run state for a scan page: posts a body (sync or job), tracks progress and keeps the result. */
export function useScanRun(tool: ToolDef) {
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
      toast.error(t('scan.run.nameFailed', { name: tool.name }), msg)
    }
  }

  const reset = () => {
    setResult(null)
    setError(null)
    setPhase('input')
  }

  return { phase, result, error, progress, elapsedMs, run, reset, setError }
}

/** Accept map for scans: PDFs and common image formats. */
export const SCAN_ACCEPT: Record<string, string[]> = {
  'application/pdf': ['.pdf'],
  'image/*': ['.png', '.jpg', '.jpeg', '.webp', '.bmp', '.tif', '.tiff', '.gif'],
}
