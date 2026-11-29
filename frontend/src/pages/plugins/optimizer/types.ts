/** Shapes of the PDF Optimizer API (backend: app/tools/optimizer.py). */
import { translate } from '../../../lib/i18n'

export type Method = 'average' | 'bicubic' | 'subsample'
export type Compression = 'jpeg' | 'jpeg2000' | 'flate' | 'keep'
export type MonoCompression = 'ccitt' | 'jbig2' | 'flate' | 'keep'

export interface ImageSettings {
  color_dpi: number | null
  gray_dpi: number | null
  mono_dpi: number | null
  downsample_above_dpi: number | null
  color_above_dpi: number | null
  gray_above_dpi: number | null
  mono_above_dpi: number | null
  color_method: Method
  gray_method: Method
  mono_method: Method
  color_compression: Compression
  jpeg_quality: number
  gray_compression: Compression | null
  gray_jpeg_quality: number | null
  mono_compression: MonoCompression
  jbig2_symbol_mode: boolean
  skip_if_larger: boolean
}

export interface FontSettings {
  subset: boolean
  unembed_standard14: boolean
  unembed: string[]
}

export interface TransparencySettings {
  flatten: boolean
  preset: 'low' | 'medium' | 'high' | 'custom'
  raster_dpi: number | null
  raster_colorspace?: 'auto' | 'rgb' | 'cmyk'
  line_art_dpi: number | null
  gradient_dpi: number | null
  convert_text_to_outlines: boolean | null
  clip_complex_regions: boolean | null
}

export interface CleanUpSettings {
  object_streams: 'generate' | 'preserve' | 'disable'
  recompress_flate: boolean
  remove_invalid_bookmarks: boolean
  remove_invalid_links: boolean
  remove_unreferenced_destinations: boolean
  remove_unused_resources: boolean
  optimize_page_content: boolean
  linearize: boolean
  pdf_version: 'keep' | '1.4' | '1.5' | '1.6' | '1.7' | '2.0'
}

export interface Settings {
  images: ImageSettings
  fonts: FontSettings
  transparency: TransparencySettings
  discard_objects: Record<string, boolean>
  discard_user_data: Record<string, boolean>
  clean_up: CleanUpSettings
}

export interface BuiltinPreset {
  id: string
  name: string
  description: string
  settings: Settings
}

export interface FlattenPreset {
  id: 'low' | 'medium' | 'high'
  name: string
  description: string
  settings: { raster_dpi: number; line_art_dpi: number; gradient_dpi: number; convert_text_to_outlines: boolean; clip_complex_regions: boolean }
}

export interface CustomPreset {
  id: string
  preset: string
  name: string
  settings: Settings | null
  updated_at?: string | null
}

export interface AuditCategory {
  key: string
  name: string
  bytes: number
  percent: number
  count: number
}

export interface AuditFont {
  name: string
  type: string
  embedded: boolean
  subset: boolean
  count: number
  bytes: number
  percent: number
}

export interface AuditData {
  total_bytes: number
  pdf_version: string
  page_count: number
  object_count: number
  linearized: boolean
  categories: AuditCategory[]
  fonts: AuditFont[]
  largest_objects: { xref: number; type: string; category: string; bytes: number; page: number | null }[]
}

export interface OptimizeAction {
  action: string
  status: 'ok' | 'skipped' | 'warning'
  detail: string
}

export interface OptimizeData {
  preset: string
  original_size: number
  optimized_size: number
  saved_bytes: number
  saved_percent: number
  images_examined: number
  images_downsampled: number
  images_recompressed: number
  categories: { name: string; before: number; after: number; saved: number; saved_percent: number }[]
  actions: OptimizeAction[]
}

export const clone = <T,>(v: T): T => JSON.parse(JSON.stringify(v)) as T

export function settingsSummary(s: Settings): string {
  const parts = [s.images.color_dpi ? `${s.images.color_dpi} ppi` : 'no downsampling', s.images.color_compression.toUpperCase()]
  if (s.transparency.flatten) parts.push(translate('optimizer.types.flattenPreset', { preset: s.transparency.preset }))
  if (s.clean_up.linearize) parts.push(translate('optimizer.types.fastWebView'))
  return parts.join(' · ')
}
