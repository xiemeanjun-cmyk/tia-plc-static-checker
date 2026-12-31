"""Whole-PLC cross-block static checks: global double coils, S/R mixing, shared instances, edge bits, and dead blocks."""

from __future__ import annotations

from collections import defaultdict

from models import BlockIR, CallRecord, PlcScopeIR, Report, WriteRecord


RULES = {
    "PRJ001": "多个不同程序块均使用普通线圈写入同一全局变量或输出点（跨块双线圈）",
    "PRJ002": "同一变量同时存在普通线圈刷新与置位/复位(S/R)锁存写入",
    "PRJ003": "多个调用处共用了同一个定时器、边沿或 FB 背景实例（背景数据冲突）",
    "PRJ004": "多个边沿检测指令(P/N)共用了同一个边沿存储位",
    "PRJ005": "整站包含 OB 入口，但该 FB/FC 从未被任何调用链触达（孤立程序块）",
}


def audit_plc_scope(scope: PlcScopeIR, report: Report):
    """Run cross-block and block-wide resource conflict checks across one PLC scope."""
    if not scope.blocks:
        return

    block_by_key: dict[str, BlockIR] = {b.block_key: b for b in scope.blocks}

    # Compute OB reachability FIRST so cross-block conflicts clearly separate live blocks from uncalled backups!
    ob_blocks = [b for b in scope.blocks if b.kind == "OB"]
    reachable: set[str] | None = None
    if ob_blocks:
        adj: dict[str, set[str]] = defaultdict(set)
        for blk in scope.blocks:
            for cr in blk.calls:
                if cr.callee_key:
                    adj[blk.block_key].add(cr.callee_key)
        reachable = {b.block_key for b in ob_blocks}
        stack = [b.block_key for b in ob_blocks]
        while stack:
            cur = stack.pop()
            for nxt in adj.get(cur, ()):
                if nxt not in reachable and nxt in block_by_key:
                    reachable.add(nxt)
                    stack.append(nxt)

    def _is_active(blk: BlockIR) -> bool:
        return True if reachable is None else (blk.block_key in reachable)

    # 1. PRJ001: Cross-block global overwriting double coils
    global_overwrites: dict[str, list[ tuple[BlockIR, WriteRecord] ]] = defaultdict(list)
    # 2. PRJ002: Mixing ordinary coils ('coil'/'pcoil'/'ncoil') with latch coils ('scoil'/'rcoil')
    global_writes_by_kind: dict[str, dict[str, list[tuple[BlockIR, WriteRecord]]]] = defaultdict(
        lambda: {"overwrite": [], "latch": []}
    )

    # 4. PRJ004: Edge memory bit reuse (local per block, global per PLC)
    global_edge_bits: dict[str, list[tuple[BlockIR, WriteRecord]]] = defaultdict(list)

    for blk in scope.blocks:
        local_writes_by_kind: dict[str, dict[str, list[WriteRecord]]] = defaultdict(
            lambda: {"overwrite": [], "latch": []}
        )
        local_edge_bits: dict[str, list[WriteRecord]] = defaultdict(list)

        for wr in blk.writes:
            sym = wr.symbol
            if sym.is_dynamic_index:
                continue
            wkey = sym.write_key

            if wr.write_kind == "edge_bit":
                if sym.scope == "local":
                    local_edge_bits[wkey].append(wr)
                elif sym.scope == "global":
                    global_edge_bits[wkey].append((blk, wr))
                continue

            bucket = "overwrite" if wr.write_kind in {"coil", "pcoil", "ncoil"} else "latch"
            if sym.scope == "local":
                local_writes_by_kind[wkey][bucket].append(wr)
            elif sym.scope == "global":
                global_writes_by_kind[wkey][bucket].append((blk, wr))
                if bucket == "overwrite":
                    global_overwrites[wkey].append((blk, wr))

        # Intra-block PRJ002 (local variable mixed Coil + S/R)
        for wkey, buckets in local_writes_by_kind.items():
            if buckets["overwrite"] and buckets["latch"]:
                w0 = buckets["overwrite"][0]
                l0 = buckets["latch"][0]
                report.add_finding(
                    "复核",
                    "PRJ002",
                    blk.file,
                    blk.version,
                    blk.label,
                    w0.location,
                    f"局部变量 {w0.symbol.display} 在 {w0.location} 使用普通线圈写入，同时在 {l0.location} 使用置位/复位(S/R)写入，普通线圈每周期刷新会覆盖锁存值。",
                )

        # Intra-block PRJ004 (local edge bit shared by >=2 P/N edge contacts)
        for wkey, ewrs in local_edge_bits.items():
            if len(ewrs) > 1:
                locs = "、".join(dict.fromkeys(w.location for w in ewrs))
                report.add_finding(
                    "错误",
                    "PRJ004",
                    blk.file,
                    blk.version,
                    blk.label,
                    ewrs[0].location,
                    f"块内 {len(ewrs)} 处边沿检测指令（{locs}）共用了同一个局部边沿存储位 {ewrs[0].symbol.display}，后执行的边沿将无法触发。",
                )

        # Intra-block PRJ003 (local multi-instance Timer / Edge / FB called >=2 times)
        local_inst_calls: dict[str, list[CallRecord]] = defaultdict(list)
        for cr in blk.calls:
            if cr.instance_canonical.startswith(("inst:local:", "inst:")) and not cr.instance_canonical.startswith("inst:db:"):
                if "[?]" not in cr.instance_canonical:
                    local_inst_calls[cr.instance_canonical].append(cr)

        for ikey, crs in local_inst_calls.items():
            if len(crs) > 1:
                c0 = crs[0]
                locs = "、".join(dict.fromkeys(c.location for c in crs))
                is_timer_or_edge = any(c.callee_kind in {"TIMER", "EDGE"} for c in crs)
                sev = "错误" if is_timer_or_edge else "不合规"
                kind_label = "定时器/边沿实例" if is_timer_or_edge else f"多重背景实例 ({c0.callee_name})"
                report.add_finding(
                    sev,
                    "PRJ003",
                    blk.file,
                    blk.version,
                    blk.label,
                    c0.location,
                    f"{kind_label} {c0.instance_display} 在块内被重复调用 {len(crs)} 次（{locs}），背景状态会互相踩踏。",
                )

    # Whole-PLC PRJ001: Cross-block global double coils
    for wkey, entries in global_overwrites.items():
        by_block: dict[str, list[tuple[BlockIR, WriteRecord]]] = defaultdict(list)
        block_obj_by_label: dict[str, BlockIR] = {}
        for blk, wr in entries:
            by_block[blk.label].append((blk, wr))
            block_obj_by_label[blk.label] = blk
        if len(by_block) > 1:
            active_labels = [lbl for lbl, bobj in block_obj_by_label.items() if _is_active(bobj)]
            uncalled_labels = [lbl for lbl, bobj in block_obj_by_label.items() if not _is_active(bobj)]
            first_blk, first_wr = entries[0]
            places = [
                f"{blabel} ({'、'.join(dict.fromkeys(w.location for _, w in bitems))})"
                for blabel, bitems in by_block.items()
            ]
            if len(active_labels) >= 2:
                sev = "不合规"
                extra = f"（注：另有未调用块 {', '.join(uncalled_labels)}）" if uncalled_labels else ""
            else:
                sev = "复核"
                extra = f"（注：涉及未从 OB 调用链触达的块 {', '.join(uncalled_labels)}，请确认是否为废弃备份）"
            report.add_finding(
                sev,
                "PRJ001",
                first_blk.file,
                first_blk.version,
                first_blk.label,
                first_wr.location,
                f"跨块双线圈：{first_wr.symbol.display} 在 {len(by_block)} 个不同程序块中均被普通线圈写入（{'；'.join(places)}）。{extra}",
            )

    # Whole-PLC PRJ002: Global variable mixed ordinary Coil + S/R latch
    for wkey, buckets in global_writes_by_kind.items():
        if buckets["overwrite"] and buckets["latch"]:
            oblk, owr = buckets["overwrite"][0]
            lblk, lwr = buckets["latch"][0]
            if oblk.label != lblk.label and (not _is_active(oblk) or not _is_active(lblk)):
                uncalled_note = f"（注：涉及未调用块 {oblk.name if not _is_active(oblk) else lblk.name}）"
            else:
                uncalled_note = ""
            lplace = lwr.location if oblk.label == lblk.label else f"{lblk.label} ({lwr.location})"
            report.add_finding(
                "复核",
                "PRJ002",
                oblk.file,
                oblk.version,
                oblk.label,
                owr.location,
                f"全局变量 {owr.symbol.display} 在 {owr.location} 使用普通线圈写入，同时在 {lplace} 使用置位/复位(S/R)写入。{uncalled_note}",
            )

    # Whole-PLC PRJ004: Global edge storage bit shared across multiple P/N contacts
    for wkey, entries in global_edge_bits.items():
        if len(entries) > 1:
            fblk, fwr = entries[0]
            active_hits = [e for e in entries if _is_active(e[0])]
            sev = "错误" if len(active_hits) >= 2 else "复核"
            extra = "" if len(active_hits) >= 2 else "（注：涉及未从 OB 调用链触达的块，请确认是否为废弃备份）"
            places = "；".join(dict.fromkeys(f"{b.label} ({w.location})" for b, w in entries))
            report.add_finding(
                sev,
                "PRJ004",
                fblk.file,
                fblk.version,
                fblk.label,
                fwr.location,
                f"全局边沿存储位 {fwr.symbol.display} 被 {len(entries)} 处边沿指令共用（{places}），会导致边沿检测失效。{extra}",
            )

    # Whole-PLC PRJ003: Global InstanceDB shared across multiple FB / Timer / Edge calls
    global_idb_calls: dict[str, list[tuple[BlockIR, CallRecord]]] = defaultdict(list)
    for blk in scope.blocks:
        for cr in blk.calls:
            if cr.instance_canonical.startswith("inst:db:") and "[?]" not in cr.instance_canonical:
                global_idb_calls[cr.instance_canonical].append((blk, cr))

    for ikey, entries in global_idb_calls.items():
        if len(entries) > 1:
            fblk, fcr = entries[0]
            active_hits = [e for e in entries if _is_active(e[0])]
            is_timer_or_edge = any(c.callee_kind in {"TIMER", "EDGE"} for _, c in entries)
            if len(active_hits) >= 2:
                sev = "错误" if is_timer_or_edge else "不合规"
                extra = ""
            else:
                sev = "复核"
                extra = "（注：涉及未从 OB 调用链触达的块，请确认是否为废弃备份）"
            places = "；".join(dict.fromkeys(f"{b.label} ({c.location})" for b, c in entries))
            report.add_finding(
                sev,
                "PRJ003",
                fblk.file,
                fblk.version,
                fblk.label,
                fcr.location,
                f"背景 DB {fcr.instance_display} ({fcr.callee_name}) 被 {len(entries)} 处调用共用（{places}），背景数据将相互覆盖。{extra}",
            )

    # Whole-PLC PRJ005: Uncalled orphan FB/FC blocks (only when at least 1 OB entry exists in scope)
    if reachable is not None:
        for blk in scope.blocks:
            if blk.kind in {"FB", "FC"} and not blk.is_safety and blk.block_key not in reachable:
                report.add_finding(
                    "复核",
                    "PRJ005",
                    blk.file,
                    blk.version,
                    blk.label,
                    "调用关系",
                    "当前 PLC 包含 OB 入口，但未发现任何从 OB 出发的调用链指向此程序块，请确认是否为未接入或废弃冗余块。",
                )
