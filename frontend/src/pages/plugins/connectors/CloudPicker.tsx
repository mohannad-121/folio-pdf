/**
 * Reusable cloud file dialog.
 *
 *   <CloudPicker mode="open" open={o} onClose={…} onPicked={(files) => …} />            // import
 *   <CloudPicker mode="save" open={o} onClose={…} fileId={f.file_id} defaultName={f.name} onSaved={…} />
 *
 * "open" imports the chosen files into AM PDF Editor and hands back their FileOut records; "save" uploads
 * the AM PDF Editor file `fileId` into the chosen folder.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { CloudUpload, Plug, Settings2 } from 'lucide-react'
import clsx from 'clsx'
import { Button, Dialog, EmptyState, Skeleton, toast } from '../../../components/ui'
import type { FileOut } from '../../../lib/api'
import {
  errorMessage,
  exportFile,
  importItems,
  type CloudItem,
  type ConflictMode,
  type ExportResult,
  type ProviderId,
} from './connectorsClient'
import { FileBrowser, type Crumb } from './FileBrowser'
import { ProviderLogo } from './ProviderLogo'
import { isDesktop } from '../../../viewer/desktop'
import { rememberedProvider, rememberProvider, startConnect, useProviders } from './useProviders'
import { useT } from '../../../lib/i18n'

export interface CloudPickerProps {
  open: boolean
  onClose: () => void
  mode: 'open' | 'save'
  /** open mode: the imported files. */
  onPicked?: (files: FileOut[]) => void
  /** save mode: the uploaded provider item. */
  onSaved?: (result: ExportResult) => void
  /** save mode: the AM PDF Editor file to upload. */
  fileId?: string
  /** save mode: suggested file name. */
  defaultName?: string
  /** open mode: allow several files (default true). */
  multiple?: boolean
  /** open mode: also keep imported files in the document library. */
  saveToLibrary?: boolean
  title?: string
}

export default function CloudPicker(props: CloudPickerProps) {
  const t = useT()
  const { open, onClose, mode } = props
  return (
    <Dialog
      open={open}
      onClose={onClose}
      size="lg"
      title={props.title ?? (mode === 'open' ? t('connectors.cloudPicker.openFromCloudStorage') : t('connectors.cloudPicker.saveToCloudStorage'))}
      description={mode === 'open' ? t('connectors.cloudPicker.pickFilesFromAConnected') : t('connectors.cloudPicker.chooseAFolderToSave')}
    >
      {open && <PickerBody {...props} />}
    </Dialog>
  )
}

export { CloudPicker }

