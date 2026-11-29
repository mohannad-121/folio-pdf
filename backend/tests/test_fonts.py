"""Font library: catalog search, SSRF-safe downloads from allowlisted hosts only, the shared cache,
per-owner "My fonts" lists, and text ops embedding a downloaded font (Latin and Arabic).

All network traffic goes through an ``httpx.MockTransport``; the fonts are generated with fontTools.
"""

from __future__ import annotations

import io
import unicodedata

import httpx
import pymupdf
import pytest

from app.tools import fonts

from .conftest import download, make_pdf, signup, upload

GH = "https://raw.githubusercontent.com/google/fonts/abc123/"

LATIN = "".join(chr(c) for c in range(0x20, 0x7F))
ARABIC = "".join(chr(c) for c in range(0x0621, 0x064B)) + "،؟"


def make_ttf(family: str, chars: str, style: str = "Regular", width: int = 500) -> bytes:
    """A small TrueType font with a box glyph for every character in ``chars``."""
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    def box(w: int):
        pen = TTGlyphPen(None)
        pen.moveTo((50, 0))
        pen.lineTo((50, 600))
        pen.lineTo((w - 50, 600))
        pen.lineTo((w - 50, 0))
        pen.closePath()
        return pen.glyph()

    def empty():
        return TTGlyphPen(None).glyph()

    names = [".notdef"]
    cmap: dict[int, str] = {}
    for ch in dict.fromkeys(chars):
        name = f"uni{ord(ch):04X}"
        names.append(name)
        cmap[ord(ch)] = name
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(names)
    fb.setupCharacterMap(cmap)
    glyphs = {n: (empty() if n == "uni0020" else box(width)) for n in names}
    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics({n: (width, 50) for n in names})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    ps = family.replace(" ", "") + "-" + style.replace(" ", "")
    fb.setupNameTable({"familyName": family, "styleName": style, "psName": ps})
    fb.setupOS2(sTypoAscender=800, sTypoDescender=-200, usWinAscent=800, usWinDescent=200)
    fb.setupPost()
    buf = io.BytesIO()
    fb.save(buf)
    return buf.getvalue()


FAKE_FILES = {
    "/google/fonts/abc123/ofl/testsans/TestSans-Regular.ttf": make_ttf("Test Sans", LATIN),
    "/google/fonts/abc123/ofl/testsans/TestSans-Bold.ttf": make_ttf("Test Sans", LATIN, "Bold", 560),
    "/google/fonts/abc123/ofl/testsans/TestSans-Italic.ttf": make_ttf("Test Sans", LATIN, "Italic"),
    "/google/fonts/abc123/ofl/testarabic/TestArabic-Regular.ttf": make_ttf("Test Arabic", LATIN + ARABIC),
    "/google/fonts/abc123/ofl/other/Other-Regular.ttf": make_ttf("Other", LATIN),
    "/google/fonts/abc123/ofl/colla/CollA-Regular.ttf": make_ttf("Coll A", LATIN),
    "/google/fonts/abc123/ofl/collb/CollB-Regular.ttf": make_ttf("Coll B", LATIN, width=620),
    "/google/fonts/abc123/ofl/notafont/NotAFont-Regular.ttf": b"<html>not a font</html>" * 10,
    "/google/fonts/abc123/ofl/woff/Woff-Regular.ttf": b"wOF2" + b"\0" * 200,
}


def fam(fid: str, family: str, files: dict[str, str], **kw) -> dict:
    return {
        "id": fid,
        "family": family,
        "category": kw.get("category", "sans-serif"),
        "subsets": kw.get("subsets", ["latin"]),
        "weights": kw.get("weights", [400]),
        "italic": kw.get("italic", False),
        "license": kw.get("license", "OFL"),
        "rank": kw.get("rank", 1),
        "source": "google",
        "size": 1000,
        "files": files,
    }


