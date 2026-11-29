/**
 * Layers panel (optional content groups) backed by /api/layers. The eye toggles are instant and
 * view-only (pdf.js optional content config, used by the pages, thumbnails, presentation, organize
 * grid and "Print layers as shown"); "Save visibility as default" writes them into the PDF.
 *
 * The panel is the PDF's /Order tree: layers can nest under layers, and labelled groups hold
 * layers. Drag a row up / down to reorder it and sideways to change its nesting (into or out of a
 * group); the row menu does the same from the keyboard (Move up / down at any depth, Move into
 * group, Move out of group). Rename, lock, properties (name, intent, default state, visibility,
 * print and export usage), new layer, new group, import as layer, merge, delete and flatten each
 * save a new version (docSwap.ts).
 */
import clsx from 'clsx'
import { DndContext, KeyboardSensor, PointerSensor, closestCenter, useSensor, useSensors, type DragEndEvent, type DragMoveEvent, type DragOverEvent, type DragStartEvent } from '@dnd-kit/core'
import { SortableContext, sortableKeyboardCoordinates, useSortable, verticalListSortingStrategy } from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'
import { ArrowDown, ArrowUp, CornerLeftUp, Ellipsis, Eye, EyeOff, FileUp, Folder, FolderInput, FolderPlus, GripVertical, Layers as LayersIcon, Lock, LockOpen, Merge, Pencil, Plus, Save, SlidersHorizontal, Stamp, Trash2, Undo2, Ungroup } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { getJson, runTool, uploadFiles, type ToolResult } from '../../lib/api'
import { useT, translate } from '../../lib/i18n'
import { blockedByPendingEdits, errorText, runServerChange, translateXref } from '../docSwap'
import { docStore, useViewer } from '../store'
import { descendantsOf, detachNode, dropInTree, flattenTree, getProjection, insertNode, limitHorizontal, moveAmongSiblings, type FlatNode, type TreeNode } from './dndModifiers'
import { PopoverButton } from './Popover'
import { BusyBar, DirtyNotice, InlineEdit, PanelEmpty, PanelError, PanelLoading, PanelTitle, useConfirm } from './panelUi'
import { iconBtn, menuRow, smallBtn } from './panelStyles'
import { Dialog, Field, btnCls, btnPrimaryCls, inputCls } from './ui'

type Usage = 'on' | 'off' | 'inherit'

interface LayerInfo {
  xref: number
  name: string
  on: boolean
  locked: boolean
  intent: string
  pages: number[]
  print?: Usage
  view?: Usage
  export?: Usage
}
interface OrderNode {
  xref: number | null
  name: string
  children: OrderNode[]
}
interface LayersData {
  has_layers: boolean
  layers: LayerInfo[]
  order: OrderNode[]
}
/** A row of the tree: a layer (xref) or a labelled group (xref null). */
interface NodeData {
  xref: number | null
  name: string
}
type Node = TreeNode<NodeData>
type Flat = FlatNode<NodeData>

const ocId = (xref: number) => `${xref}R`
const INDENT = 14

/** The /Order tree as panel nodes; layers missing from /Order are appended at the top level. */
function treeOf(data: LayersData): Node[] {
  const byXref = new Map(data.layers.map((l) => [l.xref, l]))
  const seen = new Set<number>()
  let g = 0
  const walk = (nodes: OrderNode[]): Node[] =>
    nodes.flatMap((n): Node[] => {
      if (n.xref != null) {
        const l = byXref.get(n.xref)
        if (!l || seen.has(l.xref)) return []
        seen.add(l.xref)
        return [{ id: `l${l.xref}`, data: { xref: l.xref, name: l.name }, children: walk(n.children) }]
      }
      return [{ id: `g${g++}`, data: { xref: null, name: n.name }, children: walk(n.children) }]
    })
  const tree = walk(data.order ?? [])
  for (const l of data.layers) if (!seen.has(l.xref)) tree.push({ id: `l${l.xref}`, data: { xref: l.xref, name: l.name }, children: [] })
  return tree
}

/** The tree as POST /api/layers/reorder input (layer nodes by xref, groups by label). */
function orderOf(tree: Node[], tx: (x: number) => number): unknown[] {
  return tree.map((n) => (n.data.xref != null ? { xref: tx(n.data.xref), children: orderOf(n.children, tx) } : { label: n.data.name || translate('viewer.layersPanel.group'), children: orderOf(n.children, tx) }))
}

/** The tree in the shape the list returns (for optimistic updates). */
function orderNodesOf(tree: Node[]): OrderNode[] {
  return tree.map((n) => ({ xref: n.data.xref, name: n.data.name, children: orderNodesOf(n.children) }))
}

type Body = Record<string, unknown>
/**
 * A queued layer request. `body` may be built from `tx`, which translates an xref captured from
 * version `version` (the one the panel's list came from) to the version the request actually runs
 * against: an earlier queued change may have renumbered the layers (see docSwap.translateXref).
 */
const post =
  (path: string, body: Body | ((tx: (xref: number) => number) => Body), version?: string | null) =>
  (fileId: string, password: string | undefined) => {
    const store = docStore(fileId)
    const tx = (x: number) => (store ? translateXref(store, x, version, fileId) : x)
    return runTool(`/api/layers/${path}`, { file_id: fileId, password, ...(typeof body === 'function' ? body(tx) : body) })
  }

