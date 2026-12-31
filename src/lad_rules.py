"""General DAG energy-flow analyzer and intra-block LAD/FBD static checks."""

from __future__ import annotations

from collections import defaultdict

from models import BlockIR, CallRecord, LadNetworkIR, LadPartIR, SymbolRef, WriteRecord


RULES = {
    "LAD001": "同一块内多个普通线圈重复写入同一变量（双线圈）",
    "LAD002": "串联支路中同一变量的常开与常闭触点矛盾（死支路）",
    "LAD003": "串联支路中重复串联同一变量的同极性触点",
    "LAD004": "相同的触发条件同时驱动同一变量的置位(S)与复位(R)",
    "LAD005": "常通信号(AlwaysTRUE)并联短接旁路了有效逻辑触点",
    "LAD006": "比较指令两侧接入了完全相同的变量或常量",
}

MAX_PATHS_PER_PIN = 64

OVERWRITE_COILS = {"Coil", "PCoil", "NCoil"}
LATCH_COILS = {"SCoil", "RCoil"}
EDGE_GATES = {"PContact", "NContact", "PBox", "NBox"}
COMPARE_GATES = {"Eq", "Ne", "Lt", "Le", "Gt", "Ge"}

# Literal along a rung path: (var_key, display, negated, source_uid, is_dynamic)
Literal = tuple[str, str, bool, str, bool]
PathClause = tuple[Literal, ...]


def _input_pins_of(part: LadPartIR) -> tuple[str, ...]:
    g = part.gate
    if g in {"O", "A"}:
        # Collect all wired in* pins
        return tuple(sorted(p for p in part.pins_wired_in)) if hasattr(part, "pins_wired_in") else ()
    if g in {"Contact", "Not", "Coil", "SCoil", "RCoil", "PCoil", "NCoil", "TrCoil", "SvCoil", "IlCoil", "PBox", "NBox"}:
        return ("in",)
    if g in {"PContact", "NContact"}:
        return ("pre", "in")
    if g in COMPARE_GATES:
        return ("pre", "in")
    return ("en", "pre", "in")


def _output_pins_of(part: LadPartIR) -> tuple[str, ...]:
    g = part.gate
    if g in {"Contact", "PContact", "NContact", "PBox", "NBox", "O", "A", "Not"} or g in COMPARE_GATES:
        return ("out",)
    if g in OVERWRITE_COILS | LATCH_COILS | {"TrCoil", "SvCoil", "IlCoil"}:
        return ("out",)
    return ("eno", "out")


