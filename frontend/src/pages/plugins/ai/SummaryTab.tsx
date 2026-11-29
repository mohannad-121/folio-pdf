/**
 * Generative summaries with page citations, plus PDF / Word export. Also summarizes meeting
 * transcripts and notes (.vtt, .srt, .txt, .md, .docx): their citations show timestamps instead of
 * pages.
 */
import { Fragment, useRef, useState, type ReactNode } from 'react'
import { useNavigate } from 'react-router-dom'
import { Clock, Download, FileText, ListChecks, Mic, X } from 'lucide-react'
import { Button, Segmented, toast } from '../../../components/ui'
import { downloadUrl, uploadFiles, type FileOut } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { errorText, isTranscriptName, summarize, TRANSCRIPT_EXTS, viewerHref, type SummaryKind, type SummaryResult } from './aiClient'
import { ErrorNote, inputCls, labelCls, LanguageSelect } from './ui'
import { translate, useT } from '../../../lib/i18n'

const KINDS: { value: SummaryKind; label: string; hint: string }[] = [
  { value: 'generative', get label() { return translate('ai.summaryTab.generativeSummary') }, get hint() { return translate('ai.summaryTab.overviewSectionSummariesOutlineAnd') } },
  { value: 'overview', get label() { return translate('common.overview') }, get hint() { return translate('ai.summaryTab.whatTheDocumentIsAnd') } },
  { value: 'executive', get label() { return translate('ai.summaryTab.executiveSummary') }, get hint() { return translate('ai.summaryTab.findingsDecisionsAndRisksFor') } },
  { value: 'bullets', get label() { return translate('ai.summaryTab.keyPoints') }, get hint() { return translate('ai.summaryTab.theMostImportantPointsAs') } },
  { value: 'obligations-dates', get label() { return translate('ai.summaryTab.contractObligationsDates') }, get hint() { return translate('ai.summaryTab.partiesDeadlinesPaymentTerminationPenalties') } },
  { value: 'meeting', get label() { return translate('ai.summaryTab.meetingNotes') }, get hint() { return translate('ai.summaryTab.decisionsActionItemsWithOwners') } },
  { value: 'custom', get label() { return translate('ai.summaryTab.custom') }, get hint() { return translate('ai.summaryTab.describeExactlyWhatYouNeed') } },
]

