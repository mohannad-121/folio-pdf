import { useCallback, useMemo } from 'react'
import { useNavigate } from 'react-router-dom'
import { docStore, useShell } from '../shell'
import { dirtyCountOf } from '../store'
import { useT } from '../../lib/i18n'

/** Tab navigation that keeps the router URL (/view/<id>) in step with the active tab. */
export function useTabActions() {
  const tr = useT()
  const navigate = useNavigate()

  const switchTab = useCallback(
    (fileId: string) => {
      if (useShell.getState().activeId === fileId) return
      navigate(`/view/${fileId}`)
    },
    [navigate],
  )

  /** Close a tab, asking first when it has unsaved changes. Returns false when the user cancelled. */
  const closeTab = useCallback(
    (fileId: string): boolean => {
      const shell = useShell.getState()
      const store = docStore(fileId)
      const n = store ? dirtyCountOf(store.getState()) : 0
      const title = shell.tabs.find((t) => t.fileId === fileId)?.title ?? tr('viewer.hooks.useTabActions.thisDocument')
      if (n > 0 && !window.confirm(tr('viewer.hooks.useTabActions.titleHasNUnsavedChange', { title, n, value: n === 1 ? '' : 's' }))) return false
      const wasActive = shell.activeId === fileId
      const next = shell.closeTab(fileId)
      if (wasActive) navigate(next ? `/view/${next}` : '/view', { replace: true })
      return true
    },
    [navigate, tr],
  )

  const stepTab = useCallback(
    (delta: number) => {
      const id = useShell.getState().neighbourTab(delta)
      if (id) switchTab(id)
    },
    [switchTab],
  )

  return useMemo(() => ({ switchTab, closeTab, stepTab }), [switchTab, closeTab, stepTab])
}
