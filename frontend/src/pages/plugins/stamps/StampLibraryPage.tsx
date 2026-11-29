/**
 * Stamp library (Acrobat's Stamp tool): browse built-in and custom stamps by category, click on a
 * page to place them, drag to adjust, then apply them as Stamp comments or burned into the page.
 * The "Manage library" tab handles identity, custom stamps and categories.
 */
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type MouseEvent as ReactMouseEvent, type PointerEvent as ReactPointerEvent } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { Building2, ChevronLeft, ChevronRight, CircleExclamationPoint, Copy, FileUp, Stamp, Trash2, X } from 'lucide-react'
import clsx from 'clsx'
import { CATEGORY_LABELS, TOOLS_BY_ID } from '../../../lib/tools'
import { CATEGORY_META, categoryAccent } from '../../../lib/theme'
import { useEntitlement } from '../../../lib/auth'
import { getFile, runTool, uploadFiles, type FileOut, type ToolResult } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import ToolIcon from '../../../components/ToolIcon'
import UpgradeCard from '../../../components/UpgradeCard'
import UploadDropzone from '../../../components/UploadDropzone'
import ResultsStep from '../../../tools/ResultsStep'
import { Button, ProgressBar, Segmented, Skeleton, Switch, toast } from '../../../components/ui'
import StampThumb from './StampThumb'
import ManagePanel from './ManagePanel'
import { duplicateCustom, errorText, getLibrary, previewPath, useBlobUrl, type Library, type StampItem } from './stampApi'
import { useT } from '../../../lib/i18n'

const TOOL_ID = 'stamp-library'
const RENDER_SCALE = 1.5

interface Placement {
  key: string
  stamp: StampItem
  page: number
  /** Top-left of the (rotated) bounding box, PDF points from the page's top-left as displayed. */
  x: number
  y: number
  width: number
  aspect: number
  rotation: number
  opacity: number
  asAnnotation: boolean
}

const DATE_FORMATS = [
  ['%b %d, %Y', 'Nov 28, 2026'],
  ['%d %b %Y', '28 Nov 2026'],
  ['%Y-%m-%d', '2026-11-28'],
  ['%m/%d/%Y', '11/28/2026'],
  ['%d/%m/%Y', '28/11/2026'],
  ['%d.%m.%Y', '28.11.2026'],
]
const TIME_FORMATS = [
  ['%I:%M %p', '02:35 PM'],
  ['%H:%M', '14:35'],
  ['%H:%M:%S', '14:35:08'],
]

function bboxSize(w: number, h: number, deg: number): [number, number] {
  const a = (deg * Math.PI) / 180
  const c = Math.abs(Math.cos(a))
  const s = Math.abs(Math.sin(a))
  return [w * c + h * s, w * s + h * c]
}

function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || ''
  } catch {
    return ''
  }
}

/** Page image (authenticated fetch) with its size in PDF points. */
function usePageImage(fileId: string | null, page: number, password: string) {
  const path = fileId ? `/api/files/${fileId}/pages/${page}/render?scale=${RENDER_SCALE}${password ? `&password=${encodeURIComponent(password)}` : ''}` : null
  const { url, aspect, size: px } = useBlobUrl(path)
  const size: [number, number] | null = px ? [px[0] / RENDER_SCALE, px[1] / RENDER_SCALE] : null
  return { url, aspect, size }
}

