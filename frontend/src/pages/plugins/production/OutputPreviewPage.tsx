import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react'
import { Download, Eye, Layers } from 'lucide-react'
import clsx from 'clsx'
import { useSearchParams } from 'react-router-dom'
import { TOOLS_BY_ID } from '../../../lib/tools'
import { categoryAccent } from '../../../lib/theme'
import { ApiError, downloadUrl, sendJson, type ToolResult } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { Badge, Button, Skeleton } from '../../../components/ui'
import ProductionShell, { ErrorNote, Section, Warnings } from './Shell'
import { usePdfInput } from './usePdfInput'
import { translate, useT } from '../../../lib/i18n'

const TOOL_ID = 'output-preview'

interface Plate {
  name: string
  type: 'process' | 'spot'
  coverage_percent: number
  solid_percent: number
  file: string
  png?: string
  cmyk: number[] | null
  rgb: string
}

interface SepData {
  page: number
  engine: 'mupdf' | 'ghostscript'
  dpi: number
  pixels: { width: number; height: number }
  page_size_pt: [number, number]
  plates: Plate[]
  tac: { threshold_percent: number; max_tac_percent: number; percent_over: number; status: 'pass' | 'warn' | 'fail'; png?: string }
  spot_colors: { name: string; alternate?: string | null; preview?: string | null; cmyk?: number[] | null }[]
  boxes: Record<'media' | 'crop' | 'bleed' | 'trim' | 'art', number[] | null>
  overprint_simulated: boolean
}

interface CsObject {
  kind: string
  colorspace: string
  family: string
  spots: string[]
  bbox: [number, number, number, number]
}

interface CsData {
  counts: Record<string, number>
  objects: CsObject[]
  truncated: boolean
}

type View = 'separations' | 'rich-black' | 'tac' | 'objects'
const CS_FILTERS = ['DeviceRGB', 'DeviceCMYK', 'DeviceGray', 'Spot', 'ICC', 'Lab'] as const
const CS_COLORS: Record<string, string> = { DeviceRGB: '#ef4444', DeviceCMYK: '#06b6d4', DeviceGray: '#64748b', Spot: '#f59e0b', ICC: '#8b5cf6', Lab: '#10b981' }

const inputCls =
  'w-full rounded-lg border border-border-strong bg-surface px-2.5 py-1.5 text-sm text-fg focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand-500'

const message = (e: unknown) => (e instanceof ApiError || e instanceof Error ? e.message : String(e))

function hexRgb(hex: string): [number, number, number] {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex.trim())
  if (!m) return [128, 128, 128]
  const n = parseInt(m[1], 16)
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
}

/** Decode a plate PNG (white = no ink) into ink values 0..255 per pixel. */
async function inkOf(src: string, w: number, h: number): Promise<Uint8ClampedArray> {
  const img = new Image()
  img.src = src
  await img.decode()
  const c = document.createElement('canvas')
  c.width = w
  c.height = h
  const ctx = c.getContext('2d', { willReadFrequently: true })
  if (!ctx) throw new Error(translate('production.outputPreviewPage.canvasIsNotAvailable'))
  ctx.drawImage(img, 0, 0, w, h)
  const rgba = ctx.getImageData(0, 0, w, h).data
  const out = new Uint8ClampedArray(w * h)
  for (let i = 0, j = 0; j < out.length; i += 4, j++) out[j] = 255 - rgba[i]
  return out
}

