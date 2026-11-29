/** Join a space through a share link (/spaces/join/:token). Rendered without the main layout. */
import { useEffect, useState, type FormEvent } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { FolderKanban, Lock } from 'lucide-react'
import { Button, Card, Skeleton } from '../../../components/ui'
import { useAuth } from '../../../lib/auth'
import { errorText, spacesApi } from './aiClient'
import { ErrorNote, inputCls } from './ui'
import { useT } from '../../../lib/i18n'

export default function JoinPage() {
  const t = useT()
  const { token = '' } = useParams()
  const navigate = useNavigate()
  const me = useAuth((s) => s.me)
  const [preview, setPreview] = useState<Awaited<ReturnType<typeof spacesApi.joinPreview>> | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    spacesApi
      .joinPreview(token)
      .then(setPreview)
      .catch((e: unknown) => setError(errorText(e)))
  }, [token])

  const signedOut = preview?.needs_login && !me?.user

  const join = async (e?: FormEvent) => {
    e?.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const r = await spacesApi.join(token, password)
      navigate(`/spaces/${r.space_id}`, { replace: true })
    } catch (err) {
      setError(errorText(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="grid min-h-dvh place-items-center bg-canvas px-4 py-10 text-fg">
      <Card className="w-full max-w-md">
        <div className="mb-4 flex items-center gap-3">
          <span className="grid size-11 place-items-center rounded-xl bg-brand-600 text-white">
            <FolderKanban size={20} aria-hidden="true" />
          </span>
          <div>
            <p className="text-xs text-muted">{t('ai.joinPage.folioPdfSpaces')}</p>
            <h1 className="text-lg font-semibold">{preview ? preview.space_name : t('ai.joinPage.joinASpace')}</h1>
          </div>
        </div>
        {!preview && !error && <Skeleton className="h-20 rounded-xl" />}
        {error && !preview && <ErrorNote>{error}</ErrorNote>}
        {preview && (
          <div className="space-y-4">
            <p className="text-sm text-muted">
              {preview.owner_name ?? t('ai.joinPage.someone')} {t('ai.joinPage.invitedYouToJoinAs')} <strong className="text-fg">{preview.role}</strong>.
            </p>
            {signedOut ? (
              <div className="space-y-2">
                <p className="text-sm">{t('ai.joinPage.signInOrCreateAn')}</p>
                <div className="flex gap-2">
                  <Link to={`/login?next=${encodeURIComponent(`/spaces/join/${token}`)}`} className="inline-flex h-10 items-center rounded-lg bg-brand-600 px-4 text-sm font-medium text-white hover:bg-brand-500">
                    {t('common.signIn')}
                  </Link>
                  <Link to={`/signup?next=${encodeURIComponent(`/spaces/join/${token}`)}`} className="inline-flex h-10 items-center rounded-lg border border-border-strong px-4 text-sm hover:bg-surface-2">
                    {t('ai.joinPage.createAccount')}
                  </Link>
                </div>
              </div>
            ) : (
              <form onSubmit={(e) => void join(e)} className="space-y-3">
                {preview.needs_password && (
                  <label className="block">
                    <span className="mb-1 flex items-center gap-1 text-xs font-medium text-muted">
                      <Lock size={12} aria-hidden="true" /> {t('common.password')}
                    </span>
                    <input type="password" required autoFocus value={password} onChange={(e) => setPassword(e.target.value)} className={inputCls} autoComplete="off" />
                  </label>
                )}
                {error && <ErrorNote>{error}</ErrorNote>}
                <Button type="submit" block loading={busy}>
                  {t('ai.joinPage.joinSpace')}
                </Button>
              </form>
            )}
          </div>
        )}
        <p className="mt-6 text-center text-xs text-muted">
          <Link to="/" className="hover:underline">
            {t('ai.joinPage.goToFolioPdf')}
          </Link>
        </p>
      </Card>
    </main>
  )
}
