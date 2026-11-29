/**
 * /s/:token: the public shared-document page (no account needed).
 *
 * Pages are server-rendered images (works in no-download mode and needs no pdf.js); comments are
 * drawn on an SVG overlay in PDF points (top-left origin, as displayed). Reviewers place sticky
 * notes, drag to highlight / underline / strike out text (the server snaps the box to the words
 * under it), draw text boxes and freehand ink, reply in threads, and mark their review complete.
 * New comments from other reviewers arrive by polling (?since=).
 */
import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent, type ReactNode } from 'react'
import { Link, useParams } from 'react-router-dom'
import {
  CircleCheck,
  Clock,
  Download,
  Highlighter,
  Lock,
  MessagesSquare,
  MousePointer2,
  PanelRight,
  PenLine,
  Pencil,
  Printer,
  Reply,
  StickyNote,
  Strikethrough,
  Trash,
  Type,
  Underline,
  ZoomIn,
  ZoomOut,
} from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, Dialog, Skeleton, Toaster, Tooltip, toast } from '../../../components/ui'
import BrandMark from '../../../components/BrandMark'
import { useAuthBootstrap } from '../../../lib/auth'
import {
  addComment,
  completeReview,
  deleteComment,
  editComment,
  errorCode,
  errorMessage,
  fileBlob,
  fmtDate,
  identify,
  listComments,
  pageImage,
  publicMeta,
  recordEvent,
  timeAgo,
  unlock,
  type CommentInput,
  type CommentType,
  type PublicMeta,
  type ReviewComment,
} from './shareClient'

type Tool = 'select' | CommentType
type Pending = { page: number; type: CommentType; geometry: Omit<CommentInput, 'page' | 'type'> }

const COLORS = ['#ffd400', '#22c55e', '#38bdf8', '#f472b6', '#ef4444', '#a855f7']
const ZOOMS = [0.5, 0.75, 1, 1.25, 1.5, 2, 3]
const TYPE_LABELS: Record<CommentType, string> = {
  note: 'Note',
  highlight: 'Highlight',
  underline: 'Underline',
  strikeout: 'Strikethrough',
  freetext: 'Text box',
  ink: 'Drawing',
}
const inputCls =
  'w-full rounded-lg border border-border-strong bg-surface px-3 py-2 text-sm text-fg placeholder:text-muted-2 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand-500'

export default function SharedViewer() {
  useAuthBootstrap()
  const { token = '' } = useParams()
  const [meta, setMeta] = useState<PublicMeta | null>(null)
  const [state, setState] = useState<'loading' | 'password' | 'ready' | 'error'>('loading')
  const [error, setError] = useState<{ code?: string; message: string } | null>(null)

  const load = useCallback(async () => {
    try {
      const m = await publicMeta(token)
      setMeta(m)
      setState('ready')
    } catch (e) {
      const code = errorCode(e)
      if (code === 'password_required' || code === 'wrong_password') {
        setState('password')
        return
      }
      setError({ code, message: errorMessage(e) })
      setState('error')
    }
  }, [token])

  useEffect(() => {
    void load()
  }, [load])

  useEffect(() => {
    document.title = meta ? `${meta.name} · Shared with you · Folio PDF` : 'Shared document · Folio PDF'
  }, [meta])

  return (
    <div className="flex h-dvh flex-col bg-canvas text-fg">
      <Toaster />
      {state === 'loading' && <LoadingShell />}
      {state === 'password' && <PasswordGate token={token} onUnlocked={() => void load()} />}
      {state === 'error' && error && <ErrorState code={error.code} message={error.message} token={token} />}
      {state === 'ready' && meta && <Reader token={token} meta={meta} onMeta={setMeta} />}
    </div>
  )
}

// ---- states --------------------------------------------------------------------------------------

function CenterCard({ children }: { children: ReactNode }) {
  return (
    <main className="grid flex-1 place-items-center px-4">
      <div className="w-full max-w-md rounded-2xl border border-border bg-surface p-6 shadow-card">{children}</div>
    </main>
  )
}

function LoadingShell() {
  return (
    <div className="flex flex-1 flex-col" aria-busy="true" aria-label="Loading document">
      <div className="flex h-14 items-center gap-3 border-b border-border bg-surface px-4">
        <BrandMark size="sm" />
        <Skeleton className="h-4 w-48" />
      </div>
      <div className="flex flex-1 justify-center p-6">
        <Skeleton className="aspect-[1/1.414] w-full max-w-2xl" />
      </div>
    </div>
  )
}

function PasswordGate({ token, onUnlocked }: { token: string; onUnlocked: () => void }) {
  const [pw, setPw] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  return (
    <CenterCard>
      <div className="mb-4 flex items-center gap-3">
        <span className="grid size-10 place-items-center rounded-full bg-brand-50 text-brand-600 dark:bg-brand-500/15 dark:text-brand-300"><Lock size={18} /></span>
        <div>
          <h1 className="text-base font-semibold">This document is password protected</h1>
          <p className="text-sm text-muted">Enter the password the owner gave you.</p>
        </div>
      </div>
      <form
        onSubmit={async (e) => {
          e.preventDefault()
          setBusy(true)
          setErr(null)
          try {
            await unlock(token, pw)
            onUnlocked()
          } catch (x) {
            const code = errorCode(x)
            setErr(code === 'locked' ? 'Too many wrong passwords. Try again in a few minutes.' : code === 'wrong_password' ? 'That password is not correct.' : errorMessage(x))
          } finally {
            setBusy(false)
          }
        }}
        className="space-y-3"
      >
        <label htmlFor="share-pw" className="sr-only">Password</label>
        <input id="share-pw" type="password" autoComplete="current-password" autoFocus className={inputCls} value={pw} onChange={(e) => setPw(e.target.value)} />
        {err && <p role="alert" className="text-sm text-red-600 dark:text-red-400">{err}</p>}
        <Button type="submit" block loading={busy} disabled={!pw}>Open document</Button>
      </form>
    </CenterCard>
  )
}

