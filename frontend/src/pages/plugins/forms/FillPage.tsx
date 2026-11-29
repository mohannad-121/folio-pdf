/**
 * Public form page (/f/:token): the distributed PDF rendered with pdf.js, native inputs over its
 * fields (text, multi-line, check boxes, radio buttons, lists and combo boxes), then Submit sends
 * the values to the form's collector. No account is needed; the token is the recipient's
 * personal link. Values typed before in this browser are offered as suggestions.
 */
import clsx from 'clsx'
import { CircleCheck, Clock, FileText, LoaderCircle, Lock, Send } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { useParams } from 'react-router-dom'
import { Button } from '../../../components/ui'
import { isRememberable, recordValues, suggestionsFor } from '../../../viewer/formHistory'
import { AnnotationMode, getPage, loadDocument, type PDFDocumentProxy } from '../../../viewer/pdfjs'
import { errorMessage, getPublicForm, getPublicPdf, markPublicOpened, submitPublic, type PublicForm } from './formsClient'
import { useT } from '../../../lib/i18n'

type Value = string | boolean | string[]

interface Widget {
  id: string
  name: string
  kind: 'text' | 'checkbox' | 'radio' | 'select' | 'list' | 'other'
  rect: number[]
  exportValue: string
  options: { value: string; label: string }[]
  multiline: boolean
  maxLen: number | null
  readonly: boolean
  required: boolean
  label: string
  initial: Value
}

interface RawAnnot {
  id: string
  subtype: string
  fieldName?: string
  fieldType?: string
  rect: number[]
  checkBox?: boolean
  radioButton?: boolean
  pushButton?: boolean
  exportValue?: string
  buttonValue?: string
  fieldValue?: unknown
  options?: { exportValue: string; displayValue: string }[]
  multiLine?: boolean
  maxLen?: number
  readOnly?: boolean
  required?: boolean
  combo?: boolean
  multiSelect?: boolean
  hidden?: boolean
  alternativeText?: string
}

function toWidget(a: RawAnnot): Widget | null {
  if (a.subtype !== 'Widget' || !a.fieldName || a.hidden) return null
  const base = { id: a.id, name: a.fieldName, rect: a.rect, readonly: !!a.readOnly, required: !!a.required, label: a.alternativeText || a.fieldName, multiline: !!a.multiLine, maxLen: a.maxLen || null, options: [] as Widget['options'], exportValue: '' }
  if (a.fieldType === 'Tx') return { ...base, kind: 'text', initial: typeof a.fieldValue === 'string' ? a.fieldValue : '' }
  if (a.fieldType === 'Btn' && a.checkBox) {
    const ev = a.exportValue || 'Yes'
    return { ...base, kind: 'checkbox', exportValue: ev, initial: a.fieldValue === ev || (a.fieldValue != null && a.fieldValue !== 'Off' && a.fieldValue !== '') }
  }
  if (a.fieldType === 'Btn' && a.radioButton) return { ...base, kind: 'radio', exportValue: a.buttonValue || 'Yes', initial: typeof a.fieldValue === 'string' && a.fieldValue !== 'Off' ? a.fieldValue : '' }
  if (a.fieldType === 'Ch') {
    const options = (a.options ?? []).map((o) => ({ value: o.exportValue, label: o.displayValue || o.exportValue }))
    const v = Array.isArray(a.fieldValue) ? a.fieldValue.map(String) : typeof a.fieldValue === 'string' ? a.fieldValue : ''
    return { ...base, kind: a.combo ? 'select' : 'list', options, initial: a.multiSelect ? v : Array.isArray(v) ? (v[0] ?? '') : v }
  }
  return null
}

