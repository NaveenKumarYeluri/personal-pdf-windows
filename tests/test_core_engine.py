"""Unit tests for core PDF operations, ligatures, signatures, security, and organizer."""

from __future__ import annotations

import io
from pathlib import Path

import pymupdf
import pytest
from PIL import Image

from app.core.document_ops import (
    PageOp,
    apply_bates_numbering,
    apply_watermark,
    encrypt_pdf_aes256,
    export_page_image,
    extract_clean_text,
    get_metadata,
    merge_pdfs,
    organize_pages,
    parse_page_ranges,
    split_pdf_by_ranges,
    update_metadata,
    write_bytes_atomic,
)
from app.core.ligatures import heal_pdf_text
from app.core.pdf_engine import PDFDocumentEngine, create_sample_pdf_bytes
from app.core.signature import extract_signature_ink_bytes, render_typed_signature_png

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SQL_PDF = FIXTURES / "SQL Server Advanced Concepts.pdf"
SIGN_JPG = FIXTURES / "Sign.jpg"


def test_ligature_healing():
    assert heal_pdf_text("Physical Implementa\u019fon:") == "Physical Implementation:"
    assert heal_pdf_text("single par\u019f\u019fon in ﬁlegroup") == "single partition in filegroup"
    assert heal_pdf_text("mul\u019fple speci\ufb01c di\ufb00erent") == "multiple specific different"
    assert heal_pdf_text("a\ufffder o\ufffden") == "after often"
    assert heal_pdf_text("a\u014cer swi\u014c spli\u01abng") == "after swift splitting"
    assert heal_pdf_text("Alloca\u019fon Op\u019fmizer Analy\u019fcal") == "Allocation Optimizer Analytical"
    assert heal_pdf_text("non\xa0breaking\xa0space") == "non breaking space"

    eng = PDFDocumentEngine(SQL_PDF.read_bytes(), "SQL.pdf")
    for pno in range(eng.page_count):
        for blk in eng.extract_text_blocks(pno):
            for bad in ("\u019f", "\u014c", "\u014d", "\u01ab"):
                assert bad not in blk.plain_text
                assert bad not in blk.html


def test_signature_extraction_and_typed_signature():
    raw = SIGN_JPG.read_bytes()
    png = extract_signature_ink_bytes(raw, remove_bg=True, threshold=215)
    im = Image.open(io.BytesIO(png)).convert("RGBA")
    # Border pixel should be transparent paper background
    assert im.getpixel((0, 0))[3] == 0
    # Must retain non-transparent ink pixels
    import numpy as np

    alpha_arr = np.array(im)[:, :, 3]
    assert bool(np.any(alpha_arr > 120))

    typed = render_typed_signature_png("Naveen Kumar", "#0033aa")
    im2 = Image.open(io.BytesIO(typed)).convert("RGBA")
    assert im2.width > 40 and im2.height > 20
    assert bool(np.any(np.array(im2)[:, :, 3] > 120))


def test_split_range_validation_and_execution():
    pdf_bytes = SQL_PDF.read_bytes()
    for bad in ("", "-", "--", "1-", "-2", "abc", "0", "0-2", "99", "1-50", "5-2"):
        with pytest.raises(ValueError):
            parse_page_ranges(bad, 13)

    parts = split_pdf_by_ranges(pdf_bytes, "1-2, 5", base_name="SQL.pdf")
    assert len(parts) == 2
    assert parts[0][0] == "SQL_pages_1-2.pdf"
    assert parts[1][0] == "SQL_page_5.pdf"

    d1 = pymupdf.open(stream=parts[0][1], filetype="pdf")
    d2 = pymupdf.open(stream=parts[1][1], filetype="pdf")
    assert len(d1) == 2
    assert len(d2) == 1
    d1.close()
    d2.close()


def test_merge_and_organize_pages():
    sample = create_sample_pdf_bytes()
    merged = merge_pdfs([sample, sample])
    d = pymupdf.open(stream=merged, filetype="pdf")
    assert len(d) == 4
    d.close()

    organized = organize_pages(
        sample,
        [PageOp(1, 90), PageOp(None, 0), PageOp(0, 0)],
    )
    d2 = pymupdf.open(stream=organized, filetype="pdf")
    assert len(d2) == 3
    assert d2[0].rotation == 90
    d2.close()


def test_watermark_bates_metadata_and_encryption(tmp_path):
    sample = create_sample_pdf_bytes()
    wm = apply_watermark(sample, text="CONFIDENTIAL", angle=45, opacity=0.3, font_size=44, color_hex="#ea2e3f")
    numbered = apply_bates_numbering(wm, fmt="Page {page} of {total}", position="bottom-right", start_number=10, prefix="DOC-")
    meta_bytes = update_metadata(numbered, {"title": "Test PDF", "author": "Personal Suite", "subject": "Audit", "keywords": "pdf,win"})

    meta = get_metadata(meta_bytes)
    assert meta["title"] == "Test PDF"
    assert meta["author"] == "Personal Suite"
    assert "DOC- Page 10 of 11" in extract_clean_text(meta_bytes)

    enc = encrypt_pdf_aes256(meta_bytes, "SecretPass123!")
    eng = PDFDocumentEngine(enc, "enc.pdf")
    assert eng.needs_password is True
    assert eng.authenticate("Wrong") is False
    assert eng.authenticate("SecretPass123!") is True
    assert eng.page_count == 2

    # Atomic save + PNG export
    out_file = tmp_path / "saved.pdf"
    write_bytes_atomic(str(out_file), enc)
    assert out_file.exists() and out_file.read_bytes().startswith(b"%PDF")
    png = export_page_image(meta_bytes, 0, dpi=120, fmt="png")
    assert png.startswith(b"\x89PNG")


def test_rejects_non_pdf_bytes():
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", "<w:document/>")

    for bad_bytes in (b"not a pdf at all", buf.getvalue()):
        with pytest.raises(Exception):
            PDFDocumentEngine(bad_bytes, "fake.docx")


def test_signature_extraction_downscales_oversized_photo():
    from PIL import ImageDraw

    im = Image.new("RGB", (3200, 2400), (248, 248, 244))
    draw = ImageDraw.Draw(im)
    draw.line([(400, 1200), (2800, 1100)], fill=(15, 23, 42), width=28)
    raw_buf = io.BytesIO()
    im.save(raw_buf, format="JPEG", quality=85)

    png = extract_signature_ink_bytes(raw_buf.getvalue(), remove_bg=True, threshold=215)
    out = Image.open(io.BytesIO(png)).convert("RGBA")
    assert max(out.width, out.height) <= 1400
    assert out.getpixel((0, 0))[3] == 0
    import numpy as np

    assert bool(np.any(np.array(out)[:, :, 3] > 150))


def test_rotated_image_overlay_and_sticky_note_color_export():
    from app.core.models import StampItem, StickyNote
    from app.core.pdf_engine import create_blank_pdf_bytes

    im = Image.new("RGB", (200, 100), (255, 255, 255))
    for x in range(200):
        for y in range(20):
            im.putpixel((x, y), (255, 0, 0))
    buf = io.BytesIO()
    im.save(buf, format="PNG")

    eng = PDFDocumentEngine(create_blank_pdf_bytes(), "rot.pdf")
    eng.stamps[0] = [
        StampItem(
            page_idx=0,
            kind="image",
            rect=(100.0, 200.0, 300.0, 300.0),
            opacity=1.0,
            rotation=90.0,
            image_bytes=buf.getvalue(),
        )
    ]
    eng.sticky_notes[0] = [
        StickyNote(page_idx=0, x=80.0, y=90.0, text="Green note", color_hex="#22c55e")
    ]
    out_bytes = eng.build_final_pdf_bytes()
    doc = pymupdf.open(stream=out_bytes, filetype="pdf")
    page = doc[0]
    pix = page.get_pixmap(dpi=72, alpha=False)
    # 90 deg CW moves top red stripe to right side of rotated box (center 200,250 -> x~240, y~250)
    assert pix.pixel(240, 250)[0] > 200 and pix.pixel(240, 250)[1] < 50
    assert pix.pixel(160, 250)[1] > 200

    annots = list(page.annots())
    assert len(annots) == 1
    assert abs(annots[0].colors["stroke"][1] - (0xC5 / 255.0)) < 0.03
    doc.close()


def test_form_widgets_engine_and_links():
    from app.core.document_ops import flatten_form_fields

    doc = pymupdf.open()
    doc.new_page(width=400, height=500)
    doc.new_page(width=400, height=500)
    p1 = doc[0]
    p1.insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(20, 20, 120, 40), "page": 1})

    w_txt = pymupdf.Widget()
    w_txt.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    w_txt.field_name = "applicant"
    w_txt.rect = pymupdf.Rect(40, 80, 200, 105)
    p1.add_widget(w_txt)

    w_chk = pymupdf.Widget()
    w_chk.field_type = pymupdf.PDF_WIDGET_TYPE_CHECKBOX
    w_chk.field_name = "terms"
    w_chk.rect = pymupdf.Rect(40, 120, 60, 140)
    p1.add_widget(w_chk)

    raw = doc.tobytes()
    doc.close()

    eng = PDFDocumentEngine(raw, "form.pdf")
    lnk = eng.find_link_at(0, 50, 30)
    assert lnk is not None and lnk["page"] == 1
    assert len(eng.get_form_widgets(0)) == 2
    assert eng.find_form_widget_at(0, 100, 90)["field_name"] == "applicant"

    eng.set_form_value(0, 0, "Jane Doe")
    eng.set_form_value(0, 1, "Yes")
    assert eng.get_page_render_revision(0) > 0
    assert eng.get_page_render_revision(1) == 0

    final = eng.build_final_pdf_bytes()
    flat, cnt = flatten_form_fields(final)
    assert cnt == 2
    d_flat = pymupdf.open(stream=flat, filetype="pdf")
    assert "Jane Doe" in d_flat[0].get_text("text")
    d_flat.close()

    eng.remove_form_value(0, 0)
    eng.remove_form_value(0, 1)
    assert eng.get_page_render_revision(0) == 0


def test_split_every_n_and_typed_signature_styles():
    from app.core.document_ops import split_pdf_every_n

    pdf_bytes = SQL_PDF.read_bytes()
    with pytest.raises(ValueError):
        split_pdf_every_n(pdf_bytes, 0)

    chunks = split_pdf_every_n(pdf_bytes, 5, base_name="SQL.pdf")
    assert [name for name, _ in chunks] == [
        "SQL_pages_1-5.pdf",
        "SQL_pages_6-10.pdf",
        "SQL_pages_11-13.pdf",
    ]
    counts = []
    for _name, raw in chunks:
        d = pymupdf.open(stream=raw, filetype="pdf")
        counts.append(len(d))
        d.close()
    assert counts == [5, 5, 3]

    for style in ("script", "serif", "classic"):
        png = render_typed_signature_png("Jane Doe", "#b91c1c", font_style=style)
        im = Image.open(io.BytesIO(png)).convert("RGBA")
        assert im.width > 30 and im.height > 15


def test_arbitrary_image_rotation_and_opacity_export():
    from app.core.models import StampItem
    from app.core.pdf_engine import create_blank_pdf_bytes

    im = Image.new("RGBA", (180, 40), (220, 0, 0, 255))
    buf = io.BytesIO()
    im.save(buf, format="PNG")

    eng = PDFDocumentEngine(create_blank_pdf_bytes(), "arb_rot.pdf")
    eng.stamps[0] = [
        StampItem(
            page_idx=0,
            kind="image",
            rect=(110.0, 280.0, 290.0, 320.0),
            opacity=0.4,
            rotation=45.0,
            image_bytes=buf.getvalue(),
        )
    ]
    out_bytes = eng.build_final_pdf_bytes()
    doc = pymupdf.open(stream=out_bytes, filetype="pdf")
    pix = doc[0].get_pixmap(dpi=72, alpha=False)
    # Center (200, 300) should reflect ~40% red over white (R>220, G/B around 130..180)
    rc, gc, bc = pix.pixel(200, 300)
    assert rc > 215 and 120 <= gc <= 185 and 120 <= bc <= 185
    # Point along 45-degree rotated axis (200 + 45, 300 + 45) = (245, 345) should be tinted red,
    # whereas orthogonal point (245, 255) outside the rotated bar should remain pure white
    rt, gt, _bt = pix.pixel(245, 345)
    rw, gw, bw = pix.pixel(245, 255)
    assert rt > gt + 35
    assert (rw, gw, bw) == (255, 255, 255)
    doc.close()


def test_non_proportional_image_overlay_export_fills_resized_rect():
    from app.core.models import StampItem
    from app.core.pdf_engine import create_blank_pdf_bytes

    im = Image.new("RGB", (100, 100), (220, 0, 0))
    buf = io.BytesIO()
    im.save(buf, format="PNG")

    eng = PDFDocumentEngine(create_blank_pdf_bytes(), "stretched.pdf")
    eng.stamps[0] = [
        StampItem(
            page_idx=0,
            kind="image",
            rect=(100.0, 200.0, 300.0, 250.0),
            opacity=1.0,
            rotation=0.0,
            image_bytes=buf.getvalue(),
        )
    ]
    out = eng.build_final_pdf_bytes()
    doc = pymupdf.open(stream=out, filetype="pdf")
    pix = doc[0].get_pixmap(dpi=72, alpha=False)
    assert pix.pixel(110, 225)[0] > 200 and pix.pixel(110, 225)[1] < 30
    assert pix.pixel(290, 225)[0] > 200 and pix.pixel(290, 225)[1] < 30
    doc.close()


def test_bates_update_replaces_without_overlap_and_strips_cleanly():
    sample = create_sample_pdf_bytes()
    first = apply_bates_numbering(
        sample,
        fmt="Page {page} of {total}",
        position="bottom-center",
        start_number=1,
        prefix="OLD-",
    )
    second = apply_bates_numbering(
        first,
        fmt="Page {page}",
        position="top-right",
        start_number=50,
        prefix="NEW-",
    )
    txt2 = extract_clean_text(second)
    assert "NEW- Page 50" in txt2 and "NEW- Page 51" in txt2
    assert "OLD-" not in txt2

    eng = PDFDocumentEngine(second, "bates.pdf")
    assert eng.bates_config is not None
    assert eng.bates_config["prefix"] == "NEW-"
    assert eng.bates_config["start_number"] == 50
    assert eng.bates_config["position"] == "top-right"

    eng.set_bates_config(None)
    cleared = eng.build_final_pdf_bytes()
    txt_cleared = extract_clean_text(cleared)
    assert "NEW-" not in txt_cleared
    assert "Page 50" not in txt_cleared
    assert "SQL" in txt_cleared or len(txt_cleared.strip()) > 0


def test_organize_pages_renumbers_bates_and_remaps_toc():
    doc = pymupdf.open()
    p0 = doc.new_page(width=595, height=842)
    p0.insert_text((72, 100), "Alpha Page Zero")
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((72, 100), "Beta Page One")
    doc.set_toc([[1, "Alpha Chapter", 1], [2, "Alpha Detail", 1], [1, "Beta Chapter", 2]])
    base_bytes = doc.tobytes()
    doc.close()

    bates_bytes = apply_bates_numbering(
        base_bytes,
        fmt="Page {page} of {total}",
        position="bottom-center",
        start_number=10,
        prefix="DOC-",
    )
    organized = organize_pages(
        bates_bytes,
        [PageOp(original_index=1, rotation_delta=90), PageOp(original_index=None), PageOp(original_index=0)],
    )
    d = pymupdf.open(stream=organized, filetype="pdf")
    assert len(d) == 3
    p0_txt = d[0].get_text("text")
    p1_txt = d[1].get_text("text")
    p2_txt = d[2].get_text("text")
    assert "Beta Page One" in p0_txt and "DOC- Page 10 of 12" in p0_txt and "Page 11" not in p0_txt
    assert "DOC- Page 11 of 12" in p1_txt
    assert "Alpha Page Zero" in p2_txt and "DOC- Page 12 of 12" in p2_txt and "Page 10" not in p2_txt
    assert d[0].rotation == 90
    toc = d.get_toc()
    assert [t[1:] for t in toc] == [["Alpha Chapter", 3], ["Alpha Detail", 3], ["Beta Chapter", 1]]
    d.close()

    eng = PDFDocumentEngine(organized, "organized_bates.pdf")
    assert eng.bates_config is not None
    assert eng.bates_config["prefix"] == "DOC-"
    assert eng.bates_config["start_number"] == 10


def test_flatten_forms_preserves_annots_and_radio_reordering():
    from app.core.document_ops import flatten_form_fields

    doc = pymupdf.open()
    pg = doc.new_page(width=500, height=500)
    pg.add_text_annot((40, 40), "Preserve sticky annot")

    for name, rect in [("opt_a", (40, 100, 60, 120)), ("opt_b", (40, 140, 60, 160))]:
        w = pymupdf.Widget()
        w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        w.field_name = name
        w.field_value = name
        w.rect = pymupdf.Rect(*rect)
        pg.add_widget(w)

    pdf_bytes = doc.tobytes()
    doc.close()

    # Repeated set_form_value updates key order to last updated
    eng = PDFDocumentEngine(pdf_bytes, "forms_order.pdf")
    eng.set_form_value(0, 0, "A1")
    eng.set_form_value(0, 1, "B1")
    eng.set_form_value(0, 0, "A2")
    assert list(eng.form_values.keys()) == [(0, 1), (0, 0)]
    assert eng.form_values[(0, 0)] == "A2"

    flattened, count = flatten_form_fields(pdf_bytes)
    assert count == 2
    df = pymupdf.open(stream=flattened, filetype="pdf")
    assert len(list(df[0].widgets())) == 0
    assert len(list(df[0].annots())) == 1
    df.close()


def test_sticky_notes_lift_on_reopen_and_resave_without_duplication():
    from app.core.models import StickyNote
    from app.core.pdf_engine import create_blank_pdf_bytes

    eng1 = PDFDocumentEngine(create_blank_pdf_bytes(), "notes_rt.pdf")
    eng1.sticky_notes[0] = [
        StickyNote(
            page_idx=0,
            x=140.0,
            y=220.0,
            text="Follow up on clause 3",
            author="Counsel",
            color_hex="#22c55e",
            locked=True,
        )
    ]
    saved_bytes = eng1.build_final_pdf_bytes()

    eng2 = PDFDocumentEngine(saved_bytes, "notes_rt.pdf")
    notes = eng2.sticky_notes.get(0, [])
    assert len(notes) == 1
    nt = notes[0]
    assert abs(nt.x - 140.0) < 1e-3 and abs(nt.y - 220.0) < 1e-3
    assert nt.text == "Follow up on clause 3"
    assert nt.author == "Counsel"
    assert nt.color_hex == "#22c55e"
    assert nt.locked is True

    # Base doc inside engine stays free of duplicate native annot until build_final_pdf_bytes()
    d_base = eng2.get_base_doc()
    assert len(list(d_base[0].annots())) == 0
    d_base.close()

    resaved = eng2.build_final_pdf_bytes()
    d_out = pymupdf.open(stream=resaved, filetype="pdf")
    annots = list(d_out[0].annots())
    assert len(annots) == 1
    assert annots[0].info.get("content") == "Follow up on clause 3"
    d_out.close()


def test_rotated_pages_bates_and_watermark_positioning():
    from app.core.document_ops import apply_bates_numbering, apply_watermark

    doc = pymupdf.open()
    for rot in (90, 180, 270):
        pg = doc.new_page(width=400, height=700)
        pg.set_rotation(rot)
    base_bytes = doc.tobytes()
    doc.close()

    # 1. Bates bottom-right stays inside visible display bounds and right-side-up on rotated pages
    bates = apply_bates_numbering(base_bytes, fmt="Page {page} of {total}", position="bottom-right", prefix="R-")
    db = pymupdf.open(stream=bates, filetype="pdf")
    for idx, rot in enumerate((90, 180, 270)):
        page = db[idx]
        txt = page.get_text("text")
        assert f"R- Page {idx + 1} of 3" in txt
        lines = [ln for b in page.get_text("dict")["blocks"] if b["type"] == 0 for ln in b["lines"]]
        assert lines
        rm = page.rotation_matrix
        rl = pymupdf.Matrix(rm.a, rm.b, rm.c, rm.d, 0, 0)
        disp_dir = pymupdf.Point(lines[0]["dir"]) * rl
        assert abs(disp_dir.x - 1.0) < 1e-3 and abs(disp_dir.y) < 1e-3
        disp_box = pymupdf.Rect(lines[0]["bbox"]) * rm
        assert disp_box.x0 > page.rect.width * 0.5 and disp_box.y0 > page.rect.height * 0.8
    db.close()

    # Updating Bates on rotated pages replaces cleanly without duplication
    bates2 = apply_bates_numbering(bates, fmt="P{page}", position="top-left", prefix="NEW-")
    db2 = pymupdf.open(stream=bates2, filetype="pdf")
    for idx in range(3):
        t2 = db2[idx].get_text("text")
        assert f"NEW- P{idx + 1}" in t2 and "R-" not in t2
    db2.close()

    # 2. Watermark centers cleanly and stays upright/readable across 90/180/270 rotated pages
    wm = apply_watermark(base_bytes, "CONFIDENTIAL", font_size=28, angle=30)
    dw = pymupdf.open(stream=wm, filetype="pdf")
    for idx in range(3):
        page = dw[idx]
        assert "CONFIDENTIAL" in page.get_text("text")
        lines = [ln for b in page.get_text("dict")["blocks"] if b["type"] == 0 for ln in b["lines"]]
        disp_box = pymupdf.Rect(lines[0]["bbox"]) * page.rotation_matrix
        cx, cy = (disp_box.x0 + disp_box.x1) / 2.0, (disp_box.y0 + disp_box.y1) / 2.0
        assert abs(cx - page.rect.width / 2.0) < 12.0
        assert abs(cy - page.rect.height / 2.0) < 12.0
    dw.close()


def test_merge_preserves_outlines_and_rejects_encrypted():
    import pytest

    d1 = pymupdf.open()
    p1 = d1.new_page(width=400, height=500)
    p1.insert_text((40, 40), "Doc1")
    d1.set_toc([[1, "Part One", 1]])
    b1 = d1.tobytes()
    d1.close()

    d2 = pymupdf.open()
    p2 = d2.new_page(width=400, height=500)
    p2.insert_text((40, 40), "Doc2")
    d2.set_toc([[1, "Part Two", 1]])
    b2 = d2.tobytes()
    d2.close()

    merged = merge_pdfs([b1, b2])
    dm = pymupdf.open(stream=merged, filetype="pdf")
    assert [t[1:] for t in dm.get_toc()] == [["Part One", 1], ["Part Two", 2]]
    dm.close()

    enc = encrypt_pdf_aes256(b2, "Secret42")
    with pytest.raises(ValueError, match="unlocked"):
        merge_pdfs([b1, enc])


def test_rotated_pages_search_and_form_widget_display_coords():
    doc = pymupdf.open()
    for rot in (90, 180, 270):
        pg = doc.new_page(width=400, height=700)
        pg.set_rotation(rot)
        # Draw display-top-left readable text near disp (80, 70)
        pg.insert_text(pymupdf.Point(80, 70) * pg.derotation_matrix, f"TargetRot{rot}", fontsize=14, rotate=rot)
        w = pymupdf.Widget()
        w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        w.field_name = f"fld_{rot}"
        w.rect = pymupdf.Rect(80, 120, 240, 150) * pg.derotation_matrix
        pg.add_widget(w)
    raw = doc.tobytes()
    doc.close()

    eng = PDFDocumentEngine(raw, "rot_coords.pdf")
    for idx, rot in enumerate((90, 180, 270)):
        hits = eng.search_text(f"TargetRot{rot}", case_sensitive=True, whole_word=True)
        assert len(hits) == 1 and hits[0].page_idx == idx
        hx0, hy0, hx1, hy1 = hits[0].rect
        assert 70.0 <= hx0 <= 180.0 and 50.0 <= hy0 <= 85.0
        assert hx1 > hx0 and hy1 > hy0

        fw = eng.find_form_widget_at(idx, 120.0, 135.0)
        assert fw is not None and fw["field_name"] == f"fld_{rot}"


def test_rotated_pages_extract_text_blocks_and_sticky_note_lift():
    doc = pymupdf.open()
    expected_note_tl: list[tuple[float, float]] = []
    for rot in (90, 180, 270):
        pg = doc.new_page(width=400, height=700)
        pg.set_rotation(rot)
        # Centered heading at display top + paragraph lower down + lifted native sticky note
        cx = pg.rect.width / 2.0
        tw = pymupdf.Font("hebo").text_length(f"Heading {rot}", fontsize=14)
        pg.insert_text(
            pymupdf.Point(cx - tw / 2.0, 60.0) * pg.derotation_matrix,
            f"Heading {rot}",
            fontname="hebo",
            fontsize=14,
            rotate=rot,
        )
        pg.insert_text(
            pymupdf.Point(60.0, 130.0) * pg.derotation_matrix,
            f"Body {rot} text",
            fontsize=12,
            rotate=rot,
        )
        an = pg.add_text_annot(pymupdf.Point(90.0, 190.0) * pg.derotation_matrix, f"Note {rot}")
        an.update()
        exp_r = an.rect * pg.rotation_matrix
        expected_note_tl.append((float(exp_r.x0), float(exp_r.y0)))
    raw = doc.tobytes()
    doc.close()

    eng = PDFDocumentEngine(raw, "rot_extract.pdf")
    for idx, rot in enumerate((90, 180, 270)):
        blks = eng.extract_text_blocks(idx)
        assert len(blks) == 2
        assert f"Heading {rot}" in blks[0].plain_text
        assert blks[0].align == "center"
        assert blks[0].rect[1] < blks[1].rect[1]
        assert eng.find_block_at(idx, blks[1].rect[0] + 5.0, (blks[1].rect[1] + blks[1].rect[3]) * 0.5) is blks[1]
        notes = eng.sticky_notes.get(idx, [])
        assert len(notes) == 1
        assert notes[0].text == f"Note {rot}"
        exp_x, exp_y = expected_note_tl[idx]
        assert abs(notes[0].x - exp_x) < 2.0 and abs(notes[0].y - exp_y) < 2.0


