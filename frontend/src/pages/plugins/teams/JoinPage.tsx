/** /teams/join/:token: accept an organization invitation. */
import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { CircleCheck, CircleX, KeyRound, LogIn, Users } from 'lucide-react'
import { Badge, Button, Card, Skeleton, toast } from '../../../components/ui'
import { useAccountsEnabled, useAuth } from '../../../lib/auth'
import { acceptInvitation, errorCode, errorMessage, fmtDate, previewInvitation, ROLE_HELP, ROLE_LABELS, type InvitePreview } from './teamsApi'

export default function JoinPage() {
  const { token = '' } = useParams()
  const navigate = useNavigate()
  const accounts = useAccountsEnabled()
  const me = useAuth((s) => s.me)
  const authLoading = useAuth((s) => s.loading)
  const signOut = useAuth((s) => s.signOut)
  const [preview, setPreview] = useState<InvitePreview | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [acceptError, setAcceptError] = useState<string | null>(null)

  useEffect(() => {
    let alive = true
    previewInvitation(token).then(
      (p) => alive && setPreview(p),
      (e: unknown) => alive && setError(errorMessage(e)),
    )
    return () => {
      alive = false
    }
  }, [token])

  const here = `/teams/join/${encodeURIComponent(token)}`
  const myEmail = me?.user?.email?.toLowerCase() ?? null
  const mismatch = !!(preview && myEmail && myEmail !== preview.email.toLowerCase())

  const accept = async () => {
    setBusy(true)
    setAcceptError(null)
    try {
      const r = await acceptInvitation(token)
      toast.success(r.already_member ? 'You are already a member' : `Welcome to ${r.org.name}`)
      navigate(`/teams?org=${encodeURIComponent(r.org.id)}`, { replace: true })
    } catch (e) {
      const code = errorCode(e)
      setAcceptError(code === 'sso_required' ? `${errorMessage(e)}` : errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="mx-auto max-w-md px-4 py-14 sm:py-20">
      <Card padding="lg" className="shadow-lift">
        {error ? (
          <div className="text-center">
            <CircleX className="mx-auto mb-3 text-red-500" size={36} aria-hidden="true" />
            <h1 className="text-lg font-semibold text-fg">Invitation not found</h1>
            <p className="mt-1 text-sm text-muted">{error}</p>
            <Link to="/" className="mt-5 inline-block text-sm font-medium text-brand-700 hover:underline dark:text-brand-300">
              Go to Folio
            </Link>
          </div>
        ) : !preview || authLoading ? (
          <div className="space-y-3" aria-busy="true" aria-label="Loading invitation">
            <Skeleton className="mx-auto size-12" round />
            <Skeleton className="h-6 w-3/4" />
            <Skeleton className="h-4 w-full" />
            <Skeleton className="h-10 w-full" />
          </div>
        ) : (
          <div>
            <div className="mb-5 flex flex-col items-center text-center">
              <span className="mb-3 grid size-12 place-items-center rounded-2xl bg-brand-50 text-brand-700 ring-1 ring-brand-200 dark:bg-brand-500/15 dark:text-brand-300 dark:ring-brand-500/30">
                <Users size={22} aria-hidden="true" />
              </span>
              <h1 className="text-xl font-semibold tracking-tight text-fg">Join {preview.org.name}</h1>
              <p className="mt-1 text-sm text-muted">
                {preview.invited_by ? `${preview.invited_by} invited ` : 'You were invited as '}
                <strong className="text-fg">{preview.email}</strong>.
              </p>
              <div className="mt-3 flex items-center gap-2">
                <Badge tone="brand">{ROLE_LABELS[preview.role]}</Badge>
                <span className="text-xs text-muted">{ROLE_HELP[preview.role]}</span>
              </div>
            </div>

            {preview.status !== 'pending' ? (
              <p role="alert" className="rounded-xl bg-amber-50 px-3 py-2 text-center text-sm text-amber-800 ring-1 ring-amber-200 dark:bg-amber-500/10 dark:text-amber-300 dark:ring-amber-500/30">
                {preview.status === 'expired' && `This invitation expired on ${fmtDate(preview.expires_at)}. Ask an admin to resend it.`}
                {preview.status === 'revoked' && 'This invitation was cancelled. Ask an admin for a new one.'}
                {preview.status === 'accepted' && 'This invitation has already been used.'}
              </p>
            ) : !accounts ? (
              <p className="text-center text-sm text-muted">Accounts are not enabled on this server.</p>
            ) : !me?.user ? (
              <div className="space-y-2">
                <p className="mb-3 text-center text-sm text-muted">Sign in or create an account with {preview.email} to accept.</p>
                {preview.sso && (
                  <Link to={`/sso?email=${encodeURIComponent(preview.email)}&next=${encodeURIComponent(here)}`} className="flex h-10 w-full items-center justify-center gap-2 rounded-lg bg-brand-600 text-sm font-medium text-white hover:bg-brand-500">
                    <KeyRound size={16} aria-hidden="true" /> Sign in with SSO
                  </Link>
                )}
                <Link to={`/login?next=${encodeURIComponent(here)}`} className={`flex h-10 w-full items-center justify-center gap-2 rounded-lg text-sm font-medium ${preview.sso ? 'border border-border-strong bg-surface text-fg hover:bg-surface-2' : 'bg-brand-600 text-white hover:bg-brand-500'}`}>
                  <LogIn size={16} aria-hidden="true" /> Sign in
                </Link>
                <Link to={`/signup?next=${encodeURIComponent(here)}`} className="flex h-10 w-full items-center justify-center rounded-lg text-sm font-medium text-brand-700 hover:underline dark:text-brand-300">
                  Create an account
                </Link>
              </div>
            ) : mismatch ? (
              <div className="space-y-3 text-center">
                <p role="alert" className="text-sm text-muted">
                  You're signed in as <strong className="text-fg">{me.user.email}</strong>, but this invitation is for <strong className="text-fg">{preview.email}</strong>.
                </p>
                <Button variant="secondary" block onClick={() => void signOut().then(() => navigate(`/login?next=${encodeURIComponent(here)}`))}>
                  Sign out and switch account
                </Button>
              </div>
            ) : (
              <div className="space-y-3">
                <Button block size="lg" leftIcon={<CircleCheck />} loading={busy} onClick={() => void accept()}>
                  Accept invitation
                </Button>
                {acceptError && (
                  <p role="alert" className="text-center text-sm text-red-600 dark:text-red-400">
                    {acceptError}{' '}
                    {acceptError.toLowerCase().includes('single sign-on') && (
                      <Link to={`/sso?email=${encodeURIComponent(preview.email)}&next=${encodeURIComponent(here)}`} className="font-medium underline">
                        Sign in with SSO
                      </Link>
                    )}
                  </p>
                )}
              </div>
            )}
          </div>
        )}
      </Card>
    </div>
  )
}
