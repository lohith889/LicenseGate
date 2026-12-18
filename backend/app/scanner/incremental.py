"""Select changed files and importers, retaining dependencies for resolution."""
import ast
import posixpath
from collections import defaultdict
from pathlib import PurePosixPath

from tree_sitter import Node

from app.scanner.inputs import SCRIPT
from app.scanner.javascript import text


def paths(raw: bytes) -> set[str]:
    if raw and not raw.endswith(b"\0"):
        raise ValueError("expected NUL-delimited paths")
    names = {p.decode("utf-8") for p in raw.split(b"\0") if p}
    for name in names:
        if name.startswith("/") or "\\" in name or ".." in name.split("/") or ":" in name:
            raise ValueError("expected repository-relative paths")
    return names


def _python(module: str, tree: ast.Module) -> set[str]:
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            source = node.module or ""
            if node.level:
                source = ".".join([*module.split(".")[:-node.level], source]).strip(".")
            imports.add(source)
            imports.update(f"{source}.{a.name}".strip(".") for a in node.names)
    return {name.replace(".", "/") + suffix for name in imports
            for suffix in (".py", "/__init__.py")}


def _scripts(file: str, root: Node) -> set[str]:
    # Include every relative string, including require arguments and missing modules.
    imports = set()
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type in {"string", "template_string"}:
            path = text(node)[1:-1]
            if path.startswith("."):
                base = posixpath.normpath(posixpath.join(posixpath.dirname(file), path))
                imports.add(base)
                for ext in SCRIPT:
                    imports.update((base + ext, base + "/index" + ext))
        stack.extend(node.named_children)
    return imports


def closure(seeds: set[str], edges: dict[str, set[str]]) -> set[str]:
    seen = seeds.copy()
    todo = list(seeds)
    while todo:
        for name in edges.get(todo.pop(), set()):
            if name not in seen:
                seen.add(name)
                todo.append(name)
    return seen


def select_files(changed: set[str], modules: dict[str, ast.Module], files: dict[str, str],
                 scripts: dict[str, Node]) -> tuple[set[str], set[str]] | None:
    if any(PurePosixPath(f).suffix not in SCRIPT | {".py"} for f in changed):
        return None
    edges = {files[m]: _python(m, tree) for m, tree in modules.items()}
    edges.update({file: _scripts(file, root) for file, root in scripts.items()})
    reverse: dict[str, set[str]] = defaultdict(set)
    for file, deps in edges.items():
        for dep in deps:
            reverse[dep].add(file)
    affected = closure(changed, reverse)
    return affected, closure(affected, edges)
