import clsx from 'clsx'
import { memo, useEffect, useRef, type CSSProperties } from 'react'
import { cssSize, type PageGeom } from '../coords'
import { AnnotationMode, getPage, pdfjsLib, renderPage, type RenderTask } from '../pdfjs'
import { useShell } from '../shell'
import { useViewer } from '../store'
import { CertSignLayer } from './CertSign'
import CommentToolLayer from './CommentToolLayer'
import FlashLayer from './FlashLayer'
import FormsLayer from './FormsLayer'
import MeasureLayer, { MeasurementsGhost } from './MeasureLayer'
import OverlayLayer from './OverlayLayer'
import PrepareFormLayer from './PrepareFormLayer'
import { GridLayer, GuidesLayer, ImageUninvertLayer } from './PageGuides'
import TextEditLayer from './TextEditLayer'

interface Props {
  page: number // 1-based
  geom: PageGeom
  left: number
  top: number
  visible: boolean
}

function PageViewInner({ page, geom, left, top, visible }: Props) {
  const doc = useViewer((s) => s.doc)
  const mode = useViewer((s) => s.mode)
  const hasFields = useViewer((s) => s.fields.length > 0)
  const pageOpsInfo = useViewer((s) => {
    let deleted = false
    let rotate = 0
    for (const p of s.ops) {
      if (!('page' in p.op) || p.op.page !== page) continue
      if (p.op.type === 'delete_page') deleted = true
      if (p.op.type === 'rotate_page') rotate += p.op.angle
    }
    return deleted ? 'deleted' : rotate ? `rot${((rotate % 360) + 360) % 360}` : ''
  })
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const textRef = useRef<HTMLDivElement>(null)
  const { w, h } = cssSize(geom)
  const formsMode = mode === 'forms' && hasFields
  // The designer draws its own field boxes: keep pdf.js from painting the widgets underneath.
  const hideWidgets = formsMode || mode === 'prepare'
  const uninvert = useShell((s) => s.comfort.tint === 'night' && s.comfort.keepImages)
  const bookmarked = useViewer((s) => s.bookmarks.some((b) => b.page === page))
  const layerVisibility = useViewer((s) => s.layerVisibility)

  useEffect(() => {
    const canvas = canvasRef.current
    const textEl = textRef.current
    if (!doc || !visible || !canvas || !textEl) return
    let cancelled = false
    let task: RenderTask | null = null
    const timer = setTimeout(async () => {
      try {
        const pdfPage = await getPage(doc, page)
        if (cancelled) return
        const rotation = (pdfPage.rotate + geom.rotation) % 360
        const off = document.createElement('canvas')
        const r = renderPage(pdfPage, off, geom.scale, rotation, hideWidgets ? AnnotationMode.ENABLE_FORMS : AnnotationMode.ENABLE, layerVisibility)
        task = r.task
        const ok = await r.done
        if (!ok || cancelled) return
        canvas.width = off.width
        canvas.height = off.height
        canvas.getContext('2d')?.drawImage(off, 0, 0)
        // text layer
        textEl.replaceChildren()
        textEl.style.setProperty('--total-scale-factor', String(geom.scale))
        const vp = pdfPage.getViewport({ scale: geom.scale, rotation })
        const tl = new pdfjsLib.TextLayer({ textContentSource: pdfPage.streamTextContent(), container: textEl, viewport: vp })
        await tl.render()
        if (cancelled) return
        const end = document.createElement('div')
        end.className = 'endOfContent'
        textEl.appendChild(end)
      } catch (e) {
        if (!cancelled) console.warn('page render failed', page, e)
      }
    }, 40)
    return () => {
      cancelled = true
      clearTimeout(timer)
      task?.cancel()
    }
  }, [doc, page, geom.scale, geom.rotation, visible, hideWidgets, layerVisibility])

  const style: CSSProperties = { left, top, width: w, height: h }

  return (
    <div className={clsx('v-page', `mode-${mode}`, pageOpsInfo === 'deleted' && 'opacity-50')} style={style} data-page={page}>
      <canvas ref={canvasRef} aria-label={`Page ${page}`} />
      {visible && uninvert && <ImageUninvertLayer page={page} geom={geom} />}
      <GridLayer w={w} h={h} scale={geom.scale} />
      <div ref={textRef} className="textLayer" />
      {visible && mode === 'edit-text' && <TextEditLayer page={page} geom={geom} />}
      {visible && formsMode && <FormsLayer page={page} geom={geom} />}
      {visible && <OverlayLayer page={page} geom={geom} cssW={w} cssH={h} />}
      {visible && mode === 'prepare' && <PrepareFormLayer page={page} geom={geom} cssW={w} cssH={h} />}
      {visible && mode === 'certify' && <CertSignLayer page={page} geom={geom} cssW={w} cssH={h} />}
      {visible && mode === 'comment' && <CommentToolLayer page={page} geom={geom} cssW={w} cssH={h} />}
      {visible && mode === 'measure' && <MeasureLayer page={page} geom={geom} cssW={w} cssH={h} />}
      {visible && mode !== 'measure' && <MeasurementsGhost page={page} geom={geom} />}
      {visible && <FlashLayer page={page} geom={geom} />}
      {visible && <GuidesLayer w={w} h={h} scale={geom.scale} />}
      {bookmarked && <span className="v-page-bookmark" aria-label="Bookmarked page" title="In My bookmarks" />}
      {pageOpsInfo && (
        <div className="pointer-events-none absolute left-2 top-2 z-10 rounded bg-neutral-900/80 px-2 py-0.5 text-[11px] font-medium text-white">
          {pageOpsInfo === 'deleted' ? 'Deleted on save' : `Rotated ${pageOpsInfo.slice(3)}° on save`}
        </div>
      )}
    </div>
  )
}

const PageView = memo(PageViewInner)
export default PageView