def analyze_network_dag(net: LadNetworkIR) -> tuple[dict[tuple[str, str], list[PathClause] | None], list[tuple[str, str, str, str]]]:
    """Propagate DNF energy-flow clauses from Powerrail ('__RAIL__', 'out') across a LAD/FBD network.

    Returns:
      - pin_paths: mapping (part_uid, pin_name) -> list of PathClauses, or None if path count overflowed.
      - local_findings: list of (code, severity, location, detail) detected directly on merge/compare nodes.
    """
    findings: list[tuple[str, str, str, str]] = []

    # Build electrical net adjacency: each wire net has drivers (rail or part output pins) and receivers (part input pins)
    part_out_set: dict[str, set[str]] = {uid: set(_output_pins_of(p)) for uid, p in net.parts.items()}
    in_pins_seen: dict[str, set[str]] = defaultdict(set)

    # Map each receiver (uid, in_pin) -> list of driver (src_uid, src_out_pin)
    drivers_for: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)

    for wire in net.wires:
        drivers: list[tuple[str, str]] = []
        receivers: list[tuple[str, str]] = []
        for uid, pin in wire.endpoints:
            if uid == "__RAIL__":
                drivers.append(("__RAIL__", "out"))
            elif uid in net.parts:
                p = net.parts[uid]
                if p.gate in {"O", "A"} and pin.startswith("in"):
                    receivers.append((uid, pin))
                    in_pins_seen[uid].add(pin)
                elif pin in part_out_set[uid]:
                    drivers.append((uid, pin))
                else:
                    receivers.append((uid, pin))
                    in_pins_seen[uid].add(pin)
        for rcv in receivers:
            for drv in drivers:
                if drv not in drivers_for[rcv]:
                    drivers_for[rcv].append(drv)

    memo_pin: dict[tuple[str, str], list[PathClause] | None] = {("__RAIL__", "out"): [()]}
    visiting: set[tuple[str, str]] = set()
    reported_bypass: set[str] = set()

    def _check_or_bypass(branch_path_lists: list[list[PathClause] | None], merge_key: str):
        if merge_key in reported_bypass or len(branch_path_lists) < 2:
            return
        if any(bl is None for bl in branch_path_lists):
            return
        always_true_disp = ""
        has_real_logic = False
        for bl in branch_path_lists:
            if not bl:
                continue
            for clause in bl:
                if not clause:
                    always_true_disp = "直连旁路"
                elif all(lit[0].startswith("__TRUE__:") and not lit[2] for lit in clause):
                    always_true_disp = clause[0][1]
                elif any(not lit[0].startswith(("__TRUE__:", "__FALSE__:")) for lit in clause):
                    has_real_logic = True
        if always_true_disp and has_real_logic:
            reported_bypass.add(merge_key)
            findings.append((
                "LAD005",
                "不合规",
                net.location,
                f"并联支路中存在常通短接（{always_true_disp}）直接旁路了其他逻辑触点，疑似调试短接未拆除。",
            ))

    def get_pin_paths(uid: str, pin: str) -> list[PathClause] | None:
        key = (uid, pin)
        if key in memo_pin:
            return memo_pin[key]
        if key in visiting:
            return []
        visiting.add(key)

        drvs = drivers_for.get(key, [])
        if not drvs:
            visiting.remove(key)
            memo_pin[key] = []
            return []

        branch_lists = [get_driver_paths(duid, dpin) for duid, dpin in drvs]
        if len(branch_lists) > 1:
            _check_or_bypass(branch_lists, f"wire:{uid}:{pin}")

        combined: list[PathClause] = []
        for bl in branch_lists:
            if bl is None:
                visiting.remove(key)
                memo_pin[key] = None
                return None
            combined.extend(bl)
            if len(combined) > MAX_PATHS_PER_PIN:
                visiting.remove(key)
                memo_pin[key] = None
                return None

        visiting.remove(key)
        memo_pin[key] = combined
        return combined

    def get_driver_paths(uid: str, out_pin: str) -> list[PathClause] | None:
        key = (uid, out_pin)
        if key in memo_pin:
            return memo_pin[key]
        if uid == "__RAIL__":
            return [()]
        part = net.parts.get(uid)
        if part is None:
            return []
        if key in visiting:
            return []
        visiting.add(key)

        g = part.gate
        result: list[PathClause] | None = []

        if g == "O":
            in_pins = sorted(in_pins_seen.get(uid, ()))
            branch_lists = [get_pin_paths(uid, ip) for ip in in_pins]
            _check_or_bypass(branch_lists, f"partO:{uid}")
            merged: list[PathClause] = []
            overflow = False
            for bl in branch_lists:
                if bl is None:
                    overflow = True
                    break
                merged.extend(bl)
                if len(merged) > MAX_PATHS_PER_PIN:
                    overflow = True
                    break
            result = None if overflow else merged

        elif g == "A":
            in_pins = sorted(in_pins_seen.get(uid, ()))
            acc: list[PathClause] | None = [()]
            for ip in in_pins:
                sub = get_pin_paths(uid, ip)
                if sub is None or acc is None:
                    acc = None
                    break
                nxt: list[PathClause] = []
                for c1 in acc:
                    for c2 in sub:
                        nxt.append(c1 + c2)
                        if len(nxt) > MAX_PATHS_PER_PIN:
                            acc = None
                            break
                    if acc is None:
                        break
                if acc is not None:
                    acc = nxt
            result = acc

        elif g == "Contact":
            upstream = get_pin_paths(uid, "in")
            op = part.pins.get("operand")
            neg = "operand" in part.negated_pins
            if upstream is None:
                result = None
            elif op is None:
                result = upstream
            else:
                if op.is_always_true and not neg or op.is_always_false and neg:
                    lit: Literal = (f"__TRUE__:{op.write_key}", f"NOT {op.display}" if neg else op.display, False, uid, False)
                elif op.is_always_false and not neg or op.is_always_true and neg:
                    lit = (f"__FALSE__:{op.write_key}", f"NOT {op.display}" if neg else op.display, False, uid, False)
                else:
                    lit = (op.write_key, op.display, neg, uid, op.is_dynamic_index)
                result = [clause + (lit,) for clause in upstream]

        elif g in {"PContact", "NContact"}:
            up_pre = get_pin_paths(uid, "pre")
            up_in = get_pin_paths(uid, "in")
            upstream = up_pre if (up_pre is None or up_pre) else up_in
            op = part.pins.get("operand")
            if upstream is None:
                result = None
            elif op is None:
                result = upstream
            else:
                lit = (f"edge:{g}:{op.write_key}", f"{g}({op.display})", False, uid, op.is_dynamic_index)
                result = [clause + (lit,) for clause in upstream]

        elif g in COMPARE_GATES:
            up_pre = get_pin_paths(uid, "pre")
            up_in = get_pin_paths(uid, "in")
            upstream = up_pre if (up_pre is None or up_pre) else up_in
            # If compare box starts directly on powerrail with no pre wire, treat as [()] if pre wasn't wired
            if upstream == [] and ("pre" not in in_pins_seen.get(uid, set())) and ("in" not in in_pins_seen.get(uid, set())):
                upstream = [()]
            in1 = part.pins.get("in1")
            in2 = part.pins.get("in2")
            if upstream is None:
                result = None
            elif in1 is not None and in2 is not None:
                neg = "out" in part.negated_pins or "pre" in part.negated_pins
                lit = (f"cmp:{g}:{in1.write_key}:{in2.write_key}", f"({in1.display} {g} {in2.display})", neg, uid, in1.is_dynamic_index or in2.is_dynamic_index)
                result = [clause + (lit,) for clause in upstream]
            else:
                result = upstream

        elif g == "Not":
            upstream = get_pin_paths(uid, "in")
            if upstream is None:
                result = None
            elif len(upstream) == 1 and len(upstream[0]) == 1:
                k, d, nflag, suid, dyn = upstream[0][0]
                result = [((k, d, not nflag, suid, dyn),)]
            else:
                lit = (f"not:{uid}", "NOT", False, uid, False)
                result = [clause + (lit,) for clause in (upstream or [])]

        elif g in {"PBox", "NBox", "R_TRIG", "F_TRIG", "P_TRIG", "N_TRIG", "TON", "TOF", "TP", "TONR", "CTU", "CTD", "CTUD", "SR", "RS"} or (
            g == "Call" and part.call_kind in {"TIMER", "EDGE", "COUNTER", "BISTABLE", "FB", "FC", "INSTR"}
        ):
            # Stateful/edge/call boxes break combinational equivalence across scans:
            # append an opaque boundary token so downstream S/R or contact checks never false-positive!
            upstream: list[PathClause] | None = []
            for ip in ("en", "pre", "in", "IN", "CLK", "CU", "CD", "S", "S1", "R", "R1"):
                if ip in in_pins_seen.get(uid, set()):
                    upstream = get_pin_paths(uid, ip)
                    break
            else:
                upstream = [()]
            if upstream is None:
                result = None
            else:
                label_tag = part.call_target or g
                lit = (f"state:{label_tag}:{uid}", f"{label_tag}", False, uid, False)
                result = [clause + (lit,) for clause in upstream]

        else:
            # Pure combinational pass-through boxes (Move, S_Move, Convert, Calc, etc.)
            upstream = []
            for ip in ("en", "pre", "in"):
                if ip in in_pins_seen.get(uid, set()):
                    upstream = get_pin_paths(uid, ip)
                    break
            else:
                upstream = [()]
            result = upstream

        visiting.remove(key)
        memo_pin[key] = result
        return result

    # Evaluate inputs of all terminal/action parts in the network
    for uid, part in net.parts.items():
        for ip in set(_input_pins_of(part)) | in_pins_seen.get(uid, set()):
            get_pin_paths(uid, ip)

        # LAD006: Compare instruction comparing identical operands
        if part.gate in COMPARE_GATES:
            in1 = part.pins.get("in1")
            in2 = part.pins.get("in2")
            if (
                in1 is not None
                and in2 is not None
                and not in1.is_dynamic_index
                and not in2.is_dynamic_index
                and in1.write_key == in2.write_key
            ):
                findings.append((
                    "LAD006",
                    "错误",
                    net.location,
                    f"比较指令 {part.gate} 的两侧输入均为 {in1.display}，比较结果恒为定值。",
                ))

    return memo_pin, findings


