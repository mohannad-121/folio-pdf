/** Web forms: public links / website embeds where anyone can fill in and sign a template. */
import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Code, Copy, ExternalLink, Globe, Plus, Trash } from 'lucide-react'
import { Badge, Button, Card, Dialog, EmptyState, Skeleton, Switch, toast } from '../../../components/ui'
import { createWebForm, deleteWebForm, errorMessage, listTemplates, listWebForms, patchWebForm, type Template, type WebForm } from './esignApi'
import { ErrorNote, FormRow, inputCls, PageHeader, SubNav } from './ui'

const copy = (text: string, what: string) => navigator.clipboard.writeText(text).then(() => toast.success(`${what} copied`), () => toast.error('Could not copy'))

export default function WebForms() {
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
        eyebrow="E-signatures"
        title="Web forms"
        description="Publish a link, or embed a form on your website. Visitors confirm their email, fill in and sign, then it goes to your counter-signers."
        actions={
          <Button leftIcon={<Plus />} onClick={() => setCreating(true)} disabled={!templates.length}>
            New web form
          </Button>
        }
      />
      <SubNav />
      {error && <ErrorNote className="mb-4">{error}</ErrorNote>}
      {!templates.length && items && (
        <p className="mb-4 text-sm text-muted">
          Web forms are built from a template.{' '}
          <Link to="/esign/templates/new" className="text-brand-600 hover:underline dark:text-brand-300">
            Create a template
          </Link>{' '}
          first.
        </p>
      )}
      {!items ? (
        <Skeleton className="h-40 w-full rounded-xl" />
      ) : items.length === 0 ? (
        <Card padding="md">
          <EmptyState icon={<Globe />} title="No web forms yet" description="Turn a template into a public signing page." />
        </Card>
      ) : (
        <ul className="space-y-3">
          {items.map((w) => (
            <li key={w.id}>
              <Card padding="md" className="flex flex-wrap items-center gap-3">
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <span className="truncate font-medium">{w.name}</span>
                    <Badge tone={w.active ? 'success' : 'neutral'}>{w.active ? 'Active' : 'Paused'}</Badge>
                    {w.has_password && <Badge>Password</Badge>}
                  </div>
                  <div className="truncate text-xs text-muted">
                    {w.submissions} response{w.submissions === 1 ? '' : 's'}
                    {w.max_submissions ? ` of ${w.max_submissions}` : ''} · {templates.find((t) => t.id === w.template_id)?.name ?? 'template deleted'}
                  </div>
                </div>
                <Switch
                  size="sm"
                  checked={w.active}
                  label={<span className="sr-only">Accept responses</span>}
                  onChange={async (v) => {
                    try {
                      await patchWebForm(w.id, { active: v })
                      load()
                    } catch (e) {
                      toast.error('Could not update', errorMessage(e))
                    }
                  }}
                />
                <Button size="xs" variant="secondary" leftIcon={<Copy />} onClick={() => copy(w.url, 'Link')}>
                  Copy link
                </Button>
                <Button size="xs" variant="ghost" leftIcon={<Code />} onClick={() => setEmbed(w)}>
                  Embed
                </Button>
                <a href={w.path} target="_blank" rel="noreferrer">
                  <Button size="xs" variant="ghost" leftIcon={<ExternalLink />}>
                    Open
                  </Button>
                </a>
                <Button
                  size="xs"
                  variant="ghost"
                  aria-label={`Delete ${w.name}`}
                  onClick={async () => {
                    if (!window.confirm(`Delete the web form "${w.name}"? Its link stops working.`)) return
                    try {
                      await deleteWebForm(w.id)
                      load()
                    } catch (e) {
                      toast.error('Could not delete', errorMessage(e))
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
      <Dialog open={!!embed} onClose={() => setEmbed(null)} title="Share your web form" size="lg">
        {embed && (
          <div className="space-y-4 p-5">
            <FormRow label="Link" htmlFor="wf-link">
              <div className="flex gap-2">
                <input id="wf-link" readOnly className={inputCls} value={embed.url} onFocus={(e) => e.target.select()} />
                <Button variant="secondary" leftIcon={<Copy />} onClick={() => copy(embed.url, 'Link')}>
                  Copy
                </Button>
              </div>
            </FormRow>
            <FormRow label="Embed code" htmlFor="wf-embed">
              <textarea id="wf-embed" readOnly rows={4} className="w-full rounded-lg border border-border-strong bg-surface-2 p-2 font-mono text-xs" value={embed.embed} onFocus={(e) => e.target.select()} />
            </FormRow>
            <div className="flex justify-end">
              <Button leftIcon={<Copy />} onClick={() => copy(embed.embed, 'Embed code')}>
                Copy embed code
              </Button>
            </div>
          </div>
        )}
      </Dialog>
    </div>
  )
}

function CreateDialog({ open, templates, onClose, onCreated }: { open: boolean; templates: Template[]; onClose: () => void; onCreated: (w: WebForm) => void }) {
  const [templateId, setTemplateId] = useState('')
  const [name, setName] = useState('')
  const [password, setPassword] = useState('')
  const [max, setMax] = useState<number | ''>('')
  const [counter, setCounter] = useState<Record<number, { email: string; name: string }>>({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const tpl = templates.find((t) => t.id === (templateId || templates[0]?.id))
  return (
    <Dialog open={open} onClose={onClose} title="New web form" size="lg" description="The first role of the template is the visitor. Later roles are your counter-signers.">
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
            toast.success('Web form published')
            onCreated(w)
          } catch (err) {
            setError(errorMessage(err))
          } finally {
            setBusy(false)
          }
        }}
      >
        {error && <ErrorNote>{error}</ErrorNote>}
        <FormRow label="Template" htmlFor="wf-tpl">
          <select id="wf-tpl" className={inputCls} value={tpl?.id ?? ''} onChange={(e) => setTemplateId(e.target.value)}>
            {templates.map((t) => (
              <option key={t.id} value={t.id}>
                {t.name}
              </option>
            ))}
          </select>
        </FormRow>
        <FormRow label="Form title" htmlFor="wf-title">
          <input id="wf-title" className={inputCls} value={name} placeholder={tpl?.name} onChange={(e) => setName(e.target.value)} />
        </FormRow>
        {tpl?.participants.slice(1).map((p, i) => (
          <div key={i} className="grid gap-2 sm:grid-cols-[8rem_1fr_1fr] sm:items-end">
            <span className="text-sm font-medium">{p.label}</span>
            <FormRow label="Counter-signer email" htmlFor={`wf-c-${i}`}>
              <input id={`wf-c-${i}`} type="email" className={inputCls} placeholder={p.email ?? ''} value={counter[i + 1]?.email ?? ''} onChange={(e) => setCounter((c) => ({ ...c, [i + 1]: { name: c[i + 1]?.name ?? '', email: e.target.value } }))} />
            </FormRow>
            <FormRow label="Name" htmlFor={`wf-cn-${i}`}>
              <input id={`wf-cn-${i}`} className={inputCls} placeholder={p.name ?? ''} value={counter[i + 1]?.name ?? ''} onChange={(e) => setCounter((c) => ({ ...c, [i + 1]: { email: c[i + 1]?.email ?? '', name: e.target.value } }))} />
            </FormRow>
          </div>
        ))}
        <div className="grid gap-3 sm:grid-cols-2">
          <FormRow label="Password (optional)" htmlFor="wf-pw">
            <input id="wf-pw" type="password" className={inputCls} value={password} maxLength={128} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" />
          </FormRow>
          <FormRow label="Response limit (optional)" htmlFor="wf-max">
            <input id="wf-max" type="number" min={1} className={inputCls} value={max} onChange={(e) => setMax(e.target.value ? Number(e.target.value) : '')} />
          </FormRow>
        </div>
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={busy} disabled={!tpl}>
            Publish
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
