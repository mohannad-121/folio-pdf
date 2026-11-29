/**
 * Protect extras: security policies, certificate encryption and redaction codes.
 * Backend: backend/app/tools/policies.py (/api/policies/*). Policy and code-set management
 * (GET/POST/PUT/DELETE /api/policies, /api/policies/redaction-codes) is API-level; these tools
 * cover applying them to documents.
 */
import type { OptionField, ToolDef } from '../tools'

const CERT_ACCEPT = '.cer,.crt,.pem,.der,.p7b,.p7c'

const PRINT: OptionField = {
  type: 'select',
  key: 'print',
  label: 'Printing allowed',
  default: 'high',
  options: [
    { value: 'high', label: 'High resolution' },
    { value: 'low', label: 'Low resolution (150 dpi)' },
    { value: 'none', label: 'None' },
  ],
}

const MODIFY: OptionField = {
  type: 'select',
  key: 'modify',
  label: 'Changes allowed',
  default: 'all',
  options: [
    { value: 'all', label: 'Any except extracting pages' },
    { value: 'annotations', label: 'Commenting, filling in forms and signing' },
    { value: 'forms', label: 'Filling in forms and signing' },
    { value: 'assembly', label: 'Inserting, deleting and rotating pages' },
    { value: 'none', label: 'None' },
  ],
}

const ENCRYPTION: OptionField = {
  type: 'select',
  key: 'encryption',
  label: 'Encryption',
  default: 'aes-256',
  options: [
    { value: 'aes-256', label: 'AES-256 (Acrobat X and later)' },
    { value: 'aes-128', label: 'AES-128 (Acrobat 7 and later)' },
    { value: 'rc4-128', label: 'RC4-128 (legacy readers)' },
  ],
}

const CODE_SET: OptionField = {
  type: 'select',
  key: 'code_set',
  label: 'Code set',
  default: 'us-foia',
  options: [
    { value: 'us-foia', label: 'U.S. FOIA — (b)(1) … (b)(9)' },
    { value: 'us-privacy-act', label: 'U.S. Privacy Act — (d)(5), (j), (k)' },
    { value: 'uk-foia', label: 'UK FOIA 2000 — s.21 … s.44' },
    { value: 'gdpr-art9', label: 'GDPR special categories — Art. 9' },
  ],
  help: 'Supplies the descriptions shown in the redaction log.',
}

const CODES: OptionField = {
  type: 'text',
  key: 'codes',
  label: 'Redaction codes',
  placeholder: '(b)(6), (b)(7)(C)',
  help: 'Comma separated. Each redaction is labelled with these codes.',
}

const CUSTOM_CODE_SET: OptionField = {
  type: 'text',
  key: 'custom_code_set_id',
  label: 'Your code set id (optional)',
  placeholder: 'Saved custom code set id',
}

const CUSTOM_CODES: OptionField = {
  type: 'textarea',
  key: 'custom_codes',
  label: 'Extra codes (optional)',
  placeholder: 'HR-1 | Staff disciplinary matter\nLEGAL | Privileged legal advice',
  help: 'One per line: code | description.',
}

const SEARCH: OptionField[] = [
  { type: 'textarea', key: 'terms', label: 'Words or phrases', placeholder: 'One per line', help: 'Every occurrence is redacted.' },
  { type: 'checkbox', key: 'emails', label: 'Email addresses', default: false },
  { type: 'checkbox', key: 'phones', label: 'Phone numbers', default: false },
  { type: 'checkbox', key: 'ssn', label: 'U.S. Social Security numbers', default: false },
  { type: 'checkbox', key: 'credit_cards', label: 'Credit card numbers (Luhn-checked)', default: false },
  { type: 'checkbox', key: 'iban', label: 'IBANs', default: false },
  { type: 'text', key: 'regex', label: 'Regular expression (optional)', placeholder: '\\bCASE-\\d{6}\\b' },
  { type: 'checkbox', key: 'case_sensitive', label: 'Match case', default: false },
  { type: 'checkbox', key: 'whole_words', label: 'Whole words only', default: false },
  { type: 'pages', key: 'pages', label: 'Pages', default: 'all' },
]

