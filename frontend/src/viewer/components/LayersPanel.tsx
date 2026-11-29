/**
 * Layers panel (optional content groups) backed by /api/layers. The eye toggles are instant and
 * view-only (pdf.js optional content config, see PageView); "Save visibility as default" writes
 * them into the PDF. Rename, reorder (drag or menu), lock, add, import as layer, merge, delete and
 * flatten each save a new version (docSwap.ts).
 */
import clsx from 'clsx'
import { DndContext, KeyboardSensor, PointerSensor, closestCenter, useSensor, useSensors, type DragEndEvent } from '@dnd-kit/core'
import { SortableContext, arrayMove, sortableKeyboardCoordinates, useSortable, verticalListSortingStrategy } from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'
import { ArrowDown, ArrowUp, Ellipsis, Eye, EyeOff, FileUp, GripVertical, Layers as LayersIcon, Lock, LockOpen, Merge, Pencil, Plus, Save, Stamp, Trash2, Undo2 } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { getJson, runTool, uploadFiles, type ToolResult } from '../../lib/api'
import { useT } from '../../lib/i18n'
import { blockedByPendingEdits, errorText, runServerChange, translateXref } from '../docSwap'
import { docStore, useViewer } from '../store'
import { restrictToVerticalAxis } from './dndModifiers'
import { PopoverButton } from './Popover'
import { BusyBar, DirtyNotice, InlineEdit, PanelEmpty, PanelError, PanelLoading, PanelTitle, useConfirm } from './panelUi'
import { iconBtn, menuRow, smallBtn } from './panelStyles'
import { inputCls } from './ui'

interface LayerInfo {
  xref: number
  name: string
  on: boolean
  locked: boolean
  intent: string
  pages: number[]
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
interface Row {
  layer: LayerInfo | null
  label: string
  depth: number
  key: string
}

const ocId = (xref: number) => `${xref}R`

function rowsOf(data: LayersData): { rows: Row[]; flat: boolean } {
  const byXref = new Map(data.layers.map((l) => [l.xref, l]))
  const rows: Row[] = []
  const seen = new Set<number>()
  let flat = true
  const walk = (nodes: OrderNode[], depth: number) => {
    for (const n of nodes) {
      if (depth > 0 || n.children.length || n.xref == null) flat = false
      const layer = n.xref != null ? (byXref.get(n.xref) ?? null) : null
      if (layer) seen.add(layer.xref)
      rows.push({ layer, label: layer?.name ?? n.name, depth, key: layer ? `l${layer.xref}` : `g${rows.length}` })
      walk(n.children, depth + 1)
    }
  }
  walk(data.order ?? [], 0)
  for (const l of data.layers) if (!seen.has(l.xref)) rows.push({ layer: l, label: l.name, depth: 0, key: `l${l.xref}` })
  return { rows, flat }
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
  const [data, setData] = useState<LayersData | null>(null)
  /** Version of the document `data` was read from (xrefs in it are numbered for that version). */
  const [dataVersion, setDataVersion] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [renaming, setRenaming] = useState<number | null>(null)
  const [adding, setAdding] = useState(false)
  const [picked, setPicked] = useState<Set<number>>(new Set())
  const [importing, setImporting] = useState<{ fileId: string; name: string } | null>(null)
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

  const { rows, flat } = useMemo(() => (data ? rowsOf(data) : { rows: [], flat: true }), [data])
  const layers = useMemo(() => rows.filter((r): r is Row & { layer: LayerInfo } => !!r.layer), [rows])
  const isOn = (l: LayerInfo) => overrides[ocId(l.xref)] ?? l.on
  const changed = layers.filter((r) => overrides[ocId(r.layer.xref)] !== undefined && overrides[ocId(r.layer.xref)] !== r.layer.on)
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
    for (const r of layers) if (!r.layer.locked) s.setLayerVisibility(ocId(r.layer.xref), on === r.layer.on ? null : on)
  }
  const visChanges = changed.map((r) => ({ xref: r.layer.xref, on: isOn(r.layer) }))
  const saveVisibility = () =>
    void runServerChange(post('visibility', (tx) => ({ changes: visChanges.map((c) => ({ xref: tx(c.xref), on: c.on })), apply_to: 'default' }), dataVersion), { label: 'ly.busy.visibility', success: t('ly.visibilitySaved') })