export default function LayersPanel() {
  const t = useT()
  const fileId = useViewer((s) => s.fileId)
  const password = useViewer((s) => s.password)
  const overrides = useViewer((s) => s.layerVisibility)
  const currentPage = useViewer((s) => s.currentPage)
  const pageCount = useViewer((s) => s.info?.page_count ?? 0)
  const [data, setData] = useState<LayersData | null>(null)
  /** Version of the document `data` was read from (xrefs in it are numbered for that version). */
  const [dataVersion, setDataVersion] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [renaming, setRenaming] = useState<string | null>(null)
  const [adding, setAdding] = useState<'layer' | 'group' | null>(null)
  const [picked, setPicked] = useState<Set<number>>(new Set())
  const [importing, setImporting] = useState<{ fileId: string; name: string; isPdf: boolean } | null>(null)
  const [props, setProps] = useState<LayerInfo | null>(null)
  const importRef = useRef<HTMLInputElement>(null)
  const [confirmNode, ask] = useConfirm()

  const load = useCallback(() => {
    if (!fileId) return
    const q = password ? `?password=${encodeURIComponent(password)}` : ''
    getJson<ToolResult>(`/api/layers/${fileId}${q}`)
      .then((r) => {
        if (useViewer.getState().fileId !== fileId) return
        setError(null)
        setData(r.data as unknown as LayersData)
        setDataVersion(fileId)
      })
      .catch((e) => setError(errorText(e)))
  }, [fileId, password])
  useEffect(() => load(), [load])

  const tree = useMemo(() => (data ? treeOf(data) : []), [data])
  const flat = useMemo(() => flattenTree(tree), [tree])
  const byXref = useMemo(() => new Map((data?.layers ?? []).map((l) => [l.xref, l])), [data])
  const layers = useMemo(() => flat.filter((f) => f.node.data.xref != null).map((f) => byXref.get(f.node.data.xref!)!).filter(Boolean), [flat, byXref])
  const groups = useMemo(() => flat.filter((f) => f.node.data.xref == null), [flat])
  const isOn = (l: LayerInfo) => overrides[ocId(l.xref)] ?? l.on
  const changed = layers.filter((l) => overrides[ocId(l.xref)] !== undefined && overrides[ocId(l.xref)] !== l.on)
  const s = useViewer.getState()

  const toggle = (l: LayerInfo) => {
    if (l.locked) {
      s.notify('info', t('ly.lockedHint'))
      return
    }
    const next = !isOn(l)
    s.setLayerVisibility(ocId(l.xref), next === l.on ? null : next)
  }
  const setAll = (on: boolean) => {
    for (const l of layers) if (!l.locked) s.setLayerVisibility(ocId(l.xref), on === l.on ? null : on)
  }
  const visChanges = changed.map((l) => ({ xref: l.xref, on: isOn(l) }))
  const saveVisibility = () =>
    void runServerChange(post('visibility', (tx) => ({ changes: visChanges.map((c) => ({ xref: tx(c.xref), on: c.on })), apply_to: 'default' }), dataVersion), { label: 'ly.busy.visibility', success: t('ly.visibilitySaved') })

  /** Save a new /Order (drag, move up / down, into / out of a group, rename or ungroup a group). */
  const saveTree = (next: Node[]) => {
    setData((d) => d && { ...d, order: orderNodesOf(next) })
    void runServerChange(post('reorder', (tx) => ({ order: orderOf(next, tx) }), dataVersion), { label: 'ly.busy.reorder', rollback: load })
  }

  const rename = (l: LayerInfo, name: string) => {
    setRenaming(null)
    if (name === l.name) return
    setData((d) => d && { ...d, layers: d.layers.map((x) => (x.xref === l.xref ? { ...x, name } : x)), order: renameInTree(d.order, l.xref, name) })
    void runServerChange(post('rename', (tx) => ({ xref: tx(l.xref), name }), dataVersion), { label: 'ly.busy.rename', rollback: load })
  }
  const renameGroup = (id: string, name: string) => {
    setRenaming(null)
    const clean = name.trim()
    if (!clean) return
    const relabel = (nodes: Node[]): Node[] => nodes.map((n) => (n.id === id ? { ...n, data: { ...n.data, name: clean } } : { ...n, children: relabel(n.children) }))
    saveTree(relabel(tree))
  }
  const ungroup = (id: string) => {
    const f = flat.find((x) => x.id === id)
    if (!f) return
    const [without, node] = detachNode(tree, id)
    if (!node) return
    let next = without
    node.children.forEach((c, i) => (next = insertNode(next, f.parentId, c, f.index + i)))
    saveTree(next)
  }
  const lock = (l: LayerInfo) => void runServerChange(post('lock', (tx) => ({ xref: tx(l.xref), locked: !l.locked }), dataVersion), { label: 'ly.busy.lock', optimistic: () => setData((d) => d && { ...d, layers: d.layers.map((x) => (x.xref === l.xref ? { ...x, locked: !l.locked } : x)) }), rollback: load })
  const moveSibling = (id: string, delta: -1 | 1) => {
    const next = moveAmongSiblings(tree, id, delta)
    if (next) saveTree(next)
  }
  /** Move a row into a group (at its end), or out to its parent's level (target null). */
  const moveInto = (id: string, target: string | null) => {
    const f = flat.find((x) => x.id === id)
    if (!f) return
    const [without, node] = detachNode(tree, id)
    if (!node) return
    if (target === null) {
      const parent = flat.find((x) => x.id === f.parentId)
      saveTree(insertNode(without, parent?.parentId ?? null, node, parent ? parent.index + 1 : undefined))
    } else saveTree(insertNode(without, target, node))
  }
  const add = (name: string) => {
    setAdding(null)
    void runServerChange(post('create', { name, on: true }), { label: 'ly.busy.add', success: t('ly.added', { name }) })
  }
  const addGroup = (name: string) => {
    setAdding(null)
    const children = layers.filter((l) => picked.has(l.xref)).map((l) => l.xref)
    void runServerChange(post('group', (tx) => ({ name, children: children.map(tx) }), dataVersion), {
      label: 'viewer.layersPanel.creatingGroup',
      success: children.length ? t('viewer.layersPanel.groupNameCreatedWithLength', { name, length: children.length }) : t('viewer.layersPanel.groupNameCreated', { name }),
    }).then((r) => r && setPicked(new Set()))
  }
  const remove = async (l: LayerInfo) => {
    if (blockedByPendingEdits()) return
    const ok = await ask({ title: t('ly.deleteTitle', { name: l.name }), body: t('ly.deleteBody'), confirm: t('ly.delete'), danger: true })
    if (ok) void runServerChange(post('delete', (tx) => ({ xref: tx(l.xref), remove_content: true }), dataVersion), { label: 'ly.busy.delete', contentChanged: true })
  }
  const merge = async () => {
    const list = layers.filter((l) => picked.has(l.xref))
    if (list.length < 2 || blockedByPendingEdits()) return
    const [target, ...sources] = list
    const ok = await ask({ title: t('ly.mergeTitle'), body: t('ly.mergeBody', { count: sources.length, name: target.name }), confirm: t('ly.merge') })
    if (ok) {
      const r = await runServerChange(post('merge', (tx) => ({ source_xrefs: sources.map((x) => tx(x.xref)), target_xref: tx(target.xref) }), dataVersion), { label: 'ly.busy.merge', success: t('ly.merged') })
      if (r) setPicked(new Set())
    }
  }
  const flatten = async () => {
    if (blockedByPendingEdits()) return
    // "Visible only" means what the user sees now: view-only eye changes are saved first.
    const viewChanges = visChanges
    const body = viewChanges.length ? `${t('ly.flattenBody')} ${t('ly.flattenUsesView')}` : t('ly.flattenBody')
    const ok = await ask({ title: t('ly.flattenTitle'), body, confirm: t('ly.flatten'), danger: true })
    if (!ok) return
    if (viewChanges.length) {
      const saved = await runServerChange(post('visibility', (tx) => ({ changes: viewChanges.map((c) => ({ xref: tx(c.xref), on: c.on })), apply_to: 'default' }), dataVersion), { label: 'ly.busy.visibility' })
      if (!saved) return
    }
    void runServerChange(post('flatten', { mode: 'visible-only' }), { label: 'ly.busy.flatten', contentChanged: true, success: t('ly.flattened') })
  }
  const saveProps = (l: LayerInfo, patch: PropsPatch) => {
    setProps(null)
    if (!Object.keys(patch).length) return
    void runServerChange(post('properties', (tx) => ({ xref: tx(l.xref), ...patch }), dataVersion), { label: 'ly.busy.lock', success: t('viewer.layersPanel.layerPropertiesSaved'), contentChanged: patch.on !== undefined })
    // The saved default replaces any session-only override of the same layer.
    if (patch.on !== undefined) s.setLayerVisibility(ocId(l.xref), null)
  }
  const pickImport = async (file: File | undefined) => {
    if (!file || blockedByPendingEdits()) return
    try {
      s.setServerBusy(t('ly.busy.upload'))
      const [up] = await uploadFiles([file])
      const isPdf = file.type === 'application/pdf' || /\.pdf$/i.test(file.name)
      setImporting({ fileId: up.file_id, name: file.name.replace(/\.[^.]+$/, ''), isPdf })
    } catch (e) {
      s.notify('error', errorText(e))
    } finally {
      s.setServerBusy(null)
    }
  }
  const runImport = (opts: ImportOptions) => {
    const imp = importing
    setImporting(null)
    if (!imp) return
    const name = opts.layerName || imp.name
    const body = (tx: (x: number) => number): Body => ({
      source_file_id: imp.fileId,
      source_pages: imp.isPdf ? opts.sourcePages : '1',
      target_pages: opts.where === 'current' ? String(currentPage) : opts.where === 'all' ? 'all' : opts.where === 'append' ? 'append' : opts.targetPages,
      on: opts.on,
      ...(opts.targetXref != null ? { layer_xref: tx(opts.targetXref) } : { layer_name: name }),
      position: opts.position === 'fit' ? 'fit' : { x: opts.x, y: opts.y, scale: opts.scale },
      preserve_source_layers: imp.isPdf && opts.preserveLayers,
    })
    void runServerChange(post('import', body, dataVersion), {
      label: 'ly.busy.import',
      contentChanged: true,
      success: t('ly.imported', { name: opts.targetXref != null ? (byXref.get(opts.targetXref)?.name ?? name) : name }),
    })
  }

  // ---- drag and drop (tree aware) ---------------------------------------------------------------
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 5 } }), useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }))
  const [activeId, setActiveId] = useState<string | null>(null)
  const [overId, setOverId] = useState<string | null>(null)
  const [offsetX, setOffsetX] = useState(0)
  const hidden = useMemo(() => (activeId ? descendantsOf(flat, activeId) : new Set<string>()), [flat, activeId])
  const visibleFlat = useMemo(() => flat.filter((f) => !hidden.has(f.id)), [flat, hidden])
  const projection = activeId && overId ? getProjection(visibleFlat, activeId, overId, offsetX, INDENT) : null
  const resetDrag = () => {
    setActiveId(null)
    setOverId(null)
    setOffsetX(0)
  }
  const onDragStart = (e: DragStartEvent) => {
    setActiveId(String(e.active.id))
    setOverId(String(e.active.id))
  }
  const onDragMove = (e: DragMoveEvent) => setOffsetX(e.delta.x)
  const onDragOver = (e: DragOverEvent) => setOverId(e.over ? String(e.over.id) : null)
  const onDragEnd = (e: DragEndEvent) => {
    const proj = projection
    const a = String(e.active.id)
    const o = e.over ? String(e.over.id) : null
    resetDrag()
    if (!o || !proj) return
    const f = flat.find((x) => x.id === a)
    if (!f || (a === o && f.depth === proj.depth && f.parentId === proj.parentId)) return
    saveTree(dropInTree(tree, a, o, proj))
  }

  // A new version of the document renumbers layers: drop the selection.
  const [prevFile, setPrevFile] = useState(fileId)
  if (prevFile !== fileId) {
    setPrevFile(fileId)
    setPicked(new Set())
  }

  const groupTargets = (f: Flat) => {
    const own = descendantsOf(flat, f.id)
    return groups.filter((g) => g.id !== f.id && !own.has(g.id) && g.id !== f.parentId)
  }

  return (
    <div className="flex min-h-full flex-col text-sm">
      <PanelTitle title={t('ly.title')} count={layers.length}>
        <button type="button" className={iconBtn} aria-label={t('ly.add')} title={t('ly.add')} onClick={() => setAdding('layer')}>
          <Plus size={15} />
        </button>
        <button type="button" className={iconBtn} aria-label={t('viewer.layersPanel.newGroup')} title={picked.size ? t('viewer.layersPanel.newGroupWithTheSize', { size: picked.size }) : t('viewer.layersPanel.newGroup')} disabled={!layers.length} onClick={() => setAdding('group')}>
          <FolderPlus size={15} />
        </button>
        <button type="button" className={iconBtn} aria-label={t('ly.import')} title={t('ly.import')} onClick={() => importRef.current?.click()}>
          <FileUp size={15} />
        </button>
        <PopoverButton label={t('ly.more')} icon={<Ellipsis size={16} />} align="right" panelClassName="w-60 p-1.5">
          {(close) => (
            <div role="menu" className="flex flex-col">
              <button type="button" role="menuitem" className={menuRow} disabled={!layers.length} onClick={() => (close(), setAll(true))}>
                <Eye size={14} /> {t('ly.showAll')}
              </button>
              <button type="button" role="menuitem" className={menuRow} disabled={!layers.length} onClick={() => (close(), setAll(false))}>
                <EyeOff size={14} /> {t('ly.hideAll')}
              </button>
              <button type="button" role="menuitem" className={menuRow} disabled={!changed.length} onClick={() => (close(), saveVisibility())}>
                <Save size={14} /> {t('ly.saveDefault')}
              </button>
              <div className="my-1 h-px bg-neutral-100 dark:bg-neutral-800" />
              <button type="button" role="menuitem" className={menuRow} disabled={!layers.length} onClick={() => (close(), setAdding('group'))}>
                <FolderPlus size={14} /> {t('viewer.layersPanel.newGroup')}{picked.size ? t('viewer.layersPanel.sizeSelected', { size: picked.size }) : ''}
              </button>
              <button type="button" role="menuitem" className={menuRow} disabled={picked.size < 2} onClick={() => (close(), void merge())}>
                <Merge size={14} /> {t('ly.mergeSelected')}
              </button>
              <button type="button" role="menuitem" className={clsx(menuRow, 'text-red-600 dark:text-red-400')} disabled={!layers.length} onClick={() => (close(), void flatten())}>
                <Stamp size={14} /> {t('ly.flatten')}
              </button>
            </div>
          )}
        </PopoverButton>
      </PanelTitle>
      <input ref={importRef} type="file" accept="application/pdf,image/png,image/jpeg,image/webp,image/tiff,.pdf" className="hidden" onChange={(e) => void pickImport(e.target.files?.[0]).then(() => (e.target.value = ''))} />
      <BusyBar />
      <DirtyNotice />

      {changed.length > 0 && (
        <div className="flex items-center gap-2 border-b border-sky-200 bg-sky-50 px-3 py-1.5 text-[11px] text-sky-900 dark:border-sky-900/60 dark:bg-sky-950/40 dark:text-sky-200">
          <span className="flex-1">{t('ly.sessionOnly', { count: changed.length })}</span>
          <button type="button" className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 font-medium hover:bg-sky-100 dark:hover:bg-sky-900/50" onClick={saveVisibility}>
            <Save size={12} /> {t('ly.saveDefaultShort')}
          </button>
          <button type="button" className={clsx(iconBtn, 'size-6')} aria-label={t('ly.resetVisibility')} title={t('ly.resetVisibility')} onClick={() => s.resetLayerVisibility()}>
            <Undo2 size={12} />
          </button>
        </div>
      )}

      {adding && (
        <div className="border-b border-neutral-100 px-3 py-2 dark:border-neutral-800/70">
          {adding === 'group' && picked.size > 0 && <p className="mb-1 text-[11px] text-neutral-500">{t('viewer.layersPanel.theSizeSelectedLayerS', { size: picked.size })}</p>}
          <InlineEdit value={adding === 'group' ? 'New group' : t('ly.newName')} label={adding === 'group' ? t('viewer.layersPanel.newGroup') : t('ly.add')} onSave={(v) => (adding === 'group' ? addGroup(v) : add(v))} onCancel={() => setAdding(null)} />
        </div>
      )}
      {importing && <ImportDialog name={importing.name} isPdf={importing.isPdf} layers={layers} currentPage={currentPage} pageCount={pageCount} onCancel={() => setImporting(null)} onRun={runImport} />}
      {props && <PropertiesDialog layer={props} on={props.on} onCancel={() => setProps(null)} onSave={(patch) => saveProps(props, patch)} />}

      {error ? (
        <PanelError text={t('ly.loadFailed', { error })} onRetry={load} />
      ) : !data ? (
        <PanelLoading />
      ) : !layers.length ? (
        <PanelEmpty icon={<LayersIcon size={18} />} text={t('ly.empty')}>
          <button type="button" className={smallBtn} onClick={() => setAdding('layer')}>
            <Plus size={13} /> {t('ly.add')}
          </button>
        </PanelEmpty>
      ) : (
        <>
          <p className="px-3 pt-2 text-[11px] text-neutral-500">{t('viewer.layersPanel.dragToReorderDragSideways')}</p>
          <DndContext sensors={sensors} collisionDetection={closestCenter} onDragStart={onDragStart} onDragMove={onDragMove} onDragOver={onDragOver} onDragEnd={onDragEnd} onDragCancel={resetDrag} modifiers={[limitHorizontal(INDENT * 4)]}>
            <SortableContext items={visibleFlat.map((f) => f.id)} strategy={verticalListSortingStrategy}>
              <ul className="py-1" aria-label={t('ly.title')}>
                {visibleFlat.map((f) => {
                  const depth = f.id === activeId && projection ? projection.depth : f.depth
                  const siblings = f.parentId ? (flat.find((x) => x.id === f.parentId)?.node.children.length ?? 0) : tree.length
                  const nav = {
                    canUp: f.index > 0,
                    canDown: f.index < siblings - 1,
                    canOut: f.depth > 0,
                    targets: groupTargets(f).map((g) => ({ id: g.id, name: g.node.data.name || t('ly.group') })),
                    onMove: (d: -1 | 1) => moveSibling(f.id, d),
                    onInto: (target: string | null) => moveInto(f.id, target),
                  }
                  const l = f.node.data.xref != null ? byXref.get(f.node.data.xref) : undefined
                  return l ? (
                    <LayerRow
                      key={f.id}
                      id={f.id}
                      layer={l}
                      depth={depth}
                      on={isOn(l)}
                      modified={overrides[ocId(l.xref)] !== undefined && overrides[ocId(l.xref)] !== l.on}
                      picked={picked.has(l.xref)}
                      renaming={renaming === f.id}
                      nav={nav}
                      onToggle={() => toggle(l)}
                      onPick={() =>
                        setPicked((p) => {
                          const n = new Set(p)
                          if (n.has(l.xref)) n.delete(l.xref)
                          else n.add(l.xref)
                          return n
                        })
                      }
                      onRename={(name) => (name === null ? setRenaming(f.id) : rename(l, name))}
                      onCancelRename={() => setRenaming(null)}
                      onLock={() => lock(l)}
                      onProperties={() => setProps(l)}
                      onDelete={() => void remove(l)}
                    />
                  ) : (
                    <GroupRow key={f.id} id={f.id} name={f.node.data.name || t('ly.group')} depth={depth} count={f.node.children.length} renaming={renaming === f.id} nav={nav} onRename={(name) => (name === null ? setRenaming(f.id) : renameGroup(f.id, name))} onCancelRename={() => setRenaming(null)} onUngroup={() => ungroup(f.id)} />
                  )
                })}
              </ul>
            </SortableContext>
          </DndContext>
          {picked.size >= 2 && (
            <div className="mx-3 mb-2 flex items-center gap-2 rounded-md bg-brand-50 px-2 py-1.5 text-xs dark:bg-brand-950/30">
              <span className="flex-1">{t('ly.picked', { count: picked.size })}</span>
              <button type="button" className={smallBtn} onClick={() => setAdding('group')}>
                <FolderPlus size={13} /> {t('viewer.layersPanel.group')}
              </button>
              <button type="button" className={smallBtn} onClick={() => void merge()}>
                <Merge size={13} /> {t('ly.merge')}
              </button>
            </div>
          )}
        </>
      )}
      {confirmNode}
    </div>
  )
}

