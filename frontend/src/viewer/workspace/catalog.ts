/**
 * The viewer workspace's tool list (left "All tools" panel, mode tabs, the "Find" box).
 *
 * Pure data and helpers, no React: every row says what it does to the OPEN document. Viewer-mode
 * tools switch the viewer mode, document tools open a panel inside the left panel that runs a
 * catalog tool on the current file, and a few rows open existing viewer panels or dialogs.
 */
import { TOOLS, TOOLS_BY_ID, type ToolCategory, type ToolDef } from '../../lib/tools'
import type { MarkupType, Mode, SidebarTab } from '../types'
import { translate } from '../../lib/i18n'

/** Mode tabs of the viewer header. */
export type WsGroup = 'all' | 'edit' | 'convert' | 'esign' | 'review' | 'protect'

/** What happens with a document tool's result. */
export type ResultKind =
  /** One new PDF that replaces the open document (with Undo). */
  | 'replace'
  /** A different PDF (a protected copy, a comparison report): open in a tab, download, save. */
  | 'copy'
  /** Non-PDF output (Office, images, text): download, open, save to library. */
  | 'download'
  /** No output file: show the returned data as a report. */
  | 'report'

export type WsAction =
  | { kind: 'mode'; mode: Mode; markup?: MarkupType; sidebar?: SidebarTab }
  | { kind: 'panel'; panel: 'convert' | 'combine' }
  /** One or several catalog tools (several = a switcher at the top of the panel). */
  | { kind: 'doc'; tools: string[]; result?: ResultKind }
  | { kind: 'sidebar'; tab: SidebarTab; mode?: Mode }
  | { kind: 'esign' }

export interface WsTool {
  id: string
  /** English label (also the i18n fallback for `ws.tool.<id>`). */
  label: string
  /** One short line: what it does. */
  desc: string
  /** lucide-react icon name (resolved by ToolIcon). */
  icon: string
  /** Category hue of the icon tile. */
  category: ToolCategory
  /** Heading the row is listed under in "All tools". */
  section: WsSection
  action: WsAction
  /** Extra words the Find box matches. */
  keywords?: string
}

export type WsSection = 'create' | 'review' | 'protect' | 'forms' | 'pages'

export const SECTION_LABELS: Record<WsSection, string> = {
  get create() { return translate('viewer.workspace.catalog.editCreate') },
  get review() { return translate('viewer.workspace.catalog.reviewSign') },
  get protect() { return translate('viewer.workspace.catalog.scanCompressProtect') },
  get forms() { return translate('viewer.workspace.catalog.formsSignatures') },
  get pages() { return translate('viewer.workspace.catalog.pagesChecks') },
}

