/**
 * Tables: pick a Table tag, see its rows and cells, mark header rows/columns (TH with scope and
 * Headers/ID links), set cell spans and header scope, or retype single cells. Spans, scope, IDs and
 * Headers come from the tags report (the cells' /A /Table attributes).
 */
import { useEffect, useMemo, useState } from 'react'
import { Table } from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, EmptyState } from '../../../components/ui'
import { flattenTree, inputCls, labelCls, layoutGrid, type TagNode } from './a11yApi'
import { useWorkspace } from './context'
import { ErrorNote, Hint, Loading, NeedsTags, PanelHeading } from './common'
import { translate, useT } from '../../../lib/i18n'

const GROUPS = new Set(['THead', 'TBody', 'TFoot'])
const CELLS = new Set(['TD', 'TH'])

function tableRows(t: TagNode): TagNode[][] {
  const rows: TagNode[][] = []
  const go = (n: TagNode, depth: number) => {
    for (const k of n.children) {
      if (k.role === 'TR') rows.push(k.children.filter((c) => CELLS.has(c.role)))
      else if (GROUPS.has(k.role) && depth < 4) go(k, depth + 1)
    }
  }
  go(t, 0)
  return rows
}

const spanOfNode = (c: TagNode) => ({ rs: Math.max(1, c.rowspan ?? 1), cs: Math.max(1, c.colspan ?? 1) })

type Scope = 'Row' | 'Column' | 'Both' | 'None'
const SCOPE_LABEL: Record<Scope, string> = { get Column() { return translate('accessibility.tablesPanel.columnHeader') }, get Row() { return translate('accessibility.tablesPanel.rowHeader') }, get Both() { return translate('accessibility.tablesPanel.rowAndColumnHeader') }, get None() { return translate('accessibility.tablesPanel.noScope') } }

