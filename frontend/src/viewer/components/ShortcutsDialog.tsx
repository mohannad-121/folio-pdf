/**
 * Keyboard shortcuts: every viewer command with its keys. Click a key (or "+") to record a new
 * one; conflicts are shown before anything is reassigned. Reset per command or all, and export /
 * import the bindings as JSON. Fixed keys (navigation, text style, tabs) are listed read-only.
 */
import clsx from 'clsx'
import { Download, Plus, RotateCcw, Upload, X } from 'lucide-react'
import { useMemo, useRef, useState } from 'react'
import { useT, type MessageKey } from '../../lib/i18n'
import {
  BROWSER_RESERVED,
  COMMANDS,
  FIXED_SHORTCUTS,
  comboFromEvent,
  effectiveKeys,
  exportBindings,
  findConflict,
  formatCombo,
  useShortcuts,
  type CommandId,
} from '../shortcuts'
import { useViewer } from '../store'
import { Dialog, btnCls, inputCls } from './ui'

const GROUPS: { id: string; label: MessageKey }[] = [
  { id: 'file', label: 'sc.group.file' },
  { id: 'edit', label: 'sc.group.edit' },
  { id: 'navigation', label: 'sc.group.navigation' },
  { id: 'view', label: 'sc.group.view' },
  { id: 'tools', label: 'sc.group.tools' },
  { id: 'text', label: 'sc.group.text' },
  { id: 'tabs', label: 'sc.group.tabs' },
  { id: 'help', label: 'sc.group.help' },
]

/** A recording in progress: which command, and which of its keys is being replaced (or added). */
interface Recording {
  id: CommandId
  index: number | null
}

interface Pending {
  id: CommandId
  index: number | null
  combo: string
  message: string
  canReplace: boolean
}

