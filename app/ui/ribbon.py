"""Modern Adobe Acrobat-inspired space-saving Unified Top Bar, Left Tools Rail, and Contextual Strip."""

from __future__ import annotations

import math

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QIcon, QIntValidator, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QColorDialog,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSpinBox,
    QTabBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.core.fonts import available_ui_fonts
from app.core.models import (
    FloatingTextBox,
    InkStroke,
    RedactionBox,
    ShapeItem,
    StampItem,
    StickyNote,
    TextMarkup,
    WhiteoutBox,
)
from app.ui.icons import make_icon
from app.ui.theme import ACCENT_PRESETS


def _safe_qcolor(color_hex: str, fallback: str = "#000000") -> QColor:
    if isinstance(color_hex, str) and color_hex.strip():
        col = QColor(color_hex.strip())
        if col.isValid():
            return col
    fb = QColor(fallback)
    return fb if fb.isValid() else QColor("#000000")


def _make_swatch_icon(color_hex: str, size: int = 12) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setPen(QColor("#64748b"))
    p.setBrush(_safe_qcolor(color_hex))
    p.drawRoundedRect(1, 1, size - 2, size - 2, 2.5, 2.5)
    p.end()
    return QIcon(pm)


def _normalize_angle_deg(deg: float) -> int:
    if isinstance(deg, bool):
        return 0
    try:
        num = float(deg)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(num):
        return 0
    if abs(num - 180.0) < 1e-6:
        return 180
    if abs(num + 180.0) < 1e-6:
        return -180
    val = int(round(((num + 180.0) % 360.0) - 180.0))
    return 180 if val == -180 and num > 0 else val


