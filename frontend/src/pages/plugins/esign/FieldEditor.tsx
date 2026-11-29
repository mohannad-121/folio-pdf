/**
 * Field placement editor: page renders with drag-to-place fields per participant colour, move,
 * resize, keyboard nudging and a properties panel (required, validation, options, conditions).
 */
import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent, type KeyboardEvent, type PointerEvent as RPointerEvent } from 'react'
import {
  AtSign,
  Briefcase,
  Building,
  CalendarDays,
  ChevronDown,
  CircleDot,
  Copy,
  Paperclip,
  PenLine,
  Signature,
  SquareCheck,
  Stamp,
  TextCursorInput,
  Trash,
  Type,
  User,
} from 'lucide-react'
import clsx from 'clsx'
import { Skeleton } from '../../../components/ui'
import { FIELD_LABEL, FIELD_SIZE, newKey, useBlobUrl, type FieldIn, type FieldType, type Role } from './esignApi'
import { inputCls, labelCls } from './ui'
import { useT } from '../../../lib/i18n'

export interface EditorParticipant {
  key: string
  label: string
  color: string
  role: Role
}

const PALETTE: { type: FieldType; icon: typeof Signature }[] = [
  { type: 'signature', icon: Signature },
  { type: 'initials', icon: PenLine },
  { type: 'date_signed', icon: CalendarDays },
  { type: 'full_name', icon: User },
  { type: 'email', icon: AtSign },
  { type: 'company', icon: Building },
  { type: 'title', icon: Briefcase },
  { type: 'text', icon: TextCursorInput },
  { type: 'checkbox', icon: SquareCheck },
  { type: 'radio', icon: CircleDot },
  { type: 'dropdown', icon: ChevronDown },
  { type: 'attachment', icon: Paperclip },
  { type: 'stamp', icon: Stamp },
]

const DND_TYPE = 'application/x-folio-esign-field'
const TEXTY: FieldType[] = ['full_name', 'email', 'company', 'title', 'text', 'dropdown']

function blankField(type: FieldType, participant: string, page: number, x: number, y: number, pw: number, ph: number): FieldIn {
  const [w, h] = FIELD_SIZE[type]
  const x0 = Math.max(0, Math.min(pw - w, x - w / 2))
  const y0 = Math.max(0, Math.min(ph - h, y - h / 2))
  return {
    key: newKey('f'),
    participant,
    type,
    label: '',
    page,
    rect: [round(x0), round(y0), round(x0 + w), round(y0 + h)],
    required: type !== 'checkbox' && type !== 'attachment',
    read_only: false,
    options: type === 'radio' || type === 'dropdown' ? ['Option 1', 'Option 2'] : [],
    validation: {},
    conditional: null,
    font_size: 0,
    value: '',
  }
}

const round = (n: number) => Math.round(n * 100) / 100

