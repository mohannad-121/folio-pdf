import type { OptionField, ToolDef } from '../tools'

/**
 * Preflight (print production checks). The generic tool form drives every endpoint under
 * /api/preflight; saved custom profiles are built on the Preflight profiles page
 * (pages/plugins/preflight/ProfilesPage.tsx) and picked here by name.
 */

const PROFILES = [
  { value: 'digital-print', label: 'Digital printing (RGB ok)' },
  { value: 'sheetfed-offset', label: 'Sheetfed offset CMYK' },
  { value: 'web-screen', label: 'Web / screen' },
  { value: 'pdfa-2b', label: 'PDF/A-2b readiness' },
  { value: 'pdfx-1a', label: 'PDF/X-1a readiness' },
  { value: 'pdfx-4', label: 'PDF/X-4 readiness' },
  { value: 'pdfua', label: 'PDF/UA basics' },
  { value: 'magazine-ads', label: 'Magazine ads' },
  { value: 'newspaper-ads', label: 'Newspaper ads' },
  { value: 'large-format', label: 'Large format' },
  { value: 'custom', label: 'Custom (every check)' },
]

const PROFILE_FIELDS: OptionField[] = [
  {
    type: 'select',
    key: 'profile_id',
    label: 'Profile',
    default: 'digital-print',
    options: PROFILES,
    help: 'The set of checks, limits and severities to apply.',
  },
  {
    type: 'text',
    key: 'profile_name',
    label: 'Saved profile',
    placeholder: 'Name of one of your saved profiles',
    help: 'Optional. Uses your saved custom profile instead of the one above.',
  },
  { type: 'pages', key: 'pages', label: 'Pages', default: 'all', help: 'Page-level checks only look at these pages.' },
  {
    type: 'textarea',
    key: 'checks',
    label: 'Custom checks (JSON)',
    placeholder: '[{"check": "hairlines", "severity": "error", "params": {"min_width_pt": 0.3}}]',
    help: 'Optional. A list of checks to run instead of a profile; GET /api/preflight/checks lists every check and its parameters.',
  },
  { type: 'password', key: 'password', label: 'PDF password', help: 'Only needed for password-protected files.' },
]

