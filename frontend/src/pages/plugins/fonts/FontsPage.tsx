/**
 * Fonts page: "My fonts" (downloaded families, ready in the editor's font picker), a one-click
 * popular pack (incl. Arabic families) and the full catalog browser.
 */
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Package, Trash, Type } from 'lucide-react'
import { Badge, Button, Card, EmptyState, Skeleton, toast } from '../../../components/ui'
import { CATEGORY_NAMES, previewFamily, sampleFor, scriptName, type LibraryFont, type PackProgress } from '../../../lib/fonts'
import { fontError, registerInstalledFaces, useMyFonts } from '../../../lib/fontsClient'
import FontBrowser from './FontBrowser'
import { useT } from '../../../lib/i18n'

export default function FontsPage() {
  const t = useT()
  const { items, loading, error, load, installPack, remove } = useMyFonts()
  const [packing, setPacking] = useState(false)
  const [progress, setProgress] = useState<PackProgress | null>(null)

  useEffect(() => {
    void load(true)
  }, [load])

  const pack = async () => {
    setPacking(true)
    setProgress(null)
    try {
      const r = await installPack(setProgress)
      const failed = Object.keys(r.failed).length
      if (r.limited) toast.info(t('fonts.fontsPage.lengthFontsReady', { length: r.installed.length }), t('fonts.fontsPage.youReachedTheHourlyDownload'))
      else if (r.installed.length) toast.success(t('fonts.fontsPage.lengthFontsReady', { length: r.installed.length }), failed ? t('fonts.fontsPage.failedCouldNotBeDownloaded', { failed }) : t('fonts.fontsPage.theyAreNowInYour'))
      else toast.error(t('fonts.fontsPage.noFontsWereDownloaded'), Object.values(r.failed)[0])
    } catch (e) {
      toast.error(t('fonts.fontsPage.couldNotDownloadThePopular'), fontError(e))
    } finally {
      setPacking(false)
      setProgress(null)
    }
  }

  return (
    <div className="mx-auto max-w-6xl px-4 py-8 sm:py-10">
      <header className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div className="min-w-0">
          <div className="text-eyebrow mb-1 text-brand-600 dark:text-brand-300">{t('common.edit')}</div>
          <h1 className="text-title text-2xl sm:text-3xl">{t('common.fonts')}</h1>
          <p className="mt-1 max-w-2xl text-sm text-muted">
            {t('fonts.fontsPage.downloadAnyOf2000')} <strong>{t('common.myFonts')}</strong> {t('fonts.fontsPage.inTheEditorsFontPicker')}
          </p>
        </div>
        <div className="flex flex-col items-stretch gap-2 sm:items-end">
          <Button leftIcon={<Package />} onClick={() => void pack()} loading={packing} loadingLabel={progress ? t('fonts.fontsPage.downloadingDoneOfTotal', { done: progress.done, total: progress.total }) : t('common.downloading')}>
            {t('fonts.fontsPage.downloadPopularPack')}
          </Button>
          {packing && (
            <div
              role="progressbar"
              aria-label={t('fonts.fontsPage.popularPackDownload')}
              aria-valuemin={0}
              aria-valuemax={progress?.total ?? 100}
              aria-valuenow={progress?.done ?? 0}
              className="h-1.5 w-full overflow-hidden rounded-full bg-border sm:w-56"
            >
              <div className="h-full rounded-full bg-brand-600 transition-[width] duration-300 dark:bg-brand-400" style={{ width: `${progress ? Math.round((progress.done / Math.max(progress.total, 1)) * 100) : 4}%` }} />
            </div>
          )}
        </div>
      </header>

      <section aria-labelledby="my-fonts" className="mb-8">
        <div className="mb-3 flex items-center justify-between gap-2">
          <h2 id="my-fonts" className="text-lg font-semibold text-fg">
            {t('common.myFonts')} {items && items.length > 0 && <span className="text-sm font-normal text-muted">({items.length})</span>}
          </h2>
          <Link to="/" className="text-sm font-medium text-brand-600 hover:underline dark:text-brand-300">
            {t('fonts.fontsPage.openAPdfToUse')}
          </Link>
        </div>
        {items === null || (loading && !items.length) ? (
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {[0, 1, 2].map((i) => (
              <Skeleton key={i} className="h-24 rounded-2xl" />
            ))}
          </div>
        ) : items.length === 0 ? (
          <Card padding="sm">
            <EmptyState
              compact
              icon={<Type />}
              title={error ? t('fonts.fontsPage.couldNotLoadYourFonts') : t('fonts.fontsPage.noFontsYet')}
              description={error ?? t('fonts.fontsPage.downloadAFamilyBelowOr')}
              action={
                <Button size="sm" leftIcon={<Package />} onClick={() => void pack()} loading={packing}>
                  {t('fonts.fontsPage.downloadPopularPack')}
                </Button>
              }
            />
          </Card>
        ) : (
          <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {items.map((f) => (
              <MyFontCard key={f.id} font={f} onRemove={() => remove(f.id).catch((e: unknown) => toast.error(t('fonts.fontsPage.couldNotRemoveTheFont'), fontError(e)))} />
            ))}
          </ul>
        )}
      </section>

      <section aria-labelledby="all-fonts">
        <h2 id="all-fonts" className="mb-3 text-lg font-semibold text-fg">
          {t('fonts.fontsPage.browseAllFonts')}
        </h2>
        <FontBrowser mode="manage" listClassName="max-h-[70vh]" />
      </section>
    </div>
  )
}

function MyFontCard({ font, onRemove }: { font: LibraryFont; onRemove: () => void }) {
  const t = useT()
  useEffect(() => registerInstalledFaces(font), [font])
  const sample = sampleFor(font)
  return (
    <li className="flex min-w-0 flex-col gap-2 rounded-2xl border border-border bg-surface p-4 shadow-card">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="truncate font-semibold text-fg">{font.family}</div>
          <div className="text-xs text-muted">
            {CATEGORY_NAMES[font.category] ?? font.category} · {font.cached.length} {font.cached.length === 1 ? 'style' : 'styles'}
          </div>
        </div>
        <Button size="xs" variant="ghost" onClick={onRemove} aria-label={t('fonts.fontsPage.removeFamilyFromMyFonts', { family: font.family })} title={t('fonts.fontsPage.removeFromMyFonts')}>
          <Trash />
        </Button>
      </div>
      <p dir={/[֐-ࣿ]/.test(sample) ? 'rtl' : undefined} className="truncate text-xl text-fg" style={{ fontFamily: `"${previewFamily(font.id)}", system-ui` }}>
        {sample}
      </p>
      <div className="flex flex-wrap gap-1">
        {font.scripts
          .filter((s) => s !== 'latin')
          .slice(0, 3)
          .map((s) => (
            <Badge key={s} tone="info">
              {scriptName(s)}
            </Badge>
          ))}
        {font.cached.includes('bold') && <Badge>{t('fonts.fontsPage.bold')}</Badge>}
        {font.cached.includes('italic') && <Badge>{t('fonts.fontsPage.italic')}</Badge>}
      </div>
    </li>
  )
}
