/**
 * Natural-language actions (plan -> confirm -> run) on one document or several, and AI redaction
 * suggestions. A "redact what I describe" step is reviewed here (matches found by /redact-suggest)
 * before it runs as a /api/security/redact step.
 */
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { EyeOff, Wand } from 'lucide-react'
import { Button, toast } from '../../../components/ui'
import { downloadUrl, runTool, type ToolResult } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { PlanPreview } from './AssistantPanel'
import { errorText, executeActions, planActions, redactSuggest, viewerHref, type ExecuteResult, type Plan, type RedactCandidate } from './aiClient'
import { ErrorNote, inputCls, labelCls } from './ui'
import { useT } from '../../../lib/i18n'

const EXAMPLES = [
  'Rotate pages 2 and 3 to landscape and compress the file',
  'Replace "ACME Corp" with "Acme Inc." everywhere',
  'Delete the last page and convert to Word',
  'Highlight every mention of "deadline" in yellow',
  'Redact all email addresses and phone numbers',
  'Protect this PDF with a password',
  'Add "Page {n} of {total}" at the bottom right and a DRAFT watermark',
  'Make every "Total" bold and red',
  'Redact the names of all employees',
]

export default function ActionsTab({ fileId, fileIds, onOutput }: { fileId: string; fileIds?: string[]; onOutput?: (fileId: string) => void }) {
  const t = useT()
  const targets = fileIds && fileIds.length > 1 ? fileIds : [fileId]
  const navigate = useNavigate()
  const [instruction, setInstruction] = useState('')
  const [plan, setPlan] = useState<Plan | null>(null)
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<ExecuteResult | null>(null)
  const [error, setError] = useState<string | null>(null)

  const doPlan = async () => {
    setBusy(true)
    setError(null)
    setResult(null)
    try {
      setPlan(await planActions(targets, instruction))
    } catch (e) {
      if (!handleGatingError(e)) setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  const run = async () => {
    if (!plan) return
    if (plan.steps.some((s) => s.intent === 'share_document')) window.dispatchEvent(new CustomEvent('folio:open-share', { detail: { fileId } }))
    setBusy(true)
    try {
      const r = await executeActions(targets, plan.steps)
      setResult(r)
      setPlan(null)
      if (r.outputs[0]) onOutput?.(r.outputs[0].file_id)
      if (r.suggestions.some((s) => s.action === 'open-share-dialog') && !r.outputs.length) toast.info(t('ai.actionsTab.openTheDocumentInThe'))
    } catch (e) {
      if (!handleGatingError(e)) setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="grid gap-8 lg:grid-cols-2">
      <section className="space-y-3">
        <h2 className="text-base font-semibold">{t('ai.actionsTab.tellFolioWhatToDo')}</h2>
        <p className="text-sm text-muted">
          {t('ai.actionsTab.theAssistantProposesTheSteps')}
          {targets.length > 1 && t('ai.actionsTab.theStepsRunOnEach', { length: targets.length })}
        </p>
        <textarea value={instruction} onChange={(e) => setInstruction(e.target.value)} rows={3} maxLength={2000} className={inputCls} placeholder={t('ai.actionsTab.eGRemovePages4')} aria-label={t('common.instruction')} />
        <div className="flex flex-wrap gap-1.5">
          {EXAMPLES.map((x) => (
            <button key={x} type="button" onClick={() => setInstruction(x)} className="rounded-full border border-border px-2.5 py-1 text-xs text-muted hover:bg-surface-2 hover:text-fg">
              {x}
            </button>
          ))}
        </div>
        <Button leftIcon={<Wand />} onClick={() => void doPlan()} loading={busy && !plan} disabled={!instruction.trim()}>
          {t('ai.actionsTab.planSteps')}
        </Button>
        {error && <ErrorNote>{error}</ErrorNote>}
        {plan && <PlanPreview plan={plan} fileId={fileId} onChange={setPlan} onConfirm={() => void run()} onCancel={() => setPlan(null)} busy={busy} />}
        {result && (
          <div className="space-y-2 rounded-xl border border-border p-3 text-sm">
            <p className="font-medium">{t('ai.actionsTab.result')} {result.data.status ?? 'done'}</p>
            {result.data.steps?.map((s) => (
              <p key={s.index} className="text-xs text-muted">
                {s.index}. {s.step}: {s.status}
                {s.error ? ` (${s.error})` : ''}
              </p>
            ))}
            {result.outputs.map((o) => (
              <p key={o.file_id}>
                <a className="text-brand-700 underline dark:text-brand-300" href={downloadUrl(o)}>
                  {t('ai.actionsTab.downloadName', { name: o.name })}
                </a>
                {o.name.toLowerCase().endsWith('.pdf') && (
                  <>
                    {' · '}
                    <button type="button" className="text-brand-700 underline dark:text-brand-300" onClick={() => navigate(`/view/${o.file_id}`)}>
                      {t('common.open')}
                    </button>
                  </>
                )}
              </p>
            ))}
            {result.warnings.map((w) => (
              <p key={w} className="text-xs text-amber-700 dark:text-amber-400">{w}</p>
            ))}
          </div>
        )}
      </section>
      <RedactSuggest fileId={fileId} />
    </div>
  )
}

function RedactSuggest({ fileId }: { fileId: string }) {
  const t = useT()
  const navigate = useNavigate()
  const [instruction, setInstruction] = useState('All personal names, home addresses and bank details')
  const [busy, setBusy] = useState(false)
  const [items, setItems] = useState<RedactCandidate[] | null>(null)
  const [chosen, setChosen] = useState<Set<number>>(new Set())
  const [result, setResult] = useState<ToolResult | null>(null)
  const [error, setError] = useState<string | null>(null)

  const find = async () => {
    setBusy(true)
    setError(null)
    setResult(null)
    try {
      const r = await redactSuggest(fileId, instruction)
      setItems(r.candidates)
      setChosen(new Set(r.candidates.map((c) => c.id)))
    } catch (e) {
      if (!handleGatingError(e)) setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  const apply = async () => {
    if (!items) return
    const byPage = new Map<number, number[][]>()
    for (const c of items) if (chosen.has(c.id)) byPage.set(c.page, [...(byPage.get(c.page) ?? []), ...c.rects])
    setBusy(true)
    try {
      const r = await runTool('/api/security/redact', { file_id: fileId, regions: [...byPage].map(([page, rects]) => ({ page, rects })) })
      setResult(r)
    } catch (e) {
      if (!handleGatingError(e)) setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="space-y-3">
      <h2 className="text-base font-semibold">{t('ai.actionsTab.findWhatToRedact')}</h2>
      <p className="text-sm text-muted">{t('ai.actionsTab.describeSensitiveContentInPlain')}</p>
      <label className="block">
        <span className={labelCls}>{t('common.redact')}</span>
        <input value={instruction} onChange={(e) => setInstruction(e.target.value)} maxLength={2000} className={inputCls} />
      </label>
      <Button variant="secondary" leftIcon={<EyeOff />} onClick={() => void find()} loading={busy && !items} disabled={!instruction.trim()}>
        {t('ai.actionsTab.findMatches')}
      </Button>
      {error && <ErrorNote>{error}</ErrorNote>}
      {items && items.length === 0 && <p className="text-sm text-muted">{t('ai.actionsTab.nothingMatchingWasFound')}</p>}
      {items && items.length > 0 && (
        <>
          <ul className="max-h-80 space-y-1 overflow-y-auto rounded-xl border border-border p-2">
            {items.map((c) => (
              <li key={c.id} className="flex items-start gap-2 rounded-lg p-1.5 hover:bg-surface-2">
                <input
                  type="checkbox"
                  className="mt-1"
                  checked={chosen.has(c.id)}
                  aria-label={t('ai.actionsTab.redactTextOnPagePage', { text: c.text, page: c.page })}
                  onChange={(e) => {
                    const n = new Set(chosen)
                    if (e.target.checked) n.add(c.id)
                    else n.delete(c.id)
                    setChosen(n)
                  }}
                />
                <span className="min-w-0 flex-1 text-sm">
                  <span className="font-medium">“{c.text}”</span>
                  <span className="block text-xs text-muted">{c.reason}</span>
                </span>
                <button type="button" className="text-xs text-brand-700 hover:underline dark:text-brand-300" onClick={() => navigate(viewerHref(fileId, c.page, c.text))}>
                  p.{c.page}
                </button>
              </li>
            ))}
          </ul>
          <Button variant="danger" onClick={() => void apply()} loading={busy} disabled={chosen.size === 0}>
            {t('ai.actionsTab.redactSizeMatch', { size: chosen.size })}{chosen.size === 1 ? '' : 'es'}
          </Button>
        </>
      )}
      {result?.outputs.map((o) => (
        <p key={o.file_id} className="text-sm">
          <a className="text-brand-700 underline dark:text-brand-300" href={downloadUrl(o)}>
            {t('ai.actionsTab.downloadName', { name: o.name })}
          </a>
        </p>
      ))}
    </section>
  )
}
