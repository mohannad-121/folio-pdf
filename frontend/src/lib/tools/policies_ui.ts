/**
 * Catalog cards for the management pages of security policies and redaction code sets
 * (pages: pages/plugins/policies.tsx, which claims /tools/security-policies and
 * /tools/redaction-code-sets). Backend: app/tools/policies.py.
 */
import type { ToolDef } from '../tools'

export const TOOLS: ToolDef[] = [
  {
    id: 'security-policies',
    name: 'Security Policies',
    description: 'Create, edit, share and audit reusable security policies: passwords, permissions and certificate recipients saved once.',
    category: 'security',
    icon: 'ShieldEllipsis',
    input: { kind: 'any' },
    endpoint: '/api/policies',
  },
  {
    id: 'redaction-code-sets',
    name: 'Redaction Code Sets',
    description: 'Browse FOIA, Privacy Act, UK FOIA and GDPR exemption codes and build your own sets with descriptions, import and export.',
    category: 'security',
    icon: 'Tags',
    input: { kind: 'any' },
    endpoint: '/api/policies/redaction-codes',
  },
]

export const TOOL_ORDER: string[] = ['security-policies', 'redaction-code-sets']
