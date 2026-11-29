/**
 * E-sign feature module (Acrobat Sign): send documents to other people for signature.
 * Backend: backend/app/tools/esign.py + backend/app/esign/ (prefix /api/esign). The cards open the
 * pages registered in pages/plugins/esign.tsx, which claims /tools/<id> for each of them.
 */
import type { ToolDef } from '../tools'

export const TOOLS: ToolDef[] = [
  {
    id: 'esign-send',
    name: 'Request signatures',
    description: 'Send a PDF to others to sign, approve or fill in, in order or in parallel, with reminders, tracking and an audit trail.',
    category: 'forms-sign',
    icon: 'Send',
    input: { kind: 'pdf' },
    endpoint: '/api/esign/agreements',
    featured: true,
  },
  {
    id: 'esign-templates',
    name: 'Signing templates',
    description: 'Save a document with its signer roles and fields once, then send it again in seconds.',
    category: 'forms-sign',
    icon: 'LayoutTemplate',
    input: { kind: 'pdf' },
    endpoint: '/api/esign/templates',
  },
  {
    id: 'esign-bulk',
    name: 'Bulk send for signature',
    description: 'Send one template to hundreds of people from a CSV, each with their own copy and pre-filled fields.',
    category: 'forms-sign',
    icon: 'FileStack',
    input: { kind: 'any' },
    endpoint: '/api/esign/bulk',
  },
  {
    id: 'esign-webforms',
    name: 'Signing web forms',
    description: 'Publish a public link or website embed where anyone can fill in and sign, then route to your counter-signers.',
    category: 'forms-sign',
    icon: 'Globe',
    input: { kind: 'any' },
    endpoint: '/api/esign/webforms',
  },
]

export const TOOL_ORDER = ['esign-send', 'esign-templates', 'esign-bulk', 'esign-webforms']