function renameInTree(nodes: OrderNode[], xref: number, name: string): OrderNode[] {
  return nodes.map((n) => (n.xref === xref ? { ...n, name } : { ...n, children: renameInTree(n.children, xref, name) }))
}

interface RowNav {
  canUp: boolean
  canDown: boolean
  canOut: boolean
  targets: { id: string; name: string }[]
  onMove: (delta: -1 | 1) => void
  onInto: (target: string | null) => void
}

/** Move up / down, Move into group, Move out of group: the keyboard path for the tree drag. */
function NavItems({ nav, close }: { nav: RowNav; close: () => void }) {
  const t = useT()
  return (
    <>
      <button type="button" role="menuitem" className={menuRow} disabled={!nav.canUp} onClick={() => (close(), nav.onMove(-1))}>
        <ArrowUp size={14} /> {t('ly.moveUp')}
      </button>
      <button type="button" role="menuitem" className={menuRow} disabled={!nav.canDown} onClick={() => (close(), nav.onMove(1))}>
        <ArrowDown size={14} /> {t('ly.moveDown')}
      </button>
      {nav.canOut && (
        <button type="button" role="menuitem" className={menuRow} onClick={() => (close(), nav.onInto(null))}>
          <CornerLeftUp size={14} /> {t('viewer.layersPanel.moveOutOfGroup')}
        </button>
      )}
      {nav.targets.length > 0 && (
        <>
          <div className="px-2 pb-0.5 pt-1.5 text-[10px] font-semibold uppercase tracking-wide text-neutral-400">{t('viewer.layersPanel.moveIntoGroup')}</div>
          {nav.targets.slice(0, 12).map((g) => (
            <button key={g.id} type="button" role="menuitem" className={menuRow} onClick={() => (close(), nav.onInto(g.id))}>
              <FolderInput size={14} /> <span className="truncate">{g.name}</span>
            </button>
          ))}
        </>
      )}
    </>
  )
}

