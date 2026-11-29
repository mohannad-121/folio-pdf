/**
 * Prepare Form properties (Acrobat's field Properties dialog as a side panel).
 *
 * General, Appearance, Options and Actions are pending edits (undoable, saved with Save).
 * Format, Validate and Calculate are written by /api/forms-pro (format / calculate) and need
 * the field to be saved first. With several fields selected, General and Appearance change all.
 */
import clsx from 'clsx'
import { ArrowDown, ArrowUp, Braces, Plus, Trash2 } from 'lucide-react'
import { useMemo, useRef, useState, type ReactNode } from 'react'
import { useNavigate } from 'react-router-dom'
import { useT, type MessageKey, type TFunction, translate } from '../../lib/i18n'
import { displayValue, formatDateParts } from '../afFormat'
import type { FieldCalculation, FieldFormat, FieldValidation } from '../designTypes'
import { blockedByPendingEdits, requestSave, runServerChange } from '../docSwap'
import { deleteFields, formsPro, isProKind, patchFields, restoreField, useDesignFields, type DesignField } from '../formDesign'
import { useViewer } from '../store'
import type { Align, BarcodeSpec, BorderStyle, FieldAction, FieldFontName, FieldPatch, FieldVisibility, RectT } from '../types'
import { btnCls, btnPrimaryCls, inputCls } from './ui'

type Tab = 'general' | 'appearance' | 'options' | 'format' | 'validate' | 'calculate' | 'actions'

const small = clsx(inputCls, 'h-7 py-0 text-xs')
const label = 'flex flex-col gap-1 text-xs text-neutral-600 dark:text-neutral-400'

/** Commit helper: rapid changes to the same property (sliders, colour pickers) are one undo step. */
function useCommit(keys: string[]) {
  const last = useRef<{ prop: string; at: number } | null>(null)
  return (patch: FieldPatch, live = false) => {
    const prop = Object.keys(patch).join(',')
    const now = Date.now()
    const coalesce = live && last.current?.prop === prop && now - last.current.at < 800
    last.current = { prop, at: now }
    patchFields(
      keys.map((key) => ({ key, patch })),
      coalesce,
    )
  }
}

export default function FieldPropertiesPanel() {
  const t = useT()
  const sel = useViewer((s) => s.fieldSel)
  const all = useDesignFields()
  const fields = useMemo(() => sel.map((k) => all.find((f) => f.key === k)).filter((f): f is DesignField => !!f), [sel, all])
  const [tab, setTab] = useState<Tab>('general')

  if (!fields.length) return <FormSummary />
  const f = fields[0]
  const multi = fields.length > 1
  if (!multi && f.deleted) {
    return (
      <div className="space-y-2 text-xs">
        <p className="text-neutral-500">{t('fd.deletedField', { name: f.name })}</p>
        <button type="button" className={btnCls} onClick={() => restoreField(f.key)}>
          {t('fd.restore')}
        </button>
      </div>
    )
  }
  const textish = f.kind === 'text' || f.kind === 'multiline' || f.kind === 'date'
  const tabs: Tab[] = multi ? ['general', 'appearance'] : ['general', 'appearance']
  if (!multi) {
    if (f.kind === 'combobox' || f.kind === 'listbox' || f.kind === 'radio' || f.kind === 'checkbox' || f.kind === 'barcode') tabs.push('options')
    if (textish || f.kind === 'combobox') tabs.push('format')
    if (textish) tabs.push('validate', 'calculate')
    if (f.kind === 'button') tabs.push('actions')
  }
  const active = tabs.includes(tab) ? tab : 'general'

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-1.5 text-xs">
        <span className="min-w-0 flex-1 truncate font-medium text-neutral-800 dark:text-neutral-100">{multi ? t('fd.nSelected', { count: fields.length }) : f.name}</span>
        <span className="shrink-0 rounded bg-neutral-100 px-1.5 py-px text-[10px] text-neutral-500 dark:bg-neutral-800">{multi ? t('fd.mixed') : t(kindKey(f.kind))}</span>
      </div>
      <div role="tablist" aria-label={t('fd.properties')} className="flex flex-wrap gap-0.5 border-b border-neutral-200 pb-1 dark:border-neutral-800">
        {tabs.map((tb) => (
          <button
            key={tb}
            type="button"
            role="tab"
            aria-selected={active === tb}
            onClick={() => setTab(tb)}
            className={clsx('rounded px-1.5 py-0.5 text-[11px]', active === tb ? 'bg-brand-100 font-medium text-brand-700 dark:bg-brand-900/50 dark:text-brand-200' : 'text-neutral-500 hover:bg-neutral-100 dark:hover:bg-neutral-800')}
          >
            {t(`fd.tab.${tb}` as MessageKey)}
          </button>
        ))}
      </div>
      <div role="tabpanel" key={`${fields.map((x) => x.key).join('|')}:${f.detail?.xref ?? ''}`} className="space-y-3">
        {active === 'general' && <GeneralTab fields={fields} />}
        {active === 'appearance' && <AppearanceTab fields={fields} />}
        {active === 'options' && <OptionsTab f={f} />}
        {active === 'format' && <ServerTab f={f}>{(d) => <FormatTab f={d} />}</ServerTab>}
        {active === 'validate' && <ServerTab f={f}>{(d) => <ValidateTab f={d} />}</ServerTab>}
        {active === 'calculate' && <ServerTab f={f}>{(d) => <CalculateTab f={d} />}</ServerTab>}
        {active === 'actions' && <ActionsTab f={f} />}
      </div>
      {!multi && <EditJavaScriptButton f={f} />}
      <button type="button" className={clsx(btnCls, 'w-full text-red-600 dark:text-red-400')} onClick={() => deleteFields(fields.map((x) => x.key))}>
        <Trash2 size={14} /> {multi ? t('fd.deleteN', { count: fields.length }) : t('fd.delete')}
      </button>
    </div>
  )
}

