import type { ToolDef } from '../tools'

/**
 * PDF layers (Optional Content). The generic form drives `POST /api/layers/run`; the viewer's layer
 * panel uses the finer-grained endpoints under /api/layers (list, visibility, rename, reorder, lock,
 * create, delete, import, move-page-content, merge, flatten, group, properties).
 */
export const TOOLS: ToolDef[] = [
  {
    id: 'layers',
    name: 'Layers',
    description: 'List, show, hide or flatten PDF layers (optional content), or import a PDF or image as a new layer.',
    category: 'edit',
    icon: 'Layers',
    input: { kind: 'pdf' },
    endpoint: '/api/layers/run',
    options: [
      {
        type: 'select',
        key: 'action',
        label: 'Action',
        default: 'list',
        options: [
          { value: 'list', label: 'List layers' },
          { value: 'show-all', label: 'Show all layers' },
          { value: 'hide-all', label: 'Hide all layers' },
          { value: 'flatten-visible', label: 'Flatten: keep visible layers only' },
          { value: 'flatten-all', label: 'Flatten: keep everything, remove layer structure' },
          { value: 'import-as-layer', label: 'Import a PDF or image as a layer' },
        ],
        help: 'Flattening permanently removes hidden content and the layers panel.',
      },
      {
        type: 'file',
        key: 'source_file_id',
        label: 'File to import',
        accept: 'application/pdf,image/*',
        help: 'Import only: the PDF or image placed on a new layer.',
      },
      { type: 'password', key: 'source_password', label: 'Password of the file to import', help: 'Import only, if that PDF is encrypted.' },
      { type: 'text', key: 'layer_name', label: 'Layer name', placeholder: 'Defaults to the imported file name', help: 'Import only.' },
      { type: 'checkbox', key: 'on', label: 'New layer visible', default: true, help: 'Import only: untick to add the layer hidden.' },
      { type: 'text', key: 'source_pages', label: 'Source pages', default: 'all', placeholder: 'all', help: 'Import only, e.g. 1-3, 5.' },
      {
        type: 'text',
        key: 'target_pages',
        label: 'Target pages',
        default: 'append',
        placeholder: 'append',
        help: 'Import only: "append" adds new pages, or a page selection such as 1-3 to place the art on existing pages.',
      },
      {
        type: 'select',
        key: 'position',
        label: 'Placement',
        default: 'fit',
        options: [
          { value: 'fit', label: 'Fit to page' },
          { value: 'custom', label: 'Custom position and scale' },
        ],
        help: 'Import only.',
      },
      { type: 'number', key: 'x', label: 'X (pt from left)', min: 0, max: 14400, default: 0, help: 'Custom placement only, as the page is displayed.' },
      { type: 'number', key: 'y', label: 'Y (pt from top)', min: 0, max: 14400, default: 0, help: 'Custom placement only, as the page is displayed.' },
      { type: 'number', key: 'scale', label: 'Scale', min: 0.01, max: 10, step: 0.05, default: 1, help: 'Custom placement only: 1 = original size.' },
      {
        type: 'checkbox',
        key: 'preserve_source_layers',
        label: "Keep the imported PDF's own layers",
        default: false,
        help: 'Import only: the source PDF’s layers become child layers of the new layer, so each can still be shown or hidden.',
      },
    ],
  },
]

export const TOOL_ORDER: string[] = ['layers']
