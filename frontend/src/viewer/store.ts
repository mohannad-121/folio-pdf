/**
 * Viewer state.
 *
 * Every open document has its own store (`createViewerStore`), kept in a registry keyed by file
 * id so tabs can switch without losing zoom, page, pending edits or undo history. `useViewer` is
 * a facade over the *active* document's store with the same API as a plain zustand hook
 * (`useViewer(selector)`, `useViewer.getState()`, `useViewer.setState()`), so components and
 * hooks keep working unchanged while the tab strip swaps the store underneath them.
 */
import { useMemo } from 'react'
import { create, createStore, useStore, type StoreApi } from 'zustand'
import type { PdfInfo } from '../lib/api'
import { remapBookmarks, saveBookmarks, saveGuides } from './bookmarks'
import { loadPref, savePref } from './prefs'
import type { PDFDocumentProxy } from './pdfjs'
import { isIdentityImageEdit, newId, newImageEdit, sameRect, type EditImageOp } from './ops'
import { fitReplaceBox } from './textedit'
import { DEFAULT_SCALE, isDefaultScale, loadScale, saveScale, type Segment } from './measure'
import type { CertTarget, FieldDetailsState, FieldProposal, SignatureCheckState, StampPick } from './designTypes'
import type {
  Align,
  Annotation,
  Bookmark,
  CommentItem,
  CommentTool,
  DesignKind,
  EditOp,
  FieldType,
  FontName,
  FormField,
  Guide,
  LayoutMode,
  MarkupType,
  MeasureKind,
  MeasureScale,
  Measurement,
  Mode,
  NewFormField,
  PageImage,
  PagePath,
  PageTextSpans,
  PdfLink,
  PendingOp,
  RectT,
  SavedSignature,
  SearchHit,
  Selection,
  ShapeType,
  SidebarTab,
  Toast,
  ViewRotation,
} from './types'
import { translate } from '../lib/i18n'

/** Re-fit the layout box of `replace_text` ops that are new or changed (text, size, font…). */
function refitReplacements(next: PendingOp[], prev: PendingOp[], spans: Record<number, PageTextSpans | undefined>): PendingOp[] {
  const known = new Set(prev.map((p) => p.op))
  let changed = false
  const out = next.map((p) => {
    if (p.op.type !== 'replace_text' || known.has(p.op)) return p
    const fitted = fitReplaceBox(p.op, spans[p.op.page])
    const same = JSON.stringify(fitted.box) === JSON.stringify(p.op.box)
    if (same) return p
    changed = true
    return { id: p.id, op: fitted }
  })
  return changed ? out : next
}

export interface StyleState {
  color: string
  fill: string | null
  strokeWidth: number
  opacity: number
  fontSize: number
  font: FontName
  align: Align
  underline: boolean
  strike: boolean
}

/** A "Document font" picked for new text: a font embedded in this document or a bundled one. */
export interface DocFontChoice {
  font_xref?: number
  fontfile?: string
  label: string
}

/** The content-panel node that is selected (Ctrl+C copies it, the page shows its box). */
export interface ContentSelection {
  fileId: string
  page: number
  path: number[]
  kind: string
  label: string
  bbox: RectT | null
}

export type SnapshotDpi = 72 | 150 | 300

/** What a click selects in "Edit text" mode: one line, or a whole paragraph / block. */
export type TextEditUnit = 'line' | 'block'

/** One misspelled word reported by POST /api/textops/spellcheck (rects in unrotated page space). */
export interface Misspelling {
  word: string
  count: number
  suggestions: string[]
  occurrences: { page: number; rect: RectT }[]
}

export interface SpellingState {
  status: 'idle' | 'running' | 'done' | 'unavailable' | 'error'
  language: string
  items: Misspelling[]
  wordsChecked: number
  message: string | null
}

export interface ScrollRequest {
  page: number
  rect?: RectT
  /** 'start': put the rect's top-left corner at the top-left of the view (Acrobat zoom=Z,left,top). */
  anchor?: 'center' | 'start'
  nonce: number
}

export type SignPlacement = 'signature' | 'initials' | 'date'

/**
 * Display order of the pages (original 1-based numbers), from the pending `reorder_pages` edit.
 * Everything else keeps addressing pages by original number; only layout and navigation use this.
 */
export function pageOrderOf(ops: PendingOp[], count: number): number[] {
  const op = ops.find((p) => p.op.type === 'reorder_pages')?.op
  if (op?.type === 'reorder_pages' && op.order.length === count) return op.order
  return Array.from({ length: count }, (_, i) => i + 1)
}

/** Hook form of pageOrderOf (stable between renders while ops are unchanged). */
export function usePageOrder(): number[] {
  const ops = useViewer((s) => s.ops)
  const count = useViewer((s) => s.info?.page_count ?? 0)
  return useMemo(() => pageOrderOf(ops, count), [ops, count])
}

/** Settings for the next stamp placed in stamp mode (remembered per browser). */
export interface StampSettings {
  text: string
  color: string
  /** Add today's date on the second line. */
  date: boolean
  /** Optional name on the second line ("by …"). */
  name: string
  /** Tilt in degrees, clockwise. */
  rotate: number
  opacity: number
  /** Width in points of a stamp from the stamp library. */
  libWidth: number
}

const STAMP_KEY = 'folio.viewer.stamp'
const DEFAULT_STAMP: StampSettings = { text: 'APPROVED', color: '#16a34a', date: true, name: '', rotate: -6, opacity: 0.9, libWidth: 150 }

function loadStamp(): StampSettings {
  try {
    const raw = localStorage.getItem(STAMP_KEY)
    return raw ? { ...DEFAULT_STAMP, ...(JSON.parse(raw) as Partial<StampSettings>) } : DEFAULT_STAMP
  } catch {
    return DEFAULT_STAMP
  }
}