function ErrorState({ code, message, token }: { code?: string; message: string; token: string }) {
  const titles: Record<string, string> = {
    revoked: 'This link is no longer active',
    expired: 'This link has expired',
    unavailable: 'This document is no longer available',
    not_found: 'Link not found',
    invite_required: 'This document is for invited people only',
    login_required: 'Sign in to open this document',
    locked: 'Temporarily locked',
    rate_limited: 'Slow down a little',
  }
  return (
    <CenterCard>
      <div className="flex flex-col items-center text-center">
        <BrandMark size="lg" />
        <h1 className="mt-4 text-lg font-semibold">{titles[code ?? ''] ?? 'Something went wrong'}</h1>
        <p className="mt-1 text-sm text-muted">{message}</p>
        {code === 'login_required' && (
          <Link className="mt-4" to={`/login?next=${encodeURIComponent(`/s/${token}`)}`}>
            <Button tabIndex={-1}>Sign in</Button>
          </Link>
        )}
        {(code === 'invite_required' || code === 'expired' || code === 'revoked') && <p className="mt-3 text-xs text-muted">Ask the person who shared it to send you a new link.</p>}
        {(code === 'rate_limited' || code === 'locked') && (
          <Button className="mt-4" variant="secondary" onClick={() => window.location.reload()}>Try again</Button>
        )}
      </div>
    </CenterCard>
  )
}

// ---- reader ----------------------------------------------------------------------------------------

