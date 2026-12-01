/**
 * Viewer actions for the workspace services (library, e-sign, cloud, AI citations). The dialogs
 * and the AI dock that use them live in services.tsx.
 *
 *   saveDocumentToLibrary(save)  save pending edits, then add the file to the library (or a new
 *                                version of the library document the tab belongs to)
 *   saveLibraryVersion(fileId)   after a Save: new version for a tab tied to the library
 *   requestSignatures(navigate)  create an e-sign draft with the current file, open the composer
 *   openStoredInTabs(files)      open picked FileOut records (library / cloud) in viewer tabs
 *   gotoCitation(...)            jump to a cited page and highlight the quote
 */
import type { NavigateFunction } from 'react-router-dom'
import { ApiError, type FileOut } from '../lib/api'
import { translate } from '../lib/i18n'
import { handleGatingError } from '../lib/upgrade'
import { errorMessage, saveToLibrary, saveVersion, type LibraryDoc } from '../lib/libraryClient'
import { useCheckout } from '../lib/paddle'
import { hasOptional, loadOptional, ServiceMissingError } from '../components/services/optional'
import { queueDeepLink } from './deepLink'
import { useShell } from './shell'
import { docStore, useViewer } from './store'

const tabOf = (fileId: string | null) => (fileId ? useShell.getState().tabs.find((t) => t.fileId === fileId) : undefined)
const notifyIn = (fileId: string, kind: 'info' | 'success' | 'warning' | 'error', text: string, action?: { label: string; onClick: () => void }) =>
  (docStore(fileId) ?? useViewer).getState().notify(kind, text, action)

function libraryFailed(fileId: string, e: unknown) {
  if (e instanceof ApiError && e.status === 401) {
    notifyIn(fileId, 'info', translate('svc.libSignInDesc'), { label: translate('layout.signIn'), onClick: () => useCheckout.getState().openAuth('signin') })
    return
  }
  if (handleGatingError(e)) return
  notifyIn(fileId, 'error', `${translate('svc.libSaveFailed')}: ${errorMessage(e)}`)
}

/**
 * After a successful Save: a tab that belongs to a library document gets a new version.
 * Returns the document, or null when the tab is not in the library (or saving failed).
 */
export async function saveLibraryVersion(fileId: string): Promise<LibraryDoc | null> {
  const tab = tabOf(fileId)
  if (!tab?.library || tab.librarySynced === fileId) return null
  try {
    const r = await saveVersion(tab.library, fileId, '', 'save')
    useShell.getState().setTabLibrary(fileId, tab.library, true)
    notifyIn(fileId, 'success', translate('svc.savedVersion', { version: r.version.version }))
    // The server added a "New version saved" entry to the notification bell.
    window.dispatchEvent(new Event('folio:notifications-changed'))
    return r.document
  } catch (e) {
    libraryFailed(fileId, e)
    return null
  }
}

/** "Save to library": save pending edits first, then import (or add a version). */
export async function saveDocumentToLibrary(save: () => Promise<string | null>): Promise<void> {
  const s = useViewer.getState()
  let fid = s.fileId
  if (!fid) return
  if (hasUnsavedEdits(s)) {
    const saved = await save()
    if (!saved) return
    fid = saved
    // A library tab got its new version inside save().
    if (tabOf(fid)?.library) return
  }
  const tab = tabOf(fid)
  if (tab?.library) {
    if (tab.librarySynced === fid) {
      notifyIn(fid, 'info', translate('svc.libUpToDate'))
      return
    }
    await saveLibraryVersion(fid)
    return
  }
  try {
    const title = tab?.title && tab.title !== 'Loading…' ? tab.title : undefined
    const name = title ? (/\.pdf$/i.test(title) ? title : `${title}.pdf`) : undefined
    const doc = await saveToLibrary(fid, { name, source: 'save', dedupe: true })
    useShell.getState().setTabLibrary(fid, doc.id, true)
    notifyIn(fid, 'success', doc.deduplicated ? translate('svc.libAlready') : translate('svc.libSaved', { version: doc.current_version }))
  } catch (e) {
    libraryFailed(fid, e)
  }
}

