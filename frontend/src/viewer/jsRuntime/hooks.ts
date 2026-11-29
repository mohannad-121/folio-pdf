/** React glue: which scripts a document has, whether they may run, and starting the sandbox. */
import { useEffect, useState } from 'react'
import { useViewer } from '../store'
import { disposeRuntime, documentScripts, ensureRuntime, pageChanged, runtimeFor } from './formEvents'
import { jsAllowed, useJsPrefs, type JsPrefs } from './gate'
import type { DocScripts } from './scripts'
import { useJsDoc } from './state'

/** The active document's scripts (null while loading). */
export function useDocScripts(): DocScripts | null {
  const fileId = useViewer((s) => s.fileId)
  const ready = useViewer((s) => !!s.doc)
  const [state, setState] = useState<{ fileId: string; scripts: DocScripts } | null>(null)
  useEffect(() => {
    if (!fileId || !ready) return
    let live = true
    void documentScripts(fileId).then((scripts) => {
      if (live) setState({ fileId, scripts })
    })
    return () => {
      live = false
    }
  }, [fileId, ready])
  return state && state.fileId === fileId ? state.scripts : null
}

export interface FormRuntime {
  prefs: JsPrefs
  /** The user allows scripts for this document. */
  allowed: boolean
  scripts: DocScripts | null
  /** Scripts exist and the sandbox runs them. */
  active: boolean
  status: 'off' | 'loading' | 'ready' | 'error'
  error: string | null
}

/** Start the sandbox when scripts exist and may run; stop it when the preference turns off. */
export function useFormRuntime(): FormRuntime {
  const prefs = useJsPrefs()
  const fileId = useViewer((s) => s.fileId)
  const fingerprint = useViewer((s) => s.fingerprint)
  const page = useViewer((s) => s.currentPage)
  const scripts = useDocScripts()
  const allowed = jsAllowed(prefs, [fingerprint, fileId])
  const doc = useJsDoc(fileId)
  const wanted = allowed && !!scripts && scripts.count > 0
  useEffect(() => {
    if (!fileId) return
    if (wanted) void ensureRuntime().then(() => pageChanged(useViewer.getState().currentPage))
    else if (runtimeFor(fileId)) disposeRuntime(fileId)
  }, [fileId, wanted])
  useEffect(() => {
    if (wanted && doc.status === 'ready') void pageChanged(page)
  }, [wanted, doc.status, page])
  return { prefs, allowed, scripts, active: wanted && doc.status === 'ready', status: wanted ? doc.status : 'off', error: doc.error }
}
