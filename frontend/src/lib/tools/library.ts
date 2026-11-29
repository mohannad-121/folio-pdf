/**
 * Library feature module: the Document Library (Acrobat Home / Document Cloud storage).
 * Backend: backend/app/tools/library.py (prefix /api/library). The card opens the Library page
 * registered in pages/plugins/library.tsx (which claims /tools/library).
 */
import type { ToolDef } from '../tools'

export const TOOLS: ToolDef[] = [
  {
    id: 'library',
    name: 'Document Library',
    description: 'Keep documents in AM PDF Editor with folders, stars, tags, full version history and a trash. Open any of them in the viewer or a tool.',
    category: 'collaborate',
    icon: 'LibraryBig',
    input: { kind: 'any', multiple: true },
    endpoint: '/api/library/documents/import',
    opensViewer: false,
  },
]
