"""Static topology, reachability, alternation, and parallel-branch deadlock checks for S7-GRAPH."""

from __future__ import annotations

from collections import defaultdict

from lad_rules import analyze_network_dag, check_clause_contradictions_and_duplicates
from models import BlockIR, GraphNodeIR, GraphSeqIR


RULES = {
    "GR000": "GRAPH 格式或跨顺序器结构未覆盖",
    "GR001": "同一顺序器内的步、转换或分支编号重复",
    "GR002": "连接引用了未声明的节点，或节点被标记为缺失",
    "GR003": "顺序器未声明任何初始步(Init)",
    "GR004": "从任一初始步均无静态连接路径可达（孤立步/转换）",
    "GR005": "节点缺少后继连接且无显式结束符",
    "GR006": "转换条件直连电源轨（无等待条件）或被常通/常断信号短接",
    "GR007": "转换条件串联支路存在正反触点矛盾或重复串联",
    "GR008": "顺控连接违反“步(Step) ↔ 转换(Transition)”严格交替原则",
    "GR009": "并行分支(SimBegin/AND)存在无法抵达并行汇合点(SimEnd)的支路（汇合死锁）",
}

NODE_LABELS = {
    "Step": "步 S",
    "Transition": "转换 T",
    "Branch": "分支 B",
}


def _fmt_node(seq_loc: str, key: tuple[str, int], node: GraphNodeIR | None = None) -> str:
    kind, num = key
    base = f"{NODE_LABELS.get(kind, kind)}{num}"
    if node is not None and node.name:
        base = f"{base} ({node.name})"
    return f"{seq_loc} / {base}"


def _audit_transition_network(seq_loc: str, key: tuple[str, int], node: GraphNodeIR) -> list[tuple[str, str, str, str]]:
    findings: list[tuple[str, str, str, str]] = []
    net = node.transition_net
    if net is None or not net.parts:
        return findings
    loc = _fmt_node(seq_loc, key, node)
    tr_coils = [uid for uid, p in net.parts.items() if p.gate == "TrCoil"]
    if len(tr_coils) != 1:
        return findings
    coil_uid = tr_coils[0]

    pin_paths, dag_findings = analyze_network_dag(net)
    for code, sev, _nloc, detail in dag_findings:
        mapped_code = "GR006" if code == "LAD005" else code
        findings.append((mapped_code, sev, loc, detail))

    clauses = pin_paths.get((coil_uid, "in"))
    if clauses is None:
        return findings

    if any(len(c) == 0 for c in clauses):
        findings.append((
            "GR006",
            "复核",
            loc,
            "转换线圈与电源轨直连（无任何等待条件），前一步激活后将立即跳步。",
        ))
        return findings

    # Check if every clause is purely AlwaysTRUE or purely AlwaysFALSE
    all_const_true = bool(clauses) and all(
        all(lit[0].startswith("__TRUE__:") and not lit[2] for lit in c)
        for c in clauses
    )
    all_const_false = bool(clauses) and all(
        any(lit[0].startswith("__FALSE__:") for lit in c)
        for c in clauses
    )
    if all_const_true:
        findings.append((
            "GR006",
            "不合规",
            loc,
            f"转换条件仅接入了常通信号（{clauses[0][0][1]}），疑似现场调试强制短接跳步未恢复。",
        ))
    elif all_const_false:
        findings.append((
            "GR006",
            "不合规",
            loc,
            "转换条件被常断信号锁死，永远无法触发跳步。",
        ))

    for lcode, sev, _lloc, detail in check_clause_contradictions_and_duplicates(clauses, loc):
        if lcode in {"LAD002", "LAD003"}:
            findings.append(("GR007", sev, loc, detail))

    return findings


