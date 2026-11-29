/**
 * Recipient signing experience (public, bare): verify identity, consent to electronic records,
 * guided "next required field" navigation, signature capture, decline / delegate, done screen.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { ArrowRight, Ban, CircleCheck, Download, FileText, Forward, KeyRound, LoaderCircle, Lock, Mail, Paperclip, ShieldCheck } from 'lucide-react'
import clsx from 'clsx'
import { Button, Card, Dialog, OtpInput, Skeleton, toast } from '../../../components/ui'
import { ApiError } from '../../../lib/api'
import SignaturePad, { type SignatureValue } from './SignaturePad'
import {
  brandLogoSrc,
  brandStyle,
  downloadFile,
  errorMessage,
  FIELD_LABEL,
  loadSession,
  saveSession,
  signConsent,
  signDecline,
  signDelegate,
  signDownloadPath,
  signGet,
  signOtp,
  signPagePath,
  signSaveFields,
  signSubmit,
  signUploadAttachment,
  signVerify,
  safeRedirect,
  useBlobUrl,
  type Branding,
  type ImageValue,
  type RecipientField,
  type SignAuthRequired,
  type SignView,
} from './esignApi'
import { ErrorNote, FormRow, inputCls, textareaCls } from './ui'
import { translate, useT } from '../../../lib/i18n'

type Ended = { code: string; message: string; download: boolean; auth?: SignAuthRequired }

/** The 410/401 detail of a finished agreement carries what the page needs to re-verify for a download. */
function downloadAuth(data: Record<string, unknown> | undefined): SignAuthRequired | undefined {
  if (!data || typeof data.auth_method !== 'string' || !data.agreement || !data.participant) return undefined
  return {
    auth_required: true,
    auth_method: data.auth_method as SignAuthRequired['auth_method'],
    agreement: data.agreement as SignAuthRequired['agreement'],
    participant: data.participant as SignAuthRequired['participant'],
    signed_in_as: null,
  }
}

const ACTION_LABEL: Record<string, string> = {
  get signer() { return translate('esign.signPage.finishSigning') },
  get approver() { return translate('esign.signPage.approve') },
  get acceptor() { return translate('esign.signPage.accept') },
  get form_filler() { return translate('esign.signPage.submit') },
  get certified_recipient() { return translate('esign.signPage.acknowledgeReceipt') },
}

/** Page frame with the sender's branding (logo, company name, accent colour) when they set one. */
export function BrandedShell({ children, branding, label = 'secure signing' }: { children: React.ReactNode; branding?: Branding | null; label?: string }) {
  const tr = useT()
  const logo = brandLogoSrc(branding?.logo_url)
  const company = (branding?.company_name ?? '').trim()
  const branded = !!(logo || company)
  return (
    <div className="min-h-screen bg-surface-2 text-fg" style={brandStyle(branding?.accent_color) as React.CSSProperties | undefined}>
      <header className="border-b-2 border-b-brand-600 bg-surface">
        <div className="mx-auto flex max-w-6xl items-center gap-2 px-4 py-3 text-sm font-semibold">
          {logo ? <img src={logo} alt={company || tr('esign.signPage.senderLogo')} className="h-8 max-w-[12rem] object-contain" /> : <ShieldCheck size={18} className="text-brand-600" aria-hidden="true" />}
          {company ? <span className="truncate">{company}</span> : !logo && <span>AM PDF Editor</span>}
          <span className="font-normal text-muted">{label}</span>
        </div>
      </header>
      <main className="mx-auto max-w-6xl px-4 py-6">{children}</main>
      {branded && (
        <footer className="pb-6 text-center text-[11px] text-muted">
          <span className="inline-flex items-center gap-1">
            <Lock size={11} aria-hidden="true" /> {tr('esign.signPage.securedByFolioPdf')}
          </span>
        </footer>
      )}
    </div>
  )
}

