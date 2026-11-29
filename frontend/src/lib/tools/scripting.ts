import type { ToolDef } from '../tools'

/**
 * PDF JavaScript & actions manager. The generic form drives `POST /api/scripting/run`; finer-grained
 * endpoints live under /api/scripting: GET /{file_id} (inventory + risk report), /document,
 * /document/remove, /open-action[/remove], /page-actions[/remove], /field-actions[/remove],
 * /document-actions[/remove], /calc-order, /remove-all, /lint and GET /snippets. The server only
 * manages scripts; the viewer runs them in a sandbox when document JavaScript is enabled.
 */
export const TOOLS: ToolDef[] = [
  {
    id: 'javascript-manager',
    name: 'JavaScript & Actions',
    description: 'List, add or strip document, page, field and open-action JavaScript, with a risk report for suspicious code.',
    category: 'automate',
    icon: 'FileCode',
    input: { kind: 'pdf' },
    endpoint: '/api/scripting/run',
    options: [
      {
        type: 'select',
        key: 'action',
        label: 'Action',
        default: 'list',
        options: [
          { value: 'list', label: 'List scripts and actions (risk report)' },
          { value: 'remove-all', label: 'Remove all JavaScript' },
          { value: 'add-document-script', label: 'Add or replace a document script' },
          { value: 'remove-document-script', label: 'Remove document scripts' },
          { value: 'set-open-action', label: 'Set the open action' },
          { value: 'remove-open-action', label: 'Remove the open action' },
          { value: 'add-page-action', label: 'Add a page action' },
          { value: 'remove-page-actions', label: 'Remove page actions' },
          { value: 'add-field-action', label: 'Add a form field action' },
          { value: 'remove-field-actions', label: 'Remove form field actions' },
          { value: 'add-document-action', label: 'Add a document action (close, save, print)' },
          { value: 'remove-document-action', label: 'Remove document actions' },
          { value: 'set-calc-order', label: 'Set the calculation order' },
        ],
        help: 'Listing never changes the file. Every other action returns a new PDF.',
      },
      {
        type: 'text',
        key: 'name',
        label: 'Script name',
        placeholder: 'e.g. helpers',
        help: 'Document scripts: the name to add or replace; for removal, one or more names separated by commas.',
      },
      {
        type: 'textarea',
        key: 'code',
        label: 'JavaScript',
        placeholder: 'app.alert("Hello");',
        help: 'For add and set actions. Syntax problems are reported as warnings. For the open action, leave empty to only go to a page.',
      },
      { type: 'number', key: 'page', label: 'Page', min: 1, help: 'Page actions and the open action: the page number.' },
      {
        type: 'select',
        key: 'page_event',
        label: 'Page event',
        default: 'default',
        options: [
          { value: 'default', label: 'Open when adding, both when removing' },
          { value: 'open', label: 'Page open' },
          { value: 'close', label: 'Page close' },
          { value: 'both', label: 'Both (removal only)' },
        ],
        help: 'Page actions only.',
      },
      { type: 'text', key: 'pages', label: 'Pages to clear', placeholder: 'all', help: 'Remove page actions only, e.g. 1-3, 5.' },
      {
        type: 'text',
        key: 'zoom',
        label: 'Open zoom',
        placeholder: 'e.g. 125, fit, fit-width',
        help: 'Open action only: a percentage, or fit, fit-width, fit-height, fit-visible.',
      },
      { type: 'text', key: 'field', label: 'Field name', placeholder: 'e.g. order.total', help: 'Field actions: the full field name. Leave empty to clear every field.' },
      {
        type: 'select',
        key: 'field_event',
        label: 'Field event',
        default: 'default',
        options: [
          { value: 'default', label: 'Keystroke when adding, all events when removing' },
          { value: 'keystroke', label: 'Keystroke' },
          { value: 'format', label: 'Format' },
          { value: 'validate', label: 'Validate' },
          { value: 'calculate', label: 'Calculate' },
          { value: 'mouse-up', label: 'Mouse up (click)' },
          { value: 'mouse-down', label: 'Mouse down' },
          { value: 'mouse-enter', label: 'Mouse enter' },
          { value: 'mouse-exit', label: 'Mouse exit' },
          { value: 'focus', label: 'On focus' },
          { value: 'blur', label: 'On blur' },
          { value: 'all', label: 'All events (removal only)' },
        ],
        help: 'Field actions only. Calculate scripts are also added to the form calculation order.',
      },
      {
        type: 'select',
        key: 'doc_event',
        label: 'Document event',
        default: 'will-close',
        options: [
          { value: 'will-close', label: 'Document will close' },
          { value: 'will-save', label: 'Document will save' },
          { value: 'did-save', label: 'Document did save' },
          { value: 'will-print', label: 'Document will print' },
          { value: 'did-print', label: 'Document did print' },
          { value: 'all', label: 'All events (removal only)' },
        ],
        help: 'Document actions only.',
      },
      {
        type: 'textarea',
        key: 'order',
        label: 'Calculation order',
        placeholder: 'subtotal, tax, total',
        help: 'Set the calculation order only: calculated field names in the order they run, separated by commas or new lines. Calculated fields you leave out run afterwards.',
      },
      {
        type: 'select',
        key: 'mode',
        label: 'If an action already exists',
        default: 'replace',
        options: [
          { value: 'replace', label: 'Replace it' },
          { value: 'append', label: 'Run after it' },
        ],
        help: 'Page, field and document actions only.',
      },
      {
        type: 'checkbox',
        key: 'strip_launch',
        label: 'Also remove Launch actions',
        default: false,
        help: 'Remove all only: Launch actions open or run external files and programs.',
      },
      {
        type: 'checkbox',
        key: 'strip_xfa',
        label: 'Also remove the XFA form layer',
        default: false,
        help: 'Remove all only: XFA forms carry their own scripts. Removing the XFA layer keeps the regular form fields.',
      },
    ],
  },
]

TOOLS.push({
  id: 'javascript-editor',
  name: 'JavaScript Editor',
  description: 'Edit every script in a PDF with a code editor, linting, snippets, the calculation order and document actions.',
  category: 'automate',
  icon: 'Braces',
  input: { kind: 'pdf' },
  endpoint: '/api/scripting/run',
})

export const TOOL_ORDER: string[] = ['javascript-manager', 'javascript-editor']