def _audit_single_sequence(seq: GraphSeqIR, multi_seq: bool) -> list[tuple[str, str, str, str]]:
    findings: list[tuple[str, str, str, str]] = []
    if seq.parse_error:
        return [("GR000", "未核验", seq.location, f"{seq.parse_error}，未执行 GRAPH 拓扑检查。")]

    valid_nodes: dict[tuple[str, int], GraphNodeIR] = {}
    for (kind, num), node in seq.nodes.items():
        if kind.startswith("DUP_"):
            orig_kind = node.kind
            findings.append((
                "GR001",
                "错误",
                _fmt_node(seq.location, (orig_kind, num), node),
                "相同类型的节点编号在同一顺序器内重复声明。",
            ))
            continue
        valid_nodes[(kind, num)] = node
        if node.is_missing:
            findings.append((
                "GR002",
                "错误",
                _fmt_node(seq.location, (kind, num), node),
                "导出文件将该节点标记为缺失(IsMissing)。",
            ))

    steps = [k for k in valid_nodes if k[0] == "Step"]
    if not steps:
        return findings + [("GR000", "未核验", seq.location, "顺序器中没有步节点。")]

    outgoing: dict[tuple[str, int], list[tuple[tuple[str, int] | None, bool]]] = defaultdict(list)
    cross_seq_gap = False

    for conn in seq.connections:
        conn_loc = f"{seq.location} / 连接 {conn.index}"
        if conn.src is None:
            continue
        for ep in (conn.src, conn.dst):
            if ep is None or ep in valid_nodes:
                continue
            if multi_seq:
                cross_seq_gap = True
                findings.append((
                    "GR000",
                    "未核验",
                    conn_loc,
                    f"{NODE_LABELS.get(ep[0], ep[0])}{ep[1]} 未在本顺序器声明，跨顺序器连接未核验。",
                ))
            else:
                findings.append((
                    "GR002",
                    "错误",
                    conn_loc,
                    f"连接引用了未声明的 {NODE_LABELS.get(ep[0], ep[0])}{ep[1]}。",
                ))
        if conn.src in valid_nodes and (conn.dst is None or conn.dst in valid_nodes):
            outgoing[conn.src].append((conn.dst, conn.is_jump))

    # Check transition internal conditions on all declared transitions regardless of topology errors
    for key, node in valid_nodes.items():
        if key[0] == "Transition":
            findings.extend(_audit_transition_network(seq.location, key, node))

    # GR008: Step <-> Transition strict alternation (expanding through Branch nodes)
    for key, node in valid_nodes.items():
        if key[0] not in {"Step", "Transition"}:
            continue
        # BFS across intermediate Branch nodes to immediate Step/Transition successors
        b_queue = [dst for dst, _ in outgoing.get(key, ()) if dst is not None]
        seen_b: set[tuple[str, int]] = set()
        while b_queue:
            cur = b_queue.pop()
            if cur[0] == "Branch":
                if cur not in seen_b:
                    seen_b.add(cur)
                    b_queue.extend(dst for dst, _ in outgoing.get(cur, ()) if dst is not None)
            elif cur[0] == key[0]:
                findings.append((
                    "GR008",
                    "错误",
                    _fmt_node(seq.location, key, node),
                    f"{NODE_LABELS[key[0]]}{key[1]} 直接连向了同类型的 {NODE_LABELS[cur[0]]}{cur[1]}，违反步与转换交替规则。",
                ))

    # GR003 / GR004 / GR005: Init steps, reachability, and dangling ends
    init_steps = [k for k in steps if valid_nodes[k].is_init]
    if not init_steps:
        findings.append((
            "GR003",
            "不合规",
            seq.location,
            "顺序器没有标记为初始步(Init)的入口步。",
        ))
    else:
        visited = set(init_steps)
        stack = list(init_steps)
        while stack:
            cur = stack.pop()
            for dst, _ in outgoing.get(cur, ()):
                if dst is not None and dst not in visited:
                    visited.add(dst)
                    stack.append(dst)

        if not cross_seq_gap:
            for key, node in valid_nodes.items():
                nloc = _fmt_node(seq.location, key, node)
                if key not in visited:
                    findings.append((
                        "GR004",
                        "不合规",
                        nloc,
                        "从任一初始步均无静态连接路径可达此节点，请核对顺控连线或外部置步。",
                    ))
                elif not outgoing.get(key):
                    findings.append((
                        "GR005",
                        "不合规",
                        nloc,
                        "该节点没有后继连接且无显式终点，执行到此将停滞。",
                    ))

    # GR009: Simultaneous branch (SimBegin / AND) leg escaping without passing through SimEnd
    sim_ends = {k for k, n in valid_nodes.items() if k[0] == "Branch" and n.branch_type == "SimEnd"}
    if sim_ends:
        # Precompute which nodes can reach at least one SimEnd without traversing an explicit Jump back to Init
        init_set = set(init_steps)
        for key, node in valid_nodes.items():
            if key[0] != "Branch" or node.branch_type != "SimBegin":
                continue
            legs = [dst for dst, _ in outgoing.get(key, ()) if dst is not None]
            if len(legs) < 2:
                continue
            escaped_legs: list[str] = []
            for leg_start in legs:
                # Can leg_start reach any SimEnd using non-init-reset paths?
                q = [leg_start]
                seen_leg = {leg_start}
                reaches_sim_end = False
                while q:
                    curr = q.pop()
                    if curr in sim_ends:
                        reaches_sim_end = True
                        break
                    for nxt, is_jmp in outgoing.get(curr, ()):
                        if nxt is None:
                            continue
                        # Jumping directly back to an Init step resets/escapes without hitting SimEnd
                        if is_jmp and nxt in init_set:
                            continue
                        if nxt not in seen_leg:
                            seen_leg.add(nxt)
                            q.append(nxt)
                if not reaches_sim_end:
                    escaped_legs.append(f"{NODE_LABELS.get(leg_start[0], leg_start[0])}{leg_start[1]}")
            if escaped_legs:
                findings.append((
                    "GR009",
                    "错误",
                    _fmt_node(seq.location, key, node),
                    f"并行分支(AND)的子支路 {', '.join(escaped_legs)} 无法抵达任何并行汇合点(SimEnd)即跳出或终止，将导致汇合永久死锁。",
                ))

    return findings


def audit_block_graph(block: BlockIR) -> list[tuple[str, str, str, str]]:
    """Run all GRAPH topology and transition checks on block.graph_sequences."""
    findings: list[tuple[str, str, str, str]] = []
    multi = len(block.graph_sequences) > 1

    # Also append any PreOperations / PostOperations LAD networks stored on GraphSeqIR into block.lad_networks
    # so they automatically receive full LAD + Call + Double-Coil inspection!
    existing_locs = {n.location for n in block.lad_networks}
    for seq in block.graph_sequences:
        findings.extend(_audit_single_sequence(seq, multi))
        for pnet in (*seq.pre_networks, *seq.post_networks):
            if pnet.location not in existing_locs:
                existing_locs.add(pnet.location)
                block.lad_networks.append(pnet)

    return findings
