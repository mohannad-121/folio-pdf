"""Font matching for edited text.

When edited text has to be written in "the same font" as the original, three sources are tried in
order (see :func:`match_font`):

1. The document's own embedded font program (:class:`EmbeddedFonts`). Subset fonts usually have no
   Unicode cmap; one is rebuilt from the characters the document already shows in that font, so
   ``has_glyph`` works on them. A subset only holds the glyphs the document used, so new characters
   are often missing.
2. An installed copy of the same typeface. The subset prefix (``ABCDEF+``) is stripped and the
   PostScript name is mapped to a family and style (``TimesNewRomanPS-BoldItalicMT`` -> Times New
   Roman, bold, italic). ``fc-match`` answers when fontconfig is installed; otherwise the usual font
   folders (``C:\\Windows\\Fonts``, ``/Library/Fonts``, ``/usr/share/fonts`` ...) are scanned once into
   an index keyed by PostScript name and by family/bold/italic (cached in ``data_dir/fontmatch``).
3. The bundled Noto families (shipped with OCRmyPDF / pymupdf-fonts, or installed system-wide),
   used for Noto originals and for text the base-14 fonts cannot draw.

Only then the caller falls back to the closest base-14 font (:func:`base14_for`).

Paths never come from the client: bundled fonts are addressed by an id from :func:`bundled_fonts`.
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pymupdf
from pydantic_settings import BaseSettings, SettingsConfigDict

log = logging.getLogger("folio.fontmatch")


class FontMatchSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FOLIO_", env_file=".env", extra="ignore")

    # extra folders to scan for installed fonts (os.pathsep separated)
    fontmatch_dirs: str = ""
    # use fontconfig's fc-match when it is on PATH
    fontmatch_fc: bool = True
    # scan the system font folders at all (off: only fc-match / bundled fonts)
    fontmatch_scan: bool = True
    # extra folder holding Noto fonts to offer as "bundled"
    fontmatch_noto_dir: str = ""


fm_settings = FontMatchSettings()

FONT_EXTS = {".ttf", ".otf", ".ttc", ".otc"}
MAX_FONT_FILES = 6000
MAX_FONT_BYTES = 60 * 1024 * 1024
INDEX_VERSION = 2

# Font programs PyMuPDF can re-embed for new text (Type 1 and Type 3 fonts are not reused).
REUSABLE_FONT_EXTS = {"ttf", "otf", "cff"}
_SUBSET_PREFIX = re.compile(r"^[A-Z]{6}\+")


# ---- names ----------------------------------------------------------------------------------


def strip_subset(name: str | None) -> str:
    """``ABCDEF+ArialMT`` -> ``ArialMT``."""
    return _SUBSET_PREFIX.sub("", name or "")


def is_subset(name: str | None) -> bool:
    return bool(_SUBSET_PREFIX.match(name or ""))


def key_of(name: str | None) -> str:
    """Lookup key of a family / PostScript name: lower-case letters and digits only."""
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


_BOLD_WORDS = ("bold", "black", "heavy", "semibold", "demibold", "demi", "extrabold", "ultrabold")
_ITALIC_WORDS = ("italic", "oblique", "slanted", "inclined")
# style words that are not part of the family name
_STYLE_TOKENS = re.compile(
    r"(?i)(ultra|extra|semi|demi)?(bold|black|heavy|light|thin|medium|regular|book|normal|"
    r"italic|oblique|slanted|condensed|narrow|cond|plain|it|bd|bdit|bi|md|lt|rg)$"
)
# vendor suffixes on PostScript names
_PS_SUFFIX = re.compile(r"(?i)(mt|ps|psmt|std|pro|lt|ot|tt)$")

# families that are commonly substituted for each other (key -> alternatives, best first)
FAMILY_ALIASES: dict[str, tuple[str, ...]] = {
    "helvetica": ("arial", "liberationsans", "nimbussans", "nimbussansl", "texgyreheros", "arimo"),
    "helveticaneue": ("helvetica", "arial", "liberationsans", "nimbussans"),
    "arial": ("liberationsans", "arimo", "helvetica", "nimbussans"),
    "times": ("timesnewroman", "liberationserif", "tinos", "nimbusroman", "nimbusromanno9l", "texgyretermes"),
    "timesroman": ("timesnewroman", "liberationserif", "tinos", "nimbusroman"),
    "timesnewroman": ("liberationserif", "tinos", "times", "nimbusroman"),
    "courier": ("couriernew", "liberationmono", "cousine", "nimbusmono", "nimbusmonops"),
    "couriernew": ("liberationmono", "cousine", "courier", "nimbusmono"),
    "calibri": ("carlito",),
    "cambria": ("caladea",),
    "symbol": ("symbolneu",),
}


@dataclass(frozen=True)
class FontStyle:
    """Family and style parsed from a (PostScript) font name."""

    ps_name: str  # without subset prefix
    family: str  # human family name ("Times New Roman")
    bold: bool
    italic: bool

    @property
    def key(self) -> str:
        return key_of(self.family)


def _split_camel(s: str) -> str:
    s = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", s)
    s = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def parse_ps_name(name: str | None, flags: int = 0) -> FontStyle:
    """Family / bold / italic of a PDF font name (``ABCDEF+TimesNewRomanPS-BoldItalicMT``).

    ``flags`` are MuPDF span flags (bold 16, italic 2) and add to what the name says."""
    ps = strip_subset(name).strip()
    low = ps.lower()
    bold = bool(flags & 16) or any(w in low for w in _BOLD_WORDS)
    italic = bool(flags & 2) or any(w in low for w in _ITALIC_WORDS)
    base = re.split(r"[-,]", ps, maxsplit=1)[0] if ps else ""
    if not base:
        return FontStyle(ps, "", bold, italic)
    # "ArialMT", "TimesNewRomanPSMT", "Arial-BoldMT": drop vendor suffixes
    for _ in range(2):
        stripped = _PS_SUFFIX.sub("", base)
        if len(stripped) >= 3:
            base = stripped
    # "ArialBold", "CalibriLight" written without a dash: drop trailing style words
    for _ in range(3):
        stripped = _STYLE_TOKENS.sub("", base)
        if len(stripped) >= 3 and stripped != base:
            base = stripped
        else:
            break
    return FontStyle(ps, _split_camel(base), bold, italic)


def base14_for(name: str | None, flags: int = 0) -> str:
    """Closest base-14 font (PyMuPDF short name) to a span: family from flags/name, plus bold and italic."""
    low = strip_subset(name).lower()
    bold = bool(flags & 16) or any(k in low for k in ("bold", "black", "heavy", "semibold"))
    italic = bool(flags & 2) or "italic" in low or "oblique" in low
    mono = bool(flags & 8) or any(k in low for k in ("mono", "courier", "consol", "menlo"))
    serif = bool(flags & 4) or any(k in low for k in ("times", "georgia", "garamond", "cambria", "book", "serif"))
    if "sans" in low:
        serif = False
    if mono:
        family = ("cour", "cobo", "coit", "cobi")
    elif serif:
        family = ("tiro", "tibo", "tiit", "tibi")
    else:
        family = ("helv", "hebo", "heit", "hebi")
    return family[(1 if bold else 0) + (2 if italic else 0)]


# ---- installed fonts --------------------------------------------------------------------------


@dataclass
class FontFile:
    path: str
    family: str
    bold: bool
    italic: bool
    ps_name: str = ""
    index: int = 0  # face number inside a .ttc collection
    source: str = "system"  # system | fc-match | noto

    def load(self) -> pymupdf.Font:
        return _load_font_file(self.path, self.index)


_font_cache: dict[tuple[str, int], pymupdf.Font] = {}
_font_cache_lock = threading.Lock()


def _load_font_file(path: str, index: int = 0) -> pymupdf.Font:
    key = (path, index)
    with _font_cache_lock:
        f = _font_cache.get(key)
        if f is None:
            if len(_font_cache) > 64:
                _font_cache.clear()
            # a collection face is loaded from its own buffer so the index is honoured
            if index:
                f = _ttc_face(Path(path).read_bytes(), index)
            else:
                f = pymupdf.Font(fontfile=path)
            _font_cache[key] = f
        return f


def _ttc_face(data: bytes, index: int) -> pymupdf.Font:
    """One face of a TrueType collection as a standalone font program."""
    from fontTools.ttLib import TTFont

    tt = TTFont(io.BytesIO(data), fontNumber=index, lazy=False)
    out = io.BytesIO()
    tt.save(out)
    return pymupdf.Font(fontbuffer=out.getvalue())


def font_program(ff: FontFile) -> bytes:
    """The font program of ``ff`` (one face) for ``insert_font(fontbuffer=...)``."""
    return ff.load().buffer


def system_font_dirs() -> list[Path]:
    dirs: list[Path] = []
    for d in (fm_settings.fontmatch_dirs or "").split(os.pathsep):
        if d.strip():
            dirs.append(Path(d.strip()))
    if sys.platform.startswith("win"):
        dirs.append(Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts")
        local = os.environ.get("LOCALAPPDATA")
        if local:
            dirs.append(Path(local) / "Microsoft" / "Windows" / "Fonts")
    elif sys.platform == "darwin":
        dirs += [Path("/System/Library/Fonts"), Path("/Library/Fonts"), Path.home() / "Library" / "Fonts"]
    else:
        dirs += [
            Path("/usr/share/fonts"),
            Path("/usr/local/share/fonts"),
            Path.home() / ".fonts",
            Path.home() / ".local/share/fonts",
        ]
    out, seen = [], set()
    for d in dirs:
        try:
            r = d.resolve()
        except OSError:
            continue
        if r not in seen and r.is_dir():
            seen.add(r)
            out.append(r)
    return out


def _iter_font_files(dirs: list[Path]):
    count = 0
    for base in dirs:
        for root, _dirs, files in os.walk(base):
            for fn in files:
                if Path(fn).suffix.lower() not in FONT_EXTS:
                    continue
                yield Path(root) / fn
                count += 1
                if count >= MAX_FONT_FILES:
                    return


def _describe(path: Path) -> list[dict[str, Any]]:
    """Family / style / PostScript name of every face in a font file (fontTools, name + OS/2 tables)."""
    from fontTools.ttLib import TTCollection, TTFont

    faces: list[TTFont] = []
    try:
        if path.suffix.lower() in (".ttc", ".otc"):
            faces = list(TTCollection(str(path), lazy=True).fonts)
        else:
            faces = [TTFont(str(path), lazy=True, fontNumber=0)]
    except Exception:  # noqa: BLE001 - not a font / damaged
        return []
    out = []
    for i, tt in enumerate(faces):
        try:
            name = tt["name"]

            def get(nid: int, _name=name) -> str:
                rec = _name.getDebugName(nid)
                return str(rec or "")

            family = get(16) or get(1)
            sub = (get(17) or get(2)).lower()
            ps = get(6)
            bold = "bold" in sub or "black" in sub or "heavy" in sub
            italic = "italic" in sub or "oblique" in sub
            if "OS/2" in tt:
                sel = int(getattr(tt["OS/2"], "fsSelection", 0))
                bold = bold or bool(sel & 0x20)
                italic = italic or bool(sel & 0x01)
            if family:
                out.append({"family": family, "bold": bold, "italic": italic, "ps_name": ps, "index": i})
        except Exception:  # noqa: BLE001
            continue
        finally:
            try:
                tt.close()
            except Exception:  # noqa: BLE001
                pass
    return out


class FontIndex:
    """Installed fonts by PostScript name and by (family key, bold, italic)."""

    def __init__(self, files: list[FontFile]) -> None:
        self.files = files
        self.by_ps: dict[str, FontFile] = {}
        self.by_style: dict[tuple[str, bool, bool], FontFile] = {}
        self.by_family: dict[str, list[FontFile]] = {}
        for ff in files:
            if ff.ps_name:
                self.by_ps.setdefault(key_of(ff.ps_name), ff)
            k = key_of(ff.family)
            self.by_style.setdefault((k, ff.bold, ff.italic), ff)
            self.by_family.setdefault(k, []).append(ff)

    def find(self, family_key: str, bold: bool, italic: bool, exact_style: bool = False) -> FontFile | None:
        hit = self.by_style.get((family_key, bold, italic))
        if hit or exact_style:
            return hit
        faces = self.by_family.get(family_key) or []
        if not faces:
            return None
        # closest style: same weight first, then the regular face
        return sorted(faces, key=lambda f: (f.bold != bold) * 2 + (f.italic != italic))[0]


_index: FontIndex | None = None
_index_lock = threading.Lock()


def _cache_file() -> Path | None:
    try:
        from .config import settings

        d = Path(settings.data_dir) / "fontmatch"
        d.mkdir(parents=True, exist_ok=True)
        return d / "index.json"
    except Exception:  # noqa: BLE001 - read-only data dir: no cache
        return None


def build_index(dirs: list[Path] | None = None) -> FontIndex:
    """Scan ``dirs`` (default: the system font folders) into a :class:`FontIndex`.

    Results are cached per file (path, size, mtime) in ``data_dir/fontmatch/index.json`` so a restart
    only reads new or changed files."""
    dirs = system_font_dirs() if dirs is None else dirs
    cache_path = _cache_file()
    cached: dict[str, Any] = {}
    if cache_path and cache_path.exists():
        try:
            raw = json.loads(cache_path.read_text("utf-8"))
            if raw.get("version") == INDEX_VERSION:
                cached = raw.get("files", {})
        except Exception:  # noqa: BLE001 - corrupt cache: rebuild
            cached = {}
    files: list[FontFile] = []
    fresh: dict[str, Any] = {}
    for p in _iter_font_files(dirs):
        try:
            st = p.stat()
        except OSError:
            continue
        if st.st_size > MAX_FONT_BYTES:
            continue
        sig = f"{st.st_size}:{int(st.st_mtime)}"
        ent = cached.get(str(p))
        faces = ent["faces"] if ent and ent.get("sig") == sig else _describe(p)
        fresh[str(p)] = {"sig": sig, "faces": faces}
        for f in faces:
            files.append(
                FontFile(
                    path=str(p),
                    family=f["family"],
                    bold=f["bold"],
                    italic=f["italic"],
                    ps_name=f.get("ps_name", ""),
                    index=f.get("index", 0),
                )
            )
    if cache_path and fresh != cached:
        try:
            tmp = cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"version": INDEX_VERSION, "files": fresh}), "utf-8")
            tmp.replace(cache_path)
        except OSError:
            pass
    return FontIndex(files)


def font_index() -> FontIndex:
    """The (lazily built, process-wide) index of installed fonts. Tests monkeypatch this."""
    global _index
    if _index is not None:
        return _index
    with _index_lock:
        if _index is None:
            _index = build_index() if fm_settings.fontmatch_scan else FontIndex([])
    return _index


def reset_index() -> None:
    global _index
    with _index_lock:
        _index = None


def fc_match(family: str, bold: bool, italic: bool) -> FontFile | None:
    """Ask fontconfig for ``family`` (only when ``fc-match`` exists and returns that same family)."""
    if not fm_settings.fontmatch_fc or not family:
        return None
    exe = shutil.which("fc-match")
    if not exe:
        return None
    pattern = family.replace("-", " ").replace(":", " ")
    pattern += ":weight=200" if bold else ":weight=80"
    pattern += ":slant=100" if italic else ":slant=0"
    try:
        out = subprocess.run(  # noqa: S603 - fixed executable, pattern passed as one argument
            [exe, "-f", "%{file}\n%{family[0]}\n%{index}\n%{postscriptname}", pattern],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    parts = out.split("\n")
    if len(parts) < 2 or not parts[0]:
        return None
    path, fam = parts[0].strip(), parts[1].strip()
    if key_of(fam) != key_of(family) or not Path(path).is_file():
        return None  # fontconfig substituted something else: let the index / aliases decide
    try:
        index = int(parts[2]) if len(parts) > 2 and parts[2].strip() else 0
    except ValueError:
        index = 0
    ps = parts[3].strip() if len(parts) > 3 else ""
    return FontFile(path=path, family=fam, bold=bold, italic=italic, ps_name=ps, index=index, source="fc-match")


def find_installed(style: FontStyle, allow_aliases: bool = True) -> FontFile | None:
    """An installed font for ``style``: PostScript name, then fc-match, then the family index (and aliases)."""
    idx = font_index()
    if style.ps_name:
        hit = idx.by_ps.get(key_of(style.ps_name))
        if hit:
            return hit
    hit = fc_match(style.family, style.bold, style.italic)
    if hit:
        return hit
    keys = [style.key]
    if allow_aliases:
        keys += list(FAMILY_ALIASES.get(style.key, ()))
    for k in keys:
        if not k:
            continue
        hit = idx.find(k, style.bold, style.italic)
        if hit:
            return hit
    return None


# ---- bundled Noto ---------------------------------------------------------------------------


@dataclass
class BundledFont:
    id: str
    family: str
    bold: bool
    italic: bool
    path: str | None = None  # a font file, or
    builtin: str | None = None  # a pymupdf-fonts name

    def load(self) -> pymupdf.Font:
        if self.builtin:
            return pymupdf.Font(self.builtin)
        return _load_font_file(self.path or "")

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "family": self.family, "bold": self.bold, "italic": self.italic}


_bundled: list[BundledFont] | None = None
_bundled_lock = threading.Lock()
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def _noto_dirs() -> list[Path]:
    dirs: list[Path] = []
    if fm_settings.fontmatch_noto_dir:
        dirs.append(Path(fm_settings.fontmatch_noto_dir))
    try:
        import ocrmypdf  # noqa: PLC0415 - optional

        dirs.append(Path(ocrmypdf.__file__).parent / "data")
    except Exception:  # noqa: BLE001
        pass
    dirs += [
        Path("/usr/share/fonts/truetype/noto"),
        Path("/usr/share/fonts/noto"),
        Path("/usr/share/fonts/opentype/noto"),
    ]
    return [d for d in dirs if d.is_dir()]


def _bundled_scan() -> list[BundledFont]:
    out: list[BundledFont] = []
    seen: set[str] = set()
    try:
        import pymupdf_fonts  # type: ignore[import-not-found]  # noqa: PLC0415 - optional

        for code, desc in getattr(pymupdf_fonts, "fontdescriptors", {}).items():
            fam = str(desc.get("name", code))
            if not fam.lower().startswith("noto"):
                continue
            fid = re.sub(r"[^a-z0-9]+", "-", f"builtin-{code}".lower())[:64]
            if fid in seen:
                continue
            seen.add(fid)
            low = fam.lower()
            family = re.sub(r"(?i)\s+(bold|italic|regular)+.*$", "", fam).strip() or fam
            out.append(
                BundledFont(
                    fid,
                    family,
                    bool(desc.get("bold")) or "bold" in low,
                    bool(desc.get("italic")) or "italic" in low,
                    builtin=code,
                )
            )
    except Exception:  # noqa: BLE001
        pass
    for d in _noto_dirs():
        for p in sorted(d.iterdir()):
            if p.suffix.lower() not in (".ttf", ".otf") or not p.name.lower().startswith("noto"):
                continue
            fid = re.sub(r"[^a-z0-9]+", "-", p.stem.lower()).strip("-")[:64]
            if not fid or fid in seen:
                continue
            seen.add(fid)
            st = parse_ps_name(p.stem)
            out.append(BundledFont(fid, st.family or p.stem, st.bold, st.italic, path=str(p)))
            if len(out) >= 200:
                return out
    return out


def bundled_fonts() -> list[BundledFont]:
    """Noto fonts available to every document ("Document fonts" in the viewer). Tests monkeypatch this."""
    global _bundled
    if _bundled is None:
        with _bundled_lock:
            if _bundled is None:
                _bundled = _bundled_scan()
    return _bundled


def bundled_font(font_id: str | None) -> BundledFont | None:
    if not font_id or not _ID_RE.match(font_id):
        return None
    return next((b for b in bundled_fonts() if b.id == font_id), None)


def find_noto(style: FontStyle, text: str) -> BundledFont | None:
    """A bundled Noto face for ``style`` that draws every character of ``text``."""
    fonts = bundled_fonts()
    if not fonts:
        return None
    serif = "serif" in style.key and "sans" not in style.key
    mono = "mono" in style.key
    want = "notoserif" if serif else ("notosansmono" if mono else "notosans")
    ranked = sorted(
        fonts,
        key=lambda b: (
            key_of(b.family) != (style.key if style.key.startswith("noto") else want),
            b.bold != style.bold,
            b.italic != style.italic,
        ),
    )
    for b in ranked:
        try:
            f = b.load()
        except Exception:  # noqa: BLE001
            continue
        if not missing_glyphs(f, text):
            return b
    return None


# ---- glyph coverage ---------------------------------------------------------------------------


def missing_glyphs(font: pymupdf.Font, text: str) -> list[str]:
    """Characters of ``text`` (white space aside) that ``font`` has no glyph for."""
    return sorted({ch for ch in text if ch not in "\r\n\t " and not font.has_glyph(ord(ch))})


@dataclass
class FontMatch:
    """A font file / program to write text with instead of the original font."""

    family: str
    bold: bool
    italic: bool
    source: str  # system | fc-match | noto
    font: pymupdf.Font
    label: str

    def describe(self) -> dict[str, Any]:
        return {"family": self.family, "bold": self.bold, "italic": self.italic, "source": self.source}


def match_font(name: str | None, text: str, flags: int = 0, use_noto: bool | None = None) -> FontMatch | None:
    """An installed (or bundled Noto) font that matches ``name`` and draws every character of ``text``.

    ``use_noto`` None = only when the original is a Noto font or ``text`` leaves Latin-1 (where the
    base-14 fallback would need a generic Unicode font anyway)."""
    style = parse_ps_name(name, flags)
    if style.family:
        try:
            ff = find_installed(style)
        except Exception as e:  # noqa: BLE001 - a broken font folder must not break editing
            log.warning("font lookup failed: %s", e)
            ff = None
        if ff is not None:
            try:
                f = ff.load()
            except Exception:  # noqa: BLE001
                f = None
            if f is not None and not missing_glyphs(f, text):
                return FontMatch(ff.family, ff.bold, ff.italic, ff.source, f, ff.family)
    if use_noto is None:
        use_noto = style.key.startswith("noto") or any(ord(c) > 0xFF for c in text)
    if use_noto:
        b = find_noto(style, text)
        if b is not None:
            return FontMatch(b.family, b.bold, b.italic, "noto", b.load(), b.family)
    return None


# ---- embedded fonts -----------------------------------------------------------------------------


def page_font_table(page: pymupdf.Page) -> dict[str, tuple[int, str, str]]:
    """``{font name without subset prefix: (xref, ext, type)}`` for the fonts a page uses."""
    out: dict[str, tuple[int, str, str]] = {}
    for item in page.get_fonts(full=True):
        xref, ext, ftype, basefont = item[0], item[1], item[2], item[3]
        key = strip_subset(basefont)
        # prefer an embedded program when the same name appears twice
        if key not in out or (out[key][1] not in REUSABLE_FONT_EXTS and ext in REUSABLE_FONT_EXTS):
            out[key] = (xref, ext, ftype)
    return out


def page_font_list(page: pymupdf.Page) -> list[dict[str, Any]]:
    """The fonts of a page for the viewer's "Document fonts": ``{xref, name, family, embedded, subset}``."""
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for item in page.get_fonts(full=True):
        xref, ext, ftype, basefont = item[0], item[1], item[2], item[3]
        if xref in seen or not xref:
            continue
        seen.add(xref)
        st = parse_ps_name(basefont)
        out.append(
            {
                "xref": xref,
                "name": strip_subset(basefont),
                "family": st.family or strip_subset(basefont),
                "bold": st.bold,
                "italic": st.italic,
                "embedded": ext in REUSABLE_FONT_EXTS and ftype != "Type3",
                "subset": is_subset(basefont),
                "type": ftype,
            }
        )
    return out


