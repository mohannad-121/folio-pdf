/**
 * Articles panel (Acrobat's Articles pane): the document's article threads, each a chain of boxes
 * that tells a reader where a story continues (next column, a later page). Create one by drawing
 * its boxes in reading order, follow one ("Read"), retitle, redraw or delete it. Changes save a new
 * version through /api/navigation/articles (docSwap.runServerChange).
 */
import clsx from 'clsx'
import { BookOpenText, Check, Ellipsis, Newspaper, Pencil, Plus, Redo2, SquareDashed, Trash2, Undo2, X } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useArticles } from '../articleStore'
import { blockedByPendingEdits } from '../docSwap'
import { useViewer } from '../store'
import { PopoverButton } from './Popover'
import { BusyBar, DirtyNotice, InlineEdit, PanelEmpty, PanelError, PanelLoading, PanelTitle, useConfirm } from './panelUi'
import { iconBtn, menuRow, smallBtn } from './panelStyles'
import { inputCls } from './ui'
import { useT } from '../../lib/i18n'

export default function ArticlesPanel() {
  const t = useT()
  const fileId = useViewer((s) => s.fileId)
  const password = useViewer((s) => s.password)
  const st = useArticles()
  const [renaming, setRenaming] = useState<number | null>(null)
  const [naming, setNaming] = useState<{ index: number | null; title: string } | null>(null)
  const [confirmNode, ask] = useConfirm()

  useEffect(() => {
    if (fileId) void useArticles.getState().load(fileId, password)
  }, [fileId, password])
  // The boxes show on the pages while this panel is open.
  useEffect(() => {
    useArticles.getState().setShowBeads(true)
    return () => useArticles.getState().setShowBeads(false)
  }, [])

  const articles = st.articles ?? []
  const drawing = st.mode === 'draw' && st.draft
  const startDraw = (index: number | null, title: string) => {
    if (blockedByPendingEdits()) return
    setNaming(null)
    st.startDraw(index, title)
    useViewer.getState().notify('info', 'Drag a box around each part of the article, in reading order. Move to other pages as needed.')
  }
  const remove = async (i: number) => {
    const a = articles[i]
    const ok = await ask({ title: t('viewer.articlesPanel.deleteTitle', { title: a.title || t('viewer.articlesPanel.articleCount', { count: i + 1 }) }), body: t('viewer.articlesPanel.theArticleAndItsBoxes'), confirm: 'Delete article', danger: true })
    if (ok) await st.remove(i)
  }

  return (
    <div className="flex min-h-full flex-col text-sm">
      <PanelTitle title={t('viewer.articlesPanel.articles')} count={articles.length}>
        <button type="button" className={iconBtn} aria-label={t('viewer.articlesPanel.newArticle')} title={t('viewer.articlesPanel.newArticle')} disabled={!!drawing} onClick={() => setNaming({ index: null, title: '' })}>
          <Plus size={15} />
        </button>
      </PanelTitle>
      <BusyBar />
      <DirtyNotice />

      {naming && (
        <form
          className="space-y-2 border-b border-neutral-100 bg-neutral-50 px-3 py-2 text-xs dark:border-neutral-800/70 dark:bg-neutral-900"
          onSubmit={(e) => {
            e.preventDefault()
            startDraw(naming.index, naming.title.trim())
          }}
        >
          <label className="block">
            <span className="mb-1 block font-medium">{t('viewer.articlesPanel.articleTitle')}</span>
            <input value={naming.title} onChange={(e) => setNaming({ ...naming, title: e.target.value })} onKeyDown={(e) => (e.stopPropagation(), e.key === 'Escape' && setNaming(null))} maxLength={500} placeholder={t('viewer.articlesPanel.articleCount', { count: articles.length + 1 })} className={clsx(inputCls, 'h-7 py-0 text-xs')} autoFocus />
          </label>
          <div className="flex justify-end gap-1">
            <button type="button" className="rounded px-2 py-1 hover:bg-neutral-200 dark:hover:bg-neutral-800" onClick={() => setNaming(null)}>
              {t('common.cancel')}
            </button>
            <button type="submit" className="inline-flex items-center gap-1 rounded bg-brand-600 px-2 py-1 font-medium text-white hover:bg-brand-700">
              <SquareDashed size={12} /> {t('viewer.articlesPanel.drawBoxes')}
            </button>
          </div>
        </form>
      )}

      {drawing && st.draft && (
        <div role="status" className="space-y-2 border-b border-sky-200 bg-sky-50 px-3 py-2 text-[11px] text-sky-900 dark:border-sky-900/60 dark:bg-sky-950/40 dark:text-sky-200">
          <p>
            <span className="font-semibold">{st.draft.title || t('viewer.articlesPanel.newArticle')}</span>{t('viewer.articlesPanel.dragABoxAroundEach', { length: st.draft.beads.length })}{st.draft.beads.length === 1 ? '' : 'es'} {t('viewer.articlesPanel.soFar')}
            {st.draft.beads.length > 0 && t('viewer.articlesPanel.lastOnPagePage', { page: st.draft.beads[st.draft.beads.length - 1].page })}.
          </p>
          <div className="flex flex-wrap gap-1">
            <button type="button" className={smallBtn} disabled={!st.draft.beads.length} onClick={st.undoBead}>
              <Undo2 size={12} /> {t('viewer.articlesPanel.undoBox')}
            </button>
            <button type="button" className={smallBtn} onClick={st.cancelDraw}>
              <X size={12} /> {t('common.cancel')}
            </button>
            <button type="button" className={clsx(smallBtn, 'border-brand-600 bg-brand-600 text-white hover:bg-brand-700 dark:border-brand-600 dark:bg-brand-600')} disabled={!st.draft.beads.length} onClick={() => void st.finishDraw()}>
              <Check size={12} /> {st.draft.index == null ? t('viewer.articlesPanel.saveArticle') : t('viewer.articlesPanel.saveBoxes')}
            </button>
          </div>
        </div>
      )}

      {st.mode === 'read' && st.reading && (
        <div role="status" aria-live="polite" className="flex items-center gap-2 border-b border-brand-200 bg-brand-50 px-3 py-1.5 text-[11px] text-brand-900 dark:border-brand-900/60 dark:bg-brand-950/40 dark:text-brand-100">
          <BookOpenText size={13} className="shrink-0" />
          <span className="min-w-0 flex-1 truncate">
            {articles[st.reading.article]?.title || t('common.article')}{t('viewer.articlesPanel.boxCountOfLengthEnter', { count: st.reading.bead + 1, length: articles[st.reading.article]?.beads.length ?? 0 })}
          </span>
          <button type="button" className={clsx(iconBtn, 'size-6')} aria-label={t('viewer.articlesPanel.previousBox')} onClick={() => st.step(-1)}>
            <Undo2 size={12} />
          </button>
          <button type="button" className={clsx(iconBtn, 'size-6')} aria-label={t('viewer.articlesPanel.nextBox')} onClick={() => st.step(1)}>
            <Redo2 size={12} />
          </button>
          <button type="button" className={clsx(iconBtn, 'size-6')} aria-label={t('viewer.articlesPanel.stopReading')} onClick={st.stopRead}>
            <X size={12} />
          </button>
        </div>
      )}

      {st.error ? (
        <PanelError text={t('viewer.articlesPanel.couldNotLoadArticlesError', { error: st.error })} onRetry={() => fileId && void st.load(fileId, password, true)} />
      ) : !st.articles ? (
        <PanelLoading />
      ) : !articles.length ? (
        !drawing && (
          <PanelEmpty icon={<Newspaper size={18} />} text={t('viewer.articlesPanel.noArticlesYetAnArticle')}>
            <button type="button" className={smallBtn} onClick={() => setNaming({ index: null, title: '' })}>
              <Plus size={13} /> {t('viewer.articlesPanel.newArticle')}
            </button>
          </PanelEmpty>
        )
      ) : (
        <ul className="py-1">
          {articles.map((a, i) => {
            const pages = Array.from(new Set(a.beads.map((b) => b.page)))
            const active = st.reading?.article === i
            return (
              <li key={i} className={clsx('group flex items-center gap-1 px-2 hover:bg-neutral-50 dark:hover:bg-neutral-900', active && 'bg-brand-50/70 dark:bg-brand-950/30')}>
                <Newspaper size={14} className="ms-1 shrink-0 text-neutral-400" aria-hidden />
                <div className="min-w-0 flex-1 py-1.5">
                  {renaming === i ? (
                    <InlineEdit
                      value={a.title}
                      label={t('viewer.articlesPanel.renameArticle')}
                      onSave={(v) => {
                        setRenaming(null)
                        if (v.trim() !== a.title) void st.rename(i, v.trim())
                      }}
                      onCancel={() => setRenaming(null)}
                    />
                  ) : (
                    <button type="button" className="block w-full text-start" onClick={() => st.startRead(i)} onDoubleClick={() => setRenaming(i)} title={t('viewer.articlesPanel.readThisArticle')}>
                      <span className="block truncate text-xs font-medium">{a.title || t('viewer.articlesPanel.articleCount', { count: i + 1 })}</span>
                      <span className="block truncate text-[11px] text-neutral-500">
                        {t('viewer.articlesPanel.lengthBox', { length: a.beads.length })}{a.beads.length === 1 ? '' : 'es'} · p. {pages.slice(0, 8).join(', ')}
                        {pages.length > 8 ? '…' : ''}
                      </span>
                    </button>
                  )}
                </div>
                <button type="button" className={clsx(iconBtn, 'size-6')} aria-label={t('viewer.articlesPanel.readTitle', { title: a.title || t('viewer.articlesPanel.articleCount2', { count: i + 1 }) })} title={t('viewer.articlesPanel.read')} disabled={!a.beads.length} onClick={() => st.startRead(i)}>
                  <BookOpenText size={13} />
                </button>
                <PopoverButton label={t('viewer.articlesPanel.articleActions')} icon={<Ellipsis size={14} />} align="right" panelClassName="w-48 p-1.5">
                  {(close) => (
                    <div role="menu" className="flex flex-col">
                      <button type="button" role="menuitem" className={menuRow} onClick={() => (close(), setRenaming(i))}>
                        <Pencil size={14} /> {t('viewer.articlesPanel.rename')}
                      </button>
                      <button type="button" role="menuitem" className={menuRow} disabled={!!drawing} onClick={() => (close(), startDraw(i, a.title))}>
                        <SquareDashed size={14} /> {t('viewer.articlesPanel.redrawBoxes')}
                      </button>
                      <div className="my-1 h-px bg-neutral-100 dark:bg-neutral-800" />
                      <button type="button" role="menuitem" className={clsx(menuRow, 'text-red-600 dark:text-red-400')} onClick={() => (close(), void remove(i))}>
                        <Trash2 size={14} /> {t('common.delete')}
                      </button>
                    </div>
                  )}
                </PopoverButton>
              </li>
            )
          })}
        </ul>
      )}
      {confirmNode}
    </div>
  )
}
