/**
 * Drag-to-place from the Recent panel (sign / stamp tools). The panel arms the dragged item
 * (active signature or stamp pick) and dispatches PLACE_EVENT on the page overlay under the
 * pointer; the overlay places it at that point through the same code as a click on the page.
 */
export const PLACE_EVENT = 'folio:place-at'

export interface PlaceDetail {
  clientX: number
  clientY: number
  /** Alt held: place without grid / guide snapping, as with a click. */
  free: boolean
}

/** The rendered page (`.v-page`) under the viewport point, if the point is on a page. */
export function pageAt(clientX: number, clientY: number): HTMLElement | null {
  const el = document.elementFromPoint(clientX, clientY)
  const page = el instanceof Element ? el.closest<HTMLElement>('.v-page') : null
  return page && page.querySelector(':scope > .v-overlay') ? page : null
}

/** Ask the overlay of `page` to place the armed item at the viewport point. */
export function placeOnPage(page: HTMLElement, detail: PlaceDetail): void {
  page.querySelector(':scope > .v-overlay')?.dispatchEvent(new CustomEvent<PlaceDetail>(PLACE_EVENT, { detail }))
}
