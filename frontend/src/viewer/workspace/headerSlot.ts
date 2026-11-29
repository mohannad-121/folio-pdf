/**
 * Where the workspace header (mode tabs, Find box, Share) renders. The document tab strip exposes a
 * slot element so both sit on ONE row and the page gets the height; without a tab strip the header
 * falls back to its own bar.
 */
import { create } from 'zustand'

interface HeaderSlot {
  el: HTMLElement | null
  setEl: (el: HTMLElement | null) => void
}

export const useHeaderSlot = create<HeaderSlot>((set) => ({
  el: null,
  setEl: (el) => set({ el }),
}))
