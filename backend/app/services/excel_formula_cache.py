"""
In-memory Excel Formula Evaluator, `set_formula` Helper, and OOXML `<v>` Cache Injector.

Openpyxl writes `<f>formula</f>` tags without evaluated `<v>` cached values, which
causes Excel Protected View, Google Drive Preview, iOS/Android previewers, and
`openpyxl.load_workbook(..., data_only=True)` to render blank cells.

This module:
1. Provides `set_formula(ws, cell_ref, formula, cached_value, ...)` to write a
   formula cell and record its pre-evaluated value in `cached_map`.
2. Provides `WorkbookFormulaEvaluator(wb)` to evaluate any formula cell in Python
   across all sheets (handling cross-sheet refs, IF/AND/OR/ISNUMBER/IFERROR/
   SUM/AVERAGE/AVERAGEIF/MEDIAN/MIN/MAX/QUARTILE/PERCENTILE.INC/ABS).
3. Post-processes serialized `.xlsx` bytes via `zipfile` + `xml.etree.ElementTree`
   to inject `<v>` cached values (and `t="str"` / numeric attributes) directly
   after `<f>` in every worksheet XML, with zero LibreOffice dependency.
"""

from __future__ import annotations

import datetime as _dt
import io
import logging
import math
import re
import statistics
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from openpyxl.utils import column_index_from_string, get_column_letter

logger = logging.getLogger(__name__)

_MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def set_formula(
    ws,
    cell_ref: str,
    formula: str,
    cached_value: Any = None,
    num_format: Optional[str] = None,
    font=None,
    fill=None,
    border=None,
    alignment=None,
    cached_map: Optional[Dict[Tuple[str, str], Any]] = None,
):
    """
    Writes `formula` into `ws[cell_ref]`, applies optional openpyxl styling, and
    records `(ws.title, normalized_ref) -> cached_value` in `cached_map`.
    """
    c = ws[cell_ref]
    c.value = formula
    if num_format is not None:
        c.number_format = num_format
    if font is not None:
        c.font = font
    if fill is not None:
        c.fill = fill
    if border is not None:
        c.border = border
    if alignment is not None:
        c.alignment = alignment
    if cached_map is not None:
        clean_ref = cell_ref.replace("$", "").upper()
        cached_map[(ws.title, clean_ref)] = cached_value
    return c


