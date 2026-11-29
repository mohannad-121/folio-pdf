import type { ToolDef } from '../tools'

/**
 * Stamp library (Acrobat's Stamp tool).
 *  - stamp-library: /tools/stamp-library is a visual page (pages/plugins/stamps.tsx): pick stamps by
 *    category, click to place, drag to adjust, manage identity / custom stamps / categories. The
 *    options below document the same POST /api/stamps/apply body for API users and search.
 *  - POST /api/stamps/custom  turn an image or a PDF page into a reusable custom stamp
 *  - POST /api/stamps/flatten turn Stamp comments into permanent page content
 */

const STANDARD = [
  'Approved',
  'Not Approved',
  'Draft',
  'Final',
  'Completed',
  'Confidential',
  'For Comment',
  'For Public Release',
  'Not For Public Release',
  'Information Only',
  'Preliminary Results',
  'Void',
  'Experimental',
  'Expired',
  'Departmental',
  'Received',
  'Reviewed',
  'Revised',
  'Sign Here',
  'Witness',
  'Initial Here',
  'Top Secret',
  'Urgent',
  'Copy',
  'Original',
  'Paid',
  'Faxed',
  'Scanned',
]
const DYNAMIC = ['Approved', 'Received', 'Reviewed', 'Revised', 'Confidential']
const SIGN_HERE = ['Sign Here', 'Initial Here', 'Witness', 'Accepted', 'Rejected']

const slug = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '')

const STAMP_OPTIONS: { value: string; label: string }[] = [
  ...DYNAMIC.map((l) => ({ value: `dyn-${slug(l)}`, label: `Dynamic: ${l} (name, date, time)` })),
  ...STANDARD.map((l) => ({ value: `std-${slug(l)}`, label: `Standard: ${l}` })),
  ...SIGN_HERE.flatMap((l) => [
    { value: `sh-${slug(l)}-right`, label: `Sign Here: ${l} (arrow right)` },
    { value: `sh-${slug(l)}-left`, label: `Sign Here: ${l} (arrow left)` },
  ]),
]

