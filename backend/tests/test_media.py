from __future__ import annotations

import io
import struct
import wave

import pikepdf
import pymupdf
import pytest

from app.tools import media as media_mod

from .conftest import download, make_pdf, upload


def _wav(frames: int = 800) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"".join(struct.pack("<h", (i * 97) % 3000 - 1500) for i in range(frames)))
    return buf.getvalue()


def _mp4() -> bytes:
    """A minimal ISO-BMFF file: ftyp box + empty mdat (enough for the magic check)."""
    ftyp = b"ftypisom" + struct.pack(">I", 0x200) + b"isomiso2avc1mp41"
    mdat = b"mdat" + b"\x00" * 32
    return struct.pack(">I", len(ftyp) + 4) + ftyp + struct.pack(">I", len(mdat) + 4) + mdat


def _png(color=(200, 40, 40), size=(160, 90)) -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, *size), 0)
    pix.set_rect(pix.irect, color)
    return pix.tobytes("png")


def _pike(data: bytes, password: str = "") -> pikepdf.Pdf:
    return pikepdf.open(io.BytesIO(data), password=password)


def _annots(pdf: pikepdf.Pdf, page: int, subtype: str) -> list:
    annots = pdf.pages[page - 1].obj.get("/Annots") or []
    return [a for a in annots if a.get("/Subtype") == pikepdf.Name(subtype)]


def _embed(client, pdf_bytes: bytes | None = None, media: bytes | None = None, name: str = "tone.wav", **opts):
    f = upload(client, pdf_bytes or make_pdf(2), "doc.pdf")
    m = upload(client, media if media is not None else _wav(), name, "application/octet-stream")
    body = {"file_id": f["file_id"], "media_file_id": m["file_id"], **opts}
    return client.post("/api/media/embed", json=body), m


def test_embed_audio_builds_richmedia(client):
    wav = _wav()
    r, _m = _embed(client, media=wav, page=1, rect=[100, 120, 400, 220], title="Intro tone")
    assert r.status_code == 200, r.text
    res = r.json()
    data = res["data"]
    assert data["kind"] == "audio" and data["mime"] == "audio/wav" and data["poster"] == "placeholder"
    assert "pdf.js" in data["viewer_note"]
    row = data["media"][0]
    assert row["type"] == "RichMedia" and row["source"] == "embedded" and row["size"] == len(wav)
    assert row["rect"] == [100.0, 120.0, 400.0, 220.0]
    assert row["activation"] == "click" and row["deactivation"] == "page-close"
    assert row["controls"] is True and row["autoplay"] is False and row["volume"] == 100

    out = download(client, res["outputs"][0])
    with _pike(out) as pdf:
        assert pdf.Root.Extensions.ADBE.ExtensionLevel == 3
        (annot,) = _annots(pdf, 1, "/RichMedia")
        content = annot.RichMediaContent
        names = list(content.Assets.Names)
        assert str(names[0]) == "tone.wav"
        spec = names[1]
        assert spec.EF.F.read_bytes() == wav
        assert spec.EF.F.Subtype == pikepdf.Name("/audio/wav")
        cfg = content.Configurations[0]
        inst = cfg.Instances[0]
        assert cfg.Subtype == pikepdf.Name.Sound and inst.Subtype == pikepdf.Name.Sound
        assert inst.Asset.objgen == spec.objgen
        assert "source=tone.wav" in str(inst.Params.FlashVars)
        assert isinstance(content.Views, pikepdf.Array)
        st = annot.RichMediaSettings
        assert st.Activation.Condition == pikepdf.Name.XA
        assert st.Deactivation.Condition == pikepdf.Name.PC
        assert st.Activation.Presentation.Style == pikepdf.Name.Embedded
        form = annot.AP.N
        assert form.Subtype == pikepdf.Name.Form
        img = form.Resources.XObject.Im0
        assert img.Subtype == pikepdf.Name.Image and int(img.Width) >= 320
        assert not _annots(pdf, 1, "/Screen")  # fallback is off by default

    # the poster is drawn where the annotation is
    doc = pymupdf.open(stream=out, filetype="pdf")
    pix = doc[0].get_pixmap(clip=pymupdf.Rect(110, 130, 390, 210))
    assert pix.pixel(5, 5)[0] < 80  # dark poster background, not white paper


