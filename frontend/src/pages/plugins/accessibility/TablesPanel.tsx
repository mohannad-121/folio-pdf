/**
 * Tables: pick a Table tag, see its rows and cells, mark header rows/columns (TH with scope and
 * Headers/ID links) and set cell spans or retype single cells.
 */
import { useEffect, useMemo, useState } from 'react'
import { Table } from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, EmptyState } from '../../../components/ui'
import { estimateSpans, flattenTree, inputCls, labelCls, layoutGrid, nodeSig, type TagNode } from './a11yApi'
import { useWorkspace } from './context'
import { ErrorNote, Hint, Loading, NeedsTags, PanelHeading } from './common'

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

/**
 * Spans set through this panel, keyed by the cell's fingerprint: the tags report does not carry
 * RowSpan/ColSpan, and a span edit keeps ids and boxes, so this survives the re-read.
 */
const knownSpans = new Map<string, { rs: number; cs: number }>()
const spanKey = (c: TagNode) => {
  const sig = nodeSig(c)
  return sig ? `${c.id}|${sig}` : null
}

export default function TablesPanel() {
  const ws = useWorkspace()
  const { tags, tagsError, setHighlight } = ws
  const tables = useMemo(() => (tags ? flattenTree(tags.tree).filter((n) => n.role === 'Table') : []), [tags])
  const [tableId, setTableId] = useState<string | null>(null)
  const [cellId, setCellId] = useState<string | null>(null)
  const table = tables.find((t) => t.id === tableId) ?? tables[0] ?? null
  const rows = useMemo(() => (table ? tableRows(table) : []), [table])
  const [spanVer, setSpanVer] = useState(0)
  const spans = useMemo(() => {
    void spanVer
    const est = estimateSpans(rows)
    for (const c of rows.flat()) {
      const k = spanKey(c)
      const known = k ? knownSpans.get(k) : undefined
      if (known) est.set(c.id, known)
    }
    return est
  }, [rows, spanVer])
  const spanOf = (id: string) => spans.get(id) ?? { rs: 1, cs: 1 }
  const grid = useMemo(() => layoutGrid(rows, (id) => spans.get(id) ?? { rs: 1, cs: 1 }), [rows, spans])
  const [hRows, setHRows] = useState(1)
  const [hCols, setHCols] = useState(0)
  const [scope, setScope] = useState<'auto' | 'column' | 'row' | 'both'>('auto')
  const [rowspan, setRowspan] = useState(1)
  const [colspan, setColspan] = useState(1)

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
  if (!tags) return <Loading label="Reading tags…" />
  if (!tags.tagged) return <NeedsTags what="the table editor" />
  if (!tables.length)
    return (
      <EmptyState
        compact
        icon={<Table />}
        title="No tables"
        description="No Table tags were found. Auto-tag detects ruled tables; you can also retype a tag to Table in the Tags panel and add TR/TD children."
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
  }
  const applySpan = async (c: TagNode) => {
    const ok = await ws.apply('/api/a11y/tables/spans', { cell_id: c.id, rowspan, colspan }, 'Set cell span')
    const k = spanKey(c)
    if (ok && k) {
      knownSpans.set(k, { rs: rowspan, cs: colspan })
      setSpanVer((v) => v + 1)
    }
  }

  const hover = (n: TagNode | null) => setHighlight(n?.bbox && n.page ? { page: n.page, bbox: n.bbox } : null)

  return (
    <div className="space-y-3">
      <PanelHeading title="Tables">
        <Badge tone="neutral">{tables.length}</Badge>
      </PanelHeading>
      <div>
        <label htmlFor="tbl-pick" className={labelCls}>
          Table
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
              Table {i + 1} · page {t.page ?? '?'} · {tableRows(t).length} rows
            </option>
          ))}
        </select>
      </div>

      {table && (
        <>
          {rows.length === 0 ? (
            <Hint>This table has no TR rows with TD/TH cells. Add them in the Tags panel.</Hint>
          ) : (
            <div className="overflow-auto rounded-xl border border-border" onMouseLeave={() => hover(null)}>
              <table className="w-full border-collapse text-[11px]">
                <caption className="sr-only">Cells of the selected table. Select a cell to edit it.</caption>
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
                            aria-label={`Row ${r + 1}, column ${(grid.col.get(c.id) ?? 0) + 1}, ${c.role === 'TH' ? 'header' : 'data'} cell${spanLabel(spanOf(c.id))}: ${c.text || 'empty'}`}
                            className={clsx(
                              'block w-full min-w-14 max-w-40 truncate px-1.5 py-1 text-left focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-brand-500',
                              c.role === 'TH' ? 'bg-orange-50 font-semibold text-orange-800 dark:bg-orange-500/15 dark:text-orange-200' : 'hover:bg-surface-2',
                              c.id === cellId && 'ring-2 ring-inset ring-[var(--accent)]',
                            )}
                          >
                            {c.text || <span className="text-muted">—</span>}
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
              Header cells
            </h3>
            <div className="grid grid-cols-3 gap-2">
              <div>
                <label htmlFor="tbl-hr" className={labelCls}>
                  Header rows
                </label>
                <input id="tbl-hr" type="number" min={0} max={50} className={inputCls} value={hRows} onChange={(e) => setHRows(clamp(e.target.valueAsNumber, 0, 50))} />
              </div>
              <div>
                <label htmlFor="tbl-hc" className={labelCls}>
                  Header columns
                </label>
                <input id="tbl-hc" type="number" min={0} max={50} className={inputCls} value={hCols} onChange={(e) => setHCols(clamp(e.target.valueAsNumber, 0, 50))} />
              </div>
              <div>
                <label htmlFor="tbl-scope" className={labelCls}>
                  Scope
                </label>
                <select id="tbl-scope" className={inputCls} value={scope} onChange={(e) => setScope(e.target.value as typeof scope)}>
                  <option value="auto">Automatic</option>
                  <option value="column">Column</option>
                  <option value="row">Row</option>
                  <option value="both">Both</option>
                </select>
              </div>
            </div>
            <Hint>Header rows become column headers and header columns row headers; every data cell is linked to its headers.</Hint>
            <div className="mt-2 flex justify-end">
              <Button
                size="sm"
                disabled={ws.busy || rows.length === 0}
                onClick={() => void ws.apply('/api/a11y/tables/headers', { table_id: table.id, header_rows: hRows, header_cols: hCols, scope }, 'Set table headers')}
              >
                Apply headers
              </Button>
            </div>
          </section>

          <section aria-labelledby="tbl-cell" className="rounded-xl border border-border p-3">
            <h3 id="tbl-cell" className="mb-2 text-sm font-semibold">
              Selected cell
            </h3>
            {!cell ? (
              <Hint>Select a cell above to set its span or switch it between header and data.</Hint>
            ) : (
              <>
                <p className="mb-2 truncate text-xs text-muted">
                  {cell.role} <span className="font-mono">#{cell.id}</span> {cell.text && `· ${cell.text}`}
                </p>
                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <label htmlFor="tbl-rs" className={labelCls}>
                      Rows spanned
                    </label>
                    <input id="tbl-rs" type="number" min={1} max={1000} className={inputCls} value={rowspan} onChange={(e) => setRowspan(clamp(e.target.valueAsNumber, 1, 1000))} />
                  </div>
                  <div>
                    <label htmlFor="tbl-cs" className={labelCls}>
                      Columns spanned
                    </label>
                    <input id="tbl-cs" type="number" min={1} max={1000} className={inputCls} value={colspan} onChange={(e) => setColspan(clamp(e.target.valueAsNumber, 1, 1000))} />
                  </div>
                </div>
                <Hint>
                  {cell.id && knownSpans.has(spanKey(cell) ?? '')
                    ? 'Current span as set here.'
                    : 'Current span is estimated from the cell layout; check it before applying.'}
                </Hint>
                <div className="mt-2 flex flex-wrap justify-end gap-2">
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={ws.busy}
                    onClick={() => void ws.apply('/api/a11y/tags/edit', { ops: [{ op: 'retype', id: cell.id, type: cell.role === 'TH' ? 'TD' : 'TH' }] }, cell.role === 'TH' ? 'Make data cell' : 'Make header cell')}
                  >
                    Make {cell.role === 'TH' ? 'data' : 'header'} cell
                  </Button>
                  <Button size="sm" disabled={ws.busy} onClick={() => void applySpan(cell)}>
                    Apply span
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
