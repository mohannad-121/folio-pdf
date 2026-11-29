/**
 * <ShareDialog docId? fileId? onClose />: create and manage share links for a library document
 * (docId) or an upload (fileId, imported into the library on first share). Reusable: the viewer
 * toolbar mounts it, the Shared page uses it too.
 */
import { useCallback, useEffect, useId, useState, type KeyboardEvent } from 'react'
import { Link } from 'react-router-dom'
import { Check, Copy, Link2, Lock, Mail, QrCode, Send, Share2, Trash, X } from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, Dialog, Segmented, Switch, toast } from '../../../components/ui'
import {
  ACCESS_LABELS,
  AUDIENCE_LABELS,
  copyText,
  createLink,
  errorMessage,
  fmtDate,
  isoToLocal,
  listLinks,
  localToIso,
  qrObjectUrl,
  revokeLink,
  type Access,
  type Audience,
  type ShareLink,
} from './shareClient'
import { useT } from '../../../lib/i18n'

export interface ShareDialogProps {
  /** Library document to share. */
  docId?: string
  /** Or an upload (store file id): it is imported into the library when the first link is made. */
  fileId?: string
  /** Display name for the header. */
  name?: string
  open?: boolean
  onClose: () => void
  /** Called after a link was created. */
  onCreated?: (link: ShareLink) => void
}

const EMAIL_RE = /^[^@\s<>"',;]+@[^@\s<>"',;]+\.[^@\s<>"',;]+$/
const inputCls =
  'h-10 w-full rounded-lg border border-border-strong bg-surface px-3 text-sm text-fg placeholder:text-muted-2 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand-500'
const labelCls = 'mb-1 block text-xs font-medium text-muted'

