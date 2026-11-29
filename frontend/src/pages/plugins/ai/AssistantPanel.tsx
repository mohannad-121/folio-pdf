/**
 * Reusable AI chat panel: streaming answers with citation chips (pages, or timestamps for
 * transcripts), follow-up questions, saved conversations, a selection context, answer feedback
 * (thumbs up / down with a note), sharing an answer (Markdown copy or a public expiring link), voice
 * dictation with an optional hands-free mode that reads answers aloud, and a "do it" mode that turns
 * a request into a confirmed action plan (one or several documents). Mounted on the AI Assistant
 * page, inside PDF Spaces and in the viewer.
 */
import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  ArrowUp,
  Bot,
  Check,
  CircleStop,
  Copy,
  EyeOff,
  Link2,
  MessageSquarePlus,
  Mic,
  MicOff,
  Pencil,
  Quote,
  Share2,
  StickyNote,
  ThumbsDown,
  ThumbsUp,
  Trash,
  Volume2,
  VolumeOff,
  Wand,
  X,
} from 'lucide-react'
import clsx from 'clsx'
import { Button, toast } from '../../../components/ui'
import { handleGatingError } from '../../../lib/upgrade'
import { useLang, useT } from '../../../lib/i18n'
import {
  answerMarkdown,
  citationWhere,
  deleteConversation,
  errorText,
  executeActions,
  getConversation,
  listConversations,
  planActions,
  redactSuggest,
  sendFeedback,
  shareAnswer,
  spacesApi,
  streamDocChat,
  viewerHref,
  type ChatAnswer,
  type Citation,
  type ConversationSummary,
  type ExecuteResult,
  type Plan,
  type PlanStep,
  type Rating,
  type RedactCandidate,
} from './aiClient'
import { CitationChip, CitationList, ErrorNote, Markdown, stripMarkers, withMarkers } from './ui'
import { speak, speechSupported, stopSpeaking, useDictation } from './useDictation'
import { downloadUrl } from '../../../lib/api'

export interface AssistantPanelProps {
  /** Chat about one PDF (upload store id). */
  fileId?: string
  /** Or several PDFs at once (up to 20). */
  fileIds?: string[]
  /** Or every source of a PDF Space. */
  spaceId?: string
  pageCount?: number
  /** Jump to a page (and highlight a rect) instead of opening the viewer route. */
  onNavigate?: (page: number, rect?: number[], citation?: Citation) => void
  /** Hand a confirmed action plan to the host (the viewer applies it); default: run it here. */
  onApplyAction?: (plan: PlanStep[], fileId: string) => void
  /** Called with a new file produced by a run, e.g. to open it. */
  onOutput?: (fileId: string) => void
  /** Text the user selected in the viewer; questions are then about it. */
  selection?: { page: number; text: string } | null
  onClearSelection?: () => void
  /** Space assistant persona (prebuilt id or custom id). */
  assistantId?: string | null
  /** Restrict a space question to some sources. */
  sourceIds?: string[] | null
  language?: string | null
  /** Offer "Save as note" on answers. */
  onSaveNote?: (answer: ChatAnswer) => void
  starters?: string[]
  /** Ask this question as soon as the panel is ready (e.g. a suggested question picked elsewhere). */
  initialQuestion?: string | null
  onInitialQuestionUsed?: () => void
  className?: string
  compact?: boolean
}

interface Turn {
  id: string
  role: 'user' | 'assistant'
  text: string
  answer?: ChatAnswer
  streaming?: boolean
  error?: string
  selection?: { page: number; text: string } | null
  feedback?: Rating
  feedbackNote?: string | null
}

const HANDS_FREE_KEY = 'folio.ai.hands-free'
const readHandsFree = () => {
  try {
    return localStorage.getItem(HANDS_FREE_KEY) === '1'
  } catch {
    return false
  }
}

const DEFAULT_STARTERS = ['Summarize this document in five bullet points', 'What are the key dates and deadlines?', 'What are the main risks or open questions?', 'Explain this to me like I am new to the topic']

let seq = 0
const nid = () => `t${++seq}`

