import { useId, useState, type FormEvent } from 'react'
import { Button, Dialog, Switch, toast } from '../../../components/ui'
import { createIndex, DEFAULT_OPTIONS, errorMessage, type CatalogIndex, type IndexOptions } from './catalogApi'
import { translate, useT } from '../../../lib/i18n'

const TOGGLES: { key: keyof IndexOptions; label: string; description: string }[] = [
  { key: 'include_comments', get label() { return translate('common.comments') }, get description() { return translate('catalog.createIndexDialog.textAndAuthorOfNotes') } },
  { key: 'include_bookmarks', get label() { return translate('common.bookmarks') }, get description() { return translate('catalog.createIndexDialog.outlineTitlesLinkedToTheir') } },
  { key: 'include_form_fields', get label() { return translate('catalog.createIndexDialog.formFields') }, get description() { return translate('catalog.createIndexDialog.fieldNamesAndFilledIn') } },
  { key: 'include_metadata', get label() { return translate('common.metadata') }, get description() { return translate('catalog.createIndexDialog.titleAuthorSubjectKeywordsCreator') } },
  { key: 'include_attachments_names', get label() { return translate('catalog.createIndexDialog.attachmentNames') }, get description() { return translate('catalog.createIndexDialog.fileNamesAndDescriptionsOf') } },
  { key: 'include_tags', get label() { return translate('catalog.createIndexDialog.tagsAltText') }, get description() { return translate('catalog.createIndexDialog.alternateTextAndActualText') } },
  { key: 'include_signatures', get label() { return translate('common.signatures') }, get description() { return translate('catalog.createIndexDialog.signerNameReasonLocationAnd') } },
  { key: 'include_custom_metadata', get label() { return translate('catalog.createIndexDialog.customImageMetadata') }, get description() { return translate('catalog.createIndexDialog.nonStandardDocumentPropertiesAnd') } },
  { key: 'include_xmp', get label() { return translate('catalog.createIndexDialog.xmpMetadata') }, get description() { return translate('catalog.createIndexDialog.fieldsOfTheXmpPacket') } },
  { key: 'stop_words', get label() { return translate('catalog.createIndexDialog.ignoreCommonWords') }, get description() { return translate('catalog.createIndexDialog.skipWordsLikeTheAnd') } },
  { key: 'ocr_missing_text', get label() { return translate('catalog.createIndexDialog.ocrPagesWithoutText') }, get description() { return translate('catalog.createIndexDialog.needsTesseractOnTheServer') } },
]

/** The indexing options editor, shared by "New index" and the index settings. */
export function OptionsEditor({ value, onChange }: { value: IndexOptions; onChange: (v: IndexOptions) => void }) {
  const tr = useT()
  const stemId = useId()
  return (
    <div className="space-y-4">
      <div>
        <label htmlFor={stemId} className="mb-1.5 block text-sm font-medium">
          {tr('catalog.createIndexDialog.wordMatching')}
        </label>
        <select id={stemId} className="field" value={value.stemming} onChange={(e) => onChange({ ...value, stemming: e.target.value as IndexOptions['stemming'] })}>
          <option value="porter">{tr('catalog.createIndexDialog.stemmingReportAlsoFindsReports')}</option>
          <option value="none">{tr('catalog.createIndexDialog.exactWordsOnly')}</option>
        </select>
      </div>
      <div className="grid gap-3 rounded-xl bg-surface-2/60 p-4 ring-1 ring-inset ring-border sm:grid-cols-2">
        {TOGGLES.map((t) => (
          <Switch key={t.key} size="sm" checked={value[t.key] === undefined ? DEFAULT_OPTIONS[t.key] !== false : Boolean(value[t.key])} onChange={(v) => onChange({ ...value, [t.key]: v })} label={t.label} description={t.description} />
        ))}
      </div>
    </div>
  )
}

export function CreateIndexDialog({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: (ix: CatalogIndex) => void }) {
  const tr = useT()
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
      toast.error(tr('catalog.createIndexDialog.couldNotCreateTheIndex'), errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onClose={onClose} title={tr('catalog.createIndexDialog.newSearchIndex')} description={tr('catalog.createIndexDialog.anIndexIsASearchable')} size="lg">
      <form onSubmit={(e) => void submit(e)} className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label htmlFor={nameId} className="mb-1.5 block text-sm font-medium">
              {tr('common.name')}
            </label>
            <input id={nameId} className="field" value={name} maxLength={120} required placeholder={tr('catalog.createIndexDialog.contracts2024')} onChange={(e) => setName(e.target.value)} />
          </div>
          <div>
            <label htmlFor={descId} className="mb-1.5 block text-sm font-medium">
              {tr('common.description')}
            </label>
            <input id={descId} className="field" value={description} maxLength={1000} placeholder={tr('common.optional')} onChange={(e) => setDescription(e.target.value)} />
          </div>
        </div>
        <OptionsEditor value={options} onChange={setOptions} />
        <div className="flex justify-end gap-2 pt-2">
          <Button variant="ghost" onClick={onClose}>
            {tr('common.cancel')}
          </Button>
          <Button type="submit" loading={busy} disabled={!name.trim()}>
            {tr('catalog.createIndexDialog.createIndex')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
