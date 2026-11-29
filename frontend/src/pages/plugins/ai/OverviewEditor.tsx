/** The editable overview page of a space: generate with AI, reorder (drag or keys), edit, add blocks and a logo. */
import { useEffect, useRef, useState, type DragEvent } from 'react'
import { ArrowDown, ArrowUp, GripVertical, ImageUp, Plus, RefreshCw, Sparkles, StickyNote, Trash, Type } from 'lucide-react'
import clsx from 'clsx'
import { Button, EmptyState, toast } from '../../../components/ui'
import { apiFetch, uploadFiles } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { errorText, spacesApi, type OverviewItem, type SpaceDetail } from './aiClient'
import { inputCls } from './ui'

const KIND_LABEL: Record<OverviewItem['kind'], string> = {
  summary: 'Summary',
  theme: 'Theme',
  source: 'Source summary',
  questions: 'Suggested questions',
  text: 'Text',
  note: 'Note',
  logo: 'Logo',
}

const newId = () => Math.random().toString(36).slice(2, 12)

function normalize(items: Partial<OverviewItem>[] | undefined): OverviewItem[] {
  return (items ?? []).map((i) => ({ id: i.id ?? newId(), kind: i.kind ?? 'text', title: i.title ?? '', body: i.body ?? '', questions: i.questions ?? [], source_ids: i.source_ids ?? [] }))
}

