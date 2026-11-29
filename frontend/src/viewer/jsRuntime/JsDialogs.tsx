/** Renders the dialogs document scripts open (queued in dialogStore.ts, opened via dialogs.ts). */
import { useEffect, useRef, useState } from 'react'
import { FileCode, Info, OctagonX, TriangleExclamationPoint } from 'lucide-react'
import { btnCls, btnPrimaryCls, Dialog, inputCls } from '../components/ui'
import { dialogDone as done, STOP_SCRIPTS, useDialogQueue, type PendingDialog as Pending } from './dialogStore'
import { translate, useT } from '../../lib/i18n'

const ALERT_BUTTONS: Record<number, { label: string; value: number }[]> = {
  0: [{ label: 'OK', value: 1 }],
  1: [
    { get label() { return translate('common.cancel') }, value: 2 },
    { label: 'OK', value: 1 },
  ],
  2: [
    { get label() { return translate('common.no') }, value: 3 },
    { get label() { return translate('common.yes') }, value: 4 },
  ],
  3: [
    { get label() { return translate('common.cancel') }, value: 2 },
    { get label() { return translate('common.no') }, value: 3 },
    { get label() { return translate('common.yes') }, value: 4 },
  ],
}

export default function JsDialogHost() {
  const item = useDialogQueue((s) => s.items[0])
  if (!item) return null
  return <OneDialog key={item.id} item={item} />
}

function Origin() {
  const tr = useT()
  return (
    <p className="mb-3 inline-flex items-center gap-1.5 rounded-md bg-amber-50 px-2 py-1 text-xs text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
      <FileCode size={13} aria-hidden /> {tr('viewer.jsRuntime.jsDialogs.messageFromTheDocumentsJavascript')}
    </p>
  )
}

/** Way out of a script that opens dialog after dialog: stops it and blocks further dialogs. */
function StopScripts({ onStop }: { onStop: () => void }) {
  const tr = useT()
  return (
    <button type="button" className={`${btnCls} mr-auto`} onClick={onStop} title={tr('viewer.jsRuntime.jsDialogs.stopTheRunningScriptAnd')}>
      <OctagonX size={14} aria-hidden /> {tr('viewer.jsRuntime.jsDialogs.stopScripts')}
    </button>
  )
}

function OneDialog({ item }: { item: Pending }) {
  const tr = useT()
  const [text, setText] = useState(item.kind === 'response' ? item.def : '')
  const input = useRef<HTMLInputElement>(null)
  const primary = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    const t = window.setTimeout(() => (input.current ?? primary.current)?.focus(), 20)
    return () => window.clearTimeout(t)
  }, [])

  if (item.kind === 'alert') {
    const buttons = ALERT_BUTTONS[item.type] ?? ALERT_BUTTONS[0]
    const cancel = buttons.find((b) => b.value === 2 || b.value === 3)?.value ?? 1
    const close = (v: number | typeof STOP_SCRIPTS) => {
      done(item.id)
      item.resolve(v)
    }
    const Icon = item.icon === 0 || item.icon === 1 ? TriangleExclamationPoint : Info
    return (
      <Dialog
        title={item.title || tr('viewer.jsRuntime.jsDialogs.documentMessage')}
        onClose={() => close(cancel)}
        footer={
          <>
            <StopScripts onStop={() => close(STOP_SCRIPTS)} />
            {buttons.map((b, i) => (
              <button key={b.value} ref={i === buttons.length - 1 ? primary : undefined} type="button" className={i === buttons.length - 1 ? btnPrimaryCls : btnCls} onClick={() => close(b.value)}>
                {b.label}
              </button>
            ))}
          </>
        }
      >
        <Origin />
        <div className="flex gap-3">
          <Icon size={20} className={item.icon === 0 ? 'shrink-0 text-red-600' : item.icon === 1 ? 'shrink-0 text-amber-600' : 'shrink-0 text-brand-600'} aria-hidden />
          <p className="text-sm break-words whitespace-pre-wrap">{item.msg}</p>
        </div>
      </Dialog>
    )
  }
  if (item.kind === 'response') {
    const close = (v: string | null | typeof STOP_SCRIPTS) => {
      done(item.id)
      item.resolve(v)
    }
    return (
      <Dialog
        title={item.title || tr('viewer.jsRuntime.jsDialogs.documentQuestion')}
        onClose={() => close(null)}
        footer={
          <>
            <StopScripts onStop={() => close(STOP_SCRIPTS)} />
            <button type="button" className={btnCls} onClick={() => close(null)}>
              {tr('common.cancel')}
            </button>
            <button type="button" className={btnPrimaryCls} onClick={() => close(text)}>
              {tr('viewer.jsRuntime.jsDialogs.ok')}
            </button>
          </>
        }
      >
        <Origin />
        <form
          onSubmit={(e) => {
            e.preventDefault()
            close(text)
          }}
        >
          <label className="block text-sm">
            <span className="mb-2 block break-words whitespace-pre-wrap">{item.question}</span>
            {item.label && <span className="mb-1 block text-xs text-neutral-500">{item.label}</span>}
            <input ref={input} className={inputCls} type={item.password ? 'password' : 'text'} value={text} onChange={(e) => setText(e.target.value)} autoComplete="off" />
          </label>
        </form>
      </Dialog>
    )
  }
  const close = (v: boolean) => {
    done(item.id)
    item.resolve(v)
  }
  return (
    <Dialog
      title={item.title}
      onClose={() => close(false)}
      footer={
        <>
          <button type="button" className={btnCls} onClick={() => close(false)}>
            {tr('common.cancel')}
          </button>
          <button ref={primary} type="button" className={btnPrimaryCls} onClick={() => close(true)}>
            {item.ok}
          </button>
        </>
      }
    >
      <p className="text-sm">{item.msg}</p>
      {item.detail && <p className="mt-2 rounded-md bg-neutral-100 px-2 py-1.5 font-mono text-xs break-all dark:bg-neutral-800">{item.detail}</p>}
    </Dialog>
  )
}
