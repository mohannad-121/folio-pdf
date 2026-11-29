/**
 * Certificates: digital ID store, trusted identities, certified PDFs (DocMDP), PAdES signatures,
 * document timestamps, LTV, electronic seals, advanced validation and signed revisions.
 * Backend: backend/app/tools/certificates.py (/api/certs/*).
 */
import type { OptionField, ToolDef } from '../tools'

const ID_FIELDS: OptionField[] = [
  {
    type: 'file',
    key: 'p12_file_id',
    label: 'Digital ID file (.p12 / .pfx)',
    accept: '.p12,.pfx',
    help: 'Leave empty to use the default digital ID from your ID store.',
  },
  { type: 'text', key: 'id', label: 'Stored digital ID', placeholder: 'default', help: 'Empty = your default ID. Copy an ID from Digital IDs & trusted identities (/tools/digital-ids) to use another one.' },
  { type: 'password', key: 'password', label: 'Digital ID password', help: 'Used only to unlock the key for this signature; never stored.' },
]

const PLACEMENT_FIELDS: OptionField[] = [
  { type: 'number', key: 'page', label: 'Page', min: 0, step: 1, default: 0, help: '0 = last page.' },
  { type: 'text', key: 'rect', label: 'Signature box (pt)', placeholder: '350, 720, 560, 790', help: 'x0, y0, x1, y1 from the top-left corner. Empty = bottom right.' },
  { type: 'text', key: 'field_name', label: 'Signature field', placeholder: 'Signature1', help: 'Sign an existing empty signature field, or name the new one.' },
]

const DETAIL_FIELDS: OptionField[] = [
  { type: 'text', key: 'reason', label: 'Reason', placeholder: 'I approve this document' },
  { type: 'text', key: 'location', label: 'Location', placeholder: 'London, UK' },
  { type: 'text', key: 'contact', label: 'Contact info', placeholder: 'ada@example.com' },
]

const APPEARANCE_FIELDS: OptionField[] = [
  { type: 'file', key: 'logo_file_id', label: 'Logo (optional)', accept: '.png,.jpg,.jpeg', help: 'Shown faded behind the signature text.' },
  { type: 'textarea', key: 'text_lines', label: 'Extra text lines', placeholder: 'Head of Finance\nAcme Ltd.' },
  { type: 'checkbox', key: 'show_name', label: 'Show signer name', default: true },
  { type: 'checkbox', key: 'show_date', label: 'Show date', default: true },
  { type: 'checkbox', key: 'show_reason', label: 'Show reason', default: true },
  { type: 'checkbox', key: 'show_location', label: 'Show location', default: true },
  { type: 'checkbox', key: 'show_distinguished_name', label: 'Show distinguished name', default: false },
]

const PROFILE: OptionField = {
  type: 'select',
  key: 'profile',
  label: 'Signature format',
  default: 'pades-b',
  options: [
    { value: 'pades-b', label: 'PAdES B-B (CAdES, recommended)' },
    { value: 'pades-t', label: 'PAdES B-T (with trusted timestamp)' },
    { value: 'pades-lt', label: 'PAdES B-LT (timestamp + long-term validation)' },
    { value: 'pades-lta', label: 'PAdES B-LTA (B-LT + archival document timestamp)' },
    { value: 'adbe', label: 'Adobe PKCS#7 detached (legacy)' },
  ],
  help: 'B-T and above need a timestamp authority.',
}

const TSA_FIELDS: OptionField[] = [
  { type: 'text', key: 'timestamp_url', label: 'Timestamp authority (TSA) URL', placeholder: 'http://timestamp.digicert.com', help: 'Empty = server default (FOLIO_TSA_URL). Type "none" for no timestamp.' },
  { type: 'checkbox', key: 'ltv', label: 'Enable long-term validation (LTV)', default: false, help: 'Embeds certificates and revocation data so the signature stays verifiable.' },
]

