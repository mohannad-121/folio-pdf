/**
 * Open / discard a draft from anywhere in the app (header menu, Home card, launch prompt).
 * The viewer-side code (viewer/drafts.ts) is loaded on demand.
 */
import { useCallback, useMemo, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { useLang } from '../../lib/i18n'
import { d, useDrafts } from '../../lib/drafts/store'
import type { DraftSummary } from '../../lib/drafts/core'
import { toast } from '../ui'

const viewerDrafts = () => import('../../viewer/drafts')

/** Re-render on language change and return the draft string helper. */
export function useD(): typeof d {
  useLang((s) => s.lang)
  return d
}

export function useDraftActions() {
  const navigate = useNavigate()
  const [busy, setBusy] = useState<string | null>(null)

  const open = useCallback(
    async (id: string) => {
      setBusy(id)
      try {
        const m = await viewerDrafts()
        const fileId = await m.openDraft(id)
        useDrafts.getState().hideToast()
        navigate(`/view/${fileId}`)
      } catch (e) {
        toast.error(d('drafts.openFailed', 'Could not open the draft'), (e as Error).message)
      } finally {
        setBusy(null)
      }
    },
    [navigate],
  )

  /** Asks first; resolves true when the draft was discarded. */
  const discard = useCallback(async (id: string): Promise<boolean> => {
    const draft = useDrafts.getState().drafts.find((x) => x.id === id)
    const name = draft?.name ?? d('drafts.thisDraft', 'this draft')
    if (!window.confirm(d('drafts.confirmDiscard', 'Discard the unsaved changes in “{name}”? This cannot be undone.', { name }))) return false
    setBusy(id)
    try {
      const m = await viewerDrafts()
      await m.discardDraft(id)
      toast.info(d('drafts.discarded', 'Draft discarded'))
      return true
    } catch (e) {
      toast.error(d('drafts.discardFailed', 'Could not discard the draft'), (e as Error).message)
      return false
    } finally {
      setBusy(null)
    }
  }, [])

  return { open, discard, busy }
}

/** Drafts worth offering on this page (not the document that is on screen right now). */
export function useVisibleDrafts(): DraftSummary[] {
  const drafts = useDrafts((s) => s.drafts)
  const attached = useDrafts((s) => s.attached)
  const { pathname } = useLocation()
  const onScreen = pathname.startsWith('/view/') ? pathname.slice('/view/'.length, '/view/'.length + 32) : null
  return useMemo(() => drafts.filter((x) => !onScreen || attached[x.id] !== onScreen), [drafts, attached, onScreen])
}

