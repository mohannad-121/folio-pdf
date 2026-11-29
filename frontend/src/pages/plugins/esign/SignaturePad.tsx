/** Signature capture: draw (pointer / touch), type (rendered in a script font by the server) or upload. */
import { useRef, useState } from 'react'
import { Eraser, Upload } from 'lucide-react'
import { Button, Dialog, Segmented } from '../../../components/ui'
import { inputCls } from './ui'

export type SignatureValue = { method: 'draw' | 'upload'; data_url: string } | { method: 'type'; text: string; style: string }

export default function SignaturePad({ open, onClose, onDone, kind = 'signature', defaultName = '' }: { open: boolean; onClose: () => void; onDone: (v: SignatureValue) => void; kind?: 'signature' | 'initials' | 'stamp'; defaultName?: string }) {
  const [mode, setMode] = useState<'type' | 'draw' | 'upload'>(kind === 'stamp' ? 'upload' : 'type')
  const initials = defaultName
    .split(/\s+/)
    .filter(Boolean)
    .map((w) => w[0]?.toUpperCase())
    .join('')
  const [text, setText] = useState(kind === 'initials' ? initials : defaultName)
  const [upload, setUpload] = useState<string | null>(null)
  const [uploadError, setUploadError] = useState<string | null>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const drawing = useRef(false)
  const [hasInk, setHasInk] = useState(false)

  const ctx = () => {
    const c = canvas.current
    const g = c?.getContext('2d')
    if (g) {
      g.lineWidth = 2.6
      g.lineCap = 'round'
      g.lineJoin = 'round'
      g.strokeStyle = '#0f1752'
    }
    return g
  }
  const point = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const r = e.currentTarget.getBoundingClientRect()
    return [((e.clientX - r.left) / r.width) * e.currentTarget.width, ((e.clientY - r.top) / r.height) * e.currentTarget.height] as const
  }
  const clear = () => {
    const c = canvas.current
    c?.getContext('2d')?.clearRect(0, 0, c.width, c.height)
    setHasInk(false)
  }

  const onFile = (f: File | undefined) => {
    setUploadError(null)
    if (!f) return
    if (!/^image\/(png|jpeg|webp|gif)$/.test(f.type)) return setUploadError('Choose a PNG, JPEG, WebP or GIF image.')
    if (f.size > 2 * 1024 * 1024) return setUploadError('The image can be at most 2 MB.')
    const reader = new FileReader()
    reader.onload = () => setUpload(String(reader.result))
    reader.readAsDataURL(f)
  }

  const ready = mode === 'type' ? text.trim().length > 0 : mode === 'draw' ? hasInk : !!upload
  const title = kind === 'initials' ? 'Add your initials' : kind === 'stamp' ? 'Add your stamp' : 'Add your signature'

  return (
    <Dialog open={open} onClose={onClose} title={title} size="lg">
      <div className="space-y-4 p-5">
        <Segmented
          aria-label="How to sign"
          value={mode}
          onChange={setMode}
          options={[
            { value: 'type', label: 'Type' },
            { value: 'draw', label: 'Draw' },
            { value: 'upload', label: 'Upload image' },
          ]}
        />
        {mode === 'type' && (
          <div className="space-y-3">
            <label htmlFor="esign-sig-text" className="sr-only">
              Your name
            </label>
            <input id="esign-sig-text" className={inputCls} value={text} maxLength={120} onChange={(e) => setText(e.target.value)} placeholder="Type your name" data-autofocus />
            <div className="grid h-28 place-items-center rounded-xl border border-border bg-white text-4xl text-[#0f1752]" style={{ fontFamily: '"Segoe Script", "Brush Script MT", "Lucida Handwriting", cursive' }} aria-hidden="true">
              {text || ' '}
            </div>
          </div>
        )}
        {mode === 'draw' && (
          <div className="space-y-2">
            <canvas
              ref={canvas}
              width={900}
              height={300}
              aria-label="Signature drawing area. Use a mouse, pen or finger; or choose Type for keyboard signing."
              role="img"
              className="h-44 w-full touch-none rounded-xl border border-border bg-white"
              onPointerDown={(e) => {
                e.currentTarget.setPointerCapture(e.pointerId)
                drawing.current = true
                const g = ctx()
                const [x, y] = point(e)
                g?.beginPath()
                g?.moveTo(x, y)
                g?.lineTo(x + 0.1, y + 0.1)
                g?.stroke()
                setHasInk(true)
              }}
              onPointerMove={(e) => {
                if (!drawing.current) return
                const g = ctx()
                const [x, y] = point(e)
                g?.lineTo(x, y)
                g?.stroke()
              }}
              onPointerUp={() => (drawing.current = false)}
              onPointerCancel={() => (drawing.current = false)}
            />
            <Button size="sm" variant="ghost" leftIcon={<Eraser />} onClick={clear}>
              Clear
            </Button>
          </div>
        )}
        {mode === 'upload' && (
          <div className="space-y-2">
            <label className="flex cursor-pointer flex-col items-center gap-2 rounded-xl border-2 border-dashed border-border px-4 py-8 text-sm text-muted hover:bg-surface-2 focus-within:outline-2 focus-within:outline-brand-500">
              <Upload aria-hidden="true" />
              {upload ? 'Choose another image' : 'Choose an image of your signature'}
              <input type="file" accept="image/png,image/jpeg,image/webp,image/gif" className="sr-only" onChange={(e) => onFile(e.target.files?.[0])} />
            </label>
            {uploadError && <p className="text-sm text-red-600">{uploadError}</p>}
            {upload && <img src={upload} alt="Uploaded signature preview" className="mx-auto max-h-28 rounded border border-border bg-white" />}
          </div>
        )}
        <p className="text-xs text-muted">By selecting Apply, you agree this mark is your electronic {kind === 'initials' ? 'initials' : 'signature'} for this document.</p>
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button
            disabled={!ready}
            onClick={() => {
              if (mode === 'type') onDone({ method: 'type', text: text.trim(), style: 'cursive' })
              else if (mode === 'draw' && canvas.current) onDone({ method: 'draw', data_url: canvas.current.toDataURL('image/png') })
              else if (upload) onDone({ method: 'upload', data_url: upload })
            }}
          >
            Apply
          </Button>
        </div>
      </div>
    </Dialog>
  )
}
