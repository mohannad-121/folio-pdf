/**
 * Content panel (Acrobat's Content pane): the page's content objects as a tree - text objects, images,
 * vector paths and form XObjects nested in marked-content sections and q..Q groups (GET
 * /api/edit/content-tree). Hovering a node outlines it on the page; its menu (right click, the ⋯
 * button or the context-menu key) deletes it, marks it as an artifact, brings it forward / sends it
 * backward, or copies / cuts it for pasting onto another page. Every change is a new version of the
 * document (POST /api/edit/content-ops); "Undo" in the confirmation switches back to the previous one.
 */
import clsx from 'clsx'
import { BringToFront, ChevronRight, ClipboardPaste, Copy, Ellipsis, FileText, Image as ImageIcon, ListTree, RefreshCw, Scissors, SendToBack, Shapes, Square, Tag, Trash2, Type } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { FileOut, ToolResult } from '../../lib/api'
import type { MessageKey } from '../../lib/i18n'
import { contentOps, getContentTree, type ContentOp, type ContentOpKind } from '../api'
import { blockedByPendingEdits, errorText, runServerChange } from '../docSwap'
import { contentClipboard, copyContentNode, pasteContentNode } from '../hooks/useClipboard'
import { useViewer } from '../store'
import type { ContentNode } from '../types'
import { Spinner } from './ui'
import { translate, useT } from '../../lib/i18n'

const KIND_ICON: Record<ContentNode['kind'], React.ReactNode> = {
  text: <Type size={13} />,
  image: <ImageIcon size={13} />,
  path: <Shapes size={13} />,
  form: <FileText size={13} />,
  shading: <Square size={13} />,
  marked: <Tag size={13} />,
  group: <ListTree size={13} />,
}
const KIND_LABEL: Record<ContentNode['kind'], string> = {
  get text() { return translate('common.text') },
  get image() { return translate('common.image') },
  get path() { return translate('viewer.contentPanel.path') },
  get form() { return translate('viewer.contentPanel.formXobject') },
  get shading() { return translate('viewer.contentPanel.shading') },
  get marked() { return translate('viewer.contentPanel.markedContent') },
  get group() { return translate('viewer.contentPanel.group') },
}

const keyOf = (path: number[]) => path.join('.')

interface TreeState {
  key: string
  status: 'loading' | 'ready' | 'error'
  nodes: ContentNode[]
  operators: number
  error: string | null
}

/** Visible rows of the tree (depth-first, collapsed nodes hide their children). */
function flatten(nodes: ContentNode[], open: Set<string>, depth = 0, out: { node: ContentNode; depth: number }[] = []) {
  for (const n of nodes) {
    out.push({ node: n, depth })
    if (n.children.length && open.has(keyOf(n.path))) flatten(n.children, open, depth + 1, out)
  }
  return out
}

function siblingsOf(nodes: ContentNode[], path: number[]): ContentNode[] {
  let list = nodes
  for (const i of path.slice(0, -1)) list = list[i]?.children ?? []
  return list
}

/**
 * Content changes are server-side versions, so they are undone by switching back to the version
 * before them. Each entry remembers the version a change produced (`after`) and the one before it;
 * Undo is only offered while the open document is still that `after` version.
 */
interface ContentUndo {
  after: string
  before: FileOut
  label: string
}
const MAX_UNDO = 20
let undoStack: ContentUndo[] = []
const undoListeners = new Set<() => void>()
function setUndoStack(next: ContentUndo[]) {
  undoStack = next.slice(-MAX_UNDO)
  undoListeners.forEach((l) => l())
}
function useUndoTop(fileId: string | null): ContentUndo | null {
  const [, force] = useState(0)
  useEffect(() => {
    const l = () => force((n) => n + 1)
    undoListeners.add(l)
    return () => void undoListeners.delete(l)
  }, [])
  const top = undoStack[undoStack.length - 1]
  return top && fileId && top.after === fileId ? top : null
}
async function undoLast(): Promise<void> {
  const top = undoStack[undoStack.length - 1]
  if (!top || top.after !== useViewer.getState().fileId) return
  setUndoStack(undoStack.slice(0, -1))
  await restore(top.before)
}