def test_embed_video_with_image_poster_window_and_fallback(client):
    mp4 = _mp4()
    img = upload(client, _png(), "poster.png", "image/png")
    r, _m = _embed(
        client, media=mp4, name="clip.mp4", page=2, rect="50, 60, 370, 240",
        poster={"image_file_id": img["file_id"]}, activation="page-visible", deactivation="page-invisible",
        autoplay=True, loop=True, volume=35, floating_window=True, window_width=800, window_height=450,
        fallback=True, title="Product demo",
    )
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["kind"] == "video" and data["poster"] == "image" and data["poster_size"] == [160, 90]
    rich, screen = data["media"]
    assert rich["type"] == "RichMedia" and screen["type"] == "Screen"
    assert rich["presentation"] == "floating window" and rich["window"] == [800.0, 450.0]
    assert rich["autoplay"] is True and rich["loop"] is True and rich["volume"] == 35
    assert rich["activation"] == "page-visible" and rich["deactivation"] == "page-invisible"
    assert screen["fallback_for"] == rich["nm"] and screen["activation"] == "page-visible"
    assert screen["deactivation"] == "page-invisible" and screen["loop"] is True and screen["volume"] == 35

    with _pike(download(client, r.json()["outputs"][0])) as pdf:
        (annot,) = _annots(pdf, 2, "/RichMedia")
        (scr,) = _annots(pdf, 2, "/Screen")
        spec = annot.RichMediaContent.Assets.Names[1]
        assert spec.EF.F.Subtype == pikepdf.Name("/video/mp4")
        assert annot.RichMediaContent.Configurations[0].Subtype == pikepdf.Name.Video
        win = annot.RichMediaSettings.Activation.Presentation
        assert win.Style == pikepdf.Name.Windowed and float(win.Window.Width.Default) == 800
        play = scr.AA.PV
        assert play.S == pikepdf.Name.Rendition and int(play.OP) == 0 and play.AN.objgen == scr.objgen
        clip = play.R.C
        assert clip.S == pikepdf.Name.MCD and str(clip.CT) == "video/mp4" and clip.D.objgen == spec.objgen
        assert int(play.R.SP.BE.W) == 0  # floating window
        assert int(scr.AA.PI.OP) == 1  # stop when invisible
        assert "/A" not in scr
        assert scr.AP.N.objgen == annot.AP.N.objgen


def test_embed_validation(client):
    # header does not match any known container
    r, _ = _embed(client, media=b"\x00" * 64, name="clip.mp4")
    assert r.status_code == 400 and "allow_unverified" in r.json()["detail"]
    r, _ = _embed(client, media=b"\x00" * 64, name="clip.mp4", allow_unverified=True)
    assert r.status_code == 200 and any("unverified" in w for w in r.json()["warnings"])
    # wrong extension for the contents
    r, _ = _embed(client, media=_wav(), name="clip.mp4")
    assert r.status_code == 400 and "wav" in r.json()["detail"]
    # unsupported type
    r, _ = _embed(client, media=b"RIFF0000AVI LIST", name="clip.avi")
    assert r.status_code == 400 and "unsupported" in r.json()["detail"]
    # audio cannot be forced into video
    r, _ = _embed(client, kind="video")
    assert r.status_code == 400
    # bad geometry
    r, _ = _embed(client, rect=[900, 900, 1000, 1000])
    assert r.status_code == 422
    r, _ = _embed(client, rect="1,2,3")
    assert r.status_code == 422
    r, _ = _embed(client, page=9)
    assert r.status_code == 404
    # empty media file
    r, _ = _embed(client, media=b"", name="x.wav")
    assert r.status_code == 400


def test_embed_default_rect_is_centred(client):
    r, _ = _embed(client, media=_mp4(), name="clip.mp4", poster="none")
    assert r.status_code == 200, r.text
    row = r.json()["data"]["media"][0]
    x0, y0, x1, y1 = row["rect"]
    assert abs((x0 + x1) / 2 - 297.5) < 0.5 and abs((y0 + y1) / 2 - 421) < 0.5
    assert abs((x1 - x0) / (y1 - y0) - 16 / 9) < 0.01
    assert r.json()["data"]["poster"] == "none"


def test_link_media_from_url(client):
    f = upload(client, make_pdf(1), "doc.pdf")
    r = client.post(
        "/api/media/link",
        json={"file_id": f["file_id"], "url": "https://cdn.example.com/media/talk.mp3", "fallback": True},
    )
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["kind"] == "audio" and data["mime"] == "audio/mpeg"
    rich, screen = data["media"]
    assert rich["source"] == "url" and rich["url"] == "https://cdn.example.com/media/talk.mp3"
    assert screen["source"] == "url"
    out = download(client, r.json()["outputs"][0])
    with _pike(out) as pdf:
        (annot,) = _annots(pdf, 1, "/RichMedia")
        spec = annot.RichMediaContent.Assets.Names[1]
        assert spec.FS == pikepdf.Name.URL and str(spec.F) == "https://cdn.example.com/media/talk.mp3"
        assert "/EF" not in spec
        (scr,) = _annots(pdf, 1, "/Screen")
        assert scr.A.R.C.D.FS == pikepdf.Name.URL
    # linked media cannot be extracted
    linked = upload(client, out, "linked.pdf")
    r = client.post("/api/media/extract", json={"file_id": linked["file_id"], "xref": rich["xref"]})
    assert r.status_code == 422 and "talk.mp3" in r.json()["detail"]

    bad = client.post("/api/media/link", json={"file_id": f["file_id"], "url": "javascript:alert(1)"})
    assert bad.status_code == 422


