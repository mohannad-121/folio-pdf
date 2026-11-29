import { useCallback, useEffect, useId, useMemo, useRef, useState, type FormEvent } from 'react'
import { ArrowRight, Braces, FileText, LayoutTemplate, Plus, RefreshCw, Trash2, Upload } from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, Skeleton, Switch, toast } from '../../../components/ui'
import { formatBytes, getFile, getJson, sendJson, uploadFiles, type FileOut } from '../../../lib/api'
import { useSearchParams } from 'react-router-dom'
import { categoryAccent } from '../../../lib/theme'
import { TOOLS_BY_ID } from '../../../lib/tools'
import { handleGatingError } from '../../../lib/upgrade'
import Shell, { Field, Section } from './Shell'
import { useCreateRun } from './run'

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
      toast.success('Template saved', t.name)
      setAdding(false)
      setNewFile(null)
      setStoredFile(null)
      setNewName('')
      setNewDesc('')
      await load()
      choose(t)
    } catch (err) {
      if (!handleGatingError(err)) toast.error('Could not save the template', err instanceof Error ? err.message : String(err))
    } finally {
      setSaving(false)
    }
  }

  const remove = async (t: Template) => {
    if (!window.confirm(`Delete the template "${t.name}"?`)) return
    try {
      await sendJson('DELETE', `/api/create/templates/${encodeURIComponent(t.id)}`)
      if (selectedId === t.id) setSelectedId(null)
      await load()
    } catch (err) {
      toast.error('Could not delete the template', err instanceof Error ? err.message : String(err))
    }
  }

  const jsonError = (src: string, allowEmpty: boolean): string | null => {
    if (allowEmpty && !src.trim()) return null
    try {
      JSON.parse(src)
      return null
    } catch (e) {
      return e instanceof Error ? e.message : 'Invalid JSON'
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
      void state.run(tool.endpoint, { template_id: selected.id, fill, flatten, ...(title.trim() ? { title: title.trim() } : {}) })
    } else {
      if (dataErr || batchErr) return
      const body: Record<string, unknown> = { template_id: selected.id, output, data: dataJson.trim() ? JSON.parse(dataJson) : {} }
      if (batchJson.trim()) body.batch = JSON.parse(batchJson)
      void state.run('/api/create/generate', body)
    }
  }

  const fillable = selected?.fields.filter((f) => FILLABLE.has(f.type)) ?? []

  return (
    <Shell toolId="pdf-templates" state={state}>
      <div className="space-y-6">
        <Section
          title="Choose a template"
          actions={
            <div className="flex gap-2">
              <Button size="sm" variant="ghost" leftIcon={<RefreshCw />} onClick={() => void load()} aria-label="Reload templates">
                Reload
              </Button>
              <Button size="sm" variant="secondary" leftIcon={<Plus />} onClick={() => setAdding((a) => !a)}>
                Save a template
              </Button>
            </div>
          }
        >
          {adding && (
            <form onSubmit={saveTemplate} className="mb-6 grid gap-4 rounded-xl bg-surface-2/60 p-4 ring-1 ring-inset ring-border sm:grid-cols-2">
              <div className="sm:col-span-2">
                <Button variant="secondary" leftIcon={<Upload />} onClick={() => fileRef.current?.click()}>
                  {newFile?.name ?? storedFile?.name ?? 'Choose a PDF or Word (.docx) file'}
                </Button>
                <input
                  ref={fileRef}
                  type="file"
                  accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                  className="sr-only"
                  onChange={(e) => setNewFile(e.target.files?.[0] ?? null)}
                />
                <p className="mt-1.5 text-xs text-muted">
                  PDF forms are filled field by field. Word templates use {'{{ placeholders }}'}, {'{% if %}'} and {'{% for %}'} (docxtpl).
                </p>
              </div>
              <Field label="Name" htmlFor={`${id}-name`}>
                <input id={`${id}-name`} className="field" maxLength={120} value={newName} placeholder={(newFile?.name ?? storedFile?.name)?.replace(/\.[^.]+$/, '') ?? 'My template'} onChange={(e) => setNewName(e.target.value)} />
              </Field>
              <Field label="Description" htmlFor={`${id}-desc`}>
                <input id={`${id}-desc`} className="field" maxLength={500} value={newDesc} onChange={(e) => setNewDesc(e.target.value)} />
              </Field>
              <div className="flex justify-end gap-2 sm:col-span-2">
                <Button variant="ghost" onClick={() => setAdding(false)}>
                  Cancel
                </Button>
                <Button type="submit" variant="primary" disabled={!newFile && !storedFile} loading={saving}>
                  Save template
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
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3" role="listbox" aria-label="Templates">
              {templates?.map((t) => (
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
                      <p className="mt-0.5 line-clamp-2 text-xs text-muted">{t.description || (t.kind === 'docx' ? 'Word template' : 'PDF template')}</p>
                    </div>
                  </div>
                  <div className="mt-3 flex flex-wrap items-center gap-1.5">
                    <Badge tone={t.builtin ? 'brand' : 'neutral'}>{t.builtin ? 'Starter' : 'Mine'}</Badge>
                    <Badge tone="neutral">{t.kind.toUpperCase()}</Badge>
                    <Badge tone="neutral" className="tabular">
                      {t.fields.length} {t.kind === 'docx' ? 'placeholders' : 'fields'}
                    </Badge>
                    {!t.builtin && <span className="text-xs text-muted tabular">{formatBytes(t.size)}</span>}
                  </div>
                  {!t.builtin && (
                    <button
                      type="button"
                      className="absolute top-2 right-2 rounded-md p-1.5 text-muted opacity-0 transition group-hover:opacity-100 hover:bg-surface-2 hover:text-red-600 focus-visible:opacity-100"
                      aria-label={`Delete ${t.name}`}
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
          )}
        </Section>

        {selected && (
          <form onSubmit={submit}>
            <Section title={selected.kind === 'pdf' ? `Fill in "${selected.name}"` : `Generate from "${selected.name}"`}>
              {selected.kind === 'pdf' ? (
                <div className="space-y-5">
                  {fillable.length === 0 && <p className="text-sm text-muted">This template has no form fields; you will get a copy of it.</p>}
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
                    <Switch checked={flatten} onChange={setFlatten} label="Flatten" description="Bake the values into the page so they can no longer be edited." />
                    <Field label="Document title" htmlFor={`${id}-title`}>
                      <input id={`${id}-title`} className="field" maxLength={200} placeholder={selected.name} value={title} onChange={(e) => setTitle(e.target.value)} />
                    </Field>
                  </div>
                </div>
              ) : (
                <div className="space-y-5">
                  {selected.fields.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1.5 text-xs">
                      <span className="text-muted">Placeholders:</span>
                      {selected.fields.map((f) => (
                        <code key={f.name} className="rounded bg-surface-2 px-1.5 py-0.5">
                          {f.name}
                        </code>
                      ))}
                    </div>
                  )}
                  <Field
                    label="Data (JSON)"
                    htmlFor={`${id}-data`}
                    help={dataErr ? <span className="text-red-600 dark:text-red-400">{dataErr}</span> : 'Lists drive {% for %} loops and table rows. Images: {"__image__": "<file id>", "width_mm": 40}.'}
                  >
                    <textarea id={`${id}-data`} rows={10} className="field font-mono text-xs" value={dataJson} onChange={(e) => setDataJson(e.target.value)} />
                  </Field>
                  <Field
                    label="Batch (optional JSON array)"
                    htmlFor={`${id}-batch`}
                    help={batchErr ? <span className="text-red-600 dark:text-red-400">{batchErr}</span> : 'One document per object, each merged over the data above; several documents are also zipped.'}
                  >
                    <textarea id={`${id}-batch`} rows={4} className="field font-mono text-xs" placeholder='[{"name": "Alice"}, {"name": "Bob"}]' value={batchJson} onChange={(e) => setBatchJson(e.target.value)} />
                  </Field>
                  <Field label="Output" htmlFor={`${id}-out`} help="PDF output needs LibreOffice on the server; without it you get Word files.">
                    <select id={`${id}-out`} className="field max-w-60" value={output} onChange={(e) => setOutput(e.target.value as 'pdf' | 'docx' | 'both')}>
                      <option value="pdf">PDF</option>
                      <option value="docx">Word (DOCX)</option>
                      <option value="both">PDF and DOCX</option>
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
                  {selected.kind === 'pdf' ? 'Create PDF' : 'Generate'}
                </Button>
              </div>
            </Section>
          </form>
        )}
      </div>
    </Shell>
  )
}
