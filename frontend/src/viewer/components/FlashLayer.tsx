/** Short pulse over rects on a page: a focused comment, a deep-link highlight, a link target. */
import { pdfRectToCss, type PageGeom } from '../coords'
import { useViewer } from '../store'

export default function FlashLayer({ page, geom }: { page: number; geom: PageGeom }) {
  const flash = useViewer((s) => (s.flash?.page === page ? s.flash : null))
  if (!flash) return null
  return (
    <div className="pointer-events-none absolute inset-0 z-[3]" aria-hidden key={flash.nonce}>
      {flash.rects.map((r, i) => {
        const c = pdfRectToCss(geom, r)
        const pad = 3
        return <div key={i} className="v-flash" style={{ left: c.left - pad, top: c.top - pad, width: Math.max(8, c.width + pad * 2), height: Math.max(8, c.height + pad * 2) }} />
      })}
    </div>
  )
}
