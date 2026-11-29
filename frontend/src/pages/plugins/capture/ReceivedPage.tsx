/**
 * Landing page for files shared into the installed app (Web Share Target, handled by public/sw.js)
 * and PDFs opened with it (File Handling API, handled in ./pwa.ts). Both stash the files in the
 * IndexedDB inbox; this page uploads them and opens the viewer. Shared photos go to the scanner.
 *
 * Without a service worker the share POST reaches the server (POST /share-target in app/main.py),
 * which stores the files itself and redirects here with ?ids=a,b (or ?error=empty|too_large|...).
 */
import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { Camera, CircleExclamationPoint, ExternalLink, FileText, LoaderCircle } from 'lucide-react'
import { downloadUrl, getFile, postJson, uploadFiles, type FileOut } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { Button } from '../../../components/ui'
import { readInbox, removeFromInbox, setHandoff, type InboxItem } from './pwa'
import { translate, useT } from '../../../lib/i18n'

type State =
  | { kind: 'loading'; message: string; frac?: number }
  | { kind: 'error'; message: string }
  | { kind: 'empty' }
  | { kind: 'many'; files: FileOut[]; photos: File[] }

const isPdf = (it: InboxItem) => it.type === 'application/pdf' || /\.pdf$/i.test(it.name)
const ERRORS: Record<string, string> = {
  empty: 'Nothing was shared. Share a PDF or a photo with AM PDF Editor and try again.',
  too_large: 'The shared file is larger than this server allows.',
  too_many: 'Too many files were shared at once. Share up to 20 at a time.',
  unsupported: 'AM PDF Editor can open shared PDFs and photos. That file type is not supported.',
}
const FILE_ID = /^[0-9a-f]{32}$/
const fileIsPdf = (f: FileOut) => f.content_type === 'application/pdf' || /\.pdf$/i.test(f.name)

const isImage = (it: InboxItem) => (it.type ?? '').startsWith('image/') || /\.(jpe?g|png|webp|heic|heif|gif|bmp|tiff?)$/i.test(it.name)

