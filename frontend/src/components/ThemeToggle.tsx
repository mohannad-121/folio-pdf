import { Monitor, Moon, Sun } from 'lucide-react'
import clsx from 'clsx'
import { useTheme, type ThemePref } from '../lib/theme'
import { Tooltip } from './ui'
import { translate, useT } from '../lib/i18n'

const OPTIONS: { value: ThemePref; label: string; Icon: typeof Sun }[] = [
  { value: 'light', get label() { return translate('common.light') }, Icon: Sun },
  { value: 'dark', get label() { return translate('common.dark') }, Icon: Moon },
  { value: 'system', get label() { return translate('cmp.themeToggle.system') }, Icon: Monitor },
]

/**
 * Light / dark / system switch. `compact` renders a single cycling button. Deliberately plain CSS
 * (no motion layout animation): the switch itself must cost nothing on top of the repaint.
 */
export default function ThemeToggle({ compact, className }: { compact?: boolean; className?: string }) {
  const t = useT()
  const pref = useTheme((s) => s.pref)
  const setPref = useTheme((s) => s.setPref)
  const cycle = useTheme((s) => s.cycle)

  if (compact) {
    const cur = OPTIONS.find((o) => o.value === pref) ?? OPTIONS[2]
    return (
      <Tooltip label={t('cmp.themeToggle.themeLabel', { label: cur.label })} side="bottom">
        <button
          type="button"
          onClick={cycle}
          aria-label={t('cmp.themeToggle.themeLabelClickToChange', { label: cur.label })}
          className={clsx('grid size-9 place-items-center rounded-lg text-muted transition hover:bg-surface-2 hover:text-fg', className)}
        >
          <cur.Icon size={17} />
        </button>
      </Tooltip>
    )
  }

  return (
    <div role="radiogroup" aria-label={t('common.theme')} className={clsx('inline-flex items-center gap-0.5 rounded-full bg-surface-2 p-0.5 ring-1 ring-inset ring-border', className)}>
      {OPTIONS.map(({ value, label, Icon }) => {
        const active = value === pref
        return (
          <Tooltip key={value} label={label} side="bottom">
            <button
              type="button"
              role="radio"
              aria-checked={active}
              aria-label={label}
              onClick={() => setPref(value)}
              className={clsx('grid size-7 place-items-center rounded-full', active ? 'bg-surface text-fg shadow-[0_1px_2px_rgb(15_23_42/0.12),0_0_0_1px_var(--color-border)] dark:bg-surface-3' : 'text-muted-2 hover:text-fg')}
            >
              <Icon size={14} />
            </button>
          </Tooltip>
        )
      })}
    </div>
  )
}