/** Second line of a stamp for the given settings, e.g. "27 NOV 2026 · Mohannad". */
export function stampSubtext(st: Pick<StampSettings, 'date' | 'name'>, now = new Date()): string | undefined {
  const parts: string[] = []
  if (st.date) parts.push(now.toLocaleDateString(undefined, { day: '2-digit', month: 'short', year: 'numeric' }).toUpperCase())
  if (st.name.trim()) parts.push(st.name.trim())
  return parts.length ? parts.join(' · ') : undefined
}
export type DialogKind = 'signature' | 'info' | 'readaloud' | 'redact-search' | 'password' | 'open-url' | 'bookmark' | 'print' | 'shortcuts' | 'customize-toolbar' | 'whats-new' | 'embed' | 'calibrate' | 'cert-sign' | 'form-data' | 'share' | 'cloud-open' | 'cloud-save' | null

/** Comments panel data (GET /api/comments/{file_id}); `fileId` is the version the list belongs to. */
export interface CommentsState {
  status: 'idle' | 'loading' | 'ready' | 'error'
  fileId: string | null
  items: CommentItem[]
  error: string | null
  /** Version a request is in flight for (status 'loading'). */
  requested?: string | null
}

/** Live readout of the measurement in progress (toolbar row). */
export interface MeasureLive {
  kind: MeasureKind
  value: number
  /** Length of the segment being drawn, real units. */
  segment: number
  angle: number
  points: number
}

/** A short pulse over rects on a page (comment focus, deep-link highlight). */
export interface FlashRequest {
  page: number
  rects: RectT[]
  nonce: number
}

const MEASURE_SNAP_KEY = 'folio.viewer.measureSnap'
const SNAPSHOT_DPI_KEY = 'folio.viewer.snapshotDpi'

function loadDpi(): SnapshotDpi {
  const v = loadPref<number>(SNAPSHOT_DPI_KEY, 150)
  return v === 72 || v === 300 ? v : 150
}
const STAMP_PICK_KEY = 'folio.viewer.stampPick'

/** Form designer, fill-in and signing state (per document unless noted). */
export interface DesignState {
  fieldDetails: FieldDetailsState
  /** Selected designer fields (see formDesign.ts `fieldKey`). */
  fieldSel: string[]
  /** Palette item to place with the next click / drag (Prepare Form). */
  prepareTool: DesignKind | null
  /** Prepare Form shows the fields or the tab order. */
  prepareView: 'design' | 'taborder'
  /** Tab order being clicked in, per page: field keys in their new order. */
  tabDraft: Record<number, string[]>
  /** Auto-detected fields waiting to be accepted or rejected. */
  proposals: FieldProposal[]
  /** Ask the fill layer to focus a field once its page is rendered. */
  focusField: { key: string; nonce: number } | null
  /** Outline required fields that are still empty (browser preference). */
  highlightRequired: boolean
  /** A signature field was clicked while filling: the next chosen signature goes there. */
  signTarget: { page: number; rect: [number, number, number, number] } | null
  certTarget: CertTarget | null
  /** Stamp library choice (browser preference). */
  stampPick: StampPick | null
  signatureCheck: SignatureCheckState
}

function loadStampPick(): StampPick | null {
  const v = loadPref<StampPick | null>(STAMP_PICK_KEY, null)
  return v && typeof v.id === 'string' ? v : null
}

interface DocState {
  fileId: string | null
  info: PdfInfo | null
  doc: PDFDocumentProxy | null
  password: string | undefined
  loading: boolean
  loadError: string | null
  /** /PageLabels from the PDF (pdf.js `getPageLabels`), or null when pages are just numbered. */
  pageLabels: string[] | null
  /** /PageMode from the catalog ("FullScreen", "UseOutlines", …). */
  pageMode: string | null
  /** Browser-side identity of the document (see bookmarks.ts). */
  fingerprint: string | null
}

/** Content editing state (per document): document font for the text tool, content panel, Edit Object. */
interface ContentEditState {
  /** "Document font" for the Add text tool (null: the base-14 font of `style.font`). */
  textDocFont: DocFontChoice | null
  /** Box of the content-panel node under the pointer. */
  contentHover: { page: number; rect: RectT } | null
  contentSel: ContentSelection | null
  /** Vector paths per page (GET /api/edit/paths) for the version `fileId`. */
  paths: Record<number, { fileId: string; items: PagePath[] } | undefined>
}

export interface OpenDocumentParams {
  fileId: string
  info: PdfInfo
  doc: PDFDocumentProxy
  password?: string
  pageLabels?: string[] | null
  pageMode?: string | null
  fingerprint?: string | null
  bookmarks?: Bookmark[]
  /** Guides stored for this document; omitted = keep the current ones (carried over after a save). */
  guides?: Guide[]
}

/** The saved version of the open document, swapped in place by Save (see docSwap.adoptSavedDocument). */
export interface AdoptSavedParams {
  info: PdfInfo
  doc: PDFDocumentProxy
  pageLabels: string[] | null
  fingerprint: string | null
  /** Ids of the pending edits the saved file now contains (edits made while saving stay pending). */
  savedOpIds: Set<string>
  savedFields: NewFormField[]
  /** Where each page went (deleted / moved / inserted pages). */
  mapPage?: (page: number) => number | null
  /** Pages were added, removed, moved, rotated or cropped: scroll back to the current page. */
  rescroll: boolean
}

export interface ViewerState extends DocState, DesignState, ContentEditState {
  // view
  zoom: number
  fitMode: 'width' | 'page' | null
  viewRotation: ViewRotation
  layout: LayoutMode
  currentPage: number
  scrollRequest: ScrollRequest | null
  sidebarOpen: boolean
  sidebarTab: SidebarTab
  propsOpen: boolean
  dialog: DialogKind

  // tools
  mode: Mode
  markupType: MarkupType
  shapeType: ShapeType
  style: StyleState
  textBaked: boolean
  signPlacement: SignPlacement
  activeSignature: SavedSignature | null
  stamp: StampSettings
  fieldTool: FieldType | null
  pendingImage: { fileId: string; aspect: number } | null
  flattenOnSave: boolean
  /** Snapshot tool resolution (dots per inch). */
  snapshotDpi: SnapshotDpi

