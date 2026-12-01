/** Helpers to reason about EditOps geometrically (bounds, move, resize). */
import { isStampFile } from './stampFiles'
import { roundRect, unionRects } from './coords'
import type { EditOp, LinkKind, LinkSpec, PendingOp, RectT } from './types'
import { translate } from '../lib/i18n'

export function newId(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) return crypto.randomUUID()
  return Math.random().toString(36).slice(2) + Date.now().toString(36)
}

/** Ops that are positioned by a single rect and can be moved/resized. */
export function isRectOp(op: EditOp): op is Extract<EditOp, { rect: RectT }> {
  return 'rect' in op && Array.isArray(op.rect) && op.type !== 'update_annot' && op.type !== 'crop_page' && op.type !== 'update_field'
}

/** Ops that render on a page (as opposed to page/metadata/form ops). */
export function isVisualOp(op: EditOp): boolean {
  switch (op.type) {
    case 'rotate_page':
    case 'delete_page':
    case 'insert_blank_page':
    case 'move_page':
    case 'form_value':
    case 'update_field':
    case 'delete_field':
    case 'add_field': // drawn by the form designer layer
    case 'set_metadata':
    case 'delete_annot':
    case 'update_annot':
    case 'delete_image':
    case 'replace_image':
    case 'edit_image': // previewed by the image layer, see ImageEditor
    case 'edit_path': // previewed by the Edit Object layer, see PathEditLayer
    case 'delete_link':
    case 'crop_page':
    case 'reorder_pages':
      return false
    default:
      return true
  }
}

export function opPage(op: EditOp): number | null {
  return 'page' in op ? op.page : null
}

export function opBounds(op: EditOp): RectT | null {
  switch (op.type) {
    case 'highlight':
    case 'underline':
    case 'strikeout':
    case 'squiggly':
    case 'redact':
      return op.rects.length ? unionRects(op.rects) : null
    case 'ink': {
      const pts = op.paths.flat()
      if (!pts.length) return null
      return unionRects(pts.map((p) => [p[0], p[1], p[0], p[1]] as RectT))
    }
    case 'line':
    case 'arrow':
      return unionRects([
        [op.from[0], op.from[1], op.from[0], op.from[1]],
        [op.to[0], op.to[1], op.to[0], op.to[1]],
      ])
    case 'note':
      return [op.point[0], op.point[1], op.point[0] + 20, op.point[1] + 20]
    case 'measure':
      return op.points.length ? unionRects(op.points.map((p) => [p[0], p[1], p[0], p[1]] as RectT)) : null
    case 'update_annot':
    case 'update_field':
      return op.rect ?? null
    case 'edit_image':
      return editedImageRect(op)
    case 'replace_text':
      return op.box ? unionRects([op.rect, op.box]) : op.rect
    default:
      if ('rect' in op) return op.rect
      return null
  }
}

export function translateOp(op: EditOp, dx: number, dy: number): EditOp {
  const r = (rect: RectT): RectT => roundRect([rect[0] + dx, rect[1] + dy, rect[2] + dx, rect[3] + dy])
  switch (op.type) {
    case 'highlight':
    case 'underline':
    case 'strikeout':
    case 'squiggly':
    case 'redact':
      return { ...op, rects: op.rects.map(r) }
    case 'ink':
      return { ...op, paths: op.paths.map((p) => p.map(([x, y]) => [x + dx, y + dy] as [number, number])) }
    case 'line':
    case 'arrow':
      return { ...op, from: [op.from[0] + dx, op.from[1] + dy], to: [op.to[0] + dx, op.to[1] + dy] }
    case 'note':
      return { ...op, point: [op.point[0] + dx, op.point[1] + dy] }
    case 'measure':
      return { ...op, points: op.points.map(([x, y]) => [x + dx, y + dy] as [number, number]) }
    default:
      if (isRectOp(op)) return { ...op, rect: r(op.rect) }
      return op
  }
}

