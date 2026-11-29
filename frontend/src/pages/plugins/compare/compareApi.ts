/** Types, colours and request helpers for the Compare workspace (backend: app/tools/comparison.py). */
import { ApiError, getJson, getPdfInfo, runTool, type FileOut, type PdfPageInfo, type ToolResult } from '../../../lib/api'
import { translate } from '../../../lib/i18n'

export type ChangeType =
  | 'text-insert'
  | 'text-delete'
  | 'text-replace'
  | 'formatting'
  | 'image-added'
  | 'image-removed'
  | 'image-changed'
  | 'vector-changed'
  | 'page-inserted'
  | 'page-deleted'
  | 'page-moved'

export type Rect = [number, number, number, number]

export interface Change {
  id: number
  type: ChangeType
  page: number | null
  old: string | null
  new: string | null
  old_page: number | null
  new_page: number | null
  old_rects: Rect[]
  new_rects: Rect[]
}

export type PairStatus = 'matched' | 'moved' | 'inserted' | 'deleted'

export interface Pair {
  old_page: number | null
  new_page: number | null
  status: PairStatus
  similarity: number
  changes: number
}

export interface Summary {
  total: number
  by_type: Partial<Record<ChangeType, number>>
  pages_changed: number
  pages_matched: number
  pages_moved: number
  pages_inserted: number
  pages_deleted: number
  similarity_percent: number
  old_pages: number
  new_pages: number
  mode: string
}

export interface CompareData {
  summary: Summary
  mode: string
  mode_reason: string
  files: { old: string; new: string }
  pairs: Pair[]
  changes: Change[]
  changes_notice?: string
  report_pages?: number
}

export interface ModeInfo {
  value: string
  label: string
  description: string
}

export interface ModesResponse {
  modes: ModeInfo[]
  change_types: { value: ChangeType; label: string }[]
}

export interface IgnoreRegion {
  /** Local id for list keys. */
  key: string
  doc: 'old' | 'new' | 'both'
  /** 1-based page, or null for every page. */
  page: number | null
  rect: Rect
}

export interface CompareOptions {
  ignore_case: boolean
  ignore_whitespace: boolean
  ignore_punctuation: boolean
  ignore_headers_footers: boolean
  match_moved_pages: boolean
  detect_formatting: boolean
}

export const DEFAULT_OPTIONS: CompareOptions = {
  ignore_case: false,
  ignore_whitespace: false,
  ignore_punctuation: false,
  ignore_headers_footers: false,
  match_moved_pages: true,
  detect_formatting: true,
}

/** One side of the comparison: the uploaded file plus what we learned about it. */
export interface DocSlot {
  file: FileOut
  password?: string
  pages: PdfPageInfo[]
  encrypted: boolean
}

export interface CompareInput {
  old: DocSlot
  new: DocSlot
  oldPages: string
  newPages: string
  mode: string
  options: CompareOptions
  regions: IgnoreRegion[]
}

export const FALLBACK_MODES: ModeInfo[] = [
  { value: 'auto', get label() { return translate('common.automatic') }, get description() { return translate('compare.compareApi.detectTheDocumentTypeFrom') } },
  { value: 'text', get label() { return translate('compare.compareApi.textOnly') }, get description() { return translate('compare.compareApi.wordLevelTextAndFormatting') } },
  { value: 'content-flow', get label() { return translate('compare.compareApi.contentFlowReflowedText') }, get description() { return translate('compare.compareApi.comparesTheTextAsOne') } },
  { value: 'text-and-graphics', get label() { return translate('compare.compareApi.textAndGraphics') }, get description() { return translate('compare.compareApi.textFormattingImagesAndVector') } },
  { value: 'scanned', get label() { return translate('compare.compareApi.scannedDocuments') }, get description() { return translate('compare.compareApi.pixelComparisonWithRegistrationCorrection') } },
  { value: 'presentation', get label() { return translate('compare.compareApi.presentationsSlides') }, get description() { return translate('compare.compareApi.slideAwareMatchingMovedText') } },
  { value: 'drawing', get label() { return translate('compare.compareApi.drawingsPlans') }, get description() { return translate('compare.compareApi.vectorPathComparisonForCad') } },
  { value: 'spreadsheet', get label() { return translate('compare.compareApi.spreadsheetsReports') }, get description() { return translate('compare.compareApi.rowByRowCellComparison') } },
]

