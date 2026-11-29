/**
 * Voice input and spoken answers for the AI Assistant.
 *
 * {@link useDictation} wraps the Web Speech API (`SpeechRecognition`, or `webkitSpeechRecognition`
 * in Chromium / Safari), feature-detected so callers can hide the mic button when it is missing. It
 * listens in the UI language, shows interim text while the person speaks and calls `onFinal` with the
 * transcript when speech ends (the assistant sends it straight away).
 *
 * {@link speak} reads an answer aloud with `speechSynthesis`, using the Read Aloud voice and rate
 * the person picked in the viewer when those preferences exist (read-only; never written here).
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { useLang, useT } from '../../../lib/i18n'

// ---- minimal typings (the Web Speech API is not in lib.dom for every TS target) ------------------

interface RecognitionAlternative {
  transcript: string
}
interface RecognitionResult {
  isFinal: boolean
  length: number
  [index: number]: RecognitionAlternative
}
interface RecognitionEvent {
  resultIndex: number
  results: { length: number; [index: number]: RecognitionResult }
}
interface RecognitionErrorEvent {
  error: string
}
interface Recognition {
  lang: string
  continuous: boolean
  interimResults: boolean
  maxAlternatives: number
  onresult: ((e: RecognitionEvent) => void) | null
  onerror: ((e: RecognitionErrorEvent) => void) | null
  onend: (() => void) | null
  onspeechend: (() => void) | null
  start: () => void
  stop: () => void
  abort: () => void
}
type RecognitionCtor = new () => Recognition

function recognitionCtor(): RecognitionCtor | null {
  if (typeof window === 'undefined') return null
  const w = window as unknown as { SpeechRecognition?: RecognitionCtor; webkitSpeechRecognition?: RecognitionCtor }
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null
}

/** True when this browser can transcribe speech. */
export const dictationSupported = () => recognitionCtor() !== null
/** True when this browser can read text aloud. */
export const speechSupported = () => typeof window !== 'undefined' && 'speechSynthesis' in window && typeof SpeechSynthesisUtterance !== 'undefined'

/** BCP 47 tag for the UI language, preferring the browser's own region (e.g. en-GB over en). */
export function speechLocale(lang: string): string {
  const navs = typeof navigator !== 'undefined' ? [...(navigator.languages ?? []), navigator.language].filter(Boolean) : []
  return navs.find((l) => l.toLowerCase().split('-')[0] === lang) ?? lang
}

const ERRORS: Record<string, string> = {
  'not-allowed': 'Microphone access was blocked. Allow it in the browser to dictate.',
  'service-not-allowed': 'Speech recognition is not allowed here.',
  'audio-capture': 'No microphone was found.',
  network: 'Speech recognition needs a network connection in this browser.',
  'language-not-supported': 'Dictation is not available for this language.',
}

export interface Dictation {
  supported: boolean
  listening: boolean
  /** What has been heard so far in this utterance (interim + final). */
  interim: string
  error: string | null
  start: () => void
  stop: () => void
  toggle: () => void
}

/** Dictate one utterance; ``onFinal`` gets the transcript when the person stops speaking. */
export function useDictation(onFinal: (text: string) => void): Dictation {
  const tr = useT()
  const lang = useLang((s) => s.lang)
  const [listening, setListening] = useState(false)
  const [interim, setInterim] = useState('')
  const [error, setError] = useState<string | null>(null)
  const rec = useRef<Recognition | null>(null)
  const finalText = useRef('')
  const handler = useRef(onFinal)
  useEffect(() => {
    handler.current = onFinal
  })
  const supported = dictationSupported()

  const stop = useCallback(() => rec.current?.stop(), [])

  const start = useCallback(() => {
    const Ctor = recognitionCtor()
    if (!Ctor || rec.current) return
    const r = new Ctor()
    r.lang = speechLocale(lang)
    r.continuous = false
    r.interimResults = true
    r.maxAlternatives = 1
    finalText.current = ''
    setInterim('')
    setError(null)
    r.onresult = (e) => {
      let heard = ''
      let done = ''
      for (let i = 0; i < e.results.length; i++) {
        const res = e.results[i]
        const t = res[0]?.transcript ?? ''
        if (res.isFinal) done += t
        heard += t
      }
      finalText.current = done
      setInterim(heard)
    }
    r.onerror = (e) => {
      if (e.error !== 'no-speech' && e.error !== 'aborted') setError(ERRORS[e.error] ?? tr('ai.useDictation.dictationFailedError', { error: e.error }))
    }
    r.onspeechend = () => r.stop()
    r.onend = () => {
      rec.current = null
      setListening(false)
      const text = finalText.current.trim()
      setInterim('')
      if (text) handler.current(text)
    }
    rec.current = r
    try {
      r.start()
      setListening(true)
    } catch (err) {
      rec.current = null
      setError(err instanceof Error ? err.message : tr('ai.useDictation.dictationCouldNotStart'))
    }
  }, [lang, tr])

  const toggle = useCallback(() => (rec.current ? stop() : start()), [start, stop])

  useEffect(() => () => rec.current?.abort(), [])

  return { supported, listening, interim, error, start, stop, toggle }
}

// ---- reading answers aloud ---------------------------------------------------------------------------

/** The viewer's Read Aloud choices, when it saved any (read-only). */
function readAloudPrefs(): { voiceURI?: string; rate?: number } {
  for (const key of ['folio.viewer.readAloud', 'folio.readAloud', 'folio.viewer.read-aloud']) {
    try {
      const raw = localStorage.getItem(key)
      if (!raw) continue
      const v = JSON.parse(raw) as { voiceURI?: unknown; voice?: unknown; rate?: unknown }
      const voiceURI = typeof v.voiceURI === 'string' ? v.voiceURI : typeof v.voice === 'string' ? v.voice : undefined
      const rate = typeof v.rate === 'number' && v.rate >= 0.5 && v.rate <= 2 ? v.rate : undefined
      return { voiceURI, rate }
    } catch {
      /* storage blocked or not JSON */
    }
  }
  return {}
}

/** Plain text for speech: no Markdown syntax, citation markers or URLs. */
export function speakable(markdown: string): string {
  return markdown
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/\[\[c:[\d,]+\]\]/g, '')
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/https?:\/\/\S+/g, '')
    .replace(/[*_`#>|~]+/g, '')
    .replace(/\s+/g, ' ')
    .trim()
}

/** Read ``text`` aloud in ``lang``; resolves when it finishes (or is cancelled). */
export function speak(text: string, lang: string): Promise<void> {
  if (!speechSupported() || !text.trim()) return Promise.resolve()
  const synth = window.speechSynthesis
  synth.cancel()
  return new Promise((resolve) => {
    const u = new SpeechSynthesisUtterance(speakable(text).slice(0, 8000))
    const prefs = readAloudPrefs()
    const tag = speechLocale(lang)
    const voices = synth.getVoices()
    const voice = voices.find((v) => v.voiceURI === prefs.voiceURI) ?? voices.find((v) => v.lang.toLowerCase().startsWith(tag.toLowerCase())) ?? voices.find((v) => v.lang.toLowerCase().startsWith(lang))
    if (voice) u.voice = voice
    u.lang = voice?.lang ?? tag
    u.rate = prefs.rate ?? 1
    u.onend = () => resolve()
    u.onerror = () => resolve()
    synth.speak(u)
  })
}

export const stopSpeaking = () => {
  if (speechSupported()) window.speechSynthesis.cancel()
}
