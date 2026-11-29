/**
 * /shared: everything the user has shared. A list of links (with opens, comments and review
 * progress) and, for the selected link, its settings, reviewers, activity timeline and the review
 * comments with resolve / reply / "Merge into PDF". Backend: /api/share/links.
 */
import { useCallback, useEffect, useId, useMemo, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import {
  Activity,
  BellRing,
  CircleCheck,
  Clock,
  Download,
  ExternalLink,
  Eye,
  FileText,
  GitMerge,
  Link2,
  Lock,
  LogIn,
  MessagesSquare,
  Printer,
  QrCode,
  RefreshCw,
  Reply,
  Search,
  Settings2,
  Share2,
  Trash,
  UserPlus,
  Users,
  X,
} from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, Card, Dialog, EmptyState, Segmented, Skeleton, Switch, toast } from '../../../components/ui'
import { listDocuments, openDocument, viewerPath, type LibraryDoc } from '../../../lib/libraryClient'
import { useLibraryAccess } from '../library/access'
import { CopyField, InlineCopy, QrPanel, ShareDialog } from './ShareDialog'
import {
  ACCESS_LABELS,
  AUDIENCE_LABELS,
  EVENT_LABELS,
  STATUS_LABELS,
  errorCode,
  errorMessage,
  fmtDate,
  isoToLocal,
  linkActivity,
  listLinks,
  localToIso,
  mergeComments,
  ownerComments,
  ownerReply,
  patchLink,
  remindReviewers,
  resolveComment,
  revokeLink,
  timeAgo,
  type Access,
  type Activity as ActivityData,
  type Audience,
  type ReviewComment,
  type ReviewerStatus,
  type ShareLink,
} from './shareClient'
import { useT } from '../../../lib/i18n'

const inputCls =
  'h-10 w-full rounded-lg border border-border-strong bg-surface px-3 text-sm text-fg placeholder:text-muted-2 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand-500'

const STATUS_TONE: Record<ReviewerStatus, 'neutral' | 'info' | 'brand' | 'success' | 'danger'> = {
  invited: 'neutral',
  opened: 'info',
  commented: 'brand',
  completed: 'success',
  removed: 'danger',
}

type Filter = 'active' | 'all'

