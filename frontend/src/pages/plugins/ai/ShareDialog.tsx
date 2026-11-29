/** Share a space: invite people with roles, share links (role / expiry / password), access requests. */
import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { Copy, Link as LinkIcon, Mail, Trash, UserPlus } from 'lucide-react'
import { Badge, Button, Dialog, Segmented, toast } from '../../../components/ui'
import { errorText, spacesApi, type AccessRequest, type Member, type Role, type ShareLink } from './aiClient'
import { ErrorNote, inputCls, labelCls } from './ui'

const ROLES: { value: Role; label: string; hint: string }[] = [
  { value: 'viewer', label: 'Viewer', hint: 'Read and ask questions' },
  { value: 'reviewer', label: 'Reviewer', hint: 'Viewer + comment' },
  { value: 'contributor', label: 'Contributor', hint: 'Reviewer + add sources, notes, overview' },
]

function RoleSelect({ value, onChange, label }: { value: Role; onChange: (r: Role) => void; label: string }) {
  return (
    <select aria-label={label} value={value} onChange={(e) => onChange(e.target.value as Role)} className="h-9 rounded-lg border border-border-strong bg-surface px-2 text-sm">
      {ROLES.map((r) => (
        <option key={r.value} value={r.value} title={r.hint}>
          {r.label}
        </option>
      ))}
    </select>
  )
}

async function copyText(text: string) {
  try {
    await navigator.clipboard.writeText(text)
    toast.success('Link copied')
  } catch {
    toast.error('Copy failed', text)
  }
}

