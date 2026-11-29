import * as icons from 'virtual:tool-icons'
import { FileText, type LucideProps } from 'lucide-react'

/**
 * Resolve a lucide icon by name (used by the tool catalog). Only icons whose names appear as
 * string literals somewhere in src are bundled (see the `folio-tool-icons` plugin in
 * vite.config.ts); anything else falls back to FileText.
 */
export default function ToolIcon({ name, ...props }: { name: string } & LucideProps) {
  const Icon = (icons as Record<string, React.ComponentType<LucideProps> | undefined>)[name] ?? FileText
  return <Icon {...props} />
}
