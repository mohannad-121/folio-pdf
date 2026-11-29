/**
 * /developers - API & SDK documentation generated from the live server:
 * authentication, a quickstart (upload -> tool -> poll job -> download), an endpoint explorer
 * built from /openapi.json with ready-to-copy snippets (curl, Python httpx, browser fetch, Node),
 * job webhooks, the embeddable viewer, and rate limits from /api/plans.
 */
import { useEffect, useId, useMemo, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import clsx from 'clsx'
import { BookOpen, Check, ChevronRight, Code2, Copy, Download, FileCode2, KeyRound, Search, ShieldCheck, Webhook } from 'lucide-react'
import { API_BASE, getJson } from '../lib/api'
import { useAuth } from '../lib/auth'
import { formatMb, usePlans } from '../lib/plans'
import { Badge, Button, Segmented, Skeleton, toast } from '../components/ui'

// ---------------------------------------------------------------------------
// OpenAPI types (the subset we read)
// ---------------------------------------------------------------------------

interface Schema {
  $ref?: string
  type?: string | string[]
  title?: string
  description?: string
  format?: string
  default?: unknown
  enum?: unknown[]
  const?: unknown
  items?: Schema
  properties?: Record<string, Schema>
  required?: string[]
  anyOf?: Schema[]
  oneOf?: Schema[]
  allOf?: Schema[]
  additionalProperties?: boolean | Schema
  minimum?: number
  maximum?: number
}

interface Parameter {
  name: string
  in: 'path' | 'query' | 'header' | 'cookie'
  required?: boolean
  description?: string
  schema?: Schema
}

interface Operation {
  tags?: string[]
  summary?: string
  description?: string
  operationId?: string
  parameters?: Parameter[]
  requestBody?: { required?: boolean; content?: Record<string, { schema?: Schema }> }
  responses?: Record<string, { description?: string; content?: Record<string, { schema?: Schema }> }>
}

interface OpenApi {
  info?: { title?: string; version?: string }
  paths: Record<string, Partial<Record<Method, Operation>>>
  components?: { schemas?: Record<string, Schema> }
}

type Method = 'get' | 'post' | 'put' | 'patch' | 'delete'
const METHODS: Method[] = ['get', 'post', 'put', 'patch', 'delete']

interface Endpoint {
  key: string
  method: Method
  path: string
  tag: string
  op: Operation
}

interface DeveloperInfo {
  webhooks: {
    signature_header: string
    events: string[]
    headers: string[]
    retries: number
    backoff_seconds: number[]
    timeout_seconds: number
    server_secret_configured: boolean
  }
  file_ttl_seconds: number
  accounts_enabled: boolean
  billing_enabled: boolean
  api_key_plan: string | null
}

type Lang = 'curl' | 'python' | 'js' | 'node'
const LANGS: { value: Lang; label: string }[] = [
  { value: 'curl', label: 'curl' },
  { value: 'python', label: 'Python' },
  { value: 'js', label: 'JavaScript' },
  { value: 'node', label: 'Node' },
]
const LANG_KEY = 'folio.dev.lang'

function loadLang(): Lang {
  try {
    const v = localStorage.getItem(LANG_KEY)
    return v === 'curl' || v === 'python' || v === 'js' || v === 'node' ? v : 'curl'
  } catch {
    return 'curl'
  }
}

function saveLang(l: Lang) {
  try {
    localStorage.setItem(LANG_KEY, l)
  } catch {
    /* not remembered */
  }
}

// ---------------------------------------------------------------------------
// Schema helpers
// ---------------------------------------------------------------------------

function refName(ref: string): string {
  return ref.split('/').pop() ?? ref
}

function resolve(spec: OpenApi, s: Schema | undefined, depth = 0): Schema {
  if (!s) return {}
  if (s.$ref && depth < 20) return resolve(spec, spec.components?.schemas?.[refName(s.$ref)], depth + 1)
  if (s.allOf?.length === 1) return resolve(spec, s.allOf[0], depth + 1)
  return s
}

/** The non-null branch of `X | None` (anyOf [X, null]). */
function unwrapNullable(spec: OpenApi, s: Schema): { schema: Schema; nullable: boolean } {
  const branches = s.anyOf ?? s.oneOf
  if (branches) {
    const nonNull = branches.filter((b) => b.type !== 'null')
    if (nonNull.length === 1) return { schema: resolve(spec, nonNull[0]), nullable: nonNull.length < branches.length }
  }
  return { schema: resolve(spec, s), nullable: false }
}

function typeLabel(raw: Schema): string {
  const branches = raw.anyOf ?? raw.oneOf
  if (branches) {
    return branches
      .map((b) => (b.type === 'null' ? 'null' : typeLabel(b)))
      .filter((v, i, a) => a.indexOf(v) === i)
      .join(' | ')
  }
  if (raw.$ref) return refName(raw.$ref)
  if (raw.enum) return raw.enum.map((e) => JSON.stringify(e)).join(' | ')
  if (raw.const !== undefined) return JSON.stringify(raw.const)
  const t = Array.isArray(raw.type) ? raw.type.join(' | ') : raw.type
  if (t === 'array') return `${raw.items ? typeLabel(raw.items) : 'any'}[]`
  if (t === 'string' && raw.format === 'binary') return 'file'
  return t ?? 'object'
}

const PLACEHOLDERS: Record<string, unknown> = {
  file_id: 'FILE_ID',
  file_ids: ['FILE_ID_1', 'FILE_ID_2'],
  job_id: 'JOB_ID',
  password: null,
  callback_url: 'https://example.com/folio-webhook',
}

function exampleFor(spec: OpenApi, raw: Schema | undefined, name = '', depth = 0): unknown {
  if (name in PLACEHOLDERS) return PLACEHOLDERS[name]
  if (!raw || depth > 5) return null
  const { schema: s, nullable } = unwrapNullable(spec, raw)
  if (raw.default !== undefined) return raw.default
  if (s.default !== undefined) return s.default
  if (s.enum?.length) return s.enum[0]
  if (s.const !== undefined) return s.const
  if (nullable && depth > 0) return null
  const t = Array.isArray(s.type) ? s.type.find((x) => x !== 'null') : s.type
  if (t === 'string') return s.format === 'binary' ? '@file.pdf' : name.includes('page') ? '1-3' : s.format === 'uri' || name.includes('url') ? 'https://example.com/file.pdf' : 'string'
  if (t === 'integer') return typeof s.minimum === 'number' ? s.minimum : 1
  if (t === 'number') return typeof s.minimum === 'number' ? s.minimum : 1
  if (t === 'boolean') return false
  if (t === 'array') return s.items ? [exampleFor(spec, s.items, name.replace(/s$/, ''), depth + 1)] : []
  if (s.properties) {
    const req = new Set(s.required ?? [])
    const out: Record<string, unknown> = {}
    for (const [k, v] of Object.entries(s.properties)) {
      if (req.has(k) || k === 'file_id' || k === 'file_ids') out[k] = exampleFor(spec, v, k, depth + 1)
    }
    return out
  }
  return {}
}

function responseSchemaName(op: Operation): string | null {
  const ok = op.responses?.['200'] ?? op.responses?.['201']
  const s = ok?.content?.['application/json']?.schema
  if (!s) return null
  if (s.$ref) return refName(s.$ref)
  if (s.type === 'array' && s.items?.$ref) return `${refName(s.items.$ref)}[]`
  return typeof s.type === 'string' ? s.type : null
}

// ---------------------------------------------------------------------------
// Snippets
// ---------------------------------------------------------------------------

interface CallSpec {
  method: Method
  path: string // with placeholders filled
  query: Record<string, string>
  json?: unknown
  multipart?: { field: string; file: string }[]
  returnsJob: boolean
}

function buildCall(spec: OpenApi, ep: Endpoint): CallSpec {
  let path = ep.path
  const query: Record<string, string> = {}
  for (const p of ep.op.parameters ?? []) {
    if (p.in === 'path') path = path.replace(`{${p.name}}`, p.name.toUpperCase())
    else if (p.in === 'query' && p.required) query[p.name] = String(exampleFor(spec, p.schema, p.name) ?? '')
  }
  const content = ep.op.requestBody?.content ?? {}
  let json: unknown
  let multipart: CallSpec['multipart']
  if (content['application/json']) json = exampleFor(spec, content['application/json'].schema)
  else if (content['multipart/form-data']) {
    const s = resolve(spec, content['multipart/form-data'].schema)
    multipart = Object.entries(s.properties ?? {})
      .filter(([, v]) => {
        const r = unwrapNullable(spec, v).schema
        return r.format === 'binary' || r.items?.format === 'binary' || typeLabel(v).includes('file')
      })
      .map(([k]) => ({ field: k, file: 'document.pdf' }))
    if (!multipart.length) multipart = [{ field: 'file', file: 'document.pdf' }]
  }
  return { method: ep.method, path, query, json, multipart, returnsJob: responseSchemaName(ep.op) === 'JobOut' }
}

const qs = (q: Record<string, string>) => {
  const s = new URLSearchParams(q).toString()
  return s ? `?${s}` : ''
}

function pyLiteral(v: unknown, indent = 0): string {
  const pad = '    '.repeat(indent)
  if (v === null || v === undefined) return 'None'
  if (v === true) return 'True'
  if (v === false) return 'False'
  if (typeof v === 'number') return String(v)
  if (typeof v === 'string') return JSON.stringify(v)
  if (Array.isArray(v)) return `[${v.map((x) => pyLiteral(x, indent)).join(', ')}]`
  const entries = Object.entries(v as Record<string, unknown>)
  if (!entries.length) return '{}'
  return `{\n${entries.map(([k, x]) => `${pad}    ${JSON.stringify(k)}: ${pyLiteral(x, indent + 1)},`).join('\n')}\n${pad}}`
}

function snippet(lang: Lang, base: string, c: CallSpec): string {
  const url = `${c.path}${qs(c.query)}`
  const M = c.method.toUpperCase()
  const json = c.json !== undefined ? JSON.stringify(c.json, null, 2) : undefined
  if (lang === 'curl') {
    const lines = [`curl -X ${M} "$FOLIO_URL${url}" \\`, `  -H "Authorization: Bearer $FOLIO_API_KEY"`]
    const more = (...extra: string[]) => {
      lines[lines.length - 1] += ' \\'
      lines.push(...extra)
    }
    if (json) more(`  -H "Content-Type: application/json" \\`, `  -d '${json.replace(/'/g, "'\\''")}'`)
    for (const m of c.multipart ?? []) more(`  -F "${m.field}=@${m.file}"`)
    const out = [`export FOLIO_URL=${base}`, 'export FOLIO_API_KEY=folio_...', '', ...lines]
    if (c.returnsJob) out.push('', '# The response is a job: poll it until state is "done" or "error"', 'curl -H "Authorization: Bearer $FOLIO_API_KEY" "$FOLIO_URL/api/jobs/JOB_ID"')
    return out.join('\n')
  }
  if (lang === 'python') {
    const out = ['import os', '', 'import httpx', '', 'client = httpx.Client(', `    base_url=os.environ.get("FOLIO_URL", "${base}"),`, '    headers={"Authorization": f"Bearer {os.environ[\'FOLIO_API_KEY\']}"},', '    timeout=120,', ')', '']
    const call = `client.${c.method}("${url}"`
    if (c.json !== undefined) out.push(`r = ${call}, json=${pyLiteral(c.json)})`)
    else if (c.multipart) out.push(`with open("${c.multipart[0].file}", "rb") as f:`, `    r = ${call}, files=[("${c.multipart[0].field}", f)])`)
    else out.push(`r = ${call})`)
    out.push('r.raise_for_status()', 'data = r.json()')
    if (c.returnsJob) {
      out.push('', '# Long-running tools answer with a job: poll until it finishes', 'import time', '', 'while data["state"] not in ("done", "error"):', '    time.sleep(1)', '    data = client.get(f"/api/jobs/{data[\'job_id\']}").json()', 'if data["state"] == "error":', '    raise RuntimeError(data["error"])', 'data = data["result"]')
    }
    out.push('print(data)')
    return out.join('\n')
  }
  const node = lang === 'node'
  const out: string[] = []
  if (node) out.push(`const BASE = process.env.FOLIO_URL ?? '${base}'`, `const headers = { Authorization: \`Bearer \${process.env.FOLIO_API_KEY}\` }`)
  else out.push(`const BASE = '${base}'`, `// In the browser, keep API keys on your server. Same-origin calls use the signed-in session.`, `const headers = { Authorization: \`Bearer \${FOLIO_API_KEY}\` }`)
  out.push('')
  if (c.multipart) {
    if (node) out.push(`import { openAsBlob } from 'node:fs'`, '', 'const form = new FormData()', `form.append('${c.multipart[0].field}', await openAsBlob('${c.multipart[0].file}'), '${c.multipart[0].file}')`)
    else out.push('const form = new FormData()', `form.append('${c.multipart[0].field}', fileInput.files[0]) // an <input type="file">`)
    out.push(`const res = await fetch(\`\${BASE}${url}\`, { method: '${M}', headers, body: form })`)
  } else if (json) {
    out.push(`const res = await fetch(\`\${BASE}${url}\`, {`, `  method: '${M}',`, `  headers: { ...headers, 'Content-Type': 'application/json' },`, `  body: JSON.stringify(${json.replace(/\n/g, '\n  ')}),`, '})')
  } else {
    out.push(`const res = await fetch(\`\${BASE}${url}\`, { method: '${M}', headers })`)
  }
  out.push('if (!res.ok) throw new Error(`HTTP ${res.status}: ${await res.text()}`)', `let data = ${M === 'DELETE' ? 'null' : 'await res.json()'}`)
  if (c.returnsJob) {
    out.push('', '// Long-running tools answer with a job: poll until it finishes', "while (data.state !== 'done' && data.state !== 'error') {", '  await new Promise((r) => setTimeout(r, 1000))', '  data = await (await fetch(`${BASE}/api/jobs/${data.job_id}`, { headers })).json()', '}', "if (data.state === 'error') throw new Error(data.error)", 'data = data.result')
  }
  out.push('console.log(data)')
  return out.join('\n')
}

function quickstart(lang: Lang, base: string): string {
  if (lang === 'curl') {
    return [
      `export FOLIO_URL=${base}`,
      'export FOLIO_API_KEY=folio_...',
      'AUTH="Authorization: Bearer $FOLIO_API_KEY"',
      '',
      '# 1. Upload: returns [{file_id, name, size, ...}]',
      'FILE_ID=$(curl -s -H "$AUTH" -F "files=@report.pdf" "$FOLIO_URL/api/files" | jq -r ".[0].file_id")',
      '',
      '# 2. Run a tool. Long-running tools (compress, OCR, conversions) return a job',
      'JOB_ID=$(curl -s -H "$AUTH" -H "Content-Type: application/json" \\',
      '  -d "{\\"file_id\\": \\"$FILE_ID\\", \\"level\\": \\"medium\\"}" \\',
      '  "$FOLIO_URL/api/optimize/compress" | jq -r ".job_id")',
      '',
      '# 3. Poll the job until it is done',
      'until [ "$(curl -s -H "$AUTH" "$FOLIO_URL/api/jobs/$JOB_ID" | jq -r .state)" = "done" ]; do sleep 1; done',
      'OUT=$(curl -s -H "$AUTH" "$FOLIO_URL/api/jobs/$JOB_ID" | jq -r ".result.outputs[0].download_url")',
      '',
      '# 4. Download the result',
      'curl -s -H "$AUTH" -o report-small.pdf "$FOLIO_URL$OUT"',
    ].join('\n')
  }
  if (lang === 'python') {
    return [
      'import os',
      'import time',
      '',
      'import httpx',
      '',
      'client = httpx.Client(',
      `    base_url=os.environ.get("FOLIO_URL", "${base}"),`,
      '    headers={"Authorization": f"Bearer {os.environ[\'FOLIO_API_KEY\']}"},',
      '    timeout=120,',
      ')',
      '',
      '# 1. Upload',
      'with open("report.pdf", "rb") as f:',
      '    file = client.post("/api/files", files=[("files", f)]).raise_for_status().json()[0]',
      '',
      '# 2. Run a tool (returns a job for long-running tools)',
      'job = client.post("/api/optimize/compress", json={"file_id": file["file_id"], "level": "medium"}).raise_for_status().json()',
      '',
      '# 3. Poll the job',
      'while job["state"] not in ("done", "error"):',
      '    time.sleep(1)',
      '    job = client.get(f"/api/jobs/{job[\'job_id\']}").json()',
      'if job["state"] == "error":',
      '    raise RuntimeError(job["error"])',
      '',
      '# 4. Download the result',
      'out = job["result"]["outputs"][0]',
      'with open("report-small.pdf", "wb") as f:',
      '    f.write(client.get(out["download_url"]).raise_for_status().content)',
    ].join('\n')
  }
  const node = lang === 'node'
  return [
    ...(node ? [`import { openAsBlob } from 'node:fs'`, `import { writeFile } from 'node:fs/promises'`, '', `const BASE = process.env.FOLIO_URL ?? '${base}'`, 'const headers = { Authorization: `Bearer ${process.env.FOLIO_API_KEY}` }'] : [`const BASE = '${base}'`, '// Browser: same-origin calls are authenticated by the signed-in session; keep API keys server side.', 'const headers = {}']),
    'const call = async (path, init = {}) => {',
    '  const res = await fetch(`${BASE}${path}`, { ...init, headers: { ...headers, ...init.headers } })',
    '  if (!res.ok) throw new Error(`HTTP ${res.status}: ${await res.text()}`)',
    '  return res',
    '}',
    '',
    '// 1. Upload',
    'const form = new FormData()',
    node ? "form.append('files', await openAsBlob('report.pdf'), 'report.pdf')" : "form.append('files', fileInput.files[0]) // an <input type=\"file\">",
    "const [file] = await (await call('/api/files', { method: 'POST', body: form })).json()",
    '',
    '// 2. Run a tool (returns a job for long-running tools)',
    "let job = await (await call('/api/optimize/compress', {",
    "  method: 'POST',",
    "  headers: { 'Content-Type': 'application/json' },",
    "  body: JSON.stringify({ file_id: file.file_id, level: 'medium' }),",
    '})).json()',
    '',
    '// 3. Poll the job',
    "while (job.state !== 'done' && job.state !== 'error') {",
    '  await new Promise((r) => setTimeout(r, 1000))',
    '  job = await (await call(`/api/jobs/${job.job_id}`)).json()',
    '}',
    "if (job.state === 'error') throw new Error(job.error)",
    '',
    '// 4. Download the result',
    'const out = job.result.outputs[0]',
    'const blob = await (await call(out.download_url)).blob()',
    node ? "await writeFile('report-small.pdf', Buffer.from(await blob.arrayBuffer()))" : "Object.assign(document.createElement('a'), { href: URL.createObjectURL(blob), download: out.name }).click()",
  ].join('\n')
}

function webhookVerify(lang: Lang): string {
  if (lang === 'python') {
    return [
      'import hashlib',
      'import hmac',
      '',
      'def verify(body: bytes, signature: str, secret: str) -> bool:',
      '    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()',
      '    return hmac.compare_digest(expected, signature or "")',
      '',
      '# Flask:  verify(request.get_data(), request.headers["X-Folio-Signature"], SECRET)',
      '# FastAPI: verify(await request.body(), request.headers["x-folio-signature"], SECRET)',
    ].join('\n')
  }
  if (lang === 'curl') {
    return [
      '# Request a webhook on any job-returning endpoint by adding callback_url',
      'curl -X POST "$FOLIO_URL/api/optimize/compress" \\',
      '  -H "Authorization: Bearer $FOLIO_API_KEY" -H "Content-Type: application/json" \\',
      `  -d '{"file_id": "FILE_ID", "callback_url": "https://example.com/folio-webhook"}'`,
      '',
      '# Inspect delivery attempts',
      'curl -H "Authorization: Bearer $FOLIO_API_KEY" "$FOLIO_URL/api/jobs/JOB_ID/deliveries"',
    ].join('\n')
  }
  return [
    "import { createHmac, timingSafeEqual } from 'node:crypto'",
    '',
    'export function verify(rawBody, signature, secret) {',
    "  const expected = 'sha256=' + createHmac('sha256', secret).update(rawBody).digest('hex')",
    "  const a = Buffer.from(expected), b = Buffer.from(signature ?? '')",
    '  return a.length === b.length && timingSafeEqual(a, b)',
    '}',
    '',
    '// Express: app.post("/folio-webhook", express.raw({ type: "application/json" }), (req, res) => {',
    '//   if (!verify(req.body, req.get("X-Folio-Signature"), process.env.FOLIO_WEBHOOK_SECRET)) return res.sendStatus(401)',
    '//   const job = JSON.parse(req.body); console.log(job.job_id, job.state); res.sendStatus(204)',
    '// })',
  ].join('\n')
}

function pythonClient(base: string): string {
  return `"""Minimal Folio PDF API client.

Generated from ${base}/developers. Requires httpx (pip install httpx).

    from folio_client import Folio

    with Folio(api_key="folio_...") as folio:
        f = folio.upload("report.pdf")[0]
        result = folio.run("/api/optimize/compress", file_id=f["file_id"], level="medium")
        folio.download(result["outputs"][0], "report-small.pdf")
"""

from __future__ import annotations

import hashlib
import hmac
import os
import time
from pathlib import Path
from typing import Any

import httpx

DEFAULT_URL = "${base}"


class FolioError(RuntimeError):
    def __init__(self, status: int, detail: Any):
        self.status = status
        self.detail = detail
        message = detail.get("message", detail) if isinstance(detail, dict) else detail
        super().__init__(f"HTTP {status}: {message}")


class Folio:
    def __init__(self, base_url: str | None = None, api_key: str | None = None, timeout: float = 120.0):
        self.base_url = (base_url or os.environ.get("FOLIO_URL") or DEFAULT_URL).rstrip("/")
        key = api_key or os.environ.get("FOLIO_API_KEY")
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        self._http = httpx.Client(base_url=self.base_url, headers=headers, timeout=timeout)

    def __enter__(self) -> Folio:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    @staticmethod
    def _check(r: httpx.Response) -> httpx.Response:
        if r.is_success:
            return r
        try:
            detail = r.json().get("detail")
        except ValueError:
            detail = r.text
        raise FolioError(r.status_code, detail)

    # ---- files ----

    def upload(self, *paths: str | os.PathLike) -> list[dict]:
        """Upload one or more files; returns their FileOut records (file_id, name, size, ...)."""
        handles = [open(p, "rb") for p in paths]
        try:
            files = [("files", (Path(h.name).name, h)) for h in handles]
            return self._check(self._http.post("/api/files", files=files)).json()
        finally:
            for h in handles:
                h.close()

    def download(self, file: dict | str, dest: str | os.PathLike) -> Path:
        """Save a FileOut (or a file id) to dest."""
        url = file["download_url"] if isinstance(file, dict) else f"/api/files/{file}/download"
        dest = Path(dest)
        with self._http.stream("GET", url) as r:
            if not r.is_success:
                r.read()
                self._check(r)
            with dest.open("wb") as out:
                for chunk in r.iter_bytes():
                    out.write(chunk)
        return dest

    # ---- tools & jobs ----

    def run(self, endpoint: str, *, poll_interval: float = 1.0, timeout: float = 900.0, **payload: Any) -> dict:
        """POST a tool endpoint; waits for the job when the tool runs in the background.

        Returns the ToolResult: {"outputs": [FileOut, ...], "data": {...}, "warnings": [...]}.
        Pass callback_url="https://..." to also get a signed webhook when the job finishes.
        """
        body = self._check(self._http.post(endpoint, json=payload)).json()
        if isinstance(body, dict) and "job_id" in body and "state" in body:
            return self.wait(body["job_id"], poll_interval=poll_interval, timeout=timeout)
        return body

    def wait(self, job_id: str, *, poll_interval: float = 1.0, timeout: float = 900.0) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            job = self._check(self._http.get(f"/api/jobs/{job_id}")).json()
            if job["state"] == "done":
                return job["result"]
            if job["state"] == "error":
                raise FolioError(500, job.get("error") or "Job failed")
            if time.monotonic() > deadline:
                raise TimeoutError(f"Job {job_id} did not finish in {timeout:.0f}s")
            time.sleep(poll_interval)

    def deliveries(self, job_id: str) -> dict:
        """Webhook delivery attempts for a job submitted with callback_url."""
        return self._check(self._http.get(f"/api/jobs/{job_id}/deliveries")).json()

    # ---- webhooks ----

    @staticmethod
    def verify_webhook(body: bytes, signature: str | None, secret: str) -> bool:
        """Check the X-Folio-Signature header of a webhook request."""
        expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature or "")


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        sys.exit("usage: python folio_client.py input.pdf [output.pdf]")
    with Folio() as folio:
        uploaded = folio.upload(sys.argv[1])[0]
        result = folio.run("/api/optimize/compress", file_id=uploaded["file_id"], level="medium")
        saved = folio.download(result["outputs"][0], sys.argv[2] if len(sys.argv) > 2 else "compressed.pdf")
        print("Saved", saved)
`
}

function saveText(name: string, text: string, type = 'text/plain') {
  const url = URL.createObjectURL(new Blob([text], { type }))
  const a = Object.assign(document.createElement('a'), { href: url, download: name })
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 5000)
}

