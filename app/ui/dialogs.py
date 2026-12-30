"""Modal dialogs: Visual Page Organizer, Signature Studio, Watermark, Bates, Split, Merge, Protect, Metadata, Word-Flow Editor."""

from __future__ import annotations

import base64
import json
import logging
import math
import os
import sys
import pymupdf
from PySide6.QtCore import QEvent, QPoint, QRectF, QSettings, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QImage,
    QKeySequence,
    QPageLayout,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QShortcut,
    QTextCharFormat,
    QTextCursor,
    QTextListFormat,
    QTransform,
)
from PySide6.QtPrintSupport import QPrintDialog, QPrintPreviewWidget, QPrinter, QPrinterInfo
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QSlider,
    QSpinBox,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.core.document_ops import PageOp, _clean_pdf_stem, format_bates_label, normalize_bates_config, parse_page_ranges
from app.core.fonts import available_ui_fonts
from app.core.pdf_engine import PDFDocumentEngine
from app.core.signature import extract_signature_ink_bytes, render_typed_signature_png


def _make_ok_cancel_buttons(
    accept_slot,
    reject_slot,
    ok_text: str | None = None,
) -> QDialogButtonBox:
    """Create an Ok/Cancel dialog button box with accented primary action styling."""
    btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    ok_btn = btns.button(QDialogButtonBox.Ok)
    ok_btn.setObjectName("PrimaryBtn")
    if ok_text:
        ok_btn.setText(ok_text)
    btns.accepted.connect(accept_slot)
    btns.rejected.connect(reject_slot)
    return btns


