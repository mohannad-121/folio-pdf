/**
 * Viewer preferences > Trust Manager: web sites links may open, desktop folders whose documents
 * skip Protected View, attachment types, document JavaScript and form autocomplete.
 *
 * Also hosts the "Open this link?" question for openExternal() (ExternalLinkPromptHost), so it is
 * mounted once by the viewer page.
 */
import clsx from 'clsx'
import { AlertTriangle, ExternalLink, FolderLock, Globe, Paperclip, Plus, ShieldCheck, Trash2 } from 'lucide-react'
import { useEffect, useId, useMemo, useState, type ReactNode } from 'react'
import { isDesktop } from '../desktop'
import { registerPromptHost, useLinkPrompt, type LinkPrompt } from '../openExternal'
import { DEFAULT_SECURITY_PREFS, extensionOf, type AttachmentTrust, type DocumentJavaScript, type HostTrust } from '../prefs'
import { useShell } from '../shell'
import { btnCls, btnPrimaryCls, Dialog, inputCls, Toggle } from './ui'
import { iconBtn } from './panelStyles'
import { useT } from '../../lib/i18n'

type Tab = 'sites' | 'folders' | 'attachments' | 'javascript'

const selectCls = 'h-7 rounded-md border border-neutral-300 bg-white px-1.5 text-xs dark:border-neutral-600 dark:bg-neutral-800'

function normaliseHost(raw: string): string | null {
  const v = raw.trim().toLowerCase()
  if (!v) return null
  if (v === 'mailto:' || v === 'tel:') return v
  try {
    const u = new URL(/^[a-z][a-z0-9+.-]*:\/\//.test(v) ? v : `https://${v}`)
    return u.hostname.replace(/\.$/, '') || null
  } catch {
    return null
  }
}

export default function TrustManagerDialog({ onClose }: { onClose: () => void }) {
  const tr = useT()
  const security = useShell((s) => s.security)
  const setSecurity = useShell((s) => s.setSecurity)
  const [tab, setTab] = useState<Tab>('sites')
  const tabs: { id: Tab; label: string; icon: ReactNode }[] = [
    { id: 'sites', label: tr('viewer.trustManagerDialog.webSites'), icon: <Globe size={14} /> },
    { id: 'folders', label: tr('viewer.trustManagerDialog.trustedFolders'), icon: <FolderLock size={14} /> },
    { id: 'attachments', label: tr('common.attachments'), icon: <Paperclip size={14} /> },
    { id: 'javascript', label: tr('viewer.trustManagerDialog.javascriptForms'), icon: <ShieldCheck size={14} /> },
  ]
  return (
    <Dialog
      title={tr('viewer.trustManagerDialog.trustManager')}
      onClose={onClose}
      width="max-w-2xl"
      footer={
        <button type="button" className={btnPrimaryCls} onClick={onClose}>
          {tr('common.done')}
        </button>
      }
    >
      <div role="tablist" aria-label={tr('viewer.trustManagerDialog.trustSettings')} className="mb-4 flex flex-wrap gap-1 border-b border-neutral-200 pb-2 dark:border-neutral-700">
        {tabs.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            aria-selected={tab === t.id}
            onClick={() => setTab(t.id)}
            className={clsx('inline-flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium', tab === t.id ? 'bg-brand-50 text-brand-800 dark:bg-brand-900/40 dark:text-brand-200' : 'text-neutral-600 hover:bg-neutral-100 dark:text-neutral-300 dark:hover:bg-neutral-800')}
          >
            {t.icon} {t.label}
          </button>
        ))}
      </div>
      <div role="tabpanel">
        {tab === 'sites' && <SitesTab hosts={security.trustedHosts} onChange={(trustedHosts) => setSecurity({ trustedHosts })} />}
        {tab === 'folders' && <FoldersTab folders={security.trustedFolders} onChange={(trustedFolders) => setSecurity({ trustedFolders })} />}
        {tab === 'attachments' && <AttachmentsTab rules={security.attachmentTrust} onChange={(attachmentTrust) => setSecurity({ attachmentTrust })} />}
        {tab === 'javascript' && (
          <JavaScriptTab
            js={security.documentJavaScript}
            autocomplete={security.formAutocomplete}
            trustedDocs={security.trustedDocs.length}
            onJs={(documentJavaScript) => setSecurity({ documentJavaScript })}
            onAutocomplete={(formAutocomplete) => setSecurity({ formAutocomplete })}
            onForgetDocs={() => setSecurity({ trustedDocs: [] })}
          />
        )}
      </div>
    </Dialog>
  )
}