const APPEARANCE: OptionField[] = [
  {
    type: 'select',
    key: 'overlay_text',
    label: 'Overlay text',
    default: 'codes',
    options: [
      { value: 'codes', label: 'Redaction codes' },
      { value: 'custom', label: 'Custom text' },
      { value: 'none', label: 'None (plain box)' },
    ],
  },
  { type: 'checkbox', key: 'use_code_descriptions', label: 'Show code descriptions instead of codes', default: false },
  { type: 'text', key: 'custom_text', label: 'Custom overlay text', placeholder: 'WITHHELD' },
  { type: 'color', key: 'fill_color', label: 'Box colour', default: '#000000' },
  { type: 'color', key: 'text_color', label: 'Text colour', default: '#FFFFFF' },
  { type: 'number', key: 'font_size', label: 'Font size (shrinks to fit)', min: 3, max: 72, step: 0.5, default: 10 },
]

const REASON: OptionField = { type: 'text', key: 'reason', label: 'Reason (for the log)', placeholder: 'Third-party personal data' }

const LOG: OptionField[] = [
  { type: 'checkbox', key: 'add_log_page', label: 'Append a redaction log page', default: false },
  { type: 'checkbox', key: 'export_log', label: 'Also export the log as CSV', default: false },
]

export const TOOLS: ToolDef[] = [
  {
    id: 'apply-security-policy',
    name: 'Apply Security Policy',
    description: 'Protect one or many PDFs with a saved security policy: passwords, permissions or recipients’ certificates in one step.',
    category: 'security',
    icon: 'ShieldCheck',
    input: { kind: 'pdf', multiple: true },
    endpoint: '/api/policies/apply',
    options: [
      {
        type: 'select',
        key: 'policy_id',
        label: 'Policy',
        default: 'builtin-restrict-editing-printing',
        options: [
          { value: 'builtin-restrict-editing-printing', label: 'Restrict editing and printing' },
          { value: 'builtin-view-only', label: 'View only' },
          { value: 'builtin-encrypt-for-recipients', label: 'Encrypt for recipients (certificates)' },
        ],
      },
      { type: 'text', key: 'custom_policy_id', label: 'Your saved policy id (optional)', help: 'Overrides the policy chosen above.' },
      { type: 'password', key: 'user_password', label: 'Open password (optional)', help: 'Password policies only. Leave empty to open without one.' },
      { type: 'password', key: 'owner_password', label: 'Permissions password (optional)', help: 'Generated and shown once if the policy has none.' },
      { type: 'file', key: 'recipient_cert_file_id', label: 'Recipient certificate', accept: CERT_ACCEPT, help: 'Certificate policies. A .p7b or multi-certificate .pem adds several recipients.' },
      { type: 'password', key: 'password', label: 'Current PDF password (if already protected)' },
    ],
  },
  {
    id: 'encrypt-certificate',
    name: 'Encrypt with Certificate',
    description: 'Lock a PDF to the people whose certificates you add: only their Digital IDs can open it, no password to share.',
    category: 'security',
    icon: 'FileKey',
    input: { kind: 'pdf' },
    endpoint: '/api/policies/encrypt-cert',
    options: [
      { type: 'file', key: 'recipient_cert_file_id', label: 'Recipient certificate(s)', accept: CERT_ACCEPT, help: '.cer/.crt/.pem/.der, or a .p7b bundle for several recipients.' },
      { type: 'text', key: 'recipient_ids', label: 'Trusted certificate ids (optional)', placeholder: 'Ids from your certificate store, comma separated' },
      PRINT,
      MODIFY,
      { type: 'checkbox', key: 'copy', label: 'Allow copying text and images', default: true },
      { type: 'checkbox', key: 'accessibility', label: 'Allow screen readers', default: true },
      ENCRYPTION,
      { type: 'checkbox', key: 'encrypt_metadata', label: 'Encrypt document metadata', default: true, help: 'Untick to keep metadata searchable by indexers.' },
      { type: 'checkbox', key: 'ignore_key_usage', label: 'Allow certificates not marked for encryption', default: false },
      { type: 'password', key: 'password', label: 'Current PDF password (if protected)' },
    ],
  },
  {
    id: 'decrypt-certificate',
    name: 'Open Certificate-Encrypted PDF',
    description: 'Remove certificate encryption with your Digital ID (.p12/.pfx) and get a normal, readable PDF.',
    category: 'security',
    icon: 'KeyRound',
    input: { kind: 'pdf' },
    endpoint: '/api/policies/decrypt-cert',
    options: [
      { type: 'file', key: 'p12_file_id', label: 'Your Digital ID', accept: '.p12,.pfx' },
      { type: 'password', key: 'p12_password', label: 'Digital ID password' },
    ],
  },
  {
    id: 'encryption-report',
    name: 'Encryption Report',
    description: 'See how a PDF is protected: method, key length, permissions, metadata and certificate recipients.',
    category: 'security',
    icon: 'ShieldQuestion',
    input: { kind: 'pdf' },
    endpoint: '/api/policies/encryption-report',
  },
  {
    id: 'redaction-codes',
    name: 'Redact with Codes',
    description: 'Permanently redact names, numbers or regions and label each box with FOIA, Privacy Act, UK FOIA or GDPR codes, with a redaction log.',
    category: 'security',
    icon: 'SquareDashedMousePointer',
    input: { kind: 'pdf' },
    endpoint: '/api/policies/redact-coded',
    options: [CODE_SET, CODES, CUSTOM_CODE_SET, CUSTOM_CODES, ...SEARCH, REASON, ...APPEARANCE, ...LOG, { type: 'password', key: 'password', label: 'PDF password (if protected)' }],
  },
  {
    id: 'find-redaction-occurrences',
    name: 'Find Text to Redact',
    description: 'List every occurrence of words or patterns with its page and context, and an id you can pick to mark for redaction.',
    category: 'security',
    icon: 'ScanSearch',
    input: { kind: 'pdf' },
    endpoint: '/api/policies/redact-search',
    options: [...SEARCH, { type: 'password', key: 'password', label: 'PDF password (if protected)' }],
  },
  {
    id: 'mark-for-redaction',
    name: 'Mark for Redaction',
    description: 'Add reviewable redaction marks labelled with codes; nothing is removed until the marks are applied.',
    category: 'security',
    icon: 'Highlighter',
    input: { kind: 'pdf' },
    endpoint: '/api/policies/redact-marks',
    options: [
      CODE_SET,
      CODES,
      CUSTOM_CODE_SET,
      CUSTOM_CODES,
      { type: 'textarea', key: 'occurrence_ids', label: 'Occurrence ids (optional)', placeholder: 'From Find Text to Redact, one per line', help: 'Mark only these occurrences.' },
      ...SEARCH,
      REASON,
      { type: 'text', key: 'author', label: 'Author', placeholder: 'Your name' },
      ...APPEARANCE,
      { type: 'password', key: 'password', label: 'PDF password (if protected)' },
    ],
  },
  {
    id: 'apply-redaction-marks',
    name: 'Apply Redaction Marks',
    description: 'Apply every pending redaction mark, permanently removing what is underneath, and produce the redaction log.',
    category: 'security',
    icon: 'Eraser',
    input: { kind: 'pdf' },
    endpoint: '/api/policies/redact-apply',
    options: [CODE_SET, CUSTOM_CODE_SET, ...LOG, { type: 'password', key: 'password', label: 'PDF password (if protected)' }],
  },
]

export const TOOL_ORDER: string[] = [
  'apply-security-policy',
  'encrypt-certificate',
  'decrypt-certificate',
  'encryption-report',
  'redaction-codes',
  'find-redaction-occurrences',
  'mark-for-redaction',
  'apply-redaction-marks',
]
