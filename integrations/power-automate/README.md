# AM PDF Editor custom connector (Power Automate, Power Apps, Logic Apps)

These two files define a custom connector:

- `apiDefinition.swagger.json`: the Swagger 2.0 definition of the operations below.
- `apiProperties.json`: the connection settings (an API key).

## Operations

| Operation | Endpoint | Returns |
| --- | --- | --- |
| UploadFile | `POST /api/files` (multipart) | file ids |
| ConvertToPdf | `POST /api/convert/any-to-pdf` | a job |
| ConvertPdfToWord | `POST /api/convert/pdf-to-docx` | a job |
| MergePdfs | `POST /api/organize/merge` | a result |
| OcrPdf | `POST /api/ocr/pdf` | a job |
| CompressPdf | `POST /api/optimize/compress` | a result |
| ExtractStructure | `POST /api/extract/structure` | JSON |
| GenerateDocument | `POST /api/create/generate` | a result |
| RunSavedAction | `POST /api/actions/{action_id}/run` | a job or a result |
| GetJob | `GET /api/jobs/{job_id}` | job state and outputs |
| DownloadFile | `GET /api/files/{file_id}/download` | file content |

## Import

1. Point the definition at your server. You can download a fresh copy from it:
   `https://YOUR-FOLIO-HOST/api/developer/openapi-v2?host=YOUR-FOLIO-HOST`. The snapshot in this folder uses `folio.example.com`, so change its `host` if you use the snapshot.
2. In Power Automate, go to **Data > Custom connectors > New custom connector > Import an OpenAPI file**, and choose `apiDefinition.swagger.json`.
3. On the **Security** tab you should see *API Key*, with the parameter label `API key` and the name `Authorization` in the header. With the Power Platform CLI you can import both files instead: `paconn create --api-def apiDefinition.swagger.json --api-prop apiProperties.json`.
4. Create a connection. Enter your key **with** the `Bearer ` prefix, for example `Bearer folio_xxxxxxxx`. Keys are created in AM PDF Editor under Account > API keys (the Max plan on hosted servers).

## Pattern for slow tools

OCR and Office conversion return a job (`{"job_id": ..., "state": "queued"}`), so a flow needs a loop:

1. **UploadFile** with the file content from the trigger. Keep `body('UploadFile')[0]['file_id']`.
2. **OcrPdf** with `{"file_id": "<id>", "language": "eng"}`.
3. **Do until** `body('GetJob')['state']` is `done` or `error`, with a **Delay** of 5 seconds in each pass, then **GetJob**.
4. **DownloadFile** with `body('GetJob')['result']['outputs'][0]['file_id']`, then save it to OneDrive or SharePoint.

You can avoid polling: add `"callback_url"` (the URL of a flow's *When an HTTP request is received* trigger) to the tool's body. AM PDF Editor then POSTs the finished job to it, signed with `X-Folio-Signature`.