def test_list_and_extract_identical_bytes(client):
    wav = _wav(1200)
    r, _ = _embed(client, media=wav, fallback=True)
    out = r.json()["outputs"][0]
    lst = client.get(f"/api/media/{out['file_id']}")
    assert lst.status_code == 200
    data = lst.json()["data"]
    assert data["count"] == 2 and data["by_type"] == {"RichMedia": 1, "Screen": 1} and data["viewer_note"]
    rich = data["media"][0]
    assert client.post("/api/media/list", json={"file_id": out["file_id"]}).json()["data"]["count"] == 2

    ex = client.post("/api/media/extract", json={"file_id": out["file_id"], "xref": rich["xref"]})
    assert ex.status_code == 200, ex.text
    o = ex.json()["outputs"][0]
    assert o["name"] == "tone.wav" and o["content_type"] == "audio/wav"
    assert download(client, o) == wav
    # the fallback Screen annotation points at the same file
    ex2 = client.post("/api/media/extract", json={"file_id": out["file_id"], "xref": str(data["media"][1]["xref"])})
    assert download(client, ex2.json()["outputs"][0]) == wav

    assert client.post("/api/media/extract", json={"file_id": out["file_id"], "xref": 99999}).status_code == 404
    assert client.post("/api/media/extract", json={"file_id": out["file_id"], "xref": 1}).status_code == 422
    assert client.post(
        "/api/media/extract", json={"file_id": out["file_id"], "xref": rich["xref"], "asset": "nope.wav"}
    ).status_code == 404
    assert client.get("/api/media/0123456789abcdef0123456789abcdef").status_code == 404


def test_remove_cleans_assets(client):
    r, _ = _embed(client, fallback=True)
    out = r.json()["outputs"][0]
    rich = r.json()["data"]["media"][0]
    rm = client.post("/api/media/remove", json={"file_id": out["file_id"], "xrefs": str(rich["xref"])})
    assert rm.status_code == 200, rm.text
    data = rm.json()["data"]
    assert data["removed"] == 2 and data["assets_deleted"] == 1 and data["remaining"] == 0
    cleaned = download(client, rm.json()["outputs"][0])
    with _pike(cleaned) as pdf:
        assert "/Annots" not in pdf.pages[0].obj
        streams = [o for o in pdf.objects if isinstance(o, pikepdf.Stream)]
        assert not [o for o in streams if o.get("/Type") == pikepdf.Name.EmbeddedFile]
    assert pymupdf.open(stream=cleaned, filetype="pdf")[0].get_text().startswith("Hello Folio page 1")

    # errors
    assert client.post("/api/media/remove", json={"file_id": out["file_id"]}).status_code == 422
    assert client.post("/api/media/remove", json={"file_id": out["file_id"], "xrefs": [424242]}).status_code == 404
    assert client.post("/api/media/remove", json={"file_id": out["file_id"], "xrefs": "abc"}).status_code == 422


def test_remove_keeps_shared_asset_and_remove_all(client):
    r, _ = _embed(client, fallback=True)
    out = r.json()["outputs"][0]
    screen = r.json()["data"]["media"][1]
    # removing only the Screen fallback keeps the RichMedia (and so the file)
    rm = client.post(
        "/api/media/remove", json={"file_id": out["file_id"], "xrefs": [screen["xref"]], "include_fallback": False}
    )
    data = rm.json()["data"]
    assert data["removed"] == 1 and data["assets_kept"] == 1 and data["remaining"] == 1
    assert rm.json()["warnings"]
    all_ = client.post("/api/media/remove", json={"file_id": out["file_id"], "remove_all": True})
    assert all_.json()["data"]["removed"] == 2 and all_.json()["data"]["remaining"] == 0


def test_settings_update(client):
    r, _ = _embed(client, fallback=True)
    out = r.json()["outputs"][0]
    rich = r.json()["data"]["media"][0]
    s = client.post(
        "/api/media/settings",
        json={"file_id": out["file_id"], "xref": rich["xref"], "activation": "page-open", "loop": "on",
              "volume": 40, "controls": False, "autoplay": True, "title": "Renamed"},
    )
    assert s.status_code == 200, s.text
    res = s.json()
    assert set(res["data"]["changed"]) == {"activation", "loop", "volume", "controls", "autoplay", "title"}
    new_rich, new_screen = res["data"]["media"]
    assert new_rich["activation"] == "page-open" and new_rich["loop"] is True and new_rich["volume"] == 40
    assert new_rich["controls"] is False and new_rich["autoplay"] is True and new_rich["title"] == "Renamed"
    assert new_rich["deactivation"] == "page-close"  # untouched
    assert new_screen["activation"] == "page-open" and new_screen["volume"] == 40 and new_screen["title"] == "Renamed"
    with _pike(download(client, res["outputs"][0])) as pdf:
        (annot,) = _annots(pdf, 1, "/RichMedia")
        assert annot.RichMediaSettings.Activation.Condition == pikepdf.Name.PO
        assert annot.RichMediaSettings.Activation.Presentation.Toolbar is False
        (scr,) = _annots(pdf, 1, "/Screen")
        assert "/PO" in scr.AA and "/A" not in scr

    assert client.post("/api/media/settings", json={"file_id": out["file_id"], "xref": rich["xref"]}).status_code == 422
    bad = client.post("/api/media/settings", json={"file_id": out["file_id"], "xref": rich["xref"], "volume": 400})
    assert bad.status_code == 422


