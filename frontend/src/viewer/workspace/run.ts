/**
 * Running catalog tools on the open document from the left panel.
 *
 * In place: `runInPlace` goes through docSwap.runServerChange, so the tab keeps its view and the
 * new version replaces the open document (refused while there are unsaved edits). The version it
 * replaced is kept by id, and `undoInPlace` switches the tab back to it.
 */
import type { NavigateFunction } from 'react-router-dom'
import { ApiError, downloadUrl, getFile, runTool, type FileOut, type ToolResult } from '../../lib/api'
import type { MessageKey } from '../../lib/i18n'
import { errorMessage, saveToLibrary } from '../../lib/libraryClient'
import { handleGatingError } from '../../lib/upgrade'
import { useCheckout } from '../../lib/paddle'
import { openOutput, runServerChange } from '../docSwap'
import { useViewer } from '../store'
import { w } from './text'

export type InPlaceOutcome =
  | { ok: true; result: ToolResult; previous: string; current: string }
  | { ok: false; reason: 'refused' }
  | { ok: false; reason: 'error'; message: string; gated: boolean }

export function errorOf(e: unknown): { message: string; gated: boolean } {
  if (handleGatingError(e)) return { message: w('ws.needsPlan', 'This tool needs a higher plan.'), gated: true }
  if (e instanceof ApiError) return { message: e.message, gated: false }
  return { message: (e as Error)?.message || String(e), gated: false }
}

/** Run `endpoint` with `body(fileId, password)` against the open document and swap in the result. */
export async function runInPlace(endpoint: string, body: (fileId: string, password: string | undefined) => Record<string, unknown>, label: string, onProgress?: (frac: number, message: string) => void): Promise<InPlaceOutcome> {
  let failure: unknown = null
  let previous = ''
  const r = await runServerChange(
    async (fid, pw) => {
      previous = fid
      try {
        return await runTool(endpoint, body(fid, pw), onProgress)
      } catch (e) {
        failure = e
        throw e
      }
    },
    { label: label as MessageKey, contentChanged: true },
  )
  if (r) return { ok: true, result: r, previous, current: useViewer.getState().fileId ?? previous }
  if (failure) {
    const { message, gated } = errorOfQuiet(failure)
    return { ok: false, reason: 'error', message, gated }
  }
  return { ok: false, reason: 'refused' }
}

/** runServerChange already showed the upgrade prompt / toast; only describe the error here. */
function errorOfQuiet(e: unknown): { message: string; gated: boolean } {
  if (e instanceof ApiError && (e.status === 402 || e.code === 'upgrade_required' || e.code === 'daily_limit')) return { message: w('ws.needsPlan', 'This tool needs a higher plan.'), gated: true }
  if (e instanceof ApiError) return { message: e.message, gated: false }
  return { message: (e as Error)?.message || String(e), gated: false }
}

/** Switch the open document back to the version `previous` (Undo of an in-place tool). */
export async function undoInPlace(previous: string): Promise<boolean> {
  const r = await runServerChange(async () => ({ outputs: [await getFile(previous)], data: {}, warnings: [] }), {
    label: w('ws.undoing', 'Undoing…') as MessageKey,
    contentChanged: true,
    success: w('ws.undone', 'Restored the previous version'),
  })
  return !!r
}

export function isPdf(f: Pick<FileOut, 'content_type' | 'name'>): boolean {
  return f.content_type === 'application/pdf' || /\.pdf$/i.test(f.name)
}

export function downloadOutput(f: FileOut): void {
  openOutput(downloadUrl(f), true, f.name)
}

/** Open an output: PDFs in a new viewer tab, anything else in the browser (it may download). */
export function openOutputFile(f: FileOut, navigate: NavigateFunction): void {
  if (isPdf(f)) navigate(`/view/${f.file_id}`)
  else openOutput(downloadUrl(f, true), false, f.name)
}

export async function saveOutputToLibrary(f: FileOut): Promise<boolean> {
  const s = useViewer.getState()
  try {
    await saveToLibrary(f.file_id, { name: f.name, source: 'tool:workspace', dedupe: true })
    s.notify('success', w('ws.savedToLibrary', 'Saved “{name}” to your library', { name: f.name }))
    return true
  } catch (e) {
    if (e instanceof ApiError && e.status === 401) {
      s.notify('info', w('ws.signInForLibrary', 'Sign in to keep files in your library.'), { label: w('ws.signIn', 'Sign in'), onClick: () => useCheckout.getState().openAuth('signin') })
      return false
    }
    if (!handleGatingError(e)) s.notify('error', w('ws.libraryFailed', 'Could not save to the library: {error}', { error: errorMessage(e) }))
    return false
  }
}
