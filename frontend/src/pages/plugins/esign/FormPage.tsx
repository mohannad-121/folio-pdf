/** Public web form (bare): the visitor verifies their email, then signs as the first participant. */
import { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { Globe, ShieldCheck } from 'lucide-react'
import { Button, Card, OtpInput, Skeleton } from '../../../components/ui'
import { brandLogoSrc, brandStyle, errorMessage, formGet, formStart, formVerify, saveSession } from './esignApi'
import { ErrorNote, FormRow, inputCls } from './ui'
import { useT } from '../../../lib/i18n'

type Info = Awaited<ReturnType<typeof formGet>>

export default function FormPage() {
  const t = useT()
  const { token = '' } = useParams()
  const navigate = useNavigate()
  const [info, setInfo] = useState<Info | null>(null)
  const [fatal, setFatal] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [email, setEmail] = useState('')
  const [name, setName] = useState('')
  const [password, setPassword] = useState('')
  const [verification, setVerification] = useState<{ id: string; to: string; delivered: boolean } | null>(null)
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const [shake, setShake] = useState(0)

  useEffect(() => {
    formGet(token).then(setInfo, (e: unknown) => setFatal(errorMessage(e)))
  }, [token])

  const start = async () => {
    setBusy(true)
    setError(null)
    try {
      const r = await formStart(token, email.trim(), name.trim(), password)
      setVerification({ id: r.verification_id, to: r.to, delivered: r.delivered })
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setBusy(false)
    }
  }
  const verify = async (value = code) => {
    if (!verification) return
    setBusy(true)
    setError(null)
    try {
      const r = await formVerify(token, verification.id, value)
      saveSession(r.token, r.session)
      navigate(r.sign_path, { replace: true })
    } catch (e) {
      setError(errorMessage(e))
      setShake((n) => n + 1)
      setCode('')
    } finally {
      setBusy(false)
    }
  }

  const branding = info?.branding
  const logo = brandLogoSrc(branding?.logo_url)
  const company = (branding?.company_name ?? '').trim()
  return (
    <div className="min-h-screen bg-surface-2 px-4 py-10 text-fg" style={brandStyle(branding?.accent_color) as React.CSSProperties | undefined}>
      <div className="mx-auto max-w-md">
        <div className="mb-4 flex items-center gap-2 border-b-2 border-b-brand-600 pb-3 text-sm font-semibold">
          {logo ? <img src={logo} alt={company || t('esign.formPage.senderLogo')} className="h-8 max-w-[12rem] object-contain" /> : <ShieldCheck size={18} className="text-brand-600" aria-hidden="true" />}
          {company ? <span className="truncate">{company}</span> : !logo && <span>AM PDF Editor</span>}
          <span className="font-normal text-muted">{t('esign.formPage.secureSigning')}</span>
        </div>
        {fatal ? (
          <ErrorNote>{fatal}</ErrorNote>
        ) : !info ? (
          <Skeleton className="h-72 w-full rounded-2xl" />
        ) : (
          <Card padding="lg" className="space-y-4">
            <div className="flex items-start gap-3">
              <span className="grid size-10 shrink-0 place-items-center rounded-full bg-brand-50 text-brand-600 dark:bg-brand-500/15 dark:text-brand-300">
                <Globe size={18} aria-hidden="true" />
              </span>
              <div>
                <h1 className="font-semibold">{info.name}</h1>
                <p className="text-sm text-muted">
                  {t('esign.formPage.fromSenderName', { sender_name: info.sender_name })}
                  {info.counter_signers ? t('esign.formPage.counterSignersCounterSignerValue', { counter_signers: info.counter_signers, value: info.counter_signers === 1 ? '' : 's' }) : ''}
                </p>
              </div>
            </div>
            {info.message && <p className="rounded-lg bg-surface-2 px-3 py-2 text-sm whitespace-pre-wrap">{info.message}</p>}
            {error && <ErrorNote>{error}</ErrorNote>}
            {!verification ? (
              <form
                className="space-y-3"
                onSubmit={(e) => {
                  e.preventDefault()
                  void start()
                }}
              >
                <FormRow label={t('esign.formPage.yourFullName')} htmlFor="wf-name">
                  <input id="wf-name" required className={inputCls} value={name} maxLength={200} onChange={(e) => setName(e.target.value)} autoComplete="name" />
                </FormRow>
                <FormRow label={t('esign.formPage.yourEmail')} htmlFor="wf-email" hint={t('esign.formPage.weSendACodeTo')}>
                  <input id="wf-email" type="email" required className={inputCls} value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="email" />
                </FormRow>
                {info.needs_password && (
                  <FormRow label={t('esign.formPage.formPassword')} htmlFor="wf-pass">
                    <input id="wf-pass" type="password" required className={inputCls} value={password} onChange={(e) => setPassword(e.target.value)} />
                  </FormRow>
                )}
                <Button type="submit" block loading={busy}>
                  {t('common.continue')}
                </Button>
              </form>
            ) : (
              <div className="space-y-4">
                <p className="text-sm text-muted">{t('esign.formPage.enterThe6DigitCode', { to: verification.to })}</p>
                {!verification.delivered && <p className="text-xs text-amber-700 dark:text-amber-300">{t('esign.formPage.theCodeCouldNotBe')}</p>}
                <OtpInput value={code} onChange={setCode} onComplete={(v) => void verify(v)} error={shake || undefined} autoFocus disabled={busy} />
                <div className="flex justify-between">
                  <Button variant="ghost" size="sm" onClick={() => setVerification(null)}>
                    {t('esign.formPage.changeEmail')}
                  </Button>
                  <Button size="sm" loading={busy} disabled={code.length !== 6} onClick={() => void verify()}>
                    {t('esign.formPage.verifyAndOpen')}
                  </Button>
                </div>
              </div>
            )}
          </Card>
        )}
      </div>
    </div>
  )
}
