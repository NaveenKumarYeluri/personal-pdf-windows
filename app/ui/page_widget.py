"""Interactive high-DPI PDF page canvas supporting editing, selection, ink, stamps, and overlays."""

from __future__ import annotations

import math
import uuid

import pymupdf
import shiboken6
from PySide6.QtCore import QEvent, QObject, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QFont,
    QFontMetricsF,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QTextDocument,
)
from PySide6.QtWidgets import (
    QApplication,
    QColorDialog,
    QComboBox,
    QInputDialog,
    QLineEdit,
    QMenu,
    QScrollArea,
    QToolTip,
    QWidget,
)

from app.core.ligatures import heal_pdf_text
from app.core.models import (
    FloatingTextBox,
    InkStroke,
    RedactionBox,
    SearchHit,
    ShapeItem,
    StampItem,
    StickyNote,
    TextBlock,
    TextEditOp,
    TextMarkup,
    WhiteoutBox,
)
from app.core.pdf_engine import PDFDocumentEngine, qt_html_to_clean_html
from app.ui.icons import make_eraser_cursor
from app.ui.text_editor import InPlaceTextEditor


def _qcolor(hex_str: str, alpha: float = 1.0) -> QColor:
    raw = hex_str.strip() if isinstance(hex_str, str) and hex_str.strip() else "#000000"
    c = QColor(raw)
    if not c.isValid():
        c = QColor("#000000")
    if isinstance(alpha, bool):
        safe_a = 1.0
    else:
        try:
            fa = float(alpha)
            safe_a = fa if math.isfinite(fa) else 1.0
        except (TypeError, ValueError):
            safe_a = 1.0
    c.setAlphaF(max(0.0, min(1.0, safe_a)))
    return c