const SIGN_COMMON: OptionField[] = [
  ...ID_FIELDS,
  { type: 'checkbox', key: 'visible', label: 'Visible signature', default: true },
  ...PLACEMENT_FIELDS,
  ...DETAIL_FIELDS,
  PROFILE,
  ...TSA_FIELDS,
  ...APPEARANCE_FIELDS,
  { type: 'password', key: 'file_password', label: 'PDF password (if encrypted)' },
]

export const TOOLS: ToolDef[] = [
  {
    id: 'certify-pdf',
    name: 'Certify PDF',
    description: 'Add a certifying signature that locks the document and states which later changes (form filling, comments) are allowed.',
    category: 'forms-sign',
    icon: 'BadgeCheck',
    input: { kind: 'pdf' },
    endpoint: '/api/certs/certify',
    options: [
      {
        type: 'select',
        key: 'level',
        label: 'Allowed changes after certifying',
        default: 'form-fill',
        options: [
          { value: 'no-changes', label: 'No changes allowed' },
          { value: 'form-fill', label: 'Form filling and signing' },
          { value: 'form-fill-and-annotations', label: 'Form filling, signing and commenting' },
        ],
      },
      {
        type: 'text',
        key: 'add_signature_fields',
        label: 'Prepare signature fields for later signers',
        placeholder: 'Approver, Reviewer',
        help: 'Comma-separated names. On a certified document, later visible signatures must go into prepared fields.',
      },
      ...SIGN_COMMON,
    ],
  },
  {
    id: 'sign-pro',
    name: 'Sign with Certificate',
    description: 'Apply a certificate signature (PAdES, timestamps, LTV, invisible or in an existing field) without breaking earlier signatures.',
    category: 'forms-sign',
    icon: 'FileSignature',
    input: { kind: 'pdf' },
    endpoint: '/api/certs/sign',
    options: SIGN_COMMON,
  },
  {
    id: 'electronic-seal',
    name: 'Electronic Seal',
    description: 'Seal many PDFs at once with your organisation’s digital ID.',
    category: 'forms-sign',
    icon: 'Stamp',
    input: { kind: 'pdf', multiple: true },
    endpoint: '/api/certs/seal',
    options: [
      ...ID_FIELDS,
      { type: 'text', key: 'reason', label: 'Reason', default: 'Electronic seal' },
      { type: 'checkbox', key: 'visible', label: 'Visible seal', default: true },
      ...PLACEMENT_FIELDS.slice(0, 2),
      PROFILE,
      ...TSA_FIELDS,
      ...APPEARANCE_FIELDS.slice(0, 2),
    ],
  },
  {
    id: 'timestamp-pdf',
    name: 'Timestamp PDF',
    description: 'Add a trusted RFC 3161 document timestamp that proves the PDF existed unchanged at this moment.',
    category: 'forms-sign',
    icon: 'FileClock',
    input: { kind: 'pdf' },
    endpoint: '/api/certs/timestamp',
    options: [
      { type: 'text', key: 'tsa_url', label: 'Timestamp authority (TSA) URL', placeholder: 'http://timestamp.digicert.com', help: 'Empty = server default (FOLIO_TSA_URL).' },
      { type: 'text', key: 'tsa_username', label: 'TSA username (optional)' },
      { type: 'password', key: 'tsa_password', label: 'TSA password (optional)' },
      { type: 'checkbox', key: 'ltv', label: 'Embed validation data for the timestamp', default: false },
      { type: 'password', key: 'file_password', label: 'PDF password (if encrypted)' },
    ],
  },
  {
    id: 'ltv-update',
    name: 'Add Long-Term Validation',
    description: 'Embed certificates and OCSP/CRL revocation data for existing signatures so they stay verifiable for years.',
    category: 'forms-sign',
    icon: 'ShieldPlus',
    input: { kind: 'pdf' },
    endpoint: '/api/certs/ltv-update',
    options: [
      { type: 'checkbox', key: 'allow_fetching', label: 'Fetch OCSP / CRL data online', default: true },
      { type: 'checkbox', key: 'use_trust_store', label: 'Use my trusted identities', default: true },
      { type: 'text', key: 'tsa_url', label: 'Archival timestamp TSA (optional)', placeholder: 'http://timestamp.digicert.com', help: 'Adds or renews a document timestamp after the validation data (PAdES B-LTA).' },
      { type: 'password', key: 'file_password', label: 'PDF password (if encrypted)' },
    ],
  },
  {
    id: 'verify-pro',
    name: 'Validate Signatures',
    description: 'Check every signature against your trusted identities: integrity, certification level, changes after signing, timestamps and LTV.',
    category: 'forms-sign',
    icon: 'ShieldCheck',
    input: { kind: 'pdf' },
    endpoint: '/api/certs/verify',
    options: [
      { type: 'checkbox', key: 'use_trust_store', label: 'Use my trusted identities', default: true },
      { type: 'checkbox', key: 'public_tsa_roots', label: 'Trust public timestamp authorities', default: true },
      { type: 'checkbox', key: 'allow_fetching', label: 'Check revocation online', default: false },
      { type: 'password', key: 'password', label: 'PDF password (if encrypted)' },
    ],
  },
  {
    id: 'digital-ids',
    name: 'Add Digital ID',
    description: 'Store a .p12 / .pfx digital ID (encrypted on the server) so you can sign and certify without uploading it each time.',
    category: 'forms-sign',
    icon: 'IdCard',
    input: { kind: 'any' },
    endpoint: '/api/certs/ids',
    options: [
      { type: 'text', key: 'name', label: 'Name', placeholder: 'Work ID' },
      { type: 'password', key: 'password', label: 'Digital ID password', help: 'Checked now and never stored; you will enter it when signing.' },
      { type: 'checkbox', key: 'make_default', label: 'Make this my default ID', default: false },
    ],
  },
  {
    id: 'trust-store',
    name: 'Add Trusted Certificate',
    description: 'Trust a certificate (.cer, .pem, .p7b) or the signers of a signed PDF so their signatures validate as trusted.',
    category: 'forms-sign',
    icon: 'Fingerprint',
    input: { kind: 'any' },
    endpoint: '/api/certs/trust',
    options: [
      { type: 'checkbox', key: 'trust_signatures', label: 'Trust for signatures', default: true },
      { type: 'checkbox', key: 'trust_certified_documents', label: 'Trust for certified documents', default: false },
      { type: 'checkbox', key: 'trust_dynamic_content', label: 'Allow dynamic content', default: false },
      { type: 'checkbox', key: 'trust_javascript', label: 'Allow embedded JavaScript', default: false },
      { type: 'checkbox', key: 'include_chain', label: 'Also trust root certificates found in the PDF', default: false },
      { type: 'password', key: 'password', label: 'PDF password (if encrypted)' },
    ],
  },
  {
    id: 'signature-revisions',
    name: 'Signed Revisions',
    description: 'List every incremental revision of a signed PDF and save the exact version each signer signed.',
    category: 'review',
    icon: 'History',
    input: { kind: 'pdf' },
    endpoint: '/api/certs/revisions/extract',
    options: [
      { type: 'number', key: 'index', label: 'Revision', min: -50, step: 1, help: '1 = original. Negative counts from the end. Empty = every revision.' },
      { type: 'password', key: 'password', label: 'PDF password (if encrypted)' },
    ],
  },
  {
    id: 'revision-diff',
    name: 'Compare Revisions',
    description: 'See what changed between two revisions of a PDF: page text, drawings, images, comments and form-field values.',
    category: 'review',
    icon: 'GitCompareArrows',
    input: { kind: 'pdf' },
    endpoint: '/api/certs/revisions/diff',
    options: [
      { type: 'number', key: 'a', label: 'From revision', min: -50, step: 1, help: 'Empty = the revision before "To".' },
      { type: 'number', key: 'b', label: 'To revision', min: -50, step: 1, help: 'Empty = the current revision.' },
      { type: 'password', key: 'password', label: 'PDF password (if encrypted)' },
    ],
  },
]

export const TOOL_ORDER: string[] = [
  'sign-pro',
  'certify-pdf',
  'verify-pro',
  'electronic-seal',
  'timestamp-pdf',
  'ltv-update',
  'digital-ids',
  'trust-store',
  'signature-revisions',
  'revision-diff',
]
