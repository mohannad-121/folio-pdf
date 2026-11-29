/** Generative summaries with page citations, plus PDF / Word export. */
import { Fragment, useState, type ReactNode } from 'react'
import { useNavigate } from 'react-router-dom'
import { Download, FileText, ListChecks } from 'lucide-react'
import { Button, Segmented, toast } from '../../../components/ui'
import { downloadUrl } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { errorText, summarize, viewerHref, type SummaryKind, type SummaryResult } from './aiClient'
import { ErrorNote, inputCls, labelCls, LanguageSelect } from './ui'

const KINDS: { value: SummaryKind; label: string; hint: string }[] = [
  { value: 'generative', label: 'Generative summary', hint: 'Overview, section summaries, outline and key insights' },
  { value: 'overview', label: 'Overview', hint: 'What the document is and its main points' },
  { value: 'executive', label: 'Executive summary', hint: 'Findings, decisions and risks for decision makers' },
  { value: 'bullets', label: 'Key points', hint: 'The most important points as a list' },
  { value: 'obligations-dates', label: 'Contract: obligations & dates', hint: 'Parties, deadlines, payment, termination, penalties' },
  { value: 'meeting', label: 'Meeting notes', hint: 'Decisions, action items with owners, discussion' },
  { value: 'custom', label: 'Custom', hint: 'Describe exactly what you need' },
]

