/**
 * Opening more documents into the tab strip: local files (picker / drop) and URLs. Each opened
 * file becomes a tab; the router URL (/view/<id>) follows the active tab.
 */
import { useCallback, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { runTool, uploadFiles, type FileOut } from '../../lib/api'
import { autoSaveFile, autoSaveFiles } from '../../lib/autoLibrary'
import { handleGatingError } from '../../lib/upgrade'
import { useRecentFiles } from '../../tools/store'
import { normaliseUrlInput, openFromUrl } from '../api'
import { useShell } from '../shell'
import { useViewer } from '../store'
import { useT } from '../../lib/i18n'
import { d } from '../../lib/drafts/store'

export function isPdfFile(f: { name: string; type: string }): boolean {
  return f.type === 'application/pdf' || /\.pdf$/i.test(f.name)
}

export function isPdfOut(f: FileOut): boolean {
  return f.content_type === 'application/pdf' || /\.pdf$/i.test(f.name)
}

export function useOpenDocuments() {
  const t = useT()
  const navigate = useNavigate()
  const [busy, setBusy] = useState(false)
  const [progress, setProgress] = useState(0)

  /** Upload local PDFs and open each in a tab (the last one becomes active). */
  const openFiles = useCallback(
    async (files: File[]): Promise<void> => {
      const pdfs = files.filter(isPdfFile)
      if (!pdfs.length) {
        if (files.length) useViewer.getState().notify('warning', 'Only PDF files can be opened in the viewer')
        return
      }
      setBusy(true)
      setProgress(0)
      try {
        const outs = await uploadFiles(pdfs, setProgress)
        // Also listed under Recent files on the home page and the tool pages.
        for (const o of outs) useRecentFiles.getState().add(o, 'upload')
        const shell = useShell.getState()
        outs.forEach((o, i) => shell.openTab(o.file_id, { title: o.name.replace(/\.pdf$/i, ''), activate: i === outs.length - 1 }))
        const last = outs[outs.length - 1]
        if (last) navigate(`/view/${last.file_id}`)
        // Signed in: keep the files in the Library; the tabs become those documents (Save = new version).
        void autoSaveFiles(outs, 'upload').then((docs) => docs.forEach((doc, i) => doc && useShell.getState().setTabLibrary(outs[i].file_id, doc.id, true)))
      } catch (e) {
        if (!handleGatingError(e)) useViewer.getState().notify('error', `Upload failed: ${(e as Error).message}`)
        throw e
      } finally {
        setBusy(false)
      }
    },
    [navigate],
  )

  /** Download a URL server-side and open it in a new tab. Throws with a readable message. */
  const openUrl = useCallback(
    async (raw: string): Promise<void> => {
      const url = normaliseUrlInput(raw)
      if (!url) throw new Error(t('viewer.hooks.useOpenDocuments.enterAnHttpOrHttps'))
      setBusy(true)
      try {
        const out = await openFromUrl(url)
        if (!isPdfOut(out)) throw new Error(t('viewer.hooks.useOpenDocuments.thatAddressIsNotA', { content_type: out.content_type || t('viewer.hooks.useOpenDocuments.unknownType') }))
        useRecentFiles.getState().add(out, 'upload')
        useShell.getState().openTab(out.file_id, { title: out.name.replace(/\.pdf$/i, '') })
        navigate(`/view/${out.file_id}`)
        void autoSaveFile(out, 'upload').then((doc) => doc && useShell.getState().setTabLibrary(out.file_id, doc.id, true))
      } catch (e) {
        if (handleGatingError(e)) throw new Error(t('viewer.hooks.useOpenDocuments.openingFromAUrlNeeds'), { cause: e })
        throw e
      } finally {
        setBusy(false)
      }
    },
    [navigate, t],
  )

  /** Upload local PDFs, merge them in the given order and open the combined PDF in a tab. */
  const combineFiles = useCallback(
    async (files: File[]): Promise<void> => {
      const pdfs = files.filter(isPdfFile)
      if (pdfs.length < 2) return openFiles(files)
      setBusy(true)
      setProgress(0)
      const notify = useViewer.getState().notify
      notify('info', d('combine.working', 'Combining {n} PDFs…', { n: pdfs.length }))
      try {
        const outs = await uploadFiles(pdfs, setProgress)
        const r = await runTool('/api/organize/merge', { file_ids: outs.map((o) => o.file_id) })
        const out = r.outputs[0]
        if (!out) throw new Error('The merge returned no file')
        useRecentFiles.getState().add(out, 'upload')
        useShell.getState().openTab(out.file_id, { title: d('combine.title', 'Combined PDF') })
        navigate(`/view/${out.file_id}`)
        useViewer.getState().notify('success', d('combine.done', 'Combined {n} PDFs into one', { n: pdfs.length }))
        void autoSaveFile({ file_id: out.file_id, name: out.name || 'Combined PDF.pdf' }, 'tool:merge').then((doc) => doc && useShell.getState().setTabLibrary(out.file_id, doc.id, true))
      } catch (e) {
        if (!handleGatingError(e)) useViewer.getState().notify('error', `${d('combine.failed', 'Could not combine the files')}: ${(e as Error).message}`)
        throw e
      } finally {
        setBusy(false)
      }
    },
    [navigate, openFiles],
  )

  return { openFiles, combineFiles, openUrl, busy, progress }
}
