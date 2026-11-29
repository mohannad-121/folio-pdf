"""Endpoint audit for the viewer: every ``/api/...`` path the viewer code calls must exist on the server.

A missing route used to surface only at run time as "This server does not provide that endpoint"
(the SPA fallback answers unknown GETs with index.html). This test parses the path templates in
``frontend/src/viewer/**/*.ts(x)``, normalises ``${...}`` interpolations to "any segment" and checks
each one against the routes of the app. It also runs Edit Object (vector paths) end to end.
"""

from __future__ import annotations

import re
from pathlib import Path

import pymupdf
import pytest

from app.main import app

ROOT = Path(__file__).resolve().parents[2]
VIEWER = ROOT / "frontend" / "src" / "viewer"

# '/api/...', "/api/..." or `/api/...`, also `${API_BASE}/api/...` (a base-URL interpolation in
# front); templates may contain ${...} with nested parentheses.
_LITERAL = re.compile(r"""(['"`])(?:\$\{\s*[A-Za-z_][\w.]*\s*\})?(/api/(?:(?!\1).)*)\1""")
_INTERP = re.compile(r"\$\{[^{}]*\}")
PARAM = "\0"  # placeholder for an interpolated segment

# The HTTP method of a call site, read from the helper the literal is passed to.
_CALL_BEFORE = re.compile(
    r"""\b(runTool|postJson|runInPlace|getJson|sendJson|apiFetch|fetch)\s*(?:<[^()]*?>)?\(\s*(?:(['"])(POST|PUT|PATCH|DELETE)\2\s*,\s*)?$"""
)
_METHOD_AFTER = re.compile(r"""method\s*:\s*['"](GET|POST|PUT|PATCH|DELETE)['"]""")


def _normalise(raw: str) -> tuple[list[str], bool]:
    """Path segments (PARAM for interpolations) and whether the literal is only a prefix."""
    s = _INTERP.sub(PARAM, raw)
    # a nested template literal cut the match short ("${xref}${qs ? "): drop the unclosed part
    s = s.split("${", 1)[0]
    s = s.split("?", 1)[0].split("#", 1)[0]
    prefix = s.endswith("/")
    segs = [p for p in s.strip("/").split("/") if p != ""]
    out: list[str] = []
    for seg in segs:
        if seg.startswith(PARAM):
            out.append(PARAM)
        elif PARAM in seg:
            # "download${qs}" / "${page}${pw(password)}": a static part followed by a query suffix
            out.append(seg.split(PARAM, 1)[0])
        else:
            out.append(seg)
    return out, prefix


def viewer_paths() -> dict[str, set[str]]:
    """Normalised path -> source files that use it."""
    found: dict[str, set[str]] = {}
    for f in sorted(VIEWER.rglob("*.ts*")):
        if f.suffix not in (".ts", ".tsx") or f.name.endswith(".d.ts"):
            continue
        text = f.read_text(encoding="utf-8")
        for m in _LITERAL.finditer(text):
            raw = m.group(2)
            if "\n" in raw:
                continue
            found.setdefault(raw, set()).add(str(f.relative_to(ROOT)).replace("\\", "/"))
    return found


def call_method(text: str, start: int, end: int) -> str | None:
    """HTTP method of the call that receives the literal at text[start:end]; None when unknown."""
    m = _CALL_BEFORE.search(text[max(0, start - 80) : start])
    if not m:
        return None
    fn = m.group(1)
    if fn in ("runTool", "postJson", "runInPlace"):
        return "POST"
    if fn == "getJson":
        return "GET"
    if fn == "sendJson":
        return m.group(3)
    # apiFetch(path, { method: 'POST', ... }) / fetch(...): the options follow the literal, up to
    # the next call of the same kind
    after = text[end : end + 400]
    nxt = re.search(r"\b(?:apiFetch|fetch)\s*\(", after)
    if nxt:
        after = after[: nxt.start()]
    mm = _METHOD_AFTER.search(after)
    return mm.group(1) if mm else "GET"


def viewer_calls() -> list[tuple[str, str, str]]:
    """(raw path, method, source file) for every call site whose HTTP method is known."""
    out: list[tuple[str, str, str]] = []
    for f in sorted(VIEWER.rglob("*.ts*")):
        if f.suffix not in (".ts", ".tsx") or f.name.endswith(".d.ts"):
            continue
        text = f.read_text(encoding="utf-8")
        for m in _LITERAL.finditer(text):
            raw = m.group(2)
            if "\n" in raw:
                continue
            method = call_method(text, m.start(), m.end())
            if method:
                out.append((raw, method, str(f.relative_to(ROOT)).replace("\\", "/")))
    return out


