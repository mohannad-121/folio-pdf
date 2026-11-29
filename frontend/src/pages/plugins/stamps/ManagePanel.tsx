import { useEffect, useId, useState, type ReactNode } from 'react'
import clsx from 'clsx'
import { Building2, Copy, FolderPlus, Pencil, Save, Sparkles, Trash2, Upload } from 'lucide-react'
import { postJson, uploadFiles, type ToolResult } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import UploadDropzone from '../../../components/UploadDropzone'
import { Badge, Button, EmptyState, Switch, toast } from '../../../components/ui'
import StampThumb from './StampThumb'
import {
  DEFAULT_DYNAMIC,
  DYNAMIC_FONTS,
  PLACEHOLDERS,
  deleteCustom,
  duplicateCustom,
  errorText,
  expandTemplate,
  manageCategory,
  previewPath,
  saveIdentity,
  unknownPlaceholders,
  updateCustom,
  useBlobUrl,
  type DynamicFont,
  type DynamicSpec,
  type Identity,
  type Library,
  type StampItem,
} from './stampApi'
import { translate, useT } from '../../../lib/i18n'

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
  const tr = useT()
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
      toast.success(tr('stamps.managePanel.identitySaved'), tr('stamps.managePanel.dynamicStampsNowUseThese'))
      onSaved()
    } catch (e) {
      fail(tr('stamps.managePanel.couldNotSaveIdentity'), e)
    } finally {
      setBusy(false)
    }
  }
  return (
    <Card title={tr('stamps.managePanel.identityForDynamicStamps')} action={identity.saved ? <Badge tone="success">{tr('common.saved')}</Badge> : <Badge>{tr('stamps.managePanel.notSaved')}</Badge>}>
      <div className="grid gap-3 sm:grid-cols-2">
        {field('name', 'Name')}
        {field('title', 'Title')}
        {field('organization', 'Organization')}
        {field('email', 'Email')}
      </div>
      <Button className="mt-4" leftIcon={<Save />} loading={busy} onClick={save}>
        {tr('stamps.managePanel.saveIdentity')}
      </Button>
    </Card>
  )
}

