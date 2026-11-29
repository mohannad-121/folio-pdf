/**
 * Catalog feature module: Acrobat "Catalog" + "Advanced Search" (full-text indexes over many PDFs)
 * and the embedded per-PDF word index.
 * Backend: backend/app/tools/catalog.py (prefix /api/catalog).
 *
 * `catalog-search` needs a real UI (index list, uploads, grouped results), so its card leads to the
 * Search library page registered in pages/plugins/catalog.tsx (which also claims /tools/catalog-search).
 */
import type { ToolDef } from '../tools'

export const TOOLS: ToolDef[] = [
  {
    id: 'catalog-search',
    name: 'Search Library',
    description: 'Opens the Catalog page: index many PDFs, then search their text, comments, bookmarks, form fields, metadata, attachment names, tags, signatures and XMP at once.',
    category: 'automate',
    icon: 'FolderSearch',
    input: { kind: 'pdf', multiple: true },
    endpoint: '/api/catalog/search',
    opensViewer: false,
  },
  {
    id: 'catalog-embed',
    name: 'Embed Search Index',
    description: 'Store a compact word index inside a PDF so very large documents can be searched instantly.',
    category: 'automate',
    icon: 'FileSearch',
    input: { kind: 'pdf' },
    endpoint: '/api/catalog/embed',
    options: [
      { type: 'number', key: 'min_word_length', label: 'Shortest word to index', min: 1, max: 20, default: 2 },
      { type: 'checkbox', key: 'include_numbers', label: 'Index numbers', default: true },
      { type: 'password', key: 'password', label: 'Password (if the PDF is protected)' },
    ],
  },
  {
    id: 'catalog-search-embedded',
    name: 'Search Embedded Index',
    description: 'Search a PDF through its embedded AM PDF Editor index: words, "phrases", prefix*, OR and NOT.',
    category: 'automate',
    icon: 'Search',
    input: { kind: 'pdf' },
    endpoint: '/api/catalog/search-embedded',
    options: [
      { type: 'text', key: 'q', label: 'Search for', placeholder: 'budget "fiscal year" OR forecast*', help: 'Words are combined with AND. Use quotes for phrases, * for prefixes, OR and NOT.' },
      { type: 'checkbox', key: 'match_case', label: 'Match case', default: false },
      { type: 'number', key: 'max_hits', label: 'Maximum pages to list', min: 1, max: 5000, default: 200 },
      { type: 'password', key: 'password', label: 'Password (if the PDF is protected)' },
    ],
  },
  {
    id: 'catalog-embed-remove',
    name: 'Remove Embedded Index',
    description: 'Delete the embedded AM PDF Editor search index from a PDF. Page content and other attachments are kept.',
    category: 'automate',
    icon: 'FileX',
    input: { kind: 'pdf' },
    endpoint: '/api/catalog/embed/remove',
    options: [{ type: 'password', key: 'password', label: 'Password (if the PDF is protected)' }],
  },
]

export const TOOL_ORDER: string[] = ['catalog-search', 'catalog-embed', 'catalog-search-embedded', 'catalog-embed-remove']