/** Open the JavaScript editor with this field's scripts selected (saved fields only). */
function EditJavaScriptButton({ f }: { f: DesignField }) {
  const tr = useT()
  const navigate = useNavigate()
  const fileId = useViewer((s) => s.fileId)
  const saved = !!f.detail
  return (
    <button
      type="button"
      className={clsx(btnCls, 'w-full')}
      disabled={!fileId || !saved}
      title={saved ? tr('viewer.fieldPropertiesPanel.editTheKeystrokeFormatValidate') : tr('viewer.fieldPropertiesPanel.saveTheFormFirstTo')}
      onClick={() => {
        if (!fileId || blockedByPendingEdits()) return
        navigate(`/tools/javascript?file=${encodeURIComponent(fileId)}&field=${encodeURIComponent(f.name)}`)
      }}
    >
      <Braces size={14} /> {tr('viewer.fieldPropertiesPanel.editJavascript')}
    </button>
  )
}

function kindKey(k: DesignField['kind']): MessageKey {
  return `fd.kind.${k === 'unknown' ? 'text' : k}` as MessageKey
}

function FormSummary() {
  const t = useT()
  const all = useDesignFields()
  const live = all.filter((f) => !f.deleted)
  const fresh = live.filter((f) => f.source === 'new').length
  const removed = all.filter((f) => f.deleted).length
  return (
    <div className="space-y-2 text-xs text-neutral-500">
      <p>{t('fd.summary', { count: live.length })}</p>
      {fresh > 0 && <p>{t('fd.summaryNew', { count: fresh })}</p>}
      {removed > 0 && <p>{t('fd.summaryDeleted', { count: removed })}</p>}
      <p className="leading-relaxed text-neutral-400">{t('fd.summaryTip')}</p>
    </div>
  )
}

// ---- General ------------------------------------------------------------------------------------

