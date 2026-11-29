/**
 * Optional plugin modules (share, cloud storage, AI, e-sign, teams, library extras, PWA).
 *
 * They are resolved with import.meta.glob instead of import(): when a plugin folder is absent the
 * glob is simply empty, so the bundle still builds and the control that needed it hides or shows a
 * short note (see ServiceBoundary). Each non-eager entry is its own chunk, so none of this code
 * lands in the app shell or viewer chunks until it is used. Types are type-only imports (erased
 * by the bundler).
 *
 *   loadOptional('esign').then((m) => m.getInbox())
 *   hasOptional('ai')            // is the plugin present in this build?
 *   pwa()                        // the (eagerly loaded) install-prompt module, or null
 */
type Modules = {
  shareDialog: typeof import('../../pages/plugins/share/ShareDialog')
  cloudPicker: typeof import('../../pages/plugins/connectors/CloudPicker')
  connectors: typeof import('../../pages/plugins/connectors/connectorsClient')
  notificationsBell: typeof import('../../pages/plugins/library/NotificationsBell')
  notifications: typeof import('../../pages/plugins/library/notificationsApi')
  docThumb: typeof import('../../pages/plugins/library/DocThumb')
  updateToast: typeof import('../../pages/plugins/capture/UpdateToast')
  esign: typeof import('../../pages/plugins/esign/esignApi')
  teams: typeof import('../../pages/plugins/teams/teamsApi')
  aiClient: typeof import('../../pages/plugins/ai/aiClient')
  ai: typeof import('../../pages/plugins/ai/index')
  aiUi: typeof import('../../pages/plugins/ai/ui')
}

const LOADERS = import.meta.glob([
  '../../pages/plugins/share/ShareDialog.tsx',
  '../../pages/plugins/connectors/CloudPicker.tsx',
  '../../pages/plugins/connectors/connectorsClient.ts',
  '../../pages/plugins/library/NotificationsBell.tsx',
  '../../pages/plugins/library/notificationsApi.ts',
  '../../pages/plugins/library/DocThumb.tsx',
  '../../pages/plugins/capture/UpdateToast.tsx',
  '../../pages/plugins/esign/esignApi.ts',
  '../../pages/plugins/teams/teamsApi.ts',
  '../../pages/plugins/ai/aiClient.ts',
  '../../pages/plugins/ai/index.ts',
  '../../pages/plugins/ai/ui.tsx',
])

export const OPTIONAL_PATHS: { [K in keyof Modules]: string } = {
  shareDialog: '../../pages/plugins/share/ShareDialog.tsx',
  cloudPicker: '../../pages/plugins/connectors/CloudPicker.tsx',
  connectors: '../../pages/plugins/connectors/connectorsClient.ts',
  notificationsBell: '../../pages/plugins/library/NotificationsBell.tsx',
  notifications: '../../pages/plugins/library/notificationsApi.ts',
  docThumb: '../../pages/plugins/library/DocThumb.tsx',
  updateToast: '../../pages/plugins/capture/UpdateToast.tsx',
  esign: '../../pages/plugins/esign/esignApi.ts',
  teams: '../../pages/plugins/teams/teamsApi.ts',
  aiClient: '../../pages/plugins/ai/aiClient.ts',
  ai: '../../pages/plugins/ai/index.ts',
  aiUi: '../../pages/plugins/ai/ui.tsx',
}

/** Raised when a service's plugin is not part of this build. */
export class ServiceMissingError extends Error {
  constructor(key: string) {
    super(`The ${key} service is not installed`)
    this.name = 'ServiceMissingError'
  }
}

export function hasOptional(key: keyof Modules): boolean {
  return OPTIONAL_PATHS[key] in LOADERS
}

export function loadOptional<K extends keyof Modules>(key: K): Promise<Modules[K]> {
  const load = LOADERS[OPTIONAL_PATHS[key]]
  return load ? (load() as Promise<Modules[K]>) : Promise.reject(new ServiceMissingError(key))
}

// The PWA install plumbing is already loaded eagerly by the capture plugin, so an eager glob costs
// nothing extra and lets the header read it synchronously.
const PWA = import.meta.glob<typeof import('../../pages/plugins/capture/pwa')>('../../pages/plugins/capture/pwa.ts', { eager: true })

export function pwa(): typeof import('../../pages/plugins/capture/pwa') | null {
  return PWA['../../pages/plugins/capture/pwa.ts'] ?? null
}
