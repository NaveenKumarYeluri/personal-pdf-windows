"""Floating rich-text formatting toolbar attached above active text editors."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QPushButton,
    QSpinBox,
    QWidget,
)

from app.core.fonts import available_ui_fonts


class FloatingFormatBar(QFrame):
    """Floating Word-style toolbar for active in-place text edits and text boxes."""

    fontChanged = Signal(str)
    sizeChanged = Signal(int)
    boldToggled = Signal(bool)
    italicToggled = Signal(bool)
    underlineToggled = Signal(bool)
    strikeToggled = Signal(bool)
    alignChanged = Signal(str)
    colorChanged = Signal(str)
    clearFormattingRequested = Signal()
    reflowToggled = Signal(bool)
    revertRequested = Signal()
    doneRequested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("FloatingFormatBar")
        self.setWindowFlags(Qt.Widget)
        self._syncing = False
        self._current_color = "#000000"

        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(2)

        self.font_combo = QComboBox()
        self.font_combo.addItems(available_ui_fonts())
        self.font_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.font_combo.setMinimumContentsLength(8)
        self.font_combo.setMaxVisibleItems(10)
        self.font_combo.setFixedSize(112, 24)
        self.font_combo.view().setMinimumWidth(195)
        self.font_combo.setFocusPolicy(Qt.NoFocus)
        self.font_combo.currentTextChanged.connect(self._on_font)
        layout.addWidget(self.font_combo)

        self.size_spin = QSpinBox()
        self.size_spin.setRange(6, 96)
        self.size_spin.setValue(12)
        self.size_spin.setSuffix("pt")
        self.size_spin.setFixedSize(50, 24)
        self.size_spin.setFocusPolicy(Qt.ClickFocus)
        self.size_spin.valueChanged.connect(self._on_size)
        layout.addWidget(self.size_spin)

        layout.addWidget(self._make_separator())

        self.btn_bold = self._make_toggle("B", "Bold (Ctrl+B)")
        self.btn_bold.setStyleSheet("font-weight:bold;")
        self.btn_bold.clicked.connect(lambda chk: not self._syncing and self.boldToggled.emit(chk))
        layout.addWidget(self.btn_bold)

        self.btn_italic = self._make_toggle("I", "Italic (Ctrl+I)")
        self.btn_italic.setStyleSheet("font-style:italic;")
        self.btn_italic.clicked.connect(lambda chk: not self._syncing and self.italicToggled.emit(chk))
        layout.addWidget(self.btn_italic)

        self.btn_underline = self._make_toggle("U", "Underline (Ctrl+U)")
        self.btn_underline.setStyleSheet("text-decoration:underline;")
        self.btn_underline.clicked.connect(lambda chk: not self._syncing and self.underlineToggled.emit(chk))
        layout.addWidget(self.btn_underline)

        self.btn_strike = self._make_toggle("S", "Strikethrough")
        self.btn_strike.setStyleSheet("text-decoration:line-through;")
        self.btn_strike.clicked.connect(lambda chk: not self._syncing and self.strikeToggled.emit(chk))
        layout.addWidget(self.btn_strike)

        self.btn_color = QPushButton("A")
        self.btn_color.setFixedSize(22, 24)
        self.btn_color.setToolTip("Text Color")
        self.btn_color.setFocusPolicy(Qt.NoFocus)
        self.btn_color.clicked.connect(self._pick_color)
        layout.addWidget(self.btn_color)

        self.btn_clear = self._make_action("Tₓ", "Clear Formatting", self.clearFormattingRequested.emit, width=22)
        layout.addWidget(self.btn_clear)

        layout.addWidget(self._make_separator())

        self.btn_align_l = self._make_toggle("L", "Align Left")
        self.btn_align_l.clicked.connect(lambda: self.alignChanged.emit("left"))
        self.btn_align_c = self._make_toggle("C", "Align Center")
        self.btn_align_c.clicked.connect(lambda: self.alignChanged.emit("center"))
        self.btn_align_r = self._make_toggle("R", "Align Right")
        self.btn_align_r.clicked.connect(lambda: self.alignChanged.emit("right"))
        layout.addWidget(self.btn_align_l)
        layout.addWidget(self.btn_align_c)
        layout.addWidget(self.btn_align_r)

        self._sep_reflow = self._make_separator()
        layout.addWidget(self._sep_reflow)

        self.chk_reflow = QCheckBox("Reflow")
        self.chk_reflow.setChecked(True)
        self.chk_reflow.setToolTip("Automatically shift lower paragraphs down and cascade across pages")
        self.chk_reflow.setFocusPolicy(Qt.NoFocus)
        self.chk_reflow.toggled.connect(lambda v: not self._syncing and self.reflowToggled.emit(v))
        layout.addWidget(self.chk_reflow)

        layout.addWidget(self._make_separator())

        self.btn_revert = self._make_action("↩", "Revert Edit (Esc)", self.revertRequested.emit)
        self.btn_done = self._make_action("✓", "Commit Edit (Ctrl+Enter)", self.doneRequested.emit)
        self.btn_done.setStyleSheet("color:#16a34a; font-weight:700;")
        layout.addWidget(self.btn_revert)
        layout.addWidget(self.btn_done)

        self.adjustSize()
        self.hide()

    def _make_separator(self) -> QFrame:
        sep = QFrame(self)
        sep.setFixedSize(1, 16)
        sep.setStyleSheet("background-color:#e2e8f0; border:none;")
        return sep

    def set_reflow_visible(self, visible: bool) -> None:
        self._sep_reflow.setVisible(visible)
        self.chk_reflow.setVisible(visible)
        self.adjustSize()

    def _make_toggle(self, text: str, tip: str, width: int = 22) -> QPushButton:
        btn = QPushButton(text)
        btn.setCheckable(True)
        btn.setFixedSize(width, 24)
        btn.setToolTip(tip)
        btn.setFocusPolicy(Qt.NoFocus)
        return btn

    def _make_action(self, text: str, tip: str, slot, width: int = 22) -> QPushButton:
        btn = QPushButton(text)
        btn.setFixedSize(width, 24)
        btn.setToolTip(tip)
        btn.setFocusPolicy(Qt.NoFocus)
        btn.clicked.connect(slot)
        return btn

    def _on_font(self, font_name: str) -> None:
        if not self._syncing and font_name:
            self.fontChanged.emit(font_name)

    def _on_size(self, val: int) -> None:
        if not self._syncing:
            self.sizeChanged.emit(val)

    def _pick_color(self) -> None:
        initial = QColor(self._current_color or "#000000")
        if not initial.isValid():
            initial = QColor("#000000")
        col = QColorDialog.getColor(initial, self, "Select Text Color")
        if col.isValid():
            self.set_color_preview(col.name())
            self.colorChanged.emit(col.name())

    def set_color_preview(self, color_hex: str) -> None:
        raw = color_hex if isinstance(color_hex, str) and color_hex.strip() else "#000000"
        col = QColor(raw)
        if not col.isValid():
            col = QColor("#000000")
        self._current_color = col.name()
        lum = 0.299 * col.red() + 0.587 * col.green() + 0.114 * col.blue()
        bg_rule = "background-color:#334155; " if lum > 195 else ""
        self.btn_color.setStyleSheet(
            f"font-weight:700; {bg_rule}color:{self._current_color}; border-bottom: 3px solid {self._current_color};"
        )

    def sync_from_state(
        self,
        font_family: str,
        size_pt: int,
        bold: bool,
        italic: bool,
        underline: bool,
        strike: bool,
        color_hex: str,
        reflow_enabled: bool = True,
        align: str = "left",
    ) -> None:
        import math

        self._syncing = True
        try:
            if isinstance(font_family, str) and font_family:
                idx = self.font_combo.findText(font_family, Qt.MatchFixedString)
                if idx >= 0:
                    self.font_combo.setCurrentIndex(idx)
            if isinstance(size_pt, bool) or not isinstance(size_pt, (int, float)) or not math.isfinite(float(size_pt)):
                safe_pt = 12
            else:
                safe_pt = max(6, min(96, int(round(float(size_pt)))))
            self.size_spin.setValue(safe_pt)
            self.btn_bold.setChecked(bool(bold))
            self.btn_italic.setChecked(bool(italic))
            self.btn_underline.setChecked(bool(underline))
            self.btn_strike.setChecked(bool(strike))
            al = align.strip().lower() if isinstance(align, str) else "left"
            self.btn_align_l.setChecked(al not in ("center", "right"))
            self.btn_align_c.setChecked(al == "center")
            self.btn_align_r.setChecked(al == "right")
            self.set_color_preview(color_hex)
            self.chk_reflow.setChecked(bool(reflow_enabled))
        finally:
            self._syncing = False
