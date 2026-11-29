/** Document to presentation: outline -> .pptx + PDF with brand colour, font and logo. */
import { useRef, useState } from 'react'
import { Download, ImageUp, Presentation, X } from 'lucide-react'
import { Button, Segmented, Switch, toast } from '../../../components/ui'
import { downloadUrl, uploadFiles, type FileOut } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { errorText, makeSlides, type SlidesResult } from './aiClient'
import { ErrorNote, inputCls, labelCls, LanguageSelect } from './ui'

type Style = 'business' | 'pitch' | 'lecture' | 'minimal'

export default function SlidesTab({ fileId, spaceId }: { fileId?: string; spaceId?: string }) {
  const [count, setCount] = useState(10)
  const [audience, setAudience] = useState('')
  const [style, setStyle] = useState<Style>('business')
  const [color, setColor] = useState('#2563eb')
  const [font, setFont] = useState('Calibri')
  const [logo, setLogo] = useState<FileOut | null>(null)
  const [notes, setNotes] = useState(true)
  const [language, setLanguage] = useState('')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<SlidesResult | null>(null)
  const [error, setError] = useState<string | null>(null)
  const logoInput = useRef<HTMLInputElement>(null)

  const go = async () => {
    setBusy(true)
    setError(null)
    try {
      setResult(
        await makeSlides({
          file_id: fileId,
          space_id: spaceId,
          slide_count: count,
          audience: audience || 'general audience',
          style,
          brand: { primary_color: color, font, logo_file_id: logo?.file_id ?? null },
          include_speaker_notes: notes,
          language: language || null,
        }),
      )
    } catch (e) {
      if (!handleGatingError(e)) setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  const pickLogo = async (f: File | undefined) => {
    if (!f) return
    if (!/^image\/(png|jpeg)$/.test(f.type)) {
      toast.error('Use a PNG or JPEG logo')
      return
    }
    try {
      setLogo((await uploadFiles([f]))[0])
    } catch (e) {
      toast.error('Logo upload failed', errorText(e))
    }
  }

  return (
    <div className="grid gap-6 lg:grid-cols-[20rem_1fr]">
      <div className="space-y-4">
        <label className="block">
          <span className={labelCls}>Slides: {count}</span>
          <input type="range" min={3} max={30} value={count} onChange={(e) => setCount(Number(e.target.value))} className="w-full accent-brand-600" aria-label="Number of slides" />
        </label>
        <label className="block">
          <span className={labelCls}>Audience</span>
          <input value={audience} onChange={(e) => setAudience(e.target.value)} maxLength={200} className={inputCls} placeholder="e.g. board of directors, first-year students" />
        </label>
        <div>
          <span className={labelCls}>Style</span>
          <Segmented<Style> value={style} onChange={setStyle} block size="sm" aria-label="Style" options={[{ value: 'business', label: 'Business' }, { value: 'pitch', label: 'Pitch' }, { value: 'lecture', label: 'Lecture' }, { value: 'minimal', label: 'Minimal' }]} />
        </div>
        <div className="grid grid-cols-2 gap-3">
          <label className="block">
            <span className={labelCls}>Brand colour</span>
            <input type="color" value={color} onChange={(e) => setColor(e.target.value)} className="h-9 w-full cursor-pointer rounded-lg border border-border-strong bg-surface" />
          </label>
          <label className="block">
            <span className={labelCls}>Font</span>
            <select value={font} onChange={(e) => setFont(e.target.value)} className="h-9 w-full rounded-lg border border-border-strong bg-surface px-2 text-sm">
              {['Calibri', 'Arial', 'Helvetica', 'Georgia', 'Segoe UI', 'Times New Roman', 'Verdana'].map((f) => (
                <option key={f}>{f}</option>
              ))}
            </select>
          </label>
        </div>
        <div>
          <span className={labelCls}>Logo</span>
          {logo ? (
            <div className="flex items-center gap-2 rounded-lg bg-surface-2 px-2 py-1.5 text-sm">
              <span className="min-w-0 flex-1 truncate">{logo.name}</span>
              <button type="button" onClick={() => setLogo(null)} aria-label="Remove logo" className="rounded p-0.5 hover:bg-surface-3">
                <X size={14} />
              </button>
            </div>
          ) : (
            <Button size="sm" variant="secondary" leftIcon={<ImageUp />} onClick={() => logoInput.current?.click()}>
              Add logo
            </Button>
          )}
          <input ref={logoInput} type="file" accept="image/png,image/jpeg" className="sr-only" aria-label="Choose a logo" onChange={(e) => { void pickLogo(e.target.files?.[0]); e.target.value = '' }} />
        </div>
        <Switch checked={notes} onChange={setNotes} label="Speaker notes" />
        <LanguageSelect value={language} onChange={setLanguage} />
        <Button block leftIcon={<Presentation />} onClick={() => void go()} loading={busy}>
          Create presentation
        </Button>
      </div>
      <div className="min-w-0 space-y-4">
        {error && <ErrorNote>{error}</ErrorNote>}
        {!result && !error && <p className="text-sm text-muted">{busy ? 'Outlining and designing your slides…' : 'Turn the document into a PowerPoint deck and a PDF handout.'}</p>}
        {result && (
          <>
            <div className="flex flex-wrap gap-2">
              {result.outputs.map((o) => (
                <a key={o.file_id} href={downloadUrl(o)} className="inline-flex h-9 items-center gap-2 rounded-lg border border-border-strong bg-surface px-3 text-sm hover:bg-surface-2">
                  <Download size={15} aria-hidden="true" /> {o.name}
                </a>
              ))}
              {result.outputs[1] && (
                <a href={`/view/${result.outputs[1].file_id}`} className="inline-flex h-9 items-center rounded-lg px-3 text-sm text-brand-700 hover:underline dark:text-brand-300">
                  Preview PDF
                </a>
              )}
            </div>
            {result.warnings.map((w) => (
              <p key={w} className="text-xs text-amber-700 dark:text-amber-400">{w}</p>
            ))}
            <ol className="grid gap-3 sm:grid-cols-2">
              <li className="aspect-video rounded-xl p-4 text-white" style={{ background: color }}>
                <p className="text-lg font-semibold">{result.outline.title}</p>
                <p className="text-sm opacity-80">{result.outline.subtitle}</p>
              </li>
              {result.outline.slides.map((s, i) => (
                <li key={i} className="aspect-video overflow-hidden rounded-xl border border-border bg-surface p-4">
                  <p className="text-xs text-muted">
                    {i + 2} · {s.kind}
                  </p>
                  <p className="font-semibold" style={{ color: s.kind === 'section' || s.kind === 'closing' ? color : undefined }}>
                    {s.title}
                  </p>
                  <ul className="mt-1 list-disc space-y-0.5 ps-4 text-xs text-muted">
                    {s.bullets.slice(0, 5).map((b, j) => (
                      <li key={j}>{b}</li>
                    ))}
                  </ul>
                </li>
              ))}
            </ol>
          </>
        )}
      </div>
    </div>
  )
}