export default function SignPage() {
  const tr = useT()
  const { token = '' } = useParams()
  const [session, setSession] = useState<string | null>(() => loadSession(token))
  const [view, setView] = useState<SignView | SignAuthRequired | null>(null)
  const [ended, setEnded] = useState<Ended | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState<{ agreement_status: string; download_available: boolean; redirect_url?: string } | null>(null)
  // Kept after the view is gone (done and "no longer active" screens stay branded).
  const [branding, setBranding] = useState<Branding | null>(null)

  const load = useCallback(() => {
    signGet(token, session).then(
      (v) => {
        setView(v)
        if (v.branding) setBranding(v.branding)
        setError(null)
      },
      (e: unknown) => {
        if (e instanceof ApiError && (e.status === 410 || e.status === 409 || e.status === 403)) {
          setEnded({ code: e.code ?? 'gone', message: e.message, download: !!e.data?.download_available, auth: downloadAuth(e.data) })
        } else if (e instanceof ApiError && e.status === 401 && session) {
          saveSession(token, null)
          setSession(null)
        } else setError(errorMessage(e))
      },
    )
  }, [token, session])

  useEffect(() => {
    load()
  }, [load])

  useEffect(() => {
    if (view && !view.auth_required) document.title = translate('esign.signPage.nameSign', { name: view.agreement.name })
  }, [view])

  const onSession = (s: string) => {
    saveSession(token, s)
    setSession(s)
  }

  if (done) return <BrandedShell branding={branding}><DoneScreen token={token} done={done} session={session} onSession={onSession} /></BrandedShell>
  if (ended)
    return (
      <BrandedShell branding={branding}>
        <Card padding="lg" className="mx-auto max-w-lg text-center">
          <FileText className="mx-auto mb-3 text-muted" aria-hidden="true" />
          <h1 className="text-lg font-semibold">{ended.code === 'not_your_turn' ? tr('esign.signPage.notYourTurnYet') : ended.code === 'completed' ? tr('esign.signPage.thisDocumentIsComplete') : tr('esign.signPage.thisLinkIsNoLonger')}</h1>
          <p className="mt-1 text-sm text-muted">{ended.message}</p>
          {ended.download && <SignedDownload token={token} session={session} auth={ended.auth} onSession={onSession} />}
        </Card>
      </BrandedShell>
    )
  if (error)
    return (
      <BrandedShell branding={branding}>
        <div className="mx-auto max-w-lg">
          <ErrorNote>{error}</ErrorNote>
        </div>
      </BrandedShell>
    )
  if (!view)
    return (
      <BrandedShell branding={branding}>
        <div className="space-y-3" aria-busy="true">
          <Skeleton className="h-10 w-1/2" />
          <Skeleton className="h-[60vh] w-full" />
        </div>
      </BrandedShell>
    )
  if (view.auth_required)
    return (
      <BrandedShell branding={branding}>
        <AuthStep token={token} view={view} onSession={onSession} />
      </BrandedShell>
    )
  if (!view.participant.consented)
    return (
      <BrandedShell branding={branding}>
        <Consent token={token} session={session} view={view} onDone={load} />
      </BrandedShell>
    )
  return (
    <BrandedShell branding={branding}>
      <Signing token={token} session={session} view={view} onDone={setDone} onEnded={setEnded} />
    </BrandedShell>
  )
}

// ---- authentication -------------------------------------------------------------------------------

