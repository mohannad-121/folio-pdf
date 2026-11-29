/**
 * Comments panel (Acrobat's Comment pane) backed by /api/comments: threads grouped by page (or
 * author / type / date), replies, review states, checkmarks, groups, filters, read state, XFDF
 * import / export and comment summaries. Every change saves a new version of the PDF on the server
 * (see docSwap.ts); the list updates optimistically and is re-read from the new version.
 */
import clsx from 'clsx'
import {
  ArrowUpRight,
  Check,
  CheckCheck,
  Circle,
  Cloud,
  Download,
  Ellipsis,
  Eraser,
  FileDown,
  FileText,
  FileUp,
  Group,
  Highlighter,
  Link2,
  ListFilter,
  MailOpen,
  MessageSquare,
  MessageSquareQuote,
  Minus,
  Paperclip,
  Pen,
  Pencil,
  Pentagon,
  Replace,
  Reply,
  Search,
  Spline,
  Square,
  Stamp,
  StickyNote,
  Strikethrough,
  TextCursorInput,
  Trash2,
  Type,
  Underline,
  Ungroup,
  UserRound,
  Volume2,
  WrapText,
  X,
} from 'lucide-react'
import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { downloadUrl, uploadFiles } from '../../lib/api'
import { useT } from '../../lib/i18n'
import {
  commentApi,
  EMPTY_FILTER,
  fetchComments,
  filterActive,
  findComment,
  formatWhen,
  groupKey,
  isOwn,
  isUnread,
  mapComment,
  markSeen,
  matchesFilter,
  REVIEW_STATES,
  reviewerName,
  rootsOf,
  setReviewerName,
  sortComments,
  type CommentFilter,
  type CommentSort,
  typeLabel,
} from '../comments'
import { blockedByPendingEdits, errorText, openOutput, runServerChange } from '../docSwap'
import { opBounds, opColor, opLabel, opSummary } from '../ops'
import { openExternal } from '../openExternal'
import { docStore, useViewer, type CommentsState } from '../store'
import type { CommentItem, ReviewState } from '../types'
import { PopoverButton } from './Popover'
import { BusyBar, DirtyNotice, PanelEmpty, PanelError, PanelLoading, PanelTitle, Section, useConfirm } from './panelUi'
import { iconBtn, menuRow } from './panelStyles'
import { inputCls } from './ui'

const TYPE_ICONS: Record<string, ReactNode> = {
  note: <StickyNote size={14} />,
  reply: <Reply size={14} />,
  callout: <MessageSquareQuote size={14} />,
  'text-box': <Type size={14} />,
  typewriter: <Type size={14} />,
  highlight: <Highlighter size={14} />,
  underline: <Underline size={14} />,
  strikeout: <Strikethrough size={14} />,
  'delete-text': <Strikethrough size={14} />,
  squiggly: <WrapText size={14} />,
  'insert-text': <TextCursorInput size={14} />,
  'replace-text': <Replace size={14} />,
  rectangle: <Square size={14} />,
  ellipse: <Circle size={14} />,
  cloud: <Cloud size={14} />,
  polygon: <Pentagon size={14} />,
  polyline: <Spline size={14} />,
  line: <Minus size={14} />,
  arrow: <ArrowUpRight size={14} />,
  ink: <Pen size={14} />,
  stamp: <Stamp size={14} />,
  file: <Paperclip size={14} />,
  sound: <Volume2 size={14} />,
  redact: <Eraser size={14} />,
}


const STATE_STYLE: Record<ReviewState, string> = {
  None: '',
  Accepted: 'bg-emerald-100 text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-200',
  Rejected: 'bg-red-100 text-red-800 dark:bg-red-900/40 dark:text-red-200',
  Cancelled: 'bg-neutral-200 text-neutral-700 dark:bg-neutral-700 dark:text-neutral-200',
  Completed: 'bg-sky-100 text-sky-800 dark:bg-sky-900/40 dark:text-sky-200',
}

let tempXref = 0
/** Placeholder xref of an optimistic reply until the server's list replaces it. */
function nextTempXref(): number {
  tempXref -= 1
  return tempXref
}