/** The 20 most used tools while working on a PDF, in order of importance. */
export const WORKSPACE_TOOLS: WsTool[] = [
  { id: 'edit', get label() { return translate('viewer.workspace.catalog.editTextImages') }, get desc() { return translate('viewer.workspace.catalog.changeTextFontsAndImages') }, icon: 'FilePenLine', category: 'edit', section: 'create', action: { kind: 'mode', mode: 'edit-text' }, keywords: 'modify change retype paragraph image picture' },
  { id: 'convert', get label() { return translate('viewer.workspace.catalog.exportAPdf') }, get desc() { return translate('viewer.workspace.catalog.convertToWordExcelPowerpoint') }, icon: 'FileOutput', category: 'convert-from', section: 'create', action: { kind: 'panel', panel: 'convert' }, keywords: 'convert word docx excel xlsx powerpoint pptx jpg png image html text pdfa save as' },
  { id: 'combine', get label() { return translate('viewer.workspace.catalog.combineFiles') }, get desc() { return translate('viewer.workspace.catalog.addOtherPdfsImagesOr') }, icon: 'Combine', category: 'organize', section: 'create', action: { kind: 'panel', panel: 'combine' }, keywords: 'merge join append add files' },
  { id: 'organize', get label() { return translate('viewer.workspace.catalog.organizePages') }, get desc() { return translate('viewer.workspace.catalog.reorderRotateDeleteInsertAnd') }, icon: 'LayoutGrid', category: 'organize', section: 'create', action: { kind: 'mode', mode: 'organize' }, keywords: 'pages reorder rotate delete insert extract split thumbnails' },
  { id: 'comment', get label() { return translate('viewer.workspace.catalog.addComments') }, get desc() { return translate('viewer.workspace.catalog.stickyNotesHighlightsDrawingsAnd') }, icon: 'MessageSquarePlus', category: 'review', section: 'review', action: { kind: 'mode', mode: 'comment', sidebar: 'annotations' }, keywords: 'annotate note markup review reply' },
  { id: 'fill-sign', get label() { return translate('viewer.workspace.catalog.fillSign') }, get desc() { return translate('viewer.workspace.catalog.fillInFormsAndAdd') }, icon: 'PenLine', category: 'forms-sign', section: 'review', action: { kind: 'mode', mode: 'sign' }, keywords: 'signature sign initials fill form date' },
  { id: 'request-signatures', get label() { return translate('viewer.workspace.catalog.requestESignatures') }, get desc() { return translate('viewer.workspace.catalog.sendThisDocumentToOthers') }, icon: 'Send', category: 'collaborate', section: 'review', action: { kind: 'esign' }, keywords: 'esign e-sign agreement send signers' },
  { id: 'ocr', get label() { return translate('viewer.workspace.catalog.scanOcr') }, get desc() { return translate('viewer.workspace.catalog.recogniseTextInScannedPages') }, icon: 'ScanText', category: 'optimize', section: 'protect', action: { kind: 'doc', tools: ['ocr', 'enhance-scan'], result: 'replace' }, keywords: 'scan recognize text searchable tesseract deskew' },
  { id: 'compress', get label() { return translate('viewer.workspace.catalog.compressAPdf') }, get desc() { return translate('viewer.workspace.catalog.makeTheFileSmallerFor') }, icon: 'Minimize2', category: 'optimize', section: 'protect', action: { kind: 'doc', tools: ['compress', 'pdf-optimizer'], result: 'replace' }, keywords: 'reduce size shrink optimize smaller' },
  { id: 'protect', get label() { return translate('viewer.workspace.catalog.protectAPdf') }, get desc() { return translate('viewer.workspace.catalog.addAPasswordAndLimit') }, icon: 'Lock', category: 'security', section: 'protect', action: { kind: 'doc', tools: ['protect', 'unlock', 'sanitize'], result: 'copy' }, keywords: 'password encrypt permissions secure unlock sanitize' },
  { id: 'redact', get label() { return translate('viewer.workspace.catalog.redactAPdf') }, get desc() { return translate('viewer.workspace.catalog.permanentlyBlackOutSensitiveText') }, icon: 'EyeOff', category: 'security', section: 'protect', action: { kind: 'mode', mode: 'redact' }, keywords: 'black out censor remove private hide' },
  { id: 'prepare-form', get label() { return translate('viewer.workspace.catalog.prepareAForm') }, get desc() { return translate('viewer.workspace.catalog.addFillableFieldsCheckboxesDropdowns') }, icon: 'SquarePen', category: 'forms-sign', section: 'forms', action: { kind: 'mode', mode: 'prepare' }, keywords: 'form fields fillable acroform design' },
  { id: 'stamp', get label() { return translate('viewer.workspace.catalog.addAStamp') }, get desc() { return translate('viewer.workspace.catalog.approvedPaidDraftOrYour') }, icon: 'Stamp', category: 'forms-sign', section: 'forms', action: { kind: 'mode', mode: 'stamp' }, keywords: 'approved paid received draft custom' },
  { id: 'certificate', get label() { return translate('viewer.workspace.catalog.useACertificate') }, get desc() { return translate('viewer.workspace.catalog.signOrCertifyWithA') }, icon: 'BadgeCheck', category: 'forms-sign', section: 'forms', action: { kind: 'mode', mode: 'certify', sidebar: 'signatures' }, keywords: 'digital signature id certify verify pades timestamp' },
  { id: 'compare', get label() { return translate('viewer.workspace.catalog.compareFiles') }, get desc() { return translate('viewer.workspace.catalog.findWhatChangedBetweenThis') }, icon: 'GitCompare', category: 'review', section: 'pages', action: { kind: 'doc', tools: ['compare'], result: 'copy' }, keywords: 'diff difference versions changes' },
  { id: 'page-marks', get label() { return translate('viewer.workspace.catalog.pageNumbersWatermark') }, get desc() { return translate('viewer.workspace.catalog.pageNumbersHeadersAndFooters') }, icon: 'Hash', category: 'edit', section: 'pages', action: { kind: 'doc', tools: ['page-numbers', 'header-footer', 'watermark', 'background', 'bates-numbering'], result: 'replace' }, keywords: 'number header footer watermark background bates' },
  { id: 'bookmarks', get label() { return translate('viewer.workspace.catalog.bookmarksLinks') }, get desc() { return translate('viewer.workspace.catalog.addBookmarksAndClickableLinks') }, icon: 'Bookmark', category: 'edit', section: 'pages', action: { kind: 'sidebar', tab: 'bookmarks', mode: 'link' }, keywords: 'outline navigation link url destination' },
  { id: 'measure', get label() { return translate('viewer.workspace.catalog.measure') }, get desc() { return translate('viewer.workspace.catalog.measureDistancesPerimetersAndAreas') }, icon: 'Ruler', category: 'production', section: 'pages', action: { kind: 'mode', mode: 'measure', sidebar: 'measurements' }, keywords: 'distance area perimeter scale ruler' },
  { id: 'accessibility', get label() { return translate('viewer.workspace.catalog.checkAccessibility') }, get desc() { return translate('viewer.workspace.catalog.findMissingTagsAltText') }, icon: 'Accessibility', category: 'review', section: 'pages', action: { kind: 'doc', tools: ['accessibility', 'a11y-autotag'], result: 'report' }, keywords: 'a11y screen reader tags alt text wcag pdf/ua' },
  { id: 'preflight', get label() { return translate('viewer.workspace.catalog.printProduction') }, get desc() { return translate('viewer.workspace.catalog.preflightForPrintPdfX') }, icon: 'ClipboardCheck', category: 'production', section: 'pages', action: { kind: 'doc', tools: ['preflight', 'preflight-fix', 'pdf-to-pdfx'], result: 'report' }, keywords: 'preflight print pdfx prepress bleed ink' },
]

