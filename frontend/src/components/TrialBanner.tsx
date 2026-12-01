/**
 * Free-trial strip for signed-out visitors on the hosted website (viewer and tool pages):
 * "edit and download 1 PDF" before use, "your free PDF" during the session, and a sign-up prompt
 * once it is used. Renders nothing anywhere else (signed in, self-hosted, desktop).
 */
import { useEffect } from 'react'
import { Link } from 'react-router-dom'
import { Gift, LogIn, Timer, UserPlus } from 'lucide-react'
import clsx from 'clsx'
import { useAuth } from '../lib/auth'
import { useCheckout } from '../lib/paddle'
import { useTrial } from '../lib/trial'
import { useT } from '../lib/i18n'

function formatTime(iso: string | null | undefined, lang?: string): string | null {
  if (!iso) return null
  const d = new Date(iso)
  if (!Number.isFinite(d.getTime())) return null
  return d.toLocaleTimeString(lang, { hour: 'numeric', minute: '2-digit' })
}

/** "We use a device identifier to limit the free trial." with a link to the privacy note. */
export function TrialPrivacyNotice({ className }: { className?: string }) {
  const t = useT()
  return (
    <p className={clsx('text-xs text-muted', className)}>
      {t('trial.notice')}{' '}
      <Link to="/free-trial#device-identifier" className="underline underline-offset-2 hover:text-fg">
        {t('trial.noticeLink')}
      </Link>
    </p>
  )
}

/**
 * `locked`: the document on screen is not the trial's PDF (the free PDF went to another file),
 * so the strip asks to sign up for this one instead of talking about the free PDF.
 */
export default function TrialBanner({ className, locked = false }: { className?: string; locked?: boolean }) {
  const t = useT()
  const me = useAuth((s) => s.me)
  const status = useTrial((s) => s.status)
  const refresh = useTrial((s) => s.refresh)
  const openAuth = useCheckout((s) => s.openAuth)
  const signedOut = !!me && !me.user && !!me.billing_enabled

  useEffect(() => {
    if (signedOut) void refresh()
  }, [signedOut, refresh])

  if (!signedOut || !status?.enabled || !status.state) return null

  const used = status.state === 'used' || locked
  const active = status.state === 'active' && !locked
  const until = formatTime(status.session_ends_at, t.lang)
  return (
    <div className={clsx('space-y-1.5', className)} role="status">
      <div
        className={clsx(
          'flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border px-4 py-2.5 text-sm',
          used
            ? 'border-amber-200 bg-amber-50 text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-100'
            : 'border-[color-mix(in_oklab,var(--color-brand-500)_30%,var(--color-border))] bg-[color-mix(in_oklab,var(--color-brand-500)_7%,var(--color-surface))]',
        )}
      >
        {active ? <Timer size={16} className="shrink-0 text-brand-600 dark:text-brand-300" aria-hidden="true" /> : <Gift size={16} className={clsx('shrink-0', used ? '' : 'text-brand-600 dark:text-brand-300')} aria-hidden="true" />}
        <span className="min-w-0 flex-1 font-medium">
          {status.state === 'available' && !locked && t('trial.bannerAvailable')}
          {active && (until ? t('trial.bannerActiveUntil', { time: until }) : t('trial.bannerActive'))}
          {locked ? t('trial.bannerLocked') : used && t('trial.bannerUsed')}
        </span>
        {(used || active) && (
          <span className="flex shrink-0 items-center gap-2">
            <button type="button" onClick={() => openAuth('signup')} className="inline-flex items-center gap-1.5 rounded-lg bg-brand-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-brand-500">
              <UserPlus size={14} aria-hidden="true" /> {t('trial.signUp')}
            </button>
            {used && (
              <button type="button" onClick={() => openAuth('signin')} className="inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium transition hover:bg-surface-2">
                <LogIn size={14} aria-hidden="true" /> {t('trial.signIn')}
              </button>
            )}
          </span>
        )}
      </div>
      <TrialPrivacyNotice className="px-1" />
    </div>
  )
}
