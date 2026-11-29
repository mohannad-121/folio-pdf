/**
 * Scan enhancement and OCR text correction (backend: app/tools/scan.py).
 * Merged into the catalog by the `lib/tools/*.ts` glob in tools.ts.
 * `enhance-scan`, `append-scan` and `fix-ocr-text` also have rich pages (pages/plugins/scan.tsx)
 * that claim their /tools/<id> routes; the option lists below drive the forms on those pages.
 */
import type { OptionField, ToolDef } from '../tools'

/** Enhancement options, posted flat (the backend folds them into `operations`). */
export const ENHANCE_OPTIONS: OptionField[] = [
  {
    type: 'select',
    key: 'output_mode',
    label: 'Output',
    default: 'gray',
    options: [
      { value: 'gray', label: 'Grayscale (JPEG)' },
      { value: 'bw', label: 'Black & white (1-bit G4, smallest)' },
      { value: 'color', label: 'Colour (JPEG)' },
    ],
  },
  { type: 'checkbox', key: 'deskew', label: 'Straighten (deskew up to 15°)', default: true },
  { type: 'checkbox', key: 'auto_rotate', label: 'Fix page orientation (0/90/180/270°)', default: false },
  { type: 'checkbox', key: 'auto_crop', label: 'Auto-crop dark borders and empty margins', default: false },
  { type: 'number', key: 'crop_margin_mm', label: 'Crop margin (mm)', min: 0, max: 50, step: 1, default: 5 },
  {
    type: 'select',
    key: 'perspective',
    label: 'Perspective correction',
    default: 'none',
    options: [
      { value: 'none', label: 'Off (flatbed scans)' },
      { value: 'auto', label: 'Auto: find the page in a photo and flatten it' },
    ],
  },
  {
    type: 'select',
    key: 'background',
    label: 'Background',
    default: 'none',
    options: [
      { value: 'none', label: 'Keep' },
      { value: 'whiten', label: 'Whiten paper' },
      { value: 'adaptive', label: 'Remove shadows and uneven lighting' },
    ],
  },
  {
    type: 'select',
    key: 'contrast',
    label: 'Contrast',
    default: 'auto',
    options: [
      { value: 'none', label: 'Unchanged' },
      { value: 'auto', label: 'Auto levels' },
      { value: 'strong', label: 'Strong (local contrast)' },
    ],
  },
  { type: 'number', key: 'despeckle', label: 'Despeckle (0-3)', min: 0, max: 3, step: 1, default: 1 },
  { type: 'number', key: 'sharpen', label: 'Sharpen (0-2)', min: 0, max: 2, step: 1, default: 0 },
  { type: 'checkbox', key: 'descreen', label: 'Descreen (remove halftone moiré from printed photos)', default: false },
  { type: 'checkbox', key: 'remove_punch_holes', label: 'Remove punch holes', default: false },
  { type: 'number', key: 'dpi', label: 'Resolution (dpi)', min: 72, max: 600, step: 1, help: 'Leave empty to keep the scan resolution.' },
  { type: 'number', key: 'quality', label: 'JPEG quality', min: 30, max: 95, step: 1, default: 80, help: 'Grayscale and colour output only.' },
]

export const TOOLS: ToolDef[] = [
  {
    id: 'enhance-scan',
    name: 'Enhance Scans',
    description: 'Straighten, crop, clean up and shrink scanned pages and phone photos, keeping any OCR text searchable.',
    category: 'optimize',
    icon: 'ScanLine',
    input: { kind: 'any', multiple: true },
    endpoint: '/api/scan/enhance',
    options: [
      { type: 'pages', key: 'pages', label: 'Pages', default: 'all', help: 'For PDFs; images are always processed.' },
      ...ENHANCE_OPTIONS,
      { type: 'checkbox', key: 'keep_text_layer', label: 'Keep the OCR text layer (moved with the page)', default: true },
      { type: 'checkbox', key: 'combine', label: 'Combine all inputs into one PDF', default: true },
      { type: 'checkbox', key: 'force', label: 'Also process pages that are not scans', default: false, help: 'Vector pages are rasterised.' },
      { type: 'password', key: 'password', label: 'PDF password', help: 'Only if the PDF is encrypted.' },
    ],
  },
  {
    id: 'append-scan',
    name: 'Add Scanned Pages',
    description: 'Insert scans or phone photos into an existing PDF, enhanced to match, at the end or after any page.',
    category: 'optimize',
    icon: 'FilePlus2',
    input: { kind: 'pdf' },
    endpoint: '/api/scan/append',
    options: [
      {
        type: 'select',
        key: 'position',
        label: 'Insert',
        default: 'end',
        options: [
          { value: 'end', label: 'At the end' },
          { value: 'start', label: 'At the start' },
          { value: 'after', label: 'After page…' },
        ],
      },
      { type: 'number', key: 'after_page', label: 'After page', min: 0, step: 1, help: 'Used with "After page…".' },
      { type: 'checkbox', key: 'enhance_scans', label: 'Enhance the scans', default: true },
      ...ENHANCE_OPTIONS.filter((o) => ['output_mode', 'deskew', 'auto_crop', 'perspective', 'background', 'contrast', 'despeckle'].includes(o.key)),
      { type: 'password', key: 'password', label: 'PDF password', help: 'Only if the PDF is encrypted.' },
    ],
  },
  {
    id: 'fix-ocr-text',
    name: 'Correct Recognized Text',
    description: 'Review suspicious OCR words on the page image and fix the hidden text layer that search and copy use.',
    category: 'optimize',
    icon: 'ScanText',
    input: { kind: 'pdf' },
    endpoint: '/api/scan/ocr-words',
    options: [
      {
        type: 'textarea',
        key: 'corrections',
        label: 'Corrections',
        placeholder: 'qu1ck => quick\nrn0dern => modern',
        help: 'One per line: wrong => right. Applied to every matching word of the OCR text layer.',
      },
      { type: 'pages', key: 'pages', label: 'Pages', default: 'all' },
      { type: 'checkbox', key: 'match_case', label: 'Match case', default: true },
      { type: 'password', key: 'password', label: 'PDF password', help: 'Only if the PDF is encrypted.' },
    ],
  },
  {
    id: 'ocr-quality',
    name: 'OCR Quality Report',
    description: 'Score how well each page was recognised and count the words that look like OCR mistakes.',
    category: 'optimize',
    icon: 'ScanEye',
    input: { kind: 'pdf' },
    endpoint: '/api/scan/ocr-quality',
    options: [
      { type: 'pages', key: 'pages', label: 'Pages', default: 'all' },
      {
        type: 'select',
        key: 'language',
        label: 'Dictionary',
        default: 'en',
        options: [
          { value: 'en', label: 'English' },
          { value: 'de', label: 'German' },
          { value: 'fr', label: 'French' },
          { value: 'es', label: 'Spanish' },
          { value: 'it', label: 'Italian' },
          { value: 'pt', label: 'Portuguese' },
          { value: 'nl', label: 'Dutch' },
          { value: 'ru', label: 'Russian' },
        ],
      },
      { type: 'password', key: 'password', label: 'PDF password', help: 'Only if the PDF is encrypted.' },
    ],
  },
]

export const TOOL_ORDER: string[] = ['enhance-scan', 'append-scan', 'fix-ocr-text', 'ocr-quality']
