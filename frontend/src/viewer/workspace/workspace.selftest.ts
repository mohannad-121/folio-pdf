/**
 * Unit tests for the workspace's pure helpers (no React, no backend). Run with
 *   node src/viewer/workspace/run-selftest.mjs
 * (loads this module through Vite so `import.meta.glob` in the tool catalog works).
 */
import { TOOLS, TOOLS_BY_ID } from '../../lib/tools'
import { placeTip } from '../components/tipPlace'
import { DEFAULT_ORDER, DEFAULT_VISIBLE, GROUP_TOOLBAR, normaliseConfig, presetConfig, splitToolbar, TOOLBAR_META } from '../toolbarConfig'
import { TOOLBAR_HINTS } from '../toolbarHints'
import {
  buildBody,
  catalogRow,
  catalogRows,
  combineConversion,
  convertShort,
  CONVERT_TARGETS,
  defaultValues,
  GROUP_ORDER,
  keepsResult,
  groupRows,
  MAX_PINS,
  normalisePins,
  OTHER_TARGETS,
  resultKindFor,
  rowById,
  searchRows,
  sectioned,
  sizeChange,
  summariseReport,
  togglePin,
  WORKSPACE_TOOLS,
} from './catalog'
import { clampWidth, PANEL_MAX, PANEL_MIN } from './store'
import { leavesDocument } from './actions'

type Case = [string, () => void]
const cases: Case[] = []
const test = (name: string, fn: () => void) => cases.push([name, fn])

function eq(a: unknown, b: unknown, msg = '') {
  const ja = JSON.stringify(a)
  const jb = JSON.stringify(b)
  if (ja !== jb) throw new Error(`${msg} expected ${jb}, got ${ja}`)
}
function ok(v: unknown, msg: string) {
  if (!v) throw new Error(msg)
}

test('the main list has 20 unique tools that resolve', () => {
  eq(WORKSPACE_TOOLS.length, 20, 'count')
  eq(new Set(WORKSPACE_TOOLS.map((t) => t.id)).size, 20, 'unique ids')
  for (const t of WORKSPACE_TOOLS) {
    if (t.action.kind === 'doc') for (const id of t.action.tools) ok(TOOLS_BY_ID[id], `${t.id}: catalog tool ${id} exists`)
  }
})

test('every mode tab has rows; convert opens the convert panel', () => {
  for (const g of GROUP_ORDER) ok(groupRows(g).length > 0, `rows for ${g}`)
  eq(groupRows('convert')[0].action, { kind: 'panel', panel: 'convert' })
})

test('sectioned puts pins first and keeps every row once', () => {
  const secs = sectioned(WORKSPACE_TOOLS, ['compress', 'nope'])
  eq(secs[0].key, 'pinned')
  eq(secs[0].rows.map((r) => r.id), ['compress'])
  const ids = secs.flatMap((s) => s.rows.map((r) => r.id))
  eq(ids.length, 20, 'all rows once')
})

test('pins toggle, cap and normalise', () => {
  eq(togglePin([], 'edit'), ['edit'])
  eq(togglePin(['edit'], 'edit'), [])
  const many = Array.from({ length: 12 }, (_, i) => WORKSPACE_TOOLS[i].id).reduce<string[]>((p, id) => togglePin(p, id), [])
  eq(many.length, MAX_PINS)
  eq(normalisePins(['edit', 'edit', 5, 'bogus', 'cat:compress']), ['edit', 'cat:compress'])
  eq(normalisePins('x'), [])
})

test('catalog rows map viewer tools to modes and the rest to doc panels', () => {
  eq(catalogRow('redact')?.action, { kind: 'mode', mode: 'redact' })
  eq(catalogRow('compress')?.action, { kind: 'doc', tools: ['compress'], result: 'replace' })
  eq(catalogRow('pdf-to-word')?.action, { kind: 'panel', panel: 'convert' })
  eq(catalogRow('missing-tool'), undefined)
  eq(catalogRows().length, TOOLS.length)
  ok(rowById('cat:watermark'), 'cat: rows resolve')
})

