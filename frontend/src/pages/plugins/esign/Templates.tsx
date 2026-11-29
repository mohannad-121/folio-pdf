/** Templates: reusable documents with role slots. Use one to start an agreement in seconds. */
import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { Building2, CopyPlus, LayoutTemplate, Palette, Pencil, Plus, Send, Trash, Workflow } from 'lucide-react'
import { Badge, Button, Card, Dialog, EmptyState, Skeleton, toast } from '../../../components/ui'
import { applyTemplate, deleteTemplate, duplicateTemplate, errorMessage, fmtDate, listTemplates, type Template } from './esignApi'
import { ErrorNote, FormRow, inputCls, PageHeader, SubNav } from './ui'
import { useT } from '../../../lib/i18n'

export default function Templates() {
  const tr = useT()
  const [items, setItems] = useState<Template[] | null>(null)
  const [shared, setShared] = useState<Template[]>([])
  const [error, setError] = useState<string | null>(null)
  const [using, setUsing] = useState<Template | null>(null)
  const [copying, setCopying] = useState<string | null>(null)
  const load = useCallback(
    () =>
      listTemplates().then(
        (r) => {
          setItems(r.items)
          setShared(r.shared ?? [])
        },
        (e: unknown) => setError(errorMessage(e)),
      ),
    [],
  )
  const duplicate = async (t: Template) => {
    setCopying(t.id)
    try {
      const copy = await duplicateTemplate(t.id)
      toast.success(tr('esign.templates.copiedToYourTemplates'), copy.name)
      void load()
    } catch (e) {
      toast.error(tr('esign.templates.couldNotCopyTheTemplate'), errorMessage(e))
    } finally {
      setCopying(null)
    }
  }
  useEffect(() => {
    void load()
  }, [load])

  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:py-10">
      <PageHeader
        eyebrow={tr('common.eSignatures')}
        title={tr('common.templates')}
        description={tr('esign.templates.saveADocumentWithIts')}
        actions={
          <div className="flex flex-wrap gap-2">
            <Link to="/esign/branding">
              <Button variant="ghost" leftIcon={<Palette />}>
                {tr('common.branding')}
              </Button>
            </Link>
            <Link to="/esign/workflows">
              <Button variant="secondary" leftIcon={<Workflow />}>
                {tr('common.workflows')}
              </Button>
            </Link>
            <Link to="/esign/templates/new">
              <Button leftIcon={<Plus />}>{tr('esign.templates.newTemplate')}</Button>
            </Link>
          </div>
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
            title={tr('esign.templates.noTemplatesYet')}
            description={tr('esign.templates.createOneFromAPdf')}
            action={
              <Link to="/esign/templates/new">
                <Button leftIcon={<Plus />}>{tr('esign.templates.newTemplate')}</Button>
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
                    {t.participants.map((p) => p.label).join(', ')} {tr('esign.templates.lengthFieldsUpdatedDate', { length: t.fields.length, date: fmtDate(t.updated, false) })}
                  </p>
                </div>
                <div className="mt-auto flex flex-wrap gap-2">
                  <Button size="sm" leftIcon={<Send />} onClick={() => setUsing(t)}>
                    {tr('common.use')}
                  </Button>
                  <Link to={`/esign/templates/${t.id}/edit`}>
                    <Button size="sm" variant="secondary" leftIcon={<Pencil />}>
                      {tr('common.edit')}
                    </Button>
                  </Link>
                  <Button
                    size="sm"
                    variant="ghost"
                    aria-label={tr('esign.templates.deleteName', { name: t.name })}
                    onClick={async () => {
                      if (!window.confirm(tr('esign.templates.deleteTheTemplateNameWeb', { name: t.name }))) return
                      try {
                        await deleteTemplate(t.id)
                        toast.success(tr('esign.templates.templateDeleted'))
                        void load()
                      } catch (e) {
                        toast.error(tr('common.couldNotDelete'), errorMessage(e))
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
      {shared.length > 0 && (
        <section aria-labelledby="shared-templates" className="mt-10">
          <h2 id="shared-templates" className="mb-1 text-lg font-semibold tracking-tight">
            {tr('esign.templates.sharedWithYourOrganization')}
          </h2>
          <p className="mb-3 text-sm text-muted">{tr('esign.templates.useTheseAsTheyAre')}</p>
          <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {shared.map((t) => (
              <li key={t.id}>
                <Card padding="md" className="flex h-full flex-col gap-3">
                  <div className="min-w-0">
                    <h3 className="truncate font-semibold">{t.name}</h3>
                    <p className="text-xs text-muted">
                      {t.participants.map((p) => p.label).join(', ')} {tr('esign.templates.lengthFields', { length: t.fields.length })}
                    </p>
                    {t.shared && (
                      <Badge tone="accent" className="mt-2">
                        <Building2 size={11} aria-hidden="true" /> {t.shared.org_name}
                      </Badge>
                    )}
                  </div>
                  <div className="mt-auto flex flex-wrap gap-2">
                    <Button size="sm" leftIcon={<Send />} onClick={() => setUsing(t)}>
                      {tr('common.use')}
                    </Button>
                    <Button size="sm" variant="secondary" leftIcon={<CopyPlus />} loading={copying === t.id} onClick={() => void duplicate(t)}>
                      {tr('common.duplicateToMine')}
                    </Button>
                  </div>
                </Card>
              </li>
            ))}
          </ul>
        </section>
      )}
      <UseDialog key={using?.id ?? "none"} template={using} onClose={() => setUsing(null)} />
    </div>
  )
}

function UseDialog({ template, onClose }: { template: Template | null; onClose: () => void }) {
  const tr = useT()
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
      toast.success(send ? tr('common.sentForSignature') : tr('esign.templates.draftCreated'))
      navigate(send ? `/esign/${a.id}` : `/esign/${a.id}/edit`)
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setBusy(null)
    }
  }
  return (
    <Dialog open onClose={onClose} title={tr('esign.templates.useName', { name: template.name })} description={tr('esign.templates.enterWhoFillsEachRole')} size="lg">
      <div className="space-y-3 p-5">
        {error && <ErrorNote>{error}</ErrorNote>}
        {template.participants.map((p, i) => (
          <div key={i} className="grid gap-2 sm:grid-cols-[8rem_1fr_1fr] sm:items-end">
            <span className="text-sm font-medium">{p.label}</span>
            <FormRow label={tr('common.email')} htmlFor={`tu-email-${i}`}>
              <input id={`tu-email-${i}`} type="email" className={inputCls} placeholder={p.email ?? ''} value={slots[i]?.email ?? ''} onChange={(e) => setSlots((s) => ({ ...s, [i]: { name: s[i]?.name ?? '', email: e.target.value } }))} />
            </FormRow>
            <FormRow label={tr('common.name')} htmlFor={`tu-name-${i}`}>
              <input id={`tu-name-${i}`} className={inputCls} placeholder={p.name ?? ''} value={slots[i]?.name ?? ''} onChange={(e) => setSlots((s) => ({ ...s, [i]: { email: s[i]?.email ?? '', name: e.target.value } }))} />
            </FormRow>
          </div>
        ))}
        <div className="flex justify-end gap-2 pt-2">
          <Button variant="secondary" loading={busy === 'draft'} onClick={() => void go(false)}>
            {tr('esign.templates.reviewFirst')}
          </Button>
          <Button leftIcon={<Send />} loading={busy === 'send'} onClick={() => void go(true)}>
            {tr('esign.templates.sendNow')}
          </Button>
        </div>
      </div>
    </Dialog>
  )
}
