"""Document text for the AI features: sha256 keys, cached page text, BM25 retrieval, citation rects.

Transcripts (.vtt, .srt, .txt, .md, .docx) are loaded as pseudo-pages of speaker turns; see
:func:`load_transcript`.

Page text is extracted once per PDF (keyed by its sha256) and cached as JSON under
``<data_dir>/ai/cache/<sha>.json`` so repeated questions do not re-parse the file. When the text of
everything selected for one request would exceed ``FOLIO_AI_CONTEXT_TOKENS`` (estimated at
4 characters per token), a small BM25 index over the pages picks the most relevant ones for the
question and only those are sent; the response says so.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pymupdf
from fastapi import HTTPException

from ..config import settings
from ..storage import store
from .providers import PDF_MAX_BYTES, PDF_MAX_PAGES, DocInput, ai_settings

CHARS_PER_TOKEN = 4
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_TOKEN_RE = re.compile(r"\w+", re.U)


def ai_dir() -> Path:
    d = settings.data_dir / "ai"
    d.mkdir(parents=True, exist_ok=True)
    return d


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def extract_pages(path: Path, password: str | None = None) -> list[str]:
    try:
        doc = pymupdf.open(path)
    except Exception as e:  # noqa: BLE001 - PyMuPDF raises several types for broken files
        raise HTTPException(status_code=400, detail="The file is not a readable PDF") from e
    try:
        if doc.needs_pass and not doc.authenticate(password or ""):
            raise HTTPException(status_code=400, detail="This PDF is password protected; provide its password")
        return [page.get_text("text", sort=True) for page in doc]
    finally:
        doc.close()


def cached_pages(path: Path, sha: str, password: str | None = None) -> list[str]:
    if not _SHA_RE.fullmatch(sha):
        raise ValueError("bad sha")
    cache = ai_dir() / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / f"{sha}.json"
    if target.exists():
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [str(x) for x in data]
        except (OSError, ValueError):
            pass
    pages = extract_pages(path, password)
    try:
        target.write_text(json.dumps(pages), encoding="utf-8")
    except OSError:
        pass
    return pages


@dataclass
class LoadedDoc:
    """One source document of a request."""

    title: str
    pages: list[str]
    sha: str
    file_id: str | None = None  # upload store id (for the viewer link / rects)
    path: Path | None = None  # PDF on disk (rects, PDF mode)
    key: dict[str, Any] = field(default_factory=dict)
    # transcripts: [{turn, page, speaker, start, timestamp, text}] (see load_transcript)
    turns: list[dict[str, Any]] | None = None

    @property
    def chars(self) -> int:
        return sum(len(p) for p in self.pages)


def load_file(file_id: str, password: str | None = None, *, transcripts: bool = True) -> LoadedDoc:
    """A PDF from the upload store, or (``transcripts``) a .vtt/.srt/.txt/.md/.docx transcript."""
    sf = store.get(file_id)
    with sf.fs_path.open("rb") as fh:
        head = fh.read(1024)
    if b"%PDF" not in head:
        if transcripts and is_transcript_name(sf.name):
            return load_transcript(file_id)
        raise HTTPException(
            status_code=400,
            detail=f"{sf.name} is not a PDF"
            + (" or a transcript (.vtt, .srt, .txt, .md, .docx)" if transcripts else ""),
        )
    sha = file_sha256(sf.fs_path)
    pages = cached_pages(sf.fs_path, sha, password)
    return LoadedDoc(sf.name, pages, sha, file_id=file_id, path=sf.fs_path, key={"file_id": file_id})


def combined_sha(shas: list[str]) -> str:
    if len(shas) == 1:
        return shas[0]
    return hashlib.sha256(",".join(sorted(shas)).encode()).hexdigest()


# ---- BM25 -------------------------------------------------------------------------------------


def tokenize(text: str) -> list[str]:
    return [t.lower() for t in _TOKEN_RE.findall(text) if len(t) > 1]


class BM25:
    def __init__(self, corpus: list[str], k1: float = 1.5, b: float = 0.75) -> None:
        self.k1, self.b = k1, b
        self.docs = [Counter(tokenize(t)) for t in corpus]
        self.lens = [sum(c.values()) for c in self.docs]
        self.avg = (sum(self.lens) / len(self.lens)) if self.lens else 0.0
        df: Counter[str] = Counter()
        for c in self.docs:
            df.update(c.keys())
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def scores(self, query: str) -> list[float]:
        q = tokenize(query)
        out: list[float] = []
        for c, ln in zip(self.docs, self.lens, strict=True):
            s = 0.0
            for t in q:
                f = c.get(t, 0)
                if not f:
                    continue
                denom = f + self.k1 * (1 - self.b + self.b * (ln / self.avg if self.avg else 0))
                s += self.idf.get(t, 0.0) * f * (self.k1 + 1) / denom
            out.append(s)
        return out


@dataclass
class Prepared:
    docs: list[DocInput]
    retrieval: dict[str, Any] | None  # set when only some pages were sent


def prepare(loaded: list[LoadedDoc], query: str, budget_tokens: int | None = None) -> Prepared:
    """Build the :class:`DocInput` list, retrieving pages with BM25 when over budget."""
    budget = budget_tokens or ai_settings.ai_context_tokens
    total_chars = sum(d.chars for d in loaded)
    if total_chars // CHARS_PER_TOKEN <= budget:
        docs = []
        for di, d in enumerate(loaded):
            pdf_bytes = None
            if ai_settings.ai_pdf_mode == "pdf" and d.path is not None and len(d.pages) <= PDF_MAX_PAGES:
                size = d.path.stat().st_size
                if size <= PDF_MAX_BYTES:
                    pdf_bytes = d.path.read_bytes()
            docs.append(
                DocInput(d.title, list(d.pages), list(range(1, len(d.pages) + 1)), pdf_bytes, {**d.key, "_di": di})
            )
        return Prepared(docs, None)
    # retrieval over every page of every document
    flat: list[tuple[int, int, str]] = [(di, pi, t) for di, d in enumerate(loaded) for pi, t in enumerate(d.pages)]
    bm = BM25([t for _, _, t in flat])
    scores = bm.scores(query)
    order = sorted(range(len(flat)), key=lambda i: (-scores[i], i))
    chosen: set[int] = set()
    used = 0
    limit = budget * CHARS_PER_TOKEN
    for i in order:
        n = len(flat[i][2])
        if used + n > limit:
            continue
        chosen.add(i)
        used += n
    if not chosen and flat:
        chosen.add(order[0])
    docs = []
    pages_sent = 0
    for di, d in enumerate(loaded):
        idx = sorted(flat[i][1] for i in chosen if flat[i][0] == di)
        if not idx:
            continue
        pages_sent += len(idx)
        docs.append(DocInput(d.title, [d.pages[p] for p in idx], [p + 1 for p in idx], None, {**d.key, "_di": di}))
    total_pages = sum(len(d.pages) for d in loaded)
    return Prepared(
        docs,
        {
            "used": True,
            "pages_sent": pages_sent,
            "total_pages": total_pages,
            "note": (
                f"This document set is too large to read at once, so the {pages_sent} most relevant of "
                f"{total_pages} pages were used to answer."
            ),
        },
    )


# ---- citations -> rects ---------------------------------------------------------------------


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def find_rects(path: Path | None, page_no: int, cited: str, limit: int = 40) -> list[list[float]]:
    """Rectangles of ``cited`` on page ``page_no`` (1-based), best effort."""
    if path is None or not cited.strip():
        return []
    try:
        doc = pymupdf.open(path)
    except Exception:  # noqa: BLE001
        return []
    try:
        if page_no < 1 or page_no > doc.page_count or doc.needs_pass:
            return []
        page = doc[page_no - 1]
        text = _norm(cited)
        candidates = [text]
        if len(text) > 80:
            candidates += [text[:80], text[-80:]]
        lines = [ln.strip() for ln in cited.splitlines() if len(ln.strip()) > 3]
        rects: list[pymupdf.Rect] = []
        for cand in candidates:
            try:
                rects = page.search_for(cand)
            except Exception:  # noqa: BLE001
                rects = []
            if rects:
                break
        if not rects and len(lines) > 1:
            for ln in lines[:limit]:
                try:
                    rects.extend(page.search_for(ln)[:2])
                except Exception:  # noqa: BLE001
                    continue
        return [[round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2)] for r in rects[:limit]]
    finally:
        doc.close()


# ---- transcripts ----------------------------------------------------------------------------

TRANSCRIPT_EXTS = (".vtt", ".srt", ".txt", ".md", ".markdown", ".docx")
MAX_TRANSCRIPT_BYTES = 20 * 1024 * 1024
MAX_TURN_CHARS = 3000

_CUE_TIME = r"(?:(\d{1,2}):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?"
_CUE_RE = re.compile(rf"^\s*{_CUE_TIME}\s*-->\s*{_CUE_TIME}")
_VOICE_RE = re.compile(r"<v(?:\.[\w.\-]+)?\s+([^>]{1,80})>", re.I)
_TAG_RE = re.compile(r"</?[^>]{1,80}>")
_SPEAKER_RE = re.compile(r"^([A-ZÀ-ɏ][\wÀ-ɏ .'\-]{0,40}?)\s*:\s+(\S.*)$")
_LINE_TS_RE = re.compile(r"^\s*[\[(]?((?:\d{1,2}:)?\d{1,2}:\d{2})(?:[.,]\d{1,3})?[\])]?\s*(?:[-–|]\s*)?(.*)$")


def _seconds(h: str | None, m: str, s: str) -> int:
    return int(h or 0) * 3600 + int(m) * 60 + int(s)


def fmt_ts(seconds: int | None) -> str | None:
    if seconds is None:
        return None
    h, rem = divmod(max(0, int(seconds)), 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def _clean_cue(text: str) -> tuple[str | None, str]:
    speaker = None
    m = _VOICE_RE.search(text)
    if m:
        speaker = m.group(1).strip()
    text = _TAG_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    if speaker is None:
        sm = _SPEAKER_RE.match(text)
        if sm:
            speaker, text = sm.group(1).strip(), sm.group(2).strip()
    return speaker, text


def parse_cues(raw: str) -> list[dict[str, Any]]:
    """Cues of a WebVTT or SubRip file: ``[{start, end, speaker, text}]`` (seconds)."""
    raw = raw.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿")
    cues: list[dict[str, Any]] = []
    for block in re.split(r"\n\s*\n", raw):
        lines = [ln for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        head = lines[0].strip()
        if head.startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            continue
        timing_idx = next((i for i, ln in enumerate(lines[:3]) if _CUE_RE.match(ln)), None)
        if timing_idx is None:
            continue
        m = _CUE_RE.match(lines[timing_idx])
        assert m is not None
        start = _seconds(m.group(1), m.group(2), m.group(3))
        end = _seconds(m.group(5), m.group(6), m.group(7))
        speaker, text = _clean_cue(" ".join(lines[timing_idx + 1 :]))
        if text:
            cues.append({"start": start, "end": end, "speaker": speaker, "text": text})
    return cues


def cues_to_turns(cues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge consecutive cues of the same (named) speaker into speaker turns."""
    turns: list[dict[str, Any]] = []
    for c in cues:
        last = turns[-1] if turns else None
        if (
            last is not None
            and c["speaker"]
            and c["speaker"] == last["speaker"]
            and len(last["text"]) + len(c["text"]) < MAX_TURN_CHARS
        ):
            last["text"] += " " + c["text"]
            last["end"] = c["end"]
            continue
        turns.append(dict(c))
    return turns


