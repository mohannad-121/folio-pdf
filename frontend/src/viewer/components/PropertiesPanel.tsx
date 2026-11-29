/** Right-hand panel: properties of the selected object (or tool defaults). */
import clsx from 'clsx'
import { AlignCenter, AlignLeft, AlignRight, Maximize2, Trash2 } from 'lucide-react'
import { downloadUrl } from '../../lib/api'
import { opLabel, opSummary } from '../ops'
import { INK_COLORS, MARKUP_COLORS, useViewer } from '../store'
import type { Align, EditOp, RectT } from '../types'
import { ImageEditControls } from './ImageEditor'
import FieldPropertiesPanel from './FieldPropertiesPanel'
import { useT } from '../../lib/i18n'
import type { TextStylePatch } from '../fonts'
import TextStyleControls from './TextStyleControls'
import { ColorSwatches, Field, Toggle, btnCls, btnDangerCls, inputCls } from './ui'

export default function PropertiesPanel() {
  const selection = useViewer((s) => s.selection)
  const ops = useViewer((s) => s.ops)
  const annotations = useViewer((s) => s.annotations)
  const links = useViewer((s) => s.links)
  const images = useViewer((s) => s.images)
  const fields = useViewer((s) => s.fields)
  const mode = useViewer((s) => s.mode)
  const t = useT()

  let body: React.ReactNode
  let title = 'Properties'
  if (mode === 'prepare') {
    title = t('fd.properties')
    body = <FieldPropertiesPanel />
  } else if (selection?.kind === 'op') {
    const po = ops.find((p) => p.id === selection.id)
    if (po) {
      title = opLabel(po.op)
      body = <OpProps id={po.id} op={po.op} />
    }
  } else if (selection?.kind === 'annot') {
    const a = annotations.find((x) => x.xref === selection.xref)
    if (a) {
      title = `${a.type} annotation`
      body = <AnnotProps xref={a.xref} page={a.page} contents={a.contents} color={a.color} opacity={a.opacity} author={a.author} />
    }
  } else if (selection?.kind === 'link') {
    const l = links.find((x) => x.xref === selection.xref)
    if (l) {
      title = 'Link'
      body = <ExistingLinkProps xref={l.xref} page={l.page} rect={l.rect} uri={l.uri ?? ''} targetPage={l.target_page ?? null} />
    }
  } else if (selection?.kind === 'image') {
    const im = (images[selection.page] ?? []).find((x) => x.xref === selection.xref)
    if (im) {
      title = 'Image'
      body = <ImageProps xref={im.xref} page={selection.page} width={im.width} height={im.height} bbox={im.bbox} />
    }
  } else if (selection?.kind === 'field') {
    const f = fields.find((x) => x.name === selection.name)
    if (f) {
      title = 'Form field'
      body = (
        <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
          <dt className="text-neutral-500">Name</dt>
          <dd className="truncate font-medium">{f.name}</dd>
          <dt className="text-neutral-500">Type</dt>
          <dd>{f.type}</dd>
          <dt className="text-neutral-500">Page</dt>
          <dd>{f.page}</dd>
          {f.required && (
            <>
              <dt className="text-neutral-500">Required</dt>
              <dd>yes</dd>
            </>
          )}
        </dl>
      )
    }
  }
  if (!body) body = <EmptyProps />

  return (
    <aside className="flex h-full w-64 shrink-0 flex-col border-l border-neutral-200 bg-white dark:border-neutral-800 dark:bg-neutral-950">
      <div className="border-b border-neutral-200 px-3 py-2 text-xs font-semibold uppercase tracking-wide text-neutral-500 dark:border-neutral-800">{title}</div>
      <div className="min-h-0 flex-1 space-y-3 overflow-auto p-3">{body}</div>
    </aside>
  )
}

function EmptyProps() {
  const mode = useViewer((s) => s.mode)
  const dirty = useViewer((s) => s.ops.length)
  return (
    <div className="text-xs text-neutral-500">
      <p>Select an object on the page to edit its properties.</p>
      <p className="mt-2">
        Mode: <span className="font-medium text-neutral-700 dark:text-neutral-300">{mode}</span>
      </p>
      {dirty > 0 && <p className="mt-2">{dirty} pending change{dirty === 1 ? '' : 's'} — press Save to apply them.</p>}
      <p className="mt-4 text-[11px] leading-relaxed text-neutral-400">
        Tip: double-click a text box to edit it, press Delete to remove the selected object, Ctrl+Z to undo.
      </p>
    </div>
  )
}

