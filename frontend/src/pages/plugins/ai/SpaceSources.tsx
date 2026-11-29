/**
 * Sources panel of a space: list, add (upload incl. Office files and transcripts, library, connected
 * cloud storage, URL, text, note), rename, remove, open.
 */
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { ChevronLeft, Cloud, ExternalLink, FileText, Folder, Globe, Library, LoaderCircle, Pencil, Plus, StickyNote, Trash, Type, Upload } from 'lucide-react'
import { Button, Dialog, Segmented, toast } from '../../../components/ui'
import { listFolder, listProviders, type CloudItem, type CloudProvider, type ProviderId } from '../connectors/connectorsClient'
import { uploadFiles } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { LibraryDialog } from './DocPicker'
import { errorText, spacesApi, type SpaceSource } from './aiClient'
import { ErrorNote, inputCls, labelCls } from './ui'
import { useT } from '../../../lib/i18n'

const ICONS = { upload: FileText, 'library-doc': Library, url: Globe, text: Type, note: StickyNote, connector: Cloud } as const
const UPLOAD_ACCEPT = '.pdf,.docx,.xlsx,.pptx,.doc,.xls,.ppt,.odt,.ods,.odp,.rtf,.vtt,.srt,.txt,.md,.markdown,.csv,.html,.htm'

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
  const tr = useT()
  const navigate = useNavigate()
  const [adding, setAdding] = useState(false)
  const [renaming, setRenaming] = useState<SpaceSource | null>(null)

  const open = async (s: SpaceSource) => {
    if (!s.has_pdf) {
      try {
        const t = await spacesApi.sourceText(spaceId, s.id)
        toast.info(s.title, t.text.slice(0, 400))
      } catch (e) {
        toast.error(tr('ai.spaceSources.couldNotOpen'), errorText(e))
      }
      return
    }
    try {
      const f = await spacesApi.openSource(spaceId, s.id)
      navigate(`/view/${f.file_id}`)
    } catch (e) {
      toast.error(tr('ai.spaceSources.couldNotOpen'), errorText(e))
    }
  }

  const remove = async (s: SpaceSource) => {
    if (!window.confirm(tr('ai.spaceSources.removeTitleFromThisSpace', { title: s.title }))) return
    try {
      await spacesApi.removeSource(spaceId, s.id)
      onChanged()
    } catch (e) {
      toast.error(tr('common.couldNotRemove'), errorText(e))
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
        <h2 className="text-sm font-semibold">{tr('ai.spaceSources.sources')}</h2>
        <span className="text-xs text-muted">{sources.length}/100</span>
        {canEdit && (
          <Button size="xs" className="ms-auto" leftIcon={<Plus />} onClick={() => setAdding(true)} disabled={sources.length >= 100}>
            {tr('common.add2')}
          </Button>
        )}
      </div>
      {sources.length === 0 ? (
        <p className="rounded-xl border border-dashed border-border-strong p-4 text-center text-sm text-muted">{canEdit ? tr('ai.spaceSources.addPdfsWebPagesText') : tr('ai.spaceSources.noSourcesYet')}</p>
      ) : (
        <>
          <ul className="space-y-1">
            {sources.map((s) => {
              const Icon = ICONS[s.kind] ?? FileText
              return (
                <li key={s.id} className="group flex items-center gap-2 rounded-lg px-1.5 py-1.5 hover:bg-surface-2">
                  <input type="checkbox" checked={selected.size === 0 || selected.has(s.id)} onChange={() => toggle(s.id)} aria-label={tr('ai.spaceSources.useTitleInAnswers', { title: s.title })} title={tr('ai.spaceSources.useInAnswers')} />
                  <Icon size={15} className="shrink-0 text-muted" aria-hidden="true" />
                  <button type="button" onClick={() => void open(s)} className="min-w-0 flex-1 truncate text-start text-sm hover:underline" title={s.title}>
                    {s.title}
                  </button>
                  <span className="text-[11px] text-muted">{s.pages}p</span>
                  {s.kind === 'url' && s.ref && (
                    <a href={s.ref} target="_blank" rel="noreferrer noopener" aria-label={tr('ai.spaceSources.openTheOriginalPage')} className="hidden rounded p-0.5 text-muted hover:text-fg group-hover:inline-flex">
                      <ExternalLink size={13} />
                    </a>
                  )}
                  {canEdit && (
                    <>
                      <button type="button" onClick={() => setRenaming(s)} aria-label={tr('ai.spaceSources.renameTitle', { title: s.title })} className="rounded p-0.5 text-muted opacity-0 hover:text-fg focus-visible:opacity-100 group-hover:opacity-100">
                        <Pencil size={13} />
                      </button>
                      <button type="button" onClick={() => void remove(s)} aria-label={tr('ai.spaceSources.removeTitle', { title: s.title })} className="rounded p-0.5 text-muted opacity-0 hover:text-red-600 focus-visible:opacity-100 group-hover:opacity-100">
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
              {tr('ai.spaceSources.useAllSources')}
            </button>
          )}
        </>
      )}
      {canEdit && <AddSourceDialog spaceId={spaceId} open={adding} onClose={() => setAdding(false)} onAdded={onChanged} />}
      {renaming && <RenameDialog spaceId={spaceId} source={renaming} onClose={() => setRenaming(null)} onDone={onChanged} />}
    </div>
  )
}

type Kind = 'upload' | 'library' | 'cloud' | 'url' | 'text' | 'note'

function AddSourceDialog({ spaceId, open, onClose, onAdded }: { spaceId: string; open: boolean; onClose: () => void; onAdded: () => void }) {
  const tr = useT()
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
      toast.success(tr('ai.spaceSources.addedLengthSourceValue', { length: out.length, value: out.length === 1 ? '' : 's' }))
    })

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (kind === 'url') void run(() => spacesApi.addSource(spaceId, { kind: 'url', url, title: title || undefined }))
    else if (kind === 'text' || kind === 'note') void run(() => spacesApi.addSource(spaceId, { kind, text, title: title || undefined }))
  }

  return (
    <Dialog open={open} onClose={onClose} title={tr('ai.spaceSources.addASource')} size="md">
      <Segmented<Kind>
        value={kind}
        onChange={setKind}
        size="sm"
        block
        aria-label={tr('ai.spaceSources.sourceType')}
        className="mb-4"
        options={[
          { value: 'upload', label: tr('common.upload'), icon: <Upload size={13} /> },
          { value: 'library', label: tr('common.library'), icon: <Library size={13} /> },
          { value: 'cloud', label: tr('ai.spaceSources.cloud'), icon: <Cloud size={13} /> },
          { value: 'url', label: tr('ai.spaceSources.web'), icon: <Globe size={13} /> },
          { value: 'text', label: tr('common.text'), icon: <Type size={13} /> },
          { value: 'note', label: tr('common.note'), icon: <StickyNote size={13} /> },
        ]}
      />
      {kind === 'upload' && (
        <div className="space-y-2 text-sm">
          <p className="text-muted">{tr('ai.spaceSources.pdfWordExcelAndPowerpoint')}</p>
          <Button leftIcon={<Upload />} loading={busy} onClick={() => fileInput.current?.click()}>
            {tr('ai.spaceSources.chooseFiles')}
          </Button>
          <input
            ref={fileInput}
            type="file"
            multiple
            accept={UPLOAD_ACCEPT}
            className="sr-only"
            aria-label={tr('ai.spaceSources.chooseFiles')}
            onChange={(e) => {
              const f = Array.from(e.target.files ?? [])
              e.target.value = ''
              if (f.length) void uploadMany(f)
            }}
          />
        </div>
      )}
      {kind === 'library' && (
        <div className="space-y-2 text-sm">
          <p className="text-muted">{tr('ai.spaceSources.addADocumentFromYour')}</p>
          <Button leftIcon={<Library />} loading={busy} onClick={() => setLibOpen(true)}>
            {tr('ai.spaceSources.browseLibrary')}
          </Button>
          <LibraryDialog open={libOpen} onClose={() => setLibOpen(false)} pickRaw={(d) => void run(() => spacesApi.addSource(spaceId, { kind: 'library-doc', doc_id: d.id }))} />
        </div>
      )}
      {kind === 'cloud' && (
        <CloudSourcePicker
          busy={busy}
          onPick={(provider, items) =>
            void run(async () => {
              for (const it of items) await spacesApi.addSource(spaceId, { kind: 'connector', provider, item_id: it.id, title: it.name })
              toast.success(tr('ai.spaceSources.addedLengthSourceValue', { length: items.length, value: items.length === 1 ? '' : 's' }))
            })
          }
        />
      )}
      {(kind === 'url' || kind === 'text' || kind === 'note') && (
        <form onSubmit={submit} className="space-y-3">
          {kind === 'url' ? (
            <label className="block">
              <span className={labelCls}>{tr('ai.spaceSources.webPageOrPdfUrl')}</span>
              <input type="url" required value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://" className={inputCls} />
            </label>
          ) : (
            <label className="block">
              <span className={labelCls}>{kind === 'note' ? tr('common.note') : tr('common.text')}</span>
              <textarea required value={text} onChange={(e) => setText(e.target.value)} rows={8} className={inputCls} placeholder={kind === 'note' ? tr('ai.spaceSources.contextDecisionsQuestions') : tr('ai.spaceSources.pasteText')} />
            </label>
          )}
          <label className="block">
            <span className={labelCls}>{tr('ai.spaceSources.titleOptional')}</span>
            <input value={title} onChange={(e) => setTitle(e.target.value)} maxLength={300} className={inputCls} />
          </label>
          <div className="flex justify-end">
            <Button type="submit" loading={busy}>
              {tr('common.add2')}
            </Button>
          </div>
        </form>
      )}
      {error && <ErrorNote className="mt-3">{error}</ErrorNote>}
    </Dialog>
  )
}

function RenameDialog({ spaceId, source, onClose, onDone }: { spaceId: string; source: SpaceSource; onClose: () => void; onDone: () => void }) {
  const tr = useT()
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
      toast.error(tr('ai.spaceSources.couldNotRename'), errorText(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Dialog open onClose={onClose} title={tr('ai.spaceSources.renameSource')} size="sm">
      <form onSubmit={(e) => void submit(e)} className="space-y-3">
        <input autoFocus required value={title} onChange={(e) => setTitle(e.target.value)} maxLength={300} aria-label={tr('common.title')} className={inputCls} />
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            {tr('common.cancel')}
          </Button>
          <Button type="submit" loading={busy}>
            {tr('common.save')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

/** Browse a connected cloud drive (read-only) and pick files to import as sources. */
function CloudSourcePicker({ busy, onPick }: { busy: boolean; onPick: (provider: ProviderId, items: CloudItem[]) => void }) {
  const tr = useT()
  const [providers, setProviders] = useState<CloudProvider[] | null>(null)
  const [loginRequired, setLoginRequired] = useState(false)
  const [provider, setProvider] = useState<ProviderId | null>(null)
  const [stack, setStack] = useState<{ id: string; name: string }[]>([])
  const [items, setItems] = useState<CloudItem[] | null>(null)
  const [chosen, setChosen] = useState<Map<string, CloudItem>>(new Map())
  const [error, setError] = useState<string | null>(null)
  const folder = stack[stack.length - 1]?.id ?? ''

  useEffect(() => {
    let live = true
    listProviders()
      .then((r) => {
        if (!live) return
        const connected = r.providers.filter((p) => p.connected && !p.needs_reconnect)
        setProviders(connected)
        setLoginRequired(r.login_required)
        if (connected[0]) setProvider((cur) => cur ?? connected[0].id)
      })
      .catch((e: unknown) => live && (setProviders([]), setError(errorText(e))))
    return () => {
      live = false
    }
  }, [])

  useEffect(() => {
    if (!provider) return
    let live = true
    setItems(null)
    setError(null)
    listFolder(provider, { folderId: folder, filter: 'all' })
      .then((r) => live && setItems(r.items))
      .catch((e: unknown) => live && (setItems([]), setError(errorText(e))))
    return () => {
      live = false
    }
  }, [provider, folder])

  if (providers === null) {
    return (
      <p className="flex items-center gap-2 text-sm text-muted" aria-live="polite">
        <LoaderCircle size={14} className="animate-spin" aria-hidden="true" /> {tr('ai.spaceSources.loadingYourCloudAccounts')}
      </p>
    )
  }
  if (!providers.length) {
    return (
      <div className="space-y-2 text-sm">
        <p className="text-muted">{loginRequired ? tr('ai.spaceSources.signInToUseConnected') : tr('ai.spaceSources.noCloudStorageIsConnected')}</p>
        <a href="/connectors" target="_blank" rel="noopener noreferrer" className="text-brand-700 underline dark:text-brand-300">
          {tr('ai.spaceSources.connectGoogleDriveDropboxOnedrive')}
        </a>
        {error && <ErrorNote>{error}</ErrorNote>}
      </div>
    )
  }
  const toggle = (it: CloudItem) => {
    const n = new Map(chosen)
    if (n.has(it.id)) n.delete(it.id)
    else n.set(it.id, it)
    setChosen(n)
  }
  return (
    <div className="space-y-3 text-sm">
      <div className="flex items-center gap-2">
        <label className={labelCls + ' mb-0'} htmlFor="space-cloud-provider">
          {tr('common.account')}
        </label>
        <select
          id="space-cloud-provider"
          value={provider ?? ''}
          onChange={(e) => {
            setProvider(e.target.value as ProviderId)
            setStack([])
            setChosen(new Map())
          }}
          className="h-8 flex-1 rounded-md border border-border bg-surface px-2 text-sm"
        >
          {providers.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
              {p.account_email ? ` (${p.account_email})` : ''}
            </option>
          ))}
        </select>
      </div>
      <div className="flex items-center gap-1 text-xs text-muted">
        <button type="button" disabled={!stack.length} onClick={() => setStack(stack.slice(0, -1))} aria-label={tr('ai.spaceSources.upOneFolder')} className="rounded p-0.5 hover:bg-surface-2 disabled:opacity-40">
          <ChevronLeft size={14} />
        </button>
        <span className="truncate">{['My files', ...stack.map((f) => f.name)].join(' / ')}</span>
      </div>
      <ul className="max-h-64 divide-y divide-border overflow-y-auto rounded-xl border border-border" aria-busy={items === null}>
        {items === null && (
          <li className="flex items-center gap-2 p-3 text-muted">
            <LoaderCircle size={14} className="animate-spin" aria-hidden="true" /> {tr('common.loading2')}
          </li>
        )}
        {items?.length === 0 && <li className="p-3 text-muted">{tr('ai.spaceSources.thisFolderIsEmpty')}</li>}
        {items?.map((it) =>
          it.kind === 'folder' ? (
            <li key={it.id}>
              <button type="button" onClick={() => setStack([...stack, { id: it.id, name: it.name }])} className="flex w-full items-center gap-2 px-3 py-2 text-start hover:bg-surface-2">
                <Folder size={14} className="shrink-0 text-muted" aria-hidden="true" />
                <span className="min-w-0 flex-1 truncate">{it.name}</span>
              </button>
            </li>
          ) : (
            <li key={it.id}>
              <label className="flex cursor-pointer items-center gap-2 px-3 py-2 hover:bg-surface-2">
                <input type="checkbox" checked={chosen.has(it.id)} onChange={() => toggle(it)} />
                <FileText size={14} className="shrink-0 text-muted" aria-hidden="true" />
                <span className="min-w-0 flex-1 truncate">{it.name}</span>
              </label>
            </li>
          ),
        )}
      </ul>
      {error && <ErrorNote>{error}</ErrorNote>}
      <div className="flex justify-end">
        <Button leftIcon={<Cloud />} loading={busy} disabled={!chosen.size || !provider} onClick={() => provider && onPick(provider, [...chosen.values()])}>
          {tr('ai.spaceSources.addSizeFileValue', { size: chosen.size || '', value: chosen.size === 1 ? '' : 's' })}
        </Button>
      </div>
    </div>
  )
}
