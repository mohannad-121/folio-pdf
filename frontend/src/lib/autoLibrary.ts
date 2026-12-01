/**
 * Everything a signed-in user uploads, saves in the editor or makes with a tool goes into their
 * Library automatically, with a short pop-up ("Saved to your Library") and an entry in the
 * notification bell (the server writes it: backend/app/tools/library.py `_tell`).
 *
 * Signed out there is no Library: nothing happens. Identical bytes are not stored twice (dedupe).
 * Failures never block the action that triggered them; a full Library says so once per session.
 */
import { toast } from '../components/ui'
import { ApiError, type FileOut } from './api'
import { useAuth } from './auth'
import { translate } from './i18n'
import { saveToLibrary, saveVersion, type LibraryDoc } from './libraryClient'

export type AutoSource = 'upload' | 'save' | `tool:${string}`

/** Signed in (or a server without accounts, where everyone owns the one local library). */
export function autoLibraryOn(): boolean {
  const s = useAuth.getState()
  if (s.me?.user) return true
  const accounts = s.accountsEnabled ?? s.me?.accounts_enabled ?? null
  return accounts === false
}

let warnedFull = false

function bell() {
  window.dispatchEvent(new Event('folio:notifications-changed'))
}

function failed(e: unknown) {
  if (e instanceof ApiError && (e.code === 'quota_exceeded' || e.status === 413 || /quota|storage|full/i.test(e.message))) {
    if (warnedFull) return
    warnedFull = true
    toast.info(translate('autolib.full'), translate('autolib.fullDesc'))
    return
  }
  // Anything else stays quiet: the user's own action (open, save, run) already succeeded.
  console.warn('Auto-save to Library failed', e)
}

/** Copy store files into the Library. Returns the documents (null where saving failed). */
export async function autoSaveFiles(files: Pick<FileOut, 'file_id' | 'name'>[], source: AutoSource, opts: { quiet?: boolean } = {}): Promise<(LibraryDoc | null)[]> {
  if (!autoLibraryOn() || !files.length) return files.map(() => null)
  const docs = await Promise.all(
    files.map((f) =>
      saveToLibrary(f.file_id, { name: f.name, source, dedupe: true }).catch((e: unknown) => {
        failed(e)
        return null
      }),
    ),
  )
  const added = docs.filter((d): d is LibraryDoc => !!d && !d.deduplicated)
  if (added.length && !opts.quiet) {
    toast.success(
      added.length === 1 ? translate('autolib.savedOne', { name: added[0].name }) : translate('autolib.savedMany', { count: added.length }),
      translate(source === 'upload' ? 'autolib.fromUpload' : source === 'save' ? 'autolib.fromSave' : 'autolib.fromTool'),
    )
  }
  if (added.length) bell()
  return docs
}

/** One file; see autoSaveFiles. */
export async function autoSaveFile(file: Pick<FileOut, 'file_id' | 'name'>, source: AutoSource, opts: { quiet?: boolean } = {}): Promise<LibraryDoc | null> {
  return (await autoSaveFiles([file], source, opts))[0]
}

/** A saved edit of a Library document: a new version, with the pop-up. */
export async function autoSaveVersion(docId: string, fileId: string, name: string): Promise<number | null> {
  try {
    const r = await saveVersion(docId, fileId, '', 'save')
    toast.success(translate('autolib.versionSaved', { name, version: r.version.version }), translate('autolib.fromSave'))
    bell()
    return r.version.version
  } catch (e) {
    failed(e)
    return null
  }
}
