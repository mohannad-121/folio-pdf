/** PDF Spaces list (/spaces): my spaces, spaces shared with me, create a space. */
import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { FolderKanban, Plus, Sparkles, Users } from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, Card, Dialog, EmptyState, Skeleton } from '../../../components/ui'
import { useAuth } from '../../../lib/auth'
import { handleGatingError } from '../../../lib/upgrade'
import { categoryAccent } from '../../../lib/theme'
import { errorText, spacesApi, type Space } from './aiClient'
import { ErrorNote, inputCls, labelCls, SetupScreen, useAiStatus } from './ui'

const COLORS = ['#2563eb', '#7c3aed', '#db2777', '#ea580c', '#16a34a', '#0891b2', '#475569']

export default function SpacesPage() {
  const accent = categoryAccent('collaborate')
  const navigate = useNavigate()
  const { status } = useAiStatus()
  const me = useAuth((s) => s.me)
  const needsLogin = me?.accounts_enabled && !me.user
  const [mine, setMine] = useState<Space[] | null>(null)
  const [shared, setShared] = useState<Space[]>([])
  const [error, setError] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)

  const load = useCallback(async () => {
    try {
      const [a, b] = await Promise.all([spacesApi.list(), spacesApi.sharedWithMe()])
      setMine(a.spaces)
      setShared(b.spaces)
      setError(null)
    } catch (e) {
      setMine([])
      setError(errorText(e))
    }
  }, [])

  useEffect(() => {
    if (status?.enabled && !needsLogin) void load()
  }, [status?.enabled, needsLogin, load])

  return (
    <div className="mx-auto max-w-6xl px-4 py-8 sm:py-10" style={accent.style}>
      <header className="mb-6 flex flex-wrap items-center gap-4">
        <span className={clsx('grid size-12 place-items-center rounded-2xl', accent.tile)}>
          <FolderKanban size={24} aria-hidden="true" />
        </span>
        <div className="min-w-0 flex-1">
          <h1 className="text-title text-2xl">PDF Spaces</h1>
          <p className="text-sm text-muted">Collect PDFs, web pages and notes in one place, ask questions across all of them and share the workspace with your team.</p>
        </div>
        {status?.enabled && !needsLogin && (
          <Button leftIcon={<Plus />} onClick={() => setCreating(true)}>
            New space
          </Button>
        )}
      </header>

      {status && !status.enabled ? (
        <SetupScreen status={status} />
      ) : needsLogin ? (
        <Card>
          <EmptyState icon={<Users />} title="Sign in to use Spaces" description="Spaces are saved to your account so you can come back to them and share them." action={<Link to="/login?next=/spaces" className="text-sm font-medium text-brand-700 underline dark:text-brand-300">Sign in</Link>} />
        </Card>
      ) : (
        <div className="space-y-8">
          {error && <ErrorNote>{error}</ErrorNote>}
          <section>
            <h2 className="text-eyebrow mb-3 text-muted">My spaces</h2>
            {mine === null ? (
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {[0, 1, 2].map((i) => (
                  <Skeleton key={i} className="h-32 rounded-2xl" />
                ))}
              </div>
            ) : mine.length === 0 ? (
              <Card>
                <EmptyState icon={<Sparkles />} title="No spaces yet" description="Create a space for a project, a deal or a course and add its documents." action={<Button size="sm" leftIcon={<Plus />} onClick={() => setCreating(true)}>Create a space</Button>} />
              </Card>
            ) : (
              <SpaceGrid spaces={mine} />
            )}
          </section>
          {shared.length > 0 && (
            <section>
              <h2 className="text-eyebrow mb-3 text-muted">Shared with me</h2>
              <SpaceGrid spaces={shared} />
            </section>
          )}
        </div>
      )}
      <CreateSpaceDialog
        open={creating}
        onClose={() => setCreating(false)}
        onCreated={(id) => {
          setCreating(false)
          navigate(`/spaces/${id}`)
        }}
      />
    </div>
  )
}

function SpaceGrid({ spaces }: { spaces: Space[] }) {
  return (
    <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
      {spaces.map((s) => (
        <li key={s.id}>
          <Link to={`/spaces/${s.id}`} className="block h-full rounded-2xl focus-visible:outline-2 focus-visible:outline-brand-500">
            <Card interactive className="h-full" accent={s.theme.color}>
              <div className="flex items-start gap-3">
                <span className="grid size-10 shrink-0 place-items-center rounded-xl text-white" style={{ background: s.theme.color ?? '#2563eb' }}>
                  <FolderKanban size={18} aria-hidden="true" />
                </span>
                <div className="min-w-0 flex-1">
                  <p className="truncate font-semibold">{s.name}</p>
                  {s.description && <p className="text-sm text-muted line-clamp-2">{s.description}</p>}
                </div>
              </div>
              <div className="mt-3 flex flex-wrap items-center gap-2 text-xs text-muted">
                <span>
                  {s.sources} source{s.sources === 1 ? '' : 's'}
                </span>
                {s.shared && (
                  <Badge tone="info">
                    <Users size={11} className="me-1 inline" aria-hidden="true" />
                    Shared
                  </Badge>
                )}
                {s.role !== 'owner' && <Badge tone="neutral">{s.role}</Badge>}
                {s.role !== 'owner' && s.owner_name && <span>by {s.owner_name}</span>}
              </div>
            </Card>
          </Link>
        </li>
      ))}
    </ul>
  )
}

function CreateSpaceDialog({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: (id: string) => void }) {
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [color, setColor] = useState(COLORS[0])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const s = await spacesApi.create({ name, description, theme: { color } })
      setName('')
      setDescription('')
      onCreated(s.id)
    } catch (err) {
      if (!handleGatingError(err)) setError(errorText(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onClose={onClose} title="New space" description="A workspace for related documents.">
      <form onSubmit={(e) => void submit(e)} className="space-y-3">
        <label className="block">
          <span className={labelCls}>Name</span>
          <input autoFocus required value={name} onChange={(e) => setName(e.target.value)} maxLength={200} className={inputCls} placeholder="e.g. Supplier contracts 2027" />
        </label>
        <label className="block">
          <span className={labelCls}>Description</span>
          <textarea value={description} onChange={(e) => setDescription(e.target.value)} maxLength={4000} rows={2} className={inputCls} />
        </label>
        <fieldset>
          <legend className={labelCls}>Colour</legend>
          <div className="flex gap-2">
            {COLORS.map((c) => (
              <button key={c} type="button" onClick={() => setColor(c)} aria-label={`Colour ${c}`} aria-pressed={color === c} className={clsx('size-7 rounded-full ring-offset-2 ring-offset-surface', color === c && 'ring-2 ring-fg')} style={{ background: c }} />
            ))}
          </div>
        </fieldset>
        {error && <ErrorNote>{error}</ErrorNote>}
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={busy} disabled={!name.trim()}>
            Create
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