class WorkbookFormulaEvaluator:
    """Pure-Python recursive OOXML formula evaluator for deterministic workbook caching."""

    def __init__(self, wb: openpyxl.Workbook):
        self.wb = wb
        self.cache: Dict[Tuple[str, str], Any] = {}
        self.visiting: set[Tuple[str, str]] = set()

    def eval_cell(self, sheet: str, coord: str) -> Any:
        coord_clean = coord.replace("$", "").upper()
        key = (sheet, coord_clean)
        if key in self.cache:
            return self.cache[key]
        if key in self.visiting:
            raise ValueError(f"Circular reference detected at {sheet}!{coord_clean}")
        self.visiting.add(key)
        try:
            ws = self.wb[sheet]
            val = ws[coord_clean].value
            if isinstance(val, str) and val.startswith("="):
                res = self._eval_expr(val[1:].strip(), sheet)
            elif isinstance(val, _dt.datetime):
                res = float((val.date() - _dt.date(1899, 12, 30)).days)
            elif isinstance(val, _dt.date):
                res = float((val - _dt.date(1899, 12, 30)).days)
            else:
                res = val
            self.cache[key] = res
            return res
        finally:
            self.visiting.discard(key)

    @staticmethod
    def _is_range_ref(token: str) -> bool:
        return bool(
            re.fullmatch(
                r"(?:(?:'[^']+'|[A-Za-z0-9_]+)!)?\$?[A-Z]{1,3}\$?\d+:\$?[A-Z]{1,3}\$?\d+",
                token.strip(),
            )
        )

    def _expand_range_2d(self, rng_expr: str, default_sheet: str) -> List[List[Any]]:
        if "!" in rng_expr:
            sh, ref = rng_expr.split("!", 1)
            sh = sh.strip("'")
        else:
            sh, ref = default_sheet, rng_expr
        start_c, end_c = ref.replace("$", "").split(":")
        m1 = re.match(r"([A-Z]+)(\d+)", start_c)
        m2 = re.match(r"([A-Z]+)(\d+)", end_c)
        c1, r1 = column_index_from_string(m1.group(1)), int(m1.group(2))
        c2, r2 = column_index_from_string(m2.group(1)), int(m2.group(2))
        grid: List[List[Any]] = []
        for r in range(r1, r2 + 1):
            row_vals: List[Any] = []
            for c in range(c1, c2 + 1):
                row_vals.append(self.eval_cell(sh, f"{get_column_letter(c)}{r}"))
            grid.append(row_vals)
        return grid

    def _expand_range(self, rng_expr: str, default_sheet: str) -> List[Any]:
        grid = self._expand_range_2d(rng_expr, default_sheet)
        return [v for row in grid for v in row]

    def _split_args(self, args_str: str) -> List[str]:
        parts, cur, depth, in_q = [], [], 0, False
        for ch in args_str:
            if ch == '"':
                in_q = not in_q
                cur.append(ch)
            elif not in_q:
                if ch == "(":
                    depth += 1
                    cur.append(ch)
                elif ch == ")":
                    depth -= 1
                    cur.append(ch)
                elif ch == "," and depth == 0:
                    parts.append("".join(cur).strip())
                    cur = []
                else:
                    cur.append(ch)
            else:
                cur.append(ch)
        if cur:
            parts.append("".join(cur).strip())
        return parts

    def _to_num(self, v: Any) -> float:
        if isinstance(v, bool):
            return 1.0 if v else 0.0
        if isinstance(v, (int, float)):
            return float(v)
        raise ValueError(f"#VALUE! cannot coerce {v!r} to number")

    def _eval_expr(self, expr: str, sheet: str) -> Any:
        if expr.startswith('"') and expr.endswith('"') and expr.count('"') == 2:
            return expr[1:-1]

        def _eval_func(name: str, raw_args: str) -> Any:
            args = self._split_args(raw_args)
            name_u = name.upper()
            if name_u == "IF":
                cond = self._eval_expr(args[0], sheet)
                return self._eval_expr(args[1], sheet) if cond else (self._eval_expr(args[2], sheet) if len(args) > 2 else False)
            if name_u == "AND":
                return all(bool(self._eval_expr(a, sheet)) for a in args)
            if name_u == "OR":
                return any(bool(self._eval_expr(a, sheet)) for a in args)
            if name_u == "ISNUMBER":
                arg_clean = args[0].strip()
                m_xr = re.fullmatch(r"('[^']+'|[A-Za-z0-9_]+)!(\$?[A-Z]{1,3}\$?\d+)", arg_clean)
                m_lc = re.fullmatch(r"\$?[A-Z]{1,3}\$?\d+", arg_clean)
                if m_xr:
                    v = self.eval_cell(m_xr.group(1).strip("'"), m_xr.group(2))
                elif m_lc:
                    v = self.eval_cell(sheet, arg_clean)
                else:
                    v = self._eval_expr(arg_clean, sheet)
                return isinstance(v, (int, float)) and not isinstance(v, bool)
            if name_u == "ISBLANK":
                arg_clean = args[0].strip()
                m_xr = re.fullmatch(r"('[^']+'|[A-Za-z0-9_]+)!(\$?[A-Z]{1,3}\$?\d+)", arg_clean)
                m_lc = re.fullmatch(r"\$?[A-Z]{1,3}\$?\d+", arg_clean)
                v = self.eval_cell(m_xr.group(1).strip("'"), m_xr.group(2)) if m_xr else (self.eval_cell(sheet, arg_clean) if m_lc else self._eval_expr(arg_clean, sheet))
                return v is None or v == ""
            if name_u == "IFERROR":
                try:
                    return self._eval_expr(args[0], sheet)
                except Exception:
                    return self._eval_expr(args[1], sheet)
            if name_u == "ABS":
                return abs(self._to_num(self._eval_expr(args[0], sheet)))
            if name_u == "ROUND":
                val = self._to_num(self._eval_expr(args[0], sheet))
                nd = int(self._to_num(self._eval_expr(args[1], sheet)))
                return round(val, nd)
            if name_u == "CHOOSE":
                idx_v = int(self._to_num(self._eval_expr(args[0], sheet)))
                if idx_v < 1 or idx_v >= len(args):
                    raise ValueError("#VALUE! CHOOSE index out of range")
                return self._eval_expr(args[idx_v], sheet)
            if name_u == "TEXT":
                val = self._eval_expr(args[0], sheet)
                fmt = str(self._eval_expr(args[1], sheet))
                if not isinstance(val, (int, float)) or isinstance(val, bool):
                    return str(val or "")
                num = float(val)
                if "%" in fmt:
                    decimals = fmt.split(".")[1].count("0") if "." in fmt else 0
                    return f"{num * 100:.{decimals}f}%"
                clean_fmt = fmt.replace('"', "").replace("\\", "")
                decimals = clean_fmt.split(".")[1].rstrip("x% ,#0").count("0") if "." in clean_fmt else 0
                suffix = "x" if clean_fmt.endswith("x") else ""
                if "," in clean_fmt:
                    return f"{num:,.{decimals}f}{suffix}"
                return f"{num:.{decimals}f}{suffix}"
            if name_u == "SUM":
                total = 0.0
                for a in args:
                    vals = self._expand_range(a, sheet) if self._is_range_ref(a) else [self._eval_expr(a, sheet)]
                    for v in vals:
                        if isinstance(v, (int, float)) and not isinstance(v, bool):
                            total += float(v)
                return total
            if name_u == "SUMPRODUCT":
                arrays = [self._expand_range(a, sheet) if self._is_range_ref(a) else [self._eval_expr(a, sheet)] for a in args]
                length = min(len(ar) for ar in arrays) if arrays else 0
                tot = 0.0
                for idx_r in range(length):
                    prod = 1.0
                    for ar in arrays:
                        elem = ar[idx_r]
                        prod *= float(elem) if isinstance(elem, (int, float)) and not isinstance(elem, bool) else 0.0
                    tot += prod
                return tot
            if name_u in ("COUNT", "COUNTA", "COUNTIF"):
                vals = self._expand_range(args[0], sheet) if self._is_range_ref(args[0]) else [self._eval_expr(args[0], sheet)]
                if name_u == "COUNT":
                    return sum(1 for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool))
                if name_u == "COUNTA":
                    return sum(1 for v in vals if v is not None and v != "")
                crit = self._eval_expr(args[1], sheet)
                cnt = 0
                for v in vals:
                    if isinstance(crit, (int, float)) and not isinstance(crit, bool):
                        if isinstance(v, (int, float)) and not isinstance(v, bool) and float(v) == float(crit):
                            cnt += 1
                    else:
                        c_s = str(crit)
                        if c_s.startswith(">="):
                            if isinstance(v, (int, float)) and float(v) >= float(c_s[2:]):
                                cnt += 1
                        elif c_s.startswith("<="):
                            if isinstance(v, (int, float)) and float(v) <= float(c_s[2:]):
                                cnt += 1
                        elif c_s.startswith("<>"):
                            if str(v) != c_s[2:]:
                                cnt += 1
                        elif c_s.startswith(">"):
                            if isinstance(v, (int, float)) and float(v) > float(c_s[1:]):
                                cnt += 1
                        elif c_s.startswith("<"):
                            if isinstance(v, (int, float)) and float(v) < float(c_s[1:]):
                                cnt += 1
                        elif str(v).lower() == c_s.lower():
                            cnt += 1
                return cnt
            if name_u == "INDEX":
                grid = self._expand_range_2d(args[0], sheet) if ":" in args[0] else [[self._eval_expr(args[0], sheet)]]
                r_idx = int(self._to_num(self._eval_expr(args[1], sheet)))
                c_idx = int(self._to_num(self._eval_expr(args[2], sheet))) if len(args) > 2 else 1
                if len(grid) == 1 and len(args) == 2 and r_idx > 1:
                    # 1D row vector indexed by single arg
                    return grid[0][r_idx - 1]
                return grid[r_idx - 1][c_idx - 1]
            if name_u == "MATCH":
                target_v = self._eval_expr(args[0], sheet)
                arr = self._expand_range(args[1], sheet)
                m_type = int(self._to_num(self._eval_expr(args[2], sheet))) if len(args) > 2 else 1
                if m_type == 0:
                    for i_m, v_m in enumerate(arr, start=1):
                        if isinstance(target_v, str) and isinstance(v_m, str):
                            if target_v.strip().lower() == v_m.strip().lower():
                                return i_m
                        elif v_m == target_v:
                            return i_m
                    raise ValueError("#N/A MATCH not found")
                t_num = self._to_num(target_v)
                best_idx = None
                for i_m, v_m in enumerate(arr, start=1):
                    if not isinstance(v_m, (int, float)) or isinstance(v_m, bool):
                        continue
                    if m_type >= 1 and float(v_m) <= t_num:
                        best_idx = i_m
                    elif m_type <= -1 and float(v_m) >= t_num:
                        best_idx = i_m
                if best_idx is None:
                    raise ValueError("#N/A MATCH out of bounds")
                return best_idx
            if name_u in ("MEDIAN", "MIN", "MAX", "AVERAGE", "PERCENTILE.INC", "QUARTILE"):
                nums: List[float] = []
                if (self._is_range_ref(args[0]) and len(args) == 1) or name_u in ("PERCENTILE.INC", "QUARTILE"):
                    target = self._expand_range(args[0], sheet) if self._is_range_ref(args[0]) else [self._eval_expr(args[0], sheet)]
                else:
                    target = []
                    for a in args:
                        target.extend(self._expand_range(a, sheet) if self._is_range_ref(a) else [self._eval_expr(a, sheet)])
                for v in target:
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        nums.append(float(v))
                if not nums:
                    raise ValueError("#NUM! empty numeric sequence")
                nums.sort()
                if name_u == "MEDIAN":
                    return statistics.median(nums)
                if name_u == "MIN":
                    return min(nums)
                if name_u == "MAX":
                    return max(nums)
                if name_u == "AVERAGE":
                    return sum(nums) / len(nums)
                k = float(self._eval_expr(args[1], sheet))
                if name_u == "QUARTILE":
                    k = k / 4.0
                pos = k * (len(nums) - 1)
                lo = int(math.floor(pos))
                hi = int(math.ceil(pos))
                return nums[lo] + (nums[hi] - nums[lo]) * (pos - lo)
            if name_u == "AVERAGEIF":
                crit_vals = self._expand_range(args[0], sheet)
                crit = self._eval_expr(args[1], sheet)
                val_vals = self._expand_range(args[2], sheet) if len(args) > 2 else crit_vals
                nums = []
                for cv, vv in zip(crit_vals, val_vals):
                    if not isinstance(vv, (int, float)) or isinstance(vv, bool):
                        continue
                    if isinstance(crit, (int, float)) and not isinstance(crit, bool):
                        if isinstance(cv, (int, float)) and float(cv) == float(crit):
                            nums.append(float(vv))
                    elif str(crit) == "<>0":
                        if float(cv) != 0:
                            nums.append(float(vv))
                    elif str(cv).lower() == str(crit).lower():
                        nums.append(float(vv))
                if not nums:
                    raise ValueError("#DIV/0!")
                return sum(nums) / len(nums)
            raise ValueError(f"#NAME? unsupported function {name}")

        s = expr.replace("^", "**")

        # Handle top-level Excel string concatenation (&) outside quotes and parentheses
        concat_parts: List[str] = []
        cur_p: List[str] = []
        depth_p, in_qp = 0, False
        for ch_p in s:
            if ch_p == '"':
                in_qp = not in_qp
                cur_p.append(ch_p)
            elif not in_qp:
                if ch_p == "(":
                    depth_p += 1
                    cur_p.append(ch_p)
                elif ch_p == ")":
                    depth_p = max(0, depth_p - 1)
                    cur_p.append(ch_p)
                elif ch_p == "&" and depth_p == 0:
                    concat_parts.append("".join(cur_p).strip())
                    cur_p = []
                else:
                    cur_p.append(ch_p)
            else:
                cur_p.append(ch_p)
        if concat_parts:
            concat_parts.append("".join(cur_p).strip())
            rendered: List[str] = []
            for p_str in concat_parts:
                pv = self._eval_expr(p_str, sheet)
                if pv is None:
                    rendered.append("")
                elif isinstance(pv, bool):
                    rendered.append("TRUE" if pv else "FALSE")
                elif isinstance(pv, float) and pv.is_integer():
                    rendered.append(str(int(pv)))
                else:
                    rendered.append(str(pv))
            return "".join(rendered)
        m_top = re.match(r"^([A-Z][A-Z0-9_.]*)\((.*)\)$", s, flags=re.IGNORECASE | re.DOTALL)
        if m_top:
            depth = 0
            in_q = False
            matched_end = -1
            for idx in range(len(m_top.group(1)), len(s)):
                ch = s[idx]
                if ch == '"':
                    in_q = not in_q
                elif not in_q:
                    if ch == "(":
                        depth += 1
                    elif ch == ")":
                        depth -= 1
                        if depth == 0:
                            matched_end = idx
                            break
            if matched_end == len(s) - 1:
                return _eval_func(m_top.group(1), m_top.group(2))

        # Quote-aware innermost function evaluator (handles strings with '(' or ')' inside quotes)
        while True:
            in_q = False
            stack: List[Tuple[str, int]] = []
            replaced = False
            i_c = 0
            while i_c < len(s):
                ch = s[i_c]
                if ch == '"':
                    in_q = not in_q
                    i_c += 1
                    continue
                if not in_q:
                    m_fn = re.match(r"([A-Z][A-Z0-9_.]*)\(", s[i_c:], flags=re.IGNORECASE)
                    if m_fn and (i_c == 0 or not (s[i_c - 1].isalnum() or s[i_c - 1] in ("_", "'", "!"))):
                        fn_name = m_fn.group(1)
                        stack.append((fn_name, i_c))
                        i_c += len(fn_name) + 1
                        continue
                    if ch == "(" :
                        stack.append(("", i_c))
                    elif ch == ")" and stack:
                        fn_name, st_pos = stack.pop()
                        if fn_name:
                            raw_inner = s[st_pos + len(fn_name) + 1 : i_c]
                            val = _eval_func(fn_name, raw_inner)
                            rep = f'"{val}"' if isinstance(val, str) else ("True" if isinstance(val, bool) and val else ("False" if isinstance(val, bool) else repr(val)))
                            s = s[:st_pos] + rep + s[i_c + 1 :]
                            replaced = True
                            break
                i_c += 1
            if not replaced:
                break

        # Replace cross-sheet refs ('Sheet Name'!$B$8 or Sheet!$C$11) outside quotes
        def _repl_xref(m_obj: re.Match) -> str:
            full = m_obj.group(0)
            if full.startswith('"'):
                return full
            sh = m_obj.group(1).strip("'")
            ref = m_obj.group(2)
            v = self.eval_cell(sh, ref)
            return f'"{v}"' if isinstance(v, str) else (repr(float(v)) if v is not None else "0.0")

        s = re.sub(r'"[^"]*"|(\'[^\']+\'|[A-Za-z0-9_]+)!(\$?[A-Z]{1,3}\$?\d+)', _repl_xref, s)

        # Replace same-sheet cell refs ($C$36, B8, etc.), ignoring text inside double quotes
        def _repl_local(m_obj: re.Match) -> str:
            full = m_obj.group(0)
            if full.startswith('"'):
                return full
            v = self.eval_cell(sheet, full)
            return f'"{v}"' if isinstance(v, str) else (repr(float(v)) if v is not None else "0.0")

        s = re.sub(r'"[^"]*"|\$?[A-Z]{1,3}\$?\d+\b', _repl_local, s)

        # Replace Excel comparison and string-concat (&) operators outside quotes cleanly
        out, in_q = [], False
        i = 0
        while i < len(s):
            ch = s[i]
            if ch == '"':
                in_q = not in_q
                out.append(ch)
                i += 1
            elif not in_q and s[i : i + 2] == "<>":
                out.append("!=")
                i += 2
            elif not in_q and ch == "&":
                out.append("+")
                i += 1
            elif not in_q and ch == "=" and (i == 0 or s[i - 1] not in "<>!"):
                out.append("==")
                i += 1
            else:
                out.append(ch)
                i += 1
        s_py = "".join(out)

        try:
            res = eval(s_py, {"__builtins__": {}}, {"True": True, "False": False})
            if isinstance(res, float) and (math.isnan(res) or math.isinf(res)):
                return ""
            return res
        except ZeroDivisionError:
            raise ValueError("#DIV/0!")
        except Exception:
            raise


