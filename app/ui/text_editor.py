"""Native Qt QTextEdit rich-text overlay for stable in-place PDF block editing."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass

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

from app.core.document_ops import _hex_to_rgb01
from app.core.models import TextBlock


@dataclass(frozen=True)
class _EditorSnapshot:
    unscaled_html: str
    font_family: str
    font_size: float
    color_hex: str
    align: str
    anchor: int
    pos: int
    doc_modified: bool
    format_modified: bool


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
        self._base_font_family = block.font_family
        self._base_font_size = float(block.font_size)
        self._base_color_hex = block.color_hex
        self.zoom = zoom
        self._doc_scale_zoom = zoom
        self.is_new_block = is_new_block
        self.reflow_enabled = reflow_enabled
        self._committed = False
        self._ignore_history = False
        self._typing_next_pos = -1
        self._typing_prev_was_space = False
        self._del_next_pos = -1
        self._history: list[_EditorSnapshot] = []
        self._history_idx = 0

        self.setFrameShape(QFrame.Box)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setAcceptRichText(False)  # Paste cleanly as plain text while preserving editor formatting
        self.setLineWrapMode(QTextEdit.WidgetWidth)
        self.setTabChangesFocus(False)

        import re as _re

        bg_m = _re.search(
            r"background-color\s*:\s*(#[0-9a-fA-F]{6}|#[0-9a-fA-F]{3})\b",
            block.html or "",
            _re.IGNORECASE,
        )
        editor_bg = bg_m.group(1) if bg_m else "#ffffff"
        if not bg_m:
            r, g, b = _hex_to_rgb01(block.color_hex)
            if (0.299 * r + 0.587 * g + 0.114 * b) > 0.80:
                editor_bg = "#333333"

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
        self._history = [self._capture_snapshot()]
        self._history_idx = 0

        self.document().contentsChange.connect(self._on_doc_contents_change)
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

    def _capture_snapshot(self, *, mark_modified: bool | None = None) -> _EditorSnapshot:
        cur = self.textCursor()
        return _EditorSnapshot(
            unscaled_html=self.export_unscaled_html(),
            font_family=self.pdf_block.font_family,
            font_size=float(self.pdf_block.font_size),
            color_hex=self.pdf_block.color_hex,
            align=self.pdf_block.align,
            anchor=cur.anchor(),
            pos=cur.position(),
            doc_modified=bool(self.document().isModified()) if mark_modified is None else bool(mark_modified),
            format_modified=bool(self._format_modified),
        )

    def _reset_typing_run(self) -> None:
        self._typing_next_pos = -1
        self._typing_prev_was_space = False
        self._del_next_pos = -1

    def _record_history_step(self, *, replace_top: bool = False, break_coalesce: bool = False) -> None:
        # Qt sets document().isModified(True) after contentsChange returns, so mark step > 0 modified explicitly.
        snap = self._capture_snapshot(mark_modified=True)
        if replace_top and self._history and self._history_idx == len(self._history) - 1 and self._history_idx > 0:
            self._history[self._history_idx] = snap
        else:
            del self._history[self._history_idx + 1 :]
            self._history.append(snap)
            self._history_idx = len(self._history) - 1
        if break_coalesce:
            self._reset_typing_run()

    def _on_doc_contents_change(self, pos: int, removed: int, added: int) -> None:
        if self._ignore_history:
            return
        # Coalesce continuous single-character typing runs (split at word boundaries) or contiguous backspaces
        if removed == 0 and added == 1:
            ch = self.document().characterAt(pos)
            can_merge = (
                self._typing_next_pos == pos
                and ch not in ("\n", "\r", "\u2029")
                and not (self._typing_prev_was_space and not ch.isspace())
                and self._history_idx > 0
                and self._history_idx == len(self._history) - 1
            )
            self._record_history_step(replace_top=can_merge, break_coalesce=False)
            self._typing_next_pos = pos + 1
            self._typing_prev_was_space = bool(ch.isspace())
            self._del_next_pos = -1
            return
        if removed == 1 and added == 0:
            can_merge = (
                self._del_next_pos == pos
                and self._history_idx > 0
                and self._history_idx == len(self._history) - 1
            )
            self._record_history_step(replace_top=can_merge, break_coalesce=False)
            self._del_next_pos = max(0, pos - 1) if pos > 0 else -1
            self._typing_next_pos = -1
            self._typing_prev_was_space = False
            return
        self._record_history_step(replace_top=False, break_coalesce=True)

    @contextmanager
    def _atomic_format_edit(self):
        prev = self._ignore_history
        self._ignore_history = True
        try:
            yield
        finally:
            self._ignore_history = prev
        self._format_modified = True
        self._record_history_step(replace_top=False, break_coalesce=True)
        self.formatStateChanged.emit()

    def _apply_history_snapshot(self, snap: _EditorSnapshot) -> None:
        self._ignore_history = True
        self._reset_typing_run()
        try:
            self.pdf_block.font_family = snap.font_family
            self.pdf_block.font_size = snap.font_size
            self.pdf_block.color_hex = snap.color_hex
            self.pdf_block.align = snap.align

            base_font = QFont(snap.font_family)
            base_font.setPointSizeF(max(6.0, snap.font_size * self.zoom))
            self.setFont(base_font)

            self._doc_scale_zoom = self.zoom
            self.setHtml(self._scale_html_for_display(snap.unscaled_html, self.zoom))
            self.document().clearUndoRedoStacks()

            doc = self.document()
            max_pos = max(0, doc.characterCount() - 1)
            anchor = max(0, min(max_pos, snap.anchor))
            pos = max(0, min(max_pos, snap.pos))
            cur = QTextCursor(doc)
            cur.setPosition(anchor)
            cur.setPosition(pos, QTextCursor.KeepAnchor if pos != anchor else QTextCursor.MoveAnchor)
            self.setTextCursor(cur)

            doc.setModified(snap.doc_modified)
            self._format_modified = snap.format_modified
        finally:
            self._ignore_history = False
        self._on_contents_changed()
        self.formatStateChanged.emit()

    def sync_zoom(self, new_zoom: float) -> None:
        """Update visual font sizing and bounds when user zooms without polluting Undo or wiping Redo."""
        import math

        if isinstance(new_zoom, bool) or not isinstance(new_zoom, (int, float)):
            return
        nz = float(new_zoom)
        if not math.isfinite(nz) or nz <= 0.0:
            return
        new_zoom = nz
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
            prev_ignore = self._ignore_history
            self._ignore_history = True
            try:
                edit_cur = QTextCursor(doc)
                edit_cur.beginEditBlock()
                for pos, length, new_pt in scaled_runs:
                    cf_upd = QTextCharFormat()
                    cf_upd.setFontPointSize(new_pt)
                    edit_cur.setPosition(pos)
                    edit_cur.setPosition(pos + length, QTextCursor.KeepAnchor)
                    edit_cur.mergeCharFormat(cf_upd)
                edit_cur.endEditBlock()
                doc.clearUndoRedoStacks()
            finally:
                self._ignore_history = prev_ignore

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
        if self._history_idx > 0:
            self._history_idx -= 1
            self._apply_history_snapshot(self._history[self._history_idx])

    def redo(self) -> None:
        if self._history_idx < len(self._history) - 1:
            self._history_idx += 1
            self._apply_history_snapshot(self._history[self._history_idx])

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.matches(QKeySequence.Undo):
            event.accept()
            self.undo()
            return
        if event.matches(QKeySequence.Redo) or (
            (event.modifiers() & Qt.ControlModifier)
            and (
                event.key() == Qt.Key_Y
                or (event.key() == Qt.Key_Z and bool(event.modifiers() & Qt.ShiftModifier))
            )
        ):
            event.accept()
            self.redo()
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
        with self._atomic_format_edit():
            covers_all = self._selection_covers_all()
            cur = self._target_cursor()
            fmt = QTextCharFormat()
            fmt.setFontFamilies([family])
            cur.mergeCharFormat(fmt)
            if covers_all:
                self.pdf_block.font_family = family

    def set_font_size_pt(self, size_pt: int) -> None:
        import math

        if isinstance(size_pt, bool) or not isinstance(size_pt, (int, float)) or not math.isfinite(float(size_pt)):
            return
        safe_pt = max(2.0, float(size_pt))
        with self._atomic_format_edit():
            covers_all = self._selection_covers_all()
            cur = self._target_cursor()
            fmt = QTextCharFormat()
            fmt.setFontPointSize(max(2.0, safe_pt * self.zoom))
            cur.mergeCharFormat(fmt)
            if covers_all:
                self.pdf_block.font_size = safe_pt
            self._on_contents_changed()

    def toggle_bold(self, active: bool | None = None) -> None:
        with self._atomic_format_edit():
            cur = self._target_cursor()
            state = self.current_format_state()
            target = (not state["bold"]) if active is None else active
            fmt = QTextCharFormat()
            fmt.setFontWeight(QFont.Bold if target else QFont.Normal)
            cur.mergeCharFormat(fmt)

    def toggle_italic(self, active: bool | None = None) -> None:
        with self._atomic_format_edit():
            cur = self._target_cursor()
            state = self.current_format_state()
            target = (not state["italic"]) if active is None else active
            fmt = QTextCharFormat()
            fmt.setFontItalic(target)
            cur.mergeCharFormat(fmt)

    def toggle_underline(self, active: bool | None = None) -> None:
        with self._atomic_format_edit():
            cur = self._target_cursor()
            state = self.current_format_state()
            target = (not state["underline"]) if active is None else active
            fmt = QTextCharFormat()
            fmt.setFontUnderline(target)
            cur.mergeCharFormat(fmt)

    def toggle_strike(self, active: bool | None = None) -> None:
        with self._atomic_format_edit():
            cur = self._target_cursor()
            state = self.current_format_state()
            target = (not state["strike"]) if active is None else active
            fmt = QTextCharFormat()
            fmt.setFontStrikeOut(target)
            cur.mergeCharFormat(fmt)

    def set_text_color(self, color_hex: str) -> None:
        raw_col = color_hex if isinstance(color_hex, str) and color_hex.strip() else "#000000"
        qcol = QColor(raw_col)
        if not qcol.isValid():
            qcol = QColor("#000000")
        safe_hex = qcol.name()
        with self._atomic_format_edit():
            covers_all = self._selection_covers_all()
            cur = self._target_cursor()
            fmt = QTextCharFormat()
            fmt.setForeground(qcol)
            cur.mergeCharFormat(fmt)
            if covers_all:
                self.pdf_block.color_hex = safe_hex

    def set_alignment(self, align: str) -> None:
        align_key = align.strip().lower() if isinstance(align, str) else "left"
        mapping = {
            "left": Qt.AlignLeft,
            "center": Qt.AlignHCenter,
            "right": Qt.AlignRight,
            "justify": Qt.AlignJustify,
        }
        if align_key not in mapping:
            align_key = "left"
        with self._atomic_format_edit():
            cur = self.textCursor()
            covers_all = (self.document().blockCount() <= 1) or (
                cur.hasSelection() and self._selection_covers_all()
            )
            if not cur.hasSelection():
                cur.select(QTextCursor.BlockUnderCursor)
            bfmt = QTextBlockFormat()
            bfmt.setAlignment(mapping[align_key])
            cur.mergeBlockFormat(bfmt)
            if covers_all:
                self.pdf_block.align = align_key

    def clear_formatting(self) -> None:
        """Reset character formatting to this block's baseline font, size, color, and normal style."""
        with self._atomic_format_edit():
            covers_all = self._selection_covers_all()
            cur = self._target_cursor()
            fmt = QTextCharFormat()
            fmt.setFontFamilies([self._base_font_family])
            fmt.setFontPointSize(max(2.0, self._base_font_size * self.zoom))
            fmt.setFontWeight(QFont.Normal)
            fmt.setFontItalic(False)
            fmt.setFontUnderline(False)
            fmt.setFontStrikeOut(False)
            fmt.setForeground(QColor(self._base_color_hex))
            cur.mergeCharFormat(fmt)
            if covers_all:
                self.pdf_block.font_family = self._base_font_family
                self.pdf_block.font_size = self._base_font_size
                self.pdf_block.color_hex = self._base_color_hex
            self._on_contents_changed()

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
