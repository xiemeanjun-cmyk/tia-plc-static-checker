"""Optional TIA Portal Openness archive export fallback (--use-openness only).

By default, .zap* and .ap* files are analyzed directly via plf_reader.py WITHOUT Openness.
When --use-openness is explicitly requested:
- Uses `TIA_AUDIT_WORK_DIR` when set, otherwise falls back to the system temp directory.
- Passes the original archive directly without double-copying large .zap files.
- Supports cancellation and timeout with clean process-tree termination.
"""

from __future__ import annotations

import csv
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator


ARTIFACT_VERSION = re.compile(r"\.(ap|zap)(\d+(?:[_.]\d+)?)$", re.IGNORECASE)
COMPATIBLE_ADAPTERS = {"18", "19", "20"}
_APP_ROOT = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent.parent
)
NATIVE_DIR = _APP_ROOT / "native"
MANIFEST_FIELDS = ("status", "plc", "group", "block", "language", "file", "detail")


class ArchiveError(Exception):
    pass


@dataclass(frozen=True)
class ExportEntry:
    status: str
    plc: str
    group: str
    block: str
    language: str
    file: str
    detail: str


@dataclass(frozen=True)
class ArchiveExport:
    directory: Path
    entries: list[ExportEntry]
    failure: str = ""

    def xml_path(self, entry: ExportEntry) -> Path:
        path = (self.directory / entry.file).resolve()
        allowed = self.directory.resolve() / "exports"
        if path.suffix.casefold() != ".xml" or not path.is_relative_to(allowed):
            raise ArchiveError("导出清单中的 XML 路径无效。")
        return path


def artifact_match(path: Path) -> re.Match | None:
    return ARTIFACT_VERSION.search(path.name)


def default_work_root() -> str | None:
    env_dir = os.environ.get("TIA_AUDIT_WORK_DIR")
    if env_dir:
        Path(env_dir).mkdir(parents=True, exist_ok=True)
        return env_dir
    return None


def api_directory(version: str) -> Path:
    if os.name != "nt":
        raise ArchiveError("Openness 导出需要 Windows 系统。")
    import winreg

    key = rf"SOFTWARE\Siemens\Automation\Openness\{version}.0\PublicAPI\{version}.0.0.0"
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | view) as installed:
                value, _ = winreg.QueryValueEx(installed, "Siemens.Engineering")
            assembly = Path(os.path.expandvars(value))
            if assembly.is_file():
                return assembly.parent
        except OSError:
            continue
    raise ArchiveError(f"未发现 V{version} 的 Openness 公共 API。")


def read_manifest(path: Path) -> list[ExportEntry]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream, delimiter="\t")
        if tuple(rows.fieldnames or ()) != MANIFEST_FIELDS:
            raise ArchiveError("自动导出清单的字段不完整。")
        entries = []
        for row in rows:
            if None in row or any(v is None for v in row.values()):
                raise ArchiveError("自动导出清单有不完整记录。")
            if row["status"] not in {"exported", "failed", "plc", "fatal"}:
                raise ArchiveError("自动导出清单存在未识别状态。")
            entries.append(ExportEntry(**row))
        return entries


def _kill_process_tree(pid: int):
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )


@contextmanager
def export_archive(
    archive: Path,
    version: str,
    on_progress: Callable[[str], None],
    cancel_event: threading.Event | None = None,
    timeout_sec: int = 600,
) -> Iterator[ArchiveExport]:
    if version not in COMPATIBLE_ADAPTERS:
        raise ArchiveError(f"Openness 辅助组件仅覆盖 V18/V19/V20（请直接用默认的免 Openness 模式扫描）。")
    adapter = NATIVE_DIR / f"v{version}" / "ArchiveExport.exe"
    if not adapter.is_file():
        raise ArchiveError(f"未找到 V{version} 的 ArchiveExport.exe。")
    public_api = api_directory(version)
    work_root = default_work_root()

    with tempfile.TemporaryDirectory(prefix=f"ta{version}-", dir=work_root, ignore_cleanup_errors=True) as tmp:
        session = Path(tmp).resolve() / "s"
        session.mkdir(parents=True, exist_ok=True)
        on_progress(f"正在通过 Openness V{version} 还原并导出程序块  {archive.name}")

        proc = subprocess.Popen(
            [str(adapter), str(archive.resolve()), str(session), str(public_api)],
            cwd=session,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        start_ts = time.monotonic()
        try:
            while proc.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    _kill_process_tree(proc.pid)
                    raise ArchiveError("已由用户取消 Openness 导出。")
                if time.monotonic() - start_ts > timeout_sec:
                    _kill_process_tree(proc.pid)
                    raise ArchiveError(f"Openness 导出超过 {timeout_sec} 秒未响应（请检查是否有弹窗被遮挡，或改用默认免 Openness 直读模式）。")
                time.sleep(0.2)
            out_str, err_str = proc.communicate(timeout=5)
        except Exception:
            if proc.poll() is None:
                _kill_process_tree(proc.pid)
            raise

        manifest = session / "manifest.tsv"
        if not manifest.is_file():
            detail = f"退出码 {proc.returncode}。{(err_str or out_str).strip()[-800:]}"
            raise ArchiveError(f"博途 Openness 未生成导出清单。{detail}")
        entries = read_manifest(manifest)
        failure = f"Openness 退出码 {proc.returncode}。" if proc.returncode != 0 else ""
        yield ArchiveExport(session, entries, failure)