/** Unsaved edits on the open document (pending ops or new form fields)? */
export function hasUnsavedEdits(s: { ops: readonly unknown[]; newFields: readonly unknown[] }): boolean {
  return s.ops.length > 0 || s.newFields.length > 0
}

/**
 * What an e-sign draft should reference for a tab: the library document when the tab belongs to
 * one and its bytes are that document's current version, otherwise the stored file.
 */
export function agreementSource(fileId: string, tab?: { library?: string | null; librarySynced?: string | null }): { file_id: string | null; doc_id: string | null } {
  return tab?.library && tab.librarySynced === fileId ? { file_id: null, doc_id: tab.library } : { file_id: fileId, doc_id: null }
}

/** Create an e-sign draft from the open file and continue in the composer. */
export async function requestSignatures(navigate: NavigateFunction): Promise<void> {
  const s = useViewer.getState()
  const fid = s.fileId
  if (!fid) return
  // Unsaved edits are not part of the stored file the agreement uses.
  if (hasUnsavedEdits(s) && !window.confirm(translate('svc.esignDirty'))) return
  // A library tab whose saved changes are not a version yet gets one first, so the agreement
  // uses that document instead of importing the file as a second library document.
  if (tabOf(fid)?.library && tabOf(fid)?.librarySynced !== fid) {
    if (!(await saveLibraryVersion(fid))) return
  }
  const tab = tabOf(fid)
  const name = (tab?.title && tab.title !== 'Loading…' ? tab.title : s.info?.file.name.replace(/\.pdf$/i, '')) || 'Document'
  s.notify('info', translate('svc.esignPreparing'))
  try {
    const { createAgreement } = await loadOptional('esign')
    const a = await createAgreement({
      name,
      ...agreementSource(fid, tab),
      message: '',
      participants: [],
      fields: [],
      routing: 'sequential',
      expires_in_days: null,
      reminders: null,
      allow_delegation: true,
      allow_download: true,
    })
    navigate(`/esign/${a.id}/edit`)
  } catch (e) {
    if (e instanceof ServiceMissingError) {
      s.notify('error', translate('svc.unavailable'))
    } else if (e instanceof ApiError && e.status === 401) {
      s.notify('info', translate('svc.esignSignIn'), { label: translate('layout.signIn'), onClick: () => useCheckout.getState().openAuth('signin') })
    } else if (!handleGatingError(e)) {
      s.notify('error', `${translate('svc.esignFailed')}: ${errorMessage(e)}`, hasOptional('esign') ? { label: translate('svc.esignOpenComposer'), onClick: () => navigate('/esign') } : undefined)
    }
  }
}

/** Open stored files (picked from the library or a cloud drive) in tabs; the last becomes active. */
export function openStoredInTabs(navigate: NavigateFunction, files: FileOut[], docs?: LibraryDoc[]) {
  const pdfs = files.filter((f) => f.content_type === 'application/pdf' || /\.pdf$/i.test(f.name))
  if (pdfs.length < files.length) useViewer.getState().notify('warning', translate('svc.cloudSkipped', { count: files.length - pdfs.length }))
  if (!pdfs.length) return
  const shell = useShell.getState()
  pdfs.forEach((f, i) => {
    shell.openTab(f.file_id, { title: f.name.replace(/\.pdf$/i, ''), activate: i === pdfs.length - 1 })
    const doc = docs?.[files.indexOf(f)]
    if (doc) shell.setTabLibrary(f.file_id, doc.id, true)
  })
  const last = pdfs[pdfs.length - 1]
  const doc = docs?.[files.indexOf(last)]
  navigate(doc ? `/view/${last.file_id}?library=${encodeURIComponent(doc.id)}` : `/view/${last.file_id}`)
}

/** Jump to a cited page and highlight the quoted text (the deep-link machinery does both). */
export function gotoCitation(fileId: string, page: number, text?: string) {
  const quote = text?.replace(/\s+/g, ' ').trim().slice(0, 200)
  queueDeepLink(fileId, { page, highlight: quote || undefined })
}
