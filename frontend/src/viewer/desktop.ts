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
  /** Show the OS settings (or instructions) for making AM PDF Editor the default PDF app. */
  setDefaultPdfApp?: () => Promise<{ ok: boolean; message?: string }>
  /** Remember an opened document in the File > Recent files menu. */
  addRecent?: (entry: { title: string; fileId?: string; path?: string; url?: string }) => Promise<void>
  getHealth: () => Promise<Record<string, unknown>>
  copyText: (text: string) => Promise<void>
  openLogs: () => Promise<void>
  relaunch: () => Promise<void>
  /** Connected AM PDF Editor server (newer desktop builds). */
  server?: {
    info: () => Promise<DesktopServerInfo>
    connect: (url: string, token: string) => Promise<DesktopServerInfo>
    disconnect: () => Promise<DesktopServerInfo>
    request: <T = unknown>(path: string) => Promise<T>
    openDocument: (docId: string) => Promise<DesktopFileOut>
    openConnectWindow: () => Promise<void>
    onChange: (cb: (info: DesktopServerInfo) => void) => () => void
  }
  sync?: {
    run: () => Promise<DesktopSyncStatus>
    status: () => Promise<DesktopSyncStatus>
    setInterval: (minutes: number) => Promise<DesktopServerInfo>
    onStatus: (cb: (status: DesktopSyncStatus) => void) => () => void
  }
  editImageExternally?: (fileId: string, page: number, xref: number, password?: string) => Promise<{ token: string; path: string }>
  stopImageEdit?: (token: string) => Promise<void>
  onImageEdited?: (cb: (payload: DesktopImageEdited) => void) => () => void
  /**
   * Unsaved work and the window close prompt (Save changes / Keep as draft / Discard): the page
   * reports how many documents have unsaved changes, the app asks on close and the page answers
   * `closeReady` once it saved, kept drafts or discarded.
   */
  drafts?: {
    setUnsaved: (count: number) => void
    onCloseRequest: (cb: (payload: { choice: 'save' | 'draft' | 'discard' }) => void) => () => void
    closeReady: (proceed: boolean) => void
  }
  listPrinters?: () => Promise<DesktopPrinter[]>
  print?: (opts: DesktopPrintOptions) => Promise<{ ok: boolean; reason: string | null }>
}

export interface DesktopFileOut {
  file_id: string
  name: string
  size: number
  content_type: string
  download_url: string
  [k: string]: unknown
}

export interface DesktopSyncStatus {
  state: 'idle' | 'running' | 'error'
  lastRun: string | null
  message: string | null
  progress: number | null
  lastResult: { upload: number; version: number; conflict: number; link: number; skip: number; errors: { id: string; name: string; action: string; message: string }[] } | null
}

export interface DesktopServerInfo {
  connected: boolean
  url: string | null
  user: { id: string; email: string; name: string | null } | null
  connectedAt: string | null
  encrypted: boolean
  syncIntervalMinutes: number
  sync: DesktopSyncStatus
  port: number | null
  portFallback: boolean
}

export interface DesktopImageEdited {
  token: string
  fileId: string
  page: number
  xref: number
  bytes: Uint8Array
}

export interface DesktopPrinter {
  name: string
  displayName: string
  description: string
  isDefault: boolean
  status: number
}

export interface DesktopPrintOptions {
  deviceName?: string
  duplexMode?: 'simplex' | 'shortEdge' | 'longEdge'
  copies?: number
  /** Zero-based, inclusive page ranges of the page being printed. */
  pageRanges?: { from: number; to: number }[]
  landscape?: boolean
  color?: boolean
  /** Always false: the desktop never prints without the user's say. */
  silent?: false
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

// ---- native printing (the viewer's PrintDialog) ------------------------------------------------

/** Installed printers, or null outside the desktop app (or on an older desktop build). */
export async function desktopPrinters(): Promise<DesktopPrinter[] | null> {
  const b = desktopBridge()
  if (!b?.listPrinters) return null
  try {
    return await b.listPrinters()
  } catch {
    return null
  }
}

/** Print the current page natively with these options; null outside the desktop app. */
export async function desktopPrint(opts: DesktopPrintOptions): Promise<{ ok: boolean; reason: string | null } | null> {
  const b = desktopBridge()
  if (!b?.print) return null
  return b.print({ ...opts, silent: false })
}

// ---- external image editing -------------------------------------------------------------------

/** Whether "Edit in external app" is available (desktop builds that have the bridge). */
export function canEditImageExternally(): boolean {
  return typeof desktopBridge()?.editImageExternally === 'function'
}

/**
 * Open a page image (1-based page) in the system's image editor. `onSaved` gets the new PNG bytes
 * each time it is saved there. Resolves a stop function, or null outside the desktop app.
 */
export async function editImageExternally(fileId: string, page: number, xref: number, onSaved: (bytes: Uint8Array) => void, password?: string): Promise<(() => void) | null> {
  const b = desktopBridge()
  if (!b?.editImageExternally || !b.onImageEdited) return null
  const { token } = await b.editImageExternally(fileId, page, xref, password)
  const off = b.onImageEdited((p) => {
    if (p.token === token) onSaved(p.bytes)
  })
  return () => {
    off()
    void b.stopImageEdit?.(token)
  }
}

// ---- connected AM PDF Editor server -------------------------------------------------------------------

/** The connected server, or null (no desktop, older desktop, or not connected). */
export async function desktopServer(): Promise<DesktopServerInfo | null> {
  const b = desktopBridge()
  if (!b?.server) return null
  try {
    const info = await b.server.info()
    return info.connected ? info : null
  } catch {
    return null
  }
}

export function desktopSync(): FolioDesktopBridge['sync'] | null {
  return desktopBridge()?.sync ?? null
}
