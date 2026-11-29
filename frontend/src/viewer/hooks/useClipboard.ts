/**
 * Clipboard for the page: Ctrl+V pastes an image (as an `image` op) or text (as a `freetext` box)
 * onto the current page; Ctrl+C / Ctrl+X copy or cut the selected object, which pastes as a copy.
 * When a node of the content panel is selected, Ctrl+C / Ctrl+X copy or cut that existing content
 * object and Ctrl+V draws it on the current page (POST /api/edit/content-ops copy-to-page).
 * Copying selected document text is left to the browser (pdf.js text layer).
 */
import { useEffect } from 'react'
import { uploadFiles, type ToolResult } from '../../lib/api'
import type { MessageKey } from '../../lib/i18n'
import { contentOps, type ContentOp } from '../api'
import { runServerChange } from '../docSwap'
import { opLabel, opSummary, translateOp } from '../ops'
import { useViewer, type ContentSelection } from '../store'
import type { EditOp, RectT } from '../types'
import { translate } from '../../lib/i18n'

const CONTENT_MIME = 'application/x-folio-content'

/** A content object copied (or cut) from the content panel, waiting to be pasted. */
let contentClip: (ContentSelection & { cut: boolean; text: string }) | null = null

/** What Ctrl+V would paste from the content panel, if anything (for menus). */
export function contentClipboard(): (ContentSelection & { cut: boolean }) | null {
  return contentClip
}

/** Remember a content-panel node for pasting (Ctrl+C / Ctrl+X or the panel's menu). */
export function copyContentNode(sel: ContentSelection, cut: boolean): string {
  const text = `[${sel.kind}] ${sel.label}`.slice(0, 200)
  contentClip = { ...sel, cut, text }
  useViewer.getState().notify('info', `${cut ? 'Cut' : 'Copied'} ${sel.kind} — select a page and press Ctrl+V to paste`)
  return text
}

/**
 * Draw the copied content object on `targetPage` (default: the current page) as a new version of the
 * document; a cut object is removed from its page in the same step.
 */
export async function pasteContentNode(targetPage?: number): Promise<ToolResult | null> {
  const s = useViewer.getState()
  const clip = contentClip
  if (!clip) return null
  if (clip.fileId !== s.fileId) {
    s.notify('warning', 'The copied object belongs to an earlier version of this document: copy it again')
    contentClip = null
    return null
  }
  const page = targetPage ?? s.currentPage
  if (clip.cut && page === clip.page) {
    s.notify('info', 'The object is already on this page')
    return null
  }
  const ops: ContentOp[] = [{ op: 'copy-to-page', path: clip.path, target_page: page }]
  if (clip.cut) ops.push({ op: 'delete', path: clip.path })
  const r = await runServerChange((fid, password) => contentOps(fid, clip.page, ops, password), {
    label: translate('viewer.hooks.useClipboard.pastingTheObject') as MessageKey,
    contentChanged: true,
    success: clip.cut ? translate('viewer.hooks.useClipboard.movedToPagePage', { page }) : translate('viewer.hooks.useClipboard.pastedOnPagePage', { page }),
  })
  if (r) {
    contentClip = null
    useViewer.getState().setContentSel(null)
  }
  return r
}

const OP_MIME = 'application/x-folio-op'
/** Fallback when the browser drops custom clipboard types: the last object copied in this tab. */
let lastCopied: { op: EditOp; text: string } | null = null

function isEditableTarget(t: EventTarget | null): boolean {
  if (!(t instanceof HTMLElement)) return false
  const tag = t.tagName
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || t.isContentEditable
}

const NOT_COPYABLE = new Set<EditOp['type']>(['replace_text', 'erase', 'edit_image', 'edit_path', 'delete_image', 'replace_image', 'delete_annot', 'update_annot', 'delete_link', 'form_value', 'rotate_page', 'delete_page', 'insert_blank_page', 'move_page', 'reorder_pages', 'crop_page', 'set_metadata'])

function pageSize(page: number): { w: number; h: number } {
  const p = useViewer.getState().info?.pages[page - 1]
  return { w: p?.width ?? 612, h: p?.height ?? 792 }
}

/** A rect of size w×h centred on the page (clamped to it), rounded to 0.1pt. */
function centred(page: number, w: number, h: number): RectT {
  const { w: pw, h: ph } = pageSize(page)
  const ww = Math.min(w, pw - 20)
  const hh = Math.min(h, ph - 20)
  const x = (pw - ww) / 2
  const y = (ph - hh) / 2
  const r = (n: number) => Math.round(n * 10) / 10
  return [r(x), r(y), r(x + ww), r(y + hh)]
}

async function pasteImage(file: File): Promise<void> {
  const s = useViewer.getState()
  const page = s.currentPage
  try {
    const named = file.name ? file : new File([file], `pasted.${(file.type.split('/')[1] || 'png').replace('jpeg', 'jpg')}`, { type: file.type })
    const [out] = await uploadFiles([named])
    const aspect = await new Promise<number>((resolve) => {
      const img = new Image()
      const url = URL.createObjectURL(file)
      img.onload = () => {
        resolve(img.naturalWidth / Math.max(1, img.naturalHeight))
        URL.revokeObjectURL(url)
      }
      img.onerror = () => {
        resolve(4 / 3)
        URL.revokeObjectURL(url)
      }
      img.src = url
    })
    const st = useViewer.getState()
    if (st.fileId !== s.fileId) return
    const { w: pw } = pageSize(page)
    const w = Math.min(240, pw * 0.5)
    st.addOp({ type: 'image', page, rect: centred(page, w, w / aspect), image_file_id: out.file_id, rotate: 0, keep_proportion: true })
    st.notify('success', 'Image pasted — drag to move, corners to resize')
  } catch (e) {
    useViewer.getState().notify('error', `Paste failed: ${(e as Error).message}`)
  }
}