class OrganizerDialog(QDialog):
    """Visual Page Grid organizer supporting reorder, rotate, delete, duplicate, blank page, extract."""

    def __init__(self, pdf_bytes: bytes, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Organize Pages")
        self.resize(860, 580)
        self._pdf_bytes = pdf_bytes
        self._engine = PDFDocumentEngine(pdf_bytes)
        self.extract_indices: list[int] | None = None
        self.extract_ops: list[PageOp] | None = None

        root = QVBoxLayout(self)

        bar = QHBoxLayout()
        for label, slot in [
            ("◀ Move Left", lambda: self._move(-1)),
            ("▶ Move Right", lambda: self._move(1)),
            ("↺ Rotate Left", lambda: self._rotate(-90)),
            ("↻ Rotate Right", lambda: self._rotate(90)),
            ("⟲ Reset Rot.", self._reset_rotations),
            ("⧉ Duplicate", self._duplicate),
            ("+ Blank Page", self._insert_blank),
            ("⇅ Reverse", self._reverse),
            ("⤓ Extract Selected", self._extract),
            ("🗑 Delete", self._delete),
        ]:
            btn = QPushButton(label)
            if "Delete" in label:
                btn.setObjectName("DangerBtn")
            elif "Reverse" in label:
                self.btn_reverse = btn
            elif "Reset Rot." in label:
                btn.setToolTip("Reset pending rotation deltas on selected pages (or all if none selected)")
                self.btn_reset_rot = btn
            elif "Extract Selected" in label:
                self.btn_extract = btn
            btn.clicked.connect(slot)
            bar.addWidget(btn)
        root.addLayout(bar)

        self.grid = QListWidget()
        self.grid.setViewMode(QListWidget.IconMode)
        self.grid.setIconSize(QSize(130, 170))
        self.grid.setGridSize(QSize(160, 210))
        self.grid.setResizeMode(QListWidget.Adjust)
        self.grid.setSelectionMode(QListWidget.ExtendedSelection)
        self.grid.setDragDropMode(QListWidget.InternalMove)
        self.grid.setSpacing(8)
        QShortcut(
            QKeySequence(Qt.Key_Delete),
            self.grid,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self._delete,
        )
        QShortcut(
            QKeySequence(Qt.Key_Backspace),
            self.grid,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self._delete,
        )
        QShortcut(
            QKeySequence("Ctrl+D"),
            self.grid,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self._duplicate,
        )
        QShortcut(
            QKeySequence("Ctrl+A"),
            self.grid,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self.grid.selectAll,
        )
        QShortcut(
            QKeySequence("Ctrl+I"),
            self.grid,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self._invert_selection,
        )
        root.addWidget(self.grid)

        status_row = QHBoxLayout()
        self.lbl_status = QLabel()
        self.lbl_status.setStyleSheet("font-size: 11px;")
        self.lbl_shortcuts = QLabel("Shortcuts: Ctrl+A All • Ctrl+I Invert • Ctrl+D Duplicate • Del Delete")
        self.lbl_shortcuts.setStyleSheet("font-size: 11px; color: #64748b;")
        status_row.addWidget(self.lbl_status)
        status_row.addStretch()
        status_row.addWidget(self.lbl_shortcuts)
        root.addLayout(status_row)
        self.grid.itemSelectionChanged.connect(self._update_status)

        self._populate()

        root.addWidget(_make_ok_cancel_buttons(self.accept, self.reject, "Apply Page Changes"))

    def _populate(self) -> None:
        self.grid.clear()
        for pno in range(self._engine.page_count):
            samples, w, h, stride = self._engine.render_thumbnail_rgb(pno, max_width=130)
            qimg = QImage(samples, w, h, stride, QImage.Format_RGB888).copy()
            pm = QPixmap.fromImage(qimg)
            data = {"orig_idx": pno, "rot": 0}
            item = QListWidgetItem(QIcon(pm), f"Page {pno + 1}")
            item.setData(Qt.UserRole, data)
            item.setData(Qt.UserRole + 1, pm)
            item.setToolTip(self._format_page_tooltip(data))
            self.grid.addItem(item)
        self._engine.invalidate_cache()
        self._update_status()

    def _update_status(self) -> None:
        total = self.grid.count()
        sel = len(self.grid.selectedItems())
        self.lbl_status.setText(f"{total} page(s) • {sel} selected" if sel else f"{total} page(s)")
        page_lbl = "page" if total == 1 else "pages"
        self.setWindowTitle(f"Organize Pages ({total} {page_lbl})")
        self.btn_reverse.setEnabled(total >= 2)
        target_rows = self._selected_rows() or list(range(total))
        rot_count = sum(
            1 for r in target_rows if int((self.grid.item(r).data(Qt.UserRole) or {}).get("rot", 0)) != 0
        )
        self.btn_reset_rot.setEnabled(rot_count > 0)
        self.btn_reset_rot.setText(f"⟲ Reset Rot. ({rot_count})" if rot_count > 0 else "⟲ Reset Rot.")
        self.btn_extract.setText(f"⤓ Extract Selected ({sel})" if sel else "⤓ Extract Selected")
        self.btn_extract.setToolTip(
            f"Extract {sel} selected page(s) to a new PDF" if sel else "Select one or more pages to extract"
        )

    def _reverse(self) -> None:
        count = self.grid.count()
        if count < 2:
            return
        selected_ids = {id(it) for it in self.grid.selectedItems()}
        items = [self.grid.takeItem(0) for _ in range(count)]
        for it in reversed(items):
            self.grid.addItem(it)
            it.setSelected(id(it) in selected_ids)
        self._update_status()

    def _selected_rows(self) -> list[int]:
        return sorted({self.grid.row(it) for it in self.grid.selectedItems()})

    def _invert_selection(self) -> None:
        for i in range(self.grid.count()):
            it = self.grid.item(i)
            it.setSelected(not it.isSelected())
        self._update_status()

    def _move(self, delta: int) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        if delta < 0:
            limit = 0
            for r in rows:
                if r > limit:
                    it = self.grid.takeItem(r)
                    self.grid.insertItem(r - 1, it)
                    it.setSelected(True)
                    limit = r
                else:
                    limit = r + 1
        else:
            limit = self.grid.count() - 1
            for r in reversed(rows):
                if r < limit:
                    it = self.grid.takeItem(r)
                    self.grid.insertItem(r + 1, it)
                    it.setSelected(True)
                    limit = r
                else:
                    limit = r - 1

    @staticmethod
    def _format_page_label(data: dict) -> str:
        base_lbl = f"Page {data['orig_idx'] + 1}" if data["orig_idx"] is not None else "Blank Page"
        copy_suffix = " (Copy)" if data.get("copy") else ""
        rot_suffix = f" ({data['rot']}°)" if data.get("rot") else ""
        return f"{base_lbl}{copy_suffix}{rot_suffix}"

    @staticmethod
    def _format_page_tooltip(data: dict) -> str:
        base = f"Original Page {data['orig_idx'] + 1}" if data["orig_idx"] is not None else "Inserted Blank Page"
        parts = [base]
        if data.get("copy"):
            parts.append("Duplicate copy")
        rot = int(data.get("rot", 0))
        if rot:
            parts.append(f"Rotated {rot}°")
        return " • ".join(parts)

    def _apply_rotation_to_item(self, it: QListWidgetItem, rot: int) -> None:
        data = dict(it.data(Qt.UserRole))
        data["rot"] = rot % 360
        it.setData(Qt.UserRole, data)
        orig_pm = it.data(Qt.UserRole + 1)
        if isinstance(orig_pm, QPixmap) and not orig_pm.isNull():
            rot_pm = orig_pm.transformed(QTransform().rotate(data["rot"]), Qt.SmoothTransformation)
            it.setIcon(QIcon(rot_pm.scaled(130, 170, Qt.KeepAspectRatio, Qt.SmoothTransformation)))
        it.setText(self._format_page_label(data))
        it.setToolTip(self._format_page_tooltip(data))

    def _rotate(self, delta: int) -> None:
        for r in self._selected_rows():
            it = self.grid.item(r)
            data = it.data(Qt.UserRole) or {}
            self._apply_rotation_to_item(it, int(data.get("rot", 0)) + delta)
        self._update_status()

    def _reset_rotations(self) -> None:
        rows = self._selected_rows() or list(range(self.grid.count()))
        for r in rows:
            it = self.grid.item(r)
            data = it.data(Qt.UserRole) or {}
            if int(data.get("rot", 0)) != 0:
                self._apply_rotation_to_item(it, 0)
        self._update_status()

    def _duplicate(self) -> None:
        for r in reversed(self._selected_rows()):
            src = self.grid.item(r)
            data = dict(src.data(Qt.UserRole))
            data["copy"] = True
            clone = QListWidgetItem(src.icon(), self._format_page_label(data))
            clone.setData(Qt.UserRole, data)
            clone.setData(Qt.UserRole + 1, src.data(Qt.UserRole + 1))
            clone.setToolTip(self._format_page_tooltip(data))
            self.grid.insertItem(r + 1, clone)
        self._update_status()

    def _insert_blank(self) -> None:
        rows = self._selected_rows()
        insert_at = (rows[-1] + 1) if rows else self.grid.count()
        pm = QPixmap(110, 155)
        pm.fill(Qt.white)
        data = {"orig_idx": None, "rot": 0}
        it = QListWidgetItem(QIcon(pm), "Blank Page")
        it.setData(Qt.UserRole, data)
        it.setData(Qt.UserRole + 1, pm)
        it.setToolTip(self._format_page_tooltip(data))
        self.grid.insertItem(insert_at, it)
        self._update_status()

    def _delete(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        if len(rows) >= self.grid.count():
            QMessageBox.warning(self, "Organize Pages", "At least one page must remain in the document.")
            return
        for r in reversed(rows):
            self.grid.takeItem(r)
        self._update_status()

    def _extract(self) -> None:
        indices: list[int] = []
        ops: list[PageOp] = []
        for r in self._selected_rows():
            data = self.grid.item(r).data(Qt.UserRole)
            if data["orig_idx"] is not None:
                indices.append(data["orig_idx"])
                ops.append(PageOp(original_index=data["orig_idx"], rotation_delta=int(data.get("rot", 0))))
        if not indices:
            QMessageBox.information(self, "Extract Pages", "Select one or more existing pages first.")
            return
        self.extract_indices = indices
        self.extract_ops = ops
        self.accept()

    def get_operations(self) -> list[PageOp]:
        ops: list[PageOp] = []
        for i in range(self.grid.count()):
            data = self.grid.item(i).data(Qt.UserRole)
            ops.append(PageOp(original_index=data["orig_idx"], rotation_delta=data["rot"]))
        return ops


class _SignaturePad(QWidget):
    """Canvas widget for drawing electronic signatures."""

    strokesChanged = Signal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(480, 170)
        self._strokes: list[list[QPoint]] = []
        self._cur: list[QPoint] = []
        self.pen_color = QColor("#000000")

    def clear(self) -> None:
        self._strokes.clear()
        self._cur.clear()
        self.strokesChanged.emit(0)
        self.update()

    def undo_stroke(self) -> None:
        if self._strokes:
            self._strokes.pop()
            self.strokesChanged.emit(len(self._strokes))
            self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._cur = [event.position().toPoint()]
            self.update()

    def mouseMoveEvent(self, event) -> None:
        if self._cur:
            self._cur.append(event.position().toPoint())
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if self._cur:
            self._strokes.append(self._cur)
            self._cur = []
            self.strokesChanged.emit(len(self._strokes))
            self.update()

    def _paint_strokes(self, p: QPainter, strokes: list[list[QPoint]], width: float) -> None:
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(QPen(self.pen_color, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        for st in strokes:
            if len(st) == 1:
                p.drawPoint(st[0])
            elif len(st) >= 2:
                path = QPainterPath(st[0])
                for pt in st[1:]:
                    path.lineTo(pt)
                p.drawPath(path)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), Qt.white)
        p.setPen(QPen(QColor("#cbd5e1"), 1))
        p.drawRect(0, 0, self.width() - 1, self.height() - 1)
        self._paint_strokes(p, self._strokes + ([self._cur] if self._cur else []), 2.8)

    def to_png_bytes(self) -> bytes | None:
        if not self._strokes:
            return None
        xs = [pt.x() for st in self._strokes for pt in st]
        ys = [pt.y() for st in self._strokes for pt in st]
        if not xs or not ys:
            return None
        img = QImage(self.size(), QImage.Format_RGBA8888)
        img.fill(Qt.transparent)
        p = QPainter(img)
        self._paint_strokes(p, self._strokes, 3.0)
        p.end()

        pad = 12
        x0 = max(0, min(xs) - pad)
        y0 = max(0, min(ys) - pad)
        x1 = min(self.width(), max(xs) + pad + 1)
        y1 = min(self.height(), max(ys) + pad + 1)
        cropped = img.copy(x0, y0, max(1, x1 - x0), max(1, y1 - y0))

        from PySide6.QtCore import QBuffer, QIODevice

        qbuf = QBuffer()
        qbuf.open(QIODevice.WriteOnly)
        cropped.save(qbuf, "PNG")
        return bytes(qbuf.data())


class SignatureDialog(QDialog):
    """Draw, type, upload, or reuse electronic signatures with adaptive background removal."""

    _SAVED_SIGNATURES: list[tuple[str, bytes]] = []
    _SETTINGS_KEY = "saved_signatures"
    _MAX_SAVED = 8

    @classmethod
    def _load_saved_signatures(cls, force: bool = False) -> None:
        if not force and cls._SAVED_SIGNATURES:
            return
        try:
            raw = QSettings("Personal", "Personal PDF Suite").value(cls._SETTINGS_KEY, "[]")
            items = json.loads(raw) if isinstance(raw, str) else []
            loaded: list[tuple[str, bytes]] = []
            if isinstance(items, list):
                for entry in items[: cls._MAX_SAVED]:
                    if isinstance(entry, (list, tuple)) and len(entry) == 2:
                        try:
                            lbl, b64 = str(entry[0]), str(entry[1])
                            png_bytes = base64.b64decode(b64.encode("ascii"), validate=True)
                        except (ValueError, UnicodeEncodeError):
                            continue
                        if png_bytes:
                            loaded.append((lbl, png_bytes))
            if loaded:
                cls._SAVED_SIGNATURES[:] = loaded
        except Exception as err:
            logging.getLogger(__name__).warning("Failed to load saved signatures: %s", err)

    @classmethod
    def _persist_saved_signatures(cls) -> None:
        try:
            payload = json.dumps(
                [[lbl, base64.b64encode(png).decode("ascii")] for lbl, png in cls._SAVED_SIGNATURES[: cls._MAX_SAVED]],
                ensure_ascii=True,
            )
            settings = QSettings("Personal", "Personal PDF Suite")
            settings.setValue(cls._SETTINGS_KEY, payload)
            settings.sync()
        except Exception as err:
            logging.getLogger(__name__).warning("Failed to persist saved signatures: %s", err)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._load_saved_signatures()
        self.setWindowTitle("Create Signature")
        self.resize(560, 410)
        self.result_png_bytes: bytes | None = None
        self._raw_upload_bytes: bytes | None = None
        self._ink_color_hex: str = "#000000"
        self._typed_style: str = "script"

        root = QVBoxLayout(self)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs)

        # Tab 1: Draw
        w_draw = QWidget()
        ld = QVBoxLayout(w_draw)
        self.pad = _SignaturePad()
        ld.addWidget(self.pad, alignment=Qt.AlignCenter)
        dh = QHBoxLayout()
        self.btn_undo_stroke = QPushButton("Undo Stroke")
        self.btn_undo_stroke.clicked.connect(self.pad.undo_stroke)
        self.btn_clear_pad = QPushButton("Clear")
        self.btn_clear_pad.clicked.connect(self.pad.clear)
        self.btn_undo_stroke.setEnabled(False)
        self.btn_clear_pad.setEnabled(False)
        self.pad.strokesChanged.connect(
            lambda n: (
                self.btn_undo_stroke.setEnabled(n > 0),
                self.btn_clear_pad.setEnabled(n > 0),
            )
        )
        btn_black = QPushButton("Black Ink")
        btn_black.clicked.connect(lambda: self._set_ink("#000000"))
        btn_blue = QPushButton("Blue Ink")
        btn_blue.clicked.connect(lambda: self._set_ink("#0033aa"))
        btn_red = QPushButton("Red Ink")
        btn_red.clicked.connect(lambda: self._set_ink("#b91c1c"))
        for b in (self.btn_undo_stroke, self.btn_clear_pad, btn_black, btn_blue, btn_red):
            dh.addWidget(b)
        dh.addStretch()
        ld.addLayout(dh)
        self.tabs.addTab(w_draw, "Draw")

        # Tab 2: Type
        w_type = QWidget()
        lt = QVBoxLayout(w_type)
        self.type_input = QLineEdit()
        self.type_input.setPlaceholderText("Type your signature name...")
        lt.addWidget(self.type_input)

        th_type = QHBoxLayout()
        th_type.addWidget(QLabel("Style:"))
        self.type_style_combo = QComboBox()
        self.type_style_combo.addItem("Cursive Script", "script")
        self.type_style_combo.addItem("Georgia Serif", "serif")
        self.type_style_combo.addItem("Classic Italic", "classic")
        self.type_style_combo.currentIndexChanged.connect(self._on_type_style_changed)
        th_type.addWidget(self.type_style_combo)
        for lbl, hex_c in [("Black", "#000000"), ("Blue", "#0033aa"), ("Red", "#b91c1c")]:
            b_col = QPushButton(lbl)
            b_col.clicked.connect(lambda _=False, hc=hex_c: self._set_ink(hc))
            th_type.addWidget(b_col)
        th_type.addStretch()
        lt.addLayout(th_type)

        self.type_preview = QLabel("Your Signature")
        self.type_preview.setAlignment(Qt.AlignCenter)
        self.type_preview.setFont(QFont("Segoe Script", 24, QFont.Bold))
        self.type_preview.setStyleSheet(
            "background-color: #ffffff; color: #000000; border: 1px solid #cbd5e1; border-radius: 6px; padding: 8px;"
        )
        self.type_input.textChanged.connect(lambda t: self.type_preview.setText(t.strip() or "Your Signature"))
        lt.addWidget(self.type_preview, stretch=1)
        self.tabs.addTab(w_type, "Type")

        # Tab 3: Upload with paper removal
        w_img = QWidget()
        li = QVBoxLayout(w_img)
        btn_pick = QPushButton("Choose Signature Image (PNG/JPG)...")
        btn_pick.clicked.connect(self._pick_image)
        li.addWidget(btn_pick)
        self.chk_rm_bg = QCheckBox("Remove paper background (Extract transparent ink)")
        self.chk_rm_bg.setChecked(True)
        li.addWidget(self.chk_rm_bg)
        th = QHBoxLayout()
        th.addWidget(QLabel("Ink Sensitivity:"))
        self.slider_thresh = QSlider(Qt.Horizontal)
        self.slider_thresh.setRange(140, 250)
        self.slider_thresh.setValue(215)
        self.lbl_thresh_val = QLabel(str(self.slider_thresh.value()))
        self.lbl_thresh_val.setMinimumWidth(28)
        self.lbl_thresh_val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.slider_thresh.valueChanged.connect(
            lambda v: (self.lbl_thresh_val.setText(str(v)), self._refresh_upload_preview())
        )
        self.chk_rm_bg.toggled.connect(self.slider_thresh.setEnabled)
        self.chk_rm_bg.toggled.connect(self.lbl_thresh_val.setEnabled)
        self.chk_rm_bg.toggled.connect(lambda _: self._refresh_upload_preview())
        th.addWidget(self.slider_thresh, stretch=1)
        th.addWidget(self.lbl_thresh_val)
        li.addLayout(th)
        self.upload_preview = QLabel("No image loaded")
        self.upload_preview.setAlignment(Qt.AlignCenter)
        self.upload_preview.setMinimumHeight(130)
        self.upload_preview.setStyleSheet(
            "background-color: #ffffff; color: #475569; border: 1px solid #cbd5e1; border-radius: 6px; padding: 6px;"
        )
        li.addWidget(self.upload_preview, stretch=1)
        self.tabs.addTab(w_img, "Upload Image")

        # Tab 4: Saved Signatures
        w_saved = QWidget()
        ls = QVBoxLayout(w_saved)
        self.saved_list = QListWidget()
        self.saved_list.setObjectName("SignatureSavedList")
        self.saved_list.setIconSize(QSize(220, 64))
        self.saved_list.itemDoubleClicked.connect(lambda _it: self._on_accept())
        QShortcut(
            QKeySequence(Qt.Key_Delete),
            self.saved_list,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self._delete_selected_saved,
        )
        ls.addWidget(self.saved_list)
        saved_btns = QHBoxLayout()
        saved_btns.addStretch()
        self.btn_delete_saved = QPushButton("Delete Selected")
        self.btn_delete_saved.clicked.connect(self._delete_selected_saved)
        self.btn_clear_saved = QPushButton("Clear Saved Signatures")
        self.btn_clear_saved.clicked.connect(self._clear_saved)
        saved_btns.addWidget(self.btn_delete_saved)
        saved_btns.addWidget(self.btn_clear_saved)
        ls.addLayout(saved_btns)
        self.tabs.addTab(w_saved, f"Saved ({len(self._SAVED_SIGNATURES)})")
        self._populate_saved_list()

        bottom_row = QHBoxLayout()
        self.chk_save_reuse = QCheckBox("Save signature for quick reuse")
        self.chk_save_reuse.setChecked(True)
        bottom_row.addWidget(self.chk_save_reuse)
        bottom_row.addStretch()
        bottom_row.addWidget(_make_ok_cancel_buttons(self._on_accept, self.reject, "Place Signature"))
        root.addLayout(bottom_row)

    def _populate_saved_list(self) -> None:
        self.saved_list.clear()
        for idx, (label, png_bytes) in enumerate(self._SAVED_SIGNATURES):
            pm = QPixmap()
            pm.loadFromData(png_bytes, "PNG")
            it = QListWidgetItem(QIcon(pm), label)
            it.setData(Qt.UserRole, idx)
            self.saved_list.addItem(it)
        if self.saved_list.count() > 0:
            self.saved_list.setCurrentRow(0)
        self.tabs.setTabText(3, f"Saved ({len(self._SAVED_SIGNATURES)})")
        has_saved = bool(self._SAVED_SIGNATURES)
        self.btn_delete_saved.setEnabled(has_saved)
        self.btn_clear_saved.setEnabled(has_saved)

    def _delete_selected_saved(self) -> None:
        row = self.saved_list.currentRow()
        if not (0 <= row < len(self._SAVED_SIGNATURES)):
            return
        self._SAVED_SIGNATURES.pop(row)
        self._persist_saved_signatures()
        self._populate_saved_list()
        if self.saved_list.count() > 0:
            self.saved_list.setCurrentRow(min(row, self.saved_list.count() - 1))

    def _clear_saved(self) -> None:
        self._SAVED_SIGNATURES.clear()
        self._persist_saved_signatures()
        self._populate_saved_list()

    def _on_type_style_changed(self, _idx: int) -> None:
        self._typed_style = str(self.type_style_combo.currentData() or "script")
        font_map = {
            "script": QFont("Segoe Script", 24, QFont.Bold),
            "serif": QFont("Georgia", 24, QFont.Normal, True),
            "classic": QFont("Times New Roman", 24, QFont.Normal, True),
        }
        self.type_preview.setFont(font_map.get(self._typed_style, font_map["script"]))

    def _set_ink(self, hex_col: str) -> None:
        self._ink_color_hex = hex_col
        self.pad.pen_color = QColor(hex_col)
        self.pad.update()
        self.type_preview.setStyleSheet(
            f"background-color: #ffffff; color: {hex_col}; border: 1px solid #cbd5e1; border-radius: 6px; padding: 8px;"
        )

    def _pick_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Signature Image", "", "Images (*.png *.jpg *.jpeg *.bmp *.webp)"
        )
        if not path:
            return
        try:
            with open(path, "rb") as f:
                raw = f.read()
            png = extract_signature_ink_bytes(
                raw,
                remove_bg=self.chk_rm_bg.isChecked(),
                threshold=self.slider_thresh.value(),
            )
        except Exception as err:
            QMessageBox.warning(self, "Signature Image", f"Could not load image:\n{err}")
            return
        self._raw_upload_bytes = raw
        self._display_upload_png(png)

    def _refresh_upload_preview(self) -> None:
        if not self._raw_upload_bytes:
            return
        try:
            png = extract_signature_ink_bytes(
                self._raw_upload_bytes,
                remove_bg=self.chk_rm_bg.isChecked(),
                threshold=self.slider_thresh.value(),
            )
        except Exception as err:
            QMessageBox.warning(self, "Signature Image", f"Could not process image:\n{err}")
            return
        self._display_upload_png(png)

    def _display_upload_png(self, png: bytes) -> None:
        self._processed_upload_png = png
        pm = QPixmap()
        pm.loadFromData(png, "PNG")
        self.upload_preview.setPixmap(pm.scaled(420, 140, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def _on_accept(self) -> None:
        tab_idx = self.tabs.currentIndex()
        label = "Drawn Signature"
        if tab_idx == 0:
            self.result_png_bytes = self.pad.to_png_bytes()
        elif tab_idx == 1:
            txt = self.type_input.text().strip()
            if txt:
                label = f"Typed: {txt}"
                self.result_png_bytes = render_typed_signature_png(
                    txt, self._ink_color_hex, font_style=self._typed_style
                )
        elif tab_idx == 2:
            label = "Uploaded Signature"
            self.result_png_bytes = getattr(self, "_processed_upload_png", None)
        else:
            row = self.saved_list.currentRow()
            if 0 <= row < len(self._SAVED_SIGNATURES):
                self.result_png_bytes = self._SAVED_SIGNATURES[row][1]

        if not self.result_png_bytes:
            QMessageBox.warning(self, "Signature", "Please draw, type, upload, or select a signature first.")
            return
        if tab_idx != 3 and self.chk_save_reuse.isChecked():
            existing = [b for _, b in self._SAVED_SIGNATURES]
            if self.result_png_bytes not in existing:
                self._SAVED_SIGNATURES.insert(0, (label, self.result_png_bytes))
                del self._SAVED_SIGNATURES[self._MAX_SAVED :]
                self._persist_saved_signatures()
        self.accept()


def _safe_qcolor(color_hex: str) -> QColor:
    col = QColor(color_hex or "#000000")
    return col if col.isValid() else QColor("#000000")


def _style_color_swatch_btn(btn: QPushButton, color_hex: str) -> None:
    col = _safe_qcolor(color_hex)
    lum = 0.299 * col.red() + 0.587 * col.green() + 0.114 * col.blue()
    fg = "#0f172a" if lum > 150 else "#ffffff"
    btn.setText(col.name().upper())
    btn.setStyleSheet(
        f"background-color: {col.name()}; color: {fg}; border: 1px solid #64748b; "
        "border-radius: 5px; padding: 4px 10px; font-weight: 600;"
    )


def _norm_dialog_angle(angle: float) -> int:
    if isinstance(angle, bool):
        return 0
    try:
        num = float(angle)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(num):
        return 0
    norm = ((num + 180.0) % 360.0) - 180.0
    val = int(round(norm))
    return 180 if val == -180 and num > 0 else val


def _safe_dialog_int(value: object, default: int) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(num):
        return default
    return int(round(num))


class WatermarkDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        editing: bool = False,
        text: str = "CONFIDENTIAL",
        font_family: str = "Arial",
        font_size: int = 48,
        angle: int = -45,
        opacity_pct: int = 25,
        color_hex: str = "#ff0000",
        pos_x: float = 0.0,
        pos_y: float = 0.0,
    ):
        super().__init__(parent)
        self.setWindowTitle("Edit Watermark Properties" if editing else "Add Watermark")
        self.color_hex = color_hex
        self._editing = editing
        form = QFormLayout(self)

        self.txt = QLineEdit(text)
        self.font_combo = QComboBox()
        fonts = available_ui_fonts()
        self.font_combo.addItems(fonts)
        self.font_combo.setMaxVisibleItems(16)
        f_idx = self.font_combo.findText(font_family, Qt.MatchFixedString)
        if f_idx >= 0:
            self.font_combo.setCurrentIndex(f_idx)

        self.size = QSpinBox()
        self.size.setRange(10, 160)
        self.size.setValue(_safe_dialog_int(font_size, 48))
        self.size.setSuffix(" pt")

        self.angle = QSpinBox()
        self.angle.setRange(-180, 180)
        self.angle.setValue(_norm_dialog_angle(angle))
        self.angle.setSuffix("°")

        self.opacity = QSpinBox()
        self.opacity.setRange(5, 100)
        self.opacity.setValue(_safe_dialog_int(opacity_pct, 25))
        self.opacity.setSuffix("%")

        self.btn_col = QPushButton()
        _style_color_swatch_btn(self.btn_col, self.color_hex)
        self.btn_col.clicked.connect(self._pick_col)

        form.addRow("Watermark Text:", self.txt)
        form.addRow("Font:", self.font_combo)
        form.addRow("Font Size:", self.size)
        form.addRow("Rotation Angle:", self.angle)
        form.addRow("Opacity:", self.opacity)
        form.addRow("Color:", self.btn_col)

        if editing:
            self.pos_x = QSpinBox()
            self.pos_x.setRange(0, 5000)
            self.pos_x.setValue(_safe_dialog_int(pos_x, 0))
            self.pos_x.setSuffix(" pt")
            self.pos_y = QSpinBox()
            self.pos_y.setRange(0, 5000)
            self.pos_y.setValue(_safe_dialog_int(pos_y, 0))
            self.pos_y.setSuffix(" pt")
            pos_row = QHBoxLayout()
            pos_row.addWidget(QLabel("X:"))
            pos_row.addWidget(self.pos_x)
            pos_row.addWidget(QLabel("Y:"))
            pos_row.addWidget(self.pos_y)
            form.addRow("Center Position:", pos_row)
        else:
            self.scope_combo = QComboBox()
            self.scope_combo.addItems(["All Pages", "Current Page Only"])
            form.addRow("Apply To:", self.scope_combo)

        self.lbl_summary = QLabel()
        self.lbl_summary.setStyleSheet("font-size: 11px; color: #64748b;")
        form.addRow("Summary:", self.lbl_summary)
        self.font_combo.currentTextChanged.connect(self._update_summary)
        self.size.valueChanged.connect(self._update_summary)
        self.angle.valueChanged.connect(self._update_summary)
        self.opacity.valueChanged.connect(self._update_summary)
        self._update_summary()

        btns = _make_ok_cancel_buttons(self.accept, self.reject)
        self.btn_reset = QPushButton("Reset Defaults")
        self.btn_reset.setToolTip("Restore default font size, angle, opacity, and color")
        self.btn_reset.clicked.connect(self._reset_defaults)
        btns.addButton(self.btn_reset, QDialogButtonBox.ResetRole)
        form.addRow(btns)

    def _reset_defaults(self) -> None:
        self.size.setValue(48)
        self.angle.setValue(-45)
        self.opacity.setValue(25)
        self.color_hex = "#ff0000"
        _style_color_swatch_btn(self.btn_col, self.color_hex)
        self._update_summary()

    def _update_summary(self, *_args) -> None:
        self.lbl_summary.setText(
            f"{self.font_combo.currentText()} • {self.size.value()} pt • "
            f"{self.angle.value()}° • {self.opacity.value()}% opacity"
        )

    def _pick_col(self) -> None:
        c = QColorDialog.getColor(_safe_qcolor(self.color_hex), self, "Watermark Color")
        if c.isValid():
            self.color_hex = c.name()
            _style_color_swatch_btn(self.btn_col, self.color_hex)


class StampPropertiesDialog(QDialog):
    """Edit stamp text, font, size, color, opacity, rotation, position, and dimensions."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        text: str = "APPROVED",
        font_family: str = "Arial",
        font_size: int = 18,
        angle: int = -8,
        opacity_pct: int = 85,
        color_hex: str = "#dc2626",
        pos_x: float = 0.0,
        pos_y: float = 0.0,
        width_pt: float = 180.0,
        height_pt: float = 52.0,
    ):
        super().__init__(parent)
        self.setWindowTitle("Stamp Properties")
        self.color_hex = color_hex
        self._orig_size = (_safe_dialog_int(width_pt, 180), _safe_dialog_int(height_pt, 52))
        form = QFormLayout(self)

        self.txt = QLineEdit(text)
        self.font_combo = QComboBox()
        self.font_combo.addItems(available_ui_fonts())
        self.font_combo.setMaxVisibleItems(16)
        f_idx = self.font_combo.findText(font_family, Qt.MatchFixedString)
        if f_idx >= 0:
            self.font_combo.setCurrentIndex(f_idx)

        self.size = QSpinBox()
        self.size.setRange(8, 140)
        self.size.setValue(_safe_dialog_int(font_size, 18))
        self.size.setSuffix(" pt")

        self.angle = QSpinBox()
        self.angle.setRange(-180, 180)
        self.angle.setValue(_norm_dialog_angle(angle))
        self.angle.setSuffix("°")

        self.opacity = QSpinBox()
        self.opacity.setRange(5, 100)
        self.opacity.setValue(_safe_dialog_int(opacity_pct, 85))
        self.opacity.setSuffix("%")

        self.btn_col = QPushButton()
        _style_color_swatch_btn(self.btn_col, self.color_hex)
        self.btn_col.clicked.connect(self._pick_col)

        self.pos_x = QSpinBox()
        self.pos_x.setRange(0, 5000)
        self.pos_x.setValue(_safe_dialog_int(pos_x, 0))
        self.pos_x.setSuffix(" pt")
        self.pos_y = QSpinBox()
        self.pos_y.setRange(0, 5000)
        self.pos_y.setValue(_safe_dialog_int(pos_y, 0))
        self.pos_y.setSuffix(" pt")
        pos_row = QHBoxLayout()
        pos_row.addWidget(QLabel("X:"))
        pos_row.addWidget(self.pos_x)
        pos_row.addWidget(QLabel("Y:"))
        pos_row.addWidget(self.pos_y)

        self.box_w = QSpinBox()
        self.box_w.setRange(40, 2000)
        self.box_w.setValue(self._orig_size[0])
        self.box_w.setSuffix(" pt")
        self.box_h = QSpinBox()
        self.box_h.setRange(20, 2000)
        self.box_h.setValue(self._orig_size[1])
        self.box_h.setSuffix(" pt")
        dim_row = QHBoxLayout()
        dim_row.addWidget(QLabel("W:"))
        dim_row.addWidget(self.box_w)
        dim_row.addWidget(QLabel("H:"))
        dim_row.addWidget(self.box_h)

        form.addRow("Stamp Text:", self.txt)
        form.addRow("Font:", self.font_combo)
        form.addRow("Font Size:", self.size)
        form.addRow("Rotation Angle:", self.angle)
        form.addRow("Opacity:", self.opacity)
        form.addRow("Color:", self.btn_col)
        form.addRow("Center Position:", pos_row)
        form.addRow("Box Size:", dim_row)

        self.lbl_summary = QLabel()
        self.lbl_summary.setStyleSheet("font-size: 11px; color: #64748b;")
        form.addRow("Summary:", self.lbl_summary)
        self.font_combo.currentTextChanged.connect(self._update_summary)
        self.size.valueChanged.connect(self._update_summary)
        self.angle.valueChanged.connect(self._update_summary)
        self.opacity.valueChanged.connect(self._update_summary)
        self._update_summary()

        btns = _make_ok_cancel_buttons(self.accept, self.reject)
        self.btn_reset = QPushButton("Reset Defaults")
        self.btn_reset.setToolTip("Restore default font size, angle, opacity, color, and original box size")
        self.btn_reset.clicked.connect(self._reset_defaults)
        btns.addButton(self.btn_reset, QDialogButtonBox.ResetRole)
        form.addRow(btns)

    def _reset_defaults(self) -> None:
        self.size.setValue(18)
        self.angle.setValue(-8)
        self.opacity.setValue(85)
        self.color_hex = "#dc2626"
        _style_color_swatch_btn(self.btn_col, self.color_hex)
        self.box_w.setValue(self._orig_size[0])
        self.box_h.setValue(self._orig_size[1])
        self._update_summary()

    def _update_summary(self, *_args) -> None:
        self.lbl_summary.setText(
            f"{self.font_combo.currentText()} • {self.size.value()} pt • "
            f"{self.angle.value()}° • {self.opacity.value()}% opacity"
        )

    def _pick_col(self) -> None:
        c = QColorDialog.getColor(_safe_qcolor(self.color_hex), self, "Stamp Color")
        if c.isValid():
            self.color_hex = c.name()
            _style_color_swatch_btn(self.btn_col, self.color_hex)


class OverlayTransformDialog(QDialog):
    """Edit position, size, rotation, and opacity for image/signature overlays."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        angle: int = 0,
        opacity_pct: int = 100,
        pos_x: float = 0.0,
        pos_y: float = 0.0,
        width_pt: float = 120.0,
        height_pt: float = 80.0,
    ):
        super().__init__(parent)
        self.setWindowTitle("Image / Signature Properties")
        form = QFormLayout(self)

        self.angle = QSpinBox()
        self.angle.setRange(-180, 180)
        self.angle.setValue(_norm_dialog_angle(angle))
        self.angle.setSuffix("°")

        self.opacity = QSpinBox()
        self.opacity.setRange(5, 100)
        self.opacity.setValue(_safe_dialog_int(opacity_pct, 100))
        self.opacity.setSuffix("%")

        self.pos_x = QSpinBox()
        self.pos_x.setRange(0, 5000)
        self.pos_x.setValue(_safe_dialog_int(pos_x, 0))
        self.pos_x.setSuffix(" pt")
        self.pos_y = QSpinBox()
        self.pos_y.setRange(0, 5000)
        self.pos_y.setValue(_safe_dialog_int(pos_y, 0))
        self.pos_y.setSuffix(" pt")
        pos_row = QHBoxLayout()
        pos_row.addWidget(QLabel("X:"))
        pos_row.addWidget(self.pos_x)
        pos_row.addWidget(QLabel("Y:"))
        pos_row.addWidget(self.pos_y)

        self.box_w = QSpinBox()
        self.box_w.setRange(20, 3000)
        self._orig_size = (max(20, _safe_dialog_int(width_pt, 120)), max(16, _safe_dialog_int(height_pt, 80)))
        self.box_w.setValue(self._orig_size[0])
        self.box_w.setSuffix(" pt")
        self.box_h = QSpinBox()
        self.box_h.setRange(16, 3000)
        self.box_h.setValue(self._orig_size[1])
        self.box_h.setSuffix(" pt")
        dim_row = QHBoxLayout()
        dim_row.addWidget(QLabel("W:"))
        dim_row.addWidget(self.box_w)
        dim_row.addWidget(QLabel("H:"))
        dim_row.addWidget(self.box_h)

        form.addRow("Rotation Angle:", self.angle)
        form.addRow("Opacity:", self.opacity)
        form.addRow("Center Position:", pos_row)
        form.addRow("Size:", dim_row)

        self.lbl_summary = QLabel()
        self.lbl_summary.setStyleSheet("font-size: 11px; color: #64748b;")
        form.addRow("Summary:", self.lbl_summary)
        self.angle.valueChanged.connect(self._update_summary)
        self.opacity.valueChanged.connect(self._update_summary)
        self.box_w.valueChanged.connect(self._update_summary)
        self.box_h.valueChanged.connect(self._update_summary)
        self._update_summary()

        btns = _make_ok_cancel_buttons(self.accept, self.reject)
        self.btn_reset = QPushButton("Reset Defaults")
        self.btn_reset.setToolTip("Restore default angle (0°), opacity (100%), and original size")
        self.btn_reset.clicked.connect(self._reset_defaults)
        btns.addButton(self.btn_reset, QDialogButtonBox.ResetRole)
        form.addRow(btns)

    def _reset_defaults(self) -> None:
        self.angle.setValue(0)
        self.opacity.setValue(100)
        self.box_w.setValue(self._orig_size[0])
        self.box_h.setValue(self._orig_size[1])
        self._update_summary()

    def _update_summary(self, *_args) -> None:
        self.lbl_summary.setText(
            f"{self.angle.value()}° • {self.opacity.value()}% opacity • "
            f"{self.box_w.value()}×{self.box_h.value()} pt"
        )