function DragHandle({ label, attributes, listeners }: { label: string; attributes: ReturnType<typeof useSortable>['attributes']; listeners: ReturnType<typeof useSortable>['listeners'] }) {
  return (
    <button type="button" {...attributes} {...listeners} aria-label={label} className={clsx(iconBtn, 'size-6 cursor-grab touch-none active:cursor-grabbing')}>
      <GripVertical size={13} />
    </button>
  )
}

function GroupRow({ id, name, depth, count, renaming, nav, onRename, onCancelRename, onUngroup }: { id: string; name: string; depth: number; count: number; renaming: boolean; nav: RowNav; onRename: (name: string | null) => void; onCancelRename: () => void; onUngroup: () => void }) {
  const t = useT()
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({ id })
  return (
    <li ref={setNodeRef} style={{ transform: CSS.Transform.toString(transform), transition, paddingInlineStart: 4 + depth * INDENT }} className={clsx('group flex items-center gap-1 pe-2 hover:bg-neutral-50 dark:hover:bg-neutral-900', isDragging && 'relative z-10 bg-white shadow-lg dark:bg-neutral-800')}>
      <DragHandle label={t('ly.dragHandle', { name })} attributes={attributes} listeners={listeners} />
      <Folder size={14} className="ms-1 shrink-0 text-neutral-400" aria-hidden />
      <div className="min-w-0 flex-1 py-1.5">
        {renaming ? (
          <InlineEdit value={name} label={t('viewer.layersPanel.renameGroup')} onSave={(v) => onRename(v)} onCancel={onCancelRename} />
        ) : (
          <button type="button" className="block w-full truncate text-start text-[11px] font-semibold text-neutral-600 dark:text-neutral-300" onDoubleClick={() => onRename(null)} title={t('viewer.layersPanel.countItemS', { count })}>
            {name}
          </button>
        )}
      </div>
      <PopoverButton label={t('viewer.layersPanel.groupActions')} icon={<Ellipsis size={14} />} align="right" panelClassName="w-52 p-1.5">
        {(close) => (
          <div role="menu" className="flex flex-col">
            <button type="button" role="menuitem" className={menuRow} onClick={() => (close(), onRename(null))}>
              <Pencil size={14} /> {t('viewer.layersPanel.renameGroup')}
            </button>
            <NavItems nav={nav} close={close} />
            <div className="my-1 h-px bg-neutral-100 dark:bg-neutral-800" />
            <button type="button" role="menuitem" className={menuRow} onClick={() => (close(), onUngroup())}>
              <Ungroup size={14} /> {t('viewer.layersPanel.ungroup')}
            </button>
          </div>
        )}
      </PopoverButton>
    </li>
  )
}

