/** Compare setup: Old / New documents, swap, page ranges, mode, options and ignored areas. */
import { useEffect, useId, useState } from 'react'
import { ArrowLeftRight, ChevronDown, GitCompareArrows, Scan } from 'lucide-react'
import clsx from 'clsx'
import { Button, Card, ProgressBar, Switch } from '../../../components/ui'
import { FileSlot } from './FileSlot'
import { RegionEditor } from './RegionEditor'
import { FALLBACK_MODES, loadModes, type CompareOptions, type DocSlot, type IgnoreRegion, type ModeInfo } from './compareApi'
import { translate, useT } from '../../../lib/i18n'

export interface SetupState {
  old: DocSlot | null
  new: DocSlot | null
  oldPages: string
  newPages: string
  mode: string
  options: CompareOptions
  regions: IgnoreRegion[]
}

interface Props {
  state: SetupState
  onChange: (patch: Partial<SetupState>) => void
  onRun: () => void
  running: boolean
  progress: { frac: number; msg: string } | null
  onCancel?: () => void
}

const RANGE_RE = /^\s*(all|\d+(\s*-\s*\d+)?(\s*,\s*\d+(\s*-\s*\d+)?)*)\s*$/i

function rangeError(v: string, count: number | undefined): string | null {
  const s = v.trim()
  if (!s || s.toLowerCase() === 'all') return null
  if (!RANGE_RE.test(s)) return translate('compare.setupPanel.usePageNumbersAndRanges')
  if (count) {
    const nums = s.match(/\d+/g)?.map(Number) ?? []
    if (nums.some((n) => n < 1 || n > count)) return translate('compare.setupPanel.thisDocumentHasCountPages', { count })
  }
  return null
}

const OPTION_ROWS: { key: keyof CompareOptions; label: string; help: string }[] = [
  { key: 'ignore_case', get label() { return translate('compare.setupPanel.ignoreCase') }, get help() { return translate('compare.setupPanel.totalAndTotalAreThe') } },
  { key: 'ignore_whitespace', get label() { return translate('compare.setupPanel.ignoreSpacing') }, get help() { return translate('compare.setupPanel.treatDataBaseAndDatabase') } },
  { key: 'ignore_punctuation', get label() { return translate('compare.setupPanel.ignorePunctuation') }, get help() { return translate('compare.setupPanel.commasPeriodsAndQuotesAre') } },
  { key: 'ignore_headers_footers', get label() { return translate('compare.setupPanel.ignoreHeadersAndFooters') }, get help() { return translate('compare.setupPanel.linesRepeatedAtTheTop') } },
  { key: 'match_moved_pages', get label() { return translate('compare.setupPanel.matchMovedPages') }, get help() { return translate('compare.setupPanel.pagesThatChangedPositionAre') } },
  { key: 'detect_formatting', get label() { return translate('compare.setupPanel.reportFormattingChanges') }, get help() { return translate('compare.setupPanel.fontSizeColourAndBold') } },
]

