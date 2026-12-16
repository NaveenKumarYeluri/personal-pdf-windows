"""Deep tests for vector in-place text editing, font/color fidelity, reflow, Word-Flow, and redaction."""

from __future__ import annotations

from pathlib import Path

import pymupdf

from app.core.models import RedactionBox, StampItem, TextEditOp
from app.core.pdf_engine import PDFDocumentEngine, build_pdf_from_word_flow_html, create_sample_pdf_bytes

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SQL_PDF = FIXTURES / "SQL Server Advanced Concepts.pdf"


def test_in_place_edit_preserves_vector_text_fonts_and_colors():
    raw = SQL_PDF.read_bytes()
    eng = PDFDocumentEngine(raw, "SQL.pdf")
    blocks_p1 = eng.extract_text_blocks(0)
    assert len(blocks_p1) >= 4

    # Block starting with "Physically, SQL Server tables"
    target_blk = next(b for b in blocks_p1 if "Physically, SQL Server tables" in b.plain_text)
    assert target_blk.font_family == "Calibri"
    assert "<b>8 KB pages</b>" in target_blk.html

    new_html = (
        '<div style="font-family:Calibri,sans-serif;font-size:12pt;color:#000000;">'
        '<p>Edited <b>Vector Bold</b> and <span style="color:#2563eb">Royal Blue</span> paragraph text.</p>'
        "</div>"
    )
    op = TextEditOp(
        edit_id="e1",
        page_idx=0,
        orig_rect=target_blk.rect,
        target_rect=target_blk.rect,
        original_text=target_blk.plain_text,
        original_html=target_blk.html,
        new_text="Edited Vector Bold and Royal Blue paragraph text.",
        new_html=new_html,
        font_family="Calibri",
        font_size=12.0,
        color_hex="#000000",
        block_id=target_blk.block_id,
    )
    eng.set_in_place_edit(op)
    saved = eng.build_final_pdf_bytes()

    # Re-open saved PDF and verify REAL vector text (no PNG raster flattening, old text removed!)
    doc = pymupdf.open(stream=saved, filetype="pdf")
    p1 = doc[0]
    extracted = p1.get_text("text")
    assert "Edited Vector Bold" in extracted
    assert "Royal Blue" in extracted
    assert "Physically, SQL Server tables" not in extracted

    # Verify vector spans preserve blue color & bold flag
    spans = [
        sp
        for blk in p1.get_text("dict")["blocks"]
        if blk["type"] == 0
        for ln in blk["lines"]
        for sp in ln["spans"]
    ]
    assert any("Royal Blue" in s["text"] and f"#{s['color']:06x}".lower() == "#2563eb" for s in spans)
    assert any("Vector Bold" in s["text"] and (s["flags"] & 16 or "bold" in s["font"].lower()) for s in spans)
    # Diagram image on Page 1 must remain intact
    assert len(p1.get_images()) >= 1
    doc.close()


def test_multi_paragraph_growth_reflows_down_and_cascades_across_pages():
    raw = SQL_PDF.read_bytes()
    eng = PDFDocumentEngine(raw, "SQL.pdf")
    orig_pages = eng.page_count
    blocks_p1 = eng.extract_text_blocks(0)
    b1 = next(b for b in blocks_p1 if "Physically, SQL Server tables" in b.plain_text)
    b_heap = next(b for b in blocks_p1 if "In the Heap table" in b.plain_text)

    # Expand paragraph 1 by 8 long paragraphs so content MUST cascade onto Page 2!
    extra_paras = "".join(
        f"<p>Added paragraph {i}: SQL Server storage engine manages data extents, IAM allocations, "
        f"and page splits reliably across pages without losing text or clipping margins.</p>"
        for i in range(1, 10)
    )
    op1 = TextEditOp(
        edit_id="grow1",
        page_idx=0,
        orig_rect=b1.rect,
        target_rect=b1.rect,
        original_text=b1.plain_text,
        original_html=b1.html,
        new_text="Added paragraphs",
        new_html=f'<div style="font-family:Calibri,sans-serif;font-size:12pt;color:#000000;">{extra_paras}</div>',
        font_family="Calibri",
        font_size=12.0,
        color_hex="#000000",
        reflow_enabled=True,
        block_id=b1.block_id,
    )
    eng.set_in_place_edit(op1)
    saved = eng.build_final_pdf_bytes()

    doc = pymupdf.open(stream=saved, filetype="pdf")
    assert len(doc) >= orig_pages
    p1_text = doc[0].get_text("text")
    p2_text = doc[1].get_text("text")
    assert "Added paragraph 1" in p1_text
    # Overflow paragraphs or shifted Heap Table section must appear cleanly on Page 2
    assert (
        ("Added paragraph 9" in p2_text)
        or ("Heap Table:" in p2_text)
        or ("for the rows in the heap table" in p2_text)
    )

    # Verify Page 1 respects safe bottom margin (no text ink below page_h - 24pt)
    safe_y = doc[0].rect.height - 24.0
    for blk in doc[0].get_text("dict")["blocks"]:
        if blk["type"] == 0 and any(s["text"].strip() for l in blk["lines"] for s in l["spans"]):
            assert blk["bbox"][3] <= safe_y + 4.0, f"Block violated bottom margin: {blk['bbox']}"
    doc.close()

    # Now test sequential edit of a shifted paragraph AFTER Paragraph 1 was expanded (with small expansion keeping b_heap on p1 or p2)
    eng2 = PDFDocumentEngine(raw, "SQL.pdf")
    small_grow = TextEditOp(
        edit_id="small1",
        page_idx=0,
        orig_rect=b1.rect,
        target_rect=b1.rect,
        original_text=b1.plain_text,
        original_html=b1.html,
        new_text="First paragraph slightly taller.\nSecond line added.",
        new_html='<div style="font-family:Calibri,sans-serif;font-size:12pt;color:#000000;"><p>First paragraph slightly taller.</p><p>Second line added.</p><p>Third line added.</p><p>Fourth line added.</p></div>',
        font_family="Calibri",
        font_size=12.0,
        color_hex="#000000",
        reflow_enabled=True,
        block_id=b1.block_id,
    )
    eng2.set_in_place_edit(small_grow)
    # Locate Heap block from preview after first edit
    p1_preview_blocks = eng2.extract_text_blocks(0)
    heap_preview = next((b for b in p1_preview_blocks if "In the Heap table" in b.plain_text), None)
    if heap_preview is None:
        p2_preview_blocks = eng2.extract_text_blocks(1)
        heap_preview = next(b for b in p2_preview_blocks if "In the Heap table" in b.plain_text)
    assert heap_preview.base_block_id == b_heap.block_id

    op2 = TextEditOp(
        edit_id="edit_heap",
        page_idx=heap_preview.base_page_idx,
        orig_rect=heap_preview.base_rect,
        target_rect=heap_preview.base_rect,
        original_text=heap_preview.plain_text,
        original_html=heap_preview.html,
        new_text="Heap table updated cleanly!",
        new_html='<div style="font-family:Calibri,sans-serif;font-size:12pt;color:#000000;"><p>Heap table updated cleanly!</p></div>',
        font_family="Calibri",
        font_size=12.0,
        color_hex="#000000",
        reflow_enabled=True,
        block_id=heap_preview.base_block_id,
    )
    eng2.set_in_place_edit(op2)
    final2 = eng2.build_final_pdf_bytes()
    doc2 = pymupdf.open(stream=final2, filetype="pdf")
    full_txt = "\n".join(pg.get_text("text") for pg in doc2)
    assert "First paragraph slightly taller." in full_txt
    assert "Heap table updated cleanly!" in full_txt
    assert "data rows are not stored in any" not in full_txt
    doc2.close()


