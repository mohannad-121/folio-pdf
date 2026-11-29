/**
 * Document properties dialog: standard metadata, creation / modification dates, custom properties
 * (MetadataEditor) and XMP sync. Emits one `set_metadata` op applied on save.
 */
import { Fragment, useEffect, useState } from 'react'
import { formatBytes } from '../../lib/api'
import { getMetadata, type MetadataInfo } from '../api'
import { useViewer } from '../store'
import type { EditOp } from '../types'
import MetadataEditor, { customRowsValid, newCustomRow, type CustomRow } from './MetadataEditor'
import { btnCls, btnPrimaryCls, Dialog, Field, Toggle, inputCls } from './ui'
import { useT } from '../../lib/i18n'

type MetaOp = Extract<EditOp, { type: 'set_metadata' }>

/** ISO date-time -> value of a `datetime-local` input (local time), '' when empty / unreadable. */
function toLocalInput(iso: string | null | undefined): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

/** `datetime-local` value -> ISO 8601 with the browser's UTC offset. */
function fromLocalInput(v: string): string {
  if (!v) return ''
  const d = new Date(v)
  if (Number.isNaN(d.getTime())) return ''
  const off = -d.getTimezoneOffset()
  const sign = off >= 0 ? '+' : '-'
  const pad = (n: number) => String(Math.floor(Math.abs(n))).padStart(2, '0')
  return `${v.length === 16 ? `${v}:00` : v}${sign}${pad(off / 60)}:${pad(off % 60)}`
}

