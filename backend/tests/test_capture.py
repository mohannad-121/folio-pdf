"""Mobile capture: perspective warp + filters -> PDF, page detection, business cards -> vCard."""

from __future__ import annotations

import cv2
import numpy as np
import pymupdf
import pytest

from app import pdfutil
from app.tools import capture

from .conftest import download, make_pdf, upload, wait_job

QUAD = [(220, 160), (1010, 230), (960, 830), (260, 760)]  # tl, tr, br, bl in a 1200x1000 photo


def _photo(quad=QUAD, size=(1000, 1200), text=True) -> bytes:
    """A dark 'table' with a white sheet (with some dark 'text' lines) photographed at an angle."""
    h, w = size
    img = np.full((h, w, 3), (40, 50, 60), np.uint8)
    pts = np.array(quad, np.int32)
    cv2.fillConvexPoly(img, pts, (245, 245, 245))
    if text:
        tl, tr, br, bl = (np.array(p, np.float32) for p in quad)
        for k in range(3, 9):
            t = k / 10
            a = tl + (bl - tl) * t
            b = tr + (br - tr) * t
            a2 = a + (b - a) * 0.15
            b2 = a + (b - a) * 0.8
            cv2.line(img, tuple(int(v) for v in a2), tuple(int(v) for v in b2), (30, 30, 30), 6)
    ok, enc = cv2.imencode(".png", img)
    assert ok
    return enc.tobytes()


def _expected_aspect(quad=QUAD) -> float:
    tl, tr, br, bl = (np.array(p, np.float64) for p in quad)
    width = max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl))
    height = max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr))
    return width / height


def _finalize(client, body) -> dict:
    r = client.post("/api/capture/finalize", json=body)
    assert r.status_code == 200, r.text
    job = wait_job(client, r.json())
    assert job["state"] == "done", job
    return job["result"]


def _page_image(pdf: bytes) -> tuple[pymupdf.Document, dict]:
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    xref = doc[0].get_images(full=True)[0][0]
    return doc, doc.extract_image(xref)


def test_status(client):
    r = client.get("/api/capture/status")
    assert r.status_code == 200
    body = r.json()
    assert "ocr" in body and "bw" in body["filters"]


def test_finalize_warps_quad_to_page_with_matching_aspect(client):
    f = upload(client, _photo(), "photo.png", "image/png")
    res = _finalize(
        client,
        {
            "images": [f["file_id"]],
            "corners": [[list(p) for p in QUAD]],
            "corners_space": "pixels",
            "filter": "original",
        },
    )
    out = res["outputs"][0]
    assert out["name"] == "Scan.pdf" and res["data"]["pages"] == 1
    doc = pymupdf.open(stream=download(client, out), filetype="pdf")
    page = doc[0]
    assert page.rect.width / page.rect.height == pytest.approx(_expected_aspect(), rel=0.02)
    # The page shows the sheet only: mostly white, no dark table border at the edges.
    pix = page.get_pixmap(dpi=40, colorspace=pymupdf.csGRAY)
    arr = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)
    assert arr[2:-2, 2:-2].mean() > 180
    assert arr[3:-3, 3].mean() > 200 and arr[3, 3:-3].mean() > 200


def test_finalize_normalized_corners_rotation_and_page_size(client):
    f = upload(client, _photo(), "photo.png", "image/png")
    w, h = 1200, 1000
    norm = [[x / w, y / h] for x, y in reversed(QUAD)]  # any order is accepted
    res = _finalize(
        client,
        {
            "images": [f["file_id"], f["file_id"]],
            "corners": [norm, None],
            "rotations": [90, None],
            "filter": "auto",
            "page_size": "a4",
            "name": "Receipts",
        },
    )
    out = res["outputs"][0]
    assert out["name"] == "Receipts.pdf"
    doc = pymupdf.open(stream=download(client, out), filetype="pdf")
    assert doc.page_count == 2
    # page 1: the sheet is landscape (~1.3:1) but rotated 90 degrees -> portrait A4
    assert doc[0].rect.width == pytest.approx(595.28, abs=0.5)
    # page 2: uncropped 1200x1000 photo -> landscape A4
    assert doc[1].rect.width == pytest.approx(841.89, abs=0.5)


def test_finalize_filters_gray_and_bw(client):
    f = upload(client, _photo(), "photo.png", "image/png")
    quad = [list(p) for p in QUAD]
    res = _finalize(client, {"images": [f["file_id"]], "corners": [quad], "corners_space": "pixels", "filter": "gray"})
    _, info = _page_image(download(client, res["outputs"][0]))
    assert info["colorspace"] == 1

    res = _finalize(client, {"images": [f["file_id"]], "corners": [quad], "corners_space": "pixels", "filter": "bw"})
    doc, info = _page_image(download(client, res["outputs"][0]))
    assert info["colorspace"] == 1 and info["bpc"] == 1


