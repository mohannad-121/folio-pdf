/**
 * The editable overview page of a space: generate with AI, reorder (drag or keys), edit, add blocks,
 * a logo and audio overviews (a podcast script, with an MP3 when the server renders audio or one is
 * attached; otherwise the browser reads the script aloud).
 */
import { useEffect, useRef, useState, type DragEvent } from 'react'
import { ArrowDown, ArrowUp, CircleStop, FileMusic, GripVertical, Headphones, ImageUp, Play, Plus, RefreshCw, Sparkles, StickyNote, Trash, Type } from 'lucide-react'
import clsx from 'clsx'
import { Button, EmptyState, toast } from '../../../components/ui'
import { apiFetch, getJob, uploadFiles, type JobOut, type ToolResult } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { useLang, translate, useT } from '../../../lib/i18n'
import { audioOverview, errorText, renderAudio, spacesApi, type OverviewItem, type SpaceDetail } from './aiClient'
import { speechLocale, speechSupported, stopSpeaking } from './useDictation'
import { inputCls } from './ui'

const KIND_LABEL: Record<OverviewItem['kind'], string> = {
  get summary() { return translate('ai.overviewEditor.summary') },
  get theme() { return translate('common.theme') },
  get source() { return translate('ai.overviewEditor.sourceSummary') },
  get questions() { return translate('ai.overviewEditor.suggestedQuestions') },
  get text() { return translate('common.text') },
  get note() { return translate('common.note') },
  get logo() { return translate('common.logo') },
  get audio() { return translate('ai.overviewEditor.audioOverview') },
}

const newId = () => Math.random().toString(36).slice(2, 12)

function normalize(items: Partial<OverviewItem>[] | undefined): OverviewItem[] {
  return (items ?? []).map((i) => ({
    id: i.id ?? newId(),
    kind: i.kind ?? 'text',
    title: i.title ?? '',
    body: i.body ?? '',
    questions: i.questions ?? [],
    source_ids: i.source_ids ?? [],
    ...(i.kind === 'audio' ? { lines: i.lines ?? [], audio_key: i.audio_key ?? null, duration_seconds: i.duration_seconds ?? null } : {}),
  }))
}

async function waitJob(job: JobOut): Promise<ToolResult> {
  let j = job
  while (j.state === 'queued' || j.state === 'running') {
    await new Promise((r) => setTimeout(r, 800))
    j = await getJob(j.job_id)
  }
  if (j.state === 'error') throw new Error(j.error ?? translate('ai.overviewEditor.renderingFailed'))
  return j.result as ToolResult
}

