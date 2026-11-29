/**
 * Legal production tools: Bates numbering across document sets, stamp removal and Bates search.
 * Backend: backend/app/tools/legal.py (/api/legal/*).
 */
import type { OptionField, ToolDef } from '../tools'

const POSITION: OptionField = {
  type: 'select',
  key: 'position',
  label: 'Position',
  default: 'bottom-right',
  options: [
    { value: 'bottom-right', label: 'Bottom right' },
    { value: 'bottom-center', label: 'Bottom center' },
    { value: 'bottom-left', label: 'Bottom left' },
    { value: 'top-right', label: 'Top right' },
    { value: 'top-center', label: 'Top center' },
    { value: 'top-left', label: 'Top left' },
  ],
}

export const TOOLS: ToolDef[] = [
  {
    id: 'bates-numbering',
    name: 'Bates Numbering',
    description: 'Stamp sequential Bates numbers, exhibit letters or "Page x of y" across a whole set of PDFs, as searchable text.',
    category: 'production',
    icon: 'Stamp',
    input: { kind: 'pdf', multiple: true },
    endpoint: '/api/legal/bates',
    options: [
      {
        type: 'select',
        key: 'style',
        label: 'Numbering style',
        default: 'bates',
        options: [
          { value: 'bates', label: 'Bates (prefix + padded number)' },
          { value: 'page-of-total', label: 'Page x of y (per document)' },
          { value: 'exhibit', label: 'Exhibit letters A, B, … AA (one per document)' },
        ],
        help: 'Bates numbers run continuously across the files in the order shown above.',
      },
      { type: 'text', key: 'prefix', label: 'Prefix', placeholder: 'ABC', help: 'e.g. "ABC" or "Exhibit ". Left of the number or letter.' },
      { type: 'text', key: 'suffix', label: 'Suffix', placeholder: '-CONF' },
      { type: 'number', key: 'start', label: 'Start at', min: 0, step: 1, default: 1, help: 'First number of this set (or 1 = A for exhibits).' },
      { type: 'number', key: 'digits', label: 'Digits (zero padding)', min: 1, max: 12, step: 1, default: 6, help: '6 → ABC000001' },
      POSITION,
      { type: 'number', key: 'margin_pt', label: 'Margin (pt)', min: 0, max: 400, step: 1, default: 36 },
      {
        type: 'select',
        key: 'font',
        label: 'Font',
        default: 'helv',
        options: [
          { value: 'helv', label: 'Helvetica' },
          { value: 'tiro', label: 'Times' },
          { value: 'cour', label: 'Courier' },
        ],
      },
      { type: 'number', key: 'font_size', label: 'Font size', min: 4, max: 72, step: 0.5, default: 10 },
      { type: 'color', key: 'color', label: 'Colour', default: '#000000' },
      { type: 'pages', key: 'pages', label: 'Pages to stamp (per file)', default: 'all' },
      { type: 'number', key: 'skip_first_pages', label: 'Skip first pages of each file', min: 0, step: 1, default: 0, help: 'Cover or slip sheets that get no number.' },
      { type: 'text', key: 'extra_text', label: 'Extra text', placeholder: 'CONFIDENTIAL', help: 'Printed after the number on the same line.' },
      { type: 'checkbox', key: 'date', label: 'Append today’s date', default: false },
      { type: 'text', key: 'date_format', label: 'Date format', placeholder: '%Y-%m-%d', help: 'strftime codes, e.g. %d %B %Y. Used when the date is appended.' },
      { type: 'checkbox', key: 'also_rename', label: 'Rename outputs to their Bates range', default: false, help: 'Outputs become <prefix><first>-<last>.pdf' },
    ],
  },
  {
    id: 'bates-remove',
    name: 'Remove Bates Stamps',
    description: 'Delete Bates numbers that AM PDF Editor added, leaving all other text, images and graphics untouched.',
    category: 'production',
    icon: 'Eraser',
    input: { kind: 'pdf', multiple: true },
    endpoint: '/api/legal/bates/remove',
    options: [
      {
        type: 'checkbox',
        key: 'latest_only',
        label: 'Only the most recent stamp',
        default: false,
        help: 'When a file was stamped more than once, remove just the last run and keep the earlier ones.',
      },
      { type: 'text', key: 'prefix', label: 'Prefix (fallback)', placeholder: 'ABC', help: 'Only needed when a file carries no AM PDF Editor Bates record.' },
      { type: 'number', key: 'digits', label: 'Digits (fallback)', min: 1, max: 12, step: 1 },
      { type: 'text', key: 'suffix', label: 'Suffix (fallback)' },
      {
        type: 'select',
        key: 'position',
        label: 'Position',
        default: 'auto',
        options: [{ value: 'auto', label: 'Auto (recorded)' }, ...POSITION.type === 'select' ? POSITION.options : []],
      },
    ],
  },
  {
    id: 'bates-search',
    name: 'Bates Search',
    description: 'Find which file and page carries which Bates number, by prefix, number range or regular expression.',
    category: 'production',
    icon: 'ScanSearch',
    input: { kind: 'pdf', multiple: true },
    endpoint: '/api/legal/bates/search',
    options: [
      { type: 'text', key: 'prefix', label: 'Prefix', placeholder: 'ABC', help: 'Leave empty to use the prefix AM PDF Editor recorded in each file.' },
      { type: 'text', key: 'suffix', label: 'Suffix' },
      { type: 'number', key: 'digits', label: 'Minimum digits', min: 1, max: 12, step: 1 },
      { type: 'number', key: 'number_from', label: 'Number from', min: 0, step: 1 },
      { type: 'number', key: 'number_to', label: 'Number to', min: 0, step: 1 },
      { type: 'text', key: 'pattern', label: 'Regular expression', placeholder: 'ABC(\\d{6})', help: 'Overrides prefix/digits. Group 1 is read as the number.' },
      { type: 'pages', key: 'pages', label: 'Pages to scan', default: 'all' },
    ],
  },
]

export const TOOL_ORDER: string[] = ['bates-numbering', 'bates-remove', 'bates-search']
