/**
 * Combine files into the OPEN document: add PDFs, images or Office files, order them (the open
 * document is one of the rows), then either update the open document (with Undo) or open the
 * combined file as a new tab.
 */
import clsx from 'clsx'
import { ChevronDown, ChevronUp, FilePlus, FileText, FileWarning, X } from 'lucide-react'
import { useId, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { formatBytes, runTool, uploadFiles, type FileOut } from '../../lib/api'
import { useShell } from '../shell'
import { useViewer } from '../store'
import { Spinner } from '../components/ui'
import { combineConversion, COMBINE_ACCEPT } from './catalog'
import { primaryBtn, Progress, secondaryBtn } from './parts'
import { errorOf, isPdf, runInPlace, undoInPlace } from './run'
import { useW } from './text'

const CURRENT = '__current__'

type Item = { id: string; name: string; size?: number }
type Phase = { k: 'idle' } | { k: 'uploading'; frac: number } | { k: 'converting'; name: string; frac: number | null } | { k: 'running' } | { k: 'error'; message: string } | { k: 'done'; previous?: string; current?: string; opened?: string; undone?: boolean }

export default function CombinePanel() {
  const w = useW()
  const navigate = useNavigate()
  const fileId = useViewer((s) => s.fileId)
  const title = useShell((s) => s.tabs.find((t) => t.fileId === s.activeId)?.title) ?? w('ws.thisDocument', 'This document')
  const [items, setItems] = useState<Item[]>([{ id: CURRENT, name: title }])
  const [asNew, setAsNew] = useState(false)
  const [phase, setPhase] = useState<Phase>({ k: 'idle' })
  const inputRef = useRef<HTMLInputElement>(null)
  const radio = useId()
  const added = items.filter((i) => i.id !== CURRENT).length
  const busy = phase.k === 'uploading' || phase.k === 'converting' || phase.k === 'running'

  const add = async (files: File[]) => {
    if (!files.length) return
    setPhase({ k: 'uploading', frac: 0 })
    try {
      const outs: FileOut[] = await uploadFiles(files, (frac) => setPhase({ k: 'uploading', frac }))
      // Merge reads PDFs and images only: convert Office, text and HTML files to PDF first.
      const ready: Item[] = []
      for (const o of outs) {
        const conv = combineConversion(o)
        if (!conv) {
          ready.push({ id: o.file_id, name: o.name, size: o.size })
          continue
        }
        setPhase({ k: 'converting', name: o.name, frac: null })
        const r = await runTool(conv.endpoint, conv.body, (frac) => setPhase({ k: 'converting', name: o.name, frac }))
        const pdf = r.outputs.find(isPdf)
        if (!pdf) throw new Error(w('ws.convertFailedNamed', 'Could not convert {name} to PDF.', { name: o.name }))
        ready.push({ id: pdf.file_id, name: o.name, size: pdf.size })
      }
      setItems((s) => [...s, ...ready])
      setPhase({ k: 'idle' })
    } catch (e) {
      setPhase({ k: 'error', message: errorOf(e).message })
    }
  }
  const move = (i: number, d: -1 | 1) =>
    setItems((s) => {
      const j = i + d
      if (j < 0 || j >= s.length) return s
      const n = s.slice()
      ;[n[i], n[j]] = [n[j], n[i]]
      return n
    })

  const run = async () => {
    if (!fileId || !added || busy) return
    setPhase({ k: 'running' })
    const ids = (fid: string) => items.map((i) => (i.id === CURRENT ? fid : i.id))
    if (asNew) {
      try {
        const r = await runTool('/api/organize/merge', { file_ids: ids(fileId), password: useViewer.getState().password ?? null })
        const out = r.outputs.find(isPdf)
        if (!out) throw new Error(w('ws.noOutput', 'The tool produced no file.'))
        setPhase({ k: 'done', opened: out.file_id })
        navigate(`/view/${out.file_id}`)
      } catch (e) {
        setPhase({ k: 'error', message: errorOf(e).message })
      }
      return
    }
    const out = await runInPlace('/api/organize/merge', (fid, pw) => ({ file_ids: ids(fid), password: pw ?? null }), w('ws.combining', 'Combining files…'))
    if (out.ok) {
      setPhase({ k: 'done', previous: out.previous, current: useViewer.getState().fileId ?? out.current })
      setItems([{ id: CURRENT, name: title }])
    } else if (out.reason === 'refused') setPhase({ k: 'error', message: w('ws.saveFirst', 'Save or discard your pending edits first: this tool changes the saved document.') })
    else setPhase({ k: 'error', message: out.message })
  }

  return (
    <div className="flex flex-col gap-3 p-3">
      <p className="text-xs leading-relaxed text-neutral-600 dark:text-neutral-400">{w('ws.combineDesc', 'Add files and put them in order. PDFs and images are combined as they are; Office, text and HTML files are converted to PDF first.')}</p>
      <ol className="flex flex-col gap-1" aria-label={w('ws.filesInOrder', 'Files in order')}>
        {items.map((it, i) => (
          <li key={it.id} className={clsx('flex items-center gap-2 rounded-lg border px-2 py-1.5 text-xs', it.id === CURRENT ? 'border-brand-300 bg-brand-50/60 dark:border-brand-800 dark:bg-brand-950/30' : 'border-neutral-200 dark:border-neutral-700')}>
            <span className="w-4 shrink-0 text-center tabular-nums text-neutral-400">{i + 1}</span>
            <FileText size={14} className={it.id === CURRENT ? 'shrink-0 text-brand-600 dark:text-brand-300' : 'shrink-0 text-neutral-400'} aria-hidden />
            <span className="min-w-0 flex-1">
              <span className="block truncate font-medium" title={it.name}>
                {it.name}
              </span>
              <span className="block text-[10px] text-neutral-500">{it.id === CURRENT ? w('ws.openDocument', 'Open document') : it.size ? formatBytes(it.size) : ''}</span>
            </span>
            <button type="button" disabled={i === 0} onClick={() => move(i, -1)} aria-label={w('ws.moveUp', 'Move up')} className="grid size-6 place-items-center rounded text-neutral-500 hover:bg-neutral-100 disabled:opacity-30 dark:hover:bg-neutral-800">
              <ChevronUp size={13} />
            </button>
            <button type="button" disabled={i === items.length - 1} onClick={() => move(i, 1)} aria-label={w('ws.moveDown', 'Move down')} className="grid size-6 place-items-center rounded text-neutral-500 hover:bg-neutral-100 disabled:opacity-30 dark:hover:bg-neutral-800">
              <ChevronDown size={13} />
            </button>
            {it.id !== CURRENT && (
              <button type="button" onClick={() => setItems((s) => s.filter((x) => x.id !== it.id))} aria-label={w('ws.removeNamed', 'Remove {name}', { name: it.name })} className="grid size-6 place-items-center rounded text-neutral-400 hover:bg-red-50 hover:text-red-600 dark:hover:bg-red-950/40">
                <X size={13} />
              </button>
            )}
          </li>
        ))}
      </ol>
      <button type="button" className={secondaryBtn} disabled={busy} onClick={() => inputRef.current?.click()}>
        <FilePlus size={13} /> {w('ws.addFiles', 'Add files…')}
      </button>
      <input
        ref={inputRef}
        type="file"
        multiple
        accept={COMBINE_ACCEPT}
        className="hidden"
        onChange={(e) => {
          const files = Array.from(e.target.files ?? [])
          e.target.value = ''
          void add(files)
        }}
      />
      <fieldset className="flex flex-col gap-1.5 text-xs">
        <legend className="mb-1 font-medium text-neutral-700 dark:text-neutral-300">{w('ws.result', 'Result')}</legend>
        <label className="flex cursor-pointer items-center gap-2">
          <input type="radio" name={radio} checked={!asNew} onChange={() => setAsNew(false)} className="accent-brand-600" />
          {w('ws.updateOpen', 'Update the open document')}
        </label>
        <label className="flex cursor-pointer items-center gap-2">
          <input type="radio" name={radio} checked={asNew} onChange={() => setAsNew(true)} className="accent-brand-600" />
          {w('ws.openAsNew', 'Open as a new document')}
        </label>
      </fieldset>
      <button type="button" className={primaryBtn} disabled={!added || busy || !fileId} onClick={() => void run()}>
        {phase.k === 'running' && <Spinner className="size-4 border-white/40 border-t-white" />}
        {added ? w('ws.combineN', 'Combine {n} files', { n: items.length }) : w('ws.combineAddFirst', 'Add files to combine')}
      </button>
      {phase.k === 'uploading' && <Progress frac={phase.frac} message={w('ws.uploading', 'Uploading…')} />}
      {phase.k === 'converting' && <Progress frac={phase.frac} message={w('ws.convertingNamed', 'Converting {name} to PDF…', { name: phase.name })} />}
      {phase.k === 'running' && <Progress frac={null} message={w('ws.combining', 'Combining files…')} />}
      {phase.k === 'error' && (
        <div role="alert" className="flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 p-2.5 text-xs text-red-800 dark:border-red-900/60 dark:bg-red-950/40 dark:text-red-200">
          <FileWarning size={14} className="mt-0.5 shrink-0" />
          <span className="min-w-0 flex-1 break-words">{phase.message}</span>
        </div>
      )}
      {phase.k === 'done' && phase.previous && (
        <div className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 p-2.5 text-xs text-emerald-900 dark:border-emerald-900/60 dark:bg-emerald-950/40 dark:text-emerald-200" aria-live="polite">
          <span className="flex-1">{phase.undone ? w('ws.undoneShort', 'Undone: the previous version is back.') : w('ws.combined', 'Combined. The open document now has the added pages.')}</span>
          {!phase.undone && fileId === phase.current && (
            <button type="button" className={secondaryBtn} onClick={() => void undoInPlace(phase.previous!).then((ok) => ok && setPhase({ ...phase, undone: true }))}>
              {w('ws.undo', 'Undo')}
            </button>
          )}
        </div>
      )}
    </div>
  )
}