export function SetupPanel({ state, onChange, onRun, running, progress, onCancel }: Props) {
  const t = useT()
  const [modes, setModes] = useState<ModeInfo[]>(FALLBACK_MODES)
  const [showRegions, setShowRegions] = useState(state.regions.length > 0)
  const ids = useId()

  useEffect(() => {
    let live = true
    void loadModes().then((m) => live && setModes(m))
    return () => {
      live = false
    }
  }, [])

  const oldErr = rangeError(state.oldPages, state.old?.pages.length)
  const newErr = rangeError(state.newPages, state.new?.pages.length)
  const ready = !!state.old && !!state.new && !oldErr && !newErr && !running
  const mode = modes.find((m) => m.value === state.mode) ?? modes[0]

  const swap = () => onChange({ old: state.new, new: state.old, oldPages: state.newPages, newPages: state.oldPages, regions: state.regions.map((r) => ({ ...r, doc: r.doc === 'both' ? 'both' : r.doc === 'old' ? 'new' : 'old' })) })

  const inputCls = 'h-9 w-full rounded-lg border bg-surface px-3 text-sm focus-visible:outline-2 focus-visible:outline-brand-500'

  return (
    <div className="flex flex-col gap-5">
      <Card padding="md">
        <div className="flex flex-col items-stretch gap-4 md:flex-row md:items-start">
          <FileSlot side="old" slot={state.old} onChange={(s) => onChange({ old: s })} otherId={state.new?.file.file_id} />
          <div className="flex justify-center md:pt-9">
            <Button variant="secondary" size="sm" onClick={swap} disabled={running || (!state.old && !state.new)} aria-label={t('compare.setupPanel.swapOldAndNew')} title={t('compare.setupPanel.swapOldAndNew')}>
              <ArrowLeftRight className="rotate-90 md:rotate-0" />
            </Button>
          </div>
          <FileSlot side="new" slot={state.new} onChange={(s) => onChange({ new: s })} otherId={state.old?.file.file_id} />
        </div>

        <div className="mt-5 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          <div>
            <label htmlFor={`${ids}-op`} className="mb-1 block text-xs font-medium text-muted">
              {t('compare.setupPanel.oldPages')}
            </label>
            <input id={`${ids}-op`} className={clsx(inputCls, oldErr ? 'border-red-500' : 'border-border-strong')} value={state.oldPages} placeholder="all" onChange={(e) => onChange({ oldPages: e.target.value })} aria-invalid={!!oldErr} aria-describedby={`${ids}-ope`} />
            <p id={`${ids}-ope`} className={clsx('mt-1 text-xs', oldErr ? 'text-red-600 dark:text-red-400' : 'text-muted')}>
              {oldErr ?? t('compare.setupPanel.eG11012')}
            </p>
          </div>
          <div>
            <label htmlFor={`${ids}-np`} className="mb-1 block text-xs font-medium text-muted">
              {t('compare.setupPanel.newPages')}
            </label>
            <input id={`${ids}-np`} className={clsx(inputCls, newErr ? 'border-red-500' : 'border-border-strong')} value={state.newPages} placeholder="all" onChange={(e) => onChange({ newPages: e.target.value })} aria-invalid={!!newErr} aria-describedby={`${ids}-npe`} />
            <p id={`${ids}-npe`} className={clsx('mt-1 text-xs', newErr ? 'text-red-600 dark:text-red-400' : 'text-muted')}>
              {newErr ?? t('compare.setupPanel.eG112Or')}
            </p>
          </div>
          <div className="sm:col-span-2 lg:col-span-1">
            <label htmlFor={`${ids}-mode`} className="mb-1 block text-xs font-medium text-muted">
              {t('compare.setupPanel.documentType')}
            </label>
            <div className="relative">
              <select id={`${ids}-mode`} className={clsx(inputCls, 'appearance-none border-border-strong pr-8')} value={state.mode} onChange={(e) => onChange({ mode: e.target.value })} aria-describedby={`${ids}-moded`}>
                {modes.map((m) => (
                  <option key={m.value} value={m.value}>
                    {m.label}
                  </option>
                ))}
              </select>
              <ChevronDown size={16} className="pointer-events-none absolute top-1/2 right-2.5 -translate-y-1/2 text-muted" aria-hidden="true" />
            </div>
            <p id={`${ids}-moded`} className="mt-1 text-xs text-muted">
              {mode?.description}
            </p>
          </div>
        </div>

        <fieldset className="mt-4">
          <legend className="mb-2 text-xs font-semibold tracking-wide text-muted uppercase">{t('compare.setupPanel.options')}</legend>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <Switch
              size="sm"
              checked={state.mode === 'content-flow'}
              onChange={(v) => onChange({ mode: v ? 'content-flow' : 'auto' })}
              label={t('compare.setupPanel.compareContentFlow')}
              description={t('compare.setupPanel.readEachDocumentAsOne')}
            />
            {OPTION_ROWS.map((o) => (
              <Switch key={o.key} size="sm" checked={state.options[o.key]} onChange={(v) => onChange({ options: { ...state.options, [o.key]: v } })} label={o.label} description={o.help} />
            ))}
          </div>
        </fieldset>

        <div className="mt-5 border-t border-border pt-4">
          <button
            type="button"
            className="flex items-center gap-2 rounded text-sm font-medium focus-visible:outline-2 focus-visible:outline-brand-500 disabled:opacity-50"
            aria-expanded={showRegions}
            onClick={() => setShowRegions((v) => !v)}
            disabled={!state.old || !state.new}
          >
            <Scan size={16} className="text-muted" aria-hidden="true" />
            {t('compare.setupPanel.areasToIgnore')}
            {state.regions.length > 0 && <span className="rounded-full bg-surface-2 px-2 text-xs text-muted">{state.regions.length}</span>}
            <ChevronDown size={16} className={clsx('text-muted transition-transform', showRegions && 'rotate-180')} aria-hidden="true" />
            {(!state.old || !state.new) && <span className="text-xs font-normal text-muted">{t('compare.setupPanel.chooseBothFilesFirst')}</span>}
          </button>
          {showRegions && state.old && state.new && (
            <div className="mt-3">
              <RegionEditor old={state.old} new={state.new} regions={state.regions} onChange={(r) => onChange({ regions: r })} />
            </div>
          )}
        </div>
      </Card>

      <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
        <Button size="lg" onClick={onRun} disabled={!ready} loading={running} leftIcon={<GitCompareArrows />} loadingLabel={progress ? `${Math.round(progress.frac * 100)}%` : undefined}>
          {t('common.compare')}
        </Button>
        {running && onCancel && (
          <Button variant="ghost" onClick={onCancel}>
            {t('common.cancel')}
          </Button>
        )}
        {running && progress && (
          <div className="min-w-0 flex-1" aria-live="polite">
            <ProgressBar value={progress.frac || null} size="sm" label={t('compare.setupPanel.comparing')} />
            <p className="mt-1 truncate text-xs text-muted">{progress.msg}</p>
          </div>
        )}
        {!running && (!state.old || !state.new) && <p className="text-sm text-muted">{t('compare.setupPanel.chooseTheOldAndThe')}</p>}
      </div>
    </div>
  )
}