export default function OverviewEditor({ space, canEdit, onAsk, onChanged }: { space: SpaceDetail; canEdit: boolean; onAsk: (q: string) => void; onChanged: () => void }) {
  const t = useT()
  const [items, setItems] = useState<OverviewItem[]>(() => normalize(space.overview.items))
  const [dirty, setDirty] = useState(false)
  const [busy, setBusy] = useState<'gen' | 'save' | 'audio' | null>(null)
  const [logoUrl, setLogoUrl] = useState<string | null>(null)
  const dragFrom = useRef<number | null>(null)
  const logoInput = useRef<HTMLInputElement>(null)
  const sourceName = (id: string) => space.source_list.find((s) => s.id === id)?.title ?? t('ai.overviewEditor.removedSource')

  useEffect(() => {
    setItems(normalize(space.overview.items))
    setDirty(false)
  }, [space.overview])

  // the logo endpoint needs auth headers, so fetch it as a blob
  useEffect(() => {
    if (!space.overview.logo) {
      setLogoUrl(null)
      return
    }
    let url: string | null = null
    let live = true
    apiFetch(spacesApi.logoUrl(space.id))
      .then((r) => (r.ok ? r.blob() : null))
      .then((b) => {
        if (b && live) {
          url = URL.createObjectURL(b)
          setLogoUrl(url)
        }
      })
      .catch(() => undefined)
    return () => {
      live = false
      if (url) URL.revokeObjectURL(url)
    }
  }, [space.id, space.overview.logo, space.overview.edited_at])

  const update = (next: OverviewItem[]) => {
    setItems(next)
    setDirty(true)
  }
  const move = (from: number, to: number) => {
    if (to < 0 || to >= items.length || from === to) return
    const next = [...items]
    const [it] = next.splice(from, 1)
    next.splice(to, 0, it)
    update(next)
  }
  const patch = (i: number, p: Partial<OverviewItem>) => update(items.map((x, j) => (j === i ? { ...x, ...p } : x)))

  const generate = async () => {
    if (items.length && !window.confirm(t('ai.overviewEditor.replaceTheOverviewWithA'))) return
    setBusy('gen')
    try {
      await spacesApi.generateOverview(space.id)
      onChanged()
    } catch (e) {
      if (!handleGatingError(e)) toast.error(t('ai.overviewEditor.couldNotGenerateTheOverview'), errorText(e))
    } finally {
      setBusy(null)
    }
  }

  const save = async (logoFileId?: string | null, removeLogo?: boolean, list: OverviewItem[] = items) => {
    setBusy('save')
    try {
      await spacesApi.saveOverview(space.id, list, logoFileId, removeLogo)
      setDirty(false)
      onChanged()
      toast.success(t('ai.overviewEditor.overviewSaved'))
    } catch (e) {
      toast.error(t('common.couldNotSave'), errorText(e))
    } finally {
      setBusy(null)
    }
  }

  /** Write a podcast-style script of the whole space, render an MP3 when the server can, and save. */
  const makeAudio = async () => {
    setBusy('audio')
    try {
      const ov = await audioOverview({ space_id: space.id, style: 'podcast', length: 'medium' })
      const item: OverviewItem = {
        id: newId(),
        kind: 'audio',
        title: ov.title || t('ai.overviewEditor.audioOverview'),
        body: ov.summary,
        questions: [],
        source_ids: [],
        lines: ov.lines.map((l) => ({ speaker: l.speaker, text: l.text })),
        audio_key: null,
        duration_seconds: ov.estimated_seconds,
      }
      if (ov.server_tts) {
        try {
          const res = await waitJob(await renderAudio(item.lines ?? [], 1, item.title))
          if (res.outputs[0]) item.audio_file_id = res.outputs[0].file_id
        } catch (e) {
          toast.info(t('ai.overviewEditor.savedTheScriptOnly'), t('ai.overviewEditor.theMp3CouldNotBe', { errorText: errorText(e) }))
        }
      }
      const next = [...items, item]
      setItems(next)
      await save(undefined, undefined, next)
    } catch (e) {
      if (!handleGatingError(e)) toast.error(t('ai.overviewEditor.couldNotCreateTheAudio'), errorText(e))
    } finally {
      setBusy(null)
    }
  }

  const attachMp3 = async (i: number, f: File | undefined) => {
    if (!f) return
    try {
      const [out] = await uploadFiles([f])
      const next = items.map((x, j) => (j === i ? { ...x, audio_file_id: out.file_id } : x))
      setItems(next)
      await save(undefined, undefined, next)
    } catch (e) {
      toast.error(t('ai.overviewEditor.couldNotAttachTheAudio'), errorText(e))
    }
  }

  const uploadLogo = async (f: File | undefined) => {
    if (!f) return
    try {
      const [out] = await uploadFiles([f])
      await save(out.file_id)
    } catch (e) {
      toast.error(t('ai.overviewEditor.logoUploadFailed'), errorText(e))
    }
  }

  const onDragStart = (i: number) => (e: DragEvent) => {
    dragFrom.current = i
    e.dataTransfer.effectAllowed = 'move'
  }
  const onDrop = (i: number) => (e: DragEvent) => {
    e.preventDefault()
    if (dragFrom.current !== null) move(dragFrom.current, i)
    dragFrom.current = null
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        {logoUrl && <img src={logoUrl} alt={t('ai.overviewEditor.spaceLogo')} className="h-10 max-w-[10rem] object-contain" />}
        <h2 className="text-base font-semibold">{t('common.overview')}</h2>
        {space.overview.generated_at && <span className="text-xs text-muted">{t('ai.overviewEditor.generatedValue', { value: new Date(space.overview.generated_at).toLocaleString() })}</span>}
        {canEdit && (
          <div className="ms-auto flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" leftIcon={items.length ? <RefreshCw /> : <Sparkles />} onClick={() => void generate()} loading={busy === 'gen'} disabled={!space.source_list.length}>
              {items.length ? t('ai.overviewEditor.regenerate') : t('common.generate')}
            </Button>
            <Button size="sm" variant="ghost" leftIcon={<Type />} onClick={() => update([...items, { id: newId(), kind: 'text', title: t('ai.overviewEditor.newSection'), body: '', questions: [], source_ids: [] }])}>
              {t('common.text')}
            </Button>
            <Button size="sm" variant="ghost" leftIcon={<StickyNote />} onClick={() => update([...items, { id: newId(), kind: 'note', title: t('common.note'), body: '', questions: [], source_ids: [] }])}>
              {t('common.note')}
            </Button>
            <Button size="sm" variant="ghost" leftIcon={<Headphones />} onClick={() => void makeAudio()} loading={busy === 'audio'} disabled={!space.source_list.length || busy !== null} title={t('ai.overviewEditor.createAPodcastStyleAudio')}>
              {t('common.audio')}
            </Button>
            <Button size="sm" variant="ghost" leftIcon={<ImageUp />} onClick={() => logoInput.current?.click()}>
              {t('common.logo')}
            </Button>
            {space.overview.logo && (
              <Button size="sm" variant="ghost" onClick={() => void save(null, true)}>
                {t('ai.overviewEditor.removeLogo')}
              </Button>
            )}
            <input ref={logoInput} type="file" accept="image/png,image/jpeg,image/webp" className="sr-only" aria-label={t('ai.overviewEditor.chooseALogo')} onChange={(e) => { void uploadLogo(e.target.files?.[0]); e.target.value = '' }} />
            <Button size="sm" onClick={() => void save()} loading={busy === 'save'} disabled={!dirty}>
              {t('common.save')}
            </Button>
          </div>
        )}
      </div>
      {items.length === 0 ? (
        <EmptyState compact icon={<Sparkles />} title={t('ai.overviewEditor.noOverviewYet')} description={canEdit ? t('ai.overviewEditor.generateASummaryOfAll') : t('ai.overviewEditor.theOwnerHasNotCreated')} />
      ) : (
        <ol className="space-y-3">
          {items.map((it, i) => (
            <li
              key={it.id}
              draggable={canEdit}
              onDragStart={onDragStart(i)}
              onDragOver={(e) => canEdit && e.preventDefault()}
              onDrop={onDrop(i)}
              className={clsx('rounded-xl border bg-surface p-3', it.kind === 'note' ? 'border-amber-200 bg-amber-50/60 dark:border-amber-500/30 dark:bg-amber-500/5' : 'border-border')}
            >
              <div className="flex items-start gap-2">
                {canEdit && <GripVertical size={16} className="mt-1 shrink-0 cursor-grab text-muted" aria-hidden="true" />}
                <div className="min-w-0 flex-1 space-y-1">
                  <p className="text-[11px] font-semibold uppercase tracking-wide text-muted">{KIND_LABEL[it.kind]}</p>
                  {canEdit ? (
                    <input value={it.title} onChange={(e) => patch(i, { title: e.target.value })} aria-label={t('common.title')} className="w-full bg-transparent text-sm font-semibold outline-none focus:underline" />
                  ) : (
                    <p className="text-sm font-semibold">{it.title}</p>
                  )}
                  {it.kind === 'audio' ? (
                    <AudioBlock spaceId={space.id} item={it} canEdit={canEdit} onAttach={(f) => void attachMp3(i, f)} />
                  ) : it.kind === 'questions' ? (
                    <div className="flex flex-wrap gap-2">
                      {it.questions.map((q, qi) => (
                        <span key={qi} className="inline-flex items-center gap-1">
                          <button type="button" onClick={() => onAsk(q)} className="rounded-full border border-brand-200 bg-brand-50/60 px-3 py-1 text-xs text-brand-800 hover:bg-brand-100 dark:border-brand-500/30 dark:bg-brand-500/10 dark:text-brand-200">
                            {q}
                          </button>
                          {canEdit && (
                            <button type="button" aria-label={t('ai.overviewEditor.removeQuestionQ', { q })} onClick={() => patch(i, { questions: it.questions.filter((_, j) => j !== qi) })} className="text-muted hover:text-fg">
                              ×
                            </button>
                          )}
                        </span>
                      ))}
                      {canEdit && (
                        <button
                          type="button"
                          className="rounded-full border border-dashed border-border-strong px-3 py-1 text-xs text-muted"
                          onClick={() => {
                            const q = window.prompt(t('ai.overviewEditor.addASuggestedQuestion'))
                            if (q?.trim()) patch(i, { questions: [...it.questions, q.trim()] })
                          }}
                        >
                          <Plus size={11} className="me-1 inline" aria-hidden="true" />
                          {t('ai.overviewEditor.question')}
                        </button>
                      )}
                    </div>
                  ) : canEdit ? (
                    <textarea value={it.body} onChange={(e) => patch(i, { body: e.target.value })} rows={Math.min(10, Math.max(2, Math.ceil(it.body.length / 90)))} aria-label={t('ai.overviewEditor.valueText', { value: KIND_LABEL[it.kind] })} className={`${inputCls} text-sm`} />
                  ) : (
                    <p className="whitespace-pre-wrap text-sm text-muted">{it.body}</p>
                  )}
                  {it.source_ids.length > 0 && <p className="text-xs text-muted">{t('ai.overviewEditor.fromMap', { map: it.source_ids.map(sourceName).join(', ') })}</p>}
                </div>
                {canEdit && (
                  <div className="flex shrink-0 flex-col gap-0.5">
                    <button type="button" onClick={() => move(i, i - 1)} disabled={i === 0} aria-label={t('common.moveUp')} className="rounded p-1 text-muted hover:bg-surface-2 disabled:opacity-30">
                      <ArrowUp size={14} />
                    </button>
                    <button type="button" onClick={() => move(i, i + 1)} disabled={i === items.length - 1} aria-label={t('common.moveDown')} className="rounded p-1 text-muted hover:bg-surface-2 disabled:opacity-30">
                      <ArrowDown size={14} />
                    </button>
                    <button type="button" onClick={() => update(items.filter((_, j) => j !== i))} aria-label={t('ai.overviewEditor.deleteBlock')} className="rounded p-1 text-muted hover:bg-surface-2 hover:text-red-600">
                      <Trash size={14} />
                    </button>
                  </div>
                )}
              </div>
            </li>
          ))}
        </ol>
      )}
    </div>
  )
}

