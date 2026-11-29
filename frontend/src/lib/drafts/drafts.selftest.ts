/**
 * Integration self-test of the viewer draft flow (viewer/drafts.ts) against real viewer stores,
 * with the in-memory draft storage (no IndexedDB under Node) and a fake pdf.js document. Run with
 *   node src/lib/drafts/run-selftest.mjs        (from frontend/)
 *
 * Traces: edit -> leave the viewer -> "Saved as draft" toast -> back -> edits intact;
 *         edit -> reload (fresh stores) -> restore prompt -> Restore -> edits back;
 *         save / undo to clean -> draft deleted; discard of an open draft clears its edits.
 */
import type { PdfInfo } from '../api'
import { dirtyFileIds, discardDraft, dismissCandidate, flushDrafts, leaveViewer, openDraft, restoreCandidateFor, restoreInto, settleDiscards, startDraftAutosave } from '../../viewer/drafts'
import { useShell } from '../../viewer/shell'
import { destroyDocStore, docStore, type DocStore } from '../../viewer/store'
import type { PDFDocumentProxy } from '../../viewer/pdfjs'
import { getDraft, listDrafts } from './db'
import { useDrafts } from './store'

type Case = [string, () => Promise<void>]
const cases: Case[] = []
const test = (name: string, fn: () => Promise<void>) => cases.push([name, fn])
function eq(a: unknown, b: unknown, msg = '') {
  const ja = JSON.stringify(a)
  const jb = JSON.stringify(b)
  if (ja !== jb) throw new Error(`${msg} expected ${jb}, got ${ja}`)
}
function ok(v: unknown, msg: string) {
  if (!v) throw new Error(msg)
}
const tick = (ms = 0) => new Promise((r) => setTimeout(r, ms))

const PDF = new Uint8Array([37, 80, 68, 70, 45, 49, 46, 55, 10, 1, 2, 3])
function fakeDoc(): PDFDocumentProxy {
  return { getData: async () => PDF.slice(), loadingTask: { destroy: async () => undefined } } as unknown as PDFDocumentProxy
}
function info(fileId: string): PdfInfo {
  return { file: { file_id: fileId, name: 'Contract.pdf', size: PDF.byteLength, content_type: 'application/pdf', download_url: '', page_count: 3 }, page_count: 3, encrypted: false, metadata: {}, pages: [], outline: [], has_forms: false, has_text: true }
}

/** Open a tab and "load" its document the way ViewerPage does. */
function openLoaded(fileId: string): DocStore {
  useShell.getState().openTab(fileId, { title: 'Contract' })
  const s = docStore(fileId)!
  s.getState().openDocument({ fileId, info: info(fileId), doc: fakeDoc(), fingerprint: 'fp-contract-3' })
  return s
}

const A = '1'.repeat(32)
const B = '2'.repeat(32)

// Every file id "exists" on the server for these tests (no re-upload needed).
globalThis.fetch = (async () => new Response('{"file_id":"x"}', { status: 200, headers: { 'content-type': 'application/json' } })) as typeof fetch

test('edit -> leave viewer -> toast -> continue: edits intact and a draft is stored', async () => {
  startDraftAutosave()
  const s = openLoaded(A)
  s.getState().addOp({ type: 'note', page: 2, point: [10, 10], text: 'check this', color: '#ff0', icon: 'Comment' } as never)
  s.getState().setFormValue('name', 'Ann', 1)
  s.getState().scrollToPage(2)
  eq(dirtyFileIds(), [A], 'dirty docs')
  await leaveViewer()
  const toast = useDrafts.getState().toast
  ok(toast && toast.fileId === A && toast.count === 1, 'toast offers the way back')
  const rows = await listDrafts()
  eq(rows.length, 1, 'one draft')
  eq(rows[0].changes, 2, 'changes')
  eq(rows[0].state.currentPage, 2, 'page')
  ok(rows[0].hasBase, 'base bytes stored')
  // "Continue editing" only navigates back: the store kept everything.
  eq(docStore(A)!.getState().ops.length, 2, 'ops still in memory')
  eq(useDrafts.getState().attached[rows[0].id], A, 'draft attached to the tab')
  eq(await openDraft(rows[0].id), A, 'open goes to the live tab')
})