def test_apply_filter_outputs():
    img = cv2.imdecode(np.frombuffer(_photo(), np.uint8), cv2.IMREAD_COLOR)
    gray = capture.apply_filter(img, "gray")
    assert gray.ndim == 2
    bw = capture.apply_filter(img, "bw")
    assert bw.ndim == 2 and set(np.unique(bw)) <= {0, 255}
    for name in ("original", "auto", "whiteboard"):
        out = capture.apply_filter(img, name)
        assert out.shape == img.shape and out.dtype == np.uint8


def test_order_corners_any_order():
    shuffled = np.array([QUAD[2], QUAD[0], QUAD[3], QUAD[1]], np.float32)
    assert capture.order_corners(shuffled).tolist() == [list(map(float, p)) for p in QUAD]


def test_detect_finds_sheet(client):
    f = upload(client, _photo(text=False), "photo.png", "image/png")
    r = client.post("/api/capture/detect", json={"file_id": f["file_id"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["corners"] is not None and body["confidence"] > 0.3
    for (x, y), (ex, ey) in zip(body["corners"], QUAD, strict=True):
        assert abs(x * 1200 - ex) < 20 and abs(y * 1000 - ey) < 20


def test_finalize_rejects_bad_input(client):
    f = upload(client, _photo(), "photo.png", "image/png")
    fid = f["file_id"]
    # collinear corners
    line = [[0, 0], [0.5, 0.5], [1, 1], [0.2, 0.2]]
    r = client.post("/api/capture/finalize", json={"images": [fid], "corners": [line]})
    assert r.status_code == 400
    # corners out of range
    r = client.post("/api/capture/finalize", json={"images": [fid], "corners": [[[0, 0], [3, 0], [1, 1], [0, 1]]]})
    assert r.status_code == 400
    # mismatched list lengths, bad id, bad language
    assert client.post("/api/capture/finalize", json={"images": [fid], "corners": []}).status_code == 422
    assert client.post("/api/capture/finalize", json={"images": ["../../etc"]}).status_code == 422
    assert client.post("/api/capture/finalize", json={"images": [fid], "language": "eng;rm"}).status_code == 422
    assert client.post("/api/capture/finalize", json={"images": [fid], "rotations": [45]}).status_code == 422
    # unknown file
    assert client.post("/api/capture/finalize", json={"images": ["0" * 32]}).status_code == 404


def test_finalize_non_image_fails_job(client):
    pdf = upload(client, make_pdf(1), "doc.pdf")
    r = client.post("/api/capture/finalize", json={"images": [pdf["file_id"]]})
    assert r.status_code == 200
    job = wait_job(client, r.json())
    assert job["state"] == "error" and "not a supported image" in (job["error"] or "")


def test_finalize_ocr_without_tesseract_warns(client, monkeypatch):
    monkeypatch.setattr(pdfutil, "find_binary", lambda *a, **k: None)
    f = upload(client, _photo(), "photo.png", "image/png")
    res = _finalize(client, {"images": [f["file_id"]], "ocr": True})
    assert res["data"]["ocr"] is False
    assert any("Tesseract is not installed" in w for w in res["warnings"])


SAMPLE_CARD = """
ACME ROBOTICS INC.
Jane A. Doe
Senior Product Manager

T: +1 (415) 555-0134
M: +1 415 555 0199
Fax: +1 415 555 0100
jane.doe@acmerobotics.com
www.acmerobotics.com
500 Market Street, Suite 200
San Francisco, CA 94105
"""


def test_parse_business_card_fields():
    c = capture.parse_business_card(SAMPLE_CARD)
    assert c.name == "Jane A. Doe"
    assert c.given_name == "Jane" and c.family_name == "A. Doe"
    assert c.title == "Senior Product Manager"
    assert c.company == "ACME ROBOTICS INC."
    assert c.emails == ["jane.doe@acmerobotics.com"]
    assert c.websites == ["www.acmerobotics.com"]
    kinds = {p.type: p.number for p in c.phones}
    assert kinds["work"] == "+1 (415) 555-0134"
    assert kinds["cell"] == "+1 415 555 0199"
    assert kinds["fax"] == "+1 415 555 0100"
    assert "500 Market Street" in c.address and "94105" in c.address

    v = capture.to_vcard(c)
    assert v.startswith("BEGIN:VCARD\r\nVERSION:3.0\r\n") and v.endswith("END:VCARD\r\n")
    assert "N:A. Doe;Jane;;;\r\n" in v
    assert "FN:Jane A. Doe\r\n" in v
    assert "ORG:ACME ROBOTICS INC.\r\n" in v
    assert "TITLE:Senior Product Manager\r\n" in v
    assert "TEL;TYPE=CELL,VOICE:+1 415 555 0199\r\n" in v
    assert "TEL;TYPE=WORK,FAX:+1 415 555 0100\r\n" in v
    assert "EMAIL;TYPE=INTERNET,WORK:jane.doe@acmerobotics.com\r\n" in v
    assert "URL:https://www.acmerobotics.com\r\n" in v
    assert "ADR;TYPE=WORK:;;500 Market Street\\, Suite 200\\, San Francisco\\, CA 94105;;;;" in v.replace("\r\n ", "")


def test_parse_card_company_from_email_domain_and_name_scoring():
    text = "Welcome\nJohn Smith\nLead Engineer\njohn.smith@widgetworks.io\n+44 20 7946 0958"
    c = capture.parse_business_card(text)
    assert c.name == "John Smith"
    assert c.title == "Lead Engineer"
    assert c.company == "Widgetworks"
    assert c.phones[0].number == "+44 20 7946 0958"


def test_vcard_escaping_and_folding():
    c = capture.Contact(name='Zoë; "Tester"', note="line1\nline2, " + "x" * 120)
    v = capture.to_vcard(c)
    assert 'FN:Zoë\\; "Tester"' in v
    for line in v.split("\r\n"):
        assert len(line.encode("utf-8")) <= 75
    assert "NOTE:line1\\nline2\\, " in v


def test_vcard_phone_with_newlines_stays_on_one_line():
    c = capture.Contact(name="Eve", phones=[capture.Phone(type="cell", number="123\r\nTEL:999")])
    v = capture.to_vcard(c)
    lines = v.split("\r\n")
    assert "TEL;TYPE=CELL,VOICE:123 999" in lines
    assert "999" not in lines and all("\n" not in ln and "\r" not in ln for ln in lines)


def test_vcard_endpoint(client):
    r = client.post(
        "/api/capture/vcard",
        json={
            "contact": {
                "name": "Ann Lee",
                "emails": ["ann@example.com"],
                "phones": [{"type": "cell", "number": "+1 555 123 4567"}],
            }
        },
    )
    assert r.status_code == 200, r.text
    out = r.json()["outputs"][0]
    assert out["name"] == "Ann Lee.vcf"
    body = download(client, out).decode()
    assert "FN:Ann Lee" in body and "TEL;TYPE=CELL,VOICE:+1 555 123 4567" in body
    assert client.post("/api/capture/vcard", json={"contact": {}}).status_code == 400


def test_business_card_501_without_tesseract(client, monkeypatch):
    monkeypatch.setattr(pdfutil, "find_binary", lambda *a, **k: None)
    f = upload(client, _photo(), "card.png", "image/png")
    r = client.post("/api/capture/business-card", json={"file_id": f["file_id"]})
    assert r.status_code == 501
    assert "Tesseract" in r.json()["detail"]


def test_business_card_with_mocked_ocr(client, monkeypatch):
    class FakeTess:
        class Output:
            DICT = "dict"

        @staticmethod
        def image_to_string(img, lang="eng", config=""):
            assert lang == "eng"
            return SAMPLE_CARD

    monkeypatch.setattr(capture, "_tesseract_cmd", lambda: "tesseract")
    monkeypatch.setattr(capture, "_pytesseract", lambda cmd: FakeTess)
    f = upload(client, _photo(), "card.png", "image/png")
    r = client.post("/api/capture/business-card", json={"file_id": f["file_id"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["data"]["contact"]["name"] == "Jane A. Doe"
    assert body["outputs"][0]["name"].endswith(".vcf")
    assert "BEGIN:VCARD" in download(client, body["outputs"][0]).decode()


def test_finalize_with_mocked_ocr_adds_invisible_text(client, monkeypatch):
    class FakeTess:
        class Output:
            DICT = "dict"

        @staticmethod
        def get_languages(config=""):
            return ["eng", "osd"]

        @staticmethod
        def image_to_data(img, lang="eng", output_type=None):
            w, h = img.size
            return {
                "text": ["Hello", "", "Folio"],
                "conf": ["95", "-1", "90"],
                "left": [10, 0, w // 2],
                "top": [10, 0, h // 2],
                "width": [w // 4, 0, w // 4],
                "height": [h // 20, 0, h // 20],
            }

    monkeypatch.setattr(capture, "ocr_available", lambda: True)
    monkeypatch.setattr(capture, "_tesseract_cmd", lambda: "tesseract")
    monkeypatch.setattr(capture, "_pytesseract", lambda cmd: FakeTess)
    f = upload(client, _photo(), "photo.png", "image/png")
    res = _finalize(client, {"images": [f["file_id"]], "ocr": True, "page_size": "letter"})
    assert res["data"]["ocr"] is True and res["data"]["words"] == 2
    doc = pymupdf.open(stream=download(client, res["outputs"][0]), filetype="pdf")
    text = doc[0].get_text()
    assert "Hello" in text and "Folio" in text

    # unknown language -> 400 before queueing
    r = client.post("/api/capture/finalize", json={"images": [f["file_id"]], "ocr": True, "language": "xyz"})
    assert r.status_code == 400


def test_plan_metadata_registered():
    from app import plans

    assert plans.route_tool("POST", "/api/capture/finalize") == "camera-scan"
    assert plans.tool_tier("camera-scan") == "plus"
    assert plans.tool_tier("business-card") == "pro"
    assert "camera-scan-detect" in plans.NON_TASK_TOOLS


def test_image_too_large_is_413(client, monkeypatch):
    monkeypatch.setattr(capture.capture_settings, "capture_max_input_pixels", 1000)
    f = upload(client, _photo(), "photo.png", "image/png")
    r = client.post("/api/capture/detect", json={"file_id": f["file_id"]})
    assert r.status_code == 413
