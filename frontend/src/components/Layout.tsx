import { useEffect, useState } from 'react'
import { Link, NavLink, useLocation, useNavigate, useOutlet } from 'react-router-dom'
import { AnimatePresence, LayoutGroup, motion, useReducedMotion } from 'motion/react'
import { Code2 as Github, LogIn, Menu, Search, Sparkles, User as UserIcon, X } from 'lucide-react'
import clsx from 'clsx'
import { useThemeEffect } from '../lib/theme'
import { LanguageProvider, useT } from '../lib/i18n'
import LanguageSwitcher from './LanguageSwitcher'
import { useAccountsEnabled, useAuth, useAuthBootstrap, useSignInEnabled } from '../lib/auth'
import { registerNavigate, useCheckout } from '../lib/paddle'
import { useLibrarySyncBootstrap } from '../lib/librarySync'
import { instant, page, slideDown, spring } from '../lib/motion'
import ThemeToggle from './ThemeToggle'
import CommandPalette, { useCommandPalette } from './CommandPalette'
import { Kbd, Toaster, modKey } from './ui'
import BrandMark from './BrandMark'
import UserMenu from './UserMenu'
import AuthDialog from './AuthDialog'
import UpgradeDialog from './UpgradeDialog'
import ChangePlanDialog from './ChangePlanDialog'
import MfaChallengeDialog from './auth/MfaChallengeDialog'
import NavMore from './NavMore'
import { buildNav } from './nav'
import ServiceBoundary from './services/ServiceBoundary'
import { LazyNotificationsBell, LazyUpdateToast } from './services/lazy'
import { DesktopLibraryBridge, InstallAppButton, InstallAppMenuItem } from './services/HeaderServices'
import { useLibraryAccess } from './services/access'
import DraftsHost from './drafts/DraftsHost'
import DraftsMenu from './drafts/DraftsMenu'

export { BrandMark }

const GITHUB_URL = 'https://github.com/mohannad-121/folio-pdf'
const VERSION = (import.meta.env.VITE_APP_VERSION as string | undefined) ?? '0.1.0'


