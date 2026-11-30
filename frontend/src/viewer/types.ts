/**
 * Shared viewer types. Coordinates are PDF points, top-left origin, in the
 * displayed (rotated) page space — exactly what the backend expects.
 */

export type RectT = [number, number, number, number]
export type PointT = [number, number]

/** Base-14 fonts: Helvetica, Times and Courier, each regular / bold / italic / bold-italic. */
export type FontName = 'helv' | 'hebo' | 'heit' | 'hebi' | 'tiro' | 'tibo' | 'tiit' | 'tibi' | 'cour' | 'cobo' | 'coit' | 'cobi'
export type FontFamilyName = 'helv' | 'tiro' | 'cour'
/** Underline / strike-through drawn with the text (bold and italic are part of the FontName). */
interface TextDecoration {
  underline?: boolean
  strike?: boolean
}
/** Clockwise quarter turns for image edits. */
export type QuarterTurn = 0 | 90 | 180 | 270
export type Align = 'left' | 'center' | 'right'
export type MarkupType = 'highlight' | 'underline' | 'strikeout' | 'squiggly'
export type ShapeType = 'rect' | 'ellipse' | 'line' | 'arrow'
export type FieldType = 'text' | 'checkbox' | 'radio' | 'combobox' | 'listbox' | 'signature' | 'date'
/** Field kinds of the Prepare Form palette. */
export type DesignKind = 'text' | 'multiline' | 'checkbox' | 'radio' | 'combobox' | 'listbox' | 'date' | 'signature' | 'initials' | 'button' | 'image' | 'barcode'
export type FieldVisibility = 'visible' | 'hidden' | 'noprint' | 'noview'
export type FieldFontName = 'helv' | 'hebo' | 'tiro' | 'tibo' | 'cour' | 'cobo'
export type BorderStyle = 'solid' | 'dashed' | 'beveled' | 'inset' | 'underline'

/** Push-button action (same vocabulary as /api/forms-pro/add-fields). */
export interface FieldAction {
  type: 'submit' | 'reset' | 'javascript' | 'goto' | 'uri' | 'import-image' | 'none'
  url?: string
  format?: 'html' | 'fdf' | 'xfdf' | 'pdf'
  fields?: string[]
  script?: string
  page?: number
}

/** Barcode field settings (forms-pro BarcodeConfig). */
export interface BarcodeSpec {
  symbology: 'qr' | 'pdf417' | 'datamatrix'
  format: 'tab-delimited' | 'xml' | 'json'
  encode_fields: string[] | 'all'
  include_field_names: boolean
}

/** Properties the designer can change on a field (the `update_field` payload). */
export interface FieldPatch {
  rect?: RectT
  name?: string
  tooltip?: string
  required?: boolean
  readonly?: boolean
  visibility?: FieldVisibility
  border_color?: string
  fill_color?: string
  text_color?: string
  border_width?: number
  border_style?: BorderStyle
  font?: FieldFontName
  font_size?: number
  align?: Align
  multiline?: boolean
  max_len?: number
  /** Labels, or [export value, label] pairs. */
  options?: (string | [string, string])[]
  caption?: string
  action?: FieldAction
}

/** Everything a new designer field carries until it is saved. */
export interface NewFieldSpec extends Omit<FieldPatch, 'rect' | 'name'> {
  kind: DesignKind
  name: string
  /** Checkbox / radio on-state (export value). */
  export_value?: string
  date_format?: string
  default?: string
  barcode?: BarcodeSpec
}

interface PageOp {
  page: number // 1-based
}

/**
 * Added text (box or baked) turned `angle` degrees clockwise about the centre of its `rect` (the
 * unrotated box) and mirrored inside that box first (`flip_h` left-right, `flip_v` top-bottom).
 */
export interface TextTransform {
  angle?: number
  flip_h?: boolean
  flip_v?: boolean
}

