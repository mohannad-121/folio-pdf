/**
 * Desktop app: library sync with the signed-in account (lib/librarySync.ts). Shows
 * "Synced · Syncing… · Offline · N not synced (storage full)" with a "Sync now" action, asks before
 * uploading another account's documents, and invites signed-out users to sign in.
 */
import { AlertTriangle, Cloud, CloudOff, RefreshCw } from 'lucide-react'
import clsx from 'clsx'
import { Button } from '../../../components/ui'
import { useAuth } from '../../../lib/auth'
import { useCheckout } from '../../../lib/paddle'
import { confirmLibraryUpload, runLibrarySync, useLibrarySync, type LibrarySyncStatus } from '../../../lib/librarySync'
import { useT, type TFunction } from '../../../lib/i18n'

function when(iso: string | null | undefined): string {
  if (!iso) return ''
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

function line(t: TFunction, s: LibrarySyncStatus | null): { text: string; tone: 'ok' | 'busy' | 'warn' } {
  if (!s || s.state === 'idle' || s.state === 'syncing') return { text: t('library.sync.syncing'), tone: 'busy' }
  if (s.state === 'offline' || s.state === 'waiting') return { text: t('library.sync.offline'), tone: 'warn' }
  if (s.state === 'error') return { text: t('library.sync.problem'), tone: 'warn' }
  const at = when(s.last_sync)
  return { text: at ? t('library.sync.syncedAt', { when: at }) : t('library.sync.synced'), tone: 'ok' }
}

export default function SyncStatus({ className }: { className?: string }) {
  const t = useT()
  const user = useAuth((s) => s.me?.user ?? null)
  const openAuth = useCheckout((s) => s.openAuth)
  const status = useLibrarySync((s) => s.status)
  const busy = useLibrarySync((s) => s.busy)

  const box = clsx('rounded-xl border border-border bg-surface p-3 text-xs', className)

  if (!user) {
    return (
      <div className={box}>
        <div className="mb-2 flex items-start gap-2 text-muted">
          <Cloud size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
          <span>{t('library.sync.signInToSync')}</span>
        </div>
        <Button size="sm" variant="secondary" block onClick={() => openAuth('signin')}>
          {t('common.signIn')}
        </Button>
      </div>
    )
  }

  const { text, tone } = line(t, status)
  const notSynced = status?.not_synced ?? []
  const full = notSynced.filter((x) => x.reason === 'quota_exceeded').length
  const other = notSynced.length - full
  const ask = status?.needs_confirmation
  const Icon = tone === 'warn' ? CloudOff : Cloud

  return (
    <div className={box} aria-live="polite">
      <div className="flex items-center gap-2">
        <Icon size={14} className={clsx('shrink-0', tone === 'ok' ? 'text-emerald-600 dark:text-emerald-400' : tone === 'warn' ? 'text-amber-600 dark:text-amber-400' : 'text-muted')} aria-hidden="true" />
        <span role="status" className="min-w-0 flex-1 truncate font-medium text-fg" title={status?.message ?? undefined}>
          {text}
        </span>
        <Button
          size="sm"
          variant="ghost"
          className="px-1.5"
          aria-label={t('library.sync.syncNow')}
          title={t('library.sync.syncNow')}
          loading={busy}
          onClick={() => void runLibrarySync('manual')}
        >
          <RefreshCw size={14} className={clsx(tone === 'busy' && 'animate-spin motion-reduce:animate-none')} />
        </Button>
      </div>
      {status?.account?.email && <div className="mt-1 truncate text-muted">{t('library.sync.account', { email: status.account.email })}</div>}
      {full > 0 && (
        <div className="mt-1 flex items-start gap-1.5 text-amber-700 dark:text-amber-300" title={notSynced.map((x) => x.name).join('\n')}>
          <AlertTriangle size={12} className="mt-0.5 shrink-0" aria-hidden="true" />
          <span>{t('library.sync.notSyncedStorageFull', { count: full })}</span>
        </div>
      )}
      {other > 0 && (
        <div className="mt-1 flex items-start gap-1.5 text-amber-700 dark:text-amber-300" title={notSynced.map((x) => x.name).join('\n')}>
          <AlertTriangle size={12} className="mt-0.5 shrink-0" aria-hidden="true" />
          <span>{t('library.sync.notSynced', { count: other })}</span>
        </div>
      )}
      {ask && ask.count > 0 && (
        <div className="mt-3 rounded-lg border border-brand-500/40 bg-brand-50/60 p-2.5 dark:bg-brand-500/10" role="alertdialog" aria-label={t('library.sync.confirmTitle', { count: ask.count, email: ask.email })}>
          <p className="font-medium text-fg">{t('library.sync.confirmTitle', { count: ask.count, email: ask.email })}</p>
          <p className="mt-1 text-muted">{t('library.sync.confirmBody')}</p>
          <div className="mt-2 flex flex-wrap gap-2">
            <Button size="sm" onClick={() => void confirmLibraryUpload(true)}>
              {t('library.sync.upload')}
            </Button>
            <Button size="sm" variant="secondary" onClick={() => void confirmLibraryUpload(false)}>
              {t('library.sync.keepLocal')}
            </Button>
          </div>
        </div>
      )}
    </div>
  )
}