export default function Layout() {
  useThemeEffect()
  useAuthBootstrap()
  useLibrarySyncBootstrap()
  const navigate = useNavigate()
  useEffect(() => registerNavigate(navigate), [navigate])
  const billing = useAuth((s) => !!s.me?.billing_enabled)
  const user = useAuth((s) => s.me?.user ?? null)
  const accounts = useAccountsEnabled()
  const signIn = useSignInEnabled()
  const openAuth = useCheckout((s) => s.openAuth)
  const t = useT()
  // Signed in, or a server without accounts (everyone is the local owner).
  const access = useLibraryAccess()
  const workspace = access === 'ok'
  const { primary: NAV, more: MORE } = buildNav(t, { signedIn: !!user || (!accounts && workspace), billing })
  const { pathname } = useLocation()
  const outlet = useOutlet()
  const reduce = useReducedMotion()
  const isViewer = pathname.startsWith('/view')
  // Home and /category/:id are one page (a filtered catalog): switching category must not replay
  // the page transition or remount Home.
  const pageKey = pathname.startsWith('/category/') ? '/' : pathname
  const [menu, setMenu] = useState(false)
  const togglePalette = useCommandPalette((s) => s.toggle)
  const openPalette = useCommandPalette((s) => s.setOpen)

  // ⌘K / Ctrl+K opens the palette anywhere.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        togglePalette()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [togglePalette])

  return (
    <div className="flex h-full flex-col">
      <LanguageProvider />
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:start-2 focus:z-[200] focus:rounded-md focus:bg-brand-600 focus:px-3 focus:py-2 focus:text-sm focus:text-white">
        {t('layout.skip')}
      </a>
      {/* The viewer is a full-screen workspace: its tab strip carries Home, drafts, theme and account. */}
      {!isViewer && (
      <header className="glass sticky top-0 z-40 border-b border-border/80">
        <div className="mx-auto flex h-14 max-w-7xl items-center gap-2 px-4 sm:gap-6">
          <Link to="/" className="group flex shrink-0 items-center gap-2.5 rounded-md font-semibold tracking-tight whitespace-nowrap">
            <BrandMark />
            <span>
              AM<span className="text-muted-2 transition-colors group-hover:text-brand-500"> PDF Editor</span>
            </span>
          </Link>

          <LayoutGroup id="main-nav">
            <nav className="hidden min-w-0 items-center gap-0.5 text-sm lg:flex" aria-label={t('nav.primary')}>
              {NAV.map((n) => (
                <NavItem key={n.to} to={n.to} label={n.label} reduce={!!reduce} />
              ))}
              <NavMore items={MORE} />
            </nav>
          </LayoutGroup>

          <div className="ms-auto flex items-center gap-1.5 sm:gap-2">
            <DraftsMenu />
            <button
              type="button"
              onClick={() => openPalette(true)}
              className="hidden h-9 items-center gap-2 rounded-lg border border-border bg-surface/60 pe-1.5 ps-3 text-sm text-muted shadow-[0_1px_2px_rgb(15_23_42/0.04)] transition hover:border-border-strong hover:bg-surface hover:text-fg sm:inline-flex"
              aria-label={t('layout.searchTools')}
            >
              <Search size={15} aria-hidden="true" />
              <span className="hidden whitespace-nowrap 2xl:inline">{t('layout.searchTools')}</span>
              <span className="ms-1 inline-flex items-center gap-0.5">
                <Kbd>{modKey()}</Kbd>
                <Kbd>K</Kbd>
              </span>
            </button>
            <button type="button" onClick={() => openPalette(true)} className="grid size-9 place-items-center rounded-lg text-muted transition hover:bg-surface-2 hover:text-fg sm:hidden" aria-label={t('layout.searchTools')}>
              <Search size={18} />
            </button>
            {/* Wrappers own visibility: the toggles set their own display utilities. */}
            <span className="hidden 2xl:contents">
              <ThemeToggle />
            </span>
            <span className="contents 2xl:hidden">
              <ThemeToggle compact />
            </span>
            <InstallAppButton />
            {workspace && (
              <ServiceBoundary failed={null}>
                <LazyNotificationsBell />
              </ServiceBoundary>
            )}
            <LanguageSwitcher />
            <a href={GITHUB_URL} target="_blank" rel="noreferrer" className={clsx('hidden size-9 place-items-center rounded-lg text-muted transition hover:bg-surface-2 hover:text-fg', billing ? '2xl:grid' : 'xl:grid')} aria-label={t('layout.githubRepo')}>
              <Github size={18} />
            </a>
            <UserMenu />
            <button type="button" onClick={() => setMenu((m) => !m)} className="grid size-9 place-items-center rounded-lg text-muted transition hover:bg-surface-2 hover:text-fg lg:hidden" aria-label={menu ? t('layout.closeMenu') : t('layout.openMenu')} aria-expanded={menu} aria-controls="mobile-menu">
              {menu ? <X size={20} /> : <Menu size={20} />}
            </button>
          </div>
        </div>

        <AnimatePresence initial={false}>
          {menu && (
            <motion.nav id="mobile-menu" aria-label={t('nav.primary')} variants={reduce ? undefined : slideDown} initial="initial" animate="animate" exit="exit" className="overflow-hidden border-t border-border lg:hidden">
              <ul className="mx-auto max-w-7xl space-y-0.5 px-3 py-3">
                {NAV.map((n) => (
                  <li key={n.to}>
                    <MobileLink to={n.to} label={n.label} onClick={() => setMenu(false)} />
                  </li>
                ))}
                {MORE.length > 0 && (
                  <li className="mt-2 border-t border-border pt-2">
                    <div className="px-3 pb-1 text-[11px] font-semibold tracking-wide text-muted-2 uppercase" id="mobile-more-h">
                      {t('nav.more')}
                    </div>
                    <ul aria-labelledby="mobile-more-h" className="grid grid-cols-2 gap-0.5">
                      {MORE.map((n) => (
                        <li key={n.to}>
                          <MobileLink to={n.to} label={n.label} onClick={() => setMenu(false)} />
                        </li>
                      ))}
                    </ul>
                  </li>
                )}
                <InstallAppMenuItemRow onDone={() => setMenu(false)} />
                {(signIn || user) && (
                  <li className="mt-2 border-t border-border pt-2">
                    {user ? (
                      <NavLink to="/account" onClick={() => setMenu(false)} className="flex items-center gap-2 rounded-lg px-3 py-2 text-sm font-medium text-muted hover:bg-surface-2 hover:text-fg">
                        <UserIcon size={16} /> {t('layout.account')}
                      </NavLink>
                    ) : (
                      <button
                        type="button"
                        onClick={() => {
                          setMenu(false)
                          openAuth('signin')
                        }}
                        className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-sm font-medium text-muted hover:bg-surface-2 hover:text-fg"
                      >
                        <LogIn size={16} /> {t('layout.signIn')}
                      </button>
                    )}
                  </li>
                )}
                {billing && (
                  <li className="sm:hidden">
                    <NavLink to="/pricing" onClick={() => setMenu(false)} className="flex items-center gap-2 rounded-lg px-3 py-2 text-sm font-semibold text-brand-700 hover:bg-surface-2 dark:text-brand-300">
                      <Sparkles size={16} /> {t('layout.upgrade')}
                    </NavLink>
                  </li>
                )}
                <li className="pt-2">
                  <a href={GITHUB_URL} target="_blank" rel="noreferrer" className="flex items-center gap-2 rounded-lg px-3 py-2 text-sm text-muted hover:bg-surface-2 hover:text-fg">
                    <Github size={16} /> {t('layout.github')}
                  </a>
                </li>
              </ul>
            </motion.nav>
          )}
        </AnimatePresence>
      </header>
      )}

      <main id="main" className={clsx('flex-1', isViewer ? 'flex min-h-0 flex-col overflow-hidden' : 'overflow-x-clip')}>
        {isViewer ? (
          outlet
        ) : (
          <AnimatePresence mode="wait" initial={false}>
            <motion.div key={pageKey} variants={reduce ? undefined : page} initial="initial" animate="animate" exit="exit" className="min-h-full">
              {outlet}
            </motion.div>
          </AnimatePresence>
        )}
      </main>

      {!isViewer && (
        <footer className="border-t border-border">
          <div className="mx-auto flex max-w-7xl flex-col items-center justify-between gap-3 px-4 py-6 text-xs text-muted sm:flex-row">
            <div className="flex items-center gap-2">
              <BrandMark size="sm" />
              <span>
                AM PDF Editor <span className="text-muted-2">v{VERSION}</span> — {accounts ? t('layout.footerHosted') : t('layout.footerSelf')}
              </span>
            </div>
            <div className="flex items-center gap-4">
              <a href={GITHUB_URL} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1.5 transition hover:text-fg">
                <Github size={14} /> {t('layout.github')}
              </a>
              <a href={`${GITHUB_URL}#readme`} target="_blank" rel="noreferrer" className="transition hover:text-fg">
                {t('layout.docs')}
              </a>
              <Link to="/developers" className="transition hover:text-fg">
                {t('cmp.layout.apiDevelopers')}
              </Link>
              {billing && (
                <Link to="/pricing" className="transition hover:text-fg">
                  {t('nav.pricing')}
                </Link>
              )}
            </div>
          </div>
        </footer>
      )}

      <CommandPalette />
      <AuthDialog />
      <UpgradeDialog />
      <ChangePlanDialog />
      <MfaChallengeDialog />
      <Toaster />
      <DesktopLibraryBridge />
      <DraftsHost />
      <ServiceBoundary failed={null}>
        <LazyUpdateToast />
      </ServiceBoundary>
    </div>
  )
}