export function resizeOp(op: EditOp, rect: RectT): EditOp {
  if (isRectOp(op)) return { ...op, rect: roundRect(rect) }
  if (op.type === 'redact' && op.rects.length === 1) return { ...op, rects: [roundRect(rect)] }
  return op
}

export function canMove(op: EditOp): boolean {
  return isVisualOp(op) && !['highlight', 'underline', 'strikeout', 'squiggly', 'replace_text', 'erase'].includes(op.type)
}

export function canResize(op: EditOp): boolean {
  return isRectOp(op) ? op.type !== 'replace_text' && op.type !== 'erase' : op.type === 'redact' && op.rects.length === 1
}

export function opLabel(op: EditOp): string {
  if (op.type === 'signature' && isStampFile(op.image_file_id)) return translate('v.stamp')
  const names: Record<EditOp['type'], string> = {
    highlight: translate('common.highlight'),
    underline: translate('common.underline'),
    strikeout: translate('viewer.ops.strikeout'),
    squiggly: translate('viewer.ops.squiggly'),
    ink: translate('viewer.ops.drawing'),
    rect: translate('viewer.ops.rectangle'),
    ellipse: translate('viewer.ops.ellipse'),
    line: translate('common.line'),
    arrow: translate('viewer.ops.arrow'),
    note: translate('common.stickyNote'),
    freetext: translate('common.textBox'),
    text: translate('common.text'),
    image: translate('common.image'),
    delete_image: translate('viewer.ops.deleteImage'),
    replace_image: translate('viewer.ops.replaceImage'),
    edit_image: translate('viewer.ops.editImage'),
    link: translate('common.link'),
    delete_link: translate('viewer.ops.deleteLink'),
    redact: translate('viewer.ops.redaction'),
    erase: translate('viewer.ops.eraseArea'),
    replace_text: translate('viewer.ops.editedText'),
    delete_annot: translate('viewer.ops.deleteAnnotation'),
    update_annot: translate('viewer.ops.editAnnotation'),
    rotate_page: translate('viewer.ops.rotatePage'),
    delete_page: translate('viewer.ops.deletePage'),
    insert_blank_page: translate('viewer.ops.insertBlankPage'),
    move_page: translate('viewer.ops.movePage'),
    form_value: translate('viewer.ops.formValue'),
    update_field: translate('viewer.ops.editFormField'),
    delete_field: translate('viewer.ops.deleteFormField'),
    add_field: translate('viewer.ops.newFormField'),
    signature: translate('common.signature'),
    stamp: translate('common.stamp'),
    reorder_pages: translate('viewer.ops.pageOrder'),
    crop_page: translate('viewer.ops.cropPage'),
    measure: translate('viewer.ops.measurement'),
    set_metadata: translate('viewer.ops.documentInfo'),
    edit_path: translate('viewer.ops.editObject'),
  }
  return names[op.type]
}

export function opSummary(op: EditOp): string {
  switch (op.type) {
    case 'note':
      return op.contents || translate('viewer.ops.emptyNote')
    case 'freetext':
    case 'text':
    case 'replace_text':
      return op.text
    case 'link':
      return linkSummary(op)
    case 'edit_path':
      return pathEditSummary(op)
    case 'form_value':
      return `${op.field_name} = ${String(op.value)}`
    case 'update_field':
      return op.name && op.name !== op.field_name ? `${op.field_name} → ${op.name}` : op.field_name
    case 'delete_field':
      return op.field_name
    case 'add_field':
      return `${op.kind}: ${op.name}`
    case 'rotate_page':
      return `${op.angle}°`
    case 'set_metadata':
      return op.title
    case 'stamp':
      return op.subtext ? `${op.text} · ${op.subtext}` : op.text
    case 'measure':
      return op.label ?? ''
    case 'edit_image':
      return imageEditSummary(op)
    case 'reorder_pages': {
      const moved = op.order.map((p, i) => [p, i + 1]).filter(([p, pos]) => p !== pos)
      return moved.length <= 3 ? moved.map(([p, pos]) => `page ${p} → ${pos}`).join(', ') : translate('viewer.ops.lengthPagesMoved', { length: moved.length })
    }
    default:
      return ''
  }
}

