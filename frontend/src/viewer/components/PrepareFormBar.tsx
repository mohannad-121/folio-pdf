/**
 * Prepare Form: the contextual toolbar row. Field palette (click to pick, or drag onto a page),
 * arrange tools for the selection, duplicate across pages, tab order, auto-detect, form data
 * export / import and the links to distribute the form and collect its responses. Also owns the
 * designer's keyboard (arrows nudge, Delete removes, Ctrl+D copies, Esc clears).
 */
import clsx from 'clsx'
import {
  AlignCenterHorizontal,
  AlignCenterVertical,
  AlignEndHorizontal,
  AlignEndVertical,
  AlignHorizontalSpaceAround,
  AlignStartHorizontal,
  AlignStartVertical,
  AlignVerticalSpaceAround,
  CopyPlus,
  Database,
  Eye,
  ListOrdered,
  Scaling,
  Share2,
  Sheet,
  Trash2,
  Wand2,
} from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useNavigate } from 'react-router-dom'
import { downloadUrl, uploadFiles } from '../../lib/api'
import { useT, type MessageKey } from '../../lib/i18n'
import { handleGatingError } from '../../lib/upgrade'
import { blockedByPendingEdits, errorText, openOutput, runServerChange } from '../docSwap'
import {
  acceptProposals,
  arrangeSelected,
  copySelectedBelow,
  currentDesignFields,
  deleteFields,
  detectFields,
  duplicateNewFields,
  FIELD_KINDS,
  formsPro,
  nudgeSelected,
  proposalsFrom,
  useDesignFields,
  type ArrangeAction,
} from '../formDesign'
import { useViewer } from '../store'
import type { DesignKind } from '../types'
import { parsePageSpec } from './prepareUtil'
import { FIELD_DND_TYPE, KIND_ICONS } from './fieldKinds'
import { MenuSection, PopoverButton } from './Popover'
import { inputCls } from './ui'

const btn = 'inline-flex h-7 shrink-0 items-center gap-1 rounded-md border border-neutral-300 px-2 hover:bg-neutral-50 disabled:cursor-not-allowed disabled:opacity-40 dark:border-neutral-600 dark:hover:bg-neutral-800'
const menuBtn = 'flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-start hover:bg-neutral-100 disabled:opacity-40 dark:hover:bg-neutral-800'

