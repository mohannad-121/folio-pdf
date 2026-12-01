/**
 * Stamp tool: the stamp library (GET /api/stamps/library) in the toolbar row. Built-in, dynamic
 * (name / date from the stamp identity) and custom stamps by category, with thumbnails from the
 * preview endpoint. Clicking the page places the chosen stamp as a Stamp annotation through
 * POST /api/stamps/apply. "Text stamp" keeps the quick text stamp (a pending edit).
 * Stamps shared by the user's organization come in an "Organization" section (read-only, with
 * "Duplicate to mine").
 */
import clsx from 'clsx'
import { Building2, ChevronDown, Copy, RefreshCw, Stamp as StampIcon, UserRound } from 'lucide-react'
import { useEffect, useState } from 'react'
import { apiFetch, getJson, postJson, sendJson } from '../../lib/api'
import { useT, translate } from '../../lib/i18n'
import type { StampPick } from '../designTypes'
import { errorText } from '../docSwap'
import { rememberStamp } from '../recentStamps'
import { useViewer } from '../store'
import { PopoverButton } from './Popover'
import { inputCls } from './ui'

interface LibStamp {
  id: string
  label: string
  category: string
  custom: boolean
  dynamic: boolean
  shared?: boolean
  org_name?: string | null
}
interface LibCategory {
  id: string
  name: string
  builtin: boolean
  shared?: boolean
  stamps: LibStamp[]
}
interface Identity {
  name: string
  title: string
  organization: string
  email: string
}
interface Library {
  categories: LibCategory[]
  identity: Identity
}

// ---- data (module caches: the library and its thumbnails are shared by every tab) -------------

let libCache: Library | null = null
let libPromise: Promise<Library> | null = null
const listeners = new Set<() => void>()

function loadLibrary(force = false): Promise<Library> {
  if (!force && libCache) return Promise.resolve(libCache)
  if (!force && libPromise) return libPromise
  libPromise = getJson<Library>('/api/stamps/library')
    .then((l) => {
      libCache = l
      thumbs.forEach((v) => URL.revokeObjectURL(v.url))
      thumbs.clear()
      listeners.forEach((f) => f())
      return l
    })
    .finally(() => {
      libPromise = null
    })
  return libPromise
}

function useLibrary(): { lib: Library | null; error: string | null; reload: () => void } {
  const [lib, setLib] = useState<Library | null>(libCache)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    const on = () => setLib(libCache)
    listeners.add(on)
    if (!libCache) loadLibrary().catch((e) => setError(errorText(e)))
    return () => {
      listeners.delete(on)
    }
  }, [])
  return {
    lib,
    error,
    reload: () => {
      setError(null)
      loadLibrary(true).catch((e) => setError(errorText(e)))
    },
  }
}

/** Reload the library (a custom stamp was added from the Recent panel). Errors are left to the row. */
export function refreshStampLibrary(): void {
  loadLibrary(true).catch(() => undefined)
}

const thumbs = new Map<string, { url: string; aspect: number }>()
const pending = new Map<string, Promise<{ url: string; aspect: number }>>()

/** Thumbnail of a stamp as an object URL (fetched with the user's credentials). */
function thumbnail(id: string): Promise<{ url: string; aspect: number }> {
  const hit = thumbs.get(id)
  if (hit) return Promise.resolve(hit)
  let p = pending.get(id)
  if (!p) {
    p = (async () => {
      const res = await apiFetch(`/api/stamps/preview/${encodeURIComponent(id)}?w=240&timezone=${encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone)}`)
      if (!res.ok) throw new Error(translate('viewer.stampLibrary.httpStatus', { status: res.status }))
      const url = URL.createObjectURL(await res.blob())
      const aspect = await new Promise<number>((resolve) => {
        const img = new Image()
        img.onload = () => resolve(img.naturalWidth / Math.max(1, img.naturalHeight))
        img.onerror = () => resolve(3)
        img.src = url
      })
      const v = { url, aspect }
      thumbs.set(id, v)
      return v
    })().finally(() => pending.delete(id))
    pending.set(id, p)
  }
  return p
}

export function Thumb({ id, alt, className }: { id: string; alt: string; className?: string }) {
  const [src, setSrc] = useState<string | null>(thumbs.get(id)?.url ?? null)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    let live = true
    thumbnail(id)
      .then((v) => live && setSrc(v.url))
      .catch(() => live && setFailed(true))
    return () => {
      live = false
    }
  }, [id])
  if (failed) return <span className={clsx('grid place-items-center text-[10px] text-neutral-400', className)}>{alt}</span>
  if (!src) return <span className={clsx('animate-pulse rounded bg-neutral-100 motion-reduce:animate-none dark:bg-neutral-800', className)} aria-hidden />
  return <img src={src} alt={alt} className={clsx('object-contain', className)} draggable={false} />
}

