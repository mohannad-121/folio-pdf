/**
 * CodeMirror 6 editor for Acrobat JavaScript: JavaScript highlighting, the server linter
 * (POST /api/scripting/lint) as gutter diagnostics, light / dark themes that follow the app, and
 * an imperative handle to insert snippets at the cursor.
 */
import { javascript } from '@codemirror/lang-javascript'
import { linter, lintGutter, type Diagnostic } from '@codemirror/lint'
import { Compartment, EditorState } from '@codemirror/state'
import { oneDark } from '@codemirror/theme-one-dark'
import { EditorView, keymap } from '@codemirror/view'
import { basicSetup } from 'codemirror'
import { forwardRef, useEffect, useImperativeHandle, useRef } from 'react'
import { lint, type LintProblem } from './scriptingApi'

export interface CodeEditorHandle {
  insert: (text: string) => void
  focus: () => void
}

interface Props {
  value: string
  onChange: (v: string) => void
  /** Lint against this document's field names. */
  fileId: string | null
  onSave?: () => void
  onLint?: (problems: LintProblem[]) => void
  readOnly?: boolean
  label: string
}

function isDark(): boolean {
  return document.documentElement.getAttribute('data-theme') === 'dark' || document.documentElement.classList.contains('dark')
}

const baseTheme = EditorView.theme({
  '&': { fontSize: '13px', height: '100%' },
  '.cm-scroller': { fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace' },
  '.cm-content': { minHeight: '240px' },
  '&.cm-focused': { outline: 'none' },
})

const lightTheme = EditorView.theme({ '&': { backgroundColor: 'transparent' }, '.cm-gutters': { backgroundColor: 'transparent', borderRight: '1px solid rgb(0 0 0 / 0.08)' } })

const CodeEditor = forwardRef<CodeEditorHandle, Props>(function CodeEditor({ value, onChange, fileId, onSave, onLint, readOnly, label }, ref) {
  const host = useRef<HTMLDivElement>(null)
  const view = useRef<EditorView | null>(null)
  const cb = useRef({ onChange, onSave, onLint, fileId })
  const theme = useRef(new Compartment())
  const ro = useRef(new Compartment())

  useEffect(() => {
    cb.current = { onChange, onSave, onLint, fileId }
  })

  useImperativeHandle(ref, () => ({
    insert: (text: string) => {
      const v = view.current
      if (!v) return
      const { from, to } = v.state.selection.main
      v.dispatch({ changes: { from, to, insert: text }, selection: { anchor: from + text.length } })
      v.focus()
    },
    focus: () => view.current?.focus(),
  }))

  useEffect(() => {
    if (!host.current) return
    const jsLinter = linter(
      async (v) => {
        const code = v.state.doc.toString()
        if (!code.trim()) {
          cb.current.onLint?.([])
          return []
        }
        let problems: LintProblem[]
        try {
          problems = await lint(code, cb.current.fileId)
        } catch {
          return []
        }
        cb.current.onLint?.(problems)
        const doc = v.state.doc
        return problems.map((p): Diagnostic => {
          const line = doc.line(Math.min(Math.max(1, p.line), doc.lines))
          const from = Math.min(line.to, line.from + Math.max(0, (p.col ?? 1) - 1))
          return { from, to: Math.min(line.to, Math.max(from + 1, from)), severity: p.severity === 'error' ? 'error' : p.severity === 'warning' ? 'warning' : 'info', message: p.message }
        })
      },
      { delay: 600 },
    )
    const v = new EditorView({
      parent: host.current,
      state: EditorState.create({
        doc: value,
        extensions: [
          basicSetup,
          javascript(),
          lintGutter(),
          jsLinter,
          baseTheme,
          theme.current.of(isDark() ? oneDark : lightTheme),
          ro.current.of(EditorState.readOnly.of(!!readOnly)),
          keymap.of([
            {
              key: 'Mod-s',
              preventDefault: true,
              run: () => {
                cb.current.onSave?.()
                return true
              },
            },
          ]),
          EditorView.updateListener.of((u) => {
            if (u.docChanged) cb.current.onChange(u.state.doc.toString())
          }),
          EditorView.contentAttributes.of({ 'aria-label': label }),
        ],
      }),
    })
    view.current = v
    const obs = new MutationObserver(() => v.dispatch({ effects: theme.current.reconfigure(isDark() ? oneDark : lightTheme) }))
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'class'] })
    return () => {
      obs.disconnect()
      v.destroy()
      view.current = null
    }
    // The editor is created once; value / readOnly changes are pushed below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    const v = view.current
    if (v && v.state.doc.toString() !== value) v.dispatch({ changes: { from: 0, to: v.state.doc.length, insert: value } })
  }, [value])

  useEffect(() => {
    view.current?.dispatch({ effects: ro.current.reconfigure(EditorState.readOnly.of(!!readOnly)) })
  }, [readOnly])

  return <div ref={host} className="h-full min-h-[260px] overflow-hidden rounded-xl border border-border bg-surface" />
})

export default CodeEditor
