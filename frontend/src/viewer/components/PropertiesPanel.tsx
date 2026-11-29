/** Right-hand panel: properties of the selected object (or tool defaults). */
import clsx from 'clsx'
import { AlignCenter, AlignLeft, AlignRight, Maximize2, Trash2 } from 'lucide-react'
import { downloadUrl } from '../../lib/api'
import { opLabel, opSummary } from '../ops'
import { INK_COLORS, MARKUP_COLORS, useViewer } from '../store'
import type { Align, DocFontRef, EditOp, LinkSpec, PdfLink, RectT } from '../types'
import LinkPropertiesEditor, { linkSpecFromPdfLink } from './LinkPropertiesEditor'
import { PathProps } from './PathEditLayer'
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
  let title = t('viewer.propertiesPanel.properties')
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
      title = t('viewer.propertiesPanel.typeAnnotation', { type: a.type })
      body = <AnnotProps xref={a.xref} page={a.page} contents={a.contents} color={a.color} opacity={a.opacity} author={a.author} />
    }
  } else if (selection?.kind === 'link') {
    const l = links.find((x) => x.xref === selection.xref)
    if (l) {
      title = t('common.link')
      body = <ExistingLinkProps key={l.xref} link={l} />
    }
  } else if (selection?.kind === 'image') {
    const im = (images[selection.page] ?? []).find((x) => x.xref === selection.xref)
    if (im) {
      title = t('common.image')
      body = <ImageProps xref={im.xref} page={selection.page} width={im.width} height={im.height} bbox={im.bbox} />
    }
  } else if (selection?.kind === 'path') {
    title = t('viewer.propertiesPanel.vectorObject')
    body = <PathProps page={selection.page} seqno={selection.seqno} />
  } else if (selection?.kind === 'field') {
    const f = fields.find((x) => x.name === selection.name)
    if (f) {
      title = t('viewer.propertiesPanel.formField')
      body = (
        <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
          <dt className="text-neutral-500">{t('common.name')}</dt>
          <dd className="truncate font-medium">{f.name}</dd>
          <dt className="text-neutral-500">{t('common.type')}</dt>
          <dd>{f.type}</dd>
          <dt className="text-neutral-500">{t('common.page')}</dt>
          <dd>{f.page}</dd>
          {f.required && (
            <>
              <dt className="text-neutral-500">{t('common.required')}</dt>
              <dd>{t('viewer.propertiesPanel.yes')}</dd>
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
  const tr = useT()
  const mode = useViewer((s) => s.mode)
  const dirty = useViewer((s) => s.ops.length)
  return (
    <div className="text-xs text-neutral-500">
      <p>{tr('viewer.propertiesPanel.selectAnObjectOnThe')}</p>
      <p className="mt-2">
        {tr('viewer.propertiesPanel.mode')} <span className="font-medium text-neutral-700 dark:text-neutral-300">{mode}</span>
      </p>
      {dirty > 0 && <p className="mt-2">{tr('viewer.propertiesPanel.dirtyPendingChangeValuePress', { dirty, value: dirty === 1 ? '' : 's' })}</p>}
      <p className="mt-4 text-[11px] leading-relaxed text-neutral-400">
        {tr('viewer.propertiesPanel.tipDoubleClickAText')}
      </p>
    </div>
  )
}

function OpProps({ id, op }: { id: string; op: EditOp }) {
  const tr = useT()
  const update = (patch: Partial<EditOp>) => useViewer.getState().updateOp(id, patch)
  const remove = () => useViewer.getState().removeOp(id)

  const color = 'color' in op && typeof op.color === 'string' ? op.color : 'stroke' in op ? op.stroke : null
  const colorKey = 'color' in op ? 'color' : 'stroke' in op ? 'stroke' : null
  const isMarkup = ['highlight', 'underline', 'strikeout', 'squiggly'].includes(op.type)

  return (
    <>
      {'page' in op && <div className="text-xs text-neutral-500">{tr('viewer.propertiesPanel.pagePage', { page: op.page })}</div>}
      {color && colorKey && (
        <Field label={colorKey === 'stroke' ? tr('viewer.propertiesPanel.strokeColor') : tr('common.color')}>
          <ColorSwatches colors={isMarkup ? MARKUP_COLORS : INK_COLORS} value={color} onChange={(c) => update({ [colorKey]: c } as Partial<EditOp>)} />
        </Field>
      )}
      {(op.type === 'rect' || op.type === 'ellipse') && (
        <Field label={tr('common.fill')}>
          <div className="flex items-center gap-2">
            <input type="checkbox" checked={op.fill != null} onChange={(e) => update({ fill: e.target.checked ? '#ffd400' : null } as Partial<EditOp>)} className="accent-brand-600" />
            {op.fill != null && <ColorSwatches colors={INK_COLORS} value={op.fill} onChange={(c) => update({ fill: c } as Partial<EditOp>)} />}
          </div>
        </Field>
      )}
      {'opacity' in op && typeof op.opacity === 'number' && (
        <Field label={tr('viewer.propertiesPanel.opacityRound', { round: Math.round(op.opacity * 100) })}>
          <input type="range" min={0.1} max={1} step={0.05} value={op.opacity} onChange={(e) => update({ opacity: Number(e.target.value) } as Partial<EditOp>)} className="accent-brand-600" />
        </Field>
      )}
      {'width' in op && typeof op.width === 'number' && (
        <Field label={tr('viewer.propertiesPanel.strokeWidthWidthPt', { width: op.width })}>
          <input type="range" min={0.5} max={12} step={0.5} value={op.width} onChange={(e) => update({ width: Number(e.target.value) } as Partial<EditOp>)} className="accent-brand-600" />
        </Field>
      )}
      {(op.type === 'text' || op.type === 'freetext' || op.type === 'replace_text') && (
        <>
          <Field label={tr('common.text')}>
            <textarea value={op.text} spellCheck onChange={(e) => update({ text: e.target.value } as Partial<EditOp>)} rows={op.text.includes('\n') ? 5 : 3} className={inputCls} />
          </Field>
          <div className="flex flex-col gap-1 text-xs text-neutral-600 dark:text-neutral-400">
            <span className="font-medium">{tr('common.font')}</span>
            <TextStyleControls
              value={{ font: op.font ?? 'helv', underline: op.underline, strike: op.strike, fontfile: op.fontfile, ...(op.type !== 'freetext' ? { font_xref: op.font_xref } : {}) }}
              page={op.page}
              onChange={(patch: TextStylePatch) => update(patch as Partial<EditOp>)}
              // text boxes take standard and downloaded fonts; fonts embedded in this PDF only for page text
              documentFonts={op.type !== 'freetext'}
              onDocFont={(ref: DocFontRef | null) => update((op.type === 'freetext' ? { fontfile: ref?.fontfile } : { font_xref: ref?.font_xref, fontfile: ref?.fontfile }) as Partial<EditOp>)}
            />
          </div>
          {(op.type === 'replace_text' || op.type === 'text') && (op.font_xref != null || op.fontfile) && (
            <div className="flex items-start gap-2 rounded-md bg-emerald-50 p-2 text-[11px] text-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-300">
              <span className="flex-1">
                {op.fontfile ? (op.fontfile.startsWith('gf-') ? tr('viewer.propertiesPanel.usesADownloadedFontEmbedded') : tr('viewer.propertiesPanel.usesABundledFont')) : tr('viewer.propertiesPanel.usesTheDocumentsOwnEmbedded')}{tr('viewer.propertiesPanel.aCharacterItLacksIs', { opFontLabel: opFontLabel(op.font) })}
              </span>
              <button type="button" className="shrink-0 underline" onClick={() => update({ font_xref: undefined, fontfile: undefined } as Partial<EditOp>)}>
                {tr('viewer.propertiesPanel.useStandard')}
              </button>
            </div>
          )}
          <Field label={tr('common.fontSize')} inline>
            <input type="number" min={4} max={144} step={0.5} value={op.font_size ?? 11} onChange={(e) => update({ font_size: Number(e.target.value) } as Partial<EditOp>)} className={clsx(inputCls, 'w-20')} />
          </Field>
          <Field label={tr('viewer.propertiesPanel.alignment')}>
            <div className="flex gap-1" role="group" aria-label={tr('viewer.propertiesPanel.alignment')}>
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
            <Field label={tr('viewer.propertiesPanel.lineSpacingLineHeight', { line_height: (op.line_height ?? 1.2).toFixed(2) })}>
              <input type="range" min={0.8} max={2.5} step={0.05} value={op.line_height ?? 1.2} onChange={(e) => update({ line_height: Number(e.target.value) } as Partial<EditOp>)} className="accent-brand-600" />
            </Field>
          )}
          <div className="text-[11px] text-neutral-500">
            {op.type === 'text' ? tr('viewer.propertiesPanel.bakedIntoThePageContent') : op.type === 'freetext' ? tr('viewer.propertiesPanel.storedAsAFreetextAnnotation') : tr('viewer.propertiesPanel.theOriginalTextIsRemoved')}
          </div>
        </>
      )}
      {op.type === 'note' && (
        <>
          <Field label={tr('viewer.propertiesPanel.contents')}>
            <textarea value={op.contents} onChange={(e) => update({ contents: e.target.value } as Partial<EditOp>)} rows={4} className={inputCls} />
          </Field>
          <Field label={tr('viewer.propertiesPanel.author')} inline>
            <input value={op.author} onChange={(e) => update({ author: e.target.value } as Partial<EditOp>)} className={clsx(inputCls, 'w-32')} />
          </Field>
        </>
      )}
      {op.type === 'link' && (
        <>
          <LinkPropertiesEditor value={op} onChange={(next) => useViewer.getState().updateOp(id, (cur) => linkOpWith(cur, next))} />
          {op.remove_xref != null && <div className="text-[11px] text-neutral-500">{tr('viewer.propertiesPanel.replacesExistingLinkRemoveXref', { remove_xref: op.remove_xref })}</div>}
        </>
      )}
      {op.type === 'stamp' && (
        <>
          <Field label={tr('common.stampText')}>
            <input value={op.text} maxLength={60} onChange={(e) => update({ text: e.target.value.toUpperCase() } as Partial<EditOp>)} className={clsx(inputCls, 'font-semibold uppercase')} />
          </Field>
          <Field label={tr('viewer.propertiesPanel.secondLine')}>
            <input value={op.subtext ?? ''} maxLength={120} onChange={(e) => update({ subtext: e.target.value || undefined } as Partial<EditOp>)} placeholder={tr('viewer.propertiesPanel.dateName')} className={inputCls} />
          </Field>
          <Field label={tr('viewer.propertiesPanel.tiltRotate', { rotate: op.rotate })}>
            <input type="range" min={-30} max={30} step={1} value={op.rotate} onChange={(e) => update({ rotate: Number(e.target.value) } as Partial<EditOp>)} className="accent-brand-600" />
          </Field>
          {!op.text.trim() && <div className="text-[11px] text-red-600">{tr('viewer.propertiesPanel.aStampNeedsTextEmpty')}</div>}
        </>
      )}
      {op.type === 'image' && (
        <>
          <Field label={tr('viewer.propertiesPanel.rotation')} inline>
            <select value={op.rotate} onChange={(e) => update({ rotate: Number(e.target.value) } as Partial<EditOp>)} className={clsx(inputCls, 'w-24')}>
              {[0, 90, 180, 270].map((r) => (
                <option key={r} value={r}>
                  {r}°
                </option>
              ))}
            </select>
          </Field>
          <Toggle checked={op.keep_proportion !== false} onChange={(b) => update({ keep_proportion: b } as Partial<EditOp>)} label={tr('viewer.propertiesPanel.keepAspectRatio')} />
          <button type="button" className={clsx(btnCls, 'w-full')} onClick={() => void fitToImage(id, op.image_file_id, op.rect, op.rotate)}>
            <Maximize2 size={14} /> {tr('viewer.propertiesPanel.fitBoxToImage')}
          </button>
          <div className="text-[11px] text-neutral-500">{op.keep_proportion !== false ? tr('viewer.propertiesPanel.cornerHandlesKeepTheProportions') : tr('viewer.propertiesPanel.thePictureStretchesToFill')}</div>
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
          <Field label={tr('viewer.propertiesPanel.fillColor')}>
            <ColorSwatches colors={['#000000', '#ffffff', '#dc2626', '#525252']} value={op.fill} onChange={(c) => update({ fill: c } as Partial<EditOp>)} />
          </Field>
          <Field label={tr('viewer.propertiesPanel.overlayTextOptional')}>
            <input value={op.text ?? ''} onChange={(e) => update({ text: e.target.value || undefined } as Partial<EditOp>)} className={inputCls} placeholder="REDACTED" />
          </Field>
        </>
      )}
      {'rect' in op && Array.isArray(op.rect) && (
        <div className="text-[11px] tabular-nums text-neutral-400">
          {tr('viewer.propertiesPanel.rect')} {op.rect.map((n) => Math.round(n)).join(', ')} {tr('viewer.propertiesPanel.pt')}
        </div>
      )}
      <button type="button" onClick={remove} className={clsx(btnDangerCls, 'w-full')}>
        <Trash2 size={14} /> {tr('common.remove')}
      </button>
    </>
  )
}

function AnnotProps({ xref, page, contents, color, opacity, author }: { xref: number; page: number; contents: string; color: string | null; opacity: number; author: string }) {
  const tr = useT()
  const ops = useViewer((s) => s.ops)
  const pending = ops.find((p) => p.op.type === 'update_annot' && p.op.xref === xref)?.op as Extract<EditOp, { type: 'update_annot' }> | undefined
  const deleted = ops.some((p) => p.op.type === 'delete_annot' && p.op.xref === xref)
  const cur = { contents: pending?.contents ?? contents, color: pending?.color ?? color ?? '#ffd400', opacity: pending?.opacity ?? opacity ?? 1 }
  const upd = (patch: { contents?: string; color?: string; opacity?: number }) => useViewer.getState().upsertAnnotUpdate(xref, page, patch)
  return (
    <>
      <div className="text-xs text-neutral-500">
        {tr('viewer.propertiesPanel.pagePageXrefXref', { page, xref })}
        {author && <> {tr('viewer.propertiesPanel.byAuthor', { author })}</>}
      </div>
      {deleted ? (
        <div className="rounded-md bg-red-50 p-2 text-xs text-red-700 dark:bg-red-950/40 dark:text-red-300">{tr('viewer.propertiesPanel.willBeDeletedOnSave')}</div>
      ) : (
        <>
          <Field label={tr('viewer.propertiesPanel.contents')}>
            <textarea value={cur.contents} onChange={(e) => upd({ contents: e.target.value })} rows={3} className={inputCls} />
          </Field>
          <Field label={tr('common.color')}>
            <ColorSwatches colors={MARKUP_COLORS} value={cur.color} onChange={(c) => upd({ color: c })} />
          </Field>
          <Field label={tr('viewer.propertiesPanel.opacityRound', { round: Math.round(cur.opacity * 100) })}>
            <input type="range" min={0.1} max={1} step={0.05} value={cur.opacity} onChange={(e) => upd({ opacity: Number(e.target.value) })} className="accent-brand-600" />
          </Field>
          <button type="button" className={clsx(btnDangerCls, 'w-full')} onClick={() => useViewer.getState().addOp({ type: 'delete_annot', page, xref }, false)}>
            <Trash2 size={14} /> {tr('viewer.propertiesPanel.deleteAnnotation')}
          </button>
        </>
      )}
    </>
  )
}

/** `cur` (a link op) with the target / appearance of `spec` (fields of the old kind are dropped). */
function linkOpWith(cur: EditOp, spec: LinkSpec): EditOp {
  if (cur.type !== 'link') return cur
  const out: Extract<EditOp, { type: 'link' }> = { ...spec, type: 'link', page: cur.page, rect: cur.rect }
  if (cur.remove_xref != null) out.remove_xref = cur.remove_xref
  return out
}

function ExistingLinkProps({ link }: { link: PdfLink }) {
  const tr = useT()
  const { xref, page, rect } = link
  const ops = useViewer((s) => s.ops)
  const replaced = ops.find((p) => p.op.type === 'link' && p.op.remove_xref === xref)
  const deleted = ops.some((p) => p.op.type === 'delete_link' && p.op.xref === xref)
  const info = useViewer((s) => s.info)
  if (deleted) return <div className="rounded-md bg-red-50 p-2 text-xs text-red-700 dark:bg-red-950/40 dark:text-red-300">{tr('viewer.propertiesPanel.willBeDeletedOnSave')}</div>
  const spec: LinkSpec = replaced?.op.type === 'link' ? replaced.op : linkSpecFromPdfLink(link)
  // the first change queues a replacement of this link; later changes edit that pending op
  const change = (next: LinkSpec) => {
    const s = useViewer.getState()
    const cur = s.ops.find((p) => p.op.type === 'link' && p.op.remove_xref === xref)
    if (cur) s.updateOp(cur.id, (op) => linkOpWith(op, next))
    else s.addOp({ ...next, type: 'link', page, rect, remove_xref: xref }, false)
  }
  return (
    <>
      <div className="text-xs text-neutral-500">
        {tr('common.page')} {info?.page_count ? tr('viewer.propertiesPanel.pageOfPageCount', { page, page_count: info.page_count }) : page}
        {replaced && <span className="ms-1 rounded bg-violet-100 px-1 text-[10px] text-violet-700 dark:bg-violet-950/50 dark:text-violet-300">{tr('viewer.propertiesPanel.edited')}</span>}
      </div>
      <LinkPropertiesEditor value={spec} onChange={change} />
      {replaced && (
        <button type="button" className={clsx(btnCls, 'w-full')} onClick={() => useViewer.getState().removeOp(replaced.id)}>
          {tr('viewer.propertiesPanel.discardChanges')}
        </button>
      )}
      <button
        type="button"
        className={clsx(btnCls, 'w-full')}
        onClick={() => {
          const s = useViewer.getState()
          const id = replaced?.id ?? s.addOp({ ...spec, type: 'link', page, rect, remove_xref: xref }, false)
          s.setMode('link')
          s.select({ kind: 'op', id })
        }}
      >
        {tr('viewer.propertiesPanel.moveOrResizeOnThe')}
      </button>
      <button type="button" className={clsx(btnDangerCls, 'w-full')} onClick={() => useViewer.getState().addOp({ type: 'delete_link', page, xref }, false)}>
        <Trash2 size={14} /> {tr('viewer.propertiesPanel.removeLink')}
      </button>
    </>
  )
}

function ImageProps({ xref, page, width, height, bbox }: { xref: number; page: number; width: number; height: number; bbox: RectT }) {
  const tr = useT()
  const ops = useViewer((s) => s.ops)
  const deleted = ops.some((p) => p.op.type === 'delete_image' && p.op.xref === xref)
  const replaced = ops.some((p) => p.op.type === 'replace_image' && p.op.xref === xref)
  return (
    <>
      <div className="text-xs text-neutral-500">
        {tr('viewer.propertiesPanel.pagePageWidthHeightPx', { page, width, height, xref })}
      </div>
      {deleted && <div className="rounded-md bg-red-50 p-2 text-xs text-red-700 dark:bg-red-950/40 dark:text-red-300">{tr('viewer.propertiesPanel.willBeDeletedOnSave')}</div>}
      {replaced && <div className="rounded-md bg-violet-50 p-2 text-xs text-violet-700 dark:bg-violet-950/40 dark:text-violet-300">{tr('viewer.propertiesPanel.willBeReplacedOnSave')}</div>}
      {!deleted && (
        <>
          <ImageEditControls im={{ xref, bbox }} page={page} />
          <p className="text-[11px] leading-relaxed text-neutral-400">{tr('viewer.propertiesPanel.doubleClickTheImageOn')}</p>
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