function InstallAppMenuItemRow({ onDone }: { onDone: () => void }) {
  return (
    <li className="mt-2 border-t border-border pt-2 empty:hidden">
      <InstallAppMenuItem onDone={onDone} />
    </li>
  )
}

function MobileLink({ to, label, onClick }: { to: string; label: string; onClick: () => void }) {
  return (
    <NavLink to={to} end={to === '/'} onClick={onClick} className={({ isActive }) => clsx('block rounded-lg px-3 py-2 text-sm font-medium transition', isActive ? 'bg-brand-50 text-brand-700 dark:bg-brand-500/15 dark:text-brand-200' : 'text-muted hover:bg-surface-2 hover:text-fg')}>
      {label}
    </NavLink>
  )
}

function NavItem({ to, label, reduce }: { to: string; label: string; reduce: boolean }) {
  return (
    <NavLink to={to} end={to === '/'} className={({ isActive }) => clsx('relative rounded-md px-2.5 py-1.5 font-medium whitespace-nowrap transition-colors', isActive ? 'text-fg' : 'text-muted hover:text-fg')}>
      {({ isActive }) => (
        <>
          {label}
          {isActive && <motion.span layoutId="nav-underline" transition={reduce ? instant : spring} className="absolute inset-x-3 -bottom-[13px] h-0.5 rounded-full bg-linear-to-r from-brand-500 to-cat-organize-500" aria-hidden="true" />}
        </>
      )}
    </NavLink>
  )
}