export default function InfoDialog({ onClose }: { onClose: () => void }) {
  const t = useT()
  const info = useViewer((s) => s.info)
  const fileId = useViewer((s) => s.fileId)
  const password = useViewer((s) => s.password)
  const ops = useViewer((s) => s.ops)
  const pending = ops.find((p) => p.op.type === 'set_metadata')
  const pendingOp = pending?.op as MetaOp | undefined
  const meta = pendingOp ?? {
    title: info?.metadata.title ?? '',
    author: info?.metadata.author ?? '',
    subject: info?.metadata.subject ?? '',
    keywords: info?.metadata.keywords ?? '',
  }
  const [form, setForm] = useState({ title: meta.title ?? '', author: meta.author ?? '', subject: meta.subject ?? '', keywords: meta.keywords ?? '' })
  const [server, setServer] = useState<MetadataInfo | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [rows, setRows] = useState<CustomRow[] | null>(null)
  const [dates, setDates] = useState<{ created: string; modified: string } | null>(null)
  const [syncXmp, setSyncXmp] = useState(pendingOp?.sync_xmp ?? true)

  useEffect(() => {
    if (!fileId) return
    let live = true
    getMetadata(fileId, password)
      .then((m) => {
        if (!live) return
        setServer(m)
        // start from the stored values with any pending changes applied
        const custom = { ...m.custom }
        for (const k of pendingOp?.remove_custom ?? []) delete custom[k]
        Object.assign(custom, pendingOp?.custom ?? {})
        setRows(Object.entries(custom).map(([k, v]) => newCustomRow(k, v)))
        setDates({
          created: pendingOp?.creation_date !== undefined ? toLocalInput(pendingOp.creation_date) : toLocalInput(m.dates.created),
          modified: pendingOp?.mod_date !== undefined ? toLocalInput(pendingOp.mod_date) : toLocalInput(m.dates.modified),
        })
      })
      .catch((e: Error) => {
        if (!live) return
        setLoadError(e.message)
        setRows([])
        setDates({ created: '', modified: '' })
      })
    return () => {
      live = false
    }
    // the dialog reads the pending op once when it opens
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fileId, password])

  const valid = rows ? customRowsValid(rows) : true
  const save = () => {
    if (!valid) return
    const s = useViewer.getState()
    const op: MetaOp = { type: 'set_metadata', ...form, sync_xmp: syncXmp }
    if (rows && server) {
      const next: Record<string, string> = {}
      for (const r of rows) if (r.key.trim()) next[r.key.trim()] = r.value
      const custom: Record<string, string> = {}
      for (const [k, v] of Object.entries(next)) if (server.custom[k] !== v) custom[k] = v
      const removed = Object.keys(server.custom).filter((k) => !(k in next))
      if (Object.keys(custom).length) op.custom = custom
      if (removed.length) op.remove_custom = removed
    }
    if (dates && server) {
      const created = fromLocalInput(dates.created)
      const modified = fromLocalInput(dates.modified)
      if (dates.created !== toLocalInput(server.dates.created)) op.creation_date = created
      if (dates.modified !== toLocalInput(server.dates.modified)) op.mod_date = modified
    }
    if (pending) s.updateOp(pending.id, op)
    else s.addOp(op, false)
    onClose()
  }
  const f = info?.file
  const xmpKeys = server ? Object.entries(server.xmp) : []
  return (
    <Dialog
      title={t('viewer.infoDialog.documentProperties')}
      onClose={onClose}
      width="max-w-xl"
      footer={
        <>
          <button type="button" className={btnCls} onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="button" className={btnPrimaryCls} onClick={save} disabled={!valid}>
            {t('viewer.infoDialog.applyOnSave')}
          </button>
        </>
      }
    >
      <div className="grid gap-3">
        <Field label={t('common.title')}>
          <input value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} className={inputCls} />
        </Field>
        <Field label={t('viewer.infoDialog.author')}>
          <input value={form.author} onChange={(e) => setForm({ ...form, author: e.target.value })} className={inputCls} />
        </Field>
        <Field label={t('viewer.infoDialog.subject')}>
          <input value={form.subject} onChange={(e) => setForm({ ...form, subject: e.target.value })} className={inputCls} />
        </Field>
        <Field label={t('viewer.infoDialog.keywords')}>
          <input value={form.keywords} onChange={(e) => setForm({ ...form, keywords: e.target.value })} className={inputCls} />
        </Field>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label={t('common.created')}>
            <input type="datetime-local" step={1} value={dates?.created ?? ''} disabled={!dates} onChange={(e) => dates && setDates({ ...dates, created: e.target.value })} className={inputCls} />
          </Field>
          <Field label={t('common.modified')}>
            <input type="datetime-local" step={1} value={dates?.modified ?? ''} disabled={!dates} onChange={(e) => dates && setDates({ ...dates, modified: e.target.value })} className={inputCls} />
          </Field>
        </div>
        <MetadataEditor rows={rows ?? []} onChange={setRows} loading={!rows} />
        <Toggle checked={syncXmp} onChange={setSyncXmp} label={t('viewer.infoDialog.alsoUpdateTheXmpMetadata')} />
        {loadError && (
          <p role="alert" className="text-xs text-amber-700 dark:text-amber-300">
            {t('viewer.infoDialog.customPropertiesCouldNotBe', { loadError })}
          </p>
        )}
      </div>
      <dl className="mt-4 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 border-t border-neutral-200 pt-3 text-xs dark:border-neutral-700">
        <dt className="text-neutral-500">{t('viewer.infoDialog.file')}</dt>
        <dd className="truncate">{f?.name}</dd>
        <dt className="text-neutral-500">{t('common.size')}</dt>
        <dd>{f ? formatBytes(f.size) : '—'}</dd>
        <dt className="text-neutral-500">{t('common.pages')}</dt>
        <dd>{info?.page_count}</dd>
        <dt className="text-neutral-500">{t('viewer.infoDialog.pageSize')}</dt>
        <dd>{info?.pages[0] ? t('viewer.infoDialog.roundRound2Pt', { round: Math.round(info.pages[0].width), round2: Math.round(info.pages[0].height) }) : '—'}</dd>
        <dt className="text-neutral-500">{t('common.forms')}</dt>
        <dd>{info?.has_forms ? 'yes' : 'no'}</dd>
        <dt className="text-neutral-500">{t('viewer.infoDialog.encrypted')}</dt>
        <dd>{info?.encrypted ? 'yes' : 'no'}</dd>
        <dt className="text-neutral-500">{t('viewer.infoDialog.xmpMetadata')}</dt>
        <dd>{server ? (server.xml_metadata ? 'yes' : 'no') : '…'}</dd>
        {Object.entries(info?.metadata ?? {})
          .filter(([k, v]) => v && !['title', 'author', 'subject', 'keywords', 'creationDate', 'modDate', 'encryption'].includes(k))
          .map(([k, v]) => (
            <Fragment key={k}>
              <dt className="capitalize text-neutral-500">{k.replace(/([A-Z])/g, ' $1')}</dt>
              <dd className="truncate">{v}</dd>
            </Fragment>
          ))}
        {xmpKeys.length > 0 && (
          <>
            <dt className="col-span-2 mt-2 font-medium text-neutral-600 dark:text-neutral-300">{t('viewer.infoDialog.xmp')}</dt>
            {xmpKeys.map(([k, v]) => (
              <Fragment key={k}>
                <dt className="font-mono text-[11px] text-neutral-500">{k}</dt>
                <dd className="truncate">{Array.isArray(v) ? v.join(', ') : v}</dd>
              </Fragment>
            ))}
          </>
        )}
      </dl>
    </Dialog>
  )
}