def populate_cached_map(
    wb: openpyxl.Workbook,
    cached_map: Optional[Dict[Tuple[str, str], Any]] = None,
) -> Dict[Tuple[str, str], Any]:
    """
    Populates `(sheet_title, cell_ref) -> cached_value` for EVERY formula cell
    in `wb`, preserving explicitly recorded entries in `cached_map` and computing
    all remaining formula cells cleanly with `WorkbookFormulaEvaluator`.
    """
    out: Dict[Tuple[str, str], Any] = dict(cached_map or {})
    ev = WorkbookFormulaEvaluator(wb)
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and cell.value.startswith("="):
                    key = (ws.title, cell.coordinate.upper())
                    if key not in out:
                        try:
                            out[key] = ev.eval_cell(ws.title, cell.coordinate)
                        except Exception as e:
                            logger.debug(f"Cached eval note at {ws.title}!{cell.coordinate}: {e}")
    return out


def _map_sheet_titles_to_xml_paths(zin: zipfile.ZipFile) -> Dict[str, str]:
    """Reads `xl/workbook.xml` + `xl/_rels/workbook.xml.rels` to map title -> zip path."""
    title_to_path: Dict[str, str] = {}
    if "xl/workbook.xml" not in zin.namelist() or "xl/_rels/workbook.xml.rels" not in zin.namelist():
        return title_to_path

    rels_root = ET.fromstring(zin.read("xl/_rels/workbook.xml.rels"))
    rid_to_target: Dict[str, str] = {}
    for rel in rels_root:
        rid = rel.attrib.get("Id")
        tgt = rel.attrib.get("Target", "")
        if rid and tgt:
            norm = tgt.lstrip("/")
            if not norm.startswith("xl/"):
                norm = f"xl/{norm}"
            rid_to_target[rid] = norm

    wb_root = ET.fromstring(zin.read("xl/workbook.xml"))
    for sheet_el in wb_root.iter(f"{{{_MAIN_NS}}}sheet"):
        name = sheet_el.attrib.get("name")
        rid = sheet_el.attrib.get(f"{{{_REL_NS}}}id")
        if name and rid and rid in rid_to_target:
            title_to_path[name] = rid_to_target[rid]

    return title_to_path


