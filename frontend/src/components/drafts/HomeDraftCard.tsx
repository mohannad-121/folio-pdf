/**
 * Home: "Unsaved draft: <name>, edited 5 min ago - Continue editing / Discard" for the most
 * recent draft (the header menu lists the others).
 */
import { motion, useReducedMotion } from 'motion/react'
import { FilePen, Trash } from 'lucide-react'
import { useLang } from '../../lib/i18n'
import { useDrafts } from '../../lib/drafts/store'
import { relativeTime } from '../services/relativeTime'
import { Button } from '../ui'
import { useD, useDraftActions } from './useDraftActions'

export default function HomeDraftCard() {
  const d = useD()
  const lang = useLang((s) => s.lang)
  const drafts = useDrafts((s) => s.drafts)
  const reduce = useReducedMotion()
  const { open, discard, busy } = useDraftActions()
  const draft = drafts[0]
  if (!draft) return null
  const more = drafts.length - 1
  return (
    <div className="mx-auto max-w-7xl px-4 pt-4">
      <motion.section
        initial={reduce ? false : { opacity: 0, y: -6 }}
        animate={{ opacity: 1, y: 0 }}
        aria-label={d('drafts.cardLabel', 'Unsaved draft')}
        className="flex flex-col gap-3 rounded-2xl border border-amber-300/70 bg-amber-50/80 p-4 shadow-sm sm:flex-row sm:items-center dark:border-amber-700/50 dark:bg-amber-950/30"
      >
        <span className="grid size-11 shrink-0 place-items-center rounded-xl bg-amber-100 text-amber-700 dark:bg-amber-900/60 dark:text-amber-200">
          <FilePen size={20} aria-hidden="true" />
        </span>
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-semibold text-fg">
            {d('drafts.cardTitle', 'Unsaved draft: {name}', { name: draft.name })}
          </p>
          <p className="mt-0.5 text-xs text-muted">
            {d('drafts.meta', 'Edited {when} · {n} change(s)', { when: relativeTime(new Date(draft.updatedAt).toISOString(), lang), n: draft.changes })}
            {more > 0 && <> · {d('drafts.cardMore', '{n} more under Continue editing in the header', { n: more })}</>}
          </p>
        </div>
        <div className="flex shrink-0 gap-2">
          <Button size="sm" variant="ghost" leftIcon={<Trash />} disabled={busy === draft.id} onClick={() => void discard(draft.id)}>
            {d('drafts.discard', 'Discard')}
          </Button>
          <Button size="sm" loading={busy === draft.id} onClick={() => void open(draft.id)}>
            {d('drafts.continue', 'Continue editing')}
          </Button>
        </div>
      </motion.section>
    </div>
  )
}
