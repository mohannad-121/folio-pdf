/**
 * JavaScript console and debugger for the open document (Acrobat's "JavaScript Debugger").
 *
 * - Console: everything scripts print (console.println), script errors with their line, and a
 *   REPL that evaluates in the document's sandbox (Enter runs, Shift+Enter adds a line,
 *   Up / Down recall earlier input).
 * - Debugger: pick any script of the document, click a line number to set a breakpoint, or
 *   "Break on next event". When a script pauses, the current line is highlighted and
 *   Continue / Step over / Step into / Stop control it.
 * - Watch: expressions evaluated in the global scope at each pause, plus the event values and
 *   the document's own globals.
 *
 * `JsConsolePanel` is the panel body (for a sidebar tab); `JsConsoleDock` floats it over the
 * viewer when it is opened from the Fill & Sign bar.
 */
import clsx from 'clsx'
import { Bug, CirclePause, CircleStop, CornerDownRight, Eye, Play, Plus, StepForward, SquareTerminal, Trash, X } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { evaluate, runScriptByKey } from '../jsRuntime/formEvents'
import { useDocScripts, useFormRuntime } from '../jsRuntime/hooks'
import { instrument } from '../jsRuntime/instrument'
import type { ScriptRef } from '../jsRuntime/protocol'
import type { DocScripts } from '../jsRuntime/scripts'
import { clearConsole, debugCommand, log, setConsoleOpen, toggleBreakpoint, useJsUi, type ConsoleLine } from '../jsRuntime/state'
import { useT } from '../../lib/i18n'

type Tab = 'console' | 'debugger' | 'watch'

const LEVEL_CLS: Record<ConsoleLine['level'], string> = {
  log: 'text-neutral-800 dark:text-neutral-200',
  info: 'text-sky-700 dark:text-sky-300',
  warn: 'text-amber-700 dark:text-amber-300',
  error: 'text-red-700 dark:text-red-300',
  input: 'text-neutral-500 dark:text-neutral-400',
  result: 'text-emerald-700 dark:text-emerald-300',
}

function allScripts(s: DocScripts | null, seen: Record<string, { label: string; code: string }>): ScriptRef[] {
  const out: ScriptRef[] = []
  const push = (r?: ScriptRef[]) => r?.forEach((x) => out.push(x))
  if (s) {
    push(s.named)
    push(s.openAction)
    for (const l of Object.values(s.docEvents)) push(l)
    for (const [, p] of Object.entries(s.pages).sort(([a], [b]) => Number(a) - Number(b))) {
      push(p.Open)
      push(p.Close)
    }
    for (const f of Object.keys(s.fields).sort()) for (const l of Object.values(s.fields[f] ?? {})) push(l)
  }
  for (const [key, v] of Object.entries(seen)) if (key !== 'console' && !out.some((x) => x.key === key)) out.push({ key, label: v.label, code: v.code })
  return out
}

const tabBtn = (on: boolean) =>
  clsx('inline-flex h-7 items-center gap-1 rounded-md px-2 text-xs font-medium focus-visible:outline-2 focus-visible:outline-brand-500', on ? 'bg-neutral-200 text-neutral-900 dark:bg-neutral-700 dark:text-white' : 'text-neutral-600 hover:bg-neutral-100 dark:text-neutral-300 dark:hover:bg-neutral-800')
const smallBtn = 'inline-flex h-7 items-center gap-1 rounded-md border border-neutral-300 px-2 text-xs hover:bg-neutral-50 disabled:cursor-not-allowed disabled:opacity-40 dark:border-neutral-600 dark:hover:bg-neutral-800'

