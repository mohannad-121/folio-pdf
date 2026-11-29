/** One document picker (Old or New): upload, pick a recent file, unlock with a password. */
import { useMemo, useState } from 'react'
import { Clock, FileText, KeyRound, LoaderCircle, X } from 'lucide-react'
import clsx from 'clsx'
import { formatBytes, uploadFiles, type FileOut } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import UploadDropzone from '../../../components/UploadDropzone'
import { Button, ProgressBar, toast } from '../../../components/ui'
import { selectFresh, useRecentFiles } from '../../../tools/store'
import { isPdfType } from '../../../tools/types'
import { errorMessage, inspect, type DocSlot } from './compareApi'
import { useT } from '../../../lib/i18n'

const PDF_ACCEPT = { 'application/pdf': ['.pdf'] }

interface Props {
  side: 'old' | 'new'
  slot: DocSlot | null
  onChange: (slot: DocSlot | null) => void
  /** File id of the other slot, to flag picking the same document twice. */
  otherId?: string
}

export function FileSlot({ side, slot, onChange, otherId }: Props) {
  const t = useT()
  const [uploading, setUploading] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const [password, setPassword] = useState('')
  const [pending, setPending] = useState<FileOut | null>(null)
  const recentAll = useRecentFiles((s) => s.files)
  const addRecent = useRecentFiles((s) => s.add)
  const recent = useMemo(() => selectFresh(recentAll).filter((f) => isPdfType(f.content_type, f.name)), [recentAll])
  const title = side === 'old' ? t('compare.fileSlot.oldVersion') : t('compare.fileSlot.newVersion')
  const accent = side === 'old' ? 'text-red-600 dark:text-red-400' : 'text-emerald-600 dark:text-emerald-400'

  const load = async (file: FileOut, pw?: string) => {
    setBusy(true)
    try {
      const s = await inspect(file, pw)
      if (s.encrypted) {
        setPending(file)
        if (pw) toast.error(t('compare.fileSlot.wrongPassword'), t('compare.fileSlot.couldNotUnlockName', { name: file.name }))
        return
      }
      setPending(null)
      setPassword('')
      onChange(s)
    } catch (e) {
      if (!handleGatingError(e)) toast.error(t('compare.fileSlot.couldNotOpenName', { name: file.name }), errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  const onFiles = async (picked: File[]) => {
    const f = picked[0]
    if (!f) return
    setUploading(0)
    try {
      const [out] = await uploadFiles([f], (frac) => setUploading(frac))
      if (out) {
        addRecent(out, 'upload')
        await load(out)
      }
    } catch (e) {
      if (!handleGatingError(e)) toast.error(t('common.uploadFailed'), errorMessage(e))
    } finally {
      setUploading(null)
    }
  }

  return (
    <section aria-label={title} className="flex min-w-0 flex-1 flex-col gap-2">
      <div className="flex items-center justify-between gap-2">
        <h3 className={clsx('text-sm font-semibold', accent)}>{title}</h3>
        {slot && <span className="text-xs text-muted">{t('compare.fileSlot.lengthPages', { length: slot.pages.length })}</span>}
      </div>
      {slot ? (
        <div className={clsx('flex items-center gap-3 rounded-xl border px-3 py-2.5 text-sm', otherId === slot.file.file_id ? 'border-amber-400' : 'border-border')}>
          <FileText size={18} className={clsx('shrink-0', accent)} aria-hidden="true" />
          <div className="min-w-0 flex-1">
            <div className="truncate font-medium" title={slot.file.name}>
              {slot.file.name}
            </div>
            <div className="text-xs text-muted">
              {formatBytes(slot.file.size)}
              {slot.password ? t('compare.fileSlot.unlocked') : ''}
              {otherId === slot.file.file_id ? t('compare.fileSlot.sameFileAsTheOther') : ''}
            </div>
          </div>
          <button type="button" onClick={() => onChange(null)} className="rounded p-1 text-muted hover:bg-surface-2 hover:text-fg focus-visible:outline-2 focus-visible:outline-brand-500" aria-label={t('compare.fileSlot.removeName', { name: slot.file.name })}>
            <X size={16} />
          </button>
        </div>
      ) : pending ? (
        <form
          className="flex flex-col gap-2 rounded-xl border border-border p-3"
          onSubmit={(e) => {
            e.preventDefault()
            void load(pending, password)
          }}
        >
          <div className="flex items-center gap-2 text-sm">
            <KeyRound size={16} className="text-amber-500" aria-hidden="true" />
            <span className="min-w-0 truncate">
              <span className="font-medium">{pending.name}</span> {t('compare.fileSlot.isPasswordProtected')}
            </span>
          </div>
          <div className="flex gap-2">
            <input
              type="password"
              autoFocus
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              aria-label={t('compare.fileSlot.passwordForName', { name: pending.name })}
              placeholder={t('common.password')}
              className="h-9 min-w-0 flex-1 rounded-lg border border-border-strong bg-surface px-3 text-sm focus-visible:outline-2 focus-visible:outline-brand-500"
            />
            <Button type="submit" size="sm" loading={busy} disabled={!password}>
              {t('compare.fileSlot.unlock')}
            </Button>
            <Button type="button" size="sm" variant="ghost" onClick={() => setPending(null)}>
              {t('common.cancel')}
            </Button>
          </div>
        </form>
      ) : (
        <>
          <UploadDropzone
            onFiles={(f) => void onFiles(f)}
            accept={PDF_ACCEPT}
            multiple={false}
            size="sm"
            disabled={uploading !== null || busy}
            title={t('compare.fileSlot.dropTheSidePdf', { side })}
            hint={t('compare.fileSlot.orClickToChooseA')}
            label={t('compare.fileSlot.chooseTheSidePdf', { side })}
          />
          {uploading !== null && <ProgressBar value={uploading} size="xs" label={t('common.uploading2')} />}
          {busy && uploading === null && (
            <div className="flex items-center gap-2 text-xs text-muted">
              <LoaderCircle size={14} className="animate-spin" aria-hidden="true" /> {t('compare.fileSlot.readingPages')}
            </div>
          )}
          {recent.length > 0 && (
            <label className="flex items-center gap-2 text-xs text-muted">
              <Clock size={14} aria-hidden="true" />
              <select
                className="h-8 min-w-0 flex-1 rounded-lg border border-border bg-surface px-2 text-xs text-fg focus-visible:outline-2 focus-visible:outline-brand-500"
                value=""
                aria-label={t('compare.fileSlot.pickARecentFileAs', { side })}
                onChange={(e) => {
                  const f = recent.find((r) => r.file_id === e.target.value)
                  if (f) void load({ ...f, download_url: '' })
                }}
              >
                <option value="">{t('compare.fileSlot.orPickARecentFile')}</option>
                {recent.map((f) => (
                  <option key={f.file_id} value={f.file_id}>
                    {f.name}
                    {f.page_count ? ` (${f.page_count} p)` : ''}
                  </option>
                ))}
              </select>
            </label>
          )}
        </>
      )}
    </section>
  )
}
