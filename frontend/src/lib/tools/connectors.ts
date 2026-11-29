/**
 * Cloud storage connectors (Google Drive, Dropbox, OneDrive/SharePoint, Box).
 * Backend: backend/app/tools/connectors.py (prefix /api/connectors).
 *
 * Both cards lead to the Cloud storage page registered in pages/plugins/connectors.tsx, which claims
 * /tools/cloud-import and /tools/cloud-export (static routes outrank /tools/:toolId).
 */
import type { ToolDef } from '../tools'

export const TOOLS: ToolDef[] = [
  {
    id: 'cloud-import',
    name: 'Import from Cloud',
    description: 'Open PDFs and Office files from Google Drive, Dropbox, OneDrive, SharePoint or Box. Google Docs, Sheets and Slides arrive as PDF.',
    category: 'collaborate',
    icon: 'CloudDownload',
    input: { kind: 'any', multiple: true },
    endpoint: '/api/connectors/google/import',
  },
  {
    id: 'cloud-export',
    name: 'Save to Cloud',
    description: 'Save an AM PDF Editor result straight into a folder on Google Drive, Dropbox, OneDrive, SharePoint or Box.',
    category: 'collaborate',
    icon: 'CloudUpload',
    input: { kind: 'any' },
    endpoint: '/api/connectors/google/export',
  },
]