  // edits
  ops: PendingOp[]
  past: PendingOp[][]
  future: PendingOp[][]
  newFields: NewFormField[]
  selection: Selection
  editingOpId: string | null

  // document data caches
  annotations: Annotation[]
  links: PdfLink[]
  fields: FormField[]
  textSpans: Record<number, PageTextSpans | undefined>
  images: Record<number, PageImage[] | undefined>

  // personal bookmarks + alignment guides (browser side, not saved into the PDF)
  bookmarks: Bookmark[]
  guides: Guide[]
  /** The /PageMode FullScreen prompt was already offered for this document (or its saved versions). */
  fullScreenAsked: boolean

  // comments, layers, measure
  commentTool: CommentTool
  comments: CommentsState
  flash: FlashRequest | null
  /** Client-side optional-content overrides: pdf.js group id ("12R") -> visible. */
  layerVisibility: Record<string, boolean>
  measureKind: MeasureKind
  measureScale: MeasureScale
  measureSnap: boolean
  measurements: Measurement[]
  measureLive: MeasureLive | null
  /** Simplified vector segments per page (GET /api/edit/drawings) for measurement snapping. */
  drawings: Record<number, Segment[] | undefined>
  /** A server-side change (comment, layer, attachment...) is being applied: its label. */
  serverBusy: string | null
  /** Where the document was opened from (deep link `library=`). */
  origin: { library?: string } | null

  // search
  search: { query: string; matchCase: boolean; wholeWord: boolean; regex: boolean; hits: SearchHit[]; index: number; running: boolean }
  /** The Find panel shows its Replace row (Ctrl+H). */
  replaceOpen: boolean
  textEditUnit: TextEditUnit
  spelling: SpellingState
  redactMatches: { page: number; rect: RectT }[]

  toasts: Toast[]

  // actions
  setLoading: (loading: boolean, error?: string | null) => void
  openDocument: (p: OpenDocumentParams) => void
  closeDocument: () => void
  /** Swap in the saved document without a reload: view, scroll, panels and tools stay. */
  adoptSaved: (p: AdoptSavedParams) => void
  setZoom: (zoom: number, fitMode?: 'width' | 'page' | null) => void
  setFitMode: (m: 'width' | 'page' | null) => void
  setViewRotation: (r: ViewRotation) => void
  setLayout: (l: LayoutMode) => void
  setCurrentPage: (p: number) => void
  scrollToPage: (page: number, rect?: RectT, anchor?: 'center' | 'start') => void
  setSidebar: (open: boolean, tab?: SidebarTab) => void
  setPropsOpen: (open: boolean) => void
  setDialog: (d: DialogKind) => void

  setMode: (m: Mode) => void
  setMarkupType: (t: MarkupType) => void
  setShapeType: (t: ShapeType) => void
  setStyle: (patch: Partial<StyleState>) => void
  setTextBaked: (b: boolean) => void
  setSignPlacement: (p: SignPlacement) => void
  setActiveSignature: (s: SavedSignature | null) => void
  setStamp: (patch: Partial<StampSettings>) => void
  setFieldTool: (t: FieldType | null) => void
  setPendingImage: (img: { fileId: string; aspect: number } | null) => void
  setFlattenOnSave: (b: boolean) => void

  addOp: (op: EditOp, select?: boolean) => string
  updateOp: (id: string, patch: Partial<EditOp> | ((op: EditOp) => EditOp)) => void
  removeOp: (id: string) => void
  commitOps: (next: PendingOp[]) => void
  /**
   * Create / update / drop the pending `edit_image` op of an existing image. With `coalesce` the
   * change joins the previous undo step (slider drags), otherwise it is its own step.
   */
  upsertImageEdit: (page: number, xref: number, bbox: RectT, patch: Partial<EditImageOp>, coalesce?: boolean) => void
  undo: () => void
  redo: () => void
  clearEdits: () => void
  /** Move the page at display position `from` to position `to` (0-based), as an undoable edit. */
  movePage: (from: number, to: number) => void
  /** Go to the page `delta` positions away in display order. */
  stepPage: (delta: number) => void
  setFormValue: (name: string, value: string | boolean, page: number) => void
  upsertAnnotUpdate: (xref: number, page: number, patch: { contents?: string; color?: string; opacity?: number }) => void
  addField: (f: NewFormField) => void
  removeField: (index: number) => void
  select: (s: Selection) => void
  setEditingOpId: (id: string | null) => void

  setAnnotations: (a: Annotation[]) => void
  setLinks: (l: PdfLink[]) => void
  setFields: (f: FormField[]) => void
  setTextSpans: (page: number, data: PageTextSpans) => void
  setImages: (page: number, data: PageImage[]) => void

  /** Replace the bookmark list (persisted under the document fingerprint). */
  setBookmarks: (b: Bookmark[]) => void
  addBookmark: (page: number, title?: string, note?: string) => Bookmark
  updateBookmark: (id: string, patch: Partial<Pick<Bookmark, 'title' | 'note' | 'page'>>) => void
  removeBookmark: (id: string) => void
  moveBookmark: (from: number, to: number) => void

  addGuide: (axis: Guide['axis'], pos: number) => string
  updateGuide: (id: string, pos: number) => void
  removeGuide: (id: string) => void
  clearGuides: () => void
  setFullScreenAsked: (b: boolean) => void

  setSearch: (patch: Partial<ViewerState['search']>) => void
  setReplaceOpen: (open: boolean) => void
  setTextEditUnit: (u: TextEditUnit) => void
  setSpelling: (patch: Partial<SpellingState>) => void
  setRedactMatches: (m: { page: number; rect: RectT }[]) => void

