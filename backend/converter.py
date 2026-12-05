"""Local-first DAX-to-Tableau conversion rules.

This is intentionally conservative: context-sensitive DAX expressions are
routed to the optional Gemini fallback rather than being presented as certain.
"""
from __future__ import annotations
import re
from dataclasses import dataclass, asdict


@dataclass
class Conversion:
    tableau: str
    method: str
    needs_ai: bool
    warnings: list[str]
    explanation: str

    def to_dict(self):
        return asdict(self)


# DAX constructs whose filter/row context or table semantics require model-aware translation.
COMPLEX_FUNCTIONS = (
    "CALCULATE", "CALCULATETABLE", "FILTER", "ALL", "ALLEXCEPT", "ALLSELECTED",
    "KEEPFILTERS", "REMOVEFILTERS", "USERELATIONSHIP", "CROSSFILTER", "TREATAS",
    "SUMX", "AVERAGEX", "COUNTX", "COUNTAX", "MAXX", "MINX", "RANKX", "CONCATENATEX",
    "RELATED", "RELATEDTABLE", "EARLIER", "EARLIEST", "LOOKUPVALUE", "SWITCH",
    "TOTALYTD", "TOTALQTD", "TOTALMTD", "DATESYTD", "DATESQTD", "DATESMTD",
    "SAMEPERIODLASTYEAR", "DATEADD", "PARALLELPERIOD", "DATESBETWEEN", "DATESINPERIOD",
    "SUMMARIZE", "ADDCOLUMNS", "SELECTCOLUMNS", "VALUES", "DISTINCT", "TOPN",
)
_COMPLEX_RE = re.compile(
    rf"\b(?:VAR|RETURN)\b|\b(?:{'|'.join(COMPLEX_FUNCTIONS)})\s*\(",
    re.IGNORECASE,
)

FUNC_MAP = {
    "SUM": "SUM", "AVERAGE": "AVG", "MIN": "MIN", "MAX": "MAX",
    "COUNT": "COUNT", "DISTINCTCOUNT": "COUNTD", "ABS": "ABS",
    "ROUND": "ROUND", "SQRT": "SQRT", "POWER": "POWER",
    "LEN": "LEN", "LEFT": "LEFT", "RIGHT": "RIGHT", "UPPER": "UPPER",
    "LOWER": "LOWER", "TRIM": "TRIM", "CONTAINSSTRING": "CONTAINS",
    "CONTAINSSTRINGEXACT": "CONTAINS", "ISBLANK": "ISNULL",
}


def _has_complex_marker(expr: str) -> bool:
    # Mask identifiers and string literals so names like [Return Amount] do not false-trigger.
    masked = re.sub(r"\[[^\[\]]*\]|\"[^\"]*\"|'[^']*'", " ", expr)
    return bool(_COMPLEX_RE.search(masked))


def _strip_table_qualification(expr: str) -> tuple[str, list[str]]:
    tables: list[str] = []

    def _repl(match: re.Match) -> str:
        tbl = match.group(1).strip().strip("'").replace("''", "'")
        if tbl not in tables:
            tables.append(tbl)
        return match.group(2)

    cleaned = re.sub(
        r"('(?:[^']|'')+'\s*|\b(?!(?:AND|OR|NOT|IN)\b)[A-Za-z_][A-Za-z0-9_]*)(\[[^\[\]]+\])",
        _repl,
        expr,
    )
    return cleaned, tables


def _find_matching_paren(expr: str, open_idx: int) -> int:
    depth, in_quote = 0, None
    for idx in range(open_idx, len(expr)):
        ch = expr[idx]
        if in_quote:
            if ch == in_quote:
                in_quote = None
        elif ch in ('"', "'"):
            in_quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return idx
    return -1


def _split_top_level_args(arg_str: str) -> list[str]:
    args, current, depth, in_quote = [], [], 0, None
    for ch in arg_str:
        if in_quote:
            current.append(ch)
            if ch == in_quote:
                in_quote = None
        elif ch in ('"', "'"):
            in_quote = ch
            current.append(ch)
        elif ch in ("(", "["):
            depth += 1
            current.append(ch)
        elif ch in (")", "]"):
            depth -= 1
            current.append(ch)
        elif ch == "," and depth == 0:
            args.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
    tail = "".join(current).strip()
    if tail or args:
        args.append(tail)
    return args


def _rewrite_call(expr: str, func_name: str, transform) -> str:
    pattern = re.compile(rf"\b{func_name}\s*\(", re.IGNORECASE)
    pos = 0
    while True:
        match = pattern.search(expr, pos)
        if not match:
            return expr
        open_idx = match.end() - 1
        close_idx = _find_matching_paren(expr, open_idx)
        if close_idx == -1:
            return expr
        args = _split_top_level_args(expr[open_idx + 1 : close_idx])
        replacement = transform(args)
        if replacement is None:
            pos = match.end()
            continue
        expr = expr[: match.start()] + replacement + expr[close_idx + 1 :]
        pos = match.start() + len(replacement)


