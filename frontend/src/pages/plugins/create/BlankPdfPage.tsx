import { useId, useState, type CSSProperties, type FormEvent } from 'react'
import { ArrowRight } from 'lucide-react'
import clsx from 'clsx'
import { Button, Segmented, Switch } from '../../../components/ui'
import { categoryAccent } from '../../../lib/theme'
import Shell, { Field, Section } from './Shell'
import { PAPER_MM, PAPER_OPTIONS, useCreateRun } from './run'
import { TOOLS_BY_ID } from '../../../lib/tools'
import { translate, useT } from '../../../lib/i18n'

type Background = 'white' | 'grid' | 'lined' | 'dotted' | 'color'
type Orientation = 'portrait' | 'landscape'

const BACKGROUNDS: { value: Background; label: string }[] = [
  { value: 'white', get label() { return translate('create.blankPdfPage.plain') } },
  { value: 'grid', get label() { return translate('common.grid') } },
  { value: 'lined', get label() { return translate('create.blankPdfPage.lined') } },
  { value: 'dotted', get label() { return translate('create.blankPdfPage.dots') } },
  { value: 'color', get label() { return translate('common.colour') } },
]

function previewStyle(bg: Background, color: string, spacingPx: number): CSSProperties {
  const line = 'rgb(148 163 184 / 0.55)'
  switch (bg) {
    case 'grid':
      return {
        backgroundImage: `linear-gradient(${line} 1px, transparent 1px), linear-gradient(90deg, ${line} 1px, transparent 1px)`,
        backgroundSize: `${spacingPx}px ${spacingPx}px`,
      }
    case 'lined':
      return { backgroundImage: `linear-gradient(transparent ${spacingPx - 1}px, ${line} 1px)`, backgroundSize: `100% ${spacingPx}px` }
    case 'dotted':
      return { backgroundImage: `radial-gradient(${line} 1px, transparent 1.2px)`, backgroundSize: `${spacingPx}px ${spacingPx}px` }
    case 'color':
      return { backgroundColor: color }
    default:
      return {}
  }
}