  setCommentTool: (t: CommentTool) => void
  setComments: (patch: Partial<CommentsState>) => void
  /** Pulse-highlight rects on a page. */
  flashRects: (page: number, rects: RectT[]) => void
  /** Scroll to a rect and pulse it. */
  focusRect: (page: number, rect: RectT) => void
  setLayerVisibility: (id: string, visible: boolean | null) => void
  resetLayerVisibility: () => void
  setMeasureKind: (k: MeasureKind) => void
  /** Calibration, remembered per document. */
  setMeasureScale: (s: MeasureScale) => void
  setMeasureSnap: (b: boolean) => void
  addMeasurement: (m: Measurement) => void
  updateMeasurement: (id: string, patch: Partial<Measurement>) => void
  removeMeasurement: (id: string) => void
  clearMeasurements: () => void
  setMeasureLive: (m: MeasureLive | null) => void
  setDrawings: (page: number, segs: Segment[]) => void
  setServerBusy: (label: string | null) => void
  setOrigin: (o: { library?: string } | null) => void
  /** Patch the form designer / signing state. */
  setDesign: (patch: Partial<DesignState>) => void
  setStampPick: (p: StampPick | null) => void

  setTextDocFont: (f: DocFontChoice | null) => void
  setContentHover: (h: { page: number; rect: RectT } | null) => void
  setContentSel: (s: ContentSelection | null) => void
  setPaths: (page: number, fileId: string, items: PagePath[]) => void
  setSnapshotDpi: (dpi: SnapshotDpi) => void

  notify: (kind: Toast['kind'], text: string, action?: Toast['action']) => void
  dismissToast: (id: number) => void
}

const DEFAULT_STYLE: StyleState = {
  color: '#ffd400',
  fill: null,
  strokeWidth: 2,
  opacity: 1,
  fontSize: 12,
  font: 'helv',
  align: 'left',
  underline: false,
  strike: false,
}

/** Text tool settings remembered per browser (font, size, alignment, decorations). */
const TEXT_STYLE_KEY = 'folio.viewer.textStyle'
type TextStylePrefs = Pick<StyleState, 'font' | 'fontSize' | 'align' | 'underline' | 'strike'>
const TEXT_STYLE_KEYS = ['font', 'fontSize', 'align', 'underline', 'strike'] as const
const TEXT_UNIT_KEY = 'folio.viewer.textEditUnit'
const SPELL_LANG_KEY = 'folio.viewer.spellLanguage'

function initialStyle(): StyleState {
  const saved = loadPref<Partial<TextStylePrefs>>(TEXT_STYLE_KEY, {})
  const out: StyleState = { ...DEFAULT_STYLE }
  if (typeof saved.font === 'string') out.font = saved.font
  if (typeof saved.fontSize === 'number' && saved.fontSize >= 4 && saved.fontSize <= 144) out.fontSize = saved.fontSize
  if (saved.align === 'left' || saved.align === 'center' || saved.align === 'right') out.align = saved.align
  out.underline = saved.underline === true
  out.strike = saved.strike === true
  return out
}

const defaultSpelling = (): SpellingState => ({ status: 'idle', language: loadPref<string>(SPELL_LANG_KEY, 'en'), items: [], wordsChecked: 0, message: null })

let toastSeq = 1

const docDefaults = (): DocState &
  Pick<
    ViewerState,
    'ops' | 'past' | 'future' | 'newFields' | 'selection' | 'editingOpId' | 'annotations' | 'links' | 'fields' | 'textSpans' | 'images' | 'search' | 'redactMatches' | 'pendingImage' | 'currentPage' | 'bookmarks' | 'spelling' | 'comments' | 'flash' | 'layerVisibility' | 'measureLive' | 'drawings' | 'serverBusy' | 'origin' | 'fieldDetails' | 'fieldSel' | 'tabDraft' | 'proposals' | 'focusField' | 'signTarget' | 'certTarget' | 'signatureCheck' | keyof ContentEditState
  > => ({
  fileId: null,
  info: null,
  doc: null,
  password: undefined,
  loading: false,
  loadError: null,
  pageLabels: null,
  pageMode: null,
  fingerprint: null,
  ops: [],
  past: [],
  future: [],
  newFields: [],
  selection: null,
  editingOpId: null,
  annotations: [],
  links: [],
  fields: [],
  textSpans: {},
  images: {},
  search: { query: '', matchCase: false, wholeWord: false, regex: false, hits: [], index: -1, running: false },
  spelling: defaultSpelling(),
  redactMatches: [],
  pendingImage: null,
  currentPage: 1,
  bookmarks: [],
  comments: { status: 'idle', fileId: null, items: [], error: null },
  flash: null,
  layerVisibility: {},
  measureLive: null,
  drawings: {},
  serverBusy: null,
  origin: null,
  fieldDetails: { status: 'idle', fileId: null, fields: [], tabs: {}, calcOrder: [], error: null },
  fieldSel: [],
  tabDraft: {},
  proposals: [],
  focusField: null,
  signTarget: null,
  certTarget: null,
  signatureCheck: { status: 'idle', fileId: null, data: null, error: null },
  textDocFont: null,
  contentHover: null,
  contentSel: null,
  paths: {},
})

/** UI preferences a new tab inherits from the active one so switching documents feels continuous. */
// The tool (`mode`) is deliberately not inherited: a new document opens with the selection tool
// rather than, say, redact or sign. A saved document (re-keyed tab) keeps it, see rekeyDocStore.
const UI_SEED_KEYS = ['zoom', 'fitMode', 'viewRotation', 'layout', 'sidebarOpen', 'sidebarTab', 'propsOpen', 'markupType', 'shapeType', 'style', 'textBaked', 'signPlacement', 'activeSignature', 'flattenOnSave', 'textEditUnit', 'replaceOpen', 'commentTool', 'measureKind', 'highlightRequired', 'prepareView', 'snapshotDpi'] as const
type SeedExtra = 'currentPage' | 'guides' | 'bookmarks' | 'mode' | 'fullScreenAsked' | 'measureScale' | 'measurements'
export type UiSeed = Partial<Pick<ViewerState, (typeof UI_SEED_KEYS)[number] | SeedExtra>>