export default function PrepareFormBar({ row }: { row: string }) {
  const t = useT()
  const navigate = useNavigate()
  const tool = useViewer((s) => s.prepareTool)
  const sel = useViewer((s) => s.fieldSel)
  const view = useViewer((s) => s.prepareView)
  const proposals = useViewer((s) => s.proposals)
  const details = useViewer((s) => s.fieldDetails)
  const tabDraft = useViewer((s) => s.tabDraft)
  const fields = useDesignFields()
  const [detecting, setDetecting] = useState(false)
  const importRef = useRef<HTMLInputElement>(null)
  usePrepareKeys()

  const s = useViewer.getState
  const live = fields.filter((f) => !f.deleted)
  const nSel = sel.length
  const arrange = (a: ArrangeAction) => () => arrangeSelected(a)

  const detect = async () => {
    const st = s()
    if (!st.fileId) return
    setDetecting(true)
    try {
      const r = await detectFields(st.fileId, st.password)
      const props = proposalsFrom(r)
      st.setDesign({ proposals: props, prepareView: 'design' })
      st.notify(props.length ? 'info' : 'warning', props.length ? t('fd.detected', { count: props.length }) : t('fd.detectedNone'))
      for (const w of r.warnings ?? []) st.notify('warning', w)
    } catch (e) {
      if (!handleGatingError(e)) st.notify('error', errorText(e))
    } finally {
      setDetecting(false)
    }
  }

  const exportData = async (format: string) => {
    const st = s()
    if (!st.fileId) return
    if (st.ops.some((p) => p.op.type === 'form_value')) st.notify('warning', t('fd.exportUsesSaved'))
    try {
      const r = await formsPro('export', { file_id: st.fileId, password: st.password ?? null, format })
      const out = r.outputs[0]
      if (out) openOutput(downloadUrl(out), true, out.name)
    } catch (e) {
      if (!handleGatingError(e)) st.notify('error', errorText(e))
    }
  }

  const importData = async (file: File | undefined) => {
    if (!file) return
    if (blockedByPendingEdits()) return
    try {
      const [up] = await uploadFiles([file])
      await runServerChange((fid, pw) => formsPro('import', { file_id: fid, password: pw ?? null, data_file_id: up.file_id }), {
        label: 'fd.busy.import',
        success: (r) => t('fd.imported', { count: Number(r.data?.filled ?? 0) }),
      })
    } catch (e) {
      if (!handleGatingError(e)) s().notify('error', errorText(e))
    }
  }

  const applyTabOrder = async (mode: 'rows' | 'columns' | 'structure') => {
    await runServerChange((fid, pw) => formsPro('tab-order', { file_id: fid, password: pw ?? null, mode, pages: 'all' }), { label: 'fd.busy.tabOrder', success: t('fd.tabOrderSaved') })
  }

  const applyDraft = async () => {
    const st = s()
    const pages = Object.entries(st.tabDraft).filter(([, keys]) => keys.length)
    if (!pages.length || blockedByPendingEdits()) return
    const byKey = new Map(currentDesignFields().map((f) => [f.key, f.origName]))
    for (const [page, keys] of pages) {
      const order = Array.from(new Set(keys.map((k) => byKey.get(k)).filter((n): n is string => !!n)))
      const r = await runServerChange((fid, pw) => formsPro('tab-order', { file_id: fid, password: pw ?? null, mode: 'explicit', pages: page, order }), { label: 'fd.busy.tabOrder' })
      if (!r) return
    }
    useViewer.getState().setDesign({ tabDraft: {} })
    useViewer.getState().notify('success', t('fd.tabOrderSaved'))
  }

  const draftCount = Object.values(tabDraft).reduce((a, k) => a + k.length, 0)

  return (
    <div className={row}>
      <input ref={importRef} type="file" accept=".fdf,.xfdf,.xml,.csv,.json,.txt" className="hidden" onChange={(e) => void importData(e.target.files?.[0]).finally(() => (e.target.value = ''))} />
      {/* palette */}
      <div role="toolbar" aria-label={t('fd.palette')} className="flex shrink-0 items-center gap-0.5 rounded-md border border-neutral-200 p-0.5 dark:border-neutral-700">
        {FIELD_KINDS.map((k) => (
          <PaletteItem key={k} kind={k} active={tool === k} label={t(`fd.kind.${k}` as MessageKey)} />
        ))}
      </div>

      {view === 'design' ? (
        <>
          {/* arrange */}
          <div role="group" aria-label={t('fd.arrange')} className="flex shrink-0 items-center gap-0.5">
            <Tool label={t('fd.alignLeft')} disabled={nSel < 2} onClick={arrange('align-left')} icon={<AlignStartVertical size={15} />} />
            <Tool label={t('fd.alignCenterH')} disabled={nSel < 2} onClick={arrange('align-center-h')} icon={<AlignCenterVertical size={15} />} />
            <Tool label={t('fd.alignRight')} disabled={nSel < 2} onClick={arrange('align-right')} icon={<AlignEndVertical size={15} />} />
            <Tool label={t('fd.alignTop')} disabled={nSel < 2} onClick={arrange('align-top')} icon={<AlignStartHorizontal size={15} />} />
            <Tool label={t('fd.alignCenterV')} disabled={nSel < 2} onClick={arrange('align-center-v')} icon={<AlignCenterHorizontal size={15} />} />
            <Tool label={t('fd.alignBottom')} disabled={nSel < 2} onClick={arrange('align-bottom')} icon={<AlignEndHorizontal size={15} />} />
            <Tool label={t('fd.distributeH')} disabled={nSel < 3} onClick={arrange('distribute-h')} icon={<AlignHorizontalSpaceAround size={15} />} />
            <Tool label={t('fd.distributeV')} disabled={nSel < 3} onClick={arrange('distribute-v')} icon={<AlignVerticalSpaceAround size={15} />} />
            <PopoverButton label={t('fd.sameSize')} icon={<Scaling size={15} />} panelClassName="w-48 p-1.5">
              {(close) => (
                <div className="flex flex-col">
                  {(['same-width', 'same-height', 'same-size'] as const).map((a) => (
                    <button
                      key={a}
                      type="button"
                      disabled={nSel < 2}
                      className={menuBtn}
                      onClick={() => {
                        arrangeSelected(a)
                        close()
                      }}
                    >
                      {t(a === 'same-width' ? 'fd.sameWidth' : a === 'same-height' ? 'fd.sameHeight' : 'fd.sameBoth')}
                    </button>
                  ))}
                  {nSel < 2 && <p className="px-2 py-1 text-[11px] text-neutral-400">{t('fd.selectTwo')}</p>}
                </div>
              )}
            </PopoverButton>
            <DuplicateButton disabled={nSel === 0} />
            <Tool label={t('fd.delete')} disabled={nSel === 0} onClick={() => deleteFields(s().fieldSel)} icon={<Trash2 size={15} />} />
          </div>

          <button type="button" className={btn} onClick={() => s().setDesign({ prepareView: 'taborder', fieldSel: [], prepareTool: null })} title={t('fd.tabOrderHint')}>
            <ListOrdered size={14} /> {t('fd.tabOrder')}
          </button>
          <button type="button" className={btn} onClick={() => void detect()} disabled={detecting}>
            <Wand2 size={14} /> {detecting ? t('fd.detecting') : t('fd.autoDetect')}
          </button>
          {proposals.length > 0 && (
            <span className="flex shrink-0 items-center gap-1 rounded-md bg-amber-50 px-1.5 py-0.5 text-amber-800 dark:bg-amber-950/50 dark:text-amber-200">
              {t('fd.proposals', { count: proposals.length })}
              <button type="button" className="rounded px-1 font-medium hover:bg-amber-100 dark:hover:bg-amber-900/50" onClick={() => s().notify('success', t('fd.accepted', { count: acceptProposals(proposals.map((p) => p.id)) }))}>
                {t('fd.acceptAll')}
              </button>
              <button type="button" className="rounded px-1 hover:bg-amber-100 dark:hover:bg-amber-900/50" onClick={() => s().setDesign({ proposals: [] })}>
                {t('fd.rejectAll')}
              </button>
            </span>
          )}
        </>
      ) : (
        <>
          <span className="shrink-0 font-medium">{t('fd.tabOrder')}</span>
          <button type="button" className={btn} onClick={() => void applyTabOrder('rows')}>
            {t('fd.orderRows')}
          </button>
          <button type="button" className={btn} onClick={() => void applyTabOrder('columns')}>
            {t('fd.orderColumns')}
          </button>
          <button type="button" className={btn} onClick={() => void applyTabOrder('structure')}>
            {t('fd.orderStructure')}
          </button>
          <button type="button" className={clsx(btn, draftCount && 'border-brand-500 bg-brand-600 text-white hover:bg-brand-700')} disabled={!draftCount} onClick={() => void applyDraft()}>
            {t('fd.applyOrder', { count: draftCount })}
          </button>
          <button type="button" className={btn} disabled={!draftCount} onClick={() => s().setDesign({ tabDraft: {} })}>
            {t('common.reset')}
          </button>
          <button type="button" className={btn} onClick={() => s().setDesign({ prepareView: 'design', tabDraft: {} })}>
            {t('common.done')}
          </button>
          <span className="truncate text-neutral-400">{t('fd.tabOrderHint')}</span>
        </>
      )}

      <PopoverButton label={t('fd.data')} icon={<Database size={15} />} panelClassName="w-60 p-1.5">
        {(close) => (
          <div className="flex flex-col">
            <MenuSection title={t('fd.exportData')}>
              {['fdf', 'xfdf', 'xml', 'csv', 'json'].map((f) => (
                <button
                  key={f}
                  type="button"
                  className={menuBtn}
                  disabled={!details.fields.length}
                  onClick={() => {
                    close()
                    void exportData(f)
                  }}
                >
                  {f.toUpperCase()}
                </button>
              ))}
            </MenuSection>
            <MenuSection title={t('fd.importData')}>
              <button
                type="button"
                className={menuBtn}
                disabled={!details.fields.length}
                onClick={() => {
                  close()
                  importRef.current?.click()
                }}
              >
                {t('fd.importFile')}
              </button>
            </MenuSection>
            <MenuSection title={t('fd.responses')}>
              <button
                type="button"
                className={menuBtn}
                onClick={() => {
                  close()
                  // Responses come back from a shared link: share the saved form so recipients
                  // can fill it in, then collect the returned copies with Form responses.
                  if (blockedByPendingEdits()) return
                  const fid = s().fileId
                  if (fid) navigate(`/tools/share?file=${encodeURIComponent(fid)}`)
                }}
              >
                <Share2 size={14} /> {t('fd.distribute')}
              </button>
              <button
                type="button"
                className={menuBtn}
                onClick={() => {
                  close()
                  navigate('/tools/form-responses')
                }}
              >
                <Sheet size={14} /> {t('fd.collect')}
              </button>
            </MenuSection>
          </div>
        )}
      </PopoverButton>
      <button type="button" className={btn} onClick={() => s().setMode('forms')} title={t('fd.previewHint')}>
        <Eye size={14} /> {t('fd.preview')}
      </button>
      <span className="truncate text-neutral-400">
        {view === 'taborder' ? '' : tool ? t('fd.hintPlace') : nSel ? t('fd.hintSelected', { count: nSel }) : live.length ? t('fd.hintIdle') : t('fd.hintEmpty')}
      </span>
    </div>
  )
}

