"""TIA Portal-inspired industrial workbench theme, icons, and QSS for 博途程序检查."""

from __future__ import annotations

from PyQt6.QtCore import QByteArray, QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer

# ---------------------------------------------------------------------------
# Color tokens — Siemens TIA Portal V18-inspired cool neutral gray shell
# ---------------------------------------------------------------------------
CHROME_BG = "#DFE4EA"        # Docked pane captions, tab-strip backing
MENUBAR_BG = "#ECEEF1"       # Top native menu strip
TOOLBAR_BG = "#F3F4F6"       # Compact command toolbar
SUBBAR_BG = "#F5F6F8"        # Filter bar / secondary strip
STATUSBAR_BG = "#E5E8EC"     # Segmented bottom status bar
SPLITTER_BG = "#D5DAE0"      # Splitter groove between docked panes

SURFACE = "#FFFFFF"          # Primary workspace, table, tree, inspector body
SURFACE_ALT = "#F6F8FA"      # Subtle zebra row shading
HEADER_BG = "#E8ECEF"        # Table column header background
HEADER_HOVER = "#DDE3E9"

BORDER = "#B8BFC8"           # Outer docked pane & input borders
BORDER_LIGHT = "#CFD5DC"     # Toolbar / header internal separators
GRID_LINE = "#DCE1E7"        # Horizontal & vertical table cell gridlines

TEXT = "#181C22"             # Primary high-contrast ink (>15:1 on white)
TEXT_SECONDARY = "#434C57"   # Secondary labels / toolbar icons (>8:1)
TEXT_MUTED = "#5F6B78"       # Helper / disabled hints (>5:1 on white)

# Restrained classic TIA Portal slate-blue interactive accent
ACCENT = "#2A629A"           # Active tab top stripe, primary Run button
ACCENT_HOVER = "#21507E"
ACCENT_PRESSED = "#193F64"
SEL_BG = "#CCE4F7"           # Table / tree selection fill (dark ink)
SEL_BORDER = "#84B2DA"       # Crisp Win32/TIA selection focus hairline
HOVER_BG = "#E8F2FC"         # Toolbar hover / table row hover

DANGER = "#C22727"
DANGER_BG = "#FBECEC"
DANGER_BORDER = "#E0A6A6"

# Status semantic ink/bg used for inline indicators (no oval SaaS pills)
STATUS_COLORS: dict[str, tuple[str, str, str]] = {
    "错误":     ("#B91C1C", "#FDECEC", "#E5B4B4"),
    "不合规":   ("#A94700", "#FDF1E6", "#E5C1A1"),
    "复核":     ("#165B8D", "#EAF3FA", "#ABCBE3"),
    "未核验":   ("#4B5563", "#F0F2F5", "#C7CDD6"),
    "已检查":   ("#1A6B32", "#EAF6EE", "#A8D4B6"),
    "部分检查": ("#165B8D", "#EAF3FA", "#ABCBE3"),
    "跳过":     ("#56606C", "#F0F2F5", "#CDD3DA"),
}

STATUS_ICON_NAME: dict[str, str] = {
    "错误": "st_error",
    "不合规": "st_warning",
    "复核": "st_info",
    "未核验": "st_unknown",
    "已检查": "st_ok",
    "部分检查": "st_partial",
    "跳过": "st_skip",
}

