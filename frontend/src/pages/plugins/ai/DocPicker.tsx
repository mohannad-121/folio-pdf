/** Pick PDFs for the AI pages: upload (button or drop) or choose from the document library. */
import { useEffect, useRef, useState, type DragEvent } from 'react'
import { FileText, Library, Upload, X } from 'lucide-react'
import clsx from 'clsx'
import { Button, Dialog, Skeleton, toast } from '../../../components/ui'
import { uploadFiles, type FileOut } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { errorText, listLibrary, openLibraryDoc, type LibraryDoc } from './aiClient'
import { useT } from '../../../lib/i18n'

const ACCEPT_EXT = ['.pdf', '.vtt', '.srt', '.txt', '.md', '.docx']

export interface PickedDoc {
  file_id: string
  name: string
  page_count: number | null
}

export function toPicked(f: FileOut): PickedDoc {
  return { file_id: f.file_id, name: f.name, page_count: f.page_count ?? null }
}

export default function DocPicker({ docs, onChange, max = 20, label = 'Documents' }: { docs: PickedDoc[]; onChange: (d: PickedDoc[]) => void; max?: number; label?: string }) {
  const t = useT()
  const input = useRef<HTMLInputElement>(null)
  const [uploading, setUploading] = useState<number | null>(null)
  const [drag, setDrag] = useState(false)
  const [libOpen, setLibOpen] = useState(false)

  const add = (more: PickedDoc[]) => {
    const seen = new Set(docs.map((d) => d.file_id))
    const next = [...docs, ...more.filter((d) => !seen.has(d.file_id))].slice(-max)
    onChange(max === 1 ? next.slice(-1) : next)
  }

  const upload = async (files: File[]) => {
    // PDFs, plus transcripts and text documents the chat and summary endpoints read (load_file).
    const pdfs = files.filter((f) => f.type === 'application/pdf' || ACCEPT_EXT.some((x) => f.name.toLowerCase().endsWith(x)))
    if (!pdfs.length) {
      toast.error(t('ai.docPicker.choosePdfWordTextOr'))
      return
    }
    setUploading(0)
    try {
      const out = await uploadFiles(pdfs.slice(0, max), (f) => setUploading(f))
      add(out.map(toPicked))
    } catch (e) {
      if (!handleGatingError(e)) toast.error(t('common.uploadFailed'), errorText(e))
    } finally {
      setUploading(null)
    }
  }

  const onDrop = (e: DragEvent) => {
    e.preventDefault()
    setDrag(false)
    void upload(Array.from(e.dataTransfer.files))
  }

  return (
    <div>
      <p className="mb-2 text-xs font-medium text-muted">{label}</p>
      <div
        onDragOver={(e) => {
          e.preventDefault()
          setDrag(true)
        }}
        onDragLeave={() => setDrag(false)}
        onDrop={onDrop}
        className={clsx('rounded-xl border border-dashed p-3 transition-colors', drag ? 'border-brand-500 bg-brand-50/50 dark:bg-brand-500/10' : 'border-border-strong')}
      >
        {docs.length > 0 && (
          <ul className="mb-3 space-y-1.5">
            {docs.map((d) => (
              <li key={d.file_id} className="flex items-center gap-2 rounded-lg bg-surface-2 px-2 py-1.5 text-sm">
                <FileText size={15} className="shrink-0 text-muted" aria-hidden="true" />
                <span className="min-w-0 flex-1 truncate" title={d.name}>
                  {d.name}
                </span>
                {d.page_count != null && <span className="text-xs text-muted">{d.page_count} p.</span>}
                <button type="button" onClick={() => onChange(docs.filter((x) => x.file_id !== d.file_id))} aria-label={t('ai.docPicker.removeName', { name: d.name })} className="rounded p-0.5 text-muted hover:bg-surface-3 hover:text-fg">
                  <X size={14} />
                </button>
              </li>
            ))}
          </ul>
        )}
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant={docs.length ? 'secondary' : 'primary'} leftIcon={<Upload />} onClick={() => input.current?.click()} loading={uploading !== null} loadingLabel={uploading !== null ? `${Math.round(uploading * 100)}%` : undefined}>
            {docs.length ? t('ai.docPicker.addPdf') : t('ai.docPicker.uploadPdf')}
          </Button>
          <Button size="sm" variant="secondary" leftIcon={<Library />} onClick={() => setLibOpen(true)}>
            {t('ai.docPicker.fromLibrary')}
          </Button>
        </div>
        {!docs.length && <p className="mt-2 text-xs text-muted">{t('ai.docPicker.orDrop')} {max === 1 ? t('ai.docPicker.aPdf') : 'PDFs'} {t('ai.docPicker.here')}</p>}
        <input
          ref={input}
          type="file"
          accept={`application/pdf,${ACCEPT_EXT.join(',')}`}
          multiple={max > 1}
          className="sr-only"
          aria-label={t('ai.docPicker.choosePdfWordTextOr')}
          onChange={(e) => {
            const files = Array.from(e.target.files ?? [])
            e.target.value = ''
            void upload(files)
          }}
        />
      </div>
      <LibraryDialog open={libOpen} onClose={() => setLibOpen(false)} onPick={(d) => add([d])} />
    </div>
  )
}

