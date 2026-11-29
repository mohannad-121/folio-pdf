/** Options form for one action step, rendered from the endpoint's OpenAPI-derived field list. */
import { useId, useState } from 'react'
import { Upload } from 'lucide-react'
import { uploadFiles } from '../../../lib/api'
import { Switch } from '../../../components/ui'
import type { CatalogField } from './api'
import { useT } from '../../../lib/i18n'

interface Props {
  fields: CatalogField[]
  values: Record<string, unknown>
  onChange: (values: Record<string, unknown>) => void
}

export default function StepOptions({ fields, values, onChange }: Props) {
  const t = useT()
  if (!fields.length) return <p className="text-sm text-muted">{t('actions.stepOptions.thisStepHasNoOptions')}</p>
  const set = (name: string, v: unknown) => {
    const next = { ...values }
    if (v === undefined) delete next[name]
    else next[name] = v
    onChange(next)
  }
  const toggles = fields.filter((f) => f.kind === 'boolean')
  const inputs = fields.filter((f) => f.kind !== 'boolean')
  return (
    <div className="space-y-4">
      {inputs.length > 0 && (
        <div className="grid gap-4 sm:grid-cols-2">
          {inputs.map((f) => (
            <div key={f.name} className={f.kind === 'json' ? 'sm:col-span-2' : undefined}>
              <FieldInput field={f} value={values[f.name]} onChange={(v) => set(f.name, v)} />
            </div>
          ))}
        </div>
      )}
      {toggles.length > 0 && (
        <div className="grid gap-3 rounded-xl bg-surface-2/60 p-3 ring-1 ring-inset ring-border sm:grid-cols-2">
          {toggles.map((f) => {
            const current = typeof values[f.name] === 'boolean' ? (values[f.name] as boolean) : f.default === true
            return <Switch key={f.name} size="sm" checked={current} onChange={(c) => set(f.name, c)} label={f.title} description={f.description} />
          })}
        </div>
      )}
    </div>
  )
}

function Label({ id, field }: { id: string; field: CatalogField }) {
  return (
    <label htmlFor={id} className="mb-1 block text-sm font-medium">
      {field.title}
      {field.required && <span className="ml-0.5 text-red-600 dark:text-red-400">*</span>}
    </label>
  )
}

function Help({ field, error }: { field: CatalogField; error?: string | null }) {
  if (error) return <p className="mt-1 text-xs text-red-600 dark:text-red-400" role="alert">{error}</p>
  const def = field.default !== undefined && field.default !== null && field.kind !== 'json' ? `Default: ${String(field.default)}` : null
  const text = [field.description, def].filter(Boolean).join(' · ')
  return text ? <p className="mt-1 text-xs text-muted">{text}</p> : null
}

function FieldInput({ field, value, onChange }: { field: CatalogField; value: unknown; onChange: (v: unknown) => void }) {
  const t = useT()
  const id = useId()
  switch (field.kind) {
    case 'enum': {
      const opts = field.options ?? []
      const current = value !== undefined ? String(value) : ''
      return (
        <div>
          <Label id={id} field={field} />
          <select
            id={id}
            className="field"
            value={current}
            onChange={(e) => {
              if (e.target.value === '') return onChange(undefined)
              const match = opts.find((o) => String(o) === e.target.value)
              onChange(match === undefined ? e.target.value : match)
            }}
          >
            <option value="">{field.default !== undefined ? t('actions.stepOptions.defaultString', { string: String(field.default) }) : t('actions.stepOptions.notSet')}</option>
            {opts.map((o) => (
              <option key={String(o)} value={String(o)}>
                {String(o)}
              </option>
            ))}
          </select>
          <Help field={{ ...field, default: undefined }} />
        </div>
      )
    }
    case 'integer':
    case 'number':
      return <NumberInput id={id} field={field} value={value} onChange={onChange} />
    case 'file':
      return <FileInput id={id} field={field} value={value} onChange={onChange} />
    case 'json':
      return <JsonInput id={id} field={field} value={value} onChange={onChange} />
    default: {
      const secret = /password/i.test(field.name)
      return (
        <div>
          <Label id={id} field={field} />
          <input
            id={id}
            type={secret ? 'password' : 'text'}
            autoComplete={secret ? 'new-password' : 'off'}
            className="field"
            placeholder={field.default != null ? String(field.default) : ''}
            value={typeof value === 'string' ? value : ''}
            onChange={(e) => onChange(e.target.value === '' ? undefined : e.target.value)}
          />
          <Help field={field} />
        </div>
      )
    }
  }
}

