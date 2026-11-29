/**
 * Cloud storage: connect Google Drive, Dropbox, OneDrive/SharePoint and Box, browse them, import
 * files into AM PDF Editor (open in the viewer or send to a tool) and save AM PDF Editor files back.
 * Also serves the tool cards /tools/cloud-import and /tools/cloud-export.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { Check, CloudDownload, CloudUpload, Copy, ExternalLink, Eye, Info, Plug, Send, Unplug, Upload } from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, Card, Dialog, EmptyState, Skeleton, toast } from '../../../components/ui'
import { downloadUrl, uploadFiles, type FileOut } from '../../../lib/api'
import { TOOLS } from '../../../lib/tools'
import { useRecentFiles } from '../../../tools/store'
import { isDesktop } from '../../../viewer/desktop'
import CloudPicker from './CloudPicker'
import {
  callbackErrorMessage,
  conversionToolFor,
  disconnect,
  errorMessage,
  formatBytes,
  importItems,
  opensInViewer,
  type CloudItem,
  type CloudProvider,
  type ProviderId,
} from './connectorsClient'
import { FileBrowser } from './FileBrowser'
import { ProviderLogo } from './ProviderLogo'
import { rememberedProvider, rememberProvider, startConnect, useProviders } from './useProviders'
import { translate, useT } from '../../../lib/i18n'

type Focus = 'browse' | 'save'

export default function ConnectorsPage() {
  const tr = useT()
  const location = useLocation()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const { providers, loginRequired, error, reload } = useProviders()
  const initialFocus: Focus = location.pathname.endsWith('/cloud-export') ? 'save' : 'browse'
  const [focus, setFocus] = useState<Focus>(initialFocus)
  const [active, setActive] = useState<ProviderId | null>(null)
  const [connecting, setConnecting] = useState<ProviderId | null>(null)
  const [confirmDisconnect, setConfirmDisconnect] = useState<CloudProvider | null>(null)
  const browserRef = useRef<HTMLDivElement>(null)

  // Report the OAuth callback result (?connected=google / ?error=access_denied&provider=box).
  useEffect(() => {
    const ok = params.get('connected')
    const err = params.get('error')
    if (!ok && !err) return
    const name = (id: string | null) => providers?.find((p) => p.id === id)?.name ?? translate('connectors.connectorsPage.theAccount')
    if (ok && providers) {
      toast.success(translate('connectors.connectorsPage.nameConnected', { name: name(ok) }))
      rememberProvider(ok as ProviderId)
    } else if (err) {
      toast.error(translate('connectors.connectorsPage.couldNotConnectReplace', { replace: name(params.get('provider')).replace('The account', 'the account') }), callbackErrorMessage(err))
    }
    if (ok && !providers) return // wait for the provider list to name it
    const next = new URLSearchParams(params)
    ;['connected', 'error', 'provider'].forEach((k) => next.delete(k))
    setParams(next, { replace: true })
  }, [params, providers, setParams])

  const connected = useMemo(() => (providers ?? []).filter((p) => p.connected), [providers])
  const pref = active && connected.some((p) => p.id === active) ? active : rememberedProvider()
  const activeId: ProviderId | null = connected.find((p) => p.id === pref)?.id ?? connected[0]?.id ?? null

  // Desktop: the consent screen opens in the system browser and we wait for it (cancellable).
  const connectAbort = useRef<AbortController | null>(null)
  useEffect(() => () => connectAbort.current?.abort(), [])
  const connect = async (id: ProviderId) => {
    connectAbort.current?.abort()
    const ctrl = new AbortController()
    connectAbort.current = ctrl
    setConnecting(id)
    try {
      const outcome = await startConnect(id, location.pathname, ctrl.signal)
      if (outcome === 'connected') {
        toast.success(tr('connectors.connectorsPage.nameConnected', { name: providers?.find((p) => p.id === id)?.name ?? tr('connectors.connectorsPage.theAccount') }))
        rememberProvider(id)
        setActive(id)
        await reload()
        setConnecting(null)
      }
    } catch {
      if (connectAbort.current === ctrl) setConnecting(null)
    }
  }
  const cancelConnect = () => {
    connectAbort.current?.abort()
    connectAbort.current = null
    setConnecting(null)
  }

  const doDisconnect = async (p: CloudProvider) => {
    try {
      const res = await disconnect(p.id)
      toast.success(tr('connectors.connectorsPage.nameDisconnected', { name: p.name }), res.revoked ? tr('connectors.connectorsPage.foliosAccessWasRevokedAt') : tr('connectors.connectorsPage.removeFolioFromYourAccounts'))
      if (active === p.id) setActive(null)
      await reload()
    } catch (e) {
      toast.error(tr('connectors.connectorsPage.couldNotDisconnect'), errorMessage(e))
    } finally {
      setConfirmDisconnect(null)
    }
  }

  const browse = (id: ProviderId) => {
    setActive(id)
    rememberProvider(id)
    setFocus('browse')
    window.setTimeout(() => browserRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 30)
  }

  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:py-10">
      <header className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div className="min-w-0">
          <div className="text-eyebrow mb-1 text-brand-600 dark:text-brand-300">{tr('connectors.connectorsPage.connectors')}</div>
          <h1 className="text-title text-2xl sm:text-3xl">{tr('connectors.connectorsPage.cloudStorage')}</h1>
          <p className="mt-1 max-w-2xl text-sm text-muted">
            {tr('connectors.connectorsPage.openFilesFromGoogleDrive')}
          </p>
        </div>
        {connected.length > 0 && (
          <div className="flex gap-2">
            <Button variant={focus === 'browse' ? 'primary' : 'secondary'} leftIcon={<CloudDownload />} onClick={() => setFocus('browse')}>
              {tr('connectors.connectorsPage.importFiles')}
            </Button>
            <Button variant={focus === 'save' ? 'primary' : 'secondary'} leftIcon={<CloudUpload />} onClick={() => setFocus('save')}>
              {tr('connectors.connectorsPage.saveToCloud')}
            </Button>
          </div>
        )}
      </header>

      {loginRequired ? (
        <Card>
          <EmptyState
            icon={<Plug />}
            title={tr('connectors.connectorsPage.signInToConnectCloud')}
            description={tr('connectors.connectorsPage.connectionsBelongToYourFolio')}
            action={
              <Link to={`/login?next=${encodeURIComponent(location.pathname)}`} className="inline-flex h-10 items-center rounded-lg bg-brand-600 px-4 text-sm font-medium text-white hover:bg-brand-500">
                {tr('common.signIn')}
              </Link>
            }
          />
        </Card>
      ) : (
        <>
          <section aria-label={tr('connectors.connectorsPage.providers')} className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            {providers === null
              ? Array.from({ length: 4 }, (_, i) => <Skeleton key={i} className="h-44 rounded-2xl" />)
              : providers.map((p) => (
                  <ProviderCard
                    key={p.id}
                    p={p}
                    active={p.id === activeId}
                    connecting={connecting === p.id}
                    onConnect={() => void connect(p.id)}
                    onCancelConnect={cancelConnect}
                    onDisconnect={() => setConfirmDisconnect(p)}
                    onBrowse={() => browse(p.id)}
                  />
                ))}
          </section>
          {error && <p className="mt-4 text-sm text-red-600 dark:text-red-400">{error}</p>}

          <div ref={browserRef} className="mt-8 scroll-mt-20">
            {providers !== null && connected.length === 0 ? (
              <Card tone="wash">
                <EmptyState
                  compact
                  icon={<CloudDownload />}
                  title={tr('connectors.connectorsPage.connectAnAccountToBrowse')}
                  description={providers.some((p) => p.configured) ? tr('connectors.connectorsPage.chooseAProviderAboveYou') : tr('connectors.connectorsPage.noProviderIsConfiguredOn')}
                />
              </Card>
            ) : focus === 'save' ? (
              <SavePanel />
            ) : (
              activeId && (
                <BrowsePanel key={activeId} provider={connected.find((p) => p.id === activeId)} connected={connected} onSwitch={browse} onReconnect={() => void connect(activeId)} navigate={navigate} />
              )
            )}
          </div>
        </>
      )}

      <Dialog open={confirmDisconnect !== null} onClose={() => setConfirmDisconnect(null)} size="sm" title={tr('connectors.connectorsPage.disconnectName', { name: confirmDisconnect?.name ?? '' })} description={tr('connectors.connectorsPage.folioDeletesItsStoredAccess')}>
        <div className="flex justify-end gap-2 px-5 py-4">
          <Button variant="ghost" onClick={() => setConfirmDisconnect(null)}>
            {tr('common.cancel')}
          </Button>
          <Button variant="danger" leftIcon={<Unplug />} onClick={() => confirmDisconnect && void doDisconnect(confirmDisconnect)}>
            {tr('connectors.connectorsPage.disconnect')}
          </Button>
        </div>
      </Dialog>
    </div>
  )
}

// ---- provider card ---------------------------------------------------------------------------------

function CopyButton({ value, label }: { value: string; label: string }) {
  const tr = useT()
  const [done, setDone] = useState(false)
  return (
    <button
      type="button"
      className="shrink-0 rounded-md p-1 text-muted hover:bg-surface-3 hover:text-fg"
      aria-label={label}
      title={label}
      onClick={() => {
        void navigator.clipboard?.writeText(value).then(
          () => {
            setDone(true)
            window.setTimeout(() => setDone(false), 1500)
          },
          () => toast.error(tr('common.couldNotCopy')),
        )
      }}
    >
      {done ? <Check className="size-3.5 text-emerald-600" /> : <Copy className="size-3.5" />}
    </button>
  )
}

function ProviderCard({ p, active, connecting, onConnect, onCancelConnect, onDisconnect, onBrowse }: { p: CloudProvider; active: boolean; connecting: boolean; onConnect: () => void; onCancelConnect: () => void; onDisconnect: () => void; onBrowse: () => void }) {
  const tr = useT()
  const [setupOpen, setSetupOpen] = useState(false)
  const status = !p.configured ? (
    <Badge tone="neutral">{tr('connectors.connectorsPage.notConfigured')}</Badge>
  ) : p.needs_reconnect ? (
    <Badge tone="warning" dot>
      {tr('connectors.connectorsPage.reconnectNeeded')}
    </Badge>
  ) : p.connected ? (
    <Badge tone="success" dot>
      {tr('connectors.connectorsPage.connected')}
    </Badge>
  ) : (
    <Badge tone="neutral">{tr('connectors.connectorsPage.notConnected')}</Badge>
  )
  return (
    <Card padding="none" className={clsx('flex flex-col transition-shadow', active && 'ring-2 ring-brand-500/50')}>
      <div className="flex items-start gap-3 p-4">
        <ProviderLogo provider={p.id} size="lg" />
        <div className="min-w-0 flex-1">
          <h2 className="truncate text-sm font-semibold tracking-tight">{p.name}</h2>
          <div className="mt-1">{status}</div>
        </div>
      </div>
      <div className="min-h-10 px-4 text-xs text-muted">
        {p.connected ? (
          <p className="truncate" title={p.account_email ?? undefined}>
            {p.account_name && p.account_email && p.account_name !== p.account_email ? `${p.account_name} · ` : ''}
            {p.account_email ?? p.account_name ?? tr('connectors.connectorsPage.connectedAccount')}
          </p>
        ) : p.configured ? (
          <p>{tr('connectors.connectorsPage.signInWithValueTo', { value: p.name.split(' ')[0] })}</p>
        ) : (
          <p>{tr('connectors.connectorsPage.theServerAdministratorHasTo', { value: p.name.split(' ')[0] })}</p>
        )}
      </div>
      <div className="mt-auto flex flex-wrap gap-2 border-t border-border p-3">
        {!p.configured ? (
          <Button size="sm" variant="secondary" leftIcon={<Info />} onClick={() => setSetupOpen(true)} aria-haspopup="dialog">
            {tr('connectors.connectorsPage.setupInstructions')}
          </Button>
        ) : p.connected && !p.needs_reconnect ? (
          <>
            <Button size="sm" onClick={onBrowse} leftIcon={<Eye />}>
              {tr('connectors.connectorsPage.browse')}
            </Button>
            <Button size="sm" variant="ghost" onClick={onDisconnect} leftIcon={<Unplug />}>
              {tr('connectors.connectorsPage.disconnect')}
            </Button>
          </>
        ) : (
          <>
            <Button size="sm" onClick={onConnect} loading={connecting} leftIcon={<Plug />}>
              {p.needs_reconnect ? tr('connectors.connectorsPage.reconnect') : tr('connectors.connectorsPage.connect')}
            </Button>
            {connecting && isDesktop() && (
              <Button size="sm" variant="ghost" onClick={onCancelConnect}>
                {tr('common.cancel')}
              </Button>
            )}
            {p.connected && !connecting && (
              <Button size="sm" variant="ghost" onClick={onDisconnect} leftIcon={<Unplug />}>
                {tr('connectors.connectorsPage.disconnect')}
              </Button>
            )}
          </>
        )}
      </div>
      <Dialog open={setupOpen} onClose={() => setSetupOpen(false)} title={tr('connectors.connectorsPage.setUpName', { name: p.name })} description={tr('connectors.connectorsPage.registerAnOauthAppWith')}>
        <div className="space-y-4 px-5 py-4 text-sm">
          <ol className="list-decimal space-y-3 pl-5">
            <li>
              {tr('connectors.connectorsPage.createAnOauthAppIn')}
              <a href={p.console_url} target="_blank" rel="noreferrer noopener" className="inline-flex items-center gap-1 font-medium text-brand-600 hover:underline dark:text-brand-300">
                {tr('connectors.connectorsPage.valueDeveloperConsole', { value: p.name.split(' ')[0] })} <ExternalLink className="size-3" aria-hidden="true" />
              </a>
              .
            </li>
            <li>
              {tr('connectors.connectorsPage.addThisRedirectUriTo')}
              <div className="mt-1.5 flex items-center gap-1 rounded-lg border border-border bg-surface-2 px-2.5 py-1.5">
                <code className="min-w-0 flex-1 truncate font-mono text-xs">{p.redirect_uri}</code>
                <CopyButton value={p.redirect_uri} label={tr('connectors.connectorsPage.copyRedirectUri')} />
              </div>
            </li>
            <li>
              {tr('connectors.connectorsPage.setTheseEnvironmentVariablesIn')} <code className="font-mono text-xs">backend/.env</code> {tr('connectors.connectorsPage.orYourContainerSettings')}
              <ul className="mt-1.5 space-y-1">
                {p.env_vars.map((v) => (
                  <li key={v} className="flex items-center gap-1 rounded-lg border border-border bg-surface-2 px-2.5 py-1.5">
                    <code className="min-w-0 flex-1 truncate font-mono text-xs">{v}=…</code>
                    <CopyButton value={`${v}=`} label={tr('connectors.connectorsPage.copyV', { v })} />
                  </li>
                ))}
              </ul>
            </li>
          </ol>
          <p className="text-xs text-muted">
            {tr('connectors.connectorsPage.behindAProxySet')} <code className="font-mono">FOLIO_PUBLIC_API_URL</code> {tr('connectors.connectorsPage.soTheRedirectUriUses')} <code className="font-mono">FOLIO_CONNECTOR_KEY</code> {tr('connectors.connectorsPage.toKeepStoredConnectionsReadable')}
          </p>
        </div>
      </Dialog>
    </Card>
  )
}

// ---- browse / import ----------------------------------------------------------------------------------

const CHAIN_TOOLS = TOOLS.filter((t) => t.input.kind === 'pdf' || t.input.kind === 'any' || t.input.kind === 'office' || t.input.kind === 'images')

function BrowsePanel({
  provider,
  connected,
  onSwitch,
  onReconnect,
  navigate,
}: {
  provider: CloudProvider | undefined
  connected: CloudProvider[]
  onSwitch: (id: ProviderId) => void
  onReconnect: () => void
  navigate: ReturnType<typeof useNavigate>
}) {
  const tr = useT()
  const [selected, setSelected] = useState<CloudItem[]>([])
  const [busy, setBusy] = useState<'import' | 'view' | 'tool' | null>(null)
  const [toLibrary, setToLibrary] = useState(false)
  const [tool, setTool] = useState('')
  const [imported, setImported] = useState<FileOut[]>([])
  const addRecent = useRecentFiles((s) => s.add)

  const run = useCallback(
    async (items: CloudItem[], then: 'import' | 'view' | 'tool') => {
      if (!provider || !items.length) return
      setBusy(then)
      try {
        const res = await importItems(provider.id, items.map((i) => i.id), toLibrary)
        res.files.forEach((f) => addRecent(f, 'upload'))
        if (res.errors.length) toast.error(tr('connectors.connectorsPage.lengthFileValueCouldNot', { length: res.errors.length, value: res.errors.length > 1 ? 's' : '' }), res.errors[0].message)
        if (res.library && !res.library.saved && res.library.reason) toast.info(tr('connectors.connectorsPage.notAddedToTheLibrary'), res.library.reason)
        if (!res.files.length) return
        setSelected([])
        if (then === 'view') {
          const f = res.files[0]
          if (f.content_type === 'application/pdf' || /\.pdf$/i.test(f.name)) navigate(`/view/${f.file_id}`)
          else {
            // The viewer renders PDFs only: hand other files to the tool that converts them.
            const conv = conversionToolFor(f.name)
            if (conv) navigate(`/tools/${conv}`, { state: { files: [f] } })
            else {
              setImported((cur) => [f, ...cur].slice(0, 30))
              toast.info(tr('connectors.connectorsPage.imported'), tr('connectors.connectorsPage.nameIsNotAPdf', { name: f.name }))
            }
          }
        }
        else if (then === 'tool' && tool) navigate(`/tools/${tool}`, { state: { files: res.files } })
        else {
          setImported((cur) => [...res.files, ...cur].slice(0, 30))
          toast.success(tr('connectors.connectorsPage.importedLengthFileValue', { length: res.files.length, value: res.files.length > 1 ? 's' : '' }))
        }
      } catch (e) {
        toast.error(tr('connectors.connectorsPage.importFailed'), errorMessage(e))
      } finally {
        setBusy(null)
      }
    },
    [provider, toLibrary, tool, navigate, addRecent, tr],
  )

  if (!provider) return null
  return (
    <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]">
      <Card padding="none" className="overflow-hidden">
        <div className="flex items-center gap-2 border-b border-border px-4 py-2.5">
          {connected.length > 1 ? (
            <div role="tablist" aria-label={tr('connectors.connectorsPage.connectedAccounts')} className="flex flex-wrap gap-1">
              {connected.map((p) => (
                <button
                  key={p.id}
                  role="tab"
                  type="button"
                  aria-selected={p.id === provider.id}
                  onClick={() => onSwitch(p.id)}
                  className={clsx('flex items-center gap-2 rounded-lg px-2.5 py-1.5 text-sm font-medium transition-colors', p.id === provider.id ? 'bg-surface-2 text-fg' : 'text-muted hover:text-fg')}
                >
                  <ProviderLogo provider={p.id} size="sm" />
                  {p.name}
                </button>
              ))}
            </div>
          ) : (
            <div className="flex items-center gap-2 text-sm font-medium">
              <ProviderLogo provider={provider.id} size="sm" />
              {provider.name}
            </div>
          )}
        </div>
        <FileBrowser
          key={provider.id}
          provider={provider.id}
          providerName={provider.name}
          mode="open"
          selected={selected}
          onSelectionChange={setSelected}
          onActivateFile={(item) => void run([item], 'view')}
          onReconnect={onReconnect}
          className="h-[min(34rem,65vh)]"
        />
      </Card>

      <aside aria-label={tr('connectors.connectorsPage.selection')} className="space-y-4">
        <Card>
          <h2 className="text-sm font-semibold tracking-tight">{selected.length ? tr('connectors.connectorsPage.lengthSelected', { length: selected.length }) : tr('connectors.connectorsPage.nothingSelected')}</h2>
          <p className="mt-1 text-xs text-muted">
            {selected.length
              ? `${formatBytes(selected.reduce((n, s) => n + (s.size ?? 0), 0)) || tr('connectors.connectorsPage.sizeUnknown')}${selected.some((s) => s.exportable) ? tr('connectors.connectorsPage.googleFilesArriveAsPdf') : ''}`
              : tr('connectors.connectorsPage.tickFilesOnTheLeft')}
          </p>
          <div className="mt-4 space-y-2">
            {selected.length === 1 && !opensInViewer(selected[0]) && conversionToolFor(selected[0].name) ? (
              <Button block leftIcon={<Eye />} loading={busy === 'view'} onClick={() => void run(selected, 'view')}>
                {tr('connectors.connectorsPage.convertToPdf')}
              </Button>
            ) : (
              <Button block leftIcon={<Eye />} disabled={selected.length !== 1 || !opensInViewer(selected[0])} loading={busy === 'view'} onClick={() => void run(selected, 'view')}>
                {tr('common.openInViewer')}
              </Button>
            )}
            <Button block variant="secondary" leftIcon={<CloudDownload />} disabled={!selected.length} loading={busy === 'import'} onClick={() => void run(selected, 'import')}>
              {tr('connectors.connectorsPage.importToFolio')}
            </Button>
            <div className="flex gap-2">
              <label className="sr-only" htmlFor="cx-tool">
                {tr('connectors.connectorsPage.tool')}
              </label>
              <select id="cx-tool" value={tool} onChange={(e) => setTool(e.target.value)} className="h-10 min-w-0 flex-1 rounded-lg border border-border bg-surface px-2 text-sm outline-none focus:border-brand-500">
                <option value="">{tr('connectors.connectorsPage.sendToATool')}</option>
                {CHAIN_TOOLS.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.name}
                  </option>
                ))}
              </select>
              <Button variant="secondary" aria-label={tr('connectors.connectorsPage.sendToTool')} title={tr('connectors.connectorsPage.sendToTool')} disabled={!selected.length || !tool} loading={busy === 'tool'} onClick={() => void run(selected, 'tool')}>
                <Send />
              </Button>
            </div>
            <label className="flex items-center gap-2 pt-1 text-xs text-muted">
              <input type="checkbox" className="size-4 accent-brand-600" checked={toLibrary} onChange={(e) => setToLibrary(e.target.checked)} />
              {tr('connectors.connectorsPage.alsoKeepACopyIn')}
            </label>
          </div>
        </Card>

        {imported.length > 0 && (
          <Card>
            <h2 className="text-sm font-semibold tracking-tight">{tr('connectors.connectorsPage.imported')}</h2>
            <ul className="mt-2 divide-y divide-border">
              {imported.map((f) => (
                <li key={f.file_id} className="flex items-center gap-2 py-2 text-sm">
                  <span className="min-w-0 flex-1 truncate" title={f.name}>
                    {f.name}
                  </span>
                  <Link to={`/view/${f.file_id}`} className="text-xs font-medium text-brand-600 hover:underline dark:text-brand-300">
                    {tr('common.open')}
                  </Link>
                  <a href={downloadUrl(f)} className="text-xs font-medium text-muted hover:text-fg" download>
                    {tr('common.download')}
                  </a>
                </li>
              ))}
            </ul>
          </Card>
        )}
      </aside>
    </div>
  )
}

// ---- save to cloud --------------------------------------------------------------------------------------

function SavePanel() {
  const tr = useT()
  const location = useLocation()
  const recent = useRecentFiles((s) => s.files)
  const stateFiles = (location.state as { files?: FileOut[] } | null)?.files
  const [file, setFile] = useState<FileOut | null>(stateFiles?.[0] ?? null)
  const [uploading, setUploading] = useState(false)
  const [pickerOpen, setPickerOpen] = useState(false)
  const [saved, setSaved] = useState<{ name: string; url: string | null; provider: string }[]>([])
  const input = useRef<HTMLInputElement>(null)

  const onUpload = async (list: FileList | null) => {
    if (!list?.length) return
    setUploading(true)
    try {
      const [f] = await uploadFiles([list[0]])
      setFile(f)
      setPickerOpen(true)
    } catch (e) {
      toast.error(tr('common.uploadFailed'), errorMessage(e))
    } finally {
      setUploading(false)
      if (input.current) input.current.value = ''
    }
  }

  return (
    <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]">
      <Card>
        <h2 className="text-base font-semibold tracking-tight">{tr('connectors.connectorsPage.saveAFileToCloud')}</h2>
        <p className="mt-1 text-sm text-muted">{tr('connectors.connectorsPage.pickAFolioFileA')}</p>
        <div className="mt-4 flex flex-wrap gap-2">
          <input ref={input} type="file" className="sr-only" tabIndex={-1} onChange={(e) => void onUpload(e.target.files)} aria-hidden="true" />
          <Button variant="secondary" leftIcon={<Upload />} loading={uploading} onClick={() => input.current?.click()}>
            {tr('connectors.connectorsPage.uploadAFile')}
          </Button>
          {file && (
            <Button leftIcon={<CloudUpload />} onClick={() => setPickerOpen(true)}>
              {tr('connectors.connectorsPage.chooseFolderForValue', { value: file.name.length > 28 ? `${file.name.slice(0, 28)}…` : file.name })}
            </Button>
          )}
        </div>
        <h3 className="mt-6 text-xs font-semibold tracking-wide text-muted uppercase">{tr('connectors.connectorsPage.recentFiles')}</h3>
        {recent.length === 0 ? (
          <p className="mt-2 text-sm text-muted">{tr('connectors.connectorsPage.noRecentFilesInThis')}</p>
        ) : (
          <ul className="mt-2 divide-y divide-border rounded-xl border border-border" aria-label={tr('connectors.connectorsPage.recentFiles')}>
            {recent.slice(0, 12).map((r) => {
              const isSel = file?.file_id === r.file_id
              return (
                <li key={r.file_id}>
                  <button
                    type="button"
                    aria-pressed={isSel}
                    onClick={() => {
                      setFile({ file_id: r.file_id, name: r.name, size: r.size, content_type: r.content_type, download_url: `/api/files/${r.file_id}/download`, page_count: r.page_count ?? null })
                      setPickerOpen(true)
                    }}
                    className={clsx('flex w-full items-center gap-3 px-3 py-2 text-left text-sm transition-colors', isSel ? 'bg-brand-50 dark:bg-brand-500/10' : 'hover:bg-surface-2')}
                  >
                    <span className="min-w-0 flex-1 truncate">{r.name}</span>
                    <span className="shrink-0 text-xs text-muted tabular-nums">{formatBytes(r.size)}</span>
                    <CloudUpload className="size-4 shrink-0 text-muted" aria-hidden="true" />
                  </button>
                </li>
              )
            })}
          </ul>
        )}
      </Card>
      <aside aria-label={tr('connectors.connectorsPage.savedFiles')}>
        <Card>
          <h2 className="text-sm font-semibold tracking-tight">{tr('connectors.connectorsPage.savedThisSession')}</h2>
          {saved.length === 0 ? (
            <p className="mt-1 text-xs text-muted">{tr('connectors.connectorsPage.filesYouSaveAppearHere')}</p>
          ) : (
            <ul className="mt-2 space-y-2">
              {saved.map((s, i) => (
                <li key={i} className="flex items-center gap-2 text-sm">
                  <Check className="size-4 shrink-0 text-emerald-600" aria-hidden="true" />
                  <span className="min-w-0 flex-1 truncate" title={s.name}>
                    {s.name} <span className="text-xs text-muted">· {s.provider}</span>
                  </span>
                  {s.url && (
                    <a href={s.url} target="_blank" rel="noreferrer noopener" className="text-muted hover:text-fg" aria-label={tr('connectors.connectorsPage.openNameInProvider', { name: s.name, provider: s.provider })}>
                      <ExternalLink className="size-4" />
                    </a>
                  )}
                </li>
              ))}
            </ul>
          )}
        </Card>
      </aside>
      <CloudPicker
        mode="save"
        open={pickerOpen && !!file}
        onClose={() => setPickerOpen(false)}
        fileId={file?.file_id}
        defaultName={file?.name}
        onSaved={(res) => setSaved((cur) => [{ name: res.item.name, url: res.item.web_url, provider: res.provider }, ...cur])}
      />
    </div>
  )
}