FAMILIES = [
    fam(
        "test-sans",
        "Test Sans",
        {
            "400": "gh:ofl/testsans/TestSans-Regular.ttf",
            "700": "gh:ofl/testsans/TestSans-Bold.ttf",
            "400i": "gh:ofl/testsans/TestSans-Italic.ttf",
        },
        weights=[400, 700],
        italic=True,
        rank=1,
    ),
    fam(
        "test-arabic",
        "Test Arabic",
        {"400": "gh:ofl/testarabic/TestArabic-Regular.ttf"},
        subsets=["arabic", "latin"],
        rank=2,
        category="serif",
    ),
    fam("other", "Other", {"400": "gh:ofl/other/Other-Regular.ttf"}, rank=3, category="display"),
    fam("evil-host", "Evil Host", {"400": "ev:font.ttf"}, rank=4),
    fam("redirect-evil", "Redirect Evil", {"400": "gh:ofl/redirect/evil.ttf"}, rank=5),
    fam("redirect-ok", "Redirect Ok", {"400": "gh:ofl/redirect/ok.ttf"}, rank=6),
    fam("huge", "Huge", {"400": "gh:ofl/huge/Huge-Regular.ttf"}, rank=7),
    fam("huge-stream", "Huge Stream", {"400": "gh:ofl/huge/Stream-Regular.ttf"}, rank=8),
    fam("not-a-font", "Not A Font", {"400": "gh:ofl/notafont/NotAFont-Regular.ttf"}, rank=9),
    fam("woff", "Woff", {"400": "gh:ofl/woff/Woff-Regular.ttf"}, rank=10),
    # ids sharing their first 22+ characters (the real catalog has such groups)
    fam("noto-sans-inscriptional-pahlavi", "Coll A", {"400": "gh:ofl/colla/CollA-Regular.ttf"}, rank=12),
    fam("noto-sans-inscriptional-parthian", "Coll B", {"400": "gh:ofl/collb/CollB-Regular.ttf"}, rank=13),
    fam("cairo", "Cairo", {"400": "gh:ofl/testarabic/TestArabic-Regular.ttf"}, subsets=["arabic"], rank=11),
]


class Net:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host = request.headers.get("host", "")
        path = request.url.path
        self.calls.append((host, path))
        if host == "raw.githubusercontent.com":
            if path.endswith("/redirect/evil.ttf"):
                return httpx.Response(302, headers={"location": "https://evil.example/font.ttf"})
            if path.endswith("/redirect/ok.ttf"):
                return httpx.Response(
                    302, headers={"location": "https://cdn.jsdelivr.net/fontsource/fonts/ok/latin-400-normal.ttf"}
                )
            if path.endswith("/huge/Huge-Regular.ttf"):
                return httpx.Response(200, headers={"content-length": str(500 * 1024 * 1024)}, content=b"\0\1\0\0")
            if path.endswith("/huge/Stream-Regular.ttf"):

                def gen():
                    for _ in range(300):
                        yield b"\0" * 65536

                return httpx.Response(200, content=gen())
            if path in FAKE_FILES:
                return httpx.Response(200, content=FAKE_FILES[path])
            return httpx.Response(404)
        if host == "cdn.jsdelivr.net":
            return httpx.Response(200, content=make_ttf("Redirect Ok", LATIN))
        return httpx.Response(200, content=make_ttf("Evil", LATIN))


@pytest.fixture
def net(monkeypatch, tmp_path):
    """A fake catalog + mocked network; a fresh font cache per test."""
    by_id = {f["id"]: f for f in FAMILIES}
    fake = {
        "hosts": {"gh": GH, "ev": "https://evil.example/"},
        "families": FAMILIES,
        "by_id": by_id,
        "by_key": {f["family"].lower().replace(" ", ""): f for f in FAMILIES},
        "generated": "test",
    }
    monkeypatch.setattr(fonts, "catalog", lambda: fake)
    monkeypatch.setattr(fonts.font_settings, "fonts_dir", tmp_path / "fonts")
    monkeypatch.setattr(fonts.font_settings, "font_max_file_mb", 2)
    monkeypatch.setattr(fonts, "_resolve_host", lambda host: ["185.199.108.133"])
    monkeypatch.setattr(fonts, "_rate", type(fonts._rate)(fonts._rate.default_factory))
    n = Net()
    monkeypatch.setattr(fonts, "_transport", httpx.MockTransport(n))
    yield n


def _clear_mine(client):
    for item in client.get("/api/fonts/installed").json()["items"]:
        client.delete(f"/api/fonts/{item['id']}")


# ---- the real catalog ------------------------------------------------------------------------


