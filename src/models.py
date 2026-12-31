"""Unified intermediate representation (IR) and report models for offline TIA Portal PLC audit."""

from __future__ import annotations

from dataclasses import dataclass, field


SEVERITIES = ("错误", "不合规", "复核", "未核验")
COVERAGE_STATUSES = ("已检查", "部分检查", "跳过", "未核验")

TIMER_TYPES = frozenset({
    "TON", "TOF", "TP", "TONR",
    "TON_TIME", "TOF_TIME", "TP_TIME", "TONR_TIME",
    "TON_LTIME", "TOF_LTIME", "TP_LTIME", "TONR_LTIME",
    "IEC_TIMER", "IEC_LTIMER",
})

EDGE_TYPES = frozenset({
    "R_TRIG", "F_TRIG", "P_TRIG", "N_TRIG",
})

COUNTER_TYPES = frozenset({
    "CTU", "CTD", "CTUD", "S_CU", "S_CD", "S_CUD",
})

BISTABLE_TYPES = frozenset({
    "SR", "RS",
})


@dataclass(frozen=True)
class SymbolRef:
    """Normalized variable, address, constant, or instance reference."""
    canonical: str
    display: str
    scope: str          # "global" | "local" | "const" | "inst" | "block" | "unknown"
    section: str = ""   # "Input" | "Output" | "InOut" | "Static" | "Temp" | "Return" | "Constant" | ""
    datatype: str = ""
    is_dynamic_index: bool = False
    const_value: str | None = None
    phys_addr: str = ""

    @property
    def is_always_true(self) -> bool:
        if self.const_value is not None and self.const_value.upper() in {"TRUE", "BOOL#TRUE"}:
            return True
        low = self.display.strip('"').casefold()
        return low in {"true", "alwaystrue", "always_true", "常通", "系统常通"}

    @property
    def is_always_false(self) -> bool:
        if self.const_value is not None and self.const_value.upper() in {"FALSE", "BOOL#FALSE"}:
            return True
        low = self.display.strip('"').casefold()
        return low in {"false", "alwaysfalse", "always_false", "常断", "系统常断"}

    @property
    def write_key(self) -> str:
        """Key used for duplicate-coil and cross-block write conflict matching."""
        if self.phys_addr:
            return f"addr:{self.phys_addr.casefold()}"
        return self.canonical


@dataclass
class MemberDecl:
    name: str
    section: str
    datatype: str
    array_bounds: tuple[tuple[int, int], ...] = ()


@dataclass
class LadPartIR:
    uid: str
    gate: str
    negated_pins: frozenset[str] = frozenset()
    pins: dict[str, SymbolRef] = field(default_factory=dict)
    call_target: str = ""
    call_kind: str = ""  # "FB" | "FC" | "TIMER" | "EDGE" | "INSTR" | ""
    instance_sym: SymbolRef | None = None


@dataclass
class LadNetWireIR:
    """One electrical net connecting multiple (part_uid, pin_name) endpoints.
    Powerrail is represented as ('__RAIL__', 'out').
    """
    endpoints: tuple[tuple[str, str], ...]


@dataclass
class LadNetworkIR:
    location: str
    title: str = ""
    parts: dict[str, LadPartIR] = field(default_factory=dict)
    wires: list[LadNetWireIR] = field(default_factory=list)


@dataclass
class SclUnitIR:
    location: str
    source: str
    is_full_block: bool = True


@dataclass
class GraphNodeIR:
    kind: str       # "Step" | "Transition" | "Branch"
    number: int
    name: str = ""
    is_init: bool = False
    is_missing: bool = False
    branch_type: str = ""  # "AltBegin" | "AltEnd" | "SimBegin" | "SimEnd" | ""
    transition_net: LadNetworkIR | None = None


@dataclass
class GraphConnIR:
    index: int
    src: tuple[str, int] | None
    dst: tuple[str, int] | None  # None indicates EndConnection
    is_jump: bool = False


@dataclass
class GraphSeqIR:
    location: str
    nodes: dict[tuple[str, int], GraphNodeIR] = field(default_factory=dict)
    connections: list[GraphConnIR] = field(default_factory=list)
    pre_networks: list[LadNetworkIR] = field(default_factory=list)
    post_networks: list[LadNetworkIR] = field(default_factory=list)
    parse_error: str = ""


@dataclass
class CallRecord:
    plc_name: str
    caller_block: str
    caller_key: str
    location: str
    callee_name: str
    callee_key: str
    callee_kind: str          # "FB" | "FC" | "TIMER" | "EDGE"
    instance_canonical: str = ""
    instance_display: str = ""
    in_conditional: bool = False