export default function JsConsolePanel({ initialTab = 'console' }: { initialTab?: Tab }) {
  const tr = useT()
  const rt = useFormRuntime()
  const paused = useJsUi((s) => s.paused)
  const debugEnabled = useJsUi((s) => s.debugEnabled)
  const breakNext = useJsUi((s) => s.breakNext)
  const [picked, setPicked] = useState<Tab>(initialTab)
  // A pause shows the debugger, unless the user went back to the console during this pause.
  const [consoleAt, setConsoleAt] = useState<number | null>(null)
  const tab: Tab = paused && picked === 'console' && consoleAt !== paused.reqId ? 'debugger' : picked
  const setTab = (t: Tab) => {
    setPicked(t)
    if (t === 'console') setConsoleAt(paused?.reqId ?? null)
  }

  return (
    <div className="flex h-full min-h-0 flex-col text-sm">
      <div className="flex flex-wrap items-center gap-1 border-b border-neutral-200 px-2 py-1.5 dark:border-neutral-700">
        <div role="tablist" aria-label={tr('viewer.jsConsolePanel.javascriptTools')} className="flex items-center gap-0.5">
          <button type="button" role="tab" aria-selected={tab === 'console'} className={tabBtn(tab === 'console')} onClick={() => setTab('console')}>
            <SquareTerminal size={13} /> {tr('viewer.jsConsolePanel.console')}
          </button>
          <button type="button" role="tab" aria-selected={tab === 'debugger'} className={tabBtn(tab === 'debugger')} onClick={() => setTab('debugger')}>
            <Bug size={13} /> {tr('viewer.jsConsolePanel.debugger')}
          </button>
          <button type="button" role="tab" aria-selected={tab === 'watch'} className={tabBtn(tab === 'watch')} onClick={() => setTab('watch')}>
            <Eye size={13} /> {tr('viewer.jsConsolePanel.watch')}
          </button>
        </div>
        <span className="ml-auto" />
        <StatusPill rt={rt} paused={!!paused} />
      </div>
      {!rt.allowed && (
        <p className="m-2 rounded-md bg-amber-50 px-2 py-1.5 text-xs text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
          {tr('viewer.jsConsolePanel.documentJavascriptIsOffFor')}
        </p>
      )}
      {rt.allowed && (
        <div className="flex flex-wrap items-center gap-2 border-b border-neutral-200 px-2 py-1.5 text-xs dark:border-neutral-700">
          <label className="inline-flex cursor-pointer items-center gap-1.5 select-none">
            <input type="checkbox" className="accent-brand-600" checked={debugEnabled} onChange={(e) => useJsUi.setState({ debugEnabled: e.target.checked })} />
            {tr('viewer.jsConsolePanel.stopAtBreakpoints')}
          </label>
          <button type="button" className={clsx(smallBtn, breakNext && 'border-brand-500 bg-brand-50 text-brand-700 dark:bg-brand-950/40 dark:text-brand-200')} aria-pressed={breakNext} onClick={() => useJsUi.setState({ breakNext: !breakNext })} title={tr('viewer.jsConsolePanel.pauseOnTheFirstLine')}>
            <CirclePause size={13} /> {tr('viewer.jsConsolePanel.breakOnNextEvent')}
          </button>
        </div>
      )}
      {paused && <PauseBar />}
      <div className="min-h-0 flex-1">
        {tab === 'console' && <ConsoleTab enabled={rt.allowed} />}
        {tab === 'debugger' && <DebuggerTab />}
        {tab === 'watch' && <WatchTab />}
      </div>
    </div>
  )
}

function StatusPill({ rt, paused }: { rt: ReturnType<typeof useFormRuntime>; paused: boolean }) {
  const tr = useT()
  const [label, cls] = paused
    ? ['Paused', 'bg-amber-100 text-amber-800 dark:bg-amber-950/60 dark:text-amber-200']
    : !rt.allowed
      ? ['Off', 'bg-neutral-200 text-neutral-700 dark:bg-neutral-700 dark:text-neutral-200']
      : rt.status === 'ready'
        ? ['Running', 'bg-emerald-100 text-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-200']
        : rt.status === 'loading'
          ? ['Starting', 'bg-sky-100 text-sky-800 dark:bg-sky-950/60 dark:text-sky-200']
          : rt.status === 'error'
            ? ['Error', 'bg-red-100 text-red-800 dark:bg-red-950/60 dark:text-red-200']
            : [rt.scripts && !rt.scripts.count ? 'No scripts' : 'Idle', 'bg-neutral-200 text-neutral-700 dark:bg-neutral-700 dark:text-neutral-200']
  return (
    <span className={clsx('rounded-full px-2 py-0.5 text-[11px] font-semibold', cls)} role="status" title={rt.error ?? undefined}>
      {label}
      {rt.scripts ? tr('viewer.jsConsolePanel.countScriptValue', { count: rt.scripts.count, value: rt.scripts.count === 1 ? '' : 's' }) : ''}
    </span>
  )
}