class SelectionPropertiesBar(QFrame):
    """Contextual inspector strip shown whenever an overlay or annotation is selected."""

    propertyChanged = Signal(str, object)
    editTextRequested = Signal()
    propertiesRequested = Signal()
    zOrderRequested = Signal(str)
    deleteRequested = Signal()
    clearSelectionRequested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("SelectionBar")
        self.setFixedHeight(38)
        self._syncing = False
        self._current_color = "#dc2626"

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 2, 8, 2)
        lay.setSpacing(4)

        self.lbl_badge = QLabel("Selected")
        self.lbl_badge.setObjectName("SelectionBadge")
        lay.addWidget(self.lbl_badge)

        self.btn_text = QPushButton("Text...")
        self.btn_text.setObjectName("PillBtn")
        self.btn_text.setToolTip("Edit Selected Text")
        self.btn_text.clicked.connect(self.editTextRequested.emit)
        lay.addWidget(self.btn_text)

        self.font_wrap, self.font_combo = self._labeled_combo("Font", available_ui_fonts(), width=124)
        self.font_combo.setMaxVisibleItems(16)
        self.font_combo.setToolTip("Font Family")
        self.font_combo.currentTextChanged.connect(
            lambda txt: not self._syncing and txt and self.propertyChanged.emit("font_family", txt)
        )
        lay.addWidget(self.font_wrap)

        self.size_wrap, self.size_spin = self._labeled_spin("Size", 8, 160, " pt", step=2, width=58)
        self.size_spin.setToolTip("Font Size (pt)")
        self.size_spin.valueChanged.connect(
            lambda val: not self._syncing and self.propertyChanged.emit("font_size", float(val))
        )
        lay.addWidget(self.size_wrap)

        self.stroke_wrap, self.stroke_spin = self._labeled_spin("Width", 1, 24, " pt", step=1, width=56)
        self.stroke_spin.setToolTip("Stroke Width (pt)")
        self.stroke_spin.valueChanged.connect(
            lambda val: not self._syncing and self.propertyChanged.emit("stroke_width", float(val))
        )
        lay.addWidget(self.stroke_wrap)

        self.color_wrap = QWidget(self)
        cw_l = QHBoxLayout(self.color_wrap)
        cw_l.setContentsMargins(0, 0, 0, 0)
        cw_l.setSpacing(2)
        self.btn_color = QPushButton("#DC2626")
        self.btn_color.setObjectName("PillBtn")
        self.btn_color.setToolTip("Change Selected Item Color")
        self.btn_color.clicked.connect(self._pick_color)
        cw_l.addWidget(self.btn_color)
        lay.addWidget(self.color_wrap)

        self.opacity_wrap, self.opacity_spin = self._labeled_spin("Opacity", 5, 100, "%", step=5, width=58)
        self.opacity_spin.setToolTip("Opacity (%)")
        self.opacity_spin.valueChanged.connect(
            lambda val: not self._syncing and self.propertyChanged.emit("opacity", round(val / 100.0, 4))
        )
        lay.addWidget(self.opacity_wrap)

        self.angle_wrap, self.angle_spin = self._labeled_spin("Rotate", -180, 180, "°", step=5, width=62)
        self.angle_spin.setToolTip("Rotation Angle (-180° to 180°)")
        self.angle_spin.valueChanged.connect(
            lambda val: not self._syncing and self.propertyChanged.emit("rotation", float(val))
        )
        self.btn_rot90 = QPushButton("90°")
        self.btn_rot90.setObjectName("PillBtn")
        self.btn_rot90.setToolTip("Rotate 90° Clockwise")
        self.btn_rot90.clicked.connect(self._rotate_90_cw)
        self.angle_wrap.layout().addWidget(self.btn_rot90)
        lay.addWidget(self.angle_wrap)

        self.order_wrap = QWidget(self)
        ow_l = QHBoxLayout(self.order_wrap)
        ow_l.setContentsMargins(0, 0, 0, 0)
        ow_l.setSpacing(3)
        self.btn_front = QPushButton("Front")
        self.btn_front.setObjectName("PillBtn")
        self.btn_front.setToolTip("Bring to Front")
        self.btn_front.clicked.connect(lambda: self.zOrderRequested.emit("front"))
        self.btn_back = QPushButton("Back")
        self.btn_back.setObjectName("PillBtn")
        self.btn_back.setToolTip("Send to Back")
        self.btn_back.clicked.connect(lambda: self.zOrderRequested.emit("back"))
        ow_l.addWidget(self.btn_front)
        ow_l.addWidget(self.btn_back)
        lay.addWidget(self.order_wrap)

        self.btn_lock = QPushButton("Lock")
        self.btn_lock.setObjectName("PillBtn")
        self.btn_lock.setCheckable(True)
        self.btn_lock.setToolTip("Lock / Unlock Position and Properties")
        self.btn_lock.toggled.connect(
            lambda chk: not self._syncing and self.propertyChanged.emit("locked", bool(chk))
        )
        lay.addWidget(self.btn_lock)

        self.btn_props = QPushButton("Props...")
        self.btn_props.setObjectName("PillBtn")
        self.btn_props.setToolTip("Open Full Properties Dialog (Position & Exact Dimensions)")
        self.btn_props.clicked.connect(self.propertiesRequested.emit)
        lay.addWidget(self.btn_props)

        self.btn_delete = QPushButton("Delete")
        self.btn_delete.setObjectName("DangerBtn")
        self.btn_delete.setToolTip("Delete Selected Item (Del)")
        self.btn_delete.clicked.connect(self.deleteRequested.emit)
        lay.addWidget(self.btn_delete)

        lay.addStretch()

        self.btn_close = QPushButton("✕")
        self.btn_close.setObjectName("SelectionCloseBtn")
        self.btn_close.setToolTip("Deselect Item (Esc)")
        self.btn_close.setFixedSize(24, 24)
        self.btn_close.clicked.connect(self.clearSelectionRequested.emit)
        lay.addWidget(self.btn_close)

        self.hide()

    def _labeled_combo(self, label: str, items: list[str], width: int = 104) -> tuple[QWidget, QComboBox]:
        wrap = QWidget(self)
        l = QHBoxLayout(wrap)
        l.setContentsMargins(0, 0, 0, 0)
        l.setSpacing(3)
        lbl = QLabel(label)
        lbl.setObjectName("SelectionFieldLbl")
        cb = QComboBox()
        cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        cb.setMinimumContentsLength(8)
        cb.addItems(items)
        cb.setFixedWidth(width)
        cb.setFocusPolicy(Qt.NoFocus)
        l.addWidget(lbl)
        l.addWidget(cb)
        return wrap, cb

    def _labeled_spin(
        self, label: str, lo: int, hi: int, suffix: str, step: int = 1, width: int = 64
    ) -> tuple[QWidget, QSpinBox]:
        wrap = QWidget(self)
        l = QHBoxLayout(wrap)
        l.setContentsMargins(0, 0, 0, 0)
        l.setSpacing(3)
        lbl = QLabel(label)
        lbl.setObjectName("SelectionFieldLbl")
        sb = QSpinBox()
        sb.setRange(lo, hi)
        sb.setSingleStep(step)
        sb.setSuffix(suffix)
        sb.setKeyboardTracking(False)
        sb.setFixedWidth(width)
        l.addWidget(lbl)
        l.addWidget(sb)
        return wrap, sb

    def _set_color_btn(self, color_hex: str) -> None:
        self._current_color = _safe_qcolor(color_hex).name()
        self.btn_color.setIcon(_make_swatch_icon(self._current_color))
        self.btn_color.setIconSize(QSize(12, 12))
        self.btn_color.setText(self._current_color.upper())

    def _pick_color(self) -> None:
        col = QColorDialog.getColor(_safe_qcolor(self._current_color), self, "Select Item Color")
        if col.isValid() and col.name().lower() != self._current_color.lower():
            self._set_color_btn(col.name())
            self.propertyChanged.emit("color_hex", col.name())

    def _rotate_90_cw(self) -> None:
        nxt = _normalize_angle_deg(self.angle_spin.value() + 90)
        self.angle_spin.setValue(nxt)

    def sync_from_item(self, item: object | None) -> None:
        if item is None:
            self.hide()
            return

        self._syncing = True
        try:
            has_text = False
            has_font = False
            has_size = False
            has_stroke = False
            has_color = False
            has_opacity = False
            has_angle = False
            has_order = False
            has_lock = hasattr(item, "locked")
            has_props = False

            if isinstance(item, StampItem):
                has_order = True
                has_props = True
                has_opacity = True
                has_angle = True
                self.opacity_spin.setValue(max(5, min(100, int(round(item.opacity * 100.0)))))
                self.angle_spin.setValue(_normalize_angle_deg(item.rotation))
                if item.kind in ("stamp", "watermark"):
                    self.lbl_badge.setText(f"Selected: {'Watermark' if item.kind == 'watermark' else 'Stamp'}")
                    has_text = True
                    has_font = True
                    has_size = True
                    has_color = True
                    idx = self.font_combo.findText(getattr(item, "font_family", "Arial"), Qt.MatchFixedString)
                    if idx >= 0:
                        self.font_combo.setCurrentIndex(idx)
                    self.size_spin.setValue(max(8, min(160, int(round(item.font_size)))))
                    self._set_color_btn(item.color_hex or "#dc2626")
                else:
                    self.lbl_badge.setText("Selected: Image / Signature")
            elif isinstance(item, ShapeItem):
                lbl = "Circle" if item.shape_type == "ellipse" else item.shape_type.title()
                self.lbl_badge.setText(f"Selected: {lbl}")
                has_stroke = True
                has_color = True
                has_opacity = True
                self.stroke_spin.setValue(max(1, min(24, int(round(item.stroke_width)))))
                self._set_color_btn(item.color_hex or "#ef4444")
                self.opacity_spin.setValue(max(5, min(100, int(round(item.opacity * 100.0)))))
            elif isinstance(item, InkStroke):
                self.lbl_badge.setText("Selected: Highlighter" if item.is_highlighter else "Selected: Ink Stroke")
                has_stroke = True
                has_color = True
                has_opacity = True
                self.stroke_spin.setValue(max(1, min(24, int(round(item.stroke_width)))))
                self._set_color_btn(item.color_hex or "#ef4444")
                self.opacity_spin.setValue(max(5, min(100, int(round(item.opacity * 100.0)))))
            elif isinstance(item, TextMarkup):
                self.lbl_badge.setText(f"Selected: {item.markup_type.title()}")
                has_color = True
                has_opacity = item.markup_type == "highlight"
                self._set_color_btn(item.color_hex or "#eab308")
                if has_opacity:
                    self.opacity_spin.setValue(max(5, min(100, int(round(item.opacity * 100.0)))))
            elif isinstance(item, StickyNote):
                self.lbl_badge.setText("Selected: Sticky Note")
                has_text = True
                has_color = True
                has_props = True
                self._set_color_btn(item.color_hex or "#facc15")
            elif isinstance(item, WhiteoutBox):
                self.lbl_badge.setText("Selected: Whiteout")
                has_order = True
            elif isinstance(item, RedactionBox):
                self.lbl_badge.setText("Selected: Redaction")
                has_order = True
            elif isinstance(item, FloatingTextBox):
                self.lbl_badge.setText("Selected: Text Box")
                has_order = True
            else:
                self.hide()
                return

            locked = bool(getattr(item, "locked", False))
            self.btn_text.setVisible(has_text)
            self.font_wrap.setVisible(has_font)
            self.size_wrap.setVisible(has_size)
            self.stroke_wrap.setVisible(has_stroke)
            self.color_wrap.setVisible(has_color)
            self.opacity_wrap.setVisible(has_opacity)
            self.angle_wrap.setVisible(has_angle)
            self.order_wrap.setVisible(has_order)
            self.btn_lock.setVisible(has_lock)
            self.btn_lock.setChecked(locked)
            self.btn_props.setVisible(has_props)
            self.btn_delete.setVisible(True)

            for w in (
                self.btn_text,
                self.font_wrap,
                self.size_wrap,
                self.stroke_wrap,
                self.color_wrap,
                self.opacity_wrap,
                self.angle_wrap,
                self.order_wrap,
                self.btn_props,
                self.btn_delete,
            ):
                w.setEnabled(not locked)

            self.show()
        finally:
            self._syncing = False