def test_real_catalog_is_large_and_open_licensed(client):
    cat = fonts.catalog()
    fams = cat["families"]
    assert len(fams) >= 1500
    assert {f["license"] for f in fams} <= {"OFL", "Apache-2.0", "UFL"}
    ids = cat["by_id"]
    must = ("roboto", "open-sans", "cairo", "tajawal", "amiri", "noto-naskh-arabic", "noto-sans-arabic", "noto-sans-sc")
    for fid in must:
        assert fid in ids, fid
        plan = fonts.plan_styles(ids[fid])
        assert "regular" in plan
        url = fonts.file_url(plan["regular"][0])
        assert httpx.URL(url).host in fonts.ALLOWED_HOSTS
        assert url.endswith((".ttf", ".otf"))
    assert "bold" in fonts.plan_styles(ids["roboto"]) and "italic" in fonts.plan_styles(ids["roboto"])


def test_real_catalog_search_and_filters(client):
    r = client.get("/api/fonts", params={"q": "roboto", "limit": 5})
    assert r.status_code == 200
    body = r.json()
    assert body["items"][0]["family"] == "Roboto"
    assert body["total"] >= 5

    r = client.get("/api/fonts", params={"script": "arabic", "limit": 200}).json()
    names = {i["family"] for i in r["items"]}
    assert {"Cairo", "Tajawal"} <= names
    assert all("arabic" in i["scripts"] for i in r["items"])

    r = client.get("/api/fonts", params={"category": "monospace", "sort": "alpha", "limit": 50}).json()
    assert r["items"] and all(i["category"] == "monospace" for i in r["items"])
    fams = [i["family"].lower() for i in r["items"]]
    assert fams == sorted(fams)

    cjk = client.get("/api/fonts", params={"script": "cjk", "limit": 3}).json()
    assert cjk["total"] > 0

    page2 = client.get("/api/fonts", params={"offset": 10, "limit": 10}).json()
    page1 = client.get("/api/fonts", params={"offset": 0, "limit": 20}).json()
    assert [i["id"] for i in page2["items"]] == [i["id"] for i in page1["items"][10:20]]

    meta = client.get("/api/fonts/meta").json()
    assert meta["total"] >= 1500
    assert {c["id"] for c in meta["categories"]} == set(fonts.CATEGORIES)
    assert any(s["id"] == "arabic" for s in meta["scripts"])


def test_suggest_closest_family(client):
    r = client.get("/api/fonts/suggest", params={"name": "ABCDEF+ArialMT"}).json()
    assert r["match"]["id"] == "arimo"
    r = client.get("/api/fonts/suggest", params={"name": "Roboto-BoldItalic"}).json()
    assert r["match"]["id"] == "roboto" and r["bold"] and r["italic"]
    r = client.get("/api/fonts/suggest", params={"name": "TimesNewRomanPS-BoldMT"}).json()
    assert r["match"]["id"] == "tinos"
    r = client.get("/api/fonts/suggest", params={"name": "Zzqxv"}).json()
    assert r["match"] is None


def test_font_names_round_trip():
    assert fonts.parse_font_name("gf-noto-sans-arabic") == ("noto-sans-arabic", False, False)
    assert fonts.parse_font_name("gf-roboto--bi") == ("roboto", True, True)
    assert fonts.font_name("roboto", bold=True) == "gf-roboto--b"
    assert fonts.parse_font_name("helv") is None
    assert fonts.parse_font_name("gf-../etc") is None


# ---- installs --------------------------------------------------------------------------------


def test_install_downloads_caches_and_lists(client, net):
    _clear_mine(client)
    r = client.post("/api/fonts/test-sans/install")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["installed"] and body["downloaded"]
    assert set(body["cached"]) == {"regular", "bold", "italic"}
    assert body["font"] == "gf-test-sans"
    first = len(net.calls)
    assert first == 3
    assert all(h == "raw.githubusercontent.com" for h, _ in net.calls)

    # second install (any user) re-uses the shared cache
    r = client.post("/api/fonts/test-sans/install")
    assert r.status_code == 200 and r.json()["downloaded"] is False
    assert len(net.calls) == first

    mine = client.get("/api/fonts/installed").json()["items"]
    assert [i["id"] for i in mine] == ["test-sans"]
    listed = client.get("/api/fonts", params={"installed": True}).json()["items"]
    assert [i["id"] for i in listed] == ["test-sans"]

    f = client.get("/api/fonts/test-sans/file/bold.ttf")
    assert f.status_code == 200
    assert f.headers["content-type"] == "font/ttf"
    assert "max-age" in f.headers["cache-control"] and f.headers.get("etag")
    assert f.content[:4] == b"\0\1\0\0"
    assert client.get("/api/fonts/test-sans/file/bolditalic.ttf").status_code == 404
    assert client.get("/api/fonts/other/file/regular.ttf").status_code == 404  # never downloaded
    assert client.get("/api/fonts/test-sans/file/evil.ttf").status_code == 422

    assert client.delete("/api/fonts/test-sans").status_code == 200
    assert client.get("/api/fonts/installed").json()["items"] == []
    assert client.delete("/api/fonts/test-sans").status_code == 404
    # the shared cache keeps the files
    assert client.get("/api/fonts/test-sans/file/regular.ttf").status_code == 200


