/**
 * Export the OPEN document: pick a target format (Word, PowerPoint, Excel, image, other), its
 * options, optional text recognition first (scans), then "Convert to <FMT>". Results download
 * and can be opened or saved to the library; PDF/A and PDF/X open in a new tab.
 */
import clsx from 'clsx'
import { AlertTriangle, ChevronDown, FileWarning, ScanText } from 'lucide-react'
import { useId, useState } from 'react'
import ToolIcon from '../../components/ToolIcon'
import { runTool, type ToolResult } from '../../lib/api'
import { TOOLS_BY_ID } from '../../lib/tools'
import { isVisible } from '../../tools/visibility'
import { requestSave } from '../docSwap'
import { dirtyCountOf, useViewer } from '../store'
import { inputCls, Spinner } from '../components/ui'
import { buildBody, CONVERT_TARGETS, convertShort, defaultValues, OCR_LANGUAGES, OTHER_TARGETS, type ConvertTarget, type OptionValue } from './catalog'
import OptionInput from './OptionInput'
import { primaryBtn, Progress, ResultFiles } from './parts'
import { downloadOutput, errorOf, isPdf } from './run'
import { useW } from './text'

const ALL_TARGETS = [...CONVERT_TARGETS, ...OTHER_TARGETS].filter((t) => TOOLS_BY_ID[t.tool])

type Phase = { k: 'idle' } | { k: 'running'; frac: number | null; message: string } | { k: 'error'; message: string } | { k: 'done'; result: ToolResult }