export function LibraryDialog({ open, onClose, onPick, pickRaw }: { open: boolean; onClose: () => void; onPick?: (d: PickedDoc) => void; pickRaw?: (doc: LibraryDoc) => void }) {
  const t = useT()
  const [q, setQ] = useState('')
  const [items, setItems] = useState<LibraryDoc[] | null | undefined>(undefined)
  const [error, setError] = useState<string | null>(null)
  const [opening, setOpening] = useState<string | null>(null)

  useEffect(() => {
    if (!open) return
    let live = true
    const h = window.setTimeout(() => {
      listLibrary(q)
        .then((r) => live && (setItems(r), setError(null)))
        .catch((e: unknown) => live && setError(errorText(e)))
    }, 200)
    return () => {
      live = false
      window.clearTimeout(h)
    }
  }, [open, q])

  const choose = async (d: LibraryDoc) => {
    if (pickRaw) {
      pickRaw(d)
      onClose()
      return
    }
    setOpening(d.id)
    try {
      const f = await openLibraryDoc(d.id)
      onPick?.(toPicked(f))
      onClose()
    } catch (e) {
      toast.error(t('ai.docPicker.couldNotOpenTheDocument'), errorText(e))
    } finally {
      setOpening(null)
    }
  }

  return (
    <Dialog open={open} onClose={onClose} title={t('ai.docPicker.chooseFromYourLibrary')} size="md">
      <input value={q} onChange={(e) => setQ(e.target.value)} placeholder={t('ai.docPicker.searchByNameOrTag')} aria-label={t('ai.docPicker.searchTheLibrary')} className="mb-3 h-9 w-full rounded-lg border border-border-strong bg-surface px-3 text-sm" />
      {error && <p className="text-sm text-red-600 dark:text-red-400">{error}</p>}
      {items === undefined ? (
        <div className="space-y-2">
          <Skeleton className="h-10 rounded-lg" />
          <Skeleton className="h-10 rounded-lg" />
        </div>
      ) : items === null ? (
        <p className="text-sm text-muted">{t('ai.docPicker.theDocumentLibraryIsNot')}</p>
      ) : items.filter((d) => d.is_pdf).length === 0 ? (
        <p className="text-sm text-muted">{t('ai.docPicker.noPdfsFound')}</p>
      ) : (
        <ul className="max-h-80 space-y-1 overflow-y-auto">
          {items
            .filter((d) => d.is_pdf)
            .map((d) => (
              <li key={d.id}>
                <button type="button" onClick={() => void choose(d)} disabled={opening !== null} className="flex w-full items-center gap-2 rounded-lg px-2 py-2 text-left text-sm hover:bg-surface-2 disabled:opacity-60">
                  <FileText size={15} className="shrink-0 text-muted" aria-hidden="true" />
                  <span className="min-w-0 flex-1 truncate">{d.name}</span>
                  {d.page_count != null && <span className="text-xs text-muted">{d.page_count} p.</span>}
                  {opening === d.id && <span className="text-xs text-muted">{t('ai.docPicker.opening')}</span>}
                </button>
              </li>
            ))}
        </ul>
      )}
    </Dialog>
  )
}
