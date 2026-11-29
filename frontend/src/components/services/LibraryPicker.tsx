/**
 * "From library" dialog: search the Document Library, pick one or more documents and get them
 * back as upload-store files (FileOut), ready for a tool or the viewer.
 *
 *   <LibraryPicker open={o} onClose={…} onPicked={(files, docs) => …} multiple pdfOnly />
 */
import { useEffect, useId, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { Check, Library, LogIn, Search } from 'lucide-react'
import clsx from 'clsx'
import type { FileOut } from '../../lib/api'
import { useT } from '../../lib/i18n'
import { useCheckout } from '../../lib/paddle'
import { errorMessage, listDocuments, openDocument, type LibraryDoc } from '../../lib/libraryClient'
import { formatBytes } from '../../lib/api'
import { useLibraryAccess } from './access'
import DocThumb from './Thumb'
import { Button, Dialog, EmptyState, Skeleton, toast } from '../ui'

export interface LibraryPickerProps {
  open: boolean
  onClose: () => void
  onPicked: (files: FileOut[], docs: LibraryDoc[]) => void
  multiple?: boolean
  /** Only offer PDFs. */
  pdfOnly?: boolean
  /** Only offer documents this returns true for (e.g. the tool's accepted types). */
  filter?: (doc: LibraryDoc) => boolean
  title?: string
}

export default function LibraryPicker(props: LibraryPickerProps) {
  const t = useT()
  return (
    <Dialog open={props.open} onClose={props.onClose} size="lg" title={props.title ?? t('svc.libPickTitle')} description={t('svc.libPickDesc')}>
      {props.open && <PickerBody {...props} />}
    </Dialog>
  )
}

function PickerBody({ onClose, onPicked, multiple = false, pdfOnly = false, filter }: LibraryPickerProps) {
  const t = useT()
  const access = useLibraryAccess()
  const openAuth = useCheckout((s) => s.openAuth)
  const searchId = useId()
  const [q, setQ] = useState('')
  const [docs, setDocs] = useState<LibraryDoc[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [selected, setSelected] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const filterRef = useRef(filter)
  useEffect(() => {
    filterRef.current = filter
  }, [filter])

  useEffect(() => {
    if (access !== 'ok') return
    let live = true
    const timer = window.setTimeout(() => {
      listDocuments({ q: q.trim() || undefined, sort: q.trim() ? 'name' : 'opened', order: q.trim() ? 'asc' : 'desc', pageSize: 60 }).then(
        (r) => {
          if (!live) return
          setDocs(r.items.filter((d) => (!pdfOnly || d.is_pdf) && (!filterRef.current || filterRef.current(d))))
          setError(null)
        },
        (e: unknown) => {
          if (!live) return
          setDocs([])
          setError(errorMessage(e))
        },
      )
    }, q ? 220 : 0)
    return () => {
      live = false
      window.clearTimeout(timer)
    }
  }, [q, pdfOnly, access])

  const toggle = (id: string) => setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : multiple ? [...s, id] : [id]))

  const confirm = async (ids = selected) => {
    if (!ids.length || !docs) return
    setBusy(true)
    try {
      const picked = ids.map((id) => docs.find((d) => d.id === id)).filter((d): d is LibraryDoc => !!d)
      const files: FileOut[] = []
      for (const d of picked) files.push(await openDocument(d.id))
      onPicked(files, picked)
      onClose()
    } catch (e) {
      toast.error(t('svc.libOpenFailed'), errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  if (access === 'signin') {
    return (
      <div className="px-5 py-8">
        <EmptyState
          icon={<Library />}
          title={t('svc.libSignInTitle')}
          description={t('svc.libSignInDesc')}
          action={
            <Button
              leftIcon={<LogIn />}
              onClick={() => {
                onClose()
                openAuth('signin')
              }}
            >
              {t('layout.signIn')}
            </Button>
          }
        />
      </div>
    )
  }

  return (
    <div className="flex max-h-[70vh] flex-col">
      <div className="border-b border-border px-5 py-3">
        <label htmlFor={searchId} className="sr-only">
          {t('svc.libSearch')}
        </label>
        <div className="relative">
          <Search size={15} className="pointer-events-none absolute top-1/2 start-3 -translate-y-1/2 text-muted-2" aria-hidden="true" />
          <input id={searchId} value={q} onChange={(e) => setQ(e.target.value)} placeholder={t('svc.libSearch')} className="field h-10 ps-9" autoComplete="off" />
        </div>
      </div>
      <div className="min-h-40 flex-1 overflow-y-auto px-3 py-2">
        {error && <p className="m-2 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700 dark:bg-red-500/10 dark:text-red-300">{error}</p>}
        {!docs ? (
          <div className="space-y-2 p-2">
            {[0, 1, 2, 3].map((i) => (
              <Skeleton key={i} className="h-14 w-full rounded-xl" />
            ))}
          </div>
        ) : docs.length === 0 ? (
          <EmptyState
            compact
            icon={<Library />}
            title={q ? t('svc.libNoMatch') : t('svc.libEmpty')}
            description={q ? undefined : t('svc.libEmptyDesc')}
            action={
              <Link to="/library" onClick={onClose} className="text-sm font-medium text-brand-700 hover:underline dark:text-brand-300">
                {t('svc.openLibrary')}
              </Link>
            }
          />
        ) : (
          <ul role="listbox" aria-multiselectable={multiple} aria-label={t('svc.libPickTitle')} className="space-y-1">
            {docs.map((d) => {
              const on = selected.includes(d.id)
              return (
                <li key={d.id} role="option" aria-selected={on}>
                  <button
                    type="button"
                    onClick={() => toggle(d.id)}
                    onDoubleClick={() => void confirm([d.id])}
                    className={clsx(
                      'flex w-full items-center gap-3 rounded-xl border px-2.5 py-2 text-start transition focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand-500',
                      on ? 'border-brand-400 bg-brand-50 dark:border-brand-500/60 dark:bg-brand-500/10' : 'border-transparent hover:bg-surface-2',
                    )}
                  >
                    <DocThumb doc={d} className="h-12 w-9 shrink-0 rounded-md" />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm font-medium">{d.name}</span>
                      <span className="block truncate text-xs text-muted tabular">
                        {formatBytes(d.size)}
                        {d.page_count != null && ` · ${t('tool.pages', { count: d.page_count })}`} · v{d.current_version}
                      </span>
                    </span>
                    <span className={clsx('grid size-5 shrink-0 place-items-center rounded-full border', on ? 'border-brand-600 bg-brand-600 text-white' : 'border-border-strong')} aria-hidden="true">
                      {on && <Check size={12} strokeWidth={3} />}
                    </span>
                  </button>
                </li>
              )
            })}
          </ul>
        )}
      </div>
      <div className="flex items-center justify-between gap-2 border-t border-border px-5 py-3">
        <span className="text-xs text-muted" aria-live="polite">
          {selected.length ? t('svc.libSelected', { count: selected.length }) : multiple ? t('svc.libPickMany') : t('svc.libPickOne')}
        </span>
        <div className="flex gap-2">
          <Button variant="ghost" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button onClick={() => void confirm()} disabled={!selected.length || busy} loading={busy}>
            {t('svc.libUse')}
          </Button>
        </div>
      </div>
    </div>
  )
}
