/** Types, colours and request helpers for the Compare workspace (backend: app/tools/comparison.py). */
import { ApiError, getJson, getPdfInfo, runTool, type FileOut, type PdfPageInfo, type ToolResult } from '../../../lib/api'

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
  { value: 'auto', label: 'Automatic', description: 'Detect the document type from its pages and pick the best method.' },
  { value: 'text', label: 'Text only', description: 'Word-level text and formatting differences; graphics are ignored.' },
  { value: 'text-and-graphics', label: 'Text and graphics', description: 'Text, formatting, images and vector art, plus a visual check of everything else.' },
  { value: 'scanned', label: 'Scanned documents', description: 'Pixel comparison with registration correction.' },
  { value: 'presentation', label: 'Presentations / slides', description: 'Slide-aware matching, moved text boxes, images and shapes.' },
  { value: 'drawing', label: 'Drawings / plans', description: 'Vector-path comparison for CAD and engineering drawings.' },
  { value: 'spreadsheet', label: 'Spreadsheets / reports', description: 'Row-by-row cell comparison for tables and financial statements.' },
]

export const TYPE_LABELS: Record<ChangeType, string> = {
  'text-insert': 'Text inserted',
  'text-delete': 'Text deleted',
  'text-replace': 'Text replaced',
  formatting: 'Formatting',
  'image-added': 'Image added',
  'image-removed': 'Image removed',
  'image-changed': 'Image changed',
  'vector-changed': 'Graphics changed',
  'page-inserted': 'Page inserted',
  'page-deleted': 'Page deleted',
  'page-moved': 'Page moved',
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
  matched: { label: 'Matched', tone: 'amber' },
  moved: { label: 'Moved', tone: 'blue' },
  inserted: { label: 'Inserted', tone: 'green' },
  deleted: { label: 'Deleted', tone: 'red' },
}

export function errorMessage(e: unknown): string {
  if (e instanceof ApiError || e instanceof Error) return e.message
  return String(e)
}

export function pairKey(oldPage: number | null, newPage: number | null): string {
  return `${oldPage ?? '-'}|${newPage ?? '-'}`
}

export function pairLabel(p: Pair): string {
  if (p.old_page && p.new_page) return p.old_page === p.new_page ? `Page ${p.new_page}` : `Page ${p.old_page} → ${p.new_page}`
  if (p.new_page) return `New page ${p.new_page}`
  return `Old page ${p.old_page}`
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

function body(input: CompareInput, report: 'pdf' | 'json') {
  return {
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

export async function runAnnotate(input: CompareInput, onProgress?: (frac: number, msg: string) => void): Promise<FileOut> {
  const res = await runTool('/api/comparison/annotate', body(input, 'pdf'), onProgress)
  const out = res.outputs[0]
  if (!out) throw new Error('The server did not return an annotated document')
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