function Tool({ label, icon, onClick, disabled }: { label: string; icon: ReactNode; onClick: () => void; disabled?: boolean }) {
  return (
    <button type="button" aria-label={label} data-tip={label} data-tip-side="bottom" disabled={disabled} onClick={onClick} className="v-tip relative grid h-7 w-7 shrink-0 place-items-center rounded-md text-neutral-600 hover:bg-neutral-200/70 disabled:cursor-not-allowed disabled:opacity-35 dark:text-neutral-300 dark:hover:bg-neutral-700">
      {icon}
    </button>
  )
}

function PaletteItem({ kind, active, label }: { kind: DesignKind; active: boolean; label: string }) {
  return (
    <button
      type="button"
      draggable
      aria-pressed={active}
      aria-label={label}
      data-tip={label}
      data-tip-side="bottom"
      onDragStart={(e) => {
        e.dataTransfer.setData(FIELD_DND_TYPE, kind)
        e.dataTransfer.effectAllowed = 'copy'
      }}
      onClick={() => {
        const s = useViewer.getState()
        s.setDesign({ prepareTool: active ? null : kind, prepareView: 'design' })
      }}
      className={clsx('v-tip relative grid h-6 w-7 place-items-center rounded [&>svg]:size-3.5', active ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-900/50 dark:text-emerald-200' : 'hover:bg-neutral-100 dark:hover:bg-neutral-800')}
    >
      {KIND_ICONS[kind]}
    </button>
  )
}

function DuplicateButton({ disabled }: { disabled: boolean }) {
  const t = useT()
  const count = useViewer((s) => s.info?.page_count ?? 1)
  const [spec, setSpec] = useState('all')
  const run = async (close: () => void) => {
    const s = useViewer.getState()
    const pages = parsePageSpec(spec, count)
    if (!pages.length) {
      s.notify('warning', t('fd.badPages'))
      return
    }
    close()
    const sel = currentDesignFields().filter((f) => s.fieldSel.includes(f.key) && !f.deleted)
    const fresh = sel.filter((f) => f.source === 'new')
    const saved = sel.filter((f) => f.source === 'existing')
    let n = fresh.length ? duplicateNewFields(fresh.map((f) => f.key), pages) : 0
    if (saved.length) {
      if (blockedByPendingEdits()) return
      for (const f of saved) {
        const r = await runServerChange((fid, pw) => formsPro('duplicate', { file_id: fid, password: pw ?? null, field: f.origName, pages: pages.join(',') }), { label: 'fd.busy.duplicate' })
        if (!r) return
        n += Number(r.data?.created ?? 0)
      }
    }
    s.notify('success', t('fd.duplicated', { count: n }))
  }
  return (
    <PopoverButton label={t('fd.duplicate')} icon={<CopyPlus size={15} />} panelClassName="w-64 p-3">
      {(close) => (
        <form
          className="flex flex-col gap-2"
          onSubmit={(e) => {
            e.preventDefault()
            void run(close)
          }}
        >
          <label className="flex flex-col gap-1">
            <span className="font-medium">{t('fd.duplicatePages')}</span>
            <input className={clsx(inputCls, 'h-7 text-xs')} value={spec} onChange={(e) => setSpec(e.target.value)} placeholder="all, 2-4, 6" />
          </label>
          <p className="text-[11px] text-neutral-500">{t('fd.duplicateHint')}</p>
          <div className="flex gap-1.5">
            <button type="submit" disabled={disabled} className="flex-1 rounded-md bg-brand-600 px-2 py-1 font-medium text-white hover:bg-brand-700 disabled:opacity-40">
              {t('fd.duplicate')}
            </button>
            <button
              type="button"
              disabled={disabled}
              className="flex-1 rounded-md border border-neutral-300 px-2 py-1 hover:bg-neutral-50 disabled:opacity-40 dark:border-neutral-600 dark:hover:bg-neutral-800"
              onClick={() => {
                close()
                copySelectedBelow()
              }}
            >
              {t('fd.copyBelow')}
            </button>
          </div>
        </form>
      )}
    </PopoverButton>
  )
}

/** Designer keyboard: runs before the viewer's own shortcuts (capture phase). */
function usePrepareKeys() {
  useEffect(() => {
    let lastNudge = 0
    const onKey = (e: KeyboardEvent) => {
      const s = useViewer.getState()
      if (s.mode !== 'prepare' || s.dialog) return
      const t = e.target as HTMLElement | null
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return
      if (document.querySelector('[role="dialog"][aria-modal="true"]')) return
      const mod = e.ctrlKey || e.metaKey
      if (e.key === 'Escape') {
        if (s.prepareTool || s.fieldSel.length || s.prepareView === 'taborder') {
          e.preventDefault()
          s.setDesign({ prepareTool: null, fieldSel: [], prepareView: s.prepareView === 'taborder' ? 'design' : s.prepareView, tabDraft: s.prepareView === 'taborder' ? {} : s.tabDraft })
        }
        return
      }
      if (mod && e.key.toLowerCase() === 'a' && !e.shiftKey) {
        e.preventDefault()
        s.setDesign({ fieldSel: currentDesignFields().filter((f) => !f.deleted && f.page === s.currentPage).map((f) => f.key) })
        return
      }
      if (!s.fieldSel.length) return
      if (e.key === 'Delete' || e.key === 'Backspace') {
        e.preventDefault()
        deleteFields(s.fieldSel)
        return
      }
      if (mod && e.key.toLowerCase() === 'd') {
        e.preventDefault()
        copySelectedBelow()
        return
      }
      const step = e.shiftKey ? 10 : 1
      const d: Record<string, [number, number]> = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }
      const v = d[e.key]
      if (v && !mod && !e.altKey) {
        e.preventDefault()
        const now = Date.now()
        // Held-down arrows join one undo step.
        nudgeSelected(v[0], v[1], e.repeat || now - lastNudge < 400)
        lastNudge = now
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [])
}