export default function CommentsPanel() {
  const t = useT()
  const fileId = useViewer((s) => s.fileId)
  const password = useViewer((s) => s.password)
  const comments = useViewer((s) => s.comments)
  const selection = useViewer((s) => s.selection)
  const ops = useViewer((s) => s.ops)
  const labels = useViewer((s) => s.pageLabels)
  const [filter, setFilter] = useState<CommentFilter>(EMPTY_FILTER)
  const [showFilters, setShowFilters] = useState(false)
  const [sort, setSort] = useState<CommentSort>('page')
  const [active, setActive] = useState<number | null>(null)
  const [picked, setPicked] = useState<Set<number>>(new Set())
  const [seenTick, setSeenTick] = useState(0)
  const [me, setMe] = useState(reviewerName)
  const importRef = useRef<HTMLInputElement>(null)
  const listRef = useRef<HTMLDivElement>(null)
  const [confirmNode, ask] = useConfirm()

  // Load (or re-load after a change produced a new version).
  const load = useCallback(() => {
    const id = useViewer.getState().fileId
    const store = id ? docStore(id) : undefined
    if (!id || !store) return
    store.getState().setComments({ status: 'loading', requested: id, error: null })
    // The answer goes to the store it was asked for (not whichever tab is active by then). When
    // that store moved to a newer version meanwhile (a server change), the answer is stale: drop
    // it and go back to 'idle' so the list is fetched again for the new version.
    const settle = (patch: Partial<CommentsState>) => {
      const st = store.getState()
      if (st.comments.requested !== id) return
      if (st.fileId === id) st.setComments({ ...patch, fileId: id, requested: null })
      else st.setComments({ status: 'idle', requested: null })
    }
    fetchComments(id, store.getState().password)
      .then((r) => settle({ status: 'ready', items: r.comments, error: null }))
      .catch((e) => settle({ status: 'error', error: errorText(e) }))
  }, [])
  useEffect(() => {
    if (fileId && comments.fileId !== fileId && !(comments.status === 'loading' && comments.requested === fileId)) load()
  }, [fileId, comments.fileId, comments.status, comments.requested, load, password])

  // Clicking an annotation on the page opens its thread here.
  useEffect(() => {
    if (selection?.kind !== 'annot') return
    const c = findComment(comments.items, selection.xref)
    if (!c) return
    setActive(c.in_reply_to != null && c.group == null ? c.in_reply_to : c.xref)
    requestAnimationFrame(() => listRef.current?.querySelector(`[data-comment="${c.xref}"]`)?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }))
  }, [selection, comments.items])

  const roots = useMemo(() => rootsOf(comments.items), [comments.items])
  const authors = useMemo(() => Array.from(new Set(roots.map((c) => c.author).filter(Boolean))).sort(), [roots])
  const types = useMemo(() => Array.from(new Set(roots.map((c) => c.type))).sort(), [roots])
  // seenTick: read state lives in localStorage; bumping it re-evaluates unread dots.
  const visible = useMemo(() => {
    void seenTick
    return sortComments(
      roots.filter((c) => matchesFilter(c, filter)),
      sort,
    )
  }, [roots, filter, sort, seenTick])
  const unreadCount = useMemo(() => {
    void seenTick
    return roots.filter(isUnread).length
  }, [roots, seenTick])
  const groups = useMemo(() => {
    const out: { key: string; items: CommentItem[] }[] = []
    for (const c of visible) {
      const k = groupKey(c, sort)
      const last = out[out.length - 1]
      if (last && last.key === k) last.items.push(c)
      else out.push({ key: k, items: [c] })
    }
    return out
  }, [visible, sort])

  const pendingOps = useMemo(() => ops.filter((p) => 'page' in p.op && !['form_value', 'reorder_pages'].includes(p.op.type)), [ops])
  const optimistic = (fn: (items: CommentItem[]) => CommentItem[]) => {
    const before = useViewer.getState().comments.items
    useViewer.getState().setComments({ items: fn(before) })
    return () => useViewer.getState().setComments({ items: before })
  }

  // ---- actions ---------------------------------------------------------------------------------
  const focus = (c: CommentItem) => {
    const s = useViewer.getState()
    setActive(c.xref)
    if (c.rect) s.focusRect(c.page, c.rect)
    else s.scrollToPage(c.page)
    useViewer.setState({ selection: { kind: 'annot', xref: c.xref, page: c.page } })
    if (isUnread(c)) {
      markSeen([c, ...c.replies])
      setSeenTick((n) => n + 1)
      // A comment flagged unread in the PDF is cleared there too (quietly skipped with unsaved edits).
      if (c.unread && s.ops.length + s.newFields.length === 0) {
        let undo = () => undefined as void
        void runServerChange((id, pw) => commentApi.readState(id, pw, { xref: c.xref, unread: false }), {
          label: 'cm.busy.read',
          optimistic: () => {
            undo = optimistic((items) => mapComment(items, c.xref, (x) => ({ ...x, unread: false })))
          },
          rollback: () => undo(),
        })
      }
    }
  }

  const change = (label: Parameters<typeof runServerChange>[1]['label'], call: Parameters<typeof runServerChange>[0], mutate?: (items: CommentItem[]) => CommentItem[], success?: string) => {
    let undo = () => undefined as void
    return runServerChange(call, {
      label,
      success,
      optimistic: mutate ? () => (undo = optimistic(mutate)) : undefined,
      rollback: () => undo(),
    })
  }

  const reply = (parent: CommentItem, text: string) => {
    const now = new Date().toISOString()
    const temp: CommentItem = { ...parent, xref: nextTempXref(), name: null, type: 'reply', subtype: 'Text', author: me, contents: text, created: now, modified: now, replies: [], in_reply_to: parent.xref, group: null, unread: false, pending: true, quoted_text: undefined, state: { review: 'None', marked: false } }
    return change('cm.busy.reply', (id, pw) => commentApi.reply(id, pw, { parent_xref: parent.xref, contents: text, author: me }), (items) => mapComment(items, parent.xref, (c) => ({ ...c, replies: [...c.replies, temp] })))
  }
  const edit = (c: CommentItem, text: string) => change('cm.busy.edit', (id, pw) => commentApi.update(id, pw, { xref: c.xref, contents: text }), (items) => mapComment(items, c.xref, (x) => ({ ...x, contents: text, pending: true })))
  const remove = async (c: CommentItem) => {
    if (blockedByPendingEdits()) return
    const ok = await ask({ title: t('cm.deleteTitle'), body: c.replies.length ? t('cm.deleteWithReplies', { count: c.replies.length }) : t('cm.deleteBody'), confirm: t('cm.delete'), danger: true })
    if (ok) void change('cm.busy.delete', (id, pw) => commentApi.remove(id, pw, { xrefs: [c.xref] }), (items) => mapComment(items, c.xref, () => null))
  }
  const setReview = (c: CommentItem, review: ReviewState) => change('cm.busy.state', (id, pw) => commentApi.state(id, pw, { xref: c.xref, review, author: me }), (items) => mapComment(items, c.xref, (x) => ({ ...x, state: { ...x.state, review } })))
  const setMarked = (c: CommentItem, marked: boolean) => change('cm.busy.state', (id, pw) => commentApi.state(id, pw, { xref: c.xref, marked, author: me }), (items) => mapComment(items, c.xref, (x) => ({ ...x, state: { ...x.state, marked } })))
  const markUnread = (c: CommentItem) => {
    markSeen([c], false)
    setSeenTick((n) => n + 1)
    void change('cm.busy.read', (id, pw) => commentApi.readState(id, pw, { xref: c.xref, unread: true }), (items) => mapComment(items, c.xref, (x) => ({ ...x, unread: true })))
  }
  const markAllRead = () => {
    const all = comments.items.flatMap((c) => [c, ...c.replies])
    markSeen(all)
    setSeenTick((n) => n + 1)
    if (all.some((c) => c.unread)) void change('cm.busy.read', (id, pw) => commentApi.readState(id, pw, { all: true, unread: false }), (items) => items.map((c) => ({ ...c, unread: false })))
  }
  const groupPicked = () => {
    const list = Array.from(picked)
      .map((x) => findComment(comments.items, x))
      .filter((c): c is CommentItem => !!c)
    if (list.length < 2) return
    if (new Set(list.map((c) => c.page)).size > 1) {
      useViewer.getState().notify('warning', t('cm.groupSamePage'))
      return
    }
    void change('cm.busy.group', (id, pw) => commentApi.group(id, pw, { xrefs: list.map((c) => c.xref) }), undefined, t('cm.grouped', { count: list.length })).then((r) => r && setPicked(new Set()))
  }
  const ungroup = (c: CommentItem) => change('cm.busy.group', (id, pw) => commentApi.ungroup(id, pw, { xrefs: [c.xref] }), undefined, t('cm.ungrouped'))

  const exportXfdf = async () => {
    const s = useViewer.getState()
    if (!s.fileId) return
    s.setServerBusy(t('cm.busy.export'))
    try {
      const r = await commentApi.exportXfdf(s.fileId, s.password, { format: 'xfdf' })
      const out = r.outputs[0]
      if (out) openOutput(downloadUrl(out), true, out.name)
    } catch (e) {
      s.notify('error', errorText(e))
    } finally {
      s.setServerBusy(null)
    }
  }
  const summarize = async (format: 'pdf' | 'csv') => {
    const s = useViewer.getState()
    if (!s.fileId) return
    s.setServerBusy(t('cm.busy.summary'))
    try {
      const body = format === 'csv' ? { format: 'csv', sort } : { layout: 'document-and-comments-with-connectors', sort: sort === 'date' ? 'date' : sort }
      const r = await commentApi.summary(s.fileId, s.password, body)
      const out = r.outputs[0]
      if (out) openOutput(downloadUrl(out), true, out.name)
      s.notify('success', t('cm.summaryReady'))
    } catch (e) {
      s.notify('error', errorText(e))
    } finally {
      s.setServerBusy(null)
    }
  }
  const importXfdf = async (file: File | undefined) => {
    if (!file || blockedByPendingEdits()) return
    const s = useViewer.getState()
    try {
      s.setServerBusy(t('cm.busy.import'))
      const [up] = await uploadFiles([file])
      s.setServerBusy(null)
      await runServerChange((id, pw) => commentApi.importXfdf(id, pw, { xfdf_file_id: up.file_id, mode: 'merge' }), {
        label: 'cm.busy.import',
        success: (r) => t('cm.imported', { count: Number((r.data as { created?: number; imported?: number }).created ?? (r.data as { imported?: number }).imported ?? 0) }),
      })
    } catch (e) {
      s.setServerBusy(null)
      s.notify('error', errorText(e))
    }
  }

  const loading = comments.status === 'loading' && comments.fileId !== fileId && !comments.items.length
  const togglePick = (x: number) =>
    setPicked((prev) => {
      const next = new Set(prev)
      if (next.has(x)) next.delete(x)
      else next.add(x)
      return next
    })

  return (
    <div className="flex min-h-full flex-col text-sm" ref={listRef}>
      <PanelTitle title={t('cm.title')} count={roots.length}>
        <button type="button" className={clsx(iconBtn, (showFilters || filterActive(filter)) && 'bg-brand-50 text-brand-700 dark:bg-brand-900/40 dark:text-brand-200')} aria-pressed={showFilters} aria-label={t('cm.filter')} title={t('cm.filter')} onClick={() => setShowFilters(!showFilters)}>
          <ListFilter size={15} />
        </button>
        <PopoverButton label={t('cm.more')} icon={<Ellipsis size={16} />} align="right" panelClassName="w-60 p-1.5">
          {(close) => (
            <div role="menu" className="flex flex-col">
              <button type="button" role="menuitem" className={menuRow} onClick={() => (close(), markAllRead())} disabled={!unreadCount}>
                <CheckCheck size={14} /> {t('cm.markAllRead')}
              </button>
              <div className="my-1 h-px bg-neutral-100 dark:bg-neutral-800" />
              <button type="button" role="menuitem" className={menuRow} onClick={() => (close(), importRef.current?.click())}>
                <FileUp size={14} /> {t('cm.importXfdf')}
              </button>
              <button type="button" role="menuitem" className={menuRow} disabled={!roots.length} onClick={() => (close(), void exportXfdf())}>
                <FileDown size={14} /> {t('cm.exportXfdf')}
              </button>
              <div className="my-1 h-px bg-neutral-100 dark:bg-neutral-800" />
              <button type="button" role="menuitem" className={menuRow} disabled={!roots.length} onClick={() => (close(), void summarize('pdf'))}>
                <FileText size={14} /> {t('cm.summarize')}
              </button>
              <button type="button" role="menuitem" className={menuRow} disabled={!roots.length} onClick={() => (close(), void summarize('csv'))}>
                <Download size={14} /> {t('cm.exportCsv')}
              </button>
              <div className="my-1 h-px bg-neutral-100 dark:bg-neutral-800" />
              <label className="flex flex-col gap-1 px-2 py-1.5 text-[11px] text-neutral-500">
                <span className="flex items-center gap-1.5">
                  <UserRound size={13} /> {t('cm.commentingAs')}
                </span>
                <input
                  className={clsx(inputCls, 'h-7 py-0 text-xs')}
                  defaultValue={me}
                  maxLength={80}
                  onKeyDown={(e) => {
                    e.stopPropagation()
                    if (e.key === 'Enter') (e.target as HTMLInputElement).blur()
                  }}
                  onBlur={(e) => {
                    setReviewerName(e.target.value)
                    setMe(reviewerName())
                  }}
                />
              </label>
            </div>
          )}
        </PopoverButton>
      </PanelTitle>
      <input ref={importRef} type="file" accept=".xfdf,.fdf,.xml,application/vnd.adobe.xfdf" className="hidden" onChange={(e) => void importXfdf(e.target.files?.[0]).then(() => (e.target.value = ''))} />
      <BusyBar />
      <DirtyNotice />

      <div className="space-y-2 border-b border-neutral-100 px-3 py-2 dark:border-neutral-800/70">
        <label className="relative block">
          <Search size={13} className="pointer-events-none absolute start-2 top-1/2 -translate-y-1/2 text-neutral-400" />
          <input type="search" value={filter.q} onChange={(e) => setFilter({ ...filter, q: e.target.value })} onKeyDown={(e) => e.stopPropagation()} placeholder={t('cm.search')} aria-label={t('cm.search')} className={clsx(inputCls, 'h-7 ps-7 text-xs')} />
        </label>
        {showFilters && (
          <div className="grid grid-cols-2 gap-1.5 text-[11px]">
            <select aria-label={t('cm.byAuthor')} value={filter.author} onChange={(e) => setFilter({ ...filter, author: e.target.value })} className={clsx(inputCls, 'h-7 py-0 text-xs')}>
              <option value="">{t('cm.allAuthors')}</option>
              {authors.map((a) => (
                <option key={a} value={a}>
                  {a}
                </option>
              ))}
            </select>
            <select aria-label={t('cm.byType')} value={filter.type} onChange={(e) => setFilter({ ...filter, type: e.target.value })} className={clsx(inputCls, 'h-7 py-0 text-xs')}>
              <option value="">{t('cm.allTypes')}</option>
              {types.map((ty) => (
                <option key={ty} value={ty}>
                  {typeLabel(t, ty)}
                </option>
              ))}
            </select>
            <select aria-label={t('cm.byState')} value={filter.state} onChange={(e) => setFilter({ ...filter, state: e.target.value as CommentFilter['state'] })} className={clsx(inputCls, 'h-7 py-0 text-xs')}>
              <option value="all">{t('cm.allStates')}</option>
              {REVIEW_STATES.map((st) => (
                <option key={st} value={st}>
                  {t(`cm.state.${st}`)}
                </option>
              ))}
              <option value="marked">{t('cm.marked')}</option>
              <option value="unmarked">{t('cm.unmarked')}</option>
            </select>
            <select aria-label={t('cm.sort')} value={sort} onChange={(e) => setSort(e.target.value as CommentSort)} className={clsx(inputCls, 'h-7 py-0 text-xs')}>
              <option value="page">{t('cm.sort.page')}</option>
              <option value="date">{t('cm.sort.date')}</option>
              <option value="author">{t('cm.sort.author')}</option>
              <option value="type">{t('cm.sort.type')}</option>
            </select>
            <label className="col-span-2 flex items-center justify-between gap-2 text-xs text-neutral-600 dark:text-neutral-300">
              <span className="flex items-center gap-1.5">
                <input type="checkbox" checked={filter.unreadOnly} onChange={(e) => setFilter({ ...filter, unreadOnly: e.target.checked })} className="accent-brand-600" />
                {t('cm.unreadOnly', { count: unreadCount })}
              </span>
              {filterActive(filter) && (
                <button type="button" className="rounded px-1.5 py-0.5 font-medium text-brand-700 hover:bg-brand-50 dark:text-brand-300 dark:hover:bg-brand-900/30" onClick={() => setFilter(EMPTY_FILTER)}>
                  {t('cm.clearFilters')}
                </button>
              )}
            </label>
          </div>
        )}
      </div>

      {picked.size > 0 && (
        <div className="flex items-center gap-2 border-b border-brand-100 bg-brand-50/70 px-3 py-1.5 text-xs dark:border-brand-900/40 dark:bg-brand-950/30">
          <span className="flex-1">{t('cm.picked', { count: picked.size })}</span>
          <button type="button" className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 font-medium text-brand-700 hover:bg-brand-100 disabled:opacity-40 dark:text-brand-200 dark:hover:bg-brand-900/40" disabled={picked.size < 2} onClick={groupPicked}>
            <Group size={13} /> {t('cm.group')}
          </button>
          <button type="button" className={iconBtn} aria-label={t('cm.clearPicked')} onClick={() => setPicked(new Set())}>
            <X size={13} />
          </button>
        </div>
      )}

      {pendingOps.length > 0 && <PendingEdits />}

      <div className="flex-1">
        {loading ? (
          <PanelLoading />
        ) : comments.status === 'error' && !comments.items.length ? (
          <PanelError text={t('cm.loadFailed', { error: comments.error ?? '' })} onRetry={load} />
        ) : !roots.length ? (
          <PanelEmpty icon={<MessageSquare size={18} />} text={t('cm.empty')} />
        ) : !visible.length ? (
          <PanelEmpty icon={<ListFilter size={18} />} text={t('cm.noMatch')}>
            <button type="button" className="text-xs font-medium text-brand-700 hover:underline dark:text-brand-300" onClick={() => setFilter(EMPTY_FILTER)}>
              {t('cm.clearFilters')}
            </button>
          </PanelEmpty>
        ) : (
          groups.map((g) => (
            <Fragment key={g.key}>
              <div className="sticky top-[37px] z-[5] bg-neutral-50/95 px-3 py-1 text-[11px] font-semibold text-neutral-500 backdrop-blur dark:bg-neutral-900/95 dark:text-neutral-400">
                {sort === 'page' ? t('cm.pageHeading', { page: labels?.[Number(g.key) - 1] && labels[Number(g.key) - 1] !== g.key ? `${g.key} (${labels[Number(g.key) - 1]})` : g.key }) : sort === 'type' ? typeLabel(t, g.key) : g.key}
                <span className="ms-1 font-normal tabular-nums text-neutral-400">{g.items.length}</span>
              </div>
              <ul className="divide-y divide-neutral-100 dark:divide-neutral-800/70">
                {g.items.map((c) => (
                  <CommentCard
                    key={c.xref}
                    c={c}
                    all={comments.items}
                    me={me}
                    active={active === c.xref}
                    picked={picked.has(c.xref)}
                    seenTick={seenTick}
                    onPick={() => togglePick(c.xref)}
                    onFocus={() => focus(c)}
                    onReply={(text) => reply(c, text)}
                    onEdit={edit}
                    onDelete={(x) => void remove(x)}
                    onReview={(st) => void setReview(c, st)}
                    onMarked={(b) => void setMarked(c, b)}
                    onUnread={() => markUnread(c)}
                    onUngroup={() => void ungroup(c)}
                  />
                ))}
              </ul>
            </Fragment>
          ))
        )}
      </div>
      {confirmNode}
    </div>
  )
}

