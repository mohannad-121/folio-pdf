"""Scan enhancement and OCR text correction (app/tools/scan.py)."""

from __future__ import annotations

import base64
import io
import shutil

import cv2
import numpy as np
import pymupdf
import pytest
from PIL import Image

from app.tools import scan

from .conftest import download, make_pdf, upload, wait_job

HAVE_TESSERACT = shutil.which("tesseract") is not None


# ---- fixtures: synthetic scans ---------------------------------------------------------------

LINES = [f"Line {i}: The quick brown fox jumps over the lazy dog again." for i in range(28)]


def _text_image(dpi: int = 200, lines: list[str] = LINES, margin: float = 60) -> Image.Image:
    d = pymupdf.open()
    p = d.new_page(width=595, height=842)
    y = 90
    for line in lines:
        p.insert_text((margin, y), line, fontsize=12)
        y += 24
    pix = p.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
    return Image.frombytes("L", (pix.width, pix.height), pix.samples)


def _noisy(img: Image.Image, n: int = 2500, seed: int = 7) -> Image.Image:
    arr = np.array(img)
    rng = np.random.default_rng(seed)
    ys, xs = rng.integers(0, arr.shape[0], n), rng.integers(0, arr.shape[1], n)
    arr[ys, xs] = 0
    return Image.fromarray(arr)


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _scanned_pdf(img: Image.Image, pages: int = 1, text_layer: list[tuple[tuple[float, float], str]] | None = None,
                 size: tuple[float, float] = (595, 842)) -> bytes:
    """A PDF whose pages contain only the image (plus an optional invisible OCR text layer)."""
    doc = pymupdf.open()
    data = _png(img)
    for _ in range(pages):
        page = doc.new_page(width=size[0], height=size[1])
        page.insert_image(page.rect, stream=data)
        for pos, text in text_layer or []:
            page.insert_text(pos, text, fontsize=12, render_mode=3)
    return doc.tobytes(deflate=True)


def _skewed_scan(angle: float = 3.0) -> Image.Image:
    img = _text_image().rotate(angle, resample=Image.BICUBIC, fillcolor=255)
    return _noisy(img)


def _render(pdf: bytes, pno: int = 0, dpi: int = 100) -> np.ndarray:
    with pymupdf.open("pdf", pdf) as doc:
        pix = doc[pno].get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
        return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width).copy()


def _run(client, endpoint: str, body: dict) -> dict:
    r = client.post(endpoint, json=body)
    assert r.status_code == 200, r.text
    job = wait_job(client, r.json())
    assert job["state"] == "done", job
    return job["result"]


def _decode_data_url(url: str) -> bytes:
    assert url.startswith("data:image/png;base64,")
    raw = base64.b64decode(url.split(",", 1)[1])
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"
    return raw


