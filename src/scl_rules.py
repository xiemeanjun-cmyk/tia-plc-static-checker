"""Static logic, dataflow, bounds, and scan-cycle checks for Siemens SCL."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from models import BlockIR, CallRecord, COUNTER_TYPES, EDGE_TYPES, MemberDecl, TIMER_TYPES


RULES = {
    "SCL001": "恒真/恒假分支循环条件，或变量与自身做无意义比较",
    "SCL002": "除法(/)或取模(MOD)的除数为零常量",
    "SCL003": "同一 CASE 内分支标签重复或范围区间重叠",
    "SCL004": "VAR_TEMP 临时标量变量在首次赋值前被直接读取",
    "SCL005": "在 IF / CASE 条件分支内调用定时器(TON/TOF/TP)或边沿指令",
    "SCL006": "对 REAL / LREAL 浮点数直接使用 = 或 <> 精确判等",
    "SCL007": "FOR 循环步长为 0，或在循环体内直接篡改循环控制变量",
    "SCL008": "数组常量下标超出接口声明的边界范围",
}

_DECIMAL = r"[0-9]+(?:_[0-9]+)*"
_TYPED_LIT = re.compile(
    r"(?P<tprefix>[A-Za-z_][A-Za-z0-9_]*)#(?P<tval>[+-]?(?:(?:2|8|16)#[0-9A-Fa-f_]+|[0-9][0-9_.]*(?:[Ee][+-]?[0-9_]+)?|TRUE|FALSE))",
    re.IGNORECASE,
)
_NUMBER = re.compile(
    rf"(?P<real>{_DECIMAL}(?:\.(?!\.)[0-9_]*(?:E[+-]?{_DECIMAL})?|E[+-]?{_DECIMAL}))"
    rf"|(?P<base>(?:2|8|16)\#[0-9A-F_]+)|(?P<integer>{_DECIMAL})",
    re.IGNORECASE,
)
_WORD = re.compile(r"#?[^\W\d]\w*")
_NEWLINE = re.compile(r"\r\n|\r|\n")
_PAIR = {":=", "=>", "::", "<=", ">=", "<>", "==", "..", "**", "+=", "-=", "*=", "/="}
_BOOLEAN_END = {"IF": "THEN", "ELSIF": "THEN", "WHILE": "DO", "UNTIL": "END_REPEAT"}
_OPERAND_END = {
    ")", "]", ";", ",", "+", "-", "*", "/", "MOD", "<", "<=", "=", "==", ">", ">=", "<>",
    "AND", "OR", "XOR", "THEN", "DO", "TO", "BY", "OF", "END_REPEAT", "END_IF", "ELSE", "ELSIF",
}
_COMPARE_OPS = {"=", "==", "<>", "<", "<=", ">", ">="}
_ASSIGN_OPS = {":=", "+=", "-=", "*=", "/="}

_SCALAR_TEMP_TYPES = frozenset({
    "BOOL", "BYTE", "WORD", "DWORD", "LWORD",
    "SINT", "INT", "DINT", "LINT",
    "USINT", "UINT", "UDINT", "ULINT",
    "REAL", "LREAL", "TIME", "LTIME", "CHAR", "WCHAR",
})

_FLOAT_TYPE_NAMES = frozenset({"REAL", "LREAL"})


@dataclass(frozen=True)
class Token:
    text: str       # Uppercased for keywords/numbers; original/uppercased for words
    raw: str        # Original case text
    line: int
    kind: str       # "word" | "integer" | "real" | "base" | "typed" | "string" | "quoted_id" | "symbol"


@dataclass
class CaseState:
    in_body: bool = False
    in_else: bool = False
    nest_depth: int = 0  # Nested IF / FOR / WHILE / REPEAT inside CASE arm
    ranges: list[tuple[int, int, int, str]] = field(default_factory=list)  # (lo, hi, line, raw_label)


@dataclass
class ForState:
    var_cf: str
    var_disp: str
    line: int


def _comment_end(source: str, index: int) -> int:
    depth = 1
    index += 2
    while index < len(source) and depth:
        if source.startswith("(*", index):
            depth += 1
            index += 2
        elif source.startswith("*)", index):
            depth -= 1
            index += 2
        else:
            index += 1
    return index


def _quote_end(source: str, index: int) -> int:
    delimiter = source[index]
    index += 1
    while index < len(source):
        if delimiter == "'" and source[index] == "$":
            index += 2
        elif source[index] == delimiter:
            if source.startswith(delimiter * 2, index):
                index += 2
            else:
                return index + 1
        else:
            index += 1
    return len(source)


def tokenize_scl(source: str) -> list[Token]:
    tokens: list[Token] = []
    line = 1
    index = 0
    n = len(source)
    while index < n:
        ch = source[index]
        pair = source[index:index + 2]
        if ch in "\r\n":
            line += 1
            index += 2 if pair == "\r\n" else 1
        elif ch.isspace() or ch == "\ufeff":
            index += 1
        elif pair == "//":
            nl = _NEWLINE.search(source, index + 2)
            index = nl.start() if nl else n
        elif pair == "(*":
            end = _comment_end(source, index)
            line += len(_NEWLINE.findall(source, index, end))
            index = end
        elif source.startswith('#"', index):
            end = _quote_end(source, index + 1)
            raw = source[index:end]
            tokens.append(Token(raw.upper(), raw, line, "quoted_id"))
            line += len(_NEWLINE.findall(source, index, end))
            index = end
        elif ch == '"':
            end = _quote_end(source, index)
            raw = source[index:end]
            tokens.append(Token(raw.upper(), raw, line, "quoted_id"))
            line += len(_NEWLINE.findall(source, index, end))
            index = end
        elif ch == "'":
            end = _quote_end(source, index)
            raw = source[index:end]
            tokens.append(Token("''", raw, line, "string"))
            line += len(_NEWLINE.findall(source, index, end))
            index = end
        elif (tmatch := _TYPED_LIT.match(source, index)) is not None:
            raw = tmatch.group(0)
            tokens.append(Token(raw.upper(), raw, line, "typed"))
            index = tmatch.end()
        elif (nmatch := _NUMBER.match(source, index)) is not None:
            raw = nmatch.group(0)
            tokens.append(Token(raw.upper(), raw, line, nmatch.lastgroup or "integer"))
            index = nmatch.end()
        elif (wmatch := _WORD.match(source, index)) is not None:
            raw = wmatch.group(0)
            tokens.append(Token(raw.upper(), raw, line, "word"))
            index = wmatch.end()
        elif pair in _PAIR:
            tokens.append(Token(pair, pair, line, "symbol"))
            index += 2
        else:
            tokens.append(Token(ch, ch, line, "symbol"))
            index += 1
    return tokens


def _parse_int_value(tok: Token, sign: int = 1) -> int | None:
    """Parse any integer token (decimal, 2#/8#/16#, INT#10, DINT#-5) to Python int."""
    s = tok.text.replace("_", "")
    if tok.kind == "integer":
        return sign * int(s, 10)
    if tok.kind == "base" and "#" in s:
        base_str, digits = s.split("#", 1)
        return sign * int(digits, int(base_str))
    if tok.kind == "typed" and "#" in s:
        tname, rest = s.split("#", 1)
        if tname in {"REAL", "LREAL", "BOOL", "TIME", "LTIME"}:
            return None
        inner_sign = -1 if rest.startswith("-") else 1
        if rest.startswith(("+", "-")):
            rest = rest[1:]
        if "#" in rest:
            b_s, digs = rest.split("#", 1)
            if b_s in {"2", "8", "16"}:
                return sign * inner_sign * int(digs, int(b_s))
            return None
        if rest.isdigit():
            return sign * inner_sign * int(rest, 10)
    return None


def _is_zero_literal(tok: Token) -> bool:
    ival = _parse_int_value(tok)
    if ival is not None:
        return ival == 0
    s = tok.text.replace("_", "")
    if tok.kind == "real":
        try:
            return float(s) == 0.0
        except ValueError:
            return False
    if tok.kind == "typed" and "#" in s:
        tname, rest = s.split("#", 1)
        if tname in {"REAL", "LREAL"}:
            try:
                return float(rest) == 0.0
            except ValueError:
                return False
    return False


def _bool_literal_value(tok: Token) -> bool | None:
    if tok.kind == "word" and tok.text in {"TRUE", "FALSE"}:
        return tok.text == "TRUE"
    if tok.kind == "typed" and tok.text in {"BOOL#TRUE", "BOOL#FALSE"}:
        return tok.text.endswith("TRUE")
    return None


def _is_float_literal(tok: Token) -> bool:
    if tok.kind == "real":
        return True
    if tok.kind == "typed" and "#" in tok.text:
        return tok.text.split("#", 1)[0] in _FLOAT_TYPE_NAMES
    return False


def _wrapped_single(tokens: list[Token], start: int, unary_ops: set[str]) -> tuple[Token, int, int, bool] | None:
    """Parse optional '(' and unary operators around a single literal token.
    Returns (literal_token, end_index, sign, bool_negate).
    """
    idx = start
    parens = 0
    negate = False
    sign = 1
    signed = False
    while idx < len(tokens):
        cur = tokens[idx].text
        if cur == "(":
            parens += 1
            signed = False
        elif cur in unary_ops and (cur == "NOT" or not signed):
            signed = True
            if cur == "NOT":
                negate = not negate
            elif cur == "-":
                sign = -sign
        else:
            break
        idx += 1

    if idx >= len(tokens):
        return None
    lit = tokens[idx]
    end = idx + 1 + parens
    if end > len(tokens) or any(t.text != ")" for t in tokens[idx + 1:end]):
        return None
    return lit, end, sign, negate


def _split_scl_blocks(source: str) -> list[tuple[int, str]]:
    """Split a multi-block .scl file into (line_offset, chunk) segments while preserving line numbers."""
    starts = [
        m.start()
        for m in re.finditer(
            r"^\s*(?:FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK)\b",
            source,
            re.IGNORECASE | re.MULTILINE,
        )
    ]
    if len(starts) <= 1:
        return [(0, source)]
    chunks: list[tuple[int, str]] = []
    for idx, st in enumerate(starts):
        ed = starts[idx + 1] if idx + 1 < len(starts) else len(source)
        line_off = source.count("\n", 0, st)
        chunks.append((line_off, source[st:ed]))
    return chunks
def _skip_Begin_header(tokens: list[Token]) -> int:
    """If a full .scl file includes VAR...END_VAR and BEGIN, return index after BEGIN."""
    depth_var = 0
    for i, tok in enumerate(tokens):
        if tok.text in {"VAR", "VAR_INPUT", "VAR_OUTPUT", "VAR_IN_OUT", "VAR_TEMP", "VAR_CONSTANT"}:
            depth_var += 1
        elif tok.text == "END_VAR" and depth_var > 0:
            depth_var -= 1
        elif tok.text == "BEGIN" and depth_var == 0:
            return i + 1
    return 0


def _local_var_name(tok: Token) -> str | None:
    """Extract clean local variable name (without leading # or quotes) if token is a #LocalVar."""
    if tok.kind in {"word", "quoted_id"} and tok.raw.startswith("#"):
        return tok.raw[1:].strip('"')
    return None


def audit_scl_unit(
    source: str,
    members: dict[str, MemberDecl] | None = None,
    block: BlockIR | None = None,
    unit_location: str = "",
) -> list[tuple[str, str, str, str]]:
    """Run SCL001~SCL008 on an SCL source unit and record timer/FB calls on block if provided."""
    findings: list[tuple[str, str, str, str]] = []
    members = members or {}
    all_tokens = tokenize_scl(source)
    if not all_tokens:
        return findings

    body_start = _skip_Begin_header(all_tokens)
    tokens = all_tokens[body_start:]
    if not tokens:
        return findings

    def fmt_loc(line: int) -> str:
        loc = f"第 {line} 行"
        return f"{unit_location} / {loc}" if unit_location else loc

    # Pre-classify local declarations from interface
    scalar_temps: dict[str, MemberDecl] = {}
    float_locals: set[str] = set()
    timer_edge_locals: dict[str, tuple[str, str]] = {}  # name_cf -> (kind, datatype)
    fb_locals: dict[str, str] = {}                      # multi-instance FB name_cf -> datatype
    array_locals: dict[str, MemberDecl] = {}

    for mkey, decl in members.items():
        dt_up = decl.datatype.strip().strip('"').upper()
        base_dt = _ARRAY_SPLIT(dt_up)
        if decl.section == "Temp" and not decl.array_bounds and dt_up in _SCALAR_TEMP_TYPES:
            scalar_temps[mkey] = decl
        if dt_up in _FLOAT_TYPE_NAMES:
            float_locals.add(mkey)
        if base_dt in TIMER_TYPES:
            timer_edge_locals[mkey] = ("TIMER", base_dt)
        elif base_dt in EDGE_TYPES:
            timer_edge_locals[mkey] = ("EDGE", base_dt)
        elif base_dt in COUNTER_TYPES:
            timer_edge_locals[mkey] = ("COUNTER", base_dt)
        elif decl.section == "Static" and not decl.array_bounds and dt_up not in _SCALAR_TEMP_TYPES and not dt_up.startswith(("STRUCT", "STRING", "WSTRING", "ARRAY", "DATE", "TOD", "DT", "DTL")):
            fb_locals[mkey] = decl.datatype.strip('"')
        if decl.array_bounds:
            array_locals[mkey] = decl

    temp_initialized: set[str] = set()
    temp_reported: set[str] = set()

    cases: list[CaseState] = []
    fors: list[ForState] = []
    cond_branch_depth = 0  # Nesting depth inside IF / CASE
    block_stack: list[str] = []  # Tracks "IF" | "CASE" | "FOR" | "WHILE" | "REPEAT"
    call_paren_depth = 0         # >0 when inside (...) of a function/FB call

    n = len(tokens)
    i = 0
    while i < n:
        tok = tokens[i]
        text = tok.text

        # Track control-flow nesting
        if text == "IF":
            block_stack.append("IF")
            cond_branch_depth += 1
            if cases and cases[-1].in_body:
                cases[-1].nest_depth += 1
        elif text == "END_IF":
            if block_stack and block_stack[-1] == "IF":
                block_stack.pop()
                cond_branch_depth = max(0, cond_branch_depth - 1)
            if cases and cases[-1].in_body and cases[-1].nest_depth > 0:
                cases[-1].nest_depth -= 1

        elif text == "CASE":
            block_stack.append("CASE")
            cond_branch_depth += 1
            if cases and cases[-1].in_body:
                cases[-1].nest_depth += 1
            cases.append(CaseState())
        elif text == "OF" and cases and not cases[-1].in_body:
            cases[-1].in_body = True
        elif text == "ELSE" and cases and cases[-1].in_body and cases[-1].nest_depth == 0:
            cases[-1].in_else = True
        elif text == "END_CASE":
            if cases:
                cases.pop()
            if block_stack and block_stack[-1] == "CASE":
                block_stack.pop()
                cond_branch_depth = max(0, cond_branch_depth - 1)
            if cases and cases[-1].in_body and cases[-1].nest_depth > 0:
                cases[-1].nest_depth -= 1

        elif text == "FOR":
            block_stack.append("FOR")
            if cases and cases[-1].in_body:
                cases[-1].nest_depth += 1
            # Parse FOR #idx[.member] := start TO end [BY step] DO
            if i + 1 < n:
                f_end = _skip_designator(tokens, i + 1)
                f_disp = "".join(t.raw for t in tokens[i + 1:f_end])
                f_key = f_disp.casefold().lstrip("#")
                lvar_head = _local_var_name(tokens[i + 1])
                if lvar_head and f_end == i + 2:
                    temp_initialized.add(lvar_head.casefold())
                fors.append(ForState(f_key, f_disp, tok.line))
                # Check FOR step == 0 if BY <const> is present before DO
                j = f_end
                while j < n and tokens[j].text not in {"DO", ";"}:
                    if tokens[j].text == "BY" and j + 1 < n:
                        step_res = _wrapped_single(tokens, j + 1, {"+", "-"})
                        if step_res is not None:
                            slit, send, ssign, _ = step_res
                            sval = _parse_int_value(slit, ssign)
                            if sval == 0 and send < n and tokens[send].text == "DO":
                                findings.append(("SCL007", "错误", fmt_loc(tokens[j].line), "FOR 循环的 BY 步长为常量 0，将造成死循环。"))
                    j += 1
        elif text == "REGION":
            block_stack.append("REGION")
        elif text == "END_REGION":
            if block_stack and block_stack[-1] == "REGION":
                block_stack.pop()
        elif text == "END_FOR":
            if fors:
                fors.pop()
            if block_stack and block_stack[-1] == "FOR":
                block_stack.pop()
            if cases and cases[-1].in_body and cases[-1].nest_depth > 0:
                cases[-1].nest_depth -= 1

        elif text in {"WHILE", "REPEAT"}:
            block_stack.append(text)
            if cases and cases[-1].in_body:
                cases[-1].nest_depth += 1
        elif text in {"END_WHILE", "END_REPEAT"}:
            if block_stack and block_stack[-1] == text[4:]:
                block_stack.pop()
            if cases and cases[-1].in_body and cases[-1].nest_depth > 0:
                cases[-1].nest_depth -= 1

        # SCL001: Constant boolean condition in IF / ELSIF / WHILE / UNTIL
        if text in _BOOLEAN_END:
            cond = _wrapped_single(tokens, i + 1, {"NOT"})
            if cond is not None:
                lit, end, _sign, neg = cond
                bval = _bool_literal_value(lit)
                if bval is not None and end < n and tokens[end].text == _BOOLEAN_END[text]:
                    final_val = "TRUE" if (bval != neg) else "FALSE"
                    findings.append((
                        "SCL001",
                        "复核",
                        fmt_loc(tok.line),
                        f"{text} 条件恒为 {final_val}，请核对分支或循环是否为临时调试代码。",
                    ))

        # SCL002: Division or MOD by zero constant (decimal 0, 0.0, 16#0, INT#0, REAL#0.0)
        if text in {"/", "MOD"} and i > 0:
            div_res = _wrapped_single(tokens, i + 1, {"+", "-"})
            if div_res is not None:
                lit, end, _sign, _neg = div_res
                if _is_zero_literal(lit) and (end == n or tokens[end].text in _OPERAND_END):
                    findings.append((
                        "SCL002",
                        "错误",
                        fmt_loc(tok.line),
                        f"{text} 运算的除数为零常量 ({lit.raw})。",
                    ))

        # SCL003: CASE label list (single values, comma lists, and lo..hi ranges)
        if (
            cases
            and cases[-1].in_body
            and not cases[-1].in_else
            and cases[-1].nest_depth == 0
            and i > 0
            and tokens[i - 1].text in {"OF", ";"}
        ):
            parsed_labels, colon_idx = _try_parse_case_labels(tokens, i)
            if colon_idx is not None:
                cstate = cases[-1]
                for lo, hi, lline, raw_lbl in parsed_labels:
                    overlap = next(
                        (prev for prev in cstate.ranges if max(lo, prev[0]) <= min(hi, prev[1])),
                        None,
                    )
                    if overlap is not None:
                        findings.append((
                            "SCL003",
                            "错误",
                            fmt_loc(lline),
                            f"同一 CASE 中的分支标签 {raw_lbl} 与第 {overlap[2]} 行的标签 {overlap[3]} 重复或区间重叠。",
                        ))
                    else:
                        cstate.ranges.append((lo, hi, lline, raw_lbl))
                i = colon_idx + 1
                continue

        # SCL001 (self-comparison X = X) & SCL006 (REAL/LREAL exact = or <>)
        if text in _COMPARE_OPS and i > 0 and i + 1 < n:
            # Exclude named parameter binding in some dialects (already := / => in SCL, '=' is always comparison)
            lhs_chain = _read_simple_chain_backward(tokens, i - 1)
            rhs_chain = _read_simple_chain_forward(tokens, i + 1)
            if lhs_chain and rhs_chain and lhs_chain[0] == rhs_chain[0]:
                # Ensure neither side continues with arithmetic/indexing right next to it
                l_start_idx = lhs_chain[2]
                r_end_idx = rhs_chain[2]
                prev_tok = tokens[l_start_idx - 1].text if l_start_idx > 0 else ";"
                next_tok = tokens[r_end_idx + 1].text if r_end_idx + 1 < n else ";"
                if prev_tok not in {".", "]", ")", "*", "/", "MOD", "+", "-"} and next_tok not in {"(", "[", ".", "*", "/", "MOD", "+", "-"}:
                    findings.append((
                        "SCL001",
                        "错误",
                        fmt_loc(tok.line),
                        f"比较运算 {lhs_chain[1]} {text} {rhs_chain[1]} 两侧完全相同，结果恒为定值。",
                    ))

            if text in {"=", "==", "<>"}:
                lhs_tok = tokens[i - 1]
                rhs_tok = tokens[i + 1]
                lhs_local = (_local_var_name(lhs_tok) or "").casefold()
                rhs_local = (_local_var_name(rhs_tok) or "").casefold()
                is_float_cmp = (
                    _is_float_literal(lhs_tok)
                    or _is_float_literal(rhs_tok)
                    or (lhs_local in float_locals and (i - 2 < 0 or tokens[i - 2].text != "."))
                    or (rhs_local in float_locals and (i + 2 >= n or tokens[i + 2].text != "."))
                )
                if is_float_cmp:
                    findings.append((
                        "SCL006",
                        "复核",
                        fmt_loc(tok.line),
                        f"对浮点数直接使用 {text} 精确判等，浮点舍入误差可能导致条件无法成立（建议改用差值绝对值 < 容差）。",
                    ))

        # Local variable checks: SCL004 (Temp read-before-write), SCL005 (Timer/Edge in IF/CASE),
        # SCL007 (FOR index mutation), SCL008 (Array constant out-of-bounds), plus Call recording!
        lvar = _local_var_name(tok)
        if lvar and (i == 0 or tokens[i - 1].text != "."):
            lkey = lvar.casefold()

            # Compute end of variable designator (#Var, #Var[0], #Var.Sub)
            desig_end = _skip_designator(tokens, i)
            next_sym = tokens[desig_end].text if desig_end < n else ""
            prev_sym = tokens[i - 1].text if i > 0 else ""

            # 1) SCL008: Check constant array bounds on #Arr[c1, c2]
            if lkey in array_locals and i + 1 < n and tokens[i + 1].text == "[":
                decl = array_locals[lkey]
                _check_array_subscripts(tokens, i + 2, decl, fmt_loc(tok.line), findings)

            # 2) SCL007: Check mutation of active FOR loop control variable (exact full designator match!)
            full_disp = "".join(t.raw for t in tokens[i:desig_end])
            full_key = full_disp.casefold().lstrip("#")
            if next_sym in _ASSIGN_OPS and any(fs.var_cf == full_key for fs in fors) and prev_sym != "FOR":
                findings.append((
                    "SCL007",
                    "不合规",
                    fmt_loc(tok.line),
                    f"在 FOR 循环体内直接修改了循环控制变量 {full_disp}，可能破坏循环次数或引发死循环。",
                ))

            # 3) Instance calls: #TimerInst(...) or #TimerInst.TON(...) or #MultiFbInst(...) or #TimerArr[0](...)
            if next_sym == "(":
                inst_disp = "".join(t.raw for t in tokens[i:desig_end])
                inst_canon_part = "".join(
                    "[?]" if (t.kind == "word" and t.raw.startswith("#") and idx_t > i) else t.text.casefold()
                    for idx_t, t in enumerate(tokens[i:desig_end], i)
                ).lstrip("#")
                # Strip trailing .TON / .TOF / .TP / .TONR / .R_TRIG / .F_TRIG from instance canonical key
                for suffix_m in (".ton", ".tof", ".tp", ".tonr", ".r_trig", ".f_trig", ".p_trig", ".n_trig", ".ctu", ".ctd", ".ctud"):
                    if inst_canon_part.endswith(suffix_m):
                        inst_canon_part = inst_canon_part[:-len(suffix_m)]
                        break
                if lkey in timer_edge_locals:
                    ckind, ctype = timer_edge_locals[lkey]
                    if cond_branch_depth > 0:
                        findings.append((
                            "SCL005",
                            "不合规",
                            fmt_loc(tok.line),
                            f"在 IF / CASE 条件分支内调用了定时器/边沿实例 {inst_disp} ({ctype})；分支未执行时其状态会冻结。",
                        ))
                    if block is not None:
                        block.calls.append(CallRecord(
                            plc_name=block.plc_name,
                            caller_block=block.label,
                            caller_key=block.block_key,
                            location=fmt_loc(tok.line),
                            callee_name=ctype,
                            callee_key=ctype.casefold(),
                            callee_kind=ckind,
                            instance_canonical=f"inst:local:{inst_canon_part}",
                            instance_display=inst_disp,
                            in_conditional=(cond_branch_depth > 0),
                        ))
                elif lkey in fb_locals and block is not None:
                    ctype = fb_locals[lkey]
                    block.calls.append(CallRecord(
                        plc_name=block.plc_name,
                        caller_block=block.label,
                        caller_key=block.block_key,
                        location=fmt_loc(tok.line),
                        callee_name=ctype,
                        callee_key=ctype.casefold(),
                        callee_kind="FB",
                        instance_canonical=f"inst:local:{inst_canon_part}",
                        instance_display=inst_disp,
                        in_conditional=(cond_branch_depth > 0),
                    ))

            # 4) SCL004: Scalar VAR_TEMP read before initialization
            if lkey in scalar_temps and lkey not in temp_initialized:
                is_write = (
                    next_sym in _ASSIGN_OPS
                    or prev_sym == "=>"
                    or prev_sym == "FOR"
                    or (call_paren_depth > 0 and prev_sym in {":=", "(", ","})
                )
                if is_write:
                    # Watch out for self-referential assignment `#tmp := #tmp + 1` where RHS reads #tmp!
                    if next_sym in {"+=", "-=", "*=", "/="}:
                        if lkey not in temp_reported:
                            temp_reported.add(lkey)
                            findings.append((
                                "SCL004",
                                "不合规",
                                fmt_loc(tok.line),
                                f"VAR_TEMP 临时变量 {tok.raw} 在首次赋值前即参与复合运算 ({next_sym})，初值不确定。",
                            ))
                    elif next_sym == ":=":
                        # Check if #tmp itself appears on RHS before ';' before marking initialized!
                        rhs_idx = desig_end + 1
                        while rhs_idx < n and tokens[rhs_idx].text != ";":
                            rv = _local_var_name(tokens[rhs_idx])
                            if rv and rv.casefold() == lkey and tokens[rhs_idx - 1].text != ".":
                                if lkey not in temp_reported:
                                    temp_reported.add(lkey)
                                    findings.append((
                                        "SCL004",
                                        "不合规",
                                        fmt_loc(tokens[rhs_idx].line),
                                        f"VAR_TEMP 临时变量 {tok.raw} 在首次赋值的右侧表达式中被先行读取，初值不确定。",
                                    ))
                                break
                            rhs_idx += 1
                    temp_initialized.add(lkey)
                else:
                    if lkey not in temp_reported:
                        temp_reported.add(lkey)
                        findings.append((
                            "SCL004",
                            "不合规",
                            fmt_loc(tok.line),
                            f"VAR_TEMP 临时标量变量 {tok.raw} 在首次赋值前即被读取，可能读到随机残留脏数据。",
                        ))

        # Global InstanceDB / FC calls in SCL: "InstDB"(...) or "FC_Name"(...)
        if tok.kind == "quoted_id" and not tok.raw.startswith("#") and (i == 0 or tokens[i - 1].text != "."):
            if i + 1 < n and tokens[i + 1].text == "(" and block is not None:
                gname = tok.raw.strip('"')
                block.calls.append(CallRecord(
                    plc_name=block.plc_name,
                    caller_block=block.label,
                    caller_key=block.block_key,
                    location=fmt_loc(tok.line),
                    callee_name=gname,
                    callee_key=gname.casefold(),
                    callee_kind="FC",
                    in_conditional=(cond_branch_depth > 0),
                ))

        # Maintain call_paren_depth so we know if a Temp variable is passed as an argument to a call
        if text == "(" and i > 0 and (tokens[i - 1].kind in {"word", "quoted_id"} or tokens[i - 1].text == "]"):
            call_paren_depth += 1
        elif text == ")" and call_paren_depth > 0:
            call_paren_depth -= 1
        elif text == ";":
            call_paren_depth = 0

        i += 1

    return findings


def _ARRAY_SPLIT(dt_up: str) -> str:
    m = re.match(r"ARRAY\s*\[[^\]]+\]\s+OF\s+(.+)", dt_up, re.IGNORECASE)
    return m.group(1).strip().strip('"') if m else dt_up


def _skip_designator(tokens: list[Token], start: int) -> int:
    """Advance past `#Var`, `.Member`, and `[...]` subscripts."""
    idx = start + 1
    n = len(tokens)
    while idx < n:
        if tokens[idx].text == "." and idx + 1 < n:
            idx += 2
        elif tokens[idx].text == "[":
            depth = 1
            idx += 1
            while idx < n and depth > 0:
                if tokens[idx].text == "[":
                    depth += 1
                elif tokens[idx].text == "]":
                    depth -= 1
                idx += 1
        else:
            break
    return idx


def _check_array_subscripts(
    tokens: list[Token],
    sub_start: int,
    decl: MemberDecl,
    location: str,
    findings: list[tuple[str, str, str, str]],
):
    """Check comma-separated constant integer indices inside #Arr[...] against decl.array_bounds."""
    dim = 0
    idx = sub_start
    n = len(tokens)
    while idx < n and dim < len(decl.array_bounds):
        sign = 1
        if tokens[idx].text in {"+", "-"}:
            sign = -1 if tokens[idx].text == "-" else 1
            idx += 1
        if idx >= n:
            break
        val = _parse_int_value(tokens[idx], sign)
        if val is not None and idx + 1 < n and tokens[idx + 1].text in {",", "]"}:
            lo, hi = decl.array_bounds[dim]
            if not (lo <= val <= hi):
                findings.append((
                    "SCL008",
                    "错误",
                    location,
                    f"数组 #{decl.name} 的第 {dim + 1} 维常量下标 [{val}] 超出声明范围 [{lo}..{hi}]。",
                ))
            dim += 1
            if tokens[idx + 1].text == "]":
                break
            idx += 2
        else:
            # Dynamic expression in this dimension: skip to next ',' at bracket depth 0 or closing ']'
            depth = 0
            while idx < n:
                t = tokens[idx].text
                if t in {"[", "("}:
                    depth += 1
                elif t == "]":
                    if depth == 0:
                        return
                    depth -= 1
                elif t == ")" and depth > 0:
                    depth -= 1
                elif t == "," and depth == 0:
                    dim += 1
                    idx += 1
                    break
                idx += 1


def _try_parse_case_labels(tokens: list[Token], start: int) -> tuple[list[tuple[int, int, int, str]], int | None]:
    """Attempt to parse a CASE arm label list `v1, v2..v3:` starting at `start`.
    Returns (list of (lo, hi, line, raw_text), index_of_colon) or ([], None) if not a CASE label.
    """
    idx = start
    n = len(tokens)
    items: list[tuple[int, int, int, str]] = []

    while idx < n:
        line = tokens[idx].line
        sign1 = 1
        raw_parts: list[str] = []
        if tokens[idx].text in {"+", "-"}:
            sign1 = -1 if tokens[idx].text == "-" else 1
            raw_parts.append(tokens[idx].raw)
            idx += 1
        if idx >= n:
            return [], None
        v1 = _parse_int_value(tokens[idx], sign1)
        if v1 is None:
            return [], None
        raw_parts.append(tokens[idx].raw)
        idx += 1

        v2 = v1
        if idx < n and tokens[idx].text == "..":
            raw_parts.append("..")
            idx += 1
            sign2 = 1
            if idx < n and tokens[idx].text in {"+", "-"}:
                sign2 = -1 if tokens[idx].text == "-" else 1
                raw_parts.append(tokens[idx].raw)
                idx += 1
            if idx >= n:
                return [], None
            v2_parsed = _parse_int_value(tokens[idx], sign2)
            if v2_parsed is None:
                return [], None
            v2 = v2_parsed
            raw_parts.append(tokens[idx].raw)
            idx += 1

        lo, hi = (v1, v2) if v1 <= v2 else (v2, v1)
        items.append((lo, hi, line, "".join(raw_parts)))

        if idx < n and tokens[idx].text == ",":
            idx += 1
            continue
        if idx < n and tokens[idx].text == ":":
            return items, idx
        return [], None

    return [], None


def _read_simple_chain_backward(tokens: list[Token], end_idx: int) -> tuple[str, str, int] | None:
    """Read a simple `A.B.C` or `#Var` chain ending at end_idx. Returns (canonical, display, start_idx)."""
    if tokens[end_idx].kind not in {"word", "quoted_id"}:
        return None
    parts = [tokens[end_idx]]
    idx = end_idx
    while idx >= 2 and tokens[idx - 1].text == "." and tokens[idx - 2].kind in {"word", "quoted_id"}:
        parts.append(tokens[idx - 2])
        idx -= 2
    parts.reverse()
    if len(parts) == 1 and parts[0].text in {"TRUE", "FALSE"}:
        return None
    canon = ".".join(p.text.casefold() for p in parts)
    disp = ".".join(p.raw for p in parts)
    return canon, disp, idx


def _read_simple_chain_forward(tokens: list[Token], start_idx: int) -> tuple[str, str, int] | None:
    """Read a simple `A.B.C` or `#Var` chain starting at start_idx. Returns (canonical, display, end_idx)."""
    n = len(tokens)
    if tokens[start_idx].kind not in {"word", "quoted_id"}:
        return None
    parts = [tokens[start_idx]]
    idx = start_idx
    while idx + 2 < n and tokens[idx + 1].text == "." and tokens[idx + 2].kind in {"word", "quoted_id"}:
        parts.append(tokens[idx + 2])
        idx += 2
    if len(parts) == 1 and parts[0].text in {"TRUE", "FALSE"}:
        return None
    canon = ".".join(p.text.casefold() for p in parts)
    disp = ".".join(p.raw for p in parts)
    return canon, disp, idx
