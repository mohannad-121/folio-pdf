/**
 * Narrow vertical quick-tool strip beside the page: the handful of tools for the current mode
 * tab (select / hand, comment, highlight, draw, add text, sign... ) and "More" for the rest. The
 * active viewer mode is highlighted.
 */
import clsx from 'clsx'
import { ArrowUpRight, BadgeCheck, Camera, Circle, Ellipsis, Eraser, FilePenLine, Hand, Highlighter, Image as ImageIcon, Link2, MessageSquarePlus, Minus, MousePointer2, Pen, PenLine, Ruler, Scissors, Square, SquareMousePointer, SquarePen, Stamp, StickyNote, TextCursorInput, Type } from 'lucide-react'
import type { ReactNode } from 'react'
import { useShortcuts, effectiveKeys, formatCombo, type CommandId } from '../shortcuts'
import { useViewer } from '../store'
import { toolbarHint } from '../toolbarHints'
import type { MarkupType, Mode, ShapeType } from '../types'
import { IconButton } from '../components/ui'
import { PopoverButton } from '../components/Popover'
import type { WsGroup } from './catalog'
import { useWorkspace } from './store'
import { useW } from './text'
import { translate } from '../../lib/i18n'

interface QuickTool {
  key: string
  label: string
  icon: ReactNode
  mode: Mode
  markup?: MarkupType
  shape?: ShapeType
  cmd?: CommandId
  hint: string
}

const I = 17
const TOOLS: Record<string, QuickTool> = {
  select: { key: 'select', get label() { return translate('common.select') }, icon: <MousePointer2 size={I} />, mode: 'select', cmd: 'tool-select', hint: 'select' },
  hand: { key: 'hand', get label() { return translate('viewer.workspace.quickStrip.hand') }, icon: <Hand size={I} />, mode: 'hand', cmd: 'tool-hand', hint: 'hand' },
  comment: { key: 'comment', get label() { return translate('viewer.workspace.quickStrip.addAComment') }, icon: <MessageSquarePlus size={I} />, mode: 'note', cmd: 'tool-note', hint: 'note' },
  highlight: { key: 'highlight', get label() { return translate('common.highlight') }, icon: <Highlighter size={I} />, mode: 'markup', markup: 'highlight', cmd: 'tool-highlight', hint: 'markup-highlight' },
  draw: { key: 'draw', get label() { return translate('common.draw') }, icon: <Pen size={I} />, mode: 'draw', cmd: 'tool-draw', hint: 'draw' },
  text: { key: 'text', get label() { return translate('viewer.workspace.quickStrip.addText') }, icon: <Type size={I} />, mode: 'text', cmd: 'tool-text', hint: 'text' },
  sign: { key: 'sign', get label() { return translate('viewer.workspace.quickStrip.sign') }, icon: <PenLine size={I} />, mode: 'sign', cmd: 'tool-sign', hint: 'sign' },
  'edit-text': { key: 'edit-text', get label() { return translate('viewer.workspace.quickStrip.editTextImages') }, icon: <TextCursorInput size={I} />, mode: 'edit-text', cmd: 'tool-edit-text', hint: 'edit-text' },
  'edit-object': { key: 'edit-object', get label() { return translate('viewer.workspace.quickStrip.editObjects') }, icon: <SquareMousePointer size={I} />, mode: 'edit-object', hint: 'edit-object' },
  image: { key: 'image', get label() { return translate('viewer.workspace.quickStrip.addAnImage') }, icon: <ImageIcon size={I} />, mode: 'image', cmd: 'tool-image', hint: 'image' },
  link: { key: 'link', get label() { return translate('viewer.workspace.quickStrip.addALink') }, icon: <Link2 size={I} />, mode: 'link', cmd: 'tool-link', hint: 'link' },
  note: { key: 'note', get label() { return translate('common.stickyNote') }, icon: <StickyNote size={I} />, mode: 'note', cmd: 'tool-note', hint: 'note' },
  tools: { key: 'tools', get label() { return translate('viewer.workspace.quickStrip.commentTools') }, icon: <MessageSquarePlus size={I} />, mode: 'comment', cmd: 'tool-comment', hint: 'comment' },
  rect: { key: 'rect', get label() { return translate('viewer.workspace.quickStrip.rectangle') }, icon: <Square size={I} />, mode: 'shape', shape: 'rect', hint: 'shape-rect' },
  ellipse: { key: 'ellipse', get label() { return translate('viewer.workspace.quickStrip.ellipse') }, icon: <Circle size={I} />, mode: 'shape', shape: 'ellipse', hint: 'shape-ellipse' },
  line: { key: 'line', get label() { return translate('common.line') }, icon: <Minus size={I} />, mode: 'shape', shape: 'line', hint: 'shape-line' },
  arrow: { key: 'arrow', get label() { return translate('viewer.workspace.quickStrip.arrow') }, icon: <ArrowUpRight size={I} />, mode: 'shape', shape: 'arrow', hint: 'shape-arrow' },
  eraser: { key: 'eraser', get label() { return translate('viewer.workspace.quickStrip.eraser') }, icon: <Eraser size={I} />, mode: 'eraser', hint: 'eraser' },
  stamp: { key: 'stamp', get label() { return translate('common.stamp') }, icon: <Stamp size={I} />, mode: 'stamp', cmd: 'tool-stamp', hint: 'stamp' },
  measure: { key: 'measure', get label() { return translate('viewer.workspace.quickStrip.measure') }, icon: <Ruler size={I} />, mode: 'measure', cmd: 'tool-measure', hint: 'measure' },
  snapshot: { key: 'snapshot', get label() { return translate('viewer.workspace.quickStrip.snapshot') }, icon: <Camera size={I} />, mode: 'snapshot', hint: 'snapshot' },
  redact: { key: 'redact', get label() { return translate('common.redact') }, icon: <Scissors size={I} />, mode: 'redact', cmd: 'tool-redact', hint: 'redact' },
  prepare: { key: 'prepare', get label() { return translate('viewer.workspace.quickStrip.prepareAForm') }, icon: <SquarePen size={I} />, mode: 'prepare', cmd: 'tool-prepare', hint: 'prepare' },
  forms: { key: 'forms', get label() { return translate('viewer.workspace.quickStrip.fillInAForm') }, icon: <FilePenLine size={I} />, mode: 'forms', cmd: 'tool-forms', hint: 'forms' },
  certify: { key: 'certify', get label() { return translate('viewer.workspace.quickStrip.useACertificate') }, icon: <BadgeCheck size={I} />, mode: 'certify', cmd: 'tool-certify', hint: 'certify' },
}

