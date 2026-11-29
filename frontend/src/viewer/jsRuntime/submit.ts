/**
 * SubmitForm: send the form's values to a URL as FDF, XFDF, HTML (form-urlencoded) or PDF, the
 * way Acrobat does for a submit button (or `this.submitForm()` in a script). Used by push buttons
 * whether or not document JavaScript is enabled, and by the form-distribution collector.
 *
 * The user always confirms first (the address is shown). Only http(s) URLs are allowed; requests
 * to another origin are sent without cookies.
 */
import { downloadUrl, runTool } from '../../lib/api'
import { translate } from '../../lib/i18n'
import { fillFieldsOf, valuesOf, type FillField } from '../fillForm'
import { useViewer } from '../store'
import { jsConfirm } from './dialogs'

export type SubmitFormat = 'fdf' | 'xfdf' | 'html' | 'pdf'

type Values = Record<string, string | boolean>

function pdfString(s: string): string {
  if (/^[\x20-\x7e]*$/.test(s)) return '(' + s.replace(/[\\()]/g, (c) => '\\' + c) + ')'
  let hex = 'FEFF'
  for (const ch of s) {
    const cp = ch.codePointAt(0) ?? 0
    if (cp > 0xffff) {
      const v = cp - 0x10000
      hex += (0xd800 + (v >> 10)).toString(16).padStart(4, '0') + (0xdc00 + (v & 0x3ff)).toString(16).padStart(4, '0')
    } else hex += cp.toString(16).padStart(4, '0')
  }
  return '<' + hex.toUpperCase() + '>'
}

function pdfName(s: string): string {
  return '/' + s.replace(/[^A-Za-z0-9_.-]/g, (c) => '#' + c.charCodeAt(0).toString(16).padStart(2, '0').toUpperCase())
}