def lookup_font(table: dict[str, tuple[int, str, str]], span_font: str) -> tuple[int, str, str] | None:
    """Entry of :func:`page_font_table` for a span's font name. MuPDF truncates long names (31 chars,
    counting the subset prefix), so a unique prefix match is accepted as well."""
    name = strip_subset(span_font)
    if name in table:
        return table[name]
    if len(name) < 6:
        return None
    hits = [v for k, v in table.items() if k.startswith(name)]
    return hits[0] if len(hits) == 1 else None


def embedded_font_buffer(doc: pymupdf.Document, xref: int) -> tuple[str, bytes] | None:
    """``(font name, font program)`` of an embedded TrueType/OpenType/CFF font, or ``None``."""
    try:
        name, ext, ftype, buf = doc.extract_font(xref)
    except Exception:  # noqa: BLE001 - not a font / broken object
        return None
    if ftype == "Type3" or ext not in REUSABLE_FONT_EXTS or not buf:
        return None
    return strip_subset(name), buf


def font_name_of(doc: pymupdf.Document, xref: int) -> str:
    """BaseFont of font object ``xref`` (with its subset prefix), or ``""``."""
    try:
        t, v = doc.xref_get_key(xref, "BaseFont")
    except Exception:  # noqa: BLE001
        return ""
    return v.lstrip("/") if t == "name" else ""