export const WS_TOOLS_BY_ID: Record<string, WsTool> = Object.fromEntries(WORKSPACE_TOOLS.map((t) => [t.id, t]))

/** Extra viewer-mode rows offered by the mode tabs (not in the top 20). */
export const EXTRA_TOOLS: WsTool[] = [
  { id: 'add-text', get label() { return translate('viewer.workspace.catalog.addText') }, get desc() { return translate('viewer.workspace.catalog.typeNewTextAnywhereOn') }, icon: 'Type', category: 'edit', section: 'create', action: { kind: 'mode', mode: 'text' } },
  { id: 'add-image', get label() { return translate('viewer.workspace.catalog.addAnImage') }, get desc() { return translate('viewer.workspace.catalog.placeAPictureOnThe') }, icon: 'Image', category: 'edit', section: 'create', action: { kind: 'mode', mode: 'image' } },
  { id: 'edit-object', get label() { return translate('viewer.workspace.catalog.editObjects') }, get desc() { return translate('viewer.workspace.catalog.moveResizeAndRecolourLines') }, icon: 'SquareMousePointer', category: 'edit', section: 'create', action: { kind: 'mode', mode: 'edit-object' } },
  { id: 'add-link', get label() { return translate('viewer.workspace.catalog.addALink') }, get desc() { return translate('viewer.workspace.catalog.makeAnAreaOfThe') }, icon: 'Link2', category: 'edit', section: 'create', action: { kind: 'mode', mode: 'link' } },
  { id: 'crop', get label() { return translate('viewer.workspace.catalog.cropPages') }, get desc() { return translate('viewer.workspace.catalog.trimTheMarginsOfPages') }, icon: 'Crop', category: 'organize', section: 'pages', action: { kind: 'doc', tools: ['crop'], result: 'replace' } },
  { id: 'highlight', get label() { return translate('viewer.workspace.catalog.highlightText') }, get desc() { return translate('viewer.workspace.catalog.markTextWithAHighlighter') }, icon: 'Highlighter', category: 'review', section: 'review', action: { kind: 'mode', mode: 'markup', markup: 'highlight' } },
  { id: 'draw', get label() { return translate('common.draw') }, get desc() { return translate('viewer.workspace.catalog.drawFreehandOnThePage') }, icon: 'Pen', category: 'review', section: 'review', action: { kind: 'mode', mode: 'draw' } },
  { id: 'note', get label() { return translate('common.stickyNote') }, get desc() { return translate('viewer.workspace.catalog.pinANoteToA') }, icon: 'StickyNote', category: 'review', section: 'review', action: { kind: 'mode', mode: 'note' } },
  { id: 'fill-form', get label() { return translate('viewer.workspace.catalog.fillInAForm') }, get desc() { return translate('viewer.workspace.catalog.typeIntoTheFormFields') }, icon: 'ClipboardList', category: 'forms-sign', section: 'forms', action: { kind: 'mode', mode: 'forms', sidebar: 'forms' } },
  { id: 'verify', get label() { return translate('viewer.workspace.catalog.checkSignatures') }, get desc() { return translate('viewer.workspace.catalog.seeWhoSignedAndWhether') }, icon: 'ShieldCheck', category: 'forms-sign', section: 'forms', action: { kind: 'sidebar', tab: 'signatures' } },
  { id: 'flatten', get label() { return translate('viewer.workspace.catalog.flatten') }, get desc() { return translate('viewer.workspace.catalog.bakeFormFieldsAndComments') }, icon: 'Layers', category: 'optimize', section: 'protect', action: { kind: 'doc', tools: ['flatten'], result: 'replace' } },
  { id: 'sanitize', get label() { return translate('viewer.workspace.catalog.removeHiddenInformation') }, get desc() { return translate('viewer.workspace.catalog.stripMetadataScriptsAttachmentsAnd') }, icon: 'ShieldCheck', category: 'security', section: 'protect', action: { kind: 'doc', tools: ['sanitize'], result: 'replace' } },
]