def test_word_flow_story_and_true_redaction():
    long_html = "<h2>Document Title</h2>" + "".join(
        f"<p>Paragraph #{i}: Crisp vector Word-Flow output spanning multiple pages cleanly.</p>"
        for i in range(1, 55)
    )
    pdf_bytes = build_pdf_from_word_flow_html(long_html)
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    assert len(doc) >= 2
    assert "Paragraph #1:" in doc[0].get_text("text")
    assert "Paragraph #54:" in doc[-1].get_text("text")
    doc.close()

    # True redaction permanently removes underlying sensitive text from sample PDF
    sample = create_sample_pdf_bytes()
    eng = PDFDocumentEngine(sample, "sample.pdf")
    hits = eng.search_text("Vector In-Place Text Editing")
    assert len(hits) >= 1
    r = hits[0].rect
    eng.redactions.setdefault(0, []).append(RedactionBox(page_idx=0, rect=(r[0] - 2, r[1] - 2, r[2] + 2, r[3] + 2)))
    eng.stamps.setdefault(0, []).append(StampItem(page_idx=0, kind="stamp", rect=(300, 300, 440, 345), text="APPROVED"))
    redacted_bytes = eng.build_final_pdf_bytes()
    d_red = pymupdf.open(stream=redacted_bytes, filetype="pdf")
    assert "Vector In-Place Text Editing" not in d_red[0].get_text("text")
    assert "APPROVED" in d_red[0].get_text("text")
    d_red.close()


def test_add_text_and_reediting_new_block_preserves_and_overflows():
    sample = create_sample_pdf_bytes()
    eng = PDFDocumentEngine(sample, "sample.pdf")

    op1 = TextEditOp(
        edit_id="new1",
        page_idx=0,
        orig_rect=(50.0, 500.0, 290.0, 528.0),
        target_rect=(50.0, 500.0, 290.0, 528.0),
        original_text="",
        original_html="",
        new_text="First Added Text",
        new_html='<div style="font-family:Calibri,sans-serif;font-size:12pt;color:#000000;"><p>First Added Text</p></div>',
        font_family="Calibri",
        font_size=12.0,
        color_hex="#000000",
        is_new_block=True,
        block_id="new_blk001",
    )
    eng.set_in_place_edit(op1)
    preview_blocks = eng.extract_text_blocks(0)
    added_blk = next(b for b in preview_blocks if b.base_block_id == "new_blk001")
    assert added_blk.is_new_block is True
    assert "First Added Text" in added_blk.plain_text

    # Re-editing the newly added block (even with is_new_block=False) must update rather than drop it
    op2 = TextEditOp(
        edit_id="new2",
        page_idx=added_blk.base_page_idx,
        orig_rect=added_blk.base_rect,
        target_rect=added_blk.base_rect,
        original_text=added_blk.plain_text,
        original_html=added_blk.html,
        new_text="Updated Added Text",
        new_html='<div style="font-family:Calibri,sans-serif;font-size:12pt;color:#000000;"><p>Updated Added Text</p></div>',
        font_family="Calibri",
        font_size=12.0,
        color_hex="#000000",
        is_new_block=False,
        block_id=added_blk.base_block_id,
    )
    eng.set_in_place_edit(op2)
    saved = eng.build_final_pdf_bytes()
    doc = pymupdf.open(stream=saved, filetype="pdf")
    p0_txt = doc[0].get_text("text")
    assert "Updated Added Text" in p0_txt
    assert "First Added Text" not in p0_txt
    doc.close()

    # Added text near bottom margin with many lines must overflow cleanly onto next page
    long_paras = "".join(f"<p>Overflow added line {i}: testing bottom margin flow.</p>" for i in range(1, 8))
    op_bottom = TextEditOp(
        edit_id="new_bot",
        page_idx=0,
        orig_rect=(50.0, 760.0, 340.0, 788.0),
        target_rect=(50.0, 760.0, 340.0, 788.0),
        original_text="",
        original_html="",
        new_text="Overflow added line",
        new_html=f'<div style="font-family:Calibri,sans-serif;font-size:12pt;color:#000000;">{long_paras}</div>',
        font_family="Calibri",
        font_size=12.0,
        color_hex="#000000",
        is_new_block=True,
        block_id="new_bot001",
    )
    eng2 = PDFDocumentEngine(sample, "sample.pdf")
    eng2.set_in_place_edit(op_bottom)
    doc2 = pymupdf.open(stream=eng2.build_final_pdf_bytes(), filetype="pdf")
    assert "Overflow added line 1" in doc2[0].get_text("text")
    assert "Overflow added line 7" in doc2[1].get_text("text")
    doc2.close()


def test_clear_block_to_empty_and_vector_find_replace():
    raw = SQL_PDF.read_bytes()
    eng = PDFDocumentEngine(raw, "SQL.pdf")
    blocks_p1 = eng.extract_text_blocks(0)
    target = next(b for b in blocks_p1 if "Physical Implementation" in b.plain_text)
    y_next_before = next(b for b in blocks_p1 if "Physically, SQL Server tables" in b.plain_text).rect[1]

    eng.set_in_place_edit(
        TextEditOp(
            edit_id="clear1",
            page_idx=0,
            orig_rect=target.rect,
            target_rect=target.rect,
            original_text=target.plain_text,
            original_html=target.html,
            new_text="",
            new_html='<div style="font-family:Calibri,sans-serif;font-size:14pt;"><p>&nbsp;</p></div>',
            font_family="Calibri",
            font_size=14.0,
            color_hex="#000000",
            block_id=target.block_id,
        )
    )
    after_blocks = eng.extract_text_blocks(0)
    assert not any(b.base_block_id == target.block_id for b in after_blocks)
    y_next_after = next(b for b in after_blocks if "Physically, SQL Server tables" in b.plain_text).rect[1]
    assert abs(y_next_after - y_next_before) < 1.0

    # Vector Find & Replace preserves inline bold while replacing across spans
    eng2 = PDFDocumentEngine(raw, "SQL.pdf")
    changes, n_hits = eng2.replace_text_in_blocks(
        "8 KB pages", "16 KB extents", case_sensitive=True, whole_word=True, replace_all=True
    )
    assert n_hits >= 1 and len(changes) >= 1
    out = eng2.build_final_pdf_bytes()
    doc = pymupdf.open(stream=out, filetype="pdf")
    assert "16 KB extents" in doc[0].get_text("text")
    assert "8 KB pages" not in doc[0].get_text("text")
    spans = [
        sp
        for b in doc[0].get_text("dict")["blocks"]
        if b["type"] == 0
        for ln in b["lines"]
        for sp in ln["spans"]
    ]
    assert any("16 KB extents" in sp["text"] and (sp["flags"] & 16 or "bold" in sp["font"].lower()) for sp in spans)
    doc.close()