export default function FillPage() {
  const t = useT()
  const { token = '' } = useParams()
  const [form, setForm] = useState<PublicForm | null>(null)
  const [doc, setDoc] = useState<PDFDocumentProxy | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [widgets, setWidgets] = useState<Record<number, Widget[]>>({})
  const [values, setValues] = useState<Record<string, Value>>({})
  const [submitting, setSubmitting] = useState(false)
  const [done, setDone] = useState<string | null>(null)
  const [missing, setMissing] = useState<Set<string>>(new Set())
  const [width, setWidth] = useState(800)
  const box = useRef<HTMLDivElement>(null)

  useEffect(() => {
    let live = true
    ;(async () => {
      try {
        const f = await getPublicForm(token)
        if (!live) return
        setForm(f)
        const d = await loadDocument(await getPublicPdf(f))
        if (!live) return
        void markPublicOpened(f)
        const all: Record<number, Widget[]> = {}
        const init: Record<string, Value> = {}
        for (let p = 1; p <= d.numPages; p++) {
          const page = await getPage(d, p)
          const annots = (await page.getAnnotations()) as RawAnnot[]
          all[p] = annots.map(toWidget).filter((w): w is Widget => !!w)
          for (const w of all[p]) {
            if (w.kind === 'radio') {
              if (!(w.name in init) || w.initial) init[w.name] = w.initial
            } else if (!(w.name in init)) init[w.name] = w.initial
          }
        }
        setWidgets(all)
        setValues(init)
        setDoc(d)
      } catch (e) {
        if (live) setError(errorMessage(e))
      }
    })()
    return () => {
      live = false
    }
  }, [token])

  useEffect(() => {
    const el = box.current
    if (!el) return
    const ro = new ResizeObserver(() => setWidth(Math.min(1000, el.clientWidth)))
    ro.observe(el)
    return () => ro.disconnect()
  }, [doc])

  const all = useMemo(() => Object.values(widgets).flat(), [widgets])
  const set = (name: string, v: Value) => {
    setValues((cur) => ({ ...cur, [name]: v }))
    if (missing.has(name)) {
      const next = new Set(missing)
      next.delete(name)
      setMissing(next)
    }
  }

  const submit = async () => {
    if (!form) return
    const empty = new Set(all.filter((w) => w.required && !w.readonly && (values[w.name] === '' || values[w.name] === false || values[w.name] == null || (Array.isArray(values[w.name]) && !(values[w.name] as string[]).length))).map((w) => w.name))
    setMissing(empty)
    if (empty.size) {
      document.querySelector<HTMLElement>(`[data-field="${CSS.escape([...empty][0])}"]`)?.focus()
      return
    }
    setSubmitting(true)
    try {
      const r = await submitPublic(form, values)
      recordValues(all.filter((w) => w.kind === 'text').map((w) => ({ name: w.name, tooltip: w.label, value: String(values[w.name] ?? '') })))
      setDone(r.submitted_at || new Date().toISOString())
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setSubmitting(false)
    }
  }

  if (error && !form)
    return (
      <Shell>
        <Notice icon={<Lock className="size-8 text-muted" />} title={t('forms.fillPage.thisFormIsNotAvailable')} text={error} />
      </Shell>
    )
  if (!form)
    return (
      <Shell>
        <Notice icon={<LoaderCircle className="size-8 animate-spin text-brand-600" />} title={t('forms.fillPage.openingTheForm')} />
      </Shell>
    )
  if (done)
    return (
      <Shell form={form}>
        <Notice icon={<CircleCheck className="size-10 text-emerald-600" />} title={t('forms.fillPage.thankYouYourResponseWas')} text={t('forms.fillPage.ownerNameReceivedYourAnswers', { owner_name: form.owner_name || t('forms.fillPage.theSender'), title: form.title, value: form.allow_resubmit ? t('forms.fillPage.youCanOpenThisLink') : '' })} />
      </Shell>
    )
  const closed = !form.can_submit
  return (
    <Shell form={form}>
      {closed && (
        <p className="mb-4 rounded-xl bg-amber-50 px-4 py-3 text-sm text-amber-800 dark:bg-amber-950/40 dark:text-amber-200" role="status">
          {form.closed ? t('forms.fillPage.thisFormIsClosedAnd') : t('forms.fillPage.youAlreadySubmittedThisForm')}
        </p>
      )}
      {form.status === 'responded' && !closed && <p className="mb-4 rounded-xl bg-sky-50 px-4 py-3 text-sm text-sky-800 dark:bg-sky-950/40 dark:text-sky-200">{t('forms.fillPage.youAlreadyRespondedSubmittingAgain')}</p>}
      <div ref={box} className="mx-auto w-full max-w-[1000px] space-y-6">
        {!doc ? (
          <Notice icon={<LoaderCircle className="size-8 animate-spin text-brand-600" />} title={t('forms.fillPage.loadingThePages')} />
        ) : (
          Array.from({ length: doc.numPages }, (_, i) => <FormPage key={i + 1} doc={doc} page={i + 1} width={width} widgets={widgets[i + 1] ?? []} values={values} onChange={set} disabled={closed || submitting} missing={missing} />)
        )}
      </div>
      {doc && !closed && (
        <div className="sticky bottom-0 mt-6 -mx-4 border-t border-border bg-surface/95 px-4 py-3 backdrop-blur">
          <div className="mx-auto flex max-w-[1000px] flex-wrap items-center gap-3">
            <p className="min-w-0 flex-1 text-sm text-muted" role="status">
              {error ? <span className="text-red-600 dark:text-red-400">{error}</span> : missing.size ? <span className="text-red-600 dark:text-red-400">{t('forms.fillPage.fillInTheSizeRequired', { size: missing.size, value: missing.size === 1 ? '' : 's' })}</span> : t('forms.fillPage.checkYourAnswersThenSubmit')}
            </p>
            <Button leftIcon={<Send />} loading={submitting} onClick={() => void submit()}>
              {t('forms.fillPage.submit')}
            </Button>
          </div>
        </div>
      )}
    </Shell>
  )
}

