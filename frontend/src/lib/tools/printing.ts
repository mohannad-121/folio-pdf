import type { OptionField, ToolDef } from '../tools'

/**
 * Advanced printing & output preparation (Acrobat's print dialog, as print-ready PDFs).
 * Backend: /api/printing. Read-only helpers for API clients and the viewer:
 * GET /api/printing/info/:id (page sizes, suggested paper, sheet counts) and
 * GET /api/printing/presets/:id (current viewer print presets).
 */

const PAPER: OptionField = {
  type: 'select',
  key: 'paper',
  label: 'Paper size',
  default: 'A4',
  options: [
    { value: 'A4', label: 'A4 (210 x 297 mm)' },
    { value: 'Letter', label: 'US Letter (8.5 x 11 in)' },
    { value: 'Legal', label: 'US Legal (8.5 x 14 in)' },
    { value: 'A3', label: 'A3 (297 x 420 mm)' },
    { value: 'A5', label: 'A5 (148 x 210 mm)' },
    { value: 'Tabloid', label: 'Tabloid (11 x 17 in)' },
    { value: 'custom', label: 'Custom size' },
  ],
}

const CUSTOM_SIZE: OptionField[] = [
  { type: 'number', key: 'w_mm', label: 'Custom width (mm)', min: 10, max: 5000, step: 0.5, help: 'Only used with a custom paper size.' },
  { type: 'number', key: 'h_mm', label: 'Custom height (mm)', min: 10, max: 5000, step: 0.5, help: 'Only used with a custom paper size.' },
]

const ORIENTATION: OptionField = {
  type: 'select',
  key: 'orientation',
  label: 'Orientation',
  default: 'auto',
  options: [
    { value: 'auto', label: 'Auto (match each page)' },
    { value: 'portrait', label: 'Portrait' },
    { value: 'landscape', label: 'Landscape' },
  ],
}

