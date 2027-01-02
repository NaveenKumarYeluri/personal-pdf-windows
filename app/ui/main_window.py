"""Main application window with Adobe Acrobat-inspired space-saving UI, inline tabs, and native printing."""

from __future__ import annotations

import copy
import math
import os
import uuid
import weakref
from dataclasses import dataclass

import pymupdf
import shiboken6
from PySide6.QtCore import QBuffer, QEvent, QIODevice, QPoint, QPointF, QSettings, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import (
    QCloseEvent,
    QDesktopServices,
    QDragEnterEvent,
    QDropEvent,
    QIcon,
    QImage,
    QKeySequence,
    QPainter,
    QShortcut,
)
from PySide6.QtPrintSupport import QPrinter
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QStatusBar,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.core.document_ops import (
    PageOp,
    add_form_field,
    crop_pages,
    detect_image_only_pages,
    encrypt_pdf_aes256,
    export_form_data,
    export_page_image,
    extract_clean_text,
    find_missing_required_fields,
    flatten_form_fields,
    get_metadata,
    import_form_data,
    is_pkcs12_signing_available,
    is_tesseract_available,
    merge_pdfs,
    ocr_pdf_tesseract,
    optimize_pdf,
    organize_pages,
    reset_form_fields,
    resize_pages,
    sanitize_pdf,
    set_page_box,
    set_toc_entries,
    sign_pdf_pkcs12,
    split_pdf_by_ranges,
    split_pdf_every_n,
    update_metadata,
    write_bytes_atomic,
)
from app.core.ligatures import heal_pdf_text
from app.core.models import SearchHit, StampItem, StickyNote, TextEditOp
from app.core.pdf_engine import (
    PDFDocumentEngine,
    build_pdf_from_word_flow_html,
    build_word_flow_document,
    create_blank_pdf_bytes,
    create_sample_pdf_bytes,
    plan_word_flow_edits,
)
from app.ui.dialogs import (
    AddFormFieldDialog,
    AddMarginsDialog,
    AnnotationSummaryDialog,
    AttachmentsDialog,
    BatesDialog,
    CommandPaletteDialog,
    CompareDialog,
    CornerStampDialog,
    CropPagesDialog,
    DocumentAuditDialog,
    ExportImagesDialog,
    ExtractPagesDialog,
    FindReplaceDialog,
    FormFieldPropertiesDialog,
    InterleaveDialog,
    MeasurementsDialog,
    MergeDialog,
    MetadataDialog,
    OptimizeDialog,
    OrganizerDialog,
    OutlineEditorDialog,
    PageBoxesDialog,
    PageInfoDialog,
    PageLabelsDialog,
    PdfPrintDialog,
    PreflightDialog,
    ProtectDialog,
    ResizePagesDialog,
    SanitizeDialog,
    SearchRedactDialog,
    SecurityDialog,
    SignatureDialog,
    SignaturesDialog,
    SplitDialog,
    WatermarkDialog,
    WordFlowDialog,
)
from app.ui.floating_bar import FloatingFormatBar
from app.ui.icons import make_icon
from app.ui.page_widget import PDFPageWidget
from app.ui.ribbon import LeftToolsRail, RibbonHeader
from app.ui.sidebar import SidebarPanel
from app.ui.text_editor import InPlaceTextEditor
from app.ui.theme import build_stylesheet


@dataclass
class _UndoEntry:
    kind: str
    page_idx: int
    payload: object
    previous_payload: object | None = None
    action: str = "add"
    prop_name: str = ""
    new_value: object = None