def test_rotated_pages_export_overlays_sticky_notes_and_redactions():
    from app.core.models import (
        FloatingTextBox,
        InkStroke,
        RedactionBox,
        ShapeItem,
        StampItem,
        StickyNote,
        TextMarkup,
    )

    img_buf = io.BytesIO()
    Image.new("RGB", (60, 30), (0, 200, 0)).save(img_buf, format="PNG")
    green_png = img_buf.getvalue()

    doc = pymupdf.open()
    for rot in (90, 180, 270):
        pg = doc.new_page(width=400, height=700)
        pg.set_rotation(rot)
        pg.insert_text(pymupdf.Point(70, 75) * pg.derotation_matrix, f"SECRET_{rot}", fontsize=14, rotate=rot)
        pg.insert_text(pymupdf.Point(70, 220) * pg.derotation_matrix, f"KEEP_{rot}", fontsize=14, rotate=rot)
    raw = doc.tobytes()
    doc.close()

    eng = PDFDocumentEngine(raw, "rot_export.pdf")
    for idx, rot in enumerate((90, 180, 270)):
        eng.redactions[idx] = [RedactionBox(page_idx=idx, rect=(60.0, 55.0, 220.0, 90.0))]
        eng.markups[idx] = [TextMarkup(page_idx=idx, markup_type="highlight", rects=[(65.0, 205.0, 175.0, 230.0)], color_hex="#ffff00", opacity=0.45)]
        eng.ink_strokes[idx] = [InkStroke(page_idx=idx, points=[(260.0, 60.0), (320.0, 60.0)], color_hex="#0000ff", stroke_width=6.0)]
        eng.shapes[idx] = [ShapeItem(page_idx=idx, shape_type="rect", rect=(260.0, 100.0, 340.0, 140.0), color_hex="#ff0000", stroke_width=4.0)]
        eng.text_boxes[idx] = [FloatingTextBox(page_idx=idx, rect=(60.0, 260.0, 220.0, 295.0), html=f"<p>TB_{rot}</p>", plain_text=f"TB_{rot}")]
        eng.stamps[idx] = [StampItem(page_idx=idx, kind="image", rect=(260.0, 160.0, 340.0, 200.0), image_bytes=green_png)]
        eng.sticky_notes[idx] = [StickyNote(page_idx=idx, x=85.0, y=320.0, text=f"ExportNote_{rot}", color_hex="#22c55e")]

    # First verify build_final_pdf_bytes keeps overlays, sticky notes, and redactions in display coords
    out_bytes = eng.build_final_pdf_bytes()
    out_eng = PDFDocumentEngine(out_bytes, "rot_export_out.pdf")
    out_doc = pymupdf.open(stream=out_bytes, filetype="pdf")
    for idx, rot in enumerate((90, 180, 270)):
        pg = out_doc[idx]
        assert pg.rotation == rot
        assert not out_eng.search_text(f"SECRET_{rot}")
        assert len(out_eng.search_text(f"KEEP_{rot}")) == 1
        tb_hits = out_eng.search_text(f"TB_{rot}")
        assert len(tb_hits) == 1
        assert 55.0 <= tb_hits[0].rect[0] <= 120.0 and 255.0 <= tb_hits[0].rect[1] <= 300.0

        pix = pg.get_pixmap(dpi=72, alpha=False)
        # Black redaction box at (120, 72)
        assert pix.pixel(120, 72)[:3] == (0, 0, 0)
        # Red shape border on top edge center (300, 100)
        r_px = pix.pixel(300, 100)[:3]
        assert r_px[0] > 200 and r_px[1] < 50
        # Green image stamp center (300, 180)
        g_px = pix.pixel(300, 180)[:3]
        assert g_px[1] > 180 and g_px[0] < 50
        # Blue ink stroke midpoint (290, 60)
        b_px = pix.pixel(290, 60)[:3]
        assert b_px[2] > 200 and b_px[0] < 50

        notes = out_eng.sticky_notes.get(idx, [])
        assert len(notes) == 1 and notes[0].text == f"ExportNote_{rot}"
        assert abs(notes[0].x - 85.0) < 2.0 and abs(notes[0].y - 320.0) < 2.0
    out_doc.close()

    # Also verify apply_pending_redactions burns rotated boxes in display coordinates
    applied = eng.apply_pending_redactions()
    assert applied == 3
    for idx, rot in enumerate((90, 180, 270)):
        assert not eng.search_text(f"SECRET_{rot}")
        assert len(eng.search_text(f"KEEP_{rot}")) == 1


def test_extract_clean_text_rotated_reading_order_and_ligatures():
    doc = pymupdf.open()
    for rot in (0, 90, 180, 270):
        pg = doc.new_page(width=400, height=700)
        pg.set_rotation(rot)
        # Insert bottom paragraph before top paragraph in raw PDF stream to test visual sort
        pg.insert_text(
            pymupdf.Point(60.0, 240.0) * pg.derotation_matrix,
            f"Second_{rot} paragraph body",
            fontsize=12,
            rotate=rot,
        )
        pg.insert_text(
            pymupdf.Point(60.0, 70.0) * pg.derotation_matrix,
            f"First_{rot} heading",
            fontsize=12,
            rotate=rot,
        )
    raw = doc.tobytes()
    doc.close()

    cleaned = extract_clean_text(raw)
    for rot in (0, 90, 180, 270):
        idx_first = cleaned.index(f"First_{rot} heading")
        idx_second = cleaned.index(f"Second_{rot} paragraph body")
        assert idx_first < idx_second

    sql_clean = extract_clean_text(SQL_PDF.read_bytes())
    assert "Physical Implementation:" in sql_clean
    assert "\u019f" not in sql_clean and "\ufb01" not in sql_clean