export function ShareDialog({ docId, fileId, name, open = true, onClose, onCreated }: ShareDialogProps) {
  const t = useT()
  const [links, setLinks] = useState<ShareLink[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [created, setCreated] = useState<ShareLink | null>(null)
  const [mode, setMode] = useState<'form' | 'list'>('form')

  const reload = useCallback(() => {
    setLoadError(null)
    listLinks({ docId, fileId }).then(
      (ls) => {
        const active = ls.filter((l) => l.status === 'active')
        setLinks(active)
        if (active.length) setMode((m) => (m === 'form' ? 'list' : m))
      },
      (e: unknown) => {
        setLinks([])
        setLoadError(errorMessage(e))
      },
    )
  }, [docId, fileId])

  useEffect(() => {
    if (open) reload()
  }, [open, reload])

  const title = name ? t('share.shareDialog.shareName', { name }) : t('share.shareDialog.shareDocument')
  return (
    <Dialog open={open} onClose={onClose} title={title} description={t('share.shareDialog.sendALinkToView')} size="lg">
      <div className="max-h-[75vh] overflow-y-auto px-5 py-4">
        {loadError && <p className="mb-3 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700 dark:bg-red-500/10 dark:text-red-300">{loadError}</p>}
        {created ? (
          <CreatedView link={created} onDone={() => { setCreated(null); setMode('list'); reload() }} />
        ) : mode === 'list' && links && links.length > 0 ? (
          <ExistingLinks links={links} onNew={() => setMode('form')} onChanged={reload} />
        ) : (
          <ShareForm
            docId={docId}
            fileId={fileId}
            onCancel={links && links.length ? () => setMode('list') : onClose}
            onCreated={(l) => {
              setCreated(l)
              onCreated?.(l)
            }}
          />
        )}
      </div>
    </Dialog>
  )
}

export default ShareDialog

// ---- form ------------------------------------------------------------------------------------------

function ShareForm({ docId, fileId, onCancel, onCreated }: { docId?: string; fileId?: string; onCancel: () => void; onCreated: (l: ShareLink) => void }) {
  const t = useT()
  const ids = useId()
  const [access, setAccess] = useState<Access>('comment')
  const [audience, setAudience] = useState<Audience>('anyone-with-link')
  const [invitees, setInvitees] = useState<string[]>([])
  const [draft, setDraft] = useState('')
  const [message, setMessage] = useState('')
  const [allowDownload, setAllowDownload] = useState(true)
  const [allowPrint, setAllowPrint] = useState(true)
  const [expires, setExpires] = useState('')
  const [due, setDue] = useState('')
  const [password, setPassword] = useState('')
  const [usePassword, setUsePassword] = useState(false)
  const [notifyActivity, setNotifyActivity] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const addDraft = () => {
    const parts = draft.split(/[\s,;]+/).map((s) => s.trim().toLowerCase()).filter(Boolean)
    const bad = parts.filter((p) => !EMAIL_RE.test(p))
    const good = parts.filter((p) => EMAIL_RE.test(p) && !invitees.includes(p))
    if (good.length) setInvitees((xs) => [...xs, ...good])
    setDraft(bad.join(', '))
    if (bad.length) setError(t('share.shareDialog.notAnEmailAddressBad', { bad: bad.join(', ') }))
    else setError(null)
  }
  const onKey = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter' || e.key === ',' || e.key === ';') {
      e.preventDefault()
      addDraft()
    } else if (e.key === 'Backspace' && !draft && invitees.length) {
      setInvitees((xs) => xs.slice(0, -1))
    }
  }

  const submit = async () => {
    setError(null)
    let list = invitees
    if (draft.trim()) {
      const parts = draft.split(/[\s,;]+/).map((s) => s.trim().toLowerCase()).filter(Boolean)
      const bad = parts.filter((p) => !EMAIL_RE.test(p))
      if (bad.length) {
        setError(t('share.shareDialog.notAnEmailAddressBad', { bad: bad.join(', ') }))
        return
      }
      list = [...invitees, ...parts.filter((p) => !invitees.includes(p))]
      setInvitees(list)
      setDraft('')
    }
    if (audience === 'invited-only' && !list.length) {
      setError(t('share.shareDialog.addAtLeastOnePerson'))
      return
    }
    if (usePassword && password.length < 4) {
      setError(t('share.shareDialog.useAPasswordOfAt'))
      return
    }
    setBusy(true)
    try {
      const link = await createLink({
        ...(docId ? { doc_id: docId } : { file_id: fileId }),
        access,
        audience,
        invitees: list,
        message,
        allow_download: allowDownload,
        allow_print: allowPrint,
        expires_at: localToIso(expires),
        due_date: access === 'view' ? null : localToIso(due),
        password: usePassword ? password : null,
        notify_on_activity: notifyActivity,
      })
      onCreated(link)
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  const [minDate] = useState(() => isoToLocal(new Date(Date.now() + 60_000).toISOString()))

  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault()
        void submit()
      }}
    >
      <div>
        <span className={labelCls} id={`${ids}-access`}>{t('share.shareDialog.peopleWithTheLink')}</span>
        <Segmented<Access>
          aria-labelledby={`${ids}-access`}
          value={access}
          onChange={setAccess}
          block
          options={[
            { value: 'view', label: t('share.shareDialog.canView') },
            { value: 'comment', label: t('share.shareDialog.canComment') },
            { value: 'edit-copy', label: t('share.shareDialog.canEditACopy') },
          ]}
        />
        <p className="mt-1 text-xs text-muted">
          {access === 'view' ? t('share.shareDialog.reviewersCanReadThePdf') : access === 'comment' ? t('share.shareDialog.reviewersCanAddNotesHighlights') : t('share.shareDialog.reviewersCanCommentAndDownload')}
        </p>
      </div>

      <div className="grid gap-4 sm:grid-cols-2">
        <div>
          <label className={labelCls} htmlFor={`${ids}-aud`}>{t('share.shareDialog.whoCanOpenIt')}</label>
          <select id={`${ids}-aud`} className={inputCls} value={audience} onChange={(e) => setAudience(e.target.value as Audience)}>
            {(Object.keys(AUDIENCE_LABELS) as Audience[]).map((a) => (
              <option key={a} value={a}>{AUDIENCE_LABELS[a]}</option>
            ))}
          </select>
        </div>
        <div>
          <label className={labelCls} htmlFor={`${ids}-exp`}>{t('share.shareDialog.linkExpiresOptional')}</label>
          <input id={`${ids}-exp`} type="datetime-local" min={minDate} className={inputCls} value={expires} onChange={(e) => setExpires(e.target.value)} />
        </div>
      </div>

      <div>
        <label className={labelCls} htmlFor={`${ids}-inv`}>{t('share.shareDialog.invitePeopleByEmail')} {audience !== 'invited-only' && <span className="font-normal">{t('share.shareDialog.optional')}</span>}</label>
        <div className="flex min-h-10 flex-wrap items-center gap-1.5 rounded-lg border border-border-strong bg-surface px-2 py-1.5 focus-within:outline-2 focus-within:outline-offset-1 focus-within:outline-brand-500">
          {invitees.map((e) => (
            <span key={e} className="inline-flex items-center gap-1 rounded-md bg-surface-2 px-2 py-0.5 text-xs text-fg ring-1 ring-border">
              {e}
              <button type="button" className="rounded p-0.5 text-muted hover:text-fg" aria-label={t('share.shareDialog.removeE', { e })} onClick={() => setInvitees((xs) => xs.filter((x) => x !== e))}>
                <X size={12} />
              </button>
            </span>
          ))}
          <input
            id={`${ids}-inv`}
            className="min-w-[10rem] flex-1 bg-transparent px-1 text-sm text-fg outline-none placeholder:text-muted-2"
            placeholder={invitees.length ? t('share.shareDialog.addAnother') : t('share.shareDialog.nameExampleCom')}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={onKey}
            onBlur={() => draft.trim() && addDraft()}
            inputMode="email"
            autoComplete="off"
          />
        </div>
        <p className="mt-1 text-xs text-muted">{t('share.shareDialog.eachPersonGetsAPersonal')}</p>
      </div>

      {invitees.length > 0 && (
        <div>
          <label className={labelCls} htmlFor={`${ids}-msg`}>{t('common.message')}</label>
          <textarea id={`${ids}-msg`} rows={3} maxLength={2000} className={clsx(inputCls, 'h-auto py-2')} value={message} onChange={(e) => setMessage(e.target.value)} placeholder={t('share.shareDialog.pleaseReviewTheHighlightedSections')} />
        </div>
      )}

      {access !== 'view' && (
        <div className="sm:w-1/2 sm:pe-2">
          <label className={labelCls} htmlFor={`${ids}-due`}>{t('share.shareDialog.reviewDeadlineOptional')}</label>
          <input id={`${ids}-due`} type="datetime-local" min={minDate} className={inputCls} value={due} onChange={(e) => setDue(e.target.value)} />
        </div>
      )}

      <div className="grid gap-3 rounded-xl border border-border bg-surface-2/50 p-3 sm:grid-cols-2">
        <Switch size="sm" checked={allowDownload || access === 'edit-copy'} disabled={access === 'edit-copy'} onChange={setAllowDownload} label={t('common.allowDownload')} />
        <Switch size="sm" checked={allowPrint || access === 'edit-copy'} disabled={access === 'edit-copy'} onChange={setAllowPrint} label={t('common.allowPrinting')} />
        <Switch size="sm" checked={usePassword} onChange={setUsePassword} label={t('share.shareDialog.requireAPassword')} />
        <Switch size="sm" checked={notifyActivity} onChange={setNotifyActivity} label={t('share.shareDialog.emailMeAboutActivity')} />
      </div>
      {!allowDownload && access !== 'edit-copy' && (
        <p className="text-xs text-muted">{t('share.shareDialog.withoutDownloadsReviewersSeePage')}</p>
      )}
      {usePassword && (
        <div className="sm:w-1/2 sm:pe-2">
          <label className={labelCls} htmlFor={`${ids}-pw`}>{t('common.password')}</label>
          <input id={`${ids}-pw`} type="password" autoComplete="new-password" minLength={4} maxLength={128} className={inputCls} value={password} onChange={(e) => setPassword(e.target.value)} />
        </div>
      )}

      {error && <p role="alert" className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700 dark:bg-red-500/10 dark:text-red-300">{error}</p>}

      <div className="flex flex-wrap justify-end gap-2 border-t border-border pt-4">
        <Button variant="ghost" onClick={onCancel}>{t('common.cancel')}</Button>
        <Button type="submit" loading={busy} leftIcon={invitees.length || draft.trim() ? <Send /> : <Link2 />}>
          {invitees.length || draft.trim() ? t('share.shareDialog.sendInvitations') : t('share.shareDialog.createLink')}
        </Button>
      </div>
    </form>
  )
}