function PickerBody({ mode, onClose, onPicked, onSaved, fileId, defaultName, multiple = true, saveToLibrary = false }: CloudPickerProps) {
  const t = useT()
  const { providers, loginRequired, error, reload } = useProviders()
  const connected = useMemo(() => (providers ?? []).filter((p) => p.connected), [providers])
  const [active, setActive] = useState<ProviderId | null>(null)
  const [selected, setSelected] = useState<CloudItem[]>([])
  const [folder, setFolder] = useState<Crumb>({ id: '', name: '' })
  const [name, setName] = useState(defaultName ?? '')
  const [conflict, setConflict] = useState<ConflictMode>('rename')
  const [busy, setBusy] = useState(false)
  const [connecting, setConnecting] = useState<ProviderId | null>(null)

  const choose = (id: ProviderId) => {
    setActive(id)
    setSelected([])
    rememberProvider(id)
  }

  const pref = active ?? rememberedProvider()
  const activeProvider = connected.find((p) => p.id === pref) ?? connected[0] ?? null
  const onFolderChange = useCallback((c: Crumb) => setFolder(c), [])

  // In the desktop app the sign-in happens in the system browser; the dialog waits for it.
  const connectAbort = useRef<AbortController | null>(null)
  useEffect(() => () => connectAbort.current?.abort(), [])
  const connect = async (id: ProviderId) => {
    connectAbort.current?.abort()
    const ctrl = new AbortController()
    connectAbort.current = ctrl
    setConnecting(id)
    try {
      if ((await startConnect(id, window.location.pathname, ctrl.signal)) === 'connected') {
        await reload()
        choose(id)
        setConnecting(null)
      }
    } catch {
      if (connectAbort.current === ctrl) setConnecting(null)
    }
  }

  const doImport = async (items: CloudItem[]) => {
    if (!activeProvider || items.length === 0) return
    setBusy(true)
    try {
      const res = await importItems(activeProvider.id, items.map((i) => i.id), saveToLibrary)
      if (res.errors.length) toast.error(t('connectors.cloudPicker.lengthFileValueCouldNot', { length: res.errors.length, value: res.errors.length > 1 ? 's' : '' }), res.errors[0].message)
      if (res.files.length) {
        onPicked?.(res.files)
        onClose()
      }
    } catch (e) {
      toast.error(t('connectors.cloudPicker.importFailed'), errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  const doSave = async () => {
    if (!activeProvider || !fileId) return
    setBusy(true)
    try {
      const res = await exportFile(activeProvider.id, { file_id: fileId, folder_id: folder.id, name: name.trim() || undefined, conflict })
      toast.success(t('connectors.cloudPicker.savedToName', { name: activeProvider.name }), `${res.item.name}${folder.name ? t('connectors.cloudPicker.inName', { name: folder.name }) : ''}`)
      onSaved?.(res)
      onClose()
    } catch (e) {
      toast.error(t('connectors.cloudPicker.savingFailed'), errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  if (providers === null) {
    return (
      <div className="space-y-2 p-5">
        <Skeleton className="h-9 w-72 rounded-lg" />
        <Skeleton className="h-64 rounded-xl" />
      </div>
    )
  }

  if (loginRequired) {
    return (
      <EmptyState
        icon={<Plug />}
        title={t('connectors.cloudPicker.signInToUseCloud')}
        description={t('connectors.cloudPicker.cloudConnectionsBelongToYour')}
        action={
          <Link to={`/login?next=${encodeURIComponent(window.location.pathname)}`} className="text-sm font-medium text-brand-600 hover:underline dark:text-brand-300" onClick={onClose}>
            {t('common.signIn')}
          </Link>
        }
      />
    )
  }

  if (error) return <EmptyState icon={<Plug />} title={t('connectors.cloudPicker.cloudStorageIsUnavailable')} description={error} />

  if (connected.length === 0) {
    const configured = providers.filter((p) => p.configured)
    return (
      <div className="p-5">
        {configured.length === 0 ? (
          <EmptyState
            compact
            icon={<Settings2 />}
            title={t('connectors.cloudPicker.noCloudProvidersAreSet')}
            description={t('connectors.cloudPicker.anAdministratorNeedsToRegister')}
            action={
              <Link to="/connectors" onClick={onClose} className="text-sm font-medium text-brand-600 hover:underline dark:text-brand-300">
                {t('connectors.cloudPicker.seeSetupInstructions')}
              </Link>
            }
          />
        ) : (
          <>
            <p className="mb-3 text-sm text-muted">{t('connectors.cloudPicker.connectAnAccountToContinue')}</p>
            <div className="grid gap-2 sm:grid-cols-2">
              {configured.map((p) => (
                <button
                  key={p.id}
                  type="button"
                  onClick={() => void connect(p.id)}
                  disabled={connecting !== null && !isDesktop()}
                  className="flex items-center gap-3 rounded-xl border border-border bg-surface p-3 text-left transition hover:border-border-strong hover:bg-surface-2 focus-visible:outline-2 focus-visible:outline-brand-500 disabled:opacity-60"
                >
                  <ProviderLogo provider={p.id} />
                  <span className="min-w-0 flex-1">
                    <span className="block text-sm font-medium">{p.name}</span>
                    <span className="block text-xs text-muted">{connecting === p.id ? (isDesktop() ? t('connectors.cloudPicker.finishSigningInInYour') : t('connectors.cloudPicker.openingSignIn')) : t('connectors.cloudPicker.connect')}</span>
                  </span>
                </button>
              ))}
            </div>
          </>
        )}
      </div>
    )
  }

  return (
    <div className="flex flex-col">
      <div role="tablist" aria-label={t('connectors.cloudPicker.cloudAccounts')} className="flex gap-1 overflow-x-auto border-b border-border px-3 pt-2">
        {connected.map((p) => (
          <button
            key={p.id}
            type="button"
            role="tab"
            aria-selected={p.id === activeProvider?.id}
            onClick={() => choose(p.id)}
            onKeyDown={(e) => {
              if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return
              const i = connected.findIndex((x) => x.id === p.id)
              const next = connected[(i + (e.key === 'ArrowRight' ? 1 : connected.length - 1)) % connected.length]
              choose(next.id)
              ;(e.currentTarget.parentElement?.querySelector<HTMLElement>(`[data-provider="${next.id}"]`) ?? null)?.focus()
            }}
            data-provider={p.id}
            tabIndex={p.id === activeProvider?.id ? 0 : -1}
            className={clsx(
              '-mb-px flex shrink-0 items-center gap-2 border-b-2 px-3 py-2 text-sm font-medium transition-colors',
              p.id === activeProvider?.id ? 'border-brand-500 text-fg' : 'border-transparent text-muted hover:text-fg',
            )}
          >
            <ProviderLogo provider={p.id} size="sm" />
            {p.name}
          </button>
        ))}
        <Link to="/connectors" onClick={onClose} className="ml-auto shrink-0 self-center px-2 text-xs font-medium text-brand-600 hover:underline dark:text-brand-300">
          {t('connectors.cloudPicker.manage')}
        </Link>
      </div>

      {activeProvider && (
        <FileBrowser
          key={activeProvider.id}
          provider={activeProvider.id}
          providerName={activeProvider.name}
          mode={mode}
          multiple={multiple}
          selected={selected}
          onSelectionChange={setSelected}
          onActivateFile={mode === 'open' ? (item) => void doImport([item]) : undefined}
          onFolderChange={onFolderChange}
          onReconnect={() => void connect(activeProvider.id)}
          className="h-[min(26rem,55vh)]"
        />
      )}

      <div className="flex flex-col gap-3 border-t border-border bg-surface-2/50 px-5 py-3 sm:flex-row sm:items-center">
        {mode === 'save' ? (
          <>
            <label className="flex min-w-0 flex-1 items-center gap-2 text-sm">
              <span className="shrink-0 text-muted">{t('common.name')}</span>
              <input
                value={name}
                onChange={(e) => setName(e.target.value)}
                maxLength={200}
                className="h-9 min-w-0 flex-1 rounded-lg border border-border bg-surface px-2.5 text-sm outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-500/25"
              />
            </label>
            <label className="flex items-center gap-2 text-sm">
              <span className="text-muted">{t('connectors.cloudPicker.ifItExists')}</span>
              <select
                value={conflict}
                onChange={(e) => setConflict(e.target.value as ConflictMode)}
                className="h-9 rounded-lg border border-border bg-surface px-2 text-sm outline-none focus:border-brand-500"
              >
                <option value="rename">{t('connectors.cloudPicker.keepBoth')}</option>
                <option value="overwrite">{t('common.replace')}</option>
              </select>
            </label>
            <div className="flex justify-end gap-2">
              <Button variant="ghost" onClick={onClose}>
                {t('common.cancel')}
              </Button>
              <Button leftIcon={<CloudUpload />} loading={busy} disabled={!fileId || !activeProvider} onClick={() => void doSave()}>
                {t('common.save')}{folder.name ? t('connectors.cloudPicker.toValue', { value: folder.name.length > 18 ? `${folder.name.slice(0, 18)}…` : folder.name }) : ''}
              </Button>
            </div>
          </>
        ) : (
          <>
            <p className="min-w-0 flex-1 text-sm text-muted" aria-live="polite">
              {selected.length ? t('connectors.cloudPicker.lengthFileValueSelected', { length: selected.length, value: selected.length > 1 ? 's' : '' }) : t('connectors.cloudPicker.selectFilesOrDoubleClick')}
            </p>
            <div className="flex justify-end gap-2">
              <Button variant="ghost" onClick={onClose}>
                {t('common.cancel')}
              </Button>
              <Button loading={busy} disabled={selected.length === 0} onClick={() => void doImport(selected)}>
                {selected.length > 1 ? t('connectors.cloudPicker.importLengthFiles', { length: selected.length }) : t('common.import')}
              </Button>
            </div>
          </>
        )}
      </div>
    </div>
  )
}
