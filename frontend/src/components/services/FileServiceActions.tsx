/**
 * "Save to library", "Save to cloud" and "Share" for a stored file (a tool's output, an upload).
 * The cloud picker and the share dialog come from their plugins and load on first use.
 */
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { CloudUpload, Library, Share2 } from 'lucide-react'
import type { FileOut } from '../../lib/api'
import { useT } from '../../lib/i18n'
import { handleGatingError } from '../../lib/upgrade'
import { useCheckout } from '../../lib/paddle'
import { errorMessage, saveToLibrary, type LibraryDoc } from '../../lib/libraryClient'
import { ApiError } from '../../lib/api'
import { useLibraryAccess } from './access'
import { Button, toast } from '../ui'
import ServiceBoundary from './ServiceBoundary'
import { LazyCloudPicker, LazyShareDialog } from './lazy'

export interface FileServiceActionsProps {
  file: FileOut
  /** Library version source, e.g. 'tool:compress'. */
  source?: string
  size?: 'xs' | 'sm'
}

export default function FileServiceActions({ file, source = 'upload', size = 'sm' }: FileServiceActionsProps) {
  const t = useT()
  const access = useLibraryAccess()
  const openAuth = useCheckout((s) => s.openAuth)
  const [saved, setSaved] = useState<LibraryDoc | null>(null)
  const [busy, setBusy] = useState(false)
  const [dialog, setDialog] = useState<'cloud' | 'share' | null>(null)

  // A chunk that failed to load closes its dialog, so the next click tries again.
  const unavailable = () => {
    setDialog(null)
    toast.error(t('svc.unavailable'))
  }

  const save = async () => {
    if (access === 'signin') {
      openAuth('signin')
      return
    }
    setBusy(true)
    try {
      const doc = await saveToLibrary(file.file_id, { name: file.name, source, dedupe: true })
      setSaved(doc)
      toast.success(doc.deduplicated ? t('svc.libAlready') : t('svc.libSaved', { version: doc.current_version }), doc.name)
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) openAuth('signin')
      else if (!handleGatingError(e)) toast.error(t('svc.libSaveFailed'), errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      {saved ? (
        <Link to="/library" className="inline-flex h-8 items-center gap-1.5 rounded-lg px-2.5 text-xs font-medium text-emerald-700 hover:bg-emerald-50 dark:text-emerald-300 dark:hover:bg-emerald-500/10">
          <Library size={14} aria-hidden="true" /> {t('svc.inLibrary', { version: saved.current_version })}
        </Link>
      ) : (
        <Button variant="ghost" size={size} leftIcon={<Library />} onClick={() => void save()} loading={busy}>
          {t('svc.saveToLibrary')}
        </Button>
      )}
      <Button variant="ghost" size={size} leftIcon={<CloudUpload />} onClick={() => setDialog('cloud')}>
        {t('svc.saveToCloud')}
      </Button>
      <Button variant="ghost" size={size} leftIcon={<Share2 />} onClick={() => (access === 'signin' ? openAuth('signin') : setDialog('share'))}>
        {t('svc.share')}
      </Button>
      {dialog === 'cloud' && (
        <ServiceBoundary failed={null} onError={unavailable}>
          <LazyCloudPicker open mode="save" fileId={file.file_id} defaultName={file.name} onClose={() => setDialog(null)} onSaved={() => setDialog(null)} />
        </ServiceBoundary>
      )}
      {dialog === 'share' && (
        <ServiceBoundary failed={null} onError={unavailable}>
          <LazyShareDialog open fileId={saved ? undefined : file.file_id} docId={saved?.id} name={file.name} onClose={() => setDialog(null)} />
        </ServiceBoundary>
      )}
    </>
  )
}