export default function SummaryTab({ fileId }: { fileId?: string }) {
  const t = useT()
  const navigate = useNavigate()
  const [transcript, setTranscript] = useState<FileOut | null>(null)
  const [uploading, setUploading] = useState(false)
  const picker = useRef<HTMLInputElement>(null)
  const target = transcript?.file_id ?? fileId
  const [kind, setKind] = useState<SummaryKind>('generative')
  const [length, setLength] = useState<'short' | 'medium' | 'long'>('medium')
  const [language, setLanguage] = useState('')
  const [prompt, setPrompt] = useState('')
  const [busy, setBusy] = useState<string | null>(null)
  const [result, setResult] = useState<SummaryResult | null>(null)
  const [error, setError] = useState<string | null>(null)

  const pickTranscript = async (f: File) => {
    if (!isTranscriptName(f.name)) {
      setError(t('ai.summaryTab.chooseATranscriptOrNotes', { TRANSCRIPT_EXTS: TRANSCRIPT_EXTS.join(', ') }))
      return
    }
    setUploading(true)
    setError(null)
    try {
      const [out] = await uploadFiles([f])
      setTranscript(out)
      setResult(null)
      setKind('meeting')
    } catch (e) {
      if (!handleGatingError(e)) setError(errorText(e))
    } finally {
      setUploading(false)
    }
  }

  const run = async (format: 'json' | 'pdf' | 'docx') => {
    if (!target) return
    setBusy(format)
    setError(null)
    try {
      const r = await summarize({ file_id: target, kind, length, language: language || null, prompt: kind === 'custom' ? prompt : undefined, format })
      setResult(r)
      if (format !== 'json' && r.outputs[0]) window.location.assign(downloadUrl(r.outputs[0]))
    } catch (e) {
      if (!handleGatingError(e)) setError(errorText(e))
    } finally {
      setBusy(null)
    }
  }

  const stamps = result?.transcript?.page_timestamps ?? null
  const pages = (p: number[]) =>
    p.length && stamps ? (
      <span className="ms-1 inline-flex flex-wrap gap-0.5">
        {[...new Set(p.map((n) => stamps[String(n)] ?? `part ${n}`))].map((label) => (
          <span key={label} className="inline-flex items-center gap-0.5 rounded bg-brand-50 px-1 text-[11px] font-semibold text-brand-700 tabular dark:bg-brand-500/15 dark:text-brand-300" title={t('ai.summaryTab.whereInTheTranscript')}>
            <Clock size={10} aria-hidden="true" />
            {label}
          </span>
        ))}
      </span>
    ) : p.length && fileId && !transcript ? (
      <span className="ms-1 inline-flex flex-wrap gap-0.5">
        {p.map((n) => (
          <button key={n} type="button" onClick={() => navigate(viewerHref(fileId!, n))} className="rounded bg-brand-50 px-1 text-[11px] font-semibold text-brand-700 hover:bg-brand-100 dark:bg-brand-500/15 dark:text-brand-300" aria-label={t('ai.summaryTab.openPageN', { n })}>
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
        <div className="rounded-xl border border-dashed border-border p-2.5">
          {transcript ? (
            <div className="flex items-center gap-2 text-sm">
              <Mic size={14} className="shrink-0 text-muted" aria-hidden="true" />
              <span className="min-w-0 flex-1 truncate" title={transcript.name}>
                {transcript.name}
              </span>
              <button type="button" onClick={() => (setTranscript(null), setResult(null))} aria-label={t('ai.summaryTab.useTheSelectedPdfInstead')} className="rounded p-0.5 text-muted hover:bg-surface-2 hover:text-fg">
                <X size={14} />
              </button>
            </div>
          ) : (
            <>
              <Button size="xs" variant="ghost" leftIcon={<Mic />} onClick={() => picker.current?.click()} loading={uploading}>
                {t('ai.summaryTab.summarizeATranscriptInstead')}
              </Button>
              <p className="mt-1 text-[11px] text-muted">{t('ai.summaryTab.meetingTranscriptsAndNotesTranscript', { TRANSCRIPT_EXTS: TRANSCRIPT_EXTS.join(', ') })}</p>
            </>
          )}
          <input
            ref={picker}
            type="file"
            className="sr-only"
            accept={TRANSCRIPT_EXTS.join(',') + ',text/vtt,text/plain,text/markdown'}
            aria-label={t('ai.summaryTab.chooseATranscript')}
            onChange={(e) => {
              const f = e.target.files?.[0]
              e.target.value = ''
              if (f) void pickTranscript(f)
            }}
          />
        </div>
        <fieldset>
          <legend className={labelCls}>{t('ai.summaryTab.kind')}</legend>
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
            <span className={labelCls}>{t('ai.summaryTab.instructions')}</span>
            <textarea value={prompt} onChange={(e) => setPrompt(e.target.value)} rows={4} maxLength={4000} className={inputCls} placeholder={t('ai.summaryTab.eGSummarizeTheMethodology')} />
          </label>
        )}
        <div>
          <span className={labelCls}>{t('ai.summaryTab.length')}</span>
          <Segmented value={length} onChange={setLength} block size="sm" aria-label={t('ai.summaryTab.length')} options={[{ value: 'short', label: t('ai.summaryTab.short') }, { value: 'medium', label: t('ai.summaryTab.medium') }, { value: 'long', label: t('ai.summaryTab.long') }]} />
        </div>
        <LanguageSelect value={language} onChange={setLanguage} />
        <Button block leftIcon={<ListChecks />} onClick={() => void run('json')} loading={busy === 'json'} disabled={!target || busy !== null || (kind === 'custom' && !prompt.trim())}>
          {t('ai.summaryTab.summarize')}
        </Button>
        <div className="flex gap-2">
          <Button size="sm" variant="secondary" block leftIcon={<Download />} onClick={() => void run('pdf')} loading={busy === 'pdf'} disabled={!target || busy !== null}>
            PDF
          </Button>
          <Button size="sm" variant="secondary" block leftIcon={<FileText />} onClick={() => void run('docx')} loading={busy === 'docx'} disabled={!target || busy !== null}>
            Word
          </Button>
        </div>
      </div>

      <div className="min-w-0 space-y-5">
        {error && <ErrorNote>{error}</ErrorNote>}
        {!s && !error && <p className="text-sm text-muted">{busy ? t('ai.summaryTab.readingTheWholeDocumentThis') : target ? t('ai.summaryTab.chooseAKindOfSummary') : t('ai.summaryTab.chooseAPdfOrA')}</p>}
        {s && (
          <>
            {s.title && <h2 className="text-lg font-semibold">{s.title}</h2>}
            {result?.retrieval && <p className="text-xs text-muted">{result.retrieval.note}</p>}
            {result?.transcript && <p className="text-xs text-muted">{t('ai.summaryTab.transcriptWithTurnsSpeakerTurns', { turns: result.transcript.turns })}</p>}
            {s.overview && section(t('common.overview'), <p className="text-sm leading-relaxed">{s.overview}{pages(s.overview_pages)}</p>)}
            {s.sections.length > 0 &&
              section(
                t('ai.summaryTab.sections'),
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
            {s.parties.length > 0 && section(t('ai.summaryTab.parties'), <Table head={[t('ai.summaryTab.party'), t('common.role'), '']} rows={s.parties.map((p) => [p.name, p.role, pages(p.pages)])} />)}
            {s.dates.length > 0 && section(t('ai.summaryTab.datesDeadlines'), <Table head={[t('common.date'), t('ai.summaryTab.what'), '']} rows={s.dates.map((p) => [p.date, p.description, pages(p.pages)])} />)}
            {s.obligations.length > 0 && section(t('ai.summaryTab.obligations'), <Table head={[t('ai.summaryTab.party'), t('ai.summaryTab.obligation'), t('ai.summaryTab.due'), '']} rows={s.obligations.map((p) => [p.party, p.obligation, p.due, pages(p.pages)])} />)}
            {s.action_items.length > 0 && section(t('ai.summaryTab.actionItems'), <Table head={[t('ai.summaryTab.task'), t('common.owner'), t('ai.summaryTab.due'), '']} rows={s.action_items.map((p) => [p.task, p.owner, p.due, pages(p.pages)])} />)}
            {s.outline.length > 0 &&
              section(
                t('ai.summaryTab.outline'),
                <ul className="space-y-0.5 text-sm">
                  {s.outline.map((o, i) => (
                    <li key={i} style={{ paddingInlineStart: `${(o.level - 1) * 16}px` }}>
                      {o.page && fileId && !transcript ? (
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
                  void navigator.clipboard.writeText(text).then(() => toast.success(t('common.copied')))
                }}
              >
                {t('ai.summaryTab.copyText')}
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
