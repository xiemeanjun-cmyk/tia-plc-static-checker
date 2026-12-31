"""TIA Portal-style industrial workbench PyQt6 UI for offline PLC static audit."""

from __future__ import annotations

import ctypes
import os
import re
import subprocess
import sys
import threading
from collections import defaultdict
from pathlib import Path
from typing import Any

from PyQt6.QtCore import (
    QAbstractTableModel,
    QEvent,
    QModelIndex,
    QObject,
    QPointF,
    QRectF,
    QSize,
    QSortFilterProxyModel,
    Qt,
    QThread,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QAction,
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QKeySequence,
    QPainter,
    QPen,
    QPolygonF,
    QShortcut,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from audit import ScanCancelled, scan
from models import COVERAGE_STATUSES, Coverage, Finding, Report, SEVERITIES
from ui_theme import (
    ACCENT,
    APP_QSS,
    GRID_LINE,
    HOVER_BG,
    SEL_BG,
    SEL_BORDER,
    STATUS_ICON_NAME,
    SURFACE,
    SURFACE_ALT,
    TEXT,
    TEXT_MUTED,
    TEXT_SECONDARY,
    block_badge_icon,
    render_svg_pixmap,
    status_icon,
    svg_icon,
)
from xlsx_export import write_csv, write_xlsx

APP_NAME = "博途程序检查"
APP_VERSION = "v0.5"
WINDOW_TITLE = f"{APP_NAME} {APP_VERSION}"

FINDING_HEADERS = ("级别", "规则", "程序块", "位置", "问题描述")
COVERAGE_HEADERS = ("状态", "语言", "程序块", "版本", "检查说明")

ALL_FILTER = "__ALL__"
SEVERITY_ORDER = {name: i for i, name in enumerate(SEVERITIES)}
COVERAGE_ORDER = {name: i for i, name in enumerate(COVERAGE_STATUSES)}

SORT_KEY_ROLE = Qt.ItemDataRole.UserRole + 1
ROW_OBJECT_ROLE = Qt.ItemDataRole.UserRole + 2
TREE_ACTION_ROLE = Qt.ItemDataRole.UserRole + 3

_KIND_RE = re.compile(r"\[([A-Za-z\u4e00-\u9fa5 ]+?)\d*\]\s*$")


def _resource_root() -> Path:
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))


def _app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _load_app_icon() -> QIcon:
    res = _resource_root()
    for candidate in (res / "assets" / "app_icon.png", res / "app.ico"):
        if candidate.is_file():
            icon = QIcon(str(candidate))
            if not icon.isNull():
                return icon
    return QIcon()


def _reveal_in_explorer(target: Path):
    if sys.platform != "win32":
        return
    try:
        resolved = target.resolve()
        if resolved.is_file():
            subprocess.Popen(["explorer", "/select,", str(resolved)])
        elif resolved.is_dir():
            subprocess.Popen(["explorer", str(resolved)])
        elif resolved.parent.is_dir():
            subprocess.Popen(["explorer", str(resolved.parent)])
    except OSError:
        pass


def _infer_block_kind(block_label: str, language: str) -> str:
    m = _KIND_RE.search(block_label.strip())
    if m:
        kind = m.group(1).strip()
        if kind in {"OB", "FB", "FC", "DB", "实例 DB", "ArrayDB", "UDT", "变量表"}:
            return kind
    lang = (language or "").upper()
    if lang in {"GRAPH", "SCL", "LAD", "FBD", "DB", "UDT"}:
        return lang
    return "BK"


def _worst_severity(sevs: list[str]) -> str:
    for s in ("错误", "不合规", "复核"):
        if s in sevs:
            return s
    return ""


def _vsep() -> QFrame:
    sep = QFrame()
    sep.setFixedSize(1, 18)
    sep.setStyleSheet("background-color: #C7CDD6; border: none;")
    return sep


# ---------------------------------------------------------------------------
# Background scan worker
# ---------------------------------------------------------------------------
class ScanWorker(QObject):
    progress = pyqtSignal(str)
    finished = pyqtSignal(object)  # Report | ScanCancelled | Exception

    def __init__(self, paths: list[str], cancel_event: threading.Event):
        super().__init__()
        self.paths = paths
        self.cancel_event = cancel_event

    def run(self):
        try:
            report = scan(
                self.paths,
                use_openness=False,
                on_progress=self.progress.emit,
                cancel_event=self.cancel_event,
            )
            self.finished.emit(report)
        except ScanCancelled as exc:
            self.finished.emit(exc)
        except BaseException as exc:  # noqa: BLE001
            self.finished.emit(exc)


# ---------------------------------------------------------------------------
# Table models & proxy filtering
# ---------------------------------------------------------------------------
class AuditTableModel(QAbstractTableModel):
    def __init__(self, mode: str, parent: QObject | None = None):
        super().__init__(parent)
        self.mode = mode  # "findings" | "coverage"
        self.headers = FINDING_HEADERS if mode == "findings" else COVERAGE_HEADERS
        self._rows: list[Finding | Coverage] = []

    def set_rows(self, rows: list[Finding | Coverage]):
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def row_item(self, row: int) -> Finding | Coverage | None:
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.headers[section]
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.TextAlignmentRole:
            return int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        item = self._rows[index.row()]
        col = index.column()

        if role == ROW_OBJECT_ROLE:
            return item

        if self.mode == "findings":
            assert isinstance(item, Finding)
            block_label = item.block or Path(item.file).name
            values = (item.severity, item.code, block_label, item.location, item.detail)
            if role == Qt.ItemDataRole.DisplayRole:
                return values[col]
            if role == SORT_KEY_ROLE:
                if col == 0:
                    return (SEVERITY_ORDER.get(item.severity, 99), item.severity)
                return values[col].casefold()
            if role == Qt.ItemDataRole.ToolTipRole and col in (2, 3, 4):
                return values[col]
        else:
            assert isinstance(item, Coverage)
            block_label = item.block or Path(item.file).name
            values = (item.status, item.language, block_label, item.version, item.detail)
            if role == Qt.ItemDataRole.DisplayRole:
                return values[col]
            if role == SORT_KEY_ROLE:
                if col == 0:
                    return (COVERAGE_ORDER.get(item.status, 99), item.status)
                return values[col].casefold()
            if role == Qt.ItemDataRole.ToolTipRole and col in (2, 3, 4):
                return values[col]

        if role == Qt.ItemDataRole.TextAlignmentRole:
            return int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)

        return None


class AuditFilterProxy(QSortFilterProxyModel):
    def __init__(self, mode: str, parent: QObject | None = None):
        super().__init__(parent)
        self.mode = mode
        self.status_filter: str = ALL_FILTER
        self.block_filter: str = ""
        self.keyword: str = ""
        self.setSortRole(SORT_KEY_ROLE)

    def set_filter(self, status_filter: str, keyword: str, block_filter: str = ""):
        self.status_filter = status_filter
        self.keyword = keyword.strip().casefold()
        self.block_filter = block_filter
        self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        src = self.sourceModel()
        if not isinstance(src, AuditTableModel):
            return True
        item = src.row_item(source_row)
        if item is None:
            return False

        if self.block_filter:
            label = item.block or Path(item.file).name
            if label != self.block_filter:
                return False

        if self.mode == "findings":
            assert isinstance(item, Finding)
            if self.status_filter != ALL_FILTER and item.severity != self.status_filter:
                return False
            if self.keyword:
                haystack = (item.severity, item.code, item.block, item.location, item.detail, item.file)
                return any(self.keyword in f.casefold() for f in haystack)
            return True

        assert isinstance(item, Coverage)
        if self.status_filter != ALL_FILTER and item.status != self.status_filter:
            return False
        if self.keyword:
            haystack = (item.status, item.language, item.block, item.version, item.detail, item.file)
            return any(self.keyword in f.casefold() for f in haystack)
        return True

    def lessThan(self, left: QModelIndex, right: QModelIndex) -> bool:
        lv = self.sourceModel().data(left, SORT_KEY_ROLE)
        rv = self.sourceModel().data(right, SORT_KEY_ROLE)
        if isinstance(lv, tuple) and isinstance(rv, tuple):
            return lv < rv
        return str(lv or "") < str(rv or "")


# ---------------------------------------------------------------------------
# Engineering table header & delegates (gridlines, solid status icons)
# ---------------------------------------------------------------------------
class GridHeaderView(QHeaderView):
    def paintSection(self, painter: QPainter, rect, logical_index: int):
        super().paintSection(painter, rect, logical_index)
        if self.isSortIndicatorShown() and self.sortIndicatorSection() == logical_index:
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            cx = rect.right() - 12.0
            cy = rect.center().y() + 0.5
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#3E4954"))
            if self.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder:
                tri = [QPointF(cx - 3.5, cy + 2.0), QPointF(cx, cy - 2.2), QPointF(cx + 3.5, cy + 2.0)]
            else:
                tri = [QPointF(cx - 3.5, cy - 2.0), QPointF(cx, cy + 2.2), QPointF(cx + 3.5, cy - 2.0)]
            painter.drawPolygon(QPolygonF(tri))
            painter.restore()


class GridRowDelegate(QStyledItemDelegate):
    """Crisp dense industrial grid: alternating tint, horizontal+vertical lines, Win32 selection."""

    def _paint_cell_bg(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex):
        hovered = getattr(option.widget, "_hovered_row", -1) if option.widget is not None else -1
        selected = bool(option.state & QStyle.StateFlag.State_Selected)

        if selected:
            bg = QColor(SEL_BG)
        elif index.row() == hovered:
            bg = QColor(HOVER_BG)
        elif index.row() % 2 == 1:
            bg = QColor(SURFACE_ALT)
        else:
            bg = QColor(SURFACE)

        r = option.rect
        painter.fillRect(r, bg)

        # Horizontal & vertical cell gridlines
        if selected:
            painter.setPen(QPen(QColor(SEL_BORDER), 1.0))
            painter.drawLine(r.left(), r.top(), r.right(), r.top())
            painter.drawLine(r.left(), r.bottom(), r.right(), r.bottom())
            painter.setPen(QPen(QColor("#B6D0E8"), 1.0))
            painter.drawLine(r.right(), r.top() + 1, r.right(), r.bottom() - 1)
        else:
            painter.setPen(QPen(QColor(GRID_LINE), 1.0))
            painter.drawLine(r.left(), r.bottom(), r.right(), r.bottom())
            painter.drawLine(r.right(), r.top(), r.right(), r.bottom())


