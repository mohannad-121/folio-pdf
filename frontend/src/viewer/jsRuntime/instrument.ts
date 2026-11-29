/**
 * Debugger instrumentation: rewrite a script so each statement line starts with a
 * `__dbg("<key>", <line>);` hook. The sandbox pauses inside the hook when the line has a
 * breakpoint (or while stepping), so breakpoints work without any engine debugging API.
 *
 * The rewrite is conservative: a hook is only inserted at the start of a line that begins a new
 * statement inside a block (the previous code ends with `;`, `{` or `}` and the line does not
 * continue an expression or an if/else/do header). Strings, template literals, comments and
 * regular expressions are skipped by a small lexer. The worker checks that the result still
 * compiles and falls back to the original code (no breakpoints) if it does not.
 */

export interface Instrumented {
  code: string
  /** 1-based lines that received a hook (where a breakpoint can stop). */
  lines: number[]
}

const CONTINUATION = /^(?:[.)\]},?:+\-*/%&|^=<>!~]|else\b|catch\b|finally\b|case\b|default\b|in\b|instanceof\b|of\b)/
const BLOCK_WORDS = new Set(['else', 'try', 'finally', 'do'])
const REGEX_AFTER = new Set(['(', ',', '=', ':', '[', '!', '&', '|', '?', '{', '}', ';', '+', '-', '*', '%', '<', '>', '~', '^'])
const REGEX_AFTER_WORDS = new Set(['return', 'typeof', 'instanceof', 'in', 'of', 'new', 'delete', 'void', 'throw', 'case', 'do', 'else'])

export function instrument(code: string, key: string): Instrumented {
  const lines = code.split('\n')
  const out: string[] = []
  const hooked: number[] = []
  // Lexer state carried across lines.
  let mode: 'code' | 'block-comment' | 'template' = 'code'
  const stack: ('block' | 'object' | 'paren' | 'bracket' | 'tpl')[] = []
  let lastChar = '' // last significant character
  let lastWord = '' // last identifier / keyword
  const hookKey = JSON.stringify(key)

  for (let ln = 0; ln < lines.length; ln++) {
    const line = lines[ln]
    const trimmed = line.trimStart()
    const top = stack[stack.length - 1]
    const atStatement =
      mode === 'code' &&
      trimmed !== '' &&
      !trimmed.startsWith('//') &&
      !trimmed.startsWith('/*') &&
      (top === undefined || top === 'block') &&
      (lastChar === '' || lastChar === ';' || lastChar === '{' || lastChar === '}' || (lastChar === ':' && /^(case|default)$/.test(lastWord))) &&
      !CONTINUATION.test(trimmed) &&
      !(lastChar === '}' && /^while\b/.test(trimmed)) &&
      !/^function\b/.test(trimmed)
    if (atStatement) {
      const indent = line.slice(0, line.length - trimmed.length)
      out.push(`${indent}__dbg(${hookKey},${ln + 1});${trimmed}`)
      hooked.push(ln + 1)
    } else out.push(line)

    // Advance the lexer over this line.
    let i = 0
    while (i < line.length) {
      const c = line[i]
      if (mode === 'block-comment') {
        const end = line.indexOf('*/', i)
        if (end < 0) {
          i = line.length
          break
        }
        mode = 'code'
        i = end + 2
        continue
      }
      if (mode === 'template') {
        if (c === '\\') {
          i += 2
          continue
        }
        if (c === '`') {
          mode = 'code'
          lastChar = '`'
          i++
          continue
        }
        if (c === '$' && line[i + 1] === '{') {
          stack.push('tpl')
          mode = 'code'
          lastChar = '{'
          i += 2
          continue
        }
        i++
        continue
      }
      // code
      if (c === ' ' || c === '\t' || c === '\r') {
        i++
        continue
      }
      if (c === '/' && line[i + 1] === '/') break
      if (c === '/' && line[i + 1] === '*') {
        mode = 'block-comment'
        i += 2
        continue
      }
      if (c === '"' || c === "'") {
        let j = i + 1
        while (j < line.length && line[j] !== c) j += line[j] === '\\' ? 2 : 1
        i = j + 1
        lastChar = c
        lastWord = ''
        continue
      }
      if (c === '`') {
        mode = 'template'
        i++
        continue
      }
      if (c === '/' && (lastChar === '' || REGEX_AFTER.has(lastChar) || REGEX_AFTER_WORDS.has(lastWord))) {
        let j = i + 1
        let inClass = false
        while (j < line.length) {
          const d = line[j]
          if (d === '\\') {
            j += 2
            continue
          }
          if (d === '[') inClass = true
          else if (d === ']') inClass = false
          else if (d === '/' && !inClass) break
          j++
        }
        j++
        while (j < line.length && /[a-z]/i.test(line[j])) j++
        i = j
        lastChar = '/'
        lastWord = ''
        continue
      }
      if (/[A-Za-z_$]/.test(c)) {
        let j = i + 1
        while (j < line.length && /[\w$]/.test(line[j])) j++
        lastWord = line.slice(i, j)
        lastChar = lastWord[lastWord.length - 1]
        i = j
        continue
      }
      if (c === '{') {
        // A block after `)`, `=>`, a block keyword, another block boundary or at the start;
        // otherwise an object literal (or a destructuring pattern).
        const isBlock = lastChar === '' || lastChar === ')' || lastChar === ';' || lastChar === '{' || lastChar === '}' || BLOCK_WORDS.has(lastWord) || (lastChar === '>' && line.slice(0, i).trimEnd().endsWith('=>'))
        stack.push(isBlock && stack[stack.length - 1] !== 'paren' && stack[stack.length - 1] !== 'bracket' && stack[stack.length - 1] !== 'object' ? 'block' : isBlock && (lastChar === ')' || lastWord === 'else' || lastWord === 'try' || lastWord === 'finally' || lastWord === 'do' || lastChar === '>') ? 'block' : 'object')
        lastChar = '{'
        lastWord = ''
        i++
        continue
      }
      if (c === '}') {
        const was = stack.pop()
        if (was === 'tpl') {
          mode = 'template'
          i++
          continue
        }
        lastChar = '}'
        lastWord = ''
        i++
        continue
      }
      if (c === '(') stack.push('paren')
      else if (c === '[') stack.push('bracket')
      else if (c === ')' || c === ']') stack.pop()
      lastChar = c
      if (c !== ':') lastWord = ''
      i++
    }
  }
  return { code: out.join('\n'), lines: hooked }
}
