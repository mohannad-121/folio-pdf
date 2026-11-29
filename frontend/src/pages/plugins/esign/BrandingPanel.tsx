/**
 * E-sign branding: the logo, company name, accent colour, email footer and the page recipients
 * land on after signing. Personal branding, or (for organization owners and admins) branding every
 * member's agreements use.
 */
import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { Building2, ImageIcon, Palette, ShieldCheck, Trash, Upload, User } from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, Card, Segmented, Skeleton, toast } from '../../../components/ui'
import { brandLogoSrc, brandStyle, errorMessage, getBranding, putBranding, safeRedirect, uploadLogo, type BrandingIn, type BrandingRecord, type BrandingState } from './esignApi'
import { ErrorNote, FormRow, inputCls, PageHeader, SubNav, textareaCls } from './ui'
import { useT } from '../../../lib/i18n'

type Scope = { kind: 'personal' } | { kind: 'org'; orgId: string }

const SWATCHES = ['#2563eb', '#0f766e', '#7c3aed', '#be123c', '#c2410c', '#1f2937']

function draftOf(b: BrandingRecord | null): Omit<BrandingIn, 'scope' | 'org_id'> {
  return {
    company_name: b?.company_name ?? '',
    accent_color: b?.accent_color ?? '',
    email_footer: b?.email_footer ?? '',
    redirect_url: b?.redirect_url ?? '',
    logo_file_key: b?.logo_file_key ?? '',
  }
}

export default function BrandingPanel() {
  const t = useT()
  const [state, setState] = useState<BrandingState | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [scope, setScope] = useState<Scope>({ kind: 'personal' })

  const load = useCallback(
    () =>
      getBranding().then(
        (s) => {
          setState(s)
          setError(null)
        },
        (e: unknown) => setError(errorMessage(e)),
      ),
    [],
  )
  useEffect(() => {
    void load()
  }, [load])

  const org = scope.kind === 'org' ? state?.orgs.find((o) => o.org_id === scope.orgId) : undefined
  const record = scope.kind === 'personal' ? (state?.personal ?? null) : (org?.branding ?? null)
  const editable = scope.kind === 'personal' || !!org?.can_edit

  return (
    <div className="mx-auto max-w-5xl px-4 py-8 sm:py-10">
      <PageHeader eyebrow={t('common.eSignatures')} title={t('common.branding')} description={t('esign.brandingPanel.makeSigningPagesAndEmails')} back={{ to: '/esign', label: t('esign.brandingPanel.agreements') }} />
      <SubNav />
      {error && <ErrorNote className="mb-4">{error}</ErrorNote>}
      {!state ? (
        <Skeleton className="h-96 w-full rounded-2xl" />
      ) : (
        <>
          {state.orgs.length > 0 && (
            <Segmented<string>
              className="mb-4"
              aria-label={t('esign.brandingPanel.whoseBranding')}
              value={scope.kind === 'personal' ? 'personal' : scope.orgId}
              onChange={(v) => setScope(v === 'personal' ? { kind: 'personal' } : { kind: 'org', orgId: v })}
              options={[
                { value: 'personal', label: t('esign.brandingPanel.personal'), icon: <User size={14} aria-hidden="true" /> },
                ...state.orgs.map((o) => ({ value: o.org_id, label: o.org_name, icon: <Building2 size={14} aria-hidden="true" /> })),
              ]}
            />
          )}
          {state.effective.scope === 'org' && scope.kind === 'personal' && (
            <p className="mb-4 rounded-lg border border-sky-300 bg-sky-50 px-3 py-2 text-sm text-sky-900 dark:border-sky-500/40 dark:bg-sky-500/10 dark:text-sky-200">
              {t('esign.brandingPanel.yourOrganizationsBrandingIsUsed')}
            </p>
          )}
          <Editor
            key={scope.kind === 'personal' ? 'personal' : scope.orgId}
            scope={scope}
            initial={record}
            editable={editable}
            onSaved={() => {
              toast.success(t('esign.brandingPanel.brandingSaved'))
              void load()
            }}
          />
        </>
      )}
    </div>
  )
}