export default function ShortcutsDialog({ onClose }: { onClose: () => void }) {
  const t = useT()
  const overrides = useShortcuts((s) => s.overrides)
  const sc = useShortcuts.getState
  const [q, setQ] = useState('')
  const [rec, setRec] = useState<Recording | null>(null)
  const [pending, setPending] = useState<Pending | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)

  const query = q.trim().toLowerCase()
  const rows = useMemo(() => {
    const match = (label: string, keys: string[]) => !query || label.toLowerCase().includes(query) || keys.some((k) => k.toLowerCase().includes(query) || formatCombo(k).toLowerCase().includes(query))
    return GROUPS.map((g) => ({
      ...g,
      commands: COMMANDS.filter((c) => c.group === g.id && match(t(c.label), effectiveKeys(c.id, overrides))),
      fixed: FIXED_SHORTCUTS.filter((f) => f.group === g.id && match(t(f.label), f.keys)),
    })).filter((g) => g.commands.length || g.fixed.length)
  }, [query, overrides, t])

  const commit = (id: CommandId, index: number | null, combo: string) => {
    sc().assign(id, combo, index ?? undefined)
    setPending(null)
    setRec(null)
  }

  const onRecordKey = (e: React.KeyboardEvent, r: Recording) => {
    // Keep the key away from the dialog (Esc closes it) and from the viewer shortcuts.
    e.preventDefault()
    e.stopPropagation()
    e.nativeEvent.stopImmediatePropagation()
    if (e.key === 'Escape') {
      setRec(null)
      return
    }
    if ((e.key === 'Backspace' || e.key === 'Delete') && !e.ctrlKey && !e.metaKey && !e.altKey && !e.shiftKey) {
      if (r.index !== null) sc().setKeys(r.id, effectiveKeys(r.id).filter((_, i) => i !== r.index))
      setRec(null)
      return
    }
    if (e.key === 'Tab' && !e.ctrlKey && !e.altKey) {
      setRec(null)
      return
    }
    const combo = comboFromEvent(e.nativeEvent)
    if (!combo) return // a modifier on its own: wait for the key
    const mine = effectiveKeys(r.id)
    if (mine.includes(combo) && (r.index === null || mine[r.index] !== combo)) {
      setRec(null)
      return
    }
    const conflict = findConflict(combo, r.id)
    if (conflict?.kind === 'fixed') {
      setPending({ ...r, combo, message: t('sc.conflictFixed', { key: formatCombo(combo), name: t(conflict.label) }), canReplace: false })
      return
    }
    if (conflict?.kind === 'command') {
      setPending({ ...r, combo, message: t('sc.conflict', { key: formatCombo(combo), name: t(conflict.label) }), canReplace: true })
      return
    }
    if (BROWSER_RESERVED.has(combo) && !window.folioDesktop) {
      setPending({ ...r, combo, message: t('sc.reserved', { key: formatCombo(combo) }), canReplace: true })
      return
    }
    commit(r.id, r.index, combo)
  }

  const doExport = () => {
    const blob = new Blob([exportBindings()], { type: 'application/json' })
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = 'folio-shortcuts.json'
    a.click()
    setTimeout(() => URL.revokeObjectURL(a.href), 1000)
  }
  const doImport = async (file: File | undefined) => {
    if (!file) return
    const notify = useViewer.getState().notify
    try {
      const ok = sc().importBindings(JSON.parse(await file.text()))
      notify(ok ? 'success' : 'error', ok ? t('sc.imported') : t('sc.importFailed'))
    } catch {
      notify('error', t('sc.importFailed'))
    }
  }

  return (
    <Dialog
      title={t('sc.title')}
      onClose={onClose}
      width="max-w-2xl"
      footer={
        <>
          <button type="button" className={clsx(btnCls, 'me-auto')} onClick={() => sc().resetAll()} disabled={!Object.keys(overrides).length}>
            <RotateCcw size={14} /> {t('sc.resetAll')}
          </button>
          <button type="button" className={btnCls} onClick={() => fileRef.current?.click()}>
            <Upload size={14} /> {t('sc.import')}
          </button>
          <button type="button" className={btnCls} onClick={doExport}>
            <Download size={14} /> {t('sc.export')}
          </button>
          <input ref={fileRef} type="file" accept="application/json,.json" className="hidden" onChange={(e) => void doImport(e.target.files?.[0]).then(() => (e.target.value = ''))} />
        </>
      }
    >
      <p className="mb-3 text-sm text-neutral-600 dark:text-neutral-400">{t('sc.desc')}</p>
      <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder={t('sc.filter')} aria-label={t('sc.filter')} className={clsx(inputCls, 'mb-3')} />
      {pending && (
        <div role="alert" className="mb-3 flex flex-wrap items-center gap-2 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:border-amber-700 dark:bg-amber-950/40 dark:text-amber-200">
          <span className="flex-1">{pending.message}</span>
          {pending.canReplace && (
            <button type="button" className="rounded bg-amber-600 px-2 py-0.5 font-medium text-white hover:bg-amber-700" onClick={() => commit(pending.id, pending.index, pending.combo)}>
              {t('sc.replace')}
            </button>
          )}
          <button
            type="button"
            className="rounded px-2 py-0.5 hover:bg-amber-100 dark:hover:bg-amber-900/50"
            onClick={() => {
              setPending(null)
              setRec(null)
            }}
          >
            {t('common.cancel')}
          </button>
        </div>
      )}
      {!rows.length && <p className="py-6 text-center text-sm text-neutral-500">{t('sc.empty')}</p>}
      <div className="flex flex-col gap-4">
        {rows.map((g) => (
          <section key={g.id} aria-labelledby={`sc-g-${g.id}`}>
            <h3 id={`sc-g-${g.id}`} className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-neutral-400">
              {t(g.label)}
            </h3>
            <ul className="divide-y divide-neutral-100 rounded-lg border border-neutral-200 dark:divide-neutral-800 dark:border-neutral-700">
              {g.commands.map((c) => {
                const keys = effectiveKeys(c.id, overrides)
                const custom = !!overrides[c.id]
                const name = t(c.label)
                return (
                  <li key={c.id} className="flex flex-wrap items-center gap-2 px-3 py-1.5 text-sm">
                    <span className="min-w-40 flex-1">
                      {name}
                      {custom && <span className="ms-2 rounded bg-brand-50 px-1 text-[10px] font-medium text-brand-700 dark:bg-brand-900/40 dark:text-brand-200">{t('sc.custom')}</span>}
                    </span>
                    <span className="flex flex-wrap items-center gap-1">
                      {keys.map((k, i) =>
                        rec?.id === c.id && rec.index === i ? (
                          <Recorder key={k} label={t('sc.record', { name })} onKey={(e) => onRecordKey(e, { id: c.id, index: i })} onCancel={() => setRec(null)} t={t} />
                        ) : (
                          <button key={k} type="button" onClick={() => setRec({ id: c.id, index: i })} title={t('sc.record', { name })} aria-label={`${name}: ${formatCombo(k)}. ${t('sc.record', { name })}`} className="rounded-md border border-neutral-300 bg-neutral-50 px-1.5 py-0.5 font-mono text-[11px] text-neutral-700 hover:border-brand-400 hover:bg-white dark:border-neutral-600 dark:bg-neutral-800 dark:text-neutral-200 dark:hover:border-brand-500">
                            {formatCombo(k)}
                          </button>
                        ),
                      )}
                      {!keys.length && rec?.id !== c.id && <span className="text-xs text-neutral-400">{t('sc.none')}</span>}
                      {rec?.id === c.id && rec.index === null ? (
                        <Recorder label={t('sc.addKey', { name })} onKey={(e) => onRecordKey(e, { id: c.id, index: null })} onCancel={() => setRec(null)} t={t} />
                      ) : (
                        keys.length < 4 && (
                          <button type="button" onClick={() => setRec({ id: c.id, index: null })} aria-label={t('sc.addKey', { name })} title={t('sc.addKey', { name })} className="grid size-6 place-items-center rounded-md text-neutral-400 hover:bg-neutral-100 hover:text-neutral-700 dark:hover:bg-neutral-800 dark:hover:text-neutral-200">
                            <Plus size={13} />
                          </button>
                        )
                      )}
                      <button type="button" disabled={!custom} onClick={() => sc().resetOne(c.id)} aria-label={t('sc.resetItem', { name })} title={t('sc.resetItem', { name })} className="grid size-6 place-items-center rounded-md text-neutral-400 hover:bg-neutral-100 hover:text-neutral-700 disabled:invisible dark:hover:bg-neutral-800 dark:hover:text-neutral-200">
                        <RotateCcw size={13} />
                      </button>
                    </span>
                  </li>
                )
              })}
              {g.fixed.map((f) => (
                <li key={f.label} className="flex flex-wrap items-center gap-2 px-3 py-1.5 text-sm text-neutral-600 dark:text-neutral-400">
                  <span className="min-w-40 flex-1">
                    {t(f.label)}
                    <span className="ms-2 rounded bg-neutral-100 px-1 text-[10px] font-medium text-neutral-500 dark:bg-neutral-800">{t('sc.fixed')}</span>
                  </span>
                  <span className="flex flex-wrap items-center gap-1">
                    {f.keys.map((k) => (
                      <kbd key={k} className="rounded-md border border-neutral-200 px-1.5 py-0.5 font-mono text-[11px] dark:border-neutral-700">
                        {formatCombo(k)}
                      </kbd>
                    ))}
                  </span>
                </li>
              ))}
            </ul>
          </section>
        ))}
      </div>
    </Dialog>
  )
}

function Recorder({ label, onKey, onCancel, t }: { label: string; onKey: (e: React.KeyboardEvent) => void; onCancel: () => void; t: ReturnType<typeof useT> }) {
  return (
    <span className="inline-flex items-center gap-1">
      <input
        autoFocus
        readOnly
        value=""
        placeholder={t('sc.pressKeys')}
        aria-label={label}
        aria-describedby="sc-record-hint"
        onKeyDown={onKey}
        onBlur={onCancel}
        className="h-6 w-28 rounded-md border border-brand-500 bg-white px-1.5 text-center font-mono text-[11px] ring-2 ring-brand-500/30 outline-none placeholder:text-brand-600 dark:bg-neutral-900 dark:placeholder:text-brand-300"
      />
      <span id="sc-record-hint" className="sr-only">
        {t('sc.recordHint')}
      </span>
      <button type="button" onMouseDown={(e) => e.preventDefault()} onClick={onCancel} aria-label={t('common.cancel')} className="grid size-5 place-items-center rounded text-neutral-400 hover:text-neutral-700">
        <X size={12} />
      </button>
    </span>
  )
}