function OpProps({ id, op }: { id: string; op: EditOp }) {
  const update = (patch: Partial<EditOp>) => useViewer.getState().updateOp(id, patch)
  const remove = () => useViewer.getState().removeOp(id)
  const info = useViewer((s) => s.info)

  const color = 'color' in op && typeof op.color === 'string' ? op.color : 'stroke' in op ? op.stroke : null
  const colorKey = 'color' in op ? 'color' : 'stroke' in op ? 'stroke' : null
  const isMarkup = ['highlight', 'underline', 'strikeout', 'squiggly'].includes(op.type)

  return (
    <>
      {'page' in op && <div className="text-xs text-neutral-500">Page {op.page}</div>}
      {color && colorKey && (
        <Field label={colorKey === 'stroke' ? 'Stroke color' : 'Color'}>
          <ColorSwatches colors={isMarkup ? MARKUP_COLORS : INK_COLORS} value={color} onChange={(c) => update({ [colorKey]: c } as Partial<EditOp>)} />
        </Field>
      )}
      {(op.type === 'rect' || op.type === 'ellipse') && (
        <Field label="Fill">
          <div className="flex items-center gap-2">
            <input type="checkbox" checked={op.fill != null} onChange={(e) => update({ fill: e.target.checked ? '#ffd400' : null } as Partial<EditOp>)} className="accent-brand-600" />
            {op.fill != null && <ColorSwatches colors={INK_COLORS} value={op.fill} onChange={(c) => update({ fill: c } as Partial<EditOp>)} />}
          </div>
        </Field>
      )}
      {'opacity' in op && typeof op.opacity === 'number' && (
        <Field label={`Opacity ${Math.round(op.opacity * 100)}%`}>
          <input type="range" min={0.1} max={1} step={0.05} value={op.opacity} onChange={(e) => update({ opacity: Number(e.target.value) } as Partial<EditOp>)} className="accent-brand-600" />
        </Field>
      )}
      {'width' in op && typeof op.width === 'number' && (
        <Field label={`Stroke width ${op.width}pt`}>
          <input type="range" min={0.5} max={12} step={0.5} value={op.width} onChange={(e) => update({ width: Number(e.target.value) } as Partial<EditOp>)} className="accent-brand-600" />
        </Field>
      )}
      {(op.type === 'text' || op.type === 'freetext' || op.type === 'replace_text') && (
        <>
          <Field label="Text">
            <textarea value={op.text} spellCheck onChange={(e) => update({ text: e.target.value } as Partial<EditOp>)} rows={op.text.includes('\n') ? 5 : 3} className={inputCls} />
          </Field>
          <div className="flex flex-col gap-1 text-xs text-neutral-600 dark:text-neutral-400">
            <span className="font-medium">Font</span>
            <TextStyleControls
              value={{ font: op.font ?? 'helv', underline: op.underline, strike: op.strike }}
              onChange={(patch: TextStylePatch) => {
                // a different face replaces the document's embedded font
                const next = { ...patch } as Partial<EditOp>
                if (op.type === 'replace_text' && patch.font && patch.font !== op.font) (next as { font_xref?: number }).font_xref = undefined
                update(next)
              }}
            />
          </div>
          {op.type === 'replace_text' && op.font_xref != null && (
            <div className="flex items-start gap-2 rounded-md bg-emerald-50 p-2 text-[11px] text-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-300">
              <span className="flex-1">Uses the document’s own embedded font (falls back to {opFontLabel(op.font)} if a character is missing).</span>
              <button type="button" className="shrink-0 underline" onClick={() => update({ font_xref: undefined } as Partial<EditOp>)}>
                Use standard
              </button>
            </div>
          )}
          <Field label="Font size" inline>
            <input type="number" min={4} max={144} step={0.5} value={op.font_size ?? 11} onChange={(e) => update({ font_size: Number(e.target.value) } as Partial<EditOp>)} className={clsx(inputCls, 'w-20')} />
          </Field>
          <Field label="Alignment">
            <div className="flex gap-1" role="group" aria-label="Alignment">
              {(
                [
                  ['left', <AlignLeft size={14} key="l" />, 'Align left'],
                  ['center', <AlignCenter size={14} key="c" />, 'Centre'],
                  ['right', <AlignRight size={14} key="r" />, 'Align right'],
                ] as [Align, React.ReactNode, string][]
              ).map(([a, icon, label]) => {
                const on = (op.align ?? 'left') === a
                return (
                  <button key={a} type="button" aria-label={label} aria-pressed={on} onClick={() => update({ align: a } as Partial<EditOp>)} className={clsx('grid h-7 w-8 place-items-center rounded border', on ? 'border-brand-500 bg-brand-50 text-brand-700 dark:bg-brand-900/40 dark:text-brand-200' : 'border-neutral-300 dark:border-neutral-600')}>
                    {icon}
                  </button>
                )
              })}
            </div>
          </Field>
          {op.type === 'replace_text' && op.text.includes('\n') && (
            <Field label={`Line spacing ${(op.line_height ?? 1.2).toFixed(2)}×`}>
              <input type="range" min={0.8} max={2.5} step={0.05} value={op.line_height ?? 1.2} onChange={(e) => update({ line_height: Number(e.target.value) } as Partial<EditOp>)} className="accent-brand-600" />
            </Field>
          )}
          <div className="text-[11px] text-neutral-500">
            {op.type === 'text' ? 'Baked into the page content (not editable afterwards).' : op.type === 'freetext' ? 'Stored as a FreeText annotation.' : 'The original text is removed and retyped in this box on save. Double-click it on the page to edit.'}
          </div>
        </>
      )}
      {op.type === 'note' && (
        <>
          <Field label="Contents">
            <textarea value={op.contents} onChange={(e) => update({ contents: e.target.value } as Partial<EditOp>)} rows={4} className={inputCls} />
          </Field>
          <Field label="Author" inline>
            <input value={op.author} onChange={(e) => update({ author: e.target.value } as Partial<EditOp>)} className={clsx(inputCls, 'w-32')} />
          </Field>
        </>
      )}
      {op.type === 'link' && (
        <>
          <Field label="URL">
            <input value={op.uri ?? ''} onChange={(e) => update({ uri: e.target.value || undefined, target_page: e.target.value ? undefined : op.target_page } as Partial<EditOp>)} placeholder="https://" className={inputCls} />
          </Field>
          <Field label="Target page" inline>
            <input type="number" min={1} max={info?.page_count ?? 1} value={op.target_page ?? ''} onChange={(e) => update({ target_page: e.target.value ? Number(e.target.value) : undefined, uri: e.target.value ? undefined : op.uri } as Partial<EditOp>)} className={clsx(inputCls, 'w-20')} />
          </Field>
          {op.remove_xref != null && <div className="text-[11px] text-neutral-500">Replaces existing link #{op.remove_xref}.</div>}
        </>
      )}
      {op.type === 'stamp' && (
        <>
          <Field label="Stamp text">
            <input value={op.text} maxLength={60} onChange={(e) => update({ text: e.target.value.toUpperCase() } as Partial<EditOp>)} className={clsx(inputCls, 'font-semibold uppercase')} />
          </Field>
          <Field label="Second line">
            <input value={op.subtext ?? ''} maxLength={120} onChange={(e) => update({ subtext: e.target.value || undefined } as Partial<EditOp>)} placeholder="Date, name…" className={inputCls} />
          </Field>
          <Field label={`Tilt ${op.rotate}°`}>
            <input type="range" min={-30} max={30} step={1} value={op.rotate} onChange={(e) => update({ rotate: Number(e.target.value) } as Partial<EditOp>)} className="accent-brand-600" />
          </Field>
          {!op.text.trim() && <div className="text-[11px] text-red-600">A stamp needs text; empty stamps are skipped on save.</div>}
        </>
      )}
      {op.type === 'image' && (
        <>
          <Field label="Rotation" inline>
            <select value={op.rotate} onChange={(e) => update({ rotate: Number(e.target.value) } as Partial<EditOp>)} className={clsx(inputCls, 'w-24')}>
              {[0, 90, 180, 270].map((r) => (
                <option key={r} value={r}>
                  {r}°
                </option>
              ))}
            </select>
          </Field>
          <Toggle checked={op.keep_proportion !== false} onChange={(b) => update({ keep_proportion: b } as Partial<EditOp>)} label="Keep aspect ratio" />
          <button type="button" className={clsx(btnCls, 'w-full')} onClick={() => void fitToImage(id, op.image_file_id, op.rect, op.rotate)}>
            <Maximize2 size={14} /> Fit box to image
          </button>
          <div className="text-[11px] text-neutral-500">{op.keep_proportion !== false ? 'Corner handles keep the proportions; hold Shift to stretch.' : 'The picture stretches to fill its box.'}</div>
        </>
      )}
      {op.type === 'edit_image' && (
        <>
          <div className="text-xs text-neutral-600 dark:text-neutral-300">{opSummary(op)}</div>
          <ImageEditControls im={{ xref: op.xref, bbox: op.bbox }} page={op.page} />
        </>
      )}
      {op.type === 'redact' && (
        <>
          <Field label="Fill color">
            <ColorSwatches colors={['#000000', '#ffffff', '#dc2626', '#525252']} value={op.fill} onChange={(c) => update({ fill: c } as Partial<EditOp>)} />
          </Field>
          <Field label="Overlay text (optional)">
            <input value={op.text ?? ''} onChange={(e) => update({ text: e.target.value || undefined } as Partial<EditOp>)} className={inputCls} placeholder="REDACTED" />
          </Field>
        </>
      )}
      {'rect' in op && Array.isArray(op.rect) && (
        <div className="text-[11px] tabular-nums text-neutral-400">
          Rect: {op.rect.map((n) => Math.round(n)).join(', ')} pt
        </div>
      )}
      <button type="button" onClick={remove} className={clsx(btnDangerCls, 'w-full')}>
        <Trash2 size={14} /> Remove
      </button>
    </>
  )
}

function AnnotProps({ xref, page, contents, color, opacity, author }: { xref: number; page: number; contents: string; color: string | null; opacity: number; author: string }) {
  const ops = useViewer((s) => s.ops)
  const pending = ops.find((p) => p.op.type === 'update_annot' && p.op.xref === xref)?.op as Extract<EditOp, { type: 'update_annot' }> | undefined
  const deleted = ops.some((p) => p.op.type === 'delete_annot' && p.op.xref === xref)
  const cur = { contents: pending?.contents ?? contents, color: pending?.color ?? color ?? '#ffd400', opacity: pending?.opacity ?? opacity ?? 1 }
  const upd = (patch: { contents?: string; color?: string; opacity?: number }) => useViewer.getState().upsertAnnotUpdate(xref, page, patch)
  return (
    <>
      <div className="text-xs text-neutral-500">
        Page {page} · xref {xref}
        {author && <> · by {author}</>}
      </div>
      {deleted ? (
        <div className="rounded-md bg-red-50 p-2 text-xs text-red-700 dark:bg-red-950/40 dark:text-red-300">Will be deleted on save.</div>
      ) : (
        <>
          <Field label="Contents">
            <textarea value={cur.contents} onChange={(e) => upd({ contents: e.target.value })} rows={3} className={inputCls} />
          </Field>
          <Field label="Color">
            <ColorSwatches colors={MARKUP_COLORS} value={cur.color} onChange={(c) => upd({ color: c })} />
          </Field>
          <Field label={`Opacity ${Math.round(cur.opacity * 100)}%`}>
            <input type="range" min={0.1} max={1} step={0.05} value={cur.opacity} onChange={(e) => upd({ opacity: Number(e.target.value) })} className="accent-brand-600" />
          </Field>
          <button type="button" className={clsx(btnDangerCls, 'w-full')} onClick={() => useViewer.getState().addOp({ type: 'delete_annot', page, xref }, false)}>
            <Trash2 size={14} /> Delete annotation
          </button>
        </>
      )}
    </>
  )
}

function ExistingLinkProps({ xref, page, rect, uri, targetPage }: { xref: number; page: number; rect: [number, number, number, number]; uri: string; targetPage: number | null }) {
  const ops = useViewer((s) => s.ops)
  const replaced = ops.find((p) => p.op.type === 'link' && p.op.remove_xref === xref)
  const deleted = ops.some((p) => p.op.type === 'delete_link' && p.op.xref === xref)
  const info = useViewer((s) => s.info)
  if (deleted) return <div className="rounded-md bg-red-50 p-2 text-xs text-red-700 dark:bg-red-950/40 dark:text-red-300">Will be deleted on save.</div>
  if (replaced) return <div className="text-xs text-neutral-500">Being replaced — edit the new link on the page.</div>
  return (
    <>
      <div className="text-xs text-neutral-500">Page {page}</div>
      <Field label="URL">
        <input value={uri} readOnly className={clsx(inputCls, 'bg-neutral-50 dark:bg-neutral-900')} />
      </Field>
      {targetPage != null && (
        <Field label="Target page" inline>
          <span>{targetPage}</span>
        </Field>
      )}
      <button
        type="button"
        className={clsx(btnCls, 'w-full')}
        onClick={() => {
          const s = useViewer.getState()
          const id = s.addOp({ type: 'link', page, rect, uri: uri || undefined, target_page: targetPage ?? undefined, remove_xref: xref })
          s.setEditingOpId(id)
          s.setMode('link')
        }}
      >
        Edit link…
      </button>
      <button type="button" className={clsx(btnDangerCls, 'w-full')} onClick={() => useViewer.getState().addOp({ type: 'delete_link', page, xref }, false)}>
        <Trash2 size={14} /> Remove link
      </button>
      <div className="text-[11px] text-neutral-400">
        Page {info?.page_count ? `${page} of ${info.page_count}` : page}
      </div>
    </>
  )
}

function ImageProps({ xref, page, width, height, bbox }: { xref: number; page: number; width: number; height: number; bbox: RectT }) {
  const ops = useViewer((s) => s.ops)
  const deleted = ops.some((p) => p.op.type === 'delete_image' && p.op.xref === xref)
  const replaced = ops.some((p) => p.op.type === 'replace_image' && p.op.xref === xref)
  return (
    <>
      <div className="text-xs text-neutral-500">
        Page {page} · {width}×{height}px · xref {xref}
      </div>
      {deleted && <div className="rounded-md bg-red-50 p-2 text-xs text-red-700 dark:bg-red-950/40 dark:text-red-300">Will be deleted on save.</div>}
      {replaced && <div className="rounded-md bg-violet-50 p-2 text-xs text-violet-700 dark:bg-violet-950/40 dark:text-violet-300">Will be replaced on save.</div>}
      {!deleted && (
        <>
          <ImageEditControls im={{ xref, bbox }} page={page} />
          <p className="text-[11px] leading-relaxed text-neutral-400">Double-click the image on the page to crop it; drag its handles (or press Alt+arrow keys) to resize it. Edits are previewed on the page and applied when you save.</p>
        </>
      )}
    </>
  )
}

function opFontLabel(font: string | undefined): string {
  if (font?.startsWith('ti')) return 'Times'
  if (font?.startsWith('co')) return 'Courier'
  return 'Helvetica'
}

/** Resize an inserted image's box to the picture's own proportions (same width, same centre). */
async function fitToImage(id: string, fileId: string, rect: RectT, rotate: number) {
  const aspect = await new Promise<number | null>((resolve) => {
    const img = new Image()
    img.onload = () => resolve(img.naturalWidth / Math.max(1, img.naturalHeight))
    img.onerror = () => resolve(null)
    img.src = downloadUrl(fileId, true)
  })
  if (!aspect) {
    useViewer.getState().notify('error', 'Could not read the image size')
    return
  }
  const a = rotate === 90 || rotate === 270 ? 1 / aspect : aspect
  const w = rect[2] - rect[0]
  const cy = (rect[1] + rect[3]) / 2
  const h = w / a
  const r = (n: number) => Math.round(n * 100) / 100
  useViewer.getState().updateOp(id, { rect: [rect[0], r(cy - h / 2), rect[2], r(cy + h / 2)] } as Partial<EditOp>)
}