def _line_skew(gray: np.ndarray) -> float:
    """Independent skew measure (not the module's estimator): minAreaRect of merged text lines.

    Ink is thresholded, dilated horizontally so each text line becomes one bar, and the median
    angle of the long bars' minimum-area rectangles is returned (degrees, magnitude only).
    """
    ink = (gray < 128).astype(np.uint8)
    ink = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))  # drop speckles
    bars = cv2.dilate(ink, cv2.getStructuringElement(cv2.MORPH_RECT, (25, 3)))
    contours, _ = cv2.findContours(bars, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    angles = []
    for c in contours:
        (_, _), (w, h), a = cv2.minAreaRect(c)
        if max(w, h) < gray.shape[1] * 0.35 or min(w, h) > max(w, h) * 0.2:
            continue
        if w < h:
            a -= 90
        a = (a + 45) % 90 - 45
        angles.append(a)
    assert angles, "no text lines found"
    return abs(float(np.median(angles)))


# ---- image algorithms -------------------------------------------------------------------------


def test_estimate_skew_measures_rotation():
    img = np.array(_text_image().rotate(4, resample=Image.BICUBIC, fillcolor=255))
    assert abs(scan.estimate_skew(img) + 4) < 0.3  # correction is clockwise (negative)
    assert scan.measure_skew(np.array(_text_image())) < 0.2
    assert scan.estimate_skew(np.full((800, 600), 255, np.uint8)) == 0.0


@pytest.mark.parametrize(
    ("rotate", "expected"), [(0, 0), (180, 180), (-90, 270), (90, 90)]
)
def test_detect_orientation_heuristic(monkeypatch, rotate, expected):
    monkeypatch.setattr(scan, "_tesseract_osd", lambda img: None)
    img = _text_image().rotate(rotate, expand=True, fillcolor=255)
    assert scan.detect_orientation(np.array(img)) == expected


def test_auto_rotate_turns_page_upright(monkeypatch):
    monkeypatch.setattr(scan, "_tesseract_osd", lambda img: None)
    upside = np.array(_text_image().rotate(180, fillcolor=255))
    out = scan.process_image(upside, 200, scan.ScanOps(auto_rotate=True, deskew=False, despeckle=0, contrast="none"))
    assert out.info["rotation"] == 180
    assert np.mean(np.abs(out.img.astype(int) - np.array(_text_image()).astype(int))) < 3


def test_punch_holes_removed():
    img = np.array(_text_image())
    for cy in (300, 800, 1300):
        cv2.circle(img, (60, cy), 27, 0, -1)  # ~7 mm holes at 200 dpi near the left edge
    out, n = scan.remove_punch_holes(img, 200)
    assert n == 3
    assert out[300, 60] > 200 and out[800, 60] > 200


def test_background_whiten_and_adaptive():
    base = np.array(_text_image()).astype(np.float32)
    shade = np.linspace(0.65, 0.95, base.shape[1], dtype=np.float32)[None, :]
    dim = np.clip(base * shade, 0, 255).astype(np.uint8)  # uneven lighting
    adaptive = scan.remove_background(dim, "adaptive", 200)
    assert np.percentile(adaptive[:, :200], 60) >= 250 and np.percentile(adaptive[:, -200:], 60) >= 250
    whiten = scan.remove_background(np.clip(base * 0.8, 0, 255).astype(np.uint8), "whiten", 200)
    assert np.percentile(whiten, 60) >= 250
    assert whiten.min() < 60  # text stays dark


def test_descreen_contrast_sharpen_keep_shape():
    img = np.array(_text_image())
    for f in (lambda a: scan.descreen(a, 200), lambda a: scan.adjust_contrast(a, "strong"),
              lambda a: scan.sharpen(a, 2, 200), lambda a: scan.despeckle(a, 3, 200)):
        out = f(img)
        assert out.shape == img.shape and out.dtype == np.uint8


# ---- enhance endpoint -----------------------------------------------------------------------


def test_enhance_deskew_despeckle_bw(client):
    src = _scanned_pdf(_skewed_scan(3.0))
    before = _render(src)
    assert scan.measure_skew(before) > 2.5
    f = upload(client, src, "scan.pdf")
    res = _run(client, "/api/scan/enhance", {
        "file_id": f["file_id"], "operations": {"deskew": True, "despeckle": 2, "output_mode": "bw"},
    })
    out = download(client, res["outputs"][0])
    assert len(out) < len(src)
    with pymupdf.open("pdf", out) as doc:
        assert doc.page_count == 1
        page = doc[0]
        assert not page.get_text().strip()
        assert not page.get_drawings()
        imgs = page.get_images(full=True)
        assert len(imgs) == 1
        assert "CCITTFax" in doc.xref_get_key(imgs[0][0], "Filter")[1]
        assert abs(page.rect.width - 595) < 2 and abs(page.rect.height - 842) < 2
    assert scan.measure_skew(_render(out)) < 0.5
    # re-measured with an independent estimator (minAreaRect of text lines)
    assert abs(_line_skew(_render(src, dpi=150)) - 3) < 0.5
    assert _line_skew(_render(out, dpi=150)) < 0.5
    row = res["data"]["pages"][0]
    assert row["status"] == "pass" and abs(row["angle"] + 3) < 0.4
    assert "deskew" in row["ops"] and "bw" in row["ops"]
    # despeckled: far fewer isolated dark pixels than the noisy input
    after = _render(out, dpi=200)
    n_before, _, st_b, _ = cv2.connectedComponentsWithStats((_render(src, dpi=200) < 128).astype(np.uint8))
    n_after, _, st_a, _ = cv2.connectedComponentsWithStats((after < 128).astype(np.uint8))
    assert (st_a[1:, 4] <= 2).sum() < 0.2 * (st_b[1:, 4] <= 2).sum()


def test_enhance_flat_options_gray_default(client):
    f = upload(client, _scanned_pdf(_skewed_scan(2.0), pages=2), "two.pdf")
    res = _run(client, "/api/scan/enhance", {"file_id": f["file_id"], "output_mode": "gray", "despeckle": 1,
                                             "pages": "2"})
    data = res["data"]
    assert data["pages_processed"] == 1 and data["output_mode"] == "gray"
    out = download(client, res["outputs"][0])
    with pymupdf.open("pdf", out) as doc:
        assert doc.page_count == 2
        x1 = doc[1].get_images(full=True)[0][0]
        assert "DCT" in doc.xref_get_key(x1, "Filter")[1]
        assert doc.xref_get_key(doc[0].get_images(full=True)[0][0], "Filter")[1] != "/DCTDecode"


def test_enhance_auto_crop_trims_padded_border(client):
    inner = _text_image(dpi=150)
    canvas = Image.new("L", (inner.width + 600, inner.height + 600), 255)
    canvas.paste(inner, (300, 300))
    w_pt, h_pt = canvas.width * 72 / 150, canvas.height * 72 / 150
    f = upload(client, _scanned_pdf(canvas, size=(w_pt, h_pt)), "padded.pdf")
    res = _run(client, "/api/scan/enhance", {"file_id": f["file_id"], "operations": {
        "auto_crop": True, "deskew": False, "crop_margin_mm": 5}})
    out = download(client, res["outputs"][0])
    with pymupdf.open("pdf", out) as doc:
        r = doc[0].rect
    assert r.width < w_pt - 200 and r.height < h_pt - 200
    assert res["data"]["pages"][0]["cropped"] is True


def test_enhance_dark_scanner_border_removed(client):
    inner = _text_image(dpi=150)
    canvas = Image.new("L", (inner.width + 160, inner.height + 160), 20)
    canvas.paste(inner, (80, 80))
    f = upload(client, _png(canvas), "border.png", "image/png")
    res = _run(client, "/api/scan/enhance", {"file_id": f["file_id"], "auto_crop": True, "deskew": False})
    arr = _render(download(client, res["outputs"][0]))
    assert arr[:4].mean() > 200 and arr[:, :4].mean() > 200  # no black frame left


def test_enhance_perspective_photo(client):
    photo = np.full((1400, 1050, 3), (70, 60, 55), np.uint8)
    quad = np.array([[230, 170], [820, 210], [960, 1260], [100, 1200]], np.int32)
    cv2.fillConvexPoly(photo, quad, (240, 238, 230))
    for i in range(8):  # some "text" inside the page
        cv2.line(photo, (300, 350 + i * 90), (750, 360 + i * 95), (30, 30, 30), 6)
    f = upload(client, _png(Image.fromarray(photo)), "photo.png", "image/png")
    res = _run(client, "/api/scan/enhance", {"file_id": f["file_id"], "operations": {
        "perspective": "auto", "deskew": False, "output_mode": "color", "contrast": "none", "despeckle": 0}})
    assert res["data"]["pages"][0]["perspective"] is True
    with pymupdf.open("pdf", download(client, res["outputs"][0])) as doc:
        pix = doc[0].get_pixmap(dpi=40)
        arr = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)
    # rectangular page: every corner is paper, not the dark background
    for y, x in ((2, 2), (2, -3), (-3, 2), (-3, -3)):
        assert arr[y, x].mean() > 180, (y, x, arr[y, x])
    ratio = arr.shape[0] / arr.shape[1]
    assert 1.15 < ratio < 1.3  # max edge lengths of the quad: 860 x 1050


