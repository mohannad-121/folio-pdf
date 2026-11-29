import { useCallback, useEffect, useId, useMemo, useRef, useState, type FormEvent } from 'react'
import { ArrowRight, Braces, Building2, FileSpreadsheet, FileText, LayoutTemplate, Plus, RefreshCw, Trash2, Upload, X } from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, Skeleton, Switch, toast } from '../../../components/ui'
import { formatBytes, getFile, getJson, postJson, sendJson, uploadFiles, type FileOut } from '../../../lib/api'
import { useSearchParams } from 'react-router-dom'
import { categoryAccent } from '../../../lib/theme'
import { TOOLS_BY_ID } from '../../../lib/tools'
import { handleGatingError } from '../../../lib/upgrade'
import Shell, { Field, Section } from './Shell'
import { useCreateRun } from './run'
import { useT } from '../../../lib/i18n'

interface TemplateField {
  name: string
  type: string
  value?: unknown
  options?: string[]
  multiline?: boolean
  on_state?: string
  tooltip?: string
}

interface Template {
  id: string
  name: string
  description: string
  kind: 'pdf' | 'docx'
  builtin: boolean
  page_count: number | null
  fields: TemplateField[]
  size: number
  created_at: string | null
  /** Your template is shared with an organization (teams). */
  shared?: boolean
  org_id?: string | null
  /** Shared with you by your organization: use only. */
  read_only?: boolean
  org_name?: string | null
}

interface BatchData {
  file: FileOut
  columns: string[]
  rows: Record<string, string>[]
  total: number
  max_rows: number
}

type Values = Record<string, string | boolean>

const FILLABLE = new Set(['text', 'checkbox', 'combobox', 'listbox', 'radio'])

function humanize(name: string): string {
  const s = name.replace(/[_-]+/g, ' ').trim()
  return s ? s[0].toUpperCase() + s.slice(1) : name
}

function skeletonJson(fields: TemplateField[]): string {
  return JSON.stringify(Object.fromEntries(fields.map((f) => [f.name, ''])), null, 2)
}