@pytest.mark.parametrize(
    ("fid", "status", "needle"),
    [
        ("evil-host", 502, "not allowed"),
        ("redirect-evil", 502, "not allowed"),
        ("huge", 502, "larger than the download limit"),
        ("huge-stream", 502, "larger than the download limit"),
        ("not-a-font", 502, "not a TrueType"),
        ("woff", 502, "WOFF"),
    ],
)
def test_install_rejects_bad_sources(client, net, fid, status, needle):
    r = client.post(f"/api/fonts/{fid}/install")
    assert r.status_code == status, r.text
    assert needle in r.json()["detail"]
    assert not any(h == "evil.example" for h, _ in net.calls)
    assert fonts.cached_styles(fid) == []
    assert fid not in {i["id"] for i in client.get("/api/fonts/installed").json()["items"]}


def test_redirect_to_allowlisted_host_is_followed(client, net):
    r = client.post("/api/fonts/redirect-ok/install")
    assert r.status_code == 200, r.text
    assert [h for h, _ in net.calls] == ["raw.githubusercontent.com", "cdn.jsdelivr.net"]


def test_private_address_and_bad_ids_are_refused(client, net, monkeypatch):
    monkeypatch.setattr(fonts, "_resolve_host", lambda host: ["10.0.0.5"])
    r = client.post("/api/fonts/other/install")
    assert r.status_code == 502 and "private" in r.json()["detail"]
    assert net.calls == []
    assert client.post("/api/fonts/nope-nope/install").status_code == 404
    assert client.post("/api/fonts/Bad_ID/install").status_code == 404
    with pytest.raises(ValueError):
        fonts.download("http://raw.githubusercontent.com/x.ttf")  # https only
    with pytest.raises(ValueError):
        fonts.download("https://raw.githubusercontent.com:8443/x.ttf")


def test_offline_gives_clear_error_but_cached_fonts_work(client, net, monkeypatch):
    assert client.post("/api/fonts/other/install").status_code == 200

    def no_dns(host):
        raise fonts.OfflineError("no network")

    monkeypatch.setattr(fonts, "_resolve_host", no_dns)
    r = client.post("/api/fonts/test-sans/install")
    assert r.status_code == 503
    assert r.json()["detail"] == "Font download needs an internet connection"
    # cached family still installs (no network needed)
    assert client.post("/api/fonts/other/install").status_code == 200
    monkeypatch.setattr(fonts.font_settings, "font_offline", True)
    assert client.post("/api/fonts/test-arabic/install").status_code == 503


def test_popular_pack_installs_arabic_and_popular(client, net):
    _clear_mine(client)
    r = client.post("/api/fonts/popular-pack")
    assert r.status_code == 200, r.text
    body = r.json()
    assert "cairo" in body["installed"] and "test-sans" in body["installed"]
    assert "evil-host" in body["failed"]
    mine = {i["id"] for i in client.get("/api/fonts/installed").json()["items"]}
    assert {"cairo", "test-sans"} <= mine and "evil-host" not in mine


def test_rate_limit_on_downloads(client, net, monkeypatch):
    monkeypatch.setattr(fonts.font_settings, "font_installs_per_hour", 1)
    assert client.post("/api/fonts/other/install").status_code == 200
    assert client.post("/api/fonts/test-arabic/install").status_code == 429
    assert client.post("/api/fonts/other/install").status_code == 200  # cached: no download, no limit


