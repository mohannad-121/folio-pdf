import { useId, useState, type FormEvent } from 'react'
import { Button, Dialog, Switch, toast } from '../../../components/ui'
import { createIndex, DEFAULT_OPTIONS, errorMessage, type CatalogIndex, type IndexOptions } from './catalogApi'

const TOGGLES: { key: keyof IndexOptions; label: string; description: string }[] = [
  { key: 'include_comments', label: 'Comments', description: 'Text and author of notes, highlights and other markups' },
  { key: 'include_bookmarks', label: 'Bookmarks', description: 'Outline titles, linked to their page' },
  { key: 'include_form_fields', label: 'Form fields', description: 'Field names and filled-in values' },
  { key: 'include_metadata', label: 'Metadata', description: 'Title, author, subject, keywords, creator' },
  { key: 'include_attachments_names', label: 'Attachment names', description: 'File names and descriptions of embedded files' },
  { key: 'stop_words', label: 'Ignore common words', description: 'Skip words like "the", "and", "of" in queries' },
  { key: 'ocr_missing_text', label: 'OCR pages without text', description: 'Needs Tesseract on the server; slower' },
]

/** The indexing options editor, shared by "New index" and the index settings. */
export function OptionsEditor({ value, onChange }: { value: IndexOptions; onChange: (v: IndexOptions) => void }) {
  const stemId = useId()
  return (
    <div className="space-y-4">
      <div>
        <label htmlFor={stemId} className="mb-1.5 block text-sm font-medium">
          Word matching
        </label>
        <select id={stemId} className="field" value={value.stemming} onChange={(e) => onChange({ ...value, stemming: e.target.value as IndexOptions['stemming'] })}>
          <option value="porter">Stemming: "report" also finds "reports", "reporting"</option>
          <option value="none">Exact words only</option>
        </select>
      </div>
      <div className="grid gap-3 rounded-xl bg-surface-2/60 p-4 ring-1 ring-inset ring-border sm:grid-cols-2">
        {TOGGLES.map((t) => (
          <Switch key={t.key} size="sm" checked={Boolean(value[t.key])} onChange={(v) => onChange({ ...value, [t.key]: v })} label={t.label} description={t.description} />
        ))}
      </div>
    </div>
  )
}

export function CreateIndexDialog({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: (ix: CatalogIndex) => void }) {
  const nameId = useId()
  const descId = useId()
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [options, setOptions] = useState<IndexOptions>(DEFAULT_OPTIONS)
  const [busy, setBusy] = useState(false)

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (!name.trim()) return
    setBusy(true)
    try {
      onCreated(await createIndex({ name: name.trim(), description: description.trim(), options }))
    } catch (err) {
      toast.error('Could not create the index', errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onClose={onClose} title="New search index" description="An index is a searchable collection of PDFs, like an Acrobat catalog." size="lg">
      <form onSubmit={(e) => void submit(e)} className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label htmlFor={nameId} className="mb-1.5 block text-sm font-medium">
              Name
            </label>
            <input id={nameId} className="field" value={name} maxLength={120} required placeholder="Contracts 2024" onChange={(e) => setName(e.target.value)} />
          </div>
          <div>
            <label htmlFor={descId} className="mb-1.5 block text-sm font-medium">
              Description
            </label>
            <input id={descId} className="field" value={description} maxLength={1000} placeholder="Optional" onChange={(e) => setDescription(e.target.value)} />
          </div>
        </div>
        <OptionsEditor value={options} onChange={setOptions} />
        <div className="flex justify-end gap-2 pt-2">
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={busy} disabled={!name.trim()}>
            Create index
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