export const TOOLS: ToolDef[] = [
  {
    id: 'stamp-library',
    name: 'Stamp PDF',
    description: 'Add Approved, Confidential, Sign Here, dynamic name-and-date or your own custom stamps to pages.',
    category: 'forms-sign',
    icon: 'Stamp',
    input: { kind: 'pdf' },
    endpoint: '/api/stamps/apply',
    options: [
      { type: 'select', key: 'stamp_id', label: 'Stamp', default: 'dyn-approved', options: STAMP_OPTIONS },
      {
        type: 'text',
        key: 'custom_stamp_id',
        label: 'Custom stamp',
        placeholder: 'Name of your stamp, e.g. Company seal',
        help: 'Optional: the name (or Category/Name, or ID) of one of your custom stamps. Overrides the stamp above.',
      },
      { type: 'pages', key: 'pages', label: 'Pages', default: '1', help: 'For example 1, 1-3, last or all.' },
      {
        type: 'select',
        key: 'position',
        label: 'Position',
        default: 'top-right',
        options: [
          { value: 'top-left', label: 'Top left' },
          { value: 'top-center', label: 'Top center' },
          { value: 'top-right', label: 'Top right' },
          { value: 'middle-left', label: 'Middle left' },
          { value: 'center', label: 'Center' },
          { value: 'middle-right', label: 'Middle right' },
          { value: 'bottom-left', label: 'Bottom left' },
          { value: 'bottom-center', label: 'Bottom center' },
          { value: 'bottom-right', label: 'Bottom right' },
          { value: 'custom', label: 'Custom (X / Y below)' },
        ],
      },
      { type: 'number', key: 'x', label: 'X (pt from left)', min: 0, help: 'Custom position only.' },
      { type: 'number', key: 'y', label: 'Y (pt from top)', min: 0, help: 'Custom position only.' },
      { type: 'number', key: 'margin_pt', label: 'Margin (pt)', min: 0, max: 500, default: 36 },
      { type: 'number', key: 'width_pt', label: 'Width (pt)', min: 10, max: 2000, step: 1, help: 'Leave empty for the natural size; height follows the aspect ratio.' },
      { type: 'number', key: 'rotation_deg', label: 'Rotation (degrees)', min: -360, max: 360, step: 1, help: 'Counter-clockwise. Leave empty for the stamp default.' },
      { type: 'number', key: 'opacity', label: 'Opacity', min: 0.05, max: 1, step: 0.05, default: 1 },
      {
        type: 'checkbox',
        key: 'as_annotation',
        label: 'Keep as a comment (movable Stamp annotation)',
        default: true,
        help: 'Untick to burn the stamp permanently into the page.',
      },
      { type: 'text', key: 'name', label: 'Name (dynamic stamps)', placeholder: 'Defaults to your saved stamp identity' },
      { type: 'text', key: 'title', label: 'Title (dynamic stamps)' },
      { type: 'text', key: 'organization', label: 'Organization (dynamic stamps)' },
      { type: 'checkbox', key: 'remember_identity', label: 'Remember name, title and organization for next time', default: false },
      {
        type: 'select',
        key: 'date_format',
        label: 'Date format',
        default: '%b %d, %Y',
        options: [
          { value: '%b %d, %Y', label: 'Nov 28, 2026' },
          { value: '%d %b %Y', label: '28 Nov 2026' },
          { value: '%Y-%m-%d', label: '2026-11-28' },
          { value: '%m/%d/%Y', label: '11/28/2026' },
          { value: '%d/%m/%Y', label: '28/11/2026' },
          { value: '%d.%m.%Y', label: '28.11.2026' },
          { value: '%A, %B %d, %Y', label: 'Saturday, November 28, 2026' },
        ],
      },
      {
        type: 'select',
        key: 'time_format',
        label: 'Time format',
        default: '%I:%M %p',
        options: [
          { value: '%I:%M %p', label: '02:35 PM' },
          { value: '%H:%M', label: '14:35' },
          { value: '%H:%M:%S', label: '14:35:08' },
          { value: '%H:%M %Z', label: '14:35 UTC (with zone)' },
        ],
      },
      { type: 'text', key: 'timezone', label: 'Time zone', placeholder: 'Server time; e.g. Europe/Berlin, UTC, +03:00' },
      { type: 'text', key: 'author', label: 'Comment author', placeholder: 'Defaults to the name above' },
      { type: 'textarea', key: 'note', label: 'Comment text', placeholder: 'Optional note shown when the stamp is opened' },
      { type: 'password', key: 'password', label: 'PDF password', help: 'Only if the PDF is password protected.' },
    ],
  },
  {
    id: 'stamp-custom',
    name: 'Create Custom Stamp',
    description: 'Turn a logo, scanned seal or PDF page into a reusable stamp in your stamp library.',
    category: 'forms-sign',
    icon: 'ImagePlus',
    input: { kind: 'any' },
    endpoint: '/api/stamps/custom',
    options: [
      { type: 'text', key: 'name', label: 'Stamp name', placeholder: 'Company seal', default: 'My stamp' },
      { type: 'text', key: 'category', label: 'Category', default: 'Custom', help: 'Created if it does not exist yet.' },
      { type: 'number', key: 'page', label: 'PDF page', min: 1, default: 1, help: 'For a PDF: the page to use.' },
      { type: 'checkbox', key: 'trim', label: 'Trim empty margins', default: true },
      {
        type: 'checkbox',
        key: 'remove_white_background',
        label: 'Make white background transparent',
        default: false,
        help: 'Useful for scanned seals and signatures.',
      },
      { type: 'checkbox', key: 'keep_aspect', label: 'Keep aspect ratio when stamping', default: true },
      { type: 'password', key: 'password', label: 'PDF password', help: 'Only if the PDF is password protected.' },
    ],
  },
  {
    id: 'stamp-flatten',
    name: 'Flatten Stamps',
    description: 'Make Stamp comments a permanent part of the page so they can no longer be moved or deleted.',
    category: 'forms-sign',
    icon: 'Layers2',
    input: { kind: 'pdf' },
    endpoint: '/api/stamps/flatten',
    options: [
      { type: 'pages', key: 'pages', label: 'Pages', default: 'all' },
      { type: 'text', key: 'xrefs', label: 'Only these stamps', placeholder: 'e.g. 12, 15', help: 'Optional annotation object numbers; empty flattens every stamp.' },
      { type: 'password', key: 'password', label: 'PDF password', help: 'Only if the PDF is password protected.' },
    ],
  },
]

export const TOOL_ORDER: string[] = ['stamp-library', 'stamp-custom', 'stamp-flatten']
