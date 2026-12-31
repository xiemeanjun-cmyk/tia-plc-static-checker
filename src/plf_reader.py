"""Zero-Openness native reader for TIA Portal .zap14~.zap21 archives and .ap14~.ap21 projects.

Directly parses Siemens System/PEData.plf (ObjectFrame binary stream + embedded zlib/UTF-8 XMLs)
using only the Python standard library — no TIA Portal installation, Openness DLL, or whitelist required.
"""

from __future__ import annotations

import re
import struct
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections import defaultdict
from pathlib import Path
from typing import Callable

from models import (
    BISTABLE_TYPES,
    BlockIR,
    COUNTER_TYPES,
    CallRecord,
    EDGE_TYPES,
    GraphConnIR,
    GraphNodeIR,
    GraphSeqIR,
    LadNetWireIR,
    LadNetworkIR,
    LadPartIR,
    MemberDecl,
    PlcScopeIR,
    SclUnitIR,
    SymbolRef,
    TIMER_TYPES,
)


_ARRAY_RE = re.compile(r"Array\s*\[([^\]]+)\]\s+of\s+(.+)", re.IGNORECASE)
_ESC_HEX_RE = re.compile(r"_x([0-9A-Fa-f]{4})_")

# Default V18~V20 ObjectType IDs (overridden dynamically by <MetaInfo> when present)
_DEFAULT_CLASS_IDS = {
    "ProjectData": 0x00021028,
    "S7ControllerTargetData": 0x0010101C,
    "CodeBlockData": 0x00221001,
    "DataBlockData": 0x00221002,
    "CompileUnitData": 0x00221016,
    "IdentContainerData": 0x00221202,
    "IdentPartData": 0x00221201,
    "EAMTZTagData": 0x0002105C,
}

_SCL_TOKEN_MAP = {
    "FiSt": ";",
    "OpAs": ":=",
    "OpPlAs": "+=",
    "OpMiAs": "-=",
    "OpMuAs": "*=",
    "OpDiAs": "/=",
    "OpPl": "+",
    "OpMi": "-",
    "OpMu": "*",
    "OpDi": "/",
    "OpMOD": " MOD ",
    "OpPo": "**",
    "OpE": " = ",
    "OpU": " <> ",
    "OpL": " < ",
    "OpLE": " <= ",
    "OpG": " > ",
    "OpGE": " >= ",
    "OpAND": " AND ",
    "OpOR": " OR ",
    "OpXOR": " XOR ",
    "OpNOT": "NOT ",
    "OpPa": " => ",
    "BracO": "(",
    "BracC": ")",
    "BoxO": "[",
    "BoxC": "]",
    "Dot": ".",
    "Comma": ", ",
    "Colon": ": ",
    "CaseRange": "..",
    "KwIF": "IF ",
    "KwTHEN": " THEN",
    "KwELSIF": "ELSIF ",
    "KwELSE": "ELSE",
    "KwENDIF": "END_IF",
    "KwFOR": "FOR ",
    "KwTO": " TO ",
    "KwBY": " BY ",
    "KwDO": " DO",
    "KwENDFOR": "END_FOR",
    "KwWHILE": "WHILE ",
    "KwENDWHILE": "END_WHILE",
    "KwREPEAT": "REPEAT",
    "KwUNTIL": "UNTIL ",
    "KwENDREPEAT": "END_REPEAT",
    "KwCASE": "CASE ",
    "KwOF": " OF",
    "KwENDC": "END_CASE",
    "KwENDCASE": "END_CASE",
    "KwRETURN": "RETURN",
    "KwEXIT": "EXIT",
    "KwCONTINUE": "CONTINUE",
    "KwGOTO": "GOTO ",
    "KwEndRegion": "END_REGION",
}


class PlfReadError(Exception):
    pass


def _unescape_sv(text: str) -> str:
    return _ESC_HEX_RE.sub(lambda m: chr(int(m.group(1), 16)), text)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _parse_array_bounds(datatype: str) -> tuple[tuple[tuple[int, int], ...], str]:
    m = _ARRAY_RE.search(datatype)
    if not m:
        return (), datatype
    bounds = []
    for part in m.group(1).split(","):
        pm = re.match(r"\s*(-?\d+)\s*\.\.\s*(-?\d+)\s*", part)
        if not pm:
            return (), m.group(2).strip()
        bounds.append((int(pm.group(1)), int(pm.group(2))))
    return tuple(bounds), m.group(2).strip()


def _clean_ost_type(ost: str) -> str:
    """Convert 'Bool:33554433:Bool' or 'Multi_FB:33883113:R_TRIG' to 'Bool' / 'R_TRIG'."""
    if not ost:
        return ""
    parts = ost.split(":", 2)
    return parts[2].strip() if len(parts) == 3 else ost.strip()


