/**
 * Shared pieces for the AI pages: status hook, setup screen, safe Markdown renderer with inline
 * citation chips, error notes.
 */
import { Fragment, useEffect, useState, type ReactNode } from 'react'
import { KeyRound, Quote, Sparkles } from 'lucide-react'
import clsx from 'clsx'
import { Card } from '../../../components/ui'
import { getStatus, type AiStatus, type Citation, type Segment } from './aiClient'
import { useT } from '../../../lib/i18n'
import { useAuth } from '../../../lib/auth'

// ---- status --------------------------------------------------------------------------------------

let cached: AiStatus | null = null

export function useAiStatus(): { status: AiStatus | null; error: string | null; reload: () => void } {
  const [status, setStatus] = useState<AiStatus | null>(cached)
  const [error, setError] = useState<string | null>(null)
  const [tick, setTick] = useState(0)
  useEffect(() => {
    let live = true
    getStatus()
      .then((s) => {
        cached = s
        if (live) {
          setStatus(s)
          setError(null)
        }
      })
      .catch((e: unknown) => live && setError(e instanceof Error ? e.message : String(e)))
    return () => {
      live = false
    }
  }, [tick])
  return { status, error, reload: () => setTick((n) => n + 1) }
}

export function SetupScreen({ status }: { status: AiStatus | null }) {
  const t = useT()
  // The hosted website (accounts on): visitors cannot configure the server, so no setup steps.
  const hosted = useAuth((s) => !!(s.accountsEnabled ?? s.me?.accounts_enabled))
  if (hosted)
    return (
      <Card className="mx-auto max-w-2xl">
        <div className="flex items-start gap-4">
          <span className="grid size-12 shrink-0 place-items-center rounded-2xl bg-brand-50 text-brand-700 dark:bg-brand-500/15 dark:text-brand-300">
            <Sparkles size={22} aria-hidden="true" />
          </span>
          <div className="min-w-0 space-y-2 text-sm">
            <h2 className="text-lg font-semibold">{t('ai.ui.comingSoon')}</h2>
            <p className="text-muted">{t('ai.ui.comingSoonBody')}</p>
          </div>
        </div>
      </Card>
    )
  return (
    <Card className="mx-auto max-w-2xl">
      <div className="flex items-start gap-4">
        <span className="grid size-12 shrink-0 place-items-center rounded-2xl bg-brand-50 text-brand-700 dark:bg-brand-500/15 dark:text-brand-300">
          <KeyRound size={22} aria-hidden="true" />
        </span>
        <div className="min-w-0 space-y-3 text-sm">
          <h2 className="text-lg font-semibold">{t('ai.ui.setUpAiOnThis')}</h2>
          <p className="text-muted">
            {t('ai.ui.aiFeaturesAreOptionalAnd')}
          </p>
          <div>
            <h3 className="font-medium">{t('ai.ui.claudeRecommended')}</h3>
            <p className="text-muted">{t('ai.ui.addYourAnthropicApiKey')} <code className="rounded bg-surface-2 px-1">backend/.env</code>{t('ai.ui.andRestartFolio')}</p>
            <pre className="mt-2 overflow-x-auto rounded-lg bg-surface-2 p-3 text-xs">{`ANTHROPIC_API_KEY=sk-ant-...
# optional
FOLIO_AI_MODEL=claude-opus-5-5
FOLIO_AI_MONTHLY_TOKENS_MAX=-1   # unlimited on a self-hosted server`}</pre>
          </div>
          <div>
            <h3 className="font-medium">{t('ai.ui.fullyOfflineWithOllama')}</h3>
            <p className="text-muted">{t('ai.ui.install')} <a className="text-brand-600 underline dark:text-brand-400" href="https://ollama.com" target="_blank" rel="noreferrer">Ollama</a>{t('ai.ui.pullAModelAndPoint')}</p>
            <pre className="mt-2 overflow-x-auto rounded-lg bg-surface-2 p-3 text-xs">{`ollama pull llama3.1
FOLIO_AI_PROVIDER=ollama
FOLIO_OLLAMA_URL=http://127.0.0.1:11434
FOLIO_OLLAMA_MODEL=llama3.1`}</pre>
          </div>
          {status?.setup && <p className="text-xs text-muted">{status.setup}</p>}
        </div>
      </div>
    </Card>
  )
}

export function ErrorNote({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <p role="alert" className={clsx('rounded-xl bg-red-50 p-3 text-sm text-red-700 ring-1 ring-inset ring-red-200 dark:bg-red-500/10 dark:text-red-300 dark:ring-red-500/30', className)}>
      {children}
    </p>
  )
}