export const TOOLS: ToolDef[] = [
  {
    id: 'print-prep',
    name: 'Print Preparation',
    description:
      'Make a print-ready PDF: fit pages to any paper, choose duplex or manual duplex, copies, comments, layers, grayscale and crop marks.',
    category: 'production',
    icon: 'Printer',
    input: { kind: 'pdf' },
    endpoint: '/api/printing/prepare',
    options: [
      {
        type: 'text',
        key: 'pages',
        label: 'Pages',
        default: 'all',
        placeholder: 'all, 1-3, odd, even, bookmarks:Chapter',
        help: 'Page ranges, odd or even, or bookmarks:<title pattern> to print whole bookmarked sections.',
      },
      PAPER,
      ...CUSTOM_SIZE,
      ORIENTATION,
      {
        type: 'select',
        key: 'scaling',
        label: 'Page sizing',
        default: 'fit',
        options: [
          { value: 'fit', label: 'Fit to paper' },
          { value: 'actual', label: 'Actual size (100 %)' },
          { value: 'shrink-oversized', label: 'Shrink oversized pages' },
          { value: 'custom', label: 'Custom scale' },
        ],
      },
      { type: 'number', key: 'percent', label: 'Custom scale (%)', min: 1, max: 1000, step: 1, default: 100, help: 'Used with "Custom scale".' },
      { type: 'number', key: 'margin_mm', label: 'Margin (mm)', min: 0, max: 100, step: 1, default: 0, help: 'Unprintable border to keep clear when fitting.' },
      {
        type: 'select',
        key: 'duplex',
        label: 'Two-sided printing',
        default: 'none',
        options: [
          { value: 'none', label: 'One-sided' },
          { value: 'long-edge', label: 'Two-sided, flip on long edge' },
          { value: 'short-edge', label: 'Two-sided, flip on short edge' },
          { value: 'manual-front', label: 'Manual duplex: front sides (pass 1)' },
          { value: 'manual-back', label: 'Manual duplex: back sides (pass 2)' },
        ],
        help: 'Manual duplex prints odd pages first, then the even pages ordered so you can reinsert the stack.',
      },
      {
        type: 'select',
        key: 'manual_flip',
        label: 'Manual duplex flip',
        default: 'long-edge',
        options: [
          { value: 'long-edge', label: 'Flip on long edge' },
          { value: 'short-edge', label: 'Flip on short edge (rotate backs)' },
        ],
      },
      { type: 'number', key: 'copies_collated', label: 'Copies (collated)', min: 1, max: 100, step: 1, default: 1 },
      {
        type: 'select',
        key: 'pages_per_sheet',
        label: 'Pages per sheet',
        default: '1',
        options: ['1', '2', '4', '6', '9', '16'].map((v) => ({ value: v, label: v === '1' ? '1 (no n-up)' : `${v} pages per sheet` })),
        help: 'Prints several pages on each sheet, like the "Multiple" page sizing in Acrobat.',
      },
      {
        type: 'select',
        key: 'nup_order',
        label: 'Page order (several per sheet)',
        default: 'horizontal',
        options: [
          { value: 'horizontal', label: 'Horizontal' },
          { value: 'horizontal-reversed', label: 'Horizontal reversed' },
          { value: 'vertical', label: 'Vertical' },
          { value: 'vertical-reversed', label: 'Vertical reversed' },
        ],
      },
      { type: 'checkbox', key: 'nup_borders', label: 'Print page borders (several per sheet)', default: false },
      {
        type: 'select',
        key: 'print_comments',
        label: 'Comments and forms',
        default: 'document-and-markups',
        options: [
          { value: 'document-and-markups', label: 'Document and markups' },
          { value: 'document', label: 'Document (page content and form fields)' },
          { value: 'document-and-stamps', label: 'Document and stamps' },
          { value: 'summary', label: 'Document, markups and comment summary' },
          { value: 'none', label: 'Page content only' },
        ],
      },
      {
        type: 'select',
        key: 'layers',
        label: 'Layers',
        default: 'print-visibility',
        options: [
          { value: 'print-visibility', label: 'Print as the layers request' },
          { value: 'current', label: 'As currently visible' },
          { value: 'all', label: 'All layers' },
        ],
      },
      {
        type: 'select',
        key: 'include_form_fields',
        label: 'Form fields',
        default: 'as-displayed',
        options: [
          { value: 'as-displayed', label: 'Print as displayed' },
          { value: 'none', label: 'Do not print form fields' },
        ],
      },
      {
        type: 'number',
        key: 'print_as_image_dpi',
        label: 'Print as image (dpi)',
        min: 36,
        max: 600,
        step: 1,
        help: 'Leave empty to keep vector output. Set a resolution to rasterise every page (for printers that fail on complex files).',
      },
      { type: 'text', key: 'paper_tray_note', label: 'Paper / tray note', placeholder: 'e.g. Tray 2, 120 gsm letterhead', help: 'Stored in the file and shown in the result.' },
      { type: 'checkbox', key: 'center', label: 'Centre on the paper', default: true },
      { type: 'checkbox', key: 'auto_rotate', label: 'Auto-rotate pages to fit the paper', default: true },
      { type: 'checkbox', key: 'reverse_order', label: 'Reverse page order', default: false },
      { type: 'checkbox', key: 'manual_reverse_back', label: 'Manual duplex: reverse back sides', default: true },
      { type: 'checkbox', key: 'grayscale', label: 'Print in grayscale', default: false },
      { type: 'checkbox', key: 'crop_marks', label: 'Add crop marks', default: false },
    ],
  },
  {
    id: 'poster-print',
    name: 'Poster Print',
    description: 'Enlarge pages into a poster tiled across several sheets, with overlap, cut marks and tile labels.',
    category: 'production',
    icon: 'LayoutGrid',
    input: { kind: 'pdf' },
    endpoint: '/api/printing/poster',
    options: [
      { type: 'pages', key: 'pages', label: 'Pages', default: 'all' },
      { type: 'number', key: 'tile_scale', label: 'Poster scale (%)', min: 10, max: 2000, step: 5, default: 200 },
      {
        type: 'number',
        key: 'target_width_mm',
        label: 'Or poster width (mm)',
        min: 10,
        max: 20000,
        step: 1,
        help: 'Overrides the scale when set.',
      },
      PAPER,
      ...CUSTOM_SIZE,
      ORIENTATION,
      { type: 'number', key: 'overlap_mm', label: 'Tile overlap (mm)', min: 0, max: 100, step: 1, default: 10 },
      { type: 'number', key: 'margin_mm', label: 'Sheet margin (mm)', min: 0, max: 50, step: 1, default: 10, help: 'Unprinted border that holds the marks and labels.' },
      { type: 'checkbox', key: 'cut_marks', label: 'Cut marks', default: true },
      { type: 'checkbox', key: 'labels', label: 'Tile labels', default: true },
    ],
  },
  {
    id: 'print-with-comments',
    name: 'Print with Comments',
    description: 'Print pages together with their comments, flattened inline or as a numbered list beside each page.',
    category: 'production',
    icon: 'MessageSquareText',
    input: { kind: 'pdf' },
    endpoint: '/api/printing/with-comments',
    options: [
      {
        type: 'select',
        key: 'layout',
        label: 'Layout',
        default: 'sidebar',
        options: [
          { value: 'sidebar', label: 'Page with numbered comment column' },
          { value: 'inline-flattened', label: 'Comments flattened onto the page' },
        ],
      },
      { type: 'pages', key: 'pages', label: 'Pages', default: 'all' },
      { type: 'number', key: 'font_size', label: 'Comment font size', min: 5, max: 14, step: 0.5, default: 8 },
      { type: 'checkbox', key: 'connector_lines', label: 'Connector lines', default: true },
      { type: 'checkbox', key: 'include_pages_without_comments', label: 'Include pages without comments', default: true },
    ],
  },
  {
    id: 'separations-print',
    name: 'Print Separations',
    description: 'Print one grayscale sheet per ink plate (cyan, magenta, yellow, black, spot) with registration marks.',
    category: 'production',
    icon: 'Palette',
    input: { kind: 'pdf' },
    endpoint: '/api/printing/separations',
    options: [
      { type: 'pages', key: 'pages', label: 'Pages', default: 'all' },
      {
        type: 'text',
        key: 'plates',
        label: 'Plates',
        default: 'C, M, Y, K',
        placeholder: 'C, M, Y, K, PANTONE 185 C',
        help: 'Comma separated. Spot colour plates need Ghostscript on the server.',
      },
      { type: 'number', key: 'dpi', label: 'Resolution (dpi)', min: 36, max: 600, step: 1, default: 150 },
      { type: 'checkbox', key: 'registration_marks', label: 'Registration and crop marks', default: true },
      { type: 'checkbox', key: 'labels', label: 'Plate labels', default: true },
      { type: 'checkbox', key: 'include_annotations', label: 'Include annotations', default: true },
    ],
  },
  {
    id: 'print-presets',
    name: 'Print Presets',
    description: 'Save print dialog defaults in the PDF: page scaling, duplex, paper tray, copies and page ranges.',
    category: 'production',
    icon: 'SlidersHorizontal',
    input: { kind: 'pdf' },
    endpoint: '/api/printing/presets',
    options: [
      {
        type: 'select',
        key: 'print_scaling',
        label: 'Page scaling',
        default: '',
        options: [
          { value: '', label: 'Leave unchanged' },
          { value: 'none', label: 'None (print at actual size)' },
          { value: 'app-default', label: 'Viewer default' },
        ],
      },
      {
        type: 'select',
        key: 'duplex',
        label: 'Duplex',
        default: '',
        options: [
          { value: '', label: 'Leave unchanged' },
          { value: 'simplex', label: 'One-sided' },
          { value: 'duplex-flip-long', label: 'Two-sided, flip on long edge' },
          { value: 'duplex-flip-short', label: 'Two-sided, flip on short edge' },
        ],
      },
      {
        type: 'select',
        key: 'pick_tray_by_pdf_size',
        label: 'Choose paper source by PDF page size',
        default: '',
        options: [
          { value: '', label: 'Leave unchanged' },
          { value: 'true', label: 'Yes' },
          { value: 'false', label: 'No' },
        ],
      },
      { type: 'number', key: 'num_copies', label: 'Number of copies', min: 1, max: 99, step: 1, help: 'Viewers honour 2 to 5.' },
      { type: 'text', key: 'print_page_range', label: 'Page ranges to print', placeholder: '1-3, 5-6', help: 'Pre-fills the print dialog page range.' },
      {
        type: 'select',
        key: 'print_clip',
        label: 'Print clip box',
        default: '',
        options: [
          { value: '', label: 'Leave unchanged' },
          { value: 'crop', label: 'CropBox' },
          { value: 'media', label: 'MediaBox' },
          { value: 'bleed', label: 'BleedBox' },
          { value: 'trim', label: 'TrimBox' },
          { value: 'art', label: 'ArtBox' },
        ],
      },
      { type: 'checkbox', key: 'clear', label: 'Remove existing print presets first', default: false },
    ],
  },
]

export const TOOL_ORDER: string[] = ['print-prep', 'poster-print', 'print-with-comments', 'separations-print', 'print-presets']
