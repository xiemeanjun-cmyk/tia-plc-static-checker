"""Core orchestrator and CLI entry point for offline TIA Portal PLC static checking.

Supports:
1. Zero-Openness direct analysis of .zap14~.zap21 archives and .ap14~.ap21 projects (default, 1~3s).
2. Direct analysis of SimaticML .xml exports (LAD / FBD / SCL / GRAPH / TagTable / DB / UDT) and .scl sources.
3. Optional --use-openness fallback for .zap18/.zap19/.zap20 if explicitly requested.
"""

from __future__ import annotations

import argparse
import os
import threading
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
from typing import Callable

from archives import ArchiveError, artifact_match, export_archive
from graph_rules import audit_block_graph
from lad_rules import audit_block_lad
from models import BlockIR, PlcScopeIR, Report, SEVERITIES, SclUnitIR
from plf_reader import PlfReadError, read_tia_project_or_archive
from project_rules import audit_plc_scope
from scl_rules import _split_scl_blocks, audit_scl_unit
from xlsx_export import write_csv, write_xlsx
from xml_reader import parse_scl_interface_headers, parse_simatic_xml


MAX_BYTES = 64 * 1024 * 1024


class ScanCancelled(Exception):
    pass


def _decode_text(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("gb18030")


def _read_bytes(path: Path) -> bytes:
    with path.open("rb") as fh:
        data = fh.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("单个文件超过 64 MiB 上限，请按块拆分导出。")
    return data


def _find_ap_project_in_dir(folder: Path) -> tuple[Path, str] | None:
    """If `folder` is itself a TIA Portal .ap* project root containing System/PEData.plf, return it."""
    plf = folder / "System" / "PEData.plf"
    if not plf.is_file():
        return None
    try:
        for child in folder.iterdir():
            if child.is_file():
                m = artifact_match(child)
                if m and m.group(1).casefold() == "ap":
                    return child, m.group(2).replace("_", ".")
    except OSError:
        pass
    return plf, ""


def _is_system_runtime_block(name: str) -> bool:
    up = name.strip('"').upper()
    return up.startswith("G7_RT_PLUS_") or up in {"DEFAULT_SUPERVISIONFB", "PRODIAG_FB"}


def _evaluate_block(block: BlockIR, report: Report):
    """Run all applicable intra-block rules on one BlockIR and record coverage & findings."""
    if _is_system_runtime_block(block.name):
        report.record_block(
            block.file, block.version, block.label, block.language or block.kind,
            checks=[], findings=[], missing=[],
            skipped_reason="博途系统自动生成的 GRAPH / ProDiag 运行时内部块",
        )
        return

    if block.is_safety:
        report.record_block(
            block.file, block.version, block.label, block.language or "F-PLC",
            checks=[], findings=[], missing=[],
            skipped_reason="安全程序块（F-PLC），不在常规逻辑检查范围内",
        )
        return

    if block.kind in {"DB", "实例 DB", "ArrayDB", "UDT", "变量表"}:
        report.record_block(
            block.file, block.version, block.label, block.language or block.kind,
            checks=[], findings=[], missing=[],
            skipped_reason=f"{block.kind} 数据声明块（无可执行程序逻辑）",
        )
        return

    if block.is_know_how_protected and not (block.lad_networks or block.scl_units or block.graph_sequences):
        report.record_block(
            block.file, block.version, block.label, block.language or block.kind,
            checks=[], findings=[], missing=[],
            skipped_reason="受 Know-How 密码保护（已按要求跳过）",
        )
        return

    checks: list[str] = []
    findings: list[tuple[str, str, str, str]] = []
    missing: list[str] = list(block.unsupported_notes)

    if block.graph_sequences:
        g_findings = audit_block_graph(block)
        if any(code == "GR000" for code, *_ in g_findings):
            missing.append("GRAPH 顺控含未识别结构")
        else:
            checks.append("GRAPH 拓扑与死锁")
        findings.extend(g_findings)

    if block.lad_networks:
        checks.append("LAD/FBD 能流与双线圈")
        findings.extend(audit_block_lad(block))

    if block.scl_units:
        checks.append("SCL 语法与数据流")
        for sunit in block.scl_units:
            findings.extend(audit_scl_unit(sunit.source, block.members, block, sunit.location))

    for note in block.unsupported_notes:
        findings.append(("COVERAGE", "未核验", "", note + "。"))

    if not checks and not missing:
        # Empty OB (e.g., OB82, OB83, OB91, OB92, OB121) or intentionally empty placeholder block
        note = (
            f"块内无程序网络（系统/工艺组织块）"
            if block.kind == "OB"
            else f"块内 {block.empty_networks} 个网络均为空白"
            if block.empty_networks
            else "块内无可执行代码网络"
        )
        report.record_block(
            block.file, block.version, block.label, block.language,
            checks=[], findings=[], missing=[],
            skipped_reason=note,
        )
        return

    notes = [f"另有 {block.empty_networks} 个空白网络"] if block.empty_networks else []
    report.record_block(block.file, block.version, block.label, block.language, checks, findings, missing, notes)


def _inspect_via_openness(
    report: Report,
    path: Path,
    version: str,
    progress: Callable[[str], None],
    cancel_event: threading.Event | None,
):
    display_version = f"V{version}（Openness导出）"
    file_str = str(path)
    try:
        with export_archive(path, version, progress, cancel_event=cancel_event) as exported:
            plc_scopes: dict[str, PlcScopeIR] = defaultdict(lambda: PlcScopeIR(plc_name=""))
            declared_plcs: set[str] = set()
            checked_plcs: set[str] = set()
            fatal = False
            start_cov = len(report.coverage)

            for entry in exported.entries:
                if cancel_event is not None and cancel_event.is_set():
                    raise ScanCancelled("检查已取消。")
                scope_obj = plc_scopes[entry.plc]
                scope_obj.plc_name = entry.plc
                g_label = " / ".join(p for p in (entry.plc, entry.group) if p)
                b_label = " / ".join(p for p in (g_label, entry.block) if p)

                if entry.status == "plc":
                    declared_plcs.add(entry.plc)
                elif entry.status in {"fatal", "failed"}:
                    fatal |= entry.status == "fatal"
                    detail_txt = entry.detail or "Openness 未能导出该块。"
                    if "安全软件单元" in detail_txt or "Know-How" in detail_txt:
                        report.record_block(
                            file_str, display_version, b_label, entry.language,
                            [], [], [], skipped_reason=detail_txt if "安全" in detail_txt else "受 Know-How 密码保护（已按要求跳过）",
                        )
                    else:
                        report.skip_unverified(
                            file_str,
                            detail_txt,
                            display_version,
                            b_label,
                            entry.language,
                        )
                    checked_plcs.add(entry.plc)
                else:
                    checked_plcs.add(entry.plc)
                    try:
                        data = _read_bytes(exported.xml_path(entry))
                        _ver, blks, skip_note = parse_simatic_xml(
                            data, file_str, entry.plc, entry.group, display_version, scope_obj.tag_addresses
                        )
                        if skip_note:
                            report.record_block(file_str, display_version, b_label, "XML", [], [], [], skipped_reason=skip_note)
                        scope_obj.blocks.extend(blks)
                    except (ArchiveError, OSError, UnicodeError, ET.ParseError, ValueError) as err:
                        report.skip_unverified(file_str, f"导出块 XML 解析失败：{err}", display_version, b_label, entry.language)

            for plc_key, pscope in plc_scopes.items():
                for blk in pscope.blocks:
                    _evaluate_block(blk, report)
                audit_plc_scope(pscope, report)

            for plc in sorted(declared_plcs - checked_plcs):
                report.skip_unverified(file_str, "该 PLC 未导出任何可检查的程序块。", display_version, plc)
            if exported.failure and not fatal:
                report.skip_unverified(file_str, exported.failure, display_version)
            if start_cov == len(report.coverage):
                report.skip_unverified(file_str, "归档中未发现可检查的 PLC 程序块。", display_version)
    except (ArchiveError, OSError, UnicodeError) as err:
        report.skip_unverified(file_str, f"Openness 读取失败：{err}", display_version)


def _inspect_direct_tia(
    report: Report,
    path: Path,
    version: str,
    progress: Callable[[str], None],
    use_openness: bool,
    cancel_event: threading.Event | None,
):
    if use_openness and path.suffix.casefold().startswith(".zap"):
        _inspect_via_openness(report, path, version, progress, cancel_event)
        return

    try:
        scopes = read_tia_project_or_archive(path, version, progress)
        if not scopes or all(not s.blocks for s in scopes):
            report.skip_unverified(str(path), "工程中未发现可识别的 PLC 程序块。", f"V{version}" if version else "未标明")
            return
        total_blks = sum(len(s.blocks) for s in scopes)
        done = 0
        for pscope in scopes:
            for blk in pscope.blocks:
                if cancel_event is not None and cancel_event.is_set():
                    raise ScanCancelled("检查已取消。")
                done += 1
                if done == 1 or done % 40 == 0 or done == total_blks:
                    progress(f"正在静态分析 {path.name}  ({done}/{total_blks} 块)")
                _evaluate_block(blk, report)
            audit_plc_scope(pscope, report)
    except PlfReadError as err:
        if path.suffix.casefold().startswith(".zap") and version in {"18", "19", "20"} and use_openness:
            _inspect_via_openness(report, path, version, progress, cancel_event)
        else:
            report.skip_unverified(str(path), f"免 Openness 直读未完成：{err}", f"V{version}" if version else "未标明")


def _supported_loose_file(path: Path) -> bool:
    suf = path.suffix.casefold()
    return (
        suf in {".xml", ".scl", ".s7dcl", ".s7res", ".zap", ".plf"}
        or artifact_match(path) is not None
    )


def scan(
    paths: list[str],
    use_openness: bool = False,
    on_progress: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> Report:
    """Scan any combination of .zap*, .ap*, project directories, exported .xml, and .scl files."""
    profile = "PLC 程序本体与通用规范检查（Openness 导出模式）" if use_openness else "PLC 程序本体与通用规范检查（免 Openness 原生引擎）"
    report = Report(profile=profile)
    progress = on_progress if on_progress is not None else (lambda _msg: None)

    seen_inputs: set[str] = set()
    # Loose exported .xml / .scl files grouped by logical root scope so cross-block rules (PRJ001~005) work!
    loose_files_by_scope: dict[str, list[tuple[Path, str]]] = defaultdict(list)

    def check_cancel():
        if cancel_event is not None and cancel_event.is_set():
            raise ScanCancelled("检查已由用户停止。")

    def register_candidate(candidate: Path, scope_key: str, group_rel: str):
        check_cancel()
        try:
            norm_key = os.path.normcase(str(candidate.resolve()))
        except OSError as err:
            report.skip_unverified(str(candidate), f"路径无法访问：{err}")
            return
        if norm_key in seen_inputs:
            return
        seen_inputs.add(norm_key)
        report.files += 1

        art = artifact_match(candidate)
        suf = candidate.suffix.casefold()
        if art:
            ver = art.group(2).replace("_", ".")
            _inspect_direct_tia(report, candidate, ver, progress, use_openness, cancel_event)
            return
        if candidate.name.casefold() == "pedata.plf":
            _inspect_direct_tia(report, candidate, "", progress, False, cancel_event)
            return
        if suf == ".zap":
            _inspect_direct_tia(report, candidate, "", progress, False, cancel_event)
            return
        if suf in {".xml", ".scl"}:
            loose_files_by_scope[scope_key].append((candidate, group_rel))
            return
        if suf in {".s7dcl", ".s7res"}:
            report.skip_unverified(str(candidate), "SIMATIC SD (.s7dcl/.s7res) 暂未支持，请直接选择 .zap/.ap 工程或导出 XML/.scl。")
            return
        report.skip_unverified(str(candidate), "不支持的文件格式（支持 .zap*、.ap*、PEData.plf、SimaticML .xml、.scl）。")

    for raw in paths:
        check_cancel()
        p = Path(raw).absolute()
        if not p.exists():
            report.files += 1
            report.skip_unverified(str(p), "路径不存在。")
            continue

        if p.is_file():
            register_candidate(p, str(p.parent), "")
            continue

        # Directory handling: first check if `p` itself is an unpacked .ap* project root!
        ap_root = _find_ap_project_in_dir(p)
        if ap_root is not None:
            ap_file, ver = ap_root
            norm_key = os.path.normcase(str(ap_file.resolve()))
            if norm_key not in seen_inputs:
                seen_inputs.add(norm_key)
                report.files += 1
                _inspect_direct_tia(report, ap_file, ver, progress, False, cancel_event)
            continue

        # Traverse directory tree safely (following symlinks/junctions with realpath loop protection!)
        visited_real_dirs: set[str] = set()
        found_any = False
        prev_cov = len(report.coverage)

        def walk_dir(curr_dir: Path):
            nonlocal found_any
            check_cancel()
            try:
                real_d = os.path.normcase(os.path.realpath(curr_dir))
            except OSError as err:
                report.skip_unverified(str(curr_dir), f"无法读取目录：{err}")
                return
            if real_d in visited_real_dirs:
                return
            visited_real_dirs.add(real_d)

            # Check if a subdirectory itself is a complete .ap* project folder (do not recurse into its GSD/Logs XMLs!)
            sub_ap = _find_ap_project_in_dir(curr_dir)
            if sub_ap is not None and curr_dir != p:
                found_any = True
                ap_file, ver = sub_ap
                norm_k = os.path.normcase(str(ap_file.resolve()))
                if norm_k not in seen_inputs:
                    seen_inputs.add(norm_k)
                    report.files += 1
                    _inspect_direct_tia(report, ap_file, ver, progress, False, cancel_event)
                return

            try:
                entries = sorted(curr_dir.iterdir(), key=lambda item: item.name.casefold())
            except OSError as err:
                report.skip_unverified(str(curr_dir), f"无法遍历目录：{err}")
                return

            subdirs: list[Path] = []
            for entry in entries:
                if entry.is_dir():
                    subdirs.append(entry)
                elif entry.is_file() and _supported_loose_file(entry):
                    found_any = True
                    rel_parent = entry.parent.relative_to(p)
                    parts = rel_parent.parts
                    # Use top-level subfolder under selected folder as group/scope hint when appropriate
                    g_rel = "/".join(parts)
                    register_candidate(entry, str(p), g_rel)

            for sd in subdirs:
                walk_dir(sd)

        walk_dir(p)
        if not found_any and len(report.coverage) == prev_cov:
            report.skip_unverified(str(p), "目录中未找到 .zap* 归档、.ap* 工程、程序块 XML 或 .scl 源文件。")

    # Process loose .xml and .scl files in two passes per scope:
    # Pass 1: TagTables first (so symbolic names map to %I/%Q/%M), then blocks; Pass 2: block + cross-block rules
    for scope_key, file_entries in loose_files_by_scope.items():
        pscope = PlcScopeIR(plc_name="")
        xml_payloads: list[tuple[Path, str, bytes]] = []
        scl_payloads: list[tuple[Path, str, str]] = []

        total_loose = len(file_entries)
        for idx_f, (fpath, g_rel) in enumerate(file_entries, 1):
            check_cancel()
            if idx_f == 1 or idx_f % 50 == 0 or idx_f == total_loose:
                progress(f"正在读取导出文件  ({idx_f}/{total_loose})  {fpath.name}")
            try:
                raw_bytes = _read_bytes(fpath)
                if fpath.suffix.casefold() == ".xml":
                    # Harvest TagTables immediately
                    if b"SW.Tags.PlcTagTable" in raw_bytes[:2000]:
                        ver, _, skip_note = parse_simatic_xml(
                            raw_bytes, str(fpath), "", g_rel, "未标明", pscope.tag_addresses
                        )
                        if skip_note:
                            report.record_block(str(fpath), ver, fpath.stem, "变量表", [], [], [], skipped_reason=skip_note)
                    else:
                        xml_payloads.append((fpath, g_rel, raw_bytes))
                else:
                    src = _decode_text(raw_bytes)
                    if not src.strip() or "\x00" in src:
                        report.skip_unverified(str(fpath), "SCL 源文件为空或含二进制乱码。")
                    else:
                        scl_payloads.append((fpath, g_rel, src))
            except (OSError, UnicodeError, ET.ParseError, ValueError) as err:
                report.skip_unverified(str(fpath), f"文件读取或解析失败：{err}")

        for fpath, g_rel, raw_bytes in xml_payloads:
            check_cancel()
            try:
                ver, blks, skip_note = parse_simatic_xml(
                    raw_bytes, str(fpath), "", g_rel, "未标明", pscope.tag_addresses
                )
                if skip_note:
                    report.record_block(str(fpath), ver, fpath.stem, "XML", [], [], [], skipped_reason=skip_note)
                elif not blks:
                    report.skip_unverified(str(fpath), "未识别到 SimaticML PLC 程序块（可能为非程序块 XML）。", ver)
                else:
                    pscope.blocks.extend(blks)
            except (ET.ParseError, ValueError) as err:
                report.skip_unverified(str(fpath), f"XML 解析失败：{err}")

        for fpath, g_rel, src in scl_payloads:
            check_cancel()
            chunks = _split_scl_blocks(src)
            if len(chunks) <= 1:
                members = parse_scl_interface_headers(src)
                blk = BlockIR(
                    file=str(fpath),
                    version="未标明",
                    plc_name="",
                    group_path=g_rel,
                    name=fpath.stem,
                    kind="FC",
                    number=None,
                    language="SCL",
                    members=members,
                    scl_units=[SclUnitIR(location="", source=src, is_full_block=True)],
                )
                pscope.blocks.append(blk)
            else:
                for line_off, chunk in chunks:
                    m_hdr = __import__("re").match(
                        r'^\s*(FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK)\s+"?([^"\s:;]+)"?',
                        chunk,
                        __import__("re").IGNORECASE,
                    )
                    bkind = "FB" if (m_hdr and m_hdr.group(1).upper() == "FUNCTION_BLOCK") else "OB" if (m_hdr and m_hdr.group(1).upper() == "ORGANIZATION_BLOCK") else "FC"
                    bname = m_hdr.group(2) if m_hdr else fpath.stem
                    members = parse_scl_interface_headers(chunk)
                    loc_prefix = f"文件第 {line_off + 1} 行起" if line_off else ""
                    pscope.blocks.append(BlockIR(
                        file=str(fpath),
                        version="未标明",
                        plc_name="",
                        group_path=g_rel,
                        name=bname,
                        kind=bkind,
                        number=None,
                        language="SCL",
                        members=members,
                        scl_units=[SclUnitIR(location=loc_prefix, source=chunk, is_full_block=True)],
                    ))

        total_b = len(pscope.blocks)
        for idx_b, blk in enumerate(pscope.blocks, 1):
            check_cancel()
            if idx_b == 1 or idx_b % 50 == 0 or idx_b == total_b:
                progress(f"正在静态检查程序块  ({idx_b}/{total_b})  {blk.name}")
            _evaluate_block(blk, report)

        audit_plc_scope(pscope, report)

    report.findings.sort(key=lambda item: (SEVERITIES.index(item.severity), item.code, item.block, item.location))
    return report


def main() -> int:
    parser = argparse.ArgumentParser(
        description="离线静态检查博途 .zap* 归档、.ap* 原生工程、SimaticML XML 和 .scl 源文件（默认免 Openness 直读）。"
    )
    parser.add_argument("paths", nargs="+", help=".zap* 归档、.ap* 工程、XML/SCL 文件或目录")
    parser.add_argument("--xlsx", type=Path, help="导出极简三表 Excel (.xlsx) 检查报告")
    parser.add_argument("--csv", type=Path, help="导出 UTF-8 BOM CSV 检查报告")
    parser.add_argument(
        "--use-openness",
        action="store_true",
        help="可选：强制调用本机同版本博途 Openness 解档导出（默认关闭，直接免 Openness 秒读）",
    )
    args = parser.parse_args()

    report = scan(
        args.paths,
        use_openness=args.use_openness,
        on_progress=lambda msg: print(msg, flush=True),
    )
    print(report.profile)
    print(report.summary())

    try:
        if args.xlsx:
            write_xlsx(report, args.xlsx)
            print(f"已导出 Excel 报告：{args.xlsx}")
        if args.csv:
            write_csv(report, args.csv)
            print(f"已导出 CSV 报告：{args.csv}")
    except (OSError, ValueError) as err:
        parser.exit(1, f"报告保存失败：{err}\n")

    if not args.xlsx and not args.csv:
        for row in report.findings:
            print(f"{row.severity} {row.code} | {row.block} | {row.location} | {row.detail}")

    if any(r.severity in {"错误", "不合规"} for r in report.findings):
        return 2
    if not report.coverage or any(r.status in {"未核验", "部分检查"} for r in report.coverage):
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
