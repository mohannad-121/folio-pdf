import type { Modifier, UniqueIdentifier } from '@dnd-kit/core'

/** Keep a dragged item on its row (tab strip). Same as @dnd-kit/modifiers, without the extra dependency. */
export const restrictToHorizontalAxis: Modifier = ({ transform }) => ({ ...transform, y: 0 })

/** Keep a dragged item in its column (bookmark list). */
export const restrictToVerticalAxis: Modifier = ({ transform }) => ({ ...transform, x: 0 })

/**
 * Tree lists (layers panel): the row follows the pointer vertically, and sideways only a little,
 * enough to show the indent it will land at (the horizontal offset picks the nesting depth).
 */
export function limitHorizontal(max: number): Modifier {
  return ({ transform }) => ({ ...transform, x: Math.max(-max, Math.min(max, transform.x)) })
}

// ---- sortable tree helpers ---------------------------------------------------------------------------

export interface TreeNode<T = unknown> {
  id: string
  data: T
  children: TreeNode<T>[]
}

export interface FlatNode<T = unknown> {
  id: string
  parentId: string | null
  depth: number
  /** Position among its siblings. */
  index: number
  node: TreeNode<T>
}

export function flattenTree<T>(nodes: TreeNode<T>[], parentId: string | null = null, depth = 0, out: FlatNode<T>[] = []): FlatNode<T>[] {
  nodes.forEach((n, index) => {
    out.push({ id: n.id, parentId, depth, index, node: n })
    flattenTree(n.children, n.id, depth + 1, out)
  })
  return out
}

/** Rebuild a tree from flat items in display order (each attached to its `parentId`). */
export function buildTree<T>(flat: { id: string; parentId: string | null; node: TreeNode<T> }[]): TreeNode<T>[] {
  const roots: TreeNode<T>[] = []
  const byId = new Map<string, TreeNode<T>>()
  for (const f of flat) byId.set(f.id, { id: f.id, data: f.node.data, children: [] })
  for (const f of flat) {
    const copy = byId.get(f.id)!
    const parent = f.parentId ? byId.get(f.parentId) : undefined
    if (parent) parent.children.push(copy)
    else roots.push(copy)
  }
  return roots
}

/** Ids of every descendant of `id`. */
export function descendantsOf<T>(flat: FlatNode<T>[], id: string): Set<string> {
  const out = new Set<string>()
  for (const f of flat) if (f.parentId && (f.parentId === id || out.has(f.parentId))) out.add(f.id)
  return out
}

function move<X>(arr: X[], from: number, to: number): X[] {
  const next = arr.slice()
  const [item] = next.splice(from, 1)
  next.splice(to, 0, item)
  return next
}

/**
 * Where a dragged row lands: the depth comes from the horizontal drag offset (one `indent` per
 * level), limited by its new neighbours (at most one level below the row above it, at least the
 * level of the row below it); the parent follows from the depth. `items` must not contain the
 * dragged row's descendants (they travel with it).
 */
export function getProjection<T>(items: FlatNode<T>[], activeId: UniqueIdentifier, overId: UniqueIdentifier, offsetX: number, indent: number, canHaveChildren: (n: FlatNode<T>) => boolean = () => true): { depth: number; parentId: string | null } {
  const overIndex = items.findIndex((i) => i.id === overId)
  const activeIndex = items.findIndex((i) => i.id === activeId)
  if (overIndex < 0 || activeIndex < 0) return { depth: 0, parentId: null }
  const active = items[activeIndex]
  const moved = move(items, activeIndex, overIndex)
  const prev = moved[overIndex - 1]
  const next = moved[overIndex + 1]
  const projected = active.depth + Math.round(offsetX / indent)
  const maxDepth = prev ? prev.depth + (canHaveChildren(prev) ? 1 : 0) : 0
  const minDepth = next ? next.depth : 0
  const depth = Math.max(minDepth, Math.min(maxDepth, projected))
  if (depth === 0 || !prev) return { depth: 0, parentId: null }
  if (depth === prev.depth) return { depth, parentId: prev.parentId }
  if (depth > prev.depth) return { depth, parentId: prev.id }
  const ancestor = moved
    .slice(0, overIndex)
    .reverse()
    .find((i) => i.depth === depth)
  return { depth, parentId: ancestor?.parentId ?? null }
}

/** Apply a drop: move `activeId` to `overId`'s slot with the projected depth / parent. */
export function dropInTree<T>(tree: TreeNode<T>[], activeId: string, overId: string, projection: { depth: number; parentId: string | null }): TreeNode<T>[] {
  const flat = flattenTree(tree)
  const activeIndex = flat.findIndex((f) => f.id === activeId)
  const overIndex = flat.findIndex((f) => f.id === overId)
  if (activeIndex < 0 || overIndex < 0) return tree
  flat[activeIndex] = { ...flat[activeIndex], depth: projection.depth, parentId: projection.parentId }
  return buildTree(move(flat, activeIndex, overIndex))
}

/** Remove a node (with its subtree) from the tree; returns the new tree and the removed node. */
export function detachNode<T>(tree: TreeNode<T>[], id: string): [TreeNode<T>[], TreeNode<T> | null] {
  let found: TreeNode<T> | null = null
  const walk = (nodes: TreeNode<T>[]): TreeNode<T>[] =>
    nodes.flatMap((n) => {
      if (n.id === id) {
        found = n
        return []
      }
      return [{ ...n, children: walk(n.children) }]
    })
  const next = walk(tree)
  return [next, found]
}

/** Insert `node` into `parentId`'s children (or the root) at `index` (default: the end). */
export function insertNode<T>(tree: TreeNode<T>[], parentId: string | null, node: TreeNode<T>, index?: number): TreeNode<T>[] {
  if (parentId === null) {
    const next = tree.slice()
    next.splice(index ?? next.length, 0, node)
    return next
  }
  return tree.map((n) => {
    if (n.id === parentId) {
      const children = n.children.slice()
      children.splice(index ?? children.length, 0, node)
      return { ...n, children }
    }
    return { ...n, children: insertNode(n.children, parentId, node, index) }
  })
}

/** Swap a node with its previous (-1) or next (+1) sibling, at any depth. */
export function moveAmongSiblings<T>(tree: TreeNode<T>[], id: string, delta: -1 | 1): TreeNode<T>[] | null {
  const i = tree.findIndex((n) => n.id === id)
  if (i >= 0) {
    const j = i + delta
    if (j < 0 || j >= tree.length) return null
    return move(tree, i, j)
  }
  let changed = false
  const next = tree.map((n) => {
    if (changed) return n
    const sub = moveAmongSiblings(n.children, id, delta)
    if (sub) {
      changed = true
      return { ...n, children: sub }
    }
    return n
  })
  return changed ? next : null
}
