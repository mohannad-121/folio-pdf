import { useState } from 'react'
import { Download, Eye, Layers } from 'lucide-react'
import clsx from 'clsx'
import { TOOLS_BY_ID } from '../../../lib/tools'
import { categoryAccent } from '../../../lib/theme'
import { downloadUrl, sendJson, type ToolResult } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import OptionsForm from '../../../tools/OptionsForm'
import type { OptionValues } from '../../../tools/types'
import { Badge, Button, Skeleton } from '../../../components/ui'
import ProductionShell, { ErrorNote, Section, Warnings } from './Shell'
import { usePdfInput } from './usePdfInput'

const TOOL_ID = 'output-preview'

interface Plate {
  name: string
  type: 'process' | 'spot'
  coverage_percent: number
  solid_percent: number
  file: string
  png?: string
}

interface Tac {
  threshold_percent: number
  max_tac_percent: number
  percent_over: number
  status: 'pass' | 'warn' | 'fail'
  png?: string
}

interface SepData {
  page: number
  engine: 'mupdf' | 'ghostscript'
  dpi: number
  pixels: { width: number; height: number }
  plates: Plate[]
  tac: Tac
  spot_colors: { name: string; alternate?: string | null; preview?: string | null }[]
}

const PLATE_SWATCH: Record<string, string> = { Cyan: '#00aeef', Magenta: '#ec008c', Yellow: '#fff200', Black: '#231f20' }

function defaults(): OptionValues {
  const out: OptionValues = {}
  for (const f of TOOLS_BY_ID[TOOL_ID].options ?? []) {
    if ('default' in f && f.default !== undefined) out[f.key] = f.default
  }
  return out
}