/** Primary color of an op, for list swatches. */
export function opColor(op: EditOp): string | null {
  if ('color' in op && typeof op.color === 'string') return op.color
  if ('stroke' in op) return op.stroke ?? null
  if (op.type === 'redact') return op.fill
  return null
}

/** Serialise for the API (strip client ids). */
export function serializeOps(ops: PendingOp[]): EditOp[] {
  // A stamp whose text was cleared would fail validation for the whole request; drop it instead.
  // New form fields are created by the forms endpoints before /api/edit/apply (see ViewerPage save).
  return ops
    .map((p) => p.op)
    .filter((op) => op.type !== 'add_field' && (op.type !== 'stamp' || op.text.trim() !== '') && (op.type !== 'edit_image' || !isIdentityImageEdit(op)) && (op.type !== 'edit_path' || !isIdentityPathEdit(op)) && (op.type !== 'link' || linkIsComplete(op)))
    // edit_path keeps `bbox` (client preview only; the server ignores unknown fields)
  // edit_image keeps `bbox`: the server uses it to pick the placement when an image is shown more than once
}

export type EditImageOp = Extract<EditOp, { type: 'edit_image' }>

/** Default (no-op) image edit for an image shown at `bbox`. */
export function newImageEdit(page: number, xref: number, bbox: RectT): EditImageOp {
  return { type: 'edit_image', page, xref, bbox, rotate: 0, flip_h: false, flip_v: false, brightness: 1, contrast: 1, grayscale: 0 }
}

/** Whether two rects are the same within `tol` points (an image placement's identity). */
export function sameRect(a: RectT, b: RectT, tol = 0.5): boolean {
  return a.every((v, i) => Math.abs(v - b[i]) <= tol)
}

export function isIdentityImageEdit(op: EditImageOp): boolean {
  return !op.crop && !op.rect && !op.rotate && !op.flip_h && !op.flip_v && op.brightness === 1 && op.contrast === 1 && op.grayscale === 0
}

/** Displayed rect of an edited image: the crop of its box, turned about its centre for quarter turns. */
export function editedImageRect(op: EditImageOp): RectT {
  if (op.rect) return op.rect
  const [x0, y0, x1, y1] = op.bbox
  const w = x1 - x0
  const h = y1 - y0
  let r: RectT = op.crop ? [x0 + op.crop[0] * w, y0 + op.crop[1] * h, x0 + op.crop[2] * w, y0 + op.crop[3] * h] : op.bbox
  if (op.rotate === 90 || op.rotate === 270) {
    const cx = (r[0] + r[2]) / 2
    const cy = (r[1] + r[3]) / 2
    const rw = r[2] - r[0]
    const rh = r[3] - r[1]
    r = [cx - rh / 2, cy - rw / 2, cx + rh / 2, cy + rw / 2]
  }
  return r
}

/** CSS filter matching the backend's brightness / contrast / grayscale adjustments. */
export function imageFilterCss(op: Pick<EditImageOp, 'brightness' | 'contrast' | 'grayscale'>): string {
  const parts: string[] = []
  if (op.brightness !== 1) parts.push(translate('viewer.ops.brightnessBrightness', { brightness: op.brightness }))
  if (op.contrast !== 1) parts.push(translate('viewer.ops.contrastContrast', { contrast: op.contrast }))
  if (op.grayscale > 0) parts.push(translate('viewer.ops.grayscaleGrayscale', { grayscale: op.grayscale }))
  return parts.join(' ') || 'none'
}

function imageEditSummary(op: EditImageOp): string {
  const parts: string[] = []
  if (op.crop) parts.push('cropped')
  if (op.rect) parts.push('resized')
  if (op.rotate) parts.push(translate('viewer.ops.turnedRotate', { rotate: op.rotate }))
  if (op.flip_h) parts.push(translate('viewer.ops.flipped'))
  if (op.flip_v) parts.push(translate('viewer.ops.flipped2'))
  if (op.brightness !== 1 || op.contrast !== 1) parts.push('tone')
  if (op.grayscale > 0) parts.push('grayscale')
  return parts.join(', ') || translate('viewer.ops.noChanges')
}