def _replace_operators(expr: str) -> str:
    op_map = {"&&": " AND ", "||": " OR ", "&": " + "}

    def _repl(match: re.Match) -> str:
        op = match.group(1)
        return op_map[op] if op else match.group(0)

    out = re.sub(r'"[^"]*"|\'[^\']*\'|\s*(&&|\|\||&)\s*', _repl, expr)
    return re.sub(r" {2,}", " ", out).strip()


def _replace_function_calls(expr: str) -> str:
    expr = re.sub(r"\bBLANK\s*\(\s*\)", "NULL", expr, flags=re.IGNORECASE)
    expr = re.sub(r"\b(TRUE|FALSE)\s*\(\s*\)", lambda m: m.group(1).upper(), expr, flags=re.IGNORECASE)

    def _coalesce(args: list[str]) -> str | None:
        if len(args) == 2 and args[1] == "0":
            return f"ZN({args[0]})"
        if len(args) >= 2:
            out = args[-1]
            for arg in reversed(args[:-1]):
                out = f"IFNULL({arg}, {out})"
            return out
        return None

    def _divide(args: list[str]) -> str | None:
        if len(args) in (2, 3):
            num, den = args[0], args[1]
            alt = args[2] if len(args) == 3 else "NULL"
            return f"IIF({den} = 0 OR ISNULL({den}), {alt}, {num} / {den})"
        return None

    def _concat(args: list[str]) -> str | None:
        return " + ".join(args) if len(args) >= 2 else None

    def _if_expr(args: list[str]) -> str | None:
        if len(args) not in (2, 3):
            return None
        clauses = [(args[0], args[1])]
        else_part = args[2] if len(args) == 3 else None
        while else_part:
            nested = re.fullmatch(r"IF\s*\((.*)\)", else_part.strip(), re.IGNORECASE | re.DOTALL)
            if not nested:
                break
            inner = _split_top_level_args(nested.group(1))
            if len(inner) not in (2, 3):
                break
            clauses.append((inner[0], inner[1]))
            else_part = inner[2] if len(inner) == 3 else None
        lines = [f"IF {clauses[0][0]} THEN {clauses[0][1]}"]
        for cond, val in clauses[1:]:
            lines.append(f"ELSEIF {cond} THEN {val}")
        if else_part is not None:
            lines.append(f"ELSE {else_part}")
        lines.append("END")
        joiner = "\n" if len(clauses) > 1 else " "
        return joiner.join(lines)

    expr = _rewrite_call(expr, "COALESCE", _coalesce)
    expr = _rewrite_call(expr, "DIVIDE", _divide)
    expr = _rewrite_call(expr, "CONCATENATE", _concat)
    expr = _rewrite_call(expr, "IF", _if_expr)

    for dax_fn, tableau_fn in sorted(FUNC_MAP.items(), key=lambda x: -len(x[0])):
        expr = re.sub(rf"\b{dax_fn}\s*\(", f"{tableau_fn}(", expr, flags=re.IGNORECASE)
    return expr


def convert_locally(expression: str, table_name: str = "", calculated_field_name: str = "") -> Conversion:
    source = expression.strip()
    if not source:
        raise ValueError("Enter a DAX expression before converting.")
    if _has_complex_marker(source):
        return Conversion(
            "",
            "local-review",
            True,
            ["This expression uses DAX filter context, iterators, variables, or time intelligence."],
            "The expression was identified as context-sensitive and should be handled by the AI fallback or reviewed manually.",
        )

    # Strip an optional Power BI measure/column assignment header (e.g. "Sales Performance = ...").
    assign_match = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_ ]*?)\s*=(?![=>])\s*(.+)$", source, re.DOTALL)
    body = assign_match.group(2).strip() if assign_match else source

    result, stripped_tables = _strip_table_qualification(body)
    result = _replace_operators(result)
    result = _replace_function_calls(result)

    warnings = []
    if len(stripped_tables) > 1:
        warnings.append(
            f"Multiple Power BI tables were referenced ({', '.join(stripped_tables)}). "
            "Table prefixes were removed; confirm there are no field-name collisions in your Tableau data source."
        )
    if re.search(r"\b(AVERAGE|DISTINCTCOUNT|ISBLANK|CONTAINSSTRING|COALESCE|DIVIDE|IF)\s*\(", source, re.I):
        explanation = "Translated supported DAX functions to their Tableau equivalents. Review the output against your data source."
    else:
        explanation = "Converted using local rules; no Gemini API call was needed. Review the output in your Tableau workbook."
    return Conversion(result, "local-rules", False, warnings, explanation)