function CommentCard({
  c,
  all,
  me,
  active,
  picked,
  seenTick,
  onPick,
  onFocus,
  onReply,
  onEdit,
  onDelete,
  onReview,
  onMarked,
  onUnread,
  onUngroup,
}: {
  c: CommentItem
  all: CommentItem[]
  me: string
  active: boolean
  picked: boolean
  seenTick: number
  onPick: () => void
  onFocus: () => void
  onReply: (text: string) => Promise<unknown>
  onEdit: (c: CommentItem, text: string) => Promise<unknown>
  onDelete: (c: CommentItem) => void
  onReview: (st: ReviewState) => void
  onMarked: (b: boolean) => void
  onUnread: () => void
  onUngroup: () => void
}) {
  const t = useT()
  const [draft, setDraft] = useState('')
  const [editing, setEditing] = useState<number | null>(null)
  void seenTick
  const unread = isUnread(c)
  const members = (c.group_members ?? []).map((x) => findComment(all, x)).filter((m): m is CommentItem => !!m)
  const inGroup = members.length > 0
  /** A comment-tool annotation still being added: no server object to act on yet. */
  const placeholder = !!c.pending && c.xref < 0
  const sendReply = () => {
    const text = draft.trim()
    if (!text) return
    setDraft('')
    void onReply(text)
  }
  return (
    <li data-comment={c.xref} className={clsx('group relative px-3 py-2 transition-colors motion-reduce:transition-none', active ? 'bg-brand-50/80 dark:bg-brand-900/25' : 'hover:bg-neutral-50 dark:hover:bg-neutral-900', c.pending && 'opacity-70')}>
      {active && <span className="absolute inset-y-0 start-0 w-0.5 bg-brand-600" aria-hidden />}
      <div className="flex items-start gap-2">
        <input type="checkbox" disabled={placeholder} checked={picked} onChange={onPick} aria-label={t('cm.pick')} className={clsx('mt-1 shrink-0 accent-brand-600', !picked && 'opacity-0 focus-visible:opacity-100 group-hover:opacity-100')} />
        <button type="button" onClick={onFocus} className="flex min-w-0 flex-1 flex-col gap-1 text-start focus-visible:outline-none" aria-label={t('cm.open', { type: typeLabel(t, c.type), author: c.author || t('cm.noAuthor'), page: c.page })}>
          <span className="flex w-full items-center gap-1.5">
            <span className="grid size-5 shrink-0 place-items-center rounded" style={{ color: c.color ?? undefined, background: c.color ? `${c.color}22` : undefined }}>
              {TYPE_ICONS[c.type] ?? <MessageSquare size={14} />}
            </span>
            <span className="min-w-0 flex-1 truncate text-xs font-semibold text-neutral-800 dark:text-neutral-100">{c.author || t('cm.noAuthor')}</span>
            {unread && <span className="size-2 shrink-0 rounded-full bg-brand-600" aria-label={t('cm.unread')} title={t('cm.unread')} />}
            <span className="shrink-0 text-[10px] tabular-nums text-neutral-400">{formatWhen(c.modified || c.created)}</span>
          </span>
          <span className="flex flex-wrap items-center gap-1 text-[10px] text-neutral-500">
            <span>{typeLabel(t, c.type)}</span>
            {c.state.review !== 'None' && <span className={clsx('rounded px-1 py-px font-medium', STATE_STYLE[c.state.review])}>{t(`cm.state.${c.state.review}`)}</span>}
            {inGroup && <span className="rounded bg-violet-100 px-1 py-px font-medium text-violet-800 dark:bg-violet-900/40 dark:text-violet-200">{t('cm.groupOf', { count: members.length + 1 })}</span>}
          </span>
          {c.quoted_text && <span className="line-clamp-2 border-s-2 border-neutral-300 ps-2 text-xs italic text-neutral-500 dark:border-neutral-600">{c.quoted_text}</span>}
          {editing !== c.xref && c.contents && <span className={clsx('whitespace-pre-wrap break-words text-xs text-neutral-700 dark:text-neutral-300', !active && 'line-clamp-3')}>{c.contents}</span>}
          {c.file?.name && (
            <span className="flex items-center gap-1 text-[11px] text-neutral-500">
              <Paperclip size={11} /> {c.file.name}
            </span>
          )}
        </button>
        <div className={clsx('flex shrink-0 flex-col items-center gap-0.5', placeholder && 'invisible')} aria-hidden={placeholder || undefined}>
          <button type="button" aria-pressed={c.state.marked} aria-label={c.state.marked ? t('cm.unmark') : t('cm.mark')} title={c.state.marked ? t('cm.unmark') : t('cm.mark')} onClick={() => onMarked(!c.state.marked)} className={clsx('grid size-5 place-items-center rounded border transition-colors', c.state.marked ? 'border-emerald-600 bg-emerald-600 text-white' : 'border-neutral-300 text-transparent hover:border-neutral-400 hover:text-neutral-300 dark:border-neutral-600')}>
            <Check size={12} strokeWidth={3} />
          </button>
          <CommentMenu c={c} me={me} inGroup={inGroup} onEdit={() => setEditing(c.xref)} onDelete={() => onDelete(c)} onReview={onReview} onUnread={onUnread} onUngroup={onUngroup} />
        </div>
      </div>

      {editing !== c.xref && <CommentLinks text={c.contents} />}
      {editing === c.xref && <EditBox value={c.contents} onCancel={() => setEditing(null)} onSave={(v) => (setEditing(null), void onEdit(c, v))} />}

      {members.length > 0 && active && (
        <ul className="ms-7 mt-1.5 space-y-1 border-s border-violet-200 ps-2 dark:border-violet-900/60">
          {members.map((m) => (
            <li key={m.xref} className="flex items-center gap-1.5 text-[11px] text-neutral-500">
              {TYPE_ICONS[m.type] ?? <MessageSquare size={12} />}
              <span className="truncate">
                {typeLabel(t, m.type)}
                {m.contents ? ` · ${m.contents}` : ''}
              </span>
            </li>
          ))}
        </ul>
      )}

      {c.replies.length > 0 && (
        <ul className="ms-7 mt-2 space-y-2 border-s border-neutral-200 ps-2.5 dark:border-neutral-700">
          {(active ? c.replies : c.replies.slice(-1)).map((r) => (
            <li key={r.xref} data-comment={r.xref} className={clsx('group/reply text-xs', r.pending && 'opacity-60')}>
              <div className="flex items-center gap-1.5">
                <span className="font-semibold text-neutral-700 dark:text-neutral-200">{r.author || t('cm.noAuthor')}</span>
                {isUnread(r) && !r.pending && <span className="size-1.5 rounded-full bg-brand-600" aria-label={t('cm.unread')} />}
                <span className="text-[10px] text-neutral-400">{formatWhen(r.modified || r.created)}</span>
                {isOwn(r.author, me) && !r.pending && editing !== r.xref && (
                  <span className="ms-auto flex gap-0.5 opacity-0 focus-within:opacity-100 group-hover/reply:opacity-100">
                    <button type="button" className={clsx(iconBtn, 'size-5')} aria-label={t('cm.edit')} onClick={() => setEditing(r.xref)}>
                      <Pencil size={11} />
                    </button>
                    <button type="button" className={clsx(iconBtn, 'size-5 hover:text-red-600')} aria-label={t('cm.delete')} onClick={() => onDelete(r)}>
                      <Trash2 size={11} />
                    </button>
                  </span>
                )}
              </div>
              {editing === r.xref ? <EditBox value={r.contents} onCancel={() => setEditing(null)} onSave={(v) => (setEditing(null), void onEdit(r, v))} /> : <p className="whitespace-pre-wrap break-words text-neutral-600 dark:text-neutral-300"><LinkifiedText text={r.contents} /></p>}
            </li>
          ))}
          {!active && c.replies.length > 1 && (
            <li>
              <button type="button" className="text-[11px] font-medium text-brand-700 hover:underline dark:text-brand-300" onClick={onFocus}>
                {t('cm.moreReplies', { count: c.replies.length - 1 })}
              </button>
            </li>
          )}
        </ul>
      )}

      {active && !placeholder && (
        <div className="ms-7 mt-2">
          <textarea
            rows={1}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              e.stopPropagation()
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault()
                sendReply()
              } else if (e.key === 'Escape') setDraft('')
            }}
            placeholder={t('cm.replyPlaceholder')}
            aria-label={t('cm.reply')}
            className={clsx(inputCls, 'min-h-7 resize-y py-1 text-xs')}
          />
          {draft.trim() && (
            <div className="mt-1 flex items-center justify-between text-[10px] text-neutral-400">
              <span>{t('cm.replyHint')}</span>
              <button type="button" className="rounded bg-brand-600 px-2 py-0.5 text-[11px] font-medium text-white hover:bg-brand-700" onClick={sendReply}>
                {t('cm.send')}
              </button>
            </div>
          )}
        </div>
      )}
    </li>
  )
}