export type EditOp =
  | (PageOp & { type: MarkupType; rects: RectT[]; color: string; opacity: number })
  | (PageOp & { type: 'ink'; paths: PointT[][]; color: string; width: number; opacity: number })
  | (PageOp & { type: 'rect' | 'ellipse'; rect: RectT; stroke: string; fill: string | null; width: number; opacity: number })
  | (PageOp & { type: 'line' | 'arrow'; from: PointT; to: PointT; stroke: string; width: number })
  | (PageOp & { type: 'note'; point: PointT; contents: string; author: string })
  | (PageOp & TextDecoration & TextTransform & { type: 'freetext'; rect: RectT; text: string; font_size: number; color: string; font: FontName; align: Align; /** a downloaded (`gf-<id>`) or bundled font, embedded in the box's appearance */ fontfile?: string })
  /** `font_xref` (a font embedded in this document) or `fontfile` (a bundled font id) picks a "Document font"; `font` is the base-14 fallback. */
  | (PageOp & TextDecoration & DocFontRef & TextTransform & { type: 'text'; rect: RectT; text: string; font_size: number; color: string; font: FontName; align: Align })
  /** `keep_proportion` (default true) letterboxes the picture in its rect; false stretches it. */
  | (PageOp & { type: 'image'; rect: RectT; image_file_id: string; rotate: number; keep_proportion?: boolean })
  | (PageOp & { type: 'delete_image'; xref: number })
  | (PageOp & { type: 'replace_image'; xref: number; image_file_id: string })
  /**
   * Edit an existing image in place. `crop` is relative (0-1) to the image as displayed; then it is
   * flipped, turned clockwise and colour-adjusted (CSS-filter factors). `bbox` (client only, not sent)
   * is the image's displayed rect, used to preview the edit.
   */
  | (PageOp & { type: 'edit_image'; xref: number; bbox: RectT; crop?: RectT; /** new displayed rect when resized */ rect?: RectT; rotate: QuarterTurn; flip_h: boolean; flip_v: boolean; brightness: number; contrast: number; grayscale: number })
  | (PageOp & LinkSpec & { type: 'link'; rect: RectT; remove_xref?: number })
  | (PageOp & { type: 'delete_link'; xref: number })
  | (PageOp & { type: 'redact'; rects: RectT[]; fill: string; text?: string })
  | (PageOp & { type: 'erase'; rect: RectT })
  /**
   * Retype existing text in `rect` (a line or a whole block; line breaks separate lines). `font_xref` reuses
   * the document's embedded font when it has every glyph; `line_height` is a factor of the font size.
   */
  | (PageOp & TextDecoration & DocFontRef & { type: 'replace_text'; rect: RectT; text: string; font_size?: number; color?: string; font?: FontName; align?: Align; line_height?: number; /** layout box when the new text needs more room than the erased rect */ box?: RectT })
  /**
   * Edit Object for an existing vector path (`seqno` from GET /api/edit/paths): delete it, move / scale it
   * (displayed points, scale about its top-left corner), recolour it ("#rrggbb" or "none") or change its width.
   * `bbox` (client only) is the path's original displayed box, used for the preview.
   */
  | (PageOp & { type: 'edit_path'; seqno: number; bbox?: RectT; delete?: boolean; translate?: PointT; scale?: PointT; stroke?: string; fill?: string; width?: number })
  | (PageOp & { type: 'delete_annot'; xref: number })
  | (PageOp & { type: 'update_annot'; xref: number; contents?: string; color?: string; opacity?: number; rect?: RectT })
  | (PageOp & { type: 'rotate_page'; angle: number })
  | (PageOp & { type: 'delete_page' })
  | (PageOp & { type: 'insert_blank_page'; after_page: number })
  | (PageOp & { type: 'move_page'; to: number })
  | (PageOp & { type: 'form_value'; field_name: string; value: string | boolean })
  /**
   * Form designer: change an existing field. The widget is the `widget`-th (0-based, document
   * order) of the field as named in the saved file; renames and deletions apply after every other op.
   */
  | (PageOp & FieldPatch & { type: 'update_field'; field_name: string; widget: number })
  /** Remove a field's widget (or the whole field when `widget` is omitted). */
  | (PageOp & { type: 'delete_field'; field_name: string; widget?: number })
  /**
   * A new form field from the form designer (client side until Save, which creates it through
   * /api/forms/add-fields or, for buttons / image buttons / barcodes, /api/forms-pro/add-fields).
   */
  | (PageOp & NewFieldSpec & { type: 'add_field'; rect: RectT })
  /** Rubber stamp baked into the page. `rotate` is the tilt in degrees, clockwise (-45..45). */
  | (PageOp & { type: 'stamp'; rect: RectT; text: string; subtext?: string; color: string; opacity: number; rotate: number })
  | (PageOp & { type: 'signature'; rect: RectT; image_file_id: string })
  | (PageOp & { type: 'crop_page'; rect: RectT })
  /** Measurement comment: Line (distance), PolyLine (perimeter) or Polygon (area) with a /Measure dictionary. */
  | (PageOp & { type: 'measure'; kind: MeasureKind; points: PointT[]; scale: MeasureScale; stroke: string; fill?: string | null; width: number; opacity: number; label?: string; author?: string })
  | ({ type: 'set_metadata'; title: string; author: string; subject: string; keywords: string } & MetadataExtras)
  /** New page order as original 1-based page numbers (at most one per edit session). */
  | { type: 'reorder_pages'; order: number[] }

