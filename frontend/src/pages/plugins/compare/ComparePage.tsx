/**
 * Compare Files workspace (Acrobat "Compare Files"): choose an old and a new PDF, tune the
 * comparison, then review the result side by side, as an onion-skin overlay or with a swipe
 * divider, with every change listed, filtered and navigable (N / P).
 * Accepts ?old=<file_id>&new=<file_id> to start from files handed over by another page.
 */
import { useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { GitCompareArrows } from 'lucide-react'
import { getFile } from '../../../lib/api'
import { useEntitlement } from '../../../lib/auth'
import { handleGatingError } from '../../../lib/upgrade'
import UpgradeCard from '../../../components/UpgradeCard'
import { toast } from '../../../components/ui'
import { ResultsView } from './ResultsView'
import { SetupPanel, type SetupState } from './SetupPanel'
import { DEFAULT_OPTIONS, errorMessage, inspect, runCompare, type CompareInput, type CompareResult } from './compareApi'
import { translate, useT } from '../../../lib/i18n'

const INITIAL: SetupState = { old: null, new: null, oldPages: 'all', newPages: 'all', mode: 'auto', options: DEFAULT_OPTIONS, regions: [] }

const FILE_ID = /^[0-9a-f]{32}$/i

export default function ComparePage() {
  const t = useT()
  const [setup, setSetup] = useState<SetupState>(INITIAL)
  const [running, setRunning] = useState(false)
  const [progress, setProgress] = useState<{ frac: number; msg: string } | null>(null)
  const [done, setDone] = useState<{ id: number; input: CompareInput; result: CompareResult } | null>(null)
  const [showResults, setShowResults] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const runId = useRef(0)
  const [params, setParams] = useSearchParams()
  const entitlement = useEntitlement('compare-pro')

  useEffect(() => {
    document.title = translate('compare.comparePage.compareFilesFolio')
  }, [])

  // hand-over: /compare?old=<id>&new=<id>
  useEffect(() => {
    const o = params.get('old')
    const n = params.get('new')
    if (!o && !n) return
    const load = async (id: string | null, side: 'old' | 'new') => {
      if (!id || !FILE_ID.test(id)) return
      try {
        const slot = await inspect(await getFile(id))
        if (!slot.encrypted) setSetup((s) => ({ ...s, [side]: slot }))
      } catch {
        toast.error(translate('compare.comparePage.couldNotOpenTheHanded', { side }))
      }
    }
    void load(o, 'old')
    void load(n, 'new')
    params.delete('old')
    params.delete('new')
    setParams(params, { replace: true })
  }, [params, setParams])

  const patch = (p: Partial<SetupState>) => setSetup((s) => ({ ...s, ...p }))

  const run = async () => {
    if (!setup.old || !setup.new) return
    const input: CompareInput = { old: setup.old, new: setup.new, oldPages: setup.oldPages, newPages: setup.newPages, mode: setup.mode, options: setup.options, regions: setup.regions }
    const id = ++runId.current
    setRunning(true)
    setError(null)
    setProgress({ frac: 0, msg: t('common.starting') })
    try {
      const result = await runCompare(input, (frac, msg) => id === runId.current && setProgress({ frac, msg }))
      if (id !== runId.current) return
      setDone({ id, input, result })
      setShowResults(true)
      window.scrollTo({ top: 0 })
    } catch (e) {
      if (id !== runId.current) return
      if (!handleGatingError(e)) {
        setError(errorMessage(e))
        toast.error(t('compare.comparePage.comparisonFailed'), errorMessage(e))
      }
    } finally {
      if (id === runId.current) {
        setRunning(false)
        setProgress(null)
      }
    }
  }

  const cancel = () => {
    runId.current++
    setRunning(false)
    setProgress(null)
  }

  return (
    <div className="mx-auto max-w-[110rem] px-4 py-6 sm:py-8">
      {done && showResults ? (
        <ResultsView key={done.id} input={done.input} result={done.result} onEdit={() => setShowResults(false)} />
      ) : (
        <div className="mx-auto max-w-5xl">
          <header className="mb-6 flex flex-wrap items-end justify-between gap-4">
            <div className="min-w-0">
              <div className="text-eyebrow mb-1 text-brand-600 dark:text-brand-300">{t('common.review')}</div>
              <h1 className="flex items-center gap-2 text-2xl font-semibold tracking-tight sm:text-3xl">
                <GitCompareArrows className="text-brand-600 dark:text-brand-300" aria-hidden="true" /> {t('compare.comparePage.compareFiles')}
              </h1>
              <p className="mt-1 max-w-2xl text-sm text-muted">{t('compare.comparePage.findEveryInsertedDeletedAnd')}</p>
            </div>
            {done && (
              <button type="button" className="rounded-lg px-3 py-1.5 text-sm font-medium text-brand-700 hover:bg-surface-2 focus-visible:outline-2 focus-visible:outline-brand-500 dark:text-brand-300" onClick={() => setShowResults(true)}>
                {t('compare.comparePage.backToTheLastResult')}
              </button>
            )}
          </header>
          {!entitlement.allowed && <UpgradeCard tier={entitlement.requiredPlan} toolName="Compare Files" className="mb-5" />}
          {error && (
            <div role="alert" className="mb-5 rounded-xl border border-red-300 bg-red-50 px-4 py-3 text-sm text-red-800 dark:border-red-500/40 dark:bg-red-500/10 dark:text-red-200">
              {error}
            </div>
          )}
          <SetupPanel state={setup} onChange={patch} onRun={() => void run()} running={running} progress={progress} onCancel={cancel} />
        </div>
      )}
    </div>
  )
}
