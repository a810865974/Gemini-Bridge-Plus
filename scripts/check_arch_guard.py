"""Check working tree source growth against HEAD from the repository root."""
import argparse
import ast
from collections import Counter
from pathlib import Path
import subprocess
import sys

UPSTREAM = {
    "backend/gemini_bridge/gembridge_ext/mcp_hub.py",
    "backend/gemini_bridge/gembridge_ext/mcp_discovery.py",
    "extension/src/bridge_overlay.js",
}
SOURCE = set(".py .pyw .js .mjs .cjs .ts .tsx .jsx .css .html .ps1 .sh .cs .rs .go .java .cpp .c .h .vue".split())
LEGACY_TEST = "backend/tests/test_gembridge_ext.py"


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args]).decode("utf-8-sig")  # noqa: S603,S607


def paths(*args: str) -> set[str]:
    return set(git(*args).split("\0")) - {""}


def long_functions(source: str):
    lines = source.splitlines()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            start = node.decorator_list[0].lineno if node.decorator_list else node.lineno
            length = node.end_lineno - start + 1
            if length > 120:
                yield "\n".join(lines[start - 1:node.end_lineno]), node.name, start, length


def test_counts(source: str) -> Counter[str]:
    return Counter(
        node.name for node in ast.walk(ast.parse(source))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
    )


def check(path: str, before: str | None, after: str) -> list[str]:
    file = Path(path)
    test = "tests" in file.parts or file.name.startswith("test_") or file.stem.endswith(("_test", ".test", ".spec"))
    limit = 1000 if test else 800
    old, new = len((before or "").splitlines()), len(after.splitlines())
    errors = []
    if old <= limit < new:
        errors.append(f"{path}: {old} -> {new} lines exceeds {limit}")
    elif old > limit and new - old > 80:
        errors.append(f"{path}: {old} -> {new} lines (+{new - old} exceeds +80)")
    if path == LEGACY_TEST:
        for name in test_counts(after) - test_counts(before or ""):
            errors.append(f"{path}: move new test to a separate file: {name}")
    if file.suffix.lower() in {".py", ".pyw"}:
        try:
            before_long = list(long_functions(before or ""))
            unchanged = Counter(item[0] for item in before_long)
            before_max: dict[str, int] = {}
            for _, bname, _, blen in before_long:
                before_max[bname] = max(before_max.get(bname, 0), blen)
        except SyntaxError:
            unchanged = Counter()
            before_max = {}
        for block, name, start, length in long_functions(after):
            if unchanged[block]:
                unchanged[block] -= 1
                continue
            message = f"{path}:{start}: {name} has {length} lines"
            if length > 150 and length >= before_max.get(name, 0):
                errors.append(message + " (limit 150)")
            else:
                print("WARNING:", message + " (recommended 120)")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--files", nargs="+")
    args = parser.parse_args()
    root = Path.cwd().resolve()
    tracked = paths("ls-tree", "-r", "--name-only", "-z", "HEAD")
    targets = args.files or sorted(
        paths("diff", "--name-only", "-z", "HEAD")
        | paths("ls-files", "--others", "--exclude-standard", "-z")
    )
    errors = []
    for target in targets:
        try:
            file = Path(target).resolve()
            path = file.relative_to(root).as_posix()
            if path in UPSTREAM or file.suffix.lower() not in SOURCE or not file.is_file():
                continue
            before = git("show", f"HEAD:{path}") if path in tracked else None
            errors.extend(check(path, before, file.read_text(encoding="utf-8-sig")))
        except (OSError, ValueError, SyntaxError, subprocess.CalledProcessError) as exc:
            errors.append(f"{target}: {exc}")
    for error in errors:
        print("ERROR:", error)
    return int(bool(errors))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
