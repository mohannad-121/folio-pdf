/** AI writing (rewrite / simplify / translate a passage) and whole-document translation. */
import { useState } from 'react'
import { Copy, Languages, PenLine } from 'lucide-react'
import { Button, ProgressBar, Switch, toast } from '../../../components/ui'
import { downloadUrl, runTool, type ToolResult } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { errorText, rewrite, type RewriteMode } from './aiClient'
import { ErrorNote, inputCls, labelCls, LanguageSelect } from './ui'
import { translate as i18nTranslate, useT } from '../../../lib/i18n'

const MODES: { value: RewriteMode; label: string }[] = [
  { value: 'rewrite', get label() { return i18nTranslate('common.rewrite') } },
  { value: 'simplify', get label() { return i18nTranslate('ai.writingTab.simplify') } },
  { value: 'professional', get label() { return i18nTranslate('ai.writingTab.professional') } },
  { value: 'formal', get label() { return i18nTranslate('ai.writingTab.formal') } },
  { value: 'casual', get label() { return i18nTranslate('ai.writingTab.casual') } },
  { value: 'shorten', get label() { return i18nTranslate('ai.writingTab.shorten') } },
  { value: 'expand', get label() { return i18nTranslate('common.expand') } },
  { value: 'clarify', get label() { return i18nTranslate('ai.writingTab.clarify') } },
  { value: 'fix-grammar', get label() { return i18nTranslate('ai.writingTab.fixGrammar') } },
  { value: 'translate', get label() { return i18nTranslate('ai.writingTab.translate') } },
]

