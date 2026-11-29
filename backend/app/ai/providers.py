"""LLM providers for AM PDF Editor AI: Anthropic Claude (default) and a local Ollama server (offline).

Anthropic
---------
* Official ``anthropic`` Python SDK (1.x, built on httpx2). Credentials come from
  ``ANTHROPIC_API_KEY`` or ``FOLIO_ANTHROPIC_API_KEY`` (passed explicitly); ``FOLIO_ANTHROPIC_BASE_URL``
  points the SDK at a gateway. Tests inject a fake client with :func:`set_client_factory`.
* Model ``FOLIO_AI_MODEL`` (default ``claude-opus-5-5``); cheap sub-tasks (routing, rewriting) use
  ``FOLIO_AI_FAST_MODEL`` (default also ``claude-opus-5-5`` - never silently downgraded).
* Thinking is always on for this model, so ``thinking`` is never sent; depth is set with
  ``output_config={"effort": ...}`` on every call (low: routing/classification, medium: chat and
  rewriting, high: summaries, slides, overviews).
* Server-side refusal fallbacks are on by default: every call goes through ``client.beta.messages``
  with ``betas=["server-side-fallback-2026-07-01"]`` and ``fallbacks="default"``, so a request a
  safety classifier declines is retried server-side on Anthropic's recommended fallback model.
  ``FOLIO_AI_FALLBACKS=false`` turns it off (e.g. behind a gateway that rejects the parameter).
* ``stop_reason`` is always checked: ``refusal`` -> :class:`AiRefusal` (with ``stop_details``),
  ``max_tokens`` -> truncated chat answers are flagged, truncated JSON raises.
* Prompt caching: the system prompt is frozen (no dates / ids) and cached, the document blocks come
  next with their own ``cache_control`` breakpoint, and the volatile question comes last.
  ``cache_read_input_tokens`` is logged at debug level (logger ``folio.ai``).
* Citations: documents are sent as ``document`` blocks with ``citations: {enabled: true}`` - a
  ``content`` source with one text block per page (``content_block_location`` citations map block
  index -> page), or the original PDF as base64 (``page_location`` citations) when
  ``FOLIO_AI_PDF_MODE=pdf`` and the file is <= 32 MB / 600 pages.
* Forced ``tool_choice`` is a 400 on this model: the planner uses ``tool_choice: auto`` with
  ``strict: true`` tools and prompt steering; structured results use ``output_config.format``.
* No assistant prefill anywhere.

Ollama
------
Native ``/api/chat`` over httpx (``FOLIO_OLLAMA_URL``, default ``http://127.0.0.1:11434``, model
``FOLIO_OLLAMA_MODEL``). Citations are emulated: the model is asked to cite ``[p.N]`` markers, which
are validated against the page text before they become citations. JSON results use Ollama's
``format`` (JSON schema) parameter.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict

log = logging.getLogger("folio.ai")

FALLBACK_BETA = "server-side-fallback-2026-07-01"
PDF_MAX_BYTES = 32 * 1024 * 1024
PDF_MAX_PAGES = 600


class AiSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FOLIO_", env_file=".env", extra="ignore")

    ai_provider: str = ""  # "" (auto: anthropic when a key is set) | anthropic | ollama | off
    ai_model: str = "claude-opus-5-5"
    ai_fast_model: str = "claude-opus-5-5"
    anthropic_api_key: str = ""  # FOLIO_ANTHROPIC_API_KEY (ANTHROPIC_API_KEY also works)
    anthropic_base_url: str = ""
    ai_fallbacks: bool = True
    ai_pdf_mode: Literal["text", "pdf"] = "text"
    ai_context_tokens: int = 600_000  # above this, BM25 retrieval picks the pages that are sent
    ai_max_output_tokens: int = 16_000
    ai_timeout: float = 600.0
    ai_max_retries: int = 2
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "llama3.1"
    ollama_num_ctx: int = 32_768
    # monthly token caps per plan (-1 = unlimited)
    ai_monthly_tokens_free: int = 0
    ai_monthly_tokens_plus: int = 200_000
    ai_monthly_tokens_pro: int = 2_000_000
    ai_monthly_tokens_max: int = 10_000_000
    # optional OpenAI-compatible text-to-speech endpoint (POST <url>/v1/audio/speech)
    tts_url: str = ""
    tts_api_key: str = ""
    tts_model: str = "tts-1"
    tts_voice_a: str = "alloy"
    tts_voice_b: str = "onyx"


ai_settings = AiSettings()

Effort = Literal["low", "medium", "high"]


# ---- errors -----------------------------------------------------------------------------------


class AiError(Exception):
    """A provider failure with a clean HTTP mapping."""

    def __init__(self, status: int, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra

    def detail(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, **self.extra}


class AiRefusal(AiError):
    def __init__(self, category: str | None, explanation: str | None) -> None:
        msg = "The AI model declined this request."
        if explanation:
            msg += f" {explanation}"
        super().__init__(422, "ai_refused", msg, category=category, explanation=explanation)


SETUP_MESSAGE = (
    "AI features are not configured on this server. Set ANTHROPIC_API_KEY (or FOLIO_ANTHROPIC_API_KEY) to use "
    "Claude, optionally FOLIO_AI_MODEL (default claude-opus-5-5); or run Ollama locally and set "
    "FOLIO_AI_PROVIDER=ollama, FOLIO_OLLAMA_URL (default http://127.0.0.1:11434) and FOLIO_OLLAMA_MODEL. "
    "Then restart AM PDF Editor."
)


def not_configured() -> AiError:
    return AiError(503, "ai_not_configured", SETUP_MESSAGE)


# ---- data types -------------------------------------------------------------------------------


@dataclass
class DocInput:
    """One document as sent to the model (only the pages in ``page_numbers``)."""

    title: str
    pages: list[str]
    page_numbers: list[int]  # 1-based page number of each entry in ``pages``
    pdf_bytes: bytes | None = None  # send the original PDF instead (all pages)
    key: dict[str, Any] = field(default_factory=dict)  # file_id / source_id ... for the caller


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0

    @property
    def total(self) -> int:
        # cache reads are billed at ~0.1x; count them at that weight against the quota
        return self.input_tokens + self.output_tokens + self.cache_write + self.cache_read // 10

    def add(self, other: Usage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read += other.cache_read
        self.cache_write += other.cache_write

    def as_dict(self) -> dict[str, int]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_input_tokens": self.cache_read,
            "cache_creation_input_tokens": self.cache_write,
            "total": self.total,
        }


@dataclass
class RawCitation:
    doc_index: int
    page: int  # 1-based page number in the original document
    cited_text: str


@dataclass
class ChatOutput:
    text: str
    segments: list[tuple[str, list[RawCitation]]]
    stop_reason: str | None
    usage: Usage
    model: str = ""


@dataclass
class ToolCall:
    name: str
    input: dict[str, Any]


TextCallback = Callable[[str], None]


def strict_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Make a JSON schema acceptable to structured outputs / strict tools.

    Every object gets ``additionalProperties: false`` and lists all of its properties as required;
    numeric / length constraints (unsupported) are removed.
    """
    drop = {
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "pattern",
        "default",
        "title",
        "uniqueItems",
    }

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            out = {k: walk(v) for k, v in node.items() if k not in drop}
            if out.get("type") == "object" or "properties" in out:
                out["type"] = "object"
                props = out.get("properties") or {}
                out["properties"] = props
                out["required"] = list(props)
                out["additionalProperties"] = False
            return out
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(schema)