def _extract_xml_streams(payload: bytes, objs: dict[tuple[int, int], bytes] | None = None) -> list[bytes]:
    """Extract both zlib-compressed (including 4096B multi-page) and raw UTF-8 BOM XML sub-streams."""
    results: list[tuple[int, bytes]] = []
    n = len(payload)

    # 1. Compressed zlib sub-streams (single or multi-4096B pages joined by varint lengths)
    pos = 0
    covered_ranges: list[tuple[int, int]] = []
    while pos < n - 6:
        m = re.search(b"\x78[\x01\x5e\x9c\xda]", payload[pos:])
        if not m:
            break
        zstart = pos + m.start()
        try:
            d = zlib.decompressobj()
            u = d.decompress(payload[zstart:])
            if not d.eof or len(u) < 12:
                pos = zstart + 1
                continue
            clen = n - zstart - len(d.unused_data)
            chunks = [u]
            cur = zstart + clen
            while len(chunks[-1]) == 4096 and cur < n - 4:
                v, sh, p2, ok_v = 0, 0, cur, False
                for _ in range(4):
                    if p2 >= n:
                        break
                    b = payload[p2]
                    p2 += 1
                    v |= (b & 0x7F) << sh
                    if not (b & 0x80):
                        ok_v = True
                        break
                    sh += 7
                if ok_v and p2 + 2 <= n and payload[p2] == 0x78 and payload[p2 + 1] in (0x01, 0x5E, 0x9C, 0xDA):
                    d2 = zlib.decompressobj()
                    u2 = d2.decompress(payload[p2:])
                    if d2.eof:
                        chunks.append(u2)
                        cur = p2 + (n - p2 - len(d2.unused_data))
                        continue
                break
            joined = b"".join(chunks).rstrip(b"\x00").lstrip(b"\xef\xbb\xbf")
            if joined.startswith(b"<"):
                results.append((zstart, joined))
                covered_ranges.append((zstart, cur))
            pos = cur
        except Exception:
            pos = zstart + 1

    # 2. Small uncompressed UTF-8 BOM XML sub-streams (\xef\xbb\xbf<Tag...>)
    bpos = 0
    while bpos < n - 8:
        idx = payload.find(b"\xef\xbb\xbf<", bpos)
        if idx == -1:
            break
        if any(lo <= idx < hi for lo, hi in covered_ranges):
            bpos = idx + 4
            continue
        raw_start = idx + 3
        # Determine root tag name so we slice cleanly to matching </RootTag> or self-closing />
        sub = payload[raw_start:min(n, raw_start + 32768)]
        decl_skip = 0
        if sub.startswith(b"<?xml"):
            qend = sub.find(b"?>")
            if qend != -1:
                decl_skip = qend + 2
                while decl_skip < len(sub) and sub[decl_skip] in b" \t\r\n":
                    decl_skip += 1
        tm = re.match(b"<([A-Za-z_][A-Za-z0-9_.:-]*)", sub[decl_skip:])
        if not tm:
            bpos = idx + 4
            continue
        rtag = tm.group(1)
        # Check self-closing root like <AdditionalInformation/>
        first_gt = sub.find(b">", decl_skip)
        if first_gt != -1 and sub[first_gt - 1:first_gt + 1] == b"/>":
            xml_bytes = sub[:first_gt + 1]
            results.append((idx, xml_bytes))
            bpos = raw_start + first_gt + 1
            continue
        close_tok = b"</" + rtag + b">"
        cend = sub.find(close_tok, decl_skip)
        if cend != -1:
            end_idx = cend + len(close_tok)
            results.append((idx, sub[:end_idx]))
            bpos = raw_start + end_idx
        else:
            bpos = idx + 4

    # 2. If object spilled into external 0x00070013 chunked blob objects, reassemble all chunks!
    if objs is not None:
        ext_refs = _find_external_blob_refs(payload, objs)
        if ext_refs:
            joined_ext = b"".join(
                _decompress_blob_pages(objs[(0x00070013, ri)]) for ri in ext_refs
            ).lstrip(b"\xef\xbb\xbf").rstrip(b"\x00")
            if joined_ext.startswith(b"<"):
                results.append((len(payload), joined_ext))

    results.sort(key=lambda item: item[0])
    return [data for _, data in results]


def _find_external_blob_refs(payload: bytes, objs: dict[tuple[int, int], bytes]) -> list[int]:
    """Find ordered sequence of (0x00070013, iid, 0) external 128KB blob references."""
    p = payload.find(b"\x13\x00\x07\x00")
    if p == -1:
        return []
    refs: list[int] = []
    n = len(payload)
    while p != -1:
        cur = p
        seq: list[int] = []
        while cur + 12 <= n and payload[cur:cur + 4] == b"\x13\x00\x07\x00" and payload[cur + 8:cur + 12] == b"\x00\x00\x00\x00":
            ri = struct.unpack_from("<I", payload, cur + 4)[0]
            if (0x00070013, ri) in objs:
                seq.append(ri)
                cur += 12
            else:
                break
        if len(seq) > len(refs):
            refs = seq
        p = payload.find(b"\x13\x00\x07\x00", max(p + 1, cur))
    return refs


def _decompress_blob_pages(payload: bytes) -> bytes:
    """Decompress sequential varint-length-framed 4096B zlib pages inside a 0x00070013 blob object."""
    n = len(payload)
    pos: int | None = None
    for m in re.finditer(b"\x78[\x01\x5e\x9c\xda]", payload[:512]):
        try:
            d = zlib.decompressobj()
            u = d.decompress(payload[m.start():])
            if d.eof and len(u) >= 8:
                pos = m.start()
                break
        except Exception:
            continue
    if pos is None:
        return b""

    out = bytearray()
    while pos < n - 4 and payload[pos] == 0x78 and payload[pos + 1] in (0x01, 0x5E, 0x9C, 0xDA):
        try:
            d = zlib.decompressobj()
            u = d.decompress(payload[pos:])
            if not d.eof:
                break
            out.extend(u)
            pos += (n - pos - len(d.unused_data))
        except Exception:
            break
        # Advance past 1..4 byte varint length prefix before next zlib page
        p2 = pos
        ok_varint = False
        for _ in range(4):
            if p2 >= n:
                break
            b = payload[p2]
            p2 += 1
            if not (b & 0x80):
                ok_varint = True
                break
        if ok_varint and p2 + 2 <= n and payload[p2] == 0x78 and payload[p2 + 1] in (0x01, 0x5E, 0x9C, 0xDA):
            pos = p2
        else:
            break
    return bytes(out).rstrip(b"\x00")


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    val = 0
    shift = 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
    return val, pos


def _parse_block_header(body: bytes, is_db: bool) -> tuple[str, str, int | None, bool] | None:
    """Extract (kind, name, number, is_library_or_sfb) from CodeBlockData or DataBlockData."""
    if is_db:
        m = re.search(b"(\x01\x01\x01|\x01\x01)\x03DB", body)
        if not m:
            return None
        kind = "DB" if len(m.group(1)) == 3 else "实例 DB"
        p = m.end()
    else:
        if re.search(b"[\x00\x01]{2,3}\x04(?:SFB|SFC)", body):
            return ("SFB", "", None, True)
        m_ob = re.search(b"[\x00\x01]{2,3}([\x03-\x30])(OB(?:\\.[A-Za-z0-9_]+)*)", body[:260])
        if m_ob and (m_ob.group(1)[0] - 1) == len(m_ob.group(2)):
            kind = "OB"
            p = m_ob.end()
        else:
            m = re.search(b"[\x00\x01]{2,3}\x03(OB|FB|FC)", body)
            if not m:
                return None
            kind = m.group(1).decode("ascii")
            p = m.end()

    v, p2 = _read_varint(body, p)
    if v <= 1 or p2 + (v - 1) > len(body):
        return (kind, "", None, b"PLUSBLOCK" in body[:300])
    slen = v - 1
    raw_name = body[p2:p2 + slen]
    if b"\x00\x00" in raw_name:
        return (kind, "", None, True)
    name = raw_name.decode("utf-8", errors="replace").strip()
    if not name:
        return (kind, "", None, True)

    after = body[p2 + slen:min(len(body), p2 + slen + 600)]
    mn = re.search(b"\x08\x00\x00\x00\x00\x00\x00\x00\x00(.{4})", after, re.DOTALL)
    bnum = struct.unpack("<I", mn.group(1))[0] if mn else None
    if bnum is not None and bnum > 999999:
        bnum = None
    return (kind, name, bnum, False)


