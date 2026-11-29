import { useCallback, useEffect, useId, useState, type FormEvent } from 'react'
import { Plus, Share2, X } from 'lucide-react'
import { Badge, Button, Card, EmptyState, Skeleton, toast } from '../../../components/ui'
import { useAuth } from '../../../lib/auth'
import { ErrorNote } from './TeamsPage'
import { addShared, errorMessage, fmtDate, isAdmin, listShareable, listShared, removeShared, SHARE_KINDS, type Org, type ShareableResponse, type ShareKind, type SharedItem } from './teamsApi'
import { useT } from '../../../lib/i18n'

const KIND_LABEL = Object.fromEntries(SHARE_KINDS.map((k) => [k.value, k.label])) as Record<ShareKind, string>

export function SharedPanel({ org }: { org: Org }) {
  const t = useT()
  const myId = useAuth((s) => s.me?.user?.id)
  const admin = isAdmin(org.role)
  const [items, setItems] = useState<SharedItem[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [filter, setFilter] = useState<ShareKind | ''>('')
  const [busy, setBusy] = useState<string | null>(null)

  const load = useCallback(
    () =>
      listShared(org.id).then(
        (list) => {
          setItems(list)
          setError(null)
        },
        (e: unknown) => setError(errorMessage(e)),
      ),
    [org.id],
  )
  useEffect(() => {
    void load()
  }, [load])

  const remove = async (it: SharedItem) => {
    setBusy(it.id)
    try {
      await removeShared(org.id, it.id)
      setItems((l) => (l ? l.filter((x) => x.id !== it.id) : l))
      toast.success(t('teams.sharedPanel.noLongerShared'), it.label || it.ref_id)
    } catch (e) {
      toast.error(t('common.couldNotRemove'), errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  const shown = (items ?? []).filter((x) => !filter || x.kind === filter)

  return (
    <div className="space-y-4">
      <p className="text-sm text-muted">
        {t('teams.sharedPanel.resourcesSharedHereAppearFor')}
      </p>
      {admin && <AddShared org={org} onAdded={(it) => setItems((l) => [it, ...(l ?? []).filter((x) => x.id !== it.id)])} />}
      {error && <ErrorNote message={error} onRetry={() => void load()} />}
      <Card padding="none">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border p-4">
          <h2 className="text-base font-semibold text-fg">{t('teams.sharedPanel.sharedWithTheOrganization')}</h2>
          <select className="field h-9 w-auto" value={filter} onChange={(e) => setFilter(e.target.value as ShareKind | '')} aria-label={t('teams.sharedPanel.filterByType')}>
            <option value="">{t('teams.sharedPanel.allTypes')}</option>
            {SHARE_KINDS.map((k) => (
              <option key={k.value} value={k.value}>
                {k.label}
              </option>
            ))}
          </select>
        </div>
        {items === null ? (
          <div className="space-y-2 p-4" aria-busy="true">
            <Skeleton className="h-10" />
            <Skeleton className="h-10" />
          </div>
        ) : shown.length === 0 ? (
          <EmptyState compact icon={<Share2 />} title={t('teams.sharedPanel.nothingSharedYet')} description={admin ? t('teams.sharedPanel.pickOneOfYourTemplates') : t('teams.sharedPanel.adminsCanShareTemplatesStamps')} />
        ) : (
          <ul className="divide-y divide-border">
            {shown.map((it) => (
              <li key={it.id} className="flex flex-wrap items-center gap-3 px-4 py-3">
                <Badge tone="brand">{KIND_LABEL[it.kind]}</Badge>
                <div className="min-w-0 flex-1">
                  <div className="truncate font-medium text-fg">{it.label || it.ref_id}</div>
                  <div className="truncate text-xs text-muted">
                    <code className="font-mono">{it.ref_id}</code> {t('teams.sharedPanel.sharedBy')} {it.shared_by.name || it.shared_by.email || t('teams.sharedPanel.aFormerMember')} {t('teams.sharedPanel.onDate', { date: fmtDate(it.created) })}
                  </div>
                </div>
                {(admin || it.shared_by.id === myId) && (
                  <Button size="xs" variant="ghost" leftIcon={<X />} loading={busy === it.id} onClick={() => void remove(it)} aria-label={t('teams.sharedPanel.stopSharingLabel', { label: it.label || it.ref_id })}>
                    {t('teams.sharedPanel.unshare')}
                  </Button>
                )}
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  )
}

function AddShared({ org, onAdded }: { org: Org; onAdded: (it: SharedItem) => void }) {
  const t = useT()
  const id = useId()
  const [kind, setKind] = useState<ShareKind>('template')
  const [options, setOptions] = useState<ShareableResponse | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [ref, setRef] = useState('')
  const [label, setLabel] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let live = true
    listShareable(org.id, kind).then(
      (r) => {
        if (live) setOptions(r)
      },
      (e: unknown) => {
        if (live) setLoadError(errorMessage(e))
      },
    )
    return () => {
      live = false
    }
  }, [org.id, kind])

  const changeKind = (k: ShareKind) => {
    setKind(k)
    setOptions(null)
    setLoadError(null)
    setRef('')
  }

  // When the owning tool isn't installed we can't list its items: fall back to typing the id.
  const manual = options !== null && !options.available
  const valid = /^[A-Za-z0-9_.:-]{1,128}$/.test(ref.trim())
  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (!valid) return
    setBusy(true)
    try {
      const it = await addShared(org.id, kind, ref.trim(), label.trim())
      onAdded(it)
      setOptions((o) => (o ? { ...o, items: o.items.map((x) => (x.ref_id === it.ref_id ? { ...x, shared: true } : x)) } : o))
      setRef('')
      setLabel('')
      toast.success(t('teams.sharedPanel.sharedWithTheOrganization'), it.label || undefined)
    } catch (err) {
      toast.error(t('teams.sharedPanel.couldNotShare'), errorMessage(err))
    } finally {
      setBusy(false)
    }
  }
  const choices = (options?.items ?? []).filter((x) => !x.shared)
  return (
    <Card padding="md">
      <form onSubmit={submit} className="grid gap-3 sm:grid-cols-[10rem_1fr_1fr_auto] sm:items-end">
        <div>
          <label htmlFor={`${id}-kind`} className="mb-1.5 block text-xs font-medium text-muted">
            {t('common.type')}
          </label>
          <select id={`${id}-kind`} className="field h-10" value={kind} onChange={(e) => changeKind(e.target.value as ShareKind)}>
            {SHARE_KINDS.map((k) => (
              <option key={k.value} value={k.value}>
                {k.label}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor={`${id}-ref`} className="mb-1.5 block text-xs font-medium text-muted">
            {manual ? t('teams.sharedPanel.resourceId') : t('teams.sharedPanel.yourValue', { value: KIND_LABEL[kind].toLowerCase() })}
          </label>
          {manual ? (
            <input id={`${id}-ref`} className="field h-10 font-mono" value={ref} onChange={(e) => setRef(e.target.value)} placeholder="e.g. 3f2a…" maxLength={128} aria-invalid={ref !== '' && !valid} />
          ) : options === null && !loadError ? (
            <Skeleton className="h-10" />
          ) : (
            <select id={`${id}-ref`} className="field h-10" value={ref} onChange={(e) => setRef(e.target.value)} disabled={!!loadError || choices.length === 0} aria-describedby={`${id}-hint`}>
              <option value="">{loadError ? t('teams.sharedPanel.couldNotLoad') : choices.length === 0 ? t('teams.sharedPanel.nothingLeftToShare') : t('teams.sharedPanel.choose')}</option>
              {choices.map((c) => (
                <option key={c.ref_id} value={c.ref_id}>
                  {c.label || c.ref_id}
                </option>
              ))}
            </select>
          )}
        </div>
        <div>
          <label htmlFor={`${id}-label`} className="mb-1.5 block text-xs font-medium text-muted">
            {t('teams.sharedPanel.displayNameOptional')}
          </label>
          <input id={`${id}-label`} className="field h-10" value={label} onChange={(e) => setLabel(e.target.value)} placeholder={t('teams.sharedPanel.defaultsToItsName')} maxLength={200} />
        </div>
        <Button type="submit" leftIcon={<Plus />} loading={busy} disabled={!valid}>
          {t('common.share')}
        </Button>
        <p id={`${id}-hint`} className="text-xs text-muted sm:col-span-4" role={loadError ? 'alert' : undefined}>
          {loadError
            ? loadError
            : manual
              ? t('teams.sharedPanel.thisServerDoesNotHave')
              : options && options.items.length === 0
                ? t('teams.sharedPanel.youHaveNoValueYet', { value: KIND_LABEL[kind].toLowerCase() })
                : t('teams.sharedPanel.youCanShareResourcesYou')}
        </p>
      </form>
    </Card>
  )
}
