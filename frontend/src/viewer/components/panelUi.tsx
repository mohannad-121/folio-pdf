/** Small building blocks shared by the sidebar panels (comments, layers, attachments, destinations, measurements). */
import clsx from 'clsx'
import { ChevronDown } from 'lucide-react'
import { useCallback, useRef, useState, type ReactNode } from 'react'
import { useT } from '../../lib/i18n'
import { useViewer } from '../store'
import { btnCls, btnDangerCls, btnPrimaryCls, Dialog, Spinner } from './ui'

export function PanelTitle({ title, count, children }: { title: string; count?: number; children?: ReactNode }) {
  return (
    <div className="sticky top-0 z-10 flex items-center gap-1 border-b border-neutral-200 bg-white/95 px-3 py-2 backdrop-blur dark:border-neutral-800 dark:bg-neutral-950/95">
      <h2 className="min-w-0 flex-1 truncate text-xs font-semibold uppercase tracking-wide text-neutral-500 dark:text-neutral-400">
        {title}
        {count != null && <span className="ms-1.5 rounded-full bg-neutral-100 px-1.5 py-px text-[10px] tabular-nums text-neutral-600 dark:bg-neutral-800 dark:text-neutral-300">{count}</span>}
      </h2>
      {children}
    </div>
  )
}

export function Section({ title, count, defaultOpen = true, actions, children }: { title: string; count?: number; defaultOpen?: boolean; actions?: ReactNode; children: ReactNode }) {
  const [open, setOpen] = useState(defaultOpen)
  return (
    <section className="border-b border-neutral-100 dark:border-neutral-800/70">
      <div className="flex items-center gap-1 pe-2">
        <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="flex min-w-0 flex-1 items-center gap-1.5 px-3 py-2 text-start text-[11px] font-semibold uppercase tracking-wide text-neutral-500 hover:text-neutral-800 dark:text-neutral-400 dark:hover:text-neutral-100">
          <ChevronDown size={13} className={clsx('shrink-0 transition-transform motion-reduce:transition-none', !open && '-rotate-90 rtl:rotate-90')} />
          <span className="truncate">{title}</span>
          {count != null && <span className="tabular-nums text-neutral-400">({count})</span>}
        </button>
        {actions}
      </div>
      {open && <div className="pb-2">{children}</div>}
    </section>
  )
}

export function PanelEmpty({ icon, text, children }: { icon?: ReactNode; text: string; children?: ReactNode }) {
  return (
    <div className="flex flex-col items-center gap-2 px-6 py-8 text-center text-xs text-neutral-500 dark:text-neutral-400">
      {icon && <span className="grid size-10 place-items-center rounded-full bg-neutral-100 text-neutral-400 dark:bg-neutral-800">{icon}</span>}
      <p className="max-w-56 leading-relaxed">{text}</p>
      {children}
    </div>
  )
}

export function PanelLoading() {
  const t = useT()
  return (
    <div className="flex items-center justify-center gap-2 p-6 text-xs text-neutral-500" role="status">
      <Spinner /> {t('pn.loading')}
    </div>
  )
}

export function PanelError({ text, onRetry }: { text: string; onRetry: () => void }) {
  const t = useT()
  return (
    <PanelEmpty text={text}>
      <button type="button" className={clsx(btnCls, 'h-7 px-2 text-xs')} onClick={onRetry}>
        {t('pn.retry')}
      </button>
    </PanelEmpty>
  )
}

/** Busy line shown while a server-side change (save as a new version) runs. */
export function BusyBar() {
  const busy = useViewer((s) => s.serverBusy)
  if (!busy) return null
  return (
    <div className="flex items-center gap-2 border-b border-brand-100 bg-brand-50 px-3 py-1.5 text-[11px] text-brand-800 dark:border-brand-900/50 dark:bg-brand-950/40 dark:text-brand-200" role="status" aria-live="polite">
      <Spinner className="h-3 w-3" /> <span className="truncate">{busy}</span>
    </div>
  )
}

/** Shown in panels whose actions save a new version while there are unsaved edits. */
export function DirtyNotice() {
  const t = useT()
  const dirty = useViewer((s) => s.ops.length + s.newFields.length)
  if (!dirty) return null
  return <p className="border-b border-amber-200 bg-amber-50 px-3 py-1.5 text-[11px] text-amber-900 dark:border-amber-900/60 dark:bg-amber-950/40 dark:text-amber-200">{t('srv.dirtyNotice')}</p>
}


export interface ConfirmOptions {
  title: string
  body: ReactNode
  confirm: string
  danger?: boolean
}

/** Promise-based confirmation dialog: `const [dialog, ask] = useConfirm(); if (await ask({...})) ...` */
export function useConfirm(): [ReactNode, (o: ConfirmOptions) => Promise<boolean>] {
  const t = useT()
  const [opts, setOpts] = useState<ConfirmOptions | null>(null)
  const resolver = useRef<((b: boolean) => void) | null>(null)
  const ask = useCallback((o: ConfirmOptions) => {
    resolver.current?.(false)
    setOpts(o)
    return new Promise<boolean>((resolve) => {
      resolver.current = resolve
    })
  }, [])
  const done = (b: boolean) => {
    resolver.current?.(b)
    resolver.current = null
    setOpts(null)
  }
  const node = opts ? (
    <Dialog
      title={opts.title}
      onClose={() => done(false)}
      width="max-w-sm"
      footer={
        <>
          <button type="button" className={btnCls} onClick={() => done(false)}>
            {t('common.cancel')}
          </button>
          <button type="button" autoFocus className={opts.danger ? btnDangerCls : btnPrimaryCls} onClick={() => done(true)}>
            {opts.confirm}
          </button>
        </>
      }
    >
      <div className="text-sm text-neutral-700 dark:text-neutral-300">{opts.body}</div>
    </Dialog>
  ) : null
  return [node, ask]
}

/** Inline text editor: Enter saves, Escape cancels. */
export function InlineEdit({ value, onSave, onCancel, label, multiline = false }: { value: string; onSave: (v: string) => void; onCancel: () => void; label: string; multiline?: boolean }) {
  const [v, setV] = useState(value)
  const common = {
    'aria-label': label,
    autoFocus: true,
    value: v,
    onFocus: (e: React.FocusEvent<HTMLInputElement | HTMLTextAreaElement>) => e.currentTarget.select(),
    onKeyDown: (e: React.KeyboardEvent) => {
      e.stopPropagation()
      if (e.key === 'Escape') {
        e.preventDefault()
        onCancel()
      } else if (e.key === 'Enter' && (!multiline || !e.shiftKey)) {
        e.preventDefault()
        if (v.trim()) onSave(v.trim())
      }
    },
    className: 'w-full rounded-md border border-brand-400 bg-white px-1.5 py-1 text-xs text-neutral-900 outline-none ring-2 ring-brand-500/25 dark:bg-neutral-800 dark:text-neutral-100',
  }
  return multiline ? <textarea rows={3} {...common} onChange={(e) => setV(e.target.value)} onBlur={onCancel} /> : <input {...common} onChange={(e) => setV(e.target.value)} onBlur={onCancel} />
}
