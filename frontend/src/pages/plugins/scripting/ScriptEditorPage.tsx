/**
 * JavaScript editor (Acrobat "Document JavaScripts", "Set Document Actions" and the field
 * Actions tabs in one place): a tree of every script in the PDF - document scripts, the open
 * action, document events, page events, fields and buttons - and a CodeMirror editor with the
 * server linter in the gutter, a snippet library and the calculation order.
 *
 * Every save goes through the fine-grained /api/scripting endpoints and produces a new version
 * of the file (the URL follows it), so the original upload is never modified.
 */
import clsx from 'clsx'
import { Braces, ChevronDown, ChevronRight, Download, ExternalLink, FileCode, ListOrdered, Plus, Save, Search, ShieldCheck, Trash, Upload } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { Badge, Button, Card, EmptyState, Skeleton, toast } from '../../../components/ui'
import UploadDropzone from '../../../components/UploadDropzone'
import { downloadUrl, uploadFiles, type ToolResult } from '../../../lib/api'
import CalcOrderEditor from './CalcOrderEditor'
import CodeEditor, { type CodeEditorHandle } from './CodeEditor'
import { codeOf, DOC_EVENTS, errorMessage, FIELD_EVENTS, getFormFields, getInventory, removeScript, saveCalcOrder, saveScript, targetKey, type FieldEvent, type FormField, type Inventory, type LintProblem, type ScriptTarget } from './scriptingApi'
import SnippetPicker from './SnippetPicker'
import { translate, useT } from '../../../lib/i18n'

function labelOf(t: ScriptTarget): string {
  switch (t.kind) {
    case 'doc':
      return translate('scripting.scriptEditorPage.documentScriptName', { name: t.name })
    case 'open':
      return translate('scripting.scriptEditorPage.openActionRunsWhenThe')
    case 'doc-event':
      return DOC_EVENTS.find((e) => e.value === t.event)?.label ?? t.event
    case 'page':
      return translate('scripting.scriptEditorPage.pagePagePageEvent', { page: t.page, event: t.event })
    case 'field':
      return `${t.field}: ${FIELD_EVENTS.find((e) => e.value === t.event)?.label.toLowerCase() ?? t.event}`
  }
}

const RISK_TONE: Record<string, 'success' | 'warning' | 'danger' | 'neutral'> = { none: 'success', low: 'success', medium: 'warning', high: 'danger' }