export default function BlankPdfPage() {
  const t = useT()
  const tool = TOOLS_BY_ID['blank-pdf']
  const state = useCreateRun(tool)
  const id = useId()
  const acc = categoryAccent(tool.category)
  const [size, setSize] = useState('A4')
  const [width, setWidth] = useState(210)
  const [height, setHeight] = useState(297)
  const [orientation, setOrientation] = useState<Orientation>('portrait')
  const [pages, setPages] = useState(1)
  const [background, setBackground] = useState<Background>('white')
  const [color, setColor] = useState('#FFF8E1')
  const [spacing, setSpacing] = useState(5)
  const [margins, setMargins] = useState(10)
  const [numbers, setNumbers] = useState(false)
  const [numberFormat, setNumberFormat] = useState('{n}')
  const [title, setTitle] = useState('')

  const [pw, ph] = size === 'custom' ? [width, height] : PAPER_MM[size]
  // A custom size is used exactly as typed; orientation only rotates the named paper sizes.
  const [vw, vh] = size === 'custom' || (orientation === 'landscape') === pw > ph || pw === ph ? [pw, ph] : [ph, pw]
  const scale = 220 / Math.max(vw, vh)
  const customInvalid = size === 'custom' && (!(width >= 10 && width <= 5080) || !(height >= 10 && height <= 5080))
  const invalid = customInvalid || !(pages >= 1 && pages <= 2000) || margins * 2 >= Math.min(vw, vh)

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (invalid) return
    const body: Record<string, unknown> = {
      size,
      pages,
      background,
      margins_mm: margins,
      page_numbers: numbers,
      number_format: numberFormat || '{n}',
    }
    if (size === 'custom') Object.assign(body, { width_mm: width, height_mm: height })
    else body.orientation = orientation
    if (background === 'color') body.background_color = color
    if (background === 'grid' || background === 'lined' || background === 'dotted') body.spacing_mm = spacing
    if (title.trim()) body.title = title.trim()
    void state.run(tool.endpoint, body)
  }

  return (
    <Shell
      toolId="blank-pdf"
      state={state}
      aside={
        <div className="rounded-2xl border border-border bg-surface p-5 shadow-card">
          <h2 className="mb-4 text-sm font-semibold">{t('common.preview')}</h2>
          <div className="grid min-h-60 place-items-center rounded-xl bg-surface-2 p-4">
            <div
              className="relative border border-border-strong bg-white shadow-soft"
              style={{ width: vw * scale, height: vh * scale, ...previewStyle(background, color, Math.max(spacing * scale, 3)) }}
              aria-label={t('create.blankPdfPage.sizeOrientationPagePreview', { size, orientation })}
              role="img"
            >
              <div className="absolute border border-dashed border-sky-400/50" style={{ inset: margins * scale }} />
              {numbers && <span className="absolute inset-x-0 bottom-1 text-center text-[9px] text-slate-500">{numberFormat.replace('{n}', '1').replace('{total}', String(pages))}</span>}
            </div>
          </div>
          <p className="mt-3 text-xs text-muted tabular">
            {t('create.blankPdfPage.roundRound2MmPagesPage', { round: Math.round(vw), round2: Math.round(vh), pages, value: pages === 1 ? '' : 's' })}
          </p>
        </div>
      }
    >
      <form onSubmit={submit} className="space-y-6">
        <Section title={t('common.page')}>
          <div className="grid gap-5 sm:grid-cols-2">
            <Field label={t('common.size')} htmlFor={`${id}-size`}>
              <select id={`${id}-size`} className="field" value={size} onChange={(e) => setSize(e.target.value)}>
                {PAPER_OPTIONS.map((o) => (
                  <option key={o.value} value={o.value}>
                    {o.label}
                  </option>
                ))}
                <option value="custom">{t('create.blankPdfPage.customSize')}</option>
              </select>
            </Field>
            {size !== 'custom' && (
              <Field label={t('create.blankPdfPage.orientation')}>
                <Segmented<Orientation>
                  value={orientation}
                  onChange={setOrientation}
                  block
                  aria-label={t('create.blankPdfPage.orientation')}
                  options={[
                    { value: 'portrait', label: t('create.blankPdfPage.portrait') },
                    { value: 'landscape', label: t('create.blankPdfPage.landscape') },
                  ]}
                />
              </Field>
            )}
            {size === 'custom' && (
              <>
                <Field label={t('create.blankPdfPage.widthMm')} htmlFor={`${id}-w`}>
                  <input id={`${id}-w`} type="number" className="field" min={10} max={5080} value={width} onChange={(e) => setWidth(e.target.valueAsNumber)} />
                </Field>
                <Field label={t('create.blankPdfPage.heightMm')} htmlFor={`${id}-h`}>
                  <input id={`${id}-h`} type="number" className="field" min={10} max={5080} value={height} onChange={(e) => setHeight(e.target.valueAsNumber)} />
                </Field>
              </>
            )}
            <Field label={t('create.blankPdfPage.numberOfPages')} htmlFor={`${id}-pages`}>
              <input id={`${id}-pages`} type="number" className="field" min={1} max={2000} value={pages} onChange={(e) => setPages(e.target.valueAsNumber)} />
            </Field>
            <Field label={t('create.blankPdfPage.marginsMm')} htmlFor={`${id}-margins`} help={t('create.blankPdfPage.rulingsAndPageNumbersStay')}>
              <input id={`${id}-margins`} type="number" className="field" min={0} max={200} value={margins} onChange={(e) => setMargins(e.target.valueAsNumber)} />
            </Field>
          </div>
        </Section>

        <Section title={t('create.blankPdfPage.paper')}>
          <div className="space-y-5">
            <Segmented<Background> value={background} onChange={setBackground} block aria-label={t('create.blankPdfPage.paperStyle')} options={BACKGROUNDS} />
            <div className="grid gap-5 sm:grid-cols-2">
              {background === 'color' && (
                <Field label={t('create.blankPdfPage.backgroundColour')} htmlFor={`${id}-color`}>
                  <input id={`${id}-color`} type="color" className="h-10 w-full cursor-pointer rounded-lg border border-border bg-surface" value={color} onChange={(e) => setColor(e.target.value)} />
                </Field>
              )}
              {(background === 'grid' || background === 'lined' || background === 'dotted') && (
                <Field label={t('create.blankPdfPage.spacingMm')} htmlFor={`${id}-spacing`}>
                  <input id={`${id}-spacing`} type="number" className="field" min={2} max={50} step={0.5} value={spacing} onChange={(e) => setSpacing(e.target.valueAsNumber)} />
                </Field>
              )}
              <Field label={t('common.documentTitle')} htmlFor={`${id}-title`} help={t('create.blankPdfPage.savedInThePdfProperties')}>
                <input id={`${id}-title`} type="text" className="field" placeholder={t('common.untitled')} value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} />
              </Field>
            </div>
            <div className="grid gap-3 rounded-xl bg-surface-2/60 p-4 ring-1 ring-inset ring-border">
              <Switch checked={numbers} onChange={setNumbers} label={t('create.blankPdfPage.numberThePages')} description={t('create.blankPdfPage.centredInTheBottomMargin')} />
              {numbers && (
                <Field label={t('create.blankPdfPage.numberFormat')} htmlFor={`${id}-fmt`} help={t('create.blankPdfPage.useNForThePage')}>
                  <input id={`${id}-fmt`} type="text" className="field" value={numberFormat} maxLength={60} onChange={(e) => setNumberFormat(e.target.value)} />
                </Field>
              )}
            </div>
          </div>
        </Section>

        <div className="flex justify-end">
          <Button type="submit" variant="accent" size="lg" disabled={invalid} className={clsx('min-w-48', acc.gradient)} rightIcon={<ArrowRight />}>
            {t('common.createPdf')}
          </Button>
        </div>
      </form>
    </Shell>
  )
}