export default function TablesPanel() {
  const tr = useT()
  const ws = useWorkspace()
  const { tags, tagsError, setHighlight } = ws
  const tables = useMemo(() => (tags ? flattenTree(tags.tree).filter((n) => n.role === 'Table') : []), [tags])
  const [tableId, setTableId] = useState<string | null>(null)
  const [cellId, setCellId] = useState<string | null>(null)
  const table = tables.find((t) => t.id === tableId) ?? tables[0] ?? null
  const rows = useMemo(() => (table ? tableRows(table) : []), [table])
  const spans = useMemo(() => new Map(rows.flat().map((c) => [c.id, spanOfNode(c)])), [rows])
  const spanOf = (id: string) => spans.get(id) ?? { rs: 1, cs: 1 }
  const grid = useMemo(() => layoutGrid(rows, (id) => spans.get(id) ?? { rs: 1, cs: 1 }), [rows, spans])
  const [hRows, setHRows] = useState(1)
  const [hCols, setHCols] = useState(0)
  const [scope, setScope] = useState<'auto' | 'column' | 'row' | 'both'>('auto')
  const [rowspan, setRowspan] = useState(1)
  const [colspan, setColspan] = useState(1)
  const [cellScope, setCellScope] = useState<Scope>('None')

  useEffect(() => () => setHighlight(null), [setHighlight])

  // Prefill from the current table: leading all-TH rows, leading TH columns.
  useEffect(() => {
    if (!rows.length) return
    let r = 0
    while (r < rows.length && rows[r].length && rows[r].every((c) => c.role === 'TH')) r++
    let c = 0
    while (c < 10 && rows.slice(r).length && rows.slice(r).every((row) => row[c]?.role === 'TH')) c++
    setHRows(r || (rows.length > 1 ? 1 : 0))
    setHCols(c)
    setCellId(null)
  }, [rows])

  if (tagsError) return <ErrorNote>{tagsError}</ErrorNote>
  if (!tags) return <Loading label={tr('accessibility.tablesPanel.readingTags')} />
  if (!tags.tagged) return <NeedsTags what={tr('accessibility.tablesPanel.theTableEditor')} />
  if (!tables.length)
    return (
      <EmptyState
        compact
        icon={<Table />}
        title={tr('accessibility.tablesPanel.noTables')}
        description={tr('accessibility.tablesPanel.noTableTagsWereFound')}
      />
    )

  const cell = cellId ? rows.flat().find((c) => c.id === cellId) ?? null : null
  const maxCols = grid.width
  // Grid slots each row's cells occupy, counting cells from earlier rows that span into it.
  const occupied = rows.map(() => 0)
  rows.forEach((row, r) =>
    row.forEach((c) => {
      const { rs, cs } = spanOf(c.id)
      for (let dr = 0; dr < rs && r + dr < rows.length; dr++) occupied[r + dr] += cs
    }),
  )
  const pickCell = (c: TagNode) => {
    const next = c.id === cellId ? null : c.id
    setCellId(next)
    const sp = spanOf(c.id)
    setRowspan(sp.rs)
    setColspan(sp.cs)
    setCellScope(c.scope ?? 'None')
  }
  const applySpan = (c: TagNode) => void ws.apply('/api/a11y/tables/spans', { cell_id: c.id, rowspan, colspan }, 'Set cell span')
  const applyScope = (c: TagNode, sc: Scope) => void ws.apply('/api/a11y/tags/edit', { ops: [{ op: 'set-scope', id: c.id, scope: sc }] }, `Set header scope: ${SCOPE_LABEL[sc]}`)
  const headerName = (eid: string) => rows.flat().find((x) => x.element_id === eid)?.text || eid

  const hover = (n: TagNode | null) => setHighlight(n?.bbox && n.page ? { page: n.page, bbox: n.bbox } : null)

  return (
    <div className="space-y-3">
      <PanelHeading title={tr('accessibility.tablesPanel.tables')}>
        <Badge tone="neutral">{tables.length}</Badge>
      </PanelHeading>
      <div>
        <label htmlFor="tbl-pick" className={labelCls}>
          {tr('accessibility.tablesPanel.table')}
        </label>
        <select
          id="tbl-pick"
          className={inputCls}
          value={table?.id ?? ''}
          onChange={(e) => {
            setTableId(e.target.value)
            const t = tables.find((x) => x.id === e.target.value)
            if (t?.page) ws.setPage(t.page)
          }}
        >
          {tables.map((t, i) => (
            <option key={t.id} value={t.id}>
              {tr('accessibility.tablesPanel.tableCountPagePageLength', { count: i + 1, page: t.page ?? '?', length: tableRows(t).length })}
            </option>
          ))}
        </select>
      </div>

      {table && (
        <>
          {rows.length === 0 ? (
            <Hint>{tr('accessibility.tablesPanel.thisTableHasNoTr')}</Hint>
          ) : (
            <div className="overflow-auto rounded-xl border border-border" onMouseLeave={() => hover(null)}>
              <table className="w-full border-collapse text-[11px]">
                <caption className="sr-only">{tr('accessibility.tablesPanel.cellsOfTheSelectedTable')}</caption>
                <tbody>
                  {rows.map((row, r) => (
                    <tr key={r}>
                      {row.map((c) => (
                        <td key={c.id} rowSpan={spanOf(c.id).rs > 1 ? spanOf(c.id).rs : undefined} colSpan={spanOf(c.id).cs > 1 ? spanOf(c.id).cs : undefined} className="border border-border p-0 align-top">
                          <button
                            type="button"
                            onClick={() => pickCell(c)}
                            onMouseEnter={() => hover(c)}
                            onFocus={() => hover(c)}
                            aria-pressed={c.id === cellId}
                            aria-label={tr('accessibility.tablesPanel.rowCountColumnCount2Value', { count: r + 1, count2: (grid.col.get(c.id) ?? 0) + 1, value: c.role === 'TH' ? tr('accessibility.tablesPanel.headerCellValue', { value: c.scope ? tr('accessibility.tablesPanel.scopeScope', { scope: c.scope.toLowerCase() }) : tr('accessibility.tablesPanel.noScope2') }) : tr('accessibility.tablesPanel.dataCell'), spanLabel: spanLabel(spanOf(c.id)), text: c.text || 'empty' })}
                            className={clsx(
                              'block w-full min-w-14 max-w-40 truncate px-1.5 py-1 text-left focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-brand-500',
                              c.role === 'TH' ? 'bg-orange-50 font-semibold text-orange-800 dark:bg-orange-500/15 dark:text-orange-200' : 'hover:bg-surface-2',
                              c.id === cellId && 'ring-2 ring-inset ring-[var(--accent)]',
                            )}
                          >
                            {c.text || <span className="text-muted">—</span>}
                            {(c.role === 'TH' || spanOf(c.id).rs > 1 || spanOf(c.id).cs > 1) && (
                              <span className="mt-0.5 flex gap-1 text-[9px] font-normal text-muted" aria-hidden="true">
                                {c.role === 'TH' && <span title={tr('accessibility.tablesPanel.scope')}>{c.scope ? c.scope.charAt(0) : '?'}</span>}
                                {spanOf(c.id).cs > 1 && <span>↔{spanOf(c.id).cs}</span>}
                                {spanOf(c.id).rs > 1 && <span>↕{spanOf(c.id).rs}</span>}
                              </span>
                            )}
                          </button>
                        </td>
                      ))}
                      {Array.from({ length: Math.max(0, maxCols - occupied[r]) }, (_, i) => (
                        <td key={`pad${i}`} className="border border-dashed border-border" aria-hidden="true" />
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          <section aria-labelledby="tbl-headers" className="rounded-xl border border-border p-3">
            <h3 id="tbl-headers" className="mb-2 text-sm font-semibold">
              {tr('accessibility.tablesPanel.headerCells')}
            </h3>
            <div className="grid grid-cols-3 gap-2">
              <div>
                <label htmlFor="tbl-hr" className={labelCls}>
                  {tr('accessibility.tablesPanel.headerRows')}
                </label>
                <input id="tbl-hr" type="number" min={0} max={50} className={inputCls} value={hRows} onChange={(e) => setHRows(clamp(e.target.valueAsNumber, 0, 50))} />
              </div>
              <div>
                <label htmlFor="tbl-hc" className={labelCls}>
                  {tr('accessibility.tablesPanel.headerColumns')}
                </label>
                <input id="tbl-hc" type="number" min={0} max={50} className={inputCls} value={hCols} onChange={(e) => setHCols(clamp(e.target.valueAsNumber, 0, 50))} />
              </div>
              <div>
                <label htmlFor="tbl-scope" className={labelCls}>
                  {tr('accessibility.tablesPanel.scope')}
                </label>
                <select id="tbl-scope" className={inputCls} value={scope} onChange={(e) => setScope(e.target.value as typeof scope)}>
                  <option value="auto">{tr('common.automatic')}</option>
                  <option value="column">{tr('accessibility.tablesPanel.column')}</option>
                  <option value="row">{tr('accessibility.tablesPanel.row')}</option>
                  <option value="both">{tr('accessibility.tablesPanel.both')}</option>
                </select>
              </div>
            </div>
            <Hint>{tr('accessibility.tablesPanel.headerRowsBecomeColumnHeaders')}</Hint>
            <div className="mt-2 flex justify-end">
              <Button
                size="sm"
                disabled={ws.busy || rows.length === 0}
                onClick={() => void ws.apply('/api/a11y/tables/headers', { table_id: table.id, header_rows: hRows, header_cols: hCols, scope }, 'Set table headers')}
              >
                {tr('accessibility.tablesPanel.applyHeaders')}
              </Button>
            </div>
          </section>

          <section aria-labelledby="tbl-cell" className="rounded-xl border border-border p-3">
            <h3 id="tbl-cell" className="mb-2 text-sm font-semibold">
              {tr('accessibility.tablesPanel.selectedCell')}
            </h3>
            {!cell ? (
              <Hint>{tr('accessibility.tablesPanel.selectACellAboveTo')}</Hint>
            ) : (
              <>
                <p className="mb-2 truncate text-xs text-muted">
                  {cell.role} <span className="font-mono">#{cell.id}</span> {cell.text && `· ${cell.text}`}
                </p>
                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <label htmlFor="tbl-rs" className={labelCls}>
                      {tr('accessibility.tablesPanel.rowsSpanned')}
                    </label>
                    <input id="tbl-rs" type="number" min={1} max={1000} className={inputCls} value={rowspan} onChange={(e) => setRowspan(clamp(e.target.valueAsNumber, 1, 1000))} />
                  </div>
                  <div>
                    <label htmlFor="tbl-cs" className={labelCls}>
                      {tr('accessibility.tablesPanel.columnsSpanned')}
                    </label>
                    <input id="tbl-cs" type="number" min={1} max={1000} className={inputCls} value={colspan} onChange={(e) => setColspan(clamp(e.target.valueAsNumber, 1, 1000))} />
                  </div>
                </div>
                <Hint>
                  {tr('accessibility.tablesPanel.currentSpanRsRowValue', { rs: spanOf(cell.id).rs, value: spanOf(cell.id).rs === 1 ? '' : 's', cs: spanOf(cell.id).cs, value2: spanOf(cell.id).cs === 1 ? '' : 's' })}
                  {cell.role === 'TD' && (cell.headers?.length ? tr('accessibility.tablesPanel.readWithMap', { map: cell.headers.map(headerName).join(', ') }) : tr('accessibility.tablesPanel.notLinkedToAnyHeader'))}
                </Hint>
                {cell.role === 'TH' && (
                  <fieldset className="mt-2">
                    <legend className={labelCls}>{tr('accessibility.tablesPanel.headerScope')}{cell.element_id ? tr('accessibility.tablesPanel.idElementId', { element_id: cell.element_id }) : ''}</legend>
                    <div className="flex flex-wrap gap-2">
                      <select aria-label={tr('accessibility.tablesPanel.scopeOfThisHeaderCell')} className={inputCls + ' w-auto! flex-1'} value={cellScope} onChange={(e) => setCellScope(e.target.value as Scope)}>
                        {(Object.keys(SCOPE_LABEL) as Scope[]).map((k) => (
                          <option key={k} value={k}>
                            {SCOPE_LABEL[k]}
                          </option>
                        ))}
                      </select>
                      <Button size="sm" variant="secondary" disabled={ws.busy || cellScope === (cell.scope ?? 'None')} onClick={() => applyScope(cell, cellScope)}>
                        {tr('accessibility.tablesPanel.applyScope')}
                      </Button>
                    </div>
                    {!cell.scope && <p className="mt-1 text-[11px] text-amber-700 dark:text-amber-300">{tr('accessibility.tablesPanel.headerCellsWithoutAScope')}</p>}
                  </fieldset>
                )}
                <div className="mt-2 flex flex-wrap justify-end gap-2">
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={ws.busy}
                    onClick={() => void ws.apply('/api/a11y/tags/edit', { ops: [{ op: 'retype', id: cell.id, type: cell.role === 'TH' ? 'TD' : 'TH' }] }, cell.role === 'TH' ? 'Make data cell' : 'Make header cell')}
                  >
                    {tr('accessibility.tablesPanel.make')} {cell.role === 'TH' ? 'data' : 'header'} {tr('accessibility.tablesPanel.cell')}
                  </Button>
                  <Button size="sm" disabled={ws.busy || (rowspan === spanOf(cell.id).rs && colspan === spanOf(cell.id).cs)} onClick={() => applySpan(cell)}>
                    {tr('accessibility.tablesPanel.applySpan')}
                  </Button>
                </div>
              </>
            )}
          </section>
        </>
      )}
    </div>
  )
}

function spanLabel({ rs, cs }: { rs: number; cs: number }): string {
  const parts = [rs > 1 ? `spans ${rs} rows` : '', cs > 1 ? `spans ${cs} columns` : ''].filter(Boolean)
  return parts.length ? `, ${parts.join(', ')}` : ''
}

function clamp(v: number, lo: number, hi: number): number {
  return Number.isFinite(v) ? Math.min(hi, Math.max(lo, Math.round(v))) : lo
}
