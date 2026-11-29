/**
 * Lazy handles on the service plugins' reusable components (share, cloud storage, library
 * notifications and thumbnails, PWA). They live in pages/plugins/<module>/ and are mounted, never
 * copied: each one is its own chunk, so the app shell and the viewer stay light until a service is
 * used, and a plugin missing from the build rejects here instead of breaking the bundle
 * (see optional.ts). Wrap every mount in <ServiceBoundary> so a failure degrades to a short note.
 */
import { lazy } from 'react'
import { loadOptional } from './optional'

export const LazyShareDialog = lazy(() => loadOptional('shareDialog').then((m) => ({ default: m.ShareDialog })))
export const LazyCloudPicker = lazy(() => loadOptional('cloudPicker'))
export const LazyNotificationsBell = lazy(() => loadOptional('notificationsBell'))
export const LazyUpdateToast = lazy(() => loadOptional('updateToast'))
export const LazyDocThumb = lazy(() => loadOptional('docThumb'))
