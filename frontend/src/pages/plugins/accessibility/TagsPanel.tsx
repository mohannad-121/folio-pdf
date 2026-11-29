/**
 * Tags panel: the structure tree as an ARIA tree (arrow-key navigation, Alt+arrows to move),
 * drag-and-drop to move elements (before / after / inside), and an editor for the selected element
 * (type, alt text, actual text, language, expansion, title), unwrap, add child and mark as artifact.
 * Every edit is one /api/a11y/tags/edit call; ids refer to the file they were read from.
 */
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react'
import { DndContext, DragOverlay, PointerSensor, pointerWithin, useDraggable, useDroppable, useSensor, useSensors, type DragEndEvent, type DragMoveEvent } from '@dnd-kit/core'
import { ChevronDown, ChevronRight, ChevronsDownUp, ChevronsUpDown, EyeOff, GripVertical, ImageOff, IndentDecrease, IndentIncrease, Plus, Trash } from 'lucide-react'
import clsx from 'clsx'
import { Badge, Button, Dialog } from '../../../components/ui'
import { COMMON_TYPES, LANG_RE, TYPE_LABELS, findNode, indexOf, inputCls, labelCls, parentId, remapAfterMove, remapAfterUnwrap, roleColor, type TagNode } from './a11yApi'
import { useWorkspace } from './context'
import { Hint, Loading, NeedsTags, PanelHeading, ErrorNote } from './common'

type DropPos = 'before' | 'after' | 'inside'

interface Row {
  node: TagNode
  depth: number
  setSize: number
  pos: number
}

const STANDARD = new Set(COMMON_TYPES.concat(['DocumentFragment', 'Ruby', 'RB', 'RT', 'RP', 'Warichu', 'WT', 'WP', 'Sub', 'FENote', 'Artifact']))

function visibleRows(nodes: TagNode[], expanded: Set<string>, depth = 0, out: Row[] = []): Row[] {
  nodes.forEach((n, i) => {
    out.push({ node: n, depth, setSize: nodes.length, pos: i + 1 })
    if (n.children.length && expanded.has(n.id)) visibleRows(n.children, expanded, depth + 1, out)
  })
  return out
}

/** The tags/edit "move" op that puts `src` at `pos` relative to `target`, or null if impossible. */
function moveOp(src: string, target: string, pos: DropPos): MoveOp | null {
  if (src === target || target.startsWith(src + '.')) return null
  if (pos === 'inside') return { op: 'move', id: src, parent: target }
  const parent = parentId(target)
  let index = indexOf(target) + (pos === 'after' ? 1 : 0)
  if (parentId(src) === parent && indexOf(src) < indexOf(target)) index -= 1
  if (parentId(src) === parent && index === indexOf(src)) return null
  return { op: 'move', id: src, parent, index }
}

type MoveOp = { op: 'move'; id: string; parent: string; index?: number }

/** The previous element sibling of `n` (the tag Alt+Right nests it into), or null. */
function prevSibling(tree: TagNode[], n: TagNode): TagNode | null {
  const par = parentId(n.id)
  const sibs = par === 'root' ? tree : (findNode(tree, par)?.children ?? [])
  const i = sibs.findIndex((s) => s.id === n.id)
  return i > 0 ? sibs[i - 1] : null
}

