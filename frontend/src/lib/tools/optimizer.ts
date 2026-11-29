import type { ToolDef } from '../tools'

/**
 * Advanced PDF Optimizer (Acrobat's "PDF Optimizer" and "Audit space usage").
 *
 * The PDF Optimizer card opens the full Acrobat-style page (pages/plugins/optimizer.tsx, also at
 * /optimizer): Images, Fonts, Transparency, Discard objects, Discard user data and Clean up panels,
 * saved custom settings and the space audit. The options below are the flat quick keys the backend
 * also accepts, so the Action Wizard can run the optimizer as a step; `preset` may be a built-in id or
 * `custom:<id>` of saved settings. API clients can send whole settings groups (images, fonts,
 * transparency, discard_objects, discard_user_data, clean_up) to `POST /api/optimizer/optimize`;
 * `GET /api/optimizer/presets` returns every preset with its resolved settings. Toggles here only
 * switch an action on; leaving one off keeps the preset's choice.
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
        help: 'The starting point. The fields below override it only when you set them. Saved settings can be used as custom:<id>.',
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
        key: 'gray_compression',
        label: 'Greyscale image compression',
        default: '',
        options: [
          { value: '', label: 'Same as colour images' },
          { value: 'jpeg', label: 'JPEG' },
          { value: 'jpeg2000', label: 'JPEG 2000' },
          { value: 'flate', label: 'ZIP / Flate (lossless)' },
          { value: 'keep', label: 'Keep current encoding' },
        ],
      },
      {
        type: 'select',
        key: 'mono_compression',
        label: 'Monochrome image compression',
        default: '',
        options: [
          { value: '', label: 'Use preset' },
          { value: 'ccitt', label: 'CCITT Group 4' },
          { value: 'jbig2', label: 'JBIG2 (CCITT when jbig2enc is not installed)' },
          { value: 'flate', label: 'ZIP / Flate' },
          { value: 'keep', label: 'Keep current encoding' },
        ],
      },
      {
        type: 'select',
        key: 'downsample_method',
        label: 'Downsampling method',
        default: '',
        options: [
          { value: '', label: 'Use preset' },
          { value: 'bicubic', label: 'Bicubic (smoothest)' },
          { value: 'average', label: 'Average' },
          { value: 'subsample', label: 'Subsampling (fastest)' },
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
      {
        type: 'select',
        key: 'flatten_preset',
        label: 'Transparency flattener resolution',
        default: '',
        options: [
          { value: '', label: 'Use preset (high)' },
          { value: 'low', label: 'Low resolution' },
          { value: 'medium', label: 'Medium resolution' },
          { value: 'high', label: 'High resolution' },
        ],
        help: 'Only used when "Flatten transparency" is on.',
      },
      {
        type: 'text',
        key: 'unembed_fonts',
        label: 'Unembed fonts',
        placeholder: 'Arial, Helvetica',
        help: 'Comma-separated font names. Composite, symbolic and custom-encoded fonts stay embedded.',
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
        help: 'Rasterises only the areas that use transparency; vector art and text elsewhere stay live.',
      },
      { type: 'checkbox', key: 'jbig2_symbol_mode', label: 'JBIG2 symbol mode (smaller, lossy)', default: false },
      { type: 'checkbox', key: 'unembed_standard14', label: 'Unembed standard fonts', default: false },
      { type: 'checkbox', key: 'linearize', label: 'Fast web view (linearize)', default: false },
    ],
  },
]

export const TOOL_ORDER: string[] = ['pdf-optimizer', 'space-audit']
