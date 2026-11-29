/** Helpers to reason about EditOps geometrically (bounds, move, resize). */
import { roundRect, unionRects } from './coords'
import type { EditOp, PendingOp, RectT } from './types'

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
  const names: Record<EditOp['type'], string> = {
    highlight: 'Highlight',
    underline: 'Underline',
    strikeout: 'Strikeout',
    squiggly: 'Squiggly',
    ink: 'Drawing',
    rect: 'Rectangle',
    ellipse: 'Ellipse',
    line: 'Line',
    arrow: 'Arrow',
    note: 'Sticky note',
    freetext: 'Text box',
    text: 'Text',
    image: 'Image',
    delete_image: 'Delete image',
    replace_image: 'Replace image',
    edit_image: 'Edit image',
    link: 'Link',
    delete_link: 'Delete link',
    redact: 'Redaction',
    erase: 'Erase area',
    replace_text: 'Edited text',
    delete_annot: 'Delete annotation',
    update_annot: 'Edit annotation',
    rotate_page: 'Rotate page',
    delete_page: 'Delete page',
    insert_blank_page: 'Insert blank page',
    move_page: 'Move page',
    form_value: 'Form value',
    update_field: 'Edit form field',
    delete_field: 'Delete form field',
    add_field: 'New form field',
    signature: 'Signature',
    stamp: 'Stamp',
    reorder_pages: 'Page order',
    crop_page: 'Crop page',
    measure: 'Measurement',
    set_metadata: 'Document info',
  }
  return names[op.type]
}

export function opSummary(op: EditOp): string {
  switch (op.type) {
    case 'note':
      return op.contents || '(empty note)'
    case 'freetext':
    case 'text':
    case 'replace_text':
      return op.text
    case 'link':
      return op.uri ?? (op.target_page ? `Go to page ${op.target_page}` : '(no target)')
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
      return moved.length <= 3 ? moved.map(([p, pos]) => `page ${p} → ${pos}`).join(', ') : `${moved.length} pages moved`
    }
    default:
      return ''
  }
}

/** Primary color of an op, for list swatches. */
export function opColor(op: EditOp): string | null {
  if ('color' in op && typeof op.color === 'string') return op.color
  if ('stroke' in op) return op.stroke
  if (op.type === 'redact') return op.fill
  return null
}

/** Serialise for the API (strip client ids). */
export function serializeOps(ops: PendingOp[]): EditOp[] {
  // A stamp whose text was cleared would fail validation for the whole request; drop it instead.
  // New form fields are created by the forms endpoints before /api/edit/apply (see ViewerPage save).
  return ops
    .map((p) => p.op)
    .filter((op) => op.type !== 'add_field' && (op.type !== 'stamp' || op.text.trim() !== '') && (op.type !== 'edit_image' || !isIdentityImageEdit(op)))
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
  if (op.brightness !== 1) parts.push(`brightness(${op.brightness})`)
  if (op.contrast !== 1) parts.push(`contrast(${op.contrast})`)
  if (op.grayscale > 0) parts.push(`grayscale(${op.grayscale})`)
  return parts.join(' ') || 'none'
}

function imageEditSummary(op: EditImageOp): string {
  const parts: string[] = []
  if (op.crop) parts.push('cropped')
  if (op.rect) parts.push('resized')
  if (op.rotate) parts.push(`turned ${op.rotate}°`)
  if (op.flip_h) parts.push('flipped ↔')
  if (op.flip_v) parts.push('flipped ↕')
  if (op.brightness !== 1 || op.contrast !== 1) parts.push('tone')
  if (op.grayscale > 0) parts.push('grayscale')
  return parts.join(', ') || 'no changes'
}
