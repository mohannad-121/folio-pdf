/**
 * Searchable font catalog: search, category / script filters, popular or A-Z order, live previews
 * rendered with each family's own font (loaded only for rows that scroll into view) and a
 * Download button per family. Used by the Fonts page and the editor's "Get more fonts" dialog.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import clsx from 'clsx'
import { Check, Download, LoaderCircle, Search, Trash, Type, WifiOff } from 'lucide-react'
import { Badge, Button, EmptyState, Segmented, Skeleton, toast } from '../../../components/ui'
import { CATEGORY_NAMES, MAIN_SCRIPTS, formatFontSize, previewFamily, sampleFor, scriptName, type FontCategory, type FontMeta, type LibraryFont } from '../../../lib/fonts'
import { fontError, getFontMeta, listFonts, loadPreviewFont, useMyFonts } from '../../../lib/fontsClient'
import { useT } from '../../../lib/i18n'

const PAGE = 30
const NO_FONTS: LibraryFont[] = []
const fieldCls =
  'h-9 rounded-lg border border-border bg-surface px-3 text-sm text-fg outline-none transition placeholder:text-muted focus:border-brand-500 focus:ring-2 focus:ring-brand-500/30'

export interface FontBrowserProps {
  /** "pick": a Use button selects the family (editor dialog); "manage": the Fonts page. */
  mode: 'pick' | 'manage'
  onPick?: (font: LibraryFont) => void
  /** Script filter to start with (e.g. "arabic" when editing Arabic text). */
  initialScript?: string
  /** Search text to start with (e.g. the name of a missing document font). */
  initialQuery?: string
  /** Extra classes for the scrolling list (the dialog caps its height). */
  listClassName?: string
}

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value)
  useEffect(() => {
    const t = window.setTimeout(() => setV(value), ms)
    return () => window.clearTimeout(t)
  }, [value, ms])
  return v
}

