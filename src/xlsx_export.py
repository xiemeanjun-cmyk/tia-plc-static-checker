"""Zero-dependency native OpenXML (.xlsx) and UTF-8 BOM (.csv) report exporters.

Follows minimalist monochrome engineering spreadsheet standards:
- Light gray (#EDEDED) bold table headers, thin (#BFBFBF) grid borders, Microsoft YaHei 10pt.
- Frozen header row (row 1) and native AutoFilter on every sheet.
- Three clean sheets: 问题明细, 检查范围, 汇总统计.
- All cells written as explicit inline strings (or numeric counts in summary) — immune to CSV/Excel formula injection.
"""

from __future__ import annotations

import csv
import re
import tempfile
import zipfile
from collections import Counter
from pathlib import Path
from xml.sax.saxutils import escape

from models import COVERAGE_STATUSES, Report, SEVERITIES


_ILLEGAL_XML_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _clean_xml_text(value: str) -> str:
    text = _ILLEGAL_XML_CHARS.sub("", value or "")
    if len(text) > 32000:
        text = text[:31980] + " ...[已截断]"
    return escape(text)


def _col_letter(col_idx_1based: int) -> str:
    letters = []
    n = col_idx_1based
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters.append(chr(65 + rem))
    return "".join(reversed(letters))


def _display_width(text: str) -> int:
    width = 0
    for ch in text:
        if "\n" == ch:
            continue
        width += 2 if ord(ch) > 127 else 1
    return width


def _build_sheet_xml(
    headers: list[str],
    rows: list[list[str | int]],
    min_widths: list[int],
    max_widths: list[int],
    wrap_cols: set[int],
) -> str:
    col_count = len(headers)
    total_rows = len(rows) + 1
    last_col = _col_letter(col_count)
    dim_ref = f"A1:{last_col}{max(1, total_rows)}"

    # Compute adaptive column widths
    calc_widths = [max(mw, _display_width(h) + 4) for h, mw in zip(headers, min_widths)]
    for row in rows[:2000]:
        for c_idx, val in enumerate(row):
            first_line = str(val).split("\n", 1)[0]
            w = _display_width(first_line) + 3
            if w > calc_widths[c_idx]:
                calc_widths[c_idx] = min(max_widths[c_idx], w)

    cols_xml = "".join(
        f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>'
        for i, w in enumerate(calc_widths, 1)
    )

    xml_rows: list[str] = []

    # Header row (style s="1": light gray fill, bold, thin border, centered vertically)
    h_cells = "".join(
        f'<c r="{_col_letter(c)}1" s="1" t="inlineStr"><is><t xml:space="preserve">{_clean_xml_text(h)}</t></is></c>'
        for c, h in enumerate(headers, 1)
    )
    xml_rows.append(f'<row r="1" ht="24" customHeight="1">{h_cells}</row>')

    # Data rows (style s="2": normal thin border; s="3": wrapText thin border; s="4": numeric thin border)
    for r_idx, row in enumerate(rows, 2):
        cells: list[str] = []
        for c_idx, val in enumerate(row, 1):
            cref = f"{_col_letter(c_idx)}{r_idx}"
            if isinstance(val, int):
                cells.append(f'<c r="{cref}" s="4"><v>{val}</v></c>')
            else:
                st = 3 if (c_idx - 1) in wrap_cols else 2
                cells.append(
                    f'<c r="{cref}" s="{st}" t="inlineStr"><is><t xml:space="preserve">{_clean_xml_text(str(val))}</t></is></c>'
                )
        xml_rows.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<dimension ref="{dim_ref}"/>'
        '<sheetViews><sheetView tabSelected="0" workbookViewId="0">'
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
        '<selection pane="bottomLeft" activeCell="A2" sqref="A2"/>'
        '</sheetView></sheetViews>'
        '<sheetFormatPr defaultRowHeight="20"/>'
        f'<cols>{cols_xml}</cols>'
        f'<sheetData>{"".join(xml_rows)}</sheetData>'
        f'<autoFilter ref="{dim_ref}"/>'
        '<pageSetup orientation="landscape" paperSize="9"/>'
        '</worksheet>'
    )


_CONTENT_TYPES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/worksheets/sheet3.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
</Types>"""

_ROOT_RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>"""

_WORKBOOK_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets>
    <sheet name="问题明细" sheetId="1" r:id="rId1"/>
    <sheet name="检查范围" sheetId="2" r:id="rId2"/>
    <sheet name="汇总统计" sheetId="3" r:id="rId3"/>
  </sheets>
