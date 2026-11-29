/**
 * Create feature module: more ways to make a PDF from scratch.
 * Backend: backend/app/tools/create.py (prefix /api/create).
 *
 * Blank PDF, Clipboard to PDF and PDF Templates need no upload, so they get their own pages
 * (pages/plugins/create.tsx mounts them at /tools/<id>, which takes precedence over the generic
 * ToolPage route). The options below still describe each endpoint for the generic form.
 */
import type { OptionField, ToolDef } from '../tools'

const PAPER: OptionField = {
  type: 'select',
  key: 'paper',
  label: 'Paper size',
  default: 'A4',
  options: [
    { value: 'A4', label: 'A4' },
    { value: 'Letter', label: 'US Letter' },
    { value: 'Legal', label: 'US Legal' },
    { value: 'A3', label: 'A3' },
    { value: 'A5', label: 'A5' },
    { value: 'Tabloid', label: 'Tabloid (11 × 17 in)' },
  ],
}

export const TOOLS: ToolDef[] = [
  {
    id: 'blank-pdf',
    name: 'Blank PDF',
    description: 'Start a new PDF from empty pages: any paper size, with optional grid, lined or dotted paper and page numbers.',
    category: 'convert-to',
    icon: 'FilePlus',
    input: { kind: 'any' },
    endpoint: '/api/create/blank',
    options: [
      {
        type: 'select',
        key: 'size',
        label: 'Page size',
        default: 'A4',
        options: [
          { value: 'A4', label: 'A4' },
          { value: 'Letter', label: 'US Letter' },
          { value: 'Legal', label: 'US Legal' },
          { value: 'A3', label: 'A3' },
          { value: 'A5', label: 'A5' },
          { value: 'Tabloid', label: 'Tabloid' },
          { value: 'custom', label: 'Custom size' },
        ],
      },
      { type: 'number', key: 'width_mm', label: 'Width (mm)', min: 10, max: 5080, help: 'Custom size only.' },
      { type: 'number', key: 'height_mm', label: 'Height (mm)', min: 10, max: 5080, help: 'Custom size only.' },
      {
        type: 'select',
        key: 'orientation',
        label: 'Orientation',
        default: 'portrait',
        help: 'Named sizes only; a custom size uses the width and height as typed.',
        options: [
          { value: 'portrait', label: 'Portrait' },
          { value: 'landscape', label: 'Landscape' },
        ],
      },
      { type: 'number', key: 'pages', label: 'Number of pages', min: 1, max: 2000, default: 1 },
      {
        type: 'select',
        key: 'background',
        label: 'Paper',
        default: 'white',
        options: [
          { value: 'white', label: 'Plain white' },
          { value: 'grid', label: 'Grid' },
          { value: 'lined', label: 'Lined (notebook)' },
          { value: 'dotted', label: 'Dot grid' },
          { value: 'color', label: 'Solid colour' },
        ],
      },
      { type: 'color', key: 'background_color', label: 'Background colour', default: '#FFF8E1' },
      { type: 'number', key: 'margins_mm', label: 'Margins (mm)', min: 0, max: 200, default: 10 },
      { type: 'checkbox', key: 'page_numbers', label: 'Number the pages', default: false },
      { type: 'text', key: 'title', label: 'Document title', placeholder: 'Untitled' },
    ],
  },
  {
    id: 'clipboard-to-pdf',
    name: 'Clipboard to PDF',
    description: 'Paste text, Markdown, formatted web content or a screenshot and get a paginated PDF, or add it as new pages to an existing PDF.',
    category: 'convert-to',
    icon: 'ClipboardPaste',
    input: { kind: 'any' },
    endpoint: '/api/create/clipboard',
    options: [
      { type: 'textarea', key: 'text', label: 'Text', placeholder: 'Paste plain text or Markdown here' },
      { type: 'file', key: 'image_file_id', label: 'Image', accept: 'image/*', help: 'Optional: a screenshot or picture to add after the text.' },
      {
        type: 'select',
        key: 'format',
        label: 'Text format',
        default: 'auto',
        options: [
          { value: 'auto', label: 'Detect automatically' },
          { value: 'plain', label: 'Plain text' },
          { value: 'markdown', label: 'Markdown' },
        ],
      },
      PAPER,
      { type: 'number', key: 'font_size', label: 'Font size (pt)', min: 5, max: 72, default: 11 },
    ],
  },
  {
    id: 'pdf-templates',
    name: 'PDF Templates',
    description: 'Create documents from ready-made templates (invoice, letterhead, meeting notes, forms) or your own saved PDF and Word templates.',
    category: 'convert-to',
    icon: 'LayoutTemplate',
    input: { kind: 'any' },
    endpoint: '/api/create/from-template',
    options: [
      { type: 'text', key: 'template_id', label: 'Template', placeholder: 'builtin:invoice' },
      { type: 'textarea', key: 'fill', label: 'Field values (JSON)', placeholder: '{"invoice_number": "INV-001"}' },
      { type: 'checkbox', key: 'flatten', label: 'Flatten the filled fields', default: false },
    ],
  },
  {
    id: 'generate-document',
    name: 'Generate Documents',
    description: 'Mail-merge a Word template with your data: placeholders, conditions, loops, tables and images, one document or a whole batch, as PDF or DOCX.',
    category: 'convert-to',
    icon: 'FileStack',
    input: { kind: 'office' },
    endpoint: '/api/create/generate',
    options: [
      {
        type: 'textarea',
        key: 'data',
        label: 'Data (JSON)',
        placeholder: '{"name": "Ada", "items": [{"desc": "Widget", "qty": 2}]}',
        help: 'Use {{ name }}, {% if %} and {% for %} in the .docx. Images: {"__image__": "<file id>", "width_mm": 40}.',
      },
      {
        type: 'textarea',
        key: 'batch',
        label: 'Batch (JSON array, optional)',
        placeholder: '[{"name": "Alice"}, {"name": "Bob"}]',
        help: 'One document per object, merged over the data above. Several documents are also zipped.',
      },
      {
        type: 'select',
        key: 'output',
        label: 'Output',
        default: 'pdf',
        options: [
          { value: 'pdf', label: 'PDF' },
          { value: 'docx', label: 'Word (DOCX)' },
          { value: 'both', label: 'PDF and DOCX' },
        ],
        help: 'PDF output needs LibreOffice on the server; without it you get DOCX files.',
      },
      { type: 'text', key: 'filename_pattern', label: 'File name pattern', placeholder: 'invoice-{{ number }}' },
    ],
  },
  {
    id: 'postscript-to-pdf',
    name: 'PostScript to PDF',
    description: 'Distill PostScript (.ps) and Encapsulated PostScript (.eps) files into PDF with Ghostscript.',
    category: 'convert-to',
    icon: 'Printer',
    input: { kind: 'any' },
    endpoint: '/api/create/postscript',
    options: [
      {
        type: 'select',
        key: 'paper',
        label: 'Paper size',
        default: 'auto',
        options: [
          { value: 'auto', label: 'As in the file' },
          { value: 'A4', label: 'A4' },
          { value: 'Letter', label: 'US Letter' },
          { value: 'Legal', label: 'US Legal' },
          { value: 'A3', label: 'A3' },
          { value: 'A5', label: 'A5' },
          { value: 'Tabloid', label: 'Tabloid' },
        ],
      },
      { type: 'checkbox', key: 'eps_crop', label: 'Crop EPS files to their bounding box', default: true },
      { type: 'checkbox', key: 'fit_to_page', label: 'Scale to fit the chosen paper', default: true },
    ],
  },
  {
    id: 'xps-to-pdf',
    name: 'XPS to PDF',
    description: 'Convert Microsoft XPS and OpenXPS documents to PDF, keeping vector graphics, text, links and bookmarks.',
    category: 'convert-to',
    icon: 'FileType',
    input: { kind: 'any' },
    endpoint: '/api/create/xps',
  },
  {
    id: 'web-capture',
    name: 'Web Capture',
    description: 'Capture a web page, or a whole site a few links deep, into one PDF with a bookmark per page and working links between captured pages.',
    category: 'convert-to',
    icon: 'Globe',
    input: { kind: 'html' },
    endpoint: '/api/create/web-capture',
    options: [
      { type: 'text', key: 'url', label: 'Web address', placeholder: 'https://example.com' },
      { type: 'number', key: 'depth', label: 'Link depth', min: 0, max: 3, default: 0, help: '0 = only this page, 1 = plus the pages it links to, up to 3.' },
      { type: 'number', key: 'max_pages', label: 'Maximum pages', min: 1, max: 50, default: 10 },
      { type: 'checkbox', key: 'same_domain_only', label: 'Stay on the same site', default: true },
      { type: 'text', key: 'include_patterns', label: 'Only follow links containing', placeholder: '/docs/, /blog/*', help: 'Comma separated. Globs (*) and re:<regex> work too.' },
      { type: 'text', key: 'exclude_patterns', label: 'Skip links containing', placeholder: '/login, ?print=' },
      PAPER,
      { type: 'checkbox', key: 'landscape', label: 'Landscape pages', default: false },
      {
        type: 'select',
        key: 'media',
        label: 'Styles',
        default: 'screen',
        options: [
          { value: 'screen', label: 'As on screen' },
          { value: 'print', label: 'Print stylesheet' },
        ],
      },
      { type: 'checkbox', key: 'preserve_links', label: 'Keep links clickable', default: true },
      { type: 'checkbox', key: 'add_bookmarks_per_page', label: 'Add a bookmark for each captured page', default: true },
      { type: 'checkbox', key: 'header_with_url', label: 'Print the page address and capture date at the top', default: false },
    ],
  },
]

export const TOOL_ORDER: string[] = ['blank-pdf', 'clipboard-to-pdf', 'pdf-templates', 'generate-document', 'web-capture', 'postscript-to-pdf', 'xps-to-pdf']