def test_long_typed_signature_does_not_clip_right_edge():
    long_png = render_typed_signature_png(
        "Alexandria Montgomery-Fitzgerald",
        color_hex="#0033aa",
        font_style="serif",
    )
    im = Image.open(io.BytesIO(long_png)).convert("RGBA")
    assert im.width > 480
    # Crop padding on both left and right edges must remain transparent (unclipped glyphs)
    assert im.getpixel((0, im.height // 2))[3] == 0
    assert im.getpixel((im.width - 1, im.height // 2))[3] == 0


def test_split_preserves_and_remaps_outlines():
    from app.core.document_ops import split_pdf_every_n

    doc = pymupdf.open()
    for i in range(4):
        p = doc.new_page(width=400, height=500)
        p.insert_text((50, 80), f"Page {i + 1}")
    doc.set_toc([[1, "Sec 1", 1], [1, "Sec 2", 2], [2, "Sub 3", 3], [1, "Sec 4", 4]])
    raw = doc.tobytes()
    doc.close()

    by_range = split_pdf_by_ranges(raw, "2-4", "report.pdf")
    d_r = pymupdf.open(stream=by_range[0][1], filetype="pdf")
    assert [t[1:] for t in d_r.get_toc(simple=True)] == [["Sec 2", 1], ["Sub 3", 2], ["Sec 4", 3]]
    d_r.close()

    chunks = split_pdf_every_n(raw, 2, "report.pdf")
    d0 = pymupdf.open(stream=chunks[0][1], filetype="pdf")
    d1 = pymupdf.open(stream=chunks[1][1], filetype="pdf")
    assert [t[1:] for t in d0.get_toc(simple=True)] == [["Sec 1", 1], ["Sec 2", 2]]
    # Sub 3 was level 2 without a parent in chunk 2 -> re-rooted safely at level 1, page 1
    assert d1.get_toc(simple=True) == [[1, "Sub 3", 1], [1, "Sec 4", 2]]
    d0.close()
    d1.close()


def test_signature_extraction_preserves_transparent_png_alpha():
    from PIL import ImageDraw
    import numpy as np

    # 1. Existing transparent PNG signature (zeros in transparent border + ink strokes)
    im = Image.new("RGBA", (300, 120), (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    draw.line([(30, 70), (270, 50)], fill=(15, 23, 42, 255), width=8)
    raw_buf = io.BytesIO()
    im.save(raw_buf, format="PNG")

    extracted = extract_signature_ink_bytes(raw_buf.getvalue(), remove_bg=True, threshold=215)
    out = Image.open(io.BytesIO(extracted)).convert("RGBA")
    arr = np.array(out)
    assert out.getpixel((0, 0))[3] == 0
    assert int(arr[:, :, 3].max()) == 255
    # Ink pixels remain visible near center stroke without turning the background opaque
    assert float(np.mean(arr[:, :, 3] == 0)) > 0.70

    # 2. White-paper image with small transparent notch/corners still removes paper & preserves hole transparency
    paper = Image.new("RGBA", (240, 120), (245, 245, 245, 255))
    p_draw = ImageDraw.Draw(paper)
    p_draw.rectangle([0, 0, 12, 12], fill=(0, 0, 0, 0))
    p_draw.line([(40, 60), (200, 60)], fill=(10, 10, 10, 255), width=8)
    p_buf = io.BytesIO()
    paper.save(p_buf, format="PNG")

    extracted2 = extract_signature_ink_bytes(p_buf.getvalue(), remove_bg=True, threshold=215)
    out2 = Image.open(io.BytesIO(extracted2)).convert("RGBA")
    arr2 = np.array(out2)
    assert out2.getpixel((5, 5))[3] == 0
    assert out2.getpixel((120, 20))[3] == 0
    assert int(arr2[58:63, 60:180, 3].max()) > 180


def test_organize_pages_blank_page_matches_neighbor_or_source_size():
    doc = pymupdf.open()
    doc.new_page(width=612, height=792)  # US Letter portrait
    doc.new_page(width=792, height=612)  # US Letter landscape
    raw = doc.tobytes()
    doc.close()

    # Leading blank matches src[0] (612x792); blank after page 1 matches landscape (792x612)
    organized = organize_pages(
        raw,
        [PageOp(None, 0), PageOp(0, 0), PageOp(1, 0), PageOp(None, 0)],
    )
    out = pymupdf.open(stream=organized, filetype="pdf")
    try:
        assert len(out) == 4
        assert abs(out[0].rect.width - 612) < 1 and abs(out[0].rect.height - 792) < 1
        assert abs(out[3].rect.width - 792) < 1 and abs(out[3].rect.height - 612) < 1
    finally:
        out.close()

    # Blank inserted after a rotated portrait page matches its displayed landscape dimensions
    rot_organized = organize_pages(raw, [PageOp(0, 90), PageOp(None, 0)])
    out_rot = pymupdf.open(stream=rot_organized, filetype="pdf")
    try:
        assert len(out_rot) == 2
        assert abs(out_rot[1].rect.width - 792) < 1 and abs(out_rot[1].rect.height - 612) < 1
    finally:
        out_rot.close()


def test_split_by_ranges_deduplicates_repeated_filenames():
    sample = create_sample_pdf_bytes()
    parts = split_pdf_by_ranges(sample, "1, 1, 1-2, 1-2, 1", "report.pdf")
    names = [name for name, _ in parts]
    assert names == [
        "report_page_1.pdf",
        "report_page_1_2.pdf",
        "report_pages_1-2.pdf",
        "report_pages_1-2_2.pdf",
        "report_page_1_3.pdf",
    ]
    assert len(set(names)) == len(names)


def test_write_bytes_atomic_cleans_temp_file_on_write_failure(tmp_path, monkeypatch):
    import os
    from app.core.document_ops import write_bytes_atomic

    dest = tmp_path / "out.pdf"
    dest.write_bytes(b"original")

    def _boom(_fd: int) -> None:
        raise OSError("simulated fsync failure")

    monkeypatch.setattr(os, "fsync", _boom)
    with pytest.raises(OSError, match="simulated fsync failure"):
        write_bytes_atomic(str(dest), b"replacement")

    assert dest.read_bytes() == b"original"
    assert [p.name for p in tmp_path.iterdir()] == ["out.pdf"]


def test_typed_signature_handles_short_and_invalid_hex_colors():
    import numpy as np

    short_blue = render_typed_signature_png("Alex", color_hex="#00f")
    im_blue = Image.open(io.BytesIO(short_blue)).convert("RGBA")
    arr_blue = np.array(im_blue)
    ink_blue = arr_blue[arr_blue[:, :, 3] > 200]
    assert len(ink_blue) > 0
    assert int(ink_blue[:, 2].max()) > 200 and int(ink_blue[:, 0].max()) < 30

    bad = render_typed_signature_png("Alex", color_hex="#zzzzzz")
    im_bad = Image.open(io.BytesIO(bad)).convert("RGBA")
    arr_bad = np.array(im_bad)
    ink_bad = arr_bad[arr_bad[:, :, 3] > 200]
    assert len(ink_bad) > 0
    assert int(ink_bad[:, :3].max()) == 0


def test_hex_to_rgb01_handles_short_and_invalid_hex_colors():
    from app.core.document_ops import _hex_to_rgb01

    assert _hex_to_rgb01("#f00") == (1.0, 0.0, 0.0)
    assert _hex_to_rgb01(" #00FF80 ") == (0.0, 1.0, 128 / 255.0)
    assert _hex_to_rgb01("#zzzzzz") == (0.0, 0.0, 0.0)
    assert _hex_to_rgb01("#12") == (0.0, 0.0, 0.0)
    assert _hex_to_rgb01("") == (0.0, 0.0, 0.0)


def test_export_page_image_validates_dpi_and_closes_on_error():
    sample = create_sample_pdf_bytes()
    with pytest.raises(ValueError, match="DPI"):
        export_page_image(sample, 0, dpi=0)
    with pytest.raises(ValueError, match="DPI"):
        export_page_image(sample, 0, dpi=-72)
    with pytest.raises(ValueError):
        export_page_image(sample, 0, dpi=72, fmt="invalid_fmt")


def test_split_by_ranges_closes_source_doc_on_invalid_range(monkeypatch):
    opened: list[pymupdf.Document] = []
    real_open = pymupdf.open

    def _tracking_open(*args, **kwargs):
        d = real_open(*args, **kwargs)
        opened.append(d)
        return d

    sample = create_sample_pdf_bytes()
    monkeypatch.setattr(pymupdf, "open", _tracking_open)
    with pytest.raises(ValueError, match="exceeds document total pages"):
        split_pdf_by_ranges(sample, "1-99", "doc.pdf")
    assert len(opened) == 1
    assert opened[0].is_closed


def test_authenticate_closes_doc_on_wrong_and_valid_password(monkeypatch):
    enc = encrypt_pdf_aes256(create_sample_pdf_bytes(), "Secret42!")
    eng = PDFDocumentEngine(enc, "enc.pdf")
    opened: list[pymupdf.Document] = []
    real_open = pymupdf.open

    def _tracking_open(*args, **kwargs):
        d = real_open(*args, **kwargs)
        opened.append(d)
        return d

    monkeypatch.setattr(pymupdf, "open", _tracking_open)
    assert eng.authenticate("wrong") is False
    assert eng.authenticate("Secret42!") is True
    assert len(opened) == 2
    assert all(d.is_closed for d in opened)


def test_build_final_pdf_bytes_closes_doc_on_error(monkeypatch):
    eng = PDFDocumentEngine(create_sample_pdf_bytes(), "sample.pdf")
    opened: list[pymupdf.Document] = []
    real_open = pymupdf.open

    def _tracking_open(*args, **kwargs):
        d = real_open(*args, **kwargs)
        opened.append(d)
        return d

    def _boom(*_args, **_kwargs):
        raise RuntimeError("simulated export error")

    monkeypatch.setattr(pymupdf, "open", _tracking_open)
    monkeypatch.setattr(eng, "_apply_redactions_to_page", _boom)
    with pytest.raises(RuntimeError, match="simulated export error"):
        eng.build_final_pdf_bytes()
    assert len(opened) == 1
    assert opened[0].is_closed


def test_parse_page_ranges_normalizes_unicode_dashes():
    assert parse_page_ranges("1\u20133, 5, 7\u20148, 9\u221210", 10) == [
        (1, 3),
        (5, 5),
        (7, 8),
        (9, 10),
    ]


def test_split_falls_back_to_document_stem_for_blank_names():
    from app.core.document_ops import split_pdf_every_n

    sample = create_sample_pdf_bytes()
    assert split_pdf_by_ranges(sample, "1", ".pdf")[0][0] == "document_page_1.pdf"
    assert split_pdf_by_ranges(sample, "1", "   ")[0][0] == "document_page_1.pdf"
    assert split_pdf_every_n(sample, 1, ".PDF")[0][0] == "document_page_1.pdf"


def test_rotated_sticky_note_export_compensates_annot_offset(monkeypatch):
    from app.core.models import StickyNote

    doc = pymupdf.open()
    pg = doc.new_page(width=400, height=700)
    pg.set_rotation(90)
    raw = doc.tobytes()
    doc.close()

    orig_add = pymupdf.Page.add_text_annot

    def _shifted_add(self, point, text, icon="Note"):
        # Simulate PyMuPDF versions where rot=90 shifts annot rect by -16 in display X (+16 in unrot Y)
        shifted_pt = pymupdf.Point(point.x, point.y + 16.0) if (self.rotation % 360) == 90 else point
        return orig_add(self, shifted_pt, text, icon=icon)

    monkeypatch.setattr(pymupdf.Page, "add_text_annot", _shifted_add)

    eng = PDFDocumentEngine(raw, "rot_shift.pdf")
    eng.sticky_notes[0] = [StickyNote(page_idx=0, x=85.0, y=320.0, text="Shifted90")]
    out_bytes = eng.build_final_pdf_bytes()

    out_eng = PDFDocumentEngine(out_bytes, "rot_shift_out.pdf")
    notes = out_eng.sticky_notes.get(0, [])
    assert len(notes) == 1
    assert abs(notes[0].x - 85.0) < 2.0 and abs(notes[0].y - 320.0) < 2.0


def test_heal_pdf_text_preserves_literal_question_marks_in_urls_and_prose():
    assert heal_pdf_text("https://example.com/search?id=5&page=2") == "https://example.com/search?id=5&page=2"
    assert heal_pdf_text("Ready?and go! Wait?a moment.") == "Ready?and go! Wait?a moment."
    # Known broken '?' ligature words and strict replacement chars still heal
    assert heal_pdf_text("Implementa?on a?er o?en") == "Implementation after often"
    assert heal_pdf_text("par\ufffdon") == "partition"


def test_normalize_bates_config_handles_none_numeric_fields():
    from app.core.document_ops import normalize_bates_config

    cfg = normalize_bates_config({"start_number": None, "font_size": None, "prefix": None, "fmt": None})
    assert cfg == {
        "fmt": "Page {page} of {total}",
        "position": "bottom-center",
        "start_number": 1,
        "prefix": "",
        "font_size": 10,
        "color_hex": "#333333",
    }


def test_get_toc_clamps_out_of_range_page_indices(monkeypatch):
    from app.core.pdf_engine import create_sample_pdf_bytes

    eng = PDFDocumentEngine(create_sample_pdf_bytes(), "sample.pdf")
    doc = eng._get_preview_doc()
    monkeypatch.setattr(doc, "get_toc", lambda simple=True: [[1, "Before", 0], [1, "Past End", 99]])
    assert eng.get_toc() == [(1, "Before", 0), (1, "Past End", 1)]


def test_remove_in_place_edit_prunes_empty_page_dict():
    from app.core.models import TextEditOp
    from app.core.pdf_engine import create_blank_pdf_bytes

    eng = PDFDocumentEngine(create_blank_pdf_bytes(), "blank.pdf")
    op = TextEditOp(
        edit_id="e1",
        page_idx=0,
        orig_rect=(10, 10, 100, 30),
        target_rect=(10, 10, 100, 30),
        original_text="a",
        original_html="<p>a</p>",
        new_text="b",
        new_html="<p>b</p>",
        font_family="Calibri",
        font_size=12.0,
        color_hex="#000000",
        block_id="blk1",
    )
    eng.in_place_edits[0] = {"blk1": op}
    assert eng.remove_in_place_edit(0, "blk1") is op
    assert 0 not in eng.in_place_edits


def test_export_page_image_validates_format():
    from app.core.document_ops import export_page_image
    from app.core.pdf_engine import create_blank_pdf_bytes

    raw = create_blank_pdf_bytes()
    with pytest.raises(ValueError, match="Unsupported export image format"):
        export_page_image(raw, 0, fmt="webp")
    png_bytes = export_page_image(raw, 0, dpi=72, fmt=" PNG ")
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")


def test_split_pdf_every_n_validates_integer_argument():
    from app.core.document_ops import split_pdf_every_n
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    for bad in (0, -2, True, False, 1.5, "2"):
        with pytest.raises(ValueError, match="integer of 1 or greater"):
            split_pdf_every_n(raw, pages_per_file=bad)  # type: ignore[arg-type]
    assert len(split_pdf_every_n(raw, pages_per_file=1)) == 2


def test_export_page_image_rejects_bool_and_non_integer_dpi():
    from app.core.document_ops import export_page_image
    from app.core.pdf_engine import create_blank_pdf_bytes

    raw = create_blank_pdf_bytes()
    for bad in (0, -10, True, False, 72.5, "200"):
        with pytest.raises(ValueError, match="integer of 1 or greater"):
            export_page_image(raw, 0, dpi=bad)  # type: ignore[arg-type]


def test_apply_watermark_guards_non_finite_and_bool_params():
    from app.core.document_ops import apply_watermark
    from app.core.pdf_engine import create_blank_pdf_bytes

    raw = create_blank_pdf_bytes()
    out = apply_watermark(
        raw,
        text="SAFE",
        angle=float("nan"),  # type: ignore[arg-type]
        opacity=float("inf"),
        font_size=True,  # type: ignore[arg-type]
    )
    doc = pymupdf.open(stream=out, filetype="pdf")
    try:
        assert "SAFE" in doc[0].get_text("text")
    finally:
        doc.close()


def test_update_metadata_normalizes_none_to_empty_string():
    from app.core.document_ops import get_metadata, update_metadata
    from app.core.pdf_engine import create_blank_pdf_bytes

    raw = update_metadata(create_blank_pdf_bytes(), {"title": "Orig", "author": "Alice"})
    cleared = update_metadata(raw, {"title": None, "author": None})  # type: ignore[dict-item]
    meta = get_metadata(cleared)
    assert meta["title"] == ""
    assert meta["author"] == ""


def test_write_bytes_atomic_preserves_original_error_if_cleanup_fails(tmp_path, monkeypatch):
    import os
    from app.core.document_ops import write_bytes_atomic

    dest = tmp_path / "doc.pdf"
    dest.write_bytes(b"old")

    def _fail_replace(_src: str, _dst: str) -> None:
        raise OSError("replace failed")

    def _fail_remove(_path: str) -> None:
        raise OSError("remove failed")

    monkeypatch.setattr(os, "replace", _fail_replace)
    monkeypatch.setattr(os, "remove", _fail_remove)
    with pytest.raises(OSError, match="replace failed"):
        write_bytes_atomic(str(dest), b"new")
    assert dest.read_bytes() == b"old"


def test_parse_page_ranges_rejects_non_ascii_digits():
    from app.core.document_ops import parse_page_ranges

    with pytest.raises(ValueError, match="Invalid page range"):
        parse_page_ranges("\u0661-\u0662", 5)
    assert parse_page_ranges("1-2, 5", 5) == [(1, 2), (5, 5)]


def test_parse_page_ranges_rejects_bool_and_non_integer_total_pages():
    from app.core.document_ops import parse_page_ranges

    for bad in (0, -1, True, False, 2.5, "3"):
        with pytest.raises(ValueError, match="contains no pages"):
            parse_page_ranges("1", bad)  # type: ignore[arg-type]


def test_merge_pdfs_clamps_out_of_range_toc_entries(monkeypatch):
    from app.core.document_ops import merge_pdfs
    from app.core.pdf_engine import create_blank_pdf_bytes

    p1 = create_blank_pdf_bytes()
    p2 = create_blank_pdf_bytes()
    orig_get_toc = pymupdf.Document.get_toc

    calls = {"n": 0}

    def _fake_get_toc(self, simple=True):
        calls["n"] += 1
        if calls["n"] == 1:
            return [[1, "Past End", 99], [1, "Bad", "oops"]]
        return orig_get_toc(self, simple=simple)

    monkeypatch.setattr(pymupdf.Document, "get_toc", _fake_get_toc)
    merged = merge_pdfs([p1, p2])
    doc = pymupdf.open(stream=merged, filetype="pdf")
    try:
        assert doc.get_toc(simple=True) == [[1, "Past End", 1]]
    finally:
        doc.close()


def test_remap_toc_skips_malformed_entries():
    from app.core.document_ops import _remap_toc_for_page_range

    raw = [[1, "BadPage", "x"], ["y", "BadLvl", 1], [1, "Good", 2], [2]]
    assert _remap_toc_for_page_range(raw, 0, 2) == [[1, "Good", 2]]


def test_organize_pages_skips_malformed_toc_entries(monkeypatch):
    from app.core.document_ops import PageOp, organize_pages
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    monkeypatch.setattr(
        pymupdf.Document,
        "get_toc",
        lambda self, simple=True: [[1], [1, "Bad", "nope"], [1, "Valid", 2]],
    )
    out = organize_pages(raw, [PageOp(1), PageOp(0)])
    monkeypatch.undo()
    doc = pymupdf.open(stream=out, filetype="pdf")
    try:
        assert doc.get_toc(simple=True) == [[1, "Valid", 1]]
    finally:
        doc.close()


def test_normalize_bates_config_guards_bool_and_invalid_values():
    from app.core.document_ops import normalize_bates_config

    for bad_start, bad_size in ((True, False), ("abc", float("nan")), (float("inf"), "x")):
        cfg = normalize_bates_config({"start_number": bad_start, "font_size": bad_size})
        assert cfg["start_number"] == 1
        assert cfg["font_size"] == 10
    valid = normalize_bates_config({"start_number": 5, "font_size": 14})
    assert valid["start_number"] == 5 and valid["font_size"] == 14


def test_extract_signature_ink_bytes_guards_invalid_threshold():
    import io
    from PIL import Image, ImageDraw
    from app.core.signature import extract_signature_ink_bytes

    im = Image.new("RGB", (120, 60), (255, 255, 255))
    ImageDraw.Draw(im).line((10, 30, 110, 30), fill=(10, 10, 10), width=4)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    raw = buf.getvalue()

    for bad in (float("nan"), float("inf"), True, False, "bad"):
        out = extract_signature_ink_bytes(raw, remove_bg=True, threshold=bad)  # type: ignore[arg-type]
        assert out.startswith(b"\x89PNG\r\n\x1a\n")


def test_hex_to_rgb01_guards_non_string_inputs():
    from app.core.document_ops import _hex_to_rgb01

    for bad in (None, 123, ["ff0000"], {"color": "#fff"}):
        assert _hex_to_rgb01(bad) == (0.0, 0.0, 0.0)  # type: ignore[arg-type]
    assert _hex_to_rgb01("#ff0000") == (1.0, 0.0, 0.0)


def test_render_typed_signature_guards_non_string_args():
    from app.core.signature import render_typed_signature_png

    png = render_typed_signature_png(12345, color_hex=["bad"])  # type: ignore[arg-type]
    assert png.startswith(b"\x89PNG\r\n\x1a\n")


def test_clean_pdf_stem_guards_non_string():
    from app.core.document_ops import _clean_pdf_stem

    for bad in (None, 42, ["a.pdf"], {"name": "a"}):
        assert _clean_pdf_stem(bad) == "document"  # type: ignore[arg-type]
    assert _clean_pdf_stem("report.PDF") == "report"


def test_parse_page_ranges_guards_non_string():
    from app.core.document_ops import parse_page_ranges

    for bad in (None, 123, ["1-2"]):
        with pytest.raises(ValueError, match="Please enter page ranges"):
            parse_page_ranges(bad, 5)  # type: ignore[arg-type]


def test_format_bates_label_guards_non_string_args():
    from app.core.document_ops import format_bates_label

    assert format_bates_label(None, 2, 5, None) == "Page 2 of 5"  # type: ignore[arg-type]
    assert format_bates_label(123, 1, 3, 456) == "Page 1 of 3"  # type: ignore[arg-type]
    assert format_bates_label("   ", 2, 4, "  DOC-  ") == "DOC- Page 2 of 4"
    assert format_bates_label("{page}/{total}", 3, 10, "REF") == "REF 3/10"


def test_encrypt_pdf_aes256_guards_non_string_password():
    from app.core.document_ops import encrypt_pdf_aes256
    from app.core.pdf_engine import create_sample_pdf_bytes

    sample = create_sample_pdf_bytes()
    for bad in (None, 12345, "   ", ["pw"]):
        with pytest.raises(ValueError, match="non-empty password"):
            encrypt_pdf_aes256(sample, bad)  # type: ignore[arg-type]


def test_export_page_image_validates_page_idx_and_non_string_fmt():
    from app.core.document_ops import export_page_image
    from app.core.pdf_engine import create_sample_pdf_bytes

    sample = create_sample_pdf_bytes()
    for bad_idx in (True, False, 0.5, "0", None):
        with pytest.raises(ValueError, match="Page index must be an integer"):
            export_page_image(sample, bad_idx, dpi=72, fmt="png")  # type: ignore[arg-type]
    for bad_fmt in (None, 123, ["png"]):
        with pytest.raises(ValueError, match="Unsupported export image format"):
            export_page_image(sample, 0, dpi=72, fmt=bad_fmt)  # type: ignore[arg-type]


def test_heal_pdf_text_guards_non_string_inputs():
    from app.core.ligatures import heal_pdf_text

    assert heal_pdf_text(None) is None  # type: ignore[arg-type]
    assert heal_pdf_text(123) == 123  # type: ignore[arg-type]
    assert heal_pdf_text("") == ""
    assert heal_pdf_text("\ufb01le") == "file"


def test_engine_get_page_labels_reads_roman_and_prefix_labels():
    import pymupdf
    from app.core.pdf_engine import PDFDocumentEngine

    doc = pymupdf.open()
    try:
        for _ in range(4):
            doc.new_page()
        doc.set_page_labels(
            [
                {"startpage": 0, "style": "r", "firstpagenum": 1},
                {"startpage": 2, "prefix": "A-", "style": "D", "firstpagenum": 1},
            ]
        )
        raw = doc.tobytes()
    finally:
        doc.close()

    eng = PDFDocumentEngine(raw)
    assert eng.get_page_labels() == ["i", "ii", "A-1", "A-2"]


def test_engine_layers_list_and_toggle_visibility():
    import pymupdf
    from app.core.pdf_engine import PDFDocumentEngine

    doc = pymupdf.open()
    try:
        p = doc.new_page(width=200, height=200)
        oc_xref = doc.add_ocg("SecretLayer", on=True)
        p.draw_rect(pymupdf.Rect(10, 10, 100, 100), fill=(1, 0, 0), oc=oc_xref)
        raw = doc.tobytes()
    finally:
        doc.close()

    eng = PDFDocumentEngine(raw)
    layers = eng.get_layers()
    assert len(layers) == 1 and layers[0]["text"] == "SecretLayer" and layers[0]["on"] == 1
    assert eng.set_layer_visible(layers[0]["number"], False)
    assert eng.get_layers()[0]["on"] == 0
    assert eng.set_layer_visible(layers[0]["number"], True)
    assert eng.get_layers()[0]["on"] == 1


def test_attachments_add_list_extract_and_remove():
    from app.core.document_ops import add_attachment, extract_attachment, list_attachments, remove_attachment
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    assert list_attachments(raw) == []

    with_att = add_attachment(raw, "notes.txt", b"hello world", desc="Sample note")
    items = list_attachments(with_att)
    assert len(items) == 1 and items[0]["name"] == "notes.txt" and items[0]["desc"] == "Sample note"
    assert extract_attachment(with_att, "notes.txt") == b"hello world"

    # Replacing same name does not duplicate
    replaced = add_attachment(with_att, "notes.txt", b"updated")
    assert len(list_attachments(replaced)) == 1
    assert extract_attachment(replaced, "notes.txt") == b"updated"

    removed = remove_attachment(replaced, "notes.txt")
    assert list_attachments(removed) == []


def test_sanitize_pdf_strips_metadata_attachments_js_and_annots():
    import pymupdf
    from app.core.document_ops import add_attachment, get_metadata, list_attachments, sanitize_pdf

    doc = pymupdf.open()
    try:
        p = doc.new_page()
        p.insert_text((50, 50), "Keep me")
        p.add_text_annot((80, 80), "Hidden note")
        doc.set_metadata({"title": "Secret", "author": "Alice"})
        doc.xref_set_key(doc.pdf_catalog(), "OpenAction", "<</S/JavaScript/JS(app.alert(1))>>")
        raw = doc.tobytes()
    finally:
        doc.close()

    raw = add_attachment(raw, "secret.txt", b"top secret")
    clean, counts = sanitize_pdf(
        raw, strip_metadata=True, strip_attachments=True, strip_js=True, strip_annots=True
    )
    assert counts["metadata"] >= 2
    assert counts["attachments"] == 1
    assert counts["actions"] >= 1
    assert counts["annots"] == 1
    assert list_attachments(clean) == []
    meta = get_metadata(clean)
    assert not meta["title"] and not meta["author"]


def test_incremental_save_preserves_original_bytes_and_falls_back_on_redaction():
    from app.core.models import RedactionBox, StickyNote
    from app.core.pdf_engine import PDFDocumentEngine, create_sample_pdf_bytes

    orig = create_sample_pdf_bytes()
    eng = PDFDocumentEngine(orig)
    eng.sticky_notes.setdefault(0, []).append(StickyNote(page_idx=0, x=50, y=50, text="Append me"))
    inc_bytes, used_inc = eng.build_incremental_pdf_bytes()
    assert used_inc is True
    assert inc_bytes.startswith(orig)
    reopened = PDFDocumentEngine(inc_bytes)
    assert any(n.text == "Append me" for n in reopened.sticky_notes.get(0, []))

    eng.redactions.setdefault(0, []).append(RedactionBox(page_idx=0, rect=(10, 10, 80, 40)))
    rewritten, used_inc2 = eng.build_incremental_pdf_bytes()
    assert used_inc2 is False
    assert len(rewritten) > 0


def test_optimize_pdf_returns_valid_pdf_and_sizes():
    from app.core.document_ops import optimize_pdf
    from app.core.pdf_engine import PDFDocumentEngine, create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    opt, orig_sz, opt_sz = optimize_pdf(raw, image_dpi=120, jpeg_quality=70, garbage=4)
    assert orig_sz == len(raw)
    assert opt_sz == len(opt) and opt_sz > 0
    eng = PDFDocumentEngine(opt)
    assert eng.page_count == 2


def test_add_attachment_guards_invalid_args():
    from app.core.document_ops import add_attachment, list_attachments
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    for bad_name in (None, 123, "   "):
        with pytest.raises(ValueError, match="filename cannot be empty"):
            add_attachment(raw, bad_name, b"x")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="must be bytes"):
        add_attachment(raw, "a.txt", "not-bytes")  # type: ignore[arg-type]
    out = add_attachment(raw, "a.txt", bytearray(b"ok"), desc=123)  # type: ignore[arg-type]
    assert list_attachments(out)[0]["desc"] == ""


def test_extract_and_remove_attachment_guard_non_string_name():
    from app.core.document_ops import extract_attachment, remove_attachment
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    for bad in (None, 123, ""):
        with pytest.raises(KeyError, match="Attachment not found"):
            extract_attachment(raw, bad)  # type: ignore[arg-type]
        assert remove_attachment(raw, bad) is raw  # type: ignore[arg-type]


def test_optimize_pdf_guards_invalid_numeric_params():
    from app.core.document_ops import optimize_pdf
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    for bad in (None, True, False, "bad", float("nan"), float("inf")):
        out, orig_sz, opt_sz = optimize_pdf(
            raw, image_dpi=bad, jpeg_quality=bad, garbage=bad  # type: ignore[arg-type]
        )
        assert orig_sz == len(raw) and opt_sz == len(out) and opt_sz > 0


def test_list_attachments_guards_invalid_size_metadata(monkeypatch):
    import pymupdf
    from app.core.document_ops import add_attachment, list_attachments
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = add_attachment(create_sample_pdf_bytes(), "bad.txt", b"data")
    orig_info = pymupdf.Document.embfile_info

    def _bad_info(self, name):
        return {"size": "not-a-num", "length": True, "description": "d"}

    monkeypatch.setattr(pymupdf.Document, "embfile_info", _bad_info)
    try:
        items = list_attachments(raw)
        assert items == [{"name": "bad.txt", "size": 0, "desc": "d"}]
    finally:
        monkeypatch.setattr(pymupdf.Document, "embfile_info", orig_info)


def test_normalize_bates_config_guards_non_dict_input():
    from app.core.document_ops import normalize_bates_config

    for bad in (None, "bad", 123, ["a"]):
        assert normalize_bates_config(bad) is None  # type: ignore[arg-type]


def test_update_metadata_guards_non_dict_meta():
    from app.core.document_ops import update_metadata
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    for bad in (None, "invalid", 123, ["title"]):
        assert update_metadata(raw, bad) is raw  # type: ignore[arg-type]


def test_ensure_annotation_appearance_streams_generates_ap():
    import pymupdf
    from app.core.models import StickyNote
    from app.core.pdf_engine import (
        PDFDocumentEngine,
        create_sample_pdf_bytes,
        ensure_annotation_appearance_streams,
    )

    eng = PDFDocumentEngine(create_sample_pdf_bytes())
    eng.sticky_notes[0] = [StickyNote(page_idx=0, x=60, y=60, text="AP check")]
    out = eng.build_final_pdf_bytes()
    doc = pymupdf.open(stream=out, filetype="pdf")
    try:
        annots = list(doc[0].annots() or [])
        assert len(annots) == 1
        kind, _val = doc.xref_get_key(annots[0].xref, "AP/N")
        assert kind != "null"
        assert ensure_annotation_appearance_streams(doc) == 0
    finally:
        doc.close()


def test_set_toc_entries_normalizes_levels_and_bounds():
    import pymupdf
    from app.core.document_ops import set_toc_entries
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    out = set_toc_entries(raw, [[5, "Intro", 0], [4, "Sub", 99], [2, "Chap 2", 2]])
    doc = pymupdf.open(stream=out, filetype="pdf")
    try:
        assert doc.get_toc(simple=True) == [[1, "Intro", 1], [2, "Sub", 2], [2, "Chap 2", 2]]
    finally:
        doc.close()


def test_crop_pages_applies_margins_and_resets():
    import pymupdf
    from app.core.document_ops import crop_pages
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    cropped = crop_pages(raw, left=20, top=30, right=20, bottom=30, page_indices=[0])
    d = pymupdf.open(stream=cropped, filetype="pdf")
    try:
        assert abs(d[0].cropbox.width - (d[0].mediabox.width - 40)) < 1.0
        assert abs(d[0].cropbox.height - (d[0].mediabox.height - 60)) < 1.0
        assert abs(d[1].cropbox.width - d[1].mediabox.width) < 1.0
    finally:
        d.close()

    reset = crop_pages(cropped, reset=True, page_indices=[0])
    d2 = pymupdf.open(stream=reset, filetype="pdf")
    try:
        assert abs(d2[0].cropbox.width - d2[0].mediabox.width) < 1.0
    finally:
        d2.close()


def test_get_and_set_page_boxes_roundtrip():
    from app.core.document_ops import get_page_boxes, set_page_box
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    boxes = get_page_boxes(raw, 0)
    assert set(boxes) == {"MediaBox", "CropBox", "BleedBox", "TrimBox", "ArtBox"}

    updated = set_page_box(raw, "TrimBox", (10, 15, 500, 700), page_indices=[0])
    boxes2 = get_page_boxes(updated, 0)
    assert boxes2["TrimBox"] == (10.0, 15.0, 500.0, 700.0)
    with pytest.raises(ValueError, match="Unsupported page box"):
        set_page_box(raw, "InvalidBox", (0, 0, 100, 100))


def test_resize_pages_scales_to_preset_and_custom():
    import pymupdf
    from app.core.document_ops import PAGE_SIZE_PRESETS, resize_pages
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    lw, lh = PAGE_SIZE_PRESETS["Letter"]
    out = resize_pages(raw, lw, lh, page_indices=[0])
    d = pymupdf.open(stream=out, filetype="pdf")
    try:
        assert abs(d[0].rect.width - lw) < 0.5 and abs(d[0].rect.height - lh) < 0.5
        assert len(d) == 2
    finally:
        d.close()


def test_impose_pages_2up_4up_and_booklet():
    import pymupdf
    from app.core.document_ops import impose_pages

    d_src = pymupdf.open()
    try:
        for i in range(5):
            p = d_src.new_page(width=200, height=300)
            p.insert_text((20, 40), f"P{i + 1}")
        raw = d_src.tobytes()
    finally:
        d_src.close()

    assert impose_pages(raw, "none") is raw
    for mode, expected_pages in (("2up", 3), ("4up", 2), ("booklet", 4)):
        out = impose_pages(raw, mode)
        d = pymupdf.open(stream=out, filetype="pdf")
        try:
            assert len(d) == expected_pages
        finally:
            d.close()


def test_export_and_import_form_data_json_fdf_xfdf():
    import pymupdf
    from app.core.document_ops import export_form_data, import_form_data

    d = pymupdf.open()
    try:
        p = d.new_page()
        w = pymupdf.Widget()
        w.field_name = "FullName"
        w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        w.rect = pymupdf.Rect(50, 50, 220, 75)
        w.field_value = "Ada Lovelace"
        p.add_widget(w)
        raw = d.tobytes()
    finally:
        d.close()

    for fmt in ("json", "fdf", "xfdf"):
        exported = export_form_data(raw, fmt=fmt)
        assert b"Ada Lovelace" in exported
        # Clear then import back
        d2 = pymupdf.open(stream=raw, filetype="pdf")
        try:
            for wd in d2[0].widgets():
                wd.field_value = ""
                wd.update()
            cleared = d2.tobytes()
        finally:
            d2.close()
        imported, cnt = import_form_data(cleared, exported, fmt=fmt)
        assert cnt == 1
        d3 = pymupdf.open(stream=imported, filetype="pdf")
        try:
            assert list(d3[0].widgets())[0].field_value == "Ada Lovelace"
        finally:
            d3.close()


def test_form_field_details_and_update_properties():
    import pymupdf
    from app.core.document_ops import get_form_field_details, update_form_field_properties

    d = pymupdf.open()
    try:
        p = d.new_page()
        w = pymupdf.Widget()
        w.field_name = "Email"
        w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        w.rect = pymupdf.Rect(50, 50, 220, 75)
        w.field_value = "a@b.com"
        p.add_widget(w)
        raw = d.tobytes()
    finally:
        d.close()

    details = get_form_field_details(raw)
    assert len(details) == 1 and details[0]["name"] == "Email"
    updated = update_form_field_properties(
        raw, 0, "Email", tooltip="Work Email", required=True, read_only=False, max_len=64
    )
    after = get_form_field_details(updated)[0]
    assert after["tooltip"] == "Work Email"
    assert after["required"] is True
    assert after["max_len"] == 64


def test_sticky_note_status_and_replies_roundtrip_on_save():
    from app.core.models import StickyNote
    from app.core.pdf_engine import PDFDocumentEngine, create_sample_pdf_bytes

    eng = PDFDocumentEngine(create_sample_pdf_bytes())
    eng.sticky_notes[0] = [
        StickyNote(
            page_idx=0,
            x=70,
            y=90,
            text="Main note",
            author="Alice",
            status="Completed",
            replies=[{"author": "Bob", "text": "Confirmed!", "timestamp": "2026-12-27 00:00"}],
        )
    ]
    saved = eng.build_final_pdf_bytes()
    reopened = PDFDocumentEngine(saved)
    notes = reopened.sticky_notes.get(0, [])
    assert len(notes) == 1
    assert notes[0].status == "Completed"
    assert len(notes[0].replies) == 1
    assert notes[0].replies[0]["text"] == "Confirmed!"


def test_set_page_box_guards_invalid_rect_coords():
    from app.core.document_ops import set_page_box
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    for bad in (None, (0, 0, 100), (0, 0, float("nan"), 100), (0, 0, float("inf"), 100), (True, 0, 100, 100), ("a", 0, 100, 100)):
        with pytest.raises(ValueError, match="Page box"):
            set_page_box(raw, "TrimBox", bad)  # type: ignore[arg-type]


def test_update_form_field_properties_guards_page_idx_and_max_len():
    import pymupdf
    from app.core.document_ops import get_form_field_details, update_form_field_properties

    d = pymupdf.open()
    try:
        p = d.new_page()
        w = pymupdf.Widget()
        w.field_name = "Name"
        w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        w.rect = pymupdf.Rect(50, 50, 200, 75)
        p.add_widget(w)
        raw = d.tobytes()
    finally:
        d.close()

    assert update_form_field_properties(raw, True, "Name", tooltip="x") is raw  # type: ignore[arg-type]
    assert update_form_field_properties(raw, "0", "Name", tooltip="x") is raw  # type: ignore[arg-type]
    out = update_form_field_properties(raw, 0, "Name", max_len=float("nan"))  # type: ignore[arg-type]
    assert get_form_field_details(out)[0]["max_len"] == 0


def test_import_form_data_guards_non_bytes():
    from app.core.document_ops import import_form_data
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    for bad in (None, "{}", 123):
        with pytest.raises(ValueError, match="must be bytes"):
            import_form_data(raw, bad, fmt="json")  # type: ignore[arg-type]


def test_get_page_boxes_guards_invalid_page_idx():
    from app.core.document_ops import get_page_boxes
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    base = get_page_boxes(raw, 0)
    for bad in (True, False, "0", None):
        assert get_page_boxes(raw, bad) == base  # type: ignore[arg-type]


def test_impose_pages_rejects_non_string_mode():
    from app.core.document_ops import impose_pages
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    for bad in (None, 123, ["2up"]):
        with pytest.raises(ValueError, match="Unsupported imposition mode"):
            impose_pages(raw, bad)  # type: ignore[arg-type]


def test_resize_pages_guards_non_numeric_dimensions():
    from app.core.document_ops import resize_pages
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    for bad in (None, "wide", float("nan"), 10):
        with pytest.raises(ValueError, match="Target page dimensions"):
            resize_pages(raw, bad, 500)  # type: ignore[arg-type]


def test_fdf_escapes_and_unescapes_multiline_values():
    from app.core.document_ops import _escape_pdf_str, _unescape_pdf_str

    raw = "Line 1\nLine (2)\r\nPath\\File"
    esc = _escape_pdf_str(raw)
    assert "\n" not in esc and "\r" not in esc
    assert _unescape_pdf_str(esc) == raw


def test_add_form_field_creates_multiple_widget_types():
    from app.core.document_ops import add_form_field, get_form_field_details
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    raw = add_form_field(raw, 0, "text", "UserName", (50, 50, 200, 75), value="Ada")
    raw = add_form_field(raw, 0, "checkbox", "Agree", (50, 90, 70, 110), value="Yes")
    raw = add_form_field(raw, 0, "dropdown", "Role", (50, 120, 200, 145), choices=["Admin", "User"])
    raw = add_form_field(raw, 0, "signature", "Sig1", (50, 160, 220, 210))
    names = {f["name"] for f in get_form_field_details(raw)}
    assert names == {"UserName", "Agree", "Role", "Sig1"}


def test_reset_form_fields_and_find_missing_required():
    from app.core.document_ops import (
        add_form_field,
        find_missing_required_fields,
        get_form_field_details,
        reset_form_fields,
        update_form_field_properties,
    )
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    raw = add_form_field(raw, 0, "text", "ReqField", (50, 50, 200, 75), value="Filled")
    raw = update_form_field_properties(raw, 0, "ReqField", required=True)
    assert find_missing_required_fields(raw) == []

    cleared, cnt = reset_form_fields(raw)
    assert cnt == 1
    assert get_form_field_details(cleared)[0]["value"] == ""
    missing = find_missing_required_fields(cleared)
    assert len(missing) == 1 and missing[0]["name"] == "ReqField"


def test_search_and_redact_pdf_removes_plain_and_regex_matches():
    import pymupdf
    from app.core.document_ops import REDACTION_PATTERN_PRESETS, search_and_redact_pdf

    d = pymupdf.open()
    try:
        p = d.new_page()
        p.insert_text((50, 60), "Contact secret@example.com or keep public info")
        raw = d.tobytes()
    finally:
        d.close()

    out, hits = search_and_redact_pdf(raw, REDACTION_PATTERN_PRESETS["Email"], is_regex=True)
    assert hits == 1
    d2 = pymupdf.open(stream=out, filetype="pdf")
    try:
        txt = d2[0].get_text("text")
        assert "secret@example.com" not in txt
        assert "public" in txt
    finally:
        d2.close()


def test_inspect_digital_signatures_detects_unsigned_and_signed_fields():
    import pymupdf
    from app.core.document_ops import add_form_field, inspect_digital_signatures
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = add_form_field(create_sample_pdf_bytes(), 0, "signature", "ApprovalSig", (40, 40, 200, 90))
    sigs = inspect_digital_signatures(raw)
    assert len(sigs) == 1
    assert sigs[0]["field_name"] == "ApprovalSig"
    assert sigs[0]["signed"] is False

    d = pymupdf.open(stream=raw, filetype="pdf")
    try:
        w = next(d[0].widgets())
        sig_xref = d.get_new_xref()
        d.update_object(
            sig_xref,
            "<</Type/Sig/Filter/Adobe.PPKLite/Name(Ada Lovelace)/Reason(Approved)/M(D:20261227)/ByteRange[0 10 20 30]>>",
        )
        d.xref_set_key(w.xref, "V", f"{sig_xref} 0 R")
        signed_bytes = d.tobytes()
    finally:
        d.close()

    sigs2 = inspect_digital_signatures(signed_bytes)
    assert sigs2[0]["signed"] is True
    assert sigs2[0]["signer"] == "Ada Lovelace"
    assert sigs2[0]["reason"] == "Approved"
    assert sigs2[0]["byte_range"] == [0, 10, 20, 30]


def test_sign_pdf_pkcs12_validates_inputs_and_optional_backend():
    from app.core.document_ops import is_pkcs12_signing_available, sign_pdf_pkcs12
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    with pytest.raises(ValueError, match="cannot be empty"):
        sign_pdf_pkcs12(raw, b"", "pw")
    with pytest.raises(ValueError, match="must be a string"):
        sign_pdf_pkcs12(raw, b"dummy", None)  # type: ignore[arg-type]
    if not is_pkcs12_signing_available():
        with pytest.raises(RuntimeError, match="pyhanko"):
            sign_pdf_pkcs12(raw, b"dummy", "pw")


def test_inspect_security_and_unlock_pdf_roundtrip():
    from app.core.document_ops import encrypt_pdf_aes256, inspect_security, unlock_pdf
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    assert inspect_security(raw)["is_encrypted"] is False

    enc = encrypt_pdf_aes256(raw, "s3cr3t", allow_print=True, allow_copy=False)
    info_locked = inspect_security(enc)
    assert info_locked["is_encrypted"] is True and info_locked["needs_pass"] is True

    info_auth = inspect_security(enc, password="s3cr3t")
    assert info_auth["needs_pass"] is False
    assert info_auth["is_encrypted"] is True
    assert info_auth["allow_print"] is True
    assert info_auth["allow_copy"] is False

    with pytest.raises(ValueError, match="Incorrect password"):
        unlock_pdf(enc, "wrong")
    unlocked = unlock_pdf(enc, "s3cr3t")
    assert inspect_security(unlocked)["is_encrypted"] is False


def test_compare_pdfs_detects_identical_and_modified_pages():
    import pymupdf
    from app.core.document_ops import compare_pdfs

    d1 = pymupdf.open()
    d2 = pymupdf.open()
    try:
        d1.new_page().insert_text((50, 60), "Alpha version")
        d1.new_page().insert_text((50, 60), "Unchanged page")
        d2.new_page().insert_text((50, 60), "Beta version")
        d2.new_page().insert_text((50, 60), "Unchanged page")
        b1, b2 = d1.tobytes(), d2.tobytes()
    finally:
        d2.close()
        d1.close()

    assert compare_pdfs(b1, b1)["changed_pages"] == []
    rep = compare_pdfs(b1, b2)
    assert rep["changed_pages"] == [0]
    assert rep["page_diffs"][0]["text_changed"] is True
    assert rep["page_diffs"][0]["visual_diff_ratio"] > 0.0
    assert "-Alpha version" in rep["page_diffs"][0]["text_diff"]
    assert "+Beta version" in rep["page_diffs"][0]["text_diff"]


def test_detect_image_only_pages_and_ocr_guard():
    import io
    import pymupdf
    from PIL import Image
    from app.core.document_ops import (
        detect_image_only_pages,
        is_tesseract_available,
        ocr_pdf_tesseract,
    )

    img_buf = io.BytesIO()
    Image.new("RGB", (64, 64), (255, 255, 255)).save(img_buf, format="PNG")
    d = pymupdf.open()
    try:
        d.new_page().insert_text((50, 50), "Selectable text")
        d.new_page().insert_image(pymupdf.Rect(10, 10, 110, 110), stream=img_buf.getvalue())
        raw = d.tobytes()
    finally:
        d.close()

    assert detect_image_only_pages(raw) == [1]
    if not is_tesseract_available():
        with pytest.raises(RuntimeError, match="Tesseract"):
            ocr_pdf_tesseract(raw)


def test_calibrated_measurements_and_csv_export():
    from app.core.document_ops import (
        export_measurements_csv,
        measure_distance,
        measure_polygon_area,
        measure_polyline_perimeter,
    )
    from app.core.models import MeasurementItem

    scale = 10.0 / 72.0  # 1 in (72 pt) = 10 ft
    assert abs(measure_distance((0, 0), (72, 0), scale) - 10.0) < 1e-6
    rect = [(0, 0), (72, 0), (72, 144), (0, 144)]
    assert abs(measure_polyline_perimeter(rect, scale, closed=True) - 60.0) < 1e-6
    assert abs(measure_polygon_area(rect, scale) - 200.0) < 1e-6

    csv_text = export_measurements_csv(
        [
            MeasurementItem(page_idx=0, kind="distance", points=[(0, 0), (72, 0)], scale_units_per_pt=scale, unit="ft", label="Wall"),
            MeasurementItem(page_idx=0, kind="area", points=rect, scale_units_per_pt=scale, unit="ft", label="Room"),
        ]
    )
    assert "page,kind,label,value,unit" in csv_text
    assert "1,distance,Wall,10.0000,ft" in csv_text
    assert "1,area,Room,200.0000,ft^2" in csv_text


def test_cli_inspect_search_metadata_and_sanitize(tmp_path, capsys):
    import json
    from app.cli import main as cli_main
    from app.core.pdf_engine import create_sample_pdf_bytes

    pdf_path = tmp_path / "sample.pdf"
    pdf_path.write_bytes(create_sample_pdf_bytes())

    assert cli_main(["inspect", str(pdf_path), "--json"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["metadata"]["pageCount"] == 2

    out_pdf = tmp_path / "meta.pdf"
    assert cli_main(["metadata", str(pdf_path), "--title", "CLI Title", "-o", str(out_pdf), "--json"]) == 0
    meta = json.loads(capsys.readouterr().out)
    assert meta["title"] == "CLI Title"

    san_pdf = tmp_path / "san.pdf"
    assert cli_main(["sanitize", str(out_pdf), str(san_pdf)]) == 0
    assert san_pdf.exists() and san_pdf.stat().st_size > 0


def test_add_form_field_guards_invalid_rect():
    from app.core.document_ops import add_form_field
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    for bad in (
        None,
        (0, 0, 50),
        (True, 0, 50, 50),
        (0, 0, float("nan"), 50),
        (0, 0, float("inf"), 50),
        ("a", 0, 50, 50),
        (10, 10, 12, 12),
    ):
        with pytest.raises(ValueError, match="Form field rect"):
            add_form_field(raw, 0, "text", "F1", bad)  # type: ignore[arg-type]


def test_measurements_validate_positive_finite_scale():
    from app.core.document_ops import measure_distance, measure_polygon_area, measure_polyline_perimeter

    for bad in (None, True, 0, -1.0, float("nan"), float("inf"), "bad"):
        with pytest.raises(ValueError, match="positive finite number"):
            measure_distance((0, 0), (10, 0), bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="positive finite number"):
            measure_polyline_perimeter([(0, 0), (10, 0)], bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="positive finite number"):
            measure_polygon_area([(0, 0), (10, 0), (0, 10)], bad)  # type: ignore[arg-type]


def test_search_and_redact_matches_multi_word_regex():
    import pymupdf
    from app.core.document_ops import REDACTION_PATTERN_PRESETS, search_and_redact_pdf

    d = pymupdf.open()
    try:
        d.new_page().insert_text((50, 60), "Card 4111 2222 3333 4444 keep other")
        raw = d.tobytes()
    finally:
        d.close()

    out, hits = search_and_redact_pdf(raw, REDACTION_PATTERN_PRESETS["Credit Card"], is_regex=True)
    assert hits == 1
    d2 = pymupdf.open(stream=out, filetype="pdf")
    try:
        txt = d2[0].get_text("text")
        assert "4111" not in txt and "4444" not in txt
        assert "keep other" in txt
    finally:
        d2.close()


def test_compare_pdfs_guards_non_bytes_and_closes_on_error():
    from app.core.document_ops import compare_pdfs
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    with pytest.raises(ValueError, match="must be bytes"):
        compare_pdfs(None, raw)  # type: ignore[arg-type]
    with pytest.raises(Exception):
        compare_pdfs(raw, b"not-a-pdf")


def test_ocr_pdf_tesseract_reuses_open_doc(monkeypatch):
    from app.core import document_ops
    from app.core.pdf_engine import create_sample_pdf_bytes

    monkeypatch.setattr(document_ops, "is_tesseract_available", lambda: True)
    called_detect: list[int] = []
    monkeypatch.setattr(document_ops, "detect_image_only_pages", lambda _b: (called_detect.append(1), [])[1])
    out, cnt = document_ops.ocr_pdf_tesseract(create_sample_pdf_bytes())
    assert cnt == 0 and len(out) > 0 and called_detect == []


def test_reset_form_fields_preserves_signature_widgets():
    import pymupdf
    from app.core.document_ops import add_form_field, inspect_digital_signatures, reset_form_fields
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = add_form_field(create_sample_pdf_bytes(), 0, "signature", "Sig1", (40, 40, 200, 90))
    raw = add_form_field(raw, 0, "text", "Note", (40, 110, 200, 135), value="hi")
    d = pymupdf.open(stream=raw, filetype="pdf")
    try:
        for w in d[0].widgets():
            if w.field_type == pymupdf.PDF_WIDGET_TYPE_SIGNATURE:
                sx = d.get_new_xref()
                d.update_object(sx, "<</Type/Sig/Name(Signer)/ByteRange[0 1 2 3]>>")
                d.xref_set_key(w.xref, "V", f"{sx} 0 R")
        raw = d.tobytes()
    finally:
        d.close()
    after, cnt = reset_form_fields(raw)
    assert cnt == 1
    assert inspect_digital_signatures(after)[0]["signed"] is True


def test_unlock_pdf_allows_unencrypted_with_none_password():
    from app.core.document_ops import inspect_security, unlock_pdf
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    out = unlock_pdf(raw, None)  # type: ignore[arg-type]
    assert inspect_security(out)["is_encrypted"] is False


def test_cli_export_images_validates_format_and_dpi_before_mkdir(tmp_path):
    from app.cli import main as cli_main
    from app.core.pdf_engine import create_sample_pdf_bytes

    pdf_path = tmp_path / "sample.pdf"
    pdf_path.write_bytes(create_sample_pdf_bytes())
    out_dir = tmp_path / "imgs"

    with pytest.raises(ValueError, match="Unsupported export image format"):
        cli_main(["export-images", str(pdf_path), str(out_dir), "--fmt", "bmp"])
    assert not out_dir.exists()

    with pytest.raises(ValueError, match="DPI"):
        cli_main(["export-images", str(pdf_path), str(out_dir), "--dpi", "0"])
    assert not out_dir.exists()


def test_inspect_digital_signatures_handles_inline_dict():
    import pymupdf
    from app.core.document_ops import add_form_field, inspect_digital_signatures
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = add_form_field(create_sample_pdf_bytes(), 0, "signature", "InlineSig", (40, 40, 200, 90))
    d = pymupdf.open(stream=raw, filetype="pdf")
    try:
        w = next(d[0].widgets())
        d.xref_set_key(
            w.xref,
            "V",
            "<</Type/Sig/Name(Inline Signer)/Reason(Check)/M(D:20261229)/ByteRange[0 5 10 15]>>",
        )
        signed = d.tobytes()
    finally:
        d.close()

    info = inspect_digital_signatures(signed)[0]
    assert info["signed"] is True
    assert info["signer"] == "Inline Signer"
    assert info["reason"] == "Check"
    assert info["byte_range"] == [0, 5, 10, 15]


def test_automation_tool_registry_lists_and_executes(tmp_path):
    from app.core.automation import execute_tool, list_tools
    from app.core.pdf_engine import create_sample_pdf_bytes

    pdf_path = tmp_path / "doc.pdf"
    pdf_path.write_bytes(create_sample_pdf_bytes())

    names = {t["name"] for t in list_tools()}
    assert {"pdf_inspect", "pdf_search", "pdf_export_text", "pdf_sanitize", "pdf_redact"} <= names

    res = execute_tool("pdf_inspect", {"pdf": str(pdf_path)})
    assert res["metadata"]["pageCount"] == 2

    with pytest.raises(KeyError, match="Unknown automation tool"):
        execute_tool("nonexistent", {})
    with pytest.raises(ValueError, match="Missing required argument"):
        execute_tool("pdf_inspect", {})


def test_mcp_server_protocol_initialize_list_and_call(tmp_path):
    import json
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.mcp_server import handle_request

    pdf_path = tmp_path / "mcp.pdf"
    pdf_path.write_bytes(create_sample_pdf_bytes())

    init = handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init is not None and init["result"]["serverInfo"]["name"] == "personal-pdf-suite"
    assert handle_request({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    listed = handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert listed is not None and len(listed["result"]["tools"]) >= 8

    called = handle_request(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "pdf_inspect", "arguments": {"pdf": str(pdf_path)}},
        }
    )
    assert called is not None and called["result"]["isError"] is False
    data = json.loads(called["result"]["content"][0]["text"])
    assert data["metadata"]["pageCount"] == 2

    bad = handle_request(
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "missing", "arguments": {}}}
    )
    assert bad is not None and bad["result"]["isError"] is True


def test_cli_extended_subcommands(tmp_path, capsys):
    import json
    from app.cli import main as cli_main
    from app.core.pdf_engine import create_sample_pdf_bytes

    pdf_a = tmp_path / "a.pdf"
    pdf_a.write_bytes(create_sample_pdf_bytes())
    resized = tmp_path / "resized.pdf"
    imposed = tmp_path / "imposed.pdf"

    assert cli_main(["security", str(pdf_a), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["is_encrypted"] is False

    assert cli_main(["signatures", str(pdf_a), "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []

    assert cli_main(["ocr-detect", str(pdf_a), "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []

    assert cli_main(["resize", str(pdf_a), "Letter", str(resized)]) == 0
    assert cli_main(["impose", str(resized), "2up", str(imposed)]) == 0
    assert imposed.exists() and imposed.stat().st_size > 0

    assert cli_main(["compare", str(pdf_a), str(pdf_a), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["changed_pages"] == []

























def test_automation_validates_required_strings_and_optimize_ints(tmp_path):
    from app.core.automation import execute_tool
    from app.core.pdf_engine import create_sample_pdf_bytes

    pdf_path = tmp_path / "doc.pdf"
    out_path = tmp_path / "out.pdf"
    pdf_path.write_bytes(create_sample_pdf_bytes())

    with pytest.raises(ValueError, match="non-empty string"):
        execute_tool("pdf_inspect", {"pdf": "   "})
    with pytest.raises(ValueError, match="non-empty string"):
        execute_tool("pdf_inspect", {"pdf": 123})
    with pytest.raises(ValueError, match="must be an integer"):
        execute_tool("pdf_optimize", {"pdf": str(pdf_path), "out_pdf": str(out_path), "dpi": True})
    with pytest.raises(ValueError, match="must be an integer"):
        execute_tool("pdf_optimize", {"pdf": str(pdf_path), "out_pdf": str(out_path), "quality": "high"})


def test_automation_search_closes_engine(tmp_path, monkeypatch):
    import pymupdf
    from app.core import automation

    pdf_path = tmp_path / "srch.pdf"
    d = pymupdf.open()
    try:
        d.new_page().insert_text((50, 60), "Needle token")
        pdf_path.write_bytes(d.tobytes())
    finally:
        d.close()
    closed: list[bool] = []
    orig_close = automation.PDFDocumentEngine.close

    def _spy_close(self):
        closed.append(True)
        return orig_close(self)

    monkeypatch.setattr(automation.PDFDocumentEngine, "close", _spy_close)
    res = automation.execute_tool("pdf_search", {"pdf": str(pdf_path), "query": "Needle"})
    assert res["count"] == 1
    assert closed == [True]


def test_mcp_server_rejects_invalid_jsonrpc_and_method():
    from app.mcp_server import handle_request

    r1 = handle_request({"jsonrpc": "1.0", "id": 1, "method": "ping"})
    assert r1 is not None and r1["error"]["code"] == -32600
    r2 = handle_request({"jsonrpc": "2.0", "id": True, "method": "ping"})
    assert r2 is not None and r2["error"]["code"] == -32600
    r3 = handle_request({"jsonrpc": "2.0", "id": 2})
    assert r3 is not None and r3["error"]["code"] == -32600
    r4 = handle_request({"jsonrpc": "2.0", "id": 3, "method": ""})
    assert r4 is not None and r4["error"]["code"] == -32600


def test_cli_split_validates_range_before_mkdir(tmp_path):
    from app.cli import main as cli_main
    from app.core.pdf_engine import create_sample_pdf_bytes

    pdf_path = tmp_path / "s.pdf"
    pdf_path.write_bytes(create_sample_pdf_bytes())
    out_dir = tmp_path / "split_out"
    with pytest.raises(ValueError):
        cli_main(["split", str(pdf_path), "99-100", str(out_dir)])
    assert not out_dir.exists()


def test_inspect_digital_signatures_rejects_overlapping_or_nonzero_byterange():
    import pymupdf
    from app.core.document_ops import add_form_field, inspect_digital_signatures
    from app.core.pdf_engine import create_sample_pdf_bytes

    for br in ("[10 5 20 100]", "[0 50 40 100]"):
        raw = add_form_field(create_sample_pdf_bytes(), 0, "signature", "BadSig", (40, 40, 200, 90))
        d = pymupdf.open(stream=raw, filetype="pdf")
        try:
            w = next(d[0].widgets())
            d.xref_set_key(w.xref, "V", f"<</Type/Sig/Name(Tester)/ByteRange{br}>>")
            signed = d.tobytes()
        finally:
            d.close()
        info = inspect_digital_signatures(signed)[0]
        assert info["covers_full_file"] is False


def test_cli_compare_reports_one_based_pages(tmp_path, capsys):
    import pymupdf
    from app.cli import main as cli_main

    pa = tmp_path / "a.pdf"
    pb = tmp_path / "b.pdf"
    da, db = pymupdf.open(), pymupdf.open()
    try:
        da.new_page().insert_text((50, 60), "alpha")
        db.new_page().insert_text((50, 60), "beta")
        pa.write_bytes(da.tobytes())
        pb.write_bytes(db.tobytes())
    finally:
        da.close()
        db.close()

    assert cli_main(["compare", str(pa), str(pb)]) == 0
    assert "Changed pages: [1]" in capsys.readouterr().out


def test_find_missing_required_allows_literal_off_text():
    from app.core.document_ops import (
        add_form_field,
        find_missing_required_fields,
        update_form_field_properties,
    )
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = add_form_field(create_sample_pdf_bytes(), 0, "text", "StatusText", (40, 40, 200, 65), value="Off")
    raw = update_form_field_properties(raw, 0, "StatusText", required=True)
    assert find_missing_required_fields(raw) == []


def test_measurements_validate_point_coords_and_csv_scale():
    from app.core.document_ops import export_measurements_csv, measure_distance, measure_polygon_area
    from app.core.models import MeasurementItem

    for bad_pt in (None, (0,), (True, 0), (float("nan"), 0), (float("inf"), 1), ("x", 2)):
        with pytest.raises(ValueError, match="Measurement point"):
            measure_distance(bad_pt, (10, 0))  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="Measurement point"):
            measure_polygon_area([bad_pt, (10, 0), (0, 10)])  # type: ignore[list-item]

    with pytest.raises(ValueError, match="positive finite number"):
        export_measurements_csv([MeasurementItem(page_idx=0, kind="distance", points=[(0, 0), (72, 0)], scale_units_per_pt=False)])  # type: ignore[arg-type]


def test_audit_pdf_fonts_lists_used_fonts():
    import pymupdf
    from app.core.document_ops import audit_pdf_fonts

    d = pymupdf.open()
    try:
        p = d.new_page()
        p.insert_text((50, 60), "Hello Fonts", fontname="helv")
        p2 = d.new_page()
        p2.insert_text((50, 60), "Second", fontname="tiro")
        raw = d.tobytes()
    finally:
        d.close()

    fonts = audit_pdf_fonts(raw)
    names = {f["name"] for f in fonts}
    assert any("Helvetica" in n for n in names)
    assert any("Times" in n for n in names)
    assert all(isinstance(f["pages"], list) and f["pages"] for f in fonts)


def test_list_and_extract_embedded_images():
    import pymupdf
    from app.core.document_ops import extract_embedded_images, list_embedded_images

    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 8), False)
    pix.clear_with(180)
    png_bytes = pix.tobytes("png")

    d = pymupdf.open()
    try:
        p = d.new_page()
        p.insert_image(pymupdf.Rect(20, 20, 100, 100), stream=png_bytes)
        p2 = d.new_page()
        p2.insert_image(pymupdf.Rect(20, 20, 100, 100), stream=png_bytes)
        raw = d.tobytes()
    finally:
        d.close()

    imgs = list_embedded_images(raw)
    assert len(imgs) >= 1
    assert imgs[0]["width"] == 8 and imgs[0]["height"] == 8
    extracted = extract_embedded_images(raw, as_png=True)
    assert len(extracted) == len(imgs)
    assert extracted[0][0].endswith(".png") and extracted[0][1].startswith(b"\x89PNG")


def test_list_add_and_remove_links():
    from app.core.document_ops import add_link, list_links, remove_link
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    with_uri = add_link(raw, 0, (40, 40, 140, 60), uri="https://example.com")
    with_goto = add_link(with_uri, 0, (40, 80, 140, 100), target_page_idx=1)

    links = list_links(with_goto)
    assert any(lk["kind"] == "uri" and lk["uri"] == "https://example.com" for lk in links)
    assert any(lk["kind"] == "goto" and lk["target_page"] == 1 for lk in links)

    after = remove_link(with_goto, 0, 0)
    assert len(list_links(after)) == len(links) - 1


def test_export_annotations_summary_formats():
    import json
    import pymupdf
    from app.core.document_ops import export_annotations_summary

    d = pymupdf.open()
    try:
        p = d.new_page()
        a = p.add_text_annot((50, 60), "Review this clause")
        a.set_info(title="Alice")
        a.update()
        raw = d.tobytes()
    finally:
        d.close()

    rows = json.loads(str(export_annotations_summary(raw, fmt="json")))
    assert len(rows) == 1 and rows[0]["author"] == "Alice" and rows[0]["content"] == "Review this clause"
    md = str(export_annotations_summary(raw, fmt="markdown"))
    assert "Page 1" in md and "Review this clause" in md
    csv_txt = str(export_annotations_summary(raw, fmt="csv"))
    assert "page,type,author,subject,content" in csv_txt and "Alice" in csv_txt
    with pytest.raises(ValueError, match="Unsupported annotations summary format"):
        export_annotations_summary(raw, fmt="xml")


def test_export_and_import_toc_json_and_markdown():
    import json
    from app.core.document_ops import export_toc_json, export_toc_markdown, import_toc_json
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    payload = json.dumps(
        [
            {"level": 1, "title": "Chapter 1", "page": 1},
            {"level": 2, "title": "Section 1.1", "page": 2},
        ]
    )
    updated = import_toc_json(raw, payload)
    exported = json.loads(export_toc_json(updated))
    assert len(exported) == 2
    assert exported[0]["title"] == "Chapter 1" and exported[1]["level"] == 2
    md = export_toc_markdown(updated)
    assert "- Chapter 1 (p.1)" in md and "  - Section 1.1 (p.2)" in md


def test_auto_generate_toc_detects_heading_hierarchy():
    import pymupdf
    from app.core.document_ops import auto_generate_toc

    d = pymupdf.open()
    try:
        p = d.new_page()
        p.insert_text((50, 60), "Chapter One", fontsize=22)
        p.insert_text((50, 95), "Section A", fontsize=16)
        p.insert_text((50, 125), "Body paragraph text repeated to establish dominant body font size. " * 3, fontsize=10)
        p2 = d.new_page()
        p2.insert_text((50, 60), "Chapter Two", fontsize=22)
        p2.insert_text((50, 95), "More regular body text here to dominate character frequency counts. " * 3, fontsize=10)
        raw = d.tobytes()
    finally:
        d.close()

    toc = auto_generate_toc(raw)
    assert [e[1] for e in toc] == ["Chapter One", "Section A", "Chapter Two"]
    assert [e[0] for e in toc] == [1, 2, 1]
    assert [e[2] for e in toc] == [1, 1, 2]


def test_list_redaction_hits_and_remove_bates_numbering():
    import pymupdf
    from app.core.document_ops import apply_bates_numbering, list_redaction_hits, remove_bates_numbering

    d = pymupdf.open()
    try:
        d.new_page().insert_text((50, 60), "Email alice@example.com and bob@test.org")
        raw = d.tobytes()
    finally:
        d.close()

    hits = list_redaction_hits(raw, r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", is_regex=True)
    assert len(hits) == 2 and {h["text"] for h in hits} == {"alice@example.com", "bob@test.org"}

    stamped = apply_bates_numbering(raw, prefix="EX-", start_number=1, fmt="{num}")
    stripped, did_remove = remove_bates_numbering(stamped)
    assert did_remove is True and len(stripped) > 0
    _same, did_remove_again = remove_bates_numbering(stripped)
    assert did_remove_again is False


def test_m10_automation_and_cli_subcommands(tmp_path, capsys):
    import json
    import pymupdf
    from app.cli import main as cli_main
    from app.core.automation import execute_tool, list_tools

    pdf_path = tmp_path / "audit.pdf"
    d = pymupdf.open()
    try:
        p = d.new_page()
        p.insert_text((50, 60), "Big Heading", fontsize=22)
        p.insert_text((50, 100), "Body content text for frequency dominance. " * 4, fontsize=10)
        d.set_toc([[1, "Intro", 1]])
        pdf_path.write_bytes(d.tobytes())
    finally:
        d.close()

    tool_names = {t["name"] for t in list_tools()}
    assert {"pdf_fonts", "pdf_images", "pdf_links", "pdf_annots", "pdf_toc_export", "pdf_auto_toc"} <= tool_names
    assert execute_tool("pdf_fonts", {"pdf": str(pdf_path)})["count"] >= 1
    assert execute_tool("pdf_auto_toc", {"pdf": str(pdf_path)})["count"] >= 1

    for subcmd in ("fonts", "images", "links", "annots", "toc-export", "auto-toc"):
        cli_args = [subcmd, str(pdf_path)]
        if subcmd not in ("annots", "toc-export"):
            cli_args.append("--json")
        assert cli_main(cli_args) == 0
        parsed = json.loads(capsys.readouterr().out)
        assert isinstance(parsed, list)


def test_add_link_guards_invalid_args_and_rect():
    from app.core.document_ops import add_link
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    with pytest.raises(ValueError, match="not both"):
        add_link(raw, 0, (10, 10, 50, 30), uri="https://a.com", target_page_idx=1)
    with pytest.raises(ValueError, match="non-empty string"):
        add_link(raw, 0, (10, 10, 50, 30), uri="   ")
    for bad in ((True, 0, 50, 50), ("x", 0, 50, 50), (0, 0, float("nan"), 50), (50, 10, 50, 30)):
        with pytest.raises(ValueError, match="Link rect"):
            add_link(raw, 0, bad, uri="https://a.com")  # type: ignore[arg-type]


def test_automation_validates_format_for_annots_and_toc_export(tmp_path):
    from app.core.automation import execute_tool
    from app.core.pdf_engine import create_sample_pdf_bytes

    pdf_path = tmp_path / "f.pdf"
    pdf_path.write_bytes(create_sample_pdf_bytes())

    with pytest.raises(ValueError, match="non-empty string"):
        execute_tool("pdf_annots", {"pdf": str(pdf_path), "format": "   "})
    with pytest.raises(ValueError, match="Unsupported TOC export format"):
        execute_tool("pdf_toc_export", {"pdf": str(pdf_path), "format": "xml"})


def test_import_toc_json_clamps_hierarchy_and_skips_bad_entries():
    import json
    from app.core.document_ops import export_toc_json, export_toc_markdown, import_toc_json
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    payload = json.dumps(
        [
            {"level": 4, "title": "Root\r\nTitle", "page": 1},
            {"level": 9, "title": "Child", "page": 2},
            {"level": "bad", "title": "SkipMe", "page": 1},
            {"level": True, "title": "SkipBool", "page": 1},
        ]
    )
    updated = import_toc_json(raw, payload)
    exported = json.loads(export_toc_json(updated))
    assert [(e["level"], e["page"]) for e in exported] == [(1, 1), (2, 2)]
    md = export_toc_markdown(updated)
    assert "- Root Title (p.1)" in md and "\r" not in md


def test_export_measurements_csv_guards_bool_page_idx():
    from app.core.document_ops import export_measurements_csv
    from app.core.models import MeasurementItem

    csv_txt = export_measurements_csv(
        [MeasurementItem(page_idx=True, kind="distance", points=[(0, 0), (72, 0)], label="L")]  # type: ignore[arg-type]
    )
    assert "\n1,distance,L," in csv_txt or csv_txt.splitlines()[1].startswith("1,distance,L,")


def test_export_annotations_markdown_normalizes_cr_newlines():
    import pymupdf
    from app.core.document_ops import export_annotations_summary

    d = pymupdf.open()
    try:
        p = d.new_page()
        p.add_text_annot((40, 40), "Line1\rLine2\nLine3")
        raw = d.tobytes()
    finally:
        d.close()

    md = str(export_annotations_summary(raw, fmt="markdown"))
    assert "Line1 Line2 Line3" in md


def test_run_pdf_preflight_reports_checks():
    from app.core.document_ops import run_pdf_preflight, update_metadata
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = update_metadata(create_sample_pdf_bytes(), {"title": "Preflight Doc"})
    rep = run_pdf_preflight(raw)
    assert rep["page_count"] == 2
    by_id = {c["id"]: c for c in rep["checks"]}
    assert by_id["metadata"]["status"] == "pass"
    assert by_id["javascript"]["status"] == "pass"
    assert by_id["encryption"]["status"] == "pass"


def test_get_and_set_page_labels():
    import pymupdf
    from app.core.document_ops import get_page_labels, set_page_labels

    d = pymupdf.open()
    try:
        for _ in range(4):
            d.new_page()
        raw = d.tobytes()
    finally:
        d.close()

    labeled = set_page_labels(
        raw,
        [
            {"startpage": 0, "style": "r", "prefix": "", "firstpagenum": 1},
            {"startpage": 2, "style": "D", "prefix": "A-", "firstpagenum": 1},
        ],
    )
    assert get_page_labels(labeled) == ["i", "ii", "A-1", "A-2"]
    with pytest.raises(ValueError, match="Unsupported page label style"):
        set_page_labels(raw, [{"startpage": 0, "style": "Z"}])


def test_interleave_pdfs_normal_and_reverse_even():
    import pymupdf
    from app.core.document_ops import interleave_pdfs

    def _make(labels):
        d = pymupdf.open()
        try:
            for lbl in labels:
                d.new_page().insert_text((50, 60), lbl)
            return d.tobytes()
        finally:
            d.close()

    odd = _make(["P1", "P3"])
    even_rev = _make(["P4", "P2"])
    merged = interleave_pdfs(odd, even_rev, reverse_even=True)
    d = pymupdf.open(stream=merged, filetype="pdf")
    try:
        assert [p.get_text("text").strip() for p in d] == ["P1", "P2", "P3", "P4"]
    finally:
        d.close()


def test_detect_and_remove_blank_pages_preserves_single_page():
    import pymupdf
    from app.core.document_ops import detect_blank_pages, remove_blank_pages

    d = pymupdf.open()
    try:
        d.new_page().insert_text((50, 60), "Content Page")
        d.new_page()  # blank
        d.new_page().insert_text((50, 60), "Last Page")
        raw = d.tobytes()
    finally:
        d.close()

    assert detect_blank_pages(raw) == [1]
    cleaned, removed = remove_blank_pages(raw)
    assert removed == 1
    assert detect_blank_pages(cleaned) == []

    # Single-page invariant: all-blank 2-page PDF keeps 1 page
    d2 = pymupdf.open()
    try:
        d2.new_page()
        d2.new_page()
        all_blank = d2.tobytes()
    finally:
        d2.close()
    kept, rem2 = remove_blank_pages(all_blank)
    assert rem2 == 1
    d3 = pymupdf.open(stream=kept, filetype="pdf")
    try:
        assert len(d3) == 1
    finally:
        d3.close()


def test_compute_document_stats_counts_text_and_resources():
    import pymupdf
    from app.core.document_ops import compute_document_stats

    d = pymupdf.open()
    try:
        p = d.new_page()
        p.insert_text((50, 60), "One two three four five")
        p.add_text_annot((100, 100), "Note")
        raw = d.tobytes()
    finally:
        d.close()

    st = compute_document_stats(raw)
    assert st["page_count"] == 1
    assert st["words"] >= 5
    assert st["annotations"] == 1
    assert st["fonts"] >= 1
    assert st["reading_time_minutes"] > 0


def test_stamp_pages_text_positions_and_tokens():
    import pymupdf
    from app.core.document_ops import stamp_pages_text
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    out = stamp_pages_text(raw, "DRAFT {page}/{total}", position="bottom-right", page_indices=[0])
    d = pymupdf.open(stream=out, filetype="pdf")
    try:
        assert "DRAFT 1/2" in d[0].get_text("text")
        assert "DRAFT 2/2" not in d[1].get_text("text")
    finally:
        d.close()
    with pytest.raises(ValueError, match="Unsupported stamp position"):
        stamp_pages_text(raw, "X", position="middle")


def test_burst_pdf_pages_zero_padded_and_remaps_toc():
    import pymupdf
    from app.core.document_ops import burst_pdf_pages, set_toc_entries
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = set_toc_entries(create_sample_pdf_bytes(), [[1, "First", 1], [1, "Second", 2]])
    parts = burst_pdf_pages(raw, "report.pdf")
    assert [name for name, _b in parts] == ["report_001.pdf", "report_002.pdf"]
    d2 = pymupdf.open(stream=parts[1][1], filetype="pdf")
    try:
        assert len(d2) == 1
        assert d2.get_toc(simple=True)[0][1] == "Second"
    finally:
        d2.close()


def test_m11_automation_and_cli_subcommands(tmp_path, capsys):
    import json
    from app.cli import main as cli_main
    from app.core.automation import execute_tool, list_tools
    from app.core.pdf_engine import create_sample_pdf_bytes

    pdf_a = tmp_path / "m11.pdf"
    pdf_a.write_bytes(create_sample_pdf_bytes())
    burst_dir = tmp_path / "burst"
    interleaved = tmp_path / "interleaved.pdf"

    names = {t["name"] for t in list_tools()}
    assert {"pdf_preflight", "pdf_stats", "pdf_blank_pages", "pdf_burst", "pdf_interleave"} <= names
    assert "checks" in execute_tool("pdf_preflight", {"pdf": str(pdf_a)})
    assert execute_tool("pdf_stats", {"pdf": str(pdf_a)})["page_count"] == 2
    assert execute_tool("pdf_burst", {"pdf": str(pdf_a), "out_dir": str(burst_dir)})["count"] == 2

    assert cli_main(["preflight", str(pdf_a), "--json"]) == 0
    assert "checks" in json.loads(capsys.readouterr().out)
    assert cli_main(["stats", str(pdf_a), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["page_count"] == 2
    assert cli_main(["blank-pages", str(pdf_a), "--json"]) == 0
    assert isinstance(json.loads(capsys.readouterr().out), list)
    assert cli_main(["interleave", str(pdf_a), str(pdf_a), str(interleaved), "--reverse-even"]) == 0
    assert interleaved.exists() and interleaved.stat().st_size > 0


def test_clean_pdf_stem_strips_path_traversal():
    from app.core.document_ops import burst_pdf_pages
    from app.core.pdf_engine import create_sample_pdf_bytes

    parts = burst_pdf_pages(create_sample_pdf_bytes(), r"..\..\dir\evil.pdf")
    assert [n for n, _b in parts] == ["evil_001.pdf", "evil_002.pdf"]


def test_preflight_detects_compact_js_action():
    import pymupdf
    from app.core.document_ops import run_pdf_preflight

    d = pymupdf.open()
    try:
        d.new_page()
        js_xref = d.get_new_xref()
        d.update_object(js_xref, "<</S/JavaScript/JS(app.alert(1);)>>")
        d.xref_set_key(d.pdf_catalog(), "OpenAction", f"{js_xref} 0 R")
        raw = d.tobytes()
    finally:
        d.close()

    by_id = {c["id"]: c for c in run_pdf_preflight(raw)["checks"]}
    assert by_id["javascript"]["status"] == "warn"


def test_set_page_labels_dedupes_and_checks_bounds():
    import pymupdf
    from app.core.document_ops import get_page_labels, set_page_labels

    d = pymupdf.open()
    try:
        d.new_page()
        d.new_page()
        raw = d.tobytes()
    finally:
        d.close()

    labeled = set_page_labels(
        raw,
        [
            {"startpage": 0, "style": "r", "firstpagenum": 1},
            {"startpage": 0, "style": "D", "prefix": "P-", "firstpagenum": 1},
        ],
    )
    assert get_page_labels(labeled) == ["P-1", "P-2"]
    with pytest.raises(ValueError, match="out of range"):
        set_page_labels(raw, [{"startpage": 5, "style": "D"}])


def test_detect_blank_pages_validates_threshold_and_keeps_annot_pages():
    import pymupdf
    from app.core.document_ops import detect_blank_pages, remove_blank_pages

    d = pymupdf.open()
    try:
        d.new_page()  # truly blank
        p2 = d.new_page()
        p2.add_text_annot((50, 50), "Keep me")
        raw = d.tobytes()
    finally:
        d.close()

    assert detect_blank_pages(raw) == [0]
    with pytest.raises(ValueError, match=r"\[0, 1\]"):
        detect_blank_pages(raw, ink_threshold=1.5)
    with pytest.raises(ValueError, match=r"\[0, 1\]"):
        detect_blank_pages(raw, ink_threshold=-0.1)

    d1 = pymupdf.open()
    try:
        d1.new_page()
        single = d1.tobytes()
    finally:
        d1.close()
    kept, removed = remove_blank_pages(single)
    assert removed == 0 and kept == single


def test_stamp_pages_text_respects_page_rotation():
    import pymupdf
    from app.core.document_ops import stamp_pages_text

    d = pymupdf.open()
    try:
        p = d.new_page(width=400, height=600)
        p.set_rotation(90)
        raw = d.tobytes()
    finally:
        d.close()

    stamped = stamp_pages_text(raw, "CORNER", position="top-right")
    d2 = pymupdf.open(stream=stamped, filetype="pdf")
    try:
        hits = d2[0].search_for("CORNER")
        assert len(hits) == 1
        vis_rect = hits[0] * d2[0].rotation_matrix
        # Visual rotated page is 600x400; top-right stamp sits near right edge
        assert vis_rect.x1 > 450.0 and vis_rect.y0 < 80.0
    finally:
        d2.close()


def test_automation_validates_optional_boolean_and_integer_types(tmp_path):
    from app.core.automation import execute_tool
    from app.core.pdf_engine import create_sample_pdf_bytes

    p = tmp_path / "b.pdf"
    out = tmp_path / "o.pdf"
    p.write_bytes(create_sample_pdf_bytes())

    with pytest.raises(ValueError, match="must be a boolean"):
        execute_tool("pdf_interleave", {"odd_pdf": str(p), "even_pdf": str(p), "out_pdf": str(out), "reverse_even": "false"})
    with pytest.raises(ValueError, match="must be a boolean"):
        execute_tool("pdf_search", {"pdf": str(p), "query": "a", "case_sensitive": "no"})
    with pytest.raises(ValueError, match="must be an integer"):
        execute_tool("pdf_optimize", {"pdf": str(p), "out_pdf": str(out), "dpi": "150"})


def test_convert_pdf_grayscale_outputs_same_page_count():
    import pymupdf
    from app.core.document_ops import convert_pdf_grayscale

    d = pymupdf.open()
    try:
        p = d.new_page(width=200, height=300)
        p.draw_rect(pymupdf.Rect(10, 10, 100, 100), fill=(1, 0, 0))
        raw = d.tobytes()
    finally:
        d.close()

    gray = convert_pdf_grayscale(raw, dpi=72)
    d2 = pymupdf.open(stream=gray, filetype="pdf")
    try:
        assert len(d2) == 1
        pix = d2[0].get_pixmap(dpi=72, alpha=False)
        r, g, b = pix.pixel(50, 50)[:3]
        assert r == g == b
    finally:
        d2.close()
    with pytest.raises(ValueError, match="between 36 and 600"):
        convert_pdf_grayscale(raw, dpi=10)


def test_reverse_pdf_pages_reverses_order():
    import pymupdf
    from app.core.document_ops import reverse_pdf_pages

    d = pymupdf.open()
    try:
        for t in ("First", "Second", "Third"):
            d.new_page().insert_text((50, 60), t)
        raw = d.tobytes()
    finally:
        d.close()

    rev = reverse_pdf_pages(raw)
    d2 = pymupdf.open(stream=rev, filetype="pdf")
    try:
        assert [p.get_text("text").strip() for p in d2] == ["Third", "Second", "First"]
    finally:
        d2.close()


def test_flatten_pdf_all_removes_annots_and_widgets():
    import pymupdf
    from app.core.document_ops import add_form_field, flatten_pdf_all

    d = pymupdf.open()
    try:
        p = d.new_page()
        p.add_rect_annot(pymupdf.Rect(20, 20, 80, 60))
        raw = d.tobytes()
    finally:
        d.close()
    raw = add_form_field(raw, 0, "text", "F1", (20, 90, 140, 115), value="Hello")

    flat = flatten_pdf_all(raw)
    d2 = pymupdf.open(stream=flat, filetype="pdf")
    try:
        assert list(d2[0].annots() or []) == []
        assert list(d2[0].widgets() or []) == []
    finally:
        d2.close()


def test_extract_pdf_pages_subset_and_validation():
    import pymupdf
    from app.core.document_ops import extract_pdf_pages

    d = pymupdf.open()
    try:
        for t in ("A", "B", "C", "D"):
            d.new_page().insert_text((50, 60), t)
        raw = d.tobytes()
    finally:
        d.close()

    sub = extract_pdf_pages(raw, [3, 1])
    d2 = pymupdf.open(stream=sub, filetype="pdf")
    try:
        assert [p.get_text("text").strip() for p in d2] == ["D", "B"]
    finally:
        d2.close()
    with pytest.raises(ValueError, match="out of range"):
        extract_pdf_pages(raw, [99])
    with pytest.raises(ValueError, match="at least one"):
        extract_pdf_pages(raw, [])


def test_duplicate_pdf_pages_in_place():
    import pymupdf
    from app.core.document_ops import duplicate_pdf_pages

    d = pymupdf.open()
    try:
        for t in ("A", "B"):
            d.new_page().insert_text((50, 60), t)
        raw = d.tobytes()
    finally:
        d.close()

    duped = duplicate_pdf_pages(raw, [0], copies=2)
    d2 = pymupdf.open(stream=duped, filetype="pdf")
    try:
        assert [p.get_text("text").strip() for p in d2] == ["A", "A", "A", "B"]
    finally:
        d2.close()


def test_insert_blank_pages_at_position():
    import pymupdf
    from app.core.document_ops import detect_blank_pages, insert_blank_pages

    d = pymupdf.open()
    try:
        d.new_page().insert_text((50, 60), "One")
        d.new_page().insert_text((50, 60), "Two")
        raw = d.tobytes()
    finally:
        d.close()

    with_blanks = insert_blank_pages(raw, position=1, count=2)
    assert detect_blank_pages(with_blanks) == [1, 2]


def test_export_images_zip_bundles_deduplicated_images():
    import io
    import zipfile
    import pymupdf
    from app.core.document_ops import export_images_zip

    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 6, 6), False)
    pix.clear_with(200)
    d = pymupdf.open()
    try:
        p = d.new_page()
        p.insert_image(pymupdf.Rect(10, 10, 50, 50), stream=pix.tobytes("png"))
        raw = d.tobytes()
    finally:
        d.close()

    zbytes, cnt = export_images_zip(raw, as_png=True)
    assert cnt == 1
    with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
        names = zf.namelist()
        assert names == ["image_001.png"]
        assert zf.read("image_001.png").startswith(b"\x89PNG")


def test_m12_automation_and_cli_subcommands(tmp_path):
    from app.cli import main as cli_main
    from app.core.automation import execute_tool, list_tools
    from app.core.pdf_engine import create_sample_pdf_bytes

    pdf_a = tmp_path / "m12.pdf"
    pdf_a.write_bytes(create_sample_pdf_bytes())

    names = {t["name"] for t in list_tools()}
    assert {
        "pdf_grayscale",
        "pdf_reverse",
        "pdf_flatten",
        "pdf_remove_blanks",
        "pdf_stamp",
        "pdf_images_zip",
    } <= names

    out_gray = tmp_path / "gray.pdf"
    out_rev = tmp_path / "rev.pdf"
    out_flt = tmp_path / "flat.pdf"
    out_rmb = tmp_path / "rmb.pdf"
    out_stm = tmp_path / "stm.pdf"
    out_zip = tmp_path / "imgs.zip"

    assert execute_tool("pdf_reverse", {"pdf": str(pdf_a), "out_pdf": str(out_rev)})["bytes"] > 0
    assert cli_main(["grayscale", str(pdf_a), str(out_gray), "--dpi", "72"]) == 0
    assert cli_main(["flatten", str(pdf_a), str(out_flt)]) == 0
    assert cli_main(["remove-blanks", str(pdf_a), str(out_rmb)]) == 0
    assert cli_main(["stamp", str(pdf_a), "TAG {page}", str(out_stm)]) == 0
    assert cli_main(["images-zip", str(pdf_a), str(out_zip)]) == 0
    assert all(p.exists() and p.stat().st_size > 0 for p in (out_gray, out_rev, out_flt, out_rmb, out_stm, out_zip))


def test_signature_guards_empty_bytes_and_non_string_style():
    from app.core.signature import extract_signature_ink_bytes, render_typed_signature_png

    with pytest.raises(ValueError, match="cannot be empty"):
        extract_signature_ink_bytes(b"")
    with pytest.raises(ValueError, match="cannot be empty"):
        extract_signature_ink_bytes(None)  # type: ignore[arg-type]
    png = render_typed_signature_png("Test User", font_style=["bad"])  # type: ignore[arg-type]
    assert png.startswith(b"\x89PNG")


def test_fonts_guard_non_string_inputs():
    from app.core.fonts import get_font_resources_for_html, resolve_mupdf_font, resolve_pdf_font_name

    fam, b, i = resolve_pdf_font_name(["bad"], flags=True)  # type: ignore[arg-type]
    assert isinstance(fam, str) and not b and not i
    assert resolve_mupdf_font(None) is not None  # type: ignore[arg-type]
    css, _arch = get_font_resources_for_html(123)  # type: ignore[arg-type]
    assert isinstance(css, str)


def test_grayscale_preserves_metadata_and_duplicate_validates_indices():
    from app.core.document_ops import convert_pdf_grayscale, duplicate_pdf_pages, get_metadata, update_metadata
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = update_metadata(create_sample_pdf_bytes(), {"title": "Keep Title"})
    gray = convert_pdf_grayscale(raw, dpi=72)
    assert get_metadata(gray)["title"] == "Keep Title"
    with pytest.raises(ValueError, match="non-empty bytes"):
        convert_pdf_grayscale(b"")

    assert duplicate_pdf_pages(raw, []) == raw
    with pytest.raises(ValueError, match="out of range"):
        duplicate_pdf_pages(raw, [99])
    with pytest.raises(ValueError, match="list or tuple"):
        duplicate_pdf_pages(raw, None)  # type: ignore[arg-type]


def test_get_page_label_rules_roundtrip():
    import pymupdf
    from app.core.document_ops import get_page_label_rules, set_page_labels

    d = pymupdf.open()
    try:
        for _ in range(3):
            d.new_page()
        raw = d.tobytes()
    finally:
        d.close()

    labeled = set_page_labels(
        raw,
        [
            {"startpage": 0, "style": "r", "prefix": "", "firstpagenum": 1},
            {"startpage": 2, "style": "D", "prefix": "Ch-", "firstpagenum": 1},
        ],
    )
    rules = get_page_label_rules(labeled)
    assert len(rules) == 2
    assert rules[0]["style"] == "r" and rules[1]["prefix"] == "Ch-"


def test_export_text_markdown_uses_page_labels():
    import pymupdf
    from app.core.document_ops import export_text_markdown, set_page_labels

    d = pymupdf.open()
    try:
        d.new_page().insert_text((50, 60), "Preface text")
        d.new_page().insert_text((50, 60), "Chapter body")
        raw = d.tobytes()
    finally:
        d.close()

    labeled = set_page_labels(raw, [{"startpage": 0, "style": "r"}, {"startpage": 1, "style": "D"}])
    md = export_text_markdown(labeled)
    assert "## Page i" in md and "Preface text" in md
    assert "## Page 1" in md and "Chapter body" in md


def test_add_page_margins_expands_vector_pages():
    import pymupdf
    from app.core.document_ops import add_page_margins

    d = pymupdf.open()
    try:
        d.new_page(width=200, height=300).insert_text((20, 40), "Vector")
        raw = d.tobytes()
    finally:
        d.close()

    padded = add_page_margins(raw, left=10, top=20, right=30, bottom=40)
    d2 = pymupdf.open(stream=padded, filetype="pdf")
    try:
        assert abs(d2[0].rect.width - 240.0) < 0.5
        assert abs(d2[0].rect.height - 360.0) < 0.5
        assert "Vector" in d2[0].get_text("text")
    finally:
        d2.close()


def test_strip_pdf_metadata_clears_info_and_xmp():
    from app.core.document_ops import get_metadata, strip_pdf_metadata, update_metadata
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = update_metadata(create_sample_pdf_bytes(), {"title": "Secret", "author": "Alice"})
    cleaned = strip_pdf_metadata(raw)
    meta = get_metadata(cleaned)
    assert meta["title"] == "" and meta["author"] == ""


def test_import_text_annotations_json_roundtrip():
    import json
    from app.core.document_ops import export_annotations_summary, import_text_annotations_json
    from app.core.pdf_engine import create_sample_pdf_bytes

    payload = json.dumps(
        [{"page": 1, "content": "Check totals", "author": "QA", "rect": [50, 60, 74, 84]}]
    )
    updated, added = import_text_annotations_json(create_sample_pdf_bytes(), payload)
    assert added == 1
    exported = json.loads(str(export_annotations_summary(updated, fmt="json")))
    assert len(exported) == 1 and exported[0]["content"] == "Check totals" and exported[0]["author"] == "QA"


def test_verify_pdf_integrity_valid_and_corrupt():
    from app.core.document_ops import verify_pdf_integrity
    from app.core.pdf_engine import create_sample_pdf_bytes

    ok_rep = verify_pdf_integrity(create_sample_pdf_bytes())
    assert ok_rep["ok"] is True and ok_rep["page_count"] == 2 and ok_rep["errors"] == []

    bad_rep = verify_pdf_integrity(b"not-a-pdf")
    assert bad_rep["ok"] is False and bad_rep["errors"]


def test_m13_automation_and_cli_subcommands(tmp_path, capsys):
    import json
    from app.cli import main as cli_main
    from app.core.automation import execute_tool, list_tools
    from app.core.pdf_engine import create_sample_pdf_bytes

    pdf_a = tmp_path / "m13.pdf"
    pdf_a.write_bytes(create_sample_pdf_bytes())
    out_mrg = tmp_path / "margins.pdf"
    out_stp = tmp_path / "stripped.pdf"
    out_md = tmp_path / "out.md"

    names = {t["name"] for t in list_tools()}
    assert {"pdf_verify", "pdf_margins", "pdf_strip_meta", "pdf_export_md", "pdf_label_rules"} <= names
    assert execute_tool("pdf_verify", {"pdf": str(pdf_a)})["ok"] is True
    assert "## Page" in execute_tool("pdf_export_md", {"pdf": str(pdf_a)})["markdown"]

    assert cli_main(["verify", str(pdf_a), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert cli_main(["margins", str(pdf_a), str(out_mrg)]) == 0
    assert cli_main(["strip-meta", str(pdf_a), str(out_stp)]) == 0
    assert cli_main(["export-md", str(pdf_a), str(out_md)]) == 0
    assert cli_main(["label-rules", str(pdf_a), "--json"]) == 0
    assert isinstance(json.loads(capsys.readouterr().out), list)
    assert all(p.exists() and p.stat().st_size > 0 for p in (out_mrg, out_stp, out_md))


def test_organize_and_margins_preserve_metadata_and_toc():
    import pymupdf
    from app.core.document_ops import (
        PageOp,
        add_page_margins,
        get_metadata,
        organize_pages,
        set_toc_entries,
        update_metadata,
    )
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = update_metadata(create_sample_pdf_bytes(), {"title": "KeepMeta"})
    raw = set_toc_entries(raw, [[1, "Intro", 1]])
    org = organize_pages(raw, [PageOp(original_index=0, rotation_delta=True), PageOp(original_index=True)])  # type: ignore[arg-type]
    assert get_metadata(org)["title"] == "KeepMeta"
    d = pymupdf.open(stream=org, filetype="pdf")
    try:
        assert len(d) == 1 and d[0].rotation == 0
    finally:
        d.close()

    padded = add_page_margins(raw, left=10, right=10, top=10, bottom=10)
    assert get_metadata(padded)["title"] == "KeepMeta"
    d2 = pymupdf.open(stream=padded, filetype="pdf")
    try:
        assert d2.get_toc(simple=True)[0][1] == "Intro"
    finally:
        d2.close()


def test_watermark_guards_non_string_text_and_font():
    from app.core.document_ops import apply_watermark
    from app.core.pdf_engine import create_sample_pdf_bytes

    out = apply_watermark(create_sample_pdf_bytes(), text=123, font_family=["bad"])  # type: ignore[arg-type]
    assert len(out) > 0


def test_sticky_note_pos_setter_guards_bool_and_non_finite():
    from app.core.models import StickyNote

    n = StickyNote(page_idx=0, x=10.0, y=20.0)
    for bad in ((True, 10), (10, float("nan")), (float("inf"), 0), (1,)):
        with pytest.raises(ValueError, match="StickyNote pos"):
            n.pos = bad  # type: ignore[assignment]
    n.pos = (30.5, 40.5)
    assert n.pos == (30.5, 40.5)


def test_get_page_dimensions_report():
    import pymupdf
    from app.core.document_ops import get_page_dimensions_report

    d = pymupdf.open()
    try:
        d.new_page(width=612, height=792)  # portrait Letter
        d.new_page(width=792, height=612)  # landscape
        d.new_page(width=300, height=300)  # square
        raw = d.tobytes()
    finally:
        d.close()

    rep = get_page_dimensions_report(raw)
    assert [r["orientation"] for r in rep] == ["portrait", "landscape", "square"]
    assert rep[0]["width_in"] == 8.5 and rep[0]["height_in"] == 11.0


def test_strip_pdf_links_external_and_all():
    from app.core.document_ops import add_link, list_links, strip_pdf_links
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = add_link(create_sample_pdf_bytes(), 0, (10, 10, 80, 30), uri="https://example.com")
    raw = add_link(raw, 0, (10, 40, 80, 60), target_page_idx=1)

    no_ext, cnt1 = strip_pdf_links(raw, external_only=True)
    assert cnt1 == 1 and len(list_links(no_ext)) == 1
    assert list_links(no_ext)[0]["kind"] == "goto"

    no_any, cnt2 = strip_pdf_links(no_ext, external_only=False)
    assert cnt2 == 1 and list_links(no_any) == []


def test_strip_pdf_annotations_keeps_form_widgets():
    import pymupdf
    from app.core.document_ops import add_form_field, strip_pdf_annotations

    d = pymupdf.open()
    try:
        p = d.new_page()
        p.add_text_annot((40, 40), "Comment")
        raw = d.tobytes()
    finally:
        d.close()
    raw = add_form_field(raw, 0, "text", "F1", (40, 90, 160, 115), value="keep")

    cleaned, removed = strip_pdf_annotations(raw)
    assert removed == 1
    d2 = pymupdf.open(stream=cleaned, filetype="pdf")
    try:
        assert list(d2[0].annots() or []) == []
        assert len(list(d2[0].widgets() or [])) == 1
    finally:
        d2.close()


def test_strip_pdf_outline_clears_bookmarks():
    import pymupdf
    from app.core.document_ops import set_toc_entries, strip_pdf_outline
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = set_toc_entries(create_sample_pdf_bytes(), [[1, "One", 1], [1, "Two", 2]])
    cleaned, removed = strip_pdf_outline(raw)
    assert removed == 2
    d = pymupdf.open(stream=cleaned, filetype="pdf")
    try:
        assert d.get_toc(simple=True) == []
    finally:
        d.close()
    _same, removed2 = strip_pdf_outline(cleaned)
    assert removed2 == 0


def test_compute_keyword_counts_ranks_and_filters_stopwords():
    import pymupdf
    from app.core.document_ops import compute_keyword_counts

    d = pymupdf.open()
    try:
        d.new_page().insert_text((50, 60), "the the the invoice invoice report contract")
        raw = d.tobytes()
    finally:
        d.close()

    top = compute_keyword_counts(raw, top_n=5)
    assert top[0] == {"word": "invoice", "count": 2}
    assert all(row["word"] != "the" for row in top)


def test_find_pages_matching_plain_and_regex():
    import pymupdf
    from app.core.document_ops import find_pages_matching

    d = pymupdf.open()
    try:
        d.new_page().insert_text((50, 60), "Summary section")
        d.new_page().insert_text((50, 60), "Invoice #1042")
        d.new_page().insert_text((50, 60), "Appendix notes")
        raw = d.tobytes()
    finally:
        d.close()

    assert find_pages_matching(raw, "invoice") == [1]
    assert find_pages_matching(raw, r"#\d{4}", is_regex=True) == [1]
    assert find_pages_matching(raw, "Invoice", case_sensitive=True) == [1]
    assert find_pages_matching(raw, "invoice", case_sensitive=True) == []


def test_split_pdf_by_keyword_partitions_pages():
    import pymupdf
    from app.core.document_ops import split_pdf_by_keyword

    d = pymupdf.open()
    try:
        d.new_page().insert_text((50, 60), "Cover")
        d.new_page().insert_text((50, 60), "CONFIDENTIAL memo")
        d.new_page().insert_text((50, 60), "Public notes")
        raw = d.tobytes()
    finally:
        d.close()

    m_pdf, o_pdf, idxs = split_pdf_by_keyword(raw, "confidential")
    assert idxs == [1]
    assert m_pdf is not None and o_pdf is not None
    dm = pymupdf.open(stream=m_pdf, filetype="pdf")
    do = pymupdf.open(stream=o_pdf, filetype="pdf")
    try:
        assert len(dm) == 1 and len(do) == 2
    finally:
        do.close()
        dm.close()


def test_m14_automation_and_cli_subcommands(tmp_path, capsys):
    import json
    from app.cli import main as cli_main
    from app.core.automation import execute_tool, list_tools
    from app.core.pdf_engine import create_sample_pdf_bytes

    pdf_a = tmp_path / "m14.pdf"
    pdf_a.write_bytes(create_sample_pdf_bytes())
    out_slk = tmp_path / "slk.pdf"
    out_san = tmp_path / "san.pdf"
    out_sto = tmp_path / "sto.pdf"

    names = {t["name"] for t in list_tools()}
    assert {
        "pdf_page_info",
        "pdf_keywords",
        "pdf_find_pages",
        "pdf_strip_links",
        "pdf_strip_annots",
        "pdf_strip_toc",
    } <= names

    assert execute_tool("pdf_page_info", {"pdf": str(pdf_a)})["count"] == 2
    assert cli_main(["page-info", str(pdf_a), "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 2
    assert cli_main(["keywords", str(pdf_a), "--json"]) == 0
    assert isinstance(json.loads(capsys.readouterr().out), list)
    assert cli_main(["find-pages", str(pdf_a), "Page", "--json"]) == 0
    assert isinstance(json.loads(capsys.readouterr().out), list)
    assert cli_main(["strip-links", str(pdf_a), str(out_slk)]) == 0
    assert cli_main(["strip-annots", str(pdf_a), str(out_san)]) == 0
    assert cli_main(["strip-toc", str(pdf_a), str(out_sto)]) == 0
    assert all(p.exists() and p.stat().st_size > 0 for p in (out_slk, out_san, out_sto))


def test_doc_ops_page_dimensions_and_strip_links_validate_bytes():
    from app.core.document_ops import get_page_dimensions_report, strip_pdf_links

    with pytest.raises(ValueError, match="non-empty bytes"):
        get_page_dimensions_report(b"")
    with pytest.raises(ValueError, match="non-empty bytes"):
        strip_pdf_links(None)  # type: ignore[arg-type]


def test_get_pdf_version_parses_header_safely():
    import re
    from app.core.document_ops import get_pdf_version
    from app.core.pdf_engine import create_sample_pdf_bytes

    ver = get_pdf_version(create_sample_pdf_bytes())
    assert re.match(r"^\d+\.\d+$", ver)
    assert get_pdf_version(b"%PDF-2.0\n") == "2.0"
    assert get_pdf_version(b"not-a-pdf") == ""
    assert get_pdf_version(None) == ""  # type: ignore[arg-type]


def test_compute_pdf_fingerprint_reports_sha_and_version():
    from app.core.document_ops import compute_pdf_fingerprint
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    fp = compute_pdf_fingerprint(raw)
    assert len(fp["sha256"]) == 64 and fp["sha256_short"] == fp["sha256"][:12]
    assert fp["bytes"] == len(raw)
    assert fp["page_count"] == 2
    assert isinstance(fp["version"], str) and fp["version"]


def test_verify_redactions_absent_detects_leaks_and_passes():
    import pymupdf
    from app.core.document_ops import search_and_redact_pdf, verify_redactions_absent

    d = pymupdf.open()
    try:
        d.new_page().insert_text((50, 60), "SSN 123-45-6789 public text")
        raw = d.tobytes()
    finally:
        d.close()

    before = verify_redactions_absent(raw, [r"\b\d{3}-\d{2}-\d{4}\b"], is_regex=True)
    assert before["clean"] is False and before["leaks"][0]["text_hits"] == 1

    redacted, hits = search_and_redact_pdf(raw, r"\b\d{3}-\d{2}-\d{4}\b", is_regex=True)
    assert hits == 1
    after = verify_redactions_absent(redacted, [r"\b\d{3}-\d{2}-\d{4}\b"], is_regex=True)
    assert after["clean"] is True and after["leaks"] == []


def test_audit_pdf_outline_reports_depth_and_health():
    from app.core.document_ops import audit_pdf_outline, set_toc_entries
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = set_toc_entries(create_sample_pdf_bytes(), [[1, "Ch 1", 1], [2, "Sec 1.1", 2]])
    rep = audit_pdf_outline(raw)
    assert rep == {
        "count": 2,
        "max_depth": 2,
        "empty_titles": 0,
        "invalid_pages": 0,
        "hierarchy_errors": 0,
        "healthy": True,
    }


def test_audit_image_dpis_computes_effective_resolution():
    import pymupdf
    from app.core.document_ops import audit_image_dpis

    # 72x72 px image drawn into 72x72 pt rect -> exactly 72 DPI ("low")
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 72, 72), False)
    pix.clear_with(200)
    d = pymupdf.open()
    try:
        d.new_page().insert_image(pymupdf.Rect(20, 20, 92, 92), stream=pix.tobytes("png"))
        raw = d.tobytes()
    finally:
        d.close()

    dpis = audit_image_dpis(raw)
    assert len(dpis) == 1
    assert abs(dpis[0]["effective_dpi"] - 72.0) < 2.0
    assert dpis[0]["status"] == "low"


def test_export_page_range_text_extracts_selected_pages():
    import pymupdf
    from app.core.document_ops import export_page_range_text

    d = pymupdf.open()
    try:
        for lbl in ("Alpha", "Beta", "Gamma"):
            d.new_page().insert_text((50, 60), lbl)
        raw = d.tobytes()
    finally:
        d.close()

    txt = export_page_range_text(raw, "1, 3")
    assert "Alpha" in txt and "Gamma" in txt and "Beta" not in txt


def test_list_text_annotations_filters_non_text_annots():
    import pymupdf
    from app.core.document_ops import list_text_annotations

    d = pymupdf.open()
    try:
        p = d.new_page()
        a = p.add_text_annot((40, 40), "Sticky text")
        a.set_info(title="Alice")
        a.update()
        p.add_rect_annot(pymupdf.Rect(80, 80, 120, 120))
        raw = d.tobytes()
    finally:
        d.close()

    notes = list_text_annotations(raw)
    assert len(notes) == 1
    assert notes[0]["author"] == "Alice" and notes[0]["content"] == "Sticky text"


def test_mcp_server_lists_empty_resources_and_prompts():
    from app.mcp_server import handle_request

    r_res = handle_request({"jsonrpc": "2.0", "id": 10, "method": "resources/list"})
    assert r_res is not None and r_res["result"] == {"resources": []}
    r_prm = handle_request({"jsonrpc": "2.0", "id": 11, "method": "prompts/list"})
    assert r_prm is not None and r_prm["result"] == {"prompts": []}


def test_m15_automation_and_cli_subcommands(tmp_path, capsys):
    import json
    from app.cli import main as cli_main
    from app.core.automation import execute_tool, list_tools
    from app.core.pdf_engine import create_sample_pdf_bytes

    pdf_a = tmp_path / "m15.pdf"
    pdf_a.write_bytes(create_sample_pdf_bytes())

    names = {t["name"] for t in list_tools()}
    assert {
        "pdf_fingerprint",
        "pdf_verify_redact",
        "pdf_audit_outline",
        "pdf_image_dpis",
        "pdf_range_text",
    } <= names

    assert len(execute_tool("pdf_fingerprint", {"pdf": str(pdf_a)})["sha256"]) == 64
    assert execute_tool("pdf_verify_redact", {"pdf": str(pdf_a), "patterns": ["ZZZ_ABSENT"]})["clean"] is True
    assert execute_tool("pdf_audit_outline", {"pdf": str(pdf_a)})["healthy"] is True

    assert cli_main(["fingerprint", str(pdf_a), "--json"]) == 0
    assert "sha256" in json.loads(capsys.readouterr().out)
    assert cli_main(["verify-redact", str(pdf_a), "ZZZ_ABSENT", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["clean"] is True
    assert cli_main(["audit-outline", str(pdf_a), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["healthy"] is True
    assert cli_main(["image-dpis", str(pdf_a), "--json"]) == 0
    assert isinstance(json.loads(capsys.readouterr().out), list)
    assert cli_main(["range-text", str(pdf_a), "1"]) == 0
    assert capsys.readouterr().out is not None


def test_m15_doc_ops_validate_bytes_and_outline_hierarchy():
    from app.core.document_ops import (
        audit_pdf_outline,
        export_page_range_text,
        list_text_annotations,
        verify_redactions_absent,
    )

    for fn in (
        lambda: verify_redactions_absent(b"", ["x"]),
        lambda: audit_pdf_outline(b""),
        lambda: export_page_range_text(b"", "1"),
        lambda: list_text_annotations(None),  # type: ignore[arg-type]
    ):
        with pytest.raises(ValueError, match="non-empty bytes"):
            fn()


def test_export_page_tables_csv_extracts_drawn_grid():
    import pymupdf
    from app.core.document_ops import export_page_tables_csv

    d = pymupdf.open()
    try:
        p = d.new_page()
        # Draw a crisp 2x2 table grid
        for x in (50, 150, 250):
            p.draw_line((x, 50), (x, 110))
        for y in (50, 80, 110):
            p.draw_line((50, y), (250, y))
        p.insert_text((65, 70), "Name")
        p.insert_text((165, 70), "Score")
        p.insert_text((65, 100), "Alice")
        p.insert_text((165, 100), "95")
        raw = d.tobytes()
    finally:
        d.close()

    csv_txt, count = export_page_tables_csv(raw)
    assert count >= 1
    assert "Name" in csv_txt and "Alice" in csv_txt and "95" in csv_txt


def test_export_and_import_metadata_json():
    import json
    from app.core.document_ops import export_metadata_json, get_metadata, import_metadata_json
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = create_sample_pdf_bytes()
    payload = json.dumps({"title": "Spec v2", "author": "Team", "ignoredKey": 123})
    updated = import_metadata_json(raw, payload)
    meta = json.loads(export_metadata_json(updated))
    assert meta["title"] == "Spec v2" and meta["author"] == "Team"
    assert get_metadata(updated)["pageCount"] == 2


def test_rotate_pages_by_range_rotates_only_selected_pages():
    import pymupdf
    from app.core.document_ops import rotate_pages_by_range
    from app.core.pdf_engine import create_sample_pdf_bytes

    rot = rotate_pages_by_range(create_sample_pdf_bytes(), "2", 90)
    d = pymupdf.open(stream=rot, filetype="pdf")
    try:
        assert d[0].rotation == 0 and d[1].rotation == 90
    finally:
        d.close()
    with pytest.raises(ValueError, match="multiple of 90"):
        rotate_pages_by_range(create_sample_pdf_bytes(), "1", 45)


def test_summarize_pdf_quick_single_open_report():
    from app.core.document_ops import summarize_pdf_quick, update_metadata
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = update_metadata(create_sample_pdf_bytes(), {"title": "Quick", "author": "Bob"})
    s = summarize_pdf_quick(raw)
    assert s["page_count"] == 2
    assert s["title"] == "Quick" and s["author"] == "Bob"
    assert s["is_encrypted"] is False and s["bytes"] == len(raw)


def test_title_from_filename_cleans_stems():
    from app.core.document_ops import title_from_filename

    assert title_from_filename(r"C:\docs\annual_report-2026.pdf") == "Annual Report 2026"
    assert title_from_filename("   .pdf  ") == "Document"
    assert title_from_filename(None) == "Document"  # type: ignore[arg-type]


def test_export_links_report_formats():
    import json
    from app.core.document_ops import add_link, export_links_report
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = add_link(create_sample_pdf_bytes(), 0, (10, 10, 80, 30), uri="https://example.org")
    rows = json.loads(export_links_report(raw, fmt="json"))
    assert len(rows) == 1 and rows[0]["uri"] == "https://example.org"
    md = export_links_report(raw, fmt="markdown")
    assert "https://example.org" in md
    csv_txt = export_links_report(raw, fmt="csv")
    assert "page,kind,destination" in csv_txt and "https://example.org" in csv_txt
    with pytest.raises(ValueError, match="Unsupported links report format"):
        export_links_report(raw, fmt="xml")


def test_delete_pages_by_range_enforces_single_page_invariant():
    import pymupdf
    from app.core.document_ops import delete_pages_by_range

    d = pymupdf.open()
    try:
        for lbl in ("P1", "P2", "P3"):
            d.new_page().insert_text((50, 60), lbl)
        raw = d.tobytes()
    finally:
        d.close()

    after, deleted = delete_pages_by_range(raw, "2")
    assert deleted == 1
    d2 = pymupdf.open(stream=after, filetype="pdf")
    try:
        assert [p.get_text("text").strip() for p in d2] == ["P1", "P3"]
    finally:
        d2.close()
    with pytest.raises(ValueError, match="at least one page"):
        delete_pages_by_range(raw, "1-3")


def test_m16_automation_and_cli_subcommands(tmp_path, capsys):
    import json
    from app.cli import main as cli_main
    from app.core.automation import execute_tool, list_tools
    from app.core.pdf_engine import create_sample_pdf_bytes

    pdf_a = tmp_path / "m16.pdf"
    pdf_a.write_bytes(create_sample_pdf_bytes())
    out_rot = tmp_path / "rot.pdf"
    out_del = tmp_path / "del.pdf"

    names = {t["name"] for t in list_tools()}
    assert {
        "pdf_summary",
        "pdf_rotate_range",
        "pdf_delete_range",
        "pdf_export_links",
        "pdf_tables_csv",
        "pdf_meta_export",
    } <= names

    assert execute_tool("pdf_summary", {"pdf": str(pdf_a)})["page_count"] == 2
    assert cli_main(["summary", str(pdf_a), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["page_count"] == 2
    assert cli_main(["rotate-range", str(pdf_a), "1", "90", str(out_rot)]) == 0
    assert cli_main(["delete-range", str(pdf_a), "2", str(out_del)]) == 0
    assert "Deleted 1 page(s)" in capsys.readouterr().out
    assert cli_main(["export-links", str(pdf_a)]) == 0
    assert isinstance(json.loads(capsys.readouterr().out), list)
    assert cli_main(["tables-csv", str(pdf_a)]) == 0
    capsys.readouterr()
    assert cli_main(["meta-export", str(pdf_a)]) == 0
    assert json.loads(capsys.readouterr().out)["pageCount"] == 2
    assert out_rot.exists() and out_del.exists()


def test_bates_normalize_escape_and_m16_guards():
    import json
    from app.core.document_ops import (
        _pdf_ascii_string_literal,
        extract_embedded_images,
        import_metadata_json,
        list_embedded_images,
        normalize_bates_config,
        rotate_pages_by_range,
        get_metadata,
    )
    from app.core.pdf_engine import create_sample_pdf_bytes

    cfg = normalize_bates_config({"fmt": 123, "position": "center-middle", "prefix": 99, "color_hex": None})
    assert cfg is not None
    assert cfg["fmt"] == "Page {page} of {total}"
    assert cfg["position"] == "bottom-center"
    assert cfg["prefix"] == ""
    assert cfg["color_hex"] == "#333333"
    assert _pdf_ascii_string_literal("a\rb\nc") == "(a\\rb\\nc)"

    raw = create_sample_pdf_bytes()
    assert rotate_pages_by_range(raw, "1", 360) == raw
    upd = import_metadata_json(raw, json.dumps({"title": "Scalar", "author": {"nested": 1}}))
    assert get_metadata(upd)["title"] == "Scalar"
    assert get_metadata(upd)["author"] == ""

    with pytest.raises(ValueError, match="non-empty bytes"):
        list_embedded_images(b"")
    with pytest.raises(ValueError, match="non-empty bytes"):
        extract_embedded_images(None)  # type: ignore[arg-type]


def test_audit_form_fields_counts_types_and_missing():
    from app.core.document_ops import add_form_field, audit_form_fields, update_form_field_properties
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = add_form_field(create_sample_pdf_bytes(), 0, "text", "FullName", (40, 40, 180, 65))
    raw = update_form_field_properties(raw, 0, "FullName", required=True)
    raw = add_form_field(raw, 0, "checkbox", "Agree", (40, 80, 60, 100))

    rep = audit_form_fields(raw)
    assert rep["total_fields"] == 2
    assert rep["required_count"] == 1
    assert rep["missing_required"] == ["FullName"]
    assert "Text" in rep["by_type"]


def test_export_form_summary_csv_outputs_header_and_rows():
    from app.core.document_ops import add_form_field, export_form_summary_csv, update_form_field_properties
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = add_form_field(create_sample_pdf_bytes(), 0, "text", "Email", (40, 40, 200, 65), value="a@b.com")
    raw = update_form_field_properties(raw, 0, "Email", tooltip="Work email", required=True)
    csv_txt = export_form_summary_csv(raw)
    lines = csv_txt.splitlines()
    assert lines[0] == "page,name,type,required,read_only,value,tooltip"
    assert "Email" in lines[1] and "yes" in lines[1] and "Work email" in lines[1]


def test_normalize_page_sizes_preserves_orientation():
    import pymupdf
    from app.core.document_ops import normalize_page_sizes

    d = pymupdf.open()
    try:
        d.new_page(width=300, height=500)  # portrait
        d.new_page(width=500, height=300)  # landscape
        raw = d.tobytes()
    finally:
        d.close()

    norm = normalize_page_sizes(raw, "A4")
    d2 = pymupdf.open(stream=norm, filetype="pdf")
    try:
        assert d2[0].rect.height > d2[0].rect.width
        assert d2[1].rect.width > d2[1].rect.height
        assert abs(d2[0].rect.width - 595.28) < 1.0
        assert abs(d2[1].rect.width - 841.89) < 1.0
    finally:
        d2.close()
    with pytest.raises(ValueError, match="Unsupported page size preset"):
        normalize_page_sizes(raw, "Tabloid")


def test_split_pdf_into_n_parts_balances_chunks():
    import pymupdf
    from app.core.document_ops import split_pdf_into_n_parts

    d = pymupdf.open()
    try:
        for i in range(10):
            d.new_page().insert_text((50, 60), f"P{i + 1}")
        raw = d.tobytes()
    finally:
        d.close()

    chunks = split_pdf_into_n_parts(raw, 3, "book.pdf")
    assert [name for name, _b in chunks] == ["book_part_1.pdf", "book_part_2.pdf", "book_part_3.pdf"]
    sizes = []
    for _n, blob in chunks:
        dd = pymupdf.open(stream=blob, filetype="pdf")
        try:
            sizes.append(len(dd))
        finally:
            dd.close()
    assert sizes == [4, 3, 3]


def test_cleanup_and_optimize_pdf_removes_blanks_and_reports_sizes():
    import pymupdf
    from app.core.document_ops import cleanup_and_optimize_pdf

    d = pymupdf.open()
    try:
        d.new_page().insert_text((50, 60), "Keep me")
        d.new_page()  # blank
        raw = d.tobytes()
    finally:
        d.close()

    out, report = cleanup_and_optimize_pdf(raw)
    assert report["removed_blank_pages"] == 1
    assert report["orig_bytes"] == len(raw) and report["opt_bytes"] == len(out)


def test_export_toc_html_escapes_titles_and_nests():
    from app.core.document_ops import export_toc_html, set_toc_entries
    from app.core.pdf_engine import create_sample_pdf_bytes

    raw = set_toc_entries(create_sample_pdf_bytes(), [[1, "Intro <1>", 1], [2, "Sub & More", 2]])
    html_out = export_toc_html(raw)
    assert "Intro &lt;1&gt;" in html_out
    assert "Sub &amp; More" in html_out
    assert html_out.count("<ul>") == 2 and html_out.count("</ul>") == 2



def test_export_full_audit_report_json_and_markdown():
    import json
    import pymupdf
    import pytest
    from app.core.document_ops import export_full_audit_report

    doc = pymupdf.open()
    pg = doc.new_page(width=400, height=400)
    pg.insert_text((40, 60), "Audit report keyword alpha alpha beta")
    doc.set_toc([[1, "Section One", 1]])
    raw = doc.tobytes()
    doc.close()

    js_txt = export_full_audit_report(raw, fmt="json")
    data = json.loads(js_txt)
    assert set(data.keys()) == {"summary", "fingerprint", "preflight", "outline", "forms", "keywords"}
    assert data["summary"]["page_count"] == 1
    assert data["outline"]["count"] == 1
    assert data["forms"]["total_fields"] == 0
    assert any(k["word"] == "alpha" for k in data["keywords"])

    md_txt = export_full_audit_report(raw, fmt="markdown")
    assert "# PDF Full Audit Report" in md_txt
    assert "## Summary" in md_txt
    assert "## Preflight" in md_txt
    assert f"**Warnings:** {data['preflight']['warnings']}" in md_txt
    assert "## Outline" in md_txt
    assert "## Forms" in md_txt
    assert "alpha" in md_txt
    assert export_full_audit_report(raw, fmt="md") == md_txt

    with pytest.raises(ValueError):
        export_full_audit_report(raw, fmt="xml")
    with pytest.raises(ValueError):
        export_full_audit_report(b"")
    with pytest.raises(ValueError):
        export_full_audit_report("not-bytes")  # type: ignore[arg-type]



def test_m17_automation_and_cli_subcommands(tmp_path, capsys):
    import json
    import pymupdf
    from app.cli import main as cli_main
    from app.core.automation import execute_tool, list_tools
    from app.core.document_ops import add_form_field

    doc = pymupdf.open()
    p1 = doc.new_page(width=300, height=500)
    p1.insert_text((30, 50), "Milestone alpha beta alpha")
    doc.new_page(width=500, height=300)
    doc.set_toc([[1, "Intro & Overview", 1]])
    raw = add_form_field(doc.tobytes(), 0, "text", "user_name", (30, 80, 180, 100), value="Grace")
    doc.close()

    src = tmp_path / "m17.pdf"
    src.write_bytes(raw)

    names = {t["name"] for t in list_tools()}
    for expected in (
        "pdf_audit_forms",
        "pdf_forms_csv",
        "pdf_normalize_sizes",
        "pdf_split_parts",
        "pdf_full_audit",
        "pdf_toc_html",
    ):
        assert expected in names

    # Automation handlers
    assert execute_tool("pdf_audit_forms", {"pdf": str(src)})["total_fields"] == 1
    assert "user_name" in execute_tool("pdf_forms_csv", {"pdf": str(src)})["csv"]

    norm_auto = tmp_path / "norm_auto.pdf"
    assert execute_tool("pdf_normalize_sizes", {"pdf": str(src), "out_pdf": str(norm_auto), "preset": "A4"})["preset"] == "A4"
    assert norm_auto.exists()

    parts_auto = tmp_path / "parts_auto"
    res_sp = execute_tool("pdf_split_parts", {"pdf": str(src), "parts": 2, "out_dir": str(parts_auto)})
    assert res_sp["count"] == 2

    res_fa = execute_tool("pdf_full_audit", {"pdf": str(src), "format": "json"})
    assert res_fa["report"]["forms"]["total_fields"] == 1
    res_fa_md = execute_tool("pdf_full_audit", {"pdf": str(src), "format": "markdown"})
    assert "# PDF Full Audit Report" in res_fa_md["report"]

    res_toc = execute_tool("pdf_toc_html", {"pdf": str(src)})
    assert "Intro &amp; Overview" in res_toc["html"]

    # CLI subcommands
    assert cli_main(["audit-forms", str(src), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["total_fields"] == 1

    assert cli_main(["forms-csv", str(src)]) == 0
    assert "user_name" in capsys.readouterr().out

    norm_cli = tmp_path / "norm_cli.pdf"
    assert cli_main(["normalize-sizes", str(src), "Letter", str(norm_cli)]) == 0
    assert norm_cli.exists()
    capsys.readouterr()

    parts_cli = tmp_path / "parts_cli"
    assert cli_main(["split-parts", str(src), "2", str(parts_cli)]) == 0
    assert "Wrote 2 part(s)" in capsys.readouterr().out

    assert cli_main(["full-audit", str(src), "--fmt", "markdown"]) == 0
    assert "# PDF Full Audit Report" in capsys.readouterr().out

    out_html = tmp_path / "toc.html"
    assert cli_main(["toc-html", str(src), str(out_html)]) == 0
    assert "Intro &amp; Overview" in out_html.read_text(encoding="utf-8")



def test_mcp_and_regex_outline_guards_bug_153_to_157():
    import math
    import pymupdf
    import pytest
    from app.core.document_ops import audit_pdf_outline, find_pages_matching, verify_redactions_absent
    from app.mcp_server import handle_request

    # BUG-153: non-finite float id rejected
    for bad_id in (float("nan"), float("inf"), float("-inf")):
        resp = handle_request({"jsonrpc": "2.0", "id": bad_id, "method": "ping"})
        assert resp is not None and resp["error"]["code"] == -32600

    # BUG-154: whitespace-only method rejected
    resp_ws = handle_request({"jsonrpc": "2.0", "id": 5, "method": "   "})
    assert resp_ws is not None and resp_ws["error"]["code"] == -32600
    assert math.isfinite(1.0)

    d = pymupdf.open()
    pg = d.new_page()
    pg.insert_text((30, 50), "Sensitive token")
    raw = d.tobytes()
    d.close()

    # BUG-155: find_pages_matching validates bytes and wraps re.error as ValueError
    with pytest.raises(ValueError):
        find_pages_matching(b"", "x")
    with pytest.raises(ValueError):
        find_pages_matching(raw, "[unclosed", is_regex=True)

    # BUG-156: verify_redactions_absent rejects empty-only patterns and bad regex
    with pytest.raises(ValueError):
        verify_redactions_absent(raw, ["", None])  # type: ignore[list-item]
    with pytest.raises(ValueError):
        verify_redactions_absent(raw, ["(bad"], is_regex=True)

    # BUG-157: audit_pdf_outline treats bool lvl/page as invalid instead of 1
    class _FakeDoc:
        def __len__(self):
            return 2

        def get_toc(self, simple=True):
            return [[True, "Bool Level", 1], [1, "Bool Page", False]]

        def close(self):
            pass

    orig_open = pymupdf.open
    pymupdf.open = lambda *a, **kw: _FakeDoc()  # type: ignore[assignment]
    try:
        rep = audit_pdf_outline(raw)
    finally:
        pymupdf.open = orig_open  # type: ignore[assignment]
    assert rep["invalid_pages"] == 2
    assert rep["healthy"] is False



def test_doc_ops_bytes_validation_and_immutable_returns_bug_158_to_162():
    import pymupdf
    import pytest
    from app.core.document_ops import (
        add_page_margins,
        import_text_annotations_json,
        strip_pdf_annotations,
        strip_pdf_links,
        strip_pdf_outline,
    )

    d = pymupdf.open()
    d.new_page(width=300, height=400)
    buf = bytearray(d.tobytes())
    d.close()

    # BUG-158..161: immutable bytes returned on no-op when passed bytearray
    out_l, cnt_l = strip_pdf_links(buf)
    assert cnt_l == 0 and isinstance(out_l, bytes)
    out_a, cnt_a = strip_pdf_annotations(buf)
    assert cnt_a == 0 and isinstance(out_a, bytes)
    out_o, cnt_o = strip_pdf_outline(buf)
    assert cnt_o == 0 and isinstance(out_o, bytes)
    out_i, cnt_i = import_text_annotations_json(buf, "[]")
    assert cnt_i == 0 and isinstance(out_i, bytes)

    # BUG-159..162: reject empty/non-bytes inputs
    for bad in (b"", "not-bytes"):
        with pytest.raises(ValueError):
            strip_pdf_annotations(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            strip_pdf_outline(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            import_text_annotations_json(bad, "[]")  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            add_page_margins(bad, left=10.0)  # type: ignore[arg-type]



def test_diff_pdf_text_unified_and_identical():
    import pymupdf
    import pytest
    from app.core.document_ops import diff_pdf_text

    def _make_pdf(text: str) -> bytes:
        d = pymupdf.open()
        pg = d.new_page()
        pg.insert_text((40, 60), text)
        out = d.tobytes()
        d.close()
        return out

    a = _make_pdf("Line one\nLine two\nLine three")
    b = _make_pdf("Line one\nLine TWO edited\nLine three\nLine four")

    same = diff_pdf_text(a, a)
    assert same["identical"] is True and same["added_lines"] == 0 and same["removed_lines"] == 0 and same["diff"] == ""

    chg = diff_pdf_text(a, b, fromfile="old.pdf", tofile="new.pdf")
    assert chg["identical"] is False
    assert chg["added_lines"] >= 1 and chg["removed_lines"] >= 1
    assert "--- old.pdf" in chg["diff"] and "+++ new.pdf" in chg["diff"]
    assert "-Line two" in chg["diff"] and "+Line TWO edited" in chg["diff"]

    with pytest.raises(ValueError):
        diff_pdf_text(b"", b)
    with pytest.raises(ValueError):
        diff_pdf_text(a, "bad")  # type: ignore[arg-type]



def test_normalize_outline_hierarchy_repairs_levels_and_blanks():
    import pymupdf
    import pytest
    from app.core.document_ops import audit_pdf_outline, normalize_outline_hierarchy

    d = pymupdf.open()
    d.new_page()
    d.new_page()
    # Build raw PDF, then mock broken TOC via set_toc after repairing jump?
    # PyMuPDF allows valid levels; test with whitespace + valid + mocked broken reader.
    raw_empty = d.tobytes()
    d.set_toc([[1, "  Root\nTitle  ", 1], [2, "Sub", 2]])
    raw_ok = d.tobytes()
    d.close()

    out_e, st_e = normalize_outline_hierarchy(raw_empty)
    assert out_e == raw_empty and st_e["original_count"] == 0 and st_e["final_count"] == 0

    out_ok, st_ok = normalize_outline_hierarchy(raw_ok)
    assert st_ok["final_count"] == 2
    chk = pymupdf.open(stream=out_ok, filetype="pdf")
    try:
        toc = chk.get_toc(simple=True)
        assert toc[0][1] == "Root Title"
    finally:
        chk.close()

    # Repair level jumps, blank title, and out-of-range page target
    class _BrokenDoc:
        def __len__(self):
            return 2

        def get_toc(self, simple=True):
            return [[3, "Jump Root", 1], [1, "   ", 1], [4, "Deep\tChild", 99]]

        def set_toc(self, items):
            self.saved = items

        def tobytes(self, **_kw):
            return raw_ok

        def close(self):
            pass

    fake = _BrokenDoc()
    orig_open = pymupdf.open
    pymupdf.open = lambda *a, **kw: fake  # type: ignore[assignment]
    try:
        _b, st = normalize_outline_hierarchy(raw_ok)
    finally:
        pymupdf.open = orig_open  # type: ignore[assignment]
    assert st["dropped_blank"] == 1
    assert st["level_fixes"] == 2
    assert st["clamped_pages"] == 1
    assert fake.saved == [[1, "Jump Root", 1], [2, "Deep Child", 2]]
    assert audit_pdf_outline(out_ok)["healthy"] is True

    with pytest.raises(ValueError):
        normalize_outline_hierarchy(b"")



def test_images_to_pdf_native_and_preset_sizing():
    import pymupdf
    import pytest
    from app.core.document_ops import PAGE_SIZE_PRESETS, images_to_pdf

    pix1 = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 100), False)
    pix1.set_rect(pix1.irect, (220, 40, 40))
    img1 = pix1.tobytes("png")

    pix2 = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 120, 240), False)
    pix2.set_rect(pix2.irect, (40, 80, 220))
    img2 = pix2.tobytes("png")

    raw_nat = images_to_pdf([img1, img2])
    d1 = pymupdf.open(stream=raw_nat, filetype="pdf")
    try:
        assert len(d1) == 2
        assert abs(d1[0].rect.width - 200.0) < 1.0 and abs(d1[0].rect.height - 100.0) < 1.0
        assert abs(d1[1].rect.width - 120.0) < 1.0 and abs(d1[1].rect.height - 240.0) < 1.0
    finally:
        d1.close()

    raw_a4 = images_to_pdf([img1, img2], preset="A4", margin=18.0)
    d2 = pymupdf.open(stream=raw_a4, filetype="pdf")
    try:
        pw, ph = PAGE_SIZE_PRESETS["A4"]
        short_s, long_s = min(pw, ph), max(pw, ph)
        assert abs(d2[0].rect.width - long_s) < 1.0 and abs(d2[0].rect.height - short_s) < 1.0
        assert abs(d2[1].rect.width - short_s) < 1.0 and abs(d2[1].rect.height - long_s) < 1.0
    finally:
        d2.close()

    with pytest.raises(ValueError):
        images_to_pdf([])
    with pytest.raises(ValueError):
        images_to_pdf([b""])
    with pytest.raises(ValueError):
        images_to_pdf([img1], preset="B5")



def test_build_contact_sheet_pdf_pagination_and_validation():
    import pymupdf
    import pytest
    from app.core.document_ops import build_contact_sheet_pdf

    d = pymupdf.open()
    for i in range(5):
        pg = d.new_page(width=300, height=400)
        pg.insert_text((30, 50), f"Slide {i + 1}")
    raw = d.tobytes()
    d.close()

    sheet_bytes = build_contact_sheet_pdf(raw, cols=2, rows=2, preset="Letter")
    out = pymupdf.open(stream=sheet_bytes, filetype="pdf")
    try:
        assert len(out) == 2
        txt0 = out[0].get_text()
        assert "p.1" in txt0 and "p.4" in txt0
        assert "p.5" in out[1].get_text()
    finally:
        out.close()

    with pytest.raises(ValueError):
        build_contact_sheet_pdf(b"")
    with pytest.raises(ValueError):
        build_contact_sheet_pdf(raw, cols=0)
    with pytest.raises(ValueError):
        build_contact_sheet_pdf(raw, rows=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        build_contact_sheet_pdf(raw, preset="Invalid")



def test_export_pages_jsonl_schema_and_counts():
    import json
    import pymupdf
    import pytest
    from app.core.document_ops import export_pages_jsonl

    d = pymupdf.open()
    p1 = d.new_page()
    p1.insert_text((30, 50), "Hello JSONL world")
    d.new_page()
    raw = d.tobytes()
    d.close()

    out = export_pages_jsonl(raw)
    rows = [json.loads(ln) for ln in out.splitlines() if ln.strip()]
    assert len(rows) == 2
    assert rows[0]["page"] == 1 and rows[0]["word_count"] == 3 and "Hello JSONL world" in rows[0]["text"]
    assert rows[1]["page"] == 2 and rows[1]["word_count"] == 0 and rows[1]["text"] == ""

    with pytest.raises(ValueError):
        export_pages_jsonl(b"")
    with pytest.raises(ValueError):
        export_pages_jsonl("bad")  # type: ignore[arg-type]



def test_redact_metadata_fields_preserves_other_keys():
    import pytest
    from app.core.document_ops import get_metadata, redact_metadata_fields, update_metadata

    import pymupdf

    d = pymupdf.open()
    d.new_page()
    base = update_metadata(
        d.tobytes(),
        {"title": "Keep Title", "author": "Secret Author", "subject": "Keep Subject", "creator": "ToolX"},
    )
    d.close()

    out, changed = redact_metadata_fields(base, ["author", "creator"])
    meta = get_metadata(out)
    assert meta["title"] == "Keep Title"
    assert meta["subject"] == "Keep Subject"
    assert meta["author"] == ""
    assert meta["creator"] == ""
    assert set(changed) == {"author", "creator"}

    out2, _ = redact_metadata_fields(base, ["author"], replacement="[REDACTED]")
    assert get_metadata(out2)["author"] == "[REDACTED]"

    with pytest.raises(ValueError):
        redact_metadata_fields(b"", ["author"])
    with pytest.raises(ValueError):
        redact_metadata_fields(base, [])
    with pytest.raises(ValueError):
        redact_metadata_fields(base, ["nonexistent_key"])



def test_classify_page_colors_color_grayscale_and_blank():
    import pymupdf
    import pytest
    from app.core.document_ops import classify_page_colors

    d = pymupdf.open()
    p1 = d.new_page(width=200, height=200)
    p1.draw_rect(pymupdf.Rect(20, 20, 120, 120), color=(0.9, 0.1, 0.1), fill=(0.9, 0.1, 0.1))
    p2 = d.new_page(width=200, height=200)
    p2.draw_rect(pymupdf.Rect(20, 20, 120, 120), color=(0.2, 0.2, 0.2), fill=(0.2, 0.2, 0.2))
    d.new_page(width=200, height=200)
    raw = d.tobytes()
    d.close()

    rep = classify_page_colors(raw)
    assert rep["total_pages"] == 3
    assert rep["color_pages"] == [1]
    assert rep["grayscale_pages"] == [2]
    assert rep["blank_pages"] == [3]

    with pytest.raises(ValueError):
        classify_page_colors(b"")
    with pytest.raises(ValueError):
        classify_page_colors(raw, dpi=5)
    with pytest.raises(ValueError):
        classify_page_colors(raw, chroma_threshold=True)  # type: ignore[arg-type]



def test_m18_automation_and_cli_subcommands(tmp_path, capsys):
    import json
    import pymupdf
    from app.cli import main as cli_main
    from app.core.automation import execute_tool, list_tools

    d1 = pymupdf.open()
    p1 = d1.new_page(width=200, height=200)
    p1.insert_text((20, 40), "Alpha content")
    p1.draw_rect(pymupdf.Rect(20, 60, 80, 120), color=(0.9, 0.1, 0.1), fill=(0.9, 0.1, 0.1))
    d1.new_page(width=200, height=200)
    d1.set_toc([[1, "  Root  ", 1]])
    pdf_a = tmp_path / "a.pdf"
    pdf_a.write_bytes(d1.tobytes())
    d1.close()

    d2 = pymupdf.open()
    p2 = d2.new_page(width=200, height=200)
    p2.insert_text((20, 40), "Beta content")
    pdf_b = tmp_path / "b.pdf"
    pdf_b.write_bytes(d2.tobytes())
    d2.close()

    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 80, 60), False)
    pix.set_rect(pix.irect, (40, 120, 200))
    img_path = tmp_path / "img.png"
    img_path.write_bytes(pix.tobytes("png"))

    names = {t["name"] for t in list_tools()}
    for expected in (
        "pdf_text_diff",
        "pdf_normalize_toc",
        "pdf_images_to_pdf",
        "pdf_contact_sheet",
        "pdf_pages_jsonl",
        "pdf_classify_colors",
    ):
        assert expected in names

    # Automation handlers
    assert execute_tool("pdf_text_diff", {"pdf_a": str(pdf_a), "pdf_b": str(pdf_b)})["identical"] is False

    toc_auto = tmp_path / "toc_auto.pdf"
    assert execute_tool("pdf_normalize_toc", {"pdf": str(pdf_a), "out_pdf": str(toc_auto)})["stats"]["final_count"] == 1

    i2p_auto = tmp_path / "i2p_auto.pdf"
    assert execute_tool("pdf_images_to_pdf", {"images": [str(img_path)], "out_pdf": str(i2p_auto), "preset": "A4"})["pages"] == 1

    cs_auto = tmp_path / "cs_auto.pdf"
    assert execute_tool("pdf_contact_sheet", {"pdf": str(pdf_a), "out_pdf": str(cs_auto), "cols": 2, "rows": 1})["bytes"] > 0

    jl_auto = execute_tool("pdf_pages_jsonl", {"pdf": str(pdf_a)})
    assert "Alpha content" in jl_auto["jsonl"]

    cc_auto = execute_tool("pdf_classify_colors", {"pdf": str(pdf_a)})
    assert cc_auto["color_pages"] == [1] and cc_auto["blank_pages"] == [2]

    # CLI subcommands
    assert cli_main(["text-diff", str(pdf_a), str(pdf_b), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["identical"] is False

    toc_cli = tmp_path / "toc_cli.pdf"
    assert cli_main(["normalize-toc", str(pdf_a), str(toc_cli)]) == 0
    assert "Normalized 1 bookmark(s)" in capsys.readouterr().out

    i2p_cli = tmp_path / "i2p_cli.pdf"
    assert cli_main(["images-to-pdf", str(i2p_cli), str(img_path), "--preset", "Letter"]) == 0
    assert i2p_cli.exists()
    capsys.readouterr()

    cs_cli = tmp_path / "cs_cli.pdf"
    assert cli_main(["contact-sheet", str(pdf_a), str(cs_cli), "--cols", "2", "--rows", "1"]) == 0
    assert cs_cli.exists()
    capsys.readouterr()

    out_jsonl = tmp_path / "pages.jsonl"
    assert cli_main(["pages-jsonl", str(pdf_a), str(out_jsonl)]) == 0
    assert "Alpha content" in out_jsonl.read_text(encoding="utf-8")

    assert cli_main(["classify-colors", str(pdf_a), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["color_pages"] == [1]



def test_labels_interleave_and_blank_page_guards_bug_163_to_167():
    import pymupdf
    import pytest
    from app.core.document_ops import (
        detect_blank_pages,
        get_page_labels,
        interleave_pdfs,
        remove_blank_pages,
        set_page_labels,
    )

    d = pymupdf.open()
    d.new_page()
    raw = d.tobytes()
    buf = bytearray(raw)
    d.close()

    for bad in (b"", "not-bytes"):
        with pytest.raises(ValueError):
            get_page_labels(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            set_page_labels(bad, [])  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            detect_blank_pages(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            remove_blank_pages(bad)  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        interleave_pdfs(b"", raw)
    with pytest.raises(ValueError):
        interleave_pdfs(raw, b"")

    out, removed = remove_blank_pages(buf)
    assert removed == 0 and isinstance(out, bytes)



def test_stats_stamp_burst_reverse_flatten_guards_bug_168_to_172():
    import pymupdf
    import pytest
    from app.core.document_ops import (
        burst_pdf_pages,
        compute_document_stats,
        flatten_pdf_all,
        reverse_pdf_pages,
        stamp_pages_text,
    )

    for bad in (b"", "not-bytes"):
        with pytest.raises(ValueError):
            compute_document_stats(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            stamp_pages_text(bad, "DRAFT")  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            burst_pdf_pages(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            reverse_pdf_pages(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            flatten_pdf_all(bad)  # type: ignore[arg-type]

    d = pymupdf.open()
    d.new_page()
    buf = bytearray(d.tobytes())
    d.close()

    out_rev = reverse_pdf_pages(buf)
    assert isinstance(out_rev, bytes)



def test_export_links_html_escapes_and_sanitizes_schemes():
    import pymupdf
    import pytest
    from app.core.document_ops import add_link, export_links_html

    d = pymupdf.open()
    d.new_page()
    d.new_page()
    raw = add_link(d.tobytes(), 0, (10, 10, 80, 30), uri="https://example.org/a?b=1&c=2")
    raw = add_link(raw, 0, (10, 40, 80, 60), target_page_idx=1)
    d.close()

    html_out = export_links_html(raw)
    assert '<a href="https://example.org/a?b=1&amp;c=2">' in html_out
    assert '<a href="#page=2">Page 2</a>' in html_out

    with pytest.raises(ValueError):
        export_links_html(b"")
    with pytest.raises(ValueError):
        export_links_html("bad")  # type: ignore[arg-type]



def test_find_duplicate_pages_groups_identical_pages():
    import pymupdf
    import pytest
    from app.core.document_ops import find_duplicate_pages

    d = pymupdf.open()
    for txt in ("Same Slide", "Unique Slide", "Same Slide", "Same Slide"):
        pg = d.new_page(width=200, height=200)
        pg.insert_text((30, 60), txt)
    raw = d.tobytes()
    d.close()

    groups = find_duplicate_pages(raw)
    assert groups == [[1, 3, 4]]

    with pytest.raises(ValueError):
        find_duplicate_pages(b"")
    with pytest.raises(ValueError):
        find_duplicate_pages(raw, dpi=5)
    with pytest.raises(ValueError):
        find_duplicate_pages(raw, dpi=True)  # type: ignore[arg-type]



def test_extract_page_text_bounds_and_content():
    import pymupdf
    import pytest
    from app.core.document_ops import extract_page_text

    d = pymupdf.open()
    p1 = d.new_page()
    p1.insert_text((30, 50), "First page text")
    p2 = d.new_page()
    p2.insert_text((30, 50), "Second page text")
    raw = d.tobytes()
    d.close()

    assert "First page text" in extract_page_text(raw, 1)
    assert "Second page text" in extract_page_text(raw, 2)

    with pytest.raises(ValueError):
        extract_page_text(b"", 1)
    with pytest.raises(ValueError):
        extract_page_text(raw, 0)
    with pytest.raises(ValueError):
        extract_page_text(raw, 3)
    with pytest.raises(ValueError):
        extract_page_text(raw, True)  # type: ignore[arg-type]



def test_count_matches_per_page_literal_and_regex():
    import pymupdf
    import pytest
    from app.core.document_ops import count_matches_per_page

    d = pymupdf.open()
    p1 = d.new_page()
    p1.insert_text((30, 50), "Invoice 101 and invoice 102")
    p2 = d.new_page()
    p2.insert_text((30, 50), "No match here")
    p3 = d.new_page()
    p3.insert_text((30, 50), "INVOICE 103")
    raw = d.tobytes()
    d.close()

    res = count_matches_per_page(raw, "invoice")
    assert res["total"] == 3 and res["pages"] == [{"page": 1, "count": 2}, {"page": 3, "count": 1}]

    res_cs = count_matches_per_page(raw, r"Invoice\s+\d+", is_regex=True, case_sensitive=True)
    assert res_cs["total"] == 1 and res_cs["pages"] == [{"page": 1, "count": 1}]

    with pytest.raises(ValueError):
        count_matches_per_page(b"", "x")
    with pytest.raises(ValueError):
        count_matches_per_page(raw, "")
    with pytest.raises(ValueError):
        count_matches_per_page(raw, "[bad", is_regex=True)



def test_remove_duplicate_pages_keeps_first_and_single_page():
    import pymupdf
    import pytest
    from app.core.document_ops import remove_duplicate_pages

    d = pymupdf.open()
    for txt in ("A", "B", "A", "C", "B"):
        pg = d.new_page(width=200, height=200)
        pg.insert_text((30, 50), txt)
    raw = d.tobytes()
    d.close()

    dedup, removed = remove_duplicate_pages(raw)
    assert removed == 2
    chk = pymupdf.open(stream=dedup, filetype="pdf")
    try:
        assert len(chk) == 3
        assert [p.get_text().strip() for p in chk] == ["A", "B", "C"]
    finally:
        chk.close()

    # No-op returns immutable bytes
    buf = bytearray(dedup)
    same, rem2 = remove_duplicate_pages(buf)
    assert rem2 == 0 and isinstance(same, bytes)

    with pytest.raises(ValueError):
        remove_duplicate_pages(b"")



def test_export_summary_markdown_renders_table_and_title():
    import pymupdf
    import pytest
    from app.core.document_ops import export_summary_markdown, update_metadata

    d = pymupdf.open()
    p = d.new_page()
    p.insert_text((30, 50), "Summary card sample text here")
    raw = update_metadata(d.tobytes(), {"author": "Ada Lovelace"})
    d.close()

    md = export_summary_markdown(raw, name="annual_report_2027.pdf")
    assert "# Annual Report 2027" in md
    assert "| Author | Ada Lovelace |" in md
    assert "| Pages | 1 |" in md
    assert "| Words | 5 |" in md

    with pytest.raises(ValueError):
        export_summary_markdown(b"")
    with pytest.raises(ValueError):
        export_summary_markdown("bad")  # type: ignore[arg-type]



def test_apply_branding_bundle_applies_watermark_stamp_and_metadata():
    import pymupdf
    import pytest
    from app.core.document_ops import apply_branding_bundle, get_metadata

    d = pymupdf.open()
    pg = d.new_page()
    pg.insert_text((40, 60), "Body content")
    raw = d.tobytes()
    d.close()

    branded = apply_branding_bundle(
        raw,
        watermark_text="CONFIDENTIAL",
        watermark_opacity=0.2,
        stamp_text="Page {page}/{total}",
        stamp_position="bottom-right",
        metadata={"title": "Branded Doc", "author": "Legal"},
    )
    meta = get_metadata(branded)
    assert meta["title"] == "Branded Doc" and meta["author"] == "Legal"
    chk = pymupdf.open(stream=branded, filetype="pdf")
    try:
        txt = chk[0].get_text()
        assert "CONFIDENTIAL" in txt and "Page 1/1" in txt
    finally:
        chk.close()

    # No-op returns immutable bytes
    buf = bytearray(raw)
    assert isinstance(apply_branding_bundle(buf), bytes)

    with pytest.raises(ValueError):
        apply_branding_bundle(b"")



def test_m19_automation_and_cli_subcommands(tmp_path, capsys):
    import json
    import pymupdf
    from app.cli import main as cli_main
    from app.core.automation import execute_tool, list_tools
    from app.core.document_ops import add_link

    d = pymupdf.open()
    for txt in ("Token alpha", "Unique beta", "Token alpha"):
        pg = d.new_page(width=200, height=200)
        pg.insert_text((25, 45), txt)
    raw = add_link(d.tobytes(), 0, (10, 10, 80, 30), uri="https://example.org")
    d.close()

    src = tmp_path / "m19_sample.pdf"
    src.write_bytes(raw)

    names = {t["name"] for t in list_tools()}
    for expected in (
        "pdf_links_html",
        "pdf_find_dups",
        "pdf_remove_dups",
        "pdf_page_text",
        "pdf_count_matches",
        "pdf_summary_md",
    ):
        assert expected in names

    # Automation handlers
    assert "https://example.org" in execute_tool("pdf_links_html", {"pdf": str(src)})["html"]
    assert execute_tool("pdf_find_dups", {"pdf": str(src)})["groups"] == [[1, 3]]

    dedup_auto = tmp_path / "dedup_auto.pdf"
    assert execute_tool("pdf_remove_dups", {"pdf": str(src), "out_pdf": str(dedup_auto)})["removed"] == 1

    assert "Unique beta" in execute_tool("pdf_page_text", {"pdf": str(src), "page": 2})["text"]
    assert execute_tool("pdf_count_matches", {"pdf": str(src), "pattern": "alpha"})["total"] == 2
    assert "# M19 Sample" in execute_tool("pdf_summary_md", {"pdf": str(src)})["markdown"]

    # CLI subcommands
    out_html = tmp_path / "links.html"
    assert cli_main(["links-html", str(src), str(out_html)]) == 0
    assert "https://example.org" in out_html.read_text(encoding="utf-8")

    assert cli_main(["find-dups", str(src), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["groups"] == [[1, 3]]

    dedup_cli = tmp_path / "dedup_cli.pdf"
    assert cli_main(["remove-dups", str(src), str(dedup_cli)]) == 0
    assert "Removed 1 duplicate page(s)" in capsys.readouterr().out

    assert cli_main(["page-text", str(src), "2"]) == 0
    assert "Unique beta" in capsys.readouterr().out

    assert cli_main(["count-matches", str(src), "alpha", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["total"] == 2

    out_md = tmp_path / "summary.md"
    assert cli_main(["summary-md", str(src), str(out_md)]) == 0
    assert "# M19 Sample" in out_md.read_text(encoding="utf-8")



def test_redact_bates_preflight_extract_duplicate_guards_bug_173_to_177():
    import pymupdf
    import pytest
    from app.core.document_ops import (
        duplicate_pdf_pages,
        extract_pdf_pages,
        list_redaction_hits,
        remove_bates_numbering,
        run_pdf_preflight,
    )

    d = pymupdf.open()
    d.new_page()
    raw = d.tobytes()
    buf = bytearray(raw)
    d.close()

    for bad in (b"", "not-bytes"):
        with pytest.raises(ValueError):
            list_redaction_hits(bad, "x")  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            remove_bates_numbering(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            run_pdf_preflight(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            extract_pdf_pages(bad, [0])  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            duplicate_pdf_pages(bad, [0])  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        list_redaction_hits(raw, "[unclosed", is_regex=True)

    out_b, removed_b = remove_bates_numbering(buf)
    assert removed_b is False and isinstance(out_b, bytes)
    out_d = duplicate_pdf_pages(buf, [])
    assert isinstance(out_d, bytes)



def test_insert_zip_label_rules_md_strip_meta_guards_bug_178_to_182():
    import pytest
    from app.core.document_ops import (
        export_images_zip,
        export_text_markdown,
        get_page_label_rules,
        insert_blank_pages,
        strip_pdf_metadata,
    )

    for bad in (b"", "not-bytes"):
        with pytest.raises(ValueError):
            insert_blank_pages(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            export_images_zip(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            get_page_label_rules(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            export_text_markdown(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            strip_pdf_metadata(bad)  # type: ignore[arg-type]



def test_split_pdf_odd_even_parity_and_single_page():
    import pymupdf
    import pytest
    from app.core.document_ops import split_pdf_odd_even

    d = pymupdf.open()
    for i in range(5):
        pg = d.new_page()
        pg.insert_text((30, 50), f"P{i + 1}")
    raw = d.tobytes()
    d.close()

    odd_b, even_b = split_pdf_odd_even(raw)
    assert even_b is not None
    do = pymupdf.open(stream=odd_b, filetype="pdf")
    de = pymupdf.open(stream=even_b, filetype="pdf")
    try:
        assert [p.get_text().strip() for p in do] == ["P1", "P3", "P5"]
        assert [p.get_text().strip() for p in de] == ["P2", "P4"]
    finally:
        de.close()
        do.close()

    d1 = pymupdf.open()
    d1.new_page()
    o1, e1 = split_pdf_odd_even(d1.tobytes())
    d1.close()
    assert isinstance(o1, bytes) and e1 is None

    with pytest.raises(ValueError):
        split_pdf_odd_even(b"")



def test_crop_pages_by_percent_mixed_sizes():
    import pymupdf
    import pytest
    from app.core.document_ops import crop_pages_by_percent

    d = pymupdf.open()
    d.new_page(width=400, height=200)
    d.new_page(width=200, height=500)
    raw = d.tobytes()
    d.close()

    cropped = crop_pages_by_percent(raw, left_pct=10.0, right_pct=10.0, top_pct=5.0, bottom_pct=5.0)
    chk = pymupdf.open(stream=cropped, filetype="pdf")
    try:
        assert abs(chk[0].cropbox.width - 320.0) < 1.0 and abs(chk[0].cropbox.height - 180.0) < 1.0
        assert abs(chk[1].cropbox.width - 160.0) < 1.0 and abs(chk[1].cropbox.height - 450.0) < 1.0
    finally:
        chk.close()

    with pytest.raises(ValueError):
        crop_pages_by_percent(b"")
    with pytest.raises(ValueError):
        crop_pages_by_percent(raw, left_pct=45.0)
    with pytest.raises(ValueError):
        crop_pages_by_percent(raw, top_pct=True)  # type: ignore[arg-type]



def test_export_toc_csv_escapes_and_formats_rows():
    import csv
    import io
    import pymupdf
    import pytest
    from app.core.document_ops import export_toc_csv

    d = pymupdf.open()
    d.new_page()
    d.new_page()
    d.set_toc([[1, 'Intro, "Overview"', 1], [2, "Details\nLine", 2]])
    raw = d.tobytes()
    d.close()

    csv_txt = export_toc_csv(raw)
    rows = list(csv.reader(io.StringIO(csv_txt)))
    assert rows == [["level", "title", "page"], ["1", 'Intro, "Overview"', "1"], ["2", "Details Line", "2"]]

    with pytest.raises(ValueError):
        export_toc_csv(b"")
    with pytest.raises(ValueError):
        export_toc_csv("bad")  # type: ignore[arg-type]



def test_get_pdf_info_pairs_sorted_and_non_empty():
    import pymupdf
    import pytest
    from app.core.document_ops import get_pdf_info_pairs, update_metadata

    d = pymupdf.open()
    d.new_page()
    raw = update_metadata(d.tobytes(), {"title": "Spec Doc", "author": "Grace", "subject": ""})
    d.close()

    pairs = get_pdf_info_pairs(raw)
    keys = [p["key"] for p in pairs]
    assert "title" in keys and "author" in keys
    assert "subject" not in keys
    assert keys == sorted(keys, key=str.lower)

    with pytest.raises(ValueError):
        get_pdf_info_pairs(b"")
    with pytest.raises(ValueError):
        get_pdf_info_pairs("bad")  # type: ignore[arg-type]



def test_audit_page_sizes_bytes_identifies_heaviest_page():
    import pymupdf
    import pytest
    from app.core.document_ops import audit_page_sizes_bytes

    d = pymupdf.open()
    d.new_page()
    heavy = d.new_page()
    for y in range(40, 700, 14):
        heavy.insert_text((30, y), "Dense text line " * 4)
    raw = d.tobytes()
    d.close()

    rep = audit_page_sizes_bytes(raw)
    assert rep["page_count"] == 2
    assert rep["heaviest_page"] == 2
    assert rep["pages"][1]["content_bytes"] > rep["pages"][0]["content_bytes"]

    with pytest.raises(ValueError):
        audit_page_sizes_bytes(b"")
    with pytest.raises(ValueError):
        audit_page_sizes_bytes("bad")  # type: ignore[arg-type]



def test_export_text_blocks_json_structure_and_bbox():
    import json
    import pymupdf
    import pytest
    from app.core.document_ops import export_text_blocks_json

    d = pymupdf.open()
    pg = d.new_page(width=400, height=400)
    pg.insert_text((50, 80), "Block alpha")
    raw = d.tobytes()
    d.close()

    data = json.loads(export_text_blocks_json(raw))
    assert data["page_count"] == 1
    blocks = data["pages"][0]["blocks"]
    assert len(blocks) >= 1
    assert "Block alpha" in blocks[0]["text"]
    assert len(blocks[0]["bbox"]) == 4

    with pytest.raises(ValueError):
        export_text_blocks_json(b"")
    with pytest.raises(ValueError):
        export_text_blocks_json("bad")  # type: ignore[arg-type]



def test_audit_page_labels_detects_duplicates():
    import pymupdf
    import pytest
    from app.core.document_ops import audit_page_labels, set_page_labels

    d = pymupdf.open()
    for _ in range(3):
        d.new_page()
    raw = d.tobytes()
    d.close()

    ok = audit_page_labels(raw)
    assert ok["healthy"] is True and ok["duplicates"] == {}

    dup_pdf = set_page_labels(
        raw,
        [
            {"startpage": 0, "style": "D", "prefix": "A-", "firstpagenum": 1},
            {"startpage": 2, "style": "D", "prefix": "A-", "firstpagenum": 1},
        ],
    )
    bad = audit_page_labels(dup_pdf)
    assert bad["healthy"] is False
    assert bad["duplicates"] == {"A-1": [1, 3]}

    with pytest.raises(ValueError):
        audit_page_labels(b"")
    with pytest.raises(ValueError):
        audit_page_labels("bad")  # type: ignore[arg-type]



def test_m20_automation_and_cli_subcommands(tmp_path, capsys):
    import json
    import pymupdf
    from app.cli import main as cli_main
    from app.core.automation import execute_tool, list_tools

    d = pymupdf.open()
    p1 = d.new_page(width=400, height=500)
    p1.insert_text((40, 60), "Odd page text")
    p2 = d.new_page(width=400, height=500)
    p2.insert_text((40, 60), "Even page text")
    d.set_toc([[1, "Chapter 1", 1], [2, "Section 1.1", 2]])
    src = tmp_path / "m20.pdf"
    src.write_bytes(d.tobytes())
    d.close()

    names = {t["name"] for t in list_tools()}
    for expected in (
        "pdf_split_odd_even",
        "pdf_crop_percent",
        "pdf_toc_csv",
        "pdf_page_bytes",
        "pdf_blocks_json",
        "pdf_audit_labels",
    ):
        assert expected in names

    # Automation handlers
    oe_auto = tmp_path / "oe_auto"
    assert execute_tool("pdf_split_odd_even", {"pdf": str(src), "out_dir": str(oe_auto)})["count"] == 2

    crop_auto = tmp_path / "crop_auto.pdf"
    assert execute_tool("pdf_crop_percent", {"pdf": str(src), "out_pdf": str(crop_auto), "percent": 10.0})["bytes"] > 0

    assert "Chapter 1" in execute_tool("pdf_toc_csv", {"pdf": str(src)})["csv"]
    assert execute_tool("pdf_page_bytes", {"pdf": str(src)})["page_count"] == 2
    assert execute_tool("pdf_blocks_json", {"pdf": str(src)})["page_count"] == 2
    assert execute_tool("pdf_audit_labels", {"pdf": str(src)})["healthy"] is True

    # CLI subcommands
    oe_cli = tmp_path / "oe_cli"
    assert cli_main(["split-odd-even", str(src), str(oe_cli)]) == 0
    assert "Wrote 2 file(s)" in capsys.readouterr().out

    crop_cli = tmp_path / "crop_cli.pdf"
    assert cli_main(["crop-percent", str(src), str(crop_cli), "--percent", "10"]) == 0
    assert crop_cli.exists()
    capsys.readouterr()

    toc_out = tmp_path / "toc.csv"
    assert cli_main(["toc-csv", str(src), str(toc_out)]) == 0
    assert "Chapter 1" in toc_out.read_text(encoding="utf-8")

    assert cli_main(["page-bytes", str(src), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["page_count"] == 2

    blk_out = tmp_path / "blocks.json"
    assert cli_main(["blocks-json", str(src), str(blk_out)]) == 0
    assert json.loads(blk_out.read_text(encoding="utf-8"))["page_count"] == 2

    assert cli_main(["audit-labels", str(src), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["healthy"] is True



def test_ocr_fonts_links_guards_bug_183_to_187():
    import pytest
    from app.core.document_ops import (
        add_link,
        audit_pdf_fonts,
        detect_image_only_pages,
        list_links,
        ocr_pdf_tesseract,
    )

    for bad in (b"", "not-bytes"):
        with pytest.raises(ValueError):
            detect_image_only_pages(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            ocr_pdf_tesseract(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            audit_pdf_fonts(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            list_links(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            add_link(bad, 0, (10, 10, 80, 30), uri="https://example.com")  # type: ignore[arg-type]



def test_remove_link_annots_toc_guards_bug_188_to_192():
    import json
    import pymupdf
    import pytest
    from app.core.document_ops import (
        auto_generate_toc,
        export_annotations_summary,
        export_toc_json,
        export_toc_markdown,
        remove_link,
    )

    for bad in (b"", "not-bytes"):
        with pytest.raises(ValueError):
            remove_link(bad, 0, 0)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            export_annotations_summary(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            export_toc_json(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            export_toc_markdown(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            auto_generate_toc(bad)  # type: ignore[arg-type]

    d = pymupdf.open()
    d.new_page()
    raw = d.tobytes()
    d.close()

    class _BoolTocDoc:
        def get_toc(self, simple=True):
            return [[True, "SkipBool", 1], [1, "SkipPgBool", False], [1, "Valid", 1]]

        def close(self):
            pass

    orig_open = pymupdf.open
    pymupdf.open = lambda *a, **kw: _BoolTocDoc()  # type: ignore[assignment]
    try:
        entries = json.loads(export_toc_json(raw))
        md = export_toc_markdown(raw)
    finally:
        pymupdf.open = orig_open  # type: ignore[assignment]
    assert entries == [{"level": 1, "title": "Valid", "page": 1}]
    assert "SkipBool" not in md and "SkipPgBool" not in md and "Valid" in md



def test_create_template_pdf_kinds_and_validation():
    import pymupdf
    import pytest
    from app.core.document_ops import PAGE_SIZE_PRESETS, create_template_pdf

    for kind in ("blank", "lined", "grid"):
        raw = create_template_pdf(kind=kind, pages=2, preset="Letter", spacing=24.0)
        d = pymupdf.open(stream=raw, filetype="pdf")
        try:
            assert len(d) == 2
            pw, ph = PAGE_SIZE_PRESETS["Letter"]
            assert abs(d[0].rect.width - pw) < 1.0 and abs(d[0].rect.height - ph) < 1.0
            if kind == "blank":
                assert len(d[0].get_drawings()) == 0
            else:
                assert len(d[0].get_drawings()) > 0
        finally:
            d.close()

    with pytest.raises(ValueError):
        create_template_pdf(kind="dots")
    with pytest.raises(ValueError):
        create_template_pdf(pages=0)
    with pytest.raises(ValueError):
        create_template_pdf(pages=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        create_template_pdf(preset="B5")
    with pytest.raises(ValueError):
        create_template_pdf(spacing=2.0)



def test_search_text_snippets_context_and_regex():
    import pymupdf
    import pytest
    from app.core.document_ops import search_text_snippets

    d = pymupdf.open()
    pg = d.new_page()
    pg.insert_text((30, 50), "Prefix text around target_token-42 and suffix text right after it.")
    raw = d.tobytes()
    d.close()

    hits = search_text_snippets(raw, "target_token-42", context_chars=12)
    assert len(hits) == 1
    assert hits[0]["page"] == 1 and hits[0]["match"] == "target_token-42"
    assert "around target_token-42 and" in hits[0]["context"]

    rhits = search_text_snippets(raw, r"target_token-\d+", is_regex=True)
    assert len(rhits) == 1

    with pytest.raises(ValueError):
        search_text_snippets(b"", "x")
    with pytest.raises(ValueError):
        search_text_snippets(raw, "")
    with pytest.raises(ValueError):
        search_text_snippets(raw, "[bad", is_regex=True)



def test_export_pages_as_images_zip_png_and_jpeg():
    import io
    import zipfile
    import pymupdf
    import pytest
    from app.core.document_ops import export_pages_as_images_zip

    d = pymupdf.open()
    d.new_page(width=200, height=200)
    d.new_page(width=200, height=200)
    raw = d.tobytes()
    d.close()

    zbytes, cnt = export_pages_as_images_zip(raw, dpi=72, fmt="png", base_name="slides.pdf")
    assert cnt == 2
    with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
        assert sorted(zf.namelist()) == ["slides_p001.png", "slides_p002.png"]

    zj, cnt_j = export_pages_as_images_zip(raw, dpi=72, fmt="jpeg", page_indices=[1])
    assert cnt_j == 1
    with zipfile.ZipFile(io.BytesIO(zj), "r") as zf:
        assert zf.namelist() == ["document_p002.jpg"]

    with pytest.raises(ValueError):
        export_pages_as_images_zip(b"")
    with pytest.raises(ValueError):
        export_pages_as_images_zip(raw, dpi=10)
    with pytest.raises(ValueError):
        export_pages_as_images_zip(raw, fmt="webp")



def test_get_page_word_counts_totals_and_per_page():
    import pymupdf
    import pytest
    from app.core.document_ops import get_page_word_counts

    d = pymupdf.open()
    p1 = d.new_page()
    p1.insert_text((30, 50), "One two three")
    p2 = d.new_page()
    p2.insert_text((30, 50), "Four five")
    raw = d.tobytes()
    d.close()

    rep = get_page_word_counts(raw)
    assert rep["page_count"] == 2
    assert rep["total_words"] == 5
    assert rep["pages"][0]["words"] == 3 and rep["pages"][1]["words"] == 2

    with pytest.raises(ValueError):
        get_page_word_counts(b"")
    with pytest.raises(ValueError):
        get_page_word_counts("bad")  # type: ignore[arg-type]



def test_export_metadata_markdown_escapes_pipes_and_renders_table():
    import pymupdf
    import pytest
    from app.core.document_ops import export_metadata_markdown, update_metadata

    d = pymupdf.open()
    d.new_page()
    raw = update_metadata(d.tobytes(), {"title": "Report | Q4", "author": "Ada"})
    d.close()

    md = export_metadata_markdown(raw)
    assert "# PDF Metadata" in md
    assert "| title | Report \\| Q4 |" in md
    assert "| author | Ada |" in md

    with pytest.raises(ValueError):
        export_metadata_markdown(b"")
    with pytest.raises(ValueError):
        export_metadata_markdown("bad")  # type: ignore[arg-type]



def test_find_scanned_or_blank_pages_partitions_cleanly():
    import pymupdf
    import pytest
    from app.core.document_ops import find_scanned_or_blank_pages

    d = pymupdf.open()
    p1 = d.new_page(width=200, height=200)
    p1.insert_text((20, 40), "Real text")
    p2 = d.new_page(width=200, height=200)
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 40), False)
    pix.set_rect(pix.irect, (80, 120, 160))
    p2.insert_image(pymupdf.Rect(20, 20, 120, 120), stream=pix.tobytes("png"))
    d.new_page(width=200, height=200)
    raw = d.tobytes()
    d.close()

    rep = find_scanned_or_blank_pages(raw)
    assert rep["image_only"] == [2]
    assert rep["blank"] == [3]
    assert rep["total_textless"] == 2

    with pytest.raises(ValueError):
        find_scanned_or_blank_pages(b"")
    with pytest.raises(ValueError):
        find_scanned_or_blank_pages("bad")  # type: ignore[arg-type]



def test_reorder_pages_by_list_reorders_and_subsets():
    import pymupdf
    import pytest
    from app.core.document_ops import reorder_pages_by_list

    d = pymupdf.open()
    for lbl in ("P1", "P2", "P3", "P4"):
        pg = d.new_page()
        pg.insert_text((30, 50), lbl)
    raw = d.tobytes()
    d.close()

    reord = reorder_pages_by_list(raw, "4, 2-3, 1")
    chk = pymupdf.open(stream=reord, filetype="pdf")
    try:
        assert [p.get_text().strip() for p in chk] == ["P4", "P2", "P3", "P1"]
    finally:
        chk.close()

    sub = reorder_pages_by_list(raw, "3, 1")
    chk2 = pymupdf.open(stream=sub, filetype="pdf")
    try:
        assert [p.get_text().strip() for p in chk2] == ["P3", "P1"]
    finally:
        chk2.close()

    with pytest.raises(ValueError):
        reorder_pages_by_list(b"", "1")
    with pytest.raises(ValueError):
        reorder_pages_by_list(raw, "99")



def test_m21_automation_and_cli_subcommands(tmp_path, capsys):
    import json
    import pymupdf
    from app.cli import main as cli_main
    from app.core.automation import execute_tool, list_tools
    from app.core.document_ops import update_metadata

    d = pymupdf.open()
    p1 = d.new_page()
    p1.insert_text((30, 50), "Alpha snippet target here")
    p2 = d.new_page()
    p2.insert_text((30, 50), "Beta second page")
    raw = update_metadata(d.tobytes(), {"title": "M21 Book", "author": "Ada"})
    d.close()

    src = tmp_path / "m21.pdf"
    src.write_bytes(raw)

    names = {t["name"] for t in list_tools()}
    for expected in (
        "pdf_new_template",
        "pdf_search_snippets",
        "pdf_pages_zip",
        "pdf_page_words",
        "pdf_meta_md",
        "pdf_reorder_pages",
    ):
        assert expected in names

    # Automation handlers
    tpl_auto = tmp_path / "tpl_auto.pdf"
    assert execute_tool("pdf_new_template", {"out_pdf": str(tpl_auto), "kind": "grid", "pages": 2})["pages"] == 2
    assert execute_tool("pdf_search_snippets", {"pdf": str(src), "pattern": "snippet"})["count"] == 1

    zip_auto = tmp_path / "pages_auto.zip"
    assert execute_tool("pdf_pages_zip", {"pdf": str(src), "out_zip": str(zip_auto), "dpi": 72})["count"] == 2
    assert execute_tool("pdf_page_words", {"pdf": str(src)})["total_words"] == 7
    assert "| title | M21 Book |" in execute_tool("pdf_meta_md", {"pdf": str(src)})["markdown"]

    ro_auto = tmp_path / "ro_auto.pdf"
    assert execute_tool("pdf_reorder_pages", {"pdf": str(src), "sequence": "2, 1", "out_pdf": str(ro_auto)})["bytes"] > 0

    # CLI subcommands
    tpl_cli = tmp_path / "tpl_cli.pdf"
    assert cli_main(["new-template", str(tpl_cli), "--kind", "lined", "--pages", "2"]) == 0
    assert tpl_cli.exists()
    capsys.readouterr()

    assert cli_main(["search-snippets", str(src), "snippet", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["count"] == 1

    zip_cli = tmp_path / "pages_cli.zip"
    assert cli_main(["pages-zip", str(src), str(zip_cli), "--dpi", "72", "--fmt", "jpeg"]) == 0
    assert "Wrote 2 page image(s)" in capsys.readouterr().out

    assert cli_main(["page-words", str(src), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["total_words"] == 7

    md_out = tmp_path / "meta.md"
    assert cli_main(["meta-md", str(src), str(md_out)]) == 0
    assert "| author | Ada |" in md_out.read_text(encoding="utf-8")

    ro_cli = tmp_path / "ro_cli.pdf"
    assert cli_main(["reorder-pages", str(src), "2, 1", str(ro_cli)]) == 0
    assert ro_cli.exists()



def test_page_box_resize_impose_form_io_guards_bug_193_to_197():
    import pymupdf
    import pytest
    from app.core.document_ops import (
        export_form_data,
        import_form_data,
        impose_pages,
        resize_pages,
        set_page_box,
    )

    for bad in (b"", "not-bytes"):
        with pytest.raises(ValueError):
            set_page_box(bad, "CropBox", (0, 0, 100, 100))  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            resize_pages(bad, 200, 200)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            impose_pages(bad, "2up")  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            export_form_data(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            import_form_data(bad, b"{}")  # type: ignore[arg-type]

    d = pymupdf.open()
    d.new_page()
    buf = bytearray(d.tobytes())
    d.close()
    assert isinstance(impose_pages(buf, "none"), bytes)



def test_forms_redact_sigs_unlock_guards_bug_198_to_202():
    import pymupdf
    import pytest
    from app.core.document_ops import (
        get_form_field_details,
        inspect_digital_signatures,
        reset_form_fields,
        search_and_redact_pdf,
        unlock_pdf,
    )

    for bad in (b"", "not-bytes"):
        with pytest.raises(ValueError):
            get_form_field_details(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            reset_form_fields(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            search_and_redact_pdf(bad, "x")  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            inspect_digital_signatures(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            unlock_pdf(bad)  # type: ignore[arg-type]

    d = pymupdf.open()
    d.new_page()
    buf = bytearray(d.tobytes())
    d.close()

    with pytest.raises(ValueError):
        search_and_redact_pdf(buf, "[unclosed", is_regex=True)

    out_r, cnt_r = reset_form_fields(buf)
    assert cnt_r == 0 and isinstance(out_r, bytes)
    out_s, cnt_s = search_and_redact_pdf(buf, "missing_token_xyz")
    assert cnt_s == 0 and isinstance(out_s, bytes)



def test_reverse_outline_order_keeps_children_under_parent():
    import pymupdf
    import pytest
    from app.core.document_ops import reverse_outline_order

    d = pymupdf.open()
    for _ in range(4):
        d.new_page()
    d.set_toc([[1, "Ch 1", 1], [2, "Sec 1.1", 2], [1, "Ch 2", 3], [2, "Sec 2.1", 4]])
    raw = d.tobytes()
    d.close()

    out, grp_cnt = reverse_outline_order(raw)
    assert grp_cnt == 2
    chk = pymupdf.open(stream=out, filetype="pdf")
    try:
        toc = chk.get_toc(simple=True)
        assert [t[1] for t in toc] == ["Ch 2", "Sec 2.1", "Ch 1", "Sec 1.1"]
    finally:
        chk.close()

    with pytest.raises(ValueError):
        reverse_outline_order(b"")



def test_shift_outline_pages_clamps_to_bounds():
    import pymupdf
    import pytest
    from app.core.document_ops import shift_outline_pages

    d = pymupdf.open()
    for _ in range(5):
        d.new_page()
    d.set_toc([[1, "A", 1], [1, "B", 3], [1, "C", 5]])
    raw = d.tobytes()
    d.close()

    out, cnt = shift_outline_pages(raw, 2)
    assert cnt == 2  # A:1->3, B:3->5, C:5->5 (clamped)
    chk = pymupdf.open(stream=out, filetype="pdf")
    try:
        assert [t[2] for t in chk.get_toc(simple=True)] == [3, 5, 5]
    finally:
        chk.close()

    with pytest.raises(ValueError):
        shift_outline_pages(b"", 1)
    with pytest.raises(ValueError):
        shift_outline_pages(raw, True)  # type: ignore[arg-type]



def test_export_form_fields_json_schema():
    import json
    import pymupdf
    import pytest
    from app.core.document_ops import add_form_field, export_form_fields_json

    d = pymupdf.open()
    d.new_page()
    raw = add_form_field(d.tobytes(), 0, "dropdown", "role", (30, 30, 180, 55), value="Admin", choices=["Admin", "User"])
    d.close()

    rows = json.loads(export_form_fields_json(raw))
    assert len(rows) == 1
    assert rows[0]["name"] == "role" and rows[0]["page"] == 1
    assert rows[0]["choices"] == ["Admin", "User"]

    with pytest.raises(ValueError):
        export_form_fields_json(b"")
    with pytest.raises(ValueError):
        export_form_fields_json("bad")  # type: ignore[arg-type]



def test_lock_form_fields_sets_read_only_without_flattening():
    import pymupdf
    import pytest
    from app.core.document_ops import add_form_field, get_form_field_details, lock_form_fields

    d = pymupdf.open()
    d.new_page()
    raw = add_form_field(d.tobytes(), 0, "text", "signer", (30, 30, 180, 55), value="Ada")
    d.close()

    locked_pdf, count = lock_form_fields(raw)
    assert count == 1
    details = get_form_field_details(locked_pdf)
    assert len(details) == 1 and details[0]["read_only"] is True and details[0]["value"] == "Ada"

    # Second call is a no-op returning immutable bytes
    buf = bytearray(locked_pdf)
    same, count2 = lock_form_fields(buf)
    assert count2 == 0 and isinstance(same, bytes)

    with pytest.raises(ValueError):
        lock_form_fields(b"")



def test_extract_head_tail_pages_head_tail_and_clamping():
    import pymupdf
    import pytest
    from app.core.document_ops import extract_head_tail_pages

    d = pymupdf.open()
    for lbl in ("P1", "P2", "P3", "P4"):
        pg = d.new_page()
        pg.insert_text((30, 50), lbl)
    raw = d.tobytes()
    d.close()

    head_b = extract_head_tail_pages(raw, 2, mode="head")
    tail_b = extract_head_tail_pages(raw, 2, mode="tail")
    dh = pymupdf.open(stream=head_b, filetype="pdf")
    dt = pymupdf.open(stream=tail_b, filetype="pdf")
    try:
        assert [p.get_text().strip() for p in dh] == ["P1", "P2"]
        assert [p.get_text().strip() for p in dt] == ["P3", "P4"]
    finally:
        dt.close()
        dh.close()

    with pytest.raises(ValueError):
        extract_head_tail_pages(b"", 1)
    with pytest.raises(ValueError):
        extract_head_tail_pages(raw, 0)
    with pytest.raises(ValueError):
        extract_head_tail_pages(raw, 1, mode="mid")
    with pytest.raises(ValueError):
        extract_head_tail_pages(raw, True)  # type: ignore[arg-type]



def test_audit_text_density_flags_sparse_pages():
    import pymupdf
    import pytest
    from app.core.document_ops import audit_text_density

    d = pymupdf.open()
    p1 = d.new_page()
    p1.insert_text((30, 50), "A" * 60)
    p1.insert_text((30, 70), "B" * 60)
    p2 = d.new_page()
    p2.insert_text((30, 50), "Short")
    raw = d.tobytes()
    d.close()

    rep = audit_text_density(raw, low_char_threshold=50)
    assert rep["page_count"] == 2
    assert rep["low_density_pages"] == [2]
    assert rep["avg_chars_per_page"] > 50

    with pytest.raises(ValueError):
        audit_text_density(b"")
    with pytest.raises(ValueError):
        audit_text_density(raw, low_char_threshold=-1)
    with pytest.raises(ValueError):
        audit_text_density(raw, low_char_threshold=True)  # type: ignore[arg-type]



def test_strip_pdf_javascript_removes_catalog_actions():
    import pymupdf
    import pytest
    from app.core.document_ops import strip_pdf_javascript

    d = pymupdf.open()
    d.new_page()
    clean_raw = d.tobytes()
    d.close()

    # Clean doc returns immutable bytes and 0
    buf = bytearray(clean_raw)
    out0, cnt0 = strip_pdf_javascript(buf)
    assert cnt0 == 0 and isinstance(out0, bytes)

    # Inject /OpenAction /JS dictionary into catalog
    d2 = pymupdf.open(stream=clean_raw, filetype="pdf")
    cat = d2.pdf_catalog()
    d2.xref_set_key(cat, "OpenAction", "<</S /JavaScript /JS (app.alert(1))>>")
    js_raw = d2.tobytes()
    d2.close()

    stripped, cnt = strip_pdf_javascript(js_raw)
    assert cnt >= 1
    d3 = pymupdf.open(stream=stripped, filetype="pdf")
    try:
        kind, _ = d3.xref_get_key(d3.pdf_catalog(), "OpenAction")
        assert kind == "null"
    finally:
        d3.close()

    with pytest.raises(ValueError):
        strip_pdf_javascript(b"")



def test_m22_automation_and_cli_subcommands(tmp_path, capsys):
    import json
    import pymupdf
    from app.cli import main as cli_main
    from app.core.automation import execute_tool, list_tools
    from app.core.document_ops import add_form_field

    d = pymupdf.open()
    for i in range(4):
        pg = d.new_page()
        pg.insert_text((30, 50), f"Page {i + 1} content")
    d.set_toc([[1, "One", 1], [1, "Two", 2]])
    raw = add_form_field(d.tobytes(), 0, "text", "username", (30, 80, 180, 105), value="grace")
    d.close()

    d2 = pymupdf.open(stream=raw, filetype="pdf")
    d2.xref_set_key(d2.pdf_catalog(), "OpenAction", "<</S /JavaScript /JS (app.beep())>>")
    src = tmp_path / "m22.pdf"
    src.write_bytes(d2.tobytes())
    d2.close()

    names = {t["name"] for t in list_tools()}
    for expected in (
        "pdf_shift_toc",
        "pdf_forms_schema",
        "pdf_lock_forms",
        "pdf_head_tail",
        "pdf_text_density",
        "pdf_strip_js",
    ):
        assert expected in names

    # Automation handlers
    st_auto = tmp_path / "st_auto.pdf"
    assert execute_tool("pdf_shift_toc", {"pdf": str(src), "offset": 2, "out_pdf": str(st_auto)})["shifted"] == 2
    assert execute_tool("pdf_forms_schema", {"pdf": str(src)})["count"] == 1

    lf_auto = tmp_path / "lf_auto.pdf"
    assert execute_tool("pdf_lock_forms", {"pdf": str(src), "out_pdf": str(lf_auto)})["locked"] == 1

    ht_auto = tmp_path / "ht_auto.pdf"
    assert execute_tool("pdf_head_tail", {"pdf": str(src), "count": 2, "mode": "tail", "out_pdf": str(ht_auto)})["bytes"] > 0
    assert execute_tool("pdf_text_density", {"pdf": str(src), "threshold": 50})["page_count"] == 4

    sj_auto = tmp_path / "sj_auto.pdf"
    assert execute_tool("pdf_strip_js", {"pdf": str(src), "out_pdf": str(sj_auto)})["removed"] >= 1

    # CLI subcommands
    st_cli = tmp_path / "st_cli.pdf"
    assert cli_main(["shift-toc", str(src), "1", str(st_cli)]) == 0
    assert "Shifted 2 bookmark(s)" in capsys.readouterr().out

    schema_out = tmp_path / "schema.json"
    assert cli_main(["forms-schema", str(src), str(schema_out)]) == 0
    assert json.loads(schema_out.read_text(encoding="utf-8"))[0]["name"] == "username"

    lf_cli = tmp_path / "lf_cli.pdf"
    assert cli_main(["lock-forms", str(src), str(lf_cli)]) == 0
    assert "Locked 1 field(s)" in capsys.readouterr().out

    ht_cli = tmp_path / "ht_cli.pdf"
    assert cli_main(["head-tail", str(src), "2", str(ht_cli), "--mode", "head"]) == 0
    assert ht_cli.exists()
    capsys.readouterr()

    assert cli_main(["text-density", str(src), "--threshold", "50", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["page_count"] == 4

    sj_cli = tmp_path / "sj_cli.pdf"
    assert cli_main(["strip-js", str(src), str(sj_cli)]) == 0
    assert "Stripped" in capsys.readouterr().out