# ---------------------------------------------------------------------------
# Crisp 16x16 industrial SVGs (solid status glyphs, TIA block badges, toolbar)
# ---------------------------------------------------------------------------
_RAW_SVGS: dict[str, str] = {
    # Status glyphs (authentic Compile Info / Diagnostics shapes)
    "st_error": (
        '<circle cx="8" cy="8" r="6.7" fill="#C82829" stroke="#991B1B" stroke-width="0.8"/>'
        '<path d="M5.2 5.2L10.8 10.8M10.8 5.2L5.2 10.8" stroke="#FFFFFF" stroke-width="1.8" stroke-linecap="square"/>'
    ),
    "st_warning": (
        '<path d="M8 1.5L15 14H1Z" fill="#DE7D10" stroke="#A85700" stroke-width="0.9" stroke-linejoin="miter"/>'
        '<rect x="7.2" y="5.4" width="1.6" height="4.8" fill="#FFFFFF"/>'
        '<rect x="7.2" y="11.2" width="1.6" height="1.6" fill="#FFFFFF"/>'
    ),
    "st_info": (
        '<circle cx="8" cy="8" r="6.7" fill="#1E6AA8" stroke="#154D7B" stroke-width="0.8"/>'
        '<rect x="7.15" y="4.0" width="1.7" height="1.7" fill="#FFFFFF"/>'
        '<rect x="7.15" y="6.8" width="1.7" height="5.2" fill="#FFFFFF"/>'
    ),
    "st_unknown": (
        '<circle cx="8" cy="8" r="6.7" fill="#6F7883" stroke="#4E5660" stroke-width="0.8"/>'
        '<path d="M6.1 6.1C6.1 4.9 6.95 4.2 8.05 4.2C9.2 4.2 10.0 4.9 10.0 5.95C10.0 6.8 9.45 7.3 8.65 7.7C8.1 7.98 7.9 8.3 7.9 9.0" fill="none" stroke="#FFFFFF" stroke-width="1.5" stroke-linecap="square"/>'
        '<rect x="7.15" y="10.4" width="1.6" height="1.6" fill="#FFFFFF"/>'
    ),
    "st_ok": (
        '<circle cx="8" cy="8" r="6.7" fill="#217E3B" stroke="#175D2B" stroke-width="0.8"/>'
        '<path d="M4.6 8.2L6.9 10.5L11.5 5.6" fill="none" stroke="#FFFFFF" stroke-width="1.8" stroke-linecap="square" stroke-linejoin="miter"/>'
    ),
    "st_partial": (
        '<circle cx="8" cy="8" r="6.7" fill="#FFFFFF" stroke="#1E6AA8" stroke-width="1.4"/>'
        '<path d="M8 1.6A6.4 6.4 0 0 0 8 14.4Z" fill="#1E6AA8"/>'
    ),
    "st_skip": (
        '<circle cx="8" cy="8" r="6.7" fill="#818A96" stroke="#5E6670" stroke-width="0.8"/>'
        '<rect x="4.5" y="7.15" width="7" height="1.7" fill="#FFFFFF"/>'
    ),
    # Classic TIA Portal folder / project icons
    "folder_tia": (
        '<path d="M1.5 3.5H6.2L7.7 5H14.5V13.2H1.5Z" fill="#F0D98D" stroke="#9C7B24" stroke-width="0.9" stroke-linejoin="miter"/>'
        '<path d="M1.5 5.2H14.5" stroke="#C4A347" stroke-width="0.7"/>'
    ),
    "project_root": (
        '<rect x="1.5" y="2.2" width="13" height="11.6" fill="#E8EEF4" stroke="#4D6278" stroke-width="1.0"/>'
        '<rect x="1.5" y="2.2" width="13" height="3.2" fill="#2A629A"/>'
        '<rect x="3.5" y="7.2" width="3.8" height="4.5" fill="#7FA0BE"/>'
        '<rect x="8.7" y="7.2" width="3.8" height="2" fill="#9EB4C8"/>'
        '<rect x="8.7" y="10.2" width="3.8" height="1.5" fill="#9EB4C8"/>'
    ),
    "tree_summary": (
        '<rect x="2" y="2" width="12" height="12" fill="#FFFFFF" stroke="#596573" stroke-width="1.0"/>'
        '<rect x="4" y="4.5" width="8" height="1.4" fill="#2A629A"/>'
        '<rect x="4" y="7.3" width="6" height="1.2" fill="#7B8794"/>'
        '<rect x="4" y="9.8" width="7.2" height="1.2" fill="#7B8794"/>'
    ),
    "tree_blocks": (
        '<rect x="1.8" y="3.2" width="6.2" height="5.2" fill="#2B72AC" stroke="#1C4F78" stroke-width="0.8"/>'
        '<rect x="8" y="7.8" width="6.2" height="5.2" fill="#2F8546" stroke="#1F5C30" stroke-width="0.8"/>'
        '<path d="M4.9 8.4V10.4H8" fill="none" stroke="#596573" stroke-width="1.0"/>'
    ),
    # Toolbar flat icons (2-tone crisp engineering style)
    "tb_file": (
        '<path d="M3 1.5H9.8L13 4.7V14.5H3Z" fill="#FFFFFF" stroke="#3E4954" stroke-width="1.0" stroke-linejoin="miter"/>'
        '<path d="M9.5 1.5V5H13" fill="#DCE3EC" stroke="#3E4954" stroke-width="0.9" stroke-linejoin="miter"/>'
        '<path d="M5.2 8H10.8M5.2 10.6H9.6" stroke="#64748B" stroke-width="1.0"/>'
    ),
    "tb_folder": (
        '<path d="M1.5 3.5H6.2L7.7 5H14.5V13.2H1.5Z" fill="#F2DC94" stroke="#8C6E21" stroke-width="0.95" stroke-linejoin="miter"/>'
        '<path d="M2.6 7H15L13.6 13.2H1.5Z" fill="#F8E7AE" stroke="#8C6E21" stroke-width="0.9" stroke-linejoin="miter"/>'
    ),
    "tb_run_white": (
        '<polygon points="4,2.8 13,8 4,13.2" fill="#FFFFFF"/>'
    ),
    "tb_run_muted": (
        '<polygon points="4,2.8 13,8 4,13.2" fill="#7C8794"/>'
    ),
    "tb_stop": (
        '<rect x="3.5" y="3.5" width="9" height="9" fill="#C22727"/>'
    ),
    "tb_export": (
        '<rect x="2.2" y="2.2" width="11.6" height="11.6" fill="#FFFFFF" stroke="#2F7A44" stroke-width="1.0"/>'
        '<rect x="2.2" y="2.2" width="11.6" height="3.2" fill="#2F7A44"/>'
        '<path d="M5.2 7.5H10.8M5.2 10H10.8M8 6.4V12.4" stroke="#6DA87E" stroke-width="0.85"/>'
    ),
    "tb_reset": (
        '<path d="M3.2 8A4.8 4.8 0 1 1 5.1 11.8" fill="none" stroke="#3E4954" stroke-width="1.4" stroke-linecap="square"/>'
        '<polygon points="1.8,5.6 5.4,5.6 3.6,8.8" fill="#3E4954"/>'
    ),
    "tb_copy": (
        '<rect x="5.2" y="4.5" width="8.2" height="9.2" fill="#FFFFFF" stroke="#3E4954" stroke-width="1.0"/>'
        '<path d="M3 10.8V2.5H10.2" fill="none" stroke="#3E4954" stroke-width="1.0"/>'
        '<path d="M7 7.6H11.6M7 10.2H10.8" stroke="#64748B" stroke-width="0.9"/>'
    ),
    "tb_reveal": (
        '<path d="M1.5 4H6L7.3 5.4H13.2V12.8H1.5Z" fill="#F2DC94" stroke="#8C6E21" stroke-width="0.9"/>'
        '<path d="M8.5 7.5L13.8 2.2M10.2 2.2H13.8V5.8" fill="none" stroke="#1E6AA8" stroke-width="1.35" stroke-linecap="square"/>'
    ),
    "tb_search": (
        '<circle cx="6.8" cy="6.8" r="4.3" fill="none" stroke="#53606E" stroke-width="1.4"/>'
        '<path d="M10 10L13.5 13.5" stroke="#53606E" stroke-width="1.5" stroke-linecap="square"/>'
    ),
    "tb_expand": (
        '<rect x="2.2" y="2.2" width="11.6" height="11.6" fill="#FFFFFF" stroke="#596573" stroke-width="1.0"/>'
        '<path d="M4.8 8H11.2M8 4.8V11.2" stroke="#2A629A" stroke-width="1.4" stroke-linecap="square"/>'
    ),
    "tb_collapse": (
        '<rect x="2.2" y="2.2" width="11.6" height="11.6" fill="#FFFFFF" stroke="#596573" stroke-width="1.0"/>'
        '<path d="M4.8 8H11.2" stroke="#3E4954" stroke-width="1.4" stroke-linecap="square"/>'
    ),
    "tb_close": (
        '<path d="M4.5 4.5L11.5 11.5M11.5 4.5L4.5 11.5" stroke="#4B5563" stroke-width="1.4" stroke-linecap="square"/>'
    ),
    "tb_sample": (
        '<rect x="2" y="2.5" width="12" height="11" fill="#FFFFFF" stroke="#2A629A" stroke-width="1.0"/>'
        '<rect x="2" y="2.5" width="12" height="2.6" fill="#2A629A"/>'
        '<polygon points="6.4,7.0 10.6,9.4 6.4,11.8" fill="#2A629A"/>'
    ),
    "tb_tree": (
        '<rect x="1.8" y="2.2" width="12.4" height="11.6" fill="#FFFFFF" stroke="#4B5563" stroke-width="1.0"/>'
        '<rect x="1.8" y="2.2" width="4.4" height="11.6" fill="#D5DFE9" stroke="#4B5563" stroke-width="1.0"/>'
    ),
    "tb_inspector": (
        '<rect x="1.8" y="2.2" width="12.4" height="11.6" fill="#FFFFFF" stroke="#4B5563" stroke-width="1.0"/>'
        '<rect x="1.8" y="9.2" width="12.4" height="4.6" fill="#D5DFE9" stroke="#4B5563" stroke-width="1.0"/>'
    ),
}

