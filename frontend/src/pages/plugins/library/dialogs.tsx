import { useEffect, useMemo, useState, type FormEvent, type ReactNode } from 'react'
import { ChevronRight, Download, ExternalLink, Folder, FolderOpen, House, RotateCcw } from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, Dialog, Skeleton, toast } from '../../../components/ui'
import {
  downloadDocument,
  errorMessage,
  listFolders,
  listVersions,
  restoreVersion,
  type LibraryDoc,
  type LibraryFolder,
  type LibraryVersion,
} from '../../../lib/libraryClient'
import { formatBytes, formatDate, sourceLabel } from './format'
import { useT } from '../../../lib/i18n'

// ---- name (rename / new folder) ---------------------------------------------------------------

export function NameDialog({
  open,
  title,
  label,
  initial,
  confirmLabel,
  onClose,
  onSubmit,
}: {
  open: boolean
  title: string
  label: string
  initial: string
  confirmLabel: string
  onClose: () => void
  onSubmit: (name: string) => Promise<void>
}) {
  const t = useT()
  const [value, setValue] = useState(initial)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (open) {
      setValue(initial)
      setError(null)
    }
  }, [open, initial])

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    const v = value.trim()
    if (!v) {
      setError(t('library.dialogs.enterAName'))
      return
    }
    setBusy(true)
    setError(null)
    try {
      await onSubmit(v)
      onClose()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onClose={onClose} title={title} size="sm">
      <form onSubmit={submit} className="space-y-4 px-5 py-4">
        <label className="block text-sm">
          <span className="mb-1.5 block font-medium">{label}</span>
          <input
            data-autofocus
            value={value}
            maxLength={255}
            onChange={(e) => setValue(e.target.value)}
            onFocus={(e) => {
              const dot = e.target.value.lastIndexOf('.')
              e.target.setSelectionRange(0, dot > 0 ? dot : e.target.value.length)
            }}
            className="h-10 w-full rounded-lg border border-border-strong bg-surface px-3 text-sm outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-500/30"
            aria-invalid={!!error}
          />
        </label>
        {error && (
          <p role="alert" className="text-sm text-red-600 dark:text-red-400">
            {error}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button type="submit" loading={busy}>
            {confirmLabel}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

// ---- confirm -----------------------------------------------------------------------------------

export function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel,
  danger,
  onClose,
  onConfirm,
}: {
  open: boolean
  title: string
  description: ReactNode
  confirmLabel: string
  danger?: boolean
  onClose: () => void
  onConfirm: () => Promise<void>
}) {
  const t = useT()
  const [busy, setBusy] = useState(false)
  const go = async () => {
    setBusy(true)
    try {
      await onConfirm()
      onClose()
    } catch (e) {
      toast.error(t('common.somethingWentWrong'), errorMessage(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Dialog open={open} onClose={onClose} title={title} size="sm">
      <div className="space-y-4 px-5 py-4">
        <div className="text-sm text-muted">{description}</div>
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button variant={danger ? 'danger' : 'primary'} loading={busy} onClick={go} data-autofocus>
            {confirmLabel}
          </Button>
        </div>
      </div>
    </Dialog>
  )
}

// ---- move (folder picker) ---------------------------------------------------------------------

interface TreeNode {
  folder: LibraryFolder
  depth: number
}

function flattenTree(folders: LibraryFolder[], exclude: Set<string>): TreeNode[] {
  const children = new Map<string | null, LibraryFolder[]>()
  for (const f of folders) {
    const k = f.parent_id ?? null
    children.set(k, [...(children.get(k) ?? []), f])
  }
  const out: TreeNode[] = []
  const walk = (parent: string | null, depth: number) => {
    for (const f of (children.get(parent) ?? []).sort((a, b) => a.name.localeCompare(b.name))) {
      if (exclude.has(f.id)) continue
      out.push({ folder: f, depth })
      walk(f.id, depth + 1)
    }
  }
  walk(null, 0)
  return out
}

export function MoveDialog({
  open,
  title,
  currentFolderId,
  excludeFolderIds = [],
  confirmLabel = 'Move here',
  onClose,
  onSubmit,
}: {
  open: boolean
  title: string
  currentFolderId: string | null
  /** Folders that cannot be targets (a folder being moved and its subtree is filtered automatically). */
  excludeFolderIds?: string[]
  confirmLabel?: string
  onClose: () => void
  onSubmit: (folderId: string | null) => Promise<void>
}) {
  const t = useT()
  const [folders, setFolders] = useState<LibraryFolder[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [target, setTarget] = useState<string | null>(currentFolderId)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (!open) return
    setTarget(currentFolderId)
    setFolders(null)
    setError(null)
    listFolders().then(setFolders, (e: unknown) => {
      setError(errorMessage(e))
      setFolders([])
    })
  }, [open, currentFolderId])

  const nodes = useMemo(() => flattenTree(folders ?? [], new Set(excludeFolderIds)), [folders, excludeFolderIds])

  const submit = async () => {
    setBusy(true)
    try {
      await onSubmit(target)
      onClose()
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  const row = (id: string | null, name: string, depth: number, icon: ReactNode) => {
    const active = target === id
    return (
      <li key={id ?? 'root'}>
        <button
          type="button"
          role="option"
          aria-selected={active}
          onClick={() => setTarget(id)}
          onDoubleClick={() => {
            setTarget(id)
            void submit()
          }}
          style={{ paddingInlineStart: `${0.75 + depth * 1.1}rem` }}
          className={clsx(
            'flex w-full items-center gap-2 rounded-lg py-1.5 pe-3 text-left text-sm transition-colors [&_svg]:size-4 [&_svg]:shrink-0',
            active ? 'bg-brand-50 text-brand-700 dark:bg-brand-500/15 dark:text-brand-200' : 'hover:bg-surface-2',
          )}
        >
          {icon}
          <span className="truncate">{name}</span>
          {id === currentFolderId && <Badge className="ms-auto">{t('library.dialogs.current')}</Badge>}
        </button>
      </li>
    )
  }

  return (
    <Dialog open={open} onClose={onClose} title={title} description={t('library.dialogs.chooseADestinationFolder')} size="md">
      <div className="px-5 py-4">
        {folders === null ? (
          <div className="space-y-2">
            <Skeleton className="h-8 rounded-lg" />
            <Skeleton className="h-8 rounded-lg" />
            <Skeleton className="h-8 rounded-lg" />
          </div>
        ) : (
          <ul role="listbox" aria-label={t('common.folders')} className="max-h-80 space-y-0.5 overflow-y-auto rounded-xl border border-border p-1">
            {row(null, 'All files (top level)', 0, <House className="text-muted" />)}
            {nodes.map((n) => row(n.folder.id, n.folder.name, n.depth + 1, target === n.folder.id ? <FolderOpen /> : <Folder className="text-muted" />))}
          </ul>
        )}
        {error && (
          <p role="alert" className="mt-3 text-sm text-red-600 dark:text-red-400">
            {error}
          </p>
        )}
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button onClick={submit} loading={busy} disabled={folders === null}>
            {confirmLabel}
          </Button>
        </div>
      </div>
    </Dialog>
  )
}

// ---- versions ----------------------------------------------------------------------------------

export function VersionsDialog({
  doc,
  onClose,
  onRestored,
  onOpenVersion,
}: {
  doc: LibraryDoc | null
  onClose: () => void
  onRestored: (doc: LibraryDoc) => void
  onOpenVersion: (doc: LibraryDoc, version: number) => void
}) {
  const t = useT()
  const [versions, setVersions] = useState<LibraryVersion[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<number | null>(null)

  useEffect(() => {
    if (!doc) return
    setVersions(null)
    setError(null)
    listVersions(doc.id).then(setVersions, (e: unknown) => {
      setError(errorMessage(e))
      setVersions([])
    })
  }, [doc])

  const restore = async (v: number) => {
    if (!doc) return
    setBusy(v)
    try {
      const res = await restoreVersion(doc.id, v)
      toast.success(t('library.dialogs.versionVRestored', { v }), t('library.dialogs.savedAsVersionVersion', { version: res.version.version }))
      onRestored(res.document)
      setVersions(await listVersions(doc.id))
    } catch (e) {
      toast.error(t('library.dialogs.couldNotRestore'), errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  return (
    <Dialog open={!!doc} onClose={onClose} title={t('library.dialogs.versionHistory')} description={doc?.name} size="lg">
      <div className="max-h-[60vh] overflow-y-auto px-5 py-4">
        {versions === null ? (
          <div className="space-y-2">
            <Skeleton className="h-14 rounded-xl" />
            <Skeleton className="h-14 rounded-xl" />
          </div>
        ) : error ? (
          <p role="alert" className="text-sm text-red-600 dark:text-red-400">
            {error}
          </p>
        ) : (
          <ol className="space-y-2">
            {versions.map((v) => (
              <li key={v.version} className={clsx('flex flex-wrap items-center gap-3 rounded-xl border p-3', v.current ? 'border-brand-500/50 bg-brand-50/40 dark:bg-brand-500/5' : 'border-border')}>
                <div className="grid size-9 shrink-0 place-items-center rounded-lg bg-surface-2 text-sm font-semibold tabular">v{v.version}</div>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2 text-sm font-medium">
                    {sourceLabel(v.source)}
                    {v.current && <Badge tone="brand">{t('library.dialogs.current')}</Badge>}
                  </div>
                  <div className="text-xs text-muted">
                    {formatDate(v.created)} · {formatBytes(v.size)}
                    {v.note ? ` · ${v.note}` : ''}
                  </div>
                </div>
                <div className="flex gap-1">
                  {doc && (
                    <Button size="xs" variant="ghost" leftIcon={<ExternalLink />} onClick={() => onOpenVersion(doc, v.version)} aria-label={t('library.dialogs.openVersionVersion', { version: v.version })}>
                      {t('common.open')}
                    </Button>
                  )}
                  {doc && (
                    <Button
                      size="xs"
                      variant="ghost"
                      leftIcon={<Download />}
                      onClick={() => downloadDocument(doc, v.version).catch((e: unknown) => toast.error(t('common.downloadFailed'), errorMessage(e)))}
                      aria-label={t('library.dialogs.downloadVersionVersion', { version: v.version })}
                    >
                      {t('common.download')}
                    </Button>
                  )}
                  {!v.current && (
                    <Button size="xs" variant="secondary" leftIcon={<RotateCcw />} loading={busy === v.version} onClick={() => restore(v.version)}>
                      {t('common.restore')}
                    </Button>
                  )}
                </div>
              </li>
            ))}
          </ol>
        )}
      </div>
    </Dialog>
  )
}

export function Breadcrumbs({ trail, onNavigate }: { trail: { id: string | null; name: string }[]; onNavigate: (id: string | null) => void }) {
  const t = useT()
  return (
    <nav aria-label={t('common.breadcrumb')} className="min-w-0">
      <ol className="flex min-w-0 flex-wrap items-center gap-1 text-sm">
        {trail.map((c, i) => {
          const last = i === trail.length - 1
          return (
            <li key={c.id ?? 'root'} className="flex min-w-0 items-center gap-1">
              {i > 0 && <ChevronRight size={14} className="shrink-0 text-muted rtl:rotate-180" aria-hidden="true" />}
              {last ? (
                <span aria-current="page" className="truncate font-semibold">
                  {c.name}
                </span>
              ) : (
                <button type="button" onClick={() => onNavigate(c.id)} className="truncate rounded px-1 text-muted hover:bg-surface-2 hover:text-fg">
                  {c.name}
                </button>
              )}
            </li>
          )
        })}
      </ol>
    </nav>
  )
}