export function uiSeedOf(s: ViewerState, extra: SeedExtra[] = []): UiSeed {
  const out: Record<string, unknown> = {}
  for (const k of UI_SEED_KEYS) out[k] = s[k]
  for (const k of extra) out[k] = s[k]
  if (out.mode === 'organize') out.mode = 'select'
  return out as UiSeed
}

export type DocStore = StoreApi<ViewerState>

export function createViewerStore(seed: UiSeed = {}): DocStore {
  return createStore<ViewerState>()((set, get) => {
    /** Guides are remembered per document (fingerprint) in localStorage, like bookmarks. */
    const setGuides = (guides: Guide[]) => {
      set({ guides })
      const fp = get().fingerprint
      if (fp) saveGuides(fp, guides)
    }
    return {
      ...docDefaults(),
      zoom: 1,
      fitMode: 'width',
      viewRotation: 0,
      layout: 'continuous',
      scrollRequest: null,
      // The left side belongs to the tools panel; document panels open on the right from the rail.
      sidebarOpen: false,
      sidebarTab: 'thumbnails',
      // Opens by itself when something is selected (see `select`), or from the right rail.
      propsOpen: false,
      dialog: null,

      mode: 'select',
      markupType: 'highlight',
      shapeType: 'rect',
      style: initialStyle(),
      replaceOpen: false,
      textEditUnit: loadPref<TextEditUnit>(TEXT_UNIT_KEY, 'line') === 'block' ? 'block' : 'line',
      textBaked: false,
      signPlacement: 'signature',
      activeSignature: null,
      stamp: loadStamp(),
      fieldTool: null,
      flattenOnSave: false,
      snapshotDpi: loadDpi(),
      guides: [],
      fullScreenAsked: false,
      toasts: [],
      commentTool: 'callout',
      measureKind: 'distance',
      measureScale: DEFAULT_SCALE,
      measureSnap: loadPref<boolean>(MEASURE_SNAP_KEY, true) !== false,
      measurements: [],
      prepareTool: null,
      prepareView: 'design',
      highlightRequired: loadPref<boolean>('folio.viewer.highlightRequired', true) !== false,
      stampPick: loadStampPick(),
      ...seed,

      setLoading: (loading, error = null) => set({ loading, loadError: error }),
      openDocument: ({ fileId, info, doc, password, pageLabels = null, pageMode = null, fingerprint = null, bookmarks = [], guides }) => {
        const prev = get().doc
        if (prev && prev !== doc) void prev.loadingTask.destroy().catch(() => undefined)
        const currentPage = Math.min(Math.max(1, info.page_count), Math.max(1, get().currentPage))
        // Calibration: the one stored for this file, else the one carried over from before saving.
        let measureScale = get().measureScale
        const stored = fingerprint ? loadScale(fingerprint) : null
        if (stored) measureScale = stored
        else if (fingerprint && !isDefaultScale(measureScale)) saveScale(fingerprint, measureScale)
        set({ ...docDefaults(), fileId, info, doc, password, loading: false, pageLabels, pageMode, fingerprint, bookmarks, currentPage, measureScale, ...(guides ? { guides } : {}) })
      },
      closeDocument: () => {
        const prev = get().doc
        if (prev) void prev.loadingTask.destroy().catch(() => undefined)
        set({ ...docDefaults() })
      },
      adoptSaved: ({ info, doc, pageLabels, fingerprint, savedOpIds, savedFields, mapPage, rescroll }) => {
        const cur = get()
        const old = cur.doc
        const d = docDefaults()
        const mapped = mapPage ? (mapPage(cur.currentPage) ?? 1) : cur.currentPage
        const currentPage = Math.min(Math.max(1, info.page_count), Math.max(1, mapped))
        set({
          info,
          doc,
          pageLabels,
          fingerprint: fingerprint ?? cur.fingerprint,
          ops: cur.ops.filter((p) => !savedOpIds.has(p.id)),
          newFields: cur.newFields.filter((f) => !savedFields.includes(f)),
          // The undo history was made against the previous version.
          past: [],
          future: [],
          selection: null,
          editingOpId: null,
          // Everything read from the previous version is read again from the saved one.
          annotations: d.annotations,
          links: d.links,
          fields: d.fields,
          textSpans: d.textSpans,
          images: d.images,
          drawings: d.drawings,
          paths: d.paths,
          search: { ...cur.search, hits: [], index: -1, running: false },
          redactMatches: d.redactMatches,
          spelling: d.spelling,
          comments: d.comments,
          fieldDetails: d.fieldDetails,
          fieldSel: d.fieldSel,
          tabDraft: d.tabDraft,
          proposals: d.proposals,
          focusField: d.focusField,
          signatureCheck: d.signatureCheck,
          contentHover: d.contentHover,
          contentSel: d.contentSel,
          measureLive: d.measureLive,
          flash: d.flash,
          currentPage,
          bookmarks: mapPage ? remapBookmarks(cur.bookmarks, mapPage) : cur.bookmarks,
        })
        if (rescroll) get().scrollToPage(currentPage)
        // Pages re-render with the saved document first; release the previous one afterwards.
        if (old && old !== doc) setTimeout(() => void old.loadingTask.destroy().catch(() => undefined), 1500)
      },

      setZoom: (zoom, fitMode = null) => set({ zoom: Math.min(8, Math.max(0.1, zoom)), fitMode }),
      setFitMode: (fitMode) => set({ fitMode }),
      setViewRotation: (viewRotation) => set({ viewRotation }),
      setLayout: (layout) => set({ layout }),
      setCurrentPage: (currentPage) => {
        if (get().currentPage !== currentPage) set({ currentPage })
      },
      scrollToPage: (page, rect, anchor) => set({ scrollRequest: { page, rect, anchor, nonce: Date.now() + Math.random() }, currentPage: page }),
      setSidebar: (sidebarOpen, tab) => set((s) => ({ sidebarOpen, sidebarTab: tab ?? s.sidebarTab })),
      setPropsOpen: (propsOpen) => set({ propsOpen }),
      setDialog: (dialog) => set({ dialog }),

      setMode: (mode) => {
        const patch: Partial<ViewerState> = { mode, selection: null, editingOpId: null }
        if (mode !== 'forms') patch.fieldTool = null
        if (mode !== 'measure') patch.measureLive = null
        if (mode !== 'prepare') Object.assign(patch, { prepareTool: null, fieldSel: [], tabDraft: {}, prepareView: 'design' })
        if (mode !== 'certify') patch.certTarget = null
        if (mode === 'markup') patch.style = { ...get().style, color: markupDefaultColor(get().markupType, get().style.color) }
        set(patch)
      },
      setMarkupType: (markupType) => set((s) => ({ markupType, style: { ...s.style, color: markupDefaultColor(markupType, s.style.color) } })),
      setShapeType: (shapeType) => set({ shapeType }),
      setStyle: (patch) => {
        set((s) => ({ style: { ...s.style, ...patch } }))
        if (TEXT_STYLE_KEYS.some((k) => k in patch)) {
          const st = get().style
          savePref(TEXT_STYLE_KEY, { font: st.font, fontSize: st.fontSize, align: st.align, underline: st.underline, strike: st.strike } satisfies TextStylePrefs)
        }
      },
      setTextBaked: (textBaked) => set({ textBaked }),
      setSignPlacement: (signPlacement) => set({ signPlacement }),
      setActiveSignature: (activeSignature) => set({ activeSignature }),
      setStamp: (patch) => {
        const stamp = { ...get().stamp, ...patch }
        set({ stamp })
        try {
          localStorage.setItem(STAMP_KEY, JSON.stringify(stamp))
        } catch {
          // storage unavailable (private window etc.): settings just aren't remembered
        }
      },
      setFieldTool: (fieldTool) => set({ fieldTool }),
      setPendingImage: (pendingImage) => set({ pendingImage }),
      setFlattenOnSave: (flattenOnSave) => set({ flattenOnSave }),

      commitOps: (next) => set((s) => ({ ops: refitReplacements(next, s.ops, s.textSpans), past: [...s.past.slice(-99), s.ops], future: [] })),
      upsertImageEdit: (page, xref, bbox, patch, coalesce = false) => {
        const s = get()
        const existing = s.ops.find((p) => p.op.type === 'edit_image' && p.op.xref === xref && p.op.page === page && sameRect(p.op.bbox, bbox))
        const base = existing?.op.type === 'edit_image' ? existing.op : newImageEdit(page, xref, bbox)
        const op: EditImageOp = { ...base, ...patch, type: 'edit_image', page, xref, bbox: base.bbox }
        let next: PendingOp[]
        if (isIdentityImageEdit(op)) next = s.ops.filter((p) => p !== existing)
        else if (existing) next = s.ops.map((p) => (p === existing ? { id: p.id, op } : p))
        else next = [...s.ops, { id: newId(), op }]
        if (coalesce) set({ ops: next, future: [] })
        else s.commitOps(next)
      },
      addOp: (op, select = true) => {
        const id = newId()
        get().commitOps([...get().ops, { id, op }])
        if (select) set({ selection: { kind: 'op', id } })
        return id
      },
      updateOp: (id, patch) => {
        const ops = get().ops
        const i = ops.findIndex((p) => p.id === id)
        if (i < 0) return
        const cur = ops[i].op
        const nextOp = typeof patch === 'function' ? patch(cur) : ({ ...cur, ...patch } as EditOp)
        const next = ops.slice()
        next[i] = { id, op: nextOp }
        get().commitOps(next)
      },
      removeOp: (id) => {
        const s = get()
        s.commitOps(s.ops.filter((p) => p.id !== id))
        if (s.selection?.kind === 'op' && s.selection.id === id) set({ selection: null })
        if (s.editingOpId === id) set({ editingOpId: null })
      },
      undo: () =>
        set((s) => {
          if (!s.past.length) return {}
          const prev = s.past[s.past.length - 1]
          return { ops: prev, past: s.past.slice(0, -1), future: [s.ops, ...s.future], selection: null, editingOpId: null }
        }),
      redo: () =>
        set((s) => {
          if (!s.future.length) return {}
          const [next, ...rest] = s.future
          return { ops: next, past: [...s.past, s.ops], future: rest, selection: null, editingOpId: null }
        }),
      clearEdits: () => set({ ops: [], past: [], future: [], newFields: [], selection: null, editingOpId: null }),
      movePage: (from, to) => {
        const s = get()
        const n = s.info?.page_count ?? 0
        if (from === to || from < 0 || to < 0 || from >= n || to >= n) return
        const order = pageOrderOf(s.ops, n).slice()
        const [page] = order.splice(from, 1)
        order.splice(to, 0, page)
        const existing = s.ops.find((p) => p.op.type === 'reorder_pages')
        const identity = order.every((p, i) => p === i + 1)
        let next: PendingOp[]
        if (identity) next = s.ops.filter((p) => p !== existing)
        else if (existing) next = s.ops.map((p) => (p === existing ? { id: p.id, op: { type: 'reorder_pages', order } } : p))
        else next = [...s.ops, { id: newId(), op: { type: 'reorder_pages', order } }]
        s.commitOps(next)
      },
      stepPage: (delta) => {
        const s = get()
        const order = pageOrderOf(s.ops, s.info?.page_count ?? 0)
        if (!order.length) return
        const pos = Math.max(0, order.indexOf(s.currentPage))
        s.scrollToPage(order[Math.min(order.length - 1, Math.max(0, pos + delta))])
      },
      setFormValue: (name, value, page) => {
        const s = get()
        const existing = s.ops.find((p) => p.op.type === 'form_value' && p.op.field_name === name)
        const op: EditOp = { type: 'form_value', page, field_name: name, value }
        if (existing) s.commitOps(s.ops.map((p) => (p.id === existing.id ? { id: p.id, op } : p)))
        else s.commitOps([...s.ops, { id: newId(), op }])
      },
      upsertAnnotUpdate: (xref, page, patch) => {
        const s = get()
        const existing = s.ops.find((p) => p.op.type === 'update_annot' && p.op.xref === xref)
        if (existing && existing.op.type === 'update_annot') {
          const op: EditOp = { ...existing.op, ...patch }
          s.commitOps(s.ops.map((p) => (p.id === existing.id ? { id: p.id, op } : p)))
        } else {
          s.commitOps([...s.ops, { id: newId(), op: { type: 'update_annot', page, xref, ...patch } }])
        }
      },
      addField: (f) => set((s) => ({ newFields: [...s.newFields, f] })),
      removeField: (index) => set((s) => ({ newFields: s.newFields.filter((_, i) => i !== index) })),
      // Selecting opens the Properties panel, except for signatures and stamps: they have nothing to
      // set there (move / resize on the page, delete with the button beside the box or the Delete key).
      select: (selection) => {
        const plainImage = selection?.kind === 'op' && get().ops.find((p) => p.id === selection.id)?.op.type === 'signature'
        set({ selection, propsOpen: plainImage ? false : selection ? true : get().propsOpen })
      },
      setEditingOpId: (editingOpId) => set({ editingOpId }),

      setAnnotations: (annotations) => set({ annotations }),
      setLinks: (links) => set({ links }),
      setFields: (fields) => set({ fields }),
      setTextSpans: (page, data) => set((s) => ({ textSpans: { ...s.textSpans, [page]: data } })),
      setImages: (page, data) => set((s) => ({ images: { ...s.images, [page]: data } })),

      setBookmarks: (bookmarks) => {
        set({ bookmarks })
        const fp = get().fingerprint
        if (fp) saveBookmarks(fp, bookmarks)
      },
      addBookmark: (page, title, note = '') => {
        const s = get()
        const label = s.pageLabels?.[page - 1]
        const b: Bookmark = { id: newId(), page, title: (title ?? '').trim() || translate('viewer.store.pageValue', { value: label && label !== String(page) ? `${label} (${page})` : page }), note, created: Date.now() }
        s.setBookmarks([...s.bookmarks, b])
        return b
      },
      updateBookmark: (id, patch) => {
        const s = get()
        s.setBookmarks(s.bookmarks.map((b) => (b.id === id ? { ...b, ...patch } : b)))
      },
      removeBookmark: (id) => {
        const s = get()
        s.setBookmarks(s.bookmarks.filter((b) => b.id !== id))
      },
      moveBookmark: (from, to) => {
        const s = get()
        if (from === to || from < 0 || to < 0 || from >= s.bookmarks.length || to >= s.bookmarks.length) return
        const next = s.bookmarks.slice()
        const [b] = next.splice(from, 1)
        next.splice(to, 0, b)
        s.setBookmarks(next)
      },

      addGuide: (axis, pos) => {
        const id = newId()
        setGuides([...get().guides, { id, axis, pos: Math.round(pos * 100) / 100 }])
        return id
      },
      updateGuide: (id, pos) => setGuides(get().guides.map((g) => (g.id === id ? { ...g, pos: Math.round(pos * 100) / 100 } : g))),
      removeGuide: (id) => setGuides(get().guides.filter((g) => g.id !== id)),
      clearGuides: () => setGuides([]),
      setFullScreenAsked: (fullScreenAsked) => set({ fullScreenAsked }),

      setSearch: (patch) => set((s) => ({ search: { ...s.search, ...patch } })),
      setReplaceOpen: (replaceOpen) => set({ replaceOpen }),
      setTextEditUnit: (textEditUnit) => {
        set({ textEditUnit })
        savePref(TEXT_UNIT_KEY, textEditUnit)
      },
      setSpelling: (patch) => {
        set((s) => ({ spelling: { ...s.spelling, ...patch } }))
        if (patch.language) savePref(SPELL_LANG_KEY, patch.language)
      },
      setRedactMatches: (redactMatches) => set({ redactMatches }),

      setCommentTool: (commentTool) => set({ commentTool }),
      setComments: (patch) => set((s) => ({ comments: { ...s.comments, ...patch } })),
      flashRects: (page, rects) => {
        const nonce = Date.now() + Math.random()
        set({ flash: { page, rects, nonce } })
        // Gone once the pulse has played, so scrolling back to the page does not replay it.
        setTimeout(() => {
          if (get().flash?.nonce === nonce) set({ flash: null })
        }, 2600)
      },
      focusRect: (page, rect) => {
        get().scrollToPage(page, rect)
        get().flashRects(page, [rect])
      },
      setLayerVisibility: (id, visible) =>
        set((s) => {
          const next = { ...s.layerVisibility }
          if (visible === null) delete next[id]
          else next[id] = visible
          return { layerVisibility: next }
        }),
      resetLayerVisibility: () => set({ layerVisibility: {} }),
      setMeasureKind: (measureKind) => set({ measureKind, measureLive: null }),
      setMeasureScale: (measureScale) => {
        set({ measureScale })
        const fp = get().fingerprint
        if (fp) saveScale(fp, measureScale)
      },
      setMeasureSnap: (measureSnap) => {
        set({ measureSnap })
        savePref(MEASURE_SNAP_KEY, measureSnap)
      },
      addMeasurement: (m) => set((s) => ({ measurements: [...s.measurements, m] })),
      updateMeasurement: (id, patch) => set((s) => ({ measurements: s.measurements.map((m) => (m.id === id ? { ...m, ...patch } : m)) })),
      removeMeasurement: (id) => set((s) => ({ measurements: s.measurements.filter((m) => m.id !== id) })),
      clearMeasurements: () => set({ measurements: [] }),
      setMeasureLive: (measureLive) => set({ measureLive }),
      setDrawings: (page, segs) => set((s) => ({ drawings: { ...s.drawings, [page]: segs } })),
      setServerBusy: (serverBusy) => set({ serverBusy }),
      setOrigin: (origin) => set({ origin }),
      setDesign: (patch) => {
        set(patch)
        if ('highlightRequired' in patch) savePref('folio.viewer.highlightRequired', patch.highlightRequired)
      },
      setStampPick: (stampPick) => {
        set({ stampPick })
        savePref(STAMP_PICK_KEY, stampPick)
      },

      setTextDocFont: (textDocFont) => set({ textDocFont }),
      setContentHover: (contentHover) => {
        const cur = get().contentHover
        if (cur === contentHover || (cur && contentHover && cur.page === contentHover.page && cur.rect.every((v, i) => v === contentHover.rect[i]))) return
        set({ contentHover })
      },
      setContentSel: (contentSel) => set({ contentSel }),
      setPaths: (page, fileId, items) => set((s) => ({ paths: { ...s.paths, [page]: { fileId, items } } })),
      setSnapshotDpi: (snapshotDpi) => {
        set({ snapshotDpi })
        savePref(SNAPSHOT_DPI_KEY, snapshotDpi)
      },

      notify: (kind, text, action) => {
        const id = toastSeq++
        set((s) => ({ toasts: [...s.toasts, { id, kind, text, action }] }))
        setTimeout(() => get().dismissToast(id), action ? 12000 : kind === 'error' ? 8000 : 4000)
      },
      dismissToast: (id) => set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })),
    }
  })
}

