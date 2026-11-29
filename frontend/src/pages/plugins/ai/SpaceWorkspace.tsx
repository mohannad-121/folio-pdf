/** A PDF Space (/spaces/:id): sources, chat across sources, overview, compare, notes, comments, sharing. */
import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { ArrowLeft, ChartColumn, FolderKanban, Headphones, LayoutGrid, LogOut, MessageSquareText, MessagesSquare, Pencil, Plus, Presentation, Share2, StickyNote, Table, Trash } from 'lucide-react'
import { Badge, Button, Card, Dialog, EmptyState, Segmented, Skeleton, toast } from '../../../components/ui'
import AssistantPanel from './AssistantPanel'
import AudioTab from './AudioTab'
import OverviewEditor from './OverviewEditor'
import ShareDialog from './ShareDialog'
import SlidesTab from './SlidesTab'
import SpaceSources from './SpaceSources'
import { CommentsPanel, ComparePanel, NotesPanel, StatsDialog } from './SpaceExtras'
import { errorText, spacesApi, type Assistant, type ChatAnswer, type SpaceDetail } from './aiClient'
import { ErrorNote, inputCls, labelCls, SetupScreen, useAiStatus } from './ui'

type Tab = 'chat' | 'overview' | 'compare' | 'notes' | 'comments' | 'audio' | 'slides'

