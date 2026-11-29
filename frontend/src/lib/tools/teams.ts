/**
 * Teams & enterprise administration (backend/app/tools/teams.py, prefix /api/teams).
 * The card opens the admin console registered in pages/plugins/teams.tsx (which claims
 * /tools/team-admin): organizations, members and roles, invitations, seats, shared resources,
 * the audit log and SAML single sign-on.
 */
import type { ToolDef } from '../tools'

export const TOOLS: ToolDef[] = [
  {
    id: 'team-admin',
    name: 'Team Admin Console',
    description: 'Create an organization, invite people, assign seats and roles, share resources, review the audit log and set up SAML single sign-on.',
    category: 'collaborate',
    icon: 'Users',
    input: { kind: 'any' },
    endpoint: '/api/teams/orgs',
    opensViewer: false,
  },
]

export const TOOL_ORDER: string[] = ['team-admin']