def test_heading_edit_preserves_bold_and_does_not_shift_page():
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from app.core.pdf_engine import qt_html_to_clean_html
    from app.ui.text_editor import InPlaceTextEditor

    _app = QApplication.instance() or QApplication([])
    raw = SQL_PDF.read_bytes()
    eng = PDFDocumentEngine(raw, "SQL.pdf")
    orig_pages = eng.page_count
    blocks_p1 = eng.extract_text_blocks(0)
    heading = next(b for b in blocks_p1 if "Physical Implementation:" in b.plain_text)
    below_y0 = next(b for b in blocks_p1 if "Physically, SQL Server tables" in b.plain_text).rect[1]
    bottom_y0 = next(b for b in blocks_p1 if "When you store data" in b.plain_text).rect[1]

    ed = InPlaceTextEditor(heading, zoom=1.4)
    ed.selectAll()
    QTest.keyClicks(ed, "Physical Design:")
    clean_html = qt_html_to_clean_html(
        ed.export_unscaled_html(),
        default_font=heading.font_family,
        default_size_pt=heading.font_size,
        default_color=heading.color_hex,
        line_height_ratio=heading.line_height_ratio,
    )
    eng.set_in_place_edit(
        TextEditOp(
            edit_id="head1",
            page_idx=0,
            orig_rect=heading.rect,
            target_rect=heading.rect,
            original_text=heading.plain_text,
            original_html=heading.html,
            new_text="Physical Design:",
            new_html=clean_html,
            font_family=heading.font_family,
            font_size=heading.font_size,
            color_hex=heading.color_hex,
            line_height_ratio=heading.line_height_ratio,
            reflow_enabled=True,
            block_id=heading.block_id,
        )
    )
    out = eng.build_final_pdf_bytes()
    doc = pymupdf.open(stream=out, filetype="pdf")
    assert len(doc) == orig_pages
    spans = [
        sp
        for b in doc[0].get_text("dict")["blocks"]
        if b["type"] == 0
        for ln in b["lines"]
        for sp in ln["spans"]
    ]
    assert any("Physical Design:" in sp["text"] and (sp["flags"] & 16 or "bold" in sp["font"].lower()) for sp in spans)
    doc.close()

    after_p1 = eng.extract_text_blocks(0)
    assert abs(next(b for b in after_p1 if "Physically, SQL Server tables" in b.plain_text).rect[1] - below_y0) < 0.5
    assert abs(next(b for b in after_p1 if "When you store data" in b.plain_text).rect[1] - bottom_y0) < 0.5


def test_edit_text_build_is_fast_with_curated_font_archive():
    import time
    from app.core.fonts import get_font_resources_for_html

    css, _arch = get_font_resources_for_html('<div style="font-family:\'Calibri\',sans-serif;"><p>Test</p></div>')
    assert '"Calibri"' in css
    assert '"Impact"' not in css

    raw = SQL_PDF.read_bytes()
    eng = PDFDocumentEngine(raw, "SQL.pdf")
    b1 = next(b for b in eng.extract_text_blocks(0) if "Physically, SQL Server tables" in b.plain_text)

    # Warm once then verify repeated edit builds stay well below 1.5s (previously 4-6s+)
    eng.set_in_place_edit(
        TextEditOp(
            edit_id="perf1",
            page_idx=0,
            orig_rect=b1.rect,
            target_rect=b1.rect,
            original_text=b1.plain_text,
            original_html=b1.html,
            new_text="Fast edited paragraph text.",
            new_html='<div style="font-family:\'Calibri\',sans-serif;font-size:12pt;"><p>Fast edited paragraph text.</p></div>',
            font_family=b1.font_family,
            font_size=b1.font_size,
            color_hex=b1.color_hex,
            block_id=b1.block_id,
        )
    )
    t0 = time.perf_counter()
    eng.build_bytes_with_text_edits(raw)
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.5, f"build_bytes_with_text_edits took {elapsed:.2f}s"


def test_watermark_overlay_exports_with_custom_font_rotation_and_color():
    from app.core.pdf_engine import create_blank_pdf_bytes

    eng = PDFDocumentEngine(create_blank_pdf_bytes(), "wm.pdf")
    wm = StampItem(
        page_idx=0,
        kind="watermark",
        rect=(120.0, 320.0, 480.0, 420.0),
        text="INTERNAL ONLY",
        color_hex="#2563eb",
        font_size=36.0,
        opacity=0.45,
        rotation=-30.0,
        font_family="Times New Roman",
    )
    eng.stamps[0] = [wm]
    out = eng.build_final_pdf_bytes()
    doc = pymupdf.open(stream=out, filetype="pdf")
    p = doc[0]
    assert "INTERNAL ONLY" in p.get_text("text").replace("\xa0", " ")
    spans = [
        sp
        for b in p.get_text("dict")["blocks"]
        if b["type"] == 0
        for ln in b["lines"]
        for sp in ln["spans"]
    ]
    assert any("INTERNAL" in sp["text"] and f"#{sp['color']:06x}".lower() == "#2563eb" for sp in spans)
    assert any("times" in sp["font"].lower() for sp in spans)
    doc.close()


def test_replace_text_preserves_paragraph_spacing_and_whole_word_search():
    from app.core.pdf_engine import create_blank_pdf_bytes

    eng = PDFDocumentEngine(create_blank_pdf_bytes(), "multi.pdf")
    eng.set_in_place_edit(
        TextEditOp(
            edit_id="m1",
            page_idx=0,
            orig_rect=(50.0, 50.0, 300.0, 140.0),
            target_rect=(50.0, 50.0, 300.0, 140.0),
            original_text="",
            original_html="",
            new_text="Alpha\nBeta",
            new_html='<div style="font-family:Calibri;font-size:12pt;"><p>Alpha</p><p>Beta</p></div>',
            font_family="Calibri",
            font_size=12.0,
            color_hex="#000000",
            is_new_block=True,
            block_id="new_multi",
        )
    )
    changes, cnt = eng.replace_text_in_blocks("Alpha", "Omega")
    assert cnt == 1 and len(changes) == 1
    assert changes[0][0].new_text == "Omega Beta"

    doc = pymupdf.open()
    pg = doc.new_page(width=500, height=300)
    pg.insert_text((40, 100), "catalog concatenate cat", fontsize=32)
    eng_ww = PDFDocumentEngine(doc.tobytes(), "ww.pdf")
    doc.close()
    hits = eng_ww.search_text("cat", whole_word=True)
    assert len(hits) == 1
    assert hits[0].rect[0] > 200.0


def test_expanded_windows_font_discovery_resolution_and_html_embedding():
    from app.core.fonts import (
        available_ui_fonts,
        get_font_resources_for_html,
        resolve_pdf_font_name,
    )
    from app.core.pdf_engine import TextEditOp, create_blank_pdf_bytes

    fonts = available_ui_fonts()
    assert len(fonts) > 30
    for expected in (
        "Arial Black",
        "Bahnschrift",
        "Candara",
        "Constantia",
        "Corbel",
        "Franklin Gothic Medium",
        "Lucida Console",
    ):
        assert expected in fonts
    for excluded in ("Webdings", "Wingdings", "Wingdings 2", "Segoe MDL2 Assets"):
        assert excluded not in fonts

    assert resolve_pdf_font_name("ABCDEF+Candara-Bold") == ("Candara", True, False)
    assert resolve_pdf_font_name("XYZABC+Constantia-Italic") == ("Constantia", False, True)
    assert resolve_pdf_font_name("MNOPQR+FranklinGothicMedium") == ("Franklin Gothic Medium", False, False)
    assert resolve_pdf_font_name("QWERTY+ArialBlack") == ("Arial Black", False, False)
    assert resolve_pdf_font_name("ABCDEF+MinionPro-Regular")[0] in (
        "Garamond",
        "Book Antiqua",
        "Palatino Linotype",
        "Georgia",
        "Times New Roman",
    )
    assert resolve_pdf_font_name("ABCDEF+LiberationMono-Bold") == ("Consolas", True, False)
    assert resolve_pdf_font_name("XYZ123+PropFont", flags=pymupdf.TEXT_FONT_SERIFED)[0] in (
        "Book Antiqua",
        "Garamond",
        "Bookman Old Style",
        "Calibri",
        "Segoe UI",
    )
    assert resolve_pdf_font_name("XYZ123+PropMono", flags=pymupdf.TEXT_FONT_MONOSPACED)[0] == "Consolas"

    # Round-trip editing a dynamic Windows Registry font preserves its vector font in exported PDF
    src_html = '<div style="font-family:\'Franklin Gothic Medium\',sans-serif;font-size:13pt;"><p>Original Franklin text.</p></div>'
    css, arch = get_font_resources_for_html(src_html)
    assert '"Franklin Gothic Medium"' in css and arch is not None
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_htmlbox((60, 80, 480, 200), src_html, css=css, archive=arch)
    fg_pdf = doc.tobytes(deflate=True)
    doc.close()

    eng = PDFDocumentEngine(fg_pdf, "franklin.pdf")
    blk = next(b for b in eng.extract_text_blocks(0) if "Original Franklin" in b.plain_text)
    assert blk.font_family == "Franklin Gothic Medium"

    eng.set_in_place_edit(
        TextEditOp(
            edit_id="fg_edit",
            page_idx=0,
            orig_rect=blk.rect,
            target_rect=blk.rect,
            original_text=blk.plain_text,
            original_html=blk.html,
            new_text="Edited Franklin copy.",
            new_html='<div style="font-family:\'Franklin Gothic Medium\',sans-serif;font-size:13pt;"><p>Edited Franklin copy.</p></div>',
            font_family=blk.font_family,
            font_size=blk.font_size,
            color_hex=blk.color_hex,
            block_id=blk.block_id,
        )
    )
    out = eng.build_final_pdf_bytes()
    d_out = pymupdf.open(stream=out, filetype="pdf")
    spans = [
        sp
        for b in d_out[0].get_text("dict")["blocks"]
        if b["type"] == 0
        for ln in b["lines"]
        for sp in ln["spans"]
    ]
    assert any("Edited" in sp["text"] and "franklin" in sp["font"].lower() for sp in spans)
    d_out.close()


