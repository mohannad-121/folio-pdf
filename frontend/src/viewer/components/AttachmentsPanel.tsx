/**
 * Attachments panel backed by /api/attachments: files embedded in the document and file
 * attachment comments on pages. Open / download (extract-one), add by dropping or choosing files,
 * edit descriptions, remove, and jump to an attachment comment.
 */
import clsx from 'clsx'
import { Download, Ellipsis, ExternalLink, FileUp, MapPin, Paperclip, Pencil, ShieldAlert, Trash2 } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { useDropzone } from 'react-dropzone'
import { useNavigate } from 'react-router-dom'
import { downloadUrl, formatBytes, getJson, runTool, uploadFiles } from '../../lib/api'
import { useT } from '../../lib/i18n'
import { blockedByPendingEdits, errorText, openOutput, runServerChange } from '../docSwap'
import { attachmentTrustFor, extensionOf } from '../prefs'
import { useShell } from '../shell'
import { useViewer } from '../store'
import type { RectT } from '../types'
import { PopoverButton } from './Popover'
import { BusyBar, DirtyNotice, InlineEdit, PanelEmpty, PanelError, PanelLoading, PanelTitle, Section, useConfirm } from './panelUi'
import { iconBtn, menuRow } from './panelStyles'

interface Embedded {
  name: string
  filename: string
  description: string
  size: number | null
  mime: string
  modified: string | null
  /** The server thinks opening it could run code (executables, scripts, HTML, SVG...). */
  risky?: boolean
}
interface AnnotAttachment {
  xref: number
  page: number
  rect: RectT
  name: string
  description: string
  size: number | null
  author: string
  contents: string
  risky?: boolean
}
interface Listing {
  embedded: Embedded[]
  annotations: AnnotAttachment[]
}

const post = (path: string, body: Record<string, unknown>) => (fileId: string, password: string | undefined) => runTool(`/api/attachments/${path}`, { file_id: fileId, password, ...body })