def check_clause_contradictions_and_duplicates(
    clauses: list[PathClause] | None,
    location: str,
    target_disp: str = "",
) -> list[tuple[str, str, str, str]]:
    """Check a list of DNF series clauses feeding a coil or TrCoil for LAD002 and LAD003."""
    if not clauses:
        return []
    findings: list[tuple[str, str, str, str]] = []
    contradiction_vars: list[str] = []
    const_blocked_disps: list[str] = []
    dead_count = 0
    const_dead_count = 0
    reported_dup: set[tuple[str, bool]] = set()

    for clause in clauses:
        seen_polarities: dict[str, set[bool]] = defaultdict(set)
        seen_uids: dict[tuple[str, bool], set[str]] = defaultdict(set)
        disp_by_key: dict[str, str] = {}
        clause_dead = False
        clause_const_blocked = False

        for vkey, disp, neg, suid, is_dyn in clause:
            if vkey.startswith("__FALSE__:"):
                clause_dead = True
                clause_const_blocked = True
                if disp not in const_blocked_disps:
                    const_blocked_disps.append(disp)
                continue
            if is_dyn or vkey.startswith(("__TRUE__:", "edge:", "cmp:", "not:", "state:")):
                continue
            disp_by_key[vkey] = disp
            seen_polarities[vkey].add(neg)
            seen_uids[(vkey, neg)].add(suid)

        for vkey, pols in seen_polarities.items():
            if len(pols) == 2:
                clause_dead = True
                d = disp_by_key[vkey]
                if d not in contradiction_vars:
                    contradiction_vars.append(d)

        for (vkey, neg), uids in seen_uids.items():
            if len(uids) >= 2 and (vkey, neg) not in reported_dup:
                reported_dup.add((vkey, neg))
                pol_label = "常闭" if neg else "常开"
                findings.append((
                    "LAD003",
                    "不合规",
                    location,
                    f"同一串联路径上重复串联了 {disp_by_key[vkey]} 的 {len(uids)} 个{pol_label}触点，疑似复制后漏改信号名。",
                ))

        if clause_dead:
            dead_count += 1
        if clause_const_blocked:
            const_dead_count += 1

    if contradiction_vars:
        vars_text = "、".join(contradiction_vars)
        suffix = f"（目标 {target_disp} 恒无法导通）" if (dead_count == len(clauses) and target_disp) else ""
        sev = "错误" if dead_count == len(clauses) else "不合规"
        findings.append((
            "LAD002",
            sev,
            location,
            f"串联支路中同时串联了 {vars_text} 的常开与常闭触点，该支路恒不导通{suffix}。",
        ))
    elif const_dead_count == len(clauses) and const_blocked_disps and target_disp:
        # Skip routine GRAPH/FC control pins that are intentionally tied to AlwaysFALSE (e.g. G_OffSq, R_SwTap, R_EnSv)
        norm_disp = target_disp.strip('"').lstrip("#").casefold()
        if not any(norm_disp.endswith(s) for s in ("_offsq", "_zeroop", "_swtap", "_tpush", "_ensv", "_halt", "off_sq", "sw_tap", "t_push", "en_sv")):
            findings.append((
                "LAD005",
                "复核",
                location,
                f"目标 {target_disp} 所在支路串联了常断条件（{'、'.join(const_blocked_disps)}），当前被永久屏蔽不导通，请确认是否为有意屏蔽。",
            ))

    return findings