function Shell({ form, children }: { form?: PublicForm; children: React.ReactNode }) {
  const t = useT()
  return (
    <div className="min-h-dvh bg-surface-2 text-fg">
      <header className="border-b border-border bg-surface">
        <div className="mx-auto flex max-w-[1000px] items-start gap-3 px-4 py-4">
          <FileText className="mt-0.5 size-6 shrink-0 text-brand-600 dark:text-brand-300" aria-hidden />
          <div className="min-w-0 flex-1">
            <h1 className="truncate text-lg font-semibold">{form?.title || t('forms.fillPage.form')}</h1>
            {form && (
              <p className="text-xs text-muted">
                {form.owner_name ? t('forms.fillPage.fromOwnerName', { owner_name: form.owner_name }) : t('forms.fillPage.sentToYou')}
                {form.recipient.email ? t('forms.fillPage.forName', { name: form.recipient.name || form.recipient.email }) : ''}
                {form.deadline && (
                  <span className="ml-1 inline-flex items-center gap-1">
                    · <Clock className="size-3" aria-hidden /> {t('forms.fillPage.due')} {new Date(form.deadline).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })}
                  </span>
                )}
              </p>
            )}
            {form?.message && <p className="mt-2 text-sm whitespace-pre-wrap">{form.message}</p>}
          </div>
        </div>
      </header>
      <main className="px-4 py-6">{children}</main>
    </div>
  )
}

function Notice({ icon, title, text }: { icon: React.ReactNode; title: string; text?: string }) {
  return (
    <div className="mx-auto flex max-w-md flex-col items-center gap-3 py-16 text-center" role="status">
      {icon}
      <h2 className="text-lg font-semibold">{title}</h2>
      {text && <p className="text-sm text-muted">{text}</p>}
    </div>
  )
}

