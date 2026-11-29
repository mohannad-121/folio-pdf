/** Sources panel of a space: list, add (upload, library, URL, text, note), rename, remove, open. */
import { useRef, useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { ExternalLink, FileText, Globe, Library, Pencil, Plus, StickyNote, Trash, Type, Upload } from 'lucide-react'
import { Button, Dialog, Segmented, toast } from '../../../components/ui'
import { uploadFiles } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { LibraryDialog } from './DocPicker'
import { errorText, spacesApi, type SpaceSource } from './aiClient'
import { ErrorNote, inputCls, labelCls } from './ui'

const ICONS = { upload: FileText, 'library-doc': Library, url: Globe, text: Type, note: StickyNote } as const

export default function SpaceSources({
  spaceId,
  sources,
  canEdit,
  selected,
  onSelect,
  onChanged,
}: {
  spaceId: string
  sources: SpaceSource[]
  canEdit: boolean
  selected: Set<string>
  onSelect: (s: Set<string>) => void
  onChanged: () => void
}) {
  const navigate = useNavigate()
  const [adding, setAdding] = useState(false)
  const [renaming, setRenaming] = useState<SpaceSource | null>(null)

  const open = async (s: SpaceSource) => {
    if (!s.has_pdf) {
      try {
        const t = await spacesApi.sourceText(spaceId, s.id)
        toast.info(s.title, t.text.slice(0, 400))
      } catch (e) {
        toast.error('Could not open', errorText(e))
      }
      return
    }
    try {
      const f = await spacesApi.openSource(spaceId, s.id)
      navigate(`/view/${f.file_id}`)
    } catch (e) {
      toast.error('Could not open', errorText(e))
    }
  }

  const remove = async (s: SpaceSource) => {
    if (!window.confirm(`Remove “${s.title}” from this space?`)) return
    try {
      await spacesApi.removeSource(spaceId, s.id)
      onChanged()
    } catch (e) {
      toast.error('Could not remove', errorText(e))
    }
  }

  const toggle = (id: string) => {
    // an empty selection means "every source"
    const n = selected.size === 0 ? new Set(sources.map((s) => s.id)) : new Set(selected)
    if (n.has(id)) n.delete(id)
    else n.add(id)
    onSelect(n.size === sources.length || n.size === 0 ? new Set() : n)
  }

  return (
    <div>
      <div className="mb-2 flex items-center gap-2">
        <h2 className="text-sm font-semibold">Sources</h2>
        <span className="text-xs text-muted">{sources.length}/100</span>
        {canEdit && (
          <Button size="xs" className="ms-auto" leftIcon={<Plus />} onClick={() => setAdding(true)} disabled={sources.length >= 100}>
            Add
          </Button>
        )}
      </div>
      {sources.length === 0 ? (
        <p className="rounded-xl border border-dashed border-border-strong p-4 text-center text-sm text-muted">{canEdit ? 'Add PDFs, web pages, text or notes to get started.' : 'No sources yet.'}</p>
      ) : (
        <>
          <ul className="space-y-1">
            {sources.map((s) => {
              const Icon = ICONS[s.kind] ?? FileText
              return (
                <li key={s.id} className="group flex items-center gap-2 rounded-lg px-1.5 py-1.5 hover:bg-surface-2">
                  <input type="checkbox" checked={selected.size === 0 || selected.has(s.id)} onChange={() => toggle(s.id)} aria-label={`Use ${s.title} in answers`} title="Use in answers" />
                  <Icon size={15} className="shrink-0 text-muted" aria-hidden="true" />
                  <button type="button" onClick={() => void open(s)} className="min-w-0 flex-1 truncate text-start text-sm hover:underline" title={s.title}>
                    {s.title}
                  </button>
                  <span className="text-[11px] text-muted">{s.pages}p</span>
                  {s.kind === 'url' && s.ref && (
                    <a href={s.ref} target="_blank" rel="noreferrer noopener" aria-label="Open the original page" className="hidden rounded p-0.5 text-muted hover:text-fg group-hover:inline-flex">
                      <ExternalLink size={13} />
                    </a>
                  )}
                  {canEdit && (
                    <>
                      <button type="button" onClick={() => setRenaming(s)} aria-label={`Rename ${s.title}`} className="rounded p-0.5 text-muted opacity-0 hover:text-fg focus-visible:opacity-100 group-hover:opacity-100">
                        <Pencil size={13} />
                      </button>
                      <button type="button" onClick={() => void remove(s)} aria-label={`Remove ${s.title}`} className="rounded p-0.5 text-muted opacity-0 hover:text-red-600 focus-visible:opacity-100 group-hover:opacity-100">
                        <Trash size={13} />
                      </button>
                    </>
                  )}
                </li>
              )
            })}
          </ul>
          {selected.size > 0 && (
            <button type="button" className="mt-1 text-xs text-brand-700 hover:underline dark:text-brand-300" onClick={() => onSelect(new Set())}>
              Use all sources
            </button>
          )}
        </>
      )}
      {canEdit && <AddSourceDialog spaceId={spaceId} open={adding} onClose={() => setAdding(false)} onAdded={onChanged} />}
      {renaming && <RenameDialog spaceId={spaceId} source={renaming} onClose={() => setRenaming(null)} onDone={onChanged} />}
    </div>
  )
}

type Kind = 'upload' | 'library' | 'url' | 'text' | 'note'

function AddSourceDialog({ spaceId, open, onClose, onAdded }: { spaceId: string; open: boolean; onClose: () => void; onAdded: () => void }) {
  const [kind, setKind] = useState<Kind>('upload')
  const [url, setUrl] = useState('')
  const [title, setTitle] = useState('')
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [libOpen, setLibOpen] = useState(false)
  const fileInput = useRef<HTMLInputElement>(null)

  const done = () => {
    setUrl('')
    setTitle('')
    setText('')
    setError(null)
    onAdded()
    onClose()
  }

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true)
    setError(null)
    try {
      await fn()
      done()
    } catch (e) {
      if (!handleGatingError(e)) setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  const uploadMany = (files: File[]) =>
    run(async () => {
      const out = await uploadFiles(files)
      for (const f of out) await spacesApi.addSource(spaceId, { kind: 'upload', file_id: f.file_id })
      toast.success(`Added ${out.length} source${out.length === 1 ? '' : 's'}`)
    })

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (kind === 'url') void run(() => spacesApi.addSource(spaceId, { kind: 'url', url, title: title || undefined }))
    else if (kind === 'text' || kind === 'note') void run(() => spacesApi.addSource(spaceId, { kind, text, title: title || undefined }))
  }

  return (
    <Dialog open={open} onClose={onClose} title="Add a source" size="md">
      <Segmented<Kind>
        value={kind}
        onChange={setKind}
        size="sm"
        block
        aria-label="Source type"
        className="mb-4"
        options={[
          { value: 'upload', label: 'Upload', icon: <Upload size={13} /> },
          { value: 'library', label: 'Library', icon: <Library size={13} /> },
          { value: 'url', label: 'Web', icon: <Globe size={13} /> },
          { value: 'text', label: 'Text', icon: <Type size={13} /> },
          { value: 'note', label: 'Note', icon: <StickyNote size={13} /> },
        ]}
      />
      {kind === 'upload' && (
        <div className="space-y-2 text-sm">
          <p className="text-muted">PDF, text, Markdown or HTML files. Convert Office files to PDF first.</p>
          <Button leftIcon={<Upload />} loading={busy} onClick={() => fileInput.current?.click()}>
            Choose files
          </Button>
          <input ref={fileInput} type="file" multiple accept=".pdf,.txt,.md,.markdown,.csv,.html,.htm" className="sr-only" aria-label="Choose files" onChange={(e) => { const f = Array.from(e.target.files ?? []); e.target.value = ''; if (f.length) void uploadMany(f) }} />
        </div>
      )}
      {kind === 'library' && (
        <div className="space-y-2 text-sm">
          <p className="text-muted">Add a document from your library. The space keeps its own copy.</p>
          <Button leftIcon={<Library />} loading={busy} onClick={() => setLibOpen(true)}>
            Browse library
          </Button>
          <LibraryDialog open={libOpen} onClose={() => setLibOpen(false)} pickRaw={(d) => void run(() => spacesApi.addSource(spaceId, { kind: 'library-doc', doc_id: d.id }))} />
        </div>
      )}
      {(kind === 'url' || kind === 'text' || kind === 'note') && (
        <form onSubmit={submit} className="space-y-3">
          {kind === 'url' ? (
            <label className="block">
              <span className={labelCls}>Web page or PDF URL</span>
              <input type="url" required value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://" className={inputCls} />
            </label>
          ) : (
            <label className="block">
              <span className={labelCls}>{kind === 'note' ? 'Note' : 'Text'}</span>
              <textarea required value={text} onChange={(e) => setText(e.target.value)} rows={8} className={inputCls} placeholder={kind === 'note' ? 'Context, decisions, questions…' : 'Paste text'} />
            </label>
          )}
          <label className="block">
            <span className={labelCls}>Title (optional)</span>
            <input value={title} onChange={(e) => setTitle(e.target.value)} maxLength={300} className={inputCls} />
          </label>
          <div className="flex justify-end">
            <Button type="submit" loading={busy}>
              Add
            </Button>
          </div>
        </form>
      )}
      {error && <ErrorNote className="mt-3">{error}</ErrorNote>}
    </Dialog>
  )
}

function RenameDialog({ spaceId, source, onClose, onDone }: { spaceId: string; source: SpaceSource; onClose: () => void; onDone: () => void }) {
  const [title, setTitle] = useState(source.title)
  const [busy, setBusy] = useState(false)
  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true)
    try {
      await spacesApi.renameSource(spaceId, source.id, title)
      onDone()
      onClose()
    } catch (err) {
      toast.error('Could not rename', errorText(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Dialog open onClose={onClose} title="Rename source" size="sm">
      <form onSubmit={(e) => void submit(e)} className="space-y-3">
        <input autoFocus required value={title} onChange={(e) => setTitle(e.target.value)} maxLength={300} aria-label="Title" className={inputCls} />
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={busy}>
            Save
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