def test_my_fonts_are_per_owner(aclient, net):
    signup(aclient, "ada@example.com")
    assert aclient.post("/api/fonts/test-sans/install").status_code == 200
    ada = aclient.get("/api/fonts/installed").json()["items"]
    assert [i["id"] for i in ada] == ["test-sans"]

    signup(aclient, "bob@example.com", "Bob")
    assert aclient.get("/api/fonts/installed").json()["items"] == []
    assert aclient.delete("/api/fonts/test-sans").status_code == 404  # not Bob's to remove
    assert aclient.post("/api/fonts/other/install").status_code == 200
    assert [i["id"] for i in aclient.get("/api/fonts/installed").json()["items"]] == ["other"]
    assert len([c for c in net.calls if "TestSans" in c[1]]) == 3  # Bob reused nothing; Ada's download was shared


# ---- editing with a downloaded font ----------------------------------------------------------


def _apply(client, ops):
    f = upload(client, make_pdf(1))
    r = client.post("/api/edit/apply", json={"file_id": f["file_id"], "ops": ops})
    assert r.status_code == 200, r.text
    out = r.json()
    return pymupdf.open("pdf", download(client, out["outputs"][0])), out


def _font_names(doc) -> list[str]:
    return [f[3] for f in doc[0].get_fonts()]


def test_text_op_embeds_downloaded_font(client, net):
    assert client.post("/api/fonts/test-sans/install").status_code == 200
    doc, out = _apply(
        client,
        [
            {"type": "text", "page": 1, "rect": [72, 300, 500, 340], "text": "Hello fonts", "fontfile": "gf-test-sans"},
            {
                "type": "text",
                "page": 1,
                "rect": [72, 360, 500, 400],
                "text": "Bold line",
                "fontfile": "gf-test-sans",
                "font": "hebo",
            },
        ],
    )
    names = _font_names(doc)
    assert any("Test Sans Regular" in n for n in names), names
    assert any("Test Sans Bold" in n for n in names), names
    text = doc[0].get_text()
    assert "Hello fonts" in text and "Bold line" in text
    assert not any("not downloaded" in w for w in out.get("warnings") or [])


def test_font_name_in_font_field_and_watermark(client, net):
    assert client.post("/api/fonts/test-sans/install").status_code == 200
    op = {"type": "text", "page": 1, "rect": [72, 300, 500, 340], "text": "Via font field", "font": "gf-test-sans--i"}
    doc, _ = _apply(client, [op])
    assert any("Test Sans Italic" in n for n in _font_names(doc))
    assert "Via font field" in doc[0].get_text()

    f = upload(client, make_pdf(1))
    r = client.post("/api/edit/watermark", json={"file_id": f["file_id"], "text": "DRAFT", "font": "gf-test-sans"})
    assert r.status_code == 200, r.text
    wm = pymupdf.open("pdf", download(client, r.json()["outputs"][0]))
    assert any("Test Sans" in n for n in _font_names(wm))


def test_arabic_text_with_downloaded_arabic_font(client, net):
    assert client.post("/api/fonts/test-arabic/install").status_code == 200
    arabic = "مرحبا بالعالم"  # "hello world"
    op = {"type": "text", "page": 1, "rect": [72, 300, 500, 360], "text": arabic, "fontfile": "gf-test-arabic"}
    doc, _ = _apply(client, [op])
    assert any("Test Arabic" in n for n in _font_names(doc)), _font_names(doc)
    extracted = unicodedata.normalize("NFKC", doc[0].get_text()).replace("\xa0", " ")
    assert arabic in extracted


def test_font_not_downloaded_falls_back_with_warning(client, net):
    op = {"type": "text", "page": 1, "rect": [72, 300, 500, 340], "text": "Fallback", "fontfile": "gf-other"}
    doc, out = _apply(client, [op])
    assert "Fallback" in doc[0].get_text()
    warnings = out.get("warnings") or []
    assert any("not downloaded" in w for w in warnings), out


def test_pdf_font_tags_are_unique_for_similar_ids():
    real = [f["id"] for f in fonts.catalog()["families"]]
    tags = {fonts.pdf_font_tag(fid, "regular") for fid in real}
    assert len(tags) == len(real)
    for fid in real[:50]:
        assert len({fonts.pdf_font_tag(fid, s) for s in fonts.STYLES}) == 4
        assert fonts.pdf_font_tag(fid, "bold").isalnum()