/**
 * Rarely used document panels. Each opens on its own (title + close) in the document side panel;
 * this list (All tools > View more, and the Find box) is their one entry point.
 */
export const PANEL_TOOLS: WsTool[] = [
  { id: 'panel-destinations', get label() { return translate('sb.destinations') }, get desc() { return translate('viewer.workspace.catalog.panelDestinationsDesc') }, icon: 'Signpost', category: 'edit', section: 'pages', action: { kind: 'sidebar', tab: 'destinations' }, keywords: 'named destination anchor jump target' },
  { id: 'panel-articles', get label() { return translate('viewer.sidebar.articles') }, get desc() { return translate('viewer.workspace.catalog.panelArticlesDesc') }, icon: 'Newspaper', category: 'edit', section: 'pages', action: { kind: 'sidebar', tab: 'articles' }, keywords: 'article thread beads columns reading' },
  { id: 'panel-media', get label() { return translate('viewer.sidebar.media') }, get desc() { return translate('viewer.workspace.catalog.panelMediaDesc') }, icon: 'Clapperboard', category: 'edit', section: 'pages', action: { kind: 'sidebar', tab: 'media' }, keywords: 'video audio sound movie rich media' },
  { id: 'panel-content', get label() { return translate('viewer.sidebar.content') }, get desc() { return translate('viewer.workspace.catalog.panelContentDesc') }, icon: 'PencilRuler', category: 'production', section: 'pages', action: { kind: 'sidebar', tab: 'content' }, keywords: 'content tree objects structure marked' },
  { id: 'panel-spelling', get label() { return translate('sb.spelling') }, get desc() { return translate('viewer.workspace.catalog.panelSpellingDesc') }, icon: 'SpellCheck', category: 'review', section: 'pages', action: { kind: 'sidebar', tab: 'spelling' }, keywords: 'spell check typo dictionary' },
  { id: 'panel-javascript', get label() { return translate('viewer.sidebar.javascript') }, get desc() { return translate('viewer.workspace.catalog.panelJavascriptDesc') }, icon: 'Braces', category: 'automate', section: 'pages', action: { kind: 'sidebar', tab: 'javascript' }, keywords: 'javascript js console script debugger' },
]

const ALL_ROWS: Record<string, WsTool> = Object.fromEntries([...WORKSPACE_TOOLS, ...EXTRA_TOOLS, ...PANEL_TOOLS].map((t) => [t.id, t]))

/** Rows of each mode tab ('all' lists WORKSPACE_TOOLS by section). */
export const GROUP_TOOLS: Record<Exclude<WsGroup, 'all'>, string[]> = {
  edit: ['edit', 'add-text', 'add-image', 'edit-object', 'add-link', 'organize', 'combine', 'page-marks', 'crop', 'bookmarks'],
  convert: ['convert'],
  esign: ['fill-sign', 'fill-form', 'request-signatures', 'prepare-form', 'stamp', 'certificate', 'verify'],
  review: ['comment', 'highlight', 'draw', 'note', 'stamp', 'compare', 'measure', 'accessibility'],
  protect: ['protect', 'redact', 'sanitize', 'certificate', 'flatten', 'compress'],
}

export const GROUP_LABELS: Record<WsGroup, string> = {
  get all() { return translate('common.allTools') },
  get edit() { return translate('common.edit') },
  get convert() { return translate('viewer.workspace.catalog.convert') },
  get esign() { return translate('viewer.workspace.catalog.eSign') },
  get review() { return translate('common.review') },
  get protect() { return translate('viewer.workspace.catalog.protect') },
}

export const GROUP_ORDER: WsGroup[] = ['all', 'edit', 'convert', 'esign', 'review', 'protect']

export function rowById(id: string): WsTool | undefined {
  return ALL_ROWS[id] ?? (id.startsWith('cat:') ? catalogRow(id.slice(4)) : undefined)
}

export function groupRows(group: WsGroup): WsTool[] {
  if (group === 'all') return WORKSPACE_TOOLS
  return GROUP_TOOLS[group].map((id) => ALL_ROWS[id]).filter((r): r is WsTool => !!r)
}