export default function ReceivedPage() {
  const t = useT()
  const [params] = useSearchParams()
  const navigate = useNavigate()
  const [state, setState] = useState<State>({ kind: 'loading', message: t('capture.receivedPage.openingSharedFiles') })
  const started = useRef(false)

  useEffect(() => {
    if (started.current) return
    started.current = true
    const batch = params.get('batch')
    const error = params.get('error')
    if (error) {
      setState({ kind: 'error', message: ERRORS[error] ?? translate('capture.receivedPage.theSharedItemCouldNot') })
      return
    }
    const ids = (params.get('ids') ?? '')
      .split(',')
      .map((x) => x.trim())
      .filter((x) => FILE_ID.test(x))
      .slice(0, 20)
    // Files the server already stored (share target without a service worker).
    const fromServer = async () => {
      try {
        const outs = await Promise.all(ids.map((id) => getFile(id)))
        const pdfs = outs.filter(fileIsPdf)
        const photos = outs.filter((o) => !fileIsPdf(o) && (o.content_type ?? '').startsWith('image/'))
        if (outs.length === 1 && pdfs.length === 1) {
          navigate(`/view/${outs[0].file_id}`, { replace: true })
          return
        }
        setState({ kind: 'loading', message: translate('capture.receivedPage.openingSharedFiles') })
        const photoFiles = await Promise.all(
          photos.map(async (o) => {
            const res = await fetch(downloadUrl(o), { credentials: 'include' })
            if (!res.ok) throw new Error(translate('capture.receivedPage.couldNotReadName', { name: o.name }))
            return new File([await res.blob()], o.name, { type: o.content_type || 'image/jpeg' })
          }),
        )
        if (!pdfs.length && photoFiles.length) {
          setHandoff(photoFiles)
          navigate('/capture?source=share', { replace: true })
          return
        }
        const docs = outs.filter((o) => !photos.includes(o))
        if (!docs.length && !photoFiles.length) {
          setState({ kind: 'empty' })
          return
        }
        setState({ kind: 'many', files: docs, photos: photoFiles })
      } catch (e) {
        setState({ kind: 'error', message: e instanceof Error && /not found|404/i.test(e.message) ? translate('capture.receivedPage.theSharedFilesHaveExpired') : e instanceof Error ? e.message : String(e) })
      }
    }
    if (ids.length) {
      void fromServer()
      return
    }
    const run = async () => {
      let items: InboxItem[]
      try {
        items = batch ? await readInbox(batch) : []
      } catch {
        setState({ kind: 'error', message: translate('capture.receivedPage.thisBrowserBlockedAccessTo') })
        return
      }
      if (!items.length) {
        setState({ kind: 'empty' })
        return
      }
      const ids = items.map((i) => i.id)
      try {
        const images = items.filter((i) => i.kind === 'file' && i.blob && isImage(i) && !isPdf(i))
        const docs = items.filter((i) => i.kind === 'file' && i.blob && !images.includes(i))
        const link = items.find((i) => i.kind === 'link' && i.url)

        if (images.length && !docs.length) {
          setHandoff(images.map((i) => new File([i.blob!], i.name, { type: i.type || 'image/jpeg' })))
          await removeFromInbox(ids)
          navigate('/capture?source=share', { replace: true })
          return
        }
        if (docs.length) {
          // Mixed shares: documents are uploaded now; photos are kept in memory and offered to the scanner.
          const photos = images.map((i) => new File([i.blob!], i.name, { type: i.type || 'image/jpeg' }))
          const files = docs.map((i) => new File([i.blob!], i.name, { type: i.type || 'application/octet-stream' }))
          const outs = await uploadFiles(files, (frac) => setState({ kind: 'loading', message: translate('common.uploading2'), frac }))
          await removeFromInbox(ids)
          const pdfs = outs.filter((o) => o.content_type === 'application/pdf' || /\.pdf$/i.test(o.name))
          if (outs.length === 1 && pdfs.length === 1 && !photos.length) {
            navigate(`/view/${outs[0].file_id}`, { replace: true })
            return
          }
          setState({ kind: 'many', files: outs, photos })
          return
        }
        if (link?.url) {
          setState({ kind: 'loading', message: translate('capture.receivedPage.downloadingTheSharedLink') })
          const out = await postJson<FileOut>('/api/files/from-url', { url: link.url })
          await removeFromInbox(ids)
          navigate(`/view/${out.file_id}`, { replace: true })
          return
        }
        await removeFromInbox(ids)
        setState({ kind: 'empty' })
      } catch (e) {
        if (handleGatingError(e)) {
          setState({ kind: 'error', message: translate('capture.receivedPage.yourPlanDoesNotAllow') })
          return
        }
        setState({ kind: 'error', message: e instanceof Error ? e.message : String(e) })
      }
    }
    void run()
  }, [params, navigate])

  return (
    <div className="mx-auto max-w-lg px-4 py-16 text-center">
      {state.kind === 'loading' && (
        <div role="status" className="space-y-4">
          <LoaderCircle className="mx-auto size-10 animate-spin text-brand-600 dark:text-brand-300" aria-hidden="true" />
          <p className="font-medium">{state.message}…</p>
          {state.frac !== undefined && (
            <div className="mx-auto h-2 max-w-xs overflow-hidden rounded-full bg-surface-3">
              <div className="h-full rounded-full bg-brand-600 transition-[width]" style={{ width: `${Math.round(state.frac * 100)}%` }} />
            </div>
          )}
        </div>
      )}
      {state.kind === 'error' && (
        <div role="alert" className="space-y-4">
          <CircleExclamationPoint className="mx-auto size-10 text-red-600 dark:text-red-400" aria-hidden="true" />
          <p className="font-medium">{state.message}</p>
          <Link to="/" className="font-medium text-brand-600 hover:underline dark:text-brand-300">
            {t('capture.receivedPage.goToFolio')}
          </Link>
        </div>
      )}
      {state.kind === 'empty' && (
        <div className="space-y-4">
          <FileText className="mx-auto size-10 text-muted" aria-hidden="true" />
          <p className="font-medium">{t('capture.receivedPage.nothingToOpen')}</p>
          <p className="text-sm text-muted">{t('capture.receivedPage.theSharedItemHasAlready')}</p>
          <div className="flex justify-center gap-3">
            <Button onClick={() => navigate('/')}>{t('common.allTools')}</Button>
            <Button variant="secondary" onClick={() => navigate('/capture')}>
              {t('capture.receivedPage.scan')}
            </Button>
          </div>
        </div>
      )}
      {state.kind === 'many' && (
        <div className="space-y-4 text-left">
          <h1 className="text-center text-xl font-semibold">{t('capture.receivedPage.lengthFilesReceived', { length: state.files.length })}</h1>
          <ul className="divide-y divide-border rounded-xl border border-border bg-surface">
            {state.files.map((f) => (
              <li key={f.file_id} className="flex items-center justify-between gap-3 p-3">
                <span className="min-w-0 truncate text-sm font-medium">{f.name}</span>
                {f.content_type === 'application/pdf' || /\.pdf$/i.test(f.name) ? (
                  <Button size="sm" leftIcon={<ExternalLink aria-hidden="true" />} onClick={() => navigate(`/view/${f.file_id}`)}>
                    {t('common.open')}
                  </Button>
                ) : (
                  <Button size="sm" variant="secondary" onClick={() => navigate(`/tools/merge?file=${f.file_id}`)}>
                    {t('capture.receivedPage.convert')}
                  </Button>
                )}
              </li>
            ))}
          </ul>
          {state.photos.length > 0 && (
            <div className="flex flex-col items-center gap-3 rounded-xl border border-border bg-surface p-4 text-center sm:flex-row sm:justify-between sm:text-left">
              <p className="text-sm">
                {state.photos.length === 1 ? t('capture.receivedPage.n1PhotoWasSharedToo') : t('capture.receivedPage.lengthPhotosWereSharedToo', { length: state.photos.length })}{' '}
                <span className="text-muted">{t('capture.receivedPage.turnThemIntoAPdf')}</span>
              </p>
              <Button
                size="sm"
                leftIcon={<Camera aria-hidden="true" />}
                onClick={() => {
                  setHandoff(state.photos)
                  navigate('/capture?source=share')
                }}
              >
                {t('capture.receivedPage.scanPhotos')}
              </Button>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
