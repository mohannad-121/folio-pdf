/** "Distribute form": pick the PDF, write the message, set a deadline and list the recipients. */
import { Copy, Send } from 'lucide-react'
import { useState } from 'react'
import { Button, Dialog, toast } from '../../../components/ui'
import UploadDropzone from '../../../components/UploadDropzone'
import { uploadFiles } from '../../../lib/api'
import { createDistribution, errorMessage, parseRecipients, type Delivery, type Tracker } from './formsClient'
import { useT } from '../../../lib/i18n'

const input = 'h-10 w-full rounded-lg border border-border bg-surface px-3 text-sm text-fg outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-500/30'
const label = 'mb-1 block text-sm font-medium text-fg'

export default function DistributeDialog({ open, onClose, onCreated, initialFileId }: { open: boolean; onClose: () => void; onCreated: (t: Tracker) => void; initialFileId?: string | null }) {
  const t = useT()
  const [file, setFile] = useState<{ id: string; name: string } | null>(initialFileId ? { id: initialFileId, name: 'The open document' } : null)
  const [uploading, setUploading] = useState(false)
  const [title, setTitle] = useState('')
  const [message, setMessage] = useState('')
  const [deadline, setDeadline] = useState('')
  const [people, setPeople] = useState('')
  const [allowResubmit, setAllowResubmit] = useState(true)
  const [notify, setNotify] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<{ tracker: Tracker; deliveries: Delivery[]; skipped: string[] } | null>(null)
  const parsed = parseRecipients(people)

  const upload = async (files: File[]) => {
    setUploading(true)
    setError(null)
    try {
      const [f] = await uploadFiles(files.slice(0, 1))
      setFile({ id: f.file_id, name: f.name })
      if (!title) setTitle(f.name.replace(/\.pdf$/i, ''))
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setUploading(false)
    }
  }

  const send = async () => {
    if (!file) return setError(t('forms.distributeDialog.chooseTheFormToSend'))
    if (!parsed.ok.length) return setError(t('forms.distributeDialog.addAtLeastOneRecipient'))
    if (parsed.bad.length) return setError(t('forms.distributeDialog.theseAreNotValidEmail', { slice: parsed.bad.slice(0, 3).join(', ') }))
    setBusy(true)
    setError(null)
    try {
      const r = await createDistribution({
        file_id: file.id,
        title: title.trim(),
        message: message.trim(),
        deadline: deadline ? new Date(deadline).toISOString() : null,
        recipients: parsed.ok,
        allow_resubmit: allowResubmit,
        notify_on_response: notify,
      })
      setResult({ tracker: r, deliveries: r.deliveries, skipped: r.skipped })
      onCreated(r)
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  if (result) {
    const undelivered = result.deliveries.filter((d) => !d.delivered)
    return (
      <Dialog open={open} onClose={onClose} title={t('forms.distributeDialog.formSent')} description={t('forms.distributeDialog.lengthRecipientValueCanNow', { length: result.deliveries.length, value: result.deliveries.length === 1 ? '' : 's', title: result.tracker.title })} size="lg">
        {undelivered.length > 0 && <p className="mb-3 rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">{t('forms.distributeDialog.emailIsNotSetUp')} {undelivered.length === result.deliveries.length ? t('forms.distributeDialog.noInvitationWas') : t('forms.distributeDialog.someInvitationsWereNot')} {t('forms.distributeDialog.deliveredCopyThePersonalLinks')}</p>}
        <ul className="max-h-[50vh] space-y-1.5 overflow-auto">
          {result.deliveries.map((d) => (
            <li key={d.recipient_id} className="flex items-center gap-2 rounded-lg border border-border px-3 py-2">
              <span className="min-w-0 flex-1 truncate text-sm text-fg">{d.email}</span>
              <span className={d.delivered ? 'text-xs text-emerald-700 dark:text-emerald-300' : 'text-xs text-muted'}>{d.delivered ? t('forms.distributeDialog.emailed') : t('forms.distributeDialog.notEmailed')}</span>
              <Button
                size="xs"
                variant="secondary"
                leftIcon={<Copy />}
                onClick={() => {
                  void navigator.clipboard?.writeText(d.link).then(() => toast.success(t('common.linkCopied')), () => toast.error(t('common.couldNotCopy'), d.link))
                }}
              >
                {t('common.copyLink')}
              </Button>
            </li>
          ))}
        </ul>
        {result.skipped.length > 0 && <p className="mt-2 text-xs text-muted">{t('forms.distributeDialog.skippedDuplicatesSkipped', { skipped: result.skipped.join(', ') })}</p>}
        <div className="mt-4 flex justify-end">
          <Button onClick={onClose}>{t('common.done')}</Button>
        </div>
      </Dialog>
    )
  }

  return (
    <Dialog open={open} onClose={onClose} title={t('forms.distributeDialog.distributeAForm')} description={t('forms.distributeDialog.eachPersonGetsAPersonal')} size="lg">
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault()
          void send()
        }}
      >
        <div>
          <span className={label}>{t('forms.distributeDialog.form')}</span>
          {file ? (
            <div className="flex items-center gap-2 rounded-lg border border-border px-3 py-2 text-sm">
              <span className="min-w-0 flex-1 truncate text-fg">{file.name}</span>
              <Button size="xs" variant="ghost" onClick={() => setFile(null)}>
                {t('common.change')}
              </Button>
            </div>
          ) : (
            <UploadDropzone size="sm" multiple={false} accept={{ 'application/pdf': ['.pdf'] }} disabled={uploading} onFiles={(f) => void upload(f)} title={uploading ? 'Uploading...' : t('forms.distributeDialog.chooseAFillablePdf')} label={t('forms.distributeDialog.chooseTheFormPdf')} />
          )}
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          <label className="block">
            <span className={label}>{t('common.title')}</span>
            <input className={input} value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} placeholder={t('forms.distributeDialog.registrationForm')} />
          </label>
          <label className="block">
            <span className={label}>{t('forms.distributeDialog.deadlineOptional')}</span>
            <input className={input} type="datetime-local" value={deadline} onChange={(e) => setDeadline(e.target.value)} />
          </label>
        </div>
        <label className="block">
          <span className={label}>{t('common.message')}</span>
          <textarea className={`${input} h-20 py-2`} value={message} maxLength={5000} onChange={(e) => setMessage(e.target.value)} placeholder={t('forms.distributeDialog.pleaseFillInAndSubmit')} />
        </label>
        <label className="block">
          <span className={label}>{t('common.recipients')}</span>
          <textarea className={`${input} h-28 py-2 font-mono text-xs`} value={people} onChange={(e) => setPeople(e.target.value)} placeholder={t('forms.distributeDialog.annExampleComBobLee')} aria-describedby="recipients-help" />
          <span id="recipients-help" className="mt-1 block text-xs text-muted">
            {t('forms.distributeDialog.onePerLineOrSeparated')} {parsed.ok.length > 0 && t('forms.distributeDialog.lengthRecipientValue', { length: parsed.ok.length, value: parsed.ok.length === 1 ? '' : 's' })} {parsed.bad.length > 0 && <span className="text-red-600 dark:text-red-400">{t('forms.distributeDialog.lengthInvalid', { length: parsed.bad.length })}</span>}
          </span>
        </label>
        <div className="flex flex-wrap gap-x-6 gap-y-2 text-sm text-fg">
          <label className="inline-flex items-center gap-2">
            <input type="checkbox" className="size-4 accent-brand-600" checked={allowResubmit} onChange={(e) => setAllowResubmit(e.target.checked)} />
            {t('forms.distributeDialog.recipientsCanUpdateTheirResponse')}
          </label>
          <label className="inline-flex items-center gap-2">
            <input type="checkbox" className="size-4 accent-brand-600" checked={notify} onChange={(e) => setNotify(e.target.checked)} />
            {t('forms.distributeDialog.notifyMeOfEachResponse')}
          </label>
        </div>
        {error && (
          <p className="text-sm text-red-600 dark:text-red-400" role="alert">
            {error}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button type="submit" leftIcon={<Send />} loading={busy} disabled={!file || uploading}>
            {t('common.send')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
