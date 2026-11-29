/**
 * Sign with a certificate (Digital ID): the page layer that draws the signature box or picks an
 * empty signature field, the toolbar row, and the signing dialog (ID, password, reason, location,
 * appearance, certify with DocMDP, timestamp, LTV) that posts /api/certs/sign or /certify and
 * reloads the tab with the signed version.
 */
import clsx from 'clsx'
import { FileKey2, PenLine, ShieldCheck, Upload } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { getJson, uploadFiles, type ToolResult, runTool } from '../../lib/api'
import { useT } from '../../lib/i18n'
import { cssRectToPdf, pdfRectToCss, roundRect, type CssRect, type PageGeom } from '../coords'
import { blockedByPendingEdits, errorText, runServerChange } from '../docSwap'
import { useLocalSignatures } from '../hooks/useLocalSignatures'
import { useViewer } from '../store'
import type { PointT } from '../types'
import { refreshSignatures } from '../signatures'
import { btnCls, btnPrimaryCls, Dialog, inputCls, Spinner, Toggle } from './ui'

// ---- page layer ---------------------------------------------------------------------------------

export function CertSignLayer({ page, geom, cssW, cssH }: { page: number; geom: PageGeom; cssW: number; cssH: number }) {
  const t = useT()
  const details = useViewer((s) => s.fieldDetails.fields)
  const empty = useMemo(() => details.filter((f) => f.page === page && f.type === 'signature' && !f.signed), [details, page])
  const ref = useRef<HTMLDivElement>(null)
  const [drag, setDrag] = useState<{ start: PointT; cur: PointT } | null>(null)
  const local = (e: React.PointerEvent): PointT => {
    const r = ref.current!.getBoundingClientRect()
    return [Math.max(0, Math.min(cssW, e.clientX - r.left)), Math.max(0, Math.min(cssH, e.clientY - r.top))]
  }
  const box = (a: PointT, b: PointT): CssRect => ({ left: Math.min(a[0], b[0]), top: Math.min(a[1], b[1]), width: Math.abs(b[0] - a[0]), height: Math.abs(b[1] - a[1]) })
  const open = (target: { rect?: [number, number, number, number]; fieldName?: string }) => {
    if (blockedByPendingEdits()) return
    const s = useViewer.getState()
    s.setDesign({ certTarget: { page, ...target } })
    s.setDialog('cert-sign')
  }
  return (
    <div
      ref={ref}
      className="absolute inset-0 z-[3] cursor-crosshair"
      onPointerDown={(e) => {
        if (e.button !== 0 || e.target !== e.currentTarget) return
        e.currentTarget.setPointerCapture(e.pointerId)
        const p = local(e)
        setDrag({ start: p, cur: p })
      }}
      onPointerMove={(e) => drag && setDrag({ ...drag, cur: local(e) })}
      onPointerUp={() => {
        const d = drag
        setDrag(null)
        if (!d) return
        const r = box(d.start, d.cur)
        if (r.width < 12 || r.height < 8) {
          useViewer.getState().notify('info', t('cs.drawBigger'))
          return
        }
        open({ rect: roundRect(cssRectToPdf(geom, r)) })
      }}
      onPointerCancel={() => setDrag(null)}
    >
      {empty.map((f) => {
        const c = pdfRectToCss(geom, f.rect)
        return (
          <button
            key={`${f.name}-${f.widget}`}
            type="button"
            className="v-cert-field"
            style={{ left: c.left, top: c.top, width: c.width, height: c.height }}
            onPointerDown={(e) => e.stopPropagation()}
            onClick={() => open({ fieldName: f.name })}
            aria-label={t('cs.signField', { name: f.name })}
          >
            <PenLine size={12} /> <span className="truncate">{f.name}</span>
          </button>
        )
      })}
      {drag && <div className="v-design-draft" style={box(drag.start, drag.cur)} />}
    </div>
  )
}

export function CertifyBar({ row }: { row: string }) {
  const t = useT()
  const btn = 'inline-flex h-7 shrink-0 items-center gap-1 rounded-md border border-neutral-300 px-2 hover:bg-neutral-50 dark:border-neutral-600 dark:hover:bg-neutral-800'
  return (
    <div className={row}>
      <ShieldCheck size={15} className="shrink-0 text-brand-600" />
      <span className="shrink-0 font-medium">{t('cs.title')}</span>
      <button
        type="button"
        className={btn}
        onClick={() => {
          if (blockedByPendingEdits()) return
          const s = useViewer.getState()
          s.setDesign({ certTarget: { page: s.currentPage, invisible: true } })
          s.setDialog('cert-sign')
        }}
      >
        {t('cs.invisible')}
      </button>
      <button type="button" className={btn} onClick={() => useViewer.getState().setSidebar(true, 'signatures')}>
        {t('sg.title')}
      </button>
      <span className="truncate text-neutral-400">{t('cs.hint')}</span>
    </div>
  )
}