/** The kind of a link spec (explicit, or inferred from its fields like the server does). */
export function linkKindOf(l: LinkSpec): LinkKind {
  if (l.kind) return l.kind
  if (l.uri) return /^mailto:/i.test(l.uri) ? 'email' : 'uri'
  if (l.target_page) return 'page'
  if (l.name) return 'named'
  if (l.file) return 'file'
  if (l.email) return 'email'
  return 'uri'
}

/** Whether a link spec has what the server needs to create the link. */
export function linkIsComplete(l: LinkSpec): boolean {
  switch (linkKindOf(l)) {
    case 'uri':
      return !!l.uri?.trim()
    case 'page':
      return !!l.target_page
    case 'named':
      return !!l.name?.trim()
    case 'file':
      return !!l.file?.trim()
    case 'email':
      return /^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$/.test(l.email?.trim() ?? '') || /^mailto:/i.test(l.uri ?? '')
  }
}

/** One line describing where a link goes. */
export function linkSummary(l: LinkSpec): string {
  const kind = linkKindOf(l)
  switch (kind) {
    case 'uri':
      return l.uri ?? translate('viewer.ops.noUrl')
    case 'page':
      return l.target_page ? translate('viewer.ops.goToPageTargetPage', { target_page: l.target_page, value: l.zoom_mode === 'xyz' ? (l.zoom ? translate('viewer.ops.atRound', { round: Math.round(l.zoom * 100) }) : ' (position)') : '' }) : translate('viewer.ops.noPage')
    case 'named':
      return l.name ? translate('viewer.ops.destinationName', { name: l.name }) : translate('viewer.ops.noDestination')
    case 'file':
      return l.file ? `${l.file}${l.remote_name ? ` › ${l.remote_name}` : l.target_page ? translate('viewer.ops.pageTargetPage', { target_page: l.target_page }) : ''}` : translate('viewer.ops.noFile')
    case 'email':
      return l.email ? translate('viewer.ops.eMailEmail', { email: l.email }) : (l.uri ?? translate('viewer.ops.noAddress'))
  }
}

export type EditPathOp = Extract<EditOp, { type: 'edit_path' }>

function pathEditSummary(op: EditPathOp): string {
  if (op.delete) return 'deleted'
  const parts: string[] = []
  if (op.translate && (op.translate[0] || op.translate[1])) parts.push('moved')
  if (op.scale && (op.scale[0] !== 1 || op.scale[1] !== 1)) parts.push('resized')
  if (op.stroke) parts.push(op.stroke === 'none' ? 'no stroke' : 'stroke')
  if (op.fill) parts.push(op.fill === 'none' ? 'no fill' : 'fill')
  if (op.width != null) parts.push(`${op.width}pt`)
  return parts.join(', ') || translate('viewer.ops.noChanges')
}

/** An edit_path op that changes nothing. */
export function isIdentityPathEdit(op: EditPathOp): boolean {
  const moved = !!op.translate && (Math.abs(op.translate[0]) > 0.01 || Math.abs(op.translate[1]) > 0.01)
  const scaled = !!op.scale && (Math.abs(op.scale[0] - 1) > 1e-4 || Math.abs(op.scale[1] - 1) > 1e-4)
  return !op.delete && !moved && !scaled && !op.stroke && !op.fill && op.width == null
}

/** Displayed box of a path after a pending edit (null when deleted). */
export function editedPathRect(bbox: RectT, op?: Pick<EditPathOp, 'delete' | 'translate' | 'scale'>): RectT | null {
  if (!op) return bbox
  if (op.delete) return null
  const [x0, y0, x1, y1] = bbox
  const [sx, sy] = op.scale ?? [1, 1]
  const [dx, dy] = op.translate ?? [0, 0]
  return [x0 + dx, y0 + dy, x0 + dx + (x1 - x0) * sx, y0 + dy + (y1 - y0) * sy]
}