@pytest.mark.parametrize("field", ["fontfile", "font"])
def test_two_similar_families_on_one_page_both_embed(client, net, field):
    a, b = "noto-sans-inscriptional-pahlavi", "noto-sans-inscriptional-parthian"
    assert client.post(f"/api/fonts/{a}/install").status_code == 200
    assert client.post(f"/api/fonts/{b}/install").status_code == 200
    doc, out = _apply(
        client,
        [
            {"type": "text", "page": 1, "rect": [72, 300, 500, 340], "text": "First family", field: f"gf-{a}"},
            {"type": "text", "page": 1, "rect": [72, 360, 500, 400], "text": "Second family", field: f"gf-{b}"},
        ],
    )
    names = _font_names(doc)
    assert any("Coll A" in n for n in names) and any("Coll B" in n for n in names), names
    spans = {
        s["text"]: s["font"]
        for blk in doc[0].get_text("dict")["blocks"]
        for ln in blk.get("lines", [])
        for s in ln["spans"]
    }
    assert spans["First family"].startswith("CollA") and spans["Second family"].startswith("CollB"), spans


def _arabic_text(doc) -> str:
    return unicodedata.normalize("NFKC", doc[0].get_text()).replace(" ", " ")


def test_header_footer_and_page_numbers_shape_arabic(client, net):
    assert client.post("/api/fonts/test-arabic/install").status_code == 200
    arabic = "مرحبا بالعالم"
    f = upload(client, make_pdf(1))
    r = client.post(
        "/api/edit/header-footer",
        json={"file_id": f["file_id"], "footer_center": arabic, "header_right": arabic, "font": "gf-test-arabic"},
    )
    assert r.status_code == 200, r.text
    doc = pymupdf.open("pdf", download(client, r.json()["outputs"][0]))
    assert any("Test Arabic" in n for n in _font_names(doc)), _font_names(doc)
    text = _arabic_text(doc)
    assert text.count(arabic) == 2, text
    assert arabic[::-1] not in text
    # one line at the top (header), one at the bottom (footer)
    blocks = [b for b in doc[0].get_text("blocks") if arabic in unicodedata.normalize("NFKC", b[4])]
    ys = sorted(b[1] for b in blocks)
    assert ys[0] < 100 and ys[-1] > doc[0].rect.height - 100

    f = upload(client, make_pdf(1))
    r = client.post(
        "/api/edit/page-numbers", json={"file_id": f["file_id"], "format": "صفحة {n}", "font": "gf-test-arabic"}
    )
    assert r.status_code == 200, r.text
    doc = pymupdf.open("pdf", download(client, r.json()["outputs"][0]))
    assert "صفحة 1" in _arabic_text(doc)


@pytest.mark.parametrize("position", ["center", "tile"])
def test_watermark_shapes_arabic(client, net, position):
    assert client.post("/api/fonts/test-arabic/install").status_code == 200
    arabic = "سري"
    f = upload(client, make_pdf(1))
    r = client.post(
        "/api/edit/watermark",
        json={"file_id": f["file_id"], "text": arabic, "font": "gf-test-arabic", "position": position, "rotation": 45},
    )
    assert r.status_code == 200, r.text
    doc = pymupdf.open("pdf", download(client, r.json()["outputs"][0]))
    assert any("Test Arabic" in n for n in _font_names(doc))
    text = _arabic_text(doc)
    assert arabic in text and arabic[::-1] not in text


def test_popular_pack_in_parts_counts_once_per_request(client, net, monkeypatch):
    _clear_mine(client)
    monkeypatch.setattr(fonts.font_settings, "font_installs_per_hour", 2)
    info = client.get("/api/fonts/popular-pack").json()
    assert info["total"] == len(info["items"]) and info["chunk"] == fonts.POPULAR_PACK_CHUNK
    r = client.post("/api/fonts/popular-pack", params={"part": 0}).json()
    assert r["next"] == 1 and r["done"] == fonts.POPULAR_PACK_CHUNK
    assert len(r["installed"]) + len(r["failed"]) == fonts.POPULAR_PACK_CHUNK
    assert not any("Too many" in e for e in r["failed"].values())  # several families, one unit
    r = client.post("/api/fonts/popular-pack", params={"part": 1}).json()
    assert not any("Too many" in e for e in r["failed"].values())
    # the limit (2 requests) is now used up; part 2 still needs downloads
    r = client.post("/api/fonts/popular-pack", params={"part": 2})
    assert r.status_code == 429 and "Too many" in r.json()["detail"]
    # a part beyond the end is empty and harmless
    r = client.post("/api/fonts/popular-pack", params={"part": 50}).json()
    assert r["installed"] == [] and r["next"] is None