// ---- results ---------------------------------------------------------------------------------------

export function CopyField({ value, label = 'Link' }: { value: string; label?: string }) {
  const t = useT()
  const [copied, setCopied] = useState(false)
  const id = useId()
  return (
    <div>
      <label htmlFor={id} className="sr-only">{label}</label>
      <div className="flex gap-2">
        <input id={id} readOnly value={value} onFocus={(e) => e.currentTarget.select()} className={clsx(inputCls, 'font-mono text-xs')} />
        <Button
          variant="secondary"
          leftIcon={copied ? <Check /> : <Copy />}
          onClick={async () => {
            if (await copyText(value)) {
              setCopied(true)
              window.setTimeout(() => setCopied(false), 1500)
            } else toast.error(t('common.copyFailed'), t('share.shareDialog.selectTheLinkAndCopy'))
          }}
        >
          {copied ? t('common.copied') : t('common.copy')}
        </Button>
      </div>
    </div>
  )
}

export function QrPanel({ linkId, inviteId }: { linkId: string; inviteId?: string }) {
  const t = useT()
  const [url, setUrl] = useState<string | null>(null)
  const [err, setErr] = useState(false)
  useEffect(() => {
    let alive = true
    let made: string | null = null
    qrObjectUrl(linkId, inviteId).then(
      (u) => {
        made = u
        if (alive) setUrl(u)
        else URL.revokeObjectURL(u)
      },
      () => alive && setErr(true),
    )
    return () => {
      alive = false
      if (made) URL.revokeObjectURL(made)
    }
  }, [linkId, inviteId])
  if (err) return <p className="text-xs text-muted">{t('share.shareDialog.qrCodeUnavailable')}</p>
  return (
    <div className="grid size-40 place-items-center rounded-xl border border-border bg-white p-2">
      {url ? <img src={url} alt={t('share.shareDialog.qrCodeForTheShare')} className="size-full" /> : <span className="text-xs text-neutral-500">{t('common.loading2')}</span>}
    </div>
  )
}

