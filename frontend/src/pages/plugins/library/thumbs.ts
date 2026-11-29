/**
 * Page-1 thumbnails for library documents, rendered by the server straight from library storage
 * (GET /api/library/documents/{id}/thumbnail, cached server side per version). The endpoint needs
 * the bearer token, so images are fetched and kept as object URLs, cached per document version in
 * memory for the life of the page. Nothing is copied into the upload store.
 */
import { apiFetch } from '../../../lib/api'
import type { LibraryDoc } from '../../../lib/libraryClient'
import { translate } from '../../../lib/i18n'

type DocKey = Pick<LibraryDoc, 'id' | 'current_version'>

const MAX_CACHED = 300
const memory = new Map<string, Promise<string>>()

const keyOf = (doc: DocKey, width: number) => `${doc.id}:${doc.current_version}:${width}`

function evict() {
  while (memory.size > MAX_CACHED) {
    const [oldest, p] = memory.entries().next().value as [string, Promise<string>]
    memory.delete(oldest)
    p.then((u) => URL.revokeObjectURL(u), () => undefined)
  }
}

export function thumbUrl(doc: DocKey, width = 240): Promise<string> {
  const k = keyOf(doc, width)
  let p = memory.get(k)
  if (!p) {
    p = apiFetch(`/api/library/documents/${encodeURIComponent(doc.id)}/thumbnail?width=${width}`).then(async (res) => {
      if (!res.ok) throw new Error(translate('library.thumbs.previewUnavailableStatus', { status: res.status }))
      return URL.createObjectURL(await res.blob())
    })
    p.catch(() => memory.delete(k))
    memory.set(k, p)
    evict()
  }
  return p
}

export function invalidateThumb(doc: DocKey, width = 240) {
  const k = keyOf(doc, width)
  const p = memory.get(k)
  memory.delete(k)
  p?.then((u) => URL.revokeObjectURL(u), () => undefined)
}