export const TYPE_LABELS: Record<ChangeType, string> = {
  get 'text-insert'() { return translate('compare.compareApi.textInserted') },
  get 'text-delete'() { return translate('compare.compareApi.textDeleted') },
  get 'text-replace'() { return translate('compare.compareApi.textReplaced') },
  get formatting() { return translate('compare.compareApi.formatting') },
  get 'image-added'() { return translate('compare.compareApi.imageAdded') },
  get 'image-removed'() { return translate('compare.compareApi.imageRemoved') },
  get 'image-changed'() { return translate('compare.compareApi.imageChanged') },
  get 'vector-changed'() { return translate('compare.compareApi.graphicsChanged') },
  get 'page-inserted'() { return translate('compare.compareApi.pageInserted') },
  get 'page-deleted'() { return translate('compare.compareApi.pageDeleted') },
  get 'page-moved'() { return translate('compare.compareApi.pageMoved') },
}

export const TYPE_ORDER: ChangeType[] = Object.keys(TYPE_LABELS) as ChangeType[]

export type Tone = 'red' | 'green' | 'amber' | 'blue' | 'purple'

export const TYPE_TONE: Record<ChangeType, Tone> = {
  'text-insert': 'green',
  'text-delete': 'red',
  'text-replace': 'amber',
  formatting: 'purple',
  'image-added': 'green',
  'image-removed': 'red',
  'image-changed': 'amber',
  'vector-changed': 'amber',
  'page-inserted': 'green',
  'page-deleted': 'red',
  'page-moved': 'blue',
}

/** Overlay box classes per tone (fill + border), readable on white pages in both themes. */
export const TONE_BOX: Record<Tone, string> = {
  red: 'border-red-600 bg-red-500/20',
  green: 'border-emerald-600 bg-emerald-500/20',
  amber: 'border-amber-500 bg-amber-400/25',
  blue: 'border-blue-600 bg-blue-500/10',
  purple: 'border-violet-600 bg-violet-500/15',
}

export const TONE_DOT: Record<Tone, string> = {
  red: 'bg-red-500',
  green: 'bg-emerald-500',
  amber: 'bg-amber-500',
  blue: 'bg-blue-500',
  purple: 'bg-violet-500',
}

export const STATUS_META: Record<PairStatus, { label: string; tone: Tone }> = {
  matched: { get label() { return translate('compare.compareApi.matched') }, tone: 'amber' },
  moved: { get label() { return translate('compare.compareApi.moved') }, tone: 'blue' },
  inserted: { get label() { return translate('compare.compareApi.inserted') }, tone: 'green' },
  deleted: { get label() { return translate('compare.compareApi.deleted') }, tone: 'red' },
}

export function errorMessage(e: unknown): string {
  if (e instanceof ApiError || e instanceof Error) return e.message
  return String(e)
}

export function pairKey(oldPage: number | null, newPage: number | null): string {
  return `${oldPage ?? '-'}|${newPage ?? '-'}`
}

export function pairLabel(p: Pair): string {
  if (p.old_page && p.new_page) return p.old_page === p.new_page ? translate('compare.compareApi.pageNewPage', { new_page: p.new_page }) : translate('compare.compareApi.pageOldPageNewPage', { old_page: p.old_page, new_page: p.new_page })
  if (p.new_page) return translate('compare.compareApi.newPageNewPage', { new_page: p.new_page })
  return translate('compare.compareApi.oldPageOldPage', { old_page: String(p.old_page) })
}

/** Fetch the modes list (falls back to the built-in list on older servers). */
export async function loadModes(): Promise<ModeInfo[]> {
  try {
    const res = await getJson<ModesResponse>('/api/comparison/modes')
    return res.modes?.length ? res.modes : FALLBACK_MODES
  } catch {
    return FALLBACK_MODES
  }
}