export default function FieldEditor({
  pages,
  pagePath,
  participants,
  fields,
  onChange,
  readOnly = false,
}: {
  pages: [number, number][]
  pagePath: (page: number) => string
  participants: EditorParticipant[]
  fields: FieldIn[]
  onChange?: (fields: FieldIn[]) => void
  readOnly?: boolean
}) {
  const t = useT()
  const signers = participants.filter((p) => p.role !== 'cc')
  const [active, setActive] = useState<string>(signers[0]?.key ?? '')
  const [armed, setArmed] = useState<FieldType | null>(null)
  const [selected, setSelected] = useState<string | null>(null)
  const activeKey = signers.some((p) => p.key === active) ? active : (signers[0]?.key ?? '')
  const colorOf = useMemo(() => Object.fromEntries(participants.map((p) => [p.key, p.color])), [participants])
  const sel = fields.find((f) => f.key === selected) ?? null

  const update = useCallback((key: string, patch: Partial<FieldIn>) => onChange?.(fields.map((f) => (f.key === key ? { ...f, ...patch } : f))), [fields, onChange])
  const remove = (key: string) => {
    onChange?.(fields.filter((f) => f.key !== key).map((f) => (f.conditional?.field === key ? { ...f, conditional: null } : f)))
    setSelected(null)
  }
  const add = (f: FieldIn) => {
    onChange?.([...fields, f])
    setSelected(f.key)
  }

  return (
    <div className={clsx('grid gap-4', readOnly ? 'grid-cols-1' : 'lg:grid-cols-[13rem_minmax(0,1fr)_16rem]')}>
      {!readOnly && (
        <aside className="space-y-3 lg:sticky lg:top-20 lg:self-start" aria-label={t('esign.fieldEditor.fieldPalette')}>
          <div>
            <label htmlFor="esign-active-participant" className={labelCls}>
              {t('esign.fieldEditor.fieldsFor')}
            </label>
            <select id="esign-active-participant" className={inputCls} value={activeKey} onChange={(e) => setActive(e.target.value)}>
              {signers.map((p) => (
                <option key={p.key} value={p.key}>
                  {p.label}
                </option>
              ))}
            </select>
          </div>
          {signers.length === 0 ? (
            <p className="text-sm text-muted">{t('esign.fieldEditor.addAParticipantFirst')}</p>
          ) : (
            <div className="grid grid-cols-2 gap-1.5 lg:grid-cols-1">
              {PALETTE.map(({ type, icon: Icon }) => (
                <button
                  key={type}
                  type="button"
                  draggable
                  onDragStart={(e) => {
                    e.dataTransfer.setData(DND_TYPE, type)
                    e.dataTransfer.effectAllowed = 'copy'
                  }}
                  onClick={() => setArmed(armed === type ? null : type)}
                  aria-pressed={armed === type}
                  className={clsx(
                    'flex items-center gap-2 rounded-lg border px-2.5 py-1.5 text-left text-sm transition focus-visible:outline-2 focus-visible:outline-brand-500',
                    armed === type ? 'border-transparent text-white' : 'border-border bg-surface hover:bg-surface-2',
                  )}
                  style={armed === type ? { backgroundColor: colorOf[activeKey] } : { borderLeft: `3px solid ${colorOf[activeKey] ?? 'transparent'}` }}
                >
                  <Icon size={15} aria-hidden="true" /> {FIELD_LABEL[type]}
                </button>
              ))}
            </div>
          )}
          <p className="text-xs text-muted">{armed ? t('esign.fieldEditor.clickOnAPageTo', { value: FIELD_LABEL[armed].toLowerCase() }) : t('esign.fieldEditor.dragAFieldOntoThe')}</p>
        </aside>
      )}

      <div className="min-w-0 space-y-4" aria-label={t('esign.fieldEditor.documentPages')}>
        {pages.map(([pw, ph], i) => (
          <PageCanvas
            key={i}
            page={i + 1}
            pw={pw}
            ph={ph}
            path={pagePath(i + 1)}
            fields={fields.filter((f) => f.page === i + 1)}
            colorOf={colorOf}
            labelOf={(k) => participants.find((p) => p.key === k)?.label ?? ''}
            selected={selected}
            readOnly={readOnly}
            onSelect={setSelected}
            onMove={(key, rect) => update(key, { rect })}
            onDelete={remove}
            onPlace={(type, x, y) => {
              if (readOnly || !activeKey) return
              add(blankField(type ?? armed ?? 'signature', activeKey, i + 1, x, y, pw, ph))
              setArmed(null)
            }}
            armed={armed}
          />
        ))}
      </div>

      {!readOnly && (
        <aside className="lg:sticky lg:top-20 lg:self-start" aria-label={t('esign.fieldEditor.fieldProperties')}>
          {sel ? (
            <Properties
              field={sel}
              fields={fields}
              participants={signers}
              onChange={(patch) => update(sel.key, patch)}
              onDelete={() => remove(sel.key)}
              onDuplicate={() => {
                const [x0, y0, x1, y1] = sel.rect
                add({ ...sel, key: newKey('f'), rect: [x0 + 12, y0 + 12, x1 + 12, y1 + 12] })
              }}
            />
          ) : (
            <div className="rounded-xl border border-dashed border-border p-4 text-sm text-muted">
              {t('esign.fieldEditor.selectAFieldToEdit')}
            </div>
          )}
        </aside>
      )}
    </div>
  )
}