def test_enhance_keeps_and_moves_text_layer(client):
    layer = [((60, 90 + 24 * i), line) for i, line in enumerate(LINES[:5])]
    src = _scanned_pdf(_skewed_scan(3.0), text_layer=layer)
    f = upload(client, src, "ocred.pdf")
    res = _run(client, "/api/scan/enhance", {"file_id": f["file_id"], "deskew": True, "output_mode": "bw"})
    with pymupdf.open("pdf", download(client, res["outputs"][0])) as doc:
        page = doc[0]
        text = page.get_text()
        assert "quick brown fox" in text and "Line 4" in text
        assert all(s["type"] == 3 for s in page.get_texttrace())
        hits = page.search_for("Line 0")
        assert hits and abs(hits[0].x0 - 60) < 25
    assert res["data"]["pages"][0]["status"] == "pass"


def test_enhance_drop_text_layer(client):
    src = _scanned_pdf(_skewed_scan(1.0), text_layer=[((60, 90), "hidden words")])
    f = upload(client, src, "ocred.pdf")
    res = _run(client, "/api/scan/enhance", {"file_id": f["file_id"], "keep_text_layer": False})
    with pymupdf.open("pdf", download(client, res["outputs"][0])) as doc:
        assert not doc[0].get_text().strip()
    assert any("text layer was dropped" in w for w in res["warnings"])