def _parse_ident_parts(xml_blobs: list[bytes], tag_addrs: dict[str, str]) -> dict[str, dict]:
    """Parse all <IdentXmlPart> XML chunks of a block into an RID lookup dictionary."""
    raw_nodes: list[ET.Element] = []
    for blob in xml_blobs:
        if b"IdentXmlPart" not in blob[:240]:
            continue
        try:
            root = ET.fromstring(blob)
        except ET.ParseError:
            continue
        if _local(root.tag) == "IdentXmlPart":
            raw_nodes.extend(list(root))

    # Pass 1: constants first so array constant indices (RIDI) can resolve cleanly
    rid_info: dict[str, dict] = {}
    for elem in raw_nodes:
        kind = _local(elem.tag)
        id_el = next((c for c in elem if _local(c.tag) == "ID"), None)
        if id_el is None:
            continue
        rid = id_el.get("RID", "")
        if not rid:
            continue
        if kind in {"LiteralConstant", "LocalConstant"}:
            cb = next((c for c in elem.iter() if _local(c.tag) == "CB"), None)
            td = next((c for c in elem.iter() if _local(c.tag) == "TD"), None)
            dtype = _clean_ost_type(td.get("T", "")) if td is not None else ""
            val = ""
            disp = id_el.get("N", "")
            if cb is not None:
                val = cb.get("V", "")
                sv = _unescape_sv(cb.get("SV", ""))
                disp = sv or val or disp
                if not dtype:
                    dtype = cb.get("T", "")
            sym = SymbolRef(
                canonical=f"const:{dtype.casefold()}:{(val or disp).casefold()}",
                display=disp or val or "?",
                scope="const",
                section="Constant",
                datatype=dtype,
                const_value=val or disp,
            )
            rid_info[rid] = {"kind": kind, "sym": sym}

    # Pass 2: variables, blocks, instructions, multi-instances
    SECTION_MAP = {
        "I": "Input",
        "O": "Output",
        "X": "InOut",
        "S": "Static",
        "T": "Temp",
        "R": "Return",
        "C": "Constant",
    }

    for elem in raw_nodes:
        kind = _local(elem.tag)
        if kind in {"LiteralConstant", "LocalConstant"}:
            continue
        id_el = next((c for c in elem if _local(c.tag) == "ID"), None)
        if id_el is None:
            continue
        rid = id_el.get("RID", "")
        if not rid:
            continue
        name_attr = id_el.get("N", "").strip()
        td_top = next((c for c in elem.iter() if _local(c.tag) == "TD"), None)
        top_dtype = _clean_ost_type(td_top.get("T", "")) if td_top is not None else ""
        ssd = next((c for c in elem if _local(c.tag) == "SSD"), None)

        if kind in {"GlobalAccess", "InterfaceAccess", "MultInstAccess"}:
            is_local = kind != "GlobalAccess"
            sec_code = ssd.get("S", "") if ssd is not None else ""
            section = SECTION_MAP.get(sec_code, "Static" if kind == "MultInstAccess" else "")
            slice_mod = ssd.get("AM", "") if ssd is not None else ""
            aos = next((c for c in ssd if _local(c.tag) == "AOS"), None) if ssd is not None else None

            segs_disp: list[str] = []
            segs_canon: list[str] = []
            dyn_idx = False
            leaf_dtype = top_dtype

            if aos is not None and len(aos):
                for idx_ao, ao in enumerate(aos):
                    if _local(ao.tag) != "AO":
                        continue
                    aname = ao.get("N", "").strip()
                    if not aname:
                        continue
                    ao_tds = [c for c in ao if _local(c.tag) == "TD"]
                    ao_type = _clean_ost_type(ao_tds[0].get("T", "")) if ao_tds else ""
                    if ao_type:
                        leaf_dtype = ao_type
                    ridi = ao.get("RIDI", "").strip()
                    bounds, elem_type = _parse_array_bounds(ao_type)
                    idx_text = ""
                    if bounds:
                        leaf_dtype = elem_type
                        bo = int(ao.get("BO", "0") or "0")
                        bs = int(ao.get("BS", "0") or "0")
                        if ridi and ridi in rid_info and rid_info[ridi]["sym"].const_value is not None:
                            cval = rid_info[ridi]["sym"].const_value
                            try:
                                idx_text = str(int(cval))
                            except ValueError:
                                idx_text = cval
                        elif len(bounds) == 1 and bs > 0 and bo >= 0 and (bo % bs == 0) and not (ridi and ridi in rid_info and rid_info[ridi]["sym"].scope in {"local", "global"}):
                            idx_text = str(bounds[0][0] + bo // bs)
                        elif len(bounds) > 1 and bs > 0 and bo >= 0 and (bo % bs == 0) and not (ridi and ridi in rid_info and rid_info[ridi]["sym"].scope in {"local", "global"}):
                            # Flatten multi-dimensional element offset into exact indices
                            elem_ord = bo // bs
                            dims = []
                            for lo, hi in reversed(bounds):
                                span = max(1, hi - lo + 1)
                                elem_ord, rem = divmod(elem_ord, span)
                                dims.append(str(lo + rem))
                            dims.reverse()
                            idx_text = ",".join(dims)
                        elif ridi:
                            idx_text = "?"
                            dyn_idx = True
                        else:
                            idx_text = ",".join(str(lo) for lo, _ in bounds)
                    elif ridi:
                        if ridi in rid_info and rid_info[ridi]["sym"].const_value is not None:
                            idx_text = rid_info[ridi]["sym"].const_value
                        else:
                            idx_text = "?"
                            dyn_idx = True

                    disp_part = f'"{aname}"' if (not is_local and idx_ao == 0) else aname
                    canon_part = aname.casefold()
                    if idx_text:
                        disp_part += f"[{idx_text}]"
                        canon_part += f"[{idx_text.casefold()}]"
                    segs_disp.append(disp_part)
                    segs_canon.append(canon_part)

            if not segs_disp and name_attr:
                segs_disp = [name_attr]
                segs_canon = [name_attr.casefold()]

            if slice_mod:
                sm = f".%{slice_mod.upper()}"
                if segs_disp:
                    segs_disp[-1] += sm
                    segs_canon[-1] += sm.casefold()

            if is_local:
                disp = "#" + ".".join(segs_disp) if segs_disp else f"#Local_{rid}"
                canon = ("inst:" if kind == "MultInstAccess" else "local:") + ".".join(segs_canon or [rid])
                scope = "inst" if kind == "MultInstAccess" else "local"
            else:
                disp = ".".join(segs_disp) if segs_disp else f"Global_{rid}"
                canon = "global:db:" + ".".join(segs_canon or [rid])
                scope = "global"

            sym = SymbolRef(
                canonical=canon,
                display=disp,
                scope=scope,
                section=section,
                datatype=leaf_dtype,
                is_dynamic_index=dyn_idx,
            )
            rid_info[rid] = {"kind": kind, "sym": sym}

        elif kind == "SimpleAccess":
            sad = next((c for c in elem if _local(c.tag) == "SAD"), None)
            area_raw = sad.get("R", "") if sad is not None else ""
            ao_bit = int((ssd.get("AO", "-1") if ssd is not None else "-1") or "-1")
            area_prefix = {"Input": "%I", "Output": "%Q", "Memory": "%M", "Flag": "%M"}.get(area_raw, "")
            phys = f"{area_prefix}{ao_bit // 8}.{ao_bit % 8}" if (area_prefix and ao_bit >= 0) else ""
            if name_attr and phys:
                tag_addrs[name_attr.casefold()] = phys
            disp = f'"{name_attr}"' if name_attr else (phys or f"%Tag_{rid}")
            canon = f"global:tag:{name_attr.casefold()}" if name_attr else f"global:addr:{phys.casefold() or rid}"
            sym = SymbolRef(
                canonical=canon,
                display=disp,
                scope="global",
                datatype=top_dtype,
                phys_addr=phys,
            )
            rid_info[rid] = {"kind": kind, "sym": sym}

        elif kind in {"FBBlock", "FCBlock", "AufDBBlock", "DepDBBlock", "Instruction"}:
            bkind = "FB" if kind == "FBBlock" else "FC" if kind == "FCBlock" else "DB" if "DB" in kind else "INSTR"
            if kind == "Instruction":
                uname = name_attr.upper()
                if uname in TIMER_TYPES:
                    bkind = "TIMER"
                elif uname in EDGE_TYPES:
                    bkind = "EDGE"
                elif uname in COUNTER_TYPES:
                    bkind = "COUNTER"
                elif uname in BISTABLE_TYPES:
                    bkind = "BISTABLE"
            has_call_site = False
            cs_el = next((c for c in elem if _local(c.tag) == "CS"), None)
            if cs_el is not None:
                has_call_site = any(
                    _local(c.tag) == "C" and c.get("AK", "").lower() == "call"
                    for c in cs_el
                )
            sym = SymbolRef(
                canonical=f"{'inst:db:' if bkind == 'DB' else 'block:'}{name_attr.casefold()}",
                display=f'"{name_attr}"' if bkind in {"FB", "FC", "DB"} and name_attr else name_attr,
                scope="inst" if bkind == "DB" else "block",
                datatype=top_dtype or name_attr,
            )
            rid_info[rid] = {"kind": kind, "bkind": bkind, "name": name_attr, "sym": sym, "has_call_site": has_call_site}

    return rid_info


def _parse_plf_flgnet(root: ET.Element, location: str, rid_info: dict[str, dict]) -> LadNetworkIR:
    """Convert internal PEData.plf <FlgNet> into unified LadNetworkIR."""
    net = LadNetworkIR(location=location)
    parts_el = next((c for c in root if _local(c.tag) == "Parts"), None)
    wires_el = next((c for c in root if _local(c.tag) == "Wires"), None)
    if parts_el is None or wires_el is None:
        return net

    oref_map: dict[str, SymbolRef] = {}
    for item in parts_el:
        t = _local(item.tag)
        uid = item.get("UId", "")
        if not uid:
            continue
        if t == "ORef":
            info = rid_info.get(item.get("RefId", ""))
            if info is not None:
                oref_map[uid] = info["sym"]
        elif t == "Part":
            gate = item.get("Gate", "")
            neg = frozenset(
                c.get("PinName") or c.get("Name") or ""
                for c in item
                if _local(c.tag) == "Negated"
            )
            net.parts[uid] = LadPartIR(uid=uid, gate=gate, negated_pins=neg)
        elif t == "CRef":
            # User FB or FC call: <CRef UId="55" RefId="inst_or_fc"><CodeBlock RefId="fb_rid"/></CRef>
            inst_info = rid_info.get(item.get("RefId", ""))
            cb_el = next((c for c in item if _local(c.tag) == "CodeBlock"), None)
            cb_info = rid_info.get(cb_el.get("RefId", "")) if cb_el is not None else inst_info
            callee_name = (cb_info.get("name") or cb_info["sym"].display.strip('"')) if cb_info else ""
            callee_kind = cb_info.get("bkind", "FC") if cb_info else "FC"
            inst_sym = None
            if cb_el is not None and inst_info is not None:
                callee_kind = "FB"
                inst_sym = inst_info["sym"]
                if inst_sym.datatype.upper() in TIMER_TYPES:
                    callee_kind = "TIMER"
                elif inst_sym.datatype.upper() in EDGE_TYPES:
                    callee_kind = "EDGE"
                elif inst_sym.datatype.upper() in COUNTER_TYPES:
                    callee_kind = "COUNTER"
                elif inst_sym.datatype.upper() in BISTABLE_TYPES:
                    callee_kind = "BISTABLE"
            neg = frozenset(
                c.get("PinName") or c.get("Name") or ""
                for c in item
                if _local(c.tag) == "Negated"
            )
            net.parts[uid] = LadPartIR(
                uid=uid,
                gate="Call",
                negated_pins=neg,
                call_target=callee_name,
                call_kind=callee_kind,
                instance_sym=inst_sym,
            )
        elif t == "LRef":
            # Library / IEC instruction call: <LRef UId="41" RefId="5"><Instance RefId="45"/></LRef>
            instr_info = rid_info.get(item.get("RefId", ""))
            inst_el = next((c for c in item if _local(c.tag) == "Instance"), None)
            inst_info = rid_info.get(inst_el.get("RefId", "")) if inst_el is not None else None
            callee_name = (instr_info.get("name") or instr_info["sym"].display) if instr_info else "Instruction"
            uname = callee_name.upper()
            if uname in TIMER_TYPES:
                callee_kind = "TIMER"
            elif uname in EDGE_TYPES:
                callee_kind = "EDGE"
            elif uname in COUNTER_TYPES:
                callee_kind = "COUNTER"
            elif uname in BISTABLE_TYPES:
                callee_kind = "BISTABLE"
            else:
                callee_kind = "INSTR"
            inst_sym = inst_info["sym"] if inst_info else None
            if inst_sym is not None:
                dt_up = inst_sym.datatype.upper()
                if dt_up in TIMER_TYPES:
                    callee_kind = "TIMER"
                elif dt_up in EDGE_TYPES:
                    callee_kind = "EDGE"
                elif dt_up in COUNTER_TYPES:
                    callee_kind = "COUNTER"
                elif dt_up in BISTABLE_TYPES:
                    callee_kind = "BISTABLE"
            net.parts[uid] = LadPartIR(
                uid=uid,
                gate="Call",
                call_target=callee_name,
                call_kind=callee_kind,
                instance_sym=inst_sym,
            )

    for wire in wires_el:
        if _local(wire.tag) != "Wire":
            continue
        ocon_uids: list[str] = []
        pcons: list[tuple[str, str]] = []
        has_rail = False
        for ep in wire:
            et = _local(ep.tag)
            if et == "Powerrail":
                has_rail = True
            elif et in {"OCon", "IdentCon"}:
                ouid = ep.get("UId", "")
                if ouid:
                    ocon_uids.append(ouid)
            elif et in {"PCon", "NameCon"}:
                puid = ep.get("UId", "")
                pname = ep.get("PinName") or ep.get("Name") or ""
                if puid and pname:
                    pcons.append((puid, pname))
        if ocon_uids:
            sym = next((oref_map[u] for u in ocon_uids if u in oref_map), None)
            if sym is not None:
                for puid, pname in pcons:
                    if puid in net.parts:
                        net.parts[puid].pins[pname] = sym
            continue
        pts: list[tuple[str, str]] = []
        if has_rail:
            pts.append(("__RAIL__", "out"))
        pts.extend((u, p) for u, p in pcons if u in net.parts)
        if len(pts) >= 2:
            net.wires.append(LadNetWireIR(tuple(pts)))

    return net


def _render_plf_scl(root: ET.Element, rid_info: dict[str, dict], block_members: dict[str, MemberDecl]) -> str:
    """Reconstruct 1:1 readable SCL source code (preserving exact line numbers) from <SCLSource> AST,
    and enrich block_members with variable declarations from <Symbols> + rid_info.
    """
    symbols_el = next((c for c in root if _local(c.tag) == "Symbols"), None)
    if symbols_el is not None:
        for sym_node in symbols_el:
            st = _local(sym_node.tag)
            if st == "LocalTag":
                ref_id = sym_node.get("RefId", "")
                info = rid_info.get(ref_id)
                if info is not None:
                    sref: SymbolRef = info["sym"]
                    raw_name = sref.display.lstrip("#").split(".", 1)[0].split("[", 1)[0].strip('"')
                    if raw_name and raw_name.casefold() not in block_members:
                        bounds, _ = _parse_array_bounds(sref.datatype)
                        block_members[raw_name.casefold()] = MemberDecl(
                            name=raw_name,
                            section=sref.section,
                            datatype=sref.datatype,
                            array_bounds=bounds,
                        )

    rs = next((c for c in root if _local(c.tag) == "RootStatements"), None)
    if rs is None:
        return ""

    out: list[str] = []

    def walk(node: ET.Element):
        tag = _local(node.tag)
        if tag == "NL":
            cnt = int(node.get("NumNLs", "1") or "1")
            out.append("\n" * max(1, cnt))
            return
        if tag == "BL":
            cnt = int(node.get("NumBLs", "1") or "1")
            out.append(" " * max(1, cnt))
            return
        if tag == "LC":
            out.append("// " + node.get("TE", ""))
            return
        if tag in {"BC", "BCE"}:
            for ch in node:
                walk(ch)
            return
        if tag == "BCL":
            out.append("// " + node.get("TE", ""))
            return
        if tag in _SCL_TOKEN_MAP:
            out.append(_SCL_TOKEN_MAP[tag])
            return
        if tag == "SymVa":
            out.append(node.get("ODN", "") or "#Var")
            return
        if tag == "Const":
            if node.get("SI") == "ConstRegion":
                out.append("// " + node.get("TE", ""))
            else:
                out.append(node.get("ODN") or node.get("TE") or "0")
            return
        if tag == "Sub":
            out.append(node.get("ODN") or node.get("TE") or "Call")
            return
        if tag == "SymPa":
            fn = node.get("FormalName", "")
            if fn:
                out.append(fn + (" => " if node.get("SI") == "ParaOut" else " := "))
            return
        if tag == "Statement":
            te = node.get("TE", "").upper()
            if te in {"IF", "FOR", "WHILE", "REPEAT", "CASE", "REGION", "RETURN", "EXIT", "CONTINUE"}:
                out.append(te + " ")
        for ch in node:
            walk(ch)

    walk(rs)
    return "".join(out)


def _parse_plf_graph(
    gs_root: ET.Element,
    extra_xmls: list[ET.Element],
    rid_info: dict[str, dict],
) -> list[GraphSeqIR]:
    """Convert internal <GraphStructure> and transition <FlgNet RefId='...'> into unified GraphSeqIR."""
    flgnets_by_ref: dict[str, list[ET.Element]] = defaultdict(list)
    for xroot in extra_xmls:
        if _local(xroot.tag) == "FlgNet":
            ref_id = xroot.get("RefId", "")
            if ref_id:
                flgnets_by_ref[ref_id].append(xroot)

    seqs: list[GraphSeqIR] = []
    BRANCH_MAP = {
        "AltBegin": "AltBegin",
        "AltEnd": "AltEnd",
        "SimBegin": "SimBegin",
        "SimEnd": "SimEnd",
        "AlternativeBegin": "AltBegin",
        "AlternativeEnd": "AltEnd",
        "SimultaneousBegin": "SimBegin",
        "SimultaneousEnd": "SimEnd",
    }

    for pos, seq_el in enumerate([c for c in gs_root if _local(c.tag) == "Sequence"], 1):
        seq = GraphSeqIR(location=f"顺序器 {pos}")
        steps_el = next((c for c in seq_el if _local(c.tag) == "Steps"), None)
        trans_el = next((c for c in seq_el if _local(c.tag) == "Transitions"), None)
        branches_el = next((c for c in seq_el if _local(c.tag) == "Branches"), None)
        struct_el = next((c for c in seq_el if _local(c.tag) in {"Structure", "Connections"}), None)

        if steps_el is not None:
            for idx_s, st in enumerate(steps_el, 1):
                if _local(st.tag) != "Step":
                    continue
                uid_num = int(st.get("UId", "0") or "0")
                num = int(st.get("No") or st.get("Number") or (uid_num - 100000 if uid_num > 100000 else idx_s))
                is_init = st.get("Init", "false").strip().lower() in {"true", "1"}
                seq.nodes[("Step", num)] = GraphNodeIR(
                    kind="Step",
                    number=num,
                    name=st.get("Name", ""),
                    is_init=is_init,
                )

        if trans_el is not None:
            for idx_t, tr in enumerate(trans_el, 1):
                if _local(tr.tag) != "Transition":
                    continue
                uid_num = int(tr.get("UId", "0") or "0")
                num = int(tr.get("No") or tr.get("Number") or (uid_num - 200000 if uid_num > 200000 else idx_t))
                ref_id = tr.get("RefId", "")
                t_net = None
                for fn in flgnets_by_ref.get(ref_id, ()):
                    if any(p.get("Gate") == "TrCoil" for p in fn.iter() if _local(p.tag) == "Part"):
                        t_net = _parse_plf_flgnet(fn, f"顺序器 {pos} / 转换 T{num}", rid_info)
                        break
                seq.nodes[("Transition", num)] = GraphNodeIR(
                    kind="Transition",
                    number=num,
                    name=tr.get("Name", ""),
                    transition_net=t_net,
                )

        if branches_el is not None:
            for idx_b, br in enumerate(branches_el, 1):
                if _local(br.tag) != "Branch":
                    continue
                num = int(br.get("No") or br.get("Number") or idx_b)
                btype = BRANCH_MAP.get(br.get("Type", ""), br.get("Type", ""))
                seq.nodes[("Branch", num)] = GraphNodeIR(
                    kind="Branch",
                    number=num,
                    branch_type=btype,
                )

        if struct_el is not None:
            for idx_c, conn in enumerate(struct_el, 1):
                if _local(conn.tag) != "Connection":
                    continue
                children = list(conn)
                if len(children) < 2:
                    continue

                def parse_ep(ep_el: ET.Element) -> tuple[tuple[str, int] | None, bool]:
                    et = _local(ep_el.tag)
                    jump = ep_el.get("LinkType", "").lower() == "jump"
                    if et == "EndConnection":
                        return None, jump
                    for kname in ("Step", "Transition", "Branch"):
                        if et == kname + "Ref":
                            nval = int(ep_el.get("No") or ep_el.get("Number") or "0")
                            return (kname, nval), jump
                    return None, jump

                src_ep, j1 = parse_ep(children[0])
                dst_ep, j2 = parse_ep(children[1])
                if src_ep is not None:
                    seq.connections.append(GraphConnIR(idx_c, src_ep, dst_ep, is_jump=(j1 or j2)))

        seqs.append(seq)
    return seqs


def read_plf_bytes(plf: bytes, source_file: str, version_label: str, on_progress: Callable[[str], None]) -> list[PlcScopeIR]:
    """Parse an entire System/PEData.plf byte buffer into a list of PlcScopeIR."""
    if len(plf) < 130 or plf[:4] != b"@\x00\x00\x00":
        raise PlfReadError("不是有效的博途 PEData.plf 工程数据文件。")

    on_progress(f"正在免 Openness 直读解析工程数据  {Path(source_file).name}")
    objs: dict[tuple[int, int], bytes] = {}
    meta_xml: bytes | None = None
    off = 98
    total_len = len(plf)

    while off + 32 <= total_len:
        plen, tid, iid = struct.unpack_from("<III", plf, off)
        if plen < 0 or off + 32 + plen > total_len:
            break
        body = plf[off + 32:off + 32 + plen]
        if meta_xml is None and plen > 50000:
            m = re.search(b"\x78[\x01\x5e\x9c\xda]", body[:128])
            if m:
                try:
                    u = zlib.decompressobj().decompress(body[m.start():])
                    if b"<MetaInfo" in u[:320]:
                        meta_xml = u.rstrip(b"\x00")
                except Exception:
                    pass
        # Skip 49-byte transaction SHA-256 commit records so they do not overwrite object payloads
        if plen > 49:
            objs[(tid, iid)] = body
        off += 32 + plen

    class_ids = dict(_DEFAULT_CLASS_IDS)
    if meta_xml:
        try:
            for el in ET.fromstring(meta_xml).iter():
                if el.tag.endswith("ObjectType") and el.get("id", "").startswith("0x") and el.get("name"):
                    class_ids[el.attrib["name"]] = int(el.attrib["id"], 16)
        except ET.ParseError:
            pass

    t_plc = class_ids["S7ControllerTargetData"]
    t_cb = class_ids["CodeBlockData"]
    t_db = class_ids["DataBlockData"]
    t_cu = class_ids["CompileUnitData"]
    t_ic = class_ids["IdentContainerData"]
    t_ip = class_ids["IdentPartData"]

    # Map CodeBlockData / DataBlockData -> IdentPartData list via IdentContainerData
    # Strictly use ObjectFrame owner relation tag 0x00222201 (avoiding false matches with called blocks!)
    block_ident_parts: dict[tuple[int, int], list[int]] = defaultdict(list)
    cb_pack_prefix = struct.pack("<I", t_cb)
    db_pack_prefix = struct.pack("<I", t_db)
    ip_pack_prefix = struct.pack("<I", t_ip)
    ic_owner_rel = b"\x01\x22\x22\x00"

    for (tid, iid), body in objs.items():
        if tid != t_ic:
            continue
        owner: tuple[int, int] | None = None
        rp = body.find(ic_owner_rel)
        if rp != -1 and rp + 12 <= len(body):
            cand_tid, cand_iid = struct.unpack_from("<II", body, rp + 4)
            if cand_tid in (t_cb, t_db) and (cand_tid, cand_iid) in objs:
                owner = (cand_tid, cand_iid)
        if owner is None:
            # Fallback only when relation tag wasn't matched
            for prefix, btid in ((cb_pack_prefix, t_cb), (db_pack_prefix, t_db)):
                idx_p = body.find(prefix)
                if idx_p != -1 and idx_p + 8 <= len(body):
                    cand_iid = struct.unpack_from("<I", body, idx_p + 4)[0]
                    if (btid, cand_iid) in objs:
                        owner = (btid, cand_iid)
                        break
        if owner is None:
            continue
        idx_ip = body.find(ip_pack_prefix)
        seen_ips: set[int] = set()
        while idx_ip != -1 and idx_ip + 8 <= len(body):
            ip_iid = struct.unpack_from("<I", body, idx_ip + 4)[0]
            if ip_iid not in seen_ips and (t_ip, ip_iid) in objs:
                seen_ips.add(ip_iid)
                block_ident_parts[owner].append(ip_iid)
            idx_ip = body.find(ip_pack_prefix, idx_ip + 4)

    # Fallback reverse index: CodeBlockData -> CompileUnitData list (using owner relation 0x0002204a)
    fallback_cus: dict[int, list[int]] = defaultdict(list)
    cu_owner_rel = b"\x4a\x20\x02\x00"
    for (tid, iid), body in objs.items():
        if tid != t_cu:
            continue
        rp = body.find(cu_owner_rel)
        if rp != -1 and rp + 12 <= len(body):
            cand_tid, biid = struct.unpack_from("<II", body, rp + 4)
            if cand_tid == t_cb and (t_cb, biid) in objs:
                fallback_cus[biid].append(iid)
                continue
        idx_cb = body.find(cb_pack_prefix)
        while idx_cb != -1 and idx_cb + 8 <= len(body):
            biid = struct.unpack_from("<I", body, idx_cb + 4)[0]
            if (t_cb, biid) in objs:
                fallback_cus[biid].append(iid)
                break
            idx_cb = body.find(cb_pack_prefix, idx_cb + 1)

    # Identify real PLC targets (filtering out 1-block PLUSBLOCK library type stubs)
    plc_targets: list[tuple[int, list[int], list[int]]] = []
    for (tid, iid), body in objs.items():
        if tid != t_plc:
            continue
        cbs: list[int] = []
        dbs: list[int] = []
        seen_cb: set[int] = set()
        seen_db: set[int] = set()
        idx_c = body.find(cb_pack_prefix)
        while idx_c != -1 and idx_c + 8 <= len(body):
            ri = struct.unpack_from("<I", body, idx_c + 4)[0]
            if ri not in seen_cb and (t_cb, ri) in objs:
                seen_cb.add(ri)
                cbs.append(ri)
            idx_c = body.find(cb_pack_prefix, idx_c + 4)

        idx_d = body.find(db_pack_prefix)
        while idx_d != -1 and idx_d + 8 <= len(body):
            ri = struct.unpack_from("<I", body, idx_d + 4)[0]
            if ri not in seen_db and (t_db, ri) in objs:
                seen_db.add(ri)
                dbs.append(ri)
            idx_d = body.find(db_pack_prefix, idx_d + 4)

        if not cbs and not dbs:
            continue
        # Filter out virtual library type targets (0 DBs and <=1 CodeBlock with no real block header)
        real_cb_count = 0
        for ciid in cbs:
            hdr = _parse_block_header(objs[(t_cb, ciid)], is_db=False)
            if hdr is not None and not hdr[3] and hdr[1]:
                real_cb_count += 1
        if real_cb_count == 0 and not dbs:
            continue
        plc_targets.append((iid, cbs, dbs))

    plc_targets.sort(key=lambda item: item[0])
    scopes: list[PlcScopeIR] = []
    cu_pack_prefix = struct.pack("<I", t_cu)

    for plc_idx, (plc_iid, cbs, dbs) in enumerate(plc_targets, 1):
        plc_label = f"PLC_{plc_idx}" if len(plc_targets) > 1 else ""
        scope = PlcScopeIR(plc_name=plc_label)

        # Parse DataBlocks
        for diid in dbs:
            dbody = objs[(t_db, diid)]
            parsed = _parse_block_header(dbody, is_db=True)
            if parsed is None:
                continue
            dkind, dname, dnum, is_lib = parsed
            if is_lib or not dname:
                continue
            scope.blocks.append(BlockIR(
                file=source_file,
                version=version_label,
                plc_name=plc_label,
                group_path="",
                name=dname,
                kind=dkind,
                number=dnum,
                language="DB",
            ))

        # Parse CodeBlocks (OB / FB / FC)
        for biid in cbs:
            bbody = objs[(t_cb, biid)]
            parsed = _parse_block_header(bbody, is_db=False)
            if parsed is None:
                continue
            bkind, bname, bnum, is_lib = parsed
            if is_lib or bkind in {"SFB", "SFC"} or not bname:
                continue

            # Ordered CompileUnits inside CodeBlockData
            ordered_cus: list[int] = []
            seen_cu: set[int] = set()
            idx_u = bbody.find(cu_pack_prefix)
            while idx_u != -1 and idx_u + 8 <= len(bbody):
                cu_iid = struct.unpack_from("<I", bbody, idx_u + 4)[0]
                if cu_iid not in seen_cu and (t_cu, cu_iid) in objs:
                    seen_cu.add(cu_iid)
                    ordered_cus.append(cu_iid)
                idx_u = bbody.find(cu_pack_prefix, idx_u + 4)
            if not ordered_cus:
                ordered_cus = sorted(fallback_cus.get(biid, ()))

            # Build RID symbol map from IdentPartData (including spilled 0x00070013 external blobs!)
            ip_blobs: list[bytes] = []
            for ip_iid in block_ident_parts.get((t_cb, biid), ()):
                ip_blobs.extend(_extract_xml_streams(objs[(t_ip, ip_iid)], objs))
            rid_info = _parse_ident_parts(ip_blobs, scope.tag_addresses)

            block_ir = BlockIR(
                file=source_file,
                version=version_label,
                plc_name=plc_label,
                group_path="",
                name=bname,
                kind=bkind,
                number=bnum,
                language="",
            )

            # Populate local interface declarations already seen in rid_info
            for info in rid_info.values():
                sref: SymbolRef = info["sym"]
                if sref.scope == "local" and sref.section:
                    vname = sref.display.lstrip("#").split(".", 1)[0].split("[", 1)[0].strip('"')
                    if vname and vname.casefold() not in block_ir.members:
                        bounds, _ = _parse_array_bounds(sref.datatype)
                        block_ir.members[vname.casefold()] = MemberDecl(
                            name=vname,
                            section=sref.section,
                            datatype=sref.datatype,
                            array_bounds=bounds,
                        )

            cu_xml_roots: list[tuple[int, ET.Element]] = []
            graph_root: ET.Element | None = None
            all_graph_xmls: list[ET.Element] = []

            for net_idx, cu_iid in enumerate(ordered_cus, 1):
                cbody = objs[(t_cu, cu_iid)]
                xml_docs = _extract_xml_streams(cbody, objs)
                parsed_any = False
                for xbytes in xml_docs:
                    try:
                        xroot = ET.fromstring(xbytes)
                    except ET.ParseError:
                        continue
                    rtag = _local(xroot.tag)
                    if rtag == "GraphStructure":
                        graph_root = xroot
                        parsed_any = True
                    elif rtag in {"FlgNet", "SCLSource", "Actions", "AddInfos"}:
                        all_graph_xmls.append(xroot)
                        if rtag in {"FlgNet", "SCLSource"}:
                            cu_xml_roots.append((net_idx, xroot))
                        parsed_any = True
                if not parsed_any:
                    block_ir.empty_networks += 1

            if graph_root is not None:
                block_ir.language = "GRAPH"
                block_ir.graph_sequences.extend(_parse_plf_graph(graph_root, all_graph_xmls, rid_info))
                # Permanent Pre/Post LAD networks in GRAPH do not carry TrCoil/SvCoil/IlCoil
                perm_idx = 0
                for _, xroot in cu_xml_roots:
                    if _local(xroot.tag) != "FlgNet":
                        continue
                    gates = {p.get("Gate") for p in xroot.iter() if _local(p.tag) == "Part"}
                    if gates & {"TrCoil", "SvCoil", "IlCoil"}:
                        continue
                    perm_idx += 1
                    block_ir.lad_networks.append(
                        _parse_plf_flgnet(xroot, f"固定指令网络 {perm_idx}", rid_info)
                    )
            else:
                langs_seen: list[str] = []
                lad_idx = 0
                scl_idx = 0
                for _, xroot in cu_xml_roots:
                    rtag = _local(xroot.tag)
                    if rtag == "FlgNet":
                        lang_attr = xroot.get("Lang", "LAD").upper()
                        lcode = "FBD" if "FBD" in lang_attr else "LAD"
                        if lcode not in langs_seen:
                            langs_seen.append(lcode)
                        lad_idx += 1
                        net_ir = _parse_plf_flgnet(xroot, f"网络 {lad_idx + scl_idx}", rid_info)
                        if not net_ir.parts:
                            block_ir.empty_networks += 1
                        else:
                            block_ir.lad_networks.append(net_ir)
                    elif rtag == "SCLSource":
                        if "SCL" not in langs_seen:
                            langs_seen.append("SCL")
                        scl_idx += 1
                        rendered = _render_plf_scl(xroot, rid_info, block_ir.members)
                        loc = "" if len(cu_xml_roots) == 1 else f"网络 {lad_idx + scl_idx}"
                        block_ir.scl_units.append(SclUnitIR(
                            location=loc,
                            source=rendered,
                            is_full_block=(len(cu_xml_roots) == 1),
                        ))
                block_ir.language = "/".join(langs_seen) if langs_seen else "LAD"
                # If a non-system FB/FC has CompileUnits or no readable code and Know-How flag suspected
                if not cu_xml_roots and not ordered_cus and bkind in {"FB", "FC"}:
                    block_ir.is_know_how_protected = True

            # Harvest block-level FB/FC call edges directly from IdentXmlPart (covers SCL/GRAPH/FBD calls!)
            seen_ident_callees: set[str] = set()
            for info in rid_info.values():
                if info.get("kind") in {"FBBlock", "FCBlock"} and info.get("has_call_site"):
                    cname = info.get("name", "")
                    ckey = cname.strip('"').casefold()
                    if ckey and ckey not in seen_ident_callees:
                        seen_ident_callees.add(ckey)
                        block_ir.calls.append(CallRecord(
                            plc_name=block_ir.plc_name,
                            caller_block=block_ir.label,
                            caller_key=block_ir.block_key,
                            location="块调用关系(Ident)",
                            callee_name=cname,
                            callee_key=ckey,
                            callee_kind=info.get("bkind", "FC"),
                        ))

            scope.blocks.append(block_ir)

        scopes.append(scope)

    return scopes


def read_tia_project_or_archive(
    path: Path,
    version_hint: str,
    on_progress: Callable[[str], None],
) -> list[PlcScopeIR]:
    """Read a .zap* archive or .ap* project (or System/PEData.plf) directly with zero Openness."""
    suffix = path.suffix.casefold()
    vlabel = f"V{version_hint}（免Openness直读）" if version_hint else "免Openness直读"

    if suffix.startswith(".zap"):
        if not zipfile.is_zipfile(path):
            raise PlfReadError("归档文件不是有效的 ZIP 结构（可能已损坏或受外部加密）。")
        with zipfile.ZipFile(path, "r") as zf:
            plf_entries = [
                info for info in zf.infolist()
                if info.filename.replace("\\", "/").casefold().endswith("system/pedata.plf")
            ]
            if not plf_entries:
                raise PlfReadError("归档内未找到 System/PEData.plf。")
            # Pick primary project PEData.plf
            target_info = min(plf_entries, key=lambda item: len(item.filename))
            on_progress(f"正在从归档流式读取工程内核  {path.name}")
            plf_bytes = zf.read(target_info)
        return read_plf_bytes(plf_bytes, str(path), vlabel, on_progress)

    if path.is_dir():
        plf_file = path / "System" / "PEData.plf"
    elif path.name.casefold() == "pedata.plf":
        plf_file = path
    else:
        plf_file = path.parent / "System" / "PEData.plf"

    if not plf_file.is_file():
        raise PlfReadError(f"未找到工程数据文件：{plf_file}")
    plf_bytes = plf_file.read_bytes()
    return read_plf_bytes(plf_bytes, str(path), vlabel, on_progress)