  const rename = (l: LayerInfo, name: string) => {
    setRenaming(null)
    if (name === l.name) return
    setData((d) => d && { ...d, layers: d.layers.map((x) => (x.xref === l.xref ? { ...x, name } : x)), order: renameInTree(d.order, l.xref, name) })
    void runServerChange(post('rename', (tx) => ({ xref: tx(l.xref), name }), dataVersion), { label: 'ly.busy.rename', rollback: load })
  }
  const lock = (l: LayerInfo) => void runServerChange(post('lock', (tx) => ({ xref: tx(l.xref), locked: !l.locked }), dataVersion), { label: 'ly.busy.lock', optimistic: () => setData((d) => d && { ...d, layers: d.layers.map((x) => (x.xref === l.xref ? { ...x, locked: !l.locked } : x)) }), rollback: load })
  const reorder = (order: number[]) => {
    setData((d) => d && { ...d, order: order.map((x) => ({ xref: x, name: d.layers.find((l) => l.xref === x)?.name ?? '', children: [] })) })
    void runServerChange(post('reorder', (tx) => ({ order: order.map(tx) }), dataVersion), { label: 'ly.busy.reorder', rollback: load })
  }
  const move = (i: number, delta: number) => {
    const order = layers.map((r) => r.layer.xref)
    const j = i + delta
    if (j < 0 || j >= order.length) return
    reorder(arrayMove(order, i, j))
  }
  const add = (name: string) => {
    setAdding(false)
    void runServerChange(post('create', { name, on: true }), { label: 'ly.busy.add', success: t('ly.added', { name }) })
  }
  const remove = async (l: LayerInfo) => {
    if (blockedByPendingEdits()) return
    const ok = await ask({ title: t('ly.deleteTitle', { name: l.name }), body: t('ly.deleteBody'), confirm: t('ly.delete'), danger: true })
    if (ok) void runServerChange(post('delete', (tx) => ({ xref: tx(l.xref), remove_content: true }), dataVersion), { label: 'ly.busy.delete', contentChanged: true })
  }
  const merge = async () => {
    const list = layers.filter((r) => picked.has(r.layer.xref)).map((r) => r.layer)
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
  const pickImport = async (file: File | undefined) => {
    if (!file || blockedByPendingEdits()) return
    try {
      s.setServerBusy(t('ly.busy.upload'))
      const [up] = await uploadFiles([file])
      setImporting({ fileId: up.file_id, name: file.name.replace(/\.[^.]+$/, '') })
    } catch (e) {
      s.notify('error', errorText(e))
    } finally {
      s.setServerBusy(null)
    }
  }
  const runImport = (name: string, where: 'current' | 'all') => {
    const imp = importing
    setImporting(null)
    if (!imp) return
    void runServerChange(post('import', { source_file_id: imp.fileId, layer_name: name || imp.name, target_pages: where === 'all' ? 'all' : String(currentPage), source_pages: '1', position: 'fit', on: true }), {
      label: 'ly.busy.import',
      contentChanged: true,
      success: t('ly.imported', { name: name || imp.name }),
    })
  }

  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 5 } }), useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }))
  const onDragEnd = (e: DragEndEvent) => {
    const { active, over } = e
    if (!over || active.id === over.id) return
    const order = layers.map((r) => r.layer.xref)
    reorder(arrayMove(order, order.indexOf(Number(active.id)), order.indexOf(Number(over.id))))
  }

  // A new version of the document renumbers layers: drop the selection.
  const [prevFile, setPrevFile] = useState(fileId)
  if (prevFile !== fileId) {
    setPrevFile(fileId)
    setPicked(new Set())
  }

  return (
    <div className="flex min-h-full flex-col text-sm">
      <PanelTitle title={t('ly.title')} count={layers.length}>
        <button type="button" className={iconBtn} aria-label={t('ly.add')} title={t('ly.add')} onClick={() => setAdding(true)}>
          <Plus size={15} />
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
          <InlineEdit value={t('ly.newName')} label={t('ly.add')} onSave={add} onCancel={() => setAdding(false)} />
        </div>
      )}
      {importing && <ImportForm name={importing.name} onCancel={() => setImporting(null)} onRun={runImport} />}

      {error ? (
        <PanelError text={t('ly.loadFailed', { error })} onRetry={load} />
      ) : !data ? (
        <PanelLoading />
      ) : !layers.length ? (
        <PanelEmpty icon={<LayersIcon size={18} />} text={t('ly.empty')}>
          <button type="button" className={smallBtn} onClick={() => setAdding(true)}>
            <Plus size={13} /> {t('ly.add')}
          </button>
        </PanelEmpty>
      ) : (
        <>
          {!flat && <p className="px-3 pt-2 text-[11px] text-neutral-500">{t('ly.nestedNote')}</p>}
          <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={onDragEnd} modifiers={[restrictToVerticalAxis]}>
            <SortableContext items={layers.map((r) => r.layer.xref)} strategy={verticalListSortingStrategy} disabled={!flat}>
              <ul className="py-1">
                {rows.map((r) =>
                  r.layer ? (
                    <LayerRow
                      key={r.key}
                      layer={r.layer}
                      depth={r.depth}
                      draggable={flat}
                      on={isOn(r.layer)}
                      modified={overrides[ocId(r.layer.xref)] !== undefined && overrides[ocId(r.layer.xref)] !== r.layer.on}
                      picked={picked.has(r.layer.xref)}
                      renaming={renaming === r.layer.xref}
                      index={layers.findIndex((x) => x.layer.xref === r.layer!.xref)}
                      count={layers.length}
                      onToggle={() => toggle(r.layer!)}
                      onPick={() =>
                        setPicked((p) => {
                          const n = new Set(p)
                          if (n.has(r.layer!.xref)) n.delete(r.layer!.xref)
                          else n.add(r.layer!.xref)
                          return n
                        })
                      }
                      onRename={(name) => (name === null ? setRenaming(r.layer!.xref) : rename(r.layer!, name))}
                      onCancelRename={() => setRenaming(null)}
                      onLock={() => lock(r.layer!)}
                      onMove={(d) => move(layers.findIndex((x) => x.layer.xref === r.layer!.xref), d)}
                      onDelete={() => void remove(r.layer!)}
                    />
                  ) : (
                    <li key={r.key} className="px-3 py-1 text-[11px] font-semibold text-neutral-500" style={{ paddingInlineStart: 12 + r.depth * 14 }}>
                      {r.label || t('ly.group')}
                    </li>
                  ),
                )}
              </ul>
            </SortableContext>
          </DndContext>
          {picked.size >= 2 && (
            <div className="mx-3 mb-2 flex items-center gap-2 rounded-md bg-brand-50 px-2 py-1.5 text-xs dark:bg-brand-950/30">
              <span className="flex-1">{t('ly.picked', { count: picked.size })}</span>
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

function LayerRow({
  layer,
  depth,
  draggable,
  on,
  modified,
  picked,
  renaming,
  index,
  count,
  onToggle,
  onPick,
  onRename,
  onCancelRename,
  onLock,
  onMove,
  onDelete,
}: {
  layer: LayerInfo
  depth: number
  draggable: boolean
  on: boolean
  modified: boolean
  picked: boolean
  renaming: boolean
  index: number
  count: number
  onToggle: () => void
  onPick: () => void
  onRename: (name: string | null) => void
  onCancelRename: () => void
  onLock: () => void
  onMove: (delta: number) => void
  onDelete: () => void
}) {
  const t = useT()
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({ id: layer.xref, disabled: !draggable })
  return (
    <li ref={setNodeRef} style={{ transform: CSS.Transform.toString(transform), transition, paddingInlineStart: 4 + depth * 14 }} className={clsx('group flex items-center gap-1 pe-2 hover:bg-neutral-50 dark:hover:bg-neutral-900', isDragging && 'relative z-10 bg-white shadow-lg dark:bg-neutral-800')}>
      {draggable ? (
        <button type="button" {...attributes} {...listeners} aria-label={t('ly.dragHandle', { name: layer.name })} className={clsx(iconBtn, 'size-6 cursor-grab touch-none active:cursor-grabbing')}>
          <GripVertical size={13} />
        </button>
      ) : (
        <span className="w-6" />
      )}
      <button type="button" aria-pressed={on} aria-label={on ? t('ly.hide', { name: layer.name }) : t('ly.show', { name: layer.name })} title={layer.locked ? t('ly.lockedHint') : on ? t('ly.hideShort') : t('ly.showShort')} onClick={onToggle} className={clsx(iconBtn, 'size-6', !on && 'text-neutral-300 dark:text-neutral-600', layer.locked && 'cursor-not-allowed')}>
        {on ? <Eye size={14} /> : <EyeOff size={14} />}
      </button>
      <input type="checkbox" checked={picked} onChange={onPick} aria-label={t('ly.pick', { name: layer.name })} className={clsx('shrink-0 accent-brand-600', !picked && 'opacity-0 focus-visible:opacity-100 group-hover:opacity-100')} />
      <div className="min-w-0 flex-1 py-1.5">
        {renaming ? (
          <InlineEdit value={layer.name} label={t('ly.rename')} onSave={(v) => onRename(v)} onCancel={onCancelRename} />
        ) : (
          <button type="button" className="block w-full truncate text-start text-xs" onDoubleClick={() => onRename(null)} title={layer.pages.length ? t('ly.onPages', { pages: layer.pages.slice(0, 12).join(', ') + (layer.pages.length > 12 ? '…' : '') }) : t('ly.noContent')}>
            <span className={clsx(!on && 'text-neutral-400')}>{layer.name}</span>
            {modified && <span className="ms-1 text-[10px] text-sky-600 dark:text-sky-400">•</span>}
          </button>
        )}
      </div>
      <button type="button" aria-pressed={layer.locked} aria-label={layer.locked ? t('ly.unlock', { name: layer.name }) : t('ly.lock', { name: layer.name })} title={layer.locked ? t('ly.unlockShort') : t('ly.lockShort')} onClick={onLock} className={clsx(iconBtn, 'size-6', !layer.locked && 'opacity-0 focus-visible:opacity-100 group-hover:opacity-100')}>
        {layer.locked ? <Lock size={12} /> : <LockOpen size={12} />}
      </button>
      <PopoverButton label={t('ly.options')} icon={<Ellipsis size={14} />} align="right" panelClassName="w-48 p-1.5">
        {(close) => (
          <div role="menu" className="flex flex-col">
            <button type="button" role="menuitem" className={menuRow} onClick={() => (close(), onRename(null))}>
              <Pencil size={14} /> {t('ly.rename')}
            </button>
            <button type="button" role="menuitem" className={menuRow} disabled={!draggable || index <= 0} onClick={() => (close(), onMove(-1))}>
              <ArrowUp size={14} /> {t('ly.moveUp')}
            </button>
            <button type="button" role="menuitem" className={menuRow} disabled={!draggable || index >= count - 1} onClick={() => (close(), onMove(1))}>
              <ArrowDown size={14} /> {t('ly.moveDown')}
            </button>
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

function ImportForm({ name, onCancel, onRun }: { name: string; onCancel: () => void; onRun: (name: string, where: 'current' | 'all') => void }) {
  const t = useT()
  const [n, setN] = useState(name)
  const [where, setWhere] = useState<'current' | 'all'>('current')
  return (
    <form
      className="space-y-2 border-b border-neutral-100 bg-neutral-50 px-3 py-2 text-xs dark:border-neutral-800/70 dark:bg-neutral-900"
      onSubmit={(e) => {
        e.preventDefault()
        onRun(n.trim(), where)
      }}
    >
      <label className="block">
        <span className="mb-1 block font-medium">{t('ly.importName')}</span>
        <input value={n} onChange={(e) => setN(e.target.value)} onKeyDown={(e) => e.stopPropagation()} className={clsx(inputCls, 'h-7 py-0 text-xs')} autoFocus />
      </label>
      <fieldset className="flex gap-3">
        <legend className="sr-only">{t('ly.importWhere')}</legend>
        <label className="flex items-center gap-1">
          <input type="radio" checked={where === 'current'} onChange={() => setWhere('current')} className="accent-brand-600" /> {t('ly.currentPage')}
        </label>
        <label className="flex items-center gap-1">
          <input type="radio" checked={where === 'all'} onChange={() => setWhere('all')} className="accent-brand-600" /> {t('ly.allPages')}
        </label>
      </fieldset>
      <div className="flex justify-end gap-1">
        <button type="button" className="rounded px-2 py-1 hover:bg-neutral-200 dark:hover:bg-neutral-800" onClick={onCancel}>
          {t('common.cancel')}
        </button>
        <button type="submit" className="rounded bg-brand-600 px-2 py-1 font-medium text-white hover:bg-brand-700">
          {t('ly.importRun')}
        </button>
      </div>
    </form>
  )
}