def test_find_block_at_prefers_new_overlapping_block():
    sample = create_sample_pdf_bytes()
    eng = PDFDocumentEngine(sample, "overlap.pdf")
    para = next(b for b in eng.extract_text_blocks(0) if "Click any paragraph" in b.plain_text)

    # Place a newly added block inside the trailing area of an existing paragraph's rect
    nx0 = para.rect[2] - 120.0
    ny0 = para.rect[3] - 16.0
    op = TextEditOp(
        edit_id="new_ov",
        page_idx=0,
        orig_rect=(nx0, ny0, nx0 + 120.0, ny0 + 20.0),
        target_rect=(nx0, ny0, nx0 + 120.0, ny0 + 20.0),
        original_text="",
        original_html="",
        new_text="Inline Tag",
        new_html='<div style="font-family:Calibri,sans-serif;font-size:11pt;color:#000000;"><p>Inline Tag</p></div>',
        font_family="Calibri",
        font_size=11.0,
        color_hex="#000000",
        is_new_block=True,
        block_id="new_overlap_01",
    )
    eng.set_in_place_edit(op)
    hit = eng.find_block_at(0, nx0 + 20.0, ny0 + 8.0)
    assert hit is not None
    assert hit.block_id == "new_overlap_01"
    assert "Inline Tag" in hit.plain_text


def test_tounicode_cmap_repairs_parentheses_hyphens_and_spaces_across_fonts():
    sample_phrase = "(OLAP) (RID) (IAM) varchar(max) non-clustered implementation 100-200"
    for fam in ("Calibri", "Arial", "Times New Roman", "Consolas"):
        html = (
            f"<div style=\"font-family:'{fam}',sans-serif;font-size:11pt;color:#000000;\">"
            f"<p>{sample_phrase}</p></div>"
        )
        pdf_bytes = build_pdf_from_word_flow_html(html)
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        extracted = " ".join(doc[0].get_text("text").split())
        assert extracted == sample_phrase
        for bad in ("\ufd3e", "\ufd3f", "\u2010", "\u00a0", "\u00ad", "\u019f"):
            assert bad not in doc[0].get_text("text")
        assert len(doc[0].search_for("(OLAP)")) == 1
        assert len(doc[0].search_for("non-clustered")) == 1
        doc.close()

    # In-place edits with Calibri must also export clean parentheses and hyphens
    sample = create_sample_pdf_bytes()
    eng = PDFDocumentEngine(sample, "tounicode_inplace.pdf")
    blk = eng.extract_text_blocks(0)[1]
    op = TextEditOp(
        edit_id="cmap_ip",
        page_idx=0,
        orig_rect=blk.rect,
        target_rect=blk.rect,
        original_text=blk.plain_text,
        original_html=blk.html,
        new_text="Added (OLAP) and non-clustered check.",
        new_html='<div style="font-family:Calibri,sans-serif;font-size:11pt;color:#000000;"><p>Added (OLAP) and non-clustered check.</p></div>',
        font_family="Calibri",
        font_size=11.0,
        color_hex="#000000",
        block_id=blk.block_id,
    )
    eng.set_in_place_edit(op)
    final_pdf = eng.build_final_pdf_bytes()
    d2 = pymupdf.open(stream=final_pdf, filetype="pdf")
    p0_txt = d2[0].get_text("text")
    assert "Added (OLAP) and non-clustered check." in " ".join(p0_txt.split())
    assert "\ufd3e" not in p0_txt and "\ufd3f" not in p0_txt and "\u2010" not in p0_txt
    d2.close()


def test_extract_preserves_alignment_code_line_breaks_links_and_dark_box():
    from PySide6.QtWidgets import QApplication
    from app.ui.text_editor import InPlaceTextEditor

    _app = QApplication.instance() or QApplication([])
    eng = PDFDocumentEngine(SQL_PDF.read_bytes(), "SQL.pdf")

    p0_blocks = eng.extract_text_blocks(0)
    title = next(b for b in p0_blocks if "SQL Server Table Structure" in b.plain_text)
    assert title.align == "center"
    assert "text-align:center" in title.html

    body = next(b for b in p0_blocks if "Physically, SQL Server tables" in b.plain_text)
    assert body.align == "left"

    heap_para = next(b for b in p0_blocks if "sys.partitions" in b.plain_text)
    assert "https://docs.microsoft.com/en-us/sql/relational-databases/system-catalog-views/sys-partitions-transact-sql" in heap_para.html

    p4_blocks = eng.extract_text_blocks(4)
    idx_title = next(b for b in p4_blocks if "SQL Server index structure" in b.plain_text)
    assert idx_title.align == "center"

    sql_blk = next(b for b in p4_blocks if "SELECT Obj.name" in b.plain_text)
    assert "\n" in sql_blk.plain_text
    assert "<br/>" in sql_blk.html
    assert "FROM sys.allocation_units" in sql_blk.plain_text
    assert "WHERE Obj.name" in sql_blk.plain_text
    assert "background-color:#333333" in sql_blk.html.lower()

    ed = InPlaceTextEditor(sql_blk, zoom=1.0)
    assert "background-color: #333333" in ed.styleSheet().lower()