def test_enhance_skips_vector_pages(client):
    f = upload(client, make_pdf(2), "vector.pdf")
    res = _run(client, "/api/scan/enhance", {"file_id": f["file_id"]})
    assert res["data"]["pages_processed"] == 0 and res["data"]["pages_skipped"] == 2
    assert any("left untouched" in w for w in res["warnings"])
    with pymupdf.open("pdf", download(client, res["outputs"][0])) as doc:
        assert "Hello Folio page 2" in doc[1].get_text()
        assert not doc[0].get_images()


def test_enhance_force_processes_vector_page(client):
    f = upload(client, make_pdf(1), "vector.pdf")
    res = _run(client, "/api/scan/enhance", {"file_id": f["file_id"], "force": True, "keep_text_layer": False,
                                             "deskew": False})
    assert res["data"]["pages_processed"] == 1
    with pymupdf.open("pdf", download(client, res["outputs"][0])) as doc:
        assert len(doc[0].get_images()) == 1 and not doc[0].get_text().strip()


def test_enhance_combines_images_and_pdfs(client):
    a = upload(client, _png(_noisy(_text_image(dpi=150))), "a.png", "image/png")
    b = upload(client, _scanned_pdf(_skewed_scan(2.0)), "b.pdf")
    res = _run(client, "/api/scan/enhance", {"file_ids": [a["file_id"], b["file_id"]], "output_mode": "bw"})
    assert len(res["outputs"]) == 1 and res["outputs"][0]["page_count"] == 2
    assert [p["page"] for p in res["data"]["pages"]] == [1, 2]
    sep = _run(client, "/api/scan/enhance", {"file_ids": [a["file_id"], b["file_id"]], "combine": False})
    assert len(sep["outputs"]) == 2


def test_enhance_with_dpi_resample(client):
    f = upload(client, _scanned_pdf(_skewed_scan(0)), "s.pdf")
    res = _run(client, "/api/scan/enhance", {"file_id": f["file_id"], "dpi": 100, "deskew": False})
    with pymupdf.open("pdf", download(client, res["outputs"][0])) as doc:
        info = doc[0].get_image_info()[0]
        assert abs(info["width"] - 827) <= 2
    assert res["data"]["pages"][0]["dpi"] == 100


def test_enhance_errors(client):
    f = upload(client, _scanned_pdf(_skewed_scan(1)), "s.pdf")
    assert client.post("/api/scan/enhance", json={"file_id": f["file_id"], "pages": "9"}).status_code == 400
    assert client.post("/api/scan/enhance", json={}).status_code == 400
    txt = upload(client, b"plain words", "notes.txt", "text/plain")
    assert client.post("/api/scan/enhance", json={"file_id": txt["file_id"]}).status_code == 400
    bad = client.post("/api/scan/enhance", json={"file_id": f["file_id"], "operations": {"despeckle": 7}})
    assert bad.status_code == 422


# ---- preview --------------------------------------------------------------------------------


def test_preview_returns_before_and_after(client):
    f = upload(client, _scanned_pdf(_skewed_scan(3.0)), "scan.pdf")
    r = client.post("/api/scan/preview", json={"file_id": f["file_id"], "page": 1, "output_mode": "bw"})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    before = Image.open(io.BytesIO(_decode_data_url(data["before"])))
    after = Image.open(io.BytesIO(_decode_data_url(data["after"])))
    assert before.size[0] > 100 and after.size[0] > 100
    assert abs(data["angle"] + 3) < 0.5
    img = upload(client, _png(_text_image(150)), "p.png", "image/png")
    r2 = client.post("/api/scan/preview", json={"file_id": img["file_id"], "operations": {"contrast": "strong"}})
    assert r2.status_code == 200
    assert client.post("/api/scan/preview", json={"file_id": f["file_id"], "page": 5}).status_code == 400


# ---- append ---------------------------------------------------------------------------------


