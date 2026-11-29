/** Fill & sign: the contextual toolbar row of the "forms" mode. */
import { Eraser, FileCode, ListChecks, ListX, SkipForward, SquarePen } from 'lucide-react'
import { useState } from 'react'
import { useT } from '../../lib/i18n'
import { clearForm, focusFieldKey, nextRequiredEmpty, requiredEmptyCount, useFillFields, useFillValues } from '../fillForm'
import { clearFormHistory, historySize } from '../formHistory'
import { useFormRuntime } from '../jsRuntime/hooks'
import { setConsoleOpen, useJsUi } from '../jsRuntime/state'
import { useViewer } from '../store'
import { JsConsoleDock } from './JsConsolePanel'
import { Toggle } from './ui'

const btn = 'inline-flex h-7 shrink-0 items-center gap-1 rounded-md border border-neutral-300 px-2 hover:bg-neutral-50 disabled:cursor-not-allowed disabled:opacity-40 dark:border-neutral-600 dark:hover:bg-neutral-800'

export default function FillFormBar({ row }: { row: string }) {
  const t = useT()
  const fields = useFillFields()
  const values = useFillValues(fields)
  const ops = useViewer((s) => s.ops)
  const highlight = useViewer((s) => s.highlightRequired)
  const flatten = useViewer((s) => s.flattenOnSave)
  const rt = useFormRuntime()
  const consoleOpen = useJsUi((s) => s.consoleOpen)
  const [remembered, setRemembered] = useState(() => historySize())
  const missing = requiredEmptyCount(fields, values, ops)
  const s = useViewer.getState
  const scriptCount = rt.scripts?.count ?? 0

  const next = () => {
    const st = s()
    const from = st.selection?.kind === 'field' ? fields.find((f) => f.name === (st.selection as { name: string }).name)?.key ?? null : null
    const f = nextRequiredEmpty(from)
    if (f) focusFieldKey(f)
    else st.notify('success', t('ff.allRequiredDone'))
  }

  return (
    <div className={row}>
      {fields.length === 0 ? (
        <>
          <span className="truncate text-neutral-500">{t('ff.noFields')}</span>
          <button type="button" className={btn} onClick={() => s().setMode('prepare')}>
            <SquarePen size={14} /> {t('v.prepareForm')}
          </button>
        </>
      ) : (
        <>
          <Toggle checked={highlight} onChange={(b) => s().setDesign({ highlightRequired: b })} label={t('ff.highlightRequired')} />
          <button type="button" className={btn} onClick={next} title={t('ff.nextHint')}>
            <SkipForward size={14} /> {t('ff.nextRequired')}
            {missing > 0 && <span className="rounded-full bg-red-100 px-1.5 text-[10px] font-semibold text-red-700 tabular-nums dark:bg-red-950/60 dark:text-red-300">{missing}</span>}
          </button>
          <button
            type="button"
            className={btn}
            onClick={() => {
              const n = clearForm()
              s().notify('info', n ? t('ff.cleared', { count: n }) : t('ff.alreadyEmpty'), n ? { label: t('v.undo'), onClick: () => useViewer.getState().undo() } : undefined)
            }}
          >
            <Eraser size={14} /> {t('ff.clear')}
          </button>
          <button type="button" className={btn} onClick={() => s().setSidebar(true, 'forms')}>
            <ListChecks size={14} /> {t('sb.fields')}
          </button>
          <button type="button" className={btn} onClick={() => s().setMode('prepare')}>
            <SquarePen size={14} /> {t('v.prepareForm')}
          </button>
          <Toggle checked={flatten} onChange={(b) => s().setFlattenOnSave(b)} label={t('ff.flatten')} />
          {rt.prefs.formAutocomplete && (
            <button
              type="button"
              className={btn}
              disabled={remembered === 0}
              title={t('viewer.fillFormBar.forgetTheValuesThisBrowser')}
              onMouseEnter={() => setRemembered(historySize())}
              onFocus={() => setRemembered(historySize())}
              onClick={() => {
                clearFormHistory()
                setRemembered(0)
                s().notify('success', 'Form data history cleared.')
              }}
            >
              <ListX size={14} /> {t('viewer.fillFormBar.clearFormDataHistory')}
            </button>
          )}
          {scriptCount > 0 && (
            <button
              type="button"
              className={btn}
              aria-pressed={consoleOpen}
              onClick={() => setConsoleOpen(!consoleOpen)}
              title={rt.allowed ? t('viewer.fillFormBar.openTheJavascriptConsoleAnd') : t('viewer.fillFormBar.thisFormHasScriptsDocument')}
            >
              <FileCode size={14} /> JavaScript
              <span className={rt.active ? 'rounded-full bg-emerald-100 px-1.5 text-[10px] font-semibold text-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-200' : 'rounded-full bg-neutral-200 px-1.5 text-[10px] font-semibold text-neutral-700 dark:bg-neutral-700 dark:text-neutral-200'}>
                {rt.active ? 'on' : rt.status === 'loading' ? '...' : 'off'}
              </span>
            </button>
          )}
          <span className="truncate text-neutral-400">{t('ff.hint')}</span>
        </>
      )}
      <JsConsoleDock />
    </div>
  )
}
