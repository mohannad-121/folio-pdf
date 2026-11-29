/**
 * AI tools (Acrobat AI Assistant, Generative Summary, AI writing, PDF Spaces, audio overviews,
 * document to presentation). Backend: backend/app/tools/ai.py (/api/ai/*), optional and off until an
 * AI provider is configured. Most cards land on the AI pages (pages/plugins/ai.tsx claims
 * /tools/ai-*); "Translate PDF with AI" uses the generic tool form.
 */
import type { ToolDef } from '../tools'

export const TOOLS: ToolDef[] = [
  {
    id: 'ai-assistant',
    name: 'AI Assistant',
    description: 'Chat with one or many PDFs and get answers with clickable page citations.',
    category: 'automate',
    icon: 'Sparkles',
    input: { kind: 'pdf', multiple: true },
    endpoint: '/api/ai/chat',
    featured: true,
  },
  {
    id: 'ai-summary',
    name: 'AI Summary',
    description: 'Generative summaries with section summaries, outline and key insights, contract obligations, or meeting action items from PDFs and transcripts (.vtt, .srt, .docx).',
    category: 'automate',
    icon: 'ListChecks',
    input: { kind: 'pdf' },
    endpoint: '/api/ai/summary',
  },
  {
    id: 'ai-rewrite',
    name: 'AI Writing',
    description: 'Rewrite, simplify, shorten, change the tone of or translate any passage.',
    category: 'automate',
    icon: 'PenLine',
    input: { kind: 'pdf' },
    endpoint: '/api/ai/rewrite',
  },
  {
    id: 'ai-translate',
    name: 'Translate PDF with AI',
    description: 'Translate every text block in place, keeping the layout, or make a side-by-side bilingual PDF.',
    category: 'automate',
    icon: 'Languages',
    input: { kind: 'pdf' },
    endpoint: '/api/ai/translate-document',
    options: [
      { type: 'text', key: 'target_language', label: 'Translate into', default: 'Spanish', placeholder: 'e.g. French, Japanese, Arabic' },
      { type: 'pages', key: 'pages', label: 'Pages', default: 'all' },
      { type: 'checkbox', key: 'bilingual', label: 'Side-by-side bilingual PDF', default: false },
    ],
  },
  {
    id: 'ai-actions',
    name: 'Ask AM PDF Editor to do it',
    description: 'Describe edits in plain words (restyle or replace text, watermark, page numbers, bookmarks, OCR, redact, convert…) for one or several PDFs; review the plan, then run it.',
    category: 'automate',
    icon: 'Wand',
    input: { kind: 'pdf', multiple: true },
    endpoint: '/api/ai/actions/plan',
  },
  {
    id: 'ai-redact',
    name: 'AI redaction finder',
    description: 'Describe sensitive content in plain words, review every match and redact permanently.',
    category: 'security',
    icon: 'EyeOff',
    input: { kind: 'pdf' },
    endpoint: '/api/ai/redact-suggest',
  },
  {
    id: 'ai-audio-overview',
    name: 'Audio overview',
    description: 'Listen to a document as a two-host podcast or a short brief, with chapters and a transcript.',
    category: 'automate',
    icon: 'Headphones',
    input: { kind: 'pdf' },
    endpoint: '/api/ai/audio-overview',
  },
  {
    id: 'ai-slides',
    name: 'PDF to presentation (AI)',
    description: 'Turn a document into a branded PowerPoint deck with speaker notes and charts, plus a PDF handout.',
    category: 'automate',
    icon: 'Presentation',
    input: { kind: 'pdf' },
    endpoint: '/api/ai/slides',
  },
  {
    id: 'pdf-spaces',
    name: 'PDF Spaces',
    description: 'Collect PDFs, web pages and notes in a shared workspace and ask questions across all of them.',
    category: 'collaborate',
    icon: 'FolderKanban',
    input: { kind: 'pdf', multiple: true },
    endpoint: '/api/ai/spaces',
  },
]

export const TOOL_ORDER: string[] = TOOLS.map((t) => t.id)