function xml(s: string): string {
  return s.replace(/[<>&"']/g, (c) => ({ '<': '&lt;', '>': '&gt;', '&': '&amp;', '"': '&quot;', "'": '&apos;' })[c] ?? c)
}

function checkboxOn(fields: FillField[], name: string): string {
  return fields.find((f) => f.name === name && f.type === 'checkbox')?.exportValue || 'Yes'
}

export function buildFdf(values: Values, fields: FillField[], fileName: string): string {
  const rows = Object.entries(values).map(([k, v]) => `<< /T ${pdfString(k)} /V ${typeof v === 'boolean' ? pdfName(v ? checkboxOn(fields, k) : 'Off') : pdfString(v)} >>`)
  return `%FDF-1.2\n1 0 obj\n<< /FDF << /Fields [\n${rows.join('\n')}\n] /F ${pdfString(fileName)} >> >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n`
}

export function buildXfdf(values: Values, fields: FillField[], fileName: string): string {
  const rows = Object.entries(values).map(([k, v]) => `<field name="${xml(k)}"><value>${xml(typeof v === 'boolean' ? (v ? checkboxOn(fields, k) : 'Off') : v)}</value></field>`)
  return `<?xml version="1.0" encoding="UTF-8"?>\n<xfdf xmlns="http://ns.adobe.com/xfdf/" xml:space="preserve"><f href="${xml(fileName)}"/><fields>${rows.join('')}</fields></xfdf>\n`
}

export function buildHtml(values: Values, fields: FillField[]): string {
  const p = new URLSearchParams()
  for (const [k, v] of Object.entries(values)) {
    if (v === false) continue // unchecked boxes are not sent, like an HTML form
    p.append(k, v === true ? checkboxOn(fields, k) : v)
  }
  return p.toString()
}

/** The values to send: every fillable field, or only `names` (and their children). */
export function submitValues(names?: string[] | null): { values: Values; fields: FillField[] } {
  const s = useViewer.getState()
  const fields = fillFieldsOf(s)
  const all = valuesOf(fields, s)
  const values: Values = {}
  for (const f of fields) {
    if (!['text', 'checkbox', 'radio', 'combobox', 'listbox'].includes(f.type) || f.name in values) continue
    if (names?.length && !names.some((n) => f.name === n || f.name.startsWith(n + '.'))) continue
    values[f.name] = all[f.name] ?? ''
  }
  return { values, fields }
}

export function resolveSubmitUrl(raw: string): URL | null {
  try {
    const u = new URL(raw.trim(), window.location.href)
    return u.protocol === 'http:' || u.protocol === 'https:' ? u : null
  } catch {
    return null
  }
}

/** Ask, build the body and POST it. Resolves with a short status for a toast. */
export async function submitForm(rawUrl: string, format: SubmitFormat, names?: string[] | null): Promise<{ ok: boolean; message: string }> {
  const url = resolveSubmitUrl(rawUrl || '')
  if (!url) return { ok: false, message: rawUrl ? translate('viewer.jsRuntime.submit.cannotSendTo', { address: rawUrl.slice(0, 120) }) : translate('viewer.jsRuntime.submit.noAddress') }
  const sameOrigin = url.origin === window.location.origin
  const okToSend = await jsConfirm({
    title: translate('viewer.jsRuntime.submit.confirmTitle'),
    msg: sameOrigin ? translate('viewer.jsRuntime.submit.willBeSentTo') : translate('viewer.jsRuntime.submit.willBeSentToOtherSite'),
    detail: url.href,
    ok: translate('viewer.jsRuntime.submit.send'),
  })
  if (!okToSend) return { ok: false, message: translate('viewer.jsRuntime.submit.notSent') }
  const s = useViewer.getState()
  const { values, fields } = submitValues(names)
  const fileName = s.info?.file.name ?? 'form.pdf'
  let body: BodyInit
  let ctype: string
  if (format === 'pdf') {
    if (!s.fileId) return { ok: false, message: translate('viewer.jsRuntime.submit.openFirst') }
    const res = await runTool('/api/forms/fill', { file_id: s.fileId, password: s.password, values })
    const out = res.outputs[0]
    if (!out) return { ok: false, message: translate('viewer.jsRuntime.submit.buildFailed') }
    body = await (await fetch(downloadUrl(out), { credentials: 'include' })).blob()
    ctype = 'application/pdf'
  } else if (format === 'xfdf') {
    body = buildXfdf(values, fields, fileName)
    ctype = 'application/vnd.adobe.xfdf'
  } else if (format === 'html') {
    body = buildHtml(values, fields)
    ctype = 'application/x-www-form-urlencoded'
  } else {
    body = buildFdf(values, fields, fileName)
    ctype = 'application/vnd.fdf'
  }
  try {
    const r = await fetch(url.href, { method: 'POST', body, headers: { 'Content-Type': ctype, Accept: 'application/json, text/html;q=0.5' }, credentials: sameOrigin ? 'same-origin' : 'omit', mode: 'cors' })
    if (r.ok) return { ok: true, message: translate('viewer.jsRuntime.submit.sent') }
    let detail = ''
    try {
      const j = (await r.json()) as { detail?: { message?: string } | string }
      detail = typeof j.detail === 'string' ? j.detail : (j.detail?.message ?? '')
    } catch {
      // not JSON
    }
    return { ok: false, message: detail || translate('viewer.jsRuntime.submit.refused', { status: r.status }) }
  } catch {
    if (sameOrigin) return { ok: false, message: translate('viewer.jsRuntime.submit.unreachableServer') }
    // Most form collectors send no CORS headers, so the browser blocks a readable cross-origin
    // POST. Acrobat posts regardless; do the same with an opaque (no-cors) request. The body
    // keeps its type through the Blob; the reply cannot be read, so say so honestly.
    try {
      const blob = body instanceof Blob ? body : new Blob([body as string], { type: ctype })
      await fetch(url.href, { method: 'POST', body: blob, credentials: 'omit', mode: 'no-cors' })
      return { ok: true, message: translate('viewer.jsRuntime.submit.sentOpaque', { host: url.host }) }
    } catch {
      return { ok: false, message: translate('viewer.jsRuntime.submit.unreachableHost', { host: url.host }) }
    }
  }
}