export default function TemplatesPage() {
  const tr = useT()
  const tool = TOOLS_BY_ID['pdf-templates']
  const state = useCreateRun(tool)
  const id = useId()
  const acc = categoryAccent(tool.category)
  const [templates, setTemplates] = useState<Template[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [values, setValues] = useState<Values>({})
  const [flatten, setFlatten] = useState(false)
  const [title, setTitle] = useState('')
  const [dataJson, setDataJson] = useState('{}')
  const [batchJson, setBatchJson] = useState('')
  const [output, setOutput] = useState<'pdf' | 'docx' | 'both'>('pdf')
  const [adding, setAdding] = useState(false)
  const [newName, setNewName] = useState('')
  const [newDesc, setNewDesc] = useState('')
  const [newFile, setNewFile] = useState<File | null>(null)
  const [storedFile, setStoredFile] = useState<FileOut | null>(null)
  const [params] = useSearchParams()
  const [saving, setSaving] = useState(false)
  const fileRef = useRef<HTMLInputElement>(null)
  const batchRef = useRef<HTMLInputElement>(null)
  const [batch, setBatch] = useState<BatchData | null>(null)
  const [batchBusy, setBatchBusy] = useState(false)
  const [batchError, setBatchError] = useState<string | null>(null)
  const [pattern, setPattern] = useState('')
  const [pdfOutput, setPdfOutput] = useState<'zip' | 'merged'>('zip')

  const loadBatch = async (f: File | undefined) => {
    if (!f) return
    setBatchBusy(true)
    setBatchError(null)
    try {
      const [up] = await uploadFiles([f])
      const prev = await postJson<Omit<BatchData, 'file'>>('/api/create/batch-preview', { file_id: up.file_id, rows: 5 })
      setBatch({ file: up, ...prev })
    } catch (e) {
      if (!handleGatingError(e)) setBatchError(e instanceof Error ? e.message : String(e))
      setBatch(null)
    } finally {
      setBatchBusy(false)
    }
  }

  const fetchTemplates = useCallback(
    () =>
      getJson<{ templates: Template[] }>('/api/create/templates').then(
        (res) => {
          setLoadError(null)
          setTemplates(res.templates)
        },
        (e: unknown) => setLoadError(e instanceof Error ? e.message : String(e)),
      ),
    [],
  )
  const load = fetchTemplates

  useEffect(() => {
    void fetchTemplates()
  }, [fetchTemplates])

  // "Continue with" from another tool: offer to save that file as a template.
  const presetId = params.get('file')
  useEffect(() => {
    if (!presetId) return
    getFile(presetId).then(
      (f) => {
        setStoredFile(f)
        setAdding(true)
      },
      () => undefined,
    )
  }, [presetId])

  const selected = useMemo(() => templates?.find((t) => t.id === selectedId) ?? null, [templates, selectedId])

  const choose = (t: Template) => {
    setSelectedId(t.id)
    setTitle('')
    setBatch(null)
    setBatchError(null)
    setPattern('')
    if (t.kind === 'pdf') {
      const v: Values = {}
      for (const f of t.fields) {
        if (f.type === 'checkbox') v[f.name] = false
        else if ((f.type === 'combobox' || f.type === 'listbox') && f.options?.length) v[f.name] = String(f.value ?? f.options[0])
        else v[f.name] = ''
      }
      setValues(v)
    } else {
      setDataJson(skeletonJson(t.fields))
      setBatchJson('')
    }
  }

  const saveTemplate = async (e: FormEvent) => {
    e.preventDefault()
    if (!newFile && !storedFile) return
    setSaving(true)
    try {
      const fileId = newFile ? (await uploadFiles([newFile]))[0].file_id : storedFile!.file_id
      const t = await sendJson<Template>('POST', '/api/create/templates', { file_id: fileId, name: newName.trim() || undefined, description: newDesc.trim() })
      toast.success(tr('create.templatesPage.templateSaved'), t.name)
      setAdding(false)
      setNewFile(null)
      setStoredFile(null)
      setNewName('')
      setNewDesc('')
      await load()
      choose(t)
    } catch (err) {
      if (!handleGatingError(err)) toast.error(tr('create.templatesPage.couldNotSaveTheTemplate'), err instanceof Error ? err.message : String(err))
    } finally {
      setSaving(false)
    }
  }

  const remove = async (t: Template) => {
    if (!window.confirm(tr('create.templatesPage.deleteTheTemplateName', { name: t.name }))) return
    try {
      await sendJson('DELETE', `/api/create/templates/${encodeURIComponent(t.id)}`)
      if (selectedId === t.id) setSelectedId(null)
      await load()
    } catch (err) {
      toast.error(tr('create.templatesPage.couldNotDeleteTheTemplate'), err instanceof Error ? err.message : String(err))
    }
  }

  const jsonError = (src: string, allowEmpty: boolean): string | null => {
    if (allowEmpty && !src.trim()) return null
    try {
      JSON.parse(src)
      return null
    } catch (e) {
      return e instanceof Error ? e.message : tr('create.templatesPage.invalidJson')
    }
  }
  const dataErr = selected?.kind === 'docx' ? jsonError(dataJson, true) : null
  const batchErr = selected?.kind === 'docx' ? jsonError(batchJson, true) : null

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!selected) return
    if (selected.kind === 'pdf') {
      const fill: Record<string, unknown> = {}
      for (const f of selected.fields) {
        const v = values[f.name]
        if (f.type === 'checkbox') {
          if (v === true) fill[f.name] = true
        } else if (typeof v === 'string' && v !== '') fill[f.name] = v
      }
      if (batch) {
        // One filled PDF per row; the values typed above are defaults the rows override.
        void state.run('/api/create/generate', { template_id: selected.id, data: fill, batch_file_id: batch.file.file_id, pdf_output: pdfOutput, flatten, ...(pattern.trim() ? { filename_pattern: pattern.trim() } : {}) })
        return
      }
      void state.run(tool.endpoint, { template_id: selected.id, fill, flatten, ...(title.trim() ? { title: title.trim() } : {}) })
    } else {
      if (dataErr || batchErr) return
      const body: Record<string, unknown> = { template_id: selected.id, output, data: dataJson.trim() ? JSON.parse(dataJson) : {} }
      if (batchJson.trim()) body.batch = JSON.parse(batchJson)
      if (batch) body.batch_file_id = batch.file.file_id
      if (pattern.trim()) body.filename_pattern = pattern.trim()
      void state.run('/api/create/generate', body)
    }
  }

  const fillable = selected?.fields.filter((f) => FILLABLE.has(f.type)) ?? []
  const groups = useMemo(() => {
    const list = templates ?? []
    return [
      { key: 'starter', title: null as string | null, items: list.filter((t) => t.builtin) },
      { key: 'mine', title: list.some((t) => !t.builtin && !t.read_only) ? tr('create.templatesPage.yourTemplates') : null, items: list.filter((t) => !t.builtin && !t.read_only) },
      { key: 'org', title: tr('common.organization'), items: list.filter((t) => t.read_only) },
    ].filter((g) => g.items.length > 0)
  }, [templates, tr])

  const batchPanel = selected && (
    <BatchPanel
      batch={batch}
      busy={batchBusy}
      error={batchError}
      fields={selected.kind === 'pdf' ? fillable.map((f) => f.name) : selected.fields.map((f) => f.name)}
      kind={selected.kind}
      pattern={pattern}
      onPattern={setPattern}
      pdfOutput={pdfOutput}
      onPdfOutput={setPdfOutput}
      onPick={() => batchRef.current?.click()}
      onClear={() => setBatch(null)}
    />
  )

  return (
    <Shell toolId="pdf-templates" state={state}>
      <div className="space-y-6">
        <Section
          title={tr('create.templatesPage.chooseATemplate')}
          actions={
            <div className="flex gap-2">
              <Button size="sm" variant="ghost" leftIcon={<RefreshCw />} onClick={() => void load()} aria-label={tr('create.templatesPage.reloadTemplates')}>
                {tr('common.reload')}
              </Button>
              <Button size="sm" variant="secondary" leftIcon={<Plus />} onClick={() => setAdding((a) => !a)}>
                {tr('create.templatesPage.saveATemplate')}
              </Button>
            </div>
          }
        >
          {adding && (
            <form onSubmit={saveTemplate} className="mb-6 grid gap-4 rounded-xl bg-surface-2/60 p-4 ring-1 ring-inset ring-border sm:grid-cols-2">
              <div className="sm:col-span-2">
                <Button variant="secondary" leftIcon={<Upload />} onClick={() => fileRef.current?.click()}>
                  {newFile?.name ?? storedFile?.name ?? tr('create.templatesPage.chooseAPdfOrWord')}
                </Button>
                <input
                  ref={fileRef}
                  type="file"
                  accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                  className="sr-only"
                  onChange={(e) => setNewFile(e.target.files?.[0] ?? null)}
                />
                <p className="mt-1.5 text-xs text-muted">
                  {tr('create.templatesPage.pdfFormsAreFilledField')}
                </p>
              </div>
              <Field label={tr('common.name')} htmlFor={`${id}-name`}>
                <input id={`${id}-name`} className="field" maxLength={120} value={newName} placeholder={(newFile?.name ?? storedFile?.name)?.replace(/\.[^.]+$/, '') ?? tr('create.templatesPage.myTemplate')} onChange={(e) => setNewName(e.target.value)} />
              </Field>
              <Field label={tr('common.description')} htmlFor={`${id}-desc`}>
                <input id={`${id}-desc`} className="field" maxLength={500} value={newDesc} onChange={(e) => setNewDesc(e.target.value)} />
              </Field>
              <div className="flex justify-end gap-2 sm:col-span-2">
                <Button variant="ghost" onClick={() => setAdding(false)}>
                  {tr('common.cancel')}
                </Button>
                <Button type="submit" variant="primary" disabled={!newFile && !storedFile} loading={saving}>
                  {tr('create.templatesPage.saveTemplate')}
                </Button>
              </div>
            </form>
          )}
          {loadError && <p className="text-sm text-red-600 dark:text-red-400">{loadError}</p>}
          {!templates && !loadError ? (
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {[0, 1, 2].map((i) => (
                <Skeleton key={i} className="h-28 rounded-xl" />
              ))}
            </div>
          ) : (
            <div className="space-y-5">
              {groups.map((g) => (
                <div key={g.key}>
                  {g.title && (
                    <h3 className="mb-2 flex items-center gap-1.5 text-sm font-semibold">
                      {g.key === 'org' && <Building2 size={15} className="text-muted" aria-hidden="true" />}
                      {g.title}
                      <span className="text-xs font-normal text-muted">{g.key === 'org' ? tr('create.templatesPage.sharedWithYouReadOnly') : ''}</span>
                    </h3>
                  )}
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3" role="listbox" aria-label={g.title ?? tr('create.templatesPage.starterTemplates')}>
              {g.items.map((t) => (
                <div
                  key={t.id}
                  role="option"
                  aria-selected={t.id === selectedId}
                  tabIndex={0}
                  onClick={() => choose(t)}
                  onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && (e.preventDefault(), choose(t))}
                  className={clsx(
                    'group relative cursor-pointer rounded-xl border bg-surface p-4 text-left transition hover:-translate-y-px hover:shadow-soft focus-visible:outline-2 focus-visible:outline-brand-500',
                    t.id === selectedId ? clsx('ring-2', acc.ring, acc.border) : 'border-border',
                  )}
                >
                  <div className="flex items-start gap-3">
                    <span className={clsx('grid size-9 shrink-0 place-items-center rounded-lg', acc.tint)}>
                      {t.kind === 'docx' ? <FileText size={18} /> : <LayoutTemplate size={18} />}
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="truncate font-medium">{t.name}</div>
                      <p className="mt-0.5 line-clamp-2 text-xs text-muted">{t.description || (t.kind === 'docx' ? tr('create.templatesPage.wordTemplate') : tr('create.templatesPage.pdfTemplate'))}</p>
                    </div>
                  </div>
                  <div className="mt-3 flex flex-wrap items-center gap-1.5">
                    <Badge tone={t.builtin ? 'brand' : t.read_only ? 'info' : 'neutral'}>{t.builtin ? tr('create.templatesPage.starter') : t.read_only ? (t.org_name ?? tr('common.organization')) : tr('create.templatesPage.mine')}</Badge>
                    {t.shared && !t.read_only && (
                      <Badge tone="info" title={tr('create.templatesPage.sharedWithYourOrganization')}>
                        {tr('common.shared')}
                      </Badge>
                    )}
                    <Badge tone="neutral">{t.kind.toUpperCase()}</Badge>
                    <Badge tone="neutral" className="tabular">
                      {t.fields.length} {t.kind === 'docx' ? 'placeholders' : 'fields'}
                    </Badge>
                    {!t.builtin && <span className="text-xs text-muted tabular">{formatBytes(t.size)}</span>}
                  </div>
                  {!t.builtin && !t.read_only && (
                    <button
                      type="button"
                      className="absolute top-2 right-2 rounded-md p-1.5 text-muted opacity-0 transition group-hover:opacity-100 hover:bg-surface-2 hover:text-red-600 focus-visible:opacity-100"
                      aria-label={tr('create.templatesPage.deleteName', { name: t.name })}
                      onClick={(e) => {
                        e.stopPropagation()
                        void remove(t)
                      }}
                    >
                      <Trash2 size={15} />
                    </button>
                  )}
                </div>
              ))}
            </div>
                </div>
              ))}
            </div>
          )}
          <input
            ref={batchRef}
            type="file"
            accept=".csv,.xlsx,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            className="sr-only"
            tabIndex={-1}
            onChange={(e) => {
              const f = e.target.files?.[0]
              e.target.value = ''
              void loadBatch(f)
            }}
          />
        </Section>

        {selected && (
          <form onSubmit={submit}>
            <Section title={selected.kind === 'pdf' ? tr('create.templatesPage.fillInName', { name: selected.name }) : tr('create.templatesPage.generateFromName', { name: selected.name })}>
              {selected.kind === 'pdf' ? (
                <div className="space-y-5">
                  {fillable.length === 0 && <p className="text-sm text-muted">{tr('create.templatesPage.thisTemplateHasNoForm')}</p>}
                  <div className="grid gap-4 sm:grid-cols-2">
                    {fillable.map((f) => {
                      const fid = `${id}-f-${f.name}`
                      const label = f.tooltip && f.tooltip !== f.name ? f.tooltip : humanize(f.name)
                      if (f.type === 'checkbox')
                        return (
                          <div key={f.name} className="flex items-center sm:col-span-2">
                            <Switch checked={values[f.name] === true} onChange={(v) => setValues((o) => ({ ...o, [f.name]: v }))} label={label} />
                          </div>
                        )
                      if ((f.type === 'combobox' || f.type === 'listbox') && f.options?.length)
                        return (
                          <Field key={f.name} label={label} htmlFor={fid}>
                            <select id={fid} className="field" value={String(values[f.name] ?? '')} onChange={(e) => setValues((o) => ({ ...o, [f.name]: e.target.value }))}>
                              {f.options.map((o) => (
                                <option key={o} value={o}>
                                  {o}
                                </option>
                              ))}
                            </select>
                          </Field>
                        )
                      return (
                        <Field key={f.name} label={label} htmlFor={fid} className={clsx(f.multiline && 'sm:col-span-2')}>
                          {f.multiline ? (
                            <textarea id={fid} rows={4} className="field" value={String(values[f.name] ?? '')} onChange={(e) => setValues((o) => ({ ...o, [f.name]: e.target.value }))} />
                          ) : (
                            <input id={fid} className="field" value={String(values[f.name] ?? '')} onChange={(e) => setValues((o) => ({ ...o, [f.name]: e.target.value }))} />
                          )}
                        </Field>
                      )
                    })}
                  </div>
                  <div className="grid gap-4 rounded-xl bg-surface-2/60 p-4 ring-1 ring-inset ring-border sm:grid-cols-2">
                    <Switch checked={flatten || (!!batch && pdfOutput === 'merged')} disabled={!!batch && pdfOutput === 'merged'} onChange={setFlatten} label={tr('create.templatesPage.flatten')} description={batch && pdfOutput === 'merged' ? tr('create.templatesPage.aMergedPdfIsAlways') : tr('create.templatesPage.bakeTheValuesIntoThe')} />
                    {!batch && (
                      <Field label={tr('common.documentTitle')} htmlFor={`${id}-title`}>
                        <input id={`${id}-title`} className="field" maxLength={200} placeholder={selected.name} value={title} onChange={(e) => setTitle(e.target.value)} />
                      </Field>
                    )}
                  </div>
                  {batchPanel}
                </div>
              ) : (
                <div className="space-y-5">
                  {selected.fields.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1.5 text-xs">
                      <span className="text-muted">{tr('create.templatesPage.placeholders')}</span>
                      {selected.fields.map((f) => (
                        <code key={f.name} className="rounded bg-surface-2 px-1.5 py-0.5">
                          {f.name}
                        </code>
                      ))}
                    </div>
                  )}
                  <Field
                    label={tr('create.templatesPage.dataJson')}
                    htmlFor={`${id}-data`}
                    help={dataErr ? <span className="text-red-600 dark:text-red-400">{dataErr}</span> : tr('create.templatesPage.listsDriveForLoopsAnd')}
                  >
                    <textarea id={`${id}-data`} rows={10} className="field font-mono text-xs" value={dataJson} onChange={(e) => setDataJson(e.target.value)} />
                  </Field>
                  <Field
                    label={tr('create.templatesPage.batchOptionalJsonArray')}
                    htmlFor={`${id}-batch`}
                    help={batchErr ? <span className="text-red-600 dark:text-red-400">{batchErr}</span> : tr('create.templatesPage.oneDocumentPerObjectEach')}
                  >
                    <textarea id={`${id}-batch`} rows={4} className="field font-mono text-xs" placeholder={tr('create.templatesPage.nameAliceNameBob')} value={batchJson} onChange={(e) => setBatchJson(e.target.value)} />
                  </Field>
                  {batchPanel}
                  <Field label={tr('common.output')} htmlFor={`${id}-out`} help={tr('create.templatesPage.pdfOutputNeedsLibreofficeOn')}>
                    <select id={`${id}-out`} className="field max-w-60" value={output} onChange={(e) => setOutput(e.target.value as 'pdf' | 'docx' | 'both')}>
                      <option value="pdf">PDF</option>
                      <option value="docx">{tr('create.templatesPage.wordDocx')}</option>
                      <option value="both">{tr('create.templatesPage.pdfAndDocx')}</option>
                    </select>
                  </Field>
                </div>
              )}
              <div className="mt-6 flex justify-end">
                <Button
                  type="submit"
                  variant="accent"
                  size="lg"
                  disabled={!!dataErr || !!batchErr}
                  className={clsx('min-w-48', acc.gradient)}
                  leftIcon={selected.kind === 'docx' ? <Braces /> : undefined}
                  rightIcon={<ArrowRight />}
                >
                  {selected.kind === 'pdf' ? (batch ? tr('create.templatesPage.createTotalPdfValue', { total: batch.total, value: batch.total === 1 ? '' : 's' }) : tr('common.createPdf')) : batch ? tr('create.templatesPage.generateTotal', { total: batch.total }) : tr('common.generate')}
                </Button>
              </div>
            </Section>
          </form>
        )}
      </div>
    </Shell>
  )
}

