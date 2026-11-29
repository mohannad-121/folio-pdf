/**
 * Link properties (Acrobat's Link Properties): what the link does and how it looks.
 *
 * Kinds: web address; a page of this document (whole page, or a position and zoom); a named
 * destination (listed from GET /api/navigation/destinations); another file (path or URL, at a page or
 * a destination there, optionally in a new window); an e-mail (to, subject, body -> mailto:).
 * Appearance: border width / style / colour and the click highlight. Used for new `link` ops and for
 * existing links (editing one queues a replacement op).
 */
import clsx from 'clsx'
import { AtSign, FileSymlink, Globe, Hash, Navigation } from 'lucide-react'
import { useEffect, useState } from 'react'
import { getDestinations, type NamedDestination } from '../api'
import { linkIsComplete, linkKindOf, linkSummary } from '../ops'
import { useViewer } from '../store'
import type { LinkBorderStyle, LinkHighlight, LinkKind, LinkSpec, PdfLink } from '../types'
import { ColorSwatches, Field, Toggle, inputCls } from './ui'
import { translate, useT } from '../../lib/i18n'

const KINDS: { v: LinkKind; label: string; icon: React.ReactNode }[] = [
  { v: 'uri', get label() { return translate('viewer.linkPropertiesEditor.webPage') }, icon: <Globe size={14} /> },
  { v: 'page', get label() { return translate('viewer.linkPropertiesEditor.pageInThisDocument') }, icon: <Navigation size={14} /> },
  { v: 'named', get label() { return translate('viewer.linkPropertiesEditor.namedDestination') }, icon: <Hash size={14} /> },
  { v: 'file', get label() { return translate('viewer.linkPropertiesEditor.anotherFile') }, icon: <FileSymlink size={14} /> },
  { v: 'email', get label() { return translate('viewer.linkPropertiesEditor.eMail') }, icon: <AtSign size={14} /> },
]
const BORDER_STYLES: { v: LinkBorderStyle; label: string }[] = [
  { v: 'solid', get label() { return translate('viewer.linkPropertiesEditor.solid') } },
  { v: 'dashed', get label() { return translate('viewer.linkPropertiesEditor.dashed') } },
  { v: 'underline', get label() { return translate('common.underline') } },
  { v: 'beveled', get label() { return translate('viewer.linkPropertiesEditor.beveled') } },
  { v: 'inset', get label() { return translate('viewer.linkPropertiesEditor.inset') } },
]
const HIGHLIGHTS: { v: LinkHighlight; label: string }[] = [
  { v: 'none', get label() { return translate('common.none') } },
  { v: 'invert', get label() { return translate('viewer.linkPropertiesEditor.invert') } },
  { v: 'outline', get label() { return translate('viewer.linkPropertiesEditor.outline') } },
  { v: 'push', get label() { return translate('viewer.linkPropertiesEditor.push') } },
]
const LINK_COLORS = ['#000000', '#1f3df5', '#2563eb', '#e11d48', '#16a34a', '#7c3aed', '#525252']

/** `mailto:` URI -> address, subject and body. */
export function parseMailto(uri: string): Pick<LinkSpec, 'email' | 'subject' | 'body'> {
  const rest = uri.replace(/^mailto:/i, '')
  const [to, query = ''] = rest.split('?', 2)
  const params = new URLSearchParams(query.replace(/\+/g, '%2B'))
  const dec = (s: string) => {
    try {
      return decodeURIComponent(s)
    } catch {
      return s
    }
  }
  return { email: dec(to), subject: params.get('subject') ?? undefined, body: params.get('body')?.replace(/\r\n/g, '\n') ?? undefined }
}

