/** "Get more fonts" dialog opened from the editor's font picker: browse, download, use. */
import { Link } from 'react-router-dom'
import { Dialog } from '../../../components/ui'
import type { LibraryFont } from '../../../lib/fonts'
import FontBrowser from './FontBrowser'
import { useT } from '../../../lib/i18n'

export default function FontBrowserDialog({
  open,
  onClose,
  onSelect,
  initialScript,
  initialQuery,
}: {
  open: boolean
  onClose: () => void
  /** Called with a downloaded family; the dialog closes afterwards. */
  onSelect: (font: LibraryFont) => void
  initialScript?: string
  initialQuery?: string
}) {
  const t = useT()
  return (
    <Dialog
      open={open}
      onClose={onClose}
      size="lg"
      title={t('fonts.fontBrowserDialog.getMoreFonts')}
      description={
        <>
          {t('fonts.fontBrowserDialog.freeOpenSourceFontsFor')}
          <Link to="/fonts" className="font-medium text-brand-600 underline-offset-2 hover:underline dark:text-brand-300" onClick={onClose}>
            {t('fonts.fontBrowserDialog.fontsPage')}
          </Link>
          .
        </>
      }
    >
      {open && (
        <FontBrowser
          mode="pick"
          initialScript={initialScript}
          initialQuery={initialQuery}
          listClassName="max-h-[min(55vh,520px)]"
          onPick={(f) => {
            onSelect(f)
            onClose()
          }}
        />
      )}
    </Dialog>
  )
}
