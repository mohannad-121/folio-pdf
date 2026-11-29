import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { ArrowDown, ArrowRight, ArrowUp, FileImage, FileText, X } from 'lucide-react'
import { TOOLS_BY_ID } from '../../../lib/tools'
import { formatBytes, getFile, uploadFiles, type FileOut } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import UploadDropzone from '../../../components/UploadDropzone'
import OptionsForm from '../../../tools/OptionsForm'
import type { OptionValues } from '../../../tools/types'
import { Badge, Button, ProgressBar, toast } from '../../../components/ui'
import ScanShell, { Section } from './ScanShell'
import { SCAN_ACCEPT, useScanRun } from './run'
import { translate, useT } from '../../../lib/i18n'

const TOOL_ID = 'append-scan'

function defaults(): OptionValues {
  const out: OptionValues = {}
  for (const f of TOOLS_BY_ID[TOOL_ID].options ?? []) {
    if ('default' in f && f.default !== undefined) out[f.key] = f.default
  }
  return out
}

/** Add Scanned Pages: one target PDF plus any number of scans (images or PDFs), in order. */
export default function AppendPage() {
  const t = useT()
  const tool = TOOLS_BY_ID[TOOL_ID]
  const state = useScanRun(tool)
  const [params, setParams] = useSearchParams()
  const [target, setTarget] = useState<FileOut | null>(null)
  const [scans, setScans] = useState<FileOut[]>([])
  const [uploading, setUploading] = useState<{ which: 'target' | 'scans'; frac: number } | null>(null)
  const [values, setValues] = useState<OptionValues>(defaults)
  const [invalid, setInvalid] = useState<Record<string, boolean>>({})

  // Hand-over from another tool: ?file=<id> becomes the target PDF.
  useEffect(() => {
    const id = params.get('file')
    if (!id) return
    getFile(id)
      .then(setTarget)
      .catch(() => toast.error(translate('scan.appendPage.couldNotOpenTheHanded')))
    params.delete('file')
    setParams(params, { replace: true })
  }, [params, setParams])

  const upload = async (picked: File[], which: 'target' | 'scans') => {
    setUploading({ which, frac: 0 })
    try {
      const outs = await uploadFiles(which === 'target' ? picked.slice(0, 1) : picked, (frac) => setUploading({ which, frac }))
      if (which === 'target') setTarget(outs[0] ?? null)
      else setScans((cur) => [...cur, ...outs])
    } catch (e) {
      if (!handleGatingError(e)) toast.error(t('common.uploadFailed'), e instanceof Error ? e.message : String(e))
    } finally {
      setUploading(null)
    }
  }

  const move = (i: number, d: -1 | 1) =>
    setScans((cur) => {
      const j = i + d
      if (j < 0 || j >= cur.length) return cur
      const copy = cur.slice()
      ;[copy[i], copy[j]] = [copy[j], copy[i]]
      return copy
    })

  const blocked = Object.values(invalid).some(Boolean)
  const start = () => {
    if (!target || !scans.length) return
    const body: Record<string, unknown> = { file_id: target.file_id, file_ids: scans.map((s) => s.file_id) }
    for (const [k, v] of Object.entries(values)) if (v !== undefined && v !== '') body[k] = v
    void state.run(tool.endpoint, body)
  }

  return (
    <ScanShell toolId={TOOL_ID} state={state}>
      <div className="grid gap-6 lg:grid-cols-2">
        <div className="min-w-0 space-y-6">
          <Section title={t('scan.appendPage.n1PdfToAddPages')}>
            {target ? (
              <div className="flex items-center gap-3 rounded-xl border border-border px-3 py-2 text-sm">
                <FileText size={16} className="shrink-0 text-muted" />
                <span className="min-w-0 flex-1 truncate font-medium">{target.name}</span>
                <span className="shrink-0 text-xs text-muted">
                  {target.page_count ? `${target.page_count} p · ` : ''}
                  {formatBytes(target.size)}
                </span>
                <button type="button" onClick={() => setTarget(null)} className="rounded p-1 text-muted hover:bg-surface-2 hover:text-fg" aria-label={t('scan.appendPage.removeName', { name: target.name })}>
                  <X size={14} />
                </button>
              </div>
            ) : (
              <UploadDropzone onFiles={(f) => void upload(f, 'target')} accept={{ 'application/pdf': ['.pdf'] }} multiple={false} size="sm" title={t('scan.appendPage.dropThePdf')} hint={t('scan.appendPage.theDocumentTheScansGo')} label={t('common.chooseAPdf')} />
            )}
            {uploading?.which === 'target' && <ProgressBar value={uploading.frac} size="sm" className="mt-3" />}
          </Section>

          <Section title={t('scan.appendPage.n2ScansToAdd')} actions={scans.length > 0 && <Badge tone="neutral">{t('scan.appendPage.lengthFileValue', { length: scans.length, value: scans.length === 1 ? '' : 's' })}</Badge>}>
            <UploadDropzone
              onFiles={(f) => void upload(f, 'scans')}
              accept={SCAN_ACCEPT}
              size="sm"
              title={scans.length ? t('scan.appendPage.addMoreScans') : t('scan.appendPage.dropScansOrPhotos')}
              hint={t('scan.appendPage.jpgPngTiffOrScanned')}
              label={t('scan.appendPage.chooseScans')}
            />
            {uploading?.which === 'scans' && <ProgressBar value={uploading.frac} size="sm" className="mt-3" />}
            {scans.length > 0 && (
              <ol className="mt-4 divide-y divide-border rounded-xl border border-border">
                {scans.map((f, i) => {
                  const pdf = f.name.toLowerCase().endsWith('.pdf')
                  return (
                    <li key={f.file_id} className="flex items-center gap-2 px-3 py-2 text-sm">
                      <span className="w-5 shrink-0 text-right text-xs text-muted tabular-nums">{i + 1}</span>
                      {pdf ? <FileText size={16} className="shrink-0 text-muted" /> : <FileImage size={16} className="shrink-0 text-muted" />}
                      <span className="min-w-0 flex-1 truncate">{f.name}</span>
                      <span className="shrink-0 text-xs text-muted">{formatBytes(f.size)}</span>
                      <button type="button" onClick={() => move(i, -1)} disabled={i === 0} className="rounded p-1 text-muted hover:bg-surface-2 hover:text-fg disabled:opacity-30" aria-label={t('scan.appendPage.moveNameUp', { name: f.name })}>
                        <ArrowUp size={14} />
                      </button>
                      <button type="button" onClick={() => move(i, 1)} disabled={i === scans.length - 1} className="rounded p-1 text-muted hover:bg-surface-2 hover:text-fg disabled:opacity-30" aria-label={t('scan.appendPage.moveNameDown', { name: f.name })}>
                        <ArrowDown size={14} />
                      </button>
                      <button type="button" onClick={() => setScans((cur) => cur.filter((x) => x.file_id !== f.file_id))} className="rounded p-1 text-muted hover:bg-surface-2 hover:text-fg" aria-label={t('scan.appendPage.removeName', { name: f.name })}>
                        <X size={14} />
                      </button>
                    </li>
                  )
                })}
              </ol>
            )}
          </Section>
        </div>

        <div className="min-w-0 space-y-6">
          <Section title={t('scan.appendPage.n3WhereAndHow')}>
            <OptionsForm
              tool={tool}
              values={values}
              onChange={(k, v) => setValues((cur) => ({ ...cur, [k]: v }))}
              pageCount={target?.page_count ?? null}
              onValidity={(k, ok) => setInvalid((cur) => (cur[k] === !ok ? cur : { ...cur, [k]: !ok }))}
            />
          </Section>
          <div className="flex flex-wrap items-center gap-3">
            <Button size="lg" variant="accent" onClick={start} disabled={!target || !scans.length || blocked || uploading !== null} rightIcon={<ArrowRight />}>
              {t('common.add2')} {scans.length > 1 ? t('scan.appendPage.lengthScans', { length: scans.length }) : 'scan'}
            </Button>
            {!target && <span className="text-xs text-muted">{t('scan.appendPage.chooseThePdfFirst')}</span>}
          </div>
        </div>
      </div>
    </ScanShell>
  )
}