def test_poster_update(client):
    r, _ = _embed(client, media=_mp4(), name="clip.mp4", rect=[100, 100, 420, 280])
    out = r.json()["outputs"][0]
    rich = r.json()["data"]["media"][0]
    img = upload(client, _png((20, 200, 40), (64, 36)), "green.png", "image/png")
    target = {"file_id": out["file_id"], "xref": rich["xref"]}
    p = client.post("/api/media/poster", json={**target, "image_file_id": img["file_id"]})
    assert p.status_code == 200, p.text
    assert p.json()["data"]["poster"] == "image" and p.json()["data"]["poster_size"] == [64, 36]
    data = download(client, p.json()["outputs"][0])
    with _pike(data) as pdf:
        (annot,) = _annots(pdf, 1, "/RichMedia")
        assert int(annot.AP.N.Resources.XObject.Im0.Width) == 64
    pix = pymupdf.open(stream=data, filetype="pdf")[0].get_pixmap(clip=pymupdf.Rect(250, 180, 270, 200))
    rr, gg, _bb = pix.pixel(10, 10)
    assert gg > 150 and rr < 80

    ph = client.post("/api/media/poster", json={**target, "poster": "auto-placeholder"})
    assert ph.status_code == 200 and ph.json()["data"]["poster"] == "placeholder"

    fr = client.post("/api/media/poster", json={**target, "poster": "frame"})
    assert fr.status_code == 200
    if not media_mod.ffmpeg_bin():
        assert fr.json()["data"]["poster"] == "placeholder"
        assert any("ffmpeg" in w for w in fr.json()["warnings"])

    assert client.post("/api/media/poster", json=target).status_code == 422
    txt = upload(client, b"not an image", "x.png", "image/png")
    bad = client.post("/api/media/poster", json={**target, "image_file_id": txt["file_id"]})
    assert bad.status_code == 400


def test_placeholder_poster_png():
    img = media_mod.placeholder_poster(320, 180, "video", "A very long title " * 20)
    assert img.size == (640, 360)
    png = media_mod.png_bytes(img)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    cx, cy = img.size[0] // 2, img.size[1] // 2
    assert img.getpixel((cx - 40, cy))[0] > 200  # white play button
    audio = media_mod.placeholder_poster(300, 75, "audio", None)
    assert audio.size[0] / audio.size[1] == pytest.approx(4, rel=0.02)


def _legacy_pdf() -> bytes:
    """A PDF with a PDF 1.2 Sound annotation (16-bit signed big-endian) and a Movie annotation."""
    pdf = pikepdf.open(io.BytesIO(make_pdf(1)))
    samples = struct.pack(">4h", 0, 1000, -1000, 32767)
    sound = pdf.make_stream(samples, R=8000, C=1, B=16, E=pikepdf.Name.Signed, Type=pikepdf.Name.Sound)
    page = pdf.pages[0].obj
    snd = pdf.make_indirect(pikepdf.Dictionary(
        Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Sound, Rect=[50, 50, 70, 70], Sound=sound,
        Contents=pikepdf.String("Beep"),
    ))
    movie = pdf.make_indirect(pikepdf.Dictionary(
        Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Movie, Rect=[100, 100, 300, 250],
        Movie=pikepdf.Dictionary(F=pikepdf.String("external.mov")), T=pikepdf.String("Old movie"),
        A=pikepdf.Dictionary(ShowControls=False, Mode=pikepdf.Name.Once),
    ))
    page.Annots = pikepdf.Array([snd, movie])
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def test_legacy_sound_and_movie(client):
    f = upload(client, _legacy_pdf(), "legacy.pdf")
    data = client.get(f"/api/media/{f['file_id']}").json()["data"]
    assert data["by_type"] == {"Sound": 1, "Movie": 1}
    snd = next(m for m in data["media"] if m["type"] == "Sound")
    mov = next(m for m in data["media"] if m["type"] == "Movie")
    assert snd["kind"] == "audio" and snd["size"] == 8 and snd["sample_rate"] == 8000
    assert mov["source"] == "external" and mov["asset"] == "external.mov" and mov["controls"] is False

    ex = client.post("/api/media/extract", json={"file_id": f["file_id"], "xref": snd["xref"]})
    assert ex.status_code == 200, ex.text
    wav_bytes = download(client, ex.json()["outputs"][0])
    with wave.open(io.BytesIO(wav_bytes)) as w:
        assert w.getframerate() == 8000 and w.getsampwidth() == 2
        assert struct.unpack("<4h", w.readframes(4)) == (0, 1000, -1000, 32767)
    assert client.post("/api/media/extract", json={"file_id": f["file_id"], "xref": mov["xref"]}).status_code == 422

    body = {"file_id": f["file_id"], "xref": mov["xref"], "loop": True, "volume": 50}
    s = client.post("/api/media/settings", json=body)
    assert s.status_code == 200, s.text
    m2 = s.json()["data"]["media"]
    assert any(m["type"] == "Movie" and m["loop"] is True and m["volume"] == 50 for m in m2)
    assert client.post(
        "/api/media/settings", json={"file_id": f["file_id"], "xref": snd["xref"], "loop": True}
    ).status_code == 422

    rm = client.post("/api/media/remove", json={"file_id": f["file_id"], "remove_all": True})
    assert rm.json()["data"]["removed"] == 2


