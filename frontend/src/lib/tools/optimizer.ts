import type { ToolDef } from '../tools'

/**
 * Advanced PDF Optimizer (Acrobat's "PDF Optimizer" and "Audit space usage").
 *
 * The generic form drives the main use case: pick a preset, then override the most important settings.
 * API clients can send whole settings groups (images, fonts, transparency, discard_objects,
 * discard_user_data, clean_up) to `POST /api/optimizer/optimize`; `GET /api/optimizer/presets`
 * returns every preset with its resolved settings. Toggles here only switch an action on; leaving one
 * off keeps the preset's choice.
 */
export const TOOLS: ToolDef[] = [
  {
    id: 'space-audit',
    name: 'Audit Space Usage',
    description: 'See how many bytes images, fonts, content, annotations, tags, metadata and other objects take, plus the 20 largest objects.',
    category: 'optimize',
    icon: 'ChartPie',
    input: { kind: 'pdf' },
    endpoint: '/api/optimizer/audit',
    options: [{ type: 'password', key: 'password', label: 'Password (if protected)' }],
  },
  {
    id: 'pdf-optimizer',
    name: 'PDF Optimizer',
    description: 'Fine-tune image downsampling and compression, fonts, transparency and clean-up, and discard objects and user data you do not need.',
    category: 'optimize',
    icon: 'SlidersHorizontal',
    input: { kind: 'pdf' },
    endpoint: '/api/optimizer/optimize',
    options: [
      {
        type: 'select',
        key: 'preset',
        label: 'Preset',
        default: 'standard',
        options: [
          { value: 'standard', label: 'Standard (150 ppi, balanced)' },
          { value: 'mobile', label: 'Mobile (96 ppi, fast web view)' },
          { value: 'print', label: 'Print (300 ppi, high quality)' },
          { value: 'archive', label: 'Archive-safe (lossless, keeps tags)' },
          { value: 'minimum', label: 'Minimum size (72 ppi, strips extras)' },
        ],
        help: 'The starting point. The fields below override it only when you set them.',
      },
      {
        type: 'number',
        key: 'color_dpi',
        label: 'Image resolution (ppi)',
        min: 9,
        max: 2400,
        step: 1,
        help: 'Downsample colour and grayscale images above 1.5x this resolution. Leave empty to use the preset.',
      },
      {
        type: 'number',
        key: 'jpeg_quality',
        label: 'JPEG quality',
        min: 1,
        max: 100,
        step: 1,
        help: '1 to 100. Leave empty to use the preset.',
      },
      {
        type: 'select',
        key: 'color_compression',
        label: 'Image compression',
        default: '',
        options: [
          { value: '', label: 'Use preset' },
          { value: 'jpeg', label: 'JPEG (lossy, smallest for photos)' },
          { value: 'jpeg2000', label: 'JPEG 2000 (lossy, smoother)' },
          { value: 'flate', label: 'ZIP / Flate (lossless)' },
          { value: 'keep', label: 'Keep current encoding' },
        ],
      },
      {
        type: 'select',
        key: 'pdf_version',
        label: 'PDF version',
        default: '',
        options: [
          { value: '', label: 'Use preset (keep current)' },
          { value: 'keep', label: 'Keep current' },
          { value: '1.4', label: 'PDF 1.4 (Acrobat 5, widest compatibility)' },
          { value: '1.5', label: 'PDF 1.5 (object streams)' },
          { value: '1.6', label: 'PDF 1.6' },
          { value: '1.7', label: 'PDF 1.7 (ISO 32000-1)' },
          { value: '2.0', label: 'PDF 2.0 (ISO 32000-2)' },
        ],
      },
      { type: 'password', key: 'password', label: 'Password (if protected)' },
      { type: 'checkbox', key: 'no_downsampling', label: 'Never downsample images', default: false },
      { type: 'checkbox', key: 'discard_comments', label: 'Discard comments and markups', default: false },
      { type: 'checkbox', key: 'remove_metadata', label: 'Remove metadata (XMP and document info)', default: false },
      {
        type: 'checkbox',
        key: 'flatten_transparency',
        label: 'Flatten transparency',
        default: false,
        help: 'Rasterises only pages that use transparency; their text stays searchable.',
      },
      { type: 'checkbox', key: 'linearize', label: 'Fast web view (linearize)', default: false },
    ],
  },
]

export const TOOL_ORDER: string[] = ['pdf-optimizer', 'space-audit']
