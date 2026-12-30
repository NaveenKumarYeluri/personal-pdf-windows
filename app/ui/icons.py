"""Crisp theme-aware SVG vector icons for modern Adobe Acrobat-inspired UI."""

from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QCursor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

_SVGS: dict[str, str] = {
    "menu": '<line x1="3" y1="6" x2="21" y2="6"/><line x1="3" y1="12" x2="21" y2="12"/><line x1="3" y1="18" x2="21" y2="18"/>',
    "open": '<path d="M3 7v10a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2h-6l-2-2H5a2 2 0 0 0-2 2z"/>',
    "save": '<path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><polyline points="17 21 17 13 7 13 7 21"/><polyline points="7 3 7 8 15 8"/>',
    "print": '<polyline points="6 9 6 2 18 2 18 9"/><path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="8"/>',
    "undo": '<path d="M3 7v6h6"/><path d="M21 17a9 9 0 0 0-9-9 9 9 0 0 0-6 2.3L3 13"/>',
    "redo": '<path d="M21 7v6h-6"/><path d="M3 17a9 9 0 0 1 9-9 9 9 0 0 1 6 2.3L21 13"/>',
    "prev": '<polyline points="15 18 9 12 15 6"/>',
    "next": '<polyline points="9 18 15 12 9 6"/>',
    "zoom_out": '<circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/><line x1="8" y1="11" x2="14" y2="11"/>',
    "zoom_in": '<circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/><line x1="11" y1="8" x2="11" y2="14"/><line x1="8" y1="11" x2="14" y2="11"/>',
    "rotate": '<path d="M21 2v6h-6"/><path d="M21 13a9 9 0 1 1-3-6.7L21 8"/>',
    "search": '<circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/>',
    "view": '<path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/>',
    "edit": '<path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 1 1 3 3L7 19l-4 1 1-4Z"/>',
    "annotate": '<path d="m18 2 4 4-12 12H6v-4Z"/><path d="m14 6 4 4"/>',
    "organize": '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/>',
    "forms": '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z"/><polyline points="14 2 14 8 20 8"/><path d="m9 15 2 2 4-4"/>',
    "protect": '<rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/>',
    "export": '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/>',
    "pages": '<rect x="4" y="3" width="16" height="18" rx="2"/><line x1="8" y1="8" x2="16" y2="8"/><line x1="8" y1="12" x2="16" y2="12"/>',
    "bookmark": '<path d="m19 21-7-4-7 4V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2Z"/>',
    "notes": '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2Z"/>',
    "theme": '<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/>',
    "select": '<path d="M5 4h14"/><path d="M12 4v16"/><path d="M8 20h8"/>',
    "pan": '<path d="M18 11V6a2 2 0 0 0-4 0v4"/><path d="M14 10V4a2 2 0 0 0-4 0v6"/><path d="M10 10.5V6a2 2 0 0 0-4 0v8a6 6 0 0 0 12 0v-3a2 2 0 0 0-2-2Z"/>',
    "copy": '<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
    "chevron_left": '<polyline points="15 18 9 12 15 6"/>',
    "chevron_right": '<polyline points="9 18 15 12 9 6"/>',
    "up": '<polyline points="18 15 12 9 6 15"/>',
    "down": '<polyline points="6 9 12 15 18 9"/>',
    "page_up": '<path d="M12 19V5"/><polyline points="6 11 12 5 18 11"/>',
    "page_down": '<path d="M12 5v14"/><polyline points="6 13 12 19 18 13"/>',
    "fit_width": '<path d="M4 5v14"/><path d="M20 5v14"/><polyline points="9 8 5 12 9 16"/><polyline points="15 8 19 12 15 16"/><line x1="6" y1="12" x2="18" y2="12"/>',
}


@lru_cache(maxsize=256)
def _make_icon_cached(safe_name: str, safe_color: str, safe_size: int) -> QIcon:
    body = _SVGS.get(safe_name, _SVGS["pages"])
    svg_xml = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        f'width="{safe_size}" height="{safe_size}" fill="none" stroke="{safe_color}" '
        f'stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
    )
    renderer = QSvgRenderer(QByteArray(svg_xml.encode("utf-8")))
    icon = QIcon()
    for scale in (1, 2):
        px = safe_size * scale
        pm = QPixmap(QSize(px, px))
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        renderer.render(p, QRectF(0, 0, px, px))
        p.end()
        pm.setDevicePixelRatio(float(scale))
        icon.addPixmap(pm)
    return icon


def make_icon(name: str, color: str = "#334155", size: int = 18) -> QIcon:
    """Render a crisp HiDPI SVG icon in the requested stroke color."""
    safe_size = 18 if isinstance(size, bool) or not isinstance(size, int) or size < 1 else min(512, size)
    raw_col = color if isinstance(color, str) and color.strip() else "#334155"
    qcol = QColor(raw_col)
    safe_color = qcol.name() if qcol.isValid() else "#334155"
    safe_name = name if isinstance(name, str) else "pages"
    return _make_icon_cached(safe_name, safe_color, safe_size)


make_icon.cache_clear = _make_icon_cached.cache_clear  # type: ignore[attr-defined]
make_icon.cache_info = _make_icon_cached.cache_info  # type: ignore[attr-defined]
make_icon.cache_parameters = _make_icon_cached.cache_parameters  # type: ignore[attr-defined]


_ERASER_CURSOR_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="24" height="24">
  <path d="M13.5 3.5 20.5 10.5 10 21H5l-2.5-2.5a2 2 0 0 1 0-2.83z" fill="#ffffff" stroke="#ffffff" stroke-width="2.6" stroke-linejoin="round"/>
  <path d="M13.5 3.5 20.5 10.5 14 17 7 10z" fill="#f472b6" stroke="#0f172a" stroke-width="1.5" stroke-linejoin="round"/>
  <path d="M7 10 14 17 10 21H5l-2.5-2.5a2 2 0 0 1 0-2.83z" fill="#f8fafc" stroke="#0f172a" stroke-width="1.5" stroke-linejoin="round"/>
  <line x1="3" y1="21.5" x2="14" y2="21.5" stroke="#0f172a" stroke-width="1.5" stroke-linecap="round"/>
</svg>"""


@lru_cache(maxsize=1)
def make_eraser_cursor() -> QCursor:
    """Create a crisp high-contrast tilted eraser cursor with hotspot at the erasing edge."""
    renderer = QSvgRenderer(QByteArray(_ERASER_CURSOR_SVG.encode("utf-8")))
    pm = QPixmap(24, 24)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    renderer.render(p, QRectF(0, 0, 24, 24))
    p.end()
    return QCursor(pm, 5, 19)