function CreatedView({ link, onDone }: { link: ShareLink; onDone: () => void }) {
  const t = useT()
  const [qr, setQr] = useState(false)
  const undelivered = (link.invitations ?? []).filter((i) => !i.delivered)
  return (
    <div className="space-y-4">
      <div className="flex items-center gap-3">
        <span className="grid size-10 place-items-center rounded-full bg-emerald-50 text-emerald-600 dark:bg-emerald-500/15 dark:text-emerald-300"><Check size={20} /></span>
        <div>
          <p className="font-medium">{t('share.shareDialog.yourLinkIsReady')}</p>
          <p className="text-sm text-muted">
            {ACCESS_LABELS[link.access]} · {AUDIENCE_LABELS[link.audience]}
            {link.expires_at ? t('share.shareDialog.expiresDate', { date: fmtDate(link.expires_at) }) : ''}
            {link.has_password ? t('share.shareDialog.passwordProtected') : ''}
          </p>
        </div>
      </div>
      {link.audience !== 'invited-only' && <CopyField value={link.url} />}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="secondary" leftIcon={<QrCode />} onClick={() => setQr((q) => !q)} aria-expanded={qr}>
          {qr ? t('share.shareDialog.hideQrCode') : t('share.shareDialog.showQrCode')}
        </Button>
        <a className="inline-flex" href={`mailto:?subject=${encodeURIComponent(link.name)}&body=${encodeURIComponent(link.url)}`}>
          <Button size="sm" variant="ghost" leftIcon={<Mail />} tabIndex={-1}>{t('share.shareDialog.emailLink')}</Button>
        </a>
      </div>
      {qr && <QrPanel linkId={link.id} />}
      {link.invitations && link.invitations.length > 0 && (
        <div className="rounded-xl border border-border">
          <p className="border-b border-border px-3 py-2 text-xs font-medium text-muted">
            {undelivered.length ? t('share.shareDialog.emailIsNotSetUp') : t('share.shareDialog.invitationsSent')}
          </p>
          <ul className="divide-y divide-border">
            {link.invitations.map((i) => (
              <li key={i.email} className="flex flex-wrap items-center gap-2 px-3 py-2 text-sm">
                <span className="min-w-0 flex-1 truncate">{i.email}</span>
                {i.delivered ? <Badge tone="success">{t('share.shareDialog.sent')}</Badge> : <InlineCopy value={i.url} />}
              </li>
            ))}
          </ul>
        </div>
      )}
      <div className="flex justify-end gap-2 border-t border-border pt-4">
        <Link to={`/shared?link=${link.id}`} className="text-sm text-brand-600 hover:underline dark:text-brand-300 self-center me-auto">{t('share.shareDialog.trackActivity')}</Link>
        <Button onClick={onDone}>{t('common.done')}</Button>
      </div>
    </div>
  )
}