export default function TagsPanel() {
  const ws = useWorkspace()
  const { tags, tagsError, selectedId } = ws
  const [expanded, setExpanded] = useState<Set<string> | null>(null)
  const [focusId, setFocusId] = useState<string | null>(null)
  const [drop, setDrop] = useState<{ id: string; pos: DropPos } | null>(null)
  const [dragging, setDragging] = useState<string | null>(null)
  const [filter, setFilter] = useState('')
  const rowRefs = useRef<Map<string, HTMLDivElement>>(new Map())
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 6 } }))

  useEffect(() => {
    if (!tags || expanded) return
    const init = new Set<string>()
    const walk = (ns: TagNode[], d: number) => {
      for (const n of ns) {
        if (d < 2 && n.children.length) {
          init.add(n.id)
          walk(n.children, d + 1)
        }
      }
    }
    walk(tags.tree, 0)
    setExpanded(init)
  }, [tags, expanded])

  // Reveal the selection (e.g. picked on the page) by expanding its ancestors.
  useEffect(() => {
    if (!selectedId) return
    setExpanded((cur) => {
      const next = new Set(cur ?? [])
      const parts = selectedId.split('.')
      let changed = false
      for (let i = 1; i < parts.length; i++) {
        const a = parts.slice(0, i).join('.')
        if (!next.has(a)) {
          next.add(a)
          changed = true
        }
      }
      return changed ? next : cur
    })
    setFocusId(selectedId)
  }, [selectedId])

  useEffect(() => {
    if (selectedId) rowRefs.current.get(selectedId)?.scrollIntoView({ block: 'nearest' })
  }, [selectedId, expanded])

  const filtered = useMemo(() => {
    const q = filter.trim().toLowerCase()
    if (!tags || !q) return null
    const keep = (ns: TagNode[]): TagNode[] =>
      ns.flatMap((n) => {
        const kids = keep(n.children)
        const hit = n.type.toLowerCase() === q || n.type.toLowerCase().startsWith(q) || (n.text ?? '').toLowerCase().includes(q) || (n.alt ?? '').toLowerCase().includes(q)
        return hit || kids.length ? [{ ...n, children: kids }] : []
      })
    return keep(tags.tree)
  }, [tags, filter])

  if (tagsError) return <ErrorNote>{tagsError}</ErrorNote>
  if (!tags || !expanded) return <Loading label="Reading tags…" />
  if (!tags.tagged || tags.tree.length === 0) return <NeedsTags what="the tags editor" />

  const tree = filtered ?? tags.tree
  const exp = filtered ? new Set(flatIds(filtered)) : expanded
  const rows = visibleRows(tree, exp)
  const focus = rows.some((r) => r.node.id === focusId) ? focusId : (rows[0]?.node.id ?? null)

  const toggle = (id: string, open?: boolean) =>
    setExpanded((cur) => {
      const next = new Set(cur ?? [])
      if (open ?? !next.has(id)) next.add(id)
      else next.delete(id)
      return next
    })

  const moveFocus = (id: string | undefined) => {
    if (!id) return
    setFocusId(id)
    rowRefs.current.get(id)?.focus()
  }

  /**
   * Run a move and carry the UI state over to the new path ids: the expanded set, the keyboard
   * focus and the selection (the workspace re-verifies the selection against the re-read tree).
   */
  const runMove = async (op: MoveOp, label: string, expandParent = false) => {
    const map = remapAfterMove(op.id, op.parent, op.index, tags.tree)
    const sel = selectedId
    const ok = await ws.apply('/api/a11y/tags/edit', { ops: [op] }, label)
    if (!ok) return
    setExpanded((cur) => {
      const next = new Set([...(cur ?? [])].map(map))
      if (expandParent && op.parent !== 'root') next.add(map(op.parent))
      return next
    })
    setFocusId(map(op.id))
    if (sel) ws.reselect(map(sel))
  }

  const siblingMove = (n: TagNode, dir: -1 | 1) => {
    const par = parentId(n.id)
    const sibs = par === 'root' ? tags.tree : (findNode(tags.tree, par)?.children ?? [])
    const i = sibs.findIndex((s) => s.id === n.id)
    const other = sibs[i + dir]
    if (!other) return
    const op = moveOp(n.id, other.id, dir < 0 ? 'before' : 'after')
    if (op) void runMove(op, `Move ${n.type} ${dir < 0 ? 'up' : 'down'}`)
  }
  /** Alt+Right: nest into the previous sibling (as its last child). */
  const indent = (n: TagNode) => {
    const prev = prevSibling(tags.tree, n)
    if (prev) void runMove({ op: 'move', id: n.id, parent: prev.id }, `Nest ${n.type} in ${prev.type}`, true)
  }
  /** Alt+Left: move out of the parent, placing the tag right after it. */
  const outdent = (n: TagNode) => {
    const par = parentId(n.id)
    if (par === 'root') return
    const op = moveOp(n.id, par, 'after')
    if (op) void runMove(op, `Move ${n.type} out of ${findNode(tags.tree, par)?.type ?? 'parent'}`)
  }
  const unwrap = async (n: TagNode) => {
    const map = remapAfterUnwrap(n.id, tags.tree)
    ws.select(null)
    const ok = await ws.apply('/api/a11y/tags/edit', { ops: [{ op: 'delete', id: n.id }] }, `Unwrap ${n.type} tag`)
    if (!ok) return
    setExpanded((cur) => new Set([...(cur ?? [])].map(map).filter((x): x is string => !!x)))
    setFocusId(parentId(n.id) === 'root' ? null : parentId(n.id))
  }
  const canMove = !filtered && !ws.busy

  const onKey = (e: KeyboardEvent, r: Row, i: number) => {
    const n = r.node
    const open = exp.has(n.id)
    switch (e.key) {
      case 'ArrowDown':
        if (e.altKey) {
          if (canMove) siblingMove(n, 1)
        } else moveFocus(rows[i + 1]?.node.id)
        break
      case 'ArrowUp':
        if (e.altKey) {
          if (canMove) siblingMove(n, -1)
        } else moveFocus(rows[i - 1]?.node.id)
        break
      case 'ArrowRight':
        if (e.altKey) {
          if (canMove) indent(n)
        } else if (n.children.length && !open && !filtered) toggle(n.id, true)
        else if (n.children.length) moveFocus(n.children[0].id)
        break
      case 'ArrowLeft':
        if (e.altKey) {
          if (canMove) outdent(n)
        } else if (n.children.length && open && !filtered) toggle(n.id, false)
        else if (n.id.includes('.')) moveFocus(parentId(n.id))
        break
      case 'Home':
        moveFocus(rows[0]?.node.id)
        break
      case 'End':
        moveFocus(rows[rows.length - 1]?.node.id)
        break
      case 'Enter':
      case ' ':
        ws.select(n.id === selectedId ? null : n.id)
        break
      default:
        return
    }
    e.preventDefault()
  }

  const pointerY = (e: DragMoveEvent | DragEndEvent) => {
    const ae = e.activatorEvent as PointerEvent | MouseEvent
    return ('clientY' in ae ? ae.clientY : 0) + e.delta.y
  }
  const posFor = (e: DragMoveEvent | DragEndEvent): { id: string; pos: DropPos } | null => {
    if (!e.over) return null
    const rect = e.over.rect
    const y = pointerY(e)
    const f = (y - rect.top) / Math.max(1, rect.height)
    return { id: String(e.over.id), pos: f < 0.28 ? 'before' : f > 0.72 ? 'after' : 'inside' }
  }
  const onDragEnd = (e: DragEndEvent) => {
    const target = posFor(e)
    setDrop(null)
    setDragging(null)
    if (!target) return
    const src = String(e.active.id)
    const op = moveOp(src, target.id, target.pos)
    if (!op) return
    const n = findNode(tags.tree, src)
    void runMove(op, `Move ${n?.type ?? 'tag'}`, target.pos === 'inside')
  }

  const selected = selectedId ? findNode(tags.tree, selectedId) : null

  return (
    <div className="space-y-3">
      <PanelHeading title="Tags">
        <div className="flex gap-1">
          <Button
            size="xs"
            variant="ghost"
            aria-label="Expand all"
            onClick={() => setExpanded(new Set(flatIds(tags.tree)))}
            leftIcon={<ChevronsUpDown />}
          >
            Expand
          </Button>
          <Button size="xs" variant="ghost" aria-label="Collapse all" onClick={() => setExpanded(new Set())} leftIcon={<ChevronsDownUp />}>
            Collapse
          </Button>
        </div>
      </PanelHeading>
      <div className="flex flex-wrap gap-1 text-[11px] text-muted">
        {Object.entries(tags.element_counts)
          .sort((a, b) => b[1] - a[1])
          .slice(0, 8)
          .map(([t, c]) => (
            <span key={t} className="rounded bg-surface-2 px-1.5 py-0.5">
              {t} {c}
            </span>
          ))}
        {tags.untagged_total > 0 && <Badge tone="warning">{tags.untagged_total} untagged items</Badge>}
      </div>
      <input
        type="search"
        className={inputCls}
        placeholder="Filter by type or text (e.g. Figure, H2, revenue)"
        aria-label="Filter tags"
        value={filter}
        onChange={(e) => setFilter(e.target.value)}
      />
      <DndContext
        sensors={sensors}
        collisionDetection={pointerWithin}
        onDragStart={(e) => setDragging(String(e.active.id))}
        onDragMove={(e) => setDrop(posFor(e))}
        onDragCancel={() => {
          setDrop(null)
          setDragging(null)
        }}
        onDragEnd={onDragEnd}
      >
        <div
          role="tree"
          aria-label="Tag tree"
          aria-describedby="a11y-tree-help"
          className="max-h-[46vh] overflow-auto rounded-xl border border-border py-1 text-sm lg:max-h-[42vh]"
        >
          {rows.length === 0 && <p className="px-3 py-4 text-center text-xs text-muted">No tags match the filter.</p>}
          {rows.map((r, i) => (
            <TreeRow
              key={r.node.id}
              row={r}
              expanded={exp.has(r.node.id)}
              selected={r.node.id === selectedId}
              focusable={r.node.id === focus}
              disabled={ws.busy || !!filtered}
              dropPos={drop && drop.id === r.node.id && dragging !== r.node.id ? drop.pos : null}
              onToggle={() => toggle(r.node.id)}
              onSelect={() => {
                setFocusId(r.node.id)
                ws.select(r.node.id === selectedId ? null : r.node.id)
              }}
              onKeyDown={(e) => onKey(e, r, i)}
              refFn={(el) => {
                if (el) rowRefs.current.set(r.node.id, el)
                else rowRefs.current.delete(r.node.id)
              }}
            />
          ))}
        </div>
        <DragOverlay dropAnimation={null}>
          {dragging && (
            <span className="inline-flex items-center gap-1 rounded-md border border-border bg-surface px-2 py-1 text-xs shadow-lg">
              <GripVertical size={12} aria-hidden="true" /> {findNode(tags.tree, dragging)?.type ?? 'Tag'}
            </span>
          )}
        </DragOverlay>
      </DndContext>
      <p id="a11y-tree-help" className="text-[11px] text-muted">
        Arrow keys move through the tree, Enter selects. Alt+↑/↓ moves the tag among its siblings, Alt+→ nests it in the tag above, Alt+← moves it out of its parent. Drag a tag onto the top or bottom edge of another to place it before or after, or onto its middle to nest it.
      </p>
      {selected ? <TagEditor
          key={`${ws.fileId}:${selected.id}`}
          node={selected}
          onMove={(d) => siblingMove(selected, d)}
          onIndent={prevSibling(tags.tree, selected) ? () => indent(selected) : null}
          onOutdent={selected.id.includes('.') ? () => outdent(selected) : null}
          onUnwrap={() => void unwrap(selected)}
        /> : <Hint>Select a tag (here or on the page) to edit it.</Hint>}
    </div>
  )
}

