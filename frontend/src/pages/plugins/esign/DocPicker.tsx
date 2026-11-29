/** Pick the PDF to send: upload one, or choose a document from the library. */
import { useEffect, useRef, useState } from 'react'
import { FileText, Library, Upload } from 'lucide-react'
import { Button, Segmented, Skeleton } from '../../../components/ui'
import { uploadFiles } from '../../../lib/api'
import { listDocuments, type LibraryDoc } from '../../../lib/libraryClient'
import { errorMessage, fmtDate } from './esignApi'
import { ErrorNote, inputCls } from './ui'
import { useT } from '../../../lib/i18n'

export interface PickedDoc {
  file_id?: string
  doc_id?: string
  name: string
}

export default function DocPicker({ onPick, busy }: { onPick: (d: PickedDoc) => void; busy?: boolean }) {
  const tr = useT()
  const [mode, setMode] = useState<'upload' | 'library'>('upload')
  const [progress, setProgress] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [drag, setDrag] = useState(false)
  const input = useRef<HTMLInputElement>(null)

  const upload = async (file: File | undefined) => {
    if (!file) return
    if (!/\.pdf$/i.test(file.name) && file.type !== 'application/pdf') {
      setError(tr('esign.docPicker.chooseAPdfFile'))
      return
    }
    setError(null)
    setProgress(0)
    try {
      const [out] = await uploadFiles([file], setProgress)
      onPick({ file_id: out.file_id, name: file.name })
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setProgress(null)
    }
  }

  return (
    <div className="space-y-4">
      <Segmented
        aria-label={tr('esign.docPicker.documentSource')}
        value={mode}
        onChange={setMode}
        options={[
          { value: 'upload', label: tr('esign.docPicker.uploadAPdf'), icon: <Upload size={14} /> },
          { value: 'library', label: tr('esign.docPicker.fromMyLibrary'), icon: <Library size={14} /> },
        ]}
      />
      {error && <ErrorNote>{error}</ErrorNote>}
      {mode === 'upload' ? (
        <div
          onDragOver={(e) => {
            e.preventDefault()
            setDrag(true)
          }}
          onDragLeave={() => setDrag(false)}
          onDrop={(e) => {
            e.preventDefault()
            setDrag(false)
            void upload(e.dataTransfer.files[0])
          }}
          className={`flex flex-col items-center gap-3 rounded-2xl border-2 border-dashed px-6 py-12 text-center transition ${drag ? 'border-brand-500 bg-brand-50/40 dark:bg-brand-500/10' : 'border-border'}`}
        >
          <Upload className="text-muted" aria-hidden="true" />
          <p className="text-sm text-muted">{tr('esign.docPicker.dropAPdfHereOr')}</p>
          <Button loading={progress !== null || busy} loadingLabel={progress !== null ? `${Math.round(progress * 100)}%` : undefined} onClick={() => input.current?.click()}>
            {tr('esign.docPicker.chooseAFile')}
          </Button>
          <input ref={input} type="file" accept="application/pdf,.pdf" className="sr-only" tabIndex={-1} aria-hidden="true" onChange={(e) => void upload(e.target.files?.[0])} />
        </div>
      ) : (
        <LibraryList onPick={onPick} busy={busy} />
      )}
    </div>
  )
}

function LibraryList({ onPick, busy }: { onPick: (d: PickedDoc) => void; busy?: boolean }) {
  const tr = useT()
  const [q, setQ] = useState('')
  const [docs, setDocs] = useState<LibraryDoc[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let alive = true
    const t = window.setTimeout(() => {
      listDocuments({ q: q.trim() || undefined, sort: 'updated', order: 'desc', pageSize: 40 }).then(
        (r) => alive && setDocs(r.items.filter((d) => d.is_pdf)),
        (e: unknown) => alive && setError(errorMessage(e)),
      )
    }, 200)
    return () => {
      alive = false
      window.clearTimeout(t)
    }
  }, [q])
  return (
    <div className="space-y-3">
      <input className={inputCls} placeholder={tr('esign.docPicker.searchYourLibrary')} value={q} onChange={(e) => setQ(e.target.value)} aria-label={tr('esign.docPicker.searchYourLibrary')} />
      {error && <ErrorNote>{error}</ErrorNote>}
      {!docs ? (
        <div className="space-y-2">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-12 w-full rounded-lg" />
          ))}
        </div>
      ) : docs.length === 0 ? (
        <p className="py-6 text-center text-sm text-muted">{tr('esign.docPicker.noPdfsFoundInYour')}</p>
      ) : (
        <ul className="max-h-80 divide-y divide-border overflow-auto rounded-xl border border-border">
          {docs.map((d) => (
            <li key={d.id}>
              <button
                type="button"
                disabled={busy}
                onClick={() => onPick({ doc_id: d.id, name: d.name })}
                className="flex w-full items-center gap-3 px-3 py-2.5 text-left hover:bg-surface-2 focus-visible:outline-2 focus-visible:outline-brand-500 disabled:opacity-60"
              >
                <FileText size={16} className="text-muted" aria-hidden="true" />
                <span className="min-w-0 flex-1 truncate text-sm font-medium">{d.name}</span>
                <span className="text-xs text-muted">
                  {tr('esign.docPicker.pageCountPagesDate', { page_count: d.page_count ?? '?', date: fmtDate(d.updated, false) })}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
