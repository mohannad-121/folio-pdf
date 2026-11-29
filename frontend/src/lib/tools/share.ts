/**
 * Sharing & shared review (backend/app/tools/share.py, prefix /api/share). Both cards land on the
 * Shared page registered in pages/plugins/share.tsx (which claims /tools/share and
 * /tools/shared-review): create links with view / comment access, passwords, expiry and
 * invitations, follow activity, and merge reviewers' comments back into the PDF.
 */
import type { ToolDef } from '../tools'

export const TOOLS: ToolDef[] = [
  {
    id: 'share',
    name: 'Share PDF',
    description: 'Send a link to view a PDF, with optional password, expiry, download and print controls, and see who opened it.',
    category: 'collaborate',
    icon: 'Share2',
    input: { kind: 'pdf' },
    endpoint: '/api/share/links',
    opensViewer: false,
  },
  {
    id: 'shared-review',
    name: 'Shared Review',
    description: 'Invite reviewers to comment without an account, track who has finished, then merge every comment into your PDF.',
    category: 'collaborate',
    icon: 'MessagesSquare',
    input: { kind: 'pdf' },
    endpoint: '/api/share/links',
    opensViewer: false,
  },
]

export const TOOL_ORDER: string[] = ['share', 'shared-review']
