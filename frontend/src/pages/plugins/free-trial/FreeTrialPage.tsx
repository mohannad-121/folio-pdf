import { useEffect } from 'react'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { Gift, LogIn, ShieldCheck, UserPlus } from 'lucide-react'
import { useAuth } from '../../../lib/auth'
import { useCheckout } from '../../../lib/paddle'
import { formatTrialDate, useTrial } from '../../../lib/trial'
import { useT } from '../../../lib/i18n'
import { Button } from '../../../components/ui'

export default function FreeTrialPage() {
  const t = useT()
  const [params] = useSearchParams()
  const { hash } = useLocation()
  const me = useAuth((s) => s.me)
  const status = useTrial((s) => s.status)
  const refresh = useTrial((s) => s.refresh)
  const openAuth = useCheckout((s) => s.openAuth)
  const signedIn = !!me?.user

  useEffect(() => {
    void refresh()
  }, [refresh])

  useEffect(() => {
    if (hash) document.getElementById(hash.slice(1))?.scrollIntoView()
  }, [hash])

  const used = !signedIn && (status?.state === 'used' || params.get('state') === 'used')
  const date = formatTrialDate(status?.retry_after, t.lang)
  const days = status?.window_days ?? 14
  const hours = status?.session_hours ?? 3

  return (
    <div className="mx-auto max-w-3xl px-4 py-10">
      <section className="rounded-3xl border border-border bg-surface p-6 shadow-card sm:p-8">
        <span className="grid size-12 place-items-center rounded-2xl bg-[color-mix(in_oklab,var(--color-brand-500)_14%,transparent)] text-brand-600 dark:text-brand-300">
          <Gift size={24} aria-hidden="true" />
        </span>
        <h1 className="text-title mt-4 text-2xl sm:text-3xl">{used ? t('trial.gateUsedTitle') : t('trial.pageTitle')}</h1>
        <p className="mt-3 text-[15px] leading-relaxed text-muted">
          {signedIn ? t('trial.pageSignedIn') : used ? t('trial.gateUsedBody') : t('trial.pageIntro', { hours })}
          {used && date && <> {t('trial.gateComeBack', { date })}</>}
        </p>
        {!signedIn && (
          <div className="mt-6 flex flex-col gap-2 sm:flex-row">
            <Button size="lg" leftIcon={<UserPlus />} onClick={() => openAuth('signup')}>
              {t('trial.signUpFree')}
            </Button>
            <Button size="lg" variant="secondary" leftIcon={<LogIn />} onClick={() => openAuth('signin')}>
              {t('trial.signIn')}
            </Button>
            {!used && (
              <Link to="/" className="inline-flex h-12 items-center justify-center rounded-xl px-4 text-sm font-medium text-muted transition hover:bg-surface-2 hover:text-fg">
                {t('trial.pageTry')}
              </Link>
            )}
          </div>
        )}
      </section>

      <section id="device-identifier" className="mt-8 scroll-mt-24 rounded-3xl border border-border bg-surface p-6 sm:p-8">
        <h2 className="text-title flex items-center gap-2 text-xl">
          <ShieldCheck size={20} className="text-brand-600 dark:text-brand-300" aria-hidden="true" /> {t('trial.privacyTitle')}
        </h2>
        <p className="mt-3 text-sm leading-relaxed text-muted">{t('trial.privacyIntro')}</p>
        <ul className="mt-3 list-disc space-y-2 ps-5 text-sm leading-relaxed text-muted">
          <li>{t('trial.privacyDevice')}</li>
          <li>{t('trial.privacyFingerprint')}</li>
          <li>{t('trial.privacyIp')}</li>
        </ul>
        <p className="mt-3 text-sm leading-relaxed text-muted">{t('trial.privacyStorage', { days })}</p>
        <p className="mt-3 text-sm leading-relaxed text-muted">{t('trial.privacySignedIn')}</p>
      </section>
    </div>
  )
}