function PlacedStamp({
  p,
  pageSize,
  selected,
  name,
  onSelect,
  onMove,
  onRemove,
}: {
  p: Placement
  pageSize: [number, number]
  selected: boolean
  name: string
  onSelect: () => void
  onMove: (x: number, y: number) => void
  onRemove: () => void
}) {
  const t = useT()
  const { url } = useBlobUrl(previewPath(p.stamp, 360, name))
  const drag = useRef<{ sx: number; sy: number; x: number; y: number; scale: number } | null>(null)
  const h = p.width * p.aspect
  const [bw, bh] = bboxSize(p.width, h, p.rotation)
  const [pw, ph] = pageSize

  const down = (e: ReactPointerEvent<HTMLDivElement>) => {
    e.stopPropagation()
    onSelect()
    const parent = e.currentTarget.parentElement?.getBoundingClientRect()
    if (!parent) return
    e.currentTarget.setPointerCapture(e.pointerId)
    drag.current = { sx: e.clientX, sy: e.clientY, x: p.x, y: p.y, scale: pw / parent.width }
  }
  const move = (e: ReactPointerEvent<HTMLDivElement>) => {
    const d = drag.current
    if (!d) return
    onMove(d.x + (e.clientX - d.sx) * d.scale, d.y + (e.clientY - d.sy) * d.scale)
  }
  const up = () => {
    drag.current = null
  }

  return (
    <div
      role="button"
      tabIndex={0}
      aria-label={t('stamps.stampLibraryPage.labelStampDragToMove', { label: p.stamp.label })}
      onPointerDown={down}
      onPointerMove={move}
      onPointerUp={up}
      onClick={(e) => e.stopPropagation()}
      onKeyDown={(e) => {
        if (e.key === 'Delete' || e.key === 'Backspace') onRemove()
      }}
      className={clsx('absolute cursor-move touch-none outline-none', selected && 'ring-2 ring-brand-500 ring-offset-1')}
      style={{ left: `${(p.x / pw) * 100}%`, top: `${(p.y / ph) * 100}%`, width: `${(bw / pw) * 100}%`, height: `${(bh / ph) * 100}%` }}
    >
      {url && (
        <img
          src={url}
          alt=""
          draggable={false}
          className="pointer-events-none absolute top-1/2 left-1/2 max-w-none"
          style={{
            width: `${(p.width / bw) * 100}%`,
            height: `${(h / bh) * 100}%`,
            transform: `translate(-50%, -50%) rotate(${-p.rotation}deg)`,
            opacity: p.opacity,
          }}
        />
      )}
      {selected && (
        <button
          type="button"
          aria-label={t('stamps.stampLibraryPage.removeStamp')}
          onPointerDown={(e) => e.stopPropagation()}
          onClick={(e) => {
            e.stopPropagation()
            onRemove()
          }}
          className="absolute -top-3 -right-3 grid size-6 place-items-center rounded-full bg-red-600 text-white shadow"
        >
          <X size={14} />
        </button>
      )}
    </div>
  )
}