export default function ContentPanel() {
  const t = useT()
  const fileId = useViewer((s) => s.fileId)
  const undoTop = useUndoTop(fileId)
  const password = useViewer((s) => s.password)
  const currentPage = useViewer((s) => s.currentPage)
  const pageCount = useViewer((s) => s.info?.page_count ?? 0)
  const busy = useViewer((s) => s.serverBusy)
  const sel = useViewer((s) => (s.contentSel && s.contentSel.fileId === s.fileId ? s.contentSel : null))
  const [page, setPage] = useState(currentPage)
  const [follow, setFollow] = useState(true)
  const [tree, setTree] = useState<TreeState | null>(null)
  const [open, setOpen] = useState<Set<string>>(new Set())
  const [menu, setMenu] = useState<{ node: ContentNode; x: number; y: number } | null>(null)
  const [focusKey, setFocusKey] = useState<string | null>(null)
  const [reload, setReload] = useState(0)
  const listRef = useRef<HTMLDivElement>(null)

  // follow the page being read unless the user picked another one
  if (follow && currentPage !== page && currentPage >= 1) setPage(currentPage)

  const key = `${fileId}:${page}:${reload}`
  useEffect(() => {
    if (!fileId || page < 1) return
    let live = true
    getContentTree(fileId, page, password)
      .then((r) => {
        if (!live) return
        setTree({ key, status: 'ready', nodes: r.nodes, operators: r.operators, error: null })
        // top-level groups start open so the objects are one click away
        setOpen((prev) => (prev.size ? prev : new Set(r.nodes.filter((n) => n.children.length && n.kind !== 'marked').map((n) => keyOf(n.path)))))
      })
      .catch((e: unknown) => live && setTree({ key, status: 'error', nodes: [], operators: 0, error: errorText(e) }))
    return () => {
      live = false
    }
  }, [fileId, page, password, key])

  useEffect(() => () => useViewer.getState().setContentHover(null), [])

  // while a new tree loads, the previous one of the same page stays visible
  const nodes = useMemo(() => (tree && tree.key.startsWith(`${fileId}:${page}:`) ? tree.nodes : []), [tree, fileId, page])
  const rows = useMemo(() => flatten(nodes, open), [nodes, open])

  const pick = useCallback(
    (n: ContentNode) => {
      const s = useViewer.getState()
      if (!s.fileId) return
      s.setContentSel({ fileId: s.fileId, page, path: n.path, kind: KIND_LABEL[n.kind].toLowerCase(), label: n.preview, bbox: n.bbox })
      setFocusKey(keyOf(n.path))
      if (n.bbox) s.scrollToPage(page, n.bbox)
    },
    [page],
  )

  const run = async (n: ContentNode, op: ContentOpKind, label: string) => {
    if (blockedByPendingEdits()) return
    const before: FileOut | undefined = useViewer.getState().info?.file
    const ops: ContentOp[] = [{ op, path: n.path }]
    const r = await runServerChange((fid, pw) => contentOps(fid, page, ops, pw), { label: t('viewer.contentPanel.updatingPageContent') as MessageKey, contentChanged: true })
    if (!r) return
    useViewer.getState().setContentSel(null)
    const applied = Number((r.data as { applied?: number }).applied ?? 1)
    if (!applied) return
    const after = useViewer.getState().fileId
    if (before && after) setUndoStack([...undoStack, { after, before, label }])
    useViewer.getState().notify('success', label, before ? { label: t('common.undo'), onClick: () => void undoLast() } : undefined)
  }

  const onMenuAction = (n: ContentNode, action: string) => {
    setMenu(null)
    const s = useViewer.getState()
    const asSel = { fileId: s.fileId ?? '', page, path: n.path, kind: KIND_LABEL[n.kind].toLowerCase(), label: n.preview, bbox: n.bbox }
    switch (action) {
      case 'delete':
        void run(n, 'delete', `${KIND_LABEL[n.kind]} deleted`)
        break
      case 'artifact':
        void run(n, 'mark-artifact', 'Marked as artifact (screen readers skip it)')
        break
      case 'forward':
        void run(n, 'move-down', 'Brought forward')
        break
      case 'backward':
        void run(n, 'move-up', 'Sent backward')
        break
      case 'copy':
        copyContentNode(asSel, false)
        break
      case 'cut':
        copyContentNode(asSel, true)
        break
      case 'paste':
        if (!blockedByPendingEdits()) void pasteContentNode(page)
        break
    }
  }

  const onKey = (e: React.KeyboardEvent, i: number) => {
    const row = rows[i]
    if (!row) return
    const n = row.node
    const k = keyOf(n.path)
    const focusRow = (j: number) => {
      const r = rows[Math.max(0, Math.min(rows.length - 1, j))]
      if (!r) return
      setFocusKey(keyOf(r.node.path))
      listRef.current?.querySelector<HTMLElement>(`[data-key="${keyOf(r.node.path)}"]`)?.focus()
    }
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      focusRow(i + 1)
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      focusRow(i - 1)
    } else if (e.key === 'Home') {
      e.preventDefault()
      focusRow(0)
    } else if (e.key === 'End') {
      e.preventDefault()
      focusRow(rows.length - 1)
    } else if (e.key === 'ArrowRight' && n.children.length) {
      e.preventDefault()
      if (!open.has(k)) setOpen(new Set([...open, k]))
      else focusRow(i + 1)
    } else if (e.key === 'ArrowLeft') {
      e.preventDefault()
      if (open.has(k)) {
        const next = new Set(open)
        next.delete(k)
        setOpen(next)
      } else if (n.path.length > 1) {
        const parent = keyOf(n.path.slice(0, -1))
        focusRow(rows.findIndex((r) => keyOf(r.node.path) === parent))
      }
    } else if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault()
      pick(n)
    } else if (e.key === 'Delete') {
      e.preventDefault()
      onMenuAction(n, 'delete')
    } else if (e.key === 'ContextMenu' || (e.shiftKey && e.key === 'F10')) {
      e.preventDefault()
      const r = (e.currentTarget as HTMLElement).getBoundingClientRect()
      setMenu({ node: n, x: r.left + 24, y: r.bottom })
    }
  }

  const clip = contentClipboard()
  const status: TreeState['status'] = tree && tree.key === key ? tree.status : 'loading'

  return (
    <div
      className="flex h-full min-h-0 flex-col text-xs"
      onKeyDown={(e) => {
        // Ctrl/Cmd+Z inside the panel undoes the last content change (a version switch)
        if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === 'z' && undoTop && !busy) {
          e.preventDefault()
          e.stopPropagation()
          void undoLast()
        }
      }}
    >
      <div className="flex items-center gap-1.5 border-b border-neutral-200 px-2 py-1.5 dark:border-neutral-800">
        <label className="flex items-center gap-1 text-neutral-500">
          {t('common.page')}
          <input
            type="number"
            min={1}
            max={Math.max(1, pageCount)}
            value={page}
            onChange={(e) => {
              const v = Math.floor(Number(e.target.value))
              if (v >= 1 && v <= pageCount) {
                setFollow(v === currentPage)
                setPage(v)
                setOpen(new Set())
              }
            }}
            className="h-6 w-14 rounded border border-neutral-300 bg-white px-1 text-xs dark:border-neutral-600 dark:bg-neutral-800"
            aria-label={t('viewer.contentPanel.pageWhoseContentIsListed')}
          />
        </label>
        {!follow && (
          <button type="button" className="text-brand-600 hover:underline dark:text-brand-300" onClick={() => setFollow(true)}>
            {t('viewer.contentPanel.follow')}
          </button>
        )}
        <span className="flex-1" />
        {status === 'ready' && tree && <span className="text-[10px] text-neutral-400">{t('viewer.contentPanel.operatorsOperators', { operators: tree.operators })}</span>}
        <button type="button" aria-label={t('common.reload')} title={t('common.reload')} onClick={() => setReload((n) => n + 1)} className="grid h-6 w-6 place-items-center rounded text-neutral-500 hover:bg-neutral-100 dark:hover:bg-neutral-800">
          <RefreshCw size={12} className={clsx(status === 'loading' && 'animate-spin')} />
        </button>
      </div>
      {clip && (
        <div className="flex items-center gap-1.5 border-b border-neutral-200 bg-brand-50 px-2 py-1 text-[11px] text-brand-800 dark:border-neutral-800 dark:bg-brand-950/40 dark:text-brand-200">
          <ClipboardPaste size={12} />
          <span className="min-w-0 flex-1 truncate">
            {clip.cut ? t('viewer.contentPanel.cut') : t('common.copied')}{t('viewer.contentPanel.kindFromPagePage', { kind: clip.kind, page: clip.page })}
          </span>
          <button type="button" className="font-medium underline disabled:opacity-50" disabled={!!busy} onClick={() => !blockedByPendingEdits() && void pasteContentNode(page)}>
            {t('viewer.contentPanel.pasteOnPagePage', { page })}
          </button>
        </div>
      )}
      <div
        ref={listRef}
        role="tree"
        aria-label={t('viewer.contentPanel.contentOfPagePage', { page })}
        aria-busy={status === 'loading'}
        className="min-h-0 flex-1 overflow-auto py-1"
        onPointerLeave={() => useViewer.getState().setContentHover(null)}
      >
        {status === 'loading' && !rows.length && (
          <div className="flex items-center gap-2 p-3 text-neutral-500">
            <Spinner className="h-3.5 w-3.5" /> {t('viewer.contentPanel.readingThePageContent')}
          </div>
        )}
        {status === 'error' && (
          <div role="alert" className="m-2 rounded-md bg-red-50 p-2 text-red-700 dark:bg-red-950/40 dark:text-red-300">
            {tree?.error ?? t('viewer.contentPanel.couldNotReadThePage')}
            <button type="button" className="ms-1 underline" onClick={() => setReload((n) => n + 1)}>
              {t('common.retry')}
            </button>
          </div>
        )}
        {status === 'ready' && !rows.length && <p className="p-3 text-neutral-500">{t('viewer.contentPanel.thisPageHasNoContent')}</p>}
        {rows.map(({ node: n, depth }, i) => {
          const k = keyOf(n.path)
          const isOpen = open.has(k)
          const selected = sel?.page === page && keyOf(sel.path) === k
          const tabbable = focusKey ? focusKey === k : i === 0
          return (
            <div
              key={k}
              data-key={k}
              role="treeitem"
              aria-level={depth + 1}
              aria-selected={selected}
              aria-expanded={n.children.length ? isOpen : undefined}
              tabIndex={tabbable ? 0 : -1}
              className={clsx(
                'group flex cursor-default items-center gap-1 rounded py-0.5 pe-1 outline-none focus-visible:ring-2 focus-visible:ring-brand-500',
                selected ? 'bg-brand-100 text-brand-800 dark:bg-brand-900/50 dark:text-brand-100' : 'hover:bg-neutral-100 dark:hover:bg-neutral-800',
                n.artifact && 'text-neutral-400',
              )}
              style={{ paddingInlineStart: 4 + depth * 12 }}
              onClick={() => pick(n)}
              onPointerEnter={() => useViewer.getState().setContentHover(n.bbox ? { page, rect: n.bbox } : null)}
              onFocus={() => {
                setFocusKey(k)
                useViewer.getState().setContentHover(n.bbox ? { page, rect: n.bbox } : null)
              }}
              onContextMenu={(e) => {
                e.preventDefault()
                setMenu({ node: n, x: e.clientX, y: e.clientY })
              }}
              onKeyDown={(e) => onKey(e, i)}
            >
              <button
                type="button"
                tabIndex={-1}
                aria-hidden
                className={clsx('grid h-4 w-4 shrink-0 place-items-center rounded text-neutral-400', !n.children.length && 'invisible')}
                onClick={(e) => {
                  e.stopPropagation()
                  const next = new Set(open)
                  if (isOpen) next.delete(k)
                  else next.add(k)
                  setOpen(next)
                }}
              >
                <ChevronRight size={12} className={clsx('transition-transform rtl:rotate-180', isOpen && 'rotate-90 rtl:rotate-90')} />
              </button>
              <span className="shrink-0 text-neutral-500">{KIND_ICON[n.kind]}</span>
              <span className="min-w-0 flex-1 truncate" title={n.preview}>
                {n.kind === 'marked' || n.kind === 'group' ? <span className="font-mono text-[11px]">{n.preview}</span> : n.preview}
              </span>
              {n.artifact && <span className="shrink-0 rounded bg-neutral-200 px-1 text-[9px] uppercase text-neutral-600 dark:bg-neutral-700 dark:text-neutral-300">{t('viewer.contentPanel.artifact')}</span>}
              <button
                type="button"
                tabIndex={-1}
                aria-label={t('viewer.contentPanel.actionsForValue', { value: KIND_LABEL[n.kind] })}
                className="grid h-5 w-5 shrink-0 place-items-center rounded text-neutral-500 opacity-0 hover:bg-neutral-200 group-hover:opacity-100 group-focus-visible:opacity-100 dark:hover:bg-neutral-700"
                onClick={(e) => {
                  e.stopPropagation()
                  const r = e.currentTarget.getBoundingClientRect()
                  setMenu({ node: n, x: r.left, y: r.bottom })
                }}
              >
                <Ellipsis size={12} />
              </button>
            </div>
          )
        })}
      </div>
      {undoTop && (
        <div className="flex items-center gap-1.5 border-t border-neutral-200 px-2 py-1 text-[11px] dark:border-neutral-800">
          <span className="min-w-0 flex-1 truncate text-neutral-500">{t('viewer.contentPanel.lastChangeLabel', { label: undoTop.label })}</span>
          <button type="button" className="rounded px-1.5 py-0.5 font-medium text-brand-700 hover:bg-brand-50 disabled:opacity-50 dark:text-brand-300 dark:hover:bg-brand-900/30" disabled={!!busy} onClick={() => void undoLast()} title={t('viewer.contentPanel.undoCtrlZ')}>
            {t('common.undo')}
          </button>
        </div>
      )}
      <p className="border-t border-neutral-200 px-2 py-1.5 text-[10px] leading-relaxed text-neutral-400 dark:border-neutral-800">{t('viewer.contentPanel.objectsAreListedInPaint')}</p>
      {menu && (
        <NodeMenu
          node={menu.node}
          x={menu.x}
          y={menu.y}
          canPaste={!!clip}
          siblings={siblingsOf(nodes, menu.node.path).length}
          onAction={(a) => onMenuAction(menu.node, a)}
          onClose={() => setMenu(null)}
        />
      )}
    </div>
  )
}

