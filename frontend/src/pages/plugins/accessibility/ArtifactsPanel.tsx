/**
 * Artifacts: hide content from screen readers. Either detect running headers, footers and page
 * numbers, or draw regions on the page; everything inside a region becomes an artifact.
 */
import { useState } from 'react'
import { PanelTop, SquareDashedMousePointer, Trash, X } from 'lucide-react'
import { Button } from '../../../components/ui'
import { inputCls, labelCls } from './a11yApi'
import { useWorkspace } from './context'
import { Hint, PanelHeading } from './common'
import { useT } from '../../../lib/i18n'

type ArtifactType = 'auto' | 'pagination' | 'layout' | 'page' | 'background'

export default function ArtifactsPanel() {
  const t = useT()
  const ws = useWorkspace()
  const { regions, setRegions, drawMode, setDrawMode, page } = ws
  const [margin, setMargin] = useState(0.1)
  const [hfType, setHfType] = useState<ArtifactType>('auto')
  const [hfScope, setHfScope] = useState<'all' | 'page'>('all')
  const [regionType, setRegionType] = useState<ArtifactType>('layout')

  const markRegions = async () => {
    if (!regions.length) return
    const ok = await ws.apply('/api/a11y/artifacts', { mode: 'regions', regions, artifact_type: regionType }, `Mark ${regions.length} region${regions.length === 1 ? '' : 's'} as artifacts`)
    if (ok) {
      setRegions([])
      setDrawMode(false)
    }
  }

  return (
    <div className="space-y-4">
      <section aria-labelledby="art-hf" className="rounded-xl border border-border p-3">
        <h3 id="art-hf" className="mb-1 flex items-center gap-1.5 text-sm font-semibold">
          <PanelTop size={15} aria-hidden="true" /> {t('accessibility.artifactsPanel.headersAndFooters')}
        </h3>
        <Hint>{t('accessibility.artifactsPanel.findsTextThatRepeatsAt')}</Hint>
        <div className="mt-2 grid grid-cols-3 gap-2">
          <div>
            <label htmlFor="art-margin" className={labelCls}>
              {t('accessibility.artifactsPanel.bandOfHeight')}
            </label>
            <input
              id="art-margin"
              type="number"
              min={2}
              max={40}
              step={1}
              className={inputCls}
              value={Math.round(margin * 100)}
              onChange={(e) => {
                const v = e.target.valueAsNumber
                if (Number.isFinite(v)) setMargin(Math.min(0.4, Math.max(0.02, v / 100)))
              }}
            />
          </div>
          <div>
            <label htmlFor="art-hf-type" className={labelCls}>
              {t('common.type')}
            </label>
            <select id="art-hf-type" className={inputCls} value={hfType} onChange={(e) => setHfType(e.target.value as ArtifactType)}>
              <option value="auto">{t('common.automatic')}</option>
              <option value="pagination">{t('accessibility.artifactsPanel.pagination')}</option>
              <option value="layout">{t('common.layout')}</option>
              <option value="page">{t('common.page')}</option>
              <option value="background">{t('accessibility.artifactsPanel.background')}</option>
            </select>
          </div>
          <div>
            <label htmlFor="art-hf-scope" className={labelCls}>
              {t('common.pages')}
            </label>
            <select id="art-hf-scope" className={inputCls} value={hfScope} onChange={(e) => setHfScope(e.target.value as 'all' | 'page')}>
              <option value="all">{t('common.all')}</option>
              <option value="page">{t('accessibility.artifactsPanel.pagePage', { page })}</option>
            </select>
          </div>
        </div>
        <div className="mt-2 flex justify-end">
          <Button
            size="sm"
            disabled={ws.busy}
            onClick={() =>
              void ws.apply('/api/a11y/artifacts', { mode: 'headers-footers', margin, artifact_type: hfType, pages: hfScope === 'page' ? String(page) : 'all' }, 'Mark headers and footers as artifacts')
            }
          >
            {t('accessibility.artifactsPanel.markHeadersAndFooters')}
          </Button>
        </div>
      </section>

      <section aria-labelledby="art-regions" className="rounded-xl border border-border p-3">
        <PanelHeading title={t('accessibility.artifactsPanel.regions')}>
          <Button
            size="xs"
            variant={drawMode ? 'primary' : 'secondary'}
            aria-pressed={drawMode}
            leftIcon={<SquareDashedMousePointer />}
            onClick={() => setDrawMode(!drawMode)}
          >
            {drawMode ? t('accessibility.artifactsPanel.drawing') : t('accessibility.artifactsPanel.drawRegion')}
          </Button>
        </PanelHeading>
        <h3 id="art-regions" className="sr-only">
          {t('accessibility.artifactsPanel.artifactRegions')}
        </h3>
        <Hint>{t('accessibility.artifactsPanel.turnOnDrawingThenDrag')}</Hint>
        {regions.length > 0 ? (
          <ul className="mt-2 space-y-1">
            {regions.map((r, i) => (
              <li key={i} className="flex items-center gap-2 rounded-lg bg-surface-2 px-2 py-1 text-xs">
                <button type="button" className="min-w-0 flex-1 truncate text-left hover:underline focus-visible:outline-2 focus-visible:outline-brand-500" onClick={() => ws.setPage(r.page)}>
                  {t('accessibility.artifactsPanel.pagePage2', { page: r.page })} {r.rect.map((v) => Math.round(v)).join(', ')}
                </button>
                <Button size="xs" variant="ghost" aria-label={t('accessibility.artifactsPanel.removeRegionCount', { count: i + 1 })} onClick={() => setRegions(regions.filter((_, j) => j !== i))} className="px-1!">
                  <X />
                </Button>
              </li>
            ))}
          </ul>
        ) : (
          <p className="mt-2 rounded-lg border border-dashed border-border px-3 py-4 text-center text-xs text-muted">{t('accessibility.artifactsPanel.noRegionsYet')}</p>
        )}
        <div className="mt-2 flex flex-wrap items-end justify-between gap-2">
          <div className="w-36">
            <label htmlFor="art-r-type" className={labelCls}>
              {t('common.type')}
            </label>
            <select id="art-r-type" className={inputCls} value={regionType} onChange={(e) => setRegionType(e.target.value as ArtifactType)}>
              <option value="layout">{t('common.layout')}</option>
              <option value="background">{t('accessibility.artifactsPanel.background')}</option>
              <option value="page">{t('common.page')}</option>
              <option value="pagination">{t('accessibility.artifactsPanel.pagination')}</option>
              <option value="auto">{t('common.automatic')}</option>
            </select>
          </div>
          <div className="flex gap-2">
            {regions.length > 0 && (
              <Button size="sm" variant="ghost" leftIcon={<Trash />} onClick={() => setRegions([])}>
                {t('common.clear')}
              </Button>
            )}
            <Button size="sm" disabled={ws.busy || !regions.length} onClick={() => void markRegions()}>
              {t('accessibility.artifactsPanel.markAsArtifacts')}
            </Button>
          </div>
        </div>
      </section>
      <Hint>{t('accessibility.artifactsPanel.toHideASingleTagged')}</Hint>
    </div>
  )
}
