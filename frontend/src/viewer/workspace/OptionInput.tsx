/**
 * Compact renderer for one catalog tool option (lib/tools OptionField) inside the narrow left
 * panel. Same value rules as the tool pages: checkboxes are booleans, numbers numbers, file
 * options hold the uploaded file id.
 */
import clsx from 'clsx'
import { Eye, EyeOff, Upload, X } from 'lucide-react'
import { useId, useState } from 'react'
import FontSelect from '../../components/FontSelect'
import { uploadFiles } from '../../lib/api'
import type { OptionField } from '../../lib/tools'
import { inputCls, Spinner } from '../components/ui'
import type { OptionValue } from './catalog'
import { useW } from './text'

export default function OptionInput({ field, value, onChange, pageCount }: { field: OptionField; value: OptionValue; onChange: (v: OptionValue) => void; pageCount?: number }) {
  const id = useId()
  const w = useW()
  const help = 'help' in field && field.help ? <p className="mt-1 text-[11px] leading-snug text-neutral-500 dark:text-neutral-400">{field.help}</p> : null
  const label = (
    <label htmlFor={id} className="mb-1 block text-xs font-medium text-neutral-700 dark:text-neutral-300">
      {field.label}
    </label>
  )
  switch (field.type) {
    case 'checkbox':
      return (
        <div>
          <label htmlFor={id} className="flex cursor-pointer items-start gap-2 text-xs text-neutral-700 dark:text-neutral-300">
            <input id={id} type="checkbox" checked={value === true} onChange={(e) => onChange(e.target.checked)} className="mt-0.5 accent-brand-600" />
            <span>{field.label}</span>
          </label>
          {help}
        </div>
      )
    case 'select':
      return (
        <div>
          {label}
          <select id={id} value={typeof value === 'string' ? value : ''} onChange={(e) => onChange(e.target.value)} className={clsx(inputCls, 'text-xs')}>
            {field.options.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
          {help}
        </div>
      )
    case 'font':
      return (
        <div>
          {label}
          <FontSelect id={id} compact value={typeof value === 'string' ? value : ''} onChange={onChange} className={clsx(inputCls, 'text-xs')} />
          {help}
        </div>
      )
    case 'number':
      return (
        <div>
          {label}
          <input
            id={id}
            type="number"
            min={field.min}
            max={field.max}
            step={field.step}
            value={typeof value === 'number' && Number.isFinite(value) ? value : ''}
            onChange={(e) => onChange(e.target.value === '' ? undefined : Number(e.target.value))}
            className={clsx(inputCls, 'text-xs')}
          />
          {help}
        </div>
      )
    case 'color':
      return (
        <div>
          {label}
          <div className="flex items-center gap-2">
            <input id={id} type="color" value={typeof value === 'string' && /^#[0-9a-f]{6}$/i.test(value) ? value : '#000000'} onChange={(e) => onChange(e.target.value)} className="h-7 w-10 cursor-pointer rounded border border-neutral-300 bg-transparent p-0.5 dark:border-neutral-600" />
            <span className="font-mono text-[11px] text-neutral-500">{typeof value === 'string' ? value : ''}</span>
          </div>
        </div>
      )
    case 'textarea':
      return (
        <div>
          {label}
          <textarea id={id} rows={3} placeholder={field.placeholder} value={typeof value === 'string' ? value : ''} onChange={(e) => onChange(e.target.value)} onKeyDown={(e) => e.stopPropagation()} className={clsx(inputCls, 'text-xs')} />
          {help}
        </div>
      )
    case 'password':
      return <PasswordInput id={id} label={label} help={help} value={value} onChange={onChange} />
    case 'pages': {
      const v = typeof value === 'string' ? value : ''
      return (
        <div>
          {label}
          <input id={id} type="text" value={v} placeholder="all" onChange={(e) => onChange(e.target.value)} onKeyDown={(e) => e.stopPropagation()} className={clsx(inputCls, 'text-xs')} aria-describedby={`${id}-h`} />
          <p id={`${id}-h`} className="mt-1 text-[11px] text-neutral-500">
            {pageCount ? w('ws.pagesHelp', 'all, 1-3, 5, odd, even (document has {n} pages)', { n: pageCount }) : w('ws.pagesHelpShort', 'all, 1-3, 5, odd, even')}
          </p>
        </div>
      )
    }
    case 'file':
      return <FileInput id={id} field={field} label={label} help={help} value={value} onChange={onChange} />
    case 'text':
    default:
      return (
        <div>
          {label}
          <input id={id} type="text" placeholder={'placeholder' in field ? field.placeholder : undefined} value={typeof value === 'string' ? value : ''} onChange={(e) => onChange(e.target.value)} onKeyDown={(e) => e.stopPropagation()} className={clsx(inputCls, 'text-xs')} />
          {help}
        </div>
      )
  }
}

function PasswordInput({ id, label, help, value, onChange }: { id: string; label: React.ReactNode; help: React.ReactNode; value: OptionValue; onChange: (v: OptionValue) => void }) {
  const [show, setShow] = useState(false)
  const w = useW()
  return (
    <div>
      {label}
      <div className="relative">
        <input id={id} type={show ? 'text' : 'password'} autoComplete="new-password" value={typeof value === 'string' ? value : ''} onChange={(e) => onChange(e.target.value)} onKeyDown={(e) => e.stopPropagation()} className={clsx(inputCls, 'pe-8 text-xs')} />
        <button type="button" onClick={() => setShow((s) => !s)} aria-label={show ? w('ws.hidePassword', 'Hide password') : w('ws.showPassword', 'Show password')} className="absolute inset-y-0 end-0 grid w-8 place-items-center text-neutral-400 hover:text-neutral-700 dark:hover:text-white">
          {show ? <EyeOff size={14} /> : <Eye size={14} />}
        </button>
      </div>
      {help}
    </div>
  )
}

function FileInput({ id, field, label, help, value, onChange }: { id: string; field: Extract<OptionField, { type: 'file' }>; label: React.ReactNode; help: React.ReactNode; value: OptionValue; onChange: (v: OptionValue) => void }) {
  const [busy, setBusy] = useState(false)
  const [name, setName] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const w = useW()
  return (
    <div>
      {label}
      {typeof value === 'string' && value ? (
        <div className="flex items-center gap-2 rounded-md border border-neutral-200 px-2 py-1 text-xs dark:border-neutral-700">
          <span className="min-w-0 flex-1 truncate">{name ?? w('ws.fileAttached', 'File attached')}</span>
          <button type="button" aria-label={w('ws.removeFile', 'Remove file')} onClick={() => (onChange(undefined), setName(null))} className="text-neutral-400 hover:text-red-600">
            <X size={13} />
          </button>
        </div>
      ) : (
        <label htmlFor={id} className="flex cursor-pointer items-center justify-center gap-1.5 rounded-md border border-dashed border-neutral-300 px-2 py-2 text-xs text-neutral-600 hover:border-brand-400 hover:text-brand-700 dark:border-neutral-600 dark:text-neutral-300">
          {busy ? <Spinner className="size-3.5" /> : <Upload size={13} />} {busy ? w('ws.uploading', 'Uploading…') : w('ws.chooseFile', 'Choose a file…')}
          <input
            id={id}
            type="file"
            accept={field.accept}
            className="sr-only"
            onChange={(e) => {
              const f = e.target.files?.[0]
              e.target.value = ''
              if (!f) return
              setBusy(true)
              setError(null)
              uploadFiles([f])
                .then(([out]) => {
                  setName(f.name)
                  onChange(out.file_id)
                })
                .catch((err: Error) => setError(err.message))
                .finally(() => setBusy(false))
            }}
          />
        </label>
      )}
      {error && <p className="mt-1 text-[11px] text-red-600 dark:text-red-400">{error}</p>}
      {help}
    </div>
  )
}