# Authentic TIA Portal block icon colors: (fill, border, short_tag)
BLOCK_BADGE_STYLES: dict[str, tuple[str, str, str]] = {
    "OB":     ("#724AA1", "#4E2F73", "OB"),
    "FB":     ("#1F6AA5", "#144B77", "FB"),
    "FC":     ("#2B8042", "#1D592D", "FC"),
    "DB":     ("#C2821B", "#8E5C0B", "DB"),
    "实例 DB": ("#B57618", "#83540B", "DB"),
    "ArrayDB": ("#B57618", "#83540B", "DB"),
    "UDT":    ("#1B7D82", "#11575B", "DT"),
    "变量表":  ("#556677", "#3A4754", "TG"),
    "GRAPH":  ("#5C4B9E", "#3D316D", "GR"),
    "SCL":    ("#2B8042", "#1D592D", "SC"),
    "LAD":    ("#1F6AA5", "#144B77", "LD"),
    "FBD":    ("#1F6AA5", "#144B77", "FD"),
}


def render_svg_pixmap(name: str, size: int = 16, dpr: float = 2.0) -> QPixmap:
    body = _RAW_SVGS[name]
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">{body}</svg>'
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    px = max(1, int(round(size * dpr)))
    pm = QPixmap(QSize(px, px))
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0, 0, px, px))
    painter.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def svg_icon(name: str, size: int = 16) -> QIcon:
    icon = QIcon()
    icon.addPixmap(render_svg_pixmap(name, size=size, dpr=2.0))
    return icon


