"""Stateless symbol outline extraction shared across power_pack and multi_engine."""
from __future__ import annotations

import ast
import re

_REPO_MAP_CODE_EXTS = frozenset({
    ".py",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".jsx",
    ".go",
    ".rs",
    ".java",
    ".kt",
    ".cs",
    ".sql",
    ".prisma",
    ".proto",
})

_JS_TYPE_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?"
    r"(class|interface|type|enum)\s+([A-Za-z_$][\w$]*)"
)
_JS_FUNC_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s+([A-Za-z_$][\w$]*)\s*\("
)
_JS_ARROW_RE = re.compile(
    r"^\s*export\s+(?:const|let)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>"
)
_JS_OUTLINE_FUNC_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s+"
    r"([A-Za-z_$][\w$]*)(?:\s*<[^;{}]+>)?\s*\("
)
_JS_OUTLINE_ARROW_RE = re.compile(
    r"^\s*(?:export\s+)?(?:const|let)\s+([A-Za-z_$][\w$]*)"
    r"(?:\s*:[^=]+)?\s*=\s*(?:async\s+)?(?:<[^;{}]+>\s*)?"
    r"(?:\([^)]*\)|[A-Za-z_$][\w$]*)(?:\s*:[^=;]+)?\s*=>"
)
_JS_OUTLINE_METHOD_RE = re.compile(
    r"^\s+(?:(?:public|private|protected|static|override|async|get|set)\s+)*"
    r"(?!if\b|for\b|while\b|switch\b|catch\b|with\b)"
    r"([A-Za-z_$][\w$]*)(?:\s*<[^;{}]+>)?\s*\([^)]*\)"
    r"(?:\s*:[^;{]+)?\s*\{"
)
_GO_TYPE_RE = re.compile(r"^\s*type\s+([A-Za-z_]\w*)\s+(struct|interface)\b")
_GO_FUNC_RE = re.compile(r"^\s*func\s+(?:\([^)]+\)\s*)?([A-Za-z_]\w*)\s*\(")
_RS_SYM_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(struct|enum|trait|type|fn)\s+([A-Za-z_]\w*)")
_JVM_TYPE_RE = re.compile(
    r"^\s*(?:(?:public|internal|private|protected|static|final|abstract|sealed|data|open)\s+)*"
    r"(class|interface|enum|record|struct)\s+([A-Za-z_]\w*)"
)
_SQL_TABLE_RE = re.compile(
    r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:TEMP(?:ORARY)?\s+)?(?:TABLE|VIEW|TYPE)\s+(?:IF\s+NOT\s+EXISTS\s+)?([`\"'\[]?[\w.]+[`\"'\]]?)",
    re.IGNORECASE,
)
_PRISMA_MODEL_RE = re.compile(r"^\s*(model|enum|type)\s+([A-Za-z_]\w*)")
_PROTO_MSG_RE = re.compile(r"^\s*(message|enum|service)\s+([A-Za-z_]\w*)")


def _format_py_class_bases(node: ast.ClassDef) -> str:
    bases = [
        getattr(b, "id", None) or getattr(b, "attr", None) or ""
        for b in node.bases[:2]
    ]
    return f"({','.join(b for b in bases if b)})" if any(bases) else ""


def _extract_python_symbols(text: str, *, max_syms: int = 8) -> list[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    classes: list[str] = []
    funcs: list[str] = []
    consts: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            classes.append(f"class {node.name}{_format_py_class_bases(node)}:L{node.lineno}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not node.name.startswith("__"):
                funcs.append(f"def {node.name}:L{node.lineno}")
        elif isinstance(node, ast.Assign) and len(consts) < 3:
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id.isupper() and len(tgt.id) >= 3:
                    consts.append(f"{tgt.id}:L{node.lineno}")
                    break
        elif isinstance(node, ast.AnnAssign) and len(consts) < 3:
            if isinstance(node.target, ast.Name) and node.target.id.isupper() and len(node.target.id) >= 3:
                consts.append(f"{node.target.id}:L{node.lineno}")
    # Prioritize classes (data structures) first, then public functions, then private helpers / constants
    pub_funcs = [f for f in funcs if not f.startswith("def _")]
    priv_funcs = [f for f in funcs if f.startswith("def _")]
    ordered = classes + pub_funcs + (priv_funcs if len(classes) + len(pub_funcs) < max_syms else [])
    if len(ordered) < max_syms:
        ordered.extend(consts)
    return ordered[:max_syms]


def _extract_regex_symbols(
    text: str, ext: str, *, max_syms: int = 8, preserve_order: bool = False,
) -> list[str]:
    types_out: list[str] = []
    funcs_out: list[str] = types_out if preserve_order else []
    limit = max_syms if preserve_order else max_syms * 2
    for idx, line in enumerate(text.splitlines(), start=1):
        if len(types_out) + (0 if preserve_order else len(funcs_out)) >= limit:
            break
        if ext in (".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx"):
            m = _JS_TYPE_RE.match(line)
            if m:
                types_out.append(f"{m.group(1)} {m.group(2)}:L{idx}")
                continue
            m = (_JS_OUTLINE_FUNC_RE if preserve_order else _JS_FUNC_RE).match(line)
            if m:
                funcs_out.append(f"fn {m.group(1)}:L{idx}")
                continue
            m = (_JS_OUTLINE_ARROW_RE if preserve_order else _JS_ARROW_RE).match(line)
            if not m and preserve_order:
                m = _JS_OUTLINE_METHOD_RE.match(line)
            if m:
                funcs_out.append(f"fn {m.group(1)}:L{idx}")
        elif ext == ".go":
            m = _GO_TYPE_RE.match(line)
            if m:
                types_out.append(f"{m.group(2)} {m.group(1)}:L{idx}")
                continue
            m = _GO_FUNC_RE.match(line)
            if m:
                funcs_out.append(f"fn {m.group(1)}:L{idx}")
        elif ext == ".rs":
            m = _RS_SYM_RE.match(line)
            if m:
                kind, name = m.group(1), m.group(2)
                if kind == "fn":
                    funcs_out.append(f"fn {name}:L{idx}")
                else:
                    types_out.append(f"{kind} {name}:L{idx}")
        elif ext in (".java", ".kt", ".cs"):
            m = _JVM_TYPE_RE.match(line)
            if m:
                types_out.append(f"{m.group(1)} {m.group(2)}:L{idx}")
        elif ext == ".sql":
            m = _SQL_TABLE_RE.match(line)
            if m:
                types_out.append(f"table {m.group(1)}:L{idx}")
        elif ext == ".prisma":
            m = _PRISMA_MODEL_RE.match(line)
            if m:
                types_out.append(f"{m.group(1)} {m.group(2)}:L{idx}")
        elif ext == ".proto":
            m = _PROTO_MSG_RE.match(line)
            if m:
                types_out.append(f"{m.group(1)} {m.group(2)}:L{idx}")
    return types_out if preserve_order else (types_out + funcs_out)[:max_syms]
