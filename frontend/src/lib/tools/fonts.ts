import type { ToolDef } from '../tools'

/**
 * Font library: /tools/fonts opens the Fonts page (pages/plugins/fonts.tsx) to browse and download
 * 2,000+ open-source families (POST /api/fonts/{id}/install); downloaded fonts appear under
 * "My fonts" in the editor's font picker and are embedded in saved PDFs.
 */
export const TOOLS: ToolDef[] = [
  {
    id: 'fonts',
    name: 'Font library',
    description: 'Download 2,000+ free fonts (Arabic, CJK, Cyrillic and more) and use them when you edit text.',
    category: 'edit',
    icon: 'Type',
    input: { kind: 'any' },
    endpoint: '/api/fonts/popular-pack',
  },
]