def status_icon(status_text: str, size: int = 14) -> QIcon:
    return svg_icon(STATUS_ICON_NAME.get(status_text, "st_unknown"), size=size)


def block_badge_icon(kind_or_lang: str, severity_dot: str = "", size: int = 16) -> QIcon:
    """Render an authentic TIA Portal rectangular block icon with optional status badge dot."""
    fill, border, tag = BLOCK_BADGE_STYLES.get(kind_or_lang, ("#5F6D7E", "#424D5A", "BK"))
    dot_svg = ""
    if severity_dot == "错误":
        dot_svg = '<circle cx="13" cy="12.5" r="2.8" fill="#C82829" stroke="#FFFFFF" stroke-width="0.9"/>'
    elif severity_dot == "不合规":
        dot_svg = '<circle cx="13" cy="12.5" r="2.8" fill="#DE7D10" stroke="#FFFFFF" stroke-width="0.9"/>'
    elif severity_dot == "复核":
        dot_svg = '<circle cx="13" cy="12.5" r="2.8" fill="#1E6AA8" stroke="#FFFFFF" stroke-width="0.9"/>'
    elif severity_dot == "已检查":
        dot_svg = '<circle cx="13" cy="12.5" r="2.8" fill="#217E3B" stroke="#FFFFFF" stroke-width="0.9"/>'

    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
        f'<rect x="1" y="2.2" width="12.6" height="11" fill="#FFFFFF" stroke="{border}" stroke-width="0.95"/>'
        f'<rect x="1" y="2.2" width="12.6" height="3.2" fill="{fill}"/>'
        f'<text x="7.3" y="11.1" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" '
        f'font-size="6.1" font-weight="700" fill="{fill}">{tag}</text>'
        f'{dot_svg}'
        '</svg>'
    )
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    dpr = 2.0
    px = max(1, int(round(size * dpr)))
    pm = QPixmap(QSize(px, px))
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0, 0, px, px))
    painter.end()
    pm.setDevicePixelRatio(dpr)
    icon = QIcon()
    icon.addPixmap(pm)
    return icon


