/**
 * Native inputs positioned over form widgets; changes become `form_value` ops.
 *
 * Formatted fields (AFNumber / AFPercent / AFDate / AFTime / AFSpecial) refuse keystrokes that
 * cannot fit the format, show the formatted value when not focused and store the normalised
 * value. Tab / Shift+Tab follow the document's tab order across pages; required empty fields are
 * outlined; clicking a signature field signs it with a saved signature.
 *
 * Push buttons run their action: ResetForm, GoTo, URI (after confirmation), SubmitForm (FDF,
 * XFDF, HTML or PDF) and JavaScript. Document JavaScript (keystroke, validate, calculate, format,
 * mouse-up, page and open actions) runs in the sandbox (../jsRuntime) only when the user enabled
 * it; otherwise simplified field notation and range validation still work natively and fields
 * with custom scripts carry a badge. Text fields suggest values typed before (form autocomplete).
 */
import clsx from 'clsx'
import { CheckCircle2, FileCode, PenLine } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { useT } from '../../lib/i18n'
import { acceptsKeystroke, commitValue, displayValue, editValue, formatHint, isFormatted, isRedNegative } from '../afFormat'
import { pdfRectToCss, type PageGeom } from '../coords'
import { clearForm, focusFieldKey, hasPendingSignature, isEmptyValue, neighbourField, rangeError, setFieldValues, useFillFields, useFillValues, type FillField } from '../fillForm'
import { isRememberable, recordValues, suggestionsFor } from '../formHistory'
import { commitField, keystroke, mouseUp } from '../jsRuntime/formEvents'
import { useFormRuntime, type FormRuntime } from '../jsRuntime/hooks'
import { openExternal } from '../jsRuntime/runtime'
import type { DocScripts } from '../jsRuntime/scripts'
import { useJsDoc } from '../jsRuntime/state'
import { submitForm, type SubmitFormat } from '../jsRuntime/submit'
import { useViewer } from '../store'

const JS_OFF_NOTE = 'Scripts run only when document JavaScript is enabled'

/** Scripts the viewer cannot emulate without the JavaScript runtime. */
function needsRuntime(f: FillField, scripts: DocScripts | null): boolean {
  const s = scripts?.fields[f.name]
  if (!s) return f.action?.type === 'javascript'
  for (const [ev, refs] of Object.entries(s)) {
    if (!refs?.length) continue
    if ((ev === 'Keystroke' || ev === 'Format') && isFormatted(f.format)) continue
    if (ev === 'Validate' && f.validate?.kind === 'range') continue
    if (ev === 'Calculate' && (f.calculate?.kind === 'predefined' || f.calculate?.kind === 'sfn')) continue
    return true
  }
  return false
}

function colorCss(c: unknown[] | undefined): string | undefined {
  if (!Array.isArray(c) || typeof c[0] !== 'string') return undefined
  const n = (i: number) => Math.round(Math.max(0, Math.min(1, Number(c[i]) || 0)) * 255)
  if (c[0] === 'RGB') return `rgb(${n(1)} ${n(2)} ${n(3)})`
  if (c[0] === 'G') return `rgb(${n(1)} ${n(1)} ${n(1)})`
  if (c[0] === 'CMYK') {
    const k = 1 - (Number(c[4]) || 0)
    return `rgb(${Math.round((1 - (Number(c[1]) || 0)) * k * 255)} ${Math.round((1 - (Number(c[2]) || 0)) * k * 255)} ${Math.round((1 - (Number(c[3]) || 0)) * k * 255)})`
  }
  return undefined
}