function EditBox({ value, onSave, onCancel }: { value: string; onSave: (v: string) => void; onCancel: () => void }) {
  const t = useT()
  const [v, setV] = useState(value)
  return (
    <div className="ms-7 mt-1.5">
      <textarea
        autoFocus
        rows={3}
        value={v}
        onChange={(e) => setV(e.target.value)}
        onKeyDown={(e) => {
          e.stopPropagation()
          if (e.key === 'Escape') onCancel()
          if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) onSave(v)
        }}
        aria-label={t('cm.edit')}
        className={clsx(inputCls, 'text-xs')}
      />
      <div className="mt-1 flex justify-end gap-1">
        <button type="button" className="rounded px-2 py-0.5 text-[11px] hover:bg-neutral-100 dark:hover:bg-neutral-800" onClick={onCancel}>
          {t('common.cancel')}
        </button>
        <button type="button" className="rounded bg-brand-600 px-2 py-0.5 text-[11px] font-medium text-white hover:bg-brand-700 disabled:opacity-50" disabled={v === value} onClick={() => onSave(v)}>
          {t('cm.saveEdit')}
        </button>
      </div>
    </div>
  )
}

function CommentMenu({ c, me, inGroup, onEdit, onDelete, onReview, onUnread, onUngroup }: { c: CommentItem; me: string; inGroup: boolean; onEdit: () => void; onDelete: () => void; onReview: (s: ReviewState) => void; onUnread: () => void; onUngroup: () => void }) {
  const t = useT()
  const own = isOwn(c.author, me)
  return (
    <PopoverButton label={t('cm.options')} icon={<Ellipsis size={14} />} align="right" panelClassName="w-52 p-1.5">
      {(close) => {
        const run = (fn: () => void) => () => {
          close()
          fn()
        }
        return (
          <div role="menu" className="flex flex-col">
            <div className="px-2 pb-1 pt-0.5 text-[10px] font-semibold uppercase tracking-wide text-neutral-400">{t('cm.setStatus')}</div>
            {REVIEW_STATES.map((st) => (
              <button key={st} type="button" role="menuitemradio" aria-checked={c.state.review === st} className={menuRow} onClick={run(() => onReview(st))}>
                <span className="grid size-4 place-items-center">{c.state.review === st && <Check size={13} />}</span>
                {t(`cm.state.${st}`)}
              </button>
            ))}
            <div className="my-1 h-px bg-neutral-100 dark:bg-neutral-800" />
            <button type="button" role="menuitem" className={menuRow} onClick={run(onUnread)}>
              <MailOpen size={14} /> {t('cm.markUnread')}
            </button>
            {inGroup && (
              <button type="button" role="menuitem" className={menuRow} onClick={run(onUngroup)}>
                <Ungroup size={14} /> {t('cm.ungroup')}
              </button>
            )}
            {own && (
              <>
                <button type="button" role="menuitem" className={menuRow} onClick={run(onEdit)}>
                  <Pencil size={14} /> {t('cm.edit')}
                </button>
                <button type="button" role="menuitem" className={clsx(menuRow, 'text-red-600 dark:text-red-400')} onClick={run(onDelete)}>
                  <Trash2 size={14} /> {t('cm.delete')}
                </button>
              </>
            )}
          </div>
        )
      }}
    </PopoverButton>
  )
}

