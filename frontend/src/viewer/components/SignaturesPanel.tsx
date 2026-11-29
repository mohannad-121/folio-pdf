/**
 * Signatures panel (Acrobat's Signature panel): POST /api/certs/verify for the open version, one
 * card per signature with its status, signer, signing and timestamp time, certification level,
 * changes made after signing and LTV. Validate all, view the signed version (the revision as its
 * own document in a new tab), certificate details and "trust this signer".
 */
import clsx from 'clsx'
import { BadgeCheck, ChevronDown, ExternalLink, FileSignature, Fingerprint, LocateFixed, RefreshCw, ShieldAlert, ShieldCheck, ShieldQuestion, ShieldX, UserCheck } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { deleteFile, postJson, runTool, type FileOut } from '../../lib/api'
import { useT, type MessageKey } from '../../lib/i18n'
import type { VerifiedSignature } from '../designTypes'
import { onlineChecksEnabled, refreshSignatures, setOnlineChecks, verify } from '../signatures'
import { errorText } from '../docSwap'
import { useShell } from '../shell'
import { useViewer } from '../store'
import { PanelEmpty, PanelError, PanelLoading, PanelTitle } from './panelUi'
import { btnCls, Dialog } from './ui'

function when(iso: string | null | undefined): string | null {
  if (!iso) return null
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString()
}

function StatusIcon({ sig, size = 18 }: { sig: VerifiedSignature; size?: number }) {
  if (sig.status === 'pass') return <ShieldCheck size={size} className="shrink-0 text-emerald-600 dark:text-emerald-400" aria-hidden />
  if (sig.status === 'fail') return <ShieldX size={size} className="shrink-0 text-red-600 dark:text-red-400" aria-hidden />
  if (sig.intact && sig.valid && !sig.trusted) return <ShieldQuestion size={size} className="shrink-0 text-amber-600 dark:text-amber-400" aria-hidden />
  return <ShieldAlert size={size} className="shrink-0 text-amber-600 dark:text-amber-400" aria-hidden />
}

function statusKey(sig: VerifiedSignature): MessageKey {
  if (sig.status === 'pass') return 'sg.valid'
  if (sig.status === 'fail') return 'sg.invalid'
  if (sig.intact && sig.valid && !sig.trusted) return 'sg.unknown'
  return 'sg.warn'
}