def test_encrypted_pdf_needs_password(client):
    doc = pymupdf.open(stream=make_pdf(1), filetype="pdf")
    enc = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="owner")
    f = upload(client, enc, "locked.pdf")
    m = upload(client, _wav(), "tone.wav", "audio/wav")
    body = {"file_id": f["file_id"], "media_file_id": m["file_id"]}
    assert client.post("/api/media/embed", json=body).status_code == 401
    r = client.post("/api/media/embed", json={**body, "password": "pw"})
    assert r.status_code == 200, r.text
    out = download(client, r.json()["outputs"][0])
    with _pike(out, "pw") as pdf:
        assert pdf.is_encrypted and _annots(pdf, 1, "/RichMedia")


@pytest.mark.skipif(media_mod.ffmpeg_bin() is None, reason="ffmpeg not installed")
def test_poster_frame_with_ffmpeg(client, tmp_path):
    import subprocess

    video = tmp_path / "red.mp4"
    subprocess.run(
        [media_mod.ffmpeg_bin(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:s=160x90:d=2",
         "-pix_fmt", "yuv420p", str(video)],
        check=True,
    )
    r, _ = _embed(client, media=video.read_bytes(), name="red.mp4", poster="frame", poster_time_s=1)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["poster"] == "frame"


def _acrobat_style_pdf(mp4: bytes) -> bytes:
    """RichMedia as Acrobat writes it: a /Video configuration whose /Flash instance plays
    VideoPlayer.swf, with the MP4 as a second asset found through FlashVars ``source``."""
    pdf = pikepdf.open(io.BytesIO(make_pdf(1)))

    def spec(name: str, data: bytes, mime: str):
        st = pdf.make_stream(data)
        st.Type = pikepdf.Name.EmbeddedFile
        st.Subtype = pikepdf.Name("/" + mime)
        return pdf.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.Filespec, F=pikepdf.String(name), UF=pikepdf.String(name), EF=pikepdf.Dictionary(F=st),
        ))

    swf = spec("VideoPlayer.swf", b"FWS", "application/x-shockwave-flash")
    skin = spec("SkinOverAllNoFullNoCaption.swf", b"FWS", "application/x-shockwave-flash")
    vid = spec("v.mp4", mp4, "video/mp4")
    inst = pikepdf.Dictionary(
        Type=pikepdf.Name.RichMediaInstance, Subtype=pikepdf.Name.Flash, Asset=swf,
        Params=pikepdf.Dictionary(
            Type=pikepdf.Name.RichMediaParams,
            FlashVars=pikepdf.String("source=v.mp4&skin=SkinOverAllNoFullNoCaption.swf&autoPlay=true"),
        ),
    )
    cfg = pdf.make_indirect(pikepdf.Dictionary(
        Type=pikepdf.Name.RichMediaConfiguration, Subtype=pikepdf.Name.Video, Instances=pikepdf.Array([inst]),
    ))
    names = pikepdf.Array([pikepdf.String("SkinOverAllNoFullNoCaption.swf"), skin,
                           pikepdf.String("VideoPlayer.swf"), swf, pikepdf.String("v.mp4"), vid])
    annot = pdf.make_indirect(pikepdf.Dictionary(
        Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.RichMedia, Rect=[100, 400, 420, 580], F=4,
        RichMediaContent=pikepdf.Dictionary(
            Type=pikepdf.Name.RichMediaContent,
            Assets=pikepdf.Dictionary(Kids=pikepdf.Array([pdf.make_indirect(pikepdf.Dictionary(
                Names=names, Limits=pikepdf.Array([pikepdf.String("SkinOverAllNoFullNoCaption.swf"),
                                                   pikepdf.String("v.mp4")]),
            ))])),
            Configurations=pikepdf.Array([cfg]),
        ),
    ))
    pdf.pages[0].obj.Annots = pikepdf.Array([annot])
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def test_acrobat_flash_player_richmedia_resolves_video(client):
    mp4 = _mp4()
    f = upload(client, _acrobat_style_pdf(mp4), "acro.pdf")
    r = client.get(f"/api/media/{f['file_id']}")
    assert r.status_code == 200, r.text
    (row,) = r.json()["data"]["media"]
    assert row["kind"] == "video" and row["asset"] == "v.mp4" and row["mime"] == "video/mp4"
    assert row["size"] == len(mp4) and row["assets"] == 3 and row["autoplay"] is True
    r = client.post("/api/media/extract", json={"file_id": f["file_id"], "xref": row["xref"]})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["data"]["asset"] == "v.mp4" and "viewer_note" in res["data"]
    assert download(client, res["outputs"][0]) == mp4
    # the player itself can still be pulled out by name
    body = {"file_id": f["file_id"], "xref": row["xref"], "asset": "VideoPlayer.swf"}
    r = client.post("/api/media/extract", json=body)
    assert r.status_code == 200 and download(client, r.json()["outputs"][0]) == b"FWS"