def same_font_name(trace_name: str, font_name: str) -> bool:
    """MuPDF truncates font names in text traces; accept a prefix match either way."""
    a, b = strip_subset(trace_name), strip_subset(font_name)
    if not a or not b:
        return False
    return a == b or (len(a) >= 6 and b.startswith(a)) or (len(b) >= 6 and a.startswith(b))


def shown_glyph_map(doc: pymupdf.Document, xref: int, font_name: str, max_pages: int = 200) -> dict[int, int]:
    """``{unicode: glyph id}`` of the characters the document already shows in font ``xref``.

    Subset fonts (Type0 / Identity-H) are usually embedded without a Unicode cmap, so their glyphs
    cannot be looked up by character; the text trace pairs each shown character with its glyph."""
    umap: dict[int, int] = {}
    scanned = 0
    for page in doc:
        if scanned >= max_pages:
            break
        if not any(f[0] == xref for f in page.get_fonts()):
            continue
        scanned += 1
        try:
            trace = page.get_texttrace()
        except Exception:  # noqa: BLE001 - damaged content stream
            continue
        for span in trace:
            if not same_font_name(span.get("font", ""), font_name):
                continue
            for ch in span.get("chars", ()):
                ucs, gid = int(ch[0]), int(ch[1])
                if ucs >= 32 and ucs != 0xFFFD and gid > 0:
                    umap.setdefault(ucs, gid)
    return umap