export type EditOpType = EditOp['type']

/** A "Document font" for new / edited text: a font embedded in the PDF or a bundled font (by id). */
export interface DocFontRef {
  font_xref?: number
  fontfile?: string
}

export type LinkKind = 'uri' | 'page' | 'named' | 'file' | 'email'
export type LinkBorderStyle = 'solid' | 'dashed' | 'beveled' | 'inset' | 'underline'
export type LinkHighlight = 'none' | 'invert' | 'outline' | 'push'

/** Target and appearance of a link (the `link` op; also what GET /api/edit/links reports). */
export interface LinkSpec {
  kind?: LinkKind
  uri?: string
  target_page?: number
  zoom_mode?: 'fit' | 'xyz'
  dest_left?: number
  dest_top?: number
  zoom?: number
  name?: string
  file?: string
  remote_name?: string
  new_window?: boolean
  email?: string
  subject?: string
  body?: string
  border_width?: number
  border_style?: LinkBorderStyle
  color?: string
  highlight?: LinkHighlight
}

/** Custom document properties, dates and XMP sync of a `set_metadata` op. */
export interface MetadataExtras {
  custom?: Record<string, string>
  remove_custom?: string[]
  /** ISO 8601; '' clears the date. */
  creation_date?: string
  mod_date?: string
  sync_xmp?: boolean
}

/** A font of a page (GET /api/edit/text-spans `fonts`). */
export interface PageFont {
  xref: number
  name: string
  family: string
  bold?: boolean
  italic?: boolean
  embedded: boolean
  subset: boolean
  type?: string
}

/** A font every document can use (GET /api/edit/bundled-fonts). */
export interface BundledFont {
  id: string
  family: string
  bold: boolean
  italic: boolean
}

/** One node of the content panel (GET /api/edit/content-tree). */
export interface ContentNode {
  path: number[]
  kind: 'marked' | 'group' | 'text' | 'image' | 'path' | 'form' | 'shading'
  tag: string | null
  mcid: number | null
  preview: string
  bbox: RectT | null
  op_range: [number, number]
  artifact: boolean
  children: ContentNode[]
}

/** A painted vector path of a page (GET /api/edit/paths). */
export interface PagePath {
  seqno: number
  bbox: RectT
  stroke: string | null
  fill: string | null
  width: number
  paint: string
}

export interface PendingOp {
  id: string
  op: EditOp
}

export interface Annotation {
  page: number
  xref: number
  type: string
  rect: RectT
  contents: string
  author: string
  color: string | null
  opacity: number
}

export interface TextSpan {
  bbox: RectT
  text: string
  font: string
  size: number
  color: string
  bold: boolean
  italic: boolean
  flags?: number
  /** xref of the span's PDF font and whether its program is embedded and reusable (TrueType/CFF). */
  font_xref?: number | null
  embedded?: boolean
}
export interface TextLine {
  bbox: RectT
  spans: TextSpan[]
}
export interface TextBlock {
  bbox: RectT
  lines: TextLine[]
}
export interface PageTextSpans {
  width: number
  height: number
  /** /Rotate of the page (width/height above are the displayed size). */
  rotation?: number
  blocks: TextBlock[]
  /** Every font of the page ("Document fonts"). */
  fonts?: PageFont[]
}

export interface PageImage {
  xref: number
  bbox: RectT
  width: number
  height: number
}

export interface PdfLink extends Omit<LinkSpec, 'kind' | 'uri' | 'target_page' | 'color'> {
  page: number
  xref: number
  rect: RectT
  /** uri | email | goto | gotor | launch | named | none */
  kind: string
  uri?: string | null
  target_page?: number | null
  color?: string | null
}

export interface FormField {
  name: string
  type: string
  page: number
  rect: RectT
  value: string | boolean | null
  options: string[] | null
  required: boolean
  readonly: boolean
  multiline: boolean
  max_len: number | null
}

export interface NewFormField {
  type: FieldType
  name: string
  page: number
  rect: RectT
  options?: string[]
  required?: boolean
  multiline?: boolean
  default?: string
}