class RibbonGroup(QFrame):
    """Labeled tool group inside the contextual ribbon bar."""

    def __init__(self, title: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.title = title
        self.setObjectName("RibbonGroup")
        v = QVBoxLayout(self)
        v.setContentsMargins(6, 2, 6, 3)
        v.setSpacing(1)

        self.lbl_title = QLabel(title)
        self.lbl_title.setObjectName("RibbonGroupTitle")
        self.lbl_title.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        v.addWidget(self.lbl_title)

        self.row = QHBoxLayout()
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(4)
        v.addLayout(self.row)

    def addWidget(self, widget: QWidget) -> None:
        self.row.addWidget(widget)


class RibbonHeader(QWidget):
    """
    Space-saving Acrobat-style top bar:
    - Single 44px Unified Top Bar containing Menu, quick icons, inline document tabs, page nav, zoom, and search.
    - Labeled 50px Contextual Bar shown only when active mode has sub-tools (hidden in View mode).
    """

    newClicked = Signal()
    openClicked = Signal()
    recentFileClicked = Signal(str)
    saveClicked = Signal()
    saveAsClicked = Signal()
    printClicked = Signal()
    findReplaceClicked = Signal()
    clearRecentClicked = Signal()
    themeToggled = Signal()
    accentChanged = Signal(str, str)
    propsClicked = Signal()
    toggleToolsPaneClicked = Signal()
    toggleSidebarClicked = Signal()
    undoClicked = Signal()
    redoClicked = Signal()
    prevPageClicked = Signal()
    nextPageClicked = Signal()
    pageJumpRequested = Signal(int)
    zoomOutClicked = Signal()
    zoomInClicked = Signal()
    zoomModeChanged = Signal(str)
    rotateCWClicked = Signal()
    searchChanged = Signal(str)
    searchPrevClicked = Signal()
    searchNextClicked = Signal()
    searchReturnPressed = Signal(bool)
    searchCleared = Signal()
    modeChanged = Signal(str)
    toolAction = Signal(str, dict)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._icon_color = "#334155"
        self.current_mode = "view"
        self._tool_buttons: list[tuple[QPushButton, str]] = []
        self._mode_tool_group: QButtonGroup | None = None
        self._mode_tool_buttons: dict[str, QPushButton] = {}
        self._context_groups: list[RibbonGroup] = []
        self._width_combo: QComboBox | None = None
        self._active_width_pt: float = 3.0
        self._color_btn: QPushButton | None = None
        self._active_color_hex: str = "#ef4444"
        self._typing_search = False
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(160)
        self._search_timer.timeout.connect(self._emit_debounced_search)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 1. Single 44px Unified Acrobat-style Top Bar
        self.top_bar = QFrame()
        self.top_bar.setObjectName("UnifiedTopBar")
        self.top_bar.setFixedHeight(44)
        tb = QHBoxLayout(self.top_bar)
        tb.setContentsMargins(8, 4, 8, 4)
        tb.setSpacing(4)

        # Brand pill + Menu dropdown
        badge = QLabel("PDF")
        badge.setFixedSize(28, 24)
        badge.setAlignment(Qt.AlignCenter)
        badge.setStyleSheet(
            "background-color:#ea2e3f; color:#ffffff; font-weight:800; font-size:10px; border-radius:5px;"
        )
        tb.addWidget(badge)

        self.btn_menu = QPushButton("Menu")
        self.btn_menu.setObjectName("MenuBtn")
        self.btn_menu.setFixedHeight(28)
        self.btn_menu.setToolTip("File, View & Preferences")
        self._build_main_menu()
        tb.addWidget(self.btn_menu)

        self.btn_open = self._icon_btn("open", "Open PDF (Ctrl+O)", self.openClicked.emit)
        self.btn_save = self._icon_btn("save", "Save PDF (Ctrl+S)", self.saveClicked.emit)
        self.btn_print = self._icon_btn("print", "Print (Ctrl+P)", self.printClicked.emit)
        self.btn_undo = self._icon_btn("undo", "Undo (Ctrl+Z)", self.undoClicked.emit)
        self.btn_redo = self._icon_btn("redo", "Redo (Ctrl+Y)", self.redoClicked.emit)
        for b in (self.btn_open, self.btn_save, self.btn_print, self.btn_undo, self.btn_redo):
            tb.addWidget(b)

        # Inline Document Tabs right inside the Top Bar
        self.inline_tabs = QTabBar()
        self.inline_tabs.setObjectName("InlineDocTabs")
        self.inline_tabs.setDrawBase(False)
        self.inline_tabs.setTabsClosable(True)
        self.inline_tabs.setMovable(True)
        self.inline_tabs.setExpanding(False)
        self.inline_tabs.setElideMode(Qt.ElideRight)
        tb.addWidget(self.inline_tabs, stretch=1)

        # Compact Acrobat Page Navigation (↑ Prev Page | ↓ Next Page | [page] / total)
        self._total_pages = 0
        self._current_page_one = 1
        self.btn_prev = self._icon_btn("page_up", "Previous Page (Up)", self.prevPageClicked.emit, size=15)
        self.btn_next = self._icon_btn("page_down", "Next Page (Down)", self.nextPageClicked.emit, size=15)
        self.page_input = QLineEdit("1")
        self.page_input.setObjectName("PageInput")
        self.page_input.setValidator(QIntValidator(1, 99999, self))
        self.page_input.setAlignment(Qt.AlignCenter)
        self.page_input.setFixedSize(40, 26)
        self.page_input.setToolTip("Type a page number and press Enter (Ctrl+G)")
        self.page_input.returnPressed.connect(self._commit_page_input)
        self.page_input.installEventFilter(self)
        self.lbl_page_total = QLabel("/ 0")
        self.lbl_page_total.setStyleSheet("padding: 0 3px; font-size:12px;")
        for w in (self.btn_prev, self.btn_next, self.page_input, self.lbl_page_total):
            tb.addWidget(w)

        tb.addWidget(self._make_divider())

        # Modern Acrobat Zoom Menu Pill & Rotate
        self.btn_zoom_out = self._icon_btn("zoom_out", "Zoom Out (Ctrl+-)", self.zoomOutClicked.emit, size=15)
        self.btn_zoom_mode = QPushButton("Fit Width")
        self.btn_zoom_mode.setObjectName("ZoomMenuBtn")
        self.btn_zoom_mode.setFixedSize(110, 28)
        self.btn_zoom_mode.setIcon(make_icon("fit_width", self._icon_color, 14))
        self.btn_zoom_mode.setIconSize(QSize(14, 14))
        self.btn_zoom_mode.setToolTip("Zoom Level & Page Fit")
        self._zoom_actions: dict[str, QAction] = {}
        self._build_zoom_menu()
        self.btn_zoom_in = self._icon_btn("zoom_in", "Zoom In (Ctrl+=)", self.zoomInClicked.emit, size=15)
        self.btn_rotate = self._icon_btn("rotate", "Rotate 90° CW (Ctrl+R)", self.rotateCWClicked.emit, size=15)
        for w in (self.btn_zoom_out, self.btn_zoom_mode, self.btn_zoom_in, self.btn_rotate):
            tb.addWidget(w)

        tb.addWidget(self._make_divider())

        # Compact Search Pill
        self.search_input = QLineEdit()
        self.search_input.setObjectName("SearchInput")
        self.search_input.setPlaceholderText("Find (Ctrl+F)...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setFixedSize(145, 26)
        self.search_input.textEdited.connect(self._on_search_text_edited)
        self.search_input.textChanged.connect(self._on_search_text_changed)
        self.search_input.installEventFilter(self)
        self.lbl_search_count = QLabel("0/0")
        self.lbl_search_count.setStyleSheet("font-size:11px; padding:0 2px;")
        self.btn_search_prev = self._icon_btn("up", "Previous Match", self._on_search_prev_clicked, size=13)
        self.btn_search_next = self._icon_btn("down", "Next Match", self._on_search_next_clicked, size=13)
        for w in (self.search_input, self.lbl_search_count, self.btn_search_prev, self.btn_search_next):
            tb.addWidget(w)

        root.addWidget(self.top_bar)

        # 2. Labeled 50px Contextual Bar (only visible when sub-tools are active)
        self.context_bar = QFrame()
        self.context_bar.setObjectName("ContextBar")
        self.context_bar.setFixedHeight(50)
        self.dynamic_layout = QHBoxLayout(self.context_bar)
        self.dynamic_layout.setContentsMargins(8, 2, 8, 3)
        self.dynamic_layout.setSpacing(4)
        root.addWidget(self.context_bar)
        self.context_bar.hide()

        # 3. Contextual Selected Item Properties Bar (visible whenever an item is selected)
        self.selection_bar = SelectionPropertiesBar(self)
        root.addWidget(self.selection_bar)
        self.update_doc_action_state(has_doc=False, can_undo=False, can_redo=False)

    def _icon_btn(self, icon_name: str, tip: str, slot, size: int = 16) -> QPushButton:
        btn = QPushButton()
        btn.setIcon(make_icon(icon_name, self._icon_color, size))
        btn.setIconSize(QSize(size, size))
        btn.setFixedSize(28, 28)
        btn.setToolTip(tip)
        btn.clicked.connect(slot)
        self._tool_buttons.append((btn, icon_name))
        return btn

    def _build_main_menu(self) -> None:
        menu = QMenu(self)
        menu.addAction("New Blank PDF (Ctrl+N)", self.newClicked.emit)
        menu.addAction("Open PDF... (Ctrl+O)", self.openClicked.emit)
        self.recent_menu = menu.addMenu("Recent Files")
        self.update_recent_files([])
        self._doc_menu_actions: list[QAction] = [
            menu.addAction("Save (Ctrl+S)", self.saveClicked.emit),
            menu.addAction("Save As... (Ctrl+Shift+S)", self.saveAsClicked.emit),
            menu.addAction("Print... (Ctrl+P)", self.printClicked.emit),
            menu.addAction("Find & Replace... (Ctrl+H)", self.findReplaceClicked.emit),
        ]
        menu.addSeparator()
        self._doc_menu_actions.append(menu.addAction("Document Properties...", self.propsClicked.emit))
        self.act_theme = menu.addAction("Toggle Dark / Light Theme", self.themeToggled.emit)
        self.act_theme.setCheckable(True)
        accent_sub = menu.addMenu("Accent Color")
        accent_grp = QActionGroup(accent_sub)
        accent_grp.setExclusive(True)
        self._accent_actions: dict[str, QAction] = {}
        for name, col, hov in ACCENT_PRESETS:
            act = accent_sub.addAction(name, lambda c=col, h=hov: self.accentChanged.emit(c, h))
            act.setCheckable(True)
            accent_grp.addAction(act)
            self._accent_actions[col.lower()] = act
        self.btn_menu.setMenu(menu)

    def sync_theme_menu(self, dark: bool, accent_color: str) -> None:
        self.act_theme.setChecked(bool(dark))
        target = accent_color.strip().lower() if isinstance(accent_color, str) else ""
        for col_key, act in self._accent_actions.items():
            act.setChecked(col_key == target)

    def update_recent_files(self, paths: list[str]) -> None:
        self.recent_menu.clear()
        clean_paths = [fp for fp in (paths or []) if isinstance(fp, str) and fp.strip()]
        if not clean_paths:
            empty = self.recent_menu.addAction("No recent files")
            empty.setEnabled(False)
            return
        for fp in clean_paths:
            act = self.recent_menu.addAction(fp.replace("&", "&&"))
            act.triggered.connect(lambda _chk=False, p=fp: self.recentFileClicked.emit(p))
        self.recent_menu.addSeparator()
        self.recent_menu.addAction("Clear Recent Files", self.clearRecentClicked.emit)

    @staticmethod
    def _make_divider() -> QFrame:
        sep = QFrame()
        sep.setObjectName("TopDivider")
        sep.setFixedSize(1, 20)
        return sep

    def _build_zoom_menu(self) -> None:
        menu = QMenu(self)
        grp = QActionGroup(menu)
        grp.setExclusive(True)
        presets = ["Fit Width", "Fit Page", None, "75%", "100%", "125%", "150%", "200%", "300%"]
        for item in presets:
            if item is None:
                menu.addSeparator()
                continue
            act = QAction(item, menu)
            act.setCheckable(True)
            act.setChecked(item == "Fit Width")
            act.triggered.connect(lambda _chk=False, lbl=item: self._select_zoom_preset(lbl))
            grp.addAction(act)
            menu.addAction(act)
            self._zoom_actions[item] = act
        self.btn_zoom_mode.setMenu(menu)

    def _select_zoom_preset(self, label: str) -> None:
        self.set_zoom_label(label)
        self.zoomModeChanged.emit(label)

    def set_zoom_label(self, label: str) -> None:
        self.btn_zoom_mode.setText(label)
        for key, act in self._zoom_actions.items():
            act.setChecked(key == label)

    def _commit_page_input(self) -> None:
        txt = self.page_input.text().strip()
        if not txt or self._total_pages <= 0:
            self.page_input.setText(str(self._current_page_one))
            return
        try:
            parsed = int(txt)
        except ValueError:
            self.page_input.setText(str(self._current_page_one))
            return
        target = min(max(1, parsed), self._total_pages)
        self.page_input.setText(str(target))
        self.pageJumpRequested.emit(target - 1)
        self.page_input.clearFocus()

    def refresh_icon_theme(self, dark: bool) -> None:
        self._icon_color = "#e2e8f0" if dark else "#334155"
        self.btn_menu.setIcon(make_icon("menu", self._icon_color, 15))
        self.btn_zoom_mode.setIcon(make_icon("fit_width", self._icon_color, 14))
        for btn, icon_name in self._tool_buttons:
            btn.setIcon(make_icon(icon_name, self._icon_color, btn.iconSize().width()))

    def set_mode(self, mode: str) -> None:
        self.current_mode = mode
        self._build_dynamic_tools(mode)
        self.modeChanged.emit(mode)

    def update_doc_action_state(
        self, *, has_doc: bool, can_undo: bool, can_redo: bool
    ) -> None:
        enabled = bool(has_doc)
        self.btn_save.setEnabled(enabled)
        self.btn_print.setEnabled(enabled)
        self.btn_undo.setEnabled(enabled and bool(can_undo))
        self.btn_redo.setEnabled(enabled and bool(can_redo))
        for w in (
            self.page_input,
            self.btn_zoom_out,
            self.btn_zoom_mode,
            self.btn_zoom_in,
            self.btn_rotate,
            self.search_input,
            self.btn_search_prev,
            self.btn_search_next,
        ):
            w.setEnabled(enabled)
        for act in getattr(self, "_doc_menu_actions", ()):
            act.setEnabled(enabled)

    def update_page_info(self, current_zero: int, total: int, page_label: str = "") -> None:
        safe_total = 0 if isinstance(total, bool) or not isinstance(total, int) else max(0, total)
        safe_cur0 = 0 if isinstance(current_zero, bool) or not isinstance(current_zero, int) else current_zero
        self._total_pages = safe_total
        cur = min(max(1, safe_cur0 + 1), max(1, safe_total)) if safe_total > 0 else 0
        self._current_page_one = cur
        self.page_input.setText(str(cur) if safe_total > 0 else "0")
        self.lbl_page_total.setText(f"/ {safe_total}")
        clean_lbl = page_label.strip() if isinstance(page_label, str) else ""
        if clean_lbl and clean_lbl != str(cur):
            self.page_input.setToolTip(f"Logical page label: {clean_lbl} (physical page {cur})")
        else:
            self.page_input.setToolTip("Current page number (Ctrl+G)")
        self.btn_prev.setEnabled(safe_total > 0 and cur > 1)
        self.btn_next.setEnabled(safe_total > 0 and cur < safe_total)

    def _on_search_text_edited(self, _text: str) -> None:
        self._typing_search = True
        self._search_timer.start()

    def _on_search_text_changed(self, text: str) -> None:
        if self._typing_search:
            self._typing_search = False
            return
        self._search_timer.stop()
        self.searchChanged.emit(text)

    def _emit_debounced_search(self) -> None:
        self.searchChanged.emit(self.search_input.text())

    def flush_pending_search(self) -> bool:
        if self._search_timer.isActive():
            self._search_timer.stop()
            self.searchChanged.emit(self.search_input.text())
            return True
        return False

    def _on_search_prev_clicked(self) -> None:
        if not self.flush_pending_search():
            self.searchPrevClicked.emit()

    def _on_search_next_clicked(self) -> None:
        if not self.flush_pending_search():
            self.searchNextClicked.emit()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.KeyPress:
            if watched is getattr(self, "page_input", None) and event.key() == Qt.Key_Escape:
                self.page_input.setText(str(self._current_page_one if self._total_pages > 0 else 0))
                self.page_input.clearFocus()
                return True
            if watched is getattr(self, "search_input", None):
                key = event.key()
                if key in (Qt.Key_Return, Qt.Key_Enter):
                    if not self.flush_pending_search():
                        backwards = bool(event.modifiers() & Qt.ShiftModifier)
                        self.searchReturnPressed.emit(backwards)
                    return True
                if key == Qt.Key_Escape:
                    self._search_timer.stop()
                    self._typing_search = False
                    self.search_input.clear()
                    self.search_input.clearFocus()
                    self.searchCleared.emit()
                    return True
        return super().eventFilter(watched, event)

    def set_width_indicator(self, width_pt: float) -> None:
        if isinstance(width_pt, bool):
            return
        try:
            w_val = float(width_pt)
        except (TypeError, ValueError):
            return
        if not math.isfinite(w_val) or w_val <= 0.0:
            return
        self._active_width_pt = w_val
        cb = self._width_combo
        if cb is None:
            return
        try:
            cb.blockSignals(True)
            best_idx = 0
            best_diff = float("inf")
            for i in range(cb.count()):
                val = cb.itemData(i)
                if isinstance(val, (int, float)):
                    d = abs(float(val) - self._active_width_pt)
                    if d < best_diff:
                        best_diff = d
                        best_idx = i
            cb.setCurrentIndex(best_idx)
        except RuntimeError:
            self._width_combo = None
        finally:
            if self._width_combo is not None:
                try:
                    cb.blockSignals(False)
                except RuntimeError:
                    self._width_combo = None

    def set_color_indicator(self, color_hex: str) -> None:
        self._active_color_hex = _safe_qcolor(color_hex, "#ef4444").name()
        btn = self._color_btn
        if btn is None:
            return
        try:
            btn.setIcon(_make_swatch_icon(self._active_color_hex, 12))
            btn.setIconSize(QSize(12, 12))
        except RuntimeError:
            self._color_btn = None

    def _clear_dynamic_tools(self) -> None:
        self._width_combo = None
        self._color_btn = None
        self._mode_tool_group = None
        self._mode_tool_buttons.clear()
        self._context_groups.clear()
        while self.dynamic_layout.count():
            item = self.dynamic_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def context_groups(self) -> list[RibbonGroup]:
        return list(self._context_groups)

    def _add_group(self, title: str) -> RibbonGroup:
        if self._context_groups:
            sep = QFrame(self.context_bar)
            sep.setObjectName("RibbonGroupSep")
            sep.setFixedSize(1, 34)
            self.dynamic_layout.addWidget(sep)
        grp_box = RibbonGroup(title, self.context_bar)
        self._context_groups.append(grp_box)
        self.dynamic_layout.addWidget(grp_box)
        return grp_box

    def set_active_tool_indicator(self, tool: str) -> None:
        grp = self._mode_tool_group
        if grp is None or not self._mode_tool_buttons:
            return
        btn = self._mode_tool_buttons.get(tool)
        if btn is not None:
            btn.setChecked(True)
            return
        grp.setExclusive(False)
        for b in self._mode_tool_buttons.values():
            b.setChecked(False)
        grp.setExclusive(True)

    def _add_tool_btn(
        self,
        text: str,
        action_name: str,
        checkable: bool = False,
        checked: bool = False,
        danger: bool = False,
        extra: dict | None = None,
        group: RibbonGroup | None = None,
        tooltip: str = "",
    ) -> QPushButton:
        btn = QPushButton(text)
        if checkable:
            btn.setCheckable(True)
            btn.setChecked(checked)
            if action_name.startswith("tool:"):
                self._mode_tool_buttons[action_name.split(":", 1)[1]] = btn
        if danger:
            btn.setObjectName("DangerBtn")
        else:
            btn.setObjectName("PillBtn")
        if tooltip:
            btn.setToolTip(tooltip)
        btn.clicked.connect(lambda _=False, a=action_name, ex=extra or {}: self.toolAction.emit(a, ex))
        if group is not None:
            group.addWidget(btn)
        else:
            self.dynamic_layout.addWidget(btn)
        return btn

    def _build_dynamic_tools(self, mode: str) -> None:
        self._clear_dynamic_tools()
        if mode == "view":
            # In View mode, hide the contextual strip completely to maximize top space
            self.context_bar.hide()
            return

        self.context_bar.show()
        if mode == "edit":
            grp = QButtonGroup(self.context_bar)
            grp.setExclusive(True)
            self._mode_tool_group = grp
            g_text = self._add_group("TEXT")
            b_in = self._add_tool_btn("Edit Text", "tool:edit_text", checkable=True, checked=True, group=g_text)
            b_add = self._add_tool_btn("Add Text", "tool:add_text", checkable=True, group=g_text)
            g_mask = self._add_group("MASK")
            b_wo = self._add_tool_btn("Whiteout", "tool:whiteout", checkable=True, group=g_mask)
            grp.addButton(b_in)
            grp.addButton(b_add)
            grp.addButton(b_wo)
            g_ins = self._add_group("INSERT & FLOW")
            self._add_tool_btn("Insert Image", "insert_image", group=g_ins)
            self._add_tool_btn("Word-Flow Editor", "open_word_flow", group=g_ins)
            g_ovl = self._add_group("PAGE OVERLAYS")
            self._add_tool_btn("Watermark", "open_watermark", group=g_ovl)
            self._add_tool_btn("Bates Numbers", "open_bates", group=g_ovl)

        elif mode == "annotate":
            grp = QButtonGroup(self.context_bar)
            grp.setExclusive(True)
            self._mode_tool_group = grp
            g_cur = self._add_group("CURSOR")
            g_free = self._add_group("FREEHAND")
            g_mk = self._add_group("TEXT MARKUP")
            g_sh = self._add_group("SHAPES")
            g_er = self._add_group("ERASE")
            for label, tname, chk, target_grp in [
                ("Select", "tool:select", False, g_cur),
                ("Pen", "tool:pen", True, g_free),
                ("Highlight", "tool:highlighter", False, g_free),
                ("Underline", "tool:underline", False, g_mk),
                ("Strike", "tool:strikethrough", False, g_mk),
                ("Note", "tool:note", False, g_mk),
                ("Rect", "tool:rect", False, g_sh),
                ("Circle", "tool:ellipse", False, g_sh),
                ("Line", "tool:line", False, g_sh),
                ("Arrow", "tool:arrow", False, g_sh),
                ("Eraser", "tool:eraser", False, g_er),
            ]:
                b = self._add_tool_btn(label, tname, checkable=True, checked=chk, group=target_grp)
                grp.addButton(b)

            g_stp = self._add_group("STAMPS")
            stamp_combo = QComboBox()
            stamp_combo.setToolTip("Insert Stamp on Current Page")
            stamp_combo.addItems(["Stamp...", "APPROVED", "REJECTED", "CONFIDENTIAL", "DRAFT", "FINAL", "PAID", "Custom..."])

            def _on_stamp_picked(val: str, cb: QComboBox = stamp_combo) -> None:
                if val == "Stamp...":
                    return
                self.toolAction.emit("place_stamp", {"label": val})
                cb.blockSignals(True)
                cb.setCurrentIndex(0)
                cb.blockSignals(False)

            stamp_combo.currentTextChanged.connect(_on_stamp_picked)
            g_stp.addWidget(stamp_combo)

            g_style = self._add_group("TOOL STYLE")
            self._color_btn = self._add_tool_btn(
                "Color",
                "pick_color",
                group=g_style,
                tooltip="Active Pen / Highlighter / Shape Color (or recolor selected item)",
            )
            self.set_color_indicator(self._active_color_hex)

            width_combo = QComboBox()
            for lbl, pt_val in [("1 pt", 1.0), ("2 pt", 2.0), ("3 pt", 3.0), ("5 pt", 5.0), ("8 pt", 8.0), ("14 pt", 14.0)]:
                width_combo.addItem(lbl, pt_val)
            width_combo.setToolTip("Stroke / Highlighter Thickness (or resize selected stroke/shape)")
            width_combo.currentIndexChanged.connect(
                lambda idx, cb=width_combo: self.toolAction.emit(
                    "set_width", {"width": float(cb.itemData(idx) or 3.0)}
                )
            )
            self._width_combo = width_combo
            self.set_width_indicator(self._active_width_pt)
            g_style.addWidget(width_combo)

        elif mode == "organize":
            g_pv = self._add_group("PAGE VIEW")
            self._add_tool_btn("Visual Page Grid", "open_organizer", group=g_pv)
            g_cp = self._add_group("CURRENT PAGE")
            self._add_tool_btn("+ Blank Page", "insert_blank", group=g_cp)
            self._add_tool_btn("Rotate 90° CW", "rotate_cw", group=g_cp)
            g_doc = self._add_group("DOCUMENT")
            self._add_tool_btn("Combine PDFs", "open_merge", group=g_doc)
            self._add_tool_btn("Split PDF", "open_split", group=g_doc)

        elif mode == "forms":
            g_sig = self._add_group("SIGNATURE")
            self._add_tool_btn("Place Signature", "open_signature", group=g_sig)
            g_frm = self._add_group("FORM DATA")
            self._add_tool_btn("Flatten Forms", "flatten_forms", group=g_frm)

        elif mode == "protect":
            g_sec = self._add_group("SECURITY")
            self._add_tool_btn("Encrypt (AES-256)", "open_protect", group=g_sec)
            g_red = self._add_group("REDACTION")
            b_red = self._add_tool_btn("Redact Area", "tool:redact", checkable=True, danger=True, group=g_red)
            grp = QButtonGroup(self.context_bar)
            grp.setExclusive(False)
            grp.addButton(b_red)
            self._mode_tool_group = grp

        elif mode == "export":
            g_img = self._add_group("IMAGES")
            self._add_tool_btn("Export Page (PNG)", "export_png", group=g_img)
            self._add_tool_btn("Export All Pages", "export_all_png", group=g_img)
            g_txt = self._add_group("TEXT")
            self._add_tool_btn("Extract Text (TXT)", "export_text", group=g_txt)

        self.dynamic_layout.addStretch()


class LeftToolsRail(QFrame):
    """Adobe Acrobat-style compact left vertical tool rail with stacked SVG icon + label."""

    modeSelected = Signal(str)
    toolAction = Signal(str, dict)

    ITEMS = [
        ("view", "view", "View"),
        ("edit", "edit", "Edit"),
        ("annotate", "annotate", "Draw"),
        ("organize", "organize", "Pages"),
        ("forms", "forms", "Sign"),
        ("protect", "protect", "Protect"),
        ("export", "export", "Export"),
    ]

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("LeftToolsRail")
        self.setFixedWidth(58)
        self._icon_color = "#334155"

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 8, 4, 8)
        layout.setSpacing(4)

        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[str, tuple[QToolButton, str]] = {}

        for key, icon_name, label in self.ITEMS:
            btn = QToolButton()
            btn.setObjectName("RailBtn")
            btn.setText(label)
            btn.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            btn.setCheckable(True)
            btn.setToolTip(label)
            btn.setIcon(make_icon(icon_name, self._icon_color, 18))
            btn.setIconSize(QSize(18, 18))
            btn.setFixedSize(50, 48)
            btn.clicked.connect(lambda _chk, k=key: self.modeSelected.emit(k))
            btn.toggled.connect(self._sync_button_icons)
            self.group.addButton(btn)
            self.buttons[key] = (btn, icon_name)
            layout.addWidget(btn)

        layout.addSpacing(8)
        self.btn_pan = QToolButton()
        self.btn_pan.setObjectName("RailBtn")
        self.btn_pan.setText("Pan")
        self.btn_pan.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        self.btn_pan.setCheckable(True)
        self.btn_pan.setToolTip("Pan / Hand Scroll")
        self.btn_pan.setIcon(make_icon("pan", self._icon_color, 16))
        self.btn_pan.setIconSize(QSize(16, 16))
        self.btn_pan.setFixedSize(50, 42)
        self.btn_pan.clicked.connect(
            lambda chk: self.toolAction.emit("tool:pan" if chk else "tool:pan_off", {})
        )
        self.btn_pan.toggled.connect(self._sync_button_icons)
        layout.addWidget(self.btn_pan)

        self.btn_copy = QToolButton()
        self.btn_copy.setObjectName("RailBtn")
        self.btn_copy.setText("Copy")
        self.btn_copy.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        self.btn_copy.setToolTip("Copy Selected Text")
        self.btn_copy.setIcon(make_icon("copy", self._icon_color, 16))
        self.btn_copy.setIconSize(QSize(16, 16))
        self.btn_copy.setFixedSize(50, 42)
        self.btn_copy.clicked.connect(lambda: self.toolAction.emit("copy_selection", {}))
        layout.addWidget(self.btn_copy)

        layout.addStretch()
        self.btn_copy.setEnabled(False)
        self.buttons["view"][0].setChecked(True)
        self._sync_button_icons()

    def _sync_button_icons(self, *_args) -> None:
        for btn, icon_name in self.buttons.values():
            col = "#ffffff" if btn.isChecked() else self._icon_color
            btn.setIcon(make_icon(icon_name, col, 18))
        pan_col = "#ffffff" if self.btn_pan.isChecked() else self._icon_color
        self.btn_pan.setIcon(make_icon("pan", pan_col, 16))
        self.btn_copy.setIcon(make_icon("copy", self._icon_color, 16))

    def set_pan_active(self, active: bool, active_mode: str = "view") -> None:
        """Toggle Pan highlight exclusively against the mode rail buttons."""
        if active:
            self.group.setExclusive(False)
            for btn, _icon_name in self.buttons.values():
                btn.setChecked(False)
            self.group.setExclusive(True)
            self.btn_pan.setChecked(True)
        else:
            self.btn_pan.setChecked(False)
            if active_mode in self.buttons:
                self.buttons[active_mode][0].setChecked(True)
        self._sync_button_icons()

    def set_active_mode(self, mode: str) -> None:
        self.btn_pan.setChecked(False)
        if mode in self.buttons:
            self.buttons[mode][0].setChecked(True)
        self._sync_button_icons()

    def refresh_icon_theme(self, dark: bool) -> None:
        self._icon_color = "#e2e8f0" if dark else "#334155"
        self._sync_button_icons()
