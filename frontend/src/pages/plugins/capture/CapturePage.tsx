/**
 * Scan with Camera (Adobe Scan parity): camera -> pages (crop, rotate, filter, reorder) -> PDF.
 * Business-card mode reads a card into a contact. The server warps and filters at full resolution
 * and adds OCR (app/tools/capture.py); this page previews everything on the device first.
 */
import { useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent, type ReactNode } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import clsx from 'clsx'
import {
  ArrowLeft,
  ArrowRight,
  Camera as CameraIcon,
  Crop,
  Download,
  ExternalLink,
  FileText,
  Images,
  LoaderCircle,
  Plus,
  RotateCw,
  ScanLine,
  Share2,
  Trash,
} from 'lucide-react'
import { ApiError, downloadUrl, getJson, runTool, uploadFiles, type FileOut, type ToolResult } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { Button, Segmented, Switch, toast } from '../../../components/ui'
import Camera, { type CaptureMode } from './Camera'
import CropEditor, { type CropResult } from './CropEditor'
import BusinessCard from './BusinessCard'
import { FILTERS, type FilterName } from './imaging'
import { makePage, renderPreview, revokePage, type CapturedPage } from './pages'
import { InstallButton } from './UpdateToast'
import { takeHandoff } from './pwa'
import type { Quad } from './detect'
import { translate, useT } from '../../../lib/i18n'

type View = 'home' | 'camera' | 'review' | 'card' | 'done'
type PageSize = 'fit' | 'a4' | 'letter'

interface CaptureStatus {
  ocr: boolean
  max_pages: number
}

const PREFS_KEY = 'folio.capture.prefs'

interface Prefs {
  filter: FilterName
  auto: boolean
  ocr: boolean
  language: string
  pageSize: PageSize
}

function loadPrefs(): Prefs {
  const d: Prefs = { filter: 'auto', auto: true, ocr: true, language: 'eng', pageSize: 'fit' }
  try {
    const raw = localStorage.getItem(PREFS_KEY)
    if (!raw) return d
    const p = JSON.parse(raw) as Partial<Prefs>
    return {
      filter: FILTERS.some((f) => f.value === p.filter) ? (p.filter as FilterName) : d.filter,
      auto: typeof p.auto === 'boolean' ? p.auto : d.auto,
      ocr: typeof p.ocr === 'boolean' ? p.ocr : d.ocr,
      language: typeof p.language === 'string' && /^[A-Za-z_+]{3,60}$/.test(p.language) ? p.language : d.language,
      pageSize: p.pageSize === 'a4' || p.pageSize === 'letter' ? p.pageSize : 'fit',
    }
  } catch {
    return d
  }
}

function savePrefs(p: Prefs) {
  try {
    localStorage.setItem(PREFS_KEY, JSON.stringify(p))
  } catch {
    /* private mode */
  }
}

function defaultName(): string {
  const d = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  return translate('capture.capturePage.scanFullyearPadPad2Pad3', { fullYear: d.getFullYear(), pad: pad(d.getMonth() + 1), pad2: pad(d.getDate()), pad3: pad(d.getHours()), pad4: pad(d.getMinutes()) })
}

const keyOf = (p: CapturedPage, docFilter: FilterName) => `${p.quad.flat().map((v) => v.toFixed(4)).join(',')}|${p.rotation}|${p.filter ?? docFilter}`

const coarsePointer = () => typeof window !== 'undefined' && !!window.matchMedia?.('(pointer: coarse)').matches

const selectCls =
  'block min-h-11 w-full rounded-lg border border-border-strong bg-surface px-3 text-base text-fg focus-visible:border-brand-500 focus-visible:outline-2 focus-visible:outline-brand-500 sm:text-sm'