/** WORKSPACE_TOOLS split under their headings, pinned rows first under "Pinned". */
export function sectioned(rows: WsTool[], pins: string[]): { key: string; label: string; rows: WsTool[] }[] {
  const pinned = pins.map((id) => rowById(id)).filter((r): r is WsTool => !!r)
  const pinSet = new Set(pinned.map((r) => r.id))
  const out: { key: string; label: string; rows: WsTool[] }[] = []
  if (pinned.length) out.push({ key: 'pinned', label: translate('viewer.workspace.catalog.pinned'), rows: pinned })
  for (const sec of Object.keys(SECTION_LABELS) as WsSection[]) {
    const r = rows.filter((x) => x.section === sec && !pinSet.has(x.id))
    if (r.length) out.push({ key: sec, label: SECTION_LABELS[sec], rows: r })
  }
  return out
}

// ---- the full catalog ("View more") ---------------------------------------------------------------

/** Catalog tools that are better served by a viewer mode than by their tool page. */
const CATALOG_MODE: Record<string, WsAction> = {
  edit: { kind: 'mode', mode: 'edit-text' },
  view: { kind: 'mode', mode: 'select' },
  organize: { kind: 'mode', mode: 'organize' },
  sign: { kind: 'mode', mode: 'sign' },
  stamp: { kind: 'mode', mode: 'stamp' },
  'stamp-library': { kind: 'mode', mode: 'stamp' },
  redact: { kind: 'mode', mode: 'redact' },
  'fill-form': { kind: 'mode', mode: 'forms', sidebar: 'forms' },
  'digital-sign': { kind: 'mode', mode: 'certify' },
  'sign-pro': { kind: 'mode', mode: 'certify' },
  'verify-signatures': { kind: 'sidebar', tab: 'signatures' },
  'verify-pro': { kind: 'sidebar', tab: 'signatures' },
  merge: { kind: 'panel', panel: 'combine' },
  'list-attachments': { kind: 'sidebar', tab: 'attachments' },
  'attach-files': { kind: 'sidebar', tab: 'attachments' },
  layers: { kind: 'sidebar', tab: 'layers' },
  'list-comments': { kind: 'sidebar', tab: 'annotations' },
  'add-comment': { kind: 'mode', mode: 'comment', sidebar: 'annotations' },
  find: { kind: 'sidebar', tab: 'search' },
  'find-replace': { kind: 'sidebar', tab: 'search', mode: 'edit-text' },
  'spell-check': { kind: 'sidebar', tab: 'spelling' },
  'named-destinations': { kind: 'sidebar', tab: 'destinations' },
  'esign-send': { kind: 'esign' },
  'pdf-to-word': { kind: 'panel', panel: 'convert' },
  'pdf-to-excel': { kind: 'panel', panel: 'convert' },
  'pdf-to-powerpoint': { kind: 'panel', panel: 'convert' },
  'pdf-to-jpg': { kind: 'panel', panel: 'convert' },
  'pdf-to-png': { kind: 'panel', panel: 'convert' },
  'pdf-to-html': { kind: 'panel', panel: 'convert' },
  'pdf-to-text': { kind: 'panel', panel: 'convert' },
}

/** Catalog tools that always produce a separate document rather than a new version. */
const COPY_TOOLS = new Set(['protect', 'split', 'extract-pages', 'compare', 'compare-pro', 'pdf-to-pdfa', 'pdf-to-pdfx', 'pdf-to-pdfe', 'encrypt-certificate', 'create-portfolio', 'print-with-comments', 'poster-print'])

/** A catalog tool works on the open document when its input is one PDF (or a pair with it). */
export function worksOnOpenDocument(t: ToolDef): boolean {
  return t.input.kind === 'pdf' || t.input.kind === 'pdf-pair'
}

/** Default handling of a catalog tool's result (the panel still looks at the actual outputs). */
export function defaultResultKind(t: ToolDef): ResultKind {
  if (COPY_TOOLS.has(t.id) || t.input.kind === 'pdf-pair') return 'copy'
  if (t.category === 'convert-from') return 'download'
  if (t.category === 'review') return 'report'
  return 'replace'
}

/** Tools whose output is a new version of the same document, whatever their category. */
const REPLACE_TOOLS = new Set(['a11y-autotag', 'unlock', 'sanitize', 'preflight-fix', 'enhance-scan', 'pdf-optimizer', 'ocr', 'compress', 'flatten', 'crop', 'bates-numbering'])