function Editor({ scope, initial, editable, onSaved }: { scope: Scope; initial: BrandingRecord | null; editable: boolean; onSaved: () => void }) {
  const t = useT()
  const uid = useId()
  const [draft, setDraft] = useState(() => draftOf(initial))
  const [logoUrl, setLogoUrl] = useState<string | null>(initial?.logo_url || null)
  const [busy, setBusy] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const set = (p: Partial<typeof draft>) => setDraft((d) => ({ ...d, ...p }))

  const colorOk = !draft.accent_color || /^#[0-9a-f]{6}$/i.test(draft.accent_color)
  const redirectOk = !draft.redirect_url || !!safeRedirect(draft.redirect_url)

  const onLogo = async (f: File | undefined) => {
    if (!f) return
    if (!/^image\/(png|jpeg)$/.test(f.type)) {
      setError(t('esign.brandingPanel.useAPngOrJpeg'))
      return
    }
    if (f.size > 1024 * 1024) {
      setError(t('esign.brandingPanel.theLogoCanBeAt'))
      return
    }
    setUploading(true)
    setError(null)
    try {
      const r = await uploadLogo(f)
      set({ logo_file_key: r.logo_file_key })
      setLogoUrl(r.logo_url)
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setUploading(false)
      if (fileRef.current) fileRef.current.value = ''
    }
  }

  const save = async () => {
    setBusy(true)
    setError(null)
    try {
      await putBranding({ ...draft, scope: scope.kind, org_id: scope.kind === 'org' ? scope.orgId : null })
      onSaved()
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  const logo = brandLogoSrc(logoUrl)
  return (
    <div className="grid gap-6 lg:grid-cols-[1fr_22rem]">
      <Card padding="lg" className="space-y-4">
        {!editable && <p className="text-sm text-muted">{t('esign.brandingPanel.onlyOrganizationOwnersAndAdmins')}</p>}
        {error && <ErrorNote>{error}</ErrorNote>}
        <fieldset disabled={!editable} className="space-y-4 disabled:opacity-70">
          <div>
            <span className="mb-1 block text-xs font-medium text-muted">{t('common.logo')}</span>
            <div className="flex flex-wrap items-center gap-3">
              <span className="grid h-14 w-40 place-items-center overflow-hidden rounded-lg border border-dashed border-border-strong bg-surface-2">
                {logo ? <img src={logo} alt={t('esign.brandingPanel.currentLogo')} className="max-h-12 max-w-36 object-contain" /> : <ImageIcon className="text-muted" aria-hidden="true" />}
              </span>
              <input ref={fileRef} type="file" accept="image/png,image/jpeg" className="sr-only" tabIndex={-1} aria-hidden="true" onChange={(e) => void onLogo(e.target.files?.[0])} />
              <Button size="sm" variant="secondary" leftIcon={<Upload />} loading={uploading} onClick={() => fileRef.current?.click()}>
                {logo ? t('common.replace') : t('common.upload')}
              </Button>
              {logo && (
                <Button
                  size="sm"
                  variant="ghost"
                  leftIcon={<Trash />}
                  onClick={() => {
                    set({ logo_file_key: '' })
                    setLogoUrl(null)
                  }}
                >
                  {t('common.remove')}
                </Button>
              )}
              <span className="text-xs text-muted">{t('esign.brandingPanel.pngOrJpegUpTo')}</span>
            </div>
          </div>
          <FormRow label={t('esign.brandingPanel.companyName')} htmlFor={`${uid}-co`}>
            <input id={`${uid}-co`} className={inputCls} value={draft.company_name} maxLength={200} onChange={(e) => set({ company_name: e.target.value })} placeholder={t('esign.brandingPanel.acmeInc')} />
          </FormRow>
          <div>
            <label htmlFor={`${uid}-color`} className="mb-1 block text-xs font-medium text-muted">
              {t('esign.brandingPanel.accentColour')}
            </label>
            <div className="flex flex-wrap items-center gap-2">
              {SWATCHES.map((c) => (
                <button key={c} type="button" aria-label={t('esign.brandingPanel.useC', { c })} aria-pressed={draft.accent_color.toLowerCase() === c} onClick={() => set({ accent_color: c })} className={clsx('size-7 rounded-full border-2 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-500', draft.accent_color.toLowerCase() === c ? 'border-fg' : 'border-transparent')} style={{ background: c }} />
              ))}
              <input type="color" aria-label={t('esign.brandingPanel.pickAColour')} className="size-8 cursor-pointer rounded border border-border bg-transparent" value={colorOk && draft.accent_color ? draft.accent_color : '#2563eb'} onChange={(e) => set({ accent_color: e.target.value })} />
              <input id={`${uid}-color`} className={clsx(inputCls, 'w-28 font-mono')} value={draft.accent_color} maxLength={7} placeholder="#2563eb" onChange={(e) => set({ accent_color: e.target.value.trim() })} aria-invalid={!colorOk} />
              {draft.accent_color && (
                <Button size="xs" variant="ghost" onClick={() => set({ accent_color: '' })}>
                  {t('common.default')}
                </Button>
              )}
            </div>
            {!colorOk && <p className="mt-1 text-xs text-red-600">{t('esign.brandingPanel.useAHexColourLike')}</p>}
          </div>
          <FormRow label={t('esign.brandingPanel.emailFooter')} htmlFor={`${uid}-footer`} hint={t('esign.brandingPanel.addedToEveryInvitationReminder')}>
            <textarea id={`${uid}-footer`} rows={3} className={textareaCls} value={draft.email_footer} maxLength={1000} onChange={(e) => set({ email_footer: e.target.value })} placeholder={t('esign.brandingPanel.acmeInc1MainStreet')} />
          </FormRow>
          <FormRow label={t('esign.brandingPanel.afterSigningSendRecipientsTo')} htmlFor={`${uid}-redirect`} hint={t('esign.brandingPanel.anHttpsAddressSuchAs')}>
            <input id={`${uid}-redirect`} type="url" className={inputCls} value={draft.redirect_url} maxLength={2000} onChange={(e) => set({ redirect_url: e.target.value })} placeholder="https://example.com/thanks" aria-invalid={!redirectOk} />
          </FormRow>
          {!redirectOk && <p className="-mt-2 text-xs text-red-600">{t('esign.brandingPanel.onlyHttpAndHttpsAddresses')}</p>}
        </fieldset>
        {editable && (
          <div className="flex justify-end">
            <Button leftIcon={<Palette />} loading={busy} disabled={!colorOk || !redirectOk} onClick={() => void save()}>
              {t('esign.brandingPanel.saveBranding')}
            </Button>
          </div>
        )}
      </Card>
      <Preview company={draft.company_name} accent={colorOk ? draft.accent_color : ''} logo={logo} footer={draft.email_footer} scope={scope} />
    </div>
  )
}

function Preview({ company, accent, logo, footer, scope }: { company: string; accent: string; logo: string | null; footer: string; scope: Scope }) {
  const t = useT()
  return (
    <div className="space-y-2" aria-label={t('common.preview')}>
      <div className="flex items-center gap-2 text-xs font-medium text-muted">
        {t('common.preview')} <Badge>{scope.kind === 'org' ? t('common.organization') : t('esign.brandingPanel.personal')}</Badge>
      </div>
      <div className="overflow-hidden rounded-2xl border border-border bg-surface-2 shadow-sm" style={brandStyle(accent) as React.CSSProperties | undefined}>
        <div className="flex items-center gap-2 border-b-2 border-b-brand-600 bg-surface px-3 py-2 text-xs font-semibold">
          {logo ? <img src={logo} alt="" className="h-6 max-w-28 object-contain" /> : <ShieldCheck size={14} className="text-brand-600" aria-hidden="true" />}
          <span className="truncate">{company || (logo ? '' : 'AM PDF Editor')}</span>
          <span className="font-normal text-muted">{t('esign.brandingPanel.secureSigning')}</span>
        </div>
        <div className="space-y-2 p-3">
          <div className="h-24 rounded-lg bg-surface" />
          <div className="flex justify-end">
            <span className="rounded-md bg-brand-600 px-3 py-1.5 text-xs font-medium text-white">{t('esign.brandingPanel.finishSigning')}</span>
          </div>
        </div>
      </div>
      <div className="rounded-2xl border border-border bg-surface p-3 text-xs">
        <p className="mb-2 text-muted">{t('esign.brandingPanel.invitationEmail')}</p>
        <div className="mb-2 border-b-2 border-b-brand-600 pb-2 font-semibold" style={brandStyle(accent) as React.CSSProperties | undefined}>
          {company || t('common.yourName')}
        </div>
        <p>{t('esign.brandingPanel.helloAnaYouHaveA')}</p>
        <span className="mt-2 inline-block rounded-md px-3 py-1.5 font-medium text-white" style={{ background: accent || '#2563eb' }}>
          {t('esign.brandingPanel.reviewAndSign')}
        </span>
        {footer && <p className="mt-3 border-t border-border pt-2 whitespace-pre-wrap text-muted">{footer}</p>}
      </div>
    </div>
  )
}
