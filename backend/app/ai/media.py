"""Optional server-side audio for audio overviews (an OpenAI-compatible ``/v1/audio/speech`` API).

The browser plays scripts with the Web Speech API by default. When ``FOLIO_TTS_URL`` is set (e.g. a
local Kokoro / Piper / OpenAI-compatible server), ``POST /api/ai/audio-overview/render`` renders each
line with the configured voice for host A / B and concatenates the MP3 frames into one file. The
URL is operator configuration (it may be a localhost service), so it is not SSRF-filtered; nothing
user-supplied is ever used as a URL here.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx

from .providers import AiError, ai_settings

_tts_transport: httpx.BaseTransport | None = None


def set_tts_transport(transport: httpx.BaseTransport | None) -> None:
    global _tts_transport
    _tts_transport = transport


def tts_enabled() -> bool:
    return bool(ai_settings.tts_url.strip())


def render_mp3(lines: list[dict[str, Any]], speed: float, progress: Callable[[float, str], None]) -> bytes:
    if not tts_enabled():
        raise AiError(503, "tts_not_configured", "Server-side audio is not configured (FOLIO_TTS_URL).")
    base = ai_settings.tts_url.rstrip("/")
    url = base if base.endswith("/audio/speech") else f"{base}/v1/audio/speech"
    headers = {"Authorization": f"Bearer {ai_settings.tts_api_key}"} if ai_settings.tts_api_key else {}
    out = bytearray()
    try:
        with httpx.Client(timeout=120, transport=_tts_transport, headers=headers) as c:
            for i, ln in enumerate(lines):
                text = str(ln.get("text") or "").strip()
                if not text:
                    continue
                voice = ai_settings.tts_voice_b if ln.get("speaker") == "B" else ai_settings.tts_voice_a
                r = c.post(
                    url,
                    json={
                        "model": ai_settings.tts_model,
                        "input": text[:4000],
                        "voice": voice,
                        "response_format": "mp3",
                        "speed": speed,
                    },
                )
                if r.status_code >= 400:
                    raise AiError(502, "tts_failed", f"The speech server returned {r.status_code}.")
                data = r.content
                if data[:3] == b"ID3" and out:  # drop repeated ID3 headers between segments
                    size = (
                        ((data[6] & 0x7F) << 21) | ((data[7] & 0x7F) << 14) | ((data[8] & 0x7F) << 7) | (data[9] & 0x7F)
                    )
                    data = data[10 + size :]
                out += data
                progress((i + 1) / max(1, len(lines)), f"Rendering audio ({i + 1}/{len(lines)})")
    except httpx.HTTPError as e:
        raise AiError(503, "tts_unreachable", "Could not reach the speech server (FOLIO_TTS_URL).") from e
    if not out:
        raise AiError(400, "tts_empty", "The script has no text to speak.")
    return bytes(out)