/** Create a custom stamp from an image or a PDF page. */
function NewStampCard({ categories, identity, onCreated }: { categories: string[]; identity: Identity; onCreated: () => void }) {
  const tr = useT()
  const id = useId()
  const [name, setName] = useState('')
  const [category, setCategory] = useState(categories[0] ?? 'Custom')
  const [page, setPage] = useState(1)
  const [removeWhite, setRemoveWhite] = useState(false)
  const [trim, setTrim] = useState(true)
  const [file, setFile] = useState<File | null>(null)
  const [busy, setBusy] = useState(false)
  const [dynamic, setDynamic] = useState(false)
  const [spec, setSpec] = useState<DynamicSpec>(DEFAULT_DYNAMIC)
  const local = useFileUrl(file)
  const templateOk = !dynamic || (spec.dynamic_template.trim().length > 0 && unknownPlaceholders(spec.dynamic_template).length === 0)

  const create = async () => {
    if (!file && !dynamic) return
    setBusy(true)
    try {
      const up = file ? (await uploadFiles([file]))[0] : null
      const res = await postJson<ToolResult>('/api/stamps/custom', {
        name: name.trim() || (file ? file.name.replace(/\.[^.]+$/, '') : 'Dynamic stamp'),
        category: category.trim() || 'Custom',
        file_id: up?.file_id,
        page,
        trim,
        remove_white_background: removeWhite,
        ...(dynamic ? spec : {}),
      })
      toast.success(tr('stamps.managePanel.stampCreated'), String(res.data.message ?? ''))
      setFile(null)
      setName('')
      setDynamic(false)
      onCreated()
    } catch (e) {
      fail(tr('stamps.managePanel.couldNotCreateTheStamp'), e)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card title={tr('stamps.managePanel.newCustomStamp')}>
      <div className="grid gap-4 lg:grid-cols-2">
        <div>
          <UploadDropzone
            size="sm"
            multiple={false}
            accept={STAMP_ACCEPT}
            onFiles={(f) => setFile(f[0] ?? null)}
            title={file ? file.name : tr('stamps.managePanel.dropALogoSealOr')}
            hint={tr('stamps.managePanel.pngWithTransparencyWorksBest')}
          />
        </div>
        <div className="space-y-3">
          <label className="block text-sm" htmlFor={`${id}-name`}>
            <span className="mb-1 block font-medium">{tr('stamps.managePanel.stampName')}</span>
            <input id={`${id}-name`} className="field h-10 w-full" value={name} maxLength={100} placeholder={tr('stamps.managePanel.companySeal')} onChange={(e) => setName(e.target.value)} />
          </label>
          <label className="block text-sm" htmlFor={`${id}-cat`}>
            <span className="mb-1 block font-medium">{tr('common.category')}</span>
            <input id={`${id}-cat`} className="field h-10 w-full" list={`${id}-cats`} value={category} maxLength={100} onChange={(e) => setCategory(e.target.value)} />
            <datalist id={`${id}-cats`}>
              {categories.map((c) => (
                <option key={c} value={c} />
              ))}
            </datalist>
          </label>
          {file?.type === 'application/pdf' && (
            <label className="block text-sm" htmlFor={`${id}-page`}>
              <span className="mb-1 block font-medium">{tr('stamps.managePanel.pdfPage')}</span>
              <input id={`${id}-page`} type="number" min={1} className="field h-10 w-28" value={page} onChange={(e) => setPage(Math.max(1, Number(e.target.value) || 1))} />
            </label>
          )}
          <Switch checked={trim} onChange={setTrim} label={tr('stamps.managePanel.trimEmptyMargins')} />
          <Switch checked={removeWhite} onChange={setRemoveWhite} label={tr('stamps.managePanel.makeWhiteBackgroundTransparent')} description={tr('stamps.managePanel.forScannedSealsAndSignatures')} />
          <Switch checked={dynamic} onChange={setDynamic} label={tr('stamps.managePanel.addDynamicText')} description={tr('stamps.managePanel.yourNameEMailDate')} />
          <Button leftIcon={<Upload />} disabled={(!file && !dynamic) || !templateOk} loading={busy} onClick={create}>
            {tr('stamps.managePanel.addToLibrary')}
          </Button>
        </div>
      </div>
      {dynamic && (
        <div className="mt-5 border-t border-border pt-5">
          <DynamicEditor value={spec} onChange={setSpec} imageUrl={local.url} aspect={local.aspect} identity={identity} />
          {file?.type === 'application/pdf' && <p className="mt-2 text-xs text-muted">{tr('stamps.managePanel.thePreviewShowsAPlain')}</p>}
        </div>
      )}
    </Card>
  )
}

function CustomStampRow({ stamp, categories, identity, onChanged }: { stamp: StampItem; categories: string[]; identity: Identity; onChanged: () => void }) {
  const tr = useT()
  const [name, setName] = useState(stamp.label)
  const [editing, setEditing] = useState(false)
  const [dynEdit, setDynEdit] = useState(false)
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
          <input className="field h-8 min-w-0 flex-1" value={name} maxLength={100} onChange={(e) => setName(e.target.value)} aria-label={tr('stamps.managePanel.stampName')} autoFocus />
          <Button size="sm" type="submit">
            {tr('common.save')}
          </Button>
        </form>
      ) : (
        <span className="min-w-0 flex-1 truncate text-sm font-medium" title={stamp.id}>
          {stamp.label}
        </span>
      )}
      <select
        className="field h-8 w-40 text-sm"
        aria-label={tr('stamps.managePanel.categoryOfLabel', { label: stamp.label })}
        value={stamp.category}
        onChange={(e) => void run(() => updateCustom(stamp.id, { category: e.target.value }), 'Move failed')}
      >
        {categories.map((c) => (
          <option key={c} value={c}>
            {c}
          </option>
        ))}
      </select>
      <Button size="sm" variant="ghost" aria-label={tr('stamps.managePanel.renameLabel', { label: stamp.label })} onClick={() => setEditing(true)}>
        <Pencil />
      </Button>
      <Button size="sm" variant={stamp.dynamic ? 'secondary' : 'ghost'} aria-expanded={dynEdit} aria-label={tr('stamps.managePanel.dynamicTextOfLabel', { label: stamp.label })} title={tr('stamps.managePanel.dynamicText')} onClick={() => setDynEdit((v) => !v)}>
        <Sparkles />
      </Button>
      <Button
        size="sm"
        variant="ghost"
        aria-label={tr('stamps.managePanel.deleteLabel', { label: stamp.label })}
        onClick={() => {
          if (window.confirm(tr('stamps.managePanel.deleteTheStampLabel', { label: stamp.label }))) void run(() => deleteCustom(stamp.id), 'Delete failed')
        }}
      >
        <Trash2 />
      </Button>
      {dynEdit && <DynamicRowEditor stamp={stamp} identity={identity} onDone={() => setDynEdit(false)} onChanged={onChanged} />}
    </li>
  )
}