function markupDefaultColor(t: MarkupType, current: string): string {
  if (t === 'highlight' && current === '#ff0000') return '#ffd400'
  if (t !== 'highlight' && current === '#ffd400') return '#ff0000'
  return current
}

// ---- registry: one store per open document -----------------------------------------------------

const registry = new Map<string, DocStore>()
/** Store used while no document is active (keeps `useViewer.getState()` always valid). */
const idleStore = createViewerStore()
let active: DocStore = idleStore

/** Bumps whenever the active document changes, so `useViewer` re-subscribes to the new store. */
const useActiveDoc = create<{ id: string | null }>()(() => ({ id: null }))

export function docStore(fileId: string): DocStore | undefined {
  return registry.get(fileId)
}

/** Get or create the store for a document. New stores inherit UI preferences from the active one. */
export function ensureDocStore(fileId: string, seed?: UiSeed): DocStore {
  let s = registry.get(fileId)
  if (!s) {
    s = createViewerStore(seed ?? uiSeedOf(active.getState()))
    registry.set(fileId, s)
  }
  return s
}

export function activateDoc(fileId: string | null): void {
  active = fileId ? ensureDocStore(fileId) : idleStore
  if (useActiveDoc.getState().id !== fileId) useActiveDoc.setState({ id: fileId })
}