def font_with_cmap(buf: bytes, umap: dict[int, int]) -> bytes | None:
    """``buf`` (TrueType / OpenType) with a Unicode cmap built from ``umap`` merged into its own,
    or ``None`` when the font program cannot be rewritten."""
    try:
        from fontTools.ttLib import TTFont, newTable
        from fontTools.ttLib.tables._c_m_a_p import CmapSubtable
    except ImportError:  # pragma: no cover - fontTools ships with the requirements
        return None
    try:
        tt = TTFont(io.BytesIO(buf), lazy=False)
        order = tt.getGlyphOrder()
        mapping: dict[int, str] = {}
        if "cmap" in tt:
            mapping.update(tt["cmap"].getBestCmap() or {})
        for ucs, gid in umap.items():
            if gid < len(order):
                mapping.setdefault(ucs, order[gid])
        if not mapping:
            return None
        cmap = newTable("cmap")
        cmap.tableVersion = 0
        bmp = CmapSubtable.newSubtable(4)
        bmp.platformID, bmp.platEncID, bmp.language = 3, 1, 0
        bmp.cmap = {u: g for u, g in mapping.items() if u <= 0xFFFF}
        cmap.tables = [bmp]
        if any(u > 0xFFFF for u in mapping):
            full = CmapSubtable.newSubtable(12)
            full.platformID, full.platEncID, full.language = 3, 10, 0
            full.cmap = dict(mapping)
            cmap.tables.append(full)
        tt["cmap"] = cmap
        out = io.BytesIO()
        tt.save(out)
        return out.getvalue()
    except Exception:  # noqa: BLE001 - unusual / damaged font program
        return None


