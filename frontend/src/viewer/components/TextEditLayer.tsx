/**
 * "Edit existing text" layer. Line mode: hover a line and click to retype it. Block mode: click a
 * paragraph to edit it as a whole in a multi-line editor (line breaks kept, list markers continued
 * on Enter, alignment switchable). Both commit one `replace_text` op. Both editors offer "Rewrite
 * with AI" (when the server has AI on): the chosen alternative becomes the `replace_text` op.
 */
import clsx from 'clsx'
import { AlignCenter, AlignLeft, AlignRight, Check, X } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { getTextSpans } from '../api'
import { applyRewrite } from '../editing'
import { pdfRectToCss, type PageGeom } from '../coords'
import { fontCss, guessFont } from '../fonts'
import { useViewer } from '../store'
import { blockText, continueList, firstSpan, guessAlign, lineHeightFactor, lineText, rectInside, rectKey, replaceOpForBlock, replaceOpForLine, textLines } from '../textedit'
import type { Align, RectT, TextBlock, TextLine } from '../types'
import AiRewritePopover, { AiRewriteButton } from './AiRewritePopover'
import { useT } from '../../lib/i18n'

type Editing = { kind: 'line'; line: TextLine; value: string } | { kind: 'block'; block: TextBlock; value: string; align: Align; original: string; originalAlign: Align }

export default function TextEditLayer({ page, geom }: { page: number; geom: PageGeom }) {
  const t = useT()
  const fileId = useViewer((s) => s.fileId)
  const spans = useViewer((s) => s.textSpans[page])
  const ops = useViewer((s) => s.ops)
  const unit = useViewer((s) => s.textEditUnit)
  const [editing, setEditingState] = useState<Editing | null>(null)
  // Mirrors `editing` synchronously so a blur that fires while the editor unmounts (after Escape)
  // cannot commit a stale value.
  const editingRef = useRef<Editing | null>(null)
  const setEditing = (e: Editing | null) => {
    editingRef.current = e
    setEditingState(e)
  }
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!fileId || spans) return
    let cancelled = false
    getTextSpans(fileId, page)
      .then((d) => {
        if (!cancelled) useViewer.getState().setTextSpans(page, d)
      })
      .catch((e: Error) => !cancelled && setError(e.message))
    return () => {
      cancelled = true
    }
  }, [fileId, page, spans])

  const blocks = useMemo(() => (spans ? spans.blocks.filter((b) => textLines(b).length > 0) : []), [spans])
  const lines = useMemo(() => blocks.flatMap((b) => textLines(b)), [blocks])

  // Text already replaced by a pending op is hidden (the op renders instead).
  const replacedRects = useMemo(() => {
    const out: RectT[] = []
    for (const p of ops) if (p.op.type === 'replace_text' && p.op.page === page) out.push(p.op.rect)
    return out
  }, [ops, page])
  const covered = (r: RectT) => replacedRects.some((x) => rectKey(x) === rectKey(r) || rectInside(r, x))

  const commitLine = (line: TextLine, value: string) => {
    if (value === lineText(line)) return
    // select it so the Properties panel (font, bold / italic / underline…) opens on the edit
    const id = useViewer.getState().addOp(replaceOpForLine(page, line, value), false)
    useViewer.getState().select({ kind: 'op', id })
  }
  const commitBlock = (e: Extract<Editing, { kind: 'block' }>) => {
    if (e.value === e.original && e.align === e.originalAlign) return
    const id = useViewer.getState().addOp(replaceOpForBlock(page, e.block, e.value.replace(/\s+$/, ''), e.align), false)
    useViewer.getState().select({ kind: 'op', id })
  }
  const commit = () => {
    const e = editingRef.current
    setEditing(null)
    if (!e) return
    if (e.kind === 'line') commitLine(e.line, e.value)
    else commitBlock(e)
  }

  if (error) return <div className="absolute left-2 top-8 z-10 rounded bg-red-600/90 px-2 py-1 text-xs text-white">{t('viewer.textEditLayer.textSpansUnavailableError', { error })}</div>

  const startLine = (line: TextLine) => setEditing({ kind: 'line', line, value: lineText(line) })
  const startBlock = (block: TextBlock) => {
    const text = blockText(block)
    const align = guessAlign(block)
    setEditing({ kind: 'block', block, value: text, align, original: text, originalAlign: align })
  }
  const activate = (e: React.KeyboardEvent, fn: () => void) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault()
      e.stopPropagation()
      fn()
    }
  }

  return (
    <div className="absolute inset-0 z-[2]">
      {unit === 'line' &&
        lines.map((line, i) => {
          if (covered(line.bbox)) return null
          const css = pdfRectToCss(geom, line.bbox)
          if (editing?.kind === 'line' && editing.line === line) {
            const first = firstSpan(line)
            return (
              <LineEditor
                key={i}
                value={editing.value}
                original={lineText(line)}
                onChange={(value) => setEditing({ kind: 'line', line, value })}
                onCommit={commit}
                onCancel={() => setEditing(null)}
                onRewrite={(text) => {
                  setEditing(null)
                  applyRewrite({ kind: 'line', page, line }, text)
                }}
                style={{
                  left: css.left - 2,
                  top: css.top - 2,
                  width: Math.max(css.width + 40, 80),
                  height: css.height + 4,
                  fontSize: (first?.size ?? 11) * geom.scale,
                  ...fontCss(guessFont(first)),
                  lineHeight: `${css.height}px`,
                  padding: '2px',
                  color: first?.color ?? '#000',
                }}
              />
            )
          }
          return (
            <div
              key={i}
              role="button"
              tabIndex={0}
              aria-label={t('viewer.textEditLayer.editLineSlice', { slice: lineText(line).slice(0, 60) })}
              className="v-line-box"
              style={{ left: css.left - 1, top: css.top - 1, width: css.width + 2, height: css.height + 2 }}
              title={t('viewer.textEditLayer.clickToEditThisLine')}
              onKeyDown={(e) => activate(e, () => startLine(line))}
              onClick={(e) => {
                e.stopPropagation()
                startLine(line)
              }}
            />
          )
        })}
      {unit === 'block' &&
        blocks.map((block, i) => {
          if (covered(block.bbox)) return null
          const css = pdfRectToCss(geom, block.bbox)
          if (editing?.kind === 'block' && editing.block === block)
            return (
              <BlockEditor
                key={i}
                editing={editing}
                geom={geom}
                onChange={setEditing}
                onCommit={commit}
                onCancel={() => setEditing(null)}
                onRewrite={(text) => {
                  setEditing(null)
                  applyRewrite({ kind: 'block', page, block, align: editing.align }, text)
                }}
              />
            )
          return (
            <div
              key={i}
              role="button"
              tabIndex={0}
              aria-label={t('viewer.textEditLayer.editParagraphSlice', { slice: blockText(block).slice(0, 60) })}
              className="v-line-box v-block-box"
              style={{ left: css.left - 2, top: css.top - 2, width: css.width + 4, height: css.height + 4 }}
              title={t('viewer.textEditLayer.clickToEditThisParagraph')}
              onKeyDown={(e) => activate(e, () => startBlock(block))}
              onClick={(e) => {
                e.stopPropagation()
                startBlock(block)
              }}
            />
          )
        })}
      {!spans && !error && <div className="absolute left-2 top-8 z-10 rounded bg-neutral-900/70 px-2 py-1 text-xs text-white">{t('viewer.textEditLayer.loadingText')}</div>}
    </div>
  )
}