function LayerRow({
  id,
  layer,
  depth,
  on,
  modified,
  picked,
  renaming,
  nav,
  onToggle,
  onPick,
  onRename,
  onCancelRename,
  onLock,
  onProperties,
  onDelete,
}: {
  id: string
  layer: LayerInfo
  depth: number
  on: boolean
  modified: boolean
  picked: boolean
  renaming: boolean
  nav: RowNav
  onToggle: () => void
  onPick: () => void
  onRename: (name: string | null) => void
  onCancelRename: () => void
  onLock: () => void
  onProperties: () => void
  onDelete: () => void
}) {
  const t = useT()
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({ id })
  const usageNote = [layer.print === 'off' && 'never prints', layer.print === 'on' && 'always prints', layer.export === 'off' && 'not exported'].filter(Boolean).join(', ')
  return (
    <li ref={setNodeRef} style={{ transform: CSS.Transform.toString(transform), transition, paddingInlineStart: 4 + depth * INDENT }} className={clsx('group flex items-center gap-1 pe-2 hover:bg-neutral-50 dark:hover:bg-neutral-900', isDragging && 'relative z-10 bg-white shadow-lg dark:bg-neutral-800')}>
      <DragHandle label={t('ly.dragHandle', { name: layer.name })} attributes={attributes} listeners={listeners} />
      <button type="button" aria-pressed={on} aria-label={on ? t('ly.hide', { name: layer.name }) : t('ly.show', { name: layer.name })} title={layer.locked ? t('ly.lockedHint') : on ? t('ly.hideShort') : t('ly.showShort')} onClick={onToggle} className={clsx(iconBtn, 'size-6', !on && 'text-neutral-300 dark:text-neutral-600', layer.locked && 'cursor-not-allowed')}>
        {on ? <Eye size={14} /> : <EyeOff size={14} />}
      </button>
      <input type="checkbox" checked={picked} onChange={onPick} aria-label={t('ly.pick', { name: layer.name })} className={clsx('shrink-0 accent-brand-600', !picked && 'opacity-0 focus-visible:opacity-100 group-hover:opacity-100')} />
      <div className="min-w-0 flex-1 py-1.5">
        {renaming ? (
          <InlineEdit value={layer.name} label={t('ly.rename')} onSave={(v) => onRename(v)} onCancel={onCancelRename} />
        ) : (
          <button type="button" className="block w-full truncate text-start text-xs" onDoubleClick={() => onRename(null)} title={[layer.pages.length ? t('ly.onPages', { pages: layer.pages.slice(0, 12).join(', ') + (layer.pages.length > 12 ? '…' : '') }) : t('ly.noContent'), usageNote].filter(Boolean).join(' · ')}>
            <span className={clsx(!on && 'text-neutral-400')}>{layer.name}</span>
            {modified && <span className="ms-1 text-[10px] text-sky-600 dark:text-sky-400">•</span>}
            {layer.print === 'off' && <span className="ms-1 rounded bg-neutral-100 px-1 text-[9px] text-neutral-500 dark:bg-neutral-800">{t('viewer.layersPanel.noPrint')}</span>}
          </button>
        )}
      </div>
      <button type="button" aria-pressed={layer.locked} aria-label={layer.locked ? t('ly.unlock', { name: layer.name }) : t('ly.lock', { name: layer.name })} title={layer.locked ? t('ly.unlockShort') : t('ly.lockShort')} onClick={onLock} className={clsx(iconBtn, 'size-6', !layer.locked && 'opacity-0 focus-visible:opacity-100 group-hover:opacity-100')}>
        {layer.locked ? <Lock size={12} /> : <LockOpen size={12} />}
      </button>
      <PopoverButton label={t('ly.options')} icon={<Ellipsis size={14} />} align="right" panelClassName="w-52 p-1.5">
        {(close) => (
          <div role="menu" className="flex flex-col">
            <button type="button" role="menuitem" className={menuRow} onClick={() => (close(), onRename(null))}>
              <Pencil size={14} /> {t('ly.rename')}
            </button>
            <button type="button" role="menuitem" className={menuRow} onClick={() => (close(), onProperties())}>
              <SlidersHorizontal size={14} /> {t('viewer.layersPanel.properties')}
            </button>
            <NavItems nav={nav} close={close} />
            <button type="button" role="menuitem" className={menuRow} onClick={() => (close(), onLock())}>
              {layer.locked ? <LockOpen size={14} /> : <Lock size={14} />} {layer.locked ? t('ly.unlockShort') : t('ly.lockShort')}
            </button>
            <div className="my-1 h-px bg-neutral-100 dark:bg-neutral-800" />
            <button type="button" role="menuitem" className={clsx(menuRow, 'text-red-600 dark:text-red-400')} onClick={() => (close(), onDelete())}>
              <Trash2 size={14} /> {t('ly.delete')}
            </button>
          </div>
        )}
      </PopoverButton>
    </li>
  )
}

