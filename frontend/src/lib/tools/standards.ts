/**
 * PDF standards: compliance checker (PDF/A, PDF/X, PDF/UA, PDF/E, optional veraPDF), PDF/X output,
 * PDF/UA and PDF/E declaration, and ICC output intents.
 * Backend: backend/app/tools/standards.py (/api/standards/*). PDF/A conversion is the existing
 * 'pdf-to-pdfa' tool (/api/convert/pdf-to-pdfa).
 */
import type { OptionField, ToolDef } from '../tools'

const OUTPUT_INTENTS = [
  { value: 'sRGB', label: 'sRGB IEC61966-2.1 (built in)' },
  { value: 'FOGRA39', label: 'Coated FOGRA39 (Europe, needs FOGRA39.icc on the server)' },
  { value: 'SWOP', label: 'U.S. Web Coated SWOP (needs SWOP.icc on the server)' },
  { value: 'custom', label: 'Custom ICC profile (upload below)' },
]

const ICC_FILE: OptionField = {
  type: 'file',
  key: 'icc_file_id',
  label: 'Custom ICC profile',
  accept: '.icc,.icm',
  help: 'Only used with “Custom ICC profile”: the printer’s output profile (RGB, CMYK or gray).',
}

const PASSWORD: OptionField = { type: 'password', key: 'password', label: 'PDF password (if protected)' }

