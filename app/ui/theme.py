"""Modern Adobe Acrobat-inspired Light & Dark Qt stylesheets."""

from __future__ import annotations

import re
import sys
from pathlib import Path

_HEX6_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _safe_accent(value: object, fallback: str) -> str:
    if isinstance(value, str) and _HEX6_RE.match(value.strip()):
        return value.strip()
    return fallback

ACCENT_PRESETS: list[tuple[str, str, str]] = [
    ("Acrobat Red", "#ea2e3f", "#d22333"),
    ("Royal Blue", "#2563eb", "#1d4ed8"),
    ("Emerald Green", "#059669", "#047857"),
    ("Amethyst Purple", "#7c3aed", "#6d28d9"),
    ("Sunset Amber", "#d97706", "#b45309"),
    ("Ocean Teal", "#0d9488", "#0f766e"),
    ("Slate Gray", "#475569", "#334155"),
]


def _icon_url(filename: str) -> str:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    return (base / "assets" / "icons" / filename).as_posix()


def build_stylesheet(dark: bool = False, accent: str = "#ea2e3f", accent_hover: str = "#d22333") -> str:
    accent = _safe_accent(accent, "#ea2e3f")
    accent_hover = _safe_accent(accent_hover, "#d22333")
    mode = "dark" if dark else "light"
    chev_down = _icon_url(f"chevron-down-{mode}.svg")
    chev_up = _icon_url(f"chevron-up-{mode}.svg")

    if dark:
        bg_app = "#1b1c20"
        bg_bar = "#25262c"
        bg_rail = "#202127"
        bg_hover = "#32343d"
        bg_canvas = "#2f313a"
        bg_input = "#1d1e24"
        border = "#383b46"
        text_primary = "#f1f5f9"
        text_secondary = "#94a3b8"
        text_disabled = "#64748b"
        bg_disabled = "#22242c"
        border_disabled = "#2f323c"
        tab_active = "#32343d"
        danger_bg = "#3b181c"
        danger_hover = "#521f25"
    else:
        bg_app = "#f4f5f7"
        bg_bar = "#ffffff"
        bg_rail = "#f8fafc"
        bg_hover = "#e2e8f0"
        bg_canvas = "#dfe3ea"
        bg_input = "#f1f5f9"
        border = "#d4d8e1"
        text_primary = "#0f172a"
        text_secondary = "#475569"
        text_disabled = "#94a3b8"
        bg_disabled = "#eef0f4"
        border_disabled = "#e2e5ec"
        tab_active = "#f1f5f9"
        danger_bg = "#fef2f2"
        danger_hover = "#fee2e2"

    return f"""
    QMainWindow, QDialog {{
        background-color: {bg_app};
        color: {text_primary};
        font-family: "Segoe UI", Arial, sans-serif;
        font-size: 12.5px;
    }}
    QWidget {{
        color: {text_primary};
    }}
    QFrame#UnifiedTopBar {{
        background-color: {bg_bar};
        border-bottom: 1px solid {border};
    }}
    QFrame#ContextBar {{
        background-color: {bg_rail};
        border-bottom: 1px solid {border};
    }}
    QFrame#RibbonGroup {{
        background-color: transparent;
        border: none;
    }}
    QLabel#RibbonGroupTitle {{
        color: {text_secondary};
        font-size: 9px;
        font-weight: 700;
        letter-spacing: 0.4px;
        padding: 0px 2px;
    }}
    QFrame#RibbonGroupSep {{
        background-color: {border};
        min-width: 1px;
        max-width: 1px;
        margin: 4px 2px;
    }}
    QFrame#ContextBar QPushButton#PillBtn,
    QFrame#ContextBar QPushButton#DangerBtn {{
        padding: 3px 8px;
        min-height: 20px;
        min-width: 0px;
    }}
    QFrame#ContextBar QComboBox {{
        padding: 2px 22px 2px 7px;
        min-height: 22px;
    }}
    QFrame#SelectionBar {{
        background-color: {bg_bar};
        border-bottom: 1px solid {border};
    }}
    QLabel#SelectionBadge {{
        background-color: {accent};
        color: #ffffff;
        border-radius: 5px;
        padding: 2px 7px;
        font-size: 11px;
        font-weight: 700;
    }}
    QLabel#SelectionFieldLbl {{
        color: {text_secondary};
        font-size: 11px;
        font-weight: 600;
        padding-left: 1px;
    }}
    QFrame#SelectionBar QPushButton#PillBtn,
    QFrame#SelectionBar QPushButton#DangerBtn {{
        padding: 2px 6px;
        min-height: 20px;
        min-width: 0px;
    }}
    QFrame#SelectionBar QComboBox {{
        padding: 2px 20px 2px 6px;
        min-height: 20px;
    }}
    QFrame#SelectionBar QSpinBox {{
        padding: 1px 16px 1px 5px;
        min-height: 20px;
    }}
    QPushButton#SelectionCloseBtn {{
        padding: 0px;
        min-width: 24px;
        min-height: 24px;
        font-size: 12px;
        font-weight: 700;
        color: {text_secondary};
    }}
    QPushButton#SelectionCloseBtn:hover {{
        color: {text_primary};
        background-color: {bg_hover};
    }}
    QFrame#LeftToolsRail {{
        background-color: {bg_rail};
        border-right: 1px solid {border};
    }}
    QFrame#RightNavRail {{
        background-color: {bg_rail};
        border-left: 1px solid {border};
    }}
    QFrame#Sidebar {{
        background-color: {bg_bar};
        border-left: 1px solid {border};
    }}
    QFrame#Sidebar QTabWidget::pane {{
        border: none;
        border-top: 1px solid {border};
        background-color: {bg_bar};
        top: 0px;
        padding: 0px;
    }}
    QFrame#Sidebar QTabBar::tab {{
        background-color: transparent;
        color: {text_secondary};
        border: 1px solid transparent;
        border-radius: 6px;
        padding: 5px 10px;
        margin: 3px 2px 5px 2px;
        font-weight: 500;
    }}
    QFrame#Sidebar QTabBar::tab:hover {{
        background-color: {bg_hover};
        color: {text_primary};
    }}
    QFrame#Sidebar QTabBar::tab:selected {{
        background-color: {accent};
        color: #ffffff;
        border-color: {accent_hover};
        font-weight: 700;
    }}
    QTabWidget::pane {{
        background-color: {bg_bar};
        border: 1px solid {border};
        border-radius: 8px;
        top: -1px;
        padding: 6px;
    }}
    QTabBar::tab {{
        background-color: {bg_input};
        color: {text_secondary};
        border: 1px solid {border};
        border-bottom: none;
        border-top-left-radius: 6px;
        border-top-right-radius: 6px;
        padding: 6px 14px;
        margin-right: 3px;
        font-weight: 500;
    }}
    QTabBar::tab:hover {{
        background-color: {bg_hover};
        color: {text_primary};
    }}
    QTabBar::tab:selected {{
        background-color: {accent};
        color: #ffffff;
        border-color: {accent_hover};
        font-weight: 700;
    }}
    QScrollArea#ViewerScroll {{
        background-color: {bg_canvas};
        border: none;
    }}
    QPushButton {{
        background-color: transparent;
        color: {text_primary};
        border: 1px solid transparent;
        border-radius: 6px;
        padding: 4px 9px;
        font-weight: 500;
    }}
    QPushButton:hover {{
        background-color: {bg_hover};
    }}
    QPushButton:checked {{
        background-color: {accent};
        color: #ffffff;
    }}
    QPushButton:disabled {{
        color: {text_disabled};
        background-color: transparent;
    }}
    QDialog QPushButton {{
        background-color: {bg_input};
        color: {text_primary};
        border: 1px solid {border};
        border-radius: 6px;
        padding: 5px 12px;
        font-weight: 500;
    }}
    QDialog QPushButton:hover {{
        background-color: {bg_hover};
        border-color: {accent};
    }}
    QDialog QPushButton:checked {{
        background-color: {accent};
        color: #ffffff;
        border-color: {accent_hover};
        font-weight: 600;
    }}
    QDialog QPushButton:default {{
        background-color: {accent};
        color: #ffffff;
        border: 1px solid {accent_hover};
        font-weight: 600;
    }}
    QDialog QPushButton:default:hover {{
        background-color: {accent_hover};
    }}
    QPushButton#RailBtn, QToolButton#RailBtn {{
        background-color: transparent;
        color: {text_primary};
        border: 1px solid transparent;
        border-radius: 8px;
        padding: 3px 2px;
        font-size: 10.5px;
        font-weight: 500;
    }}
    QPushButton#RailBtn:hover, QToolButton#RailBtn:hover {{
        background-color: {bg_hover};
    }}
    QPushButton#RailBtn:checked, QToolButton#RailBtn:checked {{
        background-color: {accent};
        color: #ffffff;
        border: 1px solid {accent_hover};
        font-weight: 600;
    }}
    QPushButton#RailBtn:checked:hover, QToolButton#RailBtn:checked:hover {{
        background-color: {accent_hover};
        color: #ffffff;
    }}
    QPushButton#PillBtn {{
        background-color: {bg_input};
        color: {text_primary};
        border: 1px solid {border};
        border-radius: 6px;
        padding: 4px 11px;
        font-weight: 600;
    }}
    QPushButton#PillBtn:hover {{
        background-color: {bg_hover};
    }}
    QPushButton#PillBtn:checked {{
        background-color: {accent};
        color: #ffffff;
        border: 1px solid {accent_hover};
    }}
    QPushButton#PillBtn:checked:hover {{
        background-color: {accent_hover};
        color: #ffffff;
    }}
    QPushButton#PrimaryBtn {{
        background-color: {accent};
        color: #ffffff;
        border: none;
        border-radius: 6px;
        padding: 5px 12px;
        font-weight: 600;
    }}
    QPushButton#PrimaryBtn:hover {{
        background-color: {accent_hover};
    }}
    QPushButton#DangerBtn {{
        background-color: #dc2626;
        color: #ffffff;
        border: 1px solid #b91c1c;
        border-radius: 6px;
        padding: 4px 11px;
        font-weight: 600;
    }}
    QPushButton#DangerBtn:hover {{
        background-color: #b91c1c;
    }}
    QPushButton#DangerBtn[checkable="true"] {{
        background-color: {danger_bg};
        color: #dc2626;
        border: 1px solid #dc2626;
        font-weight: 600;
    }}
    QPushButton#DangerBtn[checkable="true"]:hover {{
        background-color: {danger_hover};
    }}
    QPushButton#DangerBtn:checked {{
        background-color: #dc2626;
        color: #ffffff;
        border: 1px solid #991b1b;
        font-weight: 600;
    }}
    QPushButton#DangerBtn:checked:hover {{
        background-color: #b91c1c;
        color: #ffffff;
    }}
    QDialog QPushButton:disabled,
    QPushButton#PillBtn:disabled,
    QPushButton#PrimaryBtn:disabled,
    QPushButton#DangerBtn:disabled {{
        background-color: {bg_disabled};
        color: {text_disabled};
        border: 1px solid {border_disabled};
    }}
    QFrame#TopDivider {{
        background-color: {border};
        max-width: 1px;
        min-width: 1px;
        margin: 6px 4px;
    }}
    QPushButton#MenuBtn {{
        background-color: transparent;
        border: 1px solid transparent;
        border-radius: 6px;
        padding: 4px 20px 4px 8px;
        font-weight: 600;
    }}
    QPushButton#MenuBtn:hover {{
        background-color: {bg_hover};
    }}
    QPushButton#MenuBtn::menu-indicator,
    QPushButton#ZoomMenuBtn::menu-indicator {{
        image: url({chev_down});
        width: 12px;
        height: 12px;
        subcontrol-position: right center;
        subcontrol-origin: padding;
        right: 6px;
    }}
    QPushButton#ZoomMenuBtn {{
        background-color: {bg_input};
        color: {text_primary};
        border: 1px solid {border};
        border-radius: 6px;
        padding: 0px 22px 0px 8px;
        min-height: 26px;
        max-height: 28px;
        font-weight: 500;
        text-align: left;
    }}
    QPushButton#ZoomMenuBtn:hover {{
        background-color: {bg_hover};
        border-color: {accent};
    }}
    QLineEdit#PageInput {{
        background-color: {bg_input};
        color: {text_primary};
        border: 1px solid {border};
        border-radius: 6px;
        padding: 0px 4px;
        min-height: 24px;
        max-height: 26px;
        font-weight: 600;
    }}
    QLineEdit#PageInput:focus {{
        border-color: {accent};
        background-color: {bg_bar};
    }}
    QLineEdit#SearchInput {{
        background-color: {bg_input};
        color: {text_primary};
        border: 1px solid {border};
        border-radius: 13px;
        padding: 0px 10px;
        min-height: 24px;
        max-height: 26px;
    }}
    QLineEdit#SearchInput:focus {{
        border-color: {accent};
        background-color: {bg_bar};
    }}
    QComboBox, QSpinBox, QLineEdit {{
        background-color: {bg_input};
        color: {text_primary};
        border: 1px solid {border};
        border-radius: 6px;
        padding: 3px 8px;
        min-height: 24px;
        selection-background-color: {accent};
        selection-color: #ffffff;
    }}
    QComboBox {{
        padding-right: 24px;
    }}
    QComboBox::drop-down {{
        subcontrol-origin: padding;
        subcontrol-position: top right;
        width: 20px;
        border: none;
        background: transparent;
    }}
    QComboBox::down-arrow {{
        image: url({chev_down});
        width: 12px;
        height: 12px;
    }}
    QComboBox QAbstractItemView {{
        background-color: {bg_bar};
        color: {text_primary};
        border: 1px solid {border};
        border-radius: 6px;
        selection-background-color: {accent};
        selection-color: #ffffff;
        padding: 4px;
    }}
    QSpinBox {{
        padding-right: 20px;
    }}
    QSpinBox::up-button, QSpinBox::down-button {{
        subcontrol-origin: border;
        width: 16px;
        border: none;
        background: transparent;
    }}
    QSpinBox::up-button {{
        subcontrol-position: top right;
        margin-top: 2px;
        margin-right: 2px;
    }}
    QSpinBox::down-button {{
        subcontrol-position: bottom right;
        margin-bottom: 2px;
        margin-right: 2px;
    }}
    QSpinBox::up-button:hover, QSpinBox::down-button:hover {{
        background-color: {bg_hover};
        border-radius: 3px;
    }}
    QSpinBox::up-arrow {{
        image: url({chev_up});
        width: 10px;
        height: 10px;
    }}
    QSpinBox::down-arrow {{
        image: url({chev_down});
        width: 10px;
        height: 10px;
    }}
    QComboBox:focus, QLineEdit:focus, QSpinBox:focus {{
        border-color: {accent};
    }}
    QComboBox:disabled, QLineEdit:disabled, QSpinBox:disabled {{
        background-color: {bg_disabled};
        color: {text_disabled};
        border-color: {border_disabled};
    }}
    QTabBar#InlineDocTabs {{
        background: transparent;
        border: none;
    }}
    QTabBar#InlineDocTabs::tab {{
        background-color: transparent;
        color: {text_secondary};
        border: 1px solid transparent;
        border-radius: 6px;
        padding: 4px 10px;
        margin: 0px 2px;
        max-width: 190px;
    }}
    QTabBar#InlineDocTabs::tab:hover {{
        background-color: {bg_hover};
        color: {text_primary};
    }}
    QTabBar#InlineDocTabs::tab:selected {{
        background-color: {tab_active};
        color: {text_primary};
        border: 1px solid {border};
        border-bottom: 2px solid {accent};
        font-weight: 600;
    }}
    QGroupBox {{
        border: 1px solid {border};
        border-radius: 8px;
        margin-top: 10px;
        padding: 10px 8px 8px 8px;
        font-weight: 600;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        subcontrol-position: top left;
        left: 10px;
        padding: 0px 6px;
        color: {accent};
    }}
    QCheckBox, QRadioButton {{
        color: {text_primary};
        spacing: 6px;
    }}
    QSlider::groove:horizontal {{
        height: 4px;
        background: {border};
        border-radius: 2px;
    }}
    QSlider::sub-page:horizontal {{
        background: {accent};
        border-radius: 2px;
    }}
    QSlider::handle:horizontal {{
        background: {accent};
        border: 2px solid #ffffff;
        width: 14px;
        height: 14px;
        margin: -6px 0;
        border-radius: 8px;
    }}
    QSlider::handle:horizontal:hover {{
        background: {accent_hover};
    }}
    QSlider::sub-page:horizontal:disabled {{
        background: {border};
    }}
    QSlider::handle:horizontal:disabled {{
        background: {text_disabled};
        border-color: {bg_disabled};
    }}
    QTextEdit, QPlainTextEdit {{
        background-color: {bg_bar};
        color: {text_primary};
        border: 1px solid {border};
        border-radius: 6px;
        padding: 4px;
        selection-background-color: {accent};
        selection-color: #ffffff;
    }}
    QTextEdit:focus, QPlainTextEdit:focus {{
        border-color: {accent};
    }}
    QListWidget {{
        background-color: {bg_bar};
        color: {text_primary};
        border: none;
        outline: none;
    }}
    QDialog QListWidget {{
        border: 1px solid {border};
        border-radius: 6px;
        padding: 4px;
    }}
    QListWidget::item {{
        padding: 6px;
        border-radius: 6px;
    }}
    QListWidget::item:hover {{
        background-color: {bg_hover};
        color: {text_primary};
    }}
    QListWidget::item:selected {{
        background-color: {accent};
        color: #ffffff;
    }}
    QListWidget#SignatureSavedList {{
        background-color: #ffffff;
        color: #0f172a;
        border: 1px solid {border};
        border-radius: 6px;
        padding: 4px;
    }}
    QListWidget#SignatureSavedList::item:selected {{
        background-color: {accent};
        color: #ffffff;
    }}
    QStatusBar {{
        background-color: {bg_bar};
        border-top: 1px solid {border};
        color: {text_secondary};
        font-size: 11.5px;
    }}
    QMenu {{
        background-color: {bg_bar};
        color: {text_primary};
        border: 1px solid {border};
        border-radius: 8px;
        padding: 4px;
    }}
    QMenu::item {{
        padding: 6px 18px;
        border-radius: 4px;
    }}
    QMenu::item:selected {{
        background-color: {accent};
        color: #ffffff;
    }}
    QMenu::item:disabled {{
        color: {text_secondary};
    }}
    QMenu::separator {{
        height: 1px;
        background-color: {border};
        margin: 4px 8px;
    }}
    QToolTip {{
        background-color: {bg_bar};
        color: {text_primary};
        border: 1px solid {border};
        padding: 4px 6px;
    }}
    QFrame#FloatingFormatBar {{
        background-color: #ffffff;
        color: #0f172a;
        border: 1px solid #cbd5e1;
        border-radius: 8px;
    }}
    QFrame#FloatingFormatBar QPushButton {{
        background-color: #f8fafc;
        color: #0f172a;
        border: 1px solid #e2e8f0;
        border-radius: 5px;
        padding: 0px;
        min-width: 20px;
        min-height: 22px;
        font-size: 11.5px;
    }}
    QFrame#FloatingFormatBar QPushButton:hover {{
        background-color: #e2e8f0;
    }}
    QFrame#FloatingFormatBar QPushButton:checked {{
        background-color: {accent};
        color: #ffffff;
        border-color: {accent_hover};
    }}
    QFrame#FloatingFormatBar QComboBox, QFrame#FloatingFormatBar QSpinBox {{
        background-color: #ffffff;
        color: #0f172a;
        border: 1px solid #cbd5e1;
        border-radius: 5px;
        font-size: 11.5px;
        min-height: 22px;
    }}
    QFrame#FloatingFormatBar QComboBox {{
        padding: 1px 18px 1px 6px;
    }}
    QFrame#FloatingFormatBar QComboBox QAbstractItemView {{
        background-color: #ffffff;
        color: #0f172a;
        border: 1px solid #cbd5e1;
        border-radius: 6px;
        selection-background-color: {accent};
        selection-color: #ffffff;
        padding: 3px;
    }}
    QFrame#FloatingFormatBar QSpinBox {{
        padding: 1px 16px 1px 5px;
    }}
    QFrame#FloatingFormatBar QCheckBox {{
        color: #0f172a;
        font-size: 11px;
        spacing: 4px;
    }}
    QFrame#FloatingFormatBar QComboBox::down-arrow {{
        image: url({_icon_url("chevron-down-light.svg")});
    }}
    QFrame#FloatingFormatBar QSpinBox::up-arrow {{
        image: url({_icon_url("chevron-up-light.svg")});
    }}
    QFrame#FloatingFormatBar QSpinBox::down-arrow {{
        image: url({_icon_url("chevron-down-light.svg")});
    }}
    """