def test_append_scans_after_page(client):
    base = upload(client, make_pdf(2), "base.pdf")
    scan_img = upload(client, _png(_noisy(_text_image(150))), "scan.png", "image/png")
    scan_pdf = upload(client, _scanned_pdf(_skewed_scan(2.0)), "more.pdf")
    res = _run(client, "/api/scan/append", {
        "file_id": base["file_id"], "scan_file_ids": [scan_img["file_id"], scan_pdf["file_id"]],
        "position": "after page 1", "enhance": {"output_mode": "bw"}})
    assert res["data"]["inserted_at"] == 2 and res["data"]["pages_added"] == 2
    with pymupdf.open("pdf", download(client, res["outputs"][0])) as doc:
        assert doc.page_count == 4
        assert "Hello Folio page 1" in doc[0].get_text() and "Hello Folio page 2" in doc[3].get_text()
        for pno in (1, 2):
            x = doc[pno].get_images(full=True)[0][0]
            assert "CCITTFax" in doc.xref_get_key(x, "Filter")[1]


def test_append_generic_form_and_errors(client):
    base = upload(client, make_pdf(1), "base.pdf")
    scan_img = upload(client, _png(_text_image(150)), "scan.png", "image/png")
    res = _run(client, "/api/scan/append", {"file_id": base["file_id"], "scan_file_id": scan_img["file_id"],
                                            "position": "start", "output_mode": "gray"})
    with pymupdf.open("pdf", download(client, res["outputs"][0])) as doc:
        assert doc.page_count == 2 and "Hello Folio" in doc[1].get_text()
    r = client.post("/api/scan/append", json={"file_id": base["file_id"], "scan_file_id": scan_img["file_id"],
                                              "position": "after page 9"})
    assert r.status_code == 400
    r = client.post("/api/scan/append", json={"file_id": base["file_id"]})
    assert r.status_code == 400
    r = client.post("/api/scan/append", json={"file_id": base["file_id"], "scan_file_id": scan_img["file_id"],
                                              "position": "sideways"})
    assert r.status_code == 400


# ---- OCR words ------------------------------------------------------------------------------

OCR_LAYER = [((60, 90), "The qu1ck brown fox"), ((60, 114), "jumps ovcr the lazy dog")]


def _ocr_pdf() -> bytes:
    return _scanned_pdf(_text_image(lines=["The quick brown fox", "jumps over the lazy dog"]), text_layer=OCR_LAYER)


def test_word_confidence_heuristics():
    assert scan.word_confidence("quick")[0] == 1.0
    assert scan.word_confidence("l0ve")[0] < 0.6
    assert scan.word_confidence("2nd")[0] == 1.0
    assert scan.word_confidence("A4")[0] == 1.0
    assert scan.word_confidence("wo¦rd")[0] < 0.7
    assert scan.word_confidence("lllll")[0] < 0.7


def test_get_ocr_words(client):
    f = upload(client, _ocr_pdf(), "ocr.pdf")
    r = client.get(f"/api/scan/ocr-words/{f['file_id']}/1")
    assert r.status_code == 200, r.text
    data = r.json()
    words = {w["text"]: w for w in data["words"]}
    assert words["qu1ck"]["invisible"] and words["qu1ck"]["suspicious"]
    assert not words["brown"]["suspicious"]
    assert words["brown"]["bbox_px"][2] > words["brown"]["bbox_px"][0]
    assert data["has_text_layer"] and data["scanned"] and data["suspicious"] >= 1
    _decode_data_url(data["image"])
    assert client.get(f"/api/scan/ocr-words/{f['file_id']}/3").status_code == 404


def test_edit_ocr_word_by_index(client):
    src = _ocr_pdf()
    f = upload(client, src, "ocr.pdf")
    words = client.get(f"/api/scan/ocr-words/{f['file_id']}/1", params={"image": False}).json()["words"]
    idx = next(w["index"] for w in words if w["text"] == "qu1ck")
    r = client.post("/api/scan/ocr-words", json={"file_id": f["file_id"],
                                                 "edits": [{"page": 1, "index": idx, "new_text": "quick"}]})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["changed"] == 1
    out = download(client, r.json()["outputs"][0])
    with pymupdf.open("pdf", src) as a, pymupdf.open("pdf", out) as b:
        old_text, new_text = a[0].get_text(), b[0].get_text()
        assert "qu1ck" in old_text and "qu1ck" not in new_text
        assert "quick" in new_text and "brown" in new_text and "lazy" in new_text
        assert all(s["type"] == 3 for s in b[0].get_texttrace())
        assert len(b[0].get_images()) == 1
        hit = b[0].search_for("quick")[0]
        orig = a[0].search_for("qu1ck")[0]
        assert abs(hit.x0 - orig.x0) < 2 and abs(hit.x1 - orig.x1) < 3 and abs(hit.y1 - orig.y1) < 3
        # the scan image is pixel-identical
        assert np.array_equal(_render(src), _render(out))