function NumberInput({ id, field, value, onChange }: { id: string; field: CatalogField; value: unknown; onChange: (v: unknown) => void }) {
  const t = useT()
  const [text, setText] = useState(typeof value === 'number' ? String(value) : '')
  const n = Number(text)
  let error: string | null = null
  if (text !== '') {
    if (!Number.isFinite(n)) error = t('actions.stepOptions.enterANumber')
    else if (field.kind === 'integer' && !Number.isInteger(n)) error = t('actions.stepOptions.enterAWholeNumber')
    else if (field.minimum !== undefined && n < field.minimum) error = t('actions.stepOptions.atLeastMinimum', { minimum: field.minimum })
    else if (field.maximum !== undefined && n > field.maximum) error = t('actions.stepOptions.atMostMaximum', { maximum: field.maximum })
    else if (field.exclusiveMinimum !== undefined && n <= field.exclusiveMinimum) error = t('actions.stepOptions.greaterThanExclusiveminimum', { exclusiveMinimum: field.exclusiveMinimum })
  }
  return (
    <div>
      <Label id={id} field={field} />
      <input
        id={id}
        type="number"
        className="field tabular"
        step={field.kind === 'integer' ? 1 : 'any'}
        min={field.minimum}
        max={field.maximum}
        placeholder={field.default != null ? String(field.default) : ''}
        value={text}
        onChange={(e) => {
          setText(e.target.value)
          if (e.target.value === '') onChange(undefined)
          else if (Number.isFinite(e.target.valueAsNumber)) onChange(e.target.valueAsNumber)
        }}
      />
      <Help field={field} error={error} />
    </div>
  )
}

function FileInput({ id, field, value, onChange }: { id: string; field: CatalogField; value: unknown; onChange: (v: unknown) => void }) {
  const t = useT()
  const [busy, setBusy] = useState(false)
  const [name, setName] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  return (
    <div>
      <Label id={id} field={field} />
      <div className="flex items-center gap-2">
        <label className="inline-flex h-10 cursor-pointer items-center gap-2 rounded-lg border border-border-strong bg-surface px-3 text-sm hover:bg-surface-2">
          <Upload size={14} aria-hidden="true" />
          {busy ? t('common.uploading') : value ? t('actions.stepOptions.replaceFile') : t('actions.stepOptions.chooseFile')}
          <input
            id={id}
            type="file"
            className="sr-only"
            onChange={async (e) => {
              const f = e.target.files?.[0]
              if (!f) return
              setBusy(true)
              setError(null)
              try {
                const [out] = await uploadFiles([f])
                setName(out.name)
                onChange(out.file_id)
              } catch (err) {
                setError(err instanceof Error ? err.message : t('common.uploadFailed'))
              } finally {
                setBusy(false)
              }
            }}
          />
        </label>
        {typeof value === 'string' && (
          <span className="min-w-0 truncate text-xs text-muted" title={value}>
            {name ?? value}
          </span>
        )}
        {typeof value === 'string' && (
          <button type="button" className="text-xs text-muted hover:text-fg" onClick={() => onChange(undefined)}>
            {t('common.clear')}
          </button>
        )}
      </div>
      <Help field={{ ...field, description: (field.description ? field.description + ' ' : '') + 'Uploaded files expire with the file store, so re-upload before long-term use.' }} error={error} />
    </div>
  )
}

function JsonInput({ id, field, value, onChange }: { id: string; field: CatalogField; value: unknown; onChange: (v: unknown) => void }) {
  const t = useT()
  const [text, setText] = useState(value === undefined ? '' : JSON.stringify(value, null, 2))
  const [error, setError] = useState<string | null>(null)
  return (
    <div>
      <Label id={id} field={field} />
      <textarea
        id={id}
        rows={4}
        className="field font-mono text-xs leading-relaxed"
        placeholder={field.default !== undefined ? JSON.stringify(field.default) : t('actions.stepOptions.jsonValue')}
        value={text}
        onChange={(e) => setText(e.target.value)}
        onBlur={() => {
          if (!text.trim()) {
            setError(null)
            onChange(undefined)
            return
          }
          try {
            onChange(JSON.parse(text))
            setError(null)
          } catch {
            setError(t('actions.stepOptions.notValidJson'))
          }
        }}
      />
      <Help field={field} error={error} />
    </div>
  )
}
