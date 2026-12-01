/**
 * Types shared by the form designer (Prepare Form), the fill-in helpers, certificate signing,
 * the Signatures panel and the stamp library. Kept apart from store.ts so both the store and the
 * feature modules can import them without a cycle.
 */
import type { Align, BarcodeSpec, BorderStyle, FieldAction, FieldFontName, FieldVisibility, RectT } from './types'

/** Acrobat AF* format settings (also what POST /api/forms-pro/format takes). */
export interface FieldFormat {
  kind: 'none' | 'number' | 'percent' | 'date' | 'time' | 'zip' | 'zip4' | 'phone' | 'ssn' | 'mask' | 'custom'
  decimals?: number
  separator_style?: number
  negative_style?: number
  currency_symbol?: string
  currency_prepend?: boolean
  date_format?: string
  time_format?: string
  mask?: string
  format_script?: string | null
  keystroke_script?: string | null
}

export interface FieldCalculation {
  kind: 'predefined' | 'sfn' | 'custom'
  op?: 'sum' | 'product' | 'average' | 'min' | 'max'
  fields?: string[]
  /** Simplified field notation, for `kind: 'sfn'`. */
  expression?: string
  script?: string
}

export interface FieldValidation {
  kind: 'range' | 'custom'
  min?: number | null
  max?: number | null
  script?: string
}

/** One widget from GET /api/edit/field-details/{file_id}. */
export interface FieldDetail {
  name: string
  widget: number
  xref: number
  type: 'text' | 'checkbox' | 'radio' | 'combobox' | 'listbox' | 'signature' | 'button' | 'image' | 'barcode' | 'unknown'
  page: number
  rect: RectT
  value: string | boolean | string[] | null
  tooltip: string
  required: boolean
  readonly: boolean
  multiline: boolean
  max_len: number | null
  visibility: FieldVisibility
  font: FieldFontName
  font_size: number
  text_color: string
  border_color: string | null
  fill_color: string | null
  border_width: number
  border_style: BorderStyle
  align: Align
  tab_index: number | null
  options?: { value: string; label: string }[]
  export_value?: string
  signed?: boolean
  caption?: string
  action?: FieldAction | { type: 'other'; action?: string } | null
  barcode?: Partial<BarcodeSpec> | null
  format: FieldFormat | null
  validate: FieldValidation | null
  calculate: FieldCalculation | null
}

export interface FieldDetailsState {
  status: 'idle' | 'loading' | 'ready' | 'error'
  /** Version the details describe. */
  fileId: string | null
  fields: FieldDetail[]
  tabs: Record<string, 'rows' | 'columns' | 'structure' | null>
  calcOrder: string[]
  error: string | null
}

/** A fillable area proposed by POST /api/forms-pro/detect, shown as a ghost field. */
export interface FieldProposal {
  id: string
  page: number
  rect: RectT
  type: 'text' | 'multiline' | 'checkbox' | 'date' | 'signature'
  suggested_name: string
  label: string
  confidence: number
}

/** Where "Sign with certificate" puts the signature. */
export interface CertTarget {
  page: number
  /** Drawn rectangle (displayed-page points); absent for an invisible signature or an existing field. */
  rect?: RectT
  /** Empty signature field to sign. */
  fieldName?: string
  invisible?: boolean
}

/** Stamp chosen in the stamp library (GET /api/stamps/library). */
export interface StampPick {
  id: string
  label: string
  dynamic: boolean
  custom: boolean
  /** width / height of the preview image. */
  aspect: number
  /** A stamp uploaded into this browser (free plan, see localStamps.ts): placed as an image. */
  local?: { file_id: string; preview: string }
}

/** Last POST /api/certs/verify result for the active version. */
export interface SignatureCheckState {
  status: 'idle' | 'loading' | 'ready' | 'error'
  fileId: string | null
  data: VerifyResult | null
  error: string | null
}

export interface VerifyModification {
  revision: number
  kind: string
  signed_by: string | null
  allowed: boolean | null
  reason: string | null
}

export interface VerifiedSignature {
  field_name: string
  kind: 'approval' | 'certification' | 'document-timestamp'
  status: 'pass' | 'warn' | 'fail'
  revision: number
  reason?: string
  location?: string
  contact?: string
  name?: string
  subfilter?: string
  signer?: string | null
  certificate_subject?: string | null
  issuer?: string | null
  serial?: string | null
  self_signed?: boolean
  chain?: string[]
  intact?: boolean | null
  valid?: boolean
  trusted?: boolean
  coverage?: string | null
  entire_file?: boolean
  certification_level?: string | null
  modification_level?: string | null
  changes_allowed?: boolean | null
  changed_form_fields?: string[]
  modifications_after_signing?: VerifyModification[]
  signing_time?: string | null
  timestamp_time?: string | null
  timestamp_trusted?: boolean | null
  timestamp_authority?: string | null
  cert_valid_at_signing?: boolean | null
  ltv_enabled?: boolean
  md_algorithm?: string | null
  summary?: string
  trust_note?: string
  errors?: string[]
}

export interface VerifyResult {
  document: {
    signature_count: number
    certified: boolean
    certification_level: string | null
    total_revisions: number
    all_valid: boolean
  }
  signatures: VerifiedSignature[]
  count: number
  revisions: { index: number; byte_length: number; kind?: string; signed_by?: string | null; fields?: string[] }[]
}
