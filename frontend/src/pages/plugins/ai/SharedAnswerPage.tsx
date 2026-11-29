/**
 * Public page for a shared AI answer (/ai/shared/:token), rendered without the main layout: the
 * question, the answer and the quoted passages it cites. The document itself is never shown.
 * Expired or revoked links answer 410 and show a clear notice.
 */
import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { Clock, Copy, Quote, Sparkles } from 'lucide-react'
import { Button, Card, Skeleton, toast } from '../../../components/ui'
import { citationWhere, getSharedAnswer, type SharedAnswer } from './aiClient'
import { Markdown } from './ui'
import { translate, useT } from '../../../lib/i18n'

export default function SharedAnswerPage() {
  const t = useT()
  const { token = '' } = useParams()
  const [data, setData] = useState<SharedAnswer | null>(null)
  const [error, setError] = useState<{ status: number | null; message: string } | null>(null)

  useEffect(() => {
    let live = true
    getSharedAnswer(token)
      .then((d) => live && setData(d))
      .catch((e: unknown) => {
        if (!live) return
        const status = (e as { status?: number }).status ?? null
        setError({ status, message: e instanceof Error ? e.message : String(e) })
      })
    return () => {
      live = false
    }
  }, [token])

  useEffect(() => {
    document.title = data ? translate('ai.sharedAnswerPage.sliceFolioAi', { slice: data.question.slice(0, 60) || translate('ai.sharedAnswerPage.sharedAnswer') }) : translate('ai.sharedAnswerPage.sharedAnswerFolioAi')
  }, [data])

  const copy = async () => {
    if (!data) return
    try {
      await navigator.clipboard.writeText(data.markdown)
      toast.success(t('ai.sharedAnswerPage.copiedAsMarkdown'))
    } catch {
      toast.error(t('common.copyFailed'))
    }
  }

  return (
    <main className="min-h-dvh bg-canvas px-4 py-10 text-fg">
      <div className="mx-auto w-full max-w-2xl space-y-4">
        <header className="flex items-center gap-3">
          <span className="grid size-10 place-items-center rounded-xl bg-brand-600 text-white">
            <Sparkles size={18} aria-hidden="true" />
          </span>
          <div className="min-w-0 flex-1">
            <p className="text-xs text-muted">{t('ai.sharedAnswerPage.folioPdfAiAssistant')}</p>
            <h1 className="text-lg font-semibold">{t('ai.sharedAnswerPage.sharedAnswer')}</h1>
          </div>
          {data && (
            <Button size="sm" variant="secondary" leftIcon={<Copy />} onClick={() => void copy()}>
              {t('common.copy')}
            </Button>
          )}
        </header>

        {!data && !error && (
          <Card>
            <div className="space-y-3" aria-busy="true" aria-label={t('ai.sharedAnswerPage.loadingTheSharedAnswer')}>
              <Skeleton className="h-6 w-2/3 rounded-lg" />
              <Skeleton className="h-28 rounded-xl" />
            </div>
          </Card>
        )}

        {error && (
          <Card>
            <div className="space-y-2 text-sm" role="alert">
              <p className="font-semibold">{error.status === 410 ? t('ai.sharedAnswerPage.thisLinkHasExpired') : error.status === 404 ? t('ai.sharedAnswerPage.linkNotFound') : t('ai.sharedAnswerPage.couldNotLoadThisAnswer')}</p>
              <p className="text-muted">
                {error.status === 410
                  ? t('ai.sharedAnswerPage.thePersonWhoSharedThis')
                  : error.status === 404
                    ? t('ai.sharedAnswerPage.checkThatYouCopiedThe')
                    : error.message}
              </p>
            </div>
          </Card>
        )}

        {data && (
          <Card>
            <article className="space-y-4">
              {data.question && (
                <div className="rounded-2xl rounded-ee-sm bg-brand-600 px-4 py-3 text-sm text-white">
                  <p className="text-xs font-medium text-white/80">{t('ai.sharedAnswerPage.question')}</p>
                  <p className="whitespace-pre-wrap">{data.question}</p>
                </div>
              )}
              <Markdown text={data.answer.replace(/\[\[c:[\d,]+\]\]/g, '')} className="text-sm" />
              {data.citations.length > 0 && (
                <section aria-label={t('ai.sharedAnswerPage.sources')} className="space-y-2 border-t border-border pt-3">
                  <h2 className="text-xs font-semibold uppercase tracking-wide text-muted">{t('ai.sharedAnswerPage.sources')}</h2>
                  <ol className="space-y-2">
                    {data.citations.map((c) => (
                      <li key={c.index} className="flex items-start gap-2 text-sm">
                        <Quote size={13} className="mt-1 shrink-0 text-muted" aria-hidden="true" />
                        <span className="min-w-0">
                          <span className="font-medium">
                            {c.index}. {c.document} · {citationWhere(c)}
                          </span>
                          {c.cited_text && <span className="block text-muted">“{c.cited_text}”</span>}
                        </span>
                      </li>
                    ))}
                  </ol>
                </section>
              )}
              <footer className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-border pt-3 text-xs text-muted">
                {data.shared_by && <span>{t('ai.sharedAnswerPage.sharedBySharedBy', { shared_by: data.shared_by })}</span>}
                {data.documents.length > 0 && <span>{t('ai.sharedAnswerPage.aboutDocuments', { documents: data.documents.join(', ') })}</span>}
                {data.expires_at && (
                  <span className="inline-flex items-center gap-1">
                    <Clock size={12} aria-hidden="true" /> {t('ai.sharedAnswerPage.availableUntilLocaledatestring', { localeDateString: new Date(data.expires_at).toLocaleDateString() })}
                  </span>
                )}
              </footer>
            </article>
          </Card>
        )}

        <p className="text-center text-xs text-muted">
          {t('ai.sharedAnswerPage.aiAnswersCanBeWrong')} <Link to="/" className="text-brand-700 underline dark:text-brand-300">AM PDF Editor</Link>
        </p>
      </div>
    </main>
  )
}