// ---------------------------------------------------------------------------
// UI pieces
// ---------------------------------------------------------------------------

function CodeBlock({ code, label, className }: { code: string; label: string; className?: string }) {
  const [copied, setCopied] = useState(false)
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(code)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1600)
    } catch {
      toast.error('Could not copy. Select the code and copy it manually.')
    }
  }
  return (
    <div className={clsx('group relative overflow-hidden rounded-xl border border-border bg-neutral-950 text-neutral-100 dark:bg-black/40', className)}>
      <button type="button" onClick={() => void copy()} aria-label={`Copy ${label}`} className="absolute top-2 right-2 inline-flex items-center gap-1 rounded-md bg-white/10 px-2 py-1 text-xs font-medium text-neutral-200 opacity-90 transition hover:bg-white/20 focus-visible:opacity-100">
        {copied ? <Check size={13} /> : <Copy size={13} />}
        {copied ? 'Copied' : 'Copy'}
      </button>
      <pre tabIndex={0} aria-label={label} className="max-h-[28rem] overflow-auto p-4 pr-20 font-mono text-[12.5px] leading-relaxed outline-none focus-visible:ring-2 focus-visible:ring-brand-500/50 focus-visible:ring-inset">
        <code>{code}</code>
      </pre>
    </div>
  )
}

