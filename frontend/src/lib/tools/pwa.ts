/**
 * Mobile capture tools (Adobe Scan parity; backend: app/tools/capture.py).
 * Merged into the catalog by the `lib/tools/*.ts` glob in tools.ts. Both tools have full-screen
 * camera pages (pages/plugins/capture.tsx) that claim their /tools/<id> routes, so the options
 * below only document the request shape for the generic form and the developer docs.
 */
import type { ToolDef } from '../tools'

export const TOOLS: ToolDef[] = [
  {
    id: 'camera-scan',
    name: 'Scan with Camera',
    description: 'Photograph paper documents with your phone: automatic edge detection, perspective correction, filters, multi-page and OCR.',
    category: 'convert-to',
    icon: 'ScanLine',
    input: { kind: 'images', multiple: true },
    endpoint: '/api/capture/finalize',
    featured: false,
    options: [
      {
        type: 'select',
        key: 'filter',
        label: 'Filter',
        default: 'auto',
        options: [
          { value: 'auto', label: 'Auto colour' },
          { value: 'original', label: 'Original' },
          { value: 'gray', label: 'Grayscale' },
          { value: 'bw', label: 'Black & white document' },
          { value: 'whiteboard', label: 'Whiteboard' },
        ],
      },
      { type: 'checkbox', key: 'ocr', label: 'Make text searchable (OCR)', default: true },
      { type: 'text', key: 'language', label: 'OCR language', default: 'eng', help: 'Tesseract codes, e.g. eng or eng+deu.' },
    ],
  },
  {
    id: 'business-card',
    name: 'Scan Business Card',
    description: 'Snap a business card and save it straight to your phone contacts as a vCard: name, title, company, phones, e-mail, web and address.',
    category: 'convert-to',
    icon: 'IdCard',
    input: { kind: 'images', multiple: true },
    endpoint: '/api/capture/business-card',
    options: [{ type: 'text', key: 'language', label: 'OCR language', default: 'eng' }],
  },
]

export const TOOL_ORDER: string[] = ['camera-scan', 'business-card']
