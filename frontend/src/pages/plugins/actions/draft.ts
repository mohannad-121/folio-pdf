/** Builder draft state: saved steps plus a stable client-side key per step. */
import type { ActionDef, Step } from './api'

export type DraftStep = Step & { uid: string }
export type Draft = Omit<ActionDef, 'steps'> & { steps: DraftStep[] }

let uidSeq = 0
export const uid = () => `s${Date.now().toString(36)}${(uidSeq++).toString(36)}`
export const toDraft = (a: ActionDef): Draft => ({ ...a, steps: a.steps.map((s) => ({ ...s, options: { ...s.options }, uid: uid() })) })
export const fromDraft = (d: Draft): ActionDef => ({ ...d, steps: d.steps.map(({ uid: _u, ...s }) => s) })
