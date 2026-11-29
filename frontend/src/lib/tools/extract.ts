/**
 * Structured extraction API (like Adobe PDF Extract): document structure as JSON with tables
 * (CSV/XLSX) and figures (PNG) renditions, tables only, figures only, text with positions, file info.
 * Backend: backend/app/tools/extract.py (prefix /api/extract).
 * Merged into the catalog by the `lib/tools/*.ts` glob in tools.ts.
 */
import type { OptionField, ToolDef } from '../tools'

const PAGES: OptionField = { type: 'pages', key: 'pages', label: 'Pages', default: 'all' }

export const TOOLS: ToolDef[] = [
  {
    id: 'extract-structure',
    name: 'Extract PDF Structure',
    description: 'Turn a PDF into structured JSON (headings, paragraphs, lists, tables and figures with positions, fonts and reading order) plus CSV/Excel tables and PNG figures.',
    category: 'automate',
    icon: 'Braces',
    input: { kind: 'pdf' },
    endpoint: '/api/extract/structure',
    options: [
      PAGES,
      {
        type: 'select',
        key: 'elements',
        label: 'Extract',
        default: 'text,tables,figures',
        options: [
          { value: 'text,tables,figures', label: 'Text, tables and figures' },
          { value: 'text,tables', label: 'Text and tables' },
          { value: 'text,figures', label: 'Text and figures' },
          { value: 'text', label: 'Text only' },
          { value: 'tables', label: 'Tables only' },
          { value: 'figures', label: 'Figures only' },
        ],
      },
      {
        type: 'select',
        key: 'table_format',
        label: 'Table files',
        default: 'csv',
        options: [
          { value: 'csv', label: 'CSV' },
          { value: 'xlsx', label: 'Excel (XLSX)' },
          { value: 'csv,xlsx', label: 'CSV and Excel' },
        ],
      },
      {
        type: 'select',
        key: 'reading_order',
        label: 'Reading order',
        default: 'auto',
        options: [
          { value: 'auto', label: 'Automatic (tags if present, else column-aware)' },
          { value: 'xy-cut', label: 'Column-aware layout (XY-cut)' },
          { value: 'raw', label: 'Content stream order' },
        ],
      },
      { type: 'number', key: 'figure_dpi', label: 'Figure resolution (DPI)', min: 36, max: 600, step: 1, default: 150 },
      { type: 'checkbox', key: 'include_styling', label: 'Include font name, size, weight and colour', default: true },
      { type: 'checkbox', key: 'include_char_bounds', label: 'Include a bounding box for every character', default: false, help: 'Makes the JSON much larger.' },
      { type: 'checkbox', key: 'detect_headings', label: 'Detect headings (H1-H6)', default: true },
      { type: 'checkbox', key: 'detect_lists', label: 'Detect bulleted and numbered lists', default: true },
      { type: 'checkbox', key: 'merge_hyphenation', label: 'Join words hyphenated across lines', default: true },
      { type: 'checkbox', key: 'use_tags', label: 'Use the document tags when the PDF is tagged', default: true },
      { type: 'text', key: 'language', label: 'Document language', placeholder: 'e.g. en, de-CH, ar', help: 'Optional BCP 47 tag; defaults to the language declared in the PDF.' },
    ],
  },
  {
    id: 'extract-tables',
    name: 'Extract Tables',
    description: 'Find every table in a PDF and download each one as CSV, as an Excel workbook or as JSON cells with merged cells kept.',
    category: 'automate',
    icon: 'Table2',
    input: { kind: 'pdf' },
    endpoint: '/api/extract/tables',
    options: [
      PAGES,
      {
        type: 'select',
        key: 'format',
        label: 'Format',
        default: 'csv',
        options: [
          { value: 'csv', label: 'CSV (one file per table)' },
          { value: 'xlsx', label: 'Excel (one sheet per table)' },
          { value: 'json', label: 'JSON cells' },
        ],
      },
      {
        type: 'select',
        key: 'strategy',
        label: 'Detection',
        default: 'lines',
        options: [
          { value: 'lines', label: 'Ruled tables (grid lines)' },
          { value: 'text', label: 'Tables without lines (text alignment)' },
        ],
      },
    ],
  },
  {
    id: 'extract-figures',
    name: 'Extract Figures',
    description: 'Save every photo, chart and drawing in a PDF as a PNG image, with its page and position.',
    category: 'automate',
    icon: 'Images',
    input: { kind: 'pdf' },
    endpoint: '/api/extract/figures',
    options: [
      PAGES,
      { type: 'number', key: 'dpi', label: 'Resolution (DPI)', min: 36, max: 600, step: 1, default: 150 },
      { type: 'number', key: 'min_size_pt', label: 'Ignore figures smaller than (points)', min: 1, max: 5000, step: 1, default: 24 },
      { type: 'checkbox', key: 'include_vector', label: 'Include vector drawings and charts', default: true },
    ],
  },
  {
    id: 'extract-text-blocks',
    name: 'Text with Positions',
    description: 'Export the text of a PDF as JSON blocks, lines, words or characters, each with its bounding box.',
    category: 'automate',
    icon: 'TextSelect',
    input: { kind: 'pdf' },
    endpoint: '/api/extract/text-blocks',
    options: [
      PAGES,
      {
        type: 'select',
        key: 'granularity',
        label: 'Granularity',
        default: 'words',
        options: [
          { value: 'blocks', label: 'Blocks' },
          { value: 'lines', label: 'Lines' },
          { value: 'words', label: 'Words' },
          { value: 'chars', label: 'Characters' },
        ],
      },
      { type: 'checkbox', key: 'include_styling', label: 'Include font details (lines and characters)', default: false },
    ],
  },
  {
    id: 'pdf-info',
    name: 'PDF File Info',
    description: 'See a PDF at a glance: version, size, encryption and permissions, tags, fonts, forms, signatures, standards and page sizes.',
    category: 'automate',
    icon: 'FileSearch',
    input: { kind: 'pdf' },
    endpoint: '/api/extract/info',
    options: [],
  },
]

export const TOOL_ORDER: string[] = ['extract-structure', 'extract-tables', 'extract-figures', 'extract-text-blocks', 'pdf-info']
