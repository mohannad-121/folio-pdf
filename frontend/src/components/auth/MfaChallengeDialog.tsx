/**
 * Global "enter your authenticator code" dialog (opened through `requestMfa()` in lib/mfa.ts), plus
 * the organization MFA gate: when a team the user belongs to requires two-step verification, the
 * session must be verified (aal2) before the app can be used. Members without an authenticator are
 * walked through TOTP enrolment; members with one are asked for their code. Mounted once in Layout.
 */
import { useEffect, useState, type CSSProperties } from 'react'
import { LogOut, ShieldAlert, ShieldCheck } from 'lucide-react'
import { useAuth, useOrgMfaRequirement } from '../../lib/auth'
import { authErrorMessage } from '../../lib/authErrors'
import { useMfaChallenge } from '../../lib/mfa'
import { Button, Dialog, OtpInput } from '../ui'
import { ErrorNote, StepIcon } from './AuthBits'
import TotpSetup from './TotpSetup'
import { useT } from '../../lib/i18n'

export default function MfaChallengeDialog() {
  const t = useT()
  const open = useMfaChallenge((s) => s.open)
  const finish = useMfaChallenge((s) => s.finish)
  const [busy, setBusy] = useState(false)
  return (
    <>
      <Dialog open={open} onClose={() => !busy && finish(false)} bare size="sm" aria-label={t('cmp.auth.mfaChallengeDialog.twoFactorAuthentication')}>
        <Challenge busy={busy} setBusy={setBusy} />
      </Dialog>
      <OrgMfaGate suspended={open} />
    </>
  )
}

/** Blocks the app until an organization's two-step verification policy is met. */
function OrgMfaGate({ suspended }: { suspended: boolean }) {
  const t = useT()
  const orgNeed = useOrgMfaRequirement()
  // A 403 `mfa_enrollment_required` can arrive before /me reports the policy.
  const enrollRequired = useMfaChallenge((s) => s.enrollRequired)
  const setEnrollRequired = useMfaChallenge((s) => s.setEnrollRequired)
  const aal = useAuth((s) => s.aal)
  const signedIn = useAuth((s) => !!s.me?.user)
  const need = orgNeed === 'none' && enrollRequired && signedIn && aal !== 'aal2' ? 'enroll' : orgNeed
  useEffect(() => {
    if (enrollRequired && (aal === 'aal2' || !signedIn)) setEnrollRequired(false)
  }, [enrollRequired, aal, signedIn, setEnrollRequired])
  const listFactors = useAuth((s) => s.listFactors)
  const signOut = useAuth((s) => s.signOut)
  // The server may not know about factors (no admin key): ask Supabase which step applies.
  const [factorMode, setFactorMode] = useState<{ need: string; mode: 'enroll' | 'challenge' } | null>(null)
  useEffect(() => {
    let alive = true
    if (need !== 'none') {
      listFactors()
        .then((f) => alive && setFactorMode({ need, mode: f.some((x) => x.status === 'verified') ? 'challenge' : 'enroll' }))
        .catch(() => undefined)
    }
    return () => {
      alive = false
    }
  }, [need, listFactors])
  const mode = need === 'none' ? null : factorMode?.need === need ? factorMode.mode : need

  const open = need !== 'none' && mode !== null && !suspended
  return (
    <Dialog open={open} onClose={() => undefined} bare size={mode === 'enroll' ? 'md' : 'sm'} aria-label={t('cmp.auth.mfaChallengeDialog.twoStepVerificationRequired')}>
      <div className="relative" style={{ '--accent': 'var(--color-brand-500)' } as CSSProperties}>
        <div className="section-wash pointer-events-none absolute inset-x-0 top-0 h-36" aria-hidden="true" />
        <div className="relative px-6 pt-7 pb-6">
          <div className="flex flex-col items-center text-center">
            <StepIcon>
              <ShieldAlert />
            </StepIcon>
            <h2 className="text-title mt-4 text-xl">{t('cmp.auth.mfaChallengeDialog.twoStepVerificationRequired')}</h2>
            <p className="mt-1 text-sm text-muted">
              {mode === 'enroll'
                ? t('cmp.auth.mfaChallengeDialog.yourOrganizationRequiresAnAuthenticator')
                : t('cmp.auth.mfaChallengeDialog.yourOrganizationRequiresTwoStep')}
            </p>
          </div>
          <div className="mt-5">{mode === 'enroll' ? <TotpSetup onDone={() => setEnrollRequired(false)} doneLabel={t('common.continue')} /> : <GateChallenge />}</div>
          <div className="mt-4 flex justify-center">
            <Button variant="ghost" size="sm" leftIcon={<LogOut />} onClick={() => void signOut()}>
              {t('cmp.auth.mfaChallengeDialog.signOutInstead')}
            </Button>
          </div>
        </div>
      </div>
    </Dialog>
  )
}

