/** Signature validation of the open document (POST /api/certs/verify), kept in its store. */
import { runTool } from '../lib/api'
import type { VerifyResult } from './designTypes'
import { errorText } from './docSwap'
import { docStore, useViewer } from './store'

let onlineChecks = false

export function onlineChecksEnabled(): boolean {
  return onlineChecks
}

export function setOnlineChecks(b: boolean): void {
  onlineChecks = b
}

/** Re-validate the signatures of the active document (after signing, trusting...). */
export function refreshSignatures(): void {
  const s = useViewer.getState()
  if (s.fileId) void verify(s.fileId)
}

export async function verify(fileId: string): Promise<void> {
  const store = docStore(fileId)
  if (!store) return
  const st = store.getState()
  store.setState({ signatureCheck: { status: 'loading', fileId, data: st.signatureCheck.fileId === fileId ? st.signatureCheck.data : null, error: null } })
  try {
    const r = await runTool('/api/certs/verify', { file_id: fileId, password: st.password ?? null, allow_fetching: onlineChecks })
    if (store.getState().fileId !== fileId) return
    store.setState({ signatureCheck: { status: 'ready', fileId, data: r.data as unknown as VerifyResult, error: null } })
  } catch (e) {
    if (store.getState().fileId !== fileId) return
    store.setState({ signatureCheck: { status: 'error', fileId, data: null, error: errorText(e) } })
  }
}

