/**
 * Body of the viewer's AI Assistant dock (lazy chunk). Mounts the AI plugin's AssistantPanel for
 * the open file: citations jump to the page and highlight the quote in this tab; a confirmed
 * action plan runs on the server and the result replaces the document in this tab.
 */
import { useCallback, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import type { Citation, PlanStep } from '../pages/plugins/ai/index'
import { translate } from '../lib/i18n'
import { handleGatingError } from '../lib/upgrade'
import { errorMessage } from '../lib/libraryClient'
import { downloadUrl } from '../lib/api'
import { gotoCitation, hasUnsavedEdits } from './serviceActions'
import { useAssistantAsk } from './services'
import { useShell } from './shell'
import { docStore, useViewer } from './store'
import { Spinner } from './components/ui'

type AiModule = typeof import('../pages/plugins/ai/index')
type AiUiModule = typeof import('../pages/plugins/ai/ui')

/** The AI plugin's modules are passed in (loaded through components/services/optional.ts). */
export default function AssistantBody({ fileId, ai, ui }: { fileId: string; ai: AiModule; ui: AiUiModule }) {
  const navigate = useNavigate()
  const { AssistantPanel, aiClient } = ai
  const { SetupScreen } = ui
  const { status } = ai.useAiStatus()
  const [busy, setBusy] = useState(false)
  // "Explain" / "Summarize selection" / "Ask AI" from the page: asked as soon as the panel is ready.
  const pending = useAssistantAsk((s) => s.question)
  const onPendingUsed = useCallback(() => useAssistantAsk.setState({ question: null }), [])

  const onNavigate = useCallback((page: number, _rect?: number[], citation?: Citation) => gotoCitation(fileId, page, citation?.cited_text), [fileId])

  /** Run the plan on this file and show the result in the same tab. */
  const onApplyAction = useCallback(
    async (plan: PlanStep[], target: string) => {
      const s = docStore(target)?.getState() ?? useViewer.getState()
      if (hasUnsavedEdits(s) && !window.confirm(translate('svc.aiApplyDirty'))) return
      const tools = plan.filter((p) => p.kind === 'tool')
      if (!tools.length) return
      setBusy(true)
      s.notify('info', translate('svc.aiApplying'))
      try {
        const r = await aiClient.executeActions(target, plan)
        const out = r.outputs.find((o) => o.content_type === 'application/pdf' || /\.pdf$/i.test(o.name)) ?? r.outputs[0]
        for (const w of r.warnings ?? []) s.notify('warning', w)
        if (!out) {
          s.notify('info', translate('svc.aiNoOutput'))
          return
        }
        if (!/\.pdf$/i.test(out.name) && out.content_type !== 'application/pdf') {
          s.notify('success', translate('svc.aiOtherOutput', { name: out.name }), { label: translate('svc.download'), onClick: () => window.open(downloadUrl(out), '_blank', 'noopener') })
          return
        }
        // Still on this document? Replace it in place; otherwise open the result in a new tab.
        if (useShell.getState().tabs.some((t) => t.fileId === target)) {
          useShell.getState().replaceTab(target, out.file_id)
          if (useShell.getState().activeId === out.file_id) navigate(`/view/${out.file_id}`, { replace: true })
        } else {
          useShell.getState().openTab(out.file_id, { title: out.name.replace(/\.pdf$/i, '') })
          navigate(`/view/${out.file_id}`)
        }
        docStore(out.file_id)?.getState().notify('success', translate('svc.aiApplied'))
      } catch (e) {
        if (!handleGatingError(e)) s.notify('error', `${translate('svc.aiFailed')}: ${errorMessage(e)}`)
      } finally {
        setBusy(false)
      }
    },
    [navigate, aiClient],
  )

  if (status && !status.enabled) {
    return (
      <div className="h-full overflow-y-auto p-3 text-sm">
        <SetupScreen status={status} />
      </div>
    )
  }
  return (
    <div className="relative flex h-full flex-col px-3 pt-2">
      <AssistantPanel fileId={fileId} onNavigate={onNavigate} onApplyAction={(plan, target) => void onApplyAction(plan, target)} initialQuestion={pending} onInitialQuestionUsed={onPendingUsed} className="h-full" />
      {busy && (
        <div className="absolute inset-0 grid place-items-center bg-white/60 backdrop-blur-[1px] dark:bg-neutral-950/60" role="status" aria-live="polite">
          <span className="flex items-center gap-2 text-sm font-medium">
            <Spinner /> {translate('svc.aiApplying')}
          </span>
        </div>
      )}
    </div>
  )
}
