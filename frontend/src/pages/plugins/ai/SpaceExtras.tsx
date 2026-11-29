/** Space tools: compare across sources, notes, threaded comments with @mentions, engagement stats. */
import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react'
import { AtSign, CircleCheck, Copy, Pencil, Reply, Save, StickyNote, Table, Trash } from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, Dialog, EmptyState, Skeleton, toast } from '../../../components/ui'
import { handleGatingError } from '../../../lib/upgrade'
import { errorText, spacesApi, type CompareResult, type Member, type Note, type SpaceComment } from './aiClient'
import { ErrorNote, inputCls, Markdown } from './ui'
import { useT } from '../../../lib/i18n'

// ---- compare ---------------------------------------------------------------------------------

export function ComparePanel({ spaceId, canSave }: { spaceId: string; canSave: boolean }) {
  const t = useT()
  const [instruction, setInstruction] = useState('Compare prices, payment terms and delivery times')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<CompareResult | null>(null)
  const [error, setError] = useState<string | null>(null)

  const go = async () => {
    setBusy(true)
    setError(null)
    try {
      setResult(await spacesApi.compare(spaceId, instruction))
    } catch (e) {
      if (!handleGatingError(e)) setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-4">
      <form
        onSubmit={(e) => {
          e.preventDefault()
          void go()
        }}
        className="flex flex-wrap gap-2"
      >
        <input value={instruction} onChange={(e) => setInstruction(e.target.value)} maxLength={2000} aria-label={t('ai.spaceExtras.whatToCompare')} className={`${inputCls} min-w-0 flex-1`} />
        <Button type="submit" leftIcon={<Table />} loading={busy} disabled={!instruction.trim()}>
          {t('common.compare')}
        </Button>
      </form>
      {error && <ErrorNote>{error}</ErrorNote>}
      {!result && !busy && !error && <p className="text-sm text-muted">{t('ai.spaceExtras.buildASideBySide')}</p>}
      {result && (
        <div className="space-y-3">
          <h3 className="font-semibold">{result.title}</h3>
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-sm">
              <thead>
                <tr>
                  <th scope="col" className="border border-border bg-surface-2 px-2 py-1.5 text-left">{t('ai.spaceExtras.source')}</th>
                  {result.columns.map((c) => (
                    <th key={c} scope="col" className="border border-border bg-surface-2 px-2 py-1.5 text-left">
                      {c}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {result.rows.map((r) => (
                  <tr key={r.source_id} className="align-top">
                    <th scope="row" className="border border-border px-2 py-1.5 text-left font-medium">
                      {r.source}
                      {r.pages.length > 0 && <span className="block text-[11px] font-normal text-muted">p. {r.pages.join(', ')}</span>}
                    </th>
                    {r.cells.map((c, i) => (
                      <td key={i} className={clsx('border border-border px-2 py-1.5', c === 'not stated' && 'text-muted')}>
                        {c}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {result.summary && <p className="text-sm">{result.summary}</p>}
          <div className="flex gap-2">
            <Button size="sm" variant="secondary" leftIcon={<Copy />} onClick={() => void navigator.clipboard.writeText(result.markdown).then(() => toast.success(t('ai.spaceExtras.copiedAsMarkdown')))}>
              {t('ai.spaceExtras.copyTable')}
            </Button>
            {canSave && (
              <Button
                size="sm"
                variant="ghost"
                leftIcon={<StickyNote />}
                onClick={() =>
                  void spacesApi
                    .addNote(spaceId, { title: result.title, body: result.markdown, origin: 'ai' })
                    .then(() => toast.success(t('ai.spaceExtras.savedToNotes')))
                    .catch((e: unknown) => toast.error(t('common.couldNotSave'), errorText(e)))
                }
              >
                {t('ai.spaceExtras.saveAsNote')}
              </Button>
            )}
          </div>
        </div>
      )}
    </div>
  )
}

// ---- notes ----------------------------------------------------------------------------------

export function NotesPanel({ spaceId, canEdit, refreshKey }: { spaceId: string; canEdit: boolean; refreshKey: number }) {
  const t = useT()
  const [notes, setNotes] = useState<Note[] | null>(null)
  const [draft, setDraft] = useState('')
  const [editing, setEditing] = useState<{ id: string; title: string; body: string } | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(() => {
    spacesApi
      .notes(spaceId)
      .then((r) => (setNotes(r.notes), setError(null)))
      .catch((e: unknown) => setError(errorText(e)))
  }, [spaceId])
  useEffect(load, [load, refreshKey])

  const add = async (e: FormEvent) => {
    e.preventDefault()
    try {
      await spacesApi.addNote(spaceId, { body: draft })
      setDraft('')
      load()
    } catch (err) {
      toast.error(t('common.couldNotSave'), errorText(err))
    }
  }

  return (
    <div className="space-y-4">
      {canEdit && (
        <form onSubmit={(e) => void add(e)} className="space-y-2">
          <textarea value={draft} onChange={(e) => setDraft(e.target.value)} rows={3} placeholder={t('ai.spaceExtras.writeANote')} aria-label={t('ai.spaceExtras.newNote')} className={inputCls} />
          <Button type="submit" size="sm" disabled={!draft.trim()}>
            {t('ai.spaceExtras.addNote')}
          </Button>
        </form>
      )}
      {error && <ErrorNote>{error}</ErrorNote>}
      {notes === null ? (
        <Skeleton className="h-20 rounded-xl" />
      ) : notes.length === 0 ? (
        <EmptyState compact icon={<StickyNote />} title={t('ai.spaceExtras.noNotesYet')} description={t('ai.spaceExtras.saveAiAnswersOrWrite')} />
      ) : (
        <ul className="space-y-3">
          {notes.map((n) => (
            <li key={n.id} className="rounded-xl border border-border bg-surface p-3">
              {editing?.id === n.id ? (
                <div className="space-y-2">
                  <input value={editing.title} onChange={(e) => setEditing({ ...editing, title: e.target.value })} aria-label={t('common.title')} className={inputCls} />
                  <textarea value={editing.body} onChange={(e) => setEditing({ ...editing, body: e.target.value })} rows={6} aria-label={t('common.note')} className={inputCls} />
                  <div className="flex gap-2">
                    <Button
                      size="xs"
                      leftIcon={<Save />}
                      onClick={() =>
                        void spacesApi
                          .updateNote(spaceId, n.id, { title: editing.title, body: editing.body })
                          .then(() => (setEditing(null), load()))
                          .catch((e: unknown) => toast.error(t('common.couldNotSave'), errorText(e)))
                      }
                    >
                      {t('common.save')}
                    </Button>
                    <Button size="xs" variant="ghost" onClick={() => setEditing(null)}>
                      {t('common.cancel')}
                    </Button>
                  </div>
                </div>
              ) : (
                <>
                  <div className="mb-1 flex items-center gap-2">
                    <p className="min-w-0 flex-1 truncate text-sm font-semibold">{n.title}</p>
                    {n.origin === 'ai' && <Badge tone="brand">{t('ai.spaceExtras.ai')}</Badge>}
                    {canEdit && (
                      <>
                        <button type="button" aria-label={t('ai.spaceExtras.editNote')} onClick={() => setEditing({ id: n.id, title: n.title, body: n.body })} className="rounded p-1 text-muted hover:bg-surface-2">
                          <Pencil size={13} />
                        </button>
                        <button
                          type="button"
                          aria-label={t('ai.spaceExtras.deleteNote')}
                          onClick={() =>
                            window.confirm(t('ai.spaceExtras.deleteThisNote')) &&
                            void spacesApi
                              .removeNote(spaceId, n.id)
                              .then(load)
                              .catch((e: unknown) => toast.error(t('common.couldNotDelete'), errorText(e)))
                          }
                          className="rounded p-1 text-muted hover:bg-surface-2 hover:text-red-600"
                        >
                          <Trash size={13} />
                        </button>
                      </>
                    )}
                  </div>
                  <Markdown text={n.body} />
                  {n.citations.length > 0 && (
                    <p className="mt-1 text-xs text-muted">
                      {t('ai.spaceExtras.sources')} {n.citations.map((c) => `${c.document ?? 'source'} p.${c.page}`).join(' · ')}
                    </p>
                  )}
                  <p className="mt-1 text-[11px] text-muted">
                    {n.author} · {new Date(n.updated || n.created).toLocaleString()}
                  </p>
                </>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

// ---- comments ---------------------------------------------------------------------------------

export function CommentsPanel({ spaceId, canComment, isOwner }: { spaceId: string; canComment: boolean; isOwner: boolean }) {
  const t = useT()
  const [comments, setComments] = useState<SpaceComment[] | null>(null)
  const [members, setMembers] = useState<Member[]>([])
  const [body, setBody] = useState('')
  const [replyTo, setReplyTo] = useState<string | null>(null)
  const [replyBody, setReplyBody] = useState('')
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(() => {
    spacesApi
      .comments(spaceId)
      .then((r) => (setComments(r.comments), setError(null)))
      .catch((e: unknown) => setError(errorText(e)))
  }, [spaceId])
  useEffect(() => {
    load()
    spacesApi
      .members(spaceId)
      .then((m) => setMembers(m.members))
      .catch(() => undefined)
  }, [spaceId, load])

  const post = async (text: string, parent: string | null) => {
    try {
      await spacesApi.addComment(spaceId, { body: text, parent_id: parent })
      load()
      return true
    } catch (e) {
      toast.error(t('ai.spaceExtras.couldNotPost'), errorText(e))
      return false
    }
  }

  const roots = (comments ?? []).filter((c) => !c.parent_id)
  const replies = (id: string) => (comments ?? []).filter((c) => c.parent_id === id)
  const mentionable = useMemo(() => members.filter((m) => m.email).map((m) => m.email as string), [members])
  const query = /@([\w.+-]*)$/.exec(body)?.[1]
  const suggestions = query !== undefined ? mentionable.filter((e) => e.startsWith(query.toLowerCase())).slice(0, 5) : []

  const renderItem = (c: SpaceComment, child?: boolean) => (
    <div key={c.id} className={clsx('rounded-xl border border-border p-3', child ? 'ms-6 mt-2 bg-surface-2/50' : 'bg-surface', c.resolved && 'opacity-60')}>
      <div className="flex items-center gap-2 text-xs">
        <span className="font-semibold">{c.author}</span>
        <span className="text-muted">{new Date(c.created).toLocaleString()}</span>
        {c.resolved && <Badge tone="success">{t('ai.spaceExtras.resolved')}</Badge>}
        <div className="ms-auto flex gap-1">
          {!child && canComment && (
            <button type="button" onClick={() => setReplyTo(replyTo === c.id ? null : c.id)} className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-muted hover:bg-surface-2">
              <Reply size={12} aria-hidden="true" /> {t('common.reply')}
            </button>
          )}
          {!child && canComment && (
            <button type="button" onClick={() => void spacesApi.editComment(spaceId, c.id, { resolved: !c.resolved }).then(load)} className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-muted hover:bg-surface-2">
              <CircleCheck size={12} aria-hidden="true" /> {c.resolved ? t('ai.spaceExtras.reopen') : t('ai.spaceExtras.resolve')}
            </button>
          )}
          {(c.mine || isOwner) && (
            <button type="button" aria-label={t('common.deleteComment')} onClick={() => window.confirm(t('ai.spaceExtras.deleteThisComment')) && void spacesApi.removeComment(spaceId, c.id).then(load)} className="rounded px-1.5 py-0.5 text-muted hover:bg-surface-2 hover:text-red-600">
              <Trash size={12} />
            </button>
          )}
        </div>
      </div>
      <p className="mt-1 whitespace-pre-wrap text-sm">{c.body}</p>
    </div>
  )

  return (
    <div className="space-y-4">
      {canComment ? (
        <form
          onSubmit={(e) => {
            e.preventDefault()
            void post(body, null).then((ok) => ok && setBody(''))
          }}
          className="relative space-y-2"
        >
          <textarea value={body} onChange={(e) => setBody(e.target.value)} rows={3} maxLength={10000} placeholder={t('ai.spaceExtras.commentUseEmailToMention')} aria-label={t('ai.spaceExtras.newComment')} className={inputCls} />
          {suggestions.length > 0 && (
            <ul className="absolute z-10 mt-[-0.25rem] w-64 rounded-lg border border-border bg-surface p-1 shadow-lift" role="listbox" aria-label={t('ai.spaceExtras.mentionAMember')}>
              {suggestions.map((s) => (
                <li key={s}>
                  <button type="button" role="option" aria-selected="false" onClick={() => setBody(body.replace(/@[\w.+-]*$/, `@${s} `))} className="flex w-full items-center gap-2 rounded px-2 py-1 text-left text-sm hover:bg-surface-2">
                    <AtSign size={12} aria-hidden="true" /> {s}
                  </button>
                </li>
              ))}
            </ul>
          )}
          <Button type="submit" size="sm" disabled={!body.trim()}>
            {t('common.comment')}
          </Button>
        </form>
      ) : (
        <p className="text-sm text-muted">{t('ai.spaceExtras.viewersCanReadCommentsAsk')}</p>
      )}
      {error && <ErrorNote>{error}</ErrorNote>}
      {comments === null ? (
        <Skeleton className="h-16 rounded-xl" />
      ) : roots.length === 0 ? (
        <p className="text-sm text-muted">{t('ai.spaceExtras.noCommentsYet')}</p>
      ) : (
        <ul className="space-y-3">
          {roots.map((c) => (
            <li key={c.id}>
              {renderItem(c)}
              {replies(c.id).map((r) => (
                renderItem(r, true)
              ))}
              {replyTo === c.id && (
                <form
                  className="ms-6 mt-2 flex gap-2"
                  onSubmit={(e) => {
                    e.preventDefault()
                    void post(replyBody, c.id).then((ok) => ok && (setReplyBody(''), setReplyTo(null)))
                  }}
                >
                  <input autoFocus value={replyBody} onChange={(e) => setReplyBody(e.target.value)} placeholder={t('ai.spaceExtras.reply')} aria-label={t('common.reply')} className={`${inputCls} min-w-0 flex-1`} />
                  <Button type="submit" size="sm" disabled={!replyBody.trim()}>
                    {t('common.reply')}
                  </Button>
                </form>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

// ---- stats ------------------------------------------------------------------------------------

export function StatsDialog({ spaceId, open, onClose }: { spaceId: string; open: boolean; onClose: () => void }) {
  const t = useT()
  const [data, setData] = useState<Awaited<ReturnType<typeof spacesApi.stats>> | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    if (!open) return
    spacesApi
      .stats(spaceId)
      .then(setData)
      .catch((e: unknown) => setError(errorText(e)))
  }, [open, spaceId])
  return (
    <Dialog open={open} onClose={onClose} title={t('ai.spaceExtras.engagement')} size="md">
      {error && <ErrorNote>{error}</ErrorNote>}
      {!data ? (
        <Skeleton className="h-24 rounded-xl" />
      ) : (
        <div className="space-y-3">
          <div className="grid grid-cols-2 gap-3">
            <div className="rounded-xl bg-surface-2 p-3">
              <p className="text-2xl font-semibold tabular-nums">{data.totals.views}</p>
              <p className="text-xs text-muted">{t('ai.spaceExtras.views')}</p>
            </div>
            <div className="rounded-xl bg-surface-2 p-3">
              <p className="text-2xl font-semibold tabular-nums">{data.totals.questions}</p>
              <p className="text-xs text-muted">{t('ai.spaceExtras.questionsAsked')}</p>
            </div>
          </div>
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-xs text-muted">
                <th scope="col" className="py-1">{t('common.person')}</th>
                <th scope="col" className="py-1 text-right">{t('ai.spaceExtras.views')}</th>
                <th scope="col" className="py-1 text-right">{t('ai.spaceExtras.questions')}</th>
                <th scope="col" className="py-1 text-right">{t('ai.spaceExtras.lastActive')}</th>
              </tr>
            </thead>
            <tbody>
              {data.people.map((p, i) => (
                <tr key={i} className="border-t border-border">
                  <td className="py-1.5">
                    {p.name ?? t('ai.spaceExtras.unknown')} {p.is_owner && <span className="text-xs text-muted">{t('ai.spaceExtras.owner')}</span>}
                  </td>
                  <td className="py-1.5 text-right tabular-nums">{p.views}</td>
                  <td className="py-1.5 text-right tabular-nums">{p.questions}</td>
                  <td className="py-1.5 text-right text-xs text-muted">{p.last_active ? new Date(p.last_active).toLocaleDateString() : '-'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Dialog>
  )
}