export default function OverviewEditor({ space, canEdit, onAsk, onChanged }: { space: SpaceDetail; canEdit: boolean; onAsk: (q: string) => void; onChanged: () => void }) {
  const [items, setItems] = useState<OverviewItem[]>(() => normalize(space.overview.items))
  const [dirty, setDirty] = useState(false)
  const [busy, setBusy] = useState<'gen' | 'save' | null>(null)
  const [logoUrl, setLogoUrl] = useState<string | null>(null)
  const dragFrom = useRef<number | null>(null)
  const logoInput = useRef<HTMLInputElement>(null)
  const sourceName = (id: string) => space.source_list.find((s) => s.id === id)?.title ?? 'Removed source'

  useEffect(() => {
    setItems(normalize(space.overview.items))
    setDirty(false)
  }, [space.overview])

  // the logo endpoint needs auth headers, so fetch it as a blob
  useEffect(() => {
    if (!space.overview.logo) {
      setLogoUrl(null)
      return
    }
    let url: string | null = null
    let live = true
    apiFetch(spacesApi.logoUrl(space.id))
      .then((r) => (r.ok ? r.blob() : null))
      .then((b) => {
        if (b && live) {
          url = URL.createObjectURL(b)
          setLogoUrl(url)
        }
      })
      .catch(() => undefined)
    return () => {
      live = false
      if (url) URL.revokeObjectURL(url)
    }
  }, [space.id, space.overview.logo, space.overview.edited_at])

  const update = (next: OverviewItem[]) => {
    setItems(next)
    setDirty(true)
  }
  const move = (from: number, to: number) => {
    if (to < 0 || to >= items.length || from === to) return
    const next = [...items]
    const [it] = next.splice(from, 1)
    next.splice(to, 0, it)
    update(next)
  }
  const patch = (i: number, p: Partial<OverviewItem>) => update(items.map((x, j) => (j === i ? { ...x, ...p } : x)))

  const generate = async () => {
    if (items.length && !window.confirm('Replace the overview with a newly generated one?')) return
    setBusy('gen')
    try {
      await spacesApi.generateOverview(space.id)
      onChanged()
    } catch (e) {
      if (!handleGatingError(e)) toast.error('Could not generate the overview', errorText(e))
    } finally {
      setBusy(null)
    }
  }

  const save = async (logoFileId?: string | null, removeLogo?: boolean) => {
    setBusy('save')
    try {
      await spacesApi.saveOverview(space.id, items, logoFileId, removeLogo)
      setDirty(false)
      onChanged()
      toast.success('Overview saved')
    } catch (e) {
      toast.error('Could not save', errorText(e))
    } finally {
      setBusy(null)
    }
  }

  const uploadLogo = async (f: File | undefined) => {
    if (!f) return
    try {
      const [out] = await uploadFiles([f])
      await save(out.file_id)
    } catch (e) {
      toast.error('Logo upload failed', errorText(e))
    }
  }

  const onDragStart = (i: number) => (e: DragEvent) => {
    dragFrom.current = i
    e.dataTransfer.effectAllowed = 'move'
  }
  const onDrop = (i: number) => (e: DragEvent) => {
    e.preventDefault()
    if (dragFrom.current !== null) move(dragFrom.current, i)
    dragFrom.current = null
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        {logoUrl && <img src={logoUrl} alt="Space logo" className="h-10 max-w-[10rem] object-contain" />}
        <h2 className="text-base font-semibold">Overview</h2>
        {space.overview.generated_at && <span className="text-xs text-muted">generated {new Date(space.overview.generated_at).toLocaleString()}</span>}
        {canEdit && (
          <div className="ms-auto flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" leftIcon={items.length ? <RefreshCw /> : <Sparkles />} onClick={() => void generate()} loading={busy === 'gen'} disabled={!space.source_list.length}>
              {items.length ? 'Regenerate' : 'Generate'}
            </Button>
            <Button size="sm" variant="ghost" leftIcon={<Type />} onClick={() => update([...items, { id: newId(), kind: 'text', title: 'New section', body: '', questions: [], source_ids: [] }])}>
              Text
            </Button>
            <Button size="sm" variant="ghost" leftIcon={<StickyNote />} onClick={() => update([...items, { id: newId(), kind: 'note', title: 'Note', body: '', questions: [], source_ids: [] }])}>
              Note
            </Button>
            <Button size="sm" variant="ghost" leftIcon={<ImageUp />} onClick={() => logoInput.current?.click()}>
              Logo
            </Button>
            {space.overview.logo && (
              <Button size="sm" variant="ghost" onClick={() => void save(null, true)}>
                Remove logo
              </Button>
            )}
            <input ref={logoInput} type="file" accept="image/png,image/jpeg,image/webp" className="sr-only" aria-label="Choose a logo" onChange={(e) => { void uploadLogo(e.target.files?.[0]); e.target.value = '' }} />
            <Button size="sm" onClick={() => void save()} loading={busy === 'save'} disabled={!dirty}>
              Save
            </Button>
          </div>
        )}
      </div>
      {items.length === 0 ? (
        <EmptyState compact icon={<Sparkles />} title="No overview yet" description={canEdit ? 'Generate a summary of all sources, key themes and suggested questions.' : 'The owner has not created an overview yet.'} />
      ) : (
        <ol className="space-y-3">
          {items.map((it, i) => (
            <li
              key={it.id}
              draggable={canEdit}
              onDragStart={onDragStart(i)}
              onDragOver={(e) => canEdit && e.preventDefault()}
              onDrop={onDrop(i)}
              className={clsx('rounded-xl border bg-surface p-3', it.kind === 'note' ? 'border-amber-200 bg-amber-50/60 dark:border-amber-500/30 dark:bg-amber-500/5' : 'border-border')}
            >
              <div className="flex items-start gap-2">
                {canEdit && <GripVertical size={16} className="mt-1 shrink-0 cursor-grab text-muted" aria-hidden="true" />}
                <div className="min-w-0 flex-1 space-y-1">
                  <p className="text-[11px] font-semibold uppercase tracking-wide text-muted">{KIND_LABEL[it.kind]}</p>
                  {canEdit ? (
                    <input value={it.title} onChange={(e) => patch(i, { title: e.target.value })} aria-label="Title" className="w-full bg-transparent text-sm font-semibold outline-none focus:underline" />
                  ) : (
                    <p className="text-sm font-semibold">{it.title}</p>
                  )}
                  {it.kind === 'questions' ? (
                    <div className="flex flex-wrap gap-2">
                      {it.questions.map((q, qi) => (
                        <span key={qi} className="inline-flex items-center gap-1">
                          <button type="button" onClick={() => onAsk(q)} className="rounded-full border border-brand-200 bg-brand-50/60 px-3 py-1 text-xs text-brand-800 hover:bg-brand-100 dark:border-brand-500/30 dark:bg-brand-500/10 dark:text-brand-200">
                            {q}
                          </button>
                          {canEdit && (
                            <button type="button" aria-label={`Remove question ${q}`} onClick={() => patch(i, { questions: it.questions.filter((_, j) => j !== qi) })} className="text-muted hover:text-fg">
                              ×
                            </button>
                          )}
                        </span>
                      ))}
                      {canEdit && (
                        <button
                          type="button"
                          className="rounded-full border border-dashed border-border-strong px-3 py-1 text-xs text-muted"
                          onClick={() => {
                            const q = window.prompt('Add a suggested question')
                            if (q?.trim()) patch(i, { questions: [...it.questions, q.trim()] })
                          }}
                        >
                          <Plus size={11} className="me-1 inline" aria-hidden="true" />
                          Question
                        </button>
                      )}
                    </div>
                  ) : canEdit ? (
                    <textarea value={it.body} onChange={(e) => patch(i, { body: e.target.value })} rows={Math.min(10, Math.max(2, Math.ceil(it.body.length / 90)))} aria-label={`${KIND_LABEL[it.kind]} text`} className={`${inputCls} text-sm`} />
                  ) : (
                    <p className="whitespace-pre-wrap text-sm text-muted">{it.body}</p>
                  )}
                  {it.source_ids.length > 0 && <p className="text-xs text-muted">From: {it.source_ids.map(sourceName).join(', ')}</p>}
                </div>
                {canEdit && (
                  <div className="flex shrink-0 flex-col gap-0.5">
                    <button type="button" onClick={() => move(i, i - 1)} disabled={i === 0} aria-label="Move up" className="rounded p-1 text-muted hover:bg-surface-2 disabled:opacity-30">
                      <ArrowUp size={14} />
                    </button>
                    <button type="button" onClick={() => move(i, i + 1)} disabled={i === items.length - 1} aria-label="Move down" className="rounded p-1 text-muted hover:bg-surface-2 disabled:opacity-30">
                      <ArrowDown size={14} />
                    </button>
                    <button type="button" onClick={() => update(items.filter((_, j) => j !== i))} aria-label="Delete block" className="rounded p-1 text-muted hover:bg-surface-2 hover:text-red-600">
                      <Trash size={14} />
                    </button>
                  </div>
                )}
              </div>
            </li>
          ))}
        </ol>
      )}
    </div>
  )
}