class PDFPageWidget(QWidget):
    """Single PDF page display with interactive annotation & vector text-edit overlays."""

    inPlaceEditorOpened = Signal(object, object)  # (page_widget, editor)
    inPlaceEditorClosed = Signal(object, object)  # (page_widget, editor)
    inPlaceEditCommitted = Signal(int, object)  # (page_idx, TextEditOp)
    annotationAdded = Signal(int, str, object)  # (page_idx, kind, item)
    annotationRemoved = Signal(int, str, object)
    annotationModified = Signal(int, str, object, str, object, object)  # (page_idx, kind, item, prop, old_val, new_val)
    itemSelected = Signal(object, object)  # (page_widget, item)
    duplicateRequested = Signal(object, object)  # (page_widget, item)
    applyRedactionsRequested = Signal()
    pageInteracted = Signal(int)
    linkClicked = Signal(dict)
    formFieldEdited = Signal(int, int, object, object)  # (page_idx, widget_idx, old_val, new_val)

    def __init__(
        self,
        engine: PDFDocumentEngine,
        page_idx: int,
        zoom: float = 1.0,
        rotation: int = 0,
        accent_color: str = "#ea2e3f",
        defer_render: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.engine = engine
        self.page_idx = page_idx
        self.zoom = zoom
        self.rotation = rotation
        self.accent_color = accent_color

        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)

        self._pixmap: QPixmap | None = None
        self._pixmap_rotation: int = rotation % 360
        self._pixmap_stale: bool = True
        self._defer_paint_render: bool = False
        self.invert_pages: bool = False
        self._page_w_pt = 595.28
        self._page_h_pt = 841.89

        # Current tool state (synchronized by MainWindow)
        self.active_tool: str = "select"  # select, pan, edit_text, add_text, pen, highlighter, eraser, note, rect, ellipse, line, arrow, whiteout, redact, underline, strikethrough, highlight_sel
        self.tool_color: str = "#ef4444"
        self.tool_width: float = 3.0
        self.tool_opacity: float = 1.0
        self.tool_font: str = "Calibri"
        self.tool_font_size: int = 12

        # Search hits on this page
        self.search_hits: list[SearchHit] = []
        self.active_hit_idx: int = -1

        # Transient interaction state
        self._hover_block: TextBlock | None = None
        self._drawing_points: list[tuple[float, float]] = []
        self._shape_start: tuple[float, float] | None = None
        self._shape_cur: tuple[float, float] | None = None
        self._sel_start: tuple[float, float] | None = None
        self._sel_cur: tuple[float, float] | None = None
        self._selected_quads: list[tuple[float, float, float, float]] = []
        self._selected_text: str = ""

        # Selected overlay object (stamp, whiteout, redaction, floating textbox)
        self.selected_item: object | None = None
        self._drag_mode: str = ""  # "move", "resize", "rotate", "move_note", "move_shape", "resize_shape", "resize_line_p0", "resize_line_p1", "move_ink", or "resize_ink"
        self._drag_start_pt: tuple[float, float] = (0.0, 0.0)
        self._drag_orig_rect: tuple[float, float, float, float] = (0, 0, 0, 0)
        self._drag_orig_pos: tuple[float, float] = (0.0, 0.0)
        self._drag_orig_points: list[tuple[float, float]] = []
        self._drag_orig_bounds: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
        self._drag_orig_font_size: float = 18.0
        self._drag_orig_rotation: float = 0.0
        self._drag_start_angle: float = 0.0
        self._drag_orig_state: dict | None = None
        self._panning: bool = False
        self._pan_last_global: QPointF | None = None
        self._stamp_pixmap_cache: dict[tuple[str, int], QPixmap] = {}
        self._last_render_sig: tuple | None = None
        self._hover_widget: dict | None = None
        self._active_form_editor: QWidget | None = None
        self._active_form_commit = None
        self._sel_dragged: bool = False

        self.active_editor: InPlaceTextEditor | None = None
        if defer_render:
            self._sync_display_size_only()
        else:
            self.refresh_render()

    def _expected_render_sig(self) -> tuple:
        dpr = max(1.0, float(self.devicePixelRatioF()))
        page_rev = self.engine.get_page_render_revision(self.page_idx)
        return (
            id(self.engine),
            page_rev,
            self.page_idx,
            round(self.zoom, 4),
            self.rotation % 360,
            round(dpr, 2),
            bool(self.invert_pages),
        )

    def _sync_display_size_only(self) -> None:
        if self.page_idx >= self.engine.page_count:
            return
        w_pt, h_pt = self.engine.get_page_size(self.page_idx)
        self._page_w_pt, self._page_h_pt = w_pt, h_pt
        rot = self.rotation % 360
        disp_w_pt, disp_h_pt = (h_pt, w_pt) if rot in (90, 270) else (w_pt, h_pt)
        self.setFixedSize(max(50, int(round(disp_w_pt * self.zoom))), max(50, int(round(disp_h_pt * self.zoom))))
        self._pixmap_stale = self._pixmap is None or self._last_render_sig != self._expected_render_sig()
        if self.active_editor is not None:
            if shiboken6.isValid(self.active_editor):
                self.active_editor.sync_zoom(self.zoom)
            else:
                self.active_editor = None

    def needs_render(self) -> bool:
        return self._pixmap is None or self._last_render_sig != self._expected_render_sig()

    def refresh_render(self) -> None:
        """Re-render PDF page pixmap from MuPDF onto crisp white paper at HiDPI resolution."""
        if self.page_idx >= self.engine.page_count:
            return
        dpr = max(1.0, float(self.devicePixelRatioF()))
        sig = self._expected_render_sig()
        if self._pixmap is not None and self._last_render_sig == sig:
            self._pixmap_stale = False
            if self.active_editor is not None:
                if shiboken6.isValid(self.active_editor):
                    self.active_editor.sync_zoom(self.zoom)
                else:
                    self.active_editor = None
            self.update()
            return

        w_pt, h_pt = self.engine.get_page_size(self.page_idx)
        self._page_w_pt, self._page_h_pt = w_pt, h_pt

        samples, px_w, px_h, stride = self.engine.render_page_rgb(
            self.page_idx, zoom=self.zoom * dpr, rotation=self.rotation
        )
        img = QImage(samples, px_w, px_h, stride, QImage.Format_RGB888).copy()
        if self.invert_pages:
            img.invertPixels()
        img.setDevicePixelRatio(dpr)
        self._pixmap = QPixmap.fromImage(img)
        self._pixmap_rotation = self.rotation % 360
        self._pixmap_stale = False
        self._last_render_sig = sig

        disp_w = max(50, int(round(px_w / dpr)))
        disp_h = max(50, int(round(px_h / dpr)))
        self.setFixedSize(disp_w, disp_h)

        if self.active_editor is not None:
            if shiboken6.isValid(self.active_editor):
                self.active_editor.sync_zoom(self.zoom)
            else:
                self.active_editor = None
        self.update()

    def set_view_params(self, zoom: float, rotation: int, render_now: bool = True, defer_paint: bool = False) -> None:
        if abs(zoom - self.zoom) > 1e-4 or (rotation % 360) != (self.rotation % 360):
            self.close_active_form_editor()
        self.zoom = zoom
        self.rotation = rotation
        self._defer_paint_render = defer_paint
        if render_now:
            self.refresh_render()
        else:
            self._sync_display_size_only()
            self.update()

    def set_tool_state(
        self,
        tool: str,
        color: str | None = None,
        width: float | None = None,
        opacity: float | None = None,
        font_family: str | None = None,
        font_size: int | None = None,
    ) -> None:
        self.active_tool = tool
        if color is not None:
            self.tool_color = color
        if width is not None:
            self.tool_width = width
        if opacity is not None:
            self.tool_opacity = opacity
        if font_family is not None:
            self.tool_font = font_family
        if font_size is not None:
            self.tool_font_size = font_size

        if tool != "edit_text":
            self._hover_block = None
        if tool != "select":
            self._hover_widget = None
            self.close_active_form_editor()
        if tool not in ("select", "underline", "strikethrough", "highlight_sel"):
            self._sel_start = None
            self._sel_cur = None
            self._sel_dragged = False
            self._selected_quads = []
            self._selected_text = ""
        self._panning = False
        self._pan_last_global = None
        self._apply_tool_cursor()
        self.update()

    def _apply_tool_cursor(self) -> None:
        tool = self.active_tool
        if tool == "pan":
            self.setCursor(Qt.OpenHandCursor)
        elif tool in ("edit_text", "select"):
            self.setCursor(Qt.IBeamCursor if tool == "select" else Qt.ArrowCursor)
        elif tool == "add_text":
            self.setCursor(Qt.IBeamCursor)
        elif tool == "eraser":
            self.setCursor(make_eraser_cursor())
        elif tool in ("pen", "highlighter", "rect", "ellipse", "line", "arrow", "whiteout", "redact"):
            self.setCursor(Qt.CrossCursor)
        else:
            self.setCursor(Qt.ArrowCursor)

    def _to_display_pt(self, px: float, py: float) -> QPointF:
        rot = self.rotation % 360
        if rot == 90:
            return QPointF((self._page_h_pt - py) * self.zoom, px * self.zoom)
        if rot == 180:
            return QPointF((self._page_w_pt - px) * self.zoom, (self._page_h_pt - py) * self.zoom)
        if rot == 270:
            return QPointF(py * self.zoom, (self._page_w_pt - px) * self.zoom)
        return QPointF(px * self.zoom, py * self.zoom)

    def _pdf_rect_to_display_qrect(self, r: tuple[float, float, float, float]) -> QRect:
        p0 = self._to_display_pt(r[0], r[1])
        p1 = self._to_display_pt(r[2], r[3])
        x0 = int(round(min(p0.x(), p1.x())))
        y0 = int(round(min(p0.y(), p1.y())))
        x1 = int(round(max(p0.x(), p1.x())))
        y1 = int(round(max(p0.y(), p1.y())))
        return QRect(x0, y0, max(20, x1 - x0), max(18, y1 - y0))

    def close_active_form_editor(self) -> None:
        fe = self._active_form_editor
        self._active_form_editor = None
        self._active_form_commit = None
        if fe is not None and shiboken6.isValid(fe):
            fe.hide()
            fe.deleteLater()

    def commit_active_form_editor(self) -> None:
        cb = self._active_form_commit
        if cb is not None:
            cb()
        else:
            self.close_active_form_editor()

    def _find_scroll_area(self) -> QScrollArea | None:
        parent = self.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea):
                return parent
            parent = parent.parentWidget()
        return None

    def _to_pdf_pt(self, pos: QPointF) -> tuple[float, float]:
        wx, wy = float(pos.x()) / self.zoom, float(pos.y()) / self.zoom
        rot = self.rotation % 360
        if rot == 90:
            return wy, self._page_h_pt - wx
        if rot == 180:
            return self._page_w_pt - wx, self._page_h_pt - wy
        if rot == 270:
            return self._page_w_pt - wy, wx
        return wx, wy

    def _to_widget_rect(self, r: tuple[float, float, float, float]) -> QRectF:
        return QRectF(
            r[0] * self.zoom,
            r[1] * self.zoom,
            (r[2] - r[0]) * self.zoom,
            (r[3] - r[1]) * self.zoom,
        )

    def _rotation_handle_pdf_pos(self, item: StampItem) -> tuple[float, float]:
        x0, y0, x1, _y1 = item.rect
        cx = (x0 + x1) / 2.0
        hy = max(8.0 / max(0.25, self.zoom), y0 - 20.0 / max(0.25, self.zoom))
        return cx, hy

    def _hit_selected_handle(self, px: float, py: float) -> tuple[object | None, str]:
        """Return (selected_item, handle_mode) if (px, py) hits an active resize/rotate/endpoint handle."""
        item = self.selected_item
        if item is None or getattr(item, "locked", False):
            return None, ""
        kind, _ = self._store_for_overlay_item(item)
        if kind is None:
            return None, ""
        tol = 9.0 / max(0.25, self.zoom)
        if isinstance(item, StampItem):
            hx, hy = self._rotation_handle_pdf_pos(item)
            if math.hypot(px - hx, py - hy) <= tol:
                return item, "rotate"
        if isinstance(item, (StampItem, FloatingTextBox, WhiteoutBox, RedactionBox)):
            _x0, _y0, x1, y1 = item.rect
            if abs(px - x1) <= 10.0 / max(0.25, self.zoom) and abs(py - y1) <= 10.0 / max(0.25, self.zoom):
                return item, "resize"
            return None, ""
        if isinstance(item, ShapeItem):
            if item.shape_type in ("line", "arrow"):
                x0, y0, x1, y1 = item.rect
                if math.hypot(px - x1, py - y1) <= tol:
                    return item, "resize_line_p1"
                if math.hypot(px - x0, py - y0) <= tol:
                    return item, "resize_line_p0"
                return None, ""
            bounds = self._annotation_bounds(item)
            if bounds is not None and abs(px - bounds[2]) <= tol and abs(py - bounds[3]) <= tol:
                return item, "resize_shape"
            return None, ""
        if isinstance(item, InkStroke) and item.points:
            bounds = self._annotation_bounds(item)
            if bounds is not None and abs(px - bounds[2]) <= tol and abs(py - bounds[3]) <= tol:
                return item, "resize_ink"
        return None, ""

    def _hit_overlay_item(self, px: float, py: float) -> tuple[object | None, str]:
        """Return (item, handle_mode) if (px, py) hits a stamp, watermark, textbox, whiteout, or redaction."""
        if (
            isinstance(self.selected_item, StampItem)
            and not getattr(self.selected_item, "locked", False)
            and self.selected_item in self.engine.stamps.get(self.page_idx, [])
        ):
            hx, hy = self._rotation_handle_pdf_pos(self.selected_item)
            if math.hypot(px - hx, py - hy) <= 9.0 / max(0.25, self.zoom):
                return self.selected_item, "rotate"

        candidates = (
            list(self.engine.whiteouts.get(self.page_idx, []))
            + list(self.engine.redactions.get(self.page_idx, []))
            + list(self.engine.stamps.get(self.page_idx, []))
            + list(self.engine.text_boxes.get(self.page_idx, []))
        )
        for item in reversed(candidates):
            x0, y0, x1, y1 = item.rect
            if abs(px - x1) <= 10.0 / max(0.25, self.zoom) and abs(py - y1) <= 10.0 / max(0.25, self.zoom):
                return item, "resize"
            rot = float(getattr(item, "rotation", 0.0) or 0.0)
            if abs(rot) > 1e-3:
                cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
                hw, hh = (x1 - x0) / 2.0, (y1 - y0) / 2.0
                rad = math.radians(-rot)
                dx, dy = px - cx, py - cy
                lx = dx * math.cos(rad) - dy * math.sin(rad)
                ly = dx * math.sin(rad) + dy * math.cos(rad)
                if -hw <= lx <= hw and -hh <= ly <= hh:
                    return item, "move"
            elif x0 <= px <= x1 and y0 <= py <= y1:
                return item, "move"
        return None, ""

    @staticmethod
    def _dist_to_segment(px: float, py: float, x0: float, y0: float, x1: float, y1: float) -> float:
        dx, dy = x1 - x0, y1 - y0
        seg_len_sq = dx * dx + dy * dy
        if seg_len_sq <= 1e-6:
            return math.hypot(px - x0, py - y0)
        t = max(0.0, min(1.0, ((px - x0) * dx + (py - y0) * dy) / seg_len_sq))
        return math.hypot(px - (x0 + t * dx), py - (y0 + t * dy))

    @classmethod
    def _hits_shape(cls, sh: ShapeItem, px: float, py: float, tol: float) -> bool:
        r = sh.rect
        if sh.shape_type in ("line", "arrow"):
            return cls._dist_to_segment(px, py, r[0], r[1], r[2], r[3]) <= tol
        x0, y0 = min(r[0], r[2]), min(r[1], r[3])
        x1, y1 = max(r[0], r[2]), max(r[1], r[3])
        if not ((x0 - tol) <= px <= (x1 + tol) and (y0 - tol) <= py <= (y1 + tol)):
            return False
        if sh.shape_type == "ellipse":
            rx = (x1 - x0) / 2.0
            ry = (y1 - y0) / 2.0
            if rx <= tol or ry <= tol:
                return True
            cx = (x0 + x1) / 2.0
            cy = (y0 + y1) / 2.0
            dx = px - cx
            dy = py - cy
            in_outer = (dx / (rx + tol)) ** 2 + (dy / (ry + tol)) ** 2 <= 1.0
            out_inner = (dx / (rx - tol)) ** 2 + (dy / (ry - tol)) ** 2 >= 1.0
            return in_outer and out_inner
        on_h_edge = abs(px - x0) <= tol or abs(px - x1) <= tol
        on_v_edge = abs(py - y0) <= tol or abs(py - y1) <= tol
        return on_h_edge or on_v_edge

    @classmethod
    def _hits_ink_stroke(cls, st: InkStroke, px: float, py: float, tol: float) -> bool:
        pts = st.points
        if not pts:
            return False
        if len(pts) == 1:
            return math.hypot(pts[0][0] - px, pts[0][1] - py) <= tol
        return any(
            cls._dist_to_segment(px, py, pts[i - 1][0], pts[i - 1][1], pts[i][0], pts[i][1]) <= tol
            for i in range(1, len(pts))
        )

    def _hit_vector_annotation(self, px: float, py: float) -> tuple[object | None, str]:
        """Return (annotation, mode) for shapes, ink strokes, or text markups."""
        for sh in reversed(self.engine.shapes.get(self.page_idx, [])):
            tol = max(6.0 / max(0.25, self.zoom), sh.stroke_width + 4.0)
            if self._hits_shape(sh, px, py, tol):
                return sh, "move_shape"

        for st in reversed(self.engine.ink_strokes.get(self.page_idx, [])):
            tol = max(6.0 / max(0.25, self.zoom), st.stroke_width + 4.0)
            if self._hits_ink_stroke(st, px, py, tol):
                return st, "move_ink"

        for mk in reversed(self.engine.markups.get(self.page_idx, [])):
            if any(r[0] <= px <= r[2] and r[1] <= py <= r[3] for r in mk.rects):
                return mk, "select_only"
        return None, ""

    @staticmethod
    def _annotation_bounds(item: object) -> tuple[float, float, float, float] | None:
        if isinstance(item, StickyNote):
            return (item.x - 12.0, item.y - 12.0, item.x + 12.0, item.y + 12.0)
        if isinstance(item, InkStroke) and item.points:
            xs = [p[0] for p in item.points]
            ys = [p[1] for p in item.points]
            pad = max(3.0, item.stroke_width / 2.0)
            return (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)
        if isinstance(item, TextMarkup) and item.rects:
            return (
                min(r[0] for r in item.rects),
                min(r[1] for r in item.rects),
                max(r[2] for r in item.rects),
                max(r[3] for r in item.rects),
            )
        if hasattr(item, "rect"):
            r = item.rect
            return (min(r[0], r[2]), min(r[1], r[3]), max(r[0], r[2]), max(r[1], r[3]))
        return None

    def open_editor_for_block(self, blk: TextBlock, is_new: bool = False) -> InPlaceTextEditor:
        """Open a native QTextEdit directly over blk."""
        if self.active_editor is not None:
            self.commit_active_editor()

        display_blk = TextBlock(
            block_id=blk.block_id,
            page_idx=blk.page_idx,
            rect=blk.rect,
            plain_text=blk.full_edit_text or blk.plain_text,
            html=blk.full_edit_html or blk.html,
            font_family=blk.font_family,
            font_size=blk.font_size,
            is_bold=blk.is_bold,
            is_italic=blk.is_italic,
            color_hex=blk.color_hex,
            line_height_ratio=blk.line_height_ratio,
            align=blk.align,
            base_page_idx=blk.base_page_idx,
            base_block_id=blk.base_block_id,
            base_rect=blk.base_rect,
        )
        effective_is_new = is_new or getattr(blk, "is_new_block", False) or blk.block_id.startswith("new_")
        editor = InPlaceTextEditor(
            block=display_blk,
            zoom=self.zoom,
            accent_color=self.accent_color,
            is_new_block=effective_is_new,
            reflow_enabled=True,
            parent=self,
        )
        x0, y0, x1, y1 = blk.rect
        editor.setGeometry(
            int(x0 * self.zoom) - 2,
            int(y0 * self.zoom) - 2,
            max(80, int((x1 - x0) * self.zoom) + 8),
            max(28, int((y1 - y0) * self.zoom) + 6),
        )
        editor.commitRequested.connect(lambda _ed: self.commit_active_editor())
        editor.revertRequested.connect(lambda _ed: self.cancel_active_editor())
        editor.show()
        editor.setFocus()
        self.active_editor = editor
        self.inPlaceEditorOpened.emit(self, editor)
        return editor

    def commit_active_editor(self) -> TextEditOp | None:
        ed = self.active_editor
        if ed is None:
            return None
        self.active_editor = None
        if not shiboken6.isValid(ed):
            self.inPlaceEditorClosed.emit(self, ed)
            return None

        blk = ed.pdf_block
        user_modified = ed.has_user_changes()
        new_text = ed.toPlainText().strip()
        raw_unscaled = ed.export_unscaled_html() if user_modified else ""
        initial_plain = getattr(ed, "_initial_plain_text", blk.plain_text.strip())
        initial_unscaled = getattr(ed, "_initial_unscaled_html", "")
        reflow_flag = ed.reflow_enabled
        is_new = ed.is_new_block
        ed.hide()
        ed.deleteLater()
        self.inPlaceEditorClosed.emit(self, ed)

        if not user_modified:
            return None

        target_page_idx = blk.base_page_idx if blk.base_page_idx >= 0 else self.page_idx
        target_block_id = blk.base_block_id or blk.block_id
        target_base_rect = blk.base_rect or blk.rect
        already_committed = target_block_id in self.engine.in_place_edits.get(target_page_idx, {})

        # Skip empty newly created blocks that were never committed
        if is_new and not new_text and not already_committed:
            return None

        clean_html = qt_html_to_clean_html(
            raw_unscaled,
            default_font=blk.font_family,
            default_size_pt=blk.font_size,
            default_color=blk.color_hex,
            line_height_ratio=blk.line_height_ratio,
        )
        initial_clean_html = (
            qt_html_to_clean_html(
                initial_unscaled,
                default_font=blk.font_family,
                default_size_pt=blk.font_size,
                default_color=blk.color_hex,
                line_height_ratio=blk.line_height_ratio,
            )
            if initial_unscaled
            else blk.html
        )

        # Skip committing unchanged blocks (including already-committed added blocks)
        if (not is_new or already_committed) and new_text == initial_plain and (
            clean_html == initial_clean_html or clean_html == blk.html
        ):
            return None

        op = TextEditOp(
            edit_id=uuid.uuid4().hex[:10],
            page_idx=target_page_idx,
            orig_rect=target_base_rect,
            target_rect=target_base_rect,
            original_text=blk.plain_text,
            original_html=blk.html,
            new_text=new_text,
            new_html=clean_html,
            font_family=blk.font_family,
            font_size=blk.font_size,
            color_hex=blk.color_hex,
            line_height_ratio=blk.line_height_ratio,
            reflow_enabled=reflow_flag,
            is_new_block=is_new,
            block_id=target_block_id,
        )
        self.inPlaceEditCommitted.emit(target_page_idx, op)
        return op

    def cancel_active_editor(self) -> None:
        ed = self.active_editor
        if ed is None:
            return
        self.active_editor = None
        if shiboken6.isValid(ed):
            ed.hide()
            ed.deleteLater()
        self.inPlaceEditorClosed.emit(self, ed)

    def clear_text_selection(self) -> None:
        self._selected_quads = []
        self._selected_text = ""
        self.update()

    def get_selected_text(self) -> str:
        return self._selected_text

    def get_selected_quads(self) -> list[tuple[float, float, float, float]]:
        return list(self._selected_quads)

    def _begin_item_drag(self, item: object, mode: str, px: float, py: float) -> None:
        self._selected_quads = []
        self._selected_text = ""
        self.selected_item = item
        self.itemSelected.emit(self, item)
        if getattr(item, "locked", False) or mode == "select_only":
            self.update()
            return
        self._drag_mode = mode
        self._drag_start_pt = (px, py)
        if isinstance(item, StickyNote):
            self._drag_orig_pos = item.pos
        elif isinstance(item, InkStroke):
            self._drag_orig_points = list(item.points)
            self._drag_orig_bounds = self._annotation_bounds(item) or (0.0, 0.0, 0.0, 0.0)
        else:
            self._drag_orig_rect = item.rect
            if isinstance(item, StampItem):
                self._drag_orig_font_size = float(item.font_size)
                self._drag_orig_rotation = float(item.rotation)
                cx = (item.rect[0] + item.rect[2]) / 2.0
                cy = (item.rect[1] + item.rect[3]) / 2.0
                self._drag_start_angle = math.degrees(math.atan2(py - cy, px - cx))
                self._drag_orig_state = self._stamp_state_snapshot(item)
            else:
                self._drag_orig_state = None
        self.update()

    def _select_topmost_item_in_rect(self, sel_rect: tuple[float, float, float, float]) -> bool:
        rx0, ry0, rx1, ry1 = sel_rect
        if (rx1 - rx0) < 4.0 and (ry1 - ry0) < 4.0:
            return False
        candidates = (
            list(self.engine.markups.get(self.page_idx, []))
            + list(self.engine.ink_strokes.get(self.page_idx, []))
            + list(self.engine.shapes.get(self.page_idx, []))
            + list(self.engine.sticky_notes.get(self.page_idx, []))
            + list(self.engine.whiteouts.get(self.page_idx, []))
            + list(self.engine.redactions.get(self.page_idx, []))
            + list(self.engine.stamps.get(self.page_idx, []))
            + list(self.engine.text_boxes.get(self.page_idx, []))
        )
        for item in reversed(candidates):
            b = self._annotation_bounds(item)
            if b is not None and b[0] <= rx1 and b[2] >= rx0 and b[1] <= ry1 and b[3] >= ry0:
                self.selected_item = item
                self.itemSelected.emit(self, item)
                return True
        return False

    def mousePressEvent(self, event: QMouseEvent) -> None:
        prev_tool = self.active_tool
        had_active_editor = self.active_editor is not None
        self.pageInteracted.emit(self.page_idx)
        if not shiboken6.isValid(self) or self.parent() is None:
            return
        if event.button() != Qt.LeftButton:
            return super().mousePressEvent(event)

        px, py = self._to_pdf_pt(event.position())

        # Clicking outside active editor commits it first
        if self.active_editor is not None:
            self.commit_active_editor()
            if not shiboken6.isValid(self) or self.parent() is None:
                return

        # Clicking outside an active Add Text editor commits/closes it and returns to Edit Text
        # without immediately spawning another placeholder box at the clicked location.
        if prev_tool == "add_text" and (had_active_editor or self.active_tool != "add_text"):
            return
        if self._active_form_editor is not None:
            self.commit_active_form_editor()

        if self.active_tool == "pan":
            self._panning = True
            self._pan_last_global = event.globalPosition()
            self.setCursor(Qt.ClosedHandCursor)
            event.accept()
            return

        if self.active_tool in ("edit_text", "add_text") and (self.rotation % 360) != 0:
            win = self.window()
            if hasattr(win, "statusBar") and win.statusBar():
                win.statusBar().showMessage("Reset view rotation to 0° to edit or add text in-place")
            return

        # Check active selection handles, topmost sticky notes, then overlay item drag/resize
        if self.active_tool in ("select", "edit_text", "move", "stamp", "whiteout", "redact"):
            h_item, h_mode = self._hit_selected_handle(px, py)
            if h_item is not None and (
                self.active_tool == "select"
                or isinstance(h_item, (StampItem, FloatingTextBox, WhiteoutBox, RedactionBox))
            ):
                self._begin_item_drag(h_item, h_mode, px, py)
                return

        if self.active_tool in ("select", "note", "edit_text", "move"):
            note = self._find_sticky_note_at(px, py)
            if note is not None:
                self._begin_item_drag(note, "move_note", px, py)
                return

        if self.active_tool in ("select", "edit_text", "move", "stamp", "whiteout", "redact"):
            hit, mode = self._hit_overlay_item(px, py)
            if hit is not None:
                self._begin_item_drag(hit, mode, px, py)
                return

        if self.active_tool == "select":
            fw = self.engine.find_form_widget_at(self.page_idx, px, py)
            if fw is not None and not fw["is_readonly"]:
                self._activate_form_widget(fw)
                return
            vhit, vmode = self._hit_vector_annotation(px, py)
            if vhit is not None:
                self._begin_item_drag(vhit, vmode, px, py)
                return

        if self.selected_item is not None and self.active_tool in ("select", "edit_text", "move", "stamp", "whiteout", "redact", "note"):
            self.selected_item = None
            self.itemSelected.emit(self, None)
            self.update()

        if self.active_tool == "edit_text":
            blk = self.engine.find_block_at(self.page_idx, px, py)
            if blk is not None:
                self.open_editor_for_block(blk, is_new=False)
                return

        if self.active_tool == "add_text":
            self._add_new_text_at(px, py)
            return

        if self.active_tool in ("pen", "highlighter"):
            self._drawing_points = [(px, py)]
            self.update()
            return

        if self.active_tool in ("rect", "ellipse", "line", "arrow", "whiteout", "redact"):
            self._shape_start = (px, py)
            self._shape_cur = (px, py)
            self.update()
            return

        if self.active_tool == "note":
            self._add_sticky_note_at(px, py)
            return

        if self.active_tool == "eraser":
            self._erase_at(px, py)
            return

        if self.active_tool in ("select", "underline", "strikethrough", "highlight_sel"):
            self._sel_start = (px, py)
            self._sel_cur = (px, py)
            self._sel_dragged = False
            self._selected_quads = []
            self._selected_text = ""
            self.update()
            return

        super().mousePressEvent(event)

    @staticmethod
    def _compute_resized_rect(
        ox0: float,
        oy0: float,
        ox1: float,
        oy1: float,
        dx: float,
        dy: float,
        max_x: float,
        max_y: float,
        min_w: float,
        min_h: float,
        keep_aspect: bool = False,
    ) -> tuple[float, float, float, float]:
        nx1 = max(ox0 + min_w, min(max_x, ox1 + dx))
        ny1 = max(oy0 + min_h, min(max_y, oy1 + dy))
        if keep_aspect:
            ow = max(1e-3, ox1 - ox0)
            oh = max(1e-3, oy1 - oy0)
            scale = (nx1 - ox0) / ow if abs(dx) >= abs(dy) else (ny1 - oy0) / oh
            max_scale = min((max_x - ox0) / ow, (max_y - oy0) / oh)
            min_scale = max(min_w / ow, min_h / oh)
            scale = max(min_scale, min(max_scale, scale))
            nx1 = ox0 + ow * scale
            ny1 = oy0 + oh * scale
        return (ox0, oy0, nx1, ny1)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._panning and self._pan_last_global is not None:
            cur_g = event.globalPosition()
            dx = int(round(cur_g.x() - self._pan_last_global.x()))
            dy = int(round(cur_g.y() - self._pan_last_global.y()))
            self._pan_last_global = cur_g
            sa = self._find_scroll_area()
            if sa is not None:
                sa.horizontalScrollBar().setValue(sa.horizontalScrollBar().value() - dx)
                sa.verticalScrollBar().setValue(sa.verticalScrollBar().value() - dy)
            event.accept()
            return

        px, py = self._to_pdf_pt(event.position())

        if self._drag_mode and self.selected_item is not None:
            dx = px - self._drag_start_pt[0]
            dy = py - self._drag_start_pt[1]
            if self._drag_mode == "move_note" and isinstance(self.selected_item, StickyNote):
                nx = max(12.0, min(self._page_w_pt - 12.0, self._drag_orig_pos[0] + dx))
                ny = max(12.0, min(self._page_h_pt - 12.0, self._drag_orig_pos[1] + dy))
                self.selected_item.pos = (nx, ny)
                self.update()
                return
            if self._drag_mode == "move_ink" and isinstance(self.selected_item, InkStroke):
                orig_pts = self._drag_orig_points
                if orig_pts:
                    xs = [p[0] for p in orig_pts]
                    ys = [p[1] for p in orig_pts]
                    dx_c = max(-min(xs), min(self._page_w_pt - max(xs), dx))
                    dy_c = max(-min(ys), min(self._page_h_pt - max(ys), dy))
                    self.selected_item.points = [(x + dx_c, y + dy_c) for x, y in orig_pts]
                self.update()
                return
            if self._drag_mode == "resize_ink" and isinstance(self.selected_item, InkStroke):
                orig_pts = self._drag_orig_points
                if orig_pts:
                    px0 = min(p[0] for p in orig_pts)
                    py0 = min(p[1] for p in orig_pts)
                    px1 = max(p[0] for p in orig_pts)
                    py1 = max(p[1] for p in orig_pts)
                    pw_span = px1 - px0
                    ph_span = py1 - py0
                    sx = max(4.0, min(self._page_w_pt - px0, pw_span + dx)) / pw_span if pw_span >= 2.0 else 1.0
                    sy = max(4.0, min(self._page_h_pt - py0, ph_span + dy)) / ph_span if ph_span >= 2.0 else 1.0
                    self.selected_item.points = [
                        (
                            max(0.0, min(self._page_w_pt, px0 + (x - px0) * sx)),
                            max(0.0, min(self._page_h_pt, py0 + (y - py0) * sy)),
                        )
                        for x, y in orig_pts
                    ]
                self.update()
                return
            ox0, oy0, ox1, oy1 = self._drag_orig_rect
            if self._drag_mode in ("move", "move_shape"):
                min_x, max_x = min(ox0, ox1), max(ox0, ox1)
                min_y, max_y = min(oy0, oy1), max(oy0, oy1)
                dx_clamped = max(-min_x, min(self._page_w_pt - max_x, dx))
                dy_clamped = max(-min_y, min(self._page_h_pt - max_y, dy))
                self.selected_item.rect = (
                    ox0 + dx_clamped,
                    oy0 + dy_clamped,
                    ox1 + dx_clamped,
                    oy1 + dy_clamped,
                )
            elif self._drag_mode == "resize_shape" and isinstance(self.selected_item, ShapeItem):
                nx0, ny0 = min(ox0, ox1), min(oy0, oy1)
                nx1_orig, ny1_orig = max(ox0, ox1), max(oy0, oy1)
                self.selected_item.rect = self._compute_resized_rect(
                    nx0,
                    ny0,
                    nx1_orig,
                    ny1_orig,
                    dx,
                    dy,
                    self._page_w_pt,
                    self._page_h_pt,
                    10.0,
                    10.0,
                    keep_aspect=bool(event.modifiers() & Qt.ShiftModifier),
                )
            elif self._drag_mode == "resize_line_p0" and isinstance(self.selected_item, ShapeItem):
                nx0 = max(0.0, min(self._page_w_pt, ox0 + dx))
                ny0 = max(0.0, min(self._page_h_pt, oy0 + dy))
                self.selected_item.rect = (nx0, ny0, ox1, oy1)
            elif self._drag_mode == "resize_line_p1" and isinstance(self.selected_item, ShapeItem):
                nx1 = max(0.0, min(self._page_w_pt, ox1 + dx))
                ny1 = max(0.0, min(self._page_h_pt, oy1 + dy))
                self.selected_item.rect = (ox0, oy0, nx1, ny1)
            elif self._drag_mode == "rotate" and isinstance(self.selected_item, StampItem):
                cx = (ox0 + ox1) / 2.0
                cy = (oy0 + oy1) / 2.0
                cur_angle = math.degrees(math.atan2(py - cy, px - cx))
                raw = self._drag_orig_rotation + (cur_angle - self._drag_start_angle)
                norm = ((raw + 180.0) % 360.0) - 180.0
                if event.modifiers() & Qt.ShiftModifier:
                    new_rot = float(round(norm / 15.0) * 15.0)
                else:
                    new_rot = float(round(norm, 1))
                self.selected_item.rotation = new_rot
                self.itemSelected.emit(self, self.selected_item)
                self.update()
                return
            elif self._drag_mode == "resize":
                new_rect = self._compute_resized_rect(
                    ox0,
                    oy0,
                    ox1,
                    oy1,
                    dx,
                    dy,
                    self._page_w_pt,
                    self._page_h_pt,
                    20.0,
                    16.0,
                    keep_aspect=bool(event.modifiers() & Qt.ShiftModifier),
                )
                self.selected_item.rect = new_rect
                if isinstance(self.selected_item, StampItem) and self.selected_item.kind in ("stamp", "watermark"):
                    orig_h = max(12.0, oy1 - oy0)
                    new_h = max(16.0, new_rect[3] - oy0)
                    self.selected_item.font_size = max(
                        8.0, min(160.0, round(self._drag_orig_font_size * (new_h / orig_h), 1))
                    )
            self.update()
            return

        if self._drawing_points:
            self._drawing_points.append((px, py))
            self.update()
            return

        if self._shape_start is not None:
            self._shape_cur = (px, py)
            self.update()
            return

        if self._sel_start is not None:
            self._sel_cur = (px, py)
            if math.hypot(px - self._sel_start[0], py - self._sel_start[1]) >= 3.0:
                self._sel_dragged = True
            self._update_text_selection()
            self.update()
            return

        if self.active_tool == "eraser" and (event.buttons() & Qt.LeftButton):
            self._erase_at(px, py)
            return

        if self.active_tool in ("select", "move", "stamp", "whiteout", "redact") or (
            self.active_tool == "edit_text" and (self.rotation % 360) == 0
        ):
            h_item, h_mode = self._hit_selected_handle(px, py)
            if h_item is not None and (
                self.active_tool == "select"
                or isinstance(h_item, (StampItem, FloatingTextBox, WhiteoutBox, RedactionBox))
            ):
                if h_mode == "rotate":
                    self.setCursor(Qt.PointingHandCursor)
                    QToolTip.showText(
                        event.globalPosition().toPoint(),
                        f"Drag to rotate ({int(round(getattr(h_item, 'rotation', 0.0)))}°)",
                        self,
                    )
                elif h_mode in ("resize_line_p0", "resize_line_p1"):
                    self.setCursor(Qt.CrossCursor)
                    QToolTip.hideText()
                else:
                    self.setCursor(Qt.SizeFDiagCursor)
                    QToolTip.hideText()
                return
            if self.active_tool in ("select", "move"):
                note = self._find_sticky_note_at(px, py)
                if note is not None:
                    self.setCursor(
                        Qt.ArrowCursor if getattr(note, "locked", False) else Qt.SizeAllCursor
                    )
                    QToolTip.showText(event.globalPosition().toPoint(), self._note_tooltip_text(note), self)
                    return
            hit, mode = self._hit_overlay_item(px, py)
            if hit is not None and not getattr(hit, "locked", False):
                if self._hover_block is not None:
                    self._hover_block = None
                    self.update()
                if mode == "rotate":
                    self.setCursor(Qt.PointingHandCursor)
                    QToolTip.showText(
                        event.globalPosition().toPoint(),
                        f"Drag to rotate ({int(round(getattr(hit, 'rotation', 0.0)))}°)",
                        self,
                    )
                else:
                    self.setCursor(Qt.SizeFDiagCursor if mode == "resize" else Qt.SizeAllCursor)
                    QToolTip.hideText()
                return

        if self.active_tool == "edit_text" and (self.rotation % 360) == 0:
            blk = self.engine.find_block_at(self.page_idx, px, py)
            if blk is not self._hover_block:
                self._hover_block = blk
                self.setCursor(Qt.IBeamCursor if blk else Qt.ArrowCursor)
                self.update()
            return

        if self.active_tool == "select":
            note = self._find_sticky_note_at(px, py)
            if note is not None:
                self.setCursor(
                    Qt.ArrowCursor if getattr(note, "locked", False) else Qt.SizeAllCursor
                )
                QToolTip.showText(event.globalPosition().toPoint(), self._note_tooltip_text(note), self)
                return
            fw = self.engine.find_form_widget_at(self.page_idx, px, py)
            if fw != self._hover_widget:
                self._hover_widget = fw
                self.update()
            if fw is not None and not fw["is_readonly"]:
                ft = fw["field_type"]
                self.setCursor(
                    Qt.IBeamCursor if ft == pymupdf.PDF_WIDGET_TYPE_TEXT else Qt.PointingHandCursor
                )
                return
            vhit, vmode = self._hit_vector_annotation(px, py)
            if vhit is not None:
                self.setCursor(Qt.SizeAllCursor if vmode in ("move_shape", "move_ink") else Qt.PointingHandCursor)
                return
            lnk = self.engine.find_link_at(self.page_idx, px, py)
            if lnk is not None:
                self.setCursor(Qt.PointingHandCursor)
                if "page" in lnk and lnk["page"] >= 0:
                    QToolTip.showText(
                        event.globalPosition().toPoint(), f"Go to Page {lnk['page'] + 1}", self
                    )
                elif lnk.get("uri"):
                    QToolTip.showText(event.globalPosition().toPoint(), str(lnk["uri"]), self)
                return
            self.setCursor(Qt.IBeamCursor)

        note = self._find_sticky_note_at(px, py)
        if note is not None:
            QToolTip.showText(event.globalPosition().toPoint(), self._note_tooltip_text(note), self)
        else:
            QToolTip.hideText()

        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._panning:
            self._panning = False
            self._pan_last_global = None
            self._apply_tool_cursor()
            event.accept()
            return

        if self._drag_mode:
            item = self.selected_item
            drag_mode = self._drag_mode
            orig_rect = self._drag_orig_rect
            orig_pos = self._drag_orig_pos
            orig_points = list(self._drag_orig_points)
            orig_state = self._drag_orig_state
            self._drag_mode = ""
            self._drag_orig_points = []
            self._drag_orig_state = None
            if drag_mode == "move_note" and isinstance(item, StickyNote) and item.pos != orig_pos:
                self.annotationModified.emit(self.page_idx, "note", item, "pos", orig_pos, item.pos)
            elif drag_mode in ("move_ink", "resize_ink") and isinstance(item, InkStroke):
                if item.points != orig_points:
                    self.annotationModified.emit(self.page_idx, "ink", item, "points", orig_points, list(item.points))
            elif drag_mode == "rotate" and isinstance(item, StampItem):
                if abs(float(item.rotation) - self._drag_orig_rotation) > 1e-4:
                    self.annotationModified.emit(
                        self.page_idx, "stamp", item, "rotation", self._drag_orig_rotation, item.rotation
                    )
            elif (
                drag_mode == "resize"
                and isinstance(item, StampItem)
                and item.kind in ("stamp", "watermark")
                and orig_state is not None
            ):
                new_state = self._stamp_state_snapshot(item)
                if new_state != orig_state:
                    self.annotationModified.emit(self.page_idx, "stamp", item, "overlay_state", orig_state, new_state)
            elif item is not None and hasattr(item, "rect") and item.rect != orig_rect:
                kind, _ = self._store_for_overlay_item(item)
                if kind is not None:
                    self.annotationModified.emit(self.page_idx, kind, item, "rect", orig_rect, item.rect)
            self.update()
            return

        if self._drawing_points:
            if len(self._drawing_points) >= 2:
                is_hl = self.active_tool == "highlighter"
                stroke = InkStroke(
                    page_idx=self.page_idx,
                    points=list(self._drawing_points),
                    color_hex=self.tool_color,
                    stroke_width=self.tool_width,
                    opacity=self.tool_opacity if is_hl else 1.0,
                    is_highlighter=is_hl,
                )
                self.engine.ink_strokes.setdefault(self.page_idx, []).append(stroke)
                self.annotationAdded.emit(self.page_idx, "ink", stroke)
            self._drawing_points = []
            self.update()
            return

        if self._shape_start is not None and self._shape_cur is not None:
            sx, sy = self._shape_start
            ex, ey = self._shape_cur
            self._shape_start = None
            self._shape_cur = None
            if abs(ex - sx) >= 4 or abs(ey - sy) >= 4:
                norm_rect = (min(sx, ex), min(sy, ey), max(sx, ex), max(sy, ey))
                if self.active_tool == "whiteout":
                    box = WhiteoutBox(page_idx=self.page_idx, rect=norm_rect)
                    self.engine.whiteouts.setdefault(self.page_idx, []).append(box)
                    self.selected_item = box
                    self.annotationAdded.emit(self.page_idx, "whiteout", box)
                    self.itemSelected.emit(self, box)
                elif self.active_tool == "redact":
                    box = RedactionBox(page_idx=self.page_idx, rect=norm_rect)
                    self.engine.redactions.setdefault(self.page_idx, []).append(box)
                    self.selected_item = box
                    self.annotationAdded.emit(self.page_idx, "redact", box)
                    self.itemSelected.emit(self, box)
                else:
                    rect = (sx, sy, ex, ey) if self.active_tool in ("line", "arrow") else norm_rect
                    shape = ShapeItem(
                        page_idx=self.page_idx,
                        shape_type=self.active_tool,
                        rect=rect,
                        color_hex=self.tool_color,
                        stroke_width=self.tool_width,
                        opacity=self.tool_opacity,
                    )
                    self.engine.shapes.setdefault(self.page_idx, []).append(shape)
                    self.annotationAdded.emit(self.page_idx, "shape", shape)
            self.update()
            return

        if self._sel_start is not None:
            sx, sy = self._sel_start
            px, py = self._to_pdf_pt(event.position())
            self._sel_cur = (px, py)
            dragged = self._sel_dragged or math.hypot(px - sx, py - sy) >= 3.0
            self._update_text_selection()
            self._sel_start = None
            self._sel_cur = None
            self._sel_dragged = False
            if self.active_tool == "select" and not dragged:
                lnk = self.engine.find_link_at(self.page_idx, px, py)
                if lnk is not None:
                    self._selected_quads = []
                    self._selected_text = ""
                    self.update()
                    self.linkClicked.emit(lnk)
                    return
            if self.active_tool == "select" and dragged and not self._selected_quads:
                sel_rect = (min(sx, px), min(sy, py), max(sx, px), max(sy, py))
                self._select_topmost_item_in_rect(sel_rect)
            if self._selected_quads and self.active_tool in ("underline", "strikethrough", "highlight_sel"):
                mtype = "highlight" if self.active_tool == "highlight_sel" else self.active_tool
                self._create_markup_from_selection(mtype)
            self.update()
            return

        super().mouseReleaseEvent(event)

    def _sticky_note_hit_tol(self) -> float:
        """Match the fixed 20x20px sticky-note badge in PDF points across zoom levels."""
        return max(12.0, 12.0 / max(0.25, self.zoom))

    def _find_sticky_note_at(self, px: float, py: float) -> StickyNote | None:
        tol = self._sticky_note_hit_tol()
        for note in reversed(self.engine.sticky_notes.get(self.page_idx, [])):
            if abs(px - note.x) <= tol and abs(py - note.y) <= tol:
                return note
        return None

    @staticmethod
    def _coalesce_line_quads(
        quads: list[tuple[float, float, float, float]],
    ) -> list[tuple[float, float, float, float]]:
        """Merge word-level selection boxes on the same visual line into continuous spans."""
        if not quads:
            return []
        merged: list[tuple[float, float, float, float]] = [quads[0]]
        for q in quads[1:]:
            cx0, cy0, cx1, cy1 = merged[-1]
            qx0, qy0, qx1, qy1 = q
            ch = max(1.0, cy1 - cy0)
            qh = max(1.0, qy1 - qy0)
            same_line = abs(((cy0 + cy1) * 0.5) - ((qy0 + qy1) * 0.5)) <= max(4.0, 0.55 * min(ch, qh))
            close_x = (qx0 >= cx0 - 8.0) and ((qx0 - cx1) <= max(36.0, 2.5 * ch))
            if same_line and close_x:
                merged[-1] = (min(cx0, qx0), min(cy0, qy0), max(cx1, qx1), max(cy1, qy1))
            else:
                merged.append(q)
        return merged

    def _create_markup_from_selection(self, mtype: str) -> None:
        if not self._selected_quads:
            return
        color = "#eab308" if mtype == "highlight" and self.active_tool == "select" else self.tool_color
        merged_rects = self._coalesce_line_quads(self._selected_quads)
        mk = TextMarkup(
            page_idx=self.page_idx,
            markup_type=mtype,
            rects=merged_rects,
            color_hex=color,
            opacity=0.35 if mtype == "highlight" else 1.0,
        )
        self.engine.markups.setdefault(self.page_idx, []).append(mk)
        self.annotationAdded.emit(self.page_idx, "markup", mk)
        self._selected_quads = []
        self._selected_text = ""
        self.update()

    def _add_new_text_at(self, px: float, py: float) -> None:
        new_id = f"new_{uuid.uuid4().hex[:8]}"
        px_clamped = min(px, max(12.0, self._page_w_pt - 120.0))
        w_pt = min(240.0, max(120.0, self._page_w_pt - px_clamped - 24.0))
        blk = TextBlock(
            block_id=new_id,
            page_idx=self.page_idx,
            rect=(px_clamped, py, px_clamped + w_pt, py + 28.0),
            plain_text="",
            html=f'<div style="font-family:\'{self.tool_font}\';font-size:{self.tool_font_size}pt;color:{self.tool_color};"><p>Type text here</p></div>',
            font_family=self.tool_font,
            font_size=float(self.tool_font_size),
            is_bold=False,
            is_italic=False,
            color_hex=self.tool_color,
        )
        ed = self.open_editor_for_block(blk, is_new=True)
        ed.selectAll()

    def _store_for_overlay_item(self, item: object) -> tuple[str | None, list | None]:
        for kind, store in [
            ("stamp", self.engine.stamps),
            ("textbox", self.engine.text_boxes),
            ("whiteout", self.engine.whiteouts),
            ("redact", self.engine.redactions),
            ("shape", self.engine.shapes),
            ("ink", self.engine.ink_strokes),
            ("markup", self.engine.markups),
            ("note", self.engine.sticky_notes),
        ]:
            lst = store.get(self.page_idx, [])
            if item in lst:
                return kind, lst
        return None, None

    @staticmethod
    def _note_tooltip_text(note: StickyNote) -> str:
        lock_tag = " [Locked]" if getattr(note, "locked", False) else ""
        return f"{note.author}{lock_tag}:\n{note.text}"

    @staticmethod
    def _note_state_snapshot(note: StickyNote) -> dict:
        return {
            "text": note.text,
            "html": getattr(note, "html", ""),
            "author": note.author,
            "color_hex": note.color_hex,
            "locked": bool(getattr(note, "locked", False)),
        }

    def _add_sticky_note_at(self, px: float, py: float) -> None:
        from app.ui.dialogs import StickyNoteDialog

        dlg = StickyNoteDialog(self, editing=False)
        if not dlg.exec():
            return
        plain = dlg.note_plain_text()
        if not plain:
            return
        note = StickyNote(
            page_idx=self.page_idx,
            x=px,
            y=py,
            text=plain,
            author=dlg.author_input.text().strip() or "Personal PDF Suite",
            color_hex=dlg.color_hex,
            html=dlg.note_html(),
            locked=dlg.chk_locked.isChecked(),
        )
        self.engine.sticky_notes.setdefault(self.page_idx, []).append(note)
        self.selected_item = note
        self.annotationAdded.emit(self.page_idx, "note", note)
        self.itemSelected.emit(self, note)
        self.update()

    def _edit_sticky_note(self, note: StickyNote) -> None:
        from app.ui.dialogs import StickyNoteDialog

        if getattr(note, "locked", False):
            win = self.window()
            if hasattr(win, "statusBar") and win.statusBar():
                win.statusBar().showMessage(
                    "Sticky note is locked — unlock it from the Selection bar or right-click menu to edit"
                )
            return
        dlg = StickyNoteDialog(
            self,
            editing=True,
            text=note.text,
            html=getattr(note, "html", ""),
            author=note.author,
            color_hex=note.color_hex or "#facc15",
            locked=bool(getattr(note, "locked", False)),
        )
        if not dlg.exec():
            return
        old_state = self._note_state_snapshot(note)
        note.text = dlg.note_plain_text() or note.text
        note.html = dlg.note_html()
        note.author = dlg.author_input.text().strip() or "Personal PDF Suite"
        note.color_hex = dlg.color_hex
        note.locked = dlg.chk_locked.isChecked()
        new_state = self._note_state_snapshot(note)
        if new_state != old_state:
            self.annotationModified.emit(self.page_idx, "note", note, "note_state", old_state, new_state)
            self.update()

    @staticmethod
    def _stamp_state_snapshot(item: StampItem) -> dict:
        return {
            "rect": item.rect,
            "text": item.text,
            "color_hex": item.color_hex,
            "font_size": item.font_size,
            "opacity": item.opacity,
            "rotation": item.rotation,
            "font_family": getattr(item, "font_family", "Arial"),
        }

    @staticmethod
    def compute_text_overlay_rect(
        text: str,
        font_family: str,
        font_size: float,
        cx: float,
        cy: float,
        kind: str = "watermark",
    ) -> tuple[float, float, float, float]:
        f = QFont(font_family or "Arial", max(8, int(round(font_size))), QFont.Bold)
        fm = QFontMetricsF(f)
        tw = max(40.0, fm.horizontalAdvance(text or "STAMP"))
        th = max(float(font_size) * 1.25, fm.height())
        pad_x = 24.0 if kind == "stamp" else 16.0
        pad_y = 14.0 if kind == "stamp" else 10.0
        hw = (tw + pad_x) / 2.0
        hh = (th + pad_y) / 2.0
        return (cx - hw, cy - hh, cx + hw, cy + hh)

    def _edit_watermark_properties(self, item: StampItem) -> None:
        from app.ui.dialogs import WatermarkDialog

        x0, y0, x1, y1 = item.rect
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        dlg = WatermarkDialog(
            self,
            editing=True,
            text=item.text,
            font_family=getattr(item, "font_family", "Arial"),
            font_size=int(round(item.font_size)),
            angle=int(round(item.rotation)),
            opacity_pct=int(round(item.opacity * 100.0)),
            color_hex=item.color_hex or "#ff0000",
            pos_x=cx,
            pos_y=cy,
        )
        if not dlg.exec():
            return
        new_text = dlg.txt.text().strip() or item.text
        new_font = dlg.font_combo.currentText() or "Arial"
        new_size = float(dlg.size.value())
        new_rot = float(dlg.angle.value())
        new_opac = max(0.05, min(1.0, dlg.opacity.value() / 100.0))
        new_col = dlg.color_hex
        new_cx = float(dlg.pos_x.value())
        new_cy = float(dlg.pos_y.value())
        old_state = self._stamp_state_snapshot(item)
        new_rect = self.compute_text_overlay_rect(new_text, new_font, new_size, new_cx, new_cy, kind="watermark")
        item.text = new_text
        item.font_family = new_font
        item.font_size = new_size
        item.rotation = new_rot
        item.opacity = new_opac
        item.color_hex = new_col
        item.rect = new_rect
        new_state = self._stamp_state_snapshot(item)
        if new_state != old_state:
            self.annotationModified.emit(self.page_idx, "stamp", item, "overlay_state", old_state, new_state)
            self.update()

    def _edit_stamp_properties(self, item: StampItem) -> None:
        from app.ui.dialogs import StampPropertiesDialog

        x0, y0, x1, y1 = item.rect
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        orig_w, orig_h = x1 - x0, y1 - y0
        dlg = StampPropertiesDialog(
            self,
            text=item.text,
            font_family=getattr(item, "font_family", "Arial"),
            font_size=int(round(item.font_size)),
            angle=int(round(item.rotation)),
            opacity_pct=int(round(item.opacity * 100.0)),
            color_hex=item.color_hex or "#dc2626",
            pos_x=cx,
            pos_y=cy,
            width_pt=orig_w,
            height_pt=orig_h,
        )
        if not dlg.exec():
            return
        new_text = (dlg.txt.text().strip() or item.text).upper()
        new_font = dlg.font_combo.currentText() or "Arial"
        new_size = float(dlg.size.value())
        new_rot = float(dlg.angle.value())
        new_opac = max(0.05, min(1.0, dlg.opacity.value() / 100.0))
        new_col = dlg.color_hex
        new_cx = float(dlg.pos_x.value())
        new_cy = float(dlg.pos_y.value())
        old_state = self._stamp_state_snapshot(item)
        new_w, new_h = float(dlg.box_w.value()), float(dlg.box_h.value())
        if (dlg.box_w.value(), dlg.box_h.value()) == dlg._orig_size and (
            new_text != item.text or new_font != getattr(item, "font_family", "Arial") or new_size != item.font_size
        ):
            new_rect = self.compute_text_overlay_rect(new_text, new_font, new_size, new_cx, new_cy, kind="stamp")
        else:
            new_rect = (new_cx - new_w / 2.0, new_cy - new_h / 2.0, new_cx + new_w / 2.0, new_cy + new_h / 2.0)

        item.text = new_text
        item.font_family = new_font
        item.font_size = new_size
        item.rotation = new_rot
        item.opacity = new_opac
        item.color_hex = new_col
        item.rect = new_rect
        new_state = self._stamp_state_snapshot(item)
        if new_state != old_state:
            self.annotationModified.emit(self.page_idx, "stamp", item, "overlay_state", old_state, new_state)
            self.update()

    def _edit_image_properties(self, item: StampItem) -> None:
        from app.ui.dialogs import OverlayTransformDialog

        x0, y0, x1, y1 = item.rect
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        dlg = OverlayTransformDialog(
            self,
            angle=int(round(item.rotation)),
            opacity_pct=int(round(item.opacity * 100.0)),
            pos_x=cx,
            pos_y=cy,
            width_pt=x1 - x0,
            height_pt=y1 - y0,
        )
        if not dlg.exec():
            return
        old_state = self._stamp_state_snapshot(item)
        new_cx, new_cy = float(dlg.pos_x.value()), float(dlg.pos_y.value())
        new_w, new_h = float(dlg.box_w.value()), float(dlg.box_h.value())
        item.rotation = float(dlg.angle.value())
        item.opacity = max(0.05, min(1.0, dlg.opacity.value() / 100.0))
        item.rect = (new_cx - new_w / 2.0, new_cy - new_h / 2.0, new_cx + new_w / 2.0, new_cy + new_h / 2.0)
        new_state = self._stamp_state_snapshot(item)
        if new_state != old_state:
            self.annotationModified.emit(self.page_idx, "stamp", item, "overlay_state", old_state, new_state)
            self.update()

    def build_context_menu(self, pos: QPointF) -> QMenu:
        px, py = self._to_pdf_pt(pos)
        menu = QMenu(self)

        if self._selected_quads and self._selected_text:
            menu.addAction("Copy Selected Text", lambda: QApplication.clipboard().setText(heal_pdf_text(self._selected_text)))
            menu.addAction("Highlight Selection", lambda: self._create_markup_from_selection("highlight"))
            menu.addAction("Underline Selection", lambda: self._create_markup_from_selection("underline"))
            menu.addAction("Strikethrough Selection", lambda: self._create_markup_from_selection("strikethrough"))
            menu.addAction("Clear Selection", self.clear_text_selection)
            menu.addSeparator()

        note = self._find_sticky_note_at(px, py)
        hit = None
        if note is None:
            hit, _ = self._hit_overlay_item(px, py)
        if hit is not None:
            self.selected_item = hit
            self.itemSelected.emit(self, hit)
            self.update()
            kind, _ = self._store_for_overlay_item(hit)
            if isinstance(hit, StampItem):
                def _rot_stamp(_chk: bool = False, item: StampItem = hit) -> None:
                    old_rot = item.rotation
                    raw_rot = item.rotation + 90.0
                    norm = ((raw_rot + 180.0) % 360.0) - 180.0
                    new_rot = 180.0 if abs(norm + 180.0) < 1e-6 and raw_rot > 0 else round(norm, 2)
                    item.rotation = new_rot
                    self.annotationModified.emit(self.page_idx, "stamp", item, "rotation", old_rot, new_rot)
                    self.update()

                act_rot = menu.addAction("Rotate Overlay 90° CW", _rot_stamp)
                act_rot.setEnabled(not getattr(hit, "locked", False))
                if hit.kind == "watermark":
                    act_wm_props = menu.addAction(
                        "Edit Watermark Properties...",
                        lambda _chk=False, item=hit: self._edit_watermark_properties(item),
                    )
                    act_wm_props.setEnabled(not getattr(hit, "locked", False))

                    def _wm_color(_chk: bool = False, item: StampItem = hit) -> None:
                        col = QColorDialog.getColor(QColor(item.color_hex or "#ff0000"), self, "Watermark Color")
                        if col.isValid() and col.name().lower() != (item.color_hex or "#ff0000").lower():
                            old_col = item.color_hex
                            item.color_hex = col.name()
                            self.annotationModified.emit(
                                self.page_idx, "stamp", item, "color_hex", old_col, item.color_hex
                            )
                            self.update()

                    act_wm_col = menu.addAction("Watermark Color...", _wm_color)
                    act_wm_col.setEnabled(not getattr(hit, "locked", False))
                elif hit.kind == "stamp":
                    act_stp_props = menu.addAction(
                        "Edit Stamp Properties...",
                        lambda _chk=False, item=hit: self._edit_stamp_properties(item),
                    )
                    act_stp_props.setEnabled(not getattr(hit, "locked", False))

                    def _edit_stamp(_chk: bool = False, item: StampItem = hit) -> None:
                        txt, ok = QInputDialog.getText(self, "Edit Stamp", "Stamp text:", text=item.text)
                        if ok and txt.strip() and txt.strip().upper() != item.text:
                            old_txt = item.text
                            item.text = txt.strip().upper()
                            self.annotationModified.emit(self.page_idx, "stamp", item, "text", old_txt, item.text)
                            self.update()
                    act_stp_txt = menu.addAction("Edit Stamp Text...", _edit_stamp)
                    act_stp_txt.setEnabled(not getattr(hit, "locked", False))

                    def _stamp_color(_chk: bool = False, item: StampItem = hit) -> None:
                        col = QColorDialog.getColor(QColor(item.color_hex or "#dc2626"), self, "Stamp Color")
                        if col.isValid() and col.name().lower() != (item.color_hex or "#dc2626").lower():
                            old_col = item.color_hex
                            item.color_hex = col.name()
                            self.annotationModified.emit(
                                self.page_idx, "stamp", item, "color_hex", old_col, item.color_hex
                            )
                            self.update()
                    act_stp_col = menu.addAction("Stamp Color...", _stamp_color)
                    act_stp_col.setEnabled(not getattr(hit, "locked", False))
                elif hit.kind == "image":
                    act_img_props = menu.addAction(
                        "Image / Signature Properties...",
                        lambda _chk=False, item=hit: self._edit_image_properties(item),
                    )
                    act_img_props.setEnabled(not getattr(hit, "locked", False))
            elif isinstance(hit, RedactionBox):
                menu.addAction("Apply Redactions Permanently...", self.applyRedactionsRequested.emit)

            def _bring_to_front(_chk: bool = False, item: object = hit, k: str | None = kind) -> None:
                _, lst = self._store_for_overlay_item(item)
                if lst is not None and item in lst:
                    old_idx = lst.index(item)
                    if old_idx != len(lst) - 1:
                        lst.remove(item)
                        lst.append(item)
                        if k is not None:
                            self.annotationModified.emit(
                                self.page_idx, k, item, "z_order", old_idx, len(lst) - 1
                            )
                        self.update()

            def _send_to_back(_chk: bool = False, item: object = hit, k: str | None = kind) -> None:
                _, lst = self._store_for_overlay_item(item)
                if lst is not None and item in lst:
                    old_idx = lst.index(item)
                    if old_idx != 0:
                        lst.remove(item)
                        lst.insert(0, item)
                        if k is not None:
                            self.annotationModified.emit(
                                self.page_idx, k, item, "z_order", old_idx, 0
                            )
                        self.update()

            act_front = menu.addAction("Bring to Front", _bring_to_front)
            act_back = menu.addAction("Send to Back", _send_to_back)
            is_locked_item = bool(getattr(hit, "locked", False))
            act_front.setEnabled(not is_locked_item)
            act_back.setEnabled(not is_locked_item)
            menu.addAction(
                "Duplicate",
                lambda _chk=False, item=hit: self.duplicateRequested.emit(self, item),
            )
            act_del = menu.addAction(
                "Delete Overlay",
                lambda _chk=False, item=hit: self._remove_overlay_item(item),
            )
            act_del.setEnabled(not is_locked_item)

            if hasattr(hit, "locked"):
                act_lock = menu.addAction("Lock Position")
                act_lock.setCheckable(True)
                act_lock.setChecked(bool(hit.locked))

                def _toggle_lock(
                    chk: bool,
                    item: object = hit,
                    k: str | None = kind,
                    del_act=act_del,
                    front_act=act_front,
                    back_act=act_back,
                ) -> None:
                    old_locked = bool(item.locked)
                    item.locked = bool(chk)
                    del_act.setEnabled(not bool(chk))
                    front_act.setEnabled(not bool(chk))
                    back_act.setEnabled(not bool(chk))
                    if k is not None and old_locked != item.locked:
                        self.annotationModified.emit(self.page_idx, k, item, "locked", old_locked, item.locked)
                    self.update()

                act_lock.toggled.connect(_toggle_lock)
            menu.addSeparator()

        if note is not None:
            self.selected_item = note
            self.itemSelected.emit(self, note)
            self.update()
            locked_note = bool(getattr(note, "locked", False))

            def _edit_note(nt: StickyNote = note) -> None:
                self._edit_sticky_note(nt)

            def _note_color(nt: StickyNote = note) -> None:
                if getattr(nt, "locked", False):
                    return
                col = QColorDialog.getColor(QColor(nt.color_hex or "#facc15"), self, "Sticky Note Color")
                if col.isValid() and col.name().lower() != (nt.color_hex or "#facc15").lower():
                    old_col = nt.color_hex
                    nt.color_hex = col.name()
                    self.annotationModified.emit(self.page_idx, "note", nt, "color_hex", old_col, nt.color_hex)
                    self.update()

            def _del_note(nt: StickyNote = note) -> None:
                if not getattr(nt, "locked", False):
                    self._remove_overlay_item(nt)

            act_edit_nt = menu.addAction("Edit Sticky Note...", _edit_note)
            act_edit_nt.setEnabled(not locked_note)
            act_col_nt = menu.addAction("Note Color...", _note_color)
            act_col_nt.setEnabled(not locked_note)
            menu.addAction(
                "Duplicate Note",
                lambda _chk=False, nt=note: self.duplicateRequested.emit(self, nt),
            )
            act_del_nt = menu.addAction("Delete Sticky Note", _del_note)
            act_del_nt.setEnabled(not locked_note)

            act_lock_nt = menu.addAction("Lock Position")
            act_lock_nt.setCheckable(True)
            act_lock_nt.setChecked(locked_note)

            def _toggle_note_lock(
                chk: bool,
                nt: StickyNote = note,
                a_edit=act_edit_nt,
                a_col=act_col_nt,
                a_del=act_del_nt,
            ) -> None:
                old_locked = bool(getattr(nt, "locked", False))
                nt.locked = bool(chk)
                for act in (a_edit, a_col, a_del):
                    act.setEnabled(not nt.locked)
                if old_locked != nt.locked:
                    self.annotationModified.emit(self.page_idx, "note", nt, "locked", old_locked, nt.locked)
                self.update()

            act_lock_nt.toggled.connect(_toggle_note_lock)
            menu.addSeparator()

        if hit is None and note is None:
            vhit, _ = self._hit_vector_annotation(px, py)
            if vhit is not None:
                self.selected_item = vhit
                self.itemSelected.emit(self, vhit)
                self.update()
                vkind, _ = self._store_for_overlay_item(vhit)
                if vkind is not None and hasattr(vhit, "color_hex"):
                    def _recolor(_chk: bool = False, item: object = vhit, k: str = vkind) -> None:
                        col = QColorDialog.getColor(QColor(item.color_hex or "#ef4444"), self, "Annotation Color")
                        if col.isValid() and col.name().lower() != (item.color_hex or "").lower():
                            old_col = item.color_hex
                            item.color_hex = col.name()
                            self.annotationModified.emit(self.page_idx, k, item, "color_hex", old_col, item.color_hex)
                            self.update()

                    menu.addAction("Change Color...", _recolor)
                if isinstance(vhit, (ShapeItem, InkStroke)):
                    menu.addAction(
                        "Duplicate Annotation",
                        lambda _chk=False, item=vhit: self.duplicateRequested.emit(self, item),
                    )
                menu.addAction(
                    "Delete Annotation",
                    lambda _chk=False, item=vhit: self._remove_overlay_item(item),
                )
                menu.addSeparator()

        menu.addAction("Add Sticky Note Here...", lambda: self._add_sticky_note_at(px, py))
        if (self.rotation % 360) == 0:
            blk = self.engine.find_block_at(self.page_idx, px, py)
            if blk is not None:
                menu.addAction("Edit Text", lambda _chk=False, b=blk: self.open_editor_for_block(b, is_new=False))
            menu.addAction("Add Text Here", lambda: self._add_new_text_at(px, py))
        return menu

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        menu = self.build_context_menu(QPointF(event.pos()))
        menu.exec(event.globalPos())

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        px, py = self._to_pdf_pt(event.position())
        note = self._find_sticky_note_at(px, py)
        if note is not None:
            self.selected_item = note
            self.itemSelected.emit(self, note)
            self._edit_sticky_note(note)
            self.update()
            return
        hit, _ = self._hit_overlay_item(px, py)
        if isinstance(hit, StampItem) and not hit.locked:
            if hit.kind == "watermark":
                self._edit_watermark_properties(hit)
                return
            if hit.kind == "stamp":
                self._edit_stamp_properties(hit)
                return
            if hit.kind == "image":
                self._edit_image_properties(hit)
                return
        if self.active_tool == "select" and hit is None:
            if self._select_word_at(px, py):
                return
        super().mouseDoubleClickEvent(event)

    def _select_word_at(self, px: float, py: float) -> bool:
        doc = self.engine._get_preview_doc()
        if not (0 <= self.page_idx < len(doc)):
            return False
        page = doc[self.page_idx]
        rot = page.rotation % 360
        pt = pymupdf.Point(px, py) * page.derotation_matrix if rot else pymupdf.Point(px, py)
        for w in page.get_text("words"):
            if pymupdf.Rect(w[:4]).contains(pt):
                wr = pymupdf.Rect(w[:4]) * page.rotation_matrix if rot else pymupdf.Rect(w[:4])
                self._selected_quads = [(float(wr.x0), float(wr.y0), float(wr.x1), float(wr.y1))]
                self._selected_text = heal_pdf_text(str(w[4]))
                self.update()
                return True
        return False

    def _activate_form_widget(self, fw: dict) -> None:
        self.close_active_form_editor()
        ft = fw["field_type"]
        w_idx = fw["idx"]
        old_val = fw["value"]

        if ft == pymupdf.PDF_WIDGET_TYPE_CHECKBOX:
            is_checked = str(old_val) not in ("", "Off", "False", "false", "None", "0")
            on_val = fw["on_state"] if fw["on_state"] not in (None, "None", "") else True
            new_val: object = False if is_checked else on_val
            self.engine.set_form_value(self.page_idx, w_idx, new_val)
            self.refresh_render()
            self.formFieldEdited.emit(self.page_idx, w_idx, old_val, new_val)
            return

        if ft == pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON:
            new_val = fw["on_state"] if fw["on_state"] not in (None, "None", "") else True
            if old_val != new_val:
                self.engine.set_form_value(self.page_idx, w_idx, new_val)
                self.refresh_render()
                self.formFieldEdited.emit(self.page_idx, w_idx, old_val, new_val)
            return

        rect = self._pdf_rect_to_display_qrect(fw["rect"])
        if (self.rotation % 360) in (90, 270) and rect.width() < rect.height():
            ew = max(120, min(self.width() - max(4, rect.x()), rect.height()))
            eh = max(24, min(32, rect.width()))
            ex = max(4, min(rect.x(), max(4, self.width() - ew - 4)))
            ey = max(4, min(rect.y(), max(4, self.height() - eh - 4)))
            rect = QRect(ex, ey, ew, eh)
        def _install_escape_filter(target: QObject, cancel_state: dict[str, bool]) -> None:
            class _FormFilter(QObject):
                def eventFilter(self, obj, ev):
                    if ev.type() == QEvent.KeyPress and ev.key() == Qt.Key_Escape:
                        cancel_state["done"] = True
                        self_outer.close_active_form_editor()
                        return True
                    return False

            flt = _FormFilter(target)
            target.installEventFilter(flt)

        self_outer = self
        if ft == pymupdf.PDF_WIDGET_TYPE_TEXT:
            le = QLineEdit(str(old_val or ""), self)
            le.setGeometry(rect)
            le.setStyleSheet(
                f"background:#ffffff; color:#0f172a; border:2px solid {self.accent_color}; "
                "border-radius:2px; padding:0px 4px;"
            )
            state = {"done": False}

            def _commit() -> None:
                if state["done"]:
                    return
                state["done"] = True
                new_txt = le.text()
                self.close_active_form_editor()
                if new_txt != str(old_val or ""):
                    self.engine.set_form_value(self.page_idx, w_idx, new_txt)
                    self.refresh_render()
                    self.formFieldEdited.emit(self.page_idx, w_idx, old_val, new_txt)

            _install_escape_filter(le, state)
            le.returnPressed.connect(_commit)
            le.editingFinished.connect(_commit)
            self._active_form_editor = le
            self._active_form_commit = _commit
            le.show()
            le.selectAll()
            le.setFocus()
            return

        if ft in (pymupdf.PDF_WIDGET_TYPE_COMBOBOX, pymupdf.PDF_WIDGET_TYPE_LISTBOX) and fw["choices"]:
            is_editable = ft == pymupdf.PDF_WIDGET_TYPE_COMBOBOX and bool(
                fw.get("field_flags", 0) & getattr(pymupdf, "PDF_CH_FIELD_IS_EDIT", 1 << 18)
            )

            class _FormComboBox(QComboBox):
                def hidePopup(self_cb) -> None:
                    super().hidePopup()
                    if not is_editable:
                        QTimer.singleShot(
                            0,
                            lambda: self.close_active_form_editor()
                            if self._active_form_editor is self_cb
                            else None,
                        )

            cb = _FormComboBox(self)
            for c in fw["choices"]:
                if isinstance(c, (tuple, list)) and len(c) >= 2:
                    export_val, label = str(c[0]), str(c[1])
                else:
                    export_val = label = str(c)
                cb.addItem(label, export_val)

            old_str = str(old_val or "")
            cur_idx = -1
            for i in range(cb.count()):
                if str(cb.itemData(i)) == old_str or cb.itemText(i) == old_str:
                    cur_idx = i
                    break
            if cur_idx >= 0:
                cb.setCurrentIndex(cur_idx)
            if is_editable:
                cb.setEditable(True)
                if cur_idx < 0 and old_str:
                    cb.setEditText(old_str)

            cb.setGeometry(rect)
            cb.setStyleSheet(
                f"background:#ffffff; color:#0f172a; border:2px solid {self.accent_color}; border-radius:2px;"
            )
            cb_state = {"done": False}

            def _commit_combo_val(new_choice: str) -> None:
                if cb_state["done"]:
                    return
                cb_state["done"] = True
                self.close_active_form_editor()
                if new_choice != old_str:
                    self.engine.set_form_value(self.page_idx, w_idx, new_choice)
                    self.refresh_render()
                    self.formFieldEdited.emit(self.page_idx, w_idx, old_val, new_choice)

            def _picked(idx: int) -> None:
                data = cb.itemData(idx)
                val = str(data) if data is not None else cb.itemText(idx)
                _commit_combo_val(val)

            _install_escape_filter(cb, cb_state)
            cb.activated.connect(_picked)
            if is_editable and cb.lineEdit() is not None:
                le_cb = cb.lineEdit()
                _install_escape_filter(le_cb, cb_state)
                le_cb.returnPressed.connect(lambda: _commit_combo_val(cb.currentText()))
                le_cb.editingFinished.connect(lambda: _commit_combo_val(cb.currentText()))
                self._active_form_commit = lambda: _commit_combo_val(cb.currentText())
            self._active_form_editor = cb
            cb.show()
            cb.setFocus()
            if not is_editable:
                cb.showPopup()

    def _display_delta_to_pdf(self, vx: float, vy: float) -> tuple[float, float]:
        rot = self.rotation % 360
        if rot == 90:
            return vy, -vx
        if rot == 180:
            return -vx, -vy
        if rot == 270:
            return -vy, vx
        return vx, vy

    def _nudge_selected_item(self, dx: float, dy: float) -> bool:
        item = self.selected_item
        if item is None or getattr(item, "locked", False) or isinstance(item, TextMarkup):
            return False
        kind, _ = self._store_for_overlay_item(item)
        if kind is None:
            return False
        if isinstance(item, StickyNote):
            old_pos = item.pos
            nx = max(12.0, min(self._page_w_pt - 12.0, old_pos[0] + dx))
            ny = max(12.0, min(self._page_h_pt - 12.0, old_pos[1] + dy))
            new_pos = (nx, ny)
            if new_pos != old_pos:
                item.pos = new_pos
                self.annotationModified.emit(self.page_idx, "note", item, "pos", old_pos, new_pos)
                self.update()
            return True
        if isinstance(item, InkStroke) and item.points:
            old_pts = list(item.points)
            xs = [p[0] for p in old_pts]
            ys = [p[1] for p in old_pts]
            dx_c = max(-min(xs), min(self._page_w_pt - max(xs), dx))
            dy_c = max(-min(ys), min(self._page_h_pt - max(ys), dy))
            new_pts = [(x + dx_c, y + dy_c) for x, y in old_pts]
            if new_pts != old_pts:
                item.points = new_pts
                self.annotationModified.emit(self.page_idx, "ink", item, "points", old_pts, list(new_pts))
                self.update()
            return True
        if hasattr(item, "rect"):
            old_rect = item.rect
            min_x, max_x = min(old_rect[0], old_rect[2]), max(old_rect[0], old_rect[2])
            min_y, max_y = min(old_rect[1], old_rect[3]), max(old_rect[1], old_rect[3])
            dx_c = max(-min_x, min(self._page_w_pt - max_x, dx))
            dy_c = max(-min_y, min(self._page_h_pt - max_y, dy))
            new_rect = (
                old_rect[0] + dx_c,
                old_rect[1] + dy_c,
                old_rect[2] + dx_c,
                old_rect[3] + dy_c,
            )
            if new_rect != old_rect:
                item.rect = new_rect
                self.annotationModified.emit(self.page_idx, kind, item, "rect", old_rect, new_rect)
                self.update()
            return True
        return False

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key_Delete, Qt.Key_Backspace) and self.selected_item is not None:
            if not getattr(self.selected_item, "locked", False):
                self._remove_overlay_item(self.selected_item)
                return
        if event.key() in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down) and self.selected_item is not None:
            if not getattr(self.selected_item, "locked", False) and not isinstance(self.selected_item, TextMarkup):
                step = 10.0 if (event.modifiers() & Qt.ShiftModifier) else 1.0
                vx = -step if event.key() == Qt.Key_Left else (step if event.key() == Qt.Key_Right else 0.0)
                vy = -step if event.key() == Qt.Key_Up else (step if event.key() == Qt.Key_Down else 0.0)
                dx, dy = self._display_delta_to_pdf(vx, vy)
                if self._nudge_selected_item(dx, dy):
                    event.accept()
                    return
        if event.key() == Qt.Key_Escape:
            if self._drawing_points or self._shape_start is not None or self._sel_start is not None:
                self._drawing_points = []
                self._shape_start = None
                self._shape_cur = None
                self._sel_start = None
                self._sel_cur = None
                self._sel_dragged = False
                self.update()
                event.accept()
                return
            if self.selected_item is not None or self._selected_quads:
                self.selected_item = None
                self.itemSelected.emit(self, None)
                self.clear_text_selection()
                self.update()
                event.accept()
                return
        super().keyPressEvent(event)

    def _remove_overlay_item(self, item: object) -> None:
        kind, lst = self._store_for_overlay_item(item)
        if kind is not None and lst is not None:
            lst.remove(item)
            if self.selected_item is item:
                self.selected_item = None
                self.itemSelected.emit(self, None)
            self.annotationRemoved.emit(self.page_idx, kind, item)
            self.update()

    def _erase_at(self, px: float, py: float) -> None:
        tol = 10.0 / max(0.25, self.zoom)
        for st in reversed(self.engine.ink_strokes.get(self.page_idx, [])):
            if self._hits_ink_stroke(st, px, py, tol + st.stroke_width):
                self._remove_overlay_item(st)
                return
        for sh in reversed(self.engine.shapes.get(self.page_idx, [])):
            if self._hits_shape(sh, px, py, tol + sh.stroke_width * 0.5):
                self._remove_overlay_item(sh)
                return
        for mk in reversed(self.engine.markups.get(self.page_idx, [])):
            if any((r[0] - tol) <= px <= (r[2] + tol) and (r[1] - tol) <= py <= (r[3] + tol) for r in mk.rects):
                self._remove_overlay_item(mk)
                return
        note_tol = max(16.0, self._sticky_note_hit_tol())
        for nt in reversed(self.engine.sticky_notes.get(self.page_idx, [])):
            if math.hypot(nt.x - px, nt.y - py) <= note_tol and not getattr(nt, "locked", False):
                self._remove_overlay_item(nt)
                return
        hit, _ = self._hit_overlay_item(px, py)
        if hit is not None and not getattr(hit, "locked", False):
            self._remove_overlay_item(hit)

    @staticmethod
    def _extract_display_words_sorted(page: pymupdf.Page) -> list[tuple]:
        words_raw = page.get_text("words") or []
        if not words_raw:
            return []
        if page.rotation % 360:
            rm = page.rotation_matrix
            words = [
                (r.x0, r.y0, r.x1, r.y1, w[4], w[5], w[6], w[7])
                for w in words_raw
                for r in (pymupdf.Rect(w[:4]) * rm,)
            ]
        else:
            words = list(words_raw)
        words.sort(key=lambda w: (int(w[5]), int(w[6]), round(w[1] / 6.0), float(w[0])))
        return words

    def select_all_text(self) -> int:
        """Select all extractable words on this page in visual reading order."""
        doc = self.engine._get_preview_doc()
        if not (0 <= self.page_idx < len(doc)):
            return 0
        words = self._extract_display_words_sorted(doc[self.page_idx])
        if not words:
            self._selected_quads = []
            self._selected_text = ""
            self.update()
            return 0
        self._selected_quads = [(float(w[0]), float(w[1]), float(w[2]), float(w[3])) for w in words]
        self._selected_text = heal_pdf_text(" ".join(str(w[4]) for w in words))
        self.selected_item = None
        self.itemSelected.emit(self, None)
        self.update()
        return len(words)

    def _update_text_selection(self) -> None:
        if self._sel_start is None or self._sel_cur is None:
            return
        doc = self.engine._get_preview_doc()
        if self.page_idx >= len(doc):
            return
        page = doc[self.page_idx]
        x0, y0 = self._sel_start
        x1, y1 = self._sel_cur
        sx0, sx1 = min(x0, x1), max(x0, x1)
        sy0, sy1 = min(y0, y1), max(y0, y1)
        if (sx1 - sx0) < 2 and (sy1 - sy0) < 2:
            self._selected_quads = []
            self._selected_text = ""
            return
        if (sx1 - sx0) < 1.0:
            mx = (sx0 + sx1) * 0.5
            sx0, sx1 = mx - 0.5, mx + 0.5
        if (sy1 - sy0) < 1.0:
            my = (sy0 + sy1) * 0.5
            sy0, sy1 = my - 0.5, my + 0.5
        sel_rect = pymupdf.Rect(sx0, sy0, sx1, sy1)
        words_sorted = self._extract_display_words_sorted(page)
        rect_hits = [w for w in words_sorted if pymupdf.Rect(w[:4]).intersects(sel_rect)]
        if not rect_hits:
            self._selected_quads = []
            self._selected_text = ""
            return

        # Group hit blocks and visual lines in reading order for natural multi-line stream selection
        touched_blocks = {int(w[5]) for w in rect_hits}
        stream_words = [w for w in words_sorted if int(w[5]) in touched_blocks]
        line_keys: list[tuple[int, int]] = []
        by_line: dict[tuple[int, int], list[tuple]] = {}
        for w in stream_words:
            lk = (int(w[5]), int(w[6]))
            if lk not in by_line:
                by_line[lk] = []
                line_keys.append(lk)
            by_line[lk].append(w)

        def _line_mid_y(lk: tuple[int, int]) -> float:
            ws = by_line[lk]
            return sum((w[1] + w[3]) * 0.5 for w in ws) / max(1, len(ws))

        line_keys.sort(key=lambda lk: (_line_mid_y(lk), lk[0], lk[1]))
        hit_lines = {
            lk for lk in line_keys
            if any(
                (w[3] >= sel_rect.y0) and (w[1] <= sel_rect.y1)
                for w in by_line[lk]
            )
        }
        ordered_hits = [lk for lk in line_keys if lk in hit_lines]
        if len(ordered_hits) <= 1:
            matched = sorted(rect_hits, key=lambda w: (round(w[1] / 6.0), float(w[0])))
        else:
            start_pt = (x0, y0) if y0 <= y1 else (x1, y1)
            end_pt = (x1, y1) if y0 <= y1 else (x0, y0)
            ax, _ay = start_pt
            bx, _by = end_pt
            first_lk, last_lk = ordered_hits[0], ordered_hits[-1]
            matched = []
            for lk in ordered_hits:
                ws = sorted(by_line[lk], key=lambda w: float(w[0]))
                if lk == first_lk:
                    tail = [w for w in ws if float(w[2]) >= ax]
                    matched.extend(tail if tail else ws[-1:])
                elif lk == last_lk:
                    head = [w for w in ws if float(w[0]) <= bx]
                    matched.extend(head if head else ws[:1])
                else:
                    matched.extend(ws)

        self._selected_quads = [(float(w[0]), float(w[1]), float(w[2]), float(w[3])) for w in matched]
        self._selected_text = heal_pdf_text(" ".join(str(w[4]) for w in matched))

    def paintEvent(self, event) -> None:
        if self._pixmap is None or self._pixmap_rotation != (self.rotation % 360) or (
            self._pixmap_stale and not self._defer_paint_render
        ):
            self.refresh_render()

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        # Always paint uniform solid white paper before drawing PDF content
        painter.fillRect(self.rect(), QColor("#ffffff"))
        if self._pixmap is not None:
            if self._pixmap_stale:
                painter.drawPixmap(self.rect(), self._pixmap)
            else:
                painter.drawPixmap(0, 0, self._pixmap)
        painter.setPen(QPen(QColor("#cbd5e1"), 1))
        painter.drawRect(0, 0, self.width() - 1, self.height() - 1)

        rot = self.rotation % 360
        if rot == 90:
            painter.translate(self.width(), 0)
            painter.rotate(90)
        elif rot == 180:
            painter.translate(self.width(), self.height())
            painter.rotate(180)
        elif rot == 270:
            painter.translate(0, self.height())
            painter.rotate(270)

        # 1. Search highlights (only paint rects intersecting exposed region)
        clip_rect = QRectF(event.rect()) if event is not None else QRectF(self.rect())
        for idx, hit in enumerate(self.search_hits):
            wr = self._to_widget_rect(hit.rect)
            if rot == 0 and not wr.intersects(clip_rect):
                continue
            col = QColor("#f97316") if idx == self.active_hit_idx else QColor("#facc15")
            col.setAlphaF(0.45)
            painter.fillRect(wr, col)

        # 2. Text selection highlight & marquee feedback
        for qr in self._selected_quads:
            col = QColor("#3b82f6")
            col.setAlphaF(0.28)
            painter.fillRect(self._to_widget_rect(qr), col)
        if self._sel_start is not None and self._sel_cur is not None and self._sel_dragged:
            sx, sy = self._sel_start
            cx, cy = self._sel_cur
            mr = self._to_widget_rect((min(sx, cx), min(sy, cy), max(sx, cx), max(sy, cy)))
            painter.setPen(QPen(QColor("#2563eb"), 1.0, Qt.DashLine))
            painter.setBrush(QColor(59, 130, 246, 22) if not self._selected_quads else Qt.NoBrush)
            painter.drawRect(mr)

        # 3. Hover frame for editable text blocks or interactive form fields
        if self._hover_block is not None and self.active_tool == "edit_text":
            pen = QPen(_qcolor(self.accent_color, 0.85), 1.5, Qt.DashLine)
            painter.setPen(pen)
            painter.drawRect(self._to_widget_rect(self._hover_block.rect))
        elif self._hover_widget is not None and self.active_tool == "select" and not self._hover_widget["is_readonly"]:
            painter.setPen(QPen(QColor("#2563eb"), 1.5, Qt.DashLine))
            painter.drawRect(self._to_widget_rect(self._hover_widget["rect"]))

        # 4. Text markups (highlight / underline / strikethrough)
        mk_stroke = max(1.0, 1.6 * self.zoom)
        for mk in self.engine.markups.get(self.page_idx, []):
            for r in mk.rects:
                wr = self._to_widget_rect(r)
                if mk.markup_type == "highlight":
                    painter.fillRect(wr, _qcolor(mk.color_hex, mk.opacity))
                elif mk.markup_type == "underline":
                    painter.setPen(QPen(_qcolor(mk.color_hex), mk_stroke))
                    painter.drawLine(wr.bottomLeft(), wr.bottomRight())
                elif mk.markup_type == "strikethrough":
                    painter.setPen(QPen(_qcolor(mk.color_hex), mk_stroke))
                    ym = (wr.top() + wr.bottom()) / 2.0
                    painter.drawLine(QPointF(wr.left(), ym), QPointF(wr.right(), ym))

        # 5. Whiteout & redaction boxes
        for wb in self.engine.whiteouts.get(self.page_idx, []):
            wr = self._to_widget_rect(wb.rect)
            painter.fillRect(wr, QColor("#ffffff"))
            painter.setPen(QPen(QColor("#94a3b8"), 1, Qt.DotLine))
            painter.drawRect(wr)
        for rb in self.engine.redactions.get(self.page_idx, []):
            wr = self._to_widget_rect(rb.rect)
            painter.fillRect(wr, QColor("#000000"))

        # 6. Ink & highlighter strokes
        for st in self.engine.ink_strokes.get(self.page_idx, []):
            self._paint_ink(painter, st.points, st.color_hex, st.stroke_width, st.opacity)
        if self._drawing_points:
            op = self.tool_opacity if self.active_tool == "highlighter" else 1.0
            self._paint_ink(painter, self._drawing_points, self.tool_color, self.tool_width, op)

        # 7. Geometric shapes
        for sh in self.engine.shapes.get(self.page_idx, []):
            self._paint_shape(painter, sh.shape_type, sh.rect, sh.color_hex, sh.stroke_width, sh.opacity)
        if self._shape_start and self._shape_cur:
            sx, sy = self._shape_start
            ex, ey = self._shape_cur
            if self.active_tool == "whiteout":
                painter.fillRect(self._to_widget_rect((min(sx, ex), min(sy, ey), max(sx, ex), max(sy, ey))), QColor(255, 255, 255, 220))
            elif self.active_tool == "redact":
                painter.fillRect(self._to_widget_rect((min(sx, ex), min(sy, ey), max(sx, ex), max(sy, ey))), QColor(0, 0, 0, 210))
            else:
                r = (sx, sy, ex, ey) if self.active_tool in ("line", "arrow") else (min(sx, ex), min(sy, ey), max(sx, ex), max(sy, ey))
                self._paint_shape(painter, self.active_tool, r, self.tool_color, self.tool_width, self.tool_opacity)

        # 8. Stamps, signatures, and inserted images
        for stp in self.engine.stamps.get(self.page_idx, []):
            wr = self._to_widget_rect(stp.rect)
            painter.save()
            painter.setOpacity(stp.opacity)
            painter.translate(wr.center())
            painter.rotate(stp.rotation)
            local_rect = QRectF(-wr.width() / 2.0, -wr.height() / 2.0, wr.width(), wr.height())
            if stp.kind == "image" and stp.image_bytes:
                pm = self._get_stamp_pixmap(stp)
                if pm is not None:
                    painter.drawPixmap(local_rect, pm, QRectF(pm.rect()))
            elif stp.kind in ("stamp", "watermark"):
                pen = QPen(_qcolor(stp.color_hex), 2.5)
                painter.setPen(pen)
                if stp.kind == "stamp":
                    painter.drawRect(local_rect)
                f = QFont(getattr(stp, "font_family", "Arial") or "Arial", max(6, int(round(stp.font_size * self.zoom))), QFont.Bold)
                fm = QFontMetricsF(f)
                max_w = max(12.0, local_rect.width() - (10.0 if stp.kind == "stamp" else 4.0))
                tw = fm.horizontalAdvance(stp.text)
                if tw > max_w and tw > 0:
                    scaled_pt = max(6.0, stp.font_size * self.zoom * (max_w / tw))
                    f.setPointSizeF(scaled_pt)
                painter.setFont(f)
                painter.drawText(local_rect, Qt.AlignCenter, stp.text)
            painter.restore()

        # 8b. Floating rich text boxes (if present)
        for tb in self.engine.text_boxes.get(self.page_idx, []):
            wr = self._to_widget_rect(tb.rect)
            painter.save()
            painter.translate(wr.topLeft())
            doc = QTextDocument()
            doc.setTextWidth(max(20.0, wr.width()))
            doc.setHtml(
                qt_html_to_clean_html(
                    tb.html,
                    default_font=tb.font_family,
                    default_size_pt=tb.font_size * self.zoom,
                    default_color=tb.color_hex,
                )
            )
            doc.drawContents(painter, QRectF(0, 0, wr.width(), wr.height()))
            painter.restore()

        # 9. Sticky note markers
        for nt in self.engine.sticky_notes.get(self.page_idx, []):
            cx, cy = nt.x * self.zoom, nt.y * self.zoom
            marker = QRectF(cx - 10, cy - 10, 20, 20)
            painter.setBrush(_qcolor(nt.color_hex or "#facc15"))
            painter.setPen(QPen(QColor("#854d0e"), 1.5))
            painter.drawRoundedRect(marker, 4, 4)
            painter.drawText(marker, Qt.AlignCenter, "💬")
            if getattr(nt, "locked", False):
                badge = QRectF(marker.right() - 7, marker.top() - 3, 9, 9)
                painter.setBrush(QColor("#0f172a"))
                painter.setPen(QPen(QColor("#ffffff"), 1.0))
                painter.drawEllipse(badge)

        # 10. Selection frame (and resize/rotate handles for resizable overlays & vector annotations)
        if self.selected_item is not None:
            bounds = self._annotation_bounds(self.selected_item)
            if bounds is not None:
                wr = self._to_widget_rect(bounds)
                painter.setPen(QPen(QColor("#2563eb"), 1.5, Qt.DashLine))
                painter.setBrush(Qt.NoBrush)
                painter.drawRect(wr)
                if isinstance(self.selected_item, ShapeItem) and self.selected_item.shape_type in ("line", "arrow"):
                    r = self.selected_item.rect
                    for ex, ey in ((r[0], r[1]), (r[2], r[3])):
                        ep = QPointF(ex * self.zoom, ey * self.zoom)
                        painter.setPen(QPen(QColor("#2563eb"), 1.8))
                        painter.setBrush(QColor("#ffffff"))
                        painter.drawEllipse(ep, 4.5, 4.5)
                elif isinstance(
                    self.selected_item,
                    (StampItem, FloatingTextBox, WhiteoutBox, RedactionBox, ShapeItem, InkStroke),
                ):
                    grip = QRectF(wr.right() - 5, wr.bottom() - 5, 10, 10)
                    painter.fillRect(grip, QColor("#2563eb"))
                if isinstance(self.selected_item, StampItem) and not getattr(self.selected_item, "locked", False):
                    hx, hy = self._rotation_handle_pdf_pos(self.selected_item)
                    hp = QPointF(hx * self.zoom, hy * self.zoom)
                    painter.setPen(QPen(QColor("#2563eb"), 1.2, Qt.DashLine))
                    painter.drawLine(QPointF(wr.center().x(), wr.top()), hp)
                    painter.setPen(QPen(QColor("#2563eb"), 1.8))
                    painter.setBrush(QColor("#ffffff"))
                    painter.drawEllipse(hp, 5.5, 5.5)
                    painter.setBrush(QColor("#2563eb"))
                    painter.setPen(Qt.NoPen)
                    painter.drawEllipse(hp, 2.0, 2.0)

        painter.end()

    def _get_stamp_pixmap(self, stp: StampItem) -> QPixmap | None:
        if not stp.image_bytes:
            return None
        key = (stp.item_id, len(stp.image_bytes))
        pm = self._stamp_pixmap_cache.get(key)
        if pm is not None:
            return pm if not pm.isNull() else None
        pm = QPixmap()
        pm.loadFromData(stp.image_bytes)
        if len(self._stamp_pixmap_cache) >= 32:
            self._stamp_pixmap_cache.clear()
        self._stamp_pixmap_cache[key] = pm
        return pm if not pm.isNull() else None

    def _paint_ink(
        self,
        painter: QPainter,
        pts: list[tuple[float, float]],
        color_hex: str,
        width: float,
        opacity: float,
    ) -> None:
        if len(pts) < 2:
            return
        path = QPainterPath(QPointF(pts[0][0] * self.zoom, pts[0][1] * self.zoom))
        for x, y in pts[1:]:
            path.lineTo(x * self.zoom, y * self.zoom)
        pen = QPen(_qcolor(color_hex, opacity), max(1.0, width * self.zoom), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)

    def _paint_shape(
        self,
        painter: QPainter,
        shape_type: str,
        rect: tuple[float, float, float, float],
        color_hex: str,
        width: float,
        opacity: float,
    ) -> None:
        pen = QPen(_qcolor(color_hex, opacity), max(1.0, width * self.zoom))
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        wr = self._to_widget_rect(rect)
        if shape_type == "rect":
            painter.drawRect(wr)
        elif shape_type == "ellipse":
            painter.drawEllipse(wr)
        elif shape_type in ("line", "arrow"):
            p0 = QPointF(rect[0] * self.zoom, rect[1] * self.zoom)
            p1 = QPointF(rect[2] * self.zoom, rect[3] * self.zoom)
            painter.drawLine(p0, p1)
            if shape_type == "arrow":
                ang = math.atan2(p1.y() - p0.y(), p1.x() - p0.x())
                head = max(8.0, width * self.zoom * 3.0)
                for sign in (-1, 1):
                    painter.drawLine(
                        p1,
                        QPointF(p1.x() - head * math.cos(ang + sign * 0.45), p1.y() - head * math.sin(ang + sign * 0.45)),
                    )