const fmtDuration = (sec: number) => `${Math.floor(sec / 60)}:${String(Math.round(sec % 60)).padStart(2, '0')}`

/** An audio overview: the stored MP3 (fetched with auth) or the browser reading the script aloud. */
function AudioBlock({ spaceId, item, canEdit, onAttach }: { spaceId: string; item: OverviewItem; canEdit: boolean; onAttach: (f: File | undefined) => void }) {
  const t = useT()
  const lang = useLang((st) => st.lang)
  const [src, setSrc] = useState<string | null>(null)
  const [loadError, setLoadError] = useState(false)
  const [speaking, setSpeaking] = useState(false)
  const mp3Input = useRef<HTMLInputElement>(null)
  const lines = item.lines ?? []
  const key = item.audio_key

  useEffect(() => {
    if (!key) {
      setSrc(null)
      return
    }
    let url: string | null = null
    let live = true
    setLoadError(false)
    apiFetch(spacesApi.audioUrl(spaceId, key))
      .then((r) => (r.ok ? r.blob() : Promise.reject(new Error(String(r.status)))))
      .then((b) => {
        if (!live) return
        url = URL.createObjectURL(b)
        setSrc(url)
      })
      .catch(() => live && setLoadError(true))
    return () => {
      live = false
      if (url) URL.revokeObjectURL(url)
    }
  }, [spaceId, key])
  useEffect(() => () => stopSpeaking(), [])

  const playScript = () => {
    if (!speechSupported() || !lines.length) return
    const synth = window.speechSynthesis
    synth.cancel()
    const tag = speechLocale(lang).toLowerCase()
    const voices = synth.getVoices().filter((v) => v.lang.toLowerCase().startsWith(tag.split('-')[0]))
    const [va, vb] = [voices[0], voices[1] ?? voices[0]]
    setSpeaking(true)
    lines.forEach((l, n) => {
      const u = new SpeechSynthesisUtterance(l.text)
      const v = l.speaker === 'B' ? vb : va
      if (v) u.voice = v
      u.lang = v?.lang ?? tag
      u.pitch = l.speaker === 'B' ? 1.15 : 1
      if (n === lines.length - 1) {
        u.onend = () => setSpeaking(false)
        u.onerror = () => setSpeaking(false)
      }
      synth.speak(u)
    })
  }

  return (
    <div className="space-y-2">
      {item.body && <p className="text-sm text-muted">{item.body}</p>}
      {key && src && <audio controls preload="metadata" src={src} className="w-full" aria-label={item.title || t('ai.overviewEditor.audioOverview')} />}
      {key && !src && !loadError && <p className="text-xs text-muted">{t('ai.overviewEditor.loadingAudio')}</p>}
      {key && loadError && <p className="text-xs text-red-600 dark:text-red-400">{t('ai.overviewEditor.theAudioFileCouldNot')}</p>}
      {!key && (
        <div className="flex flex-wrap items-center gap-2">
          {speechSupported() && lines.length > 0 && (
            <Button size="xs" variant="secondary" leftIcon={speaking ? <CircleStop /> : <Play />} onClick={() => (speaking ? (stopSpeaking(), setSpeaking(false)) : playScript())}>
              {speaking ? t('common.stop') : t('ai.overviewEditor.playWithBrowserVoices')}
            </Button>
          )}
          {canEdit && (
            <>
              <Button size="xs" variant="ghost" leftIcon={<FileMusic />} onClick={() => mp3Input.current?.click()}>
                {t('ai.overviewEditor.attachMp3')}
              </Button>
              <input
                ref={mp3Input}
                type="file"
                accept="audio/mpeg,.mp3"
                className="sr-only"
                aria-label={t('ai.overviewEditor.chooseAnMp3File')}
                onChange={(e) => {
                  onAttach(e.target.files?.[0])
                  e.target.value = ''
                }}
              />
            </>
          )}
        </div>
      )}
      {lines.length > 0 && (
        <details className="text-xs">
          <summary className="cursor-pointer text-muted hover:text-fg">
            {t('ai.overviewEditor.scriptLengthLines', { length: lines.length })}{item.duration_seconds ? t('ai.overviewEditor.aboutDuration', { duration: fmtDuration(item.duration_seconds) }) : ''}
          </summary>
          <ol className="mt-2 max-h-64 space-y-1 overflow-y-auto">
            {lines.map((l, n) => (
              <li key={n} className="flex gap-2">
                <span className={clsx('shrink-0 font-semibold', l.speaker === 'B' ? 'text-amber-700 dark:text-amber-400' : 'text-brand-700 dark:text-brand-300')}>{l.speaker === 'B' ? t('ai.overviewEditor.hostB') : t('ai.overviewEditor.hostA')}</span>
                <span>{l.text}</span>
              </li>
            ))}
          </ol>
        </details>
      )}
    </div>
  )
}