def test_fallback_screen_has_page_open_trigger(client):
    r, _ = _embed(client, fallback=True)
    assert r.status_code == 200, r.text
    out = download(client, r.json()["outputs"][0])
    with _pike(out) as pdf:
        (screen,) = _annots(pdf, 1, "/Screen")
        assert screen.AA.PO.S == pikepdf.Name.Rendition and int(screen.AA.PO.OP) == 1  # present, disabled
        assert int(screen.A.OP) == 0  # click plays
    r, _ = _embed(client, fallback=True, activation="page-open")
    out = download(client, r.json()["outputs"][0])
    with _pike(out) as pdf:
        (screen,) = _annots(pdf, 1, "/Screen")
        assert int(screen.AA.PO.OP) == 0 and "/R" in screen.AA.PO
    rows = r.json()["data"]["media"]
    assert {x["activation"] for x in rows} == {"page-open"}


def test_rect_is_clipped_to_page(client):
    r, _ = _embed(client, rect=[500, 700, 900, 1200])
    assert r.status_code == 200, r.text
    res = r.json()
    assert any("clipped" in w for w in res["warnings"])
    assert res["data"]["media"][0]["rect"] == [500.0, 700.0, 595.0, 842.0]
    r, _ = _embed(client, rect=[0, 0, 1e12, 1e12])
    assert r.status_code == 200 and r.json()["data"]["media"][0]["rect"] == [0.0, 0.0, 595.0, 842.0]
    r, _ = _embed(client, rect=[590, 100, 900, 300])
    assert r.status_code == 422


def test_remove_reports_viewer_note_and_get_route_is_gated(client):
    from app import plans

    assert plans.ROUTE_TOOLS.get(("GET", "/api/media/{file_id}")) == "list-media"
    r, _ = _embed(client)
    out = r.json()["outputs"][0]
    r = client.post("/api/media/remove", json={"file_id": out["file_id"], "remove_all": True})
    assert r.status_code == 200 and "viewer_note" in r.json()["data"]


def test_ffmpeg_timeout_falls_back_to_placeholder(client, monkeypatch):
    from fastapi import HTTPException

    def boom(*_a, **_k):
        raise HTTPException(status_code=504, detail="ffmpeg timed out")

    monkeypatch.setattr(media_mod, "ffmpeg_bin", lambda: "ffmpeg")
    monkeypatch.setattr(media_mod, "run", boom)
    r, _ = _embed(client, media=_mp4(), name="clip.mp4", poster="frame")
    assert r.status_code == 200, r.text
    assert r.json()["data"]["poster"] == "placeholder"


# ---- viewer playback: stream endpoint, trim, chapters, skin ---------------------------------------


def test_stream_endpoint_with_range(client):
    wav = _wav(4000)
    r, _m = _embed(client, media=wav, page=1, fallback=True)
    assert r.status_code == 200, r.text
    out = r.json()["outputs"][0]
    rows = client.get(f"/api/media/{out['file_id']}/playback").json()["data"]["media"]
    assert len(rows) == 1 and rows[0]["streamable"] is True  # the Screen fallback is not listed twice
    xref = rows[0]["xref"]
    url = f"/api/media/{out['file_id']}/stream/{xref}"
    full = client.get(url)
    assert full.status_code == 200 and full.content == wav
    assert full.headers["content-type"].startswith("audio/wav")
    assert full.headers["accept-ranges"] == "bytes" and full.headers["x-content-type-options"] == "nosniff"
    part = client.get(url, headers={"Range": "bytes=10-109"})
    assert part.status_code == 206 and part.content == wav[10:110]
    assert part.headers["content-range"] == f"bytes 10-109/{len(wav)}"
    tail = client.get(url, headers={"Range": "bytes=-16"})
    assert tail.status_code == 206 and tail.content == wav[-16:]
    assert client.get(url, headers={"Range": f"bytes={len(wav) + 10}-"}).status_code == 416
    # served again from the cache, identical
    assert client.get(url).content == wav
    # not a media annotation / unknown object
    assert client.get(f"/api/media/{out['file_id']}/stream/1").status_code in (404, 422)
    assert client.get(f"/api/media/{out['file_id']}/stream/999999").status_code == 404