/** Output Preview: per-plate separations with coverage, and a total-ink heatmap, shown as images. */
export default function OutputPreviewPage() {
  const tool = TOOLS_BY_ID[TOOL_ID]
  const acc = categoryAccent(tool.category)
  const input = usePdfInput()
  const [values, setValues] = useState<OptionValues>(defaults)
  const [invalid, setInvalid] = useState<Record<string, boolean>>({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<ToolResult | null>(null)
  const [view, setView] = useState<string>('tac')

  const data = (result?.data ?? null) as unknown as SepData | null
  const blocked = Object.values(invalid).some(Boolean)

  const run = async () => {
    if (!input.file) return
    setBusy(true)
    setError(null)
    try {
      const body: Record<string, unknown> = { file_id: input.file.file_id, inline_png: true }
      for (const [k, v] of Object.entries(values)) if (v !== undefined && v !== '') body[k] = v
      const res = await sendJson<ToolResult>('POST', tool.endpoint, body)
      setResult(res)
      setView((cur) => (cur === 'tac' || (res.data as unknown as SepData).plates.some((p) => p.name === cur) ? cur : 'tac'))
    } catch (e) {
      if (!handleGatingError(e)) setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const fileFor = (name: string) => result?.outputs.find((o) => o.name === name)
  const selectedPlate = data?.plates.find((p) => p.name === view) ?? null
  const bigSrc = view === 'tac' ? data?.tac.png : selectedPlate?.png
  const bigFile = view === 'tac' ? result?.outputs[result.outputs.length - 1] : selectedPlate ? fileFor(selectedPlate.file) : undefined

  return (
    <ProductionShell toolId={TOOL_ID}>
      <div className="grid gap-6 lg:grid-cols-[minmax(0,22rem)_minmax(0,1fr)]">
        <div className="min-w-0 space-y-6">
          <Section title="Document">{input.view}</Section>
          <Section title="Settings">
            <OptionsForm
              tool={tool}
              values={values}
              onChange={(k, v) => setValues((cur) => ({ ...cur, [k]: v }))}
              pageCount={input.file?.page_count ?? null}
              onValidity={(k, ok) => setInvalid((cur) => (cur[k] === !ok ? cur : { ...cur, [k]: !ok }))}
            />
          </Section>
          <Button size="lg" variant="accent" className={acc.gradient} block onClick={() => void run()} disabled={!input.file || blocked || input.uploading} loading={busy} leftIcon={<Eye />}>
            {result ? 'Refresh preview' : 'Preview separations'}
          </Button>
        </div>

        <Section
          title="Separations"
          className="lg:self-start"
          actions={data && <Badge tone={data.engine === 'ghostscript' ? 'success' : 'neutral'}>{data.engine === 'ghostscript' ? 'Ghostscript separations' : 'CMYK simulation'}</Badge>}
        >
          {error && <ErrorNote message={error} />}
          {!data ? (
            busy ? (
              <Skeleton className="aspect-[3/4] w-full rounded-xl" />
            ) : (
              <p className="text-sm text-muted">Choose a PDF and press Preview to see each ink plate, its coverage, and where total ink exceeds the limit.</p>
            )
          ) : (
            <div className={clsx('space-y-5', busy && 'opacity-60 transition-opacity')}>
              <Warnings items={result?.warnings ?? []} />
              <div className="flex flex-wrap gap-2" role="group" aria-label="Plate to show">
                <PlateChip active={view === 'tac'} onClick={() => setView('tac')} label="Total ink" detail={`max ${data.tac.max_tac_percent}%`} />
                {data.plates.map((p) => (
                  <PlateChip
                    key={p.name}
                    active={view === p.name}
                    onClick={() => setView(p.name)}
                    label={p.name}
                    detail={`${p.coverage_percent}%`}
                    swatch={PLATE_SWATCH[p.name] ?? data.spot_colors.find((s) => s.name === p.name)?.preview ?? undefined}
                  />
                ))}
              </div>
              <figure className="min-w-0">
                <div className="overflow-hidden rounded-xl border border-border bg-white">
                  {bigSrc ? (
                    <img src={bigSrc} alt={view === 'tac' ? 'Total ink coverage heatmap' : `${view} plate`} className="mx-auto block h-auto max-h-[70vh] w-auto max-w-full" />
                  ) : (
                    <p className="p-6 text-sm text-muted">No preview image.</p>
                  )}
                </div>
                <figcaption className="mt-2 flex flex-wrap items-center gap-2 text-xs text-muted">
                  {view === 'tac' ? (
                    <>
                      <Badge tone={data.tac.status === 'pass' ? 'success' : data.tac.status === 'warn' ? 'warning' : 'danger'}>
                        {data.tac.status === 'pass' ? 'Within limit' : `${data.tac.percent_over}% over ${data.tac.threshold_percent}%`}
                      </Badge>
                      <span>Darker means more ink; red marks areas above the total ink limit.</span>
                    </>
                  ) : selectedPlate ? (
                    <>
                      <Badge tone={selectedPlate.type === 'spot' ? 'accent' : 'neutral'}>{selectedPlate.type}</Badge>
                      <span>
                        Coverage {selectedPlate.coverage_percent}% · solid {selectedPlate.solid_percent}%. Dark areas print with this ink.
                      </span>
                    </>
                  ) : null}
                  {bigFile && (
                    <a href={downloadUrl(bigFile)} className="ml-auto inline-flex items-center gap-1 font-medium text-fg hover:underline">
                      <Download size={13} /> PNG
                    </a>
                  )}
                </figcaption>
              </figure>
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="border-b border-border text-left text-xs text-muted">
                      <th className="py-1.5 pr-3 font-medium">Plate</th>
                      <th className="py-1.5 pr-3 font-medium">Type</th>
                      <th className="py-1.5 pr-3 text-right font-medium">Coverage</th>
                      <th className="py-1.5 text-right font-medium">Solid</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.plates.map((p) => (
                      <tr key={p.name} className="border-b border-border/60 last:border-0">
                        <td className="py-1.5 pr-3 font-medium">{p.name}</td>
                        <td className="py-1.5 pr-3 text-muted">{p.type}</td>
                        <td className="py-1.5 pr-3 text-right tabular-nums">{p.coverage_percent}%</td>
                        <td className="py-1.5 text-right tabular-nums">{p.solid_percent}%</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className="flex items-center gap-1.5 text-xs text-muted">
                <Layers size={13} aria-hidden="true" />
                Page {data.page} at {data.dpi} dpi ({data.pixels.width}×{data.pixels.height} px).
              </p>
            </div>
          )}
        </Section>
      </div>
    </ProductionShell>
  )
}

function PlateChip({ active, onClick, label, detail, swatch }: { active: boolean; onClick: () => void; label: string; detail: string; swatch?: string }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      className={clsx(
        'inline-flex items-center gap-2 rounded-full border px-3 py-1 text-xs transition',
        active ? 'border-[var(--accent)] bg-[color-mix(in_oklab,var(--accent)_12%,transparent)] font-semibold text-fg' : 'border-border text-muted hover:bg-surface-2 hover:text-fg',
      )}
    >
      {swatch && <span className="size-3 rounded-full ring-1 ring-black/10" style={{ background: swatch }} aria-hidden="true" />}
      {label}
      <span className="tabular-nums opacity-75">{detail}</span>
    </button>
  )
}