export default function AssistantPanel({
  fileId,
  fileIds,
  spaceId,
  onNavigate,
  onApplyAction,
  onOutput,
  selection,
  onClearSelection,
  assistantId,
  sourceIds,
  language,
  onSaveNote,
  starters,
  initialQuestion,
  onInitialQuestionUsed,
  className,
  compact,
}: AssistantPanelProps) {
  const tr = useT()
  const navigate = useNavigate()
  const [turns, setTurns] = useState<Turn[]>([])
  const [conversationId, setConversationId] = useState<string | null>(null)
  const [history, setHistory] = useState<ConversationSummary[]>([])
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [retrievalNote, setRetrievalNote] = useState<string | null>(null)
  const [mode, setMode] = useState<'ask' | 'act'>('ask')
  const [plan, setPlan] = useState<Plan | null>(null)
  const [planBusy, setPlanBusy] = useState(false)
  const [runResult, setRunResult] = useState<ExecuteResult | null>(null)
  const abort = useRef<AbortController | null>(null)
  const scroller = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLTextAreaElement>(null)
  const key = spaceId ? `space:${spaceId}` : fileId ? `file:${fileId}` : `files:${(fileIds ?? []).join(',')}`
  const actionFile = fileId ?? (fileIds && fileIds.length === 1 ? fileIds[0] : undefined)
  // "Do it" works on one document or on several (each step then runs once per document)
  const actionFiles = spaceId ? [] : fileId ? [fileId] : (fileIds ?? []).slice(0, 20)
  const lang = useLang((st) => st.lang)
  const [handsFree, setHandsFree] = useState(readHandsFree)
  const handsFreeRef = useRef(handsFree)
  useEffect(() => {
    handsFreeRef.current = handsFree
    try {
      localStorage.setItem(HANDS_FREE_KEY, handsFree ? '1' : '0')
    } catch {
      /* storage blocked */
    }
    if (!handsFree) stopSpeaking()
  }, [handsFree])
  useEffect(() => () => stopSpeaking(), [])
  const sendRef = useRef<(raw?: string) => Promise<void>>(async () => undefined)
  const dictation = useDictation((text) => {
    if (mode === 'act') setInput((cur) => (cur ? `${cur} ${text}` : text))
    else void sendRef.current(text)
  })

  const loadHistory = useCallback(async () => {
    try {
      const r = spaceId ? await listConversations({ space_id: spaceId }) : fileId ? await listConversations({ file_id: fileId }) : null
      setHistory(r?.conversations ?? [])
    } catch {
      setHistory([])
    }
  }, [spaceId, fileId])

  useEffect(() => {
    setTurns([])
    setConversationId(null)
    setPlan(null)
    setRunResult(null)
    void loadHistory()
  }, [key, loadHistory])

  useEffect(() => {
    scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior: 'smooth' })
  }, [turns, plan])

  useEffect(() => () => abort.current?.abort(), [])

  const openCitation = useCallback(
    async (c: Citation) => {
      if (onNavigate && (!spaceId || c.file_id === fileId)) {
        onNavigate(c.page, c.rects[0], c)
        return
      }
      if (c.file_id) {
        navigate(viewerHref(c.file_id, c.page, c.cited_text))
        return
      }
      if (spaceId && c.source_id) {
        try {
          const f = await spacesApi.openSource(spaceId, c.source_id)
          navigate(viewerHref(f.file_id, c.page, c.cited_text))
        } catch {
          toast.info(tr('ai.assistantPanel.documentPagePage', { document: c.document, page: c.page }), c.cited_text.slice(0, 300))
        }
        return
      }
      toast.info(tr('ai.assistantPanel.documentPagePage', { document: c.document, page: c.page }), c.cited_text.slice(0, 300))
    },
    [fileId, navigate, onNavigate, spaceId, tr],
  )

  const send = useCallback(
    async (raw?: string) => {
      const message = (raw ?? input).trim()
      if (!message || busy) return
      if (!fileId && !(fileIds && fileIds.length) && !spaceId) return
      setInput('')
      const sel = selection && selection.text ? selection : null
      const user: Turn = { id: nid(), role: 'user', text: message, selection: sel }
      const bot: Turn = { id: nid(), role: 'assistant', text: '', streaming: true }
      setTurns((t) => [...t, user, bot])
      setBusy(true)
      setRetrievalNote(null)
      const ctl = new AbortController()
      abort.current = ctl
      const handlers = {
        signal: ctl.signal,
        onDelta: (d: string) => setTurns((t) => t.map((x) => (x.id === bot.id ? { ...x, text: x.text + d } : x))),
        onMeta: (m: { conversation_id: string | null; retrieval: ChatAnswer['retrieval'] }) => {
          if (m.retrieval?.note) setRetrievalNote(m.retrieval.note)
        },
      }
      try {
        const ans = spaceId
          ? await spacesApi.ask(spaceId, { message, conversation_id: conversationId, assistant_id: assistantId ?? null, source_ids: sourceIds ?? null, language: language || null }, handlers)
          : await streamDocChat(
              { file_id: fileId, file_ids: fileId ? undefined : fileIds, message, conversation_id: conversationId, selection: sel, language: language || null },
              handlers,
            )
        setConversationId(ans.conversation_id)
        setTurns((t) => t.map((x) => (x.id === bot.id ? { ...x, text: ans.answer, answer: ans, streaming: false } : x)))
        if (sel) onClearSelection?.()
        void loadHistory()
        if (handsFreeRef.current && speechSupported()) {
          // hands-free: read the answer, then listen for the next question
          void speak(ans.answer, lang).then(() => {
            if (handsFreeRef.current) dictation.start()
          })
        }
      } catch (e) {
        if ((e as Error).name === 'AbortError') {
          setTurns((t) => t.map((x) => (x.id === bot.id ? { ...x, streaming: false, error: x.text ? undefined : tr('ai.assistantPanel.stopped') } : x)))
        } else {
          if (!handleGatingError(e)) {
            setTurns((t) => t.map((x) => (x.id === bot.id ? { ...x, streaming: false, error: errorText(e) } : x)))
          } else {
            setTurns((t) => t.filter((x) => x.id !== bot.id))
          }
        }
      } finally {
        setBusy(false)
        abort.current = null
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [assistantId, busy, conversationId, fileId, fileIds, input, language, loadHistory, onClearSelection, selection, sourceIds, spaceId, lang, tr],
  )
  useEffect(() => {
    sendRef.current = send
  }, [send])

  useEffect(() => {
    if (!initialQuestion || busy) return
    onInitialQuestionUsed?.()
    void send(initialQuestion)
  }, [initialQuestion, busy, onInitialQuestionUsed, send])

  const makePlan = useCallback(async () => {
    const instruction = input.trim()
    if (!instruction || !actionFiles.length) return
    setPlanBusy(true)
    setRunResult(null)
    try {
      setPlan(await planActions(actionFiles, instruction))
    } catch (e) {
      if (!handleGatingError(e)) toast.error(tr('ai.assistantPanel.couldNotPlanThat'), errorText(e))
    } finally {
      setPlanBusy(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [actionFiles.join(','), input, tr])

  const runPlan = useCallback(async () => {
    if (!plan || !actionFiles.length) return
    const steps = plan.steps
    if (actionFile && steps.some((s) => s.kind === 'suggestion' && s.intent === 'share_document')) {
      window.dispatchEvent(new CustomEvent('folio:open-share', { detail: { fileId: actionFile } }))
    }
    if (onApplyAction && actionFile) {
      onApplyAction(steps, actionFile)
      setPlan(null)
      setInput('')
      return
    }
    setPlanBusy(true)
    try {
      const r = await executeActions(actionFiles, steps)
      setRunResult(r)
      setPlan(null)
      setInput('')
      if (r.outputs[0]) onOutput?.(r.outputs[0].file_id)
    } catch (e) {
      if (!handleGatingError(e)) toast.error(tr('ai.assistantPanel.theActionFailed'), errorText(e))
    } finally {
      setPlanBusy(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [actionFile, actionFiles.join(','), onApplyAction, onOutput, plan, tr])

  const openConversation = async (id: string) => {
    try {
      const c = await getConversation(id)
      setConversationId(c.id)
      setTurns(
        c.messages.map((m) => ({
          id: m.id,
          role: m.role,
          text: m.content,
          selection: m.selection,
          feedback: m.feedback ?? 0,
          feedbackNote: m.feedback_note ?? null,
          answer:
            m.role === 'assistant'
              ? ({ conversation_id: c.id, message_id: m.id, answer: m.content, segments: m.segments ?? [], citations: m.citations, follow_ups: m.follow_ups, retrieval: null, truncated: false, stop_reason: null, usage: {}, created: m.created } as ChatAnswer)
              : undefined,
        })),
      )
    } catch (e) {
      toast.error(tr('ai.assistantPanel.couldNotOpenTheConversation'), errorText(e))
    }
  }

  const removeConversation = async (id: string) => {
    try {
      await deleteConversation(id)
      if (id === conversationId) {
        setConversationId(null)
        setTurns([])
      }
      void loadHistory()
    } catch (e) {
      toast.error(tr('common.couldNotDelete'), errorText(e))
    }
  }

  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault()
      if (mode === 'act') void makePlan()
      else void send()
    }
  }

  const copy = async (text: string) => {
    try {
      await navigator.clipboard.writeText(stripMarkers(text))
      toast.success(tr('common.copied'))
    } catch {
      toast.error(tr('common.copyFailed'))
    }
  }

  const lastAnswer = [...turns].reverse().find((t) => t.answer)?.answer
  const questionBefore = (id: string) => {
    const i = turns.findIndex((t) => t.id === id)
    for (let j = i - 1; j >= 0; j--) if (turns[j].role === 'user') return turns[j].text
    return ''
  }
  const rate = async (t: Turn, rating: Rating, note?: string | null) => {
    if (!t.answer) return
    const prev = { feedback: t.feedback, feedbackNote: t.feedbackNote }
    setTurns((all) => all.map((x) => (x.id === t.id ? { ...x, feedback: rating, feedbackNote: rating ? (note ?? x.feedbackNote) : null } : x)))
    try {
      const r = await sendFeedback(t.answer.conversation_id, t.answer.message_id, rating, rating ? (note ?? t.feedbackNote) : null)
      setTurns((all) => all.map((x) => (x.id === t.id ? { ...x, feedback: r.feedback, feedbackNote: r.feedback_note } : x)))
      if (note) toast.success(tr('ai.assistantPanel.thanksForTheFeedback'))
    } catch (e) {
      setTurns((all) => all.map((x) => (x.id === t.id ? { ...x, ...prev } : x)))
      toast.error(tr('ai.assistantPanel.couldNotSaveYourFeedback'), errorText(e))
    }
  }
  const multi = !!spaceId || (fileIds?.length ?? 0) > 1
  const chipLabel = (c: Citation) => {
    const where = c.turn != null ? (c.timestamp ?? `#${c.turn}`) : `p.${c.page}`
    return multi ? `${c.document.slice(0, 14)} ${where}` : c.turn != null ? where : undefined
  }

  return (
    <section className={clsx('flex min-h-0 flex-col', className)} aria-label={tr('ai.assistantPanel.aiAssistantChat')}>
      <div className="flex items-center gap-2 border-b border-border pb-2">
        <Bot size={16} className="text-brand-600 dark:text-brand-400" aria-hidden="true" />
        <span className="text-sm font-semibold">{tr('ai.assistantPanel.assistant')}</span>
        <div className="ms-auto flex items-center gap-1">
          {history.length > 0 && (
            <select
              aria-label={tr('ai.assistantPanel.previousConversations')}
              className="h-7 max-w-[12rem] rounded-md border border-border bg-surface px-1.5 text-xs"
              value={conversationId ?? ''}
              onChange={(e) => (e.target.value ? void openConversation(e.target.value) : (setConversationId(null), setTurns([])))}
            >
              <option value="">{tr('ai.assistantPanel.newConversation')}</option>
              {history.map((h) => (
                <option key={h.id} value={h.id}>
                  {h.title}
                </option>
              ))}
            </select>
          )}
          <Button size="xs" variant="ghost" leftIcon={<MessageSquarePlus />} onClick={() => { setConversationId(null); setTurns([]); setPlan(null); setRunResult(null) }} title={tr('ai.assistantPanel.newConversation')}>
            {tr('common.new')}
          </Button>
          {conversationId && (
            <Button size="xs" variant="ghost" onClick={() => void removeConversation(conversationId)} aria-label={tr('ai.assistantPanel.deleteThisConversation')} title={tr('ai.assistantPanel.deleteThisConversation')}>
              <Trash size={14} />
            </Button>
          )}
        </div>
      </div>

      <div ref={scroller} className={clsx('min-h-0 flex-1 space-y-4 overflow-y-auto py-3', compact ? 'max-h-[60vh]' : '')} aria-live="polite">
        {turns.length === 0 && !plan && !runResult && (
          <div className="space-y-3 py-4">
            <p className="text-sm text-muted">{spaceId ? tr('ai.assistantPanel.askAQuestionAcrossEvery') : tr('ai.assistantPanel.askAnythingAboutTheDocument')}</p>
            <div className="flex flex-wrap gap-2">
              {(starters ?? DEFAULT_STARTERS).map((s) => (
                <button key={s} type="button" onClick={() => void send(s)} className="rounded-full border border-border bg-surface px-3 py-1.5 text-xs hover:border-brand-400 hover:bg-surface-2">
                  {s}
                </button>
              ))}
            </div>
          </div>
        )}
        {turns.map((t) =>
          t.role === 'user' ? (
            <div key={t.id} className="flex justify-end">
              <div className="max-w-[85%] rounded-2xl rounded-ee-sm bg-brand-600 px-3 py-2 text-sm text-white">
                {t.selection && <p className="mb-1 border-s-2 border-white/50 ps-2 text-xs text-white/80 line-clamp-3">p.{t.selection.page}: “{t.selection.text}”</p>}
                <p className="whitespace-pre-wrap">{t.text}</p>
              </div>
            </div>
          ) : (
            <div key={t.id} className="group">
              <div className="rounded-2xl rounded-es-sm border border-border bg-surface px-3 py-2">
                {t.error ? (
                  <p className="text-sm text-red-600 dark:text-red-400">{t.error}</p>
                ) : t.answer ? (
                  <Markdown
                    text={withMarkers(t.answer.segments, t.answer.answer)}
                    chip={(idx, k) => (
                      <span key={k}>
                        {idx.map((i) => {
                          const c = t.answer!.citations[i]
                          return c ? <CitationChip key={i} citation={c} onOpen={(x) => void openCitation(x)} label={chipLabel(c)} /> : null
                        })}
                      </span>
                    )}
                  />
                ) : t.text ? (
                  <Markdown text={t.text} />
                ) : (
                  <p className="flex items-center gap-2 text-sm text-muted">
                    <span className="inline-flex gap-1" aria-hidden="true">
                      <span className="size-1.5 animate-bounce rounded-full bg-current [animation-delay:-0.3s]" />
                      <span className="size-1.5 animate-bounce rounded-full bg-current [animation-delay:-0.15s]" />
                      <span className="size-1.5 animate-bounce rounded-full bg-current" />
                    </span>
                    {tr('ai.assistantPanel.readingTheDocument')}
                  </p>
                )}
                {t.answer?.truncated && <p className="mt-2 text-xs text-amber-700 dark:text-amber-400">{tr('ai.assistantPanel.theAnswerWasCutOff')}</p>}
                {t.answer &&
                  (t.answer.citations.some((c) => c.turn != null) ? (
                    <TranscriptCitations citations={t.answer.citations} onOpen={(c) => void openCitation(c)} />
                  ) : (
                    <CitationList citations={t.answer.citations} onOpen={(c) => void openCitation(c)} />
                  ))}
              </div>
              {t.answer && (
                <div className="mt-1 flex flex-wrap items-center gap-1 opacity-80 group-hover:opacity-100">
                  <button type="button" onClick={() => void copy(t.answer!.answer)} className="inline-flex h-6 items-center gap-1 rounded-md px-1.5 text-[11px] text-muted hover:bg-surface-2 hover:text-fg">
                    <Copy size={12} aria-hidden="true" /> {tr('common.copy')}
                  </button>
                  <FeedbackButtons turn={t} onRate={(r, note) => void rate(t, r, note)} />
                  <ShareAnswer answer={t.answer} question={questionBefore(t.id)} />
                  {onSaveNote && (
                    <button type="button" onClick={() => onSaveNote(t.answer!)} className="inline-flex h-6 items-center gap-1 rounded-md px-1.5 text-[11px] text-muted hover:bg-surface-2 hover:text-fg">
                      <StickyNote size={12} aria-hidden="true" /> {tr('ai.assistantPanel.saveAsNote')}
                    </button>
                  )}
                  {speechSupported() && (
                    <button type="button" onClick={() => void speak(t.answer!.answer, lang)} className="inline-flex h-6 items-center gap-1 rounded-md px-1.5 text-[11px] text-muted hover:bg-surface-2 hover:text-fg" title={tr('ai.assistantPanel.readThisAnswerAloud')}>
                      <Volume2 size={12} aria-hidden="true" /> {tr('ai.assistantPanel.listen')}
                    </button>
                  )}
                </div>
              )}
            </div>
          ),
        )}
        {retrievalNote && <p className="text-xs text-muted">{retrievalNote}</p>}
        {lastAnswer && !busy && lastAnswer.follow_ups.length > 0 && (
          <div className="flex flex-wrap gap-2" aria-label={tr('ai.assistantPanel.suggestedFollowUpQuestions')}>
            {lastAnswer.follow_ups.map((q) => (
              <button key={q} type="button" onClick={() => void send(q)} className="rounded-full border border-brand-200 bg-brand-50/60 px-3 py-1 text-xs text-brand-800 hover:bg-brand-100 dark:border-brand-500/30 dark:bg-brand-500/10 dark:text-brand-200">
                {q}
              </button>
            ))}
          </div>
        )}
        {plan && <PlanPreview plan={plan} fileId={actionFile} onChange={setPlan} onConfirm={() => void runPlan()} onCancel={() => setPlan(null)} busy={planBusy} applyLabel={onApplyAction && actionFile ? tr('common.apply') : tr('common.run')} />}
        {runResult && (
          <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-sm dark:border-emerald-500/30 dark:bg-emerald-500/10">
            <p className="font-medium text-emerald-800 dark:text-emerald-300">
              <Check size={14} className="me-1 inline" aria-hidden="true" />
              {tr('common.done')}{runResult.data.status && runResult.data.status !== 'pass' ? ` (${runResult.data.status})` : ''}
            </p>
            {runResult.outputs.map((o) => (
              <div key={o.file_id} className="mt-2 flex flex-wrap gap-2">
                <a className="text-brand-700 underline dark:text-brand-300" href={downloadUrl(o)}>
                  {tr('ai.assistantPanel.downloadName', { name: o.name })}
                </a>
                {o.name.toLowerCase().endsWith('.pdf') && (
                  <button type="button" className="text-brand-700 underline dark:text-brand-300" onClick={() => (onOutput ? onOutput(o.file_id) : navigate(`/view/${o.file_id}`))}>
                    {tr('common.open')}
                  </button>
                )}
              </div>
            ))}
            {runResult.warnings.map((w) => (
              <p key={w} className="mt-1 text-xs text-amber-800 dark:text-amber-300">{w}</p>
            ))}
          </div>
        )}
      </div>

      {selection?.text && (
        <div className="mb-2 flex items-start gap-2 rounded-lg bg-surface-2 px-2 py-1.5 text-xs">
          <span className="min-w-0 flex-1 text-muted line-clamp-2">
            {tr('ai.assistantPanel.askingAboutYourSelectionOn', { page: selection.page, text: selection.text })}
          </span>
          {onClearSelection && (
            <button type="button" onClick={onClearSelection} aria-label={tr('common.clearSelection')} className="rounded p-0.5 hover:bg-surface-3">
              <X size={12} />
            </button>
          )}
        </div>
      )}
      <div className="rounded-2xl border border-border-strong bg-surface p-2 focus-within:border-brand-500">
        <textarea
          ref={inputRef}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={onKey}
          rows={compact ? 2 : 3}
          maxLength={8000}
          placeholder={dictation.listening ? tr('ai.assistantPanel.listening') : mode === 'act' ? (actionFiles.length > 1 ? tr('ai.assistantPanel.describeWhatToDoTo', { length: actionFiles.length }) : tr('ai.assistantPanel.describeWhatToDoE')) : spaceId ? tr('ai.assistantPanel.askAcrossAllSources') : tr('ai.assistantPanel.askAboutThisDocument')}
          aria-label={mode === 'act' ? tr('ai.assistantPanel.describeAnAction') : tr('ai.assistantPanel.yourQuestion')}
          className="block w-full resize-none bg-transparent px-1 text-sm outline-none placeholder:text-muted"
        />
        {dictation.listening && dictation.interim && (
          <p className="px-1 text-xs text-muted italic" aria-live="polite">
            {dictation.interim}
          </p>
        )}
        {dictation.error && (
          <p className="px-1 text-xs text-red-600 dark:text-red-400" role="alert">
            {dictation.error}
          </p>
        )}
        <div className="mt-1 flex items-center gap-2">
          {actionFiles.length > 0 && (
            <div className="inline-flex rounded-lg bg-surface-2 p-0.5 text-xs" role="radiogroup" aria-label={tr('ai.assistantPanel.mode')}>
              <button type="button" role="radio" aria-checked={mode === 'ask'} onClick={() => setMode('ask')} className={clsx('rounded-md px-2 py-1', mode === 'ask' ? 'bg-surface shadow-sm' : 'text-muted')}>
                <Pencil size={11} className="me-1 inline" aria-hidden="true" /> {tr('common.ask')}
              </button>
              <button type="button" role="radio" aria-checked={mode === 'act'} onClick={() => setMode('act')} className={clsx('rounded-md px-2 py-1', mode === 'act' ? 'bg-surface shadow-sm' : 'text-muted')}>
                <Wand size={11} className="me-1 inline" aria-hidden="true" /> {tr('ai.assistantPanel.doIt')}
              </button>
            </div>
          )}
          <span className="ms-auto hidden text-[11px] text-muted sm:inline">{tr('ai.assistantPanel.enterToSendShiftEnter')}</span>
          {speechSupported() && (
            <button
              type="button"
              aria-pressed={handsFree}
              onClick={() => setHandsFree((v) => !v)}
              title={handsFree ? tr('ai.assistantPanel.handsFreeOnAnswersAre') : tr('ai.assistantPanel.handsFreeReadAnswersAloud')}
              aria-label={tr('ai.assistantPanel.handsFreeMode')}
              className={clsx('grid size-8 place-items-center rounded-lg', handsFree ? 'bg-brand-50 text-brand-700 dark:bg-brand-500/15 dark:text-brand-300' : 'text-muted hover:bg-surface-2 hover:text-fg')}
            >
              {handsFree ? <Volume2 size={15} /> : <VolumeOff size={15} />}
            </button>
          )}
          {dictation.supported && (
            <button
              type="button"
              aria-pressed={dictation.listening}
              onClick={() => {
                stopSpeaking()
                dictation.toggle()
              }}
              disabled={busy}
              title={dictation.listening ? tr('ai.assistantPanel.stopDictation') : tr('ai.assistantPanel.dictateYourQuestion')}
              aria-label={dictation.listening ? tr('ai.assistantPanel.stopDictation') : tr('ai.assistantPanel.dictate')}
              className={clsx('grid size-8 place-items-center rounded-lg disabled:opacity-40', dictation.listening ? 'animate-pulse bg-red-50 text-red-600 dark:bg-red-500/15 dark:text-red-300' : 'text-muted hover:bg-surface-2 hover:text-fg')}
            >
              {dictation.listening ? <MicOff size={15} /> : <Mic size={15} />}
            </button>
          )}
          {busy ? (
            <Button size="sm" variant="secondary" leftIcon={<CircleStop />} onClick={() => abort.current?.abort()}>
              {tr('common.stop')}
            </Button>
          ) : mode === 'act' ? (
            <Button size="sm" leftIcon={<Wand />} onClick={() => void makePlan()} loading={planBusy} disabled={!input.trim()}>
              {tr('ai.assistantPanel.plan')}
            </Button>
          ) : (
            <Button size="sm" onClick={() => void send()} disabled={!input.trim()} aria-label={tr('common.send')}>
              <ArrowUp size={16} />
            </Button>
          )}
        </div>
      </div>
    </section>
  )
}

export function PlanPreview({ plan, onChange, onConfirm, onCancel, busy, applyLabel = 'Run', fileId }: { plan: Plan; onChange: (p: Plan) => void; onConfirm: () => void; onCancel: () => void; busy?: boolean; applyLabel?: string; fileId?: string }) {
  const tr = useT()
  const steps = plan.steps
  const drop = (id: number) => onChange({ ...plan, steps: steps.filter((s) => s.id !== id) })
  const replace = (id: number, step: PlanStep) => onChange({ ...plan, steps: steps.map((s) => (s.id === id ? step : s)) })
  const pendingRedaction = steps.some((s) => s.kind === 'redact_request')
  const nDocs = plan.file_ids?.length ?? 1
  const setPassword = (id: number, pw: string) => onChange({ ...plan, steps: steps.map((s) => (s.id === id ? { ...s, options: { ...s.options, user_password: pw || null }, warnings: pw ? [] : s.warnings } : s)) })
  return (
    <div className="rounded-xl border border-brand-200 bg-brand-50/40 p-3 dark:border-brand-500/30 dark:bg-brand-500/5">
      <p className="text-sm font-semibold">{tr('ai.assistantPanel.proposedSteps')}</p>
      {plan.message && <p className="mt-1 text-xs text-muted">{plan.message}</p>}
      {nDocs > 1 && <p className="mt-1 text-xs text-muted">{tr('ai.assistantPanel.everyStepRunsOnEach', { nDocs })}</p>}
      {steps.length === 0 ? (
        <p className="mt-2 text-sm text-muted">{tr('ai.assistantPanel.noStepCouldBePlanned')}</p>
      ) : (
        <ol className="mt-2 space-y-2">
          {steps.map((s, i) => (
            <li key={s.id} className="rounded-lg border border-border bg-surface p-2 text-sm">
              <div className="flex items-start gap-2">
                <span className="grid size-5 shrink-0 place-items-center rounded-full bg-brand-600 text-[11px] font-semibold text-white">{i + 1}</span>
                <div className="min-w-0 flex-1">
                  <p className="font-medium">
                    {s.label}
                    {s.kind === 'suggestion' && <span className="ms-2 text-xs font-normal text-muted">{tr('ai.assistantPanel.opensADialog')}</span>}
                  </p>
                  <p className="text-xs text-muted">{s.explanation}</p>
                  {s.endpoint && Object.keys(s.options).length > 0 && s.intent !== 'redact_requested' && (
                    <p className="mt-1 break-all font-mono text-[11px] text-muted">
                      {Object.entries(s.options)
                        .filter(([k]) => k !== 'ops' && k !== 'user_password')
                        .map(([k, v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : String(v)}`)
                        .join(' · ')}
                      {'ops' in s.options && Array.isArray(s.options.ops) ? ` ${s.options.ops.length} ${s.intent === 'set_text_style' ? tr('ai.assistantPanel.restyledMatchEs') : 'highlight(s)'}` : ''}
                    </p>
                  )}
                  {s.kind === 'redact_request' && (
                    <RedactRequestReview step={s} fileId={fileId ?? plan.file_id} onConfirm={(step) => replace(s.id, step)} />
                  )}
                  {s.intent === 'redact_requested' && s.kind === 'tool' && Array.isArray(s.options.regions) && (
                    <p className="mt-1 text-xs text-emerald-700 dark:text-emerald-400">
                      <Check size={12} className="me-1 inline" aria-hidden="true" />
                      {(s.options.regions as { rects: unknown[] }[]).reduce((n, r) => n + r.rects.length, 0)} {tr('ai.assistantPanel.areaSConfirmedForRedaction')}
                    </p>
                  )}
                  {s.intent === 'protect' && (
                    <input type="password" autoComplete="new-password" aria-label={tr('ai.assistantPanel.passwordForThePdf')} placeholder={tr('common.password')} className="mt-2 h-8 w-full rounded-md border border-border-strong bg-surface px-2 text-sm" onChange={(e) => setPassword(s.id, e.target.value)} />
                  )}
                  {s.warnings.map((w) => (
                    <p key={w} className="mt-1 text-xs text-amber-700 dark:text-amber-400">{w}</p>
                  ))}
                </div>
                <button type="button" onClick={() => drop(s.id)} aria-label={tr('ai.assistantPanel.removeStepCount', { count: i + 1 })} className="rounded p-1 text-muted hover:bg-surface-2 hover:text-fg">
                  <X size={14} />
                </button>
              </div>
            </li>
          ))}
        </ol>
      )}
      {plan.warnings.length > 0 && <ErrorNote className="mt-2 text-xs">{plan.warnings.join(' ')}</ErrorNote>}
      <div className="mt-3 flex justify-end gap-2">
        <Button size="sm" variant="ghost" onClick={onCancel}>
          {tr('common.cancel')}
        </Button>
        <Button
          size="sm"
          onClick={onConfirm}
          loading={busy}
          disabled={!steps.length || pendingRedaction || steps.some((s) => s.intent === 'protect' && !s.options.user_password)}
          title={pendingRedaction ? tr('ai.assistantPanel.reviewTheRedactionMatchesFirst') : undefined}
        >
          {applyLabel}
        </Button>
      </div>
    </div>
  )
}

/** "Redact what I describe": find the spans with /redact-suggest, let the user pick, then make it a redact step. */
function RedactRequestReview({ step, fileId, onConfirm }: { step: PlanStep; fileId: string; onConfirm: (s: PlanStep) => void }) {
  const tr = useT()
  const instruction = String(step.options.instruction ?? '')
  const [busy, setBusy] = useState(false)
  const [items, setItems] = useState<RedactCandidate[] | null>(null)
  const [chosen, setChosen] = useState<Set<number>>(new Set())
  const [error, setError] = useState<string | null>(null)
  const find = async () => {
    setBusy(true)
    setError(null)
    try {
      const r = await redactSuggest(fileId, instruction)
      setItems(r.candidates)
      setChosen(new Set(r.candidates.map((c) => c.id)))
    } catch (e) {
      if (!handleGatingError(e)) setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }
  const confirm = () => {
    if (!items) return
    const byPage = new Map<number, number[][]>()
    for (const c of items) if (chosen.has(c.id)) byPage.set(c.page, [...(byPage.get(c.page) ?? []), ...c.rects])
    onConfirm({
      ...step,
      kind: 'tool',
      endpoint: '/api/security/redact',
      options: { regions: [...byPage].map(([page, rects]) => ({ page, rects })) },
      warnings: [],
      explanation: tr('ai.assistantPanel.permanentlyRedactSizeMatchValue', { size: chosen.size, value: chosen.size === 1 ? '' : 'es', instruction }),
    })
  }
  return (
    <div className="mt-2 space-y-2 rounded-lg bg-surface-2/60 p-2">
      <p className="text-xs">
        {tr('ai.assistantPanel.redact')} <span className="font-medium">“{instruction}”</span>
      </p>
      {!items && (
        <Button size="xs" variant="secondary" leftIcon={<EyeOff />} onClick={() => void find()} loading={busy}>
          {tr('ai.assistantPanel.findMatchesToReview')}
        </Button>
      )}
      {error && <ErrorNote className="text-xs">{error}</ErrorNote>}
      {items && items.length === 0 && <p className="text-xs text-muted">{tr('ai.assistantPanel.nothingMatchingWasFoundRemove')}</p>}
      {items && items.length > 0 && (
        <>
          <ul className="max-h-48 space-y-1 overflow-y-auto">
            {items.map((c) => (
              <li key={c.id}>
                <label className="flex items-start gap-2 rounded p-1 text-xs hover:bg-surface">
                  <input
                    type="checkbox"
                    className="mt-0.5"
                    checked={chosen.has(c.id)}
                    onChange={(e) => {
                      const n = new Set(chosen)
                      if (e.target.checked) n.add(c.id)
                      else n.delete(c.id)
                      setChosen(n)
                    }}
                  />
                  <span className="min-w-0 flex-1">
                    <span className="font-medium">“{c.text}”</span> <span className="text-muted">p.{c.page}</span>
                    {c.reason && <span className="block text-muted">{c.reason}</span>}
                  </span>
                </label>
              </li>
            ))}
          </ul>
          <Button size="xs" variant="danger" onClick={confirm} disabled={chosen.size === 0}>
            {tr('ai.assistantPanel.useSizeMatch', { size: chosen.size })}{chosen.size === 1 ? '' : 'es'}
          </Button>
        </>
      )}
    </div>
  )
}

/** Sources of an answer about a transcript: timestamps and speakers instead of pages. */
function TranscriptCitations({ citations, onOpen }: { citations: Citation[]; onOpen: (c: Citation) => void }) {
  const tr = useT()
  return (
    <details className="mt-2 text-xs">
      <summary className="cursor-pointer select-none text-muted hover:text-fg">
        {tr('ai.assistantPanel.lengthSourceValue', { length: citations.length, value: citations.length === 1 ? '' : 's' })}
      </summary>
      <ul className="mt-2 space-y-1.5">
        {citations.map((c) => (
          <li key={c.index}>
            <button type="button" onClick={() => onOpen(c)} className="flex w-full items-start gap-2 rounded-lg p-1.5 text-left hover:bg-surface-2">
              <Quote size={12} className="mt-0.5 shrink-0 text-muted" aria-hidden="true" />
              <span className="min-w-0">
                <span className="font-medium">
                  {c.document} · {citationWhere(c)}
                </span>
                {c.cited_text && <span className="block text-muted line-clamp-2">“{c.cited_text}”</span>}
              </span>
            </button>
          </li>
        ))}
      </ul>
    </details>
  )
}

const actionBtn = 'inline-flex h-6 items-center gap-1 rounded-md px-1.5 text-[11px] text-muted hover:bg-surface-2 hover:text-fg'

/** Thumbs up / down, with a note popover for "not helpful" (or to explain a thumbs up). */
function FeedbackButtons({ turn, onRate }: { turn: Turn; onRate: (r: Rating, note?: string | null) => void }) {
  const tr = useT()
  const [open, setOpen] = useState(false)
  const [note, setNote] = useState(turn.feedbackNote ?? '')
  const rating = turn.feedback ?? 0
  const pick = (r: Rating) => {
    const next = rating === r ? 0 : r
    onRate(next)
    if (next === -1) {
      setNote(turn.feedbackNote ?? '')
      setOpen(true)
    } else setOpen(false)
  }
  return (
    <span className="relative inline-flex items-center">
      <button type="button" aria-pressed={rating === 1} aria-label={tr('ai.assistantPanel.helpful')} title={tr('ai.assistantPanel.helpful')} onClick={() => pick(1)} className={clsx(actionBtn, rating === 1 && 'text-emerald-700 dark:text-emerald-400')}>
        <ThumbsUp size={12} aria-hidden="true" fill={rating === 1 ? 'currentColor' : 'none'} />
      </button>
      <button type="button" aria-pressed={rating === -1} aria-label={tr('ai.assistantPanel.notHelpful')} title={tr('ai.assistantPanel.notHelpful')} onClick={() => pick(-1)} className={clsx(actionBtn, rating === -1 && 'text-red-600 dark:text-red-400')}>
        <ThumbsDown size={12} aria-hidden="true" fill={rating === -1 ? 'currentColor' : 'none'} />
      </button>
      {rating !== 0 && !open && (
        <button type="button" onClick={() => setOpen(true)} className={actionBtn}>
          {turn.feedbackNote ? tr('ai.assistantPanel.editNote') : tr('ai.assistantPanel.addNote')}
        </button>
      )}
      {open && (
        <div
          role="dialog"
          aria-label={tr('ai.assistantPanel.feedbackNote')}
          className="absolute bottom-7 start-0 z-20 w-72 rounded-xl border border-border bg-surface p-2 shadow-lg"
          onKeyDown={(e) => {
            if (e.key === 'Escape') {
              e.stopPropagation()
              setOpen(false)
            }
          }}
        >
          <label className="mb-1 block text-xs font-medium" htmlFor={`fb-${turn.id}`}>
            {rating === -1 ? tr('ai.assistantPanel.whatWentWrong') : tr('ai.assistantPanel.whatWasHelpful')} <span className="font-normal text-muted">{tr('ai.assistantPanel.optional')}</span>
          </label>
          <textarea id={`fb-${turn.id}`} autoFocus rows={3} maxLength={2000} value={note} onChange={(e) => setNote(e.target.value)} className="block w-full resize-none rounded-lg border border-border-strong bg-surface px-2 py-1 text-xs" placeholder={rating === -1 ? tr('ai.assistantPanel.eGItMissedThe') : ''} />
          <div className="mt-2 flex justify-end gap-1">
            <Button size="xs" variant="ghost" onClick={() => setOpen(false)}>
              {tr('common.close')}
            </Button>
            <Button
              size="xs"
              onClick={() => {
                onRate(rating || -1, note.trim() || null)
                setOpen(false)
              }}
            >
              {tr('common.send')}
            </Button>
          </div>
        </div>
      )}
    </span>
  )
}

/** Copy the answer as Markdown with its sources, or create a public expiring link to it. */
function ShareAnswer({ answer, question }: { answer: ChatAnswer; question: string }) {
  const tr = useT()
  const [open, setOpen] = useState(false)
  const [days, setDays] = useState(30)
  const [busy, setBusy] = useState(false)
  const [url, setUrl] = useState<string | null>(null)
  const copyText = async (text: string, what: string) => {
    try {
      await navigator.clipboard.writeText(text)
      toast.success(tr('ai.assistantPanel.whatCopied', { what }))
    } catch {
      toast.error(tr('common.copyFailed'), tr('ai.assistantPanel.selectTheTextAndCopy'))
    }
  }
  const copyMarkdown = () => void copyText(answerMarkdown(question, stripMarkers(answer.answer), answer.citations), 'Answer and sources')
  const makeLink = async () => {
    setBusy(true)
    try {
      const r = await shareAnswer(answer.conversation_id, answer.message_id, days)
      const link = r.url.startsWith('http') ? r.url : `${window.location.origin}/ai/shared/${r.token}`
      setUrl(link)
      void copyText(link, 'Link')
    } catch (e) {
      if (!handleGatingError(e)) toast.error(tr('ai.assistantPanel.couldNotCreateTheLink'), errorText(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <span className="relative inline-flex">
      <button type="button" aria-expanded={open} onClick={() => setOpen((v) => !v)} className={actionBtn}>
        <Share2 size={12} aria-hidden="true" /> {tr('common.share')}
      </button>
      {open && (
        <div
          role="dialog"
          aria-label={tr('ai.assistantPanel.shareThisAnswer')}
          className="absolute bottom-7 start-0 z-20 w-72 space-y-2 rounded-xl border border-border bg-surface p-3 text-xs shadow-lg"
          onKeyDown={(e) => {
            if (e.key === 'Escape') {
              e.stopPropagation()
              setOpen(false)
            }
          }}
        >
          <Button size="xs" variant="secondary" leftIcon={<Copy />} onClick={copyMarkdown} block>
            {tr('ai.assistantPanel.copyAsMarkdownWithSources')}
          </Button>
          <div className="border-t border-border pt-2">
            <p className="mb-1 font-medium">{tr('ai.assistantPanel.publicLink')}</p>
            <p className="mb-2 text-muted">{tr('ai.assistantPanel.anyoneWithTheLinkSees')}</p>
            <div className="flex items-center gap-2">
              <label className="sr-only" htmlFor={`share-days-${answer.message_id}`}>
                {tr('ai.assistantPanel.linkExpiresAfter')}
              </label>
              <select id={`share-days-${answer.message_id}`} value={days} onChange={(e) => setDays(Number(e.target.value))} className="h-7 flex-1 rounded-md border border-border bg-surface px-1.5">
                <option value={1}>{tr('ai.assistantPanel.expiresIn1Day')}</option>
                <option value={7}>{tr('ai.assistantPanel.expiresIn7Days')}</option>
                <option value={30}>{tr('ai.assistantPanel.expiresIn30Days')}</option>
                <option value={90}>{tr('ai.assistantPanel.expiresIn90Days')}</option>
                <option value={365}>{tr('ai.assistantPanel.expiresIn1Year')}</option>
              </select>
              <Button size="xs" leftIcon={<Link2 />} onClick={() => void makeLink()} loading={busy}>
                {tr('common.create')}
              </Button>
            </div>
            {url && (
              <div className="mt-2 flex items-center gap-1">
                <input readOnly value={url} aria-label={tr('ai.assistantPanel.shareLink')} className="h-7 min-w-0 flex-1 rounded-md border border-border bg-surface-2 px-1.5 font-mono text-[11px]" onFocus={(e) => e.currentTarget.select()} />
                <Button size="xs" variant="ghost" onClick={() => void copyText(url, 'Link')} aria-label={tr('common.copyLink')}>
                  <Copy size={12} />
                </Button>
              </div>
            )}
          </div>
        </div>
      )}
    </span>
  )
}
