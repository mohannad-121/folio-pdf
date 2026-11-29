/** Templates: reusable documents with role slots. Use one to start an agreement in seconds. */
import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { LayoutTemplate, Pencil, Plus, Send, Trash } from 'lucide-react'
import { Button, Card, Dialog, EmptyState, Skeleton, toast } from '../../../components/ui'
import { applyTemplate, deleteTemplate, errorMessage, fmtDate, listTemplates, type Template } from './esignApi'
import { ErrorNote, FormRow, inputCls, PageHeader, SubNav } from './ui'

export default function Templates() {
  const [items, setItems] = useState<Template[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [using, setUsing] = useState<Template | null>(null)
  const load = useCallback(() => listTemplates().then((r) => setItems(r.items), (e: unknown) => setError(errorMessage(e))), [])
  useEffect(() => {
    void load()
  }, [load])

  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:py-10">
      <PageHeader
        eyebrow="E-signatures"
        title="Templates"
        description="Save a document with its roles and fields once. Fill in names and emails to send it again, use it for bulk send, or publish it as a web form."
        actions={
          <Link to="/esign/templates/new">
            <Button leftIcon={<Plus />}>New template</Button>
          </Link>
        }
      />
      <SubNav />
      {error && <ErrorNote className="mb-4">{error}</ErrorNote>}
      {!items ? (
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-36 rounded-xl" />
          ))}
        </div>
      ) : items.length === 0 ? (
        <Card padding="md">
          <EmptyState
            icon={<LayoutTemplate />}
            title="No templates yet"
            description="Create one from a PDF, or save a sent agreement as a template from its detail page."
            action={
              <Link to="/esign/templates/new">
                <Button leftIcon={<Plus />}>New template</Button>
              </Link>
            }
          />
        </Card>
      ) : (
        <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {items.map((t) => (
            <li key={t.id}>
              <Card padding="md" className="flex h-full flex-col gap-3">
                <div className="min-w-0">
                  <h2 className="truncate font-semibold">{t.name}</h2>
                  <p className="text-xs text-muted">
                    {t.participants.map((p) => p.label).join(', ')} · {t.fields.length} fields · updated {fmtDate(t.updated, false)}
                  </p>
                </div>
                <div className="mt-auto flex flex-wrap gap-2">
                  <Button size="sm" leftIcon={<Send />} onClick={() => setUsing(t)}>
                    Use
                  </Button>
                  <Link to={`/esign/templates/${t.id}/edit`}>
                    <Button size="sm" variant="secondary" leftIcon={<Pencil />}>
                      Edit
                    </Button>
                  </Link>
                  <Button
                    size="sm"
                    variant="ghost"
                    aria-label={`Delete ${t.name}`}
                    onClick={async () => {
                      if (!window.confirm(`Delete the template "${t.name}"? Web forms using it stop accepting responses.`)) return
                      try {
                        await deleteTemplate(t.id)
                        toast.success('Template deleted')
                        void load()
                      } catch (e) {
                        toast.error('Could not delete', errorMessage(e))
                      }
                    }}
                  >
                    <Trash size={14} aria-hidden="true" />
                  </Button>
                </div>
              </Card>
            </li>
          ))}
        </ul>
      )}
      <UseDialog key={using?.id ?? "none"} template={using} onClose={() => setUsing(null)} />
    </div>
  )
}

function UseDialog({ template, onClose }: { template: Template | null; onClose: () => void }) {
  const navigate = useNavigate()
  const [slots, setSlots] = useState<Record<number, { email: string; name: string }>>({})
  const [busy, setBusy] = useState<'draft' | 'send' | null>(null)
  const [error, setError] = useState<string | null>(null)
  if (!template) return null
  const go = async (send: boolean) => {
    setBusy(send ? 'send' : 'draft')
    setError(null)
    try {
      const participants = template.participants
        .map((p, i) => ({ index: i, email: (slots[i]?.email ?? '').trim() || p.email || '', name: (slots[i]?.name ?? '').trim() || p.name || '' }))
        .filter((s) => s.email)
      const a = await applyTemplate(template.id, { participants, send })
      toast.success(send ? 'Sent for signature' : 'Draft created')
      navigate(send ? `/esign/${a.id}` : `/esign/${a.id}/edit`)
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setBusy(null)
    }
  }
  return (
    <Dialog open onClose={onClose} title={`Use "${template.name}"`} description="Enter who fills each role. Roles with a default email can be left blank." size="lg">
      <div className="space-y-3 p-5">
        {error && <ErrorNote>{error}</ErrorNote>}
        {template.participants.map((p, i) => (
          <div key={i} className="grid gap-2 sm:grid-cols-[8rem_1fr_1fr] sm:items-end">
            <span className="text-sm font-medium">{p.label}</span>
            <FormRow label="Email" htmlFor={`tu-email-${i}`}>
              <input id={`tu-email-${i}`} type="email" className={inputCls} placeholder={p.email ?? ''} value={slots[i]?.email ?? ''} onChange={(e) => setSlots((s) => ({ ...s, [i]: { name: s[i]?.name ?? '', email: e.target.value } }))} />
            </FormRow>
            <FormRow label="Name" htmlFor={`tu-name-${i}`}>
              <input id={`tu-name-${i}`} className={inputCls} placeholder={p.name ?? ''} value={slots[i]?.name ?? ''} onChange={(e) => setSlots((s) => ({ ...s, [i]: { email: s[i]?.email ?? '', name: e.target.value } }))} />
            </FormRow>
          </div>
        ))}
        <div className="flex justify-end gap-2 pt-2">
          <Button variant="secondary" loading={busy === 'draft'} onClick={() => void go(false)}>
            Review first
          </Button>
          <Button leftIcon={<Send />} loading={busy === 'send'} onClick={() => void go(true)}>
            Send now
          </Button>
        </div>
      </div>
    </Dialog>
  )
}
