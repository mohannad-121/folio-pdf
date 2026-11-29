/**
 * AI Assistant page (/assistant and the AI tool cards): pick documents, then chat with citations,
 * summarize, rewrite / translate, run natural-language actions, listen to an audio overview or
 * turn the document into slides.
 */
import { useEffect, useState } from 'react'
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { FolderKanban, Headphones, ListChecks, MessageSquareText, PenLine, Presentation, Sparkles, Wand } from 'lucide-react'
import clsx from 'clsx'
import { Card, EmptyState, Segmented, Skeleton } from '../../../components/ui'
import { getFile } from '../../../lib/api'
import { categoryAccent } from '../../../lib/theme'
import ActionsTab from './ActionsTab'
import AssistantPanel from './AssistantPanel'
import AudioTab from './AudioTab'
import DocPicker, { toPicked, type PickedDoc } from './DocPicker'
import SlidesTab from './SlidesTab'
import SummaryTab from './SummaryTab'
import { ErrorNote, LanguageSelect, SetupScreen, useAiStatus } from './ui'
import WritingTab, { RewriteBox } from './WritingTab'
import { useT } from '../../../lib/i18n'

type Tab = 'chat' | 'summary' | 'writing' | 'actions' | 'audio' | 'slides'

const PATH_TABS: Record<string, Tab> = {
  'ai-summary': 'summary',
  'ai-rewrite': 'writing',
  'ai-translate': 'writing',
  'ai-actions': 'actions',
  'ai-redact': 'actions',
  'ai-audio-overview': 'audio',
  'ai-slides': 'slides',
}