function Section({ id, title, icon, children, lead }: { id: string; title: string; icon: ReactNode; lead?: ReactNode; children: ReactNode }) {
  return (
    <section id={id} aria-labelledby={`${id}-h`} className="scroll-mt-24">
      <div className="flex items-center gap-2.5">
        <span className="grid size-8 place-items-center rounded-lg bg-brand-50 text-brand-700 dark:bg-brand-500/15 dark:text-brand-300" aria-hidden>
          {icon}
        </span>
        <h2 id={`${id}-h`} className="text-title text-xl">
          {title}
        </h2>
      </div>
      {lead && <div className="mt-2 max-w-3xl text-sm text-muted">{lead}</div>}
      <div className="mt-4 space-y-4">{children}</div>
    </section>
  )
}

function LangTabs({ lang, setLang, only }: { lang: Lang; setLang: (l: Lang) => void; only?: Lang[] }) {
  const opts = only ? LANGS.filter((l) => only.includes(l.value)) : LANGS
  return <Segmented size="sm" value={opts.some((o) => o.value === lang) ? lang : opts[0].value} onChange={setLang} options={opts} aria-label="Language" />
}

const METHOD_TONE: Record<Method, string> = {
  get: 'bg-sky-100 text-sky-800 dark:bg-sky-500/15 dark:text-sky-300',
  post: 'bg-emerald-100 text-emerald-800 dark:bg-emerald-500/15 dark:text-emerald-300',
  put: 'bg-amber-100 text-amber-800 dark:bg-amber-500/15 dark:text-amber-300',
  patch: 'bg-violet-100 text-violet-800 dark:bg-violet-500/15 dark:text-violet-300',
  delete: 'bg-red-100 text-red-800 dark:bg-red-500/15 dark:text-red-300',
}