function PauseBar() {
  const tr = useT()
  const paused = useJsUi((s) => s.paused)
  useEffect(() => {
    if (!paused) return
    const onKey = (e: KeyboardEvent) => {
      const cmd = e.key === 'F8' ? 'continue' : e.key === 'F10' ? 'over' : e.key === 'F11' ? 'step' : null
      if (!cmd) return
      e.preventDefault()
      debugCommand(cmd)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [paused])
  if (!paused) return null
  return (
    <div className="flex flex-wrap items-center gap-1 border-b border-amber-300 bg-amber-50 px-2 py-1.5 text-xs dark:border-amber-800 dark:bg-amber-950/40" role="toolbar" aria-label={tr('viewer.jsConsolePanel.debuggerControls')}>
      <span className="mr-1 truncate font-medium text-amber-900 dark:text-amber-100">
        {tr('viewer.jsConsolePanel.pausedAtLineLineOf', { line: paused.line, key: paused.key })}
      </span>
      <button type="button" className={smallBtn} onClick={() => debugCommand('continue')} title={tr('viewer.jsConsolePanel.continueF8')}>
        <Play size={13} /> {tr('common.continue')}
      </button>
      <button type="button" className={smallBtn} onClick={() => debugCommand('over')} title={tr('viewer.jsConsolePanel.stepOverF10')}>
        <CornerDownRight size={13} /> {tr('viewer.jsConsolePanel.stepOver')}
      </button>
      <button type="button" className={smallBtn} onClick={() => debugCommand('step')} title={tr('viewer.jsConsolePanel.stepIntoF11')}>
        <StepForward size={13} /> {tr('viewer.jsConsolePanel.stepInto')}
      </button>
      <button type="button" className={clsx(smallBtn, 'text-red-700 dark:text-red-300')} onClick={() => debugCommand('stop')} title={tr('viewer.jsConsolePanel.stopTheScript')}>
        <CircleStop size={13} /> {tr('common.stop')}
      </button>
    </div>
  )
}

function ConsoleTab({ enabled }: { enabled: boolean }) {
  const tr = useT()
  const lines = useJsUi((s) => s.console)
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const history = useRef<string[]>([])
  const hpos = useRef(-1)
  const end = useRef<HTMLDivElement>(null)
  useEffect(() => {
    end.current?.scrollIntoView({ block: 'end' })
  }, [lines.length])

  const run = async () => {
    const code = input.trim()
    if (!code || busy) return
    history.current = [code, ...history.current.filter((h) => h !== code)].slice(0, 50)
    hpos.current = -1
    setInput('')
    log('input', code)
    setBusy(true)
    try {
      const r = await evaluate(code)
      if (!r) log('warn', 'The JavaScript sandbox is not available.')
      else if (r.error) log('error', r.error.message + (r.error.line ? ` (line ${r.error.line})` : ''))
      else log('result', r.output ?? 'undefined')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="min-h-0 flex-1 overflow-auto px-2 py-1 font-mono text-xs" role="log" aria-live="polite" aria-label={tr('viewer.jsConsolePanel.consoleOutput')}>
        {lines.length === 0 ? (
          <p className="py-4 text-center font-sans text-neutral-500">{tr('viewer.jsConsolePanel.scriptOutputAndErrorsAppear')}</p>
        ) : (
          lines.map((l) => (
            <div key={l.id} className={clsx('border-b border-neutral-100 py-0.5 break-words whitespace-pre-wrap dark:border-neutral-800', LEVEL_CLS[l.level])}>
              {l.level === 'input' ? '> ' : l.level === 'result' ? '< ' : ''}
              {l.text}
            </div>
          ))
        )}
        <div ref={end} />
      </div>
      <div className="flex items-end gap-1 border-t border-neutral-200 p-1.5 dark:border-neutral-700">
        <label className="sr-only" htmlFor="js-console-input">
          {tr('viewer.jsConsolePanel.javascriptToRun')}
        </label>
        <textarea
          id="js-console-input"
          rows={Math.min(5, Math.max(1, input.split('\n').length))}
          className="min-h-7 flex-1 resize-none rounded-md border border-neutral-300 bg-white px-2 py-1 font-mono text-xs outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-500/30 disabled:opacity-50 dark:border-neutral-600 dark:bg-neutral-900"
          placeholder={enabled ? 'this.getField("Total").value' : tr('viewer.jsConsolePanel.documentJavascriptIsOff')}
          disabled={!enabled}
          value={input}
          spellCheck={false}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            e.stopPropagation()
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault()
              void run()
            } else if (e.key === 'ArrowUp' && !input.includes('\n') && history.current.length) {
              e.preventDefault()
              hpos.current = Math.min(history.current.length - 1, hpos.current + 1)
              setInput(history.current[hpos.current])
            } else if (e.key === 'ArrowDown' && !input.includes('\n') && hpos.current >= 0) {
              e.preventDefault()
              hpos.current -= 1
              setInput(hpos.current >= 0 ? history.current[hpos.current] : '')
            }
          }}
        />
        <button type="button" className={smallBtn} onClick={() => void run()} disabled={!enabled || busy || !input.trim()} aria-label={tr('common.run')}>
          <Play size={13} />
        </button>
        <button type="button" className={smallBtn} onClick={clearConsole} aria-label={tr('viewer.jsConsolePanel.clearTheConsole')} title={tr('viewer.jsConsolePanel.clearTheConsole')}>
          <Trash size={13} />
        </button>
      </div>
    </div>
  )
}

