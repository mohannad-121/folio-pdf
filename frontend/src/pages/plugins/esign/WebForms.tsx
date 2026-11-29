/** Web forms: public links / website embeds where anyone can fill in and sign a template. */
import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Code, Copy, ExternalLink, Globe, Plus, Trash } from 'lucide-react'
import { Badge, Button, Card, Dialog, EmptyState, Skeleton, Switch, toast } from '../../../components/ui'
import { createWebForm, deleteWebForm, errorMessage, listTemplates, listWebForms, patchWebForm, type Template, type WebForm } from './esignApi'
import { ErrorNote, FormRow, inputCls, PageHeader, SubNav } from './ui'
import { translate, useT } from '../../../lib/i18n'

const copy = (text: string, what: string) => navigator.clipboard.writeText(text).then(() => toast.success(translate('esign.webForms.whatCopied', { what })), () => toast.error(translate('common.couldNotCopy')))

export default function WebForms() {
  const tr = useT()
  const [items, setItems] = useState<WebForm[] | null>(null)
  const [templates, setTemplates] = useState<Template[]>([])
  const [error, setError] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [embed, setEmbed] = useState<WebForm | null>(null)

  const load = useCallback(() => {
    listWebForms().then((r) => setItems(r.items), (e: unknown) => setError(errorMessage(e)))
    listTemplates().then((r) => setTemplates(r.items), () => undefined)
  }, [])
  useEffect(() => {
    load()
  }, [load])

  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:py-10">
      <PageHeader
        eyebrow={tr('common.eSignatures')}
        title={tr('esign.webForms.webForms')}
        description={tr('esign.webForms.publishALinkOrEmbed')}
        actions={
          <Button leftIcon={<Plus />} onClick={() => setCreating(true)} disabled={!templates.length}>
            {tr('esign.webForms.newWebForm')}
          </Button>
        }
      />
      <SubNav />
      {error && <ErrorNote className="mb-4">{error}</ErrorNote>}
      {!templates.length && items && (
        <p className="mb-4 text-sm text-muted">
          {tr('esign.webForms.webFormsAreBuiltFrom')}
          <Link to="/esign/templates/new" className="text-brand-600 hover:underline dark:text-brand-300">
            {tr('esign.webForms.createATemplate')}
          </Link> {tr('esign.webForms.first')}
        </p>
      )}
      {!items ? (
        <Skeleton className="h-40 w-full rounded-xl" />
      ) : items.length === 0 ? (
        <Card padding="md">
          <EmptyState icon={<Globe />} title={tr('esign.webForms.noWebFormsYet')} description={tr('esign.webForms.turnATemplateIntoA')} />
        </Card>
      ) : (
        <ul className="space-y-3">
          {items.map((w) => (
            <li key={w.id}>
              <Card padding="md" className="flex flex-wrap items-center gap-3">
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <span className="truncate font-medium">{w.name}</span>
                    <Badge tone={w.active ? 'success' : 'neutral'}>{w.active ? tr('common.active') : tr('common.paused')}</Badge>
                    {w.has_password && <Badge>{tr('common.password')}</Badge>}
                  </div>
                  <div className="truncate text-xs text-muted">
                    {tr('esign.webForms.submissionsResponseValue', { submissions: w.submissions, value: w.submissions === 1 ? '' : 's' })}
                    {w.max_submissions ? tr('esign.webForms.ofMaxSubmissions', { max_submissions: w.max_submissions }) : ''} · {templates.find((t) => t.id === w.template_id)?.name ?? tr('esign.webForms.templateDeleted')}
                  </div>
                </div>
                <Switch
                  size="sm"
                  checked={w.active}
                  label={<span className="sr-only">{tr('esign.webForms.acceptResponses')}</span>}
                  onChange={async (v) => {
                    try {
                      await patchWebForm(w.id, { active: v })
                      load()
                    } catch (e) {
                      toast.error(tr('common.couldNotUpdate'), errorMessage(e))
                    }
                  }}
                />
                <Button size="xs" variant="secondary" leftIcon={<Copy />} onClick={() => copy(w.url, 'Link')}>
                  {tr('common.copyLink')}
                </Button>
                <Button size="xs" variant="ghost" leftIcon={<Code />} onClick={() => setEmbed(w)}>
                  {tr('esign.webForms.embed')}
                </Button>
                <a href={w.path} target="_blank" rel="noreferrer">
                  <Button size="xs" variant="ghost" leftIcon={<ExternalLink />}>
                    {tr('common.open')}
                  </Button>
                </a>
                <Button
                  size="xs"
                  variant="ghost"
                  aria-label={tr('esign.webForms.deleteName', { name: w.name })}
                  onClick={async () => {
                    if (!window.confirm(tr('esign.webForms.deleteTheWebFormName', { name: w.name }))) return
                    try {
                      await deleteWebForm(w.id)
                      load()
                    } catch (e) {
                      toast.error(tr('common.couldNotDelete'), errorMessage(e))
                    }
                  }}
                >
                  <Trash size={14} aria-hidden="true" />
                </Button>
              </Card>
            </li>
          ))}
        </ul>
      )}
      <CreateDialog
        open={creating}
        templates={templates}
        onClose={() => setCreating(false)}
        onCreated={(w) => {
          setCreating(false)
          load()
          setEmbed(w)
        }}
      />
      <Dialog open={!!embed} onClose={() => setEmbed(null)} title={tr('esign.webForms.shareYourWebForm')} size="lg">
        {embed && (
          <div className="space-y-4 p-5">
            <FormRow label={tr('common.link')} htmlFor="wf-link">
              <div className="flex gap-2">
                <input id="wf-link" readOnly className={inputCls} value={embed.url} onFocus={(e) => e.target.select()} />
                <Button variant="secondary" leftIcon={<Copy />} onClick={() => copy(embed.url, 'Link')}>
                  {tr('common.copy')}
                </Button>
              </div>
            </FormRow>
            <FormRow label={tr('esign.webForms.embedCode')} htmlFor="wf-embed">
              <textarea id="wf-embed" readOnly rows={4} className="w-full rounded-lg border border-border-strong bg-surface-2 p-2 font-mono text-xs" value={embed.embed} onFocus={(e) => e.target.select()} />
            </FormRow>
            <div className="flex justify-end">
              <Button leftIcon={<Copy />} onClick={() => copy(embed.embed, 'Embed code')}>
                {tr('esign.webForms.copyEmbedCode')}
              </Button>
            </div>
          </div>
        )}
      </Dialog>
    </div>
  )
}