def _route_methods() -> list[tuple[list[str], set[str]]]:
    out: list[tuple[list[str], set[str]]] = []
    stack = list(app.routes)
    while stack:
        r = stack.pop()
        p = getattr(r, "path", None)
        methods = getattr(r, "methods", None)
        if isinstance(p, str) and p.startswith("/api/") and methods:
            out.append(([s for s in p.strip("/").split("/") if s], {x.upper() for x in methods}))
        stack.extend(getattr(r, "routes", []) or [])
    return out


def _route_templates() -> list[list[str]]:
    paths = set(app.openapi()["paths"].keys())
    # routes hidden from the schema (include_in_schema=False) still serve requests
    stack = list(app.routes)
    while stack:
        r = stack.pop()
        p = getattr(r, "path", None)
        if isinstance(p, str) and p.startswith("/api/"):
            paths.add(p)
        stack.extend(getattr(r, "routes", []) or [])
    out = []
    for p in paths:
        if p.startswith("/api/"):
            out.append([s for s in p.strip("/").split("/") if s])
    return out


def _seg_match(front: str, route: str) -> bool:
    if route.startswith("{"):
        return True  # a route parameter accepts any value, static or interpolated
    if front == PARAM:
        return True  # an interpolated value may be any static route segment
    return front == route


def _matches(front: list[str], prefix: bool, route: list[str]) -> bool:
    # {name:path} swallows the rest
    for i, rs in enumerate(route):
        if rs.startswith("{") and rs.endswith(":path}"):
            return len(front) >= i + 1 and all(_seg_match(f, r) for f, r in zip(front[:i], route[:i], strict=True))
    if prefix or (front and front[-1] == PARAM):
        # "/api/layers/${path}" or "/api/foo/": any route that starts like this
        n = len(front) - (1 if front and front[-1] == PARAM and not prefix else 0)
        if len(route) < max(n, 1):
            return False
        if not all(_seg_match(f, r) for f, r in zip(front[:n], route[:n], strict=True)):
            return False
        if front and front[-1] == PARAM and not prefix:
            return len(route) >= len(front)
        return True
    if len(front) != len(route):
        return False
    return all(_seg_match(f, r) for f, r in zip(front, route, strict=True))


def test_viewer_source_has_api_paths():
    paths = viewer_paths()
    assert len(paths) > 30, "the parser found suspiciously few /api paths in the viewer"
    assert any("/api/edit/paths/" in p for p in paths)


def test_every_viewer_endpoint_exists():
    routes = _route_templates()
    missing = []
    for raw, files in viewer_paths().items():
        front, prefix = _normalise(raw)
        if not any(_matches(front, prefix, r) for r in routes):
            missing.append(f"{raw}  (used in {', '.join(sorted(files))})")
    assert not missing, "viewer calls endpoints the server does not provide:\n" + "\n".join(sorted(missing))


def test_viewer_endpoint_methods_match():
    """A GET-vs-POST mismatch fails just like a missing route (405 or the SPA fallback)."""
    routes = _route_methods()
    calls = viewer_calls()
    assert len(calls) > 20, "the parser found suspiciously few call sites with a known method"
    wrong = []
    for raw, method, file in calls:
        front, prefix = _normalise(raw)
        matched = [ms for r, ms in routes if _matches(front, prefix, r)]
        if matched and not any(method in ms for ms in matched):
            allowed = sorted(set().union(*matched))
            wrong.append(f"{method} {raw}  (used in {file}; server allows {', '.join(allowed)})")
    assert not wrong, "viewer calls endpoints with the wrong HTTP method:\n" + "\n".join(sorted(wrong))


def test_audit_sees_base_url_templates():
    paths = viewer_paths()
    # `${API_BASE}/api/edit/image/...` (viewer/api.ts) and the media stream URL (MediaLayer.tsx)
    assert any(p.startswith("/api/edit/image/") for p in paths)
    assert any(p.startswith("/api/media/") for p in paths)
    nested = "/api/edit/image/${fileId}/${page}/${xref}${qs ? "
    assert _normalise(nested) == (["api", "edit", "image", PARAM, PARAM, PARAM], False)


def test_call_method_detection():
    src = (
        "a = await getJson(`/api/x/${id}`); b = await sendJson('PATCH', `/api/y/${id}`, {}); c = runTool('/api/z', {});"
        " d = await apiFetch(`/api/w/${id}`, { method: 'DELETE' }); e = apiFetch('/api/v'); f = label('/api/u');"
        " g = postJson<Foo>(`${API_BASE}/api/t`, {})"
    )
    found = {m.group(2): call_method(src, m.start(), m.end()) for m in _LITERAL.finditer(src)}
    assert found == {
        "/api/x/${id}": "GET",
        "/api/y/${id}": "PATCH",
        "/api/z": "POST",
        "/api/w/${id}": "DELETE",
        "/api/v": "GET",
        "/api/u": None,
        "/api/t": "POST",
    }