/** One-line editor with a small toolbar (Rewrite with AI); leaving it commits. */
function LineEditor({
  value,
  original,
  onChange,
  onCommit,
  onCancel,
  onRewrite,
  style,
}: {
  value: string
  original: string
  onChange: (v: string) => void
  onCommit: () => void
  onCancel: () => void
  onRewrite: (text: string) => void
  style: React.CSSProperties
}) {
  const t = useT()
  const [ai, setAi] = useState(false)
  const { left, top, width, ...areaStyle } = style
  return (
    <div
      className="absolute z-10"
      style={{ left, top, width }}
      onBlur={(e) => {
        // leaving the editor (not moving into its own toolbar / AI panel) commits
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) onCommit()
      }}
      onPointerDown={(e) => e.stopPropagation()}
    >
      <div data-selection-popover className="absolute -top-9 left-0 flex items-center gap-0.5 rounded-lg border border-neutral-200 bg-white p-0.5 shadow-lg empty:hidden dark:border-neutral-700 dark:bg-neutral-900">
        <AiRewriteButton active={ai} onClick={() => setAi((v) => !v)} />
      </div>
      <textarea
        autoFocus
        spellCheck
        aria-label={t('viewer.textEditLayer.editLine')}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          e.stopPropagation()
          if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault()
            onCommit()
          }
          if (e.key === 'Escape') onCancel()
        }}
        onFocus={(e) => e.target.select()}
        className="block w-full resize-none overflow-hidden whitespace-pre bg-white text-black outline-none ring-2 ring-brand-500"
        style={areaStyle}
      />
      {ai && <AiRewritePopover className="absolute left-0 top-full mt-1" text={value.trim() ? value : original} onUse={onRewrite} onClose={() => setAi(false)} />}
    </div>
  )
}