/** Output Preview: plates composited on a canvas with toggles, ink readout, warnings, object filters and box overlays. */
export default function OutputPreviewPage() {
  const tr = useT()
  const tool = TOOLS_BY_ID[TOOL_ID]
  const acc = categoryAccent(tool.category)
  const input = usePdfInput()
  // The viewer's View > Simulate overprinting opens this page with ?file=&page=&simulate_overprint=1.
  const [query] = useSearchParams()
  const [page, setPage] = useState(() => Math.max(1, Math.floor(Number(query.get('page'))) || 1))
  const [dpi, setDpi] = useState(72)
  const [tacLimit, setTacLimit] = useState(300)
  const [overprint, setOverprint] = useState(() => query.get('simulate_overprint') === '1')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<ToolResult | null>(null)
  const [inks, setInks] = useState<Record<string, Uint8ClampedArray> | null>(null)
  const [enabled, setEnabled] = useState<Record<string, boolean>>({})
  const [view, setView] = useState<View>('separations')
  const [richK, setRichK] = useState(95)
  const [richCmy, setRichCmy] = useState(10)
  const [csFilter, setCsFilter] = useState<string>('DeviceRGB')
  const [csData, setCsData] = useState<CsData | null>(null)
  const [csBusy, setCsBusy] = useState(false)
  const [overlays, setOverlays] = useState({ trim: true, bleed: true })
  const [readout, setReadout] = useState<{ x: number; y: number; values: [string, number][]; total: number } | null>(null)
  const canvasRef = useRef<HTMLCanvasElement>(null)

  const data = (result?.data ?? null) as unknown as SepData | null
  const fileId = input.file?.file_id
  const pageCount = input.file?.page_count ?? 1

  const [seenFile, setSeenFile] = useState(fileId)
  if (seenFile !== fileId) {
    setSeenFile(fileId)
    setResult(null)
    setInks(null)
    setCsData(null)
  }

  const run = async () => {
    if (!fileId) return
    setBusy(true)
    setError(null)
    setCsData(null)
    try {
      const res = await sendJson<ToolResult>('POST', tool.endpoint, { file_id: fileId, page: Math.min(page, pageCount), dpi, tac_threshold: tacLimit, simulate_overprint: overprint, inline_png: true })
      const d = res.data as unknown as SepData
      const decoded: Record<string, Uint8ClampedArray> = {}
      for (const p of d.plates) if (p.png) decoded[p.name] = await inkOf(p.png, d.pixels.width, d.pixels.height)
      setInks(decoded)
      if (view === 'objects') setView('separations')
      setEnabled((cur) => Object.fromEntries(d.plates.map((p) => [p.name, cur[p.name] ?? true])))
      setResult(res)
    } catch (e) {
      if (!handleGatingError(e)) setError(message(e))
    } finally {
      setBusy(false)
    }
  }

  const loadObjects = useCallback(async () => {
    if (!fileId || !data) return
    setCsBusy(true)
    try {
      const res = await sendJson<ToolResult>('POST', '/api/production/colorspace-objects', { file_id: fileId, page: data.page })
      setCsData(res.data as unknown as CsData)
    } catch (e) {
      if (!handleGatingError(e)) setError(message(e))
    } finally {
      setCsBusy(false)
    }
  }, [fileId, data])

  const chooseView = (v: View) => {
    setView(v)
    if (v === 'objects' && !csData && !csBusy) void loadObjects()
  }

  const plateList = useMemo(() => data?.plates ?? [], [data])
  const byName = useCallback((n: string) => inks?.[n], [inks])

  // Composite the plates (multiply blend of each ink colour) and draw the chosen warning or overlay.
  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas || !data || !inks) return
    const { width: w, height: h } = data.pixels
    canvas.width = w
    canvas.height = h
    const ctx = canvas.getContext('2d')
    if (!ctx) return
    const out = ctx.createImageData(w, h)
    const px = out.data
    const active = plateList.filter((p) => enabled[p.name] && inks[p.name]).map((p) => ({ ink: inks[p.name], rgb: hexRgb(p.rgb) }))
    const all = plateList.filter((p) => inks[p.name]).map((p) => inks[p.name])
    const c = byName('Cyan')
    const m = byName('Magenta')
    const y = byName('Yellow')
    const k = byName('Black')
    const kMin = (richK / 100) * 255
    const cmyMin = (richCmy / 100) * 255
    const tacMax = (tacLimit / 100) * 255
    for (let i = 0, o = 0; i < w * h; i++, o += 4) {
      let r = 255
      let g = 255
      let b = 255
      for (const p of active) {
        const t = p.ink[i] / 255
        if (!t) continue
        r *= 1 - t * (1 - p.rgb[0] / 255)
        g *= 1 - t * (1 - p.rgb[1] / 255)
        b *= 1 - t * (1 - p.rgb[2] / 255)
      }
      if (view === 'rich-black' || view === 'tac' || view === 'objects') {
        const l = 0.3 * r + 0.59 * g + 0.11 * b
        r = g = b = 255 - (255 - l) * 0.45 // washed-out grey page under the warning colour
        let hit = false
        if (view === 'rich-black' && k && c && m && y) hit = k[i] >= kMin && c[i] + m[i] + y[i] > cmyMin
        if (view === 'tac') {
          let sum = 0
          for (const ink of all) sum += ink[i]
          hit = sum > tacMax
        }
        if (hit) {
          ;[r, g, b] = view === 'tac' ? [220, 38, 38] : [22, 163, 74]
        }
      }
      px[o] = r
      px[o + 1] = g
      px[o + 2] = b
      px[o + 3] = 255
    }
    ctx.putImageData(out, 0, 0)
    const sx = w / data.page_size_pt[0]
    const sy = h / data.page_size_pt[1]
    if (view === 'objects' && csData) {
      ctx.lineWidth = Math.max(1, w / 400)
      ctx.strokeStyle = CS_COLORS[csFilter] ?? '#ef4444'
      ctx.fillStyle = `${CS_COLORS[csFilter] ?? '#ef4444'}55`
      for (const ob of csData.objects) {
        if (ob.colorspace !== csFilter) continue
        const [x0, y0, x1, y1] = ob.bbox
        ctx.fillRect(x0 * sx, y0 * sy, Math.max(1, (x1 - x0) * sx), Math.max(1, (y1 - y0) * sy))
        ctx.strokeRect(x0 * sx, y0 * sy, Math.max(1, (x1 - x0) * sx), Math.max(1, (y1 - y0) * sy))
      }
    }
    const box = (r: number[] | null | undefined, color: string, dash: number[]) => {
      if (!r) return
      ctx.save()
      ctx.setLineDash(dash)
      ctx.lineWidth = Math.max(1, w / 500)
      ctx.strokeStyle = color
      ctx.strokeRect(r[0] * sx, r[1] * sy, (r[2] - r[0]) * sx, (r[3] - r[1]) * sy)
      ctx.restore()
    }
    if (overlays.bleed) box(data.boxes?.bleed, '#16a34a', [6, 4])
    if (overlays.trim) box(data.boxes?.trim, '#2563eb', [])
  }, [data, inks, enabled, view, richK, richCmy, tacLimit, csData, csFilter, overlays, plateList, byName])

  const onPointer = (e: ReactPointerEvent<HTMLCanvasElement>) => {
    const canvas = canvasRef.current
    if (!canvas || !data || !inks) return
    const rect = canvas.getBoundingClientRect()
    const x = Math.floor(((e.clientX - rect.left) / rect.width) * data.pixels.width)
    const y = Math.floor(((e.clientY - rect.top) / rect.height) * data.pixels.height)
    if (x < 0 || y < 0 || x >= data.pixels.width || y >= data.pixels.height) return
    const i = y * data.pixels.width + x
    const values: [string, number][] = plateList.map((p) => [p.name, Math.round(((inks[p.name]?.[i] ?? 0) / 255) * 100)])
    setReadout({ x, y, values, total: values.reduce((s, [, v]) => s + v, 0) })
  }

  const fileFor = (name: string) => result?.outputs.find((o) => o.name === name)

  return (
    <ProductionShell toolId={TOOL_ID}>
      <div className="grid gap-6 lg:grid-cols-[minmax(0,20rem)_minmax(0,1fr)]">
        <div className="min-w-0 space-y-6">
          <Section title={tr('common.document')}>{input.view}</Section>
          <Section title={tr('common.settings')}>
            <div className="space-y-3">
              <div className="grid grid-cols-2 gap-3">
                <label className="block text-sm">
                  <span className="mb-1 block font-medium">{tr('common.page')}</span>
                  <input type="number" className={inputCls} min={1} max={pageCount} value={Math.min(page, pageCount)} onChange={(e) => setPage(Math.min(pageCount, Math.max(1, Number(e.target.value) || 1)))} />
                </label>
                <label className="block text-sm">
                  <span className="mb-1 block font-medium">{tr('common.resolution')}</span>
                  <select className={inputCls} value={dpi} onChange={(e) => setDpi(Number(e.target.value))}>
                    {[36, 72, 100, 150].map((d) => (
                      <option key={d} value={d}>
                        {tr('production.outputPreviewPage.dDpi', { d })}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              <label className="block text-sm">
                <span className="mb-1 block font-medium">{tr('production.outputPreviewPage.totalAreaCoverageLimit')}</span>
                <input type="number" className={inputCls} min={100} max={400} step={5} value={tacLimit} onChange={(e) => setTacLimit(Math.min(400, Math.max(100, Number(e.target.value) || 300)))} />
              </label>
              <label className="flex items-start gap-2 text-sm">
                <input type="checkbox" className="mt-0.5 size-4 accent-[var(--accent)]" checked={overprint} onChange={(e) => setOverprint(e.target.checked)} />
                <span>
                  {tr('production.outputPreviewPage.simulateOverprinting')}
                  <span className="block text-xs text-muted">{tr('production.outputPreviewPage.usesGhostscriptWithoutItYou')}</span>
                </span>
              </label>
            </div>
          </Section>
          <Button size="lg" variant="accent" className={acc.gradient} block onClick={() => void run()} disabled={!fileId || input.uploading} loading={busy} leftIcon={<Eye />}>
            {data ? tr('production.outputPreviewPage.refreshPreview') : tr('production.outputPreviewPage.previewSeparations')}
          </Button>
        </div>

        <Section
          title={tr('production.outputPreviewPage.outputPreview')}
          className="lg:self-start"
          actions={data && (
            <div className="flex flex-wrap gap-2">
              <Badge tone={data.engine === 'ghostscript' ? 'success' : 'neutral'}>{data.engine === 'ghostscript' ? tr('production.outputPreviewPage.ghostscriptSeparations') : tr('production.outputPreviewPage.cmykSimulation')}</Badge>
              {data.overprint_simulated && <Badge tone="info">{tr('production.outputPreviewPage.overprintSimulated')}</Badge>}
            </div>
          )}
        >
          {error && <ErrorNote message={error} />}
          {!data || !inks ? (
            busy ? (
              <Skeleton className="aspect-[3/4] w-full rounded-xl" />
            ) : (
              <p className="text-sm text-muted">{tr('production.outputPreviewPage.chooseAPdfAndPress')}</p>
            )
          ) : (
            <div className={clsx('space-y-4', busy && 'opacity-60 transition-opacity')}>
              <Warnings items={result?.warnings ?? []} />
              <div className="flex flex-wrap gap-1 rounded-xl bg-surface-2 p-1" role="radiogroup" aria-label={tr('common.show')}>
                {(
                  [
                    ['separations', 'Separations'],
                    ['rich-black', 'Rich black'],
                    ['tac', `Total ink > ${tacLimit}%`],
                    ['objects', 'Colour spaces'],
                  ] as [View, string][]
                ).map(([id, label]) => (
                  <button key={id} type="button" role="radio" aria-checked={view === id} onClick={() => chooseView(id)} className={clsx('rounded-lg px-3 py-1.5 text-sm transition', view === id ? 'bg-surface font-semibold shadow-sm' : 'text-muted hover:text-fg')}>
                    {label}
                  </button>
                ))}
              </div>
              {view === 'rich-black' && (
                <div className="flex flex-wrap items-center gap-3 text-sm">
                  <label className="flex items-center gap-2">
                    {tr('production.outputPreviewPage.blackAtLeast')}
                    <input type="number" className={clsx(inputCls, 'w-20')} min={1} max={100} value={richK} onChange={(e) => setRichK(Math.min(100, Math.max(1, Number(e.target.value) || 95)))} />%
                  </label>
                  <label className="flex items-center gap-2">
                    {tr('production.outputPreviewPage.withCMYAbove')}
                    <input type="number" className={clsx(inputCls, 'w-20')} min={0} max={300} value={richCmy} onChange={(e) => setRichCmy(Math.min(300, Math.max(0, Number(e.target.value) || 0)))} />%
                  </label>
                  <span className="inline-flex items-center gap-1.5 text-xs text-muted">
                    <span className="size-3 rounded-sm bg-green-600" aria-hidden="true" /> {tr('production.outputPreviewPage.richBlack')}
                  </span>
                </div>
              )}
              {view === 'tac' && (
                <p className="flex items-center gap-2 text-sm">
                  <span className="size-3 rounded-sm bg-red-600" aria-hidden="true" />
                  {data.tac.percent_over > 0 ? tr('production.outputPreviewPage.percentOverOfThePage', { percent_over: data.tac.percent_over, threshold_percent: data.tac.threshold_percent, max_tac_percent: data.tac.max_tac_percent }) : tr('production.outputPreviewPage.withinTheLimitMaxMax', { max_tac_percent: data.tac.max_tac_percent })}
                </p>
              )}
              {view === 'objects' && (
                <div className="flex flex-wrap gap-2" role="radiogroup" aria-label={tr('production.outputPreviewPage.colourSpace')}>
                  {CS_FILTERS.map((cs) => (
                    <button key={cs} type="button" role="radio" aria-checked={csFilter === cs} onClick={() => setCsFilter(cs)} className={clsx('inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs transition', csFilter === cs ? 'border-[var(--accent)] font-semibold' : 'border-border text-muted hover:text-fg')}>
                      <span className="size-2.5 rounded-full" style={{ background: CS_COLORS[cs] }} aria-hidden="true" />
                      {cs}
                      <span className="tabular-nums opacity-75">{csData ? (csData.counts[cs] ?? 0) : '…'}</span>
                    </button>
                  ))}
                </div>
              )}
              <div className="relative overflow-hidden rounded-xl border border-border bg-white">
                <canvas
                  ref={canvasRef}
                  onPointerMove={onPointer}
                  onPointerLeave={() => setReadout(null)}
                  className="mx-auto block h-auto max-h-[72vh] w-auto max-w-full cursor-crosshair"
                  role="img"
                  aria-label={tr('production.outputPreviewPage.pagePageCompositedFromLength', { page: data.page, length: plateList.filter((p) => enabled[p.name]).length })}
                />
                {csBusy && view === 'objects' && <span className="absolute top-2 right-2 rounded bg-surface px-2 py-1 text-xs shadow">{tr('production.outputPreviewPage.scanningObjects')}</span>}
              </div>
              <div className="grid gap-4 md:grid-cols-[minmax(0,1fr)_14rem]">
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead>
                      <tr className="border-b border-border text-left text-xs text-muted">
                        <th className="py-1.5 pr-2 font-medium">{tr('common.show')}</th>
                        <th className="py-1.5 pr-3 font-medium">{tr('production.outputPreviewPage.plate')}</th>
                        <th className="py-1.5 pr-3 font-medium">CMYK</th>
                        <th className="py-1.5 pr-3 text-right font-medium">{tr('production.outputPreviewPage.coverage')}</th>
                        <th className="py-1.5 pr-3 text-right font-medium">{tr('production.outputPreviewPage.here')}</th>
                        <th className="py-1.5 text-right font-medium" />
                      </tr>
                    </thead>
                    <tbody>
                      {plateList.map((p) => {
                        const f = fileFor(p.file)
                        return (
                          <tr key={p.name} className="border-b border-border/60 last:border-0">
                            <td className="py-1.5 pr-2">
                              <input type="checkbox" className="size-4 accent-[var(--accent)]" aria-label={tr('production.outputPreviewPage.showName', { name: p.name })} checked={!!enabled[p.name]} onChange={(e) => setEnabled((cur) => ({ ...cur, [p.name]: e.target.checked }))} />
                            </td>
                            <td className="py-1.5 pr-3">
                              <span className="inline-flex items-center gap-2 font-medium">
                                <span className="size-3 rounded-full ring-1 ring-black/10" style={{ background: p.rgb }} aria-hidden="true" />
                                {p.name}
                                {p.type === 'spot' && <Badge tone="accent">{tr('production.outputPreviewPage.spot')}</Badge>}
                              </span>
                            </td>
                            <td className="py-1.5 pr-3 text-xs text-muted tabular-nums">{p.cmyk ? p.cmyk.map((v) => Math.round(v)).join('/') : '—'}</td>
                            <td className="py-1.5 pr-3 text-right tabular-nums">{p.coverage_percent}%</td>
                            <td className="py-1.5 pr-3 text-right tabular-nums">{readout ? `${readout.values.find(([n]) => n === p.name)?.[1] ?? 0}%` : '—'}</td>
                            <td className="py-1.5 text-right">
                              {f && (
                                <a href={downloadUrl(f)} className="inline-flex items-center text-muted hover:text-fg" aria-label={tr('production.outputPreviewPage.downloadTheNamePlate', { name: p.name })}>
                                  <Download size={14} />
                                </a>
                              )}
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                    <tfoot>
                      <tr className="text-sm font-semibold">
                        <td />
                        <td className="py-1.5 pr-3">{tr('production.outputPreviewPage.totalInk')}</td>
                        <td />
                        <td className="py-1.5 pr-3 text-right text-xs font-normal text-muted">{tr('production.outputPreviewPage.maxMaxTacPercent', { max_tac_percent: data.tac.max_tac_percent })}</td>
                        <td className={clsx('py-1.5 pr-3 text-right tabular-nums', readout && readout.total > tacLimit && 'text-red-600')}>{readout ? `${readout.total}%` : '—'}</td>
                        <td />
                      </tr>
                    </tfoot>
                  </table>
                </div>
                <fieldset className="space-y-2 text-sm">
                  <legend className="mb-1 text-xs font-medium text-muted">{tr('production.outputPreviewPage.overlays')}</legend>
                  <label className="flex items-center gap-2">
                    <input type="checkbox" className="size-4 accent-[var(--accent)]" checked={overlays.trim} disabled={!data.boxes?.trim} onChange={(e) => setOverlays((o) => ({ ...o, trim: e.target.checked }))} />
                    <span className="h-0.5 w-4 bg-blue-600" aria-hidden="true" /> {tr('production.outputPreviewPage.trimBox')}
                  </label>
                  <label className="flex items-center gap-2">
                    <input type="checkbox" className="size-4 accent-[var(--accent)]" checked={overlays.bleed} disabled={!data.boxes?.bleed} onChange={(e) => setOverlays((o) => ({ ...o, bleed: e.target.checked }))} />
                    <span className="h-0.5 w-4 border-t-2 border-dashed border-green-600" aria-hidden="true" /> {tr('production.outputPreviewPage.bleedBox')}
                  </label>
                  <p className="flex items-center gap-1.5 pt-2 text-xs text-muted">
                    <Layers size={13} aria-hidden="true" />
                    {tr('production.outputPreviewPage.pagePageAtDpiDpi', { page: data.page, dpi: data.dpi })}
                  </p>
                </fieldset>
              </div>
            </div>
          )}
        </Section>
      </div>
    </ProductionShell>
  )
}