export default function SignaturesPanel() {
  const t = useT()
  const fileId = useViewer((s) => s.fileId)
  const check = useViewer((s) => s.signatureCheck)
  const [online, setOnline] = useState(onlineChecksEnabled())
  const [details, setDetails] = useState<VerifiedSignature | null>(null)

  useEffect(() => {
    // A check still loading for an older version of the file (re-keyed by a stamp, format,
    // signing...) is stale: its result is dropped, so verify the current version now.
    if (fileId && check.fileId !== fileId) void verify(fileId)
  }, [fileId, check.fileId])

  const data = check.fileId === fileId ? check.data : null
  const sigs = data?.signatures ?? []
  return (
    <div className="text-xs">
      <PanelTitle title={t('sg.title')} count={data ? sigs.length : undefined}>
        <button type="button" aria-label={t('sg.validateAll')} title={t('sg.validateAll')} onClick={refreshSignatures} disabled={check.status === 'loading'} className="rounded p-1 text-neutral-400 hover:text-neutral-700 disabled:opacity-40 dark:hover:text-neutral-200">
          <RefreshCw size={13} className={clsx(check.status === 'loading' && 'animate-spin motion-reduce:animate-none')} />
        </button>
      </PanelTitle>
      {check.status === 'loading' && !data && <PanelLoading />}
      {check.status === 'error' && <PanelError text={t('sg.error', { error: check.error ?? '' })} onRetry={refreshSignatures} />}
      {data && (
        <>
          <div className={clsx('m-3 flex items-start gap-2 rounded-lg border px-2.5 py-2', !sigs.length ? 'border-neutral-200 dark:border-neutral-800' : data.document.all_valid ? 'border-emerald-200 bg-emerald-50 text-emerald-900 dark:border-emerald-900/60 dark:bg-emerald-950/30 dark:text-emerald-200' : 'border-amber-200 bg-amber-50 text-amber-900 dark:border-amber-900/60 dark:bg-amber-950/30 dark:text-amber-200')} role="status">
            {sigs.length ? data.document.all_valid ? <BadgeCheck size={16} className="mt-px shrink-0" /> : <ShieldAlert size={16} className="mt-px shrink-0" /> : null}
            <div className="min-w-0">
              <p className="font-medium">{!sigs.length ? t('sg.none') : data.document.all_valid ? t('sg.allValid') : t('sg.someProblems')}</p>
              {data.document.certified && <p className="mt-0.5">{t('sg.certifiedDoc', { level: t(levelKey(data.document.certification_level)) })}</p>}
              <p className="mt-0.5 text-[11px] opacity-80">{t('sg.revisions', { count: data.document.total_revisions })}</p>
            </div>
          </div>
          <label className="mx-3 mb-2 flex items-center gap-1.5 text-[11px] text-neutral-500">
            <input
              type="checkbox"
              className="accent-brand-600"
              checked={online}
              onChange={(e) => {
                setOnlineChecks(e.target.checked)
                setOnline(e.target.checked)
                refreshSignatures()
              }}
            />
            {t('sg.online')}
          </label>
          {!sigs.length && (
            <PanelEmpty icon={<FileSignature size={18} />} text={t('sg.noneHint')}>
              <button type="button" className={clsx(btnCls, 'h-7 px-2 text-xs')} onClick={() => useViewer.getState().setMode('certify')}>
                {t('cs.title')}
              </button>
            </PanelEmpty>
          )}
          <ul className="space-y-2 px-3 pb-3">
            {sigs.map((sig) => (
              <SignatureCard key={`${sig.field_name}-${sig.revision}`} sig={sig} total={data.document.total_revisions} onDetails={() => setDetails(sig)} />
            ))}
          </ul>
        </>
      )}
      {details && <CertificateDialog sig={details} onClose={() => setDetails(null)} />}
    </div>
  )
}

function levelKey(level: string | null | undefined): MessageKey {
  return level === 'no-changes' ? 'cs.level.none' : level === 'form-fill-and-annotations' ? 'cs.level.annots' : 'cs.level.fill'
}

function kindKey(kind: VerifiedSignature['kind']): MessageKey {
  return kind === 'certification' ? 'sg.kind.certification' : kind === 'document-timestamp' ? 'sg.kind.timestamp' : 'sg.kind.approval'
}

