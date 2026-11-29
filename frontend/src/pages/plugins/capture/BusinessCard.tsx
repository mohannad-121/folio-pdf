/**
 * Business card result: the photo is read on the server (OCR + field parsing), the fields are
 * editable, and "Save contact" downloads a vCard 3.0 file that Android and iOS open in Contacts.
 */
import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { Camera as CameraIcon, Copy, Download, IdCard, Plus, RefreshCw, Share2, Trash, X } from 'lucide-react'
import { ApiError, downloadUrl, postJson, uploadFiles, type FileOut, type ToolResult } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { Button, toast } from '../../../components/ui'
import type { CapturedPage } from './pages'
import { useT } from '../../../lib/i18n'

type PhoneType = 'work' | 'cell' | 'fax' | 'home' | 'other'

export interface Contact {
  name: string
  given_name: string
  family_name: string
  title: string
  company: string
  phones: { type: PhoneType; number: string }[]
  emails: string[]
  websites: string[]
  address: string
  note: string
}

const EMPTY: Contact = { name: '', given_name: '', family_name: '', title: '', company: '', phones: [], emails: [], websites: [], address: '', note: '' }

type Phase = { kind: 'reading'; frac: number; message: string } | { kind: 'ready' } | { kind: 'error'; message: string; hint?: string }

const input =
  'block min-h-11 w-full rounded-lg border border-border-strong bg-surface px-3 text-base text-fg placeholder:text-muted focus-visible:border-brand-500 focus-visible:outline-2 focus-visible:outline-brand-500 sm:text-sm'

function Field({ label, children }: { label: string; children: (id: string) => ReactNode }) {
  const id = useId()
  return (
    <div className="space-y-1">
      <label htmlFor={id} className="block text-sm font-medium text-fg">
        {label}
      </label>
      {children(id)}
    </div>
  )
}

async function shareOrDownload(out: FileOut) {
  const url = downloadUrl(out)
  try {
    const nav = navigator as Navigator & { canShare?: (d: ShareData) => boolean }
    if (nav.share && nav.canShare) {
      const blob = await (await fetch(url, { credentials: 'include' })).blob()
      const file = new File([blob], out.name, { type: 'text/vcard' })
      if (nav.canShare({ files: [file] })) {
        await nav.share({ files: [file], title: out.name })
        return
      }
    }
  } catch (e) {
    if (e instanceof DOMException && e.name === 'AbortError') return
  }
  const a = document.createElement('a')
  a.href = url
  a.download = out.name
  document.body.appendChild(a)
  a.click()
  a.remove()
}

