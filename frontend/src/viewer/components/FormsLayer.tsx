/**
 * Native inputs positioned over form widgets; changes become `form_value` ops.
 *
 * Formatted fields (AFNumber / AFPercent / AFDate / AFTime / AFSpecial) refuse keystrokes that
 * cannot fit the format, show the formatted value when not focused and store the normalised
 * value. Tab / Shift+Tab follow the document's tab order across pages; required empty fields are
 * outlined; clicking a signature field signs it with a saved signature.
 */
import clsx from 'clsx'
import { CheckCircle2, PenLine } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { useT } from '../../lib/i18n'
import { acceptsKeystroke, commitValue, displayValue, editValue, formatHint, isFormatted, isRedNegative } from '../afFormat'
import { pdfRectToCss, type PageGeom } from '../coords'
import { focusFieldKey, hasPendingSignature, isEmptyValue, neighbourField, setFieldValues, useFillFields, useFillValues, type FillField } from '../fillForm'
import { useViewer } from '../store'

export default function FormsLayer({ page, geom }: { page: number; geom: PageGeom }) {
  const t = useT()
  const fields = useFillFields()
  const values = useFillValues(fields)
  const selection = useViewer((s) => s.selection)
  const highlight = useViewer((s) => s.highlightRequired)
  const focusReq = useViewer((s) => s.focusField)
  const ops = useViewer((s) => s.ops)
  const pageFields = useMemo(() => fields.filter((f) => f.page === page && f.visibility !== 'hidden' && f.visibility !== 'noview'), [fields, page])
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

  return (
    <div ref={ref} className="absolute inset-0 z-[2]">
      {pageFields.map((f) => {
        const css = pdfRectToCss(geom, f.rect)
        const fontSize = Math.max(8, Math.min(css.height * 0.65, 14 * geom.scale))
        const style = { left: css.left, top: css.top, width: css.width, height: css.height, fontSize }
        const value = values[f.name]
        const selected = selection?.kind === 'field' && selection.name === f.name
        const missing = highlight && f.required && !f.readonly && (f.type === 'signature' ? !f.signed && !hasPendingSignature(f, ops) : isEmptyValue(f, values))
        const common = {
          name: f.name,
          disabled: f.readonly,
          required: f.required,
          'aria-required': f.required || undefined,
          'aria-invalid': missing || undefined,
          'aria-label': f.tooltip || f.name,
          title: f.tooltip || f.name,
          'data-field-key': f.key,
          onFocus: () => useViewer.getState().select({ kind: 'field', name: f.name }),
          onKeyDown: onKeyDown(f),
          className: clsx('v-forms-input', selected && 'ring-2 ring-brand-500', missing && 'v-forms-missing'),
          style,
        }
        const type = f.type
        if (type === 'checkbox') {
          return <input key={f.key} type="checkbox" {...common} checked={value === true || (typeof value === 'string' && value !== '' && value !== 'Off')} onChange={(e) => setFieldValues({ [f.name]: e.target.checked }, fields)} />
        }
        if (type === 'radio' || type === 'radiobutton') {
          const on = typeof value === 'string' ? value === f.exportValue : value === true
          return (
            <input
              key={f.key}
              type="radio"
              {...common}
              checked={on}
              onChange={() => setFieldValues({ [f.name]: f.exportValue }, fields)}
              onClick={() => {
                // Clicking the chosen button again clears the group (Acrobat's "toggle to off").
                if (on && !f.required) setFieldValues({ [f.name]: '' }, fields)
              }}
              style={{ ...style, borderRadius: '50%' }}
            />
          )
        }
        if (type === 'combobox' || type === 'listbox' || type === 'choice') {
          return (
            <select key={f.key} {...common} value={String(value ?? '')} size={type === 'listbox' ? Math.max(2, Math.floor(css.height / (fontSize * 1.3))) : undefined} onChange={(e) => setFieldValues({ [f.name]: e.target.value }, fields)}>
              {type === 'combobox' && !f.required && <option value="" />}
              {f.options.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
          )
        }
        if (type === 'signature') {
          const pending = hasPendingSignature(f, ops)
          return (
            <button
              key={f.key}
              type="button"
              {...common}
              className={clsx(common.className, 'v-forms-sign')}
              disabled={f.readonly || f.signed}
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
        }
        if (type !== 'text') return null
        return <TextInput key={f.key} f={f} value={String(value ?? '')} common={common} multiline={f.multiline} fields={fields} />
      })}
    </div>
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

/** A text field; formatted ones edit the raw text and show the formatted value when blurred. */
function TextInput({ f, value, common, multiline, fields }: { f: FillField; value: string; common: CommonProps; multiline: boolean; fields: FillField[] }) {
  const t = useT()
  const fmt = f.format
  const formatted = isFormatted(fmt)
  const calculated = f.calculate?.kind === 'predefined'
  const [draft, setDraft] = useState<string | null>(null)
  const [invalid, setInvalid] = useState(false)
  const shown = draft ?? (formatted ? displayValue(fmt, value) : value)
  const onChange = (next: string) => {
    if (formatted && !acceptsKeystroke(fmt, next)) return
    if (formatted) {
      setDraft(next)
      setInvalid(false)
    } else setFieldValues({ [f.name]: next }, fields)
  }
  const commit = () => {
    if (draft == null) return
    if (draft === editValue(fmt, value)) {
      // Focused and left without typing: keep the stored value exactly as it is.
      setDraft(null)
      setInvalid(false)
      return
    }
    const r = commitValue(fmt, draft)
    setInvalid(!r.ok)
    if (r.ok) {
      setDraft(null)
      if (r.value !== value) setFieldValues({ [f.name]: r.value }, fields)
    } else {
      useViewer.getState().notify('warning', t('ff.badFormat', { field: f.tooltip || f.name, hint: formatHint(fmt) ?? '' }))
    }
  }
  const props = {
    ...common,
    value: shown,
    placeholder: formatted ? formatHint(fmt) : undefined,
    readOnly: calculated && !f.readonly ? true : undefined,
    maxLength: f.maxLen ?? undefined,
    inputMode: fmt && ['number', 'percent', 'zip', 'zip4', 'phone', 'ssn'].includes(fmt.kind) ? ('decimal' as const) : undefined,
    'aria-invalid': invalid || (common['aria-invalid'] as boolean | undefined) || undefined,
    className: clsx(common.className, invalid && 'v-forms-missing', isRedNegative(value, fmt) && draft == null && 'text-red-600', calculated && 'v-forms-calc'),
    onFocus: () => {
      common.onFocus()
      if (formatted && draft == null) setDraft(editValue(fmt, value))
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
  return <input type="text" {...props} />
}