function flatIds(ns: TagNode[], out: string[] = []): string[] {
  for (const n of ns) {
    if (n.children.length) out.push(n.id)
    flatIds(n.children, out)
  }
  return out
}

interface TreeRowProps {
  row: Row
  expanded: boolean
  selected: boolean
  focusable: boolean
  disabled: boolean
  dropPos: DropPos | null
  onToggle: () => void
  onSelect: () => void
  onKeyDown: (e: KeyboardEvent) => void
  refFn: (el: HTMLDivElement | null) => void
}

function TreeRow({ row, expanded, selected, focusable, disabled, dropPos, onToggle, onSelect, onKeyDown, refFn }: TreeRowProps) {
  const n = row.node
  const drag = useDraggable({ id: n.id, disabled })
  const dropTarget = useDroppable({ id: n.id, disabled })
  const color = roleColor(n.role)
  const missingAlt = n.role === 'Figure' && !n.alt && !n.actual_text
  const label = `${TYPE_LABELS[n.role] ?? n.type}${n.type !== n.role ? ` (${n.type})` : ''}${n.text ? `: ${n.text.slice(0, 60)}` : ''}${missingAlt ? ', missing alt text' : ''}`
  return (
    <div
      ref={(el) => {
        dropTarget.setNodeRef(el)
        drag.setNodeRef(el)
        refFn(el)
      }}
      role="treeitem"
      aria-level={row.depth + 1}
      aria-setsize={row.setSize}
      aria-posinset={row.pos}
      aria-expanded={n.children.length ? expanded : undefined}
      aria-selected={selected}
      aria-label={label}
      tabIndex={focusable ? 0 : -1}
      onKeyDown={onKeyDown}
      onClick={onSelect}
      className={clsx(
        'relative flex cursor-pointer items-center gap-1 py-1 pr-2 outline-none transition-colors',
        'focus-visible:bg-surface-2 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-brand-500',
        selected ? 'bg-[color-mix(in_oklab,var(--accent)_13%,transparent)]' : 'hover:bg-surface-2',
        drag.isDragging && 'opacity-40',
        dropPos === 'inside' && 'ring-2 ring-inset ring-brand-500',
      )}
      style={{ paddingLeft: 4 + row.depth * 14 }}
    >
      {dropPos === 'before' && <span className="pointer-events-none absolute inset-x-1 top-0 h-0.5 rounded bg-brand-500" aria-hidden="true" />}
      {dropPos === 'after' && <span className="pointer-events-none absolute inset-x-1 bottom-0 h-0.5 rounded bg-brand-500" aria-hidden="true" />}
      <span
        {...drag.listeners}
        {...drag.attributes}
        role="presentation"
        tabIndex={-1}
        aria-hidden="true"
        className={clsx('shrink-0 text-muted', disabled ? 'opacity-30' : 'cursor-grab active:cursor-grabbing')}
        onClick={(e) => e.stopPropagation()}
      >
        <GripVertical size={13} />
      </span>
      <span
        aria-hidden="true"
        onClick={(e) => {
          e.stopPropagation()
          if (n.children.length) onToggle()
        }}
        className="grid size-4 shrink-0 place-items-center text-muted"
      >
        {n.children.length > 0 && (expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />)}
      </span>
      <span className="shrink-0 rounded px-1 font-mono text-[11px] font-semibold text-white" style={{ background: color }} aria-hidden="true">
        {n.type}
      </span>
      <span className="min-w-0 flex-1 truncate text-xs text-muted" aria-hidden="true">
        {n.alt ? <span className="italic">alt: {n.alt}</span> : n.text || (n.title ?? '')}
      </span>
      {missingAlt && <ImageOff size={13} className="shrink-0 text-amber-600 dark:text-amber-400" aria-hidden="true" />}
      {n.page != null && (
        <span className="shrink-0 text-[10px] text-muted tabular" aria-hidden="true">
          p{n.page}
        </span>
      )}
    </div>
  )
}