export default function BusinessCard({ page, language, onRetake, onClose }: { page: CapturedPage; language: string; onRetake: () => void; onClose: () => void }) {
  const t = useT()
  const [phase, setPhase] = useState<Phase>({ kind: 'reading', frac: 0, message: t('capture.businessCard.uploadingPhoto') })
  const [contact, setContact] = useState<Contact>(EMPTY)
  const [rawText, setRawText] = useState('')
  const [warnings, setWarnings] = useState<string[]>([])
  const [saving, setSaving] = useState<'download' | 'share' | null>(null)
  const uploaded = useRef<{ blob: Blob; id: string } | null>(null)

  const read = useCallback(async () => {
    setPhase({ kind: 'reading', frac: 0, message: t('capture.businessCard.uploadingPhoto') })
    try {
      let fileId = uploaded.current?.blob === page.blob ? uploaded.current.id : undefined
      if (!fileId) {
        const file = page.blob instanceof File ? page.blob : new File([page.blob], 'card.jpg', { type: page.blob.type || 'image/jpeg' })
        const [f] = await uploadFiles([file], (frac) => setPhase({ kind: 'reading', frac: frac * 0.5, message: t('capture.businessCard.uploadingPhoto') }))
        fileId = f.file_id
        uploaded.current = { blob: page.blob, id: fileId }
      }
      setPhase({ kind: 'reading', frac: 0.6, message: t('capture.businessCard.readingTheCard') })
      // Whole-photo corners mean "nothing chosen": let the server find the card itself.
      const whole = page.quad.every(([x, y], i) => Math.abs(x - [0, 1, 1, 0][i]) < 1e-3 && Math.abs(y - [0, 0, 1, 1][i]) < 1e-3)
      const res = await postJson<ToolResult>('/api/capture/business-card', { file_id: fileId, language, corners: whole ? null : page.quad })
      const c = (res.data.contact ?? {}) as Partial<Contact>
      setContact({ ...EMPTY, ...c, phones: c.phones ?? [], emails: c.emails ?? [], websites: c.websites ?? [] })
      setRawText(typeof res.data.text === 'string' ? res.data.text : '')
      setWarnings(res.warnings ?? [])
      setPhase({ kind: 'ready' })
    } catch (e) {
      if (handleGatingError(e)) {
        setPhase({ kind: 'error', message: t('capture.businessCard.businessCardScanningNeedsA') })
        return
      }
      if (e instanceof ApiError && e.status === 501) {
        setPhase({
          kind: 'error',
          message: t('capture.businessCard.textRecognitionTesseractOcrIs'),
          hint: t('capture.businessCard.askYourAdministratorToUse'),
        })
        return
      }
      setPhase({ kind: 'error', message: e instanceof Error ? e.message : String(e) })
    }
  }, [page, language, t])

  useEffect(() => {
    void read()
  }, [read])

  const set = <K extends keyof Contact>(k: K, v: Contact[K]) => setContact((c) => ({ ...c, [k]: v }))
  const setList = (k: 'emails' | 'websites', i: number, v: string) => set(k, contact[k].map((x, j) => (j === i ? v : x)))

  const canSave = !!(contact.name.trim() || contact.company.trim() || contact.emails.some((e) => e.trim()) || contact.phones.some((p) => p.number.trim()))

  const save = async (how: 'download' | 'share') => {
    setSaving(how)
    try {
      const parts = contact.name.trim().split(/\s+/)
      const body: Contact = {
        ...contact,
        given_name: contact.given_name || parts[0] || '',
        family_name: contact.family_name || parts.slice(1).join(' '),
        phones: contact.phones.filter((p) => p.number.trim()),
        emails: contact.emails.map((e) => e.trim()).filter(Boolean),
        websites: contact.websites.map((w) => w.trim()).filter(Boolean),
      }
      const res = await postJson<ToolResult>('/api/capture/vcard', { contact: body })
      const out = res.outputs[0]
      if (how === 'share') await shareOrDownload(out)
      else {
        const a = document.createElement('a')
        a.href = downloadUrl(out)
        a.download = out.name
        document.body.appendChild(a)
        a.click()
        a.remove()
      }
      toast.success(t('capture.businessCard.contactCardReady'), t('capture.businessCard.openTheVcfFileTo'))
    } catch (e) {
      if (!handleGatingError(e)) toast.error(t('capture.businessCard.couldNotCreateTheContact'), e instanceof Error ? e.message : String(e))
    } finally {
      setSaving(null)
    }
  }

  const reading = phase.kind === 'reading'

  return (
    <div className="min-h-dvh bg-canvas text-fg">
      <header className="sticky top-0 z-10 flex items-center justify-between gap-2 border-b border-border bg-surface/95 px-3 pt-[max(0.5rem,env(safe-area-inset-top))] pb-2 backdrop-blur">
        <Button variant="ghost" size="md" onClick={onClose} leftIcon={<X aria-hidden="true" />}>
          {t('common.close')}
        </Button>
        <h1 className="flex items-center gap-2 text-base font-semibold">
          <IdCard className="size-5 text-brand-600 dark:text-brand-300" aria-hidden="true" /> {t('capture.businessCard.businessCard')}
        </h1>
        <Button variant="ghost" size="md" onClick={onRetake} leftIcon={<CameraIcon aria-hidden="true" />}>
          {t('capture.businessCard.retake')}
        </Button>
      </header>

      <main className="mx-auto grid max-w-4xl gap-6 px-4 py-6 pb-[max(7rem,calc(env(safe-area-inset-bottom)+7rem))] md:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
        <div className="space-y-3">
          <img src={page.preview ?? page.url} alt={t('capture.businessCard.businessCardPhoto')} className="w-full rounded-xl border border-border bg-surface-2 object-contain shadow-sm" />
          {rawText && (
            <details className="rounded-xl border border-border bg-surface p-3 text-sm">
              <summary className="cursor-pointer font-medium">{t('capture.businessCard.recognisedText')}</summary>
              <pre className="mt-2 max-h-60 overflow-auto font-mono text-xs whitespace-pre-wrap text-muted">{rawText}</pre>
              <Button
                className="mt-2"
                size="sm"
                variant="secondary"
                leftIcon={<Copy aria-hidden="true" />}
                onClick={() => void navigator.clipboard?.writeText(rawText).then(() => toast.success(t('common.copied')))}
              >
                {t('capture.businessCard.copyText')}
              </Button>
            </details>
          )}
        </div>

        <section aria-labelledby="contact-h" className="space-y-4">
          <h2 id="contact-h" className="text-lg font-semibold">
            {t('capture.businessCard.contactDetails')}
          </h2>
          {reading && (
            <div role="status" className="space-y-2 rounded-xl border border-border bg-surface p-4">
              <p className="text-sm font-medium">{phase.message}…</p>
              <div className="h-2 overflow-hidden rounded-full bg-surface-3">
                <div className="h-full rounded-full bg-brand-600 transition-[width]" style={{ width: `${Math.round(phase.frac * 100)}%` }} />
              </div>
            </div>
          )}
          {phase.kind === 'error' && (
            <div role="alert" className="space-y-2 rounded-xl border border-red-300 bg-red-50 p-4 text-sm text-red-800 dark:border-red-900 dark:bg-red-950/40 dark:text-red-200">
              <p className="font-medium">{phase.message}</p>
              {phase.hint && <p>{phase.hint}</p>}
              <Button size="sm" variant="secondary" leftIcon={<RefreshCw aria-hidden="true" />} onClick={() => void read()}>
                {t('common.tryAgain')}
              </Button>
            </div>
          )}
          {warnings.map((w) => (
            <p key={w} className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900 dark:bg-amber-950/40 dark:text-amber-200">
              {w}
            </p>
          ))}

          <fieldset disabled={reading} className="space-y-4">
            <Field label={t('common.name')}>{(id) => <input id={id} className={input} value={contact.name} onChange={(e) => set('name', e.target.value)} autoComplete="off" />}</Field>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label={t('capture.businessCard.jobTitle')}>{(id) => <input id={id} className={input} value={contact.title} onChange={(e) => set('title', e.target.value)} />}</Field>
              <Field label={t('capture.businessCard.company')}>{(id) => <input id={id} className={input} value={contact.company} onChange={(e) => set('company', e.target.value)} />}</Field>
            </div>

            <div className="space-y-2">
              <p className="text-sm font-medium">{t('capture.businessCard.phoneNumbers')}</p>
              {contact.phones.map((p, i) => (
                <div key={i} className="flex gap-2">
                  <select
                    aria-label={t('capture.businessCard.phoneCountType', { count: i + 1 })}
                    className={`${input} w-28 shrink-0`}
                    value={p.type}
                    onChange={(e) => set('phones', contact.phones.map((x, j) => (j === i ? { ...x, type: e.target.value as PhoneType } : x)))}
                  >
                    <option value="work">{t('capture.businessCard.work')}</option>
                    <option value="cell">{t('capture.businessCard.mobile')}</option>
                    <option value="fax">{t('capture.businessCard.fax')}</option>
                    <option value="home">{t('capture.businessCard.home')}</option>
                    <option value="other">{t('capture.businessCard.other')}</option>
                  </select>
                  <input
                    aria-label={t('capture.businessCard.phoneCount', { count: i + 1 })}
                    className={input}
                    inputMode="tel"
                    value={p.number}
                    onChange={(e) => set('phones', contact.phones.map((x, j) => (j === i ? { ...x, number: e.target.value } : x)))}
                  />
                  <Button variant="ghost" aria-label={t('capture.businessCard.removePhoneCount', { count: i + 1 })} onClick={() => set('phones', contact.phones.filter((_, j) => j !== i))}>
                    <Trash aria-hidden="true" />
                  </Button>
                </div>
              ))}
              <Button size="sm" variant="secondary" leftIcon={<Plus aria-hidden="true" />} onClick={() => set('phones', [...contact.phones, { type: 'cell', number: '' }])}>
                {t('capture.businessCard.addPhone')}
              </Button>
            </div>

            {(['emails', 'websites'] as const).map((k) => (
              <div key={k} className="space-y-2">
                <p className="text-sm font-medium">{k === 'emails' ? t('capture.businessCard.eMailAddresses') : t('capture.businessCard.websites')}</p>
                {contact[k].map((v, i) => (
                  <div key={i} className="flex gap-2">
                    <input
                      aria-label={`${k === 'emails' ? t('capture.businessCard.eMail') : t('capture.businessCard.website')} ${i + 1}`}
                      className={input}
                      type={k === 'emails' ? 'email' : 'url'}
                      inputMode={k === 'emails' ? 'email' : 'url'}
                      value={v}
                      onChange={(e) => setList(k, i, e.target.value)}
                    />
                    <Button variant="ghost" aria-label={t('capture.businessCard.removeValueCount', { value: k === 'emails' ? 'e-mail' : 'website', count: i + 1 })} onClick={() => set(k, contact[k].filter((_, j) => j !== i))}>
                      <Trash aria-hidden="true" />
                    </Button>
                  </div>
                ))}
                <Button size="sm" variant="secondary" leftIcon={<Plus aria-hidden="true" />} onClick={() => set(k, [...contact[k], ''])}>
                  {k === 'emails' ? t('capture.businessCard.addEMail') : t('capture.businessCard.addWebsite')}
                </Button>
              </div>
            ))}

            <Field label={t('capture.businessCard.address')}>
              {(id) => <textarea id={id} rows={3} className={`${input} py-2`} value={contact.address} onChange={(e) => set('address', e.target.value)} />}
            </Field>
            <Field label={t('common.note')}>{(id) => <textarea id={id} rows={2} className={`${input} py-2`} value={contact.note} onChange={(e) => set('note', e.target.value)} />}</Field>
          </fieldset>
        </section>
      </main>

      <div className="fixed inset-x-0 bottom-0 z-10 border-t border-border bg-surface/95 px-4 pt-3 pb-[max(0.75rem,env(safe-area-inset-bottom))] backdrop-blur">
        <div className="mx-auto flex max-w-4xl gap-3">
          <Button size="lg" block disabled={!canSave || reading} loading={saving === 'download'} leftIcon={<Download aria-hidden="true" />} onClick={() => void save('download')}>
            {t('capture.businessCard.saveContact')}
          </Button>
          {'share' in navigator && (
            <Button size="lg" variant="secondary" disabled={!canSave || reading} loading={saving === 'share'} leftIcon={<Share2 aria-hidden="true" />} onClick={() => void save('share')}>
              {t('common.share')}
            </Button>
          )}
        </div>
      </div>
    </div>
  )
}