export default function SpaceWorkspace() {
  const { id = '' } = useParams()
  const navigate = useNavigate()
  const [params] = useSearchParams()
  const { status } = useAiStatus()
  const [space, setSpace] = useState<SpaceDetail | null>(null)
  const [error, setError] = useState<{ status?: number; message: string } | null>(null)
  const [tab, setTab] = useState<Tab>(params.get('comment') ? 'comments' : 'chat')
  const [shareOpen, setShareOpen] = useState(params.get('share') === '1')
  const [statsOpen, setStatsOpen] = useState(false)
  const [editOpen, setEditOpen] = useState(false)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [assistantId, setAssistantId] = useState<string>('')
  const [assistants, setAssistants] = useState<{ prebuilt: Assistant[]; custom: Assistant[] }>({ prebuilt: [], custom: [] })
  const [newAssistant, setNewAssistant] = useState(false)
  const [notesKey, setNotesKey] = useState(0)
  const [pendingQuestion, setPendingQuestion] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const s = await spacesApi.get(id)
      setSpace(s)
      setError(null)
    } catch (e) {
      setError({ status: (e as { status?: number }).status, message: errorText(e) })
    }
  }, [id])

  const loadAssistants = useCallback(() => {
    spacesApi
      .assistants(id)
      .then((a) => setAssistants({ prebuilt: a.prebuilt, custom: a.custom }))
      .catch(() => undefined)
  }, [id])

  useEffect(() => {
    if (status?.enabled) {
      void load()
      loadAssistants()
    }
  }, [status?.enabled, load, loadAssistants])

  const saveNote = async (a: ChatAnswer) => {
    try {
      await spacesApi.addNote(id, { title: a.answer.split('\n')[0].slice(0, 80), body: a.answer, origin: 'ai', citations: a.citations })
      setNotesKey((k) => k + 1)
      toast.success('Saved to notes')
    } catch (e) {
      toast.error('Could not save the note', errorText(e))
    }
  }

  if (status && !status.enabled)
    return (
      <div className="mx-auto max-w-6xl px-4 py-10">
        <SetupScreen status={status} />
      </div>
    )

  if (error)
    return (
      <div className="mx-auto max-w-3xl px-4 py-10">
        {error.status === 404 ? <RequestAccess spaceId={id} /> : <ErrorNote>{error.message}</ErrorNote>}
      </div>
    )

  if (!space)
    return (
      <div className="mx-auto max-w-6xl space-y-4 px-4 py-10">
        <Skeleton className="h-12 rounded-xl" />
        <div className="grid gap-6 lg:grid-cols-[17rem_1fr]">
          <Skeleton className="h-80 rounded-2xl" />
          <Skeleton className="h-80 rounded-2xl" />
        </div>
      </div>
    )

  const perm = space.permissions
  const color = space.theme.color ?? '#2563eb'

  return (
    <div className="mx-auto max-w-7xl px-4 py-6 sm:py-8">
      <header className="mb-5 flex flex-wrap items-center gap-3">
        <Link to="/spaces" aria-label="All spaces" className="rounded-lg p-2 text-muted hover:bg-surface-2 hover:text-fg">
          <ArrowLeft size={18} />
        </Link>
        <span className="grid size-10 place-items-center rounded-xl text-white" style={{ background: color }}>
          <FolderKanban size={18} aria-hidden="true" />
        </span>
        <div className="min-w-0 flex-1">
          <h1 className="truncate text-xl font-semibold">{space.name}</h1>
          <p className="truncate text-sm text-muted">
            {space.description || (space.role === 'owner' ? 'Your space' : `Shared by ${space.owner_name ?? 'the owner'}`)}
          </p>
        </div>
        <Badge tone={space.role === 'owner' ? 'brand' : 'neutral'}>{space.role}</Badge>
        {perm.manage && (
          <>
            <Button size="sm" variant="ghost" leftIcon={<Pencil />} onClick={() => setEditOpen(true)}>
              Edit
            </Button>
            <Button size="sm" variant="ghost" leftIcon={<ChartColumn />} onClick={() => setStatsOpen(true)}>
              Stats
            </Button>
            <Button size="sm" leftIcon={<Share2 />} onClick={() => setShareOpen(true)}>
              Share
            </Button>
          </>
        )}
        {space.role !== 'owner' && (
          <Button
            size="sm"
            variant="ghost"
            leftIcon={<LogOut />}
            onClick={() =>
              window.confirm('Leave this space? You will need a new invitation to come back.') &&
              void spacesApi
                .leave(id)
                .then(() => navigate('/spaces'))
                .catch((e: unknown) => toast.error('Could not leave', errorText(e)))
            }
          >
            Leave
          </Button>
        )}
      </header>

      <div className="grid gap-6 lg:grid-cols-[17rem_1fr]">
        <aside className="space-y-4">
          <Card padding="sm">
            <SpaceSources spaceId={id} sources={space.source_list} canEdit={perm.contribute} selected={selected} onSelect={setSelected} onChanged={() => void load()} />
          </Card>
          <Card padding="sm">
            <label className="block">
              <span className={labelCls}>Assistant</span>
              <select value={assistantId} onChange={(e) => setAssistantId(e.target.value)} className="h-9 w-full rounded-lg border border-border-strong bg-surface px-2 text-sm">
                <option value="">General assistant</option>
                <optgroup label="Prebuilt">
                  {assistants.prebuilt.map((a) => (
                    <option key={a.id} value={a.id} title={a.description}>
                      {a.name}
                    </option>
                  ))}
                </optgroup>
                {assistants.custom.length > 0 && (
                  <optgroup label="This space">
                    {assistants.custom.map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.name}
                      </option>
                    ))}
                  </optgroup>
                )}
              </select>
            </label>
            {[...assistants.prebuilt, ...assistants.custom].find((a) => a.id === assistantId)?.description && (
              <p className="mt-1 text-xs text-muted">{[...assistants.prebuilt, ...assistants.custom].find((a) => a.id === assistantId)?.description}</p>
            )}
            {perm.contribute && (
              <div className="mt-2 flex gap-2">
                <Button size="xs" variant="ghost" leftIcon={<Plus />} onClick={() => setNewAssistant(true)}>
                  Custom assistant
                </Button>
                {assistants.custom.some((a) => a.id === assistantId) && (
                  <Button
                    size="xs"
                    variant="ghost"
                    aria-label="Delete this assistant"
                    onClick={() =>
                      void spacesApi
                        .removeAssistant(id, assistantId)
                        .then(() => (setAssistantId(''), loadAssistants()))
                        .catch((e: unknown) => toast.error('Could not delete', errorText(e)))
                    }
                  >
                    <Trash size={13} />
                  </Button>
                )}
              </div>
            )}
          </Card>
        </aside>

        <div className="min-w-0 space-y-4">
          <Segmented<Tab>
            value={tab}
            onChange={setTab}
            aria-label="Space tools"
            className="max-w-full overflow-x-auto"
            options={[
              { value: 'chat', label: 'Ask', icon: <MessageSquareText size={14} /> },
              { value: 'overview', label: 'Overview', icon: <LayoutGrid size={14} /> },
              { value: 'compare', label: 'Compare', icon: <Table size={14} /> },
              { value: 'notes', label: 'Notes', icon: <StickyNote size={14} /> },
              { value: 'comments', label: 'Comments', icon: <MessagesSquare size={14} /> },
              { value: 'audio', label: 'Audio', icon: <Headphones size={14} /> },
              { value: 'slides', label: 'Slides', icon: <Presentation size={14} /> },
            ]}
          />
          <Card className="min-h-[28rem]">
            {space.source_list.length === 0 && ['chat', 'compare', 'audio', 'slides'].includes(tab) ? (
              <EmptyState icon={<FolderKanban />} title="Add a source first" description={perm.contribute ? 'Use “Add” in the Sources panel to bring in PDFs, web pages, text or notes.' : 'The owner has not added any sources yet.'} />
            ) : tab === 'chat' ? (
              <AssistantPanel
                className="h-[68vh]"
                spaceId={id}
                assistantId={assistantId || null}
                sourceIds={selected.size ? [...selected] : null}
                onSaveNote={perm.contribute ? (a) => void saveNote(a) : undefined}
                initialQuestion={pendingQuestion}
                onInitialQuestionUsed={() => setPendingQuestion(null)}
              />
            ) : tab === 'overview' ? (
              <OverviewEditor
                space={space}
                canEdit={perm.contribute}
                onChanged={() => void load()}
                onAsk={(q) => {
                  setPendingQuestion(q)
                  setTab('chat')
                }}
              />
            ) : tab === 'compare' ? (
              <ComparePanel spaceId={id} canSave={perm.contribute} />
            ) : tab === 'notes' ? (
              <NotesPanel spaceId={id} canEdit={perm.contribute} refreshKey={notesKey} />
            ) : tab === 'comments' ? (
              <CommentsPanel spaceId={id} canComment={perm.comment} isOwner={perm.manage} />
            ) : tab === 'audio' ? (
              <AudioTab spaceId={id} />
            ) : (
              <SlidesTab spaceId={id} />
            )}
          </Card>
        </div>
      </div>

      {perm.manage && <ShareDialog spaceId={id} open={shareOpen} onClose={() => setShareOpen(false)} onChanged={() => void load()} />}
      {perm.manage && <StatsDialog spaceId={id} open={statsOpen} onClose={() => setStatsOpen(false)} />}
      {perm.manage && editOpen && <EditSpaceDialog space={space} onClose={() => setEditOpen(false)} onSaved={() => void load()} onDeleted={() => navigate('/spaces')} />}
      {newAssistant && (
        <AssistantDialog
          spaceId={id}
          onClose={() => setNewAssistant(false)}
          onCreated={(a) => {
            loadAssistants()
            setAssistantId(a.id)
          }}
        />
      )}
    </div>
  )
}