export const TOOLS: ToolDef[] = [
  {
    id: 'preflight',
    name: 'Preflight',
    description: 'Check a PDF against a print, PDF/A, PDF/X or accessibility profile: fonts, images, colour, ink, boxes and more.',
    category: 'production',
    icon: 'ClipboardCheck',
    input: { kind: 'pdf' },
    endpoint: '/api/preflight/run',
    options: PROFILE_FIELDS,
  },
  {
    id: 'preflight-fix',
    name: 'Preflight fixups',
    description: 'Fix common preflight problems in one pass, then re-check the result.',
    category: 'production',
    icon: 'Wrench',
    input: { kind: 'pdf' },
    endpoint: '/api/preflight/fix',
    options: [
      { type: 'checkbox', key: 'fix_hairlines', label: 'Thicken hairlines', default: false },
      { type: 'number', key: 'hairline_min_width_pt', label: 'Minimum line width (pt)', min: 0.05, max: 2, step: 0.05, default: 0.25 },
      { type: 'checkbox', key: 'remove_javascript', label: 'Remove JavaScript', default: false },
      { type: 'checkbox', key: 'remove_annotations', label: 'Remove comments and markup', default: false },
      { type: 'checkbox', key: 'keep_links', label: 'Keep links when removing annotations', default: true },
      { type: 'checkbox', key: 'flatten_form_fields', label: 'Flatten form fields', default: false },
      { type: 'checkbox', key: 'set_trim_from_crop', label: 'Set missing TrimBox from CropBox', default: false },
      { type: 'checkbox', key: 'set_bleed_from_trim', label: 'Set BleedBox from TrimBox', default: false },
      { type: 'number', key: 'bleed_mm', label: 'Bleed (mm)', min: 0, max: 25, step: 0.5, default: 3 },
      {
        type: 'select',
        key: 'set_output_intent',
        label: 'Output intent',
        default: '',
        options: [
          { value: '', label: 'Leave unchanged' },
          { value: 'sRGB', label: 'sRGB IEC61966-2.1' },
          { value: 'FOGRA39', label: 'Coated FOGRA39 (needs FOLIO_ICC_FOGRA39)' },
        ],
      },
      {
        type: 'select',
        key: 'output_intent_subtype',
        label: 'Output intent type',
        default: '',
        options: [
          { value: '', label: 'Automatic (PDF/A for sRGB, PDF/X for CMYK)' },
          { value: 'GTS_PDFA1', label: 'PDF/A (GTS_PDFA1)' },
          { value: 'GTS_PDFX', label: 'PDF/X (GTS_PDFX)' },
        ],
      },
      {
        type: 'select',
        key: 'set_pdf_version',
        label: 'PDF version',
        default: '',
        options: [
          { value: '', label: 'Leave unchanged' },
          { value: '1.3', label: 'PDF 1.3' },
          { value: '1.4', label: 'PDF 1.4' },
          { value: '1.5', label: 'PDF 1.5' },
          { value: '1.6', label: 'PDF 1.6' },
          { value: '1.7', label: 'PDF 1.7' },
          { value: '2.0', label: 'PDF 2.0' },
        ],
      },
      { type: 'text', key: 'set_language', label: 'Document language', placeholder: 'e.g. en-US', help: 'Leave empty to keep the current language.' },
      { type: 'checkbox', key: 'set_document_title_from_filename', label: 'Set document title from file name', default: false },
      { type: 'checkbox', key: 'remove_hidden_layers_content', label: 'Delete hidden layers and their content', default: false },
      { type: 'checkbox', key: 'embed_fonts', label: 'Embed missing fonts (needs Ghostscript)', default: false },
      { type: 'pages', key: 'pages', label: 'Pages', default: 'all', help: 'Page-level fixups only change these pages.' },
      {
        type: 'select',
        key: 'profile_id',
        label: 'Re-check with',
        default: '',
        options: [{ value: '', label: 'Checks for the chosen fixups' }, ...PROFILES],
      },
      { type: 'password', key: 'password', label: 'PDF password', help: 'Only needed for password-protected files.' },
    ],
  },
  {
    id: 'fix-hairlines',
    name: 'Fix hairlines',
    description: 'Thicken lines that are too thin to print, including zero-width lines, without touching anything else.',
    category: 'production',
    icon: 'PenLine',
    input: { kind: 'pdf' },
    endpoint: '/api/preflight/fix-hairlines',
    options: [
      {
        type: 'number',
        key: 'min_width_pt',
        label: 'Minimum line width (pt)',
        min: 0.05,
        max: 2,
        step: 0.05,
        default: 0.25,
        help: 'Every stroke thinner than this on paper is raised to it, in page content, forms, patterns and annotations.',
      },
      { type: 'pages', key: 'pages', label: 'Pages', default: 'all' },
      { type: 'password', key: 'password', label: 'PDF password', help: 'Only needed for password-protected files.' },
    ],
  },
  {
    id: 'convert-colors',
    name: 'Convert colors',
    description: 'Convert a PDF to grayscale, CMYK or RGB, keeping pure black text and lines on the black plate.',
    category: 'production',
    icon: 'SwatchBook',
    input: { kind: 'pdf' },
    endpoint: '/api/preflight/convert-colors',
    options: [
      {
        type: 'select',
        key: 'target',
        label: 'Convert to',
        default: 'gray',
        options: [
          { value: 'gray', label: 'Grayscale' },
          { value: 'cmyk', label: 'CMYK' },
          { value: 'rgb', label: 'RGB' },
        ],
      },
      {
        type: 'select',
        key: 'method',
        label: 'Method',
        default: 'auto',
        options: [
          { value: 'auto', label: 'Automatic (Ghostscript when installed)' },
          { value: 'ghostscript', label: 'Ghostscript (keeps vectors and text)' },
          { value: 'rasterize', label: 'Rasterize (searchable text layer kept)' },
        ],
        help: 'Without Ghostscript, pages are rendered as images in the target colour space.',
      },
      { type: 'number', key: 'dpi', label: 'Raster resolution (dpi)', min: 50, max: 600, step: 25, default: 200, help: 'Rasterize method only.' },
      { type: 'checkbox', key: 'preserve_black', label: 'Keep pure black on the black plate (CMYK)', default: true },
      {
        type: 'checkbox',
        key: 'flatten_annotations',
        label: 'Flatten annotations',
        default: false,
        help: 'Rasterize method only: comments and form fields are converted into the page too (links stay clickable).',
      },
      { type: 'pages', key: 'pages', label: 'Pages', default: 'all' },
      { type: 'password', key: 'password', label: 'PDF password', help: 'Only needed for password-protected files.' },
    ],
  },
  {
    id: 'preflight-report',
    name: 'Preflight report',
    description: 'Create a PDF report of a preflight run: summary table and every finding with its page.',
    category: 'production',
    icon: 'FileChartColumn',
    input: { kind: 'pdf' },
    endpoint: '/api/preflight/report',
    options: PROFILE_FIELDS,
  },
  {
    // the page at /tools/preflight-profiles (pages/plugins/preflight.tsx) replaces the generic form
    id: 'preflight-profiles',
    name: 'Preflight profiles',
    description: 'Build and save your own preflight profiles: pick checks, set limits and choose what counts as an error.',
    category: 'production',
    icon: 'ListChecks',
    input: { kind: 'pdf' },
    endpoint: '/api/preflight/profiles',
    options: [],
  },
]

export const TOOL_ORDER: string[] = ['preflight', 'preflight-fix', 'fix-hairlines', 'convert-colors', 'preflight-report', 'preflight-profiles']