// ---- Layer Properties ------------------------------------------------------------------------------

interface PropsPatch {
  name?: string
  intent?: 'view' | 'design' | 'all'
  on?: boolean
  view?: Usage
  print?: Usage
  export?: Usage
}

function intentOf(s: string): 'view' | 'design' | 'all' {
  const v = /view/i.test(s)
  const d = /design/i.test(s)
  return v && d ? 'all' : d ? 'design' : 'view'
}

function PropertiesDialog({ layer, on, onCancel, onSave }: { layer: LayerInfo; on: boolean; onCancel: () => void; onSave: (patch: PropsPatch) => void }) {
  const tr = useT()
  const [name, setName] = useState(layer.name)
  const [intent, setIntent] = useState(intentOf(layer.intent))
  const [state, setState] = useState(on)
  const [view, setView] = useState<Usage>(layer.view ?? 'inherit')
  const [print, setPrint] = useState<Usage>(layer.print ?? 'inherit')
  const [exp, setExp] = useState<Usage>(layer.export ?? 'inherit')
  const patch: PropsPatch = {}
  if (name.trim() && name.trim() !== layer.name) patch.name = name.trim()
  if (intent !== intentOf(layer.intent)) patch.intent = intent
  if (state !== layer.on) patch.on = state
  if (view !== (layer.view ?? 'inherit')) patch.view = view
  if (print !== (layer.print ?? 'inherit')) patch.print = print
  if (exp !== (layer.export ?? 'inherit')) patch.export = exp
  const dirty = Object.keys(patch).length > 0
  const usageSelect = (label: string, value: Usage, set: (u: Usage) => void, opts: [Usage, string][], help: string) => (
    <Field label={label}>
      <select value={value} onChange={(e) => set(e.target.value as Usage)} className={inputCls} aria-describedby={`ly-help-${label}`}>
        {opts.map(([v, l]) => (
          <option key={v} value={v}>
            {l}
          </option>
        ))}
      </select>
      <span id={`ly-help-${label}`} className="mt-0.5 block text-[11px] text-neutral-500">
        {help}
      </span>
    </Field>
  )
  return (
    <Dialog
      title={tr('viewer.layersPanel.layerProperties')}
      onClose={onCancel}
      width="max-w-md"
      footer={
        <>
          <button type="button" className={btnCls} onClick={onCancel}>
            {tr('common.cancel')}
          </button>
          <button type="button" className={btnPrimaryCls} disabled={!dirty || !name.trim()} onClick={() => onSave(patch)}>
            {tr('common.save')}
          </button>
        </>
      }
    >
      <form
        className="grid gap-3 text-sm"
        onSubmit={(e) => {
          e.preventDefault()
          if (dirty && name.trim()) onSave(patch)
        }}
      >
        <Field label={tr('viewer.layersPanel.layerName')}>
          <input value={name} onChange={(e) => setName(e.target.value)} maxLength={255} className={inputCls} autoFocus aria-invalid={!name.trim()} />
        </Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label={tr('viewer.layersPanel.intent')}>
            <select value={intent} onChange={(e) => setIntent(e.target.value as typeof intent)} className={inputCls}>
              <option value="view">{tr('common.view')}</option>
              <option value="design">{tr('viewer.layersPanel.design')}</option>
              <option value="all">{tr('viewer.layersPanel.viewAndDesign')}</option>
            </select>
          </Field>
          <Field label={tr('viewer.layersPanel.defaultState')}>
            <select value={state ? 'on' : 'off'} onChange={(e) => setState(e.target.value === 'on')} className={inputCls}>
              <option value="on">{tr('common.on')}</option>
              <option value="off">{tr('common.off')}</option>
            </select>
          </Field>
        </div>
        {usageSelect(tr('viewer.layersPanel.visibility'), view, setView, [['inherit', 'Visible when on'], ['on', 'Always visible'], ['off', 'Never visible']], 'The /Usage /View state some viewers apply on top of on / off.')}
        {usageSelect(tr('common.print'), print, setPrint, [['inherit', 'Prints when visible'], ['on', 'Always prints'], ['off', 'Never prints']], 'Used by Print (and by Acrobat) regardless of what is shown on screen.')}
        {usageSelect(tr('common.export'), exp, setExp, [['inherit', 'Exports when visible'], ['on', 'Always exports'], ['off', 'Never exports']], 'Applies when the PDF is exported to other formats.')}
        <p className="text-[11px] text-neutral-500">
          {tr('viewer.layersPanel.current')} {layer.on ? 'on' : 'off'} {tr('viewer.layersPanel.byDefaultIntent')} {layer.intent || tr('common.view')}{tr('viewer.layersPanel.print')} {layer.print ?? 'inherit'}{tr('viewer.layersPanel.export')} {layer.export ?? 'inherit'}
          {layer.pages.length ? tr('viewer.layersPanel.contentOnLengthPageS', { length: layer.pages.length }) : tr('viewer.layersPanel.noContentYet')}.
        </p>
      </form>
    </Dialog>
  )
}

