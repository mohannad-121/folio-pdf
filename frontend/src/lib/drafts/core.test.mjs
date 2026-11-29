// Unit tests for the pure draft helpers (lib/drafts/core.ts). No browser, no backend:
//   node --test src/lib/drafts/core.test.mjs        (from frontend/, Node >= 22.18 strips the types)
import assert from 'node:assert/strict'
import test from 'node:test'
import {
  changeCountOf,
  DRAFT_MAX_AGE_MS,
  DRAFT_UNDO_STEPS,
  DRAFT_VERSION,
  draftMatchesDocument,
  findDraftFor,
  imageIdsOf,
  isDirty,
  isDraftId,
  newDraftId,
  parseDraft,
  planEviction,
  remapImageIds,
  serializeDraft,
  sortDrafts,
  stateSignature,
  summaryOf,
} from './core.ts'

const FID = 'a'.repeat(32)
const IMG = 'b'.repeat(32)
const IMG2 = 'c'.repeat(32)

function input(over = {}) {
  return {
    id: 'd_abcdefghijklmnop',
    name: 'Contract',
    baseFileId: FID,
    fingerprint: 'fp-3',
    pageCount: 3,
    hasBase: true,
    baseSize: 1000,
    size: 1500,
    images: [{ fileId: IMG, name: 'logo', type: 'image/png', size: 500 }],
    now: 1_000_000,
    ops: [
      { id: 'o1', op: { type: 'text', page: 1, rect: [0, 0, 10, 10], text: 'Hi' } },
      { id: 'o2', op: { type: 'image', page: 2, rect: [0, 0, 5, 5], image_file_id: IMG, rotate: 0 } },
      { id: 'o3', op: { type: 'form_value', page: 1, field_name: 'name', value: 'Ann' } },
    ],
    past: [[], [{ id: 'o1', op: { type: 'text', page: 1, rect: [0, 0, 10, 10], text: 'H' } }]],
    newFields: [{ type: 'text', name: 'f1', page: 1, rect: [1, 1, 2, 2] }],
    measurements: [],
    currentPage: 2,
    zoom: 1.25,
    fitMode: null,
    ...over,
  }
}

test('dirty detection counts edits and new fields', () => {
  assert.equal(changeCountOf({ ops: [], newFields: [] }), 0)
  assert.equal(isDirty({ ops: [], newFields: [] }), false)
  assert.equal(isDirty({ ops: [{}], newFields: [] }), true)
  assert.equal(isDirty({ ops: [], newFields: [{}] }), true)
  assert.equal(changeCountOf({ ops: [{}, {}], newFields: [{}] }), 3)
})

test('serialise -> parse round-trips the full edit state', () => {
  const rec = serializeDraft(input())
  assert.equal(rec.version, DRAFT_VERSION)
  assert.equal(rec.changes, 4)
  assert.equal(rec.updatedAt, 1_000_000)
  assert.equal(rec.createdAt, 1_000_000)
  // Through a structured-clone-like copy (what IndexedDB stores).
  const back = parseDraft(JSON.parse(JSON.stringify(rec)))
  assert.ok(back)
  assert.deepEqual(back, rec)
  assert.equal(back.state.currentPage, 2)
  assert.equal(back.state.zoom, 1.25)
  assert.equal(back.state.ops[2].op.value, 'Ann')
  assert.equal(back.baseSize, 1000)
})

test('serialise deep-copies (later mutations of live state do not leak in)', () => {
  const inp = input()
  const rec = serializeDraft(inp)
  inp.ops[0].op.text = 'changed'
  assert.equal(rec.state.ops[0].op.text, 'Hi')
})

test('serialise keeps a bounded undo history and clamps view values', () => {
  const past = Array.from({ length: DRAFT_UNDO_STEPS + 15 }, (_, i) => [{ id: `p${i}`, op: { type: 'note', page: 1 } }])
  const rec = serializeDraft(input({ past, zoom: 99, currentPage: -4, fitMode: 'bogus' }))
  assert.equal(rec.state.past.length, DRAFT_UNDO_STEPS)
  assert.equal(rec.state.past.at(-1)[0].id, `p${DRAFT_UNDO_STEPS + 14}`)
  assert.equal(rec.state.zoom, 8)
  assert.equal(rec.state.currentPage, 1)
  assert.equal(rec.state.fitMode, null)
})