export default function AttachmentsPanel() {
  const t = useT()
  const fileId = useViewer((s) => s.fileId)
  const password = useViewer((s) => s.password)
  const [data, setData] = useState<Listing | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [editing, setEditing] = useState<string | null>(null)
  const [confirmNode, ask] = useConfirm()
  const inputRef = useRef<HTMLInputElement>(null)

  const load = useCallback(() => {
    if (!fileId) return
    const q = password ? `?password=${encodeURIComponent(password)}` : ''
    getJson<Listing>(`/api/attachments/${fileId}${q}`)
      .then((r) => {
        if (useViewer.getState().fileId !== fileId) return
        setError(null)
        setData(r)
      })
      .catch((e) => setError(errorText(e)))
  }, [fileId, password])
  useEffect(() => load(), [load])

  const addFiles = useCallback(async (files: File[]) => {
    if (!files.length || blockedByPendingEdits()) return
    const s = useViewer.getState()
    try {
      s.setServerBusy(t('at.busy.upload'))
      const ups = await uploadFiles(files)
      s.setServerBusy(null)
      await runServerChange(post('add', { attachment_file_ids: ups.map((u) => u.file_id), overwrite: true }), { label: 'at.busy.add', success: t('at.added', { count: ups.length }) })
    } catch (e) {
      s.setServerBusy(null)
      s.notify('error', errorText(e))
    }
  }, [t])
  const { getRootProps, isDragActive } = useDropzone({ onDrop: (f) => void addFiles(f), noClick: true, noKeyboard: true, multiple: true })

  const navigate = useNavigate()
  /**
   * Trust check before an attachment leaves the document: "never" refuses, "ask" confirms (with
   * "Remember my choice for .ext files"), "allow" goes ahead.
   */
  const trusted = async (name: string, risky: boolean | undefined, download: boolean): Promise<boolean> => {
    const shell = useShell.getState()
    const ext = extensionOf(name)
    const rule = attachmentTrustFor(shell.security, name, !!risky)
    if (rule === 'allow') return true
    if (rule === 'never') {
      useViewer.getState().notify('warning', `${name} was blocked: ${ext || 'these'} attachments are set to "Never" in Trust Manager.`)
      return false
    }
    let remember = false
    const ok = await ask({
      title: download ? t('viewer.attachmentsPanel.saveThisAttachment') : t('viewer.attachmentsPanel.openThisAttachment'),
      body: (
        <div className="flex flex-col gap-3">
          <p className="flex items-start gap-2">
            <ShieldAlert size={16} className="mt-0.5 shrink-0 text-amber-500" />
            <span>
              <strong className="break-all">{name}</strong> {t('viewer.attachmentsPanel.canContainProgramsOrScripts')}
            </span>
          </p>
          {ext && (
            <label className="flex items-center gap-2 text-xs">
              <input type="checkbox" onChange={(e) => (remember = e.target.checked)} />
              {t('viewer.attachmentsPanel.rememberMyChoiceForExt', { ext })}
            </label>
          )}
        </div>
      ),
      confirm: download ? t('at.download') : t('at.open'),
      danger: true,
    })
    if (remember && ext) shell.setSecurity({ attachmentTrust: { ...shell.security.attachmentTrust, [ext]: ok ? 'allow' : 'never' } })
    return ok
  }

  const extract = async (body: Record<string, unknown>, download: boolean, meta: { name: string; risky?: boolean }) => {
    const s = useViewer.getState()
    if (!s.fileId) return
    if (!(await trusted(meta.name, meta.risky, download))) return
    s.setServerBusy(t('at.busy.extract'))
    try {
      const r = await runTool('/api/attachments/extract-one', { file_id: s.fileId, password: s.password, ...body })
      const out = r.outputs[0]
      if (!out) return
      if (!download && out.content_type === 'application/pdf') {
        // A PDF attachment opens in its own viewer tab, under Protected View.
        const shell = useShell.getState()
        shell.setProvenance(out.file_id, { source: 'attachment' })
        shell.openTab(out.file_id, { title: out.name.replace(/\.pdf$/i, '') })
        navigate(`/view/${out.file_id}`)
        return
      }
      openOutput(downloadUrl(out, !download), download, out.name)
    } catch (e) {
      s.notify('error', errorText(e))
    } finally {
      s.setServerBusy(null)
    }
  }
  const describe = (a: Embedded, description: string) => {
    setEditing(null)
    if (description === a.description) return
    setData((d) => d && { ...d, embedded: d.embedded.map((x) => (x.name === a.name ? { ...x, description } : x)) })
    void runServerChange(post('update', { name: a.name, description }), { label: 'at.busy.update', rollback: load })
  }
  const removeEmbedded = async (a: Embedded) => {
    if (blockedByPendingEdits()) return
    if (await ask({ title: t('at.removeTitle'), body: t('at.removeBody', { name: a.name }), confirm: t('at.remove'), danger: true })) {
      void runServerChange(post('remove', { names: [a.name] }), { label: 'at.busy.remove', optimistic: () => setData((d) => d && { ...d, embedded: d.embedded.filter((x) => x.name !== a.name) }), rollback: load })
    }
  }
  const removeAnnot = async (a: AnnotAttachment) => {
    if (blockedByPendingEdits()) return
    if (await ask({ title: t('at.removeTitle'), body: t('at.removeBody', { name: a.name || t('at.untitled') }), confirm: t('at.remove'), danger: true })) {
      void runServerChange(post('annotations/remove', { xrefs: [a.xref] }), { label: 'at.busy.remove', optimistic: () => setData((d) => d && { ...d, annotations: d.annotations.filter((x) => x.xref !== a.xref) }), rollback: load })
    }
  }

  const count = (data?.embedded.length ?? 0) + (data?.annotations.length ?? 0)
  return (
    <div {...getRootProps({ onDragOver: (e) => e.stopPropagation() })} data-own-drop className={clsx('relative flex min-h-full flex-col text-sm', isDragActive && 'bg-brand-50/60 dark:bg-brand-950/30')}>
      <PanelTitle title={t('at.title')} count={count}>
        <button type="button" className={iconBtn} aria-label={t('at.add')} title={t('at.add')} onClick={() => inputRef.current?.click()}>
          <FileUp size={15} />
        </button>
      </PanelTitle>
      <input ref={inputRef} type="file" multiple className="hidden" onChange={(e) => void addFiles(Array.from(e.target.files ?? [])).then(() => (e.target.value = ''))} />
      <BusyBar />
      <DirtyNotice />
      {error ? (
        <PanelError text={t('at.loadFailed', { error })} onRetry={load} />
      ) : !data ? (
        <PanelLoading />
      ) : !count ? (
        <PanelEmpty icon={<Paperclip size={18} />} text={t('at.empty')}>
          <button type="button" className="text-xs font-medium text-brand-700 hover:underline dark:text-brand-300" onClick={() => inputRef.current?.click()}>
            {t('at.choose')}
          </button>
        </PanelEmpty>
      ) : (
        <>
          {data.embedded.length > 0 && (
            <Section title={t('at.embedded')} count={data.embedded.length}>
              <ul>
                {data.embedded.map((a) => (
                  <li key={a.name} className="group flex items-start gap-2 px-3 py-1.5 hover:bg-neutral-50 dark:hover:bg-neutral-900">
                    {a.risky ? <ShieldAlert size={14} className="mt-0.5 shrink-0 text-amber-500" aria-label={t('viewer.attachmentsPanel.canRunCode')} /> : <Paperclip size={14} className="mt-0.5 shrink-0 text-neutral-400" />}
                    <div className="min-w-0 flex-1">
                      <button type="button" className="block w-full truncate text-start text-xs font-medium hover:underline" onClick={() => void extract({ name: a.name }, false, { name: a.filename || a.name, risky: a.risky })} title={t('at.open')}>
                        {a.filename || a.name}
                      </button>
                      {editing === a.name ? (
                        <InlineEdit value={a.description} label={t('at.description')} onSave={(v) => describe(a, v)} onCancel={() => setEditing(null)} />
                      ) : (
                        <p className="truncate text-[11px] text-neutral-500">
                          {[a.size != null ? formatBytes(a.size) : null, a.description || null].filter(Boolean).join(' · ') || ' '}
                        </p>
                      )}
                    </div>
                    <PopoverButton label={t('at.options')} icon={<Ellipsis size={14} />} align="right" panelClassName="w-48 p-1.5">
                      {(close) => (
                        <div role="menu" className="flex flex-col">
                          <button type="button" role="menuitem" className={menuRow} onClick={() => (close(), void extract({ name: a.name }, false, { name: a.filename || a.name, risky: a.risky }))}>
                            <ExternalLink size={14} /> {t('at.open')}
                          </button>
                          <button type="button" role="menuitem" className={menuRow} onClick={() => (close(), void extract({ name: a.name }, true, { name: a.filename || a.name, risky: a.risky }))}>
                            <Download size={14} /> {t('at.download')}
                          </button>
                          <button type="button" role="menuitem" className={menuRow} onClick={() => (close(), setEditing(a.name))}>
                            <Pencil size={14} /> {t('at.editDescription')}
                          </button>
                          <div className="my-1 h-px bg-neutral-100 dark:bg-neutral-800" />
                          <button type="button" role="menuitem" className={clsx(menuRow, 'text-red-600 dark:text-red-400')} onClick={() => (close(), void removeEmbedded(a))}>
                            <Trash2 size={14} /> {t('at.remove')}
                          </button>
                        </div>
                      )}
                    </PopoverButton>
                  </li>
                ))}
              </ul>
            </Section>
          )}
          {data.annotations.length > 0 && (
            <Section title={t('at.onPages')} count={data.annotations.length}>
              <ul>
                {data.annotations.map((a) => (
                  <li key={a.xref} className="group flex items-start gap-2 px-3 py-1.5 hover:bg-neutral-50 dark:hover:bg-neutral-900">
                    <MapPin size={14} className="mt-0.5 shrink-0 text-neutral-400" />
                    <div className="min-w-0 flex-1">
                      <button type="button" className="block w-full truncate text-start text-xs font-medium hover:underline" onClick={() => useViewer.getState().focusRect(a.page, a.rect)}>
                        {a.name || t('at.untitled')}
                      </button>
                      <p className="truncate text-[11px] text-neutral-500">{[t('at.pageN', { page: a.page }), a.size != null ? formatBytes(a.size) : null, a.description || a.contents || null].filter(Boolean).join(' · ')}</p>
                    </div>
                    <PopoverButton label={t('at.options')} icon={<Ellipsis size={14} />} align="right" panelClassName="w-48 p-1.5">
                      {(close) => (
                        <div role="menu" className="flex flex-col">
                          <button type="button" role="menuitem" className={menuRow} onClick={() => (close(), useViewer.getState().focusRect(a.page, a.rect))}>
                            <MapPin size={14} /> {t('at.goTo')}
                          </button>
                          <button type="button" role="menuitem" className={menuRow} onClick={() => (close(), void extract({ xref: a.xref }, false, { name: a.name, risky: a.risky }))}>
                            <ExternalLink size={14} /> {t('at.open')}
                          </button>
                          <button type="button" role="menuitem" className={menuRow} onClick={() => (close(), void extract({ xref: a.xref }, true, { name: a.name, risky: a.risky }))}>
                            <Download size={14} /> {t('at.download')}
                          </button>
                          <div className="my-1 h-px bg-neutral-100 dark:bg-neutral-800" />
                          <button type="button" role="menuitem" className={clsx(menuRow, 'text-red-600 dark:text-red-400')} onClick={() => (close(), void removeAnnot(a))}>
                            <Trash2 size={14} /> {t('at.remove')}
                          </button>
                        </div>
                      )}
                    </PopoverButton>
                  </li>
                ))}
              </ul>
            </Section>
          )}
        </>
      )}
      <p className="mt-auto px-3 py-2 text-center text-[11px] text-neutral-400">{t('at.dropHint')}</p>
      {isDragActive && (
        <div className="pointer-events-none absolute inset-2 grid place-items-center rounded-xl border-2 border-dashed border-brand-500 bg-white/70 text-xs font-medium text-brand-800 dark:bg-neutral-950/70 dark:text-brand-200">
          <span className="flex items-center gap-1.5">
            <FileUp size={15} /> {t('at.dropToAttach')}
          </span>
        </div>
      )}
      {confirmNode}
    </div>
  )
}