/** How the panel treats the result of `toolId` run from a row with `action`. */
export function resultKindFor(toolId: string, action?: WsAction): ResultKind {
  if (COPY_TOOLS.has(toolId)) return 'copy'
  if (REPLACE_TOOLS.has(toolId)) return 'replace'
  if (action?.kind === 'doc' && action.tools[0] === toolId && action.result) return action.result
  const t = TOOLS_BY_ID[toolId]
  return t ? defaultResultKind(t) : 'report'
}

/** A "View more" row for any catalog tool. */
export function catalogRow(id: string): WsTool | undefined {
  const t = TOOLS_BY_ID[id]
  if (!t) return undefined
  const action: WsAction = CATALOG_MODE[id] ?? (worksOnOpenDocument(t) && !t.opensViewer ? { kind: 'doc', tools: [id], result: defaultResultKind(t) } : { kind: 'doc', tools: [id] })
  return { id: `cat:${id}`, label: t.name, desc: t.description, icon: t.icon, category: t.category, section: 'pages', action, keywords: t.id }
}

/** Every catalog tool, as rows grouped by category (for the "View more" list). */
export function catalogRows(): WsTool[] {
  return TOOLS.map((t) => catalogRow(t.id)).filter((r): r is WsTool => !!r)
}

/** Lower-case words of a row the Find box matches. */
function haystack(r: WsTool): string {
  return `${r.label} ${r.desc} ${r.keywords ?? ''}`.toLowerCase()
}

/**
 * Rows matching `query` (every word must match), best first: label prefix, label word, anywhere.
 * Workspace rows win over catalog rows with the same label.
 */
export function searchRows(query: string, rows: WsTool[], limit = 50): WsTool[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean)
  if (!words.length) return rows.slice(0, limit)
  const scored: { r: WsTool; s: number; i: number }[] = []
  const seen = new Set<string>()
  rows.forEach((r, i) => {
    const hay = haystack(r)
    if (!words.every((w) => hay.includes(w))) return
    const label = r.label.toLowerCase()
    if (seen.has(label)) return
    seen.add(label)
    const first = words[0]
    const s = label.startsWith(first) ? 0 : label.split(/\W+/).some((w) => w.startsWith(first)) ? 1 : 2
    scored.push({ r, s, i })
  })
  return scored
    .sort((a, b) => a.s - b.s || a.i - b.i)
    .slice(0, limit)
    .map((x) => x.r)
}

// ---- pins -------------------------------------------------------------------------------------------

export const MAX_PINS = 8

export function togglePin(pins: string[], id: string): string[] {
  if (pins.includes(id)) return pins.filter((p) => p !== id)
  return [id, ...pins].slice(0, MAX_PINS)
}

/** Keep pins that still resolve to a row (tools may disappear between versions). */
export function normalisePins(raw: unknown): string[] {
  if (!Array.isArray(raw)) return []
  return raw.filter((x, i, a): x is string => typeof x === 'string' && a.indexOf(x) === i && !!rowById(x)).slice(0, MAX_PINS)
}

// ---- convert targets ----------------------------------------------------------------------------------

export interface ConvertTarget {
  id: string
  label: string
  /** Short format name for the button ("Convert to DOCX"). */
  short: string
  tool: string
  icon: string
  /** Option values sent with the request. */
  preset?: Record<string, string | number | boolean>
  /** Sub-options shown under the radio when it is picked (keys of the tool's options). */
  subOptions?: string[]
  /** Result is a PDF (PDF/A, PDF/X), opened in a new tab instead of downloaded. */
  pdf?: boolean
}

export const CONVERT_TARGETS: ConvertTarget[] = [
  { id: 'docx', get label() { return translate('viewer.workspace.catalog.microsoftWordDocx') }, short: 'DOCX', tool: 'pdf-to-word', icon: 'FileText', subOptions: ['pages'] },
  { id: 'pptx', get label() { return translate('viewer.workspace.catalog.microsoftPowerpointPptx') }, short: 'PPTX', tool: 'pdf-to-powerpoint', icon: 'Presentation', subOptions: ['mode'] },
  { id: 'xlsx', get label() { return translate('viewer.workspace.catalog.spreadsheetMicrosoftExcelXlsx') }, short: 'XLSX', tool: 'pdf-to-excel', icon: 'FileSpreadsheet', subOptions: ['pages'] },
  { id: 'image', get label() { return translate('viewer.workspace.catalog.imageJpegPngWebpTiff') }, short: 'JPEG', tool: 'pdf-to-jpg', icon: 'FileImage', subOptions: ['format', 'dpi', 'pages', 'extract_embedded'] },
]