export function RewriteBox({ initial = '', onUse }: { initial?: string; onUse?: (text: string) => void }) {
  const t = useT()
  const [text, setText] = useState(initial)
  const [mode, setMode] = useState<RewriteMode>('rewrite')
  const [lang, setLang] = useState('')
  const [tone, setTone] = useState('')
  const [n, setN] = useState(2)
  const [busy, setBusy] = useState(false)
  const [alts, setAlts] = useState<{ text: string; note: string }[]>([])
  const [error, setError] = useState<string | null>(null)

  const go = async () => {
    setBusy(true)
    setError(null)
    try {
      const r = await rewrite({ text, mode, target_language: lang || null, tone: tone || null, n_alternatives: n })
      setAlts(r.alternatives)
    } catch (e) {
      if (!handleGatingError(e)) setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-3">
      <label className="block">
        <span className={labelCls}>{t('common.text')}</span>
        <textarea value={text} onChange={(e) => setText(e.target.value)} rows={6} maxLength={20000} className={inputCls} placeholder={t('ai.writingTab.pasteOrTypeTheText')} />
      </label>
      <div className="flex flex-wrap gap-1.5" role="radiogroup" aria-label={t('ai.writingTab.rewriteMode')}>
        {MODES.map((m) => (
          <button key={m.value} type="button" role="radio" aria-checked={mode === m.value} onClick={() => setMode(m.value)} className={`rounded-full border px-3 py-1 text-xs ${mode === m.value ? 'border-brand-500 bg-brand-50 text-brand-800 dark:bg-brand-500/15 dark:text-brand-200' : 'border-border hover:bg-surface-2'}`}>
            {m.label}
          </button>
        ))}
      </div>
      <div className="grid gap-3 sm:grid-cols-3">
        <LanguageSelect value={lang} onChange={setLang} label={mode === 'translate' ? t('ai.writingTab.translateInto') : t('ai.writingTab.outputLanguage')} allowAuto={mode !== 'translate'} />
        <label className="block">
          <span className={labelCls}>{t('ai.writingTab.toneOptional')}</span>
          <input value={tone} onChange={(e) => setTone(e.target.value)} maxLength={60} className={inputCls} placeholder={t('ai.writingTab.eGWarmConfident')} />
        </label>
        <label className="block">
          <span className={labelCls}>{t('ai.writingTab.alternatives')}</span>
          <select value={n} onChange={(e) => setN(Number(e.target.value))} className="h-9 w-full rounded-lg border border-border-strong bg-surface px-2 text-sm">
            {[1, 2, 3].map((x) => (
              <option key={x} value={x}>
                {x}
              </option>
            ))}
          </select>
        </label>
      </div>
      <Button leftIcon={<PenLine />} onClick={() => void go()} loading={busy} disabled={!text.trim() || (mode === 'translate' && !lang)}>
        {t('ai.writingTab.write')}
      </Button>
      {error && <ErrorNote>{error}</ErrorNote>}
      {alts.map((a, i) => (
        <div key={i} className="rounded-xl border border-border bg-surface p-3">
          <p className="whitespace-pre-wrap text-sm">{a.text}</p>
          <div className="mt-2 flex items-center gap-2">
            {a.note && <span className="text-xs text-muted">{a.note}</span>}
            <Button size="xs" variant="ghost" className="ms-auto" leftIcon={<Copy />} onClick={() => void navigator.clipboard.writeText(a.text).then(() => toast.success(t('common.copied')))}>
              {t('common.copy')}
            </Button>
            {onUse && (
              <Button size="xs" variant="secondary" onClick={() => onUse(a.text)}>
                {t('common.use')}
              </Button>
            )}
          </div>
        </div>
      ))}
    </div>
  )
}

export default function WritingTab({ fileId }: { fileId: string }) {
  const t = useT()
  const [lang, setLang] = useState('Spanish')
  const [pages, setPages] = useState('all')
  const [bilingual, setBilingual] = useState(false)
  const [progress, setProgress] = useState<{ frac: number; msg: string } | null>(null)
  const [result, setResult] = useState<ToolResult | null>(null)
  const [error, setError] = useState<string | null>(null)

  const translate = async () => {
    setError(null)
    setResult(null)
    setProgress({ frac: 0, msg: t('common.starting') })
    try {
      const r = await runTool('/api/ai/translate-document', { file_id: fileId, target_language: lang, pages, bilingual }, (frac, msg) => setProgress({ frac, msg }))
      setResult(r)
    } catch (e) {
      if (!handleGatingError(e)) setError(errorText(e))
    } finally {
      setProgress(null)
    }
  }

  return (
    <div className="grid gap-8 lg:grid-cols-2">
      <section>
        <h2 className="mb-3 text-base font-semibold">{t('ai.writingTab.rewriteAPassage')}</h2>
        <RewriteBox />
      </section>
      <section className="space-y-3">
        <h2 className="text-base font-semibold">{t('ai.writingTab.translateTheWholePdf')}</h2>
        <p className="text-sm text-muted">{t('ai.writingTab.everyTextBlockIsReplaced')}</p>
        <LanguageSelect value={lang} onChange={setLang} label={t('ai.writingTab.translateInto')} allowAuto={false} />
        <label className="block">
          <span className={labelCls}>{t('common.pages')}</span>
          <input value={pages} onChange={(e) => setPages(e.target.value)} className={inputCls} placeholder={t('ai.writingTab.allOr135')} />
        </label>
        <Switch checked={bilingual} onChange={setBilingual} label={t('ai.writingTab.sideBySideBilingualPdf')} description={t('ai.writingTab.originalOnTheLeftTranslation')} />
        <Button leftIcon={<Languages />} onClick={() => void translate()} loading={progress !== null} disabled={!lang}>
          {t('ai.writingTab.translateDocument')}
        </Button>
        {progress && <ProgressBar value={progress.frac} label={progress.msg} showValue />}
        {error && <ErrorNote>{error}</ErrorNote>}
        {result?.outputs.map((o) => (
          <p key={o.file_id} className="text-sm">
            <a className="text-brand-700 underline dark:text-brand-300" href={downloadUrl(o)}>
              {t('ai.writingTab.downloadName', { name: o.name })}
            </a>{' '}
            ·{' '}
            <a className="text-brand-700 underline dark:text-brand-300" href={`/view/${o.file_id}`}>
              {t('common.openInViewer')}
            </a>
          </p>
        ))}
        {result?.warnings.map((w) => (
          <p key={w} className="text-xs text-amber-700 dark:text-amber-400">{w}</p>
        ))}
      </section>
    </div>
  )
}