export default function FontBrowser({ mode, onPick, initialScript = '', initialQuery = '', listClassName }: FontBrowserProps) {
  const tr = useT()
  const [q, setQ] = useState(initialQuery)
  const [category, setCategory] = useState('')
  const [script, setScript] = useState(initialScript)
  const [sort, setSort] = useState<'popular' | 'alpha'>('popular')
  const [sample, setSample] = useState('')
  const [meta, setMeta] = useState<FontMeta | null>(null)
  const debouncedQ = useDebounced(q.trim(), 250)
  // results belong to one query `key`; while the current key has no result yet we are loading
  const key = `${debouncedQ}\u0000${category}\u0000${script}\u0000${sort}`
  const [result, setResult] = useState<{
    key: string
    items: LibraryFont[]
    total: number
  } | null>(null)
  const [failure, setFailure] = useState<{
    key: string
    message: string
  } | null>(null)
  const [moreLoading, setMoreLoading] = useState(false)
  const [retry, setRetry] = useState(0)
  const req = useRef(0)
  const sentinel = useRef<HTMLLIElement>(null)
  const loadMyFonts = useMyFonts((s) => s.load)
  const mine = useMyFonts((s) => s.items)

  useEffect(() => {
    void loadMyFonts()
    getFontMeta().then(setMeta, () => undefined)
  }, [loadMyFonts])

  const fetchPage = useCallback(
    async (offset: number, prev: LibraryFont[]) => {
      const id = ++req.current
      try {
        const page = await listFonts({
          q: debouncedQ,
          category,
          script,
          sort,
          offset,
          limit: PAGE,
        })
        if (id !== req.current) return
        const merged = offset === 0 ? page.items : [...prev, ...page.items.filter((f) => !prev.some((c) => c.id === f.id))]
        setResult({ key, items: merged, total: page.total })
        setFailure(null)
      } catch (e) {
        if (id === req.current) setFailure({ key, message: fontError(e) })
      } finally {
        if (id === req.current) setMoreLoading(false)
      }
    },
    [debouncedQ, category, script, sort, key],
  )

  useEffect(() => {
    const id = ++req.current
    listFonts({
      q: debouncedQ,
      category,
      script,
      sort,
      offset: 0,
      limit: PAGE,
    }).then(
      (page) => {
        if (id !== req.current) return
        setResult({ key, items: page.items, total: page.total })
        setFailure(null)
      },
      (e: unknown) => {
        if (id === req.current) setFailure({ key, message: fontError(e) })
      },
    )
  }, [debouncedQ, category, script, sort, key, retry])

  const current = result?.key === key ? result : null
  const error = failure?.key === key ? failure.message : null
  const items = current?.items ?? NO_FONTS
  const total = current?.total ?? 0
  const loading = moreLoading || (!current && !error)

  // infinite scroll: load the next page when the sentinel becomes visible
  const more = !loading && !error && items.length < total
  useEffect(() => {
    const el = sentinel.current
    if (!el || !more) return
    const io = new IntersectionObserver((entries) => {
      if (!entries.some((e) => e.isIntersecting)) return
      io.disconnect()
      setMoreLoading(true)
      void fetchPage(items.length, items)
    })
    io.observe(el)
    return () => io.disconnect()
  }, [more, fetchPage, items])

  const installedIds = new Set((mine ?? []).map((f) => f.id))
  const scriptOptions = meta
    ? [
        ...MAIN_SCRIPTS.filter((s) => meta.scripts.some((m) => m.id === s)),
        ...meta.scripts
          .map((m) => m.id)
          .filter((s) => !MAIN_SCRIPTS.includes(s))
          .sort(),
      ]
    : MAIN_SCRIPTS
  const countOf = (s: string) => meta?.scripts.find((m) => m.id === s)?.count

  return (
    <div className="flex min-h-0 flex-col gap-3">
      <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-center">
        <label className="relative min-w-0 flex-1 sm:min-w-56">
          <span className="sr-only">{tr('fonts.fontBrowser.searchFonts')}</span>
          <Search size={16} className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-muted" aria-hidden />
          <input
            type="search"
            data-autofocus
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder={meta ? tr('fonts.fontBrowser.searchTotalFonts', { total: meta.total.toLocaleString() }) : tr('fonts.fontBrowser.searchFonts2')}
            className={clsx(fieldCls, 'w-full pl-9')}
          />
        </label>
        <div className="flex flex-wrap items-center gap-2">
          <label className="sr-only" htmlFor="font-category">
            {tr('common.category')}
          </label>
          <select id="font-category" value={category} onChange={(e) => setCategory(e.target.value)} className={fieldCls}>
            <option value="">{tr('fonts.fontBrowser.allCategories')}</option>
            {(Object.keys(CATEGORY_NAMES) as FontCategory[]).map((c) => {
              const n = meta?.categories.find((x) => x.id === c)?.count
              return (
                <option key={c} value={c}>
                  {CATEGORY_NAMES[c]}
                  {n ? ` (${n})` : ''}
                </option>
              )
            })}
          </select>
          <label className="sr-only" htmlFor="font-script">
            {tr('fonts.fontBrowser.languageScript')}
          </label>
          <select id="font-script" value={script} onChange={(e) => setScript(e.target.value)} className={clsx(fieldCls, 'max-w-52')}>
            <option value="">{tr('fonts.fontBrowser.allLanguages')}</option>
            {scriptOptions.map((s) => (
              <option key={s} value={s}>
                {scriptName(s)}
                {countOf(s) ? ` (${countOf(s)})` : ''}
              </option>
            ))}
          </select>
          <Segmented
            size="sm"
            aria-label={tr('fonts.fontBrowser.sort')}
            value={sort}
            onChange={setSort}
            options={[
              { value: 'popular', label: tr('common.popular') },
              { value: 'alpha', label: 'A–Z' },
            ]}
          />
        </div>
      </div>
      <div className="flex items-center gap-2">
        <Type size={15} className="shrink-0 text-muted" aria-hidden />
        <label className="sr-only" htmlFor="font-sample">
          {tr('fonts.fontBrowser.previewText')}
        </label>
        <input
          id="font-sample"
          value={sample}
          onChange={(e) => setSample(e.target.value)}
          placeholder={tr('fonts.fontBrowser.typeYourOwnPreviewText')}
          className={clsx(fieldCls, 'h-8 w-full')}
          maxLength={120}
        />
      </div>
      {meta?.offline && (
        <p className="flex items-center gap-2 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:bg-amber-500/15 dark:text-amber-200">
          <WifiOff size={14} aria-hidden /> {tr('fonts.fontBrowser.thisServerIsOfflineFonts')}
        </p>
      )}
      <div className="text-xs text-muted" aria-live="polite">
        {!loading || items.length ? `${total.toLocaleString()} ${total === 1 ? 'family' : 'families'}` : tr('common.loading2')}
      </div>
      <ul className={clsx('min-h-0 divide-y divide-border overflow-y-auto rounded-xl border border-border bg-surface', listClassName)} aria-label={tr('common.fonts')}>
        {items.map((f) => (
          <FontRow key={f.id} font={f} mode={mode} installed={installedIds.has(f.id) || f.installed} sample={sample.trim() || sampleFor(f, script)} onPick={onPick} />
        ))}
        {loading &&
          Array.from({ length: items.length ? 2 : 6 }, (_, i) => (
            <li key={`sk${i}`} className="flex items-center gap-4 px-4 py-3">
              <div className="flex-1 space-y-2">
                <Skeleton className="h-3.5 w-40" />
                <Skeleton className="h-6 w-3/4" />
              </div>
              <Skeleton className="h-8 w-24" />
            </li>
          ))}
        {!loading && error && (
          <li className="p-4">
            <EmptyState
              compact
              title={tr('fonts.fontBrowser.couldNotLoadFonts')}
              description={error}
              action={
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => {
                    setFailure(null)
                    setRetry((n) => n + 1)
                  }}
                >
                  {tr('common.tryAgain')}
                </Button>
              }
            />
          </li>
        )}
        {!loading && !error && items.length === 0 && (
          <li className="p-4">
            <EmptyState compact icon={<Search size={22} />} title={tr('fonts.fontBrowser.noFontsMatch')} description={tr('fonts.fontBrowser.tryAnotherNameOrClear')} />
          </li>
        )}
        <li ref={sentinel} aria-hidden className="h-px list-none" />
      </ul>
    </div>
  )
}