def test_cache_cap_counts_downloads_in_flight(monkeypatch):
    monkeypatch.setattr(fonts.font_settings, "font_cache_max_mb", 1)
    monkeypatch.setattr(fonts, "_cache_bytes", lambda: 1024 * 1024 - 1500)
    monkeypatch.setattr(fonts, "_cache_total", None)
    monkeypatch.setattr(fonts, "_cache_inflight", {})
    fonts._reserve_cache("a", 1000)
    with pytest.raises(fonts.HTTPException) as e:
        fonts._reserve_cache("b", 1000)  # would only pass if "a" in flight were ignored
    assert e.value.status_code == 507
    fonts._release_cache("a", refresh=False)
    fonts._reserve_cache("b", 1000)
    fonts._release_cache("b", refresh=True)
    assert fonts._cache_total is None and fonts._cache_inflight == {}


# ---- text boxes (FreeText annotations) in a downloaded font ----------------------------------


def _annot_fonts(doc) -> list[str]:
    """BaseFont names of every embedded font in the file (annotation appearances included)."""
    out = []
    for x in range(1, doc.xref_length()):
        kind, val = doc.xref_get_key(x, "BaseFont")
        if kind == "name" and doc.xref_get_key(x, "Subtype")[1] in ("/Type0", "/TrueType"):
            out.append(val)
    return out


def test_freetext_annotation_embeds_downloaded_font(client, net):
    assert client.post("/api/fonts/test-sans/install").status_code == 200
    op = {
        "type": "freetext",
        "page": 1,
        "rect": [72, 300, 400, 340],
        "text": "Annotated in Test Sans",
        "font_size": 14,
        "color": "#1f3df5",
        "fontfile": "gf-test-sans",
    }
    doc, out = _apply(client, [op])
    page = doc[0]
    annots = list(page.annots())
    assert len(annots) == 1 and annots[0].type[0] == pymupdf.PDF_ANNOT_FREE_TEXT
    a = annots[0]
    assert a.info["content"] == "Annotated in Test Sans"
    # the appearance stream uses the embedded downloaded font, and the text is extractable
    ap = doc.xref_get_key(a.xref, "AP/N")[1]
    ap_xref = int(ap.split()[0])
    res = doc.xref_object(ap_xref)
    assert "/Resources" in res
    assert any("TestSans" in n.replace(" ", "").replace("#20", "") for n in _annot_fonts(doc)), _annot_fonts(doc)
    assert "Annotated in Test Sans" in page.get_text().replace("\xa0", " ")
    # the page content itself is untouched: the text lives in the annotation
    assert not any("Test Sans" in n for n in _font_names(doc))
    assert not (out.get("warnings") or []), out


def test_freetext_annotation_arabic_downloaded_font(client, net):
    assert client.post("/api/fonts/test-arabic/install").status_code == 200
    arabic = "مرحبا بالعالم"
    op = {"type": "freetext", "page": 1, "rect": [72, 300, 400, 350], "text": arabic, "fontfile": "gf-test-arabic"}
    doc, _ = _apply(client, [op])
    assert len(list(doc[0].annots())) == 1
    assert any("TestArabic" in n.replace(" ", "").replace("#20", "") for n in _annot_fonts(doc)), _annot_fonts(doc)
    extracted = unicodedata.normalize("NFKC", doc[0].get_text()).replace("\xa0", " ")
    assert arabic in extracted


def test_freetext_font_survives_moving_the_annotation(client, net):
    assert client.post("/api/fonts/test-sans/install").status_code == 200
    op = {"type": "freetext", "page": 1, "rect": [72, 300, 400, 340], "text": "Move me", "fontfile": "gf-test-sans"}
    doc, out = _apply(client, [op])
    data = doc.tobytes()
    page = doc[0]
    xref = next(page.annots()).xref
    f = upload(client, data)
    move = {"type": "update_annot", "page": 1, "xref": xref, "rect": [100, 500, 428, 540], "contents": "Moved text"}
    r = client.post("/api/edit/apply", json={"file_id": f["file_id"], "ops": [move]})
    assert r.status_code == 200, r.text
    moved = pymupdf.open("pdf", download(client, r.json()["outputs"][0]))
    mpage = moved[0]
    a = next(mpage.annots())
    assert abs(a.rect.y0 - 500) < 1
    assert any("TestSans" in n.replace(" ", "").replace("#20", "") for n in _annot_fonts(moved))
    assert "Moved text" in mpage.get_text().replace("\xa0", " ")