export function activeDocId(): string | null {
  return useActiveDoc.getState().id
}

/** Release a document's pdf.js resources and forget its store. */
export function destroyDocStore(fileId: string): void {
  const s = registry.get(fileId)
  if (!s) return
  s.getState().closeDocument()
  registry.delete(fileId)
  if (active === s) activateDoc(null)
}

/**
 * Re-key a document after saving produced a new file id: the new store inherits the view (zoom,
 * page, tool, guides, bookmarks) and will load the new file; the old pdf.js document is released.
 * `mapPage` moves page-based state (bookmarks, current page) when the save deleted, inserted or
 * reordered pages.
 */
export function rekeyDocStore(oldId: string, newId: string, mapPage?: (page: number) => number | null): DocStore {
  const old = registry.get(oldId)
  const seed = old ? uiSeedOf(old.getState(), ['currentPage', 'guides', 'bookmarks', 'mode', 'fullScreenAsked', 'measureScale', 'measurements']) : undefined
  if (seed && mapPage) {
    seed.bookmarks = remapBookmarks(seed.bookmarks ?? [], mapPage)
    seed.currentPage = mapPage(seed.currentPage ?? 1) ?? 1
  }
  const next = createViewerStore(seed)
  registry.set(newId, next)
  if (old) {
    old.getState().closeDocument()
    registry.delete(oldId)
    if (active === old) {
      active = next
      useActiveDoc.setState({ id: newId })
    }
  }
  return next
}

