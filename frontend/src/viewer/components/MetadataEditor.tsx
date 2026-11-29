/**
 * Custom document properties (Acrobat's Document Properties > Custom): a key / value grid for the
 * non-standard entries of the PDF Info dictionary. Names must start with a letter and use letters,
 * digits, `_ . -`; the standard properties (Title, Author...) are edited with their own fields.
 */
import clsx from 'clsx'
import { Plus, Trash2 } from 'lucide-react'
import { useId } from 'react'
import { inputCls } from './ui'
import { translate, useT } from '../../lib/i18n'

export interface CustomRow {
  id: string
  key: string
  value: string
}

const KEY_RE = /^[A-Za-z][A-Za-z0-9_.-]{0,62}$/
const BUILTIN = new Set(['title', 'author', 'subject', 'keywords', 'creator', 'producer', 'creationdate', 'moddate', 'trapped'])
export const MAX_CUSTOM = 100

/** Problem with a row's name (null when it is fine). */
export function customKeyError(rows: CustomRow[], row: CustomRow): string | null {
  const k = row.key.trim()
  if (!k) return row.value.trim() ? translate('viewer.metadataEditor.giveThePropertyAName') : null
  if (!KEY_RE.test(k)) return translate('viewer.metadataEditor.startWithALetterUse')
  if (BUILTIN.has(k.toLowerCase())) return translate('viewer.metadataEditor.thisIsAStandardProperty')
  if (rows.some((r) => r !== row && r.key.trim() === k)) return translate('viewer.metadataEditor.duplicateName')
  return null
}

export function customRowsValid(rows: CustomRow[]): boolean {
  return rows.length <= MAX_CUSTOM && rows.every((r) => !customKeyError(rows, r))
}

let seq = 0
export function newCustomRow(key = '', value = ''): CustomRow {
  seq += 1
  return { id: `c${seq}`, key, value }
}

export default function MetadataEditor({ rows, onChange, loading }: { rows: CustomRow[]; onChange: (rows: CustomRow[]) => void; loading?: boolean }) {
  const t = useT()
  const uid = useId()
  const set = (id: string, patch: Partial<CustomRow>) => onChange(rows.map((r) => (r.id === id ? { ...r, ...patch } : r)))
  return (
    <fieldset className="grid gap-1.5">
      <legend className="mb-1 flex w-full items-center text-sm font-medium text-neutral-700 dark:text-neutral-200">{t('viewer.metadataEditor.customProperties')}</legend>
      {loading && <p className="text-xs text-neutral-500">{t('common.loading2')}</p>}
      {!loading && rows.length === 0 && <p className="text-xs text-neutral-500">{t('viewer.metadataEditor.noCustomPropertiesAddOne')}</p>}
      {rows.length > 0 && (
        <div className="grid grid-cols-[minmax(0,2fr)_minmax(0,3fr)_auto] items-start gap-1.5" role="table" aria-label={t('viewer.metadataEditor.customProperties')}>
          <div role="row" className="contents text-[11px] font-medium text-neutral-500">
            <span role="columnheader">
              {t('common.name')}
            </span>
            <span role="columnheader">
              {t('common.value')}
            </span>
            <span role="columnheader" className="sr-only">
              {t('common.remove')}
            </span>
          </div>
          {rows.map((r, i) => {
            const err = customKeyError(rows, r)
            return (
              <div role="row" key={r.id} className="contents">
                <div role="cell">
                  <input
                    aria-label={t('viewer.metadataEditor.nameOfPropertyCount', { count: i + 1 })}
                    aria-invalid={!!err}
                    aria-describedby={err ? `${uid}-err-${r.id}` : undefined}
                    value={r.key}
                    maxLength={63}
                    onChange={(e) => set(r.id, { key: e.target.value })}
                    placeholder={t('viewer.metadataEditor.project')}
                    className={clsx(inputCls, err && 'border-red-500 focus:border-red-500')}
                  />
                  {err && (
                    <p id={`${uid}-err-${r.id}`} className="mt-0.5 text-[10px] text-red-600 dark:text-red-400">
                      {err}
                    </p>
                  )}
                </div>
                <div role="cell">
                  <input aria-label={t('viewer.metadataEditor.valueOfPropertyCount', { count: i + 1 })} value={r.value} maxLength={4000} onChange={(e) => set(r.id, { value: e.target.value })} className={inputCls} />
                </div>
                <div role="cell">
                  <button type="button" aria-label={t('viewer.metadataEditor.removePropertyKey', { key: r.key || i + 1 })} onClick={() => onChange(rows.filter((x) => x.id !== r.id))} className="grid h-8 w-8 place-items-center rounded-md text-neutral-500 hover:bg-red-50 hover:text-red-600 dark:hover:bg-red-950/40">
                    <Trash2 size={14} />
                  </button>
                </div>
              </div>
            )
          })}
        </div>
      )}
      <button
        type="button"
        disabled={rows.length >= MAX_CUSTOM}
        onClick={() => onChange([...rows, newCustomRow()])}
        className="inline-flex w-fit items-center gap-1 rounded-md px-2 py-1 text-xs font-medium text-brand-700 hover:bg-brand-50 disabled:opacity-40 dark:text-brand-300 dark:hover:bg-brand-950/40"
      >
        <Plus size={13} /> {t('viewer.metadataEditor.addProperty')}
      </button>
    </fieldset>
  )
}