def test_edit_ocr_words_corrections_bbox_and_delete(client):
    f = upload(client, _ocr_pdf(), "ocr.pdf")
    words = client.get(f"/api/scan/ocr-words/{f['file_id']}/1", params={"image": False}).json()["words"]
    lazy = next(w for w in words if w["text"] == "lazy")
    r = client.post("/api/scan/ocr-words", json={
        "file_id": f["file_id"],
        "corrections": "ovcr => over\nqu1ck -> quick",
        "edits": [{"page": 1, "bbox": lazy["bbox"], "new_text": "sleepy"}],
        "delete": [{"page": 1, "text": "dog"}],
    })
    assert r.status_code == 200, r.text
    assert r.json()["data"]["changed"] == 4
    with pymupdf.open("pdf", download(client, r.json()["outputs"][0])) as doc:
        text = doc[0].get_text()
    assert "over" in text and "quick" in text and "sleepy" in text
    assert "ovcr" not in text and "dog" not in text and "lazy" not in text


def test_edit_ocr_words_errors(client):
    f = upload(client, _ocr_pdf(), "ocr.pdf")
    assert client.post("/api/scan/ocr-words", json={"file_id": f["file_id"]}).status_code == 400
    r = client.post("/api/scan/ocr-words", json={"file_id": f["file_id"],
                                                 "edits": [{"page": 1, "index": 999, "new_text": "x"}]})
    assert r.status_code == 404
    r = client.post("/api/scan/ocr-words", json={"file_id": f["file_id"], "corrections": "no arrow here"})
    assert r.status_code == 422
    vec = upload(client, make_pdf(1), "vector.pdf")
    r = client.post("/api/scan/ocr-words", json={"file_id": vec["file_id"],
                                                 "edits": [{"page": 1, "text": "Hello", "new_text": "Hi"}]})
    assert r.status_code == 200
    assert any("visible text" in w for w in r.json()["warnings"])


def test_edit_ocr_word_on_rotated_page(client):
    doc = pymupdf.open("pdf", _ocr_pdf())
    doc[0].set_rotation(90)
    f = upload(client, doc.tobytes(), "rot.pdf")
    r = client.post("/api/scan/ocr-words", json={"file_id": f["file_id"],
                                                 "edits": [{"page": 1, "text": "qu1ck", "new_text": "quick"}]})
    assert r.status_code == 200, r.text
    with pymupdf.open("pdf", download(client, r.json()["outputs"][0])) as out:
        assert out[0].rotation == 90 and "quick" in out[0].get_text()


@pytest.mark.skipif(HAVE_TESSERACT, reason="checks the behaviour without Tesseract")
def test_rerun_ocr_needs_tesseract(client):
    f = upload(client, _ocr_pdf(), "ocr.pdf")
    r = client.post("/api/scan/ocr-words/re-run", json={"file_id": f["file_id"], "page": 1,
                                                        "rect": [50, 70, 300, 130], "lang": "eng"})
    assert r.status_code == 501


@pytest.mark.skipif(not HAVE_TESSERACT, reason="Tesseract is not installed")
def test_rerun_ocr_region(client):
    f = upload(client, _ocr_pdf(), "ocr.pdf")
    r = client.post("/api/scan/ocr-words/re-run", json={"file_id": f["file_id"], "page": 1,
                                                        "rect": [50, 70, 400, 100], "lang": "eng"})
    assert r.status_code == 200, r.text
    with pymupdf.open("pdf", download(client, r.json()["outputs"][0])) as doc:
        assert "quick" in doc[0].get_text()