def test_word_flow_preserves_images_dark_code_boxes_and_light_ink_contrast():
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QImage, QTextDocument
    from PySide6.QtWidgets import QApplication
    from app.core.pdf_engine import build_word_flow_document
    from app.ui.dialogs import WordFlowDialog

    _app = QApplication.instance() or QApplication([])
    eng = PDFDocumentEngine(SQL_PDF.read_bytes(), "SQL.pdf")
    wf_doc = build_word_flow_document(eng)
    assert len(wf_doc.image_resources) == 20
    assert len(wf_doc.image_order) == 20
    assert "wf_img_p0_0.png" in wf_doc.initial_html
    assert wf_doc.initial_html.index("Physically, SQL Server tables") < wf_doc.initial_html.index("wf_img_p0_0.png")
    assert wf_doc.initial_html.index("wf_img_p0_0.png") < wf_doc.initial_html.index("In the Heap table")

    dlg = WordFlowDialog(wf_doc.initial_html, image_resources=wf_doc.image_resources)
    res_img = dlg.editor.document().resource(QTextDocument.ImageResource, QUrl("wf_img_p0_0.png"))
    assert isinstance(res_img, QImage) and not res_img.isNull()

    rebuilt = build_pdf_from_word_flow_html(
        dlg.get_html(),
        page_size=eng.get_page_size(0),
        image_resources=wf_doc.image_resources,
    )
    d = pymupdf.open(stream=rebuilt, filetype="pdf")
    total_imgs = sum(len(pg.get_image_info()) for pg in d)
    assert total_imgs == 20
    full_txt = "\n".join(pg.get_text("text") for pg in d)
    assert "(OLAP)" in full_txt and "(RID)" in full_txt and "non-clustered" in full_txt
    assert "\ufd3e" not in full_txt and "\ufd3f" not in full_txt and "\u2010" not in full_txt
    assert "1. SELECT Obj.name" in full_txt
    assert "FROM sys.allocation_units" in full_txt
    assert "WHERE Obj.name" in full_txt
    # Dark code background drawing must be painted behind the SQL code block
    has_dark_box = any(
        d_item.get("fill")
        and max(d_item["fill"]) < 0.35
        and d_item["rect"].width > 120
        for pg in d
        for d_item in pg.get_drawings()
    )
    assert has_dark_box
    d.close()

    # White ink inside a white-background paragraph must automatically darken to stay legible
    contrast_pdf = build_pdf_from_word_flow_html(
        '<div><p><span style="color:#ffffff;">Hidden White Ink</span></p></div>'
    )
    dc = pymupdf.open(stream=contrast_pdf, filetype="pdf")
    spans = [
        sp
        for b in dc[0].get_text("dict")["blocks"]
        if b["type"] == 0
        for ln in b["lines"]
        for sp in ln["spans"]
    ]
    assert any("Hidden White Ink" in s["text"] and s["color"] != 0xFFFFFF for s in spans)
    dc.close()


def test_plan_word_flow_edits_handles_anchor_overwrite_split_and_image_fallback():
    from PySide6.QtGui import QTextCursor
    from PySide6.QtWidgets import QApplication
    from app.core.pdf_engine import build_word_flow_document, plan_word_flow_edits
    from app.ui.dialogs import WordFlowDialog

    _app = QApplication.instance() or QApplication([])
    eng = PDFDocumentEngine(SQL_PDF.read_bytes(), "SQL.pdf")
    wf_doc = build_word_flow_document(eng)

    # 1. Overwrite entire Paragraph 1 (deleting position-0 anchor) and split into two paragraphs with Enter
    dlg = WordFlowDialog(wf_doc.initial_html, image_resources=wf_doc.image_resources)
    cur = dlg.editor.document().find("Physically, SQL Server tables")
    assert not cur.isNull()
    cur.movePosition(QTextCursor.StartOfBlock)
    cur.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
    cur.insertText("Replaced Paragraph One.\nSecond New Paragraph.")
    changes = plan_word_flow_edits(dlg.get_baseline_html(), dlg.get_html(), wf_doc)
    assert changes is not None and len(changes) == 1
    op, prev = changes[0]
    assert prev is None
    assert op.block_id == "p0_b3_0"
    assert "Replaced Paragraph One." in op.new_text
    assert "Second New Paragraph." in op.new_text

    # 2. Removing an embedded image forces fallback to Story rebuild (plan returns None)
    cur_html = dlg.get_html().replace("wf_img_p0_0.png", "removed_img.png")
    assert plan_word_flow_edits(dlg.get_baseline_html(), cur_html, wf_doc) is None


def test_search_text_finds_ligature_healed_matches_and_respects_flags():
    eng = PDFDocumentEngine(SQL_PDF.read_bytes(), "SQL.pdf")

    impl_hits = eng.search_text("implementation")
    assert len(impl_hits) == eng.count_block_matches("implementation") == 1
    assert impl_hits[0].page_idx == 0

    for term, expected in [("partition", 15), ("allocation", 21), ("specific", 9), ("Physical Implementation", 1)]:
        hits = eng.search_text(term)
        assert len(hits) == eng.count_block_matches(term) == expected

    assert len(eng.search_text("Implementation", case_sensitive=True)) == 1
    assert len(eng.search_text("implementation", case_sensitive=True)) == 0
    assert len(eng.search_text("partition", whole_word=True)) == 8


def test_reflow_preserves_centered_heading_smask_image_split_dedup_and_toc_save():
    import io
    from PIL import Image
    from PySide6.QtWidgets import QApplication
    from app.core.pdf_engine import build_word_flow_document, qt_html_to_clean_html
    from app.ui.text_editor import InPlaceTextEditor

    _app = QApplication.instance() or QApplication([])

    # 1. Centered heading on Page 4 stays single-line centered after code block reflows it down
    eng = PDFDocumentEngine(SQL_PDF.read_bytes(), "SQL.pdf")
    p4 = eng.extract_text_blocks(4)
    sql_blk = next(b for b in p4 if "SELECT Obj.name" in b.plain_text)
    ed = InPlaceTextEditor(sql_blk, zoom=1.0)
    ed.insertPlainText("-- line 1\n-- line 2\n-- line 3\n-- line 4\n-- line 5\n")
    clean = qt_html_to_clean_html(
        ed.export_unscaled_html(),
        default_font=sql_blk.font_family,
        default_size_pt=sql_blk.font_size,
        default_color=sql_blk.color_hex,
        line_height_ratio=sql_blk.line_height_ratio,
    )
    eng.set_in_place_edit(
        TextEditOp(
            edit_id="sql_grow",
            page_idx=4,
            orig_rect=sql_blk.rect,
            target_rect=sql_blk.rect,
            original_text=sql_blk.plain_text,
            original_html=sql_blk.html,
            new_text=ed.toPlainText().strip(),
            new_html=clean,
            font_family=sql_blk.font_family,
            font_size=sql_blk.font_size,
            color_hex=sql_blk.color_hex,
            line_height_ratio=sql_blk.line_height_ratio,
            block_id=sql_blk.block_id,
        )
    )
    out = eng.build_final_pdf_bytes()
    d_sql = pymupdf.open(stream=out, filetype="pdf")
    hdr_block = next(
        b
        for b in d_sql[4].get_text("dict")["blocks"]
        if b["type"] == 0
        and "SQL Server index structure" in "".join(s["text"] for l in b["lines"] for s in l["spans"])
    )
    assert len(hdr_block["lines"]) == 1
    cx = (hdr_block["bbox"][0] + hdr_block["bbox"][2]) / 2.0
    assert abs(cx - (d_sql[4].rect.width / 2.0)) < 12.0
    d_sql.close()

    # 2. Shifted/cascaded transparent RGBA (SMask) image preserves transparency + split block dedup in Word-Flow
    im = Image.new("RGBA", (120, 80), (0, 0, 0, 0))
    for x in range(30, 90):
        for y in range(20, 60):
            im.putpixel((x, y), (220, 30, 30, 255))
    img_buf = io.BytesIO()
    im.save(img_buf, format="PNG")

    doc = pymupdf.open()
    pg = doc.new_page(width=595, height=400)
    pg.insert_htmlbox((48, 48, 540, 110), '<p style="font-size:12pt;">Intro paragraph above image.</p>')
    pg.insert_image((48, 120, 168, 200), stream=img_buf.getvalue())
    pg.insert_htmlbox(
        (48, 220, 540, 360),
        '<p style="font-size:12pt;">' + " ".join(["Long cascade sentence here."] * 14) + "</p>",
    )
    # Seed an existing outline and verify appending custom bookmarks preserves valid hierarchy
    doc.set_toc([[1, "Existing Section", 1]])
    base_bytes = doc.tobytes()
    doc.close()

    eng2 = PDFDocumentEngine(base_bytes, "img_cascade.pdf")
    intro = next(b for b in eng2.extract_text_blocks(0) if "Intro paragraph" in b.plain_text)
    huge_paras = "".join(f"<p>Added paragraph {i} pushing image down.</p>" for i in range(14))
    eng2.set_in_place_edit(
        TextEditOp(
            edit_id="push_img",
            page_idx=0,
            orig_rect=intro.rect,
            target_rect=intro.rect,
            original_text=intro.plain_text,
            original_html=intro.html,
            new_text="Intro expanded " * 14,
            new_html=f"<div style=\"font-family:'Arial',sans-serif;font-size:12pt;color:#000000;\">{huge_paras}</div>",
            font_family=intro.font_family,
            font_size=intro.font_size,
            color_hex=intro.color_hex,
            block_id=intro.block_id,
        )
    )
    eng2.custom_bookmarks.append(("Custom Note", 0))
    out2 = eng2.build_final_pdf_bytes()
    d2 = pymupdf.open(stream=out2, filetype="pdf")
    assert len(d2) >= 2
    # Image on page 1 keeps transparent border (white paper) and red center
    img_pg_idx = next(i for i in range(len(d2)) if d2[i].get_image_info())
    ib = d2[img_pg_idx].get_image_info()[0]["bbox"]
    pix = d2[img_pg_idx].get_pixmap(dpi=72, alpha=False)
    assert pix.pixel(int(ib[0] + 4), int(ib[1] + 4)) == (255, 255, 255)
    rc, gc, bc = pix.pixel(int((ib[0] + ib[2]) / 2), int((ib[1] + ib[3]) / 2))
    assert rc > 190 and gc < 60 and bc < 60
    assert any("Custom Note" in entry[1] for entry in d2.get_toc())
    d2.close()

    # Word-Flow extraction deduplicates split blocks across pages
    wf = build_word_flow_document(eng2)
    assert wf.initial_html.count("Added paragraph 0 pushing image down.") == 1


