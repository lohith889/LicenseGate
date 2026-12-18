"""Extract HTTP call sites without importing the repository."""
from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import urljoin

from app.scanner.ir import Call, Site


def name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return name(node.value) + "." + node.attr
    return ""


def literal(node: ast.AST, values: dict[str, str], depth: int = 0) -> str | None:
    if depth > 16:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.FormattedValue) and node.conversion == -1 and not node.format_spec:
        return literal(node.value, values, depth + 1)
    if isinstance(node, ast.JoinedStr):
        parts = node.values
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        parts = [node.left, node.right]
    elif isinstance(node, ast.Call) and name(node.func) in {"urljoin", "urllib.parse.urljoin"}:
        if len(node.args) == 2:
            base, path = (literal(n, values, depth + 1) for n in node.args)
            if base and path is not None:
                try:
                    return urljoin(base, path)
                except ValueError:
                    return None
        return None
    else:
        return values.get(name(node))
    result = ""
    for part in parts:
        value = literal(part, values, depth + 1)
        if value is None or len(result) + len(value) > 8192:
            return None
        result += value
    return result


def env(node: ast.AST) -> str | None:
    if isinstance(node, ast.Call) and name(node.func) in {"os.getenv", "os.environ.get"}:
        return literal(node.args[0], {}) if node.args else None
    if isinstance(node, ast.Subscript) and name(node.value) == "os.environ":
        return literal(node.slice, {})
    return None


@dataclass
class Scope:
    imports: dict[str, str]
    variables: dict[str, str]
    values: dict[str, str]
    clients: dict[str, str | None]

    def copy(self) -> Scope:
        return Scope(self.imports.copy(), self.variables.copy(), self.values.copy(),
                     self.clients.copy())

    def clear(self, symbol: str) -> None:
        for table in (self.imports, self.variables, self.values, self.clients):
            for key in list(table):
                if key == symbol or key.startswith(symbol + "."):
                    del table[key]

    def qualified(self, node: ast.AST) -> str:
        root, _, tail = name(node).partition(".")
        return (self.imports[root] + "." + tail).rstrip(".") if root in self.imports else ""

    def ref(self, node: ast.AST) -> str | None:
        if isinstance(node, ast.Call) and self.qualified(node.func) == "os.getenv" and node.args:
            return literal(node.args[0], self.values)
        if self.qualified(node).startswith("django.conf.settings."):
            return name(node).split(".")[-1]
        return env(node) or self.variables.get(name(node))

    def bind(self, symbol: str, node: ast.AST) -> None:
        if not symbol:
            return
        value = literal(node, self.values)
        ref = self.ref(node)
        alias = self.qualified(node)
        self.clear(symbol)
        if alias:
            self.imports[symbol] = alias
        if value is not None:
            self.values[symbol] = value
        if ref:
            self.variables[symbol] = ref
        if isinstance(node, ast.Call):
            ctor = self.qualified(node.func)
            if ctor in {"httpx.Client", "httpx.AsyncClient", "aiohttp.ClientSession",
                        "requests.Session"}:
                base = next((k.value for k in node.keywords if k.arg == "base_url"), None)
                self.clients[symbol] = literal(base, self.values) if base else None
            prefix = name(node.func) + "."
            for key, field in list(self.variables.items()):
                if key.startswith(prefix):
                    self.variables[symbol + "." + key[len(prefix):]] = field