function PageCanvas({
  page,
  pw,
  ph,
  path,
  fields,
  colorOf,
  labelOf,
  selected,
  readOnly,
  onSelect,
  onMove,
  onDelete,
  onPlace,
  armed,
}: {
  page: number
  pw: number
  ph: number
  path: string
  fields: FieldIn[]
  colorOf: Record<string, string>
  labelOf: (k: string) => string
  selected: string | null
  readOnly: boolean
  onSelect: (k: string | null) => void
  onMove: (key: string, rect: [number, number, number, number]) => void
  onDelete: (key: string) => void
  onPlace: (type: FieldType | null, x: number, y: number) => void
  armed: FieldType | null
}) {
  const t = useT()
  const box = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(0)
  const [visible, setVisible] = useState(page <= 2)
  const { url, error } = useBlobUrl(visible ? path : null)

  useEffect(() => {
    const el = box.current
    if (!el) return
    const ro = new ResizeObserver(() => setWidth(el.clientWidth))
    ro.observe(el)
    setWidth(el.clientWidth)
    const io = new IntersectionObserver((entries) => entries.some((e) => e.isIntersecting) && setVisible(true), { rootMargin: '600px' })
    io.observe(el)
    return () => {
      ro.disconnect()
      io.disconnect()
    }
  }, [])

  const scale = width / pw || 1
  const toPdf = (clientX: number, clientY: number) => {
    const r = box.current!.getBoundingClientRect()
    return [(clientX - r.left) / scale, (clientY - r.top) / scale] as const
  }

  const onDrop = (e: DragEvent) => {
    const type = e.dataTransfer.getData(DND_TYPE) as FieldType
    if (!type || readOnly) return
    e.preventDefault()
    const [x, y] = toPdf(e.clientX, e.clientY)
    onPlace(type, x, y)
  }

  return (
    <div>
      <div className="mb-1 text-xs text-muted">{t('esign.fieldEditor.pagePage', { page })}</div>
      <div
        ref={box}
        className={clsx('relative w-full overflow-hidden rounded-lg border border-border bg-white shadow-sm', armed && 'cursor-crosshair')}
        style={{ aspectRatio: `${pw} / ${ph}` }}
        onDragOver={(e) => {
          if (!readOnly && e.dataTransfer.types.includes(DND_TYPE)) e.preventDefault()
        }}
        onDrop={onDrop}
        onPointerDown={(e) => {
          if (e.target !== e.currentTarget && !(e.target as HTMLElement).dataset.pageImage) return
          if (armed) {
            const [x, y] = toPdf(e.clientX, e.clientY)
            onPlace(null, x, y)
          } else onSelect(null)
        }}
      >
        {url ? (
          <img src={url} alt={t('esign.fieldEditor.pagePage', { page })} data-page-image="1" className="pointer-events-auto absolute inset-0 h-full w-full select-none" draggable={false} />
        ) : error ? (
          <div className="absolute inset-0 grid place-items-center text-sm text-red-600">{error}</div>
        ) : (
          <Skeleton className="absolute inset-0 rounded-none" />
        )}
        {fields.map((f) => (
          <FieldBox
            key={f.key}
            field={f}
            scale={scale}
            pw={pw}
            ph={ph}
            color={colorOf[f.participant] ?? '#64748b'}
            owner={labelOf(f.participant)}
            selected={selected === f.key}
            readOnly={readOnly}
            onSelect={() => onSelect(f.key)}
            onMove={(rect) => onMove(f.key, rect)}
            onDelete={() => onDelete(f.key)}
          />
        ))}
      </div>
    </div>
  )
}

