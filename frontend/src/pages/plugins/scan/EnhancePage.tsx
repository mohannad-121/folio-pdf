import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { ArrowRight, Eye, FileImage, FileText, RefreshCw, X } from 'lucide-react'
import clsx from 'clsx'
import { TOOLS_BY_ID } from '../../../lib/tools'
import { formatBytes, getFile, sendJson, uploadFiles, type FileOut, type ToolResult } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import UploadDropzone from '../../../components/UploadDropzone'
import OptionsForm from '../../../tools/OptionsForm'
import type { OptionValues } from '../../../tools/types'
import { Badge, Button, ProgressBar, Skeleton, Switch, toast } from '../../../components/ui'
import ScanShell, { ErrorNote, Section } from './ScanShell'
import { SCAN_ACCEPT, useScanRun } from './run'
import { translate, useT } from '../../../lib/i18n'

const TOOL_ID = 'enhance-scan'

/** Option keys that the preview endpoint understands (everything that changes the picture). */
const PREVIEW_KEYS = [
  'output_mode', 'deskew', 'auto_rotate', 'auto_crop', 'crop_margin_mm', 'perspective', 'background', 'contrast',
  'despeckle', 'sharpen', 'descreen', 'remove_punch_holes', 'force',
]

interface PreviewData {
  before: string
  after: string
  angle: number
  rotation: number
  cropped: boolean
  perspective: boolean
  ops: string[]
  size_px: [number, number]
}

function defaults(): OptionValues {
  const out: OptionValues = {}
  for (const f of TOOLS_BY_ID[TOOL_ID].options ?? []) {
    if ('default' in f && f.default !== undefined) out[f.key] = f.default
  }
  return out
}

function clean(values: OptionValues, keys?: string[]): Record<string, unknown> {
  const body: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(values)) {
    if (v === undefined || v === '') continue
    if (keys && !keys.includes(k)) continue
    body[k] = v
  }
  return body
}

