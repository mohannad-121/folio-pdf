from __future__ import annotations

import io
import uuid

import pymupdf
import pytest

from .conftest import download, make_pdf, upload


@pytest.fixture(scope="module", autouse=True)
def _stamp_db(client, tmp_path_factory):
    """Custom stamps, categories and identities go to a throwaway SQLite database.

    The session's engine is put back untouched afterwards (no ``init_db()`` reconnect), so this
    module never opens a connection to whatever database ``backend/.env`` points at."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app import db, models

    path = tmp_path_factory.mktemp("stamps-db") / "stamps.db"
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    models.load_all()
    db.Base.metadata.create_all(engine)
    saved = (db._engine, db._Session)
    db._engine, db._Session = engine, sessionmaker(bind=engine, expire_on_commit=False)
    yield
    db._engine, db._Session = saved
    engine.dispose()


def _png(w: int = 120, h: int = 60, white_bg: bool = False) -> bytes:
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (w, h), (255, 255, 255, 255) if white_bg else (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rectangle([10, 10, w - 10, h - 10], fill=(200, 30, 30, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _open(client, out: dict) -> pymupdf.Document:
    return pymupdf.open("pdf", download(client, out))


def _cat(name: str) -> str:
    return f"{name} {uuid.uuid4().hex[:6]}"


# ---- library + preview ----------------------------------------------------------------------


def test_library_lists_builtins(client):
    r = client.get("/api/stamps/library")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["builtin_count"] >= 25
    names = [c["name"] for c in body["categories"]]
    assert names[:3] == ["Standard Business", "Dynamic", "Sign Here"]
    std = body["categories"][0]["stamps"]
    labels = {s["label"] for s in std}
    for label in ("Approved", "Not Approved", "Confidential", "Void", "Top Secret", "Paid", "Scanned"):
        assert label in labels
    assert all({"id", "category", "label", "style", "preview_url"} <= s.keys() for s in std)
    assert std[0]["style"]["shape"] in ("rounded-rect", "rect", "oval", "none")
    dyn = body["categories"][1]["stamps"]
    assert all(s["dynamic"] and "{name}" in s["style"]["sub_text"] for s in dyn)
    sign = body["categories"][2]["stamps"]
    assert {s["style"]["arrow"] for s in sign} == {"left", "right"}
    every = [s for c in body["categories"] if c["builtin"] for s in c["stamps"]]
    assert {s["style"]["shape"] for s in every} <= {"rounded-rect", "rect", "oval", "none"}


def test_preview_png_and_svg(client):
    r = client.get("/api/stamps/preview/dyn-approved", params={"name": "Ada Lovelace", "w": 300})
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"
    pix = pymupdf.Pixmap(r.content)
    assert pix.width == 300
    r = client.get("/api/stamps/preview/std-approved", params={"format": "svg"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
    assert b"<svg" in r.content


def test_preview_unknown_stamp(client):
    assert client.get("/api/stamps/preview/std-nope").status_code == 404
    assert client.get("/api/stamps/preview/std-approved", params={"w": 5}).status_code == 422


# ---- apply ----------------------------------------------------------------------------------


def test_apply_dynamic_as_annotation(client):
    up = upload(client, make_pdf(2))
    r = client.post(
        "/api/stamps/apply",
        json={
            "file_id": up["file_id"],
            "stamp_id": "dyn-approved",
            "pages": "all",
            "position": "top-right",
            "name": "Grace Hopper",
            "author": "Grace Hopper",
            "timezone": "UTC",
            "rotation_deg": 10,
            "opacity": 0.8,
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["annotations"] == 2 and data["burned"] == 0
    doc = _open(client, r.json()["outputs"][0])
    for page in doc:
        annots = list(page.annots())
        assert len(annots) == 1
        a = annots[0]
        assert a.type[1] == "Stamp"
        kind, ref = doc.xref_get_key(a.xref, "AP/N")
        assert kind == "xref"
        ap = int(ref.split()[0])
        assert doc.xref_get_key(ap, "Subtype")[1] == "/Form"
        # Opacity is inside the appearance (ExtGState), not doubled by an annotation /CA.
        assert doc.xref_get_key(a.xref, "CA")[0] == "null"
        gs = int(doc.xref_get_key(ap, "Resources/ExtGState/FolioGS")[1].split()[0])
        assert float(doc.xref_get_key(gs, "ca")[1]) == pytest.approx(0.8)
        assert doc.xref_get_key(a.xref, "Name")[1] == "/#DApproved"
        assert a.info["title"] == "Grace Hopper"
        assert "By Grace Hopper at" in a.info["content"]
        # The original text is untouched.
        assert "Hello Folio" in page.get_text()


def test_apply_burned_adds_image(client):
    up = upload(client, make_pdf(1))
    r = client.post(
        "/api/stamps/apply",
        json={"file_id": up["file_id"], "stamp_id": "std-confidential", "as_annotation": False, "position": "center"},
    )
    assert r.status_code == 200, r.text
    doc = _open(client, r.json()["outputs"][0])
    page = doc[0]
    assert len(page.get_images()) == 1
    assert not list(page.annots())
    # Something was drawn in the middle of the page.
    pix = page.get_pixmap(clip=pymupdf.Rect(250, 400, 350, 440), dpi=36)
    assert any(b != 255 for b in pix.samples)


def test_apply_many_stamps_vector_and_custom_position(client):
    up = upload(client, make_pdf(3))
    r = client.post(
        "/api/stamps/apply",
        json={
            "file_id": up["file_id"],
            "as_annotation": False,
            "render": "vector",
            "stamps": [
                {"stamp_id": "std-draft", "pages": "1-2", "position": "bottom-right", "width_pt": 120},
                {"stamp_id": "sh-sign-here-right", "pages": "3", "position": {"x": 100, "y": 500}},
                {"stamp_id": "std-void", "pages": "3", "position": "custom", "x": 50, "y": 50, "as_annotation": True},
            ],
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["applied"] == 4 and data["burned"] == 3 and data["annotations"] == 1
    placements = data["placements"]
    assert placements[0]["rect"][2] == pytest.approx(595 - 36, abs=0.1)
    assert placements[2]["rect"][:2] == [100, 500]
    doc = _open(client, r.json()["outputs"][0])
    assert len(doc[0].get_images()) == 0  # vector burn: no raster image
    assert "DRAFT" in doc[0].get_text()
    assert len(list(doc[2].annots())) == 1


def test_apply_rotated_page_burned(client):
    src = pymupdf.open("pdf", make_pdf(1))
    src[0].set_rotation(90)
    up = upload(client, src.tobytes())
    r = client.post(
        "/api/stamps/apply",
        json={"file_id": up["file_id"], "stamp_id": "std-final", "as_annotation": False, "position": "top-left"},
    )
    assert r.status_code == 200, r.text
    rect = r.json()["data"]["placements"][0]["rect"]
    assert rect[:2] == [36, 36]
    assert rect[2] > rect[3] - 36  # landscape display space: stamp is wider than tall


def test_apply_errors(client):
    up = upload(client, make_pdf(1))
    r = client.post("/api/stamps/apply", json={"file_id": up["file_id"], "stamp_id": "std-nope"})
    assert r.status_code == 404
    r = client.post("/api/stamps/apply", json={"file_id": up["file_id"], "stamp_id": "std-approved", "pages": "5-2"})
    assert r.status_code == 422
    r = client.post("/api/stamps/apply", json={"file_id": up["file_id"]})
    assert r.status_code == 422
    r = client.post(
        "/api/stamps/apply", json={"file_id": up["file_id"], "stamp_id": "std-approved", "position": "somewhere"}
    )
    assert r.status_code == 422
    r = client.post(
        "/api/stamps/apply",
        json={"file_id": up["file_id"], "stamp_id": "dyn-approved", "timezone": "Mars/Olympus"},
    )
    assert r.status_code == 422
    r = client.post(
        "/api/stamps/apply", json={"file_id": up["file_id"], "stamp_id": "std-approved", "position": "custom"}
    )
    assert r.status_code == 422


# ---- identity ----------------------------------------------------------------------------------


def test_identity_used_by_dynamic_stamps(client):
    r = client.post("/api/stamps/identity", json={"name": "Ada Lovelace", "title": "Analyst", "organization": "AE"})
    assert r.status_code == 200, r.text
    assert r.json()["saved"] is True
    got = client.get("/api/stamps/identity").json()
    assert got["name"] == "Ada Lovelace" and got["organization"] == "AE"
    up = upload(client, make_pdf(1))
    r = client.post(
        "/api/stamps/apply",
        json={
            "file_id": up["file_id"],
            "stamp_id": "dyn-reviewed",
            "sub_text": "By {name}, {title}\n{organization} {date}",
            "date_format": "%Y-%m-%d",
        },
    )
    assert r.status_code == 200, r.text
    doc = _open(client, r.json()["outputs"][0])
    page0 = doc[0]
    a = next(page0.annots())
    assert "By Ada Lovelace, Analyst" in a.info["content"]
    assert a.info["title"] == "Ada Lovelace"


# ---- custom stamps + categories ---------------------------------------------------------------


def test_custom_stamp_from_image_lists_and_applies(client):
    img = upload(client, _png(white_bg=True), name="logo.png", ctype="image/png")
    cat = _cat("Logos")
    r = client.post(
        "/api/stamps/custom",
        json={"name": "Red box", "category": cat, "image_file_id": img["file_id"], "remove_white_background": True},
    )
    assert r.status_code == 200, r.text
    stamp = r.json()["data"]["stamp"]
    assert stamp["id"].startswith("custom-") and stamp["category"] == cat
    assert (stamp["width_px"], stamp["height_px"]) == (101, 41)  # trimmed to the red box
    assert r.json()["outputs"][0]["content_type"] == "image/png"

    lib = client.get("/api/stamps/library").json()
    mine = next(c for c in lib["categories"] if c["name"] == cat)
    assert [s["id"] for s in mine["stamps"]] == [stamp["id"]]

    prev = client.get(f"/api/stamps/preview/{stamp['id']}", params={"w": 50})
    assert prev.status_code == 200 and pymupdf.Pixmap(prev.content).width == 50

    up = upload(client, make_pdf(1))
    for as_annot in (False, True):
        r = client.post(
            "/api/stamps/apply",
            json={"file_id": up["file_id"], "stamp_id": stamp["id"], "width_pt": 100, "as_annotation": as_annot},
        )
        assert r.status_code == 200, r.text
        doc = _open(client, r.json()["outputs"][0])
        if as_annot:
            page0 = doc[0]
            a = next(page0.annots())
            assert a.type[1] == "Stamp" and doc.xref_get_key(a.xref, "AP/N")[0] == "xref"
            assert a.rect.width == pytest.approx(100, abs=0.5) and a.rect.height == pytest.approx(
                100 * 41 / 101, abs=0.5
            )
        else:
            assert len(doc[0].get_images()) == 1

    # The generic form passes custom_stamp_id.
    r = client.post(
        "/api/stamps/apply", json={"file_id": up["file_id"], "stamp_id": "std-approved", "custom_stamp_id": stamp["id"]}
    )
    assert r.status_code == 200 and r.json()["data"]["placements"][0]["label"] == "Red box"


def test_custom_stamp_from_pdf_page(client):
    src = pymupdf.open()
    page = src.new_page(width=200, height=100)
    page.draw_circle((100, 50), 30, color=(0, 0, 1), fill=(0, 0, 1))
    pdf = upload(client, src.tobytes(), name="seal.pdf")
    r = client.post(
        "/api/stamps/custom",
        json={"name": "Seal", "category": _cat("Seals"), "pdf_file_id": pdf["file_id"], "page": 1, "dpi": 144},
    )
    assert r.status_code == 200, r.text
    st = r.json()["data"]["stamp"]
    assert st["source"] == "pdf"
    # Only the circle remains after trimming the transparent page background.
    assert 110 <= st["width_px"] <= 125 and 110 <= st["height_px"] <= 125
    png = download(client, r.json()["outputs"][0])
    pix = pymupdf.Pixmap(png)
    assert pix.alpha and pix.pixel(0, 0)[3] == 0  # transparent corner

    bad = client.post("/api/stamps/custom", json={"name": "x", "pdf_file_id": pdf["file_id"], "page": 9})
    assert bad.status_code == 422
    assert client.post("/api/stamps/custom", json={"name": "x"}).status_code == 400


def test_custom_stamp_rename_move_delete(client):
    img = upload(client, _png(), name="a.png", ctype="image/png")
    cat_a, cat_b = _cat("A"), _cat("B")
    sid = client.post("/api/stamps/custom", json={"name": "One", "category": cat_a, "file_id": img["file_id"]}).json()[
        "data"
    ]["stamp"]["id"]
    r = client.put(f"/api/stamps/custom/{sid}", json={"name": "Renamed", "category": cat_b})
    assert r.status_code == 200, r.text
    assert r.json()["stamp"]["label"] == "Renamed" and r.json()["stamp"]["category"] == cat_b
    assert client.delete(f"/api/stamps/custom/{sid}").status_code == 200
    assert client.delete(f"/api/stamps/custom/{sid}").status_code == 404
    assert client.get(f"/api/stamps/preview/{sid}").status_code == 404
    assert client.put("/api/stamps/custom/custom-nope", json={"name": "x"}).status_code == 404


def test_categories_crud(client):
    name = _cat("Projects")
    r = client.post("/api/stamps/categories", json={"action": "create", "name": name})
    assert r.status_code == 200, r.text
    assert any(c["name"] == name and not c["builtin"] for c in r.json()["categories"])
    assert client.post("/api/stamps/categories", json={"action": "create", "name": name}).status_code == 409
    assert client.post("/api/stamps/categories", json={"action": "create", "name": "Dynamic"}).status_code == 422

    renamed = name + " 2"
    r = client.post("/api/stamps/categories", json={"action": "rename", "name": name, "new_name": renamed})
    assert r.status_code == 200 and r.json()["category"]["name"] == renamed

    img = upload(client, _png(), name="b.png", ctype="image/png")
    for n in ("S1", "S2"):
        assert (
            client.post(
                "/api/stamps/custom", json={"name": n, "category": renamed, "image_file_id": img["file_id"]}
            ).status_code
            == 200
        )
    target = _cat("Archive")
    r = client.post(
        "/api/stamps/categories", json={"action": "delete", "name": renamed, "stamps": "move", "move_to": target}
    )
    assert r.status_code == 200, r.text
    assert r.json()["moved_stamps"] == 2
    cats = {c["name"]: c for c in client.get("/api/stamps/categories").json()["categories"]}
    assert renamed not in cats and cats[target]["count"] == 2

    r = client.post("/api/stamps/categories", json={"action": "delete", "name": target, "stamps": "delete"})
    assert r.status_code == 200 and r.json()["deleted_stamps"] == 2
    lib = client.get("/api/stamps/library").json()
    assert all(c["name"] != target for c in lib["categories"])
    assert client.post("/api/stamps/categories", json={"action": "delete", "name": target}).status_code == 404


# ---- list + flatten -------------------------------------------------------------------------------


def test_flatten_stamp_annotations(client):
    up = upload(client, make_pdf(2))
    r = client.post(
        "/api/stamps/apply",
        json={
            "file_id": up["file_id"],
            "stamps": [
                {"stamp_id": "std-approved", "pages": "1", "position": "top-left"},
                {"stamp_id": "std-void", "pages": "1", "position": "bottom-left", "opacity": 0.5},
                {"stamp_id": "std-draft", "pages": "2"},
            ],
        },
    )
    assert r.status_code == 200, r.text
    stamped = upload(client, download(client, r.json()["outputs"][0]), name="stamped.pdf")
    listing = client.get("/api/stamps/annotations", params={"file_id": stamped["file_id"]}).json()
    assert listing["count"] == 3 and all(s["has_appearance"] for s in listing["stamps"])
    first = next(s for s in listing["stamps"] if s["page"] == 1 and s["name"] == "Approved")

    # Flatten only one stamp.
    r = client.post("/api/stamps/flatten", json={"file_id": stamped["file_id"], "xrefs": str(first["xref"])})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["flattened"] == 1
    doc = _open(client, r.json()["outputs"][0])
    assert len(list(doc[0].annots())) == 1 and len(list(doc[1].annots())) == 1
    assert "APPROVED" in doc[0].get_text()

    # Flatten everything.
    r = client.post("/api/stamps/flatten", json={"file_id": stamped["file_id"]})
    assert r.status_code == 200 and r.json()["data"]["flattened"] == 3
    doc = _open(client, r.json()["outputs"][0])
    assert all(not list(p.annots()) for p in doc)
    assert "VOID" in doc[0].get_text() and "DRAFT" in doc[1].get_text()
    assert "Hello Folio page 1" in doc[0].get_text()


def test_flatten_without_stamps_fails(client):
    up = upload(client, make_pdf(1))
    r = client.post("/api/stamps/flatten", json={"file_id": up["file_id"]})
    assert r.status_code == 422
    r = client.post("/api/stamps/flatten", json={"file_id": up["file_id"], "xrefs": "abc"})
    assert r.status_code == 422


# ---- review fixes: unicode text, opacity, output xrefs, encryption, storage -----------------------


@pytest.mark.parametrize(
    "name",
    ["Иван Петров", "Ελένη Παπαδοπούλου", "李小龙", "Zoë Łukasz Ğüneş", "محمد أحمد"],
)
def test_dynamic_stamp_unicode_names(client, name):
    import unicodedata

    up = upload(client, make_pdf(1))
    r = client.post(
        "/api/stamps/apply",
        json={
            "file_id": up["file_id"],
            "stamp_id": "dyn-approved",
            "name": name,
            "as_annotation": False,
            "render": "vector",
        },
    )
    assert r.status_code == 200, r.text
    doc = _open(client, r.json()["outputs"][0])
    text = unicodedata.normalize("NFKC", doc[0].get_text())
    assert "·" not in text
    for word in name.split():
        assert word in text, (word, text)
    # The stamp page grew to fit the name: preview renders too.
    prev = client.get("/api/stamps/preview/dyn-approved", params={"name": name, "w": 200})
    assert prev.status_code == 200 and pymupdf.Pixmap(prev.content).width == 200


def _stamp_mean(client, opacity: float, as_annotation: bool) -> float:
    src = pymupdf.open()
    src.new_page(width=400, height=600)
    up = upload(client, src.tobytes())
    body = {
        "file_id": up["file_id"],
        "stamp_id": "sh-sign-here-right",
        "position": "top-left",
        "width_pt": 150,
        "opacity": opacity,
        "as_annotation": as_annotation,
    }
    r = client.post("/api/stamps/apply", json=body)
    assert r.status_code == 200, r.text
    x0, y0, x1, y1 = r.json()["data"]["placements"][0]["rect"]
    doc = _open(client, r.json()["outputs"][0])
    pix = doc[0].get_pixmap(clip=pymupdf.Rect(x0, y0, x1, y1), dpi=72)
    samples = pix.samples
    return sum(samples) / len(samples)


def test_annotation_opacity_is_rendered(client):
    full = _stamp_mean(client, 1.0, True)
    faded = _stamp_mean(client, 0.6, True)
    burned = _stamp_mean(client, 0.6, False)
    assert faded > full + 20  # lighter on a white page
    assert faded == pytest.approx(burned, abs=6)


def test_placement_xrefs_match_output_and_flatten(client):
    up = upload(client, make_pdf(4))
    r = client.post(
        "/api/stamps/apply",
        json={"file_id": up["file_id"], "stamp_id": "sh-sign-here-right", "pages": "all", "opacity": 0.6},
    )
    assert r.status_code == 200, r.text
    placements = r.json()["data"]["placements"]
    out = r.json()["outputs"][0]
    doc = _open(client, out)
    actual = sorted(a.xref for p in doc for a in p.annots(types=[pymupdf.PDF_ANNOT_STAMP]))
    assert sorted(p["xref"] for p in placements) == actual
    assert all(p["nm"].startswith("folio-stamp-") for p in placements)

    r = client.post("/api/stamps/flatten", json={"file_id": out["file_id"], "xrefs": [placements[0]["xref"]]})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["flattened"] == 1 and r.json()["data"]["pages"] == [1]
    r = client.post("/api/stamps/flatten", json={"file_id": out["file_id"], "names": [placements[3]["nm"]]})
    assert r.status_code == 200 and r.json()["data"]["pages"] == [4]
    flat = _open(client, r.json()["outputs"][0])
    assert not list(flat[3].annots()) and len(list(flat[0].annots())) == 1


def test_encrypted_input_stays_encrypted(client):
    src = pymupdf.open("pdf", make_pdf(1))
    data = src.tobytes(
        encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="pw", permissions=pymupdf.PDF_PERM_PRINT
    )
    up = upload(client, data, name="secret.pdf")
    assert client.post("/api/stamps/apply", json={"file_id": up["file_id"], "stamp_id": "std-void"}).status_code == 401
    r = client.post("/api/stamps/apply", json={"file_id": up["file_id"], "stamp_id": "std-void", "password": "pw"})
    assert r.status_code == 200, r.text
    assert any("encrypted" in w for w in r.json()["warnings"])
    out = r.json()["outputs"][0]
    doc = _open(client, out)
    assert doc.needs_pass and doc.authenticate("pw")
    assert r.json()["data"]["placements"][0]["xref"] == next(doc[0].annots()).xref

    # Listing needs the password in a POST body, never in the URL.
    assert client.get("/api/stamps/annotations", params={"file_id": out["file_id"]}).status_code == 401
    r = client.post("/api/stamps/annotations", json={"file_id": out["file_id"], "password": "pw"})
    assert r.status_code == 200 and r.json()["count"] == 1

    r = client.post("/api/stamps/flatten", json={"file_id": out["file_id"], "password": "pw"})
    assert r.status_code == 200, r.text
    flat = _open(client, r.json()["outputs"][0])
    assert flat.needs_pass and flat.authenticate("pw") and "VOID" in flat[0].get_text()


def test_custom_stamp_by_name(client):
    img = upload(client, _png(), name="n.png", ctype="image/png")
    name = f"Seal {uuid.uuid4().hex[:6]}"
    r = client.post("/api/stamps/custom", json={"name": name, "image_file_id": img["file_id"]})
    assert r.status_code == 200, r.text
    up = upload(client, make_pdf(1))
    r = client.post("/api/stamps/apply", json={"file_id": up["file_id"], "custom_stamp_id": name.upper()})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["placements"][0]["label"] == name
    r = client.post("/api/stamps/apply", json={"file_id": up["file_id"], "stamp_id": "No such stamp"})
    assert r.status_code == 404


def test_custom_stamp_files_survive_store_sweep(client):
    import os

    from app.storage import store
    from app.tools.stamps import stamps_root

    root = stamps_root()
    assert root.parent != store.root
    os.utime(root, (1, 1))
    store.sweep(10**9)
    assert root.exists()
