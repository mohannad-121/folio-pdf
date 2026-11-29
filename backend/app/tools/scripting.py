"""PDF JavaScript and actions manager: inventory, risk analysis, add/replace/remove scripts and actions,
a static linter and a snippet library. AM PDF Editor never executes any of the code it manages.

PDF mechanics: JavaScript lives in *action* dictionaries ``<< /S /JavaScript /JS (code) >>`` where
``/JS`` is a text string or a stream. Every action may chain further actions through ``/Next`` (one
dictionary or an array). Actions hang off several places:

* document-level scripts: the ``/Root /Names /JavaScript`` name tree (name -> action), run when the
  document opens, before anything else;
* the open action: ``/Root /OpenAction``, either a destination array (go to a page/zoom) or an action;
* document events: ``/Root /AA`` with ``/WC`` (will close), ``/WS`` / ``/DS`` (will/did save) and
  ``/WP`` / ``/DP`` (will/did print);
* page events: the page's ``/AA`` with ``/O`` (open) and ``/C`` (close);
* form fields: the field's ``/AA`` holds ``/K`` keystroke, ``/F`` format, ``/V`` validate and ``/C``
  calculate (calculated fields are also listed, in order, in ``/AcroForm /CO``); each widget's ``/A``
  is its mouse-up action and its ``/AA`` holds ``/E`` ``/X`` (enter/exit), ``/D`` ``/U`` (down/up),
  ``/Fo`` ``/Bl`` (focus/blur) and ``/PO`` ``/PC`` ``/PV`` ``/PI`` (page open/close/visible/invisible);
* other annotations (links, screens...) carry ``/A`` and ``/AA`` the same way as widgets.

Everything is read and written with pikepdf as raw dictionary surgery, so page content, fonts,
annotations and form values are untouched.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any, Literal
from urllib.parse import urlparse

import pikepdf
from fastapi import APIRouter, HTTPException, Query
from pikepdf import Array, Dictionary, Name, NameTree, String
from pydantic import BaseModel, Field

from ..pdfutil import file_out, require_pdf, with_suffix
from ..schemas import ToolResult, parse_page_spec
from ..storage import StoredFile, store

router = APIRouter(prefix="/api/scripting", tags=["scripting"])

# ---- plan gating (merged into app.plans at import time) ----------------------------------------

TOOL_TIERS: dict[str, str] = {"javascript-manager": "pro", "javascript-lint": "pro", "javascript-editor": "pro"}
TOOL_LABELS: dict[str, str] = {
    "javascript-manager": "PDF JavaScript and actions manager",
    "javascript-lint": "PDF JavaScript linter",
    "javascript-editor": "PDF JavaScript editor",
}
ROUTE_TOOLS: dict[tuple[str, str], str] = {
    ("GET", "/api/scripting/{file_id}"): "javascript-manager",
    ("POST", "/api/scripting/run"): "javascript-manager",
    ("POST", "/api/scripting/document"): "javascript-manager",
    ("POST", "/api/scripting/document/remove"): "javascript-manager",
    ("POST", "/api/scripting/open-action"): "javascript-manager",
    ("POST", "/api/scripting/open-action/remove"): "javascript-manager",
    ("POST", "/api/scripting/page-actions"): "javascript-manager",
    ("POST", "/api/scripting/page-actions/remove"): "javascript-manager",
    ("POST", "/api/scripting/field-actions"): "javascript-manager",
    ("POST", "/api/scripting/field-actions/remove"): "javascript-manager",
    ("POST", "/api/scripting/remove-all"): "javascript-manager",
    ("POST", "/api/scripting/document-actions"): "javascript-manager",
    ("POST", "/api/scripting/document-actions/remove"): "javascript-manager",
    ("POST", "/api/scripting/calc-order"): "javascript-manager",
    ("POST", "/api/scripting/lint"): "javascript-lint",
}
MULTI_INPUT_TOOLS: set[str] = set()
NON_TASK_TOOLS: set[str] = {"javascript-lint"}
FEATURES: dict[str, list[str]] = {
    "pro": [
        "JavaScript manager: list, add and strip document, page, field and open actions with a risk report and linter"
    ],
}

MAX_CODE_CHARS = 1_000_000
_STREAM_THRESHOLD = 4000  # longer scripts are stored as (compressed) streams, like Acrobat does
_MAX_ANNOT_ROWS = 500

# ---- event vocabularies -------------------------------------------------------------------------

DOC_EVENTS = {"/WC": "will-close", "/WS": "will-save", "/DS": "did-save", "/WP": "will-print", "/DP": "did-print"}
DOC_EVENT_KEYS = {v: k for k, v in DOC_EVENTS.items()}
DocEvent = Literal["will-close", "will-save", "did-save", "will-print", "did-print"]
PAGE_EVENTS = {"open": "/O", "close": "/C"}
PAGE_EVENT_LABELS = {v: k for k, v in PAGE_EVENTS.items()}
FIELD_EVENTS = {"keystroke": "/K", "format": "/F", "validate": "/V", "calculate": "/C"}
WIDGET_EVENTS = {
    "mouse-up": "/U",
    "mouse-down": "/D",
    "mouse-enter": "/E",
    "mouse-exit": "/X",
    "focus": "/Fo",
    "blur": "/Bl",
    "page-open": "/PO",
    "page-close": "/PC",
    "page-visible": "/PV",
    "page-invisible": "/PI",
}
ANNOT_EVENT_LABELS = {v: k for k, v in WIDGET_EVENTS.items()}
FIELD_EVENT_LABELS = {**{v: k for k, v in FIELD_EVENTS.items()}, **ANNOT_EVENT_LABELS}
# Short trigger codes accepted in requests (case-insensitive), as Acrobat and the spec name them.
_EVENT_ALIASES = {
    "k": "keystroke",
    "f": "format",
    "v": "validate",
    "c": "calculate",
    "u": "mouse-up",
    "a": "mouse-up",
    "d": "mouse-down",
    "e": "mouse-enter",
    "x": "mouse-exit",
    "fo": "focus",
    "bl": "blur",
    "po": "page-open",
    "pc": "page-close",
    "pv": "page-visible",
    "pi": "page-invisible",
}


def _field_event(value: str) -> str:
    """Normalise a field event name ('keystroke', 'K', 'Fo', 'mouse_up'...) or raise 400."""
    v = (value or "").strip().lower().replace("_", "-").replace(" ", "-")
    v = _EVENT_ALIASES.get(v, v)
    if v not in FIELD_EVENTS and v not in WIDGET_EVENTS:
        allowed = ", ".join([*FIELD_EVENTS, *WIDGET_EVENTS])
        raise HTTPException(status_code=400, detail=f"Unknown field event '{value}'. Use one of: {allowed}")
    return v


# ---- request models -------------------------------------------------------------------------


class _Base(BaseModel):
    file_id: str
    password: str | None = None


class DocumentScriptsRequest(_Base):
    scripts: dict[str, str] = Field(min_length=1, description="name -> JavaScript; existing names are replaced")


class DocumentScriptsRemoveRequest(_Base):
    names: list[str] = Field(min_length=1)


class OpenActionRequest(_Base):
    js: str | None = None
    page: int | None = Field(default=None, ge=1, description="1-based page to open at")
    zoom: float | str | None = Field(
        default=None, description="Percent (e.g. 125) or fit, fit-width, fit-height, fit-visible; default: inherit"
    )


class PageActionRequest(_Base):
    page: int = Field(ge=1)
    event: Literal["open", "close"] = "open"
    js: str
    mode: Literal["replace", "append"] = "replace"


class PageActionRemoveRequest(_Base):
    pages: str = "all"
    event: Literal["open", "close", "both"] = "both"


class FieldActionRequest(_Base):
    field: str = Field(min_length=1, description="Fully qualified field name, e.g. order.total")
    event: str = "keystroke"
    js: str
    mode: Literal["replace", "append"] = "replace"


class FieldActionRemoveRequest(_Base):
    field: str | None = Field(default=None, description="Field name; omit for every field")
    event: str | None = Field(default=None, description="Event; omit for every event")


class DocumentActionRequest(_Base):
    event: DocEvent
    js: str
    mode: Literal["replace", "append"] = "replace"


class DocumentActionRemoveRequest(_Base):
    event: DocEvent | Literal["all"] = "all"


class CalcOrderRequest(_Base):
    order: list[str] = Field(
        min_length=1, max_length=5000, description="Fully qualified field names in calculation order"
    )


class RemoveAllRequest(_Base):
    strip_launch: bool = False
    strip_xfa: bool = False


class LintRequest(BaseModel):
    code: str = Field(max_length=MAX_CODE_CHARS)
    known_globals: list[str] = Field(default_factory=list, description="Extra names to treat as defined")
    file_id: str | None = Field(default=None, description="Optional PDF: check getField() names against its form")
    password: str | None = None


RunAction = Literal[
    "list",
    "add-document-script",
    "remove-document-script",
    "set-open-action",
    "remove-open-action",
    "add-page-action",
    "remove-page-actions",
    "add-field-action",
    "remove-field-actions",
    "add-document-action",
    "remove-document-action",
    "set-calc-order",
    "remove-all",
]


class RunRequest(_Base):
    """Flat request for the generic tool form: one ``action`` plus the fields it needs."""

    action: RunAction = "list"
    name: str | None = None
    code: str | None = None
    page: int | None = Field(default=None, ge=1)
    pages: str | None = None
    zoom: str | None = None
    page_event: Literal["default", "open", "close", "both"] = Field(
        default="default", description="default: open when adding, both when removing"
    )
    field: str | None = None
    field_event: str | None = Field(default=None, description="default/empty: keystroke when adding, all when removing")
    doc_event: DocEvent | Literal["all"] | None = Field(
        default=None, description="Document actions: will-close, will-save, did-save, will-print, did-print"
    )
    order: str | None = Field(default=None, description="Calculation order: field names, comma or newline separated")
    mode: Literal["replace", "append"] = "replace"
    strip_launch: bool = False
    strip_xfa: bool = False


# ---- pikepdf helpers -----------------------------------------------------------------------------


def _open(file_id: str, password: str | None) -> tuple[pikepdf.Pdf, StoredFile]:
    sf = require_pdf(file_id)
    try:
        return pikepdf.open(sf.fs_path, password=password or ""), sf
    except pikepdf.PasswordError as e:
        raise HTTPException(status_code=401, detail="PDF is password protected") from e
    except pikepdf.PdfError as e:
        raise HTTPException(status_code=400, detail=f"Could not open {sf.name}: {e}") from e


def _save(pdf: pikepdf.Pdf, sf: StoredFile, suffix: str) -> ToolResult:
    """Write the edited PDF to the store (keeping its encryption) and wrap it in a ToolResult."""
    file_id, path = store.output_path(with_suffix(sf.name, suffix, ".pdf"))
    pdf.save(path, encryption=True if pdf.is_encrypted else None)
    n = len(pdf.pages)
    out = store.register_output(file_id, path, "application/pdf")
    return ToolResult(outputs=[file_out(out, n)])


def _is_dict(o: Any) -> bool:
    return isinstance(o, Dictionary)


def _key(o: Any) -> tuple[int, int] | None:
    return o.objgen if isinstance(o, pikepdf.Object) and o.is_indirect else None


def _decode_bytes(raw: bytes) -> str:
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", errors="replace")
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le", errors="replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _text(o: Any) -> str:
    """Decode a PDF text value: a string (PDFDocEncoding / UTF-16BE) or a stream holding the text."""
    if o is None:
        return ""
    if isinstance(o, pikepdf.Stream):
        try:
            return _decode_bytes(o.read_bytes())
        except pikepdf.PdfError:
            return ""
    if isinstance(o, String):
        raw = bytes(o)
        if not raw.startswith((b"\xfe\xff", b"\xff\xfe")) and not raw.isascii():
            # Some writers (PyMuPDF among them) store raw UTF-8 in text strings. Valid multi-byte UTF-8
            # is very unlikely to be intended PDFDocEncoding, so prefer it.
            try:
                return raw.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
            except UnicodeDecodeError:
                pass
        try:
            return str(o)
        except Exception:  # noqa: BLE001
            return _decode_bytes(raw)
    if isinstance(o, Name):
        return str(o)[1:]
    return str(o)


def _js_value(pdf: pikepdf.Pdf, code: str) -> pikepdf.Object:
    """Encode code for ``/JS``: a text string for short scripts, a stream for long ones."""
    if len(code) <= _STREAM_THRESHOLD:
        return String(code)
    data = code.encode("ascii") if code.isascii() else b"\xfe\xff" + code.encode("utf-16-be")
    return pdf.make_stream(data)


def _js_action(pdf: pikepdf.Pdf, code: str) -> pikepdf.Object:
    return pdf.make_indirect(Dictionary(Type=Name.Action, S=Name.JavaScript, JS=_js_value(pdf, code)))


def _check_code(code: str | None, what: str = "js") -> str:
    if code is None or not code.strip():
        raise HTTPException(status_code=400, detail=f"Provide the JavaScript code ({what})")
    if len(code) > MAX_CODE_CHARS:
        raise HTTPException(status_code=400, detail=f"Script is too long (max {MAX_CODE_CHARS:,} characters)")
    return code


def _lint_warnings(code: str, label: str) -> list[str]:
    res = lint_js(code)
    return [f"{label}: line {p['line']}: {p['message']}" for p in res["problems"] if p["severity"] == "error"]


def _set_or_append(pdf: pikepdf.Pdf, holder: Dictionary, key: str, code: str, mode: str) -> None:
    """Install a JS action at ``holder[key]``; ``append`` chains it after the existing action."""
    action = _js_action(pdf, code)
    existing = holder.get(key)
    if mode == "append" and _is_dict(existing):
        last = existing
        seen: set = set()
        while _is_dict(last.get("/Next")) and _key(last) not in seen:
            seen.add(_key(last))
            last = last.Next
        nxt = last.get("/Next")
        if isinstance(nxt, Array):
            nxt.append(action)
        else:
            last.Next = action
    else:
        holder[key] = action


# ---- action description ------------------------------------------------------------------------


def _page_map(pdf: pikepdf.Pdf) -> dict[tuple[int, int], int]:
    return {pg.obj.objgen: i for i, pg in enumerate(pdf.pages)}


def _chain(action: Any) -> Iterator[Dictionary]:
    """Every action dictionary in an action chain (pre-order over ``/Next``), cycle-safe."""
    seen: set = set()
    stack = [action]
    while stack:
        a = stack.pop()
        if not _is_dict(a):
            continue
        k = _key(a)
        if k is not None:
            if k in seen:
                continue
            seen.add(k)
        yield a
        nxt = a.get("/Next")
        if _is_dict(nxt):
            stack.append(nxt)
        elif isinstance(nxt, Array):
            stack.extend(reversed(list(nxt)))


def _filespec(o: Any) -> str:
    if o is None:
        return ""
    if _is_dict(o):
        for k in ("/UF", "/F", "/Unix", "/DOS", "/Mac"):
            if k in o:
                return _text(o[k])
        return ""
    return _text(o)


def _dest_target(dest: Any, pages: dict) -> tuple[int | None, str]:
    """(1-based page, description) for an explicit destination array or a named destination."""
    if isinstance(dest, Array) and len(dest) >= 1:
        first = dest[0]
        page = None
        if _key(first) in pages:
            page = pages[_key(first)] + 1
        elif isinstance(first, int):
            page = int(first) + 1  # remote destinations use page numbers
        fit = str(dest[1])[1:] if len(dest) > 1 and isinstance(dest[1], Name) else ""
        zoom = ""
        if fit == "XYZ" and len(dest) > 4:
            try:
                z = float(dest[4])  # reals come back as Decimal; null raises
                zoom = f" at {round(z * 100)}%" if z else ""
            except (TypeError, ValueError):
                zoom = ""
        desc = f"page {page}" if page else "page ?"
        if fit and fit != "XYZ":
            desc += f" ({fit})"
        return page, desc + zoom
    if isinstance(dest, (String, Name)):
        return None, f"named destination '{_text(dest)}'"
    return None, ""


def _describe(a: Dictionary, pages: dict) -> dict[str, Any]:
    """One row describing an action: its type, JavaScript code or target."""
    s = a.get("/S")
    typ = str(s)[1:] if isinstance(s, Name) else "Unknown"
    row: dict[str, Any] = {"type": typ, "target": "", "code": None}
    if "/JS" in a:
        row["code"] = _text(a.JS)
    if typ == "GoTo":
        row["page"], row["target"] = _dest_target(a.get("/D"), pages)
    elif typ == "URI":
        row["target"] = _text(a.get("/URI"))
    elif typ == "Launch":
        win = a.get("/Win")
        target = _filespec(a.get("/F")) or (_text(win.get("/F")) if _is_dict(win) else "")
        if _is_dict(win) and "/P" in win:
            target += f" {_text(win.P)}"
        row["target"] = target.strip()
    elif typ in ("SubmitForm", "ImportData", "GoToR", "GoToE"):
        row["target"] = _filespec(a.get("/F"))
        if typ in ("GoToR", "GoToE") and "/D" in a:
            _, d = _dest_target(a.D, {})
            row["target"] = f"{row['target']} {d}".strip()
    elif typ == "Named":
        row["target"] = _text(a.get("/N"))
    elif typ in ("Hide", "ResetForm"):
        t = a.get("/T") if typ == "Hide" else a.get("/Fields")
        row["target"] = ", ".join(_text(x) for x in t) if isinstance(t, Array) else _text(t)
    return row


# ---- risk analysis ------------------------------------------------------------------------------


def _api(names: str) -> re.Pattern[str]:
    """Match an API name used in any form: ``app.launchURL(``, ``app['launchURL']``, or an alias
    (``var f = app.launchURL``). Mentions inside strings count too, since that is how code hides them."""
    return re.compile(rf"(?<![\w$])(?:{names})(?![\w$])")


# (check id, compiled pattern, severity, description)
_RISK_PATTERNS: list[tuple[str, re.Pattern[str], str, str]] = [
    ("launch-url", _api(r"launchURL"), "high", "Opens a web page in the browser (app.launchURL)"),
    ("get-url", _api(r"getURL"), "high", "Fetches a URL (doc.getURL)"),
    (
        "export-data-object",
        _api(r"exportDataObject"),
        "high",
        "Extracts an embedded file to disk; with nLaunch it can open or run it",
    ),
    (
        "util-file-access",
        re.compile(r"(?<![\w$])readFileIntoStream(?![\w$])|\butil\s*(?:\.\s*|\[\s*['\"])(readFile|writeFile)\b"),
        "high",
        "Reads local files (util file access)",
    ),
    (
        "privileged",
        re.compile(r"\b(trustedFunction|beginPriv|endPriv|trustPropagatorFunction)\b"),
        "high",
        "Requests privileged (trusted) execution",
    ),
    ("network", re.compile(r"\b(SOAP\s*\.|Net\s*\.\s*HTTP|ADBC\s*\.)"), "high", "Network or database access"),
    (
        "known-exploit",
        re.compile(
            r"\bCollab\s*\.\s*(collectEmailInfo|getIcon)\b|\butil\s*\.\s*printf\s*\(\s*['\"]%\d{3,}"
            r"|\bmedia\s*\.\s*newPlayer\s*\(\s*null|\bspell\s*\.\s*customDictionaryOpen\b"
            r"|\bgetAnnots\s*\(\s*\{?\s*(nPage\s*:\s*)?-\d{4,}"
        ),
        "high",
        "Matches a known Acrobat Reader exploit pattern",
    ),
    ("submit-form", _api(r"submitForm"), "medium", "Sends form data to a server (submitForm)"),
    (
        "mail",
        _api(r"mailDoc|mailForm|mailMsg|mailGetAddrs"),
        "medium",
        "Sends e-mail (mailDoc/mailForm)",
    ),
    (
        "import-data-object",
        _api(r"importDataObject|importAnFDF|importAnXFDF|importTextData|importIcon"),
        "medium",
        "Imports an external file into the document",
    ),
    (
        "save-as",
        _api(r"saveAs|exportAsFDF|exportAsXFDF|exportAsText|exportXFAData"),
        "medium",
        "Writes a file to disk (this.saveAs / export)",
    ),
    (
        "open-doc",
        re.compile(
            r"(?<![\w$])(openDoc|openFDF|execMenuItem|browseForDoc)(?![\w$])|\bapp\s*(?:\.\s*|\[\s*['\"])(launch|newDoc)\b"
        ),
        "medium",
        "Opens other documents or runs menu commands",
    ),
    (
        "eval",
        re.compile(r"(?<![\w$.])eval(?![\w$])|\bFunction\s*\(|\[\s*['\"]constructor['\"]\s*\]"),
        "medium",
        "Evaluates code built at run time (eval)",
    ),
    (
        "timer-string",
        re.compile(r"\b(setTimeOut|setInterval)\s*\(\s*['\"]"),
        "medium",
        "Runs a string of code on a timer (implicit eval)",
    ),
    (
        "unescape",
        _api(r"unescape"),
        "medium",
        "Decodes escaped text at run time (unescape), a common obfuscation",
    ),
]
_COMPUTED_MEMBER = re.compile(
    r"\b(?:app|this|util|event\s*\.\s*target|Collab|SOAP)\s*\[\s*(?!['\"][\w$]+['\"]\s*\])(?![0-9]+\s*\])"
)
_FROM_CHAR_CODE = re.compile(r"String\s*\.\s*fromCharCode\s*\(([^)]*)\)")
_PCT_U = re.compile(r"(?:%u[0-9a-fA-F]{4}){8,}")
_HEX_ESC = re.compile(r"(?:\\x[0-9a-fA-F]{2}){20,}|(?:\\u[0-9a-fA-F]{4}){20,}")
_LONG_STRING = re.compile(r"(['\"])((?:\\.|(?!\1)[^\\\n]){1000,})\1")

_SEVERITY_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3}
_SEVERITY_STATUS = {"info": "pass", "low": "pass", "medium": "warn", "high": "fail"}


def _line_of(code: str, pos: int) -> int:
    return code.count("\n", 0, pos) + 1


def _flag(location: str, check: str, severity: str, detail: str, line: int | None = None) -> dict[str, Any]:
    return {
        "location": location,
        "check": check,
        "severity": severity,
        "status": _SEVERITY_STATUS[severity],
        "detail": detail,
        "line": line,
    }


def analyze_js(code: str, location: str = "script") -> list[dict[str, Any]]:
    """Static risk flags for one script. Pattern matching only; nothing is executed."""
    flags: list[dict[str, Any]] = []
    for check, rx, sev, desc in _RISK_PATTERNS:
        matches = list(rx.finditer(code))
        if matches:
            extra = f" ({len(matches)} calls)" if len(matches) > 1 else ""
            flags.append(_flag(location, check, sev, desc + extra, _line_of(code, matches[0].start())))
    m = _COMPUTED_MEMBER.search(code)
    if m:
        flags.append(
            _flag(
                location,
                "obfuscation-computed-member",
                "medium",
                "Calls an Acrobat API through a computed name (e.g. app[x]), which can hide what it runs",
                _line_of(code, m.start()),
            )
        )
    fcc = list(_FROM_CHAR_CODE.finditer(code))
    if fcc:
        args = sum(m.group(1).count(",") + 1 for m in fcc)
        if len(fcc) >= 5 or args >= 10:
            flags.append(
                _flag(
                    location,
                    "obfuscation-charcode",
                    "medium",
                    f"Builds text from character codes (String.fromCharCode x{len(fcc)}, {args} codes)",
                    _line_of(code, fcc[0].start()),
                )
            )
    m = _PCT_U.search(code)
    if m:
        flags.append(
            _flag(
                location,
                "shellcode",
                "high",
                "Long %u-escaped sequence (typical heap-spray shellcode)",
                _line_of(code, m.start()),
            )
        )
    m = _HEX_ESC.search(code)
    if m:
        flags.append(
            _flag(location, "obfuscation-escapes", "medium", "Long run of \\x / \\u escapes", _line_of(code, m.start()))
        )
    m = _LONG_STRING.search(code)
    if m:
        flags.append(
            _flag(
                location,
                "obfuscation-long-string",
                "medium",
                f"Very long string literal ({len(m.group(2)):,} characters)",
                _line_of(code, m.start()),
            )
        )
    return flags


def risk_level(flags: list[dict[str, Any]]) -> str:
    worst = max((_SEVERITY_RANK[f["severity"]] for f in flags), default=0)
    return "high" if worst >= 3 else "medium" if worst == 2 else "low"


def _action_flags(row: dict[str, Any], location: str) -> list[dict[str, Any]]:
    """Risk flags for a described action (non-JS action types, plus its code if any)."""
    flags: list[dict[str, Any]] = []
    typ = row["type"]
    if row.get("code"):
        flags += analyze_js(row["code"], location)
    if typ == "Launch":
        flags.append(
            _flag(
                location,
                "launch-action",
                "high",
                f"Launch action opens or runs an external file: {row['target'] or '?'}",
            )
        )
    elif typ == "SubmitForm":
        flags.append(_flag(location, "submit-action", "medium", f"Submits form data to {row['target'] or '?'}"))
    elif typ == "ImportData":
        flags.append(_flag(location, "import-action", "medium", f"Imports form data from {row['target'] or '?'}"))
    elif typ in ("GoToR", "GoToE"):
        flags.append(_flag(location, "remote-goto", "low", f"Opens another document: {row['target'] or '?'}"))
    return flags


# ---- inventory ----------------------------------------------------------------------------------


def _iter_fields(pdf: pikepdf.Pdf) -> Iterator[tuple[str, Dictionary, list[Dictionary]]]:
    """(fully qualified name, field dictionary, its widget annotations) for every named field node."""
    acro = pdf.Root.get("/AcroForm")
    if not _is_dict(acro) or not isinstance(acro.get("/Fields"), Array):
        return
    seen: set = set()

    def walk(node: Any, prefix: str) -> Iterator[tuple[str, Dictionary, list[Dictionary]]]:
        if not _is_dict(node):
            return
        k = _key(node)
        if k is not None:
            if k in seen:
                return
            seen.add(k)
        t = node.get("/T")
        name = f"{prefix}.{_text(t)}" if prefix and t is not None else (_text(t) if t is not None else prefix)
        kids = node.get("/Kids")
        kid_list = [x for x in kids if _is_dict(x)] if isinstance(kids, Array) else []
        widgets = [x for x in kid_list if "/T" not in x]
        if node.get("/Subtype") == Name.Widget:
            widgets.insert(0, node)
        if t is not None:
            yield name, node, widgets
        for kid in kid_list:
            if "/T" in kid:
                yield from walk(kid, name)

    for f in acro.Fields:
        yield from walk(f, "")


def _widget_pages(pdf: pikepdf.Pdf) -> dict[tuple[int, int], int]:
    out: dict[tuple[int, int], int] = {}
    for i, pg in enumerate(pdf.pages):
        annots = pg.obj.get("/Annots")
        if isinstance(annots, Array):
            for a in annots:
                if _key(a) is not None:
                    out[_key(a)] = i
    return out


def _xfa_scripts(pdf: pikepdf.Pdf) -> int:
    """Number of ``<script>`` elements in the XFA packets, if the form is an XFA form."""
    acro = pdf.Root.get("/AcroForm")
    xfa = acro.get("/XFA") if _is_dict(acro) else None
    parts: list[Any] = []
    if isinstance(xfa, pikepdf.Stream):
        parts = [xfa]
    elif isinstance(xfa, Array):
        parts = [x for x in xfa if isinstance(x, pikepdf.Stream)]
    n = 0
    for p in parts:
        try:
            n += len(re.findall(rb"<script\b", p.read_bytes()))
        except pikepdf.PdfError:
            continue
    return n


def _rows(action: Any, pages: dict, base: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for i, a in enumerate(_chain(action)):
        row = {**base, **_describe(a, pages)}
        if i:
            row["chained"] = True
        rows.append(row)
    return rows


_RISKY_ACTION_TYPES = {Name.JavaScript, Name.Launch, Name.SubmitForm, Name.ImportData, Name.GoToR, Name.GoToE}


def _walk(pdf: pikepdf.Pdf) -> tuple[set[tuple[int, int]], list[Dictionary]]:
    """Everything reachable from the trailer (what a save would write): the objgen of each indirect
    object, and every dictionary (direct or indirect, stream dictionaries excluded)."""
    seen: set[tuple[int, int]] = set()
    dicts: list[Dictionary] = []
    stack: list[Any] = [pdf.trailer]
    while stack:
        o = stack.pop()
        if isinstance(o, pikepdf.Object) and o.is_indirect:
            k = o.objgen
            if k in seen:
                continue
            seen.add(k)
        if isinstance(o, pikepdf.Stream):
            stack.extend(o.stream_dict.values())
        elif isinstance(o, Dictionary):
            dicts.append(o)
            stack.extend(o.values())
        elif isinstance(o, Array):
            stack.extend(o)
    return seen, dicts


def _reachable(pdf: pikepdf.Pdf) -> set[tuple[int, int]]:
    return _walk(pdf)[0]


def _iter_outline(pdf: pikepdf.Pdf) -> Iterator[tuple[str, Dictionary]]:
    """(title, item) for every outline item, depth-first over /First and /Next, cycle-safe."""
    outlines = pdf.Root.get("/Outlines")
    if not _is_dict(outlines):
        return
    seen: set = set()
    stack = [outlines.get("/First")]
    while stack:
        item = stack.pop()
        while _is_dict(item):
            k = _key(item)
            if k is not None:
                if k in seen:
                    break
                seen.add(k)
            yield _text(item.get("/Title")) or "(untitled)", item
            if _is_dict(item.get("/First")):
                stack.append(item.get("/Next"))
                item = item.First
            else:
                item = item.get("/Next")


def inventory(pdf: pikepdf.Pdf, include_code: bool = True) -> dict[str, Any]:
    """Everything executable or action-bearing in the document, plus the static risk report."""
    pages = _page_map(pdf)
    risks: list[dict[str, Any]] = []
    root = pdf.Root
    seen_actions: set = set()

    def rows(action: Any, base: dict[str, Any]) -> list[dict[str, Any]]:
        seen_actions.update(_key(a) for a in _chain(action) if _key(a) is not None)
        return _rows(action, pages, base)

    # Document-level scripts (name tree).
    doc_scripts: list[dict[str, Any]] = []
    names = root.get("/Names")
    if _is_dict(names) and _is_dict(names.get("/JavaScript")):
        try:
            for name, action in NameTree(names.JavaScript).items():
                for row in rows(action, {"name": name}):
                    code = row.get("code") or ""
                    doc_scripts.append(
                        {"name": name, "type": row["type"], "length": len(code), "syntax": _syntax(code), "code": code}
                    )
                    risks += _action_flags(row, f"Document script '{name}'")
        except (pikepdf.PdfError, ValueError):
            pass

    # Open action.
    open_action: dict[str, Any] | None = None
    oa = root.get("/OpenAction")
    open_rows: list[dict[str, Any]] = []
    if isinstance(oa, Array):
        page, desc = _dest_target(oa, pages)
        open_action = {"type": "GoTo", "page": page, "target": desc, "code": None}
        open_rows = [open_action]
    elif _is_dict(oa):
        open_rows = rows(oa, {})
        for row in open_rows:
            risks += _action_flags(row, "Open action")
        open_action = dict(open_rows[0]) if open_rows else None
        if open_action is not None and len(open_rows) > 1:
            open_action["chain"] = [{"type": r["type"], "target": r["target"], "code": r["code"]} for r in open_rows]

    # Document events.
    doc_actions: list[dict[str, Any]] = []
    aa = root.get("/AA")
    if _is_dict(aa):
        for k, v in aa.items():
            label = DOC_EVENTS.get(k, k[1:])
            for row in rows(v, {"event": label}):
                doc_actions.append(row)
                risks += _action_flags(row, f"Document {label}")

    # Page events.
    page_actions: list[dict[str, Any]] = []
    for i, pg in enumerate(pdf.pages):
        paa = pg.obj.get("/AA")
        if _is_dict(paa):
            for k, v in paa.items():
                label = PAGE_EVENT_LABELS.get(k, k[1:])
                for row in rows(v, {"page": i + 1, "event": label}):
                    row["page"] = i + 1
                    page_actions.append(row)
                    risks += _action_flags(row, f"Page {i + 1} {label}")

    # Form fields and their widgets.
    widget_pages = _widget_pages(pdf)
    field_actions: list[dict[str, Any]] = []
    seen_widgets: set = set()
    calc_order = _calc_order_names(pdf)
    for name, node, widgets in _iter_fields(pdf):
        # Field-level events are reported on the page of the field's first widget.
        first_page = next((widget_pages[_key(w)] for w in widgets if _key(w) in widget_pages), None)
        holders: list[tuple[Dictionary, int | None]] = [(node, first_page)]
        for w in widgets:
            seen_widgets.add(_key(w))
            if "/T" not in w:  # a kid widget; a merged field/widget is the node itself
                holders.append((w, widget_pages.get(_key(w))))
        for holder, wpage in holders:
            base = {"field": name, "page": wpage + 1 if wpage is not None else None}
            if holder.get("/Subtype") == Name.Widget and _is_dict(holder.get("/A")):
                for row in rows(holder.A, {**base, "event": "mouse-up", "trigger": "A"}):
                    field_actions.append(row)
                    risks += _action_flags(row, f"Field '{name}' mouse-up")
            faa = holder.get("/AA")
            if _is_dict(faa):
                for k, v in faa.items():
                    label = FIELD_EVENT_LABELS.get(k, k[1:])
                    for row in rows(v, {**base, "event": label, "trigger": k[1:]}):
                        field_actions.append(row)
                        risks += _action_flags(row, f"Field '{name}' {label}")

    # Other annotations (links, screens, orphan widgets).
    annot_actions: list[dict[str, Any]] = []
    uris: list[str] = []
    nav_links = 0
    for i, pg in enumerate(pdf.pages):
        annots = pg.obj.get("/Annots")
        if not isinstance(annots, Array):
            continue
        for a in annots:
            if not _is_dict(a) or (_key(a) is not None and _key(a) in seen_widgets):
                continue
            sub = str(a.get("/Subtype", Name("/Unknown")))[1:]
            sources: list[tuple[str, Any]] = []
            if _is_dict(a.get("/A")):
                sources.append(("activate", a.A))
            if _is_dict(a.get("/AA")):
                sources += [(ANNOT_EVENT_LABELS.get(k, k[1:]), v) for k, v in a.AA.items()]
            for event, act in sources:
                for row in rows(act, {"page": i + 1, "annotation": sub, "event": event}):
                    row["page"] = i + 1
                    if row["type"] == "URI" and not row.get("code"):
                        uris.append(row["target"])
                    elif row["type"] in ("GoTo", "Named") and not row.get("code"):
                        nav_links += 1
                        continue
                    if len(annot_actions) < _MAX_ANNOT_ROWS:
                        annot_actions.append(row)
                    risks += _action_flags(row, f"Page {i + 1} {sub} annotation")
    if uris:
        hosts = sorted({urlparse(u).netloc or u[:40] for u in uris})
        shown = ", ".join(hosts[:5]) + (f" and {len(hosts) - 5} more" if len(hosts) > 5 else "")
        risks.append(_flag("Annotations", "web-links", "low", f"{len(uris)} web link(s) to {shown}"))

    # Bookmarks (outline items) can carry actions too.
    bookmark_actions: list[dict[str, Any]] = []
    for title, item in _iter_outline(pdf):
        if not _is_dict(item.get("/A")):
            continue
        for row in rows(item.A, {"bookmark": title, "event": "activate"}):
            if row["type"] in ("GoTo", "Named", "URI") and not row.get("code"):
                nav_links += 1
                continue
            if len(bookmark_actions) < _MAX_ANNOT_ROWS:
                bookmark_actions.append(row)
            risks += _action_flags(row, f"Bookmark '{title}'")

    # Anything executable that none of the places above reference (e.g. annotations missing from
    # /Annots, or structure elements). Objects nothing references are not written on save and never run.
    other_actions: list[dict[str, Any]] = []
    candidates = [
        obj
        for obj in pdf.objects
        if _is_dict(obj)
        and _key(obj) not in seen_actions
        and (obj.get("/S") in _RISKY_ACTION_TYPES or (obj.get("/S") is not None and "/JS" in obj))
    ]
    reachable = _reachable(pdf) if candidates else set()
    for obj in candidates:
        if _key(obj) in seen_actions or _key(obj) not in reachable:
            continue
        for row in rows(obj, {"object": f"{obj.objgen[0]} {obj.objgen[1]} R", "event": "other"}):
            if row["type"] in ("GoTo", "Named", "URI") and not row.get("code"):
                continue
            if len(other_actions) < _MAX_ANNOT_ROWS:
                other_actions.append(row)
            risks += _action_flags(row, f"Object {row['object']}")

    xfa = _xfa_scripts(pdf)
    if xfa:
        risks.append(
            _flag(
                "XFA form",
                "xfa-scripts",
                "medium",
                f"{xfa} XFA <script> element(s) (not editable here; strip with remove-all)",
            )
        )

    js_count = (
        sum(1 for r in doc_scripts if r["code"])
        + sum(1 for r in open_rows if r.get("code"))
        + sum(
            1
            for r in doc_actions + page_actions + field_actions + annot_actions + bookmark_actions + other_actions
            if r.get("code")
        )
    )
    if not include_code:
        groups = (doc_scripts, doc_actions, page_actions, field_actions, annot_actions, bookmark_actions, other_actions)
        for group in groups:
            for r in group:
                if r.get("code") and len(r["code"]) > 2000:
                    r["code"] = r["code"][:2000] + "\n/* ...truncated... */"
    for r in field_actions:
        if r["event"] == "calculate":
            r["calc_order"] = calc_order.index(r["field"]) + 1 if r["field"] in calc_order else None
    risks.sort(key=lambda f: -_SEVERITY_RANK[f["severity"]])
    level = risk_level(risks)
    return {
        "risk_level": level,
        "javascript_count": js_count,
        "document_script_count": len(doc_scripts),
        "page_action_count": len(page_actions),
        "field_action_count": len(field_actions),
        "annotation_action_count": len(annot_actions),
        "bookmark_action_count": len(bookmark_actions),
        "other_action_count": len(other_actions),
        "navigation_links": nav_links,
        "xfa_scripts": xfa,
        "open_action": open_action,
        "document_scripts": doc_scripts,
        "document_actions": doc_actions,
        "page_actions": page_actions,
        "field_actions": field_actions,
        "annotation_actions": annot_actions,
        "bookmark_actions": bookmark_actions,
        "other_actions": other_actions,
        "calc_order": calc_order,
        "risks": risks,
    }


def _syntax(code: str) -> str:
    if not code:
        return "empty"
    errors = [p for p in lint_js(code)["problems"] if p["severity"] == "error"]
    return "ok" if not errors else f"line {errors[0]['line']}: {errors[0]['message']}"


def _calc_order_names(pdf: pikepdf.Pdf) -> list[str]:
    acro = pdf.Root.get("/AcroForm")
    co = acro.get("/CO") if _is_dict(acro) else None
    if not isinstance(co, Array):
        return []
    names_by_key = {_key(node): name for name, node, _ in _iter_fields(pdf)}
    return [names_by_key.get(_key(x), "?") for x in co]


# ---- write operations ---------------------------------------------------------------------------


def _js_tree(pdf: pikepdf.Pdf, create: bool) -> NameTree | None:
    names = pdf.Root.get("/Names")
    if not _is_dict(names):
        if not create:
            return None
        pdf.Root.Names = pdf.make_indirect(Dictionary())
        names = pdf.Root.Names
    js = names.get("/JavaScript")
    if _is_dict(js):
        return NameTree(js)
    if not create:
        return None
    nt = NameTree.new(pdf)
    names.JavaScript = nt.obj
    return nt


def _drop_empty_tree(pdf: pikepdf.Pdf, nt: NameTree) -> None:
    if len(nt) == 0:
        names = pdf.Root.get("/Names")
        if _is_dict(names) and "/JavaScript" in names:
            del names["/JavaScript"]


def add_document_scripts(pdf: pikepdf.Pdf, scripts: dict[str, str]) -> tuple[list[str], list[str], list[str]]:
    """Add or replace named document-level scripts. Returns (added, replaced, warnings)."""
    nt = _js_tree(pdf, create=True)
    assert nt is not None
    added, replaced, warnings = [], [], []
    for name, code in scripts.items():
        name = name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="Script names cannot be empty")
        _check_code(code, f"script '{name}'")
        (replaced if name in nt else added).append(name)
        nt[name] = _js_action(pdf, code)
        warnings += _lint_warnings(code, f"Script '{name}'")
    return added, replaced, warnings


def remove_document_scripts(pdf: pikepdf.Pdf, names: list[str]) -> tuple[list[str], list[str]]:
    nt = _js_tree(pdf, create=False)
    removed, missing = [], []
    for name in names:
        if nt is not None and name in nt:
            del nt[name]
            removed.append(name)
        else:
            missing.append(name)
    if nt is not None:
        _drop_empty_tree(pdf, nt)
    if not removed:
        raise HTTPException(status_code=404, detail=f"No document script named {', '.join(repr(n) for n in missing)}")
    return removed, missing


_ZOOM_FITS = {"fit": "/Fit", "fit-page": "/Fit", "fit-width": "/FitH", "fit-height": "/FitV", "fit-visible": "/FitB"}


def _destination(pdf: pikepdf.Pdf, page: int, zoom: float | str | None) -> Array:
    if page > len(pdf.pages):
        raise HTTPException(
            status_code=400, detail=f"Page {page} is out of range (document has {len(pdf.pages)} pages)"
        )
    pobj = pdf.pages[page - 1].obj
    if zoom is None or (isinstance(zoom, str) and zoom.strip().lower() in ("", "inherit", "default")):
        return Array([pobj, Name.XYZ, None, None, None])
    if isinstance(zoom, str):
        z = zoom.strip().lower().rstrip("%")
        if z in _ZOOM_FITS:
            fit = Name(_ZOOM_FITS[z])
            return Array([pobj, fit, None]) if fit in (Name.FitH, Name.FitV) else Array([pobj, fit])
        try:
            zoom = float(z)
        except ValueError as e:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid zoom '{zoom}'. Use a percentage or fit, fit-width, fit-height, fit-visible",
            ) from e
    if not 1 <= float(zoom) <= 6400:
        raise HTTPException(status_code=400, detail="Zoom must be between 1 and 6400 percent")
    return Array([pobj, Name.XYZ, None, None, float(zoom) / 100])


def set_open_action(pdf: pikepdf.Pdf, js: str | None, page: int | None, zoom: float | str | None) -> dict[str, Any]:
    """Set ``/OpenAction``: a destination array, a JavaScript action, or a GoTo chained to JavaScript."""
    if js is None and page is None:
        raise HTTPException(status_code=400, detail="Provide js, or page (and optionally zoom), for the open action")
    if js is not None:
        _check_code(js)
    if page is not None:
        dest = _destination(pdf, page, zoom)
        if js is None:
            pdf.Root.OpenAction = dest
            return {"type": "GoTo", "page": page}
        goto = Dictionary(Type=Name.Action, S=Name.GoTo, D=dest, Next=_js_action(pdf, js))
        pdf.Root.OpenAction = pdf.make_indirect(goto)
        return {"type": "GoTo+JavaScript", "page": page}
    pdf.Root.OpenAction = _js_action(pdf, js or "")
    return {"type": "JavaScript", "page": None}


def _page_indexes(spec: str, n: int) -> list[int]:
    try:
        return parse_page_spec(spec or "all", n)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid page selection: {e}") from e


def set_page_action(pdf: pikepdf.Pdf, page: int, event: str, js: str, mode: str) -> None:
    if page > len(pdf.pages):
        raise HTTPException(
            status_code=400, detail=f"Page {page} is out of range (document has {len(pdf.pages)} pages)"
        )
    _check_code(js)
    pobj = pdf.pages[page - 1].obj
    if not _is_dict(pobj.get("/AA")):
        pobj.AA = Dictionary()
    _set_or_append(pdf, pobj.AA, PAGE_EVENTS[event], js, mode)


def remove_page_actions(pdf: pikepdf.Pdf, pages: str, event: str) -> int:
    keys = list(PAGE_EVENTS.values()) if event == "both" else [PAGE_EVENTS[event]]
    removed = 0
    for i in _page_indexes(pages, len(pdf.pages)):
        pobj = pdf.pages[i].obj
        aa = pobj.get("/AA")
        if not _is_dict(aa):
            continue
        for k in keys:
            if k in aa:
                removed += sum(1 for _ in _chain(aa[k]))
                del aa[k]
        if not aa.keys():
            del pobj["/AA"]
    return removed


def _find_field(pdf: pikepdf.Pdf, name: str) -> tuple[Dictionary, list[Dictionary]]:
    fields = list(_iter_fields(pdf))
    if not fields:
        raise HTTPException(status_code=404, detail="This PDF has no form fields")
    for fq, node, widgets in fields:
        if fq == name:
            return node, widgets
    known = ", ".join(fq for fq, _, w in fields if w)[:400]
    raise HTTPException(status_code=404, detail=f"No field named '{name}'. Fields: {known}")


def _calc_order(pdf: pikepdf.Pdf, node: Dictionary, add: bool) -> None:
    acro = pdf.Root.AcroForm
    co = acro.get("/CO")
    if add:
        if not isinstance(co, Array):
            acro.CO = Array()
            co = acro.CO
        if not node.is_indirect:
            return
        if all(_key(x) != _key(node) for x in co):
            co.append(node)
    elif isinstance(co, Array):
        kept = [x for x in co if _key(x) != _key(node)]
        if kept:
            acro.CO = Array(kept)
        else:
            del acro["/CO"]


def set_field_action(pdf: pikepdf.Pdf, field: str, event: str, js: str, mode: str) -> dict[str, Any]:
    """Field events go on the field's ``/AA``; widget events on every widget (mouse-up on ``/A``)."""
    ev = _field_event(event)
    _check_code(js)
    node, widgets = _find_field(pdf, field)
    if ev in FIELD_EVENTS:
        if not _is_dict(node.get("/AA")):
            node.AA = Dictionary()
        _set_or_append(pdf, node.AA, FIELD_EVENTS[ev], js, mode)
        if ev == "calculate":
            _calc_order(pdf, node, add=True)
        return {"field": field, "event": ev, "widgets": 0}
    if not widgets:
        raise HTTPException(status_code=400, detail=f"Field '{field}' has no widgets to attach a {ev} action to")
    for w in widgets:
        if ev == "mouse-up":
            _set_or_append(pdf, w, "/A", js, mode)
        else:
            if not _is_dict(w.get("/AA")):
                w.AA = Dictionary()
            _set_or_append(pdf, w.AA, WIDGET_EVENTS[ev], js, mode)
    return {"field": field, "event": ev, "widgets": len(widgets)}


def remove_field_actions(pdf: pikepdf.Pdf, field: str | None, event: str | None) -> int:
    ev = _field_event(event) if event and event.strip().lower() not in ("all", "any", "*") else None
    if field:
        node, widgets = _find_field(pdf, field)
        targets = [(node, widgets)]
    else:
        targets = [(n, w) for _, n, w in _iter_fields(pdf)]
    removed = 0
    for node, widgets in targets:
        holders = [node] + [w for w in widgets if "/T" not in w]  # kid widgets (the node may be one)
        for h in holders:
            aa = h.get("/AA")
            if _is_dict(aa):
                for k in list(aa.keys()):
                    label = FIELD_EVENT_LABELS.get(k)
                    if ev is None or label == ev:
                        removed += sum(1 for _ in _chain(aa[k]))
                        del aa[k]
                if not aa.keys():
                    del h["/AA"]
            if (ev is None or ev == "mouse-up") and h.get("/Subtype") == Name.Widget and _is_dict(h.get("/A")):
                removed += sum(1 for _ in _chain(h.A))
                del h["/A"]
        if ev in (None, "calculate"):
            _calc_order(pdf, node, add=False)
    return removed


def set_document_action(pdf: pikepdf.Pdf, event: str, js: str, mode: str) -> None:
    """Install a document event script (``/Root /AA /WC`` ... ``/DP``)."""
    _check_code(js)
    root = pdf.Root
    if not _is_dict(root.get("/AA")):
        root.AA = Dictionary()
    _set_or_append(pdf, root.AA, DOC_EVENT_KEYS[event], js, mode)


def remove_document_actions(pdf: pikepdf.Pdf, event: str) -> int:
    root = pdf.Root
    aa = root.get("/AA")
    if not _is_dict(aa):
        return 0
    keys = list(DOC_EVENT_KEYS.values()) if event == "all" else [DOC_EVENT_KEYS[event]]
    removed = 0
    for k in keys:
        if k in aa:
            removed += max(1, sum(1 for _ in _chain(aa[k])))
            del aa[k]
    if not aa.keys():
        del root["/AA"]
    return removed


def set_calc_order(pdf: pikepdf.Pdf, order: list[str]) -> dict[str, Any]:
    """Rewrite ``/AcroForm /CO``: the listed fields first, in order, then any other calculated field."""
    fields = list(_iter_fields(pdf))
    if not fields:
        raise HTTPException(status_code=404, detail="This PDF has no form fields")
    by_name = {name: node for name, node, _ in fields}
    seen: set[str] = set()
    names: list[str] = []
    for raw in order:
        n = (raw or "").strip()
        if not n or n in seen:
            continue
        if n not in by_name:
            raise HTTPException(status_code=400, detail=f"No field named '{n}'")
        seen.add(n)
        names.append(n)
    if not names:
        raise HTTPException(status_code=400, detail="Give at least one field name")

    def has_calc(node: Dictionary) -> bool:
        aa = node.get("/AA")
        return _is_dict(aa) and "/C" in aa

    warnings = [
        f"'{n}' has no calculate script; it is listed but does nothing" for n in names if not has_calc(by_name[n])
    ]
    appended = [n for n, node, _ in fields if n not in seen and has_calc(node)]
    nodes = []
    for n in names + appended:
        node = by_name[n]
        if not node.is_indirect:
            node = pdf.make_indirect(node)
        nodes.append(node)
    pdf.Root.AcroForm.CO = Array(nodes)
    return {"calc_order": names + appended, "appended": appended, "warnings": warnings}


class _Stripper:
    """Removes JavaScript (and optionally Launch) actions everywhere, keeping the rest of each chain."""

    def __init__(self, strip_launch: bool) -> None:
        self.strip_launch = strip_launch
        self.js = 0
        self.launch = 0
        # objgen -> (replacement list, js removed, launch removed) for actions already pruned. Shared
        # action objects are pruned once; every later holder gets the same replacement (and counts).
        self._done: dict[tuple[int, int], tuple[list[Dictionary], int, int]] = {}
        self._active: set[tuple[int, int]] = set()

    def _doomed(self, a: Dictionary) -> bool:
        s = a.get("/S")
        if s == Name.JavaScript:
            self.js += 1
            return True
        if self.strip_launch and s == Name.Launch:
            self.launch += 1
            return True
        return False

    def prune(self, action: Any) -> list[Dictionary]:
        """Actions that replace ``action`` in its chain once doomed ones are removed."""
        if not _is_dict(action):
            return []
        k = _key(action)
        if k is not None:
            if k in self._done:
                kept, js, launch = self._done[k]
                self.js += js
                self.launch += launch
                return list(kept)
            if k in self._active:  # a /Next cycle back to an action being pruned: keep the link
                return [action]
            self._active.add(k)
        js0, l0 = self.js, self.launch
        kept = self._prune(action)
        if k is not None:
            self._active.discard(k)
            self._done[k] = (kept, self.js - js0, self.launch - l0)
        return list(kept)

    def _prune(self, action: Dictionary) -> list[Dictionary]:
        nxt = action.get("/Next")
        kept_next: list[Dictionary] = []
        if _is_dict(nxt):
            kept_next = self.prune(nxt)
        elif isinstance(nxt, Array):
            for x in list(nxt):
                kept_next += self.prune(x)
        if self._doomed(action):
            return kept_next
        if "/JS" in action:  # e.g. a Rendition action carrying a script
            del action["/JS"]
            self.js += 1
        if "/Next" in action:
            del action["/Next"]
        if len(kept_next) == 1:
            action.Next = kept_next[0]
        elif kept_next:
            action.Next = Array(kept_next)
        return [action]

    def head(self, action: Any) -> Dictionary | None:
        kept = self.prune(action)
        if not kept:
            return None
        first = kept[0]
        if len(kept) > 1:
            nxt = first.get("/Next")
            rest = [nxt] if _is_dict(nxt) else list(nxt) if isinstance(nxt, Array) else []
            have = {_key(x) for x in rest if _key(x) is not None}
            rest += [x for x in kept[1:] if _key(x) is None or _key(x) not in have]
            first.Next = Array(rest)
        return first

    def run(self, holder: Dictionary, key: str) -> tuple[int, int]:
        """Clean ``holder[key]`` (an action); returns the (js, launch) counts it removed."""
        js0, l0 = self.js, self.launch
        new = self.head(holder[key])
        if new is None:
            del holder[key]
        elif new is not holder[key]:
            holder[key] = new
        return self.js - js0, self.launch - l0

    def clean_aa(self, holder: Dictionary) -> tuple[int, int]:
        aa = holder.get("/AA")
        js = launch = 0
        if _is_dict(aa):
            for k in list(aa.keys()):
                a, b = self.run(aa, k)
                js, launch = js + a, launch + b
            if not aa.keys():
                del holder["/AA"]
        return js, launch


def remove_all(pdf: pikepdf.Pdf, strip_launch: bool, strip_xfa: bool) -> dict[str, int]:
    """Strip every script: the name tree, the open action, document/page/field/annotation actions."""
    counts = {
        "document_scripts": 0,
        "open_action": 0,
        "document_actions": 0,
        "page_actions": 0,
        "field_actions": 0,
        "annotation_actions": 0,
        "launch_actions": 0,
        "other": 0,
        "xfa_scripts": 0,
        "calculation_order": 0,
    }
    st = _Stripper(strip_launch)
    root = pdf.Root

    def add(cat: str, res: tuple[int, int]) -> None:
        counts[cat] += res[0]
        counts["launch_actions"] += res[1]

    names = root.get("/Names")
    if _is_dict(names) and "/JavaScript" in names:
        try:
            counts["document_scripts"] = len(NameTree(names.JavaScript))
        except (pikepdf.PdfError, ValueError):
            counts["document_scripts"] = 1
        del names["/JavaScript"]
    if _is_dict(root.get("/OpenAction")):
        add("open_action", st.run(root, "/OpenAction"))
    add("document_actions", st.clean_aa(root))

    field_keys: set = set()
    for _, node, widgets in _iter_fields(pdf):
        for h in [node, *widgets]:
            k = _key(h)
            if k is not None:
                if k in field_keys:
                    continue
                field_keys.add(k)
            add("field_actions", st.clean_aa(h))
            if h.get("/Subtype") == Name.Widget and _is_dict(h.get("/A")):
                add("field_actions", st.run(h, "/A"))
    acro = root.get("/AcroForm")
    if _is_dict(acro):
        # Without calculate scripts the calculation order is meaningless; drop it.
        if isinstance(acro.get("/CO"), Array) and counts["field_actions"]:
            counts["calculation_order"] = len(acro.CO)
            del acro["/CO"]
        if strip_xfa and "/XFA" in acro:
            counts["xfa_scripts"] = _xfa_scripts(pdf)
            del acro["/XFA"]

    for pg in pdf.pages:
        add("page_actions", st.clean_aa(pg.obj))
        annots = pg.obj.get("/Annots")
        if not isinstance(annots, Array):
            continue
        for a in annots:
            if not _is_dict(a) or _key(a) in field_keys:
                continue
            cat = "field_actions" if a.get("/Subtype") == Name.Widget else "annotation_actions"
            add(cat, st.clean_aa(a))
            if _is_dict(a.get("/A")):
                add(cat, st.run(a, "/A"))

    # Sweep: every dictionary still reachable (outline items, annotations missing from /Annots,
    # structure elements, custom keys...). Any key holding a doomed action is cleaned; prune results
    # are cached per object, so actions already handled above are not counted twice.
    _, holders = _walk(pdf)
    for obj in holders:
        if obj.get("/S") is not None and ("/JS" in obj or obj.get("/S") == Name.Launch):
            continue  # an action itself: handled through whatever holds it
        add("other", st.clean_aa(obj))
        for k in list(obj.keys()):
            if k in ("/AA", "/Parent", "/P", "/Kids", "/Pg"):
                continue
            act = obj.get(k)
            if (
                _is_dict(act)
                and "/S" in act
                and any(
                    _is_dict(x) and (x.get("/S") in (Name.JavaScript, Name.Launch) or "/JS" in x) for x in _chain(act)
                )
            ):
                add("other", st.run(obj, k))
    return counts


# ---- linter -------------------------------------------------------------------------------------

_KEYWORDS = set(
    """break case catch class const continue debugger default delete do else export extends finally for function
    if import in instanceof let new return super switch this throw try typeof var void while with yield of get set
    null true false undefined async await static""".split()
)
_JS_GLOBALS = set(
    """Array Boolean Date Error EvalError Function Infinity JSON Math NaN Number Object RangeError ReferenceError
    RegExp String SyntaxError TypeError URIError Map Set WeakMap Symbol Promise Proxy Reflect ArrayBuffer Uint8Array
    Int8Array Uint16Array Int16Array Uint32Array Int32Array Float32Array Float64Array DataView Intl BigInt
    arguments decodeURI decodeURIComponent encodeURI encodeURIComponent escape unescape eval isFinite isNaN
    parseFloat parseInt globalThis XML""".split()
)
_ACROBAT_GLOBALS = set(
    """app event util console color global display font border style highlight position scaleHow scaleWhen
    zoomtype cursor Collab identity security SOAP search spell media ADBC Net Doc Field Annotation Bookmark
    Data Template OCG Report Thermometer TTS PlugIn PrintParams FullScreen RDN Span Icon Link Sound Index
    Events Dialog FDF XFA xfa catalog persistentData trans subForms
    getField getNthFieldName numFields numPages pageNum print resetForm submitForm mailDoc mailForm exportAsFDF
    exportAsXFDF exportAsText importAnFDF importAnXFDF importTextData addField removeField getAnnot getAnnots
    addAnnot info path documentFileName dirty calculateNow calculate scroll zoom layout bookmarkRoot closeDoc
    saveAs getPageNthWord getPageNumWords getPageNthWordQuads addScript setAction setPageAction getURL
    exportDataObject importDataObject getDataObject dataObjects createDataObject removeDataObject
    selectPageNthWord extractPages insertPages deletePages replacePages movePage newPage spawnPageFromTemplate
    templates createTemplate getTemplate removeTemplate flattenPages getOCGs addWatermarkFromText
    addWatermarkFromFile getPageLabel setPageLabels getPageRotation setPageRotations getPageBox setPageBoxes
    getPrintParams gotoNamedDest syncAnnotScan metadata title author subject keywords creator producer
    creationDate modDate filesize URL external hidden icons getIcon addIcon removeIcon importIcon
    getLinks addLink removeLinks getSound importSound mouseX mouseY numTemplates baseURL disclosed
    requiredFields delay docID fileName securityHandler viewState zoomType addRequirement removeRequirement
    getLegalWarnings setFocus getColorConvertAction colorConvertPage addThumbnails removeThumbnails
    addRecipientListCryptFilter encryptForRecipients encryptUsingPolicy getField print
    AFNumber_Format AFNumber_Keystroke AFPercent_Format AFPercent_Keystroke AFDate_Format AFDate_Keystroke
    AFDate_FormatEx AFDate_KeystrokeEx AFTime_Format AFTime_Keystroke AFTime_FormatEx AFTime_KeystrokeEx
    AFSpecial_Format AFSpecial_Keystroke AFSpecial_KeystrokeEx AFSimple AFSimple_Calculate AFRange_Validate
    AFMakeNumber AFMergeChange AFParseDateEx AFExtractNums AFExactMatch AFMakeArrayFromList""".split()
)
_REGEX_PREV = set(
    "( , = : [ ! & | ? { } ; + - * % < > ~ ^ return typeof case do else in of new delete void throw instanceof".split()
)
_PUNCT = sorted(
    """>>>= ... === !== **= <<= >>= >>> && || ?? ?. => == != <= >= += -= *= /= %= &= |= ^= ++ -- << >> **
    { } ( ) [ ] ; , < > + - * / % & | ^ ! ~ ? : = . @ #""".split(),
    key=len,
    reverse=True,
)
_OPEN = {"(": ")", "[": "]", "{": "}"}
_CLOSE = {v: k for k, v in _OPEN.items()}
_ES6 = {"let", "const", "class", "=>", "`", "async", "await", "..."}


class _Tok:
    __slots__ = ("kind", "value", "line", "col")

    def __init__(self, kind: str, value: str, line: int, col: int) -> None:
        self.kind, self.value, self.line, self.col = kind, value, line, col


def _tokenize(code: str, problems: list[dict[str, Any]]) -> list[_Tok]:
    """A small JavaScript tokenizer: comments, strings, template literals, regex literals, numbers,
    identifiers and punctuators. Records unterminated constructs and unbalanced brackets in ``problems``."""
    toks: list[_Tok] = []
    i, n, line, line_start = 0, len(code), 1, 0
    stack: list[tuple[str, int, int]] = []  # ( [ { and "${" for template substitutions
    template_resume = False
    paren_cond: list[bool] = []  # per open '(': does it follow if/while/for/with?
    cond_close: set[int] = set()  # token indexes of ')' that end such a condition

    def err(msg: str, ln: int, col: int, severity: str = "error") -> None:
        problems.append({"line": ln, "col": col, "severity": severity, "message": msg})

    def prev_sig() -> _Tok | None:
        return toks[-1] if toks else None

    def scan_template(start: int, ln: int, col: int) -> tuple[int, bool]:
        """Scan template text from ``start`` to the closing backtick or a ``${``; returns (index, opened)."""
        nonlocal line, line_start
        j = start
        while j < n:
            c = code[j]
            if c == "\\":
                j += 2
                continue
            if c == "\n":
                line, line_start = line + 1, j + 1
            if c == "`":
                return j + 1, False
            if c == "$" and j + 1 < n and code[j + 1] == "{":
                return j + 2, True
            j += 1
        err("Unterminated template literal", ln, col)
        return n, False

    while i < n:
        c = code[i]
        col = i - line_start + 1
        if template_resume:
            template_resume = False
            j, opened = scan_template(i, line, col)
            if opened:
                stack.append(("${", line, col))
            i = j
            continue
        if c == "\n":
            line, line_start = line + 1, i + 1
            i += 1
            continue
        if c in " \t\r\f\v ﻿  ":
            i += 1
            continue
        if code.startswith("//", i):
            j = code.find("\n", i)
            i = n if j < 0 else j
            continue
        if code.startswith("/*", i):
            j = code.find("*/", i + 2)
            if j < 0:
                err("Unterminated /* comment", line, col)
                break
            seg = code[i:j]
            nl = seg.count("\n")
            if nl:
                line += nl
                line_start = i + seg.rfind("\n") + 1
            i = j + 2
            continue
        if c in "'\"":
            j = i + 1
            while j < n and code[j] != c:
                if code[j] == "\\":
                    if j + 1 < n and code[j + 1] == "\n":
                        line, line_start = line + 1, j + 2
                    j += 2
                    continue
                if code[j] == "\n":
                    break
                j += 1
            if j >= n or code[j] != c:
                err("Unterminated string literal", line, col)
                i = j
                continue
            toks.append(_Tok("string", code[i : j + 1], line, col))
            i = j + 1
            continue
        if c == "`":
            toks.append(_Tok("template", "`", line, col))
            ln = line
            j, opened = scan_template(i + 1, line, col)
            if opened:
                stack.append(("${", ln, col))
            i = j
            continue
        if c.isdigit() or (c == "." and i + 1 < n and code[i + 1].isdigit()):
            m = re.match(
                r"0[xX][0-9a-fA-F_]+n?|0[bB][01_]+n?|0[oO][0-7_]+n?|(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d+)?n?",
                code[i:],
            )
            assert m is not None
            toks.append(_Tok("number", m.group(0), line, col))
            i += len(m.group(0))
            if i < n and (code[i].isalpha() or code[i] == "_"):
                err(f"Unexpected character '{code[i]}' after number", line, i - line_start + 1)
            continue
        if c.isalpha() or c in "_$" or ord(c) > 127 and c.isidentifier():
            j = i + 1
            while j < n and (code[j].isalnum() or code[j] in "_$" or ord(code[j]) > 127 and code[j].isidentifier()):
                j += 1
            toks.append(_Tok("ident", code[i:j], line, col))
            i = j
            continue
        if c == "/":
            p = prev_sig()
            if (
                p is None
                or (p.kind == "punct" and p.value in _REGEX_PREV and p.value not in (")", "]", "}"))
                or (p.value == ")" and len(toks) - 1 in cond_close)  # if (x) /re/.test(s)
                or (p.kind == "ident" and p.value in _REGEX_PREV)
            ):
                j, in_class = i + 1, False
                while j < n:
                    ch = code[j]
                    if ch == "\\":
                        j += 2
                        continue
                    if ch == "\n":
                        break
                    if ch == "[":
                        in_class = True
                    elif ch == "]":
                        in_class = False
                    elif ch == "/" and not in_class:
                        break
                    j += 1
                if j >= n or code[j] != "/":
                    err("Unterminated regular expression", line, col)
                    i = j
                    continue
                j += 1
                while j < n and code[j].isalpha():
                    j += 1
                toks.append(_Tok("regex", code[i:j], line, col))
                i = j
                continue
        for pnc in _PUNCT:
            if code.startswith(pnc, i):
                break
        else:
            err(f"Unexpected character '{c}'", line, col)
            i += 1
            continue
        before = toks[-1] if toks else None
        toks.append(_Tok("punct", pnc, line, col))
        i += len(pnc)
        if pnc in _OPEN:
            stack.append((pnc, line, col))
            if pnc == "(":
                paren_cond.append(
                    before is not None and before.kind == "ident" and before.value in ("if", "while", "for", "with")
                )
        elif pnc in _CLOSE:
            if not stack:
                err(f"Unexpected '{pnc}' with no matching '{_CLOSE[pnc]}'", line, col)
            else:
                top, tl, tc = stack[-1]
                if top == "${" and pnc == "}":
                    stack.pop()
                    toks.pop()
                    template_resume = True
                elif top == _CLOSE[pnc]:
                    stack.pop()
                    if top == "(" and paren_cond and paren_cond.pop():
                        cond_close.add(len(toks) - 1)
                else:
                    want = "}" if top == "${" else _OPEN[top]
                    err(f"Mismatched '{pnc}': expected '{want}' to close '{top}' from line {tl}:{tc}", line, col)
                    stack.pop()
                    if top == "(" and paren_cond:
                        paren_cond.pop()
    for top, tl, tc in stack:
        what = "template substitution '${'" if top == "${" else f"'{top}'"
        err(f"Unclosed {what} (opened at line {tl}:{tc})", tl, tc)
    return toks


def _declared_names(toks: list[_Tok]) -> set[str]:
    """Names introduced by var/let/const/function/catch/params/assignments (approximate, scope-free)."""
    out: set[str] = set()
    for idx, t in enumerate(toks):
        if t.kind != "ident":
            continue
        prev = toks[idx - 1] if idx else None
        nxt = toks[idx + 1] if idx + 1 < len(toks) else None
        if prev is not None and prev.kind == "ident" and prev.value in ("var", "let", "const", "function", "class"):
            out.add(t.value)
        if nxt is not None and nxt.kind == "punct" and nxt.value in ("=", "=>"):
            out.add(t.value)
        if t.value in ("var", "let", "const"):
            # `var a = f(x, y), b, c;`: names after the keyword or a top-level comma, up to `;` / `in` / `of`.
            depth, j = 0, idx + 1
            while j < len(toks):
                v = toks[j].value
                if v in ("(", "[", "{"):
                    depth += 1
                elif v in (")", "]", "}"):
                    if depth == 0:
                        break
                    depth -= 1
                elif depth == 0 and (v == ";" or (toks[j].kind == "ident" and v in ("in", "of"))):
                    break
                elif depth == 0 and toks[j].kind == "ident" and toks[j - 1].value in (",", t.value):
                    out.add(v)
                j += 1
    # Parameters: identifiers inside the parentheses right after `function [name]`, `catch` or before `=>`.
    for idx, t in enumerate(toks):
        start = None
        if t.kind == "ident" and t.value in ("function", "catch"):
            j = idx + 1
            if j < len(toks) and toks[j].kind == "ident":
                j += 1
            if j < len(toks) and toks[j].value == "(":
                start = j
        elif t.value == "=>" and idx and toks[idx - 1].value == ")":
            depth, j = 0, idx - 1
            while j >= 0:
                if toks[j].value == ")":
                    depth += 1
                elif toks[j].value == "(":
                    depth -= 1
                    if depth == 0:
                        break
                j -= 1
            start = j if j >= 0 else None
        if start is None:
            continue
        depth, j = 0, start
        while j < len(toks):
            v = toks[j].value
            if v == "(":
                depth += 1
            elif v == ")":
                depth -= 1
                if depth == 0:
                    break
            elif toks[j].kind == "ident" and depth == 1 and toks[j - 1].value in ("(", ",", "..."):
                out.add(v)
            j += 1
    return out


_GETFIELD = re.compile(r"\bgetField\s*\(\s*(['\"])((?:\\.|(?!\1).)*)\1\s*\)")


def lint_js(code: str, known_globals: list[str] | None = None, field_names: set[str] | None = None) -> dict[str, Any]:
    """Static syntax check (tokenizer + bracket balance), unknown-global and compatibility warnings,
    and the risk report. No code is executed."""
    problems: list[dict[str, Any]] = []
    toks = _tokenize(code, problems)
    known = _KEYWORDS | _JS_GLOBALS | _ACROBAT_GLOBALS | set(known_globals or []) | _declared_names(toks)
    unknown: dict[str, _Tok] = {}
    es6: dict[str, _Tok] = {}
    for idx, t in enumerate(toks):
        if t.value in _ES6 and (t.kind != "string"):
            es6.setdefault(t.value, t)
        if t.kind != "ident" or t.value in known:
            continue
        prev = toks[idx - 1] if idx else None
        nxt = toks[idx + 1] if idx + 1 < len(toks) else None
        if prev is not None and prev.value in (".", "?."):
            continue  # property access
        if nxt is not None and nxt.value == ":" and (prev is None or prev.value in ("{", ",")):
            continue  # object key or label
        unknown.setdefault(t.value, t)
    for name, t in unknown.items():
        problems.append(
            {
                "line": t.line,
                "col": t.col,
                "severity": "warning",
                "message": f"'{name}' is not a known JavaScript or Acrobat global (typo, or defined elsewhere?)",
            }
        )
    for feat, t in es6.items():
        problems.append(
            {
                "line": t.line,
                "col": t.col,
                "severity": "info",
                "message": f"'{feat}' needs a modern JavaScript engine; older viewers may reject it",
            }
        )
    for t in toks:
        if t.kind == "ident" and t.value == "with":
            problems.append(
                {"line": t.line, "col": t.col, "severity": "warning", "message": "'with' statements are error-prone"}
            )
    if field_names is not None:
        for m in _GETFIELD.finditer(code):
            fname = m.group(2)
            if fname not in field_names and not any(f.startswith(fname + ".") for f in field_names):
                problems.append(
                    {
                        "line": _line_of(code, m.start()),
                        "col": m.start() - code.rfind("\n", 0, m.start()),
                        "severity": "warning",
                        "message": f"getField('{fname}'): the document has no field with that name",
                    }
                )
    for p in problems:
        p["status"] = {"error": "fail", "warning": "warn", "info": "info"}[p["severity"]]
    problems.sort(key=lambda p: (p["line"], p["col"]))
    risks = analyze_js(code, "code")
    errors = sum(1 for p in problems if p["severity"] == "error")
    return {
        "valid": errors == 0,
        "error_count": errors,
        "warning_count": sum(1 for p in problems if p["severity"] == "warning"),
        "lines": code.count("\n") + 1 if code else 0,
        "tokens": len(toks),
        "risk_level": risk_level(risks),
        "problems": problems,
        "risks": risks,
    }


# ---- snippet library ----------------------------------------------------------------------------

SNIPPETS: list[dict[str, str]] = [
    {
        "id": "sum-fields",
        "name": "Sum fields",
        "attach_to": "Field: calculate (the total field)",
        "description": "Adds up the listed fields and shows the total.",
        "code": (
            'var names = ["Item1", "Item2", "Item3"];\n'
            "var total = 0;\n"
            "for (var i = 0; i < names.length; i++) {\n"
            "  var f = this.getField(names[i]);\n"
            "  if (f !== null) {\n"
            "    var v = Number(f.value);\n"
            "    if (!isNaN(v)) total += v;\n"
            "  }\n"
            "}\n"
            "event.value = total;\n"
        ),
    },
    {
        "id": "validate-email",
        "name": "Validate e-mail address",
        "attach_to": "Field: validate",
        "description": "Rejects values that are not a plausible e-mail address.",
        "code": (
            'if (event.value !== "" && !/^[^\\s@]+@[^\\s@]+\\.[^\\s@]{2,}$/.test(event.value)) {\n'
            '  app.alert("Please enter a valid e-mail address.");\n'
            "  event.rc = false;\n"
            "}\n"
        ),
    },
    {
        "id": "todays-date",
        "name": "Fill in today's date",
        "attach_to": "Document script or page open",
        "description": "Puts today's date into an empty Date field.",
        "code": (
            'var f = this.getField("Date");\n'
            'if (f !== null && f.value === "") {\n'
            '  f.value = util.printd("yyyy-mm-dd", new Date());\n'
            "}\n"
        ),
    },
    {
        "id": "show-hide-field",
        "name": "Show or hide a field",
        "attach_to": "Field (check box): mouse-up",
        "description": "Shows the Details field while the check box is ticked and hides it otherwise.",
        "code": (
            'var target = this.getField("Details");\n'
            "if (target !== null) {\n"
            '  target.display = event.target.value === "Off" ? display.hidden : display.visible;\n'
            "}\n"
        ),
    },
    {
        "id": "print-dialog",
        "name": "Open the print dialog",
        "attach_to": "Button: mouse-up",
        "description": "Opens the full print dialog for this document.",
        "code": (
            "var pp = this.getPrintParams();\npp.interactive = pp.constants.interactionLevel.full;\nthis.print(pp);\n"
        ),
    },
    {
        "id": "go-to-page",
        "name": "Go to a page",
        "attach_to": "Button: mouse-up",
        "description": "Jumps to page 3 (page numbers in scripts start at 0).",
        "code": "this.pageNum = 2;\n",
    },
    {
        "id": "set-required",
        "name": "Make a field required",
        "attach_to": "Field: validate, or document script",
        "description": "Marks the Email field as required when Contact me is ticked.",
        "code": (
            'var email = this.getField("Email");\n'
            'var contact = this.getField("ContactMe");\n'
            "if (email !== null && contact !== null) {\n"
            '  email.required = contact.value !== "Off";\n'
            "}\n"
        ),
    },
    {
        "id": "uppercase",
        "name": "Force upper case",
        "attach_to": "Field: keystroke",
        "description": "Converts typed characters to upper case.",
        "code": "if (!event.willCommit) {\n  event.change = event.change.toUpperCase();\n}\n",
    },
    {
        "id": "digits-only",
        "name": "Digits only",
        "attach_to": "Field: keystroke",
        "description": "Blocks anything other than the digits 0-9 while typing.",
        "code": "if (!event.willCommit && /[^0-9]/.test(event.change)) {\n  event.rc = false;\n}\n",
    },
    {
        "id": "currency-format",
        "name": "Currency format",
        "attach_to": "Field: format",
        "description": "Shows the value with two decimals, thousands separators and a $ sign.",
        "code": 'AFNumber_Format(2, 0, 0, 0, "$", true);\n',
    },
    {
        "id": "reset-confirm",
        "name": "Clear the form (with confirmation)",
        "attach_to": "Button: mouse-up",
        "description": "Asks before clearing every field.",
        "code": 'if (app.alert("Clear all fields?", 2, 2) === 4) {\n  this.resetForm();\n}\n',
    },
]


# ---- endpoints ----------------------------------------------------------------------------------


@router.get("/snippets")
def snippets():
    """Library of safe, commonly needed Acrobat JavaScript snippets."""
    return {"snippets": SNIPPETS}


@router.post("/lint", response_model=ToolResult)
def lint(req: LintRequest):
    fields: set[str] | None = None
    if req.file_id:
        pdf, _ = _open(req.file_id, req.password)
        with pdf:
            fields = {name for name, _, _ in _iter_fields(pdf)}
    return ToolResult(data=lint_js(req.code, req.known_globals, fields))


@router.get("/{file_id}")
def get_inventory(file_id: str, password: str | None = Query(default=None)):
    """Every script and action in the document, with a static risk analysis."""
    pdf, sf = _open(file_id, password)
    with pdf:
        data = inventory(pdf)
        page_count = len(pdf.pages)
    return {"file_id": file_id, "name": sf.name, "page_count": page_count, **data}


@router.post("/document", response_model=ToolResult)
def add_document(req: DocumentScriptsRequest):
    pdf, sf = _open(req.file_id, req.password)
    with pdf:
        added, replaced, warnings = add_document_scripts(pdf, req.scripts)
        res = _save(pdf, sf, "-scripts")
    res.data = {"added": added, "replaced": replaced}
    res.warnings = warnings
    return res


@router.post("/document/remove", response_model=ToolResult)
def remove_document(req: DocumentScriptsRemoveRequest):
    pdf, sf = _open(req.file_id, req.password)
    with pdf:
        removed, missing = remove_document_scripts(pdf, req.names)
        res = _save(pdf, sf, "-scripts")
    res.data = {"removed": removed}
    res.warnings = [f"No document script named '{n}'" for n in missing]
    return res


@router.post("/open-action", response_model=ToolResult)
def open_action(req: OpenActionRequest):
    pdf, sf = _open(req.file_id, req.password)
    with pdf:
        info = set_open_action(pdf, req.js, req.page, req.zoom)
        res = _save(pdf, sf, "-open-action")
    res.data = {"open_action": info}
    if req.js:
        res.warnings = _lint_warnings(req.js, "Open action")
    return res


@router.post("/open-action/remove", response_model=ToolResult)
def remove_open_action(req: _Base):
    pdf, sf = _open(req.file_id, req.password)
    with pdf:
        oa = pdf.Root.get("/OpenAction")
        if oa is None:
            raise HTTPException(status_code=404, detail="This PDF has no open action")
        kind = "GoTo" if isinstance(oa, Array) else (str(oa.get("/S", Name("/Unknown")))[1:] if _is_dict(oa) else "?")
        del pdf.Root["/OpenAction"]
        res = _save(pdf, sf, "-open-action")
    res.data = {"removed": {"open_action": kind}}
    return res


@router.post("/page-actions", response_model=ToolResult)
def page_action(req: PageActionRequest):
    pdf, sf = _open(req.file_id, req.password)
    with pdf:
        set_page_action(pdf, req.page, req.event, req.js, req.mode)
        res = _save(pdf, sf, "-page-actions")
    res.data = {"page": req.page, "event": req.event, "mode": req.mode}
    res.warnings = _lint_warnings(req.js, f"Page {req.page} {req.event}")
    return res


@router.post("/page-actions/remove", response_model=ToolResult)
def remove_page_action(req: PageActionRemoveRequest):
    pdf, sf = _open(req.file_id, req.password)
    with pdf:
        n = remove_page_actions(pdf, req.pages, req.event)
        if not n:
            raise HTTPException(status_code=404, detail="No matching page actions to remove")
        res = _save(pdf, sf, "-page-actions")
    res.data = {"removed": {"page_actions": n}}
    return res


@router.post("/field-actions", response_model=ToolResult)
def field_action(req: FieldActionRequest):
    pdf, sf = _open(req.file_id, req.password)
    with pdf:
        info = set_field_action(pdf, req.field, req.event, req.js, req.mode)
        res = _save(pdf, sf, "-field-actions")
    res.data = {**info, "mode": req.mode}
    res.warnings = _lint_warnings(req.js, f"Field '{req.field}' {info['event']}")
    return res


@router.post("/field-actions/remove", response_model=ToolResult)
def remove_field_action(req: FieldActionRemoveRequest):
    pdf, sf = _open(req.file_id, req.password)
    with pdf:
        n = remove_field_actions(pdf, req.field, req.event)
        if not n:
            raise HTTPException(status_code=404, detail="No matching field actions to remove")
        res = _save(pdf, sf, "-field-actions")
    res.data = {"removed": {"field_actions": n}}
    return res


@router.post("/remove-all", response_model=ToolResult)
def strip_all(req: RemoveAllRequest):
    pdf, sf = _open(req.file_id, req.password)
    with pdf:
        counts = remove_all(pdf, req.strip_launch, req.strip_xfa)
        res = _save(pdf, sf, "-no-js")
        after = inventory(pdf, include_code=False)
    res.data = {"removed": counts, "total_removed": sum(v for k, v in counts.items() if k != "calculation_order")}
    res.data["remaining_javascript"] = after["javascript_count"]
    res.data["risk_level_after"] = after["risk_level"]
    if after["javascript_count"]:
        res.warnings.append(
            f"{after['javascript_count']} JavaScript action(s) could not be removed; "
            "check the output before trusting it"
        )
    if after["xfa_scripts"]:
        res.warnings.append("The XFA form still contains scripts; run again with strip_xfa to remove the XFA layer")
    return res


@router.post("/document-actions", response_model=ToolResult)
def document_action(req: DocumentActionRequest):
    """Set a document event script: will-close, will-save, did-save, will-print or did-print."""
    pdf, sf = _open(req.file_id, req.password)
    with pdf:
        set_document_action(pdf, req.event, req.js, req.mode)
        res = _save(pdf, sf, "-doc-actions")
    res.data = {"event": req.event, "mode": req.mode}
    res.warnings = _lint_warnings(req.js, f"Document {req.event}")
    return res


@router.post("/document-actions/remove", response_model=ToolResult)
def remove_document_action(req: DocumentActionRemoveRequest):
    pdf, sf = _open(req.file_id, req.password)
    with pdf:
        n = remove_document_actions(pdf, req.event)
        if not n:
            raise HTTPException(status_code=404, detail="No matching document actions to remove")
        res = _save(pdf, sf, "-doc-actions")
    res.data = {"removed": {"document_actions": n}, "event": req.event}
    return res


@router.post("/calc-order", response_model=ToolResult)
def calc_order(req: CalcOrderRequest):
    """Set the form calculation order (``/AcroForm /CO``)."""
    pdf, sf = _open(req.file_id, req.password)
    with pdf:
        info = set_calc_order(pdf, req.order)
        res = _save(pdf, sf, "-calc-order")
    res.data = {"calc_order": info["calc_order"], "appended": info["appended"]}
    res.warnings = list(info["warnings"])
    if info["appended"]:
        res.warnings.append("Calculated fields not in your list were kept at the end: " + ", ".join(info["appended"]))
    return res


@router.post("/run", response_model=ToolResult)
def run(req: RunRequest):
    """Single entry point for the generic tool form."""
    a = req.action
    if a == "list":
        pdf, _ = _open(req.file_id, req.password)
        with pdf:
            data = inventory(pdf, include_code=False)
        warnings = []
        if data["risk_level"] == "high":
            warnings.append(
                "High-risk JavaScript or actions found; review the risks table or use 'Remove all JavaScript'"
            )
        return ToolResult(data=data, warnings=warnings)
    if a == "add-document-script":
        name = (req.name or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="Give the script a name")
        return add_document(
            DocumentScriptsRequest(
                file_id=req.file_id, password=req.password, scripts={name: _check_code(req.code, "code")}
            )
        )
    if a == "remove-document-script":
        names = [n.strip() for n in (req.name or "").split(",") if n.strip()]
        if not names:
            raise HTTPException(status_code=400, detail="Give the name of the script to remove")
        return remove_document(DocumentScriptsRemoveRequest(file_id=req.file_id, password=req.password, names=names))
    if a == "set-open-action":
        js = req.code if req.code and req.code.strip() else None
        return open_action(
            OpenActionRequest(file_id=req.file_id, password=req.password, js=js, page=req.page, zoom=req.zoom)
        )
    if a == "remove-open-action":
        return remove_open_action(_Base(file_id=req.file_id, password=req.password))
    if a == "add-page-action":
        if req.page is None:
            raise HTTPException(status_code=400, detail="Give the page number for the page action")
        event = "close" if req.page_event == "close" else "open"
        return page_action(
            PageActionRequest(
                file_id=req.file_id,
                password=req.password,
                page=req.page,
                event=event,
                js=_check_code(req.code, "code"),
                mode=req.mode,
            )
        )
    if a == "remove-page-actions":
        pages = req.pages or (str(req.page) if req.page else "all")
        pev = "both" if req.page_event == "default" else req.page_event
        return remove_page_action(
            PageActionRemoveRequest(file_id=req.file_id, password=req.password, pages=pages, event=pev)
        )
    fev = None if (req.field_event or "").strip().lower() in ("", "default") else req.field_event
    if a == "add-field-action":
        if not req.field:
            raise HTTPException(status_code=400, detail="Give the field name")
        return field_action(
            FieldActionRequest(
                file_id=req.file_id,
                password=req.password,
                field=req.field,
                event=fev or "keystroke",
                js=_check_code(req.code, "code"),
                mode=req.mode,
            )
        )
    if a == "remove-field-actions":
        return remove_field_action(
            FieldActionRemoveRequest(file_id=req.file_id, password=req.password, field=req.field or None, event=fev)
        )
    if a == "add-document-action":
        if req.doc_event in (None, "all"):
            raise HTTPException(status_code=400, detail="Choose the document event (will-close, will-save...)")
        return document_action(
            DocumentActionRequest(
                file_id=req.file_id,
                password=req.password,
                event=req.doc_event,
                js=_check_code(req.code, "code"),
                mode=req.mode,
            )
        )
    if a == "remove-document-action":
        return remove_document_action(
            DocumentActionRemoveRequest(file_id=req.file_id, password=req.password, event=req.doc_event or "all")
        )
    if a == "set-calc-order":
        names = [n.strip() for n in re.split(r"[,\n]", req.order or "") if n.strip()]
        if not names:
            raise HTTPException(status_code=400, detail="List the calculated fields in order")
        return calc_order(CalcOrderRequest(file_id=req.file_id, password=req.password, order=names))
    return strip_all(
        RemoveAllRequest(
            file_id=req.file_id, password=req.password, strip_launch=req.strip_launch, strip_xfa=req.strip_xfa
        )
    )
