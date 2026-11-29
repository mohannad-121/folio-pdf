# AM PDF Editor SDKs

Two kinds of client live here:

| Folder | What it is |
| --- | --- |
| `node/` | A hand-written TypeScript helper (`@folio-pdf/sdk`). It has no dependencies and works on Node 18+, Deno, Bun and in browsers. |
| `python/` | A hand-written Python helper (`folio-pdf`). It depends only on `httpx`. |
| `openapi-generator/` | Configs for generating full clients for every endpoint, in TypeScript, Python, Java and C#. |

Both helpers cover the common flow and nothing else:

| Helper | Node | Python |
| --- | --- | --- |
| Upload files | `upload([{ name, data }])` | `upload("a.pdf", ("b.pdf", bytes))` |
| Run a tool (jobs are awaited) | `runTool('/api/ocr/pdf', body)` | `run_tool("/api/ocr/pdf", body)` |
| Poll a job with backoff | `waitForJob(id, { timeoutMs })` | `wait_for_job(id, timeout=600)` |
| Download outputs | `downloadOutputs(result)` | `download_outputs(result, "out/")` |
| Verify a webhook | `verifyWebhookSignature(raw, header, secret)` | `verify_webhook_signature(raw, header, secret)` |

`waitForJob` polls `GET /api/jobs/{id}`. It starts at 0.5 s and multiplies the delay by 1.6 each time, up to 5 s, with ±20 % jitter. A job that ends in `error` raises `JobFailed` / `JobFailedError`.

## Quick start

```ts
import { readFile, writeFile } from 'node:fs/promises'
import { FolioClient } from '@folio-pdf/sdk'

const folio = new FolioClient({ baseUrl: 'https://folio.example.com', apiKey: process.env.FOLIO_API_KEY })
const [doc] = await folio.upload([{ name: 'scan.pdf', data: await readFile('scan.pdf') }])
const result = await folio.runTool('/api/optimize/compress', { file_id: doc.file_id, level: 'medium' })
for (const f of await folio.downloadOutputs(result)) await writeFile(f.name, f.data)
```

```python
from folio_pdf import FolioClient

with FolioClient("https://folio.example.com", api_key="folio_...") as folio:
    [doc] = folio.upload("scan.pdf")
    result = folio.run_tool("/api/ocr/pdf", {"file_id": doc["file_id"], "language": "eng"})
    folio.download_outputs(result, "out/")
```

API keys belong to an account: create one under Account → API keys (the Max plan on hosted servers). A self-hosted server without accounts needs no key.

## Webhooks

AM PDF Editor signs every webhook it sends with `X-Folio-Signature: sha256=<hex HMAC-SHA256 of the raw body>`. There are two kinds:

- **Job webhooks:** add `callback_url` to the request body of a tool.
- **Account-event webhooks:** subscribe on the Developers page or with `POST /api/developer/webhooks`. The events include `share.viewed`, `library.document.created` and `esign.envelope.completed`.

Always verify the signature against the **raw** request body, before you parse it:

```ts
app.post('/folio', express.raw({ type: 'application/json' }), async (req, res) => {
  // X-Folio-Signature-V2 signs the timestamp too, so the 5-minute window cannot be bypassed.
  const ok = await verifyWebhookSignature(req.body, req.get('X-Folio-Signature-V2'), process.env.FOLIO_WEBHOOK_SECRET!, {
    toleranceSeconds: 300,
  })
  if (!ok) return res.sendStatus(401)
  res.sendStatus(204)
})
```

```python
from folio_pdf import verify_webhook_signature

ok = verify_webhook_signature(request.body, request.headers.get("X-Folio-Signature-V2"), SECRET,
                              tolerance_seconds=300)
```

Account-event deliveries carry both `X-Folio-Signature-V2` (`t=<unix>,v1=<hmac("<t>.<body>")>`) and the
legacy `X-Folio-Signature` (`sha256=<hmac(body)>`). Job callbacks carry only the legacy header; for those, pass
`timestamp=` (the unsigned `X-Folio-Timestamp`) if you want an age check.

The comparison is constant-time in both helpers (`hmac.compare_digest`, and an XOR loop in TypeScript).

## Generated clients

```bash
scripts/gen-sdks.sh https://folio.example.com            # all four languages
scripts/gen-sdks.sh http://127.0.0.1:8000 python java     # a subset
```

The script downloads `<server>/openapi.json` into `sdk/generated/`. It then runs `openapi-generator-cli` once per language, through `npx` (needs Node and Java) or the `openapitools/openapi-generator-cli` Docker image. Each client goes into `sdk/generated/<lang>/`. Set `FOLIO_API_KEY` if the server only serves the spec to signed-in users. Set `OPENAPI_GENERATOR_VERSION` to pin a different generator version.

## Tests

```bash
backend/.venv/Scripts/python -m pytest sdk/python/tests     # Windows
backend/.venv/bin/python -m pytest sdk/python/tests         # macOS / Linux
```

## Low-code connectors

`integrations/` has a Microsoft Power Automate / Logic Apps custom connector and UiPath HTTP Request templates. Both are built on `GET /api/developer/openapi-v2`, a Swagger 2.0 export of the main operations.