def _pages_text(docs: list[DocInput]) -> str:
    """Documents as tagged plain text (for JSON tasks and the Ollama provider)."""
    parts: list[str] = []
    for i, d in enumerate(docs, 1):
        parts.append(f'<document index="{i}" title="{_attr(d.title)}">')
        for no, text in zip(d.page_numbers, d.pages, strict=False):
            parts.append(f'<page number="{no}">\n{text.strip() or "[no extractable text]"}\n</page>')
        parts.append("</document>")
    return "\n".join(parts)


def _attr(s: str) -> str:
    return s.replace('"', "'").replace("\n", " ")[:300]


FOLLOWUP_RE = re.compile(r"<followups>(.*?)(?:</followups>|$)", re.S | re.I)


def split_followups(text: str) -> tuple[str, list[str]]:
    """Strip the ``<followups>`` block the system prompt asks for; return (answer, questions)."""
    m = FOLLOWUP_RE.search(text)
    if not m:
        return text.strip(), []
    qs = []
    for line in m.group(1).splitlines():
        q = line.strip().lstrip("-*0123456789.) ").strip()
        if q:
            qs.append(q[:300])
    return (text[: m.start()] + text[m.end() :]).strip(), qs[:4]


class FollowupFilter:
    """Streaming filter that hides the trailing ``<followups>`` block from text deltas."""

    TAG = "<followups>"

    def __init__(self, emit: TextCallback) -> None:
        self.emit = emit
        self.buf = ""
        self.hidden = False

    def feed(self, chunk: str) -> None:
        if self.hidden or not chunk:
            return
        self.buf += chunk
        low = self.buf.lower()
        idx = low.find(self.TAG)
        if idx >= 0:
            if idx:
                self.emit(self.buf[:idx])
            self.buf = ""
            self.hidden = True
            return
        # keep a possible partial tag at the end
        keep = 0
        for k in range(1, len(self.TAG)):
            if low.endswith(self.TAG[:k]):
                keep = k
        out, self.buf = (self.buf[:-keep], self.buf[-keep:]) if keep else (self.buf, "")
        if out:
            self.emit(out)

    def flush(self) -> None:
        if self.buf and not self.hidden:
            self.emit(self.buf)
        self.buf = ""


