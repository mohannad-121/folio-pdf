/**
 * Page side of the sandbox: one Web Worker per open document, a request/response channel to it,
 * and the handlers for what document code may ask of the page (alerts, questions, opening a web
 * page after confirmation, debugger pauses, console output).
 */
import { translate } from '../../lib/i18n'
import { jsAlert, jsConfirm, jsResponse, STOP_SCRIPTS } from './dialogs'
import type { DialogRequest, FromWorker, RunRequest, RunResult, ToWorker } from './protocol'
import { log, useJsUi, waitForDebugCommand } from './state'

/** http(s) and mailto only; anything else (javascript:, file:, data:...) is refused. */
export function safeExternalUrl(raw: string): URL | null {
  try {
    const u = new URL(raw.trim(), window.location.href)
    return u.protocol === 'http:' || u.protocol === 'https:' || u.protocol === 'mailto:' ? u : null
  } catch {
    return null
  }
}

/** Ask, then open a web page in a new tab (app.launchURL, URI actions). */
export async function openExternal(raw: string): Promise<boolean> {
  const u = safeExternalUrl(raw)
  if (!u) {
    log('warn', translate('viewer.jsRuntime.blockedLink', { address: raw.slice(0, 200) }))
    return false
  }
  const ok = await jsConfirm({ title: translate('viewer.jsRuntime.openWebPageTitle'), msg: translate('viewer.jsRuntime.openWebPageMsg'), detail: u.href, ok: translate('viewer.jsRuntime.open') })
  if (ok) window.open(u.href, '_blank', 'noopener,noreferrer')
  return ok
}

type RunInput = Omit<RunRequest, 'type' | 'id'>

export class JsRuntime {
  readonly fileId: string
  private worker: Worker
  private nextId = 1
  private waiting = new Map<number, (r: RunResult) => void>()
  private disposed = false
  readonly ready: Promise<void>
  private readyResolve!: () => void
  private readyReject!: (e: Error) => void

  constructor(fileId: string) {
    this.fileId = fileId
    this.ready = new Promise((res, rej) => {
      this.readyResolve = res
      this.readyReject = rej
    })
    this.worker = new Worker(new URL('./sandbox.worker.ts', import.meta.url), { type: 'module', name: 'folio-pdf-js' })
    this.worker.onmessage = (ev: MessageEvent<FromWorker>) => void this.onMessage(ev.data)
    this.worker.onerror = (ev) => {
      ev.preventDefault()
      this.readyReject(new Error(ev.message || translate('viewer.jsRuntime.sandboxCouldNotStart')))
      this.failAll(ev.message || translate('viewer.jsRuntime.sandboxStopped'))
    }
  }

  private send(msg: ToWorker): void {
    if (!this.disposed) this.worker.postMessage(msg)
  }

  private failAll(message: string): void {
    for (const [, resolve] of this.waiting) resolve({ ok: false, rc: true, value: '', change: '', changes: { values: {}, props: {} }, effects: [], error: { kind: 'internal', message }, ms: 0 })
    this.waiting.clear()
  }

  private async onMessage(msg: FromWorker): Promise<void> {
    switch (msg.type) {
      case 'ready':
        this.readyResolve()
        return
      case 'fatal':
        this.readyReject(new Error(msg.message))
        this.failAll(msg.message)
        return
      case 'result': {
        const resolve = this.waiting.get(msg.id)
        this.waiting.delete(msg.id)
        resolve?.(msg.result)
        return
      }
      case 'console':
        log(msg.level, msg.text)
        return
      case 'console-ctl':
        if (msg.action === 'clear') useJsUi.setState({ console: [] })
        else useJsUi.setState({ consoleOpen: msg.action === 'show' })
        return
      case 'request': {
        const value = await this.handle(msg.request, msg.reqId)
        this.send({ type: 'reply', reqId: msg.reqId, value })
      }
    }
  }

  /** Set once the user chose "Stop scripts" in a script dialog: every later dialog request from
   * this document stops its script instead of showing anything (no endless alert loops). */
  private dialogsBlocked = false

  private stopReply(): unknown {
    if (!this.dialogsBlocked) log('warn', "Stopped the document's JavaScript. Further dialogs from this document are blocked until it is reopened.")
    this.dialogsBlocked = true
    return { __stop: true }
  }

  private async handle(r: DialogRequest, reqId: number): Promise<unknown> {
    switch (r.kind) {
      case 'alert': {
        if (this.dialogsBlocked) return this.stopReply()
        const v = await jsAlert({ msg: r.msg, title: r.title, icon: r.icon, type: r.type })
        return v === STOP_SCRIPTS ? this.stopReply() : v
      }
      case 'response': {
        if (this.dialogsBlocked) return this.stopReply()
        const v = await jsResponse({ question: r.question, title: r.title, default: r.default, password: r.password, label: r.label })
        return v === STOP_SCRIPTS ? this.stopReply() : v
      }
      case 'launch':
        await openExternal(r.url)
        return null
      case 'pause':
        return waitForDebugCommand({ ...r.info, reqId, fileId: this.fileId })
    }
  }

  /** Run one script; never rejects (errors come back in the result). */
  run(input: RunInput): Promise<RunResult> {
    if (this.disposed) return Promise.resolve({ ok: false, rc: true, value: '', change: '', changes: { values: {}, props: {} }, effects: [], error: { kind: 'internal', message: translate('viewer.jsRuntime.sandboxClosed') }, ms: 0 })
    const id = this.nextId++
    return new Promise((resolve) => {
      this.waiting.set(id, resolve)
      this.send({ type: 'run', id, ...input })
    })
  }

  reset(): void {
    this.send({ type: 'reset' })
  }

  dispose(): void {
    if (this.disposed) return
    this.failAll(translate('viewer.jsRuntime.sandboxClosed'))
    this.disposed = true
    this.worker.terminate()
  }
}