export const OTHER_TARGETS: ConvertTarget[] = [
  { id: 'html', get label() { return translate('viewer.workspace.catalog.htmlWebPage') }, short: 'HTML', tool: 'pdf-to-html', icon: 'Code' },
  { id: 'text', get label() { return translate('viewer.workspace.catalog.textMarkdownOrJson') }, short: 'TXT', tool: 'pdf-to-text', icon: 'Type', subOptions: ['format'] },
  { id: 'pdfa', get label() { return translate('viewer.workspace.catalog.pdfAArchiving') }, short: 'PDF/A', tool: 'pdf-to-pdfa', icon: 'Archive', pdf: true },
  { id: 'pdfx', get label() { return translate('viewer.workspace.catalog.pdfXPrint') }, short: 'PDF/X', tool: 'pdf-to-pdfx', icon: 'Printer', pdf: true, subOptions: ['flavor'] },
]

/** Button label for a target with the current options ("Convert to PNG" for the image target). */
export function convertShort(target: ConvertTarget, values: Record<string, unknown>): string {
  if (target.id === 'image') {
    const f = String(values.format ?? 'jpeg')
    return f === 'jpeg' ? 'JPEG' : f.toUpperCase()
  }
  if (target.id === 'text') {
    const f = String(values.format ?? 'txt')
    return f === 'md' ? 'Markdown' : f.toUpperCase()
  }
  return target.short
}

/** Tesseract languages offered for "Recognize text" (codes the OCR endpoint accepts). */
export const OCR_LANGUAGES: { code: string; label: string }[] = [
  { code: 'eng', get label() { return translate('viewer.workspace.catalog.english') } },
  { code: 'ara', get label() { return translate('viewer.workspace.catalog.arabic') } },
  { code: 'deu', get label() { return translate('viewer.workspace.catalog.german') } },
  { code: 'fra', get label() { return translate('viewer.workspace.catalog.french') } },
  { code: 'spa', get label() { return translate('viewer.workspace.catalog.spanish') } },
  { code: 'ita', get label() { return translate('viewer.workspace.catalog.italian') } },
  { code: 'por', get label() { return translate('viewer.workspace.catalog.portuguese') } },
  { code: 'nld', get label() { return translate('viewer.workspace.catalog.dutch') } },
  { code: 'tur', get label() { return translate('viewer.workspace.catalog.turkish') } },
  { code: 'rus', get label() { return translate('viewer.workspace.catalog.russian') } },
  { code: 'chi_sim', get label() { return translate('viewer.workspace.catalog.chineseSimplified') } },
  { code: 'jpn', get label() { return translate('viewer.workspace.catalog.japanese') } },
  { code: 'kor', get label() { return translate('viewer.workspace.catalog.korean') } },
  { code: 'hin', get label() { return translate('viewer.workspace.catalog.hindi') } },
  { code: 'heb', get label() { return translate('viewer.workspace.catalog.hebrew') } },
  { code: 'fas', get label() { return translate('viewer.workspace.catalog.persian') } },
  { code: 'urd', get label() { return translate('viewer.workspace.catalog.urdu') } },
]

// ---- request bodies -----------------------------------------------------------------------------------

export type OptionValue = string | number | boolean | undefined

/** Defaults of a catalog tool's options (same rules as the tool page). */
export function defaultValues(t: ToolDef | undefined): Record<string, OptionValue> {
  const v: Record<string, OptionValue> = {}
  for (const f of t?.options ?? []) {
    if ('default' in f && f.default !== undefined) v[f.key] = f.default
    else if (f.type === 'checkbox') v[f.key] = false
    else if (f.type === 'select') v[f.key] = f.options[0]?.value
  }
  return v
}

/**
 * The JSON body for running `t` on the open document: the file id(s), the visible options
 * (checkboxes always, numbers when finite, non-empty strings) and the document's password.
 */
export function buildBody(t: ToolDef, fileId: string, values: Record<string, OptionValue>, opts: { visible?: (key: string) => boolean; second?: string | null; password?: string | null } = {}): Record<string, unknown> {
  const body: Record<string, unknown> = {}
  if (t.input.kind === 'pdf-pair') body.file_ids = opts.second ? [fileId, opts.second] : [fileId]
  else if ('multiple' in t.input && t.input.multiple) body.file_ids = [fileId]
  else body.file_id = fileId
  for (const f of t.options ?? []) {
    if (opts.visible && !opts.visible(f.key)) continue
    const v = values[f.key]
    if (f.type === 'checkbox') body[f.key] = v === true
    else if (f.type === 'number') {
      if (typeof v === 'number' && Number.isFinite(v)) body[f.key] = v
    } else if (typeof v === 'string' && v !== '') body[f.key] = v
  }
  if (opts.password && !('password' in body)) body.password = opts.password
  return body
}

