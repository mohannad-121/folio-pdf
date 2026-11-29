/** Redaction code sets: browse built-in sets, create / edit / reorder / import / export your own. */
import { useMemo, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { ArrowDown, ArrowUp, ClipboardPaste, CopyPlus, Download, FileSpreadsheet, Pencil, Plus, Search, Tags, Trash2, Upload, X } from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, Card, Dialog, EmptyState, Skeleton, toast } from '../../../components/ui'
import { createCodeSet, deleteCodeSet, exportCodeSet, updateCodeSet, type Code, type CodeSet } from './policiesApi'
import { MAX_CODE_LEN, MAX_DESC_LEN, parseCodeFile, parseLines, slug, toCsv, downloadText, validateCodes } from './codeFiles'
import { Field, Notice } from './shared'
import { inputCls, message, readLocalText, triggerDownload } from './sharedUtils'

export default function CodeSetsPanel({ sets, reload, onUse }: { sets: CodeSet[] | null; reload: () => Promise<void>; onUse: (s: CodeSet) => void }) {
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [editor, setEditor] = useState<{ set: CodeSet | null; seed: Partial<CodeSet> } | null>(null)
  const [deleting, setDeleting] = useState<CodeSet | null>(null)
  const importInput = useRef<HTMLInputElement>(null)

  const selected = sets?.find((s) => s.id === selectedId) ?? sets?.[0] ?? null
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!selected) return []
    return q ? selected.codes.filter((c) => c.code.toLowerCase().includes(q) || c.description.toLowerCase().includes(q)) : selected.codes
  }, [selected, query])

  const doImport = async (f: File | undefined) => {
    if (!f) return
    try {
      const parsed = parseCodeFile(await readLocalText(f))
      if (!parsed.codes.length) throw new Error('No codes found in the file.')
      setEditor({ set: null, seed: { name: parsed.name ?? f.name.replace(/\.(json|csv|txt)$/i, '').replace(/\.redaction-codes$/i, ''), description: parsed.description ?? '', codes: parsed.codes } })
    } catch (e) {
      toast.error('Could not import the file', e instanceof SyntaxError ? 'The file is not valid JSON.' : message(e))
    } finally {
      if (importInput.current) importInput.current.value = ''
    }
  }

  const exportJson = async (s: CodeSet) => {
    try {
      const res = await exportCodeSet(s.id)
      if (res.outputs[0]) triggerDownload(res.outputs[0])
    } catch (e) {
      toast.error('Export failed', message(e))
    }
  }

  const remove = async (s: CodeSet) => {
    try {
      await deleteCodeSet(s.id)
      toast.success('Code set deleted', s.name)
      setSelectedId(null)
      await reload()
    } catch (e) {
      toast.error('Could not delete the code set', message(e))
    } finally {
      setDeleting(null)
    }
  }

  const onListKey = (e: KeyboardEvent<HTMLUListElement>) => {
    if (!sets?.length || (e.key !== 'ArrowDown' && e.key !== 'ArrowUp')) return
    e.preventDefault()
    const i = sets.findIndex((s) => s.id === selected?.id)
    const next = sets[(i + (e.key === 'ArrowDown' ? 1 : -1) + sets.length) % sets.length]
    setSelectedId(next.id)
    ;(e.currentTarget.querySelector(`[data-set="${CSS.escape(next.id)}"]`) as HTMLElement | null)?.focus()
  }

  return (
    <div className="grid gap-6 lg:grid-cols-[18rem_1fr]">
      <Card padding="sm" as="aside" className="h-fit">
        <div className="mb-2 flex items-center gap-1 px-1">
          <h2 className="mr-auto text-sm font-semibold">Code sets</h2>
          <input ref={importInput} type="file" accept=".json,.csv,.txt,application/json,text/csv" className="sr-only" tabIndex={-1} aria-hidden="true" onChange={(e) => void doImport(e.target.files?.[0])} />
          <Button size="xs" variant="ghost" leftIcon={<Upload />} onClick={() => importInput.current?.click()} aria-label="Import JSON or CSV">
            Import
          </Button>
          <Button size="xs" leftIcon={<Plus />} onClick={() => setEditor({ set: null, seed: { codes: [{ code: '', description: '' }] } })}>
            New
          </Button>
        </div>
        {sets === null ? (
          <div className="space-y-2 p-1">
            {[0, 1, 2, 3].map((i) => (
              <Skeleton key={i} className="h-10 w-full" />
            ))}
          </div>
        ) : (
          <ul role="listbox" aria-label="Code sets" className="space-y-0.5" onKeyDown={onListKey}>
            {sets.map((s) => {
              const active = s.id === selected?.id
              return (
                <li key={s.id} role="option" aria-selected={active}>
                  <button
                    type="button"
                    data-set={s.id}
                    tabIndex={active ? 0 : -1}
                    onClick={() => setSelectedId(s.id)}
                    className={clsx('flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-sm transition focus-visible:outline-2 focus-visible:outline-brand-500', active ? 'bg-surface-2 font-medium text-fg' : 'text-muted hover:bg-surface-2 hover:text-fg')}
                  >
                    <Tags size={14} className="shrink-0" aria-hidden="true" />
                    <span className="min-w-0 flex-1 truncate">{s.name}</span>
                    {s.builtin ? <Badge tone="brand">Built-in</Badge> : <span className="text-xs text-muted">{s.codes.length}</span>}
                  </button>
                </li>
              )
            })}
          </ul>
        )}
      </Card>

      <Card padding="lg" as="section" aria-live="polite">
        {!selected ? (
          sets === null ? <Skeleton className="h-64 w-full" /> : <EmptyState icon={<Tags />} title="No code sets" />
        ) : (
          <>
            <div className="mb-4 flex flex-wrap items-start gap-3">
              <div className="min-w-0 flex-1">
                <h2 className="text-lg font-semibold tracking-tight">{selected.name}</h2>
                {selected.description && <p className="mt-0.5 text-sm text-muted">{selected.description}</p>}
                <p className="mt-1 text-xs text-muted">
                  {selected.codes.length} code{selected.codes.length === 1 ? '' : 's'}
                  {selected.builtin ? ' · Built-in, read only' : ''}
                </p>
              </div>
              <div className="flex flex-wrap gap-1.5">
                <Button size="sm" onClick={() => onUse(selected)}>
                  Redact with this set
                </Button>
                {selected.builtin ? (
                  <Button size="sm" variant="secondary" leftIcon={<CopyPlus />} onClick={() => setEditor({ set: null, seed: { name: `${selected.name} (custom)`, description: selected.description, codes: selected.codes } })}>
                    Copy to my sets
                  </Button>
                ) : (
                  <Button size="sm" variant="secondary" leftIcon={<Pencil />} onClick={() => setEditor({ set: selected, seed: selected })}>
                    Edit
                  </Button>
                )}
                <Button size="sm" variant="ghost" leftIcon={<Download />} onClick={() => void exportJson(selected)}>
                  JSON
                </Button>
                <Button size="sm" variant="ghost" leftIcon={<FileSpreadsheet />} onClick={() => downloadText(toCsv(selected.codes), `${slug(selected.name)}.redaction-codes.csv`, 'text/csv')}>
                  CSV
                </Button>
                {!selected.builtin && (
                  <Button size="sm" variant="ghost" className="text-red-600 dark:text-red-400" leftIcon={<Trash2 />} onClick={() => setDeleting(selected)}>
                    Delete
                  </Button>
                )}
              </div>
            </div>
            <label className="relative mb-3 block">
              <span className="sr-only">Filter codes</span>
              <Search size={15} className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-muted" aria-hidden="true" />
              <input className={clsx(inputCls, 'pl-9')} placeholder="Filter codes" value={query} onChange={(e) => setQuery(e.target.value)} />
            </label>
            {filtered.length ? (
              <div className="overflow-x-auto rounded-xl border border-border">
                <table className="w-full text-left text-sm">
                  <thead className="bg-surface-2 text-xs text-muted">
                    <tr>
                      <th scope="col" className="w-40 px-3 py-2 font-medium">Code</th>
                      <th scope="col" className="px-3 py-2 font-medium">Description</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border">
                    {filtered.map((c) => (
                      <tr key={c.code}>
                        <td className="px-3 py-2 align-top font-mono text-xs font-semibold whitespace-nowrap">{c.code}</td>
                        <td className="px-3 py-2 text-muted">{c.description || '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <EmptyState compact icon={<Search />} title="No codes match" />
            )}
          </>
        )}
      </Card>

      <CodeSetEditor
        state={editor}
        onClose={() => setEditor(null)}
        onSaved={(s) => {
          setEditor(null)
          setSelectedId(s.id)
          toast.success('Code set saved', s.name)
          void reload()
        }}
      />

      <Dialog open={!!deleting} onClose={() => setDeleting(null)} size="sm" title="Delete code set?" description={deleting ? `“${deleting.name}” will be removed. Documents already redacted keep their labels.` : undefined}>
        <div className="flex justify-end gap-2 px-5 py-4">
          <Button variant="ghost" onClick={() => setDeleting(null)}>
            Cancel
          </Button>
          <Button variant="danger" onClick={() => deleting && void remove(deleting)} data-autofocus>
            Delete
          </Button>
        </div>
      </Dialog>
    </div>
  )
}

/* ---------------------------------------------------------------- editor */

interface Row extends Code {
  key: number
}

let rowSeq = 0
const toRows = (codes: Code[] | undefined): Row[] => (codes ?? []).map((c) => ({ code: c.code, description: c.description, key: ++rowSeq }))

type EditorState = { set: CodeSet | null; seed: Partial<CodeSet> }

function CodeSetEditor({ state, onClose, onSaved }: { state: EditorState | null; onClose: () => void; onSaved: (s: CodeSet) => void }) {
  return (
    <Dialog open={!!state} onClose={onClose} size="lg" title={state?.set ? `Edit “${state.set.name}”` : 'New code set'} description="Codes label each redaction box (e.g. “(b)(6)”); descriptions appear in the redaction log.">
      {/* Dialog children mount on open, so the editor starts from the seed every time. */}
      {state && <CodeSetForm state={state} onClose={onClose} onSaved={onSaved} />}
    </Dialog>
  )
}

function CodeSetForm({ state, onClose, onSaved }: { state: EditorState; onClose: () => void; onSaved: (s: CodeSet) => void }) {
  const [name, setName] = useState(state.seed.name ?? '')
  const [description, setDescription] = useState(state.seed.description ?? '')
  const [rows, setRows] = useState<Row[]>(() => toRows(state.seed.codes))
  const [paste, setPaste] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [touched, setTouched] = useState(false)
  const [saving, setSaving] = useState(false)
  const tableRef = useRef<HTMLDivElement>(null)

  const validation = validateCodes(rows)
  const update = (i: number, patch: Partial<Code>) => setRows((rs) => rs.map((r, j) => (j === i ? { ...r, ...patch } : r)))
  const move = (i: number, d: -1 | 1) => {
    const j = i + d
    if (j < 0 || j >= rows.length) return
    setRows((rs) => {
      const next = [...rs]
      ;[next[i], next[j]] = [next[j], next[i]]
      return next
    })
    window.setTimeout(() => tableRef.current?.querySelector<HTMLInputElement>(`[data-row="${j}"]`)?.focus(), 0)
  }
  const addRow = () => {
    setRows((rs) => [...rs, { code: '', description: '', key: ++rowSeq }])
    window.setTimeout(() => tableRef.current?.querySelector<HTMLInputElement>(`[data-row="${rows.length}"]`)?.focus(), 0)
  }
  const onRowKey = (e: KeyboardEvent, i: number) => {
    if (e.altKey && (e.key === 'ArrowUp' || e.key === 'ArrowDown')) {
      e.preventDefault()
      move(i, e.key === 'ArrowUp' ? -1 : 1)
    }
  }

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setTouched(true)
    setError(null)
    if (!name.trim()) return setError('Give the code set a name.')
    const kept = rows.filter((r) => r.code.trim() || r.description.trim())
    if (kept.length !== rows.length) setRows(kept)
    const codes = kept.map((r) => ({ code: r.code.trim(), description: r.description.trim() }))
    const v = validateCodes(codes)
    if (v.general || Object.keys(v.rows).length) return setError(v.general ?? 'Fix the highlighted rows.')
    setSaving(true)
    try {
      const body = { name: name.trim(), description: description.trim(), codes }
      const res = state.set ? await updateCodeSet(state.set.id, body) : await createCodeSet(body)
      onSaved(res.set)
    } catch (err) {
      setError(message(err))
    } finally {
      setSaving(false)
    }
  }

  return (
      <form onSubmit={submit} className="flex max-h-[78vh] flex-col">
        <div className="space-y-4 overflow-y-auto px-5 py-4">
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Name">
              <input className={inputCls} value={name} onChange={(e) => setName(e.target.value)} maxLength={120} required data-autofocus />
            </Field>
            <Field label="Description (optional)">
              <input className={inputCls} value={description} onChange={(e) => setDescription(e.target.value)} maxLength={1000} />
            </Field>
          </div>

          <div ref={tableRef}>
            <div className="mb-2 flex items-center gap-2">
              <h3 className="mr-auto text-sm font-semibold">
                Codes <span className="font-normal text-muted">({rows.length})</span>
              </h3>
              <Button size="xs" variant="ghost" leftIcon={<ClipboardPaste />} onClick={() => setPaste(paste === null ? '' : null)} aria-expanded={paste !== null}>
                Paste list
              </Button>
              <Button size="xs" variant="secondary" leftIcon={<Plus />} onClick={addRow}>
                Add code
              </Button>
            </div>
            {paste !== null && (
              <div className="mb-3 space-y-2 rounded-xl border border-border bg-surface-2/50 p-3">
                <Field label="One code per line" help="Format: code | description (a tab or “ - ” also works). Added to the end of the list.">
                  <textarea className={clsx(inputCls, 'min-h-24 font-mono text-xs')} value={paste} onChange={(e) => setPaste(e.target.value)} placeholder={'HR-1 | Staff disciplinary matter\nLEGAL | Privileged legal advice'} />
                </Field>
                <div className="flex justify-end gap-2">
                  <Button size="xs" variant="ghost" onClick={() => setPaste(null)}>
                    Cancel
                  </Button>
                  <Button
                    size="xs"
                    onClick={() => {
                      const parsed = parseLines(paste)
                      setRows((rs) => [...rs.filter((r) => r.code || r.description), ...toRows(parsed)])
                      setPaste(null)
                      toast.info(`Added ${parsed.length} code${parsed.length === 1 ? '' : 's'}`)
                    }}
                  >
                    Add codes
                  </Button>
                </div>
              </div>
            )}
            <p className="mb-2 text-xs text-muted">Tip: Alt + ↑ / ↓ moves the focused row.</p>
            <ol className="space-y-2">
              {rows.map((r, i) => {
                const err = touched || r.code ? validation.rows[i] : undefined
                return (
                  <li key={r.key} className="rounded-xl border border-border p-2 sm:p-2.5">
                    <div className="flex flex-col gap-2 sm:flex-row sm:items-start">
                      <span className="hidden w-6 shrink-0 pt-2 text-right text-xs text-muted tabular-nums sm:block" aria-hidden="true">
                        {i + 1}
                      </span>
                      <label className="block sm:w-40">
                        <span className="sr-only">Code {i + 1}</span>
                        <input
                          data-row={i}
                          className={clsx(inputCls, 'font-mono text-xs', err && 'border-red-400 dark:border-red-500')}
                          value={r.code}
                          onChange={(e) => update(i, { code: e.target.value })}
                          onKeyDown={(e) => onRowKey(e, i)}
                          placeholder="(b)(6)"
                          maxLength={MAX_CODE_LEN}
                          aria-invalid={!!err}
                        />
                      </label>
                      <label className="block min-w-0 flex-1">
                        <span className="sr-only">Description of code {i + 1}</span>
                        <input className={inputCls} value={r.description} onChange={(e) => update(i, { description: e.target.value })} onKeyDown={(e) => onRowKey(e, i)} placeholder="Description" maxLength={MAX_DESC_LEN} />
                      </label>
                      <div className="flex shrink-0 gap-0.5 self-end sm:self-auto">
                        <button type="button" className="rounded-md p-2 text-muted hover:bg-surface-2 hover:text-fg disabled:opacity-30" disabled={i === 0} onClick={() => move(i, -1)} aria-label={`Move code ${i + 1} up`}>
                          <ArrowUp size={14} />
                        </button>
                        <button type="button" className="rounded-md p-2 text-muted hover:bg-surface-2 hover:text-fg disabled:opacity-30" disabled={i === rows.length - 1} onClick={() => move(i, 1)} aria-label={`Move code ${i + 1} down`}>
                          <ArrowDown size={14} />
                        </button>
                        <button type="button" className="rounded-md p-2 text-muted hover:bg-red-50 hover:text-red-600 dark:hover:bg-red-500/10" onClick={() => setRows((rs) => rs.filter((_, j) => j !== i))} aria-label={`Remove code ${i + 1}`}>
                          <X size={14} />
                        </button>
                      </div>
                    </div>
                    {err && <p className="mt-1 text-xs text-red-600 sm:pl-8 dark:text-red-400">{err}</p>}
                  </li>
                )
              })}
            </ol>
            {!rows.length && <p className="rounded-xl border border-dashed border-border py-6 text-center text-sm text-muted">No codes yet. Add one or paste a list.</p>}
          </div>
          {error && <Notice tone="error">{error}</Notice>}
        </div>
        <div className="flex flex-wrap items-center justify-end gap-2 border-t border-border px-5 py-3">
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={saving}>
            {state.set ? 'Save changes' : 'Create code set'}
          </Button>
        </div>
      </form>
  )
}