function SignatureCard({ sig, total, onDetails }: { sig: VerifiedSignature; total: number; onDetails: () => void }) {
  const t = useT()
  const navigate = useNavigate()
  const [open, setOpen] = useState(sig.status !== 'pass')
  const [busy, setBusy] = useState<string | null>(null)
  const field = useViewer((s) => s.fieldDetails.fields.find((f) => f.name === sig.field_name))
  const mods = sig.modifications_after_signing ?? []

  const viewSigned = async () => {
    const s = useViewer.getState()
    if (!s.fileId) return
    setBusy('view')
    try {
      const r = await runTool('/api/certs/revisions/extract', { file_id: s.fileId, index: sig.revision, password: s.password ?? null })
      const out = r.outputs[0]
      if (!out) throw new Error(t('viewer.signaturesPanel.noOutput'))
      useShell.getState().openTab(out.file_id, { title: t('sg.signedVersionTitle', { name: sig.signer ?? sig.field_name, rev: sig.revision }) })
      navigate(`/view/${out.file_id}`)
    } catch (e) {
      s.notify('error', errorText(e))
    } finally {
      setBusy(null)
    }
  }

  const trust = async () => {
    const s = useViewer.getState()
    if (!s.fileId) return
    setBusy('trust')
    try {
      // Take only this signature's signer certificate, so trusting one card never also
      // trusts the document's other signers.
      const cert = await postJson<FileOut>(`/api/files/${encodeURIComponent(s.fileId)}/signer-certificate`, { field_name: sig.field_name, password: s.password ?? null })
      let r
      try {
        r = await runTool('/api/certs/trust', { cert_file_id: cert.file_id, trust: { signatures: true, certified_documents: sig.kind === 'certification' } })
      } finally {
        void deleteFile(cert.file_id).catch(() => {})
      }
      const added = (r.data?.added as unknown[] | undefined)?.length ?? 0
      s.notify(added ? 'success' : 'info', added ? t('sg.trusted', { count: added }) : t('sg.alreadyTrusted'))
      for (const w of r.warnings ?? []) s.notify('warning', w)
      refreshSignatures()
    } catch (e) {
      s.notify('error', errorText(e))
    } finally {
      setBusy(null)
    }
  }

  const row = (label: string, value: React.ReactNode) =>
    value == null || value === '' ? null : (
      <>
        <dt className="text-neutral-500">{label}</dt>
        <dd className="min-w-0 break-words">{value}</dd>
      </>
    )
  const yesNo = (b: boolean | null | undefined) => (b == null ? null : b ? t('sg.yes') : t('sg.no'))

  return (
    <li className="rounded-lg border border-neutral-200 dark:border-neutral-800">
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="flex w-full items-start gap-2 px-2.5 py-2 text-start">
        <StatusIcon sig={sig} />
        <span className="min-w-0 flex-1">
          <span className="block truncate font-medium text-neutral-900 dark:text-neutral-100">{sig.signer || sig.name || t('sg.unknownSigner')}</span>
          <span className="block text-[11px] text-neutral-500">
            {t(statusKey(sig))} · {t(kindKey(sig.kind))}
          </span>
          {when(sig.signing_time) && <span className="block text-[11px] text-neutral-400">{when(sig.signing_time)}</span>}
        </span>
        <ChevronDown size={14} className={clsx('mt-0.5 shrink-0 text-neutral-400 transition-transform motion-reduce:transition-none', !open && '-rotate-90 rtl:rotate-90')} />
      </button>
      {open && (
        <div className="space-y-2 border-t border-neutral-100 px-2.5 py-2 dark:border-neutral-800">
          <dl className="grid grid-cols-[auto_1fr] gap-x-2 gap-y-1 text-[11px]">
            {row(t('sg.field'), sig.field_name)}
            {row(t('sg.revision'), t('sg.revOf', { rev: sig.revision, total }))}
            {row(t('cs.reason'), sig.reason)}
            {row(t('cs.location'), sig.location)}
            {row(t('cs.contact'), sig.contact)}
            {row(t('sg.intact'), yesNo(sig.intact))}
            {row(t('sg.trustedRow'), yesNo(sig.trusted))}
            {sig.kind === 'certification' && row(t('sg.certLevel'), t(levelKey(sig.certification_level)))}
            {row(t('sg.timestamp'), sig.timestamp_time ? `${when(sig.timestamp_time)}${sig.timestamp_authority ? ` · ${sig.timestamp_authority}` : ''}${sig.timestamp_trusted === false ? ` (${t('sg.untrustedTsa')})` : ''}` : t('sg.noTimestamp'))}
            {row(t('sg.ltv'), sig.ltv_enabled ? t('sg.ltvYes') : t('sg.ltvNo'))}
            {row(t('sg.coverage'), sig.entire_file ? t('sg.entireFile') : t('sg.partial'))}
          </dl>
          {mods.length > 0 && (
            <div>
              <p className="mb-0.5 font-medium">{t('sg.changesAfter', { count: mods.length })}</p>
              <ul className="space-y-0.5 text-[11px]">
                {mods.map((m) => (
                  <li key={m.revision} className={clsx('flex items-center gap-1', m.allowed === false ? 'text-red-600 dark:text-red-400' : 'text-neutral-600 dark:text-neutral-400')}>
                    <span className="tabular-nums">#{m.revision}</span>
                    <span className="truncate">
                      {m.signed_by ? t('sg.signedBy', { name: m.signed_by }) : m.kind}
                      {m.allowed === false ? ` — ${t('sg.notAllowed')}` : ''}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {!!sig.changed_form_fields?.length && <p className="text-[11px] text-neutral-500">{t('sg.changedFields', { fields: sig.changed_form_fields.join(', ') })}</p>}
          {sig.trust_note && !sig.trusted && <p className="rounded bg-amber-50 px-2 py-1 text-[11px] text-amber-900 dark:bg-amber-950/40 dark:text-amber-200">{sig.trust_note}</p>}
          {!!sig.errors?.length && (
            <ul className="list-disc space-y-0.5 ps-4 text-[11px] text-red-700 dark:text-red-300">
              {sig.errors.map((e) => (
                <li key={e}>{e}</li>
              ))}
            </ul>
          )}
          <div className="flex flex-wrap gap-1">
            {field && (
              <button type="button" className={clsx(btnCls, 'h-7 px-2 text-[11px]')} onClick={() => useViewer.getState().focusRect(field.page, field.rect)}>
                <LocateFixed size={12} /> {t('sg.goTo')}
              </button>
            )}
            {!sig.entire_file && (
              <button type="button" className={clsx(btnCls, 'h-7 px-2 text-[11px]')} disabled={!!busy} onClick={() => void viewSigned()}>
                <ExternalLink size={12} /> {t('sg.viewSigned')}
              </button>
            )}
            <button type="button" className={clsx(btnCls, 'h-7 px-2 text-[11px]')} onClick={onDetails}>
              <Fingerprint size={12} /> {t('sg.certDetails')}
            </button>
            {!sig.trusted && sig.intact && (
              <button type="button" className={clsx(btnCls, 'h-7 px-2 text-[11px]')} disabled={!!busy} onClick={() => void trust()}>
                <UserCheck size={12} /> {t('sg.trust')}
              </button>
            )}
          </div>
        </div>
      )}
    </li>
  )
}

function CertificateDialog({ sig, onClose }: { sig: VerifiedSignature; onClose: () => void }) {
  const t = useT()
  const row = (label: string, value: React.ReactNode) =>
    value == null || value === '' ? null : (
      <>
        <dt className="text-neutral-500">{label}</dt>
        <dd className="min-w-0 break-words font-mono text-[11px]">{value}</dd>
      </>
    )
  return (
    <Dialog title={t('sg.certDetails')} onClose={onClose} width="max-w-lg">
      <div className="space-y-4 text-xs">
        <div className="flex items-center gap-2">
          <StatusIcon sig={sig} size={22} />
          <div>
            <p className="text-sm font-semibold">{sig.signer || t('sg.unknownSigner')}</p>
            <p className="text-neutral-500">{t(statusKey(sig))}</p>
          </div>
        </div>
        <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1.5">
          {row(t('sg.subject'), sig.certificate_subject)}
          {row(t('sg.issuer'), sig.self_signed ? `${sig.issuer ?? ''} (${t('cs.selfSigned')})` : sig.issuer)}
          {row(t('sg.serial'), sig.serial)}
          {row(t('sg.validAtSigning'), sig.cert_valid_at_signing == null ? null : sig.cert_valid_at_signing ? t('sg.yes') : t('sg.no'))}
          {row(t('sg.algorithm'), sig.md_algorithm)}
          {row(t('sg.subfilter'), sig.subfilter)}
          {row(t('sg.modLevel'), sig.modification_level)}
        </dl>
        {!!sig.chain?.length && (
          <div>
            <p className="mb-1 font-medium">{t('sg.chain')}</p>
            <ol className="space-y-1">
              {sig.chain.map((c, i) => (
                <li key={`${i}-${c}`} className="rounded border border-neutral-200 px-2 py-1 font-mono text-[11px] dark:border-neutral-700" style={{ marginInlineStart: i * 10 }}>
                  {c}
                </li>
              ))}
            </ol>
          </div>
        )}
        {sig.summary && <p className="rounded bg-neutral-50 px-2 py-1.5 font-mono text-[11px] text-neutral-600 dark:bg-neutral-800 dark:text-neutral-300">{sig.summary}</p>}
      </div>
    </Dialog>
  )
}