class StatusIconTextDelegate(GridRowDelegate):
    """Classic TIA Portal Compile Output style: solid 13px status glyph + plain text."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex):
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._paint_cell_bg(painter, option, index)

        icon_name = STATUS_ICON_NAME.get(text, "st_unknown")
        pm = render_svg_pixmap(icon_name, size=13, dpr=2.0)
        ix = option.rect.x() + 7
        iy = option.rect.y() + (option.rect.height() - 13) // 2
        painter.drawPixmap(ix, iy, 13, 13, pm)

        font = QFont(option.font)
        font.setPointSizeF(8.75)
        painter.setFont(font)
        painter.setPen(QColor(TEXT))
        t_rect = option.rect.adjusted(25, 0, -4, 0)
        painter.drawText(t_rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text)
        painter.restore()


class MonoCodeDelegate(GridRowDelegate):
    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex):
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")

        painter.save()
        self._paint_cell_bg(painter, option, index)

        font = QFont("Consolas", 8)
        font.setPointSizeF(8.5)
        painter.setFont(font)
        painter.setPen(QColor("#1F3A52"))
        rect = option.rect.adjusted(7, 0, -5, 0)
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text)
        painter.restore()


class GridTextDelegate(GridRowDelegate):
    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex):
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")

        painter.save()
        self._paint_cell_bg(painter, option, index)

        font = QFont(option.font)
        font.setPointSizeF(8.75)
        painter.setFont(font)
        painter.setPen(QColor(TEXT))
        rect = option.rect.adjusted(7, 0, -7, 0)
        fm = QFontMetrics(font)
        elided = fm.elidedText(text, Qt.TextElideMode.ElideRight, max(10, rect.width()))
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), elided)
        painter.restore()


# ---------------------------------------------------------------------------
# Rules help dialog
# ---------------------------------------------------------------------------
class RulesDialog(QDialog):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("支持格式与检查规则说明")
        self.resize(620, 420)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        table = QTableWidget(4, 3)
        table.setHorizontalHeaderLabels(["规则族", "适用对象", "主要检查内容"])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setAlternatingRowColors(True)
        table.verticalHeader().setDefaultSectionSize(38)

        rows = [
            ("PRJ001–PRJ005", "全站跨块 / 调用链", "跨块全局双线圈、普通线圈与置复位混写、背景实例/定时器/边沿重复调用、边沿位复用、未调用孤立块"),
            ("LAD001–LAD006", "LAD / FBD 网络", "块内双线圈、串联正反触点矛盾、串联重复触点、同条件同时置复位、调试常通短接、比较器自身比较"),
            ("SCL001–SCL008", "SCL 源文件与块", "恒真/恒假条件与自比较、除零常量、CASE 标签重叠、Temp 未赋值先读、条件分支内定时器/边沿、浮点判等、FOR 步长/改写、数组越界"),
            ("GR001–GR009", "S7-GRAPH 顺控", "编号重复、缺失节点、缺初始步、不可达步、悬空无结束、空转换/常通短接、串联矛盾/重复、步与转换交替违规、并行分支死锁"),
        ]
        for r, (code, scope, desc) in enumerate(rows):
            c0 = QTableWidgetItem(code)
            c0.setFont(QFont("Consolas", 8))
            table.setItem(r, 0, c0)
            table.setItem(r, 1, QTableWidgetItem(scope))
            c2 = QTableWidgetItem(desc)
            table.setItem(r, 2, c2)
        table.setWordWrap(True)
        table.resizeRowsToContents()
        hdr = table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(table, 1)

        note = QLabel(
            "支持输入：.zap14–.zap21 归档、.ap14–.ap21 原生工程、SimaticML XML、.scl 源文件及目录。\n"
            "加密保护（Know-How）块与普通数据 DB 自动归为「跳过」；免 Openness 直读仅读取磁盘已保存状态。"
        )
        note.setStyleSheet(f"color: {TEXT_SECONDARY}; font-size: 8.5pt;")
        note.setWordWrap(True)
        lay.addWidget(note)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        ok_btn = QPushButton("关闭")
        ok_btn.setObjectName("flatBtn")
        ok_btn.clicked.connect(self.accept)
        btn_row.addWidget(ok_btn)
        lay.addLayout(btn_row)


# ---------------------------------------------------------------------------
# Main window — TIA Portal-style docked workbench
# ---------------------------------------------------------------------------
class AuditWindow(QMainWindow):
    def __init__(self, initial_paths: list[str] | None = None):
        super().__init__()
        self.paths: list[str] = []
        self.report: Report | None = None
        self.active_tab: int = 0  # 0=findings, 1=coverage
        self.active_insp_tab: int = 0  # 0=info, 1=summary
        self.active_finding_filter: str = ALL_FILTER
        self.active_coverage_filter: str = ALL_FILTER
        self.active_block_filter: str = ""
        self.selected_source_path: str = ""
        self.worker_thread: QThread | None = None
        self.worker: ScanWorker | None = None
        self.cancel_event: threading.Event | None = None
        self.is_scanning: bool = False

        self.setWindowTitle(WINDOW_TITLE)
        self.setWindowIcon(_load_app_icon())
        self.setAcceptDrops(True)
        self.resize(1260, 780)
        self.setMinimumSize(940, 600)

        self._build_menus()
        self._build_ui()
        self._bind_shortcuts()
        self._sync_sample_availability()
        self._populate_empty_tree()

        if initial_paths:
            valid = [str(Path(p).resolve()) for p in initial_paths if Path(p).exists()]
            if valid:
                self.set_paths(valid, auto_scan=True)

    # ---- Menus ----
    def _build_menus(self):
        mb = self.menuBar()

        m_file = mb.addMenu("文件(&F)")
        self.act_open_file = QAction("打开文件…", self)
        self.act_open_file.setShortcut("Ctrl+O")
        self.act_open_file.triggered.connect(self.select_files)
        m_file.addAction(self.act_open_file)

        self.act_open_dir = QAction("打开目录…", self)
        self.act_open_dir.setShortcut("Ctrl+Shift+O")
        self.act_open_dir.triggered.connect(self.select_folder)
        m_file.addAction(self.act_open_dir)

        self.act_run_sample = QAction("运行示例检查", self)
        self.act_run_sample.triggered.connect(self._run_sample)
        m_file.addAction(self.act_run_sample)

        m_file.addSeparator()

        self.act_export = QAction("导出报告…", self)
        self.act_export.setShortcut("Ctrl+S")
        self.act_export.setEnabled(False)
        self.act_export.triggered.connect(self.export_report)
        m_file.addAction(self.act_export)

        m_file.addSeparator()

        act_quit = QAction("退出", self)
        act_quit.setShortcut("Alt+F4")
        act_quit.triggered.connect(self.close)
        m_file.addAction(act_quit)

        m_scan = mb.addMenu("检查(&C)")
        self.act_start_scan = QAction("开始检查", self)
        self.act_start_scan.setShortcut("F5")
        self.act_start_scan.setEnabled(False)
        self.act_start_scan.triggered.connect(self.start_scan)
        m_scan.addAction(self.act_start_scan)

        self.act_stop_scan = QAction("停止检查", self)
        self.act_stop_scan.setShortcut("Shift+F5")
        self.act_stop_scan.setEnabled(False)
        self.act_stop_scan.triggered.connect(self.stop_scan)
        m_scan.addAction(self.act_stop_scan)

        m_scan.addSeparator()

        self.act_reset_flt = QAction("重置筛选条件", self)
        self.act_reset_flt.setShortcut("Esc")
        self.act_reset_flt.triggered.connect(self.reset_filters)
        m_scan.addAction(self.act_reset_flt)

        m_view = mb.addMenu("视图(&V)")
        act_v_findings = QAction("问题明细", self)
        act_v_findings.setShortcut("Ctrl+1")
        act_v_findings.triggered.connect(lambda: self._goto_tab(0))
        m_view.addAction(act_v_findings)

        act_v_coverage = QAction("检查范围", self)
        act_v_coverage.setShortcut("Ctrl+2")
        act_v_coverage.triggered.connect(lambda: self._goto_tab(1))
        m_view.addAction(act_v_coverage)

        m_view.addSeparator()

        self.act_toggle_tree = QAction("项目树", self)
        self.act_toggle_tree.setCheckable(True)
        self.act_toggle_tree.setChecked(True)
        self.act_toggle_tree.toggled.connect(self._set_tree_visible)
        m_view.addAction(self.act_toggle_tree)

        self.act_toggle_insp = QAction("巡视窗口", self)
        self.act_toggle_insp.setCheckable(True)
        self.act_toggle_insp.setChecked(True)
        self.act_toggle_insp.toggled.connect(self._set_insp_visible)
        m_view.addAction(self.act_toggle_insp)

        m_help = mb.addMenu("帮助(&H)")
        act_rules = QAction("支持格式与规则说明", self)
        act_rules.triggered.connect(lambda: RulesDialog(self).exec())
        m_help.addAction(act_rules)

        act_about = QAction(f"关于 {APP_NAME}", self)
        act_about.triggered.connect(self._show_about)
        m_help.addAction(act_about)

    # ---- Layout construction ----
    def _build_ui(self):
        root = QWidget()
        root.setObjectName("centralRoot")
        self.setCentralWidget(root)

        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 1. Flat engineering toolbar + embedded 2px progress bar
        outer.addWidget(self._build_toolbar())

        # 2. Inline error banner (hidden by default)
        self.error_banner = self._build_error_banner()
        self.error_banner.hide()
        outer.addWidget(self.error_banner)

        # 3. Main edge-to-edge 3-pane docked splitter
        dock_wrap = QWidget()
        dw_lay = QVBoxLayout(dock_wrap)
        dw_lay.setContentsMargins(3, 3, 3, 3)
        dw_lay.setSpacing(0)

        self.main_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_splitter.setChildrenCollapsible(False)

        self.tree_pane = self._build_project_tree_pane()
        self.main_splitter.addWidget(self.tree_pane)

        self.work_splitter = QSplitter(Qt.Orientation.Vertical)
        self.work_splitter.setChildrenCollapsible(False)
        self.work_splitter.addWidget(self._build_workspace_pane())
        self.insp_pane = self._build_inspector_pane()
        self.work_splitter.addWidget(self.insp_pane)
        self.work_splitter.setStretchFactor(0, 4)
        self.work_splitter.setStretchFactor(1, 1)
        self.work_splitter.setSizes([495, 166])

        self.main_splitter.addWidget(self.work_splitter)
        self.main_splitter.setStretchFactor(0, 0)
        self.main_splitter.setStretchFactor(1, 1)
        self.main_splitter.setSizes([272, 980])

        dw_lay.addWidget(self.main_splitter, 1)
        outer.addWidget(dock_wrap, 1)

        # 4. Segmented desktop status bar
        outer.addWidget(self._build_status_bar())

    def _build_toolbar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("toolBar")
        v = QVBoxLayout(bar)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        row = QHBoxLayout()
        row.setContentsMargins(6, 4, 8, 4)
        row.setSpacing(4)

        self.select_file_btn = QPushButton(" 打开文件")
        self.select_file_btn.setObjectName("tbBtn")
        self.select_file_btn.setIcon(svg_icon("tb_file", 15))
        self.select_file_btn.setIconSize(QSize(15, 15))
        self.select_file_btn.setToolTip("打开 .zap* / .ap* / XML / SCL 文件 (Ctrl+O)")
        self.select_file_btn.clicked.connect(self.select_files)
        row.addWidget(self.select_file_btn)

        self.select_dir_btn = QPushButton(" 打开目录")
        self.select_dir_btn.setObjectName("tbBtn")
        self.select_dir_btn.setIcon(svg_icon("tb_folder", 15))
        self.select_dir_btn.setIconSize(QSize(15, 15))
        self.select_dir_btn.setToolTip("选择工程目录或导出目录 (Ctrl+Shift+O)")
        self.select_dir_btn.clicked.connect(self.select_folder)
        row.addWidget(self.select_dir_btn)

        row.addSpacing(2)
        row.addWidget(_vsep())
        row.addSpacing(2)

        self.action_btn = QPushButton(" 开始检查")
        self.action_btn.setObjectName("tbPrimaryBtn")
        self.action_btn.setIcon(svg_icon("tb_run_muted", 12))
        self.action_btn.setIconSize(QSize(12, 12))
        self.action_btn.setEnabled(False)
        self.action_btn.setToolTip("运行离线静态检查 (F5)")
        self.action_btn.clicked.connect(self._on_primary_action)
        row.addWidget(self.action_btn)

        row.addSpacing(2)
        row.addWidget(_vsep())
        row.addSpacing(2)

        self.export_btn = QPushButton(" 导出报告")
        self.export_btn.setObjectName("tbBtn")
        self.export_btn.setIcon(svg_icon("tb_export", 15))
        self.export_btn.setIconSize(QSize(15, 15))
        self.export_btn.setEnabled(False)
        self.export_btn.setToolTip("导出为原生极简 Excel (.xlsx) 或 CSV (Ctrl+S)")
        self.export_btn.clicked.connect(self.export_report)
        row.addWidget(self.export_btn)

        row.addSpacing(4)
        row.addWidget(_vsep())
        row.addSpacing(4)

        lbl = QLabel("输入路径:")
        lbl.setObjectName("tbLabel")
        row.addWidget(lbl)

        self.path_edit = QLineEdit()
        self.path_edit.setObjectName("pathDisplay")
        self.path_edit.setReadOnly(True)
        self.path_edit.setProperty("empty", True)
        self.path_edit.setProperty("dragActive", False)
        self.path_edit.setPlaceholderText("未选择文件 — 可点击「打开文件 / 打开目录」或直接拖入窗口")
        row.addWidget(self.path_edit, 1)

        v.addLayout(row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("scanProgress")
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setRange(0, 0)
        self.progress_bar.hide()
        v.addWidget(self.progress_bar)
        return bar

    def _build_error_banner(self) -> QFrame:
        banner = QFrame()
        banner.setObjectName("errorBanner")
        lay = QHBoxLayout(banner)
        lay.setContentsMargins(10, 5, 8, 5)
        lay.setSpacing(6)

        ico = QLabel()
        ico.setPixmap(render_svg_pixmap("st_error", 14))
        ico.setFixedSize(16, 16)
        lay.addWidget(ico)

        self.error_label = QLabel("")
        self.error_label.setObjectName("errorBannerText")
        self.error_label.setWordWrap(True)
        lay.addWidget(self.error_label, 1)

        close_btn = QPushButton("关闭")
        close_btn.setObjectName("tbBtn")
        close_btn.clicked.connect(banner.hide)
        lay.addWidget(close_btn)
        return banner

    def _build_project_tree_pane(self) -> QFrame:
        pane = QFrame()
        pane.setObjectName("dockPane")
        pane.setMinimumWidth(175)
        lay = QVBoxLayout(pane)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # Caption bar
        cap = QFrame()
        cap.setObjectName("paneCaption")
        cap.setFixedHeight(24)
        cl = QHBoxLayout(cap)
        cl.setContentsMargins(8, 0, 4, 0)
        cl.setSpacing(4)
        title = QLabel("项目树")
        title.setObjectName("paneTitle")
        cl.addWidget(title)
        cl.addStretch(1)
        close_btn = QPushButton()
        close_btn.setObjectName("paneIconBtn")
        close_btn.setIcon(svg_icon("tb_close", 11))
        close_btn.setIconSize(QSize(11, 11))
        close_btn.setToolTip("隐藏项目树")
        close_btn.clicked.connect(lambda: self.act_toggle_tree.setChecked(False))
        cl.addWidget(close_btn)
        lay.addWidget(cap)

        # Mini tree toolbar
        tbar = QFrame()
        tbar.setObjectName("treeToolbar")
        tbar.setFixedHeight(24)
        tl = QHBoxLayout(tbar)
        tl.setContentsMargins(4, 1, 4, 1)
        tl.setSpacing(2)

        btn_exp = QPushButton()
        btn_exp.setObjectName("paneIconBtn")
        btn_exp.setIcon(svg_icon("tb_expand", 13))
        btn_exp.setIconSize(QSize(13, 13))
        btn_exp.setToolTip("全部展开")
        btn_exp.clicked.connect(lambda: self.project_tree.expandAll())
        tl.addWidget(btn_exp)

        btn_col = QPushButton()
        btn_col.setObjectName("paneIconBtn")
        btn_col.setIcon(svg_icon("tb_collapse", 13))
        btn_col.setIconSize(QSize(13, 13))
        btn_col.setToolTip("折叠子节点")
        btn_col.clicked.connect(self._collapse_tree_children)
        tl.addWidget(btn_col)

        tl.addStretch(1)
        lay.addWidget(tbar)

        # Tree widget
        self.project_tree = QTreeWidget()
        self.project_tree.setObjectName("projectTree")
        self.project_tree.setHeaderHidden(True)
        self.project_tree.setIndentation(13)
        self.project_tree.setIconSize(QSize(16, 16))
        self.project_tree.setAnimated(False)
        self.project_tree.setUniformRowHeights(True)
        self.project_tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.project_tree.itemClicked.connect(self._on_tree_item_clicked)
        lay.addWidget(self.project_tree, 1)

        return pane

    def _build_workspace_pane(self) -> QFrame:
        pane = QFrame()
        pane.setObjectName("dockPane")
        lay = QVBoxLayout(pane)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # Classic sheet tab strip
        strip = QFrame()
        strip.setObjectName("tabStrip")
        strip.setFixedHeight(27)
        sl = QHBoxLayout(strip)
        sl.setContentsMargins(4, 3, 4, 0)
        sl.setSpacing(2)

        self.tab_group = QButtonGroup(self)
        self.tab_group.setExclusive(True)

        self.tab_findings_btn = QPushButton("问题明细 (0)")
        self.tab_findings_btn.setObjectName("docTabBtn")
        self.tab_findings_btn.setCheckable(True)
        self.tab_findings_btn.setChecked(True)
        self.tab_group.addButton(self.tab_findings_btn, 0)
        sl.addWidget(self.tab_findings_btn)

        self.tab_coverage_btn = QPushButton("检查范围 (0)")
        self.tab_coverage_btn.setObjectName("docTabBtn")
        self.tab_coverage_btn.setCheckable(True)
        self.tab_group.addButton(self.tab_coverage_btn, 1)
        sl.addWidget(self.tab_coverage_btn)

        self.tab_group.idClicked.connect(self._switch_tab)

        sl.addStretch(1)

        # Compact restore buttons shown only when docked panes are hidden
        self.restore_tree_btn = QPushButton("项目树")
        self.restore_tree_btn.setObjectName("paneRestoreBtn")
        self.restore_tree_btn.setIcon(svg_icon("tb_tree", 13))
        self.restore_tree_btn.setIconSize(QSize(13, 13))
        self.restore_tree_btn.setToolTip("显示项目树")
        self.restore_tree_btn.clicked.connect(lambda: self.act_toggle_tree.setChecked(True))
        self.restore_tree_btn.hide()
        sl.addWidget(self.restore_tree_btn)

        self.restore_insp_btn = QPushButton("巡视窗口")
        self.restore_insp_btn.setObjectName("paneRestoreBtn")
        self.restore_insp_btn.setIcon(svg_icon("tb_inspector", 13))
        self.restore_insp_btn.setIconSize(QSize(13, 13))
        self.restore_insp_btn.setToolTip("显示巡视窗口")
        self.restore_insp_btn.clicked.connect(lambda: self.act_toggle_insp.setChecked(True))
        self.restore_insp_btn.hide()
        sl.addWidget(self.restore_insp_btn)

        lay.addWidget(strip)

        # Work area stage: 0 = Start sheet, 1 = Results grid
        self.stage = QStackedWidget()
        self.stage.addWidget(self._build_empty_sheet())
        self.stage.addWidget(self._build_results_view())
        lay.addWidget(self.stage, 1)

        return pane

    def _build_empty_sheet(self) -> QFrame:
        sheet = QFrame()
        sheet.setObjectName("emptySheet")
        sheet.setProperty("dragActive", False)
        self.empty_sheet = sheet

        outer = QVBoxLayout(sheet)
        outer.setContentsMargins(28, 28, 28, 28)
        outer.setAlignment(Qt.AlignmentFlag.AlignCenter)

        panel = QFrame()
        panel.setObjectName("emptyPanel")
        panel.setMaximumWidth(620)
        panel.setMinimumWidth(480)
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(0)

        head = QFrame()
        head.setObjectName("emptyPanelHeader")
        head.setFixedHeight(28)
        hl = QHBoxLayout(head)
        hl.setContentsMargins(12, 0, 12, 0)
        hl.setSpacing(6)
        h_ico = QLabel()
        h_ico.setPixmap(render_svg_pixmap("project_root", 15))
        hl.addWidget(h_ico)
        h_txt = QLabel("离线静态检查 — 开始")
        h_txt.setObjectName("paneTitle")
        hl.addWidget(h_txt)
        hl.addStretch(1)
        pl.addWidget(head)

        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(18, 16, 18, 16)
        bl.setSpacing(12)

        heading = QLabel("未加载检查对象")
        heading.setObjectName("emptyHeading")
        bl.addWidget(heading)

        desc = QLabel(
            "请使用工具栏打开文件或目录，或直接将 .zap* 归档、.ap* 工程、SimaticML XML / .scl 源文件拖入本窗口。\n"
            "工具默认采用免 Openness 直读引擎，无需启动博途或安装对应版本 Openness 组件。"
        )
        desc.setObjectName("emptyText")
        desc.setWordWrap(True)
        bl.addWidget(desc)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)

        b_file = QPushButton(" 打开文件…")
        b_file.setObjectName("flatPrimaryBtn")
        b_file.setIcon(svg_icon("tb_run_white", 11))
        b_file.setIconSize(QSize(11, 11))
        b_file.clicked.connect(self.select_files)
        btn_row.addWidget(b_file)

        b_dir = QPushButton(" 打开目录…")
        b_dir.setObjectName("flatBtn")
        b_dir.setIcon(svg_icon("tb_folder", 14))
        b_dir.setIconSize(QSize(14, 14))
        b_dir.clicked.connect(self.select_folder)
        btn_row.addWidget(b_dir)

        self.sample_btn = QPushButton(" 运行示例")
        self.sample_btn.setObjectName("flatBtn")
        self.sample_btn.setIcon(svg_icon("tb_sample", 14))
        self.sample_btn.setIconSize(QSize(14, 14))
        self.sample_btn.clicked.connect(self._run_sample)
        btn_row.addWidget(self.sample_btn)

        btn_row.addStretch(1)
        bl.addLayout(btn_row)

        # Compact real engineering reference table
        ref = QTableWidget(4, 2)
        ref.setHorizontalHeaderLabels(["规则族", "检查范围"])
        ref.verticalHeader().setVisible(False)
        ref.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        ref.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        ref.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        ref.setAlternatingRowColors(True)
        ref.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        ref.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        ref.horizontalHeader().setFixedHeight(25)
        ref.verticalHeader().setDefaultSectionSize(24)
        ref.setFixedHeight(25 + 4 * 24 + 4)
        ref.setStyleSheet(f"QTableWidget {{ border: 1px solid {GRID_LINE}; gridline-color: {GRID_LINE}; font-size: 8.5pt; }}")

        items = [
            ("PRJ001–PRJ005", "跨块双线圈、置复位混写、背景实例与边沿位复用、孤立块"),
            ("LAD001–LAD006", "块内双线圈、串联正反矛盾/重复触点、常通短接、比较器自比"),
            ("SCL001–SCL008", "恒真假条件、除零、CASE 重叠、Temp 未赋先读、数组越界"),
            ("GR001–GR009", "S7-GRAPH 编号冲突、缺初始步、不可达步、并行分支死锁"),
        ]
        for r, (c0, c1) in enumerate(items):
            it0 = QTableWidgetItem(c0)
            it0.setFont(QFont("Consolas", 8))
            ref.setItem(r, 0, it0)
            ref.setItem(r, 1, QTableWidgetItem(c1))
        ref.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        ref.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        bl.addWidget(ref)

        foot_note = QLabel("提示：直读 .ap* 工程仅读取磁盘最后保存内容；导出报告支持原生极简 .xlsx / .csv。")
        foot_note.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 8.25pt;")
        bl.addWidget(foot_note)

        pl.addWidget(body)
        outer.addWidget(panel)
        return sheet

    def _build_results_view(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # Compact inline filter toolbar (TIA Compile Output strip style)
        fbar = QFrame()
        fbar.setObjectName("filterBar")
        fbar.setFixedHeight(30)
        fl = QHBoxLayout(fbar)
        fl.setContentsMargins(6, 2, 8, 2)
        fl.setSpacing(4)

        self.chip_container = QWidget()
        self.chip_layout = QHBoxLayout(self.chip_container)
        self.chip_layout.setContentsMargins(0, 0, 0, 0)
        self.chip_layout.setSpacing(3)
        self.chip_group = QButtonGroup(self)
        self.chip_group.setExclusive(True)
        self.chip_buttons: dict[str, QPushButton] = {}
        self.chip_group.buttonClicked.connect(self._on_chip_clicked)
        fl.addWidget(self.chip_container)

        # Active Project Tree block scope indicator
        self.block_tag = QFrame()
        self.block_tag.setObjectName("activeBlockTag")
        self.block_tag.setFixedHeight(22)
        btl = QHBoxLayout(self.block_tag)
        btl.setContentsMargins(6, 0, 2, 0)
        btl.setSpacing(3)
        self.block_tag_lbl = QLabel("")
        self.block_tag_lbl.setObjectName("activeBlockTagText")
        btl.addWidget(self.block_tag_lbl)
        bt_close = QPushButton()
        bt_close.setObjectName("paneIconBtn")
        bt_close.setIcon(svg_icon("tb_close", 10))
        bt_close.setIconSize(QSize(10, 10))
        bt_close.setFixedSize(16, 16)
        bt_close.setToolTip("清除块定位筛选")
        bt_close.clicked.connect(self._clear_block_filter)
        btl.addWidget(bt_close)
        self.block_tag.hide()
        fl.addWidget(self.block_tag)

        fl.addSpacing(2)
        fl.addWidget(_vsep())
        fl.addSpacing(2)

        f_lbl = QLabel("筛选:")
        f_lbl.setStyleSheet(f"color: {TEXT_SECONDARY}; font-size: 8.5pt;")
        fl.addWidget(f_lbl)

        self.search_input = QLineEdit()
        self.search_input.setObjectName("searchBox")
        self.search_input.setPlaceholderText("搜索关键字…")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setMinimumWidth(135)
        self.search_input.setMaximumWidth(210)
        self.search_input.addAction(svg_icon("tb_search", 12), QLineEdit.ActionPosition.LeadingPosition)
        self.search_input.textChanged.connect(self._apply_filters)
        fl.addWidget(self.search_input)

        self.reset_filter_btn = QPushButton("重置")
        self.reset_filter_btn.setObjectName("tbBtn")
        self.reset_filter_btn.setIcon(svg_icon("tb_reset", 12))
        self.reset_filter_btn.setIconSize(QSize(12, 12))
        self.reset_filter_btn.clicked.connect(self.reset_filters)
        self.reset_filter_btn.hide()
        fl.addWidget(self.reset_filter_btn)

        fl.addStretch(1)

        self.filter_count_lbl = QLabel("")
        self.filter_count_lbl.setObjectName("filterCount")
        fl.addWidget(self.filter_count_lbl)

        lay.addWidget(fbar)

        # Grid stack
        self.table_stack = QStackedWidget()

        self.findings_model = AuditTableModel("findings", self)
        self.findings_proxy = AuditFilterProxy("findings", self)
        self.findings_proxy.setSourceModel(self.findings_model)
        self.findings_view = self._create_table(self.findings_proxy, is_findings=True)

        self.coverage_model = AuditTableModel("coverage", self)
        self.coverage_proxy = AuditFilterProxy("coverage", self)
        self.coverage_proxy.setSourceModel(self.coverage_model)
        self.coverage_view = self._create_table(self.coverage_proxy, is_findings=False)

        self.table_empty_panel = self._build_table_empty_panel()

        self.table_stack.addWidget(self.findings_view)      # 0
        self.table_stack.addWidget(self.coverage_view)      # 1
        self.table_stack.addWidget(self.table_empty_panel)  # 2
        lay.addWidget(self.table_stack, 1)
        return page

    def _create_table(self, proxy: AuditFilterProxy, is_findings: bool) -> QTableView:
        table = QTableView()
        table.setModel(proxy)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)  # Drawn pixel-clean inside GridRowDelegate
        table.setWordWrap(False)
        table.setMouseTracking(True)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(26)
        table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        table.setTextElideMode(Qt.TextElideMode.ElideRight)

        hdr = GridHeaderView(Qt.Orientation.Horizontal, table)
        table.setHorizontalHeader(hdr)
        hdr.setHighlightSections(False)
        hdr.setDefaultAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        hdr.setStretchLastSection(True)
        hdr.setSectionsClickable(True)
        hdr.setSortIndicatorShown(True)
        hdr.setFixedHeight(25)

        table.setItemDelegate(GridTextDelegate(table))
        table.setItemDelegateForColumn(0, StatusIconTextDelegate(table))
        if is_findings:
            table.setItemDelegateForColumn(1, MonoCodeDelegate(table))

        widths = (76, 68, 200, 148) if is_findings else (90, 62, 220, 110)
        for idx, w in enumerate(widths):
            hdr.setSectionResizeMode(idx, QHeaderView.ResizeMode.Interactive)
            table.setColumnWidth(idx, w)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        hdr.setMinimumSectionSize(56)

        table.setSortingEnabled(True)
        table.sortByColumn(0, Qt.SortOrder.AscendingOrder)

        table.selectionModel().selectionChanged.connect(lambda *_: self._refresh_inspector())
        table.customContextMenuRequested.connect(lambda pos, t=table: self._show_context_menu(t, pos))
        table.doubleClicked.connect(lambda _: self._copy_selected_row())
        table._hovered_row = -1  # type: ignore[attr-defined]
        table.entered.connect(lambda idx, t=table: self._set_hovered_row(t, idx.row()))
        table.viewport().installEventFilter(self)
        table.installEventFilter(self)
        return table

    def _set_hovered_row(self, table: QTableView, row: int):
        if getattr(table, "_hovered_row", -1) != row:
            table._hovered_row = row  # type: ignore[attr-defined]
            table.viewport().update()

    def _build_table_empty_panel(self) -> QWidget:
        panel = QWidget()
        panel.setStyleSheet(f"background-color: {SURFACE};")
        lay = QVBoxLayout(panel)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.setSpacing(6)

        self.table_empty_icon = QLabel()
        self.table_empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.table_empty_icon)

        self.table_empty_title = QLabel("没有匹配的记录")
        self.table_empty_title.setStyleSheet(f"color: {TEXT}; font-size: 9.5pt; font-weight: 700;")
        self.table_empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.table_empty_title)

        self.table_empty_desc = QLabel("")
        self.table_empty_desc.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 8.5pt;")
        self.table_empty_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.table_empty_desc)

        self.table_empty_btn = QPushButton("重置筛选条件")
        self.table_empty_btn.setObjectName("flatBtn")
        self.table_empty_btn.clicked.connect(self.reset_filters)
        lay.addWidget(self.table_empty_btn, 0, Qt.AlignmentFlag.AlignCenter)
        return panel

    def _build_inspector_pane(self) -> QFrame:
        pane = QFrame()
        pane.setObjectName("dockPane")
        pane.setMinimumHeight(150)
        lay = QVBoxLayout(pane)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # Caption bar (TIA Portal "巡视窗口")
        cap = QFrame()
        cap.setObjectName("paneCaption")
        cap.setFixedHeight(23)
        cl = QHBoxLayout(cap)
        cl.setContentsMargins(8, 0, 4, 0)
        cl.setSpacing(6)
        title = QLabel("巡视窗口")
        title.setObjectName("paneTitle")
        cl.addWidget(title)
        self.insp_caption_sub = QLabel("")
        self.insp_caption_sub.setObjectName("paneSubtitle")
        cl.addWidget(self.insp_caption_sub)
        cl.addStretch(1)
        close_btn = QPushButton()
        close_btn.setObjectName("paneIconBtn")
        close_btn.setIcon(svg_icon("tb_close", 11))
        close_btn.setIconSize(QSize(11, 11))
        close_btn.setToolTip("隐藏巡视窗口")
        close_btn.clicked.connect(lambda: self.act_toggle_insp.setChecked(False))
        cl.addWidget(close_btn)
        lay.addWidget(cap)

        # Inspector tabs strip
        tstrip = QFrame()
        tstrip.setObjectName("inspTabStrip")
        tstrip.setFixedHeight(23)
        tl = QHBoxLayout(tstrip)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(0)
        self.insp_tab_group = QButtonGroup(self)
        self.insp_tab_group.setExclusive(True)

        self.insp_tab_info = QPushButton("信息")
        self.insp_tab_info.setObjectName("inspTabBtn")
        self.insp_tab_info.setCheckable(True)
        self.insp_tab_info.setChecked(True)
        self.insp_tab_group.addButton(self.insp_tab_info, 0)
        tl.addWidget(self.insp_tab_info)

        self.insp_tab_summary = QPushButton("检查概况")
        self.insp_tab_summary.setObjectName("inspTabBtn")
        self.insp_tab_summary.setCheckable(True)
        self.insp_tab_group.addButton(self.insp_tab_summary, 1)
        tl.addWidget(self.insp_tab_summary)

        self.insp_tab_group.idClicked.connect(self._switch_insp_tab)
        tl.addStretch(1)
        lay.addWidget(tstrip)

        # Inspector content stack
        self.insp_stack = QStackedWidget()

        # Tab 0: 信息
        info_page = QWidget()
        il = QVBoxLayout(info_page)
        il.setContentsMargins(9, 4, 8, 4)
        il.setSpacing(3)

        head = QHBoxLayout()
        head.setSpacing(6)
        self.detail_icon = QLabel()
        self.detail_icon.setFixedSize(15, 15)
        self.detail_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.detail_icon.hide()
        head.addWidget(self.detail_icon, 0, Qt.AlignmentFlag.AlignVCenter)

        self.detail_status = QLabel("")
        self.detail_status.setObjectName("inspBadge")
        self.detail_status.hide()
        head.addWidget(self.detail_status, 0, Qt.AlignmentFlag.AlignVCenter)

        self.detail_code = QLabel("")
        self.detail_code.setObjectName("inspCode")
        self.detail_code.setFixedHeight(20)
        self.detail_code.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.detail_code.hide()
        head.addWidget(self.detail_code, 0, Qt.AlignmentFlag.AlignVCenter)

        self.detail_block = QLabel("未选中记录")
        self.detail_block.setObjectName("inspBlock")
        self.detail_block.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        head.addWidget(self.detail_block, 0, Qt.AlignmentFlag.AlignVCenter)

        self.detail_meta = QLabel("")
        self.detail_meta.setObjectName("inspMeta")
        head.addWidget(self.detail_meta, 0, Qt.AlignmentFlag.AlignVCenter)

        head.addStretch(1)

        self.open_dir_btn = QPushButton(" 打开目录")
        self.open_dir_btn.setObjectName("tbBtn")
        self.open_dir_btn.setIcon(svg_icon("tb_reveal", 13))
        self.open_dir_btn.setIconSize(QSize(13, 13))
        self.open_dir_btn.setFixedHeight(22)
        self.open_dir_btn.clicked.connect(self._open_selected_dir)
        self.open_dir_btn.hide()
        head.addWidget(self.open_dir_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.copy_detail_btn = QPushButton(" 复制行")
        self.copy_detail_btn.setObjectName("tbBtn")
        self.copy_detail_btn.setIcon(svg_icon("tb_copy", 13))
        self.copy_detail_btn.setIconSize(QSize(13, 13))
        self.copy_detail_btn.setFixedHeight(22)
        self.copy_detail_btn.clicked.connect(self._copy_selected_row)
        self.copy_detail_btn.hide()
        head.addWidget(self.copy_detail_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        il.addLayout(head)

        self.detail_body = QTextEdit()
        self.detail_body.setObjectName("inspBody")
        self.detail_body.setReadOnly(True)
        self.detail_body.setMinimumHeight(46)
        self.detail_body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.detail_body.setPlainText("在上方表格选中任意一行后，在此查看完整程序块、位置、排查说明及源文件位置。")
        il.addWidget(self.detail_body, 1)

        self.detail_path = QLabel("")
        self.detail_path.setObjectName("inspPath")
        self.detail_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.detail_path.hide()
        il.addWidget(self.detail_path)

        self.insp_stack.addWidget(info_page)

        # Tab 1: 检查概况 property grid
        sum_page = QWidget()
        spl = QVBoxLayout(sum_page)
        spl.setContentsMargins(0, 0, 0, 0)
        self.summary_table = QTableWidget(0, 2)
        self.summary_table.setHorizontalHeaderLabels(["属性", "值"])
        self.summary_table.verticalHeader().setVisible(False)
        self.summary_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.summary_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.summary_table.setAlternatingRowColors(True)
        self.summary_table.verticalHeader().setDefaultSectionSize(20)
        self.summary_table.horizontalHeader().setFixedHeight(21)
        self.summary_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.summary_table.setColumnWidth(0, 140)
        self.summary_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.summary_table.setStyleSheet(f"QTableWidget {{ border: none; gridline-color: {GRID_LINE}; font-size: 8.5pt; }}")
        spl.addWidget(self.summary_table)
        self.insp_stack.addWidget(sum_page)

        lay.addWidget(self.insp_stack, 1)
        return pane

    def _build_status_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("statusBar")
        bar.setFixedHeight(24)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(2, 0, 0, 0)
        lay.setSpacing(0)

        self.status_label = QLabel("就绪")
        self.status_label.setObjectName("statusMain")
        lay.addWidget(self.status_label, 1)

        self.sb_err_btn = QPushButton(" 错误: 0")
        self.sb_err_btn.setObjectName("statusSegBtn")
        self.sb_err_btn.setIcon(status_icon("错误", 12))
        self.sb_err_btn.setIconSize(QSize(12, 12))
        self.sb_err_btn.setToolTip("点击筛选「错误」")
        self.sb_err_btn.clicked.connect(lambda: self._quick_filter_finding("错误"))
        self.sb_err_btn.hide()
        lay.addWidget(self.sb_err_btn)

        self.sb_warn_btn = QPushButton(" 不合规: 0")
        self.sb_warn_btn.setObjectName("statusSegBtn")
        self.sb_warn_btn.setIcon(status_icon("不合规", 12))
        self.sb_warn_btn.setIconSize(QSize(12, 12))
        self.sb_warn_btn.setToolTip("点击筛选「不合规」")
        self.sb_warn_btn.clicked.connect(lambda: self._quick_filter_finding("不合规"))
        self.sb_warn_btn.hide()
        lay.addWidget(self.sb_warn_btn)

        self.sb_info_btn = QPushButton(" 复核: 0")
        self.sb_info_btn.setObjectName("statusSegBtn")
        self.sb_info_btn.setIcon(status_icon("复核", 12))
        self.sb_info_btn.setIconSize(QSize(12, 12))
        self.sb_info_btn.setToolTip("点击筛选「复核」")
        self.sb_info_btn.clicked.connect(lambda: self._quick_filter_finding("复核"))
        self.sb_info_btn.hide()
        lay.addWidget(self.sb_info_btn)

        self.sb_cov_lbl = QLabel("")
        self.sb_cov_lbl.setObjectName("statusSegLabel")
        self.sb_cov_lbl.hide()
        lay.addWidget(self.sb_cov_lbl)

        engine_lbl = QLabel("免 Openness 直读")
        engine_lbl.setObjectName("statusSegLabel")
        lay.addWidget(engine_lbl)
        return bar

    # ---- Shortcuts, Pane Toggles & Drag/Drop ----
    def _bind_shortcuts(self):
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self._focus_search)

    def _focus_search(self):
        if self.stage.currentIndex() == 1:
            self.search_input.setFocus()
            self.search_input.selectAll()

    def _set_tree_visible(self, visible: bool):
        self.tree_pane.setVisible(visible)
        self.restore_tree_btn.setVisible(not visible)

    def _set_insp_visible(self, visible: bool):
        self.insp_pane.setVisible(visible)
        self.restore_insp_btn.setVisible(not visible)

    def _switch_insp_tab(self, tab_id: int):
        self.active_insp_tab = tab_id
        self.insp_stack.setCurrentIndex(tab_id)

    def _goto_tab(self, tab_id: int):
        if self.report is None:
            return
        self.tab_group.button(tab_id).setChecked(True)
        self._switch_tab(tab_id)

    def _quick_filter_finding(self, sev: str):
        if self.report is None:
            return
        self.active_block_filter = ""
        self.active_finding_filter = sev
        self.tab_group.button(0).setChecked(True)
        self._switch_tab(0)

    def _collapse_tree_children(self):
        root = self.project_tree.topLevelItem(0)
        if root is None:
            return
        root.setExpanded(True)
        for i in range(root.childCount()):
            child = root.child(i)
            for j in range(child.childCount()):
                child.child(j).setExpanded(False)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj in (self.findings_view, self.coverage_view) and event.type() == QEvent.Type.KeyPress:
            if event.matches(QKeySequence.StandardKey.Copy):
                self._copy_selected_row()
                return True
        if event.type() == QEvent.Type.Leave:
            for t in (self.findings_view, self.coverage_view):
                if obj is t.viewport():
                    self._set_hovered_row(t, -1)
                    break
        return super().eventFilter(obj, event)

    def dragEnterEvent(self, event):
        if not self.is_scanning and event.mimeData().hasUrls():
            event.acceptProposedAction()
            self._set_drag_active(True)
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self._set_drag_active(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self._set_drag_active(False)
        if self.is_scanning:
            event.ignore()
            return
        urls = event.mimeData().urls()
        local_paths = [str(Path(u.toLocalFile()).resolve()) for u in urls if u.isLocalFile()]
        local_paths = [p for p in local_paths if Path(p).exists()]
        if local_paths:
            event.acceptProposedAction()
            self.set_paths(local_paths, auto_scan=True)
        else:
            event.ignore()

    def _set_drag_active(self, active: bool):
        for widget in (self.path_edit, self.empty_sheet):
            widget.setProperty("dragActive", active)
            widget.style().unpolish(widget)
            widget.style().polish(widget)

    # ---- Selection & scanning ----
    def _sync_sample_availability(self):
        has_sample = (_app_dir() / "示例").is_dir()
        self.sample_btn.setVisible(has_sample)
        self.act_run_sample.setVisible(has_sample)

    def _run_sample(self):
        sample_dir = _app_dir() / "示例"
        if sample_dir.is_dir():
            self.set_paths([str(sample_dir.resolve())], auto_scan=True)

    def select_files(self):
        if self.is_scanning:
            return
        chosen, _ = QFileDialog.getOpenFileNames(
            self,
            "选择博途 .zap* 归档、.ap* 工程、程序块 XML 或 .scl 源文件",
            "",
            "博途工程与源码 (*.zap* *.ap* *.xml *.scl PEData.plf);;所有文件 (*)",
        )
        if chosen:
            self.set_paths([str(Path(p).resolve()) for p in chosen], auto_scan=False)

    def select_folder(self):
        if self.is_scanning:
            return
        chosen = QFileDialog.getExistingDirectory(self, "选择博途工程目录或 XML / SCL 导出目录")
        if chosen:
            self.set_paths([str(Path(chosen).resolve())], auto_scan=False)

    def set_paths(self, paths: list[str], auto_scan: bool = False):
        self.paths = paths
        self.error_banner.hide()
        if len(paths) == 1:
            self.path_edit.setText(paths[0])
            self.path_edit.setToolTip(paths[0])
        else:
            self.path_edit.setText(f"已选 {len(paths)} 项: {paths[0]}")
            self.path_edit.setToolTip("\n".join(paths))
        self.path_edit.setProperty("empty", False)
        self.path_edit.style().unpolish(self.path_edit)
        self.path_edit.style().polish(self.path_edit)

        self.action_btn.setEnabled(True)
        self.action_btn.setIcon(svg_icon("tb_run_white", 12))
        self.act_start_scan.setEnabled(True)
        self.status_label.setText(f"已选择 {len(paths)} 项输入，按 F5 或点击「开始检查」运行扫描")
        if auto_scan:
            self.start_scan()

    def _on_primary_action(self):
        if self.is_scanning:
            self.stop_scan()
        else:
            self.start_scan()

    def start_scan(self):
        if not self.paths or self.is_scanning:
            return
        self.is_scanning = True
        self.error_banner.hide()
        self.export_btn.setEnabled(False)
        self.act_export.setEnabled(False)
        self.select_file_btn.setEnabled(False)
        self.select_dir_btn.setEnabled(False)
        self.act_open_file.setEnabled(False)
        self.act_open_dir.setEnabled(False)
        self.act_start_scan.setEnabled(False)
        self.act_stop_scan.setEnabled(True)

        self.action_btn.setObjectName("tbDangerBtn")
        self.action_btn.setText(" 停止检查")
        self.action_btn.setIcon(svg_icon("tb_stop", 11))
        self.action_btn.style().unpolish(self.action_btn)
        self.action_btn.style().polish(self.action_btn)
        self.action_btn.setEnabled(True)

        self.progress_bar.show()
        self.status_label.setText("正在启动免 Openness 静态分析引擎…")

        self.cancel_event = threading.Event()
        self.worker_thread = QThread(self)
        self.worker = ScanWorker(list(self.paths), self.cancel_event)
        self.worker.moveToThread(self.worker_thread)
        self.worker_thread.started.connect(self.worker.run)
        self.worker.progress.connect(self._on_scan_progress)
        self.worker.finished.connect(self._on_scan_finished)
        self.worker_thread.start()

    def stop_scan(self):
        if self.cancel_event is not None:
            self.cancel_event.set()
            self.status_label.setText("正在停止检查…")
            self.action_btn.setEnabled(False)

    def _on_scan_progress(self, message: str):
        if self.is_scanning:
            self.status_label.setText(message)

    def _on_scan_finished(self, result: object):
        if self.worker_thread is not None:
            self.worker_thread.quit()
            self.worker_thread.wait(1500)
            self.worker_thread.deleteLater()
            self.worker_thread = None
            self.worker = None

        self.is_scanning = False
        self.progress_bar.hide()
        self.select_file_btn.setEnabled(True)
        self.select_dir_btn.setEnabled(True)
        self.act_open_file.setEnabled(True)
        self.act_open_dir.setEnabled(True)
        self.act_start_scan.setEnabled(bool(self.paths))
        self.act_stop_scan.setEnabled(False)

        self.action_btn.setObjectName("tbPrimaryBtn")
        self.action_btn.setText(" 开始检查")
        self.action_btn.setIcon(svg_icon("tb_run_white" if self.paths else "tb_run_muted", 12))
        self.action_btn.style().unpolish(self.action_btn)
        self.action_btn.style().polish(self.action_btn)
        self.action_btn.setEnabled(bool(self.paths))

        if isinstance(result, ScanCancelled):
            self.status_label.setText("检查已取消")
            return
        if isinstance(result, BaseException):
            self.status_label.setText("检查异常中断")
            self.error_label.setText(f"检查失败：{result}")
            self.error_banner.show()
            return

        assert isinstance(result, Report)
        self._load_report(result)

    # ---- Project Tree ----
    def _populate_empty_tree(self):
        self.project_tree.clear()
        root = QTreeWidgetItem(["未打开检查对象"])
        root.setIcon(0, svg_icon("project_root", 15))
        hint = QTreeWidgetItem(["打开文件或拖入工程"])
        hint.setForeground(0, QColor(TEXT_MUTED))
        root.addChild(hint)
        self.project_tree.addTopLevelItem(root)
        root.setExpanded(True)

    def _populate_project_tree(self, report: Report):
        self.project_tree.clear()
        if len(self.paths) == 1:
            root_name = Path(self.paths[0]).name or self.paths[0]
        elif self.paths:
            root_name = f"多输入 ({len(self.paths)})"
        else:
            root_name = "检查结果"

        root = QTreeWidgetItem([root_name])
        root.setIcon(0, svg_icon("project_root", 15))
        root.setData(0, TREE_ACTION_ROLE, ("all_findings", ""))
        self.project_tree.addTopLevelItem(root)

        # Node 1: 问题总览
        sev_counts = {s: 0 for s in SEVERITIES}
        block_sevs: dict[str, list[str]] = defaultdict(list)
        for f in report.findings:
            if f.severity in sev_counts:
                sev_counts[f.severity] += 1
            lbl = f.block or Path(f.file).name
            block_sevs[lbl].append(f.severity)

        summary_node = QTreeWidgetItem([f"问题明细 ({len(report.findings)})"])
        summary_node.setIcon(0, svg_icon("tree_summary", 15))
        summary_node.setData(0, TREE_ACTION_ROLE, ("all_findings", ""))
        root.addChild(summary_node)

        for sev in SEVERITIES:
            cnt = sev_counts[sev]
            if cnt > 0 or sev != "未核验":
                it = QTreeWidgetItem([f"{sev} ({cnt})"])
                it.setIcon(0, status_icon(sev, 13))
                it.setData(0, TREE_ACTION_ROLE, ("severity", sev))
                summary_node.addChild(it)

        # Node 2: 程序块与对象 (mirrors TIA Portal PLC / language folder tree)
        blocks_node = QTreeWidgetItem([f"程序块 ({len(report.coverage)})"])
        blocks_node.setIcon(0, svg_icon("tree_blocks", 15))
        blocks_node.setData(0, TREE_ACTION_ROLE, ("all_coverage", ""))
        root.addChild(blocks_node)

        has_hierarchy = any(" / " in (c.block or "") for c in report.coverage)
        folder_cache: dict[tuple[str, ...], QTreeWidgetItem] = {}

        def _ensure_folder(parts: tuple[str, ...]) -> QTreeWidgetItem:
            if not parts:
                return blocks_node
            if parts in folder_cache:
                return folder_cache[parts]
            parent_item = _ensure_folder(parts[:-1])
            f_item = QTreeWidgetItem([parts[-1]])
            f_item.setIcon(0, svg_icon("folder_tia", 15))
            f_item.setData(0, TREE_ACTION_ROLE, ("none", ""))
            parent_item.addChild(f_item)
            folder_cache[parts] = f_item
            return f_item

        # Group flat files by language; keep PLC/group folders for native projects
        ordered = sorted(
            report.coverage,
            key=lambda c: (
                0 if block_sevs.get(c.block or Path(c.file).name) else 1,
                c.language or "ZZZ",
                (c.block or Path(c.file).name).casefold(),
            ),
        )
        for cov in ordered:
            full_label = cov.block or Path(cov.file).name
            sevs = block_sevs.get(full_label, [])
            if has_hierarchy and " / " in full_label:
                segs = [s.strip() for s in full_label.split(" / ") if s.strip()]
                parent_node = _ensure_folder(tuple(segs[:-1]))
                leaf_name = segs[-1]
            else:
                lang_key = (cov.language or "其他").upper()
                parent_node = _ensure_folder((lang_key,))
                leaf_name = full_label

            display = f"{leaf_name}  ({len(sevs)})" if sevs else leaf_name
            leaf = QTreeWidgetItem([display])
            leaf.setToolTip(0, f"{full_label}\n状态: {cov.status} · 语言: {cov.language or '-'}")
            worst = _worst_severity(sevs)
            if not worst and cov.status == "已检查":
                worst = "已检查"
            kind = _infer_block_kind(full_label, cov.language)
            leaf.setIcon(0, block_badge_icon(kind, severity_dot=worst, size=16))
            leaf.setData(0, TREE_ACTION_ROLE, ("block", full_label))
            parent_node.addChild(leaf)

        root.setExpanded(True)
        summary_node.setExpanded(True)
        blocks_node.setExpanded(True)
        for f_item in folder_cache.values():
            f_item.setExpanded(len(folder_cache) <= 6)

    def _on_tree_item_clicked(self, item: QTreeWidgetItem, _col: int):
        if self.report is None:
            return
        payload = item.data(0, TREE_ACTION_ROLE)
        if not payload:
            return
        action, value = payload
        if action == "all_findings":
            self.active_block_filter = ""
            self.active_finding_filter = ALL_FILTER
            self.tab_group.button(0).setChecked(True)
            self._switch_tab(0)
        elif action == "severity":
            self.active_block_filter = ""
            self.active_finding_filter = value
            self.tab_group.button(0).setChecked(True)
            self._switch_tab(0)
        elif action == "all_coverage":
            self.active_block_filter = ""
            self.active_coverage_filter = ALL_FILTER
            self.tab_group.button(1).setChecked(True)
            self._switch_tab(1)
        elif action == "block":
            has_findings = any((f.block or Path(f.file).name) == value for f in self.report.findings)
            self.active_block_filter = value
            if has_findings:
                self.active_finding_filter = ALL_FILTER
                self.tab_group.button(0).setChecked(True)
                self._switch_tab(0)
            else:
                self.active_coverage_filter = ALL_FILTER
                self.tab_group.button(1).setChecked(True)
                self._switch_tab(1)

    def _clear_block_filter(self):
        self.active_block_filter = ""
        self._apply_filters()

    # ---- Report display, tabs, filters ----
    def _load_report(self, report: Report):
        self.report = report
        self.findings_model.set_rows(report.findings)
        self.coverage_model.set_rows(report.coverage)
        self.export_btn.setEnabled(True)
        self.act_export.setEnabled(True)

        self.tab_findings_btn.setText(f"问题明细 ({len(report.findings)})")
        self.tab_coverage_btn.setText(f"检查范围 ({len(report.coverage)})")

        self.active_finding_filter = ALL_FILTER
        self.active_coverage_filter = ALL_FILTER
        self.active_block_filter = ""
        self.search_input.clear()

        self._populate_project_tree(report)
        self._populate_summary_grid(report)
        self._update_status_segments(report)

        self.stage.setCurrentIndex(1)
        default_tab = 0 if report.findings else 1
        self.tab_group.button(default_tab).setChecked(True)
        self._switch_tab(default_tab)
        self.findings_view.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.coverage_view.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.status_label.setText(f"检查完成 — {report.files} 个输入")

        view = self.findings_view if default_tab == 0 else self.coverage_view
        if view.model().rowCount() > 0:
            view.selectRow(0)

    def _populate_summary_grid(self, report: Report):
        sev_counts = {s: 0 for s in SEVERITIES}
        for f in report.findings:
            if f.severity in sev_counts:
                sev_counts[f.severity] += 1
        cov_counts = {s: 0 for s in COVERAGE_STATUSES}
        for c in report.coverage:
            if c.status in cov_counts:
                cov_counts[c.status] += 1
        sources = list(dict.fromkeys(
            [c.file for c in report.coverage if c.file] + [f.file for f in report.findings if f.file]
        ))

        rows = [
            ("检查引擎", report.profile),
            ("输入数量", str(report.files)),
            ("检查范围统计", f"已检查 {cov_counts['已检查']} / 部分检查 {cov_counts['部分检查']} / 跳过 {cov_counts['跳过']} / 未核验 {cov_counts['未核验']}"),
            ("问题级别统计", f"错误 {sev_counts['错误']} / 不合规 {sev_counts['不合规']} / 复核 {sev_counts['复核']} / 未核验 {sev_counts['未核验']}"),
            ("涉及文件数", str(len(sources))),
            ("文件列表", " ; ".join(Path(s).name for s in sources[:12]) + (" …" if len(sources) > 12 else "")),
        ]
        self.summary_table.setRowCount(len(rows))
        for r, (k, v) in enumerate(rows):
            ik = QTableWidgetItem(k)
            ik.setForeground(QColor(TEXT_SECONDARY))
            iv = QTableWidgetItem(v)
            self.summary_table.setItem(r, 0, ik)
            self.summary_table.setItem(r, 1, iv)

    def _update_status_segments(self, report: Report):
        counts = {s: 0 for s in SEVERITIES}
        for f in report.findings:
            if f.severity in counts:
                counts[f.severity] += 1
        self.sb_err_btn.setText(f" 错误: {counts['错误']}")
        self.sb_warn_btn.setText(f" 不合规: {counts['不合规']}")
        self.sb_info_btn.setText(f" 复核: {counts['复核']}")
        self.sb_cov_lbl.setText(f"对象: {len(report.coverage)}")
        for w in (self.sb_err_btn, self.sb_warn_btn, self.sb_info_btn, self.sb_cov_lbl):
            w.show()

    def _switch_tab(self, tab_id: int):
        self.active_tab = tab_id
        self._rebuild_filter_buttons()
        self._apply_filters()

    def _rebuild_filter_buttons(self):
        # Hide & detach before deleteLater so Qt never paints overlapping ghosts
        for btn in list(self.chip_buttons.values()):
            self.chip_group.removeButton(btn)
            self.chip_layout.removeWidget(btn)
            btn.hide()
            btn.setParent(None)
            btn.deleteLater()
        self.chip_buttons.clear()

        if self.report is None:
            return

        if self.active_tab == 0:
            counts = {s: 0 for s in SEVERITIES}
            for f in self.report.findings:
                if f.severity in counts:
                    counts[f.severity] += 1
            specs = [(ALL_FILTER, f"全部 ({len(self.report.findings)})", "")]
            specs.extend((s, f" {s} ({counts[s]})", s) for s in SEVERITIES if counts[s] > 0 or s != "未核验")
            current = self.active_finding_filter
        else:
            counts = {s: 0 for s in COVERAGE_STATUSES}
            for c in self.report.coverage:
                if c.status in counts:
                    counts[c.status] += 1
            specs = [(ALL_FILTER, f"全部 ({len(self.report.coverage)})", "")]
            specs.extend((s, f" {s} ({counts[s]})", s) for s in COVERAGE_STATUSES if counts[s] > 0)
            current = self.active_coverage_filter

        for key, label, icon_status in specs:
            btn = QPushButton(label)
            btn.setObjectName("fltBtn")
            btn.setCheckable(True)
            btn.setProperty("filterKey", key)
            if icon_status:
                btn.setIcon(status_icon(icon_status, 13))
                btn.setIconSize(QSize(13, 13))
            btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            fm = QFontMetrics(btn.font())
            extra = 35 if icon_status else 18
            btn.setFixedWidth(fm.horizontalAdvance(label) + extra)
            btn.setFixedHeight(22)
            if key == current:
                btn.setChecked(True)
            self.chip_group.addButton(btn)
            self.chip_layout.addWidget(btn)
            self.chip_buttons[key] = btn

    def _on_chip_clicked(self, btn: QPushButton):
        key = str(btn.property("filterKey"))
        if self.active_tab == 0:
            self.active_finding_filter = key
        else:
            self.active_coverage_filter = key
        self._apply_filters()

    def _apply_filters(self):
        if self.report is None:
            return
        kw = self.search_input.text()
        cur_filter = self.active_finding_filter if self.active_tab == 0 else self.active_coverage_filter
        has_filter = bool(kw.strip()) or cur_filter != ALL_FILTER or bool(self.active_block_filter)
        self.reset_filter_btn.setVisible(has_filter)

        if self.active_block_filter:
            short = self.active_block_filter.split(" / ")[-1]
            self.block_tag_lbl.setText(f"块: {short}")
            self.block_tag_lbl.setToolTip(self.active_block_filter)
            self.block_tag.show()
        else:
            self.block_tag.hide()

        if self.active_tab == 0:
            self.findings_proxy.set_filter(cur_filter, kw, self.active_block_filter)
            shown = self.findings_proxy.rowCount()
            total = len(self.report.findings)
            self.filter_count_lbl.setText(f"显示 {shown} / {total}")
            if shown > 0:
                self.table_stack.setCurrentIndex(0)
            else:
                self.table_stack.setCurrentIndex(2)
                if not self.report.findings:
                    self.table_empty_icon.setPixmap(render_svg_pixmap("st_ok", 28))
                    self.table_empty_title.setText("未检出错误或不合规项")
                    self.table_empty_desc.setText("可切换至「检查范围」核对各程序块覆盖情况。")
                    self.table_empty_btn.hide()
                else:
                    self.table_empty_icon.setPixmap(render_svg_pixmap("st_info", 26))
                    self.table_empty_title.setText("没有匹配的记录")
                    self.table_empty_desc.setText("请调整筛选条件、关键字或清除项目树块定位。")
                    self.table_empty_btn.show()
        else:
            self.coverage_proxy.set_filter(cur_filter, kw, self.active_block_filter)
            shown = self.coverage_proxy.rowCount()
            total = len(self.report.coverage)
            self.filter_count_lbl.setText(f"显示 {shown} / {total}")
            if shown > 0:
                self.table_stack.setCurrentIndex(1)
            else:
                self.table_stack.setCurrentIndex(2)
                self.table_empty_icon.setPixmap(render_svg_pixmap("st_info", 26))
                self.table_empty_title.setText("没有匹配的检查项")
                self.table_empty_desc.setText("请调整筛选条件、关键字或清除项目树块定位。")
                self.table_empty_btn.show()

        self._refresh_inspector()

    def reset_filters(self):
        if self.report is None:
            return
        self.search_input.clear()
        self.active_block_filter = ""
        if self.active_tab == 0:
            self.active_finding_filter = ALL_FILTER
        else:
            self.active_coverage_filter = ALL_FILTER
        all_btn = self.chip_buttons.get(ALL_FILTER)
        if all_btn is not None:
            all_btn.setChecked(True)
        self.project_tree.clearSelection()
        self._apply_filters()

    # ---- Inspector & clipboard ----
    def _current_item(self) -> Finding | Coverage | None:
        view = self.findings_view if self.active_tab == 0 else self.coverage_view
        if self.table_stack.currentIndex() == 2:
            return None
        indexes = view.selectionModel().selectedRows()
        if not indexes:
            return None
        return indexes[0].data(ROW_OBJECT_ROLE)

    def _refresh_inspector(self):
        if self.report is None:
            return
        item = self._current_item()
        if item is None:
            self.detail_icon.hide()
            self.detail_status.hide()
            self.detail_code.hide()
            self.open_dir_btn.hide()
            self.copy_detail_btn.hide()
            self.detail_path.hide()
            self.selected_source_path = ""
            self.insp_caption_sub.setText("")
            self.detail_block.setText("未选中记录")
            self.detail_meta.setText("")
            self.detail_body.setPlainText("在上方表格选中任意一行后，在此查看完整程序块、位置、排查说明及源文件位置。")
            return

        blk = item.block or Path(item.file).name
        self.insp_caption_sub.setText(f"— {blk}")
        self.detail_block.setText(blk)

        if isinstance(item, Finding):
            self.detail_icon.setPixmap(render_svg_pixmap(STATUS_ICON_NAME.get(item.severity, "st_unknown"), 14))
            self.detail_icon.show()
            self.detail_status.setText(item.severity)
            self.detail_status.show()
            self.detail_code.setText(item.code)
            self.detail_code.show()
            self.detail_meta.setText(" | ".join(p for p in (item.location, item.version) if p))
            self.detail_body.setPlainText(item.detail)
        else:
            self.detail_icon.setPixmap(render_svg_pixmap(STATUS_ICON_NAME.get(item.status, "st_unknown"), 14))
            self.detail_icon.show()
            self.detail_status.setText(item.status)
            self.detail_status.show()
            if item.language:
                self.detail_code.setText(item.language)
                self.detail_code.show()
            else:
                self.detail_code.hide()
            self.detail_meta.setText(item.version)
            self.detail_body.setPlainText(item.detail)

        self.selected_source_path = item.file
        self.detail_path.setText(f"来源文件: {item.file}")
        self.detail_path.setToolTip(item.file)
        self.detail_path.show()
        self.open_dir_btn.setVisible(bool(item.file) and Path(item.file).exists())
        self.copy_detail_btn.show()

    def _copy_selected_row(self):
        item = self._current_item()
        if item is None:
            return
        if isinstance(item, Finding):
            line = f"{item.severity}\t{item.code}\t{item.block}\t{item.location}\t{item.detail}\t{item.file}"
        else:
            line = f"{item.status}\t{item.language}\t{item.block}\t{item.version}\t{item.detail}\t{item.file}"
        QApplication.clipboard().setText(line)
        self.status_label.setText("已复制选中行到剪贴板")

    def _copy_detail_only(self):
        item = self._current_item()
        if item is None:
            return
        QApplication.clipboard().setText(item.detail)
        self.status_label.setText("已复制说明文字到剪贴板")

    def _open_selected_dir(self):
        if self.selected_source_path:
            _reveal_in_explorer(Path(self.selected_source_path))

    def _show_context_menu(self, table: QTableView, pos):
        index = table.indexAt(pos)
        if not index.isValid():
            return
        table.selectRow(index.row())
        menu = QMenu(self)
        act_row = QAction("复制整行 (Ctrl+C)", self)
        act_row.triggered.connect(self._copy_selected_row)
        menu.addAction(act_row)

        act_desc = QAction("仅复制问题描述", self)
        act_desc.triggered.connect(self._copy_detail_only)
        menu.addAction(act_desc)

        if self.selected_source_path and Path(self.selected_source_path).exists():
            menu.addSeparator()
            act_dir = QAction("在资源管理器中定位文件", self)
            act_dir.triggered.connect(self._open_selected_dir)
            menu.addAction(act_dir)

        menu.exec(table.viewport().mapToGlobal(pos))

    def _show_about(self):
        QMessageBox.about(
            self,
            f"关于 {APP_NAME}",
            f"{APP_NAME} {APP_VERSION}\n\n"
            "西门子博途（TIA Portal）PLC 程序离线静态检查工具。\n"
            "默认免 Openness 直读引擎，无需安装或启动博途即可扫描 .zap*、.ap*、XML 与 .scl 文件。\n\n"
            "支持导出原生极简 Excel (.xlsx) 与 CSV 报告。",
        )

    # ---- Export ----
    def export_report(self):
        if self.report is None:
            return
        default_name = "博途程序检查报告.xlsx"
        choice, selected_filter = QFileDialog.getSaveFileName(
            self,
            "导出检查报告",
            default_name,
            "Excel 工作簿 (*.xlsx);;CSV 表格 (*.csv)",
        )
        if not choice:
            return
        target = Path(choice)
        try:
            is_csv = target.suffix.casefold() == ".csv" or (
                not target.suffix and "csv" in selected_filter.casefold()
            )
            if is_csv:
                if target.suffix.casefold() != ".csv":
                    target = target.with_suffix(".csv")
                write_csv(self.report, target)
            else:
                if target.suffix.casefold() != ".xlsx":
                    target = target.with_suffix(".xlsx")
                write_xlsx(self.report, target)
        except (OSError, ValueError) as err:
            QMessageBox.critical(self, APP_NAME, f"报告导出失败：{err}")
            return

        self.status_label.setText(f"报告已导出: {target}")
        ans = QMessageBox.information(
            self,
            APP_NAME,
            f"报告已成功导出:\n{target}",
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Open,
            QMessageBox.StandardButton.Ok,
        )
        if ans == QMessageBox.StandardButton.Open:
            _reveal_in_explorer(target)

    def closeEvent(self, event):
        if self.cancel_event is not None:
            self.cancel_event.set()
        if self.worker_thread is not None:
            self.worker_thread.quit()
            self.worker_thread.wait(800)
        super().closeEvent(event)


def _set_windows_appid():
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("TiaAudit.OfflineChecker.05")
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    _set_windows_appid()
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv if argv is None else argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    app.setStyle("Fusion")
    app.setStyleSheet(APP_QSS)
    app.setWindowIcon(_load_app_icon())

    base_font = QFont("Microsoft YaHei UI", 9)
    if not base_font.exactMatch():
        base_font = QFont("Segoe UI", 9)
    app.setFont(base_font)

    initial_paths = (sys.argv[1:] if argv is None else argv[1:])
    window = AuditWindow(initial_paths=initial_paths)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