export const TOOLS: ToolDef[] = [
  {
    id: 'check-standards',
    name: 'Check PDF Standards',
    description: 'Check a PDF against the PDF/A, PDF/X, PDF/UA or PDF/E standard it claims, rule by rule, with veraPDF when it is installed.',
    category: 'review',
    icon: 'BadgeCheck',
    input: { kind: 'pdf' },
    endpoint: '/api/standards/check',
    options: [
      {
        type: 'select',
        key: 'standard',
        label: 'Check against',
        default: 'auto',
        options: [
          { value: 'auto', label: 'Auto: every standard the file claims' },
          { value: 'pdfa-1b', label: 'PDF/A-1b' },
          { value: 'pdfa-1a', label: 'PDF/A-1a' },
          { value: 'pdfa-2b', label: 'PDF/A-2b' },
          { value: 'pdfa-2u', label: 'PDF/A-2u' },
          { value: 'pdfa-2a', label: 'PDF/A-2a' },
          { value: 'pdfa-3b', label: 'PDF/A-3b' },
          { value: 'pdfa-3u', label: 'PDF/A-3u' },
          { value: 'pdfa-3a', label: 'PDF/A-3a' },
          { value: 'pdfx-1a', label: 'PDF/X-1a' },
          { value: 'pdfx-3', label: 'PDF/X-3' },
          { value: 'pdfx-4', label: 'PDF/X-4' },
          { value: 'pdfua-1', label: 'PDF/UA-1 (accessibility)' },
          { value: 'pdfe-1', label: 'PDF/E-1 (engineering)' },
        ],
        help: 'Auto checks what the XMP metadata declares; with no claim it checks PDF/A-2b, PDF/X-4 and PDF/UA-1.',
      },
      {
        type: 'checkbox',
        key: 'use_verapdf',
        label: 'Also run veraPDF if installed',
        default: true,
        help: 'veraPDF is the reference ISO validator for PDF/A and PDF/UA; its verdict takes precedence.',
      },
      PASSWORD,
    ],
  },
  {
    id: 'pdf-to-pdfx',
    name: 'PDF to PDF/X',
    description: 'Make a print-ready PDF/X-1a, X-3 or X-4 file with embedded fonts, an ICC output intent and trim boxes.',
    category: 'convert-from',
    icon: 'Printer',
    input: { kind: 'pdf' },
    endpoint: '/api/standards/pdfx',
    options: [
      {
        type: 'select',
        key: 'flavor',
        label: 'PDF/X version',
        default: 'x-4',
        options: [
          { value: 'x-4', label: 'PDF/X-4 (keeps transparency and live colour)' },
          { value: 'x-3', label: 'PDF/X-3 (flattened, colour-managed)' },
          { value: 'x-1a', label: 'PDF/X-1a (flattened, CMYK + spot only)' },
        ],
      },
      {
        type: 'select',
        key: 'output_intent',
        label: 'Output intent (printing condition)',
        default: 'sRGB',
        options: OUTPUT_INTENTS,
        help: 'PDF/X-1a needs a CMYK condition. Ask your print provider which one to use.',
      },
      ICC_FILE,
      { type: 'text', key: 'title', label: 'Document title', placeholder: 'Spring catalogue', help: 'PDF/X requires a title; defaults to the current title or the file name.' },
      { type: 'checkbox', key: 'trapped', label: 'File is already trapped', default: false, help: 'Sets /Trapped True. Leave off unless trapping was applied.' },
      PASSWORD,
    ],
  },
  {
    id: 'declare-pdfua',
    name: 'Declare PDF/UA',
    description: 'Check a tagged PDF against PDF/UA-1, then set its title, language and PDF/UA identification.',
    category: 'review',
    icon: 'Accessibility',
    input: { kind: 'pdf' },
    endpoint: '/api/standards/pdfua/declare',
    options: [
      { type: 'text', key: 'title', label: 'Document title', placeholder: 'Annual report 2026', help: 'Written to XMP dc:title and shown in the viewer title bar.' },
      { type: 'text', key: 'lang', label: 'Language', placeholder: 'en-US', help: 'BCP 47 language tag of the main text, e.g. en-US, de, fr-CA.' },
      {
        type: 'checkbox',
        key: 'force',
        label: 'Declare even if checks fail',
        default: false,
        help: 'Not recommended: a false PDF/UA claim misleads assistive technology users.',
      },
      PASSWORD,
    ],
  },
  {
    id: 'declare-pdfe',
    name: 'Declare PDF/E',
    description: 'Check an engineering document against PDF/E-1 basics and mark it as PDF/E-1 (3D and attachments allowed).',
    category: 'review',
    icon: 'DraftingCompass',
    input: { kind: 'pdf' },
    endpoint: '/api/standards/pdfe/declare',
    options: [
      { type: 'text', key: 'title', label: 'Document title (optional)', placeholder: 'Drawing A-101' },
      { type: 'checkbox', key: 'force', label: 'Declare even if checks fail', default: false },
      PASSWORD,
    ],
  },
  {
    id: 'set-output-intent',
    name: 'Set Output Intent',
    description: 'Embed an ICC output intent (sRGB, FOGRA39, SWOP or your own profile) for PDF/A and PDF/X workflows.',
    category: 'production',
    icon: 'Palette',
    input: { kind: 'pdf' },
    endpoint: '/api/standards/output-intent',
    options: [
      { type: 'select', key: 'profile', label: 'Profile', default: 'sRGB', options: OUTPUT_INTENTS },
      ICC_FILE,
      {
        type: 'select',
        key: 'subtype',
        label: 'Intent type',
        default: 'all',
        options: [
          { value: 'all', label: 'PDF/A and PDF/X (one shared profile)' },
          { value: 'GTS_PDFA1', label: 'PDF/A only (GTS_PDFA1)' },
          { value: 'GTS_PDFX', label: 'PDF/X only (GTS_PDFX)' },
          { value: 'ISO_PDFE1', label: 'PDF/E only (ISO_PDFE1)' },
        ],
      },
      { type: 'text', key: 'identifier', label: 'Output condition identifier (optional)', placeholder: 'FOGRA39', help: 'Overrides the registered name, e.g. for a custom profile.' },
      { type: 'text', key: 'condition', label: 'Output condition description (optional)' },
      { type: 'checkbox', key: 'replace', label: 'Replace existing intents of this type', default: true },
      PASSWORD,
    ],
  },
]