def _canonical_clause_signature(clause: PathClause) -> frozenset[tuple[str, bool]] | None:
    """Normalize a series clause for comparing identical S and R trigger conditions."""
    sig: set[tuple[str, bool]] = set()
    for vkey, _disp, neg, _uid, is_dyn in clause:
        if is_dyn or vkey.startswith("state:"):
            return None
        if vkey.startswith("__TRUE__:"):
            continue
        if vkey.startswith("__FALSE__:"):
            return None
        sig.add((vkey, neg))
    return frozenset(sig)


def audit_block_lad(block: BlockIR) -> list[tuple[str, str, str, str]]:
    """Run intra-block LAD/FBD static checks and populate block.writes and block.calls."""
    findings: list[tuple[str, str, str, str]] = []

    # Track overwriting coils per network and across the block
    block_coils: dict[str, list[tuple[str, str, SymbolRef]]] = defaultdict(list)
    # Track latch clauses: var_key -> {"SCoil": {sig: (loc, disp, cond_desc)}, "RCoil": ...}
    latch_clauses: dict[str, dict[str, dict[frozenset[tuple[str, bool]], tuple[str, str, str]]]] = defaultdict(
        lambda: {"SCoil": {}, "RCoil": {}}
    )

    for net in block.lad_networks:
        pin_paths, dag_findings = analyze_network_dag(net)
        findings.extend(dag_findings)

        net_coils: dict[str, list[tuple[str, SymbolRef]]] = defaultdict(list)

        for uid, part in net.parts.items():
            g = part.gate

            # Record FB / FC / Timer / Edge calls
            if g == "Call" and (part.call_target or part.instance_sym is not None):
                inst = part.instance_sym
                cname = part.call_target or (inst.datatype if inst else "")
                block.calls.append(CallRecord(
                    plc_name=block.plc_name,
                    caller_block=block.label,
                    caller_key=block.block_key,
                    location=net.location,
                    callee_name=cname,
                    callee_key=cname.strip('"').casefold(),
                    callee_kind=part.call_kind or "FC",
                    instance_canonical=inst.canonical if inst else "",
                    instance_display=inst.display if inst else "",
                ))

            # Record edge memory bit usage on PContact / NContact / PBox / NBox
            if g in EDGE_GATES:
                bit_sym = part.pins.get("bit")
                if bit_sym is not None:
                    block.writes.append(WriteRecord(
                        plc_name=block.plc_name,
                        block_label=block.label,
                        block_key=block.block_key,
                        location=net.location,
                        write_kind="edge_bit",
                        symbol=bit_sym,
                        part_uid=uid,
                    ))

            # Coils (Coil, PCoil, NCoil, SCoil, RCoil)
            if g in OVERWRITE_COILS | LATCH_COILS:
                op = part.pins.get("operand")
                clauses = pin_paths.get((uid, "in"))
                target_disp = op.display if op else g
                findings.extend(check_clause_contradictions_and_duplicates(clauses, net.location, target_disp))

                if op is None:
                    continue

                wkind = {
                    "Coil": "coil",
                    "PCoil": "pcoil",
                    "NCoil": "ncoil",
                    "SCoil": "scoil",
                    "RCoil": "rcoil",
                }[g]
                block.writes.append(WriteRecord(
                    plc_name=block.plc_name,
                    block_label=block.label,
                    block_key=block.block_key,
                    location=net.location,
                    write_kind=wkind,
                    symbol=op,
                    part_uid=uid,
                ))

                if g in OVERWRITE_COILS:
                    net_coils[op.write_key].append((uid, op))
                    block_coils[op.write_key].append((net.location, uid, op))

                elif g in LATCH_COILS and not op.is_dynamic_index and clauses:
                    for cl in clauses:
                        sig = _canonical_clause_signature(cl)
                        if sig is None:
                            continue
                        # Exclude self-feedback toggle (e.g. NOT Q -> S(Q), Q -> R(Q))
                        if any(vk == op.write_key for vk, _ in sig):
                            continue
                        if not sig:
                            cond_desc = "电源轨直连（无条件）"
                        else:
                            # Build readable condition description from clause
                            desc_items = [
                                f"{'NOT ' if ng else ''}{dp}"
                                for vk, dp, ng, _, _ in cl
                                if not vk.startswith("__TRUE__:")
                            ]
                            cond_desc = " AND ".join(desc_items) or "常通条件"
                        latch_clauses[op.write_key][g].setdefault(sig, (net.location, op.display, cond_desc))

        # Check same-network duplicate overwriting coils (e.g. FB_Servo Net 6 two branches writing #Brake_Warning!)
        for wkey, items in net_coils.items():
            if len(items) > 1:
                sym0 = items[0][1]
                sev = "复核" if sym0.is_dynamic_index else "错误"
                findings.append((
                    "LAD001",
                    sev,
                    net.location,
                    f"{net.location} 内存在 {len(items)} 个普通线圈重复写入 {sym0.display}，下方支路会无条件覆盖上方支路。",
                ))

    # Check cross-network duplicate overwriting coils within the same block
    for wkey, entries in block_coils.items():
        distinct_nets = list(dict.fromkeys(loc for loc, _, _ in entries))
        if len(distinct_nets) > 1:
            sym0 = entries[0][2]
            sev = "复核" if sym0.is_dynamic_index else "不合规"
            nets_str = "、".join(distinct_nets)
            findings.append((
                "LAD001",
                sev,
                distinct_nets[0],
                f"同一块内的 {nets_str} 均使用普通线圈写入 {sym0.display}，后扫描的网络将覆盖前面的输出。",
            ))

    # Check LAD004: identical condition driving both SCoil and RCoil on the same variable
    for wkey, by_gate in latch_clauses.items():
        common_sigs = set(by_gate["SCoil"]).intersection(by_gate["RCoil"])
        if not common_sigs:
            continue
        sig0 = next(iter(common_sigs))
        sloc, disp, cond_desc = by_gate["SCoil"][sig0]
        rloc, _, _ = by_gate["RCoil"][sig0]
        loc_note = sloc if sloc == rloc else f"{sloc} 与 {rloc}"
        findings.append((
            "LAD004",
            "不合规",
            sloc,
            f"{disp} 在 {loc_note} 中被完全相同的条件（{cond_desc}）同时触发置位(S)和复位(R)。",
        ))

    return list(dict.fromkeys(findings))