/** Strip contents per mode tab (the rest are under "More"). */
const STRIP: Record<WsGroup, string[]> = {
  all: ['select', 'hand', 'comment', 'highlight', 'draw', 'text', 'sign'],
  edit: ['select', 'edit-text', 'edit-object', 'text', 'image', 'link'],
  convert: ['select', 'hand', 'comment', 'highlight'],
  esign: ['select', 'sign', 'forms', 'prepare', 'stamp', 'certify'],
  review: ['select', 'comment', 'highlight', 'draw', 'tools', 'stamp', 'measure'],
  protect: ['select', 'redact', 'sign', 'certify'],
}

function isActive(t: QuickTool, mode: Mode, markup: MarkupType, shape: ShapeType): boolean {
  if (t.mode !== mode) return false
  if (t.markup) return markup === t.markup
  if (t.shape) return shape === t.shape
  return true
}

function pick(t: QuickTool) {
  const v = useViewer.getState()
  if (t.markup) v.setMarkupType(t.markup)
  if (t.shape) v.setShapeType(t.shape)
  v.setMode(t.mode)
}

export default function QuickStrip() {
  const w = useW()
  const group = useWorkspace((s) => s.group)
  const mode = useViewer((s) => s.mode)
  const markup = useViewer((s) => s.markupType)
  const shape = useViewer((s) => s.shapeType)
  const overrides = useShortcuts((s) => s.overrides)
  const keyOf = (c?: CommandId) => {
    const k = c ? effectiveKeys(c, overrides)[0] : undefined
    return k ? formatCombo(k) : undefined
  }
  const shown = STRIP[group].map((k) => TOOLS[k])
  const rest = Object.values(TOOLS).filter((t) => !STRIP[group].includes(t.key) && !(t.key === 'note' && STRIP[group].includes('comment')))
  const moreActive = rest.some((t) => isActive(t, mode, markup, shape))
  return (
    <div role="toolbar" aria-orientation="vertical" aria-label={w('ws.quickTools', 'Quick tools')} className="z-10 flex w-11 shrink-0 flex-col items-center gap-1 border-e border-neutral-200 bg-white/95 py-2 dark:border-neutral-800 dark:bg-neutral-950/95">
      {shown.map((t) => (
        <IconButton key={t.key} label={w(`ws.qt.${t.key}`, t.label)} shortcut={keyOf(t.cmd)} desc={toolbarHint(t.hint)} tipSide="right" active={isActive(t, mode, markup, shape)} onClick={() => pick(t)}>
          {t.icon}
        </IconButton>
      ))}
      <span className="my-0.5 h-px w-6 bg-neutral-200 dark:bg-neutral-800" aria-hidden />
      <PopoverButton label={w('ws.moreQuick', 'More tools')} icon={<Ellipsis size={I} />} active={moreActive} desc={w('ws.moreQuickDesc', 'Shapes, stamps, measuring, redaction and more.')} panelClassName="w-56 p-1.5">
        {(close) => (
          <div role="menu" aria-label={w('ws.moreQuick', 'More tools')} className="flex flex-col">
            {rest.map((t) => {
              const on = isActive(t, mode, markup, shape)
              return (
                <button
                  key={t.key}
                  type="button"
                  role="menuitemradio"
                  aria-checked={on}
                  onClick={() => {
                    close()
                    pick(t)
                  }}
                  className={clsx('flex w-full items-center gap-2.5 rounded-md px-2 py-1.5 text-start text-xs hover:bg-neutral-100 focus-visible:bg-neutral-100 focus-visible:outline-none dark:hover:bg-neutral-800 dark:focus-visible:bg-neutral-800', on && 'bg-brand-50 text-brand-700 dark:bg-brand-900/40 dark:text-brand-200')}
                >
                  <span className="grid size-5 place-items-center [&>svg]:size-4">{t.icon}</span>
                  <span className="flex-1 truncate">{w(`ws.qt.${t.key}`, t.label)}</span>
                  {keyOf(t.cmd) && <kbd className="rounded border border-neutral-200 px-1 font-sans text-[10px] text-neutral-400 dark:border-neutral-700">{keyOf(t.cmd)}</kbd>}
                </button>
              )
            })}
          </div>
        )}
      </PopoverButton>
    </div>
  )
}