/** Text input that commits on blur / Enter (Escape restores). */
function CommitInput({ value, onCommit, ariaLabel, placeholder, multiline, validate }: { value: string; onCommit: (v: string) => void; ariaLabel: string; placeholder?: string; multiline?: boolean; validate?: (v: string) => string | null }) {
  const [v, setV] = useState(value)
  const [prev, setPrev] = useState(value)
  const [err, setErr] = useState<string | null>(null)
  if (prev !== value) {
    setPrev(value)
    setV(value)
  }
  const commit = () => {
    if (v === value) return
    const e = validate?.(v) ?? null
    setErr(e)
    if (e) return
    onCommit(v)
  }
  const common = {
    'aria-label': ariaLabel,
    'aria-invalid': !!err || undefined,
    value: v,
    placeholder,
    onChange: (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => setV(e.target.value),
    onBlur: commit,
    onKeyDown: (e: React.KeyboardEvent) => {
      e.stopPropagation()
      if (e.key === 'Enter' && !multiline) commit()
      if (e.key === 'Escape') {
        setV(value)
        setErr(null)
      }
    },
  }
  return (
    <>
      {multiline ? <textarea rows={4} {...common} className={clsx(inputCls, 'font-mono text-[11px]')} /> : <input {...common} className={small} />}
      {err && <span className="text-[11px] text-red-600 dark:text-red-400">{err}</span>}
    </>
  )
}

function GeneralTab({ fields }: { fields: DesignField[] }) {
  const t = useT()
  const commit = useCommit(fields.map((f) => f.key))
  const f = fields[0]
  const multi = fields.length > 1
  const all = useDesignFields()
  const same = <K extends keyof DesignField['props']>(k: K) => fields.every((x) => x.props[k] === f.props[k])
  return (
    <>
      {!multi && (
        <label className={label}>
          <span className="font-medium">{t('fd.name')}</span>
          <CommitInput
            ariaLabel={t('fd.name')}
            value={f.name}
            onCommit={(v) => commit({ name: v.trim() })}
            validate={(v) => {
              const n = v.trim()
              if (!n) return t('fd.nameEmpty')
              if (n !== f.name && f.kind !== 'radio' && all.some((x) => x.name === n && x.key !== f.key && !x.deleted)) return t('fd.nameTaken')
              if (f.source === 'existing' && n.includes('.') !== f.origName.includes('.')) return t('fd.nameDots')
              return null
            }}
          />
          {f.kind === 'radio' && <span className="text-[11px] text-neutral-400">{t('fd.radioGroupHint')}</span>}
        </label>
      )}
      <label className={label}>
        <span className="font-medium">{t('fd.tooltip')}</span>
        <CommitInput ariaLabel={t('fd.tooltip')} value={same('tooltip') ? f.props.tooltip : ''} placeholder={same('tooltip') ? undefined : t('fd.mixed')} onCommit={(v) => commit({ tooltip: v })} />
      </label>
      <label className={label}>
        <span className="font-medium">{t('fd.visibility')}</span>
        <select className={small} value={same('visibility') ? f.props.visibility : ''} onChange={(e) => commit({ visibility: e.target.value as FieldVisibility })}>
          {!same('visibility') && <option value="">{t('fd.mixed')}</option>}
          <option value="visible">{t('fd.vis.visible')}</option>
          <option value="hidden">{t('fd.vis.hidden')}</option>
          <option value="noprint">{t('fd.vis.noprint')}</option>
          <option value="noview">{t('fd.vis.noview')}</option>
        </select>
      </label>
      <div className="grid grid-cols-2 gap-2 text-xs">
        <Check label={t('fd.required')} checked={fields.every((x) => x.props.required)} mixed={!same('required')} onChange={(b) => commit({ required: b })} />
        <Check label={t('fd.readonly')} checked={fields.every((x) => x.props.readonly)} mixed={!same('readonly')} onChange={(b) => commit({ readonly: b })} />
      </div>
      {!multi && (f.kind === 'text' || f.kind === 'multiline') && (
        <>
          <Check label={t('fd.multiline')} checked={f.props.multiline} onChange={(b) => commit({ multiline: b })} />
          <label className={label}>
            <span className="font-medium">{t('fd.maxLen')}</span>
            <input type="number" min={0} max={100000} className={small} value={f.props.max_len || ''} placeholder={t('fd.noLimit')} onChange={(e) => commit({ max_len: Math.max(0, Number(e.target.value) || 0) }, true)} onKeyDown={(e) => e.stopPropagation()} />
          </label>
        </>
      )}
      {!multi && <GeometryFields f={f} />}
    </>
  )
}

function GeometryFields({ f }: { f: DesignField }) {
  const t = useT()
  const commit = useCommit([f.key])
  const [x0, y0, x1, y1] = f.rect
  const set = (i: 0 | 1 | 2 | 3, v: number) => {
    if (!Number.isFinite(v)) return
    const w = x1 - x0
    const h = y1 - y0
    const r: RectT = i === 0 ? [v, y0, v + w, y1] : i === 1 ? [x0, v, x1, v + h] : i === 2 ? [x0, y0, x0 + Math.max(4, v), y1] : [x0, y0, x1, y0 + Math.max(4, v)]
    commit({ rect: r }, true)
  }
  const num = (lbl: string, v: number, i: 0 | 1 | 2 | 3) => (
    <label className="flex items-center gap-1 text-[11px] text-neutral-500">
      <span className="w-3 shrink-0">{lbl}</span>
      <input type="number" step={1} value={Math.round(v * 10) / 10} onChange={(e) => set(i, Number(e.target.value))} onKeyDown={(e) => e.stopPropagation()} className={clsx(small, 'tabular-nums')} />
    </label>
  )
  return (
    <fieldset className="space-y-1">
      <legend className="text-xs font-medium text-neutral-600 dark:text-neutral-400">{t('fd.position', { page: f.page })}</legend>
      <div className="grid grid-cols-2 gap-1.5">
        {num('X', x0, 0)}
        {num('Y', y0, 1)}
        {num('W', x1 - x0, 2)}
        {num('H', y1 - y0, 3)}
      </div>
    </fieldset>
  )
}

function Check({ label: text, checked, onChange, mixed, disabled }: { label: string; checked: boolean; onChange: (b: boolean) => void; mixed?: boolean; disabled?: boolean }) {
  return (
    <label className={clsx('flex items-center gap-1.5 text-xs text-neutral-700 dark:text-neutral-300', disabled && 'opacity-40')}>
      <input
        type="checkbox"
        className="accent-brand-600"
        disabled={disabled}
        checked={checked}
        ref={(el) => {
          if (el) el.indeterminate = !!mixed
        }}
        onChange={(e) => onChange(e.target.checked)}
      />
      {text}
    </label>
  )
}

// ---- Appearance ---------------------------------------------------------------------------------

function ColorRow({ text, value, allowNone, onChange }: { text: string; value: string | null; allowNone?: boolean; onChange: (c: string, live: boolean) => void }) {
  const t = useT()
  return (
    <div className="flex items-center justify-between gap-2 text-xs text-neutral-600 dark:text-neutral-400">
      <span className="font-medium">{text}</span>
      <span className="flex items-center gap-1.5">
        {allowNone && (
          <label className="flex items-center gap-1 text-[11px]">
            <input type="checkbox" className="accent-brand-600" checked={value == null} onChange={(e) => onChange(e.target.checked ? 'none' : '#000000', false)} />
            {t('fd.none')}
          </label>
        )}
        <input type="color" aria-label={text} value={value ?? '#ffffff'} disabled={value == null} onChange={(e) => onChange(e.target.value, true)} className="h-6 w-8 cursor-pointer rounded border border-neutral-300 bg-transparent p-0 disabled:opacity-30 dark:border-neutral-600" />
      </span>
    </div>
  )
}

const FONTS: { v: FieldFontName; label: string }[] = [
  { v: 'helv', label: 'Helvetica' },
  { v: 'hebo', get label() { return translate('viewer.fieldPropertiesPanel.helveticaBold') } },
  { v: 'tiro', label: 'Times' },
  { v: 'tibo', get label() { return translate('viewer.fieldPropertiesPanel.timesBold') } },
  { v: 'cour', label: 'Courier' },
  { v: 'cobo', get label() { return translate('viewer.fieldPropertiesPanel.courierBold') } },
]

function AppearanceTab({ fields }: { fields: DesignField[] }) {
  const t = useT()
  const commit = useCommit(fields.map((f) => f.key))
  const f = fields[0]
  const hasText = fields.every((x) => !['checkbox', 'radio', 'signature', 'initials', 'image', 'barcode'].includes(x.kind))
  return (
    <>
      <ColorRow text={t('fd.borderColor')} value={f.props.border_color} allowNone onChange={(c, live) => commit({ border_color: c }, live)} />
      <ColorRow text={t('fd.fillColor')} value={f.props.fill_color} allowNone onChange={(c, live) => commit({ fill_color: c }, live)} />
      <div className="grid grid-cols-2 gap-2">
        <label className={label}>
          <span className="font-medium">{t('fd.borderWidth')}</span>
          <select className={small} value={String(f.props.border_width)} onChange={(e) => commit({ border_width: Number(e.target.value) })}>
            {[0, 1, 2, 3].map((w) => (
              <option key={w} value={w}>
                {w === 0 ? t('fd.none') : t(w === 1 ? 'fd.thin' : w === 2 ? 'fd.medium' : 'fd.thick')}
              </option>
            ))}
            {![0, 1, 2, 3].includes(f.props.border_width) && <option value={f.props.border_width}>{t('viewer.fieldPropertiesPanel.borderWidthPt', { border_width: f.props.border_width })}</option>}
          </select>
        </label>
        <label className={label}>
          <span className="font-medium">{t('fd.borderStyle')}</span>
          <select className={small} value={f.props.border_style} onChange={(e) => commit({ border_style: e.target.value as BorderStyle })}>
            {(['solid', 'dashed', 'beveled', 'inset', 'underline'] as const).map((b) => (
              <option key={b} value={b}>
                {t(`fd.border.${b}` as MessageKey)}
              </option>
            ))}
          </select>
        </label>
      </div>
      {hasText && (
        <>
          <ColorRow text={t('fd.textColor')} value={f.props.text_color} onChange={(c, live) => commit({ text_color: c }, live)} />
          <div className="grid grid-cols-[1fr_5rem] gap-2">
            <label className={label}>
              <span className="font-medium">{t('fd.font')}</span>
              <select className={small} value={f.props.font} onChange={(e) => commit({ font: e.target.value as FieldFontName })}>
                {FONTS.map((x) => (
                  <option key={x.v} value={x.v}>
                    {x.label}
                  </option>
                ))}
              </select>
            </label>
            <label className={label}>
              <span className="font-medium">{t('fd.fontSize')}</span>
              <select className={small} value={String(f.props.font_size)} onChange={(e) => commit({ font_size: Number(e.target.value) })}>
                <option value="0">{t('fd.auto')}</option>
                {[6, 8, 9, 10, 11, 12, 14, 16, 18, 24, 36].map((n) => (
                  <option key={n} value={n}>
                    {n}
                  </option>
                ))}
                {![0, 6, 8, 9, 10, 11, 12, 14, 16, 18, 24, 36].includes(f.props.font_size) && <option value={f.props.font_size}>{f.props.font_size}</option>}
              </select>
            </label>
          </div>
          {fields.every((x) => ['text', 'multiline', 'date', 'combobox'].includes(x.kind)) && (
            <div role="radiogroup" aria-label={t('fd.align')} className="flex items-center gap-1 text-xs">
              <span className="me-auto font-medium text-neutral-600 dark:text-neutral-400">{t('fd.align')}</span>
              {(['left', 'center', 'right'] as Align[]).map((a) => (
                <button key={a} type="button" role="radio" aria-checked={f.props.align === a} onClick={() => commit({ align: a })} className={clsx('rounded px-2 py-0.5', f.props.align === a ? 'bg-brand-100 text-brand-700 dark:bg-brand-900/50 dark:text-brand-200' : 'hover:bg-neutral-100 dark:hover:bg-neutral-800')}>
                  {t(`fd.align.${a}` as MessageKey)}
                </button>
              ))}
            </div>
          )}
        </>
      )}
      {fields.length === 1 && f.kind === 'button' && (
        <label className={label}>
          <span className="font-medium">{t('fd.caption')}</span>
          <CommitInput ariaLabel={t('fd.caption')} value={f.props.caption} onCommit={(v) => commit({ caption: v })} />
        </label>
      )}
    </>
  )
}

// ---- Options ------------------------------------------------------------------------------------

function OptionsTab({ f }: { f: DesignField }) {
  const t = useT()
  const commit = useCommit([f.key])
  if (f.kind === 'barcode') return <BarcodeOptions f={f} />
  if (f.kind === 'radio' || f.kind === 'checkbox') {
    const editable = f.source === 'new'
    return (
      <label className={label}>
        <span className="font-medium">{t('fd.exportValue')}</span>
        {editable ? (
          <CommitInput
            ariaLabel={t('fd.exportValue')}
            value={f.props.export_value}
            onCommit={(v) => {
              const s = useViewer.getState()
              s.updateOp(f.opId!, { export_value: v.trim() || (f.kind === 'checkbox' ? 'Yes' : 'Choice1') } as Partial<FieldPatch>)
            }}
          />
        ) : (
          <span className="rounded bg-neutral-100 px-2 py-1 font-mono text-[11px] dark:bg-neutral-800">{f.props.export_value || t('common.yes')}</span>
        )}
        <span className="text-[11px] text-neutral-400">{t(f.kind === 'radio' ? 'fd.exportRadioHint' : 'fd.exportCheckHint')}</span>
      </label>
    )
  }
  return <ChoiceOptions options={f.props.options} onChange={(o) => commit({ options: o })} />
}

function BarcodeOptions({ f }: { f: DesignField }) {
  const t = useT()
  const b = f.props.barcode ?? { symbology: 'qr', format: 'tab-delimited', encode_fields: 'all', include_field_names: true }
  const editable = f.source === 'new' && !!f.opId
  const set = (p: Partial<BarcodeSpec>) => useViewer.getState().updateOp(f.opId!, { barcode: { ...b, ...p } } as Partial<FieldPatch>)
  return (
    <div className="space-y-2">
      <label className={label}>
        <span className="font-medium">{t('fd.symbology')}</span>
        <select className={small} disabled={!editable} value={b.symbology} onChange={(e) => set({ symbology: e.target.value as BarcodeSpec['symbology'] })}>
          <option value="qr">{t('viewer.fieldPropertiesPanel.qrCode')}</option>
          <option value="pdf417">{t('viewer.fieldPropertiesPanel.pdf417')}</option>
          <option value="datamatrix">{t('viewer.fieldPropertiesPanel.dataMatrix')}</option>
        </select>
      </label>
      <label className={label}>
        <span className="font-medium">{t('fd.barcodeData')}</span>
        <select className={small} disabled={!editable} value={b.format} onChange={(e) => set({ format: e.target.value as BarcodeSpec['format'] })}>
          <option value="tab-delimited">{t('fd.barcodeTab')}</option>
          <option value="xml">XML</option>
          <option value="json">JSON</option>
        </select>
      </label>
      <Check label={t('fd.barcodeNames')} disabled={!editable} checked={b.include_field_names} onChange={(v) => set({ include_field_names: v })} />
      <p className="text-[11px] text-neutral-400">{t(editable ? 'fd.barcodeHint' : 'fd.barcodeSaved')}</p>
    </div>
  )
}

function ChoiceOptions({ options, onChange }: { options: [string, string][]; onChange: (o: [string, string][]) => void }) {
  const t = useT()
  const [item, setItem] = useState('')
  const [exp, setExp] = useState('')
  const add = () => {
    const l = item.trim()
    if (!l) return
    onChange([...options, [exp.trim() || l, l]])
    setItem('')
    setExp('')
  }
  const move = (i: number, d: number) => {
    const j = i + d
    if (j < 0 || j >= options.length) return
    const next = options.slice()
    ;[next[i], next[j]] = [next[j], next[i]]
    onChange(next)
  }
  return (
    <div className="space-y-2">
      <div className="grid grid-cols-2 gap-1.5">
        <label className={label}>
          <span className="font-medium">{t('fd.item')}</span>
          <input className={small} value={item} onChange={(e) => setItem(e.target.value)} onKeyDown={(e) => {
            e.stopPropagation()
            if (e.key === 'Enter') add()
          }} />
        </label>
        <label className={label}>
          <span className="font-medium">{t('fd.exportValue')}</span>
          <input className={small} value={exp} placeholder={t('fd.optional')} onChange={(e) => setExp(e.target.value)} onKeyDown={(e) => {
            e.stopPropagation()
            if (e.key === 'Enter') add()
          }} />
        </label>
      </div>
      <button type="button" className={clsx(btnCls, 'h-7 w-full text-xs')} onClick={add} disabled={!item.trim()}>
        <Plus size={13} /> {t('fd.addItem')}
      </button>
      <ul className="divide-y divide-neutral-100 rounded-md border border-neutral-200 text-xs dark:divide-neutral-800 dark:border-neutral-700" aria-label={t('fd.items')}>
        {options.length === 0 && <li className="px-2 py-2 text-neutral-400">{t('fd.noItems')}</li>}
        {options.map(([v, l], i) => (
          <li key={`${i}-${v}`} className="flex items-center gap-1 px-1.5 py-1">
            <span className="min-w-0 flex-1 truncate">
              {l}
              {v !== l && <span className="ms-1 font-mono text-[10px] text-neutral-400">= {v}</span>}
            </span>
            <button type="button" aria-label={t('fd.moveUp')} disabled={i === 0} onClick={() => move(i, -1)} className="rounded p-0.5 text-neutral-400 hover:text-neutral-700 disabled:opacity-30">
              <ArrowUp size={12} />
            </button>
            <button type="button" aria-label={t('fd.moveDown')} disabled={i === options.length - 1} onClick={() => move(i, 1)} className="rounded p-0.5 text-neutral-400 hover:text-neutral-700 disabled:opacity-30">
              <ArrowDown size={12} />
            </button>
            <button type="button" aria-label={t('common.remove')} onClick={() => onChange(options.filter((_, j) => j !== i))} className="rounded p-0.5 text-neutral-400 hover:text-red-600">
              <Trash2 size={12} />
            </button>
          </li>
        ))}
      </ul>
    </div>
  )
}

// ---- server-written tabs ------------------------------------------------------------------------

/** Format / Validate / Calculate need the field saved and no pending edits. */
function ServerTab({ f, children }: { f: DesignField; children: (f: DesignField) => ReactNode }) {
  const t = useT()
  const dirty = useViewer((s) => s.ops.length + s.newFields.length)
  if (f.source === 'new' || !f.detail) {
    return (
      <div className="space-y-2 text-xs text-neutral-500">
        <p>{t('fd.saveForScripts')}</p>
        <button type="button" className={btnPrimaryCls} onClick={requestSave}>
          {t('v.save')}
        </button>
      </div>
    )
  }
  return (
    <>
      {dirty > 0 && <p className="rounded bg-amber-50 px-2 py-1 text-[11px] text-amber-900 dark:bg-amber-950/40 dark:text-amber-200">{t('fd.scriptsNeedSave')}</p>}
      {children(f)}
    </>
  )
}

function runForms(path: 'format' | 'calculate', body: Record<string, unknown>, labelKey: MessageKey, success: string) {
  if (blockedByPendingEdits()) return
  void runServerChange((fid, pw) => formsPro(path, { file_id: fid, password: pw ?? null, ...body }), { label: labelKey, success })
}

const DATE_FORMATS = ['mm/dd/yyyy', 'dd/mm/yyyy', 'yyyy-mm-dd', 'm/d/yy', 'mm/dd/yy', 'dd.mm.yyyy', 'd-mmm-yy', 'mmm d, yyyy', 'mmmm d, yyyy', 'mm/yy', 'mmm-yy']
const TIME_FORMATS = ['HH:MM', 'h:MM tt', 'HH:MM:ss', 'h:MM:ss tt']
const SEP_EXAMPLES = ['1,234.56', '1234.56', '1.234,56', '1234,56']

function FormatTab({ f }: { f: DesignField }) {
  const t = useT()
  const cur = f.detail?.format
  const [spec, setSpec] = useState<FieldFormat>(() => cur ?? { kind: 'none' })
  const set = (p: Partial<FieldFormat>) => setSpec((s) => ({ ...s, ...p }))
  const kinds: FieldFormat['kind'][] = ['none', 'number', 'percent', 'date', 'time', 'zip', 'zip4', 'phone', 'ssn', 'mask', 'custom']
  const preview = previewFormat(spec, t)
  const apply = () => {
    const body: Record<string, unknown> = { field: f.origName, format: spec.kind }
    if (spec.kind === 'number' || spec.kind === 'percent') Object.assign(body, { decimals: spec.decimals ?? 2, separator_style: spec.separator_style ?? 0 })
    if (spec.kind === 'number') Object.assign(body, { negative_style: spec.negative_style ?? 0, currency_symbol: spec.currency_symbol ?? '', currency_prepend: spec.currency_prepend !== false })
    if (spec.kind === 'date') body.date_format = spec.date_format || 'mm/dd/yyyy'
    if (spec.kind === 'time') body.time_format = spec.time_format || 'HH:MM'
    if (spec.kind === 'mask') body.mask = spec.mask ?? ''
    if (spec.kind === 'custom') Object.assign(body, { format_script: spec.format_script || null, keystroke_script: spec.keystroke_script || null })
    runForms('format', { formats: [body] }, 'fd.busy.format', t('fd.formatSaved'))
  }
  return (
    <>
      <label className={label}>
        <span className="font-medium">{t('fd.formatCategory')}</span>
        <select className={small} value={spec.kind} onChange={(e) => set({ kind: e.target.value as FieldFormat['kind'] })}>
          {kinds.map((k) => (
            <option key={k} value={k}>
              {t(`fd.fmt.${k}` as MessageKey)}
            </option>
          ))}
        </select>
      </label>
      {(spec.kind === 'number' || spec.kind === 'percent') && (
        <div className="grid grid-cols-2 gap-2">
          <label className={label}>
            <span className="font-medium">{t('fd.decimals')}</span>
            <input type="number" min={0} max={10} className={small} value={spec.decimals ?? 2} onChange={(e) => set({ decimals: Math.min(10, Math.max(0, Number(e.target.value) || 0)) })} onKeyDown={(e) => e.stopPropagation()} />
          </label>
          <label className={label}>
            <span className="font-medium">{t('fd.separator')}</span>
            <select className={small} value={spec.separator_style ?? 0} onChange={(e) => set({ separator_style: Number(e.target.value) })}>
              {SEP_EXAMPLES.map((x, i) => (
                <option key={x} value={i}>
                  {x}
                </option>
              ))}
            </select>
          </label>
        </div>
      )}
      {spec.kind === 'number' && (
        <>
          <div className="grid grid-cols-2 gap-2">
            <label className={label}>
              <span className="font-medium">{t('fd.currency')}</span>
              <select className={small} value={spec.currency_symbol ?? ''} onChange={(e) => set({ currency_symbol: e.target.value })}>
                {['', '$', '€', '£', '¥', 'CHF ', 'kr '].map((c) => (
                  <option key={c} value={c}>
                    {c || t('fd.none')}
                  </option>
                ))}
              </select>
            </label>
            <label className={label}>
              <span className="font-medium">{t('fd.negative')}</span>
              <select className={small} value={spec.negative_style ?? 0} onChange={(e) => set({ negative_style: Number(e.target.value) })}>
                <option value={0}>-1,234.01</option>
                <option value={1}>{t('fd.negRed')}</option>
                <option value={2}>(1,234.01)</option>
                <option value={3}>{t('fd.negRedParens')}</option>
              </select>
            </label>
          </div>
          {spec.currency_symbol ? <Check label={t('fd.currencyBefore')} checked={spec.currency_prepend !== false} onChange={(b) => set({ currency_prepend: b })} /> : null}
        </>
      )}
      {spec.kind === 'date' && <PatternPicker value={spec.date_format || 'mm/dd/yyyy'} options={DATE_FORMATS} onChange={(v) => set({ date_format: v })} />}
      {spec.kind === 'time' && <PatternPicker value={spec.time_format || 'HH:MM'} options={TIME_FORMATS} onChange={(v) => set({ time_format: v })} />}
      {spec.kind === 'mask' && (
        <label className={label}>
          <span className="font-medium">{t('fd.mask')}</span>
          <input className={small} value={spec.mask ?? ''} placeholder="AAA-9999" onChange={(e) => set({ mask: e.target.value })} onKeyDown={(e) => e.stopPropagation()} />
          <span className="text-[11px] text-neutral-400">{t('fd.maskHint')}</span>
        </label>
      )}
      {spec.kind === 'custom' && (
        <>
          <label className={label}>
            <span className="font-medium">{t('fd.formatScript')}</span>
            <textarea rows={3} className={clsx(inputCls, 'font-mono text-[11px]')} value={spec.format_script ?? ''} onChange={(e) => set({ format_script: e.target.value })} onKeyDown={(e) => e.stopPropagation()} />
          </label>
          <label className={label}>
            <span className="font-medium">{t('fd.keystrokeScript')}</span>
            <textarea rows={3} className={clsx(inputCls, 'font-mono text-[11px]')} value={spec.keystroke_script ?? ''} onChange={(e) => set({ keystroke_script: e.target.value })} onKeyDown={(e) => e.stopPropagation()} />
          </label>
        </>
      )}
      {preview && (
        <p className="text-[11px] text-neutral-500">
          {t('fd.example')}: <span className="font-mono text-neutral-800 dark:text-neutral-200">{preview}</span>
        </p>
      )}
      <button type="button" className={clsx(btnPrimaryCls, 'w-full')} onClick={apply} disabled={spec.kind === 'custom' && !spec.format_script && !spec.keystroke_script}>
        {t('fd.applyFormat')}
      </button>
    </>
  )
}

function PatternPicker({ value, options, onChange }: { value: string; options: string[]; onChange: (v: string) => void }) {
  const t = useT()
  const custom = !options.includes(value)
  return (
    <label className={label}>
      <span className="font-medium">{t('fd.pattern')}</span>
      <select className={small} value={custom ? '__custom' : value} onChange={(e) => onChange(e.target.value === '__custom' ? value : e.target.value)}>
        {options.map((o) => (
          <option key={o} value={o}>
            {o}
          </option>
        ))}
        <option value="__custom">{t('fd.customPattern')}</option>
      </select>
      {custom && <input className={small} value={value} onChange={(e) => onChange(e.target.value)} onKeyDown={(e) => e.stopPropagation()} />}
    </label>
  )
}

function previewFormat(spec: FieldFormat, t: TFunction): string | null {
  const sample = new Date(2026, 10, 29, 14, 5, 0)
  const parts = { y: sample.getFullYear(), m: sample.getMonth() + 1, d: sample.getDate(), H: 14, M: 5, s: 0 }
  switch (spec.kind) {
    case 'number':
      return displayValue(spec, '-1234.5')
    case 'percent':
      return displayValue(spec, '0.125')
    case 'date':
      return formatDateParts(parts, spec.date_format || 'mm/dd/yyyy')
    case 'time':
      return formatDateParts(parts, spec.time_format || 'HH:MM')
    case 'zip':
      return '12345'
    case 'zip4':
      return '12345-6789'
    case 'phone':
      return '(555) 123-4567'
    case 'ssn':
      return '123-45-6789'
    case 'none':
      return t('fd.fmt.none')
    default:
      return null
  }
}

/** Calculation of a field restated for /calculate (used to keep it when only validation changes). */
function calcBody(name: string, c: FieldCalculation | null | undefined): Record<string, unknown> | null {
  if (!c) return null
  if (c.kind === 'predefined') return { field: name, kind: 'predefined', op: c.op ?? 'sum', fields: c.fields ?? [] }
  return c.script ? { field: name, kind: 'custom', script: c.script } : null
}

function validateBody(name: string, v: FieldValidation | null | undefined): Record<string, unknown> | null {
  if (!v) return null
  if (v.kind === 'range') return { field: name, kind: 'validate', range_min: v.min ?? null, range_max: v.max ?? null }
  return v.script ? { field: name, kind: 'validate', validate_script: v.script } : null
}

function ValidateTab({ f }: { f: DesignField }) {
  const t = useT()
  const cur = f.detail?.validate
  const [kind, setKind] = useState<'none' | 'range' | 'custom'>(cur?.kind ?? 'none')
  const [min, setMin] = useState(cur?.min != null ? String(cur.min) : '')
  const [max, setMax] = useState(cur?.max != null ? String(cur.max) : '')
  const [script, setScript] = useState(cur?.kind === 'custom' ? cur.script ?? '' : '')
  const apply = () => {
    const name = f.origName
    let calcs: Record<string, unknown>[]
    if (kind === 'none') calcs = [{ field: name, kind: 'none' }, calcBody(name, f.detail?.calculate)].filter((x): x is Record<string, unknown> => !!x)
    else if (kind === 'range') calcs = [{ field: name, kind: 'validate', range_min: min.trim() === '' ? null : Number(min), range_max: max.trim() === '' ? null : Number(max) }]
    else calcs = [{ field: name, kind: 'validate', validate_script: script }]
    runForms('calculate', { calculations: calcs, set_order: false }, 'fd.busy.validate', t('fd.validateSaved'))
  }
  const bad = kind === 'range' && ((min.trim() === '' && max.trim() === '') || (min.trim() !== '' && !Number.isFinite(Number(min))) || (max.trim() !== '' && !Number.isFinite(Number(max))))
  return (
    <>
      <div role="radiogroup" aria-label={t('fd.tab.validate')} className="space-y-1.5 text-xs">
        <Radio checked={kind === 'none'} onChange={() => setKind('none')} label={t('fd.val.none')} />
        <Radio checked={kind === 'range'} onChange={() => setKind('range')} label={t('fd.val.range')} />
        {kind === 'range' && (
          <div className="grid grid-cols-2 gap-2 ps-5">
            <label className={label}>
              <span>{t('fd.min')}</span>
              <input className={small} inputMode="decimal" value={min} onChange={(e) => setMin(e.target.value)} onKeyDown={(e) => e.stopPropagation()} />
            </label>
            <label className={label}>
              <span>{t('fd.max')}</span>
              <input className={small} inputMode="decimal" value={max} onChange={(e) => setMax(e.target.value)} onKeyDown={(e) => e.stopPropagation()} />
            </label>
          </div>
        )}
        <Radio checked={kind === 'custom'} onChange={() => setKind('custom')} label={t('fd.val.custom')} />
        {kind === 'custom' && <textarea rows={4} aria-label={t('fd.val.custom')} className={clsx(inputCls, 'font-mono text-[11px]')} value={script} placeholder={t('viewer.fieldPropertiesPanel.eventRcEventValueLength')} onChange={(e) => setScript(e.target.value)} onKeyDown={(e) => e.stopPropagation()} />}
      </div>
      <button type="button" className={clsx(btnPrimaryCls, 'w-full')} disabled={bad || (kind === 'custom' && !script.trim())} onClick={apply}>
        {t('fd.applyValidate')}
      </button>
    </>
  )
}

function Radio({ checked, onChange, label: text }: { checked: boolean; onChange: () => void; label: string }) {
  return (
    <label className="flex items-center gap-1.5 text-neutral-700 dark:text-neutral-300">
      <input type="radio" className="accent-brand-600" checked={checked} onChange={onChange} />
      {text}
    </label>
  )
}

function CalculateTab({ f }: { f: DesignField }) {
  const t = useT()
  const cur = f.detail?.calculate
  const all = useDesignFields()
  const candidates = useMemo(() => Array.from(new Set(all.filter((x) => x.source === 'existing' && !x.deleted && (x.kind === 'text' || x.kind === 'combobox' || x.kind === 'checkbox') && x.origName !== f.origName).map((x) => x.origName))), [all, f.origName])
  const [kind, setKind] = useState<'none' | 'predefined' | 'sfn' | 'custom'>(cur?.kind ?? 'none')
  const [op, setOp] = useState<NonNullable<FieldCalculation['op']>>(cur?.op ?? 'sum')
  const [picked, setPicked] = useState<string[]>(cur?.fields ?? [])
  const [expr, setExpr] = useState(cur?.kind === 'sfn' ? cur.expression ?? '' : '')
  const [script, setScript] = useState(cur?.kind === 'custom' ? cur.script ?? '' : '')
  const apply = () => {
    const name = f.origName
    let calcs: Record<string, unknown>[]
    if (kind === 'none') calcs = [{ field: name, kind: 'none' }, validateBody(name, f.detail?.validate)].filter((x): x is Record<string, unknown> => !!x)
    else if (kind === 'predefined') calcs = [{ field: name, kind: 'predefined', op, fields: picked }]
    else if (kind === 'sfn') calcs = [{ field: name, kind: 'sfn', expression: expr }]
    else calcs = [{ field: name, kind: 'custom', script }]
    runForms('calculate', { calculations: calcs, set_order: true }, 'fd.busy.calculate', t('fd.calculateSaved'))
  }
  const disabled = (kind === 'predefined' && !picked.length) || (kind === 'sfn' && !expr.trim()) || (kind === 'custom' && !script.trim())
  return (
    <>
      <div role="radiogroup" aria-label={t('fd.tab.calculate')} className="space-y-1.5 text-xs">
        <Radio checked={kind === 'none'} onChange={() => setKind('none')} label={t('fd.calc.none')} />
        <Radio checked={kind === 'predefined'} onChange={() => setKind('predefined')} label={t('fd.calc.predefined')} />
        {kind === 'predefined' && (
          <div className="space-y-1.5 ps-5">
            <select className={small} aria-label={t('fd.calc.op')} value={op} onChange={(e) => setOp(e.target.value as typeof op)}>
              {(['sum', 'product', 'average', 'min', 'max'] as const).map((o) => (
                <option key={o} value={o}>
                  {t(`fd.calc.${o}` as MessageKey)}
                </option>
              ))}
            </select>
            <fieldset className="max-h-36 overflow-auto rounded-md border border-neutral-200 p-1.5 dark:border-neutral-700">
              <legend className="px-1 text-[11px] text-neutral-500">{t('fd.calc.pick')}</legend>
              {candidates.length === 0 && <p className="text-[11px] text-neutral-400">{t('fd.calc.noFields')}</p>}
              {candidates.map((n) => (
                <Check key={n} label={n} checked={picked.includes(n)} onChange={(b) => setPicked((p) => (b ? [...p, n] : p.filter((x) => x !== n)))} />
              ))}
            </fieldset>
          </div>
        )}
        <Radio checked={kind === 'sfn'} onChange={() => setKind('sfn')} label={t('fd.calc.sfn')} />
        {kind === 'sfn' && (
          <div className="ps-5">
            <input aria-label={t('fd.calc.sfn')} className={clsx(small, 'font-mono')} value={expr} placeholder={t('viewer.fieldPropertiesPanel.priceQtyDiscount')} onChange={(e) => setExpr(e.target.value)} onKeyDown={(e) => e.stopPropagation()} />
            <span className="text-[11px] text-neutral-400">{t('fd.calc.sfnHint')}</span>
          </div>
        )}
        <Radio checked={kind === 'custom'} onChange={() => setKind('custom')} label={t('fd.calc.custom')} />
        {kind === 'custom' && <textarea rows={4} aria-label={t('fd.calc.custom')} className={clsx(inputCls, 'font-mono text-[11px]')} value={script} placeholder={t('viewer.fieldPropertiesPanel.eventValueThisGetfieldA')} onChange={(e) => setScript(e.target.value)} onKeyDown={(e) => e.stopPropagation()} />}
      </div>
      <button type="button" className={clsx(btnPrimaryCls, 'w-full')} disabled={disabled} onClick={apply}>
        {t('fd.applyCalculate')}
      </button>
    </>
  )
}

// ---- Actions ------------------------------------------------------------------------------------

function ActionsTab({ f }: { f: DesignField }) {
  const t = useT()
  const commit = useCommit([f.key])
  const pages = useViewer((s) => s.info?.page_count ?? 1)
  const a: FieldAction = f.props.action ?? { type: 'none' }
  const set = (p: Partial<FieldAction>) => commit({ action: { ...a, ...p } })
  const types: FieldAction['type'][] = ['none', 'submit', 'reset', 'uri', 'goto', 'javascript', 'import-image']
  if (!isProKind(f.kind)) return null
  return (
    <>
      <label className={label}>
        <span className="font-medium">{t('fd.onClick')}</span>
        <select className={small} value={a.type} onChange={(e) => commit({ action: { type: e.target.value as FieldAction['type'] } })}>
          {types.map((x) => (
            <option key={x} value={x}>
              {t(`fd.act.${x}` as MessageKey)}
            </option>
          ))}
        </select>
      </label>
      {(a.type === 'submit' || a.type === 'uri') && (
        <label className={label}>
          <span className="font-medium">{t('fd.url')}</span>
          <CommitInput ariaLabel={t('fd.url')} value={a.url ?? ''} placeholder="https://" onCommit={(v) => set({ url: v.trim() })} validate={(v) => (/^(https?:|mailto:)/i.test(v.trim()) ? null : t('fd.badUrl'))} />
        </label>
      )}
      {a.type === 'submit' && (
        <label className={label}>
          <span className="font-medium">{t('fd.submitAs')}</span>
          <select className={small} value={a.format ?? 'fdf'} onChange={(e) => set({ format: e.target.value as FieldAction['format'] })}>
            <option value="fdf">FDF</option>
            <option value="xfdf">XFDF</option>
            <option value="html">HTML</option>
            <option value="pdf">PDF</option>
          </select>
        </label>
      )}
      {a.type === 'goto' && (
        <label className={label}>
          <span className="font-medium">{t('fd.targetPage')}</span>
          <input type="number" min={1} max={pages} className={small} value={a.page ?? 1} onChange={(e) => set({ page: Math.min(pages, Math.max(1, Number(e.target.value) || 1)) })} onKeyDown={(e) => e.stopPropagation()} />
        </label>
      )}
      {a.type === 'javascript' && (
        <label className={label}>
          <span className="font-medium">{t('fd.script')}</span>
          <CommitInput ariaLabel={t('fd.script')} multiline value={a.script ?? ''} placeholder='app.alert("Hello");' onCommit={(v) => set({ script: v })} />
        </label>
      )}
      {(a.type === 'submit' || a.type === 'uri') && !a.url && <p className="text-[11px] text-amber-700 dark:text-amber-300">{t('fd.needsUrl')}</p>}
      <p className="text-[11px] leading-relaxed text-neutral-400">{t('fd.actionsHint')}</p>
    </>
  )
}