function pasteText(text: string): void {
  const s = useViewer.getState()
  const page = s.currentPage
  const clean = text.replace(/\r\n?/g, '\n').replace(/\t/g, '    ').trimEnd()
  const lines = clean.split('\n')
  const size = s.style.fontSize
  const { w: pw } = pageSize(page)
  const longest = Math.max(...lines.map((l) => l.length))
  const w = Math.min(pw * 0.7, Math.max(80, longest * size * 0.55 + 8))
  // wrapped line count at that width, for the box height
  const perLine = Math.max(1, Math.floor((w - 4) / (size * 0.55)))
  const rows = lines.reduce((n, l) => n + Math.max(1, Math.ceil(l.length / perLine)), 0)
  const rect = centred(page, w, Math.min(rows, 40) * size * 1.25 + 6)
  const color = s.style.color === '#ffd400' ? '#000000' : s.style.color
  s.addOp({ type: 'freetext', page, rect, text: clean, font_size: size, color, font: s.style.font, align: s.style.align, underline: s.style.underline || undefined, strike: s.style.strike || undefined })
}

function pasteOp(op: EditOp): void {
  const s = useViewer.getState()
  let next = translateOp(op, 12, 12)
  if ('page' in next && next.page !== s.currentPage) next = { ...next, page: s.currentPage } as EditOp
  s.addOp(next)
  s.notify('info', `${opLabel(next)} pasted`)
}

export function useClipboard(enabled: boolean) {
  useEffect(() => {
    if (!enabled) return
    const blocked = () => {
      const s = useViewer.getState()
      return !s.doc || !!s.dialog || s.mode === 'organize'
    }
    const selectedOp = () => {
      const s = useViewer.getState()
      if (s.selection?.kind !== 'op' || s.editingOpId) return null
      const id = s.selection.id
      const po = s.ops.find((p) => p.id === id)
      return po && !NOT_COPYABLE.has(po.op.type) ? po : null
    }
    const copy = (e: ClipboardEvent, cut: boolean) => {
      if (e.defaultPrevented || isEditableTarget(e.target) || blocked()) return
      const sel = window.getSelection()
      if (sel && !sel.isCollapsed && sel.toString().trim()) return // copying document text: native
      const po = selectedOp()
      const st = useViewer.getState()
      if (!po && st.contentSel && st.contentSel.fileId === st.fileId && e.clipboardData) {
        // an existing content object picked in the content panel
        e.preventDefault()
        const text = copyContentNode(st.contentSel, cut)
        e.clipboardData.setData(CONTENT_MIME, text)
        e.clipboardData.setData('text/plain', text)
        lastCopied = null
        return
      }
      if (!po || !e.clipboardData) return
      e.preventDefault()
      const text = opSummary(po.op) || opLabel(po.op)
      e.clipboardData.setData(OP_MIME, JSON.stringify(po.op))
      e.clipboardData.setData('text/plain', text)
      lastCopied = { op: po.op, text }
      contentClip = null
      const s = useViewer.getState()
      if (cut) s.removeOp(po.id)
      s.notify('info', `${opLabel(po.op)} ${cut ? 'cut' : 'copied'}`)
    }
    const onCopy = (e: ClipboardEvent) => copy(e, false)
    const onCut = (e: ClipboardEvent) => copy(e, true)
    const onPaste = (e: ClipboardEvent) => {
      if (e.defaultPrevented || isEditableTarget(e.target) || blocked()) return
      const dt = e.clipboardData
      if (!dt) return
      const plain = dt.getData('text/plain')
      if (contentClip && (dt.getData(CONTENT_MIME) || plain === contentClip.text)) {
        e.preventDefault()
        void pasteContentNode()
        return
      }
      const raw = dt.getData(OP_MIME)
      if (raw) {
        try {
          e.preventDefault()
          pasteOp(JSON.parse(raw) as EditOp)
          return
        } catch {
          // not ours after all: fall through
        }
      }
      const file = Array.from(dt.files).find((f) => f.type.startsWith('image/')) ?? Array.from(dt.items).find((i) => i.kind === 'file' && i.type.startsWith('image/'))?.getAsFile()
      if (file) {
        e.preventDefault()
        void pasteImage(file)
        return
      }
      const text = dt.getData('text/plain')
      if (lastCopied && text === lastCopied.text) {
        e.preventDefault()
        pasteOp(lastCopied.op)
        return
      }
      if (text.trim()) {
        e.preventDefault()
        pasteText(text)
      }
    }
    document.addEventListener('copy', onCopy)
    document.addEventListener('cut', onCut)
    document.addEventListener('paste', onPaste)
    return () => {
      document.removeEventListener('copy', onCopy)
      document.removeEventListener('cut', onCut)
      document.removeEventListener('paste', onPaste)
    }
  }, [enabled])
}