@dataclass
class LoadedFont:
    xref: int
    name: str  # without subset prefix
    base_name: str  # BaseFont as stored (may carry the subset prefix)
    buffer: bytes
    font: pymupdf.Font


class EmbeddedFonts:
    """Embedded fonts of one document, loaded once (call :meth:`load` before redactions remove text).

    ``load`` returns ``None`` (and remembers why in ``errors``) for fonts that cannot be reused."""

    def __init__(self, doc: pymupdf.Document) -> None:
        self.doc = doc
        self.cache: dict[int, LoadedFont | None] = {}
        self.errors: dict[int, str] = {}
        self.matches: dict[tuple[int, str], FontMatch | None] = {}

    def load(self, xref: int) -> LoadedFont | None:
        if xref in self.cache:
            return self.cache[xref]
        base = font_name_of(self.doc, xref)
        got = embedded_font_buffer(self.doc, xref)
        if got is None:
            self.cache[xref] = None
            self.errors[xref] = "not an embedded TrueType/CFF font"
            return None
        name, buf = got
        try:
            font = pymupdf.Font(fontbuffer=buf)
        except Exception as e:  # noqa: BLE001 - damaged font program
            self.cache[xref] = None
            self.errors[xref] = f"could not be loaded ({e})"
            return None
        umap = shown_glyph_map(self.doc, xref, name)
        if umap and any(not font.has_glyph(u) for u in umap):
            patched = font_with_cmap(buf, umap)
            if patched is not None:
                try:
                    font, buf = pymupdf.Font(fontbuffer=patched), patched
                except Exception:  # noqa: BLE001 - keep the original program
                    pass
        lf = self.cache[xref] = LoadedFont(xref, name, base or name, buf, font)
        return lf

    def name_of(self, xref: int) -> str:
        lf = self.cache.get(xref)
        return lf.name if lf else strip_subset(font_name_of(self.doc, xref))

    def substitute(self, xref: int, text: str, flags: int = 0) -> FontMatch | None:
        """An installed / bundled font standing in for embedded font ``xref`` for ``text``."""
        key = (xref, text)
        if key not in self.matches:
            self.matches[key] = match_font(font_name_of(self.doc, xref) or self.name_of(xref), text, flags)
        return self.matches[key]