export default function CapturePage() {
  const t = useT()
  const location = useLocation()
  const navigate = useNavigate()
  const initialMode: CaptureMode = location.pathname.endsWith('business-card') || new URLSearchParams(location.search).get('mode') === 'card' ? 'card' : 'doc'
  const [mode, setMode] = useState<CaptureMode>(initialMode)
  const [view, setView] = useState<View>(() => (coarsePointer() ? 'camera' : 'home'))
  const [pages, setPages] = useState<CapturedPage[]>([])
  const [cardPage, setCardPage] = useState<CapturedPage | null>(null)
  const [editing, setEditing] = useState<string | null>(null)
  const [prefs, setPrefs] = useState<Prefs>(loadPrefs)
  const [name, setName] = useState(defaultName)
  const [status, setStatus] = useState<CaptureStatus | null>(null)
  const [languages, setLanguages] = useState<string[]>([])
  const [importing, setImporting] = useState(0)
  const [busy, setBusy] = useState<{ frac: number; message: string } | null>(null)
  const [result, setResult] = useState<ToolResult | null>(null)
  const previewKeys = useRef(new Map<string, string>())
  const rendering = useRef(false)
  const pagesRef = useRef<CapturedPage[]>([])
  useEffect(() => {
    pagesRef.current = pages
  }, [pages])
  const fileRef = useRef<HTMLInputElement>(null)

  const updatePrefs = (p: Partial<Prefs>) =>
    setPrefs((cur) => {
      const next = { ...cur, ...p }
      savePrefs(next)
      return next
    })

  // server capabilities
  useEffect(() => {
    getJson<CaptureStatus>('/api/capture/status')
      .then((s) => {
        setStatus(s)
        if (s.ocr) {
          getJson<{ languages: string[] }>('/api/ocr/languages')
            .then((r) => setLanguages(r.languages.filter((l) => l !== 'osd')))
            .catch(() => undefined)
        }
      })
      .catch(() => setStatus({ ocr: false, max_pages: 100 }))
  }, [])

  // release object URLs on unmount
  useEffect(
    () => () => {
      pagesRef.current.forEach(revokePage)
    },
    [],
  )

  // warn before leaving with unsaved pages
  useEffect(() => {
    if (!pages.length || view === 'done') return
    const onBefore = (e: BeforeUnloadEvent) => {
      e.preventDefault()
    }
    window.addEventListener('beforeunload', onBefore)
    return () => window.removeEventListener('beforeunload', onBefore)
  }, [pages.length, view])

  // (re)render page previews one at a time whenever crop / rotation / filter changes
  useEffect(() => {
    if (rendering.current) return
    const stale = pages.find((p) => previewKeys.current.get(p.id) !== keyOf(p, prefs.filter))
    if (!stale) return
    rendering.current = true
    const key = keyOf(stale, prefs.filter)
    renderPreview(stale, prefs.filter, 700)
      .then((url) => {
        previewKeys.current.set(stale.id, key)
        setPages((cur) =>
          cur.map((p) => {
            if (p.id !== stale.id) return p
            if (p.preview) URL.revokeObjectURL(p.preview)
            return { ...p, preview: url }
          }),
        )
      })
      .catch(() => {
        previewKeys.current.set(stale.id, key) // keep the original photo as the thumbnail
        setPages((cur) => [...cur])
      })
      .finally(() => {
        rendering.current = false
      })
  }, [pages, prefs.filter])

  const maxPages = status?.max_pages ?? 100

  const addBlobs = useCallback(
    async (input: Blob[], live: Quad | null = null, aspect?: number) => {
      const blobs = mode === 'card' ? input.slice(0, 1) : input.slice(0, Math.max(0, maxPages - pagesRef.current.length))
      if (blobs.length < input.length && mode === 'doc') toast.error(t('capture.capturePage.aScanCanHaveAt', { maxPages }))
      setImporting((n) => n + blobs.length)
      for (const b of blobs) {
        try {
          const page = await makePage(b, live, { fallbackAspect: aspect })
          if (mode === 'card') {
            setCardPage((old) => {
              if (old) revokePage(old)
              return page
            })
            setView('card')
          } else {
            pagesRef.current = [...pagesRef.current, page]
            setPages((cur) => [...cur, page])
          }
        } catch {
          toast.error(t('capture.capturePage.thisPhotoCouldNotBe'), t('capture.capturePage.useJpegPngOrWebp'))
        } finally {
          setImporting((n) => n - 1)
        }
      }
    },
    [mode, maxPages, t],
  )

  // photos handed over from the share target / file launch
  useEffect(() => {
    const files = takeHandoff()
    if (files.length) {
      setView(mode === 'card' ? 'card' : 'review')
      void addBlobs(files)
    }
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- run once on mount
  }, [])

  const onCapture = useCallback(
    (blob: Blob, live: Quad | null, aspect: number) => {
      void addBlobs([blob], live, aspect)
    },
    [addBlobs],
  )

  const onImport = (files: File[]) => {
    if (mode === 'doc') setView('review')
    void addBlobs(mode === 'card' ? files.slice(0, 1) : files)
  }

  const onFileInput = (e: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files ?? [])
    e.target.value = ''
    if (files.length) onImport(files)
  }

  const close = () => {
    if (pages.length && view !== 'done' && !window.confirm(t('capture.capturePage.discardTheScannedPages'))) return
    if (window.history.length > 1) navigate(-1)
    else navigate('/')
  }

  const move = (i: number, d: -1 | 1) =>
    setPages((cur) => {
      const j = i + d
      if (j < 0 || j >= cur.length) return cur
      const copy = cur.slice()
      ;[copy[i], copy[j]] = [copy[j], copy[i]]
      return copy
    })

  const remove = (id: string) =>
    setPages((cur) => {
      const p = cur.find((x) => x.id === id)
      if (p) revokePage(p)
      previewKeys.current.delete(id)
      return cur.filter((x) => x.id !== id)
    })

  const rotate = (id: string) => setPages((cur) => cur.map((p) => (p.id === id ? { ...p, rotation: (p.rotation + 90) % 360 } : p)))

  const saveCrop = (id: string, r: CropResult) => {
    setPages((cur) => cur.map((p) => (p.id === id ? { ...p, quad: r.quad, rotation: r.rotation, filter: r.filter } : p)))
    setEditing(null)
  }

  const finalize = async () => {
    if (!pages.length) return
    setBusy({ frac: 0, message: t('capture.capturePage.uploadingPages') })
    try {
      const todo = pages.filter((p) => !p.fileId)
      if (todo.length) {
        const outs = await uploadFiles(
          todo.map((p, i) => new File([p.blob], `page-${i + 1}.jpg`, { type: p.blob.type || 'image/jpeg' })),
          (frac) => setBusy({ frac: frac * 0.5, message: t('capture.capturePage.uploadingPages') }),
        )
        todo.forEach((p, i) => (p.fileId = outs[i]?.file_id))
      }
      setBusy({ frac: 0.5, message: t('capture.capturePage.straighteningAndCleaningUp') })
      const body = {
        images: pages.map((p) => p.fileId),
        corners: pages.map((p) => p.quad),
        corners_space: 'normalized',
        filter: prefs.filter,
        filters: pages.map((p) => p.filter),
        rotations: pages.map((p) => p.rotation),
        page_size: prefs.pageSize,
        ocr: prefs.ocr && !!status?.ocr,
        language: prefs.language,
        output: 'pdf',
        name: name.trim() || defaultName(),
      }
      const res = await runTool('/api/capture/finalize', body, (frac, message) => setBusy({ frac: 0.5 + frac * 0.5, message: message || t('capture.capturePage.buildingPdf') }))
      setResult(res)
      setView('done')
      for (const w of res.warnings) toast.info(t('common.note'), w)
    } catch (e) {
      if (!handleGatingError(e)) {
        const msg = e instanceof ApiError && e.status === 413 ? t('capture.capturePage.thePhotosAreLargerThan') : e instanceof Error ? e.message : String(e)
        toast.error(t('capture.capturePage.couldNotCreateThePdf'), msg)
      }
    } finally {
      setBusy(null)
    }
  }

  const reset = () => {
    pages.forEach(revokePage)
    previewKeys.current.clear()
    setPages([])
    setResult(null)
    setName(defaultName())
    setView('camera')
  }

  const editingPage = pages.find((p) => p.id === editing) ?? null
  const lastThumb = pages.length ? (pages[pages.length - 1].preview ?? pages[pages.length - 1].url) : undefined
  const ocrUnavailable = status !== null && !status.ocr
  const langOptions = useMemo(() => {
    const set = new Set(languages.length ? languages : ['eng'])
    set.add(prefs.language.split('+')[0])
    return Array.from(set).sort()
  }, [languages, prefs.language])

  // ---- views ---------------------------------------------------------------------------------

  if (view === 'camera') {
    return (
      <Camera
        mode={mode}
        onModeChange={(m) => setMode(m)}
        pageCount={pages.length + importing}
        lastThumb={lastThumb}
        onCapture={onCapture}
        onImport={onImport}
        onDone={() => setView('review')}
        onClose={() => (pages.length ? setView('review') : coarsePointer() ? close() : setView('home'))}
        autoCapture={prefs.auto}
        onAutoCaptureChange={(v) => updatePrefs({ auto: v })}
      />
    )
  }

  if (view === 'card') {
    if (!cardPage) {
      return (
        <div className="grid min-h-dvh place-items-center bg-canvas text-fg">
          <LoaderCircle className="size-8 animate-spin text-muted" aria-label={t('capture.capturePage.readingPhoto')} />
        </div>
      )
    }
    return (
      <BusinessCard
        page={cardPage}
        language={prefs.language}
        onRetake={() => {
          setMode('card')
          setView('camera')
        }}
        onClose={() => {
          setCardPage(null)
          setMode('doc')
          setView(pages.length ? 'review' : coarsePointer() ? 'camera' : 'home')
        }}
      />
    )
  }

  const header = (title: string, right?: ReactNode) => (
    <header className="sticky top-0 z-20 flex items-center justify-between gap-2 border-b border-border bg-surface/95 px-3 pt-[max(0.5rem,env(safe-area-inset-top))] pb-2 backdrop-blur">
      <Button variant="ghost" onClick={close} leftIcon={<ArrowLeft aria-hidden="true" />}>
        {t('common.back')}
      </Button>
      <h1 className="flex min-w-0 items-center gap-2 truncate text-base font-semibold">
        <ScanLine className="size-5 shrink-0 text-brand-600 dark:text-brand-300" aria-hidden="true" />
        {title}
      </h1>
      <div className="flex items-center gap-2">{right}</div>
    </header>
  )

  const fileInput = <input ref={fileRef} type="file" accept="image/*" multiple className="hidden" onChange={onFileInput} />

  if (view === 'done' && result) {
    const out = result.outputs[0] as FileOut
    const share = async () => {
      try {
        const blob = await (await fetch(downloadUrl(out), { credentials: 'include' })).blob()
        const file = new File([blob], out.name, { type: 'application/pdf' })
        const nav = navigator as Navigator & { canShare?: (d: ShareData) => boolean }
        if (nav.canShare?.({ files: [file] })) await nav.share({ files: [file], title: out.name })
        else toast.info(t('capture.capturePage.sharingFilesIsNotSupported'), t('capture.capturePage.useDownloadInstead'))
      } catch (e) {
        if (!(e instanceof DOMException && e.name === 'AbortError')) toast.error(t('capture.capturePage.couldNotShare'), e instanceof Error ? e.message : String(e))
      }
    }
    return (
      <div className="min-h-dvh bg-canvas text-fg">
        {header(t('capture.capturePage.scanReady'))}
        <main className="mx-auto max-w-xl space-y-6 px-4 py-8 pb-[max(2rem,env(safe-area-inset-bottom))]">
          <div className="flex items-center gap-4 rounded-2xl border border-border bg-surface p-4 shadow-sm">
            {pages[0]?.preview ? (
              <img src={pages[0].preview} alt="" className="h-28 w-20 shrink-0 rounded-md border border-border object-cover" />
            ) : (
              <FileText className="size-12 text-muted" aria-hidden="true" />
            )}
            <div className="min-w-0">
              <p className="truncate text-lg font-semibold">{out.name}</p>
              <p className="text-sm text-muted">
                {t('capture.capturePage.pageCountPageValue', { page_count: out.page_count ?? pages.length, value: (out.page_count ?? pages.length) === 1 ? '' : 's' })}
                {result.data.ocr ? t('capture.capturePage.searchableText') : ''}
              </p>
            </div>
          </div>
          {result.warnings.map((w) => (
            <p key={w} className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900 dark:bg-amber-950/40 dark:text-amber-200">
              {w}
            </p>
          ))}
          <div className="grid gap-3 sm:grid-cols-2">
            <Button size="lg" leftIcon={<ExternalLink aria-hidden="true" />} onClick={() => navigate(`/view/${out.file_id}`)}>
              {t('common.openInViewer')}
            </Button>
            <a
              href={downloadUrl(out)}
              download={out.name}
              className="inline-flex h-12 items-center justify-center gap-2 rounded-xl border border-border-strong bg-surface px-6 text-base font-medium text-fg hover:bg-surface-2 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-500"
            >
              <Download className="size-5" aria-hidden="true" /> {t('common.download')}
            </a>
            {'share' in navigator && (
              <Button size="lg" variant="secondary" leftIcon={<Share2 aria-hidden="true" />} onClick={() => void share()}>
                {t('common.share')}
              </Button>
            )}
            <Button size="lg" variant="secondary" leftIcon={<CameraIcon aria-hidden="true" />} onClick={reset}>
              {t('capture.capturePage.newScan')}
            </Button>
          </div>
          <p className="text-center text-sm text-muted">
            {t('capture.capturePage.continueWith')}
            <Link className="font-medium text-brand-600 underline-offset-2 hover:underline dark:text-brand-300" to={`/tools/compress?file=${out.file_id}`}>
              {t('capture.capturePage.compress')}
            </Link> {t('capture.capturePage.or')}
            <Link className="font-medium text-brand-600 underline-offset-2 hover:underline dark:text-brand-300" to={`/tools/protect?file=${out.file_id}`}>
              {t('capture.capturePage.protect')}
            </Link>
            .
          </p>
        </main>
      </div>
    )
  }

  if (view === 'home' && !pages.length) {
    return (
      <div className="min-h-dvh bg-canvas text-fg">
        {fileInput}
        {header(t('capture.capturePage.scanWithCamera'), <InstallButton />)}
        <main className="mx-auto max-w-2xl px-4 py-10 text-center">
          <div className="mx-auto mb-6 grid size-16 place-items-center rounded-2xl bg-brand-600/10 text-brand-600 dark:text-brand-300">
            <ScanLine className="size-8" aria-hidden="true" />
          </div>
          <h2 className="text-2xl font-bold tracking-tight">{t('capture.capturePage.turnPaperIntoPdfs')}</h2>
          <p className="mx-auto mt-2 max-w-md text-muted">
            {t('capture.capturePage.pointYourCameraAtA')}
          </p>
          <div className="mt-8 flex flex-col justify-center gap-3 sm:flex-row">
            <Button size="lg" leftIcon={<CameraIcon aria-hidden="true" />} onClick={() => setView('camera')}>
              {mode === 'card' ? t('capture.capturePage.scanABusinessCard') : t('capture.capturePage.openCamera')}
            </Button>
            <Button size="lg" variant="secondary" leftIcon={<Images aria-hidden="true" />} onClick={() => fileRef.current?.click()}>
              {t('capture.capturePage.importPhotos')}
            </Button>
          </div>
          <div className="mt-6">
            <Segmented<CaptureMode>
              aria-label={t('capture.capturePage.whatToScan')}
              value={mode}
              onChange={setMode}
              options={[
                { value: 'doc', label: t('common.documents') },
                { value: 'card', label: t('capture.capturePage.businessCard') },
              ]}
            />
          </div>
          <p className="mt-10 text-sm text-muted">{t('capture.capturePage.tipOnAPhoneInstall')}</p>
        </main>
      </div>
    )
  }

  // review
  return (
    <div className="min-h-dvh bg-canvas text-fg">
      {fileInput}
      {header(t('capture.capturePage.lengthPageValue', { length: pages.length, value: pages.length === 1 ? '' : 's' }), <InstallButton className="hidden sm:inline-flex" />)}
      <main className="mx-auto max-w-6xl px-4 py-5 pb-[max(10rem,calc(env(safe-area-inset-bottom)+10rem))]">
        {pages.length === 0 && importing === 0 ? (
          <div className="rounded-2xl border border-dashed border-border-strong bg-surface p-10 text-center">
            <p className="font-medium">{t('capture.capturePage.noPagesYet')}</p>
            <p className="mt-1 text-sm text-muted">{t('capture.capturePage.takePhotosWithTheCamera')}</p>
          </div>
        ) : (
          <ol className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4" aria-label={t('capture.capturePage.scannedPages')}>
            {pages.map((p, i) => (
              <li key={p.id} className="group flex flex-col overflow-hidden rounded-xl border border-border bg-surface shadow-sm">
                <button
                  type="button"
                  className="relative aspect-[3/4] bg-surface-2 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-brand-500"
                  onClick={() => setEditing(p.id)}
                  aria-label={t('capture.capturePage.editPageCount', { count: i + 1 })}
                >
                  <img src={p.preview ?? p.url} alt="" className={clsx('absolute inset-0 size-full object-contain p-2', !p.preview && 'opacity-60')} />
                  {!p.preview && <LoaderCircle className="absolute top-1/2 left-1/2 size-6 -translate-1/2 animate-spin text-muted" aria-hidden="true" />}
                  <span className="absolute top-2 left-2 rounded-md bg-black/70 px-2 py-0.5 text-xs font-semibold text-white">{i + 1}</span>
                </button>
                <div className="flex items-center justify-between gap-1 border-t border-border p-1">
                  <IconBtn label={t('capture.capturePage.movePageCountEarlier', { count: i + 1 })} disabled={i === 0} onClick={() => move(i, -1)}>
                    <ArrowLeft />
                  </IconBtn>
                  <IconBtn label={t('capture.capturePage.cropPageCount', { count: i + 1 })} onClick={() => setEditing(p.id)}>
                    <Crop />
                  </IconBtn>
                  <IconBtn label={t('capture.capturePage.rotatePageCount', { count: i + 1 })} onClick={() => rotate(p.id)}>
                    <RotateCw />
                  </IconBtn>
                  <IconBtn label={t('capture.capturePage.deletePageCount', { count: i + 1 })} onClick={() => remove(p.id)} danger>
                    <Trash />
                  </IconBtn>
                  <IconBtn label={t('capture.capturePage.movePageCountLater', { count: i + 1 })} disabled={i === pages.length - 1} onClick={() => move(i, 1)}>
                    <ArrowRight />
                  </IconBtn>
                </div>
              </li>
            ))}
            {Array.from({ length: importing }, (_, i) => (
              <li key={`loading-${i}`} className="grid aspect-[3/4] place-items-center rounded-xl border border-border bg-surface-2" aria-label={t('capture.capturePage.processingPhoto')}>
                <LoaderCircle className="size-6 animate-spin text-muted" aria-hidden="true" />
              </li>
            ))}
            <li className="flex aspect-[3/4] flex-col gap-2">
              <button
                type="button"
                onClick={() => setView('camera')}
                className="flex flex-1 flex-col items-center justify-center gap-2 rounded-xl border-2 border-dashed border-border-strong text-sm font-medium text-muted hover:border-brand-500 hover:text-fg focus-visible:outline-2 focus-visible:outline-brand-500"
              >
                <Plus className="size-6" aria-hidden="true" /> {t('capture.capturePage.addWithCamera')}
              </button>
              <button
                type="button"
                onClick={() => fileRef.current?.click()}
                className="flex min-h-12 items-center justify-center gap-2 rounded-xl border border-border-strong text-sm font-medium text-muted hover:text-fg focus-visible:outline-2 focus-visible:outline-brand-500"
              >
                <Images className="size-4" aria-hidden="true" /> {t('common.import')}
              </button>
            </li>
          </ol>
        )}

        <section aria-labelledby="scan-settings" className="mt-8 grid gap-5 rounded-2xl border border-border bg-surface p-4 sm:grid-cols-2 sm:p-6">
          <h2 id="scan-settings" className="text-base font-semibold sm:col-span-2">
            {t('capture.capturePage.pdfSettings')}
          </h2>
          <div className="space-y-2 sm:col-span-2">
            <p className="text-sm font-medium" id="filter-label">
              {t('common.filter')}
            </p>
            <div className="flex gap-2 overflow-x-auto pb-1" role="radiogroup" aria-labelledby="filter-label">
              {FILTERS.map((f) => (
                <button
                  key={f.value}
                  type="button"
                  role="radio"
                  aria-checked={prefs.filter === f.value}
                  onClick={() => updatePrefs({ filter: f.value })}
                  className={clsx(
                    'min-h-11 shrink-0 rounded-full border px-4 text-sm font-medium transition focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-500',
                    prefs.filter === f.value ? 'border-brand-600 bg-brand-600 text-white' : 'border-border-strong bg-surface text-fg hover:bg-surface-2',
                  )}
                >
                  {f.label}
                </button>
              ))}
            </div>
          </div>
          <label className="space-y-1">
            <span className="block text-sm font-medium">{t('capture.capturePage.fileName')}</span>
            <input className={selectCls} value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />
          </label>
          <label className="space-y-1">
            <span className="block text-sm font-medium">{t('capture.capturePage.pageSize')}</span>
            <select className={selectCls} value={prefs.pageSize} onChange={(e) => updatePrefs({ pageSize: e.target.value as PageSize })}>
              <option value="fit">{t('capture.capturePage.fitToThePagePhoto')}</option>
              <option value="a4">A4</option>
              <option value="letter">{t('capture.capturePage.usLetter')}</option>
            </select>
          </label>
          <div className="sm:col-span-2">
            <Switch
              checked={prefs.ocr && !ocrUnavailable}
              disabled={ocrUnavailable}
              onChange={(v) => updatePrefs({ ocr: v })}
              label={t('capture.capturePage.makeTextSearchableOcr')}
              description={ocrUnavailable ? t('capture.capturePage.textRecognitionTesseractIsNot') : t('capture.capturePage.recogniseTheTextSoYou')}
            />
          </div>
          {prefs.ocr && !ocrUnavailable && (
            <label className="space-y-1">
              <span className="block text-sm font-medium">{t('capture.capturePage.documentLanguage')}</span>
              <select className={selectCls} value={prefs.language} onChange={(e) => updatePrefs({ language: e.target.value })}>
                {langOptions.map((l) => (
                  <option key={l} value={l}>
                    {l}
                  </option>
                ))}
              </select>
            </label>
          )}
        </section>
      </main>

      <div className="fixed inset-x-0 bottom-0 z-20 border-t border-border bg-surface/95 px-4 pt-3 pb-[max(0.75rem,env(safe-area-inset-bottom))] backdrop-blur">
        <div className="mx-auto flex max-w-6xl items-center gap-3">
          {busy ? (
            <div role="status" className="flex-1 space-y-1">
              <p className="text-sm font-medium">{busy.message}…</p>
              <div className="h-2 overflow-hidden rounded-full bg-surface-3">
                <div className="h-full rounded-full bg-brand-600 transition-[width]" style={{ width: `${Math.round(busy.frac * 100)}%` }} />
              </div>
            </div>
          ) : (
            <>
              <Button size="lg" variant="secondary" leftIcon={<CameraIcon aria-hidden="true" />} onClick={() => setView('camera')}>
                <span className="hidden sm:inline">{t('capture.capturePage.addPages')}</span>
                <span className="sm:hidden">{t('common.add2')}</span>
              </Button>
              <Button size="lg" block disabled={!pages.length || importing > 0} leftIcon={<FileText aria-hidden="true" />} onClick={() => void finalize()}>
                {t('common.createPdf')}
              </Button>
            </>
          )}
        </div>
      </div>

      {editingPage && (
        <CropEditor page={editingPage} docFilter={prefs.filter} onCancel={() => setEditing(null)} onSave={(r) => saveCrop(editingPage.id, r)} />
      )}
    </div>
  )
}

function IconBtn({ label, onClick, disabled, danger, children }: { label: string; onClick: () => void; disabled?: boolean; danger?: boolean; children: ReactNode }) {
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      disabled={disabled}
      onClick={onClick}
      className={clsx(
        'grid size-10 place-items-center rounded-lg text-muted transition hover:bg-surface-2 focus-visible:outline-2 focus-visible:outline-brand-500 disabled:opacity-30 [&_svg]:size-4',
        danger ? 'hover:text-red-600 dark:hover:text-red-400' : 'hover:text-fg',
      )}
    >
      {children}
    </button>
  )
}