export default function EnhancePage() {
  const tr = useT()
  const tool = TOOLS_BY_ID[TOOL_ID]
  const state = useScanRun(tool)
  const [files, setFiles] = useState<FileOut[]>([])
  const [uploading, setUploading] = useState<number | null>(null)
  const [values, setValues] = useState<OptionValues>(defaults)
  const [invalid, setInvalid] = useState<Record<string, boolean>>({})
  const [params, setParams] = useSearchParams()

  // Preview state
  const [pickedFile, setPreviewFile] = useState<string | null>(null)
  const [previewPage, setPreviewPage] = useState(1)
  const [preview, setPreview] = useState<PreviewData | null>(null)
  const [previewWarn, setPreviewWarn] = useState<string[]>([])
  const [previewErr, setPreviewErr] = useState<string | null>(null)
  const [previewing, setPreviewing] = useState(false)
  const [live, setLive] = useState(true)
  const [showAfter, setShowAfter] = useState(true)
  const seq = useRef(0)
  const lastKey = useRef('')

  // Hand-over from another tool: ?file=<id>
  useEffect(() => {
    const id = params.get('file')
    if (!id) return
    getFile(id)
      .then((f) => setFiles((cur) => (cur.some((x) => x.file_id === f.file_id) ? cur : [...cur, f])))
      .catch(() => toast.error(translate('scan.enhancePage.couldNotOpenTheHanded')))
    params.delete('file')
    setParams(params, { replace: true })
  }, [params, setParams])

  // The file shown in the preview: the one picked, else the first one.
  const current = files.find((f) => f.file_id === pickedFile) ?? files[0] ?? null
  const previewFile = current?.file_id ?? null
  const maxPage = current?.page_count ?? 1

  const onFiles = async (picked: File[]) => {
    setUploading(0)
    try {
      const outs = await uploadFiles(picked, (frac) => setUploading(frac))
      setFiles((cur) => [...cur, ...outs])
    } catch (e) {
      if (!handleGatingError(e)) toast.error(tr('common.uploadFailed'), e instanceof Error ? e.message : String(e))
    } finally {
      setUploading(null)
    }
  }

  const previewBody = useMemo(() => clean(values, PREVIEW_KEYS), [values])

  const runPreview = useCallback(async () => {
    if (!previewFile) return
    const my = ++seq.current
    lastKey.current = JSON.stringify([previewFile, previewPage, previewBody])
    setPreviewing(true)
    setPreviewErr(null)
    try {
      const res = await sendJson<ToolResult>('POST', '/api/scan/preview', {
        file_id: previewFile,
        page: Math.min(Math.max(1, previewPage), maxPage),
        password: values.password || undefined,
        ...previewBody,
      })
      if (my !== seq.current) return
      setPreview(res.data as unknown as PreviewData)
      setPreviewWarn(res.warnings)
    } catch (e) {
      if (my !== seq.current) return
      if (handleGatingError(e)) return
      setPreviewErr(e instanceof Error ? e.message : String(e))
    } finally {
      if (my === seq.current) setPreviewing(false)
    }
  }, [previewFile, previewPage, maxPage, previewBody, values.password])

  // Live preview: once a first preview exists, refresh shortly after the settings or page change.
  const hasPreview = preview !== null
  const previewKey = JSON.stringify([previewFile, previewPage, previewBody])
  useEffect(() => {
    if (!live || !hasPreview || previewKey === lastKey.current) return
    const t = window.setTimeout(() => void runPreview(), 550)
    return () => window.clearTimeout(t)
  }, [live, hasPreview, previewKey, runPreview])

  const blocked = Object.values(invalid).some(Boolean)
  const start = () => {
    if (!files.length) return
    void state.run(tool.endpoint, { file_ids: files.map((f) => f.file_id), ...clean(values) })
  }

  return (
    <ScanShell toolId={TOOL_ID} state={state} wide>
      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]">
        <div className="min-w-0 space-y-6">
          <Section title={tr('scan.enhancePage.scans')} actions={files.length > 0 && <Badge tone="neutral">{tr('scan.enhancePage.lengthFileValue', { length: files.length, value: files.length === 1 ? '' : 's' })}</Badge>}>
            <UploadDropzone
              onFiles={onFiles}
              accept={SCAN_ACCEPT}
              size={files.length ? 'sm' : 'lg'}
              title={files.length ? tr('scan.enhancePage.addMoreScans') : tr('scan.enhancePage.dropScannedPdfsOrPhotos')}
              hint={tr('scan.enhancePage.pdfsOfScannedPagesJpg')}
              label={tr('scan.enhancePage.chooseScans')}
            />
            {uploading !== null && <ProgressBar value={uploading} size="sm" className="mt-3" />}
            {files.length > 0 && (
              <ul className="mt-4 divide-y divide-border rounded-xl border border-border">
                {files.map((f) => {
                  const pdf = f.name.toLowerCase().endsWith('.pdf')
                  return (
                    <li key={f.file_id} className="flex items-center gap-3 px-3 py-2 text-sm">
                      {pdf ? <FileText size={16} className="shrink-0 text-muted" /> : <FileImage size={16} className="shrink-0 text-muted" />}
                      <button
                        type="button"
                        onClick={() => {
                          setPreviewFile(f.file_id)
                          setPreviewPage(1)
                        }}
                        className={clsx('min-w-0 flex-1 truncate text-left hover:underline', f.file_id === previewFile && 'font-semibold')}
                        title={tr('scan.enhancePage.previewThisFile')}
                      >
                        {f.name}
                      </button>
                      <span className="shrink-0 text-xs text-muted">
                        {pdf && f.page_count ? `${f.page_count} p · ` : ''}
                        {formatBytes(f.size)}
                      </span>
                      <button
                        type="button"
                        onClick={() => setFiles((cur) => cur.filter((x) => x.file_id !== f.file_id))}
                        className="rounded p-1 text-muted hover:bg-surface-2 hover:text-fg"
                        aria-label={tr('scan.enhancePage.removeName', { name: f.name })}
                      >
                        <X size={14} />
                      </button>
                    </li>
                  )
                })}
              </ul>
            )}
          </Section>

          <Section title={tr('scan.enhancePage.enhancements')}>
            <OptionsForm
              tool={tool}
              values={values}
              onChange={(k, v) => setValues((cur) => ({ ...cur, [k]: v }))}
              pageCount={current?.page_count ?? null}
              onValidity={(k, ok) => setInvalid((cur) => (cur[k] === !ok ? cur : { ...cur, [k]: !ok }))}
            />
          </Section>

          <div className="flex flex-wrap items-center gap-3">
            <Button size="lg" variant="accent" onClick={start} disabled={!files.length || blocked || uploading !== null} rightIcon={<ArrowRight />}>
              {tr('scan.enhancePage.enhance')} {files.length > 1 ? tr('scan.enhancePage.lengthFiles', { length: files.length }) : 'scan'}
            </Button>
            <span className="text-xs text-muted">{tr('scan.enhancePage.pagesWithRealTextOr')}</span>
          </div>
        </div>

        <Section
          title={tr('common.preview')}
          className="lg:sticky lg:top-20 lg:self-start"
          actions={
            <div className="flex items-center gap-3">
              <Switch size="sm" checked={live} onChange={setLive} label={tr('scan.enhancePage.live')} />
              <Button size="sm" variant="secondary" onClick={() => void runPreview()} disabled={!previewFile} loading={previewing} leftIcon={preview ? <RefreshCw /> : <Eye />}>
                {preview ? tr('common.refresh') : tr('common.preview')}
              </Button>
            </div>
          }
        >
          {!previewFile ? (
            <p className="text-sm text-muted">{tr('scan.enhancePage.addAScanToSee')}</p>
          ) : (
            <div className="space-y-4">
              <div className="flex flex-wrap items-center gap-3 text-sm">
                <span className="min-w-0 truncate font-medium">{current?.name}</span>
                {maxPage > 1 && (
                  <label className="flex items-center gap-2 text-muted">
                    {tr('common.page')}
                    <input
                      type="number"
                      min={1}
                      max={maxPage}
                      value={previewPage}
                      onChange={(e) => setPreviewPage(Math.min(maxPage, Math.max(1, Number(e.target.value) || 1)))}
                      className="field h-8 w-20"
                    />
                    {tr('scan.enhancePage.ofMaxpage', { maxPage })}
                  </label>
                )}
                {preview && (
                  <div className="ml-auto inline-flex rounded-lg border border-border p-0.5 text-xs lg:hidden" role="group" aria-label={tr('common.show')}>
                    {(['Before', 'After'] as const).map((l) => (
                      <button
                        key={l}
                        type="button"
                        onClick={() => setShowAfter(l === 'After')}
                        className={clsx('rounded-md px-2.5 py-1', (l === 'After') === showAfter ? 'bg-surface-2 font-semibold text-fg' : 'text-muted')}
                      >
                        {l}
                      </button>
                    ))}
                  </div>
                )}
              </div>
              {previewErr && <ErrorNote message={previewErr} />}
              {previewWarn.map((w) => (
                <p key={w} className="rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:bg-amber-500/10 dark:text-amber-200">
                  {w}
                </p>
              ))}
              {preview ? (
                <>
                  <div className={clsx('grid gap-3 lg:grid-cols-2', previewing && 'opacity-60 transition-opacity')}>
                    <Figure label={tr('common.before')} src={preview.before} className={clsx(showAfter && 'hidden lg:block')} />
                    <Figure label={tr('common.after')} src={preview.after} className={clsx(!showAfter && 'hidden lg:block')} />
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {preview.angle !== 0 && <Badge tone="info">{tr('scan.enhancePage.straightenedValueAngle', { value: preview.angle > 0 ? '+' : '', angle: preview.angle })}</Badge>}
                    {preview.rotation !== 0 && <Badge tone="info">{tr('scan.enhancePage.rotatedRotation', { rotation: preview.rotation })}</Badge>}
                    {preview.perspective && <Badge tone="info">{tr('scan.enhancePage.perspectiveFixed')}</Badge>}
                    {preview.cropped && <Badge tone="info">{tr('scan.enhancePage.cropped')}</Badge>}
                    {preview.ops.length === 0 && <Badge tone="neutral">{tr('scan.enhancePage.noChange')}</Badge>}
                    {preview.ops
                      .filter((o) => !/^(deskew|perspective|crop|rotate)/.test(o))
                      .map((o) => (
                        <Badge key={o} tone="neutral">
                          {o}
                        </Badge>
                      ))}
                  </div>
                </>
              ) : previewing ? (
                <Skeleton className="aspect-[3/4] w-full rounded-xl" />
              ) : (
                <p className="text-sm text-muted">{tr('scan.enhancePage.pressPreviewToRenderThis')}</p>
              )}
            </div>
          )}
        </Section>
      </div>
    </ScanShell>
  )
}

function Figure({ label, src, className }: { label: string; src: string; className?: string }) {
  const tr = useT()
  return (
    <figure className={clsx('min-w-0', className)}>
      <figcaption className="mb-1.5 text-xs font-medium text-muted">{label}</figcaption>
      <div className="overflow-hidden rounded-xl border border-border bg-[repeating-conic-gradient(var(--color-surface-2)_0_25%,transparent_0_50%)] bg-[length:16px_16px]">
        <img src={src} alt={tr('scan.enhancePage.labelEnhancement', { label })} className="mx-auto block h-auto max-h-[70vh] w-auto max-w-full" />
      </div>
    </figure>
  )
}
