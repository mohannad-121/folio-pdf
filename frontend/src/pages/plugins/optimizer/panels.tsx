import { useId, useState, type ReactNode } from 'react'
import { Plus, X } from 'lucide-react'
import clsx from 'clsx'
import { formatBytes } from '../../../lib/api'
import { Badge, Button } from '../../../components/ui'
import type { AuditData, CleanUpSettings, Compression, FlattenPreset, FontSettings, ImageSettings, Method, MonoCompression, TransparencySettings } from './types'
import { translate, useT } from '../../../lib/i18n'

export const inputCls =
  'w-full rounded-lg border border-border-strong bg-surface px-2.5 py-1.5 text-sm text-fg shadow-[0_1px_2px_rgb(15_23_42/0.04)] focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand-500 disabled:opacity-50'

/** A labelled checkbox row. */
export function Check({ label, help, checked, onChange, disabled }: { label: ReactNode; help?: ReactNode; checked: boolean; onChange: (v: boolean) => void; disabled?: boolean }) {
  const id = useId()
  return (
    <div className={clsx('flex items-start gap-2.5 py-1', disabled && 'opacity-60')}>
      <input id={id} type="checkbox" className="mt-0.5 size-4 shrink-0 accent-[var(--accent)]" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <label htmlFor={id} className="min-w-0 text-sm">
        <span className="text-fg">{label}</span>
        {help && <span className="block text-xs text-muted">{help}</span>}
      </label>
    </div>
  )
}

/** A number input where empty means null. */
export function NumberField({ value, onChange, min, max, placeholder, label, disabled, suffix }: { value: number | null; onChange: (v: number | null) => void; min?: number; max?: number; placeholder?: string; label: string; disabled?: boolean; suffix?: string }) {
  const [text, setText] = useState<string | null>(null)
  const shown = text ?? (value === null || value === undefined ? '' : String(value))
  const invalid = shown !== '' && (Number.isNaN(Number(shown)) || (min !== undefined && Number(shown) < min) || (max !== undefined && Number(shown) > max))
  return (
    <span className="flex items-center gap-1">
      <input
        type="number"
        inputMode="numeric"
        aria-label={label}
        aria-invalid={invalid || undefined}
        className={clsx(inputCls, 'min-w-0 tabular-nums', invalid && 'border-red-500')}
        value={shown}
        min={min}
        max={max}
        placeholder={placeholder}
        disabled={disabled}
        onChange={(e) => {
          const t = e.target.value
          setText(t)
          if (t === '') onChange(null)
          else if (!Number.isNaN(Number(t)) && (min === undefined || Number(t) >= min) && (max === undefined || Number(t) <= max)) onChange(Math.round(Number(t)))
        }}
        onBlur={() => setText(null)}
      />
      {suffix && <span className="shrink-0 text-xs text-muted">{suffix}</span>}
    </span>
  )
}

const METHOD_OPTS: { value: Method | 'off'; label: string }[] = [
  { value: 'off', get label() { return translate('common.off') } },
  { value: 'average', get label() { return translate('optimizer.panels.average') } },
  { value: 'bicubic', get label() { return translate('optimizer.panels.bicubic') } },
  { value: 'subsample', get label() { return translate('optimizer.panels.subsampling') } },
]
const COMPRESSION_OPTS: { value: Compression; label: string }[] = [
  { value: 'jpeg', label: 'JPEG' },
  { value: 'jpeg2000', get label() { return translate('optimizer.panels.jpeg2000') } },
  { value: 'flate', label: 'ZIP' },
  { value: 'keep', get label() { return translate('optimizer.panels.retainExisting') } },
]
const MONO_OPTS: { value: MonoCompression; label: string }[] = [
  { value: 'ccitt', get label() { return translate('optimizer.panels.ccittGroup4') } },
  { value: 'jbig2', label: 'JBIG2' },
  { value: 'flate', label: 'ZIP' },
  { value: 'keep', get label() { return translate('optimizer.panels.retainExisting') } },
]

type Klass = 'color' | 'gray' | 'mono'

