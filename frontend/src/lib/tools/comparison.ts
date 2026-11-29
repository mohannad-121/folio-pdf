/**
 * Advanced document comparison (Acrobat Pro "Compare Files"): page matching for inserted, deleted and
 * moved pages, document-type modes, text / formatting / graphics diff, side-by-side report and an
 * annotated copy of the new version. Backend: backend/app/tools/comparison.py (/api/comparison/*).
 */
import type { OptionField, ToolDef } from '../tools'

const MODE: OptionField = {
  type: 'select',
  key: 'mode',
  label: 'Document type',
  default: 'auto',
  options: [
    { value: 'auto', label: 'Detect automatically' },
    { value: 'text-and-graphics', label: 'Text and graphics' },
    { value: 'text', label: 'Text only' },
    { value: 'content-flow', label: 'Content flow (ignore re-pagination)' },
    { value: 'scanned', label: 'Scanned documents' },
    { value: 'presentation', label: 'Presentations / slides' },
    { value: 'drawing', label: 'Drawings / plans' },
    { value: 'spreadsheet', label: 'Spreadsheets / reports' },
  ],
  help: 'Automatic detection looks at text density, page shape, vector art and table grids.',
}

/** Options shared by the report and the mark-up tool (posted flat; the backend folds them into `options`). */
const COMMON: OptionField[] = [
  MODE,
  { type: 'text', key: 'old_pages', label: 'Pages of the original', default: 'all', placeholder: 'all', help: 'e.g. 1-10, 12. Leave "all" to compare every page.' },
  { type: 'text', key: 'new_pages', label: 'Pages of the revised version', default: 'all', placeholder: 'all', help: 'e.g. 1-12.' },
  { type: 'checkbox', key: 'swap', label: 'Swap original and revised', default: false },
  { type: 'checkbox', key: 'match_moved_pages', label: 'Detect moved pages', default: true, help: 'Pages that changed position are matched with their new location instead of shown as deleted and inserted.' },
  { type: 'checkbox', key: 'ignore_case', label: 'Ignore case', default: false },
  { type: 'checkbox', key: 'ignore_punctuation', label: 'Ignore punctuation', default: false },
  { type: 'checkbox', key: 'ignore_whitespace', label: 'Ignore spacing changes', default: false, help: 'Treat "data base" and "database" as the same.' },
  { type: 'checkbox', key: 'ignore_headers_footers', label: 'Ignore headers and footers', default: false, help: 'Lines repeated at the top or bottom of most pages are skipped.' },
  { type: 'checkbox', key: 'detect_formatting', label: 'Report formatting changes', default: true, help: 'Font, size, colour and bold/italic changes on unchanged words.' },
  {
    type: 'textarea',
    key: 'ignore_regions',
    label: 'Ignore regions',
    placeholder: '1: 0,0,595,60\nnew:*: 450,780,595,842',
    help: 'One per line: [old:|new:][page|*:] x0,y0,x1,y1 in points from the top-left corner.',
  },
  { type: 'number', key: 'visual_dpi', label: 'Visual check resolution (dpi)', min: 24, max: 100, step: 1, default: 60, help: 'Higher finds smaller graphic changes but is slower.' },
  { type: 'number', key: 'pixel_threshold', label: 'Pixel sensitivity threshold', min: 1, max: 255, step: 1, default: 48, help: 'Gray-level difference that counts as changed. Raise it for noisy scans.' },
  { type: 'number', key: 'min_change_area_pt', label: 'Smallest graphic change (pt²)', min: 0, step: 1, default: 6, help: 'Graphic differences smaller than this area are ignored.' },
]

export const TOOLS: ToolDef[] = [
  {
    id: 'compare-pro',
    name: 'Compare Files',
    description: 'Match pages (inserted, deleted, moved) and find text, formatting, image and graphics changes, with a side-by-side report.',
    category: 'review',
    icon: 'GitCompareArrows',
    input: { kind: 'pdf-pair' },
    endpoint: '/api/comparison/compare',
    options: [
      {
        type: 'select',
        key: 'report',
        label: 'Report',
        default: 'pdf',
        options: [
          { value: 'pdf', label: 'Side-by-side PDF report' },
          { value: 'json', label: 'JSON data only' },
          { value: 'both', label: 'PDF report and JSON data' },
        ],
      },
      ...COMMON,
      { type: 'checkbox', key: 'include_unchanged_pages', label: 'Include unchanged pages in the report', default: true },
    ],
  },
  {
    id: 'compare-annotate',
    name: 'Compare & Mark Up',
    description: 'Compare two versions and get the revised PDF back with every change marked as a review comment.',
    category: 'review',
    icon: 'FileDiff',
    input: { kind: 'pdf-pair' },
    endpoint: '/api/comparison/annotate',
    options: COMMON,
  },
]

export const TOOL_ORDER: string[] = ['compare-pro', 'compare-annotate']