function FieldBox({
  field,
  scale,
  pw,
  ph,
  color,
  owner,
  selected,
  readOnly,
  onSelect,
  onMove,
  onDelete,
}: {
  field: FieldIn
  scale: number
  pw: number
  ph: number
  color: string
  owner: string
  selected: boolean
  readOnly: boolean
  onSelect: () => void
  onMove: (rect: [number, number, number, number]) => void
  onDelete: () => void
}) {
  const t = useT()
  const [x0, y0, x1, y1] = field.rect
  const drag = useRef<{ mode: 'move' | 'resize'; sx: number; sy: number; rect: [number, number, number, number] } | null>(null)
  const [live, setLive] = useState<[number, number, number, number] | null>(null)
  const r = live ?? field.rect

  const clamp = (rect: [number, number, number, number]): [number, number, number, number] => {
    let [a, b, c, d] = rect
    const w = c - a
    const h = d - b
    a = Math.max(0, Math.min(pw - w, a))
    b = Math.max(0, Math.min(ph - h, b))
    return [round(a), round(b), round(a + w), round(b + h)]
  }

  const start = (mode: 'move' | 'resize') => (e: RPointerEvent) => {
    if (readOnly) return
    e.stopPropagation()
    e.preventDefault()
    onSelect()
    ;(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)
    drag.current = { mode, sx: e.clientX, sy: e.clientY, rect: [x0, y0, x1, y1] }
  }
  const moveTo = (e: RPointerEvent) => {
    const d = drag.current
    if (!d) return
    const dx = (e.clientX - d.sx) / scale
    const dy = (e.clientY - d.sy) / scale
    const [a, b, c, dd] = d.rect
    if (d.mode === 'move') setLive(clamp([a + dx, b + dy, c + dx, dd + dy]))
    else setLive([a, b, round(Math.min(pw, Math.max(a + 8, c + dx))), round(Math.min(ph, Math.max(b + 8, dd + dy)))])
  }
  const end = () => {
    if (drag.current && live) onMove(live)
    drag.current = null
    setLive(null)
  }
  const onKey = (e: KeyboardEvent) => {
    if (readOnly) return
    const step = e.shiftKey ? 10 : 1
    const moves: Record<string, [number, number]> = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }
    if (moves[e.key]) {
      e.preventDefault()
      const [dx, dy] = moves[e.key]
      onMove(clamp([x0 + dx, y0 + dy, x1 + dx, y1 + dy]))
    } else if (e.key === 'Delete' || e.key === 'Backspace') {
      e.preventDefault()
      onDelete()
    }
  }

  return (
    <div
      role="button"
      tabIndex={0}
      aria-label={t('esign.fieldEditor.valueForOwnerPagePage', { value: FIELD_LABEL[field.type], owner, page: field.page, value2: field.required ? t('esign.fieldEditor.required') : '' })}
      aria-pressed={selected}
      onKeyDown={onKey}
      onFocus={onSelect}
      onPointerDown={start('move')}
      onPointerMove={moveTo}
      onPointerUp={end}
      onPointerCancel={end}
      className={clsx(
        'absolute flex touch-none items-center overflow-hidden rounded-[3px] border text-[10px] leading-none font-medium select-none focus-visible:outline-2 focus-visible:outline-offset-1',
        readOnly ? 'cursor-default' : 'cursor-move',
        selected && 'ring-2 ring-offset-1',
      )}
      style={{
        left: r[0] * scale,
        top: r[1] * scale,
        width: (r[2] - r[0]) * scale,
        height: (r[3] - r[1]) * scale,
        borderColor: color,
        backgroundColor: `color-mix(in oklab, ${color} 16%, transparent)`,
        color,
        ['--tw-ring-color' as string]: color,
        outlineColor: color,
      }}
    >
      <span className="truncate px-1">
        {field.type === 'checkbox' ? '' : FIELD_LABEL[field.type]}
        {field.required && field.type !== 'checkbox' ? ' *' : ''}
      </span>
      {selected && !readOnly && (
        <span
          aria-hidden="true"
          onPointerDown={start('resize')}
          onPointerMove={moveTo}
          onPointerUp={end}
          className="absolute right-0 bottom-0 size-2.5 cursor-nwse-resize"
          style={{ backgroundColor: color }}
        />
      )}
    </div>
  )
}