/** Editable spec of an existing link (GET /api/edit/links). */
export function linkSpecFromPdfLink(l: PdfLink): LinkSpec {
  const look: LinkSpec = {
    border_width: l.border_width ?? 0,
    border_style: l.border_style ?? 'solid',
    color: l.color ?? undefined,
    highlight: l.highlight ?? 'invert',
  }
  const uri = l.uri ?? undefined
  switch (l.kind) {
    case 'email':
      return { ...look, kind: 'email', ...(uri ? parseMailto(uri) : {}) }
    case 'goto':
      return {
        ...look,
        kind: 'page',
        target_page: l.target_page ?? 1,
        zoom_mode: l.zoom_mode ?? 'fit',
        // keep an XYZ destination's position and zoom when only the appearance is edited
        ...(l.zoom_mode === 'xyz' ? { dest_left: l.dest_left ?? undefined, dest_top: l.dest_top ?? undefined, zoom: l.zoom ?? undefined } : {}),
      }
    case 'named':
      return { ...look, kind: 'named', name: l.name ?? '' }
    case 'gotor':
    case 'launch':
      return { ...look, kind: 'file', file: l.file ?? '', target_page: l.target_page ?? undefined, remote_name: l.remote_name, new_window: l.new_window }
    default:
      if (uri && /^mailto:/i.test(uri)) return { ...look, kind: 'email', ...parseMailto(uri) }
      if (l.name && !uri) return { ...look, kind: 'named', name: l.name }
      return { ...look, kind: 'uri', uri: uri ?? '' }
  }
}

/** `spec` switched to another kind, dropping the fields of the old one. */
export function withLinkKind(spec: LinkSpec, kind: LinkKind): LinkSpec {
  const { border_width, border_style, color, highlight } = spec
  const out: LinkSpec = { kind, border_width, border_style, color, highlight }
  if (kind === 'uri') out.uri = spec.kind === 'uri' ? spec.uri : ''
  if (kind === 'page') out.target_page = spec.target_page ?? 1
  if (kind === 'named') out.name = spec.name ?? ''
  if (kind === 'file') out.file = spec.file ?? ''
  if (kind === 'email') Object.assign(out, { email: spec.email ?? '', subject: spec.subject, body: spec.body })
  return out
}

/** Whether a spec has what the server needs to create the link (empty links are not saved). */
export const linkComplete = linkIsComplete

function useDestinations(enabled: boolean): { list: NamedDestination[]; status: 'idle' | 'loading' | 'ready' | 'error' } {
  const fileId = useViewer((s) => s.fileId)
  const password = useViewer((s) => s.password)
  const [state, setState] = useState<{ key: string | null; list: NamedDestination[]; status: 'idle' | 'loading' | 'ready' | 'error' }>({ key: null, list: [], status: 'idle' })
  const key = enabled && fileId ? fileId : null
  if (state.key !== key) setState({ key, list: [], status: key ? 'loading' : 'idle' })
  useEffect(() => {
    if (!key) return
    let live = true
    getDestinations(key, password)
      .then((list) => live && setState({ key, list, status: 'ready' }))
      .catch(() => live && setState({ key, list: [], status: 'error' }))
    return () => {
      live = false
    }
  }, [key, password])
  return { list: state.list, status: state.status }
}

