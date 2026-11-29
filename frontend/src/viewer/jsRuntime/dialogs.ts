/**
 * Dialogs that document scripts can open: app.alert, app.response and the confirmation before
 * app.launchURL (or a URI / SubmitForm action) leaves the document. They are rendered by a small
 * host component mounted on demand, so the runtime can await them from anywhere.
 *
 * Every dialog says it comes from the document, so a script cannot pass itself off as AM PDF Editor.
 */
import { createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { STOP_SCRIPTS, useDialogQueue, type PendingDialog } from './dialogStore'
import JsDialogHost from './JsDialogs'

let nextId = 1
let mounted = false

function mount(): void {
  if (mounted || typeof document === 'undefined') return
  mounted = true
  const el = document.createElement('div')
  el.setAttribute('data-folio-js-dialogs', '')
  document.body.appendChild(el)
  createRoot(el).render(createElement(JsDialogHost))
}

function push(p: PendingDialog): void {
  mount()
  useDialogQueue.setState((s) => ({ items: [...s.items, p] }))
}

export { STOP_SCRIPTS }

/** app.alert: resolves with the button number (1 OK, 2 Cancel, 3 No, 4 Yes), or STOP_SCRIPTS. */
export function jsAlert(o: { msg: string; title?: string; icon?: number; type?: number }): Promise<number | typeof STOP_SCRIPTS> {
  return new Promise((resolve) => push({ id: nextId++, kind: 'alert', msg: o.msg, title: o.title ?? '', icon: o.icon ?? 0, type: o.type ?? 0, resolve }))
}

/** app.response: resolves with the text, null when cancelled, or STOP_SCRIPTS. */
export function jsResponse(o: { question: string; title?: string; default?: string; password?: boolean; label?: string }): Promise<string | null | typeof STOP_SCRIPTS> {
  return new Promise((resolve) => push({ id: nextId++, kind: 'response', question: o.question, title: o.title ?? '', def: o.default ?? '', password: !!o.password, label: o.label ?? '', resolve }))
}

/** A yes/no confirmation (leaving the document, sending form data). */
export function jsConfirm(o: { title: string; msg: string; detail?: string; ok?: string }): Promise<boolean> {
  return new Promise((resolve) => push({ id: nextId++, kind: 'confirm', title: o.title, msg: o.msg, detail: o.detail ?? '', ok: o.ok ?? 'Continue', resolve }))
}