def test_ocr_quality(client):
    f = upload(client, _ocr_pdf(), "ocr.pdf")
    r = client.get(f"/api/scan/ocr-quality/{f['file_id']}")
    assert r.status_code == 200
    data = r.json()
    assert data["pages"][0]["suspicious"] >= 2 and data["pages"][0]["text_layer"] is True
    assert 0 <= data["score"] < 100
    clean = upload(client, _scanned_pdf(_text_image(lines=["The quick brown fox"]),
                                        text_layer=[((60, 90), "The quick brown fox")]), "clean.pdf")
    r2 = client.post("/api/scan/ocr-quality", json={"file_id": clean["file_id"]})
    assert r2.status_code == 200
    page = r2.json()["data"]["pages"][0]
    assert page["status"] == "pass" and page["suspicious"] == 0
    bare = upload(client, _scanned_pdf(_text_image(lines=["no text layer"])), "bare.pdf")
    row = client.get(f"/api/scan/ocr-quality/{bare['file_id']}").json()["pages"][0]
    assert row["status"] == "fail" and row["note"] == "needs OCR"
    assert client.post("/api/scan/ocr-quality", json={"file_id": clean["file_id"], "pages": "4"}).status_code == 400


def test_enhance_moves_annotations_and_links_with_crop(client):
    inner = _text_image(dpi=150)
    canvas = Image.new("L", (inner.width + 600, inner.height + 600), 255)
    canvas.paste(inner, (300, 300))
    w_pt, h_pt = canvas.width * 72 / 150, canvas.height * 72 / 150
    doc = pymupdf.open("pdf", _scanned_pdf(canvas, size=(w_pt, h_pt)))
    page = doc[0]
    target = pymupdf.Rect(300, 300, 360, 320)
    page.add_rect_annot(target)
    ink_x0 = page.add_ink_annot([[(305, 305), (355, 315)]]).rect.x0
    page.insert_link({"kind": pymupdf.LINK_URI, "from": target, "uri": "https://example.com/"})
    f = upload(client, doc.tobytes(), "annotated.pdf")
    doc.close()
    res = _run(client, "/api/scan/enhance", {"file_id": f["file_id"], "auto_crop": True, "deskew": False})
    row = res["data"]["pages"][0]
    assert row["cropped"]
    with pymupdf.open("pdf", download(client, res["outputs"][0])) as out:
        page = out[0]
        rects = {a.type[1]: a.rect for a in page.annots()}
        link = page.get_links()[0]
    shift_x = target.x0 - rects["Square"].x0
    assert shift_x > 50  # moved left by the cropped margin
    assert abs((target.x0 - link["from"].x0) - shift_x) < 2 and link["uri"] == "https://example.com/"
    assert abs((ink_x0 - rects["Ink"].x0) - shift_x) < 2


def test_enhance_rotated_scanned_page_keeps_text(client):
    layer = [((60, 90 + 24 * i), line) for i, line in enumerate(LINES[:3])]
    doc = pymupdf.open("pdf", _scanned_pdf(_text_image(), text_layer=layer))
    doc[0].set_rotation(90)
    f = upload(client, doc.tobytes(), "rotated.pdf")
    res = _run(client, "/api/scan/enhance", {"file_id": f["file_id"], "output_mode": "bw"})
    with pymupdf.open("pdf", download(client, res["outputs"][0])) as out:
        page = out[0]
        assert page.rotation == 0 and page.rect.width > page.rect.height  # baked into the image
        assert "Line 2" in page.get_text()
        line_dirs = [ln["dir"] for b in page.get_text("dict")["blocks"] for ln in b.get("lines", [])]
        assert line_dirs and all(abs(d[1] - 1) < 0.01 for d in line_dirs)  # text runs downwards, like the image


# ---- review fixes: 16-bit input, corrupt PDFs, reading order, GET gating, multi-scan append ----


def _sixteen_bit(fmt: str) -> bytes:
    """A 16-bit greyscale scan (mode I;16), as flatbed scanners save PNG/TIFF."""
    page = np.array(_text_image(150)).astype(np.uint16) * 257
    buf = io.BytesIO()
    Image.fromarray(page).save(buf, fmt)
    return buf.getvalue()


@pytest.mark.parametrize(("fmt", "name", "ctype"), [("PNG", "s16.png", "image/png"), ("TIFF", "s16.tif", "image/tiff")])
def test_enhance_and_preview_16bit_images(client, fmt, name, ctype):
    data = _sixteen_bit(fmt)
    assert Image.open(io.BytesIO(data)).mode.startswith("I")
    f = upload(client, data, name, ctype)
    res = _run(client, "/api/scan/enhance", {"file_id": f["file_id"], "output_mode": "gray"})
    out = download(client, res["outputs"][0])
    gray = _render(out)
    assert gray.min() < 80 and np.percentile(gray, 50) > 200  # dark text on light paper, not inverted or flat
    r = client.post("/api/scan/preview", json={"file_id": f["file_id"]})
    assert r.status_code == 200, r.text
    _decode_data_url(r.json()["data"]["after"])