function Properties({
  field,
  fields,
  participants,
  onChange,
  onDelete,
  onDuplicate,
}: {
  field: FieldIn
  fields: FieldIn[]
  participants: EditorParticipant[]
  onChange: (patch: Partial<FieldIn>) => void
  onDelete: () => void
  onDuplicate: () => void
}) {
  const t = useT()
  const id = (s: string) => `esign-prop-${s}`
  const others = fields.filter((f) => f.key !== field.key && ['checkbox', 'radio', 'dropdown', 'text'].includes(f.type))
  const isText = TEXTY.includes(field.type) || field.type === 'text'
  return (
    <div className="space-y-3 rounded-xl border border-border bg-surface p-4">
      <div className="flex items-center justify-between">
        <h3 className="flex items-center gap-1.5 text-sm font-semibold">
          <Type size={14} aria-hidden="true" /> {FIELD_LABEL[field.type]}
        </h3>
        <div className="flex gap-1">
          <button type="button" onClick={onDuplicate} className="rounded-md p-1.5 text-muted hover:bg-surface-2 hover:text-fg" aria-label={t('esign.fieldEditor.duplicateField')}>
            <Copy size={14} />
          </button>
          <button type="button" onClick={onDelete} className="rounded-md p-1.5 text-red-600 hover:bg-red-50 dark:hover:bg-red-500/10" aria-label={t('esign.fieldEditor.deleteField')}>
            <Trash size={14} />
          </button>
        </div>
      </div>
      <div>
        <label htmlFor={id('who')} className={labelCls}>
          {t('esign.fieldEditor.assignedTo')}
        </label>
        <select id={id('who')} className={inputCls} value={field.participant} onChange={(e) => onChange({ participant: e.target.value })}>
          {participants.map((p) => (
            <option key={p.key} value={p.key}>
              {p.label}
            </option>
          ))}
        </select>
      </div>
      <div>
        <label htmlFor={id('label')} className={labelCls}>
          {t('esign.fieldEditor.labelTooltip')}
        </label>
        <input id={id('label')} className={inputCls} value={field.label} maxLength={200} onChange={(e) => onChange({ label: e.target.value })} />
      </div>
      <div>
        <label htmlFor={id('name')} className={labelCls}>
          {t('esign.fieldEditor.fieldNameForDataExport')}
        </label>
        <input id={id('name')} className={inputCls} value={field.name ?? ''} maxLength={80} placeholder={field.type} onChange={(e) => onChange({ name: e.target.value })} />
      </div>
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={field.required} disabled={field.read_only} onChange={(e) => onChange({ required: e.target.checked })} /> {t('common.required')}
      </label>
      {isText && (
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={field.read_only} onChange={(e) => onChange({ read_only: e.target.checked, required: e.target.checked ? false : field.required })} /> {t('esign.fieldEditor.readOnlyPrefilled')}
        </label>
      )}
      {isText && (
        <div>
          <label htmlFor={id('value')} className={labelCls}>
            {field.read_only ? t('common.value') : t('esign.fieldEditor.defaultValue')}
          </label>
          {field.type === 'dropdown' ? (
            <select id={id('value')} className={inputCls} value={field.value} onChange={(e) => onChange({ value: e.target.value })}>
              <option value="">{t('esign.fieldEditor.none')}</option>
              {field.options.map((o) => (
                <option key={o}>{o}</option>
              ))}
            </select>
          ) : (
            <input id={id('value')} className={inputCls} value={field.value} maxLength={5000} onChange={(e) => onChange({ value: e.target.value })} />
          )}
        </div>
      )}
      {(field.type === 'radio' || field.type === 'dropdown') && (
        <div>
          <label htmlFor={id('options')} className={labelCls}>
            {t('esign.fieldEditor.optionsOnePerLine')}
          </label>
          <textarea
            id={id('options')}
            rows={4}
            className="w-full rounded-lg border border-border-strong bg-surface px-3 py-2 text-sm"
            value={field.options.join('\n')}
            onChange={(e) => onChange({ options: e.target.value.split('\n').map((s) => s.trim()).filter(Boolean).slice(0, 50) })}
          />
        </div>
      )}
      {field.type === 'text' && (
        <>
          <div>
            <label htmlFor={id('format')} className={labelCls}>
              {t('common.format')}
            </label>
            <select id={id('format')} className={inputCls} value={field.validation.format ?? 'none'} onChange={(e) => onChange({ validation: { ...field.validation, format: e.target.value as 'none' } })}>
              <option value="none">{t('esign.fieldEditor.anyText')}</option>
              <option value="email">{t('esign.fieldEditor.emailAddress')}</option>
              <option value="number">{t('esign.fieldEditor.number')}</option>
              <option value="date">{t('common.date')}</option>
              <option value="phone">{t('esign.fieldEditor.phoneNumber')}</option>
              <option value="zip">{t('esign.fieldEditor.postalCode')}</option>
            </select>
          </div>
          <div className="grid grid-cols-2 gap-2">
            <div>
              <label htmlFor={id('maxlen')} className={labelCls}>
                {t('esign.fieldEditor.maxLength')}
              </label>
              <input
                id={id('maxlen')}
                type="number"
                min={1}
                max={5000}
                className={inputCls}
                value={field.validation.max_len ?? ''}
                onChange={(e) => onChange({ validation: { ...field.validation, max_len: e.target.value ? Number(e.target.value) : undefined } })}
              />
            </div>
            <div>
              <label htmlFor={id('size')} className={labelCls}>
                {t('common.fontSize')}
              </label>
              <input id={id('size')} type="number" min={0} max={72} className={inputCls} value={field.font_size || ''} placeholder={t('esign.fieldEditor.auto')} onChange={(e) => onChange({ font_size: Number(e.target.value) || 0 })} />
            </div>
          </div>
          <div>
            <label htmlFor={id('regex')} className={labelCls}>
              {t('esign.fieldEditor.patternRegularExpression')}
            </label>
            <input
              id={id('regex')}
              className={clsx(inputCls, 'font-mono')}
              value={field.validation.regex ?? ''}
              maxLength={200}
              placeholder="e.g. [A-Z]{2}[0-9]{6}"
              onChange={(e) => onChange({ validation: { ...field.validation, regex: e.target.value || undefined } })}
            />
          </div>
        </>
      )}
      {field.type === 'date_signed' && (
        <div>
          <label htmlFor={id('datefmt')} className={labelCls}>
            {t('esign.fieldEditor.dateFormat')}
          </label>
          <select id={id('datefmt')} className={inputCls} value={field.validation.date_format ?? 'YYYY-MM-DD'} onChange={(e) => onChange({ validation: { ...field.validation, date_format: e.target.value as 'YYYY-MM-DD' } })}>
            {['YYYY-MM-DD', 'MM/DD/YYYY', 'DD/MM/YYYY', 'D MMM YYYY'].map((f) => (
              <option key={f}>{f}</option>
            ))}
          </select>
        </div>
      )}
      <fieldset className="space-y-2 border-t border-border pt-3">
        <legend className="text-xs font-medium text-muted">{t('esign.fieldEditor.showOnlyWhen')}</legend>
        <select
          aria-label={t('esign.fieldEditor.conditionField')}
          className={inputCls}
          value={field.conditional?.field ?? ''}
          onChange={(e) => onChange({ conditional: e.target.value ? { field: e.target.value, equals: field.conditional?.equals ?? 'true' } : null })}
        >
          <option value="">{t('esign.fieldEditor.alwaysShown')}</option>
          {others.map((f) => (
            <option key={f.key} value={f.key}>
              {t('esign.fieldEditor.namePagePage', { name: f.name || f.label || FIELD_LABEL[f.type], page: f.page })}
            </option>
          ))}
        </select>
        {field.conditional && (
          <input aria-label={t('esign.fieldEditor.conditionValue')} className={inputCls} value={field.conditional.equals} placeholder={t('esign.fieldEditor.equalsTrueForATicked')} onChange={(e) => onChange({ conditional: { field: field.conditional!.field, equals: e.target.value } })} />
        )}
      </fieldset>
      <p className="text-xs text-muted tabular">
        {t('esign.fieldEditor.xRoundYRound2Round3', { round: Math.round(field.rect[0]), round2: Math.round(field.rect[1]), round3: Math.round(field.rect[2] - field.rect[0]), round4: Math.round(field.rect[3] - field.rect[1]) })}
      </p>
    </div>
  )
}