/** "Upload CSV/Excel": preview of the first rows, column-to-field matching and the file name pattern. */
function BatchPanel({
  batch,
  busy,
  error,
  fields,
  kind,
  pattern,
  onPattern,
  pdfOutput,
  onPdfOutput,
  onPick,
  onClear,
}: {
  batch: BatchData | null
  busy: boolean
  error: string | null
  fields: string[]
  kind: 'pdf' | 'docx'
  pattern: string
  onPattern: (v: string) => void
  pdfOutput: 'zip' | 'merged'
  onPdfOutput: (v: 'zip' | 'merged') => void
  onPick: () => void
  onClear: () => void
}) {
  const tr = useT()
  const id = useId()
  const fieldSet = new Set(fields.map((f) => f.toLowerCase()))
  const unmatched = batch ? batch.columns.filter((c) => !fieldSet.has(c.toLowerCase())) : []
  const example = batch?.columns.slice(0, 2).map((c) => `{${c}}`).join('_')
  return (
    <div className="rounded-xl border border-dashed border-border-strong p-4">
      <div className="flex flex-wrap items-center gap-3">
        <FileSpreadsheet size={18} className="text-muted" aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <p className="text-sm font-medium">{tr('create.templatesPage.batchFromASpreadsheet')}</p>
          <p className="text-xs text-muted">{kind === 'pdf' ? tr('create.templatesPage.oneFilledPdfPerRow') : tr('create.templatesPage.oneDocumentPerRowColumns')}</p>
        </div>
        {batch ? (
          <Button size="sm" variant="ghost" leftIcon={<X />} onClick={onClear}>
            {tr('create.templatesPage.removeName', { name: batch.file.name })}
          </Button>
        ) : (
          <Button size="sm" variant="secondary" leftIcon={<Upload />} loading={busy} onClick={onPick}>
            {tr('create.templatesPage.uploadCsvExcel')}
          </Button>
        )}
      </div>
      {error && (
        <p role="alert" className="mt-2 text-xs text-red-600 dark:text-red-400">
          {error}
        </p>
      )}
      {batch && (
        <div className="mt-4 space-y-4">
          <div className="overflow-x-auto rounded-lg ring-1 ring-inset ring-border">
            <table className="w-full min-w-max text-left text-xs">
              <caption className="sr-only">{tr('create.templatesPage.firstRowsOfName', { name: batch.file.name })}</caption>
              <thead className="bg-surface-2">
                <tr>
                  {batch.columns.map((c) => (
                    <th key={c} scope="col" className={clsx('px-2.5 py-1.5 font-medium', !fieldSet.has(c.toLowerCase()) && 'text-muted line-through decoration-dotted')} title={fieldSet.has(c.toLowerCase()) ? tr('create.templatesPage.matchesAField') : tr('create.templatesPage.noFieldWithThisName')}>
                      {c}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {batch.rows.map((r, i) => (
                  <tr key={i} className="border-t border-border">
                    {batch.columns.map((c) => (
                      <td key={c} className="max-w-48 truncate px-2.5 py-1.5">
                        {r[c]}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="text-xs text-muted">
            {tr('create.templatesPage.totalRowValueShowingLength', { total: batch.total, value: batch.total === 1 ? '' : 's', length: batch.rows.length, max_rows: batch.max_rows.toLocaleString() })}
            {unmatched.length > 0 && tr('create.templatesPage.ignoredColumnsUnmatched', { unmatched: unmatched.join(', ') })}
          </p>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label={tr('create.templatesPage.fileNamePattern')} htmlFor={`${id}-pattern`} help={<>{tr('create.templatesPage.columnNamesInBracesE')} <code>{example ? `${example}.pdf` : '{last}_{first}.pdf'}</code>{tr('create.templatesPage.unsafeCharactersAreReplaced')}</>}>
              <input id={`${id}-pattern`} className="field font-mono text-xs" maxLength={200} placeholder={example ? `${example}.${kind === 'pdf' ? 'pdf' : 'docx'}` : '{last}_{first}.pdf'} value={pattern} onChange={(e) => onPattern(e.target.value)} />
            </Field>
            {kind === 'pdf' && (
              <Field label={tr('common.output')} htmlFor={`${id}-pdfout`}>
                <select id={`${id}-pdfout`} className="field" value={pdfOutput} onChange={(e) => onPdfOutput(e.target.value as 'zip' | 'merged')}>
                  <option value="zip">{tr('create.templatesPage.onePdfPerRowZip')}</option>
                  <option value="merged">{tr('create.templatesPage.oneMergedPdfBookmarkPer')}</option>
                </select>
              </Field>
            )}
          </div>
          <div className="flex flex-wrap gap-1.5" role="group" aria-label={tr('create.templatesPage.insertAColumn')}>
            {batch.columns.map((c) => (
              <button key={c} type="button" onClick={() => onPattern(`${pattern}{${c}}`)} className="rounded-full border border-border bg-surface-2 px-2 py-0.5 font-mono text-[11px] hover:border-brand-400 focus-visible:outline-2 focus-visible:outline-brand-500">
                {`{${c}}`}
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
