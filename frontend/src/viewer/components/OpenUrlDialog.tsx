import { Globe } from 'lucide-react'
import { useState } from 'react'
import { useOpenDocuments } from '../hooks/useOpenDocuments'
import { useShell } from '../shell'
import { btnCls, btnPrimaryCls, Dialog, inputCls, Spinner } from './ui'
import { useT } from '../../lib/i18n'

/** "Open from URL…": the server downloads the file (public addresses only) and it opens in a new tab. */
export default function OpenUrlDialog() {
  const state = useShell((s) => s.urlDialog)
  if (!state) return null
  return <OpenUrlForm key={state.initial} initial={state.initial} />
}

function OpenUrlForm({ initial }: { initial: string }) {
  const t = useT()
  const [url, setUrl] = useState(initial)
  const [error, setError] = useState<string | null>(null)
  const { openUrl, busy } = useOpenDocuments()
  const close = () => useShell.getState().setUrlDialog(null)
  const submit = async () => {
    setError(null)
    try {
      await openUrl(url)
      close()
    } catch (e) {
      setError((e as Error).message)
    }
  }
  return (
    <Dialog
      title={t('viewer.openUrlDialog.openFromUrl')}
      onClose={close}
      width="max-w-md"
      footer={
        <>
          <button type="button" className={btnCls} onClick={close}>
            {t('common.cancel')}
          </button>
          <button type="submit" form="v-open-url" className={btnPrimaryCls} disabled={busy || !url.trim()}>
            {busy ? <Spinner className="h-3.5 w-3.5 border-white/40 border-t-white" /> : <Globe size={15} />}
            {busy ? t('common.downloading') : t('common.open')}
          </button>
        </>
      }
    >
      <form
        id="v-open-url"
        onSubmit={(e) => {
          e.preventDefault()
          void submit()
        }}
        className="flex flex-col gap-2"
      >
        <label htmlFor="v-open-url-input" className="text-xs font-medium text-neutral-600 dark:text-neutral-400">
          {t('viewer.openUrlDialog.addressOfAPdf')}
        </label>
        <input
          id="v-open-url-input"
          type="url"
          inputMode="url"
          autoFocus
          required
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          onKeyDown={(e) => e.stopPropagation()}
          placeholder="https://example.com/report.pdf"
          className={inputCls}
          aria-invalid={!!error}
          aria-describedby="v-open-url-help"
        />
        {error ? (
          <p role="alert" className="text-xs text-red-600 dark:text-red-400">
            {error}
          </p>
        ) : (
          <p id="v-open-url-help" className="text-xs text-neutral-500">
            {t('viewer.openUrlDialog.theFileIsDownloadedBy')}
          </p>
        )}
      </form>
    </Dialog>
  )
}