def test_word_flow_dialog_bullet_list_and_strikethrough_export():
    from PySide6.QtGui import QTextCursor
    from PySide6.QtWidgets import QApplication
    from app.core.pdf_engine import build_word_flow_document, plan_word_flow_edits
    from app.ui.dialogs import WordFlowDialog

    _app = QApplication.instance() or QApplication([])
    eng = PDFDocumentEngine(create_sample_pdf_bytes(), "sample.pdf")
    wf = build_word_flow_document(eng)
    dlg = WordFlowDialog(wf.initial_html, image_resources=wf.image_resources)
    assert dlg.btn_strike.isVisibleTo(dlg) or not dlg.btn_strike.isHidden()
    assert dlg.btn_list.isVisibleTo(dlg) or not dlg.btn_list.isHidden()

    cur = dlg.editor.document().find("Click any paragraph")
    assert not cur.isNull()
    dlg.editor.setTextCursor(cur)
    dlg.btn_list.click()
    cur.movePosition(QTextCursor.EndOfBlock)
    cur.insertBlock()
    cur.insertText("Second bullet point")

    cur2 = dlg.editor.document().find("bold")
    assert not cur2.isNull()
    dlg.editor.setTextCursor(cur2)
    dlg.btn_strike.click()

    changes = plan_word_flow_edits(dlg.get_baseline_html(), dlg.get_html(), wf)
    assert changes is not None and len(changes) == 1
    op, _ = changes[0]
    assert "<ul" in op.new_html and "<li" in op.new_html
    assert "line-through" in op.new_html
    assert op.new_html.count("style=") >= 1
    eng.set_in_place_edit(op)
    out = eng.build_final_pdf_bytes()
    d = pymupdf.open(stream=out, filetype="pdf")
    p0_txt = d[0].get_text("text")
    assert "Second bullet point" in p0_txt
    assert len(d[0].get_drawings()) >= 1  # strikethrough vector stroke rendered
    d.close()

    # Story build also renders bullet lists, strikethrough, and darkens light text in <li>
    story_pdf = build_pdf_from_word_flow_html(
        '<div><ul><li><span style="color:#ffffff;">Light bullet item</span></li></ul></div>'
    )
    ds = pymupdf.open(stream=story_pdf, filetype="pdf")
    spans = [
        sp
        for b in ds[0].get_text("dict")["blocks"]
        if b["type"] == 0
        for ln in b["lines"]
        for sp in ln["spans"]
    ]
    assert any("Light bullet item" in s["text"] and s["color"] != 0xFFFFFF for s in spans)
    ds.close()


def test_split_html_to_fit_and_cascade_preserve_formatting_breaks_and_alignment():
    from app.core.pdf_engine import split_html_to_fit

    rich = (
        '<div style="font-family:\'Arial\',sans-serif;font-size:12.0pt;color:#ffffff;'
        'line-height:1.25;background-color:#2b2b2b;">'
        '<p style="text-align:center;background-color:#2b2b2b;">'
        'First line intro<br/>'
        'Second line with <b>bold phrase</b> and '
        '<span style="color:#dc2626">crimson highlight</span> and '
        '<a href="https://example.com">docs link</a> repeated enough times to overflow '
        + " ".join(f"word{i}" for i in range(45))
        + "</p></div>"
    )
    fit1, over1 = split_html_to_fit(rich, "fallback plain", 380.0, 95.0, "Arial", 12.0, "#ffffff", 1.25)
    assert fit1 and over1
    assert "text-align:center" in fit1 and "text-align:center" in over1
    assert "background-color:#2b2b2b" in fit1 and "background-color:#2b2b2b" in over1
    assert "<br" in fit1.lower() or "<br" in over1.lower()
    assert "#dc2626" in fit1 or "#dc2626" in over1
    assert "https://example.com" in fit1 or "https://example.com" in over1
    # Ensure no word duplication on a second cascade split even if plain_text is stale
    fit2, over2 = split_html_to_fit(over1, "STALE_FULL_PLAIN_TEXT", 380.0, 70.0, "Arial", 12.0, "#ffffff", 1.25)
    assert fit2
    assert "STALE_FULL_PLAIN_TEXT" not in fit2
    assert "First line intro" not in fit2
    if over2:
        assert "text-align:center" in over2

    # Bullet list preserves <ul>/<li> across split
    ul_html = (
        "<div style=\"font-family:'Arial',sans-serif;font-size:12pt;color:#111111;line-height:1.25;\">"
        "<ul>" + "".join(f"<li>Bullet entry number {i} with details.</li>" for i in range(10)) + "</ul></div>"
    )
    u_fit, u_over = split_html_to_fit(ul_html, "", 320.0, 90.0, "Arial", 12.0, "#111111", 1.25)
    assert u_fit and u_over
    assert "<ul" in u_fit and "<li" in u_fit
    assert "<ul" in u_over and "<li" in u_over

    # End-to-end reflow preserves red inline color on Page 2
    doc = pymupdf.open()
    pg = doc.new_page(width=500, height=260)
    pg.insert_htmlbox((44, 44, 456, 120), '<p style="font-size:12pt;">Short starter block.</p>')
    base = doc.tobytes()
    doc.close()

    eng = PDFDocumentEngine(base, "overflow_styles.pdf")
    blk = eng.extract_text_blocks(0)[0]
    overflow_body = (
        "Intro sentence.<br/>"
        + " ".join(f"filler{i}" for i in range(42))
        + ' <span style="color:#dc2626"><b>RED_OVERFLOW_TOKEN</b></span> tail words.'
    )
    eng.set_in_place_edit(
        TextEditOp(
            edit_id="ov_styles",
            page_idx=0,
            orig_rect=blk.rect,
            target_rect=blk.rect,
            original_text=blk.plain_text,
            original_html=blk.html,
            new_text="Intro sentence...",
            new_html=(
                "<div style=\"font-family:'Arial',sans-serif;font-size:12pt;color:#000000;line-height:1.25;\">"
                f'<p style="text-align:center;">{overflow_body}</p></div>'
            ),
            font_family=blk.font_family,
            font_size=12.0,
            color_hex="#000000",
            block_id=blk.block_id,
        )
    )
    out = eng.build_final_pdf_bytes()
    d = pymupdf.open(stream=out, filetype="pdf")
    assert len(d) >= 2
    red_spans = [
        sp
        for pg_i in range(len(d))
        for b in d[pg_i].get_text("dict")["blocks"]
        if b["type"] == 0
        for ln in b["lines"]
        for sp in ln["spans"]
        if "RED_OVERFLOW_TOKEN" in sp["text"]
    ]
    assert red_spans and (red_spans[0]["color"] >> 16) > 180 and (red_spans[0]["color"] & 0xFF) < 60
    d.close()