export default function SharedPage() {
  const tr = useT()
  const access = useLibraryAccess()
  const [params, setParams] = useSearchParams()
  const selectedId = params.get('link')
  const [links, setLinks] = useState<ShareLink[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [filter, setFilter] = useState<Filter>('active')
  const [q, setQ] = useState('')
  const [picker, setPicker] = useState(false)

  const reload = useCallback(() => {
    setError(null)
    listLinks().then(setLinks, (e: unknown) => {
      setError(errorMessage(e))
      setLinks([])
    })
  }, [])

  useEffect(() => {
    if (access === 'ok') reload()
  }, [access, reload])

  const shown = useMemo(() => {
    const term = q.trim().toLowerCase()
    return (links ?? []).filter((l) => (filter === 'all' || l.status === 'active') && (!term || l.name.toLowerCase().includes(term) || l.invites.some((i) => i.email.includes(term))))
  }, [links, filter, q])

  const select = (id: string | null) => {
    const next = new URLSearchParams(params)
    if (id) next.set('link', id)
    else next.delete('link')
    setParams(next, { replace: true })
  }

  if (access === 'loading') return <PageSkeleton />
  if (access === 'signin') {
    return (
      <div className="mx-auto max-w-lg px-4 py-16">
        <Card>
          <EmptyState
            icon={<Share2 />}
            title={tr('share.sharedPage.signInToShareDocuments')}
            description={tr('share.sharedPage.sharedLinksReviewersAndTheir')}
            action={<Link to={`/login?next=${encodeURIComponent('/shared')}`}><Button leftIcon={<LogIn />} tabIndex={-1}>{tr('common.signIn')}</Button></Link>}
          />
        </Card>
      </div>
    )
  }

  const selected = links?.find((l) => l.id === selectedId) ?? null

  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:px-6">
      <div className="mb-6 flex flex-wrap items-end gap-3">
        <div className="min-w-0 flex-1">
          <h1 className="text-2xl font-semibold tracking-tight">{tr('common.shared')}</h1>
          <p className="mt-1 text-sm text-muted">{tr('share.sharedPage.linksYouHaveSharedWho')}</p>
        </div>
        <Button variant="secondary" leftIcon={<RefreshCw />} onClick={reload}>{tr('common.refresh')}</Button>
        <Button leftIcon={<Share2 />} onClick={() => setPicker(true)}>{tr('share.sharedPage.shareADocument')}</Button>
      </div>

      {error && <p role="alert" className="mb-4 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700 dark:bg-red-500/10 dark:text-red-300">{error}</p>}

      <div className="grid gap-6 lg:grid-cols-[minmax(0,22rem)_minmax(0,1fr)]">
        <section aria-label={tr('share.sharedPage.sharedLinks')} className={clsx(selected && 'max-lg:hidden')}>
          <div className="mb-3 flex items-center gap-2">
            <div className="relative flex-1">
              <Search size={14} className="pointer-events-none absolute start-3 top-1/2 -translate-y-1/2 text-muted" aria-hidden="true" />
              <label htmlFor="shared-q" className="sr-only">{tr('share.sharedPage.searchSharedLinks')}</label>
              <input id="shared-q" className={clsx(inputCls, 'h-9 ps-8')} placeholder={tr('share.sharedPage.searchByNameOrEmail')} value={q} onChange={(e) => setQ(e.target.value)} />
            </div>
            <Segmented<Filter> size="sm" aria-label={tr('common.filter')} value={filter} onChange={setFilter} options={[{ value: 'active', label: tr('common.active') }, { value: 'all', label: tr('common.all') }]} />
          </div>
          {links === null ? (
            <div className="space-y-2">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-24 w-full" />)}</div>
          ) : shown.length === 0 ? (
            <Card>
              <EmptyState
                compact
                icon={<Link2 />}
                title={links.length ? tr('share.sharedPage.noLinksMatch') : tr('share.sharedPage.nothingSharedYet')}
                description={links.length ? tr('share.sharedPage.tryAnotherSearchOrShow') : tr('share.sharedPage.shareAPdfToCollect')}
                action={!links.length ? <Button size="sm" leftIcon={<Share2 />} onClick={() => setPicker(true)}>{tr('share.sharedPage.shareADocument')}</Button> : undefined}
              />
            </Card>
          ) : (
            <ul className="space-y-2">
              {shown.map((l) => (
                <li key={l.id}>
                  <button
                    type="button"
                    onClick={() => select(l.id)}
                    aria-current={l.id === selectedId ? 'true' : undefined}
                    className={clsx(
                      'w-full rounded-xl border p-3 text-start transition focus-visible:outline-2 focus-visible:outline-brand-500',
                      l.id === selectedId ? 'border-brand-400 bg-brand-50/60 dark:border-brand-500/50 dark:bg-brand-500/10' : 'border-border bg-surface hover:bg-surface-2',
                    )}
                  >
                    <div className="flex items-center gap-2">
                      <FileText size={16} className="shrink-0 text-muted" aria-hidden="true" />
                      <span className="min-w-0 flex-1 truncate text-sm font-medium">{l.name}</span>
                      <LinkStatus link={l} />
                    </div>
                    <p className="mt-1 text-xs text-muted">{ACCESS_LABELS[l.access]} · {l.invites.length ? tr('share.sharedPage.lengthInvited', { length: l.invites.length }) : AUDIENCE_LABELS[l.audience]}</p>
                    <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted">
                      <span className="inline-flex items-center gap-1"><Eye size={12} aria-hidden="true" /> {l.stats.opens}</span>
                      <span className="inline-flex items-center gap-1"><MessagesSquare size={12} aria-hidden="true" /> {l.stats.comments}</span>
                      {l.access !== 'view' && (l.invites.length > 0 || l.stats.reviewers > 0) && (
                        <span className="inline-flex items-center gap-1"><CircleCheck size={12} aria-hidden="true" /> {l.stats.completed}/{Math.max(l.invites.length, l.stats.reviewers)}</span>
                      )}
                      {l.due_date && <span className="inline-flex items-center gap-1"><Clock size={12} aria-hidden="true" /> {fmtDate(l.due_date)}</span>}
                      <span className="ms-auto">{timeAgo(l.stats.last_activity ?? l.created)}</span>
                    </div>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section aria-label={tr('share.sharedPage.linkDetails')} className={clsx(!selected && 'max-lg:hidden')}>
          {selected ? (
            <LinkDetail key={selected.id} link={selected} onBack={() => select(null)} onChanged={(l) => setLinks((xs) => (xs ?? []).map((x) => (x.id === l.id ? l : x)))} onReload={reload} />
          ) : (
            <Card className="h-full">
              <EmptyState icon={<Activity />} title={tr('share.sharedPage.selectASharedLink')} description={tr('share.sharedPage.seeWhoOpenedItRead')} />
            </Card>
          )}
        </section>
      </div>

      {picker && <DocPicker onClose={() => setPicker(false)} onShared={(l) => { reload(); select(l.id) }} />}
    </div>
  )
}

function PageSkeleton() {
  return (
    <div className="mx-auto max-w-7xl space-y-4 px-4 py-8">
      <Skeleton className="h-8 w-40" />
      <div className="grid gap-6 lg:grid-cols-[22rem_1fr]">
        <Skeleton className="h-72 w-full" />
        <Skeleton className="h-72 w-full" />
      </div>
    </div>
  )
}

function LinkStatus({ link }: { link: ShareLink }) {
  const tr = useT()
  if (link.status === 'revoked') return <Badge tone="danger">{tr('share.sharedPage.revoked')}</Badge>
  if (link.status === 'expired') return <Badge tone="warning">{tr('common.expired')}</Badge>
  if (link.has_password) return <Badge tone="info"><Lock size={10} aria-hidden="true" /> {tr('common.active')}</Badge>
  return <Badge tone="success" dot>{tr('common.active')}</Badge>
}

// ---- detail ----------------------------------------------------------------------------------------

type Tab = 'reviewers' | 'comments' | 'activity' | 'settings'

function LinkDetail({ link, onBack, onChanged, onReload }: { link: ShareLink; onBack: () => void; onChanged: (l: ShareLink) => void; onReload: () => void }) {
  const tr = useT()
  const navigate = useNavigate()
  const [tab, setTab] = useState<Tab>(link.access === 'view' ? 'activity' : 'comments')
  const [data, setData] = useState<ActivityData | null>(null)
  const [comments, setComments] = useState<ReviewComment[] | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [qr, setQr] = useState(false)
  const active = link.status === 'active'

  const load = useCallback(() => {
    setErr(null)
    linkActivity(link.id).then(
      (a) => {
        setData(a)
        onChanged(a.link)
      },
      (e: unknown) => setErr(errorMessage(e)),
    )
    ownerComments(link.id).then((c) => setComments(c.comments), () => setComments([]))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [link.id])

  useEffect(() => {
    load()
    const t = window.setInterval(() => document.visibilityState === 'visible' && load(), 30_000)
    return () => window.clearInterval(t)
  }, [load])

  const pendingMerge = (comments ?? []).filter((c) => c.merged_version == null).length

  const merge = async () => {
    setBusy('merge')
    try {
      const r = await mergeComments(link.id)
      toast.success(tr('share.sharedPage.mergedMergedCommentValue', { merged: r.merged, value: r.merged === 1 ? '' : 's' }), tr('share.sharedPage.savedAsVersionVersionOf', { version: r.version, name: r.document.name }))
      load()
    } catch (e) {
      toast.error(tr('share.sharedPage.couldNotMergeComments'), errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  const openInViewer = async () => {
    setBusy('open')
    try {
      const f = await openDocument(link.doc_id)
      navigate(viewerPath(f, link.doc_id))
    } catch (e) {
      toast.error(tr('share.sharedPage.couldNotOpenTheDocument'), errorMessage(e))
      setBusy(null)
    }
  }

  return (
    <Card padding="none" className="overflow-hidden">
      <div className="border-b border-border p-4 sm:p-5">
        <div className="flex flex-wrap items-start gap-3">
          <button type="button" onClick={onBack} className="rounded-md p-1 text-muted hover:bg-surface-2 lg:hidden" aria-label={tr('share.sharedPage.backToTheList')}><X size={16} /></button>
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="truncate text-lg font-semibold">{link.name}</h2>
              <LinkStatus link={link} />
            </div>
            <p className="mt-0.5 text-sm text-muted">
              {tr('share.sharedPage.valueValue2SharedDate', { value: ACCESS_LABELS[link.access], value2: AUDIENCE_LABELS[link.audience], date: fmtDate(link.created) })}
              {link.expires_at ? tr('share.sharedPage.expiresDate', { date: fmtDate(link.expires_at, true) }) : ''}
              {link.due_date ? tr('share.sharedPage.reviewDueDate', { date: fmtDate(link.due_date, true) }) : ''}
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" leftIcon={<ExternalLink />} loading={busy === 'open'} disabled={!link.document || !!link.document.trashed_at} onClick={() => void openInViewer()}>{tr('common.open')}</Button>
            {link.access !== 'view' && (
              <Button size="sm" leftIcon={<GitMerge />} loading={busy === 'merge'} disabled={!pendingMerge || !link.document} onClick={() => void merge()}>
                {tr('share.sharedPage.mergeValueIntoPdf', { value: pendingMerge ? `${pendingMerge} ` : '' })}
              </Button>
            )}
          </div>
        </div>
        {active && (
          <div className="mt-4 grid gap-3 sm:grid-cols-[1fr_auto]">
            <CopyField value={link.url} />
            <Button variant="ghost" leftIcon={<QrCode />} onClick={() => setQr((x) => !x)} aria-expanded={qr}>{tr('share.sharedPage.qr')}</Button>
          </div>
        )}
        {qr && active && <div className="mt-3"><QrPanel linkId={link.id} /></div>}
        <dl className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
          {[
            ['Opens', link.stats.opens, Eye],
            ['Comments', link.stats.comments, MessagesSquare],
            ['Downloads', link.stats.downloads, Download],
            ['Completed', `${link.stats.completed}/${Math.max(link.invites.length, link.stats.reviewers)}`, CircleCheck],
          ].map(([label, value, Icon]) => {
            const I = Icon as typeof Eye
            return (
              <div key={label as string} className="rounded-xl border border-border bg-surface-2/50 px-3 py-2">
                <dt className="flex items-center gap-1 text-xs text-muted"><I size={12} aria-hidden="true" /> {label as string}</dt>
                <dd className="mt-0.5 text-lg font-semibold tabular-nums">{value as string | number}</dd>
              </div>
            )
          })}
        </dl>
      </div>

      <div className="border-b border-border px-4 py-2 sm:px-5">
        <Segmented<Tab>
          size="sm"
          aria-label={tr('common.section')}
          value={tab}
          onChange={setTab}
          options={[
            ...(link.access !== 'view' ? [{ value: 'comments' as Tab, label: tr('share.sharedPage.commentsValue', { value: comments ? ` (${comments.length})` : '' }) }] : []),
            { value: 'reviewers', label: tr('share.sharedPage.people') },
            { value: 'activity', label: tr('share.sharedPage.activity') },
            { value: 'settings', label: tr('common.settings') },
          ]}
        />
      </div>
      <div className="p-4 sm:p-5">
        {err && <p role="alert" className="mb-3 text-sm text-red-600 dark:text-red-400">{err}</p>}
        {tab === 'comments' && <CommentsPanel link={link} comments={comments} onChanged={(c) => setComments((xs) => (xs ?? []).map((x) => (x.id === c.id ? c : x)).concat((xs ?? []).some((x) => x.id === c.id) ? [] : [c]))} />}
        {tab === 'reviewers' && <PeoplePanel link={link} data={data} onChanged={load} />}
        {tab === 'activity' && <Timeline data={data} />}
        {tab === 'settings' && <SettingsPanel link={link} onSaved={(l) => { onChanged(l); load() }} onRevoked={() => { onReload() }} />}
      </div>
    </Card>
  )
}

function CommentsPanel({ link, comments, onChanged }: { link: ShareLink; comments: ReviewComment[] | null; onChanged: (c: ReviewComment) => void }) {
  const tr = useT()
  const [show, setShow] = useState<'open' | 'all'>('open')
  if (comments === null) return <Skeleton className="h-32 w-full" />
  const roots = comments.filter((c) => !c.parent_id && (show === 'all' || !c.resolved)).sort((a, b) => a.page - b.page || a.created.localeCompare(b.created))
  const replies = (id: string) => comments.filter((c) => c.parent_id === id)
  return (
    <div>
      <div className="mb-3 flex items-center gap-2">
        <Segmented<'open' | 'all'> size="sm" aria-label={tr('common.show')} value={show} onChange={setShow} options={[{ value: 'open', label: tr('common.open') }, { value: 'all', label: tr('common.all') }]} />
        <a href={link.url} target="_blank" rel="noopener noreferrer" className="ms-auto text-xs text-brand-600 hover:underline dark:text-brand-300">{tr('share.sharedPage.openTheReviewPage')}</a>
      </div>
      {roots.length === 0 ? (
        <EmptyState compact icon={<MessagesSquare />} title={comments.length ? tr('share.sharedPage.everythingIsResolved') : tr('share.sharedPage.noCommentsYet')} description={comments.length ? tr('share.sharedPage.switchToAllToSee') : tr('share.sharedPage.commentsFromReviewersAppearHere')} />
      ) : (
        <ul className="divide-y divide-border rounded-xl border border-border">
          {roots.map((c) => (
            <OwnerThread key={c.id} link={link} c={c} replies={replies(c.id)} onChanged={onChanged} />
          ))}
        </ul>
      )}
    </div>
  )
}

function OwnerThread({ link, c, replies, onChanged }: { link: ShareLink; c: ReviewComment; replies: ReviewComment[]; onChanged: (c: ReviewComment) => void }) {
  const tr = useT()
  const [reply, setReply] = useState('')
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const id = useId()
  return (
    <li className={clsx('p-3', c.resolved && 'opacity-70')}>
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
        <span className="size-2.5 rounded-full ring-1 ring-black/10" style={{ background: c.color }} aria-hidden="true" />
        <span className="font-medium text-fg">{c.author}</span>
        {c.email && <span>{c.email}</span>}
        {!c.is_owner && c.verified === false && (
          <Badge tone="warning" title={tr('share.sharedPage.theEmailWasTypedBy')}>
            {tr('share.sharedPage.unverified')}
          </Badge>
        )}
        <span>· p. {c.page} · {c.type}</span>
        <time dateTime={c.created} title={fmtDate(c.created, true)}>· {timeAgo(c.created)}</time>
        {c.merged_version != null && <Badge tone="info">{tr('share.sharedPage.inVMergedVersion', { merged_version: c.merged_version })}</Badge>}
        <Button
          size="xs"
          variant={c.resolved ? 'ghost' : 'secondary'}
          className="ms-auto"
          leftIcon={<CircleCheck />}
          onClick={async () => {
            try {
              onChanged(await resolveComment(link.id, c.id, !c.resolved))
            } catch (e) {
              toast.error(tr('common.couldNotUpdate'), errorMessage(e))
            }
          }}
        >
          {c.resolved ? tr('share.sharedPage.reopen') : tr('share.sharedPage.resolve')}
        </Button>
      </div>
      {c.geometry.text && <p className="mt-1 border-s-2 border-border ps-2 text-xs italic text-muted">“{c.geometry.text}”</p>}
      {c.contents && <p className="mt-1 whitespace-pre-wrap break-words text-sm">{c.contents}</p>}
      {replies.length > 0 && (
        <ul className="mt-2 space-y-1.5 border-s-2 border-border ps-3">
          {replies.map((r) => (
            <li key={r.id} className="text-sm">
              <span className="font-medium">{r.author}</span> {r.is_owner && <Badge tone="brand">{tr('share.sharedPage.you')}</Badge>} <span className="text-xs text-muted">{timeAgo(r.created)}</span>
              <p className="whitespace-pre-wrap break-words">{r.contents}</p>
            </li>
          ))}
        </ul>
      )}
      {link.status === 'active' &&
        (open ? (
          <form
            className="mt-2 flex gap-2"
            onSubmit={async (e) => {
              e.preventDefault()
              if (!reply.trim()) return
              setBusy(true)
              try {
                onChanged(await ownerReply(link.id, c.id, reply.trim()))
                setReply('')
                setOpen(false)
              } catch (x) {
                toast.error(tr('share.sharedPage.couldNotReply'), errorMessage(x))
              } finally {
                setBusy(false)
              }
            }}
          >
            <label htmlFor={id} className="sr-only">{tr('common.reply')}</label>
            <input id={id} autoFocus className={clsx(inputCls, 'h-8')} value={reply} onChange={(e) => setReply(e.target.value)} placeholder={tr('share.sharedPage.replyToTheReviewer')} maxLength={10000} />
            <Button size="sm" type="submit" loading={busy} disabled={!reply.trim()}>{tr('common.send')}</Button>
          </form>
        ) : (
          <button type="button" className="mt-2 inline-flex items-center gap-1 text-xs text-muted hover:text-fg" onClick={() => setOpen(true)}><Reply size={12} aria-hidden="true" /> {tr('common.reply')}</button>
        ))}
    </li>
  )
}

function PeoplePanel({ link, data, onChanged }: { link: ShareLink; data: ActivityData | null; onChanged: () => void }) {
  const tr = useT()
  const [busy, setBusy] = useState<string | null>(null)
  const [add, setAdd] = useState('')
  const id = useId()
  if (!data) return <Skeleton className="h-32 w-full" />
  const pending = data.reviewers.filter((r) => r.invited && r.status !== 'completed').length
  const inviteUrl = (inviteId: string | null) => link.invites.find((i) => i.id === inviteId)?.url
  return (
    <div className="space-y-4">
      {data.reviewers.length === 0 ? (
        <EmptyState compact icon={<Users />} title={tr('share.sharedPage.nobodyYet')} description={tr('share.sharedPage.invitePeopleByEmailTo')} />
      ) : (
        <div className="overflow-x-auto rounded-xl border border-border">
          <table className="w-full text-sm">
            <thead className="bg-surface-2/60 text-xs text-muted">
              <tr>
                <th scope="col" className="px-3 py-2 text-start font-medium">{tr('common.person')}</th>
                <th scope="col" className="px-3 py-2 text-start font-medium">{tr('common.status')}</th>
                <th scope="col" className="px-3 py-2 text-start font-medium">{tr('common.comments')}</th>
                <th scope="col" className="px-3 py-2 text-start font-medium">{tr('share.sharedPage.lastSeen')}</th>
                <th scope="col" className="px-3 py-2"><span className="sr-only">{tr('common.actions')}</span></th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {data.reviewers.map((r) => (
                <tr key={r.invite_id ?? r.reviewer_ids[0] ?? r.email}>
                  <td className="px-3 py-2">
                    <div className="flex flex-wrap items-center gap-1.5 font-medium">
                      {r.name ?? r.email}
                      {!r.verified && (
                        <Badge tone="warning" title={tr('share.sharedPage.thisPersonTypedThisEmail')}>
                          {tr('share.sharedPage.unverified')}
                        </Badge>
                      )}
                    </div>
                    {r.name && <div className="text-xs text-muted">{r.email}</div>}
                  </td>
                  <td className="px-3 py-2"><Badge tone={STATUS_TONE[r.status]}>{STATUS_LABELS[r.status]}</Badge></td>
                  <td className="px-3 py-2 tabular-nums">{r.comments}</td>
                  <td className="px-3 py-2 text-xs text-muted">{timeAgo(r.last_seen ?? r.first_opened_at) || '—'}</td>
                  <td className="px-3 py-2 text-end">
                    <div className="flex justify-end gap-1">
                      {r.invite_id && inviteUrl(r.invite_id) && <InlineCopy value={inviteUrl(r.invite_id)!} label={tr('common.link')} />}
                      {r.invited && link.status === 'active' && (
                        <Button
                          size="xs"
                          variant="ghost"
                          aria-label={tr('share.sharedPage.removeEmail', { email: r.email })}
                          loading={busy === r.email}
                          onClick={async () => {
                            if (!window.confirm(tr('share.sharedPage.removeEmailTheirPersonalLink', { email: r.email }))) return
                            setBusy(r.email)
                            try {
                              await patchLink(link.id, { remove_invitees: [r.email] })
                              onChanged()
                            } catch (e) {
                              toast.error(tr('common.couldNotRemove'), errorMessage(e))
                            } finally {
                              setBusy(null)
                            }
                          }}
                        >
                          <X />
                        </Button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {link.status === 'active' && (
        <div className="flex flex-wrap items-end gap-2">
          <form
            className="flex min-w-0 flex-1 gap-2"
            onSubmit={async (e) => {
              e.preventDefault()
              const emails = add.split(/[\s,;]+/).filter(Boolean)
              if (!emails.length) return
              setBusy('add')
              try {
                const l = await patchLink(link.id, { add_invitees: emails })
                const undelivered = (l.invitations ?? []).filter((i) => !i.delivered)
                toast.success(tr('share.sharedPage.invitedLengthValue', { length: emails.length, value: emails.length === 1 ? 'person' : 'people' }), undelivered.length ? tr('share.sharedPage.emailIsNotConfiguredCopy') : undefined)
                setAdd('')
                onChanged()
              } catch (x) {
                toast.error(tr('share.sharedPage.couldNotInvite'), errorMessage(x))
              } finally {
                setBusy(null)
              }
            }}
          >
            <label htmlFor={id} className="sr-only">{tr('share.sharedPage.inviteByEmail')}</label>
            <input id={id} className={clsx(inputCls, 'h-9')} inputMode="email" placeholder={tr('share.sharedPage.inviteMorePeopleNameExample')} value={add} onChange={(e) => setAdd(e.target.value)} />
            <Button size="sm" type="submit" variant="secondary" leftIcon={<UserPlus />} loading={busy === 'add'} disabled={!add.trim()}>{tr('share.sharedPage.invite')}</Button>
          </form>
          {pending > 0 && (
            <Button
              size="sm"
              leftIcon={<BellRing />}
              loading={busy === 'remind'}
              onClick={async () => {
                setBusy('remind')
                try {
                  const r = await remindReviewers(link.id)
                  if (r.sent) toast.success(tr('share.sharedPage.reminderSentToSentValue', { sent: r.sent, value: r.sent === 1 ? 'person' : 'people' }), r.email_enabled ? undefined : tr('share.sharedPage.emailIsNotConfiguredOn'))
                  else toast.info(tr('share.sharedPage.nobodyToRemindRightNow'), tr('share.sharedPage.remindersCanBeSentAgain'))
                  onChanged()
                } catch (e) {
                  toast.error(tr('share.sharedPage.couldNotSendReminders'), errorMessage(e))
                } finally {
                  setBusy(null)
                }
              }}
            >
              {tr('share.sharedPage.remindPending', { pending })}
            </Button>
          )}
        </div>
      )}
    </div>
  )
}

const EVENT_ICONS: Record<string, typeof Eye> = {
  opened: Eye,
  downloaded: Download,
  printed: Printer,
  commented: MessagesSquare,
  completed: CircleCheck,
  merged: GitMerge,
  shared: Share2,
  reminded: BellRing,
  revoked: Trash,
  locked: Lock,
}

function Timeline({ data }: { data: ActivityData | null }) {
  const tr = useT()
  if (!data) return <Skeleton className="h-32 w-full" />
  if (!data.events.length) return <EmptyState compact icon={<Activity />} title={tr('share.sharedPage.noActivityYet')} />
  return (
    <ol className="relative space-y-4 border-s border-border ps-5">
      {data.events.map((e) => {
        const Icon = EVENT_ICONS[e.kind] ?? Activity
        const who = e.actor || e.email || 'Someone'
        let extra = ''
        if (e.kind === 'commented') extra = e.data.reply ? ' (reply)' : typeof e.data.page === 'number' ? ` on page ${e.data.page}` : ''
        if (e.kind === 'merged') extra = ` (${String(e.data.comments ?? 0)} comments, version ${String(e.data.version ?? '')})`
        if (e.kind === 'completed') extra = ` with ${String(e.data.comments ?? 0)} comment(s)`
        return (
          <li key={e.id} className="relative">
            <span className="absolute -start-[1.95rem] top-0.5 grid size-6 place-items-center rounded-full border border-border bg-surface text-muted"><Icon size={12} aria-hidden="true" /></span>
            <p className="text-sm"><span className="font-medium">{who}</span> <span className="text-muted">{(EVENT_LABELS[e.kind] ?? e.kind).toLowerCase()}{extra}</span></p>
            <time className="text-xs text-muted" dateTime={e.created} title={fmtDate(e.created, true)}>{fmtDate(e.created, true)}</time>
          </li>
        )
      })}
    </ol>
  )
}

function SettingsPanel({ link, onSaved, onRevoked }: { link: ShareLink; onSaved: (l: ShareLink) => void; onRevoked: () => void }) {
  const tr = useT()
  const ids = useId()
  const [access, setAccess] = useState<Access>(link.access)
  const [audience, setAudience] = useState<Audience>(link.audience)
  const [allowDownload, setAllowDownload] = useState(link.allow_download)
  const [allowPrint, setAllowPrint] = useState(link.allow_print)
  const [expires, setExpires] = useState(isoToLocal(link.expires_at))
  const [due, setDue] = useState(isoToLocal(link.due_date))
  const [notify, setNotify] = useState(link.notify_on_activity)
  const [pwMode, setPwMode] = useState<'keep' | 'set' | 'remove'>('keep')
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const disabled = link.status === 'revoked'

  const save = async () => {
    setErr(null)
    if (pwMode === 'set' && password.length < 4) {
      setErr(tr('share.sharedPage.useAPasswordOfAt'))
      return
    }
    setBusy('save')
    try {
      const body: Parameters<typeof patchLink>[1] = {
        access,
        audience,
        allow_download: allowDownload,
        allow_print: allowPrint,
        expires_at: localToIso(expires),
        due_date: localToIso(due),
        notify_on_activity: notify,
      }
      if (pwMode === 'set') body.password = password
      if (pwMode === 'remove') body.password = null
      const l = await patchLink(link.id, body)
      toast.success(tr('share.sharedPage.sharingSettingsSaved'))
      setPwMode('keep')
      setPassword('')
      onSaved(l)
    } catch (e) {
      setErr(errorCode(e) === 'invalid_date' ? tr('share.sharedPage.theExpiryDateMustBe') : errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault()
        void save()
      }}
    >
      <fieldset disabled={disabled} className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label className="mb-1 block text-xs font-medium text-muted" htmlFor={`${ids}-a`}>{tr('share.sharedPage.access')}</label>
            <select id={`${ids}-a`} className={inputCls} value={access} onChange={(e) => setAccess(e.target.value as Access)}>
              {(Object.keys(ACCESS_LABELS) as Access[]).map((a) => <option key={a} value={a}>{ACCESS_LABELS[a]}</option>)}
            </select>
          </div>
          <div>
            <label className="mb-1 block text-xs font-medium text-muted" htmlFor={`${ids}-w`}>{tr('share.sharedPage.whoCanOpenIt')}</label>
            <select id={`${ids}-w`} className={inputCls} value={audience} onChange={(e) => setAudience(e.target.value as Audience)}>
              {(Object.keys(AUDIENCE_LABELS) as Audience[]).map((a) => <option key={a} value={a}>{AUDIENCE_LABELS[a]}</option>)}
            </select>
          </div>
          <div>
            <label className="mb-1 block text-xs font-medium text-muted" htmlFor={`${ids}-e`}>{tr('common.expires')}</label>
            <input id={`${ids}-e`} type="datetime-local" className={inputCls} value={expires} onChange={(e) => setExpires(e.target.value)} />
          </div>
          <div>
            <label className="mb-1 block text-xs font-medium text-muted" htmlFor={`${ids}-d`}>{tr('share.sharedPage.reviewDeadline')}</label>
            <input id={`${ids}-d`} type="datetime-local" className={inputCls} value={due} onChange={(e) => setDue(e.target.value)} />
          </div>
        </div>
        <div className="grid gap-3 rounded-xl border border-border bg-surface-2/50 p-3 sm:grid-cols-3">
          <Switch size="sm" checked={allowDownload} onChange={setAllowDownload} label={tr('common.allowDownload')} />
          <Switch size="sm" checked={allowPrint} onChange={setAllowPrint} label={tr('common.allowPrinting')} />
          <Switch size="sm" checked={notify} onChange={setNotify} label={tr('share.sharedPage.emailMeAboutActivity')} />
        </div>
        <div>
          <span className="mb-1 block text-xs font-medium text-muted" id={`${ids}-p`}>{tr('common.password')} {link.has_password ? tr('share.sharedPage.currentlySet') : '(none)'}</span>
          <Segmented<'keep' | 'set' | 'remove'>
            size="sm"
            aria-labelledby={`${ids}-p`}
            value={pwMode}
            onChange={setPwMode}
            options={[
              { value: 'keep', label: tr('share.sharedPage.keep') },
              { value: 'set', label: link.has_password ? tr('common.change') : tr('share.sharedPage.set') },
              ...(link.has_password ? [{ value: 'remove' as const, label: tr('common.remove') }] : []),
            ]}
          />
          {pwMode === 'set' && (
            <input aria-label={tr('common.newPassword')} type="password" autoComplete="new-password" className={clsx(inputCls, 'mt-2 sm:w-1/2')} value={password} onChange={(e) => setPassword(e.target.value)} minLength={4} maxLength={128} />
          )}
          {pwMode !== 'keep' && <p className="mt-1 text-xs text-muted">{tr('share.sharedPage.peopleWhoAlreadyUnlockedThe')}</p>}
        </div>
      </fieldset>
      {err && <p role="alert" className="text-sm text-red-600 dark:text-red-400">{err}</p>}
      <div className="flex flex-wrap items-center gap-2 border-t border-border pt-4">
        {!disabled && (
          <Button
            variant="ghost"
            className="text-red-600 dark:text-red-400"
            leftIcon={<Trash />}
            loading={busy === 'revoke'}
            onClick={async () => {
              if (!window.confirm(tr('share.sharedPage.stopSharingEveryoneWithThis'))) return
              setBusy('revoke')
              try {
                await revokeLink(link.id)
                toast.success(tr('share.sharedPage.sharingStopped'))
                onRevoked()
              } catch (e) {
                toast.error(tr('common.couldNotRevoke'), errorMessage(e))
              } finally {
                setBusy(null)
              }
            }}
          >
            {tr('common.stopSharing')}
          </Button>
        )}
        <Button type="submit" className="ms-auto" leftIcon={<Settings2 />} loading={busy === 'save'} disabled={disabled}>{tr('share.sharedPage.saveSettings')}</Button>
      </div>
    </form>
  )
}

// ---- document picker -------------------------------------------------------------------------------

function DocPicker({ onClose, onShared }: { onClose: () => void; onShared: (l: ShareLink) => void }) {
  const tr = useT()
  const [q, setQ] = useState('')
  const [docs, setDocs] = useState<LibraryDoc[] | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [doc, setDoc] = useState<LibraryDoc | null>(null)

  useEffect(() => {
    let alive = true
    const t = window.setTimeout(() => {
      listDocuments({ q: q.trim() || undefined, sort: 'updated', order: 'desc', pageSize: 30 }).then(
        (p) => alive && setDocs(p.items.filter((d) => d.is_pdf)),
        (e: unknown) => alive && setErr(errorMessage(e)),
      )
    }, 200)
    return () => {
      alive = false
      window.clearTimeout(t)
    }
  }, [q])

  if (doc) return <ShareDialog docId={doc.id} name={doc.name} onClose={onClose} onCreated={onShared} />
  return (
    <Dialog open onClose={onClose} title={tr('share.sharedPage.shareADocument')} description={tr('share.sharedPage.pickAPdfFromYour')} size="md">
      <div className="px-5 py-4">
        <label htmlFor="pick-q" className="sr-only">{tr('share.sharedPage.searchYourLibrary')}</label>
        <input id="pick-q" data-autofocus className={inputCls} placeholder={tr('share.sharedPage.searchYourLibrary')} value={q} onChange={(e) => setQ(e.target.value)} />
        <div className="mt-3 max-h-80 overflow-y-auto">
          {err ? (
            <p className="text-sm text-red-600 dark:text-red-400">{err}</p>
          ) : docs === null ? (
            <div className="space-y-2">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-10 w-full" />)}</div>
          ) : docs.length === 0 ? (
            <EmptyState compact icon={<FileText />} title={tr('share.sharedPage.noPdfsFound')} description={<>{tr('share.sharedPage.addDocumentsInThe')} <Link className="text-brand-600 hover:underline dark:text-brand-300" to="/library">{tr('share.sharedPage.library')}</Link> {tr('share.sharedPage.first')}</>} />
          ) : (
            <ul className="divide-y divide-border">
              {docs.map((d) => (
                <li key={d.id}>
                  <button type="button" onClick={() => setDoc(d)} className="flex w-full items-center gap-3 rounded-lg px-2 py-2 text-start hover:bg-surface-2 focus-visible:outline-2 focus-visible:outline-brand-500">
                    <FileText size={16} className="shrink-0 text-muted" aria-hidden="true" />
                    <span className="min-w-0 flex-1 truncate text-sm">{d.name}</span>
                    <span className="text-xs text-muted">{d.page_count ? `${d.page_count} p.` : ''} · {timeAgo(d.updated)}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </Dialog>
  )
}