# ---- provider base --------------------------------------------------------------------------


class Provider:
    name = "base"

    def model_for(self, fast: bool = False) -> str:
        raise NotImplementedError

    def chat(
        self,
        system: str,
        docs: list[DocInput],
        history: list[tuple[str, str]],
        question: str,
        *,
        effort: Effort = "medium",
        on_text: TextCallback | None = None,
        max_tokens: int | None = None,
    ) -> ChatOutput:
        raise NotImplementedError

    def json(
        self,
        system: str,
        docs: list[DocInput],
        prompt: str,
        schema: dict[str, Any],
        *,
        effort: Effort = "high",
        fast: bool = False,
        max_tokens: int | None = None,
    ) -> tuple[dict[str, Any], Usage]:
        raise NotImplementedError

    def plan(
        self, system: str, tools: list[dict[str, Any]], prompt: str, *, effort: Effort = "low"
    ) -> tuple[list[ToolCall], str, Usage]:
        raise NotImplementedError


# ---- Anthropic --------------------------------------------------------------------------------

_client_factory: Callable[[], Any] | None = None
_client: Any = None
_client_lock = threading.Lock()


def set_client_factory(factory: Callable[[], Any] | None) -> None:
    """Inject the Anthropic client (tests). ``None`` restores the real SDK client."""
    global _client_factory, _client
    with _client_lock:
        _client_factory = factory
        _client = None


def anthropic_api_key() -> str:
    return (ai_settings.anthropic_api_key or os.environ.get("ANTHROPIC_API_KEY", "")).strip()


def _anthropic_client() -> Any:
    global _client
    with _client_lock:
        if _client is not None:
            return _client
        if _client_factory is not None:
            _client = _client_factory()
            return _client
        import anthropic  # noqa: PLC0415 - optional dependency, imported on first use

        kwargs: dict[str, Any] = {
            "api_key": anthropic_api_key(),
            "timeout": ai_settings.ai_timeout,
            "max_retries": ai_settings.ai_max_retries,
        }
        if ai_settings.anthropic_base_url:
            kwargs["base_url"] = ai_settings.anthropic_base_url
        _client = anthropic.Anthropic(**kwargs)
        return _client