// ---- toolbar row --------------------------------------------------------------------------------

export default function StampLibraryRow({ textControls }: { textControls: React.ReactNode }) {
  const t = useT()
  const pick = useViewer((s) => s.stampPick)
  const st = useViewer((s) => s.stamp)
  const { lib, error, reload } = useLibrary()
  const [cat, setCat] = useState<string | null>(null)
  const cats = lib?.categories ?? []
  const current = cats.find((c) => c.id === cat) ?? cats.find((c) => c.stamps.some((x) => x.id === pick?.id)) ?? cats[0]

  const choose = async (x: LibStamp, close: () => void) => {
    const s = useViewer.getState()
    let aspect = 3
    try {
      aspect = (await thumbnail(x.id)).aspect
    } catch {
      // keep the default aspect
    }
    const p: StampPick = { id: x.id, label: x.label, dynamic: x.dynamic, custom: x.custom, aspect }
    s.setStampPick(p)
    rememberStamp(p)
    close()
  }

  return (
    <>
      <PopoverButton
        label={t('stl.choose')}
        icon={
          pick ? (
            <Thumb id={pick.id} alt={pick.label} className="h-6 w-8" />
          ) : (
            <span className="flex items-center gap-0.5">
              <StampIcon size={15} />
              <ChevronDown size={11} />
            </span>
          )
        }
        panelClassName="w-[22rem] p-2"
      >
        {(close) => (
          <div className="flex flex-col gap-2">
            {error && (
              <p className="flex items-center justify-between gap-2 rounded bg-red-50 px-2 py-1 text-red-700 dark:bg-red-950/40 dark:text-red-300">
                {t('stl.loadFailed')}
                <button type="button" className="underline" onClick={reload}>
                  {t('pn.retry')}
                </button>
              </p>
            )}
            <div role="tablist" aria-label={t('stl.categories')} className="flex flex-wrap gap-1">
              {cats.map((c) => (
                <button key={c.id} type="button" role="tab" aria-selected={current?.id === c.id} onClick={() => setCat(c.id)} title={c.shared ? t('viewer.stampLibrary.stampsSharedByYourOrganization') : undefined} className={clsx('inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px]', current?.id === c.id ? 'bg-brand-600 text-white' : 'bg-neutral-100 hover:bg-neutral-200 dark:bg-neutral-800 dark:hover:bg-neutral-700')}>
                  {c.shared && <Building2 size={11} aria-hidden="true" />}
                  {c.name}
                  {!c.builtin && <span className="ms-1 opacity-70">({c.stamps.length})</span>}
                </button>
              ))}
              <button
                type="button"
                role="tab"
                aria-selected={!pick && cat === '__text'}
                onClick={() => {
                  useViewer.getState().setStampPick(null)
                  setCat('__text')
                  close()
                }}
                className={clsx('rounded-full px-2 py-0.5 text-[11px]', !pick ? 'bg-brand-600 text-white' : 'bg-neutral-100 hover:bg-neutral-200 dark:bg-neutral-800 dark:hover:bg-neutral-700')}
              >
                {t('stl.textStamp')}
              </button>
              <button type="button" aria-label={t('stl.refresh')} title={t('stl.refresh')} onClick={reload} className="ms-auto rounded p-1 text-neutral-400 hover:text-neutral-700 dark:hover:text-neutral-200">
                <RefreshCw size={12} />
              </button>
            </div>
            {!lib && !error && <p className="py-6 text-center text-neutral-400">{t('pn.loading')}</p>}
            {current && (
              <div role="listbox" aria-label={current.name} className="grid max-h-72 grid-cols-3 gap-1.5 overflow-auto">
                {current.stamps.length === 0 && <p className="col-span-3 py-4 text-center text-neutral-400">{t('stl.emptyCategory')}</p>}
                {current.stamps.map((x) => (
                  <button
                    key={x.id}
                    type="button"
                    role="option"
                    aria-selected={pick?.id === x.id}
                    title={x.label}
                    onClick={() => void choose(x, close)}
                    className={clsx('flex flex-col items-center gap-1 rounded-md border p-1.5 hover:border-brand-400 hover:bg-brand-50/50 dark:hover:bg-brand-950/30', pick?.id === x.id ? 'border-brand-500 ring-2 ring-brand-500/30' : 'border-neutral-200 dark:border-neutral-700')}
                  >
                    <Thumb id={x.id} alt={x.label} className="h-10 w-full" />
                    <span className="w-full truncate text-center text-[10px] text-neutral-500">{x.label}</span>
                  </button>
                ))}
              </div>
            )}
            {current?.shared ? <OrgHint stamps={current.stamps} pickId={pick?.id ?? null} onCopied={reload} /> : <p className="text-[11px] text-neutral-400">{t('stl.customHint')}</p>}
          </div>
        )}
      </PopoverButton>
      {pick ? (
        <>
          <span className="max-w-36 shrink-0 truncate font-medium">{pick.label}</span>
          {pick.dynamic && <IdentityButton identity={lib?.identity ?? null} onSaved={reload} />}
          <label className="flex shrink-0 items-center gap-1">
            {t('stl.size')}
            <input type="range" min={60} max={320} step={5} value={st.libWidth} onChange={(e) => useViewer.getState().setStamp({ libWidth: Number(e.target.value) })} className="w-20 accent-brand-600" />
            <span className="w-10 tabular-nums">{t('viewer.stampLibrary.libwidthPt', { libWidth: st.libWidth })}</span>
          </label>
          <label className="flex shrink-0 items-center gap-1">
            {t('stl.opacity')}
            <input type="range" min={0.2} max={1} step={0.05} value={st.opacity} onChange={(e) => useViewer.getState().setStamp({ opacity: Number(e.target.value) })} className="w-16 accent-brand-600" />
            <span className="w-8 tabular-nums">{Math.round(st.opacity * 100)}%</span>
          </label>
          <span className="truncate text-neutral-400">{t('stl.hint')}</span>
        </>
      ) : (
        textControls
      )}
    </>
  )
}