def test_pil_to_array_high_bit_depth_modes():
    ramp = np.tile(np.linspace(0, 65535, 300).astype(np.uint16), (20, 1))
    out = scan._pil_to_array(Image.fromarray(ramp), False)
    assert out.dtype == np.uint8 and out[0, 0] == 0 and out[0, -1] == 255
    floats = Image.fromarray(np.tile(np.linspace(-1, 1, 50, dtype=np.float32), (5, 1)))
    assert scan._pil_to_array(floats, True).shape == (5, 50, 3)


def test_corrupt_pdf_is_400(client):
    bad = upload(client, b"%PDF-1.4 garbage not a pdf", "broken.pdf")
    fid = bad["file_id"]
    for endpoint, body in [("/api/scan/enhance", {"file_id": fid}), ("/api/scan/preview", {"file_id": fid}),
                           ("/api/scan/ocr-quality", {"file_id": fid}),
                           ("/api/scan/ocr-words", {"file_id": fid, "delete": [{"page": 1, "index": 0}]})]:
        r = client.post(endpoint, json=body)
        assert r.status_code == 400, (endpoint, r.status_code, r.text)
    assert client.get(f"/api/scan/ocr-words/{fid}/1").status_code == 400
    assert client.get(f"/api/scan/ocr-quality/{fid}").status_code == 400


def _layer_pdf(per_word: bool) -> bytes:
    """Image page with an invisible two-line layer, as one span per line or one span per word."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(page.rect, stream=_png(Image.new("L", (300, 400), 255)))
    for i, line in enumerate(["Invoice numbcr 12345 total amount due", "Second line stays here"]):
        y, x = 100 + i * 20, 72.0
        if not per_word:
            page.insert_text((x, y), line, fontsize=11, render_mode=3)
            continue
        for w in line.split():
            page.insert_text((x, y), w, fontsize=11, render_mode=3)
            x += pymupdf.get_text_length(w + " ", fontsize=11)
    return doc.tobytes()


@pytest.mark.parametrize("per_word", [False, True])
def test_edit_ocr_words_keeps_reading_order(client, per_word):
    f = upload(client, _layer_pdf(per_word), "layer.pdf")
    words = client.get(f"/api/scan/ocr-words/{f['file_id']}/1", params={"image": False}).json()["words"]
    idx = {w["text"]: w["index"] for w in words}
    r = client.post("/api/scan/ocr-words", json={"file_id": f["file_id"], "edits": [
        {"page": 1, "index": idx["numbcr"], "new_text": "number"},
        {"page": 1, "index": idx["total"], "new_text": "totals"},
    ], "delete": [{"page": 1, "index": idx["due"]}]})
    assert r.status_code == 200, r.text
    with pymupdf.open("pdf", download(client, r.json()["outputs"][0])) as doc:
        page = doc[0]
        assert page.get_text() == "Invoice number 12345 totals amount\nSecond line stays here\n"
        assert page.search_for("Invoice number 12345 totals")
        assert all(s["type"] == 3 for s in page.get_texttrace())
        hit = page.search_for("number")[0]
        assert abs(hit.x0 - pymupdf.get_text_length("Invoice ", fontsize=11) - 72) < 2


def test_get_routes_are_plan_gated(bclient):
    f = upload(bclient, _ocr_pdf(), "ocr.pdf")
    for url in (f"/api/scan/ocr-words/{f['file_id']}/1", f"/api/scan/ocr-quality/{f['file_id']}"):
        r = bclient.get(url)
        assert r.status_code == 402, (url, r.text)
        assert r.json()["detail"]["required_plan"] == "plus"


def test_append_many_scans_via_file_ids(client):
    base = upload(client, make_pdf(1), "base.pdf")
    scans = [upload(client, _png(_text_image(120)), f"s{i}.png", "image/png")["file_id"] for i in range(3)]
    res = _run(client, "/api/scan/append", {"file_id": base["file_id"], "file_ids": scans, "position": "end"})
    assert res["data"]["pages_added"] == 3
    with pymupdf.open("pdf", download(client, res["outputs"][0])) as doc:
        assert doc.page_count == 4 and "Hello Folio page 1" in doc[0].get_text()
