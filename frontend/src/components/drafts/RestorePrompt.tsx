/**
 * Viewer: "You have an unsaved draft of this file - Restore / Start fresh", when a document is
 * opened (again, or after a reload or crash) and a draft of it exists that is not already open.
 * Loaded lazily with the viewer.
 */
import { useEffect, useReducer, useState } from 'react'
import { FilePen } from 'lucide-react'
import { useLang } from '../../lib/i18n'
import { useDrafts } from '../../lib/drafts/store'
import { dismissCandidate, restoreCandidateFor, restoreInto, subscribeDismissed } from '../../viewer/drafts'
import { useShell } from '../../viewer/shell'
import { docStore, useViewer } from '../../viewer/store'
import { relativeTime } from '../services/relativeTime'
import { Button, Dialog, toast } from '../ui'
import { useD } from './useDraftActions'

export default function RestorePrompt() {
  const d = useD()
  const lang = useLang((s) => s.lang)
  const activeId = useShell((s) => s.activeId)
  // Re-evaluated when the document finishes loading, gets edits, or the draft list changes.
  const ready = useViewer((s) => !!s.doc && !!s.info && !s.loading && s.fileId === activeId)
  const dirty = useViewer((s) => s.ops.length + s.newFields.length)
  const drafts = useDrafts((s) => s.drafts)
  const attached = useDrafts((s) => s.attached)
  const [tick, bump] = useReducer((x: number) => x + 1, 0)
  const [busy, setBusy] = useState(false)
  useEffect(() => subscribeDismissed(bump), [])

  const store = activeId ? docStore(activeId) : undefined
  // Plain computation: cheap, and it depends on mutable module state (pending restores, dismissals).
  void tick
  void attached
  void dirty
  const candidateId = ready ? restoreCandidateFor(store) : null
  const draft = candidateId ? drafts.find((x) => x.id === candidateId) : undefined
  if (!draft || !store || !activeId) return null

  const startFresh = () => dismissCandidate(store)
  const restore = async () => {
    setBusy(true)
    try {
      await restoreInto(activeId, draft.id)
      bump()
    } catch (e) {
      toast.error(d('drafts.restoreFailed', 'Could not restore the draft'), (e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open onClose={startFresh} size="sm" title={d('drafts.foundTitle', 'You have an unsaved draft of this file')}>
      <div className="flex items-start gap-3">
        <span className="grid size-10 shrink-0 place-items-center rounded-xl bg-amber-100 text-amber-700 dark:bg-amber-900/50 dark:text-amber-200">
          <FilePen size={18} aria-hidden="true" />
        </span>
        <div className="min-w-0 text-sm">
          <div className="truncate font-medium text-fg">{draft.name}</div>
          <div className="mt-0.5 text-xs text-muted">{d('drafts.meta', 'Edited {when} · {n} change(s)', { when: relativeTime(new Date(draft.updatedAt).toISOString(), lang), n: draft.changes })}</div>
          <p className="mt-2 text-xs text-muted">{d('drafts.foundDesc', 'Restore brings back every edit, form value and page change, and the page you were on. Start fresh opens the file as it is; the draft stays under Continue editing in the header.')}</p>
        </div>
      </div>
      <div className="mt-5 flex flex-wrap justify-end gap-2">
        <Button variant="secondary" size="sm" onClick={startFresh} disabled={busy}>
          {d('drafts.startFresh', 'Start fresh')}
        </Button>
        <Button size="sm" onClick={() => void restore()} loading={busy} data-autofocus>
          {d('drafts.restore', 'Restore')}
        </Button>
      </div>
    </Dialog>
  )
}
