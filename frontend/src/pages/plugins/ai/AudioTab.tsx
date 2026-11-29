/** Audio overviews: a two-host podcast (or brief) script played with the Web Speech API. */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Download, Headphones, Pause, Play, SkipBack, SkipForward, Square } from 'lucide-react'
import clsx from 'clsx'
import { Button, ProgressBar, Segmented } from '../../../components/ui'
import { downloadUrl, runTool } from '../../../lib/api'
import { handleGatingError } from '../../../lib/upgrade'
import { audioOverview, errorText, type AudioOverview } from './aiClient'
import { ErrorNote, labelCls, LanguageSelect } from './ui'
import { useT } from '../../../lib/i18n'

export default function AudioTab({ fileId, spaceId }: { fileId?: string; spaceId?: string }) {
  const t = useT()
  const [style, setStyle] = useState<'podcast' | 'brief'>('podcast')
  const [length, setLength] = useState<'short' | 'medium' | 'long'>('medium')
  const [language, setLanguage] = useState('')
  const [busy, setBusy] = useState(false)
  const [overview, setOverview] = useState<AudioOverview | null>(null)
  const [error, setError] = useState<string | null>(null)

  const make = async () => {
    setBusy(true)
    setError(null)
    try {
      setOverview(await audioOverview({ file_id: fileId, space_id: spaceId, style, length, language: language || null }))
    } catch (e) {
      if (!handleGatingError(e)) setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="grid gap-6 lg:grid-cols-[18rem_1fr]">
      <div className="space-y-4">
        <div>
          <span className={labelCls}>{t('ai.audioTab.style')}</span>
          <Segmented value={style} onChange={setStyle} block size="sm" aria-label={t('ai.audioTab.style')} options={[{ value: 'podcast', label: t('ai.audioTab.twoHosts') }, { value: 'brief', label: t('ai.audioTab.brief') }]} />
        </div>
        <div>
          <span className={labelCls}>{t('ai.audioTab.length')}</span>
          <Segmented value={length} onChange={setLength} block size="sm" aria-label={t('ai.audioTab.length')} options={[{ value: 'short', label: t('ai.audioTab.n2Min') }, { value: 'medium', label: t('ai.audioTab.n5Min') }, { value: 'long', label: t('ai.audioTab.n10Min') }]} />
        </div>
        <LanguageSelect value={language} onChange={setLanguage} />
        <Button block leftIcon={<Headphones />} onClick={() => void make()} loading={busy}>
          {t('ai.audioTab.createAudioOverview')}
        </Button>
      </div>
      <div className="min-w-0">
        {error && <ErrorNote>{error}</ErrorNote>}
        {!overview && !error && <p className="text-sm text-muted">{busy ? t('ai.audioTab.writingTheScript') : t('ai.audioTab.listenToYourDocumentAs')}</p>}
        {overview && <AudioPlayer overview={overview} />}
      </div>
    </div>
  )
}

function speechAvailable(): boolean {
  return typeof window !== 'undefined' && 'speechSynthesis' in window && typeof SpeechSynthesisUtterance !== 'undefined'
}

export function AudioPlayer({ overview }: { overview: AudioOverview }) {
  const t = useT()
  const [voices, setVoices] = useState<SpeechSynthesisVoice[]>([])
  const [voiceA, setVoiceA] = useState('')
  const [voiceB, setVoiceB] = useState('')
  const [rate, setRate] = useState(1)
  const [index, setIndex] = useState(0)
  const [state, setState] = useState<'idle' | 'playing' | 'paused'>('idle')
  const [mp3, setMp3] = useState<{ busy: boolean; frac: number; url?: string; error?: string }>({ busy: false, frac: 0 })
  const playing = useRef(false)
  const indexRef = useRef(0)
  const transcript = useRef<HTMLOListElement>(null)
  const speakRef = useRef<(i: number) => void>(() => undefined)
  const supported = speechAvailable()

  useEffect(() => {
    if (!supported) return
    const load = () => {
      const v = window.speechSynthesis.getVoices()
      setVoices(v)
      if (v.length) {
        setVoiceA((cur) => cur || v.find((x) => x.default)?.voiceURI || v[0].voiceURI)
        setVoiceB((cur) => cur || (v.find((x) => !x.default && x.lang.slice(0, 2) === (v.find((y) => y.default) ?? v[0]).lang.slice(0, 2)) ?? v[1] ?? v[0]).voiceURI)
      }
    }
    load()
    window.speechSynthesis.addEventListener('voiceschanged', load)
    return () => {
      window.speechSynthesis.removeEventListener('voiceschanged', load)
      window.speechSynthesis.cancel()
    }
  }, [supported])

  useEffect(() => {
    // a new script: stop whatever is playing
    if (supported) window.speechSynthesis.cancel()
    playing.current = false
    indexRef.current = 0
    setIndex(0)
    setState('idle')
  }, [overview, supported])

  const speak = useCallback(
    (i: number) => {
      if (!supported) return
      const line = overview.lines[i]
      if (!line) {
        playing.current = false
        setState('idle')
        return
      }
      indexRef.current = i
      setIndex(i)
      const u = new SpeechSynthesisUtterance(line.text)
      const v = voices.find((x) => x.voiceURI === (line.speaker === 'B' ? voiceB : voiceA))
      if (v) {
        u.voice = v
        u.lang = v.lang
      }
      u.rate = rate
      u.pitch = line.speaker === 'B' && voiceA === voiceB ? 1.25 : 1
      u.onend = () => {
        if (playing.current && indexRef.current === i) speakRef.current(i + 1)
      }
      u.onerror = () => {
        if (playing.current && indexRef.current === i) speakRef.current(i + 1)
      }
      window.speechSynthesis.speak(u)
    },
    [overview.lines, rate, supported, voiceA, voiceB, voices],
  )

  useEffect(() => {
    speakRef.current = speak
  }, [speak])

  const play = () => {
    if (!supported) return
    if (state === 'paused') {
      window.speechSynthesis.resume()
      setState('playing')
      return
    }
    playing.current = true
    setState('playing')
    window.speechSynthesis.cancel()
    speak(indexRef.current)
  }
  const pause = () => {
    window.speechSynthesis.pause()
    setState('paused')
  }
  const stop = () => {
    playing.current = false
    window.speechSynthesis.cancel()
    setState('idle')
  }
  const jump = (i: number) => {
    const target = Math.max(0, Math.min(overview.lines.length - 1, i))
    indexRef.current = target
    setIndex(target)
    if (state !== 'idle') {
      window.speechSynthesis.cancel()
      playing.current = true
      setState('playing')
      speak(target)
    }
  }
  const chapterOf = (i: number) => overview.lines[i]?.chapter ?? 0
  const skipChapter = (dir: 1 | -1) => {
    const ch = overview.chapters[chapterOf(index) + dir]
    if (ch) jump(ch.start)
    else if (dir === -1) jump(0)
  }

  useEffect(() => {
    transcript.current?.querySelector(`[data-line="${index}"]`)?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
  }, [index])

  const renderMp3 = async () => {
    setMp3({ busy: true, frac: 0 })
    try {
      const r = await runTool('/api/ai/audio-overview/render', { lines: overview.lines.map(({ speaker, text }) => ({ speaker, text })), speed: rate, title: overview.title }, (frac) => setMp3({ busy: true, frac }))
      setMp3({ busy: false, frac: 1, url: r.outputs[0] ? downloadUrl(r.outputs[0]) : undefined })
    } catch (e) {
      if (!handleGatingError(e)) setMp3({ busy: false, frac: 0, error: errorText(e) })
      else setMp3({ busy: false, frac: 0 })
    }
  }

  const progress = overview.lines.length ? index / overview.lines.length : 0
  const voiceOptions = useMemo(() => voices.map((v) => <option key={v.voiceURI} value={v.voiceURI}>{`${v.name} (${v.lang})`}</option>), [voices])

  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-lg font-semibold">{overview.title}</h2>
        {overview.summary && <p className="text-sm text-muted">{overview.summary}</p>}
        <p className="text-xs text-muted">{t('ai.audioTab.aboutMaxMinLengthChapters', { max: Math.max(1, Math.round(overview.estimated_seconds / 60 / rate)), length: overview.chapters.length })}</p>
      </div>
      {!supported && <ErrorNote>{t('ai.audioTab.thisBrowserCannotReadText')}{overview.server_tts ? t('ai.audioTab.orDownloadTheMp3') : ''}.</ErrorNote>}
      <div className="rounded-2xl border border-border bg-surface p-3">
        <ProgressBar value={progress} size="xs" />
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <Button size="sm" variant="ghost" onClick={() => skipChapter(-1)} aria-label={t('ai.audioTab.previousChapter')} disabled={!supported}>
            <SkipBack size={16} />
          </Button>
          {state === 'playing' ? (
            <Button size="sm" onClick={pause} leftIcon={<Pause />} disabled={!supported}>
              {t('common.pause')}
            </Button>
          ) : (
            <Button size="sm" onClick={play} leftIcon={<Play />} disabled={!supported}>
              {state === 'paused' ? t('ai.audioTab.resume') : t('common.play')}
            </Button>
          )}
          <Button size="sm" variant="ghost" onClick={stop} aria-label={t('common.stop')} disabled={!supported || state === 'idle'}>
            <Square size={16} />
          </Button>
          <Button size="sm" variant="ghost" onClick={() => skipChapter(1)} aria-label={t('ai.audioTab.nextChapter')} disabled={!supported}>
            <SkipForward size={16} />
          </Button>
          <label className="ms-auto flex items-center gap-1 text-xs text-muted">
            {t('ai.audioTab.speed')}
            <select value={rate} onChange={(e) => setRate(Number(e.target.value))} className="h-8 rounded-md border border-border bg-surface px-1 text-xs">
              {[0.75, 1, 1.25, 1.5, 1.75, 2].map((r) => (
                <option key={r} value={r}>
                  {r}×
                </option>
              ))}
            </select>
          </label>
        </div>
        {supported && voices.length > 0 && (
          <div className="mt-3 grid gap-2 sm:grid-cols-2">
            <label className="text-xs text-muted">
              {t('ai.audioTab.hostAVoice')}
              <select value={voiceA} onChange={(e) => setVoiceA(e.target.value)} className="mt-1 h-8 w-full rounded-md border border-border bg-surface px-1 text-xs">
                {voiceOptions}
              </select>
            </label>
            {overview.style === 'podcast' && (
              <label className="text-xs text-muted">
                {t('ai.audioTab.hostBVoice')}
                <select value={voiceB} onChange={(e) => setVoiceB(e.target.value)} className="mt-1 h-8 w-full rounded-md border border-border bg-surface px-1 text-xs">
                  {voiceOptions}
                </select>
              </label>
            )}
          </div>
        )}
        {overview.server_tts && (
          <div className="mt-3 flex flex-wrap items-center gap-2">
            {mp3.url ? (
              <a href={mp3.url} className="inline-flex items-center gap-1 text-sm text-brand-700 underline dark:text-brand-300">
                <Download size={14} aria-hidden="true" /> {t('ai.audioTab.downloadMp3')}
              </a>
            ) : (
              <Button size="sm" variant="secondary" leftIcon={<Download />} onClick={() => void renderMp3()} loading={mp3.busy} loadingLabel={`${Math.round(mp3.frac * 100)}%`}>
                {t('ai.audioTab.renderMp3')}
              </Button>
            )}
            {mp3.error && <span className="text-xs text-red-600 dark:text-red-400">{mp3.error}</span>}
          </div>
        )}
      </div>
      <div>
        <h3 className="mb-2 text-sm font-semibold">{t('ai.audioTab.transcript')}</h3>
        <ol ref={transcript} className="max-h-[28rem] space-y-1 overflow-y-auto rounded-xl border border-border p-2">
          {overview.lines.map((l, i) => {
            const ch = overview.chapters.find((c) => c.start === i)
            return (
              <li key={i} data-line={i}>
                {ch && <p className="mt-2 px-2 text-xs font-semibold uppercase tracking-wide text-muted">{ch.title}</p>}
                <button type="button" onClick={() => jump(i)} className={clsx('flex w-full gap-2 rounded-lg px-2 py-1.5 text-left text-sm', i === index && state !== 'idle' ? 'bg-brand-50 dark:bg-brand-500/15' : 'hover:bg-surface-2')}>
                  <span className={clsx('shrink-0 font-semibold', l.speaker === 'A' ? 'text-brand-700 dark:text-brand-300' : 'text-emerald-700 dark:text-emerald-300')}>{l.speaker === 'A' ? t('ai.audioTab.hostA') : t('ai.audioTab.hostB')}</span>
                  <span>{l.text}</span>
                </button>
              </li>
            )
          })}
        </ol>
      </div>
    </div>
  )
}