export default function ShareDialog({ spaceId, open, onClose, onChanged }: { spaceId: string; open: boolean; onClose: () => void; onChanged?: () => void }) {
  const [tab, setTab] = useState<'people' | 'links' | 'requests'>('people')
  const [members, setMembers] = useState<Member[]>([])
  const [links, setLinks] = useState<ShareLink[]>([])
  const [requests, setRequests] = useState<AccessRequest[]>([])
  const [error, setError] = useState<string | null>(null)
  const [email, setEmail] = useState('')
  const [role, setRole] = useState<Role>('viewer')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const [lastInvite, setLastInvite] = useState<{ link: string; delivered: boolean; email: string } | null>(null)
  const [linkRole, setLinkRole] = useState<Role>('viewer')
  const [days, setDays] = useState('')
  const [password, setPassword] = useState('')
  const [newLink, setNewLink] = useState<ShareLink | null>(null)

  const load = useCallback(async () => {
    try {
      const [m, l, r] = await Promise.all([spacesApi.members(spaceId), spacesApi.links(spaceId), spacesApi.accessRequests(spaceId)])
      setMembers(m.members)
      setLinks(l.links)
      setRequests(r.requests)
      setError(null)
    } catch (e) {
      setError(errorText(e))
    }
  }, [spaceId])

  useEffect(() => {
    if (open) void load()
  }, [open, load])

  const act = async (fn: () => Promise<unknown>, ok?: string) => {
    try {
      await fn()
      if (ok) toast.success(ok)
      await load()
      onChanged?.()
    } catch (e) {
      toast.error('Something went wrong', errorText(e))
    }
  }

  const invite = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true)
    try {
      const r = await spacesApi.invite(spaceId, { email, role, message })
      setLastInvite({ link: r.link, delivered: r.delivered, email })
      setEmail('')
      setMessage('')
      await load()
      onChanged?.()
    } catch (err) {
      toast.error('Could not invite', errorText(err))
    } finally {
      setBusy(false)
    }
  }

  const createLink = async () => {
    setBusy(true)
    try {
      const l = await spacesApi.createLink(spaceId, { role: linkRole, expires_in_days: days ? Number(days) : null, password: password || null })
      setNewLink(l)
      setPassword('')
      await load()
    } catch (e) {
      toast.error('Could not create the link', errorText(e))
    } finally {
      setBusy(false)
    }
  }

  const pending = requests.filter((r) => r.status === 'pending')

  return (
    <Dialog open={open} onClose={onClose} title="Share this space" size="lg">
      <Segmented
        value={tab}
        onChange={setTab}
        aria-label="Sharing"
        size="sm"
        className="mb-4"
        options={[
          { value: 'people', label: 'People' },
          { value: 'links', label: 'Links' },
          { value: 'requests', label: pending.length ? `Requests (${pending.length})` : 'Requests' },
        ]}
      />
      {error && <ErrorNote className="mb-3">{error}</ErrorNote>}

      {tab === 'people' && (
        <div className="space-y-4">
          <form onSubmit={(e) => void invite(e)} className="space-y-2">
            <div className="flex flex-wrap gap-2">
              <input type="email" required value={email} onChange={(e) => setEmail(e.target.value)} placeholder="name@example.com" aria-label="E-mail address" className={`${inputCls} min-w-0 flex-1`} />
              <RoleSelect value={role} onChange={setRole} label="Role for the invitation" />
              <Button type="submit" leftIcon={<UserPlus />} loading={busy}>
                Invite
              </Button>
            </div>
            <input value={message} onChange={(e) => setMessage(e.target.value)} maxLength={2000} placeholder="Add a message (optional)" aria-label="Message" className={inputCls} />
          </form>
          {lastInvite && (
            <div className="flex flex-wrap items-center gap-2 rounded-lg bg-surface-2 p-2 text-xs">
              <Mail size={14} aria-hidden="true" />
              <span className="min-w-0 flex-1">{lastInvite.delivered ? `Invitation e-mailed to ${lastInvite.email}.` : `E-mail is not set up on this server. Send ${lastInvite.email} this link:`}</span>
              {!lastInvite.delivered && (
                <Button size="xs" variant="secondary" leftIcon={<Copy />} onClick={() => void copyText(lastInvite.link)}>
                  Copy link
                </Button>
              )}
            </div>
          )}
          <ul className="divide-y divide-border rounded-xl border border-border">
            {members.length === 0 && <li className="p-3 text-sm text-muted">Only you have access.</li>}
            {members.map((m) => (
              <li key={m.id} className="flex flex-wrap items-center gap-2 p-2.5">
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm font-medium">{m.name || m.email}</p>
                  <p className="truncate text-xs text-muted">
                    {m.name ? m.email : ''} {m.accepted ? '' : '· invited'} {m.via !== 'invite' ? `· via ${m.via}` : ''}
                  </p>
                </div>
                <RoleSelect value={m.role} onChange={(r) => void act(() => spacesApi.changeRole(spaceId, m.id, r), 'Role updated')} label={`Role of ${m.email}`} />
                <Button size="sm" variant="ghost" aria-label={`Remove ${m.email}`} onClick={() => void act(() => spacesApi.removeMember(spaceId, m.id), 'Removed')}>
                  <Trash size={14} />
                </Button>
              </li>
            ))}
          </ul>
          {members.length > 0 && (
            <Button
              size="sm"
              variant="danger"
              onClick={() => {
                if (window.confirm('Remove everyone and revoke all links?')) void act(() => spacesApi.unshare(spaceId), 'The space is private again')
              }}
            >
              Stop sharing
            </Button>
          )}
        </div>
      )}

      {tab === 'links' && (
        <div className="space-y-4">
          <div className="grid gap-2 sm:grid-cols-[auto_1fr_1fr_auto] sm:items-end">
            <label>
              <span className={labelCls}>Role</span>
              <RoleSelect value={linkRole} onChange={setLinkRole} label="Role for link" />
            </label>
            <label>
              <span className={labelCls}>Expires after (days)</span>
              <input type="number" min={1} max={365} value={days} onChange={(e) => setDays(e.target.value)} placeholder="Never" className={inputCls} />
            </label>
            <label>
              <span className={labelCls}>Password (optional)</span>
              <input type="password" autoComplete="new-password" minLength={4} value={password} onChange={(e) => setPassword(e.target.value)} className={inputCls} />
            </label>
            <Button leftIcon={<LinkIcon />} onClick={() => void createLink()} loading={busy} disabled={password.length > 0 && password.length < 4}>
              Create link
            </Button>
          </div>
          {newLink?.url && (
            <div className="flex flex-wrap items-center gap-2 rounded-lg bg-emerald-50 p-2 text-xs dark:bg-emerald-500/10">
              <code className="min-w-0 flex-1 truncate">{newLink.url}</code>
              <Button size="xs" variant="secondary" leftIcon={<Copy />} onClick={() => void copyText(newLink.url!)}>
                Copy
              </Button>
              <span className="w-full text-muted">Copy it now: for security the full link is shown only once.</span>
            </div>
          )}
          <ul className="divide-y divide-border rounded-xl border border-border">
            {links.length === 0 && <li className="p-3 text-sm text-muted">No share links.</li>}
            {links.map((l) => (
              <li key={l.id} className="flex flex-wrap items-center gap-2 p-2.5 text-sm">
                <code className="text-xs text-muted">{l.hint}…</code>
                <Badge tone={l.state === 'active' ? 'success' : 'neutral'}>{l.state}</Badge>
                <span className="text-xs text-muted">
                  {l.role} · {l.uses} join{l.uses === 1 ? '' : 's'}
                  {l.expires_at ? ` · expires ${new Date(l.expires_at).toLocaleDateString()}` : ''}
                  {l.has_password ? ' · password' : ''}
                </span>
                {l.state === 'active' && (
                  <Button size="xs" variant="ghost" className="ms-auto" onClick={() => void act(() => spacesApi.revokeLink(spaceId, l.id), 'Link revoked')}>
                    Revoke
                  </Button>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {tab === 'requests' && (
        <ul className="divide-y divide-border rounded-xl border border-border">
          {requests.length === 0 && <li className="p-3 text-sm text-muted">No access requests.</li>}
          {requests.map((r) => (
            <li key={r.id} className="flex flex-wrap items-center gap-2 p-2.5">
              <div className="min-w-0 flex-1">
                <p className="text-sm font-medium">{r.name || r.email}</p>
                <p className="text-xs text-muted">
                  {r.email} · wants {r.role}
                  {r.message ? ` · “${r.message}”` : ''}
                </p>
              </div>
              {r.status === 'pending' ? (
                <>
                  <Button size="xs" onClick={() => void act(() => spacesApi.approve(spaceId, r.id), 'Approved')}>
                    Approve
                  </Button>
                  <Button size="xs" variant="ghost" onClick={() => void act(() => spacesApi.decline(spaceId, r.id), 'Declined')}>
                    Decline
                  </Button>
                </>
              ) : (
                <Badge tone={r.status === 'approved' ? 'success' : 'neutral'}>{r.status}</Badge>
              )}
            </li>
          ))}
        </ul>
      )}
    </Dialog>
  )
}
