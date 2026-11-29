/**
 * Folder browser for one connected provider: breadcrumbs, search, PDF/all filter, paging and
 * multi-select. In "save" mode files are shown (to spot name clashes) but only folders are active.
 * Mount it with `key={provider}` so switching providers starts from that provider's root.
 */
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react'
import { ChevronRight, CloudOff, FolderOpen, House, RefreshCw, Search, X } from 'lucide-react'
import clsx from 'clsx'
import { Button, EmptyState, Segmented, Skeleton } from '../../../components/ui'
import {
  errorCode,
  errorMessage,
  formatBytes,
  formatDate,
  listFolder,
  type CloudItem,
  type ListFilter,
  type ProviderId,
} from './connectorsClient'
import { ItemIcon } from './ProviderLogo'
import { translate, useT } from '../../../lib/i18n'

export interface Crumb {
  id: string
  name: string
}

export interface FileBrowserProps {
  provider: ProviderId
  providerName: string
  mode: 'open' | 'save'
  /** Allow selecting several files (open mode). */
  multiple?: boolean
  selected: CloudItem[]
  onSelectionChange: (items: CloudItem[]) => void
  /** Activate a file directly (double-click / Enter): e.g. import and open it. */
  onActivateFile?: (item: CloudItem) => void
  /** The folder being shown (save mode saves here). */
  onFolderChange?: (crumb: Crumb) => void
  /** The stored grant was rejected: offer to connect again. */
  onReconnect?: () => void
  className?: string
}

interface State {
  /** Which request this state belongs to; a different key means a new listing is loading. */
  key: string
  items: CloudItem[]
  next: string | null
  loading: boolean
  loadingMore: boolean
  error: string | null
  errorCode?: string
}

const INITIAL: State = { key: '', items: [], next: null, loading: true, loadingMore: false, error: null }

function rootName(provider: ProviderId, name: string): string {
  if (provider === 'google') return translate('connectors.fileBrowser.myDrive')
  if (provider === 'onedrive') return translate('connectors.fileBrowser.myFiles')
  if (provider === 'box') return translate('common.allFiles')
  return name
}

