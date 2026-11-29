/** A PDF Space (/spaces/:id): sources, chat across sources, overview, compare, notes, comments, sharing. */
import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { ArrowLeft, ChartColumn, CopyPlus, FolderKanban, Headphones, LayoutGrid, LogOut, MessageSquareText, MessagesSquare, Pencil, Plus, Presentation, Share2, StickyNote, Table, Trash } from 'lucide-react'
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
import { useT } from '../../../lib/i18n'

type Tab = 'chat' | 'overview' | 'compare' | 'notes' | 'comments' | 'audio' | 'slides'

export default function SpaceWorkspace() {
  const t = useT()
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
  const [copying, setCopying] = useState(false)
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
      toast.success(t('ai.spaceWorkspace.savedToNotes'))
    } catch (e) {
      toast.error(t('ai.spaceWorkspace.couldNotSaveTheNote'), errorText(e))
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
  const duplicate = async () => {
    setCopying(true)
    try {
      const copy = await spacesApi.duplicate(id)
      toast.success(t('common.copyCreated'), copy.name)
      navigate(`/spaces/${copy.id}`)
    } catch (e) {
      toast.error(t('ai.spaceWorkspace.couldNotCopyTheSpace'), errorText(e))
    } finally {
      setCopying(false)
    }
  }
  const color = space.theme.color ?? '#2563eb'

  return (
    <div className="mx-auto max-w-7xl px-4 py-6 sm:py-8">
      <header className="mb-5 flex flex-wrap items-center gap-3">
        <Link to="/spaces" aria-label={t('ai.spaceWorkspace.allSpaces')} className="rounded-lg p-2 text-muted hover:bg-surface-2 hover:text-fg">
          <ArrowLeft size={18} />
        </Link>
        <span className="grid size-10 place-items-center rounded-xl text-white" style={{ background: color }}>
          <FolderKanban size={18} aria-hidden="true" />
        </span>
        <div className="min-w-0 flex-1">
          <h1 className="truncate text-xl font-semibold">{space.name}</h1>
          <p className="truncate text-sm text-muted">
            {space.description || (space.role === 'owner' ? t('ai.spaceWorkspace.yourSpace') : t('ai.spaceWorkspace.sharedByOwnerName', { owner_name: space.owner_name ?? t('ai.spaceWorkspace.theOwner') }))}
          </p>
        </div>
        <Badge tone={space.role === 'owner' ? 'brand' : 'neutral'}>{space.role}</Badge>
        {perm.manage && (
          <>
            <Button size="sm" variant="ghost" leftIcon={<Pencil />} onClick={() => setEditOpen(true)}>
              {t('common.edit')}
            </Button>
            <Button size="sm" variant="ghost" leftIcon={<ChartColumn />} onClick={() => setStatsOpen(true)}>
              {t('ai.spaceWorkspace.stats')}
            </Button>
            <Button size="sm" leftIcon={<Share2 />} onClick={() => setShareOpen(true)}>
              {t('common.share')}
            </Button>
          </>
        )}
        {(perm.manage || perm.contribute) && (
          <Button size="sm" variant="ghost" leftIcon={<CopyPlus />} loading={copying} onClick={() => void duplicate()}>
            {t('common.duplicate')}
          </Button>
        )}
        {space.role !== 'owner' && (
          <Button
            size="sm"
            variant="ghost"
            leftIcon={<LogOut />}
            onClick={() =>
              window.confirm(t('ai.spaceWorkspace.leaveThisSpaceYouWill')) &&
              void spacesApi
                .leave(id)
                .then(() => navigate('/spaces'))
                .catch((e: unknown) => toast.error(t('ai.spaceWorkspace.couldNotLeave'), errorText(e)))
            }
          >
            {t('common.leave')}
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
              <span className={labelCls}>{t('ai.spaceWorkspace.assistant')}</span>
              <select value={assistantId} onChange={(e) => setAssistantId(e.target.value)} className="h-9 w-full rounded-lg border border-border-strong bg-surface px-2 text-sm">
                <option value="">{t('ai.spaceWorkspace.generalAssistant')}</option>
                <optgroup label={t('ai.spaceWorkspace.prebuilt')}>
                  {assistants.prebuilt.map((a) => (
                    <option key={a.id} value={a.id} title={a.description}>
                      {a.name}
                    </option>
                  ))}
                </optgroup>
                {assistants.custom.length > 0 && (
                  <optgroup label={t('ai.spaceWorkspace.thisSpace')}>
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
                  {t('ai.spaceWorkspace.customAssistant')}
                </Button>
                {assistants.custom.some((a) => a.id === assistantId) && (
                  <Button
                    size="xs"
                    variant="ghost"
                    aria-label={t('ai.spaceWorkspace.deleteThisAssistant')}
                    onClick={() =>
                      void spacesApi
                        .removeAssistant(id, assistantId)
                        .then(() => (setAssistantId(''), loadAssistants()))
                        .catch((e: unknown) => toast.error(t('common.couldNotDelete'), errorText(e)))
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
            aria-label={t('ai.spaceWorkspace.spaceTools')}
            className="max-w-full overflow-x-auto"
            options={[
              { value: 'chat', label: t('common.ask'), icon: <MessageSquareText size={14} /> },
              { value: 'overview', label: t('common.overview'), icon: <LayoutGrid size={14} /> },
              { value: 'compare', label: t('common.compare'), icon: <Table size={14} /> },
              { value: 'notes', label: t('ai.spaceWorkspace.notes'), icon: <StickyNote size={14} /> },
              { value: 'comments', label: t('common.comments'), icon: <MessagesSquare size={14} /> },
              { value: 'audio', label: t('common.audio'), icon: <Headphones size={14} /> },
              { value: 'slides', label: t('ai.spaceWorkspace.slides'), icon: <Presentation size={14} /> },
            ]}
          />
          <Card className="min-h-[28rem]">
            {space.source_list.length === 0 && ['chat', 'compare', 'audio', 'slides'].includes(tab) ? (
              <EmptyState icon={<FolderKanban />} title={t('ai.spaceWorkspace.addASourceFirst')} description={perm.contribute ? t('ai.spaceWorkspace.useAddInTheSources') : t('ai.spaceWorkspace.theOwnerHasNotAdded')} />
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
  const t = useT()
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
      toast.error(t('ai.spaceWorkspace.couldNotSendTheRequest'), errorText(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Card>
      <EmptyState
        icon={<FolderKanban />}
        title={sent ? t('ai.spaceWorkspace.requestSent') : t('ai.spaceWorkspace.youDoNotHaveAccess')}
        description={sent ? t('ai.spaceWorkspace.theOwnerWillBeNotified') : t('ai.spaceWorkspace.itMayNotExistOr')}
        action={
          !sent && (
            <form onSubmit={(e) => void submit(e)} className="mt-2 flex w-full max-w-md gap-2">
              <input value={message} onChange={(e) => setMessage(e.target.value)} maxLength={2000} placeholder={t('ai.spaceWorkspace.addAMessageOptional')} aria-label={t('ai.spaceWorkspace.messageToTheOwner')} className={`${inputCls} min-w-0 flex-1`} />
              <Button type="submit" loading={busy}>
                {t('ai.spaceWorkspace.requestAccess')}
              </Button>
            </form>
          )
        }
      />
    </Card>
  )
}

function EditSpaceDialog({ space, onClose, onSaved, onDeleted }: { space: SpaceDetail; onClose: () => void; onSaved: () => void; onDeleted: () => void }) {
  const t = useT()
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
      toast.error(t('common.couldNotSave'), errorText(err))
    } finally {
      setBusy(false)
    }
  }
  const remove = async () => {
    if (!window.confirm(t('ai.spaceWorkspace.deleteNameWithAllIts', { name: space.name }))) return
    try {
      await spacesApi.remove(space.id)
      onDeleted()
    } catch (err) {
      toast.error(t('common.couldNotDelete'), errorText(err))
    }
  }
  return (
    <Dialog open onClose={onClose} title={t('ai.spaceWorkspace.editSpace')}>
      <form onSubmit={(e) => void submit(e)} className="space-y-3">
        <label className="block">
          <span className={labelCls}>{t('common.name')}</span>
          <input required value={name} onChange={(e) => setName(e.target.value)} maxLength={200} className={inputCls} />
        </label>
        <label className="block">
          <span className={labelCls}>{t('common.description')}</span>
          <textarea value={description} onChange={(e) => setDescription(e.target.value)} rows={3} maxLength={4000} className={inputCls} />
        </label>
        <div className="flex items-center gap-2">
          <Button variant="danger" size="sm" leftIcon={<Trash />} onClick={() => void remove()}>
            {t('ai.spaceWorkspace.deleteSpace')}
          </Button>
          <Button variant="ghost" className="ms-auto" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button type="submit" loading={busy} disabled={!name.trim()}>
            {t('common.save')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

function AssistantDialog({ spaceId, onClose, onCreated }: { spaceId: string; onClose: () => void; onCreated: (a: Assistant) => void }) {
  const t = useT()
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
      toast.error(t('ai.spaceWorkspace.couldNotCreateTheAssistant'), errorText(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Dialog open onClose={onClose} title={t('ai.spaceWorkspace.customAssistant')} description={t('ai.spaceWorkspace.giveAnswersInThisSpace')}>
      <form onSubmit={(e) => void submit(e)} className="space-y-3">
        <label className="block">
          <span className={labelCls}>{t('common.name')}</span>
          <input required value={name} onChange={(e) => setName(e.target.value)} maxLength={80} className={inputCls} placeholder={t('ai.spaceWorkspace.eGProcurementLead')} />
        </label>
        <label className="block">
          <span className={labelCls}>{t('ai.spaceWorkspace.shortDescription')}</span>
          <input value={description} onChange={(e) => setDescription(e.target.value)} maxLength={300} className={inputCls} />
        </label>
        <label className="block">
          <span className={labelCls}>{t('ai.spaceWorkspace.instructions')}</span>
          <textarea required value={instructions} onChange={(e) => setInstructions(e.target.value)} rows={5} maxLength={4000} className={inputCls} placeholder={t('ai.spaceWorkspace.focusOnCostPaymentTerms')} />
        </label>
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button type="submit" loading={busy} disabled={!name.trim() || !instructions.trim()}>
            {t('common.create')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