function DebuggerTab() {
  const tr = useT()
  const scripts = useDocScripts()
  const seen = useJsUi((s) => s.seen)
  const paused = useJsUi((s) => s.paused)
  const breakpoints = useJsUi((s) => s.breakpoints)
  const list = useMemo(() => allScripts(scripts, seen), [scripts, seen])
  const [picked, setPicked] = useState<string | null>(null)
  const key = paused && list.some((s) => s.key === paused.key) ? paused.key : (picked ?? list[0]?.key ?? null)
  const script = list.find((s) => s.key === key) ?? null
  const hookLines = useMemo(() => new Set(script ? instrument(script.code, script.key).lines : []), [script])
  const current = useRef<HTMLLIElement>(null)
  useEffect(() => {
    current.current?.scrollIntoView({ block: 'center' })
  }, [paused?.line, paused?.key])

  if (!list.length) return <p className="p-4 text-center text-xs text-neutral-500">{scripts ? tr('viewer.jsConsolePanel.thisDocumentHasNoJavascript') : tr('viewer.jsConsolePanel.readingTheDocumentScripts')}</p>
  const lines = script?.code.split('\n') ?? []
  const bps = (key && breakpoints[key]) || []
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex items-center gap-1 p-1.5">
        <label className="sr-only" htmlFor="js-dbg-script">
          {tr('viewer.jsConsolePanel.script')}
        </label>
        <select id="js-dbg-script" className="h-7 min-w-0 flex-1 rounded-md border border-neutral-300 bg-white px-1 text-xs dark:border-neutral-600 dark:bg-neutral-900" value={key ?? ''} onChange={(e) => setPicked(e.target.value)}>
          {list.map((s) => (
            <option key={s.key} value={s.key}>
              {s.label}
            </option>
          ))}
        </select>
        <button type="button" className={smallBtn} disabled={!key || !!paused} onClick={() => key && void runScriptByKey(key)} title={tr('viewer.jsConsolePanel.runThisScriptNow')}>
          <Play size={13} /> {tr('common.run')}
        </button>
      </div>
      <p className="px-2 pb-1 text-[11px] text-neutral-500">{tr('viewer.jsConsolePanel.clickALineNumberTo')}</p>
      <ol className="min-h-0 flex-1 overflow-auto border-t border-neutral-200 font-mono text-xs dark:border-neutral-700" aria-label={tr('viewer.jsConsolePanel.scriptSource')}>
        {lines.map((text, i) => {
          const n = i + 1
          const can = hookLines.has(n)
          const on = bps.includes(n)
          const here = paused?.key === key && paused.line === n
          return (
            <li key={n} ref={here ? current : undefined} className={clsx('flex', here && 'bg-amber-100 dark:bg-amber-900/40')} aria-current={here ? 'step' : undefined}>
              <button
                type="button"
                disabled={!can}
                onClick={() => key && toggleBreakpoint(key, n)}
                aria-label={on ? tr('viewer.jsConsolePanel.removeBreakpointAtLineN', { n }) : tr('viewer.jsConsolePanel.addBreakpointAtLineN', { n })}
                aria-pressed={on}
                className={clsx('relative w-10 shrink-0 pr-1.5 text-right text-neutral-400 tabular-nums select-none hover:text-neutral-700 disabled:cursor-default disabled:hover:text-neutral-400 dark:hover:text-neutral-200', on && 'font-bold text-red-600!')}
              >
                {on && <span className="absolute top-1/2 left-1 h-2 w-2 -translate-y-1/2 rounded-full bg-red-600" aria-hidden />}
                {n}
              </button>
              <code className="min-w-0 flex-1 pr-2 break-all whitespace-pre-wrap">{text || ' '}</code>
            </li>
          )
        })}
      </ol>
    </div>
  )
}