export default function ScriptEditorPage() {
  const tr = useT()
  const [params, setParams] = useSearchParams()
  const fileId = params.get('file')
  const wantField = params.get('field')
  const [inv, setInv] = useState<Inventory | null>(null)
  const [fields, setFields] = useState<FormField[]>([])
  const [loadError, setLoadError] = useState<string | null>(null)
  const [target, setTarget] = useState<ScriptTarget | null>(null)
  const [code, setCode] = useState('')
  const [saved, setSaved] = useState('')
  const [busy, setBusy] = useState<'save' | 'remove' | 'upload' | null>(null)
  const [problems, setProblems] = useState<LintProblem[]>([])
  const [snippets, setSnippets] = useState(false)
  const [calcOpen, setCalcOpen] = useState(false)
  const editor = useRef<CodeEditorHandle>(null)
  const dirty = code !== saved

  const targetRef = useRef<ScriptTarget | null>(null)
  const show = useCallback((i: Inventory, t: ScriptTarget) => {
    const c = codeOf(i, t).code
    targetRef.current = t
    setTarget(t)
    setCode(c)
    setSaved(c)
    setProblems([])
  }, [])

  const load = useCallback(async (fid: string) => {
    try {
      const [i, f] = await Promise.all([getInventory(fid), getFormFields(fid).catch(() => [] as FormField[])])
      setLoadError(null)
      setInv(i)
      setFields(f)
      return i
    } catch (e) {
      setLoadError(errorMessage(e))
      setInv(null)
      return null
    }
  }, [])

  // Load the file; preselect the field from ?field= (the viewer's "Edit JavaScript" button).
  useEffect(() => {
    if (!fileId) return
    let live = true
    // load() only sets state after its fetch resolves (an external system), never synchronously.
    // oxlint-disable-next-line react/set-state-in-effect
    void load(fileId).then((i) => {
      if (!live || !i) return
      show(i, targetRef.current ?? initialTarget(i, wantField))
    })
    return () => {
      live = false
    }
  }, [fileId, wantField, load, show])

  const pick = (t: ScriptTarget) => {
    if (target && targetKey(t) === targetKey(target)) return
    if (dirty && !window.confirm(tr('scripting.scriptEditorPage.discardTheChangesToThis'))) return
    if (inv) show(inv, t)
  }

  const adopt = async (res: ToolResult, message: string) => {
    const out = res.outputs[0]
    if (!out) return
    // The new version loads through the ?file= effect, which keeps the selected script.
    setSaved(code)
    const next = new URLSearchParams(params)
    next.set('file', out.file_id)
    setParams(next, { replace: true })
    toast.success(message, res.warnings.length ? res.warnings.slice(0, 3).join(' ') : undefined)
  }

  const save = async () => {
    if (!fileId || !target || busy) return
    if (!code.trim()) {
      toast.error(tr('scripting.scriptEditorPage.theScriptIsEmpty'), tr('scripting.scriptEditorPage.writeSomeJavascriptOrUse'))
      return
    }
    setBusy('save')
    try {
      await adopt(await saveScript(fileId, target, code), 'Script saved')
    } catch (e) {
      toast.error(tr('scripting.scriptEditorPage.couldNotSaveTheScript'), errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  const remove = async () => {
    if (!fileId || !target || busy) return
    if (!window.confirm(tr('scripting.scriptEditorPage.removeLabelof', { labelOf: labelOf(target) }))) return
    setBusy('remove')
    try {
      await adopt(await removeScript(fileId, target), 'Script removed')
    } catch (e) {
      toast.error(tr('scripting.scriptEditorPage.couldNotRemoveTheScript'), errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  const onUpload = async (files: File[]) => {
    setBusy('upload')
    try {
      const [f] = await uploadFiles(files.slice(0, 1))
      targetRef.current = null
      setTarget(null)
      setParams({ file: f.file_id })
    } catch (e) {
      toast.error(tr('common.uploadFailed'), errorMessage(e))
    } finally {
      setBusy(null)
    }
  }

  const calcFields = useMemo(() => {
    if (!inv) return []
    const order = inv.calc_order.slice()
    for (const r of inv.field_actions) if (r.event === 'calculate' && r.field && !order.includes(r.field)) order.push(r.field)
    return order
  }, [inv])

  if (!fileId) {
    return (
      <Page>
        <Card padding="lg">
          <UploadDropzone onFiles={(f) => void onUpload(f)} accept={{ 'application/pdf': ['.pdf'] }} multiple={false} disabled={busy === 'upload'} title={tr('scripting.scriptEditorPage.chooseAPdfToEdit')} hint={tr('scripting.scriptEditorPage.documentScriptsOpenAndPage')} />
        </Card>
      </Page>
    )
  }

  const current = inv && target ? codeOf(inv, target) : null
  const errors = problems.filter((p) => p.severity === 'error').length
  const warnings = problems.filter((p) => p.severity === 'warning').length

  return (
    <Page
      file={inv?.name}
      actions={
        inv && (
          <>
            <Badge tone={RISK_TONE[inv.risk_level] ?? 'neutral'}>
              <ShieldCheck className="size-3.5" aria-hidden /> {tr('scripting.scriptEditorPage.riskRiskLevel', { risk_level: inv.risk_level })}
            </Badge>
            <Button size="sm" variant="secondary" leftIcon={<ListOrdered />} onClick={() => setCalcOpen(true)} disabled={!calcFields.length}>
              {tr('scripting.scriptEditorPage.calculationOrder')}
            </Button>
            <Link to={`/view/${encodeURIComponent(fileId)}`} className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-border-strong bg-surface px-3 text-sm font-medium text-fg hover:bg-surface-2">
              <ExternalLink className="size-4" aria-hidden /> {tr('common.openInViewer')}
            </Link>
            <a href={downloadUrl(fileId)} className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-border-strong bg-surface px-3 text-sm font-medium text-fg hover:bg-surface-2">
              <Download className="size-4" aria-hidden /> {tr('common.download')}
            </a>
            <Button size="sm" variant="ghost" leftIcon={<Upload />} onClick={() => {
                if (dirty && !window.confirm(tr('scripting.scriptEditorPage.discardTheChangesToThis'))) return
                targetRef.current = null
                setTarget(null)
                setInv(null)
                setParams({})
              }}
            >
              {tr('scripting.scriptEditorPage.otherFile')}
            </Button>
          </>
        )
      }
    >
      {loadError ? (
        <Card padding="lg">
          <EmptyState icon={<FileCode />} title={tr('scripting.scriptEditorPage.couldNotReadTheScripts')} description={loadError} action={<Button onClick={() => void load(fileId)}>{tr('common.tryAgain')}</Button>} />
        </Card>
      ) : !inv ? (
        <div className="grid gap-6 lg:grid-cols-[20rem_minmax(0,1fr)]">
          <Skeleton className="h-96 rounded-2xl" />
          <Skeleton className="h-96 rounded-2xl" />
        </div>
      ) : (
        <div className="grid gap-6 lg:grid-cols-[20rem_minmax(0,1fr)]">
          <ScriptTree inv={inv} fields={fields} target={target} onPick={pick} focusField={wantField} />
          <section aria-label={tr('scripting.scriptEditorPage.script')} className="flex min-w-0 flex-col gap-3">
            {target ? (
              <>
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="min-w-0 flex-1 truncate text-base font-semibold text-fg">
                    {labelOf(target)}
                    {dirty && <span className="ml-2 text-xs font-normal text-amber-600 dark:text-amber-400">{tr('scripting.scriptEditorPage.unsaved')}</span>}
                  </h2>
                  <Button size="sm" variant="secondary" leftIcon={<Braces />} onClick={() => setSnippets(true)}>
                    {tr('scripting.scriptEditorPage.snippets')}
                  </Button>
                  <Button size="sm" variant="secondary" leftIcon={<Trash />} onClick={() => void remove()} disabled={!current?.exists} loading={busy === 'remove'}>
                    {tr('common.remove')}
                  </Button>
                  <Button size="sm" leftIcon={<Save />} onClick={() => void save()} disabled={!dirty} loading={busy === 'save'} title={tr('scripting.scriptEditorPage.saveCtrlS')}>
                    {tr('common.save')}
                  </Button>
                </div>
                {current && current.rows > 1 && <p className="rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">{tr('scripting.scriptEditorPage.thisEventRunsRowsChained', { rows: current.rows })}</p>}
                <div className="h-[min(60vh,560px)] min-h-[300px]">
                  <CodeEditor ref={editor} value={code} onChange={setCode} fileId={fileId} onSave={() => void save()} onLint={setProblems} label={tr('scripting.scriptEditorPage.javascriptForLabelof', { labelOf: labelOf(target) })} />
                </div>
                <p className="text-xs text-muted" role="status">
                  {errors || warnings ? tr('scripting.scriptEditorPage.errorsErrorValueWarningsWarning', { errors, value: errors === 1 ? '' : 's', warnings, value2: warnings === 1 ? '' : 's' }) : code.trim() ? tr('scripting.scriptEditorPage.noProblemsFound') : tr('scripting.scriptEditorPage.writeAScriptOrInsert')}
                </p>
              </>
            ) : (
              <Card padding="lg">
                <EmptyState icon={<FileCode />} title={tr('scripting.scriptEditorPage.pickAScript')} description={tr('scripting.scriptEditorPage.chooseADocumentScriptAn')} />
              </Card>
            )}
          </section>
        </div>
      )}
      <SnippetPicker
        open={snippets}
        onClose={() => setSnippets(false)}
        onPick={(s) => {
          setSnippets(false)
          editor.current?.insert((code && !code.endsWith('\n') ? '\n' : '') + s.code)
        }}
      />
      {calcOpen && (
        <CalcOrderEditor
          open
          initial={calcFields}
          onClose={() => setCalcOpen(false)}
          onSave={async (order) => {
            try {
              await adopt(await saveCalcOrder(fileId, order), 'Calculation order saved')
              setCalcOpen(false)
            } catch (e) {
              toast.error(tr('scripting.scriptEditorPage.couldNotSaveTheOrder'), errorMessage(e))
            }
          }}
        />
      )}
    </Page>
  )
}

function initialTarget(i: Inventory, wantField: string | null): ScriptTarget {
  if (wantField) {
    const rows = i.field_actions.filter((r) => r.field === wantField)
    return { kind: 'field', field: wantField, event: (rows[0]?.event as FieldEvent | undefined) ?? 'validate' }
  }
  if (i.document_scripts[0]) return { kind: 'doc', name: i.document_scripts[0].name }
  const fa = i.field_actions[0]
  if (fa?.field) return { kind: 'field', field: fa.field, event: fa.event as FieldEvent }
  return { kind: 'open' }
}

function Page({ file, actions, children }: { file?: string; actions?: React.ReactNode; children: React.ReactNode }) {
  const tr = useT()
  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:py-10">
      <header className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div className="min-w-0">
          <div className="text-eyebrow mb-1 text-brand-600 dark:text-brand-300">{tr('scripting.scriptEditorPage.automate')}</div>
          <h1 className="text-title text-2xl sm:text-3xl">{tr('scripting.scriptEditorPage.javascriptEditor')}</h1>
          <p className="mt-1 max-w-2xl truncate text-sm text-muted">{file ?? tr('scripting.scriptEditorPage.editDocumentPageFieldAnd')}</p>
        </div>
        {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
      </header>
      {children}
    </div>
  )
}

function Group({ title, count, children, defaultOpen = true }: { title: string; count?: number; children: React.ReactNode; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(defaultOpen)
  return (
    <div className="border-b border-border last:border-b-0">
      <button type="button" className="flex w-full items-center gap-1.5 px-3 py-2 text-left text-xs font-semibold tracking-wide text-muted uppercase hover:text-fg" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? <ChevronDown className="size-3.5" aria-hidden /> : <ChevronRight className="size-3.5" aria-hidden />}
        <span className="flex-1">{title}</span>
        {count != null && count > 0 && <span className="rounded-full bg-surface-3 px-1.5 text-[10px] tabular-nums">{count}</span>}
      </button>
      {open && <div className="pb-2">{children}</div>}
    </div>
  )
}

function Item({ label, active, has, onClick, indent = 0, title }: { label: string; active: boolean; has: boolean; onClick: () => void; indent?: number; title?: string }) {
  const tr = useT()
  return (
    <button
      type="button"
      onClick={onClick}
      title={title ?? label}
      aria-current={active ? 'true' : undefined}
      className={clsx('flex w-full items-center gap-2 rounded-md py-1 pr-2 text-left text-sm focus-visible:outline-2 focus-visible:outline-brand-500', active ? 'bg-brand-50 font-medium text-brand-700 dark:bg-brand-950/50 dark:text-brand-200' : 'text-fg hover:bg-surface-2')}
      style={{ paddingLeft: 12 + indent * 14 }}
    >
      <span className={clsx('size-1.5 shrink-0 rounded-full', has ? 'bg-brand-500' : 'bg-transparent ring-1 ring-border-strong')} aria-hidden />
      <span className="min-w-0 flex-1 truncate">{label}</span>
      {has && <span className="sr-only">{tr('scripting.scriptEditorPage.hasAScript')}</span>}
    </button>
  )
}

function ScriptTree({ inv, fields, target, onPick, focusField }: { inv: Inventory; fields: FormField[]; target: ScriptTarget | null; onPick: (t: ScriptTarget) => void; focusField: string | null }) {
  const tr = useT()
  const key = target ? targetKey(target) : ''
  const [q, setQ] = useState('')
  const [newName, setNewName] = useState('')
  const [page, setPage] = useState(1)
  const [pageEvent, setPageEvent] = useState<'open' | 'close'>('open')
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set(focusField ? [focusField] : []))
  const scripted = useMemo(() => {
    const m = new Map<string, Set<string>>()
    for (const r of inv.field_actions) if (r.field && r.event) (m.get(r.field) ?? m.set(r.field, new Set()).get(r.field)!).add(r.event)
    return m
  }, [inv])
  const allFields = useMemo(() => {
    const byName = new Map(fields.map((f) => [f.name, f]))
    for (const name of scripted.keys()) if (!byName.has(name)) byName.set(name, { name, type: 'text', page: 1 })
    return [...byName.values()].sort((a, b) => Number(scripted.has(b.name)) - Number(scripted.has(a.name)) || a.page - b.page || a.name.localeCompare(b.name))
  }, [fields, scripted])
  const needle = q.trim().toLowerCase()
  const shownFields = allFields.filter((f) => !needle || f.name.toLowerCase().includes(needle))
  const buttons = shownFields.filter((f) => f.type === 'button')
  const others = shownFields.filter((f) => f.type !== 'button')
  const pageRows = useMemo(() => {
    const m = new Map<number, Set<string>>()
    for (const r of inv.page_actions) if (r.page) (m.get(r.page) ?? m.set(r.page, new Set()).get(r.page)!).add(r.event ?? '')
    return [...m.entries()].sort(([a], [b]) => a - b)
  }, [inv])
  const toggle = (name: string) => {
    const next = new Set(expanded)
    if (next.has(name)) next.delete(name)
    else next.add(name)
    setExpanded(next)
  }

  const fieldNode = (f: FormField) => {
    const evs = scripted.get(f.name)
    const open = expanded.has(f.name) || (target?.kind === 'field' && target.field === f.name)
    const events = f.type === 'button' ? FIELD_EVENTS.filter((e) => !['keystroke', 'format', 'validate', 'calculate'].includes(e.value)) : FIELD_EVENTS
    return (
      <li key={f.name}>
        <button type="button" className="flex w-full items-center gap-1.5 rounded-md py-1 pr-2 pl-3 text-left text-sm text-fg hover:bg-surface-2" aria-expanded={open} onClick={() => toggle(f.name)}>
          {open ? <ChevronDown className="size-3.5 text-muted" aria-hidden /> : <ChevronRight className="size-3.5 text-muted" aria-hidden />}
          <span className="min-w-0 flex-1 truncate font-mono text-[13px]">{f.name}</span>
          {evs && <span className="rounded-full bg-brand-100 px-1.5 text-[10px] font-semibold text-brand-700 tabular-nums dark:bg-brand-950/60 dark:text-brand-200">{evs.size}</span>}
        </button>
        {open && (
          <div>
            {events.map((e) => (
              <Item key={e.value} indent={2} label={e.label} has={!!evs?.has(e.value)} active={key === `field:${f.name}:${e.value}`} onClick={() => onPick({ kind: 'field', field: f.name, event: e.value })} />
            ))}
          </div>
        )}
      </li>
    )
  }

  return (
    <Card padding="none" as="aside" aria-label={tr('scripting.scriptEditorPage.scriptsInThisDocument')} className="max-h-[75vh] overflow-auto">
      <Group title={tr('scripting.scriptEditorPage.documentScripts')} count={inv.document_scripts.length}>
        {inv.document_scripts.map((s) => (
          <Item key={s.name} label={s.name} has active={key === `doc:${s.name}`} onClick={() => onPick({ kind: 'doc', name: s.name })} title={s.syntax !== 'ok' ? tr('scripting.scriptEditorPage.syntaxSyntax', { syntax: s.syntax }) : s.name} />
        ))}
        <form
          className="mt-1 flex gap-1 px-3"
          onSubmit={(e) => {
            e.preventDefault()
            const n = newName.trim()
            if (!n) return
            onPick({ kind: 'doc', name: n })
            setNewName('')
          }}
        >
          <label className="sr-only" htmlFor="new-doc-script">
            {tr('scripting.scriptEditorPage.newDocumentScriptName')}
          </label>
          <input id="new-doc-script" className="h-8 min-w-0 flex-1 rounded-md border border-border bg-surface px-2 text-sm text-fg outline-none focus:border-brand-500" placeholder={tr('scripting.scriptEditorPage.newScriptName')} value={newName} onChange={(e) => setNewName(e.target.value)} />
          <Button type="submit" size="xs" variant="secondary" aria-label={tr('scripting.scriptEditorPage.addADocumentScript')} disabled={!newName.trim()}>
            <Plus />
          </Button>
        </form>
      </Group>
      <Group title={tr('scripting.scriptEditorPage.openAction')}>
        <Item label={tr('scripting.scriptEditorPage.whenTheDocumentOpens')} has={!!inv.open_action?.code || !!inv.open_action?.chain?.some((r) => r.code)} active={key === 'open'} onClick={() => onPick({ kind: 'open' })} />
      </Group>
      <Group title={tr('scripting.scriptEditorPage.documentActions')} count={inv.document_actions.length}>
        {DOC_EVENTS.map((e) => (
          <Item key={e.value} label={e.label} has={inv.document_actions.some((r) => r.event === e.value)} active={key === `doc-event:${e.value}`} onClick={() => onPick({ kind: 'doc-event', event: e.value })} />
        ))}
      </Group>
      <Group title={tr('common.pages')} count={inv.page_actions.length} defaultOpen={inv.page_actions.length > 0}>
        {pageRows.map(([p, evs]) => (
          <div key={p}>
            <Item label={tr('scripting.scriptEditorPage.pagePOpen', { p })} has={evs.has('open')} active={key === `page:${p}:open`} onClick={() => onPick({ kind: 'page', page: p, event: 'open' })} />
            <Item label={tr('scripting.scriptEditorPage.pagePClose', { p })} has={evs.has('close')} active={key === `page:${p}:close`} onClick={() => onPick({ kind: 'page', page: p, event: 'close' })} />
          </div>
        ))}
        <form
          className="mt-1 flex items-center gap-1 px-3"
          onSubmit={(e) => {
            e.preventDefault()
            onPick({ kind: 'page', page, event: pageEvent })
          }}
        >
          <label className="sr-only" htmlFor="page-action-page">
            {tr('common.pageNumber')}
          </label>
          <input id="page-action-page" type="number" min={1} max={inv.page_count} className="h-8 w-16 rounded-md border border-border bg-surface px-2 text-sm text-fg" value={page} onChange={(e) => setPage(Math.max(1, Math.min(inv.page_count, Number(e.target.value) || 1)))} />
          <label className="sr-only" htmlFor="page-action-event">
            {tr('scripting.scriptEditorPage.pageEvent')}
          </label>
          <select id="page-action-event" className="h-8 min-w-0 flex-1 rounded-md border border-border bg-surface px-1 text-sm text-fg" value={pageEvent} onChange={(e) => setPageEvent(e.target.value as 'open' | 'close')}>
            <option value="open">{tr('scripting.scriptEditorPage.pageOpen')}</option>
            <option value="close">{tr('scripting.scriptEditorPage.pageClose')}</option>
          </select>
          <Button type="submit" size="xs" variant="secondary" aria-label={tr('scripting.scriptEditorPage.editThisPageAction')}>
            <Plus />
          </Button>
        </form>
      </Group>
      <div className="border-b border-border px-3 py-2">
        <label className="relative block">
          <span className="sr-only">{tr('scripting.scriptEditorPage.filterFields')}</span>
          <Search className="pointer-events-none absolute top-1/2 left-2 size-3.5 -translate-y-1/2 text-muted" aria-hidden />
          <input className="h-8 w-full rounded-md border border-border bg-surface pr-2 pl-7 text-sm text-fg outline-none focus:border-brand-500" placeholder={tr('scripting.scriptEditorPage.filterFields')} value={q} onChange={(e) => setQ(e.target.value)} />
        </label>
      </div>
      <Group title={tr('scripting.scriptEditorPage.fields')} count={others.length}>
        {others.length === 0 ? <p className="px-3 py-1 text-xs text-muted">{allFields.length ? tr('scripting.scriptEditorPage.noFieldMatches') : tr('scripting.scriptEditorPage.thisPdfHasNoForm')}</p> : <ul>{others.map(fieldNode)}</ul>}
      </Group>
      <Group title={tr('scripting.scriptEditorPage.buttons')} count={buttons.length} defaultOpen={buttons.length > 0}>
        {buttons.length === 0 ? <p className="px-3 py-1 text-xs text-muted">{tr('scripting.scriptEditorPage.noPushButtons')}</p> : <ul>{buttons.map(fieldNode)}</ul>}
      </Group>
    </Card>
  )
}