function IdentityButton({ identity, onSaved }: { identity: Identity | null; onSaved: () => void }) {
  const t = useT()
  const [form, setForm] = useState<Identity>(identity ?? { name: '', title: '', organization: '', email: '' })
  const [prev, setPrev] = useState(identity)
  if (prev !== identity) {
    setPrev(identity)
    if (identity) setForm(identity)
  }
  const [busy, setBusy] = useState(false)
  const save = async (close: () => void) => {
    setBusy(true)
    try {
      await postJson('/api/stamps/identity', form)
      thumbs.forEach((v) => URL.revokeObjectURL(v.url))
      thumbs.clear()
      onSaved()
      close()
    } catch (e) {
      useViewer.getState().notify('error', errorText(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <PopoverButton label={t('stl.identity')} icon={<UserRound size={15} />} panelClassName="w-64 p-3">
      {(close) => (
        <form
          className="flex flex-col gap-2"
          onSubmit={(e) => {
            e.preventDefault()
            void save(close)
          }}
        >
          <p className="text-[11px] text-neutral-500">{t('stl.identityHint')}</p>
          {(['name', 'title', 'organization', 'email'] as const).map((k) => (
            <label key={k} className="flex flex-col gap-0.5">
              <span className="font-medium">{t(`stl.id.${k}` as const)}</span>
              <input className={clsx(inputCls, 'h-7 text-xs')} value={form[k]} type={k === 'email' ? 'email' : 'text'} onChange={(e) => setForm({ ...form, [k]: e.target.value })} />
            </label>
          ))}
          <button type="submit" disabled={busy} className="rounded-md bg-brand-600 px-2 py-1 font-medium text-white hover:bg-brand-700 disabled:opacity-50">
            {t('stl.saveIdentity')}
          </button>
        </form>
      )}
    </PopoverButton>
  )
}

/** Organization section footer: shared stamps are read-only; copy the picked one into your own stamps. */
function OrgHint({ stamps, pickId, onCopied }: { stamps: LibStamp[]; pickId: string | null; onCopied: () => void }) {
  const tr = useT()
  const [busy, setBusy] = useState(false)
  const picked = stamps.find((x) => x.id === pickId) ?? null
  const copy = async () => {
    if (!picked) return
    setBusy(true)
    try {
      const r = await sendJson<{ stamp: { label: string; category: string } }>('POST', `/api/stamps/custom/${encodeURIComponent(picked.id)}/duplicate`, {})
      useViewer.getState().notify('success', `"${r.stamp.label}" copied to ${r.stamp.category}`)
      onCopied()
    } catch (e) {
      useViewer.getState().notify('error', errorText(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="flex items-center gap-2 rounded bg-sky-50 px-2 py-1 text-[11px] text-sky-800 dark:bg-sky-950/40 dark:text-sky-200">
      <Building2 size={12} className="shrink-0" aria-hidden="true" />
      <span className="min-w-0 flex-1">{picked ? tr('viewer.stampLibrary.sharedByOrgNameRead', { org_name: picked.org_name ?? tr('viewer.stampLibrary.yourOrganization') }) : tr('viewer.stampLibrary.sharedByYourOrganizationRead')}</span>
      {picked && (
        <button type="button" disabled={busy} onClick={() => void copy()} className="inline-flex shrink-0 items-center gap-1 rounded border border-sky-300 px-1.5 py-0.5 hover:bg-sky-100 disabled:opacity-50 dark:border-sky-700 dark:hover:bg-sky-900/40">
          <Copy size={11} /> {tr('common.duplicateToMine')}
        </button>
      )}
    </div>
  )
}