test('edit -> reload -> restore prompt -> Restore brings the edits back', async () => {
  const before = (await listDrafts())[0]
  // Simulate a reload: the tab's store is gone, a fresh one loads the same file.
  useShell.setState({ tabs: [], activeId: null })
  destroyDocStore(A)
  await tick()
  useDrafts.setState({ attached: {} })
  const s = openLoaded(A)
  await useDrafts.getState().refresh()
  const cand = restoreCandidateFor(s)
  eq(cand, before.id, 'prompt offers the draft')
  await restoreInto(A, cand!)
  eq(s.getState().ops.length, 2, 'ops restored')
  eq(s.getState().currentPage, 2, 'page restored')
  eq(restoreCandidateFor(s), null, 'no prompt once restored')
  // Further edits update the same draft.
  s.getState().addOp({ type: 'note', page: 1, point: [1, 1], text: 'more', color: '#ff0', icon: 'Comment' } as never)
  await flushDrafts()
  const rows = await listDrafts()
  eq(rows.length, 1, 'still one draft')
  eq(rows[0].id, before.id, 'same id')
  eq(rows[0].changes, 3, 'updated')
})

test('the same bytes uploaded again (new file id) also match; Start fresh hides the prompt', async () => {
  const s = openLoaded(B)
  await useDrafts.getState().refresh()
  // The draft is attached to the open tab A, so it is not offered for B...
  eq(restoreCandidateFor(s), null, 'attached draft not offered')
  // ...until that tab is gone.
  useDrafts.setState({ attached: {} })
  ok(restoreCandidateFor(s), 'offered by fingerprint + size')
  dismissCandidate(s)
  eq(restoreCandidateFor(s), null, 'start fresh')
  useShell.getState().closeTab(B)
  await tick()
  await flushDrafts()
})

test('clean again (undo / save) deletes the draft', async () => {
  const s = docStore(A)!
  const id = (await listDrafts())[0].id
  s.getState().clearEdits()
  await tick(10)
  eq(await getDraft(id), null, 'draft gone after save/discard')
  eq(useDrafts.getState().drafts.length, 0, 'list updated')
})

test('discarding the draft of an open document also discards its edits', async () => {
  const s = docStore(A)!
  s.getState().addOp({ type: 'note', page: 1, point: [1, 1], text: 'x', color: '#ff0', icon: 'Comment' } as never)
  await flushDrafts()
  const id = (await listDrafts())[0].id
  await discardDraft(id)
  await tick(10)
  eq(s.getState().ops.length, 0, 'edits discarded')
  eq((await listDrafts()).length, 0, 'no draft')
})

test('a fit-mode change alone is saved into the draft', async () => {
  const s = docStore(A)!
  s.getState().addOp({ type: 'note', page: 1, point: [1, 1], text: 'fit', color: '#ff0', icon: 'Comment' } as never)
  await flushDrafts()
  const zoom = s.getState().zoom
  const next = s.getState().fitMode === 'page' ? 'width' : 'page'
  s.getState().setZoom(zoom, next as never)
  await tick(1400)
  const rows = await listDrafts()
  eq(rows.length, 1, 'one draft')
  eq(rows[0].state.fitMode, next, 'fit mode persisted without another edit')
  await discardDraft(rows[0].id)
})

test('closing a dirty tab after confirming deletes its draft', async () => {
  const s = docStore(A)!
  s.getState().addOp({ type: 'note', page: 1, point: [1, 1], text: 'bye', color: '#ff0', icon: 'Comment' } as never)
  await flushDrafts()
  const id = (await listDrafts())[0].id
  eq(useDrafts.getState().attached[id], A, 'attached while open')
  // useTabActions.closeTab: confirm "Close it and discard them?" -> shell.closeTab.
  useShell.getState().closeTab(A)
  await settleDiscards()
  eq(await getDraft(id), null, 'draft deleted from storage')
  eq(useDrafts.getState().drafts.length, 0, 'header / Home list empty')
  eq(useDrafts.getState().attached[id], undefined, 'not attached')
  // Reopening the same file offers nothing to restore.
  const again = openLoaded(A)
  await useDrafts.getState().refresh()
  eq(restoreCandidateFor(again), null, 'no restore prompt')
})

let failed = 0
for (const [name, fn] of cases) {
  try {
    await fn()
    console.log(`ok   ${name}`)
  } catch (e) {
    failed++
    console.error(`FAIL ${name}\n     ${(e as Error).stack ?? e}`)
  }
}
console.log(failed ? `${failed} of ${cases.length} failed` : `all ${cases.length} passed`)
export const failures = failed
