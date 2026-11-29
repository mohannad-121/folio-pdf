/** Typed access to the Electron preload bridge (`window.folioDesktop`), absent in the browser. */

export type DesktopCommand =
  | 'close-tab'
  | 'present'
  | 'next-tab'
  | 'prev-tab'
  | 'print'
  | 'shortcuts'
  | 'customize-toolbar'
  | 'go-to-page'
  | 'find'
  | 'find-replace'
  | 'full-screen'
  | 'rotate-cw'
  | 'rotate-ccw'
  | 'first-page'
  | 'last-page'

export interface FolioDesktopBridge {
  isDesktop: true
  platform: string
  version: string
  openExternal: (url: string) => Promise<void>
  showItemInFolder: (path: string) => Promise<void>
  /** A PDF was opened from the OS (menu, double-click, drop on the icon); `fileId` is already uploaded. */
  onOpenFile: (cb: (payload: { path?: string; fileId?: string }) => void) => () => void
  /** A folio:// link or File > Open from URL. `url` is null when the user should be asked for one. */
  onOpenUrl?: (cb: (payload: { url: string | null }) => void) => () => void
  /** View > Presentation from the application menu. */
  onPresent?: (cb: () => void) => () => void
  /** Viewer commands from the application menu (Close tab, Print…, Keyboard shortcuts…, tabs). */
  onCommand?: (cb: (payload: { cmd: DesktopCommand }) => void) => () => void
  /** File > Open from Library… ('open') and File > Save to Library ('save'). */
  onLibrary?: (cb: (payload: { action: 'open' | 'save' }) => void) => () => void
  /** Show the OS settings (or instructions) for making Folio the default PDF app. */
  setDefaultPdfApp?: () => Promise<{ ok: boolean; message?: string }>
  /** Remember an opened document in the File > Recent files menu. */
  addRecent?: (entry: { title: string; fileId?: string; path?: string; url?: string }) => Promise<void>
  getHealth: () => Promise<Record<string, unknown>>
  copyText: (text: string) => Promise<void>
  openLogs: () => Promise<void>
  relaunch: () => Promise<void>
}

declare global {
  interface Window {
    folioDesktop?: FolioDesktopBridge
  }
}

export function desktopBridge(): FolioDesktopBridge | undefined {
  return typeof window !== 'undefined' ? window.folioDesktop : undefined
}

export function isDesktop(): boolean {
  return !!desktopBridge()?.isDesktop
}
