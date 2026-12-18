"""Bounded Python data flow. Source expressions and values stay inside the scanner."""
from __future__ import annotations

import ast
import math
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from app.scanner.catalog import Catalog
from app.scanner.ir import Call, Sink, Site, Source
from app.scanner.python import Scope, bind_stmt, name

PII = {"email", "email_address", "phone", "phone_number", "ssn", "full_name", "user_email"}
SECRET = re.compile(r"(?:^|_)(?:api_?key|token|password|secret|access_key)$", re.I)
LOG = {"debug", "info", "warning", "error", "critical", "exception", "log"}
MAX_DEPTH = 24


@dataclass
class State:
    scope: Scope = field(default_factory=lambda: Scope({}, {}, {}, {}))
    values: dict[str, set[Source]] = field(default_factory=dict)
    numbers: dict[str, float] = field(default_factory=dict)
    caches: dict[str, float | None] = field(default_factory=dict)
    models: dict[str, str] = field(default_factory=dict)
    unsafe: set[str] = field(default_factory=set)

    def copy(self) -> State:
        return State(self.scope.copy(), self.values.copy(), self.numbers.copy(),
                     self.caches.copy(), self.models.copy(), self.unsafe.copy())

    def number(self, node: ast.AST | None, depth: int = 0) -> float | None:
        if node is None or depth > 8:
            return None
        if (isinstance(node, ast.Constant) and isinstance(node.value, (int, float))
                and not isinstance(node.value, bool)):
            if 0 <= node.value <= 1e12:
                return float(node.value)
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mult, ast.Add)):
            a = self.number(node.left, depth + 1)
            b = self.number(node.right, depth + 1)
            if a is not None and b is not None:
                return a * b if isinstance(node.op, ast.Mult) else a + b
        return self.numbers.get(name(node))