function FontRow({ font, mode, installed, sample, onPick }: { font: LibraryFont; mode: 'pick' | 'manage'; installed: boolean; sample: string; onPick?: (f: LibraryFont) => void }) {
  const tr = useT()
  const ref = useRef<HTMLLIElement>(null)
  const [ready, setReady] = useState(false)
  const busy = useMyFonts((s) => !!s.busy[font.id])
  const install = useMyFonts((s) => s.install)
  const remove = useMyFonts((s) => s.remove)

  useEffect(() => {
    const el = ref.current
    if (!el) return
    let live = true
    const io = new IntersectionObserver(
      (entries) => {
        if (!entries.some((e) => e.isIntersecting)) return
        io.disconnect()
        void loadPreviewFont(font).then((ok) => live && setReady(ok))
      },
      { rootMargin: '200px 0px' },
    )
    io.observe(el)
    return () => {
      live = false
      io.disconnect()
    }
  }, [font])

  const rtl = /[֐-ࣿ]/.test(sample)
  const download = async () => {
    try {
      const f = await install(font.id)
      toast.success(tr('fonts.fontBrowser.familyIsReady', { family: font.family }), f.downloaded ? tr('fonts.fontBrowser.downloadedAndAddedToMy') : tr('fonts.fontBrowser.addedToMyFonts'))
      if (mode === 'pick') onPick?.(f)
    } catch (e) {
      toast.error(tr('fonts.fontBrowser.couldNotDownloadFamily', { family: font.family }), fontError(e))
    }
  }
  const drop = async () => {
    try {
      await remove(font.id)
      toast.info(tr('fonts.fontBrowser.familyRemovedFromMyFonts', { family: font.family }))
    } catch (e) {
      toast.error(tr('fonts.fontBrowser.couldNotRemoveTheFont'), fontError(e))
    }
  }
  const styles = font.styles.length
  return (
    <li ref={ref} className="group flex flex-col gap-2 px-4 py-3 transition hover:bg-surface-2/60 sm:flex-row sm:items-center sm:gap-4">
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm">
          <span className="font-semibold text-fg">{font.family}</span>
          <span className="text-xs text-muted">
            {CATEGORY_NAMES[font.category] ?? font.category} · {styles} {styles === 1 ? 'style' : 'styles'}
            {font.size ? ` · ${formatFontSize(font.size)}` : ''} · {font.license}
          </span>
          {font.scripts
            .filter((s) => s !== 'latin' && MAIN_SCRIPTS.includes(s))
            .slice(0, 3)
            .map((s) => (
              <Badge key={s} tone="info">
                {scriptName(s)}
              </Badge>
            ))}
          {installed && (
            <Badge tone="success" dot>
              {tr('fonts.fontBrowser.inMyFonts')}
            </Badge>
          )}
        </div>
        <p
          dir={rtl ? 'rtl' : undefined}
          className={clsx('mt-1 truncate text-2xl leading-snug text-fg transition-opacity', ready ? 'opacity-100' : 'opacity-40')}
          style={ready ? { fontFamily: `"${previewFamily(font.id)}", system-ui` } : undefined}
          title={sample}
        >
          {sample}
        </p>
      </div>
      <div className="flex shrink-0 items-center gap-2">
        {installed ? (
          <>
            {mode === 'pick' ? (
              <Button size="sm" onClick={() => onPick?.(font)} aria-label={tr('fonts.fontBrowser.useFamily', { family: font.family })}>
                <Check /> {tr('common.use')}
              </Button>
            ) : (
              <span className="inline-flex items-center gap-1 text-xs font-medium text-emerald-700 dark:text-emerald-300">
                <Check size={14} aria-hidden /> {tr('fonts.fontBrowser.downloaded')}
              </span>
            )}
            {mode === 'manage' && (
              <Button size="sm" variant="ghost" onClick={() => void drop()} aria-label={tr('fonts.fontBrowser.removeFamilyFromMyFonts', { family: font.family })} title={tr('fonts.fontBrowser.removeFromMyFonts')}>
                <Trash />
              </Button>
            )}
          </>
        ) : (
          <Button size="sm" variant={mode === 'pick' ? 'primary' : 'secondary'} onClick={() => void download()} disabled={busy} aria-label={tr('fonts.fontBrowser.downloadFamily', { family: font.family })}>
            {busy ? <LoaderCircle className="animate-spin" /> : <Download />}
            {busy ? tr('common.downloading') : mode === 'pick' ? tr('fonts.fontBrowser.downloadUse') : tr('common.download')}
          </Button>
        )}
      </div>
    </li>
  )
}
