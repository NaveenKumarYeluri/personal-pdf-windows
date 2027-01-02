"""Automated Qt6 GUI end-to-end verification tests using pytest-qt."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
import shiboken6
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QPushButton

from app.ui.main_window import MainWindow

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SQL_PDF = FIXTURES / "SQL Server Advanced Concepts.pdf"


@pytest.fixture(autouse=True)
def _isolate_qsettings(monkeypatch):
    """Prevent GUI tests from reading or mutating user Windows Registry settings."""
    store: dict[str, object] = {}

    class _IsolatedSettings:
        def __init__(self, *a, **kw):
            pass

        def value(self, key, default=None):
            return store.get(key, default)

        def setValue(self, key, val):
            store[key] = val

        def sync(self):
            pass

    monkeypatch.setattr("app.ui.main_window.QSettings", _IsolatedSettings)
    monkeypatch.setattr("app.ui.dialogs.QSettings", _IsolatedSettings)
    from app.ui.dialogs import SignatureDialog

    SignatureDialog._SAVED_SIGNATURES.clear()
    return store


def test_gui_load_search_theme_and_sequential_in_place_editing(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    # 1. Open real PDF document and verify compact Acrobat-style header + uniform white paper
    tab = win.open_pdf_path(str(SQL_PDF))
    assert tab is not None
    assert tab.engine.page_count == 13
    assert win.tabs.count() == 1
    assert win.ribbon.top_bar.height() <= 48
    assert not win.ribbon.context_bar.isVisible()

    # Render page widget and assert background margins are pure white (255,255,255), NOT grey
    pw1 = tab.page_widgets[0]
    rendered_img = pw1.grab().toImage()
    margin_px = rendered_img.pixelColor(12, 12)
    body_gap_px = rendered_img.pixelColor(12, int(pw1.height() * 0.45))
    assert (margin_px.red(), margin_px.green(), margin_px.blue()) == (255, 255, 255)
    assert (body_gap_px.red(), body_gap_px.green(), body_gap_px.blue()) == (255, 255, 255)

    # 1b. Modern page navigation (Down/Next & Up/Prev) and Fit Width zoom pill
    assert win.ribbon.page_input.text() == "1"
    assert win.ribbon.btn_zoom_mode.text() == "Fit Width"
    win.ribbon.btn_next.click()
    qtbot.wait(20)
    assert tab.current_page == 1
    assert win.ribbon.page_input.text() == "2"
    assert abs(tab.verticalScrollBar().value() - (tab.page_widgets[1].y() - 12)) <= 2

    win.ribbon.btn_next.click()
    qtbot.wait(20)
    assert tab.current_page == 2
    assert win.ribbon.page_input.text() == "3"

    # Clicking Up (btn_prev) MUST go to previous page (Page 2, index 1), NOT forward!
    win.ribbon.btn_prev.click()
    qtbot.wait(20)
    assert tab.current_page == 1
    assert win.ribbon.page_input.text() == "2"
    assert abs(tab.verticalScrollBar().value() - (tab.page_widgets[1].y() - 12)) <= 2

    win.ribbon.btn_prev.click()
    qtbot.wait(20)
    assert tab.current_page == 0
    assert win.ribbon.page_input.text() == "1"

    # Typing page number + Enter jumps cleanly, then reset back to Page 1
    win.ribbon.page_input.setText("4")
    QTest.keyClick(win.ribbon.page_input, Qt.Key_Return)
    qtbot.wait(20)
    assert tab.current_page == 3
    win.go_to_page(0)

    # Zoom menu pill updates when stepping zoom and switching back to Fit Width
    win.ribbon.btn_zoom_in.click()
    assert win.ribbon.btn_zoom_mode.text().endswith("%")
    win.ribbon._zoom_actions["Fit Width"].trigger()
    assert win.ribbon.btn_zoom_mode.text() == "Fit Width"
    assert tab.zoom_mode == "Fit Width"

    # 2. Search functionality
    win.ribbon.search_input.setText("Heap")
    assert len(tab.search_hits) > 0
    assert "/" in win.ribbon.lbl_search_count.text()

    # 3. Theme & accent toggling
    win.toggle_theme()
    assert win.dark_theme is True
    win.set_accent_theme("#2563eb", "#1d4ed8")
    assert win.accent_color == "#2563eb"

    # 4. Switch to Edit mode and click Paragraph 1 directly on PDFPageWidget
    win.ribbon.set_mode("edit")
    pw1 = tab.page_widgets[0]
    blk1 = next(b for b in tab.engine.extract_text_blocks(0) if "Physically, SQL Server tables" in b.plain_text)
    cx = int(((blk1.rect[0] + blk1.rect[2]) / 2.0) * pw1.zoom)
    cy = int(((blk1.rect[1] + blk1.rect[3]) / 2.0) * pw1.zoom)

    QTest.mouseClick(pw1, Qt.LeftButton, Qt.NoModifier, QPoint(cx, cy))
    assert pw1.active_editor is not None
    assert win.floating_bar.isVisible()

    # 5. Scoped Ctrl+A inside editor must NOT move scrollbars
    scroll_before = tab.verticalScrollBar().value()
    QTest.keyClick(pw1.active_editor, Qt.Key_A, Qt.ControlModifier)
    assert tab.verticalScrollBar().value() == scroll_before
    assert pw1.active_editor.textCursor().selectedText().strip() != ""

    # Test Esc revert cleanly cancels without modifying PDF and hides floating bar
    QTest.keyClick(pw1.active_editor, Qt.Key_Escape)
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    qtbot.wait(10)
    assert pw1.active_editor is None
    assert win._active_editor is None
    assert not win.floating_bar.isVisible()
    assert not tab.engine.in_place_edits.get(0)

    # Scrolling right after Esc must not raise on deleted InPlaceTextEditor
    tab.verticalScrollBar().setValue(scroll_before + 40)
    tab.verticalScrollBar().setValue(scroll_before)

    # 6. Click again, edit text + bold formatting via FloatingFormatBar, then click Paragraph 2 directly
    QTest.mouseClick(pw1, Qt.LeftButton, Qt.NoModifier, QPoint(cx, cy))
    ed1 = pw1.active_editor
    assert ed1 is not None
    ed1.selectAll()
    QTest.keyClicks(ed1, "GUI Edited Paragraph One")
    win.floating_bar.btn_bold.click()

    blk2 = next(b for b in tab.engine.extract_text_blocks(0) if "In the Heap table" in b.plain_text)
    cx2 = int(((blk2.rect[0] + blk2.rect[2]) / 2.0) * pw1.zoom)
    cy2 = int(((blk2.rect[1] + blk2.rect[3]) / 2.0) * pw1.zoom)
    QTest.mouseClick(pw1, Qt.LeftButton, Qt.NoModifier, QPoint(cx2, cy2))

    # Previous edit must have committed automatically and new editor opened on the live page widget
    assert tab.page_widgets[0] is pw1
    assert len(tab.engine.in_place_edits.get(0, {})) == 1
    assert pw1.active_editor is not None
    pw1.active_editor.selectAll()
    QTest.keyClicks(pw1.active_editor, "GUI Edited Paragraph Two")
    win.floating_bar.btn_done.click()
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert len(tab.engine.in_place_edits.get(0, {})) == 2
    assert not win.floating_bar.isVisible()

    # 7. Save final vector PDF to disk and verify contents
    out_pdf = tmp_path / "gui_saved.pdf"
    out_bytes = tab.engine.build_final_pdf_bytes()
    out_pdf.write_bytes(out_bytes)
    doc = pymupdf.open(str(out_pdf))
    txt = doc[0].get_text("text")
    assert "GUI Edited Paragraph One" in txt
    assert "GUI Edited Paragraph Two" in txt
    assert "Physically, SQL Server tables" not in txt
    doc.close()

    # 8. Test Undo reverts latest edit
    win.undo()
    assert len(tab.engine.in_place_edits.get(0, {})) == 1


def test_scroll_after_editor_cancel_unchanged_commit_and_deletion(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    tab = win.load_sample_pdf()
    assert tab is not None
    win.ribbon.set_mode("edit")

    pw0 = tab.page_widgets[0]
    pw1 = tab.page_widgets[1]
    blk0 = tab.engine.extract_text_blocks(0)[0]
    cx0 = int(((blk0.rect[0] + blk0.rect[2]) / 2.0) * pw0.zoom)
    cy0 = int(((blk0.rect[1] + blk0.rect[3]) / 2.0) * pw0.zoom)

    # 1. Cancel via FloatingFormatBar revert button, flush deleteLater, then scroll
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(cx0, cy0))
    assert pw0.active_editor is not None
    assert win.floating_bar.isVisible()
    win.floating_bar.btn_revert.click()
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    qtbot.wait(10)
    assert pw0.active_editor is None
    assert win._active_editor is None
    assert not win.floating_bar.isVisible()
    tab.verticalScrollBar().setValue(120)
    tab.verticalScrollBar().setValue(0)

    # 2. Commit unchanged text via btn_done, flush deleteLater, then scroll
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(cx0, cy0))
    assert pw0.active_editor is not None
    win.floating_bar.btn_done.click()
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    qtbot.wait(10)
    assert pw0.active_editor is None
    assert win._active_editor is None
    assert not win.floating_bar.isVisible()
    tab.verticalScrollBar().setValue(140)
    tab.verticalScrollBar().setValue(0)

    # 3. Edit block on Page 1, then click on Page 2 to commit Page 1 cleanly
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(cx0, cy0))
    assert pw0.active_editor is not None
    pw0.active_editor.selectAll()
    QTest.keyClicks(pw0.active_editor, "Modified Heading On Page One")
    QTest.mouseClick(pw1, Qt.LeftButton, Qt.NoModifier, QPoint(10, 10))
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert pw0.active_editor is None
    assert len(tab.engine.in_place_edits.get(0, {})) == 1
    assert not win.floating_bar.isVisible()

    # 4. Defense-in-depth: even if C++ InPlaceTextEditor is deleted externally, scroll and bar actions do not crash
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(cx0, cy0))
    ed = win._active_editor
    assert ed is not None
    shiboken6.delete(ed)
    tab.verticalScrollBar().setValue(80)
    win.floating_bar.btn_bold.click()
    assert win._active_editor is None
    assert not win.floating_bar.isVisible()

    # 5. Closing a tab while an editor is open cleanly clears active editor & floating bar
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(cx0, cy0))
    assert win._active_editor is not None
    win._close_tab(0)
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert win._active_editor is None
    assert not win.floating_bar.isVisible()


def test_pan_add_text_shortcuts_tabs_and_annotation_undo(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    tab0 = win.load_sample_pdf()
    tab1 = win.open_pdf_path(str(SQL_PDF))
    assert tab0 is not None and tab1 is not None
    assert win.tabs.count() == 2

    # 1. Search label syncs across tab switch & reordering tabs keeps doc_stack aligned
    win.ribbon.search_input.setText("Heap")
    assert len(tab1.search_hits) > 0
    assert win.ribbon.lbl_search_count.text().startswith("1/")
    win.tabs.setCurrentIndex(0)
    assert win.current_tab() is tab0
    assert win.ribbon.lbl_search_count.text() == "0/0"

    win.tabs.moveTab(0, 1)
    assert win.tabs.currentIndex() == 1
    assert win.current_tab() is tab0
    win.tabs.setCurrentIndex(0)
    assert win.current_tab() is tab1

    # Close tab1 (SQL_PDF at index 0), leaving tab0 (Sample)
    win._close_tab(0)
    assert win.tabs.count() == 1
    assert win.current_tab() is tab0

    # 2. Pan tool drags scrollbars smoothly and unchecks when switching tools
    win.left_rail.btn_pan.click()
    assert win.left_rail.btn_pan.isChecked()
    pw0 = tab0.page_widgets[0]
    assert pw0.active_tool == "pan"
    start_scroll = tab0.verticalScrollBar().value()
    QTest.mousePress(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(100, 220))
    QTest.mouseMove(pw0, QPoint(100, 120))
    QTest.mouseRelease(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(100, 120))
    assert tab0.verticalScrollBar().value() > start_scroll
    tab0.verticalScrollBar().setValue(0)

    # 3. Add Text -> Ctrl+Enter commit -> Re-edit newly added text -> Ctrl+Z inside editor
    win.ribbon.set_mode("edit")
    assert not win.left_rail.btn_pan.isChecked()
    win._set_active_tool("add_text")
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(60 * pw0.zoom), int(500 * pw0.zoom)))
    assert pw0.active_editor is not None
    pw0.active_editor.selectAll()
    QTest.keyClicks(pw0.active_editor, "First Added Note")
    QTest.keyClick(pw0.active_editor, Qt.Key_Return, Qt.ControlModifier)
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert pw0.active_editor is None

    # Click newly added block in edit_text mode, test Ctrl+Z stays inside editor, then commit update
    win._set_active_tool("edit_text")
    added_blk = next(b for b in tab0.engine.extract_text_blocks(0) if "First Added Note" in b.plain_text)
    ax = int(((added_blk.rect[0] + added_blk.rect[2]) / 2.0) * pw0.zoom)
    ay = int(((added_blk.rect[1] + added_blk.rect[3]) / 2.0) * pw0.zoom)
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(ax, ay))
    ed = pw0.active_editor
    assert ed is not None
    ed.selectAll()
    QTest.keyClicks(ed, "Updated Added Note")
    # Insert a distinct undo step via cursor edit block so Ctrl+Z undoes only "XYZ"
    cur = ed.textCursor()
    cur.beginEditBlock()
    cur.insertText("XYZ")
    cur.endEditBlock()
    ed.setFocus()
    win._shortcut_undo()
    assert pw0.active_editor is ed  # editor remained open and active!
    assert "Updated Added Note" in ed.toPlainText()
    assert "XYZ" not in ed.toPlainText()
    win.floating_bar.btn_done.click()
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    saved_doc = pymupdf.open(stream=tab0.engine.build_final_pdf_bytes(), filetype="pdf")
    p0_txt = saved_doc[0].get_text("text")
    assert "Updated Added Note" in p0_txt
    assert "First Added Note" not in p0_txt
    saved_doc.close()

    # 4. Low zoom (75%) must not distort font size on commit
    win.set_zoom_mode("75%")
    blk0 = tab0.engine.extract_text_blocks(0)[1]
    orig_size = blk0.font_size
    bx = int(((blk0.rect[0] + blk0.rect[2]) / 2.0) * pw0.zoom)
    by = int(((blk0.rect[1] + blk0.rect[3]) / 2.0) * pw0.zoom)
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(bx, by))
    assert pw0.active_editor is not None
    assert abs(pw0.active_editor.current_format_state()["size_pt"] - round(orig_size)) <= 1
    win.floating_bar.btn_revert.click()
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    # 5. Annotate mode: repeat stamp placement, delete with Undo/Redo support
    win.ribbon.set_mode("annotate")
    stamp_cb = win.ribbon.context_bar.findChild(QComboBox)
    assert stamp_cb is not None
    stamp_cb.setCurrentText("APPROVED")
    assert stamp_cb.currentIndex() == 0
    stamp_cb.setCurrentText("APPROVED")
    assert len(tab0.engine.stamps.get(0, [])) == 2
    pw0.selected_item = tab0.engine.stamps[0][-1]
    QTest.keyClick(pw0, Qt.Key_Delete)
    assert len(tab0.engine.stamps.get(0, [])) == 1
    win.undo()
    assert len(tab0.engine.stamps.get(0, [])) == 2
    win.redo()
    assert len(tab0.engine.stamps.get(0, [])) == 1

    # 6. View rotation maps widget coordinates accurately & Organize rotate_cw persists
    win.set_zoom_mode("100%")
    win.rotate_clockwise()
    assert tab0.rotation == 90
    w_pt, h_pt = tab0.engine.get_page_size(0)
    # Widget (wx, wy) = (h_pt - py, px) at 100% zoom -> inverse gives (py, h_pt - wx)
    mapped_x, mapped_y = pw0._to_pdf_pt(QPointF(h_pt - 50.0, 30.0))
    assert abs(mapped_x - 30.0) < 0.5 and abs(mapped_y - 50.0) < 0.5

    win.ribbon.set_mode("organize")
    win._on_tool_action("rotate_cw", {})
    rot_doc = pymupdf.open(stream=tab0.engine.build_final_pdf_bytes(), filetype="pdf")
    assert rot_doc[0].rotation == 90
    rot_doc.close()


def test_context_bar_replaces_buttons_cleanly_on_mode_switch(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    expected = {
        "edit": ["Edit Text", "Add Text", "Whiteout", "Insert Image", "Word-Flow Editor", "Watermark", "Bates Numbers"],
        "annotate": ["Select", "Pen", "Highlight", "Underline", "Strike", "Note", "Rect", "Circle", "Line", "Arrow", "Eraser", "Color"],
        "organize": ["Visual Page Grid", "+ Blank Page", "Rotate 90° CW", "Combine PDFs", "Split PDF"],
        "forms": ["Place Signature", "Flatten Forms"],
        "protect": ["Encrypt (AES-256)", "Redact Area"],
        "export": ["Export Page (PNG)", "Export All Pages", "Extract Text (TXT)"],
    }
    for mode, labels in expected.items():
        win.set_mode(mode)
        actual = [b.text() for b in win.ribbon.context_bar.findChildren(QPushButton)]
        assert actual == labels
        assert win.ribbon.context_bar.isVisible()

    win.set_mode("view")
    assert win.ribbon.context_bar.findChildren(QPushButton) == []
    assert not win.ribbon.context_bar.isVisible()


def test_stamp_pixmap_cached_across_repaints(qtbot):
    import io
    from PIL import Image
    from app.core.models import StampItem

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    pw0 = tab.page_widgets[0]

    buf = io.BytesIO()
    Image.new("RGBA", (600, 300), (220, 38, 38, 255)).save(buf, format="PNG")
    stp = StampItem(page_idx=0, kind="image", rect=(40, 40, 200, 120), opacity=1.0, rotation=0.0, image_bytes=buf.getvalue())
    tab.engine.stamps.setdefault(0, []).append(stp)

    pw0.grab()
    key = (stp.item_id, len(stp.image_bytes))
    assert key in pw0._stamp_pixmap_cache
    first_cache_key = pw0._stamp_pixmap_cache[key].cacheKey()
    pw0.grab()
    assert pw0._stamp_pixmap_cache[key].cacheKey() == first_cache_key


def test_insert_image_preserves_aspect_ratio_and_rejects_corrupt(qtbot, tmp_path, monkeypatch):
    from PIL import Image
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()

    portrait_path = tmp_path / "portrait.png"
    Image.new("RGB", (200, 400), (37, 99, 235)).save(portrait_path)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **kw: (str(portrait_path), "Images (*.png)"))
    win._on_tool_action("insert_image", {})
    stp = tab.engine.stamps[0][-1]
    w_pt = stp.rect[2] - stp.rect[0]
    h_pt = stp.rect[3] - stp.rect[1]
    assert abs((w_pt / h_pt) - 0.5) < 0.02

    wide_path = tmp_path / "wide.png"
    Image.new("RGB", (400, 100), (22, 163, 74)).save(wide_path)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **kw: (str(wide_path), "Images (*.png)"))
    win._on_tool_action("insert_image", {})
    stp2 = tab.engine.stamps[0][-1]
    w2 = stp2.rect[2] - stp2.rect[0]
    h2 = stp2.rect[3] - stp2.rect[1]
    assert abs((w2 / h2) - 4.0) < 0.02

    bad_path = tmp_path / "bad.png"
    bad_path.write_bytes(b"not an image")
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **kw: warnings.append(a))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **kw: (str(bad_path), "Images (*.png)"))
    win._on_tool_action("insert_image", {})
    assert len(warnings) == 1
    assert len(tab.engine.stamps[0]) == 2


def test_word_flow_guards_image_only_pdf(qtbot, monkeypatch):
    import io
    from PIL import Image
    from PySide6.QtWidgets import QMessageBox

    img_buf = io.BytesIO()
    Image.new("RGB", (200, 200), (240, 240, 240)).save(img_buf, format="PNG")
    doc = pymupdf.open()
    for _ in range(2):
        p = doc.new_page(width=400, height=600)
        p.insert_image(pymupdf.Rect(20, 20, 380, 580), stream=img_buf.getvalue())
    scanned_bytes = doc.tobytes()
    doc.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.open_pdf_bytes(scanned_bytes, "scanned.pdf")
    assert tab is not None and tab.engine.page_count == 2

    notices = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: notices.append(a))
    win._on_tool_action("open_word_flow", {})
    assert len(notices) == 1
    assert tab.engine.page_count == 2


def test_lazy_thumbnails_and_selective_page_rerender(qtbot, monkeypatch):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    tab = win.load_sample_pdf()
    assert tab is not None
    # Sidebar starts hidden -> thumbnails are deferred until revealed
    assert win.sidebar._thumbs_dirty is True
    assert win.sidebar.thumb_list.count() == 0

    win._toggle_sidebar_tab(0)
    assert win.sidebar.isVisible()
    assert win.sidebar._thumbs_dirty is False
    assert win.sidebar.thumb_list.count() == tab.engine.page_count

    # Editing Page 1 without overflow must NOT re-render untouched Page 2
    rendered_pages = []
    orig_render = tab.engine.render_page_rgb

    def _spy_render(pno, zoom=1.0, rotation=0):
        rendered_pages.append(pno)
        return orig_render(pno, zoom=zoom, rotation=rotation)

    monkeypatch.setattr(tab.engine, "render_page_rgb", _spy_render)
    win.ribbon.set_mode("edit")
    pw0 = tab.page_widgets[0]
    blk = tab.engine.extract_text_blocks(0)[0]
    ed = pw0.open_editor_for_block(blk)
    ed.selectAll()
    QTest.keyClicks(ed, "Selective Rerender Test")
    pw0.commit_active_editor()

    assert 0 in rendered_pages
    assert 1 not in rendered_pages


def test_new_blank_recent_dirty_and_shortcuts(qtbot, tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QFileDialog

    settings_store: dict[str, object] = {}

    class _FakeSettings:
        def __init__(self, *a, **kw):
            pass

        def value(self, key, default=None):
            return settings_store.get(key, default)

        def setValue(self, key, val):
            settings_store[key] = val

    monkeypatch.setattr("app.ui.main_window.QSettings", _FakeSettings)

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    # 1. Create a blank PDF, verify clean title, add text -> dirty '*' appears, undo -> cleared
    tab = win.new_blank_pdf()
    assert tab is not None
    assert tab.engine.page_count == 1
    assert win.tabs.tabText(0) == "Untitled.pdf"
    assert not tab.dirty

    win.ribbon.set_mode("edit")
    win._set_active_tool("add_text")
    pw0 = tab.page_widgets[0]
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(80 * pw0.zoom), int(80 * pw0.zoom)))
    pw0.active_editor.selectAll()
    QTest.keyClicks(pw0.active_editor, "Blank Page Note")
    win.floating_bar.btn_done.click()
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert tab.dirty is True
    assert win.tabs.tabText(0) == "* Untitled.pdf"

    win.undo()
    assert tab.dirty is False
    assert win.tabs.tabText(0) == "Untitled.pdf"
    win.redo()
    assert tab.dirty is True
    assert win.tabs.tabText(0) == "* Untitled.pdf"

    # 2. Save As clears '*' and updates Recent Files submenu
    out_pdf = tmp_path / "blank_saved.pdf"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **kw: (str(out_pdf), "PDF Files (*.pdf)"))
    win.save_as_current_pdf()
    assert out_pdf.exists()
    assert tab.dirty is False
    assert win.tabs.tabText(0) == "blank_saved.pdf"
    assert win.tabs.tabToolTip(0) == f"{out_pdf} (1 page)"
    recent_texts = [a.text() for a in win.ribbon.recent_menu.actions()]
    assert str(out_pdf.resolve()) in recent_texts

    # 3. Zoom presets & close tab via shortcut helpers
    win.set_zoom_mode("100%")
    assert abs(tab.zoom - 1.0) < 0.01
    win._close_tab(win.tabs.currentIndex())
    assert win.tabs.count() == 0

    # Re-open from Recent Files menu action
    win.ribbon.recent_menu.actions()[0].trigger()
    assert win.tabs.count() == 1
    assert "Blank Page Note" in pymupdf.open(stream=win.current_tab().engine.build_final_pdf_bytes(), filetype="pdf")[0].get_text("text")


def test_canvas_context_menu_and_sticky_note_hover(qtbot, monkeypatch):
    from PySide6.QtWidgets import QToolTip
    from app.core.models import StampItem, StickyNote

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    tab = win.load_sample_pdf()
    pw0 = tab.page_widgets[0]

    # 1. Selection context menu -> Highlight Selection creates undoable markup
    blk0 = tab.engine.extract_text_blocks(0)[0]
    p0 = QPoint(int(blk0.rect[0] * pw0.zoom), int(blk0.rect[1] * pw0.zoom))
    p1 = QPoint(int(blk0.rect[2] * pw0.zoom), int(blk0.rect[3] * pw0.zoom))
    QTest.mousePress(pw0, Qt.LeftButton, Qt.NoModifier, p0)
    QTest.mouseMove(pw0, p1)
    QTest.mouseRelease(pw0, Qt.LeftButton, Qt.NoModifier, p1)
    assert pw0.get_selected_text() != ""

    menu_sel = pw0.build_context_menu(QPointF(p0))
    act_hl = next(a for a in menu_sel.actions() if a.text() == "Highlight Selection")
    act_hl.trigger()
    assert len(tab.engine.markups.get(0, [])) == 1
    win.undo()
    assert len(tab.engine.markups.get(0, [])) == 0

    # 2. Overlay context menu -> Rotate, Bring to Front, Lock, Delete
    s1 = StampItem(page_idx=0, kind="stamp", rect=(80, 120, 220, 170), text="FIRST")
    s2 = StampItem(page_idx=0, kind="stamp", rect=(80, 120, 220, 170), text="SECOND")
    tab.engine.stamps[0] = [s1, s2]
    center = QPointF(150 * pw0.zoom, 145 * pw0.zoom)
    menu_ov = pw0.build_context_menu(center)
    next(a for a in menu_ov.actions() if a.text() == "Rotate Overlay 90° CW").trigger()
    assert s2.rotation == (360 - 8 + 90) % 360

    act_lock = next(a for a in menu_ov.actions() if a.text() == "Lock Position")
    act_lock.trigger()
    assert s2.locked is True
    menu_ov2 = pw0.build_context_menu(center)
    assert not next(a for a in menu_ov2.actions() if a.text() == "Delete Overlay").isEnabled()
    next(a for a in menu_ov2.actions() if a.text() == "Lock Position").trigger()
    assert s2.locked is False
    assert next(a for a in menu_ov2.actions() if a.text() == "Delete Overlay").isEnabled()
    next(a for a in menu_ov2.actions() if a.text() == "Delete Overlay").trigger()
    assert len(tab.engine.stamps[0]) == 1

    # 3. Sticky note hover shows tooltip & context menu deletes note cleanly
    from PySide6.QtGui import QMouseEvent

    nt = StickyNote(page_idx=0, x=300.0, y=300.0, text="Review this figure")
    tab.engine.sticky_notes[0] = [nt]
    tips = []
    monkeypatch.setattr(QToolTip, "showText", lambda pos, txt, w=None: tips.append(txt))
    hover_pt = QPointF(300.0 * pw0.zoom, 300.0 * pw0.zoom)
    ev = QMouseEvent(
        QEvent.MouseMove,
        hover_pt,
        QPointF(pw0.mapToGlobal(hover_pt.toPoint())),
        Qt.NoButton,
        Qt.NoButton,
        Qt.NoModifier,
    )
    QApplication.sendEvent(pw0, ev)
    assert any("Review this figure" in t for t in tips)

    menu_nt = pw0.build_context_menu(QPointF(300 * pw0.zoom, 300 * pw0.zoom))
    next(a for a in menu_nt.actions() if a.text() == "Delete Sticky Note").trigger()
    assert len(tab.engine.sticky_notes[0]) == 0
    win.undo()
    assert len(tab.engine.sticky_notes[0]) == 1


def test_organizer_rotate_merge_reorder_and_bookmark_delete(qtbot, tmp_path):
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import MergeDialog, OrganizerDialog

    sample = create_sample_pdf_bytes()
    org = OrganizerDialog(sample)
    qtbot.addWidget(org)
    item0 = org.grid.item(0)
    pm_before = item0.icon().pixmap(130, 170)
    assert pm_before.height() > pm_before.width()
    item0.setSelected(True)
    org._rotate(90)
    pm_after = item0.icon().pixmap(130, 170)
    assert pm_after.width() > pm_after.height()

    p1 = tmp_path / "one.pdf"
    p2 = tmp_path / "two.pdf"
    p1.write_bytes(sample)
    p2.write_bytes(sample)
    md = MergeDialog(current_name=None)
    qtbot.addWidget(md)
    md.file_paths = [str(p1), str(p2)]
    md.list_widget.addItems(md.file_paths)
    md.list_widget.setCurrentRow(1)
    md._move(-1)
    assert md.file_paths == [str(p2), str(p1)]
    md.list_widget.setCurrentRow(0)
    md._remove_selected()
    assert md.file_paths == [str(p1)]

    # Custom bookmark deletion via SidebarPanel
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.open_pdf_bytes(sample, "bm.pdf")
    tab.engine.custom_bookmarks.append(("Chapter 1", 0))
    win.sidebar.refresh_outline()
    assert len(tab.engine.custom_bookmarks) == 1
    title, pno = tab.engine.custom_bookmarks.pop(0)
    win.sidebar.refresh_outline()
    win.sidebar.bookmarkRemoved.emit(title, pno)
    assert tab.dirty is True
    assert tab.engine.custom_bookmarks == []


def test_unsaved_changes_prompt_tab_and_window_close(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    pdf_path = tmp_path / "dirty_test.pdf"
    tab = win.new_blank_pdf()
    tab.engine.file_path = str(pdf_path)
    tab.engine.name = pdf_path.name
    win._set_tab_dirty(tab, True)
    tab.base_modified = True

    # 1. Cancel aborts closing tab and window
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **kw: QMessageBox.Cancel)
    win._request_close_tab(0)
    assert win.tabs.count() == 1

    win._prompt_on_close = True
    assert win.close() is False
    assert win.tabs.count() == 1

    # 2. Save persists changes before closing tab cleanly
    from app.core.models import StickyNote

    tab.engine.sticky_notes[0] = [StickyNote(page_idx=0, x=50, y=50, text="Saved before close")]
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **kw: QMessageBox.Save)
    win._request_close_tab(0)
    assert win.tabs.count() == 0
    assert pdf_path.exists()
    d = pymupdf.open(str(pdf_path))
    assert len(list(d[0].annots())) == 1
    d.close()

    # 3. Discard closes dirty window without saving
    tab2 = win.new_blank_pdf()
    win._set_tab_dirty(tab2, True)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **kw: QMessageBox.Discard)
    assert win.close() is True


def test_overlay_move_rotate_sticky_edit_undo_and_double_click_word(qtbot, monkeypatch):
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QColorDialog, QInputDialog
    from app.core.models import StampItem, StickyNote

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    tab = win.load_sample_pdf()
    pw0 = tab.page_widgets[0]

    # 1. Double-clicking in select mode selects word without needing drag
    blk0 = tab.engine.extract_text_blocks(0)[0]
    word_pt = QPoint(int((blk0.rect[0] + 15) * pw0.zoom), int(((blk0.rect[1] + blk0.rect[3]) / 2) * pw0.zoom))
    QTest.mouseDClick(pw0, Qt.LeftButton, Qt.NoModifier, word_pt)
    assert pw0.get_selected_text().strip() != ""
    pw0.clear_text_selection()

    # 2. Drag-moving an overlay records dirty + undoable rect change; double-clicking text stamp edits text
    stp = StampItem(page_idx=0, kind="stamp", rect=(80.0, 120.0, 220.0, 170.0), text="DRAFT")
    tab.engine.stamps[0] = [stp]
    p_center = QPoint(int(150 * pw0.zoom), int(145 * pw0.zoom))
    p_moved = QPoint(int(210 * pw0.zoom), int(195 * pw0.zoom))
    QTest.mousePress(pw0, Qt.LeftButton, Qt.NoModifier, p_center)
    QTest.mouseMove(pw0, p_moved)
    QTest.mouseRelease(pw0, Qt.LeftButton, Qt.NoModifier, p_moved)
    assert tab.dirty is True
    moved_rect = stp.rect
    assert moved_rect[0] > 100.0

    # Double-click stamp opens StampPropertiesDialog to edit text, font, size, color, opacity, angle, position
    from PySide6.QtWidgets import QDialog
    from app.ui.dialogs import StampPropertiesDialog

    def _mock_stamp_props(self_dlg):
        self_dlg.txt.setText("FINAL")
        self_dlg.font_combo.setCurrentText("Georgia")
        self_dlg.size.setValue(24)
        self_dlg.angle.setValue(-12)
        self_dlg.opacity.setValue(90)
        self_dlg.color_hex = "#1d4ed8"
        return QDialog.Accepted

    monkeypatch.setattr(StampPropertiesDialog, "exec", _mock_stamp_props)
    QTest.mouseDClick(pw0, Qt.LeftButton, Qt.NoModifier, p_moved)
    assert len(tab.engine.stamps[0]) == 1
    assert stp.text == "FINAL"
    assert stp.font_family == "Georgia"
    assert stp.font_size == 24.0
    assert stp.rotation == -12.0
    assert stp.color_hex == "#1d4ed8"

    win.undo()  # undo stamp properties edit
    assert stp.text == "DRAFT"
    assert stp.rotation == -8.0
    win.undo()  # undo move
    assert stp.rect == (80.0, 120.0, 220.0, 170.0)
    win.redo()
    assert stp.rect == moved_rect

    # 3. Rotate overlay via context menu is undoable & dirty
    menu = pw0.build_context_menu(QPointF(p_moved))
    next(a for a in menu.actions() if a.text() == "Rotate Overlay 90° CW").trigger()
    assert stp.rotation == 82.0
    win.undo()
    assert stp.rotation == -8.0

    # 4. Sticky note edit & color change syncs sidebar & supports undo
    from app.ui.dialogs import StickyNoteDialog

    nt = StickyNote(page_idx=0, x=280.0, y=280.0, text="Initial note")
    tab.engine.sticky_notes[0] = [nt]
    win.sidebar.refresh_annotations()

    def _mock_note_edit(self_dlg):
        self_dlg.editor.setPlainText("Updated note")
        return QDialog.Accepted

    monkeypatch.setattr(StickyNoteDialog, "exec", _mock_note_edit)
    monkeypatch.setattr(QColorDialog, "getColor", lambda *a, **kw: QColor("#22c55e"))
    nt_menu = pw0.build_context_menu(QPointF(280.0 * pw0.zoom, 280.0 * pw0.zoom))
    next(a for a in nt_menu.actions() if a.text() == "Edit Sticky Note...").trigger()
    next(a for a in nt_menu.actions() if a.text() == "Note Color...").trigger()
    assert nt.text == "Updated note"
    assert nt.color_hex == "#22c55e"
    assert any("Updated note" in win.sidebar.annot_list.item(i).text() for i in range(win.sidebar.annot_list.count()))
    win.undo()
    assert nt.color_hex == "#facc15"
    win.undo()
    assert nt.text == "Initial note"


def test_interactive_forms_and_pdf_links(qtbot):
    from PySide6.QtWidgets import QLineEdit

    doc = pymupdf.open()
    doc.new_page(width=500, height=600)
    doc.new_page(width=500, height=600)
    p1 = doc[0]
    p2 = doc[1]
    p1.insert_text((40, 40), "Jump target test", fontsize=12)
    p2.insert_text((40, 40), "Page two target", fontsize=12)
    p1.insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(40, 60, 180, 85), "page": 1})

    w_txt = pymupdf.Widget()
    w_txt.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    w_txt.field_name = "user_name"
    w_txt.rect = pymupdf.Rect(40, 110, 220, 138)
    p1.add_widget(w_txt)

    w_chk = pymupdf.Widget()
    w_chk.field_type = pymupdf.PDF_WIDGET_TYPE_CHECKBOX
    w_chk.field_name = "opt_in"
    w_chk.rect = pymupdf.Rect(40, 160, 65, 185)
    p1.add_widget(w_chk)

    w_cb = pymupdf.Widget()
    w_cb.field_type = pymupdf.PDF_WIDGET_TYPE_COMBOBOX
    w_cb.field_name = "plan"
    w_cb.choice_values = ["Basic", "Pro"]
    w_cb.field_value = "Basic"
    w_cb.rect = pymupdf.Rect(40, 210, 180, 238)
    p1.add_widget(w_cb)

    pdf_bytes = doc.tobytes()
    doc.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.open_pdf_bytes(pdf_bytes, "forms_links.pdf")
    pw0 = tab.page_widgets[0]

    # Clicking internal PDF link jumps to target page
    lnk_pt = QPoint(int(100 * pw0.zoom), int(72 * pw0.zoom))
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, lnk_pt)
    assert tab.current_page == 1
    win.go_to_page(0)

    # Interactive form fields: checkbox toggle, text field edit, and Undo back to clean
    chk_pt = QPoint(int(52 * pw0.zoom), int(172 * pw0.zoom))
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, chk_pt)
    assert tab.engine.form_values[(0, 1)] == "Yes"
    assert tab.dirty is True

    txt_pt = QPoint(int(100 * pw0.zoom), int(124 * pw0.zoom))
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, txt_pt)
    le = pw0.findChild(QLineEdit)
    assert le is not None
    le.setText("Bob Smith")
    QTest.keyClick(le, Qt.Key_Return)
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert tab.engine.form_values[(0, 0)] == "Bob Smith"

    out_doc = pymupdf.open(stream=tab.engine.build_final_pdf_bytes(), filetype="pdf")
    assert next(w for w in out_doc[0].widgets() if w.field_name == "user_name").field_value == "Bob Smith"
    assert next(w for w in out_doc[0].widgets() if w.field_name == "opt_in").field_value == "Yes"
    out_doc.close()

    win.undo()
    win.undo()
    assert tab.engine.form_values == {}
    assert tab.dirty is False


def test_annotate_tool_isolation_width_and_search_shortcuts(qtbot, monkeypatch):
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QColorDialog, QComboBox

    doc = pymupdf.open()
    doc.new_page(width=500, height=600)
    doc.new_page(width=500, height=600)
    doc[0].insert_text((40, 40), "Page one alpha match", fontsize=12)
    doc[1].insert_text((40, 40), "Page two alpha match", fontsize=12)
    pdf_bytes = doc.tobytes()
    doc.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.open_pdf_bytes(pdf_bytes, "search_annotate.pdf")

    # 1. Search Enter / Shift+Enter navigation, deep-paragraph scroll, typing debounce, and Escape clear
    win.ribbon.search_input.setText("alpha")
    assert win.ribbon.lbl_search_count.text() == "1/2"
    QTest.keyClick(win.ribbon.search_input, Qt.Key_Return)
    assert win.ribbon.lbl_search_count.text() == "2/2"
    assert tab.current_page == 1
    QTest.keyClick(win.ribbon.search_input, Qt.Key_Return, Qt.ShiftModifier)
    assert win.ribbon.lbl_search_count.text() == "1/2"
    assert tab.current_page == 0
    QTest.keyClick(win.ribbon.search_input, Qt.Key_Escape)
    assert win.ribbon.search_input.text() == ""
    assert win.ribbon.lbl_search_count.text() == "0/0"

    # Verify search scrolls down within a page past the 1st paragraph to lower matches
    sql_tab = win.open_pdf_path(str(SQL_PDF))
    assert sql_tab is not None
    win.ribbon.search_input.clear()
    win.ribbon.search_input.setFocus()
    QTest.keyClicks(win.ribbon.search_input, "Heap")
    QTest.keyClick(win.ribbon.search_input, Qt.Key_Return)  # flushes debounced typing search
    assert len(sql_tab.search_hits) > 2
    assert win.ribbon.lbl_search_count.text().startswith("1/")
    scroll_first = sql_tab.verticalScrollBar().value()
    # Step forward to a lower match on page 0 (beyond 1st para)
    p0_hits = [h for h in sql_tab.search_hits if h.page_idx == 0]
    assert len(p0_hits) >= 2 and p0_hits[-1].rect[1] > p0_hits[0].rect[1] + 200
    for _ in range(len(p0_hits) - 1):
        win.step_search(1)
    assert sql_tab.verticalScrollBar().value() > scroll_first + 100
    # Step once more into page 1
    win.step_search(1)
    assert sql_tab.current_page == 1

    # 2. Annotate mode: Pen color/width isolated from Highlighter color/width
    win.set_mode("annotate")
    monkeypatch.setattr(QColorDialog, "getColor", lambda *a, **kw: QColor("#1d4ed8"))
    win._on_tool_action("pick_color", {})
    combos = win.ribbon.context_bar.findChildren(QComboBox)
    assert len(combos) == 2
    width_cb = combos[1]
    width_cb.setCurrentIndex(width_cb.findText("5 pt"))
    assert win.tool_state["color"] == "#1d4ed8"
    assert win.tool_state["width"] == 5.0

    # Switch to Highlighter (yellow, 14pt, 0.35), then back to Rect -> restores #1d4ed8, 5pt, 1.0
    win._on_tool_action("tool:highlighter", {})
    assert win.tool_state["color"] == "#eab308"
    assert win.tool_state["width"] == 14.0
    win._on_tool_action("tool:rect", {})
    assert win.tool_state["color"] == "#1d4ed8"
    assert win.tool_state["width"] == 5.0
    assert win.tool_state["opacity"] == 1.0


def test_pdf_print_dialog_preview_ranges_and_pdf_output(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import PdfPrintDialog

    sample = create_sample_pdf_bytes()
    dlg = PdfPrintDialog(sample, current_page_zero=1, doc_name="sample.pdf")
    qtbot.addWidget(dlg)
    dlg.show()
    qtbot.wait(20)
    assert dlg.preview.pageCount() == 2

    dlg.rb_custom.setChecked(True)
    dlg.range_input.setText("2")
    assert dlg.selected_page_indices() == [1]

    out_pdf = tmp_path / "printed_out.pdf"
    dlg.printer_combo.setCurrentText(PdfPrintDialog.PDF_FILE_OPTION)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **kw: (str(out_pdf), "PDF Files (*.pdf)"))
    dlg.btn_print.click()
    assert dlg.result() == PdfPrintDialog.Accepted
    dlg.render_to_printer(dlg.printer)
    dlg.close_doc()

    assert out_pdf.exists()
    printed = pymupdf.open(str(out_pdf))
    assert len(printed) == 1
    printed.close()


def test_sidebar_active_indicators_and_lazy_expand_collapse(qtbot, monkeypatch):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    tab = win.open_pdf_path(str(SQL_PDF))
    assert tab is not None

    # Opening a 13-page PDF should only render visible pages initially, not all 13 off-screen pages
    unrendered_initial = sum(1 for pw in tab.page_widgets if pw.needs_render())
    assert unrendered_initial >= 10

    # Right-rail buttons reflect active sidebar tab cleanly
    btn_pages = win._right_rail_tab_buttons[0][0]
    btn_outline = win._right_rail_tab_buttons[1][0]
    btn_notes = win._right_rail_tab_buttons[2][0]
    assert not btn_pages.isChecked()

    win._toggle_sidebar_tab(0)
    assert win.sidebar.isVisible()
    assert btn_pages.isChecked() and not btn_outline.isChecked() and not btn_notes.isChecked()
    assert win.sidebar.tabs.currentIndex() == 0

    # Switching tabs inside sidebar updates active right-rail button immediately
    win.sidebar.tabs.setCurrentIndex(1)
    assert btn_outline.isChecked() and not btn_pages.isChecked() and not btn_notes.isChecked()

    # Track page renders during expand/collapse: must only re-render visible page(s), never off-screen pages
    rendered_pages = []
    orig_render = tab.engine.render_page_rgb

    def _spy(pno, zoom=1.0, rotation=0):
        rendered_pages.append(pno)
        return orig_render(pno, zoom=zoom, rotation=rotation)

    monkeypatch.setattr(tab.engine, "render_page_rgb", _spy)
    win._toggle_sidebar_tab(2)  # switch to Notes while open
    assert btn_notes.isChecked() and not btn_outline.isChecked()
    win._toggle_sidebar_tab(2)  # collapse sidebar
    assert not win.sidebar.isVisible()
    assert not btn_pages.isChecked() and not btn_outline.isChecked() and not btn_notes.isChecked()
    assert len(rendered_pages) <= 2
    assert 12 not in rendered_pages


def test_partial_editor_formatting_preserves_block_defaults(qtbot):
    from PySide6.QtGui import QTextCursor

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    tab = win.open_pdf_path(str(SQL_PDF))
    assert tab is not None
    win.ribbon.set_mode("edit")
    pw0 = tab.page_widgets[0]
    blk = next(b for b in tab.engine.extract_text_blocks(0) if "Physically, SQL Server tables" in b.plain_text)
    ed = pw0.open_editor_for_block(blk)
    orig_size = blk.font_size
    cur = ed.textCursor()
    cur.setPosition(0)
    cur.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor, 10)
    ed.setTextCursor(cur)
    ed.set_font_size_pt(22)
    ed.set_text_color("#dc2626")
    assert blk.font_size == orig_size
    assert blk.color_hex == "#000000"
    pw0.commit_active_editor()

    saved_doc = pymupdf.open(stream=tab.engine.build_final_pdf_bytes(), filetype="pdf")
    spans = [
        sp
        for b in saved_doc[0].get_text("dict")["blocks"]
        if b["type"] == 0
        for ln in b["lines"]
        for sp in ln["spans"]
    ]
    assert any("Physically" in s["text"] and s["size"] > 18.0 for s in spans)
    assert any("SQL Server tables" in s["text"] and s["size"] < 15.0 for s in spans)
    saved_doc.close()


def test_sticky_note_drag_and_vector_annotation_select_recolor_delete(qtbot, monkeypatch):
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QColorDialog
    from app.core.models import ShapeItem, StickyNote, TextMarkup

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    tab = win.open_pdf_path(str(SQL_PDF))
    assert tab is not None
    pw0 = tab.page_widgets[0]
    win.set_mode("view")

    nt = StickyNote(page_idx=0, x=140.0, y=220.0, text="Drag me")
    tab.engine.sticky_notes[0] = [nt]
    QTest.mousePress(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(140 * pw0.zoom), int(220 * pw0.zoom)))
    QTest.mouseMove(pw0, QPoint(int(210 * pw0.zoom), int(260 * pw0.zoom)))
    QTest.mouseRelease(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(210 * pw0.zoom), int(260 * pw0.zoom)))
    assert nt.x > 180.0 and nt.y > 240.0
    win.undo()
    assert abs(nt.x - 140.0) < 0.5 and abs(nt.y - 220.0) < 0.5

    sh = ShapeItem(page_idx=0, shape_type="rect", rect=(60.0, 300.0, 180.0, 360.0), color_hex="#ef4444")
    mk = TextMarkup(page_idx=0, markup_type="highlight", rects=[(200.0, 300.0, 260.0, 316.0)])
    tab.engine.shapes[0] = [sh]
    tab.engine.markups[0] = [mk]
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(120 * pw0.zoom), int(300 * pw0.zoom)))
    assert pw0.selected_item is sh
    QTest.keyClick(pw0, Qt.Key_Delete)
    assert tab.engine.shapes[0] == []
    win.undo()
    assert len(tab.engine.shapes[0]) == 1

    mk_menu = pw0.build_context_menu(QPointF(230 * pw0.zoom, 308 * pw0.zoom))
    monkeypatch.setattr(QColorDialog, "getColor", lambda *a, **kw: QColor("#10b981"))
    next(a for a in mk_menu.actions() if a.text() == "Change Color...").trigger()
    assert mk.color_hex == "#10b981"
    QTest.keyClick(pw0, Qt.Key_Delete)
    assert tab.engine.markups[0] == []
    win.undo()
    assert len(tab.engine.markups[0]) == 1


def test_find_replace_dialog_replaces_vector_text_and_undoes(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    fr = win.open_find_replace_dialog()
    assert fr is not None
    fr.find_input.setText("Edit & Watermark")
    fr.replace_input.setText("Inline Vector")
    fr.btn_replace_all.click()
    assert "Inline Vector" in pymupdf.open(stream=tab.engine.build_final_pdf_bytes(), filetype="pdf")[0].get_text("text")
    assert "Replaced" in fr.lbl_status.text()

    win.undo()
    assert "Edit & Watermark" in pymupdf.open(stream=tab.engine.build_final_pdf_bytes(), filetype="pdf")[0].get_text("text")

    # Repeated single Replace Next via Enter key in Replace input highlights remaining matches & keeps original baseline
    fr.find_input.setText("Vector")
    fr.replace_input.setText("Crisp")
    fr.replace_input.setFocus()
    QTest.keyClick(fr.replace_input, Qt.Key_Return)
    qtbot.wait(15)
    assert tab.search_spec == ("Vector", False, False)
    assert len(tab.search_hits) >= 1
    first_op = next(iter(next(iter(tab.engine.in_place_edits.values())).values()))
    orig_snapshot_text = first_op.original_text

    # Replace remaining match on the same document/block and confirm baseline original_text stays intact
    QTest.keyClick(fr.replace_input, Qt.Key_Return)
    qtbot.wait(15)
    second_op = tab.engine.in_place_edits.get(first_op.page_idx, {}).get(first_op.block_id)
    if second_op is not None:
        assert second_op.original_text == orig_snapshot_text
    fr.close()


def test_document_snapshot_undo_redo_and_sidebar_actions(qtbot):
    from app.core.models import StickyNote

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    tab = win.open_pdf_path(str(SQL_PDF))
    assert tab is not None
    orig_pages = tab.engine.page_count

    win._on_sidebar_page_action("insert_blank_after", 0)
    assert tab.engine.page_count == orig_pages + 1
    win.undo()
    assert tab.engine.page_count == orig_pages
    win.redo()
    assert tab.engine.page_count == orig_pages + 1
    win.undo()
    assert tab.engine.page_count == orig_pages

    nt_sb = StickyNote(page_idx=1, x=120.0, y=180.0, text="Sidebar note check")
    tab.engine.sticky_notes[1] = [nt_sb]
    win.sidebar.refresh_annotations()
    win._on_sidebar_annot_jump(1, (104.0, 164.0, 136.0, 196.0))
    assert tab.current_page == 1
    win._on_sidebar_annot_delete(1, "note", nt_sb)
    assert tab.engine.sticky_notes[1] == []
    win.undo()
    assert len(tab.engine.sticky_notes[1]) == 1

    tab.engine.custom_bookmarks.append(("Old Name", 0))
    win.sidebar.refresh_outline()
    tab.engine.custom_bookmarks[0] = ("New Name", 0)
    win.sidebar.bookmarkRenamed.emit("Old Name", "New Name", 0)
    assert tab.dirty is True


def test_split_every_n_signature_reuse_print_label_jpeg_and_ui_sync(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import PdfPrintDialog, SignatureDialog, SplitDialog

    # 1. Print dialog live page count label updates cleanly
    dlg_print = PdfPrintDialog(create_sample_pdf_bytes())
    qtbot.addWidget(dlg_print)
    dlg_print.show()
    qtbot.wait(30)
    assert dlg_print.lbl_prev_page.text() == "Page 1 / 2"
    dlg_print.close_doc()
    dlg_print.close()

    # 2. SplitDialog every-N mode
    dlg_split = SplitDialog(10)
    qtbot.addWidget(dlg_split)
    dlg_split.rb_every_n.setChecked(True)
    dlg_split.every_n_spin.setValue(4)
    dlg_split._validate_and_accept()
    assert dlg_split.result() == SplitDialog.Accepted
    assert dlg_split.is_every_n_mode() and dlg_split.every_n_value() == 4

    # 3. SignatureDialog session reuse + undo_stroke
    SignatureDialog._SAVED_SIGNATURES.clear()
    sig1 = SignatureDialog()
    qtbot.addWidget(sig1)
    sig1.pad._strokes.append([QPoint(10, 10), QPoint(50, 30)])
    assert len(sig1.pad._strokes) == 1
    sig1.pad.undo_stroke()
    assert len(sig1.pad._strokes) == 0
    sig1.tabs.setCurrentIndex(1)
    sig1.type_input.setText("Alice Reviewer")
    sig1._on_accept()
    assert sig1.result() == SignatureDialog.Accepted and sig1.result_png_bytes

    sig2 = SignatureDialog()
    qtbot.addWidget(sig2)
    assert sig2.saved_list.count() == 1
    sig2.tabs.setCurrentIndex(3)
    sig2._on_accept()
    assert sig2.result_png_bytes == sig1.result_png_bytes

    # 4. Duplicate tab guard, Pan contextual tool indicator sync, and JPEG page export
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab1 = win.open_pdf_path(str(SQL_PDF))
    tab2 = win.open_pdf_path(str(SQL_PDF))
    assert tab2 is tab1 and win.tabs.count() == 1

    win.set_mode("annotate")
    assert win.ribbon._mode_tool_buttons["pen"].isChecked()
    win.left_rail.btn_pan.click()
    assert win.tool_state["tool"] == "pan"
    assert not win.ribbon._mode_tool_buttons["pen"].isChecked()

    jpg_out = tmp_path / "page1.jpg"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **kw: (str(jpg_out), "JPEG Image (*.jpg *.jpeg)"))
    win._on_tool_action("export_png", {})
    assert jpg_out.exists() and jpg_out.read_bytes().startswith(b"\xff\xd8")


def test_left_rail_and_context_ribbon_active_highlighting(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    qtbot.wait(10)

    def _bg_hex(widget) -> str:
        return widget.grab().toImage().pixelColor(4, 4).name().lower()

    def _has_white_icon_pixel(btn, icon_sz: int = 18) -> bool:
        pm = btn.icon().pixmap(icon_sz, icon_sz)
        img = pm.toImage()
        return any(
            img.pixelColor(x, y).alpha() > 200 and img.pixelColor(x, y).red() > 240 and img.pixelColor(x, y).blue() > 240
            for x in range(img.width())
            for y in range(img.height())
        )

    accent_hex = win.accent_color.lower()

    # Initial View mode: View button active with accent fill and white icon
    btn_view = win.left_rail.buttons["view"][0]
    btn_edit = win.left_rail.buttons["edit"][0]
    assert btn_view.isChecked() and not btn_edit.isChecked()
    assert _bg_hex(btn_view) == accent_hex
    assert _bg_hex(btn_edit) != accent_hex
    assert _has_white_icon_pixel(btn_view)
    assert not _has_white_icon_pixel(btn_edit)

    # Switch to Edit mode: Left rail Edit highlighted + Edit Text pill highlighted vs Add Text pill
    win.set_mode("edit")
    qtbot.wait(10)
    assert btn_edit.isChecked() and not btn_view.isChecked()
    assert _bg_hex(btn_edit) == accent_hex
    assert _has_white_icon_pixel(btn_edit)
    assert not _has_white_icon_pixel(btn_view)

    b_edit_text = win.ribbon._mode_tool_buttons["edit_text"]
    b_add_text = win.ribbon._mode_tool_buttons["add_text"]
    assert b_edit_text.isChecked() and not b_add_text.isChecked()
    assert _bg_hex(b_edit_text) == accent_hex
    assert _bg_hex(b_add_text) != accent_hex

    b_add_text.click()
    qtbot.wait(10)
    assert b_add_text.isChecked() and not b_edit_text.isChecked()
    assert _bg_hex(b_add_text) == accent_hex
    assert _bg_hex(b_edit_text) != accent_hex

    # Annotate mode: Pen active by default, switching to Highlighter updates pill color
    win.set_mode("annotate")
    qtbot.wait(10)
    b_pen = win.ribbon._mode_tool_buttons["pen"]
    b_hl = win.ribbon._mode_tool_buttons["highlighter"]
    assert _bg_hex(b_pen) == accent_hex
    assert _bg_hex(b_hl) != accent_hex
    b_hl.click()
    qtbot.wait(10)
    assert _bg_hex(b_hl) == accent_hex
    assert _bg_hex(b_pen) != accent_hex

    # Protect mode: Redact Area distinguishes unchecked vs active state
    win.set_mode("protect")
    qtbot.wait(10)
    b_redact = win.ribbon._mode_tool_buttons["redact"]
    assert not b_redact.isChecked()
    assert _bg_hex(b_redact) != "#dc2626"
    b_redact.click()
    qtbot.wait(10)
    assert b_redact.isChecked()
    assert _bg_hex(b_redact) == "#dc2626"

    # Dark theme + Pan toggle preserve active white icons and accent highlights exclusively
    win.toggle_theme()
    win.left_rail.btn_pan.click()
    qtbot.wait(10)
    assert _bg_hex(win.left_rail.btn_pan) == accent_hex
    assert _has_white_icon_pixel(win.left_rail.btn_pan, 16)
    for mode_btn, _ in win.left_rail.buttons.values():
        assert not mode_btn.isChecked()
        assert _bg_hex(mode_btn) != accent_hex


def test_unedited_edit_text_click_does_not_commit_or_rearrange(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    tab = win.open_pdf_path(str(SQL_PDF))
    assert tab is not None
    orig_pages = tab.engine.page_count
    orig_p0 = [(b.plain_text, b.rect) for b in tab.engine.extract_text_blocks(0)]
    orig_p1 = [(b.plain_text, b.rect) for b in tab.engine.extract_text_blocks(1)]

    win.set_mode("edit")
    pw0 = tab.page_widgets[0]

    # Click bold heading and body paragraph without editing, including Ctrl+A and zoom while editor open
    for needle in ("Physical Implementation:", "Physically, SQL Server tables"):
        blk = next(b for b in tab.engine.extract_text_blocks(0) if needle in b.plain_text)
        cx = int(((blk.rect[0] + blk.rect[2]) / 2.0) * pw0.zoom)
        cy = int(((blk.rect[1] + blk.rect[3]) / 2.0) * pw0.zoom)
        QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(cx, cy))
        assert pw0.active_editor is not None
        QTest.keyClick(pw0.active_editor, Qt.Key_A, Qt.ControlModifier)
        win.step_zoom(1.1)

    win.floating_bar.btn_done.click()
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert pw0.active_editor is None

    # Opening Add Text and clicking Done without typing leaves no placeholder behind
    win._set_active_tool("add_text")
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(80 * pw0.zoom), int(480 * pw0.zoom)))
    assert pw0.active_editor is not None
    win.floating_bar.btn_done.click()
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    assert tab.engine.in_place_edits == {}
    assert tab.dirty is False
    assert tab.undo_stack == []
    assert tab.engine.page_count == orig_pages
    assert [(b.plain_text, b.rect) for b in tab.engine.extract_text_blocks(0)] == orig_p0
    assert [(b.plain_text, b.rect) for b in tab.engine.extract_text_blocks(1)] == orig_p1


def test_theme_and_accent_persist_across_restarts(qtbot, _isolate_qsettings):
    win1 = MainWindow()
    qtbot.addWidget(win1)
    assert win1.dark_theme is False
    assert win1.accent_color == "#ea2e3f"
    assert not win1.ribbon.act_theme.isChecked()
    assert win1.ribbon._accent_actions["#ea2e3f"].isChecked()

    win1.toggle_theme()
    win1.set_accent_theme("#2563eb", "#1d4ed8")
    assert _isolate_qsettings["darkTheme"] is True
    assert _isolate_qsettings["accentColor"] == "#2563eb"
    win1.close()

    # Re-open a fresh MainWindow sharing the persisted QSettings store
    win2 = MainWindow()
    qtbot.addWidget(win2)
    assert win2.dark_theme is True
    assert win2.accent_color == "#2563eb"
    assert win2.accent_hover == "#1d4ed8"
    assert win2.ribbon.act_theme.isChecked()
    assert win2.ribbon._accent_actions["#2563eb"].isChecked()
    win2.close()

    # Verify INI/Registry string booleans ("false") parse accurately
    _isolate_qsettings["darkTheme"] = "false"
    win3 = MainWindow()
    qtbot.addWidget(win3)
    assert win3.dark_theme is False
    assert not win3.ribbon.act_theme.isChecked()
    win3.close()


def test_edit_watermark_is_movable_editable_and_undoable(qtbot, monkeypatch):
    from PySide6.QtWidgets import QDialog
    from app.ui.dialogs import WatermarkDialog

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    assert tab is not None and tab.engine.page_count == 2
    pw0 = tab.page_widgets[0]
    win.set_mode("edit")

    orig_wm_init = WatermarkDialog.__init__

    def _mock_add_exec(self_dlg):
        self_dlg.txt.setText("CONFIDENTIAL")
        self_dlg.font_combo.setCurrentText("Georgia")
        self_dlg.size.setValue(40)
        self_dlg.angle.setValue(-35)
        self_dlg.opacity.setValue(40)
        self_dlg.color_hex = "#2563eb"
        self_dlg.scope_combo.setCurrentIndex(0)
        return QDialog.Accepted

    monkeypatch.setattr(WatermarkDialog, "exec", _mock_add_exec)
    win._on_tool_action("open_watermark", {})

    assert len(tab.engine.stamps.get(0, [])) == 1
    assert len(tab.engine.stamps.get(1, [])) == 1
    wm0 = tab.engine.stamps[0][0]
    assert wm0.kind == "watermark"
    assert wm0.font_family == "Georgia"
    assert pw0.selected_item is wm0

    # Drag watermark directly in Edit mode to move position
    cx0 = (wm0.rect[0] + wm0.rect[2]) / 2.0
    cy0 = (wm0.rect[1] + wm0.rect[3]) / 2.0
    p_start = QPoint(int(cx0 * pw0.zoom), int(cy0 * pw0.zoom))
    p_end = QPoint(int((cx0 + 50.0) * pw0.zoom), int((cy0 + 40.0) * pw0.zoom))
    QTest.mousePress(pw0, Qt.LeftButton, Qt.NoModifier, p_start)
    QTest.mouseMove(pw0, p_end)
    QTest.mouseRelease(pw0, Qt.LeftButton, Qt.NoModifier, p_end)
    assert (wm0.rect[0] + wm0.rect[2]) / 2.0 > cx0 + 25.0

    # Double-click watermark to edit text, font, size, color, opacity, angle
    def _mock_edit_exec(self_dlg):
        assert self_dlg._editing is True
        self_dlg.txt.setText("TOP SECRET")
        self_dlg.font_combo.setCurrentText("Times New Roman")
        self_dlg.size.setValue(54)
        self_dlg.angle.setValue(-15)
        self_dlg.opacity.setValue(60)
        self_dlg.color_hex = "#059669"
        return QDialog.Accepted

    monkeypatch.setattr(WatermarkDialog, "exec", _mock_edit_exec)
    QTest.mouseDClick(pw0, Qt.LeftButton, Qt.NoModifier, p_end)
    assert wm0.text == "TOP SECRET"
    assert wm0.font_family == "Times New Roman"
    assert wm0.font_size == 54.0
    assert wm0.rotation == -15.0
    assert abs(wm0.opacity - 0.60) < 0.01
    assert wm0.color_hex == "#059669"

    # Undo property edit, undo move, and undo batch watermark creation cleanly
    win.undo()
    assert wm0.text == "CONFIDENTIAL"
    assert wm0.font_family == "Georgia"
    win.undo()
    assert abs((wm0.rect[0] + wm0.rect[2]) / 2.0 - cx0) < 1.0
    win.undo()
    assert tab.engine.stamps.get(0, []) == []
    assert tab.engine.stamps.get(1, []) == []
    win.redo()
    assert len(tab.engine.stamps.get(0, [])) == 1
    assert len(tab.engine.stamps.get(1, [])) == 1


def test_draw_stamp_auto_selects_moves_resizes_and_scales_font(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    pw0 = tab.page_widgets[0]

    # Start in Draw mode (Pen active by default) and place a stamp
    win.set_mode("annotate")
    assert win.tool_state["tool"] == "pen"
    stamp_cb = win.ribbon.context_bar.findChild(QComboBox)
    stamp_cb.setCurrentText("APPROVED")

    # Placing a stamp auto-selects it and switches to Select so dragging moves it instead of drawing ink!
    assert len(tab.engine.stamps.get(0, [])) == 1
    stp = tab.engine.stamps[0][0]
    assert pw0.selected_item is stp
    assert win.tool_state["tool"] == "select"
    assert win.ribbon._mode_tool_buttons["select"].isChecked()
    assert tab.engine.ink_strokes.get(0, []) == []

    # Drag stamp center to new position
    orig_rect = stp.rect
    cx = int(((orig_rect[0] + orig_rect[2]) / 2.0) * pw0.zoom)
    cy = int(((orig_rect[1] + orig_rect[3]) / 2.0) * pw0.zoom)
    QTest.mousePress(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(cx, cy))
    QTest.mouseMove(pw0, QPoint(cx + 40, cy + 30))
    QTest.mouseRelease(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(cx + 40, cy + 30))
    assert tab.engine.ink_strokes.get(0, []) == []
    assert stp.rect[0] > orig_rect[0] + 10.0

    # Drag bottom-right resize handle to grow stamp -> font_size scales proportionally and Undo reverts both
    moved_rect = stp.rect
    orig_fs = stp.font_size
    br = QPoint(int(moved_rect[2] * pw0.zoom), int(moved_rect[3] * pw0.zoom))
    br_grown = QPoint(int((moved_rect[2] + 60.0) * pw0.zoom), int((moved_rect[3] + 35.0) * pw0.zoom))
    QTest.mousePress(pw0, Qt.LeftButton, Qt.NoModifier, br)
    QTest.mouseMove(pw0, br_grown)
    QTest.mouseRelease(pw0, Qt.LeftButton, Qt.NoModifier, br_grown)
    assert stp.rect[3] > moved_rect[3] + 15.0
    assert stp.font_size > orig_fs

    win.undo()
    assert stp.rect == moved_rect
    assert stp.font_size == orig_fs


def test_add_text_defaults_to_black_and_draw_color_button_shows_swatch(qtbot, monkeypatch):
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QColorDialog

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    pw0 = tab.page_widgets[0]

    # Add Text must default to black ink (#000000), not pen red (#ef4444)
    win.set_mode("edit")
    win._set_active_tool("add_text")
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(80 * pw0.zoom), int(480 * pw0.zoom)))
    assert pw0.active_editor is not None
    assert pw0.active_editor.current_format_state()["color"].lower() == "#000000"
    pw0.cancel_active_editor()

    # Draw Color button displays active tool's color swatch
    win.set_mode("annotate")
    c_btn = win.ribbon._color_btn
    assert c_btn is not None
    assert c_btn.icon().pixmap(12, 12).toImage().pixelColor(6, 6).name().lower() == "#ef4444"

    win._set_active_tool("highlighter")
    assert c_btn.icon().pixmap(12, 12).toImage().pixelColor(6, 6).name().lower() == "#eab308"

    monkeypatch.setattr(QColorDialog, "getColor", lambda *a, **kw: QColor("#10b981"))
    win._on_tool_action("pick_color", {})
    assert c_btn.icon().pixmap(12, 12).toImage().pixelColor(6, 6).name().lower() == "#10b981"


def test_grouped_ribbon_menus_across_modes(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    expected_groups = {
        "edit": [
            ("TEXT", ["Edit Text", "Add Text"]),
            ("MASK", ["Whiteout"]),
            ("INSERT & FLOW", ["Insert Image", "Word-Flow Editor"]),
            ("PAGE OVERLAYS", ["Watermark", "Bates Numbers"]),
        ],
        "annotate": [
            ("CURSOR", ["Select"]),
            ("FREEHAND", ["Pen", "Highlight"]),
            ("TEXT MARKUP", ["Underline", "Strike", "Note"]),
            ("SHAPES", ["Rect", "Circle", "Line", "Arrow"]),
            ("ERASE", ["Eraser"]),
            ("STAMPS", []),
            ("TOOL STYLE", ["Color"]),
        ],
        "organize": [
            ("PAGE VIEW", ["Visual Page Grid"]),
            ("CURRENT PAGE", ["+ Blank Page", "Rotate 90° CW"]),
            ("DOCUMENT", ["Combine PDFs", "Split PDF"]),
        ],
        "forms": [
            ("SIGNATURE", ["Place Signature"]),
            ("FORM DATA", ["Flatten Forms"]),
        ],
        "protect": [
            ("SECURITY", ["Encrypt (AES-256)"]),
            ("REDACTION", ["Redact Area"]),
        ],
        "export": [
            ("IMAGES", ["Export Page (PNG)", "Export All Pages"]),
            ("TEXT", ["Extract Text (TXT)"]),
        ],
    }

    for mode, spec in expected_groups.items():
        win.set_mode(mode)
        qtbot.wait(10)
        groups = win.ribbon.context_groups()
        assert [(g.title, [b.text() for b in g.findChildren(QPushButton)]) for g in groups] == spec
        if QApplication.platformName() != "offscreen":
            assert win.ribbon.context_bar.sizeHint().width() <= win.width()
        for g in groups:
            assert g.isVisible() and g.width() > 20 and g.height() > 25

    win.set_mode("view")
    assert win.ribbon.context_groups() == []
    assert not win.ribbon.context_bar.isVisible()


def test_selection_bar_edits_stamp_watermark_image_shape_and_undoes(qtbot, monkeypatch):
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QColorDialog
    from app.core.models import ShapeItem

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    pw0 = tab.page_widgets[0]
    sb = win.ribbon.selection_bar
    assert not sb.isVisible()

    # Place Stamp in Draw mode -> SelectionBar pops up immediately for Stamp
    win.set_mode("annotate")
    stamp_cb = win.ribbon.context_bar.findChild(QComboBox)
    stamp_cb.setCurrentText("CONFIDENTIAL")
    qtbot.wait(10)
    stp = tab.engine.stamps[0][0]
    assert sb.isVisible()
    assert sb.lbl_badge.text() == "Selected: Stamp"
    if QApplication.platformName() != "offscreen":
        assert sb.sizeHint().width() <= win.width()
    assert sb.font_wrap.isVisible() and sb.size_wrap.isVisible()
    assert sb.color_wrap.isVisible() and sb.opacity_wrap.isVisible() and sb.angle_wrap.isVisible()
    assert not sb.stroke_wrap.isVisible()

    # Change color, opacity, rotation, font, and size directly from SelectionBar
    monkeypatch.setattr(QColorDialog, "getColor", lambda *a, **kw: QColor("#2563eb"))
    sb.btn_color.click()
    assert stp.color_hex == "#2563eb"
    assert sb.btn_color.text() == "#2563EB"

    sb.opacity_spin.setValue(45)
    assert abs(stp.opacity - 0.45) < 0.01

    sb.angle_spin.setValue(25)
    assert stp.rotation == 25.0
    sb.btn_rot90.click()
    assert stp.rotation == 115.0

    orig_w = stp.rect[2] - stp.rect[0]
    sb.font_combo.setCurrentText("Georgia")
    assert stp.font_family == "Georgia"
    sb.size_spin.setValue(32)
    assert stp.font_size == 32.0
    assert (stp.rect[2] - stp.rect[0]) > orig_w

    # Lock disables edits, unlock re-enables, and Undo reverts steps cleanly
    sb.btn_lock.click()
    assert stp.locked is True
    assert not sb.color_wrap.isEnabled() and not sb.btn_delete.isEnabled()
    sb.btn_lock.click()
    assert stp.locked is False
    assert sb.color_wrap.isEnabled()

    # Undo lock toggle -> undo lock -> undo size -> undo font -> undo rot90 -> undo angle -> undo opacity -> undo color
    for _ in range(8):
        win.undo()
    assert stp.color_hex == "#dc2626"
    assert abs(stp.opacity - 0.85) < 0.01
    assert stp.rotation == -8.0

    # Switching to Pen tool clears selection and hides SelectionBar
    win.ribbon._mode_tool_buttons["pen"].click()
    assert pw0.selected_item is None
    assert not sb.isVisible()

    # Selecting a Shape displays Shape-specific controls (Width, Color, Opacity, Delete) without Font/Angle
    sh = ShapeItem(page_idx=0, shape_type="rect", rect=(80.0, 260.0, 180.0, 320.0), color_hex="#ef4444", stroke_width=3.0)
    tab.engine.shapes[0] = [sh]
    win.ribbon._mode_tool_buttons["select"].click()
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(120 * pw0.zoom), int(260 * pw0.zoom)))
    assert pw0.selected_item is sh
    assert sb.isVisible()
    assert sb.lbl_badge.text() == "Selected: Rect"
    assert sb.stroke_wrap.isVisible() and sb.color_wrap.isVisible() and sb.opacity_wrap.isVisible()
    assert not sb.font_wrap.isVisible() and not sb.angle_wrap.isVisible()
    sb.stroke_spin.setValue(6)
    assert sh.stroke_width == 6.0
    sb.opacity_spin.setValue(60)
    assert abs(sh.opacity - 0.60) < 0.01
    sb.btn_delete.click()
    assert tab.engine.shapes[0] == []
    assert not sb.isVisible()
    win.undo()
    assert len(tab.engine.shapes[0]) == 1

    # Selecting a Watermark & Image overlay show appropriate SelectionBar fields
    import io
    from PIL import Image
    from app.core.models import StampItem

    wm = StampItem(
        page_idx=0,
        kind="watermark",
        rect=(120.0, 420.0, 320.0, 480.0),
        text="DRAFT",
        color_hex="#059669",
        font_size=40.0,
        opacity=0.35,
        rotation=-45.0,
    )
    tab.engine.stamps[0].append(wm)
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(220 * pw0.zoom), int(450 * pw0.zoom)))
    assert pw0.selected_item is wm
    assert sb.lbl_badge.text() == "Selected: Watermark"
    assert sb.opacity_spin.value() == 35 and sb.angle_spin.value() == -45
    sb.opacity_spin.setValue(55)
    assert abs(wm.opacity - 0.55) < 0.01

    buf = io.BytesIO()
    Image.new("RGBA", (80, 40), (37, 99, 235, 255)).save(buf, format="PNG")
    assert win._place_image_overlay(tab, buf.getvalue(), 120.0, 80.0)
    assert sb.lbl_badge.text() == "Selected: Image / Signature"
    assert not sb.font_wrap.isVisible() and not sb.color_wrap.isVisible()
    assert sb.opacity_wrap.isVisible() and sb.angle_wrap.isVisible()
    sb.angle_spin.setValue(90)
    assert tab.engine.stamps[0][-1].rotation == 90.0


def test_draw_color_and_width_apply_to_selected_stamp_and_shape(qtbot, monkeypatch):
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QColorDialog
    from app.core.models import ShapeItem

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    pw0 = tab.page_widgets[0]

    # Placing a Stamp auto-selects it; clicking Draw -> Color recolors the selected Stamp with Undo
    win.set_mode("annotate")
    combos = win.ribbon.context_bar.findChildren(QComboBox)
    stamp_cb, width_cb = combos[0], combos[1]
    stamp_cb.setCurrentText("APPROVED")
    stp = tab.engine.stamps[0][0]
    assert pw0.selected_item is stp

    monkeypatch.setattr(QColorDialog, "getColor", lambda *a, **kw: QColor("#059669"))
    win.ribbon._color_btn.click()
    assert stp.color_hex == "#059669"
    assert win.ribbon.selection_bar.btn_color.text() == "#059669"
    assert win._ink_color == "#ef4444"
    win.undo()
    assert stp.color_hex == "#dc2626"

    # Selecting a Shape and picking Draw Color & Width updates the selected Shape directly
    sh = ShapeItem(page_idx=0, shape_type="rect", rect=(60.0, 220.0, 160.0, 280.0), color_hex="#ef4444", stroke_width=2.0)
    tab.engine.shapes[0] = [sh]
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(100 * pw0.zoom), int(220 * pw0.zoom)))
    assert pw0.selected_item is sh

    monkeypatch.setattr(QColorDialog, "getColor", lambda *a, **kw: QColor("#7c3aed"))
    win.ribbon._color_btn.click()
    assert sh.color_hex == "#7c3aed"
    width_cb.setCurrentIndex(width_cb.findText("8 pt"))
    assert sh.stroke_width == 8.0
    assert win.ribbon.selection_bar.stroke_spin.value() == 8
    win.undo()
    assert sh.stroke_width == 2.0
    win.undo()
    assert sh.color_hex == "#ef4444"


def test_canvas_rotation_handle_rotates_stamp_syncs_bar_and_undoes(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    pw0 = tab.page_widgets[0]

    win.set_mode("annotate")
    win.ribbon.context_bar.findChild(QComboBox).setCurrentText("CONFIDENTIAL")
    stp = tab.engine.stamps[0][0]
    assert pw0.selected_item is stp
    orig_rot = stp.rotation

    hx, hy = pw0._rotation_handle_pdf_pos(stp)
    assert pw0._hit_overlay_item(hx, hy) == (stp, "rotate")

    # Drag top-center handle around center toward the right (~+90 deg CW delta)
    cx = (stp.rect[0] + stp.rect[2]) / 2.0
    cy = (stp.rect[1] + stp.rect[3]) / 2.0
    p_handle = QPoint(int(round(hx * pw0.zoom)), int(round(hy * pw0.zoom)))
    p_right = QPoint(int(round((cx + 60.0) * pw0.zoom)), int(round(cy * pw0.zoom)))
    QTest.mousePress(pw0, Qt.LeftButton, Qt.NoModifier, p_handle)
    QTest.mouseMove(pw0, p_right)
    QTest.mouseRelease(pw0, Qt.LeftButton, Qt.NoModifier, p_right)

    assert abs(stp.rotation - 82.0) < 4.0
    assert abs(win.ribbon.selection_bar.angle_spin.value() - round(stp.rotation)) <= 1

    # Shift-drag snaps to 15-degree increments
    from PySide6.QtGui import QMouseEvent

    hx2, hy2 = pw0._rotation_handle_pdf_pos(stp)
    p_handle2 = QPoint(int(round(hx2 * pw0.zoom)), int(round(hy2 * pw0.zoom)))
    p_bottom = QPoint(int(round(cx * pw0.zoom)), int(round((cy + 60.0) * pw0.zoom)))
    QTest.mousePress(pw0, Qt.LeftButton, Qt.ShiftModifier, p_handle2)
    ev_move = QMouseEvent(
        QEvent.MouseMove,
        QPointF(p_bottom),
        pw0.mapToGlobal(p_bottom),
        Qt.NoButton,
        Qt.LeftButton,
        Qt.ShiftModifier,
    )
    QApplication.sendEvent(pw0, ev_move)
    QTest.mouseRelease(pw0, Qt.LeftButton, Qt.ShiftModifier, p_bottom)
    assert abs(stp.rotation % 15.0) < 1e-4

    # Locked stamp disables rotation handle hit-testing and Z-order controls
    win.ribbon.selection_bar.btn_lock.click()
    assert pw0._hit_overlay_item(hx2, hy2)[1] != "rotate"
    assert not win.ribbon.selection_bar.order_wrap.isEnabled()
    win._on_selection_z_order("back")
    win.ribbon.selection_bar.btn_lock.click()
    assert win.ribbon.selection_bar.order_wrap.isEnabled()

    # Undo reverts lock toggles and both rotation drags back to original angle
    win.undo()
    win.undo()
    win.undo()
    assert abs(stp.rotation - 82.0) < 4.0
    win.undo()
    assert stp.rotation == orig_rot
    assert win.ribbon.selection_bar.angle_spin.value() == round(orig_rot)
    win.redo()
    assert abs(stp.rotation - 82.0) < 4.0


def test_bold_heading_format_sync_mixed_zoom_and_find_replace_mode_switch(qtbot):
    from app.core.models import TextBlock
    from app.ui.text_editor import InPlaceTextEditor

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.open_pdf_path(str(SQL_PDF))
    assert tab is not None
    pw0 = tab.page_widgets[0]

    # 1. Opening a bold heading immediately reflects bold=True on FloatingFormatBar and types bold at pos 0
    win.set_mode("edit")
    heading = next(b for b in tab.engine.extract_text_blocks(0) if "Physical Implementation:" in b.plain_text)
    ed = pw0.open_editor_for_block(heading)
    assert win.floating_bar.btn_bold.isChecked() is True
    assert ed.current_format_state()["bold"] is True
    QTest.keyClicks(ed, "Key ")
    assert "font-weight:700" in ed.export_unscaled_html()
    assert "NEW" not in ed.toPlainText()
    assert "Key Physical Implementation:" in ed.toPlainText()
    # Revert without keeping changes
    QTest.keyClick(ed, Qt.Key_Escape)
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert tab.dirty is False

    # 2. Mixed font sizes survive zoom changes cleanly without losing per-span sizing or dirtying document
    mixed_blk = TextBlock(
        block_id="mix1",
        page_idx=0,
        rect=(50.0, 50.0, 320.0, 100.0),
        plain_text="Small Big",
        html='<div style="font-family:Calibri;font-size:12pt;color:#000000;"><p>Small <span style="font-size:20pt;">Big</span></p></div>',
        font_family="Calibri",
        font_size=12.0,
        is_bold=False,
        is_italic=False,
        color_hex="#000000",
    )
    ed_mix = InPlaceTextEditor(mixed_blk, zoom=1.0)
    qtbot.addWidget(ed_mix)
    ed_mix.sync_zoom(2.0)
    assert ed_mix.document().isModified() is False
    unscaled = ed_mix.export_unscaled_html()
    assert "font-size:12.0pt" in unscaled
    assert "font-size:20.0pt" in unscaled

    # 3. Find & Replace Enter key, flag-change re-search, and search-highlight sync on Undo
    doc = pymupdf.open()
    p = doc.new_page(width=500, height=400)
    p.insert_text((40, 60), "catalog cat catch", fontsize=12)
    tab_fr = win.open_pdf_bytes(doc.tobytes(), "fr_flags.pdf")
    doc.close()

    fr = win.open_find_replace_dialog()
    assert fr is not None
    fr.find_input.setText("cat")
    fr.chk_word.setChecked(True)
    QTest.keyClick(fr.find_input, Qt.Key_Return)
    assert len(tab_fr.search_hits) == 1
    assert fr.lbl_status.text() == "Match 1 of 1"

    # Unchecking Whole words with the same query re-runs search cleanly instead of reusing stale whole-word hits
    fr.chk_word.setChecked(False)
    fr.btn_find.click()
    assert len(tab_fr.search_hits) == 3
    assert fr.lbl_status.text() == "Match 1 of 3"

    # Replace All updates search highlights, and Undo restores original search hits
    fr.replace_input.setText("dog")
    fr.btn_replace_all.click()
    assert len(tab_fr.search_hits) == 0
    win.undo()
    assert len(tab_fr.search_hits) == 3
    fr.close()


def test_draw_style_sync_rotation_normalization_eraser_and_paint_order(qtbot):
    from app.core.models import InkStroke, ShapeItem, StampItem, WhiteoutBox
    from app.ui.dialogs import StampPropertiesDialog

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    pw0 = tab.page_widgets[0]

    # 1. Draw Color/Width indicators sync with selected Shape and restore active tool on deselect
    win.set_mode("annotate")
    combos = win.ribbon.context_bar.findChildren(QComboBox)
    width_cb = combos[1]
    assert width_cb.currentText() == "3 pt"

    sh = ShapeItem(
        page_idx=0,
        shape_type="rect",
        rect=(80.0, 260.0, 220.0, 360.0),
        color_hex="#2563eb",
        stroke_width=8.0,
    )
    tab.engine.shapes[0] = [sh]
    win.ribbon._mode_tool_buttons["select"].click()
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(120 * pw0.zoom), int(260 * pw0.zoom)))
    assert pw0.selected_item is sh
    assert width_cb.currentText() == "8 pt"
    assert win.ribbon._color_btn.icon().pixmap(12, 12).toImage().pixelColor(6, 6).name().lower() == "#2563eb"

    # Changing width back to 3 pt works because combo synced to 8 pt first
    width_cb.setCurrentIndex(width_cb.findText("3 pt"))
    assert sh.stroke_width == 3.0
    # Deselect restores active tool's color
    win.ribbon.selection_bar.btn_close.click()
    assert pw0.selected_item is None
    assert win.ribbon._color_btn.icon().pixmap(12, 12).toImage().pixelColor(6, 6).name().lower() == "#ef4444"

    # 2. Eraser hits mid-segment of 2-point ink stroke and ignores hollow interior of rect
    st = InkStroke(page_idx=0, points=[(100.0, 400.0), (260.0, 400.0)], color_hex="#000000", stroke_width=3.0)
    tab.engine.ink_strokes[0] = [st]
    win.ribbon._mode_tool_buttons["eraser"].click()
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(180 * pw0.zoom), int(400 * pw0.zoom)))
    assert tab.engine.ink_strokes[0] == []
    # Clicking hollow interior of rect must NOT delete it; clicking its border DOES delete it
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(150 * pw0.zoom), int(310 * pw0.zoom)))
    assert len(tab.engine.shapes[0]) == 1
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(80 * pw0.zoom), int(310 * pw0.zoom)))
    assert tab.engine.shapes[0] == []

    # 3. Paint-order hit testing prefers Stamp over underlying WhiteoutBox
    wb = WhiteoutBox(page_idx=0, rect=(100.0, 120.0, 260.0, 190.0))
    stp = StampItem(page_idx=0, kind="stamp", rect=(110.0, 130.0, 250.0, 180.0), text="OVER", rotation=172.0)
    tab.engine.whiteouts[0] = [wb]
    tab.engine.stamps[0] = [stp]
    hit, _mode = pw0._hit_overlay_item(180.0, 155.0)
    assert hit is stp

    # 4. Context menu 90° rotation normalizes >180 into (-180, 180] and respects lock state
    menu = pw0.build_context_menu(QPointF(180.0 * pw0.zoom, 155.0 * pw0.zoom))
    next(a for a in menu.actions() if a.text() == "Rotate Overlay 90° CW").trigger()
    assert stp.rotation == -98.0
    dlg_props = StampPropertiesDialog(angle=int(round(stp.rotation)))
    qtbot.addWidget(dlg_props)
    assert dlg_props.angle.value() == -98

    win.ribbon.selection_bar.btn_lock.click()
    menu_locked = pw0.build_context_menu(QPointF(180.0 * pw0.zoom, 155.0 * pw0.zoom))
    assert not next(a for a in menu_locked.actions() if a.text() == "Rotate Overlay 90° CW").isEnabled()
    win.ribbon.selection_bar.btn_lock.click()

    # 5. Delete key deletes selected item even when focus is on SelectionBar button
    win.ribbon.selection_bar.btn_front.setFocus()
    QTest.keyClick(win.ribbon.selection_bar.btn_front, Qt.Key_Delete)
    assert tab.engine.stamps[0] == []


def test_signature_pad_dot_crop_fit_zoom_tab_switch_and_sidebar_cleared_edit(qtbot):
    from PySide6.QtGui import QImage
    from app.core.models import InkStroke, TextEditOp
    from app.ui.dialogs import SignatureDialog

    # 1. Drawn signature with single-click dot + stroke crops tightly around ink
    sig = SignatureDialog()
    qtbot.addWidget(sig)
    sig.pad._strokes = [
        [QPoint(100, 70), QPoint(140, 85)],
        [QPoint(155, 65)],
    ]
    png = sig.pad.to_png_bytes()
    assert png is not None
    qimg = QImage.fromData(png, "PNG")
    assert 60 <= qimg.width() <= 100
    assert 30 <= qimg.height() <= 60

    # 2. Fit-Width zoom updates automatically when switching back to a tab after resize
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1100, 800)
    win.show()
    tab0 = win.load_sample_pdf()
    tab1 = win.new_blank_pdf()
    assert tab0 is not None and tab1 is not None
    z0_before = tab0.zoom
    win.resize(1460, 800)
    qtbot.wait(20)
    win.tabs.setCurrentIndex(0)
    assert tab0.zoom > z0_before + 0.1

    # 3. Sidebar ink_group deletion clears selected_item & hides SelectionBar; cleared edit shows (cleared)
    pw0 = tab0.page_widgets[0]
    st = InkStroke(page_idx=0, points=[(80.0, 200.0), (160.0, 200.0)], color_hex="#ef4444")
    tab0.engine.ink_strokes[0] = [st]
    pw0.selected_item = st
    pw0.itemSelected.emit(pw0, st)
    assert win.ribbon.selection_bar.isVisible()
    win._on_sidebar_annot_delete(0, "ink_group", [st])
    assert pw0.selected_item is None
    assert not win.ribbon.selection_bar.isVisible()

    tab0.engine.in_place_edits[0] = {
        "b_clr": TextEditOp(
            edit_id="clr",
            page_idx=0,
            orig_rect=(40.0, 40.0, 200.0, 70.0),
            target_rect=(40.0, 40.0, 200.0, 70.0),
            original_text="Old",
            original_html="<p>Old</p>",
            new_text="",
            new_html="<p></p>",
            font_family="Calibri",
            font_size=12.0,
            color_hex="#000000",
            block_id="b_clr",
        )
    }
    win.sidebar.refresh_annotations()
    assert any("(cleared)" in win.sidebar.annot_list.item(i).text() for i in range(win.sidebar.annot_list.count()))


def test_draw_select_moves_resizes_ink_and_shapes_marquee_links_and_tab_sync(qtbot):
    from app.core.models import InkStroke, ShapeItem

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    # Tab 0 has a hyperlink on page 0; Tab 1 is a sample PDF
    doc = pymupdf.open()
    p0 = doc.new_page(width=500, height=600)
    p0.insert_text((40, 40), "Selectable target text", fontsize=12)
    p0.insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(40, 80, 180, 120), "page": 0})
    tab0 = win.open_pdf_bytes(doc.tobytes(), "link_draw.pdf")
    doc.close()
    tab1 = win.load_sample_pdf()
    assert tab0 is not None and tab1 is not None

    # Switch to Draw -> Select on Tab 1, then switch to Tab 0: Tab 0 must sync to Select!
    win.set_mode("annotate")
    win.ribbon._mode_tool_buttons["select"].click()
    assert tab1.page_widgets[0].active_tool == "select"
    win.tabs.setCurrentIndex(0)
    pw0 = tab0.page_widgets[0]
    assert pw0.active_tool == "select"

    # 1. Pen InkStroke drawn over blank area & link: Select moves & resizes with Undo/Redo
    st = InkStroke(
        page_idx=0,
        points=[(80.0, 90.0), (140.0, 90.0), (140.0, 130.0)],
        color_hex="#ef4444",
        stroke_width=3.0,
    )
    tab0.engine.ink_strokes[0] = [st]
    orig_pts = list(st.points)

    # Clicking ink stroke sitting over a link selects the ink stroke (does not jump link)
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(110 * pw0.zoom), int(90 * pw0.zoom)))
    assert pw0.selected_item is st

    # Drag ink stroke to move it
    p_start = QPoint(int(110 * pw0.zoom), int(90 * pw0.zoom))
    p_move = QPoint(int(150 * pw0.zoom), int(120 * pw0.zoom))
    QTest.mousePress(pw0, Qt.LeftButton, Qt.NoModifier, p_start)
    QTest.mouseMove(pw0, p_move)
    QTest.mouseRelease(pw0, Qt.LeftButton, Qt.NoModifier, p_move)
    moved_pts = list(st.points)
    assert moved_pts[0][0] > orig_pts[0][0] + 15.0
    assert moved_pts[0][1] > orig_pts[0][1] + 10.0

    # Resize ink stroke via bottom-right handle
    bounds = pw0._annotation_bounds(st)
    assert bounds is not None
    p_grip = QPoint(int(round(bounds[2] * pw0.zoom)), int(round(bounds[3] * pw0.zoom)))
    p_grow = QPoint(int(round((bounds[2] + 40.0) * pw0.zoom)), int(round((bounds[3] + 25.0) * pw0.zoom)))
    QTest.mousePress(pw0, Qt.LeftButton, Qt.NoModifier, p_grip)
    QTest.mouseMove(pw0, p_grow)
    QTest.mouseRelease(pw0, Qt.LeftButton, Qt.NoModifier, p_grow)
    assert max(p[0] for p in st.points) > max(p[0] for p in moved_pts) + 15.0
    assert max(p[1] for p in st.points) > max(p[1] for p in moved_pts) + 10.0

    win.undo()
    assert st.points == moved_pts
    win.undo()
    assert st.points == orig_pts
    win.redo()
    assert st.points == moved_pts

    # 2. Rect and Arrow ShapeItem resize via bottom-right / endpoint handles with Undo
    rect_sh = ShapeItem(page_idx=0, shape_type="rect", rect=(60.0, 220.0, 160.0, 280.0))
    arr_sh = ShapeItem(page_idx=0, shape_type="arrow", rect=(220.0, 240.0, 300.0, 240.0))
    tab0.engine.shapes[0] = [rect_sh, arr_sh]

    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(100 * pw0.zoom), int(220 * pw0.zoom)))
    assert pw0.selected_item is rect_sh
    r_grip = QPoint(int(round(160.0 * pw0.zoom)), int(round(280.0 * pw0.zoom)))
    r_grow = QPoint(int(round(210.0 * pw0.zoom)), int(round(320.0 * pw0.zoom)))
    QTest.mousePress(pw0, Qt.LeftButton, Qt.NoModifier, r_grip)
    QTest.mouseMove(pw0, r_grow)
    QTest.mouseRelease(pw0, Qt.LeftButton, Qt.NoModifier, r_grow)
    assert rect_sh.rect[2] > 190.0 and rect_sh.rect[3] > 300.0
    win.undo()
    assert rect_sh.rect == (60.0, 220.0, 160.0, 280.0)

    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(260 * pw0.zoom), int(240 * pw0.zoom)))
    assert pw0.selected_item is arr_sh
    a_end = QPoint(int(round(300.0 * pw0.zoom)), int(round(240.0 * pw0.zoom)))
    a_new = QPoint(int(round(340.0 * pw0.zoom)), int(round(290.0 * pw0.zoom)))
    QTest.mousePress(pw0, Qt.LeftButton, Qt.NoModifier, a_end)
    QTest.mouseMove(pw0, a_new)
    QTest.mouseRelease(pw0, Qt.LeftButton, Qt.NoModifier, a_new)
    assert arr_sh.rect[2] > 320.0 and arr_sh.rect[3] > 270.0
    win.undo()
    assert arr_sh.rect == (220.0, 240.0, 300.0, 240.0)

    # 3. Marquee drag over empty area encloses & selects annotation
    pw0.selected_item = None
    QTest.mousePress(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(45 * pw0.zoom), int(205 * pw0.zoom)))
    QTest.mouseMove(pw0, QPoint(int(175 * pw0.zoom), int(295 * pw0.zoom)))
    QTest.mouseRelease(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(175 * pw0.zoom), int(295 * pw0.zoom)))
    assert pw0.selected_item is rect_sh

    # 4. Selecting text in Draw -> Select then clicking Underline applies markup immediately
    QTest.mousePress(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(35 * pw0.zoom), int(25 * pw0.zoom)))
    QTest.mouseMove(pw0, QPoint(int(200 * pw0.zoom), int(55 * pw0.zoom)))
    QTest.mouseRelease(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(200 * pw0.zoom), int(55 * pw0.zoom)))
    assert pw0.get_selected_text().strip() != ""
    win.ribbon._mode_tool_buttons["underline"].click()
    assert len(tab0.engine.markups.get(0, [])) == 1
    assert tab0.engine.markups[0][0].markup_type == "underline"
    assert pw0.get_selected_quads() == []


def test_dialog_tabs_use_accent_and_dialogs_preserve_dark_mode_contrast(qtbot):
    from PySide6.QtWidgets import QDialogButtonBox
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import OrganizerDialog, SignatureDialog, WordFlowDialog

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    win.set_accent_theme("#2563eb", "#1d4ed8")
    accent_hex = "#2563eb"

    for is_dark in (False, True):
        if win.dark_theme != is_dark:
            win.toggle_theme()
        sig = SignatureDialog(win)
        qtbot.addWidget(sig)
        sig.show()
        qtbot.wait(15)

        tab_bar = sig.tabs.tabBar()
        sig.tabs.setCurrentIndex(1)
        qtbot.wait(10)
        tb_img = tab_bar.grab().toImage()
        r0 = tab_bar.tabRect(0)
        r1 = tab_bar.tabRect(1)
        # Selected tab (index 1) must use active accent color while unselected tab (index 0) must not
        assert tb_img.pixelColor(r1.topLeft() + QPoint(4, 4)).name().lower() == accent_hex
        assert tb_img.pixelColor(r0.topLeft() + QPoint(4, 4)).name().lower() != accent_hex

        # Dialog pane & type preview must maintain sharp contrast in both light and dark modes
        pane_img = sig.tabs.grab().toImage()
        preview_pt = sig.type_preview.mapTo(sig.tabs, sig.type_preview.rect().topLeft() + QPoint(8, 8))
        preview_bg = pane_img.pixelColor(preview_pt)
        assert (preview_bg.red(), preview_bg.green(), preview_bg.blue()) == (255, 255, 255)

        ok_btn = sig.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok)
        assert ok_btn.grab().toImage().pixelColor(4, 4).name().lower() == accent_hex
        sig.close()

    # Dark mode: Organizer thumbnails render on solid white paper & Word-Flow editor has legible dark-on-white paper
    assert win.dark_theme is True
    sample = create_sample_pdf_bytes()
    org = OrganizerDialog(sample, win)
    qtbot.addWidget(org)
    org.show()
    pm0 = org.grid.item(0).icon().pixmap(130, 170).toImage()
    corner = pm0.pixelColor(4, pm0.height() - 4)
    assert (corner.red(), corner.green(), corner.blue()) == (255, 255, 255)
    org.close()

    wf = WordFlowDialog("<p>Dark Mode Contrast Check</p>", win)
    qtbot.addWidget(wf)
    wf.show()
    qtbot.wait(10)
    vp_bg = wf.editor.viewport().grab().toImage().pixelColor(wf.editor.viewport().width() - 6, 6)
    assert (vp_bg.red(), vp_bg.green(), vp_bg.blue()) == (255, 255, 255)
    wf.close()


def test_plaintextedit_follows_app_theme_regardless_of_os_color_scheme(qtbot):
    from PySide6.QtWidgets import QInputDialog, QPlainTextEdit

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    hints = QApplication.styleHints()
    try:
        hints.setColorScheme(Qt.ColorScheme.Dark)
        win.dark_theme = False
        win._apply_theme()

        dlg = QInputDialog(win)
        dlg.setOption(QInputDialog.UsePlainTextEditForTextInput, True)
        dlg.setTextValue("Visible Light Text")
        dlg.show()
        qtbot.wait(10)
        pte = dlg.findChild(QPlainTextEdit)
        assert pte is not None
        bg_light = pte.viewport().grab().toImage().pixelColor(pte.viewport().width() - 6, pte.viewport().height() - 6)
        assert (bg_light.red(), bg_light.green(), bg_light.blue()) == (255, 255, 255)
        dlg.close()

        hints.setColorScheme(Qt.ColorScheme.Light)
        win.dark_theme = True
        win._apply_theme()
        dlg2 = QInputDialog(win)
        dlg2.setOption(QInputDialog.UsePlainTextEditForTextInput, True)
        dlg2.setTextValue("Visible Dark Text")
        dlg2.show()
        qtbot.wait(10)
        pte2 = dlg2.findChild(QPlainTextEdit)
        assert pte2 is not None
        bg_dark = pte2.viewport().grab().toImage().pixelColor(pte2.viewport().width() - 6, pte2.viewport().height() - 6)
        assert bg_dark.red() < 60 and bg_dark.green() < 60 and bg_dark.blue() < 60
        dlg2.close()
    finally:
        hints.unsetColorScheme()


def test_sticky_note_rich_text_dialog_theme_and_lock_controls(qtbot, monkeypatch):
    from PySide6.QtWidgets import QDialog
    from app.core.models import StickyNote
    from app.ui.dialogs import StickyNoteDialog

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    pw0 = tab.page_widgets[0]

    # 1. StickyNoteDialog editor follows Light and Dark app themes cleanly
    for is_dark in (False, True):
        if win.dark_theme != is_dark:
            win.toggle_theme()
        dlg = StickyNoteDialog(win, text="Readable Note")
        qtbot.addWidget(dlg)
        dlg.show()
        qtbot.wait(10)
        bg = dlg.editor.viewport().grab().toImage().pixelColor(dlg.editor.viewport().width() - 6, 6)
        if is_dark:
            assert bg.red() < 70 and bg.green() < 70 and bg.blue() < 70
        else:
            assert (bg.red(), bg.green(), bg.blue()) == (255, 255, 255)
        dlg.close()

    # 2. Placing Note via Draw -> Note opens StickyNoteDialog and applies rich-text + author + color
    win.set_mode("annotate")
    win.ribbon._mode_tool_buttons["note"].click()

    def _mock_add_note(self_dlg):
        self_dlg.author_input.setText("Reviewer A")
        self_dlg.color_hex = "#38bdf8"
        self_dlg.editor.setPlainText("Important bullet")
        self_dlg.editor.selectAll()
        self_dlg.fmt_bar.btn_bold.click()
        self_dlg.fmt_bar.btn_list.click()
        return QDialog.Accepted

    monkeypatch.setattr(StickyNoteDialog, "exec", _mock_add_note)
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(120 * pw0.zoom), int(180 * pw0.zoom)))
    assert len(tab.engine.sticky_notes.get(0, [])) == 1
    nt = tab.engine.sticky_notes[0][0]
    assert nt.text == "Important bullet"
    assert nt.author == "Reviewer A"
    assert nt.color_hex == "#38bdf8"
    assert "font-weight:700" in nt.html and "<ul" in nt.html
    assert pw0.selected_item is nt
    assert win.ribbon.selection_bar.isVisible()
    assert win.ribbon.selection_bar.btn_lock.isVisible()
    assert win.ribbon.selection_bar.btn_props.isVisible()

    # 3. Locking StickyNote disables editing/drag/delete/eraser and sets PDF_ANNOT_IS_LOCKED on export
    win.ribbon.selection_bar.btn_lock.click()
    assert nt.locked is True
    assert not win.ribbon.selection_bar.btn_text.isEnabled()
    assert not win.ribbon.selection_bar.btn_props.isEnabled()
    assert not win.ribbon.selection_bar.btn_delete.isEnabled()

    orig_pos = nt.pos
    p_nt = QPoint(int(nt.x * pw0.zoom), int(nt.y * pw0.zoom))
    QTest.mousePress(pw0, Qt.LeftButton, Qt.NoModifier, p_nt)
    QTest.mouseMove(pw0, QPoint(int((nt.x + 50) * pw0.zoom), int((nt.y + 40) * pw0.zoom)))
    QTest.mouseRelease(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int((nt.x + 50) * pw0.zoom), int((nt.y + 40) * pw0.zoom)))
    assert nt.pos == orig_pos

    menu_locked = pw0.build_context_menu(QPointF(p_nt))
    assert not next(a for a in menu_locked.actions() if a.text() == "Edit Sticky Note...").isEnabled()
    assert not next(a for a in menu_locked.actions() if a.text() == "Note Color...").isEnabled()
    assert not next(a for a in menu_locked.actions() if a.text() == "Delete Sticky Note").isEnabled()
    assert next(a for a in menu_locked.actions() if a.text() == "Lock Position").isChecked()

    win.ribbon._mode_tool_buttons["eraser"].click()
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, p_nt)
    assert len(tab.engine.sticky_notes[0]) == 1

    out_doc = pymupdf.open(stream=tab.engine.build_final_pdf_bytes(), filetype="pdf")
    page0 = out_doc[0]
    exported_annots = list(page0.annots())
    assert len(exported_annots) == 1
    assert bool(exported_annots[0].flags & pymupdf.PDF_ANNOT_IS_LOCKED)
    out_doc.close()

    # Unlock via SelectionBar, edit via Props..., and undo cleanly
    win.ribbon._mode_tool_buttons["select"].click()
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, p_nt)
    win.ribbon.selection_bar.btn_lock.click()
    assert nt.locked is False

    def _mock_props_edit(self_dlg):
        self_dlg.editor.setPlainText("Edited via Props")
        return QDialog.Accepted

    monkeypatch.setattr(StickyNoteDialog, "exec", _mock_props_edit)
    win.ribbon.selection_bar.btn_props.click()
    assert nt.text == "Edited via Props"
    win.undo()
    assert nt.text == "Important bullet"


def test_gui_canvas_parented_dialogs_follow_theme_not_black(qtbot):
    from app.ui.dialogs import StampPropertiesDialog, StickyNoteDialog, WatermarkDialog

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.open_pdf_path(str(SQL_PDF))
    assert tab is not None
    assert tab.pages_container.objectName() == "PagesContainer"
    pw0 = tab.page_widgets[0]
    qtbot.wait(10)

    def _px(w, x=2, y=2):
        c = w.grab().toImage().pixelColor(x, y)
        return (c.red(), c.green(), c.blue()), c.name().lower()

    results: dict[bool, tuple] = {}
    hints = QApplication.styleHints()
    try:
        hints.setColorScheme(Qt.ColorScheme.Dark)
        for is_dark in (False, True):
            if win.dark_theme != is_dark:
                win.toggle_theme()
            qtbot.wait(15)
            for cls in (StampPropertiesDialog, WatermarkDialog, StickyNoteDialog):
                dlg = cls(pw0)
                qtbot.addWidget(dlg)
                dlg.show()
                qtbot.wait(15)
                bg_rgb, bg_hex = _px(dlg, 2, 2)
                assert bg_hex != "#000000", f"{cls.__name__} rendered black background (dark={is_dark})"
                ok_btn = dlg.findChild(QPushButton, "PrimaryBtn")
                assert ok_btn is not None
                _, ok_hex = _px(ok_btn, 8, 8)
                assert ok_hex == win.accent_color.lower()
                if cls is StampPropertiesDialog:
                    in_rgb, in_hex = _px(dlg.txt, 4, 4)
                    assert in_hex != "#000000"
                    results[is_dark] = (bg_rgb, in_rgb)
                dlg.close()
    finally:
        hints.unsetColorScheme()

    assert results[False][0][0] > 220 and results[False][1][0] > 240
    assert 15 < results[True][0][0] < 60 and 10 < results[True][1][0] < 50


def test_gui_doc_snapshot_undo_refreshes_active_and_other_pages(qtbot, tmp_path):
    from app.core.document_ops import apply_bates_numbering

    doc = pymupdf.open()
    for _ in range(3):
        doc.new_page(width=595, height=842)
    pdf_path = tmp_path / "snap_undo.pdf"
    pdf_path.write_bytes(doc.tobytes())
    doc.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.open_pdf_path(str(pdf_path))
    assert tab is not None
    pw0 = tab.page_widgets[0]
    pw1 = tab.page_widgets[1]
    pw1.refresh_render()
    qtbot.wait(15)

    def _has_bottom_bates_ink(pw) -> bool:
        img = pw.grab().toImage()
        w, h = img.width(), img.height()
        y_start = max(0, h - int(55 * tab.zoom))
        y_end = max(0, h - int(8 * tab.zoom))
        x_start = int(w * 0.25)
        x_end = int(w * 0.75)
        return any(
            img.pixelColor(x, y).red() < 160
            for y in range(y_start, y_end)
            for x in range(x_start, x_end)
        )

    assert not _has_bottom_bates_ink(pw0)
    assert not _has_bottom_bates_ink(pw1)

    bates_bytes = apply_bates_numbering(
        tab.engine.build_final_pdf_bytes(),
        fmt="Page {page} of {total}",
        position="bottom-center",
        start_number=1,
        prefix="SNAP-",
    )
    win._replace_tab_document(tab, bates_bytes)
    qtbot.wait(15)
    assert not pw0.needs_render()
    assert _has_bottom_bates_ink(pw0)
    pw1.refresh_render()
    assert _has_bottom_bates_ink(pw1)

    # Undo snapshot: active page 0 MUST re-render automatically (no stale Bates pixels!)
    win.undo()
    qtbot.wait(20)
    assert not pw0.needs_render()
    assert not _has_bottom_bates_ink(pw0)
    pw1.refresh_render()
    assert not _has_bottom_bates_ink(pw1)

    # Redo snapshot: active page 0 and other pages restore the rendered snapshot
    win.redo()
    qtbot.wait(20)
    assert not pw0.needs_render()
    assert _has_bottom_bates_ink(pw0)
    pw1.refresh_render()
    assert _has_bottom_bates_ink(pw1)


def test_gui_bates_modify_no_overlap_remove_and_undo(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QDialog
    from app.core.document_ops import extract_clean_text
    from app.ui.dialogs import BatesDialog

    doc = pymupdf.open()
    for i in range(3):
        p = doc.new_page(width=595, height=842)
        p.insert_text((72, 220), f"Body paragraph page {i + 1}", fontsize=14)
    pdf_path = tmp_path / "bates_edit.pdf"
    pdf_path.write_bytes(doc.tobytes())
    doc.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.open_pdf_path(str(pdf_path))
    assert tab is not None
    pw0 = tab.page_widgets[0]
    pw1 = tab.page_widgets[1]
    pw1.refresh_render()
    qtbot.wait(15)

    def _has_band_ink(pw, band: str) -> bool:
        img = pw.grab().toImage()
        w, h = img.width(), img.height()
        if band == "bottom-center":
            ys = range(max(0, h - int(55 * tab.zoom)), max(0, h - int(8 * tab.zoom)))
            xs = range(int(w * 0.25), int(w * 0.75))
        else:
            ys = range(int(10 * tab.zoom), int(50 * tab.zoom))
            xs = range(int(w * 0.55), max(0, w - int(15 * tab.zoom)))
        return any(img.pixelColor(x, y).red() < 160 for y in ys for x in xs)

    # 1. Apply Bates for the first time
    def _mock_first(self_dlg):
        assert self_dlg.btn_remove is None
        self_dlg.prefix.setText("CONF-")
        self_dlg.start.setValue(10)
        self_dlg.pos.setCurrentText("bottom-center")
        return QDialog.Accepted

    monkeypatch.setattr(BatesDialog, "exec", _mock_first)
    win._on_tool_action("open_bates", {})
    qtbot.wait(15)
    assert tab.engine.bates_config is not None
    assert _has_band_ink(pw0, "bottom-center")
    pw1.refresh_render()
    assert _has_band_ink(pw1, "bottom-center")
    out1 = extract_clean_text(tab.engine.build_final_pdf_bytes())
    assert "CONF- Page 10 of 12" in out1 and "CONF- Page 11 of 12" in out1
    # Bates label stays excluded from editable body text blocks
    assert all("CONF-" not in blk.plain_text for blk in tab.engine.extract_text_blocks(0))

    # 2. Re-open Bates: verify values are prefilled and modifying replaces without overlap
    def _mock_modify(self_dlg):
        assert self_dlg.btn_remove is not None
        assert self_dlg.prefix.text() == "CONF-"
        assert self_dlg.start.value() == 10
        assert self_dlg.pos.currentText() == "bottom-center"
        self_dlg.prefix.setText("FINAL-")
        self_dlg.start.setValue(1)
        self_dlg.fmt.setCurrentText("Page {page}")
        self_dlg.pos.setCurrentText("top-right")
        return QDialog.Accepted

    monkeypatch.setattr(BatesDialog, "exec", _mock_modify)
    win._on_tool_action("open_bates", {})
    qtbot.wait(15)
    assert not _has_band_ink(pw0, "bottom-center")
    assert _has_band_ink(pw0, "top-right")
    pw1.refresh_render()
    assert not _has_band_ink(pw1, "bottom-center")
    assert _has_band_ink(pw1, "top-right")
    out2 = extract_clean_text(tab.engine.build_final_pdf_bytes())
    assert "FINAL- Page 1" in out2 and "CONF-" not in out2

    # 3. Undo & Redo update both active page 0 and other pages
    win.undo()
    qtbot.wait(15)
    assert _has_band_ink(pw0, "bottom-center") and not _has_band_ink(pw0, "top-right")
    pw1.refresh_render()
    assert _has_band_ink(pw1, "bottom-center") and not _has_band_ink(pw1, "top-right")

    win.redo()
    qtbot.wait(15)
    assert not _has_band_ink(pw0, "bottom-center") and _has_band_ink(pw0, "top-right")

    # 4. Save -> Bates config remains modifiable without overlapping on saved file!
    assert win.save_current_pdf() is True
    assert tab.engine.bates_config is not None and tab.engine.bates_config["prefix"] == "FINAL-"

    # 5. Re-open Bates and click Remove Bates -> clears all pages and supports Undo
    def _mock_remove(self_dlg):
        assert self_dlg.btn_remove is not None
        assert self_dlg.prefix.text() == "FINAL-"
        self_dlg.btn_remove.click()
        return self_dlg.result()

    monkeypatch.setattr(BatesDialog, "exec", _mock_remove)
    win._on_tool_action("open_bates", {})
    qtbot.wait(15)
    assert tab.engine.bates_config is None
    assert not _has_band_ink(pw0, "top-right")
    pw1.refresh_render()
    assert not _has_band_ink(pw1, "top-right")
    out_cleared = extract_clean_text(tab.engine.build_final_pdf_bytes())
    assert "FINAL-" not in out_cleared and "Body paragraph page 1" in out_cleared

    win.undo()
    qtbot.wait(15)
    assert _has_band_ink(pw0, "top-right")


def test_gui_expanded_fonts_in_editor_and_font_roundtrip(qtbot, tmp_path):
    from app.core.fonts import get_font_resources_for_html

    src_html = '<div style="font-family:\'Franklin Gothic Medium\',sans-serif;font-size:14pt;"><p>Edit Franklin body</p></div>'
    css, arch = get_font_resources_for_html(src_html)
    doc = pymupdf.open()
    pg = doc.new_page(width=595, height=842)
    pg.insert_htmlbox((72, 120, 460, 220), src_html, css=css, archive=arch)
    pdf_path = tmp_path / "franklin_ui.pdf"
    pdf_path.write_bytes(doc.tobytes())
    doc.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.open_pdf_path(str(pdf_path))
    assert tab is not None
    assert win.floating_bar.font_combo.count() > 30
    assert win.floating_bar.font_combo.findText("Franklin Gothic Medium", Qt.MatchFixedString) >= 0

    win.set_mode("edit")
    pw0 = tab.page_widgets[0]
    blk = tab.engine.extract_text_blocks(0)[0]
    assert blk.font_family == "Franklin Gothic Medium"
    cx = int((blk.rect[0] + 15) * tab.zoom)
    cy = int(((blk.rect[1] + blk.rect[3]) / 2.0) * tab.zoom)
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(cx, cy))
    qtbot.wait(15)
    assert pw0.active_editor is not None
    assert win.floating_bar.font_combo.currentText() == "Franklin Gothic Medium"

    pw0.active_editor.selectAll()
    pw0.active_editor.insertPlainText("Updated Franklin text")
    pw0.commit_active_editor()
    qtbot.wait(15)

    out_doc = pymupdf.open(stream=tab.engine.build_final_pdf_bytes(), filetype="pdf")
    spans = [
        sp
        for b in out_doc[0].get_text("dict")["blocks"]
        if b["type"] == 0
        for ln in b["lines"]
        for sp in ln["spans"]
    ]
    assert any("Updated" in sp["text"] and "franklin" in sp["font"].lower() for sp in spans)
    out_doc.close()


def test_add_text_click_outside_returns_to_edit_and_reediting(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1100, 740)
    win.show()

    tab = win.load_sample_pdf()
    assert tab is not None
    pw0 = tab.page_widgets[0]
    pw1 = tab.page_widgets[1]

    # 1. Start Add Text, type text, then click by mistake anywhere else on the page -> commits & returns to Edit Text
    win.set_mode("edit")
    win._set_active_tool("add_text")
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(100 * pw0.zoom), int(480 * pw0.zoom)))
    QApplication.processEvents()
    assert pw0.active_editor is not None
    fb = win.floating_bar
    assert fb.isVisible()

    pw0.active_editor.selectAll()
    QTest.keyClicks(pw0.active_editor, "Typo Tex")
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(300 * pw0.zoom), int(360 * pw0.zoom)))
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert pw0.active_editor is None
    assert pw0.active_tool == "edit_text"
    assert win.tool_state["tool"] == "edit_text"
    assert win.ribbon._mode_tool_buttons["edit_text"].isChecked()
    assert not win.ribbon._mode_tool_buttons["add_text"].isChecked()
    assert len(tab.engine.in_place_edits.get(0, {})) == 1

    # 2. Clicking directly on the newly added text re-opens it for editing immediately
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(110 * pw0.zoom), int(488 * pw0.zoom)))
    assert pw0.active_editor is not None
    assert "Typo Tex" in pw0.active_editor.toPlainText()
    pw0.active_editor.selectAll()
    QTest.keyClicks(pw0.active_editor, "Corrected Text")
    fb.btn_done.click()
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert pw0.active_editor is None

    saved = pymupdf.open(stream=tab.engine.build_final_pdf_bytes(), filetype="pdf")
    p0_txt = saved[0].get_text("text")
    assert "Corrected Text" in p0_txt
    assert "Typo Tex" not in p0_txt
    saved.close()

    # 3. Unmodified Add Text click outside leaves no placeholder & returns to Edit Text
    win._set_active_tool("add_text")
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(100 * pw0.zoom), int(530 * pw0.zoom)))
    assert pw0.active_editor is not None
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(320 * pw0.zoom), int(360 * pw0.zoom)))
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert pw0.active_editor is None
    assert pw0.active_tool == "edit_text"
    assert len(tab.engine.in_place_edits.get(0, {})) == 1

    # 4. Cross-page click while in Add Text commits Page 1 without opening a box on Page 2
    win._set_active_tool("add_text")
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(100 * pw0.zoom), int(560 * pw0.zoom)))
    assert pw0.active_editor is not None
    pw0.active_editor.selectAll()
    QTest.keyClicks(pw0.active_editor, "Cross Page Note")
    QTest.mouseClick(pw1, Qt.LeftButton, Qt.NoModifier, QPoint(int(150 * pw1.zoom), int(150 * pw1.zoom)))
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert pw0.active_editor is None
    assert pw1.active_editor is None
    assert pw0.active_tool == "edit_text"
    assert pw1.active_tool == "edit_text"
    assert len(tab.engine.in_place_edits.get(0, {})) == 2

    # 5. Right-click context menu offers Edit Text on newly added text even in View mode
    win.set_mode("view")
    menu = pw0.build_context_menu(QPointF(110 * pw0.zoom, 488 * pw0.zoom))
    act_edit = next((a for a in menu.actions() if a.text() == "Edit Text"), None)
    assert act_edit is not None
    act_edit.trigger()
    assert pw0.active_editor is not None
    assert "Corrected Text" in pw0.active_editor.toPlainText()
    pw0.cancel_active_editor()


def test_compact_floating_format_bar_sizing_positioning_and_dark_contrast(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(900, 620)
    win.show()

    tab = win.load_sample_pdf()
    assert tab is not None
    pw0 = tab.page_widgets[0]
    fb = win.floating_bar

    # 1. In Add Text mode, FloatingFormatBar is compact, hides Reflow, and clamps inside viewport
    win.set_mode("edit")
    win._set_active_tool("add_text")
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, QPoint(int(100 * pw0.zoom), int(60 * pw0.zoom)))
    QApplication.processEvents()
    assert pw0.active_editor is not None
    assert fb.isVisible()
    assert fb.width() <= 520
    assert fb.height() <= 44
    assert fb.font_combo.maxVisibleItems() <= 10
    assert not fb.chk_reflow.isVisible()
    assert fb.geometry().top() >= win.ribbon.geometry().bottom()
    assert fb.geometry().bottom() <= win.center_host.geometry().bottom()
    assert fb.geometry().right() <= win.center_host.geometry().right()
    pw0.cancel_active_editor()

    # 2. In Edit Text mode on an existing block (including dark theme), Reflow is visible and readable
    win.toggle_theme()
    blk0 = tab.engine.extract_text_blocks(0)[0]
    QTest.mouseClick(
        pw0,
        Qt.LeftButton,
        Qt.NoModifier,
        QPoint(
            int(((blk0.rect[0] + blk0.rect[2]) / 2.0) * pw0.zoom),
            int(((blk0.rect[1] + blk0.rect[3]) / 2.0) * pw0.zoom),
        ),
    )
    QApplication.processEvents()
    assert fb.isVisible()
    assert fb.chk_reflow.isVisible()
    assert fb.width() <= 580
    chk_img = fb.chk_reflow.grab().toImage()
    dark_px = sum(
        1 for x in range(chk_img.width()) for y in range(chk_img.height()) if chk_img.pixelColor(x, y).lightness() < 120
    )
    assert dark_px > 10
    pw0.cancel_active_editor()


def test_eraser_tool_sets_custom_eraser_cursor(qtbot):
    from app.core.models import StickyNote

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    tab = win.load_sample_pdf()
    assert tab is not None
    pw0 = tab.page_widgets[0]
    pw1 = tab.page_widgets[1]

    tab.engine.sticky_notes[0] = [StickyNote(page_idx=0, x=200.0, y=200.0, text="Hover check")]

    win.set_mode("annotate")
    assert pw0.cursor().shape() == Qt.CrossCursor

    win.ribbon._mode_tool_buttons["eraser"].click()
    assert pw0.active_tool == "eraser"
    assert pw0.cursor().shape() == Qt.BitmapCursor
    assert pw1.cursor().shape() == Qt.BitmapCursor
    assert not pw0.cursor().pixmap().isNull()

    # Moving across the canvas (including over a sticky note) keeps the eraser cursor
    QTest.mouseMove(pw0, QPoint(int(200 * pw0.zoom), int(200 * pw0.zoom)))
    assert pw0.cursor().shape() == Qt.BitmapCursor

    # Switching away restores the target tool's cursor
    win.ribbon._mode_tool_buttons["pen"].click()
    assert pw0.cursor().shape() == Qt.CrossCursor
    win.set_mode("view")
    assert pw0.cursor().shape() == Qt.IBeamCursor


def test_pan_button_exclusivity_across_modes_and_toggle_off(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    assert tab is not None

    def _checked_rail_keys() -> list[str]:
        keys = [k for k, (b, _) in win.left_rail.buttons.items() if b.isChecked()]
        if win.left_rail.btn_pan.isChecked():
            keys.append("pan")
        return keys

    assert not win.left_rail.btn_copy.isCheckable()
    assert _checked_rail_keys() == ["view"]

    # 1. View -> Pan -> Pan off restores View
    win.left_rail.btn_pan.click()
    assert _checked_rail_keys() == ["pan"]
    assert win.tool_state["tool"] == "pan"
    win.left_rail.btn_pan.click()
    assert _checked_rail_keys() == ["view"]
    assert win.tool_state["tool"] == "select"

    # 2. Draw (Highlighter) -> Pan -> only Pan checked; Pan off restores Draw + Highlighter
    win.set_mode("annotate")
    win.ribbon._mode_tool_buttons["highlighter"].click()
    assert _checked_rail_keys() == ["annotate"]
    win.left_rail.btn_pan.click()
    assert _checked_rail_keys() == ["pan"]
    assert not win.ribbon._mode_tool_buttons["highlighter"].isChecked()
    win.left_rail.btn_pan.click()
    assert _checked_rail_keys() == ["annotate"]
    assert win.tool_state["tool"] == "highlighter"
    assert win.ribbon._mode_tool_buttons["highlighter"].isChecked()

    # 3. Edit -> Pan -> clicking another mode on rail or ribbon unchecks Pan
    win.set_mode("edit")
    assert _checked_rail_keys() == ["edit"]
    win.left_rail.btn_pan.click()
    assert _checked_rail_keys() == ["pan"]
    win.ribbon._mode_tool_buttons["add_text"].click()
    assert _checked_rail_keys() == ["edit"]
    assert win.tool_state["tool"] == "add_text"

    win.left_rail.btn_pan.click()
    assert _checked_rail_keys() == ["pan"]
    win.left_rail.buttons["view"][0].click()
    assert _checked_rail_keys() == ["view"]
    assert win.tool_state["tool"] == "select"


def test_word_flow_non_destructive_edit_preserves_images_sql_links_and_undo(qtbot, monkeypatch):
    from pathlib import Path
    from PySide6.QtGui import QTextCursor
    from PySide6.QtWidgets import QDialog
    from app.ui.dialogs import WordFlowDialog

    sql_path = Path(__file__).resolve().parent / "fixtures" / "SQL Server Advanced Concepts.pdf"
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.open_pdf_bytes(sql_path.read_bytes(), "SQL Server Advanced Concepts.pdf")
    assert tab is not None and tab.engine.page_count == 13

    def _edit_first_para_exec(dlg_self):
        cur = dlg_self.editor.document().find("Physically, SQL Server tables")
        assert not cur.isNull()
        cur.clearSelection()
        cur.movePosition(QTextCursor.EndOfBlock)
        cur.insertText(" Added non-clustered (OLAP) sentence via Word-Flow.")
        return QDialog.Accepted

    monkeypatch.setattr(WordFlowDialog, "exec", _edit_first_para_exec)
    win._on_tool_action("open_word_flow", {})

    # Must map ONLY the edited paragraph via non-destructive in-place edit
    assert list(tab.engine.in_place_edits.keys()) == [0]
    assert len(tab.engine.in_place_edits[0]) == 1
    assert tab.undo_stack and tab.undo_stack[-1].kind == "batch_in_place_edits"

    saved = tab.engine.build_final_pdf_bytes()
    doc = pymupdf.open(stream=saved, filetype="pdf")
    assert len(doc) == 13
    assert sum(len(pg.get_image_info()) for pg in doc) == 20
    p0_txt = doc[0].get_text("text")
    assert "Added non-clustered (OLAP) sentence via Word-Flow." in " ".join(p0_txt.split())
    assert "\ufd3e" not in p0_txt and "\ufd3f" not in p0_txt and "\u2010" not in p0_txt
    assert any("sys-partitions" in (lk.get("uri") or "") for lk in doc[0].get_links())
    p4_txt = doc[4].get_text("text")
    assert all(tok in p4_txt for tok in ("1. SELECT Obj.name", "FROM sys.allocation_units", "WHERE Obj.name"))
    doc.close()

    # Undo & Redo cleanly revert and re-apply Word-Flow edits
    win.undo()
    assert not any(v for v in tab.engine.in_place_edits.values())
    restored = tab.engine.build_final_pdf_bytes()
    d_undo = pymupdf.open(stream=restored, filetype="pdf")
    assert "Added non-clustered (OLAP) sentence" not in " ".join(d_undo[0].get_text("text").split())
    d_undo.close()

    win.redo()
    assert len(tab.engine.in_place_edits.get(0, {})) == 1


def test_alignment_sync_on_floating_bar_and_form_commit_on_save(qtbot, tmp_path):
    from PySide6.QtWidgets import QLineEdit

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    # 1. Centered PDF block activates C toggle in FloatingFormatBar; clicking L/R updates & syncs
    tab = win.open_pdf_path(str(SQL_PDF))
    assert tab is not None
    win.set_mode("edit")
    pw0 = tab.page_widgets[0]
    title_blk = next(b for b in tab.engine.extract_text_blocks(0) if "SQL Server Table Structure" in b.plain_text)
    QTest.mouseClick(
        pw0,
        Qt.LeftButton,
        Qt.NoModifier,
        QPoint(
            int(((title_blk.rect[0] + title_blk.rect[2]) / 2.0) * pw0.zoom),
            int(((title_blk.rect[1] + title_blk.rect[3]) / 2.0) * pw0.zoom),
        ),
    )
    QApplication.processEvents()
    fb = win.floating_bar
    assert fb.isVisible()
    assert fb.btn_align_c.isChecked()
    assert not fb.btn_align_l.isChecked()
    assert not fb.btn_align_r.isChecked()

    fb.btn_align_r.click()
    assert fb.btn_align_r.isChecked()
    assert not fb.btn_align_c.isChecked()
    assert pw0.active_editor.current_format_state()["align"] == "right"

    fb.btn_align_l.click()
    assert fb.btn_align_l.isChecked()
    assert not fb.btn_align_r.isChecked()
    fb.btn_done.click()
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    # Re-opening edited block preserves left alignment in FloatingFormatBar
    edited_title = next(b for b in tab.engine.extract_text_blocks(0) if "SQL Server Table Structure" in b.plain_text)
    assert edited_title.align == "left"

    # 2. Typing into an active PDF form QLineEdit and calling save_current_pdf commits & writes the value
    doc = pymupdf.open()
    pg = doc.new_page(width=400, height=400)
    w_txt = pymupdf.Widget()
    w_txt.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    w_txt.field_name = "applicant"
    w_txt.rect = pymupdf.Rect(40, 80, 220, 110)
    pg.add_widget(w_txt)
    form_path = tmp_path / "active_form.pdf"
    form_path.write_bytes(doc.tobytes())
    doc.close()

    win.set_mode("view")
    tab2 = win.open_pdf_path(str(form_path))
    assert tab2 is not None
    pw_f = tab2.page_widgets[0]
    QTest.mouseClick(pw_f, Qt.LeftButton, Qt.NoModifier, QPoint(int(100 * pw_f.zoom), int(95 * pw_f.zoom)))
    le = pw_f.findChild(QLineEdit)
    assert le is not None
    le.setText("Alice Form")
    # Save immediately without pressing Enter or clicking away
    assert win.save_current_pdf() is True
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    saved_doc = pymupdf.open(str(form_path))
    assert next(w for w in saved_doc[0].widgets() if w.field_name == "applicant").field_value == "Alice Form"
    saved_doc.close()


def test_overlay_arrow_nudging_duplicate_and_cross_tab_copy_paste(qtbot):
    from app.core.models import ShapeItem, StickyNote

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    tab1 = win.load_sample_pdf()
    assert tab1 is not None
    pw0 = tab1.page_widgets[0]

    # 1. Place stamp -> arrow-key nudge (1pt) & Shift+Arrow (10pt) with Undo/Redo
    win.set_mode("annotate")
    win._on_tool_action("place_stamp", {"label": "APPROVED"})
    stp = tab1.engine.stamps[0][0]
    orig_rect = stp.rect
    pw0.setFocus()
    QTest.keyClick(pw0, Qt.Key_Right)
    assert stp.rect == (orig_rect[0] + 1.0, orig_rect[1], orig_rect[2] + 1.0, orig_rect[3])
    QTest.keyClick(pw0, Qt.Key_Down, Qt.ShiftModifier)
    assert stp.rect == (orig_rect[0] + 1.0, orig_rect[1] + 10.0, orig_rect[2] + 1.0, orig_rect[3] + 10.0)

    win.undo()
    assert stp.rect == (orig_rect[0] + 1.0, orig_rect[1], orig_rect[2] + 1.0, orig_rect[3])
    win.redo()
    assert stp.rect == (orig_rect[0] + 1.0, orig_rect[1] + 10.0, orig_rect[2] + 1.0, orig_rect[3] + 10.0)

    # Locked stamp ignores arrow nudging
    stp.locked = True
    locked_rect = stp.rect
    QTest.keyClick(pw0, Qt.Key_Left, Qt.ShiftModifier)
    assert stp.rect == locked_rect

    # 2. Context-menu Duplicate unlocks clone, assigns new ID, offsets cleanly, and supports Undo
    menu = pw0.build_context_menu(
        QPointF(((stp.rect[0] + stp.rect[2]) / 2.0) * pw0.zoom, ((stp.rect[1] + stp.rect[3]) / 2.0) * pw0.zoom)
    )
    act_dup = next((a for a in menu.actions() if a.text() == "Duplicate"), None)
    assert act_dup is not None
    act_dup.trigger()
    assert len(tab1.engine.stamps[0]) == 2
    dup = tab1.engine.stamps[0][1]
    assert dup.item_id != stp.item_id
    assert dup.locked is False
    assert pw0.selected_item is dup
    assert abs(dup.rect[0] - (stp.rect[0] + 16.0)) < 1e-4

    # 3. Ctrl+D duplicates StickyNote & ShapeItem
    nt = StickyNote(page_idx=0, x=120.0, y=140.0, text="Copyable note")
    tab1.engine.sticky_notes.setdefault(0, []).append(nt)
    pw0.selected_item = nt
    pw0.itemSelected.emit(pw0, nt)
    win._duplicate_selected_item()
    assert len(tab1.engine.sticky_notes[0]) == 2
    assert tab1.engine.sticky_notes[0][1].pos == (136.0, 156.0)

    sh = ShapeItem(page_idx=0, shape_type="rect", rect=(60.0, 60.0, 140.0, 110.0), color_hex="#2563eb")
    tab1.engine.shapes.setdefault(0, []).append(sh)
    pw0.selected_item = sh
    pw0.itemSelected.emit(pw0, sh)

    # 4. Ctrl+C -> switch to new blank tab -> Ctrl+V pastes shape onto Tab 2 with Undo!
    win._shortcut_copy()
    assert win._overlay_clipboard is not None and win._overlay_clipboard[0] == "shape"

    tab2 = win.new_blank_pdf()
    assert tab2 is not None
    win._shortcut_paste()
    assert len(tab2.engine.shapes.get(0, [])) == 1
    pasted = tab2.engine.shapes[0][0]
    assert pasted.item_id != sh.item_id
    assert pasted.color_hex == "#2563eb"
    assert pasted.rect == (60.0, 60.0, 140.0, 110.0)
    assert tab2.page_widgets[0].selected_item is pasted

    # Same-page copy/paste offsets +16pt so the copy stays distinct from the original
    win._shortcut_copy()
    win._shortcut_paste()
    assert len(tab2.engine.shapes[0]) == 2
    assert tab2.engine.shapes[0][1].rect == (76.0, 76.0, 156.0, 126.0)
    win.undo()

    win.undo()
    assert tab2.engine.shapes.get(0, []) == []
    win.redo()
    assert len(tab2.engine.shapes.get(0, [])) == 1

    # 5. Text selection still wins Ctrl+C over any selected overlay item
    QApplication.clipboard().setText("")
    tab2.page_widgets[0]._selected_text = "Selected PDF words"
    win._shortcut_copy()
    assert QApplication.clipboard().text() == "Selected PDF words"


def test_sticky_note_z_order_over_watermark_and_esc_tool_cleanup(qtbot):
    from app.core.models import StampItem, StickyNote

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    assert tab is not None
    pw0 = tab.page_widgets[0]

    # 1. StickyNote sitting inside a large Watermark must take click & context-menu priority
    wm = StampItem(
        page_idx=0,
        kind="watermark",
        rect=(80.0, 120.0, 460.0, 320.0),
        text="CONFIDENTIAL",
        rotation=0.0,
        font_size=44.0,
    )
    nt = StickyNote(page_idx=0, x=240.0, y=220.0, text="Topmost Note")
    tab.engine.stamps.setdefault(0, []).append(wm)
    tab.engine.sticky_notes.setdefault(0, []).append(nt)

    click_pt = QPoint(int(240 * pw0.zoom), int(220 * pw0.zoom))
    QTest.mousePress(pw0, Qt.LeftButton, Qt.NoModifier, click_pt)
    QTest.mouseRelease(pw0, Qt.LeftButton, Qt.NoModifier, click_pt)
    assert pw0.selected_item is nt

    menu = pw0.build_context_menu(QPointF(click_pt))
    action_texts = [a.text() for a in menu.actions() if a.text()]
    assert "Edit Sticky Note..." in action_texts
    assert "Edit Watermark Properties..." not in action_texts

    # 2. Esc cancels transient drawing stroke cleanly, and exits Add Text / Pan back to previous tool
    win.set_mode("annotate")
    win._set_active_tool("pen")
    pw0._drawing_points = [(50.0, 50.0), (90.0, 90.0)]
    pw0.setFocus()
    QTest.keyClick(pw0, Qt.Key_Escape)
    assert pw0._drawing_points == []
    assert tab.engine.ink_strokes.get(0, []) == []

    win.set_mode("edit")
    win._set_active_tool("add_text")
    assert win.tool_state["tool"] == "add_text"
    pw0.setFocus()
    QTest.keyClick(pw0, Qt.Key_Escape)
    assert win.tool_state["tool"] == "edit_text"

    win.left_rail.btn_pan.click()
    assert win.tool_state["tool"] == "pan"
    pw0.setFocus()
    QTest.keyClick(pw0, Qt.Key_Escape)
    assert win.tool_state["tool"] == "edit_text"
    assert not win.left_rail.btn_pan.isChecked()


def test_gui_organize_renumbers_bates_and_supports_undo(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    assert tab is not None
    assert tab.engine.page_count == 2

    tab.engine.set_bates_config({"fmt": "Page {page} of {total}", "prefix": "ORG-", "start_number": 1})
    tab.base_modified = True

    win._on_sidebar_page_action("insert_blank_after", 0)
    qtbot.wait(15)
    assert tab.engine.page_count == 3
    assert tab.engine.bates_config is not None and tab.engine.bates_config["prefix"] == "ORG-"
    built = tab.engine.build_final_pdf_bytes()
    d = pymupdf.open(stream=built, filetype="pdf")
    assert "ORG- Page 1 of 3" in d[0].get_text("text")
    assert "ORG- Page 2 of 3" in d[1].get_text("text")
    assert "ORG- Page 3 of 3" in d[2].get_text("text")
    assert "Page 2 of 2" not in d[2].get_text("text")
    d.close()

    win.undo()
    qtbot.wait(15)
    assert tab.engine.page_count == 2
    assert tab.engine.bates_config is not None and tab.engine.bates_config["prefix"] == "ORG-"


def test_sidebar_bookmark_add_rename_delete_undo_redo(qtbot, monkeypatch):
    from PySide6.QtWidgets import QInputDialog, QMenu

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    assert tab is not None
    assert not tab.dirty

    # 1. Add bookmark via SidebarPanel._on_add_bookmark
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **kw: ("Custom Section", True)))
    win.sidebar._on_add_bookmark()
    assert tab.engine.custom_bookmarks == [("Custom Section", 0)]
    assert tab.dirty is True

    # Undo back to clean state
    win.undo()
    assert tab.engine.custom_bookmarks == []
    assert tab.dirty is False

    # Redo restores bookmark
    win.redo()
    assert tab.engine.custom_bookmarks == [("Custom Section", 0)]
    assert tab.dirty is True

    # 2. Rename and Delete via outline context menu keep exact index and undo/redo
    tab.engine.custom_bookmarks.append(("Second Mark", 1))
    win.sidebar.tabs.setCurrentIndex(1)
    win.sidebar.refresh_outline()
    outline_titles = [win.sidebar.outline_list.item(i).text() for i in range(win.sidebar.outline_list.count())]
    idx0 = next(i for i, t in enumerate(outline_titles) if "Custom Section" in t)
    item0 = win.sidebar.outline_list.item(idx0)
    pos0 = win.sidebar.outline_list.visualItemRect(item0).center()

    chosen_idx = [0]

    class _FakeMenu(QMenu):
        def exec(self, *a, **kw):
            return self.actions()[chosen_idx[0]]

    monkeypatch.setattr("app.ui.sidebar.QMenu", _FakeMenu)
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **kw: ("Renamed First", True)))
    win.sidebar._on_outline_context_menu(pos0)
    assert tab.engine.custom_bookmarks == [("Renamed First", 0), ("Second Mark", 1)]

    chosen_idx[0] = 1
    win.sidebar._on_outline_context_menu(pos0)
    assert tab.engine.custom_bookmarks == [("Second Mark", 1)]

    win.undo()
    assert tab.engine.custom_bookmarks == [("Renamed First", 0), ("Second Mark", 1)]
    win.undo()
    assert tab.engine.custom_bookmarks == [("Custom Section", 0), ("Second Mark", 1)]


def test_saved_signatures_persist_across_qsettings_and_drag_drop_image(qtbot, tmp_path):
    from PySide6.QtCore import QMimeData, QPointF, QUrl
    from PySide6.QtGui import QDragEnterEvent, QDropEvent, QImage
    from app.ui.dialogs import SignatureDialog

    # 1. Signatures persist via QSettings even when in-memory cache resets (new session)
    sig1 = SignatureDialog()
    qtbot.addWidget(sig1)
    sig1.tabs.setCurrentIndex(1)
    sig1.type_input.setText("Jane Approver")
    sig1._on_accept()
    assert sig1.result() == SignatureDialog.Accepted and sig1.result_png_bytes

    SignatureDialog._SAVED_SIGNATURES.clear()
    sig2 = SignatureDialog()
    qtbot.addWidget(sig2)
    assert sig2.saved_list.count() == 1
    sig2.tabs.setCurrentIndex(3)
    sig2._on_accept()
    assert sig2.result_png_bytes == sig1.result_png_bytes

    sig2._clear_saved()
    SignatureDialog._SAVED_SIGNATURES.clear()
    sig3 = SignatureDialog()
    qtbot.addWidget(sig3)
    assert sig3.saved_list.count() == 0

    # 2. Drag-and-drop image places centered StampItem onto open document
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.new_blank_pdf()
    img_path = tmp_path / "dropped_logo.png"
    img = QImage(120, 60, QImage.Format_ARGB32)
    img.fill(Qt.blue)
    assert img.save(str(img_path), "PNG")

    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(img_path))])
    pos = QPointF(win.rect().center())
    drag_ev = QDragEnterEvent(pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    win.dragEnterEvent(drag_ev)
    assert drag_ev.isAccepted()

    drop_ev = QDropEvent(pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    win.dropEvent(drop_ev)
    stamps = tab.engine.stamps.get(0, [])
    assert len(stamps) == 1 and stamps[0].kind == "image"
    out = tab.engine.build_final_pdf_bytes()
    d = pymupdf.open(stream=out, filetype="pdf")
    assert len(d[0].get_images()) == 1
    d.close()


def test_context_menu_apply_redactions_removes_text_and_supports_undo(qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from app.core.models import RedactionBox, StickyNote

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    assert tab is not None

    hits_before = tab.engine.search_text("Vector In-Place Text Editing")
    assert hits_before
    target_rect = hits_before[0].rect

    nt = StickyNote(page_idx=0, x=50.0, y=500.0, text="Keep me editable")
    rb = RedactionBox(page_idx=0, rect=(target_rect[0] - 2, target_rect[1] - 2, target_rect[2] + 2, target_rect[3] + 2))
    tab.engine.sticky_notes[0] = [nt]
    tab.engine.redactions[0] = [rb]
    pw0 = tab.page_widgets[0]

    cx = ((rb.rect[0] + rb.rect[2]) / 2.0) * pw0.zoom
    cy = ((rb.rect[1] + rb.rect[3]) / 2.0) * pw0.zoom
    menu = pw0.build_context_menu(QPointF(cx, cy))
    act = next((a for a in menu.actions() if a.text() == "Apply Redactions Permanently..."), None)
    assert act is not None

    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **kw: QMessageBox.Yes))
    act.trigger()
    qtbot.wait(15)

    assert not tab.engine.redactions.get(0)
    assert tab.engine.search_text("Vector In-Place Text Editing") == []
    assert tab.engine.sticky_notes.get(0) == [nt]

    win.undo()
    qtbot.wait(15)
    assert len(tab.engine.redactions.get(0, [])) == 1
    assert len(tab.engine.search_text("Vector In-Place Text Editing")) >= 1

    win.redo()
    qtbot.wait(15)
    assert not tab.engine.redactions.get(0)
    assert tab.engine.search_text("Vector In-Place Text Editing") == []


def test_find_next_then_replace_next_targets_selected_occurrence(qtbot):
    doc = pymupdf.open()
    pg = doc.new_page(width=595, height=400)
    pg.insert_htmlbox((48, 60, 520, 140), '<p style="font-size:12pt;">alpha one, alpha two, alpha three</p>')
    pdf_bytes = doc.tobytes()
    doc.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.open_pdf_bytes(pdf_bytes, "multi_occ.pdf")
    fr = win.open_find_replace_dialog()
    assert fr is not None

    fr.find_input.setText("alpha")
    fr.replace_input.setText("BETA")
    fr.btn_find.click()  # highlights match 1 ("alpha one")
    fr.btn_find.click()  # advances to match 2 ("alpha two")
    assert tab.search_idx == 1

    fr.btn_replace.click()
    qtbot.wait(15)
    out_txt = pymupdf.open(stream=tab.engine.build_final_pdf_bytes(), filetype="pdf")[0].get_text("text")
    assert "alpha one, BETA two, alpha three" in " ".join(out_txt.split())
    fr.close()


def test_form_tuple_choices_editable_combo_and_rotated_field(qtbot):
    from PySide6.QtWidgets import QLineEdit

    doc = pymupdf.open()
    pg = doc.new_page(width=500, height=600)

    w_cb = pymupdf.Widget()
    w_cb.field_type = pymupdf.PDF_WIDGET_TYPE_COMBOBOX
    w_cb.field_name = "color_pair"
    w_cb.choice_values = [("r", "Red Label"), ("b", "Blue Label")]
    w_cb.field_value = "r"
    w_cb.rect = pymupdf.Rect(40, 80, 200, 108)
    pg.add_widget(w_cb)

    w_ed = pymupdf.Widget()
    w_ed.field_type = pymupdf.PDF_WIDGET_TYPE_COMBOBOX
    w_ed.field_name = "editable_role"
    w_ed.field_flags = pymupdf.PDF_CH_FIELD_IS_EDIT
    w_ed.choice_values = ["Viewer", "Reviewer"]
    w_ed.field_value = "Viewer"
    w_ed.rect = pymupdf.Rect(40, 140, 200, 168)
    pg.add_widget(w_ed)

    w_txt = pymupdf.Widget()
    w_txt.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    w_txt.field_name = "note_line"
    w_txt.rect = pymupdf.Rect(40, 200, 220, 226)
    pg.add_widget(w_txt)

    pdf_bytes = doc.tobytes()
    doc.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.open_pdf_bytes(pdf_bytes, "choice_forms.pdf")
    pw0 = tab.page_widgets[0]

    # 1. Tuple (export, label) displays "Blue Label" and exports "b"
    cb_pt = pw0._to_display_pt(100.0, 94.0).toPoint()
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, cb_pt)
    cb = pw0.findChild(QComboBox)
    assert cb is not None
    assert cb.itemText(1) == "Blue Label" and cb.itemData(1) == "b"
    cb.activated.emit(1)
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert tab.engine.form_values[(0, 0)] == "b"

    # 2. Editable combo allows custom text input
    ed_pt = pw0._to_display_pt(100.0, 154.0).toPoint()
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, ed_pt)
    cb2 = pw0.findChild(QComboBox)
    assert cb2 is not None and cb2.isEditable()
    cb2.setEditText("Custom Admin")
    QTest.keyClick(cb2.lineEdit(), Qt.Key_Return)
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert tab.engine.form_values[(0, 1)] == "Custom Admin"

    # 3. Rotated view maintains wide usable form field geometry
    win.rotate_clockwise()
    txt_pt = pw0._to_display_pt(120.0, 213.0).toPoint()
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, txt_pt)
    le = pw0.findChild(QLineEdit)
    assert le is not None and le.width() >= 120
    pw0.close_active_form_editor()


def test_zoom_preserves_scroll_anchor_editor_undo_and_print_non_fit(qtbot, tmp_path):
    from PySide6.QtPrintSupport import QPrinter
    from app.core.models import TextBlock
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import PdfPrintDialog
    from app.ui.text_editor import InPlaceTextEditor

    # 1. Scroll anchor preserved across zoom steps on multi-page PDF
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.open_pdf_path(str(SQL_PDF))
    assert tab is not None
    tab._ensure_scroll_layout()
    vsb = tab.verticalScrollBar()
    vh = max(1, tab.viewport().height())
    assert vsb.maximum() > 200
    vsb.setValue(int(vsb.maximum() * 0.45))
    rel_before = (vsb.value() + vh * 0.5) / max(1, tab.pages_container.height())

    win.step_zoom(1.35)
    rel_after_in = (vsb.value() + vh * 0.5) / max(1, tab.pages_container.height())
    assert abs(rel_after_in - rel_before) < 0.03

    win.step_zoom(0.70)
    rel_after_out = (vsb.value() + vh * 0.5) / max(1, tab.pages_container.height())
    assert abs(rel_after_out - rel_before) < 0.04

    # 2. Editor zoom does not pollute Undo stack before or after typing
    blk = TextBlock(
        block_id="zm1",
        page_idx=0,
        rect=(48.0, 48.0, 320.0, 100.0),
        plain_text="Base text",
        html='<div style="font-family:Arial;font-size:12pt;color:#000000;"><p>Base text</p></div>',
        font_family="Arial",
        font_size=12.0,
        is_bold=False,
        is_italic=False,
        color_hex="#000000",
    )
    ed = InPlaceTextEditor(blk, zoom=1.0)
    qtbot.addWidget(ed)
    assert ed.document().availableUndoSteps() == 0
    ed.sync_zoom(1.8)
    assert ed.document().availableUndoSteps() == 0

    ed.insertPlainText("ADDED ")
    ed.sync_zoom(2.2)
    ed.toggle_bold()
    ed.undo()
    assert ed.current_format_state()["bold"] is False
    ed.undo()
    assert "ADDED" not in ed.toPlainText()
    assert ed.has_user_changes() is False
    assert "font-size:12.0pt" in ed.export_unscaled_html()

    # Zooming while edits sit on the Redo stack must NOT destroy Redo or skew pt sizing
    ed.sync_zoom(1.4)
    ed.redo()
    assert "ADDED" in ed.toPlainText()
    assert ed.has_user_changes() is True
    assert "font-size:12.0pt" in ed.export_unscaled_html()
    ed.redo()
    assert ed.current_format_state()["bold"] is True

    # 3. PdfPrintDialog non-fit renders crisp PDF without large scaled QImage buffer
    out_pdf = tmp_path / "print_nofit.pdf"
    dlg_p = PdfPrintDialog(create_sample_pdf_bytes())
    qtbot.addWidget(dlg_p)
    dlg_p.fit_check.setChecked(False)
    printer = QPrinter(QPrinter.HighResolution)
    printer.setOutputFormat(QPrinter.PdfFormat)
    printer.setOutputFileName(str(out_pdf))
    dlg_p.render_to_printer(printer, indices=[0])
    dlg_p.close_doc()
    assert out_pdf.exists() and out_pdf.stat().st_size > 1000


def test_ellipse_perimeter_hit_test_zoom_eraser_and_rotated_thumbnail(qtbot):
    from app.core.models import ShapeItem

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    pw0 = tab.page_widgets[0]

    # 1. Ellipse hits only perimeter band, NOT center or outer bbox corners
    oval = ShapeItem(page_idx=0, shape_type="ellipse", rect=(100.0, 100.0, 300.0, 220.0), stroke_width=2.0)
    assert pw0._hits_shape(oval, 200.0, 160.0, 6.0) is False  # hollow interior
    assert pw0._hits_shape(oval, 105.0, 105.0, 6.0) is False  # outside bbox corner
    assert pw0._hits_shape(oval, 200.0, 100.0, 6.0) is True   # top apex
    assert pw0._hits_shape(oval, 300.0, 160.0, 6.0) is True   # right apex

    # Eraser inside ellipse interior leaves ellipse intact; clicking perimeter deletes it
    tab.engine.shapes[0] = [oval]
    win.set_zoom_mode("50%")
    pw0._erase_at(200.0, 160.0)
    assert len(tab.engine.shapes[0]) == 1
    pw0._erase_at(200.0, 114.0)  # within 10/0.5=20pt zoom-scaled eraser tolerance on perimeter
    assert tab.engine.shapes[0] == []

    # 2. Sidebar thumbnail tracks view rotation & supports single-page refresh
    win._toggle_sidebar_tab(0)
    assert win.sidebar.isVisible()
    win.sidebar.refresh_thumbnails(force=True)
    pm0_before = win.sidebar.thumb_list.item(0).icon().pixmap(200, 200)
    assert pm0_before.width() < pm0_before.height()

    win.rotate_clockwise()
    assert win.sidebar._rotation == 90
    pm0_rot = win.sidebar.thumb_list.item(0).icon().pixmap(200, 200)
    assert pm0_rot.width() > pm0_rot.height()

    assert 1 in win.sidebar._rendered_thumbs
    win.sidebar._rendered_thumbs.add(1)
    win.sidebar.refresh_thumbnail(0)
    assert 1 in win.sidebar._rendered_thumbs and 0 in win.sidebar._rendered_thumbs


def test_non_destructive_metadata_link_targets_and_extract_rotation(qtbot, monkeypatch):
    from PySide6.QtGui import QDesktopServices
    from app.core.document_ops import get_metadata
    from app.core.models import StickyNote
    from app.ui.dialogs import MetadataDialog, OrganizerDialog

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    assert tab is not None

    # 1. Updating metadata keeps live StickyNotes/annotations editable and supports Undo
    nt = StickyNote(page_idx=0, x=80.0, y=120.0, text="Must remain editable")
    tab.engine.sticky_notes[0] = [nt]

    def _mock_meta_exec(dlg_self):
        dlg_self.title.setText("Updated Suite Title")
        dlg_self.author.setText("Tester")
        return MetadataDialog.Accepted

    monkeypatch.setattr(MetadataDialog, "exec", _mock_meta_exec)
    win.open_metadata_dialog()
    assert get_metadata(tab.engine.base_pdf_bytes)["title"] == "Updated Suite Title"
    assert tab.engine.sticky_notes[0] == [nt]

    win.undo()
    assert get_metadata(tab.engine.base_pdf_bytes)["title"] != "Updated Suite Title"
    assert tab.engine.sticky_notes[0] == [nt]

    # 2. _on_link_clicked normalizes www URLs, handles LINK_NAMED, and scrolls to LINK_GOTO y-target
    opened_urls: list[str] = []
    monkeypatch.setattr(QDesktopServices, "openUrl", staticmethod(lambda u: opened_urls.append(u.toString()) or True))
    win._on_link_clicked(tab, {"kind": pymupdf.LINK_URI, "uri": "www.example.org/docs"})
    assert opened_urls == ["https://www.example.org/docs"]

    win._on_link_clicked(tab, {"kind": pymupdf.LINK_NAMED, "name": "NextPage"})
    assert tab.current_page == 1
    win._on_link_clicked(tab, {"kind": pymupdf.LINK_NAMED, "name": "PrevPage"})
    assert tab.current_page == 0

    win._on_link_clicked(tab, {"kind": pymupdf.LINK_GOTO, "page": 1, "to": (72.0, 520.0)})
    assert tab.current_page == 1
    assert tab.verticalScrollBar().value() > tab.page_widgets[1].y()

    # 3. Organizer extract preserves rotated page angle in extracted document
    def _mock_org_extract(dlg_self):
        dlg_self.grid.setCurrentRow(0)
        dlg_self.grid.item(0).setSelected(True)
        dlg_self._rotate(90)
        dlg_self._extract()
        return OrganizerDialog.Accepted

    monkeypatch.setattr(OrganizerDialog, "exec", _mock_org_extract)
    before_tabs = win.tabs.count()
    win._on_tool_action("open_organizer", {})
    assert win.tabs.count() == before_tabs + 1
    ext_tab = win.current_tab()
    assert ext_tab is not None
    ext_doc = pymupdf.open(stream=ext_tab.engine.base_pdf_bytes, filetype="pdf")
    assert len(ext_doc) == 1 and ext_doc[0].rotation == 90
    ext_doc.close()


def test_reopened_sticky_note_stays_editable_and_listed_after_save(qtbot, tmp_path):
    from app.core.models import StickyNote

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    pdf_path = tmp_path / "saved_notes.pdf"
    tab = win.new_blank_pdf()
    tab.engine.file_path = str(pdf_path)
    tab.engine.sticky_notes[0] = [
        StickyNote(page_idx=0, x=150.0, y=180.0, text="Persisted review comment", author="Reviewer", color_hex="#3b82f6")
    ]

    assert win.save_current_pdf() is True
    assert tab.dirty is False
    assert len(tab.engine.sticky_notes.get(0, [])) == 1
    assert tab.engine.sticky_notes[0][0].text == "Persisted review comment"

    # Reopen saved file in another tab after closing -> listed cleanly in sidebar and delete-able
    win._request_close_tab(0)
    tab2 = win.open_pdf_path(str(pdf_path))
    assert tab2 is not None and tab2.dirty is False
    assert len(tab2.engine.sticky_notes.get(0, [])) == 1
    assert win.sidebar.annot_list.count() == 1
    nt = tab2.engine.sticky_notes[0][0]
    win._on_sidebar_annot_delete(0, "note", nt)
    assert tab2.engine.sticky_notes.get(0, []) == []
    assert win.save_current_pdf() is True
    assert pymupdf.open(str(pdf_path))[0].first_annot is None


def test_welcome_recent_buttons_keyboard_page_navigation_and_redaction_hint(qtbot, tmp_path):
    from app.core.models import RedactionBox

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    assert not win._welcome_recent_group.isVisibleTo(win)

    sample_file = tmp_path / "recent_target.pdf"
    sample_file.write_bytes(SQL_PDF.read_bytes())

    tab = win.open_pdf_path(str(sample_file))
    assert tab is not None
    assert win._welcome_recent_buttons_box.count() == 1
    assert win._welcome_recent_buttons_box.itemAt(0).widget().text() == "recent_target.pdf"

    # Keyboard page navigation (next / prev / last / first)
    assert tab.current_page == 0
    win._navigate_page("next")
    assert tab.current_page == 1
    win._navigate_page("last")
    assert tab.current_page == tab.engine.page_count - 1
    win._navigate_page("prev")
    assert tab.current_page == tab.engine.page_count - 2
    win._navigate_page("first")
    assert tab.current_page == 0

    # Status bar guidance on marking RedactionBox
    rb = RedactionBox(page_idx=0, rect=(50.0, 50.0, 140.0, 80.0))
    tab.engine.redactions[0] = [rb]
    win._on_annot_added(tab, 0, "redact", rb)
    assert "Apply Redactions Permanently" in win.status_bar.currentMessage()
    win.undo()
    assert tab.dirty is False

    # Close tab -> welcome screen shows clickable Recent Files button that reopens file
    win._request_close_tab(0)
    assert win._welcome_recent_group.isVisibleTo(win)
    win._welcome_recent_buttons_box.itemAt(0).widget().click()
    assert win.tabs.count() == 1 and win.current_tab().engine.name == "recent_target.pdf"

    win._clear_recent_files()
    assert win._welcome_recent_buttons_box.count() == 0
    assert not win._welcome_recent_group.isVisibleTo(win)


def test_multiline_stream_selection_and_continuous_markup_rects(qtbot):
    doc = pymupdf.open()
    pg = doc.new_page(width=595, height=400)
    pg.insert_htmlbox(
        (48, 48, 520, 200),
        '<p style="font-size:12pt;">LineOneStart alpha beta<br/>'
        'LineTwoFirst LineTwoMiddle LineTwoLast<br/>'
        'LineThreeLeft gamma delta</p>',
    )
    pdf_bytes = doc.tobytes()
    doc.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.open_pdf_bytes(pdf_bytes, "stream_sel.pdf")
    pw0 = tab.page_widgets[0]

    # Locate exact coordinates of "alpha" (middle of line 1) and "LineThreeLeft" (start of line 3)
    w_alpha = next(w for w in pymupdf.open(stream=pdf_bytes, filetype="pdf")[0].get_text("words") if "alpha" in w[4])
    w_l3 = next(w for w in pymupdf.open(stream=pdf_bytes, filetype="pdf")[0].get_text("words") if "LineThreeLeft" in w[4])

    # Drag diagonally from "alpha" on Line 1 down-left to "LineThreeLeft" on Line 3:
    # LineTwoMiddle and LineTwoLast (to the right of both endpoints) must be included in stream selection!
    pw0._sel_start = (float(w_alpha[0]) + 2.0, (w_alpha[1] + w_alpha[3]) * 0.5)
    pw0._sel_cur = (float(w_l3[2]) - 2.0, (w_l3[1] + w_l3[3]) * 0.5)
    pw0._update_text_selection()
    sel = pw0.get_selected_text()
    assert "LineOneStart" not in sel
    assert "alpha" in sel and "beta" in sel
    assert "LineTwoFirst" in sel and "LineTwoMiddle" in sel and "LineTwoLast" in sel
    assert "LineThreeLeft" in sel and "delta" not in sel

    # Applying underline coalesces word quads into 1 continuous span per line (3 total lines)
    pw0._create_markup_from_selection("underline")
    assert len(tab.engine.markups[0]) == 1
    assert len(tab.engine.markups[0][0].rects) == 3


def test_saving_password_protected_pdf_preserves_encryption(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QInputDialog
    from app.core.document_ops import encrypt_pdf_aes256
    from app.core.models import StickyNote
    from app.core.pdf_engine import create_sample_pdf_bytes

    enc_path = tmp_path / "locked_doc.pdf"
    enc_bytes = encrypt_pdf_aes256(create_sample_pdf_bytes(), "OpenPass99", allow_print=True, allow_copy=False)
    enc_path.write_bytes(enc_bytes)

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **kw: ("OpenPass99", True)))
    tab = win.open_pdf_path(str(enc_path))
    assert tab is not None
    assert tab.engine._password == "OpenPass99"

    tab.engine.sticky_notes[0] = [StickyNote(page_idx=0, x=90.0, y=90.0, text="Encrypted note")]
    assert win.save_current_pdf() is True
    assert tab.engine._password == "OpenPass99"

    reopened = pymupdf.open(str(enc_path))
    assert bool(reopened.needs_pass) is True
    assert reopened.authenticate("WrongPass") == 0
    assert reopened.authenticate("OpenPass99") != 0
    pt, pv = reopened.xref_get_key(-1, "Encrypt/P")
    assert pt == "int" and not (int(pv) & pymupdf.PDF_PERM_COPY)
    assert len(list(reopened[0].annots())) == 1
    reopened.close()


def test_word_flow_numbered_list_justify_and_story_rebuild_preserves_bates_bookmarks(qtbot, monkeypatch):
    from PySide6.QtGui import QTextCursor
    from app.core.document_ops import get_metadata, update_metadata
    from app.ui.dialogs import WordFlowDialog

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    tab.engine.base_pdf_bytes = update_metadata(tab.engine.base_pdf_bytes, {"title": "Preserved Title"})
    tab.engine.set_bates_config({"fmt": "P{page}", "prefix": "WF-", "start_number": 1})
    tab.engine.custom_bookmarks = [("Important Section", 0)]

    def _mock_wf_exec(dlg_self):
        cur = dlg_self.editor.textCursor()
        cur.movePosition(QTextCursor.End)
        dlg_self.editor.setTextCursor(cur)
        dlg_self.btn_olist.click()
        assert dlg_self.btn_olist.isChecked() and not dlg_self.btn_list.isChecked()
        cur = dlg_self.editor.textCursor()
        cur.insertText("Numbered Step One")
        cur.insertBlock()
        cur.insertText("Numbered Step Two")
        dlg_self.btn_align_j.click()
        assert dlg_self.btn_align_j.isChecked()
        # Trigger Story rebuild path cleanly by replacing HTML without wf_blk anchors
        edited_html = dlg_self.editor.toHtml()
        dlg_self.editor.setHtml(edited_html.replace('name="wf_blk_', 'name="detached_'))
        return WordFlowDialog.Accepted

    monkeypatch.setattr(WordFlowDialog, "exec", _mock_wf_exec)
    win._on_tool_action("open_word_flow", {})

    assert tab.engine.bates_config is not None and tab.engine.bates_config["prefix"] == "WF-"
    assert tab.engine.custom_bookmarks == [("Important Section", 0)]
    assert get_metadata(tab.engine.base_pdf_bytes)["title"] == "Preserved Title"
    out_txt = pymupdf.open(stream=tab.engine.build_final_pdf_bytes(), filetype="pdf")[0].get_text("text")
    assert "Numbered Step One" in out_txt and "Numbered Step Two" in out_txt
    assert "WF- P1" in out_txt

    win.undo()
    assert tab.engine.page_count == 2
    assert tab.engine.bates_config["prefix"] == "WF-"


def test_shift_wheel_horizontal_scroll_and_ctrl_shift_h_highlight(qtbot):
    from PySide6.QtGui import QWheelEvent

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    win.set_zoom_mode("250%")
    tab._ensure_scroll_layout()

    hbar = tab.horizontalScrollBar()
    assert hbar.maximum() > 0
    before_x = hbar.value()
    ev = QWheelEvent(
        QPointF(100.0, 100.0),
        QPointF(100.0, 100.0),
        QPoint(0, 0),
        QPoint(0, -120),
        Qt.NoButton,
        Qt.ShiftModifier,
        Qt.NoScrollPhase,
        False,
    )
    tab.wheelEvent(ev)
    assert ev.isAccepted()
    assert hbar.value() > before_x

    # Highlight selected text via _highlight_current_selection (Ctrl+Shift+H target)
    pw0 = tab.page_widgets[0]
    blk0 = tab.engine.extract_text_blocks(0)[0]
    pw0._sel_start = (blk0.rect[0] + 2.0, (blk0.rect[1] + blk0.rect[3]) * 0.5)
    pw0._sel_cur = (blk0.rect[2] - 2.0, (blk0.rect[1] + blk0.rect[3]) * 0.5)
    pw0._update_text_selection()
    assert pw0.get_selected_quads()

    win._highlight_current_selection()
    assert len(tab.engine.markups.get(0, [])) == 1
    assert tab.engine.markups[0][0].markup_type == "highlight"
    assert not pw0.get_selected_quads()


def test_gui_rotated_pdf_word_select_drag_and_form_click(qtbot):
    from PySide6.QtWidgets import QLineEdit

    doc = pymupdf.open()
    pg = doc.new_page(width=400, height=700)
    pg.set_rotation(90)
    pg.insert_text(pymupdf.Point(80, 70) * pg.derotation_matrix, "Alpha Beta Gamma", fontsize=14, rotate=90)
    w = pymupdf.Widget()
    w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    w.field_name = "rot90_input"
    w.rect = pymupdf.Rect(80, 120, 240, 150) * pg.derotation_matrix
    pg.add_widget(w)
    raw = doc.tobytes()
    doc.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.open_pdf_bytes(raw, "rot90_gui.pdf")
    pw0 = tab.page_widgets[0]

    # Double-click on display position of "Alpha" selects word accurately
    assert pw0._select_word_at(95.0, 64.0) is True
    assert "Alpha" in pw0.get_selected_text()
    qx0, qy0, qx1, qy1 = pw0.get_selected_quads()[0]
    assert 75.0 <= qx0 < qx1 <= 140.0 and 50.0 <= qy0 < qy1 <= 80.0

    # Drag across "Alpha Beta Gamma" in display space
    pw0._sel_start = (82.0, 64.0)
    pw0._sel_cur = (210.0, 64.0)
    pw0._update_text_selection()
    assert "Alpha" in pw0.get_selected_text() and "Beta" in pw0.get_selected_text()

    # Clicking form widget in display space opens editable input
    click_pt = pw0._to_display_pt(140.0, 135.0).toPoint()
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, click_pt)
    le = pw0.findChild(QLineEdit)
    assert le is not None
    pw0.close_active_form_editor()


def test_ctrl_g_go_to_page_jump_and_escape_cancel(qtbot):
    from PySide6.QtGui import QShortcut

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.open_pdf_path(str(SQL_PDF))
    assert tab is not None and tab.engine.page_count >= 4

    ctrl_g = [sc for sc in win.findChildren(QShortcut) if sc.key().toString() == "Ctrl+G"]
    assert len(ctrl_g) == 1
    ctrl_g[0].activated.emit()
    assert win.focusWidget() is win.ribbon.page_input
    assert win.ribbon.page_input.selectedText() == "1"

    win.ribbon.page_input.setText("3")
    QTest.keyClick(win.ribbon.page_input, Qt.Key_Return)
    assert tab.current_page == 2
    assert win.focusWidget() is not win.ribbon.page_input
    assert win.ribbon.page_input.text() == "3"

    win._focus_go_to_page()
    assert win.focusWidget() is win.ribbon.page_input
    win.ribbon.page_input.setText("1")
    QTest.keyClick(win.ribbon.page_input, Qt.Key_Escape)
    assert tab.current_page == 2
    assert win.focusWidget() is not win.ribbon.page_input
    assert win.ribbon.page_input.text() == "3"


def test_sidebar_form_item_shows_field_name_rect_and_in_place_delete_refreshes_search(qtbot):
    doc = pymupdf.open()
    for pno in range(2):
        pg = doc.new_page(width=500, height=700)
        pg.insert_htmlbox((48, 60, 420, 120), f'<p style="font-size:12pt;">UniqueToken{pno}</p>')
        w = pymupdf.Widget()
        w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        w.field_name = f"CustomerCode_{pno}"
        w.rect = pymupdf.Rect(50, 520, 260, 550)
        pg.add_widget(w)
    raw = doc.tobytes()
    doc.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.open_pdf_bytes(raw, "sidebar_form.pdf")

    tab.engine.set_form_value(1, 0, "XYZ-99")
    win.sidebar.refresh_annotations()
    form_item = next(
        win.sidebar.annot_list.item(i)
        for i in range(win.sidebar.annot_list.count())
        if "CustomerCode_1" in win.sidebar.annot_list.item(i).text()
    )
    assert "XYZ-99" in form_item.text()
    meta = form_item.data(Qt.UserRole + 1)
    assert meta["rect"] is not None and abs(meta["rect"][1] - 520.0) < 2.0
    win.sidebar._on_annot_clicked(form_item)
    assert tab.current_page == 1

    # Replace UniqueToken0 so search hits disappear, then delete the in-place edit via sidebar and verify search refreshes
    win.run_search("UniqueToken0")
    assert len(tab.search_hits) == 1
    win._on_fr_replace_all("UniqueToken0", "ReplacedToken0", False, False)
    assert len(tab.search_hits) == 0
    edit_op = next(iter(tab.engine.in_place_edits[0].values()))
    win._on_sidebar_annot_delete(0, "in_place_edit", edit_op)
    assert len(tab.search_hits) == 1
    assert win.ribbon.lbl_search_count.text() == "1/1"


def test_clear_formatting_in_floating_bar_and_word_flow_toolbar(qtbot):
    from app.core.models import TextBlock
    from app.ui.dialogs import WordFlowDialog
    from app.ui.text_editor import InPlaceTextEditor

    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.load_sample_pdf()
    pw0 = tab.page_widgets[0]
    blk = TextBlock(
        block_id="cf1",
        page_idx=0,
        rect=(48.0, 60.0, 320.0, 100.0),
        plain_text="Sample body",
        html='<div style="font-family:Arial;font-size:12pt;color:#000000;"><p>Sample body</p></div>',
        font_family="Arial",
        font_size=12.0,
        is_bold=False,
        is_italic=False,
        color_hex="#000000",
    )
    pw0.open_editor_for_block(blk, is_new=False)
    ed = pw0.active_editor
    assert isinstance(ed, InPlaceTextEditor)
    ed.toggle_bold(True)
    ed.toggle_italic(True)
    ed.set_font_size_pt(20)
    ed.set_text_color("#dc2626")
    assert ed.current_format_state()["bold"] is True
    assert ed.current_format_state()["size_pt"] == 20

    win.floating_bar.btn_clear.click()
    st = ed.current_format_state()
    assert st["bold"] is False and st["italic"] is False and st["underline"] is False
    assert st["size_pt"] == 12
    assert st["color"].lower() == "#000000"
    ed.undo()
    assert ed.current_format_state()["bold"] is True
    assert ed.current_format_state()["size_pt"] == 20
    pw0.cancel_active_editor()

    wf = WordFlowDialog("<p><b><i>Styled text</i></b></p>", parent=win, image_resources={})
    qtbot.addWidget(wf)
    wf.editor.selectAll()
    wf.fmt_bar.btn_clear.click()
    assert wf.fmt_bar.btn_bold.isChecked() is False
    assert wf.fmt_bar.btn_italic.isChecked() is False
    wf.close()


def test_editable_form_combo_escape_cancels_without_committing(qtbot):
    from PySide6.QtWidgets import QComboBox

    doc = pymupdf.open()
    pg = doc.new_page(width=400, height=500)
    w = pymupdf.Widget()
    w.field_type = pymupdf.PDF_WIDGET_TYPE_COMBOBOX
    w.field_name = "combo_edit"
    w.choice_values = ["Alpha", "Beta"]
    w.field_value = "Alpha"
    w.field_flags = getattr(pymupdf, "PDF_CH_FIELD_IS_EDIT", 1 << 18)
    w.rect = pymupdf.Rect(50, 80, 220, 110)
    pg.add_widget(w)
    raw = doc.tobytes()
    doc.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.open_pdf_bytes(raw, "combo_esc.pdf")
    pw0 = tab.page_widgets[0]

    pt = pw0._to_display_pt(100.0, 95.0).toPoint()
    QTest.mouseClick(pw0, Qt.LeftButton, Qt.NoModifier, pt)
    cb = pw0.findChild(QComboBox)
    assert cb is not None and cb.isEditable()
    cb.lineEdit().setText("SHOULD_NOT_COMMIT")
    QTest.keyClick(cb.lineEdit(), Qt.Key_Escape)
    assert pw0._active_form_editor is None
    assert (0, 0) not in tab.engine.form_values


def test_organizer_delete_shortcut_and_copy_rotation_label(qtbot):
    from PySide6.QtGui import QShortcut
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import OrganizerDialog

    dlg = OrganizerDialog(create_sample_pdf_bytes())
    qtbot.addWidget(dlg)
    dlg.show()
    init_count = dlg.grid.count()
    assert init_count >= 2

    dlg.grid.setCurrentRow(0)
    dlg.grid.item(0).setSelected(True)
    dlg._duplicate()
    assert dlg.grid.count() == init_count + 1
    assert dlg.grid.item(1).text() == "Page 1 (Copy)"

    dlg.grid.clearSelection()
    dlg.grid.item(1).setSelected(True)
    dlg._rotate(90)
    assert dlg.grid.item(1).text() == "Page 1 (Copy) (90°)"

    del_sc = [sc for sc in dlg.grid.findChildren(QShortcut) if sc.key().toString() in ("Del", "Delete")]
    assert len(del_sc) == 1
    del_sc[0].activated.emit()
    assert dlg.grid.count() == init_count
    dlg.close()


def test_sticky_note_hit_and_erase_across_low_zoom(qtbot):
    from app.core.models import StickyNote

    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.load_sample_pdf()
    pw0 = tab.page_widgets[0]
    win.set_zoom_mode("25%")
    nt = StickyNote(page_idx=0, x=200.0, y=220.0, text="Zoomed note")
    tab.engine.sticky_notes[0] = [nt]

    # At 25% zoom, 8 screen pixels right of icon center is 32 PDF points away — must still hit & erase
    hit_x = nt.x + (8.0 / max(0.25, pw0.zoom))
    assert pw0._find_sticky_note_at(hit_x, nt.y) is nt
    pw0._erase_at(hit_x, nt.y)
    assert tab.engine.sticky_notes[0] == []


def test_ctrl_tab_cycles_open_document_tabs(qtbot):
    from PySide6.QtGui import QShortcut

    win = MainWindow()
    qtbot.addWidget(win)
    t0 = win.load_sample_pdf()
    t1 = win.new_blank_pdf()
    t2 = win.new_blank_pdf()
    assert win.tabs.count() == 3
    assert win.current_tab() is t2

    sc_next = [sc for sc in win.findChildren(QShortcut) if sc.key().toString() == "Ctrl+Tab"]
    sc_prev = [sc for sc in win.findChildren(QShortcut) if sc.key().toString() == "Ctrl+Shift+Tab"]
    assert len(sc_next) == 1 and len(sc_prev) == 1

    sc_next[0].activated.emit()
    assert win.current_tab() is t0
    sc_next[0].activated.emit()
    assert win.current_tab() is t1
    sc_prev[0].activated.emit()
    assert win.current_tab() is t0
    sc_prev[0].activated.emit()
    assert win.current_tab() is t2


def test_signature_dialog_delete_selected_saved_persists(qtbot):
    from app.ui.dialogs import SignatureDialog

    SignatureDialog._SAVED_SIGNATURES.clear()
    for name in ("Signer One", "Signer Two"):
        dlg = SignatureDialog()
        qtbot.addWidget(dlg)
        dlg.tabs.setCurrentIndex(1)
        dlg.type_input.setText(name)
        dlg._on_accept()
    assert len(SignatureDialog._SAVED_SIGNATURES) == 2

    dlg_m = SignatureDialog()
    qtbot.addWidget(dlg_m)
    dlg_m.tabs.setCurrentIndex(3)
    dlg_m.saved_list.setCurrentRow(0)
    dlg_m.btn_delete_saved.click()
    assert dlg_m.saved_list.count() == 1
    assert "Signer One" in dlg_m.saved_list.item(0).text()

    # Reload from QSettings to confirm partial deletion persisted
    SignatureDialog._SAVED_SIGNATURES.clear()
    dlg_r = SignatureDialog()
    qtbot.addWidget(dlg_r)
    assert dlg_r.saved_list.count() == 1
    assert "Signer One" in dlg_r.saved_list.item(0).text()
    dlg_r._clear_saved()


def test_find_replace_dialog_f3_shift_f3_shortcuts(qtbot):
    from PySide6.QtGui import QShortcut

    doc = pymupdf.open()
    pg = doc.new_page(width=595, height=400)
    pg.insert_htmlbox((48, 60, 520, 140), '<p style="font-size:12pt;">match one, match two, match three</p>')
    pdf_bytes = doc.tobytes()
    doc.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.open_pdf_bytes(pdf_bytes, "fr_shortcuts.pdf")
    fr = win.open_find_replace_dialog()
    assert fr is not None
    fr.find_input.setText("match")

    sc_f3 = [sc for sc in fr.findChildren(QShortcut) if sc.key().toString() == "F3"]
    sc_prev = [sc for sc in fr.findChildren(QShortcut) if sc.key().toString() == "Shift+F3"]
    assert len(sc_f3) == 1 and len(sc_prev) == 1

    sc_f3[0].activated.emit()
    assert tab.search_idx == 0 and fr.lbl_status.text() == "Match 1 of 3"
    sc_f3[0].activated.emit()
    assert tab.search_idx == 1 and fr.lbl_status.text() == "Match 2 of 3"
    sc_prev[0].activated.emit()
    assert tab.search_idx == 0 and fr.lbl_status.text() == "Match 1 of 3"
    sc_prev[0].activated.emit()
    assert tab.search_idx == 2 and fr.lbl_status.text() == "Match 3 of 3"
    fr.close()


def test_shift_resize_locks_aspect_ratio_for_images_and_shapes(qtbot):
    from app.core.models import ShapeItem, StampItem

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.new_blank_pdf()
    pw0 = tab.page_widgets[0]

    # 2:1 image stamp resized horizontally with Shift keeps 2:1 aspect ratio
    stp = StampItem(page_idx=0, kind="image", rect=(50.0, 50.0, 150.0, 100.0))
    tab.engine.stamps[0] = [stp]
    pw0.selected_item = stp
    grab = pw0._to_display_pt(150.0, 100.0).toPoint()
    move_to = pw0._to_display_pt(250.0, 102.0).toPoint()
    QTest.mousePress(pw0, Qt.LeftButton, Qt.ShiftModifier, grab)
    QTest.mouseMove(pw0, move_to)
    # Use direct sendEvent with ShiftModifier for deterministic modifier check
    from PySide6.QtGui import QMouseEvent
    ev = QMouseEvent(
        QMouseEvent.MouseMove,
        QPointF(move_to),
        pw0.mapToGlobal(move_to),
        Qt.NoButton,
        Qt.LeftButton,
        Qt.ShiftModifier,
    )
    QApplication.sendEvent(pw0, ev)
    QTest.mouseRelease(pw0, Qt.LeftButton, Qt.ShiftModifier, move_to)
    w = stp.rect[2] - stp.rect[0]
    h = stp.rect[3] - stp.rect[1]
    assert abs((w / h) - 2.0) < 0.08

    # Square shape resized vertically with Shift keeps 1:1 aspect ratio
    sh = ShapeItem(page_idx=0, shape_type="rect", rect=(60.0, 180.0, 140.0, 260.0))
    tab.engine.shapes[0] = [sh]
    pw0.selected_item = sh
    grab_s = pw0._to_display_pt(140.0, 260.0).toPoint()
    move_s = pw0._to_display_pt(145.0, 320.0).toPoint()
    QTest.mousePress(pw0, Qt.LeftButton, Qt.ShiftModifier, grab_s)
    ev2 = QMouseEvent(
        QMouseEvent.MouseMove,
        QPointF(move_s),
        pw0.mapToGlobal(move_s),
        Qt.NoButton,
        Qt.LeftButton,
        Qt.ShiftModifier,
    )
    QApplication.sendEvent(pw0, ev2)
    QTest.mouseRelease(pw0, Qt.LeftButton, Qt.ShiftModifier, move_s)
    sw = sh.rect[2] - sh.rect[0]
    sh_h = sh.rect[3] - sh.rect[1]
    assert abs(sw - sh_h) < 3.0


def test_ctrl_b_adds_bookmark_outside_editor_and_toggles_bold_in_editor(qtbot, monkeypatch):
    from PySide6.QtGui import QShortcut
    from PySide6.QtWidgets import QInputDialog

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    assert tab is not None

    sc_b = [sc for sc in win.findChildren(QShortcut) if sc.key().toString() == "Ctrl+B"]
    assert len(sc_b) == 1

    # Inside InPlaceTextEditor, Ctrl+B toggles bold instead of adding a bookmark
    win.set_mode("edit")
    pw0 = tab.page_widgets[0]
    blk = next(b for b in tab.engine.extract_text_blocks(0) if not b.is_bold)
    ed = pw0.open_editor_for_block(blk, is_new=False)
    ed.setFocus()
    before_bold = ed.current_format_state()["bold"]
    sc_b[0].activated.emit()
    assert ed.current_format_state()["bold"] is (not before_bold)
    assert tab.engine.custom_bookmarks == []
    pw0.cancel_active_editor()

    # Outside text inputs, Ctrl+B opens Add Bookmark for current page
    win.go_to_page(1)
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **kw: ("Shortcut Mark", True)))
    sc_b[0].activated.emit()
    assert tab.engine.custom_bookmarks == [("Shortcut Mark", 1)]


def test_split_dialog_live_range_validation_and_file_count(qtbot):
    from app.ui.dialogs import SplitDialog

    dlg = SplitDialog(10)
    qtbot.addWidget(dlg)

    assert "1-10" in dlg.lbl_range_status.text()

    dlg.ranges_input.setText("1-3, 5, 8-10")
    assert "3 PDF file(s)" in dlg.lbl_range_status.text()

    dlg.ranges_input.setText("1-99")
    assert "exceeds document total pages" in dlg.lbl_range_status.text().lower()

    dlg.ranges_input.setText("5-2")
    assert "invalid" in dlg.lbl_range_status.text().lower() or "start" in dlg.lbl_range_status.text().lower()

    dlg.rb_every_n.setChecked(True)
    dlg.every_n_spin.setValue(4)
    assert "3 PDF file(s)" in dlg.lbl_range_status.text()


def test_ribbon_page_input_ignores_non_numeric_text(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.load_sample_pdf()
    win.go_to_page(1)
    assert win.ribbon.page_input.text() == "2"

    for bad in ("abc", "-", "+"):
        win.ribbon.page_input.setText(bad)
        win.ribbon._commit_page_input()
        assert win.ribbon.page_input.text() == "2"
        assert win.current_tab().current_page == 1


def test_close_tab_releases_working_doc_and_undo_buffers(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.load_sample_pdf()
    assert tab is not None

    eng = tab.engine
    # Force cached working doc and undo entry creation before closing tab
    eng.invalidate_cache()
    _ = eng.get_page_render_revision(0)
    pw0 = tab.page_widgets[0]
    blk = eng.extract_text_blocks(0)[0]
    win.set_mode("edit")
    ed = pw0.open_editor_for_block(blk, is_new=False)
    ed.selectAll()
    QTest.keyClicks(ed, "Modified for cache test")
    pw0.commit_active_editor()
    _ = eng._get_preview_doc()
    assert eng._working_doc is not None
    assert len(tab.undo_stack) >= 1

    win._close_tab(0)
    assert win.tabs.count() == 0
    assert eng._working_doc is None
    assert eng._working_bytes_cache is None
    assert tab.undo_stack == []
    assert tab.redo_stack == []


def test_pdf_print_dialog_live_range_status_and_system_all_pages(qtbot, monkeypatch):
    from PySide6.QtPrintSupport import QPrintDialog, QPrinter
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import PdfPrintDialog

    sample = create_sample_pdf_bytes()
    dlg = PdfPrintDialog(sample, current_page_zero=1, doc_name="sample.pdf")
    qtbot.addWidget(dlg)
    try:
        assert "All 2 page(s)" in dlg.lbl_range_status.text()

        dlg.rb_current.setChecked(True)
        assert "page 2 of 2" in dlg.lbl_range_status.text().lower()

        dlg.rb_custom.setChecked(True)
        dlg.range_input.setText("1-2")
        assert "2 page(s)" in dlg.lbl_range_status.text()

        dlg.range_input.setText("1-99")
        assert "exceeds document total pages" in dlg.lbl_range_status.text().lower()

        dlg.range_input.setText("1")
        monkeypatch.setattr(QPrintDialog, "exec", lambda self: (self.printer().setPrintRange(QPrinter.AllPages), 1)[1])
        dlg._on_system_dialog()
        assert dlg.rb_all.isChecked()
        assert "All 2 page(s)" in dlg.lbl_range_status.text()
    finally:
        dlg.close_doc()


def test_in_place_editor_multi_paragraph_single_align_preserves_block_align(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.load_sample_pdf()
    assert tab is not None

    win.set_mode("edit")
    pw0 = tab.page_widgets[0]
    blk = tab.engine.extract_text_blocks(0)[0]
    ed = pw0.open_editor_for_block(blk, is_new=False)
    ed.setFocus()
    ed.selectAll()
    QTest.keyClicks(ed, "First line")
    QTest.keyClick(ed, Qt.Key_Return)
    QTest.keyClicks(ed, "Second line")

    assert ed.document().blockCount() == 2
    assert ed.pdf_block.align == "left"

    # Aligning only the second paragraph without selecting all must not claim whole-block alignment
    ed.set_alignment("center")
    assert ed.pdf_block.align == "left"
    assert ed.current_format_state()["align"] == "center"

    # Selecting all across both paragraphs and aligning updates whole-block alignment metadata
    ed.selectAll()
    ed.set_alignment("right")
    assert ed.pdf_block.align == "right"
    pw0.cancel_active_editor()


def test_replace_tab_document_releases_old_engine_cache(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.load_sample_pdf()
    assert tab is not None

    old_eng = tab.engine
    _ = old_eng._get_preview_doc()
    assert old_eng._working_doc is not None

    win._on_tool_action("insert_blank", {})
    assert tab.engine is not old_eng
    assert old_eng._working_doc is None
    assert old_eng._working_bytes_cache is None


def test_export_actions_append_missing_default_extensions(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from app.ui.dialogs import ProtectDialog

    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.load_sample_pdf()
    assert tab is not None

    # 1. export_png without extension respects selected JPEG or PNG filter
    img_base = str(tmp_path / "page_export")
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        staticmethod(lambda *a, **kw: (img_base, "JPEG Image (*.jpg *.jpeg)")),
    )
    win._on_tool_action("export_png", {})
    jpg_out = tmp_path / "page_export.jpg"
    assert jpg_out.exists()
    assert jpg_out.read_bytes().startswith(b"\xff\xd8\xff")

    # 2. export_text without extension appends .txt
    txt_base = str(tmp_path / "notes_dump")
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        staticmethod(lambda *a, **kw: (txt_base, "Text Files (*.txt)")),
    )
    win._on_tool_action("export_text", {})
    txt_out = tmp_path / "notes_dump.txt"
    assert txt_out.exists()
    assert "Page 1" in txt_out.read_text(encoding="utf-8")

    # 3. open_protect without extension appends .pdf
    enc_base = str(tmp_path / "secured_doc")
    monkeypatch.setattr(ProtectDialog, "exec", lambda self: (self.pw1.setText("Secret12!"), self.pw2.setText("Secret12!"), 1)[2])
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        staticmethod(lambda *a, **kw: (enc_base, "PDF Files (*.pdf)")),
    )
    win._on_tool_action("open_protect", {})
    pdf_out = tmp_path / "secured_doc.pdf"
    assert pdf_out.exists()
    assert pdf_out.read_bytes().startswith(b"%PDF")


def test_floating_bar_light_text_color_button_stays_high_contrast(qtbot):
    from app.ui.floating_bar import FloatingFormatBar

    fb = FloatingFormatBar()
    qtbot.addWidget(fb)
    fb.show()

    fb.set_color_preview("#ffffff")
    assert "#334155" in fb.btn_color.styleSheet()
    assert "#ffffff" in fb.btn_color.styleSheet()
    img_light = fb.btn_color.grab().toImage()
    assert any(
        img_light.pixelColor(x, y).lightness() < 100
        for x in range(img_light.width())
        for y in range(img_light.height())
    )

    fb.set_color_preview("#1e293b")
    assert "#334155" not in fb.btn_color.styleSheet()
    assert "#1e293b" in fb.btn_color.styleSheet()


def test_merge_dialog_displays_page_counts_and_skips_encrypted_or_corrupt(qtbot, tmp_path):
    from app.core.document_ops import encrypt_pdf_aes256
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import MergeDialog

    sample = create_sample_pdf_bytes()
    good_pdf = tmp_path / "good.pdf"
    good_pdf.write_bytes(sample)

    enc_pdf = tmp_path / "locked.pdf"
    enc_pdf.write_bytes(encrypt_pdf_aes256(sample, "Secret123!"))

    bad_pdf = tmp_path / "corrupt.pdf"
    bad_pdf.write_bytes(b"not a pdf")

    dlg = MergeDialog(current_name="current.pdf", current_page_count=3)
    qtbot.addWidget(dlg)

    skipped = dlg.add_file_paths([str(good_pdf), str(enc_pdf), str(bad_pdf)], show_warnings=False)
    assert len(skipped) == 2
    assert {fp for fp, _ in skipped} == {str(enc_pdf), str(bad_pdf)}
    assert dlg.file_paths == [str(good_pdf)]
    assert "good.pdf (2 pages)" in dlg.list_widget.item(0).text()
    assert "2 document(s) (5 total page(s))" in dlg.lbl_summary.text()

    dlg.chk_include_current.setChecked(False)
    assert "1 document(s) (2 total page(s))" in dlg.lbl_summary.text()

    dlg.list_widget.setCurrentRow(0)
    dlg._remove_selected()
    assert dlg.file_paths == []
    assert "Add one or more PDF files" in dlg.lbl_summary.text()


def test_ampersand_in_filename_escaped_in_tab_and_recent_menus(qtbot, tmp_path):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QPushButton
    from app.core.pdf_engine import create_sample_pdf_bytes

    settings = QSettings("Personal", "Personal PDF Suite")
    prev_recent = settings.value("recentFiles", [])
    try:
        sub = tmp_path / "R&D"
        sub.mkdir()
        pdf_path = sub / "Q&A_Report.pdf"
        pdf_path.write_bytes(create_sample_pdf_bytes())

        win = MainWindow()
        qtbot.addWidget(win)
        tab = win.open_pdf_path(str(pdf_path))
        assert tab is not None
        assert win.tabs.tabText(0) == "Q&&A_Report.pdf"
        win._set_tab_dirty(tab, True)
        assert win.tabs.tabText(0) == "* Q&&A_Report.pdf"

        recent_acts = [a for a in win.ribbon.recent_menu.actions() if "Q&&A_Report.pdf" in a.text()]
        assert len(recent_acts) == 1
        assert "R&&D" in recent_acts[0].text()

        recent_btns = [
            b
            for b in win._welcome_recent_group.findChildren(QPushButton)
            if b.text() == "Q&&A_Report.pdf"
        ]
        assert len(recent_btns) == 1
        assert recent_btns[0].toolTip() == str(pdf_path)
    finally:
        settings.setValue("recentFiles", prev_recent)


def test_organizer_ctrl_d_select_all_and_engine_cache_release(qtbot):
    from PySide6.QtGui import QShortcut
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import OrganizerDialog

    dlg = OrganizerDialog(create_sample_pdf_bytes())
    qtbot.addWidget(dlg)
    assert dlg._engine._working_doc is None
    assert dlg.grid.count() == 2

    sc_dup = [sc for sc in dlg.grid.findChildren(QShortcut) if sc.key().toString() == "Ctrl+D"]
    sc_all = [sc for sc in dlg.grid.findChildren(QShortcut) if sc.key().toString() == "Ctrl+A"]
    assert len(sc_dup) == 1 and len(sc_all) == 1

    dlg.grid.item(0).setSelected(True)
    sc_dup[0].activated.emit()
    assert dlg.grid.count() == 3
    assert "Copy" in dlg.grid.item(1).text()

    sc_all[0].activated.emit()
    assert len(dlg.grid.selectedItems()) == 3


def test_ctrl_plus_and_ctrl_2_zoom_shortcuts(qtbot):
    from PySide6.QtGui import QShortcut

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    assert tab is not None

    win.set_zoom_mode("100%")
    assert abs(tab.zoom - 1.0) < 1e-4

    sc_plus = [sc for sc in win.findChildren(QShortcut) if sc.key().toString() == "Ctrl++"]
    sc_fit_page = [sc for sc in win.findChildren(QShortcut) if sc.key().toString() == "Ctrl+2"]
    assert len(sc_plus) == 1 and len(sc_fit_page) == 1

    sc_plus[0].activated.emit()
    assert tab.zoom > 1.1

    sc_fit_page[0].activated.emit()
    assert tab.zoom_mode == "Fit Page"
    assert win.ribbon.btn_zoom_mode.text() == "Fit Page"


def test_sidebar_outline_delete_key_removes_custom_bookmark_with_undo(qtbot, monkeypatch):
    from PySide6.QtGui import QShortcut
    from PySide6.QtWidgets import QInputDialog

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    assert tab is not None

    win._toggle_sidebar_tab(1)
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **kw: ("Key Bookmark", True)))
    win.sidebar._on_add_bookmark()
    assert tab.engine.custom_bookmarks == [("Key Bookmark", 0)]
    assert win.sidebar.outline_list.count() >= 1

    win.sidebar.outline_list.setCurrentRow(0)
    sc_del = [
        sc
        for sc in win.sidebar.outline_list.findChildren(QShortcut)
        if sc.key().toString() in ("Del", "Delete")
    ]
    assert len(sc_del) == 1
    sc_del[0].activated.emit()
    assert tab.engine.custom_bookmarks == []

    win.undo()
    assert tab.engine.custom_bookmarks == [("Key Bookmark", 0)]
    win.redo()
    assert tab.engine.custom_bookmarks == []


def test_metadata_dialog_no_op_does_not_mark_dirty_or_push_undo(qtbot, monkeypatch):
    from app.core.document_ops import get_metadata
    from app.ui.dialogs import MetadataDialog

    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.load_sample_pdf()
    assert tab is not None
    assert not tab.dirty
    assert tab.undo_stack == []
    rev_before = tab.engine._base_revision

    # Accepting unchanged metadata leaves tab clean and undo stack empty
    monkeypatch.setattr(MetadataDialog, "exec", lambda self: 1)
    win.open_metadata_dialog()
    assert not tab.dirty
    assert tab.undo_stack == []
    assert tab.engine._base_revision == rev_before

    # Changing a metadata field marks dirty and supports Undo
    monkeypatch.setattr(
        MetadataDialog,
        "exec",
        lambda self: (self.title.setText("Edited Title"), 1)[1],
    )
    win.open_metadata_dialog()
    assert tab.dirty
    assert len(tab.undo_stack) == 1
    assert get_metadata(tab.engine.base_pdf_bytes)["title"] == "Edited Title"

    win.undo()
    assert get_metadata(tab.engine.base_pdf_bytes)["title"] != "Edited Title"


def test_signature_dialog_threshold_controls_track_remove_bg(qtbot):
    from app.ui.dialogs import SignatureDialog

    dlg = SignatureDialog()
    qtbot.addWidget(dlg)
    dlg.tabs.setCurrentIndex(2)

    assert dlg.chk_rm_bg.isChecked()
    assert dlg.slider_thresh.isEnabled()
    assert dlg.lbl_thresh_val.isEnabled()
    assert dlg.lbl_thresh_val.text() == "215"

    dlg.slider_thresh.setValue(180)
    assert dlg.lbl_thresh_val.text() == "180"

    dlg.chk_rm_bg.setChecked(False)
    assert not dlg.slider_thresh.isEnabled()
    assert not dlg.lbl_thresh_val.isEnabled()

    dlg.chk_rm_bg.setChecked(True)
    assert dlg.slider_thresh.isEnabled()
    assert dlg.lbl_thresh_val.isEnabled()


def test_find_replace_dialog_clears_stale_status_and_handles_empty_query(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.load_sample_pdf()

    dlg = win.open_find_replace_dialog()
    assert dlg is not None

    dlg.find_input.setText("Vector")
    dlg.btn_find.click()
    assert "Match" in dlg.lbl_status.text()

    # Changing search query or toggling options clears stale status text
    dlg.find_input.setText("")
    assert dlg.lbl_status.text() == ""

    # Submitting an empty/whitespace query shows a helpful prompt instead of failing silently
    dlg.btn_find.click()
    assert dlg.lbl_status.text() == "Enter text to find"

    dlg.find_input.setText("Vector")
    dlg.btn_find.click()
    assert "Match" in dlg.lbl_status.text()
    dlg.chk_case.setChecked(True)
    assert dlg.lbl_status.text() == ""


def test_sidebar_annot_list_delete_key_removes_unlocked_and_skips_locked(qtbot):
    from PySide6.QtGui import QShortcut
    from app.core.models import StickyNote

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    assert tab is not None

    n_locked = StickyNote(page_idx=0, x=80.0, y=80.0, text="Locked note", locked=True)
    n_free = StickyNote(page_idx=0, x=140.0, y=140.0, text="Removable note", locked=False)
    tab.engine.sticky_notes[0] = [n_locked, n_free]
    win._toggle_sidebar_tab(2)
    win.sidebar.refresh_annotations()
    assert win.sidebar.annot_list.count() == 2

    sc_del = [
        sc
        for sc in win.sidebar.annot_list.findChildren(QShortcut)
        if sc.key().toString() in ("Del", "Delete")
    ]
    assert len(sc_del) == 1

    # Row 0 is locked -> Delete key does nothing
    win.sidebar.annot_list.setCurrentRow(0)
    sc_del[0].activated.emit()
    assert len(tab.engine.sticky_notes[0]) == 2

    # Row 1 is unlocked -> Delete key removes it with Undo/Redo support
    win.sidebar.annot_list.setCurrentRow(1)
    sc_del[0].activated.emit()
    assert tab.engine.sticky_notes[0] == [n_locked]

    win.undo()
    assert tab.engine.sticky_notes[0] == [n_locked, n_free]


def test_protect_dialog_show_password_and_live_match_status(qtbot):
    from PySide6.QtWidgets import QLineEdit
    from app.ui.dialogs import ProtectDialog

    dlg = ProtectDialog()
    qtbot.addWidget(dlg)

    assert dlg.pw1.echoMode() == QLineEdit.Password
    assert dlg.pw2.echoMode() == QLineEdit.Password
    assert "Enter a password" in dlg.lbl_match_status.text()

    dlg.chk_show_pw.setChecked(True)
    assert dlg.pw1.echoMode() == QLineEdit.Normal
    assert dlg.pw2.echoMode() == QLineEdit.Normal

    dlg.pw1.setText("Secret12!")
    assert "Confirm" in dlg.lbl_match_status.text()

    dlg.pw2.setText("Different")
    assert "do not match" in dlg.lbl_match_status.text().lower()

    dlg.pw2.setText("Secret12!")
    assert "Passwords match." == dlg.lbl_match_status.text()


def test_ctrl_a_selects_all_page_text_and_respects_focused_editor(qtbot):
    from PySide6.QtGui import QShortcut
    from PySide6.QtWidgets import QApplication

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    assert tab is not None

    sc_a = [sc for sc in win.findChildren(QShortcut) if sc.key().toString() == "Ctrl+A"]
    assert len(sc_a) == 1

    # 1. Outside text inputs, Ctrl+A selects all words on current page and Ctrl+C copies them
    win.go_to_page(1)
    sc_a[0].activated.emit()
    pw1 = tab.page_widgets[1]
    assert len(pw1.get_selected_quads()) > 0
    assert "Page 2" in pw1.get_selected_text()
    win._shortcut_copy()
    assert "Page 2" in QApplication.clipboard().text()

    # 2. Inside focused InPlaceTextEditor, Ctrl+A selects editor text without changing page 1 selection
    win.set_mode("edit")
    pw0 = tab.page_widgets[0]
    blk = tab.engine.extract_text_blocks(0)[0]
    ed = pw0.open_editor_for_block(blk, is_new=False)
    ed.setFocus()
    sc_a[0].activated.emit()
    assert ed.textCursor().selectedText().strip() != ""
    pw0.cancel_active_editor()


def test_theme_stylesheet_defines_disabled_control_rules():
    from app.ui.theme import build_stylesheet

    for is_dark in (False, True):
        css = build_stylesheet(dark=is_dark)
        assert "QPushButton#PillBtn:disabled" in css
        assert "QPushButton#PrimaryBtn:disabled" in css
        assert "QLineEdit:disabled" in css
        assert "QSlider::handle:horizontal:disabled" in css


def test_ribbon_action_buttons_track_open_tab_and_undo_redo_state(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)

    # Welcome screen: no active PDF -> Save, Print, Undo, Redo disabled; Open stays enabled
    assert win.ribbon.btn_open.isEnabled()
    assert not win.ribbon.btn_save.isEnabled()
    assert not win.ribbon.btn_print.isEnabled()
    assert not win.ribbon.btn_undo.isEnabled()
    assert not win.ribbon.btn_redo.isEnabled()

    tab = win.load_sample_pdf()
    assert tab is not None
    assert win.ribbon.btn_save.isEnabled()
    assert win.ribbon.btn_print.isEnabled()
    assert not win.ribbon.btn_undo.isEnabled()
    assert not win.ribbon.btn_redo.isEnabled()

    win._on_tool_action("place_stamp", {"label": "APPROVED"})
    assert win.ribbon.btn_undo.isEnabled()
    assert not win.ribbon.btn_redo.isEnabled()

    win.undo()
    assert not win.ribbon.btn_undo.isEnabled()
    assert win.ribbon.btn_redo.isEnabled()

    win.redo()
    assert win.ribbon.btn_undo.isEnabled()
    assert not win.ribbon.btn_redo.isEnabled()

    win._close_tab(0)
    assert not win.ribbon.btn_save.isEnabled()
    assert not win.ribbon.btn_print.isEnabled()
    assert not win.ribbon.btn_undo.isEnabled()
    assert not win.ribbon.btn_redo.isEnabled()


def test_pdf_print_dialog_preview_buttons_track_page_bounds(qtbot):
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import PdfPrintDialog

    dlg = PdfPrintDialog(create_sample_pdf_bytes(), current_page_zero=0, doc_name="sample.pdf")
    qtbot.addWidget(dlg)
    dlg.show()
    QApplication.processEvents()
    try:
        # 2-page sample starts at page 1 of 2: Prev disabled, Next enabled
        assert dlg.preview.pageCount() == 2
        assert dlg.preview.currentPage() == 1
        assert not dlg.btn_prev_p.isEnabled()
        assert dlg.btn_next_p.isEnabled()

        dlg._step_preview_page(1)
        assert dlg.preview.currentPage() == 2
        assert dlg.btn_prev_p.isEnabled()
        assert not dlg.btn_next_p.isEnabled()

        # Switching to Current Page yields a 1-page preview with both navigation buttons disabled
        dlg.rb_current.setChecked(True)
        QApplication.processEvents()
        assert dlg.preview.pageCount() == 1
        assert not dlg.btn_prev_p.isEnabled()
        assert not dlg.btn_next_p.isEnabled()
    finally:
        dlg.close_doc()


def test_find_replace_dialog_clears_status_on_tab_switch(qtbot, tmp_path):
    from app.core.pdf_engine import create_sample_pdf_bytes

    p2 = tmp_path / "second.pdf"
    p2.write_bytes(create_sample_pdf_bytes())

    win = MainWindow()
    qtbot.addWidget(win)
    tab0 = win.load_sample_pdf()
    tab1 = win.open_pdf_path(str(p2))
    assert tab0 is not None and tab1 is not None
    assert win.tabs.count() == 2

    dlg = win.open_find_replace_dialog()
    assert dlg is not None
    dlg.find_input.setText("Vector")
    dlg.btn_find.click()
    assert "Match" in dlg.lbl_status.text()

    # Switching tabs clears stale match status from the previously active document
    win.tabs.setCurrentIndex(0)
    assert win.current_tab() is tab0
    assert dlg.lbl_status.text() == ""

    # Closing remaining tabs back to the welcome screen also clears any active status
    dlg.btn_find.click()
    assert "Match" in dlg.lbl_status.text()
    win._close_tab(1)
    win._close_tab(0)
    assert dlg.lbl_status.text() == ""


def test_organizer_reverse_order_and_live_status_label(qtbot):
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import OrganizerDialog

    dlg = OrganizerDialog(create_sample_pdf_bytes())
    qtbot.addWidget(dlg)
    assert dlg.lbl_status.text() == "2 page(s)"
    assert dlg.btn_reverse.isEnabled()

    dlg.grid.item(0).setSelected(True)
    assert dlg.lbl_status.text() == "2 page(s) • 1 selected"

    dlg._rotate(90)
    dlg.btn_reverse.click()
    ops = dlg.get_operations()
    assert [(op.original_index, op.rotation_delta) for op in ops] == [(1, 0), (0, 90)]
    assert dlg.grid.item(1).isSelected()

    dlg._insert_blank()
    assert dlg.lbl_status.text() == "3 page(s) • 1 selected"

    # Deleting down to 1 page disables Reverse
    dlg.grid.clearSelection()
    dlg.grid.item(0).setSelected(True)
    dlg.grid.item(2).setSelected(True)
    dlg._delete()
    assert dlg.lbl_status.text() == "1 page(s)"
    assert not dlg.btn_reverse.isEnabled()


def test_merge_dialog_action_buttons_track_selection_bounds(qtbot, tmp_path):
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import MergeDialog

    p1 = tmp_path / "one.pdf"
    p2 = tmp_path / "two.pdf"
    p1.write_bytes(create_sample_pdf_bytes())
    p2.write_bytes(create_sample_pdf_bytes())

    dlg = MergeDialog(current_name=None)
    qtbot.addWidget(dlg)
    assert not dlg.btn_up.isEnabled()
    assert not dlg.btn_down.isEnabled()
    assert not dlg.btn_rm.isEnabled()

    dlg.add_file_paths([str(p1), str(p2)], show_warnings=False)
    dlg.list_widget.setCurrentRow(0)
    assert not dlg.btn_up.isEnabled()
    assert dlg.btn_down.isEnabled()
    assert dlg.btn_rm.isEnabled()

    dlg.btn_down.click()
    assert dlg.list_widget.currentRow() == 1
    assert dlg.btn_up.isEnabled()
    assert not dlg.btn_down.isEnabled()
    assert dlg.btn_rm.isEnabled()

    dlg.btn_rm.click()
    assert dlg.list_widget.count() == 1
    assert not dlg.btn_up.isEnabled()
    assert not dlg.btn_down.isEnabled()
    assert dlg.btn_rm.isEnabled()

    dlg.btn_rm.click()
    assert dlg.list_widget.count() == 0
    assert not dlg.btn_up.isEnabled()
    assert not dlg.btn_down.isEnabled()
    assert not dlg.btn_rm.isEnabled()


def test_bates_dialog_live_preview_updates_with_inputs(qtbot):
    from app.ui.dialogs import BatesDialog

    dlg = BatesDialog(total_pages=5)
    qtbot.addWidget(dlg)
    assert dlg.lbl_preview.text() == "Page 1 of 5"

    dlg.prefix.setText("EXH-")
    dlg.start.setValue(10)
    assert dlg.lbl_preview.text() == "EXH- Page 10 of 14"

    dlg.fmt.setCurrentText("Doc {page}/{total}")
    assert dlg.lbl_preview.text() == "EXH- Doc 10/14"

    dlg.prefix.setText("   ")
    assert dlg.lbl_preview.text() == "Doc 10/14"


def test_find_replace_dialog_find_prev_button_steps_backward(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.load_sample_pdf()
    assert tab is not None

    dlg = win.open_find_replace_dialog()
    assert dlg is not None
    dlg.find_input.setText("a")
    dlg.btn_find.click()
    total = len(tab.search_hits)
    assert total >= 2
    assert dlg.lbl_status.text() == f"Match 1 of {total}"

    # Clicking Find Prev wraps backward to the last match, then steps to total - 1
    dlg.btn_find_prev.click()
    assert dlg.lbl_status.text() == f"Match {total} of {total}"
    dlg.btn_find_prev.click()
    assert dlg.lbl_status.text() == f"Match {total - 1} of {total}"


def test_sidebar_action_buttons_sync_with_open_and_locked_documents(qtbot):
    from app.core.document_ops import encrypt_pdf_aes256
    from app.core.pdf_engine import PDFDocumentEngine, create_sample_pdf_bytes

    win = MainWindow()
    qtbot.addWidget(win)
    assert not win.sidebar.btn_add_bookmark.isEnabled()
    assert not win.sidebar.btn_refresh_annots.isEnabled()

    locked = PDFDocumentEngine(encrypt_pdf_aes256(create_sample_pdf_bytes(), "pw"), "locked.pdf")
    win.sidebar.set_engine(locked)
    assert locked.needs_password
    assert not win.sidebar.btn_add_bookmark.isEnabled()
    assert not win.sidebar.btn_refresh_annots.isEnabled()

    win.load_sample_pdf()
    assert win.sidebar.btn_add_bookmark.isEnabled()
    assert win.sidebar.btn_refresh_annots.isEnabled()

    win._close_tab(0)
    assert not win.sidebar.btn_add_bookmark.isEnabled()
    assert not win.sidebar.btn_refresh_annots.isEnabled()


def test_ribbon_view_and_search_controls_disable_without_document(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    controls = (
        win.ribbon.page_input,
        win.ribbon.btn_zoom_out,
        win.ribbon.btn_zoom_mode,
        win.ribbon.btn_zoom_in,
        win.ribbon.btn_rotate,
        win.ribbon.search_input,
        win.ribbon.btn_search_prev,
        win.ribbon.btn_search_next,
    )
    assert all(not w.isEnabled() for w in controls)

    win.load_sample_pdf()
    assert all(w.isEnabled() for w in controls)

    win._close_tab(0)
    assert all(not w.isEnabled() for w in controls)


def test_in_place_editor_handles_short_hex_contrast_and_background(qtbot):
    from app.core.models import TextBlock
    from app.ui.text_editor import InPlaceTextEditor

    blk_white = TextBlock(
        block_id="blk_white",
        page_idx=0,
        rect=(40.0, 40.0, 220.0, 70.0),
        plain_text="Light text",
        html='<p style="color:#fff;">Light text</p>',
        font_family="Arial",
        font_size=12.0,
        color_hex="#fff",
        is_bold=False,
        is_italic=False,
    )
    ed_white = InPlaceTextEditor(blk_white, zoom=1.0)
    qtbot.addWidget(ed_white)
    assert "background-color: #333333;" in ed_white.styleSheet()

    blk_bg = TextBlock(
        block_id="blk_bg",
        page_idx=0,
        rect=(40.0, 40.0, 220.0, 70.0),
        plain_text="Dark chip",
        html='<p style="background-color:#123;color:#fff;">Dark chip</p>',
        font_family="Arial",
        font_size=12.0,
        color_hex="#fff",
        is_bold=False,
        is_italic=False,
    )
    ed_bg = InPlaceTextEditor(blk_bg, zoom=1.0)
    qtbot.addWidget(ed_bg)
    assert "background-color: #123;" in ed_bg.styleSheet()


def test_open_status_message_pluralizes_page_count(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.new_blank_pdf()
    assert win.status_bar.currentMessage() == "Opened Untitled.pdf (1 page)"
    win.load_sample_pdf()
    assert win.status_bar.currentMessage() == "Opened Sample_Document.pdf (2 pages)"


def test_left_rail_copy_disables_without_document(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    assert not win.left_rail.btn_copy.isEnabled()

    win.load_sample_pdf()
    assert win.left_rail.btn_copy.isEnabled()

    win._close_tab(0)
    assert not win.left_rail.btn_copy.isEnabled()


def test_signature_pad_undo_and_clear_buttons_track_strokes(qtbot):
    from app.ui.dialogs import SignatureDialog

    dlg = SignatureDialog()
    qtbot.addWidget(dlg)
    assert not dlg.btn_undo_stroke.isEnabled()
    assert not dlg.btn_clear_pad.isEnabled()

    # Draw two strokes on the pad
    QTest.mousePress(dlg.pad, Qt.LeftButton, Qt.NoModifier, QPoint(20, 40))
    QTest.mouseRelease(dlg.pad, Qt.LeftButton, Qt.NoModifier, QPoint(60, 50))
    assert dlg.btn_undo_stroke.isEnabled()
    assert dlg.btn_clear_pad.isEnabled()

    QTest.mousePress(dlg.pad, Qt.LeftButton, Qt.NoModifier, QPoint(80, 40))
    QTest.mouseRelease(dlg.pad, Qt.LeftButton, Qt.NoModifier, QPoint(120, 55))
    dlg.btn_undo_stroke.click()
    assert dlg.btn_undo_stroke.isEnabled()
    assert dlg.btn_clear_pad.isEnabled()

    dlg.btn_clear_pad.click()
    assert not dlg.btn_undo_stroke.isEnabled()
    assert not dlg.btn_clear_pad.isEnabled()


def test_typed_signature_preview_keeps_placeholder_for_whitespace(qtbot):
    from app.ui.dialogs import SignatureDialog

    dlg = SignatureDialog()
    qtbot.addWidget(dlg)
    dlg.type_input.setText("   ")
    assert dlg.type_preview.text() == "Your Signature"
    dlg.type_input.setText("  Jane Doe  ")
    assert dlg.type_preview.text() == "Jane Doe"


def test_ctrl_r_and_ctrl_shift_r_rotate_view_shortcuts(qtbot):
    from PySide6.QtGui import QShortcut

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    assert tab is not None
    assert tab.rotation == 0

    sc_map = {sc.key().toString(): sc for sc in win.findChildren(QShortcut)}
    assert "Ctrl+R" in sc_map and "Ctrl+Shift+R" in sc_map

    sc_map["Ctrl+R"].activated.emit()
    assert tab.rotation == 90
    sc_map["Ctrl+Shift+R"].activated.emit()
    assert tab.rotation == 0
    sc_map["Ctrl+Shift+R"].activated.emit()
    assert tab.rotation == 270

    # Ignored when a text input inside the window holds focus
    win.ribbon.search_input.setFocus()
    QApplication.processEvents()
    sc_map["Ctrl+R"].activated.emit()
    assert tab.rotation == 270


def test_sidebar_outline_double_click_renames_custom_bookmark(qtbot, monkeypatch):
    from PySide6.QtWidgets import QInputDialog

    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.load_sample_pdf()
    assert tab is not None

    tab.engine.custom_bookmarks.append(("Draft", 0))
    win.sidebar.refresh_outline()
    item = win.sidebar.outline_list.item(0)
    assert item is not None and "Draft" in item.text()

    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **kw: ("Final", True))
    win.sidebar.outline_list.itemDoubleClicked.emit(item)
    assert tab.engine.custom_bookmarks == [("Final", 0)]
    assert "Final" in win.sidebar.outline_list.item(0).text()

    # Undo restores the previous bookmark title
    win.undo()
    assert tab.engine.custom_bookmarks == [("Draft", 0)]


def test_word_flow_dialog_ctrl_enter_accepts(qtbot):
    from PySide6.QtGui import QShortcut
    from app.ui.dialogs import WordFlowDialog

    dlg = WordFlowDialog("<p>Hello world</p>")
    qtbot.addWidget(dlg)
    sc_keys = {sc.key().toString(): sc for sc in dlg.findChildren(QShortcut)}
    assert "Ctrl+Return" in sc_keys and "Ctrl+Enter" in sc_keys

    sc_keys["Ctrl+Return"].activated.emit()
    assert dlg.result() == WordFlowDialog.Accepted


def test_word_flow_dialog_shows_live_word_and_char_count(qtbot):
    from app.ui.dialogs import WordFlowDialog

    dlg = WordFlowDialog("<p>Hello world</p>")
    qtbot.addWidget(dlg)
    assert dlg.lbl_stats.text() == "2 words • 11 characters"

    dlg.editor.setPlainText("Solo")
    assert dlg.lbl_stats.text() == "1 word • 4 characters"

    dlg.editor.setPlainText("")
    assert dlg.lbl_stats.text() == "0 words • 0 characters"


def test_place_image_overlay_normalizes_bmp_to_png(qtbot):
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QColor, QImage

    img = QImage(40, 20, QImage.Format_RGB32)
    img.fill(QColor("#dc2626"))
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    assert img.save(buf, "BMP")
    bmp_bytes = bytes(buf.data())
    assert bmp_bytes.startswith(b"BM")

    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.load_sample_pdf()
    assert tab is not None
    assert win._place_image_overlay(tab, bmp_bytes, max_w=120.0, max_h=120.0)
    stp = tab.engine.stamps[0][-1]
    assert stp.image_bytes is not None
    assert stp.image_bytes.startswith(b"\x89PNG\r\n\x1a\n")


def test_sticky_note_dialog_shows_live_word_and_char_count(qtbot):
    from app.ui.dialogs import StickyNoteDialog

    dlg = StickyNoteDialog(text="Review note")
    qtbot.addWidget(dlg)
    assert dlg.lbl_stats.text() == "2 words • 11 characters"

    dlg.editor.setPlainText("Done")
    assert dlg.lbl_stats.text() == "1 word • 4 characters"

    dlg.editor.setPlainText("")
    assert dlg.lbl_stats.text() == "0 words • 0 characters"


def test_make_icon_caches_rendered_icons(qtbot):
    from app.ui.icons import make_icon

    make_icon.cache_clear()
    i1 = make_icon("save", "#334155", 16)
    i2 = make_icon("save", "#334155", 16)
    i3 = make_icon("save", "#ffffff", 16)
    assert i1 is i2
    assert i1 is not i3
    info = make_icon.cache_info()
    assert info.hits == 1 and info.misses == 2


def test_pdf_print_dialog_blank_doc_name_defaults_to_document(qtbot, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import PdfPrintDialog

    seen_suggested: list[str] = []

    def _capture_save(_parent, _title, suggested, _filt):
        seen_suggested.append(suggested)
        return ("", "")

    monkeypatch.setattr(QFileDialog, "getSaveFileName", _capture_save)
    dlg = PdfPrintDialog(create_sample_pdf_bytes(), doc_name=".pdf")
    qtbot.addWidget(dlg)
    try:
        idx = dlg.printer_combo.findText(dlg.PDF_FILE_OPTION)
        dlg.printer_combo.setCurrentIndex(idx)
        dlg._on_print_clicked()
        assert seen_suggested == ["document_printed.pdf"]
    finally:
        dlg.close_doc()


def test_export_png_default_filename_includes_document_stem(qtbot, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    seen: list[str] = []

    def _capture_save(_parent, _title, suggested, _filt):
        seen.append(suggested)
        return ("", "")

    monkeypatch.setattr(QFileDialog, "getSaveFileName", _capture_save)
    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.load_sample_pdf()
    assert tab is not None
    win._on_tool_action("export_png", {})
    assert seen == ["Sample_Document_page_1.png"]


def test_export_all_png_uses_document_stem_and_export_text_fallbacks(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **kw: str(tmp_path))
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: QMessageBox.Ok)

    seen_txt: list[str] = []
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda _p, _t, sug, _f: (seen_txt.append(sug), ("", ""))[1])

    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.load_sample_pdf()
    assert tab is not None

    win._on_tool_action("export_all_png", {})
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "Sample_Document_page_1.png",
        "Sample_Document_page_2.png",
    ]

    tab.engine.name = ".pdf"
    win._on_tool_action("export_text", {})
    assert seen_txt == ["document.txt"]


def test_metadata_dialog_displays_creator_and_producer_read_only(qtbot):
    from app.ui.dialogs import MetadataDialog

    dlg = MetadataDialog(
        {
            "title": "Spec",
            "pageCount": 3,
            "creator": "LibreOffice",
            "producer": "",
        }
    )
    qtbot.addWidget(dlg)
    assert dlg.lbl_creator.text() == "LibreOffice"
    assert dlg.lbl_producer.text() == "—"
    assert bool(dlg.lbl_creator.textInteractionFlags() & Qt.TextSelectableByMouse)


def test_qcolor_helper_falls_back_to_black_on_invalid_input(qtbot):
    from app.ui.page_widget import _qcolor

    c = _qcolor("not-a-color", alpha=0.5)
    assert c.isValid()
    assert c.name() == "#000000"
    assert abs(c.alphaF() - 0.5) < 0.01


def test_make_swatch_icon_falls_back_to_black_on_invalid_color(qtbot):
    from app.ui.ribbon import _make_swatch_icon

    icon = _make_swatch_icon("not-a-color", size=12)
    img = icon.pixmap(12, 12).toImage()
    center = img.pixelColor(6, 6)
    assert center.alpha() > 200
    assert center.red() == 0 and center.green() == 0 and center.blue() == 0


def test_ribbon_menu_doc_actions_sync_with_open_document(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    assert len(win.ribbon._doc_menu_actions) == 5
    assert all(not a.isEnabled() for a in win.ribbon._doc_menu_actions)

    win.load_sample_pdf()
    assert all(a.isEnabled() for a in win.ribbon._doc_menu_actions)

    win._close_tab(0)
    assert all(not a.isEnabled() for a in win.ribbon._doc_menu_actions)


def test_style_color_swatch_btn_falls_back_to_black_on_invalid_color(qtbot):
    from PySide6.QtWidgets import QPushButton
    from app.ui.dialogs import _style_color_swatch_btn

    btn = QPushButton()
    qtbot.addWidget(btn)
    _style_color_swatch_btn(btn, "not-a-color")
    assert btn.text() == "#000000"
    assert "background-color: #000000;" in btn.styleSheet()


def test_welcome_clear_recent_button_clears_list_and_hides_group(qtbot, tmp_path):
    from app.core.pdf_engine import create_sample_pdf_bytes

    p = tmp_path / "recent_demo.pdf"
    p.write_bytes(create_sample_pdf_bytes())

    win = MainWindow()
    qtbot.addWidget(win)
    win.open_pdf_path(str(p))
    win._close_tab(0)
    assert not win._welcome_recent_group.isHidden()

    win.btn_welcome_clear_recent.click()
    assert win._welcome_recent_group.isHidden()
    assert win._load_recent_files() == []


def test_open_protect_uses_safe_document_stem_for_blank_name(qtbot, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from app.ui.dialogs import ProtectDialog

    seen: list[str] = []
    monkeypatch.setattr(ProtectDialog, "exec", lambda self: ProtectDialog.Accepted)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda _p, _t, sug, _f: (seen.append(sug), ("", ""))[1])

    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.load_sample_pdf()
    assert tab is not None
    tab.engine.name = ".pdf"
    win._on_tool_action("open_protect", {})
    assert seen == ["Protected_document.pdf"]


def test_metadata_dialog_handles_none_values_as_empty_strings(qtbot):
    from app.ui.dialogs import MetadataDialog

    dlg = MetadataDialog({"title": None, "author": None, "subject": None, "keywords": None, "pageCount": None})
    qtbot.addWidget(dlg)
    assert dlg.title.text() == ""
    assert dlg.author.text() == ""
    assert dlg.subject.text() == ""
    assert dlg.keywords.text() == ""


def test_middle_click_tab_closes_document(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    win.new_blank_pdf()
    win.load_sample_pdf()
    assert win.tabs.count() == 2

    rect0 = win.tabs.tabRect(0)
    QTest.mouseClick(win.tabs, Qt.MiddleButton, Qt.NoModifier, rect0.center())
    QApplication.processEvents()
    assert win.tabs.count() == 1
    assert win.current_tab().engine.name == "Sample_Document.pdf"


def test_organizer_multi_select_move_preserves_order_at_boundaries(qtbot):
    from app.core.document_ops import PageOp, organize_pages
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import OrganizerDialog

    base = create_sample_pdf_bytes()
    four_page_bytes = organize_pages(
        base,
        [PageOp(0), PageOp(1), PageOp(0), PageOp(1)],
    )
    dlg = OrganizerDialog(four_page_bytes)
    qtbot.addWidget(dlg)

    # Select first two pages [0, 1] and move left: order must stay [0, 1, 2, 3]
    dlg.grid.clearSelection()
    dlg.grid.item(0).setSelected(True)
    dlg.grid.item(1).setSelected(True)
    dlg._move(-1)
    assert [op.original_index for op in dlg.get_operations()] == [0, 1, 2, 3]

    # Select [0, 2] and move left: page 0 stays at 0, page 2 moves to index 1
    dlg.grid.clearSelection()
    dlg.grid.item(0).setSelected(True)
    dlg.grid.item(2).setSelected(True)
    dlg._move(-1)
    assert [op.original_index for op in dlg.get_operations()] == [0, 2, 1, 3]
    assert dlg._selected_rows() == [0, 1]

    # Select last two pages [2, 3] (values 1, 3) and move right: order must stay [0, 2, 1, 3]
    dlg.grid.clearSelection()
    dlg.grid.item(2).setSelected(True)
    dlg.grid.item(3).setSelected(True)
    dlg._move(1)
    assert [op.original_index for op in dlg.get_operations()] == [0, 2, 1, 3]


def test_sidebar_thumbnail_delete_shortcut_deletes_selected_page(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    win.load_sample_pdf()
    tab = win.current_tab()
    assert tab is not None
    assert tab.engine.page_count == 2

    win.sidebar.show()
    win.sidebar.tabs.setCurrentIndex(0)
    win.activateWindow()
    QApplication.processEvents()
    win.sidebar.thumb_list.setCurrentRow(1)
    win.sidebar.thumb_list.setFocus()
    QApplication.processEvents()
    QTest.keyClick(win.sidebar.thumb_list, Qt.Key_Delete)
    QApplication.processEvents()
    assert tab.engine.page_count == 1

    # On a 1-page document, Delete is a safe no-op without deleting the last page
    win.sidebar.thumb_list.setCurrentRow(0)
    QTest.keyClick(win.sidebar.thumb_list, Qt.Key_Delete)
    QApplication.processEvents()
    assert tab.engine.page_count == 1


def test_sidebar_bookmark_f2_shortcut_renames_selected_bookmark(qtbot, monkeypatch):
    from PySide6.QtWidgets import QInputDialog

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    tab.engine.custom_bookmarks.append(("Old Chapter", 0))
    win.sidebar.refresh_outline()
    win.sidebar.show()
    win.sidebar.tabs.setCurrentIndex(1)
    win.activateWindow()
    QApplication.processEvents()

    target_row = -1
    for i in range(win.sidebar.outline_list.count()):
        if isinstance(win.sidebar.outline_list.item(i).data(Qt.UserRole + 1), int):
            target_row = i
            break
    assert target_row >= 0
    win.sidebar.outline_list.setCurrentRow(target_row)
    win.sidebar.outline_list.setFocus()
    QApplication.processEvents()

    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *args, **kwargs: ("Renamed Chapter", True)))
    QTest.keyClick(win.sidebar.outline_list, Qt.Key_F2)
    QApplication.processEvents()
    assert tab.engine.custom_bookmarks == [("Renamed Chapter", 0)]


def test_tab_context_menu_close_others_right_and_copy_path(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMenu
    from app.core.pdf_engine import create_blank_pdf_bytes

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    p1 = tmp_path / "doc1.pdf"
    p1.write_bytes(create_blank_pdf_bytes())
    t0 = win.open_pdf_path(str(p1))
    t1 = win.new_blank_pdf()
    t2 = win.load_sample_pdf()
    assert win.tabs.count() == 3

    # Copy File Path from tab 0 context menu
    captured_actions = []

    class _FakeMenu(QMenu):
        def exec(self, *_args, **_kwargs):
            for act in self.actions():
                captured_actions.append(act.text())
                if act.text() == "Copy File Path":
                    return act
            return None

    monkeypatch.setattr("app.ui.main_window.QMenu", _FakeMenu)
    win._on_tab_context_menu(win.tabs.tabRect(0).center())
    assert "Close Other Tabs" in captured_actions
    assert "Close Tabs to the Right" in captured_actions
    assert QApplication.clipboard().text() == str(p1)

    # Close Tabs to the Right from index 1 closes t2, leaving t0 and t1
    win._close_tabs_to_right(1)
    assert win.tabs.count() == 2
    assert win.tabs.tabData(0) is t0
    assert win.tabs.tabData(1) is t1

    # Add a third tab back, then Close Other Tabs keeping index 1 (t1)
    win.load_sample_pdf()
    assert win.tabs.count() == 3
    win._close_other_tabs(1)
    assert win.tabs.count() == 1
    assert win.current_tab() is t1


def test_dialog_color_pickers_fall_back_to_black_on_invalid_hex(qtbot, monkeypatch):
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QColorDialog
    from app.ui.dialogs import BatesDialog, StampPropertiesDialog, StickyNoteDialog, WatermarkDialog

    seen = []

    def _capture_color(initial, *_args, **_kwargs):
        seen.append(initial)
        return QColor()  # simulate Cancel

    monkeypatch.setattr(QColorDialog, "getColor", staticmethod(_capture_color))

    for dlg, slot in (
        (WatermarkDialog(color_hex="not-a-color"), "_pick_col"),
        (StampPropertiesDialog(color_hex="bad"), "_pick_col"),
        (BatesDialog(config={"color_hex": "#zzz"}), "_pick_col"),
        (StickyNoteDialog(color_hex="invalid"), "_pick_note_color"),
    ):
        qtbot.addWidget(dlg)
        getattr(dlg, slot)()

    assert len(seen) == 4
    assert all(c.isValid() and c.name() == "#000000" for c in seen)


def test_window_title_syncs_with_active_document_and_dirty_state(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    assert win.windowTitle() == "Personal PDF Suite — Windows Edition"

    t0 = win.new_blank_pdf()
    assert win.windowTitle() == "Untitled.pdf — Personal PDF Suite"

    win._set_tab_dirty(t0, True)
    assert win.windowTitle() == "Untitled.pdf* — Personal PDF Suite"

    win.load_sample_pdf()
    assert win.windowTitle() == "Sample_Document.pdf — Personal PDF Suite"

    win.tabs.setCurrentIndex(0)
    assert win.windowTitle() == "Untitled.pdf* — Personal PDF Suite"

    win._set_tab_dirty(t0, False)
    win._close_tab(1)
    win._close_tab(0)
    assert win.windowTitle() == "Personal PDF Suite — Windows Edition"


def test_tab_tooltip_shows_page_count_and_unsaved_status(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    t0 = win.new_blank_pdf()
    assert win.tabs.tabToolTip(0) == "Untitled.pdf (1 page)"

    t1 = win.load_sample_pdf()
    assert win.tabs.tabToolTip(1) == "Sample_Document.pdf (2 pages)"

    win._set_tab_dirty(t1, True)
    assert win.tabs.tabToolTip(1) == "Sample_Document.pdf (2 pages • Unsaved changes)"

    win._set_tab_dirty(t1, False)
    assert win.tabs.tabToolTip(1) == "Sample_Document.pdf (2 pages)"


def test_tab_context_menu_open_containing_folder(qtbot, tmp_path, monkeypatch):
    import os
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QMenu
    from app.core.pdf_engine import create_blank_pdf_bytes

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    p1 = tmp_path / "folder_doc.pdf"
    p1.write_bytes(create_blank_pdf_bytes())
    win.open_pdf_path(str(p1))

    opened_urls = []
    monkeypatch.setattr(QDesktopServices, "openUrl", staticmethod(lambda url: (opened_urls.append(url), True)[1]))

    class _FakeMenu(QMenu):
        def exec(self, *_args, **_kwargs):
            for act in self.actions():
                if act.text() == "Open Containing Folder":
                    return act
            return None

    monkeypatch.setattr("app.ui.main_window.QMenu", _FakeMenu)
    win._on_tab_context_menu(win.tabs.tabRect(0).center())
    assert len(opened_urls) == 1
    assert os.path.normcase(opened_urls[0].toLocalFile()) == os.path.normcase(str(tmp_path))


def test_shortcut_copy_reports_healed_character_count(qtbot, monkeypatch):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.new_blank_pdf()
    monkeypatch.setattr(tab.page_widgets[0], "get_selected_text", lambda: "Implementa\u019fon")
    win._shortcut_copy()
    assert QApplication.clipboard().text() == "Implementation"
    assert win.status_bar.currentMessage() == "Copied 14 characters to clipboard"


def test_replace_tab_document_preserves_rich_tab_tooltip(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.load_sample_pdf()
    assert tab.engine.page_count == 2
    win._on_sidebar_page_action("duplicate", 0)
    assert tab.engine.page_count == 3
    assert win.tabs.tabToolTip(0) == "Sample_Document.pdf (3 pages • Unsaved changes)"


def test_open_metadata_dialog_no_false_dirty_for_none_fields(qtbot, monkeypatch):
    from app.ui.dialogs import MetadataDialog

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.new_blank_pdf()

    monkeypatch.setattr(
        "app.ui.main_window.get_metadata",
        lambda _b: {"title": None, "author": None, "subject": None, "keywords": None, "pageCount": 1},
    )
    monkeypatch.setattr(MetadataDialog, "exec", lambda _self: MetadataDialog.Accepted)

    win.open_metadata_dialog()
    assert tab.dirty is False
    assert tab.undo_stack == []
    assert win.status_bar.currentMessage() == "No changes to document properties"


def test_sidebar_notes_context_menu_copies_note_text(qtbot, monkeypatch):
    from PySide6.QtWidgets import QMenu
    from app.core.models import StickyNote

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.new_blank_pdf()
    tab.engine.sticky_notes[0] = [StickyNote(page_idx=0, x=50.0, y=50.0, text="Important review note")]
    win.sidebar.refresh_annotations()
    win.sidebar.show()
    win.sidebar.tabs.setCurrentIndex(2)
    QApplication.processEvents()

    assert win.sidebar.annot_list.count() >= 1
    rect = win.sidebar.annot_list.visualItemRect(win.sidebar.annot_list.item(0))

    class _FakeMenu(QMenu):
        def exec(self, *_args, **_kwargs):
            for act in self.actions():
                if act.text() == "Copy Text":
                    return act
            return None

    monkeypatch.setattr("app.ui.sidebar.QMenu", _FakeMenu)
    win.sidebar._on_annot_context_menu(rect.center())
    assert QApplication.clipboard().text() == "Important review note"


def test_organizer_grid_item_tooltips_track_origin_copy_and_rotation(qtbot):
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import OrganizerDialog

    dlg = OrganizerDialog(create_sample_pdf_bytes())
    qtbot.addWidget(dlg)

    assert dlg.grid.item(0).toolTip() == "Original Page 1"
    dlg.grid.clearSelection()
    dlg.grid.item(0).setSelected(True)
    dlg._rotate(90)
    assert dlg.grid.item(0).toolTip() == "Original Page 1 • Rotated 90°"

    dlg._duplicate()
    assert dlg.grid.item(1).toolTip() == "Original Page 1 • Duplicate copy • Rotated 90°"

    dlg.grid.clearSelection()
    dlg.grid.item(1).setSelected(True)
    dlg._insert_blank()
    assert dlg.grid.item(2).toolTip() == "Inserted Blank Page"


def test_reopen_last_closed_tab_restores_closed_pdf(qtbot, tmp_path):
    from app.core.pdf_engine import create_blank_pdf_bytes

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    p1 = tmp_path / "closed_one.pdf"
    p1.write_bytes(create_blank_pdf_bytes())
    p2 = tmp_path / "closed_two.pdf"
    p2.write_bytes(create_blank_pdf_bytes())

    win.open_pdf_path(str(p1))
    win.open_pdf_path(str(p2))
    assert win.tabs.count() == 2

    win._close_tab(1)
    win._close_tab(0)
    assert win.tabs.count() == 0

    reopened = win._reopen_last_closed_tab()
    assert reopened is not None
    assert reopened.engine.file_path == str(p1.resolve())
    assert win.tabs.count() == 1

    # Remove p2 before reopening to verify missing files are skipped safely
    p2.unlink()
    assert win._reopen_last_closed_tab() is None
    assert win.status_bar.currentMessage() == "No recently closed PDF to reopen"


def test_set_zoom_mode_clamps_label_and_ignores_invalid(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.new_blank_pdf()

    win.set_zoom_mode("1000%")
    assert tab.zoom == 4.0
    assert win.ribbon.btn_zoom_mode.text() == "400%"

    win.set_zoom_mode("10%")
    assert tab.zoom == 0.25
    assert win.ribbon.btn_zoom_mode.text() == "25%"

    win.set_zoom_mode("abc%")
    assert tab.zoom == 0.25
    assert win.ribbon.btn_zoom_mode.text() == "25%"


def test_print_dialog_preview_label_uses_clamped_page_number(qtbot, monkeypatch):
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import PdfPrintDialog

    dlg = PdfPrintDialog(create_sample_pdf_bytes())
    qtbot.addWidget(dlg)
    try:
        monkeypatch.setattr(dlg.preview, "pageCount", lambda: 2)
        monkeypatch.setattr(dlg.preview, "currentPage", lambda: 0)
        dlg._update_preview_label()
        assert dlg.lbl_prev_page.text() == "Page 1 / 2"
        assert not dlg.btn_prev_p.isEnabled()
        assert dlg.btn_next_p.isEnabled()

        monkeypatch.setattr(dlg.preview, "currentPage", lambda: 9)
        dlg._update_preview_label()
        assert dlg.lbl_prev_page.text() == "Page 2 / 2"
        assert dlg.btn_prev_p.isEnabled()
        assert not dlg.btn_next_p.isEnabled()
    finally:
        dlg.close_doc()


def test_ribbon_update_page_info_clamps_prev_next_buttons(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    win.ribbon.update_page_info(5, 1)
    assert win.ribbon.page_input.text() == "1"
    assert not win.ribbon.btn_prev.isEnabled()
    assert not win.ribbon.btn_next.isEnabled()

    win.ribbon.update_page_info(-3, 2)
    assert win.ribbon.page_input.text() == "1"
    assert not win.ribbon.btn_prev.isEnabled()
    assert win.ribbon.btn_next.isEnabled()


def test_floating_bar_pick_color_falls_back_to_black_on_invalid_hex(qtbot, monkeypatch):
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QColorDialog
    from app.ui.floating_bar import FloatingFormatBar

    seen = []
    monkeypatch.setattr(
        QColorDialog,
        "getColor",
        staticmethod(lambda initial, *_args, **_kwargs: (seen.append(initial), QColor())[1]),
    )
    bar = FloatingFormatBar()
    qtbot.addWidget(bar)
    bar._current_color = "not-a-color"
    bar._pick_color()
    assert len(seen) == 1
    assert seen[0].isValid() and seen[0].name() == "#000000"


def test_sidebar_refresh_annotations_guards_locked_document(qtbot):
    from app.core.document_ops import encrypt_pdf_aes256
    from app.core.models import StickyNote
    from app.core.pdf_engine import PDFDocumentEngine, create_blank_pdf_bytes

    win = MainWindow()
    qtbot.addWidget(win)
    enc = encrypt_pdf_aes256(create_blank_pdf_bytes(), "secret")
    eng = PDFDocumentEngine(enc, "locked.pdf")
    eng.sticky_notes[0] = [StickyNote(page_idx=0, x=10.0, y=10.0, text="Hidden")]
    win.sidebar.set_engine(eng)
    win.sidebar.refresh_annotations()
    assert win.sidebar.annot_list.count() == 0


def test_sidebar_tabs_show_outline_and_notes_counts(qtbot):
    from app.core.models import StickyNote

    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.new_blank_pdf()
    assert win.sidebar.tabs.tabText(1) == "Outline"
    assert win.sidebar.tabs.tabText(2) == "Notes"

    tab.engine.custom_bookmarks.append(("Intro", 0))
    tab.engine.custom_bookmarks.append(("Appendix", 0))
    tab.engine.sticky_notes[0] = [StickyNote(page_idx=0, x=20.0, y=20.0, text="Check this")]
    win.sidebar.refresh_outline()
    win.sidebar.refresh_annotations()
    assert win.sidebar.tabs.tabText(1) == "Outline (2)"
    assert win.sidebar.tabs.tabText(2) == "Notes (1)"

    win.sidebar.set_engine(None)
    assert win.sidebar.tabs.tabText(1) == "Outline"
    assert win.sidebar.tabs.tabText(2) == "Notes"


def test_sidebar_outline_items_have_full_title_tooltips(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.load_sample_pdf()
    tab.engine.custom_bookmarks.append(("Long Custom Section Heading", 1))
    win.sidebar.refresh_outline()

    tips = [win.sidebar.outline_list.item(i).toolTip() for i in range(win.sidebar.outline_list.count())]
    assert "Long Custom Section Heading — Page 2 (Bookmark)" in tips


def test_tab_context_menu_copy_file_name(qtbot, monkeypatch):
    from PySide6.QtWidgets import QMenu

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    win.new_blank_pdf()

    class _FakeMenu(QMenu):
        def exec(self, *_args, **_kwargs):
            for act in self.actions():
                if act.text() == "Copy File Name":
                    return act
            return None

    monkeypatch.setattr("app.ui.main_window.QMenu", _FakeMenu)
    win._on_tab_context_menu(win.tabs.tabRect(0).center())
    assert QApplication.clipboard().text() == "Untitled.pdf"
    assert win.status_bar.currentMessage() == "Copied file name: Untitled.pdf"


def test_rich_format_toolbar_pick_color_guards_invalid_text_color(qtbot, monkeypatch):
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QColorDialog
    from app.ui.dialogs import StickyNoteDialog

    seen = []
    monkeypatch.setattr(
        QColorDialog,
        "getColor",
        staticmethod(lambda initial, *_args, **_kwargs: (seen.append(initial), QColor())[1]),
    )
    dlg = StickyNoteDialog()
    qtbot.addWidget(dlg)
    monkeypatch.setattr(dlg.editor, "textColor", lambda: QColor())
    dlg.fmt_bar._pick_color()
    assert len(seen) == 1
    assert seen[0].isValid() and seen[0].name() == "#000000"


def test_search_count_label_tooltip_shows_active_query(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.load_sample_pdf()

    win.run_search("Personal")
    assert "for \"Personal\"" in win.ribbon.lbl_search_count.toolTip()
    assert win.ribbon.lbl_search_count.toolTip().startswith("Match 1 of ")

    win.run_search("xyznonexistent")
    assert win.ribbon.lbl_search_count.toolTip() == 'No matches for "xyznonexistent"'

    win._clear_search()
    assert win.ribbon.lbl_search_count.toolTip() == ""


def test_sidebar_thumbnails_show_page_dimension_tooltips(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.load_sample_pdf()
    win.sidebar.show()
    win.sidebar.tabs.setCurrentIndex(0)
    win.sidebar.refresh_thumbnails(force=True)

    assert win.sidebar.thumb_list.count() == 2
    assert win.sidebar.thumb_list.item(0).toolTip() == "Page 1 — 595 × 842 pt"
    assert win.sidebar.thumb_list.item(1).toolTip() == "Page 2 — 595 × 842 pt"


def test_organizer_window_title_updates_with_page_count(qtbot):
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import OrganizerDialog

    dlg = OrganizerDialog(create_sample_pdf_bytes())
    qtbot.addWidget(dlg)
    assert dlg.windowTitle() == "Organize Pages (2 pages)"

    dlg._insert_blank()
    assert dlg.windowTitle() == "Organize Pages (3 pages)"

    dlg.grid.clearSelection()
    dlg.grid.item(0).setSelected(True)
    dlg.grid.item(1).setSelected(True)
    dlg._delete()
    assert dlg.windowTitle() == "Organize Pages (1 page)"


def test_signature_dialog_skips_corrupted_saved_entry(monkeypatch):
    import base64
    import json
    from app.ui.dialogs import SignatureDialog

    good_png = b"\x89PNG\r\n\x1a\nvalid"
    payload = json.dumps(
        [
            ["Bad", "!!!not-base64!!!"],
            ["Good", base64.b64encode(good_png).decode("ascii")],
        ]
    )

    class _FakeSettings:
        def __init__(self, *_a, **_kw):
            pass

        def value(self, _k, default=None):
            return payload

    orig_saved = list(SignatureDialog._SAVED_SIGNATURES)
    try:
        SignatureDialog._SAVED_SIGNATURES.clear()
        monkeypatch.setattr("app.ui.dialogs.QSettings", _FakeSettings)
        SignatureDialog._load_saved_signatures()
        assert SignatureDialog._SAVED_SIGNATURES == [("Good", good_png)]
    finally:
        SignatureDialog._SAVED_SIGNATURES[:] = orig_saved


def test_load_recent_files_deduplicates_case_insensitive_paths(qtbot, tmp_path, monkeypatch):
    from app.core.pdf_engine import create_blank_pdf_bytes

    pdf_path = tmp_path / "Sample.pdf"
    pdf_path.write_bytes(create_blank_pdf_bytes())
    dup_paths = [str(pdf_path), str(pdf_path).upper(), str(pdf_path).lower()]

    class _FakeSettings:
        def __init__(self, *_a, **_kw):
            pass

        def value(self, _k, default=None):
            return dup_paths

    monkeypatch.setattr("app.ui.main_window.QSettings", _FakeSettings)
    win = MainWindow()
    qtbot.addWidget(win)
    assert win._load_recent_files() == [str(pdf_path)]


def test_open_pdf_bytes_falls_back_for_blank_name(qtbot):
    from app.core.pdf_engine import create_blank_pdf_bytes

    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.open_pdf_bytes(create_blank_pdf_bytes(), "   ")
    assert tab is not None
    assert tab.engine.name == "document.pdf"
    assert win.tabs.tabText(0) == "document.pdf"
    assert win.windowTitle() == "document.pdf — Personal PDF Suite"


def test_sidebar_pages_tab_shows_page_count_badge(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    assert win.sidebar.tabs.tabText(0) == "Pages"

    win.load_sample_pdf()
    assert win.sidebar.tabs.tabText(0) == "Pages (2)"

    win.sidebar.set_engine(None)
    assert win.sidebar.tabs.tabText(0) == "Pages"


def test_tab_batch_close_reports_closed_count_in_status_bar(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.new_blank_pdf()
    win.load_sample_pdf()
    win.new_blank_pdf()
    assert win.tabs.count() == 3

    win._close_tabs_to_right(0)
    assert win.tabs.count() == 1
    assert win.status_bar.currentMessage() == "Closed 2 tabs to the right"

    win.load_sample_pdf()
    win._close_other_tabs(1)
    assert win.tabs.count() == 1
    assert win.status_bar.currentMessage() == "Closed 1 other tab"


def test_welcome_recent_files_header_shows_count(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    p1 = tmp_path / "a.pdf"
    p2 = tmp_path / "b.pdf"
    win._sync_recent_ui([str(p1), str(p2)])
    assert win._welcome_recent_label.text() == "Recent Files (2)"

    win._sync_recent_ui([])
    assert win._welcome_recent_label.text() == "Recent Files"


def test_on_link_clicked_guards_non_finite_coordinates(qtbot, monkeypatch):
    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.load_sample_pdf()
    jumped = []
    monkeypatch.setattr(win, "go_to_page", lambda p: jumped.append(p))
    monkeypatch.setattr(tab, "scroll_to_rect", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should not scroll")))

    win._on_link_clicked(tab, {"page": 1, "to": (float("nan"), float("inf"))})
    assert jumped == [1]

    win._on_link_clicked(tab, {"page": 0, "to": ("bad", "coord")})
    assert jumped == [1, 0]


def test_signature_dialog_logs_persist_errors(monkeypatch, caplog):
    import logging
    from app.ui.dialogs import SignatureDialog

    class _BrokenSettings:
        def __init__(self, *_a, **_kw):
            pass

        def setValue(self, _k, _v):
            raise OSError("disk full")

    monkeypatch.setattr("app.ui.dialogs.QSettings", _BrokenSettings)
    with caplog.at_level(logging.WARNING, logger="app.ui.dialogs"):
        SignatureDialog._persist_saved_signatures()
    assert any("Failed to persist saved signatures" in rec.message for rec in caplog.records)


def test_tab_context_menu_reload_from_disk(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMenu, QMessageBox
    from app.core.pdf_engine import create_blank_pdf_bytes, create_sample_pdf_bytes

    pdf_path = tmp_path / "reload_me.pdf"
    pdf_path.write_bytes(create_blank_pdf_bytes())

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.open_pdf_path(str(pdf_path))
    assert tab.engine.page_count == 1

    # Update file on disk to 2-page sample PDF and reload via context menu
    pdf_path.write_bytes(create_sample_pdf_bytes())

    class _FakeMenu(QMenu):
        def exec(self, *_args, **_kwargs):
            for act in self.actions():
                if act.text() == "Reload from Disk":
                    return act
            return None

    monkeypatch.setattr("app.ui.main_window.QMenu", _FakeMenu)
    win._on_tab_context_menu(win.tabs.tabRect(0).center())
    assert tab.engine.page_count == 2
    assert tab.dirty is False
    assert win.status_bar.currentMessage() == "Reloaded reload_me.pdf from disk"

    # When dirty, Cancel aborts reload
    win._set_tab_dirty(tab, True)
    pdf_path.write_bytes(create_blank_pdf_bytes())
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *_a, **_kw: QMessageBox.Cancel))
    assert win._reload_tab_from_disk(tab) is False
    assert tab.engine.page_count == 2


def test_find_replace_dialog_clear_button_resets_inputs(qtbot):
    from app.ui.dialogs import FindReplaceDialog

    dlg = FindReplaceDialog("hello")
    qtbot.addWidget(dlg)
    dlg.replace_input.setText("world")
    dlg.lbl_status.setText("Match 1 of 2")

    dlg.btn_clear.click()
    assert dlg.find_input.text() == ""
    assert dlg.replace_input.text() == ""
    assert dlg.lbl_status.text() == ""


def test_tab_context_menu_reopen_closed_tab(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMenu
    from app.core.pdf_engine import create_blank_pdf_bytes

    p1 = tmp_path / "closed_ctx.pdf"
    p1.write_bytes(create_blank_pdf_bytes())

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    win.new_blank_pdf()
    win.open_pdf_path(str(p1))
    win._close_tab(1)
    assert win.tabs.count() == 1

    class _FakeMenu(QMenu):
        def exec(self, *_args, **_kwargs):
            for act in self.actions():
                if act.text().startswith("Reopen Closed Tab"):
                    return act
            return None

    monkeypatch.setattr("app.ui.main_window.QMenu", _FakeMenu)
    win._on_tab_context_menu(win.tabs.tabRect(0).center())
    assert win.tabs.count() == 2
    assert win.current_tab().engine.name == "closed_ctx.pdf"


def test_print_dialog_deduplicates_custom_page_ranges(qtbot):
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import PdfPrintDialog

    dlg = PdfPrintDialog(create_sample_pdf_bytes())
    qtbot.addWidget(dlg)
    try:
        dlg.rb_custom.setChecked(True)
        dlg.range_input.setText("1-2, 1, 2")
        assert dlg._resolve_custom_indices() == [0, 1]
    finally:
        dlg.close_doc()


def test_step_zoom_ignores_invalid_factor(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.new_blank_pdf()
    win.set_zoom_mode("100%")
    for bad in (0.0, -1.5, float("nan"), float("inf")):
        win.step_zoom(bad)
        assert tab.zoom == 1.0
        assert win.ribbon.btn_zoom_mode.text() == "100%"


def test_signature_dialog_force_reload_refreshes_from_qsettings(monkeypatch):
    import base64
    import json
    from app.ui.dialogs import SignatureDialog

    png1 = b"\x89PNG\r\n\x1a\none"
    png2 = b"\x89PNG\r\n\x1a\ntwo"
    store = {"val": json.dumps([["Two", base64.b64encode(png2).decode("ascii")]])}

    class _FakeSettings:
        def __init__(self, *_a, **_kw):
            pass

        def value(self, _k, default=None):
            return store["val"]

    orig_saved = list(SignatureDialog._SAVED_SIGNATURES)
    try:
        SignatureDialog._SAVED_SIGNATURES[:] = [("One", png1)]
        monkeypatch.setattr("app.ui.dialogs.QSettings", _FakeSettings)
        SignatureDialog._load_saved_signatures(force=False)
        assert SignatureDialog._SAVED_SIGNATURES == [("One", png1)]
        SignatureDialog._load_saved_signatures(force=True)
        assert SignatureDialog._SAVED_SIGNATURES == [("Two", png2)]
    finally:
        SignatureDialog._SAVED_SIGNATURES[:] = orig_saved


def test_print_dialog_shows_duplicate_page_notice(qtbot):
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import PdfPrintDialog

    dlg = PdfPrintDialog(create_sample_pdf_bytes())
    qtbot.addWidget(dlg)
    try:
        dlg.rb_custom.setChecked(True)
        dlg.range_input.setText("1-2, 1, 2")
        assert dlg.lbl_range_status.text() == "Selected 2 page(s) (2 duplicate(s) ignored)."

        dlg.range_input.setText("1-2")
        assert dlg.lbl_range_status.text() == "Selected 2 page(s)."
    finally:
        dlg.close_doc()


def test_tab_context_menu_close_tabs_to_left(qtbot, monkeypatch):
    from PySide6.QtWidgets import QMenu

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    win.new_blank_pdf()
    win.new_blank_pdf()
    t_keep = win.load_sample_pdf()
    assert win.tabs.count() == 3

    class _FakeMenu(QMenu):
        def exec(self, *_args, **_kwargs):
            for act in self.actions():
                if act.text() == "Close Tabs to the Left":
                    return act
            return None

    monkeypatch.setattr("app.ui.main_window.QMenu", _FakeMenu)
    win._on_tab_context_menu(win.tabs.tabRect(2).center())
    assert win.tabs.count() == 1
    assert win.current_tab() is t_keep
    assert win.status_bar.currentMessage() == "Closed 2 tabs to the left"


def test_reload_tab_from_disk_restores_clamped_page(qtbot, tmp_path):
    from app.core.pdf_engine import create_blank_pdf_bytes, create_sample_pdf_bytes

    pdf_path = tmp_path / "reload_page.pdf"
    pdf_path.write_bytes(create_sample_pdf_bytes())

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.open_pdf_path(str(pdf_path))
    tab.current_page = 1

    # Reload same 2-page PDF: stays on page index 1
    assert win._reload_tab_from_disk(tab) is True
    assert tab.current_page == 1

    # Shrink to 1-page PDF on disk: clamps to page index 0
    pdf_path.write_bytes(create_blank_pdf_bytes())
    assert win._reload_tab_from_disk(tab) is True
    assert tab.current_page == 0


def test_close_tabs_left_and_right_guard_invalid_indices(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.new_blank_pdf()
    win.load_sample_pdf()
    assert win.tabs.count() == 2

    win._close_tabs_to_right(-1)
    assert win.tabs.count() == 2
    win._close_tabs_to_right(99)
    assert win.tabs.count() == 2
    win._close_tabs_to_left(-1)
    assert win.tabs.count() == 2
    win._close_tabs_to_left(99)
    assert win.tabs.count() == 2


def test_tab_context_menu_open_folder_reports_failure(qtbot, tmp_path, monkeypatch):
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QMenu
    from app.core.pdf_engine import create_blank_pdf_bytes

    p1 = tmp_path / "fail_folder.pdf"
    p1.write_bytes(create_blank_pdf_bytes())

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    win.open_pdf_path(str(p1))

    monkeypatch.setattr(QDesktopServices, "openUrl", staticmethod(lambda _url: False))

    class _FakeMenu(QMenu):
        def exec(self, *_args, **_kwargs):
            for act in self.actions():
                if act.text() == "Open Containing Folder":
                    return act
            return None

    monkeypatch.setattr("app.ui.main_window.QMenu", _FakeMenu)
    win._on_tab_context_menu(win.tabs.tabRect(0).center())
    assert win.status_bar.currentMessage() == f"Could not open folder: {tmp_path}"


def test_on_link_clicked_reports_external_open_failure(qtbot, monkeypatch):
    from PySide6.QtGui import QDesktopServices

    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.new_blank_pdf()
    monkeypatch.setattr(QDesktopServices, "openUrl", staticmethod(lambda _url: False))

    win._on_link_clicked(tab, {"uri": "https://example.com/docs"})
    assert win.status_bar.currentMessage() == "Could not open link: https://example.com/docs"


def test_tab_context_menu_save_and_save_as_target_clicked_tab(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMenu
    from app.core.pdf_engine import create_blank_pdf_bytes

    p0 = tmp_path / "tab0.pdf"
    p0.write_bytes(create_blank_pdf_bytes())
    out_as = tmp_path / "tab0_copy.pdf"

    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    t0 = win.open_pdf_path(str(p0))
    win.load_sample_pdf()
    assert win.tabs.currentIndex() == 1
    win._set_tab_dirty(t0, True)

    picked = {"label": "Save"}

    class _FakeMenu(QMenu):
        def exec(self, *_args, **_kwargs):
            for act in self.actions():
                if act.text() == picked["label"]:
                    return act
            return None

    monkeypatch.setattr("app.ui.main_window.QMenu", _FakeMenu)
    win._on_tab_context_menu(win.tabs.tabRect(0).center())
    assert win.tabs.currentIndex() == 0
    assert t0.dirty is False

    picked["label"] = "Save As..."
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_kw: (str(out_as), "PDF Files (*.pdf)"))
    win.tabs.setCurrentIndex(1)
    win._on_tab_context_menu(win.tabs.tabRect(0).center())
    assert out_as.exists()
    assert t0.engine.file_path == str(out_as)


def test_organizer_reset_rotations_clears_selected_or_all(qtbot):
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import OrganizerDialog

    dlg = OrganizerDialog(create_sample_pdf_bytes())
    qtbot.addWidget(dlg)
    assert not dlg.btn_reset_rot.isEnabled()

    dlg.grid.item(0).setSelected(True)
    dlg.grid.item(1).setSelected(True)
    dlg._rotate(90)
    assert dlg.btn_reset_rot.isEnabled()
    assert [op.rotation_delta for op in dlg.get_operations()] == [90, 90]

    # Reset only selected page 0
    dlg.grid.clearSelection()
    dlg.grid.item(0).setSelected(True)
    dlg._reset_rotations()
    assert [op.rotation_delta for op in dlg.get_operations()] == [0, 90]
    assert dlg.grid.item(0).toolTip() == "Original Page 1"

    # With nothing selected, reset all remaining rotated pages
    dlg.grid.clearSelection()
    assert dlg.btn_reset_rot.isEnabled()
    dlg._reset_rotations()
    assert [op.rotation_delta for op in dlg.get_operations()] == [0, 0]
    assert not dlg.btn_reset_rot.isEnabled()


def test_sidebar_outline_and_notes_live_filters(qtbot):
    from app.core.models import StickyNote

    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.load_sample_pdf()
    tab.engine.custom_bookmarks = [("Alpha Section", 0), ("Beta Summary", 1)]
    tab.engine.sticky_notes[0] = [
        StickyNote(page_idx=0, x=20.0, y=20.0, text="Check budget"),
        StickyNote(page_idx=0, x=40.0, y=40.0, text="Fix typo"),
    ]
    win.sidebar.refresh_outline()
    win.sidebar.refresh_annotations()

    win.sidebar.outline_filter.setText("beta")
    visible_outline = [
        win.sidebar.outline_list.item(i).text()
        for i in range(win.sidebar.outline_list.count())
        if not win.sidebar.outline_list.item(i).isHidden()
    ]
    assert any("Beta Summary" in t for t in visible_outline)
    assert all("Alpha Section" not in t for t in visible_outline)

    win.sidebar.annot_filter.setText("typo")
    visible_notes = [
        win.sidebar.annot_list.item(i).text()
        for i in range(win.sidebar.annot_list.count())
        if not win.sidebar.annot_list.item(i).isHidden()
    ]
    assert len(visible_notes) == 1 and "Fix typo" in visible_notes[0]

    # Filter stays applied after refresh
    win.sidebar.refresh_annotations()
    visible_after = [
        win.sidebar.annot_list.item(i).text()
        for i in range(win.sidebar.annot_list.count())
        if not win.sidebar.annot_list.item(i).isHidden()
    ]
    assert len(visible_after) == 1 and "Fix typo" in visible_after[0]


def test_organizer_invert_selection_flips_selected_pages(qtbot):
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import OrganizerDialog

    dlg = OrganizerDialog(create_sample_pdf_bytes())
    qtbot.addWidget(dlg)
    dlg._insert_blank()
    assert dlg.grid.count() == 3

    dlg.grid.clearSelection()
    dlg.grid.item(0).setSelected(True)
    dlg._invert_selection()
    assert dlg._selected_rows() == [1, 2]

    dlg._invert_selection()
    assert dlg._selected_rows() == [0]


def test_merge_dialog_entries_show_file_size_tooltips(qtbot, tmp_path):
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import MergeDialog

    p1 = tmp_path / "merge_info.pdf"
    data = create_sample_pdf_bytes()
    p1.write_bytes(data)

    dlg = MergeDialog()
    qtbot.addWidget(dlg)
    dlg.add_file_paths([str(p1)], show_warnings=False)
    tip = dlg.list_widget.item(0).toolTip()
    assert str(p1) in tip
    assert "2 pages" in tip
    assert ("KB" in tip or " B)" in tip or "MB" in tip)
    assert MergeDialog._format_file_size(512) == "512 B"
    assert MergeDialog._format_file_size(2048) == "2.0 KB"
    assert MergeDialog._format_file_size(2 * 1024 * 1024) == "2.0 MB"


def test_merge_dialog_summary_includes_total_file_size(qtbot, tmp_path):
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import MergeDialog

    p1 = tmp_path / "m1.pdf"
    p1.write_bytes(create_sample_pdf_bytes())
    dlg = MergeDialog()
    qtbot.addWidget(dlg)
    dlg.add_file_paths([str(p1)], show_warnings=False)
    summary = dlg.lbl_summary.text()
    assert "Ready to merge 1 document(s)" in summary
    assert "•" in summary
    assert ("KB" in summary or " B)" in summary or "MB" in summary)


def test_organizer_dialog_shows_shortcut_hint_label(qtbot):
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import OrganizerDialog

    dlg = OrganizerDialog(create_sample_pdf_bytes())
    qtbot.addWidget(dlg)
    assert dlg.lbl_status.text() == "2 page(s)"
    hint = dlg.lbl_shortcuts.text()
    assert "Ctrl+I" in hint and "Ctrl+D" in hint and "Del" in hint


def test_merge_dialog_clear_all_button_empties_list(qtbot, tmp_path):
    from app.core.pdf_engine import create_blank_pdf_bytes
    from app.ui.dialogs import MergeDialog

    p1 = tmp_path / "c1.pdf"
    p1.write_bytes(create_blank_pdf_bytes())
    dlg = MergeDialog()
    qtbot.addWidget(dlg)
    assert not dlg.btn_clear.isEnabled()

    dlg.add_file_paths([str(p1)], show_warnings=False)
    assert dlg.btn_clear.isEnabled()
    assert dlg.list_widget.count() == 1

    dlg.btn_clear.click()
    assert dlg.list_widget.count() == 0
    assert dlg.file_paths == []
    assert not dlg.btn_clear.isEnabled()
    assert dlg.lbl_summary.text() == "Add one or more PDF files to combine."


def test_split_dialog_shows_first_output_filename_preview(qtbot):
    from app.ui.dialogs import SplitDialog

    dlg = SplitDialog(5, doc_name="Report.pdf")
    qtbot.addWidget(dlg)
    assert dlg.lbl_output_preview.text() == ""

    dlg.ranges_input.setText("2-4, 5")
    assert dlg.lbl_output_preview.text() == "First output: Report_pages_2-4.pdf"

    dlg.rb_every_n.setChecked(True)
    dlg.every_n_spin.setValue(2)
    assert dlg.lbl_output_preview.text() == "First output: Report_pages_1-2.pdf"


def test_watermark_dialog_live_summary_updates(qtbot):
    from app.ui.dialogs import WatermarkDialog

    dlg = WatermarkDialog(font_family="Arial", font_size=48, angle=-45, opacity_pct=25)
    qtbot.addWidget(dlg)
    assert dlg.lbl_summary.text() == "Arial • 48 pt • -45° • 25% opacity"

    dlg.size.setValue(60)
    dlg.angle.setValue(30)
    dlg.opacity.setValue(50)
    assert dlg.lbl_summary.text() == "Arial • 60 pt • 30° • 50% opacity"


def test_open_split_passes_active_doc_name_to_split_dialog(qtbot, monkeypatch):
    from app.ui.dialogs import SplitDialog

    seen = {}

    def _fake_exec(self):
        seen["stem"] = self._doc_stem
        self.ranges_input.setText("1")
        seen["preview"] = self.lbl_output_preview.text()
        return SplitDialog.Rejected

    monkeypatch.setattr(SplitDialog, "exec", _fake_exec)
    win = MainWindow()
    qtbot.addWidget(win)
    win.load_sample_pdf()
    win._on_tool_action("open_split", {})
    assert seen["stem"] == "Sample_Document"
    assert seen["preview"] == "First output: Sample_Document_page_1.pdf"


def test_norm_dialog_angle_guards_invalid_values():
    from app.ui.dialogs import _norm_dialog_angle

    for bad in (float("nan"), float("inf"), float("-inf"), True, False, "bad"):
        assert _norm_dialog_angle(bad) == 0
    assert _norm_dialog_angle(180) == 180
    assert _norm_dialog_angle(-180) == -180
    assert _norm_dialog_angle(270) == -90


def test_make_icon_guards_invalid_size_and_color(qtbot):
    from app.ui.icons import make_icon

    icon = make_icon("pages", color='"><script>', size=0)
    assert not icon.isNull()
    assert not icon.pixmap(18, 18).isNull()
    icon_bool = make_icon("save", color="not-a-color", size=False)  # type: ignore[arg-type]
    assert not icon_bool.isNull()


def test_stamp_properties_dialog_live_summary_updates(qtbot):
    from app.ui.dialogs import StampPropertiesDialog

    dlg = StampPropertiesDialog(font_family="Arial", font_size=18, angle=-8, opacity_pct=85)
    qtbot.addWidget(dlg)
    assert dlg.lbl_summary.text() == "Arial • 18 pt • -8° • 85% opacity"

    dlg.size.setValue(24)
    dlg.angle.setValue(15)
    dlg.opacity.setValue(60)
    assert dlg.lbl_summary.text() == "Arial • 24 pt • 15° • 60% opacity"


def test_overlay_transform_dialog_live_summary_updates(qtbot):
    from app.ui.dialogs import OverlayTransformDialog

    dlg = OverlayTransformDialog(angle=0, opacity_pct=100, width_pt=120, height_pt=80)
    qtbot.addWidget(dlg)
    assert dlg.lbl_summary.text() == "0° • 100% opacity • 120×80 pt"

    dlg.angle.setValue(45)
    dlg.opacity.setValue(75)
    dlg.box_w.setValue(200)
    dlg.box_h.setValue(100)
    assert dlg.lbl_summary.text() == "45° • 75% opacity • 200×100 pt"


def test_metadata_dialog_clear_all_fields_button(qtbot):
    from app.ui.dialogs import MetadataDialog

    dlg = MetadataDialog(
        {
            "title": "Report",
            "author": "Alice",
            "subject": "Q4",
            "keywords": "finance",
            "pageCount": 3,
            "creator": "Word",
            "producer": "PyMuPDF",
        }
    )
    qtbot.addWidget(dlg)
    dlg.btn_clear.click()
    assert dlg.title.text() == ""
    assert dlg.author.text() == ""
    assert dlg.subject.text() == ""
    assert dlg.keywords.text() == ""
    assert dlg.lbl_creator.text() == "Word"
    assert dlg.lbl_producer.text() == "PyMuPDF"


def test_insert_blank_navigates_to_new_page_and_reports_status(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    tab = win.new_blank_pdf()
    assert tab.engine.page_count == 1
    assert tab.current_page == 0

    win._on_tool_action("insert_blank", {})
    assert tab.engine.page_count == 2
    assert tab.current_page == 1
    assert win.status_bar.currentMessage() == "Inserted blank page after Page 1"


def test_protect_dialog_shows_live_password_strength(qtbot):
    from app.ui.dialogs import ProtectDialog

    dlg = ProtectDialog()
    qtbot.addWidget(dlg)
    assert dlg.lbl_strength.text() == ""

    dlg.pw1.setText("abc")
    assert dlg.lbl_strength.text() == "Strength: Weak"

    dlg.pw1.setText("Abcdef12")
    assert dlg.lbl_strength.text() == "Strength: Fair"

    dlg.pw1.setText("Abcdef12!@#9")
    assert dlg.lbl_strength.text() == "Strength: Strong"


def test_bates_dialog_guards_invalid_config_values(qtbot):
    from app.ui.dialogs import BatesDialog

    dlg = BatesDialog(
        config={"start_number": True, "font_size": "bad", "prefix": None, "fmt": None},
        total_pages=False,  # type: ignore[arg-type]
    )
    qtbot.addWidget(dlg)
    assert dlg.start.value() == 1
    assert dlg.font_size.value() == 10
    assert dlg.prefix.text() == ""
    assert dlg.fmt.currentText() == "Page {page} of {total}"
    assert dlg._total_pages == 1


def test_bates_dialog_live_spec_summary_updates(qtbot):
    from app.ui.dialogs import BatesDialog

    dlg = BatesDialog(config={"position": "top-right", "font_size": 12, "color_hex": "#2563eb"})
    qtbot.addWidget(dlg)
    assert dlg.lbl_summary.text() == "top-right • 12 pt • #2563EB"

    dlg.pos.setCurrentText("bottom-left")
    dlg.font_size.setValue(16)
    assert dlg.lbl_summary.text() == "bottom-left • 16 pt • #2563EB"


def test_metadata_dialog_live_changes_status(qtbot):
    from app.ui.dialogs import MetadataDialog

    dlg = MetadataDialog({"title": "Doc", "author": "Bob", "subject": "", "keywords": "", "pageCount": 1})
    qtbot.addWidget(dlg)
    assert dlg.lbl_changes.text() == "No changes"

    dlg.title.setText("Updated Doc")
    assert dlg.lbl_changes.text() == "1 field modified"

    dlg.author.setText("Carol")
    assert dlg.lbl_changes.text() == "2 fields modified"

    dlg.title.setText("Doc")
    dlg.author.setText("Bob")
    assert dlg.lbl_changes.text() == "No changes"


def test_merge_dialog_reverse_order_syncs_paths_and_counts(qtbot, tmp_path):
    from app.core.pdf_engine import create_blank_pdf_bytes, create_sample_pdf_bytes
    from app.ui.dialogs import MergeDialog

    p1 = tmp_path / "one.pdf"
    p1.write_bytes(create_blank_pdf_bytes())
    p2 = tmp_path / "two.pdf"
    p2.write_bytes(create_sample_pdf_bytes())

    dlg = MergeDialog()
    qtbot.addWidget(dlg)
    assert not dlg.btn_reverse.isEnabled()

    dlg.add_file_paths([str(p1), str(p2)], show_warnings=False)
    assert dlg.btn_reverse.isEnabled()
    assert dlg.file_paths == [str(p1), str(p2)]
    assert dlg._page_counts == [1, 2]

    dlg.btn_reverse.click()
    assert dlg.file_paths == [str(p2), str(p1)]
    assert dlg._page_counts == [2, 1]
    assert "two.pdf" in dlg.list_widget.item(0).text()


def test_watermark_dialog_reset_defaults_restores_values(qtbot):
    from app.ui.dialogs import WatermarkDialog

    dlg = WatermarkDialog(font_family="Arial", font_size=90, angle=30, opacity_pct=75, color_hex="#0000ff")
    qtbot.addWidget(dlg)
    dlg.btn_reset.click()
    assert dlg.size.value() == 48
    assert dlg.angle.value() == -45
    assert dlg.opacity.value() == 25
    assert dlg.color_hex == "#ff0000"
    assert dlg.lbl_summary.text() == "Arial • 48 pt • -45° • 25% opacity"


def test_bates_dialog_shows_first_and_last_range_preview(qtbot):
    from app.ui.dialogs import BatesDialog

    dlg1 = BatesDialog(total_pages=1)
    qtbot.addWidget(dlg1)
    assert dlg1.lbl_range_preview.text() == "Page 1 of 1"

    dlg5 = BatesDialog(total_pages=5, config={"prefix": "DOC-", "start_number": 10})
    qtbot.addWidget(dlg5)
    assert dlg5.lbl_preview.text() == "DOC- Page 10 of 14"
    assert dlg5.lbl_range_preview.text() == "DOC- Page 10 of 14  …  DOC- Page 14 of 14"


def test_dialogs_guard_untyped_numeric_inputs(qtbot):
    from app.ui.dialogs import OverlayTransformDialog, StampPropertiesDialog, WatermarkDialog

    wm = WatermarkDialog(
        editing=True,
        font_size=float("nan"),  # type: ignore[arg-type]
        opacity_pct=True,  # type: ignore[arg-type]
        pos_x=None,  # type: ignore[arg-type]
        pos_y=float("inf"),  # type: ignore[arg-type]
    )
    qtbot.addWidget(wm)
    assert wm.size.value() == 48
    assert wm.opacity.value() == 25
    assert wm.pos_x.value() == 0
    assert wm.pos_y.value() == 0

    sp = StampPropertiesDialog(
        font_size=False,  # type: ignore[arg-type]
        opacity_pct=float("nan"),  # type: ignore[arg-type]
        pos_x="bad",  # type: ignore[arg-type]
        pos_y=None,  # type: ignore[arg-type]
        width_pt=float("inf"),  # type: ignore[arg-type]
        height_pt=True,  # type: ignore[arg-type]
    )
    qtbot.addWidget(sp)
    assert sp.size.value() == 18
    assert sp.opacity.value() == 85
    assert sp.pos_x.value() == 0
    assert sp.pos_y.value() == 0
    assert sp.box_w.value() == 180
    assert sp.box_h.value() == 52

    ov = OverlayTransformDialog(
        opacity_pct=None,  # type: ignore[arg-type]
        pos_x=True,  # type: ignore[arg-type]
        pos_y=float("nan"),  # type: ignore[arg-type]
        width_pt="bad",  # type: ignore[arg-type]
        height_pt=float("-inf"),  # type: ignore[arg-type]
    )
    qtbot.addWidget(ov)
    assert ov.opacity.value() == 100
    assert ov.pos_x.value() == 0
    assert ov.pos_y.value() == 0
    assert ov.box_w.value() == 120
    assert ov.box_h.value() == 80


def test_pdf_print_dialog_guards_non_string_doc_name(qtbot, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import PdfPrintDialog

    seen_suggested: list[str] = []

    def _capture_save(_parent, _title, suggested, _filt):
        seen_suggested.append(suggested)
        return ("", "")

    monkeypatch.setattr(QFileDialog, "getSaveFileName", _capture_save)
    for bad_name in (None, 123, "   "):
        dlg = PdfPrintDialog(create_sample_pdf_bytes(), doc_name=bad_name)  # type: ignore[arg-type]
        qtbot.addWidget(dlg)
        try:
            idx = dlg.printer_combo.findText(dlg.PDF_FILE_OPTION)
            dlg.printer_combo.setCurrentIndex(idx)
            dlg._on_print_clicked()
        finally:
            dlg.close_doc()
    assert seen_suggested == ["document_printed.pdf"] * 3


def test_stamp_properties_dialog_reset_defaults_restores_values(qtbot):
    from app.ui.dialogs import StampPropertiesDialog

    dlg = StampPropertiesDialog(
        font_family="Arial",
        font_size=42,
        angle=25,
        opacity_pct=40,
        color_hex="#0000ff",
        width_pt=200,
        height_pt=60,
    )
    qtbot.addWidget(dlg)
    dlg.box_w.setValue(320)
    dlg.box_h.setValue(110)
    dlg.btn_reset.click()
    assert dlg.size.value() == 18
    assert dlg.angle.value() == -8
    assert dlg.opacity.value() == 85
    assert dlg.color_hex == "#dc2626"
    assert dlg.box_w.value() == 200
    assert dlg.box_h.value() == 60
    assert dlg.lbl_summary.text() == "Arial • 18 pt • -8° • 85% opacity"


def test_bates_dialog_reset_defaults_restores_values(qtbot):
    from app.ui.dialogs import BatesDialog

    dlg = BatesDialog(
        total_pages=5,
        config={
            "prefix": "EX-",
            "start_number": 12,
            "fmt": "{page}",
            "position": "top-right",
            "font_size": 16,
            "color_hex": "#ff0000",
        },
    )
    qtbot.addWidget(dlg)
    dlg.btn_reset.click()
    assert dlg.get_config() == {
        "prefix": "",
        "start_number": 1,
        "fmt": "Page {page} of {total}",
        "position": "bottom-center",
        "font_size": 10,
        "color_hex": "#333333",
    }
    assert dlg.lbl_preview.text() == "Page 1 of 5"
    assert dlg.lbl_range_preview.text() == "Page 1 of 5  …  Page 5 of 5"
    assert dlg.lbl_summary.text() == "bottom-center • 10 pt • #333333"


def test_metadata_dialog_reset_changes_restores_original_values(qtbot):
    from app.ui.dialogs import MetadataDialog

    dlg = MetadataDialog({"title": "Spec", "author": "Ada", "subject": "PDF", "keywords": "v1"})
    qtbot.addWidget(dlg)
    assert not dlg.btn_reset.isEnabled()

    dlg.title.setText("Draft")
    dlg.btn_clear.click()
    assert dlg.btn_reset.isEnabled()
    assert dlg.lbl_changes.text() == "4 fields modified"

    dlg.btn_reset.click()
    assert dlg.title.text() == "Spec"
    assert dlg.author.text() == "Ada"
    assert dlg.subject.text() == "PDF"
    assert dlg.keywords.text() == "v1"
    assert dlg.lbl_changes.text() == "No changes"
    assert not dlg.btn_reset.isEnabled()


def test_overlay_transform_dialog_reset_defaults_restores_values(qtbot):
    from app.ui.dialogs import OverlayTransformDialog

    dlg = OverlayTransformDialog(angle=35, opacity_pct=50, width_pt=160, height_pt=90)
    qtbot.addWidget(dlg)
    dlg.box_w.setValue(240)
    dlg.box_h.setValue(130)
    dlg.btn_reset.click()
    assert dlg.angle.value() == 0
    assert dlg.opacity.value() == 100
    assert dlg.box_w.value() == 160
    assert dlg.box_h.value() == 90
    assert dlg.lbl_summary.text() == "0° • 100% opacity • 160×90 pt"


def test_find_replace_dialog_swap_button_swaps_inputs(qtbot):
    from app.ui.dialogs import FindReplaceDialog

    dlg = FindReplaceDialog(initial_query="alpha")
    qtbot.addWidget(dlg)
    dlg.replace_input.setText("beta")
    dlg.lbl_status.setText("Match 1 of 2")
    dlg.btn_swap.click()
    assert dlg.find_input.text() == "beta"
    assert dlg.replace_input.text() == "alpha"
    assert dlg.lbl_status.text() == ""


def test_metadata_dialog_guards_non_dict_meta(qtbot):
    from app.ui.dialogs import MetadataDialog

    for bad in (None, "invalid", 123, ["a"]):
        dlg = MetadataDialog(bad)  # type: ignore[arg-type]
        qtbot.addWidget(dlg)
        assert dlg.title.text() == ""
        assert dlg.author.text() == ""
        assert dlg.subject.text() == ""
        assert dlg.keywords.text() == ""
        assert dlg.lbl_creator.text() == "—"
        assert dlg.lbl_producer.text() == "—"


def test_ribbon_normalize_angle_deg_guards_invalid_values():
    from app.ui.ribbon import _normalize_angle_deg

    for bad in (None, True, False, "bad", float("nan"), float("inf"), float("-inf")):
        assert _normalize_angle_deg(bad) == 0  # type: ignore[arg-type]
    assert _normalize_angle_deg(180) == 180
    assert _normalize_angle_deg(-180) == -180
    assert _normalize_angle_deg(270) == -90
    assert _normalize_angle_deg(450) == 90


def test_selection_bar_pick_color_guards_invalid_hex(qtbot, monkeypatch):
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QColorDialog
    from app.ui.ribbon import SelectionPropertiesBar

    bar = SelectionPropertiesBar()
    qtbot.addWidget(bar)
    bar._current_color = "not-a-color"
    seen: list[QColor] = []

    def _fake_get_color(initial, *_args):
        seen.append(initial)
        return QColor()

    monkeypatch.setattr(QColorDialog, "getColor", _fake_get_color)
    bar._pick_color()
    assert len(seen) == 1 and seen[0].isValid() and seen[0].name() == "#000000"


def test_sidebar_filter_list_widget_guards_non_string_query(qtbot):
    from PySide6.QtWidgets import QListWidget
    from app.ui.sidebar import SidebarPanel

    lw = QListWidget()
    qtbot.addWidget(lw)
    lw.addItems(["Alpha", "Beta"])
    for bad in (None, 123, ["a"]):
        SidebarPanel._filter_list_widget(lw, bad)  # type: ignore[arg-type]
        assert not lw.item(0).isHidden() and not lw.item(1).isHidden()
    SidebarPanel._filter_list_widget(lw, "alp")
    assert not lw.item(0).isHidden() and lw.item(1).isHidden()


def test_split_dialog_guards_non_string_doc_name(qtbot):
    from app.ui.dialogs import SplitDialog

    dlg = SplitDialog(5, doc_name=None)  # type: ignore[arg-type]
    qtbot.addWidget(dlg)
    dlg.ranges_input.setText("1-2, 4")
    assert dlg.lbl_output_preview.text() == "First output: document_pages_1-2.pdf"


def test_find_replace_dialog_syncs_swap_and_clear_buttons(qtbot):
    from app.ui.dialogs import FindReplaceDialog

    dlg = FindReplaceDialog()
    qtbot.addWidget(dlg)
    assert dlg.btn_find.isEnabled()
    assert not dlg.btn_swap.isEnabled()
    assert not dlg.btn_clear.isEnabled()

    dlg.replace_input.setText("new")
    assert dlg.btn_swap.isEnabled()
    assert dlg.btn_clear.isEnabled()

    dlg.btn_clear.click()
    assert not dlg.btn_swap.isEnabled()
    assert not dlg.btn_clear.isEnabled()
    assert dlg.btn_find.isEnabled()


def test_sidebar_filter_updates_match_count_tooltip(qtbot):
    from PySide6.QtWidgets import QLineEdit, QListWidget
    from app.ui.sidebar import SidebarPanel

    lw = QListWidget()
    edit = QLineEdit()
    qtbot.addWidget(lw)
    qtbot.addWidget(edit)
    lw.addItems(["Alpha One", "Beta Two", "Alpha Three"])

    assert SidebarPanel._filter_list_widget(lw, "alpha", edit) == (2, 3)
    assert edit.toolTip() == "Showing 2 of 3 item(s)"
    assert SidebarPanel._filter_list_widget(lw, "", edit) == (3, 3)
    assert edit.toolTip() == ""


def test_split_dialog_reset_button_restores_defaults(qtbot):
    from app.ui.dialogs import SplitDialog

    dlg = SplitDialog(6, doc_name="report.pdf")
    qtbot.addWidget(dlg)
    assert dlg.ranges_input.isClearButtonEnabled()
    dlg.ranges_input.setText("1-2, 5")
    dlg.rb_every_n.setChecked(True)
    dlg.every_n_spin.setValue(3)

    dlg.btn_reset.click()
    assert dlg.rb_ranges.isChecked()
    assert dlg.ranges_input.text() == ""
    assert dlg.every_n_spin.value() == 1
    assert dlg.lbl_output_preview.text() == ""


def test_organizer_reset_rot_button_shows_pending_count(qtbot):
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import OrganizerDialog

    dlg = OrganizerDialog(create_sample_pdf_bytes())
    qtbot.addWidget(dlg)
    assert dlg.btn_reset_rot.text() == "⟲ Reset Rot."
    assert not dlg.btn_reset_rot.isEnabled()

    dlg.grid.item(0).setSelected(True)
    dlg._rotate(90)
    assert dlg.btn_reset_rot.isEnabled()
    assert dlg.btn_reset_rot.text() == "⟲ Reset Rot. (1)"

    dlg.btn_reset_rot.click()
    assert dlg.btn_reset_rot.text() == "⟲ Reset Rot."
    assert not dlg.btn_reset_rot.isEnabled()


def test_command_palette_filters_navigates_and_executes(qtbot, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from app.ui.dialogs import CommandPaletteDialog

    ran: list[str] = []
    dlg = CommandPaletteDialog(
        [
            ("Open PDF...", "Ctrl+O", lambda: ran.append("open")),
            ("Toggle Dark Theme", "Theme", lambda: ran.append("theme")),
            ("Split PDF...", "Pages", lambda: ran.append("split")),
        ]
    )
    qtbot.addWidget(dlg)
    assert dlg.lbl_count.text() == "3 command(s)"

    dlg.search_input.setText("dark")
    assert dlg.lbl_count.text() == "1 command(s)"
    QTest.keyClick(dlg.search_input, Qt.Key_Return)
    assert callable(dlg.chosen_callback)
    dlg.chosen_callback()
    assert ran == ["theme"]

    dlg2 = CommandPaletteDialog(
        [("First", "", lambda: ran.append("first")), ("Second", "", lambda: ran.append("second"))]
    )
    qtbot.addWidget(dlg2)
    QTest.keyClick(dlg2.search_input, Qt.Key_Down)
    assert dlg2.cmd_list.currentRow() == 1
    QTest.keyClick(dlg2.search_input, Qt.Key_Return)
    assert callable(dlg2.chosen_callback)
    dlg2.chosen_callback()
    assert ran == ["theme", "second"]

    win = MainWindow()
    qtbot.addWidget(win)
    called: list[str] = []
    monkeypatch.setattr(win, "new_blank_pdf", lambda: called.append("new"))
    monkeypatch.setattr(CommandPaletteDialog, "exec", lambda self: (setattr(self, "chosen_callback", win.new_blank_pdf), 1)[1])
    win.open_command_palette()
    assert called == ["new"]


def test_two_up_spread_view_and_cover_page_layout(qtbot):
    from PySide6.QtCore import QSettings

    settings = QSettings("Personal", "Personal PDF Suite")
    old_two = settings.value("twoUpView", None)
    old_cov = settings.value("twoUpCoverPage", None)
    settings.setValue("twoUpView", False)
    settings.setValue("twoUpCoverPage", False)
    try:
        win = MainWindow()
        qtbot.addWidget(win)
        tab = win.load_sample_pdf()
        assert tab is not None
        # Add a 3rd page so cover + spread layout is distinct
        win._on_tool_action("insert_blank", {})
        assert len(tab.page_widgets) == 3

        assert not tab.two_up
        r0, c0, _rs0, cs0 = tab.pages_layout.getItemPosition(tab.pages_layout.indexOf(tab.page_widgets[0]))
        r1, c1, _rs1, _cs1 = tab.pages_layout.getItemPosition(tab.pages_layout.indexOf(tab.page_widgets[1]))
        assert (r0, c0, cs0) == (0, 0, 1)
        assert (r1, c1) == (1, 0)

        single_zoom = tab.calculate_fit_zoom()
        win.toggle_two_up_mode()
        assert tab.two_up
        assert tab.calculate_fit_zoom() < single_zoom
        assert tab.pages_layout.getItemPosition(tab.pages_layout.indexOf(tab.page_widgets[0]))[:2] == (0, 0)
        assert tab.pages_layout.getItemPosition(tab.pages_layout.indexOf(tab.page_widgets[1]))[:2] == (0, 1)
        assert tab.pages_layout.getItemPosition(tab.pages_layout.indexOf(tab.page_widgets[2]))[:2] == (1, 0)

        win.toggle_cover_page_mode()
        assert tab.cover_page
        assert tab.pages_layout.getItemPosition(tab.pages_layout.indexOf(tab.page_widgets[0])) == (0, 0, 1, 2)
        assert tab.pages_layout.getItemPosition(tab.pages_layout.indexOf(tab.page_widgets[1]))[:2] == (1, 0)
        assert tab.pages_layout.getItemPosition(tab.pages_layout.indexOf(tab.page_widgets[2]))[:2] == (1, 1)
    finally:
        if old_two is None:
            settings.remove("twoUpView")
        else:
            settings.setValue("twoUpView", old_two)
        if old_cov is None:
            settings.remove("twoUpCoverPage")
        else:
            settings.setValue("twoUpCoverPage", old_cov)


def test_dark_page_inverted_reading_mode_inverts_pixels(qtbot):
    from PySide6.QtCore import QSettings

    settings = QSettings("Personal", "Personal PDF Suite")
    old_inv = settings.value("invertPages", None)
    settings.setValue("invertPages", False)
    try:
        win = MainWindow()
        qtbot.addWidget(win)
        tab = win.load_sample_pdf()
        assert tab is not None
        pw = tab.page_widgets[0]
        pw.refresh_render()
        assert pw._pixmap is not None
        normal_px = pw._pixmap.toImage().pixelColor(2, 2)
        assert normal_px.red() > 200 and normal_px.green() > 200 and normal_px.blue() > 200

        win.toggle_invert_pages()
        assert pw.invert_pages
        pw.refresh_render()
        inv_px = pw._pixmap.toImage().pixelColor(2, 2)
        assert inv_px.red() < 55 and inv_px.green() < 55 and inv_px.blue() < 55
    finally:
        if old_inv is None:
            settings.remove("invertPages")
        else:
            settings.setValue("invertPages", old_inv)


def test_sidebar_and_ribbon_show_logical_page_labels(qtbot):
    import pymupdf

    doc = pymupdf.open()
    try:
        for _ in range(3):
            doc.new_page()
        doc.set_page_labels(
            [
                {"startpage": 0, "style": "r", "firstpagenum": 1},
                {"startpage": 2, "style": "D", "firstpagenum": 1},
            ]
        )
        raw = doc.tobytes()
    finally:
        doc.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.sidebar.show()
    tab = win.open_pdf_bytes(raw, "labeled.pdf")
    assert tab is not None
    win.sidebar.refresh_thumbnails(force=True)
    assert win.sidebar.thumb_list.item(0).text() == "i (1)"
    assert win.sidebar.thumb_list.item(1).text() == "ii (2)"
    assert win.sidebar.thumb_list.item(2).text() == "1 (3)"
    assert "Logical page label: i" in win.ribbon.page_input.toolTip()


def test_zoom_fit_mode_persists_across_restarts(qtbot, _isolate_qsettings):
    w1 = MainWindow()
    qtbot.addWidget(w1)
    w1.load_sample_pdf()
    w1.set_zoom_mode("Fit Page")
    assert _isolate_qsettings["zoomMode"] == "Fit Page"

    w2 = MainWindow()
    qtbot.addWidget(w2)
    t2 = w2.load_sample_pdf()
    assert t2 is not None and t2.zoom_mode == "Fit Page"

    w2.set_zoom_mode("100%")
    w3 = MainWindow()
    qtbot.addWidget(w3)
    t3 = w3.load_sample_pdf()
    assert t3 is not None and t3.zoom_mode == "custom" and t3.zoom == 1.0


def test_sidebar_layers_tab_lists_and_toggles_ocg(qtbot):
    import pymupdf
    from PySide6.QtCore import Qt

    doc = pymupdf.open()
    try:
        p = doc.new_page(width=200, height=200)
        oc = doc.add_ocg("AnnotationsLayer", on=True)
        p.draw_rect(pymupdf.Rect(20, 20, 120, 120), fill=(0, 0, 1), oc=oc)
        raw = doc.tobytes()
    finally:
        doc.close()

    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.open_pdf_bytes(raw, "layers.pdf")
    assert tab is not None
    assert win.sidebar.tabs.tabText(3) == "Layers (1)"
    item = win.sidebar.layers_list.item(0)
    assert item.text() == "AnnotationsLayer"
    assert item.checkState() == Qt.Checked

    item.setCheckState(Qt.Unchecked)
    assert tab.engine.get_layers()[0]["on"] == 0


def test_attachments_dialog_lists_and_removes_attachment(qtbot):
    from app.core.document_ops import add_attachment, list_attachments
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import AttachmentsDialog

    raw = add_attachment(create_sample_pdf_bytes(), "info.txt", b"abc123")
    dlg = AttachmentsDialog(raw)
    qtbot.addWidget(dlg)
    assert dlg.lbl_count.text() == "1 attachment(s)"
    dlg.att_list.setCurrentRow(0)
    assert dlg.btn_extract.isEnabled() and dlg.btn_remove.isEnabled()
    dlg.btn_remove.click()
    assert dlg.lbl_count.text() == "0 attachment(s)"
    assert dlg.modified_bytes is not None
    assert list_attachments(dlg.modified_bytes) == []


def test_sanitize_dialog_defaults_and_options(qtbot):
    from app.ui.dialogs import SanitizeDialog

    dlg = SanitizeDialog()
    qtbot.addWidget(dlg)
    assert dlg.options() == {
        "strip_metadata": True,
        "strip_attachments": True,
        "strip_js": True,
        "strip_annots": False,
    }
    dlg.chk_annots.setChecked(True)
    dlg.chk_metadata.setChecked(False)
    assert dlg.options()["strip_annots"] is True
    assert dlg.options()["strip_metadata"] is False


def test_optimize_dialog_estimates_size(qtbot):
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import OptimizeDialog

    raw = create_sample_pdf_bytes()
    dlg = OptimizeDialog(raw)
    qtbot.addWidget(dlg)
    assert f"{len(raw):,}" in dlg.lbl_result.text()
    dlg.btn_preview.click()
    assert dlg.optimized_bytes is not None
    assert "saved" in dlg.lbl_result.text()


def test_split_dialog_guards_invalid_total_pages(qtbot):
    from app.ui.dialogs import SplitDialog

    for bad in (None, True, False, -5, "abc"):
        dlg = SplitDialog(bad, doc_name="doc.pdf")  # type: ignore[arg-type]
        qtbot.addWidget(dlg)
        assert dlg.total_pages == 0
        assert dlg.every_n_spin.maximum() == 1


def test_command_palette_guards_non_string_query(qtbot):
    from app.ui.dialogs import CommandPaletteDialog

    dlg = CommandPaletteDialog([("Save", "Ctrl+S", lambda: None), ("Open", "Ctrl+O", lambda: None)])
    qtbot.addWidget(dlg)
    for bad in (None, 123, ["save"]):
        dlg._populate(bad)  # type: ignore[arg-type]
        assert dlg.lbl_count.text() == "2 command(s)"


def test_sticky_note_dialog_guards_non_string_args(qtbot):
    from app.ui.dialogs import StickyNoteDialog

    dlg = StickyNoteDialog(
        text=123,  # type: ignore[arg-type]
        html=["bad"],  # type: ignore[arg-type]
        author=None,  # type: ignore[arg-type]
        color_hex=999,  # type: ignore[arg-type]
    )
    qtbot.addWidget(dlg)
    assert dlg.author_input.text() == "Personal PDF Suite"
    assert dlg.color_hex == "#facc15"
    assert dlg.note_plain_text() == ""


def test_bates_dialog_ignores_non_dict_config(qtbot):
    from app.ui.dialogs import BatesDialog

    dlg = BatesDialog(config="invalid", total_pages=3)  # type: ignore[arg-type]
    qtbot.addWidget(dlg)
    assert dlg.btn_remove is None
    assert dlg.get_config()["start_number"] == 1


def test_sticky_note_threaded_replies_in_dialog_and_sidebar(qtbot):
    from app.core.models import StickyNote
    from app.ui.dialogs import StickyNoteDialog

    dlg = StickyNoteDialog(text="Root note", author="Alice")
    qtbot.addWidget(dlg)
    dlg.reply_input.setText("Looks good")
    dlg.btn_add_reply.click()
    assert len(dlg.replies) == 1
    assert dlg.replies[0]["author"] == "Alice"
    assert dlg.replies[0]["text"] == "Looks good"
    assert dlg.reply_list.count() == 1

    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.load_sample_pdf()
    assert tab is not None
    tab.engine.sticky_notes[0] = [
        StickyNote(page_idx=0, x=40, y=40, text="Check this", replies=dlg.replies)
    ]
    win.sidebar.refresh_annotations()
    texts = [win.sidebar.annot_list.item(i).text() for i in range(win.sidebar.annot_list.count())]
    assert any("(+1)" in t for t in texts)
    assert any("↳ Alice: Looks good" in t for t in texts)


def test_review_status_and_notes_sidebar_filtering(qtbot):
    from app.core.models import ShapeItem, StickyNote
    from app.ui.dialogs import StickyNoteDialog

    dlg = StickyNoteDialog(text="Review me", status="Accepted")
    qtbot.addWidget(dlg)
    assert dlg.note_status() == "Accepted"

    win = MainWindow()
    qtbot.addWidget(win)
    tab = win.load_sample_pdf()
    assert tab is not None
    tab.engine.sticky_notes[0] = [
        StickyNote(page_idx=0, x=20, y=20, text="Approved note", status="Accepted"),
        StickyNote(page_idx=0, x=40, y=40, text="Rejected note", status="Rejected"),
    ]
    tab.engine.shapes[0] = [ShapeItem(page_idx=0, shape_type="rect", rect=(10, 10, 50, 50))]
    win.sidebar.refresh_annotations()
    win.sidebar.annot_type_filter.setCurrentText("Accepted")
    visible = [
        win.sidebar.annot_list.item(i).text()
        for i in range(win.sidebar.annot_list.count())
        if not win.sidebar.annot_list.item(i).isHidden()
    ]
    assert len(visible) == 1 and "[Accepted]" in visible[0]
    win.sidebar.annot_type_filter.setCurrentText("Shapes")
    visible_sh = [
        win.sidebar.annot_list.item(i).text()
        for i in range(win.sidebar.annot_list.count())
        if not win.sidebar.annot_list.item(i).isHidden()
    ]
    assert len(visible_sh) == 1 and "Rect" in visible_sh[0]


def test_outline_editor_dialog_manages_hierarchy(qtbot):
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import OutlineEditorDialog

    dlg = OutlineEditorDialog(create_sample_pdf_bytes())
    qtbot.addWidget(dlg)
    dlg.title_input.setText("Chapter 1")
    dlg.page_spin.setValue(1)
    dlg._add_entry(child=False)
    dlg.title_input.setText("Section 1.1")
    dlg.page_spin.setValue(2)
    dlg._add_entry(child=True)
    assert dlg.get_toc() == [[1, "Chapter 1", 1], [2, "Section 1.1", 2]]
    dlg._shift_level(-1)
    assert dlg.get_toc() == [[1, "Chapter 1", 1], [1, "Section 1.1", 2]]
    dlg._delete()
    assert dlg.get_toc() == [[1, "Chapter 1", 1]]


def test_crop_pages_dialog_scopes_and_reset(qtbot):
    from app.ui.dialogs import CropPagesDialog

    dlg = CropPagesDialog(total_pages=5, current_page_zero=2)
    qtbot.addWidget(dlg)
    assert dlg.target_page_indices() == [0, 1, 2, 3, 4]
    dlg.scope_combo.setCurrentIndex(1)
    assert dlg.target_page_indices() == [2]
    dlg.scope_combo.setCurrentIndex(2)
    dlg.range_input.setText("1-2, 5")
    assert dlg.target_page_indices() == [0, 1, 4]
    dlg.btn_reset.click()
    assert dlg.reset_requested is True


def test_page_boxes_dialog_loads_and_computes_size(qtbot):
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import PageBoxesDialog

    dlg = PageBoxesDialog(create_sample_pdf_bytes(), current_page_zero=0)
    qtbot.addWidget(dlg)
    dlg.box_combo.setCurrentText("TrimBox")
    dlg.x0_spin.setValue(10)
    dlg.y0_spin.setValue(20)
    dlg.x1_spin.setValue(410)
    dlg.y1_spin.setValue(620)
    assert dlg.lbl_dims.text() == "400 × 600 pt"
    assert dlg.selected_box() == ("TrimBox", (10.0, 20.0, 410.0, 620.0))


def test_resize_pages_dialog_presets_and_custom(qtbot):
    from app.core.document_ops import PAGE_SIZE_PRESETS
    from app.ui.dialogs import ResizePagesDialog

    dlg = ResizePagesDialog()
    qtbot.addWidget(dlg)
    assert dlg.target_size() == PAGE_SIZE_PRESETS["A4"]
    dlg.preset_combo.setCurrentText("Letter")
    assert dlg.target_size() == PAGE_SIZE_PRESETS["Letter"]
    dlg.preset_combo.setCurrentText("Custom")
    dlg.width_spin.setValue(500)
    dlg.height_spin.setValue(700)
    assert dlg.target_size() == (500.0, 700.0)


def test_print_dialog_imposition_updates_sheet_count(qtbot):
    import pymupdf
    from app.ui.dialogs import PdfPrintDialog

    d = pymupdf.open()
    try:
        for _ in range(4):
            d.new_page(width=200, height=300)
        raw = d.tobytes()
    finally:
        d.close()

    dlg = PdfPrintDialog(raw)
    qtbot.addWidget(dlg)
    try:
        assert dlg._total_pages == 4
        dlg.impose_combo.setCurrentIndex(1)  # 2-up
        assert dlg.imposition_mode() == "2up"
        assert dlg._total_pages == 2
        dlg.impose_combo.setCurrentIndex(2)  # 4-up
        assert dlg._total_pages == 1
        dlg.impose_combo.setCurrentIndex(3)  # booklet
        assert dlg._total_pages == 2
    finally:
        dlg.close_doc()


def test_form_field_properties_dialog_edits_widget(qtbot):
    import pymupdf
    from app.core.document_ops import get_form_field_details
    from app.ui.dialogs import FormFieldPropertiesDialog

    d = pymupdf.open()
    try:
        p = d.new_page()
        w = pymupdf.Widget()
        w.field_name = "City"
        w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        w.rect = pymupdf.Rect(40, 40, 200, 65)
        w.field_value = "Paris"
        p.add_widget(w)
        raw = d.tobytes()
    finally:
        d.close()

    dlg = FormFieldPropertiesDialog(raw)
    qtbot.addWidget(dlg)
    assert dlg.value_input.text() == "Paris"
    dlg.tooltip_input.setText("City name")
    dlg.chk_required.setChecked(True)
    dlg._apply_and_accept()
    assert dlg.modified_bytes is not None
    info = get_form_field_details(dlg.modified_bytes)[0]
    assert info["tooltip"] == "City name" and info["required"] is True


def test_crop_pages_dialog_guards_invalid_page_args(qtbot):
    from app.ui.dialogs import CropPagesDialog

    dlg = CropPagesDialog(total_pages=True, current_page_zero="bad")  # type: ignore[arg-type]
    qtbot.addWidget(dlg)
    assert dlg._total_pages == 1
    assert dlg._current_page_zero == 0


def test_page_boxes_dialog_guards_invalid_page_index(qtbot):
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import PageBoxesDialog

    dlg = PageBoxesDialog(create_sample_pdf_bytes(), current_page_zero=True)  # type: ignore[arg-type]
    qtbot.addWidget(dlg)
    assert dlg.selected_box()[0] == "MediaBox"


def test_search_redact_dialog_presets_and_preview(qtbot):
    import pymupdf
    from app.ui.dialogs import SearchRedactDialog

    d = pymupdf.open()
    try:
        d.new_page().insert_text((40, 60), "Email alice@example.com now")
        raw = d.tobytes()
    finally:
        d.close()

    dlg = SearchRedactDialog(raw)
    qtbot.addWidget(dlg)
    dlg.preset_combo.setCurrentText("Email")
    assert dlg.chk_regex.isChecked()
    dlg.btn_preview.click()
    assert "1 match(es)" in dlg.lbl_preview.text()
    dlg._apply_and_accept()
    assert dlg.redacted_hits == 1 and dlg.redacted_bytes is not None


def test_compare_dialog_displays_diffs_and_jump_page(qtbot):
    import pymupdf
    from app.ui.dialogs import CompareDialog

    d1, d2 = pymupdf.open(), pymupdf.open()
    try:
        d1.new_page().insert_text((40, 60), "Old line")
        d2.new_page().insert_text((40, 60), "New line")
        b1, b2 = d1.tobytes(), d2.tobytes()
    finally:
        d2.close()
        d1.close()

    dlg = CompareDialog(b1, b2)
    qtbot.addWidget(dlg)
    assert "1 changed" in dlg.lbl_summary.text()
    assert "-Old line" in dlg.diff_view.toPlainText()
    assert "+New line" in dlg.diff_view.toPlainText()
    dlg._on_jump()
    assert dlg.jump_page_idx == 0


def test_security_dialog_displays_and_unlocks_pdf(qtbot):
    from app.core.document_ops import encrypt_pdf_aes256, inspect_security
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import SecurityDialog

    enc = encrypt_pdf_aes256(create_sample_pdf_bytes(), "openme", allow_print=True, allow_copy=False)
    dlg = SecurityDialog(enc)
    qtbot.addWidget(dlg)
    assert dlg.lbl_enc.text() == "Yes"
    assert dlg.btn_unlock.isEnabled()
    dlg.pw_input.setText("openme")
    dlg.btn_unlock.click()
    assert dlg.unlocked_bytes is not None
    assert inspect_security(dlg.unlocked_bytes)["is_encrypted"] is False


def test_signatures_dialog_lists_fields_and_jumps(qtbot):
    from app.core.document_ops import add_form_field
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import SignaturesDialog

    raw = add_form_field(create_sample_pdf_bytes(), 1, "signature", "ManagerSig", (40, 40, 200, 90))
    dlg = SignaturesDialog(raw)
    qtbot.addWidget(dlg)
    assert dlg.lbl_count.text() == "1 signature field(s)"
    assert "ManagerSig" in dlg.sig_list.item(0).text()
    dlg._on_jump()
    assert dlg.jump_page_idx == 1


def test_measurements_dialog_lists_removes_and_exports_csv(qtbot):
    from app.core.models import MeasurementItem
    from app.ui.dialogs import MeasurementsDialog

    item = MeasurementItem(
        page_idx=0,
        kind="distance",
        points=[(0, 0), (72, 0)],
        scale_units_per_pt=10.0 / 72.0,
        unit="ft",
        label="Span",
    )
    dlg = MeasurementsDialog([item])
    qtbot.addWidget(dlg)
    assert dlg.lbl_count.text() == "1 measurement(s)"
    assert "Span: 10.00 ft" in dlg.meas_list.item(0).text()
    assert "1,distance,Span,10.0000,ft" in dlg.csv_text()
    dlg.meas_list.setCurrentRow(0)
    dlg.btn_remove.click()
    assert dlg.lbl_count.text() == "0 measurement(s)"


def test_export_images_dialog_preview_and_scopes(qtbot):
    from app.ui.dialogs import ExportImagesDialog

    dlg = ExportImagesDialog(total_pages=4, current_page_zero=1, doc_name="report.pdf")
    qtbot.addWidget(dlg)
    assert dlg.lbl_preview.text() == "report_page_1.png (4 file(s))"
    dlg.fmt_combo.setCurrentIndex(1)
    assert dlg.selected_format() == "jpeg"
    dlg.scope_combo.setCurrentIndex(1)
    assert dlg.target_page_indices() == [1]
    assert dlg.lbl_preview.text() == "report_page_2.jpeg (1 file(s))"


def test_organizer_extract_button_count_and_ribbon_safe_qcolor(qtbot):
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import OrganizerDialog
    from app.ui.ribbon import _safe_qcolor

    assert _safe_qcolor("not-a-color").name() == "#000000"
    assert _safe_qcolor("#ff0000").name() == "#ff0000"

    dlg = OrganizerDialog(create_sample_pdf_bytes())
    qtbot.addWidget(dlg)
    assert dlg.btn_extract.text() == "⤓ Extract Selected"
    dlg.grid.item(0).setSelected(True)
    assert dlg.btn_extract.text() == "⤓ Extract Selected (1)"
    assert "1 selected page(s)" in dlg.btn_extract.toolTip()









































































def test_measurements_dialog_exports_csv_atomically(qtbot, tmp_path, monkeypatch):
    from app.core import document_ops
    from app.core.models import MeasurementItem
    from app.ui.dialogs import MeasurementsDialog, QFileDialog

    out_csv = tmp_path / "m.csv"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **kw: (str(out_csv), "CSV Files (*.csv)"))
    called: list[str] = []
    orig = document_ops.write_bytes_atomic

    def _spy(path, data):
        called.append(str(path))
        return orig(path, data)

    monkeypatch.setattr(document_ops, "write_bytes_atomic", _spy)
    dlg = MeasurementsDialog([MeasurementItem(page_idx=0, kind="distance", points=[(0.0, 0.0), (72.0, 0.0)], label="W")])
    qtbot.addWidget(dlg)
    dlg._export_csv()
    assert called == [str(out_csv)]
    assert out_csv.exists() and "W" in out_csv.read_text(encoding="utf-8")


def test_document_audit_dialog_tabs_and_jump(qtbot):
    import pymupdf
    from app.core.document_ops import add_link
    from app.ui.dialogs import DocumentAuditDialog

    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 4, 4), False)
    pix.clear_with(128)
    d = pymupdf.open()
    try:
        p = d.new_page()
        p.insert_text((50, 60), "Audit text", fontname="helv")
        p.insert_image(pymupdf.Rect(50, 80, 90, 120), stream=pix.tobytes("png"))
        d.new_page().insert_text((50, 60), "Page 2")
        raw = d.tobytes()
    finally:
        d.close()
    raw = add_link(raw, 1, (40, 40, 120, 60), uri="https://example.org")

    dlg = DocumentAuditDialog(raw)
    qtbot.addWidget(dlg)
    assert dlg.tabs.count() == 3
    assert dlg.font_list.count() >= 1
    assert dlg.image_list.count() >= 1
    assert dlg.link_list.count() == 1
    dlg._on_jump()
    assert dlg.jump_page_idx is None
    dlg.tabs.setCurrentIndex(2)
    dlg._on_jump()
    assert dlg.jump_page_idx == 1


def test_annotation_summary_dialog_preview_and_export(qtbot, tmp_path, monkeypatch):
    import pymupdf
    from app.ui.dialogs import AnnotationSummaryDialog, QFileDialog

    d = pymupdf.open()
    try:
        p = d.new_page()
        a = p.add_text_annot((40, 40), "Check figure")
        a.set_info(title="Bob")
        a.update()
        raw = d.tobytes()
    finally:
        d.close()

    dlg = AnnotationSummaryDialog(raw)
    qtbot.addWidget(dlg)
    assert "Check figure" in dlg.preview_edit.toPlainText()
    dlg.fmt_combo.setCurrentIndex(1)  # CSV
    assert "page,type,author,subject,content" in dlg.preview_edit.toPlainText()

    out_file = tmp_path / "annots.csv"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **kw: (str(out_file), "*.csv"))
    dlg._export_summary()
    assert out_file.exists() and "Bob" in out_file.read_text(encoding="utf-8")


def test_preflight_dialog_displays_checks_and_exports(qtbot, tmp_path, monkeypatch):
    import json
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import PreflightDialog, QFileDialog

    dlg = PreflightDialog(create_sample_pdf_bytes())
    qtbot.addWidget(dlg)
    assert dlg.check_list.count() == 7
    assert "Pages: 2" in dlg.lbl_stats.text()
    assert "SHA-256:" in dlg.lbl_stats.text()
    data = json.loads(dlg.report_text("json"))
    assert "preflight" in data and "stats" in data and "fingerprint" in data
    assert "## Checks" in dlg.report_text("markdown")

    out_json = tmp_path / "preflight.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **kw: (str(out_json), "JSON Files (*.json)"))
    dlg._export_report("json")
    assert out_json.exists() and "checks" in out_json.read_text(encoding="utf-8")


def test_interleave_dialog_merges_odd_and_even(qtbot, tmp_path):
    import pymupdf
    from app.ui.dialogs import InterleaveDialog

    def _write(path, labels):
        d = pymupdf.open()
        try:
            for lbl in labels:
                d.new_page().insert_text((50, 60), lbl)
            path.write_bytes(d.tobytes())
        finally:
            d.close()

    odd_p = tmp_path / "odd.pdf"
    even_p = tmp_path / "even.pdf"
    _write(odd_p, ["1", "3"])
    _write(even_p, ["4", "2"])

    dlg = InterleaveDialog()
    qtbot.addWidget(dlg)
    dlg.odd_input.setText(str(odd_p))
    dlg.even_input.setText(str(even_p))
    dlg.chk_reverse_even.setChecked(True)
    dlg._run_interleave()
    assert dlg.merged_bytes is not None
    d = pymupdf.open(stream=dlg.merged_bytes, filetype="pdf")
    try:
        assert [p.get_text("text").strip() for p in d] == ["1", "2", "3", "4"]
    finally:
        d.close()


def test_measurements_dialog_handles_invalid_item_without_crashing(qtbot):
    from app.core.models import MeasurementItem
    from app.ui.dialogs import MeasurementsDialog

    bad = MeasurementItem(page_idx=True, kind="distance", points=[(0.0, 0.0), (72.0, 0.0)], scale_units_per_pt=0.0, label="Bad")  # type: ignore[arg-type]
    dlg = MeasurementsDialog([bad])
    qtbot.addWidget(dlg)
    assert dlg.meas_list.count() == 1
    assert "p.1" in dlg.meas_list.item(0).text()
    assert "invalid measurement" in dlg.meas_list.item(0).text()


def test_page_labels_dialog_applies_rules(qtbot):
    from app.core.document_ops import get_page_labels
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import PageLabelsDialog

    dlg = PageLabelsDialog(create_sample_pdf_bytes())
    qtbot.addWidget(dlg)
    dlg.style_combo.setCurrentIndex(1)  # lower roman
    dlg.prefix_input.setText("P-")
    dlg._apply_labels()
    assert dlg.modified_bytes is not None
    assert get_page_labels(dlg.modified_bytes) == ["P-i", "P-ii"]


def test_corner_stamp_dialog_stamps_pages(qtbot):
    import pymupdf
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import CornerStampDialog

    dlg = CornerStampDialog(create_sample_pdf_bytes())
    qtbot.addWidget(dlg)
    dlg.text_input.setText("COPY {page}/{total}")
    dlg.pos_combo.setCurrentText("bottom-left")
    dlg._apply_stamp()
    assert dlg.modified_bytes is not None
    d = pymupdf.open(stream=dlg.modified_bytes, filetype="pdf")
    try:
        assert "COPY 1/2" in d[0].get_text("text")
        assert "COPY 2/2" in d[1].get_text("text")
    finally:
        d.close()


def test_corner_stamp_dialog_rejects_invalid_color(qtbot, monkeypatch):
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import CornerStampDialog, QMessageBox

    warned: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, msg: warned.append(str(msg)))
    dlg = CornerStampDialog(create_sample_pdf_bytes())
    qtbot.addWidget(dlg)
    dlg.color_input.setText("not-a-color")
    dlg._apply_stamp()
    assert dlg.modified_bytes is None
    assert warned and "Invalid color" in warned[0]


def test_page_labels_dialog_preserves_prior_rules(qtbot):
    import pymupdf
    from app.core.document_ops import get_page_labels, set_page_labels
    from app.ui.dialogs import PageLabelsDialog

    d = pymupdf.open()
    try:
        for _ in range(3):
            d.new_page()
        raw = d.tobytes()
    finally:
        d.close()

    raw = set_page_labels(raw, [{"startpage": 0, "style": "r", "prefix": "", "firstpagenum": 1}])
    dlg = PageLabelsDialog(raw)
    qtbot.addWidget(dlg)
    dlg.start_spin.setValue(3)  # page index 2
    dlg.style_combo.setCurrentIndex(0)  # decimal
    dlg.prefix_input.setText("A-")
    dlg._apply_labels()
    assert dlg.modified_bytes is not None
    assert get_page_labels(dlg.modified_bytes) == ["i", "ii", "A-1"]


def test_extract_pages_dialog_extracts_range(qtbot):
    import pymupdf
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import ExtractPagesDialog

    dlg = ExtractPagesDialog(create_sample_pdf_bytes(), 2)
    qtbot.addWidget(dlg)
    dlg.range_input.setText("2")
    assert "1 page(s)" in dlg.lbl_preview.text()
    dlg._do_extract()
    assert dlg.extracted_bytes is not None
    d = pymupdf.open(stream=dlg.extracted_bytes, filetype="pdf")
    try:
        assert len(d) == 1
    finally:
        d.close()


def test_add_margins_dialog_pads_pages(qtbot):
    import pymupdf
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.dialogs import AddMarginsDialog

    raw = create_sample_pdf_bytes()
    d0 = pymupdf.open(stream=raw, filetype="pdf")
    try:
        orig_w, orig_h = d0[0].rect.width, d0[0].rect.height
    finally:
        d0.close()

    dlg = AddMarginsDialog(raw)
    qtbot.addWidget(dlg)
    dlg.left_spin.setValue(20)
    dlg.right_spin.setValue(20)
    dlg.top_spin.setValue(10)
    dlg.bottom_spin.setValue(10)
    dlg._apply_margins()
    assert dlg.modified_bytes is not None
    d1 = pymupdf.open(stream=dlg.modified_bytes, filetype="pdf")
    try:
        assert abs(d1[0].rect.width - (orig_w + 40.0)) < 0.5
        assert abs(d1[0].rect.height - (orig_h + 20.0)) < 0.5
    finally:
        d1.close()


def test_main_window_verify_integrity_and_strip_metadata_actions(qtbot, monkeypatch):
    from app.core.document_ops import get_metadata, update_metadata
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.main_window import MainWindow, QMessageBox

    info_msgs: list[str] = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, msg: info_msgs.append(str(msg)))
    win = MainWindow()
    qtbot.addWidget(win)
    raw = update_metadata(create_sample_pdf_bytes(), {"title": "StripMe"})
    win.open_pdf_bytes(raw, "test.pdf")

    win.verify_current_pdf_integrity()
    assert info_msgs and "PDF OK" in info_msgs[-1]

    win.strip_current_pdf_metadata()
    tab = win.current_tab()
    assert tab is not None
    assert get_metadata(tab.engine.build_final_pdf_bytes())["title"] == ""


def test_sidebar_guards_bool_indices_and_locked_note_reply():
    from types import SimpleNamespace
    from app.ui.sidebar import SidebarPanel

    assert SidebarPanel._can_delete_annotation("note_reply", SimpleNamespace(locked=True)) is False
    assert SidebarPanel._can_delete_annotation("note_reply", SimpleNamespace(locked=False)) is True


def test_page_info_dialog_tabs_and_export(qtbot, tmp_path, monkeypatch):
    import pymupdf
    from app.ui.dialogs import PageInfoDialog, QFileDialog

    d = pymupdf.open()
    try:
        d.new_page(width=612, height=792).insert_text((50, 60), "contract contract invoice")
        raw = d.tobytes()
    finally:
        d.close()

    dlg = PageInfoDialog(raw)
    qtbot.addWidget(dlg)
    assert dlg.tabs.count() == 2
    assert dlg.dims_list.count() == 1
    assert dlg.kw_list.count() >= 1
    assert "contract" in dlg.kw_list.item(0).text()

    out_json = tmp_path / "info.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **kw: (str(out_json), "JSON Files (*.json)"))
    dlg._export_json()
    assert out_json.exists() and "keywords" in out_json.read_text(encoding="utf-8")


def test_main_window_quick_cleanup_actions(qtbot):
    import pymupdf
    from app.core.document_ops import add_link, list_links, set_toc_entries
    from app.ui.main_window import MainWindow

    d = pymupdf.open()
    try:
        p = d.new_page()
        p.add_text_annot((40, 40), "Temp note")
        raw = d.tobytes()
    finally:
        d.close()
    raw = add_link(raw, 0, (10, 10, 80, 30), uri="https://example.org")
    raw = set_toc_entries(raw, [[1, "Bookmark", 1]])

    win = MainWindow()
    qtbot.addWidget(win)
    win.open_pdf_bytes(raw, "cleanup.pdf")

    win.strip_current_pdf_links()
    win.strip_current_pdf_annotations()
    win.strip_current_pdf_outline()
    tab = win.current_tab()
    assert tab is not None
    final_b = tab.engine.build_final_pdf_bytes()
    assert list_links(final_b) == []
    d2 = pymupdf.open(stream=final_b, filetype="pdf")
    try:
        assert list(d2[0].annots() or []) == []
        assert d2.get_toc(simple=True) == []
    finally:
        d2.close()


def test_ui_helpers_icons_theme_floating_bar_and_text_editor_guards(qtbot):
    from app.core.models import TextBlock
    from app.ui.floating_bar import FloatingFormatBar
    from app.ui.icons import make_icon
    from app.ui.text_editor import InPlaceTextEditor
    from app.ui.theme import build_stylesheet

    # BUG-123: icons guard non-string name/color and oversized sizes
    ic = make_icon(["bad"], 123, 9999)  # type: ignore[arg-type]
    assert not ic.isNull()

    # BUG-124: theme rejects CSS injection accent values
    css = build_stylesheet(dark=False, accent="red; } * { color: lime", accent_hover="bad")
    assert "#ea2e3f" in css and "lime" not in css

    # BUG-125, BUG-126: FloatingFormatBar guards bad sync values and non-string colors
    fb = FloatingFormatBar()
    qtbot.addWidget(fb)
    fb.sync_from_state(None, True, False, False, False, False, 123, align=99)  # type: ignore[arg-type]
    assert fb.size_spin.value() == 12
    assert fb._current_color == "#000000"

    # BUG-127, BUG-128, BUG-129, BUG-132: InPlaceTextEditor guards color/align/size/zoom
    blk = TextBlock(
        block_id="b1",
        page_idx=0,
        rect=(10, 10, 150, 40),
        plain_text="Hello",
        html="<p>Hello</p>",
        font_family="Arial",
        font_size=12.0,
        is_bold=False,
        is_italic=False,
        color_hex="#000000",
    )
    ed = InPlaceTextEditor(blk, 1.0)
    qtbot.addWidget(ed)
    ed.set_text_color("not-a-color")
    assert ed.pdf_block.color_hex == "#000000"
    ed.set_alignment("diagonal")
    assert ed.pdf_block.align == "left"
    ed.set_font_size_pt(float("nan"))  # type: ignore[arg-type]
    assert ed.pdf_block.font_size == 12.0
    ed.sync_zoom(0.0)
    ed.sync_zoom(True)  # type: ignore[arg-type]
    assert ed.zoom == 1.0


def test_ribbon_guards_non_string_and_invalid_inputs(qtbot):
    from app.ui.ribbon import RibbonHeader, SelectionPropertiesBar, _safe_qcolor

    assert _safe_qcolor(123).name() == "#000000"  # type: ignore[arg-type]
    assert _safe_qcolor("bad", "#ef4444").name() == "#ef4444"

    bar = SelectionPropertiesBar()
    qtbot.addWidget(bar)
    bar._set_color_btn(123)  # type: ignore[arg-type]
    assert bar._current_color == "#000000"

    rib = RibbonHeader()
    qtbot.addWidget(rib)
    rib.sync_theme_menu(True, 123)  # type: ignore[arg-type]
    rib.update_recent_files([None, "   ", "C:/a.pdf"])  # type: ignore[list-item]
    assert len(rib.recent_menu.actions()) == 3  # file + separator + clear
    rib.update_page_info(True, False, 123)  # type: ignore[arg-type]
    assert rib.lbl_page_total.text() == "/ 0"
    rib.set_width_indicator(float("nan"))
    rib.set_width_indicator(True)  # type: ignore[arg-type]
    rib.set_color_indicator(123)  # type: ignore[arg-type]
    assert rib._active_color_hex == "#ef4444"


def test_main_window_range_rotate_delete_and_links_export(qtbot, tmp_path, monkeypatch):
    import pymupdf
    from app.core.document_ops import add_link
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.main_window import MainWindow, QFileDialog, QInputDialog

    raw = add_link(create_sample_pdf_bytes(), 0, (10, 10, 80, 30), uri="https://example.net")
    win = MainWindow()
    qtbot.addWidget(win)
    win.open_pdf_bytes(raw, "ops.pdf")

    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_kw: ("2", True))
    win.rotate_page_range_action()
    tab = win.current_tab()
    assert tab is not None
    d = pymupdf.open(stream=tab.engine.build_final_pdf_bytes(), filetype="pdf")
    try:
        assert d[0].rotation == 0 and d[1].rotation == 90
    finally:
        d.close()

    win.delete_page_range_action()
    assert tab.engine.page_count == 1

    out_csv = tmp_path / "links.csv"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_kw: (str(out_csv), "CSV Files (*.csv)"))
    win.export_links_report_action()
    assert out_csv.exists() and "https://example.net" in out_csv.read_text(encoding="utf-8")


def test_main_window_export_metadata_json_and_tables_csv(qtbot, tmp_path, monkeypatch):
    import json
    from app.core.document_ops import update_metadata
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.main_window import MainWindow, QFileDialog

    raw = update_metadata(create_sample_pdf_bytes(), {"title": "MetaExport"})
    win = MainWindow()
    qtbot.addWidget(win)
    win.open_pdf_bytes(raw, "meta.pdf")

    out_json = tmp_path / "m.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_kw: (str(out_json), "JSON Files (*.json)"))
    win.export_metadata_json_action()
    assert json.loads(out_json.read_text(encoding="utf-8"))["title"] == "MetaExport"

    # No tables in sample PDF -> reports status cleanly without crashing
    win.export_tables_csv_action()
    assert "No tables" in win.status_bar.currentMessage()


def test_page_widget_qcolor_guards_non_string_and_bad_alpha():
    from app.ui.page_widget import _qcolor

    c = _qcolor(123, float("nan"))  # type: ignore[arg-type]
    assert c.name() == "#000000" and abs(c.alphaF() - 1.0) < 1e-4
    c2 = _qcolor("#ff0000", True)  # type: ignore[arg-type]
    assert c2.name() == "#ff0000" and abs(c2.alphaF() - 1.0) < 1e-4



def test_main_window_form_audit_full_audit_and_cleanup_optimize(qtbot, tmp_path, monkeypatch):
    import json
    from app.core.document_ops import add_form_field
    from app.core.pdf_engine import create_sample_pdf_bytes
    from app.ui.main_window import MainWindow, QFileDialog, QMessageBox

    raw = add_form_field(create_sample_pdf_bytes(), 0, "text", "full_name", (40, 40, 200, 65), value="Ada")
    win = MainWindow()
    qtbot.addWidget(win)
    win.open_pdf_bytes(raw, "audit.pdf")

    info_calls: list[tuple[str, str]] = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, title, text: info_calls.append((title, text)))
    win.audit_current_form_fields()
    assert info_calls and "Total fields: 1" in info_calls[-1][1]
    assert "1 field(s)" in win.status_bar.currentMessage()

    out_json = tmp_path / "full_audit.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_kw: (str(out_json), "JSON Files (*.json)"))
    win.export_full_audit_report_action()
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert payload["forms"]["total_fields"] == 1

    out_md = tmp_path / "full_audit.md"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_kw: (str(out_md), "Markdown Files (*.md)"))
    win.export_full_audit_report_action()
    assert "# PDF Full Audit Report" in out_md.read_text(encoding="utf-8")

    win.cleanup_and_optimize_action()
    assert "Cleaned & optimized:" in win.status_bar.currentMessage()



def test_main_window_split_into_n_parts_and_normalize_page_sizes(qtbot, tmp_path, monkeypatch):
    import pymupdf
    from app.core.document_ops import PAGE_SIZE_PRESETS
    from app.ui.main_window import MainWindow, QFileDialog, QInputDialog

    d = pymupdf.open()
    d.new_page(width=300, height=500)  # portrait
    d.new_page(width=500, height=300)  # landscape
    d.new_page(width=300, height=500)  # portrait
    raw = d.tobytes()
    d.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.open_pdf_bytes(raw, "multi.pdf")

    out_dir = tmp_path / "parts"
    monkeypatch.setattr(QInputDialog, "getInt", lambda *_a, **_kw: (2, True))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_a, **_kw: str(out_dir))
    win.split_into_n_parts_action()
    pdfs = sorted(out_dir.glob("*.pdf"))
    assert len(pdfs) == 2
    assert "Split into 2 part(s)" in win.status_bar.currentMessage()

    monkeypatch.setattr(QInputDialog, "getItem", lambda *_a, **_kw: ("A4", True))
    win.normalize_page_sizes_action()
    tab = win.current_tab()
    assert tab is not None
    out_doc = pymupdf.open(stream=tab.engine.build_final_pdf_bytes(), filetype="pdf")
    try:
        pw, ph = PAGE_SIZE_PRESETS["A4"]
        short_s, long_s = min(pw, ph), max(pw, ph)
        assert abs(out_doc[0].rect.width - short_s) < 1.0 and abs(out_doc[0].rect.height - long_s) < 1.0
        assert abs(out_doc[1].rect.width - long_s) < 1.0 and abs(out_doc[1].rect.height - short_s) < 1.0
    finally:
        out_doc.close()
    assert "Normalized all pages to A4" in win.status_bar.currentMessage()



def test_main_window_text_diff_contact_sheet_and_color_classify(qtbot, tmp_path, monkeypatch):
    import pymupdf
    from app.ui.main_window import MainWindow, QFileDialog, QInputDialog, QMessageBox

    d1 = pymupdf.open()
    p1 = d1.new_page(width=200, height=200)
    p1.insert_text((20, 40), "Version Alpha")
    p1.draw_rect(pymupdf.Rect(20, 60, 80, 120), color=(0.9, 0.1, 0.1), fill=(0.9, 0.1, 0.1))
    d1.new_page(width=200, height=200)
    raw1 = d1.tobytes()
    d1.close()

    d2 = pymupdf.open()
    p2 = d2.new_page(width=200, height=200)
    p2.insert_text((20, 40), "Version Beta")
    other_pdf = tmp_path / "other.pdf"
    other_pdf.write_bytes(d2.tobytes())
    d2.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.open_pdf_bytes(raw1, "v1.pdf")

    diff_out = tmp_path / "changes.diff"
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a, **_kw: (str(other_pdf), "PDF Files (*.pdf)"))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_kw: (str(diff_out), "Diff Files (*.diff)"))
    win.export_text_diff_action()
    assert diff_out.exists() and "-Version Alpha" in diff_out.read_text(encoding="utf-8")

    sheet_out = tmp_path / "sheet.pdf"
    monkeypatch.setattr(QInputDialog, "getItem", lambda *_a, **_kw: ("2x2", True))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_kw: (str(sheet_out), "PDF Files (*.pdf)"))
    win.build_contact_sheet_action()
    assert sheet_out.exists() and sheet_out.stat().st_size > 100

    info_calls: list[tuple[str, str]] = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, title, text: info_calls.append((title, text)))
    win.classify_page_colors_action()
    assert info_calls and "Color pages (1): [1]" in info_calls[-1][1]
    assert "Blank pages (1): [2]" in info_calls[-1][1]



def test_main_window_normalize_outline_and_export_pages_jsonl(qtbot, tmp_path, monkeypatch):
    import json
    import pymupdf
    from app.ui.main_window import MainWindow, QFileDialog

    d = pymupdf.open()
    pg = d.new_page()
    pg.insert_text((30, 50), "Indexable page text")
    d.set_toc([[1, "  Chapter\tOne  ", 1]])
    raw = d.tobytes()
    d.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.open_pdf_bytes(raw, "book.pdf")

    win.normalize_outline_action()
    assert "Normalized bookmarks:" in win.status_bar.currentMessage()

    jsonl_out = tmp_path / "book.jsonl"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_kw: (str(jsonl_out), "JSON Lines (*.jsonl)"))
    win.export_pages_jsonl_action()
    rows = [json.loads(ln) for ln in jsonl_out.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(rows) == 1 and "Indexable page text" in rows[0]["text"]



def test_main_window_duplicate_pages_and_summary_markdown(qtbot, tmp_path, monkeypatch):
    import pymupdf
    from app.ui.main_window import MainWindow, QFileDialog, QMessageBox

    d = pymupdf.open()
    for txt in ("Dup", "Unique", "Dup"):
        pg = d.new_page(width=200, height=200)
        pg.insert_text((30, 50), txt)
    raw = d.tobytes()
    d.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.open_pdf_bytes(raw, "dups_doc.pdf")

    info_calls: list[tuple[str, str]] = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, title, text: info_calls.append((title, text)))
    win.find_duplicate_pages_action()
    assert info_calls and "Pages 1, 3" in info_calls[-1][1]

    win.remove_duplicate_pages_action()
    tab = win.current_tab()
    assert tab is not None and tab.engine.page_count == 2
    assert "Removed 1 duplicate page(s)" in win.status_bar.currentMessage()

    md_out = tmp_path / "summary.md"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_kw: (str(md_out), "Markdown Files (*.md)"))
    win.export_summary_markdown_action()
    content = md_out.read_text(encoding="utf-8")
    assert "# Dups Doc" in content and "| Pages | 2 |" in content



def test_main_window_export_links_html_and_count_matches(qtbot, tmp_path, monkeypatch):
    import pymupdf
    from app.core.document_ops import add_link
    from app.ui.main_window import MainWindow, QFileDialog, QInputDialog, QMessageBox

    d = pymupdf.open()
    pg = d.new_page()
    pg.insert_text((30, 50), "Clause alpha and clause beta")
    raw = add_link(d.tobytes(), 0, (10, 10, 80, 30), uri="https://example.edu")
    d.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.open_pdf_bytes(raw, "contract.pdf")

    html_out = tmp_path / "links.html"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_kw: (str(html_out), "HTML Files (*.html)"))
    win.export_links_html_action()
    assert "https://example.edu" in html_out.read_text(encoding="utf-8")

    info_calls: list[tuple[str, str]] = []
    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_kw: ("clause", True))
    monkeypatch.setattr(QMessageBox, "information", lambda _p, title, text: info_calls.append((title, text)))
    win.count_pattern_matches_action()
    assert info_calls and "Found 2 match(es)" in info_calls[-1][1]
    assert "2 match(es)" in win.status_bar.currentMessage()



def test_main_window_split_odd_even_toc_csv_and_page_sizes(qtbot, tmp_path, monkeypatch):
    import pymupdf
    from app.ui.main_window import MainWindow, QFileDialog, QMessageBox

    d = pymupdf.open()
    for i in range(3):
        pg = d.new_page()
        pg.insert_text((30, 50), f"Page {i + 1}" * (i + 1))
    d.set_toc([[1, "Part One", 1], [2, "Part Two", 3]])
    raw = d.tobytes()
    d.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.open_pdf_bytes(raw, "parity.pdf")

    out_dir = tmp_path / "oe"
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_a, **_kw: str(out_dir))
    win.split_odd_even_action()
    assert (out_dir / "parity_odd.pdf").exists() and (out_dir / "parity_even.pdf").exists()

    toc_csv = tmp_path / "toc.csv"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_kw: (str(toc_csv), "CSV Files (*.csv)"))
    win.export_toc_csv_action()
    assert "Part One" in toc_csv.read_text(encoding="utf-8")

    info_calls: list[tuple[str, str]] = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, title, text: info_calls.append((title, text)))
    win.audit_page_sizes_action()
    assert info_calls and "Heaviest page: 3" in info_calls[-1][1]



def test_main_window_crop_by_percent_and_audit_page_labels(qtbot, monkeypatch):
    import pymupdf
    from app.ui.main_window import MainWindow, QInputDialog, QMessageBox

    d = pymupdf.open()
    d.new_page(width=400, height=500)
    d.new_page(width=400, height=500)
    raw = d.tobytes()
    d.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.open_pdf_bytes(raw, "cropme.pdf")

    monkeypatch.setattr(QInputDialog, "getDouble", lambda *_a, **_kw: (10.0, True))
    win.crop_pages_by_percent_action()
    tab = win.current_tab()
    assert tab is not None
    chk = pymupdf.open(stream=tab.engine.build_final_pdf_bytes(), filetype="pdf")
    try:
        assert abs(chk[0].cropbox.width - 320.0) < 1.0
        assert abs(chk[0].cropbox.height - 400.0) < 1.0
    finally:
        chk.close()

    info_calls: list[tuple[str, str]] = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, title, text: info_calls.append((title, text)))
    win.audit_page_labels_action()
    assert info_calls and "unique" in info_calls[-1][1]
    assert "OK" in win.status_bar.currentMessage()



def test_main_window_template_snippets_and_pages_zip(qtbot, tmp_path, monkeypatch):
    import zipfile
    import pymupdf
    from app.ui.main_window import MainWindow, QFileDialog, QInputDialog, QMessageBox

    d = pymupdf.open()
    pg = d.new_page()
    pg.insert_text((30, 50), "Snippet context around keyword_xyz right here.")
    raw = d.tobytes()
    d.close()

    win = MainWindow()
    qtbot.addWidget(win)

    monkeypatch.setattr(QInputDialog, "getItem", lambda *_a, **_kw: ("lined", True))
    monkeypatch.setattr(QInputDialog, "getInt", lambda *_a, **_kw: (2, True))
    win.new_template_pdf_action()
    tab_t = win.current_tab()
    assert tab_t is not None and tab_t.engine.page_count == 2

    win.open_pdf_bytes(raw, "snip.pdf")
    info_calls: list[tuple[str, str]] = []
    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_kw: ("keyword_xyz", True))
    monkeypatch.setattr(QMessageBox, "information", lambda _p, title, text: info_calls.append((title, text)))
    win.search_snippets_action()
    assert info_calls and "keyword_xyz" in info_calls[-1][1]

    zip_out = tmp_path / "pages.zip"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_kw: (str(zip_out), "ZIP Archives (*.zip)"))
    win.export_pages_images_zip_action()
    assert zip_out.exists()
    with zipfile.ZipFile(zip_out, "r") as zf:
        assert len(zf.namelist()) == 1



def test_main_window_reorder_pages_and_export_metadata_markdown(qtbot, tmp_path, monkeypatch):
    import pymupdf
    from app.core.document_ops import update_metadata
    from app.ui.main_window import MainWindow, QFileDialog, QInputDialog

    d = pymupdf.open()
    for lbl in ("First", "Second", "Third"):
        pg = d.new_page()
        pg.insert_text((30, 50), lbl)
    raw = update_metadata(d.tobytes(), {"title": "Ordered Doc", "author": "Ada"})
    d.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.open_pdf_bytes(raw, "order.pdf")

    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_kw: ("3, 1, 2", True))
    win.reorder_pages_action()
    tab = win.current_tab()
    assert tab is not None
    chk = pymupdf.open(stream=tab.engine.build_final_pdf_bytes(), filetype="pdf")
    try:
        assert [p.get_text().strip() for p in chk] == ["Third", "First", "Second"]
    finally:
        chk.close()

    md_out = tmp_path / "meta.md"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_kw: (str(md_out), "Markdown Files (*.md)"))
    win.export_metadata_markdown_action()
    content = md_out.read_text(encoding="utf-8")
    assert "| title | Ordered Doc |" in content and "| author | Ada |" in content



def test_main_window_lock_forms_strip_js_and_shift_outline(qtbot, monkeypatch):
    import pymupdf
    from app.core.document_ops import add_form_field, get_form_field_details
    from app.ui.main_window import MainWindow, QInputDialog

    d = pymupdf.open()
    for _ in range(4):
        d.new_page()
    d.set_toc([[1, "Intro", 1], [1, "Body", 2]])
    raw = add_form_field(d.tobytes(), 0, "text", "notes", (30, 30, 180, 55), value="hi")
    d.close()

    # Inject /OpenAction JS
    d2 = pymupdf.open(stream=raw, filetype="pdf")
    d2.xref_set_key(d2.pdf_catalog(), "OpenAction", "<</S /JavaScript /JS (app.beep())>>")
    raw_js = d2.tobytes()
    d2.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.open_pdf_bytes(raw_js, "secure.pdf")

    win.lock_form_fields_action()
    tab = win.current_tab()
    assert tab is not None
    assert get_form_field_details(tab.engine.build_final_pdf_bytes())[0]["read_only"] is True

    win.strip_javascript_action()
    assert "Stripped" in win.status_bar.currentMessage()

    monkeypatch.setattr(QInputDialog, "getInt", lambda *_a, **_kw: (2, True))
    win.shift_outline_pages_action()
    chk = pymupdf.open(stream=tab.engine.build_final_pdf_bytes(), filetype="pdf")
    try:
        assert [t[2] for t in chk.get_toc(simple=True)] == [3, 4]
    finally:
        chk.close()



def test_main_window_extract_head_tail_and_form_schema_json(qtbot, tmp_path, monkeypatch):
    import json
    import pymupdf
    from app.core.document_ops import add_form_field
    from app.ui.main_window import MainWindow, QFileDialog, QInputDialog

    d = pymupdf.open()
    for lbl in ("P1", "P2", "P3"):
        pg = d.new_page()
        pg.insert_text((30, 50), lbl)
    raw = add_form_field(d.tobytes(), 0, "text", "email", (30, 80, 180, 105), value="a@b.com")
    d.close()

    win = MainWindow()
    qtbot.addWidget(win)
    win.open_pdf_bytes(raw, "forms_doc.pdf")

    schema_out = tmp_path / "schema.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_kw: (str(schema_out), "JSON Files (*.json)"))
    win.export_form_schema_json_action()
    rows = json.loads(schema_out.read_text(encoding="utf-8"))
    assert len(rows) == 1 and rows[0]["name"] == "email"

    monkeypatch.setattr(QInputDialog, "getItem", lambda *_a, **_kw: ("tail", True))
    monkeypatch.setattr(QInputDialog, "getInt", lambda *_a, **_kw: (2, True))
    win.extract_head_tail_action()
    tab = win.current_tab()
    assert tab is not None and tab.engine.page_count == 2