def bind_stmt(scope: Scope, stmt: ast.stmt, module: str, exports: dict[str, Scope]) -> None:
    if isinstance(stmt, (ast.Import, ast.ImportFrom)):
        for alias in stmt.names:
            source = alias.name if isinstance(stmt, ast.Import) else stmt.module or ""
            if isinstance(stmt, ast.ImportFrom) and stmt.level:
                source = ".".join([*module.split(".")[:-stmt.level], source]).strip(".")
            local = alias.asname or alias.name
            scope.clear(local)
            prefix = "" if isinstance(stmt, ast.Import) else alias.name
            scope.imports[local] = (source + "." + prefix).rstrip(".")
            if source in exports:
                other = exports[source]
                for src, dest in ((other.values, scope.values), (other.variables, scope.variables)):
                    for key, value in src.items():
                        if not prefix or key == prefix or key.startswith(prefix + "."):
                            suffix = key[len(prefix):].lstrip(".")
                            dest[(local + "." + suffix).rstrip(".")] = value
                for key, base in other.clients.items():
                    if not prefix or key == prefix:
                        scope.clients[local if prefix else local + "." + key] = base
    elif isinstance(stmt, ast.Assign):
        for target in stmt.targets:
            scope.bind(name(target), stmt.value)
    elif isinstance(stmt, ast.AnnAssign) and stmt.value:
        scope.bind(name(stmt.target), stmt.value)
    elif isinstance(stmt, ast.ClassDef):
        scope.clear(stmt.name)
        settings = any(name(b).endswith("BaseSettings") for b in stmt.bases)
        for item in stmt.body:
            if isinstance(item, ast.Assign):
                for target in item.targets:
                    scope.bind(stmt.name + "." + name(target), item.value)
            elif isinstance(item, ast.AnnAssign):
                field = name(item.target)
                ref = scope.ref(item.value) if item.value else None
                if ref or settings:
                    scope.variables[stmt.name + "." + field] = ref or field


def index(modules: dict[str, ast.Module]) -> dict[str, Scope]:
    exports: dict[str, Scope] = {}
    for _ in range(4):
        updated = {}
        for module, tree in modules.items():
            scope = Scope({}, {}, {}, {})
            for stmt in tree.body:
                bind_stmt(scope, stmt, module, exports)
            updated[module] = scope
        if updated == exports:
            break
        exports = updated
    return exports


def calls(file: str, tree: ast.Module, modules: dict[str, Scope],
          sdk: dict[str, str]) -> Iterator[Call]:
    module = file[:-3].replace("/", ".")

    def inspect(node: ast.Call, scope: Scope) -> Iterator[Call]:
        site = Site(file=file, line=node.lineno, column=node.col_offset)
        end = (node.end_lineno, node.end_col_offset)
        qualified = scope.qualified(node.func)
        refs = {ref for expr in ast.walk(node) if (ref := scope.ref(expr))}
        if qualified in sdk:
            override = next((k.value for k in node.keywords if k.arg == "base_url"), None)
            if override is None:
                yield Call(site, None, refs, sdk[qualified], end)
            else:
                yield Call(site, literal(override, scope.values), refs, end=end)
            return
        client, _, method = qualified.rpartition(".")
        receiver, _, member = name(node.func).rpartition(".")
        if receiver in scope.clients:
            method = member
        elif client not in {"requests", "httpx", "aiohttp"}:
            return
        if method not in {"get", "post", "put", "patch", "delete", "head", "options", "request"}:
            return
        if client == "aiohttp" and method != "request":
            return
        position = int(method == "request")
        arg = next((k.value for k in node.keywords if k.arg == "url"),
                   node.args[position] if len(node.args) > position else None)
        try:
            url = literal(arg, scope.values) if arg else None
            if url and (base := scope.clients.get(receiver)):
                url = urljoin(base, url)
        except ValueError:
            url = None
        yield Call(site, url, refs, end=end)

    def block(body: list[ast.stmt], scope: Scope) -> Iterator[Call]:
        for stmt in body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                child = scope.copy()
                for arg in (*stmt.args.posonlyargs, *stmt.args.args, *stmt.args.kwonlyargs):
                    if arg.arg != "self":
                        child.clear(arg.arg)
                yield from block(stmt.body, child)
                scope.clear(stmt.name)
                continue
            if isinstance(stmt, ast.ClassDef):
                child = scope.copy()
                for method in stmt.body:
                    if isinstance(method, ast.FunctionDef) and method.name == "__init__":
                        for item in method.body:
                            if isinstance(item, ast.Assign):
                                for target in item.targets:
                                    if name(target).startswith("self."):
                                        child.bind(name(target), item.value)
                yield from block(stmt.body, child)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                nested = scope.copy()
                for context in stmt.items:
                    if context.optional_vars:
                        nested.bind(name(context.optional_vars), context.context_expr)
                    if isinstance(context.context_expr, ast.Call):
                        yield from inspect(context.context_expr, scope)
                yield from block(stmt.body, nested)
            else:
                for node in ast.walk(stmt):
                    if isinstance(node, ast.Call):
                        yield from inspect(node, scope)
            bind_stmt(scope, stmt, module, modules)

    yield from block(tree.body, Scope({}, {}, {}, {}))