function GateChallenge() {
  const t = useT()
  const challengeTotp = useAuth((s) => s.challengeTotp)
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [shake, setShake] = useState(0)
  const submit = async (value = code) => {
    if (value.length !== 6 || busy) return
    setBusy(true)
    setError(null)
    try {
      await challengeTotp(value)
    } catch (e) {
      setError(authErrorMessage(e))
      setCode('')
      setShake((n) => n + 1)
    } finally {
      setBusy(false)
    }
  }
  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault()
        void submit()
      }}
    >
      <OtpInput value={code} onChange={setCode} onComplete={(v) => void submit(v)} disabled={busy} error={error ? shake : undefined} autoFocus aria-label={t('common.authenticatorCode')} />
      <ErrorNote error={error} />
      <Button type="submit" block loading={busy} disabled={code.length !== 6}>
        {t('common.verify')}
      </Button>
    </form>
  )
}

/** Mounted fresh every time the dialog opens, so no state carries over. */
function Challenge({ busy, setBusy }: { busy: boolean; setBusy: (b: boolean) => void }) {
  const t = useT()
  const reason = useMfaChallenge((s) => s.reason)
  const finish = useMfaChallenge((s) => s.finish)
  const challengeTotp = useAuth((s) => s.challengeTotp)
  const [code, setCode] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [shake, setShake] = useState(0)

  const submit = async (value = code) => {
    if (value.length !== 6 || busy) return
    setBusy(true)
    setError(null)
    try {
      await challengeTotp(value)
      finish(true)
    } catch (e) {
      setError(authErrorMessage(e))
      setCode('')
      setShake((n) => n + 1)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="relative" style={{ '--accent': 'var(--color-brand-500)' } as CSSProperties}>
        <div className="section-wash pointer-events-none absolute inset-x-0 top-0 h-36" aria-hidden="true" />
        <form
          className="relative space-y-5 px-6 pt-7 pb-6"
          onSubmit={(e) => {
            e.preventDefault()
            void submit()
          }}
        >
          <div className="flex flex-col items-center text-center">
            <StepIcon>
              <ShieldCheck />
            </StepIcon>
            <h2 className="text-title mt-4 text-xl">{t('cmp.auth.mfaChallengeDialog.twoFactorAuthentication')}</h2>
            <p className="mt-1 text-sm text-muted">{reason ?? t('cmp.auth.mfaChallengeDialog.thisActionNeedsAnExtra')} {t('cmp.auth.mfaChallengeDialog.openGoogleAuthenticatorOrYour')}</p>
          </div>
          <OtpInput value={code} onChange={setCode} onComplete={(v) => void submit(v)} disabled={busy} error={error ? shake : undefined} autoFocus aria-label={t('common.authenticatorCode')} />
          <ErrorNote error={error} />
          <div className="flex gap-2">
            <Button variant="ghost" block onClick={() => finish(false)} disabled={busy}>
              {t('common.cancel')}
            </Button>
            <Button type="submit" block loading={busy} disabled={code.length !== 6}>
              {t('common.verify')}
            </Button>
          </div>
        </form>
      </div>
  )
}