export function FileBrowser({
  provider,
  providerName,
  mode,
  multiple = true,
  selected,
  onSelectionChange,
  onActivateFile,
  onFolderChange,
  onReconnect,
  className,
}: FileBrowserProps) {
  const tr = useT()
  const root = useMemo<Crumb>(() => ({ id: '', name: rootName(provider, providerName) }), [provider, providerName])
  const [crumbs, setCrumbs] = useState<Crumb[]>([root])
  const [query, setQuery] = useState('')
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState<ListFilter>('pdf')
  const [loaded, setState] = useState<State>(INITIAL)
  const [reloadKey, setReloadKey] = useState(0)
  const reqId = useRef(0)
  const current = crumbs[crumbs.length - 1]

  useEffect(() => {
    onFolderChange?.(search ? root : current)
  }, [current, search, root, onFolderChange])

  // Debounced search.
  useEffect(() => {
    const t = window.setTimeout(() => setSearch(query.trim()), 350)
    return () => window.clearTimeout(t)
  }, [query])

  const listFilter: ListFilter = mode === 'save' ? 'all' : filter
  const requestKey = `${provider}|${search ? `q:${search}` : `f:${current.id}`}|${listFilter}|${reloadKey}`
  const state: State = loaded.key === requestKey ? loaded : { ...INITIAL, key: requestKey }

  useEffect(() => {
    const id = ++reqId.current
    listFolder(provider, { folderId: search ? undefined : current.id, q: search || undefined, filter: listFilter }).then(
      (res) => {
        if (id !== reqId.current) return
        setState({ key: requestKey, items: res.items, next: res.next_page_token, loading: false, loadingMore: false, error: null })
      },
      (e: unknown) => {
        if (id !== reqId.current) return
        setState({ key: requestKey, items: [], next: null, loading: false, loadingMore: false, error: errorMessage(e), errorCode: errorCode(e) })
      },
    )
  }, [provider, current, search, listFilter, requestKey])

  const loadMore = useCallback(() => {
    if (!state.next) return
    const id = reqId.current
    setState((s) => ({ ...s, loadingMore: true }))
    listFolder(provider, { folderId: search ? undefined : current.id, q: search || undefined, filter: listFilter, pageToken: state.next }).then(
      (res) => {
        if (id !== reqId.current) return
        setState((s) => ({ ...s, items: [...s.items, ...res.items], next: res.next_page_token, loadingMore: false }))
      },
      (e: unknown) => {
        if (id !== reqId.current) return
        setState((s) => ({ ...s, loadingMore: false, error: errorMessage(e) }))
      },
    )
  }, [provider, current, search, listFilter, state.next])

  const openFolder = (item: CloudItem) => {
    onSelectionChange([])
    setQuery('')
    setSearch('')
    setCrumbs((c) => [...(search ? [root] : c), { id: item.id, name: item.name }])
  }

  const goTo = (index: number) => {
    onSelectionChange([])
    setQuery('')
    setSearch('')
    setCrumbs((c) => c.slice(0, index + 1))
  }

  const selectedIds = useMemo(() => new Set(selected.map((s) => s.id)), [selected])
  const toggle = (item: CloudItem) => {
    if (selectedIds.has(item.id)) onSelectionChange(selected.filter((s) => s.id !== item.id))
    else onSelectionChange(multiple ? [...selected, item] : [item])
  }

  const files = state.items.filter((i) => i.kind === 'file')
  const allSelected = files.length > 0 && files.every((f) => selectedIds.has(f.id))
  const toggleAll = () => {
    if (allSelected) onSelectionChange(selected.filter((s) => !files.some((f) => f.id === s.id)))
    else onSelectionChange([...selected, ...files.filter((f) => !selectedIds.has(f.id))])
  }

  const onRowKey = (e: KeyboardEvent<HTMLLIElement>, item: CloudItem) => {
    if (e.key === 'Enter') {
      e.preventDefault()
      if (item.kind === 'folder') openFolder(item)
      else if (mode === 'open' && onActivateFile) onActivateFile(item)
      else if (mode === 'open') toggle(item)
    } else if (e.key === ' ' && item.kind === 'file' && mode === 'open') {
      e.preventDefault()
      toggle(item)
    } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      const el = e.currentTarget
      const sib = (e.key === 'ArrowDown' ? el.nextElementSibling : el.previousElementSibling) as HTMLElement | null
      sib?.focus()
    } else if (e.key === 'Backspace' && crumbs.length > 1 && !search) {
      e.preventDefault()
      goTo(crumbs.length - 2)
    }
  }

  return (
    <div className={clsx('flex min-h-0 flex-col', className)}>
      <div className="flex flex-wrap items-center gap-2 border-b border-border px-3 py-2.5 sm:px-4">
        <nav aria-label={tr('common.folderPath')} className="min-w-0 flex-1">
          {search ? (
            <div className="flex items-center gap-1.5 text-sm">
              <button type="button" className="rounded-md px-1.5 py-1 text-muted hover:bg-surface-2 hover:text-fg" onClick={() => goTo(0)}>
                <House className="size-4" aria-hidden="true" />
                <span className="sr-only">{root.name}</span>
              </button>
              <ChevronRight className="size-3.5 text-muted" aria-hidden="true" />
              <span className="truncate font-medium">{tr('connectors.fileBrowser.resultsForSearch', { search })}</span>
            </div>
          ) : (
            <ol className="flex min-w-0 flex-wrap items-center gap-0.5 text-sm">
              {crumbs.map((c, i) => {
                const last = i === crumbs.length - 1
                return (
                  <li key={`${c.id}-${i}`} className="flex min-w-0 items-center gap-0.5">
                    {i > 0 && <ChevronRight className="size-3.5 shrink-0 text-muted" aria-hidden="true" />}
                    {last ? (
                      <span aria-current="page" className="truncate px-1.5 py-1 font-medium">
                        {c.name}
                      </span>
                    ) : (
                      <button type="button" className="max-w-[12rem] truncate rounded-md px-1.5 py-1 text-muted hover:bg-surface-2 hover:text-fg" onClick={() => goTo(i)}>
                        {c.name}
                      </button>
                    )}
                  </li>
                )
              })}
            </ol>
          )}
        </nav>
        <div className="relative w-full sm:w-56">
          <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted" aria-hidden="true" />
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') setSearch(query.trim())
              if (e.key === 'Escape' && query) {
                e.stopPropagation()
                setQuery('')
              }
            }}
            placeholder={tr('connectors.fileBrowser.searchProvidername', { providerName })}
            aria-label={tr('connectors.fileBrowser.searchProvidername', { providerName })}
            maxLength={200}
            className="h-9 w-full rounded-lg border border-border bg-surface pr-8 pl-8 text-sm outline-none placeholder:text-muted focus:border-brand-500 focus:ring-2 focus:ring-brand-500/25"
          />
          {query && (
            <button type="button" onClick={() => setQuery('')} className="absolute top-1/2 right-1.5 -translate-y-1/2 rounded p-1 text-muted hover:text-fg" aria-label={tr('connectors.fileBrowser.clearSearch')}>
              <X className="size-3.5" />
            </button>
          )}
        </div>
        {mode === 'open' && (
          <Segmented
            size="sm"
            value={filter}
            onChange={setFilter}
            aria-label={tr('connectors.fileBrowser.fileTypes')}
            options={[
              { value: 'pdf', label: tr('connectors.fileBrowser.pdfConvertible') },
              { value: 'all', label: tr('common.allFiles') },
            ]}
          />
        )}
        <Button variant="ghost" size="sm" onClick={() => setReloadKey((k) => k + 1)} aria-label={tr('common.refresh')} title={tr('common.refresh')}>
          <RefreshCw />
        </Button>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto" aria-busy={state.loading || undefined}>
        {state.loading ? (
          <div className="space-y-2 p-4" aria-label={tr('common.loading')}>
            {Array.from({ length: 6 }, (_, i) => (
              <Skeleton key={i} className="h-10 rounded-lg" />
            ))}
          </div>
        ) : state.error && state.items.length === 0 ? (
          <EmptyState
            compact
            icon={<CloudOff />}
            title={state.errorCode === 'reconnect_required' ? tr('connectors.fileBrowser.connectionExpired') : tr('connectors.fileBrowser.couldNotLoadThisFolder')}
            description={state.error}
            action={
              state.errorCode === 'reconnect_required' && onReconnect ? (
                <Button size="sm" onClick={onReconnect}>
                  {tr('connectors.fileBrowser.connectAgain')}
                </Button>
              ) : (
                <Button size="sm" variant="secondary" leftIcon={<RefreshCw />} onClick={() => setReloadKey((k) => k + 1)}>
                  {tr('common.tryAgain')}
                </Button>
              )
            }
          />
        ) : state.items.length === 0 ? (
          <EmptyState
            compact
            icon={<FolderOpen />}
            title={search ? tr('common.noMatches') : tr('connectors.fileBrowser.thisFolderIsEmpty')}
            description={search ? tr('connectors.fileBrowser.tryADifferentName') : mode === 'open' && filter === 'pdf' ? tr('connectors.fileBrowser.noPdfsOrConvertibleFiles') : undefined}
          />
        ) : (
          <>
            {mode === 'open' && multiple && files.length > 1 && (
              <div className="flex items-center gap-2 border-b border-border px-4 py-1.5 text-xs text-muted">
                <input type="checkbox" className="size-4 accent-brand-600" checked={allSelected} onChange={toggleAll} id={`all-${provider}`} />
                <label htmlFor={`all-${provider}`}>{tr('connectors.fileBrowser.selectAllLengthFiles', { length: files.length })}</label>
              </div>
            )}
            <ul role="listbox" aria-multiselectable={mode === 'open' && multiple ? true : undefined} aria-label={tr('connectors.fileBrowser.filesAndFolders')} className="divide-y divide-border">
              {state.items.map((item) => {
                const isFolder = item.kind === 'folder'
                const isSel = selectedIds.has(item.id)
                const disabled = mode === 'save' && !isFolder
                return (
                  <li
                    key={item.id}
                    role="option"
                    aria-selected={isFolder ? undefined : isSel}
                    aria-disabled={disabled || undefined}
                    tabIndex={disabled ? -1 : 0}
                    onKeyDown={(e) => onRowKey(e, item)}
                    onClick={() => (isFolder ? openFolder(item) : !disabled && toggle(item))}
                    onDoubleClick={() => !isFolder && mode === 'open' && onActivateFile?.(item)}
                    className={clsx(
                      'group flex cursor-pointer items-center gap-3 px-3 py-2 outline-none select-none sm:px-4',
                      'focus-visible:bg-brand-50 focus-visible:ring-2 focus-visible:ring-brand-500 focus-visible:ring-inset dark:focus-visible:bg-brand-500/10',
                      isSel ? 'bg-brand-50 dark:bg-brand-500/10' : 'hover:bg-surface-2',
                      disabled && 'cursor-default opacity-50 hover:bg-transparent',
                    )}
                  >
                    {mode === 'open' && !isFolder ? (
                      <input
                        type="checkbox"
                        tabIndex={-1}
                        aria-hidden="true"
                        className="size-4 shrink-0 accent-brand-600"
                        checked={isSel}
                        onChange={() => toggle(item)}
                        onClick={(e) => e.stopPropagation()}
                      />
                    ) : (
                      <span className="size-4 shrink-0" aria-hidden="true" />
                    )}
                    <ItemIcon item={item} />
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-sm font-medium">{item.name}</div>
                      {(search && item.path) || item.exportable ? (
                        <div className="truncate text-xs text-muted">{item.exportable ? tr('connectors.fileBrowser.importedAsPdf') : item.path}</div>
                      ) : null}
                    </div>
                    <div className="hidden shrink-0 text-xs text-muted tabular-nums sm:block">{formatDate(item.modified)}</div>
                    <div className="w-16 shrink-0 text-right text-xs text-muted tabular-nums">{isFolder ? '' : formatBytes(item.size)}</div>
                    {isFolder && <ChevronRight className="size-4 shrink-0 text-muted opacity-60 group-hover:opacity-100" aria-hidden="true" />}
                  </li>
                )
              })}
            </ul>
            {state.next && (
              <div className="flex justify-center p-3">
                <Button variant="secondary" size="sm" loading={state.loadingMore} onClick={loadMore}>
                  {tr('connectors.fileBrowser.loadMore')}
                </Button>
              </div>
            )}
            {state.error && <p className="px-4 pb-3 text-xs text-red-600 dark:text-red-400">{state.error}</p>}
          </>
        )}
      </div>
    </div>
  )
}