def text_to_turns(text: str) -> list[dict[str, Any]]:
    """Speaker turns from a plain-text transcript ("[00:01:02] Ada: ..." or "Ada: ..." lines).

    Returns [] when the text does not look like a transcript (fewer than two speaker lines).
    """
    turns: list[dict[str, Any]] = []
    matched = 0
    pending_ts: int | None = None
    for raw_line in text.replace("\r\n", "\n").split("\n"):
        line = raw_line.strip().lstrip("-*> ").strip()
        if not line:
            continue
        ts: int | None = None
        m = _LINE_TS_RE.match(line)
        if m and m.group(1):
            parts = m.group(1).split(":")
            h, mm, ss = parts if len(parts) == 3 else [None, *parts]
            ts = _seconds(h, mm, ss)
            line = m.group(2).strip()
            if not line:  # a timestamp on its own line belongs to the next turn
                pending_ts = ts
                continue
        sm = _SPEAKER_RE.match(line.replace("**", ""))
        if sm:
            matched += 1
            turns.append(
                {
                    "start": ts if ts is not None else pending_ts,
                    "end": None,
                    "speaker": sm.group(1).strip(),
                    "text": sm.group(2).strip(),
                }
            )
            pending_ts = None
        elif turns:
            turns[-1]["text"] += " " + line
        else:
            turns.append({"start": ts if ts is not None else pending_ts, "end": None, "speaker": None, "text": line})
            pending_ts = None
    if matched < 2:
        return []
    return turns