test('result kinds', () => {
  eq(resultKindFor('protect'), 'copy')
  eq(resultKindFor('compress'), 'replace')
  eq(resultKindFor('compare'), 'copy')
  eq(resultKindFor('accessibility'), 'report')
  eq(resultKindFor('pdf-to-excel'), 'download')
  eq(resultKindFor('page-numbers', { kind: 'doc', tools: ['page-numbers'], result: 'replace' }), 'replace')
})

test('search ranks label prefixes first and needs every word', () => {
  const rows = [...WORKSPACE_TOOLS, ...catalogRows()]
  eq(searchRows('compress', rows)[0].id, 'compress')
  ok(searchRows('word', rows).some((r) => r.id === 'convert' || r.id === 'cat:pdf-to-word'), 'word finds export')
  eq(searchRows('zzzz qqq', rows), [])
  eq(searchRows('', rows, 3).length, 3)
})

test('request bodies follow the tool page rules', () => {
  const compress = TOOLS_BY_ID.compress
  const b = buildBody(compress, 'f1', { ...defaultValues(compress), remove_metadata: true }, { password: 'pw' })
  eq(b.file_ids, ['f1'], 'multiple-input tools take file_ids')
  eq(b.level, 'medium')
  eq(b.remove_metadata, true)
  eq(b.password, 'pw')
  const compare = TOOLS_BY_ID.compare
  eq(buildBody(compare, 'a', defaultValues(compare), { second: 'b' }).file_ids, ['a', 'b'])
  const pn = TOOLS_BY_ID['page-numbers']
  const body = buildBody(pn, 'x', { ...defaultValues(pn), start: Number.NaN, format: '' })
  eq(body.file_id, 'x')
  ok(!('start' in body) && !('format' in body), 'empty / NaN values are dropped')
  const hidden = buildBody(pn, 'x', defaultValues(pn), { visible: (k) => k !== 'position' })
  ok(!('position' in hidden), 'hidden fields are not sent')
})

test('convert targets exist and button labels follow the options', () => {
  for (const t of [...CONVERT_TARGETS, ...OTHER_TARGETS]) ok(TOOLS_BY_ID[t.tool], `${t.id} -> ${t.tool}`)
  const img = CONVERT_TARGETS.find((t) => t.id === 'image')!
  eq(convertShort(img, { format: 'png' }), 'PNG')
  eq(convertShort(img, { format: 'jpeg' }), 'JPEG')
  eq(convertShort(CONVERT_TARGETS[0], {}), 'DOCX')
})

test('size change and report summaries', () => {
  eq(sizeChange(1000, 620), '-38%')
  eq(sizeChange(0, 5), '')
  const r = summariseReport({ passed: false, score: 72, issues: [{ message: 'Missing alt text', severity: 'error', page: 2 }, { title: 'No language' }], meta: { pages: 3 } })
  eq(r.total, 2)
  eq(r.issues[0], { text: 'Missing alt text', level: 'error', page: 2 })
  ok(r.facts.some(([k, v]) => k === 'Passed' && v === 'No'), 'boolean facts')
  ok(r.facts.some(([k]) => k === 'Meta: Pages'), 'nested facts')
})

test('panel width is clamped', () => {
  eq(clampWidth(10), PANEL_MIN)
  eq(clampWidth(9999), PANEL_MAX)
  eq(clampWidth('x'), 280)
})

test('toolbar: default preset, focus sets and hints', () => {
  const fresh = normaliseConfig(null)
  eq(fresh, presetConfig('default'))
  const { visible, overflow } = splitToolbar(fresh)
  eq(visible, DEFAULT_ORDER.filter((id) => DEFAULT_VISIBLE.includes(id)))
  ok(overflow.length > 10 && !overflow.includes('spacer'), 'rare tools are in More tools')
  for (const ids of Object.values(GROUP_TOOLBAR)) for (const id of ids) ok(TOOLBAR_META[id], `known item ${id}`)
  const focused = splitToolbar(fresh, GROUP_TOOLBAR.esign)
  ok(focused.visible.includes('sign') && focused.visible.includes('certify') && !focused.visible.includes('draw'), 'esign set')
  ok(focused.overflow.includes('draw'), 'others in More')
  for (const id of DEFAULT_ORDER) if (id !== 'spacer' && !['markup', 'shapes', 'edit-text', 'measure'].includes(id)) ok(TOOLBAR_HINTS[id], `hint for ${id}`)
  // a saved config keeps its own visibility
  eq(normaliseConfig({ order: DEFAULT_ORDER, hidden: [] }).hidden, [])
})

