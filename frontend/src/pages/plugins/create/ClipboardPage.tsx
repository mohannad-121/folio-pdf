import { useEffect, useId, useRef, useState, type ClipboardEvent, type FormEvent } from 'react'
import { ArrowRight, ClipboardPaste, FileText, ImageIcon, Trash2, Upload, X } from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, Segmented } from '../../../components/ui'
import { formatBytes, getFile, uploadFiles, type FileOut } from '../../../lib/api'
import { useSearchParams } from 'react-router-dom'
import { categoryAccent } from '../../../lib/theme'
import { TOOLS_BY_ID } from '../../../lib/tools'
import Shell, { Field, Section } from './Shell'
import { PAPER_OPTIONS, useCreateRun } from './run'
import { translate, useT } from '../../../lib/i18n'

type Target = 'new' | 'insert'
type Format = 'auto' | 'plain' | 'markdown'

function readAsDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader()
    r.onload = () => resolve(String(r.result))
    r.onerror = () => reject(r.error ?? new Error(translate('create.clipboardPage.couldNotReadTheImage')))
    r.readAsDataURL(blob)
  })
}

export default function ClipboardPage() {
  const tr = useT()
  const tool = TOOLS_BY_ID['clipboard-to-pdf']
  const state = useCreateRun(tool)
  const id = useId()
  const acc = categoryAccent(tool.category)
  const [text, setText] = useState('')
  const [html, setHtml] = useState<string | null>(null)
  const [useHtml, setUseHtml] = useState(true)
  const [image, setImage] = useState<{ dataUrl: string; size: number; type: string } | null>(null)
  const [format, setFormat] = useState<Format>('auto')
  const [paper, setPaper] = useState('A4')
  const [fontSize, setFontSize] = useState(11)
  const [title, setTitle] = useState('')
  const [target, setTarget] = useState<Target>('new')
  const [pdf, setPdf] = useState<FileOut | null>(null)
  const [afterPage, setAfterPage] = useState<number | ''>('')
  const [uploading, setUploading] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const [params] = useSearchParams()
  const presetId = params.get('file')

  // "Continue with" from another tool: add the clipboard to that PDF.
  useEffect(() => {
    if (!presetId) return
    getFile(presetId).then(
      (f) => {
        if (!/pdf/i.test(f.content_type) && !/\.pdf$/i.test(f.name)) return
        setTarget('insert')
        setPaper('match')
        setPdf(f)
        setAfterPage(f.page_count ?? '')
      },
      () => undefined,
    )
  }, [presetId])

  const takeImage = async (blob: Blob) => {
    if (blob.size > 60 * 1024 * 1024) {
      setNotice(tr('create.clipboardPage.thatImageIsLargerThan'))
      return
    }
    setImage({ dataUrl: await readAsDataUrl(blob), size: blob.size, type: blob.type })
  }

  const onPaste = (e: ClipboardEvent<HTMLElement>) => {
    const dt = e.clipboardData
    const img = Array.from(dt.items).find((it) => it.kind === 'file' && it.type.startsWith('image/'))
    const htmlData = dt.getData('text/html')
    const plain = dt.getData('text/plain')
    if (img) {
      e.preventDefault()
      const f = img.getAsFile()
      if (f) void takeImage(f)
      if (plain && !text) setText(plain)
      return
    }
    if (htmlData && htmlData.trim()) {
      e.preventDefault()
      setHtml(htmlData)
      setUseHtml(true)
      setText(plain)
    }
  }

  // Paste anywhere on the page (outside inputs) fills the clipboard area too.
  useEffect(() => {
    const handler = (e: globalThis.ClipboardEvent) => {
      const t = e.target as HTMLElement | null
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return
      if (!e.clipboardData) return
      onPaste(e as unknown as ClipboardEvent<HTMLElement>)
      if (!e.defaultPrevented) {
        const plain = e.clipboardData.getData('text/plain')
        if (plain) setText((cur) => (cur ? `${cur}\n${plain}` : plain))
      }
    }
    window.addEventListener('paste', handler)
    return () => window.removeEventListener('paste', handler)
  })

  const readClipboard = async () => {
    setNotice(null)
    try {
      if (!navigator.clipboard?.read) throw new Error('unsupported')
      const items = await navigator.clipboard.read()
      for (const item of items) {
        const imgType = item.types.find((t) => t.startsWith('image/'))
        if (imgType) await takeImage(await item.getType(imgType))
        if (item.types.includes('text/html')) {
          setHtml(await (await item.getType('text/html')).text())
          setUseHtml(true)
        }
        if (item.types.includes('text/plain')) setText(await (await item.getType('text/plain')).text())
      }
    } catch {
      setNotice(tr('create.clipboardPage.yourBrowserDidNotAllow'))
    }
  }

  const uploadPdf = async (files: FileList | null) => {
    const f = files?.[0]
    if (!f) return
    setUploading(true)
    try {
      const [out] = await uploadFiles([f])
      setPdf(out)
      setAfterPage(out.page_count ?? '')
    } catch (e) {
      state.setError(e instanceof Error ? e.message : String(e))
    } finally {
      setUploading(false)
    }
  }

  const hasContent = !!text.trim() || (!!html && useHtml) || !!image
  const blocker = !hasContent ? 'Paste or type something first.' : target === 'insert' && !pdf ? 'Choose the PDF to add the pages to.' : null

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (blocker) return
    const body: Record<string, unknown> = { format, font_size: fontSize }
    if (html && useHtml) body.html = html
    else if (text.trim()) body.text = text
    if (image) body.image_data_url = image.dataUrl
    if (title.trim()) body.title = title.trim()
    if (target === 'insert' && pdf) {
      body.file_id = pdf.file_id
      body.paper = paper === 'match' ? 'match' : paper
      if (afterPage !== '') body.after_page = afterPage
      void state.run('/api/create/clipboard/insert', body)
    } else {
      body.paper = paper === 'match' ? 'A4' : paper
      void state.run(tool.endpoint, body)
    }
  }

  return (
    <Shell toolId="clipboard-to-pdf" state={state}>
      <form onSubmit={submit} className="space-y-6">
        <Section
          title={tr('create.clipboardPage.clipboard')}
          actions={
            <Button size="sm" variant="secondary" leftIcon={<ClipboardPaste />} onClick={() => void readClipboard()}>
              {tr('create.clipboardPage.pasteFromClipboard')}
            </Button>
          }
        >
          <div className="space-y-4">
            {notice && <p className="rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-800 dark:bg-amber-500/10 dark:text-amber-200">{notice}</p>}
            {html && (
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl bg-surface-2/60 p-3 ring-1 ring-inset ring-border">
                <span className="flex items-center gap-2 text-sm">
                  <FileText size={16} className={acc.text} /> {tr('create.clipboardPage.formattedContentCapturedBytes', { bytes: formatBytes(html.length) })}
                </span>
                <div className="flex items-center gap-2">
                  <Segmented<'html' | 'text'>
                    size="sm"
                    value={useHtml ? 'html' : 'text'}
                    onChange={(v) => setUseHtml(v === 'html')}
                    aria-label={tr('create.clipboardPage.useFormatting')}
                    options={[
                      { value: 'html', label: tr('create.clipboardPage.keepFormatting') },
                      { value: 'text', label: tr('create.clipboardPage.plainText') },
                    ]}
                  />
                  <Button size="xs" variant="ghost" aria-label={tr('create.clipboardPage.discardFormattedContent')} onClick={() => setHtml(null)}>
                    <X size={14} />
                  </Button>
                </div>
              </div>
            )}
            <Field label={tr('common.text')} htmlFor={`${id}-text`} help={tr('create.clipboardPage.plainTextOrMarkdownLong')}>
              <textarea
                id={`${id}-text`}
                rows={12}
                className="field font-mono text-xs leading-relaxed"
                placeholder={tr('create.clipboardPage.pasteHereCtrlVV')}
                value={text}
                onChange={(e) => setText(e.target.value)}
                onPaste={onPaste}
                disabled={!!html && useHtml}
              />
            </Field>
            {image ? (
              <div className="flex items-center gap-4 rounded-xl border border-border p-3">
                <img src={image.dataUrl} alt={tr('create.clipboardPage.pasted')} className="h-20 max-w-40 rounded-md border border-border object-contain" />
                <div className="min-w-0 flex-1 text-sm">
                  <div className="flex items-center gap-2 font-medium">
                    <ImageIcon size={15} /> {tr('common.image')}
                  </div>
                  <p className="text-xs text-muted">
                    {image.type || 'image'} {tr('create.clipboardPage.bytesAddedAfterTheText', { bytes: formatBytes(image.size) })}
                  </p>
                </div>
                <Button size="sm" variant="ghost" leftIcon={<Trash2 />} onClick={() => setImage(null)}>
                  {tr('common.remove')}
                </Button>
              </div>
            ) : (
              <label className="flex cursor-pointer items-center gap-2 text-sm text-muted hover:text-fg">
                <ImageIcon size={15} /> {tr('create.clipboardPage.orChooseAnImageFile')}
                <input type="file" accept="image/*" className="sr-only" onChange={(e) => e.target.files?.[0] && void takeImage(e.target.files[0])} />
              </label>
            )}
          </div>
        </Section>

        <Section title={tr('common.output')}>
          <div className="space-y-5">
            <Segmented<Target>
              value={target}
              onChange={(v) => {
                setTarget(v)
                setPaper(v === 'insert' ? 'match' : 'A4')
              }}
              block
              aria-label={tr('create.clipboardPage.whereThePagesGo')}
              options={[
                { value: 'new', label: tr('create.clipboardPage.newPdf') },
                { value: 'insert', label: tr('create.clipboardPage.addToAnExistingPdf') },
              ]}
            />
            {target === 'insert' && (
              <div className="grid gap-5 sm:grid-cols-2">
                <div className="sm:col-span-2">
                  {pdf ? (
                    <div className="flex items-center justify-between gap-3 rounded-xl border border-border p-3 text-sm">
                      <span className="min-w-0 truncate">
                        <FileText size={15} className="mr-1.5 inline" /> {pdf.name}
                      </span>
                      <span className="flex items-center gap-2">
                        {pdf.page_count != null && <Badge tone="neutral">{tr('create.clipboardPage.pageCountPages', { page_count: pdf.page_count })}</Badge>}
                        <Button size="xs" variant="ghost" onClick={() => setPdf(null)}>
                          {tr('common.change')}
                        </Button>
                      </span>
                    </div>
                  ) : (
                    <>
                      <Button variant="secondary" leftIcon={<Upload />} loading={uploading} onClick={() => fileRef.current?.click()}>
                        {tr('create.clipboardPage.choosePdf')}
                      </Button>
                      <input ref={fileRef} type="file" accept="application/pdf,.pdf" className="sr-only" onChange={(e) => void uploadPdf(e.target.files)} />
                    </>
                  )}
                </div>
                <Field label={tr('create.clipboardPage.insertAfterPage')} htmlFor={`${id}-after`} help={tr('create.clipboardPage.n0PutsTheNewPages')}>
                  <input
                    id={`${id}-after`}
                    type="number"
                    className="field"
                    min={0}
                    max={pdf?.page_count ?? undefined}
                    value={afterPage}
                    onChange={(e) => setAfterPage(e.target.value === '' ? '' : e.target.valueAsNumber)}
                  />
                </Field>
              </div>
            )}
            <div className="grid gap-5 sm:grid-cols-3">
              <Field label={tr('create.clipboardPage.paperSize')} htmlFor={`${id}-paper`}>
                <select id={`${id}-paper`} className="field" value={paper} onChange={(e) => setPaper(e.target.value)}>
                  {target === 'insert' && <option value="match">{tr('create.clipboardPage.sameAsThePdf')}</option>}
                  {PAPER_OPTIONS.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                  {target === 'new' && <option value="fit">{tr('create.clipboardPage.fitTheImage')}</option>}
                </select>
              </Field>
              <Field label={tr('create.clipboardPage.textFormat')} htmlFor={`${id}-format`}>
                <select id={`${id}-format`} className="field" value={format} onChange={(e) => setFormat(e.target.value as Format)}>
                  <option value="auto">{tr('create.clipboardPage.detectAutomatically')}</option>
                  <option value="plain">{tr('create.clipboardPage.plainText')}</option>
                  <option value="markdown">Markdown</option>
                </select>
              </Field>
              <Field label={tr('create.clipboardPage.fontSizePt')} htmlFor={`${id}-fs`}>
                <input id={`${id}-fs`} type="number" className="field" min={5} max={72} value={fontSize} onChange={(e) => setFontSize(e.target.valueAsNumber || 11)} />
              </Field>
              {target === 'new' && (
                <Field label={tr('common.documentTitle')} htmlFor={`${id}-title`} className="sm:col-span-3">
                  <input id={`${id}-title`} type="text" className="field" placeholder={tr('create.clipboardPage.clipboard')} maxLength={200} value={title} onChange={(e) => setTitle(e.target.value)} />
                </Field>
              )}
            </div>
          </div>
        </Section>

        <div className="flex flex-wrap items-center justify-end gap-3">
          {blocker && <span className="text-sm text-muted">{blocker}</span>}
          <Button type="submit" variant="accent" size="lg" disabled={!!blocker || uploading} className={clsx('min-w-48', acc.gradient)} rightIcon={<ArrowRight />}>
            {target === 'insert' ? tr('create.clipboardPage.addPages') : tr('common.createPdf')}
          </Button>
        </div>
      </form>
    </Shell>
  )
}