function RequestAccess({ spaceId }: { spaceId: string }) {
  const [message, setMessage] = useState('')
  const [sent, setSent] = useState(false)
  const [busy, setBusy] = useState(false)
  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true)
    try {
      await spacesApi.requestAccess(spaceId, message)
      setSent(true)
    } catch (err) {
      toast.error('Could not send the request', errorText(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Card>
      <EmptyState
        icon={<FolderKanban />}
        title={sent ? 'Request sent' : 'You do not have access to this space'}
        description={sent ? 'The owner will be notified. You will get an e-mail when they respond.' : 'It may not exist, or it has not been shared with you. You can ask the owner for access.'}
        action={
          !sent && (
            <form onSubmit={(e) => void submit(e)} className="mt-2 flex w-full max-w-md gap-2">
              <input value={message} onChange={(e) => setMessage(e.target.value)} maxLength={2000} placeholder="Add a message (optional)" aria-label="Message to the owner" className={`${inputCls} min-w-0 flex-1`} />
              <Button type="submit" loading={busy}>
                Request access
              </Button>
            </form>
          )
        }
      />
    </Card>
  )
}

function EditSpaceDialog({ space, onClose, onSaved, onDeleted }: { space: SpaceDetail; onClose: () => void; onSaved: () => void; onDeleted: () => void }) {
  const [name, setName] = useState(space.name)
  const [description, setDescription] = useState(space.description)
  const [busy, setBusy] = useState(false)
  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true)
    try {
      await spacesApi.update(space.id, { name, description })
      onSaved()
      onClose()
    } catch (err) {
      toast.error('Could not save', errorText(err))
    } finally {
      setBusy(false)
    }
  }
  const remove = async () => {
    if (!window.confirm(`Delete “${space.name}” with all its sources, notes and conversations? This cannot be undone.`)) return
    try {
      await spacesApi.remove(space.id)
      onDeleted()
    } catch (err) {
      toast.error('Could not delete', errorText(err))
    }
  }
  return (
    <Dialog open onClose={onClose} title="Edit space">
      <form onSubmit={(e) => void submit(e)} className="space-y-3">
        <label className="block">
          <span className={labelCls}>Name</span>
          <input required value={name} onChange={(e) => setName(e.target.value)} maxLength={200} className={inputCls} />
        </label>
        <label className="block">
          <span className={labelCls}>Description</span>
          <textarea value={description} onChange={(e) => setDescription(e.target.value)} rows={3} maxLength={4000} className={inputCls} />
        </label>
        <div className="flex items-center gap-2">
          <Button variant="danger" size="sm" leftIcon={<Trash />} onClick={() => void remove()}>
            Delete space
          </Button>
          <Button variant="ghost" className="ms-auto" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={busy} disabled={!name.trim()}>
            Save
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

function AssistantDialog({ spaceId, onClose, onCreated }: { spaceId: string; onClose: () => void; onCreated: (a: Assistant) => void }) {
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [instructions, setInstructions] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true)
    try {
      onCreated(await spacesApi.addAssistant(spaceId, { name, description, instructions }))
      onClose()
    } catch (err) {
      toast.error('Could not create the assistant', errorText(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Dialog open onClose={onClose} title="Custom assistant" description="Give answers in this space a specific role and style.">
      <form onSubmit={(e) => void submit(e)} className="space-y-3">
        <label className="block">
          <span className={labelCls}>Name</span>
          <input required value={name} onChange={(e) => setName(e.target.value)} maxLength={80} className={inputCls} placeholder="e.g. Procurement lead" />
        </label>
        <label className="block">
          <span className={labelCls}>Short description</span>
          <input value={description} onChange={(e) => setDescription(e.target.value)} maxLength={300} className={inputCls} />
        </label>
        <label className="block">
          <span className={labelCls}>Instructions</span>
          <textarea required value={instructions} onChange={(e) => setInstructions(e.target.value)} rows={5} maxLength={4000} className={inputCls} placeholder="Focus on cost, payment terms and risks. Always end with a recommendation." />
        </label>
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={busy} disabled={!name.trim() || !instructions.trim()}>
            Create
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