function WatchTab() {
  const tr = useT()
  const watches = useJsUi((s) => s.watches)
  const paused = useJsUi((s) => s.paused)
  const [expr, setExpr] = useState('')
  const add = () => {
    const e = expr.trim()
    if (!e || watches.includes(e)) return
    useJsUi.setState({ watches: [...watches, e] })
    setExpr('')
  }
  const valueOf = (w: string) => paused?.watches.find((x) => x.expr === w)?.value
  return (
    <div className="h-full min-h-0 overflow-auto p-2 text-xs">
      <form
        className="mb-2 flex gap-1"
        onSubmit={(e) => {
          e.preventDefault()
          add()
        }}
      >
        <label className="sr-only" htmlFor="js-watch-input">
          {tr('viewer.jsConsolePanel.watchExpression')}
        </label>
        <input id="js-watch-input" className="h-7 min-w-0 flex-1 rounded-md border border-neutral-300 bg-white px-2 font-mono dark:border-neutral-600 dark:bg-neutral-900" placeholder="getField('Total').value" value={expr} onChange={(e) => setExpr(e.target.value)} onKeyDown={(e) => e.stopPropagation()} />
        <button type="submit" className={smallBtn} disabled={!expr.trim()} aria-label={tr('viewer.jsConsolePanel.addWatch')}>
          <Plus size={13} />
        </button>
      </form>
      {watches.length === 0 && <p className="mb-2 text-neutral-500">{tr('viewer.jsConsolePanel.addExpressionsToEvaluateWhenever')}</p>}
      <ul className="mb-3 space-y-0.5">
        {watches.map((w) => (
          <li key={w} className="flex items-center gap-1 rounded px-1 py-0.5 hover:bg-neutral-100 dark:hover:bg-neutral-800">
            <code className="min-w-0 shrink truncate font-mono">{w}</code>
            <span className="text-neutral-400">=</span>
            <code className="min-w-0 flex-1 truncate font-mono text-emerald-700 dark:text-emerald-300">{paused ? (valueOf(w) ?? '') : 'not paused'}</code>
            <button type="button" className="rounded p-0.5 text-neutral-400 hover:text-red-600" aria-label={tr('viewer.jsConsolePanel.removeWatchW', { w })} onClick={() => useJsUi.setState({ watches: watches.filter((x) => x !== w) })}>
              <X size={12} />
            </button>
          </li>
        ))}
      </ul>
      {paused ? (
        <>
          <VarTable title="event" vars={paused.event} />
          <VarTable title={tr('viewer.jsConsolePanel.documentGlobals')} vars={paused.globals} />
        </>
      ) : (
        <p className="text-neutral-500">{tr('viewer.jsConsolePanel.eventValuesAndTheDocuments')}</p>
      )}
    </div>
  )
}

function VarTable({ title, vars }: { title: string; vars: Record<string, string> }) {
  const tr = useT()
  const entries = Object.entries(vars)
  return (
    <section className="mb-3">
      <h3 className="mb-1 text-[11px] font-semibold tracking-wide text-neutral-500 uppercase">{title}</h3>
      {entries.length === 0 ? (
        <p className="text-neutral-500">{tr('common.none')}</p>
      ) : (
        <table className="w-full table-fixed font-mono">
          <tbody>
            {entries.map(([k, v]) => (
              <tr key={k} className="border-b border-neutral-100 dark:border-neutral-800">
                <td className="w-2/5 truncate py-0.5 pr-2 text-sky-700 dark:text-sky-300">{k}</td>
                <td className="truncate py-0.5">{v}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  )
}

/** The console floating over the viewer (opened from the Fill & Sign bar or by console.show()). */
export function JsConsoleDock() {
  const tr = useT()
  const open = useJsUi((s) => s.consoleOpen)
  if (!open || typeof document === 'undefined') return null
  return createPortal(
    <section
      aria-label={tr('viewer.jsConsolePanel.javascriptConsole')}
      className="fixed right-2 bottom-2 left-2 z-40 flex h-[min(420px,60vh)] flex-col overflow-hidden rounded-xl border border-neutral-200 bg-white shadow-2xl sm:left-auto sm:w-[440px] dark:border-neutral-700 dark:bg-neutral-900 dark:text-neutral-100"
      onKeyDown={(e) => {
        if (e.key === 'Escape') setConsoleOpen(false)
      }}
    >
      <header className="flex items-center gap-2 border-b border-neutral-200 px-3 py-1.5 dark:border-neutral-700">
        <SquareTerminal size={15} className="text-brand-600" aria-hidden />
        <h2 className="text-sm font-semibold">JavaScript</h2>
        <button type="button" className="ml-auto rounded-md p-1 text-neutral-500 hover:bg-neutral-100 hover:text-neutral-900 dark:hover:bg-neutral-800 dark:hover:text-white" aria-label={tr('viewer.jsConsolePanel.closeTheJavascriptConsole')} onClick={() => setConsoleOpen(false)}>
          <X size={16} />
        </button>
      </header>
      <div className="min-h-0 flex-1">
        <JsConsolePanel />
      </div>
    </section>,
    document.body,
  )
}