export function Notice({ children }: { children: ReactNode }) {
  return <p className="rounded-xl bg-amber-50 p-3 text-xs text-amber-800 ring-1 ring-inset ring-amber-200 dark:bg-amber-500/10 dark:text-amber-300 dark:ring-amber-500/30">{children}</p>
}

export function AiBadge() {
  const t = useT()
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-brand-50 px-2 py-0.5 text-[11px] font-medium text-brand-700 dark:bg-brand-500/15 dark:text-brand-300">
      <Sparkles size={11} aria-hidden="true" /> {t('ai.ui.ai')}
    </span>
  )
}

// ---- markdown ------------------------------------------------------------------------------------

const MARK = /\[\[c:([\d,]+)\]\]/g

type ChipRenderer = (indexes: number[], key: string) => ReactNode

function inline(text: string, chip: ChipRenderer | undefined, keyBase: string): ReactNode[] {
  const out: ReactNode[] = []
  // tokens: citation markers, `code`, **bold**, *italic*
  const re = /(\[\[c:[\d,]+\]\])|(`[^`]+`)|(\*\*[^*]+\*\*)|(\*[^*\s][^*]*\*)/g
  let last = 0
  let m: RegExpExecArray | null
  let i = 0
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index))
    const tok = m[0]
    const key = `${keyBase}-${i++}`
    if (m[1]) {
      const idx = tok.slice(4, -2).split(',').map(Number)
      if (chip) out.push(chip(idx, key))
    } else if (m[2]) out.push(<code key={key} className="rounded bg-surface-2 px-1 text-[0.9em]">{tok.slice(1, -1)}</code>)
    else if (m[3]) out.push(<strong key={key}>{inline(tok.slice(2, -2), chip, key)}</strong>)
    else out.push(<em key={key}>{inline(tok.slice(1, -1), chip, key)}</em>)
    last = m.index + tok.length
  }
  if (last < text.length) out.push(text.slice(last))
  return out
}

/** Minimal, safe Markdown (no HTML): headings, lists, tables, code blocks, paragraphs, emphasis. */
export function Markdown({ text, chip, className }: { text: string; chip?: ChipRenderer; className?: string }) {
  const lines = text.replace(/\r/g, '').split('\n')
  const blocks: ReactNode[] = []
  let i = 0
  let k = 0
  while (i < lines.length) {
    const line = lines[i]
    const key = `b${k++}`
    if (/^```/.test(line)) {
      const body: string[] = []
      i++
      while (i < lines.length && !/^```/.test(lines[i])) body.push(lines[i++])
      i++
      blocks.push(<pre key={key} className="overflow-x-auto rounded-lg bg-surface-2 p-3 text-xs">{body.join('\n')}</pre>)
      continue
    }
    const h = /^(#{1,4})\s+(.*)$/.exec(line)
    if (h) {
      const cls = h[1].length <= 2 ? 'text-base font-semibold' : 'text-sm font-semibold'
      blocks.push(<p key={key} className={clsx(cls, 'mt-2')}>{inline(h[2], chip, key)}</p>)
      i++
      continue
    }
    if (/^\s*\|.*\|\s*$/.test(line) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
      const cells = (l: string) => l.trim().replace(/^\||\|$/g, '').split(/(?<!\\)\|/).map((c) => c.trim().replace(/\\\|/g, '|'))
      const head = cells(line)
      const rows: string[][] = []
      i += 2
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) rows.push(cells(lines[i++]))
      blocks.push(
        <div key={key} className="overflow-x-auto">
          <table className="w-full border-collapse text-xs">
            <thead>
              <tr>{head.map((c, j) => <th key={j} scope="col" className="border border-border bg-surface-2 px-2 py-1 text-left font-semibold">{inline(c, chip, `${key}h${j}`)}</th>)}</tr>
            </thead>
            <tbody>
              {rows.map((r, ri) => (
                <tr key={ri}>{r.map((c, j) => <td key={j} className="border border-border px-2 py-1 align-top">{inline(c, chip, `${key}r${ri}c${j}`)}</td>)}</tr>
              ))}
            </tbody>
          </table>
        </div>,
      )
      continue
    }
    if (/^\s*([-*•]|\d+[.)])\s+/.test(line)) {
      const ordered = /^\s*\d+[.)]/.test(line)
      const items: string[] = []
      while (i < lines.length && /^\s*([-*•]|\d+[.)])\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*([-*•]|\d+[.)])\s+/, ''))
        i++
      }
      const List = ordered ? 'ol' : 'ul'
      blocks.push(
        <List key={key} className={clsx('space-y-1 ps-5', ordered ? 'list-decimal' : 'list-disc')}>
          {items.map((it, j) => <li key={j}>{inline(it, chip, `${key}-${j}`)}</li>)}
        </List>,
      )
      continue
    }
    if (!line.trim()) {
      i++
      continue
    }
    const para: string[] = []
    while (i < lines.length && lines[i].trim() && !/^(#{1,4}\s|```|\s*([-*•]|\d+[.)])\s+|\s*\|)/.test(lines[i])) para.push(lines[i++])
    if (!para.length) para.push(lines[i++])
    blocks.push(<p key={key}>{inline(para.join(' '), chip, key)}</p>)
  }
  return <div className={clsx('space-y-2 break-words text-sm leading-relaxed', className)}>{blocks.map((b, j) => <Fragment key={j}>{b}</Fragment>)}</div>
}