function AuthStep({ token, view, onSession }: { token: string; view: SignAuthRequired; onSession: (s: string) => void }) {
  const tr = useT()
  const method = view.auth_method
  const [code, setCode] = useState('')
  const [sent, setSent] = useState<{ to: string; delivered: boolean; channel: string } | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [shake, setShake] = useState(0)

  const send = async () => {
    setBusy(true)
    setError(null)
    try {
      const r = await signOtp(token)
      setSent(r)
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setBusy(false)
    }
  }
  const verify = async (value = code) => {
    if (!value) return
    setBusy(true)
    setError(null)
    try {
      const r = await signVerify(token, value)
      onSession(r.session)
    } catch (e) {
      setError(errorMessage(e))
      setShake((n) => n + 1)
      setCode('')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card padding="lg" className="mx-auto max-w-md">
      <div className="mb-4 flex items-center gap-3">
        <span className="grid size-10 place-items-center rounded-full bg-brand-50 text-brand-600 dark:bg-brand-500/15 dark:text-brand-300">
          {method === 'access_code' ? <KeyRound size={18} /> : method === 'account' ? <Lock size={18} /> : <Mail size={18} />}
        </span>
        <div className="min-w-0">
          <h1 className="font-semibold">{tr('esign.signPage.verifyItsYou')}</h1>
          <p className="truncate text-sm text-muted">
            {tr('esign.signPage.senderNameSentYouName', { sender_name: view.agreement.sender_name || view.agreement.sender_email, name: view.agreement.name })}
          </p>
        </div>
      </div>
      {error && <ErrorNote className="mb-3">{error}</ErrorNote>}
      {method === 'access_code' && (
        <form
          className="space-y-3"
          onSubmit={(e) => {
            e.preventDefault()
            void verify()
          }}
        >
          <FormRow label={tr('esign.signPage.accessCodeFromTheSender')} htmlFor="esign-code">
            <input id="esign-code" className={inputCls} type="password" autoComplete="off" value={code} onChange={(e) => setCode(e.target.value)} data-autofocus />
          </FormRow>
          <Button type="submit" block loading={busy} disabled={!code}>
            {tr('common.continue')}
          </Button>
        </form>
      )}
      {(method === 'email_otp' || method === 'sms_otp') &&
        (sent ? (
          <div className="space-y-4">
            <p className="text-sm text-muted">
              {tr('esign.signPage.enterThe6DigitCode')} {sent.channel === 'sms' ? tr('esign.signPage.byTextMessage') : tr('esign.signPage.byEmail')} {tr('esign.signPage.toToItExpiresIn', { to: sent.to })}
            </p>
            {!sent.delivered && <p className="text-xs text-amber-700 dark:text-amber-300">{tr('esign.signPage.theServerCouldNotDeliver')}</p>}
            <OtpInput value={code} onChange={setCode} onComplete={(v) => void verify(v)} error={shake || undefined} autoFocus disabled={busy} />
            <div className="flex justify-between">
              <Button variant="ghost" size="sm" onClick={() => void send()} disabled={busy}>
                {tr('esign.signPage.sendANewCode')}
              </Button>
              <Button size="sm" loading={busy} disabled={code.length !== 6} onClick={() => void verify()}>
                {tr('common.verify')}
              </Button>
            </div>
          </div>
        ) : (
          <div className="space-y-3">
            <p className="text-sm text-muted">
              {tr('esign.signPage.wellSendAOneTime')} {method === 'sms_otp' ? tr('esign.signPage.toYourPhone') : tr('esign.signPage.toEmailHint', { email_hint: view.participant.email_hint })}.
            </p>
            <Button block loading={busy} onClick={() => void send()}>
              {tr('esign.signPage.sendCode')}
            </Button>
          </div>
        ))}
      {method === 'account' && (
        <div className="space-y-3 text-sm">
          <p className="text-muted">
            {tr('esign.signPage.signInToFolioPdf', { email_hint: view.participant.email_hint })}
            {view.signed_in_as ? tr('esign.signPage.youAreSignedInAs', { signed_in_as: view.signed_in_as }) : ''}
          </p>
          <Link to={`/login?next=${encodeURIComponent(window.location.pathname)}`}>
            <Button block>{tr('common.signIn')}</Button>
          </Link>
        </div>
      )}
    </Card>
  )
}

function Consent({ token, session, view, onDone }: { token: string; session: string | null; view: SignView; onDone: () => void }) {
  const tr = useT()
  const [agree, setAgree] = useState(false)
  const [busy, setBusy] = useState(false)
  const [declining, setDeclining] = useState(false)
  return (
    <Card padding="lg" className="mx-auto max-w-2xl space-y-4">
      <div>
        <h1 className="text-lg font-semibold">{view.agreement.name}</h1>
        <p className="text-sm text-muted">
          {tr('esign.signPage.fromSenderName', { sender_name: view.agreement.sender_name || view.agreement.sender_email })}
          {view.agreement.expires_at ? tr('esign.signPage.pleaseFinishByLocaledatestring', { localeDateString: new Date(view.agreement.expires_at).toLocaleDateString() }) : ''}
        </p>
      </div>
      {view.agreement.message && <p className="rounded-lg bg-surface-2 px-3 py-2 text-sm whitespace-pre-wrap">{view.agreement.message}</p>}
      {view.participant.private_message && <p className="rounded-lg border border-brand-200 bg-brand-50/50 px-3 py-2 text-sm whitespace-pre-wrap dark:border-brand-500/30 dark:bg-brand-500/10">{view.participant.private_message}</p>}
      <div className="max-h-56 overflow-auto rounded-lg border border-border p-3 text-sm leading-relaxed text-muted" tabIndex={0} aria-label={tr('esign.signPage.electronicRecordAndSignatureDisclosure')}>
        {view.consent_text}
      </div>
      <label className="flex items-start gap-2 text-sm">
        <input type="checkbox" className="mt-0.5" checked={agree} onChange={(e) => setAgree(e.target.checked)} />{tr('esign.signPage.iAgreeToUseElectronic')}
      </label>
      <div className="flex flex-wrap justify-between gap-2">
        <Button variant="ghost" leftIcon={<Ban />} onClick={() => setDeclining(true)}>
          {tr('esign.signPage.decline')}
        </Button>
        <Button
          disabled={!agree}
          loading={busy}
          rightIcon={<ArrowRight />}
          onClick={async () => {
            setBusy(true)
            try {
              await signConsent(token, session)
              onDone()
            } catch (e) {
              toast.error(tr('esign.signPage.couldNotContinue'), errorMessage(e))
            } finally {
              setBusy(false)
            }
          }}
        >
          {tr('common.continue')}
        </Button>
      </div>
      <DeclineDialog open={declining} onClose={() => setDeclining(false)} token={token} session={session} onDeclined={() => window.location.reload()} />
    </Card>
  )
}

// ---- signing ----------------------------------------------------------------------------------------

type Values = Record<string, string | boolean | ImageValue | { name?: string; size?: number } | null>

function isActive(f: RecipientField, all: Map<string, RecipientField>, values: Values, depth = 0): boolean {
  const c = f.conditional
  if (!c?.field_id || depth > 10) return true
  const ref = all.get(c.field_id)
  if (!ref) return true
  if (!isActive(ref, all, values, depth + 1)) return false
  const v = values[ref.id]
  if (ref.type === 'checkbox') {
    const on = v === true || v === 'true'
    const want = ['true', '1', 'yes', 'on', 'checked'].includes(String(c.equals ?? '').toLowerCase())
    return on === want
  }
  return String(v ?? '') === String(c.equals ?? '')
}

function filled(f: RecipientField, v: Values[string]): boolean {
  if (f.type === 'date_signed') return true
  if (f.type === 'checkbox') return v === true || v === 'true'
  if (v && typeof v === 'object') return true
  return typeof v === 'string' && v.trim().length > 0
}

function Signing({ token, session, view, onDone, onEnded }: { token: string; session: string | null; view: SignView; onDone: (d: { agreement_status: string; download_available: boolean }) => void; onEnded: (e: Ended) => void }) {
  const tr = useT()
  const [values, setValues] = useState<Values>(() => Object.fromEntries(view.fields.map((f) => [f.id, f.type === 'checkbox' ? f.value === 'true' : f.value])))
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [pad, setPad] = useState<RecipientField | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [declining, setDeclining] = useState(false)
  const [delegating, setDelegating] = useState(false)
  const refs = useRef<Record<string, HTMLElement | null>>({})
  const role = view.participant.role
  const headers = useMemo(() => (session ? { 'X-Esign-Session': session } : undefined), [session])
  const all = useMemo(() => new Map([...view.fields, ...view.others].map((f) => [f.id, f])), [view])
  const mine = view.fields.filter((f) => isActive(f, all, values))
  const todo = mine.filter((f) => f.required && !filled(f, values[f.id])).sort((a, b) => a.page - b.page || a.rect[1] - b.rect[1] || a.rect[0] - b.rect[0])
  const needsSignature = role === 'signer' && !mine.some((f) => f.type === 'signature' && filled(f, values[f.id]))

  const save = async (patch: Record<string, unknown>) => {
    setBusy('save')
    try {
      const r = await signSaveFields(token, session, patch)
      setValues((v) => {
        const next = { ...v }
        for (const f of r.fields) if (f.id in patch) next[f.id] = f.type === 'checkbox' ? f.value === 'true' : f.value
        return next
      })
      setErrors((e) => {
        const next = { ...e }
        for (const k of Object.keys(patch)) delete next[k]
        return next
      })
    } catch (e) {
      if (e instanceof ApiError && e.data?.errors) setErrors((x) => ({ ...x, ...(e.data!.errors as Record<string, string>) }))
      else if (e instanceof ApiError && (e.status === 410 || e.status === 409)) onEnded({ code: e.code ?? 'gone', message: e.message, download: false })
      else toast.error(tr('common.couldNotSave'), errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  const goNext = () => {
    const next = todo[0]
    if (!next) return
    const el = refs.current[next.id]
    el?.scrollIntoView({ behavior: 'smooth', block: 'center' })
    window.setTimeout(() => (next.type in { signature: 1, initials: 1, stamp: 1 } ? setPad(next) : el?.focus()), 350)
  }

  const submit = async () => {
    setBusy('submit')
    try {
      onDone(await signSubmit(token, session))
    } catch (e) {
      if (e instanceof ApiError && Array.isArray(e.data?.missing)) {
        toast.error(e.message)
        goNext()
      } else toast.error(tr('esign.signPage.couldNotFinish'), errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="space-y-4">
      <div className="sticky top-0 z-20 -mx-4 flex flex-wrap items-center gap-3 border-b border-border bg-surface/95 px-4 py-3 backdrop-blur">
        <div className="min-w-0 flex-1">
          <h1 className="truncate font-semibold">{view.agreement.name}</h1>
          <p className="truncate text-xs text-muted">
            {tr('esign.signPage.roleLabelFromSenderName', { role_label: view.participant.role_label, sender_name: view.agreement.sender_name || view.agreement.sender_email })}
            {role !== 'delegator' && ` · ${todo.length ? tr('esign.signPage.lengthRequiredFieldValueLeft', { length: todo.length, value: todo.length === 1 ? '' : 's' }) : tr('esign.signPage.allRequiredFieldsDone')}`}
          </p>
        </div>
        {busy === 'save' && <LoaderCircle size={16} className="animate-spin text-muted" aria-label={tr('esign.signPage.saving')} />}
        <Button variant="ghost" size="sm" leftIcon={<Ban />} onClick={() => setDeclining(true)}>
          {tr('esign.signPage.decline')}
        </Button>
        {view.participant.can_delegate && (
          <Button variant="ghost" size="sm" leftIcon={<Forward />} onClick={() => setDelegating(true)}>
            {tr('esign.signPage.delegate')}
          </Button>
        )}
        {role !== 'delegator' &&
          (todo.length > 0 ? (
            <Button size="sm" rightIcon={<ArrowRight />} onClick={goNext}>
              {tr('esign.signPage.nextRequiredField')}
            </Button>
          ) : (
            <Button size="sm" loading={busy === 'submit'} disabled={needsSignature} onClick={() => void submit()} leftIcon={<CircleCheck />}>
              {ACTION_LABEL[role] ?? tr('esign.signPage.finish')}
            </Button>
          ))}
      </div>
      {role === 'delegator' && <p className="rounded-lg border border-border bg-surface px-3 py-2 text-sm">{tr('esign.signPage.youAreAskedToForward')}</p>}
      <ol className="flex flex-wrap gap-2 text-xs" aria-label={tr('esign.signPage.signingProgress')}>
        {view.progress.map((p, i) => (
          <li key={i} className={clsx('rounded-full border px-2 py-1', p.me ? 'border-brand-500 text-fg' : 'border-border text-muted')}>
            {p.name} · {p.status === 'signed' || p.status === 'approved' ? 'done' : p.current ? 'now' : 'waiting'}
          </li>
        ))}
      </ol>
      <div className="mx-auto max-w-4xl space-y-4">
        {view.agreement.pages.map(([pw, ph], i) => (
          <RecipientPage
            key={i}
            token={token}
            headers={headers}
            page={i + 1}
            pw={pw}
            ph={ph}
            mine={mine.filter((f) => f.page === i + 1)}
            others={view.others.filter((f) => f.page === i + 1)}
            values={values}
            errors={errors}
            refs={refs}
            onValue={(id, v, persist = true) => {
              setValues((x) => ({ ...x, [id]: v }))
              if (persist) void save({ [id]: v })
            }}
            onSign={setPad}
            onAttach={async (f, file) => {
              setBusy('save')
              try {
                const r = await signUploadAttachment(token, session, f.id, file)
                setValues((x) => ({ ...x, [f.id]: r.value }))
              } catch (e) {
                toast.error(tr('common.uploadFailed'), errorMessage(e))
              } finally {
                setBusy(null)
              }
            }}
          />
        ))}
      </div>
      <SignaturePad
        key={pad?.id ?? 'none'}
        open={!!pad}
        kind={pad?.type === 'initials' ? 'initials' : pad?.type === 'stamp' ? 'stamp' : 'signature'}
        defaultName={view.participant.name}
        onClose={() => setPad(null)}
        onDone={(v: SignatureValue) => {
          const f = pad
          setPad(null)
          if (f) void save({ [f.id]: v })
        }}
      />
      <DeclineDialog open={declining} onClose={() => setDeclining(false)} token={token} session={session} onDeclined={() => onEnded({ code: 'declined', message: tr('esign.signPage.youDeclinedThisDocumentThe'), download: false })} />
      <DelegateDialog open={delegating} onClose={() => setDelegating(false)} token={token} session={session} onDone={(email) => onEnded({ code: 'delegated', message: tr('esign.signPage.weSentTheDocumentTo', { email }), download: false })} />
    </div>
  )
}

function RecipientPage({
  token,
  headers,
  page,
  pw,
  ph,
  mine,
  others,
  values,
  errors,
  refs,
  onValue,
  onSign,
  onAttach,
}: {
  token: string
  headers?: Record<string, string>
  page: number
  pw: number
  ph: number
  mine: RecipientField[]
  others: RecipientField[]
  values: Values
  errors: Record<string, string>
  refs: React.MutableRefObject<Record<string, HTMLElement | null>>
  onValue: (id: string, v: Values[string], persist?: boolean) => void
  onSign: (f: RecipientField) => void
  onAttach: (f: RecipientField, file: File) => void
}) {
  const tr = useT()
  const box = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(0)
  const [visible, setVisible] = useState(page <= 2)
  const { url, error } = useBlobUrl(visible ? signPagePath(token, page, 1.75) : null, headers)
  useEffect(() => {
    const el = box.current
    if (!el) return
    const ro = new ResizeObserver(() => setWidth(el.clientWidth))
    ro.observe(el)
    setWidth(el.clientWidth)
    const io = new IntersectionObserver((en) => en.some((e) => e.isIntersecting) && setVisible(true), { rootMargin: '800px' })
    io.observe(el)
    return () => {
      ro.disconnect()
      io.disconnect()
    }
  }, [])
  const s = width / pw || 1
  const pos = (f: RecipientField) => ({ left: f.rect[0] * s, top: f.rect[1] * s, width: (f.rect[2] - f.rect[0]) * s, height: (f.rect[3] - f.rect[1]) * s })
  const fs = (f: RecipientField) => Math.max(9, Math.min(16, (f.font_size || (f.rect[3] - f.rect[1]) * 0.62) * s))

  return (
    <div ref={box} className="relative w-full overflow-hidden rounded-lg border border-border bg-white shadow-sm" style={{ aspectRatio: `${pw} / ${ph}` }}>
      {url ? <img src={url} alt={tr('esign.signPage.pagePage', { page })} className="absolute inset-0 h-full w-full select-none" draggable={false} /> : error ? <div className="absolute inset-0 grid place-items-center text-sm text-red-600">{error}</div> : <Skeleton className="absolute inset-0 rounded-none" />}
      {others.map((f) => (
        <OtherValue key={f.id} f={f} style={pos(f)} fontSize={fs(f)} headers={headers} />
      ))}
      {mine.map((f) => {
        const v = values[f.id]
        const err = errors[f.id]
        const common = {
          ref: (el: HTMLElement | null) => {
            refs.current[f.id] = el
          },
          'aria-label': `${f.label || FIELD_LABEL[f.type]}${f.required ? ' (required)' : ''}`,
          'aria-invalid': err ? true : undefined,
          title: err || f.label || FIELD_LABEL[f.type],
        }
        const ring = clsx('absolute rounded-[3px] border-2 focus-visible:outline-2 focus-visible:outline-brand-500', err ? 'border-red-500 bg-red-50/70' : filled(f, v) ? 'border-emerald-500/70 bg-emerald-50/30' : f.required ? 'border-amber-500 bg-amber-50/70' : 'border-sky-400 bg-sky-50/60')
        if (f.type === 'signature' || f.type === 'initials' || f.type === 'stamp') {
          const img = v && typeof v === 'object' && 'image_url' in v ? (v as ImageValue).image_url : null
          return (
            <button key={f.id} type="button" {...common} onClick={() => onSign(f)} className={clsx(ring, 'flex items-center justify-center overflow-hidden text-xs font-semibold text-amber-800')} style={pos(f)}>
              {img ? <SignedImage path={img} headers={headers} /> : <span>{f.type === 'initials' ? tr('esign.signPage.initial') : f.type === 'stamp' ? tr('common.stamp') : tr('esign.signPage.signHere')}</span>}
            </button>
          )
        }
        if (f.type === 'checkbox')
          return (
            <input key={f.id} type="checkbox" {...common} ref={common.ref as React.Ref<HTMLInputElement>} checked={v === true} onChange={(e) => onValue(f.id, e.target.checked)} className={clsx(ring, 'm-0 cursor-pointer accent-brand-600')} style={pos(f)} />
          )
        if (f.type === 'dropdown')
          return (
            <select key={f.id} {...common} ref={common.ref as React.Ref<HTMLSelectElement>} value={typeof v === 'string' ? v : ''} onChange={(e) => onValue(f.id, e.target.value)} className={clsx(ring, 'px-1 text-[#0f1752]')} style={{ ...pos(f), fontSize: fs(f) }}>
              <option value="">{tr('esign.signPage.choose')}</option>
              {f.options.map((o) => (
                <option key={o}>{o}</option>
              ))}
            </select>
          )
        if (f.type === 'radio')
          return (
            <div key={f.id} role="radiogroup" {...common} ref={common.ref as React.Ref<HTMLDivElement>} tabIndex={-1} className={clsx(ring, 'flex flex-col justify-around px-1')} style={pos(f)}>
              {f.options.map((o) => (
                <label key={o} className="flex items-center gap-1 text-[#0f1752]" style={{ fontSize: Math.min(fs(f), ((f.rect[3] - f.rect[1]) * s) / Math.max(1, f.options.length) - 2) }}>
                  <input type="radio" name={f.id} checked={v === o} onChange={() => onValue(f.id, o)} className="accent-brand-600" /> {o}
                </label>
              ))}
            </div>
          )
        if (f.type === 'attachment') {
          const meta = v && typeof v === 'object' && 'name' in v ? (v as { name?: string }).name : null
          return (
            <label key={f.id} className={clsx(ring, 'flex cursor-pointer items-center gap-1 overflow-hidden px-1 text-xs text-[#0f1752] focus-within:outline-2 focus-within:outline-brand-500')} style={pos(f)} title={common.title}>
              <Paperclip size={12} aria-hidden="true" /> <span className="truncate">{meta ?? tr('esign.signPage.attachAFile')}</span>
              <input type="file" className="sr-only" aria-label={common['aria-label']} ref={common.ref as React.Ref<HTMLInputElement>} onChange={(e) => e.target.files?.[0] && onAttach(f, e.target.files[0])} />
            </label>
          )
        }
        if (f.type === 'date_signed')
          return (
            <div key={f.id} className="absolute flex items-center rounded-[3px] border border-dashed border-sky-400 px-1 text-[#0f1752]/70" style={{ ...pos(f), fontSize: fs(f) }} title={tr('esign.signPage.filledInAutomaticallyWhenYou')}>
              {new Date().toLocaleDateString()}
            </div>
          )
        return (
          <input
            key={f.id}
            {...common}
            ref={common.ref as React.Ref<HTMLInputElement>}
            type={f.type === 'email' || f.validation.format === 'email' ? 'email' : 'text'}
            value={typeof v === 'string' ? v : ''}
            maxLength={f.validation.max_len ?? 2000}
            placeholder={f.label || FIELD_LABEL[f.type]}
            onChange={(e) => onValue(f.id, e.target.value, false)}
            onBlur={(e) => onValue(f.id, e.target.value)}
            className={clsx(ring, 'px-1 text-[#0f1752] placeholder:text-amber-700/60')}
            style={{ ...pos(f), fontSize: fs(f) }}
          />
        )
      })}
    </div>
  )
}

function SignedImage({ path, headers }: { path: string; headers?: Record<string, string> }) {
  const tr = useT()
  const { url } = useBlobUrl(path, headers)
  return url ? <img src={url} alt={tr('esign.signPage.yourSignature')} className="h-full w-full object-contain" /> : <LoaderCircle size={14} className="animate-spin" aria-hidden="true" />
}

function OtherValue({ f, style, fontSize, headers }: { f: RecipientField; style: React.CSSProperties; fontSize: number; headers?: Record<string, string> }) {
  const tr = useT()
  const v = f.value
  const img = v && typeof v === 'object' && 'image_url' in v ? (v as ImageValue).image_url : null
  const { url } = useBlobUrl(img, headers)
  return (
    <div className="pointer-events-none absolute flex items-center overflow-hidden text-[#0f1752]" style={{ ...style, fontSize }} aria-label={tr('esign.signPage.valueCompletedByAnotherParticipant', { value: FIELD_LABEL[f.type] })}>
      {img ? url && <img src={url} alt="" className="h-full w-full object-contain" /> : f.type === 'checkbox' ? (v === 'true' ? '✓' : '') : typeof v === 'string' ? v : ''}
    </div>
  )
}

function DeclineDialog({ open, onClose, token, session, onDeclined }: { open: boolean; onClose: () => void; token: string; session: string | null; onDeclined: () => void }) {
  const tr = useT()
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  return (
    <Dialog open={open} onClose={onClose} title={tr('esign.signPage.declineToSign')} description={tr('esign.signPage.theAgreementStopsForEveryone')}>
      <div className="space-y-3 p-5">
        <FormRow label={tr('esign.signPage.reasonSharedWithTheSender')} htmlFor="esign-decline">
          <textarea id="esign-decline" rows={3} className={textareaCls} value={reason} maxLength={2000} onChange={(e) => setReason(e.target.value)} data-autofocus />
        </FormRow>
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onClose}>
            {tr('esign.signPage.goBack')}
          </Button>
          <Button
            variant="danger"
            loading={busy}
            onClick={async () => {
              setBusy(true)
              try {
                await signDecline(token, session, reason)
                onClose()
                onDeclined()
              } catch (e) {
                toast.error(tr('esign.signPage.couldNotDecline'), errorMessage(e))
              } finally {
                setBusy(false)
              }
            }}
          >
            {tr('esign.signPage.decline')}
          </Button>
        </div>
      </div>
    </Dialog>
  )
}

function DelegateDialog({ open, onClose, token, session, onDone }: { open: boolean; onClose: () => void; token: string; session: string | null; onDone: (email: string) => void }) {
  const tr = useT()
  const [email, setEmail] = useState('')
  const [name, setName] = useState('')
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  return (
    <Dialog open={open} onClose={onClose} title={tr('esign.signPage.delegateToSomeoneElse')} description={tr('esign.signPage.theyGetTheirOwnLink')}>
      <form
        className="space-y-3 p-5"
        onSubmit={async (e) => {
          e.preventDefault()
          setBusy(true)
          try {
            await signDelegate(token, session, email.trim(), name.trim(), reason)
            onClose()
            onDone(email.trim())
          } catch (err) {
            toast.error(tr('esign.signPage.couldNotDelegate'), errorMessage(err))
          } finally {
            setBusy(false)
          }
        }}
      >
        <FormRow label={tr('common.email')} htmlFor="esign-del-email">
          <input id="esign-del-email" type="email" required className={inputCls} value={email} onChange={(e) => setEmail(e.target.value)} data-autofocus />
        </FormRow>
        <FormRow label={tr('common.name')} htmlFor="esign-del-name">
          <input id="esign-del-name" className={inputCls} value={name} onChange={(e) => setName(e.target.value)} />
        </FormRow>
        <FormRow label={tr('esign.signPage.reason')} htmlFor="esign-del-reason">
          <input id="esign-del-reason" className={inputCls} value={reason} onChange={(e) => setReason(e.target.value)} />
        </FormRow>
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onClose}>
            {tr('common.cancel')}
          </Button>
          <Button type="submit" loading={busy} leftIcon={<Forward />}>
            {tr('esign.signPage.delegate')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

/**
 * Download of the finished document. Strongly authenticated links (access code, one-time code, account)
 * need a verified session; when it has lapsed the recipient verifies again right here.
 */
function SignedDownload({ token, session, auth, onSession }: { token: string; session: string | null; auth?: SignAuthRequired; onSession: (s: string) => void }) {
  const tr = useT()
  const [busy, setBusy] = useState(false)
  const [verify, setVerify] = useState<SignAuthRequired | null>(null)

  const run = async (s: string | null) => {
    setBusy(true)
    try {
      await downloadFile(signDownloadPath(token), 'signed.pdf', s ? { 'X-Esign-Session': s } : undefined)
    } catch (e) {
      const needs = e instanceof ApiError && e.status === 401 ? downloadAuth(e.data) ?? auth : undefined
      if (needs) setVerify(needs)
      else toast.error(tr('common.downloadFailed'), errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  if (verify)
    return (
      <div className="mt-5 text-left">
        <p className="mb-3 text-sm text-muted">{tr('esign.signPage.forYourSecurityVerifyYour')}</p>
        <AuthStep
          token={token}
          view={verify}
          onSession={(s) => {
            onSession(s)
            setVerify(null)
            void run(s)
          }}
        />
      </div>
    )
  return (
    <Button className="mt-5" leftIcon={<Download />} loading={busy} onClick={() => void run(session)}>
      {tr('esign.signPage.downloadTheSignedDocument')}
    </Button>
  )
}

function DoneScreen({ token, done, session, onSession }: { token: string; done: { agreement_status: string; download_available: boolean; redirect_url?: string }; session: string | null; onSession: (s: string) => void }) {
  const tr = useT()
  const complete = done.agreement_status === 'completed'
  const redirect = safeRedirect(done.redirect_url)
  const [seconds, setSeconds] = useState(8)
  const [stay, setStay] = useState(false)
  useEffect(() => {
    if (!redirect || stay) return
    if (seconds <= 0) {
      window.location.assign(redirect)
      return
    }
    const t = setTimeout(() => setSeconds((n) => n - 1), 1000)
    return () => clearTimeout(t)
  }, [redirect, seconds, stay])
  return (
    <Card padding="lg" className="mx-auto max-w-lg text-center">
      <div className="mx-auto mb-3 grid size-12 place-items-center rounded-full bg-emerald-100 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300">
        <CircleCheck aria-hidden="true" />
      </div>
      <h1 className="text-xl font-semibold">{tr('esign.signPage.youreDone')}</h1>
      <p className="mt-1 text-sm text-muted">
        {complete ? tr('esign.signPage.everyoneHasFinishedWeEmailed') : tr('esign.signPage.thanksWeWillEmailYou')}
      </p>
      {done.download_available && <SignedDownload token={token} session={session} onSession={onSession} />}
      {redirect && (
        <p className="mt-4 text-xs text-muted" aria-live="polite">
          {stay ? '' : seconds > 0 ? tr('esign.signPage.takingYouToHostIn', { host: new URL(redirect).host, seconds }) : tr('esign.signPage.redirecting')}
          <a href={redirect} rel="noopener noreferrer" className="font-medium text-brand-700 underline dark:text-brand-300">
            {tr('esign.signPage.continueNow')}
          </a>{' '}
          {!stay && seconds > 0 && (
            <button type="button" className="underline" onClick={() => setStay(true)}>
              {tr('esign.signPage.stayHere')}
            </button>
          )}
        </p>
      )}
    </Card>
  )
}