/** Page geometry of an uploaded PDF (displayed space, points). */
export async function inspect(file: FileOut, password?: string): Promise<DocSlot> {
  const info = await getPdfInfo(file.file_id, password)
  return { file: { ...info.file, name: file.name }, password, pages: info.pages, encrypted: info.encrypted && !info.pages.length }
}

/** The change types an export should contain, given the types hidden in the change list (undefined = all). */
export function reportTypesFor(hidden: ReadonlySet<ChangeType> | undefined): ChangeType[] | undefined {
  if (!hidden || hidden.size === 0) return undefined
  return TYPE_ORDER.filter((t) => !hidden.has(t))
}

function body(input: CompareInput, report: 'pdf' | 'json', hidden?: ReadonlySet<ChangeType>) {
  return {
    report_types: reportTypesFor(hidden),
    old_file_id: input.old.file.file_id,
    new_file_id: input.new.file.file_id,
    old_password: input.old.password || undefined,
    new_password: input.new.password || undefined,
    old_pages: input.oldPages.trim() || 'all',
    new_pages: input.newPages.trim() || 'all',
    mode: input.mode,
    report,
    options: {
      ...input.options,
      ignore_regions: input.regions.map((r) => ({ doc: r.doc, page: r.page ?? undefined, rect: r.rect.map((v) => Math.round(v * 100) / 100) })),
    },
  }
}

export interface CompareResult {
  data: CompareData
  report: FileOut | null
  warnings: string[]
}

export async function runCompare(input: CompareInput, onProgress?: (frac: number, msg: string) => void): Promise<CompareResult> {
  const res: ToolResult = await runTool('/api/comparison/compare', body(input, 'pdf'), onProgress)
  const data = res.data as unknown as CompareData
  const report = res.outputs.find((o) => o.content_type === 'application/pdf' || o.name.toLowerCase().endsWith('.pdf')) ?? null
  return { data, report, warnings: res.warnings ?? [] }
}

/** Re-run the comparison for a report holding only the change types that are not hidden. */
export async function runExport(input: CompareInput, kind: 'pdf' | 'json', hidden: ReadonlySet<ChangeType>, onProgress?: (frac: number, msg: string) => void): Promise<FileOut> {
  const res = await runTool('/api/comparison/compare', body(input, kind, hidden), onProgress)
  const want = kind === 'pdf' ? '.pdf' : '.json'
  const out = res.outputs.find((o) => o.name.toLowerCase().endsWith(want)) ?? res.outputs[0]
  if (!out) throw new Error(translate('compare.compareApi.theServerDidNotReturn'))
  return out
}

export async function runAnnotate(input: CompareInput, onProgress?: (frac: number, msg: string) => void, hidden?: ReadonlySet<ChangeType>): Promise<FileOut> {
  const res = await runTool('/api/comparison/annotate', body(input, 'pdf', hidden), onProgress)
  const out = res.outputs[0]
  if (!out) throw new Error(translate('compare.compareApi.theServerDidNotReturn2'))
  return out
}

/** True when the keyboard event comes from a text field (shortcuts must not fire there). */
export function isTypingTarget(t: EventTarget | null): boolean {
  if (!(t instanceof HTMLElement)) return false
  const tag = t.tagName
  if (tag === 'INPUT') return !['checkbox', 'radio', 'range', 'button', 'submit', 'reset'].includes((t as HTMLInputElement).type)
  return tag === 'TEXTAREA' || tag === 'SELECT' || t.isContentEditable
}

/** Scale of the page renders shown in the workspace (cached by the browser per page). */
export const RENDER_SCALE = 1.5

export function pageSize(slot: DocSlot, page: number): { w: number; h: number } {
  const info = slot.pages[page - 1]
  return { w: info?.width || 612, h: info?.height || 792 }
}

export function rectStyle(r: Rect, w: number, h: number) {
  return {
    left: `${(r[0] / w) * 100}%`,
    top: `${(r[1] / h) * 100}%`,
    width: `${(Math.max(r[2] - r[0], 1) / w) * 100}%`,
    height: `${(Math.max(r[3] - r[1], 1) / h) * 100}%`,
  }
}