function MethodBadge({ m }: { m: Method }) {
  return <span className={clsx('inline-flex w-14 shrink-0 justify-center rounded-md px-1.5 py-0.5 font-mono text-[10.5px] font-bold uppercase', METHOD_TONE[m])}>{m}</span>
}

function FieldsTable({ spec, schema }: { spec: OpenApi; schema: Schema }) {
  const s = resolve(spec, schema)
  const props = Object.entries(s.properties ?? {})
  if (!props.length) return <p className="text-sm text-muted">No fields.</p>
  const req = new Set(s.required ?? [])
  return (
    <div className="overflow-x-auto rounded-xl border border-border">
      <table className="w-full min-w-[32rem] text-left text-sm">
        <thead className="bg-surface-2 text-xs text-muted">
          <tr>
            <th scope="col" className="px-3 py-2 font-medium">
              Field
            </th>
            <th scope="col" className="px-3 py-2 font-medium">
              Type
            </th>
            <th scope="col" className="px-3 py-2 font-medium">
              Default
            </th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border">
          {props.map(([name, raw]) => {
            const r = unwrapNullable(spec, raw).schema
            const desc = raw.description ?? r.description
            const def = raw.default !== undefined ? raw.default : r.default
            return (
              <tr key={name} className="align-top">
                <td className="px-3 py-2">
                  <code className="font-mono text-[12.5px] font-semibold">{name}</code>
                  {req.has(name) && <span className="ms-1.5 text-[10px] font-semibold tracking-wide text-red-600 uppercase dark:text-red-400">required</span>}
                  {desc && <div className="mt-0.5 text-xs text-muted">{desc}</div>}
                </td>
                <td className="px-3 py-2 font-mono text-[12px] text-muted">{typeLabel(raw)}</td>
                <td className="px-3 py-2 font-mono text-[12px] text-muted">{def === undefined ? '—' : JSON.stringify(def)}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

// ---------------------------------------------------------------------------
// Explorer
// ---------------------------------------------------------------------------

function useOpenApi() {
  const [spec, setSpec] = useState<OpenApi | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let alive = true
    getJson<OpenApi>('/openapi.json')
      .then((s) => alive && setSpec(s))
      .catch((e: unknown) => alive && setError(e instanceof Error ? e.message : 'Could not load the API description'))
    return () => {
      alive = false
    }
  }, [])
  return { spec, error }
}

function endpointsOf(spec: OpenApi): Endpoint[] {
  const out: Endpoint[] = []
  for (const [path, item] of Object.entries(spec.paths ?? {})) {
    if (!path.startsWith('/api/')) continue
    for (const method of METHODS) {
      const op = item[method]
      if (!op) continue
      out.push({ key: `${method} ${path}`, method, path, tag: op.tags?.[0] ?? 'other', op })
    }
  }
  return out
}

function Explorer({ spec, base, lang, setLang }: { spec: OpenApi; base: string; lang: Lang; setLang: (l: Lang) => void }) {
  const searchId = useId()
  const all = useMemo(() => endpointsOf(spec), [spec])
  const [q, setQ] = useState('')
  const [selected, setSelected] = useState<string>(() => {
    const h = typeof window !== 'undefined' ? decodeURIComponent(window.location.hash.slice(1)) : ''
    return h.startsWith('op:') ? h.slice(3) : 'post /api/optimize/compress'
  })
  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase()
    return needle ? all.filter((e) => `${e.method} ${e.path} ${e.op.summary ?? ''} ${e.tag}`.toLowerCase().includes(needle)) : all
  }, [all, q])
  const groups = useMemo(() => {
    const m = new Map<string, Endpoint[]>()
    for (const e of filtered) m.set(e.tag, [...(m.get(e.tag) ?? []), e])
    return [...m.entries()].sort(([a], [b]) => a.localeCompare(b))
  }, [filtered])
  const ep = all.find((e) => e.key === selected) ?? all.find((e) => e.method === 'post') ?? all[0]
  const call = useMemo(() => (ep ? buildCall(spec, ep) : null), [spec, ep])
  const body = ep?.op.requestBody?.content
  const bodySchema = body?.['application/json']?.schema ?? body?.['multipart/form-data']?.schema
  const params = (ep?.op.parameters ?? []).filter((p) => p.in === 'path' || p.in === 'query')
  const resp = ep ? responseSchemaName(ep.op) : null

  const pick = (key: string) => {
    setSelected(key)
    try {
      window.history.replaceState(null, '', `#op:${encodeURIComponent(key)}`)
    } catch {
      /* ignore */
    }
  }

  return (
    <div className="grid gap-4 lg:grid-cols-[18rem_minmax(0,1fr)]">
      <div className="flex min-h-0 flex-col rounded-2xl border border-border bg-surface shadow-card">
        <div className="border-b border-border p-2">
          <label htmlFor={searchId} className="sr-only">
            Filter endpoints
          </label>
          <div className="relative">
            <Search size={15} className="pointer-events-none absolute top-1/2 left-2.5 -translate-y-1/2 text-muted" aria-hidden />
            <input id={searchId} value={q} onChange={(e) => setQ(e.target.value)} placeholder={`Filter ${all.length} endpoints`} className="field h-9 w-full ps-8" />
          </div>
        </div>
        <nav aria-label="Endpoints" className="max-h-[26rem] overflow-y-auto p-1.5 lg:max-h-[38rem]">
          {groups.length === 0 && <p className="p-3 text-sm text-muted">No endpoint matches “{q}”.</p>}
          {groups.map(([tag, eps]) => (
            <div key={tag} className="mb-2">
              <div className="px-2 pt-2 pb-1 text-[11px] font-semibold tracking-wide text-muted uppercase">{tag}</div>
              <ul>
                {eps.map((e) => (
                  <li key={e.key}>
                    <button
                      type="button"
                      onClick={() => pick(e.key)}
                      aria-current={ep?.key === e.key ? 'true' : undefined}
                      className={clsx('flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-xs transition', ep?.key === e.key ? 'bg-brand-50 text-fg dark:bg-brand-500/15' : 'text-muted hover:bg-surface-2 hover:text-fg')}
                    >
                      <MethodBadge m={e.method} />
                      <span className="min-w-0 truncate font-mono">{e.path.replace(/^\/api/, '')}</span>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </nav>
      </div>

      {ep && call && (
        <div className="min-w-0 space-y-4 rounded-2xl border border-border bg-surface p-4 shadow-card sm:p-5">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <MethodBadge m={ep.method} />
              <code className="font-mono text-sm font-semibold break-all">{ep.path}</code>
              {resp === 'JobOut' && <Badge tone="info">Background job</Badge>}
            </div>
            {ep.op.summary && <h3 className="mt-2 font-semibold">{ep.op.summary}</h3>}
            {ep.op.description && <p className="mt-1 text-sm whitespace-pre-line text-muted">{ep.op.description.split('\n\n')[0]}</p>}
          </div>

          {params.length > 0 && (
            <div>
              <h4 className="mb-1.5 text-xs font-semibold tracking-wide text-muted uppercase">Parameters</h4>
              <ul className="space-y-1 text-sm">
                {params.map((p) => (
                  <li key={`${p.in}-${p.name}`} className="flex flex-wrap items-baseline gap-2">
                    <code className="font-mono text-[12.5px] font-semibold">{p.name}</code>
                    <span className="text-xs text-muted">
                      {p.in} · {p.schema ? typeLabel(p.schema) : 'string'}
                      {p.required ? ' · required' : ''}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {bodySchema && (
            <div>
              <h4 className="mb-1.5 text-xs font-semibold tracking-wide text-muted uppercase">Request body {body?.['multipart/form-data'] ? '(multipart/form-data)' : '(JSON)'}</h4>
              <FieldsTable spec={spec} schema={bodySchema} />
              {resp === 'JobOut' && (
                <p className="mt-2 text-xs text-muted">
                  Also accepts <code className="font-mono">callback_url</code> and <code className="font-mono">callback_secret</code>: Folio POSTs the finished job there (see <a className="font-medium text-brand-700 hover:underline dark:text-brand-300" href="#webhooks">Webhooks</a>).
                </p>
              )}
            </div>
          )}

          <div>
            <h4 className="mb-1.5 text-xs font-semibold tracking-wide text-muted uppercase">Response</h4>
            <p className="text-sm text-muted">
              <code className="font-mono">{resp ?? 'JSON'}</code>
              {resp === 'JobOut' && ': poll GET /api/jobs/{job_id} until state is done, then read result.outputs.'}
              {resp === 'ToolResult' && ': outputs holds the produced files; download each from its download_url.'}
            </p>
          </div>

          <div className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h4 className="text-xs font-semibold tracking-wide text-muted uppercase">Example</h4>
              <LangTabs lang={lang} setLang={setLang} />
            </div>
            <CodeBlock code={snippet(lang, base, call)} label={`${LANGS.find((l) => l.value === lang)?.label} example for ${ep.method.toUpperCase()} ${ep.path}`} />
          </div>
        </div>
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

const TOC = [
  { id: 'auth', label: 'Authentication' },
  { id: 'quickstart', label: 'Quickstart' },
  { id: 'explorer', label: 'Endpoint explorer' },
  { id: 'webhooks', label: 'Webhooks' },
  { id: 'embed', label: 'Embedding' },
  { id: 'limits', label: 'Rate limits' },
]

export default function Developers() {
  const base = useMemo(() => (API_BASE ? new URL(API_BASE, window.location.href).origin : window.location.origin), [])
  const { spec, error } = useOpenApi()
  const [lang, setLangState] = useState<Lang>(loadLang)
  const setLang = (l: Lang) => {
    setLangState(l)
    saveLang(l)
  }
  const [info, setInfo] = useState<DeveloperInfo | null>(null)
  useEffect(() => {
    let alive = true
    getJson<DeveloperInfo>('/api/developer/info')
      .then((i) => alive && setInfo(i))
      .catch(() => undefined)
    return () => {
      alive = false
    }
  }, [])
  const plans = usePlans((s) => s.plans)
  const plansLive = usePlans((s) => s.live)
  useEffect(() => {
    void usePlans.getState().load()
  }, [])
  const me = useAuth((s) => s.me)
  const billing = info?.billing_enabled ?? !!me?.billing_enabled
  const accounts = info?.accounts_enabled ?? false

  const downloadSpec = async () => {
    try {
      const s = spec ?? (await getJson<OpenApi>('/openapi.json'))
      saveText('folio-openapi.json', JSON.stringify(s, null, 2), 'application/json')
    } catch {
      toast.error('Could not download the OpenAPI description')
    }
  }

  const hooks = info?.webhooks
  const ttlHours = info ? Math.round(info.file_ttl_seconds / 3600) : 24

  return (
    <div className="mx-auto max-w-7xl px-4 py-10 sm:py-14">
      <header className="max-w-3xl">
        <Badge tone="brand" size="md">
          <Code2 size={13} aria-hidden /> REST API {spec?.info?.version ? `· v${spec.info.version}` : ''}
        </Badge>
        <h1 className="text-display mt-4 text-4xl text-balance sm:text-5xl">Build with Folio PDF</h1>
        <p className="mt-3 text-base text-muted">
          Every tool in Folio is an HTTP endpoint. Upload a file, call a tool, poll the job (or get a webhook) and download the result. This page is generated from the server you are on, <code className="font-mono text-fg">{base}</code>.
        </p>
        <div className="mt-6 flex flex-wrap gap-2">
          <Button onClick={() => void downloadSpec()} leftIcon={<Download />}>
            Download OpenAPI
          </Button>
          <Button variant="secondary" onClick={() => saveText('folio_client.py', pythonClient(base), 'text/x-python')} leftIcon={<FileCode2 />}>
            Python client
          </Button>
          <a href="/docs" target="_blank" rel="noopener" className="inline-flex h-10 items-center gap-2 rounded-lg px-4 text-sm font-medium text-muted transition hover:bg-surface-2 hover:text-fg">
            <BookOpen size={16} aria-hidden /> Interactive docs
          </a>
        </div>
      </header>

      <div className="mt-12 grid gap-10 lg:grid-cols-[12rem_minmax(0,1fr)]">
        <nav aria-label="On this page" className="hidden lg:block">
          <ul className="sticky top-24 space-y-1 text-sm">
            {TOC.map((t) => (
              <li key={t.id}>
                <a href={`#${t.id}`} className="flex items-center gap-1 rounded-md px-2 py-1 text-muted transition hover:bg-surface-2 hover:text-fg">
                  <ChevronRight size={13} aria-hidden /> {t.label}
                </a>
              </li>
            ))}
          </ul>
        </nav>

        <div className="min-w-0 space-y-14">
          <Section id="auth" title="Authentication" icon={<KeyRound size={16} />} lead={accounts ? <>Send an API key in the Authorization header. Create keys in <Link className="font-medium text-brand-700 hover:underline dark:text-brand-300" to="/account?tab=api">Account → API keys</Link>{billing ? ' (part of the Max plan)' : ''}. Keys start with <code className="font-mono">folio_</code>; treat them like passwords.</> : <>This server runs without accounts, so requests need no key. On a hosted Folio with accounts, create a key under Account → API keys and send it as a Bearer token.</>}>
            <CodeBlock label="Authorization header" code={['Authorization: Bearer folio_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx', '', `curl -H "Authorization: Bearer $FOLIO_API_KEY" ${base}/api/auth/me`].join('\n')} />
            <ul className="grid gap-3 text-sm sm:grid-cols-3">
              <li className="rounded-xl border border-border bg-surface p-4">
                <div className="font-semibold">401 invalid_api_key</div>
                <p className="mt-1 text-muted">The key is wrong or was revoked.</p>
              </li>
              <li className="rounded-xl border border-border bg-surface p-4">
                <div className="font-semibold">402 upgrade_required</div>
                <p className="mt-1 text-muted">The tool or option needs a higher plan; detail.required_plan names it.</p>
              </li>
              <li className="rounded-xl border border-border bg-surface p-4">
                <div className="font-semibold">429 daily_limit</div>
                <p className="mt-1 text-muted">The daily task quota is used up; detail.reset_at says when it resets.</p>
              </li>
            </ul>
          </Section>

          <Section id="quickstart" title="Quickstart" icon={<Code2 size={16} />} lead={<>Upload → run a tool → poll the job → download. Files are kept for about {ttlHours} hours, then removed automatically.</>}>
            <div className="flex justify-end">
              <LangTabs lang={lang} setLang={setLang} />
            </div>
            <CodeBlock code={quickstart(lang, base)} label="Quickstart" />
          </Section>

          <Section id="explorer" title="Endpoint explorer" icon={<Search size={16} />} lead="All endpoints on this server, grouped by area, with request fields and a ready-to-run example.">
            {error ? (
              <p role="alert" className="text-sm text-red-600 dark:text-red-400">
                {error}
              </p>
            ) : !spec ? (
              <div className="grid gap-4 lg:grid-cols-[18rem_minmax(0,1fr)]">
                <Skeleton className="h-96 rounded-2xl" />
                <Skeleton className="h-96 rounded-2xl" />
              </div>
            ) : (
              <Explorer spec={spec} base={base} lang={lang} setLang={setLang} />
            )}
          </Section>

          <Section
            id="webhooks"
            title="Webhooks"
            icon={<Webhook size={16} />}
            lead={
              <>
                Add <code className="font-mono">callback_url</code> to the JSON body of any endpoint that returns a job. When the job finishes, Folio POSTs the final job object (the same JSON as GET /api/jobs/{'{job_id}'}) to that URL.
              </>
            }
          >
            <dl className="grid gap-3 text-sm sm:grid-cols-2">
              <div className="rounded-xl border border-border bg-surface p-4">
                <dt className="font-semibold">Signature</dt>
                <dd className="mt-1 text-muted">
                  <code className="font-mono">{hooks?.signature_header ?? 'X-Folio-Signature'}: sha256=&lt;hex&gt;</code>, an HMAC-SHA256 of the raw body. The key is <code className="font-mono">callback_secret</code> from the request, else your webhook secret ({accounts ? <Link className="font-medium text-brand-700 hover:underline dark:text-brand-300" to="/account?tab=api">Account → API keys</Link> : 'PUT /api/developer/webhook-secret'}), else the server's <code className="font-mono">FOLIO_WEBHOOK_SECRET</code>{hooks ? (hooks.server_secret_configured ? ' (set on this server)' : ' (not set on this server)') : ''}.
                </dd>
              </div>
              <div className="rounded-xl border border-border bg-surface p-4">
                <dt className="font-semibold">Delivery</dt>
                <dd className="mt-1 text-muted">
                  {hooks?.retries ?? 3} retries with backoff ({(hooks?.backoff_seconds ?? [1, 4, 16]).join('s, ')}s) on network errors, timeouts, 5xx, 408 and 429. {hooks?.timeout_seconds ?? 10}s timeout per attempt; redirects are not followed. Answer with any 2xx.
                </dd>
              </div>
              <div className="rounded-xl border border-border bg-surface p-4">
                <dt className="font-semibold">Headers</dt>
                <dd className="mt-1 text-muted">
                  {(hooks?.headers ?? ['X-Folio-Event', 'X-Folio-Job-Id', 'X-Folio-Delivery', 'X-Folio-Timestamp']).map((h) => (
                    <code key={h} className="me-2 font-mono">
                      {h}
                    </code>
                  ))}
                  · events: {(hooks?.events ?? ['job.done', 'job.error']).join(', ')}
                </dd>
              </div>
              <div className="rounded-xl border border-border bg-surface p-4">
                <dt className="flex items-center gap-1.5 font-semibold">
                  <ShieldCheck size={15} aria-hidden /> Network safety
                </dt>
                <dd className="mt-1 text-muted">Only public http(s) addresses are called. Private, loopback and link-local targets are refused, and the address is re-checked before every attempt. GET /api/jobs/{'{job_id}'}/deliveries lists each attempt.</dd>
              </div>
            </dl>
            <div className="flex justify-end">
              <LangTabs lang={lang === 'js' ? 'node' : lang} setLang={setLang} only={['curl', 'python', 'node']} />
            </div>
            <CodeBlock code={webhookVerify(lang === 'js' ? 'node' : lang)} label="Webhook example" />
          </Section>

          <Section id="embed" title="Embedding the viewer" icon={<FileCode2 size={16} />} lead={<>Show any uploaded PDF on your own site with a read-only viewer. Open a document in Folio and choose “Share & embed” in the toolbar to generate the code.</>}>
            <CodeBlock
              label="Embed code"
              code={[
                `<iframe src="${base}/embed/FILE_ID?page=1&toolbar=1&download=0&theme=auto"`,
                '        title="Document" width="100%" height="600" style="border:0"></iframe>',
                '',
                '<!-- or, with events: -->',
                '<div id="viewer"></div>',
                `<script src="${base}/embed.js"></script>`,
                '<script>',
                "  const viewer = FolioEmbed.create('#viewer', { fileId: 'FILE_ID', download: false, height: '600px' })",
                "  viewer.on('page', (e) => console.log('page', e.page))",
                "  viewer.on('selection', (e) => console.log(e.text))",
                '  viewer.goto(3); viewer.search("total")',
                '</script>',
              ].join('\n')}
            />
            <div className="overflow-x-auto rounded-xl border border-border">
              <table className="w-full min-w-[30rem] text-left text-sm">
                <thead className="bg-surface-2 text-xs text-muted">
                  <tr>
                    <th scope="col" className="px-3 py-2 font-medium">
                      Query option
                    </th>
                    <th scope="col" className="px-3 py-2 font-medium">
                      Effect
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {[
                    ['page=3', 'Start on page 3'],
                    ['toolbar=0', 'Hide the toolbar'],
                    ['download=0 · print=0 · search=0 · open=0', 'Hide the download, print, search and “Open in Folio” controls'],
                    ['zoom=width|page|125', 'Initial zoom (fit width by default)'],
                    ['theme=auto|light|dark', 'Color theme'],
                    ['q=invoice', 'Search on load'],
                    ['origin=https://your.site', 'Only post events to (and accept commands from) that origin; embed.js sets it'],
                  ].map(([k, v]) => (
                    <tr key={k}>
                      <td className="px-3 py-2 font-mono text-[12.5px]">{k}</td>
                      <td className="px-3 py-2 text-muted">{v}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="text-sm text-muted">
              postMessage API: send <code className="font-mono">{"{type:'goto', page}"}</code>, <code className="font-mono">{"{type:'search', q}"}</code> or <code className="font-mono">{"{type:'zoom', zoom}"}</code> to the iframe; it emits <code className="font-mono">ready</code>, <code className="font-mono">page</code>, <code className="font-mono">selection</code>, <code className="font-mono">searchresults</code> and <code className="font-mono">error</code> events tagged <code className="font-mono">source: 'folio-embed'</code>. Embedded files follow the same {ttlHours}-hour retention as uploads.
            </p>
          </Section>

          <Section id="limits" title="Rate limits" icon={<ShieldCheck size={16} />} lead={billing ? 'Limits follow the plan of the account that owns the API key. A task is one tool run; reading files, rendering pages and polling jobs are free.' : 'This server runs without plans: there is no daily quota and the only limit is the upload size set by the administrator.'}>
            {billing ? (
              plansLive || plans.tiers.length ? (
                <div className="overflow-x-auto rounded-xl border border-border">
                  <table className="w-full min-w-[36rem] text-left text-sm">
                    <thead className="bg-surface-2 text-xs text-muted">
                      <tr>
                        {['Plan', 'Tasks per day', 'File size', 'Files per task', 'Batch', 'API keys'].map((h) => (
                          <th key={h} scope="col" className="px-3 py-2 font-medium">
                            {h}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border">
                      {plans.tiers.map((t) => (
                        <tr key={t.id}>
                          <td className="px-3 py-2 font-semibold">{t.name}</td>
                          <td className="px-3 py-2 text-muted">{t.limits.daily_tasks ?? 'Unlimited'}</td>
                          <td className="px-3 py-2 text-muted">{formatMb(t.limits.max_file_mb)}</td>
                          <td className="px-3 py-2 text-muted">{t.limits.max_files_per_task ?? 'Unlimited'}</td>
                          <td className="px-3 py-2 text-muted">{t.limits.batch ? 'Yes' : '—'}</td>
                          <td className="px-3 py-2 text-muted">{t.limits.api_access ? 'Yes' : '—'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <Skeleton className="h-40 rounded-xl" />
              )
            ) : null}
            <p className="text-xs text-muted">Live from GET /api/plans. When a limit is hit the API answers 402 or 429 with a machine-readable detail.code.</p>
          </Section>
        </div>
      </div>
    </div>
  )
}
