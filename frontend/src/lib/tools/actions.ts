/**
 * Action Wizard: run a reusable multi-step action over many files.
 * Backend: backend/app/tools/actions.py (/api/actions/*). The full builder lives on the plugin page
 * (pages/plugins/actions.tsx), which also takes over /tools/run-action; this entry puts the tool in
 * the catalog and keeps a working generic form as a fallback.
 */
import type { ToolDef } from '../tools'

export const TOOLS: ToolDef[] = [
  {
    id: 'run-action',
    name: 'Action Wizard',
    description: 'Build reusable multi-step actions (OCR, compress, watermark, protect…) that can ask for options and pause for instructions, then run them over many files, from the viewer or on a watched folder.',
    category: 'automate',
    icon: 'Workflow',
    input: { kind: 'any', multiple: true },
    endpoint: '/api/actions/run-adhoc',
    options: [
      {
        type: 'text',
        key: 'action_id',
        label: 'Saved action id',
        placeholder: 'Leave empty to use the steps below',
        help: 'Run one of your saved actions (open the Actions page to build and save them).',
      },
      {
        type: 'textarea',
        key: 'steps',
        label: 'Steps (JSON)',
        placeholder: '[{"endpoint": "/api/organize/rotate", "options": {"angle": 90}}, {"endpoint": "/api/optimize/compress"}]',
        help: 'Each step: endpoint, options, input_mode ("each" or "all") and stop_on_error. Instruction steps ({"kind": "instruction", "message": "..."}) are skipped here; run the action from the Actions page to pause at them.',
      },
      { type: 'text', key: 'naming', label: 'Output names', placeholder: '{name}_{action}', help: 'Tokens: {name} {action} {index} {date} {time} {output}. Empty keeps the action setting.' },
      { type: 'checkbox', key: 'zip', label: 'Package all outputs in one ZIP', default: false },
    ],
  },
]

export const TOOL_ORDER: string[] = ['run-action']
