/**
 * Document to presentation: outline -> .pptx + PDF with brand colour, font and logo. The generated
 * outline is editable (titles, bullets, speaker notes, order, add / delete); one slide can be
 * rewritten by the model from an instruction ("Refine"), and "Rebuild files" re-renders the deck from
 * the edited outline without calling the model.
 */
import { useRef, useState, type ReactNode } from 'react'
import { ArrowDown, ArrowUp, Download, ImageUp, Plus, Presentation, RefreshCw, Sparkles, Trash2, X } from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, Segmented, Switch, toast } from '../../../components/ui'
import { downloadUrl, uploadFiles, type FileOut } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { errorText, makeSlides, refineSlide, renderSlides, type Slide, type SlideKind, type SlideOutline, type SlideStyle, type SlidesResult } from './aiClient'
import { ErrorNote, inputCls, labelCls, LanguageSelect } from './ui'
import { translate, useT } from '../../../lib/i18n'

const KINDS: { value: SlideKind; label: string }[] = [
  { value: 'bullets', get label() { return translate('ai.slidesTab.bullets') } },
  { value: 'section', get label() { return translate('common.section') } },
  { value: 'quote', get label() { return translate('ai.slidesTab.quote') } },
  { value: 'chart', get label() { return translate('ai.slidesTab.chart') } },
  { value: 'closing', get label() { return translate('ai.slidesTab.closing') } },
]

const blankSlide = (): Slide => ({ kind: 'bullets', title: translate('ai.slidesTab.newSlide'), bullets: [], notes: '', pages: [], chart: null })

