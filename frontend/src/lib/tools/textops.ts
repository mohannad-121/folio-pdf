/**
 * Text operations: find, find & replace and spell check (backend: app/tools/textops.py).
 * Merged into the catalog by the `lib/tools/*.ts` glob in tools.ts.
 */
import type { OptionField, ToolDef } from '../tools'

const MATCHING: OptionField[] = [
  { type: 'checkbox', key: 'case_sensitive', label: 'Match case', default: false },
  { type: 'checkbox', key: 'whole_word', label: 'Whole words only', default: false },
  { type: 'checkbox', key: 'regex', label: 'Regular expression', default: false, help: 'Python syntax; use \\1 in the replacement for groups.' },
]

export const TOOLS: ToolDef[] = [
  {
    id: 'find-replace',
    name: 'Find & Replace',
    description: 'Replace words or phrases everywhere in a PDF, keeping the original font (the embedded typeface, or an installed copy of the same family), size and colour.',
    category: 'edit',
    icon: 'Replace',
    input: { kind: 'pdf' },
    endpoint: '/api/textops/replace',
    options: [
      { type: 'text', key: 'find', label: 'Find', placeholder: 'Text to find' },
      { type: 'text', key: 'replace', label: 'Replace with', placeholder: 'Leave empty to delete the text' },
      { type: 'pages', key: 'pages', label: 'Pages', default: 'all' },
      { type: 'number', key: 'max_replacements', label: 'Maximum replacements', min: 1, step: 1, help: 'Leave empty to replace every match.' },
      { type: 'color', key: 'color', label: 'Text colour override' },
      ...MATCHING,
      { type: 'checkbox', key: 'keep_font_size', label: 'Keep the original font size', default: true, help: 'Off: scale the replacement to fill the space of the original text.' },
      { type: 'checkbox', key: 'shrink_to_fit', label: 'Shrink longer replacements to fit', default: true },
    ],
  },
  {
    id: 'find',
    name: 'Find Text',
    description: 'Search a PDF for words, phrases or patterns and list every match with its page and position.',
    category: 'edit',
    icon: 'TextSearch',
    input: { kind: 'pdf' },
    endpoint: '/api/textops/find',
    options: [
      { type: 'text', key: 'find', label: 'Find', placeholder: 'Text or pattern' },
      { type: 'pages', key: 'pages', label: 'Pages', default: 'all' },
      ...MATCHING,
    ],
  },
  {
    id: 'spell-check',
    name: 'Spell Check',
    description: 'Check the spelling of a PDF and get suggested corrections for every misspelled word.',
    category: 'edit',
    icon: 'SpellCheck',
    input: { kind: 'pdf' },
    endpoint: '/api/textops/spellcheck',
    options: [
      {
        type: 'select',
        key: 'language',
        label: 'Language',
        default: 'en',
        options: [
          { value: 'en', label: 'English' },
          { value: 'es', label: 'Spanish' },
          { value: 'fr', label: 'French' },
          { value: 'de', label: 'German' },
          { value: 'it', label: 'Italian' },
          { value: 'pt', label: 'Portuguese' },
          { value: 'nl', label: 'Dutch' },
          { value: 'ru', label: 'Russian' },
          { value: 'ar', label: 'Arabic' },
          { value: 'fa', label: 'Persian' },
          { value: 'lv', label: 'Latvian' },
          { value: 'eu', label: 'Basque' },
        ],
      },
      { type: 'pages', key: 'pages', label: 'Pages', default: 'all' },
      { type: 'textarea', key: 'ignore_words', label: 'Ignore words', placeholder: 'AM PDF Editor, PyMuPDF, ...', help: 'Comma or newline separated. Product names, people, places.' },
      { type: 'number', key: 'max_suggestions', label: 'Suggestions per word', min: 1, max: 10, step: 1, default: 5 },
      { type: 'checkbox', key: 'ignore_uppercase', label: 'Ignore words in ALL CAPS', default: true },
      { type: 'checkbox', key: 'ignore_capitalized', label: 'Ignore Capitalized words', default: false, help: 'Skips likely names.' },
    ],
  },
  {
    id: 'spell-check-fix',
    name: 'Fix Spelling',
    description: 'Apply spelling corrections to a PDF in place, matching the font, size and colour of the original words.',
    category: 'edit',
    icon: 'SpellCheck2',
    input: { kind: 'pdf' },
    endpoint: '/api/textops/spellcheck/fix',
    options: [
      {
        type: 'textarea',
        key: 'corrections',
        label: 'Corrections',
        placeholder: 'teh = the\nrecieve = receive\n2: definately = definitely',
        help: 'One per line as "wrong = right". Prefix a page number ("2: ...") to fix only that page; whole words only.',
      },
      { type: 'color', key: 'color', label: 'Text colour override' },
      { type: 'checkbox', key: 'case_sensitive', label: 'Match case', default: false },
      { type: 'checkbox', key: 'match_case', label: 'Keep capitalisation', default: true, help: 'A lowercase correction for "Teh" becomes "The".' },
      { type: 'checkbox', key: 'keep_font_size', label: 'Keep the original font size', default: true },
      { type: 'checkbox', key: 'shrink_to_fit', label: 'Shrink longer corrections to fit', default: true },
    ],
  },
]

export const TOOL_ORDER: string[] = ['find-replace', 'find', 'spell-check', 'spell-check-fix']
