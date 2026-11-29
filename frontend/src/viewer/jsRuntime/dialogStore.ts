/** Queue of dialogs that document scripts opened (see dialogs.ts). */
import { create } from 'zustand'

export type PendingDialog =
  | { id: number; kind: 'alert'; msg: string; title: string; icon: number; type: number; resolve: (v: number | typeof STOP_SCRIPTS) => void }
  | { id: number; kind: 'response'; question: string; title: string; def: string; password: boolean; label: string; resolve: (v: string | null | typeof STOP_SCRIPTS) => void }
  | { id: number; kind: 'confirm'; title: string; msg: string; detail: string; ok: string; resolve: (v: boolean) => void }

/** What a script dialog resolves with when the user chooses "Stop scripts". */
export const STOP_SCRIPTS = Symbol('stop-scripts')

export const useDialogQueue = create<{ items: PendingDialog[] }>()(() => ({ items: [] }))

export function dialogDone(id: number): void {
  useDialogQueue.setState((s) => ({ items: s.items.filter((x) => x.id !== id) }))
}
