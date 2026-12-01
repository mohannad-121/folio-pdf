/**
 * Phone-only app shell (below the `md` breakpoint): a bottom tab bar — Home, Tools, a raised
 * "Open PDF" button, Library, More — and a "More" bottom sheet with the remaining pages, theme,
 * language, install and account. Tablets and desktops never render any of it (`md:hidden`).
 */
import { useEffect, useRef, useState } from 'react'
import { NavLink, useLocation, useNavigate } from 'react-router-dom'
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { create } from 'zustand'
import { Check, FolderOpen, Home, LayoutGrid, LogIn, MoreHorizontal, Plus, Sparkles, X } from 'lucide-react'
import clsx from 'clsx'
import { useAuth, useSignInEnabled } from '../lib/auth'
import { useCheckout } from '../lib/paddle'
import { LANGUAGES, detectLanguage, useLang, useT, type LangPref } from '../lib/i18n'
import { navigateToLang } from '../lib/langPath'
import { isActivePath, type NavEntry } from './nav'
import ThemeToggle from './ThemeToggle'
import { InstallAppMenuItem } from './services/HeaderServices'

/** A PDF picked from the tab bar's Open button, handed to the Home page to upload and open. */
export const usePendingOpen = create<{ files: File[] | null; set: (f: File[] | null) => void }>((set) => ({
  files: null,
  set: (files) => set({ files }),
}))

export default function MobileTabBar({ more, billing }: { more: NavEntry[]; billing: boolean }) {
  const t = useT()
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const input = useRef<HTMLInputElement>(null)
  const [sheet, setSheet] = useState(false)

  // Close the sheet whenever the page changes.
  useEffect(() => setSheet(false), [pathname])
  // Lets bottom pop-ups (toasts, install prompt) sit above the bar on phones (index.css).
  useEffect(() => {
    document.documentElement.classList.add('has-tabbar')
    return () => document.documentElement.classList.remove('has-tabbar')
  }, [])

  const moreActive = sheet || more.some((n) => isActivePath(pathname, n.to)) || pathname.startsWith('/account') || pathname.startsWith('/pricing')

  return (
    <>
      <nav aria-label={t('nav.primary')} className="mobile-tabbar fixed inset-x-0 bottom-0 z-[60] border-t border-border/80 md:hidden">
        <div className="mx-auto grid h-16 max-w-md grid-cols-5 items-stretch px-1">
          <Tab to="/" label={t('mtab.home')} icon={Home} active={pathname === '/'} />
          <Tab to="/tools" label={t('nav.tools')} icon={LayoutGrid} active={isActivePath(pathname, '/tools')} />
          <div className="relative grid place-items-center">
            <input
              ref={input}
              type="file"
              accept="application/pdf,.pdf"
              className="sr-only"
              tabIndex={-1}
              aria-hidden="true"
              onChange={(e) => {
                const files = e.target.files ? [...e.target.files] : []
                e.target.value = ''
                if (!files.length) return
                usePendingOpen.getState().set(files)
                if (pathname !== '/') navigate('/')
              }}
            />
            <button
              type="button"
              onClick={() => input.current?.click()}
              aria-label={t('landing.openPdf')}
              className="-mt-6 grid size-14 place-items-center rounded-full bg-linear-to-br from-brand-500 to-brand-700 text-white shadow-[0_8px_24px_-6px_color-mix(in_oklab,var(--color-brand-600)_70%,transparent)] ring-4 ring-canvas transition active:scale-95"
            >
              <Plus size={26} strokeWidth={2.4} aria-hidden="true" />
            </button>
          </div>
          <Tab to="/library" label={t('nav.library')} icon={FolderOpen} active={isActivePath(pathname, '/library')} />
          <button type="button" onClick={() => setSheet(true)} aria-haspopup="dialog" aria-expanded={sheet} className={tabCls(moreActive)}>
            <MoreHorizontal size={22} aria-hidden="true" />
            <span>{t('nav.more')}</span>
          </button>
        </div>
      </nav>
      <MoreSheet open={sheet} onClose={() => setSheet(false)} more={more} billing={billing} />
    </>
  )
}

const tabCls = (active: boolean) =>
  clsx('flex flex-col items-center justify-center gap-0.5 text-[11px] font-medium transition-colors select-none', active ? 'text-brand-600 dark:text-brand-300' : 'text-muted active:text-fg')

function Tab({ to, label, icon: Icon, active }: { to: string; label: string; icon: typeof Home; active: boolean }) {
  return (
    <NavLink to={to} end={to === '/'} className={tabCls(active)} aria-current={active ? 'page' : undefined}>
      <Icon size={22} strokeWidth={active ? 2.3 : 1.9} aria-hidden="true" />
      <span>{label}</span>
    </NavLink>
  )
}