export default function StampLibraryPage() {
  const t = useT()
  const tool = TOOLS_BY_ID[TOOL_ID]
  const navigate = useNavigate()
  const [params] = useSearchParams()
  const entitlement = useEntitlement(TOOL_ID)
  const acc = categoryAccent(tool.category)

  const [tab, setTab] = useState<'stamp' | 'manage'>('stamp')
  const [library, setLibrary] = useState<Library | null>(null)
  const [libError, setLibError] = useState<string | null>(null)
  const [category, setCategory] = useState<string>('')
  const [selectedStamp, setSelectedStamp] = useState<StampItem | null>(null)
  const [aspects, setAspects] = useState<Record<string, number>>({})

  const [file, setFile] = useState<FileOut | null>(null)
  const [uploading, setUploading] = useState<number | null>(null)
  const [password, setPassword] = useState('')
  const [page, setPage] = useState(1)
  const [placements, setPlacements] = useState<Placement[]>([])
  const [selectedKey, setSelectedKey] = useState<string | null>(null)

  const [width, setWidth] = useState(150)
  const [rotation, setRotation] = useState(0)
  const [opacity, setOpacity] = useState(1)
  const [asAnnotation, setAsAnnotation] = useState(true)
  const [repeat, setRepeat] = useState('')
  const [nameOverride, setNameOverride] = useState('')
  const [dateFormat, setDateFormat] = useState(DATE_FORMATS[0][0])
  const [timeFormat, setTimeFormat] = useState(TIME_FORMATS[0][0])
  const [timezone, setTimezone] = useState(browserTimeZone())
  const [author, setAuthor] = useState('')

  const [phase, setPhase] = useState<'input' | 'running' | 'done'>('input')
  const [progress, setProgress] = useState<{ frac: number | null; message: string }>({ frac: null, message: '' })
  const [result, setResult] = useState<ToolResult | null>(null)
  const [runError, setRunError] = useState<string | null>(null)
  const [elapsed, setElapsed] = useState<number | undefined>()

  const reload = useCallback(() => {
    getLibrary()
      .then((lib) => {
        setLibrary(lib)
        setLibError(null)
        setCategory((c) => c || lib.categories[0]?.name || '')
      })
      .catch((e) => setLibError(errorText(e)))
  }, [])
  useEffect(reload, [reload])

  useEffect(() => {
    const id = params.get('file')
    if (id) getFile(id).then(setFile).catch(() => undefined)
  }, [params])

  const { url: pageUrl, size: pageSize } = usePageImage(file?.file_id ?? null, page, password)
  const pageCount = file?.page_count ?? 1
  const displayName = nameOverride.trim() || library?.identity.name || 'Your Name'
  const current = library?.categories.find((c) => c.name === category)
  const selected = placements.find((p) => p.key === selectedKey) ?? null

  const noteAspect = useCallback((id: string, a: number) => setAspects((cur) => (cur[id] === a ? cur : { ...cur, [id]: a })), [])

  const onFiles = async (picked: File[]) => {
    setUploading(0)
    try {
      const [out] = await uploadFiles(picked.slice(0, 1), (frac) => setUploading(frac))
      setFile(out)
      setPage(1)
      setPlacements([])
    } catch (e) {
      if (!handleGatingError(e)) toast.error(t('common.uploadFailed'), errorText(e))
    } finally {
      setUploading(null)
    }
  }

  const placeAt = (e: ReactMouseEvent<HTMLDivElement>) => {
    if (!selectedStamp || !pageSize) {
      if (!selectedStamp) toast.info(t('stamps.stampLibraryPage.pickAStampFirst'), t('stamps.stampLibraryPage.chooseAStampFromThe'))
      return
    }
    const r = e.currentTarget.getBoundingClientRect()
    const cx = ((e.clientX - r.left) / r.width) * pageSize[0]
    const cy = ((e.clientY - r.top) / r.height) * pageSize[1]
    const aspect = aspects[selectedStamp.id] ?? 0.4
    const [bw, bh] = bboxSize(width, width * aspect, rotation)
    const p: Placement = {
      key: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
      stamp: selectedStamp,
      page,
      x: cx - bw / 2,
      y: cy - bh / 2,
      width,
      aspect,
      rotation,
      opacity,
      asAnnotation,
    }
    setPlacements((cur) => [...cur, p])
    setSelectedKey(p.key)
  }

  const patch = (key: string, upd: Partial<Placement>) => setPlacements((cur) => cur.map((p) => (p.key === key ? { ...p, ...upd } : p)))
  const remove = (key: string) => setPlacements((cur) => cur.filter((p) => p.key !== key))

  const apply = async () => {
    if (!file || placements.length === 0) return
    setRunError(null)
    setPhase('running')
    setProgress({ frac: null, message: t('stamps.stampLibraryPage.stamping') })
    const started = performance.now()
    try {
      const res = await runTool(
        '/api/stamps/apply',
        {
          file_id: file.file_id,
          password: password || undefined,
          name: nameOverride.trim() || undefined,
          date_format: dateFormat,
          time_format: timeFormat,
          timezone: timezone.trim() || undefined,
          author: author.trim() || undefined,
          stamps: placements.map((p) => ({
            stamp_id: p.stamp.id,
            pages: repeat.trim() || String(p.page),
            position: { x: Math.round(p.x * 100) / 100, y: Math.round(p.y * 100) / 100 },
            width_pt: Math.round(p.width * 100) / 100,
            rotation_deg: p.rotation,
            opacity: p.opacity,
            as_annotation: p.asAnnotation,
          })),
        },
        (frac, message) => setProgress({ frac, message }),
      )
      setElapsed(performance.now() - started)
      setResult(res)
      setPhase('done')
      window.scrollTo({ top: 0, behavior: 'smooth' })
    } catch (e) {
      setPhase('input')
      if (handleGatingError(e)) return
      setRunError(errorText(e))
      toast.error(t('stamps.stampLibraryPage.stampingFailed'), errorText(e))
    }
  }

  const pagePlacements = useMemo(() => placements.filter((p) => p.page === page), [placements, page])

  const numberField = (label: string, value: number, set: (v: number) => void, min: number, max: number, step = 1) => (
    <label className="block text-sm">
      <span className="mb-1 block font-medium">{label}</span>
      <input type="number" className="field h-9 w-full" value={value} min={min} max={max} step={step} onChange={(e) => set(Math.min(max, Math.max(min, Number(e.target.value) || min)))} />
    </label>
  )

  return (
    <div className="mx-auto max-w-[90rem] px-4 py-8" style={acc.style as CSSProperties}>
      <header className="card-wash-strong relative mb-8 overflow-hidden rounded-3xl border border-border bg-surface p-6 shadow-card sm:p-8">
        <nav aria-label={t('common.breadcrumb')} className="relative mb-4 flex items-center gap-1 text-xs text-muted">
          <Link to="/" className="rounded transition hover:text-fg">
            {t('common.allTools')}
          </Link>
          <ChevronRight size={12} aria-hidden="true" />
          <Link to={`/#cat-${tool.category}`} className={clsx('rounded font-medium transition hover:underline', acc.text)}>
            {CATEGORY_LABELS[tool.category]}
          </Link>
        </nav>
        <div className="relative flex flex-wrap items-start gap-4 sm:gap-5">
          <span className={clsx('grid size-14 shrink-0 place-items-center rounded-2xl sm:size-16', acc.tile)}>
            <ToolIcon name={tool.icon} size={30} />
          </span>
          <div className="min-w-0 flex-1">
            <div className={clsx('text-eyebrow mb-1', acc.text)}>{CATEGORY_META[tool.category].eyebrow}</div>
            <h1 className="text-title text-[1.75rem] sm:text-4xl">{tool.name}</h1>
            <p className="mt-2 max-w-[60ch] text-[15px] leading-relaxed text-pretty text-muted">{tool.description}</p>
          </div>
          {phase !== 'done' && (
            <Segmented
              aria-label={t('stamps.stampLibraryPage.mode')}
              value={tab}
              onChange={setTab}
              options={[
                { value: 'stamp', label: t('stamps.stampLibraryPage.stampAPdf') },
                { value: 'manage', label: t('stamps.stampLibraryPage.manageLibrary') },
              ]}
            />
          )}
        </div>
      </header>

      {!entitlement.allowed && phase !== 'done' && <UpgradeCard tier={entitlement.requiredPlan} toolName={tool.name} className="mb-6" />}
      {libError && <ErrorNote message={t('stamps.stampLibraryPage.couldNotLoadTheStamp', { libError })} />}

      {phase === 'done' && result ? (
        <ResultsStep
          tool={tool}
          result={result}
          inputs={[]}
          elapsedMs={elapsed}
          onStartOver={() => {
            setResult(null)
            setPhase('input')
          }}
          onContinue={(id, fileId) => navigate(`/tools/${id}?file=${encodeURIComponent(fileId)}`)}
        />
      ) : phase === 'running' ? (
        <div className="rounded-2xl border border-border bg-surface p-6 shadow-card" role="status" aria-live="polite">
          <p className="mb-3 text-sm font-medium">{progress.message || t('common.working')}</p>
          <ProgressBar value={progress.frac} size="md" />
        </div>
      ) : tab === 'manage' ? (
        library ? <ManagePanel library={library} onChanged={reload} /> : <Skeleton className="h-64 w-full rounded-2xl" />
      ) : (
        <div className="grid gap-6 lg:grid-cols-[22rem_minmax(0,1fr)_18rem]">
          {/* Library */}
          <section className="rounded-2xl border border-border bg-surface p-4 shadow-card" aria-label={t('stamps.stampLibraryPage.stampLibrary')}>
            <label className="mb-3 block text-sm">
              <span className="mb-1 block font-medium">{t('common.category')}</span>
              <select className="field h-9 w-full" value={category} onChange={(e) => setCategory(e.target.value)}>
                {library && (
                  <>
                    <optgroup label={t('common.builtIn')}>
                      {library.categories
                        .filter((c) => c.builtin)
                        .map((c) => (
                          <option key={c.id} value={c.name}>
                            {c.name} ({c.stamps.length})
                          </option>
                        ))}
                    </optgroup>
                    {library.categories.some((c) => !c.builtin && !c.shared) && (
                      <optgroup label={t('stamps.stampLibraryPage.yourStamps')}>
                        {library.categories
                          .filter((c) => !c.builtin && !c.shared)
                          .map((c) => (
                            <option key={c.id} value={c.name}>
                              {c.name} ({c.stamps.length})
                            </option>
                          ))}
                      </optgroup>
                    )}
                    {library.categories.some((c) => c.shared) && (
                      <optgroup label={t('common.organization')}>
                        {library.categories
                          .filter((c) => c.shared)
                          .map((c) => (
                            <option key={c.id} value={c.name}>
                              {t('stamps.stampLibraryPage.nameSharedLength', { name: c.name, length: c.stamps.length })}
                            </option>
                          ))}
                      </optgroup>
                    )}
                  </>
                )}
              </select>
            </label>
            {current?.shared && <OrganizationNote stamp={selectedStamp && current.stamps.some((x) => x.id === selectedStamp.id) ? selectedStamp : null} onCopied={reload} />}
            {!library ? (
              <Skeleton className="h-80 w-full rounded-xl" />
            ) : current && current.stamps.length > 0 ? (
              <div className="grid max-h-[60vh] grid-cols-2 gap-2 overflow-y-auto pr-1">
                {current.stamps.map((s) => (
                  <StampThumb
                    key={s.id}
                    stamp={s}
                    name={displayName}
                    selected={selectedStamp?.id === s.id}
                    onSelect={() => setSelectedStamp(s)}
                    onAspect={(a) => noteAspect(s.id, a)}
                  />
                ))}
              </div>
            ) : (
              <p className="text-sm text-muted">
                {t('stamps.stampLibraryPage.noStampsHereYet')}
                <button type="button" className="text-brand-600 underline dark:text-brand-300" onClick={() => setTab('manage')}>
                  {t('stamps.stampLibraryPage.createACustomStamp')}
                </button>
              </p>
            )}
            <p className="mt-3 text-xs text-muted">{selectedStamp ? t('stamps.stampLibraryPage.selectedLabelClickThePage', { label: selectedStamp.label }) : t('stamps.stampLibraryPage.pickAStampThenClick')}</p>
          </section>

          {/* Page */}
          <section className="min-w-0 rounded-2xl border border-border bg-surface p-4 shadow-card" aria-label={t('common.page')}>
            {runError && <ErrorNote message={runError} />}
            {!file ? (
              <UploadDropzone
                multiple={false}
                accept={{ 'application/pdf': ['.pdf'] }}
                onFiles={onFiles}
                disabled={uploading !== null}
                title={uploading !== null ? t('stamps.stampLibraryPage.uploadingRound', { round: Math.round(uploading * 100) }) : t('stamps.stampLibraryPage.dropThePdfToStamp')}
              />
            ) : (
              <>
                <div className="mb-3 flex flex-wrap items-center gap-2">
                  <span className="min-w-0 flex-1 truncate text-sm font-medium">{file.name}</span>
                  <Button size="sm" variant="ghost" aria-label={t('common.previousPage')} disabled={page <= 1} onClick={() => setPage(page - 1)}>
                    <ChevronLeft />
                  </Button>
                  <span className="text-sm tabular-nums">
                    {page} / {pageCount}
                  </span>
                  <Button size="sm" variant="ghost" aria-label={t('common.nextPage')} disabled={page >= pageCount} onClick={() => setPage(page + 1)}>
                    <ChevronRight />
                  </Button>
                  <Button size="sm" variant="secondary" leftIcon={<FileUp />} onClick={() => setFile(null)}>
                    {t('stamps.stampLibraryPage.otherPdf')}
                  </Button>
                </div>
                <div className="flex justify-center rounded-xl bg-surface-2 p-3">
                  {pageUrl && pageSize ? (
                    <div className="relative w-full max-w-3xl cursor-crosshair select-none" onClick={placeAt} role="presentation">
                      <img src={pageUrl} alt={t('stamps.stampLibraryPage.pagePage', { page })} className="block h-auto w-full rounded bg-white shadow" draggable={false} />
                      {pagePlacements.map((p) => (
                        <PlacedStamp
                          key={p.key}
                          p={p}
                          pageSize={pageSize}
                          name={displayName}
                          selected={p.key === selectedKey}
                          onSelect={() => setSelectedKey(p.key)}
                          onMove={(x, y) => patch(p.key, { x, y })}
                          onRemove={() => remove(p.key)}
                        />
                      ))}
                    </div>
                  ) : (
                    <div className="w-full max-w-3xl space-y-3">
                      <Skeleton className="aspect-[3/4] w-full rounded" />
                      <label className="block text-sm">
                        <span className="mb-1 block font-medium">{t('stamps.stampLibraryPage.pdfPasswordIfProtected')}</span>
                        <input type="password" className="field h-9 w-64" value={password} onChange={(e) => setPassword(e.target.value)} />
                      </label>
                    </div>
                  )}
                </div>
              </>
            )}
          </section>

          {/* Settings */}
          <section className="space-y-4 rounded-2xl border border-border bg-surface p-4 shadow-card" aria-label={t('stamps.stampLibraryPage.stampSettings')}>
            <h2 className="text-sm font-semibold">{selected ? t('stamps.stampLibraryPage.selectedLabel', { label: selected.stamp.label }) : t('stamps.stampLibraryPage.newStamps')}</h2>
            {numberField(t('stamps.stampLibraryPage.widthPt'), selected ? Math.round(selected.width) : width, (v) => (selected ? patch(selected.key, { width: v }) : setWidth(v)), 10, 2000)}
            {numberField(t('stamps.stampLibraryPage.rotationCounterClockwise'), selected ? selected.rotation : rotation, (v) => (selected ? patch(selected.key, { rotation: v }) : setRotation(v)), -360, 360, 5)}
            {numberField(t('stamps.stampLibraryPage.opacity'), selected ? selected.opacity : opacity, (v) => (selected ? patch(selected.key, { opacity: v }) : setOpacity(v)), 0.05, 1, 0.05)}
            <Switch
              checked={selected ? selected.asAnnotation : asAnnotation}
              onChange={(v) => (selected ? patch(selected.key, { asAnnotation: v }) : setAsAnnotation(v))}
              label={t('stamps.stampLibraryPage.keepAsAComment')}
              description={t('stamps.stampLibraryPage.untickToBurnTheStamp')}
            />
            {selected && (
              <div className="flex gap-2">
                <Button size="sm" variant="secondary" onClick={() => setSelectedKey(null)}>
                  {t('common.done')}
                </Button>
                <Button size="sm" variant="ghost" leftIcon={<Trash2 />} onClick={() => remove(selected.key)}>
                  {t('common.remove')}
                </Button>
              </div>
            )}
            <hr className="border-border" />
            <label className="block text-sm">
              <span className="mb-1 block font-medium">{t('stamps.stampLibraryPage.repeatOnPages')}</span>
              <input className="field h-9 w-full" placeholder={t('stamps.stampLibraryPage.onlyThePageClickedE')} value={repeat} onChange={(e) => setRepeat(e.target.value)} />
            </label>
            <label className="block text-sm">
              <span className="mb-1 block font-medium">{t('stamps.stampLibraryPage.nameOnDynamicStamps')}</span>
              <input className="field h-9 w-full" placeholder={library?.identity.name || t('stamps.stampLibraryPage.yourSavedIdentity')} value={nameOverride} onChange={(e) => setNameOverride(e.target.value)} maxLength={200} />
            </label>
            <div className="grid grid-cols-2 gap-2">
              <label className="block text-sm">
                <span className="mb-1 block font-medium">{t('common.date')}</span>
                <select className="field h-9 w-full" value={dateFormat} onChange={(e) => setDateFormat(e.target.value)}>
                  {DATE_FORMATS.map(([v, l]) => (
                    <option key={v} value={v}>
                      {l}
                    </option>
                  ))}
                </select>
              </label>
              <label className="block text-sm">
                <span className="mb-1 block font-medium">{t('stamps.stampLibraryPage.time')}</span>
                <select className="field h-9 w-full" value={timeFormat} onChange={(e) => setTimeFormat(e.target.value)}>
                  {TIME_FORMATS.map(([v, l]) => (
                    <option key={v} value={v}>
                      {l}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <label className="block text-sm">
              <span className="mb-1 block font-medium">{t('stamps.stampLibraryPage.timeZone')}</span>
              <input className="field h-9 w-full" value={timezone} onChange={(e) => setTimezone(e.target.value)} maxLength={64} />
            </label>
            <label className="block text-sm">
              <span className="mb-1 block font-medium">{t('stamps.stampLibraryPage.commentAuthor')}</span>
              <input className="field h-9 w-full" placeholder={t('stamps.stampLibraryPage.defaultsToYourName')} value={author} onChange={(e) => setAuthor(e.target.value)} maxLength={200} />
            </label>
            <Button block leftIcon={<Stamp />} disabled={!file || placements.length === 0 || !entitlement.allowed} onClick={apply}>
              {t('stamps.stampLibraryPage.applyLengthStampValue', { length: placements.length || '', value: placements.length === 1 ? '' : 's' })}
            </Button>
          </section>
        </div>
      )}
    </div>
  )
}

function ErrorNote({ message }: { message: string }) {
  return (
    <div className="mb-4 flex items-start gap-2 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-200" role="alert">
      <CircleExclamationPoint size={16} className="mt-0.5 shrink-0" />
      <span className="min-w-0 break-words">{message}</span>
    </div>
  )
}


/** The Organization section: shared stamps are read-only; "Duplicate to mine" makes an editable copy. */
function OrganizationNote({ stamp, onCopied }: { stamp: StampItem | null; onCopied: () => void }) {
  const t = useT()
  const [busy, setBusy] = useState(false)
  const copy = async () => {
    if (!stamp) return
    setBusy(true)
    try {
      const r = await duplicateCustom(stamp.id)
      toast.success(t('stamps.stampLibraryPage.copiedToYourStamps'), t('stamps.stampLibraryPage.labelIsNowInCategory', { label: r.stamp.label, category: r.stamp.category }))
      onCopied()
    } catch (e) {
      if (!handleGatingError(e)) toast.error(t('stamps.stampLibraryPage.couldNotDuplicateTheStamp'), errorText(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="mb-3 rounded-xl border border-sky-200 bg-sky-50 p-3 text-xs text-sky-900 dark:border-sky-500/30 dark:bg-sky-500/10 dark:text-sky-100">
      <p className="flex items-center gap-1.5 font-medium">
        <Building2 size={13} aria-hidden="true" /> {t('stamps.stampLibraryPage.sharedByYourOrganization')}
      </p>
      <p className="mt-1 opacity-80">{stamp ? t('stamps.stampLibraryPage.labelValueReadOnlyPlace', { label: stamp.label, value: stamp.org_name ? ` · ${stamp.org_name}` : '' }) : t('stamps.stampLibraryPage.theseStampsAreReadOnly')}</p>
      {stamp && (
        <Button className="mt-2" size="xs" variant="secondary" leftIcon={<Copy />} loading={busy} onClick={() => void copy()}>
          {t('common.duplicateToMine')}
        </Button>
      )}
    </div>
  )
}