def test_freetext_on_rotated_page_is_baked_with_font(client, net):
    assert client.post("/api/fonts/test-sans/install").status_code == 200
    src = pymupdf.open("pdf", make_pdf(1))
    src[0].set_rotation(90)
    f = upload(client, src.tobytes())
    op = {
        "type": "freetext",
        "page": 1,
        "rect": [72, 100, 300, 140],
        "text": "Rotated page",
        "fontfile": "gf-test-sans",
    }
    r = client.post("/api/edit/apply", json={"file_id": f["file_id"], "ops": [op]})
    assert r.status_code == 200, r.text
    doc = pymupdf.open("pdf", download(client, r.json()["outputs"][0]))
    assert not list(doc[0].annots())
    assert any("Test Sans" in n for n in _font_names(doc))
    assert "Rotated page" in doc[0].get_text().replace("\xa0", " ")
    assert any("written into the page" in w for w in r.json()["warnings"])


def test_freetext_font_not_downloaded_keeps_standard_annotation(client, net):
    op = {"type": "freetext", "page": 1, "rect": [72, 300, 400, 340], "text": "Plain box", "fontfile": "gf-other"}
    doc, out = _apply(client, [op])
    annots = list(doc[0].annots())
    assert len(annots) == 1
    assert "Plain box" in doc[0].get_text().replace("\xa0", " ")
    assert any("not downloaded" in w for w in out["warnings"]), out


# ---- starter set -----------------------------------------------------------------------------


def test_starter_set_covers_every_category_and_arabic():
    ids = fonts.starter_ids()
    assert 40 <= len(ids) <= 70
    assert len(ids) == len(set(ids))
    by_id = fonts.catalog()["by_id"]
    cats = {by_id[i]["category"] for i in ids}
    assert cats == set(fonts.CATEGORIES)
    arabic = [i for i in ids if "arabic" in by_id[i].get("subsets", [])]
    assert len(arabic) >= 8
    assert set(fonts.pack_ids()) <= set(ids)


def test_starter_set_installed_once_in_background(client, net, monkeypatch):
    _clear_mine(client)
    monkeypatch.setattr(fonts.font_settings, "font_starter", True)
    monkeypatch.setattr(fonts, "starter_ids", lambda: ["test-sans", "test-arabic", "other", "evil-host"])
    monkeypatch.setattr(fonts, "_starter_tried", {})
    started = []
    real = fonts.start_starter
    monkeypatch.setattr(
        fonts, "start_starter", lambda owner, wait=False: started.append(owner) or real(owner, wait=True)
    )
    body = client.get("/api/fonts/installed").json()
    assert len(started) == 1  # "local" on a single-user install, the user id with accounts
    mine = {i["id"] for i in client.get("/api/fonts/installed").json()["items"]}
    assert mine == {"test-sans", "test-arabic", "other"}  # the bad host is skipped, the rest arrive
    assert "seeding" in body
    calls = len(net.calls)
    # never again for this owner (even after removing fonts), and nothing is re-downloaded
    _clear_mine(client)
    monkeypatch.setattr(fonts, "_starter_tried", {})
    assert client.get("/api/fonts/installed").json()["items"] == []
    assert len(net.calls) == calls
    # another owner gets the set straight from the shared cache
    monkeypatch.setattr(fonts, "_starter_tried", {})
    real("someone-else", wait=True)
    assert len(net.calls) == calls


def test_starter_set_offline_is_silent_and_retried(client, net, monkeypatch):
    _clear_mine(client)
    monkeypatch.setattr(fonts.font_settings, "font_starter", True)
    monkeypatch.setattr(fonts, "starter_ids", lambda: ["test-sans", "other"])
    monkeypatch.setattr(fonts, "_starter_tried", {})

    def no_dns(host):
        raise fonts.OfflineError("no network")

    monkeypatch.setattr(fonts, "_resolve_host", no_dns)
    fonts.start_starter("offline-owner", wait=True)
    assert "offline-owner" not in fonts._starter_owners()  # not marked: tried again once online
    monkeypatch.setattr(fonts, "_resolve_host", lambda host: ["185.199.108.133"])
    monkeypatch.setattr(fonts, "_starter_tried", {})
    fonts.start_starter("offline-owner", wait=True)
    assert "offline-owner" in fonts._starter_owners()