/** Bytes as "1.2 MB" and the change between two sizes ("-38%"). */
export function sizeChange(before: number, after: number): string {
  if (!before) return ''
  const pct = Math.round(((after - before) / before) * 100)
  return `${pct > 0 ? '+' : ''}${pct}%`
}

/** A readable summary of a report tool's `data`: scalar facts and the first issues of any list. */
export function summariseReport(data: Record<string, unknown>, maxFacts = 10, maxIssues = 30): { facts: [string, string][]; issues: { text: string; level?: string; page?: number }[]; total: number } {
  const facts: [string, string][] = []
  const issues: { text: string; level?: string; page?: number }[] = []
  let total = 0
  const label = (k: string) => k.replace(/[_-]+/g, ' ').replace(/^\w/, (c) => c.toUpperCase())
  for (const [k, v] of Object.entries(data ?? {})) {
    if (v == null) continue
    if (typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean') {
      if (facts.length < maxFacts && String(v).length <= 80) facts.push([label(k), typeof v === 'boolean' ? (v ? 'Yes' : 'No') : String(v)])
    } else if (Array.isArray(v)) {
      const objs = v.filter((x): x is Record<string, unknown> => !!x && typeof x === 'object')
      const texty = objs.filter((o) => ['message', 'title', 'description', 'text', 'rule', 'name', 'issue', 'detail'].some((key) => typeof o[key] === 'string'))
      if (texty.length) {
        total += texty.length
        for (const o of texty) {
          if (issues.length >= maxIssues) break
          const text = ['message', 'title', 'description', 'issue', 'detail', 'text', 'rule', 'name'].map((key) => o[key]).find((x): x is string => typeof x === 'string' && !!x.trim()) ?? ''
          const lv = ['severity', 'level', 'status', 'type'].map((key) => o[key]).find((x): x is string => typeof x === 'string')
          const pg = typeof o.page === 'number' ? o.page : undefined
          issues.push({ text, level: lv, page: pg })
        }
      } else if (facts.length < maxFacts) facts.push([label(k), `${v.length}`])
    } else if (typeof v === 'object' && facts.length < maxFacts) {
      for (const [k2, v2] of Object.entries(v as Record<string, unknown>)) {
        if (facts.length >= maxFacts) break
        if (typeof v2 === 'string' || typeof v2 === 'number' || typeof v2 === 'boolean') facts.push([`${label(k)}: ${label(k2)}`, typeof v2 === 'boolean' ? (v2 ? 'Yes' : 'No') : String(v2)])
      }
    }
  }
  return { facts, issues, total }
}

/** Whether a finished in-place result still describes the open document `fileId`. */
export function keepsResult(phase: { k: string; current?: string; previous?: string; undone?: boolean }, kind: ResultKind, fileId: string | null | undefined): boolean {
  if (phase.k !== 'done' || kind !== 'replace' || !fileId) return false
  return phase.undone ? fileId === phase.previous : fileId === phase.current
}

/**
 * How Combine turns an added file into a PDF before merging (merge itself only reads PDFs and
 * images). null: merge it as is. Otherwise the conversion endpoint and its request body.
 */
export function combineConversion(f: { file_id: string; name: string; content_type?: string }): { endpoint: string; body: Record<string, unknown> } | null {
  const ext = (f.name.match(/\.([a-z0-9]+)$/i)?.[1] ?? '').toLowerCase()
  const ct = (f.content_type ?? '').toLowerCase()
  if (ext === 'pdf' || ct === 'application/pdf') return null
  if (ct.startsWith('image/') || /^(png|jpe?g|gif|bmp|tiff?|webp|heic|heif|jp2|jpx)$/.test(ext)) return null
  if (/^(html?|xhtml)$/.test(ext) || ct === 'text/html') return { endpoint: '/api/convert/html-to-pdf', body: { file_id: f.file_id } }
  if (/^(txt|md|markdown)$/.test(ext) || ct === 'text/plain' || ct === 'text/markdown') return { endpoint: '/api/convert/text-to-pdf', body: { file_id: f.file_id, markdown: ext === 'md' || ext === 'markdown' ? true : null } }
  return { endpoint: '/api/convert/office-to-pdf', body: { file_ids: [f.file_id] } }
}

/** File picker filter of the Combine panel. */
export const COMBINE_ACCEPT = 'application/pdf,.pdf,image/*,.doc,.docx,.odt,.rtf,.xls,.xlsx,.ods,.csv,.ppt,.pptx,.odp,.txt,.md,.html,.htm'
