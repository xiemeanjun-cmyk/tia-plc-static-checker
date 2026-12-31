"""SimaticML XML and plain-text .scl parser into the unified PLC IR.

Fixes all blind spots of v0.2:
- Full multi-dimensional Array, Slice (.%X0), Address (%I/%Q/%M), TypedConstant, LiteralConstant support.
- Full SimaticML StructuredText XML reconstruction supporting <Text> (REGION), <Comment> ((*...*)),
  and nested <Access> calls/constants.
- Block Interface parsing (Input / Output / InOut / Static / Temp / Return) for dataflow & bounds checks.
- PLC TagTable XML parsing to align symbolic names with physical %I/%Q/%M addresses.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from models import (
    BISTABLE_TYPES,
    BlockIR,
    COUNTER_TYPES,
    EDGE_TYPES,
    GraphConnIR,
    GraphNodeIR,
    GraphSeqIR,
    LadNetWireIR,
    LadNetworkIR,
    LadPartIR,
    MemberDecl,
    SclUnitIR,
    SymbolRef,
    TIMER_TYPES,
)


BLOCK_KINDS = {
    "SW.Blocks.OB": "OB",
    "SW.Blocks.FB": "FB",
    "SW.Blocks.FC": "FC",
    "SW.Blocks.GlobalDB": "DB",
    "SW.Blocks.InstanceDB": "实例 DB",
    "SW.Blocks.ArrayDB": "ArrayDB",
}

SKIP_DOC_KINDS = {
    "SW.Types.PlcStruct": "UDT 数据类型",
    "SW.Tags.PlcTagTable": "PLC 变量表",
}

FLGNET_NAMESPACES = {
    f"http://www.siemens.com/automation/Openness/SW/NetworkSource/FlgNet/v{v}"
    for v in (2, 3, 4, 5, 6)
}

GRAPH_NAMESPACES = {
    f"http://www.siemens.com/automation/Openness/SW/NetworkSource/Graph/v{v}"
    for v in (4, 5, 6)
}

ST_NAMESPACES = {
    f"http://www.siemens.com/automation/Openness/SW/NetworkSource/StructuredText/v{v}"
    for v in (2, 3, 4, 5)
}

_ARRAY_RE = re.compile(r"Array\s*\[([^\]]+)\]\s+of\s+(.+)", re.IGNORECASE)
_SCL_VAR_BLOCK_RE = re.compile(
    r"\b(VAR_INPUT|VAR_OUTPUT|VAR_IN_OUT|VAR_TEMP|VAR|VAR_CONSTANT)\b(.*?)\bEND_VAR\b",
    re.IGNORECASE | re.DOTALL,
)
_SCL_DECL_LINE_RE = re.compile(
    r"^\s*([A-Za-z_#\"][A-Za-z0-9_\", ]*)\s*(?:\{[^}]*\})?\s*:\s*([^;:=\r\n]+)",
    re.MULTILINE,
)


class NoDoctype(ET.TreeBuilder):
    def doctype(self, name, public_id, system_id):
        raise ValueError("XML 含有 DTD，已拒绝解析。请使用博途直接导出的 PLC 块 XML。")


def _local(node: ET.Element | str) -> str:
    tag = node if isinstance(node, str) else node.tag
    return tag.rpartition("}")[2]


def _ns(node: ET.Element) -> str:
    return node.tag.partition("}")[0] + "}" if "}" in node.tag else ""


def _child(node: ET.Element | None, name: str) -> ET.Element | None:
    if node is None:
        return None
    return next((item for item in node if _local(item) == name), None)


def _children(node: ET.Element | None, name: str) -> list[ET.Element]:
    if node is None:
        return []
    return [item for item in node if _local(item) == name]


def _field_text(node: ET.Element | None, name: str) -> str:
    el = _child(node, name)
    return (el.text or "").strip() if el is not None else ""


def _parse_array_bounds(datatype: str) -> tuple[tuple[tuple[int, int], ...], str]:
    m = _ARRAY_RE.fullmatch(datatype.strip())
    if not m:
        return (), datatype.strip()
    bounds = []
    for part in m.group(1).split(","):
        pm = re.match(r"\s*(-?\d+)\s*\.\.\s*(-?\d+)\s*", part)
        if not pm:
            return (), m.group(2).strip()
        bounds.append((int(pm.group(1)), int(pm.group(2))))
    return tuple(bounds), m.group(2).strip()


def _parse_interface_members(block_el: ET.Element) -> dict[str, MemberDecl]:
    members: dict[str, MemberDecl] = {}
    attrs = _child(block_el, "AttributeList")
    iface = _child(attrs, "Interface")
    sections = _child(iface, "Sections")
    if sections is None:
        return members
    for sec in _children(sections, "Section"):
        sec_name = sec.get("Name", "")
        if sec_name == "Base":
            continue
        for mem in _children(sec, "Member"):
            mname = mem.get("Name", "").strip()
            dtype = mem.get("Datatype", "").strip()
            if not mname:
                continue
            bounds, _ = _parse_array_bounds(dtype)
            members[mname.casefold()] = MemberDecl(
                name=mname,
                section=sec_name,
                datatype=dtype,
                array_bounds=bounds,
            )
    return members


def parse_xml_access(
    access: ET.Element,
    block_members: dict[str, MemberDecl] | None = None,
    tag_addrs: dict[str, str] | None = None,
) -> SymbolRef | None:
    """Parse any SimaticML <Access Scope='...'> element into a normalized SymbolRef."""
    scope = access.get("Scope", "")

    if scope in {"LiteralConstant", "TypedConstant"}:
        const_el = _child(access, "Constant")
        val = _field_text(const_el, "ConstantValue")
        ctype = _field_text(const_el, "ConstantType")
        if not val and const_el is not None:
            val = (const_el.text or "").strip()
        raw_val = val
        if "#" in val and not ctype:
            prefix, rest = val.split("#", 1)
            if not prefix.isdigit():
                ctype = prefix
                raw_val = rest
        return SymbolRef(
            canonical=f"const:{ctype.casefold()}:{val.casefold()}",
            display=val or "?",
            scope="const",
            section="Constant",
            datatype=ctype,
            const_value=raw_val or val,
        )

    if scope in {"LocalConstant", "GlobalConstant"}:
        const_el = _child(access, "Constant")
        cname = const_el.get("Name", "") if const_el is not None else ""
        if not cname:
            sym_el = _child(access, "Symbol")
            comps = [c.get("Name", "") for c in _children(sym_el, "Component") if c.get("Name")]
            cname = ".".join(comps)
        if not cname:
            return None
        disp = f"#{cname}" if scope == "LocalConstant" else f'"{cname}"'
        return SymbolRef(
            canonical=f"const:named:{cname.casefold()}",
            display=disp,
            scope="const",
            section="Constant",
            const_value=None,
        )

    if scope == "Address":
        addr_el = _child(access, "Address")
        if addr_el is None:
            return None
        area = addr_el.get("Area", "")
        atype = addr_el.get("Type", "")
        bit_off = int(addr_el.get("BitOffset", "0") or "0")
        area_ch = {"Input": "I", "Output": "Q", "Memory": "M", "PeripheryInput": "I", "PeripheryOutput": "Q"}.get(area, area[:1].upper())
        if atype == "Bool" or "BitOffset" in addr_el.attrib and atype in {"", "Bool"}:
            phys = f"%{area_ch}{bit_off // 8}.{bit_off % 8}"
        else:
            width_ch = {"Byte": "B", "Word": "W", "DWord": "D", "Int": "W", "DInt": "D", "Real": "D"}.get(atype, "")
            phys = f"%{area_ch}{width_ch}{bit_off // 8}"
        return SymbolRef(
            canonical=f"global:addr:{phys.casefold()}",
            display=phys,
            scope="global",
            datatype=atype or "Bool",
            phys_addr=phys,
        )

    if scope in {"LocalVariable", "GlobalVariable"}:
        sym_el = _child(access, "Symbol")
        if sym_el is None:
            return None
        disp_parts: list[str] = []
        canon_parts: list[str] = []
        is_dyn = False

        comp_nodes = [c for c in sym_el if _local(c.tag) in {"Component", "Address"}]
        if not comp_nodes:
            return None

        for idx_c, comp in enumerate(comp_nodes):
            if _local(comp.tag) == "Address":
                # Indirect DB address like %DB1.DBX0.0
                target = comp.get("Target", "")
                if target:
                    disp_parts.append(target)
                    canon_parts.append(target.casefold())
                continue
            cname = comp.get("Name", "")
            if not cname:
                return None
            mod = comp.get("AccessModifier", "")
            slice_attr = comp.get("SliceAccessModifier", "")
            # Array indices live in child <Access> elements of <Component>
            sub_accesses = _children(comp, "Access")
            idx_strs_disp: list[str] = []
            idx_strs_canon: list[str] = []
            if mod == "Array" or sub_accesses:
                for sub_acc in sub_accesses:
                    sub_ref = parse_xml_access(sub_acc, block_members, tag_addrs)
                    if sub_ref is None:
                        idx_strs_disp.append("?")
                        idx_strs_canon.append("?")
                        is_dyn = True
                    elif sub_ref.scope == "const":
                        val = sub_ref.const_value if sub_ref.const_value is not None else sub_ref.display
                        try:
                            val = str(int(val))
                        except ValueError:
                            pass
                        idx_strs_disp.append(val)
                        idx_strs_canon.append(val.casefold())
                    else:
                        idx_strs_disp.append(sub_ref.display)
                        idx_strs_canon.append("?")
                        is_dyn = True

            has_quotes = any(
                _local(ch) == "BooleanAttribute" and ch.get("Name") == "HasQuotes" and (ch.text or "").strip().lower() == "true"
                for ch in comp
            )
            if scope == "GlobalVariable" and idx_c == 0 or has_quotes:
                d_seg = f'"{cname}"'
            else:
                d_seg = cname
            c_seg = cname.casefold()

            if idx_strs_disp:
                d_seg += "[" + ", ".join(idx_strs_disp) + "]"
                c_seg += "[" + ",".join(idx_strs_canon) + "]"
            if slice_attr:
                d_seg += f".%{slice_attr.upper()}"
                c_seg += f".%{slice_attr.casefold()}"
            elif mod == "Slice":
                # Some versions put slice name in cname (e.g. %X0 or X0)
                pass

            disp_parts.append(d_seg)
            canon_parts.append(c_seg)

        root_name_cf = comp_nodes[0].get("Name", "").casefold()
        if scope == "LocalVariable":
            decl = block_members.get(root_name_cf) if block_members else None
            sec = decl.section if decl else ""
            dtype = decl.datatype if (decl and len(comp_nodes) == 1 and not is_dyn) else ""
            return SymbolRef(
                canonical="local:" + ".".join(canon_parts),
                display="#" + ".".join(disp_parts),
                scope="local",
                section=sec,
                datatype=dtype,
                is_dynamic_index=is_dyn,
            )

        # GlobalVariable: either PLC Tag (1 component, no children) or GlobalDB path
        phys = ""
        if len(canon_parts) == 1 and tag_addrs and root_name_cf in tag_addrs:
            phys = tag_addrs[root_name_cf]
        prefix = "global:tag:" if len(canon_parts) == 1 else "global:db:"
        return SymbolRef(
            canonical=prefix + ".".join(canon_parts),
            display=".".join(disp_parts),
            scope="global",
            is_dynamic_index=is_dyn,
            phys_addr=phys,
        )

    return None


def parse_xml_flgnet(
    flgnet: ET.Element,
    location: str,
    title: str = "",
    block_members: dict[str, MemberDecl] | None = None,
    tag_addrs: dict[str, str] | None = None,
) -> LadNetworkIR:
    """Convert SimaticML <FlgNet> into unified LadNetworkIR."""
    net = LadNetworkIR(location=location, title=title)
    parts_el = _child(flgnet, "Parts")
    wires_el = _child(flgnet, "Wires")
    if parts_el is None or wires_el is None:
        return net

    access_map: dict[str, SymbolRef] = {}
    for item in parts_el:
        kind = _local(item.tag)
        uid = item.get("UId", "")
        if not uid:
            continue
        if kind == "Access":
            sref = parse_xml_access(item, block_members, tag_addrs)
            if sref is not None:
                access_map[uid] = sref
        elif kind == "Part":
            gate = item.get("Name", "")
            neg = frozenset(
                c.get("Name", "")
                for c in _children(item, "Negated")
                if c.get("Name")
            )
            inst_el = _child(item, "Instance")
            inst_sym = None
            call_target = ""
            call_kind = ""
            ugate = gate.upper()
            if inst_el is not None:
                inst_scope = inst_el.get("Scope", "")
                sym_node = _child(inst_el, "Symbol")
                comps = [c.get("Name", "") for c in _children(sym_node, "Component") if c.get("Name")]
                # Also preserve array subscript on multi-instance arrays (e.g. #TON[0])
                disp_segs = []
                canon_segs = []
                for c in _children(sym_node, "Component"):
                    cn = c.get("Name", "")
                    if not cn:
                        continue
                    subs = _children(c, "Access")
                    if subs:
                        sub_refs = [parse_xml_access(sa, block_members, tag_addrs) for sa in subs]
                        idx_d = ", ".join(sr.display if sr else "?" for sr in sub_refs)
                        idx_c = ",".join((sr.const_value or sr.display).casefold() if (sr and sr.scope == "const") else "?" for sr in sub_refs)
                        disp_segs.append(f"{cn}[{idx_d}]")
                        canon_segs.append(f"{cn.casefold()}[{idx_c}]")
                    else:
                        disp_segs.append(cn)
                        canon_segs.append(cn.casefold())
                if disp_segs:
                    if inst_scope == "GlobalVariable":
                        inst_sym = SymbolRef("inst:db:" + ".".join(canon_segs), f'"{disp_segs[0]}"', "inst")
                    else:
                        inst_sym = SymbolRef("inst:local:" + ".".join(canon_segs), "#" + ".".join(disp_segs), "inst")
                call_target = gate
                if ugate in TIMER_TYPES:
                    call_kind = "TIMER"
                elif ugate in EDGE_TYPES:
                    call_kind = "EDGE"
                elif ugate in COUNTER_TYPES:
                    call_kind = "COUNTER"
                elif ugate in BISTABLE_TYPES:
                    call_kind = "BISTABLE"
                else:
                    call_kind = "INSTR"
            net.parts[uid] = LadPartIR(
                uid=uid,
                gate="Call" if call_kind else gate,
                negated_pins=neg,
                call_target=call_target,
                call_kind=call_kind,
                instance_sym=inst_sym,
            )
        elif kind == "Call":
            cinfo = _child(item, "CallInfo")
            callee_name = cinfo.get("Name", "") if cinfo is not None else ""
            btype = (cinfo.get("BlockType", "FC") if cinfo is not None else "FC").upper()
            inst_el = _child(cinfo, "Instance") if cinfo is not None else None
            inst_sym = None
            if inst_el is not None:
                inst_scope = inst_el.get("Scope", "")
                sym_node = _child(inst_el, "Symbol")
                disp_segs = []
                canon_segs = []
                for c in _children(sym_node, "Component"):
                    cn = c.get("Name", "")
                    if not cn:
                        continue
                    subs = _children(c, "Access")
                    if subs:
                        sub_refs = [parse_xml_access(sa, block_members, tag_addrs) for sa in subs]
                        idx_d = ", ".join(sr.display if sr else "?" for sr in sub_refs)
                        idx_c = ",".join((sr.const_value or sr.display).casefold() if (sr and sr.scope == "const") else "?" for sr in sub_refs)
                        disp_segs.append(f"{cn}[{idx_d}]")
                        canon_segs.append(f"{cn.casefold()}[{idx_c}]")
                    else:
                        disp_segs.append(cn)
                        canon_segs.append(cn.casefold())
                if disp_segs:
                    if inst_scope == "GlobalVariable":
                        inst_sym = SymbolRef("inst:db:" + ".".join(canon_segs), f'"{disp_segs[0]}"', "inst")
                    else:
                        inst_sym = SymbolRef("inst:local:" + ".".join(canon_segs), "#" + ".".join(disp_segs), "inst")
            ckind = "FB" if btype == "FB" else "FC"
            cname_up = callee_name.upper()
            if cname_up in TIMER_TYPES:
                ckind = "TIMER"
            elif cname_up in EDGE_TYPES:
                ckind = "EDGE"
            elif cname_up in COUNTER_TYPES:
                ckind = "COUNTER"
            elif cname_up in BISTABLE_TYPES:
                ckind = "BISTABLE"
            neg = frozenset(
                c.get("Name", "")
                for c in _children(item, "Negated")
                if c.get("Name")
            )
            net.parts[uid] = LadPartIR(
                uid=uid,
                gate="Call",
                negated_pins=neg,
                call_target=callee_name,
                call_kind=ckind,
                instance_sym=inst_sym,
            )

    for wire in _children(wires_el, "Wire"):
        ident_uids: list[str] = []
        name_cons: list[tuple[str, str]] = []
        has_rail = False
        for ep in wire:
            et = _local(ep.tag)
            if et == "Powerrail":
                has_rail = True
            elif et == "IdentCon":
                u = ep.get("UId", "")
                if u:
                    ident_uids.append(u)
            elif et == "NameCon":
                u = ep.get("UId", "")
                nm = ep.get("Name", "")
                if u and nm:
                    name_cons.append((u, nm))
        if ident_uids:
            sref = next((access_map[u] for u in ident_uids if u in access_map), None)
            if sref is not None:
                for puid, pname in name_cons:
                    if puid in net.parts:
                        net.parts[puid].pins[pname] = sref
            continue
        pts: list[tuple[str, str]] = []
        if has_rail:
            pts.append(("__RAIL__", "out"))
        pts.extend((u, p) for u, p in name_cons if u in net.parts)
        if len(pts) >= 2:
            net.wires.append(LadNetWireIR(tuple(pts)))

    return net


def render_xml_structured_text(
    st_node: ET.Element,
    block_members: dict[str, MemberDecl] | None = None,
    tag_addrs: dict[str, str] | None = None,
) -> str | None:
    """Reconstruct readable SCL source from SimaticML <StructuredText> (v2~v5),
    preserving exact newlines, <Text> REGION headers, <Comment> block comments, and <Access> calls/symbols.
    """
    ns_uri = st_node.tag.partition("}")[0].lstrip("{") if "}" in st_node.tag else ""
    if ns_uri and ns_uri not in ST_NAMESPACES:
        return None

    parts: list[str] = []

    def render_node(node: ET.Element):
        name = _local(node.tag)
        if name == "Token":
            parts.append(node.get("Text", ""))
        elif name == "Blank":
            cnt = int(node.get("Num", "1") or "1")
            parts.append(" " * max(1, cnt))
        elif name == "NewLine":
            cnt = int(node.get("Num", "1") or "1")
            parts.append("\n" * max(1, cnt))
        elif name == "Text":
            # Used inside REGION titles, LineComment, or Comment
            parts.append(node.text or "")
        elif name == "LineComment":
            parts.append("// ")
            for ch in node:
                if _local(ch.tag) == "Text":
                    # Strip embedded newlines inside a single line comment just in case
                    parts.append((ch.text or "").replace("\r", " ").replace("\n", " "))
        elif name == "Comment":
            # Multi-line (* ... *) comment: preserve internal newline count so line numbers stay aligned!
            raw = "".join((ch.text or "") for ch in node.iter() if _local(ch.tag) == "Text")
            nl_count = raw.count("\n")
            parts.append("(* " + ("\n" * nl_count) + " *)")
        elif name == "Access":
            scope = node.get("Scope", "")
            if scope == "Call":
                cinfo = _child(node, "CallInfo") or _child(node, "Instruction")
                if cinfo is None:
                    parts.append("#Call()")
                    return
                is_instr = _local(cinfo.tag) == "Instruction"
                inst_el = _child(cinfo, "Instance")
                callee = cinfo.get("Name", "")
                prefix = ""
                if inst_el is not None:
                    sym = _child(inst_el, "Symbol")
                    comps = [c.get("Name", "") for c in _children(sym, "Component") if c.get("Name")]
                    if comps:
                        prefix = (f'"{comps[0]}"' if inst_el.get("Scope") == "GlobalVariable" else "#" + ".".join(comps))
                head = prefix or (callee if is_instr and callee else f'"{callee}"' if callee else "#Call")
                if head != "#Call" or prefix or callee:
                    parts.append(head)
                # Render parameters inside CallInfo / Instruction so nested expressions & line numbers stay exact
                has_open = False
                for ch in cinfo:
                    ct = _local(ch.tag)
                    if ct == "Instance":
                        continue
                    if ct == "Parameter":
                        pname = ch.get("Name", "")
                        if pname:
                            parts.append(pname)
                        for pch in ch:
                            render_node(pch)
                    else:
                        if ct == "Token" and ch.get("Text") == "(":
                            has_open = True
                        render_node(ch)
                if not has_open:
                    parts.append("()")
            else:
                sref = parse_xml_access(node, block_members, tag_addrs)
                if sref is not None:
                    parts.append(sref.display)
                else:
                    parts.append("#UnknownAccess")
        else:
            for ch in node:
                render_node(ch)

    for child in st_node:
        render_node(child)
    return "".join(parts)


def parse_xml_graph(
    graph_el: ET.Element,
    block_members: dict[str, MemberDecl] | None = None,
    tag_addrs: dict[str, str] | None = None,
) -> list[GraphSeqIR]:
    """Convert SimaticML <Graph> (v4/v5/v6) into unified GraphSeqIR list."""
    ns_uri = graph_el.tag.partition("}")[0].lstrip("{") if "}" in graph_el.tag else ""
    if ns_uri not in GRAPH_NAMESPACES:
        return [GraphSeqIR(location="GRAPH", parse_error="未识别 GRAPH 导出命名空间版本")]

    BRANCH_MAP = {
        "AlternativeBegin": "AltBegin",
        "AlternativeEnd": "AltEnd",
        "SimultaneousBegin": "SimBegin",
        "SimultaneousEnd": "SimEnd",
        "AltBegin": "AltBegin",
        "AltEnd": "AltEnd",
        "SimBegin": "SimBegin",
        "SimEnd": "SimEnd",
    }

    pre_nets: list[LadNetworkIR] = []
    post_nets: list[LadNetworkIR] = []
    for sec_tag, target_list, label_prefix in (
        ("PreOperations", pre_nets, "前固定指令"),
        ("PostOperations", post_nets, "后固定指令"),
    ):
        sec_el = _child(graph_el, sec_tag)
        for idx_p, op in enumerate(_children(sec_el, "PermanentOperation"), 1):
            fn = _child(op, "FlgNet")
            if fn is not None:
                target_list.append(
                    parse_xml_flgnet(fn, f"{label_prefix} 网络 {idx_p}", "", block_members, tag_addrs)
                )

    seq_elements = _children(graph_el, "Sequence")
    if not seq_elements:
        return [GraphSeqIR(location="GRAPH", parse_error="未找到 Sequence 顺序器节点")]

    results: list[GraphSeqIR] = []
    for pos, seq_el in enumerate(seq_elements, 1):
        seq = GraphSeqIR(
            location=f"顺序器 {pos}",
            pre_networks=pre_nets if pos == 1 else [],
            post_networks=post_nets if pos == 1 else [],
        )
        try:
            for container_name, node_kind in (("Steps", "Step"), ("Transitions", "Transition"), ("Branches", "Branch")):
                cont = _child(seq_el, container_name)
                if cont is None:
                    raise ValueError(f"{container_name} 节点缺失")
                for item in cont:
                    if _local(item.tag) != node_kind:
                        raise ValueError(f"{container_name} 含未识别子节点 {_local(item.tag)}")
                    num_raw = item.get("Number", "").strip()
                    if not re.fullmatch(r"[+-]?\d{1,10}", num_raw):
                        raise ValueError(f"{node_kind} 编号缺失或非法")
                    num = int(num_raw)
                    t_net = None
                    if node_kind == "Transition" and item.get("ProgrammingLanguage", "LAD").upper() == "LAD":
                        fn = _child(item, "FlgNet")
                        if fn is not None:
                            t_net = parse_xml_flgnet(
                                fn,
                                f"顺序器 {pos} / 转换 T{num} {item.get('Name', '')}".strip(),
                                "",
                                block_members,
                                tag_addrs,
                            )
                    btype = ""
                    if node_kind == "Branch":
                        raw_bt = item.get("Type", "") or _field_text(item, "Type")
                        btype = BRANCH_MAP.get(raw_bt, raw_bt)
                    node_ir = GraphNodeIR(
                        kind=node_kind,
                        number=num,
                        name=item.get("Name", "").strip(),
                        is_init=item.get("Init", "false").strip().lower() in {"true", "1"},
                        is_missing=item.get("IsMissing", "false").strip().lower() in {"true", "1"},
                        branch_type=btype,
                        transition_net=t_net,
                    )
                    # If duplicate number exists, keep a special marker via negative/extra check or store duplicate list
                    if (node_kind, num) in seq.nodes:
                        # Record duplicate in extra synthetic connection/flag handled by graph_rules
                        seq.nodes[(f"DUP_{node_kind}_{len(seq.nodes)}", num)] = node_ir
                    else:
                        seq.nodes[(node_kind, num)] = node_ir

            conns_el = _child(seq_el, "Connections")
            if conns_el is None:
                raise ValueError("Connections 节点缺失")
            for idx_c, conn in enumerate(conns_el, 1):
                if _local(conn.tag) != "Connection":
                    raise ValueError("Connections 含未识别节点")
                ltype = _field_text(conn, "LinkType")
                if ltype and ltype not in {"Direct", "Jump"}:
                    raise ValueError(f"连接 {idx_c} 的 LinkType={ltype} 未识别")
                nf = _child(conn, "NodeFrom")
                nt = _child(conn, "NodeTo")
                if nf is None or len(nf) != 1 or nt is None or len(nt) != 1:
                    raise ValueError(f"连接 {idx_c} 缺少端点引用")

                def read_ep(holder: ET.Element, allow_end: bool) -> tuple[str, int] | None:
                    ref = holder[0]
                    rt = _local(ref.tag)
                    if allow_end and rt == "EndConnection":
                        return None
                    for kn in ("Step", "Transition", "Branch"):
                        if rt == kn + "Ref":
                            nr = ref.get("Number", "").strip()
                            if not re.fullmatch(r"[+-]?\d{1,10}", nr):
                                raise ValueError(f"连接 {idx_c} 端点编号无效")
                            return (kn, int(nr))
                    raise ValueError(f"连接 {idx_c} 端点类型 {rt} 未识别")

                src = read_ep(nf, allow_end=False)
                dst = read_ep(nt, allow_end=True)
                seq.connections.append(GraphConnIR(idx_c, src, dst, is_jump=(ltype == "Jump")))

        except ValueError as err:
            seq.parse_error = str(err)

        results.append(seq)

    return results


def parse_scl_interface_headers(source: str) -> dict[str, MemberDecl]:
    """Extract VAR_INPUT / VAR_OUTPUT / VAR_TEMP / VAR declarations from raw .scl source files."""
    SEC_MAP = {
        "VAR_INPUT": "Input",
        "VAR_OUTPUT": "Output",
        "VAR_IN_OUT": "InOut",
        "VAR_TEMP": "Temp",
        "VAR": "Static",
        "VAR_CONSTANT": "Constant",
    }
    members: dict[str, MemberDecl] = {}
    # Strip (* ... *) and // comments before scanning header blocks
    cleaned = re.sub(r"\(\*.*?\*\)", " ", source, flags=re.DOTALL)
    cleaned = re.sub(r"//[^\r\n]*", "", cleaned)
    head = cleaned.split("BEGIN", 1)[0] if re.search(r"\bBEGIN\b", cleaned, re.IGNORECASE) else cleaned
    for m in _SCL_VAR_BLOCK_RE.finditer(head):
        sec = SEC_MAP.get(m.group(1).upper(), "")
        body = m.group(2)
        for dm in _SCL_DECL_LINE_RE.finditer(body):
            raw_list = dm.group(1).strip()
            dtype = dm.group(2).strip()
            bounds, _ = _parse_array_bounds(dtype)
            for item in raw_list.split(","):
                raw_name = item.strip().strip('"').lstrip("#")
                if not raw_name or raw_name.upper() in SEC_MAP:
                    continue
                members[raw_name.casefold()] = MemberDecl(
                    name=raw_name,
                    section=sec,
                    datatype=dtype,
                    array_bounds=bounds,
                )
    return members


def parse_simatic_xml(
    data: bytes,
    file_path: str,
    plc_name: str = "",
    group_path: str = "",
    default_version: str = "未标明",
    tag_addrs: dict[str, str] | None = None,
) -> tuple[str, list[BlockIR], str]:
    """Parse a SimaticML XML file.
    Returns (version, blocks, skip_doc_note).
    """
    root = ET.fromstring(data, parser=ET.XMLParser(target=NoDoctype()))
    eng = _child(root, "Engineering")
    version = (eng.get("version") or default_version) if eng is not None else default_version
    if _local(root) != "Document":
        return version, [], ""

    # Check if this is a PLC TagTable (harvest physical %I/%Q/%M addresses!) or UDT
    for item in root:
        lt = _local(item)
        if lt == "SW.Tags.PlcTagTable":
            tname = _field_text(_child(item, "AttributeList"), "Name") or Path(file_path).stem
            objs = _child(item, "ObjectList")
            if objs is not None and tag_addrs is not None:
                for tag_el in _children(objs, "SW.Tags.PlcTag"):
                    ta = _child(tag_el, "AttributeList")
                    nm = _field_text(ta, "Name")
                    ad = _field_text(ta, "LogicalAddress")
                    if nm and ad:
                        tag_addrs[nm.casefold()] = ad
            return version, [], f"PLC 变量表 {tname}（已提取物理地址映射，无需运行代码块规则）"
        if lt in SKIP_DOC_KINDS:
            tname = _field_text(_child(item, "AttributeList"), "Name") or Path(file_path).stem
            return version, [], f"{SKIP_DOC_KINDS[lt]} {tname}（声明文件，无程序逻辑）"

    blocks: list[BlockIR] = []
    for block_el in root:
        lt = _local(block_el)
        if lt not in BLOCK_KINDS:
            continue
        attrs = _child(block_el, "AttributeList")
        if attrs is None:
            continue
        kind = BLOCK_KINDS[lt]
        name = _field_text(attrs, "Name") or "(未命名)"
        num_str = _field_text(attrs, "Number")
        bnum = int(num_str) if num_str.isdigit() else None
        ns_prefix = _field_text(attrs, "Namespace")
        gpath = " / ".join(p for p in (group_path, ns_prefix) if p)
        language = _field_text(attrs, "ProgrammingLanguage").upper()

        is_safety = (
            "SAFETY" in language
            or language.startswith(("F_", "F-"))
            or any(
                _field_text(attrs, key).casefold() in {"true", "1"}
                for key in ("IsSafetyBlock", "FailSafe", "IsFailsafe")
            )
        )
        is_khp = _field_text(attrs, "IsKnowHowProtected").casefold() in {"true", "1"}
        members = _parse_interface_members(block_el)

        block_ir = BlockIR(
            file=file_path,
            version=version,
            plc_name=plc_name,
            group_path=gpath,
            name=name,
            kind=kind,
            number=bnum,
            language=language or kind,
            is_know_how_protected=is_khp,
            is_safety=is_safety,
            members=members,
        )

        if is_safety or kind in {"DB", "实例 DB", "ArrayDB"}:
            blocks.append(block_ir)
            continue

        objs = _child(block_el, "ObjectList")
        units = _children(objs, "SW.Blocks.CompileUnit")
        if not units:
            blocks.append(block_ir)
            continue

        for idx_u, unit in enumerate(units, 1):
            uattrs = _child(unit, "AttributeList")
            if uattrs is None:
                block_ir.unsupported_notes.append(f"网络 {idx_u} 缺少 AttributeList 属性")
                continue
            ulang = _field_text(uattrs, "ProgrammingLanguage").upper() or language
            source = _child(uattrs, "NetworkSource")
            pos_label = f"网络 {idx_u}"
            if source is None or len(source) == 0:
                if source is not None and not (source.text or "").strip():
                    block_ir.empty_networks += 1
                else:
                    block_ir.unsupported_notes.append(f"{pos_label} 缺少程序正文")
                continue

            node = source[0]
            node_local = _local(node)
            node_ns = node.tag.partition("}")[0].lstrip("{") if "}" in node.tag else ""

            if ulang in {"LAD", "FBD"} and node_local == "FlgNet" and (not node_ns or node_ns in FLGNET_NAMESPACES):
                if _child(node, "Parts") is None or _child(node, "Wires") is None:
                    block_ir.unsupported_notes.append(f"{pos_label} 缺少 Parts 或 Wires")
                else:
                    block_ir.lad_networks.append(
                        parse_xml_flgnet(node, pos_label, "", members, tag_addrs)
                    )
            elif ulang == "SCL" and node_local == "StructuredText":
                rendered = render_xml_structured_text(node, members, tag_addrs)
                if rendered is None:
                    block_ir.unsupported_notes.append(f"{pos_label} 的 SCL XML 含未支持结构")
                else:
                    block_ir.scl_units.append(SclUnitIR(
                        location=pos_label,
                        source=rendered,
                        is_full_block=(len(units) == 1),
                    ))
            elif ulang == "GRAPH" and node_local == "Graph":
                block_ir.graph_sequences.extend(parse_xml_graph(node, members, tag_addrs))
            else:
                block_ir.unsupported_notes.append(f"{pos_label} 的 {ulang or '未知语言'} ({node_local}) 暂未支持")

        blocks.append(block_ir)

    return version, blocks, ""