export default function ConvertPanel({ initial }: { initial?: string }) {
  const w = useW()
  const fileId = useViewer((s) => s.fileId)
  const hasText = useViewer((s) => s.info?.has_text ?? true)
  const pageCount = useViewer((s) => s.info?.page_count)
  const dirty = useViewer((s) => dirtyCountOf(s))
  const [targetId, setTargetId] = useState(() => ALL_TARGETS.find((t) => t.id === initial)?.id ?? ALL_TARGETS[0]?.id ?? 'docx')
  const [values, setValues] = useState<Record<string, Record<string, OptionValue>>>({})
  const [otherOpen, setOtherOpen] = useState(() => OTHER_TARGETS.some((t) => t.id === initial))
  const [ocr, setOcr] = useState(!hasText)
  const [lang, setLang] = useState('eng')
  const [lang2, setLang2] = useState('')
  const [autoDownload, setAutoDownload] = useState(true)
  const [phase, setPhase] = useState<Phase>({ k: 'idle' })
  const groupId = useId()
  const target = ALL_TARGETS.find((t) => t.id === targetId) ?? ALL_TARGETS[0]
  const tool = target ? TOOLS_BY_ID[target.tool] : undefined
  const vals = (t: ConvertTarget) => values[t.id] ?? { ...defaultValues(TOOLS_BY_ID[t.tool]), ...(t.preset ?? {}) }
  const cur = target ? vals(target) : {}
  const running = phase.k === 'running'
  if (!target || !tool) return <p className="p-4 text-xs text-neutral-500">{w('ws.convertMissing', 'Conversion is not available on this server.')}</p>
  const short = convertShort(target, cur)

  const pick = (t: ConvertTarget) => {
    setTargetId(t.id)
    if (phase.k !== 'running') setPhase({ k: 'idle' })
  }
  const setVal = (key: string, v: OptionValue) => setValues((s) => ({ ...s, [target.id]: { ...vals(target), [key]: v } }))

  const run = async () => {
    if (!fileId || running) return
    const pw = useViewer.getState().password ?? null
    try {
      let source = fileId
      if (ocr) {
        setPhase({ k: 'running', frac: null, message: w('ws.recognizing', 'Recognising text…') })
        const language = [lang, lang2].filter(Boolean).join('+')
        const r = await runTool('/api/ocr/pdf', { file_id: fileId, password: pw, language, deskew: true, rotate: true }, (frac, message) => setPhase({ k: 'running', frac: frac * 0.5, message: message || w('ws.recognizing', 'Recognising text…') }))
        const out = r.outputs.find(isPdf)
        if (out) source = out.file_id
      }
      setPhase({ k: 'running', frac: ocr ? 0.5 : null, message: w('ws.converting', 'Converting to {fmt}…', { fmt: short }) })
      const body = buildBody(tool, source, cur, { visible: (k) => isVisible(tool.id, k, cur), password: source === fileId ? pw : null })
      const r = await runTool(tool.endpoint, body, (frac, message) => setPhase({ k: 'running', frac: ocr ? 0.5 + frac * 0.5 : frac, message: message || w('ws.converting', 'Converting to {fmt}…', { fmt: short }) }))
      setPhase({ k: 'done', result: r })
      if (autoDownload && !target.pdf) for (const f of r.outputs) downloadOutput(f)
    } catch (e) {
      setPhase({ k: 'error', message: errorOf(e).message })
    }
  }

  const radio = (t: ConvertTarget) => {
    const on = t.id === target.id
    const sub = on ? (TOOLS_BY_ID[t.tool]?.options ?? []).filter((f) => t.subOptions?.includes(f.key) && isVisible(t.tool, f.key, cur)) : []
    return (
      <div key={t.id} className={clsx('rounded-lg border transition', on ? 'border-brand-400 bg-brand-50/50 dark:border-brand-700 dark:bg-brand-950/30' : 'border-transparent hover:bg-neutral-50 dark:hover:bg-neutral-900')}>
        <label className="flex cursor-pointer items-center gap-2.5 px-2 py-1.5 text-xs">
          <input type="radio" name={groupId} checked={on} onChange={() => pick(t)} className="accent-brand-600" />
          <ToolIcon name={t.icon} size={15} className={on ? 'text-brand-600 dark:text-brand-300' : 'text-neutral-500'} aria-hidden />
          <span className={clsx('min-w-0 flex-1', on && 'font-medium')}>{t.label}</span>
        </label>
        {sub.length > 0 && (
          <div className="flex flex-col gap-2.5 px-3 pb-2.5 ps-9">
            {sub.map((f) => (
              <OptionInput key={f.key} field={f} value={cur[f.key]} pageCount={pageCount} onChange={(v) => setVal(f.key, v)} />
            ))}
          </div>
        )}
      </div>
    )
  }

  const otherSelected = OTHER_TARGETS.some((t) => t.id === target.id)
  return (
    <div className="flex flex-col gap-3 p-3">
      <fieldset>
        <legend className="mb-1.5 text-xs font-semibold text-neutral-800 dark:text-neutral-200">{w('ws.exportTo', 'Export this PDF to')}</legend>
        <div className="flex flex-col gap-0.5">
          {CONVERT_TARGETS.filter((t) => TOOLS_BY_ID[t.tool]).map(radio)}
          <button type="button" aria-expanded={otherOpen || otherSelected} onClick={() => setOtherOpen((o) => !o)} className="flex items-center gap-2.5 rounded-lg px-2 py-1.5 text-start text-xs text-neutral-700 hover:bg-neutral-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 dark:text-neutral-300 dark:hover:bg-neutral-900">
            <ChevronDown size={14} className={clsx('transition-transform', !(otherOpen || otherSelected) && '-rotate-90 rtl:rotate-90')} />
            <span className="flex-1">{w('ws.otherFormat', 'Other format')}</span>
          </button>
          {(otherOpen || otherSelected) && <div className="flex flex-col gap-0.5 ps-3">{OTHER_TARGETS.filter((t) => TOOLS_BY_ID[t.tool]).map(radio)}</div>}
        </div>
      </fieldset>

      {!target.pdf && (
        <div className="rounded-lg bg-neutral-50 p-2.5 ring-1 ring-inset ring-neutral-200 dark:bg-neutral-900 dark:ring-neutral-800">
          <label className="flex cursor-pointer items-start gap-2 text-xs">
            <input type="checkbox" checked={ocr} onChange={(e) => setOcr(e.target.checked)} className="mt-0.5 accent-brand-600" />
            <span className="flex-1">
              <span className="flex items-center gap-1.5 font-medium">
                <ScanText size={13} /> {w('ws.recognizeText', 'Recognize text first')}
              </span>
              <span className="block text-[11px] text-neutral-500">{hasText ? w('ws.recognizeHelp', 'For scanned pages: turns images of text into real text.') : w('ws.recognizeNeeded', 'This document has no text layer, so recognising text is recommended.')}</span>
            </span>
          </label>
          {ocr && (
            <div className="mt-2 grid grid-cols-2 gap-2 ps-6">
              <label className="text-[11px] text-neutral-600 dark:text-neutral-400">
                <span className="mb-0.5 block font-medium">{w('ws.textLanguage', 'Text language')}</span>
                <select value={lang} onChange={(e) => setLang(e.target.value)} className={clsx(inputCls, 'text-xs')}>
                  {OCR_LANGUAGES.map((l) => (
                    <option key={l.code} value={l.code}>
                      {l.label}
                    </option>
                  ))}
                </select>
              </label>
              <label className="text-[11px] text-neutral-600 dark:text-neutral-400">
                <span className="mb-0.5 block font-medium">{w('ws.secondLanguage', 'Second language')}</span>
                <select value={lang2} onChange={(e) => setLang2(e.target.value)} className={clsx(inputCls, 'text-xs')}>
                  <option value="">{w('ws.none', 'None')}</option>
                  {OCR_LANGUAGES.filter((l) => l.code !== lang).map((l) => (
                    <option key={l.code} value={l.code}>
                      {l.label}
                    </option>
                  ))}
                </select>
              </label>
            </div>
          )}
        </div>
      )}

      {dirty > 0 && (
        <div className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 p-2 text-[11px] text-amber-900 dark:border-amber-900/60 dark:bg-amber-950/40 dark:text-amber-200">
          <AlertTriangle size={13} className="mt-0.5 shrink-0" />
          <span className="flex-1">{w('ws.dirtyCopy', 'Unsaved edits are not included. Save first to include them.')}</span>
          <button type="button" onClick={requestSave} className="shrink-0 rounded bg-amber-600 px-1.5 py-0.5 font-medium text-white hover:bg-amber-700">
            {w('ws.saveNow', 'Save')}
          </button>
        </div>
      )}

      <button type="button" className={primaryBtn} disabled={!fileId || running} onClick={() => void run()}>
        {running && <Spinner className="size-4 border-white/40 border-t-white" />}
        {w('ws.convertTo', 'Convert to {fmt}', { fmt: short })}
      </button>

      <details className="group text-xs">
        <summary className="cursor-pointer list-none rounded-md px-1 py-1 text-neutral-600 hover:text-neutral-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 dark:text-neutral-400 dark:hover:text-white">
          <span className="inline-flex items-center gap-1">
            <ChevronDown size={13} className="-rotate-90 transition-transform group-open:rotate-0 rtl:rotate-90" /> {w('ws.otherOptions', 'Other options')}
          </span>
        </summary>
        <div className="mt-1.5 flex flex-col gap-2 ps-5">
          {!target.pdf && (
            <label className="flex cursor-pointer items-center gap-2">
              <input type="checkbox" checked={autoDownload} onChange={(e) => setAutoDownload(e.target.checked)} className="accent-brand-600" />
              {w('ws.downloadWhenDone', 'Download when done')}
            </label>
          )}
          {(tool.options ?? [])
            .filter((f) => !target.subOptions?.includes(f.key) && isVisible(tool.id, f.key, cur))
            .map((f) => (
              <OptionInput key={f.key} field={f} value={cur[f.key]} pageCount={pageCount} onChange={(v) => setVal(f.key, v)} />
            ))}
        </div>
      </details>

      {phase.k === 'running' && <Progress frac={phase.frac} message={phase.message} />}
      {phase.k === 'error' && (
        <div role="alert" className="flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 p-2.5 text-xs text-red-800 dark:border-red-900/60 dark:bg-red-950/40 dark:text-red-200">
          <FileWarning size={14} className="mt-0.5 shrink-0" />
          <span className="min-w-0 flex-1 break-words">{phase.message}</span>
        </div>
      )}
      {phase.k === 'done' && (
        <div className="flex flex-col gap-2" aria-live="polite">
          <p className="text-xs font-medium text-emerald-700 dark:text-emerald-300">{phase.result.outputs.length ? w('ws.converted', 'Converted to {fmt}.', { fmt: short }) : w('ws.noOutput', 'The conversion produced no file.')}</p>
          <ResultFiles files={phase.result.outputs} />
          {(phase.result.warnings ?? []).map((m, i) => (
            <p key={i} className="text-[11px] text-amber-700 dark:text-amber-300">
              {m}
            </p>
          ))}
        </div>
      )}
    </div>
  )
}
