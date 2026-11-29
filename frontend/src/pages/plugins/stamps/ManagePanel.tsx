import { useId, useState, type ReactNode } from 'react'
import { FolderPlus, Pencil, Save, Trash2, Upload } from 'lucide-react'
import { postJson, uploadFiles, type ToolResult } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import UploadDropzone from '../../../components/UploadDropzone'
import { Badge, Button, EmptyState, Switch, toast } from '../../../components/ui'
import StampThumb from './StampThumb'
import { deleteCustom, errorText, manageCategory, saveIdentity, updateCustom, type Identity, type Library, type StampItem } from './stampApi'

const STAMP_ACCEPT = {
  'application/pdf': ['.pdf'],
  'image/*': ['.png', '.jpg', '.jpeg', '.webp', '.bmp', '.gif', '.tif', '.tiff'],
}

function fail(title: string, e: unknown) {
  if (!handleGatingError(e)) toast.error(title, errorText(e))
}

function Card({ title, children, action }: { title: string; children: ReactNode; action?: ReactNode }) {
  return (
    <section className="rounded-2xl border border-border bg-surface p-5 shadow-card sm:p-6">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-title text-lg">{title}</h2>
        {action}
      </div>
      {children}
    </section>
  )
}

/** Identity used by dynamic stamps. */
export function IdentityCard({ identity, onSaved }: { identity: Identity; onSaved: () => void }) {
  const id = useId()
  const [form, setForm] = useState(identity)
  const [busy, setBusy] = useState(false)
  const field = (key: 'name' | 'title' | 'organization' | 'email', label: string) => (
    <label className="block text-sm" htmlFor={`${id}-${key}`}>
      <span className="mb-1 block font-medium">{label}</span>
      <input id={`${id}-${key}`} className="field h-10 w-full" value={form[key]} maxLength={200} onChange={(e) => setForm({ ...form, [key]: e.target.value })} />
    </label>
  )
  const save = async () => {
    setBusy(true)
    try {
      await saveIdentity({ name: form.name, title: form.title, organization: form.organization, email: form.email })
      toast.success('Identity saved', 'Dynamic stamps now use these details.')
      onSaved()
    } catch (e) {
      fail('Could not save identity', e)
    } finally {
      setBusy(false)
    }
  }
  return (
    <Card title="Identity for dynamic stamps" action={identity.saved ? <Badge tone="success">Saved</Badge> : <Badge>Not saved</Badge>}>
      <div className="grid gap-3 sm:grid-cols-2">
        {field('name', 'Name')}
        {field('title', 'Title')}
        {field('organization', 'Organization')}
        {field('email', 'Email')}
      </div>
      <Button className="mt-4" leftIcon={<Save />} loading={busy} onClick={save}>
        Save identity
      </Button>
    </Card>
  )
}