function BlockEditor({
  editing,
  geom,
  onChange,
  onCommit,
  onCancel,
  onRewrite,
}: {
  editing: Extract<Editing, { kind: 'block' }>
  geom: PageGeom
  onChange: (e: Editing) => void
  onCommit: () => void
  onCancel: () => void
  onRewrite: (text: string) => void
}) {
  const t = useT()
  const [ai, setAi] = useState(false)
  const ref = useRef<HTMLTextAreaElement>(null)
  const caretRef = useRef<number | null>(null)
  const { block } = editing
  const css = pdfRectToCss(geom, block.bbox)
  const first = firstSpan(textLines(block)[0])
  const size = (first?.size ?? 11) * geom.scale
  const lh = lineHeightFactor(block) ?? 1.2
  const rows = editing.value.split('\n').length
  const height = Math.max(css.height + 8, rows * size * lh + 8)

  useEffect(() => {
    if (caretRef.current != null && ref.current) {
      ref.current.selectionStart = ref.current.selectionEnd = caretRef.current
      caretRef.current = null
    }
  })

  const setAlign = (align: Align) => onChange({ ...editing, align })
  return (
    <div
      className="absolute z-10"
      style={{ left: css.left - 4, top: css.top - 4, width: Math.max(css.width + 8, 120) }}
      onBlur={(e) => {
        // leaving the editor (not moving between its own controls) commits
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) onCommit()
      }}
      onPointerDown={(e) => e.stopPropagation()}
    >
      <div data-selection-popover className="v-fade-in absolute -top-9 left-0 flex items-center gap-0.5 rounded-lg border border-neutral-200 bg-white p-0.5 shadow-lg dark:border-neutral-700 dark:bg-neutral-900">
        {(
          [
            ['left', <AlignLeft size={14} key="l" />, 'Align left'],
            ['center', <AlignCenter size={14} key="c" />, 'Centre'],
            ['right', <AlignRight size={14} key="r" />, 'Align right'],
          ] as [Align, React.ReactNode, string][]
        ).map(([a, icon, label]) => (
          <button
            key={a}
            type="button"
            aria-label={label}
            aria-pressed={editing.align === a}
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => setAlign(a)}
            className={clsx('grid h-7 w-7 place-items-center rounded-md', editing.align === a ? 'bg-brand-100 text-brand-700 dark:bg-brand-900/60 dark:text-brand-200' : 'text-neutral-600 hover:bg-neutral-100 dark:text-neutral-300 dark:hover:bg-neutral-800')}
          >
            {icon}
          </button>
        ))}
        <AiRewriteButton active={ai} onClick={() => setAi((v) => !v)} />
        <span className="mx-1 h-5 w-px bg-neutral-200 dark:bg-neutral-700" aria-hidden />
        <button type="button" aria-label={t('viewer.textEditLayer.cancelEsc')} title={t('viewer.textEditLayer.cancelEsc')} onMouseDown={(e) => e.preventDefault()} onClick={onCancel} className="grid h-7 w-7 place-items-center rounded-md text-neutral-600 hover:bg-neutral-100 dark:text-neutral-300 dark:hover:bg-neutral-800">
          <X size={14} />
        </button>
        <button type="button" aria-label={t('viewer.textEditLayer.doneCtrlEnter')} title={t('viewer.textEditLayer.doneCtrlEnter')} onMouseDown={(e) => e.preventDefault()} onClick={onCommit} className="grid h-7 w-7 place-items-center rounded-md bg-brand-600 text-white hover:bg-brand-700">
          <Check size={14} />
        </button>
      </div>
      <textarea
        ref={ref}
        autoFocus
        spellCheck
        aria-label={t('viewer.textEditLayer.editParagraph')}
        value={editing.value}
        onChange={(e) => onChange({ ...editing, value: e.target.value })}
        onKeyDown={(e) => {
          e.stopPropagation()
          if (e.key === 'Escape') {
            e.preventDefault()
            onCancel()
            return
          }
          if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
            e.preventDefault()
            onCommit()
            return
          }
          if (e.key === 'Enter' && !e.shiftKey) {
            const el = e.currentTarget
            if (el.selectionStart !== el.selectionEnd) return
            const next = continueList(el.value, el.selectionStart)
            if (!next) return
            e.preventDefault()
            caretRef.current = next.caret
            onChange({ ...editing, value: next.value })
          }
        }}
        className="block w-full resize-none overflow-hidden whitespace-pre-wrap break-words bg-white text-black outline-none ring-2 ring-brand-500"
        style={{
          height,
          fontSize: size,
          ...fontCss(guessFont(first)),
          lineHeight: lh,
          padding: 3,
          textAlign: editing.align,
          color: first?.color ?? '#000',
        }}
      />
      {ai && <AiRewritePopover className="absolute left-0 top-full mt-1" text={editing.value.trim() ? editing.value : editing.original} onUse={onRewrite} onClose={() => setAi(false)} />}
    </div>
  )
}
