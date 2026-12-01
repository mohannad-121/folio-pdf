/** Placing a stamp from the stamp library (POST /api/stamps/apply) as a Stamp annotation. */
import { postJson, type ToolResult } from '../lib/api'
import { translate } from '../lib/i18n'
import { clampRect, roundRect, type PageGeom } from './coords'
import { runServerChange } from './docSwap'
import { rememberStamp } from './recentStamps'
import { useViewer } from './store'
import type { PointT } from './types'

/** Place the chosen library stamp centred on `p` (displayed-page points). */
export function placeLibraryStamp(page: number, p: PointT, geom: PageGeom): void {
  const s = useViewer.getState()
  const pick = s.stampPick
  if (!pick) return
  rememberStamp(pick)
  const w = Math.min(s.stamp.libWidth, geom.width)
  const h = w / Math.max(0.1, pick.aspect)
  const r = roundRect(clampRect(geom, [p[0] - w / 2, p[1] - h / 2, p[0] + w / 2, p[1] + h / 2]))
  if (pick.local) {
    // A stamp kept in this browser (free plan): an image on the page, movable until saved.
    s.addOp({ type: 'signature', page, rect: r, image_file_id: pick.local.file_id })
    return
  }
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone
  void runServerChange(
    (fid, pw) =>
      postJson<ToolResult>('/api/stamps/apply', {
        file_id: fid,
        password: pw ?? null,
        stamp_id: pick.id,
        pages: String(page),
        position: 'custom',
        x: r[0],
        y: r[1],
        width_pt: r[2] - r[0],
        opacity: s.stamp.opacity,
        as_annotation: true,
        timezone: tz,
      }),
    { label: 'stl.busy', success: translate('stl.placed', { label: pick.label }) },
  ).then((res) => {
    // The new stamp is an annotation: refresh the comments panel and the annotation outlines.
    if (res) useViewer.getState().setComments({ status: 'idle' })
  })
}