def flows(file: str, tree: ast.Module, exports: dict[str, Scope], calls: list[Call],
          catalog: Catalog, credentials: dict[tuple[int, int], set[str]]) -> list[Sink]:
    module = file[:-3].replace("/", ".")
    known = {(c.site.line, c.site.column, c.end): c for c in calls}
    events: list[Sink] = []

    def lookup(node: ast.Call) -> Call | None:
        return known.get((node.lineno, node.col_offset, (node.end_lineno, node.end_col_offset)))

    def site(node: ast.expr | ast.stmt) -> Site:
        return Site(file=file, line=node.lineno, column=node.col_offset)

    def inspect(node: ast.AST, st: State, depth: int = 0) -> set[Source]:
        if depth > MAX_DEPTH:
            if isinstance(node, (ast.expr, ast.stmt)):
                events.append(Sink(site(node), "unknown", set()))
            return set()
        symbol = name(node)
        if symbol and symbol in st.values:
            return st.values[symbol].copy()
        if isinstance(node, ast.Constant):
            if isinstance(node.value, str):
                return {Source("secret", node.lineno, node.col_offset, vendor)
                        for vendor in credentials.get((node.lineno, node.col_offset), set())}
            return set()
        if isinstance(node, ast.Call):
            return call(node, st, depth)
        sources: set[Source] = set()
        for child in ast.iter_child_nodes(node):
            sources.update(inspect(child, st, depth + 1))
        if not isinstance(node, ast.expr):
            return sources
        key = symbol.split(".")[-1]
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
            key = str(node.slice.value)
        ref = st.scope.ref(node) or key
        if ref.lower() in PII:
            sources.add(Source("pii", node.lineno, node.col_offset))
        if ref in catalog.env or SECRET.search(ref):
            sources.add(Source("secret", node.lineno, node.col_offset, catalog.env.get(ref)))
        return sources

    def call(node: ast.Call, st: State, depth: int) -> set[Source]:
        loc = site(node)
        func = name(node.func)
        owner, _, method = func.rpartition(".")
        qualified = st.scope.qualified(node.func)
        args = [inspect(arg, st, depth + 1) for arg in node.args]
        kw = {k.arg: k.value for k in node.keywords}
        fields = {k.arg: inspect(k.value, st, depth + 1) for k in node.keywords}
        data: set[Source] = set().union(*args, *fields.values())
        if qualified and qualified in catalog.sanitizers:
            return {s for s in data if s.kind != catalog.sanitizers[qualified]}
        ref = st.scope.ref(node)
        if ref and (ref in catalog.env or SECRET.search(ref)):
            data.add(Source("secret", loc.line, loc.column, catalog.env.get(ref)))
        if ref and ref.lower() in PII:
            data.add(Source("pii", loc.line, loc.column))

        def option(key: str, i: int) -> ast.expr | None:
            return kw.get(key, node.args[i] if len(node.args) > i else None)

        def payload(i: int) -> set[Source]:
            return fields.get("value", args[i] if len(args) > i else set())

        fact = lookup(node)
        target = fact.sdk if fact else None
        path = ""
        insecure = False
        if fact and fact.url:
            try:
                url = urlsplit(fact.url)
                path = url.path
                host = (url.hostname or "").lower().rstrip(".")
                target = catalog.hosts.get(host)
                if host == "gate.lg.localhost" and path.startswith("/proxy/"):
                    target, _, path = path[7:].partition("/")
                    if target not in catalog.hosts.values():
                        target = None
                insecure = url.scheme == "http" and target is not None
            except ValueError:
                events.append(Sink(loc, "unknown", set()))
        verify = kw.get("verify", kw.get("ssl"))
        if fact or qualified in {"httpx.Client", "httpx.AsyncClient", "aiohttp.TCPConnector"}:
            if isinstance(verify, ast.Constant):
                insecure |= verify.value is False
            elif verify is not None:
                if name(verify) in st.unsafe:
                    insecure = True
                elif not (qualified == "requests.get" and isinstance(verify, ast.BoolOp)
                          and isinstance(verify.op, ast.Or)
                          and isinstance(verify.values[-1], ast.Constant)
                          and verify.values[-1].value is True):
                    # Requests enables verification for a truthy CA path or True.
                    events.append(Sink(loc, "tls", set(), target, uncertain=True))
        if insecure or qualified == "ssl._create_unverified_context":
            events.append(Sink(loc, "tls", set(), target))
        if fact:
            if fact.sdk:
                return set()
            if fact.url:
                events.append(Sink(loc, "ai" if target == "groq" else "outbound", data, target))
            if target:
                return {Source("response", loc.line, loc.column, target, path)}
            return set()

        client = owner.split(".")[0]
        if method == "create" and owner.endswith((".chat.completions", ".responses")):
            model = st.models.get(client)
            if model:
                events.append(Sink(loc, "ai", data, model))
                return {Source("response", loc.line, loc.column, model)}
            if data:
                events.append(Sink(loc, "unknown", data))
        if func == "print" or qualified in {"logging." + level for level in LOG} or (
                method in LOG and owner.split(".")[-1] in {
                "logger", "log", "logging", "audit"}):
            events.append(Sink(loc, "log", data))
        if method in {"set", "setex"} and owner.split(".")[-1] in {"cache", "redis", "r"}:
            if method == "setex":
                ttl = st.number(option("time", 1))
                stored = payload(2)
            else:
                stored = payload(1)
                duration = option("timeout" if owner.endswith("cache") else "ex", 2)
                ttl = st.number(duration)
                if "px" in kw:
                    millis = st.number(kw["px"])
                    ttl = None if millis is None else millis / 1000
                elif duration is None and not owner.endswith("cache"):
                    ttl = math.inf
            events.append(Sink(loc, "cache", stored, ttl=ttl))
        if method in {"write", "write_text", "write_bytes", "writelines"} or (
                owner in {"db", "session", "cursor"} and method in {"add", "insert", "execute"}):
            events.append(Sink(loc, "cache", data, ttl=math.inf))
        if isinstance(node.func, ast.Attribute):
            data.update(inspect(node.func.value, st, depth + 1))
        return data

    def assign(target: ast.expr, value: ast.expr, sources: set[Source], st: State) -> None:
        if isinstance(target, ast.Subscript) and name(target.value) in st.caches:
            events.append(Sink(site(target), "cache", sources, ttl=st.caches[name(target.value)]))
            return
        symbol = name(target)
        if not symbol:
            return
        if symbol.endswith((".verify", ".check_hostname", ".verify_mode")):
            if ((isinstance(value, ast.Constant) and value.value is False)
                    or name(value) == "ssl.CERT_NONE"):
                events.append(Sink(site(target), "tls", set()))
        number = st.number(value)
        st.values[symbol] = sources
        st.numbers.pop(symbol, None)
        st.caches.pop(symbol, None)
        st.models.pop(symbol, None)
        st.unsafe.discard(symbol)
        if number is not None:
            st.numbers[symbol] = number
        if isinstance(value, ast.Call):
            qualified = st.scope.qualified(value.func)
            if qualified == "ssl._create_unverified_context":
                st.unsafe.add(symbol)
            if qualified == "cachetools.TTLCache":
                duration = next((k.value for k in value.keywords if k.arg == "ttl"),
                                value.args[1] if len(value.args) > 1 else None)
                st.caches[symbol] = st.number(duration)
            fact = lookup(value)
            if fact and fact.sdk == "groq":
                st.models[symbol] = fact.sdk

    def block(body: list[ast.stmt], st: State, depth: int = 0) -> None:
        for stmt in body:
            if depth > MAX_DEPTH:
                events.append(Sink(site(stmt), "unknown", set()))
                return
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                child = st.copy()
                if not isinstance(stmt, ast.ClassDef):
                    for arg in (*stmt.args.args, *stmt.args.posonlyargs, *stmt.args.kwonlyargs):
                        child.scope.clear(arg.arg)
                        child.values.pop(arg.arg, None)
                        child.numbers.pop(arg.arg, None)
                block(stmt.body, child, depth + 1)
            elif isinstance(stmt, (ast.Assign, ast.AnnAssign)) and stmt.value:
                data = inspect(stmt.value, st)
                for target in stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]:
                    assign(target, stmt.value, data, st)
            elif isinstance(stmt, (ast.If, ast.While, ast.For, ast.AsyncFor)):
                inspect(stmt.test if isinstance(stmt, (ast.If, ast.While)) else stmt.iter, st)
                left, right = st.copy(), st.copy()
                block(stmt.body, left, depth + 1)
                block(stmt.orelse, right, depth + 1)
                for key in left.values.keys() | right.values.keys():
                    st.values[key] = left.values.get(key, set()) | right.values.get(key, set())
                st.numbers = {k: v for k, v in left.numbers.items() if right.numbers.get(k) == v}
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    data = inspect(item.context_expr, st)
                    if item.optional_vars:
                        assign(item.optional_vars, item.context_expr, data, st)
                block(stmt.body, st, depth + 1)
            elif isinstance(stmt, ast.Try):
                block(stmt.body, st, depth + 1)
                for handler in stmt.handlers:
                    block(handler.body, st.copy(), depth + 1)
                block(stmt.orelse, st, depth + 1)
                block(stmt.finalbody, st, depth + 1)
            elif not isinstance(stmt, (ast.Import, ast.ImportFrom)):
                inspect(stmt, st)
            bind_stmt(st.scope, stmt, module, exports)

    block(tree.body, State())
    return events