def test_stream_mp4_mime_and_linked_media_is_not_streamed(client):
    mp4 = _mp4()
    r, _m = _embed(client, media=mp4, name="clip.mp4")
    out = r.json()["outputs"][0]
    xref = r.json()["data"]["media"][0]["xref"]
    s = client.get(f"/api/media/{out['file_id']}/stream/{xref}")
    assert s.status_code == 200 and s.content == mp4 and s.headers["content-type"] == "video/mp4"

    f = upload(client, make_pdf(1), "doc.pdf")
    r = client.post("/api/media/link", json={"file_id": f["file_id"], "url": "https://example.com/v.mp4"})
    out = r.json()["outputs"][0]
    row = client.get(f"/api/media/{out['file_id']}/playback").json()["data"]["media"][0]
    assert row["streamable"] is False and row["url"] == "https://example.com/v.mp4"
    assert client.get(f"/api/media/{out['file_id']}/stream/{row['xref']}").status_code == 422


def test_stream_encrypted_pdf_needs_password(client):
    r, _m = _embed(client)
    data = download(client, r.json()["outputs"][0])
    with _pike(data) as pdf:
        buf = io.BytesIO()
        pdf.save(buf, encryption=pikepdf.Encryption(owner="o", user="u"))
    f = upload(client, buf.getvalue(), "locked.pdf")
    xref = client.get(f"/api/media/{f['file_id']}/playback?password=u").json()["data"]["media"][0]["xref"]
    assert client.get(f"/api/media/{f['file_id']}/stream/{xref}?password=u").status_code == 200
    # the cached copy of an encrypted PDF still needs a password that opens it
    assert client.get(f"/api/media/{f['file_id']}/stream/{xref}").status_code == 401
    assert client.get(f"/api/media/{f['file_id']}/stream/{xref}?password=x").status_code == 401


def _cache_files(file_id: str) -> list[str]:
    from app.storage import store

    folder = store.get(file_id).fs_path.parent
    return sorted(p.name for p in folder.iterdir() if p.name.startswith(".media-"))


def test_stream_cache_is_one_copy_per_annotation(client):
    """Junk ?password= values on an unencrypted PDF must not multiply the cached media."""
    r, _m = _embed(client, media=_wav(4000), page=1)
    out = r.json()["outputs"][0]
    xref = r.json()["data"]["media"][0]["xref"]
    for i in range(20):
        assert client.get(f"/api/media/{out['file_id']}/stream/{xref}?password=junk{i}").status_code == 200
    assert client.get(f"/api/media/{out['file_id']}/stream/{xref}").status_code == 200
    names = _cache_files(out["file_id"])
    assert [n for n in names if n.endswith(".bin")] == [f".media-{xref}.bin"]
    assert not [n for n in names if n.endswith(".tmp")]


def test_stream_token_replaces_the_password(client):
    r, _m = _embed(client)
    data = download(client, r.json()["outputs"][0])
    with _pike(data) as pdf:
        buf = io.BytesIO()
        pdf.save(buf, encryption=pikepdf.Encryption(owner="o", user="u"))
    f = upload(client, buf.getvalue(), "locked.pdf")
    # the password goes in the body; rows carry a token for the player's src
    assert client.post("/api/media/playback", json={"file_id": f["file_id"]}).status_code == 401
    pb = client.post("/api/media/playback", json={"file_id": f["file_id"], "password": "u"})
    assert pb.status_code == 200, pb.text
    row = pb.json()["data"]["media"][0]
    token = row["stream_token"]
    url = f"/api/media/{f['file_id']}/stream/{row['xref']}"
    # /playback decoded the encrypted asset already, so the token alone streams it
    ok = client.get(f"{url}?t={token}")
    assert ok.status_code == 200 and ok.headers["referrer-policy"] == "no-referrer"
    assert client.get(f"{url}?t={token}", headers={"Range": "bytes=0-9"}).status_code == 206
    # the token is bound to file + annotation and is tamper-proof
    assert client.get(url).status_code == 401
    assert client.get(f"{url}?t={token[:-2]}xx").status_code == 401
    assert client.get(f"/api/media/{f['file_id']}/stream/{row['xref'] + 1}?t={token}").status_code in (401, 404, 422)
    assert not media_mod.check_stream_token(f["file_id"], row["xref"], "1.abc")
    expired = media_mod.stream_token(f["file_id"], row["xref"], now=0)
    assert not media_mod.check_stream_token(f["file_id"], row["xref"], expired)
    # the owner password also opens a cached encrypted asset; a wrong one does not
    assert client.get(f"{url}?password=o").status_code == 200
    assert client.get(f"{url}?password=bad").status_code == 401