@dataclass
class WriteRecord:
    plc_name: str
    block_label: str
    block_key: str
    location: str
    write_kind: str           # "coil" | "scoil" | "rcoil" | "pcoil" | "ncoil" | "edge_bit"
    symbol: SymbolRef
    part_uid: str = ""


@dataclass
class BlockIR:
    file: str
    version: str
    plc_name: str
    group_path: str
    name: str
    kind: str                 # "OB" | "FB" | "FC" | "DB" | "实例 DB" | "ArrayDB" | "UDT" | "变量表"
    number: int | None
    language: str
    is_know_how_protected: bool = False
    is_safety: bool = False
    members: dict[str, MemberDecl] = field(default_factory=dict)
    lad_networks: list[LadNetworkIR] = field(default_factory=list)
    scl_units: list[SclUnitIR] = field(default_factory=list)
    graph_sequences: list[GraphSeqIR] = field(default_factory=list)
    empty_networks: int = 0
    unsupported_notes: list[str] = field(default_factory=list)
    calls: list[CallRecord] = field(default_factory=list)
    writes: list[WriteRecord] = field(default_factory=list)

    @property
    def block_key(self) -> str:
        return self.name.strip('"').casefold()

    @property
    def label(self) -> str:
        tag = f"{self.name} [{self.kind}{self.number}]" if self.number is not None else f"{self.name} [{self.kind}]"
        prefix = " / ".join(p for p in (self.plc_name, self.group_path) if p)
        return f"{prefix} / {tag}" if prefix else tag


@dataclass
class PlcScopeIR:
    plc_name: str
    blocks: list[BlockIR] = field(default_factory=list)
    tag_addresses: dict[str, str] = field(default_factory=dict)  # tag_name.casefold() -> "%Q0.0"


@dataclass(frozen=True)
class Finding:
    severity: str
    code: str
    file: str
    version: str
    block: str
    location: str
    detail: str


@dataclass(frozen=True)
class Coverage:
    file: str
    version: str
    block: str
    language: str
    status: str
    detail: str


@dataclass
class Report:
    profile: str = "PLC 程序本体与通用规范检查（免 Openness 原生引擎）"
    files: int = 0
    findings: list[Finding] = field(default_factory=list)
    coverage: list[Coverage] = field(default_factory=list)

    def add_finding(self, severity: str, code: str, file: str, version: str, block: str, location: str, detail: str):
        self.findings.append(Finding(severity, code, file, version, block, location, detail))

    def record_block(
        self,
        file: str,
        version: str,
        block: str,
        language: str,
        checks: list[str],
        findings: list[tuple[str, str, str, str]],
        missing: list[str],
        notes: list[str] = (),
        skipped_reason: str = "",
    ):
        if skipped_reason and not checks and not missing:
            self.coverage.append(Coverage(file, version, block, language, "跳过", skipped_reason))
            return

        checked = "、".join(dict.fromkeys(checks))
        observed = list(dict.fromkeys(missing))
        if any(sev == "未核验" for _, sev, _, _ in findings) and not observed:
            observed = ["部分规则缺少所需结构，请查看问题明细"]
        if checked and observed:
            status = "部分检查"
        elif checked:
            status = "已检查"
        else:
            status = "未核验"
        parts = [f"已运行 {checked}"] if checked else []
        parts.extend(observed)
        parts.extend(notes)
        self.coverage.append(Coverage(file, version, block, language, status, "。".join(parts)))
        for code, sev, loc, det in findings:
            self.findings.append(Finding(sev, code, file, version, block, loc, det))

    def skip_unverified(self, file: str, detail: str, version: str = "未标明", block: str = "", language: str = ""):
        self.record_block(
            file, version, block, language,
            checks=[],
            findings=[("INPUT", "未核验", "", detail)],
            missing=[detail],
        )

    def summary(self) -> str:
        checked = sum(r.status in {"已检查", "部分检查"} for r in self.coverage)
        partial = sum(r.status == "部分检查" for r in self.coverage)
        skipped = sum(r.status == "跳过" for r in self.coverage)
        counts = {sev: 0 for sev in SEVERITIES}
        for row in self.findings:
            if row.severity in counts:
                counts[row.severity] += 1
        stat_text = "  ·  ".join(f"{k} {v}" for k, v in counts.items())
        skip_note = f"  ·  跳过数据块/空块 {skipped}" if skipped else ""
        return f"{self.files} 个输入  ·  检查代码 {checked} 项（部分 {partial}）{skip_note}  ·  {stat_text}"
