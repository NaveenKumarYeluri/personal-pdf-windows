"""Native Qt QTextEdit rich-text overlay for stable in-place PDF block editing."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QKeyEvent,
    QKeySequence,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import QFrame, QTextEdit, QWidget

from app.core.models import TextBlock


class InPlaceTextEditor(QTextEdit):
    """
    Rich-text overlay positioned directly on top of a PDF text block.
    Supports Word-like selection formatting, scoped Ctrl+A, auto-grow height,
    Esc revert, and zero execCommand/DOM hacks.
    """

    commitRequested = Signal(object)
    revertRequested = Signal(object)
    formatStateChanged = Signal()
    heightChanged = Signal(int)

    def __init__(
        self,
        block: TextBlock,
        zoom: float,
        accent_color: str = "#ea2e3f",
        is_new_block: bool = False,
        reflow_enabled: bool = True,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.pdf_block = block
        self.zoom = zoom
        self._doc_scale_zoom = zoom
        self.is_new_block = is_new_block
        self.reflow_enabled = reflow_enabled
        self._committed = False
        self._zoom_undo_revs: dict[int, float] = {}

        self.setFrameShape(QFrame.Box)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setAcceptRichText(False)  # Paste cleanly as plain text while preserving editor formatting
        self.setLineWrapMode(QTextEdit.WidgetWidth)
        self.setTabChangesFocus(False)

        import re as _re

        bg_m = _re.search(r"background-color\s*:\s*(#[0-9a-fA-F]{6})", block.html or "", _re.IGNORECASE)
        editor_bg = bg_m.group(1) if bg_m else "#ffffff"
        if not bg_m:
            raw_c = (block.color_hex or "#000000").strip().lstrip("#")
            if len(raw_c) == 6:
                try:
                    lum = (0.299 * int(raw_c[0:2], 16) + 0.587 * int(raw_c[2:4], 16) + 0.114 * int(raw_c[4:6], 16)) / 255.0
                    if lum > 0.80:
                        editor_bg = "#333333"
                except ValueError:
                    pass

        # Compact margins matching PDF coordinates 1:1
        self.document().setDocumentMargin(2.0)
        self.setStyleSheet(
            f"""
            QTextEdit {{
                background-color: {editor_bg};
                color: {block.color_hex};
                border: 2px solid {accent_color};
                border-radius: 2px;
                padding: 0px;
                selection-background-color: #3b82f6;
                selection-color: #ffffff;
            }}
            """
        )

        # Base font scaled visually by zoom (keep regular weight/style so Qt preserves <b>/<i> inline!)
        base_font = QFont(block.font_family)
        base_font.setPointSizeF(max(6.0, block.font_size * zoom))
        self.setFont(base_font)

        # Populate rich HTML scaled cleanly for screen display
        self.setHtml(self._scale_html_for_display(block.html, zoom))
        self._apply_compact_block_format()
        self._sync_initial_cursor_format()

        self.document().setModified(False)
        self.document().clearUndoRedoStacks()
        self._format_modified = False
        self._initial_plain_text = self.toPlainText().strip()
        self._initial_unscaled_html = self.export_unscaled_html()

        self.document().contentsChanged.connect(self._on_contents_changed)
        self.cursorPositionChanged.connect(self.formatStateChanged.emit)
        self.selectionChanged.connect(self.formatStateChanged.emit)

    def _sync_initial_cursor_format(self) -> None:
        """Align initial cursor format with the first character so bold/italic headings stay active."""
        cur = self.textCursor()
        cur.setPosition(0)
        probe = QTextCursor(self.document())
        probe.setPosition(0)
        if probe.movePosition(QTextCursor.Right):
            cur.setCharFormat(probe.charFormat())
        self.setTextCursor(cur)

    def has_user_changes(self) -> bool:
        """Return True only when text content or formatting was actually modified."""
        return bool(self.document().isModified() or self._format_modified)

    def _scale_html_for_display(self, html: str, zoom: float) -> str:
        import re

        def _scale_pt(m: re.Match[str]) -> str:
            val = float(m.group(1))
            return f"font-size:{max(2.0, val * zoom):.1f}pt"

        return re.sub(r"font-size\s*:\s*(\d+(?:\.\d+)?)pt", _scale_pt, html)

    def _apply_compact_block_format(self) -> None:
        cur = self.textCursor()
        cur.select(QTextCursor.Document)
        bfmt = QTextBlockFormat()
        bfmt.setTopMargin(0)
        bfmt.setBottomMargin(3)
        bfmt.setLineHeight(self.pdf_block.line_height_ratio * 100.0, QTextBlockFormat.ProportionalHeight.value)
        cur.mergeBlockFormat(bfmt)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._on_contents_changed()

    def _on_contents_changed(self) -> None:
        doc_h = int(self.document().size().height()) + 6
        min_h = max(24, int((self.pdf_block.rect[3] - self.pdf_block.rect[1]) * self.zoom) + 6)
        new_h = max(min_h, doc_h)
        if abs(new_h - self.height()) > 1:
            self.setFixedHeight(new_h)
            self.heightChanged.emit(new_h)

    def sync_zoom(self, new_zoom: float) -> None:
        """Update visual font sizing and bounds when user zooms without polluting Undo."""
        was_modified = self.document().isModified()
        old_scale = self._doc_scale_zoom
        ratio = new_zoom / max(0.1, old_scale)
        self.zoom = new_zoom
        self._doc_scale_zoom = new_zoom

        saved_anchor = self.textCursor().anchor()
        saved_pos = self.textCursor().position()

        base_font = self.font()
        base_font.setPointSizeF(max(6.0, self.pdf_block.font_size * new_zoom))
        self.setFont(base_font)

        doc = self.document()
        before_undo_steps = doc.availableUndoSteps()
        scaled_runs: list[tuple[int, int, float]] = []
        blk = doc.begin()
        while blk.isValid():
            it = blk.begin()
            while not it.atEnd():
                frag = it.fragment()
                if frag.isValid():
                    pt = frag.charFormat().fontPointSize()
                    if pt > 0:
                        scaled_runs.append((frag.position(), frag.length(), max(2.0, pt * ratio)))
                it += 1
            blk = blk.next()

        if scaled_runs:
            edit_cur = QTextCursor(doc)
            edit_cur.beginEditBlock()
            for pos, length, new_pt in scaled_runs:
                cf_upd = QTextCharFormat()
                cf_upd.setFontPointSize(new_pt)
                edit_cur.setPosition(pos)
                edit_cur.setPosition(pos + length, QTextCursor.KeepAnchor)
                edit_cur.mergeCharFormat(cf_upd)
            edit_cur.endEditBlock()
            if before_undo_steps == 0:
                doc.clearUndoRedoStacks()
            else:
                self._zoom_undo_revs[doc.revision()] = old_scale

        restored = QTextCursor(doc)
        restored.setPosition(saved_anchor)
        restored.setPosition(
            saved_pos,
            QTextCursor.KeepAnchor if saved_pos != saved_anchor else QTextCursor.MoveAnchor,
        )
        self.setTextCursor(restored)

        x0, y0, x1, y1 = self.pdf_block.rect
        self.setGeometry(
            int(x0 * new_zoom) - 2,
            int(y0 * new_zoom) - 2,
            max(60, int((x1 - x0) * new_zoom) + 8),
            max(26, int((y1 - y0) * new_zoom) + 6),
        )
        self._on_contents_changed()
        self.document().setModified(was_modified)

    def undo(self) -> None:
        doc = self.document()
        crossed_zoom: float | None = None
        while doc.availableUndoSteps() > 0 and doc.revision() in self._zoom_undo_revs:
            crossed_zoom = self._zoom_undo_revs.pop(doc.revision())
            super().undo()
        if doc.availableUndoSteps() > 0:
            super().undo()
        if crossed_zoom is not None:
            self._doc_scale_zoom = crossed_zoom
            if doc.availableUndoSteps() == 0:
                self.sync_zoom(self.zoom)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.matches(QKeySequence.Undo):
            event.accept()
            self.undo()
            return
        if event.key() == Qt.Key_Escape:
            event.accept()
            self.revertRequested.emit(self)
            return
        if event.modifiers() & Qt.ControlModifier:
            if event.key() in (Qt.Key_Return, Qt.Key_Enter):
                event.accept()
                self.commitRequested.emit(self)
                return
            if event.key() == Qt.Key_A:
                event.accept()
                self.selectAll()
                return
            if event.key() == Qt.Key_B:
                event.accept()
                self.toggle_bold()
                return
            if event.key() == Qt.Key_I:
                event.accept()
                self.toggle_italic()
                return
            if event.key() == Qt.Key_U:
                event.accept()
                self.toggle_underline()
                return
        super().keyPressEvent(event)

    def _selection_covers_all(self) -> bool:
        cur = self.textCursor()
        if not cur.hasSelection():
            return True
        doc_len = max(0, self.document().characterCount() - 1)
        return cur.selectionStart() == 0 and cur.selectionEnd() >= doc_len

    def _target_cursor(self) -> QTextCursor:
        cur = self.textCursor()
        if not cur.hasSelection():
            cur.select(QTextCursor.Document)
        return cur

    def set_font_family(self, family: str) -> None:
        covers_all = self._selection_covers_all()
        cur = self._target_cursor()
        fmt = QTextCharFormat()
        fmt.setFontFamilies([family])
        cur.mergeCharFormat(fmt)
        if covers_all:
            self.pdf_block.font_family = family
        self._format_modified = True
        self.formatStateChanged.emit()

    def set_font_size_pt(self, size_pt: int) -> None:
        covers_all = self._selection_covers_all()
        cur = self._target_cursor()
        fmt = QTextCharFormat()
        fmt.setFontPointSize(max(2.0, float(size_pt) * self.zoom))
        cur.mergeCharFormat(fmt)
        if covers_all:
            self.pdf_block.font_size = float(size_pt)
        self._format_modified = True
        self._on_contents_changed()
        self.formatStateChanged.emit()

    def toggle_bold(self, active: bool | None = None) -> None:
        cur = self._target_cursor()
        state = self.current_format_state()
        target = (not state["bold"]) if active is None else active
        fmt = QTextCharFormat()
        fmt.setFontWeight(QFont.Bold if target else QFont.Normal)
        cur.mergeCharFormat(fmt)
        self._format_modified = True
        self.formatStateChanged.emit()

    def toggle_italic(self, active: bool | None = None) -> None:
        cur = self._target_cursor()
        state = self.current_format_state()
        target = (not state["italic"]) if active is None else active
        fmt = QTextCharFormat()
        fmt.setFontItalic(target)
        cur.mergeCharFormat(fmt)
        self._format_modified = True
        self.formatStateChanged.emit()

    def toggle_underline(self, active: bool | None = None) -> None:
        cur = self._target_cursor()
        state = self.current_format_state()
        target = (not state["underline"]) if active is None else active
        fmt = QTextCharFormat()
        fmt.setFontUnderline(target)
        cur.mergeCharFormat(fmt)
        self._format_modified = True
        self.formatStateChanged.emit()

    def toggle_strike(self, active: bool | None = None) -> None:
        cur = self._target_cursor()
        state = self.current_format_state()
        target = (not state["strike"]) if active is None else active
        fmt = QTextCharFormat()
        fmt.setFontStrikeOut(target)
        cur.mergeCharFormat(fmt)
        self._format_modified = True
        self.formatStateChanged.emit()

    def set_text_color(self, color_hex: str) -> None:
        covers_all = self._selection_covers_all()
        cur = self._target_cursor()
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(color_hex))
        cur.mergeCharFormat(fmt)
        if covers_all:
            self.pdf_block.color_hex = color_hex
        self._format_modified = True
        self.formatStateChanged.emit()

    def set_alignment(self, align: str) -> None:
        covers_all = self._selection_covers_all()
        cur = self.textCursor()
        if not cur.hasSelection():
            cur.select(QTextCursor.BlockUnderCursor)
        mapping = {
            "left": Qt.AlignLeft,
            "center": Qt.AlignHCenter,
            "right": Qt.AlignRight,
            "justify": Qt.AlignJustify,
        }
        bfmt = QTextBlockFormat()
        bfmt.setAlignment(mapping.get(align, Qt.AlignLeft))
        cur.mergeBlockFormat(bfmt)
        if covers_all:
            self.pdf_block.align = align
        self._format_modified = True
        self.formatStateChanged.emit()

    def current_format_state(self) -> dict:
        cur = self.textCursor()
        fmt = cur.charFormat()
        if not cur.hasSelection() and cur.atBlockStart() and not cur.atBlockEnd():
            probe = QTextCursor(cur)
            if probe.movePosition(QTextCursor.NextCharacter):
                fmt = probe.charFormat()
        fams = fmt.fontFamilies()
        fam = fams[0] if fams else (fmt.font().family() or self.pdf_block.font_family)
        screen_pt = fmt.fontPointSize() or (self.pdf_block.font_size * self._doc_scale_zoom)
        pdf_pt = round(screen_pt / max(0.1, self._doc_scale_zoom))
        col = fmt.foreground().color().name() if fmt.foreground().style() != Qt.NoBrush else self.pdf_block.color_hex
        qt_align = cur.blockFormat().alignment()
        if qt_align & Qt.AlignHCenter:
            align_str = "center"
        elif qt_align & Qt.AlignRight:
            align_str = "right"
        elif qt_align & Qt.AlignJustify:
            align_str = "justify"
        else:
            align_str = "left"
        return {
            "font_family": fam,
            "size_pt": max(6, int(pdf_pt)),
            "bold": fmt.fontWeight() >= QFont.Bold,
            "italic": fmt.fontItalic(),
            "underline": fmt.fontUnderline(),
            "strike": fmt.fontStrikeOut(),
            "color": col,
            "align": align_str,
        }

    def export_unscaled_html(self) -> str:
        """Convert current editor HTML back from screen-zoomed pt to true 1.0x PDF points."""
        import re

        raw = self.toHtml()
        scale = max(0.1, self._doc_scale_zoom)

        def _unscale_pt(m: re.Match[str]) -> str:
            val = float(m.group(1))
            return f"font-size:{max(6.0, val / scale):.1f}pt"

        return re.sub(r"font-size\s*:\s*(\d+(?:\.\d+)?)pt", _unscale_pt, raw)