def test_trim_chapters_and_skin_round_trip(client):
    chapters = [
        {"time_s": 30, "title": "Results", "action": {"type": "uri", "uri": "https://example.com/results"}},
        {"time_s": 2.5, "title": "Intro", "action": {"type": "goto", "page": 2}},
        {"time_s": 12, "title": "Method"},
    ]
    r, _m = _embed(
        client, media=_mp4(), name="clip.mp4", fallback=True, trim_start=1.5, trim_end=45,
        chapters=chapters, skin_color="#3366FF", skin_opacity=0.6, skin_autohide=True,
    )
    assert r.status_code == 200, r.text
    rows = r.json()["data"]["media"]
    rich = next(x for x in rows if x["type"] == "RichMedia")
    screen = next(x for x in rows if x["type"] == "Screen")
    for row in (rich, screen):
        assert row["trim_start"] == 1.5 and row["trim_end"] == 45
        assert [c["title"] for c in row["chapters"]] == ["Intro", "Method", "Results"]
        assert row["chapters"][0]["action"] == {"type": "goto", "page": 2}
        assert row["chapters"][1]["action"] is None
        assert row["chapters"][2]["action"] == {"type": "uri", "uri": "https://example.com/results"}
        assert row["skin_color"] == "#3366ff" and row["skin_opacity"] == 0.6 and row["skin_autohide"] is True

    out = r.json()["outputs"][0]
    with _pike(download(client, out)) as pdf:
        (annot,) = _annots(pdf, 1, "/RichMedia")
        fv = str(annot.RichMediaContent.Configurations[0].Instances[0].Params.FlashVars)
        assert "trimStart=1.5" in fv and "trimEnd=45" in fv and "skinColor=%233366ff" in fv
        cmd = annot.FolioChapters[0].Command
        assert cmd.Type == pikepdf.Name.RichMediaCommand and str(cmd.C) == "seek" and float(cmd.A[0]) == 2.5
        assert annot.FolioChapters[0].A.S == pikepdf.Name.GoTo
        assert annot.FolioChapters[0].A.D[0].objgen == pdf.pages[1].obj.objgen
        (scr,) = _annots(pdf, 1, "/Screen")
        clip = scr.A.R.C
        assert clip.S == pikepdf.Name.MCS and clip.D.S == pikepdf.Name.MCD
        assert float(clip.BE.B.T.V) == 1.5 and float(clip.BE.E.T.V) == 45

    # the stream still resolves through the clip section, and listing still finds the asset
    listed = client.get(f"/api/media/{out['file_id']}").json()["data"]["media"]
    assert next(x for x in listed if x["type"] == "Screen")["source"] == "embedded"

    # settings: clear the end point and the chapters, keep the rest
    body = {"file_id": out["file_id"], "xref": rich["xref"], "trim_end": 0, "chapters": [], "skin_color": ""}
    r = client.post("/api/media/settings", json=body)
    assert r.status_code == 200, r.text
    for row in r.json()["data"]["media"]:
        assert row["trim_start"] == 1.5 and row["trim_end"] is None and row["chapters"] == []
        assert row["skin_color"] is None and row["skin_autohide"] is True
    with _pike(download(client, r.json()["outputs"][0])) as pdf:
        (annot,) = _annots(pdf, 1, "/RichMedia")
        fv = str(annot.RichMediaContent.Configurations[0].Instances[0].Params.FlashVars)
        assert "trimEnd" not in fv and "skinColor" not in fv and "/FolioChapters" not in annot


def test_trim_and_chapter_validation(client):
    r, _m = _embed(client, trim_start=10, trim_end=5)
    assert r.status_code == 422
    r, _m = _embed(client, chapters=[{"time_s": 1, "action": {"type": "goto"}}])
    assert r.status_code == 422
    r, _m = _embed(client, chapters=[{"time_s": 1, "action": {"type": "uri", "uri": "javascript:alert(1)"}}])
    assert r.status_code == 422
    r, _m = _embed(client, chapters=[{"time_s": 1, "action": {"type": "goto", "page": 99}}])
    assert r.status_code == 422
    r, _m = _embed(client, skin_color="red")
    assert r.status_code == 422


def test_chapters_as_text_from_the_tool_form(client):
    text = "0:02.5 Intro -> page 2\n1:30 Results -> https://example.com/r\n95 Credits"
    r, _m = _embed(client, chapters=text)
    assert r.status_code == 200, r.text
    chapters = r.json()["data"]["media"][0]["chapters"]
    assert [(c["time_s"], c["title"]) for c in chapters] == [(2.5, "Intro"), (90.0, "Results"), (95.0, "Credits")]
    assert chapters[0]["action"] == {"type": "goto", "page": 2}
    assert chapters[1]["action"] == {"type": "uri", "uri": "https://example.com/r"}
    r, _m = _embed(client, chapters="soon Intro")
    assert r.status_code == 422