# ---------------------------------------------------------------------------
# Application QSS — Flat Docked Industrial Workbench (no rounded SaaS cards)
# ---------------------------------------------------------------------------
APP_QSS = f"""
* {{
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    outline: none;
}}

QMainWindow, QWidget#centralRoot {{
    background-color: {CHROME_BG};
    color: {TEXT};
}}

/* ---- Classic Desktop Menu Bar ---- */
QMenuBar {{
    background-color: {MENUBAR_BG};
    border: none;
    border-bottom: 1px solid {BORDER_LIGHT};
    padding: 1px 4px;
    font-size: 9pt;
    color: {TEXT};
}}

QMenuBar::item {{
    background-color: transparent;
    padding: 3px 8px;
    border: 1px solid transparent;
}}

QMenuBar::item:selected {{
    background-color: {HOVER_BG};
    border: 1px solid {SEL_BORDER};
}}

QMenuBar::item:pressed {{
    background-color: {SEL_BG};
    border: 1px solid {SEL_BORDER};
}}

/* ---- Compact Engineering Toolbar ---- */
QFrame#toolBar {{
    background-color: {TOOLBAR_BG};
    border: none;
    border-bottom: 1px solid {BORDER};
}}

QLabel#tbLabel {{
    color: {TEXT_SECONDARY};
    font-size: 8.75pt;
    padding: 0px 2px 0px 4px;
}}

QLineEdit#pathDisplay {{
    background-color: {SURFACE};
    border: 1px solid {BORDER};
    border-radius: 1px;
    color: {TEXT};
    font-size: 9pt;
    padding: 2px 6px;
    min-height: 20px;
    selection-background-color: {SEL_BG};
    selection-color: {TEXT};
}}

QLineEdit#pathDisplay[empty="true"] {{
    color: {TEXT_MUTED};
}}

QLineEdit#pathDisplay[dragActive="true"] {{
    background-color: {HOVER_BG};
    border: 1px solid {ACCENT};
}}

/* ---- Flat Toolbar & Action Buttons ---- */
QPushButton#tbBtn {{
    background-color: transparent;
    color: {TEXT};
    border: 1px solid transparent;
    border-radius: 2px;
    padding: 3px 8px;
    min-height: 20px;
    font-size: 9pt;
}}

QPushButton#tbBtn:hover {{
    background-color: {HOVER_BG};
    border: 1px solid {SEL_BORDER};
}}

QPushButton#tbBtn:pressed {{
    background-color: {SEL_BG};
    border: 1px solid {ACCENT};
}}

QPushButton#tbBtn:disabled {{
    color: #949DA8;
    border-color: transparent;
}}

QPushButton#tbPrimaryBtn {{
    background-color: {ACCENT};
    color: #FFFFFF;
    border: 1px solid #1E4B78;
    border-radius: 2px;
    padding: 3px 11px;
    min-height: 20px;
    font-size: 9pt;
    font-weight: 600;
}}

QPushButton#tbPrimaryBtn:hover {{
    background-color: {ACCENT_HOVER};
}}

QPushButton#tbPrimaryBtn:pressed {{
    background-color: {ACCENT_PRESSED};
}}

QPushButton#tbPrimaryBtn:disabled {{
    background-color: #D7DCE2;
    border-color: #BCC3CC;
    color: #6E7884;
}}

QPushButton#tbDangerBtn {{
    background-color: {DANGER_BG};
    color: {DANGER};
    border: 1px solid {DANGER_BORDER};
    border-radius: 2px;
    padding: 3px 11px;
    min-height: 20px;
    font-size: 9pt;
    font-weight: 600;
}}

QPushButton#tbDangerBtn:hover {{
    background-color: #F6D8D8;
    border-color: #CC7A7A;
}}

QPushButton#tbDangerBtn:disabled {{
    background-color: #E6E9ED;
    border-color: #C7CDD5;
    color: #88929E;
}}

QPushButton#flatBtn {{
    background-color: #ECEFF3;
    color: {TEXT};
    border: 1px solid {BORDER};
    border-radius: 2px;
    padding: 4px 12px;
    min-height: 20px;
    font-size: 9pt;
}}

QPushButton#flatBtn:hover {{
    background-color: {HOVER_BG};
    border-color: {SEL_BORDER};
}}

QPushButton#flatBtn:pressed {{
    background-color: {SEL_BG};
    border-color: {ACCENT};
}}

QPushButton#flatPrimaryBtn {{
    background-color: {ACCENT};
    color: #FFFFFF;
    border: 1px solid #1E4B78;
    border-radius: 2px;
    padding: 4px 14px;
    min-height: 20px;
    font-size: 9pt;
    font-weight: 600;
}}

QPushButton#flatPrimaryBtn:hover {{
    background-color: {ACCENT_HOVER};
}}

QPushButton#paneIconBtn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 1px;
    padding: 1px;
    min-width: 18px;
    max-width: 18px;
    min-height: 18px;
    max-height: 18px;
}}

QPushButton#paneIconBtn:hover {{
    background-color: #C9D2DC;
    border-color: #A6B2BF;
}}

QPushButton#paneRestoreBtn {{
    background-color: transparent;
    color: {TEXT_SECONDARY};
    border: 1px solid transparent;
    border-radius: 1px;
    padding: 1px 6px;
    font-size: 8.25pt;
}}

QPushButton#paneRestoreBtn:hover {{
    background-color: {HOVER_BG};
    border-color: {SEL_BORDER};
    color: {TEXT};
}}

/* ---- Embedded thin progress bar ---- */
QProgressBar#scanProgress {{
    background-color: #E2E6EB;
    border: none;
    max-height: 2px;
    min-height: 2px;
}}

QProgressBar#scanProgress::chunk {{
    background-color: {ACCENT};
}}

/* ---- Error banner ---- */
QFrame#errorBanner {{
    background-color: {DANGER_BG};
    border: none;
    border-bottom: 1px solid {DANGER_BORDER};
}}

QLabel#errorBannerText {{
    color: {DANGER};
    font-size: 9pt;
}}

/* ---- Structural Docked Panes ---- */
QFrame#dockPane {{
    background-color: {SURFACE};
    border: 1px solid {BORDER};
    border-radius: 0px;
}}

QFrame#paneCaption {{
    background-color: {CHROME_BG};
    border: none;
    border-bottom: 1px solid {BORDER_LIGHT};
}}

QLabel#paneTitle {{
    color: {TEXT};
    font-size: 8.75pt;
    font-weight: 700;
}}

QLabel#paneSubtitle {{
    color: {TEXT_SECONDARY};
    font-size: 8.5pt;
}}

QFrame#treeToolbar {{
    background-color: {SUBBAR_BG};
    border: none;
    border-bottom: 1px solid {GRID_LINE};
}}

/* ---- Classic Sheet Tabs (Document Workspace & Inspector) ---- */
QFrame#tabStrip {{
    background-color: {CHROME_BG};
    border: none;
    border-bottom: 1px solid {BORDER};
}}

QPushButton#docTabBtn {{
    background-color: #E7EBEF;
    color: {TEXT_SECONDARY};
    border: 1px solid {BORDER_LIGHT};
    border-bottom: none;
    border-top: 2px solid transparent;
    border-radius: 0px;
    padding: 3px 13px 3px 13px;
    min-height: 18px;
    font-size: 8.75pt;
    font-weight: 400;
}}

QPushButton#docTabBtn:hover {{
    background-color: #F2F4F7;
    color: {TEXT};
}}

QPushButton#docTabBtn:checked {{
    background-color: {SURFACE};
    color: {TEXT};
    font-weight: 700;
    border: 1px solid {BORDER};
    border-top: 2px solid {ACCENT};
    border-bottom: 1px solid {SURFACE};
    margin-bottom: -1px;
}}

QFrame#inspTabStrip {{
    background-color: #EAECEE;
    border: none;
    border-bottom: 1px solid {BORDER};
}}

QPushButton#inspTabBtn {{
    background-color: transparent;
    color: {TEXT_SECONDARY};
    border: none;
    border-right: 1px solid {BORDER_LIGHT};
    border-top: 2px solid transparent;
    border-radius: 0px;
    padding: 2px 12px 2px 12px;
    min-height: 18px;
    font-size: 8.5pt;
}}

QPushButton#inspTabBtn:hover {{
    background-color: #F4F6F8;
    color: {TEXT};
}}

QPushButton#inspTabBtn:checked {{
    background-color: {SURFACE};
    color: {TEXT};
    font-weight: 700;
    border-top: 2px solid {ACCENT};
    border-bottom: 1px solid {SURFACE};
    margin-bottom: -1px;
}}

/* ---- Compact Filter Strip inside Work Table ---- */
QFrame#filterBar {{
    background-color: {SUBBAR_BG};
    border: none;
    border-bottom: 1px solid {BORDER_LIGHT};
}}

QPushButton#fltBtn {{
    background-color: transparent;
    color: {TEXT};
    border: 1px solid transparent;
    border-radius: 2px;
    padding: 2px 7px;
    min-height: 18px;
    font-size: 8.5pt;
}}

QPushButton#fltBtn:hover {{
    background-color: {HOVER_BG};
    border-color: {SEL_BORDER};
}}

QPushButton#fltBtn:checked {{
    background-color: {SEL_BG};
    border: 1px solid {SEL_BORDER};
    color: #0F172A;
    font-weight: 600;
}}

QLineEdit#searchBox {{
    background-color: {SURFACE};
    color: {TEXT};
    border: 1px solid {BORDER};
    border-radius: 1px;
    padding: 1px 6px 1px 4px;
    min-height: 20px;
    font-size: 8.5pt;
    selection-background-color: {SEL_BG};
    selection-color: {TEXT};
}}

QLineEdit#searchBox:focus {{
    border: 1px solid {ACCENT};
}}

QLabel#filterCount {{
    color: {TEXT_SECONDARY};
    font-size: 8.5pt;
}}

QFrame#activeBlockTag {{
    background-color: {SEL_BG};
    border: 1px solid {SEL_BORDER};
    border-radius: 1px;
}}

QLabel#activeBlockTagText {{
    color: {TEXT};
    font-size: 8.25pt;
    font-weight: 600;
}}

/* ---- Project Tree ---- */
QTreeWidget#projectTree {{
    background-color: {SURFACE};
    border: none;
    color: {TEXT};
    font-size: 8.75pt;
    show-decoration-selected: 1;
}}

QTreeWidget#projectTree::item {{
    height: 22px;
    padding: 0px 4px;
    border: 1px solid transparent;
}}

QTreeWidget#projectTree::item:hover {{
    background-color: {HOVER_BG};
}}

QTreeWidget#projectTree::item:selected {{
    background-color: {SEL_BG};
    color: {TEXT};
    border-top: 1px solid {SEL_BORDER};
    border-bottom: 1px solid {SEL_BORDER};
}}

/* ---- High-Density Engineering Grid ---- */
QTableView {{
    background-color: {SURFACE};
    alternate-background-color: {SURFACE_ALT};
    border: none;
    gridline-color: {GRID_LINE};
    color: {TEXT};
    font-size: 8.75pt;
    selection-background-color: {SEL_BG};
    selection-color: {TEXT};
}}

QHeaderView {{
    background-color: {HEADER_BG};
    border: none;
}}

QHeaderView::section {{
    background-color: {HEADER_BG};
    color: {TEXT};
    font-size: 8.5pt;
    font-weight: 600;
    padding: 4px 8px;
    border: none;
    border-right: 1px solid {BORDER_LIGHT};
    border-bottom: 1px solid {BORDER};
}}

QHeaderView::section:hover {{
    background-color: {HEADER_HOVER};
}}

QHeaderView::up-arrow, QHeaderView::down-arrow {{
    width: 0px;
    height: 0px;
}}

QTableCornerButton::section {{
    background-color: {HEADER_BG};
    border: none;
    border-right: 1px solid {BORDER_LIGHT};
    border-bottom: 1px solid {BORDER};
}}

/* ---- Start / Empty Workbench Panel ---- */
QFrame#emptySheet {{
    background-color: #F5F6F8;
    border: none;
}}

QFrame#emptySheet[dragActive="true"] {{
    background-color: #E7F1FA;
    border: 2px dashed {ACCENT};
}}

QFrame#emptyPanel {{
    background-color: {SURFACE};
    border: 1px solid {BORDER};
    border-radius: 0px;
}}

QFrame#emptyPanelHeader {{
    background-color: #EAEDF1;
    border: none;
    border-bottom: 1px solid {BORDER_LIGHT};
}}

QLabel#emptyHeading {{
    color: {TEXT};
    font-size: 10.5pt;
    font-weight: 700;
}}

QLabel#emptyText {{
    color: {TEXT_SECONDARY};
    font-size: 9pt;
}}

/* ---- Inspector body ---- */
QLabel#inspBadge {{
    font-size: 8.5pt;
    font-weight: 700;
    color: {TEXT};
}}

QLabel#inspCode {{
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: 8.5pt;
    font-weight: 700;
    color: #1F3E5C;
    background-color: #EEF2F6;
    border: 1px solid {BORDER_LIGHT};
    padding: 0px 5px;
}}

QLabel#inspBlock {{
    color: {TEXT};
    font-size: 9pt;
    font-weight: 700;
}}

QLabel#inspMeta {{
    color: {TEXT_SECONDARY};
    font-size: 8.5pt;
}}

QTextEdit#inspBody {{
    background-color: {SURFACE};
    border: 1px solid {GRID_LINE};
    color: {TEXT};
    font-size: 9pt;
    padding: 4px 6px;
    selection-background-color: {SEL_BG};
    selection-color: {TEXT};
}}

QLabel#inspPath {{
    color: {TEXT_MUTED};
    font-size: 8.25pt;
}}

/* ---- Splitters (sharp industrial gray grooves) ---- */
QSplitter::handle {{
    background-color: {SPLITTER_BG};
}}

QSplitter::handle:horizontal {{
    width: 4px;
}}

QSplitter::handle:vertical {{
    height: 4px;
}}

QSplitter::handle:hover {{
    background-color: #AEBDD0;
}}

/* ---- Segmented Status Bar ---- */
QFrame#statusBar {{
    background-color: {STATUSBAR_BG};
    border: none;
    border-top: 1px solid {BORDER};
}}

QLabel#statusMain {{
    color: {TEXT};
    font-size: 8.5pt;
    padding: 0px 6px;
}}

QPushButton#statusSegBtn {{
    background-color: transparent;
    color: {TEXT};
    border: none;
    border-left: 1px solid {BORDER_LIGHT};
    padding: 0px 9px;
    font-size: 8.25pt;
    min-height: 20px;
}}

QPushButton#statusSegBtn:hover {{
    background-color: {HOVER_BG};
}}

QLabel#statusSegLabel {{
    color: {TEXT_SECONDARY};
    border-left: 1px solid {BORDER_LIGHT};
    padding: 0px 9px;
    font-size: 8.25pt;
}}

/* ---- Scrollbars (classic compact desktop style) ---- */
QScrollBar:vertical {{
    background: #F1F3F5;
    width: 13px;
    border-left: 1px solid #E1E5EA;
}}

QScrollBar::handle:vertical {{
    background: #C1C7D0;
    min-height: 26px;
    margin: 2px;
}}

QScrollBar::handle:vertical:hover {{
    background: #9BA4B0;
}}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: transparent;
    height: 0px;
}}

QScrollBar:horizontal {{
    background: #F1F3F5;
    height: 13px;
    border-top: 1px solid #E1E5EA;
}}

QScrollBar::handle:horizontal {{
    background: #C1C7D0;
    min-width: 26px;
    margin: 2px;
}}

QScrollBar::handle:horizontal:hover {{
    background: #9BA4B0;
}}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: transparent;
    width: 0px;
}}

/* ---- Context Menus & Tooltips ---- */
QMenu {{
    background-color: {SURFACE};
    border: 1px solid {BORDER};
    padding: 2px;
    font-size: 9pt;
}}

QMenu::item {{
    padding: 4px 24px 4px 12px;
    color: {TEXT};
}}

QMenu::item:selected {{
    background-color: {SEL_BG};
    color: {TEXT};
}}

QMenu::item:disabled {{
    color: #9AA3AE;
}}

QMenu::separator {{
    height: 1px;
    background-color: {GRID_LINE};
    margin: 3px 4px;
}}

QToolTip {{
    background-color: #FFFDF0;
    color: #181C22;
    border: 1px solid #A8A89A;
    padding: 3px 6px;
    font-size: 8.5pt;
}}
"""