/** Switch the document back to the version before a content change ("Undo" in its toast). */
async function restore(prev: FileOut): Promise<void> {
  const result: ToolResult = { outputs: [{ ...prev, content_type: 'application/pdf' }], data: {}, warnings: [] }
  await runServerChange(() => Promise.resolve(result), { label: translate('viewer.contentPanel.undoing') as MessageKey, contentChanged: true, success: translate('viewer.contentPanel.changeUndone') })
}

function NodeMenu({ node, x, y, canPaste, siblings, onAction, onClose }: { node: ContentNode; x: number; y: number; canPaste: boolean; siblings: number; onAction: (a: string) => void; onClose: () => void }) {
  const t = useT()
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    ref.current?.querySelector<HTMLElement>('[role="menuitem"]:not([disabled])')?.focus()
    const onDown = (e: PointerEvent) => {
      if (!ref.current?.contains(e.target as Node)) onClose()
    }
    window.addEventListener('pointerdown', onDown, true)
    return () => window.removeEventListener('pointerdown', onDown, true)
  }, [onClose])
  const idx = node.path[node.path.length - 1]
  const items: { a: string; label: string; icon: React.ReactNode; disabled?: boolean; danger?: boolean }[] = [
    { a: 'forward', label: t('viewer.contentPanel.bringForward'), icon: <BringToFront size={13} />, disabled: idx >= siblings - 1 },
    { a: 'backward', label: t('viewer.contentPanel.sendBackward'), icon: <SendToBack size={13} />, disabled: idx === 0 },
    { a: 'artifact', label: t('viewer.contentPanel.markAsArtifact'), icon: <Tag size={13} />, disabled: node.artifact },
    { a: 'copy', label: t('common.copy'), icon: <Copy size={13} /> },
    { a: 'cut', label: t('viewer.contentPanel.cut'), icon: <Scissors size={13} /> },
    { a: 'paste', label: t('viewer.contentPanel.pasteHere'), icon: <ClipboardPaste size={13} />, disabled: !canPaste },
    { a: 'delete', label: t('common.delete'), icon: <Trash2 size={13} />, danger: true },
  ]
  const left = Math.min(x, window.innerWidth - 200)
  const top = Math.min(y, window.innerHeight - items.length * 30 - 16)
  return (
    <div
      ref={ref}
      role="menu"
      aria-label={t('viewer.contentPanel.valueActions', { value: KIND_LABEL[node.kind] })}
      className="v-fade-in fixed z-50 w-48 rounded-lg border border-neutral-200 bg-white p-1 text-xs shadow-xl dark:border-neutral-700 dark:bg-neutral-900"
      style={{ left, top }}
      onKeyDown={(e) => {
        if (e.key === 'Escape') {
          e.preventDefault()
          onClose()
          return
        }
        if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return
        e.preventDefault()
        const list = Array.from(e.currentTarget.querySelectorAll<HTMLElement>('[role="menuitem"]:not([disabled])'))
        const i = list.indexOf(document.activeElement as HTMLElement)
        list[(i + (e.key === 'ArrowDown' ? 1 : -1) + list.length) % list.length]?.focus()
      }}
    >
      {items.map((it) => (
        <button
          key={it.a}
          type="button"
          role="menuitem"
          disabled={it.disabled}
          onClick={() => onAction(it.a)}
          className={clsx('flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-start hover:bg-neutral-100 focus-visible:bg-neutral-100 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-40 dark:hover:bg-neutral-800 dark:focus-visible:bg-neutral-800', it.danger && 'text-red-600 dark:text-red-400')}
        >
          {it.icon}
          {it.label}
        </button>
      ))}
    </div>
  )
}