/** Create a custom stamp from an image or a PDF page. */
function NewStampCard({ categories, onCreated }: { categories: string[]; onCreated: () => void }) {
  const id = useId()
  const [name, setName] = useState('')
  const [category, setCategory] = useState(categories[0] ?? 'Custom')
  const [page, setPage] = useState(1)
  const [removeWhite, setRemoveWhite] = useState(false)
  const [trim, setTrim] = useState(true)
  const [file, setFile] = useState<File | null>(null)
  const [busy, setBusy] = useState(false)

  const create = async () => {
    if (!file) return
    setBusy(true)
    try {
      const [up] = await uploadFiles([file])
      const res = await postJson<ToolResult>('/api/stamps/custom', {
        name: name.trim() || file.name.replace(/\.[^.]+$/, ''),
        category: category.trim() || 'Custom',
        file_id: up.file_id,
        page,
        trim,
        remove_white_background: removeWhite,
      })
      toast.success('Stamp created', String(res.data.message ?? ''))
      setFile(null)
      setName('')
      onCreated()
    } catch (e) {
      fail('Could not create the stamp', e)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card title="New custom stamp">
      <div className="grid gap-4 lg:grid-cols-2">
        <div>
          <UploadDropzone
            size="sm"
            multiple={false}
            accept={STAMP_ACCEPT}
            onFiles={(f) => setFile(f[0] ?? null)}
            title={file ? file.name : 'Drop a logo, seal or signature image, or a PDF'}
            hint="PNG with transparency works best. PDF pages are rendered with a transparent background."
          />
        </div>
        <div className="space-y-3">
          <label className="block text-sm" htmlFor={`${id}-name`}>
            <span className="mb-1 block font-medium">Stamp name</span>
            <input id={`${id}-name`} className="field h-10 w-full" value={name} maxLength={100} placeholder="Company seal" onChange={(e) => setName(e.target.value)} />
          </label>
          <label className="block text-sm" htmlFor={`${id}-cat`}>
            <span className="mb-1 block font-medium">Category</span>
            <input id={`${id}-cat`} className="field h-10 w-full" list={`${id}-cats`} value={category} maxLength={100} onChange={(e) => setCategory(e.target.value)} />
            <datalist id={`${id}-cats`}>
              {categories.map((c) => (
                <option key={c} value={c} />
              ))}
            </datalist>
          </label>
          {file?.type === 'application/pdf' && (
            <label className="block text-sm" htmlFor={`${id}-page`}>
              <span className="mb-1 block font-medium">PDF page</span>
              <input id={`${id}-page`} type="number" min={1} className="field h-10 w-28" value={page} onChange={(e) => setPage(Math.max(1, Number(e.target.value) || 1))} />
            </label>
          )}
          <Switch checked={trim} onChange={setTrim} label="Trim empty margins" />
          <Switch checked={removeWhite} onChange={setRemoveWhite} label="Make white background transparent" description="For scanned seals and signatures." />
          <Button leftIcon={<Upload />} disabled={!file} loading={busy} onClick={create}>
            Add to library
          </Button>
        </div>
      </div>
    </Card>
  )
}

function CustomStampRow({ stamp, categories, onChanged }: { stamp: StampItem; categories: string[]; onChanged: () => void }) {
  const [name, setName] = useState(stamp.label)
  const [editing, setEditing] = useState(false)
  const run = async (fn: () => Promise<unknown>, what: string) => {
    try {
      await fn()
      onChanged()
    } catch (e) {
      fail(what, e)
    }
  }
  return (
    <li className="flex flex-wrap items-center gap-3 rounded-xl border border-border bg-surface-2 p-2">
      <StampThumb stamp={stamp} width={160} className="w-24 shrink-0 rounded-lg bg-white p-1" />
      {editing ? (
        <form
          className="flex min-w-0 flex-1 gap-2"
          onSubmit={(e) => {
            e.preventDefault()
            setEditing(false)
            if (name.trim() && name.trim() !== stamp.label) void run(() => updateCustom(stamp.id, { name: name.trim() }), 'Rename failed')
          }}
        >
          <input className="field h-8 min-w-0 flex-1" value={name} maxLength={100} onChange={(e) => setName(e.target.value)} aria-label="Stamp name" autoFocus />
          <Button size="sm" type="submit">
            Save
          </Button>
        </form>
      ) : (
        <span className="min-w-0 flex-1 truncate text-sm font-medium" title={stamp.id}>
          {stamp.label}
        </span>
      )}
      <select
        className="field h-8 w-40 text-sm"
        aria-label={`Category of ${stamp.label}`}
        value={stamp.category}
        onChange={(e) => void run(() => updateCustom(stamp.id, { category: e.target.value }), 'Move failed')}
      >
        {categories.map((c) => (
          <option key={c} value={c}>
            {c}
          </option>
        ))}
      </select>
      <Button size="sm" variant="ghost" aria-label={`Rename ${stamp.label}`} onClick={() => setEditing(true)}>
        <Pencil />
      </Button>
      <Button
        size="sm"
        variant="ghost"
        aria-label={`Delete ${stamp.label}`}
        onClick={() => {
          if (window.confirm(`Delete the stamp "${stamp.label}"?`)) void run(() => deleteCustom(stamp.id), 'Delete failed')
        }}
      >
        <Trash2 />
      </Button>
    </li>
  )
}

/** Custom categories and stamps: create, rename, move, delete. */
export default function ManagePanel({ library, onChanged }: { library: Library; onChanged: () => void }) {
  const custom = library.categories.filter((c) => !c.builtin)
  const names = custom.map((c) => c.name)
  const [newCat, setNewCat] = useState('')

  const act = async (body: Parameters<typeof manageCategory>[0], what: string) => {
    try {
      await manageCategory(body)
      onChanged()
    } catch (e) {
      fail(what, e)
    }
  }

  return (
    <div className="space-y-6">
      <IdentityCard key={JSON.stringify(library.identity)} identity={library.identity} onSaved={onChanged} />
      <NewStampCard categories={names.length ? names : ['Custom']} onCreated={onChanged} />
      <Card
        title="Your categories"
        action={
          <form
            className="flex gap-2"
            onSubmit={(e) => {
              e.preventDefault()
              if (newCat.trim()) void act({ action: 'create', name: newCat.trim() }, 'Could not create the category').then(() => setNewCat(''))
            }}
          >
            <input className="field h-9 w-48" placeholder="New category" value={newCat} maxLength={100} onChange={(e) => setNewCat(e.target.value)} aria-label="New category name" />
            <Button size="sm" type="submit" leftIcon={<FolderPlus />}>
              Add
            </Button>
          </form>
        }
      >
        {custom.length === 0 ? (
          <EmptyState compact title="No custom stamps yet" description="Create one above from an image or a PDF page." />
        ) : (
          <div className="space-y-5">
            {custom.map((cat) => (
              <div key={cat.id}>
                <div className="mb-2 flex flex-wrap items-center gap-2">
                  <h3 className="text-sm font-semibold">{cat.name}</h3>
                  <Badge>{cat.stamps.length}</Badge>
                  <span className="flex-1" />
                  <Button
                    size="xs"
                    variant="ghost"
                    onClick={() => {
                      const next = window.prompt('Rename category', cat.name)
                      if (next && next.trim() && next.trim() !== cat.name) void act({ action: 'rename', name: cat.name, new_name: next.trim() }, 'Rename failed')
                    }}
                  >
                    Rename
                  </Button>
                  <Button
                    size="xs"
                    variant="ghost"
                    onClick={() => {
                      if (cat.stamps.length === 0) {
                        void act({ action: 'delete', name: cat.name }, 'Delete failed')
                        return
                      }
                      const target = window.prompt(
                        `Delete "${cat.name}". Move its ${cat.stamps.length} stamp(s) to which category? Leave empty to delete them too.`,
                        names.find((n) => n !== cat.name) ?? 'Custom',
                      )
                      if (target === null) return
                      void act(
                        target.trim() ? { action: 'delete', name: cat.name, stamps: 'move', move_to: target.trim() } : { action: 'delete', name: cat.name, stamps: 'delete' },
                        'Delete failed',
                      )
                    }}
                  >
                    Delete
                  </Button>
                </div>
                <ul className="space-y-2">
                  {cat.stamps.map((s) => (
                    <CustomStampRow key={s.id} stamp={s} categories={names} onChanged={onChanged} />
                  ))}
                </ul>
              </div>
            ))}
          </div>
        )}
      </Card>
    </div>
  )
}