function CreateDialog({ open, templates, onClose, onCreated }: { open: boolean; templates: Template[]; onClose: () => void; onCreated: (w: WebForm) => void }) {
  const tr = useT()
  const [templateId, setTemplateId] = useState('')
  const [name, setName] = useState('')
  const [password, setPassword] = useState('')
  const [max, setMax] = useState<number | ''>('')
  const [counter, setCounter] = useState<Record<number, { email: string; name: string }>>({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const tpl = templates.find((t) => t.id === (templateId || templates[0]?.id))
  return (
    <Dialog open={open} onClose={onClose} title={tr('esign.webForms.newWebForm')} size="lg" description={tr('esign.webForms.theFirstRoleOfThe')}>
      <form
        className="space-y-3 p-5"
        onSubmit={async (e) => {
          e.preventDefault()
          if (!tpl) return
          setBusy(true)
          setError(null)
          try {
            const counter_signers = tpl.participants
              .slice(1)
              .map((p, i) => ({ email: (counter[i + 1]?.email ?? '').trim() || p.email || '', name: (counter[i + 1]?.name ?? '').trim() || p.name || '' }))
            const w = await createWebForm({ template_id: tpl.id, name: name.trim() || tpl.name, password: password || null, max_submissions: max === '' ? null : max, counter_signers })
            toast.success(tr('esign.webForms.webFormPublished'))
            onCreated(w)
          } catch (err) {
            setError(errorMessage(err))
          } finally {
            setBusy(false)
          }
        }}
      >
        {error && <ErrorNote>{error}</ErrorNote>}
        <FormRow label={tr('common.template')} htmlFor="wf-tpl">
          <select id="wf-tpl" className={inputCls} value={tpl?.id ?? ''} onChange={(e) => setTemplateId(e.target.value)}>
            {templates.map((t) => (
              <option key={t.id} value={t.id}>
                {t.name}
              </option>
            ))}
          </select>
        </FormRow>
        <FormRow label={tr('esign.webForms.formTitle')} htmlFor="wf-title">
          <input id="wf-title" className={inputCls} value={name} placeholder={tpl?.name} onChange={(e) => setName(e.target.value)} />
        </FormRow>
        {tpl?.participants.slice(1).map((p, i) => (
          <div key={i} className="grid gap-2 sm:grid-cols-[8rem_1fr_1fr] sm:items-end">
            <span className="text-sm font-medium">{p.label}</span>
            <FormRow label={tr('esign.webForms.counterSignerEmail')} htmlFor={`wf-c-${i}`}>
              <input id={`wf-c-${i}`} type="email" className={inputCls} placeholder={p.email ?? ''} value={counter[i + 1]?.email ?? ''} onChange={(e) => setCounter((c) => ({ ...c, [i + 1]: { name: c[i + 1]?.name ?? '', email: e.target.value } }))} />
            </FormRow>
            <FormRow label={tr('common.name')} htmlFor={`wf-cn-${i}`}>
              <input id={`wf-cn-${i}`} className={inputCls} placeholder={p.name ?? ''} value={counter[i + 1]?.name ?? ''} onChange={(e) => setCounter((c) => ({ ...c, [i + 1]: { email: c[i + 1]?.email ?? '', name: e.target.value } }))} />
            </FormRow>
          </div>
        ))}
        <div className="grid gap-3 sm:grid-cols-2">
          <FormRow label={tr('esign.webForms.passwordOptional')} htmlFor="wf-pw">
            <input id="wf-pw" type="password" className={inputCls} value={password} maxLength={128} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" />
          </FormRow>
          <FormRow label={tr('esign.webForms.responseLimitOptional')} htmlFor="wf-max">
            <input id="wf-max" type="number" min={1} className={inputCls} value={max} onChange={(e) => setMax(e.target.value ? Number(e.target.value) : '')} />
          </FormRow>
        </div>
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onClose}>
            {tr('common.cancel')}
          </Button>
          <Button type="submit" loading={busy} disabled={!tpl}>
            {tr('esign.webForms.publish')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