function MoreSheet({ open, onClose, more, billing }: { open: boolean; onClose: () => void; more: NavEntry[]; billing: boolean }) {
  const t = useT()
  const reduce = useReducedMotion()
  const user = useAuth((s) => s.me?.user ?? null)
  const signIn = useSignInEnabled()
  const openAuth = useCheckout((s) => s.openAuth)
  const pref = useLang((s) => s.pref)
  const setPref = useLang((s) => s.setPref)
  const { pathname } = useLocation()

  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    const prev = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      window.removeEventListener('keydown', onKey)
      document.body.style.overflow = prev
    }
  }, [open, onClose])

  const chooseLang = (v: LangPref) => {
    setPref(v)
    navigateToLang(v === 'auto' ? detectLanguage() : v)
  }

  const row = 'flex w-full items-center gap-3 rounded-xl px-3 py-3 text-[15px] font-medium transition active:bg-surface-2'

  return (
    <AnimatePresence>
      {open && (
        <div className="fixed inset-0 z-[120] md:hidden" role="dialog" aria-modal="true" aria-label={t('nav.more')}>
          <motion.div className="absolute inset-0 bg-black/45" onClick={onClose} initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: reduce ? 0 : 0.18 }} />
          <motion.div
            className="absolute inset-x-0 bottom-0 max-h-[85vh] overflow-y-auto overscroll-contain rounded-t-3xl border-t border-border bg-surface pb-[max(1rem,env(safe-area-inset-bottom))] shadow-2xl"
            initial={reduce ? { opacity: 0 } : { y: '100%' }}
            animate={reduce ? { opacity: 1 } : { y: 0 }}
            exit={reduce ? { opacity: 0 } : { y: '100%' }}
            transition={{ type: 'spring', damping: 32, stiffness: 340 }}
            drag={reduce ? false : 'y'}
            dragConstraints={{ top: 0, bottom: 0 }}
            dragElastic={{ top: 0, bottom: 0.6 }}
            onDragEnd={(_, info) => {
              if (info.offset.y > 90 || info.velocity.y > 500) onClose()
            }}
          >
            <div className="sticky top-0 z-10 bg-surface pt-2.5">
              <div className="mx-auto h-1.5 w-10 rounded-full bg-border-strong" aria-hidden="true" />
              <div className="flex items-center justify-between px-5 pt-2 pb-1">
                <h2 className="text-lg font-semibold">{t('nav.more')}</h2>
                <button type="button" onClick={onClose} className="grid size-9 place-items-center rounded-full bg-surface-2 text-muted" aria-label={t('common.close')}>
                  <X size={18} />
                </button>
              </div>
            </div>

            <div className="space-y-4 px-3 pt-2">
              {(user || signIn) && (
                <div className="rounded-2xl bg-surface-2/60 p-1">
                  {user ? (
                    <NavLink to="/account" className={row}>
                      <span className="grid size-9 place-items-center rounded-full bg-brand-600 text-sm font-semibold text-white">{(user.name || user.email).slice(0, 2).toUpperCase()}</span>
                      <span className="min-w-0 flex-1">
                        <span className="block truncate">{user.name || t('layout.account')}</span>
                        <span className="block truncate text-xs font-normal text-muted">{user.email}</span>
                      </span>
                    </NavLink>
                  ) : (
                    <button type="button" className={row} onClick={() => { onClose(); openAuth('signin') }}>
                      <LogIn size={20} className="text-brand-600 dark:text-brand-300" /> {t('layout.signIn')}
                    </button>
                  )}
                  {billing && (
                    <NavLink to="/pricing" className={clsx(row, 'text-brand-700 dark:text-brand-300')}>
                      <Sparkles size={20} /> {t('layout.upgrade')}
                    </NavLink>
                  )}
                </div>
              )}

              <ul className="grid grid-cols-2 gap-1">
                {more.map((n) => (
                  <li key={n.to}>
                    <NavLink to={n.to} className={clsx('block rounded-xl border px-3 py-3 text-sm font-medium', isActivePath(pathname, n.to) ? 'border-brand-500/40 bg-brand-50 text-brand-700 dark:bg-brand-500/15 dark:text-brand-200' : 'border-border bg-surface active:bg-surface-2')}>
                      {n.label}
                    </NavLink>
                  </li>
                ))}
              </ul>

              <div className="space-y-2 px-1">
                <div className="text-xs font-semibold tracking-wide text-muted-2 uppercase">{t('common.theme')}</div>
                <ThemeToggle />
              </div>

              <div className="space-y-2 px-1">
                <div className="text-xs font-semibold tracking-wide text-muted-2 uppercase">{t('common.language')}</div>
                <div className="flex flex-wrap gap-1.5">
                  {[{ code: 'auto' as LangPref, name: t('mtab.auto') }, ...LANGUAGES.map((l) => ({ code: l.code as LangPref, name: l.name }))].map((l) => (
                    <button
                      key={l.code}
                      type="button"
                      onClick={() => chooseLang(l.code)}
                      aria-pressed={pref === l.code}
                      className={clsx('inline-flex items-center gap-1 rounded-full border px-3 py-1.5 text-sm', pref === l.code ? 'border-brand-500 bg-brand-50 text-brand-700 dark:bg-brand-500/15 dark:text-brand-200' : 'border-border')}
                    >
                      {pref === l.code && <Check size={14} aria-hidden="true" />}
                      {l.name}
                    </button>
                  ))}
                </div>
              </div>

              <div className="empty:hidden">
                <InstallAppMenuItem onDone={onClose} />
              </div>
            </div>
          </motion.div>
        </div>
      )}
    </AnimatePresence>
  )
}