export default function SlidesTab({ fileId, spaceId }: { fileId?: string; spaceId?: string }) {
  const t = useT()
  const [count, setCount] = useState(10)
  const [audience, setAudience] = useState('')
  const [style, setStyle] = useState<SlideStyle>('business')
  const [color, setColor] = useState('#2563eb')
  const [font, setFont] = useState('Calibri')
  const [logo, setLogo] = useState<FileOut | null>(null)
  const [notes, setNotes] = useState(true)
  const [language, setLanguage] = useState('')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<SlidesResult | null>(null)
  const [outline, setOutline] = useState<SlideOutline | null>(null)
  const [dirty, setDirty] = useState(false)
  const [rendering, setRendering] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const logoInput = useRef<HTMLInputElement>(null)

  const brand = { primary_color: color, font, logo_file_id: logo?.file_id ?? null }

  const go = async () => {
    setBusy(true)
    setError(null)
    try {
      const r = await makeSlides({
        file_id: fileId,
        space_id: spaceId,
        slide_count: count,
        audience: audience || 'general audience',
        style,
        brand,
        include_speaker_notes: notes,
        language: language || null,
      })
      setResult(r)
      setOutline(structuredClone(r.outline))
      setDirty(false)
    } catch (e) {
      if (!handleGatingError(e)) setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  const rebuild = async () => {
    if (!outline) return
    setRendering(true)
    setError(null)
    try {
      const r = await renderSlides({ outline, style, brand, include_speaker_notes: notes, name: outline.title || 'presentation' })
      setResult(r)
      setOutline(structuredClone(r.outline))
      setDirty(false)
      toast.success(t('ai.slidesTab.presentationRebuilt'), t('ai.slidesTab.slideCountSlides', { slide_count: r.slide_count }))
    } catch (e) {
      if (!handleGatingError(e)) setError(errorText(e))
    } finally {
      setRendering(false)
    }
  }

  const edit = (next: SlideOutline) => {
    setOutline(next)
    setDirty(true)
  }
  const setSlide = (i: number, patch: Partial<Slide>) => outline && edit({ ...outline, slides: outline.slides.map((s, j) => (j === i ? { ...s, ...patch } : s)) })
  const move = (i: number, d: -1 | 1) => {
    if (!outline) return
    const j = i + d
    if (j < 0 || j >= outline.slides.length) return
    const slides = [...outline.slides]
    ;[slides[i], slides[j]] = [slides[j], slides[i]]
    edit({ ...outline, slides })
  }

  const pickLogo = async (f: File | undefined) => {
    if (!f) return
    if (!/^image\/(png|jpeg)$/.test(f.type)) {
      toast.error(t('ai.slidesTab.useAPngOrJpeg'))
      return
    }
    try {
      setLogo((await uploadFiles([f]))[0])
      if (outline) setDirty(true)
    } catch (e) {
      toast.error(t('ai.slidesTab.logoUploadFailed'), errorText(e))
    }
  }

  return (
    <div className="grid gap-6 lg:grid-cols-[20rem_1fr]">
      <div className="space-y-4">
        <label className="block">
          <span className={labelCls}>{t('ai.slidesTab.slidesCount', { count })}</span>
          <input type="range" min={3} max={30} value={count} onChange={(e) => setCount(Number(e.target.value))} className="w-full accent-brand-600" aria-label={t('ai.slidesTab.numberOfSlides')} />
        </label>
        <label className="block">
          <span className={labelCls}>{t('ai.slidesTab.audience')}</span>
          <input value={audience} onChange={(e) => setAudience(e.target.value)} maxLength={200} className={inputCls} placeholder={t('ai.slidesTab.eGBoardOfDirectors')} />
        </label>
        <div>
          <span className={labelCls}>{t('ai.slidesTab.style')}</span>
          <Segmented<SlideStyle>
            value={style}
            onChange={(v) => {
              setStyle(v)
              if (outline) setDirty(true)
            }}
            block
            size="sm"
            aria-label={t('ai.slidesTab.style')}
            options={[
              { value: 'business', label: t('ai.slidesTab.business') },
              { value: 'pitch', label: t('ai.slidesTab.pitch') },
              { value: 'lecture', label: t('ai.slidesTab.lecture') },
              { value: 'minimal', label: t('ai.slidesTab.minimal') },
            ]}
          />
        </div>
        <div className="grid grid-cols-2 gap-3">
          <label className="block">
            <span className={labelCls}>{t('ai.slidesTab.brandColour')}</span>
            <input
              type="color"
              value={color}
              onChange={(e) => {
                setColor(e.target.value)
                if (outline) setDirty(true)
              }}
              className="h-9 w-full cursor-pointer rounded-lg border border-border-strong bg-surface"
            />
          </label>
          <label className="block">
            <span className={labelCls}>{t('common.font')}</span>
            <select
              value={font}
              onChange={(e) => {
                setFont(e.target.value)
                if (outline) setDirty(true)
              }}
              className="h-9 w-full rounded-lg border border-border-strong bg-surface px-2 text-sm"
            >
              {['Calibri', 'Arial', 'Helvetica', 'Georgia', 'Segoe UI', 'Times New Roman', 'Verdana'].map((f) => (
                <option key={f}>{f}</option>
              ))}
            </select>
          </label>
        </div>
        <div>
          <span className={labelCls}>{t('common.logo')}</span>
          {logo ? (
            <div className="flex items-center gap-2 rounded-lg bg-surface-2 px-2 py-1.5 text-sm">
              <span className="min-w-0 flex-1 truncate">{logo.name}</span>
              <button
                type="button"
                onClick={() => {
                  setLogo(null)
                  if (outline) setDirty(true)
                }}
                aria-label={t('ai.slidesTab.removeLogo')}
                className="rounded p-0.5 hover:bg-surface-3"
              >
                <X size={14} />
              </button>
            </div>
          ) : (
            <Button size="sm" variant="secondary" leftIcon={<ImageUp />} onClick={() => logoInput.current?.click()}>
              {t('ai.slidesTab.addLogo')}
            </Button>
          )}
          <input
            ref={logoInput}
            type="file"
            accept="image/png,image/jpeg"
            className="sr-only"
            aria-label={t('ai.slidesTab.chooseALogo')}
            onChange={(e) => {
              void pickLogo(e.target.files?.[0])
              e.target.value = ''
            }}
          />
        </div>
        <Switch
          checked={notes}
          onChange={(v) => {
            setNotes(v)
            if (outline) setDirty(true)
          }}
          label={t('ai.slidesTab.speakerNotes')}
        />
        <LanguageSelect value={language} onChange={setLanguage} />
        <Button block leftIcon={<Presentation />} onClick={() => void go()} loading={busy} disabled={rendering}>
          {result ? t('ai.slidesTab.createANewOutline') : t('ai.slidesTab.createPresentation')}
        </Button>
      </div>
      <div className="min-w-0 space-y-4">
        {error && <ErrorNote>{error}</ErrorNote>}
        {!result && !error && <p className="text-sm text-muted">{busy ? t('ai.slidesTab.outliningAndDesigningYourSlides') : t('ai.slidesTab.turnTheDocumentIntoA')}</p>}
        {result && outline && (
          <>
            <div className="flex flex-wrap items-center gap-2">
              {result.outputs.map((o) => (
                <a key={o.file_id} href={downloadUrl(o)} className={clsx('inline-flex h-9 items-center gap-2 rounded-lg border border-border-strong bg-surface px-3 text-sm hover:bg-surface-2', dirty && 'opacity-60')}>
                  <Download size={15} aria-hidden="true" /> {o.name}
                </a>
              ))}
              {result.outputs[1] && (
                <a href={`/view/${result.outputs[1].file_id}`} className="inline-flex h-9 items-center rounded-lg px-3 text-sm text-brand-700 hover:underline dark:text-brand-300">
                  {t('ai.slidesTab.previewPdf')}
                </a>
              )}
              <Button size="sm" variant={dirty ? 'primary' : 'secondary'} leftIcon={<RefreshCw />} onClick={() => void rebuild()} loading={rendering} disabled={!outline.slides.length} className="ms-auto">
                {t('ai.slidesTab.rebuildFiles')}
              </Button>
            </div>
            {dirty && (
              <p className="text-xs text-amber-700 dark:text-amber-400" role="status">
                {t('ai.slidesTab.youChangedTheOutlineOr')}
              </p>
            )}
            {result.warnings.map((w) => (
              <p key={w} className="text-xs text-amber-700 dark:text-amber-400">{w}</p>
            ))}

            <section aria-label={t('ai.slidesTab.titleSlide')} className="space-y-2 rounded-xl p-4 text-white" style={{ background: color }}>
              <p className="text-xs opacity-80">{t('ai.slidesTab.n1Title')}</p>
              <input aria-label={t('ai.slidesTab.presentationTitle')} value={outline.title} maxLength={150} onChange={(e) => edit({ ...outline, title: e.target.value })} className="w-full rounded-md bg-white/10 px-2 py-1 text-lg font-semibold text-white placeholder:text-white/60 focus-visible:outline-2 focus-visible:outline-white" />
              <input aria-label={t('ai.slidesTab.subtitle')} value={outline.subtitle} maxLength={200} placeholder={t('ai.slidesTab.subtitle')} onChange={(e) => edit({ ...outline, subtitle: e.target.value })} className="w-full rounded-md bg-white/10 px-2 py-1 text-sm text-white placeholder:text-white/60 focus-visible:outline-2 focus-visible:outline-white" />
            </section>

            <ol className="space-y-3">
              {outline.slides.map((s, i) => (
                <SlideEditor
                  key={i}
                  index={i}
                  slide={s}
                  total={outline.slides.length}
                  color={color}
                  notes={notes}
                  onChange={(patch) => setSlide(i, patch)}
                  onMove={(d) => move(i, d)}
                  onDelete={() => edit({ ...outline, slides: outline.slides.filter((_, j) => j !== i) })}
                  onRefine={async (instruction) => {
                    const r = await refineSlide(outline, i, instruction, language || null)
                    edit({ ...outline, slides: outline.slides.map((x, j) => (j === i ? r.slide : x)) })
                  }}
                />
              ))}
            </ol>
            <Button size="sm" variant="secondary" leftIcon={<Plus />} onClick={() => edit({ ...outline, slides: [...outline.slides, blankSlide()] })} disabled={outline.slides.length >= 59}>
              {t('ai.slidesTab.addSlide')}
            </Button>
          </>
        )}
      </div>
    </div>
  )
}

interface SlideEditorProps {
  index: number
  slide: Slide
  total: number
  color: string
  notes: boolean
  onChange: (patch: Partial<Slide>) => void
  onMove: (d: -1 | 1) => void
  onDelete: () => void
  onRefine: (instruction: string) => Promise<void>
}

function SlideEditor({ index, slide, total, color, notes, onChange, onMove, onDelete, onRefine }: SlideEditorProps) {
  const t = useT()
  const [refining, setRefining] = useState(false)
  const [instruction, setInstruction] = useState('')
  const [busy, setBusy] = useState(false)
  const id = `slide-${index}`
  const accent = slide.kind === 'section' || slide.kind === 'closing'
  const refine = async () => {
    if (!instruction.trim()) return
    setBusy(true)
    try {
      await onRefine(instruction.trim())
      setInstruction('')
      setRefining(false)
      toast.success(t('ai.slidesTab.slideCountRewritten', { count: index + 2 }))
    } catch (e) {
      if (!handleGatingError(e)) toast.error(t('ai.slidesTab.couldNotRefineTheSlide'), errorText(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <li className="rounded-xl border border-border bg-surface p-3">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <span className="text-xs text-muted tabular">{index + 2}</span>
        <label className="sr-only" htmlFor={`${id}-kind`}>
          {t('ai.slidesTab.slideType')}
        </label>
        <select id={`${id}-kind`} value={slide.kind} onChange={(e) => onChange({ kind: e.target.value as SlideKind })} className="h-7 rounded-md border border-border bg-surface px-1.5 text-xs">
          {KINDS.filter((k) => k.value !== 'chart' || slide.chart).map((k) => (
            <option key={k.value} value={k.value}>
              {k.label}
            </option>
          ))}
        </select>
        {slide.chart && <Badge tone="info">{t('ai.slidesTab.chartTitle', { title: slide.chart.title || slide.chart.type })}</Badge>}
        {slide.pages.length > 0 && <span className="text-[11px] text-muted">p. {slide.pages.join(', ')}</span>}
        <div className="ms-auto flex items-center">
          <IconBtn label={t('ai.slidesTab.rewriteWithAi')} onClick={() => setRefining((v) => !v)} active={refining}>
            <Sparkles size={14} />
          </IconBtn>
          <IconBtn label={t('common.moveUp')} onClick={() => onMove(-1)} disabled={index === 0}>
            <ArrowUp size={14} />
          </IconBtn>
          <IconBtn label={t('common.moveDown')} onClick={() => onMove(1)} disabled={index === total - 1}>
            <ArrowDown size={14} />
          </IconBtn>
          <IconBtn label={t('ai.slidesTab.deleteSlide')} onClick={onDelete}>
            <Trash2 size={14} />
          </IconBtn>
        </div>
      </div>
      <label className="sr-only" htmlFor={`${id}-title`}>
        {t('ai.slidesTab.slideTitle')}
      </label>
      <input id={`${id}-title`} value={slide.title} maxLength={120} onChange={(e) => onChange({ title: e.target.value })} className={clsx(inputCls, 'font-semibold')} style={accent ? { color } : undefined} />
      {slide.kind !== 'section' && (
        <>
          <label className={clsx(labelCls, 'mt-2')} htmlFor={`${id}-bullets`}>
            {slide.kind === 'quote' ? t('ai.slidesTab.quoteAndAttribution') : t('ai.slidesTab.bulletsOnePerLine')}
          </label>
          <textarea
            id={`${id}-bullets`}
            rows={Math.min(8, Math.max(2, slide.bullets.length + 1))}
            value={slide.bullets.join('\n')}
            onChange={(e) => onChange({ bullets: e.target.value.split('\n').slice(0, 8) })}
            onBlur={() => onChange({ bullets: slide.bullets.map((b) => b.trim()).filter(Boolean) })}
            className={inputCls}
          />
        </>
      )}
      {notes && (
        <details className="mt-2">
          <summary className="cursor-pointer text-xs text-muted hover:text-fg">{t('ai.slidesTab.speakerNotes')}{slide.notes ? '' : ' (empty)'}</summary>
          <label className="sr-only" htmlFor={`${id}-notes`}>
            {t('ai.slidesTab.speakerNotes')}
          </label>
          <textarea id={`${id}-notes`} rows={3} maxLength={3000} value={slide.notes} onChange={(e) => onChange({ notes: e.target.value })} className={clsx(inputCls, 'mt-1')} />
        </details>
      )}
      {refining && (
        <div className="mt-2 flex gap-2">
          <label className="sr-only" htmlFor={`${id}-refine`}>
            {t('ai.slidesTab.howShouldThisSlideChange')}
          </label>
          <input
            id={`${id}-refine`}
            autoFocus
            value={instruction}
            maxLength={2000}
            onChange={(e) => setInstruction(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') void refine()
              if (e.key === 'Escape') setRefining(false)
            }}
            placeholder={t('ai.slidesTab.eGMakeItPunchier')}
            className={inputCls}
          />
          <Button size="sm" leftIcon={<Sparkles />} onClick={() => void refine()} loading={busy} disabled={!instruction.trim()}>
            {t('common.rewrite')}
          </Button>
        </div>
      )}
    </li>
  )
}

function IconBtn({ label, onClick, disabled, active, children }: { label: string; onClick: () => void; disabled?: boolean; active?: boolean; children: ReactNode }) {
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      aria-pressed={active}
      disabled={disabled}
      onClick={onClick}
      className={clsx('grid size-7 place-items-center rounded-md text-muted hover:bg-surface-2 hover:text-fg disabled:pointer-events-none disabled:opacity-40', active && 'bg-brand-50 text-brand-700 dark:bg-brand-500/15 dark:text-brand-300')}
    >
      {children}
    </button>
  )
}