def test_replace_in_html_respects_br_and_block_boundaries_and_large_heading_search():
    from app.core.pdf_engine import _replace_in_html_text, compile_text_pattern

    src_html = "<p>SELECT <b>name</b><br/>FROM users</p><p>END</p>"
    pat_name = compile_text_pattern("name", whole_word=True)
    res_html, cnt = _replace_in_html_text(src_html, pat_name, "col_name", replace_all=True)
    assert cnt == 1 and "SELECT <b>col_name</b><br/>FROM users" in res_html

    # Words across <br/> or </p><p> must never falsely merge into "nameFROM" or "usersEND"
    assert _replace_in_html_text(src_html, compile_text_pattern("nameFROM"), "X")[1] == 0
    assert _replace_in_html_text(src_html, compile_text_pattern("usersEND"), "X")[1] == 0

    # Large 28pt heading whole-word search does not clip adjacent chars
    doc = pymupdf.open()
    pg = doc.new_page(width=595, height=400)
    pg.insert_text((44, 90), "WWW TITLE XXX", fontname="hebo", fontsize=28, color=(0, 0, 0))
    pdf_bytes = doc.tobytes()
    doc.close()

    eng = PDFDocumentEngine(pdf_bytes, "big_hdr.pdf")
    assert len(eng.search_text("TITLE", case_sensitive=True, whole_word=True)) == 1
    assert len(eng.search_text("TITL", case_sensitive=True, whole_word=True)) == 0


def test_split_html_handles_nested_lists_tables_and_spaced_text_align():
    from app.core.pdf_engine import _detect_html_align, split_html_to_fit

    assert _detect_html_align('<p style="text-align: center;">Hi</p>') == "center"
    assert _detect_html_align('<p style="TEXT-ALIGN : right;">Hi</p>') == "right"
    assert _detect_html_align("<p align='justify'>Hi</p>") == "justify"

    nested_ul = (
        '<div style="font-family:\'Arial\',sans-serif;font-size:12pt;color:#000000;line-height:1.25;">'
        "<ul>"
        "<li>Top One<ul><li>Sub A</li><li>Sub B</li></ul></li>"
        "<li>Top Two<ul><li>Sub C</li><li>Sub D</li></ul></li>"
        "<li>Top Three<ul><li>Sub E</li></ul></li>"
        "</ul></div>"
    )
    n_fit, n_over = split_html_to_fit(nested_ul, "", 320.0, 95.0, "Arial", 12.0, "#000000", 1.25)
    assert n_fit and n_over
    assert "Top One" in n_fit and "Sub B" in n_fit
    assert "Top Three" in n_over and "Sub E" in n_over

    tbl_html = (
        '<div style="font-family:\'Arial\',sans-serif;font-size:11pt;color:#000000;line-height:1.25;">'
        "<table><thead><tr><th>Col A</th><th>Col B</th></tr></thead><tbody>"
        + "".join(f"<tr><td>Row {i}</td><td>Value {i}</td></tr>" for i in range(12))
        + "</tbody></table></div>"
    )
    t_fit, t_over = split_html_to_fit(tbl_html, "", 340.0, 95.0, "Arial", 11.0, "#000000", 1.25)
    assert t_fit and t_over
    assert "<table" in t_fit and "<thead>" in t_fit
    assert "<table" in t_over and "<thead>" in t_over and "Row 11" in t_over


def test_vertical_and_diagonal_labels_guarded_from_horizontal_block_extraction():
    from app.core.document_ops import apply_watermark

    doc = pymupdf.open()
    pg = doc.new_page(width=500, height=500)
    pg.insert_text((80, 100), "Horizontal Body Paragraph", fontsize=12)
    pg.insert_text((30, 320), "Vertical Y-Axis Label", fontsize=11, rotate=90)
    raw = doc.tobytes()
    doc.close()

    with_wm = apply_watermark(raw, "DRAFT", angle=45, font_size=36)
    eng = PDFDocumentEngine(with_wm, "chart.pdf")
    texts = [b.plain_text for b in eng.extract_text_blocks(0)]
    assert any("Horizontal Body Paragraph" in t for t in texts)
    assert not any("Vertical Y-Axis Label" in t for t in texts)
    assert not any("DRAFT" in t for t in texts)


def test_rotated_pages_in_place_text_edit_and_downward_reflow():
    doc = pymupdf.open()
    for rot in (90, 180, 270):
        pg = doc.new_page(width=450, height=700)
        pg.set_rotation(rot)
        pg.insert_text(
            pymupdf.Point(60.0, 75.0) * pg.derotation_matrix,
            f"OriginalTop_{rot}",
            fontsize=12,
            rotate=rot,
        )
        pg.insert_text(
            pymupdf.Point(60.0, 102.0) * pg.derotation_matrix,
            f"Downstream_{rot}",
            fontsize=12,
            rotate=rot,
        )
    raw = doc.tobytes()
    doc.close()

    eng = PDFDocumentEngine(raw, "rot_edit.pdf")
    for p_idx, rot in enumerate((90, 180, 270)):
        blks = eng.extract_text_blocks(p_idx)
        top_blk = next(b for b in blks if f"OriginalTop_{rot}" in b.plain_text)
        orig_down_blk = next(b for b in blks if f"Downstream_{rot}" in b.plain_text)
        eng.in_place_edits.setdefault(p_idx, {})[top_blk.block_id] = TextEditOp(
            edit_id=f"ed_{rot}",
            page_idx=p_idx,
            orig_rect=top_blk.rect,
            target_rect=top_blk.rect,
            original_text=top_blk.plain_text,
            original_html=top_blk.html,
            new_text=f"UpdatedTop_{rot} Line One\nLine Two\nLine Three",
            new_html=(
                '<div style="font-family:Arial,sans-serif;font-size:12pt;color:#000000;">'
                f"<p>UpdatedTop_{rot} Line One<br/>Line Two<br/>Line Three</p></div>"
            ),
            font_family="Arial",
            font_size=12.0,
            color_hex="#000000",
            block_id=top_blk.block_id,
            reflow_enabled=True,
        )
        # Keep reference to original y0 to assert downward push
        assert orig_down_blk.rect[1] < 115.0

    out_bytes = eng.build_final_pdf_bytes()
    out_eng = PDFDocumentEngine(out_bytes, "rot_edit_out.pdf")
    for p_idx, rot in enumerate((90, 180, 270)):
        assert not out_eng.search_text(f"OriginalTop_{rot}")
        upd_hits = out_eng.search_text(f"UpdatedTop_{rot}")
        assert len(upd_hits) == 1
        assert 50.0 <= upd_hits[0].rect[0] <= 80.0 and 55.0 <= upd_hits[0].rect[1] <= 95.0
        down_hits = out_eng.search_text(f"Downstream_{rot}")
        assert len(down_hits) == 1
        assert down_hits[0].rect[1] > 110.0


