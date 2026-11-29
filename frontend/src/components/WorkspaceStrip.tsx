/**
 * Home page workspace: for signed-in users (or everyone on a server without accounts) a strip
 * with the most recent library documents, agreements waiting for your signature and unread
 * notifications; for everyone, tiles for the workspace services (library, e-sign, AI, cloud...).
 * Every service is optional: a piece whose API fails or whose plugin is missing is left out.
 */
import { useEffect, useState, type CSSProperties, type ReactNode } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { motion, useReducedMotion } from 'motion/react'
import { ArrowRight, Bell, FilePen, Library } from 'lucide-react'
import clsx from 'clsx'
import { useLang, useT, type MessageKey } from '../lib/i18n'
import { PLUGIN_ROUTES } from '../lib/plugins'
import { staggerContainer, staggerItem } from '../lib/motion'
import { errorMessage, listRecent, openDocument, viewerPath, type LibraryDoc } from '../lib/libraryClient'
import { useLibraryAccess } from './services/access'
import DocThumb from './services/Thumb'
import { hasOptional, loadOptional } from './services/optional'
import { relativeTime } from './services/relativeTime'
import Icon3D, { type Palette } from './Icon3D'
import { Skeleton, toast } from './ui'

const hasRoute = (path: string) => PLUGIN_ROUTES.some((r) => r.path === path)

export function WorkspaceStrip() {
  const access = useLibraryAccess()
  if (access !== 'ok') return null
  return <Strip />
}