class DocumentTab(QScrollArea):
    """Scrollable continuous multi-page view for one open PDF document."""

    def __init__(self, engine: PDFDocumentEngine, accent_color: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("ViewerScroll")
        self.setWidgetResizable(True)
        self.engine = engine
        self.accent_color = accent_color

        self.zoom: float = 1.0
        self.zoom_mode: str = "Fit Width"
        self.rotation: int = 0
        self.current_page: int = 0
        self.two_up: bool = False
        self.cover_page: bool = False
        self.invert_pages: bool = False

        self.undo_stack: list[_UndoEntry] = []
        self.redo_stack: list[_UndoEntry] = []
        self.search_hits: list[SearchHit] = []
        self.search_idx: int = -1
        self.search_spec: tuple[str, bool, bool] | None = None

        self.pages_container = QWidget()
        self.pages_container.setObjectName("PagesContainer")
        self.pages_container.setStyleSheet("QWidget#PagesContainer { background: transparent; }")
        self.pages_layout = QGridLayout(self.pages_container)
        self.pages_layout.setContentsMargins(20, 16, 20, 28)
        self.pages_layout.setHorizontalSpacing(16)
        self.pages_layout.setVerticalSpacing(16)
        self.pages_layout.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        self.setWidget(self.pages_container)

        self.page_widgets: list[PDFPageWidget] = []
        self._programmatic_scroll: bool = False
        self.dirty: bool = False
        self.base_modified: bool = False

    def calculate_fit_zoom(self) -> float:
        if self.engine.page_count == 0:
            return 1.0
        pw, ph = self.engine.get_page_size(self.current_page)
        if self.rotation % 180 == 90:
            pw, ph = ph, pw
        if self.two_up and self.engine.page_count >= 2:
            pw = pw * 2.0 + 16.0
        vw = max(320, self.viewport().width() - 48)
        vh = max(320, self.viewport().height() - 48)
        if self.zoom_mode == "Fit Width":
            return max(0.3, min(4.0, vw / max(1.0, pw)))
        if self.zoom_mode == "Fit Page":
            return max(0.3, min(4.0, min(vw / max(1.0, pw), vh / max(1.0, ph))))
        return self.zoom

    def relayout_pages(self) -> None:
        while self.pages_layout.count():
            self.pages_layout.takeAt(0)
        align = Qt.AlignHCenter | Qt.AlignTop
        for pno, pw in enumerate(self.page_widgets):
            if not self.two_up:
                self.pages_layout.addWidget(pw, pno, 0, 1, 1, align)
            elif self.cover_page:
                if pno == 0:
                    self.pages_layout.addWidget(pw, 0, 0, 1, 2, align)
                else:
                    idx = pno - 1
                    self.pages_layout.addWidget(pw, 1 + idx // 2, idx % 2, 1, 1, align)
            else:
                self.pages_layout.addWidget(pw, pno // 2, pno % 2, 1, 1, align)

    def rebuild_pages(self, tool_state: dict, callbacks: dict) -> None:
        if self.zoom_mode in ("Fit Width", "Fit Page"):
            self.zoom = self.calculate_fit_zoom()

        target_count = self.engine.page_count

        while len(self.page_widgets) > target_count:
            pw = self.page_widgets.pop()
            if shiboken6.isValid(pw):
                if pw.active_editor is not None:
                    pw.cancel_active_editor()
                pw.setParent(None)
                pw.deleteLater()

        for pno, pw in enumerate(self.page_widgets):
            if pw.active_editor is not None:
                pw.cancel_active_editor()
            pw.close_active_form_editor()
            pw.engine = self.engine
            pw.page_idx = pno
            pw.accent_color = self.accent_color
            pw.selected_item = None
            pw._hover_block = None
            pw._hover_widget = None
            pw.clear_text_selection()
            pw.invert_pages = self.invert_pages
            pw.set_tool_state(**tool_state)
            pw.set_view_params(self.zoom, self.rotation, render_now=False)

        for pno in range(len(self.page_widgets), target_count):
            pw = PDFPageWidget(
                engine=self.engine,
                page_idx=pno,
                zoom=self.zoom,
                rotation=self.rotation,
                accent_color=self.accent_color,
                defer_render=True,
                parent=self.pages_container,
            )
            pw.invert_pages = self.invert_pages
            pw.set_tool_state(**tool_state)
            pw.inPlaceEditorOpened.connect(callbacks["editor_opened"])
            pw.inPlaceEditorClosed.connect(callbacks["editor_closed"])
            pw.inPlaceEditCommitted.connect(callbacks["edit_committed"])
            pw.annotationAdded.connect(callbacks["annot_added"])
            pw.annotationRemoved.connect(callbacks["annot_removed"])
            pw.annotationModified.connect(callbacks["annot_modified"])
            pw.itemSelected.connect(callbacks["item_selected"])
            pw.duplicateRequested.connect(callbacks["duplicate_requested"])
            pw.applyRedactionsRequested.connect(callbacks["apply_redactions"])
            pw.linkClicked.connect(callbacks["link_clicked"])
            pw.formFieldEdited.connect(callbacks["form_edited"])
            pw.pageInteracted.connect(callbacks["page_interacted"])
            pw.show()
            self.page_widgets.append(pw)

        self.relayout_pages()
        self._ensure_scroll_layout()
        self.refresh_visible_pages(buffer_px=0)
        self._apply_search_highlights()

    def refresh_all_pages(self, defer_render: bool = False) -> None:
        if self.zoom_mode in ("Fit Width", "Fit Page"):
            self.zoom = self.calculate_fit_zoom()
        for pw in self.page_widgets:
            pw.set_view_params(self.zoom, self.rotation, render_now=False, defer_paint=defer_render)
        self._ensure_scroll_layout()
        if not defer_render:
            self.refresh_visible_pages(buffer_px=0)

    def refresh_visible_pages(self, buffer_px: int = 200) -> None:
        if not self.page_widgets:
            return
        vbar = self.verticalScrollBar()
        v_top = vbar.value() - buffer_px
        v_bot = vbar.value() + max(200, self.viewport().height()) + buffer_px
        any_rendered = False
        for pw in self.page_widgets:
            y0 = pw.y()
            y1 = y0 + pw.height()
            if y1 >= v_top and y0 <= v_bot:
                pw._defer_paint_render = False
                if pw.needs_render():
                    pw.refresh_render()
                any_rendered = True
        if not any_rendered:
            idx = max(0, min(self.current_page, len(self.page_widgets) - 1))
            pw = self.page_widgets[idx]
            pw._defer_paint_render = False
            if pw.needs_render():
                pw.refresh_render()

    def _apply_search_highlights(self) -> None:
        by_page: dict[int, list[tuple[int, SearchHit]]] = {}
        for g_idx, hit in enumerate(self.search_hits):
            by_page.setdefault(hit.page_idx, []).append((g_idx, hit))
        for pw in self.page_widgets:
            items = by_page.get(pw.page_idx, [])
            new_hits = [it[1] for it in items]
            new_active = next(
                (local_i for local_i, (g_i, _) in enumerate(items) if g_i == self.search_idx), -1
            )
            if pw.search_hits != new_hits or pw.active_hit_idx != new_active:
                pw.search_hits = new_hits
                pw.active_hit_idx = new_active
                pw.update()

    def _ensure_scroll_layout(self) -> None:
        for pw in self.page_widgets:
            if pw.isHidden():
                pw.show()
        self.pages_layout.activate()
        hint = self.pages_layout.sizeHint()
        vw = max(1, self.viewport().width())
        vh = max(1, self.viewport().height())
        target_w = max(vw, hint.width())
        target_h = max(vh, hint.height())
        if self.pages_container.width() != target_w or self.pages_container.height() != target_h:
            self.pages_container.resize(target_w, target_h)
        vbar = self.verticalScrollBar()
        vbar.setRange(0, max(0, target_h - vh))
        hbar = self.horizontalScrollBar()
        hbar.setRange(0, max(0, target_w - vw))

    def capture_scroll_anchor(self, vp_pos: QPointF | None = None) -> tuple[float, float, float, float]:
        vp = self.viewport()
        vw = max(1, vp.width())
        vh = max(1, vp.height())
        vx = float(vp_pos.x()) if vp_pos is not None else vw * 0.5
        vy = float(vp_pos.y()) if vp_pos is not None else vh * 0.5
        cw = max(1, self.pages_container.width())
        ch = max(1, self.pages_container.height())
        rel_x = (self.horizontalScrollBar().value() + vx) / cw
        rel_y = (self.verticalScrollBar().value() + vy) / ch
        return (rel_x, rel_y, vx, vy)

    def restore_scroll_anchor(self, anchor: tuple[float, float, float, float]) -> None:
        rel_x, rel_y, vx, vy = anchor
        cw = max(1, self.pages_container.width())
        ch = max(1, self.pages_container.height())
        self._programmatic_scroll = True
        try:
            self.horizontalScrollBar().setValue(max(0, int(round(rel_x * cw - vx))))
            self.verticalScrollBar().setValue(max(0, int(round(rel_y * ch - vy))))
        finally:
            self._programmatic_scroll = False

    def scroll_to_page(self, page_idx: int) -> None:
        if not (0 <= page_idx < len(self.page_widgets)):
            return
        self._ensure_scroll_layout()
        pw = self.page_widgets[page_idx]
        target_y = max(0, pw.y() - 12)
        self._programmatic_scroll = True
        try:
            self.current_page = page_idx
            self.verticalScrollBar().setValue(target_y)
        finally:
            self._programmatic_scroll = False

    def scroll_to_rect(self, page_idx: int, rect: tuple[float, float, float, float]) -> None:
        if not (0 <= page_idx < len(self.page_widgets)):
            return
        self._ensure_scroll_layout()
        pw = self.page_widgets[page_idx]
        hit_qrect = pw._pdf_rect_to_display_qrect(rect)
        vp_h = max(100, self.viewport().height())
        vp_w = max(100, self.viewport().width())
        vbar = self.verticalScrollBar()
        hbar = self.horizontalScrollBar()
        target_y = max(0, min(vbar.maximum(), pw.y() + hit_qrect.center().y() - vp_h // 2))
        target_x = max(0, min(hbar.maximum(), pw.x() + hit_qrect.center().x() - vp_w // 2))
        self._programmatic_scroll = True
        try:
            self.current_page = page_idx
            vbar.setValue(target_y)
            if hbar.maximum() > 0:
                hbar.setValue(target_x)
        finally:
            self._programmatic_scroll = False

    def commit_any_active_editor(self) -> None:
        for pw in list(self.page_widgets):
            if not shiboken6.isValid(pw):
                continue
            if pw.active_editor is not None:
                pw.commit_active_editor()
            pw.commit_active_form_editor()

    def wheelEvent(self, event) -> None:
        if event.modifiers() & Qt.ControlModifier:
            win = self.window()
            if hasattr(win, "step_zoom"):
                win.step_zoom(
                    1.1 if event.angleDelta().y() > 0 else 0.9,
                    anchor_pos=event.position(),
                )
                event.accept()
                return
        if event.modifiers() & Qt.ShiftModifier:
            hbar = self.horizontalScrollBar()
            delta = event.angleDelta().y() or event.angleDelta().x()
            if hbar.maximum() > 0 and delta:
                hbar.setValue(hbar.value() - delta)
                event.accept()
                return
        super().wheelEvent(event)


class MainWindow(QMainWindow):
    """Native Windows Personal PDF Suite main window (Acrobat-style compact layout)."""

    def __init__(self, initial_file: str | None = None):
        super().__init__()
        self.setWindowTitle("Personal PDF Suite — Windows Edition")
        self.resize(1320, 860)
        self.setAcceptDrops(True)

        icon_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "assets",
            "app-icon.ico",
        )
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        settings = QSettings("Personal", "Personal PDF Suite")
        self.dark_theme = self._as_bool(settings.value("darkTheme", False), False)
        self.two_up_view = self._as_bool(settings.value("twoUpView", False), False)
        self.two_up_cover_page = self._as_bool(settings.value("twoUpCoverPage", False), False)
        self.invert_pages = self._as_bool(settings.value("invertPages", False), False)
        saved_zm = str(settings.value("zoomMode", "Fit Width") or "Fit Width")
        self.default_zoom_mode = saved_zm if saved_zm in ("Fit Width", "Fit Page", "100%") else "Fit Width"
        saved_accent = str(settings.value("accentColor", "#ea2e3f") or "#ea2e3f")
        saved_hover = str(settings.value("accentHover", "#d22333") or "#d22333")
        self.accent_color = saved_accent if saved_accent.startswith("#") else "#ea2e3f"
        self.accent_hover = saved_hover if saved_hover.startswith("#") else "#d22333"

        self._ink_color = "#ef4444"
        self._ink_width = 3.0
        self._hl_color = "#eab308"
        self._hl_width = 14.0
        self._hl_opacity = 0.35
        self._text_color = "#000000"
        self._closed_file_paths: list[str] = []
        self.tool_state = {
            "tool": "select",
            "color": self._ink_color,
            "width": self._ink_width,
            "opacity": 1.0,
            "font_family": "Calibri",
            "font_size": 12,
        }
        self._pre_pan_tool: str = "select"
        self._pre_pan_mode: str = "view"
        self._active_editor: InPlaceTextEditor | None = None
        self._active_editor_page: PDFPageWidget | None = None
        self._suppress_add_text_revert: bool = False
        self._overlay_clipboard: tuple[str, object] | None = None
        self._overlay_clipboard_source: tuple[int, int] | None = None
        self._find_replace_dlg: FindReplaceDialog | None = None
        self._right_rail_buttons: list[tuple[QPushButton, str]] = []
        self._right_rail_tab_buttons: dict[int, tuple[QPushButton, str]] = {}
        self._prompt_on_close: bool = False
        self._resize_fit_timer = QTimer(self)
        self._resize_fit_timer.setSingleShot(True)
        self._resize_fit_timer.setInterval(55)
        self._resize_fit_timer.timeout.connect(self._flush_deferred_fit_render)

        self._build_ui()
        self._bind_shortcuts()
        self._apply_theme()
        self._sync_recent_ui(self._load_recent_files())
        self._sync_doc_actions()

        if initial_file and os.path.isfile(initial_file):
            self.open_pdf_path(initial_file)

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Single compact top header + optional contextual sub-bar
        self.ribbon = RibbonHeader(self)
        root.addWidget(self.ribbon)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        # Left Acrobat-style All-Tools vertical rail
        self.left_rail = LeftToolsRail(self)
        body.addWidget(self.left_rail)

        # Center area: Welcome Screen + Stacked Document Views (tabs live inside top bar!)
        self.center_host = QWidget()
        center_v = QVBoxLayout(self.center_host)
        center_v.setContentsMargins(0, 0, 0, 0)
        center_v.setSpacing(0)

        self.welcome_widget = self._build_welcome_widget()
        center_v.addWidget(self.welcome_widget)

        self.doc_stack = QStackedWidget()
        self.doc_stack.hide()
        center_v.addWidget(self.doc_stack)

        # Keep `.tabs` reference pointed to the inline tab bar for clean compatibility
        self.tabs: QTabBar = self.ribbon.inline_tabs
        self.tabs.tabCloseRequested.connect(self._request_close_tab)
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.tabs.tabMoved.connect(self._on_tab_moved)
        self.tabs.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tabs.customContextMenuRequested.connect(self._on_tab_context_menu)
        self.tabs.installEventFilter(self)

        body.addWidget(self.center_host, stretch=1)

        # Right collapsible Sidebar (Pages / Outline / Notes) + Acrobat-style Right Icon Rail
        self.sidebar = SidebarPanel(self)
        self.sidebar.hide()  # Hidden by default to maximize document area; toggled via right rail
        body.addWidget(self.sidebar)

        self.right_rail = self._build_right_nav_rail()
        body.addWidget(self.right_rail)

        root.addLayout(body, stretch=1)

        self.floating_bar = FloatingFormatBar(self)
        self.floating_bar.fontChanged.connect(lambda f: self._apply_to_active_editor(lambda ed: ed.set_font_family(f)))
        self.floating_bar.sizeChanged.connect(lambda s: self._apply_to_active_editor(lambda ed: ed.set_font_size_pt(s)))
        self.floating_bar.boldToggled.connect(lambda b: self._apply_to_active_editor(lambda ed: ed.toggle_bold(b)))
        self.floating_bar.italicToggled.connect(lambda i: self._apply_to_active_editor(lambda ed: ed.toggle_italic(i)))
        self.floating_bar.underlineToggled.connect(lambda u: self._apply_to_active_editor(lambda ed: ed.toggle_underline(u)))
        self.floating_bar.strikeToggled.connect(lambda s: self._apply_to_active_editor(lambda ed: ed.toggle_strike(s)))
        self.floating_bar.alignChanged.connect(lambda a: self._apply_to_active_editor(lambda ed: ed.set_alignment(a)))
        self.floating_bar.colorChanged.connect(lambda c: self._apply_to_active_editor(lambda ed: ed.set_text_color(c)))
        self.floating_bar.clearFormattingRequested.connect(
            lambda: self._apply_to_active_editor(lambda ed: ed.clear_formatting())
        )
        self.floating_bar.reflowToggled.connect(self._on_reflow_toggled)
        self.floating_bar.revertRequested.connect(lambda: self._finish_active_editor(commit=False))
        self.floating_bar.doneRequested.connect(lambda: self._finish_active_editor(commit=True))

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage("Ready — Open a PDF or load the Sample PDF")

        # Wire header & left rail signals
        self.left_rail.modeSelected.connect(self.set_mode)
        self.left_rail.toolAction.connect(self._on_tool_action)
        self.ribbon.newClicked.connect(self.new_blank_pdf)
        self.ribbon.openClicked.connect(self.open_file_dialog)
        self.ribbon.recentFileClicked.connect(self.open_pdf_path)
        self.ribbon.clearRecentClicked.connect(self._clear_recent_files)
        self.ribbon.saveClicked.connect(self.save_current_pdf)
        self.ribbon.saveAsClicked.connect(self.save_as_current_pdf)
        self.ribbon.printClicked.connect(self.print_current_pdf)
        self.ribbon.findReplaceClicked.connect(self.open_find_replace_dialog)
        self.ribbon.themeToggled.connect(self.toggle_theme)
        self.ribbon.accentChanged.connect(self.set_accent_theme)
        self.ribbon.propsClicked.connect(self.open_metadata_dialog)
        self.ribbon.undoClicked.connect(self.undo)
        self.ribbon.redoClicked.connect(self.redo)
        self.ribbon.prevPageClicked.connect(lambda: self.jump_page_delta(-1))
        self.ribbon.nextPageClicked.connect(lambda: self.jump_page_delta(1))
        self.ribbon.pageJumpRequested.connect(self.go_to_page)
        self.ribbon.zoomOutClicked.connect(lambda: self.step_zoom(0.85))
        self.ribbon.zoomInClicked.connect(lambda: self.step_zoom(1.15))
        self.ribbon.zoomModeChanged.connect(self.set_zoom_mode)
        self.ribbon.rotateCWClicked.connect(self.rotate_clockwise)
        self.ribbon.searchChanged.connect(self.run_search)
        self.ribbon.searchPrevClicked.connect(lambda: self.step_search(-1))
        self.ribbon.searchNextClicked.connect(lambda: self.step_search(1))
        self.ribbon.searchReturnPressed.connect(lambda back: self.step_search(-1 if back else 1))
        self.ribbon.searchCleared.connect(self._clear_search)
        self.ribbon.modeChanged.connect(self._on_mode_changed)
        self.ribbon.toolAction.connect(self._on_tool_action)
        self.ribbon.selection_bar.propertyChanged.connect(self._on_selection_property_changed)
        self.ribbon.selection_bar.editTextRequested.connect(self._on_selection_edit_text)
        self.ribbon.selection_bar.propertiesRequested.connect(self._on_selection_properties_dialog)
        self.ribbon.selection_bar.zOrderRequested.connect(self._on_selection_z_order)
        self.ribbon.selection_bar.deleteRequested.connect(self._on_selection_delete)
        self.ribbon.selection_bar.clearSelectionRequested.connect(lambda: self._clear_selected_items())

        self.sidebar.pageSelected.connect(self.go_to_page)
        self.sidebar.bookmarkAdded.connect(self._on_bookmark_added)
        self.sidebar.bookmarkRemoved.connect(self._on_bookmark_removed)
        self.sidebar.bookmarkRenamed.connect(self._on_bookmark_renamed)
        self.sidebar.pageActionRequested.connect(self._on_sidebar_page_action)
        self.sidebar.annotationJumpRequested.connect(self._on_sidebar_annot_jump)
        self.sidebar.annotationDeleteRequested.connect(self._on_sidebar_annot_delete)
        self.sidebar.layerToggled.connect(self._on_layer_toggled)
        self.sidebar.tabs.currentChanged.connect(lambda _idx: self._sync_right_rail_buttons())

    def _build_right_nav_rail(self) -> QFrame:
        rail = QFrame()
        rail.setObjectName("RightNavRail")
        rail.setFixedWidth(40)
        v = QVBoxLayout(rail)
        v.setContentsMargins(4, 8, 4, 8)
        v.setSpacing(6)

        for icon_name, tip, tab_idx in [
            ("pages", "Page Thumbnails", 0),
            ("bookmark", "Bookmarks & Outline", 1),
            ("notes", "Annotations & Edits", 2),
        ]:
            btn = QPushButton()
            btn.setObjectName("RailBtn")
            btn.setCheckable(True)
            btn.setFixedSize(32, 32)
            btn.setToolTip(tip)
            btn.clicked.connect(lambda _=False, ti=tab_idx: self._toggle_sidebar_tab(ti))
            self._right_rail_buttons.append((btn, icon_name))
            self._right_rail_tab_buttons[tab_idx] = (btn, icon_name)
            v.addWidget(btn)

        v.addStretch()

        btn_theme = QPushButton()
        btn_theme.setObjectName("RailBtn")
        btn_theme.setFixedSize(32, 32)
        btn_theme.setToolTip("Toggle Light / Dark Theme")
        btn_theme.clicked.connect(self.toggle_theme)
        self._right_rail_buttons.append((btn_theme, "theme"))
        v.addWidget(btn_theme)
        return rail

    def _sync_right_rail_buttons(self) -> None:
        is_open = self.sidebar.isVisible()
        cur_idx = self.sidebar.tabs.currentIndex()
        base_col = "#e2e8f0" if self.dark_theme else "#334155"
        for ti, (btn, icon_name) in self._right_rail_tab_buttons.items():
            active = is_open and ti == cur_idx
            btn.blockSignals(True)
            btn.setChecked(active)
            btn.blockSignals(False)
            btn.setIcon(make_icon(icon_name, "#ffffff" if active else base_col, 17))
            btn.setIconSize(QSize(17, 17))

    def _toggle_sidebar_tab(self, tab_idx: int) -> None:
        if self.sidebar.isVisible() and self.sidebar.tabs.currentIndex() == tab_idx:
            self.sidebar.hide()
        else:
            self.sidebar.tabs.setCurrentIndex(tab_idx)
            self.sidebar.show()
        self._sync_right_rail_buttons()
        if self.centralWidget() and self.centralWidget().layout():
            self.centralWidget().layout().activate()
        tab = self.current_tab()
        if tab and tab.zoom_mode in ("Fit Width", "Fit Page"):
            tab.refresh_all_pages(defer_render=False)
        if self._get_active_editor() is not None:
            self._position_floating_bar()

    def _build_welcome_widget(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setAlignment(Qt.AlignCenter)
        title = QLabel("Personal PDF Suite — Windows Edition")
        title.setStyleSheet("font-size: 24px; font-weight: 700;")
        title.setAlignment(Qt.AlignCenter)
        sub = QLabel("Native Vector PDF Editing, Reflow, Annotations, Signatures, Redaction & Organization")
        sub.setAlignment(Qt.AlignCenter)
        sub.setStyleSheet("font-size: 13px; color: #64748b; margin-bottom: 14px;")

        row = QHBoxLayout()
        row.setAlignment(Qt.AlignCenter)
        btn_open = QPushButton("Open PDF Document")
        btn_open.setObjectName("PrimaryBtn")
        btn_open.setMinimumHeight(38)
        btn_open.clicked.connect(self.open_file_dialog)
        btn_new = QPushButton("New Blank PDF")
        btn_new.setObjectName("PillBtn")
        btn_new.setMinimumHeight(38)
        btn_new.clicked.connect(self.new_blank_pdf)
        btn_sample = QPushButton("Load Sample PDF")
        btn_sample.setObjectName("PillBtn")
        btn_sample.setMinimumHeight(38)
        btn_sample.clicked.connect(self.load_sample_pdf)
        row.addWidget(btn_open)
        row.addWidget(btn_new)
        row.addWidget(btn_sample)

        hint = QLabel("Tip: You can also drag and drop a PDF file anywhere into this window.")
        hint.setAlignment(Qt.AlignCenter)
        hint.setStyleSheet("font-size: 12px; color: #64748b; margin-top: 10px;")

        self._welcome_recent_group = QWidget()
        self._welcome_recent_layout = QVBoxLayout(self._welcome_recent_group)
        self._welcome_recent_layout.setContentsMargins(0, 14, 0, 0)
        self._welcome_recent_layout.setSpacing(6)
        self._welcome_recent_layout.setAlignment(Qt.AlignCenter)
        rec_lbl = QLabel("Recent Files")
        rec_lbl.setAlignment(Qt.AlignCenter)
        rec_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: #64748b;")
        self._welcome_recent_label = rec_lbl
        self._welcome_recent_layout.addWidget(rec_lbl)
        self._welcome_recent_buttons_box = QVBoxLayout()
        self._welcome_recent_buttons_box.setSpacing(4)
        self._welcome_recent_buttons_box.setAlignment(Qt.AlignCenter)
        self._welcome_recent_layout.addLayout(self._welcome_recent_buttons_box)
        self.btn_welcome_clear_recent = QPushButton("Clear Recent Files")
        self.btn_welcome_clear_recent.setObjectName("PillBtn")
        self.btn_welcome_clear_recent.clicked.connect(self._clear_recent_files)
        self._welcome_recent_layout.addWidget(self.btn_welcome_clear_recent, alignment=Qt.AlignCenter)
        self._welcome_recent_group.hide()

        v.addWidget(title)
        v.addWidget(sub)
        v.addLayout(row)
        v.addWidget(hint)
        v.addWidget(self._welcome_recent_group)
        return w

    def _bind_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+N"), self, activated=self.new_blank_pdf)
        QShortcut(QKeySequence("Ctrl+O"), self, activated=self.open_file_dialog)
        QShortcut(QKeySequence("Ctrl+S"), self, activated=self.save_current_pdf)
        QShortcut(QKeySequence("Ctrl+Shift+S"), self, activated=self.save_as_current_pdf)
        QShortcut(QKeySequence("Ctrl+P"), self, activated=self.print_current_pdf)
        QShortcut(QKeySequence("Ctrl+W"), self, activated=lambda: self._request_close_tab(self.tabs.currentIndex()))
        QShortcut(QKeySequence("Ctrl+Shift+T"), self, activated=self._reopen_last_closed_tab)
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self._focus_search)
        QShortcut(QKeySequence("Ctrl+G"), self, activated=self._focus_go_to_page)
        QShortcut(QKeySequence("Ctrl+H"), self, activated=self.open_find_replace_dialog)
        QShortcut(QKeySequence("Ctrl+K"), self, activated=self.open_command_palette)
        QShortcut(QKeySequence("F3"), self, activated=lambda: self.step_search(1))
        QShortcut(QKeySequence("Shift+F3"), self, activated=lambda: self.step_search(-1))
        QShortcut(QKeySequence("Ctrl+A"), self, activated=self._shortcut_select_all)
        QShortcut(QKeySequence("Ctrl+C"), self, activated=self._shortcut_copy)
        QShortcut(QKeySequence("Ctrl+V"), self, activated=self._shortcut_paste)
        QShortcut(QKeySequence("Ctrl+D"), self, activated=self._duplicate_selected_item)
        QShortcut(QKeySequence("Ctrl+Z"), self, activated=self._shortcut_undo)
        QShortcut(QKeySequence("Ctrl+Y"), self, activated=self._shortcut_redo)
        QShortcut(QKeySequence("Ctrl+Shift+Z"), self, activated=self._shortcut_redo)
        QShortcut(QKeySequence("Ctrl+="), self, activated=lambda: self.step_zoom(1.15))
        QShortcut(QKeySequence("Ctrl++"), self, activated=lambda: self.step_zoom(1.15))
        QShortcut(QKeySequence("Ctrl+-"), self, activated=lambda: self.step_zoom(0.85))
        QShortcut(QKeySequence("Ctrl+0"), self, activated=lambda: self.set_zoom_mode("Fit Width"))
        QShortcut(QKeySequence("Ctrl+1"), self, activated=lambda: self.set_zoom_mode("100%"))
        QShortcut(QKeySequence("Ctrl+2"), self, activated=lambda: self.set_zoom_mode("Fit Page"))
        QShortcut(QKeySequence("Ctrl+Shift+2"), self, activated=self.toggle_two_up_mode)
        QShortcut(QKeySequence("Ctrl+Shift+I"), self, activated=self.toggle_invert_pages)
        QShortcut(QKeySequence("Ctrl+R"), self, activated=lambda: self._shortcut_rotate_view(90))
        QShortcut(QKeySequence("Ctrl+Shift+R"), self, activated=lambda: self._shortcut_rotate_view(-90))
        QShortcut(QKeySequence("Alt+Right"), self, activated=lambda: self._navigate_page("next"))
        QShortcut(QKeySequence("Ctrl+PgDown"), self, activated=lambda: self._navigate_page("next"))
        QShortcut(QKeySequence("Alt+Left"), self, activated=lambda: self._navigate_page("prev"))
        QShortcut(QKeySequence("Ctrl+PgUp"), self, activated=lambda: self._navigate_page("prev"))
        QShortcut(QKeySequence("Ctrl+Home"), self, activated=lambda: self._navigate_page("first"))
        QShortcut(QKeySequence("Ctrl+End"), self, activated=lambda: self._navigate_page("last"))
        QShortcut(QKeySequence("Ctrl+Shift+H"), self, activated=self._highlight_current_selection)
        QShortcut(QKeySequence("Ctrl+B"), self, activated=self._shortcut_add_bookmark)
        QShortcut(QKeySequence("Ctrl+Tab"), self, activated=lambda: self._cycle_tab(1))
        QShortcut(QKeySequence("Ctrl+Shift+Tab"), self, activated=lambda: self._cycle_tab(-1))
        QShortcut(QKeySequence("Ctrl+Backtab"), self, activated=lambda: self._cycle_tab(-1))

    def _highlight_current_selection(self) -> None:
        if self._focused_text_input() is not None:
            return
        tab = self.current_tab()
        if tab is None:
            return
        any_marked = False
        for pw in tab.page_widgets:
            if shiboken6.isValid(pw) and pw.get_selected_quads():
                pw._create_markup_from_selection("highlight")
                any_marked = True
        if any_marked:
            self.status_bar.showMessage("Highlighted selected text")

    def _navigate_page(self, direction: str) -> None:
        if self._focused_text_input() is not None:
            return
        tab = self.current_tab()
        if tab is None or tab.engine.page_count <= 0:
            return
        total = tab.engine.page_count
        if direction == "next":
            self.go_to_page(min(total - 1, tab.current_page + 1))
        elif direction == "prev":
            self.go_to_page(max(0, tab.current_page - 1))
        elif direction == "first":
            self.go_to_page(0)
        elif direction == "last":
            self.go_to_page(total - 1)

    def _shortcut_add_bookmark(self) -> None:
        fw = self._focused_text_input()
        if fw is not None:
            if hasattr(fw, "toggle_bold"):
                fw.toggle_bold()
            return
        tab = self.current_tab()
        if tab is None or tab.engine.page_count <= 0:
            return
        self.sidebar._on_add_bookmark()

    def _focus_search(self) -> None:
        if self.current_tab() is None:
            return
        self.ribbon.search_input.setFocus()
        self.ribbon.search_input.selectAll()

    def _focus_go_to_page(self) -> None:
        tab = self.current_tab()
        if tab is None or tab.engine.page_count <= 0:
            return
        self.ribbon.page_input.setFocus()
        self.ribbon.page_input.selectAll()
        self.status_bar.showMessage("Enter page number (Esc to cancel)", 3000)

    def _cycle_tab(self, delta: int) -> None:
        count = self.tabs.count()
        if count > 1:
            self.tabs.setCurrentIndex((self.tabs.currentIndex() + delta) % count)

    def _focused_text_input(self):
        """Return the focused text/line editor inside this window when visible."""
        app_fw = QApplication.focusWidget()
        if isinstance(app_fw, (QTextEdit, QLineEdit)) and app_fw.isVisible() and app_fw.window() is self:
            return app_fw
        win_fw = self.focusWidget()
        if isinstance(win_fw, (QTextEdit, QLineEdit)) and win_fw.isVisible():
            return win_fw
        return None

    def _shortcut_undo(self) -> None:
        fw = self._focused_text_input()
        if fw is not None:
            fw.undo()
            return
        self.undo()

    def _shortcut_redo(self) -> None:
        fw = self._focused_text_input()
        if fw is not None:
            fw.redo()
            return
        self.redo()

    def _shortcut_select_all(self) -> None:
        fw = self._focused_text_input()
        if fw is not None:
            fw.selectAll()
            return
        tab = self.current_tab()
        if tab is None or not (0 <= tab.current_page < len(tab.page_widgets)):
            return
        pw = tab.page_widgets[tab.current_page]
        count = pw.select_all_text()
        if count > 0:
            self.status_bar.showMessage(f"Selected all text on Page {tab.current_page + 1}")
        else:
            self.status_bar.showMessage(f"No selectable text on Page {tab.current_page + 1}")

    def _shortcut_copy(self) -> None:
        fw = self._focused_text_input()
        if fw is not None:
            fw.copy()
            return
        tab = self.current_tab()
        if tab is not None:
            texts = [pw.get_selected_text() for pw in tab.page_widgets if pw.get_selected_text()]
            joined = "\n".join(texts).strip()
            if joined:
                healed = heal_pdf_text(joined)
                QApplication.clipboard().setText(healed)
                self.status_bar.showMessage(f"Copied {len(healed)} characters to clipboard")
                return
            _pw, item, kind = self._selected_item_context(tab)
            if item is not None and kind in ("stamp", "shape", "ink", "note", "whiteout", "redact", "textbox"):
                self._overlay_clipboard = (kind, copy.deepcopy(item))
                self._overlay_clipboard_source = (id(tab), _pw.page_idx)
                self.status_bar.showMessage("Copied selected item — press Ctrl+V to paste")

    def _shortcut_paste(self) -> None:
        fw = self._focused_text_input()
        if fw is not None:
            fw.paste()
            return
        tab = self.current_tab()
        if tab is None or self._overlay_clipboard is None or tab.engine.page_count <= 0:
            return
        kind, src_item = self._overlay_clipboard
        same_target = self._overlay_clipboard_source == (id(tab), tab.current_page)
        offset = 16.0 if same_target else 0.0
        self._paste_overlay_item(tab, kind, src_item, tab.current_page, offset=offset)

    def _duplicate_selected_item(self) -> None:
        if self._focused_text_input() is not None:
            return
        tab = self.current_tab()
        if tab is None:
            return
        pw, item, kind = self._selected_item_context(tab)
        if pw is None or item is None or kind not in ("stamp", "shape", "ink", "note", "whiteout", "redact", "textbox"):
            return
        self._paste_overlay_item(tab, kind, item, pw.page_idx, offset=16.0)

    def _on_duplicate_requested(self, tab: DocumentTab, page_widget: PDFPageWidget, item: object) -> None:
        kind, _ = page_widget._store_for_overlay_item(item)
        if kind in ("stamp", "shape", "ink", "note", "whiteout", "redact", "textbox"):
            self._paste_overlay_item(tab, kind, item, page_widget.page_idx, offset=16.0)

    @staticmethod
    def _shifted_axis_delta(lo: float, hi: float, limit: float, offset: float) -> float:
        if hi + offset <= limit:
            return offset
        if lo - offset >= 0.0:
            return -offset
        return max(-lo, min(limit - hi, offset))

    @classmethod
    def _clone_overlay_for_page(
        cls,
        kind: str,
        src_item: object,
        target_page: int,
        page_w: float,
        page_h: float,
        offset: float = 16.0,
    ) -> object:
        clone = copy.deepcopy(src_item)
        clone.page_idx = target_page
        if hasattr(clone, "item_id"):
            clone.item_id = uuid.uuid4().hex[:12]
        if hasattr(clone, "locked"):
            clone.locked = False

        if kind == "note" and isinstance(clone, StickyNote):
            dx = cls._shifted_axis_delta(clone.x - 12.0, clone.x + 12.0, page_w, offset)
            dy = cls._shifted_axis_delta(clone.y - 12.0, clone.y + 12.0, page_h, offset)
            clone.pos = (
                max(12.0, min(page_w - 12.0, clone.x + dx)),
                max(12.0, min(page_h - 12.0, clone.y + dy)),
            )
        elif kind == "ink" and getattr(clone, "points", None):
            xs = [p[0] for p in clone.points]
            ys = [p[1] for p in clone.points]
            dx = cls._shifted_axis_delta(min(xs), max(xs), page_w, offset)
            dy = cls._shifted_axis_delta(min(ys), max(ys), page_h, offset)
            clone.points = [(x + dx, y + dy) for x, y in clone.points]
        elif hasattr(clone, "rect"):
            x0, y0, x1, y1 = clone.rect
            min_x, max_x = min(x0, x1), max(x0, x1)
            min_y, max_y = min(y0, y1), max(y0, y1)
            dx = cls._shifted_axis_delta(min_x, max_x, page_w, offset)
            dy = cls._shifted_axis_delta(min_y, max_y, page_h, offset)
            clone.rect = (x0 + dx, y0 + dy, x1 + dx, y1 + dy)
        return clone

    def _paste_overlay_item(
        self,
        tab: DocumentTab,
        kind: str,
        src_item: object,
        target_page: int,
        offset: float = 16.0,
    ) -> object | None:
        if not (0 <= target_page < tab.engine.page_count):
            return None
        pw_pt, ph_pt = tab.engine.get_page_size(target_page)
        clone = self._clone_overlay_for_page(kind, src_item, target_page, pw_pt, ph_pt, offset=offset)
        store = self._store_for_kind(tab.engine, kind)
        store.setdefault(target_page, []).append(clone)
        self._on_annot_added(tab, target_page, kind, clone)
        if 0 <= target_page < len(tab.page_widgets):
            pw = tab.page_widgets[target_page]
            self._clear_selected_items(tab, except_pw=pw)
            pw.selected_item = clone
            if self.tool_state["tool"] not in ("select", "edit_text", "move"):
                self._set_active_tool("select")
            pw.update()
            bounds = pw._annotation_bounds(clone)
            if bounds is not None:
                tab.scroll_to_rect(target_page, bounds)
        self._sync_selection_bar()
        self.status_bar.showMessage(f"Placed copy on Page {target_page + 1}")
        return clone

    @staticmethod
    def _as_bool(val: object, default: bool = False) -> bool:
        if isinstance(val, bool):
            return val
        if isinstance(val, str):
            return val.strip().lower() in ("1", "true", "yes", "on")
        if isinstance(val, int):
            return val != 0
        return default

    def _apply_theme(self) -> None:
        self.setStyleSheet(build_stylesheet(self.dark_theme, self.accent_color, self.accent_hover))
        self.ribbon.refresh_icon_theme(self.dark_theme)
        self.ribbon.sync_theme_menu(self.dark_theme, self.accent_color)
        self.left_rail.refresh_icon_theme(self.dark_theme)
        col = "#e2e8f0" if self.dark_theme else "#334155"
        for btn, icon_name in self._right_rail_buttons:
            btn.setIcon(make_icon(icon_name, col, 17))
            btn.setIconSize(QSize(17, 17))
        self._sync_right_rail_buttons()
        self.floating_bar.adjustSize()
        if self._get_active_editor() is not None:
            self._position_floating_bar()

    def set_mode(self, mode: str) -> None:
        self.left_rail.set_active_mode(mode)
        self.ribbon.set_mode(mode)

    def toggle_theme(self) -> None:
        self.dark_theme = not self.dark_theme
        settings = QSettings("Personal", "Personal PDF Suite")
        settings.setValue("darkTheme", self.dark_theme)
        settings.sync()
        self._apply_theme()
        self.status_bar.showMessage("Dark theme active" if self.dark_theme else "Light theme active")

    def set_accent_theme(self, color: str, hover: str) -> None:
        self.accent_color = color
        self.accent_hover = hover
        settings = QSettings("Personal", "Personal PDF Suite")
        settings.setValue("accentColor", color)
        settings.setValue("accentHover", hover)
        settings.sync()
        self._apply_theme()
        for i in range(self.doc_stack.count()):
            w = self.doc_stack.widget(i)
            if isinstance(w, DocumentTab):
                w.accent_color = color
                for pw in w.page_widgets:
                    pw.accent_color = color
                    pw.update()

    def current_tab(self) -> DocumentTab | None:
        w = self.doc_stack.currentWidget()
        return w if isinstance(w, DocumentTab) else None

    def open_file_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open PDF Document", "", "PDF Files (*.pdf)")
        if path:
            self.open_pdf_path(path)

    def open_pdf_path(self, path: str) -> DocumentTab | None:
        norm = os.path.normcase(os.path.abspath(path))
        for i in range(self.tabs.count()):
            existing = self.tabs.tabData(i)
            if isinstance(existing, DocumentTab) and existing.engine.file_path:
                if os.path.normcase(os.path.abspath(existing.engine.file_path)) == norm:
                    self.tabs.setCurrentIndex(i)
                    self.status_bar.showMessage(f"Switched to open document: {existing.engine.name}")
                    return existing
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as err:
            if not os.path.isfile(path):
                self._remove_recent_file(path)
            QMessageBox.critical(self, "Open PDF", f"Could not read file:\n{err}")
            return None
        return self.open_pdf_bytes(data, os.path.basename(path), file_path=path)

    def open_pdf_bytes(self, data: bytes, name: str, file_path: str | None = None) -> DocumentTab | None:
        name = (name or "").strip() or "document.pdf"
        try:
            engine = PDFDocumentEngine(data, name=name, file_path=file_path)
        except Exception as err:
            QMessageBox.critical(self, "Open PDF", f"Could not open PDF document:\n{err}")
            return None
        while engine.needs_password:
            pw, ok = QInputDialog.getText(
                self, "Encrypted PDF", f"Enter password for {name}:", echo=QLineEdit_Password()
            )
            if not ok:
                return None
            if not engine.authenticate(pw):
                QMessageBox.warning(self, "Incorrect Password", "The password you entered is incorrect.")

        tab = DocumentTab(engine, self.accent_color, self)
        tab.two_up = self.two_up_view
        tab.cover_page = self.two_up_cover_page
        tab.invert_pages = self.invert_pages
        if self.default_zoom_mode == "100%":
            tab.zoom_mode = "custom"
            tab.zoom = 1.0
        else:
            tab.zoom_mode = self.default_zoom_mode
        tab.verticalScrollBar().valueChanged.connect(lambda _v, t=tab: self._on_scroll(t))
        self.welcome_widget.hide()
        self.doc_stack.show()
        self.doc_stack.addWidget(tab)
        idx = self.tabs.addTab(self._escape_mnemonic(name))
        self.tabs.setTabData(idx, tab)
        self._update_tab_tooltip(tab, idx)
        self.tabs.setCurrentIndex(idx)
        self.doc_stack.setCurrentWidget(tab)
        self._rebuild_tab_pages(tab)
        self.sidebar.set_engine(engine, 0)
        self.ribbon.update_page_info(0, engine.page_count, self._page_label_for(engine, 0))
        self.ribbon.set_zoom_label("100%" if tab.zoom_mode == "custom" else tab.zoom_mode)
        self._update_search_label(tab)
        if file_path:
            self._record_recent_file(file_path)
        self._sync_doc_actions(tab)
        page_lbl = "page" if engine.page_count == 1 else "pages"
        self.status_bar.showMessage(f"Opened {name} ({engine.page_count} {page_lbl})")
        return tab

    def new_blank_pdf(self) -> DocumentTab | None:
        return self.open_pdf_bytes(create_blank_pdf_bytes(), "Untitled.pdf")

    def load_sample_pdf(self) -> DocumentTab | None:
        return self.open_pdf_bytes(create_sample_pdf_bytes(), "Sample_Document.pdf")

    def _load_recent_files(self) -> list[str]:
        raw = QSettings("Personal", "Personal PDF Suite").value("recentFiles", [])
        if isinstance(raw, str):
            raw = [raw] if raw else []
        seen: set[str] = set()
        result: list[str] = []
        for p in raw or []:
            if not isinstance(p, str) or not os.path.isfile(p):
                continue
            key = os.path.normcase(os.path.abspath(p))
            if key in seen:
                continue
            seen.add(key)
            result.append(p)
            if len(result) >= 8:
                break
        return result

    def _sync_recent_ui(self, paths: list[str]) -> None:
        self.ribbon.update_recent_files(paths)
        box = getattr(self, "_welcome_recent_buttons_box", None)
        grp = getattr(self, "_welcome_recent_group", None)
        if box is None or grp is None:
            return
        while box.count():
            it = box.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()
        if not paths:
            lbl = getattr(self, "_welcome_recent_label", None)
            if lbl is not None:
                lbl.setText("Recent Files")
            grp.hide()
            return
        lbl = getattr(self, "_welcome_recent_label", None)
        if lbl is not None:
            lbl.setText(f"Recent Files ({len(paths)})")
        for fp in paths[:5]:
            btn = QPushButton(self._escape_mnemonic(os.path.basename(fp) or fp))
            btn.setObjectName("PillBtn")
            btn.setToolTip(fp)
            btn.clicked.connect(lambda _chk=False, p=fp: self.open_pdf_path(p))
            box.addWidget(btn)
        grp.show()

    def _record_recent_file(self, path: str) -> None:
        norm = os.path.abspath(path)
        if not os.path.isfile(norm):
            return
        cur = [p for p in self._load_recent_files() if os.path.normcase(p) != os.path.normcase(norm)]
        updated = [norm] + cur[:7]
        QSettings("Personal", "Personal PDF Suite").setValue("recentFiles", updated)
        self._sync_recent_ui(updated)

    def _remove_recent_file(self, path: str) -> None:
        norm = os.path.normcase(os.path.abspath(path))
        updated = [p for p in self._load_recent_files() if os.path.normcase(p) != norm]
        QSettings("Personal", "Personal PDF Suite").setValue("recentFiles", updated)
        self._sync_recent_ui(updated)

    def _clear_recent_files(self) -> None:
        QSettings("Personal", "Personal PDF Suite").setValue("recentFiles", [])
        self._sync_recent_ui([])
        self.status_bar.showMessage("Cleared recent files list")

    @staticmethod
    def _escape_mnemonic(text: str) -> str:
        """Escape single ampersands so Qt labels, tabs, and menus do not render mnemonics."""
        return (text or "").replace("&", "&&")

    def _apply_doc_action_state(
        self, *, has_doc: bool, can_undo: bool, can_redo: bool
    ) -> None:
        self.ribbon.update_doc_action_state(
            has_doc=has_doc, can_undo=can_undo, can_redo=can_redo
        )
        self.left_rail.btn_copy.setEnabled(has_doc)

    def _sync_window_title(self, tab: DocumentTab | None = None) -> None:
        if tab is None:
            self.setWindowTitle("Personal PDF Suite — Windows Edition")
            return
        prefix = "*" if tab.dirty else ""
        self.setWindowTitle(f"{tab.engine.name}{prefix} — Personal PDF Suite")

    def _sync_doc_actions(self, tab: DocumentTab | None = None) -> None:
        cur = tab if tab is not None else self.current_tab()
        has_doc = bool(cur is not None and cur.engine.page_count > 0)
        can_undo = bool(cur is not None and cur.undo_stack)
        can_redo = bool(cur is not None and cur.redo_stack)
        self._apply_doc_action_state(
            has_doc=has_doc, can_undo=can_undo, can_redo=can_redo
        )
        self._sync_window_title(cur if has_doc else None)

    def _update_tab_tooltip(self, tab: DocumentTab, idx: int | None = None) -> None:
        if idx is None:
            for i in range(self.tabs.count()):
                if self.tabs.tabData(i) is tab:
                    idx = i
                    break
        if idx is None or not (0 <= idx < self.tabs.count()):
            return
        pages = tab.engine.page_count
        page_lbl = "page" if pages == 1 else "pages"
        base = tab.engine.file_path or tab.engine.name
        dirty_suffix = " • Unsaved changes" if tab.dirty else ""
        self.tabs.setTabToolTip(idx, f"{base} ({pages} {page_lbl}{dirty_suffix})")

    def _set_tab_dirty(self, tab: DocumentTab, dirty: bool = True) -> None:
        tab.dirty = dirty
        title = self._escape_mnemonic(f"* {tab.engine.name}" if dirty else tab.engine.name)
        for i in range(self.tabs.count()):
            if self.tabs.tabData(i) is tab:
                self.tabs.setTabText(i, title)
                self._update_tab_tooltip(tab, i)
                break
        if tab is self.current_tab():
            self._sync_doc_actions(tab)

    def _consume_bookmark_before(self) -> list[tuple[str, int]] | None:
        before = self.sidebar._last_bookmarks_before
        self.sidebar._last_bookmarks_before = None
        return list(before) if before is not None else None

    def _record_bookmark_undo(
        self, tab: DocumentTab, before: list[tuple[str, int]], page_idx: int
    ) -> None:
        after = list(tab.engine.custom_bookmarks)
        tab.undo_stack.append(
            _UndoEntry(
                kind="bookmarks",
                page_idx=page_idx,
                payload=after,
                previous_payload=before,
                action="modify",
            )
        )
        tab.redo_stack.clear()
        self._set_tab_dirty(tab, tab.base_modified or bool(tab.undo_stack))

    def _on_bookmark_added(self, title: str, page_idx: int) -> None:
        tab = self.current_tab()
        before = self._consume_bookmark_before()
        if tab is not None:
            if before is None:
                before = list(tab.engine.custom_bookmarks)
                for idx in range(len(before) - 1, -1, -1):
                    if before[idx] == (title, page_idx):
                        before.pop(idx)
                        break
            self._record_bookmark_undo(tab, before, page_idx)
        self.status_bar.showMessage(f"Bookmark added: {title} (Page {page_idx + 1})")

    def _on_bookmark_removed(self, title: str, page_idx: int) -> None:
        tab = self.current_tab()
        before = self._consume_bookmark_before()
        if tab is not None:
            if before is None:
                before = list(tab.engine.custom_bookmarks) + [(title, page_idx)]
            self._record_bookmark_undo(tab, before, page_idx)
        self.status_bar.showMessage(f"Bookmark removed: {title} (Page {page_idx + 1})")

    def _on_bookmark_renamed(self, old_title: str, new_title: str, page_idx: int) -> None:
        tab = self.current_tab()
        before = self._consume_bookmark_before()
        if tab is not None:
            if before is None:
                before = list(tab.engine.custom_bookmarks)
                for idx in range(len(before) - 1, -1, -1):
                    if before[idx] == (new_title, page_idx):
                        before[idx] = (old_title, page_idx)
                        break
            self._record_bookmark_undo(tab, before, page_idx)
        self.status_bar.showMessage(f"Bookmark renamed: {old_title} -> {new_title} (Page {page_idx + 1})")

    def _on_sidebar_page_action(self, action: str, page_idx: int) -> None:
        tab = self.current_tab()
        if tab is None or tab.engine.page_count <= 0:
            return
        total = tab.engine.page_count
        if not (0 <= page_idx < total):
            return
        cur_bytes = tab.engine.build_final_pdf_bytes()
        ops = [PageOp(original_index=i) for i in range(total)]
        target_page = page_idx
        if action == "rotate_cw":
            ops[page_idx] = PageOp(original_index=page_idx, rotation_delta=90)
        elif action == "rotate_ccw":
            ops[page_idx] = PageOp(original_index=page_idx, rotation_delta=-90)
        elif action == "insert_blank_after":
            ops.insert(page_idx + 1, PageOp(original_index=None))
            target_page = page_idx + 1
        elif action == "duplicate":
            ops.insert(page_idx + 1, PageOp(original_index=page_idx))
            target_page = page_idx + 1
        elif action == "delete":
            if total <= 1:
                QMessageBox.warning(self, "Delete Page", "At least one page must remain in the document.")
                return
            ops.pop(page_idx)
            target_page = min(page_idx, len(ops) - 1)
        else:
            return
        new_bytes = organize_pages(cur_bytes, ops)
        self._replace_tab_document(tab, new_bytes, mark_dirty=True, record_undo=True)
        self.go_to_page(target_page)
        self.status_bar.showMessage(f"Updated Page {page_idx + 1} ({action.replace('_', ' ')})")

    def _on_sidebar_annot_jump(self, page_idx: int, rect_obj: object) -> None:
        tab = self.current_tab()
        if tab is None or not (0 <= page_idx < tab.engine.page_count):
            return
        if isinstance(rect_obj, (tuple, list)) and len(rect_obj) == 4:
            tab.scroll_to_rect(page_idx, tuple(float(v) for v in rect_obj))
            self.ribbon.update_page_info(page_idx, tab.engine.page_count)
            self.sidebar.set_current_page(page_idx)
        else:
            self.go_to_page(page_idx)

    def _on_sidebar_annot_delete(self, page_idx: int, kind: str, payload: object) -> None:
        tab = self.current_tab()
        if tab is None or not (0 <= page_idx < tab.engine.page_count):
            return
        if kind == "in_place_edit" and hasattr(payload, "block_id"):
            removed = tab.engine.remove_in_place_edit(page_idx, payload.block_id)
            if removed is not None:
                tab.undo_stack.append(
                    _UndoEntry(
                        kind="batch_in_place_edits",
                        page_idx=page_idx,
                        payload=[],
                        previous_payload=[(None, removed)],
                        action="batch_in_place_edits",
                    )
                )
                tab.redo_stack.clear()
                self._rebuild_tab_pages(tab)
                self.sidebar.refresh_thumbnails()
                self._refresh_tab_search_after_doc_change(tab)
        elif kind == "ink_group" and isinstance(payload, list):
            removed_strokes = list(payload)
            strokes = tab.engine.ink_strokes.get(page_idx, [])
            for st in removed_strokes:
                if st in strokes:
                    strokes.remove(st)
            if removed_strokes:
                tab.undo_stack.append(
                    _UndoEntry(kind="ink_group", page_idx=page_idx, payload=removed_strokes, action="remove")
                )
                tab.redo_stack.clear()
                if 0 <= page_idx < len(tab.page_widgets):
                    pw = tab.page_widgets[page_idx]
                    if pw.selected_item in removed_strokes:
                        pw.selected_item = None
                    pw.update()
        elif kind == "form_value" and isinstance(payload, int):
            old_val = tab.engine.form_values.get((page_idx, payload))
            tab.engine.remove_form_value(page_idx, payload)
            had_prev = any(
                e.action == "form_value" and e.page_idx == page_idx and e.payload == payload
                for e in tab.undo_stack
            )
            tab.undo_stack.append(
                _UndoEntry(
                    kind="form_value",
                    page_idx=page_idx,
                    payload=payload,
                    previous_payload=(had_prev, old_val),
                    action="form_value",
                    new_value=None,
                )
            )
            tab.redo_stack.clear()
            if 0 <= page_idx < len(tab.page_widgets):
                tab.page_widgets[page_idx].refresh_render()
            self.sidebar.refresh_thumbnails()
        else:
            store = self._store_for_kind(tab.engine, kind)
            lst = store.get(page_idx, [])
            if payload in lst:
                lst.remove(payload)
                if 0 <= page_idx < len(tab.page_widgets):
                    pw = tab.page_widgets[page_idx]
                    if pw.selected_item is payload:
                        pw.selected_item = None
                    pw.update()
                tab.undo_stack.append(_UndoEntry(kind=kind, page_idx=page_idx, payload=payload, action="remove"))
                tab.redo_stack.clear()
            else:
                return
        self._set_tab_dirty(tab, tab.base_modified or bool(tab.undo_stack))
        self.sidebar.refresh_annotations()
        self._sync_selection_bar()
        self.status_bar.showMessage(f"Removed item from Page {page_idx + 1}")

    def _callbacks_for(self, tab: DocumentTab) -> dict:
        return {
            "editor_opened": lambda pw, ed: self._on_editor_opened(tab, pw, ed),
            "editor_closed": lambda pw, ed: self._on_editor_closed(pw, ed),
            "edit_committed": lambda pno, op: self._on_in_place_edit_committed(tab, pno, op),
            "annot_added": lambda pno, kind, item: self._on_annot_added(tab, pno, kind, item),
            "annot_removed": lambda pno, kind, item: self._on_annot_removed(tab, pno, kind, item),
            "annot_modified": lambda pno, kind, item, prop, old_v, new_v: self._on_annot_modified(
                tab, pno, kind, item, prop, old_v, new_v
            ),
            "item_selected": lambda pw, item: self._on_item_selected(tab, pw, item),
            "duplicate_requested": lambda pw, item: self._on_duplicate_requested(tab, pw, item),
            "apply_redactions": lambda: self.apply_pending_redactions(tab),
            "link_clicked": lambda lnk: self._on_link_clicked(tab, lnk),
            "form_edited": lambda pno, w_idx, old_v, new_v: self._on_form_field_edited(
                tab, pno, w_idx, old_v, new_v
            ),
            "page_interacted": lambda pno: self._on_page_interacted(tab, pno),
        }

    def _rebuild_tab_pages(self, tab: DocumentTab) -> None:
        tab.rebuild_pages(self.tool_state, self._callbacks_for(tab))
        self.ribbon.update_page_info(tab.current_page, tab.engine.page_count)
        if tab is self.current_tab():
            self._sync_selection_bar()

    def _on_tab_moved(self, from_idx: int, to_idx: int) -> None:
        w = self.doc_stack.widget(from_idx)
        if w is None:
            return
        cur_tab = self.tabs.tabData(self.tabs.currentIndex())
        self.doc_stack.blockSignals(True)
        try:
            self.doc_stack.removeWidget(w)
            self.doc_stack.insertWidget(to_idx, w)
            if isinstance(cur_tab, DocumentTab):
                self.doc_stack.setCurrentWidget(cur_tab)
        finally:
            self.doc_stack.blockSignals(False)

    @staticmethod
    def _page_label_for(engine: PDFDocumentEngine, page_idx: int) -> str:
        labels = engine.get_page_labels()
        return labels[page_idx] if 0 <= page_idx < len(labels) else ""

    def _on_tab_changed(self, idx: int) -> None:
        prev_tab = self.current_tab()
        if prev_tab is not None:
            prev_tab.commit_any_active_editor()
        page = self._get_active_editor_page()
        if page is not None:
            page.commit_active_editor()
        self._hide_floating_bar()
        self._set_find_replace_status("")
        if idx < 0 or idx >= self.doc_stack.count():
            self.sidebar.set_engine(None)
            self.ribbon.update_page_info(0, 0)
            self.ribbon.lbl_search_count.setText("0/0")
            self.ribbon.selection_bar.sync_from_item(None)
            self._apply_doc_action_state(has_doc=False, can_undo=False, can_redo=False)
            self._sync_window_title(None)
            self.doc_stack.hide()
            self.welcome_widget.show()
            return
        tab = self.tabs.tabData(idx)
        if not isinstance(tab, DocumentTab):
            w = self.doc_stack.widget(idx)
            tab = w if isinstance(w, DocumentTab) else None
        if tab is None:
            return
        self.doc_stack.setCurrentWidget(tab)
        if tab.zoom_mode in ("Fit Width", "Fit Page"):
            fit_z = tab.calculate_fit_zoom()
            if abs(fit_z - tab.zoom) > 1e-3:
                tab.refresh_all_pages(defer_render=False)
        self.sidebar.set_engine(tab.engine, tab.current_page, rotation=tab.rotation)
        self.ribbon.update_page_info(tab.current_page, tab.engine.page_count)
        self.ribbon.set_zoom_label(
            tab.zoom_mode if tab.zoom_mode in ("Fit Width", "Fit Page") else f"{int(round(tab.zoom * 100))}%"
        )
        for pw in tab.page_widgets:
            pw.set_tool_state(**self.tool_state)
        self._update_search_label(tab)
        self._sync_selection_bar()
        self._sync_doc_actions(tab)

    def _confirm_save_tab(self, tab: DocumentTab) -> bool:
        """Prompt to save unsaved changes in tab; return True if safe to close."""
        tab.commit_any_active_editor()
        if not tab.dirty:
            return True
        for i in range(self.tabs.count()):
            if self.tabs.tabData(i) is tab:
                self.tabs.setCurrentIndex(i)
                break
        res = QMessageBox.question(
            self,
            "Unsaved Changes",
            f'Save changes to "{tab.engine.name}" before closing?',
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
            QMessageBox.Save,
        )
        if res == QMessageBox.Cancel:
            return False
        if res == QMessageBox.Save:
            return self.save_current_pdf()
        return True

    def _request_close_tab(self, idx: int) -> bool:
        if idx < 0 or idx >= self.doc_stack.count():
            return False
        w = self.tabs.tabData(idx)
        if isinstance(w, DocumentTab) and not self._confirm_save_tab(w):
            return False
        self._close_tab(idx)
        return True

    def _close_other_tabs(self, keep_idx: int) -> None:
        keep_tab = self.tabs.tabData(keep_idx)
        if keep_tab is None:
            return
        closed = 0
        for i in range(self.tabs.count() - 1, -1, -1):
            if self.tabs.tabData(i) is not keep_tab:
                if not self._request_close_tab(i):
                    break
                closed += 1
        if closed:
            lbl = "tab" if closed == 1 else "tabs"
            self.status_bar.showMessage(f"Closed {closed} other {lbl}")

    def _close_tabs_to_left(self, idx: int) -> None:
        count = self.tabs.count()
        if not (0 < idx < count):
            return
        closed = 0
        for i in range(idx - 1, -1, -1):
            if not self._request_close_tab(i):
                break
            closed += 1
        if closed:
            lbl = "tab" if closed == 1 else "tabs"
            self.status_bar.showMessage(f"Closed {closed} {lbl} to the left")

    def _close_tabs_to_right(self, idx: int) -> None:
        count = self.tabs.count()
        if not (0 <= idx < count - 1):
            return
        closed = 0
        for i in range(count - 1, idx, -1):
            if not self._request_close_tab(i):
                break
            closed += 1
        if closed:
            lbl = "tab" if closed == 1 else "tabs"
            self.status_bar.showMessage(f"Closed {closed} {lbl} to the right")

    def _reload_tab_from_disk(self, tab: DocumentTab) -> bool:
        path = tab.engine.file_path
        if not path or not os.path.isfile(path):
            self.status_bar.showMessage("File is no longer available on disk")
            return False
        if tab.dirty:
            res = QMessageBox.question(
                self,
                "Reload from Disk",
                f'Discard unsaved changes and reload "{tab.engine.name}" from disk?',
                QMessageBox.Yes | QMessageBox.Cancel,
                QMessageBox.Cancel,
            )
            if res != QMessageBox.Yes:
                return False
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as err:
            QMessageBox.critical(self, "Reload from Disk", f"Could not read file:\n{err}")
            return False
        prev_page = tab.current_page
        self._replace_tab_document(tab, data, mark_dirty=False, record_undo=False)
        target_page = max(0, min(prev_page, max(0, tab.engine.page_count - 1)))
        if tab is self.current_tab():
            self.go_to_page(target_page)
        else:
            tab.current_page = target_page
        self.status_bar.showMessage(f"Reloaded {tab.engine.name} from disk")
        return True

    def _on_tab_context_menu(self, pos: QPoint) -> None:
        idx = self.tabs.tabAt(pos)
        if idx < 0:
            return
        tab = self.tabs.tabData(idx)
        menu = QMenu(self)
        act_close = menu.addAction("Close Tab")
        act_close_others = menu.addAction("Close Other Tabs")
        act_close_others.setEnabled(self.tabs.count() > 1)
        act_close_left = menu.addAction("Close Tabs to the Left")
        act_close_left.setEnabled(idx > 0)
        act_close_right = menu.addAction("Close Tabs to the Right")
        act_close_right.setEnabled(idx < self.tabs.count() - 1)
        act_reopen = menu.addAction("Reopen Closed Tab (Ctrl+Shift+T)")
        act_reopen.setEnabled(bool(self._closed_file_paths))
        act_save = None
        act_save_as = None
        act_copy_name = None
        act_copy_path = None
        act_open_folder = None
        act_reload = None
        if isinstance(tab, DocumentTab):
            menu.addSeparator()
            act_save = menu.addAction("Save")
            act_save_as = menu.addAction("Save As...")
            menu.addSeparator()
            act_copy_name = menu.addAction("Copy File Name")
            if tab.engine.file_path:
                act_copy_path = menu.addAction("Copy File Path")
                act_open_folder = menu.addAction("Open Containing Folder")
                act_open_folder.setEnabled(os.path.isdir(os.path.dirname(os.path.abspath(tab.engine.file_path))))
                act_reload = menu.addAction("Reload from Disk")
                act_reload.setEnabled(os.path.isfile(tab.engine.file_path))
        chosen = menu.exec(self.tabs.mapToGlobal(pos))
        if chosen is act_close:
            self._request_close_tab(idx)
        elif chosen is act_close_others:
            self._close_other_tabs(idx)
        elif chosen is act_close_left:
            self._close_tabs_to_left(idx)
        elif chosen is act_close_right:
            self._close_tabs_to_right(idx)
        elif chosen is act_reopen:
            self._reopen_last_closed_tab()
        elif act_save is not None and chosen is act_save:
            self.tabs.setCurrentIndex(idx)
            self.save_current_pdf()
        elif act_save_as is not None and chosen is act_save_as:
            self.tabs.setCurrentIndex(idx)
            self.save_as_current_pdf()
        elif act_copy_name is not None and chosen is act_copy_name:
            QApplication.clipboard().setText(tab.engine.name)
            self.status_bar.showMessage(f"Copied file name: {tab.engine.name}")
        elif act_copy_path is not None and chosen is act_copy_path:
            QApplication.clipboard().setText(tab.engine.file_path)
            self.status_bar.showMessage(f"Copied path: {tab.engine.file_path}")
        elif act_open_folder is not None and chosen is act_open_folder:
            folder = os.path.dirname(os.path.abspath(tab.engine.file_path))
            if QDesktopServices.openUrl(QUrl.fromLocalFile(folder)):
                self.status_bar.showMessage(f"Opened folder: {folder}")
            else:
                self.status_bar.showMessage(f"Could not open folder: {folder}")
        elif act_reload is not None and chosen is act_reload:
            self._reload_tab_from_disk(tab)

    def _close_tab(self, idx: int) -> None:
        if idx < 0 or idx >= self.doc_stack.count():
            return
        w = self.tabs.tabData(idx)
        if not isinstance(w, QWidget):
            w = self.doc_stack.widget(idx)
        page = self._get_active_editor_page()
        if isinstance(w, DocumentTab) and page is not None and page in w.page_widgets:
            self._suppress_add_text_revert = True
            try:
                page.cancel_active_editor()
            finally:
                self._suppress_add_text_revert = False
            self._hide_floating_bar()
        self.doc_stack.removeWidget(w)
        self.tabs.removeTab(idx)
        if isinstance(w, DocumentTab):
            closed_path = w.engine.file_path
            if closed_path and os.path.isfile(closed_path):
                norm = os.path.normcase(os.path.abspath(closed_path))
                self._closed_file_paths = [
                    p for p in self._closed_file_paths if os.path.normcase(os.path.abspath(p)) != norm
                ]
                self._closed_file_paths.append(os.path.abspath(closed_path))
                if len(self._closed_file_paths) > 10:
                    self._closed_file_paths = self._closed_file_paths[-10:]
            w.undo_stack.clear()
            w.redo_stack.clear()
            w.engine.invalidate_cache()
        if w:
            w.deleteLater()
        if self.tabs.count() == 0:
            self._hide_floating_bar()
            self.sidebar.set_engine(None)
            self.ribbon.update_page_info(0, 0)
            self.ribbon.lbl_search_count.setText("0/0")
            self.ribbon.selection_bar.sync_from_item(None)
            self._apply_doc_action_state(has_doc=False, can_undo=False, can_redo=False)
            self._sync_window_title(None)
            self.doc_stack.hide()
            self.welcome_widget.show()
        elif idx >= 0:
            self._sync_doc_actions()

    def _reopen_last_closed_tab(self) -> DocumentTab | None:
        while self._closed_file_paths:
            path = self._closed_file_paths.pop()
            if os.path.isfile(path):
                return self.open_pdf_path(path)
        self.status_bar.showMessage("No recently closed PDF to reopen")
        return None

    def eventFilter(self, watched, event) -> bool:
        if watched is self.tabs and event.type() == QEvent.MouseButtonRelease:
            if event.button() == Qt.MiddleButton:
                idx = self.tabs.tabAt(event.position().toPoint())
                if idx >= 0:
                    self._request_close_tab(idx)
                    return True
        return super().eventFilter(watched, event)

    def _on_scroll(self, tab: DocumentTab) -> None:
        if tab is not self.current_tab() or not tab.page_widgets:
            return
        tab.refresh_visible_pages(buffer_px=250)
        if self._get_active_editor() is not None:
            self._position_floating_bar()
        if tab._programmatic_scroll:
            return
        vbar = tab.verticalScrollBar()
        v_top = vbar.value()
        v_mid = v_top + tab.viewport().height() // 3
        best = tab.current_page
        for pw in tab.page_widgets:
            y = pw.y()
            if y - 8 <= v_mid <= y + pw.height() + 8:
                best = pw.page_idx
                break
        if vbar.maximum() > 0 and v_top >= vbar.maximum() - 4:
            best = len(tab.page_widgets) - 1
        if best != tab.current_page:
            tab.current_page = best
            self.ribbon.update_page_info(best, tab.engine.page_count, self._page_label_for(tab.engine, best))
            self.sidebar.set_current_page(best)

    def apply_pending_redactions(self, tab: DocumentTab | None = None, confirm: bool = True) -> int:
        t = tab or self.current_tab()
        if t is None:
            return 0
        total = sum(len(v) for v in t.engine.redactions.values())
        if total <= 0:
            return 0
        if confirm:
            ans = QMessageBox.question(
                self,
                "Apply Redactions Permanently",
                f"Permanently remove underlying text and images inside {total} marked redaction area(s)?\n\n"
                "(You can still undo in this session with Ctrl+Z before saving.)",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            )
            if ans != QMessageBox.Yes:
                return 0
        t.commit_any_active_editor()
        before_snap = t.engine.export_snapshot()
        prev_base_mod = t.base_modified
        prev_page = t.current_page
        applied = t.engine.apply_pending_redactions()
        if applied <= 0:
            return 0
        t.base_modified = True
        after_snap = t.engine.export_snapshot()
        t.undo_stack.append(
            _UndoEntry(
                kind="doc_snapshot",
                page_idx=prev_page,
                payload=(after_snap, True, t.current_page),
                previous_payload=(before_snap, prev_base_mod, prev_page),
                action="doc_snapshot",
            )
        )
        t.redo_stack.clear()
        self._clear_selected_items(t)
        self._rebuild_tab_pages(t)
        self._set_tab_dirty(t, True)
        self.sidebar.refresh_annotations()
        self.sidebar.refresh_thumbnails()
        self._refresh_tab_search_after_doc_change(t)
        self._sync_selection_bar()
        self.status_bar.showMessage(f"Permanently applied {applied} redaction(s)")
        return applied

    def _on_page_interacted(self, tab: DocumentTab, page_idx: int) -> None:
        active_page = self._get_active_editor_page()
        if active_page is not None and active_page.page_idx != page_idx and active_page in tab.page_widgets:
            active_page.commit_active_editor()
        if tab.current_page != page_idx:
            tab.current_page = page_idx
            self.ribbon.update_page_info(page_idx, tab.engine.page_count)
            self.sidebar.set_current_page(page_idx)

    def _get_active_editor(self) -> InPlaceTextEditor | None:
        ed = self._active_editor
        if ed is None:
            return None
        if not shiboken6.isValid(ed):
            self._hide_floating_bar()
            return None
        return ed

    def _get_active_editor_page(self) -> PDFPageWidget | None:
        page = self._active_editor_page
        if page is None:
            return None
        if not shiboken6.isValid(page):
            self._hide_floating_bar()
            return None
        return page

    def _apply_to_active_editor(self, fn) -> None:
        ed = self._get_active_editor()
        if ed is not None:
            fn(ed)

    def _finish_active_editor(self, commit: bool) -> None:
        page = self._get_active_editor_page()
        if page is None:
            self._hide_floating_bar()
            return
        if commit:
            page.commit_active_editor()
        else:
            page.cancel_active_editor()

    def _on_editor_opened(self, tab: DocumentTab, page_widget: PDFPageWidget, editor: InPlaceTextEditor) -> None:
        prev_page = self._get_active_editor_page()
        if prev_page is not None and prev_page is not page_widget:
            prev_page.commit_active_editor()
        self._active_editor = editor
        self._active_editor_page = page_widget
        ed_ref = weakref.ref(editor)
        editor.destroyed.connect(lambda _obj=None, r=ed_ref: self._on_editor_destroyed(r()))
        editor.formatStateChanged.connect(self._sync_floating_bar)
        editor.heightChanged.connect(lambda _h: self._position_floating_bar())
        self.floating_bar.set_reflow_visible(not getattr(editor, "is_new_block", False))
        self._sync_floating_bar()
        self._position_floating_bar()
        self.floating_bar.show()
        self.floating_bar.raise_()

    def _on_editor_closed(self, page_widget: PDFPageWidget, editor: InPlaceTextEditor) -> None:
        if self._active_editor is editor or self._active_editor_page is page_widget:
            self._hide_floating_bar()
        if not self._suppress_add_text_revert and self.tool_state.get("tool") == "add_text":
            self._set_active_tool("edit_text")

    def _on_editor_destroyed(self, editor: object | None) -> None:
        if self._active_editor is None:
            return
        if editor is self._active_editor or not shiboken6.isValid(self._active_editor):
            self._hide_floating_bar()

    def _sync_floating_bar(self) -> None:
        ed = self._get_active_editor()
        if ed is None:
            return
        st = ed.current_format_state()
        self.floating_bar.sync_from_state(
            font_family=st["font_family"],
            size_pt=st["size_pt"],
            bold=st["bold"],
            italic=st["italic"],
            underline=st["underline"],
            strike=st["strike"],
            color_hex=st["color"],
            reflow_enabled=ed.reflow_enabled,
            align=st.get("align", "left"),
        )

    def _position_floating_bar(self) -> None:
        ed = self._get_active_editor()
        if ed is None or not ed.isVisible():
            return
        self.floating_bar.adjustSize()
        top_left = ed.mapTo(self, QPoint(0, 0))
        bar_w = self.floating_bar.width()
        bar_h = self.floating_bar.height()
        host_rect = self.center_host.geometry()
        if host_rect.width() > 0 and host_rect.height() > 0:
            min_x = max(8, host_rect.left() + 6)
            max_x = max(min_x, host_rect.right() - bar_w - 6)
            min_y = max(50, host_rect.top() + 4)
            max_y = max(min_y, host_rect.bottom() - bar_h - 6)
        else:
            min_x = 8
            max_x = max(8, self.width() - bar_w - 8)
            min_y = max(50, self.ribbon.geometry().bottom() + 4)
            max_y = max(min_y, self.height() - max(24, self.status_bar.height()) - bar_h - 6)
        x = max(min_x, min(max_x, top_left.x() + (ed.width() - bar_w) // 2))
        y = top_left.y() - bar_h - 6
        if y < min_y:
            y = top_left.y() + ed.height() + 6
        y = max(min_y, min(max_y, y))
        self.floating_bar.move(x, y)

    def _hide_floating_bar(self) -> None:
        self._active_editor = None
        self._active_editor_page = None
        self.floating_bar.hide()

    def _on_reflow_toggled(self, enabled: bool) -> None:
        ed = self._get_active_editor()
        if ed is not None:
            ed.reflow_enabled = enabled

    def _on_in_place_edit_committed(self, tab: DocumentTab, page_idx: int, op: TextEditOp) -> None:
        self._hide_floating_bar()
        prev = tab.engine.in_place_edits.get(page_idx, {}).get(op.block_id)
        tab.undo_stack.append(_UndoEntry(kind="in_place_edit", page_idx=page_idx, payload=op, previous_payload=prev))
        tab.redo_stack.clear()
        tab.engine.set_in_place_edit(op)
        self._rebuild_tab_pages(tab)
        self._set_tab_dirty(tab, True)
        if tab is self.current_tab():
            self.sidebar.refresh_annotations()
            self.sidebar.refresh_thumbnails()
            self._refresh_tab_search_after_doc_change(tab)
            self.status_bar.showMessage(f"Vector text edit applied on Page {page_idx + 1}")

    def _on_annot_added(self, tab: DocumentTab, page_idx: int, kind: str, item: object) -> None:
        tab.undo_stack.append(_UndoEntry(kind=kind, page_idx=page_idx, payload=item))
        tab.redo_stack.clear()
        self._set_tab_dirty(tab, True)
        self.sidebar.refresh_annotations()
        if kind == "redact":
            self.status_bar.showMessage(
                "Marked redaction area — right-click area -> Apply Redactions Permanently, or save to burn"
            )

    def _on_annot_removed(self, tab: DocumentTab, page_idx: int, kind: str, item: object) -> None:
        tab.undo_stack.append(_UndoEntry(kind=kind, page_idx=page_idx, payload=item, action="remove"))
        tab.redo_stack.clear()
        self._set_tab_dirty(tab, True)
        self.sidebar.refresh_annotations()
        if tab is self.current_tab():
            self._sync_selection_bar()

    def _on_annot_modified(
        self,
        tab: DocumentTab,
        page_idx: int,
        kind: str,
        item: object,
        prop_name: str,
        old_val: object,
        new_val: object,
    ) -> None:
        tab.undo_stack.append(
            _UndoEntry(
                kind=kind,
                page_idx=page_idx,
                payload=item,
                previous_payload=old_val,
                action="modify",
                prop_name=prop_name,
                new_value=new_val,
            )
        )
        tab.redo_stack.clear()
        self._set_tab_dirty(tab, True)
        self.sidebar.refresh_annotations()
        if tab is self.current_tab():
            self._sync_selection_bar()

    def _on_form_field_edited(
        self, tab: DocumentTab, page_idx: int, widget_idx: int, old_val: object, new_val: object
    ) -> None:
        had_prev = any(
            e.action == "form_value" and e.page_idx == page_idx and e.payload == widget_idx
            for e in tab.undo_stack
        )
        tab.undo_stack.append(
            _UndoEntry(
                kind="form_value",
                page_idx=page_idx,
                payload=widget_idx,
                previous_payload=(had_prev, old_val),
                action="form_value",
                new_value=new_val,
            )
        )
        tab.redo_stack.clear()
        self._set_tab_dirty(tab, True)
        self.sidebar.refresh_annotations()
        self.sidebar.refresh_thumbnail(page_idx)
        self.status_bar.showMessage(f"Updated form field on Page {page_idx + 1}")

    def _on_link_clicked(self, tab: DocumentTab, lnk: dict) -> None:
        kind = lnk.get("kind")
        if kind == getattr(pymupdf, "LINK_NAMED", 4):
            name = str(lnk.get("name") or lnk.get("nameddest") or "").strip().lower()
            total = tab.engine.page_count
            if total > 0:
                if name == "firstpage":
                    self.go_to_page(0)
                    return
                if name == "lastpage":
                    self.go_to_page(total - 1)
                    return
                if name == "nextpage":
                    self.go_to_page(min(total - 1, tab.current_page + 1))
                    return
                if name == "prevpage":
                    self.go_to_page(max(0, tab.current_page - 1))
                    return
        page = lnk.get("page")
        if isinstance(page, int) and 0 <= page < tab.engine.page_count:
            to_pt = lnk.get("to")
            tx = ty = 0.0
            if to_pt is not None:
                try:
                    tx, ty = float(to_pt[0]), float(to_pt[1])
                except (TypeError, ValueError, IndexError):
                    try:
                        tx, ty = float(getattr(to_pt, "x", 0.0)), float(getattr(to_pt, "y", 0.0))
                    except (TypeError, ValueError):
                        tx = ty = 0.0
            if not (math.isfinite(tx) and math.isfinite(ty)):
                tx = ty = 0.0
            if tx > 1.0 or ty > 1.0:
                tab.scroll_to_rect(page, (tx, ty, tx + 40.0, ty + 24.0))
                self.ribbon.update_page_info(page, tab.engine.page_count)
                self.sidebar.set_current_page(page)
            else:
                self.go_to_page(page)
            self.status_bar.showMessage(f"Jumped to Page {page + 1}")
            return
        uri = str(lnk.get("uri") or "").strip()
        if uri:
            if uri.lower().startswith("www."):
                uri = f"https://{uri}"
            url = QUrl(uri)
            if url.isValid() and url.scheme().lower() in ("http", "https", "mailto"):
                if QDesktopServices.openUrl(url):
                    self.status_bar.showMessage(f"Opened link: {uri}")
                else:
                    self.status_bar.showMessage(f"Could not open link: {uri}")

    def undo(self) -> None:
        tab = self.current_tab()
        if tab is None or not tab.undo_stack:
            return
        tab.commit_any_active_editor()
        if not tab.undo_stack:
            return
        entry = tab.undo_stack.pop()
        tab.redo_stack.append(entry)
        if entry.kind == "doc_snapshot":
            snap, was_base_mod, target_page = entry.previous_payload
            tab.engine.restore_snapshot(snap)
            tab.base_modified = bool(was_base_mod)
            tab.current_page = min(target_page, max(0, tab.engine.page_count - 1))
            self._rebuild_tab_pages(tab)
            self.sidebar.set_engine(tab.engine, tab.current_page, rotation=tab.rotation)
            self._refresh_tab_search_after_doc_change(tab)
        elif entry.kind == "bates_config":
            tab.engine.set_bates_config(copy.deepcopy(entry.previous_payload))
            self._refresh_after_bates_change(tab)
        elif entry.kind == "bookmarks":
            tab.engine.custom_bookmarks = list(entry.previous_payload)
            self.sidebar.refresh_outline()
        elif entry.kind == "batch_in_place_edits":
            changes = entry.previous_payload if entry.action == "batch_in_place_edits" else entry.payload
            for new_op, prev_op in changes:
                if prev_op is not None:
                    tab.engine.in_place_edits.setdefault(prev_op.page_idx, {})[prev_op.block_id] = prev_op
                elif new_op is not None:
                    tab.engine.in_place_edits.get(new_op.page_idx, {}).pop(new_op.block_id, None)
            tab.engine.invalidate_cache()
            self._rebuild_tab_pages(tab)
            self.sidebar.refresh_thumbnails()
            self._refresh_tab_search_after_doc_change(tab)
        elif entry.kind == "in_place_edit":
            op: TextEditOp = entry.payload
            if entry.previous_payload is not None:
                tab.engine.set_in_place_edit(entry.previous_payload)
            else:
                tab.engine.remove_in_place_edit(entry.page_idx, op.block_id)
            self._rebuild_tab_pages(tab)
            self.sidebar.refresh_thumbnails()
            self._refresh_tab_search_after_doc_change(tab)
        elif entry.kind == "ink_group":
            lst = tab.engine.ink_strokes.setdefault(entry.page_idx, [])
            for st in entry.payload:
                if st not in lst:
                    lst.append(st)
            if 0 <= entry.page_idx < len(tab.page_widgets):
                tab.page_widgets[entry.page_idx].update()
        elif entry.action == "form_value":
            w_idx = int(entry.payload)
            had_prev, prev_val = entry.previous_payload
            if had_prev and prev_val is not None:
                tab.engine.set_form_value(entry.page_idx, w_idx, prev_val)
            else:
                tab.engine.remove_form_value(entry.page_idx, w_idx)
            if 0 <= entry.page_idx < len(tab.page_widgets):
                tab.page_widgets[entry.page_idx].refresh_render()
            self.sidebar.refresh_thumbnail(entry.page_idx)
        elif entry.kind == "stamp_batch":
            for p_idx, stp in entry.payload:
                lst = tab.engine.stamps.get(p_idx, [])
                if stp in lst:
                    lst.remove(stp)
                if 0 <= p_idx < len(tab.page_widgets):
                    if tab.page_widgets[p_idx].selected_item is stp:
                        tab.page_widgets[p_idx].selected_item = None
                    tab.page_widgets[p_idx].update()
        elif entry.action == "modify":
            store = self._store_for_kind(tab.engine, entry.kind)
            lst = store.setdefault(entry.page_idx, [])
            if entry.prop_name == "z_order":
                if entry.payload in lst and isinstance(entry.previous_payload, int):
                    lst.remove(entry.payload)
                    idx = max(0, min(len(lst), entry.previous_payload))
                    lst.insert(idx, entry.payload)
            elif entry.prop_name in ("overlay_state", "note_state") and isinstance(entry.previous_payload, dict):
                for k, v in entry.previous_payload.items():
                    setattr(entry.payload, k, v)
            elif entry.prop_name:
                setattr(entry.payload, entry.prop_name, entry.previous_payload)
            if 0 <= entry.page_idx < len(tab.page_widgets):
                tab.page_widgets[entry.page_idx].update()
        else:
            store = self._store_for_kind(tab.engine, entry.kind)
            lst = store.setdefault(entry.page_idx, [])
            if entry.action == "remove":
                if entry.payload not in lst:
                    lst.append(entry.payload)
            else:
                if entry.payload in lst:
                    lst.remove(entry.payload)
                    if (
                        0 <= entry.page_idx < len(tab.page_widgets)
                        and tab.page_widgets[entry.page_idx].selected_item is entry.payload
                    ):
                        tab.page_widgets[entry.page_idx].selected_item = None
            if entry.page_idx < len(tab.page_widgets):
                tab.page_widgets[entry.page_idx].update()
        self._set_tab_dirty(tab, tab.base_modified or bool(tab.undo_stack))
        self.sidebar.refresh_annotations()
        self._sync_selection_bar()
        self.status_bar.showMessage("Undone")

    def redo(self) -> None:
        tab = self.current_tab()
        if tab is None or not tab.redo_stack:
            return
        tab.commit_any_active_editor()
        if not tab.redo_stack:
            return
        entry = tab.redo_stack.pop()
        tab.undo_stack.append(entry)
        if entry.kind == "doc_snapshot":
            snap, mark_dirty_flag, target_page = entry.payload
            tab.engine.restore_snapshot(snap)
            tab.base_modified = bool(mark_dirty_flag)
            tab.current_page = min(target_page, max(0, tab.engine.page_count - 1))
            self._rebuild_tab_pages(tab)
            self.sidebar.set_engine(tab.engine, tab.current_page, rotation=tab.rotation)
            self._refresh_tab_search_after_doc_change(tab)
        elif entry.kind == "bates_config":
            tab.engine.set_bates_config(copy.deepcopy(entry.payload))
            self._refresh_after_bates_change(tab)
        elif entry.kind == "bookmarks":
            tab.engine.custom_bookmarks = list(entry.payload)
            self.sidebar.refresh_outline()
        elif entry.kind == "batch_in_place_edits":
            changes = entry.previous_payload if entry.action == "batch_in_place_edits" else entry.payload
            for new_op, prev_op in changes:
                if new_op is not None:
                    tab.engine.in_place_edits.setdefault(new_op.page_idx, {})[new_op.block_id] = new_op
                elif prev_op is not None:
                    tab.engine.in_place_edits.get(prev_op.page_idx, {}).pop(prev_op.block_id, None)
            tab.engine.invalidate_cache()
            self._rebuild_tab_pages(tab)
            self.sidebar.refresh_thumbnails()
            self._refresh_tab_search_after_doc_change(tab)
        elif entry.kind == "in_place_edit":
            tab.engine.set_in_place_edit(entry.payload)
            self._rebuild_tab_pages(tab)
            self.sidebar.refresh_thumbnails()
            self._refresh_tab_search_after_doc_change(tab)
        elif entry.kind == "ink_group":
            lst = tab.engine.ink_strokes.setdefault(entry.page_idx, [])
            for st in entry.payload:
                if st in lst:
                    lst.remove(st)
            if 0 <= entry.page_idx < len(tab.page_widgets):
                tab.page_widgets[entry.page_idx].update()
        elif entry.action == "form_value":
            w_idx = int(entry.payload)
            if entry.new_value is None:
                tab.engine.remove_form_value(entry.page_idx, w_idx)
            else:
                tab.engine.set_form_value(entry.page_idx, w_idx, entry.new_value)
            if 0 <= entry.page_idx < len(tab.page_widgets):
                tab.page_widgets[entry.page_idx].refresh_render()
            self.sidebar.refresh_thumbnail(entry.page_idx)
        elif entry.kind == "stamp_batch":
            for p_idx, stp in entry.payload:
                lst = tab.engine.stamps.setdefault(p_idx, [])
                if stp not in lst:
                    lst.append(stp)
                if 0 <= p_idx < len(tab.page_widgets):
                    tab.page_widgets[p_idx].update()
        elif entry.action == "modify":
            store = self._store_for_kind(tab.engine, entry.kind)
            lst = store.setdefault(entry.page_idx, [])
            if entry.prop_name == "z_order":
                if entry.payload in lst:
                    lst.remove(entry.payload)
                    target_idx = entry.new_value if isinstance(entry.new_value, int) else len(lst)
                    lst.insert(max(0, min(len(lst), target_idx)), entry.payload)
            elif entry.prop_name in ("overlay_state", "note_state") and isinstance(entry.new_value, dict):
                for k, v in entry.new_value.items():
                    setattr(entry.payload, k, v)
            elif entry.prop_name:
                setattr(entry.payload, entry.prop_name, entry.new_value)
            if 0 <= entry.page_idx < len(tab.page_widgets):
                tab.page_widgets[entry.page_idx].update()
        else:
            store = self._store_for_kind(tab.engine, entry.kind)
            lst = store.setdefault(entry.page_idx, [])
            if entry.action == "remove":
                if entry.payload in lst:
                    lst.remove(entry.payload)
                    if (
                        0 <= entry.page_idx < len(tab.page_widgets)
                        and tab.page_widgets[entry.page_idx].selected_item is entry.payload
                    ):
                        tab.page_widgets[entry.page_idx].selected_item = None
            else:
                if entry.payload not in lst:
                    lst.append(entry.payload)
            if entry.page_idx < len(tab.page_widgets):
                tab.page_widgets[entry.page_idx].update()
        self._set_tab_dirty(tab, tab.base_modified or bool(tab.undo_stack))
        self.sidebar.refresh_annotations()
        self._sync_selection_bar()
        self.status_bar.showMessage("Redone")

    def _selected_item_context(
        self, tab: DocumentTab | None = None
    ) -> tuple[PDFPageWidget | None, object | None, str | None]:
        t = tab or self.current_tab()
        if t is None:
            return None, None, None
        for pw in t.page_widgets:
            if not shiboken6.isValid(pw) or pw.selected_item is None:
                continue
            item = pw.selected_item
            kind, _ = pw._store_for_overlay_item(item)
            if kind is None:
                pw.selected_item = None
                pw.update()
                continue
            return pw, item, kind
        return None, None, None

    def _sync_selection_bar(self) -> None:
        _pw, item, _kind = self._selected_item_context()
        self.ribbon.selection_bar.sync_from_item(item)
        if item is not None:
            if hasattr(item, "stroke_width"):
                self.ribbon.set_width_indicator(float(item.stroke_width))
            if hasattr(item, "color_hex") and not (isinstance(item, StampItem) and item.kind == "image"):
                self.ribbon.set_color_indicator(item.color_hex or self.tool_state["color"])
        else:
            self.ribbon.set_width_indicator(self.tool_state["width"])
            self.ribbon.set_color_indicator(
                self._hl_color if self.tool_state["tool"] == "highlighter" else self._ink_color
            )

    def _clear_selected_items(self, tab: DocumentTab | None = None, except_pw: PDFPageWidget | None = None) -> None:
        t = tab or self.current_tab()
        if t is None:
            self.ribbon.selection_bar.sync_from_item(None)
            return
        for pw in t.page_widgets:
            if pw is not except_pw and shiboken6.isValid(pw) and pw.selected_item is not None:
                pw.selected_item = None
                pw.update()
        if t is self.current_tab():
            self._sync_selection_bar()

    def _on_item_selected(self, tab: DocumentTab, page_widget: PDFPageWidget, item: object | None) -> None:
        if item is not None:
            self._clear_selected_items(tab, except_pw=page_widget)
        if tab is self.current_tab():
            self._sync_selection_bar()

    def _on_selection_property_changed(self, prop_name: str, value: object) -> None:
        tab = self.current_tab()
        if tab is None:
            return
        pw, item, kind = self._selected_item_context(tab)
        if pw is None or item is None or kind is None:
            self._sync_selection_bar()
            return
        if prop_name != "locked" and getattr(item, "locked", False):
            self._sync_selection_bar()
            return

        if prop_name == "locked":
            old_val = bool(getattr(item, "locked", False))
            new_val = bool(value)
            if old_val == new_val:
                return
            item.locked = new_val
            self._on_annot_modified(tab, pw.page_idx, kind, item, "locked", old_val, new_val)
            pw.update()
            return

        if isinstance(item, StampItem) and item.kind in ("stamp", "watermark") and prop_name in (
            "font_family",
            "font_size",
            "text",
        ):
            old_state = pw._stamp_state_snapshot(item)
            cx = (item.rect[0] + item.rect[2]) / 2.0
            cy = (item.rect[1] + item.rect[3]) / 2.0
            old_w = max(40.0, item.rect[2] - item.rect[0])
            old_h = max(20.0, item.rect[3] - item.rect[1])
            old_size = max(6.0, float(item.font_size))
            setattr(item, prop_name, value)
            comp_r = PDFPageWidget.compute_text_overlay_rect(
                item.text, getattr(item, "font_family", "Arial"), item.font_size, cx, cy, kind=item.kind
            )
            comp_w = comp_r[2] - comp_r[0]
            comp_h = comp_r[3] - comp_r[1]
            if prop_name == "font_size":
                ratio = float(value) / old_size
                new_w = max(comp_w, old_w * ratio)
                new_h = max(comp_h, old_h * ratio)
            else:
                new_w = max(40.0, comp_w)
                new_h = max(20.0, comp_h)
            item.rect = (cx - new_w / 2.0, cy - new_h / 2.0, cx + new_w / 2.0, cy + new_h / 2.0)
            new_state = pw._stamp_state_snapshot(item)
            if new_state != old_state:
                self._on_annot_modified(tab, pw.page_idx, kind, item, "overlay_state", old_state, new_state)
                pw.update()
            return

        if not hasattr(item, prop_name):
            return
        old_val = getattr(item, prop_name)
        if old_val == value:
            return
        setattr(item, prop_name, value)
        self._on_annot_modified(tab, pw.page_idx, kind, item, prop_name, old_val, value)
        pw.update()

    def _on_selection_edit_text(self) -> None:
        tab = self.current_tab()
        pw, item, kind = self._selected_item_context(tab)
        if tab is None or pw is None or item is None or kind is None or getattr(item, "locked", False):
            return
        if isinstance(item, StampItem) and item.kind in ("stamp", "watermark"):
            title = "Edit Stamp Text" if item.kind == "stamp" else "Edit Watermark Text"
            txt, ok = QInputDialog.getText(self, title, "Text:", text=item.text)
            if ok and txt.strip():
                val = txt.strip().upper() if item.kind == "stamp" else txt.strip()
                if val != item.text:
                    self._on_selection_property_changed("text", val)
        elif isinstance(item, StickyNote):
            pw._edit_sticky_note(item)
            self._sync_selection_bar()

    def _on_selection_properties_dialog(self) -> None:
        tab = self.current_tab()
        pw, item, _kind = self._selected_item_context(tab)
        if pw is None or item is None or getattr(item, "locked", False):
            return
        if isinstance(item, StickyNote):
            pw._edit_sticky_note(item)
        elif isinstance(item, StampItem):
            if item.kind == "stamp":
                pw._edit_stamp_properties(item)
            elif item.kind == "watermark":
                pw._edit_watermark_properties(item)
            elif item.kind == "image":
                pw._edit_image_properties(item)
        self._sync_selection_bar()

    def _on_selection_z_order(self, direction: str) -> None:
        tab = self.current_tab()
        pw, item, kind = self._selected_item_context(tab)
        if tab is None or pw is None or item is None or kind is None or getattr(item, "locked", False):
            return
        _, lst = pw._store_for_overlay_item(item)
        if lst is None or item not in lst:
            return
        old_idx = lst.index(item)
        if direction == "front" and old_idx != len(lst) - 1:
            lst.remove(item)
            lst.append(item)
            self._on_annot_modified(tab, pw.page_idx, kind, item, "z_order", old_idx, len(lst) - 1)
            pw.update()
        elif direction == "back" and old_idx != 0:
            lst.remove(item)
            lst.insert(0, item)
            self._on_annot_modified(tab, pw.page_idx, kind, item, "z_order", old_idx, 0)
            pw.update()

    def _on_selection_delete(self) -> None:
        tab = self.current_tab()
        pw, item, _kind = self._selected_item_context(tab)
        if pw is None or item is None or getattr(item, "locked", False):
            return
        pw._remove_overlay_item(item)

    def _store_for_kind(self, eng: PDFDocumentEngine, kind: str) -> dict:
        return {
            "ink": eng.ink_strokes,
            "shape": eng.shapes,
            "markup": eng.markups,
            "note": eng.sticky_notes,
            "textbox": eng.text_boxes,
            "stamp": eng.stamps,
            "whiteout": eng.whiteouts,
            "redact": eng.redactions,
        }[kind]

    def _on_mode_changed(self, mode: str) -> None:
        tab = self.current_tab()
        if tab:
            self._suppress_add_text_revert = True
            try:
                tab.commit_any_active_editor()
            finally:
                self._suppress_add_text_revert = False
        self._hide_floating_bar()
        self.left_rail.set_active_mode(mode)
        if mode == "view":
            self._set_active_tool("select")
        elif mode == "annotate":
            self._set_active_tool("pen")
        elif mode == "edit":
            self._set_active_tool("edit_text")
        else:
            self._set_active_tool("select")

    def _set_active_tool(self, tool: str) -> None:
        tab = self.current_tab()
        prev_tool = self.tool_state.get("tool", "select")
        if tool == "pan" and prev_tool != "pan":
            had_editor = bool(tab and any(pw.active_editor is not None for pw in tab.page_widgets))
            self._pre_pan_tool = "edit_text" if (prev_tool == "add_text" and had_editor) else prev_tool
            self._pre_pan_mode = self.ribbon.current_mode
        if tab and tool != prev_tool:
            self._suppress_add_text_revert = True
            try:
                tab.commit_any_active_editor()
            finally:
                self._suppress_add_text_revert = False
            self._hide_floating_bar()
        self.tool_state["tool"] = tool
        if tool == "pan":
            self.left_rail.set_pan_active(True)
        else:
            self.left_rail.set_active_mode(self.ribbon.current_mode)
        if tool == "highlighter":
            self.tool_state["color"] = self._hl_color
            self.tool_state["width"] = self._hl_width
            self.tool_state["opacity"] = self._hl_opacity
        elif tool == "add_text":
            self.tool_state["color"] = self._text_color
            self.tool_state["width"] = self._ink_width
            self.tool_state["opacity"] = 1.0
        else:
            self.tool_state["color"] = self._ink_color
            self.tool_state["width"] = self._ink_width
            self.tool_state["opacity"] = 1.0
        self.ribbon.set_width_indicator(self.tool_state["width"])
        self.ribbon.set_color_indicator(
            self._hl_color if tool == "highlighter" else self._ink_color
        )
        self.ribbon.set_active_tool_indicator(tool)
        if tab:
            if tool in ("underline", "strikethrough", "highlight_sel"):
                mtype = "highlight" if tool == "highlight_sel" else tool
                for pw in tab.page_widgets:
                    if pw.get_selected_quads():
                        pw.set_tool_state(**self.tool_state)
                        pw._create_markup_from_selection(mtype)
            if tool not in ("select", "edit_text", "move", "whiteout", "redact"):
                self._clear_selected_items(tab)
            for pw in tab.page_widgets:
                pw.set_tool_state(**self.tool_state)
            self._sync_selection_bar()
            if tool == "add_text":
                self.status_bar.showMessage(
                    "Add Text: Click anywhere on the page to insert text (click outside or Esc to edit text)"
                )
            elif tool == "edit_text":
                self.status_bar.showMessage("Edit Text: Click any text block on the page to edit")

    def _on_tool_action(self, action: str, extra: dict) -> None:
        tab = self.current_tab()
        if action == "tool:pan_off":
            mode = self.ribbon.current_mode
            if mode == self._pre_pan_mode and self._pre_pan_tool != "pan":
                restore = self._pre_pan_tool
            elif mode == "edit":
                restore = "edit_text"
            elif mode == "annotate":
                restore = "pen"
            else:
                restore = "select"
            self._set_active_tool(restore)
            return
        if action.startswith("tool:"):
            self._set_active_tool(action.split(":", 1)[1])
            return
        if action == "set_width":
            w_val = float(extra.get("width", 3.0))
            if tab is not None:
                _pw, sel_item, sel_kind = self._selected_item_context(tab)
                if (
                    sel_item is not None
                    and sel_kind is not None
                    and not getattr(sel_item, "locked", False)
                    and hasattr(sel_item, "stroke_width")
                ):
                    self._on_selection_property_changed("stroke_width", w_val)
                    return
            if self.tool_state["tool"] == "highlighter":
                self._hl_width = w_val
            else:
                self._ink_width = w_val
            self.tool_state["width"] = w_val
            if tab:
                for pw in tab.page_widgets:
                    pw.set_tool_state(**self.tool_state)
            return
        if tab is None:
            QMessageBox.information(self, "Personal PDF Suite", "Please open a PDF document first.")
            return
        if action not in ("copy_selection", "pick_color"):
            tab.commit_any_active_editor()

        if action == "copy_selection":
            texts = [pw.get_selected_text() for pw in tab.page_widgets if pw.get_selected_text()]
            joined = "\n".join(texts).strip()
            if joined:
                QApplication.clipboard().setText(heal_pdf_text(joined))
                self.status_bar.showMessage(f"Copied {len(joined)} characters to clipboard")
            else:
                self.status_bar.showMessage("Select text on a page first to copy")

        elif action == "pick_color":
            from PySide6.QtGui import QColor
            from PySide6.QtWidgets import QColorDialog

            _pw, sel_item, sel_kind = self._selected_item_context(tab)
            can_recolor_selected = (
                sel_item is not None
                and sel_kind is not None
                and not getattr(sel_item, "locked", False)
                and hasattr(sel_item, "color_hex")
                and not (isinstance(sel_item, StampItem) and sel_item.kind == "image")
            )
            seed_color = (
                (getattr(sel_item, "color_hex", None) or self.tool_state["color"])
                if can_recolor_selected
                else self.tool_state["color"]
            )
            title = "Change Selected Item Color" if can_recolor_selected else "Pick Tool Color"
            col = QColorDialog.getColor(QColor(seed_color), self, title)
            if col.isValid():
                if can_recolor_selected:
                    self._on_selection_property_changed("color_hex", col.name())
                    self.status_bar.showMessage(f"Updated selected item color to {col.name().upper()}")
                else:
                    if self.tool_state["tool"] == "highlighter":
                        self._hl_color = col.name()
                    else:
                        self._ink_color = col.name()
                    self.tool_state["color"] = col.name()
                    self.ribbon.set_color_indicator(col.name())
                    for pw in tab.page_widgets:
                        pw.set_tool_state(**self.tool_state)

        elif action == "place_stamp":
            label = extra.get("label", "APPROVED")
            if label == "Custom...":
                txt, ok = QInputDialog.getText(self, "Custom Stamp", "Stamp text:", text="REVIEWED")
                if not ok or not txt.strip():
                    return
                label = txt.strip().upper()
            pw_pt, ph_pt = tab.engine.get_page_size(tab.current_page)
            cx, cy = pw_pt / 2.0, ph_pt / 2.0
            rect = PDFPageWidget.compute_text_overlay_rect(label, "Arial", 18.0, cx, cy, kind="stamp")
            stp = StampItem(
                page_idx=tab.current_page,
                kind="stamp",
                rect=rect,
                text=label,
                color_hex="#dc2626",
                font_size=18.0,
                font_family="Arial",
            )
            tab.engine.stamps.setdefault(tab.current_page, []).append(stp)
            self._on_annot_added(tab, tab.current_page, "stamp", stp)
            pw = tab.page_widgets[tab.current_page]
            self._clear_selected_items(tab, except_pw=pw)
            pw.selected_item = stp
            if self.tool_state["tool"] not in ("select", "edit_text", "move"):
                self._set_active_tool("select")
            pw.update()
            tab.scroll_to_rect(tab.current_page, stp.rect)
            self._sync_selection_bar()
            self.status_bar.showMessage(
                f"Placed '{label}' stamp — use the Selection bar above or drag handles to customize"
            )

        elif action == "insert_image":
            path, _ = QFileDialog.getOpenFileName(self, "Insert Image", "", "Images (*.png *.jpg *.jpeg *.bmp *.webp)")
            if path:
                try:
                    with open(path, "rb") as f:
                        img_bytes = f.read()
                except OSError as err:
                    QMessageBox.critical(self, "Insert Image", f"Could not read image:\n{err}")
                    return
                self._place_image_overlay(tab, img_bytes, max_w=220.0, max_h=220.0)

        elif action == "open_signature":
            dlg = SignatureDialog(self)
            if dlg.exec() and dlg.result_png_bytes:
                self._place_image_overlay(tab, dlg.result_png_bytes, max_w=190.0, max_h=90.0)

        elif action == "flatten_forms":
            cur_bytes = tab.engine.build_final_pdf_bytes()
            new_bytes, cnt = flatten_form_fields(cur_bytes)
            if cnt == 0:
                QMessageBox.information(self, "Flatten Form", "No interactive form fields found in this document.")
            else:
                self._replace_tab_document(tab, new_bytes)
                QMessageBox.information(self, "Flatten Form", f"Flattened {cnt} form field(s) permanently.")

        elif action == "open_organizer":
            cur_bytes = tab.engine.build_final_pdf_bytes()
            dlg = OrganizerDialog(cur_bytes, self)
            if dlg.exec():
                if dlg.extract_indices is not None:
                    ext_ops = (
                        dlg.extract_ops
                        if getattr(dlg, "extract_ops", None) is not None
                        else [PageOp(original_index=i) for i in dlg.extract_indices]
                    )
                    extracted = organize_pages(cur_bytes, ext_ops)
                    self.open_pdf_bytes(extracted, f"Extracted_{self._document_stem(tab.engine.name)}.pdf")
                else:
                    new_bytes = organize_pages(cur_bytes, dlg.get_operations())
                    self._replace_tab_document(tab, new_bytes)

        elif action == "insert_blank":
            prev_page = tab.current_page
            cur_bytes = tab.engine.build_final_pdf_bytes()
            ops = [PageOp(original_index=i) for i in range(tab.engine.page_count)]
            ops.insert(prev_page + 1, PageOp(original_index=None))
            self._replace_tab_document(tab, organize_pages(cur_bytes, ops))
            self.go_to_page(prev_page + 1)
            self.status_bar.showMessage(f"Inserted blank page after Page {prev_page + 1}")

        elif action == "rotate_cw":
            cur_page = tab.current_page
            cur_bytes = tab.engine.build_final_pdf_bytes()
            ops = [
                PageOp(original_index=i, rotation_delta=(90 if i == cur_page else 0))
                for i in range(tab.engine.page_count)
            ]
            self._replace_tab_document(tab, organize_pages(cur_bytes, ops))
            self.go_to_page(cur_page)
            self.status_bar.showMessage(f"Rotated Page {cur_page + 1} 90° clockwise")

        elif action == "open_merge":
            dlg = MergeDialog(tab.engine.name, self, current_page_count=tab.engine.page_count)
            if dlg.exec():
                try:
                    parts = []
                    if dlg.chk_include_current and dlg.chk_include_current.isChecked():
                        parts.append(tab.engine.build_final_pdf_bytes())
                    for fp in dlg.file_paths:
                        with open(fp, "rb") as f:
                            parts.append(f.read())
                    if parts:
                        merged = merge_pdfs(parts)
                        self.open_pdf_bytes(merged, "Merged_Document.pdf")
                except Exception as err:
                    QMessageBox.critical(self, "Combine PDFs", f"Could not merge PDF files:\n{err}")

        elif action == "open_split":
            cur_bytes = tab.engine.build_final_pdf_bytes()
            dlg = SplitDialog(tab.engine.page_count, self, doc_name=tab.engine.name)
            if dlg.exec():
                out_dir = QFileDialog.getExistingDirectory(self, "Select Output Folder for Split PDFs")
                if not out_dir:
                    return
                try:
                    if dlg.is_every_n_mode():
                        results = split_pdf_every_n(cur_bytes, dlg.every_n_value(), tab.engine.name)
                    else:
                        results = split_pdf_by_ranges(cur_bytes, dlg.ranges_input.text(), tab.engine.name)
                    for fname, fbytes in results:
                        write_bytes_atomic(os.path.join(out_dir, fname), fbytes)
                except Exception as err:
                    QMessageBox.critical(self, "Split PDF", f"Could not split PDF:\n{err}")
                    return
                QMessageBox.information(
                    self, "Split PDF", f"Saved {len(results)} split PDF file(s) to:\n{out_dir}"
                )

        elif action == "open_watermark":
            dlg = WatermarkDialog(self)
            if dlg.exec():
                wm_text = dlg.txt.text().strip() or "CONFIDENTIAL"
                wm_font = dlg.font_combo.currentText() or "Arial"
                wm_size = float(dlg.size.value())
                wm_rot = float(dlg.angle.value())
                wm_opac = max(0.05, min(1.0, dlg.opacity.value() / 100.0))
                wm_col = dlg.color_hex
                all_pages = dlg.scope_combo.currentIndex() == 0
                target_pages = (
                    list(range(tab.engine.page_count)) if all_pages else [tab.current_page]
                )
                created: list[tuple[int, StampItem]] = []
                self._clear_selected_items(tab)
                for pno in target_pages:
                    pw_pt, ph_pt = tab.engine.get_page_size(pno)
                    rect = PDFPageWidget.compute_text_overlay_rect(
                        wm_text, wm_font, wm_size, pw_pt / 2.0, ph_pt / 2.0, kind="watermark"
                    )
                    wm = StampItem(
                        page_idx=pno,
                        kind="watermark",
                        rect=rect,
                        text=wm_text,
                        color_hex=wm_col,
                        font_size=wm_size,
                        opacity=wm_opac,
                        rotation=wm_rot,
                        font_family=wm_font,
                    )
                    tab.engine.stamps.setdefault(pno, []).append(wm)
                    created.append((pno, wm))
                    if 0 <= pno < len(tab.page_widgets):
                        if pno == tab.current_page:
                            tab.page_widgets[pno].selected_item = wm
                        tab.page_widgets[pno].update()
                if created:
                    tab.undo_stack.append(_UndoEntry(kind="stamp_batch", page_idx=tab.current_page, payload=created))
                    tab.redo_stack.clear()
                    self._set_tab_dirty(tab, True)
                    self.sidebar.refresh_annotations()
                    self._sync_selection_bar()
                    self.status_bar.showMessage(
                        f"Added editable watermark to {len(created)} page(s) — drag or use the Selection bar to edit"
                    )

        elif action == "open_bates":
            prev_cfg = copy.deepcopy(tab.engine.bates_config)
            dlg = BatesDialog(self, config=prev_cfg, total_pages=tab.engine.page_count)
            if dlg.exec():
                new_cfg = None if dlg.remove_requested else dlg.get_config()
                if new_cfg != prev_cfg:
                    tab.engine.set_bates_config(new_cfg)
                    tab.undo_stack.append(
                        _UndoEntry(
                            kind="bates_config",
                            page_idx=tab.current_page,
                            payload=copy.deepcopy(new_cfg),
                            previous_payload=prev_cfg,
                            action="bates_config",
                        )
                    )
                    tab.redo_stack.clear()
                    self._set_tab_dirty(tab, True)
                    self._refresh_after_bates_change(tab)
                    if new_cfg is None:
                        self.status_bar.showMessage("Removed Bates numbering")
                    else:
                        self.status_bar.showMessage(
                            "Updated Bates numbering" if prev_cfg else "Applied Bates numbering"
                        )

        elif action == "open_protect":
            dlg = ProtectDialog(self)
            if dlg.exec():
                path, _ = QFileDialog.getSaveFileName(
                    self,
                    "Save Encrypted PDF",
                    f"Protected_{self._document_stem(tab.engine.name)}.pdf",
                    "PDF Files (*.pdf)",
                )
                if path:
                    path = self._ensure_file_suffix(path, ".pdf")
                    try:
                        enc_bytes = encrypt_pdf_aes256(
                            tab.engine.build_final_pdf_bytes(),
                            dlg.pw1.text(),
                            allow_print=dlg.allow_print.isChecked(),
                            allow_copy=dlg.allow_copy.isChecked(),
                        )
                        write_bytes_atomic(path, enc_bytes)
                    except Exception as err:
                        QMessageBox.critical(self, "Encrypt PDF", f"Could not save encrypted PDF:\n{err}")
                        return
                    self.status_bar.showMessage(f"Saved AES-256 encrypted PDF: {path}")

        elif action == "open_word_flow":
            tab.commit_any_active_editor()
            wf_doc = build_word_flow_document(tab.engine)
            if not wf_doc.blocks and tab.engine.page_count > 0:
                doc = tab.engine._get_preview_doc()
                if any(pg.get_images() for pg in doc):
                    QMessageBox.information(
                        self,
                        "Word-Flow Editor",
                        "No editable vector text blocks were found in this document (it appears to be a scanned or image-only PDF).\n\n"
                        "Use Add Text or Annotation tools to add overlays without replacing scanned pages.",
                    )
                    return
            dlg = WordFlowDialog(
                wf_doc.initial_html or "<p>Type document here...</p>",
                self,
                image_resources=wf_doc.image_resources,
            )
            if dlg.exec():
                planned_changes = plan_word_flow_edits(
                    dlg.get_baseline_html(),
                    dlg.get_html(),
                    wf_doc,
                    existing_edits=tab.engine.in_place_edits,
                )
                if planned_changes is not None:
                    if not planned_changes:
                        self.status_bar.showMessage("No changes made in Word-Flow Editor.")
                        return
                    for new_op, _prev_op in planned_changes:
                        tab.engine.set_in_place_edit(new_op)
                    tab.undo_stack.append(
                        _UndoEntry(
                            kind="batch_in_place_edits",
                            page_idx=planned_changes[0][0].page_idx,
                            payload=planned_changes,
                            previous_payload=planned_changes,
                            action="batch_in_place_edits",
                        )
                    )
                    tab.redo_stack.clear()
                    self._rebuild_tab_pages(tab)
                    self._set_tab_dirty(tab, True)
                    self.sidebar.refresh_annotations()
                    self.sidebar.refresh_thumbnails()
                    self._refresh_tab_search_after_doc_change(tab)
                    self.status_bar.showMessage(
                        f"Applied Word-Flow changes to {len(planned_changes)} text block(s)."
                    )
                else:
                    prev_bates = copy.deepcopy(tab.engine.bates_config)
                    prev_bookmarks = list(tab.engine.custom_bookmarks)
                    prev_meta = get_metadata(tab.engine.base_pdf_bytes)
                    pw_pt, ph_pt = tab.engine.get_page_size(0)
                    new_pdf = build_pdf_from_word_flow_html(
                        dlg.get_html(),
                        page_size=(pw_pt, ph_pt),
                        image_resources=wf_doc.image_resources,
                    )
                    meta_patch = {
                        k: str(prev_meta.get(k, ""))
                        for k in ("title", "author", "subject", "keywords")
                        if prev_meta.get(k)
                    }
                    if meta_patch:
                        new_pdf = update_metadata(new_pdf, meta_patch)
                    self._replace_tab_document(tab, new_pdf)
                    if prev_bates is not None or prev_bookmarks:
                        if prev_bates is not None:
                            tab.engine.set_bates_config(prev_bates)
                        if prev_bookmarks and tab.engine.page_count > 0:
                            max_p = tab.engine.page_count - 1
                            tab.engine.custom_bookmarks = [
                                (t, max(0, min(max_p, p))) for t, p in prev_bookmarks
                            ]
                        if tab.undo_stack and tab.undo_stack[-1].kind == "doc_snapshot":
                            prev_entry = tab.undo_stack[-1]
                            tab.undo_stack[-1] = _UndoEntry(
                                kind="doc_snapshot",
                                page_idx=prev_entry.page_idx,
                                payload=(tab.engine.export_snapshot(), True, tab.current_page),
                                previous_payload=prev_entry.previous_payload,
                                action="doc_snapshot",
                            )
                        self._rebuild_tab_pages(tab)
                        self.sidebar.set_engine(tab.engine, tab.current_page, rotation=tab.rotation)

        elif action == "export_png":
            cur_bytes = tab.engine.build_final_pdf_bytes()
            base = self._document_stem(tab.engine.name)
            path, selected_filter = QFileDialog.getSaveFileName(
                self,
                "Export Page as Image",
                f"{base}_page_{tab.current_page + 1}.png",
                "PNG Image (*.png);;JPEG Image (*.jpg *.jpeg)",
            )
            if path:
                default_ext = ".jpg" if "jpeg" in (selected_filter or "").lower() else ".png"
                path = self._ensure_file_suffix(path, default_ext, (".png", ".jpg", ".jpeg"))
                fmt = "jpeg" if path.lower().endswith((".jpg", ".jpeg")) else "png"
                try:
                    write_bytes_atomic(path, export_page_image(cur_bytes, tab.current_page, dpi=200, fmt=fmt))
                except Exception as err:
                    QMessageBox.critical(self, "Export Page", f"Could not export image:\n{err}")
                    return
                self.status_bar.showMessage(f"Exported page {tab.current_page + 1} to {path}")

        elif action == "export_all_png":
            out_dir = QFileDialog.getExistingDirectory(self, "Select Output Folder for Page Images")
            if out_dir:
                cur_bytes = tab.engine.build_final_pdf_bytes()
                base = self._document_stem(tab.engine.name)
                try:
                    for pno in range(tab.engine.page_count):
                        write_bytes_atomic(
                            os.path.join(out_dir, f"{base}_page_{pno + 1}.png"),
                            export_page_image(cur_bytes, pno, dpi=200, fmt="png"),
                        )
                except Exception as err:
                    QMessageBox.critical(self, "Export Pages", f"Could not export PNG images:\n{err}")
                    return
                QMessageBox.information(self, "Export Complete", f"Exported {tab.engine.page_count} PNG file(s).")

        elif action == "export_text":
            cur_bytes = tab.engine.build_final_pdf_bytes()
            base = self._document_stem(tab.engine.name)
            path, _ = QFileDialog.getSaveFileName(self, "Export Text", f"{base}.txt", "Text Files (*.txt)")
            if path:
                path = self._ensure_file_suffix(path, ".txt")
                try:
                    write_bytes_atomic(path, extract_clean_text(cur_bytes).encode("utf-8"))
                except Exception as err:
                    QMessageBox.critical(self, "Export Text", f"Could not export text:\n{err}")
                    return
                self.status_bar.showMessage(f"Extracted clean text to {path}")

    def _place_image_overlay(
        self, tab: DocumentTab, img_bytes: bytes, max_w: float, max_h: float
    ) -> bool:
        """Place a centered image/signature overlay preserving natural aspect ratio."""
        img = QImage.fromData(img_bytes)
        if img.isNull() or img.width() <= 0 or img.height() <= 0:
            QMessageBox.warning(self, "Insert Image", "The selected image could not be decoded.")
            return False
        if not img_bytes.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
            buf = QBuffer()
            buf.open(QIODevice.WriteOnly)
            if img.save(buf, "PNG"):
                img_bytes = bytes(buf.data())
        scale = min(max_w / float(img.width()), max_h / float(img.height()))
        w_pt = max(24.0, img.width() * scale)
        h_pt = max(24.0, img.height() * scale)
        pw_pt, ph_pt = tab.engine.get_page_size(tab.current_page)
        stp = StampItem(
            page_idx=tab.current_page,
            kind="image",
            rect=(
                pw_pt / 2.0 - w_pt / 2.0,
                ph_pt / 2.0 - h_pt / 2.0,
                pw_pt / 2.0 + w_pt / 2.0,
                ph_pt / 2.0 + h_pt / 2.0,
            ),
            opacity=1.0,
            rotation=0.0,
            image_bytes=img_bytes,
        )
        tab.engine.stamps.setdefault(tab.current_page, []).append(stp)
        self._on_annot_added(tab, tab.current_page, "stamp", stp)
        pw = tab.page_widgets[tab.current_page]
        self._clear_selected_items(tab, except_pw=pw)
        pw.selected_item = stp
        if self.tool_state["tool"] not in ("select", "edit_text", "move"):
            self._set_active_tool("select")
        pw.update()
        tab.scroll_to_rect(tab.current_page, stp.rect)
        self._sync_selection_bar()
        return True

    def _refresh_tab_search_after_doc_change(self, tab: DocumentTab) -> None:
        if tab is not self.current_tab():
            return
        if tab.search_spec is not None and tab.search_spec[0]:
            q, cs, ww = tab.search_spec
            tab.search_hits = tab.engine.search_text(q, case_sensitive=cs, whole_word=ww)
            if not tab.search_hits:
                tab.search_idx = -1
            elif tab.search_idx < 0 or tab.search_idx >= len(tab.search_hits):
                tab.search_idx = 0
            tab._apply_search_highlights()
            self._update_search_label(tab)
            return
        query = self.ribbon.search_input.text().strip()
        if query:
            self.run_search(query)
        else:
            tab.search_hits = []
            tab.search_idx = -1
            tab.search_spec = None
            tab._apply_search_highlights()
            self._update_search_label(tab)

    def _refresh_after_bates_change(self, tab: DocumentTab) -> None:
        self._rebuild_tab_pages(tab)
        if tab is self.current_tab():
            self.sidebar.refresh_thumbnails()
            self._refresh_tab_search_after_doc_change(tab)

    def _replace_tab_document(
        self,
        tab: DocumentTab,
        new_bytes: bytes,
        mark_dirty: bool = True,
        record_undo: bool = True,
    ) -> None:
        self._suppress_add_text_revert = True
        try:
            tab.commit_any_active_editor()
        finally:
            self._suppress_add_text_revert = False
        if tab is self.current_tab():
            self._hide_floating_bar()
        old_engine = tab.engine
        old_path = old_engine.file_path
        old_name = old_engine.name
        prev_pw = old_engine._password
        prev_perms = getattr(old_engine, "_encryption_perms", None)
        prev_page = tab.current_page
        prev_base_mod = tab.base_modified
        before_snap = old_engine.export_snapshot() if record_undo else None

        tab.engine = PDFDocumentEngine(new_bytes, name=old_name, file_path=old_path)
        old_engine.invalidate_cache()
        if prev_pw:
            tab.engine._password = prev_pw
            tab.engine._encryption_perms = prev_perms
        tab.current_page = min(tab.current_page, max(0, tab.engine.page_count - 1))
        if record_undo and before_snap is not None:
            after_snap = tab.engine.export_snapshot()
            tab.undo_stack.append(
                _UndoEntry(
                    kind="doc_snapshot",
                    page_idx=prev_page,
                    payload=(after_snap, mark_dirty, tab.current_page),
                    previous_payload=(before_snap, prev_base_mod, prev_page),
                    action="doc_snapshot",
                )
            )
            tab.redo_stack.clear()
            doc_snaps = [i for i, e in enumerate(tab.undo_stack) if e.kind == "doc_snapshot"]
            while len(doc_snaps) > 10:
                drop_idx = doc_snaps.pop(0)
                tab.undo_stack.pop(drop_idx)
                doc_snaps = [i for i, e in enumerate(tab.undo_stack) if e.kind == "doc_snapshot"]
        else:
            tab.undo_stack.clear()
            tab.redo_stack.clear()

        tab.base_modified = mark_dirty
        self._set_tab_dirty(tab, mark_dirty or bool(tab.undo_stack))
        self._rebuild_tab_pages(tab)
        if tab is self.current_tab():
            self.sidebar.set_engine(tab.engine, tab.current_page, rotation=tab.rotation)
            self._refresh_tab_search_after_doc_change(tab)

    def open_metadata_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            return
        tab.commit_any_active_editor()
        cur_meta = get_metadata(tab.engine.base_pdf_bytes)
        dlg = MetadataDialog(cur_meta, self)
        if dlg.exec():
            new_meta = {
                "title": dlg.title.text(),
                "author": dlg.author.text(),
                "subject": dlg.subject.text(),
                "keywords": dlg.keywords.text(),
            }
            if all(new_meta[k] == str(cur_meta.get(k) or "") for k in new_meta):
                self.status_bar.showMessage("No changes to document properties")
                return
            before_snap = tab.engine.export_snapshot()
            prev_base_mod = tab.base_modified
            prev_page = tab.current_page
            tab.engine.base_pdf_bytes = update_metadata(
                tab.engine.base_pdf_bytes,
                new_meta,
            )
            tab.engine._base_revision += 1
            tab.engine.invalidate_cache()
            tab.base_modified = True
            after_snap = tab.engine.export_snapshot()
            tab.undo_stack.append(
                _UndoEntry(
                    kind="doc_snapshot",
                    page_idx=prev_page,
                    payload=(after_snap, True, tab.current_page),
                    previous_payload=(before_snap, prev_base_mod, prev_page),
                    action="doc_snapshot",
                )
            )
            tab.redo_stack.clear()
            self._set_tab_dirty(tab, True)
            self.status_bar.showMessage("Updated document metadata")

    @staticmethod
    def _document_stem(name: str) -> str:
        """Return a safe filename stem for export defaults."""
        clean = (name or "").strip()
        if clean.lower().endswith(".pdf"):
            clean = clean[:-4]
        else:
            clean = os.path.splitext(clean)[0]
        return clean.strip() or "document"

    @staticmethod
    def _ensure_file_suffix(
        path: str, suffix: str, valid_suffixes: tuple[str, ...] | None = None
    ) -> str:
        """Append default extension when caller omits an expected file suffix."""
        allowed = valid_suffixes or (suffix,)
        return path if path.lower().endswith(allowed) else f"{path}{suffix}"

    @staticmethod
    def _finalize_bytes_for_disk(tab: DocumentTab, raw_bytes: bytes) -> bytes:
        pw = tab.engine._password
        if not pw:
            return raw_bytes
        perms = getattr(tab.engine, "_encryption_perms", None)
        allow_print = True if perms is None else bool(perms & pymupdf.PDF_PERM_PRINT)
        allow_copy = True if perms is None else bool(perms & pymupdf.PDF_PERM_COPY)
        return encrypt_pdf_aes256(raw_bytes, pw, allow_print=allow_print, allow_copy=allow_copy)

    def save_current_pdf(self) -> bool:
        tab = self.current_tab()
        if not tab:
            return False
        tab.commit_any_active_editor()
        if not tab.engine.file_path:
            return self.save_as_current_pdf()
        try:
            out_bytes = tab.engine.build_final_pdf_bytes()
            write_bytes_atomic(tab.engine.file_path, self._finalize_bytes_for_disk(tab, out_bytes))
        except OSError as err:
            QMessageBox.critical(self, "Save PDF", f"Could not save file:\n{err}")
            return False
        self._replace_tab_document(tab, out_bytes, mark_dirty=False, record_undo=False)
        self.status_bar.showMessage(f"Saved {tab.engine.file_path}")
        return True

    def save_incremental_current_pdf(self) -> bool:
        tab = self.current_tab()
        if not tab:
            return False
        tab.commit_any_active_editor()
        if not tab.engine.file_path:
            return self.save_as_current_pdf()
        try:
            out_bytes, used_inc = tab.engine.build_incremental_pdf_bytes()
            write_bytes_atomic(tab.engine.file_path, self._finalize_bytes_for_disk(tab, out_bytes))
        except OSError as err:
            QMessageBox.critical(self, "Save Incremental", f"Could not save file:\n{err}")
            return False
        self._replace_tab_document(tab, out_bytes, mark_dirty=False, record_undo=False)
        mode_lbl = "incrementally (original bytes preserved)" if used_inc else "(full rewrite required)"
        self.status_bar.showMessage(f"Saved {tab.engine.file_path} {mode_lbl}")
        return True

    def save_as_current_pdf(self) -> bool:
        tab = self.current_tab()
        if not tab:
            return False
        tab.commit_any_active_editor()
        suggested = tab.engine.file_path or tab.engine.name
        path, _ = QFileDialog.getSaveFileName(self, "Save PDF As", suggested, "PDF Files (*.pdf)")
        if not path:
            return False
        path = self._ensure_file_suffix(path, ".pdf")
        try:
            out_bytes = tab.engine.build_final_pdf_bytes()
            write_bytes_atomic(path, self._finalize_bytes_for_disk(tab, out_bytes))
        except OSError as err:
            QMessageBox.critical(self, "Save PDF As", f"Could not save file:\n{err}")
            return False
        tab.engine.file_path = path
        tab.engine.name = os.path.basename(path)
        for i in range(self.tabs.count()):
            if self.tabs.tabData(i) is tab:
                self._update_tab_tooltip(tab, i)
                break
        self._replace_tab_document(tab, out_bytes, mark_dirty=False, record_undo=False)
        self._record_recent_file(path)
        self.status_bar.showMessage(f"Saved as {path}")
        return True

    def open_find_replace_dialog(self) -> FindReplaceDialog | None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Find & Replace", "Please open a PDF document first.")
            return None
        dlg = self._find_replace_dlg
        if dlg is None or not shiboken6.isValid(dlg):
            dlg = FindReplaceDialog(self.ribbon.search_input.text().strip(), self)
            dlg.findNextRequested.connect(self._on_fr_find_next)
            dlg.findPrevRequested.connect(lambda q, cs, ww: self._on_fr_find_next(q, cs, ww, delta=-1))
            dlg.replaceNextRequested.connect(self._on_fr_replace_next)
            dlg.replaceAllRequested.connect(self._on_fr_replace_all)
            self._find_replace_dlg = dlg
        elif self.ribbon.search_input.text().strip() and not dlg.find_input.text().strip():
            dlg.find_input.setText(self.ribbon.search_input.text().strip())
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        dlg.find_input.setFocus()
        dlg.find_input.selectAll()
        return dlg

    def _build_command_palette_actions(self) -> list[tuple[str, str, object]]:
        actions: list[tuple[str, str, object]] = [
            ("New Blank PDF", "Ctrl+N", self.new_blank_pdf),
            ("Open PDF...", "Ctrl+O", self.open_file_dialog),
            ("Save PDF", "Ctrl+S", self.save_current_pdf),
            ("Save PDF As...", "Ctrl+Shift+S", self.save_as_current_pdf),
            ("Save Incremental (Preserve Original Bytes)", "Save", self.save_incremental_current_pdf),
            ("Print Document...", "Ctrl+P", self.print_current_pdf),
            ("Find & Replace...", "Ctrl+H", self.open_find_replace_dialog),
            ("Toggle Dark / Light Theme", "Theme", self.toggle_theme),
            ("Zoom: Fit Width", "Ctrl+0", lambda: self.set_zoom_mode("Fit Width")),
            ("Zoom: Fit Page", "Ctrl+2", lambda: self.set_zoom_mode("Fit Page")),
            ("Zoom: Actual Size (100%)", "Ctrl+1", lambda: self.set_zoom_mode("100%")),
            ("Toggle Two-Up / Spread View", "Ctrl+Shift+2", self.toggle_two_up_mode),
            ("Toggle Two-Up Cover Page", "View", self.toggle_cover_page_mode),
            ("Toggle Dark-Page / Inverted Reading", "Ctrl+Shift+I", self.toggle_invert_pages),
            ("Rotate View Clockwise", "Ctrl+R", self.rotate_clockwise),
            ("Rotate View Counter-Clockwise", "Ctrl+Shift+R", lambda: self._rotate_view(-90)),
            ("Organize Pages...", "Pages", lambda: self._on_tool_action("open_organizer", {})),
            ("Split PDF...", "Pages", lambda: self._on_tool_action("open_split", {})),
            ("Merge / Combine PDFs...", "Pages", lambda: self._on_tool_action("open_merge", {})),
            ("Insert Blank Page", "Pages", lambda: self._on_tool_action("insert_blank", {})),
            ("Add / Edit Watermark...", "Edit", lambda: self._on_tool_action("open_watermark", {})),
            ("Headers, Footers & Bates...", "Edit", lambda: self._on_tool_action("open_bates", {})),
            ("Word-Flow Document Editor...", "Edit", lambda: self._on_tool_action("open_word_flow", {})),
            ("Create Signature...", "Sign", lambda: self._on_tool_action("open_signature", {})),
            ("Flatten Form Fields", "Forms", lambda: self._on_tool_action("flatten_forms", {})),
            ("Export Form Data (JSON/FDF/XFDF)...", "Forms", self.export_form_data_dialog),
            ("Import Form Data (JSON/FDF/XFDF)...", "Forms", self.import_form_data_dialog),
            ("Form Field Properties...", "Forms", self.open_form_properties_dialog),
            ("Add Form Field...", "Forms", self.open_add_form_field_dialog),
            ("Reset Form Fields", "Forms", self.reset_current_form),
            ("Validate Required Form Fields", "Forms", self.validate_current_form),
            ("Encrypt / Protect PDF...", "Protect", lambda: self._on_tool_action("open_protect", {})),
            ("Export Current Page as PNG...", "Export", lambda: self._on_tool_action("export_png", {})),
            ("Export Pages as Images...", "Export", self.open_export_images_dialog),
            ("Export All Text...", "Export", lambda: self._on_tool_action("export_text", {})),
            ("Document Properties...", "Metadata", self.open_metadata_dialog),
            ("Attachments...", "Document", self.open_attachments_dialog),
            ("Sanitize Document...", "Security", self.open_sanitize_dialog),
            ("Search & Redact...", "Security", self.open_search_redact_dialog),
            ("Inspect Digital Signatures", "Security", self.open_signatures_inspector),
            ("Sign with PKCS#12 Certificate (.pfx)...", "Security", self.open_sign_pkcs12_dialog),
            ("Security & Permissions Inspector", "Security", self.open_security_inspector),
            ("Compare with Another PDF...", "Compare", self.open_compare_pdfs_dialog),
            ("Document Audit (Fonts, Images & Links)...", "Document", self.open_document_audit_dialog),
            ("Annotations Summary Export...", "Review", self.open_annotations_summary_dialog),
            ("Document Preflight & Statistics...", "Document", self.open_preflight_dialog),
            ("Page Dimensions & Keywords...", "Document", self.open_page_info_dialog),
            ("Interleave Odd/Even PDFs...", "Pages", self.open_interleave_dialog),
            ("Page Labels Editor...", "Pages", self.open_page_labels_dialog),
            ("Corner / Margin Text Stamp...", "Pages", self.open_corner_stamp_dialog),
            ("Remove Blank Pages", "Pages", self.remove_blank_pages_action),
            ("Burst PDF to Single Pages...", "Split", self.open_burst_pdf_dialog),
            ("Extract Pages to New Tab...", "Pages", self.open_extract_pages_dialog),
            ("Add Page Margins / Padding...", "Pages", self.open_add_margins_dialog),
            ("Verify PDF Integrity", "Document", self.verify_current_pdf_integrity),
            ("Strip Metadata & XMP", "Security", self.strip_current_pdf_metadata),
            ("Strip External Links", "Security", self.strip_current_pdf_links),
            ("Strip All Annotations", "Security", self.strip_current_pdf_annotations),
            ("Strip Bookmarks / Outline", "Outline", self.strip_current_pdf_outline),
            ("Rotate Page Range...", "Pages", self.rotate_page_range_action),
            ("Delete Page Range...", "Pages", self.delete_page_range_action),
            ("Export Links Report...", "Export", self.export_links_report_action),
            ("Export Metadata (JSON)...", "Export", self.export_metadata_json_action),
            ("Export Tables (CSV)...", "Export", self.export_tables_csv_action),
            ("Audit Form Fields", "Forms", self.audit_current_form_fields),
            ("Export Full Audit Report...", "Export", self.export_full_audit_report_action),
            ("Cleanup & Optimize PDF", "Save", self.cleanup_and_optimize_action),
            ("Split Into N Parts...", "Split", self.split_into_n_parts_action),
            ("Normalize Page Sizes...", "Pages", self.normalize_page_sizes_action),
            ("Export Text Diff vs PDF...", "Compare", self.export_text_diff_action),
            ("Build Contact Sheet PDF...", "Pages", self.build_contact_sheet_action),
            ("Classify Color / B&W Pages", "Document", self.classify_page_colors_action),
            ("Normalize Bookmarks Hierarchy", "Outline", self.normalize_outline_action),
            ("Export Pages (JSONL)...", "Export", self.export_pages_jsonl_action),
            ("Find Duplicate Pages", "Pages", self.find_duplicate_pages_action),
            ("Remove Duplicate Pages", "Pages", self.remove_duplicate_pages_action),
            ("Export Summary (Markdown)...", "Export", self.export_summary_markdown_action),
            ("Export Links (HTML)...", "Export", self.export_links_html_action),
            ("Count Pattern Matches...", "Search", self.count_pattern_matches_action),
            ("Split Odd / Even PDFs...", "Split", self.split_odd_even_action),
            ("Export Bookmarks (CSV)...", "Export", self.export_toc_csv_action),
            ("Audit Page Sizes (Bytes)", "Document", self.audit_page_sizes_action),
            ("Crop Pages by Percent...", "Pages", self.crop_pages_by_percent_action),
            ("Audit Page Labels", "Pages", self.audit_page_labels_action),
            ("New Template PDF...", "Pages", self.new_template_pdf_action),
            ("Search Snippets...", "Search", self.search_snippets_action),
            ("Export Pages as Images (ZIP)...", "Export", self.export_pages_images_zip_action),
            ("Reorder Pages by Sequence...", "Pages", self.reorder_pages_action),
            ("Export Metadata (Markdown)...", "Export", self.export_metadata_markdown_action),
            ("Lock All Form Fields", "Forms", self.lock_form_fields_action),
            ("Strip JavaScript Actions", "Security", self.strip_javascript_action),
            ("Shift Bookmark Pages...", "Outline", self.shift_outline_pages_action),
            ("Extract First / Last N Pages...", "Pages", self.extract_head_tail_action),
            ("Export Form Schema (JSON)...", "Forms", self.export_form_schema_json_action),
            ("Run Local OCR (Tesseract)", "OCR", self.run_local_ocr),
            ("Calibrated Measurements...", "Tools", self.open_measurements_dialog),
            ("Optimize / Compress PDF...", "Save", self.open_optimize_dialog),
            ("Edit Bookmarks / Outline Tree...", "Outline", self.open_outline_editor_dialog),
            ("Crop Pages...", "Pages", self.open_crop_pages_dialog),
            ("Page Boxes Inspector...", "Pages", self.open_page_boxes_dialog),
            ("Resize / Scale Pages...", "Pages", self.open_resize_pages_dialog),
            ("Reopen Closed Tab", "Ctrl+Shift+T", self._reopen_last_closed_tab),
        ]
        return actions

    def reset_current_form(self) -> None:
        tab = self.current_tab()
        if not tab:
            return
        cur_bytes = tab.engine.build_final_pdf_bytes()
        new_bytes, cnt = reset_form_fields(cur_bytes)
        if cnt == 0:
            self.status_bar.showMessage("No form fields to reset")
            return
        self._replace_tab_document(tab, new_bytes)
        self.status_bar.showMessage(f"Reset {cnt} form field(s)")

    def validate_current_form(self) -> None:
        tab = self.current_tab()
        if not tab:
            return
        missing = find_missing_required_fields(tab.engine.build_final_pdf_bytes())
        if not missing:
            QMessageBox.information(self, "Form Validation", "All required form fields are completed.")
            return
        names = "\n".join(f"• {m['name']} (page {m['page_idx'] + 1})" for m in missing)
        QMessageBox.warning(self, "Missing Required Fields", f"Empty required field(s):\n{names}")
        self.go_to_page(missing[0]["page_idx"])

    def open_add_form_field_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Add Form Field", "Please open a PDF document first.")
            return
        dlg = AddFormFieldDialog(tab.current_page, self)
        if dlg.exec():
            sp = dlg.spec()
            cur_bytes = tab.engine.build_final_pdf_bytes()
            new_bytes = add_form_field(
                cur_bytes,
                sp["page_idx"],
                sp["field_type"],
                sp["field_name"],
                sp["rect"],
                value=sp["value"],
                choices=sp["choices"],
            )
            self._replace_tab_document(tab, new_bytes)
            self.status_bar.showMessage(f"Added {sp['field_type']} field '{sp['field_name']}'")

    def open_form_properties_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Form Properties", "Please open a PDF document first.")
            return
        cur_bytes = tab.engine.build_final_pdf_bytes()
        dlg = FormFieldPropertiesDialog(cur_bytes, self)
        if dlg.exec() and dlg.modified_bytes is not None:
            self._replace_tab_document(tab, dlg.modified_bytes)
            self.status_bar.showMessage("Updated form field properties")

    def export_form_data_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Export Form Data", "Please open a PDF document first.")
            return
        stem = self._document_stem(tab.engine.name)
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Form Data",
            f"{stem}_form.json",
            "JSON (*.json);;XFDF (*.xfdf);;FDF (*.fdf)",
        )
        if not path:
            return
        ext = os.path.splitext(path)[1].lower().lstrip(".")
        fmt = ext if ext in ("json", "fdf", "xfdf") else "json"
        raw = export_form_data(tab.engine.build_final_pdf_bytes(), fmt=fmt)
        write_bytes_atomic(path, raw)
        self.status_bar.showMessage(f"Exported form data to {path}")

    def import_form_data_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Import Form Data", "Please open a PDF document first.")
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import Form Data",
            "",
            "Form Data (*.json *.xfdf *.fdf);;All Files (*.*)",
        )
        if not path:
            return
        ext = os.path.splitext(path)[1].lower().lstrip(".")
        fmt = ext if ext in ("json", "fdf", "xfdf") else "json"
        with open(path, "rb") as f:
            payload = f.read()
        try:
            new_bytes, count = import_form_data(tab.engine.build_final_pdf_bytes(), payload, fmt=fmt)
        except Exception as err:
            QMessageBox.warning(self, "Import Form Data", f"Could not import form data:\n{err}")
            return
        self._replace_tab_document(tab, new_bytes)
        self.status_bar.showMessage(f"Imported {count} form field value(s)")

    def open_resize_pages_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Resize Pages", "Please open a PDF document first.")
            return
        tab.commit_any_active_editor()
        dlg = ResizePagesDialog(self)
        if dlg.exec():
            tw, th = dlg.target_size()
            targets = None if dlg.chk_all.isChecked() else [tab.current_page]
            cur_bytes = tab.engine.build_final_pdf_bytes()
            new_bytes = resize_pages(cur_bytes, tw, th, page_indices=targets)
            self._replace_tab_document(tab, new_bytes)
            self.status_bar.showMessage(f"Resized pages to {int(round(tw))}×{int(round(th))} pt")

    def open_page_boxes_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Page Boxes", "Please open a PDF document first.")
            return
        tab.commit_any_active_editor()
        cur_bytes = tab.engine.build_final_pdf_bytes()
        dlg = PageBoxesDialog(cur_bytes, tab.current_page, self)
        if dlg.exec():
            box_name, rect = dlg.selected_box()
            targets = None if dlg.chk_all.isChecked() else [tab.current_page]
            try:
                new_bytes = set_page_box(cur_bytes, box_name, rect, page_indices=targets)
            except ValueError as err:
                QMessageBox.warning(self, "Page Boxes", str(err))
                return
            self._replace_tab_document(tab, new_bytes)
            self.status_bar.showMessage(f"Updated {box_name}")

    def open_crop_pages_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Crop Pages", "Please open a PDF document first.")
            return
        tab.commit_any_active_editor()
        dlg = CropPagesDialog(tab.engine.page_count, tab.current_page, self)
        if dlg.exec():
            cur_bytes = tab.engine.build_final_pdf_bytes()
            try:
                new_bytes = crop_pages(
                    cur_bytes,
                    left=dlg.left_spin.value(),
                    top=dlg.top_spin.value(),
                    right=dlg.right_spin.value(),
                    bottom=dlg.bottom_spin.value(),
                    page_indices=dlg.target_page_indices(),
                    reset=dlg.reset_requested,
                )
            except ValueError as err:
                QMessageBox.warning(self, "Crop Pages", str(err))
                return
            self._replace_tab_document(tab, new_bytes)
            self.status_bar.showMessage("Reset page CropBox" if dlg.reset_requested else "Cropped selected pages")

    def open_outline_editor_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Outline Editor", "Please open a PDF document first.")
            return
        tab.commit_any_active_editor()
        cur_bytes = tab.engine.build_final_pdf_bytes()
        dlg = OutlineEditorDialog(cur_bytes, self)
        if dlg.exec():
            new_bytes = set_toc_entries(cur_bytes, dlg.get_toc())
            self._replace_tab_document(tab, new_bytes)
            self.sidebar.refresh_outline()
            self.status_bar.showMessage("Updated document outline")

    def open_optimize_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Optimize PDF", "Please open a PDF document first.")
            return
        tab.commit_any_active_editor()
        cur_bytes = tab.engine.build_final_pdf_bytes()
        dlg = OptimizeDialog(cur_bytes, self)
        if dlg.exec() and dlg.optimized_bytes is not None:
            self._replace_tab_document(tab, dlg.optimized_bytes)
            self.status_bar.showMessage(
                f"Optimized PDF: {len(cur_bytes):,} → {len(dlg.optimized_bytes):,} bytes"
            )

    def open_export_images_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Export Images", "Please open a PDF document first.")
            return
        dlg = ExportImagesDialog(tab.engine.page_count, tab.current_page, tab.engine.name, self)
        if not dlg.exec():
            return
        out_dir = QFileDialog.getExistingDirectory(self, "Select Output Folder for Images")
        if not out_dir:
            return
        raw = tab.engine.build_final_pdf_bytes()
        fmt = dlg.selected_format()
        dpi = dlg.dpi_spin.value()
        stem = self._document_stem(tab.engine.name)
        pages = dlg.target_page_indices()
        for pno in pages:
            data = export_page_image(raw, pno, dpi=dpi, fmt=fmt)
            write_bytes_atomic(os.path.join(out_dir, f"{stem}_page_{pno + 1}.{fmt}"), data)
        self.status_bar.showMessage(f"Exported {len(pages)} image(s) to {out_dir}")

    def open_measurements_dialog(self) -> None:
        dlg = MeasurementsDialog(parent=self)
        dlg.exec()

    def open_document_audit_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Document Audit", "Please open a PDF document first.")
            return
        dlg = DocumentAuditDialog(tab.engine.build_final_pdf_bytes(), parent=self)
        if dlg.exec() == DocumentAuditDialog.Accepted and dlg.jump_page_idx is not None:
            self.go_to_page(dlg.jump_page_idx)

    def open_annotations_summary_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Annotations Summary", "Please open a PDF document first.")
            return
        dlg = AnnotationSummaryDialog(tab.engine.build_final_pdf_bytes(), parent=self)
        dlg.exec()

    def open_preflight_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Preflight & Statistics", "Please open a PDF document first.")
            return
        dlg = PreflightDialog(tab.engine.build_final_pdf_bytes(), parent=self)
        dlg.exec()

    def open_page_info_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Page Info", "Please open a PDF document first.")
            return
        dlg = PageInfoDialog(tab.engine.build_final_pdf_bytes(), parent=self)
        dlg.exec()

    def open_interleave_dialog(self) -> None:
        dlg = InterleaveDialog(parent=self)
        if dlg.exec() == InterleaveDialog.Accepted and dlg.merged_bytes:
            self.open_pdf_bytes(dlg.merged_bytes, "interleaved.pdf")
            self.status_bar.showMessage("Opened interleaved PDF")

    def open_page_labels_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Page Labels", "Please open a PDF document first.")
            return
        dlg = PageLabelsDialog(tab.engine.build_final_pdf_bytes(), parent=self)
        if dlg.exec() == PageLabelsDialog.Accepted and dlg.modified_bytes:
            self._replace_tab_document(tab, dlg.modified_bytes)
            self.status_bar.showMessage("Updated PDF page labels")

    def open_corner_stamp_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Corner Stamp", "Please open a PDF document first.")
            return
        dlg = CornerStampDialog(tab.engine.build_final_pdf_bytes(), parent=self)
        if dlg.exec() == CornerStampDialog.Accepted and dlg.modified_bytes:
            self._replace_tab_document(tab, dlg.modified_bytes)
            self.status_bar.showMessage("Applied corner text stamp")

    def remove_blank_pages_action(self) -> None:
        from app.core.document_ops import remove_blank_pages

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Remove Blank Pages", "Please open a PDF document first.")
            return
        cleaned, removed = remove_blank_pages(tab.engine.build_final_pdf_bytes())
        if removed == 0:
            self.status_bar.showMessage("No blank pages detected")
            return
        self._replace_tab_document(tab, cleaned)
        self.status_bar.showMessage(f"Removed {removed} blank page(s)")

    def open_burst_pdf_dialog(self) -> None:
        from app.core.document_ops import burst_pdf_pages

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Burst PDF", "Please open a PDF document first.")
            return
        out_dir = QFileDialog.getExistingDirectory(self, "Choose Folder for Single-Page PDFs")
        if not out_dir:
            return
        try:
            parts = burst_pdf_pages(tab.engine.build_final_pdf_bytes(), tab.engine.name)
            for fname, data in parts:
                write_bytes_atomic(os.path.join(out_dir, fname), data)
        except Exception as err:
            QMessageBox.warning(self, "Burst PDF", f"Could not write single-page PDFs:\n{err}")
            return
        self.status_bar.showMessage(f"Burst {len(parts)} page(s) to {out_dir}")

    def open_extract_pages_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Extract Pages", "Please open a PDF document first.")
            return
        dlg = ExtractPagesDialog(tab.engine.build_final_pdf_bytes(), tab.engine.page_count, parent=self)
        if dlg.exec() == ExtractPagesDialog.Accepted and dlg.extracted_bytes:
            stem = self._document_stem(tab.engine.name)
            self.open_pdf_bytes(dlg.extracted_bytes, f"{stem}_extracted.pdf")
            self.status_bar.showMessage("Opened extracted pages in new tab")

    def open_add_margins_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Add Margins", "Please open a PDF document first.")
            return
        dlg = AddMarginsDialog(tab.engine.build_final_pdf_bytes(), parent=self)
        if dlg.exec() == AddMarginsDialog.Accepted and dlg.modified_bytes:
            self._replace_tab_document(tab, dlg.modified_bytes)
            self.status_bar.showMessage("Added padding margins to all pages")

    def verify_current_pdf_integrity(self) -> None:
        from app.core.document_ops import verify_pdf_integrity

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Verify Integrity", "Please open a PDF document first.")
            return
        rep = verify_pdf_integrity(tab.engine.build_final_pdf_bytes())
        if rep["ok"]:
            msg = f"PDF OK — {rep['page_count']} page(s), {rep['xref_count']} xrefs."
            self.status_bar.showMessage(msg)
            QMessageBox.information(self, "Verify PDF Integrity", msg)
        else:
            QMessageBox.warning(self, "Verify PDF Integrity", "\n".join(rep["errors"]))

    def strip_current_pdf_metadata(self) -> None:
        from app.core.document_ops import strip_pdf_metadata

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Strip Metadata", "Please open a PDF document first.")
            return
        cleaned = strip_pdf_metadata(tab.engine.build_final_pdf_bytes())
        self._replace_tab_document(tab, cleaned)
        self.status_bar.showMessage("Cleared document metadata and XMP stream")

    def strip_current_pdf_links(self) -> None:
        from app.core.document_ops import strip_pdf_links

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Strip Links", "Please open a PDF document first.")
            return
        cleaned, removed = strip_pdf_links(tab.engine.build_final_pdf_bytes(), external_only=True)
        if removed == 0:
            self.status_bar.showMessage("No external links found")
            return
        self._replace_tab_document(tab, cleaned)
        self.status_bar.showMessage(f"Removed {removed} external link(s)")

    def strip_current_pdf_annotations(self) -> None:
        from app.core.document_ops import strip_pdf_annotations

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Strip Annotations", "Please open a PDF document first.")
            return
        cleaned, removed = strip_pdf_annotations(tab.engine.build_final_pdf_bytes())
        if removed == 0:
            self.status_bar.showMessage("No annotations found")
            return
        self._replace_tab_document(tab, cleaned)
        self.status_bar.showMessage(f"Removed {removed} annotation(s)")

    def strip_current_pdf_outline(self) -> None:
        from app.core.document_ops import strip_pdf_outline

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Strip Bookmarks", "Please open a PDF document first.")
            return
        cleaned, removed = strip_pdf_outline(tab.engine.build_final_pdf_bytes())
        if removed == 0:
            self.status_bar.showMessage("No bookmarks found")
            return
        self._replace_tab_document(tab, cleaned)
        self.status_bar.showMessage(f"Removed {removed} bookmark(s)")

    def rotate_page_range_action(self) -> None:
        from app.core.document_ops import rotate_pages_by_range

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Rotate Page Range", "Please open a PDF document first.")
            return
        rng, ok = QInputDialog.getText(
            self, "Rotate Page Range", f"Pages to rotate 90° CW (1–{tab.engine.page_count}):", text=f"1-{tab.engine.page_count}"
        )
        if not ok or not rng.strip():
            return
        try:
            updated = rotate_pages_by_range(tab.engine.build_final_pdf_bytes(), rng, 90)
        except ValueError as err:
            QMessageBox.warning(self, "Rotate Page Range", str(err))
            return
        self._replace_tab_document(tab, updated)
        self.status_bar.showMessage(f"Rotated pages {rng.strip()} by 90° CW")

    def delete_page_range_action(self) -> None:
        from app.core.document_ops import delete_pages_by_range

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Delete Page Range", "Please open a PDF document first.")
            return
        rng, ok = QInputDialog.getText(
            self, "Delete Page Range", f"Pages to delete (1–{tab.engine.page_count}):"
        )
        if not ok or not rng.strip():
            return
        try:
            updated, deleted = delete_pages_by_range(tab.engine.build_final_pdf_bytes(), rng)
        except ValueError as err:
            QMessageBox.warning(self, "Delete Page Range", str(err))
            return
        self._replace_tab_document(tab, updated)
        self.status_bar.showMessage(f"Deleted {deleted} page(s)")

    def export_links_report_action(self) -> None:
        from app.core.document_ops import export_links_report

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Export Links Report", "Please open a PDF document first.")
            return
        stem = self._document_stem(tab.engine.name)
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Links Report", f"{stem}_links.csv", "CSV Files (*.csv);;Markdown Files (*.md);;JSON Files (*.json)"
        )
        if not path:
            return
        ext = os.path.splitext(path)[1].lower()
        fmt = "markdown" if ext == ".md" else ("json" if ext == ".json" else "csv")
        try:
            write_bytes_atomic(path, export_links_report(tab.engine.build_final_pdf_bytes(), fmt=fmt).encode("utf-8"))
        except OSError as err:
            QMessageBox.warning(self, "Export Links Report", f"Could not save report:\n{err}")
            return
        self.status_bar.showMessage(f"Exported links report to {path}")

    def export_metadata_json_action(self) -> None:
        from app.core.document_ops import export_metadata_json

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Export Metadata", "Please open a PDF document first.")
            return
        stem = self._document_stem(tab.engine.name)
        path, _ = QFileDialog.getSaveFileName(self, "Export Metadata JSON", f"{stem}_metadata.json", "JSON Files (*.json)")
        if not path:
            return
        try:
            write_bytes_atomic(path, export_metadata_json(tab.engine.build_final_pdf_bytes()).encode("utf-8"))
        except OSError as err:
            QMessageBox.warning(self, "Export Metadata", f"Could not save JSON:\n{err}")
            return
        self.status_bar.showMessage(f"Exported metadata JSON to {path}")

    def export_tables_csv_action(self) -> None:
        from app.core.document_ops import export_page_tables_csv

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Export Tables", "Please open a PDF document first.")
            return
        csv_txt, tbl_cnt = export_page_tables_csv(tab.engine.build_final_pdf_bytes())
        if tbl_cnt == 0:
            self.status_bar.showMessage("No tables detected")
            return
        stem = self._document_stem(tab.engine.name)
        path, _ = QFileDialog.getSaveFileName(self, "Export Tables CSV", f"{stem}_tables.csv", "CSV Files (*.csv)")
        if not path:
            return
        try:
            write_bytes_atomic(path, csv_txt.encode("utf-8"))
        except OSError as err:
            QMessageBox.warning(self, "Export Tables", f"Could not save CSV:\n{err}")
            return
        self.status_bar.showMessage(f"Exported {tbl_cnt} table(s) to {path}")

    def audit_current_form_fields(self) -> None:
        from app.core.document_ops import audit_form_fields

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Audit Form Fields", "Please open a PDF document first.")
            return
        rep = audit_form_fields(tab.engine.build_final_pdf_bytes())
        by_type = ", ".join(f"{k}: {v}" for k, v in sorted(rep["by_type"].items())) or "none"
        msg = (
            f"Total fields: {rep['total_fields']}\n"
            f"By type: {by_type}\n"
            f"Required: {rep['required_count']} (missing: {len(rep['missing_required'])})\n"
            f"Read-only: {rep['read_only_count']}"
        )
        QMessageBox.information(self, "Form Fields Audit", msg)
        self.status_bar.showMessage(
            f"Form audit: {rep['total_fields']} field(s), {len(rep['missing_required'])} missing required"
        )

    def export_full_audit_report_action(self) -> None:
        from app.core.document_ops import export_full_audit_report

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Export Full Audit Report", "Please open a PDF document first.")
            return
        stem = self._document_stem(tab.engine.name)
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Full Audit Report",
            f"{stem}_audit.json",
            "JSON Files (*.json);;Markdown Files (*.md)",
        )
        if not path:
            return
        ext = os.path.splitext(path)[1].lower()
        fmt = "markdown" if ext == ".md" else "json"
        txt = export_full_audit_report(tab.engine.build_final_pdf_bytes(), fmt=fmt)
        try:
            write_bytes_atomic(path, txt.encode("utf-8"))
        except OSError as err:
            QMessageBox.warning(self, "Export Full Audit Report", f"Could not save report:\n{err}")
            return
        self.status_bar.showMessage(f"Exported full audit report to {path}")

    def cleanup_and_optimize_action(self) -> None:
        from app.core.document_ops import cleanup_and_optimize_pdf

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Cleanup & Optimize PDF", "Please open a PDF document first.")
            return
        tab.commit_any_active_editor()
        new_bytes, stats = cleanup_and_optimize_pdf(tab.engine.build_final_pdf_bytes())
        self._replace_tab_document(tab, new_bytes)
        self.status_bar.showMessage(
            f"Cleaned & optimized: removed {stats['removed_blank_pages']} blank page(s), "
            f"saved {stats['saved_bytes']} B"
        )

    def split_into_n_parts_action(self) -> None:
        from app.core.document_ops import split_pdf_into_n_parts

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Split Into N Parts", "Please open a PDF document first.")
            return
        max_parts = max(2, tab.engine.page_count)
        parts, ok = QInputDialog.getInt(self, "Split Into N Parts", "Number of parts:", 2, 1, max_parts)
        if not ok:
            return
        out_dir = QFileDialog.getExistingDirectory(self, "Select Output Folder for Split Parts")
        if not out_dir:
            return
        try:
            chunks = split_pdf_into_n_parts(
                tab.engine.build_final_pdf_bytes(),
                int(parts),
                base_name=self._document_stem(tab.engine.name),
            )
            os.makedirs(out_dir, exist_ok=True)
            for fname, data in chunks:
                write_bytes_atomic(os.path.join(out_dir, fname), data)
        except Exception as err:
            QMessageBox.warning(self, "Split Into N Parts", f"Could not split PDF:\n{err}")
            return
        self.status_bar.showMessage(f"Split into {len(chunks)} part(s) in {out_dir}")

    def normalize_page_sizes_action(self) -> None:
        from app.core.document_ops import normalize_page_sizes

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Normalize Page Sizes", "Please open a PDF document first.")
            return
        preset, ok = QInputDialog.getItem(
            self,
            "Normalize Page Sizes",
            "Target size preset (orientation-matched):",
            ["A4", "Letter", "Legal", "A3"],
            0,
            False,
        )
        if not ok or not preset:
            return
        tab.commit_any_active_editor()
        new_bytes = normalize_page_sizes(tab.engine.build_final_pdf_bytes(), preset=preset)
        self._replace_tab_document(tab, new_bytes)
        self.status_bar.showMessage(f"Normalized all pages to {preset} (orientation-matched)")

    def export_text_diff_action(self) -> None:
        from app.core.document_ops import diff_pdf_text

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Export Text Diff", "Please open a PDF document first.")
            return
        other_path, _ = QFileDialog.getOpenFileName(
            self, "Select PDF to Compare Against", "", "PDF Files (*.pdf)"
        )
        if not other_path:
            return
        try:
            with open(other_path, "rb") as f:
                other_bytes = f.read()
            res = diff_pdf_text(
                tab.engine.build_final_pdf_bytes(),
                other_bytes,
                fromfile=os.path.basename(tab.engine.name or "current.pdf"),
                tofile=os.path.basename(other_path),
            )
        except Exception as err:
            QMessageBox.warning(self, "Export Text Diff", f"Could not compare PDFs:\n{err}")
            return
        if res["identical"]:
            QMessageBox.information(self, "Text Diff", "The two PDFs have identical extracted text.")
            self.status_bar.showMessage("Text diff: documents are identical")
            return
        stem = self._document_stem(tab.engine.name)
        out_path, _ = QFileDialog.getSaveFileName(
            self, "Save Text Diff", f"{stem}.diff", "Diff Files (*.diff);;Text Files (*.txt)"
        )
        if not out_path:
            return
        try:
            write_bytes_atomic(out_path, res["diff"].encode("utf-8"))
        except OSError as err:
            QMessageBox.warning(self, "Export Text Diff", f"Could not save diff:\n{err}")
            return
        self.status_bar.showMessage(
            f"Saved text diff (+{res['added_lines']} / -{res['removed_lines']} lines) to {out_path}"
        )

    def build_contact_sheet_action(self) -> None:
        from app.core.document_ops import build_contact_sheet_pdf

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Build Contact Sheet", "Please open a PDF document first.")
            return
        grid, ok = QInputDialog.getItem(
            self, "Build Contact Sheet", "Grid layout (cols × rows):", ["2x2", "3x3", "4x4"], 1, False
        )
        if not ok or not grid:
            return
        parts = grid.lower().split("x")
        cols, rows = int(parts[0]), int(parts[1])
        stem = self._document_stem(tab.engine.name)
        out_path, _ = QFileDialog.getSaveFileName(
            self, "Save Contact Sheet PDF", f"{stem}_contact_{grid}.pdf", "PDF Files (*.pdf)"
        )
        if not out_path:
            return
        try:
            sheet_bytes = build_contact_sheet_pdf(tab.engine.build_final_pdf_bytes(), cols=cols, rows=rows)
            write_bytes_atomic(out_path, sheet_bytes)
        except Exception as err:
            QMessageBox.warning(self, "Build Contact Sheet", f"Could not build contact sheet:\n{err}")
            return
        self.status_bar.showMessage(f"Saved {grid} contact sheet to {out_path}")

    def classify_page_colors_action(self) -> None:
        from app.core.document_ops import classify_page_colors

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Classify Page Colors", "Please open a PDF document first.")
            return
        rep = classify_page_colors(tab.engine.build_final_pdf_bytes())
        msg = (
            f"Total pages: {rep['total_pages']}\n"
            f"Color pages ({len(rep['color_pages'])}): {rep['color_pages'] or 'none'}\n"
            f"Grayscale / B&W ({len(rep['grayscale_pages'])}): {rep['grayscale_pages'] or 'none'}\n"
            f"Blank pages ({len(rep['blank_pages'])}): {rep['blank_pages'] or 'none'}"
        )
        QMessageBox.information(self, "Color / B&W Page Classification", msg)
        self.status_bar.showMessage(
            f"Pages: {len(rep['color_pages'])} color, {len(rep['grayscale_pages'])} grayscale, "
            f"{len(rep['blank_pages'])} blank"
        )

    def normalize_outline_action(self) -> None:
        from app.core.document_ops import normalize_outline_hierarchy

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Normalize Bookmarks", "Please open a PDF document first.")
            return
        new_bytes, stats = normalize_outline_hierarchy(tab.engine.build_final_pdf_bytes())
        if stats["original_count"] == 0:
            self.status_bar.showMessage("No bookmarks to normalize")
            return
        self._replace_tab_document(tab, new_bytes)
        self.status_bar.showMessage(
            f"Normalized bookmarks: {stats['final_count']} kept, "
            f"{stats['level_fixes']} level fix(es), {stats['dropped_blank']} dropped"
        )

    def export_pages_jsonl_action(self) -> None:
        from app.core.document_ops import export_pages_jsonl

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Export Pages (JSONL)", "Please open a PDF document first.")
            return
        stem = self._document_stem(tab.engine.name)
        out_path, _ = QFileDialog.getSaveFileName(
            self, "Export Pages as JSONL", f"{stem}_pages.jsonl", "JSON Lines (*.jsonl);;All Files (*.*)"
        )
        if not out_path:
            return
        payload = export_pages_jsonl(tab.engine.build_final_pdf_bytes())
        try:
            write_bytes_atomic(out_path, payload.encode("utf-8"))
        except OSError as err:
            QMessageBox.warning(self, "Export Pages (JSONL)", f"Could not save JSONL:\n{err}")
            return
        self.status_bar.showMessage(f"Exported pages JSONL to {out_path}")

    def find_duplicate_pages_action(self) -> None:
        from app.core.document_ops import find_duplicate_pages

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Find Duplicate Pages", "Please open a PDF document first.")
            return
        groups = find_duplicate_pages(tab.engine.build_final_pdf_bytes())
        if not groups:
            QMessageBox.information(self, "Duplicate Pages", "No duplicate pages detected.")
            self.status_bar.showMessage("No duplicate pages found")
            return
        summary = "\n".join(f"• Pages {', '.join(str(p) for p in grp)}" for grp in groups)
        QMessageBox.information(self, "Duplicate Pages", f"Duplicate page group(s):\n{summary}")
        self.status_bar.showMessage(f"Found {len(groups)} duplicate page group(s)")

    def remove_duplicate_pages_action(self) -> None:
        from app.core.document_ops import remove_duplicate_pages

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Remove Duplicate Pages", "Please open a PDF document first.")
            return
        new_bytes, removed = remove_duplicate_pages(tab.engine.build_final_pdf_bytes())
        if removed == 0:
            self.status_bar.showMessage("No duplicate pages to remove")
            return
        self._replace_tab_document(tab, new_bytes)
        self.status_bar.showMessage(f"Removed {removed} duplicate page(s)")

    def export_summary_markdown_action(self) -> None:
        from app.core.document_ops import export_summary_markdown

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Export Summary", "Please open a PDF document first.")
            return
        stem = self._document_stem(tab.engine.name)
        out_path, _ = QFileDialog.getSaveFileName(
            self, "Export Summary Markdown", f"{stem}_summary.md", "Markdown Files (*.md)"
        )
        if not out_path:
            return
        md = export_summary_markdown(tab.engine.build_final_pdf_bytes(), name=tab.engine.name or f"{stem}.pdf")
        try:
            write_bytes_atomic(out_path, md.encode("utf-8"))
        except OSError as err:
            QMessageBox.warning(self, "Export Summary", f"Could not save summary:\n{err}")
            return
        self.status_bar.showMessage(f"Exported summary Markdown to {out_path}")

    def export_links_html_action(self) -> None:
        from app.core.document_ops import export_links_html

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Export Links (HTML)", "Please open a PDF document first.")
            return
        stem = self._document_stem(tab.engine.name)
        out_path, _ = QFileDialog.getSaveFileName(
            self, "Export Links HTML", f"{stem}_links.html", "HTML Files (*.html)"
        )
        if not out_path:
            return
        html_txt = export_links_html(tab.engine.build_final_pdf_bytes())
        try:
            write_bytes_atomic(out_path, html_txt.encode("utf-8"))
        except OSError as err:
            QMessageBox.warning(self, "Export Links (HTML)", f"Could not save HTML:\n{err}")
            return
        self.status_bar.showMessage(f"Exported links HTML to {out_path}")

    def count_pattern_matches_action(self) -> None:
        from app.core.document_ops import count_matches_per_page

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Count Pattern Matches", "Please open a PDF document first.")
            return
        pattern, ok = QInputDialog.getText(self, "Count Pattern Matches", "Search text:")
        if not ok or not pattern.strip():
            return
        rep = count_matches_per_page(tab.engine.build_final_pdf_bytes(), pattern.strip())
        if rep["total"] == 0:
            QMessageBox.information(self, "Match Count", f"No matches found for {pattern.strip()!r}.")
            self.status_bar.showMessage(f"0 matches for {pattern.strip()!r}")
            return
        detail = "\n".join(f"• Page {r['page']}: {r['count']}" for r in rep["pages"])
        QMessageBox.information(
            self,
            "Match Count",
            f"Found {rep['total']} match(es) for {pattern.strip()!r}:\n{detail}",
        )
        self.status_bar.showMessage(f"{rep['total']} match(es) across {len(rep['pages'])} page(s)")

    def split_odd_even_action(self) -> None:
        from app.core.document_ops import split_pdf_odd_even

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Split Odd / Even", "Please open a PDF document first.")
            return
        out_dir = QFileDialog.getExistingDirectory(self, "Select Output Folder for Odd / Even PDFs")
        if not out_dir:
            return
        stem = self._document_stem(tab.engine.name)
        try:
            odd_b, even_b = split_pdf_odd_even(tab.engine.build_final_pdf_bytes())
            os.makedirs(out_dir, exist_ok=True)
            write_bytes_atomic(os.path.join(out_dir, f"{stem}_odd.pdf"), odd_b)
            count = 1
            if even_b is not None:
                write_bytes_atomic(os.path.join(out_dir, f"{stem}_even.pdf"), even_b)
                count = 2
        except Exception as err:
            QMessageBox.warning(self, "Split Odd / Even", f"Could not split PDF:\n{err}")
            return
        self.status_bar.showMessage(f"Saved {count} odd/even PDF(s) to {out_dir}")

    def export_toc_csv_action(self) -> None:
        from app.core.document_ops import export_toc_csv

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Export Bookmarks (CSV)", "Please open a PDF document first.")
            return
        stem = self._document_stem(tab.engine.name)
        out_path, _ = QFileDialog.getSaveFileName(
            self, "Export Bookmarks CSV", f"{stem}_bookmarks.csv", "CSV Files (*.csv)"
        )
        if not out_path:
            return
        csv_txt = export_toc_csv(tab.engine.build_final_pdf_bytes())
        try:
            write_bytes_atomic(out_path, csv_txt.encode("utf-8"))
        except OSError as err:
            QMessageBox.warning(self, "Export Bookmarks (CSV)", f"Could not save CSV:\n{err}")
            return
        self.status_bar.showMessage(f"Exported bookmarks CSV to {out_path}")

    def audit_page_sizes_action(self) -> None:
        from app.core.document_ops import audit_page_sizes_bytes

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Audit Page Sizes", "Please open a PDF document first.")
            return
        rep = audit_page_sizes_bytes(tab.engine.build_final_pdf_bytes())
        top = sorted(rep["pages"], key=lambda r: r["content_bytes"], reverse=True)[:5]
        lines = "\n".join(
            f"• Page {r['page']}: {r['content_bytes']} B stream, {r['image_count']} image(s)"
            for r in top
        )
        QMessageBox.information(
            self,
            "Page Content Sizes",
            f"Total pages: {rep['page_count']}\n"
            f"Total stream bytes: {rep['total_content_bytes']} B\n"
            f"Heaviest page: {rep['heaviest_page']}\n\nTop pages:\n{lines}",
        )
        self.status_bar.showMessage(f"Heaviest page: {rep['heaviest_page']} ({rep['total_content_bytes']} B total)")

    def crop_pages_by_percent_action(self) -> None:
        from app.core.document_ops import crop_pages_by_percent

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Crop Pages by Percent", "Please open a PDF document first.")
            return
        pct, ok = QInputDialog.getDouble(
            self, "Crop Pages by Percent", "Uniform margin crop (% per side, 0–40):", 5.0, 0.0, 40.0, 1
        )
        if not ok or pct <= 0.0:
            return
        tab.commit_any_active_editor()
        new_bytes = crop_pages_by_percent(
            tab.engine.build_final_pdf_bytes(),
            left_pct=pct,
            top_pct=pct,
            right_pct=pct,
            bottom_pct=pct,
        )
        self._replace_tab_document(tab, new_bytes)
        self.status_bar.showMessage(f"Cropped all pages by {pct:.1f}% per side")

    def audit_page_labels_action(self) -> None:
        from app.core.document_ops import audit_page_labels

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Audit Page Labels", "Please open a PDF document first.")
            return
        rep = audit_page_labels(tab.engine.build_final_pdf_bytes())
        if rep["healthy"]:
            msg = f"All {rep['page_count']} page label(s) are unique ({rep['rule_count']} rule(s))."
        else:
            dup_lines = "\n".join(f"• {lbl!r}: pages {pgs}" for lbl, pgs in rep["duplicates"].items())
            msg = f"Found {len(rep['duplicates'])} duplicate label(s):\n{dup_lines}"
        QMessageBox.information(self, "Page Labels Audit", msg)
        self.status_bar.showMessage(
            "Page labels audit: OK" if rep["healthy"] else f"Page labels audit: {len(rep['duplicates'])} duplicate(s)"
        )

    def new_template_pdf_action(self) -> None:
        from app.core.document_ops import create_template_pdf

        kind, ok = QInputDialog.getItem(
            self, "New Template PDF", "Template style:", ["blank", "lined", "grid"], 1, False
        )
        if not ok or not kind:
            return
        pages, ok_p = QInputDialog.getInt(self, "New Template PDF", "Number of pages:", 1, 1, 100)
        if not ok_p:
            return
        raw = create_template_pdf(kind=kind, pages=int(pages), preset="A4")
        self.open_pdf_bytes(raw, f"{kind}_template.pdf")
        self.status_bar.showMessage(f"Created {pages}-page {kind} template PDF")

    def search_snippets_action(self) -> None:
        from app.core.document_ops import search_text_snippets

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Search Snippets", "Please open a PDF document first.")
            return
        pattern, ok = QInputDialog.getText(self, "Search Snippets", "Search text:")
        if not ok or not pattern.strip():
            return
        hits = search_text_snippets(tab.engine.build_final_pdf_bytes(), pattern.strip(), max_hits=20)
        if not hits:
            QMessageBox.information(self, "Search Snippets", f"No matches found for {pattern.strip()!r}.")
            self.status_bar.showMessage(f"0 snippets for {pattern.strip()!r}")
            return
        lines = "\n".join(f"• p.{h['page']}: {h['context']}" for h in hits[:10])
        QMessageBox.information(self, "Search Snippets", f"Found {len(hits)} snippet(s):\n{lines}")
        self.status_bar.showMessage(f"Found {len(hits)} snippet(s) for {pattern.strip()!r}")

    def export_pages_images_zip_action(self) -> None:
        from app.core.document_ops import export_pages_as_images_zip

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Export Pages (ZIP)", "Please open a PDF document first.")
            return
        stem = self._document_stem(tab.engine.name)
        out_path, _ = QFileDialog.getSaveFileName(
            self, "Export Pages as Images ZIP", f"{stem}_pages.zip", "ZIP Archives (*.zip)"
        )
        if not out_path:
            return
        try:
            zbytes, cnt = export_pages_as_images_zip(tab.engine.build_final_pdf_bytes(), base_name=stem)
            write_bytes_atomic(out_path, zbytes)
        except Exception as err:
            QMessageBox.warning(self, "Export Pages (ZIP)", f"Could not export ZIP:\n{err}")
            return
        self.status_bar.showMessage(f"Exported {cnt} page image(s) to {out_path}")

    def reorder_pages_action(self) -> None:
        from app.core.document_ops import reorder_pages_by_list

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Reorder Pages", "Please open a PDF document first.")
            return
        seq, ok = QInputDialog.getText(
            self, "Reorder Pages", "Enter 1-based page sequence/ranges (e.g. '3, 1, 2'):"
        )
        if not ok or not seq.strip():
            return
        tab.commit_any_active_editor()
        try:
            new_bytes = reorder_pages_by_list(tab.engine.build_final_pdf_bytes(), seq.strip())
        except ValueError as err:
            QMessageBox.warning(self, "Reorder Pages", str(err))
            return
        self._replace_tab_document(tab, new_bytes)
        self.status_bar.showMessage(f"Reordered pages ({seq.strip()})")

    def export_metadata_markdown_action(self) -> None:
        from app.core.document_ops import export_metadata_markdown

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Export Metadata (Markdown)", "Please open a PDF document first.")
            return
        stem = self._document_stem(tab.engine.name)
        out_path, _ = QFileDialog.getSaveFileName(
            self, "Export Metadata Markdown", f"{stem}_metadata.md", "Markdown Files (*.md)"
        )
        if not out_path:
            return
        md = export_metadata_markdown(tab.engine.build_final_pdf_bytes())
        try:
            write_bytes_atomic(out_path, md.encode("utf-8"))
        except OSError as err:
            QMessageBox.warning(self, "Export Metadata (Markdown)", f"Could not save Markdown:\n{err}")
            return
        self.status_bar.showMessage(f"Exported metadata Markdown to {out_path}")

    def lock_form_fields_action(self) -> None:
        from app.core.document_ops import lock_form_fields

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Lock Form Fields", "Please open a PDF document first.")
            return
        new_bytes, cnt = lock_form_fields(tab.engine.build_final_pdf_bytes())
        if cnt == 0:
            self.status_bar.showMessage("No unlocked form fields found")
            return
        self._replace_tab_document(tab, new_bytes)
        self.status_bar.showMessage(f"Locked {cnt} form field(s) read-only")

    def strip_javascript_action(self) -> None:
        from app.core.document_ops import strip_pdf_javascript

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Strip JavaScript", "Please open a PDF document first.")
            return
        new_bytes, cnt = strip_pdf_javascript(tab.engine.build_final_pdf_bytes())
        if cnt == 0:
            self.status_bar.showMessage("No JavaScript/OpenAction entries found")
            return
        self._replace_tab_document(tab, new_bytes)
        self.status_bar.showMessage(f"Stripped {cnt} JavaScript/action key(s)")

    def shift_outline_pages_action(self) -> None:
        from app.core.document_ops import shift_outline_pages

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Shift Bookmark Pages", "Please open a PDF document first.")
            return
        offset, ok = QInputDialog.getInt(
            self, "Shift Bookmark Pages", "Signed page offset (e.g. +2 or -1):", 1, -10000, 10000
        )
        if not ok or offset == 0:
            return
        new_bytes, shifted = shift_outline_pages(tab.engine.build_final_pdf_bytes(), int(offset))
        if shifted == 0:
            self.status_bar.showMessage("No bookmarks shifted")
            return
        self._replace_tab_document(tab, new_bytes)
        self.status_bar.showMessage(f"Shifted {shifted} bookmark(s) by {offset:+d}")

    def extract_head_tail_action(self) -> None:
        from app.core.document_ops import extract_head_tail_pages

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Extract Head / Tail", "Please open a PDF document first.")
            return
        mode, ok_m = QInputDialog.getItem(
            self, "Extract First / Last N Pages", "Extract from:", ["head", "tail"], 0, False
        )
        if not ok_m or not mode:
            return
        count, ok_c = QInputDialog.getInt(
            self, "Extract First / Last N Pages", "Number of pages:", 1, 1, max(1, tab.engine.page_count)
        )
        if not ok_c:
            return
        new_bytes = extract_head_tail_pages(tab.engine.build_final_pdf_bytes(), int(count), mode=mode)
        stem = self._document_stem(tab.engine.name)
        self.open_pdf_bytes(new_bytes, f"{stem}_{mode}_{count}.pdf")
        self.status_bar.showMessage(f"Extracted {mode} {count} page(s) to new tab")

    def export_form_schema_json_action(self) -> None:
        from app.core.document_ops import export_form_fields_json

        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Export Form Schema", "Please open a PDF document first.")
            return
        stem = self._document_stem(tab.engine.name)
        out_path, _ = QFileDialog.getSaveFileName(
            self, "Export Form Schema JSON", f"{stem}_form_schema.json", "JSON Files (*.json)"
        )
        if not out_path:
            return
        js_txt = export_form_fields_json(tab.engine.build_final_pdf_bytes())
        try:
            write_bytes_atomic(out_path, js_txt.encode("utf-8"))
        except OSError as err:
            QMessageBox.warning(self, "Export Form Schema", f"Could not save JSON:\n{err}")
            return
        self.status_bar.showMessage(f"Exported form schema JSON to {out_path}")

    def run_local_ocr(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Local OCR", "Please open a PDF document first.")
            return
        cur_bytes = tab.engine.build_final_pdf_bytes()
        scanned = detect_image_only_pages(cur_bytes)
        if not scanned:
            QMessageBox.information(self, "Local OCR", "No image-only scanned pages detected.")
            return
        if not is_tesseract_available():
            QMessageBox.information(
                self,
                "Local OCR",
                f"Detected {len(scanned)} scanned page(s), but Tesseract OCR was not found on PATH.",
            )
            return
        try:
            new_bytes, cnt = ocr_pdf_tesseract(cur_bytes, page_indices=scanned)
        except Exception as err:
            QMessageBox.critical(self, "Local OCR", f"OCR failed:\n{err}")
            return
        self._replace_tab_document(tab, new_bytes)
        self.status_bar.showMessage(f"OCR completed on {cnt} page(s)")

    def open_compare_pdfs_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Compare PDFs", "Please open a PDF document first.")
            return
        dlg = CompareDialog(tab.engine.build_final_pdf_bytes(), parent=self)
        if dlg.exec() and dlg.jump_page_idx is not None:
            self.go_to_page(dlg.jump_page_idx)

    def open_security_inspector(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Security & Permissions", "Please open a PDF document first.")
            return
        dlg = SecurityDialog(tab.engine.build_final_pdf_bytes(), self)
        if dlg.exec() and dlg.unlocked_bytes is not None:
            self._replace_tab_document(tab, dlg.unlocked_bytes)
            self.status_bar.showMessage("Unlocked PDF encryption")

    def open_sign_pkcs12_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Sign PDF", "Please open a PDF document first.")
            return
        if not is_pkcs12_signing_available():
            QMessageBox.information(
                self,
                "Sign PDF (PKCS#12)",
                "Local PKCS#12 signing requires optional package 'pyhanko'.\nInstall it locally with: pip install pyhanko",
            )
            return
        pfx_path, _ = QFileDialog.getOpenFileName(
            self, "Select PKCS#12 Certificate", "", "Certificates (*.pfx *.p12)"
        )
        if not pfx_path:
            return
        pw, ok = QInputDialog.getText(self, "Certificate Password", "Enter password:", echo=QLineEdit_Password())
        if not ok:
            return
        with open(pfx_path, "rb") as f:
            pfx_bytes = f.read()
        try:
            signed = sign_pdf_pkcs12(tab.engine.build_final_pdf_bytes(), pfx_bytes, pw)
        except Exception as err:
            QMessageBox.critical(self, "Sign PDF", f"Could not sign document:\n{err}")
            return
        self._replace_tab_document(tab, signed)
        self.status_bar.showMessage("Signed PDF with local PKCS#12 certificate")

    def open_signatures_inspector(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Digital Signatures", "Please open a PDF document first.")
            return
        dlg = SignaturesDialog(tab.engine.build_final_pdf_bytes(), self)
        if dlg.exec() and dlg.jump_page_idx is not None:
            self.go_to_page(dlg.jump_page_idx)

    def open_search_redact_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Search & Redact", "Please open a PDF document first.")
            return
        tab.commit_any_active_editor()
        dlg = SearchRedactDialog(tab.engine.build_final_pdf_bytes(), self)
        if dlg.exec() and dlg.redacted_bytes is not None:
            if dlg.redacted_hits == 0:
                self.status_bar.showMessage("No matching text found to redact")
                return
            self._replace_tab_document(tab, dlg.redacted_bytes)
            self.status_bar.showMessage(f"Permanently redacted {dlg.redacted_hits} match(es)")

    def open_sanitize_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Sanitize Document", "Please open a PDF document first.")
            return
        tab.commit_any_active_editor()
        dlg = SanitizeDialog(self)
        if dlg.exec():
            cur_bytes = tab.engine.build_final_pdf_bytes()
            clean_bytes, counts = sanitize_pdf(cur_bytes, **dlg.options())
            self._replace_tab_document(tab, clean_bytes)
            summary = ", ".join(f"{k}: {v}" for k, v in counts.items() if v) or "nothing hidden found"
            self.status_bar.showMessage(f"Sanitized document ({summary})")

    def open_attachments_dialog(self) -> None:
        tab = self.current_tab()
        if not tab:
            QMessageBox.information(self, "Attachments", "Please open a PDF document first.")
            return
        tab.commit_any_active_editor()
        cur_bytes = tab.engine.build_final_pdf_bytes()
        dlg = AttachmentsDialog(cur_bytes, self)
        if dlg.exec() and dlg.modified_bytes is not None:
            self._replace_tab_document(tab, dlg.modified_bytes)
            self.status_bar.showMessage("Updated embedded file attachments")

    def open_command_palette(self) -> CommandPaletteDialog:
        dlg = CommandPaletteDialog(self._build_command_palette_actions(), self)
        if dlg.exec() and callable(dlg.chosen_callback):
            dlg.chosen_callback()
        return dlg

    def _set_find_replace_status(self, message: str) -> None:
        dlg = getattr(self, "_find_replace_dlg", None)
        if dlg is not None and shiboken6.isValid(dlg):
            dlg.lbl_status.setText(message)

    def _on_fr_find_next(
        self, query: str, case_sensitive: bool, whole_word: bool, delta: int = 1
    ) -> None:
        tab = self.current_tab()
        if not tab or not query.strip():
            if not query.strip():
                self._set_find_replace_status("Enter text to find")
            return
        spec = (query.strip(), bool(case_sensitive), bool(whole_word))
        if tab.search_spec == spec and tab.search_hits:
            self.step_search(delta)
        elif case_sensitive or whole_word:
            tab.search_hits = tab.engine.search_text(
                query, case_sensitive=case_sensitive, whole_word=whole_word
            )
            tab.search_idx = (len(tab.search_hits) - 1 if delta < 0 else 0) if tab.search_hits else -1
            tab.search_spec = spec if spec[0] else None
            tab._apply_search_highlights()
            self._update_search_label(tab)
            if tab.search_hits:
                self._scroll_to_search_hit(tab, tab.search_hits[tab.search_idx])
        else:
            self.ribbon.search_input.blockSignals(True)
            self.ribbon.search_input.setText(query)
            self.ribbon.search_input.blockSignals(False)
            self.run_search(query)
            if delta < 0 and len(tab.search_hits) > 1:
                self.step_search(-1)
        total = len(tab.search_hits)
        cur = (tab.search_idx + 1) if total > 0 and tab.search_idx >= 0 else 0
        self._set_find_replace_status(f"Match {cur} of {total}" if total else "No matches found")

    def _on_fr_replace_next(self, query: str, repl: str, case_sensitive: bool, whole_word: bool) -> None:
        tab = self.current_tab()
        if not tab or not query.strip():
            if not query.strip():
                self._set_find_replace_status("Enter text to find")
            return
        tab.commit_any_active_editor()
        spec = (query.strip(), bool(case_sensitive), bool(whole_word))
        start_page = tab.current_page
        target_rect = None
        match_index = 0
        prev_search_idx = tab.search_idx
        if tab.search_spec == spec and 0 <= tab.search_idx < len(tab.search_hits):
            active_hit = tab.search_hits[tab.search_idx]
            start_page = active_hit.page_idx
            target_rect = active_hit.rect
            hr = pymupdf.Rect(active_hit.rect)
            blk = next(
                (b for b in tab.engine.extract_text_blocks(start_page) if pymupdf.Rect(b.rect).intersects(hr)),
                None,
            )
            if blk is not None:
                br = pymupdf.Rect(blk.rect)
                match_index = sum(
                    1
                    for h in tab.search_hits[: tab.search_idx]
                    if h.page_idx == start_page and br.intersects(pymupdf.Rect(h.rect))
                )
        changes, count = tab.engine.replace_text_in_blocks(
            query,
            repl,
            case_sensitive=case_sensitive,
            whole_word=whole_word,
            replace_all=False,
            start_page=start_page,
            target_rect=target_rect,
            match_index=match_index,
        )
        if not changes:
            self._set_find_replace_status("No editable matches found")
            return
        tab.undo_stack.append(
            _UndoEntry(
                kind="batch_in_place_edits",
                page_idx=changes[0][0].page_idx,
                payload=changes,
                previous_payload=changes,
                action="batch_in_place_edits",
            )
        )
        tab.redo_stack.clear()
        self._rebuild_tab_pages(tab)
        self._set_tab_dirty(tab, True)
        self.sidebar.refresh_annotations()
        self.sidebar.refresh_thumbnails()
        tab.search_spec = spec
        self._refresh_tab_search_after_doc_change(tab)
        replaced_op = changes[0][0]
        if tab.search_hits:
            if prev_search_idx >= 0 and target_rect is not None:
                next_idx = min(prev_search_idx, len(tab.search_hits) - 1)
            else:
                next_idx = next(
                    (i for i, h in enumerate(tab.search_hits) if h.page_idx >= replaced_op.page_idx),
                    0,
                )
            tab.search_idx = next_idx
            tab._apply_search_highlights()
            self._update_search_label(tab)
            self._scroll_to_search_hit(tab, tab.search_hits[next_idx])
        else:
            tab.scroll_to_rect(replaced_op.page_idx, replaced_op.target_rect)
            self.ribbon.update_page_info(replaced_op.page_idx, tab.engine.page_count)
            self.sidebar.set_current_page(replaced_op.page_idx)
        rem = tab.engine.count_block_matches(query, case_sensitive=case_sensitive, whole_word=whole_word)
        self._set_find_replace_status(f"Replaced {count} occurrence ({rem} remaining)")
        self.status_bar.showMessage(f"Replaced {count} occurrence on Page {replaced_op.page_idx + 1}")

    def _on_fr_replace_all(self, query: str, repl: str, case_sensitive: bool, whole_word: bool) -> None:
        tab = self.current_tab()
        if not tab or not query.strip():
            if not query.strip():
                self._set_find_replace_status("Enter text to find")
            return
        tab.commit_any_active_editor()
        changes, count = tab.engine.replace_text_in_blocks(
            query,
            repl,
            case_sensitive=case_sensitive,
            whole_word=whole_word,
            replace_all=True,
            start_page=0,
        )
        if not changes:
            self._set_find_replace_status("No editable matches found")
            return
        tab.undo_stack.append(
            _UndoEntry(
                kind="batch_in_place_edits",
                page_idx=changes[0][0].page_idx,
                payload=changes,
                previous_payload=changes,
                action="batch_in_place_edits",
            )
        )
        tab.redo_stack.clear()
        self._rebuild_tab_pages(tab)
        self._set_tab_dirty(tab, True)
        self.sidebar.refresh_annotations()
        self.sidebar.refresh_thumbnails()
        self._refresh_tab_search_after_doc_change(tab)
        self._set_find_replace_status(f"Replaced {count} occurrence(s) across {len(changes)} text block(s)")
        self.status_bar.showMessage(f"Replaced {count} occurrence(s) in {len(changes)} block(s)")

    def print_current_pdf(self) -> None:
        tab = self.current_tab()
        if not tab:
            return
        tab.commit_any_active_editor()
        final_bytes = tab.engine.build_final_pdf_bytes()
        dlg = PdfPrintDialog(
            final_bytes,
            current_page_zero=tab.current_page,
            doc_name=tab.engine.name,
            parent=self,
        )
        try:
            if not dlg.exec():
                return
            dlg.render_to_printer(dlg.printer)
            out_file = dlg.printer.outputFileName()
            if out_file:
                self.status_bar.showMessage(f"Printed to PDF: {out_file}")
            else:
                self.status_bar.showMessage(f"Sent print job to {dlg.printer.printerName() or 'printer'}")
        except Exception as err:
            QMessageBox.critical(self, "Print Document", f"Could not complete print job:\n{err}")
        finally:
            dlg.close_doc()

    def jump_page_delta(self, delta: int) -> None:
        tab = self.current_tab()
        if tab:
            self.go_to_page(max(0, min(tab.engine.page_count - 1, tab.current_page + delta)))

    def go_to_page(self, page_idx: int) -> None:
        tab = self.current_tab()
        if not tab or tab.engine.page_count == 0:
            return
        target = max(0, min(tab.engine.page_count - 1, page_idx))
        tab.scroll_to_page(target)
        self.ribbon.update_page_info(target, tab.engine.page_count, self._page_label_for(tab.engine, target))
        self.sidebar.set_current_page(target)

    def set_zoom_mode(self, label: str) -> None:
        tab = self.current_tab()
        if not tab:
            return
        anchor = tab.capture_scroll_anchor()
        if label in ("Fit Width", "Fit Page"):
            tab.zoom_mode = label
            display_label = label
            self.default_zoom_mode = label
            QSettings("Personal", "Personal PDF Suite").setValue("zoomMode", label)
        elif label.endswith("%"):
            try:
                pct = int(label[:-1].strip())
            except ValueError:
                return
            tab.zoom_mode = "custom"
            tab.zoom = max(0.25, min(4.0, pct / 100.0))
            display_label = f"{int(round(tab.zoom * 100))}%"
            if display_label == "100%":
                self.default_zoom_mode = "100%"
                QSettings("Personal", "Personal PDF Suite").setValue("zoomMode", "100%")
        else:
            return
        tab.refresh_all_pages(defer_render=True)
        tab.restore_scroll_anchor(anchor)
        tab.refresh_visible_pages(buffer_px=0)
        self.ribbon.set_zoom_label(display_label)
        self._position_floating_bar()

    def step_zoom(self, factor: float, anchor_pos: QPointF | None = None) -> None:
        tab = self.current_tab()
        if not tab or not math.isfinite(factor) or factor <= 0:
            return
        anchor = tab.capture_scroll_anchor(anchor_pos)
        tab.zoom_mode = "custom"
        tab.zoom = max(0.25, min(4.0, tab.zoom * factor))
        tab.refresh_all_pages(defer_render=True)
        tab.restore_scroll_anchor(anchor)
        tab.refresh_visible_pages(buffer_px=0)
        self.ribbon.set_zoom_label(f"{int(round(tab.zoom * 100))}%")
        self._position_floating_bar()

    def _shortcut_rotate_view(self, delta: int) -> None:
        if self._focused_text_input() is not None:
            return
        self._rotate_view(delta)

    def _rotate_view(self, delta: int) -> None:
        tab = self.current_tab()
        if not tab:
            return
        tab.commit_any_active_editor()
        tab.rotation = (tab.rotation + delta) % 360
        tab.refresh_all_pages()
        self.sidebar.set_rotation(tab.rotation)

    def _on_layer_toggled(self, layer_number: int, visible: bool) -> None:
        tab = self.current_tab()
        if tab is None:
            return
        if tab.engine.set_layer_visible(layer_number, visible):
            tab.refresh_all_pages()
            self.sidebar.refresh_thumbnails(force=True)
            self.status_bar.showMessage(f"Layer {'shown' if visible else 'hidden'}")

    def toggle_two_up_mode(self) -> None:
        self.two_up_view = not self.two_up_view
        settings = QSettings("Personal", "Personal PDF Suite")
        settings.setValue("twoUpView", self.two_up_view)
        for i in range(self.tabs.count()):
            t = self.tabs.tabData(i)
            if isinstance(t, DocumentTab):
                t.two_up = self.two_up_view
                t.relayout_pages()
                t.refresh_all_pages()
        self.status_bar.showMessage("Two-up spread view enabled" if self.two_up_view else "Single-column view enabled")

    def toggle_cover_page_mode(self) -> None:
        self.two_up_cover_page = not self.two_up_cover_page
        settings = QSettings("Personal", "Personal PDF Suite")
        settings.setValue("twoUpCoverPage", self.two_up_cover_page)
        for i in range(self.tabs.count()):
            t = self.tabs.tabData(i)
            if isinstance(t, DocumentTab):
                t.cover_page = self.two_up_cover_page
                t.relayout_pages()
                t.refresh_all_pages()
        self.status_bar.showMessage("Cover page offset enabled" if self.two_up_cover_page else "Cover page offset disabled")

    def toggle_invert_pages(self) -> None:
        self.invert_pages = not self.invert_pages
        settings = QSettings("Personal", "Personal PDF Suite")
        settings.setValue("invertPages", self.invert_pages)
        for i in range(self.tabs.count()):
            t = self.tabs.tabData(i)
            if isinstance(t, DocumentTab):
                t.invert_pages = self.invert_pages
                for pw in t.page_widgets:
                    pw.invert_pages = self.invert_pages
                t.refresh_all_pages()
        self.status_bar.showMessage("Inverted dark-page reading enabled" if self.invert_pages else "Normal page colors restored")

    def rotate_clockwise(self) -> None:
        self._rotate_view(90)

    def _scroll_to_search_hit(self, tab: DocumentTab, hit: SearchHit) -> None:
        tab.scroll_to_rect(hit.page_idx, hit.rect)
        self.ribbon.update_page_info(hit.page_idx, tab.engine.page_count)
        self.sidebar.set_current_page(hit.page_idx)

    def run_search(self, query: str) -> None:
        tab = self.current_tab()
        if not tab:
            return
        clean_q = (query or "").strip()
        tab.search_spec = (clean_q, False, False) if clean_q else None
        tab.search_hits = tab.engine.search_text(query)
        tab.search_idx = 0 if tab.search_hits else -1
        tab._apply_search_highlights()
        self._update_search_label(tab)
        if tab.search_hits:
            self._scroll_to_search_hit(tab, tab.search_hits[0])

    def step_search(self, delta: int) -> None:
        tab = self.current_tab()
        if not tab or not tab.search_hits:
            return
        tab.search_idx = (tab.search_idx + delta) % len(tab.search_hits)
        tab._apply_search_highlights()
        self._update_search_label(tab)
        self._scroll_to_search_hit(tab, tab.search_hits[tab.search_idx])

    def _clear_search(self) -> None:
        tab = self.current_tab()
        if not tab:
            return
        tab.search_hits = []
        tab.search_idx = -1
        tab.search_spec = None
        tab._apply_search_highlights()
        self._update_search_label(tab)

    def _update_search_label(self, tab: DocumentTab) -> None:
        total = len(tab.search_hits)
        cur = (tab.search_idx + 1) if total > 0 and tab.search_idx >= 0 else 0
        self.ribbon.lbl_search_count.setText(f"{cur}/{total}")
        query = tab.search_spec[0] if tab.search_spec else ""
        if not query:
            self.ribbon.lbl_search_count.setToolTip("")
        elif total == 0:
            self.ribbon.lbl_search_count.setToolTip(f'No matches for "{query}"')
        else:
            self.ribbon.lbl_search_count.setToolTip(f'Match {cur} of {total} for "{query}"')

    def closeEvent(self, event: QCloseEvent) -> None:
        if event.spontaneous() or self._prompt_on_close:
            for i in range(self.doc_stack.count()):
                w = self.doc_stack.widget(i)
                if isinstance(w, DocumentTab) and not self._confirm_save_tab(w):
                    event.ignore()
                    return
        super().closeEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key_Delete, Qt.Key_Backspace) and self._focused_text_input() is None:
            _pw, item, _kind = self._selected_item_context()
            if item is not None and not getattr(item, "locked", False):
                self._on_selection_delete()
                event.accept()
                return
        elif event.key() == Qt.Key_Escape and self._focused_text_input() is None:
            _pw, item, _kind = self._selected_item_context()
            if item is not None:
                self._clear_selected_items()
                event.accept()
                return
            if self.tool_state.get("tool") == "add_text":
                self._set_active_tool("edit_text")
                event.accept()
                return
            if self.tool_state.get("tool") == "pan":
                self._on_tool_action("tool:pan_off", {})
                event.accept()
                return
        super().keyPressEvent(event)

    def _flush_deferred_fit_render(self) -> None:
        tab = self.current_tab()
        if tab and tab.page_widgets:
            tab.refresh_visible_pages(buffer_px=200)
            self._position_floating_bar()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        tab = self.current_tab()
        if tab and tab.zoom_mode in ("Fit Width", "Fit Page"):
            tab.refresh_all_pages(defer_render=True)
            self._resize_fit_timer.start()
        self._position_floating_bar()

    _IMAGE_DROP_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".webp")

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            has_doc = self.current_tab() is not None
            for url in event.mimeData().urls():
                low = url.toLocalFile().lower()
                if low.endswith(".pdf") or (has_doc and low.endswith(self._IMAGE_DROP_EXTS)):
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            low = path.lower()
            if low.endswith(".pdf"):
                self.open_pdf_path(path)
            elif low.endswith(self._IMAGE_DROP_EXTS):
                tab = self.current_tab()
                if tab is None:
                    continue
                try:
                    with open(path, "rb") as f:
                        raw = f.read()
                except OSError:
                    continue
                self._place_image_overlay(tab, raw, max_w=220.0, max_h=220.0)


def QLineEdit_Password():
    from PySide6.QtWidgets import QLineEdit
    return QLineEdit.Password