def _turn_line(t: dict[str, Any]) -> str:
    ts = fmt_ts(t.get("start"))
    who = f"{t['speaker']}: " if t.get("speaker") else ""
    return (f"[{ts}] " if ts else "") + who + t["text"]


def _docx_text(path: Path) -> str:
    import docx  # noqa: PLC0415 - python-docx

    try:
        d = docx.Document(str(path))
    except Exception as e:  # noqa: BLE001 - python-docx raises several types for broken files
        raise HTTPException(status_code=400, detail="The file is not a readable Word document") from e
    parts = [p.text for p in d.paragraphs]
    for table in d.tables:
        for row in table.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells))
    return "\n".join(parts)


def is_transcript_name(name: str) -> bool:
    return name.lower().endswith(TRANSCRIPT_EXTS)


def transcript_turns(name: str, path: Path) -> tuple[list[dict[str, Any]], str]:
    """``(turns, plain_text)`` of a transcript or text file (turns may be [] for plain text)."""
    if path.stat().st_size > MAX_TRANSCRIPT_BYTES:
        raise HTTPException(status_code=413, detail="Transcripts must be smaller than 20 MB")
    low = name.lower()
    if low.endswith(".docx"):
        text = _docx_text(path)
        return text_to_turns(text), text
    raw = path.read_bytes().decode("utf-8", errors="replace")
    if low.endswith((".vtt", ".srt")):
        turns = cues_to_turns(parse_cues(raw))
        if not turns:
            raise HTTPException(status_code=400, detail=f"{name} has no subtitle cues")
        return turns, "\n\n".join(_turn_line(t) for t in turns)
    return text_to_turns(raw), raw