function Strip() {
  const t = useT()
  const navigate = useNavigate()
  const reduce = useReducedMotion()
  const [recent, setRecent] = useState<LibraryDoc[] | null>(null)
  const [waiting, setWaiting] = useState<number | null>(null)
  const [unread, setUnread] = useState<number | null>(null)
  const [opening, setOpening] = useState<string | null>(null)
  const lang = useLang((s) => s.lang)

  useEffect(() => {
    let live = true
    listRecent(6).then(
      (d) => live && setRecent(d.filter((x) => !x.trashed_at)),
      () => live && setRecent([]),
    )
    if (hasRoute('esign')) {
      void loadOptional('esign')
        .then((m) => m.getInbox())
        .then(
          (r) => live && setWaiting(r.items.length),
          () => live && setWaiting(null),
        )
    }
    if (hasOptional('notifications')) {
      void loadOptional('notifications')
        .then((m) => m.unreadCount())
        .then(
          (r) => live && setUnread(r.unread),
          () => live && setUnread(null),
        )
    }
    return () => {
      live = false
    }
  }, [])

  const open = async (d: LibraryDoc) => {
    setOpening(d.id)
    try {
      const f = await openDocument(d.id)
      navigate(viewerPath(f, d.id))
    } catch (e) {
      toast.error(t('svc.libOpenFailed'), errorMessage(e))
    } finally {
      setOpening(null)
    }
  }

  return (
    <section aria-labelledby="workspace-h" className="mx-auto mt-8 max-w-7xl px-4">
      <div className="mb-3 flex items-center gap-2">
        <h2 id="workspace-h" className="text-sm font-semibold text-fg">
          {t('ws.title')}
        </h2>
        <Link to="/library" className="ms-auto inline-flex items-center gap-1 text-xs font-medium text-brand-700 hover:underline dark:text-brand-300">
          {t('svc.openLibrary')} <ArrowRight size={13} className="rtl:-scale-x-100" aria-hidden="true" />
        </Link>
      </div>
      <motion.div variants={reduce ? undefined : staggerContainer(0.05)} initial={reduce ? false : 'initial'} animate="animate" className="grid gap-3 lg:grid-cols-[1fr_auto]">
        <motion.div variants={reduce ? undefined : staggerItem} className="min-w-0 rounded-2xl border border-border bg-surface p-3 shadow-card">
          <div className="mb-2 flex items-center gap-2 px-1 text-xs font-semibold text-muted">
            <Library size={14} aria-hidden="true" /> {t('ws.recent')}
          </div>
          {!recent ? (
            <div className="flex gap-2">
              {[0, 1, 2].map((i) => (
                <Skeleton key={i} className="h-16 w-52 shrink-0 rounded-xl" />
              ))}
            </div>
          ) : recent.length === 0 ? (
            <p className="px-1 py-3 text-sm text-muted">
              {t('ws.recentEmpty')}{' '}
              <Link to="/library" className="font-medium text-brand-700 hover:underline dark:text-brand-300">
                {t('svc.openLibrary')}
              </Link>
            </p>
          ) : (
            <ul className="flex gap-2 overflow-x-auto pb-1 [scrollbar-width:thin]">
              {recent.map((d) => (
                <li key={d.id}>
                  <button
                    type="button"
                    onClick={() => void open(d)}
                    disabled={opening === d.id}
                    aria-busy={opening === d.id || undefined}
                    title={d.name}
                    className="flex w-56 shrink-0 items-center gap-2.5 rounded-xl border border-border bg-surface px-2.5 py-2 text-start transition hover:border-border-strong hover:shadow-soft focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-500 disabled:opacity-60"
                  >
                    <DocThumb doc={d} className="h-12 w-9 shrink-0 rounded-md" />
                    <span className="min-w-0">
                      <span className="block truncate text-[13px] font-medium text-fg">{d.name}</span>
                      <span className="block truncate text-[11px] text-muted-2">
                        v{d.current_version} · {relativeTime(d.last_opened ?? d.updated, lang)}
                      </span>
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </motion.div>
        <div className="grid grid-cols-2 gap-3 lg:w-80 lg:grid-cols-1">
          {waiting !== null && (
            <motion.div variants={reduce ? undefined : staggerItem}>
              <StatCard to="/esign" icon={<FilePen size={18} />} count={waiting} label={t('ws.waiting')} tone="forms-sign" />
            </motion.div>
          )}
          {unread !== null && (
            <motion.div variants={reduce ? undefined : staggerItem}>
              <StatCard to="/notifications" icon={<Bell size={18} />} count={unread} label={t('ws.unread')} tone="collaborate" />
            </motion.div>
          )}
        </div>
      </motion.div>
    </section>
  )
}

function StatCard({ to, icon, count, label, tone }: { to: string; icon: ReactNode; count: number; label: string; tone: string }) {
  return (
    <Link
      to={to}
      style={{ '--accent': `var(--color-cat-${tone}-500)` } as CSSProperties}
      className="group flex h-full items-center gap-3 rounded-2xl border border-[color-mix(in_oklab,var(--accent)_25%,var(--color-border))] bg-[linear-gradient(135deg,color-mix(in_oklab,var(--accent)_10%,var(--color-surface)),var(--color-surface)_75%)] p-3 shadow-card transition hover:-translate-y-0.5 hover:shadow-glow focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)] motion-reduce:hover:translate-y-0"
    >
      <span className="grid size-10 shrink-0 place-items-center rounded-xl bg-[color-mix(in_oklab,var(--accent)_16%,transparent)] text-[var(--accent)]">{icon}</span>
      <span className="min-w-0">
        <span className={clsx('block text-2xl leading-none font-bold tabular', count > 0 ? 'text-fg' : 'text-muted-2')}>{count}</span>
        <span className="mt-1 block text-xs font-medium text-muted">{label}</span>
      </span>
    </Link>
  )
}

interface Service {
  to: string
  /** Plugin route that must exist (undefined: built in). */
  route?: string
  icon: string
  palette: Palette
  title: MessageKey
  text: MessageKey
}

const SERVICES: Service[] = [
  { to: '/library', route: 'library', icon: 'LibraryBig', palette: 'cat-collaborate', title: 'nav.library', text: 'ws.svc.library' },
  { to: '/esign', route: 'esign', icon: 'Send', palette: 'cat-forms-sign', title: 'nav.signRequests', text: 'ws.svc.esign' },
  { to: '/assistant', route: 'assistant', icon: 'Sparkles', palette: 'cat-automate', title: 'nav.assistant', text: 'ws.svc.ai' },
  { to: '/spaces', route: 'spaces', icon: 'FolderKanban', palette: 'cat-automate', title: 'ws.spaces', text: 'ws.svc.spaces' },
  { to: '/connectors', route: 'connectors', icon: 'Cloud', palette: 'cat-convert-to', title: 'nav.cloud', text: 'ws.svc.cloud' },
  { to: '/shared', route: 'shared', icon: 'Share2', palette: 'cat-collaborate', title: 'nav.shared', text: 'ws.svc.shared' },
  { to: '/teams', route: 'teams', icon: 'Users', palette: 'cat-review', title: 'nav.team', text: 'ws.svc.team' },
  { to: '/capture', route: 'capture', icon: 'ScanLine', palette: 'cat-optimize', title: 'nav.scan', text: 'ws.svc.scan' },
  { to: '/actions', route: 'actions', icon: 'Workflow', palette: 'cat-automate', title: 'nav.actions', text: 'ws.svc.actions' },
  { to: '/catalog', route: 'catalog', icon: 'FolderSearch', palette: 'cat-review', title: 'nav.catalog', text: 'ws.svc.catalog' },
  { to: '/compare', route: 'compare', icon: 'Columns2', palette: 'cat-review', title: 'ws.compare', text: 'ws.svc.compare' },
  { to: '/accessibility', route: 'accessibility', icon: 'Accessibility', palette: 'cat-edit', title: 'ws.accessibility', text: 'ws.svc.accessibility' },
  { to: '/security-policies', route: 'security-policies', icon: 'ShieldCheck', palette: 'cat-security', title: 'ws.policies', text: 'ws.svc.policies' },
  { to: '/certificates', route: 'certificates', icon: 'BadgeCheck', palette: 'cat-security', title: 'ws.certificates', text: 'ws.svc.certificates' },
  { to: '/developers', icon: 'Code2', palette: 'brand', title: 'nav.developers', text: 'ws.svc.developers' },
]

/** Tiles for the workspace services and management pages, so every one is a click away. */
export function ServiceTiles() {
  const t = useT()
  const reduce = useReducedMotion()
  const items = SERVICES.filter((s) => !s.route || hasRoute(s.route))
  if (!items.length) return null
  return (
    <section aria-labelledby="services-h" className="mx-auto mt-8 max-w-7xl px-4">
      <h2 id="services-h" className="mb-3 text-sm font-semibold text-fg">
        {t('ws.services')}
      </h2>
      <motion.ul variants={reduce ? undefined : staggerContainer(0.03)} initial={reduce ? false : 'initial'} whileInView={reduce ? undefined : 'animate'} viewport={{ once: true }} className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-5">
        {items.map((s) => (
          <motion.li key={s.to} variants={reduce ? undefined : staggerItem} className="min-w-0">
            <Link
              to={s.to}
              style={{ '--accent': `var(--color-${s.palette}-500)` } as CSSProperties}
              className="group flex h-full items-center gap-3 rounded-2xl border border-[color-mix(in_oklab,var(--accent)_22%,var(--color-border))] bg-surface p-3 shadow-card transition-[transform,box-shadow,border-color] hover:-translate-y-0.5 hover:border-[color-mix(in_oklab,var(--accent)_50%,var(--color-border))] hover:shadow-glow focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)] motion-reduce:hover:translate-y-0"
            >
              <Icon3D icon={s.icon} palette={s.palette} size={38} />
              <span className="min-w-0">
                <span className="block truncate text-[13px] font-semibold text-fg">{t(s.title)}</span>
                <span className="line-clamp-2 text-[11px] leading-snug text-muted">{t(s.text)}</span>
              </span>
            </Link>
          </motion.li>
        ))}
      </motion.ul>
    </section>
  )
}