/**
 * A server-side change (comments, layers, attachments...) produced a new file id for an open
 * document: keep the *same* store (view, panels, history) and only re-key it. The caller then
 * reloads the pdf.js document in place (see docSwap.ts).
 */
export function renameDocStore(oldId: string, newId: string): DocStore | undefined {
  const s = registry.get(oldId)
  if (!s || oldId === newId) return s
  registry.delete(oldId)
  registry.set(newId, s)
  s.setState({ fileId: newId })
  if (active === s) useActiveDoc.setState({ id: newId })
  return s
}

type Selector<T> = (s: ViewerState) => T

function useViewerHook<T>(selector: Selector<T>): T {
  // Subscribing to the active id makes every consumer re-render (and re-subscribe) on tab switch.
  useActiveDoc((s) => s.id)
  return useStore(active, selector)
}

/** The active document's store, with the API of a zustand hook. */
export const useViewer = Object.assign(useViewerHook, {
  getState: (): ViewerState => active.getState(),
  setState: (partial: Partial<ViewerState> | ((s: ViewerState) => Partial<ViewerState>)): void => active.setState(partial),
  subscribe: (listener: (s: ViewerState, prev: ViewerState) => void): (() => void) => active.subscribe(listener),
})

/** Number of unsaved changes. */
export function useDirtyCount(): number {
  return useViewer((s) => s.ops.length + s.newFields.length)
}

export function dirtyCountOf(s: ViewerState): number {
  return s.ops.length + s.newFields.length
}

export const MARKUP_COLORS = ['#ffd400', '#7cff4a', '#4ad9ff', '#ff7ad9', '#ff9b3d', '#ff0000', '#1f3df5', '#000000']
export const INK_COLORS = ['#000000', '#1f3df5', '#e11d48', '#16a34a', '#f59e0b', '#7c3aed', '#ffffff']
