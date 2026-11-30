/**
 * The blocking "you've used your free PDF" screen for signed-out visitors on the hosted website.
 * Opens on any 403 trial refusal (lib/trial.ts); mounted once next to <UpgradeDialog />.
 */
import { useEffect } from 'react'
import { Gift, LogIn, UserPlus, X } from 'lucide-react'
import { useAuth } from '../lib/auth'
import { useCheckout } from '../lib/paddle'
import { formatTrialDate, useTrial, type TrialGate } from '../lib/trial'
import { useT } from '../lib/i18n'
import { Button, Dialog } from './ui'
import { TrialPrivacyNotice } from './TrialBanner'

function titleKey(g: TrialGate) {
  if (g.code === 'trial_other_document') return 'trial.gateOtherTitle' as const
  if (g.code === 'trial_unavailable') return 'trial.gateUnavailableTitle' as const
  return 'trial.gateUsedTitle' as const
}

export default function TrialGateDialog() {
  const t = useT()
  const gate = useTrial((s) => s.gate)
  const close = useTrial((s) => s.closeGate)
  const openAuth = useCheckout((s) => s.openAuth)
  const signedIn = useAuth((s) => !!s.me?.user)

  // Signing in (or up) lifts the gate: the account's own plan applies from then on.
  useEffect(() => {
    if (signedIn && gate) close()
  }, [signedIn, gate, close])

  const date = formatTrialDate(gate?.retryAfter, t.lang)
  const go = (mode: 'signup' | 'signin') => {
    close()
    openAuth(mode)
  }
  return (
    <Dialog open={!!gate && !signedIn} onClose={close} bare size="sm" aria-label={gate ? t(titleKey(gate)) : undefined}>
      {gate && (
        <div className="relative px-6 pt-7 pb-6 text-center">
          <button type="button" onClick={close} className="absolute top-3 right-3 rounded-md p-1.5 text-muted transition hover:bg-surface-2 hover:text-fg" aria-label={t('common.close')}>
            <X size={16} />
          </button>
          <span className="mx-auto grid size-12 place-items-center rounded-2xl bg-[color-mix(in_oklab,var(--color-brand-500)_14%,transparent)] text-brand-600 dark:text-brand-300">
            <Gift size={24} aria-hidden="true" />
          </span>
          <h2 className="text-title mt-4 text-xl">{t(titleKey(gate))}</h2>
          <p className="mt-2 text-sm leading-relaxed text-muted">
            {gate.code === 'trial_other_document' ? t('trial.gateOtherBody') : t('trial.gateUsedBody')}
            {gate.code === 'trial_used' && date && <> {t('trial.gateComeBack', { date })}</>}
          </p>
          <p className="mt-2 text-xs text-muted">{t('trial.gateFreePlan')}</p>
          <div className="mt-5 flex flex-col gap-2">
            <Button size="lg" block leftIcon={<UserPlus />} onClick={() => go('signup')}>
              {t('trial.signUpFree')}
            </Button>
            <Button size="lg" block variant="secondary" leftIcon={<LogIn />} onClick={() => go('signin')}>
              {t('trial.signIn')}
            </Button>
          </div>
          <TrialPrivacyNotice className="mt-4" />
        </div>
      )}
    </Dialog>
  )
}
