# AM PDF Editor — SEO specification

Goal: rank for PDF-tool searches ("merge pdf", "compress pdf online free", "pdf to word", "دمج ملفات pdf",
"comprimir pdf", "pdf zusammenfügen", …) in English, Arabic, Spanish, French, German and Portuguese.

The app is a React SPA (Vite) deployed on Vercel. Every URL used to return the same `index.html`, so
crawlers saw one thin page. We fix that with **build-time prerendering**: after `vite build`, a Node
script writes a real HTML file per public page and language, with unique metadata, structured data and
crawlable content inside `#root` (React's `createRoot` replaces it on load, so users see the app).

## Site URL and languages

* Site origin comes from env `SITE_URL` (build time), default `https://pdf.nextauraos.tech`. Never
  hard-code the domain anywhere else, so moving to a dedicated domain later is one env change.
* Languages: `en` (default, no prefix), `ar`, `es`, `fr`, `de`, `pt` (prefix: `/ar/...`).
  `ar` is right-to-left (`<html lang="ar" dir="rtl">`).

## Public, indexable routes (per language)

| Route | Content key |
|---|---|
| `/` | `pages.home` |
| `/tools/<toolId>` (every tool in the catalog) | `tools.<toolId>` |
| `/category/<categoryId>` (every non-empty category) | `pages.category.<categoryId>` |
| `/pricing` | `pages.pricing` |

Everything else is an app route and must carry `<meta name="robots" content="noindex">` when rendered
(set at runtime by the app): `/view`, `/library*`, `/account`, `/login`, `/signup`, `/forgot`, `/s/*`,
`/sign/*`, `/share*`, `/embed/*`, `/notifications`, `/esign*`, `/teams*`, `/assistant*`, etc.
`robots.txt` disallows `/api/`, `/view`, `/s/`, `/sign/`, `/embed/`, `/account`, `/library`.

## Content files (the single source of truth for SEO copy)

Location: `frontend/seo/content/<lang>/` — JSON, UTF-8, 2-space indent.

* `tools-<group>.json` — one object keyed by **tool id exactly as in the catalog**
  (`frontend/src/lib/tools.ts` + `frontend/src/lib/tools/*.ts`). The build merges every
  `tools-*.json` of a language. Groups: `core` (organize, convert-to, convert-from, optimize,
  security), `edit` (edit, forms-sign), `pro` (review, production, collaborate, automate).
* `pages.json` — `home`, `pricing`, `tools` (the all-tools index), and `category.<categoryId>` for
  each category.

### Tool entry schema

```json
{
  "merge": {
    "title": "Merge PDF Online Free – Combine PDF Files | AM PDF Editor",
    "description": "Combine multiple PDFs into one file in seconds. Drag to reorder pages, no watermark, no sign-up. Free online PDF merger that also works offline.",
    "h1": "Merge PDF files",
    "intro": "2–3 sentences, plain language, naturally containing the main keyword and 1–2 close variants. Say what the tool does and for whom.",
    "steps": ["Upload or drop your PDF files.", "Drag the files into the order you want.", "Click Merge and download the combined PDF."],
    "features": ["4 short benefit bullets that are TRUE for this tool"],
    "faq": [
      { "q": "Real question people search, e.g. 'Is it free to merge PDFs?'", "a": "1–3 sentence direct answer." }
    ],
    "keywords": ["merge pdf", "combine pdf", "join pdf files", "pdf merger"],
    "related": ["split", "compress", "organize"]
  }
}
```

Rules:

* `title` ≤ 60 characters where possible (hard max 65), primary keyword first, ends with
  ` | AM PDF Editor` when it fits. Unique across the site.
* `description` 140–160 characters, unique, includes the primary keyword and a benefit/CTA.
* `h1` short, keyword-led, not identical to `title`.
* `intro` 40–80 words. `steps` 3–5. `features` 4. `faq` 3–5 (questions real users search;
  answers factual). `keywords` 3–6 lowercase phrases. `related` 3–5 existing tool ids.
* **Truthful**: read the tool's catalog entry (name, description, options, tier) and, when unsure,
  its backend router in `backend/app/tools/*.py`. Do not claim features that don't exist. Paid tools
  (tier plus/pro/max in `backend/app/plans.py` / module `TOOL_TIERS`) must not be called "free"; say
  "free trial" or describe the plan instead. Free-tier tools may say "free".
* Selling points that are true for the product: works in the browser and as a desktop app
  (Windows/macOS/Linux) that also works offline; files auto-delete after 24 hours on the hosted
  site; no watermark; 6 interface languages; 7-day free trial on paid plans.
* Natural writing for humans first. No keyword stuffing, no fake statistics, no competitor names.
* Translations (`ar`, `es`, `fr`, `de`, `pt`) are **localised**, not literal: use the phrases
  people actually search in that language (e.g. de "PDF zusammenfügen", es "unir PDF",
  fr "fusionner PDF", pt "juntar PDF", ar "دمج ملفات PDF"). Keep `related` ids unchanged.

### Page entry schema (`pages.json`)

`home`, `pricing`, `tools`, and each `category.<id>`:
`{ "title", "description", "h1", "intro", "sections": [{ "heading", "body" }], "faq": [...] }`
(`sections` 2–4 short paragraphs; `faq` optional for categories, 5–8 for home and pricing).

## What the prerender writes per page

`<html lang dir>`, `<title>`, meta description, `<link rel="canonical">`, `hreflang` alternates for all
6 languages + `x-default` (→ en), Open Graph (`og:title`, `og:description`, `og:url`, `og:type`,
`og:image` 1200×630, `og:locale` + alternates, `og:site_name`), Twitter `summary_large_image`, JSON-LD:
`Organization` + `WebSite` (home), `SoftwareApplication`/`WebApplication` with `offers` (home, pricing,
tools), `HowTo` (tool steps), `FAQPage` (faq), `BreadcrumbList` (tools, categories). Visible static
HTML inside `#root`: header nav links, h1, intro, steps, features, FAQ, related-tool links, category
links, footer links to all categories — semantic, accessible, lightweight inline styles.

Plus: `sitemap.xml` (every public URL × language with `xhtml:link` alternates and `lastmod`),
`robots.txt` (with `Sitemap:` line), and the default share image `og/default.png` (1200×630).
