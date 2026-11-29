import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { Plus } from 'lucide-react'
import clsx from 'clsx'
import { useT } from '../lib/i18n'
import type { ToolDef } from '../lib/tools'
import { fade } from '../lib/motion'
import UploadDropzone from '../components/UploadDropzone'
import SourceButtons from '../components/services/SourceButtons'
import type { FileOut } from '../lib/api'
import type { LibraryDoc } from '../lib/libraryClient'
import FileList from './FileList'
import { acceptFor, acceptLabel, allowsMultiple, fileMatches } from './accept'
import type { InputFile } from './types'

interface Props {
  tool: ToolDef
  files: InputFile[]
  /** `slot` is only used by pdf-pair tools (0 = original, 1 = revised). */
  onAdd: (files: File[], slot?: number) => void
  onRemove: (localId: string) => void
  onReorder: (files: InputFile[]) => void
  /** Files picked from the library or a cloud drive (already stored, no upload). */
  onAddStored?: (files: FileOut[], slot?: number, docs?: LibraryDoc[]) => void
}

const PAIR_LABELS = [
  { name: 'up.original', choose: 'up.chooseOriginal', upload: 'up.uploadOriginal' },
  { name: 'up.revised', choose: 'up.chooseRevised', upload: 'up.uploadRevised' },
] as const

/** Step 1: pick files. Renders the right dropzone layout for the tool's input kind. */
export default function UploadStep({ tool, files, onAdd, onRemove, onReorder, onAddStored }: Props) {
  const accept = acceptFor(tool.input)
  const multiple = allowsMultiple(tool.input)
  const reduce = useReducedMotion()
  const t = useT()
  const what = acceptLabel(tool.input)
  const pdfOnly = tool.input.kind === 'pdf' || tool.input.kind === 'pdf-pair'
  const accepts = (contentType: string, name: string) => fileMatches(tool.input, contentType, name)
  const sources = (many: boolean, className?: string) =>
    onAddStored ? <SourceButtons onPicked={(fs, docs) => onAddStored(fs, undefined, docs)} multiple={many} pdfOnly={pdfOnly} accepts={accepts} className={className} /> : null

  if (tool.input.kind === 'pdf-pair') {
    return (
      <div className="grid gap-4 sm:grid-cols-2">
        {PAIR_LABELS.map((pair, slot) => {
          const f = files.find((x) => x.slot === slot)
          const label = t(pair.name)
          return (
            <section key={pair.name} aria-label={t('tools.uploadStep.labelPdf', { label })}>
              <h3 className="mb-2 flex items-center gap-2 text-sm font-medium text-muted">
                <span className={clsx('inline-grid size-5 place-items-center rounded-full text-[11px] font-semibold text-white', slot === 0 ? 'bg-[var(--accent,var(--color-brand-600))]' : 'bg-cat-review-500')}>{slot + 1}</span>
                {label}
              </h3>
              <AnimatePresence mode="wait" initial={false}>
                {f ? (
                  <motion.div key="file" variants={reduce ? undefined : fade} initial="initial" animate="animate" exit="exit">
                    <FileList files={[f]} onRemove={onRemove} />
                  </motion.div>
                ) : (
                  <motion.div key="drop" variants={reduce ? undefined : fade} initial="initial" animate="animate" exit="exit">
                    <UploadDropzone
                      size="sm"
                      multiple={false}
                      accept={accept}
                      onFiles={(fs) => onAdd(fs.slice(0, 1), slot)}
                      title={t(pair.choose)}
                      hint={t('up.dropOrClick')}
                      label={t(pair.upload)}
                      className="py-8"
                    />
                  </motion.div>
                )}
              </AnimatePresence>
            </section>
          )
        })}
        {files.length < 2 && sources(files.length === 0, 'sm:col-span-2')}
      </div>
    )
  }

  if (files.length === 0) {
    return (
      <div className="space-y-3">
      <UploadDropzone
        accept={accept}
        multiple={multiple}
        onFiles={onAdd}
        hint={
          <>
            {t('up.accepts', { what })} {multiple ? t('up.pasteMany') : t('up.pasteOne')}
          </>
        }
        label={t('up.uploadWhat', { what })}
      />
      {sources(multiple)}
      </div>
    )
  }

  return (
    <div className="space-y-3">
      <FileList files={files} onRemove={onRemove} onReorder={onReorder} sortable={multiple} />
      {multiple && files.length > 1 && <p className="text-xs text-muted">{t('up.reorderHint')}</p>}
      {multiple ? (
        <UploadDropzone
          size="sm"
          accept={accept}
          multiple
          onFiles={onAdd}
          title={
            <span className="inline-flex items-center gap-1">
              <Plus size={14} /> {t('up.addMore')}
            </span>
          }
          label={t('up.addMore')}
        />
      ) : (
        <UploadDropzone size="sm" accept={accept} multiple={false} onFiles={onAdd} title={t('up.replaceTitle')} label={t('up.replace')} />
      )}
      {sources(multiple)}
    </div>
  )
}