function SitesTab({ hosts, onChange }: { hosts: Record<string, HostTrust>; onChange: (h: Record<string, HostTrust>) => void }) {
  const tr = useT()
  const [draft, setDraft] = useState('')
  const [decision, setDecision] = useState<HostTrust>('allow')
  const [error, setError] = useState<string | null>(null)
  const inputId = useId()
  const rows = useMemo(() => Object.entries(hosts).sort(([a], [b]) => a.localeCompare(b)), [hosts])
  const add = () => {
    const h = normaliseHost(draft)
    if (!h) {
      setError(tr('viewer.trustManagerDialog.enterASiteSuchAs'))
      return
    }
    setError(null)
    onChange({ ...hosts, [h]: decision })
    setDraft('')
  }
  return (
    <div className="flex flex-col gap-3 text-sm">
      <p className="text-xs text-neutral-500">{tr('viewer.trustManagerDialog.linksToASiteThat')}</p>
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(e) => {
          e.preventDefault()
          add()
        }}
      >
        <label htmlFor={inputId} className="flex min-w-48 flex-1 flex-col gap-1 text-xs font-medium">
          {tr('viewer.trustManagerDialog.site')}
          <input id={inputId} className={inputCls} value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="example.com" autoComplete="off" />
        </label>
        <select aria-label={tr('viewer.trustManagerDialog.decision')} className={clsx(selectCls, 'h-9')} value={decision} onChange={(e) => setDecision(e.target.value as HostTrust)}>
          <option value="allow">{tr('viewer.trustManagerDialog.alwaysAllow')}</option>
          <option value="block">{tr('viewer.trustManagerDialog.alwaysBlock')}</option>
        </select>
        <button type="submit" className={btnCls}>
          <Plus size={14} /> {tr('common.add2')}
        </button>
      </form>
      {error && <p className="text-xs text-red-600">{error}</p>}
      {!rows.length ? (
        <p className="rounded-lg border border-dashed border-neutral-300 p-4 text-center text-xs text-neutral-500 dark:border-neutral-700">{tr('viewer.trustManagerDialog.noSitesYetChooseRemember')}</p>
      ) : (
        <ul className="divide-y divide-neutral-100 rounded-lg border border-neutral-200 dark:divide-neutral-800 dark:border-neutral-700">
          {rows.map(([host, v]) => (
            <li key={host} className="flex items-center gap-2 px-3 py-1.5">
              <Globe size={14} className="shrink-0 text-neutral-400" />
              <span className="min-w-0 flex-1 truncate font-mono text-xs">{host}</span>
              <select aria-label={tr('viewer.trustManagerDialog.decisionForHost', { host })} className={selectCls} value={v} onChange={(e) => onChange({ ...hosts, [host]: e.target.value as HostTrust })}>
                <option value="allow">{tr('viewer.trustManagerDialog.allow')}</option>
                <option value="block">{tr('viewer.trustManagerDialog.block')}</option>
              </select>
              <button
                type="button"
                className={clsx(iconBtn, 'hover:text-red-600')}
                aria-label={tr('viewer.trustManagerDialog.removeHost', { host })}
                title={tr('common.remove')}
                onClick={() => {
                  const next = { ...hosts }
                  delete next[host]
                  onChange(next)
                }}
              >
                <Trash2 size={14} />
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

function FoldersTab({ folders, onChange }: { folders: string[]; onChange: (f: string[]) => void }) {
  const tr = useT()
  const [draft, setDraft] = useState('')
  const [editing, setEditing] = useState<number | null>(null)
  const [editValue, setEditValue] = useState('')
  const inputId = useId()
  const clean = (v: string) => v.trim().replace(/[\\/]+$/, '')
  return (
    <div className="flex flex-col gap-3 text-sm">
      <p className="text-xs text-neutral-500">
        {tr('viewer.trustManagerDialog.documentsTheDesktopAppOpens')}
        {!isDesktop() && tr('viewer.trustManagerDialog.theseFoldersOnlyApplyIn')}
      </p>
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(e) => {
          e.preventDefault()
          const v = clean(draft)
          if (v && !folders.includes(v)) onChange([...folders, v])
          setDraft('')
        }}
      >
        <label htmlFor={inputId} className="flex min-w-48 flex-1 flex-col gap-1 text-xs font-medium">
          {tr('common.folderPath')}
          <input id={inputId} className={inputCls} value={draft} onChange={(e) => setDraft(e.target.value)} placeholder={navigator.platform?.startsWith('Win') ? 'C:\\Users\\me\\Documents\\Contracts' : '/home/me/Documents/Contracts'} autoComplete="off" />
        </label>
        <button type="submit" className={btnCls} disabled={!clean(draft)}>
          <Plus size={14} /> {tr('common.add2')}
        </button>
      </form>
      {!folders.length ? (
        <p className="rounded-lg border border-dashed border-neutral-300 p-4 text-center text-xs text-neutral-500 dark:border-neutral-700">{tr('viewer.trustManagerDialog.noTrustedFolders')}</p>
      ) : (
        <ul className="divide-y divide-neutral-100 rounded-lg border border-neutral-200 dark:divide-neutral-800 dark:border-neutral-700">
          {folders.map((f, i) => (
            <li key={f} className="flex items-center gap-2 px-3 py-1.5">
              <FolderLock size={14} className="shrink-0 text-neutral-400" />
              {editing === i ? (
                <form
                  className="flex min-w-0 flex-1 gap-1"
                  onSubmit={(e) => {
                    e.preventDefault()
                    const v = clean(editValue)
                    if (v) onChange(folders.map((x, j) => (j === i ? v : x)).filter((x, j, a) => a.indexOf(x) === j))
                    setEditing(null)
                  }}
                >
                  <input autoFocus aria-label={tr('common.folderPath')} className={clsx(inputCls, 'h-7 py-0 text-xs')} value={editValue} onChange={(e) => setEditValue(e.target.value)} onKeyDown={(e) => e.key === 'Escape' && (e.preventDefault(), setEditing(null))} />
                  <button type="submit" className={clsx(btnCls, 'h-7 px-2 py-0 text-xs')}>
                    {tr('common.save')}
                  </button>
                </form>
              ) : (
                <button type="button" className="min-w-0 flex-1 truncate text-start font-mono text-xs hover:underline" title={tr('common.edit')} onClick={() => (setEditing(i), setEditValue(f))}>
                  {f}
                </button>
              )}
              <button type="button" className={clsx(iconBtn, 'hover:text-red-600')} aria-label={tr('viewer.trustManagerDialog.removeF', { f })} title={tr('common.remove')} onClick={() => onChange(folders.filter((x) => x !== f))}>
                <Trash2 size={14} />
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

function AttachmentsTab({ rules, onChange }: { rules: Record<string, AttachmentTrust>; onChange: (r: Record<string, AttachmentTrust>) => void }) {
  const tr = useT()
  const [draft, setDraft] = useState('')
  const rows = useMemo(() => Object.entries(rules).sort(([a], [b]) => a.localeCompare(b)), [rules])
  return (
    <div className="flex flex-col gap-3 text-sm">
      <p className="text-xs text-neutral-500">{tr('viewer.trustManagerDialog.attachmentsThatCanRunCode')}</p>
      <form
        className="flex flex-wrap items-center gap-2"
        onSubmit={(e) => {
          e.preventDefault()
          const ext = extensionOf(draft.startsWith('.') ? `x${draft}` : `x.${draft}`)
          if (ext) onChange({ ...rules, [ext]: 'ask' })
          setDraft('')
        }}
      >
        <input aria-label={tr('viewer.trustManagerDialog.fileExtension')} className={clsx(inputCls, 'max-w-40')} value={draft} onChange={(e) => setDraft(e.target.value)} placeholder=".docm" autoComplete="off" />
        <button type="submit" className={btnCls} disabled={!draft.trim()}>
          <Plus size={14} /> {tr('viewer.trustManagerDialog.addType')}
        </button>
        <button type="button" className={clsx(btnCls, 'ms-auto')} onClick={() => onChange({ ...DEFAULT_SECURITY_PREFS.attachmentTrust })}>
          {tr('viewer.trustManagerDialog.restoreDefaults')}
        </button>
      </form>
      <ul className="grid gap-1 sm:grid-cols-2">
        {rows.map(([ext, v]) => (
          <li key={ext} className="flex items-center gap-2 rounded-md border border-neutral-200 px-2 py-1 dark:border-neutral-700">
            <span className="min-w-0 flex-1 truncate font-mono text-xs">{ext}</span>
            <select aria-label={tr('viewer.trustManagerDialog.ruleForExt', { ext })} className={selectCls} value={v} onChange={(e) => onChange({ ...rules, [ext]: e.target.value as AttachmentTrust })}>
              <option value="allow">{tr('viewer.trustManagerDialog.allow')}</option>
              <option value="ask">{tr('common.ask')}</option>
              <option value="never">{tr('common.never')}</option>
            </select>
            <button
              type="button"
              className={clsx(iconBtn, 'size-6 hover:text-red-600')}
              aria-label={tr('viewer.trustManagerDialog.removeExt', { ext })}
              onClick={() => {
                const next = { ...rules }
                delete next[ext]
                onChange(next)
              }}
            >
              <Trash2 size={12} />
            </button>
          </li>
        ))}
      </ul>
    </div>
  )
}

function JavaScriptTab(props: { js: DocumentJavaScript; autocomplete: boolean; trustedDocs: number; onJs: (v: DocumentJavaScript) => void; onAutocomplete: (b: boolean) => void; onForgetDocs: () => void }) {
  const tr = useT()
  const opts: { v: DocumentJavaScript; label: string; hint: string }[] = [
    { v: 'off', label: tr('common.off'), hint: tr('viewer.trustManagerDialog.neverRunJavascriptInDocuments') },
    { v: 'trusted', label: tr('viewer.trustManagerDialog.trustedDocumentsOnly'), hint: tr('viewer.trustManagerDialog.runScriptsOnlyInDocuments') },
    { v: 'on', label: tr('common.on'), hint: tr('viewer.trustManagerDialog.runScriptsInEveryDocument') },
  ]
  return (
    <div className="flex flex-col gap-4 text-sm">
      <fieldset className="flex flex-col gap-2">
        <legend className="mb-1 text-xs font-semibold">{tr('viewer.trustManagerDialog.documentJavascript')}</legend>
        {opts.map((o) => (
          <label key={o.v} className={clsx('flex cursor-pointer items-start gap-2 rounded-lg border p-2.5', props.js === o.v ? 'border-brand-500 bg-brand-50/50 dark:bg-brand-950/30' : 'border-neutral-200 dark:border-neutral-700')}>
            <input type="radio" name="doc-js" className="mt-0.5" checked={props.js === o.v} onChange={() => props.onJs(o.v)} />
            <span>
              <span className="block text-xs font-medium">{o.label}</span>
              <span className="block text-[11px] text-neutral-500">{o.hint}</span>
            </span>
          </label>
        ))}
      </fieldset>
      <Toggle checked={props.autocomplete} onChange={props.onAutocomplete} label={tr('viewer.trustManagerDialog.suggestEarlierAnswersWhenFilling')} />
      <div className="flex items-center justify-between gap-2 rounded-lg border border-neutral-200 p-2.5 text-xs dark:border-neutral-700">
        <span>
          {tr('viewer.trustManagerDialog.trusteddocsTrustedDocumentValue', { trustedDocs: props.trustedDocs, value: props.trustedDocs === 1 ? '' : 's' })}
        </span>
        <button type="button" className={btnCls} disabled={!props.trustedDocs} onClick={props.onForgetDocs}>
          {tr('viewer.trustManagerDialog.forgetAll')}
        </button>
      </div>
    </div>
  )
}

/** The "Open this link?" question for openExternal(). Mount once. */
export function ExternalLinkPromptHost() {
  const prompt = useLinkPrompt((s) => s.prompt)
  useEffect(() => registerPromptHost(), [])
  if (!prompt) return null
  return <LinkPromptDialog key={prompt.url + prompt.key} prompt={prompt} />
}

function LinkPromptDialog({ prompt }: { prompt: LinkPrompt }) {
  const tr = useT()
  const [rememberSite, setRememberSite] = useState(false)
  const u = (() => {
    try {
      return new URL(prompt.url)
    } catch {
      return null
    }
  })()
  const isMail = prompt.key === 'mailto:' || prompt.key === 'tel:'
  const cancel = () => prompt.resolve({ open: false, remember: false })
  return (
    <Dialog
      title={isMail ? tr('viewer.trustManagerDialog.openThisAddress') : tr('viewer.trustManagerDialog.openThisWebPage')}
      onClose={cancel}
      width="max-w-md"
      footer={
        <>
          {!isMail && (
            <button type="button" className={clsx(btnCls, 'me-auto text-red-700 dark:text-red-300')} onClick={() => prompt.resolve({ open: false, remember: false, block: true })}>
              {tr('viewer.trustManagerDialog.blockSite')}
            </button>
          )}
          <button type="button" className={btnCls} onClick={cancel}>
            {tr('common.cancel')}
          </button>
          <button type="button" autoFocus className={btnPrimaryCls} onClick={() => prompt.resolve({ open: true, remember: rememberSite })}>
            <ExternalLink size={14} /> {tr('common.open')}
          </button>
        </>
      }
    >
      <div className="flex flex-col gap-3 text-sm">
        <p className="text-neutral-700 dark:text-neutral-300">{tr('viewer.trustManagerDialog.thisDocumentIsTryingTo')}</p>
        <p className="break-all rounded-md border border-neutral-200 bg-neutral-50 p-2 font-mono text-xs dark:border-neutral-700 dark:bg-neutral-800" dir="ltr">
          {u && !isMail ? (
            <>
              <span className="text-neutral-500">{u.protocol}//</span>
              <strong className="text-neutral-900 dark:text-white">{u.host}</strong>
              <span className="text-neutral-500">{u.pathname + u.search + u.hash}</span>
            </>
          ) : (
            prompt.url
          )}
        </p>
        {prompt.warnings.map((w) => (
          <p key={w} className="flex items-start gap-1.5 text-xs text-amber-700 dark:text-amber-300">
            <AlertTriangle size={13} className="mt-0.5 shrink-0" /> {w}
          </p>
        ))}
        {!isMail && <Toggle checked={rememberSite} onChange={setRememberSite} label={tr('viewer.trustManagerDialog.rememberForThisSiteKey', { key: prompt.key })} />}
      </div>
    </Dialog>
  )
}