class BatesDialog(QDialog):
    def __init__(self, parent: QWidget | None = None, config: dict | None = None, total_pages: int = 1):
        super().__init__(parent)
        self.setWindowTitle("Headers, Footers & Bates Numbering")
        self.remove_requested: bool = False
        safe_total = 1 if isinstance(total_pages, bool) or not isinstance(total_pages, int) else max(1, total_pages)
        self._total_pages = safe_total
        cfg = normalize_bates_config(config) or {}
        self.color_hex: str = str(cfg.get("color_hex") or "#333333")
        form = QFormLayout(self)

        self.prefix = QLineEdit(str(cfg.get("prefix") or ""))
        self.prefix.setPlaceholderText("e.g. DOC- or CONF-")
        self.start = QSpinBox()
        self.start.setRange(1, 99999)
        self.start.setValue(int(cfg.get("start_number", 1)))

        self.fmt = QComboBox()
        self.fmt.setEditable(True)
        self.fmt.addItems(["Page {page} of {total}", "{page}", "Page {page}"])
        fmt_val = str(cfg.get("fmt") or "Page {page} of {total}")
        if self.fmt.findText(fmt_val) < 0:
            self.fmt.addItem(fmt_val)
        self.fmt.setCurrentText(fmt_val)

        self.pos = QComboBox()
        self.pos.addItems(["bottom-center", "bottom-right", "bottom-left", "top-center", "top-right", "top-left"])
        pos_idx = self.pos.findText(str(cfg.get("position") or "bottom-center"))
        if pos_idx >= 0:
            self.pos.setCurrentIndex(pos_idx)

        self.font_size = QSpinBox()
        self.font_size.setRange(7, 36)
        self.font_size.setValue(int(cfg.get("font_size", 10)))
        self.font_size.setSuffix(" pt")

        self.btn_col = QPushButton()
        _style_color_swatch_btn(self.btn_col, self.color_hex)
        self.btn_col.clicked.connect(self._pick_col)

        self.lbl_preview = QLabel()
        self.lbl_preview.setStyleSheet("font-size: 11px;")
        self.lbl_range_preview = QLabel()
        self.lbl_range_preview.setStyleSheet("font-size: 11px; color: #64748b;")
        self.lbl_summary = QLabel()
        self.lbl_summary.setStyleSheet("font-size: 11px; color: #64748b;")
        self.prefix.textChanged.connect(self._update_preview)
        self.start.valueChanged.connect(self._update_preview)
        self.fmt.currentTextChanged.connect(self._update_preview)
        self.pos.currentTextChanged.connect(self._update_summary)
        self.font_size.valueChanged.connect(self._update_summary)

        form.addRow("Prefix:", self.prefix)
        form.addRow("Start Number:", self.start)
        form.addRow("Format:", self.fmt)
        form.addRow("Position:", self.pos)
        form.addRow("Font Size:", self.font_size)
        form.addRow("Color:", self.btn_col)
        form.addRow("Preview:", self.lbl_preview)
        form.addRow("Range:", self.lbl_range_preview)
        form.addRow("Summary:", self.lbl_summary)
        self._update_preview()
        self._update_summary()

        btns = _make_ok_cancel_buttons(self.accept, self.reject, ok_text="Update Bates" if cfg else None)
        self.btn_reset = QPushButton("Reset Defaults")
        self.btn_reset.setToolTip("Restore default prefix, start number, format, position, font size, and color")
        self.btn_reset.clicked.connect(self._reset_defaults)
        btns.addButton(self.btn_reset, QDialogButtonBox.ResetRole)
        if cfg:
            self.btn_remove = QPushButton("Remove Bates")
            self.btn_remove.clicked.connect(self._on_remove_clicked)
            btns.addButton(self.btn_remove, QDialogButtonBox.DestructiveRole)
        else:
            self.btn_remove = None
        form.addRow(btns)

    def _reset_defaults(self) -> None:
        self.prefix.clear()
        self.start.setValue(1)
        self.fmt.setCurrentText("Page {page} of {total}")
        self.pos.setCurrentText("bottom-center")
        self.font_size.setValue(10)
        self.color_hex = "#333333"
        _style_color_swatch_btn(self.btn_col, self.color_hex)
        self._update_preview()
        self._update_summary()

    def _update_preview(self) -> None:
        start_num = self.start.value()
        last_num = start_num + self._total_pages - 1
        fmt_val = self.fmt.currentText().strip() or "Page {page} of {total}"
        first_lbl = format_bates_label(fmt_val, start_num, last_num, self.prefix.text())
        self.lbl_preview.setText(first_lbl)
        if self._total_pages > 1:
            last_lbl = format_bates_label(fmt_val, last_num, last_num, self.prefix.text())
            self.lbl_range_preview.setText(f"{first_lbl}  …  {last_lbl}")
        else:
            self.lbl_range_preview.setText(first_lbl)

    def _update_summary(self, *_args) -> None:
        self.lbl_summary.setText(
            f"{self.pos.currentText()} • {self.font_size.value()} pt • {_safe_qcolor(self.color_hex).name().upper()}"
        )

    def _pick_col(self) -> None:
        c = QColorDialog.getColor(_safe_qcolor(self.color_hex), self, "Bates Number Color")
        if c.isValid():
            self.color_hex = c.name()
            _style_color_swatch_btn(self.btn_col, self.color_hex)
            self._update_summary()

    def _on_remove_clicked(self) -> None:
        self.remove_requested = True
        self.accept()

    def get_config(self) -> dict:
        return {
            "prefix": self.prefix.text().strip(),
            "start_number": self.start.value(),
            "fmt": self.fmt.currentText().strip() or "Page {page} of {total}",
            "position": self.pos.currentText(),
            "font_size": self.font_size.value(),
            "color_hex": self.color_hex,
        }


class SplitDialog(QDialog):
    def __init__(self, total_pages: int, parent: QWidget | None = None, doc_name: str = "document"):
        super().__init__(parent)
        self.setWindowTitle("Split PDF Document")
        safe_total = 0 if isinstance(total_pages, bool) or not isinstance(total_pages, int) else max(0, total_pages)
        self.total_pages = safe_total
        self._doc_stem = _clean_pdf_stem(doc_name)
        form = QFormLayout(self)

        self.rb_ranges = QRadioButton("Split by custom page ranges:")
        self.rb_ranges.setChecked(True)
        self.ranges_input = QLineEdit()
        self.ranges_input.setPlaceholderText("e.g. 1-3, 5, 7-10")
        self.ranges_input.setClearButtonEnabled(True)

        self.rb_every_n = QRadioButton("Split every N pages:")
        self.every_n_spin = QSpinBox()
        self.every_n_spin.setRange(1, max(1, safe_total))
        self.every_n_spin.setValue(1)
        self.every_n_spin.setEnabled(False)

        self.rb_ranges.toggled.connect(self.ranges_input.setEnabled)
        self.rb_every_n.toggled.connect(self.every_n_spin.setEnabled)

        hint = QLabel(f"Document has {safe_total} page(s). Each part creates a separate PDF file.")
        hint.setWordWrap(True)
        self.lbl_range_status = QLabel()
        self.lbl_range_status.setWordWrap(True)

        self.ranges_input.textChanged.connect(self._update_range_feedback)
        self.rb_ranges.toggled.connect(self._update_range_feedback)
        self.rb_every_n.toggled.connect(self._update_range_feedback)
        self.every_n_spin.valueChanged.connect(self._update_range_feedback)

        form.addRow(self.rb_ranges, self.ranges_input)
        form.addRow(self.rb_every_n, self.every_n_spin)
        form.addRow(hint)
        form.addRow(self.lbl_range_status)
        self.lbl_output_preview = QLabel()
        self.lbl_output_preview.setStyleSheet("font-size: 11px; color: #64748b;")
        form.addRow(self.lbl_output_preview)

        btns = _make_ok_cancel_buttons(self._validate_and_accept, self.reject, "Split & Save")
        self.btn_reset = QPushButton("Reset")
        self.btn_reset.setToolTip("Reset to custom page ranges mode and clear inputs")
        self.btn_reset.clicked.connect(self._reset_inputs)
        btns.addButton(self.btn_reset, QDialogButtonBox.ResetRole)
        form.addRow(btns)
        self._update_range_feedback()

    def _reset_inputs(self) -> None:
        self.rb_ranges.setChecked(True)
        self.ranges_input.clear()
        self.every_n_spin.setValue(1)
        self.ranges_input.setFocus()
        self._update_range_feedback()

    def _update_range_feedback(self) -> None:
        if self.is_every_n_mode():
            n = self.every_n_value()
            files = math.ceil(self.total_pages / max(1, n)) if self.total_pages > 0 else 0
            self.lbl_range_status.setStyleSheet("font-size: 11px; color: #16a34a;")
            self.lbl_range_status.setText(f"Will create {files} PDF file(s) ({n} page(s) per part).")
            if self.total_pages > 0:
                end1 = min(self.total_pages, n)
                part_lbl = "page_1" if end1 == 1 else f"pages_1-{end1}"
                self.lbl_output_preview.setText(f"First output: {self._doc_stem}_{part_lbl}.pdf")
            else:
                self.lbl_output_preview.setText("")
            return
        txt = self.ranges_input.text().strip()
        if not txt:
            self.lbl_range_status.setStyleSheet("font-size: 11px;")
            self.lbl_range_status.setText(f"Enter comma-separated ranges (1-{max(1, self.total_pages)}).")
            self.lbl_output_preview.setText("")
            return
        try:
            parts = parse_page_ranges(txt, self.total_pages)
        except ValueError as err:
            self.lbl_range_status.setStyleSheet("font-size: 11px; color: #dc2626;")
            self.lbl_range_status.setText(str(err))
            self.lbl_output_preview.setText("")
            return
        self.lbl_range_status.setStyleSheet("font-size: 11px; color: #16a34a;")
        self.lbl_range_status.setText(f"Valid: will create {len(parts)} PDF file(s).")
        s0, e0 = parts[0]
        part_lbl = f"page_{s0}" if s0 == e0 else f"pages_{s0}-{e0}"
        self.lbl_output_preview.setText(f"First output: {self._doc_stem}_{part_lbl}.pdf")

    def is_every_n_mode(self) -> bool:
        return self.rb_every_n.isChecked()

    def every_n_value(self) -> int:
        return int(self.every_n_spin.value())

    def _validate_and_accept(self) -> None:
        if not self.is_every_n_mode():
            try:
                parse_page_ranges(self.ranges_input.text(), self.total_pages)
            except ValueError as err:
                QMessageBox.warning(self, "Invalid Page Range", str(err))
                return
        self.accept()


