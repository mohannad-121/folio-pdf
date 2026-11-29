"""Document text for the AI features: sha256 keys, cached page text, BM25 retrieval, citation rects.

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

    @property
    def chars(self) -> int:
        return sum(len(p) for p in self.pages)


def load_file(file_id: str, password: str | None = None) -> LoadedDoc:
    sf = store.get(file_id)
    head = sf.fs_path.open("rb").read(1024)
    if b"%PDF" not in head:
        raise HTTPException(status_code=400, detail=f"{sf.name} is not a PDF")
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