export default function LinkPropertiesEditor({ value, onChange, compact }: { value: LinkSpec; onChange: (next: LinkSpec) => void; compact?: boolean }) {
  const t = useT()
  const pageCount = useViewer((s) => s.info?.page_count ?? 1)
  const kind = linkKindOf(value)
  const dests = useDestinations(kind === 'named')
  const set = (patch: Partial<LinkSpec>) => onChange({ ...value, kind, ...patch })
  const num = (v: string): number | undefined => (v.trim() === '' || !Number.isFinite(Number(v)) ? undefined : Number(v))
  const width = value.border_width ?? 0

  return (
    <div className="space-y-3">
      <fieldset>
        <legend className="mb-1 text-xs font-medium text-neutral-600 dark:text-neutral-400">{t('viewer.linkPropertiesEditor.linkAction')}</legend>
        <div className="grid grid-cols-1 gap-1" role="radiogroup" aria-label={t('viewer.linkPropertiesEditor.linkAction')}>
          {KINDS.map((k) => (
            <button
              key={k.v}
              type="button"
              role="radio"
              aria-checked={kind === k.v}
              onClick={() => kind !== k.v && onChange(withLinkKind(value, k.v))}
              className={clsx('flex items-center gap-2 rounded-md border px-2 py-1 text-start text-xs transition', kind === k.v ? 'border-brand-500 bg-brand-50 text-brand-700 dark:bg-brand-900/40 dark:text-brand-200' : 'border-neutral-200 hover:bg-neutral-50 dark:border-neutral-700 dark:hover:bg-neutral-800')}
            >
              {k.icon}
              {k.label}
            </button>
          ))}
        </div>
      </fieldset>

      {kind === 'uri' && (
        <Field label={t('viewer.linkPropertiesEditor.webAddress')}>
          <input type="url" inputMode="url" autoComplete="off" value={value.uri ?? ''} onChange={(e) => set({ uri: e.target.value })} placeholder="https://example.com" className={inputCls} />
        </Field>
      )}

      {kind === 'page' && (
        <>
          <Field label={t('viewer.linkPropertiesEditor.page1Pagecount', { pageCount })} inline>
            <input type="number" min={1} max={pageCount} value={value.target_page ?? ''} onChange={(e) => set({ target_page: num(e.target.value) ? Math.min(pageCount, Math.max(1, Math.floor(num(e.target.value)!))) : undefined })} className={clsx(inputCls, 'w-20')} />
          </Field>
          <Field label={t('common.view')}>
            <select value={value.zoom_mode ?? 'fit'} onChange={(e) => set({ zoom_mode: e.target.value as 'fit' | 'xyz' })} className={inputCls}>
              <option value="fit">{t('common.fitPage')}</option>
              <option value="xyz">{t('viewer.linkPropertiesEditor.positionAndZoom')}</option>
            </select>
          </Field>
          {value.zoom_mode === 'xyz' && (
            <div className="grid grid-cols-3 gap-1.5">
              <label className="text-[11px] text-neutral-500">
                {t('viewer.linkPropertiesEditor.leftPt')}
                <input type="number" value={value.dest_left ?? ''} onChange={(e) => set({ dest_left: num(e.target.value) })} className={clsx(inputCls, 'mt-0.5')} />
              </label>
              <label className="text-[11px] text-neutral-500">
                {t('viewer.linkPropertiesEditor.topPt')}
                <input type="number" value={value.dest_top ?? ''} onChange={(e) => set({ dest_top: num(e.target.value) })} className={clsx(inputCls, 'mt-0.5')} />
              </label>
              <label className="text-[11px] text-neutral-500">
                {t('viewer.linkPropertiesEditor.zoom')}
                <input type="number" min={0} max={6400} placeholder={t('viewer.linkPropertiesEditor.keepPlaceholder')} value={value.zoom ? Math.round(value.zoom * 100) : ''} onChange={(e) => set({ zoom: num(e.target.value) ? num(e.target.value)! / 100 : undefined })} className={clsx(inputCls, 'mt-0.5')} />
              </label>
            </div>
          )}
        </>
      )}

      {kind === 'named' && (
        <Field label={t('viewer.linkPropertiesEditor.destination')}>
          {dests.status === 'ready' && dests.list.length > 0 ? (
            <select value={value.name ?? ''} onChange={(e) => set({ name: e.target.value })} className={inputCls}>
              <option value="">{t('viewer.linkPropertiesEditor.chooseADestination')}</option>
              {dests.list.map((d) => (
                <option key={d.name} value={d.name}>
                  {d.name}
                  {d.page ? t('viewer.linkPropertiesEditor.pagePage', { page: d.page }) : ''}
                </option>
              ))}
            </select>
          ) : (
            <>
              <input value={value.name ?? ''} onChange={(e) => set({ name: e.target.value })} placeholder={t('viewer.linkPropertiesEditor.destinationName')} className={inputCls} />
              <p className="mt-1 text-[11px] text-neutral-500">{dests.status === 'loading' ? t('viewer.linkPropertiesEditor.loadingDestinations') : dests.status === 'error' ? t('viewer.linkPropertiesEditor.couldNotListTheDestinations') : t('viewer.linkPropertiesEditor.thisDocumentHasNoNamed')}</p>
            </>
          )}
        </Field>
      )}

      {kind === 'file' && (
        <>
          <Field label={t('viewer.linkPropertiesEditor.filePathOrUrl')}>
            <input value={value.file ?? ''} onChange={(e) => set({ file: e.target.value })} placeholder={t('viewer.linkPropertiesEditor.appendixPdfOrHttps')} className={inputCls} />
          </Field>
          <div className="grid grid-cols-2 gap-1.5">
            <label className="text-[11px] text-neutral-500">
              {t('common.page')}
              <input type="number" min={1} value={value.target_page ?? ''} disabled={!!value.remote_name} onChange={(e) => set({ target_page: num(e.target.value) })} className={clsx(inputCls, 'mt-0.5')} placeholder="1" />
            </label>
            <label className="text-[11px] text-neutral-500">
              {t('viewer.linkPropertiesEditor.orDestination')}
              <input value={value.remote_name ?? ''} onChange={(e) => set({ remote_name: e.target.value || undefined })} className={clsx(inputCls, 'mt-0.5')} placeholder={t('viewer.linkPropertiesEditor.namePlaceholder')} />
            </label>
          </div>
          <Toggle checked={!!value.new_window} onChange={(b) => set({ new_window: b })} label={t('viewer.linkPropertiesEditor.openInANewWindow')} />
        </>
      )}

      {kind === 'email' && (
        <>
          <Field label={t('viewer.linkPropertiesEditor.to')}>
            <input type="email" autoComplete="off" value={value.email ?? ''} onChange={(e) => set({ email: e.target.value, uri: undefined })} placeholder="name@example.com" className={inputCls} />
          </Field>
          <Field label={t('viewer.linkPropertiesEditor.subject')}>
            <input value={value.subject ?? ''} onChange={(e) => set({ subject: e.target.value || undefined, uri: undefined })} className={inputCls} />
          </Field>
          <Field label={t('common.message')}>
            <textarea rows={3} value={value.body ?? ''} onChange={(e) => set({ body: e.target.value || undefined, uri: undefined })} className={inputCls} />
          </Field>
        </>
      )}

      {!compact && (
        <fieldset className="space-y-2 border-t border-neutral-200 pt-2 dark:border-neutral-800">
          <legend className="text-xs font-medium text-neutral-600 dark:text-neutral-400">{t('viewer.linkPropertiesEditor.appearance')}</legend>
          <Field label={width ? t('viewer.linkPropertiesEditor.borderWidthPt', { width }) : t('viewer.linkPropertiesEditor.borderInvisible')}>
            <input type="range" min={0} max={6} step={0.5} value={width} onChange={(e) => set({ border_width: Number(e.target.value) })} className="accent-brand-600" aria-label={t('viewer.linkPropertiesEditor.borderWidth')} />
          </Field>
          {width > 0 && (
            <>
              <Field label={t('viewer.linkPropertiesEditor.lineStyle')}>
                <select value={value.border_style ?? 'solid'} onChange={(e) => set({ border_style: e.target.value as LinkBorderStyle })} className={inputCls}>
                  {BORDER_STYLES.map((b) => (
                    <option key={b.v} value={b.v}>
                      {b.label}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label={t('common.colour')}>
                <ColorSwatches colors={LINK_COLORS} value={value.color ?? '#000000'} onChange={(c) => set({ color: c })} size="sm" />
              </Field>
            </>
          )}
          <Field label={t('viewer.linkPropertiesEditor.highlightWhenClicked')}>
            <select value={value.highlight ?? 'invert'} onChange={(e) => set({ highlight: e.target.value as LinkHighlight })} className={inputCls}>
              {HIGHLIGHTS.map((h) => (
                <option key={h.v} value={h.v}>
                  {h.label}
                </option>
              ))}
            </select>
          </Field>
        </fieldset>
      )}

      <p className={clsx('rounded-md px-2 py-1 text-[11px]', linkComplete(value) ? 'bg-neutral-50 text-neutral-600 dark:bg-neutral-900 dark:text-neutral-300' : 'bg-amber-50 text-amber-800 dark:bg-amber-950/40 dark:text-amber-300')}>
        {linkComplete(value) ? linkSummary({ ...value, kind }) : t('viewer.linkPropertiesEditor.incompleteThisLinkIsSkipped')}
      </p>
    </div>
  )
}