class MergeDialog(QDialog):
    def __init__(
        self,
        current_name: str | None = None,
        parent: QWidget | None = None,
        current_page_count: int | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Combine & Merge PDFs")
        self.resize(520, 380)
        self.file_paths: list[str] = []
        self._page_counts: list[int] = []
        self._current_page_count = current_page_count

        root = QVBoxLayout(self)
        if current_name:
            self.chk_include_current = QCheckBox(f"Include currently open document ({current_name}) first")
            self.chk_include_current.setChecked(True)
            self.chk_include_current.toggled.connect(self._update_summary)
            root.addWidget(self.chk_include_current)
        else:
            self.chk_include_current = None

        bar = QHBoxLayout()
        btn_add = QPushButton("+ Add PDF Files...")
        btn_add.clicked.connect(self._add_files)
        self.btn_up = QPushButton("▲ Move Up")
        self.btn_up.clicked.connect(lambda: self._move(-1))
        self.btn_down = QPushButton("▼ Move Down")
        self.btn_down.clicked.connect(lambda: self._move(1))
        self.btn_reverse = QPushButton("⇅ Reverse")
        self.btn_reverse.clicked.connect(self._reverse_items)
        self.btn_rm = QPushButton("✕ Remove")
        self.btn_rm.clicked.connect(self._remove_selected)
        self.btn_clear = QPushButton("Clear All")
        self.btn_clear.clicked.connect(self._clear_all)
        for b in (btn_add, self.btn_up, self.btn_down, self.btn_reverse, self.btn_rm, self.btn_clear):
            bar.addWidget(b)
        root.addLayout(bar)

        self.list_widget = QListWidget()
        self.list_widget.currentRowChanged.connect(self._sync_action_buttons)
        root.addWidget(self.list_widget)
        QShortcut(QKeySequence(Qt.Key_Delete), self.list_widget, activated=self._remove_selected, context=Qt.WidgetShortcut)
        QShortcut(QKeySequence(Qt.Key_Backspace), self.list_widget, activated=self._remove_selected, context=Qt.WidgetShortcut)

        self.lbl_summary = QLabel()
        self.lbl_summary.setStyleSheet("font-size: 11px;")
        root.addWidget(self.lbl_summary)
        self._update_summary()
        self._sync_action_buttons()

        root.addWidget(_make_ok_cancel_buttons(self._validate_and_accept, self.reject, "Merge PDFs"))

    @staticmethod
    def _inspect_pdf(path: str) -> tuple[bool, int, str]:
        """Verify that path is a readable, unencrypted PDF and return (ok, page_count, error)."""
        try:
            doc = pymupdf.open(path)
        except Exception as err:
            return False, 0, str(err)
        try:
            if not doc.is_pdf:
                return False, 0, "Not a valid PDF file"
            if doc.needs_pass:
                return False, 0, "Password-protected PDF (unlock before merging)"
            return True, len(doc), ""
        finally:
            doc.close()

    @staticmethod
    def _format_file_size(size_bytes: int) -> str:
        if size_bytes >= 1024 * 1024:
            return f"{size_bytes / (1024 * 1024):.1f} MB"
        if size_bytes >= 1024:
            return f"{size_bytes / 1024:.1f} KB"
        return f"{size_bytes} B"

    def add_file_paths(self, paths: list[str], show_warnings: bool = True) -> list[tuple[str, str]]:
        """Validate and append PDF files to the merge list, returning any (path, reason) skipped."""
        skipped: list[tuple[str, str]] = []
        sync_counts = len(self._page_counts) == len(self.file_paths)
        for p in paths:
            ok, n_pages, err = self._inspect_pdf(p)
            if not ok:
                skipped.append((p, err))
                continue
            self.file_paths.append(p)
            if sync_counts:
                self._page_counts.append(n_pages)
            page_lbl = f"{n_pages} page{'s' if n_pages != 1 else ''}"
            lbl = f"{os.path.basename(p)} ({page_lbl}) — {p}"
            item = QListWidgetItem(lbl)
            try:
                size_str = self._format_file_size(os.path.getsize(p))
                item.setToolTip(f"{p} ({page_lbl} • {size_str})")
            except OSError:
                item.setToolTip(f"{p} ({page_lbl})")
            self.list_widget.addItem(item)
        self._update_summary()
        self._sync_action_buttons()
        if skipped and show_warnings:
            details = "\n".join(f"• {os.path.basename(fp)}: {reason}" for fp, reason in skipped)
            QMessageBox.warning(self, "Combine PDFs", f"Skipped unreadable or encrypted file(s):\n{details}")
        return skipped

    def _add_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Select PDF Files to Merge", "", "PDF Files (*.pdf)")
        if paths:
            self.add_file_paths(paths)

    def _move(self, delta: int) -> None:
        row = self.list_widget.currentRow()
        target = row + delta
        if row < 0 or not (0 <= target < self.list_widget.count()):
            return
        sync_counts = len(self._page_counts) == len(self.file_paths)
        it = self.list_widget.takeItem(row)
        self.list_widget.insertItem(target, it)
        self.list_widget.setCurrentRow(target)
        path = self.file_paths.pop(row)
        self.file_paths.insert(target, path)
        if sync_counts:
            cnt = self._page_counts.pop(row)
            self._page_counts.insert(target, cnt)
        self._sync_action_buttons()

    def _remove_selected(self) -> None:
        row = self.list_widget.currentRow()
        if row < 0:
            return
        sync_counts = len(self._page_counts) == len(self.file_paths)
        self.list_widget.takeItem(row)
        self.file_paths.pop(row)
        if sync_counts:
            self._page_counts.pop(row)
        self._update_summary()
        self._sync_action_buttons()

    def _reverse_items(self) -> None:
        count = self.list_widget.count()
        if count < 2:
            return
        sync_counts = len(self._page_counts) == len(self.file_paths)
        cur_row = self.list_widget.currentRow()
        items = [self.list_widget.takeItem(0) for _ in range(count)]
        for it in reversed(items):
            self.list_widget.addItem(it)
        self.file_paths.reverse()
        if sync_counts:
            self._page_counts.reverse()
        if 0 <= cur_row < count:
            self.list_widget.setCurrentRow(count - 1 - cur_row)
        self._sync_action_buttons()

    def _clear_all(self) -> None:
        self.list_widget.clear()
        self.file_paths.clear()
        self._page_counts.clear()
        self._update_summary()
        self._sync_action_buttons()

    def _sync_action_buttons(self) -> None:
        row = self.list_widget.currentRow()
        count = self.list_widget.count()
        self.btn_up.setEnabled(row > 0)
        self.btn_down.setEnabled(0 <= row < count - 1)
        self.btn_reverse.setEnabled(count >= 2)
        self.btn_rm.setEnabled(0 <= row < count)
        self.btn_clear.setEnabled(count > 0)

    def _update_summary(self) -> None:
        inc_cur = bool(self.chk_include_current and self.chk_include_current.isChecked())
        docs = len(self.file_paths) + (1 if inc_cur else 0)
        total_bytes = 0
        for p in self.file_paths:
            try:
                total_bytes += os.path.getsize(p)
            except OSError:
                pass
        size_suffix = f" • {self._format_file_size(total_bytes)}" if total_bytes > 0 else ""
        if len(self._page_counts) == len(self.file_paths):
            extra_pages = sum(self._page_counts)
            cur_pages = (self._current_page_count or 0) if inc_cur else 0
            total_pages = extra_pages + cur_pages
            if docs == 0:
                self.lbl_summary.setText("Add one or more PDF files to combine.")
            elif inc_cur and self._current_page_count is None:
                self.lbl_summary.setText(
                    f"Ready to merge current document + {len(self.file_paths)} file(s) ({extra_pages} added page(s)){size_suffix}."
                )
            else:
                self.lbl_summary.setText(
                    f"Ready to merge {docs} document(s) ({total_pages} total page(s)){size_suffix}."
                )
        else:
            self.lbl_summary.setText(f"Ready to merge {docs} document(s){size_suffix}.")

    def _validate_and_accept(self) -> None:
        has_current = bool(self.chk_include_current and self.chk_include_current.isChecked())
        if not has_current and not self.file_paths:
            QMessageBox.warning(self, "Combine PDFs", "Please include or add at least one PDF document to merge.")
            return
        self.accept()


class ProtectDialog(QDialog):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Encrypt PDF (AES-256)")
        form = QFormLayout(self)

        self.pw1 = QLineEdit()
        self.pw1.setEchoMode(QLineEdit.Password)
        self.pw2 = QLineEdit()
        self.pw2.setEchoMode(QLineEdit.Password)
        self.chk_show_pw = QCheckBox("Show passwords")
        self.chk_show_pw.toggled.connect(self._toggle_password_visibility)
        self.lbl_match_status = QLabel()
        self.lbl_match_status.setStyleSheet("font-size: 11px;")
        self.lbl_strength = QLabel()
        self.lbl_strength.setStyleSheet("font-size: 11px;")
        self.pw1.textChanged.connect(self._update_match_status)
        self.pw2.textChanged.connect(self._update_match_status)
        self.allow_print = QCheckBox("Allow high-resolution printing")
        self.allow_print.setChecked(True)
        self.allow_copy = QCheckBox("Allow copying text and graphics")
        self.allow_copy.setChecked(True)

        form.addRow("Password:", self.pw1)
        form.addRow("Confirm Password:", self.pw2)
        form.addRow(self.chk_show_pw)
        form.addRow(self.lbl_strength)
        form.addRow(self.lbl_match_status)
        form.addRow(self.allow_print)
        form.addRow(self.allow_copy)
        self._update_match_status()

        form.addRow(_make_ok_cancel_buttons(self._validate, self.reject, "Encrypt & Save"))

    def _toggle_password_visibility(self, visible: bool) -> None:
        mode = QLineEdit.Normal if visible else QLineEdit.Password
        self.pw1.setEchoMode(mode)
        self.pw2.setEchoMode(mode)

    @staticmethod
    def _password_strength(pw: str) -> tuple[str, str]:
        if not pw or not pw.strip():
            return ("", "")
        score = 0
        if len(pw) >= 8:
            score += 1
        if len(pw) >= 12:
            score += 1
        if any(ch.islower() for ch in pw) and any(ch.isupper() for ch in pw):
            score += 1
        if any(ch.isdigit() for ch in pw):
            score += 1
        if any(not ch.isalnum() for ch in pw):
            score += 1
        if score >= 4:
            return ("Strong", "#16a34a")
        if score >= 2:
            return ("Fair", "#d97706")
        return ("Weak", "#dc2626")

    def _update_match_status(self) -> None:
        p1, p2 = self.pw1.text(), self.pw2.text()
        strength_lbl, strength_col = self._password_strength(p1)
        if strength_lbl:
            self.lbl_strength.setStyleSheet(f"font-size: 11px; color: {strength_col};")
            self.lbl_strength.setText(f"Strength: {strength_lbl}")
        else:
            self.lbl_strength.setStyleSheet("font-size: 11px;")
            self.lbl_strength.setText("")
        if not p1:
            self.lbl_match_status.setStyleSheet("font-size: 11px;")
            self.lbl_match_status.setText("Enter a password to protect this PDF.")
        elif not p1.strip():
            self.lbl_match_status.setStyleSheet("font-size: 11px; color: #dc2626;")
            self.lbl_match_status.setText("Password cannot be blank spaces.")
        elif not p2:
            self.lbl_match_status.setStyleSheet("font-size: 11px;")
            self.lbl_match_status.setText("Confirm your password.")
        elif p1 != p2:
            self.lbl_match_status.setStyleSheet("font-size: 11px; color: #dc2626;")
            self.lbl_match_status.setText("Passwords do not match.")
        else:
            self.lbl_match_status.setStyleSheet("font-size: 11px; color: #16a34a;")
            self.lbl_match_status.setText("Passwords match.")

    def _validate(self) -> None:
        if not self.pw1.text().strip():
            QMessageBox.warning(self, "Encrypt PDF", "Please enter a password.")
            return
        if self.pw1.text() != self.pw2.text():
            QMessageBox.warning(self, "Encrypt PDF", "Passwords do not match.")
            return
        self.accept()


class MetadataDialog(QDialog):
    def __init__(self, meta: dict | None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Document Properties")
        self.resize(420, 310)
        safe_meta = meta if isinstance(meta, dict) else {}
        form = QFormLayout(self)

        self.title = QLineEdit(str(safe_meta.get("title") or ""))
        self.author = QLineEdit(str(safe_meta.get("author") or ""))
        self.subject = QLineEdit(str(safe_meta.get("subject") or ""))
        self.keywords = QLineEdit(str(safe_meta.get("keywords") or ""))
        self._orig_values = (
            self.title.text(),
            self.author.text(),
            self.subject.text(),
            self.keywords.text(),
        )
        pages = QLabel(str(safe_meta.get("pageCount") or 0))
        self.lbl_creator = QLabel(str(safe_meta.get("creator") or "").strip() or "—")
        self.lbl_producer = QLabel(str(safe_meta.get("producer") or "").strip() or "—")
        for lbl in (self.lbl_creator, self.lbl_producer):
            lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            lbl.setWordWrap(True)

        self.lbl_changes = QLabel()
        self.lbl_changes.setStyleSheet("font-size: 11px; color: #64748b;")
        for edit in (self.title, self.author, self.subject, self.keywords):
            edit.textChanged.connect(self._update_changes_status)

        form.addRow("Title:", self.title)
        form.addRow("Author:", self.author)
        form.addRow("Subject:", self.subject)
        form.addRow("Keywords:", self.keywords)
        form.addRow("Page Count:", pages)
        form.addRow("Creator:", self.lbl_creator)
        form.addRow("Producer:", self.lbl_producer)
        form.addRow(self.lbl_changes)

        btns = _make_ok_cancel_buttons(self.accept, self.reject)
        self.btn_reset = QPushButton("Reset Changes")
        self.btn_reset.setToolTip("Restore metadata fields to their originally opened values")
        self.btn_reset.clicked.connect(self._reset_fields)
        btns.addButton(self.btn_reset, QDialogButtonBox.ResetRole)
        self.btn_clear = QPushButton("Clear All Fields")
        self.btn_clear.setToolTip("Clear Title, Author, Subject, and Keywords")
        self.btn_clear.clicked.connect(self._clear_fields)
        btns.addButton(self.btn_clear, QDialogButtonBox.ResetRole)
        form.addRow(btns)
        self._update_changes_status()

    def _update_changes_status(self) -> None:
        cur = (
            self.title.text(),
            self.author.text(),
            self.subject.text(),
            self.keywords.text(),
        )
        changed = sum(1 for a, b in zip(self._orig_values, cur) if a != b)
        self.btn_reset.setEnabled(changed > 0)
        if changed == 0:
            self.lbl_changes.setStyleSheet("font-size: 11px; color: #64748b;")
            self.lbl_changes.setText("No changes")
        else:
            fld = "field" if changed == 1 else "fields"
            self.lbl_changes.setStyleSheet("font-size: 11px; color: #d97706;")
            self.lbl_changes.setText(f"{changed} {fld} modified")

    def _reset_fields(self) -> None:
        title, author, subject, keywords = self._orig_values
        self.title.setText(title)
        self.author.setText(author)
        self.subject.setText(subject)
        self.keywords.setText(keywords)

    def _clear_fields(self) -> None:
        self.title.clear()
        self.author.clear()
        self.subject.clear()
        self.keywords.clear()


class _RichFormatToolbar(QWidget):
    """Shared rich-text formatting toolbar bound to a QTextEdit."""

    def __init__(
        self,
        editor: QTextEdit,
        parent: QWidget | None = None,
        *,
        default_size: int = 12,
        show_strike: bool = False,
        show_list: bool = False,
    ):
        super().__init__(parent)
        self.editor = editor
        self._default_size = default_size
        self._syncing = False
        bar = QHBoxLayout(self)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(4)

        self.font_combo = QComboBox()
        self.font_combo.addItems(available_ui_fonts())
        self.font_combo.setMaxVisibleItems(16)
        self.font_combo.setFocusPolicy(Qt.NoFocus)
        self.font_combo.currentTextChanged.connect(self._set_font_family)

        self.btn_bold = QPushButton("B")
        self.btn_bold.setCheckable(True)
        self.btn_bold.setStyleSheet("font-weight:bold;")
        self.btn_bold.setToolTip("Bold")
        self.btn_bold.clicked.connect(self._toggle_bold)

        self.btn_italic = QPushButton("I")
        self.btn_italic.setCheckable(True)
        self.btn_italic.setStyleSheet("font-style:italic;")
        self.btn_italic.setToolTip("Italic")
        self.btn_italic.clicked.connect(self._toggle_italic)

        self.btn_under = QPushButton("U")
        self.btn_under.setCheckable(True)
        self.btn_under.setStyleSheet("text-decoration:underline;")
        self.btn_under.setToolTip("Underline")
        self.btn_under.clicked.connect(self._toggle_under)

        self.btn_strike = QPushButton("S")
        self.btn_strike.setCheckable(True)
        self.btn_strike.setStyleSheet("text-decoration:line-through;")
        self.btn_strike.setToolTip("Strikethrough")
        self.btn_strike.clicked.connect(self._toggle_strike)

        self.size_spin = QSpinBox()
        self.size_spin.setRange(8, 72)
        self.size_spin.setValue(default_size)
        self.size_spin.setToolTip("Font Size (pt)")
        self.size_spin.valueChanged.connect(self._set_size)

        self.btn_col = QPushButton("Text Color")
        self.btn_col.setToolTip("Text Color")
        self.btn_col.clicked.connect(self._pick_color)

        self.btn_clear = QPushButton("Tₓ")
        self.btn_clear.setToolTip("Clear Formatting")
        self.btn_clear.clicked.connect(self._clear_formatting)

        self.btn_align_l = QPushButton("L")
        self.btn_align_l.setCheckable(True)
        self.btn_align_l.setToolTip("Align Left")
        self.btn_align_l.clicked.connect(lambda: self.editor.setAlignment(Qt.AlignLeft))
        self.btn_align_c = QPushButton("C")
        self.btn_align_c.setCheckable(True)
        self.btn_align_c.setToolTip("Align Center")
        self.btn_align_c.clicked.connect(lambda: self.editor.setAlignment(Qt.AlignHCenter))
        self.btn_align_r = QPushButton("R")
        self.btn_align_r.setCheckable(True)
        self.btn_align_r.setToolTip("Align Right")
        self.btn_align_r.clicked.connect(lambda: self.editor.setAlignment(Qt.AlignRight))
        self.btn_align_j = QPushButton("J")
        self.btn_align_j.setCheckable(True)
        self.btn_align_j.setToolTip("Justify")
        self.btn_align_j.clicked.connect(lambda: self.editor.setAlignment(Qt.AlignJustify))

        self.btn_list = QPushButton("• List")
        self.btn_list.setCheckable(True)
        self.btn_list.setToolTip("Toggle Bullet List")
        self.btn_list.clicked.connect(lambda chk: self._toggle_list_style(QTextListFormat.ListDisc, chk))

        self.btn_olist = QPushButton("1. List")
        self.btn_olist.setCheckable(True)
        self.btn_olist.setToolTip("Toggle Numbered List")
        self.btn_olist.clicked.connect(lambda chk: self._toggle_list_style(QTextListFormat.ListDecimal, chk))

        widgets: list[QWidget] = [
            self.font_combo,
            self.btn_bold,
            self.btn_italic,
            self.btn_under,
        ]
        if show_strike:
            widgets.append(self.btn_strike)
        else:
            self.btn_strike.hide()
        widgets.extend(
            [
                self.size_spin,
                self.btn_col,
                self.btn_clear,
                self.btn_align_l,
                self.btn_align_c,
                self.btn_align_r,
                self.btn_align_j,
            ]
        )
        if show_list:
            widgets.extend([self.btn_list, self.btn_olist])
        else:
            self.btn_list.hide()
            self.btn_olist.hide()

        for w in widgets:
            bar.addWidget(w)
        bar.addStretch()

        self.editor.currentCharFormatChanged.connect(self.sync_from_editor)
        self.editor.cursorPositionChanged.connect(self.sync_from_editor)
        self.sync_from_editor()

    def _set_font_family(self, family: str) -> None:
        if not self._syncing and family:
            self.editor.setFontFamily(family)

    def _toggle_bold(self, checked: bool) -> None:
        if not self._syncing:
            self.editor.setFontWeight(QFont.Bold if checked else QFont.Normal)

    def _toggle_italic(self, checked: bool) -> None:
        if not self._syncing:
            self.editor.setFontItalic(checked)

    def _toggle_under(self, checked: bool) -> None:
        if not self._syncing:
            self.editor.setFontUnderline(checked)

    def _toggle_strike(self, checked: bool) -> None:
        if not self._syncing:
            fmt = self.editor.currentCharFormat()
            fmt.setFontStrikeOut(checked)
            self.editor.mergeCurrentCharFormat(fmt)

    def _set_size(self, sz: int) -> None:
        if not self._syncing:
            self.editor.setFontPointSize(float(sz))

    def _pick_color(self) -> None:
        initial = self.editor.textColor()
        if not initial.isValid():
            initial = QColor("#000000")
        c = QColorDialog.getColor(initial, self, "Text Color")
        if c.isValid():
            self.editor.setTextColor(c)

    def _clear_formatting(self) -> None:
        cur = self.editor.textCursor()
        if not cur.hasSelection():
            cur.select(QTextCursor.BlockUnderCursor)
        fmt = QTextCharFormat()
        fmt.setFontPointSize(float(self._default_size))
        fmt.setFontWeight(QFont.Normal)
        fmt.setFontItalic(False)
        fmt.setFontUnderline(False)
        fmt.setFontStrikeOut(False)
        fmt.setForeground(self.editor.palette().text())
        cur.mergeCharFormat(fmt)
        self.sync_from_editor()

    def _toggle_list_style(self, style: QTextListFormat.Style, checked: bool) -> None:
        if self._syncing:
            return
        cur = self.editor.textCursor()
        if checked:
            cur.createList(style)
        elif cur.currentList() is not None:
            cur.currentList().remove(cur.block())
            bf = cur.blockFormat()
            bf.setObjectIndex(-1)
            bf.setIndent(0)
            cur.setBlockFormat(bf)
        self.sync_from_editor()

    def sync_from_editor(self, *_args) -> None:
        self._syncing = True
        try:
            fmt = self.editor.currentCharFormat()
            fams = fmt.fontFamilies()
            fam = fams[0] if fams else fmt.font().family()
            idx = self.font_combo.findText(fam, Qt.MatchFixedString)
            if idx >= 0:
                self.font_combo.setCurrentIndex(idx)
            pt = fmt.fontPointSize()
            if pt >= 8:
                self.size_spin.setValue(int(round(pt)))
            self.btn_bold.setChecked(fmt.fontWeight() >= QFont.Bold)
            self.btn_italic.setChecked(fmt.fontItalic())
            self.btn_under.setChecked(fmt.fontUnderline())
            self.btn_strike.setChecked(fmt.fontStrikeOut())
            cur_list = self.editor.textCursor().currentList()
            cur_style = cur_list.format().style() if cur_list is not None else None
            self.btn_list.setChecked(cur_style == QTextListFormat.ListDisc)
            self.btn_olist.setChecked(cur_style == QTextListFormat.ListDecimal)
            al = self.editor.alignment()
            self.btn_align_c.setChecked(bool(al & Qt.AlignHCenter))
            self.btn_align_r.setChecked(bool(al & Qt.AlignRight))
            self.btn_align_j.setChecked(bool(al & Qt.AlignJustify))
            self.btn_align_l.setChecked(not (al & (Qt.AlignHCenter | Qt.AlignRight | Qt.AlignJustify)))
        finally:
            self._syncing = False


def _format_text_stats(plain: str) -> str:
    words = len(plain.split())
    chars = len(plain)
    w_lbl = "word" if words == 1 else "words"
    c_lbl = "character" if chars == 1 else "characters"
    return f"{words} {w_lbl} • {chars} {c_lbl}"


class StickyNoteDialog(QDialog):
    """Theme-aware rich-text Sticky Note editor with color, author, and lock controls."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        editing: bool = False,
        text: str = "",
        html: str = "",
        author: str = "Personal PDF Suite",
        color_hex: str = "#facc15",
        locked: bool = False,
        status: str = "None",
        replies: list[dict[str, str]] | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Edit Sticky Note" if editing else "Add Sticky Note")
        self.resize(540, 360)
        safe_color = color_hex if isinstance(color_hex, str) and color_hex.strip() else "#facc15"
        safe_author = author if isinstance(author, str) and author.strip() else "Personal PDF Suite"
        safe_text = text if isinstance(text, str) else ""
        safe_html = html if isinstance(html, str) else ""
        self.color_hex = safe_color

        root = QVBoxLayout(self)

        meta_row = QHBoxLayout()
        meta_row.addWidget(QLabel("Author:"))
        self.author_input = QLineEdit(safe_author)
        meta_row.addWidget(self.author_input, stretch=1)
        meta_row.addWidget(QLabel("Note Color:"))
        self.btn_note_color = QPushButton()
        _style_color_swatch_btn(self.btn_note_color, self.color_hex)
        self.btn_note_color.clicked.connect(self._pick_note_color)
        meta_row.addWidget(self.btn_note_color)
        self.chk_locked = QCheckBox("Lock position and content")
        self.chk_locked.setChecked(bool(locked))
        self.chk_locked.toggled.connect(self._sync_lock_state)
        meta_row.addWidget(self.chk_locked)
        meta_row.addWidget(QLabel("Status:"))
        self.status_combo = QComboBox()
        self.status_combo.addItems(["None", "Accepted", "Rejected", "Cancelled", "Completed"])
        st_idx = self.status_combo.findText(str(status or "None"))
        self.status_combo.setCurrentIndex(max(0, st_idx))
        meta_row.addWidget(self.status_combo)
        root.addLayout(meta_row)

        self.editor = QTextEdit()
        self.editor.setPlaceholderText("Type your sticky note here...")
        if safe_html:
            self.editor.setHtml(safe_html)
        elif safe_text:
            self.editor.setPlainText(safe_text)
        self.fmt_bar = _RichFormatToolbar(
            self.editor, self, default_size=11, show_strike=True, show_list=True
        )
        root.addWidget(self.fmt_bar)
        root.addWidget(self.editor, stretch=1)

        self.replies: list[dict[str, str]] = [dict(r) for r in (replies or []) if isinstance(r, dict)]
        reply_group = QGroupBox("Replies")
        rv = QVBoxLayout(reply_group)
        rv.setContentsMargins(6, 6, 6, 6)
        self.reply_list = QListWidget()
        self.reply_list.setMaximumHeight(92)
        rv.addWidget(self.reply_list)
        r_row = QHBoxLayout()
        self.reply_input = QLineEdit()
        self.reply_input.setPlaceholderText("Add a reply to this thread...")
        self.reply_input.returnPressed.connect(self._add_reply)
        self.btn_add_reply = QPushButton("Reply")
        self.btn_add_reply.clicked.connect(self._add_reply)
        r_row.addWidget(self.reply_input, stretch=1)
        r_row.addWidget(self.btn_add_reply)
        rv.addLayout(r_row)
        root.addWidget(reply_group)
        self._refresh_replies()

        bottom = QHBoxLayout()
        self.lbl_stats = QLabel()
        self.lbl_stats.setStyleSheet("font-size: 11px;")
        bottom.addWidget(self.lbl_stats)
        bottom.addStretch()
        bottom.addWidget(
            _make_ok_cancel_buttons(
                self._validate_and_accept,
                self.reject,
                "Save Note" if editing else "Add Note",
            )
        )
        root.addLayout(bottom)
        self.editor.textChanged.connect(lambda: self.lbl_stats.setText(_format_text_stats(self.editor.toPlainText())))
        self.lbl_stats.setText(_format_text_stats(self.editor.toPlainText()))
        QShortcut(QKeySequence("Ctrl+Return"), self, activated=self._validate_and_accept)
        QShortcut(QKeySequence("Ctrl+Enter"), self, activated=self._validate_and_accept)
        self._sync_lock_state(bool(locked))
        self.editor.setFocus()

    def _pick_note_color(self) -> None:
        c = QColorDialog.getColor(_safe_qcolor(self.color_hex), self, "Sticky Note Color")
        if c.isValid():
            self.color_hex = c.name()
            _style_color_swatch_btn(self.btn_note_color, self.color_hex)

    def _refresh_replies(self) -> None:
        self.reply_list.clear()
        for rep in self.replies:
            au = str(rep.get("author") or "Reviewer")
            ts = str(rep.get("timestamp") or "")
            tx = str(rep.get("text") or "")
            prefix = f"{au} ({ts}): " if ts else f"{au}: "
            self.reply_list.addItem(f"{prefix}{tx}")

    def _add_reply(self) -> None:
        txt = self.reply_input.text().strip()
        if not txt:
            return
        from datetime import datetime, timezone

        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
        self.replies.append(
            {
                "author": self.author_input.text().strip() or "Personal PDF Suite",
                "text": txt,
                "timestamp": ts,
            }
        )
        self.reply_input.clear()
        self._refresh_replies()

    def _sync_lock_state(self, locked: bool) -> None:
        self.editor.setReadOnly(locked)
        self.fmt_bar.setEnabled(not locked)
        self.author_input.setEnabled(not locked)
        self.btn_note_color.setEnabled(not locked)

    def _validate_and_accept(self) -> None:
        if not self.note_plain_text():
            QMessageBox.warning(self, "Sticky Note", "Please enter note text.")
            return
        self.accept()

    def note_plain_text(self) -> str:
        return self.editor.toPlainText().strip()

    def note_html(self) -> str:
        return self.editor.toHtml()

    def note_status(self) -> str:
        return self.status_combo.currentText()


class WordFlowDialog(QDialog):
    """Continuous MS-Word-like rich document editor producing multi-page vector PDF via MuPDF Story."""

    def __init__(
        self,
        initial_html: str,
        parent: QWidget | None = None,
        image_resources: dict[str, bytes] | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Word-Flow Document Editor (Continuous Multi-Page Reflow)")
        self.resize(860, 680)
        root = QVBoxLayout(self)

        self.editor = QTextEdit()
        self.editor.setFont(QFont("Calibri", 12))
        self.editor.setStyleSheet(
            "background-color: #ffffff; color: #0f172a; border: 1px solid #cbd5e1; border-radius: 6px; padding: 6px;"
        )
        if image_resources:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QTextDocument

            qdoc = self.editor.document()
            for img_name, raw_bytes in image_resources.items():
                qimg = QImage.fromData(raw_bytes)
                if not qimg.isNull():
                    qdoc.addResource(QTextDocument.ImageResource, QUrl(img_name), qimg)
        self.editor.setHtml(initial_html)
        self._baseline_qt_html = self.editor.toHtml()

        self.fmt_bar = _RichFormatToolbar(
            self.editor, self, default_size=12, show_strike=True, show_list=True
        )
        self.font_combo = self.fmt_bar.font_combo
        self.btn_bold = self.fmt_bar.btn_bold
        self.btn_italic = self.fmt_bar.btn_italic
        self.btn_under = self.fmt_bar.btn_under
        self.btn_strike = self.fmt_bar.btn_strike
        self.btn_list = self.fmt_bar.btn_list
        self.btn_olist = self.fmt_bar.btn_olist
        self.size_spin = self.fmt_bar.size_spin
        self.btn_col = self.fmt_bar.btn_col
        self.btn_align_l = self.fmt_bar.btn_align_l
        self.btn_align_c = self.fmt_bar.btn_align_c
        self.btn_align_r = self.fmt_bar.btn_align_r
        self.btn_align_j = self.fmt_bar.btn_align_j

        root.addWidget(self.fmt_bar)
        root.addWidget(self.editor, stretch=1)
        bottom = QHBoxLayout()
        self.lbl_stats = QLabel()
        self.lbl_stats.setStyleSheet("font-size: 11px;")
        bottom.addWidget(self.lbl_stats)
        bottom.addStretch()
        bottom.addWidget(_make_ok_cancel_buttons(self.accept, self.reject, "Apply to Document (Vector PDF)"))
        root.addLayout(bottom)
        self.editor.textChanged.connect(self._update_stats)
        self._update_stats()
        QShortcut(QKeySequence("Ctrl+Return"), self, activated=self.accept)
        QShortcut(QKeySequence("Ctrl+Enter"), self, activated=self.accept)

    def _update_stats(self) -> None:
        self.lbl_stats.setText(_format_text_stats(self.editor.toPlainText()))

    def get_baseline_html(self) -> str:
        return self._baseline_qt_html

    def get_html(self) -> str:
        return self.editor.toHtml()


class PdfPrintDialog(QDialog):
    """Native Qt Print Preview & Print Dialog bypassing Windows 11 legacy PrintDlgEx limitations."""

    PDF_FILE_OPTION = "Save as PDF File..."

    def __init__(
        self,
        pdf_bytes: bytes,
        current_page_zero: int = 0,
        doc_name: str = "document.pdf",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Print Document")
        self.resize(920, 640)
        self._raw_pdf_bytes = pdf_bytes
        self._doc: pymupdf.Document | None = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        self._total_pages = len(self._doc)
        self._current_page_zero = max(0, min(current_page_zero, max(0, self._total_pages - 1)))
        self._doc_name = doc_name
        self.used_system_dialog = False

        if sys.platform == "win32":
            try:
                import ctypes

                ctypes.windll.ole32.OleInitialize(None)
            except Exception:
                pass

        self.printer = QPrinter(QPrinter.HighResolution)
        default_name = QPrinterInfo.defaultPrinterName()
        if default_name:
            self.printer.setPrinterName(default_name)

        root = QHBoxLayout(self)

        # Left: Live Print Preview
        prev_col = QVBoxLayout()
        pbar = QHBoxLayout()
        self.btn_prev_p = QPushButton("◀ Prev")
        self.btn_next_p = QPushButton("Next ▶")
        self.lbl_prev_page = QLabel("Preview")
        self.btn_z_out = QPushButton("−")
        self.btn_z_fit = QPushButton("Fit")
        self.btn_z_in = QPushButton("+")
        for b in (self.btn_prev_p, self.btn_next_p, self.btn_z_out, self.btn_z_fit, self.btn_z_in):
            b.setObjectName("PillBtn")
        pbar.addWidget(self.btn_prev_p)
        pbar.addWidget(self.btn_next_p)
        pbar.addWidget(self.lbl_prev_page)
        pbar.addStretch()
        pbar.addWidget(self.btn_z_out)
        pbar.addWidget(self.btn_z_fit)
        pbar.addWidget(self.btn_z_in)
        prev_col.addLayout(pbar)

        self.preview = QPrintPreviewWidget(self.printer, self)
        self.preview.paintRequested.connect(self._on_preview_paint)
        self.preview.previewChanged.connect(self._update_preview_label)
        prev_col.addWidget(self.preview, stretch=1)
        root.addLayout(prev_col, stretch=1)

        self.btn_prev_p.clicked.connect(lambda: self._step_preview_page(-1))
        self.btn_next_p.clicked.connect(lambda: self._step_preview_page(1))
        self.btn_z_out.clicked.connect(lambda: self.preview.zoomOut(1.2))
        self.btn_z_in.clicked.connect(lambda: self.preview.zoomIn(1.2))
        self.btn_z_fit.clicked.connect(self.preview.fitInView)

        # Right: Print Settings
        ctrl_wrap = QWidget()
        ctrl_wrap.setFixedWidth(290)
        cv = QVBoxLayout(ctrl_wrap)

        grp_printer = QGroupBox("Printer")
        fp = QFormLayout(grp_printer)
        self.printer_combo = QComboBox()
        names = [p.printerName() for p in QPrinterInfo.availablePrinters() if p.printerName()]
        for n in names:
            self.printer_combo.addItem(n)
        self.printer_combo.addItem(self.PDF_FILE_OPTION)
        if default_name and default_name in names:
            self.printer_combo.setCurrentText(default_name)
        fp.addRow("Destination:", self.printer_combo)
        self.copies_spin = QSpinBox()
        self.copies_spin.setRange(1, 99)
        self.copies_spin.setValue(1)
        fp.addRow("Copies:", self.copies_spin)
        cv.addWidget(grp_printer)

        grp_pages = QGroupBox("Pages")
        vp = QVBoxLayout(grp_pages)
        self.rb_all = QRadioButton(f"All Pages (1–{self._total_pages})")
        self.rb_current = QRadioButton(f"Current Page ({self._current_page_zero + 1})")
        self.rb_custom = QRadioButton("Custom Range:")
        self.rb_all.setChecked(True)
        self.range_input = QLineEdit(f"1-{self._total_pages}" if self._total_pages > 1 else "1")
        self.range_input.setPlaceholderText("e.g. 1-3, 5")
        self.range_input.setEnabled(False)
        self.rb_custom.toggled.connect(self.range_input.setEnabled)
        for rb in (self.rb_all, self.rb_current, self.rb_custom):
            rb.toggled.connect(self._refresh_preview)
            vp.addWidget(rb)
        self.range_input.textChanged.connect(self._refresh_preview)
        vp.addWidget(self.range_input)
        self.lbl_range_status = QLabel()
        self.lbl_range_status.setWordWrap(True)
        vp.addWidget(self.lbl_range_status)
        cv.addWidget(grp_pages)

        grp_layout = QGroupBox("Layout")
        fl = QFormLayout(grp_layout)
        self.orient_combo = QComboBox()
        self.orient_combo.addItems(["Auto (Match Page)", "Portrait", "Landscape"])
        self.orient_combo.currentIndexChanged.connect(self._refresh_preview)
        self.impose_combo = QComboBox()
        self.impose_combo.addItem("None (1-up)", "none")
        self.impose_combo.addItem("2-up (Side-by-Side)", "2up")
        self.impose_combo.addItem("4-up (2×2 Grid)", "4up")
        self.impose_combo.addItem("Booklet (Folded)", "booklet")
        self.impose_combo.currentIndexChanged.connect(self._on_imposition_changed)
        self.fit_check = QCheckBox("Fit to printable page")
        self.fit_check.setChecked(True)
        self.fit_check.toggled.connect(self._refresh_preview)
        fl.addRow("Orientation:", self.orient_combo)
        fl.addRow("Imposition:", self.impose_combo)
        fl.addRow(self.fit_check)
        cv.addWidget(grp_layout)

        cv.addStretch()

        self.btn_print = QPushButton("Print")
        self.btn_print.setObjectName("PrimaryBtn")
        self.btn_print.setMinimumHeight(34)
        self.btn_print.clicked.connect(self._on_print_clicked)
        self.btn_sys = QPushButton("System Print Dialog...")
        self.btn_sys.setObjectName("PillBtn")
        self.btn_sys.clicked.connect(self._on_system_dialog)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.clicked.connect(self.reject)
        cv.addWidget(self.btn_print)
        cv.addWidget(self.btn_sys)
        cv.addWidget(self.btn_cancel)
        root.addWidget(ctrl_wrap)

        self._update_range_status()
        self._update_preview_label()

    def _step_preview_page(self, delta: int) -> None:
        cnt = max(1, self.preview.pageCount())
        nxt = max(1, min(cnt, self.preview.currentPage() + delta))
        self.preview.setCurrentPage(nxt)
        self._update_preview_label()

    def _update_preview_label(self) -> None:
        cnt = max(1, self.preview.pageCount())
        cur = max(1, min(cnt, self.preview.currentPage()))
        self.lbl_prev_page.setText(f"Page {cur} / {cnt}")
        self.btn_prev_p.setEnabled(cur > 1)
        self.btn_next_p.setEnabled(cur < cnt)

    def _update_range_status(self) -> None:
        if self._total_pages <= 0:
            self.lbl_range_status.setStyleSheet("font-size: 11px;")
            self.lbl_range_status.setText("")
            return
        if self.rb_current.isChecked():
            self.lbl_range_status.setStyleSheet("font-size: 11px;")
            self.lbl_range_status.setText(
                f"Selected page {self._current_page_zero + 1} of {self._total_pages}."
            )
            return
        if self.rb_custom.isChecked():
            txt = self.range_input.text().strip()
            if not txt:
                self.lbl_range_status.setStyleSheet("font-size: 11px;")
                self.lbl_range_status.setText(f"Enter page numbers/ranges (1-{self._total_pages}).")
                return
            try:
                raw_ranges = parse_page_ranges(txt, self._total_pages)
                raw_count = sum(e - s + 1 for s, e in raw_ranges)
                indices = self._resolve_custom_indices()
            except ValueError as err:
                self.lbl_range_status.setStyleSheet("font-size: 11px; color: #dc2626;")
                self.lbl_range_status.setText(str(err))
                return
            dups = raw_count - len(indices)
            self.lbl_range_status.setStyleSheet("font-size: 11px; color: #16a34a;")
            if dups > 0:
                self.lbl_range_status.setText(f"Selected {len(indices)} page(s) ({dups} duplicate(s) ignored).")
            else:
                self.lbl_range_status.setText(f"Selected {len(indices)} page(s).")
            return
        self.lbl_range_status.setStyleSheet("font-size: 11px;")
        self.lbl_range_status.setText(f"All {self._total_pages} page(s) selected.")

    def imposition_mode(self) -> str:
        return str(self.impose_combo.currentData() or "none")

    def _on_imposition_changed(self, _idx: int) -> None:
        from app.core.document_ops import impose_pages

        mode = self.imposition_mode()
        pdf_src = impose_pages(self._raw_pdf_bytes, mode=mode)
        self.close_doc()
        self._doc = pymupdf.open(stream=pdf_src, filetype="pdf")
        self._total_pages = len(self._doc)
        self._current_page_zero = max(0, min(self._current_page_zero, max(0, self._total_pages - 1)))
        self.rb_all.setText(f"All Pages (1–{self._total_pages})")
        self._refresh_preview()

    def _refresh_preview(self, *_args) -> None:
        self._update_range_status()
        indices = self._safe_page_indices()
        if indices:
            self._apply_orientation_to_printer(self.printer, indices[0])
        self.preview.updatePreview()
        self._update_preview_label()

    def _safe_page_indices(self) -> list[int]:
        if self._total_pages <= 0:
            return []
        if self.rb_current.isChecked():
            return [self._current_page_zero]
        if self.rb_custom.isChecked():
            try:
                return self._resolve_custom_indices()
            except ValueError:
                return [self._current_page_zero]
        return list(range(self._total_pages))

    def _resolve_custom_indices(self) -> list[int]:
        ranges = parse_page_ranges(self.range_input.text(), self._total_pages)
        out: list[int] = []
        seen: set[int] = set()
        for s, e in ranges:
            for idx in range(s - 1, e):
                if idx not in seen:
                    seen.add(idx)
                    out.append(idx)
        return out

    def selected_page_indices(self) -> list[int]:
        if self._total_pages <= 0:
            return []
        if self.rb_current.isChecked():
            return [self._current_page_zero]
        if self.rb_custom.isChecked():
            return self._resolve_custom_indices()
        return list(range(self._total_pages))

    def _apply_orientation_to_printer(self, printer: QPrinter, page_idx: int) -> None:
        mode = self.orient_combo.currentText()
        if mode == "Landscape":
            printer.setPageOrientation(QPageLayout.Landscape)
        elif mode == "Portrait":
            printer.setPageOrientation(QPageLayout.Portrait)
        elif self._doc is not None and 0 <= page_idx < len(self._doc):
            r = self._doc[page_idx].rect
            printer.setPageOrientation(QPageLayout.Landscape if r.width > r.height else QPageLayout.Portrait)

    def _on_preview_paint(self, printer: QPrinter) -> None:
        if self._doc is None:
            return
        self.render_to_printer(printer, indices=self._safe_page_indices(), preview_dpi=120)

    def render_to_printer(
        self,
        printer: QPrinter,
        indices: list[int] | None = None,
        preview_dpi: int | None = None,
    ) -> None:
        if self._doc is None:
            return
        pages = indices if indices is not None else self.selected_page_indices()
        if not pages:
            return
        self._apply_orientation_to_printer(printer, pages[0])
        painter = QPainter()
        if not painter.begin(printer):
            raise RuntimeError("Unable to start print job on the selected printer.")
        try:
            dpi = preview_dpi if preview_dpi is not None else min(300, max(150, int(printer.resolution() or 200)))
            fit = self.fit_check.isChecked()
            for out_i, p_idx in enumerate(pages):
                page = self._doc[p_idx]
                if out_i > 0:
                    self._apply_orientation_to_printer(printer, p_idx)
                    printer.newPage()
                page_rect = printer.pageRect(QPrinter.DevicePixel)
                pix = page.get_pixmap(dpi=dpi, alpha=False)
                img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy()
                if fit:
                    ratio = min(
                        float(page_rect.width()) / max(1.0, float(img.width())),
                        float(page_rect.height()) / max(1.0, float(img.height())),
                    )
                else:
                    ratio = float(printer.resolution() or dpi) / float(dpi)
                target_w = max(1.0, float(img.width()) * ratio)
                target_h = max(1.0, float(img.height()) * ratio)
                dx = max(0.0, (float(page_rect.width()) - target_w) / 2.0)
                dy = max(0.0, (float(page_rect.height()) - target_h) / 2.0)
                painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
                painter.drawImage(QRectF(dx, dy, target_w, target_h), img)
        finally:
            painter.end()

    def _on_print_clicked(self) -> None:
        try:
            indices = self.selected_page_indices()
        except ValueError as err:
            QMessageBox.warning(self, "Invalid Page Range", str(err))
            return
        if not indices:
            QMessageBox.warning(self, "Print Document", "No pages selected to print.")
            return
        dest = self.printer_combo.currentText()
        if dest == self.PDF_FILE_OPTION:
            base = _clean_pdf_stem(self._doc_name)
            out_path, _ = QFileDialog.getSaveFileName(
                self, "Save Print Output as PDF", f"{base}_printed.pdf", "PDF Files (*.pdf)"
            )
            if not out_path:
                return
            if not out_path.lower().endswith(".pdf"):
                out_path += ".pdf"
            self.printer.setOutputFormat(QPrinter.PdfFormat)
            self.printer.setOutputFileName(out_path)
        else:
            self.printer.setOutputFormat(QPrinter.NativeFormat)
            self.printer.setOutputFileName("")
            self.printer.setPrinterName(dest)
        self.printer.setCopyCount(self.copies_spin.value())
        self.accept()

    def _on_system_dialog(self) -> None:
        try:
            self.selected_page_indices()
        except ValueError as err:
            QMessageBox.warning(self, "Invalid Page Range", str(err))
            return
        dlg = QPrintDialog(self.printer, self)
        if dlg.exec():
            if (
                self.printer.printRange() == QPrinter.PageRange
                and self.printer.fromPage() > 0
                and self.printer.toPage() >= self.printer.fromPage()
            ):
                s = max(1, min(self._total_pages, self.printer.fromPage()))
                e = max(s, min(self._total_pages, self.printer.toPage()))
                self.rb_custom.setChecked(True)
                self.range_input.setText(f"{s}-{e}")
            elif self.printer.printRange() == QPrinter.CurrentPage:
                self.rb_current.setChecked(True)
            elif self.printer.printRange() == QPrinter.AllPages:
                self.rb_all.setChecked(True)
            self.copies_spin.setValue(max(1, int(self.printer.copyCount())))
            self.used_system_dialog = True
            self.accept()

    def close_doc(self) -> None:
        if self._doc is not None:
            self._doc.close()
            self._doc = None

    def done(self, result: int) -> None:
        if result == QDialog.Rejected:
            self.close_doc()
        super().done(result)


class FindReplaceDialog(QDialog):
    """Interactive vector Find & Replace dialog operating cleanly on PDF TextBlocks."""

    findNextRequested = Signal(str, bool, bool)
    findPrevRequested = Signal(str, bool, bool)
    replaceNextRequested = Signal(str, str, bool, bool)
    replaceAllRequested = Signal(str, str, bool, bool)

    def __init__(self, initial_query: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Find & Replace (Vector Text)")
        self.resize(480, 190)

        form = QFormLayout(self)
        self.find_input = QLineEdit(initial_query)
        self.find_input.setPlaceholderText("Find text...")
        self.replace_input = QLineEdit()
        self.replace_input.setPlaceholderText("Replace with...")
        form.addRow("Find:", self.find_input)
        form.addRow("Replace:", self.replace_input)

        opts = QHBoxLayout()
        self.chk_case = QCheckBox("Case sensitive")
        self.chk_word = QCheckBox("Whole words")
        opts.addWidget(self.chk_case)
        opts.addWidget(self.chk_word)
        opts.addStretch()
        form.addRow("", opts)

        self.lbl_status = QLabel("")
        self.lbl_status.setStyleSheet("color: #64748b; font-size: 11.5px;")
        form.addRow(self.lbl_status)

        btn_row = QHBoxLayout()
        self.btn_find_prev = QPushButton("Find Prev")
        self.btn_find_prev.setToolTip("Find Previous (Shift+F3)")
        self.btn_find = QPushButton("Find Next")
        self.btn_find.setToolTip("Find Next (F3)")
        self.btn_replace = QPushButton("Replace")
        self.btn_replace_all = QPushButton("Replace All")
        self.btn_replace_all.setObjectName("PrimaryBtn")
        self.btn_swap = QPushButton("Swap")
        self.btn_swap.setToolTip("Swap Find and Replace fields")
        self.btn_clear = QPushButton("Clear")
        self.btn_clear.setToolTip("Clear Find and Replace fields")
        self.btn_close = QPushButton("Close")
        for b in (
            self.btn_find_prev,
            self.btn_find,
            self.btn_replace,
            self.btn_replace_all,
            self.btn_swap,
            self.btn_clear,
            self.btn_close,
        ):
            btn_row.addWidget(b)
        form.addRow(btn_row)

        self.btn_find_prev.clicked.connect(
            lambda: self.findPrevRequested.emit(
                self.find_input.text(), self.chk_case.isChecked(), self.chk_word.isChecked()
            )
        )
        self.btn_find.clicked.connect(
            lambda: self.findNextRequested.emit(
                self.find_input.text(), self.chk_case.isChecked(), self.chk_word.isChecked()
            )
        )
        self.btn_replace.clicked.connect(
            lambda: self.replaceNextRequested.emit(
                self.find_input.text(),
                self.replace_input.text(),
                self.chk_case.isChecked(),
                self.chk_word.isChecked(),
            )
        )
        self.btn_replace_all.clicked.connect(
            lambda: self.replaceAllRequested.emit(
                self.find_input.text(),
                self.replace_input.text(),
                self.chk_case.isChecked(),
                self.chk_word.isChecked(),
            )
        )
        self.btn_swap.clicked.connect(self._swap_inputs)
        self.btn_clear.clicked.connect(self._clear_inputs)
        self.btn_close.clicked.connect(self.close)
        self.find_input.textChanged.connect(self._on_inputs_changed)
        self.replace_input.textChanged.connect(self._sync_action_buttons)
        self.chk_case.toggled.connect(lambda _chk: self.lbl_status.setText(""))
        self.chk_word.toggled.connect(lambda _chk: self.lbl_status.setText(""))
        self._sync_action_buttons()
        self.find_input.returnPressed.connect(self.btn_find.click)
        self.replace_input.returnPressed.connect(self.btn_replace.click)
        QShortcut(QKeySequence("F3"), self, activated=self.btn_find.click)
        QShortcut(
            QKeySequence("Shift+F3"),
            self,
            activated=lambda: self.findPrevRequested.emit(
                self.find_input.text(), self.chk_case.isChecked(), self.chk_word.isChecked()
            ),
        )
        QShortcut(
            QKeySequence("Ctrl+F"),
            self,
            activated=lambda: (self.find_input.setFocus(), self.find_input.selectAll()),
        )
        QShortcut(
            QKeySequence("Ctrl+H"),
            self,
            activated=lambda: (self.replace_input.setFocus(), self.replace_input.selectAll()),
        )

    def _on_inputs_changed(self, _text: str = "") -> None:
        self.lbl_status.setText("")
        self._sync_action_buttons()

    def _sync_action_buttons(self, _text: str = "") -> None:
        has_any = bool(self.find_input.text() or self.replace_input.text())
        self.btn_swap.setEnabled(has_any)
        self.btn_clear.setEnabled(has_any)

    def _swap_inputs(self) -> None:
        find_txt = self.find_input.text()
        repl_txt = self.replace_input.text()
        self.find_input.setText(repl_txt)
        self.replace_input.setText(find_txt)
        self.lbl_status.setText("")
        self.find_input.setFocus()

    def _clear_inputs(self) -> None:
        self.find_input.clear()
        self.replace_input.clear()
        self.lbl_status.setText("")
        self.find_input.setFocus()


class CommandPaletteDialog(QDialog):
    """Keyboard-driven fuzzy command palette (Ctrl+K) listing all app actions."""

    def __init__(
        self,
        actions: list[tuple[str, str, object]],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Command Palette")
        self.resize(520, 380)
        self._actions = actions
        self.chosen_callback = None

        root = QVBoxLayout(self)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Type a command or tool name...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._populate)
        self.search_input.returnPressed.connect(self._execute_selected)
        self.search_input.installEventFilter(self)
        root.addWidget(self.search_input)

        self.cmd_list = QListWidget()
        self.cmd_list.itemDoubleClicked.connect(lambda _it: self._execute_selected())
        root.addWidget(self.cmd_list, stretch=1)

        bottom = QHBoxLayout()
        self.lbl_count = QLabel()
        self.lbl_count.setStyleSheet("font-size: 11px; color: #64748b;")
        bottom.addWidget(self.lbl_count)
        bottom.addStretch()
        hint = QLabel("↑↓ Navigate • Enter Run • Esc Close")
        hint.setStyleSheet("font-size: 11px; color: #64748b;")
        bottom.addWidget(hint)
        root.addLayout(bottom)

        self._populate("")
        self.search_input.setFocus()

    def eventFilter(self, obj, event) -> bool:
        if obj is self.search_input and event.type() == QEvent.KeyPress:
            key = event.key()
            if key in (Qt.Key_Down, Qt.Key_Up) and self.cmd_list.count() > 0:
                delta = 1 if key == Qt.Key_Down else -1
                nxt = max(0, min(self.cmd_list.count() - 1, self.cmd_list.currentRow() + delta))
                self.cmd_list.setCurrentRow(nxt)
                return True
        return super().eventFilter(obj, event)

    def _populate(self, query: str) -> None:
        tokens = [tok for tok in (query.strip().lower().split() if isinstance(query, str) else []) if tok]
        self.cmd_list.clear()
        for label, hint, cb in self._actions:
            hay = f"{label} {hint}".lower()
            if tokens and not all(tok in hay for tok in tokens):
                continue
            display = f"{label}   [{hint}]" if hint else label
            item = QListWidgetItem(display)
            item.setData(Qt.UserRole, cb)
            self.cmd_list.addItem(item)
        count = self.cmd_list.count()
        if count > 0:
            self.cmd_list.setCurrentRow(0)
        self.lbl_count.setText(f"{count} command(s)")

    def _execute_selected(self) -> None:
        item = self.cmd_list.currentItem()
        if item is None:
            return
        cb = item.data(Qt.UserRole)
        if callable(cb):
            self.chosen_callback = cb
            self.accept()


class AttachmentsDialog(QDialog):
    """Manage embedded PDF file attachments (list, add, extract, remove)."""

    def __init__(self, pdf_bytes: bytes, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Embedded File Attachments")
        self.resize(520, 360)
        self._pdf_bytes = pdf_bytes
        self.modified_bytes: bytes | None = None

        root = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.btn_add = QPushButton("+ Add File...")
        self.btn_add.clicked.connect(self._on_add)
        self.btn_extract = QPushButton("Save As...")
        self.btn_extract.clicked.connect(self._on_extract)
        self.btn_remove = QPushButton("Remove")
        self.btn_remove.setObjectName("DangerBtn")
        self.btn_remove.clicked.connect(self._on_remove)
        for b in (self.btn_add, self.btn_extract, self.btn_remove):
            bar.addWidget(b)
        bar.addStretch()
        root.addLayout(bar)

        self.att_list = QListWidget()
        self.att_list.currentRowChanged.connect(self._sync_buttons)
        root.addWidget(self.att_list, stretch=1)

        self.lbl_count = QLabel()
        self.lbl_count.setStyleSheet("font-size: 11px; color: #64748b;")
        root.addWidget(self.lbl_count)
        root.addWidget(_make_ok_cancel_buttons(self.accept, self.reject, "Done"))
        self._refresh()

    def _refresh(self) -> None:
        from app.core.document_ops import list_attachments

        self.att_list.clear()
        items = list_attachments(self._pdf_bytes)
        for info in items:
            sz = int(info["size"])
            lbl = f"{info['name']} ({sz} B)"
            it = QListWidgetItem(lbl)
            it.setData(Qt.UserRole, info["name"])
            if info["desc"]:
                it.setToolTip(str(info["desc"]))
            self.att_list.addItem(it)
        self.lbl_count.setText(f"{len(items)} attachment(s)")
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        has_sel = self.att_list.currentItem() is not None
        self.btn_extract.setEnabled(has_sel)
        self.btn_remove.setEnabled(has_sel)

    def _on_add(self) -> None:
        from app.core.document_ops import add_attachment

        path, _ = QFileDialog.getOpenFileName(self, "Attach File to PDF", "", "All Files (*.*)")
        if not path:
            return
        try:
            with open(path, "rb") as f:
                raw = f.read()
            self._pdf_bytes = add_attachment(self._pdf_bytes, os.path.basename(path), raw)
            self.modified_bytes = self._pdf_bytes
        except Exception as err:
            QMessageBox.warning(self, "Attach File", f"Could not attach file:\n{err}")
            return
        self._refresh()

    def _on_extract(self) -> None:
        from app.core.document_ops import extract_attachment

        it = self.att_list.currentItem()
        if it is None:
            return
        name = str(it.data(Qt.UserRole))
        out_path, _ = QFileDialog.getSaveFileName(self, "Save Attachment", name, "All Files (*.*)")
        if not out_path:
            return
        try:
            data = extract_attachment(self._pdf_bytes, name)
            with open(out_path, "wb") as f:
                f.write(data)
        except Exception as err:
            QMessageBox.warning(self, "Save Attachment", f"Could not save attachment:\n{err}")

    def _on_remove(self) -> None:
        from app.core.document_ops import remove_attachment

        it = self.att_list.currentItem()
        if it is None:
            return
        name = str(it.data(Qt.UserRole))
        self._pdf_bytes = remove_attachment(self._pdf_bytes, name)
        self.modified_bytes = self._pdf_bytes
        self._refresh()


class SanitizeDialog(QDialog):
    """Select hidden PDF elements to permanently strip before saving."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Sanitize Document")
        self.resize(400, 220)
        form = QVBoxLayout(self)

        hint = QLabel("Remove hidden information from this PDF with a garbage-collected rewrite:")
        hint.setWordWrap(True)
        form.addWidget(hint)

        self.chk_metadata = QCheckBox("Strip document metadata & XMP packet")
        self.chk_metadata.setChecked(True)
        self.chk_attachments = QCheckBox("Remove all embedded file attachments")
        self.chk_attachments.setChecked(True)
        self.chk_js = QCheckBox("Remove JavaScript & automatic actions")
        self.chk_js.setChecked(True)
        self.chk_annots = QCheckBox("Remove all annotations / comments")
        self.chk_annots.setChecked(False)
        for chk in (self.chk_metadata, self.chk_attachments, self.chk_js, self.chk_annots):
            form.addWidget(chk)

        form.addStretch()
        form.addWidget(_make_ok_cancel_buttons(self.accept, self.reject, "Sanitize"))

    def options(self) -> dict[str, bool]:
        return {
            "strip_metadata": self.chk_metadata.isChecked(),
            "strip_attachments": self.chk_attachments.isChecked(),
            "strip_js": self.chk_js.isChecked(),
            "strip_annots": self.chk_annots.isChecked(),
        }


class OptimizeDialog(QDialog):
    """Optimize/compress PDF with image downsampling, deflate, and size preview."""

    def __init__(self, pdf_bytes: bytes, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Optimize / Compress PDF")
        self.resize(420, 240)
        self._pdf_bytes = pdf_bytes
        self.optimized_bytes: bytes | None = None
        form = QFormLayout(self)

        self.dpi_spin = QSpinBox()
        self.dpi_spin.setRange(72, 300)
        self.dpi_spin.setValue(150)
        self.dpi_spin.setSuffix(" dpi")

        self.quality_spin = QSpinBox()
        self.quality_spin.setRange(30, 95)
        self.quality_spin.setValue(75)
        self.quality_spin.setSuffix("%")

        self.gc_spin = QSpinBox()
        self.gc_spin.setRange(0, 4)
        self.gc_spin.setValue(4)

        self.btn_preview = QPushButton("Estimate Size")
        self.btn_preview.clicked.connect(self._run_optimize)

        self.lbl_result = QLabel(f"Original size: {len(pdf_bytes):,} bytes")
        self.lbl_result.setStyleSheet("font-size: 11px; color: #64748b;")
        self.lbl_result.setWordWrap(True)

        form.addRow("Target Image DPI:", self.dpi_spin)
        form.addRow("JPEG Quality:", self.quality_spin)
        form.addRow("Garbage Collection:", self.gc_spin)
        form.addRow(self.btn_preview, self.lbl_result)
        form.addRow(_make_ok_cancel_buttons(self._apply_and_accept, self.reject, "Optimize"))

    def _run_optimize(self) -> None:
        from app.core.document_ops import optimize_pdf

        opt_bytes, orig_sz, opt_sz = optimize_pdf(
            self._pdf_bytes,
            image_dpi=self.dpi_spin.value(),
            jpeg_quality=self.quality_spin.value(),
            garbage=self.gc_spin.value(),
        )
        self.optimized_bytes = opt_bytes
        pct = ((orig_sz - opt_sz) / orig_sz * 100.0) if orig_sz > 0 else 0.0
        self.lbl_result.setText(f"{orig_sz:,} → {opt_sz:,} bytes ({pct:+.1f}% saved)")

    def _apply_and_accept(self) -> None:
        if self.optimized_bytes is None:
            self._run_optimize()
        self.accept()


class OutlineEditorDialog(QDialog):
    """Full Bookmark / Outline hierarchy editor (add, child, indent/outdent, reorder, page/title)."""

    def __init__(self, pdf_bytes: bytes, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Bookmark / Outline Editor")
        self.resize(600, 420)
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        try:
            self._total_pages = max(1, len(doc))
            self._entries: list[list] = [
                [max(1, int(it[0])), str(it[1]), max(1, min(self._total_pages, int(it[2])))]
                for it in (doc.get_toc(simple=True) or [])
                if isinstance(it, (list, tuple)) and len(it) >= 3
            ]
        finally:
            doc.close()

        root = QVBoxLayout(self)
        bar = QHBoxLayout()
        for label, slot in [
            ("+ Add", lambda: self._add_entry(child=False)),
            ("+ Child", lambda: self._add_entry(child=True)),
            ("▲ Up", lambda: self._move(-1)),
            ("▼ Down", lambda: self._move(1)),
            ("→ Indent", lambda: self._shift_level(1)),
            ("← Outdent", lambda: self._shift_level(-1)),
            ("Delete", self._delete),
        ]:
            btn = QPushButton(label)
            if label == "Delete":
                btn.setObjectName("DangerBtn")
            btn.clicked.connect(slot)
            bar.addWidget(btn)
        bar.addStretch()
        root.addLayout(bar)

        self.outline_list = QListWidget()
        self.outline_list.currentRowChanged.connect(self._load_selected)
        root.addWidget(self.outline_list, stretch=1)

        edit_row = QHBoxLayout()
        self.title_input = QLineEdit()
        self.title_input.setPlaceholderText("Bookmark title...")
        self.page_spin = QSpinBox()
        self.page_spin.setRange(1, self._total_pages)
        self.btn_update = QPushButton("Update")
        self.btn_update.clicked.connect(self._update_selected)
        edit_row.addWidget(QLabel("Title:"))
        edit_row.addWidget(self.title_input, stretch=1)
        edit_row.addWidget(QLabel("Page:"))
        edit_row.addWidget(self.page_spin)
        edit_row.addWidget(self.btn_update)
        root.addLayout(edit_row)

        root.addWidget(_make_ok_cancel_buttons(self.accept, self.reject, "Apply Outline"))
        self._refresh()

    def _refresh(self, select_row: int | None = None) -> None:
        self.outline_list.clear()
        for lvl, title, p1 in self._entries:
            indent = "  " * max(0, lvl - 1)
            self.outline_list.addItem(f"{indent}{title}  (p.{p1})")
        if self._entries:
            row = 0 if select_row is None else max(0, min(len(self._entries) - 1, select_row))
            self.outline_list.setCurrentRow(row)

    def _load_selected(self, row: int) -> None:
        if 0 <= row < len(self._entries):
            _lvl, title, p1 = self._entries[row]
            self.title_input.setText(title)
            self.page_spin.setValue(p1)

    def _add_entry(self, *, child: bool) -> None:
        row = self.outline_list.currentRow()
        title = self.title_input.text().strip() or "New Bookmark"
        p1 = self.page_spin.value()
        if child and 0 <= row < len(self._entries):
            lvl = self._entries[row][0] + 1
            ins = row + 1
        else:
            lvl = self._entries[row][0] if 0 <= row < len(self._entries) else 1
            ins = row + 1 if 0 <= row < len(self._entries) else len(self._entries)
        self._entries.insert(ins, [lvl, title, p1])
        self._refresh(ins)

    def _move(self, delta: int) -> None:
        row = self.outline_list.currentRow()
        target = row + delta
        if not (0 <= row < len(self._entries) and 0 <= target < len(self._entries)):
            return
        self._entries[row], self._entries[target] = self._entries[target], self._entries[row]
        self._refresh(target)

    def _shift_level(self, delta: int) -> None:
        row = self.outline_list.currentRow()
        if not (0 <= row < len(self._entries)):
            return
        max_lvl = 1 if row == 0 else self._entries[row - 1][0] + 1
        self._entries[row][0] = max(1, min(max_lvl, self._entries[row][0] + delta))
        self._refresh(row)

    def _update_selected(self) -> None:
        row = self.outline_list.currentRow()
        if not (0 <= row < len(self._entries)):
            return
        self._entries[row][1] = self.title_input.text().strip() or "Untitled"
        self._entries[row][2] = self.page_spin.value()
        self._refresh(row)

    def _delete(self) -> None:
        row = self.outline_list.currentRow()
        if not (0 <= row < len(self._entries)):
            return
        self._entries.pop(row)
        self._refresh(row)

    def get_toc(self) -> list[list]:
        norm: list[list] = []
        prev_lvl = 0
        for lvl, title, p1 in self._entries:
            safe_lvl = 1 if not norm else max(1, min(lvl, prev_lvl + 1))
            norm.append([safe_lvl, title, max(1, min(self._total_pages, p1))])
            prev_lvl = safe_lvl
        return norm


class CropPagesDialog(QDialog):
    """Margin-based Crop Pages dialog with scope selection and Reset CropBox."""

    def __init__(self, total_pages: int, current_page_zero: int = 0, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Crop Pages")
        self.resize(400, 270)
        safe_total = 1 if isinstance(total_pages, bool) or not isinstance(total_pages, int) else max(1, total_pages)
        safe_cur = 0 if isinstance(current_page_zero, bool) or not isinstance(current_page_zero, int) else current_page_zero
        self._total_pages = safe_total
        self._current_page_zero = max(0, min(self._total_pages - 1, safe_cur))
        self.reset_requested = False
        form = QFormLayout(self)

        self.left_spin = QSpinBox()
        self.top_spin = QSpinBox()
        self.right_spin = QSpinBox()
        self.bottom_spin = QSpinBox()
        for sb in (self.left_spin, self.top_spin, self.right_spin, self.bottom_spin):
            sb.setRange(0, 500)
            sb.setSuffix(" pt")
        form.addRow("Left Margin:", self.left_spin)
        form.addRow("Top Margin:", self.top_spin)
        form.addRow("Right Margin:", self.right_spin)
        form.addRow("Bottom Margin:", self.bottom_spin)

        self.scope_combo = QComboBox()
        self.scope_combo.addItems(["All Pages", f"Current Page ({self._current_page_zero + 1})", "Custom Range"])
        self.range_input = QLineEdit()
        self.range_input.setPlaceholderText(f"e.g. 1-{self._total_pages}")
        self.range_input.setEnabled(False)
        self.scope_combo.currentIndexChanged.connect(lambda idx: self.range_input.setEnabled(idx == 2))
        form.addRow("Apply To:", self.scope_combo)
        form.addRow("Page Range:", self.range_input)

        btns = _make_ok_cancel_buttons(self._validate_and_accept, self.reject, "Crop")
        self.btn_reset = QPushButton("Reset CropBox")
        self.btn_reset.clicked.connect(self._on_reset)
        btns.addButton(self.btn_reset, QDialogButtonBox.ResetRole)
        form.addRow(btns)

    def _on_reset(self) -> None:
        self.reset_requested = True
        self.accept()

    def target_page_indices(self) -> list[int]:
        idx = self.scope_combo.currentIndex()
        if idx == 1:
            return [self._current_page_zero]
        if idx == 2:
            ranges = parse_page_ranges(self.range_input.text(), self._total_pages)
            out: list[int] = []
            for s, e in ranges:
                out.extend(range(s - 1, e))
            return sorted(set(out))
        return list(range(self._total_pages))

    def _validate_and_accept(self) -> None:
        try:
            self.target_page_indices()
        except ValueError as err:
            QMessageBox.warning(self, "Invalid Page Range", str(err))
            return
        self.accept()


class PageBoxesDialog(QDialog):
    """Inspect and edit PDF page geometry boxes (Media/Crop/Bleed/Trim/Art)."""

    def __init__(self, pdf_bytes: bytes, current_page_zero: int = 0, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Page Boxes Inspector & Editor")
        self.resize(420, 280)
        from app.core.document_ops import get_page_boxes

        safe_cur = 0 if isinstance(current_page_zero, bool) or not isinstance(current_page_zero, int) else current_page_zero
        self._boxes = get_page_boxes(pdf_bytes, safe_cur)
        form = QFormLayout(self)

        self.box_combo = QComboBox()
        self.box_combo.addItems(["MediaBox", "CropBox", "BleedBox", "TrimBox", "ArtBox"])
        self.box_combo.currentTextChanged.connect(self._load_box)
        form.addRow("Box Type:", self.box_combo)

        self.x0_spin = QSpinBox()
        self.y0_spin = QSpinBox()
        self.x1_spin = QSpinBox()
        self.y1_spin = QSpinBox()
        for sb in (self.x0_spin, self.y0_spin, self.x1_spin, self.y1_spin):
            sb.setRange(-2000, 10000)
            sb.setSuffix(" pt")
        form.addRow("Left (x0):", self.x0_spin)
        form.addRow("Top (y0):", self.y0_spin)
        form.addRow("Right (x1):", self.x1_spin)
        form.addRow("Bottom (y1):", self.y1_spin)

        self.lbl_dims = QLabel()
        self.lbl_dims.setStyleSheet("font-size: 11px; color: #64748b;")
        for sb in (self.x0_spin, self.y0_spin, self.x1_spin, self.y1_spin):
            sb.valueChanged.connect(self._update_dims)
        form.addRow("Size:", self.lbl_dims)
        self.chk_all = QCheckBox("Apply to all pages")
        self.chk_all.setChecked(True)
        form.addRow(self.chk_all)
        form.addRow(_make_ok_cancel_buttons(self.accept, self.reject, "Apply Box"))
        self._load_box(self.box_combo.currentText())

    def _load_box(self, name: str) -> None:
        x0, y0, x1, y1 = self._boxes.get(name, (0.0, 0.0, 595.0, 842.0))
        self.x0_spin.setValue(int(round(x0)))
        self.y0_spin.setValue(int(round(y0)))
        self.x1_spin.setValue(int(round(x1)))
        self.y1_spin.setValue(int(round(y1)))
        self._update_dims()

    def _update_dims(self) -> None:
        w = max(0, self.x1_spin.value() - self.x0_spin.value())
        h = max(0, self.y1_spin.value() - self.y0_spin.value())
        self.lbl_dims.setText(f"{w} × {h} pt")

    def selected_box(self) -> tuple[str, tuple[float, float, float, float]]:
        return (
            self.box_combo.currentText(),
            (
                float(self.x0_spin.value()),
                float(self.y0_spin.value()),
                float(self.x1_spin.value()),
                float(self.y1_spin.value()),
            ),
        )


class ResizePagesDialog(QDialog):
    """Scale PDF pages to standard presets (A4, Letter, Legal, A3) or custom dimensions."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Resize / Scale Pages")
        self.resize(380, 200)
        from app.core.document_ops import PAGE_SIZE_PRESETS

        self._presets = PAGE_SIZE_PRESETS
        form = QFormLayout(self)
        self.preset_combo = QComboBox()
        self.preset_combo.addItems(["A4", "Letter", "Legal", "A3", "Custom"])
        self.preset_combo.currentTextChanged.connect(self._on_preset_changed)

        self.width_spin = QSpinBox()
        self.width_spin.setRange(36, 5000)
        self.width_spin.setSuffix(" pt")
        self.height_spin = QSpinBox()
        self.height_spin.setRange(36, 5000)
        self.height_spin.setSuffix(" pt")
        self.chk_all = QCheckBox("Apply to all pages")
        self.chk_all.setChecked(True)

        form.addRow("Preset:", self.preset_combo)
        form.addRow("Width:", self.width_spin)
        form.addRow("Height:", self.height_spin)
        form.addRow(self.chk_all)
        form.addRow(_make_ok_cancel_buttons(self.accept, self.reject, "Resize"))
        self._on_preset_changed("A4")

    def _on_preset_changed(self, name: str) -> None:
        if name in self._presets:
            w, h = self._presets[name]
            self.width_spin.setValue(int(round(w)))
            self.height_spin.setValue(int(round(h)))

    def target_size(self) -> tuple[float, float]:
        name = self.preset_combo.currentText()
        if name in self._presets:
            return self._presets[name]
        return (float(self.width_spin.value()), float(self.height_spin.value()))


class FormFieldPropertiesDialog(QDialog):
    """Inspect and edit interactive PDF form field properties."""

    def __init__(self, pdf_bytes: bytes, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Form Field Properties")
        self.resize(440, 320)
        from app.core.document_ops import get_form_field_details

        self._pdf_bytes = pdf_bytes
        self._fields = get_form_field_details(pdf_bytes)
        self.modified_bytes: bytes | None = None
        form = QFormLayout(self)

        self.field_combo = QComboBox()
        for info in self._fields:
            self.field_combo.addItem(f"{info['name']} ({info['type']}, p.{info['page_idx'] + 1})")
        self.field_combo.currentIndexChanged.connect(self._load_field)
        form.addRow("Field:", self.field_combo)

        self.tooltip_input = QLineEdit()
        self.value_input = QLineEdit()
        self.maxlen_spin = QSpinBox()
        self.maxlen_spin.setRange(0, 10000)
        self.chk_required = QCheckBox("Required")
        self.chk_readonly = QCheckBox("Read-only")
        self.choices_input = QLineEdit()
        self.choices_input.setPlaceholderText("Comma-separated options (for combo/list)")

        form.addRow("Tooltip:", self.tooltip_input)
        form.addRow("Value:", self.value_input)
        form.addRow("Max Length:", self.maxlen_spin)
        form.addRow("Options:", self.choices_input)
        form.addRow(self.chk_required)
        form.addRow(self.chk_readonly)

        btns = _make_ok_cancel_buttons(self._apply_and_accept, self.reject, "Apply")
        form.addRow(btns)
        if self._fields:
            self._load_field(0)
        else:
            for w in (
                self.tooltip_input,
                self.value_input,
                self.maxlen_spin,
                self.choices_input,
                self.chk_required,
                self.chk_readonly,
            ):
                w.setEnabled(False)

    def _load_field(self, idx: int) -> None:
        if not (0 <= idx < len(self._fields)):
            return
        info = self._fields[idx]
        self.tooltip_input.setText(info["tooltip"])
        self.value_input.setText(info["value"])
        self.maxlen_spin.setValue(int(info["max_len"]))
        self.chk_required.setChecked(bool(info["required"]))
        self.chk_readonly.setChecked(bool(info["read_only"]))
        self.choices_input.setText(", ".join(str(c) for c in info["choices"]))

    def _apply_and_accept(self) -> None:
        from app.core.document_ops import update_form_field_properties

        idx = self.field_combo.currentIndex()
        if 0 <= idx < len(self._fields):
            info = self._fields[idx]
            raw_choices = [c.strip() for c in self.choices_input.text().split(",") if c.strip()]
            self.modified_bytes = update_form_field_properties(
                self._pdf_bytes,
                info["page_idx"],
                info["name"],
                tooltip=self.tooltip_input.text(),
                value=self.value_input.text(),
                required=self.chk_required.isChecked(),
                read_only=self.chk_readonly.isChecked(),
                max_len=self.maxlen_spin.value(),
                choices=raw_choices if raw_choices else None,
            )
        self.accept()


class AddFormFieldDialog(QDialog):
    """Create a new interactive form field (text, checkbox, radio, dropdown, listbox, button, signature)."""

    def __init__(self, current_page_zero: int = 0, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Add Form Field")
        self.resize(400, 300)
        self._page_idx = max(0, current_page_zero)
        form = QFormLayout(self)

        self.type_combo = QComboBox()
        self.type_combo.addItems(["text", "checkbox", "radio", "dropdown", "listbox", "button", "signature"])
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("e.g. FullName")
        self.value_input = QLineEdit()
        self.choices_input = QLineEdit()
        self.choices_input.setPlaceholderText("Option A, Option B, Option C")

        self.x_spin = QSpinBox()
        self.y_spin = QSpinBox()
        self.w_spin = QSpinBox()
        self.h_spin = QSpinBox()
        for sb, val in ((self.x_spin, 60), (self.y_spin, 80), (self.w_spin, 180), (self.h_spin, 26)):
            sb.setRange(0, 5000)
            sb.setValue(val)
            sb.setSuffix(" pt")
        pos_row = QHBoxLayout()
        pos_row.addWidget(QLabel("X:"))
        pos_row.addWidget(self.x_spin)
        pos_row.addWidget(QLabel("Y:"))
        pos_row.addWidget(self.y_spin)
        dim_row = QHBoxLayout()
        dim_row.addWidget(QLabel("W:"))
        dim_row.addWidget(self.w_spin)
        dim_row.addWidget(QLabel("H:"))
        dim_row.addWidget(self.h_spin)

        form.addRow("Field Type:", self.type_combo)
        form.addRow("Field Name:", self.name_input)
        form.addRow("Initial Value:", self.value_input)
        form.addRow("Choices:", self.choices_input)
        form.addRow("Position:", pos_row)
        form.addRow("Size:", dim_row)
        form.addRow(_make_ok_cancel_buttons(self._validate_and_accept, self.reject, "Add Field"))

    def _validate_and_accept(self) -> None:
        if not self.name_input.text().strip():
            QMessageBox.warning(self, "Add Form Field", "Please enter a field name.")
            return
        self.accept()

    def spec(self) -> dict:
        x, y, w, h = self.x_spin.value(), self.y_spin.value(), max(12, self.w_spin.value()), max(12, self.h_spin.value())
        return {
            "page_idx": self._page_idx,
            "field_type": self.type_combo.currentText(),
            "field_name": self.name_input.text().strip(),
            "rect": (float(x), float(y), float(x + w), float(y + h)),
            "value": self.value_input.text(),
            "choices": [c.strip() for c in self.choices_input.text().split(",") if c.strip()] or None,
        }


class SearchRedactDialog(QDialog):
    """Search & Redact dialog with PII regex presets, live match preview, and metadata stripping."""

    def __init__(self, pdf_bytes: bytes, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Search & Redact")
        self.resize(460, 260)
        from app.core.document_ops import REDACTION_PATTERN_PRESETS

        self._pdf_bytes = pdf_bytes
        self._presets = REDACTION_PATTERN_PRESETS
        self.redacted_bytes: bytes | None = None
        self.redacted_hits: int = 0
        form = QFormLayout(self)

        self.preset_combo = QComboBox()
        self.preset_combo.addItem("Custom")
        for k in self._presets:
            self.preset_combo.addItem(k)
        self.preset_combo.currentTextChanged.connect(self._on_preset)

        self.pattern_input = QLineEdit()
        self.pattern_input.setPlaceholderText("Enter text or regex to permanently redact...")
        self.chk_regex = QCheckBox("Regular expression (regex)")
        self.chk_case = QCheckBox("Case sensitive")
        self.chk_strip_meta = QCheckBox("Strip document metadata after redacting")
        self.chk_strip_meta.setChecked(True)

        self.btn_preview = QPushButton("Preview Matches")
        self.btn_preview.clicked.connect(self._preview_matches)
        self.lbl_preview = QLabel("No preview yet")
        self.lbl_preview.setStyleSheet("font-size: 11px; color: #64748b;")

        form.addRow("Preset:", self.preset_combo)
        form.addRow("Pattern:", self.pattern_input)
        form.addRow(self.chk_regex)
        form.addRow(self.chk_case)
        form.addRow(self.chk_strip_meta)
        form.addRow(self.btn_preview, self.lbl_preview)
        form.addRow(_make_ok_cancel_buttons(self._apply_and_accept, self.reject, "Redact Permanently"))

    def _on_preset(self, name: str) -> None:
        if name in self._presets:
            self.pattern_input.setText(self._presets[name])
            self.chk_regex.setChecked(True)

    def _preview_matches(self) -> None:
        import re
        from app.core.document_ops import list_redaction_hits

        pat = self.pattern_input.text()
        if not pat:
            self.lbl_preview.setText("Enter a pattern first.")
            return
        try:
            hits = list_redaction_hits(
                self._pdf_bytes,
                pat,
                is_regex=self.chk_regex.isChecked(),
                case_sensitive=self.chk_case.isChecked(),
            )
        except (ValueError, re.error) as err:
            self.lbl_preview.setText(f"Invalid pattern: {err}")
            return
        self.lbl_preview.setText(f"{len(hits)} match(es) found")

    def _apply_and_accept(self) -> None:
        import re
        from app.core.document_ops import search_and_redact_pdf

        pat = self.pattern_input.text()
        if not pat:
            QMessageBox.warning(self, "Search & Redact", "Please enter a text or regex pattern.")
            return
        try:
            out, hits = search_and_redact_pdf(
                self._pdf_bytes,
                pat,
                is_regex=self.chk_regex.isChecked(),
                case_sensitive=self.chk_case.isChecked(),
                strip_metadata=self.chk_strip_meta.isChecked(),
            )
        except (ValueError, re.error) as err:
            QMessageBox.warning(self, "Search & Redact", f"Invalid pattern:\n{err}")
            return
        self.redacted_bytes = out
        self.redacted_hits = hits
        self.accept()


class CompareDialog(QDialog):
    """Compare active PDF against another PDF with per-page visual diff % and unified text diff."""

    def __init__(self, pdf_a_bytes: bytes, pdf_b_bytes: bytes | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Compare Two PDFs")
        self.resize(640, 440)
        self._pdf_a = pdf_a_bytes
        self._report: dict | None = None
        self.jump_page_idx: int | None = None

        root = QVBoxLayout(self)
        top = QHBoxLayout()
        self.btn_pick = QPushButton("Choose Comparison PDF...")
        self.btn_pick.clicked.connect(self._pick_and_compare)
        self.lbl_summary = QLabel("Select a PDF file to compare.")
        top.addWidget(self.btn_pick)
        top.addWidget(self.lbl_summary, stretch=1)
        root.addLayout(top)

        self.page_list = QListWidget()
        self.page_list.setMaximumHeight(130)
        self.page_list.currentRowChanged.connect(self._show_diff_for_row)
        root.addWidget(self.page_list)

        self.diff_view = QTextEdit()
        self.diff_view.setReadOnly(True)
        root.addWidget(self.diff_view, stretch=1)

        btns = _make_ok_cancel_buttons(self._on_jump, self.reject, "Jump to Page")
        root.addWidget(btns)

        if pdf_b_bytes is not None:
            self.load_comparison(pdf_b_bytes)

    def _pick_and_compare(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select PDF to Compare Against", "", "PDF Files (*.pdf)")
        if not path:
            return
        try:
            with open(path, "rb") as f:
                raw = f.read()
            self.load_comparison(raw)
        except Exception as err:
            QMessageBox.warning(self, "Compare PDFs", f"Could not compare PDF:\n{err}")

    def load_comparison(self, pdf_b_bytes: bytes) -> None:
        from app.core.document_ops import compare_pdfs

        self._report = compare_pdfs(self._pdf_a, pdf_b_bytes)
        self.page_list.clear()
        chg = self._report["changed_pages"]
        self.lbl_summary.setText(
            f"Pages A: {self._report['pages_a']} • B: {self._report['pages_b']} • {len(chg)} changed"
        )
        for pd in self._report["page_diffs"]:
            pct = pd["visual_diff_ratio"] * 100.0
            tag = "Changed" if (pd["text_changed"] or pd["visual_diff_ratio"] > 0) else "Identical"
            it = QListWidgetItem(f"Page {pd['page_idx'] + 1} — {tag} ({pct:.2f}% pixel diff)")
            it.setData(Qt.UserRole, pd["page_idx"])
            self.page_list.addItem(it)
        if self.page_list.count() > 0:
            self.page_list.setCurrentRow(chg[0] if chg else 0)

    def _show_diff_for_row(self, row: int) -> None:
        if self._report is None or not (0 <= row < len(self._report["page_diffs"])):
            self.diff_view.clear()
            return
        txt = self._report["page_diffs"][row]["text_diff"]
        self.diff_view.setPlainText(txt or "(No text difference on this page)")

    def _on_jump(self) -> None:
        it = self.page_list.currentItem()
        if it is not None:
            self.jump_page_idx = int(it.data(Qt.UserRole))
        self.accept()


class SecurityDialog(QDialog):
    """Display PDF encryption/permission flags and support password-authenticated unlock."""

    def __init__(self, pdf_bytes: bytes, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Security & Permissions")
        self.resize(420, 260)
        from app.core.document_ops import inspect_security

        self._pdf_bytes = pdf_bytes
        self.unlocked_bytes: bytes | None = None
        info = inspect_security(pdf_bytes)
        form = QFormLayout(self)

        self.lbl_enc = QLabel("Yes" if info["is_encrypted"] else "No")
        self.lbl_print = QLabel("Allowed" if info["allow_print"] else "Restricted")
        self.lbl_copy = QLabel("Allowed" if info["allow_copy"] else "Restricted")
        self.lbl_modify = QLabel("Allowed" if info["allow_modify"] else "Restricted")
        self.lbl_annot = QLabel("Allowed" if info["allow_annotate"] else "Restricted")
        form.addRow("Encrypted:", self.lbl_enc)
        form.addRow("Printing:", self.lbl_print)
        form.addRow("Copying Text/Images:", self.lbl_copy)
        form.addRow("Modifying Document:", self.lbl_modify)
        form.addRow("Annotations:", self.lbl_annot)

        self.pw_input = QLineEdit()
        self.pw_input.setEchoMode(QLineEdit.Password)
        self.pw_input.setPlaceholderText("Password to decrypt...")
        self.btn_unlock = QPushButton("Unlock PDF")
        self.btn_unlock.setEnabled(bool(info["is_encrypted"]))
        self.pw_input.setEnabled(bool(info["is_encrypted"]))
        self.btn_unlock.clicked.connect(self._on_unlock)
        form.addRow("Unlock Password:", self.pw_input)
        form.addRow(self.btn_unlock)
        form.addRow(_make_ok_cancel_buttons(self.accept, self.reject, "Close"))

    def _on_unlock(self) -> None:
        from app.core.document_ops import unlock_pdf

        try:
            self.unlocked_bytes = unlock_pdf(self._pdf_bytes, self.pw_input.text())
        except ValueError as err:
            QMessageBox.warning(self, "Unlock PDF", str(err))
            return
        self.lbl_enc.setText("No (unlocked)")
        self.btn_unlock.setEnabled(False)
        self.pw_input.setEnabled(False)


class SignaturesDialog(QDialog):
    """Inspect all digital signature (/Sig) fields with details and jump-to-page navigation."""

    def __init__(self, pdf_bytes: bytes, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Digital Signatures")
        self.resize(540, 320)
        from app.core.document_ops import inspect_digital_signatures

        self._sigs = inspect_digital_signatures(pdf_bytes)
        self.jump_page_idx: int | None = None
        root = QVBoxLayout(self)

        self.sig_list = QListWidget()
        for s in self._sigs:
            state = "Signed" if s["signed"] else "Unsigned"
            cov = " • Full file covered" if s["covers_full_file"] else ""
            signer = f" • {s['signer']}" if s["signer"] else ""
            reason = f" • {s['reason']}" if s["reason"] else ""
            it = QListWidgetItem(f"{s['field_name']} (p.{s['page_idx'] + 1}) — {state}{signer}{reason}{cov}")
            it.setData(Qt.UserRole, s["page_idx"])
            self.sig_list.addItem(it)
        if not self._sigs:
            empty = QListWidgetItem("No digital signature fields found")
            empty.setFlags(Qt.NoItemFlags)
            self.sig_list.addItem(empty)
        else:
            self.sig_list.setCurrentRow(0)
        root.addWidget(self.sig_list, stretch=1)

        self.lbl_count = QLabel(f"{len(self._sigs)} signature field(s)")
        self.lbl_count.setStyleSheet("font-size: 11px; color: #64748b;")
        root.addWidget(self.lbl_count)
        root.addWidget(_make_ok_cancel_buttons(self._on_jump, self.reject, "Jump to Page"))

    def _on_jump(self) -> None:
        it = self.sig_list.currentItem()
        if it is not None and it.flags() != Qt.NoItemFlags:
            self.jump_page_idx = int(it.data(Qt.UserRole))
        self.accept()


class MeasurementsDialog(QDialog):
    """Manage calibrated 2D measurements and export them as CSV."""

    _SCALE_PRESETS: tuple[tuple[str, float, str], ...] = (
        ("1 in = 1 in (72 pt/in)", 1.0 / 72.0, "in"),
        ("1 in = 10 ft", 10.0 / 72.0, "ft"),
        ("1 in = 1 m", 1.0 / 72.0, "m"),
        ("1 pt = 1 pt", 1.0, "pt"),
    )

    def __init__(self, items: list | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Calibrated Measurements")
        self.resize(520, 320)
        self.items: list = list(items or [])
        root = QVBoxLayout(self)

        top = QHBoxLayout()
        self.scale_combo = QComboBox()
        for label, _sc, _unit in self._SCALE_PRESETS:
            self.scale_combo.addItem(label)
        self.btn_remove = QPushButton("Remove Selected")
        self.btn_remove.clicked.connect(self._remove_selected)
        self.btn_export = QPushButton("Export CSV...")
        self.btn_export.clicked.connect(self._export_csv)
        top.addWidget(QLabel("Scale:"))
        top.addWidget(self.scale_combo, stretch=1)
        top.addWidget(self.btn_remove)
        top.addWidget(self.btn_export)
        root.addLayout(top)

        self.meas_list = QListWidget()
        root.addWidget(self.meas_list, stretch=1)
        self.lbl_count = QLabel()
        self.lbl_count.setStyleSheet("font-size: 11px; color: #64748b;")
        root.addWidget(self.lbl_count)
        root.addWidget(_make_ok_cancel_buttons(self.accept, self.reject, "Close"))
        self._refresh()

    def current_scale(self) -> tuple[float, str]:
        idx = max(0, min(len(self._SCALE_PRESETS) - 1, self.scale_combo.currentIndex()))
        _lbl, sc, unit = self._SCALE_PRESETS[idx]
        return sc, unit

    def _refresh(self) -> None:
        from app.core.document_ops import measure_distance, measure_polygon_area, measure_polyline_perimeter

        self.meas_list.clear()
        for it in self.items:
            raw_pidx = getattr(it, "page_idx", 0)
            safe_pidx = 0 if isinstance(raw_pidx, bool) or not isinstance(raw_pidx, int) else max(0, raw_pidx)
            pts = list(getattr(it, "points", []) or [])
            kind = str(getattr(it, "kind", "distance"))
            unit = str(getattr(it, "unit", "in"))
            lbl = str(getattr(it, "label", "") or kind.title())
            try:
                sc = getattr(it, "scale_units_per_pt", 1.0 / 72.0)
                if kind == "area":
                    val = measure_polygon_area(pts, sc)
                    u_str = f"{unit}²"
                elif kind == "perimeter":
                    val = measure_polyline_perimeter(pts, sc, closed=True)
                    u_str = unit
                else:
                    val = measure_distance(pts[0], pts[1], sc) if len(pts) >= 2 else 0.0
                    u_str = unit
                self.meas_list.addItem(f"p.{safe_pidx + 1} • {lbl}: {val:.2f} {u_str}")
            except ValueError:
                self.meas_list.addItem(f"p.{safe_pidx + 1} • {lbl}: (invalid measurement)")
        self.lbl_count.setText(f"{len(self.items)} measurement(s)")
        self.btn_remove.setEnabled(bool(self.items))

    def _remove_selected(self) -> None:
        row = self.meas_list.currentRow()
        if 0 <= row < len(self.items):
            self.items.pop(row)
            self._refresh()

    def csv_text(self) -> str:
        from app.core.document_ops import export_measurements_csv

        return export_measurements_csv(self.items)

    def _export_csv(self) -> None:
        from app.core.document_ops import write_bytes_atomic

        path, _ = QFileDialog.getSaveFileName(self, "Export Measurements CSV", "measurements.csv", "CSV Files (*.csv)")
        if not path:
            return
        write_bytes_atomic(path, self.csv_text().encode("utf-8"))


class ExportImagesDialog(QDialog):
    """Configure DPI, format (PNG/JPEG), page scope, and filename preview for image export."""

    def __init__(
        self,
        total_pages: int,
        current_page_zero: int = 0,
        doc_name: str = "document",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Export Pages as Images")
        self.resize(410, 250)
        safe_total = 1 if isinstance(total_pages, bool) or not isinstance(total_pages, int) else max(1, total_pages)
        safe_cur = 0 if isinstance(current_page_zero, bool) or not isinstance(current_page_zero, int) else current_page_zero
        self._total_pages = safe_total
        self._current_page_zero = max(0, min(self._total_pages - 1, safe_cur))
        self._doc_stem = _clean_pdf_stem(doc_name)
        form = QFormLayout(self)

        self.fmt_combo = QComboBox()
        self.fmt_combo.addItem("PNG (Lossless)", "png")
        self.fmt_combo.addItem("JPEG (Compact)", "jpeg")
        self.dpi_spin = QSpinBox()
        self.dpi_spin.setRange(72, 600)
        self.dpi_spin.setValue(150)
        self.dpi_spin.setSuffix(" dpi")

        self.scope_combo = QComboBox()
        self.scope_combo.addItems(["All Pages", f"Current Page ({self._current_page_zero + 1})", "Custom Range"])
        self.range_input = QLineEdit()
        self.range_input.setPlaceholderText(f"e.g. 1-{self._total_pages}")
        self.range_input.setEnabled(False)
        self.lbl_preview = QLabel()
        self.lbl_preview.setStyleSheet("font-size: 11px; color: #64748b;")

        self.scope_combo.currentIndexChanged.connect(lambda idx: (self.range_input.setEnabled(idx == 2), self._update_preview()))
        self.fmt_combo.currentIndexChanged.connect(self._update_preview)
        self.range_input.textChanged.connect(self._update_preview)

        form.addRow("Format:", self.fmt_combo)
        form.addRow("Resolution:", self.dpi_spin)
        form.addRow("Pages:", self.scope_combo)
        form.addRow("Range:", self.range_input)
        form.addRow("First Output:", self.lbl_preview)
        form.addRow(_make_ok_cancel_buttons(self._validate_and_accept, self.reject, "Export"))
        self._update_preview()

    def selected_format(self) -> str:
        return str(self.fmt_combo.currentData() or "png")

    def target_page_indices(self) -> list[int]:
        idx = self.scope_combo.currentIndex()
        if idx == 1:
            return [self._current_page_zero]
        if idx == 2:
            ranges = parse_page_ranges(self.range_input.text(), self._total_pages)
            out: list[int] = []
            for s, e in ranges:
                out.extend(range(s - 1, e))
            return sorted(set(out))
        return list(range(self._total_pages))

    def _update_preview(self) -> None:
        ext = self.selected_format()
        try:
            pages = self.target_page_indices()
        except ValueError:
            self.lbl_preview.setText("Invalid page range")
            return
        if not pages:
            self.lbl_preview.setText("")
            return
        self.lbl_preview.setText(f"{self._doc_stem}_page_{pages[0] + 1}.{ext} ({len(pages)} file(s))")

    def _validate_and_accept(self) -> None:
        try:
            self.target_page_indices()
        except ValueError as err:
            QMessageBox.warning(self, "Export Images", str(err))
            return
        self.accept()


class DocumentAuditDialog(QDialog):
    """Tabbed inspector for PDF Fonts, Embedded Images (extractable), and Hyperlinks."""

    def __init__(self, pdf_bytes: bytes, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Document Audit (Fonts, Images & Links)")
        self.resize(620, 420)
        from app.core.document_ops import audit_pdf_fonts, list_embedded_images, list_links

        self._pdf_bytes = pdf_bytes
        self._fonts = audit_pdf_fonts(pdf_bytes)
        self._images = list_embedded_images(pdf_bytes)
        self._links = list_links(pdf_bytes)
        self.jump_page_idx: int | None = None

        root = QVBoxLayout(self)
        self.tabs = QTabWidget()

        # Tab 1: Fonts
        fonts_w = QWidget()
        fl = QVBoxLayout(fonts_w)
        self.font_list = QListWidget()
        for f in self._fonts:
            emb = "Embedded" if f["embedded"] else "Not embedded"
            sub = " • Subset" if f["subset"] else ""
            pages = ", ".join(str(p + 1) for p in f["pages"][:8])
            if len(f["pages"]) > 8:
                pages += "…"
            self.font_list.addItem(f"{f['name']} ({f['type']}, {emb}{sub}) — p.{pages}")
        if not self._fonts:
            it = QListWidgetItem("No fonts found")
            it.setFlags(Qt.NoItemFlags)
            self.font_list.addItem(it)
        fl.addWidget(self.font_list)
        self.tabs.addTab(fonts_w, f"Fonts ({len(self._fonts)})")

        # Tab 2: Embedded Images
        imgs_w = QWidget()
        il = QVBoxLayout(imgs_w)
        self.image_list = QListWidget()
        for im in self._images:
            kb = im["bytes"] / 1024.0
            pages = ", ".join(str(p + 1) for p in im["pages"][:8])
            if len(im["pages"]) > 8:
                pages += "…"
            self.image_list.addItem(
                f"xref {im['xref']} — {im['width']}×{im['height']} px • {im['ext'] or 'img'} • {kb:.1f} KB — p.{pages}"
            )
        if not self._images:
            it = QListWidgetItem("No embedded images found")
            it.setFlags(Qt.NoItemFlags)
            self.image_list.addItem(it)
        il.addWidget(self.image_list, stretch=1)
        self.btn_extract_images = QPushButton("Extract All Images to Folder...")
        self.btn_extract_images.setEnabled(bool(self._images))
        self.btn_extract_images.clicked.connect(self._extract_images)
        il.addWidget(self.btn_extract_images)
        self.tabs.addTab(imgs_w, f"Images ({len(self._images)})")

        # Tab 3: Links
        links_w = QWidget()
        ll = QVBoxLayout(links_w)
        self.link_list = QListWidget()
        for lk in self._links:
            dest = lk["uri"] if lk["kind"] == "uri" else (f"Page {lk['target_page'] + 1}" if lk["target_page"] is not None else lk["kind"])
            it = QListWidgetItem(f"p.{lk['page_idx'] + 1} [{lk['kind'].upper()}] → {dest}")
            it.setData(Qt.UserRole, lk["page_idx"])
            self.link_list.addItem(it)
        if not self._links:
            it = QListWidgetItem("No links found")
            it.setFlags(Qt.NoItemFlags)
            self.link_list.addItem(it)
        else:
            self.link_list.setCurrentRow(0)
        ll.addWidget(self.link_list)
        self.tabs.addTab(links_w, f"Links ({len(self._links)})")

        root.addWidget(self.tabs, stretch=1)
        root.addWidget(_make_ok_cancel_buttons(self._on_jump, self.reject, "Jump to Link Page"))

    def _extract_images(self) -> None:
        from app.core.document_ops import extract_embedded_images, write_bytes_atomic

        out_dir = QFileDialog.getExistingDirectory(self, "Choose Folder for Extracted Images")
        if not out_dir:
            return
        try:
            extracted = extract_embedded_images(self._pdf_bytes, as_png=False)
            for fname, data in extracted:
                write_bytes_atomic(os.path.join(out_dir, fname), data)
        except OSError as err:
            QMessageBox.warning(self, "Extract Images", f"Could not write extracted images:\n{err}")
            return
        QMessageBox.information(self, "Extract Images", f"Extracted {len(extracted)} image(s) to:\n{out_dir}")

    def _on_jump(self) -> None:
        if self.tabs.currentIndex() == 2:
            it = self.link_list.currentItem()
            if it is not None and it.flags() != Qt.NoItemFlags and it.data(Qt.UserRole) is not None:
                self.jump_page_idx = int(it.data(Qt.UserRole))
        self.accept()


class AnnotationSummaryDialog(QDialog):
    """Preview all PDF annotations with type breakdown and atomic Markdown/CSV export."""

    def __init__(self, pdf_bytes: bytes, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Annotations Summary")
        self.resize(580, 400)
        from app.core.document_ops import export_annotations_summary

        self._pdf_bytes = pdf_bytes
        records = export_annotations_summary(pdf_bytes, fmt="list")
        assert isinstance(records, list)
        self._records = records

        root = QVBoxLayout(self)
        top = QHBoxLayout()
        counts: dict[str, int] = {}
        for r in self._records:
            counts[r["type"]] = counts.get(r["type"], 0) + 1
        summary = ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())) or "None"
        self.lbl_summary = QLabel(f"{len(self._records)} annotation(s) — {summary}")
        self.fmt_combo = QComboBox()
        self.fmt_combo.addItem("Markdown (.md)", "markdown")
        self.fmt_combo.addItem("CSV (.csv)", "csv")
        self.fmt_combo.addItem("JSON (.json)", "json")
        self.fmt_combo.currentIndexChanged.connect(self._refresh_preview)
        top.addWidget(self.lbl_summary, stretch=1)
        top.addWidget(self.fmt_combo)
        root.addLayout(top)

        self.preview_edit = QTextEdit()
        self.preview_edit.setReadOnly(True)
        root.addWidget(self.preview_edit, stretch=1)

        btn_row = QHBoxLayout()
        self.btn_export = QPushButton("Export Summary...")
        self.btn_export.clicked.connect(self._export_summary)
        btn_row.addWidget(self.btn_export)
        btn_row.addStretch(1)
        btn_row.addWidget(_make_ok_cancel_buttons(self.accept, self.reject, "Close"))
        root.addLayout(btn_row)
        self._refresh_preview()

    def current_format(self) -> str:
        return str(self.fmt_combo.currentData() or "markdown")

    def summary_text(self) -> str:
        from app.core.document_ops import export_annotations_summary

        return str(export_annotations_summary(self._pdf_bytes, fmt=self.current_format()))

    def _refresh_preview(self) -> None:
        self.preview_edit.setPlainText(self.summary_text())

    def _export_summary(self) -> None:
        from app.core.document_ops import write_bytes_atomic

        fmt = self.current_format()
        ext = "md" if fmt == "markdown" else fmt
        filt_map = {
            "markdown": "Markdown Files (*.md)",
            "csv": "CSV Files (*.csv)",
            "json": "JSON Files (*.json)",
        }
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Annotations Summary",
            f"annotations_summary.{ext}",
            filt_map.get(fmt, f"*.{ext}"),
        )
        if not path:
            return
        try:
            write_bytes_atomic(path, self.summary_text().encode("utf-8"))
        except OSError as err:
            QMessageBox.warning(self, "Export Annotations Summary", f"Could not save summary:\n{err}")


class PreflightDialog(QDialog):
    """Display document preflight pass/warn checks, word/reading-time stats, and exportable report."""

    def __init__(self, pdf_bytes: bytes, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Document Preflight & Statistics")
        self.resize(560, 420)
        from app.core.document_ops import compute_document_stats, compute_pdf_fingerprint, run_pdf_preflight

        self._preflight = run_pdf_preflight(pdf_bytes)
        self._stats = compute_document_stats(pdf_bytes)
        self._fingerprint = compute_pdf_fingerprint(pdf_bytes)

        root = QVBoxLayout(self)
        s = self._stats
        fp = self._fingerprint
        self.lbl_stats = QLabel(
            f"Pages: {s['page_count']} • Words: {s['words']} • Characters: {s['characters']} "
            f"• Reading time: {s['reading_time_minutes']} min • Fonts: {s['fonts']} • Images: {s['images']}\n"
            f"PDF {fp['version'] or '?'} • SHA-256: {fp['sha256_short']} • Size: {fp['bytes']} B"
        )
        self.lbl_stats.setWordWrap(True)
        root.addWidget(self.lbl_stats)

        self.check_list = QListWidget()
        for ch in self._preflight["checks"]:
            badge = "PASS" if ch["status"] == "pass" else "WARN"
            self.check_list.addItem(f"[{badge}] {ch['id'].replace('_', ' ').title()} — {ch['message']}")
        root.addWidget(self.check_list, stretch=1)

        self.lbl_summary = QLabel(f"{self._preflight['warnings']} warning(s) across {len(self._preflight['checks'])} check(s)")
        self.lbl_summary.setStyleSheet("font-size: 11px; color: #64748b;")
        root.addWidget(self.lbl_summary)

        btn_row = QHBoxLayout()
        self.btn_export_json = QPushButton("Export Report (JSON)...")
        self.btn_export_json.clicked.connect(lambda: self._export_report("json"))
        self.btn_export_md = QPushButton("Export Report (Markdown)...")
        self.btn_export_md.clicked.connect(lambda: self._export_report("markdown"))
        btn_row.addWidget(self.btn_export_json)
        btn_row.addWidget(self.btn_export_md)
        btn_row.addStretch(1)
        btn_row.addWidget(_make_ok_cancel_buttons(self.accept, self.reject, "Close"))
        root.addLayout(btn_row)

    def report_text(self, fmt: str = "json") -> str:
        if fmt == "markdown":
            lines = ["# Document Preflight & Statistics", ""]
            s = self._stats
            fp = self._fingerprint
            lines.append(
                f"- **Pages:** {s['page_count']}  \n- **Words:** {s['words']}  \n"
                f"- **Characters:** {s['characters']}  \n- **Reading time:** {s['reading_time_minutes']} min  \n"
                f"- **PDF Version:** {fp['version'] or '?'}  \n- **SHA-256:** `{fp['sha256']}`"
            )
            lines.append("")
            lines.append("## Checks")
            for ch in self._preflight["checks"]:
                lines.append(f"- **[{ch['status'].upper()}] {ch['id']}:** {ch['message']}")
            return "\n".join(lines) + "\n"
        return json.dumps(
            {"fingerprint": self._fingerprint, "preflight": self._preflight, "stats": self._stats},
            indent=2,
        )

    def _export_report(self, fmt: str) -> None:
        from app.core.document_ops import write_bytes_atomic

        ext = "md" if fmt == "markdown" else "json"
        filt = "Markdown Files (*.md)" if ext == "md" else "JSON Files (*.json)"
        path, _ = QFileDialog.getSaveFileName(self, "Export Preflight Report", f"preflight_report.{ext}", filt)
        if not path:
            return
        try:
            write_bytes_atomic(path, self.report_text(fmt).encode("utf-8"))
        except OSError as err:
            QMessageBox.warning(self, "Export Preflight Report", f"Could not save report:\n{err}")


class InterleaveDialog(QDialog):
    """Pick odd-page and even-page PDFs (with optional reverse-even) and interleave them."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Interleave / Alternate Merge PDFs")
        self.resize(480, 210)
        self.merged_bytes: bytes | None = None
        form = QFormLayout(self)

        odd_row = QHBoxLayout()
        self.odd_input = QLineEdit()
        self.odd_input.setPlaceholderText("Odd pages PDF (1, 3, 5...)")
        btn_odd = QPushButton("Browse...")
        btn_odd.clicked.connect(lambda: self._pick_pdf(self.odd_input))
        odd_row.addWidget(self.odd_input, stretch=1)
        odd_row.addWidget(btn_odd)

        even_row = QHBoxLayout()
        self.even_input = QLineEdit()
        self.even_input.setPlaceholderText("Even pages PDF (2, 4, 6...)")
        btn_even = QPushButton("Browse...")
        btn_even.clicked.connect(lambda: self._pick_pdf(self.even_input))
        even_row.addWidget(self.even_input, stretch=1)
        even_row.addWidget(btn_even)

        self.chk_reverse_even = QCheckBox("Reverse even pages order (duplex scanner rear pass)")

        form.addRow("Odd PDF:", odd_row)
        form.addRow("Even PDF:", even_row)
        form.addRow(self.chk_reverse_even)
        form.addRow(_make_ok_cancel_buttons(self._run_interleave, self.reject, "Interleave"))

    def _pick_pdf(self, target: QLineEdit) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select PDF File", "", "PDF Files (*.pdf)")
        if path:
            target.setText(path)

    def _run_interleave(self) -> None:
        from app.core.document_ops import interleave_pdfs

        odd_path = self.odd_input.text().strip()
        even_path = self.even_input.text().strip()
        if not odd_path or not even_path:
            QMessageBox.warning(self, "Interleave PDFs", "Please select both an odd-page PDF and an even-page PDF.")
            return
        try:
            with open(odd_path, "rb") as f:
                odd_b = f.read()
            with open(even_path, "rb") as f:
                even_b = f.read()
            self.merged_bytes = interleave_pdfs(
                odd_b, even_b, reverse_even=self.chk_reverse_even.isChecked()
            )
        except Exception as err:
            QMessageBox.warning(self, "Interleave PDFs", f"Could not interleave PDFs:\n{err}")
            return
        self.accept()


class PageLabelsDialog(QDialog):
    """Configure PDF /PageLabels rules (start page, numbering style, prefix, first number) with preview."""

    def __init__(self, pdf_bytes: bytes, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Page Labels Editor")
        self.resize(440, 290)
        from app.core.document_ops import get_page_labels

        self._pdf_bytes = pdf_bytes
        self._current_labels = get_page_labels(pdf_bytes)
        self._total = max(1, len(self._current_labels))
        self.modified_bytes: bytes | None = None
        form = QFormLayout(self)

        self.lbl_current = QLabel(", ".join(self._current_labels[:10]) + ("…" if len(self._current_labels) > 10 else ""))
        self.lbl_current.setWordWrap(True)
        self.start_spin = QSpinBox()
        self.start_spin.setRange(1, self._total)
        self.style_combo = QComboBox()
        self.style_combo.addItem("Decimal (1, 2, 3)", "D")
        self.style_combo.addItem("Lower Roman (i, ii, iii)", "r")
        self.style_combo.addItem("Upper Roman (I, II, III)", "R")
        self.style_combo.addItem("Lower Alpha (a, b, c)", "a")
        self.style_combo.addItem("Upper Alpha (A, B, C)", "A")
        self.style_combo.addItem("Prefix Only", "")
        self.prefix_input = QLineEdit()
        self.prefix_input.setPlaceholderText("Optional prefix (e.g. A-)")
        self.first_spin = QSpinBox()
        self.first_spin.setRange(1, 9999)
        self.first_spin.setValue(1)

        form.addRow("Current Labels:", self.lbl_current)
        form.addRow("Apply From Page:", self.start_spin)
        form.addRow("Style:", self.style_combo)
        form.addRow("Prefix:", self.prefix_input)
        form.addRow("Starting Number:", self.first_spin)
        form.addRow(_make_ok_cancel_buttons(self._apply_labels, self.reject, "Apply Labels"))

    def _apply_labels(self) -> None:
        from app.core.document_ops import get_page_label_rules, set_page_labels

        start_idx = self.start_spin.value() - 1
        existing = [r for r in get_page_label_rules(self._pdf_bytes) if r["startpage"] < start_idx]
        rules: list[dict] = list(existing)
        if start_idx > 0 and not any(r["startpage"] == 0 for r in rules):
            rules.insert(0, {"startpage": 0, "style": "D", "prefix": "", "firstpagenum": 1})
        rules.append(
            {
                "startpage": start_idx,
                "style": str(self.style_combo.currentData() if self.style_combo.currentData() is not None else "D"),
                "prefix": self.prefix_input.text(),
                "firstpagenum": self.first_spin.value(),
            }
        )
        try:
            self.modified_bytes = set_page_labels(self._pdf_bytes, rules)
        except ValueError as err:
            QMessageBox.warning(self, "Page Labels", str(err))
            return
        self.accept()


class CornerStampDialog(QDialog):
    """Stamp custom text/token labels ({page}, {total}) into page corners."""

    def __init__(self, pdf_bytes: bytes, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Corner / Margin Text Stamp")
        self.resize(420, 250)
        self._pdf_bytes = pdf_bytes
        self.modified_bytes: bytes | None = None
        form = QFormLayout(self)

        self.text_input = QLineEdit("Page {page} of {total}")
        self.pos_combo = QComboBox()
        self.pos_combo.addItems(["top-right", "top-left", "bottom-right", "bottom-left"])
        self.size_spin = QSpinBox()
        self.size_spin.setRange(6, 72)
        self.size_spin.setValue(10)
        self.size_spin.setSuffix(" pt")
        self.color_input = QLineEdit("#334155")

        form.addRow("Stamp Text:", self.text_input)
        form.addRow("Position:", self.pos_combo)
        form.addRow("Font Size:", self.size_spin)
        form.addRow("Color (Hex):", self.color_input)
        form.addRow(_make_ok_cancel_buttons(self._apply_stamp, self.reject, "Apply Stamp"))

    def _apply_stamp(self) -> None:
        from app.core.document_ops import stamp_pages_text

        col_txt = self.color_input.text().strip()
        qcol = QColor(col_txt)
        if not qcol.isValid():
            QMessageBox.warning(self, "Corner Stamp", f"Invalid color value: {col_txt!r}. Use a hex color like #334155.")
            return
        try:
            self.modified_bytes = stamp_pages_text(
                self._pdf_bytes,
                self.text_input.text(),
                position=self.pos_combo.currentText(),
                font_size=float(self.size_spin.value()),
                color_hex=qcol.name(),
            )
        except ValueError as err:
            QMessageBox.warning(self, "Corner Stamp", str(err))
            return
        self.accept()


class ExtractPagesDialog(QDialog):
    """Select page ranges (e.g. '1-2, 4') and extract them into a new PDF buffer."""

    def __init__(self, pdf_bytes: bytes, total_pages: int, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Extract Pages")
        self.resize(390, 170)
        self._pdf_bytes = pdf_bytes
        self._total = 1 if isinstance(total_pages, bool) or not isinstance(total_pages, int) else max(1, total_pages)
        self.extracted_bytes: bytes | None = None
        form = QFormLayout(self)

        self.range_input = QLineEdit(f"1-{self._total}")
        self.lbl_preview = QLabel(f"{self._total} page(s) selected")
        self.lbl_preview.setStyleSheet("font-size: 11px; color: #64748b;")
        self.range_input.textChanged.connect(self._update_preview)

        form.addRow(f"Page Ranges (1–{self._total}):", self.range_input)
        form.addRow("Selection:", self.lbl_preview)
        form.addRow(_make_ok_cancel_buttons(self._do_extract, self.reject, "Extract"))

    def _selected_indices(self) -> list[int]:
        ranges = parse_page_ranges(self.range_input.text(), self._total)
        out: list[int] = []
        for s, e in ranges:
            out.extend(range(s - 1, e))
        return out

    def _update_preview(self) -> None:
        try:
            idxs = self._selected_indices()
        except ValueError:
            self.lbl_preview.setText("Invalid page range")
            return
        self.lbl_preview.setText(f"{len(idxs)} page(s) selected")

    def _do_extract(self) -> None:
        from app.core.document_ops import extract_pdf_pages

        try:
            idxs = self._selected_indices()
            self.extracted_bytes = extract_pdf_pages(self._pdf_bytes, idxs)
        except ValueError as err:
            QMessageBox.warning(self, "Extract Pages", str(err))
            return
        self.accept()


class AddMarginsDialog(QDialog):
    """Add white padding margins (pt) around all pages while preserving vector content."""

    def __init__(self, pdf_bytes: bytes, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Add Page Margins / Padding")
        self.resize(360, 220)
        self._pdf_bytes = pdf_bytes
        self.modified_bytes: bytes | None = None
        form = QFormLayout(self)

        self.left_spin = QSpinBox()
        self.top_spin = QSpinBox()
        self.right_spin = QSpinBox()
        self.bottom_spin = QSpinBox()
        for sb in (self.left_spin, self.top_spin, self.right_spin, self.bottom_spin):
            sb.setRange(0, 300)
            sb.setValue(18)
            sb.setSuffix(" pt")

        form.addRow("Left:", self.left_spin)
        form.addRow("Top:", self.top_spin)
        form.addRow("Right:", self.right_spin)
        form.addRow("Bottom:", self.bottom_spin)
        form.addRow(_make_ok_cancel_buttons(self._apply_margins, self.reject, "Add Margins"))

    def _apply_margins(self) -> None:
        from app.core.document_ops import add_page_margins

        try:
            self.modified_bytes = add_page_margins(
                self._pdf_bytes,
                left=float(self.left_spin.value()),
                top=float(self.top_spin.value()),
                right=float(self.right_spin.value()),
                bottom=float(self.bottom_spin.value()),
            )
        except ValueError as err:
            QMessageBox.warning(self, "Add Page Margins", str(err))
            return
        self.accept()


class PageInfoDialog(QDialog):
    """Tabbed dialog showing per-page geometry/orientation and top keyword frequencies."""

    def __init__(self, pdf_bytes: bytes, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Page Dimensions & Keywords")
        self.resize(560, 400)
        from app.core.document_ops import compute_keyword_counts, get_page_dimensions_report

        self._dims = get_page_dimensions_report(pdf_bytes)
        self._keywords = compute_keyword_counts(pdf_bytes, top_n=30)

        root = QVBoxLayout(self)
        self.tabs = QTabWidget()

        dims_w = QWidget()
        dl = QVBoxLayout(dims_w)
        self.dims_list = QListWidget()
        for r in self._dims:
            self.dims_list.addItem(
                f"Page {r['page']} ({r['label']}) — {r['width_pt']}×{r['height_pt']} pt "
                f"({r['width_in']}×{r['height_in']} in / {r['width_mm']}×{r['height_mm']} mm) "
                f"• {r['orientation']} • {r['rotation']}°"
            )
        dl.addWidget(self.dims_list)
        self.tabs.addTab(dims_w, f"Pages ({len(self._dims)})")

        kw_w = QWidget()
        kl = QVBoxLayout(kw_w)
        self.kw_list = QListWidget()
        for kw in self._keywords:
            self.kw_list.addItem(f"{kw['word']} — {kw['count']}")
        if not self._keywords:
            it = QListWidgetItem("No keywords extracted")
            it.setFlags(Qt.NoItemFlags)
            self.kw_list.addItem(it)
        kl.addWidget(self.kw_list)
        self.tabs.addTab(kw_w, f"Keywords ({len(self._keywords)})")

        root.addWidget(self.tabs, stretch=1)
        btn_row = QHBoxLayout()
        self.btn_export = QPushButton("Export JSON...")
        self.btn_export.clicked.connect(self._export_json)
        btn_row.addWidget(self.btn_export)
        btn_row.addStretch(1)
        btn_row.addWidget(_make_ok_cancel_buttons(self.accept, self.reject, "Close"))
        root.addLayout(btn_row)

    def _export_json(self) -> None:
        from app.core.document_ops import write_bytes_atomic

        path, _ = QFileDialog.getSaveFileName(self, "Export Page Info JSON", "page_info.json", "JSON Files (*.json)")
        if not path:
            return
        try:
            payload = json.dumps({"pages": self._dims, "keywords": self._keywords}, indent=2)
            write_bytes_atomic(path, payload.encode("utf-8"))
        except OSError as err:
            QMessageBox.warning(self, "Export Page Info", f"Could not save report:\n{err}")
