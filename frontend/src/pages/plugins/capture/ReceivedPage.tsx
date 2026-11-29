/**
 * Landing page for files shared into the installed app (Web Share Target, handled by public/sw.js)
 * and PDFs opened with it (File Handling API, handled in ./pwa.ts). Both stash the files in the
 * IndexedDB inbox; this page uploads them and opens the viewer. Shared photos go to the scanner.
 */
import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { Camera, CircleExclamationPoint, ExternalLink, FileText, LoaderCircle } from 'lucide-react'
import { postJson, uploadFiles, type FileOut } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { Button } from '../../../components/ui'
import { readInbox, removeFromInbox, setHandoff, type InboxItem } from './pwa'

type State =
  | { kind: 'loading'; message: string; frac?: number }
  | { kind: 'error'; message: string }
  | { kind: 'empty' }
  | { kind: 'many'; files: FileOut[]; photos: File[] }

const isPdf = (it: InboxItem) => it.type === 'application/pdf' || /\.pdf$/i.test(it.name)
const isImage = (it: InboxItem) => (it.type ?? '').startsWith('image/') || /\.(jpe?g|png|webp|heic|heif|gif|bmp|tiff?)$/i.test(it.name)

export default function ReceivedPage() {
  const [params] = useSearchParams()
  const navigate = useNavigate()
  const [state, setState] = useState<State>({ kind: 'loading', message: 'Opening shared files' })
  const started = useRef(false)

  useEffect(() => {
    if (started.current) return
    started.current = true
    const batch = params.get('batch')
    if (params.get('error')) {
      setState({ kind: 'error', message: 'The shared item could not be received. Try sharing it again.' })
      return
    }
    const run = async () => {
      let items: InboxItem[]
      try {
        items = batch ? await readInbox(batch) : []
      } catch {
        setState({ kind: 'error', message: 'This browser blocked access to the shared files (private browsing?).' })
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
          const outs = await uploadFiles(files, (frac) => setState({ kind: 'loading', message: 'Uploading', frac }))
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
          setState({ kind: 'loading', message: 'Downloading the shared link' })
          const out = await postJson<FileOut>('/api/files/from-url', { url: link.url })
          await removeFromInbox(ids)
          navigate(`/view/${out.file_id}`, { replace: true })
          return
        }
        await removeFromInbox(ids)
        setState({ kind: 'empty' })
      } catch (e) {
        if (handleGatingError(e)) {
          setState({ kind: 'error', message: 'Your plan does not allow this upload.' })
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
            Go to Folio
          </Link>
        </div>
      )}
      {state.kind === 'empty' && (
        <div className="space-y-4">
          <FileText className="mx-auto size-10 text-muted" aria-hidden="true" />
          <p className="font-medium">Nothing to open</p>
          <p className="text-sm text-muted">The shared item has already been opened or it was not a file Folio can read.</p>
          <div className="flex justify-center gap-3">
            <Button onClick={() => navigate('/')}>All tools</Button>
            <Button variant="secondary" onClick={() => navigate('/capture')}>
              Scan
            </Button>
          </div>
        </div>
      )}
      {state.kind === 'many' && (
        <div className="space-y-4 text-left">
          <h1 className="text-center text-xl font-semibold">{state.files.length} files received</h1>
          <ul className="divide-y divide-border rounded-xl border border-border bg-surface">
            {state.files.map((f) => (
              <li key={f.file_id} className="flex items-center justify-between gap-3 p-3">
                <span className="min-w-0 truncate text-sm font-medium">{f.name}</span>
                {f.content_type === 'application/pdf' || /\.pdf$/i.test(f.name) ? (
                  <Button size="sm" leftIcon={<ExternalLink aria-hidden="true" />} onClick={() => navigate(`/view/${f.file_id}`)}>
                    Open
                  </Button>
                ) : (
                  <Button size="sm" variant="secondary" onClick={() => navigate(`/tools/merge?file=${f.file_id}`)}>
                    Convert
                  </Button>
                )}
              </li>
            ))}
          </ul>
          {state.photos.length > 0 && (
            <div className="flex flex-col items-center gap-3 rounded-xl border border-border bg-surface p-4 text-center sm:flex-row sm:justify-between sm:text-left">
              <p className="text-sm">
                {state.photos.length === 1 ? '1 photo was shared too.' : `${state.photos.length} photos were shared too.`}{' '}
                <span className="text-muted">Turn them into a PDF with the scanner.</span>
              </p>
              <Button
                size="sm"
                leftIcon={<Camera aria-hidden="true" />}
                onClick={() => {
                  setHandoff(state.photos)
                  navigate('/capture?source=share')
                }}
              >
                Scan photos
              </Button>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
