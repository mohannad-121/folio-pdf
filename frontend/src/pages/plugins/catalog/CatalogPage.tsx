/**
 * Search library (Catalog): build full-text indexes over many PDFs and search them all at once,
 * including comments, bookmarks, form fields, metadata and attachment names. Clicking a hit
 * opens the document in the viewer on that page.
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import { FolderSearch, LibraryBig, Plus } from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, Card, EmptyState, Segmented, Skeleton, toast } from '../../../components/ui'
import { errorMessage, listIndexes, type CatalogIndex } from './catalogApi'
import { CreateIndexDialog } from './CreateIndexDialog'
import { ManagePanel } from './ManagePanel'
import { SearchPanel } from './SearchPanel'
import { useT } from '../../../lib/i18n'

type Tab = 'search' | 'manage'

export default function CatalogPage() {
  const t = useT()
  const [indexes, setIndexes] = useState<CatalogIndex[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [searchIds, setSearchIds] = useState<string[] | 'all'>('all')
  const [tab, setTab] = useState<Tab>('search')
  const [creating, setCreatingState] = useState(false)
  const [createKey, setCreateKey] = useState(0)
  const setCreating = (v: boolean) => {
    if (v) setCreateKey((k) => k + 1)
    setCreatingState(v)
  }

  const reload = useCallback(
    () =>
      listIndexes().then(
        (list) => {
          setIndexes(list)
          setLoadError(null)
          setSelectedId((cur) => (cur && list.some((i) => i.id === cur) ? cur : (list[0]?.id ?? null)))
          setSearchIds((cur) => (cur === 'all' ? cur : cur.filter((id) => list.some((i) => i.id === id))))
        },
        (e: unknown) => {
          setLoadError(errorMessage(e))
          setIndexes([])
        },
      ),
    [],
  )

  useEffect(() => {
    void reload()
  }, [reload])

  const selected = useMemo(() => indexes?.find((i) => i.id === selectedId) ?? null, [indexes, selectedId])

  const onIndexChanged = useCallback((ix: CatalogIndex) => {
    setIndexes((list) => (list ? list.map((i) => (i.id === ix.id ? ix : i)) : list))
  }, [])

  const onIndexDeleted = useCallback(
    (id: string) => {
      setIndexes((list) => (list ? list.filter((i) => i.id !== id) : list))
      setSelectedId(null)
      setTab('search')
      void reload()
    },
    [reload],
  )

  const toggleSearchTarget = (id: string) => {
    setSearchIds((cur) => {
      const all = indexes?.map((i) => i.id) ?? []
      const base = cur === 'all' ? all : cur
      const next = base.includes(id) ? base.filter((x) => x !== id) : [...base, id]
      return next.length === all.length ? 'all' : next
    })
  }

  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:py-10">
      <header className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div className="min-w-0">
          <div className="text-eyebrow mb-1 text-brand-600 dark:text-brand-300">{t('catalog.catalogPage.catalog')}</div>
          <h1 className="text-title text-2xl sm:text-3xl">{t('catalog.catalogPage.searchLibrary')}</h1>
          <p className="mt-1 max-w-2xl text-sm text-muted">
            {t('catalog.catalogPage.indexACollectionOfPdfs')}
          </p>
        </div>
        <Button leftIcon={<Plus />} onClick={() => setCreating(true)}>
          {t('catalog.catalogPage.newIndex')}
        </Button>
      </header>

      <div className="grid gap-6 lg:grid-cols-[18rem_minmax(0,1fr)]">
        <aside aria-label={t('catalog.catalogPage.indexes')} className="space-y-3">
          {indexes === null ? (
            <>
              <Skeleton className="h-20 rounded-2xl" />
              <Skeleton className="h-20 rounded-2xl" />
            </>
          ) : indexes.length === 0 ? (
            <Card padding="sm">
              <EmptyState
                compact
                icon={<LibraryBig />}
                title={loadError ? t('catalog.catalogPage.couldNotLoadIndexes') : t('catalog.catalogPage.noIndexesYet')}
                description={loadError ?? t('catalog.catalogPage.createAnIndexThenDrop')}
                action={
                  <Button size="sm" leftIcon={<Plus />} onClick={() => setCreating(true)}>
                    {t('catalog.catalogPage.createIndex')}
                  </Button>
                }
              />
            </Card>
          ) : (
            <ul className="space-y-2">
              {indexes.map((ix) => {
                const active = ix.id === selectedId
                const searched = searchIds === 'all' || searchIds.includes(ix.id)
                return (
                  <li key={ix.id}>
                    <div
                      className={clsx(
                        'rounded-2xl border bg-surface p-3 transition-colors',
                        active ? 'border-brand-500 ring-1 ring-brand-500/40' : 'border-border hover:border-border-strong',
                      )}
                    >
                      <div className="flex items-start gap-2">
                        <input
                          type="checkbox"
                          className="mt-1 size-4 accent-brand-600"
                          checked={searched}
                          onChange={() => toggleSearchTarget(ix.id)}
                          aria-label={t('catalog.catalogPage.includeNameInSearches', { name: ix.name })}
                        />
                        <button
                          type="button"
                          className="min-w-0 flex-1 text-left"
                          onClick={() => {
                            setSelectedId(ix.id)
                            setTab('manage')
                          }}
                        >
                          <div className="truncate text-sm font-semibold">{ix.name}</div>
                          {ix.description && <div className="truncate text-xs text-muted">{ix.description}</div>}
                          <div className="mt-1.5 flex flex-wrap gap-1.5">
                            <Badge>{t('catalog.catalogPage.docCountDocs', { doc_count: ix.doc_count })}</Badge>
                            <Badge>{t('catalog.catalogPage.pageCountPages', { page_count: ix.page_count })}</Badge>
                            {ix.deleted_count > 0 && <Badge tone="warning">{t('catalog.catalogPage.deletedCountToPurge', { deleted_count: ix.deleted_count })}</Badge>}
                            {ix.needs_rebuild && <Badge tone="warning">{t('catalog.catalogPage.rebuildNeeded')}</Badge>}
                          </div>
                        </button>
                      </div>
                    </div>
                  </li>
                )
              })}
            </ul>
          )}
          {indexes && indexes.length > 1 && (
            <p className="px-1 text-xs text-muted">{t('catalog.catalogPage.tickTheIndexesToInclude')}</p>
          )}
        </aside>

        <section className="min-w-0 space-y-4">
          <Segmented<Tab>
            value={tab}
            onChange={setTab}
            aria-label={t('catalog.catalogPage.catalogView')}
            options={[
              { value: 'search', label: t('common.search'), icon: <FolderSearch size={14} /> },
              { value: 'manage', label: selected ? t('catalog.catalogPage.manageName', { name: selected.name }) : t('catalog.catalogPage.manageIndex'), icon: <LibraryBig size={14} />, disabled: !selected },
            ]}
          />
          {tab === 'search' || !selected ? (
            <SearchPanel indexes={indexes ?? []} searchIds={searchIds} onCreate={() => setCreating(true)} />
          ) : (
            <ManagePanel key={selected.id} index={selected} onChanged={onIndexChanged} onDeleted={onIndexDeleted} />
          )}
        </section>
      </div>

      <CreateIndexDialog
        key={createKey}
        open={creating}
        onClose={() => setCreating(false)}
        onCreated={(ix) => {
          setCreating(false)
          setIndexes((list) => [...(list ?? []), ix].sort((a, b) => a.name.localeCompare(b.name)))
          setSelectedId(ix.id)
          setTab('manage')
          toast.success(t('catalog.catalogPage.indexCreated'), t('catalog.catalogPage.dropPdfsOntoItTo'))
        }}
      />
    </div>
  )
}