// ---- dialog -------------------------------------------------------------------------------------

interface DigitalId {
  id: string
  name: string
  common_name: string | null
  email: string | null
  issuer: string
  not_after: string | null
  expired: boolean
  is_default: boolean
  self_signed: boolean
}

type Level = 'no-changes' | 'form-fill' | 'form-fill-and-annotations'

export function CertSignDialog({ onClose }: { onClose: () => void }) {
  const t = useT()
  const target = useViewer((s) => s.certTarget)
  const { signatures } = useLocalSignatures()
  const [ids, setIds] = useState<DigitalId[] | null>(null)
  const [idsError, setIdsError] = useState<string | null>(null)
  const [tsaDefault, setTsaDefault] = useState<string | null>(null)
  const [source, setSource] = useState<'store' | 'file'>('store')
  const [idSel, setIdSel] = useState('')
  const [p12, setP12] = useState<{ id: string; name: string } | null>(null)
  const [password, setPassword] = useState('')
  const [reason, setReason] = useState('')
  const [location, setLocation] = useState('')
  const [contact, setContact] = useState('')
  const [show, setShow] = useState({ show_name: true, show_date: true, show_reason: true, show_location: false, show_distinguished_name: false })
  const [graphic, setGraphic] = useState<'none' | 'logo' | 'handwritten'>('none')
  const [logo, setLogo] = useState<{ id: string; name: string } | null>(null)
  const [handPick, setHand] = useState<string>('')
  const hand = handPick || signatures[0]?.file_id || ''
  const [certify, setCertify] = useState(false)
  const [level, setLevel] = useState<Level>('form-fill')
  const [tsa, setTsa] = useState(false)
  const [tsaUrl, setTsaUrl] = useState('')
  const [ltv, setLtv] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const p12Ref = useRef<HTMLInputElement>(null)
  const logoRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    getJson<{ ids: DigitalId[]; default: string | null }>('/api/certs/ids')
      .then((r) => {
        setIds(r.ids)
        setIdSel(r.default ?? r.ids[0]?.id ?? '')
        if (!r.ids.length) setSource('file')
      })
      .catch((e) => {
        setIds([])
        setSource('file')
        setIdsError(errorText(e))
      })
    getJson<{ tsa_url: string | null }>('/api/certs/config')
      .then((r) => {
        setTsaDefault(r.tsa_url)
        if (r.tsa_url) setTsa(true)
      })
      .catch(() => undefined)
  }, [])

  if (!target) return null
  const visible = !target.invisible
  const canSign = !busy && password.length > 0 && (source === 'store' ? !!idSel : !!p12) && (!tsa || !!(tsaUrl.trim() || tsaDefault))

  const upload = async (file: File | undefined, set: (v: { id: string; name: string }) => void) => {
    if (!file) return
    try {
      const [out] = await uploadFiles([file])
      set({ id: out.file_id, name: file.name })
    } catch (e) {
      setError(errorText(e))
    }
  }

  const submit = async () => {
    setError(null)
    setBusy(true)
    const body: Record<string, unknown> = {
      password,
      visible,
      page: target.page,
      reason: reason || null,
      location: location || null,
      contact: contact || null,
      appearance: {
        ...show,
        show_logo: graphic !== 'none',
        logo_file_id: graphic === 'logo' ? logo?.id ?? null : graphic === 'handwritten' ? hand || null : null,
      },
      timestamp_url: tsa ? tsaUrl.trim() || null : 'none',
      ltv,
      profile: tsa ? 'pades-t' : 'pades-b',
    }
    if (source === 'store') body.id = idSel
    else body.p12_file_id = p12?.id
    if (target.rect && visible) body.rect = target.rect
    if (target.fieldName) body.field_name = target.fieldName
    if (certify) body.level = level
    const r = await runServerChange(
      (fid, pw) => runTool(certify ? '/api/certs/certify' : '/api/certs/sign', { ...body, file_id: fid, file_password: pw ?? null }) as Promise<ToolResult>,
      { label: certify ? 'cs.busyCertify' : 'cs.busySign', success: certify ? t('cs.certified') : t('cs.signed'), contentChanged: true },
    )
    setBusy(false)
    if (!r) {
      setError(t('cs.failed'))
      return
    }
    setPassword('')
    const s = useViewer.getState()
    s.setDesign({ certTarget: null })
    s.setMode('select')
    s.setSidebar(true, 'signatures')
    refreshSignatures()
    onClose()
  }

  const where = target.fieldName ? t('cs.whereField', { name: target.fieldName, page: target.page }) : visible ? t('cs.whereRect', { page: target.page }) : t('cs.whereInvisible')
  const chk = (k: keyof typeof show, label: string) => (
    <label className="flex items-center gap-1.5">
      <input type="checkbox" className="accent-brand-600" checked={show[k]} onChange={(e) => setShow({ ...show, [k]: e.target.checked })} />
      {label}
    </label>
  )
  const sel = ids?.find((x) => x.id === idSel)

  return (
    <Dialog
      title={certify ? t('cs.titleCertify') : t('cs.title')}
      onClose={onClose}
      width="max-w-xl"
      footer={
        <>
          <span className="me-auto text-xs text-neutral-500">{where}</span>
          <button type="button" className={btnCls} onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="button" className={btnPrimaryCls} disabled={!canSign} onClick={() => void submit()}>
            {busy ? <Spinner className="h-3.5 w-3.5 border-white/40 border-t-white" /> : <FileKey2 size={15} />}
            {certify ? t('cs.certifyBtn') : t('cs.signBtn')}
          </button>
        </>
      }
    >
      <form
        className="space-y-4 text-sm"
        onSubmit={(e) => {
          e.preventDefault()
          if (canSign) void submit()
        }}
      >
        <fieldset className="space-y-2">
          <legend className="mb-1 text-xs font-semibold uppercase tracking-wide text-neutral-500">{t('cs.digitalId')}</legend>
          <div role="radiogroup" className="flex gap-3 text-xs">
            <label className="flex items-center gap-1.5">
              <input type="radio" className="accent-brand-600" checked={source === 'store'} disabled={!ids?.length} onChange={() => setSource('store')} />
              {t('cs.fromStore')}
            </label>
            <label className="flex items-center gap-1.5">
              <input type="radio" className="accent-brand-600" checked={source === 'file'} onChange={() => setSource('file')} />
              {t('cs.fromFile')}
            </label>
          </div>
          {source === 'store' ? (
            ids == null ? (
              <p className="text-xs text-neutral-400">{t('pn.loading')}</p>
            ) : (
              <>
                <select className={inputCls} value={idSel} onChange={(e) => setIdSel(e.target.value)} aria-label={t('cs.digitalId')}>
                  {ids.map((x) => (
                    <option key={x.id} value={x.id}>
                      {x.name || x.common_name || x.id}
                      {x.is_default ? ` (${t('common.default')})` : ''}
                      {x.expired ? ` — ${t('cs.expired')}` : ''}
                    </option>
                  ))}
                </select>
                {sel && (
                  <p className="text-[11px] text-neutral-500">
                    {t('cs.issuedBy', { issuer: sel.self_signed ? t('cs.selfSigned') : sel.issuer })}
                    {sel.not_after ? ` · ${t('cs.validUntil', { date: new Date(sel.not_after).toLocaleDateString() })}` : ''}
                  </p>
                )}
              </>
            )
          ) : (
            <div className="flex items-center gap-2">
              <input ref={p12Ref} type="file" accept=".p12,.pfx" className="hidden" onChange={(e) => void upload(e.target.files?.[0], setP12)} />
              <button type="button" className={btnCls} onClick={() => p12Ref.current?.click()}>
                <Upload size={14} /> {p12 ? p12.name : t('cs.chooseP12')}
              </button>
            </div>
          )}
          {idsError && <p className="text-[11px] text-amber-700 dark:text-amber-300">{t('cs.idsUnavailable')}</p>}
          <label className="flex flex-col gap-1 text-xs">
            <span className="font-medium">{t('cs.password')}</span>
            <input type="password" autoComplete="off" className={inputCls} value={password} onChange={(e) => setPassword(e.target.value)} autoFocus />
          </label>
        </fieldset>

        <fieldset className="grid grid-cols-1 gap-2 sm:grid-cols-3">
          <legend className="mb-1 text-xs font-semibold uppercase tracking-wide text-neutral-500">{t('cs.details')}</legend>
          <label className="flex flex-col gap-1 text-xs">
            <span className="font-medium">{t('cs.reason')}</span>
            <input className={inputCls} list="cs-reasons" value={reason} onChange={(e) => setReason(e.target.value)} />
            <datalist id="cs-reasons">
              <option value={t('cs.reason.approve')} />
              <option value={t('cs.reason.author')} />
              <option value={t('cs.reason.reviewed')} />
              <option value={t('cs.reason.agree')} />
            </datalist>
          </label>
          <label className="flex flex-col gap-1 text-xs">
            <span className="font-medium">{t('cs.location')}</span>
            <input className={inputCls} value={location} onChange={(e) => setLocation(e.target.value)} />
          </label>
          <label className="flex flex-col gap-1 text-xs">
            <span className="font-medium">{t('cs.contact')}</span>
            <input className={inputCls} value={contact} onChange={(e) => setContact(e.target.value)} />
          </label>
        </fieldset>

        {visible && (
          <fieldset className="space-y-2 text-xs">
            <legend className="mb-1 text-xs font-semibold uppercase tracking-wide text-neutral-500">{t('cs.appearance')}</legend>
            <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-3">
              {chk('show_name', t('cs.showName'))}
              {chk('show_date', t('cs.showDate'))}
              {chk('show_reason', t('cs.showReason'))}
              {chk('show_location', t('cs.showLocation'))}
              {chk('show_distinguished_name', t('cs.showDn'))}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium">{t('cs.graphic')}</span>
              <select aria-label={t('cs.graphic')} className={clsx(inputCls, 'h-8 w-auto py-0 text-xs')} value={graphic} onChange={(e) => setGraphic(e.target.value as typeof graphic)}>
                <option value="none">{t('cs.graphicNone')}</option>
                <option value="handwritten" disabled={!signatures.length}>
                  {t('cs.graphicHand')}
                </option>
                <option value="logo">{t('cs.graphicLogo')}</option>
              </select>
              {graphic === 'handwritten' && (
                <div className="flex gap-1.5">
                  {signatures.slice(0, 4).map((sg) => (
                    <button key={sg.id} type="button" aria-pressed={hand === sg.file_id} onClick={() => setHand(sg.file_id)} className={clsx('h-9 w-20 rounded border bg-white p-0.5', hand === sg.file_id ? 'border-brand-500 ring-2 ring-brand-500/30' : 'border-neutral-200 dark:border-neutral-700')}>
                      <img src={sg.preview} alt={sg.label} className="h-full w-full object-contain" />
                    </button>
                  ))}
                </div>
              )}
              {graphic === 'logo' && (
                <>
                  <input ref={logoRef} type="file" accept="image/png,image/jpeg" className="hidden" onChange={(e) => void upload(e.target.files?.[0], setLogo)} />
                  <button type="button" className={clsx(btnCls, 'h-8 text-xs')} onClick={() => logoRef.current?.click()}>
                    <Upload size={13} /> {logo ? logo.name : t('cs.chooseImage')}
                  </button>
                </>
              )}
            </div>
          </fieldset>
        )}

        <fieldset className="space-y-2 text-xs">
          <legend className="mb-1 text-xs font-semibold uppercase tracking-wide text-neutral-500">{t('cs.options')}</legend>
          <Toggle checked={certify} onChange={setCertify} label={t('cs.certify')} />
          {certify && (
            <select className={clsx(inputCls, 'text-xs')} value={level} onChange={(e) => setLevel(e.target.value as Level)} aria-label={t('cs.allowed')}>
              <option value="no-changes">{t('cs.level.none')}</option>
              <option value="form-fill">{t('cs.level.fill')}</option>
              <option value="form-fill-and-annotations">{t('cs.level.annots')}</option>
            </select>
          )}
          <Toggle checked={tsa} onChange={setTsa} label={t('cs.timestamp')} />
          {tsa && (
            <label className="flex flex-col gap-1">
              <span className="text-neutral-500">{tsaDefault ? t('cs.tsaDefault', { url: tsaDefault }) : t('cs.tsaNone')}</span>
              <input className={clsx(inputCls, 'text-xs')} value={tsaUrl} placeholder={tsaDefault ?? 'https://freetsa.org/tsr'} onChange={(e) => setTsaUrl(e.target.value)} aria-label={t('cs.tsaUrl')} />
            </label>
          )}
          <Toggle checked={ltv} onChange={setLtv} label={t('cs.ltv')} />
          {ltv && <p className="text-neutral-500">{t('cs.ltvHint')}</p>}
        </fieldset>
        {error && <p className="rounded bg-red-50 px-2 py-1.5 text-xs text-red-700 dark:bg-red-950/40 dark:text-red-300">{error}</p>}
      </form>
    </Dialog>
  )
}
