# AM PDF Editor in UiPath

Every AM PDF Editor tool is a plain HTTP endpoint, so UiPath Studio's **HTTP Request** activity is all you need. It comes in `UiPath.WebAPI.Activities`, the activity that replaced the older *HTTP Request (classic)*. Below are templates for the activities, plus a Swagger 2.0 description you can use to generate a typed library.

## Settings shared by every request

| Property | Value |
| --- | --- |
| Endpoint | `https://YOUR-FOLIO-HOST` + the path |
| Headers | `Authorization` = `"Bearer " + in_FolioApiKey` (create the key under Account > API keys). Leave it out on a server without accounts. |
| Accept | `application/json` |
| Timeout | 120000 ms for uploads and fast tools |

Keep the API key in an Orchestrator **credential asset**, and read it with *Get Credential* into a `SecureString`. Do not put it in the workflow.

## 1. Upload a file

| Property | Value |
| --- | --- |
| Method | POST |
| Endpoint | `https://YOUR-FOLIO-HOST/api/files` |
| Body format | multipart/form-data |
| Attachments / Form data | name `files`, value = the local file path (`in_PdfPath`) |
| Output | `out_UploadJson` (String) |

Read the id with *Deserialize JSON Array*: `uploaded(0)("file_id").ToString`.

## 2. Run a tool

| Property | Value |
| --- | --- |
| Method | POST |
| Endpoint | `https://YOUR-FOLIO-HOST/api/ocr/pdf` (or any tool path) |
| Body format | application/json |
| Body | `"{""file_id"": """ + fileId + """, ""language"": ""eng""}"` |

Body templates for common tools:

| Tool | Path | Body |
| --- | --- | --- |
| Compress | `/api/optimize/compress` | `{"file_id": "<id>", "level": "medium"}` |
| Merge | `/api/organize/merge` | `{"file_ids": ["<id1>", "<id2>"]}` |
| Any file to PDF | `/api/convert/any-to-pdf` | `{"file_id": "<id>"}` |
| OCR | `/api/ocr/pdf` | `{"file_id": "<id>", "language": "eng"}` |
| Extract structure | `/api/extract/structure` | `{"file_id": "<id>"}` |
| Generate a document | `/api/create/generate` | `{"template_id": "<id>", "data": {"name": "Ada"}}` |
| Saved action | `/api/actions/<action_id>/run` | `{"file_ids": ["<id>"]}` |

The exact fields of each tool are listed on your server's `/developers` page, and the full API is at `/docs`.

## 3. Wait for a job

A slow tool answers `{"job_id": "...", "state": "queued"}`. Poll it in a **Do While** loop:

1. HTTP Request **GET** `https://YOUR-FOLIO-HOST/api/jobs/` + `jobId` → `jobJson`
2. `state = JObject.Parse(jobJson)("state").ToString`
3. **Delay** `00:00:03`
4. Loop while `state = "queued" OrElse state = "running"`

When the job ends, `state` is `done` (the outputs are in `result.outputs`) or `error` (read the `error` field).

## 4. Download the output

| Property | Value |
| --- | --- |
| Method | GET |
| Endpoint | `https://YOUR-FOLIO-HOST/api/files/` + `outputId` + `/download` |
| Response file path | `out_ResultPath` (for example `C:\Robot\out\result.pdf`) |

## Typed library (optional)

UiPath's *API Integration* / Integration Service can import a Swagger 2.0 file. Use
`https://YOUR-FOLIO-HOST/api/developer/openapi-v2?host=YOUR-FOLIO-HOST`, or the snapshot in
`../power-automate/apiDefinition.swagger.json` with its `host` changed. The operation ids are
`UploadFile`, `ConvertToPdf`, `MergePdfs`, `OcrPdf`, `CompressPdf`, `ExtractStructure`, `GenerateDocument`,
`RunSavedAction`, `GetJob` and `DownloadFile`.
