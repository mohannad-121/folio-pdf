import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { FileText, X } from 'lucide-react'
import { formatBytes, getFile, uploadFiles, type FileOut } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import UploadDropzone from '../../../components/UploadDropzone'
import { ProgressBar, toast } from '../../../components/ui'
import { translate, useT } from '../../../lib/i18n'

const PDF_ACCEPT = { 'application/pdf': ['.pdf'] }

/** One PDF input: dropzone, upload progress, the chosen file, and ?file=<id> hand-over from other tools. */
export function usePdfInput() {
  const t = useT()
  const [file, setFile] = useState<FileOut | null>(null)
  const [uploading, setUploading] = useState<number | null>(null)
  const [params, setParams] = useSearchParams()

  useEffect(() => {
    const id = params.get('file')
    if (!id) return
    getFile(id)
      .then(setFile)
      .catch(() => toast.error(translate('production.usePdfInput.couldNotOpenTheHanded')))
    params.delete('file')
    setParams(params, { replace: true })
  }, [params, setParams])

  const onFiles = async (picked: File[]) => {
    setUploading(0)
    try {
      const [out] = await uploadFiles(picked.slice(0, 1), (frac) => setUploading(frac))
      setFile(out ?? null)
    } catch (e) {
      if (!handleGatingError(e)) toast.error(t('common.uploadFailed'), e instanceof Error ? e.message : String(e))
    } finally {
      setUploading(null)
    }
  }

  const view = (
    <div>
      {file ? (
        <div className="flex items-center gap-3 rounded-xl border border-border px-3 py-2 text-sm">
          <FileText size={16} className="shrink-0 text-muted" />
          <span className="min-w-0 flex-1 truncate font-medium">{file.name}</span>
          <span className="shrink-0 text-xs text-muted">
            {file.page_count ? `${file.page_count} p · ` : ''}
            {formatBytes(file.size)}
          </span>
          <button type="button" onClick={() => setFile(null)} className="rounded p-1 text-muted hover:bg-surface-2 hover:text-fg" aria-label={t('production.usePdfInput.removeName', { name: file.name })}>
            <X size={14} />
          </button>
        </div>
      ) : (
        <UploadDropzone onFiles={(f) => void onFiles(f)} accept={PDF_ACCEPT} multiple={false} size="sm" title={t('production.usePdfInput.dropAPdf')} hint={t('production.usePdfInput.printReadyPdfPdfX')} label={t('common.chooseAPdf')} />
      )}
      {uploading !== null && <ProgressBar value={uploading} size="sm" className="mt-3" />}
    </div>
  )

  return { file, uploading: uploading !== null, view }
}