def test_normaliser_examples():
    expected = (["api", "edit", "paths", PARAM, PARAM], False)
    assert _normalise("/api/edit/paths/${fileId}/${page}${pw(password)}") == expected
    assert _normalise("/api/files/${id}/download${q}") == (["api", "files", PARAM, "download"], False)
    assert _normalise("/api/files/${fileId}/text?${q}") == (["api", "files", PARAM, "text"], False)
    routes = [["api", "edit", "paths", "{file_id}", "{page}"]]
    assert _matches(*_normalise("/api/edit/paths/${f}/${p}"), routes[0])
    assert not _matches(*_normalise("/api/edit/pathz/${f}/${p}"), routes[0])
    assert not _matches(*_normalise("/api/edit/paths"), routes[0])
    # a trailing interpolation may carry several segments ("/api/layers/${path}")
    assert _matches(*_normalise("/api/edit/${path}"), routes[0])


# ---- Edit Object end to end ---------------------------------------------------------------------


def _vector_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 60), "Vector paths", fontsize=14)
    page.draw_rect(pymupdf.Rect(100, 100, 250, 200), color=(1, 0, 0), fill=(0, 0, 1), width=2)
    page.draw_line((100, 300), (400, 300), color=(0, 0.5, 0), width=3)
    page.draw_circle((300, 500), 40, color=(0, 0, 0), fill=(1, 1, 0))
    data = doc.tobytes()
    doc.close()
    return data


def _upload(client, data: bytes, name: str = "vec.pdf") -> str:
    r = client.post("/api/files", files={"files": (name, data, "application/pdf")})
    assert r.status_code == 200, r.text
    body = r.json()
    first = body[0] if isinstance(body, list) else (body.get("files") or body.get("outputs") or [body])[0]
    return first["file_id"]


def _paths(client, fid: str) -> list[dict]:
    r = client.get(f"/api/edit/paths/{fid}/1")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/json")
    return r.json()["paths"]


def _apply(client, fid: str, ops: list[dict]) -> str:
    r = client.post("/api/edit/apply", json={"file_id": fid, "ops": ops})
    if r.status_code in (402, 403):
        pytest.skip("edit_path is gated above the test plan")
    assert r.status_code == 200, r.text
    out = r.json()
    assert not (out.get("data") or {}).get("failed"), out
    return out["outputs"][0]["file_id"]


def test_edit_object_end_to_end(client):
    fid = _upload(client, _vector_pdf())
    paths = _paths(client, fid)
    assert len(paths) >= 3
    rect = next(p for p in paths if p["fill"] and abs(p["bbox"][0] - 100) < 4 and abs(p["bbox"][1] - 100) < 4)
    line = next(p for p in paths if abs(p["bbox"][1] - 300) < 4 and p["bbox"][2] - p["bbox"][0] > 250)

    # move + recolor the rectangle
    op = {"type": "edit_path", "page": 1, "seqno": rect["seqno"], "translate": [50, 20]}
    # the viewer also sends the preview bbox (ignored by the server) and a scale
    op.update(fill="#00ff00", stroke="#000000", width=4, scale=[1.0, 1.0], bbox=rect["bbox"])
    moved = _apply(client, fid, [op])
    after = _paths(client, moved)
    assert len(after) == len(paths)
    r2 = next(p for p in after if p["seqno"] == rect["seqno"])
    assert abs(r2["bbox"][0] - (rect["bbox"][0] + 50)) < 2
    assert abs(r2["bbox"][1] - (rect["bbox"][1] + 20)) < 2
    assert (r2["fill"] or "").lower() in ("#00ff00", "#0f0")

    # delete the line, then save (download) the result
    deleted = _apply(client, moved, [{"type": "edit_path", "page": 1, "seqno": line["seqno"], "delete": True}])
    final = _paths(client, deleted)
    assert len(final) == len(paths) - 1
    r = client.get(f"/api/files/{deleted}/download")
    assert r.status_code == 200
    doc = pymupdf.open(stream=r.content, filetype="pdf")
    try:
        assert doc.page_count == 1
        assert "Vector paths" in doc[0].get_text()
    finally:
        doc.close()


def test_unknown_api_path_is_not_served_as_html(client):
    r = client.get("/api/edit/definitely-not-a-route/abc/1")
    assert r.status_code == 404
    assert not r.text.lstrip().startswith("<")


# ---- frontend workspace helpers (pure TypeScript, run through Vite's SSR loader) ----------------


def test_workspace_selftest():
    import shutil
    import subprocess

    node = shutil.which("node")
    frontend = ROOT / "frontend"
    if not node or not (frontend / "node_modules" / "vite").exists():
        pytest.skip("node / frontend dependencies are not installed")
    r = subprocess.run(  # noqa: S603 - fixed local command
        [node, "src/viewer/workspace/run-selftest.mjs"], cwd=frontend, capture_output=True, text=True, timeout=180
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "passed" in r.stdout
