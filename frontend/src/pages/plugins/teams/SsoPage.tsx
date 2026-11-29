/** /sso: enterprise sign-in. Looks up the email's domain, then hands off to Supabase SAML SSO. */
import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { ArrowRight, KeyRound } from 'lucide-react'
import { Button, Card } from '../../../components/ui'
import { EMAIL_RE } from '../../../lib/authErrors'
import { useAccountsEnabled, useAuth } from '../../../lib/auth'
import { getSupabase } from '../../../lib/supabase'
import { errorMessage, ssoLookup } from './teamsApi'
import { useT } from '../../../lib/i18n'

/** Only same-site paths are accepted as the post-login destination. */
function safeNext(v: string | null): string {
  return v && v.startsWith('/') && !v.startsWith('//') && !v.startsWith('/\\') ? v : '/teams'
}

export default function SsoPage() {
  const t = useT()
  const id = useId()
  const [params] = useSearchParams()
  const navigate = useNavigate()
  const accounts = useAccountsEnabled()
  const user = useAuth((s) => s.me?.user)
  const next = safeNext(params.get('next'))
  const [email, setEmail] = useState(params.get('email') ?? '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [noSso, setNoSso] = useState<string | null>(null)
  const redirected = useRef(false)

  // Coming back from the identity provider: supabase-js picks up the session, /me follows.
  useEffect(() => {
    if (user && !redirected.current && params.get('done') === '1') {
      redirected.current = true
      navigate(next, { replace: true })
    }
  }, [user, params, next, navigate])

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    const value = email.trim()
    if (!EMAIL_RE.test(value)) {
      setError(t('teams.ssoPage.enterYourWorkEmailAddress'))
      return
    }
    setBusy(true)
    setError(null)
    setNoSso(null)
    try {
      const r = await ssoLookup(value)
      if (!r.sso || !r.domain) {
        setNoSso(r.domain ?? value.split('@')[1] ?? '')
        return
      }
      const sb = await getSupabase()
      if (!sb) throw new Error(t('teams.ssoPage.accountsAreNotEnabledOn'))
      const redirectTo = `${window.location.origin}/sso?done=1&next=${encodeURIComponent(next)}`
      const { data, error: ssoError } = await sb.auth.signInWithSSO({ domain: r.domain, options: { redirectTo } })
      if (ssoError) throw ssoError
      if (data?.url) window.location.assign(data.url)
      else throw new Error(t('teams.ssoPage.theIdentityProviderDidNot'))
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="mx-auto max-w-md px-4 py-14 sm:py-20">
      <Card padding="lg" className="shadow-lift">
        <div className="mb-6 flex flex-col items-center text-center">
          <span className="mb-3 grid size-12 place-items-center rounded-2xl bg-brand-50 text-brand-700 ring-1 ring-brand-200 dark:bg-brand-500/15 dark:text-brand-300 dark:ring-brand-500/30">
            <KeyRound size={22} aria-hidden="true" />
          </span>
          <h1 className="text-xl font-semibold tracking-tight text-fg">{t('teams.ssoPage.signInWithSso')}</h1>
          <p className="mt-1 text-sm text-muted">{t('teams.ssoPage.useYourCompanysIdentityProvider')}</p>
        </div>
        {!accounts ? (
          <p className="text-center text-sm text-muted">{t('teams.ssoPage.accountsAreNotEnabledOn')}</p>
        ) : user && params.get('done') !== '1' ? (
          <div className="space-y-3 text-center text-sm text-muted">
            <p>
              {t('teams.ssoPage.youreSignedInAs')} <strong className="text-fg">{user.email}</strong>.
            </p>
            <Link to={next} className="font-medium text-brand-700 hover:underline dark:text-brand-300">
              {t('common.continue')}
            </Link>
          </div>
        ) : (
          <form onSubmit={submit} className="space-y-4" noValidate>
            <div>
              <label htmlFor={`${id}-email`} className="mb-1.5 block text-sm font-medium text-fg">
                {t('teams.ssoPage.workEmail')}
              </label>
              <input
                id={`${id}-email`}
                className="field h-11"
                type="email"
                autoComplete="email"
                inputMode="email"
                placeholder="you@company.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                aria-invalid={!!error || undefined}
                aria-describedby={error ? `${id}-err` : undefined}
                autoFocus
              />
            </div>
            {error && (
              <p id={`${id}-err`} role="alert" className="text-sm text-red-600 dark:text-red-400">
                {error}
              </p>
            )}
            {noSso !== null && (
              <p role="status" className="rounded-xl bg-surface-2 px-3 py-2 text-sm text-muted ring-1 ring-inset ring-border">
                {t('teams.ssoPage.singleSignOnIsntSet')} {noSso ? <strong className="text-fg">{noSso}</strong> : t('teams.ssoPage.thatDomain')}.{' '}
                <Link to={`/login?next=${encodeURIComponent(next)}`} className="font-medium text-brand-700 hover:underline dark:text-brand-300">
                  {t('teams.ssoPage.signInWithYourPassword')}
                </Link> {t('teams.ssoPage.instead')}
              </p>
            )}
            <Button type="submit" block size="lg" loading={busy} rightIcon={<ArrowRight />}>
              {t('common.continue')}
            </Button>
            <p className="text-center text-sm text-muted">
              <Link to={`/login?next=${encodeURIComponent(next)}`} className="hover:text-fg hover:underline">
                {t('teams.ssoPage.backToRegularSignIn')}
              </Link>
            </p>
          </form>
        )}
      </Card>
    </div>
  )
}