function Reader({ token, meta, onMeta }: { token: string; meta: PublicMeta; onMeta: (m: PublicMeta) => void }) {
  const [comments, setComments] = useState<ReviewComment[]>([])
  const [loadingComments, setLoadingComments] = useState(true)
  const [tool, setTool] = useState<Tool>('select')
  const [color, setColor] = useState(COLORS[0])
  const [zoom, setZoom] = useState(1)
  const [selected, setSelected] = useState<string | null>(null)
  const [pending, setPending] = useState<Pending | null>(null)
  const [sidebar, setSidebar] = useState(() => (typeof window !== 'undefined' ? window.innerWidth >= 900 : true))
  const [askIdentity, setAskIdentity] = useState<null | (() => void)>(null)
  const [reviewer, setReviewer] = useState(meta.reviewer)
  const [completed, setCompleted] = useState(meta.completed)
  const [busy, setBusy] = useState<string | null>(null)
  const sinceRef = useRef<string | null>(null)
  const scroller = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(800)

  const canComment = meta.comments_enabled

  // Comments: initial load + polling.
  const merge = useCallback((rows: ReviewComment[]) => {
    setComments((old) => {
      const m = new Map(old.map((c) => [c.id, c]))
      for (const r of rows) {
        if (r.deleted) m.delete(r.id)
        else m.set(r.id, r)
      }
      return [...m.values()].sort((a, b) => a.created.localeCompare(b.created))
    })
  }, [])

  useEffect(() => {
    let alive = true
    let timer = 0
    const tick = async () => {
      if (document.visibilityState === 'visible') {
        try {
          const page = await listComments(token, sinceRef.current ?? undefined)
          if (!alive) return
          merge(page.comments)
          sinceRef.current = page.server_time
          if (page.version !== meta.version) {
            publicMeta(token).then((m) => alive && onMeta(m), () => {})
          }
        } catch {
          /* transient: retry next tick */
        } finally {
          if (alive) setLoadingComments(false)
        }
      }
      if (alive) timer = window.setTimeout(tick, 8000)
    }
    void tick()
    return () => {
      alive = false
      window.clearTimeout(timer)
    }
  }, [token, merge, meta.version, onMeta])

  // Fit-width base.
  useEffect(() => {
    const el = scroller.current
    if (!el) return
    const ro = new ResizeObserver(() => setWidth(Math.max(240, Math.min(el.clientWidth - 32, 1000))))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  const withIdentity = (fn: () => void) => {
    if (reviewer) fn()
    else setAskIdentity(() => fn)
  }

  const submitPending = async (contents: string) => {
    if (!pending) return
    setBusy('post')
    try {
      const c = await addComment(token, { page: pending.page, type: pending.type, ...pending.geometry, contents, color })
      merge([c])
      setSelected(c.id)
      setPending(null)
      setTool('select')
    } catch (e) {
      if (errorCode(e) === 'identity_required') withIdentity(() => void submitPending(contents))
      else toast.error('Could not add the comment', errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  const place = (p: Pending) => {
    withIdentity(() => {
      setPending(p)
      setSidebar(true)
    })
  }

  const download = async () => {
    setBusy('download')
    try {
      const { blob, name } = await fileBlob(token, true)
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = name
      document.body.appendChild(a)
      a.click()
      a.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 10_000)
    } catch (e) {
      toast.error('Download failed', errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  const print = async () => {
    setBusy('print')
    try {
      const { blob } = await fileBlob(token, false)
      const url = URL.createObjectURL(blob)
      const frame = document.createElement('iframe')
      frame.style.position = 'fixed'
      frame.style.width = '0'
      frame.style.height = '0'
      frame.style.border = '0'
      frame.src = url
      document.body.appendChild(frame)
      frame.onload = () => {
        try {
          frame.contentWindow?.print()
        } catch {
          window.open(url, '_blank', 'noopener')
        }
        window.setTimeout(() => {
          frame.remove()
          URL.revokeObjectURL(url)
        }, 60_000)
      }
      void recordEvent(token, 'printed').catch(() => {})
    } catch (e) {
      toast.error('Printing failed', errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  const complete = () =>
    withIdentity(async () => {
      if (!window.confirm('Mark your review as complete? The owner will be notified. You can still add comments afterwards.')) return
      setBusy('complete')
      try {
        await completeReview(token)
        setCompleted(true)
        toast.success('Review completed', 'Thanks! The owner has been notified.')
      } catch (e) {
        toast.error('Could not complete the review', errorMessage(e))
      } finally {
        setBusy(null)
      }
    })

  const scrollToComment = (c: ReviewComment) => {
    setSelected(c.id)
    const el = document.getElementById(`share-page-${c.page}`)
    el?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  const roots = useMemo(() => comments.filter((c) => !c.parent_id), [comments])
  // Comments merged into the current (or an earlier) version are already drawn in the page
  // image as real PDF annotations; keep them in the sidebar but not in the overlay.
  const overlayRoots = useMemo(
    () => roots.filter((c) => c.merged_version == null || c.merged_version > meta.version),
    [roots, meta.version],
  )
  const repliesOf = useMemo(() => {
    const m = new Map<string, ReviewComment[]>()
    for (const c of comments) if (c.parent_id) m.set(c.parent_id, [...(m.get(c.parent_id) ?? []), c])
    return m
  }, [comments])

  // Esc cancels placement.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && (pending || tool !== 'select')) {
        setPending(null)
        setTool('select')
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [pending, tool])

  const zoomIdx = ZOOMS.indexOf(zoom)
  const [openedAt] = useState(() => Date.now())
  const dueSoon = meta.due_date && new Date(meta.due_date).getTime() - openedAt < 2 * 86400_000

  return (
    <>
      <header className="flex min-h-14 flex-wrap items-center gap-x-3 gap-y-2 border-b border-border bg-surface px-3 py-2 sm:px-4">
        <BrandMark size="sm" />
        <div className="min-w-0 flex-1">
          <h1 className="truncate text-sm font-semibold" title={meta.name}>{meta.name}</h1>
          <p className="truncate text-xs text-muted">
            Shared by {meta.owner_name}
            {meta.due_date && (
              <span className={clsx('ms-2 inline-flex items-center gap-1', dueSoon && 'text-amber-700 dark:text-amber-300')}>
                <Clock size={11} aria-hidden="true" /> Review by {fmtDate(meta.due_date)}
              </span>
            )}
          </p>
        </div>
        <div className="flex items-center gap-1">
          <Tooltip label="Zoom out">
            <Button size="sm" variant="ghost" aria-label="Zoom out" disabled={zoomIdx <= 0} onClick={() => setZoom(ZOOMS[Math.max(0, zoomIdx - 1)])}><ZoomOut /></Button>
          </Tooltip>
          <span className="w-12 text-center text-xs tabular-nums text-muted" aria-live="polite">{Math.round(zoom * 100)}%</span>
          <Tooltip label="Zoom in">
            <Button size="sm" variant="ghost" aria-label="Zoom in" disabled={zoomIdx >= ZOOMS.length - 1} onClick={() => setZoom(ZOOMS[Math.min(ZOOMS.length - 1, zoomIdx + 1)])}><ZoomIn /></Button>
          </Tooltip>
          {meta.permissions.print && (
            <Tooltip label="Print">
              <Button size="sm" variant="ghost" aria-label="Print" loading={busy === 'print'} onClick={() => void print()}><Printer /></Button>
            </Tooltip>
          )}
          {meta.permissions.download && (
            <Tooltip label="Download">
              <Button size="sm" variant="ghost" aria-label="Download" loading={busy === 'download'} onClick={() => void download()}><Download /></Button>
            </Tooltip>
          )}
          <Tooltip label={sidebar ? 'Hide comments' : 'Show comments'}>
            <Button size="sm" variant="ghost" aria-label="Toggle comments panel" aria-pressed={sidebar} onClick={() => setSidebar((s) => !s)}><PanelRight /></Button>
          </Tooltip>
          {canComment &&
            (completed ? (
              <Badge tone="success" size="md"><CircleCheck size={12} aria-hidden="true" /> Review complete</Badge>
            ) : (
              <Button size="sm" leftIcon={<CircleCheck />} loading={busy === 'complete'} onClick={complete}>
                <span className="hidden sm:inline">Mark review complete</span>
                <span className="sm:hidden">Done</span>
              </Button>
            ))}
        </div>
      </header>

      {canComment && (
        <div className="flex flex-wrap items-center gap-1 border-b border-border bg-surface px-3 py-1.5" role="toolbar" aria-label="Comment tools">
          {([
            ['select', MousePointer2, 'Select'],
            ['note', StickyNote, 'Sticky note'],
            ['highlight', Highlighter, 'Highlight text'],
            ['underline', Underline, 'Underline text'],
            ['strikeout', Strikethrough, 'Strike out text'],
            ['freetext', Type, 'Text box'],
            ['ink', PenLine, 'Draw'],
          ] as const).map(([t, Icon, label]) => (
            <Tooltip key={t} label={label}>
              <button
                type="button"
                aria-label={label}
                aria-pressed={tool === t}
                onClick={() => {
                  setPending(null)
                  setTool(t)
                }}
                className={clsx('grid size-8 place-items-center rounded-md transition', tool === t ? 'bg-brand-600 text-white' : 'text-muted hover:bg-surface-2 hover:text-fg')}
              >
                <Icon size={16} />
              </button>
            </Tooltip>
          ))}
          <span className="mx-2 h-5 w-px bg-border" aria-hidden="true" />
          <div role="radiogroup" aria-label="Color" className="flex items-center gap-1">
            {COLORS.map((c) => (
              <button
                key={c}
                type="button"
                role="radio"
                aria-checked={color === c}
                aria-label={`Color ${c}`}
                onClick={() => setColor(c)}
                className={clsx('size-5 rounded-full ring-offset-2 ring-offset-surface transition', color === c ? 'ring-2 ring-fg' : 'ring-1 ring-border')}
                style={{ background: c }}
              />
            ))}
          </div>
          {tool !== 'select' && (
            <span className="ms-auto text-xs text-muted">
              {tool === 'note' ? 'Click on the page to place a note.' : tool === 'ink' ? 'Draw on the page, then add an optional comment.' : tool === 'freetext' ? 'Drag a box on the page.' : 'Drag across the text to mark it.'} Esc to cancel.
            </span>
          )}
        </div>
      )}

      <div className="flex min-h-0 flex-1">
        <div ref={scroller} className="min-w-0 flex-1 overflow-auto bg-surface-3/60 px-4 py-6 dark:bg-black/20">
          {meta.message && (
            <div className="mx-auto mb-4 max-w-2xl rounded-xl border border-border bg-surface px-4 py-3 text-sm">
              <p className="text-xs font-medium text-muted">Message from {meta.owner_name}</p>
              <p className="mt-1 whitespace-pre-wrap">{meta.message}</p>
            </div>
          )}
          <div className="flex flex-col items-center gap-6">
            {meta.pages.map((pg, i) => (
              <PageView
                key={`${meta.version}-${i}`}
                token={token}
                n={i + 1}
                size={pg}
                cssWidth={width * zoom}
                version={meta.version}
                tool={canComment ? tool : 'select'}
                color={color}
                comments={overlayRoots.filter((c) => c.page === i + 1)}
                pending={pending?.page === i + 1 ? pending : null}
                selected={selected}
                noSave={!meta.permissions.download}
                onSelect={(id) => {
                  setSelected(id)
                  if (id) setSidebar(true)
                }}
                onPlace={place}
                onInk={(stroke) => {
                  withIdentity(() => {
                    setPending((p) =>
                      p && p.type === 'ink' && p.page === i + 1
                        ? { ...p, geometry: { ...p.geometry, ink: [...(p.geometry.ink ?? []), stroke] } }
                        : { page: i + 1, type: 'ink', geometry: { ink: [stroke], width: 2 } },
                    )
                    setSidebar(true)
                  })
                }}
              />
            ))}
          </div>
          {!meta.permissions.download && (
            <p className="mx-auto mt-6 max-w-2xl text-center text-xs text-muted">The owner turned off downloads for this document.</p>
          )}
        </div>

        {sidebar && (
          <aside className="flex w-full max-w-sm shrink-0 flex-col border-s border-border bg-surface max-md:absolute max-md:inset-y-0 max-md:end-0 max-md:z-30 max-md:shadow-lift" aria-label="Comments">
            <div className="flex items-center gap-2 border-b border-border px-4 py-3">
              <MessagesSquare size={16} className="text-muted" aria-hidden="true" />
              <h2 className="text-sm font-semibold">Comments</h2>
              <Badge>{comments.length}</Badge>
              <button type="button" className="ms-auto rounded-md px-2 py-1 text-xs text-muted hover:bg-surface-2 md:hidden" onClick={() => setSidebar(false)}>Close</button>
            </div>
            {reviewer && (
              <p className="border-b border-border px-4 py-2 text-xs text-muted">
                Commenting as <span className="font-medium text-fg">{reviewer.name}</span>{' '}
                <button type="button" className="underline hover:text-fg" onClick={() => setAskIdentity(() => () => {})}>change</button>
              </p>
            )}
            <div className="min-h-0 flex-1 overflow-y-auto">
              {pending && (
                <Composer
                  key={`${pending.page}-${pending.type}`}
                  pending={pending}
                  busy={busy === 'post'}
                  onCancel={() => setPending(null)}
                  onSubmit={(t) => void submitPending(t)}
                />
              )}
              {loadingComments ? (
                <div className="space-y-3 p-4">
                  <Skeleton className="h-16 w-full" />
                  <Skeleton className="h-16 w-full" />
                </div>
              ) : roots.length === 0 && !pending ? (
                <div className="px-6 py-10 text-center">
                  <MessagesSquare size={28} className="mx-auto text-muted" aria-hidden="true" />
                  <p className="mt-2 text-sm font-medium">No comments yet</p>
                  <p className="mt-1 text-xs text-muted">{canComment ? 'Pick a tool above and click on the page to start your review.' : 'This document is shared for viewing.'}</p>
                </div>
              ) : (
                <ul className="divide-y divide-border">
                  {[...roots].sort((a, b) => a.page - b.page || a.created.localeCompare(b.created)).map((c) => (
                    <Thread
                      key={c.id}
                      token={token}
                      c={c}
                      replies={repliesOf.get(c.id) ?? []}
                      selected={selected === c.id}
                      canComment={canComment}
                      onSelect={() => scrollToComment(c)}
                      onChanged={(row) => merge([row])}
                      onRemoved={(id) => setComments((xs) => xs.filter((x) => x.id !== id && x.parent_id !== id))}
                      ensureIdentity={withIdentity}
                    />
                  ))}
                </ul>
              )}
            </div>
          </aside>
        )}
      </div>

      <IdentityDialog
        open={askIdentity !== null}
        meta={meta}
        current={reviewer}
        onClose={() => setAskIdentity(null)}
        onSave={async (name, email) => {
          const r = await identify(token, name, email)
          setReviewer(r)
          const next = askIdentity
          setAskIdentity(null)
          next?.()
        }}
      />
    </>
  )
}

// ---- page ------------------------------------------------------------------------------------------

interface PageViewProps {
  token: string
  n: number
  size: { width: number; height: number }
  cssWidth: number
  version: number
  tool: Tool
  color: string
  comments: ReviewComment[]
  pending: Pending | null
  selected: string | null
  noSave: boolean
  onSelect: (id: string | null) => void
  onPlace: (p: Pending) => void
  onInk: (stroke: number[][]) => void
}

function PageView({ token, n, size, cssWidth, version, tool, color, comments, pending, selected, noSave, onSelect, onPlace, onInk }: PageViewProps) {
  const ref = useRef<HTMLDivElement>(null)
  const [visible, setVisible] = useState(false)
  const [src, setSrc] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  const [drag, setDrag] = useState<{ x0: number; y0: number; x1: number; y1: number } | null>(null)
  const [stroke, setStroke] = useState<number[][] | null>(null)
  const cssHeight = (cssWidth * size.height) / size.width
  const want = Math.min(2000, Math.round(cssWidth * Math.min(window.devicePixelRatio || 1, 2)))
  const bucket = [400, 600, 800, 1000, 1200, 1600, 2000].find((w) => w >= want) ?? 2000

  useEffect(() => {
    const el = ref.current
    if (!el) return
    const io = new IntersectionObserver((es) => es.some((e) => e.isIntersecting) && setVisible(true), { rootMargin: '800px 0px' })
    io.observe(el)
    return () => io.disconnect()
  }, [])

  useEffect(() => {
    if (!visible) return
    const ctl = new AbortController()
    let url: string | null = null
    setFailed(false)
    pageImage(token, n, bucket, ctl.signal).then(
      (u) => {
        url = u
        setSrc(u)
      },
      () => !ctl.signal.aborted && setFailed(true),
    )
    return () => {
      ctl.abort()
      if (url) window.setTimeout(() => URL.revokeObjectURL(url as string), 1000)
    }
  }, [visible, token, n, bucket, version])

  const toPdf = (e: { clientX: number; clientY: number }) => {
    const r = ref.current!.getBoundingClientRect()
    const x = ((e.clientX - r.left) / r.width) * size.width
    const y = ((e.clientY - r.top) / r.height) * size.height
    return [Math.max(0, Math.min(size.width, x)), Math.max(0, Math.min(size.height, y))]
  }

  const onDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (tool === 'select' || e.button !== 0) return
    e.preventDefault()
    const [x, y] = toPdf(e)
    if (tool === 'note') {
      onPlace({ page: n, type: 'note', geometry: { point: [x, y] } })
      return
    }
    ;(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)
    if (tool === 'ink') setStroke([[x, y]])
    else setDrag({ x0: x, y0: y, x1: x, y1: y })
  }
  const onMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!drag && !stroke) return
    const [x, y] = toPdf(e)
    if (stroke) setStroke((s) => (s ? [...s, [x, y]] : s))
    else setDrag((d) => (d ? { ...d, x1: x, y1: y } : d))
  }
  const onUp = () => {
    if (stroke) {
      if (stroke.length > 1) onInk(stroke.map(([x, y]) => [Math.round(x * 100) / 100, Math.round(y * 100) / 100]))
      setStroke(null)
      return
    }
    if (drag) {
      const r = [Math.min(drag.x0, drag.x1), Math.min(drag.y0, drag.y1), Math.max(drag.x0, drag.x1), Math.max(drag.y0, drag.y1)]
      setDrag(null)
      if (r[2] - r[0] < 4 || r[3] - r[1] < 4) {
        if (tool === 'freetext') onPlace({ page: n, type: 'freetext', geometry: { rect: [r[0], r[1], Math.min(size.width, r[0] + 180), Math.min(size.height, r[1] + 40)] } })
        return
      }
      onPlace({ page: n, type: tool as CommentType, geometry: { rect: r } })
    }
  }

  const sw = size.width / cssWidth // 1 css px in PDF points
  return (
    <div
      id={`share-page-${n}`}
      ref={ref}
      className={clsx('relative shrink-0 select-none bg-white shadow-card ring-1 ring-black/5', tool !== 'select' && 'cursor-crosshair touch-none')}
      style={{ width: cssWidth, height: cssHeight }}
      onPointerDown={onDown}
      onPointerMove={onMove}
      onPointerUp={onUp}
      onPointerCancel={() => {
        setDrag(null)
        setStroke(null)
      }}
      onContextMenu={noSave ? (e) => e.preventDefault() : undefined}
      tabIndex={tool === 'note' ? 0 : -1}
      aria-label={`Page ${n}`}
      onKeyDown={(e) => {
        if (tool === 'note' && (e.key === 'Enter' || e.key === ' ')) {
          e.preventDefault()
          onPlace({ page: n, type: 'note', geometry: { point: [size.width / 2, size.height / 2] } })
        }
      }}
    >
      {src ? (
        <img src={src} alt={`Page ${n}`} draggable={false} className="pointer-events-none absolute inset-0 size-full" />
      ) : failed ? (
        <div className="absolute inset-0 grid place-items-center text-sm text-neutral-500">Page {n} could not be displayed.</div>
      ) : (
        <div className="absolute inset-0 animate-pulse bg-neutral-100" aria-hidden="true" />
      )}
      <svg className="pointer-events-none absolute inset-0 size-full" viewBox={`0 0 ${size.width} ${size.height}`} aria-hidden="true">
        {comments.map((c) => (
          <Shape key={c.id} c={c} sw={sw} selected={selected === c.id} />
        ))}
        {pending && <PendingShape p={pending} color={color} sw={sw} />}
        {drag && (
          <rect x={Math.min(drag.x0, drag.x1)} y={Math.min(drag.y0, drag.y1)} width={Math.abs(drag.x1 - drag.x0)} height={Math.abs(drag.y1 - drag.y0)} fill={color} fillOpacity={0.25} stroke={color} strokeWidth={sw} strokeDasharray={`${4 * sw} ${3 * sw}`} />
        )}
        {stroke && <polyline points={stroke.map((p) => p.join(',')).join(' ')} fill="none" stroke={color} strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" />}
      </svg>
      {/* Clickable targets (keyboard accessible) */}
      {comments.map((c) => {
        const b = bounds(c)
        if (!b) return null
        const isNote = c.type === 'note'
        const style = isNote
          ? { left: `${(b[0] / size.width) * 100}%`, top: `${(b[1] / size.height) * 100}%` }
          : { left: `${(b[0] / size.width) * 100}%`, top: `${(b[1] / size.height) * 100}%`, width: `${((b[2] - b[0]) / size.width) * 100}%`, height: `${((b[3] - b[1]) / size.height) * 100}%` }
        return (
          <button
            key={c.id}
            type="button"
            aria-label={`${TYPE_LABELS[c.type]} by ${c.author}${c.contents ? `: ${c.contents.slice(0, 80)}` : ''}`}
            onClick={(e) => {
              e.stopPropagation()
              onSelect(c.id)
            }}
            onPointerDown={(e) => tool === 'select' && e.stopPropagation()}
            className={clsx(
              'absolute rounded-sm focus-visible:outline-2 focus-visible:outline-brand-500',
              tool !== 'select' && 'pointer-events-none',
              isNote ? 'grid size-6 -translate-x-1 -translate-y-1 place-items-center rounded-md text-neutral-900 shadow ring-1 ring-black/20' : 'bg-transparent',
              selected === c.id && isNote && 'ring-2 ring-brand-500',
            )}
            style={{ ...style, ...(isNote ? { background: c.color } : {}) }}
          >
            {isNote && <StickyNote size={13} aria-hidden="true" />}
          </button>
        )
      })}
    </div>
  )
}

function bounds(c: ReviewComment): number[] | null {
  const g = c.geometry
  if (c.type === 'note') return g.point ? [g.point[0], g.point[1], g.point[0] + 16, g.point[1] + 16] : null
  if (g.quads && g.quads.length) {
    return [Math.min(...g.quads.map((q) => q[0])), Math.min(...g.quads.map((q) => q[1])), Math.max(...g.quads.map((q) => q[2])), Math.max(...g.quads.map((q) => q[3]))]
  }
  if (g.rect) return g.rect
  if (g.ink && g.ink.length) {
    const pts = g.ink.flat()
    return [Math.min(...pts.map((p) => p[0])) - 3, Math.min(...pts.map((p) => p[1])) - 3, Math.max(...pts.map((p) => p[0])) + 3, Math.max(...pts.map((p) => p[1])) + 3]
  }
  return null
}

function Shape({ c, sw, selected }: { c: ReviewComment; sw: number; selected: boolean }) {
  const g = c.geometry
  const outline = selected ? { stroke: 'var(--color-brand-500)', strokeWidth: 2 * sw } : {}
  if (c.type === 'highlight' || c.type === 'underline' || c.type === 'strikeout') {
    const quads = g.quads?.length ? g.quads : g.rect ? [g.rect] : []
    return (
      <g>
        {quads.map((q, i) =>
          c.type === 'highlight' ? (
            <rect key={i} x={q[0]} y={q[1]} width={q[2] - q[0]} height={q[3] - q[1]} fill={c.color} fillOpacity={0.4} style={{ mixBlendMode: 'multiply' }} {...outline} />
          ) : (
            <line key={i} x1={q[0]} x2={q[2]} y1={c.type === 'underline' ? q[3] - 0.5 : (q[1] + q[3]) / 2} y2={c.type === 'underline' ? q[3] - 0.5 : (q[1] + q[3]) / 2} stroke={c.color} strokeWidth={Math.max(1, (q[3] - q[1]) * 0.08)} />
          ),
        )}
        {selected && c.type !== 'highlight' && quads.map((q, i) => <rect key={`s${i}`} x={q[0]} y={q[1]} width={q[2] - q[0]} height={q[3] - q[1]} fill="none" {...outline} />)}
      </g>
    )
  }
  if (c.type === 'freetext' && g.rect) {
    const [x0, y0, x1, y1] = g.rect
    return (
      <g>
        <rect x={x0} y={y0} width={x1 - x0} height={y1 - y0} fill="white" fillOpacity={0.85} stroke={selected ? 'var(--color-brand-500)' : c.color} strokeWidth={selected ? 2 * sw : sw} />
        <foreignObject x={x0 + 2} y={y0 + 1} width={Math.max(1, x1 - x0 - 4)} height={Math.max(1, y1 - y0 - 2)}>
          <div style={{ fontSize: 11, lineHeight: 1.25, color: c.color === '#ffd400' ? '#1f2937' : c.color, fontFamily: 'Helvetica, Arial, sans-serif', overflow: 'hidden', whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>{c.contents}</div>
        </foreignObject>
      </g>
    )
  }
  if (c.type === 'ink' && g.ink) {
    return (
      <g>
        {g.ink.map((s, i) => (
          <polyline key={i} points={s.map((p) => p.join(',')).join(' ')} fill="none" stroke={c.color} strokeWidth={g.width ?? 2} strokeLinecap="round" strokeLinejoin="round" />
        ))}
        {selected && (() => {
          const b = bounds(c)
          return b ? <rect x={b[0]} y={b[1]} width={b[2] - b[0]} height={b[3] - b[1]} fill="none" {...outline} strokeDasharray={`${4 * sw} ${3 * sw}`} /> : null
        })()}
      </g>
    )
  }
  return null
}

function PendingShape({ p, color, sw }: { p: Pending; color: string; sw: number }) {
  const g = p.geometry
  if (p.type === 'note' && g.point) return <circle cx={g.point[0]} cy={g.point[1]} r={8 * sw} fill={color} stroke="#111" strokeWidth={sw} />
  if (p.type === 'ink' && g.ink) return <g>{g.ink.map((s, i) => <polyline key={i} points={s.map((q) => q.join(',')).join(' ')} fill="none" stroke={color} strokeWidth={2} strokeLinecap="round" />)}</g>
  if (g.rect) {
    const [x0, y0, x1, y1] = g.rect
    return <rect x={x0} y={y0} width={x1 - x0} height={y1 - y0} fill={color} fillOpacity={p.type === 'highlight' ? 0.35 : 0.1} stroke={color} strokeWidth={sw} strokeDasharray={`${4 * sw} ${3 * sw}`} />
  }
  return null
}

// ---- sidebar pieces ----------------------------------------------------------------------------------

function Composer({ pending, busy, onSubmit, onCancel }: { pending: Pending; busy: boolean; onSubmit: (t: string) => void; onCancel: () => void }) {
  const [text, setText] = useState('')
  const required = pending.type === 'note' || pending.type === 'freetext'
  return (
    <form
      className="border-b border-border bg-brand-50/50 p-4 dark:bg-brand-500/5"
      onSubmit={(e) => {
        e.preventDefault()
        if (!required || text.trim()) onSubmit(text.trim())
      }}
    >
      <p className="mb-2 text-xs font-medium text-muted">New {TYPE_LABELS[pending.type].toLowerCase()} · page {pending.page}</p>
      <label htmlFor="share-compose" className="sr-only">Comment</label>
      <textarea
        id="share-compose"
        autoFocus
        rows={3}
        maxLength={10000}
        className={inputCls}
        placeholder={required ? (pending.type === 'freetext' ? 'Text for the box…' : 'Write a comment…') : 'Add a comment (optional)…'}
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
            e.preventDefault()
            if (!required || text.trim()) onSubmit(text.trim())
          }
        }}
      />
      {pending.type === 'ink' && <p className="mt-1 text-xs text-muted">Keep drawing to add more strokes.</p>}
      <div className="mt-2 flex justify-end gap-2">
        <Button size="sm" variant="ghost" onClick={onCancel}>Cancel</Button>
        <Button size="sm" type="submit" loading={busy} disabled={required && !text.trim()}>Post</Button>
      </div>
    </form>
  )
}

function Thread({
  token,
  c,
  replies,
  selected,
  canComment,
  onSelect,
  onChanged,
  onRemoved,
  ensureIdentity,
}: {
  token: string
  c: ReviewComment
  replies: ReviewComment[]
  selected: boolean
  canComment: boolean
  onSelect: () => void
  onChanged: (c: ReviewComment) => void
  onRemoved: (id: string) => void
  ensureIdentity: (fn: () => void) => void
}) {
  const [replying, setReplying] = useState(false)
  const [reply, setReply] = useState('')
  const [busy, setBusy] = useState(false)
  const ref = useRef<HTMLLIElement>(null)

  useEffect(() => {
    if (selected) ref.current?.scrollIntoView({ block: 'nearest' })
  }, [selected])

  const send = async () => {
    if (!reply.trim()) return
    setBusy(true)
    try {
      const r = await addComment(token, { page: c.page, type: 'note', parent_id: c.id, contents: reply.trim() })
      onChanged(r)
      setReply('')
      setReplying(false)
    } catch (e) {
      if (errorCode(e) === 'identity_required') ensureIdentity(() => void send())
      else toast.error('Could not reply', errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <li ref={ref} className={clsx('px-4 py-3 transition', selected && 'bg-brand-50/70 dark:bg-brand-500/10')}>
      <button type="button" onClick={onSelect} className="block w-full text-start focus-visible:outline-2 focus-visible:outline-brand-500 rounded">
        <div className="flex items-center gap-2 text-xs text-muted">
          <span className="size-2.5 shrink-0 rounded-full ring-1 ring-black/10" style={{ background: c.color }} aria-hidden="true" />
          <span>{TYPE_LABELS[c.type]} · p. {c.page}</span>
          {c.resolved && <Badge tone="success">Resolved</Badge>}
        </div>
        {c.geometry.text && <p className="mt-1 line-clamp-2 border-s-2 border-border ps-2 text-xs italic text-muted">“{c.geometry.text}”</p>}
      </button>
      <CommentBody token={token} c={c} onChanged={onChanged} onRemoved={onRemoved} canComment={canComment} />
      {replies.length > 0 && (
        <ul className="mt-2 space-y-2 border-s-2 border-border ps-3">
          {replies.map((r) => (
            <li key={r.id}>
              <CommentBody token={token} c={r} onChanged={onChanged} onRemoved={onRemoved} canComment={canComment} />
            </li>
          ))}
        </ul>
      )}
      {canComment &&
        (replying ? (
          <form
            className="mt-2"
            onSubmit={(e) => {
              e.preventDefault()
              void send()
            }}
          >
            <label htmlFor={`reply-${c.id}`} className="sr-only">Reply</label>
            <textarea id={`reply-${c.id}`} autoFocus rows={2} className={inputCls} value={reply} onChange={(e) => setReply(e.target.value)} placeholder="Write a reply…" maxLength={10000} />
            <div className="mt-1.5 flex justify-end gap-2">
              <Button size="xs" variant="ghost" onClick={() => setReplying(false)}>Cancel</Button>
              <Button size="xs" type="submit" loading={busy} disabled={!reply.trim()}>Reply</Button>
            </div>
          </form>
        ) : (
          <button type="button" className="mt-2 inline-flex items-center gap-1 text-xs text-muted hover:text-fg" onClick={() => setReplying(true)}>
            <Reply size={12} aria-hidden="true" /> Reply
          </button>
        ))}
    </li>
  )
}

function CommentBody({ token, c, onChanged, onRemoved, canComment }: { token: string; c: ReviewComment; onChanged: (c: ReviewComment) => void; onRemoved: (id: string) => void; canComment: boolean }) {
  const [editing, setEditing] = useState(false)
  const [text, setText] = useState(c.contents)
  const [busy, setBusy] = useState(false)
  return (
    <div className="mt-1">
      <div className="flex items-baseline gap-2">
        <span className="text-sm font-medium">{c.author}</span>
        {c.is_owner && <Badge tone="brand">Owner</Badge>}
        <time className="text-xs text-muted" dateTime={c.created} title={fmtDate(c.created, true)}>{timeAgo(c.created)}</time>
        {c.mine && canComment && !editing && (
          <span className="ms-auto flex gap-1">
            <button type="button" className="rounded p-1 text-muted hover:bg-surface-2 hover:text-fg" aria-label="Edit comment" onClick={() => { setText(c.contents); setEditing(true) }}>
              <Pencil size={12} />
            </button>
            <button
              type="button"
              className="rounded p-1 text-muted hover:bg-surface-2 hover:text-red-600"
              aria-label="Delete comment"
              onClick={async () => {
                if (!window.confirm('Delete this comment?')) return
                try {
                  await deleteComment(token, c.id)
                  onRemoved(c.id)
                } catch (e) {
                  toast.error('Could not delete', errorMessage(e))
                }
              }}
            >
              <Trash size={12} />
            </button>
          </span>
        )}
      </div>
      {editing ? (
        <form
          className="mt-1"
          onSubmit={async (e) => {
            e.preventDefault()
            setBusy(true)
            try {
              onChanged(await editComment(token, c.id, { contents: text }))
              setEditing(false)
            } catch (x) {
              toast.error('Could not save', errorMessage(x))
            } finally {
              setBusy(false)
            }
          }}
        >
          <label htmlFor={`edit-${c.id}`} className="sr-only">Edit comment</label>
          <textarea id={`edit-${c.id}`} autoFocus rows={2} className={inputCls} value={text} onChange={(e) => setText(e.target.value)} maxLength={10000} />
          <div className="mt-1.5 flex justify-end gap-2">
            <Button size="xs" variant="ghost" onClick={() => setEditing(false)}>Cancel</Button>
            <Button size="xs" type="submit" loading={busy}>Save</Button>
          </div>
        </form>
      ) : (
        c.contents && <p className="mt-0.5 whitespace-pre-wrap break-words text-sm">{c.contents}</p>
      )}
    </div>
  )
}

function IdentityDialog({ open, meta, current, onClose, onSave }: { open: boolean; meta: PublicMeta; current: PublicMeta['reviewer']; onClose: () => void; onSave: (name: string, email: string) => Promise<void> }) {
  const locked = meta.identity?.locked ? meta.identity.email : null
  const [name, setName] = useState(current?.name ?? meta.identity?.name ?? '')
  const [email, setEmail] = useState(locked ?? current?.email ?? '')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  useEffect(() => {
    if (open) {
      setName(current?.name ?? meta.identity?.name ?? '')
      setEmail(locked ?? current?.email ?? '')
      setErr(null)
    }
  }, [open, current, meta.identity, locked])
  return (
    <Dialog open={open} onClose={onClose} title="Who is reviewing?" description={`${meta.owner_name} will see your name next to your comments.`} size="sm">
      <form
        className="space-y-3 px-5 py-4"
        onSubmit={async (e) => {
          e.preventDefault()
          setBusy(true)
          setErr(null)
          try {
            await onSave(name.trim(), email.trim())
          } catch (x) {
            setErr(errorMessage(x))
          } finally {
            setBusy(false)
          }
        }}
      >
        <div>
          <label htmlFor="rev-name" className="mb-1 block text-xs font-medium text-muted">Your name</label>
          <input id="rev-name" data-autofocus required maxLength={120} autoComplete="name" className={inputCls} value={name} onChange={(e) => setName(e.target.value)} />
        </div>
        <div>
          <label htmlFor="rev-email" className="mb-1 block text-xs font-medium text-muted">Email</label>
          <input id="rev-email" type="email" required maxLength={320} autoComplete="email" readOnly={!!locked} className={clsx(inputCls, locked && 'bg-surface-2 text-muted')} value={email} onChange={(e) => setEmail(e.target.value)} />
          {locked && <p className="mt-1 text-xs text-muted">This invitation was sent to this address.</p>}
        </div>
        {err && <p role="alert" className="text-sm text-red-600 dark:text-red-400">{err}</p>}
        <div className="flex justify-end gap-2 pt-1">
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button type="submit" loading={busy} disabled={!name.trim() || !email.trim()}>Continue</Button>
        </div>
      </form>
    </Dialog>
  )
}
