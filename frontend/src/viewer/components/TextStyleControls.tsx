/** Font family + Bold / Italic / Underline / Strike-through toggles (toolbar and properties panel). */
import clsx from 'clsx'
import { Bold, Italic, Strikethrough, Underline } from 'lucide-react'
import { FONT_OPTIONS, fontParts, withFont, type TextStylePatch, type TextStyleValue } from '../fonts'
import type { FontFamilyName } from '../types'
import { inputCls } from './ui'

export default function TextStyleControls({ value, onChange, size = 'md', disabled }: { value: TextStyleValue; onChange: (patch: TextStylePatch) => void; size?: 'sm' | 'md'; disabled?: boolean }) {
  const parts = fontParts(value.font)
  const btn = (label: string, shortcut: string, on: boolean, icon: React.ReactNode, toggle: () => void, note?: string) => (
    <button
      type="button"
      aria-label={label}
      aria-pressed={on}
      disabled={disabled}
      title={`${label} (${shortcut})${note ? ` - ${note}` : ''}`}
      onClick={toggle}
      className={clsx(
        'grid shrink-0 place-items-center rounded-md border transition disabled:cursor-not-allowed disabled:opacity-40',
        size === 'sm' ? 'h-7 w-7' : 'h-7 w-8',
        on ? 'border-brand-500 bg-brand-50 text-brand-700 dark:bg-brand-900/40 dark:text-brand-200' : 'border-neutral-300 text-neutral-700 hover:bg-neutral-50 dark:border-neutral-600 dark:text-neutral-200 dark:hover:bg-neutral-800',
      )}
    >
      {icon}
    </button>
  )
  return (
    <div className={clsx('flex items-center gap-1', size === 'md' && 'flex-wrap')}>
      <select
        aria-label="Font"
        value={parts.family}
        disabled={disabled}
        onChange={(e) => onChange({ font: withFont(value.font, { family: e.target.value as FontFamilyName }) })}
        className={clsx(inputCls, size === 'sm' ? 'h-7 w-28 max-w-28 shrink-0 py-0 text-xs' : 'w-auto min-w-0 flex-1')}
      >
        {FONT_OPTIONS.map((f) => (
          <option key={f.v} value={f.v}>
            {f.label}
          </option>
        ))}
      </select>
      <div className="flex items-center gap-0.5" role="group" aria-label="Text style">
        {btn('Bold', 'Ctrl+B', parts.bold, <Bold size={14} />, () => onChange({ font: withFont(value.font, { bold: !parts.bold }) }))}
        {btn('Italic', 'Ctrl+I', parts.italic, <Italic size={14} />, () => onChange({ font: withFont(value.font, { italic: !parts.italic }) }))}
        {btn('Underline', 'Ctrl+U', !!value.underline, <Underline size={14} />, () => onChange({ underline: !value.underline }), 'drawn as a line under the text when saved')}
        {btn('Strike-through', 'Ctrl+Shift+X', !!value.strike, <Strikethrough size={14} />, () => onChange({ strike: !value.strike }), 'drawn as a line through the text when saved')}
      </div>
    </div>
  )
}