// ---- Import as layer ----------------------------------------------------------------------------------

interface ImportOptions {
  layerName: string
  targetXref: number | null
  sourcePages: string
  where: 'current' | 'all' | 'pages' | 'append'
  targetPages: string
  on: boolean
  position: 'fit' | 'custom'
  x: number
  y: number
  scale: number
  preserveLayers: boolean
}

const PAGE_SPEC = /^\s*(all|odd|even|last|\d+(\s*-\s*(\d+|last)?)?)(\s*,\s*(\d+(\s*-\s*(\d+|last)?)?|last))*\s*$/i

function ImportDialog({ name, isPdf, layers, currentPage, pageCount, onCancel, onRun }: { name: string; isPdf: boolean; layers: LayerInfo[]; currentPage: number; pageCount: number; onCancel: () => void; onRun: (o: ImportOptions) => void }) {
  const t = useT()
  const [o, setO] = useState<ImportOptions>({ layerName: name, targetXref: null, sourcePages: '1', where: 'current', targetPages: '', on: true, position: 'fit', x: 0, y: 0, scale: 1, preserveLayers: false })
  const set = (p: Partial<ImportOptions>) => setO((cur) => ({ ...cur, ...p }))
  const badSource = isPdf && !PAGE_SPEC.test(o.sourcePages)
  const badTarget = o.where === 'pages' && !PAGE_SPEC.test(o.targetPages)
  const badPos = o.position === 'custom' && (!(o.scale > 0 && o.scale <= 100) || !Number.isFinite(o.x) || !Number.isFinite(o.y))
  const ok = !badSource && !badTarget && !badPos && (o.targetXref != null || o.layerName.trim() !== '')
  const radio = (v: ImportOptions['where'], label: string) => (
    <label className="flex items-center gap-1.5">
      <input type="radio" name="ly-where" checked={o.where === v} onChange={() => set({ where: v })} className="accent-brand-600" /> {label}
    </label>
  )
  return (
    <Dialog
      title={t('ly.import')}
      onClose={onCancel}
      width="max-w-lg"
      footer={
        <>
          <button type="button" className={btnCls} onClick={onCancel}>
            {t('common.cancel')}
          </button>
          <button type="button" className={btnPrimaryCls} disabled={!ok} onClick={() => onRun({ ...o, layerName: o.layerName.trim() })}>
            {t('ly.importRun')}
          </button>
        </>
      }
    >
      <form
        className="grid gap-3 text-sm"
        onSubmit={(e) => {
          e.preventDefault()
          if (ok) onRun({ ...o, layerName: o.layerName.trim() })
        }}
      >
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label={t('viewer.layersPanel.targetLayer')}>
            <select value={o.targetXref ?? ''} onChange={(e) => set({ targetXref: e.target.value ? Number(e.target.value) : null })} className={inputCls}>
              <option value="">{t('viewer.layersPanel.newLayer')}</option>
              {layers.map((l) => (
                <option key={l.xref} value={l.xref}>
                  {l.name}
                </option>
              ))}
            </select>
          </Field>
          <Field label={t('ly.importName')}>
            <input value={o.layerName} disabled={o.targetXref != null} onChange={(e) => set({ layerName: e.target.value })} maxLength={255} className={inputCls} autoFocus />
          </Field>
        </div>
        {isPdf && (
          <Field label={t('viewer.layersPanel.sourcePages')}>
            <input value={o.sourcePages} onChange={(e) => set({ sourcePages: e.target.value })} placeholder={t('viewer.layersPanel.n135OrAll')} aria-invalid={badSource} className={clsx(inputCls, badSource && 'border-red-500')} />
            <span className="mt-0.5 block text-[11px] text-neutral-500">{t('viewer.layersPanel.pagesOfTheImportedPdf')}</span>
          </Field>
        )}
        <fieldset className="grid gap-1">
          <legend className="mb-1 text-xs font-medium text-neutral-600 dark:text-neutral-400">{t('ly.importWhere')}</legend>
          {radio('current', `${t('ly.currentPage')} (${currentPage})`)}
          {radio('all', `${t('ly.allPages')} (${pageCount})`)}
          {radio('pages', 'These pages:')}
          {o.where === 'pages' && <input value={o.targetPages} onChange={(e) => set({ targetPages: e.target.value })} placeholder="2, 4-6" aria-label={t('viewer.layersPanel.targetPages')} aria-invalid={badTarget} className={clsx(inputCls, 'ms-6 w-auto', badTarget && 'border-red-500')} autoFocus />}
          {radio('append', 'New pages at the end')}
        </fieldset>
        <fieldset className="grid gap-2">
          <legend className="mb-1 text-xs font-medium text-neutral-600 dark:text-neutral-400">{t('viewer.layersPanel.placement')}</legend>
          <div className="flex gap-4">
            <label className="flex items-center gap-1.5">
              <input type="radio" name="ly-pos" checked={o.position === 'fit'} onChange={() => set({ position: 'fit' })} className="accent-brand-600" /> {t('viewer.layersPanel.fitToPage')}
            </label>
            <label className="flex items-center gap-1.5">
              <input type="radio" name="ly-pos" checked={o.position === 'custom'} onChange={() => set({ position: 'custom' })} className="accent-brand-600" /> {t('viewer.layersPanel.customPositionAndScale')}
            </label>
          </div>
          {o.position === 'custom' && (
            <div className="grid grid-cols-3 gap-2">
              <Field label={t('viewer.layersPanel.xPtFromLeft')}>
                <input type="number" step={1} value={o.x} onChange={(e) => set({ x: Number(e.target.value) })} className={inputCls} />
              </Field>
              <Field label={t('viewer.layersPanel.yPtFromTop')}>
                <input type="number" step={1} value={o.y} onChange={(e) => set({ y: Number(e.target.value) })} className={inputCls} />
              </Field>
              <Field label={t('viewer.layersPanel.scale')}>
                <input type="number" min={1} max={10000} step={5} value={Math.round(o.scale * 100)} onChange={(e) => set({ scale: Number(e.target.value) / 100 })} aria-invalid={badPos} className={clsx(inputCls, badPos && 'border-red-500')} />
              </Field>
            </div>
          )}
        </fieldset>
        <label className="flex items-start gap-2">
          <input type="checkbox" checked={o.on} onChange={(e) => set({ on: e.target.checked })} className="mt-0.5 accent-brand-600" /> {t('viewer.layersPanel.layerVisible')}
        </label>
        {isPdf && (
          <label className="flex items-start gap-2">
            <input type="checkbox" checked={o.preserveLayers} onChange={(e) => set({ preserveLayers: e.target.checked })} className="mt-0.5 accent-brand-600" />
            <span>
              {t('viewer.layersPanel.keepTheImportedPdfsOwn')}
              <span className="block text-[11px] text-neutral-500">{t('viewer.layersPanel.theyBecomeChildLayersOf')}</span>
            </span>
          </label>
        )}
      </form>
    </Dialog>
  )
}