/** Answer text with citation markers inserted after each cited segment. */
export function withMarkers(segments: Segment[] | null | undefined, fallback: string): string {
  if (!segments || !segments.length) return fallback
  return segments.map((s) => (s.citations.length ? `${s.text}[[c:${s.citations.join(',')}]]` : s.text)).join('')
}

export function stripMarkers(text: string): string {
  return text.replace(MARK, '')
}

export function CitationChip({ citation, onOpen, label }: { citation: Citation; onOpen: (c: Citation) => void; label?: string }) {
  const t = useT()
  return (
    <button
      type="button"
      onClick={() => onOpen(citation)}
      title={t('ai.ui.documentPagePageValue', { document: citation.document, page: citation.page, value: citation.cited_text ? `\n“${citation.cited_text.slice(0, 240)}”` : '' })}
      className="mx-0.5 inline-flex h-5 items-center gap-0.5 rounded-md bg-brand-50 px-1.5 align-middle text-[11px] font-semibold text-brand-700 ring-1 ring-inset ring-brand-200 hover:bg-brand-100 focus-visible:outline-2 focus-visible:outline-brand-500 dark:bg-brand-500/15 dark:text-brand-300 dark:ring-brand-500/30"
      aria-label={t('ai.ui.openSourceDocumentPagePage', { document: citation.document, page: citation.page })}
    >
      {label ?? `p.${citation.page}`}
    </button>
  )
}

export function CitationList({ citations, onOpen }: { citations: Citation[]; onOpen: (c: Citation) => void }) {
  const t = useT()
  if (!citations.length) return null
  return (
    <details className="mt-2 text-xs">
      <summary className="cursor-pointer select-none text-muted hover:text-fg">
        {t('ai.ui.lengthSourceValue', { length: citations.length, value: citations.length === 1 ? '' : 's' })}
      </summary>
      <ul className="mt-2 space-y-1.5">
        {citations.map((c) => (
          <li key={c.index}>
            <button type="button" onClick={() => onOpen(c)} className="flex w-full items-start gap-2 rounded-lg p-1.5 text-left hover:bg-surface-2">
              <Quote size={12} className="mt-0.5 shrink-0 text-muted" aria-hidden="true" />
              <span className="min-w-0">
                <span className="font-medium">{c.document} · p.{c.page}</span>
                {c.cited_text && <span className="block text-muted line-clamp-2">“{c.cited_text}”</span>}
              </span>
            </button>
          </li>
        ))}
      </ul>
    </details>
  )
}

export const LANGUAGE_OPTIONS = ['', 'English', 'Arabic', 'Chinese', 'French', 'German', 'Hindi', 'Italian', 'Japanese', 'Korean', 'Portuguese', 'Russian', 'Spanish', 'Turkish']

export function LanguageSelect({ value, onChange, label = 'Language', allowAuto = true, id }: { value: string; onChange: (v: string) => void; label?: string; allowAuto?: boolean; id?: string }) {
  const t = useT()
  return (
    <label className="block text-sm">
      <span className="mb-1 block text-xs font-medium text-muted">{label}</span>
      <select id={id} value={value} onChange={(e) => onChange(e.target.value)} className="h-9 w-full rounded-lg border border-border-strong bg-surface px-2 text-sm">
        {LANGUAGE_OPTIONS.filter((l) => allowAuto || l).map((l) => (
          <option key={l} value={l}>
            {l || t('ai.ui.sameAsTheDocument')}
          </option>
        ))}
      </select>
    </label>
  )
}

export const inputCls = 'w-full rounded-lg border border-border-strong bg-surface px-3 py-2 text-sm placeholder:text-muted focus-visible:outline-2 focus-visible:outline-brand-500'
export const labelCls = 'mb-1 block text-xs font-medium text-muted'