/** Unsaved annotation edits (pending ops), kept from the former Annotations panel. */
function PendingEdits() {
  const t = useT()
  const ops = useViewer((s) => s.ops)
  const selection = useViewer((s) => s.selection)
  const s = useViewer.getState()
  const list = ops.filter((p) => 'page' in p.op && !['form_value', 'reorder_pages'].includes(p.op.type))
  return (
    <Section title={t('cm.pending')} count={list.length}>
      {list.map((p) => {
        const page = 'page' in p.op ? p.op.page : null
        const color = opColor(p.op)
        const bounds = opBounds(p.op)
        const active = selection?.kind === 'op' && selection.id === p.id
        return (
          <div key={p.id} className={clsx('group flex items-center gap-2 px-3 py-1 hover:bg-neutral-100 dark:hover:bg-neutral-800', active && 'bg-brand-50 dark:bg-brand-900/30')}>
            <button
              type="button"
              className="flex min-w-0 flex-1 items-center gap-2 text-start"
              onClick={() => {
                if (page && bounds) s.focusRect(page, bounds)
                else if (page) s.scrollToPage(page)
                s.select({ kind: 'op', id: p.id })
              }}
            >
              <span className="size-3 shrink-0 rounded-sm border border-neutral-300 dark:border-neutral-600" style={{ background: color ?? 'transparent' }} />
              <span className="min-w-0 flex-1">
                <span className="block truncate text-xs">{opLabel(p.op)}</span>
                {opSummary(p.op) && <span className="block truncate text-[11px] text-neutral-500">{opSummary(p.op)}</span>}
              </span>
              {page && <span className="text-[11px] tabular-nums text-neutral-400">p.{page}</span>}
            </button>
            <button type="button" aria-label={t('common.remove')} onClick={() => s.removeOp(p.id)} className="rounded p-1 text-neutral-400 opacity-0 hover:text-red-600 focus-visible:opacity-100 group-hover:opacity-100">
              <Trash2 size={13} />
            </button>
          </div>
        )
      })}
    </Section>
  )
}