export default function AssistantPage() {
  const tr = useT()
  const accent = categoryAccent('automate')
  const location = useLocation()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const { status, error } = useAiStatus()
  const toolId = location.pathname.split('/').pop() ?? ''
  const [tab, setTab] = useState<Tab>((params.get('tab') as Tab | null) ?? PATH_TABS[toolId] ?? 'chat')
  const [docs, setDocs] = useState<PickedDoc[]>([])
  const [language, setLanguage] = useState('')

  // ?file=<id> (e.g. from the viewer) preselects a document
  useEffect(() => {
    const fid = params.get('file')
    if (!fid || docs.some((d) => d.file_id === fid)) return
    getFile(fid)
      .then((f) => setDocs((d) => [toPicked(f), ...d.filter((x) => x.file_id !== f.file_id)]))
      .catch(() => undefined)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params])

  const changeTab = (t: Tab) => {
    setTab(t)
    const p = new URLSearchParams(params)
    p.set('tab', t)
    setParams(p, { replace: true })
  }

  const primary = docs[0]
  const multi = tab === 'chat'

  return (
    <div className="mx-auto max-w-6xl px-4 py-8 sm:py-10" style={accent.style}>
      <header className="mb-6 flex flex-wrap items-center gap-4">
        <span className={clsx('grid size-12 place-items-center rounded-2xl', accent.tile)}>
          <Sparkles size={24} aria-hidden="true" />
        </span>
        <div className="min-w-0 flex-1">
          <h1 className="text-title text-2xl">{tr('ai.assistantPage.aiAssistant')}</h1>
          <p className="text-sm text-muted">{tr('ai.assistantPage.askQuestionsWithPageCitations')}</p>
        </div>
        <Link to="/spaces" className="inline-flex h-9 items-center gap-2 rounded-lg border border-border-strong bg-surface px-3 text-sm hover:bg-surface-2">
          <FolderKanban size={16} aria-hidden="true" /> {tr('ai.assistantPage.pdfSpaces')}
        </Link>
      </header>

      {error && <ErrorNote className="mb-4">{error}</ErrorNote>}
      {status === null && !error ? (
        <div className="space-y-3">
          <Skeleton className="h-12 rounded-xl" />
          <Skeleton className="h-64 rounded-2xl" />
        </div>
      ) : status && !status.enabled ? (
        <SetupScreen status={status} />
      ) : (
        <div className="grid gap-6 lg:grid-cols-[18rem_1fr]">
          <aside className="space-y-4">
            <Card padding="sm">
              <DocPicker docs={multi ? docs : docs.slice(0, 1)} onChange={setDocs} max={multi ? 20 : 1} label={multi ? tr('ai.assistantPage.documentsUpTo20') : tr('common.document')} />
            </Card>
            {tab === 'chat' && (
              <Card padding="sm">
                <LanguageSelect value={language} onChange={setLanguage} label={tr('ai.assistantPage.answerLanguage')} />
              </Card>
            )}
            {status?.quota && status.quota.limit !== null && (
              <p className="px-1 text-xs text-muted">
                {tr('ai.assistantPage.aiAllowanceThisMonthUsed', { used: status.quota.used.toLocaleString(), limit: status.quota.limit.toLocaleString() })}
              </p>
            )}
            {status?.provider && (
              <p className="px-1 text-xs text-muted">
                {status.provider === 'ollama' ? tr('ai.assistantPage.runningLocallyWithOllama') : tr('ai.assistantPage.poweredByClaude')} · {status.model}
              </p>
            )}
          </aside>

          <div className="min-w-0 space-y-4">
            <Segmented<Tab>
              value={tab}
              onChange={changeTab}
              aria-label={tr('ai.assistantPage.assistantTools')}
              className="max-w-full overflow-x-auto"
              options={[
                { value: 'chat', label: tr('ai.assistantPage.chat'), icon: <MessageSquareText size={14} /> },
                { value: 'summary', label: tr('ai.assistantPage.summary'), icon: <ListChecks size={14} /> },
                { value: 'writing', label: tr('ai.assistantPage.writing'), icon: <PenLine size={14} /> },
                { value: 'actions', label: tr('common.actions'), icon: <Wand size={14} /> },
                { value: 'audio', label: tr('common.audio'), icon: <Headphones size={14} /> },
                { value: 'slides', label: tr('ai.assistantPage.slides'), icon: <Presentation size={14} /> },
              ]}
            />
            <Card className="min-h-[28rem]">
              {!primary && tab !== 'writing' ? (
                <EmptyState icon={<Sparkles />} title={tr('ai.assistantPage.chooseADocument')} description={tr('ai.assistantPage.uploadAPdfOrPick')} />
              ) : tab === 'chat' ? (
                <AssistantPanel
                  className="h-[70vh]"
                  fileId={docs.length === 1 ? primary.file_id : undefined}
                  fileIds={docs.length > 1 ? docs.map((d) => d.file_id) : undefined}
                  language={language || null}
                  onOutput={(fid) => navigate(`/view/${fid}`)}
                />
              ) : tab === 'summary' ? (
                <SummaryTab key={primary.file_id} fileId={primary.file_id} />
              ) : tab === 'writing' ? (
                primary ? <WritingTab key={primary.file_id} fileId={primary.file_id} /> : <WritingTabNoDoc />
              ) : tab === 'actions' ? (
                <ActionsTab key={primary.file_id} fileId={primary.file_id} fileIds={docs.length > 1 ? docs.map((d) => d.file_id) : undefined} />
              ) : tab === 'audio' ? (
                <AudioTab key={primary.file_id} fileId={primary.file_id} />
              ) : (
                <SlidesTab key={primary.file_id} fileId={primary.file_id} />
              )}
            </Card>
          </div>
        </div>
      )}
    </div>
  )
}



function WritingTabNoDoc() {
  const tr = useT()
  return (
    <div className="max-w-2xl">
      <h2 className="mb-3 text-base font-semibold">{tr('ai.assistantPage.rewriteAPassage')}</h2>
      <RewriteBox />
      <p className="mt-6 text-sm text-muted">{tr('ai.assistantPage.chooseAPdfToTranslate')}</p>
    </div>
  )
}