def load_transcript(file_id: str) -> LoadedDoc:
    """A transcript (.vtt / .srt / .txt / .md / .docx) as pseudo-pages of speaker turns.

    VTT / SRT cues (and "Speaker: text" lines in text and Word files) become speaker turns with
    timestamps, rendered one per paragraph as ``[hh:mm:ss] Speaker: text`` and split into pseudo-pages
    with :func:`app.ai.spaces.paginate`. ``LoadedDoc.turns`` records the page of every turn so
    citations can carry ``{turn, timestamp, speaker}`` instead of a page.
    """
    from .spaces import paginate  # noqa: PLC0415 - spaces imports this module

    sf = store.get(file_id)
    if not is_transcript_name(sf.name):
        raise HTTPException(status_code=400, detail=f"{sf.name} is not a transcript (.vtt, .srt, .txt, .md, .docx)")
    turns, text = transcript_turns(sf.name, sf.fs_path)
    if turns:
        body = "\n\n".join(_turn_line(t) for t in turns)
    else:
        body = text
    pages = paginate(body)
    if not pages:
        raise HTTPException(status_code=400, detail=f"{sf.name} has no text")
    # page of every turn: walk the pages in order looking for each turn's opening words
    out_turns: list[dict[str, Any]] = []
    pi = 0
    for n, t in enumerate(turns, 1):
        probe = _turn_line(t)[:80]
        while pi < len(pages) - 1 and probe not in pages[pi]:
            pi += 1
        out_turns.append(
            {
                "turn": n,
                "page": pi + 1,
                "speaker": t.get("speaker"),
                "start": t.get("start"),
                "timestamp": fmt_ts(t.get("start")),
                "text": t["text"],
            }
        )
    sha = file_sha256(sf.fs_path)
    return LoadedDoc(
        sf.name,
        pages,
        sha,
        file_id=file_id,
        path=None,
        key={"file_id": file_id, "kind": "transcript"},
        turns=out_turns or None,
    )


def turn_for(ld: LoadedDoc, page: int, cited: str) -> dict[str, Any] | None:
    """The transcript turn a citation on pseudo-page ``page`` quotes (best effort)."""
    if not ld.turns:
        return None
    on_page = [t for t in ld.turns if t["page"] == page]
    if not on_page:
        return None
    q = _norm(cited).lower()
    for t in on_page:
        if q and (q[:120] in _norm(t["text"]).lower() or _norm(t["text"]).lower()[:120] in q):
            return t
    words = set(tokenize(q))
    if words:
        best = max(on_page, key=lambda t: len(words & set(tokenize(t["text"]))))
        if words & set(tokenize(best["text"])):
            return best
    return on_page[0]


def page_timestamps(ld: LoadedDoc) -> dict[int, str]:
    """First timestamp on every pseudo-page of a transcript."""
    out: dict[int, str] = {}
    for t in ld.turns or []:
        if t.get("timestamp") and t["page"] not in out:
            out[t["page"]] = t["timestamp"]
    return out