export default function SummaryTab({ fileId }: { fileId: string }) {
  const navigate = useNavigate()
  const [kind, setKind] = useState<SummaryKind>('generative')
  const [length, setLength] = useState<'short' | 'medium' | 'long'>('medium')
  const [language, setLanguage] = useState('')
  const [prompt, setPrompt] = useState('')
  const [busy, setBusy] = useState<string | null>(null)
  const [result, setResult] = useState<SummaryResult | null>(null)
  const [error, setError] = useState<string | null>(null)

  const run = async (format: 'json' | 'pdf' | 'docx') => {
    setBusy(format)
    setError(null)
    try {
      const r = await summarize({ file_id: fileId, kind, length, language: language || null, prompt: kind === 'custom' ? prompt : undefined, format })
      setResult(r)
      if (format !== 'json' && r.outputs[0]) window.location.assign(downloadUrl(r.outputs[0]))
    } catch (e) {
      if (!handleGatingError(e)) setError(errorText(e))
    } finally {
      setBusy(null)
    }
  }

  const pages = (p: number[]) =>
    p.length ? (
      <span className="ms-1 inline-flex flex-wrap gap-0.5">
        {p.map((n) => (
          <button key={n} type="button" onClick={() => navigate(viewerHref(fileId, n))} className="rounded bg-brand-50 px-1 text-[11px] font-semibold text-brand-700 hover:bg-brand-100 dark:bg-brand-500/15 dark:text-brand-300" aria-label={`Open page ${n}`}>
            p.{n}
          </button>
        ))}
      </span>
    ) : null

  const s = result?.summary
  const section = (title: string, children: ReactNode) => (
    <section className="space-y-2">
      <h3 className="text-sm font-semibold">{title}</h3>
      {children}
    </section>
  )

  return (
    <div className="grid gap-6 lg:grid-cols-[18rem_1fr]">
      <div className="space-y-4">
        <fieldset>
          <legend className={labelCls}>Kind</legend>
          <div className="space-y-1">
            {KINDS.map((k) => (
              <label key={k.value} className="flex cursor-pointer items-start gap-2 rounded-lg p-2 hover:bg-surface-2 has-[:checked]:bg-brand-50/70 dark:has-[:checked]:bg-brand-500/10">
                <input type="radio" name="summary-kind" value={k.value} checked={kind === k.value} onChange={() => setKind(k.value)} className="mt-1" />
                <span>
                  <span className="block text-sm font-medium">{k.label}</span>
                  <span className="block text-xs text-muted">{k.hint}</span>
                </span>
              </label>
            ))}
          </div>
        </fieldset>
        {kind === 'custom' && (
          <label className="block">
            <span className={labelCls}>Instructions</span>
            <textarea value={prompt} onChange={(e) => setPrompt(e.target.value)} rows={4} maxLength={4000} className={inputCls} placeholder="e.g. Summarize the methodology and list every limitation the authors mention" />
          </label>
        )}
        <div>
          <span className={labelCls}>Length</span>
          <Segmented value={length} onChange={setLength} block size="sm" aria-label="Length" options={[{ value: 'short', label: 'Short' }, { value: 'medium', label: 'Medium' }, { value: 'long', label: 'Long' }]} />
        </div>
        <LanguageSelect value={language} onChange={setLanguage} />
        <Button block leftIcon={<ListChecks />} onClick={() => void run('json')} loading={busy === 'json'} disabled={busy !== null || (kind === 'custom' && !prompt.trim())}>
          Summarize
        </Button>
        <div className="flex gap-2">
          <Button size="sm" variant="secondary" block leftIcon={<Download />} onClick={() => void run('pdf')} loading={busy === 'pdf'} disabled={busy !== null}>
            PDF
          </Button>
          <Button size="sm" variant="secondary" block leftIcon={<FileText />} onClick={() => void run('docx')} loading={busy === 'docx'} disabled={busy !== null}>
            Word
          </Button>
        </div>
      </div>

      <div className="min-w-0 space-y-5">
        {error && <ErrorNote>{error}</ErrorNote>}
        {!s && !error && <p className="text-sm text-muted">{busy ? 'Reading the whole document… this can take a minute for long files.' : 'Choose a kind of summary and press Summarize.'}</p>}
        {s && (
          <>
            {s.title && <h2 className="text-lg font-semibold">{s.title}</h2>}
            {result?.retrieval && <p className="text-xs text-muted">{result.retrieval.note}</p>}
            {s.overview && section('Overview', <p className="text-sm leading-relaxed">{s.overview}{pages(s.overview_pages)}</p>)}
            {s.sections.length > 0 &&
              section(
                'Sections',
                <ul className="space-y-2">
                  {s.sections.map((x, i) => (
                    <li key={i} className="text-sm">
                      <span className="font-medium">{x.title}</span>
                      {pages(x.pages)}
                      <p className="text-muted">{x.summary}</p>
                    </li>
                  ))}
                </ul>,
              )}
            {(['bullets', 'key_insights', 'payment_terms', 'termination', 'penalties', 'decisions', 'discussion'] as const).map((k) =>
              s[k].length ? (
                <Fragment key={k}>
                  {section(
                    { bullets: 'Key points', key_insights: 'Key insights', payment_terms: 'Payment terms', termination: 'Termination', penalties: 'Penalties', decisions: 'Decisions', discussion: 'Key discussion' }[k],
                    <ul className="list-disc space-y-1 ps-5 text-sm">
                      {s[k].map((x, i) => (
                        <li key={i}>
                          {x.text}
                          {pages(x.pages)}
                        </li>
                      ))}
                    </ul>,
                  )}
                </Fragment>
              ) : null,
            )}
            {s.parties.length > 0 && section('Parties', <Table head={['Party', 'Role', '']} rows={s.parties.map((p) => [p.name, p.role, pages(p.pages)])} />)}
            {s.dates.length > 0 && section('Dates & deadlines', <Table head={['Date', 'What', '']} rows={s.dates.map((p) => [p.date, p.description, pages(p.pages)])} />)}
            {s.obligations.length > 0 && section('Obligations', <Table head={['Party', 'Obligation', 'Due', '']} rows={s.obligations.map((p) => [p.party, p.obligation, p.due, pages(p.pages)])} />)}
            {s.action_items.length > 0 && section('Action items', <Table head={['Task', 'Owner', 'Due', '']} rows={s.action_items.map((p) => [p.task, p.owner, p.due, pages(p.pages)])} />)}
            {s.outline.length > 0 &&
              section(
                'Outline',
                <ul className="space-y-0.5 text-sm">
                  {s.outline.map((o, i) => (
                    <li key={i} style={{ paddingInlineStart: `${(o.level - 1) * 16}px` }}>
                      {o.page ? (
                        <button type="button" className="text-start hover:underline" onClick={() => navigate(viewerHref(fileId, o.page!))}>
                          {o.title} <span className="text-xs text-muted">p.{o.page}</span>
                        </button>
                      ) : (
                        o.title
                      )}
                    </li>
                  ))}
                </ul>,
              )}
            <div className="flex gap-2">
              <Button
                size="sm"
                variant="ghost"
                onClick={() => {
                  const text = [s.title, s.overview, ...s.bullets.map((b) => `• ${b.text}`), ...s.key_insights.map((b) => `• ${b.text}`)].filter(Boolean).join('\n')
                  void navigator.clipboard.writeText(text).then(() => toast.success('Copied'))
                }}
              >
                Copy text
              </Button>
            </div>
          </>
        )}
      </div>
    </div>
  )
}

function Table({ head, rows }: { head: string[]; rows: ReactNode[][] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-sm">
        <thead>
          <tr>
            {head.map((h, i) => (
              <th key={i} scope="col" className="border-b border-border px-2 py-1 text-left text-xs font-semibold text-muted">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="align-top">
              {r.map((c, j) => (
                <td key={j} className="border-b border-border px-2 py-1.5">
                  {c}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
