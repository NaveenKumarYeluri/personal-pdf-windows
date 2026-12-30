"""Collapsible left sidebar: Thumbnails, Bookmarks/Outline, and Annotations list."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.core.pdf_engine import PDFDocumentEngine


class SidebarPanel(QFrame):
    """Left panel housing Thumbnails, Bookmarks/Outline, and Annotations."""

    pageSelected = Signal(int)
    bookmarkAdded = Signal(str, int)
    bookmarkRemoved = Signal(str, int)
    bookmarkRenamed = Signal(str, str, int)
    pageActionRequested = Signal(str, int)
    annotationJumpRequested = Signal(int, object)
    annotationDeleteRequested = Signal(int, str, object)
    layerToggled = Signal(int, bool)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Sidebar")
        self.setFixedWidth(235)
        self._engine: PDFDocumentEngine | None = None
        self._current_page = 0
        self._rotation = 0
        self._last_bookmarks_before: list[tuple[str, int]] | None = None
        self._thumbs_dirty = False
        self._rendered_thumbs: set[int] = set()
        self._placeholder_icon = self._make_placeholder_icon()
        self._thumb_timer = QTimer(self)
        self._thumb_timer.setInterval(10)
        self._thumb_timer.timeout.connect(self._render_next_thumb_batch)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        self.tabs = QTabWidget()
        self.tabs.currentChanged.connect(self._on_sidebar_tab_changed)
        layout.addWidget(self.tabs)

        # 1. Thumbnails
        self.thumb_list = QListWidget()
        self.thumb_list.setIconSize(QSize(136, 180))
        self.thumb_list.setSpacing(4)
        self.thumb_list.itemClicked.connect(self._on_thumb_clicked)
        self.thumb_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.thumb_list.customContextMenuRequested.connect(self._on_thumb_context_menu)
        self.thumb_list.verticalScrollBar().valueChanged.connect(self._render_visible_thumbnails)
        QShortcut(
            QKeySequence(Qt.Key_Delete),
            self.thumb_list,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self._delete_selected_thumbnail,
        )
        QShortcut(
            QKeySequence(Qt.Key_Backspace),
            self.thumb_list,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self._delete_selected_thumbnail,
        )
        self.tabs.addTab(self.thumb_list, "Pages")

        # 2. Bookmarks / Outline
        outline_wrap = QWidget()
        ov = QVBoxLayout(outline_wrap)
        ov.setContentsMargins(2, 2, 2, 2)
        oh = QHBoxLayout()
        self.btn_add_bookmark = QPushButton("+ Add Bookmark")
        self.btn_add_bookmark.clicked.connect(self._on_add_bookmark)
        oh.addWidget(self.btn_add_bookmark)
        ov.addLayout(oh)
        self.outline_filter = QLineEdit()
        self.outline_filter.setPlaceholderText("Filter outline...")
        self.outline_filter.setClearButtonEnabled(True)
        self.outline_filter.textChanged.connect(
            lambda txt: self._filter_list_widget(self.outline_list, txt, self.outline_filter)
        )
        ov.addWidget(self.outline_filter)
        self.outline_list = QListWidget()
        self.outline_list.itemClicked.connect(self._on_outline_clicked)
        self.outline_list.itemDoubleClicked.connect(self._on_outline_double_clicked)
        self.outline_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.outline_list.customContextMenuRequested.connect(self._on_outline_context_menu)
        QShortcut(
            QKeySequence(Qt.Key_Delete),
            self.outline_list,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self._delete_selected_bookmark,
        )
        QShortcut(
            QKeySequence(Qt.Key_Backspace),
            self.outline_list,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self._delete_selected_bookmark,
        )
        QShortcut(
            QKeySequence(Qt.Key_F2),
            self.outline_list,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self._rename_selected_bookmark,
        )
        ov.addWidget(self.outline_list)
        self.tabs.addTab(outline_wrap, "Outline")

        # 3. Annotations summary
        annot_wrap = QWidget()
        av = QVBoxLayout(annot_wrap)
        av.setContentsMargins(2, 2, 2, 2)
        self.btn_refresh_annots = QPushButton("⟳ Refresh List")
        self.btn_refresh_annots.clicked.connect(self.refresh_annotations)
        av.addWidget(self.btn_refresh_annots)
        self.annot_filter = QLineEdit()
        self.annot_filter.setPlaceholderText("Filter notes...")
        self.annot_filter.setClearButtonEnabled(True)
        self.annot_filter.textChanged.connect(self._apply_annot_filters)
        av.addWidget(self.annot_filter)
        self.annot_type_filter = QComboBox()
        self.annot_type_filter.addItems(
            ["All", "Notes", "Text Edits", "Stamps", "Shapes", "Markups", "Accepted", "Rejected", "Cancelled", "Completed"]
        )
        self.annot_type_filter.currentTextChanged.connect(self._apply_annot_filters)
        av.addWidget(self.annot_type_filter)
        self.annot_list = QListWidget()
        self.annot_list.itemClicked.connect(self._on_annot_clicked)
        self.annot_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.annot_list.customContextMenuRequested.connect(self._on_annot_context_menu)
        QShortcut(
            QKeySequence(Qt.Key_Delete),
            self.annot_list,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self._delete_selected_annotation,
        )
        QShortcut(
            QKeySequence(Qt.Key_Backspace),
            self.annot_list,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self._delete_selected_annotation,
        )
        av.addWidget(self.annot_list)
        self.tabs.addTab(annot_wrap, "Notes")

        # 4. Optional Content Layers (OCG)
        layers_wrap = QWidget()
        lv = QVBoxLayout(layers_wrap)
        lv.setContentsMargins(2, 2, 2, 2)
        self.layers_list = QListWidget()
        self.layers_list.itemChanged.connect(self._on_layer_item_changed)
        lv.addWidget(self.layers_list)
        self.tabs.addTab(layers_wrap, "Layers")
        self._syncing_layers = False
        self._sync_action_buttons()

    @staticmethod
    def _make_placeholder_icon() -> QIcon:
        pm = QPixmap(110, 146)
        pm.fill(QColor("#ffffff"))
        p = QPainter(pm)
        p.setPen(QPen(QColor("#cbd5e1"), 1))
        p.drawRect(0, 0, pm.width() - 1, pm.height() - 1)
        p.end()
        return QIcon(pm)

    def _sync_action_buttons(self) -> None:
        has_doc = self._engine is not None and not self._engine.needs_password
        self.btn_add_bookmark.setEnabled(has_doc)
        self.btn_refresh_annots.setEnabled(has_doc)
        self.outline_filter.setEnabled(has_doc)
        self.annot_filter.setEnabled(has_doc)
        self.annot_type_filter.setEnabled(has_doc)

    @staticmethod
    def _filter_list_widget(
        lw: QListWidget, query: str, filter_edit: QLineEdit | None = None
    ) -> tuple[int, int]:
        needle = query.strip().lower() if isinstance(query, str) else ""
        shown = 0
        total = 0
        for i in range(lw.count()):
            item = lw.item(i)
            if item.flags() == Qt.NoItemFlags:
                item.setHidden(bool(needle))
                continue
            total += 1
            hidden = bool(needle) and needle not in item.text().lower()
            item.setHidden(hidden)
            if not hidden:
                shown += 1
        if filter_edit is not None:
            filter_edit.setToolTip(f"Showing {shown} of {total} item(s)" if needle else "")
        return shown, total

    def set_engine(
        self, engine: PDFDocumentEngine | None, current_page: int = 0, rotation: int = 0
    ) -> None:
        self._engine = engine
        self._current_page = current_page
        self._rotation = rotation % 360
        self._sync_action_buttons()
        self.refresh_all()

    def set_rotation(self, rotation: int) -> None:
        rot = rotation % 360
        if rot == self._rotation:
            return
        self._rotation = rot
        self.refresh_thumbnails()

    def refresh_thumbnail(self, page_idx: int) -> None:
        if self._engine is None or self._engine.needs_password:
            return
        if self._thumbs_dirty or not self.isVisible() or self.tabs.currentIndex() != 0:
            self._thumbs_dirty = True
            return
        if 0 <= page_idx < self.thumb_list.count():
            self._rendered_thumbs.discard(page_idx)
            self._render_thumb_for_page(page_idx)

    def set_current_page(self, page_idx: int) -> None:
        self._current_page = page_idx
        if 0 <= page_idx < self.thumb_list.count():
            self.thumb_list.setCurrentRow(page_idx)
            if self.isVisible() and self.tabs.currentIndex() == 0:
                self.thumb_list.scrollToItem(self.thumb_list.item(page_idx))
                self._render_visible_thumbnails()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._thumbs_dirty and self.tabs.currentIndex() == 0:
            self.refresh_thumbnails(force=True)
        elif self.tabs.currentIndex() == 0 and self._engine is not None:
            self._render_visible_thumbnails()

    def _on_sidebar_tab_changed(self, idx: int) -> None:
        if idx == 0 and self.isVisible():
            if self._thumbs_dirty:
                self.refresh_thumbnails(force=True)
            else:
                self._render_visible_thumbnails()

    def refresh_all(self) -> None:
        self.refresh_thumbnails()
        self.refresh_outline()
        self.refresh_annotations()
        self.refresh_layers()

    def refresh_layers(self) -> None:
        self._syncing_layers = True
        try:
            self.layers_list.clear()
            if self._engine is None or self._engine.needs_password:
                self.tabs.setTabText(3, "Layers")
                return
            layers = self._engine.get_layers()
            for info in layers:
                num = int(info.get("number", -1))
                if num < 0:
                    continue
                name = str(info.get("text") or f"Layer {num}")
                depth = max(0, int(info.get("depth", 0)))
                indent = "  " * depth
                item = QListWidgetItem(f"{indent}{name}")
                item.setData(Qt.UserRole, num)
                flags = Qt.ItemIsSelectable | Qt.ItemIsUserCheckable
                if not info.get("locked"):
                    flags |= Qt.ItemIsEnabled
                item.setFlags(flags)
                item.setCheckState(Qt.Checked if info.get("on") else Qt.Unchecked)
                item.setToolTip(f"{name}{' (locked)' if info.get('locked') else ''}")
                self.layers_list.addItem(item)
            count = self.layers_list.count()
            self.tabs.setTabText(3, f"Layers ({count})" if count else "Layers")
            if count == 0:
                empty = QListWidgetItem("No layers in document")
                empty.setFlags(Qt.NoItemFlags)
                self.layers_list.addItem(empty)
        finally:
            self._syncing_layers = False

    def _on_layer_item_changed(self, item: QListWidgetItem) -> None:
        if self._syncing_layers or item.flags() == Qt.NoItemFlags:
            return
        num = item.data(Qt.UserRole)
        if isinstance(num, int) and num >= 0:
            self.layerToggled.emit(num, item.checkState() == Qt.Checked)

    def refresh_thumbnails(self, force: bool = False) -> None:
        self._thumb_timer.stop()
        if self._engine is None or self._engine.needs_password:
            self.thumb_list.clear()
            self._rendered_thumbs.clear()
            self._thumbs_dirty = False
            self.tabs.setTabText(0, "Pages")
            return
        total_pages = self._engine.page_count
        self.tabs.setTabText(0, f"Pages ({total_pages})" if total_pages else "Pages")
        if not force and (not self.isVisible() or self.tabs.currentIndex() != 0):
            self._thumbs_dirty = True
            return
        self._thumbs_dirty = False
        self._rendered_thumbs.clear()
        self.thumb_list.clear()
        labels = self._engine.get_page_labels()
        for pno in range(self._engine.page_count):
            lbl = labels[pno] if pno < len(labels) else ""
            has_custom_lbl = bool(lbl and lbl != str(pno + 1))
            text = f"{lbl} ({pno + 1})" if has_custom_lbl else f"Page {pno + 1}"
            item = QListWidgetItem(self._placeholder_icon, text)
            item.setData(Qt.UserRole, pno)
            item.setTextAlignment(Qt.AlignHCenter)
            pw, ph = self._engine.get_page_size(pno)
            prefix = f"Page {lbl} (#{pno + 1})" if has_custom_lbl else f"Page {pno + 1}"
            item.setToolTip(f"{prefix} — {int(round(pw))} × {int(round(ph))} pt")
            self.thumb_list.addItem(item)
        self.set_current_page(self._current_page)
        self._render_visible_thumbnails()
        if len(self._rendered_thumbs) < self._engine.page_count:
            self._thumb_timer.start()

    def _render_thumb_for_page(self, pno: int) -> None:
        if self._engine is None or pno in self._rendered_thumbs:
            return
        if not (0 <= pno < self.thumb_list.count()):
            return
        samples, w, h, stride = self._engine.render_thumbnail_rgb(
            pno, max_width=132, rotation=self._rotation
        )
        qimg = QImage(samples, w, h, stride, QImage.Format_RGB888).copy()
        self.thumb_list.item(pno).setIcon(QIcon(QPixmap.fromImage(qimg)))
        self._rendered_thumbs.add(pno)

    def _render_visible_thumbnails(self) -> None:
        if self._engine is None or not self.isVisible() or self.tabs.currentIndex() != 0:
            return
        count = self.thumb_list.count()
        if count == 0:
            return
        vp = self.thumb_list.viewport().rect()
        top_item = self.thumb_list.itemAt(vp.topLeft() + QPoint(4, 4))
        bot_item = self.thumb_list.itemAt(vp.bottomLeft() + QPoint(4, -4))
        start = self.thumb_list.row(top_item) if top_item else max(0, self._current_page - 2)
        end = (self.thumb_list.row(bot_item) + 2) if bot_item else min(count - 1, start + 6)
        start = max(0, start - 1)
        end = min(count - 1, end)
        for pno in range(start, end + 1):
            self._render_thumb_for_page(pno)

    def _render_next_thumb_batch(self) -> None:
        if self._engine is None or self._engine.needs_password or self._thumbs_dirty:
            self._thumb_timer.stop()
            return
        if not self.isVisible() or self.tabs.currentIndex() != 0:
            return
        rendered = 0
        for pno in range(self.thumb_list.count()):
            if pno not in self._rendered_thumbs:
                self._render_thumb_for_page(pno)
                rendered += 1
                if rendered >= 4:
                    break
        if len(self._rendered_thumbs) >= self.thumb_list.count():
            self._thumb_timer.stop()

    def refresh_outline(self) -> None:
        self.outline_list.clear()
        if self._engine is None or self._engine.needs_password:
            self.tabs.setTabText(1, "Outline")
            return
        for idx, (title, pno) in enumerate(self._engine.custom_bookmarks):
            item = QListWidgetItem(f"🔖 {title} (p.{pno + 1})")
            item.setData(Qt.UserRole, pno)
            item.setData(Qt.UserRole + 1, idx)
            item.setToolTip(f"{title} — Page {pno + 1} (Bookmark)")
            self.outline_list.addItem(item)
        for lvl, title, pno in self._engine.get_toc():
            indent = "  " * max(0, lvl - 1)
            item = QListWidgetItem(f"{indent}{title} (p.{pno + 1})")
            item.setData(Qt.UserRole, pno)
            item.setToolTip(f"{title} — Page {pno + 1}")
            self.outline_list.addItem(item)
        count = self.outline_list.count()
        self.tabs.setTabText(1, f"Outline ({count})" if count else "Outline")
        if count == 0:
            empty = QListWidgetItem("No bookmarks or outline")
            empty.setFlags(Qt.NoItemFlags)
            self.outline_list.addItem(empty)
        self._filter_list_widget(self.outline_list, self.outline_filter.text(), self.outline_filter)

    @staticmethod
    def _rect_for_payload(kind: str, item: object) -> tuple[float, float, float, float] | None:
        if kind == "in_place_edit":
            return getattr(item, "target_rect", None) or getattr(item, "orig_rect", None)
        if kind == "note":
            return (item.x - 16.0, item.y - 16.0, item.x + 16.0, item.y + 16.0)
        if kind == "ink" and getattr(item, "points", None):
            xs = [p[0] for p in item.points]
            ys = [p[1] for p in item.points]
            return (min(xs), min(ys), max(xs), max(ys))
        if kind == "markup" and getattr(item, "rects", None):
            return (
                min(r[0] for r in item.rects),
                min(r[1] for r in item.rects),
                max(r[2] for r in item.rects),
                max(r[3] for r in item.rects),
            )
        return getattr(item, "rect", None)

    def _add_annot_item(self, label: str, pno: int, kind: str = "", payload: object = None, rect=None) -> None:
        item = QListWidgetItem(label)
        item.setData(Qt.UserRole, pno)
        item.setData(Qt.UserRole + 1, {"kind": kind, "payload": payload, "rect": rect})
        self.annot_list.addItem(item)

    def refresh_annotations(self) -> None:
        self.annot_list.clear()
        if self._engine is None or self._engine.needs_password:
            self.tabs.setTabText(2, "Notes")
            return
        for pno, ops in sorted(self._engine.in_place_edits.items()):
            for op in ops.values():
                preview = op.new_text[:32] if op.new_text.strip() else "(cleared)"
                self._add_annot_item(
                    f"✏️ Text Edit p.{pno + 1}: {preview}",
                    pno,
                    "in_place_edit",
                    op,
                    self._rect_for_payload("in_place_edit", op),
                )
        for pno, notes in sorted(self._engine.sticky_notes.items()):
            for nt in notes:
                lock_tag = "🔒 " if getattr(nt, "locked", False) else ""
                st = str(getattr(nt, "status", "None") or "None")
                st_tag = f" [{st}]" if st != "None" else ""
                replies = list(getattr(nt, "replies", None) or [])
                rep_tag = f" (+{len(replies)})" if replies else ""
                self._add_annot_item(
                    f"💬 {lock_tag}Note p.{pno + 1}{st_tag}{rep_tag}: {nt.text[:32]}",
                    pno,
                    "note",
                    nt,
                    self._rect_for_payload("note", nt),
                )
                for rep in replies:
                    r_txt = str(rep.get("text") or "")[:28]
                    r_au = str(rep.get("author") or "Reply")
                    self._add_annot_item(
                        f"   ↳ {r_au}: {r_txt}",
                        pno,
                        "note_reply",
                        nt,
                        self._rect_for_payload("note", nt),
                    )
        for pno, stps in sorted(self._engine.stamps.items()):
            for stp in stps:
                if stp.kind == "watermark":
                    lbl = f"Watermark: {stp.text}"
                    prefix = "💧"
                elif stp.kind == "stamp":
                    lbl = stp.text
                    prefix = "📌"
                else:
                    lbl = "Signature/Image"
                    prefix = "📌"
                self._add_annot_item(f"{prefix} {lbl} (p.{pno + 1})", pno, "stamp", stp, stp.rect)
        for pno, tbs in sorted(self._engine.text_boxes.items()):
            for tb in tbs:
                self._add_annot_item(
                    f"📝 Text Box p.{pno + 1}: {tb.plain_text[:28]}",
                    pno,
                    "textbox",
                    tb,
                    tb.rect,
                )
        for pno, strokes in sorted(self._engine.ink_strokes.items()):
            if strokes:
                rect = self._rect_for_payload("ink", strokes[0])
                self._add_annot_item(
                    f"🖍️ {len(strokes)} ink/highlight stroke(s) (p.{pno + 1})",
                    pno,
                    "ink_group",
                    strokes,
                    rect,
                )
        for pno, shapes in sorted(self._engine.shapes.items()):
            for sh in shapes:
                self._add_annot_item(
                    f"📐 {sh.shape_type.title()} (p.{pno + 1})",
                    pno,
                    "shape",
                    sh,
                    self._rect_for_payload("shape", sh),
                )
        for pno, markups in sorted(self._engine.markups.items()):
            for mk in markups:
                self._add_annot_item(
                    f"🔖 {mk.markup_type.title()} markup (p.{pno + 1})",
                    pno,
                    "markup",
                    mk,
                    self._rect_for_payload("markup", mk),
                )
        for pno, wbs in sorted(self._engine.whiteouts.items()):
            for wb in wbs:
                self._add_annot_item(f"⬜ Whiteout box (p.{pno + 1})", pno, "whiteout", wb, wb.rect)
        for pno, rbs in sorted(self._engine.redactions.items()):
            for rb in rbs:
                self._add_annot_item(f"⬛ Redaction area (p.{pno + 1})", pno, "redact", rb, rb.rect)
        form_widgets_cache: dict[int, list[dict]] = {}
        for (pno, w_idx), val in sorted(self._engine.form_values.items()):
            if pno not in form_widgets_cache:
                form_widgets_cache[pno] = self._engine.get_form_widgets(pno)
            w_list = form_widgets_cache[pno]
            w_info = w_list[w_idx] if 0 <= w_idx < len(w_list) else None
            fname = str(w_info["field_name"]) if w_info and w_info.get("field_name") else f"Field #{w_idx}"
            frect = w_info.get("rect") if w_info else None
            self._add_annot_item(
                f"📝 {fname} (p.{pno + 1}): {str(val)[:28]}",
                pno,
                "form_value",
                w_idx,
                frect,
            )
        count = self.annot_list.count()
        self.tabs.setTabText(2, f"Notes ({count})" if count else "Notes")
        if count == 0:
            empty = QListWidgetItem("No edits or annotations yet")
            empty.setFlags(Qt.NoItemFlags)
            self.annot_list.addItem(empty)
        self._apply_annot_filters()

    def _on_thumb_clicked(self, item: QListWidgetItem) -> None:
        pno = item.data(Qt.UserRole)
        if isinstance(pno, int):
            self.pageSelected.emit(pno)

    def _delete_selected_thumbnail(self) -> None:
        if self._engine is None or self._engine.needs_password or self._engine.page_count <= 1:
            return
        item = self.thumb_list.currentItem()
        if item is None:
            return
        pno = item.data(Qt.UserRole)
        if isinstance(pno, int):
            self.pageActionRequested.emit("delete", pno)

    def _on_thumb_context_menu(self, pos: QPoint) -> None:
        if self._engine is None or self._engine.needs_password:
            return
        item = self.thumb_list.itemAt(pos)
        if item is None:
            return
        pno = item.data(Qt.UserRole)
        if not isinstance(pno, int):
            return
        menu = QMenu(self)
        act_rcw = menu.addAction("Rotate 90° CW")
        act_rccw = menu.addAction("Rotate 90° CCW")
        menu.addSeparator()
        act_blank = menu.addAction("Insert Blank Page After")
        act_dup = menu.addAction("Duplicate Page")
        act_del = menu.addAction("Delete Page")
        act_del.setEnabled(self._engine.page_count > 1)
        chosen = menu.exec(self.thumb_list.mapToGlobal(pos))
        mapping = {
            act_rcw: "rotate_cw",
            act_rccw: "rotate_ccw",
            act_blank: "insert_blank_after",
            act_dup: "duplicate",
            act_del: "delete",
        }
        if chosen in mapping:
            self.pageActionRequested.emit(mapping[chosen], pno)

    def _on_outline_clicked(self, item: QListWidgetItem) -> None:
        pno = item.data(Qt.UserRole)
        if isinstance(pno, int):
            self.pageSelected.emit(pno)

    def _apply_annot_filters(self, *_args) -> None:
        query = self.annot_filter.text()
        cat = self.annot_type_filter.currentText()
        needle = query.strip().lower() if isinstance(query, str) else ""
        shown = 0
        total = 0
        kind_map = {
            "Notes": {"note", "note_reply"},
            "Text Edits": {"in_place_edit"},
            "Stamps": {"stamp"},
            "Shapes": {"shape"},
            "Markups": {"markup"},
        }
        for i in range(self.annot_list.count()):
            item = self.annot_list.item(i)
            if item.flags() == Qt.NoItemFlags:
                item.setHidden(bool(needle) or cat != "All")
                continue
            total += 1
            meta = item.data(Qt.UserRole + 1) or {}
            kind = str(meta.get("kind") or "")
            payload = meta.get("payload")
            matches_text = not needle or needle in item.text().lower()
            if cat == "All":
                matches_cat = True
            elif cat in kind_map:
                matches_cat = kind in kind_map[cat]
            else:
                matches_cat = kind in ("note", "note_reply") and str(getattr(payload, "status", "None")) == cat
            hidden = not (matches_text and matches_cat)
            item.setHidden(hidden)
            if not hidden:
                shown += 1
        if needle or cat != "All":
            self.annot_filter.setToolTip(f"Showing {shown} of {total} item(s)")
        else:
            self.annot_filter.setToolTip("")

    def _on_annot_clicked(self, item: QListWidgetItem) -> None:
        pno = item.data(Qt.UserRole)
        meta = item.data(Qt.UserRole + 1) or {}
        if not isinstance(pno, bool) and isinstance(pno, int):
            rect = meta.get("rect") if isinstance(meta, dict) else None
            if rect is not None:
                self.annotationJumpRequested.emit(pno, rect)
            else:
                self.pageSelected.emit(pno)

    def _on_annot_context_menu(self, pos: QPoint) -> None:
        if self._engine is None:
            return
        item = self.annot_list.itemAt(pos)
        if item is None:
            return
        pno = item.data(Qt.UserRole)
        meta = item.data(Qt.UserRole + 1)
        if isinstance(pno, bool) or not isinstance(pno, int) or not isinstance(meta, dict) or not meta.get("kind"):
            return
        kind = meta["kind"]
        payload = meta.get("payload")
        rect = meta.get("rect")
        menu = QMenu(self)
        act_jump = menu.addAction("Go to Item")
        copy_text = ""
        if kind in ("note", "textbox", "stamp"):
            copy_text = str(getattr(payload, "text", "") or getattr(payload, "plain_text", "") or "").strip()
        act_copy = menu.addAction("Copy Text") if copy_text else None
        act_del = menu.addAction("Delete")
        act_del.setEnabled(self._can_delete_annotation(kind, payload))
        chosen = menu.exec(self.annot_list.mapToGlobal(pos))
        if chosen is act_jump:
            if rect is not None:
                self.annotationJumpRequested.emit(pno, rect)
            else:
                self.pageSelected.emit(pno)
        elif act_copy is not None and chosen is act_copy:
            QApplication.clipboard().setText(copy_text)
        elif chosen is act_del:
            self.annotationDeleteRequested.emit(pno, kind, payload)

    @staticmethod
    def _can_delete_annotation(kind: str, payload: object) -> bool:
        if not kind:
            return False
        if kind in ("stamp", "textbox", "whiteout", "redact", "note", "note_reply") and getattr(payload, "locked", False):
            return False
        return True

    def _delete_selected_annotation(self) -> None:
        if self._engine is None:
            return
        item = self.annot_list.currentItem()
        if item is None:
            return
        pno = item.data(Qt.UserRole)
        meta = item.data(Qt.UserRole + 1)
        if isinstance(pno, bool) or not isinstance(pno, int) or not isinstance(meta, dict):
            return
        kind = str(meta.get("kind") or "")
        payload = meta.get("payload")
        if self._can_delete_annotation(kind, payload):
            self.annotationDeleteRequested.emit(pno, kind, payload)

    def _on_add_bookmark(self) -> None:
        if self._engine is None:
            return
        title, ok = QInputDialog.getText(
            self, "Add Bookmark", f"Title for Page {self._current_page + 1}:", text=f"Page {self._current_page + 1}"
        )
        if ok and title.strip():
            self._last_bookmarks_before = list(self._engine.custom_bookmarks)
            self._engine.custom_bookmarks.append((title.strip(), self._current_page))
            self.refresh_outline()
            self.bookmarkAdded.emit(title.strip(), self._current_page)

    def _on_outline_context_menu(self, pos: QPoint) -> None:
        if self._engine is None:
            return
        item = self.outline_list.itemAt(pos)
        if item is None:
            return
        bm_idx = item.data(Qt.UserRole + 1)
        if isinstance(bm_idx, bool) or not isinstance(bm_idx, int) or not (0 <= bm_idx < len(self._engine.custom_bookmarks)):
            return
        menu = QMenu(self)
        act_ren = menu.addAction("Rename Bookmark...")
        act_del = menu.addAction("Delete Bookmark")
        chosen = menu.exec(self.outline_list.mapToGlobal(pos))
        if chosen is act_ren:
            self._rename_bookmark_at(bm_idx)
        elif chosen is act_del:
            self._delete_bookmark_at(bm_idx)

    def _rename_bookmark_at(self, bm_idx: int) -> bool:
        if self._engine is None or not (0 <= bm_idx < len(self._engine.custom_bookmarks)):
            return False
        old_title, pno = self._engine.custom_bookmarks[bm_idx]
        new_title, ok = QInputDialog.getText(self, "Rename Bookmark", "Bookmark title:", text=old_title)
        cleaned = new_title.strip()
        if ok and cleaned and cleaned != old_title:
            self._last_bookmarks_before = list(self._engine.custom_bookmarks)
            self._engine.custom_bookmarks[bm_idx] = (cleaned, pno)
            self.refresh_outline()
            self.bookmarkRenamed.emit(old_title, cleaned, pno)
            return True
        return False

    def _on_outline_double_clicked(self, item: QListWidgetItem) -> None:
        bm_idx = item.data(Qt.UserRole + 1)
        if not isinstance(bm_idx, bool) and isinstance(bm_idx, int):
            self._rename_bookmark_at(bm_idx)

    def _rename_selected_bookmark(self) -> None:
        item = self.outline_list.currentItem()
        if item is not None:
            self._on_outline_double_clicked(item)

    def _delete_bookmark_at(self, bm_idx: int) -> bool:
        if self._engine is None or not (0 <= bm_idx < len(self._engine.custom_bookmarks)):
            return False
        self._last_bookmarks_before = list(self._engine.custom_bookmarks)
        title, pno = self._engine.custom_bookmarks.pop(bm_idx)
        self.refresh_outline()
        self.bookmarkRemoved.emit(title, pno)
        return True

    def _delete_selected_bookmark(self) -> None:
        item = self.outline_list.currentItem()
        if item is None:
            return
        bm_idx = item.data(Qt.UserRole + 1)
        if not isinstance(bm_idx, bool) and isinstance(bm_idx, int):
            self._delete_bookmark_at(bm_idx)