def _inject_v_tags_into_sheet_xml(
    raw_xml: bytes,
    sheet_title: str,
    cached_map: Dict[Tuple[str, str], Any],
) -> bytes:
    """Injects cached `<v>` tags immediately after `<f>` inside `<c>` cells."""
    xml_str = raw_xml.decode("utf-8")
    for prefix, uri in re.findall(r'xmlns(?::([A-Za-z0-9_]+))?="([^"]+)"', xml_str[:1200]):
        ET.register_namespace(prefix or "", uri)

    root = ET.fromstring(raw_xml)
    f_tag = f"{{{_MAIN_NS}}}f"
    v_tag = f"{{{_MAIN_NS}}}v"
    c_tag = f"{{{_MAIN_NS}}}c"

    modified = False
    for c_el in root.iter(c_tag):
        coord = (c_el.attrib.get("r") or "").upper()
        if not coord:
            continue
        f_el = c_el.find(f_tag)
        if f_el is None:
            continue
        key = (sheet_title, coord)
        if key not in cached_map:
            continue

        val = cached_map[key]
        if val is None:
            continue

        # Locate or insert <v> immediately after <f>
        v_el = c_el.find(v_tag)
        if v_el is None:
            children = list(c_el)
            f_idx = children.index(f_el)
            v_el = ET.Element(v_tag)
            c_el.insert(f_idx + 1, v_el)

        if isinstance(val, bool):
            c_el.attrib["t"] = "b"
            v_el.text = "1" if val else "0"
            modified = True
        elif isinstance(val, (int, float)):
            if not (math.isnan(float(val)) or math.isinf(float(val))):
                c_el.attrib.pop("t", None)
                v_el.text = repr(float(val)) if isinstance(val, float) else str(val)
                modified = True
        elif isinstance(val, str):
            c_el.attrib["t"] = "str"
            v_el.text = val
            modified = True

    if not modified:
        return raw_xml
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def inject_cached_values_into_xlsx(
    xlsx_bytes: bytes,
    cached_map: Dict[Tuple[str, str], Any],
) -> bytes:
    """
    Post-processes an in-memory `.xlsx` archive so every formula cell gets its
    evaluated `<v>` tag directly after `<f>` for Protected View / Drive / Mobile viewers.
    """
    if not cached_map:
        return xlsx_bytes

    in_buf = io.BytesIO(xlsx_bytes)
    out_buf = io.BytesIO()
    with zipfile.ZipFile(in_buf, "r") as zin:
        title_to_path = _map_sheet_titles_to_xml_paths(zin)
        path_to_title = {v: k for k, v in title_to_path.items()}

        with zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename in path_to_title:
                    data = _inject_v_tags_into_sheet_xml(data, path_to_title[item.filename], cached_map)
                zout.writestr(item, data)

    return out_buf.getvalue()