/** Images panel: one row per image class, like Acrobat's Images panel. */
export function ImagesPanel({ value, onChange }: { value: ImageSettings; onChange: (v: ImageSettings) => void }) {
  const tr = useT()
  const set = (patch: Partial<ImageSettings>) => onChange({ ...value, ...patch })
  const row = (k: Klass) => {
    const dpi = value[`${k}_dpi`]
    const above = value[`${k}_above_dpi`]
    const method = value[`${k}_method`]
    const label = k === 'color' ? tr('common.colour') : k === 'gray' ? tr('optimizer.panels.greyscale') : tr('optimizer.panels.monochrome')
    return (
      <tr key={k} className="border-b border-border/60 align-top last:border-0">
        <th scope="row" className="py-2 pr-3 text-left text-sm font-medium whitespace-nowrap">
          {label}
        </th>
        <td className="py-2 pr-2">
          <select
            aria-label={tr('optimizer.panels.labelDownsampling', { label })}
            className={inputCls}
            value={dpi === null ? 'off' : method}
            onChange={(e) => {
              const v = e.target.value as Method | 'off'
              if (v === 'off') set({ [`${k}_dpi`]: null } as Partial<ImageSettings>)
              else set({ [`${k}_method`]: v, [`${k}_dpi`]: dpi ?? (k === 'mono' ? 300 : 150) } as Partial<ImageSettings>)
            }}
          >
            {METHOD_OPTS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
        </td>
        <td className="w-28 py-2 pr-2">
          <NumberField label={tr('optimizer.panels.labelTargetResolution', { label })} value={dpi} min={9} max={k === 'mono' ? 4800 : 2400} onChange={(v) => set({ [`${k}_dpi`]: v } as Partial<ImageSettings>)} disabled={dpi === null} suffix="ppi" />
        </td>
        <td className="w-28 py-2 pr-2">
          <NumberField
            label={tr('optimizer.panels.labelOnlyImagesAbove', { label })}
            value={above}
            min={9}
            max={9600}
            placeholder={dpi ? String(Math.round(Math.max(value.downsample_above_dpi ?? dpi * 1.5, dpi))) : ''}
            onChange={(v) => set({ [`${k}_above_dpi`]: v } as Partial<ImageSettings>)}
            disabled={dpi === null}
            suffix="ppi"
          />
        </td>
        <td className="py-2 pr-2">
          {k === 'mono' ? (
            <select aria-label={tr('optimizer.panels.monochromeCompression')} className={inputCls} value={value.mono_compression} onChange={(e) => set({ mono_compression: e.target.value as MonoCompression })}>
              {MONO_OPTS.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
          ) : (
            <select
              aria-label={tr('optimizer.panels.labelCompression', { label })}
              className={inputCls}
              value={k === 'gray' ? (value.gray_compression ?? '') : value.color_compression}
              onChange={(e) => (k === 'gray' ? set({ gray_compression: e.target.value === '' ? null : (e.target.value as Compression) }) : set({ color_compression: e.target.value as Compression }))}
            >
              {k === 'gray' && <option value="">{tr('optimizer.panels.sameAsColour')}</option>}
              {COMPRESSION_OPTS.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
          )}
        </td>
        <td className="w-24 py-2">
          {k === 'mono' ? (
            <span className="text-xs text-muted">{tr('optimizer.panels.lossless')}</span>
          ) : (
            <NumberField
              label={tr('optimizer.panels.labelJpegQuality', { label })}
              value={k === 'gray' ? value.gray_jpeg_quality : value.jpeg_quality}
              placeholder={k === 'gray' ? String(value.jpeg_quality) : undefined}
              min={1}
              max={100}
              onChange={(v) => (k === 'gray' ? set({ gray_jpeg_quality: v }) : set({ jpeg_quality: v ?? 75 }))}
            />
          )}
        </td>
      </tr>
    )
  }
  return (
    <div className="space-y-4">
      <div className="overflow-x-auto">
        <table className="w-full min-w-[40rem] text-sm">
          <thead>
            <tr className="border-b border-border text-left text-xs text-muted">
              <th className="py-1.5 pr-3 font-medium">{tr('common.images')}</th>
              <th className="py-1.5 pr-2 font-medium">{tr('optimizer.panels.downsampling')}</th>
              <th className="py-1.5 pr-2 font-medium">{tr('optimizer.panels.target')}</th>
              <th className="py-1.5 pr-2 font-medium">{tr('optimizer.panels.forImagesAbove')}</th>
              <th className="py-1.5 pr-2 font-medium">{tr('optimizer.panels.compression')}</th>
              <th className="py-1.5 font-medium">{tr('optimizer.panels.quality')}</th>
            </tr>
          </thead>
          <tbody>{(['color', 'gray', 'mono'] as Klass[]).map(row)}</tbody>
        </table>
      </div>
      <div className="grid gap-x-6 sm:grid-cols-2">
        <Check label={tr('optimizer.panels.optimizeImagesOnlyIfThere')} checked={value.skip_if_larger} onChange={(v) => set({ skip_if_larger: v })} />
        <Check
          label={tr('optimizer.panels.jbig2SymbolMode')}
          help={tr('optimizer.panels.sharesOneSymbolDictionaryAcross')}
          checked={value.jbig2_symbol_mode}
          disabled={value.mono_compression !== 'jbig2'}
          onChange={(v) => set({ jbig2_symbol_mode: v })}
        />
      </div>
      <p className="text-xs text-muted">{tr('optimizer.panels.leaveForImagesAboveEmpty')}</p>
    </div>
  )
}

/** Fonts panel: subsetting, standard-14 unembedding and a picker of embedded fonts from the audit. */
export function FontsPanel({ value, onChange, audit, onAudit, auditing, hasFile }: { value: FontSettings; onChange: (v: FontSettings) => void; audit: AuditData | null; onAudit: () => void; auditing: boolean; hasFile: boolean }) {
  const tr = useT()
  const [extra, setExtra] = useState('')
  const set = (patch: Partial<FontSettings>) => onChange({ ...value, ...patch })
  const plain = (n: string) => n.replace(/^[A-Z]{6}\+/, '')
  const toggle = (name: string, on: boolean) => {
    const p = plain(name)
    set({ unembed: on ? [...new Set([...value.unembed, p])] : value.unembed.filter((x) => x !== p) })
  }
  const embedded = (audit?.fonts ?? []).filter((f) => f.embedded)
  return (
    <div className="space-y-4">
      <Check label={tr('optimizer.panels.subsetAllEmbeddedFonts')} help={tr('optimizer.panels.keepsOnlyTheGlyphsThe')} checked={value.subset} onChange={(v) => set({ subset: v })} />
      <Check label={tr('optimizer.panels.unembedStandardFonts')} help={tr('optimizer.panels.helveticaTimesCourierAndTheir')} checked={value.unembed_standard14} onChange={(v) => set({ unembed_standard14: v })} />
      <div>
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold">{tr('optimizer.panels.unembedTheseFonts')}</h3>
          <Button size="xs" variant="secondary" onClick={onAudit} loading={auditing} disabled={!hasFile}>
            {audit ? tr('optimizer.panels.reloadFonts') : tr('optimizer.panels.listEmbeddedFonts')}
          </Button>
        </div>
        {!hasFile && <p className="text-xs text-muted">{tr('optimizer.panels.chooseAPdfToPick')}</p>}
        {audit && embedded.length === 0 && <p className="text-xs text-muted">{tr('optimizer.panels.thisDocumentHasNoEmbedded')}</p>}
        {embedded.length > 0 && (
          <ul className="max-h-64 divide-y divide-border overflow-auto rounded-xl border border-border">
            {embedded.map((f) => (
              <li key={`${f.name}-${f.type}`} className="px-3">
                <Check
                  label={
                    <span className="flex flex-wrap items-center gap-2">
                      <span className="font-medium">{plain(f.name)}</span>
                      <Badge tone="neutral">{f.type}</Badge>
                      {f.subset && <Badge tone="info">{tr('optimizer.panels.subset')}</Badge>}
                    </span>
                  }
                  help={tr('optimizer.panels.bytesPercentOfTheFile', { bytes: formatBytes(f.bytes), percent: f.percent })}
                  checked={value.unembed.includes(plain(f.name))}
                  onChange={(v) => toggle(f.name, v)}
                />
              </li>
            ))}
          </ul>
        )}
        <div className="mt-3 flex gap-2">
          <input className={inputCls} value={extra} placeholder={tr('optimizer.panels.addAFontName')} aria-label={tr('optimizer.panels.fontNameToUnembed')} onChange={(e) => setExtra(e.target.value)} onKeyDown={(e) => {
            if (e.key === 'Enter' && extra.trim()) {
              toggle(extra.trim(), true)
              setExtra('')
            }
          }} />
          <Button size="sm" variant="secondary" leftIcon={<Plus />} disabled={!extra.trim()} onClick={() => {
            toggle(extra.trim(), true)
            setExtra('')
          }}>
            {tr('common.add2')}
          </Button>
        </div>
        {value.unembed.length > 0 && (
          <ul className="mt-3 flex flex-wrap gap-2" aria-label={tr('optimizer.panels.fontsToUnembed')}>
            {value.unembed.map((n) => (
              <li key={n} className="inline-flex items-center gap-1 rounded-full border border-border bg-surface-2 py-0.5 pr-1 pl-3 text-xs">
                {n}
                <button type="button" className="rounded-full p-0.5 text-muted hover:bg-surface hover:text-fg" aria-label={tr('optimizer.panels.keepNEmbedded', { n })} onClick={() => toggle(n, false)}>
                  <X size={12} />
                </button>
              </li>
            ))}
          </ul>
        )}
        <p className="mt-2 text-xs text-muted">{tr('optimizer.panels.onlySimpleFontsWithA')}</p>
      </div>
    </div>
  )
}

/** Transparency panel: flattener presets (low, medium, high) or custom resolutions. */
export function TransparencyPanel({ value, onChange, presets }: { value: TransparencySettings; onChange: (v: TransparencySettings) => void; presets: FlattenPreset[] }) {
  const tr = useT()
  const set = (patch: Partial<TransparencySettings>) => onChange({ ...value, ...patch })
  const base = presets.find((p) => p.id === (value.preset === 'custom' ? 'high' : value.preset))?.settings
  const eff = {
    raster: value.raster_dpi ?? base?.raster_dpi ?? 300,
    line: value.line_art_dpi ?? base?.line_art_dpi ?? 1200,
    grad: value.gradient_dpi ?? base?.gradient_dpi ?? 300,
    outlines: value.convert_text_to_outlines ?? base?.convert_text_to_outlines ?? false,
    clip: value.clip_complex_regions ?? base?.clip_complex_regions ?? true,
  }
  const custom = value.preset === 'custom'
  return (
    <div className="space-y-4">
      <Check label={tr('optimizer.panels.flattenTransparency')} help={tr('optimizer.panels.onlyTheAreasWithTransparency')} checked={value.flatten} onChange={(v) => set({ flatten: v })} />
      <fieldset disabled={!value.flatten} className={clsx('space-y-3', !value.flatten && 'opacity-60')}>
        <legend className="mb-2 text-sm font-semibold">{tr('optimizer.panels.flattenerPreset')}</legend>
        <div className="grid gap-2 sm:grid-cols-2">
          {[...presets, { id: 'custom', name: 'Custom', description: tr('optimizer.panels.chooseEveryResolutionYourself') } as const].map((p) => (
            <label key={p.id} className={clsx('flex cursor-pointer gap-2.5 rounded-xl border p-3 text-sm transition', value.preset === p.id ? 'border-[var(--accent)] bg-[color-mix(in_oklab,var(--accent)_8%,transparent)]' : 'border-border hover:bg-surface-2')}>
              <input
                type="radio"
                name="flatten-preset"
                className="mt-0.5 accent-[var(--accent)]"
                checked={value.preset === p.id}
                onChange={() => set({ preset: p.id as TransparencySettings['preset'], raster_dpi: null, line_art_dpi: null, gradient_dpi: null, convert_text_to_outlines: null, clip_complex_regions: null })}
              />
              <span>
                <span className="block font-medium">{p.name}</span>
                <span className="block text-xs text-muted">{p.description}</span>
              </span>
            </label>
          ))}
        </div>
        <div className="grid gap-3 sm:grid-cols-3">
          <label className="block text-xs">
            <span className="mb-1 block font-medium text-muted">{tr('optimizer.panels.rasterImages')}</span>
            <NumberField label={tr('optimizer.panels.rasterImageResolution')} value={eff.raster} min={72} max={1200} disabled={!custom} onChange={(v) => set({ raster_dpi: v })} suffix="ppi" />
          </label>
          <label className="block text-xs">
            <span className="mb-1 block font-medium text-muted">{tr('optimizer.panels.lineArtAndText')}</span>
            <NumberField label={tr('optimizer.panels.lineArtAndTextResolution')} value={eff.line} min={72} max={2400} disabled={!custom} onChange={(v) => set({ line_art_dpi: v })} suffix="ppi" />
          </label>
          <label className="block text-xs">
            <span className="mb-1 block font-medium text-muted">{tr('optimizer.panels.gradientsAndMeshes')}</span>
            <NumberField label={tr('optimizer.panels.gradientResolution')} value={eff.grad} min={72} max={1200} disabled={!custom} onChange={(v) => set({ gradient_dpi: v })} suffix="ppi" />
          </label>
        </div>
        <div className="grid gap-x-6 sm:grid-cols-2">
          <Check label={tr('optimizer.panels.convertAllTextToOutlines')} help={tr('optimizer.panels.textInsideFlattenedAreasBecomes')} checked={eff.outlines} disabled={!custom} onChange={(v) => set({ convert_text_to_outlines: v })} />
          <Check label={tr('optimizer.panels.clipComplexRegions')} help={tr('optimizer.panels.rasteriseEachTransparentClusterSeparately')} checked={eff.clip} disabled={!custom} onChange={(v) => set({ clip_complex_regions: v })} />
        </div>
        <label className="block max-w-xs text-xs">
          <span className="mb-1 block font-medium text-muted">{tr('optimizer.panels.rasterColour')}</span>
          <select aria-label={tr('optimizer.panels.flattenedRegionColourSpace')} className={inputCls} value={value.raster_colorspace ?? 'auto'} onChange={(e) => set({ raster_colorspace: e.target.value as TransparencySettings['raster_colorspace'] })}>
            <option value="auto">{tr('optimizer.panels.documentBlendingSpace')}</option>
            <option value="rgb">RGB</option>
            <option value="cmyk">CMYK</option>
          </select>
        </label>
      </fieldset>
    </div>
  )
}

const DISCARD_OBJECTS: [string, string, string?][] = [
  ['form_fields', 'Flatten form fields', 'Merge field appearances into the page'],
  ['javascript', 'Discard all JavaScript actions'],
  ['alternate_images', 'Discard all alternate images'],
  ['thumbnails', 'Discard embedded page thumbnails'],
  ['embedded_search_index', 'Discard embedded search index'],
  ['bookmarks', 'Discard bookmarks'],
  ['links', 'Discard links'],
  ['named_destinations', 'Convert named destinations to explicit ones'],
  ['open_action', 'Discard the document open action'],
  ['page_labels', 'Discard page labels'],
  ['article_threads', 'Discard article threads'],
  ['page_piece_info', 'Discard page-level private data'],
  ['structure_tags', 'Discard document tags', 'Removes accessibility structure'],
]
const DISCARD_USER: [string, string, string?][] = [
  ['comments_and_annotations', 'Discard all comments, forms and multimedia annotations'],
  ['form_data', 'Reset form fields to their defaults'],
  ['multimedia', 'Discard multimedia'],
  ['metadata_xmp', 'Discard document metadata (XMP)'],
  ['document_info', 'Discard document information'],
  ['attachments', 'Discard all object data and attachments'],
  ['private_app_data', 'Discard private data of other applications'],
  ['hidden_layer_content', 'Discard hidden layer content and flatten visible layers'],
]

export function DiscardPanel({ kind, value, onChange }: { kind: 'objects' | 'user'; value: Record<string, boolean>; onChange: (v: Record<string, boolean>) => void }) {
  const tr = useT()
  const rows = kind === 'objects' ? DISCARD_OBJECTS : DISCARD_USER
  const all = rows.every(([k]) => value[k])
  return (
    <div>
      <div className="mb-2 flex justify-end">
        <Button size="xs" variant="ghost" onClick={() => onChange(Object.fromEntries(rows.map(([k]) => [k, !all])))}>
          {all ? tr('optimizer.panels.clearAll') : tr('common.selectAll')}
        </Button>
      </div>
      <div className="grid gap-x-6 sm:grid-cols-2">
        {rows.map(([k, label, help]) => (
          <Check key={k} label={label} help={help} checked={!!value[k]} onChange={(v) => onChange({ ...value, [k]: v })} />
        ))}
      </div>
    </div>
  )
}

export function CleanUpPanel({ value, onChange }: { value: CleanUpSettings; onChange: (v: CleanUpSettings) => void }) {
  const tr = useT()
  const set = (patch: Partial<CleanUpSettings>) => onChange({ ...value, ...patch })
  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="block text-sm">
          <span className="mb-1 block font-medium">{tr('optimizer.panels.objectCompression')}</span>
          <select className={inputCls} value={value.object_streams} onChange={(e) => set({ object_streams: e.target.value as CleanUpSettings['object_streams'] })}>
            <option value="generate">{tr('optimizer.panels.compressEntireFileObjectStreams')}</option>
            <option value="preserve">{tr('optimizer.panels.keepExistingObjectStreams')}</option>
            <option value="disable">{tr('optimizer.panels.removeCompressionPdf14')}</option>
          </select>
        </label>
        <label className="block text-sm">
          <span className="mb-1 block font-medium">{tr('optimizer.panels.makeCompatibleWith')}</span>
          <select className={inputCls} value={value.pdf_version} onChange={(e) => set({ pdf_version: e.target.value as CleanUpSettings['pdf_version'] })}>
            <option value="keep">{tr('optimizer.panels.retainExisting')}</option>
            <option value="1.4">{tr('optimizer.panels.pdf14Acrobat5')}</option>
            <option value="1.5">{tr('optimizer.panels.pdf15Acrobat6')}</option>
            <option value="1.6">{tr('optimizer.panels.pdf16Acrobat7')}</option>
            <option value="1.7">{tr('optimizer.panels.pdf17Iso32000')}</option>
            <option value="2.0">{tr('optimizer.panels.pdf20Iso32000')}</option>
          </select>
        </label>
      </div>
      <div className="grid gap-x-6 sm:grid-cols-2">
        <Check label={tr('optimizer.panels.useFlateToEncodeStreams')} checked={value.recompress_flate} onChange={(v) => set({ recompress_flate: v })} />
        <Check label={tr('optimizer.panels.removeInvalidBookmarks')} checked={value.remove_invalid_bookmarks} onChange={(v) => set({ remove_invalid_bookmarks: v })} />
        <Check label={tr('optimizer.panels.removeInvalidLinks')} checked={value.remove_invalid_links} onChange={(v) => set({ remove_invalid_links: v })} />
        <Check label={tr('optimizer.panels.discardUnreferencedNamedDestinations')} checked={value.remove_unreferenced_destinations} onChange={(v) => set({ remove_unreferenced_destinations: v })} />
        <Check label={tr('optimizer.panels.removeUnusedResourcesAndDuplicate')} checked={value.remove_unused_resources} onChange={(v) => set({ remove_unused_resources: v })} />
        <Check label={tr('optimizer.panels.optimizePageContent')} checked={value.optimize_page_content} onChange={(v) => set({ optimize_page_content: v })} />
        <Check label={tr('optimizer.panels.optimizeThePdfForFast')} checked={value.linearize} onChange={(v) => set({ linearize: v })} />
      </div>
    </div>
  )
}

/** Audit space usage: bytes per category as bars, plus the largest objects. */
export function AuditView({ audit }: { audit: AuditData }) {
  const tr = useT()
  const max = Math.max(1, ...audit.categories.map((c) => c.bytes))
  return (
    <div className="space-y-5">
      <p className="text-sm text-muted">
        {tr('optimizer.panels.bytesPdfPdfVersionPage', { bytes: formatBytes(audit.total_bytes), pdf_version: audit.pdf_version, page_count: audit.page_count, value: audit.page_count === 1 ? '' : 's', object_count: audit.object_count })}
        {audit.linearized ? tr('optimizer.panels.fastWebView') : ''}
      </p>
      <ul className="space-y-2" aria-label={tr('optimizer.panels.spaceUsageByCategory')}>
        {audit.categories
          .filter((c) => c.bytes > 0)
          .map((c) => (
            <li key={c.key} className="grid grid-cols-[minmax(0,10rem)_1fr_auto] items-center gap-3 text-sm">
              <span className="truncate">{c.name}</span>
              <span className="h-2.5 overflow-hidden rounded-full bg-surface-2" aria-hidden="true">
                <span className="block h-full rounded-full bg-[var(--accent)]" style={{ width: `${(100 * c.bytes) / max}%` }} />
              </span>
              <span className="text-right text-xs text-muted tabular-nums">
                {formatBytes(c.bytes)} · {c.percent}%
              </span>
            </li>
          ))}
      </ul>
      {audit.largest_objects.length > 0 && (
        <details className="rounded-xl border border-border p-3">
          <summary className="cursor-pointer text-sm font-medium">{tr('optimizer.panels.largestObjects')}</summary>
          <table className="mt-2 w-full text-xs">
            <tbody>
              {audit.largest_objects.slice(0, 12).map((o) => (
                <tr key={o.xref} className="border-b border-border/60 last:border-0">
                  <td className="py-1 pr-2 text-muted tabular-nums">#{o.xref}</td>
                  <td className="py-1 pr-2">{o.type}</td>
                  <td className="py-1 pr-2 text-muted">{o.category}</td>
                  <td className="py-1 pr-2 text-muted">{o.page ? `p. ${o.page}` : ''}</td>
                  <td className="py-1 text-right tabular-nums">{formatBytes(o.bytes)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      )}
    </div>
  )
}

export type PanelId = 'images' | 'fonts' | 'transparency' | 'discard_objects' | 'discard_user_data' | 'clean_up' | 'audit'