def _map_anthropic_error(e: Exception) -> AiError:
    try:
        import anthropic  # noqa: PLC0415
    except ImportError:  # pragma: no cover - the SDK raised it, so it is importable
        return AiError(502, "ai_error", str(e))
    if isinstance(e, anthropic.NotFoundError):
        return AiError(
            502, "ai_model_not_found", f"The AI model '{ai_settings.ai_model}' was not found. Check FOLIO_AI_MODEL."
        )
    if isinstance(e, anthropic.RateLimitError):
        retry = None
        try:
            retry = int(e.response.headers.get("retry-after", "0")) or None
        except (ValueError, AttributeError):
            retry = None
        return AiError(
            429, "ai_rate_limited", "The AI service is busy. Please try again in a moment.", retry_after=retry
        )
    if isinstance(e, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return AiError(503, "ai_auth_failed", "The AI service rejected the server's API key. Check ANTHROPIC_API_KEY.")
    if isinstance(e, anthropic.APIStatusError):
        if e.status_code == 413:
            return AiError(413, "ai_too_large", "This request is too large for the AI model.")
        if e.status_code >= 500:
            return AiError(502, "ai_upstream", "The AI service had a problem. Please try again.")
        msg = getattr(e, "message", "") or str(e)
        return AiError(502, "ai_bad_request", f"The AI service rejected the request: {msg[:300]}")
    if isinstance(e, anthropic.APIConnectionError):
        return AiError(503, "ai_unreachable", "Could not reach the AI service. Check the network connection.")
    return AiError(502, "ai_error", f"{type(e).__name__}: {e}")


def _is_sdk_error(e: Exception) -> bool:
    try:
        import anthropic  # noqa: PLC0415
    except ImportError:
        return False
    return isinstance(e, anthropic.APIError)


def _usage_of(msg: Any) -> Usage:
    u = getattr(msg, "usage", None)
    if u is None:
        return Usage()

    def g(name: str) -> int:
        v = getattr(u, name, 0)
        return int(v or 0)

    usage = Usage(g("input_tokens"), g("output_tokens"), g("cache_read_input_tokens"), g("cache_creation_input_tokens"))
    log.debug(
        "AI usage: input=%s output=%s cache_read_input_tokens=%s cache_creation_input_tokens=%s",
        usage.input_tokens,
        usage.output_tokens,
        usage.cache_read,
        usage.cache_write,
    )
    return usage


def _check_refusal(msg: Any) -> None:
    if getattr(msg, "stop_reason", None) == "refusal":
        details = getattr(msg, "stop_details", None)
        raise AiRefusal(getattr(details, "category", None), getattr(details, "explanation", None))


def _doc_blocks(docs: list[DocInput]) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for d in docs:
        if d.pdf_bytes is not None:
            source: dict[str, Any] = {
                "type": "base64",
                "media_type": "application/pdf",
                "data": base64.standard_b64encode(d.pdf_bytes).decode("ascii"),
            }
        else:
            source = {
                "type": "content",
                "content": [
                    {"type": "text", "text": (t.strip() or "[no extractable text on this page]")} for t in d.pages
                ]
                or [{"type": "text", "text": "[empty document]"}],
            }
        blocks.append(
            {"type": "document", "source": source, "title": d.title[:400] or "Document", "citations": {"enabled": True}}
        )
    if blocks:
        blocks[-1]["cache_control"] = {"type": "ephemeral"}
    return blocks


class AnthropicProvider(Provider):
    name = "anthropic"

    def model_for(self, fast: bool = False) -> str:
        return (ai_settings.ai_fast_model if fast else ai_settings.ai_model) or "claude-opus-5-5"

    def _params(
        self, system: str, messages: list[dict[str, Any]], effort: Effort, fast: bool, max_tokens: int | None
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": self.model_for(fast),
            "max_tokens": max_tokens or ai_settings.ai_max_output_tokens,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": messages,
            "output_config": {"effort": effort},
        }
        if ai_settings.ai_fallbacks:
            params["betas"] = [FALLBACK_BETA]
            params["fallbacks"] = "default"
        return params

    def _call(self, params: dict[str, Any]) -> Any:
        client = _anthropic_client()
        try:
            return client.beta.messages.create(**params)
        except Exception as e:  # noqa: BLE001 - mapped to AiError below
            if _is_sdk_error(e):
                raise _map_anthropic_error(e) from e
            raise

    def chat(self, system, docs, history, question, *, effort="medium", on_text=None, max_tokens=None):
        doc_blocks = _doc_blocks(docs)
        messages: list[dict[str, Any]] = []
        turns = list(history) + [("user", question)]
        for i, (role, text) in enumerate(turns):
            content: list[dict[str, Any]] = []
            if i == 0:
                content.extend(doc_blocks)  # stable prefix: documents first, questions after
            content.append({"type": "text", "text": text or "(empty)"})
            messages.append({"role": role, "content": content})
        if len(messages) > 2:
            # incremental cache point at the end of the previous turn
            messages[-2]["content"][-1]["cache_control"] = {"type": "ephemeral"}
        params = self._params(system, messages, effort, False, max_tokens)
        client = _anthropic_client()
        try:
            if on_text is not None:
                with client.beta.messages.stream(**params) as stream:
                    for event in stream:
                        if getattr(event, "type", None) == "text":
                            on_text(getattr(event, "text", "") or "")
                    msg = stream.get_final_message()
            else:
                msg = client.beta.messages.create(**params)
        except AiError:
            raise
        except Exception as e:  # noqa: BLE001
            if _is_sdk_error(e):
                raise _map_anthropic_error(e) from e
            raise
        _check_refusal(msg)
        usage = _usage_of(msg)
        segments: list[tuple[str, list[RawCitation]]] = []
        for block in getattr(msg, "content", None) or []:
            if getattr(block, "type", None) != "text":
                continue
            cits: list[RawCitation] = []
            for c in getattr(block, "citations", None) or []:
                rc = _raw_citation(c, docs)
                if rc is not None:
                    cits.append(rc)
            segments.append((getattr(block, "text", "") or "", cits))
        text = "".join(s for s, _ in segments)
        return ChatOutput(text, segments, getattr(msg, "stop_reason", None), usage, getattr(msg, "model", ""))

    def json(self, system, docs, prompt, schema, *, effort="high", fast=False, max_tokens=None):
        content: list[dict[str, Any]] = []
        if docs:
            content.append({"type": "text", "text": _pages_text(docs), "cache_control": {"type": "ephemeral"}})
        content.append({"type": "text", "text": prompt})
        params = self._params(system, [{"role": "user", "content": content}], effort, fast, max_tokens)
        params["output_config"] = {"effort": effort, "format": {"type": "json_schema", "schema": strict_schema(schema)}}
        client = _anthropic_client()
        try:
            # stream (long outputs) and read the final message
            with client.beta.messages.stream(**params) as stream:
                msg = stream.get_final_message()
        except AiError:
            raise
        except Exception as e:  # noqa: BLE001
            if _is_sdk_error(e):
                raise _map_anthropic_error(e) from e
            raise
        _check_refusal(msg)
        if getattr(msg, "stop_reason", None) == "max_tokens":
            raise AiError(502, "ai_truncated", "The AI response was cut off. Try a shorter length or fewer pages.")
        text = "".join(getattr(b, "text", "") or "" for b in (msg.content or []) if getattr(b, "type", None) == "text")
        try:
            data = json.loads(text)
        except ValueError as e:
            raise AiError(502, "ai_bad_output", "The AI returned malformed data. Please try again.") from e
        if not isinstance(data, dict):
            raise AiError(502, "ai_bad_output", "The AI returned malformed data. Please try again.")
        return data, _usage_of(msg)

    def plan(self, system, tools, prompt, *, effort="low"):
        params = self._params(
            system, [{"role": "user", "content": [{"type": "text", "text": prompt}]}], effort, True, 4096
        )
        params["tools"] = [{**t, "strict": True} for t in sorted(tools, key=lambda t: t["name"])]
        params["tool_choice"] = {"type": "auto"}
        msg = self._call(params)
        _check_refusal(msg)
        usage = _usage_of(msg)
        if getattr(msg, "stop_reason", None) == "max_tokens":
            raise AiError(502, "ai_truncated", "The AI plan was cut off. Try a simpler instruction.")
        calls: list[ToolCall] = []
        texts: list[str] = []
        for b in msg.content or []:
            t = getattr(b, "type", None)
            if t == "tool_use":
                inp = getattr(b, "input", None)
                if isinstance(inp, dict):
                    calls.append(ToolCall(getattr(b, "name", ""), inp))
            elif t == "text":
                texts.append(getattr(b, "text", "") or "")
        return calls, "".join(texts).strip(), usage


def _raw_citation(c: Any, docs: list[DocInput]) -> RawCitation | None:
    ctype = getattr(c, "type", None)
    di = getattr(c, "document_index", None)
    if not isinstance(di, int) or di < 0 or di >= len(docs):
        return None
    doc = docs[di]
    cited = (getattr(c, "cited_text", "") or "").strip()
    page: int | None = None
    if ctype == "content_block_location":
        bi = getattr(c, "start_block_index", None)
        if isinstance(bi, int) and 0 <= bi < len(doc.page_numbers):
            page = doc.page_numbers[bi]
    elif ctype == "page_location":
        p = getattr(c, "start_page_number", None)
        if isinstance(p, int) and p >= 1:
            page = p
    elif ctype == "char_location":
        start = getattr(c, "start_char_index", None)
        if isinstance(start, int):
            pos = 0
            for no, text in zip(doc.page_numbers, doc.pages, strict=False):
                if start < pos + len(text) + 2:
                    page = no
                    break
                pos += len(text) + 2
    if page is None:
        return None
    return RawCitation(di, page, cited)


# ---- Ollama ----------------------------------------------------------------------------------

_ollama_transport: httpx.BaseTransport | None = None


def set_ollama_transport(transport: httpx.BaseTransport | None) -> None:
    """Inject an ``httpx.MockTransport`` (tests)."""
    global _ollama_transport
    _ollama_transport = transport


MARKER_RE = re.compile(r"\[\s*(?:d(?:oc)?\.?\s*(\d+)\s*[,;]?\s*)?p(?:age)?\.?\s*(\d+)\s*\]", re.I)
_WORD_RE = re.compile(r"\w+", re.U)
_SENT_RE = re.compile(r"(?<=[.!?])\s+|\n+")

CITE_INSTRUCTIONS = (
    "\n\nCite the page that supports each claim with a marker right after the sentence: [p.N] where N is the "
    'page number from <page number="N">. When several documents are provided, use [d.D p.N] where D is the '
    "document index. Only cite pages you were given."
)


def _words(s: str) -> set[str]:
    return {w.lower() for w in _WORD_RE.findall(s) if len(w) > 2}


def _best_sentence(page_text: str, claim: str) -> tuple[str, float]:
    claim_words = _words(claim)
    if not claim_words:
        return "", 0.0
    best, score = "", 0.0
    for sent in _SENT_RE.split(page_text):
        sent = sent.strip()
        if len(sent) < 8:
            continue
        sw = _words(sent)
        if not sw:
            continue
        s = len(sw & claim_words) / max(1, min(len(sw), len(claim_words)))
        if s > score:
            best, score = sent, s
    return best[:500], score


def emulate_citations(text: str, docs: list[DocInput]) -> list[tuple[str, list[RawCitation]]]:
    """Turn ``[p.N]`` markers into validated citations (dropping markers for pages not given)."""
    segments: list[tuple[str, list[RawCitation]]] = []
    pos = 0
    pending = ""
    for m in MARKER_RE.finditer(text):
        chunk = text[pos : m.start()]
        pending += chunk
        pos = m.end()
        di = (int(m.group(1)) - 1) if m.group(1) else 0
        page = int(m.group(2))
        if 0 <= di < len(docs) and page in docs[di].page_numbers:
            page_text = docs[di].pages[docs[di].page_numbers.index(page)]
            claim = _SENT_RE.split(pending.strip())[-1] if pending.strip() else ""
            cited, score = _best_sentence(page_text, claim)
            if score >= 0.15:
                if segments and not pending.strip() and segments[-1][1]:
                    segments[-1][1].append(RawCitation(di, page, cited))
                else:
                    segments.append((pending, [RawCitation(di, page, cited)]))
                    pending = ""
                continue
        # invalid marker: drop it, keep the text
    pending += text[pos:]
    if pending:
        segments.append((pending, []))
    return segments


class OllamaProvider(Provider):
    name = "ollama"

    def model_for(self, fast: bool = False) -> str:
        return ai_settings.ollama_model

    def _client(self) -> httpx.Client:
        return httpx.Client(
            base_url=ai_settings.ollama_url.rstrip("/"), timeout=ai_settings.ai_timeout, transport=_ollama_transport
        )

    def _post(self, body: dict[str, Any], on_chunk: TextCallback | None = None) -> dict[str, Any]:
        body = {**body, "model": self.model_for(), "options": {"num_ctx": ai_settings.ollama_num_ctx}}
        try:
            with self._client() as c:
                if on_chunk is None:
                    r = c.post("/api/chat", json={**body, "stream": False})
                    self._raise_for(r)
                    return r.json()
                final: dict[str, Any] = {}
                parts: list[str] = []
                with c.stream("POST", "/api/chat", json={**body, "stream": True}) as r:
                    if r.status_code >= 400:
                        r.read()
                        self._raise_for(r)
                    for line in r.iter_lines():
                        if not line.strip():
                            continue
                        try:
                            ev = json.loads(line)
                        except ValueError:
                            continue
                        piece = (ev.get("message") or {}).get("content") or ""
                        if piece:
                            parts.append(piece)
                            on_chunk(piece)
                        if ev.get("done"):
                            final = ev
                final["message"] = {"role": "assistant", "content": "".join(parts)}
                return final
        except httpx.HTTPError as e:
            raise AiError(
                503, "ai_unreachable", f"Could not reach Ollama at {ai_settings.ollama_url}. Is it running?"
            ) from e

    @staticmethod
    def _raise_for(r: httpx.Response) -> None:
        if r.status_code == 404:
            raise AiError(
                502,
                "ai_model_not_found",
                f"Ollama does not have the model '{ai_settings.ollama_model}'. Run: ollama pull "
                f"{ai_settings.ollama_model}",
            )
        if r.status_code >= 400:
            raise AiError(502, "ai_upstream", f"Ollama error {r.status_code}: {r.text[:200]}")

    @staticmethod
    def _usage(resp: dict[str, Any]) -> Usage:
        return Usage(int(resp.get("prompt_eval_count") or 0), int(resp.get("eval_count") or 0))

    def chat(self, system, docs, history, question, *, effort="medium", on_text=None, max_tokens=None):
        msgs: list[dict[str, str]] = [{"role": "system", "content": system + CITE_INSTRUCTIONS}]
        turns = list(history) + [("user", question)]
        for i, (role, text) in enumerate(turns):
            if i == 0 and docs:
                text = _pages_text(docs) + "\n\n" + text
            msgs.append({"role": role, "content": text})
        resp = self._post({"messages": msgs}, on_text)
        text = (resp.get("message") or {}).get("content") or ""
        segments = emulate_citations(text, docs)
        clean = "".join(s for s, _ in segments)
        stop = "max_tokens" if resp.get("done_reason") == "length" else "end_turn"
        return ChatOutput(clean, segments, stop, self._usage(resp), self.model_for())

    def json(self, system, docs, prompt, schema, *, effort="high", fast=False, max_tokens=None):
        user = (_pages_text(docs) + "\n\n" if docs else "") + prompt + "\n\nAnswer with JSON only."
        resp = self._post(
            {
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "format": strict_schema(schema),
            }
        )
        text = (resp.get("message") or {}).get("content") or ""
        try:
            data = json.loads(text)
        except ValueError as e:
            raise AiError(502, "ai_bad_output", "The local model returned malformed JSON. Please try again.") from e
        if not isinstance(data, dict):
            raise AiError(502, "ai_bad_output", "The local model returned malformed JSON. Please try again.")
        return data, self._usage(resp)

    def plan(self, system, tools, prompt, *, effort="low"):
        names = [t["name"] for t in tools]
        schema = {
            "type": "object",
            "properties": {
                "explanation": {"type": "string"},
                "steps": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"tool": {"type": "string", "enum": names}, "arguments": {"type": "object"}},
                        "required": ["tool", "arguments"],
                    },
                },
            },
            "required": ["explanation", "steps"],
        }
        catalog = "\n".join(
            f"- {t['name']}: {t['description']} Arguments schema: {json.dumps(t['input_schema'], sort_keys=True)}"
            for t in tools
        )
        user = f"Available tools:\n{catalog}\n\n{prompt}\n\nReturn the steps as JSON."
        resp = self._post(
            {"messages": [{"role": "system", "content": system}, {"role": "user", "content": user}], "format": schema}
        )
        try:
            data = json.loads((resp.get("message") or {}).get("content") or "{}")
        except ValueError as e:
            raise AiError(502, "ai_bad_output", "The local model returned a malformed plan.") from e
        calls = [
            ToolCall(str(s.get("tool")), s.get("arguments") if isinstance(s.get("arguments"), dict) else {})
            for s in (data.get("steps") or [])
            if isinstance(s, dict)
        ]
        return calls, str(data.get("explanation") or ""), self._usage(resp)


# ---- selection --------------------------------------------------------------------------------


def provider_name() -> str | None:
    """The active provider, or None when AI is not configured."""
    p = (ai_settings.ai_provider or "").strip().lower()
    if p in ("off", "none", "disabled"):
        return None
    if p == "ollama":
        return "ollama"
    if p in ("", "anthropic", "claude"):
        if _client_factory is not None or anthropic_api_key():
            return "anthropic"
        return None
    return None


def get_provider() -> Provider:
    name = provider_name()
    if name == "anthropic":
        return AnthropicProvider()
    if name == "ollama":
        return OllamaProvider()
    raise not_configured()