interface TagEditorProps {
  node: TagNode
  onMove: (dir: -1 | 1) => void
  onIndent: (() => void) | null
  onOutdent: (() => void) | null
  onUnwrap: () => void
}

function TagEditor({ node, onMove, onIndent, onOutdent, onUnwrap }: TagEditorProps) {
  const ws = useWorkspace()
  const roleMap = ws.tags?.role_map ?? {}
  const [type, setType] = useState(node.type)
  const [role, setRole] = useState(roleMap[node.type] ?? 'P')
  const [alt, setAlt] = useState(node.alt ?? '')
  const [actual, setActual] = useState(node.actual_text ?? '')
  const [lang, setLang] = useState(node.lang ?? '')
  const [expansion, setExpansion] = useState(node.expansion ?? '')
  const [title, setTitle] = useState(node.title ?? '')
  const [childType, setChildType] = useState('P')
  const [confirm, setConfirm] = useState(false)

  const t = type.trim()
  const custom = t !== '' && !STANDARD.has(t) && !(t in roleMap)
  const typeOk = /^[A-Za-z][A-Za-z0-9_.:-]{0,63}$/.test(t)
  const langOk = !lang.trim() || LANG_RE.test(lang.trim())

  const ops: Record<string, unknown>[] = []
  if (typeOk && t !== node.type) ops.push(custom ? { op: 'rename', id: node.id, type: t, role } : { op: 'retype', id: node.id, type: t })
  const same = (a: string, b: string | null) => a.trim() === (b ?? '').trim()
  if (!same(alt, node.alt)) ops.push({ op: 'set-alt', id: node.id, alt: alt.trim() })
  if (!same(actual, node.actual_text)) ops.push({ op: 'set-actual-text', id: node.id, actual_text: actual.trim() })
  if (!same(lang, node.lang) && langOk) ops.push({ op: 'set-lang', id: node.id, lang: lang.trim() })
  if (!same(expansion, node.expansion)) ops.push({ op: 'set-expansion', id: node.id, expansion: expansion.trim() })
  if (!same(title, node.title)) ops.push({ op: 'set-title', id: node.id, title: title.trim() })

  const save = () => {
    if (!ops.length) return
    void ws.apply('/api/a11y/tags/edit', { ops }, `Edit ${node.type} tag`)
  }
  const isFigure = node.role === 'Figure' || node.role === 'Formula'
  const f = (id: string) => `tag-${id}`

  return (
    <section aria-label={`Edit ${node.type} tag`} className="rounded-xl border border-border p-3">
      <div className="mb-2 flex items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">
          {TYPE_LABELS[node.role] ?? node.type} <span className="font-mono text-xs font-normal text-muted">#{node.id}</span>
        </h3>
        <div className="flex gap-1">
          <Button size="xs" variant="ghost" onClick={() => onMove(-1)} disabled={ws.busy} aria-label="Move up">
            ↑
          </Button>
          <Button size="xs" variant="ghost" onClick={() => onMove(1)} disabled={ws.busy} aria-label="Move down">
            ↓
          </Button>
          <Button size="xs" variant="ghost" onClick={() => onOutdent?.()} disabled={ws.busy || !onOutdent} aria-label="Move out of parent">
            <IndentDecrease />
          </Button>
          <Button size="xs" variant="ghost" onClick={() => onIndent?.()} disabled={ws.busy || !onIndent} aria-label="Nest in the tag above">
            <IndentIncrease />
          </Button>
        </div>
      </div>
      {node.text && <p className="mb-2 line-clamp-3 rounded-md bg-surface-2 px-2 py-1 text-xs text-muted">{node.text}</p>}
      <form
        className="grid gap-2"
        onSubmit={(e) => {
          e.preventDefault()
          save()
        }}
      >
        <div className="grid grid-cols-2 gap-2">
          <div className={custom ? '' : 'col-span-2'}>
            <label htmlFor={f('type')} className={labelCls}>
              Type
            </label>
            <input id={f('type')} list="a11y-types" className={clsx(inputCls, !typeOk && 'border-red-500')} value={type} onChange={(e) => setType(e.target.value)} aria-invalid={!typeOk} />
            <datalist id="a11y-types">
              {COMMON_TYPES.map((c) => (
                <option key={c} value={c}>
                  {TYPE_LABELS[c] ?? c}
                </option>
              ))}
            </datalist>
          </div>
          {custom && (
            <div>
              <label htmlFor={f('role')} className={labelCls}>
                Maps to (role)
              </label>
              <select id={f('role')} className={inputCls} value={role} onChange={(e) => setRole(e.target.value)}>
                {COMMON_TYPES.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </div>
          )}
        </div>
        <div>
          <label htmlFor={f('alt')} className={labelCls}>
            Alternate text {isFigure && <span className="text-amber-600 dark:text-amber-400">(required for figures)</span>}
          </label>
          <textarea id={f('alt')} rows={2} className={inputCls} value={alt} onChange={(e) => setAlt(e.target.value)} placeholder={isFigure ? 'Describe what the image shows' : 'Optional'} maxLength={2000} />
        </div>
        <div>
          <label htmlFor={f('actual')} className={labelCls}>
            Actual text
          </label>
          <input id={f('actual')} className={inputCls} value={actual} onChange={(e) => setActual(e.target.value)} placeholder="Replacement text read instead of the content" maxLength={2000} />
        </div>
        <div className="grid grid-cols-2 gap-2">
          <div>
            <label htmlFor={f('lang')} className={labelCls}>
              Language
            </label>
            <input id={f('lang')} className={clsx(inputCls, !langOk && 'border-red-500')} value={lang} onChange={(e) => setLang(e.target.value)} placeholder="inherit" aria-invalid={!langOk} maxLength={35} />
          </div>
          <div>
            <label htmlFor={f('exp')} className={labelCls}>
              Expansion
            </label>
            <input id={f('exp')} className={inputCls} value={expansion} onChange={(e) => setExpansion(e.target.value)} placeholder="For abbreviations" maxLength={500} />
          </div>
        </div>
        <div>
          <label htmlFor={f('title')} className={labelCls}>
            Title
          </label>
          <input id={f('title')} className={inputCls} value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Optional element title" maxLength={500} />
        </div>
        <div className="flex flex-wrap items-center justify-end gap-2">
          <Button type="submit" size="sm" disabled={!ops.length || ws.busy || !typeOk || !langOk}>
            Save {ops.length > 1 ? `${ops.length} changes` : 'changes'}
          </Button>
        </div>
      </form>
      <div className="mt-3 flex flex-wrap items-end gap-2 border-t border-border pt-3">
        <div className="min-w-0 flex-1">
          <label htmlFor={f('child')} className={labelCls}>
            Add child tag
          </label>
          <select id={f('child')} className={inputCls} value={childType} onChange={(e) => setChildType(e.target.value)}>
            {COMMON_TYPES.map((c) => (
              <option key={c} value={c}>
                {c}
                {TYPE_LABELS[c] ? ` – ${TYPE_LABELS[c]}` : ''}
              </option>
            ))}
          </select>
        </div>
        <Button
          size="sm"
          variant="secondary"
          leftIcon={<Plus />}
          disabled={ws.busy}
          onClick={() => void ws.apply('/api/a11y/tags/edit', { ops: [{ op: 'add-child', parent: node.id, type: childType }] }, `Add ${childType} tag`)}
        >
          Add
        </Button>
      </div>
      <div className="mt-3 flex flex-wrap gap-2">
        {node.bbox && node.page != null && (
          <Button
            size="sm"
            variant="secondary"
            leftIcon={<EyeOff />}
            disabled={ws.busy}
            onClick={() => void ws.apply('/api/a11y/artifacts', { mode: 'regions', regions: [{ page: node.page, rect: node.bbox }], artifact_type: 'layout' }, `Mark ${node.type} as artifact`)}
          >
            Mark as artifact
          </Button>
        )}
        <Button size="sm" variant="danger" leftIcon={<Trash />} disabled={ws.busy} onClick={() => setConfirm(true)}>
          Unwrap tag
        </Button>
      </div>
      <Dialog open={confirm} onClose={() => setConfirm(false)} title={`Unwrap the ${node.type} tag?`} description="The tag is removed; its children and content move up to its parent and stay tagged." size="sm">
        <div className="flex justify-end gap-2">
          <Button variant="secondary" size="sm" onClick={() => setConfirm(false)}>
            Cancel
          </Button>
          <Button
            variant="danger"
            size="sm"
            onClick={() => {
              setConfirm(false)
              onUnwrap()
            }}
          >
            Unwrap
          </Button>
        </div>
      </Dialog>
    </section>
  )
}