test('parse rejects foreign or corrupt records', () => {
  const ok = serializeDraft(input())
  assert.equal(parseDraft(null), null)
  assert.equal(parseDraft({ ...ok, version: 99 }), null)
  assert.equal(parseDraft({ ...ok, id: '../../etc' }), null)
  assert.equal(parseDraft({ ...ok, baseFileId: 'not-a-file' }), null)
  assert.equal(parseDraft({ ...ok, state: { ...ok.state, ops: [{ id: 1 }] } }), null)
  assert.equal(parseDraft({ ...ok, state: null }), null)
  // Bad images / fields are dropped, not fatal.
  const lenient = parseDraft({ ...ok, images: [{ fileId: 'x' }, ok.images[0]], state: { ...ok.state, newFields: [1, null, { name: 'f' }] } })
  assert.equal(lenient.images.length, 1)
  assert.equal(lenient.state.newFields.length, 1)
})

test('draft ids are well-formed and validated', () => {
  const id = newDraftId()
  assert.ok(isDraftId(id), id)
  assert.notEqual(newDraftId(), id)
  assert.equal(isDraftId('d_short'), false)
  assert.equal(isDraftId('x_abcdefghijklmnop'), false)
})

test('summary drops the edit state', () => {
  const s = summaryOf(serializeDraft(input()))
  assert.equal('state' in s, false)
  assert.equal(s.name, 'Contract')
})

test('eviction: expired drafts first, then oldest until within the byte budget', () => {
  const now = 100 * 86400_000
  const drafts = [
    { id: 'old', size: 10, updatedAt: now - DRAFT_MAX_AGE_MS - 1 },
    { id: 'a', size: 100, updatedAt: now - 3000 },
    { id: 'b', size: 100, updatedAt: now - 2000 },
    { id: 'c', size: 100, updatedAt: now - 1000 },
  ]
  assert.deepEqual(planEviction(drafts, { now, maxBytes: 1000 }), ['old'])
  assert.deepEqual(planEviction(drafts, { now, maxBytes: 150 }), ['old', 'a', 'b'])
  // Kept drafts (open documents) are never evicted, even when over budget or old.
  assert.deepEqual(planEviction(drafts, { now, maxBytes: 150, keep: new Set(['a', 'old']) }), ['b', 'c'])
  assert.deepEqual(planEviction([], { now }), [])
})

test('finding and matching the draft of an opened document', () => {
  const drafts = [
    { id: 'd1', fingerprint: 'fp', updatedAt: 1, baseFileId: FID, baseSize: 10 },
    { id: 'd2', fingerprint: 'fp', updatedAt: 5, baseFileId: FID, baseSize: 10 },
    { id: 'd3', fingerprint: 'other', updatedAt: 9, baseFileId: FID, baseSize: 10 },
  ]
  assert.equal(findDraftFor(drafts, 'fp').id, 'd2')
  assert.equal(findDraftFor(drafts, 'fp', new Set(['d2'])).id, 'd1')
  assert.equal(findDraftFor(drafts, null), null)
  const d = drafts[0]
  assert.equal(draftMatchesDocument(d, { fileId: FID, fingerprint: null }), true)
  assert.equal(draftMatchesDocument(d, { fileId: IMG, fingerprint: 'fp', size: 10 }), true)
  assert.equal(draftMatchesDocument(d, { fileId: IMG, fingerprint: 'fp', size: 11 }), false)
  assert.equal(draftMatchesDocument(d, { fileId: IMG, fingerprint: 'nope', size: 10 }), false)
  assert.equal(draftMatchesDocument({ ...d, baseSize: 0 }, { fileId: IMG, fingerprint: 'fp', size: 11 }), true)
})

test('image ids are collected from edits and undo history, and remapped after re-upload', () => {
  const inp = input()
  const past = [[{ id: 'x', op: { type: 'signature', page: 1, image_file_id: IMG2 } }]]
  assert.deepEqual(imageIdsOf(inp.ops, past).sort(), [IMG, IMG2])
  const mapped = remapImageIds(inp.ops, { [IMG]: IMG2 })
  assert.equal(mapped[1].op.image_file_id, IMG2)
  assert.equal(mapped[0], inp.ops[0])
  assert.equal(remapImageIds(inp.ops, {}), inp.ops)
})

test('state signature changes with edits and position only', () => {
  const st = serializeDraft(input()).state
  const a = stateSignature(st, 'n')
  assert.equal(stateSignature({ ...st }, 'n'), a)
  assert.notEqual(stateSignature({ ...st, currentPage: 3 }, 'n'), a)
  assert.notEqual(stateSignature({ ...st, ops: st.ops.slice(1) }, 'n'), a)
  assert.notEqual(stateSignature(st, 'renamed'), a)
})

test('drafts sort newest first', () => {
  assert.deepEqual(
    sortDrafts([{ updatedAt: 1 }, { updatedAt: 3 }, { updatedAt: 2 }]).map((x) => x.updatedAt),
    [3, 2, 1],
  )
})