</workbook>"""

_WORKBOOK_RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>
  <Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet3.xml"/>
  <Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""

_STYLES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <fonts count="2">
    <font><sz val="10"/><color rgb="FF111111"/><name val="微软雅黑"/></font>
    <font><b/><sz val="10"/><color rgb="FF000000"/><name val="微软雅黑"/></font>
  </fonts>
  <fills count="3">
    <fill><patternFill patternType="none"/></fill>
    <fill><patternFill patternType="gray125"/></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFEDEDED"/><bgColor indexed="64"/></patternFill></fill>
  </fills>
  <borders count="2">
    <border><left/><right/><top/><bottom/><diagonal/></border>
    <border>
      <left style="thin"><color rgb="FFBFBFBF"/></left>
      <right style="thin"><color rgb="FFBFBFBF"/></right>
      <top style="thin"><color rgb="FFBFBFBF"/></top>
      <bottom style="thin"><color rgb="FFBFBFBF"/></bottom>
      <diagonal/>
    </border>
  </borders>
  <cellStyleXfs count="1">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>
  </cellStyleXfs>
  <cellXfs count="5">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">
      <alignment horizontal="left" vertical="center"/>
    </xf>
    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1" applyAlignment="1">
      <alignment horizontal="left" vertical="center"/>
    </xf>
    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1" applyAlignment="1">
      <alignment horizontal="left" vertical="center" wrapText="1"/>
    </xf>
    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1" applyAlignment="1">
      <alignment horizontal="right" vertical="center"/>
    </xf>
  </cellXfs>
</styleSheet>"""


def write_xlsx(report: Report, path: Path):
    """Write a clean 3-sheet minimalist .xlsx workbook atomically."""
    if path.suffix.casefold() != ".xlsx":
        raise ValueError("Excel 报告文件名应以 .xlsx 结尾。")

    findings_rows: list[list[str | int]] = [
        [r.severity, r.code, r.block, r.location, r.detail, r.version, r.file]
        for r in report.findings
    ]
    sheet1 = _build_sheet_xml(
        headers=["级别", "规则", "程序块", "位置", "问题描述", "版本来源", "文件路径"],
        rows=findings_rows,
        min_widths=[8, 10, 26, 18, 44, 16, 30],
        max_widths=[12, 14, 48, 32, 76, 26, 65],
        wrap_cols={4},
    )

    coverage_rows: list[list[str | int]] = [
        [c.status, c.language, c.block, c.detail, c.version, c.file]
        for c in report.coverage
    ]
    sheet2 = _build_sheet_xml(
        headers=["状态", "语言", "程序块", "检查说明", "版本来源", "文件路径"],
        rows=coverage_rows,
        min_widths=[10, 10, 28, 38, 16, 30],
        max_widths=[14, 14, 48, 70, 26, 65],
        wrap_cols={3},
    )

    sev_counts = Counter(f.severity for f in report.findings)
    cov_counts = Counter(c.status for c in report.coverage)
    rule_counts = Counter((f.code, f.severity) for f in report.findings)

    summary_rows: list[list[str | int]] = [
        ["扫描输入数", report.files, report.profile],
        ["代码块总计（已检查+部分检查）", cov_counts["已检查"] + cov_counts["部分检查"], "实际执行了静态规则的程序块"],
        *[
            [f"问题级别：{sev}", sev_counts[sev], "问题明细计数"]
            for sev in SEVERITIES
        ],
        *[
            [f"范围状态：{st}", cov_counts[st], "检查范围计数"]
            for st in COVERAGE_STATUSES
        ],
    ]
    for (rcode, rsev), cnt in sorted(rule_counts.items()):
        summary_rows.append([f"规则命中：{rcode} ({rsev})", cnt, "按规则编号汇总"])

    sheet3 = _build_sheet_xml(
        headers=["统计项目", "数量", "说明"],
        rows=summary_rows,
        min_widths=[30, 12, 36],
        max_widths=[45, 16, 64],
        wrap_cols=set(),
    )

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".xlsx.tmp", delete=False) as tf:
            tmp_path = Path(tf.name)
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", _CONTENT_TYPES_XML)
            zf.writestr("_rels/.rels", _ROOT_RELS_XML)
            zf.writestr("xl/workbook.xml", _WORKBOOK_XML)
            zf.writestr("xl/_rels/workbook.xml.rels", _WORKBOOK_RELS_XML)
            zf.writestr("xl/styles.xml", _STYLES_XML)
            zf.writestr("xl/worksheets/sheet1.xml", sheet1)
            zf.writestr("xl/worksheets/sheet2.xml", sheet2)
            zf.writestr("xl/worksheets/sheet3.xml", sheet3)
        tmp_path.replace(path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _csv_safe(value: str) -> str:
    if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")):
        return "'" + value
    return value


def write_csv(report: Report, path: Path):
    """Write UTF-8 BOM CSV report for CLI integration."""
    if path.suffix.casefold() != ".csv":
        raise ValueError("CSV 报告文件名应以 .csv 结尾。")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8-sig", newline="", dir=path.parent, delete=False
        ) as out:
            tmp_path = Path(out.name)
            writer = csv.writer(out)
            writer.writerow(["记录类型", "级别或状态", "规则", "程序块", "语言", "位置", "说明", "版本来源", "文件路径"])
            for row in report.findings:
                writer.writerow(map(_csv_safe, (
                    "问题", row.severity, row.code, row.block, "", row.location, row.detail, row.version, row.file,
                )))
            for row in report.coverage:
                writer.writerow(map(_csv_safe, (
                    "范围", row.status, "", row.block, row.language, "", row.detail, row.version, row.file,
                )))
        tmp_path.replace(path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
