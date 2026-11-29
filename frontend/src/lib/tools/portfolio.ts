/**
 * PDF Portfolios feature module: bundle files of any type in one PDF with a cover sheet, folders
 * and a file browser; list, extract, add, remove, edit and flatten them.
 * Backend: backend/app/tools/portfolio.py (prefix /api/portfolio).
 */
import type { OptionField, ToolDef } from '../tools'

const VIEW_OPTIONS = [
  { value: 'details', label: 'Details (file list)' },
  { value: 'tiles', label: 'Tiles' },
  { value: 'hidden', label: 'Hidden (show the cover, files in the attachments pane)' },
]

const SORT_OPTIONS = [
  { value: 'name', label: 'Name' },
  { value: 'size', label: 'Size' },
  { value: 'modified', label: 'Date modified' },
  { value: 'type', label: 'File type' },
]

const ORDER_OPTIONS = [
  { value: 'asc', label: 'Ascending' },
  { value: 'desc', label: 'Descending' },
]

const DESCRIPTIONS: OptionField = {
  type: 'textarea',
  key: 'descriptions',
  label: 'File descriptions',
  placeholder: 'report.pdf: Final quarterly report\nchart.png: Revenue by region',
  help: 'Optional. One line per file as "file name: description", or just one description per line in the order the files were added.',
}

const FOLDERS: OptionField = {
  type: 'textarea',
  key: 'folders',
  label: 'Folders',
  placeholder: 'report.pdf: Finance/2024\nchart.png: Finance',
  help: 'Optional. One line per file as "file name: folder/subfolder". Files without a line go to the top level.',
}

const REFRESH_COVER: OptionField = {
  type: 'checkbox',
  key: 'refresh_cover',
  label: 'Update the generated cover sheet',
  default: true,
  help: 'Rebuilds the file table on an automatic cover. Custom covers are never touched.',
}