function DynamicRowEditor({ stamp, identity, onDone, onChanged }: { stamp: StampItem; identity: Identity; onDone: () => void; onChanged: () => void }) {
  const tr = useT()
  const [spec, setSpec] = useState<DynamicSpec>({
    dynamic_template: stamp.dynamic_template ?? DEFAULT_DYNAMIC.dynamic_template,
    text_rect: stamp.text_rect ?? DEFAULT_DYNAMIC.text_rect,
    font: stamp.font ?? DEFAULT_DYNAMIC.font,
    size: stamp.size ?? DEFAULT_DYNAMIC.size,
    colour: stamp.colour ?? DEFAULT_DYNAMIC.colour,
  })
  const [busy, setBusy] = useState(false)
  const base = useBlobUrl(previewPath(stamp, 576, undefined, true))
  const ok = spec.dynamic_template.trim().length > 0 && unknownPlaceholders(spec.dynamic_template).length === 0
  const save = async (body: Partial<DynamicSpec>) => {
    setBusy(true)
    try {
      await updateCustom(stamp.id, body)
      toast.success(body.dynamic_template === '' ? tr('stamps.managePanel.dynamicTextRemoved') : tr('stamps.managePanel.dynamicTextSaved'))
      onDone()
      onChanged()
    } catch (e) {
      fail(tr('stamps.managePanel.couldNotSaveTheDynamic'), e)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="w-full rounded-lg border border-border bg-surface p-3">
      <DynamicEditor value={spec} onChange={setSpec} imageUrl={base.url} aspect={base.aspect} identity={identity} />
      <div className="mt-3 flex flex-wrap gap-2">
        <Button size="sm" leftIcon={<Save />} loading={busy} disabled={!ok} onClick={() => void save(spec)}>
          {tr('stamps.managePanel.saveDynamicText')}
        </Button>
        {stamp.dynamic && (
          <Button size="sm" variant="ghost" disabled={busy} onClick={() => void save({ dynamic_template: '' })}>
            {tr('stamps.managePanel.removeDynamicText')}
          </Button>
        )}
        <Button size="sm" variant="ghost" onClick={onDone}>
          {tr('common.cancel')}
        </Button>
      </div>
    </div>
  )
}

/** Custom categories and stamps: create, rename, move, delete. */
export default function ManagePanel({ library, onChanged }: { library: Library; onChanged: () => void }) {
  const tr = useT()
  const custom = library.categories.filter((c) => !c.builtin && !c.shared)
  const shared = library.categories.filter((c) => c.shared).flatMap((c) => c.stamps)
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
      <NewStampCard categories={names.length ? names : ['Custom']} identity={library.identity} onCreated={onChanged} />
      {shared.length > 0 && <OrganizationCard stamps={shared} onChanged={onChanged} />}
      <Card
        title={tr('stamps.managePanel.yourCategories')}
        action={
          <form
            className="flex gap-2"
            onSubmit={(e) => {
              e.preventDefault()
              if (newCat.trim()) void act({ action: 'create', name: newCat.trim() }, 'Could not create the category').then(() => setNewCat(''))
            }}
          >
            <input className="field h-9 w-48" placeholder={tr('stamps.managePanel.newCategory')} value={newCat} maxLength={100} onChange={(e) => setNewCat(e.target.value)} aria-label={tr('stamps.managePanel.newCategoryName')} />
            <Button size="sm" type="submit" leftIcon={<FolderPlus />}>
              {tr('common.add2')}
            </Button>
          </form>
        }
      >
        {custom.length === 0 ? (
          <EmptyState compact title={tr('stamps.managePanel.noCustomStampsYet')} description={tr('stamps.managePanel.createOneAboveFromAn')} />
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
                      const next = window.prompt(tr('stamps.managePanel.renameCategory'), cat.name)
                      if (next && next.trim() && next.trim() !== cat.name) void act({ action: 'rename', name: cat.name, new_name: next.trim() }, 'Rename failed')
                    }}
                  >
                    {tr('stamps.managePanel.rename')}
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
                        tr('stamps.managePanel.deleteNameMoveItsLength', { name: cat.name, length: cat.stamps.length }),
                        names.find((n) => n !== cat.name) ?? 'Custom',
                      )
                      if (target === null) return
                      void act(
                        target.trim() ? { action: 'delete', name: cat.name, stamps: 'move', move_to: target.trim() } : { action: 'delete', name: cat.name, stamps: 'delete' },
                        'Delete failed',
                      )
                    }}
                  >
                    {tr('common.delete')}
                  </Button>
                </div>
                <ul className="space-y-2">
                  {cat.stamps.map((s) => (
                    <CustomStampRow key={s.id} stamp={s} categories={names} identity={library.identity} onChanged={onChanged} />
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

// ---- dynamic text editor (live preview) -------------------------------------------------------

const RECT_PRESETS: { label: string; rect: [number, number, number, number] }[] = [
  { get label() { return translate('stamps.managePanel.bottom') }, rect: [0.06, 0.55, 0.94, 0.95] },
  { get label() { return translate('stamps.managePanel.top') }, rect: [0.06, 0.05, 0.94, 0.45] },
  { get label() { return translate('stamps.managePanel.middle') }, rect: [0.06, 0.3, 0.94, 0.7] },
  { get label() { return translate('stamps.managePanel.wholeStamp') }, rect: [0.05, 0.08, 0.95, 0.92] },
]

/**
 * Editor for a dynamic custom stamp: template with placeholder chips, text box, font, size and
 * colour, with a live preview of the text over the stamp image (expanded with your identity and
 * the current date and time; the real values are filled in when the stamp is placed).
 */
export function DynamicEditor({ value, onChange, imageUrl, aspect, identity }: { value: DynamicSpec; onChange: (v: DynamicSpec) => void; imageUrl: string | null; aspect: number | null; identity: Identity }) {
  const tr = useT()
  const id = useId()
  const [now, setNow] = useState(() => new Date())
  useEffect(() => {
    const t = window.setInterval(() => setNow(new Date()), 30_000)
    return () => window.clearInterval(t)
  }, [])
  const lines = expandTemplate(value.dynamic_template, identity, now)
  const bad = unknownPlaceholders(value.dynamic_template)
  const font = DYNAMIC_FONTS.find((f) => f.value === value.font) ?? DYNAMIC_FONTS[0]
  const [x0, y0, x1, y1] = value.text_rect
  const ratio = aspect && aspect > 0 ? aspect : 220 / 600
  // The preview is 288 px wide = 2x the stamp's natural 144 pt width, so 1 pt = 2 px.
  const previewW = 288
  const scale = previewW / 144
  const boxW = (x1 - x0) * previewW
  const boxH = (y1 - y0) * previewW * ratio
  const longest = Math.max(1, ...lines.map((l) => l.length))
  // Same shrink-to-fit idea as the server: fit the widest line and the line count into the box.
  const fit = Math.min(value.size * scale, boxW / (longest * 0.55), boxH / (Math.max(1, lines.length) * 1.2))
  const insert = (ph: string) => onChange({ ...value, dynamic_template: value.dynamic_template ? `${value.dynamic_template} ${ph}` : ph })
  const setRect = (i: number, v: number) => {
    const r = [...value.text_rect] as [number, number, number, number]
    r[i] = Math.min(1, Math.max(0, v))
    if (r[0] < r[2] - 0.02 && r[1] < r[3] - 0.02) onChange({ ...value, text_rect: r })
  }
  return (
    <div className="grid gap-4 md:grid-cols-[minmax(0,1fr)_18rem]">
      <div className="space-y-3">
        <label className="block text-sm" htmlFor={`${id}-tpl`}>
          <span className="mb-1 block font-medium">{tr('common.stampText')}</span>
          <textarea id={`${id}-tpl`} className="field min-h-[4.5rem] w-full font-mono text-sm" maxLength={300} value={value.dynamic_template} aria-invalid={bad.length > 0} aria-describedby={`${id}-tplh`} onChange={(e) => onChange({ ...value, dynamic_template: e.target.value })} />
          <span id={`${id}-tplh`} className={clsx('mt-1 block text-xs', bad.length ? 'text-red-600 dark:text-red-400' : 'text-muted')}>
            {bad.length ? tr('stamps.managePanel.unknownPlaceholderValueMap', { value: bad.length > 1 ? 's' : '', map: bad.map((b) => `{${b}}`).join(', ') }) : tr('stamps.managePanel.filledInWhenTheStamp')}
          </span>
        </label>
        <div className="flex flex-wrap gap-1.5" role="group" aria-label={tr('stamps.managePanel.insertPlaceholder')}>
          {PLACEHOLDERS.map((ph) => (
            <button key={ph} type="button" onClick={() => insert(ph)} className="rounded-full border border-border bg-surface-2 px-2 py-0.5 font-mono text-xs hover:border-brand-400 hover:text-brand-700 focus-visible:outline-2 focus-visible:outline-brand-500 dark:hover:text-brand-300">
              {ph}
            </button>
          ))}
        </div>
        <div className="grid gap-3 sm:grid-cols-3">
          <label className="block text-sm" htmlFor={`${id}-font`}>
            <span className="mb-1 block font-medium">{tr('common.font')}</span>
            <select id={`${id}-font`} className="field h-9 w-full" value={value.font} onChange={(e) => onChange({ ...value, font: e.target.value as DynamicFont })}>
              {DYNAMIC_FONTS.map((f) => (
                <option key={f.value} value={f.value}>
                  {f.label}
                </option>
              ))}
            </select>
          </label>
          <label className="block text-sm" htmlFor={`${id}-size`}>
            <span className="mb-1 block font-medium">{tr('stamps.managePanel.sizePt')}</span>
            <input id={`${id}-size`} type="number" min={3} max={72} step={0.5} className="field h-9 w-full" value={value.size} onChange={(e) => onChange({ ...value, size: Math.min(72, Math.max(3, Number(e.target.value) || 9)) })} />
          </label>
          <label className="block text-sm" htmlFor={`${id}-col`}>
            <span className="mb-1 block font-medium">{tr('common.colour')}</span>
            <input id={`${id}-col`} type="color" className="h-9 w-full cursor-pointer rounded-lg border border-border bg-surface" value={value.colour} onChange={(e) => onChange({ ...value, colour: e.target.value.toUpperCase() })} />
          </label>
        </div>
        <fieldset>
          <legend className="mb-1 text-sm font-medium">{tr('common.textBox')}</legend>
          <div className="mb-2 flex flex-wrap gap-1.5">
            {RECT_PRESETS.map((p) => (
              <button key={p.label} type="button" aria-pressed={p.rect.every((v, i) => Math.abs(v - value.text_rect[i]) < 0.001)} onClick={() => onChange({ ...value, text_rect: p.rect })} className="rounded-md border border-border px-2 py-0.5 text-xs hover:bg-surface-2 aria-pressed:border-brand-500 aria-pressed:bg-brand-50 dark:aria-pressed:bg-brand-500/15">
                {p.label}
              </button>
            ))}
          </div>
          <div className="grid grid-cols-2 gap-x-3 gap-y-1 text-xs">
            {(['Left', 'Top', 'Right', 'Bottom'] as const).map((label, i) => (
              <label key={label} className="flex items-center gap-2">
                <span className="w-12 text-muted">{label}</span>
                <input type="range" min={0} max={1} step={0.01} value={value.text_rect[i]} onChange={(e) => setRect(i, Number(e.target.value))} className="flex-1 accent-brand-600" aria-valuetext={`${Math.round(value.text_rect[i] * 100)}%`} />
              </label>
            ))}
          </div>
        </fieldset>
      </div>
      <div>
        <p className="mb-1 text-sm font-medium">{tr('stamps.managePanel.livePreview')}</p>
        <div className="relative overflow-hidden rounded-lg border border-border bg-white" style={{ width: previewW, maxWidth: '100%', aspectRatio: `1 / ${ratio}` }} aria-label={tr('stamps.managePanel.stampPreview')} role="img">
          {imageUrl ? <img src={imageUrl} alt="" className="absolute inset-0 h-full w-full object-fill" draggable={false} /> : <div className="absolute inset-[3px] rounded-[14px] border-[4px]" style={{ borderColor: value.colour }} />}
          <div
            className="absolute flex flex-col items-center justify-center overflow-hidden text-center leading-[1.2] outline-1 outline-dashed outline-brand-400/60"
            style={{ left: `${x0 * 100}%`, top: `${y0 * 100}%`, width: `${(x1 - x0) * 100}%`, height: `${(y1 - y0) * 100}%`, fontFamily: font.css, fontWeight: font.bold ? 700 : 400, color: value.colour, fontSize: Math.max(4, fit) }}
          >
            {lines.map((l, i) => (
              <span key={i} className="block max-w-full whitespace-nowrap">
                {l}
              </span>
            ))}
          </div>
        </div>
        <p className="mt-1 text-xs text-muted">{tr('stamps.managePanel.previewUsesYourIdentity')}{identity.name || tr('stamps.managePanel.noNameYet')}{tr('stamps.managePanel.andTheCurrentTime')}</p>
      </div>
    </div>
  )
}

/** Object URL of a local image file for the live preview (revoked when it changes). */
function useFileUrl(file: File | null): { url: string | null; aspect: number | null } {
  const [state, setState] = useState<{ file: File | null; url: string | null; aspect: number | null }>({ file: null, url: null, aspect: null })
  useEffect(() => {
    if (!file || !file.type.startsWith('image/')) return
    const url = URL.createObjectURL(file)
    const img = new Image()
    img.onload = () => setState({ file, url, aspect: img.naturalWidth ? img.naturalHeight / img.naturalWidth : null })
    img.src = url
    return () => URL.revokeObjectURL(url)
  }, [file])
  return state.file === file ? { url: state.url, aspect: state.aspect } : { url: null, aspect: null }
}

/** Shared organization stamps: read-only here, with "Duplicate to mine". */
function OrganizationCard({ stamps, onChanged }: { stamps: StampItem[]; onChanged: () => void }) {
  const tr = useT()
  const [busy, setBusy] = useState<string | null>(null)
  const dup = async (s: StampItem) => {
    setBusy(s.id)
    try {
      const r = await duplicateCustom(s.id)
      toast.success(tr('stamps.managePanel.copiedToYourStamps'), tr('stamps.managePanel.labelIsNowInCategory', { label: r.stamp.label, category: r.stamp.category }))
      onChanged()
    } catch (e) {
      fail(tr('stamps.managePanel.couldNotDuplicateTheStamp'), e)
    } finally {
      setBusy(null)
    }
  }
  return (
    <Card title={tr('stamps.managePanel.organizationStamps')} action={<Badge tone="info">{tr('stamps.managePanel.sharedWithYou')}</Badge>}>
      <p className="mb-3 text-sm text-muted">{tr('stamps.managePanel.stampsYourTeamsShareWith')}</p>
      <ul className="space-y-2">
        {stamps.map((s) => (
          <li key={s.id} className="flex flex-wrap items-center gap-3 rounded-xl border border-border bg-surface-2 p-2">
            <StampThumb stamp={s} width={160} className="w-24 shrink-0 rounded-lg bg-white p-1" />
            <span className="min-w-0 flex-1">
              <span className="block truncate text-sm font-medium">{s.label}</span>
              <span className="flex items-center gap-1 text-xs text-muted">
                <Building2 size={12} aria-hidden="true" /> {s.org_name ?? tr('common.organization')}
                {s.dynamic && tr('stamps.managePanel.dynamic')}
              </span>
            </span>
            <Button size="sm" variant="secondary" leftIcon={<Copy />} loading={busy === s.id} onClick={() => void dup(s)}>
              {tr('common.duplicateToMine')}
            </Button>
          </li>
        ))}
      </ul>
    </Card>
  )
}
