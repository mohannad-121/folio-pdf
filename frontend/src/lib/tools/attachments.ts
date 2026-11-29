/**
 * Attachments feature module: the Acrobat "Attachments panel" as tools.
 * Backend: backend/app/tools/attachments.py (prefix /api/attachments).
 */
import type { OptionField, ToolDef } from '../tools'

const RELATIONSHIP: OptionField = {
  type: 'select',
  key: 'relationship',
  label: 'Relationship',
  default: 'Supplement',
  options: [
    { value: 'Supplement', label: 'Supplement' },
    { value: 'Source', label: 'Source' },
    { value: 'Data', label: 'Data' },
    { value: 'Alternative', label: 'Alternative' },
    { value: 'Unspecified', label: 'Unspecified' },
  ],
  help: 'How the file relates to the document (PDF/A-3 AFRelationship).',
}

export const TOOLS: ToolDef[] = [
  {
    id: 'attach-files',
    name: 'Attach Files',
    description: 'Embed files inside a PDF so they travel with it: add the PDF first, then every file you want attached to it.',
    category: 'edit',
    icon: 'Paperclip',
    input: { kind: 'any', multiple: true },
    endpoint: '/api/attachments/add',
    options: [
      {
        type: 'textarea',
        key: 'descriptions',
        label: 'Descriptions',
        placeholder: 'One line per attachment, in the order the files were added',
        help: 'Optional. Shown next to each file in the Attachments panel.',
      },
      RELATIONSHIP,
      { type: 'checkbox', key: 'overwrite', label: 'Replace attachments with the same name', default: false },
    ],
  },
  {
    id: 'list-attachments',
    name: 'List Attachments',
    description: 'See every embedded file and file-attachment annotation in a PDF, with sizes, types, dates and checksums.',
    category: 'review',
    icon: 'FileSearch',
    input: { kind: 'pdf' },
    endpoint: '/api/attachments/list',
  },
  {
    id: 'extract-attachment',
    name: 'Extract Attachment',
    description: 'Save one embedded file out of a PDF by its attachment name, or a page attachment by its xref.',
    category: 'edit',
    icon: 'FileOutput',
    input: { kind: 'pdf' },
    endpoint: '/api/attachments/extract-one',
    options: [
      { type: 'text', key: 'name', label: 'Attachment name', placeholder: 'invoice-data.csv', help: 'Exactly as shown by List Attachments.' },
      { type: 'number', key: 'xref', label: 'Or object number (xref)', min: 1, step: 1, help: 'For files pinned to a page: the xref from List Attachments. Leave the name empty.' },
    ],
  },
  {
    id: 'remove-attachments',
    name: 'Remove Attachments',
    description: 'Delete embedded files from a PDF by name, leaving the pages untouched.',
    category: 'edit',
    icon: 'FileMinus',
    input: { kind: 'pdf' },
    endpoint: '/api/attachments/remove',
    options: [
      {
        type: 'textarea',
        key: 'names',
        label: 'Attachment names',
        placeholder: 'One name per line (or comma separated)',
        help: 'Exactly as shown by List Attachments.',
      },
    ],
  },
  {
    id: 'replace-attachment',
    name: 'Replace Attachment',
    description: 'Swap the file behind an existing attachment for a new upload while keeping its name and description.',
    category: 'edit',
    icon: 'Replace',
    input: { kind: 'pdf' },
    endpoint: '/api/attachments/replace',
    options: [
      { type: 'text', key: 'name', label: 'Attachment to replace', placeholder: 'invoice-data.csv' },
      { type: 'file', key: 'attachment_file_id', label: 'New file' },
      { type: 'text', key: 'description', label: 'New description', help: 'Leave empty to keep the current one.' },
      { type: 'checkbox', key: 'keep_name', label: 'Keep the existing attachment name', default: true, help: 'Off: the attachment takes the new file’s name.' },
    ],
  },
  {
    id: 'update-attachment',
    name: 'Rename Attachment',
    description: 'Rename an attachment or edit its description and relationship without changing the file itself.',
    category: 'edit',
    icon: 'FilePen',
    input: { kind: 'pdf' },
    endpoint: '/api/attachments/update',
    options: [
      { type: 'text', key: 'name', label: 'Attachment', placeholder: 'invoice-data.csv' },
      { type: 'text', key: 'new_name', label: 'New name', placeholder: 'Leave empty to keep' },
      { type: 'text', key: 'description', label: 'Description', placeholder: 'Leave empty to keep' },
      {
        ...RELATIONSHIP,
        default: '',
        options: [{ value: '', label: 'Keep current' }, ...(RELATIONSHIP.type === 'select' ? RELATIONSHIP.options : [])],
      },
    ],
  },
  {
    id: 'attach-to-page',
    name: 'Attach File to Page',
    description: 'Pin a file to a page as a comment-style attachment icon with an author and a note.',
    category: 'edit',
    icon: 'Pin',
    input: { kind: 'pdf' },
    endpoint: '/api/attachments/annotate',
    options: [
      { type: 'file', key: 'attachment_file_id', label: 'File to attach' },
      { type: 'number', key: 'page', label: 'Page', min: 1, step: 1, default: 1 },
      {
        type: 'select',
        key: 'icon',
        label: 'Icon',
        default: 'PushPin',
        options: [
          { value: 'PushPin', label: 'Push pin' },
          { value: 'Paperclip', label: 'Paperclip' },
          { value: 'Graph', label: 'Graph' },
          { value: 'Tag', label: 'Tag' },
        ],
      },
      { type: 'number', key: 'x', label: 'Left (pt)', min: 0, default: 36, help: 'Distance from the left edge of the page.' },
      { type: 'number', key: 'y', label: 'Top (pt)', min: 0, default: 36, help: 'Distance from the top edge of the page.' },
      { type: 'number', key: 'size', label: 'Icon size (pt)', min: 8, max: 200, default: 20 },
      { type: 'text', key: 'author', label: 'Author', placeholder: 'Your name' },
      { type: 'textarea', key: 'contents', label: 'Note', placeholder: 'Shown in the comment popup' },
      { type: 'text', key: 'description', label: 'File description' },
    ],
  },
  {
    id: 'remove-file-annotations',
    name: 'Remove Page Attachments',
    description: 'Delete the file-attachment icons (and their files) from the selected pages.',
    category: 'edit',
    icon: 'PinOff',
    input: { kind: 'pdf' },
    endpoint: '/api/attachments/annotations/remove',
    options: [{ type: 'pages', key: 'pages', label: 'Pages', default: 'all' }],
  },
]

export const TOOL_ORDER: string[] = [
  'attach-files',
  'attach-to-page',
  'list-attachments',
  'extract-attachment',
  'update-attachment',
  'replace-attachment',
  'remove-attachments',
  'remove-file-annotations',
]