test('tooltips flip and stay on screen', () => {
  const r = { left: 100, top: 10, right: 132, bottom: 42, width: 32, height: 32 }
  eq(placeTip(r, 120, 40, 'bottom', 1000, 800), { left: 56, top: 50, side: 'bottom' })
  eq(placeTip({ ...r, top: 760, bottom: 792 }, 120, 40, 'bottom', 1000, 800).side, 'top')
  eq(placeTip({ ...r, left: 960, right: 992 }, 120, 40, 'right', 1000, 800).side, 'left')
  eq(placeTip({ ...r, left: 0, right: 32 }, 120, 40, 'bottom', 1000, 800).left, 6)
})

test('in-place result (Undo) only survives while the document is the version it made', () => {
  const done = { k: 'done', previous: 'v1', current: 'v2' }
  ok(keepsResult(done, 'replace', 'v2'), 'kept on its own version')
  ok(!keepsResult(done, 'replace', 'v3'), 'dropped after a later change')
  ok(keepsResult({ ...done, undone: true }, 'replace', 'v1'), 'undone result kept on the restored version')
  ok(!keepsResult({ ...done, undone: true }, 'replace', 'v2'), 'undone result dropped elsewhere')
  ok(!keepsResult(done, 'copy', 'v2'), 'copies never keep')
  ok(!keepsResult({ k: 'error' }, 'replace', 'v2'), 'only done phases')
})

test('combine converts Office, text and HTML files before merging', () => {
  eq(combineConversion({ file_id: 'a', name: 'x.pdf', content_type: 'application/pdf' }), null)
  eq(combineConversion({ file_id: 'a', name: 'photo.JPG', content_type: 'image/jpeg' }), null)
  eq(combineConversion({ file_id: 'a', name: 'r.docx', content_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' }), { endpoint: '/api/convert/office-to-pdf', body: { file_ids: ['a'] } })
  eq(combineConversion({ file_id: 'a', name: 'sheet.xlsx', content_type: '' })?.endpoint, '/api/convert/office-to-pdf')
  eq(combineConversion({ file_id: 'a', name: 'notes.md', content_type: 'text/markdown' }), { endpoint: '/api/convert/text-to-pdf', body: { file_id: 'a', markdown: true } })
  eq(combineConversion({ file_id: 'a', name: 'page.html', content_type: 'text/html' }), { endpoint: '/api/convert/html-to-pdf', body: { file_id: 'a' } })
  for (const t of ['/api/convert/office-to-pdf', '/api/convert/text-to-pdf', '/api/convert/html-to-pdf']) ok(TOOLS.some((x) => x.endpoint === t), `catalog has ${t}`)
})

test('rows that leave the document are flagged', () => {
  const rows = catalogRows()
  const img = rows.find((r) => r.id === 'cat:images-to-pdf')
  ok(img && leavesDocument(img), 'Images to PDF opens its own page')
  const compress = WORKSPACE_TOOLS.find((r) => r.id === 'compress')
  ok(compress && !leavesDocument(compress), 'Compress acts on the open document')
  ok(!WORKSPACE_TOOLS.some((r) => r.action.kind === 'mode' && leavesDocument(r)), 'modes stay')
})

let failed = 0
for (const [name, fn] of cases) {
  try {
    fn()
    console.log(`ok   ${name}`)
  } catch (e) {
    failed++
    console.log(`FAIL ${name}: ${(e as Error).message}`)
  }
}
console.log(`${cases.length - failed}/${cases.length} passed`)
export const failures = failed
