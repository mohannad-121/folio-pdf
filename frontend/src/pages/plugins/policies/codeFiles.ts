/** Parse and serialise redaction code lists (AM PDF Editor JSON export, CSV, or "code | description" lines). */
import type { Code } from './policiesApi'
import { translate } from '../../../lib/i18n'

export const MAX_CODES = 500
export const MAX_CODE_LEN = 64
export const MAX_DESC_LEN = 500

/** Minimal RFC 4180 CSV reader (quoted fields, doubled quotes, CRLF). */
export function parseCsv(text: string): string[][] {
  const rows: string[][] = []
  let row: string[] = []
  let field = ''
  let quoted = false
  for (let i = 0; i < text.length; i++) {
    const c = text[i]
    if (quoted) {
      if (c === '"') {
        if (text[i + 1] === '"') {
          field += '"'
          i++
        } else quoted = false
      } else field += c
    } else if (c === '"' && field === '') quoted = true
    else if (c === ',' || c === ';' || c === '\t') {
      row.push(field)
      field = ''
    } else if (c === '\n' || c === '\r') {
      if (c === '\r' && text[i + 1] === '\n') i++
      row.push(field)
      rows.push(row)
      row = []
      field = ''
    } else field += c
  }
  if (field !== '' || row.length) {
    row.push(field)
    rows.push(row)
  }
  return rows.filter((r) => r.some((x) => x.trim()))
}

export interface ParsedCodes {
  name?: string
  description?: string
  codes: Code[]
}

/** Accept an AM PDF Editor JSON export ({codes: [...]}), a bare JSON array, or CSV with an optional header. */
export function parseCodeFile(text: string): ParsedCodes {
  const src = text.replace(/^﻿/, '')
  const trimmed = src.trim()
  if (trimmed.startsWith('{') || trimmed.startsWith('[')) {
    const data = JSON.parse(trimmed) as unknown
    const list = Array.isArray(data) ? data : data && typeof data === 'object' && Array.isArray((data as { codes?: unknown }).codes) ? (data as { codes: unknown[] }).codes : null
    if (!list) throw new Error(translate('policies.codeFiles.theJsonFileHasNo'))
    const obj = (Array.isArray(data) ? {} : data) as { name?: unknown; description?: unknown }
    return {
      name: typeof obj.name === 'string' ? obj.name : undefined,
      description: typeof obj.description === 'string' ? obj.description : undefined,
      codes: list.map((x) => (typeof x === 'string' ? { code: x, description: '' } : { code: String((x as Code)?.code ?? ''), description: String((x as Code)?.description ?? '') })),
    }
  }
  let rows = parseCsv(src)
  if (rows.length && rows[0][0]?.trim().toLowerCase() === 'code') rows = rows.slice(1)
  return { codes: rows.map((r) => ({ code: r[0] ?? '', description: r.slice(1).join(', ') })) }
}

/** Parse pasted "code | description" lines (also tab or " - " separated). */
export function parseLines(text: string): Code[] {
  return text
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean)
    .map((line) => {
      for (const sep of ['|', '\t', ' - ', ';']) {
        const i = line.indexOf(sep)
        if (i > 0) return { code: line.slice(0, i).trim(), description: line.slice(i + sep.length).trim() }
      }
      return { code: line, description: '' }
    })
}

/** Problems with a code list, keyed by row index (empty object = valid). */
export function validateCodes(codes: Code[]): { rows: Record<number, string>; general: string | null } {
  const rows: Record<number, string> = {}
  const seen = new Map<string, number>()
  codes.forEach((c, i) => {
    const code = c.code.trim()
    if (!code) rows[i] = 'Enter a code'
    else if (code.length > MAX_CODE_LEN) rows[i] = `At most ${MAX_CODE_LEN} characters`
    else if ([...code].some((ch) => ch.charCodeAt(0) < 32)) rows[i] = 'Use a single-line label'
    else if (c.description.length > MAX_DESC_LEN) rows[i] = `Description is longer than ${MAX_DESC_LEN} characters`
    else if (seen.has(code.toLowerCase())) rows[i] = `Duplicate of row ${(seen.get(code.toLowerCase()) ?? 0) + 1}`
    if (code) seen.set(code.toLowerCase(), seen.get(code.toLowerCase()) ?? i)
  })
  const general = !codes.length ? 'Add at least one code.' : codes.length > MAX_CODES ? `A code set can hold at most ${MAX_CODES} codes.` : null
  return { rows, general }
}

const csvCell = (s: string) => (/[",\n\r;]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s)

export function toCsv(codes: Code[]): string {
  return ['code,description', ...codes.map((c) => `${csvCell(c.code)},${csvCell(c.description)}`)].join('\r\n') + '\r\n'
}

/** Download text generated in the browser. */
export function downloadText(text: string, name: string, type: string) {
  const url = URL.createObjectURL(new Blob(['﻿', text], { type }))
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export const slug = (s: string) => s.replace(/[^A-Za-z0-9]+/g, '-').replace(/^-+|-+$/g, '').toLowerCase() || 'codes'