export const TOOLS: ToolDef[] = [
  {
    id: 'create-portfolio',
    name: 'Create PDF Portfolio',
    description: 'Bundle PDFs, images, Office files and anything else into one PDF Portfolio with a cover sheet, folders and descriptions.',
    category: 'organize',
    icon: 'FolderArchive',
    input: { kind: 'any', multiple: true },
    endpoint: '/api/portfolio/create',
    options: [
      { type: 'text', key: 'title', label: 'Title', placeholder: 'Q3 board pack' },
      { type: 'textarea', key: 'description', label: 'Description', placeholder: 'Shown on the cover sheet' },
      {
        type: 'select',
        key: 'cover',
        label: 'Cover sheet',
        default: 'auto',
        options: [
          { value: 'auto', label: 'Generate a cover listing every file' },
          { value: 'file', label: 'Use my own cover PDF' },
          { value: 'none', label: 'No cover (open the first file)' },
        ],
      },
      { type: 'file', key: 'cover_file_id', label: 'Cover PDF', accept: '.pdf,image/*', help: 'Used when the cover sheet is "Use my own cover PDF".' },
      { type: 'select', key: 'initial_view', label: 'Layout', default: 'details', options: VIEW_OPTIONS },
      { type: 'select', key: 'sort_by', label: 'Sort files by', default: 'name', options: SORT_OPTIONS },
      { type: 'select', key: 'sort_order', label: 'Sort order', default: 'asc', options: ORDER_OPTIONS },
      DESCRIPTIONS,
      FOLDERS,
      { type: 'text', key: 'initial_document', label: 'Open first', placeholder: 'report.pdf', help: 'Optional. A file to show first instead of the cover.' },
    ],
  },
  {
    id: 'portfolio-details',
    name: 'Browse Portfolio',
    description: 'See every file inside a PDF Portfolio with its folder, type, size, date and description, plus the portfolio layout.',
    category: 'organize',
    icon: 'FolderOpen',
    input: { kind: 'pdf' },
    endpoint: '/api/portfolio/list',
  },
  {
    id: 'extract-portfolio',
    name: 'Extract Portfolio Files',
    description: 'Save the original files out of a PDF Portfolio, byte for byte, one by one or as a ZIP that keeps the folders.',
    category: 'organize',
    icon: 'FolderOutput',
    input: { kind: 'pdf' },
    endpoint: '/api/portfolio/extract',
    options: [
      {
        type: 'textarea',
        key: 'names',
        label: 'Files to extract',
        placeholder: 'Leave empty for all files\nreport.pdf\nFinance/2024',
        help: 'One file name, folder/name path or folder per line. Empty extracts everything.',
      },
      { type: 'checkbox', key: 'as_zip', label: 'Download as one ZIP', default: false },
    ],
  },
  {
    id: 'portfolio-add',
    name: 'Add to Portfolio',
    description: 'Add more files of any type to an existing PDF Portfolio: add the portfolio first, then the new files.',
    category: 'organize',
    icon: 'FolderPlus',
    input: { kind: 'any', multiple: true },
    endpoint: '/api/portfolio/add',
    options: [
      { type: 'text', key: 'folder', label: 'Folder', placeholder: 'Top level', help: 'Optional. Put the new files in this folder (e.g. Finance/2024).' },
      DESCRIPTIONS,
      FOLDERS,
      { type: 'checkbox', key: 'overwrite', label: 'Replace files with the same name', default: false, help: 'Off: a duplicate is saved as "name (2)".' },
      REFRESH_COVER,
    ],
  },
  {
    id: 'portfolio-remove',
    name: 'Remove from Portfolio',
    description: 'Delete files or whole folders from a PDF Portfolio.',
    category: 'organize',
    icon: 'FolderMinus',
    input: { kind: 'pdf' },
    endpoint: '/api/portfolio/remove',
    options: [
      {
        type: 'textarea',
        key: 'names',
        label: 'Files or folders to remove',
        placeholder: 'chart.png\nFinance/2024',
        help: 'One file name, folder/name path or folder per line, exactly as Browse Portfolio shows them.',
      },
      REFRESH_COVER,
    ],
  },
  {
    id: 'portfolio-update',
    name: 'Edit Portfolio File',
    description: 'Rename a file in a PDF Portfolio, change its description or type label, or move it to another folder.',
    category: 'organize',
    icon: 'FolderPen',
    input: { kind: 'pdf' },
    endpoint: '/api/portfolio/update',
    options: [
      { type: 'text', key: 'name', label: 'File', placeholder: 'report.pdf', help: 'Its name, or folder/name if two folders hold the same name.' },
      { type: 'text', key: 'new_name', label: 'New name', placeholder: 'Leave empty to keep' },
      { type: 'textarea', key: 'description', label: 'Description', placeholder: 'Leave empty to keep' },
      { type: 'text', key: 'folder', label: 'Move to folder', placeholder: 'Leave empty to keep', help: 'Use / to move it to the top level.' },
      { type: 'text', key: 'file_type', label: 'Type label', placeholder: 'Leave empty to keep' },
      { type: 'textarea', key: 'fields', label: 'Custom fields (JSON)', placeholder: '{"Owner": "Ada", "Pages": 12}', help: 'Values for the portfolio’s custom columns; unknown names become new text columns. An empty value clears it.' },
      REFRESH_COVER,
    ],
  },
  {
    id: 'portfolio-folders',
    name: 'Portfolio Folders',
    description: 'Create a folder in a PDF Portfolio, or rename or move a folder together with everything inside it.',
    category: 'organize',
    icon: 'FolderTree',
    input: { kind: 'pdf' },
    endpoint: '/api/portfolio/folders',
    options: [
      { type: 'select', key: 'action', label: 'Action', default: 'create', options: [{ value: 'create', label: 'Create a folder' }, { value: 'rename', label: 'Rename or move a folder' }] },
      { type: 'text', key: 'path', label: 'Folder', placeholder: 'Finance/2024', help: 'Use / for folders inside folders.' },
      { type: 'text', key: 'new_path', label: 'New folder path (rename only)', placeholder: 'Archive/Finance' },
    ],
  },
  {
    id: 'portfolio-view',
    name: 'Portfolio Layout & Cover',
    description: 'Change how a PDF Portfolio opens: layout, sort order, first document, title, and regenerate its cover sheet.',
    category: 'organize',
    icon: 'LayoutGrid',
    input: { kind: 'pdf' },
    endpoint: '/api/portfolio/view',
    options: [
      { type: 'select', key: 'initial_view', label: 'Layout', default: '', options: [{ value: '', label: 'Keep current' }, ...VIEW_OPTIONS] },
      { type: 'select', key: 'sort_by', label: 'Sort files by', default: '', options: [{ value: '', label: 'Keep current' }, ...SORT_OPTIONS] },
      { type: 'select', key: 'sort_order', label: 'Sort order', default: '', options: [{ value: '', label: 'Keep current' }, ...ORDER_OPTIONS] },
      { type: 'text', key: 'initial_document', label: 'Open first', placeholder: 'report.pdf', help: 'A file to show first; enter - to show the cover sheet first.' },
      { type: 'text', key: 'title', label: 'Title', placeholder: 'Leave empty to keep' },
      { type: 'textarea', key: 'description', label: 'Description', placeholder: 'Leave empty to keep' },
      { type: 'checkbox', key: 'regenerate_cover', label: 'Regenerate the cover sheet', default: false, help: 'Replaces the cover pages with a fresh table of every file.' },
    ],
  },
  {
    id: 'portfolio-to-pdf',
    name: 'Portfolio to PDF',
    description: 'Flatten a PDF Portfolio into one ordinary PDF with a bookmark per file; images become pages and other files stay attached.',
    category: 'organize',
    icon: 'FileStack',
    input: { kind: 'pdf' },
    endpoint: '/api/portfolio/convert-to-merged',
    options: [
      { type: 'checkbox', key: 'include_cover', label: 'Keep the cover sheet', default: true },
      { type: 'checkbox', key: 'keep_attachments', label: 'Keep other files as attachments', default: true, help: 'Files that cannot become pages (text, archives, ...).' },
      { type: 'checkbox', key: 'convert_office', label: 'Convert Office files to pages', default: true, help: 'Needs LibreOffice on the server; otherwise they stay attached.' },
    ],
  },
]

export const TOOL_ORDER: string[] = [
  'create-portfolio',
  'portfolio-details',
  'extract-portfolio',
  'portfolio-add',
  'portfolio-remove',
  'portfolio-update',
  'portfolio-folders',
  'portfolio-view',
  'portfolio-to-pdf',
]