export default function FormsLayer({ page, geom }: { page: number; geom: PageGeom }) {
  const t = useT()
  const fields = useFillFields()
  const values = useFillValues(fields)
  const selection = useViewer((s) => s.selection)
  const highlight = useViewer((s) => s.highlightRequired)
  const focusReq = useViewer((s) => s.focusField)
  const ops = useViewer((s) => s.ops)
  const fileId = useViewer((s) => s.fileId)
  const rt = useFormRuntime()
  const js = useJsDoc(fileId)
  const pageFields = useMemo(
    () =>
      fields.filter((f) => {
        if (f.page !== page) return false
        const d = js.props[f.name]?.display
        if (d != null && rt.active) return d !== 1 && d !== 3
        return f.visibility !== 'hidden' && f.visibility !== 'noview'
      }),
    [fields, page, js.props, rt.active],
  )
  const ref = useRef<HTMLDivElement>(null)

  // Focus a field requested by Tab / "Next field" once this page has rendered it.
  useEffect(() => {
    if (!focusReq) return
    const el = ref.current?.querySelector<HTMLElement>(`[data-field-key="${CSS.escape(focusReq.key)}"]`)
    if (!el) return
    el.focus({ preventScroll: true })
    useViewer.getState().setDesign({ focusField: null })
  }, [focusReq, pageFields])

  const onKeyDown = (f: FillField) => (e: React.KeyboardEvent) => {
    e.stopPropagation()
    if (e.key !== 'Tab' || e.altKey || e.ctrlKey || e.metaKey) return
    const next = neighbourField(f.key, e.shiftKey ? -1 : 1)
    if (!next) return
    e.preventDefault()
    // Commit what was typed before leaving (blur runs on the next focus).
    ;(e.currentTarget as HTMLElement).blur()
    focusFieldKey(next)
  }

  /** Set a check box / radio / choice value, through the scripts when they run. */
  const setValue = (f: FillField, v: string | boolean) => {
    if (rt.active) {
      void commitField(f, v).then((r) => {
        if (!r.ok) useViewer.getState().notify('warning', `${f.tooltip || f.name}: the form's script did not accept this value.`)
      })
    } else setFieldValues({ [f.name]: v }, fields)
  }

  return (
    <div ref={ref} className="absolute inset-0 z-[2]">
      {pageFields.map((f) => {
        const css = pdfRectToCss(geom, f.rect)
        const fontSize = Math.max(8, Math.min(css.height * 0.65, 14 * geom.scale))
        const p = rt.active ? (js.props[f.name] ?? {}) : {}
        const readonly = p.readonly ?? f.readonly
        const required = p.required ?? f.required
        const style: React.CSSProperties = { left: css.left, top: css.top, width: css.width, height: css.height, fontSize, color: colorCss(p.textColor), backgroundColor: colorCss(p.fillColor), borderColor: colorCss(p.borderColor) }
        const value = values[f.name]
        const selected = selection?.kind === 'field' && selection.name === f.name
        const missing = highlight && required && !readonly && (f.type === 'signature' ? !f.signed && !hasPendingSignature(f, ops) : isEmptyValue(f, values))
        const badge = !rt.active && !!rt.scripts?.count && needsRuntime(f, rt.scripts)
        const common = {
          name: f.name,
          disabled: readonly,
          required,
          'aria-required': required || undefined,
          'aria-invalid': missing || undefined,
          'aria-label': (p.tooltip ?? f.tooltip) || f.name,
          'aria-description': badge ? JS_OFF_NOTE : undefined,
          title: badge ? `${(p.tooltip ?? f.tooltip) || f.name} (${JS_OFF_NOTE})` : (p.tooltip ?? f.tooltip) || f.name,
          'data-field-key': f.key,
          onFocus: () => useViewer.getState().select({ kind: 'field', name: f.name }),
          onKeyDown: onKeyDown(f),
          className: clsx('v-forms-input', selected && 'ring-2 ring-brand-500', missing && 'v-forms-missing'),
          style,
        }
        const type = f.type
        let input: React.ReactNode = null
        if (type === 'checkbox') {
          input = <input type="checkbox" {...common} checked={value === true || (typeof value === 'string' && value !== '' && value !== 'Off')} onChange={(e) => setValue(f, e.target.checked)} />
        } else if (type === 'radio' || type === 'radiobutton') {
          const on = typeof value === 'string' ? value === f.exportValue : value === true
          input = (
            <input
              type="radio"
              {...common}
              checked={on}
              onChange={() => setValue(f, f.exportValue)}
              onClick={() => {
                // Clicking the chosen button again clears the group (Acrobat's "toggle to off").
                if (on && !required) setValue(f, '')
              }}
              style={{ ...style, borderRadius: '50%' }}
            />
          )
        } else if (type === 'combobox' || type === 'listbox' || type === 'choice') {
          const options = p.options ?? f.options
          input = (
            <select {...common} value={String(value ?? '')} size={type === 'listbox' ? Math.max(2, Math.floor(css.height / (fontSize * 1.3))) : undefined} onChange={(e) => setValue(f, e.target.value)}>
              {type === 'combobox' && !required && <option value="" />}
              {options.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
          )
        } else if (type === 'signature') {
          const pending = hasPendingSignature(f, ops)
          input = (
            <button
              type="button"
              {...common}
              className={clsx(common.className, 'v-forms-sign')}
              disabled={readonly || f.signed}
              onClick={() => {
                const s = useViewer.getState()
                s.setDesign({ signTarget: { page: f.page, rect: f.rect } })
                s.setDialog('signature')
              }}
            >
              {f.signed ? (
                <span className="inline-flex items-center gap-1">
                  <CheckCircle2 size={12} /> {t('ff.signed')}
                </span>
              ) : pending ? null : (
                <span className="inline-flex items-center gap-1">
                  <PenLine size={12} /> {t('ff.clickToSign')}
                </span>
              )}
            </button>
          )
        } else if (type === 'button') {
          input = <PushButton f={f} common={common} caption={p.caption ?? f.caption} rt={rt} />
        } else if (type === 'text') {
          input = <TextInput f={f} value={String(value ?? '')} common={common} multiline={f.multiline} fields={fields} rt={rt} display={rt.active ? js.display[f.name] : undefined} readonly={readonly} />
        }
        if (!input) return null
        return (
          <FieldShell key={f.key} badge={badge} css={css}>
            {input}
          </FieldShell>
        )
      })}
    </div>
  )
}

function FieldShell({ badge, css, children }: { badge: boolean; css: { left: number; top: number; width: number; height: number }; children: React.ReactNode }) {
  if (!badge) return <>{children}</>
  return (
    <>
      {children}
      <span
        role="img"
        aria-label={JS_OFF_NOTE}
        title={JS_OFF_NOTE}
        className="pointer-events-auto absolute z-[3] flex h-3.5 w-3.5 items-center justify-center rounded-full bg-amber-500 text-white shadow ring-1 ring-white dark:ring-neutral-900"
        style={{ left: css.left + css.width - 7, top: css.top - 7 }}
      >
        <FileCode size={9} aria-hidden />
      </span>
    </>
  )
}

interface CommonProps {
  name: string
  disabled: boolean
  required: boolean
  title: string
  className: string
  style: React.CSSProperties
  onFocus: () => void
  onKeyDown: (e: React.KeyboardEvent) => void
  [k: string]: unknown
}

/** A push button: runs its JavaScript (when enabled) or its ResetForm / GoTo / URI / SubmitForm action. */
function PushButton({ f, common, caption, rt }: { f: FillField; common: CommonProps; caption: string; rt: FormRuntime }) {
  const [busy, setBusy] = useState(false)
  const notify = (kind: 'info' | 'success' | 'warning' | 'error', text: string) => useViewer.getState().notify(kind, text)
  const onClick = async () => {
    if (busy) return
    setBusy(true)
    try {
      const a = f.action
      const hasJs = !!rt.scripts?.fields[f.name]?.['Mouse Up']?.length || a?.type === 'javascript'
      if (hasJs) {
        if (rt.active) {
          await mouseUp(f)
        } else {
          notify('info', `"${caption || f.name}" runs a script. ${JS_OFF_NOTE} (viewer preferences).`)
        }
        return
      }
      if (!a || a.type === 'none') return
      if (a.type === 'reset') {
        const n = clearForm(a.fields ?? null)
        notify('info', n ? `Cleared ${n} field${n === 1 ? '' : 's'}.` : 'The form is already empty.')
      } else if (a.type === 'goto') {
        if (a.page) useViewer.getState().scrollToPage(a.page)
      } else if (a.type === 'uri') {
        if (a.url) await openExternal(a.url)
      } else if (a.type === 'submit') {
        const r = await submitForm(a.url ?? '', (a.format ?? 'fdf') as SubmitFormat, a.fields ?? null)
        notify(r.ok ? 'success' : 'warning', r.message)
      } else if (a.type === 'import-image') {
        notify('info', 'Image buttons can be changed in Prepare Form.')
      } else notify('info', 'This button uses an action the browser viewer does not run.')
    } catch (e) {
      notify('error', String((e as Error).message ?? e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <button
      type="button"
      {...common}
      aria-busy={busy || undefined}
      className={clsx(common.className, 'flex cursor-pointer items-center justify-center overflow-hidden px-1 font-medium whitespace-nowrap', !common.style.backgroundColor && 'bg-neutral-100! dark:bg-neutral-200!', 'hover:brightness-95 active:brightness-90')}
      style={{ ...common.style, color: common.style.color ?? '#1f2937' }}
      onClick={() => void onClick()}
    >
      {caption || f.tooltip || f.name}
    </button>
  )
}

/** A text field; formatted ones edit the raw text and show the formatted value when blurred. */
function TextInput({ f, value, common, multiline, fields, rt, display, readonly }: { f: FillField; value: string; common: CommonProps; multiline: boolean; fields: FillField[]; rt: FormRuntime; display: string | undefined; readonly: boolean }) {
  const t = useT()
  const fmt = f.format
  const formatted = isFormatted(fmt)
  const calculated = f.calculate?.kind === 'predefined' || f.calculate?.kind === 'sfn'
  // With document JavaScript running, values commit on blur (Keystroke / Validate / Calculate).
  const scripted = rt.active
  const [draft, setDraft] = useState<string | null>(null)
  const [invalid, setInvalid] = useState(false)
  const [suggestions, setSuggestions] = useState<string[]>([])
  const focusValue = useRef<string>(value)
  const committing = useRef(false)
  const autocomplete = rt.prefs.formAutocomplete && isRememberable(f.name, f.tooltip) && !readonly
  const listId = `fh-${f.key.replace(/[^A-Za-z0-9_-]/g, '_')}`
  const shown = draft ?? (display != null ? display : formatted ? displayValue(fmt, value) : value)
  const notify = (text: string) => useViewer.getState().notify('warning', text)

  const remember = (v: string) => {
    if (autocomplete) recordValues([{ name: f.name, tooltip: f.tooltip, value: v }])
  }

  const onChange = (next: string) => {
    if (formatted && !acceptsKeystroke(fmt, next)) return
    if (scripted) {
      const prev = draft ?? (formatted ? editValue(fmt, value) : value)
      setDraft(next)
      setInvalid(false)
      void keystroke(f, prev, next).then((res) => {
        if (res === next) return
        // Refused (null) or changed by the script: show what the script decided.
        setDraft((d) => (d === next ? (res ?? prev) : d))
      })
      return
    }
    if (formatted) {
      setDraft(next)
      setInvalid(false)
    } else setFieldValues({ [f.name]: next }, fields)
  }

  const commitScripted = async () => {
    const typed = draft
    if (typed == null || committing.current) return
    committing.current = true
    try {
      await commitTyped(typed)
    } finally {
      committing.current = false
    }
  }

  const commitTyped = async (typed: string) => {
    let v = typed
    if (formatted) {
      if (typed === editValue(fmt, value)) {
        setDraft(null)
        return
      }
      const r = commitValue(fmt, typed)
      if (!r.ok) {
        setInvalid(true)
        notify(t('ff.badFormat', { field: f.tooltip || f.name, hint: formatHint(fmt) ?? '' }))
        return
      }
      v = r.value
    } else if (typed === value) {
      setDraft(null)
      return
    }
    const res = await commitField(f, v)
    if (!res.ok) {
      setInvalid(true)
      setDraft(null)
      notify(t('viewer.formsLayer.tooltipTheFormsValidationScript', { tooltip: f.tooltip || f.name, typed }))
      return
    }
    setInvalid(false)
    setDraft(null)
    remember(String(res.value))
  }

  const commit = () => {
    if (scripted) {
      void commitScripted()
      return
    }
    if (draft == null) {
      // Plain fields update live; validate the range when leaving them.
      if (!formatted) {
        const err = rangeError(f, value)
        if (err) {
          notify(err)
          setFieldValues({ [f.name]: focusValue.current }, fields)
          return
        }
        if (value !== focusValue.current) remember(value)
      }
      return
    }
    if (draft === editValue(fmt, value)) {
      // Focused and left without typing: keep the stored value exactly as it is.
      setDraft(null)
      setInvalid(false)
      return
    }
    const r = commitValue(fmt, draft)
    setInvalid(!r.ok)
    if (r.ok) {
      const err = rangeError(f, r.value)
      if (err) {
        setInvalid(true)
        notify(err)
        return
      }
      setDraft(null)
      if (r.value !== value) setFieldValues({ [f.name]: r.value }, fields)
      remember(r.value)
    } else {
      notify(t('ff.badFormat', { field: f.tooltip || f.name, hint: formatHint(fmt) ?? '' }))
    }
  }

  const props = {
    ...common,
    value: shown,
    placeholder: formatted ? formatHint(fmt) : undefined,
    readOnly: calculated && !readonly && !scripted ? true : undefined,
    maxLength: f.maxLen ?? undefined,
    inputMode: fmt && ['number', 'percent', 'zip', 'zip4', 'phone', 'ssn'].includes(fmt.kind) ? ('decimal' as const) : undefined,
    list: autocomplete && suggestions.length && !multiline ? listId : undefined,
    'aria-invalid': invalid || (common['aria-invalid'] as boolean | undefined) || undefined,
    className: clsx(common.className, invalid && 'v-forms-missing', isRedNegative(value, fmt) && draft == null && 'text-red-600', calculated && 'v-forms-calc'),
    onFocus: () => {
      common.onFocus()
      focusValue.current = value
      if (autocomplete) setSuggestions(suggestionsFor(f.name).filter((s) => s !== value))
      if (formatted && draft == null) setDraft(editValue(fmt, value))
      else if (scripted && draft == null) setDraft(value)
    },
    onBlur: commit,
    onChange: (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => onChange(e.target.value),
    onKeyDown: (e: React.KeyboardEvent) => {
      if (e.key === 'Enter' && !multiline) commit()
      if (e.key === 'Escape' && draft != null) {
        e.stopPropagation()
        setDraft(null)
        setInvalid(false)
        return
      }
      common.onKeyDown(e)
    },
  }
  if (multiline) return <textarea {...props} style={{ ...common.style, resize: 'none', lineHeight: 1.2 }} />
  return (
    <>
      <input type="text" {...props} />
      {autocomplete && suggestions.length > 0 && (
        <datalist id={listId}>
          {suggestions.map((s) => (
            <option key={s} value={s} />
          ))}
        </datalist>
      )}
    </>
  )
}