// ---- links in comment text ---------------------------------------------------------------------------

const URL_RE = /\b(?:https?:\/\/|www\.)[^\s<>"')\]]+[^\s<>"')\].,;:!?]/gi

function linksIn(text: string | null | undefined): string[] {
  if (!text) return []
  return Array.from(new Set(Array.from(text.matchAll(URL_RE), (m) => m[0]))).slice(0, 5)
}

const hrefOf = (u: string) => (/^www\./i.test(u) ? `https://${u}` : u)

/** Web addresses mentioned in a comment, as buttons that go through the Trust Manager. */
function CommentLinks({ text }: { text: string | null | undefined }) {
  const links = linksIn(text)
  if (!links.length) return null
  return (
    <div className="ms-6 mt-1 flex flex-wrap gap-1">
      {links.map((u) => (
        <button key={u} type="button" onClick={() => void openExternal(hrefOf(u), { source: 'comment' })} className="inline-flex max-w-full items-center gap-1 truncate rounded border border-neutral-200 px-1.5 py-0.5 text-[10px] text-brand-700 hover:bg-brand-50 dark:border-neutral-700 dark:text-brand-300 dark:hover:bg-brand-900/30" title={u}>
          <Link2 size={10} className="shrink-0" />
          <span className="truncate">{u.replace(/^https?:\/\//i, '')}</span>
        </button>
      ))}
    </div>
  )
}

/** Comment text with web addresses turned into links that ask before opening. */
function LinkifiedText({ text }: { text: string }) {
  const parts: (string | { url: string })[] = []
  let last = 0
  for (const m of text.matchAll(URL_RE)) {
    const at = m.index ?? 0
    if (at > last) parts.push(text.slice(last, at))
    parts.push({ url: m[0] })
    last = at + m[0].length
  }
  if (last < text.length) parts.push(text.slice(last))
  return (
    <>
      {parts.map((p, i) =>
        typeof p === 'string' ? (
          p
        ) : (
          <button key={i} type="button" onClick={() => void openExternal(hrefOf(p.url), { source: 'comment' })} className="break-all text-brand-700 underline decoration-dotted underline-offset-2 hover:decoration-solid dark:text-brand-300">
            {p.url}
          </button>
        ),
      )}
    </>
  )
}
