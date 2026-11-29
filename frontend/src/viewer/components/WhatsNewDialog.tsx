import { Link } from 'react-router-dom'
import { CHANGELOG } from '../../lib/changelog'
import { useT } from '../../lib/i18n'
import { Dialog, btnPrimaryCls } from './ui'

/** Help > What's new (the same list as the home page card). */
export default function WhatsNewDialog({ onClose }: { onClose: () => void }) {
  const t = useT()
  return (
    <Dialog
      title={t('v.whatsNew')}
      onClose={onClose}
      width="max-w-lg"
      footer={
        <button type="button" className={btnPrimaryCls} onClick={onClose}>
          {t('common.done')}
        </button>
      }
    >
      {CHANGELOG.map((r) => (
        <section key={r.id} className="mb-4 last:mb-0">
          <h3 className="text-sm font-semibold">
            {r.title} <time className="ms-1 text-xs font-normal text-neutral-500">{new Date(r.date).toLocaleDateString(t.lang, { year: 'numeric', month: 'long', day: 'numeric' })}</time>
          </h3>
          <ul className="mt-2 flex flex-col gap-2 text-sm">
            {r.items.map((it) => (
              <li key={it.title} className="rounded-lg border border-neutral-200 px-3 py-2 dark:border-neutral-700">
                <div className="font-medium">
                  {it.to && !it.to.startsWith('/view') ? (
                    <Link to={it.to} onClick={onClose} className="hover:underline">
                      {it.title}
                    </Link>
                  ) : (
                    it.title
                  )}
                </div>
                <p className="mt-0.5 text-xs text-neutral-600 dark:text-neutral-400">{it.text}</p>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </Dialog>
  )
}
