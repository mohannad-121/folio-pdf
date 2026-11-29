"""AM PDF Editor AI: the AI Assistant, generative summaries, AI writing, natural-language actions, PDF Spaces,
audio overviews and document-to-presentation.

Everything here is optional and off until configured:

* ``ANTHROPIC_API_KEY`` (or ``FOLIO_ANTHROPIC_API_KEY``) enables the default Anthropic provider
  (model ``FOLIO_AI_MODEL``, default ``claude-opus-5-5``), or
* ``FOLIO_AI_PROVIDER=ollama`` with ``FOLIO_OLLAMA_URL`` / ``FOLIO_OLLAMA_MODEL`` runs fully offline
  against a local Ollama server.

Modules: :mod:`.providers` (Claude / Ollama clients, settings, error mapping), :mod:`.docs` (page
text, sha256 keys, BM25 retrieval, citation -> page + rects), :mod:`.prompts` (frozen system prompts
and JSON schemas), :mod:`.common` (owners, quotas, rate limits, SSE), :mod:`.actions` (the
natural-language action planner), :mod:`.spaces` (PDF Spaces storage and roles), :mod:`.slides`
(PPTX + PDF builder), :mod:`.media` (audio-overview TTS), :mod:`.translate` (document translation).
The HTTP API lives in :mod:`app.tools.ai`.
"""