export function InlineCopy({ value, label = 'Copy link' }: { value: string; label?: string }) {
  const t = useT()
  const [ok, setOk] = useState(false)
  return (
    <Button
      size="xs"
      variant="secondary"
      leftIcon={ok ? <Check /> : <Copy />}
      onClick={async () => {
        if (await copyText(value)) {
          setOk(true)
          window.setTimeout(() => setOk(false), 1500)
        } else toast.error(t('common.copyFailed'))
      }}
    >
      {ok ? t('common.copied') : label}
    </Button>
  )
}

function ExistingLinks({ links, onNew, onChanged }: { links: ShareLink[]; onNew: () => void; onChanged: () => void }) {
  const t = useT()
  const [busy, setBusy] = useState<string | null>(null)
  return (
    <div className="space-y-3">
      <ul className="space-y-2">
        {links.map((l) => (
          <li key={l.id} className="rounded-xl border border-border p-3">
            <div className="flex flex-wrap items-center gap-2">
              <Share2 size={16} className="text-muted" aria-hidden="true" />
              <span className="text-sm font-medium">{ACCESS_LABELS[l.access]}</span>
              <Badge>{AUDIENCE_LABELS[l.audience]}</Badge>
              {l.has_password && <Badge tone="info"><Lock size={10} aria-hidden="true" /> {t('common.password')}</Badge>}
              {l.expires_at && <Badge tone="warning">{t('share.shareDialog.expiresDate2', { date: fmtDate(l.expires_at) })}</Badge>}
              <span className="ms-auto text-xs text-muted">
                {t('share.shareDialog.opensOpensCommentsComments', { opens: l.stats.opens, comments: l.stats.comments })}
              </span>
            </div>
            <div className="mt-2 flex flex-wrap items-center gap-2">
              {l.audience !== 'invited-only' && <InlineCopy value={l.url} />}
              <Link to={`/shared?link=${l.id}`} className="text-xs text-brand-600 hover:underline dark:text-brand-300">{t('share.shareDialog.activitySettings')}</Link>
              <Button
                size="xs"
                variant="ghost"
                className="ms-auto text-red-600 dark:text-red-400"
                leftIcon={<Trash />}
                loading={busy === l.id}
                onClick={async () => {
                  if (!window.confirm(t('share.shareDialog.stopSharingWithThisLink'))) return
                  setBusy(l.id)
                  try {
                    await revokeLink(l.id)
                    toast.success(t('share.shareDialog.linkRevoked'))
                    onChanged()
                  } catch (e) {
                    toast.error(t('share.shareDialog.couldNotRevokeTheLink'), errorMessage(e))
                  } finally {
                    setBusy(null)
                  }
                }}
              >
                {t('common.stopSharing')}
              </Button>
            </div>
          </li>
        ))}
      </ul>
      <div className="flex justify-end border-t border-border pt-4">
        <Button leftIcon={<Link2 />} onClick={onNew}>{t('share.shareDialog.newLink')}</Button>
      </div>
    </div>
  )
}