export interface SavedSignature {
  id: string
  file_id: string
  preview: string // data URL
  kind: 'draw' | 'type' | 'upload'
  label: string
  created: number
  /** width / height of the image (default 3). */
  aspect?: number
}

export interface SearchHit {
  page: number
  rect: RectT
  text: string
}

export type Mode =
  | 'select'
  | 'hand'
  | 'markup'
  | 'draw'
  | 'eraser'
  | 'shape'
  | 'text'
  | 'edit-text'
  | 'note'
  | 'image'
  | 'link'
  | 'redact'
  | 'sign'
  | 'stamp'
  | 'forms'
  | 'organize'
  | 'comment'
  | 'measure'
  /** Prepare Form: the form designer. */
  | 'prepare'
  /** Sign with a certificate (Digital ID). */
  | 'certify'
  /** Edit Object: select, move, resize and restyle existing vector paths. */
  | 'edit-object'
  /** Snapshot: drag a rectangle to copy that area as an image. */
  | 'snapshot'

export type SidebarTab = 'thumbnails' | 'outline' | 'bookmarks' | 'annotations' | 'search' | 'spelling' | 'forms' | 'layers' | 'attachments' | 'destinations' | 'measurements' | 'signatures' | 'content' | 'articles' | 'media' | 'javascript'
export type LayoutMode = 'continuous' | 'single' | 'spread'
export type ViewRotation = 0 | 90 | 180 | 270

export type Selection =
  | { kind: 'op'; id: string }
  | { kind: 'annot'; xref: number; page: number }
  | { kind: 'link'; xref: number; page: number }
  | { kind: 'image'; xref: number; page: number }
  | { kind: 'field'; name: string }
  /** An existing vector path (Edit Object mode). */
  | { kind: 'path'; page: number; seqno: number }
  | null

export interface Toast {
  id: number
  kind: 'info' | 'success' | 'error' | 'warning'
  text: string
  /** Optional call-to-action button ("Enter", "Undo", …). Dismisses the toast when clicked. */
  action?: { label: string; onClick: () => void }
}

/** A personal bookmark (stored in the browser, keyed by document fingerprint; not part of the PDF). */
export interface Bookmark {
  id: string
  page: number // 1-based
  title: string
  note: string
  created: number
}

/** A draggable alignment guide, in displayed-page points (the same line on every page). */
export interface Guide {
  id: string
  axis: 'x' | 'y'
  pos: number
}

export type Unit = 'pt' | 'mm' | 'cm' | 'in'

export type MeasureKind = 'distance' | 'perimeter' | 'area'
export type MeasureDocUnit = 'pt' | 'in' | 'mm' | 'cm'
export type MeasureRealUnit = 'pt' | 'in' | 'ft' | 'yd' | 'mi' | 'mm' | 'cm' | 'm' | 'km'

/** Measure calibration: `doc_value doc_unit` on the page is `real_value real_unit` in the world. */
export interface MeasureScale {
  doc_value: number
  doc_unit: MeasureDocUnit
  real_value: number
  real_unit: MeasureRealUnit
  precision: number
}

/** A finished measurement (browser side until it is added as a comment). */
export interface Measurement {
  id: string
  page: number
  kind: MeasureKind
  points: PointT[]
  value: number
  created: number
  /** Pending `measure` op created by "Add as comment". */
  opId?: string
  /** That op was written by a successful Save. */
  saved?: boolean
}

/** Comment tools (Acrobat's Comment toolbar) that go through POST /api/comments/add. */
export type CommentTool = 'callout' | 'cloud' | 'cloud-polygon' | 'insert' | 'replace' | 'file' | 'sound'

export type ReviewState = 'None' | 'Accepted' | 'Rejected' | 'Cancelled' | 'Completed'

/** One comment (or reply) from GET /api/comments/{file_id}. */
export interface CommentItem {
  xref: number
  name: string | null
  page: number
  type: string
  subtype: string
  author: string
  subject: string
  contents: string
  created: string | null
  modified: string | null
  rect: RectT | null
  color: string | null
  opacity: number
  state: { review: ReviewState; marked: boolean }
  unread: boolean
  in_reply_to: number | null
  group: number | null
  group_members?: number[]
  quoted_text?: string
  replies: CommentItem[]
  file?: { name?: string | null; size?: number | null; description?: string | null }
  /** Client only: an optimistic change that is still being saved. */
  pending?: boolean
}