def test_get_font_resources_ignores_prose_font_names():
    from app.core.fonts import get_font_resources_for_html

    html_sample = (
        '<div style="font-family:&quot;Arial&quot;, sans-serif;font-size:12pt;">'
        "<p>Minimal impact on Georgia script and Verdana metrics.</p></div>"
    )
    css, arch = get_font_resources_for_html(html_sample)
    assert arch is not None
    assert '"Arial"' in css
    for unused in ('"Impact"', '"Georgia"', '"Verdana"'):
        assert unused not in css


def test_qt_html_to_clean_html_preserves_body_decorations_and_entity_quotes():
    from app.core.pdf_engine import qt_html_to_clean_html

    raw = (
        '<html><body style="font-weight:700; font-style:italic; text-decoration: underline line-through;">'
        '<p><span style="font-family:&quot;Times New Roman&quot;,serif;">Decorated copy</span></p>'
        "</body></html>"
    )
    cleaned = qt_html_to_clean_html(raw, default_font="Arial", default_size_pt=12.0, default_color="#000000")
    assert "font-weight:bold;" in cleaned
    assert "font-style:italic;" in cleaned
    assert "text-decoration:underline line-through;" in cleaned
    assert "font-family:'Times New Roman'" in cleaned
    assert "&quot;" not in cleaned


def test_find_replace_matches_nbsp_without_corrupting_spacer_paragraphs():
    from app.core.pdf_engine import _replace_in_html_text, compile_text_pattern

    src = "<p>First&nbsp;match here</p><p>&nbsp;</p><p>Second match</p>"
    pat = compile_text_pattern("First match", case_sensitive=True, whole_word=True)
    out, hits = _replace_in_html_text(src, pat, "ReplacedPhrase", replace_all=True)
    assert hits == 1
    assert "ReplacedPhrase here" in out
    assert "<p>&nbsp;</p>" in out


def test_apply_pending_redactions_redacts_reflowed_and_cascaded_text():
    from app.core.models import RedactionBox, TextEditOp

    doc = pymupdf.open()
    p0 = doc.new_page(width=460, height=300)
    p0.insert_text((44, 70), "Header top line", fontsize=12)
    p0.insert_text((44, 150), "SECRET_SHIFT_TOKEN inside lower paragraph.", fontsize=12)
    p1 = doc.new_page(width=460, height=300)
    p1.insert_text((44, 80), "Page two body stays visible", fontsize=12)
    raw = doc.tobytes()
    doc.close()

    eng = PDFDocumentEngine(raw, "reflow_redact.pdf")
    blocks0 = eng.extract_text_blocks(0)
    top_blk = next(b for b in blocks0 if "Header top line" in b.plain_text)

    # Expand the top paragraph enough to push the lower secret paragraph down & onto page 1
    long_lines = "<br/>".join(f"Expanded line {i}" for i in range(14))
    eng.set_in_place_edit(
        TextEditOp(
            edit_id="ed_grow",
            page_idx=0,
            orig_rect=top_blk.rect,
            target_rect=top_blk.rect,
            original_text=top_blk.plain_text,
            original_html=top_blk.html,
            new_text="\n".join(f"Expanded line {i}" for i in range(14)),
            new_html=f'<div style="font-family:Arial,sans-serif;font-size:12pt;"><p>{long_lines}</p></div>',
            font_family="Arial",
            font_size=12.0,
            color_hex="#000000",
            block_id=top_blk.block_id,
            reflow_enabled=True,
        )
    )

    secret_hits = eng.search_text("SECRET_SHIFT_TOKEN")
    assert len(secret_hits) == 1
    hit = secret_hits[0]
    r = hit.rect
    eng.redactions.setdefault(hit.page_idx, []).append(
        RedactionBox(page_idx=hit.page_idx, rect=(r[0] - 4, r[1] - 4, r[2] + 4, r[3] + 4))
    )

    applied = eng.apply_pending_redactions()
    assert applied == 1
    assert not eng.search_text("SECRET_SHIFT_TOKEN")
    assert eng.search_text("Page two body stays visible")


def test_in_place_reflow_pushes_downstream_new_text_blocks_downward():
    from app.core.models import TextEditOp

    doc = pymupdf.open()
    p0 = doc.new_page(width=460, height=600)
    p0.insert_text((44, 70), "Original top block", fontsize=12)
    raw = doc.tobytes()
    doc.close()

    eng = PDFDocumentEngine(raw, "push_new.pdf")
    top_blk = eng.extract_text_blocks(0)[0]

    # Add a new block via Add Text right below the original block
    eng.set_in_place_edit(
        TextEditOp(
            edit_id="new_ed",
            page_idx=0,
            orig_rect=(44.0, 95.0, 260.0, 118.0),
            target_rect=(44.0, 95.0, 260.0, 118.0),
            original_text="",
            original_html="",
            new_text="Added_Block_Marker",
            new_html='<div style="font-family:Arial,sans-serif;font-size:12pt;"><p>Added_Block_Marker</p></div>',
            font_family="Arial",
            font_size=12.0,
            color_hex="#000000",
            is_new_block=True,
            block_id="new_added_1",
        )
    )

    # Expand the top block so it would collide with y=95 unless it pushes new_added_1 downward
    lines_html = "<br/>".join(f"Top expanded line {i}" for i in range(6))
    eng.set_in_place_edit(
        TextEditOp(
            edit_id="top_ed",
            page_idx=0,
            orig_rect=top_blk.rect,
            target_rect=top_blk.rect,
            original_text=top_blk.plain_text,
            original_html=top_blk.html,
            new_text="\n".join(f"Top expanded line {i}" for i in range(6)),
            new_html=f'<div style="font-family:Arial,sans-serif;font-size:12pt;"><p>{lines_html}</p></div>',
            font_family="Arial",
            font_size=12.0,
            color_hex="#000000",
            block_id=top_blk.block_id,
            reflow_enabled=True,
        )
    )

    out_bytes = eng.build_final_pdf_bytes()
    out_eng = PDFDocumentEngine(out_bytes, "push_new_out.pdf")
    top_last = out_eng.search_text("Top expanded line 5")
    added_hits = out_eng.search_text("Added_Block_Marker")
    assert len(top_last) == 1 and len(added_hits) == 1
    assert added_hits[0].rect[1] > top_last[0].rect[3]


def test_whole_word_search_matches_symbol_bounded_queries():
    from app.core.pdf_engine import compile_text_pattern

    pat_cpp = compile_text_pattern("C++", whole_word=True)
    assert pat_cpp.search("Learn C++ today")
    assert pat_cpp.search("Use C++.")
    assert not pat_cpp.search("prefixC++")
    assert not pat_cpp.search("C++2")

    pat_price = compile_text_pattern("$100", whole_word=True)
    assert pat_price.search("Total is $100!")
    assert not pat_price.search("Total is $1000!")

    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((50, 80), "Learn C++ today, costs $100! Not $1000 or C++2.", fontsize=12)
    raw = doc.tobytes()
    doc.close()

    eng = PDFDocumentEngine(raw, "symbols.pdf")
    assert len(eng.search_text("C++", whole_word=True)) == 1
    assert len(eng.search_text("$100", whole_word=True)) == 1