function FormPage({ doc, page, width, widgets, values, onChange, disabled, missing }: { doc: PDFDocumentProxy; page: number; width: number; widgets: Widget[]; values: Record<string, Value>; onChange: (n: string, v: Value) => void; disabled: boolean; missing: Set<string> }) {
  const t = useT()
  const canvas = useRef<HTMLCanvasElement>(null)
  const [vp, setVp] = useState<{ w: number; h: number; scale: number; toView: (r: number[]) => number[] } | null>(null)

  useEffect(() => {
    let live = true
    let task: { cancel: () => void; promise: Promise<unknown> } | null = null
    void getPage(doc, page).then((pg) => {
      if (!live || !canvas.current) return
      const base = pg.getViewport({ scale: 1 })
      const scale = width / base.width
      const viewport = pg.getViewport({ scale })
      const dpr = Math.min(2, window.devicePixelRatio || 1)
      const c = canvas.current
      c.width = Math.floor(viewport.width * dpr)
      c.height = Math.floor(viewport.height * dpr)
      c.style.width = `${viewport.width}px`
      c.style.height = `${viewport.height}px`
      const ctx = c.getContext('2d')
      if (!ctx) return
      task = pg.render({ canvas: c, canvasContext: ctx, viewport, transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : undefined, annotationMode: AnnotationMode.ENABLE_FORMS })
      task.promise.catch(() => {})
      setVp({ w: viewport.width, h: viewport.height, scale, toView: (r) => [...viewport.convertToViewportPoint(r[0], r[1]), ...viewport.convertToViewportPoint(r[2], r[3])] as number[] })
    })
    return () => {
      live = false
      task?.cancel()
    }
  }, [doc, page, width])

  return (
    <section aria-label={t('forms.fillPage.pagePage', { page })} className="relative mx-auto overflow-hidden rounded-sm bg-white shadow-md" style={vp ? { width: vp.w, height: vp.h } : { width, minHeight: width * 1.29 }}>
      <canvas ref={canvas} aria-hidden />
      {vp &&
        widgets.map((w) => {
          const [x1, y1, x2, y2] = vp.toView(w.rect)
          const left = Math.min(x1, x2)
          const top = Math.min(y1, y2)
          const wd = Math.abs(x2 - x1)
          const ht = Math.abs(y2 - y1)
          const fontSize = Math.max(9, Math.min(ht * 0.65, 14 * vp.scale))
          const style = { left, top, width: wd, height: ht, fontSize }
          const bad = missing.has(w.name)
          const cls = clsx('absolute box-border border bg-sky-50/80 px-0.5 text-neutral-900 outline-none focus:border-brand-600 focus:bg-white focus:ring-2 focus:ring-brand-500/40 disabled:cursor-not-allowed disabled:opacity-70', bad ? 'border-red-500 bg-red-50/90' : 'border-brand-400/60')
          const common = { 'data-field': w.name, 'aria-label': w.label, title: w.label, disabled: disabled || w.readonly, 'aria-required': w.required || undefined, 'aria-invalid': bad || undefined, className: cls, style }
          const v = values[w.name]
          if (w.kind === 'checkbox') return <input key={w.id} type="checkbox" {...common} checked={v === true} onChange={(e) => onChange(w.name, e.target.checked)} />
          if (w.kind === 'radio') return <input key={w.id} type="radio" name={`r-${w.name}`} {...common} style={{ ...style, borderRadius: '50%' }} checked={v === w.exportValue} onChange={() => onChange(w.name, w.exportValue)} />
          if (w.kind === 'select' || w.kind === 'list') {
            const multi = Array.isArray(v)
            return (
              <select key={w.id} {...common} multiple={multi} size={w.kind === 'list' ? Math.max(2, Math.floor(ht / (fontSize * 1.3))) : undefined} value={multi ? (v as string[]) : String(v ?? '')} onChange={(e) => onChange(w.name, multi ? [...e.target.selectedOptions].map((o) => o.value) : e.target.value)}>
                {w.kind === 'select' && <option value="" />}
                {w.options.map((o) => (
                  <option key={o.value} value={o.value}>
                    {o.label}
                  </option>
                ))}
              </select>
            )
          }
          if (w.kind !== 'text') return null
          if (w.multiline) return <textarea key={w.id} {...common} style={{ ...style, resize: 'none', lineHeight: 1.2 }} maxLength={w.maxLen ?? undefined} value={String(v ?? '')} onChange={(e) => onChange(w.name, e.target.value)} />
          const sugg = isRememberable(w.name, w.label) ? suggestionsFor(w.name) : []
          const listId = `s-${w.id}`
          return (
            <span key={w.id}>
              <input type="text" {...common} maxLength={w.maxLen ?? undefined} value={String(v ?? '')} onChange={(e) => onChange(w.name, e.target.value)} list={sugg.length ? listId : undefined} />
              {sugg.length > 0 && (
                <datalist id={listId}>
                  {sugg.map((s) => (
                    <option key={s} value={s} />
                  ))}
                </datalist>
              )}
            </span>
          )
        })}
    </section>
  )
}
