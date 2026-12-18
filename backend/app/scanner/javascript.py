"""Parse JS/TS into call and sink facts. Imports resolve only inside the scanned file map."""
from __future__ import annotations

import math
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import tree_sitter_javascript as js
import tree_sitter_typescript as ts
from tree_sitter import Language, Node, Parser

from app.scanner.catalog import Catalog
from app.scanner.inputs import SCRIPT
from app.scanner.ir import Call, Sink, Site, Source

JS = Language(js.language())
TS = Language(ts.language_typescript())
TSX = Language(ts.language_tsx())
METHODS = {"get", "post", "delete", "put", "patch", "request", "head", "options"}


def parse(file: str, source: str) -> Node:
    suffix = Path(file).suffix
    language = TSX if suffix == ".tsx" else TS if suffix.endswith("ts") else JS
    return Parser(language).parse(source.encode()).root_node


def text(node: Node | None) -> str:
    return (node.text or b"").decode() if node else ""


def literals(root: Node) -> list[tuple[str, int, str, int]]:
    result: list[tuple[str, int, str, int]] = []
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type in {"string", "template_string"}:
            result.append((text(node)[1:-1], node.start_point.row + 1, "", node.start_point.column))
        stack.extend(node.named_children)
    return result


@dataclass(repr=False)
class Value:
    string: str | None = None
    symbol: str = ""
    refs: set[str] = field(default_factory=set)
    sources: set[Source] = field(default_factory=set)
    fields: dict[str, Value] = field(default_factory=dict)

    def get(self, key: str) -> Value:
        return self.fields.get(key, Value())


def merge(items: list[Value]) -> Value:
    out = Value()
    for item in items:
        out.sources.update(item.sources)
        out.refs.update(item.refs)
    return out


@dataclass
class Analysis:
    exports: dict[str, Value] = field(default_factory=dict)
    calls: list[Call] = field(default_factory=list)
    sinks: list[Sink] = field(default_factory=list)


def analyze(file: str, root: Node, catalog: Catalog,
            credentials: dict[tuple[int, int], set[str]],
            imports: dict[str, Analysis]) -> Analysis:
    result = Analysis()

    def location(n: Node) -> Site:
        return Site(file=file, line=n.start_point.row + 1, column=n.start_point.column)

    def package(path: str) -> Value:
        if path.startswith("."):
            base = posixpath.normpath(posixpath.join(posixpath.dirname(file), path))
            for key in [base, *(base + ext for ext in sorted(SCRIPT)),
                        *(base + "/index" + ext for ext in sorted(SCRIPT))]:
                if key in imports:
                    return Value(fields=imports[key].exports)
            return Value()
        return Value(symbol=path)

    def invoke(n: Node, fn: Value, args: list[Value]) -> Value:
        loc = location(n)
        symbol = fn.symbol
        owner, _, method = symbol.rpartition(".")
        data = merge(args)
        first = args[0] if args else Value()
        options = args[-1] if args else Value()
        if symbol == "require" and first.string:
            return package(first.string)
        if symbol == "URL" and first.string:
            return Value(urljoin(args[1].string or "", first.string) if len(args) > 1
                         else first.string)
        if symbol in catalog.sanitizers:
            data.sources = {s for s in data.sources if s.kind != catalog.sanitizers[symbol]}
            return data
        if symbol == "axios.create":
            return Value(symbol="axios", fields=first.fields)
        sdk = catalog.clients.get(symbol)
        http = symbol in {"fetch", "globalThis.fetch", "axios", "node-fetch"} or (
            owner == "axios" and method in METHODS)
        if http or sdk:
            url = first.string or first.get("url").string
            base = fn.get("baseURL").string or options.get("baseURL").string
            if sdk and base:
                url, sdk = base, None
            elif base and url:
                url = urljoin(base, url)
            result.calls.append(Call(loc, url, data.refs, sdk))
            if sdk:
                return Value(symbol="model:" + sdk)
            try:
                parsed = urlsplit(url or "")
                host = (parsed.hostname or "").lower().rstrip(".")
            except ValueError:
                return Value()
            target = catalog.hosts.get(host)
            path = parsed.path
            if host == "gate.lg.localhost" and path.startswith("/proxy/"):
                target, _, path = path[7:].partition("/")
                if target not in catalog.hosts.values():
                    target = None
            if target and parsed.scheme == "http":
                result.sinks.append(Sink(loc, "tls", set(), target))
            if url:
                result.sinks.append(Sink(loc, "ai" if target == "groq" else "outbound",
                                         data.sources, target))
            if target:
                return Value(sources={Source("response", loc.line, loc.column, target, path)})
            return Value()
        if symbol.startswith("model:") and method == "create":
            model = symbol.partition(":")[2].split(".")[0]
            result.sinks.append(Sink(loc, "ai", data.sources, model))
            return Value(sources={Source("response", loc.line, loc.column, model)})
        if symbol.endswith((".chat.completions.create", ".responses.create")) and data.sources:
            result.sinks.append(Sink(loc, "unknown", data.sources))
        if owner in {"console", "logger", "log"} and method in {
            "log", "info", "debug", "warn", "error", "trace"
        }:
            result.sinks.append(Sink(loc, "log", data.sources))
        if owner in {"cache", "redis"} and method.lower() in {"set", "setex"}:
            stored = args[1] if len(args) > 1 else Value()
            duration = None
            if method.lower() == "setex" and len(args) >= 3:
                stored, duration = args[2], args[1]
            elif len(args) == 4 and (args[2].string or "").upper() in {"EX", "PX"}:
                duration = args[3]
            elif len(args) >= 3:
                duration = next((options.fields[k] for k in ("EX", "PX", "ttl")
                                 if k in options.fields), options)
            ttl: float | None = math.inf if not duration and owner == "redis" else None
            if duration and re.fullmatch(r"\d{1,12}", duration.string or ""):
                ttl = float(duration.string or "0")
                if "PX" in options.fields or (len(args) == 4 and args[2].string == "PX"):
                    ttl /= 1000
            result.sinks.append(Sink(loc, "cache", stored.sources, ttl=ttl))
        if method in {"writeFile", "writeFileSync", "insert", "save", "setItem"}:
            result.sinks.append(Sink(loc, "cache", data.sources, ttl=math.inf))
        data.sources.update(fn.sources)
        data.refs.update(fn.refs)
        return data

    def visit(n: Node | None, env: dict[str, Value], depth: int = 0) -> Value:
        if n is None:
            return Value()
        loc = location(n)
        if depth > 48:
            result.sinks.append(Sink(loc, "unknown", set()))
            return Value()
        kind = n.type
        children = [c for c in n.named_children if c.type != "comment"]
        part = n.child_by_field_name

        def read(child: Node | None) -> Value:
            return visit(child, env, depth + 1)

        if kind in {"string", "number", "string_fragment", "true", "false"}:
            raw = text(n)
            return Value(raw[1:-1] if kind == "string" else raw, sources={
                Source("secret", loc.line, loc.column, vendor)
                for vendor in credentials.get((loc.line, loc.column), set())})
        if kind in {"identifier", "this", "shorthand_property_identifier"}:
            key = text(n)
            if key in env:
                return env[key]
            if key.lower() in {"email", "phone", "ssn", "useremail", "fullname"}:
                return Value(sources={Source("pii", loc.line, loc.column)})
            return Value(symbol=key)
        if kind == "import_statement":
            pkg = package(text(part("source"))[1:-1])
            for clause in children:
                if clause.type != "import_clause":
                    continue
                for item in clause.named_children:
                    if item.type == "identifier":
                        default = {"groq-sdk": "groq-sdk.Groq"}.get(pkg.symbol, pkg.symbol)
                        env[text(item)] = pkg.fields.get("default", Value(symbol=default))
                    elif item.type == "namespace_import":
                        env[text(item.named_children[-1])] = pkg
                    elif item.type == "named_imports":
                        for spec in item.named_children:
                            key = text(spec.child_by_field_name("name"))
                            alias = text(spec.child_by_field_name("alias")) or key
                            env[alias] = pkg.fields.get(key, Value(symbol=pkg.symbol + "." + key))
            return Value()
        if kind == "export_statement":
            decl = part("declaration") or part("value")
            value = read(decl)
            if any(c.type == "default" for c in n.children):
                result.exports["default"] = value
            elif decl:
                for item in [decl, *decl.named_children]:
                    key = text(item.child_by_field_name("name"))
                    if key in env:
                        result.exports[key] = env[key]
            return value
        if kind in {"variable_declarator", "assignment_expression", "public_field_definition",
                    "field_definition"}:
            lhs = part("name") or part("left") or part("property")
            key = text(lhs)
            value = read(part("value") or part("right"))
            if lhs and lhs.type == "object_pattern":
                for binding in lhs.named_children:
                    field_name = text(binding.child_by_field_name("key") or binding)
                    local = text(binding.child_by_field_name("value") or binding)
                    if value.symbol == "process.env":
                        env[local] = variable(field_name, loc)
                    else:
                        env[local] = value.get(field_name)
            elif key:
                env[key] = value
                if key.startswith("exports."):
                    result.exports[key[8:]] = value
                if key == "module.exports":
                    result.exports.update(value.fields)
                    result.exports["default"] = value
                if key == "process.env.NODE_TLS_REJECT_UNAUTHORIZED" and value.string == "0":
                    result.sinks.append(Sink(loc, "tls", set()))
            return value
        if kind == "class_declaration":
            members = env.copy()
            visit(part("body"), members, depth + 1)
            value = Value(fields={k: v for k, v in members.items() if env.get(k) is not v})
            env[text(part("name"))] = value
            return value
        if kind in {"function_declaration", "function_expression", "method_definition",
                    "arrow_function"}:
            local_env = env.copy()
            params = part("parameters")
            for param in params.named_children if params else []:
                key = text(param.child_by_field_name("pattern") or param)
                local_env[key] = Value()
            if part("parameter"):
                local_env[text(part("parameter"))] = Value()
            visit(part("body"), local_env, depth + 1)
            if part("name"):
                env[text(part("name"))] = Value()
            return Value()
        if kind in {"member_expression", "subscript_expression"}:
            if text(n) in env:
                return env[text(n)]
            obj = read(part("object"))
            attr = text(part("property") or part("index")).strip("'\"")
            if obj.symbol == "process.env":
                return variable(attr, loc)
            if attr in obj.fields:
                return obj.fields[attr]
            if attr in {"href", "toString"} and obj.string:
                return obj
            value = Value(symbol=obj.symbol + "." + attr, sources=obj.sources.copy(),
                          refs=obj.refs.copy(), fields=obj.fields)
            if attr.lower() in {"email", "phone", "ssn", "fullname", "phonenumber"}:
                value.sources.add(Source("pii", loc.line, loc.column))
            return value
        if kind == "object":
            fields = {}
            for pair in children:
                key = text(pair.child_by_field_name("key") or pair).strip("'\"")
                value = read(pair.child_by_field_name("value") or pair)
                fields[key] = value
                if key == "rejectUnauthorized" and value.string != "true":
                    result.sinks.append(Sink(loc, "tls", set(), uncertain=value.string != "false"))
            obj = merge(list(fields.values()))
            obj.fields = fields
            return obj
        if kind in {"call_expression", "new_expression"}:
            fn = read(part("function") or part("constructor"))
            params = part("arguments")
            args = [read(c) for c in params.named_children if c.type != "comment"] if params else []
            if kind == "new_expression" and fn.fields and not fn.symbol:
                return fn
            return invoke(n, fn, args)
        if kind in {"await_expression", "parenthesized_expression", "as_expression",
                    "template_substitution", "non_null_expression", "satisfies_expression"}:
            return read(children[0]) if children else Value()
        if kind == "binary_expression" and text(part("operator")) == "*":
            operands = [read(c) for c in children]
            if len(operands) == 2 and all(re.fullmatch(r"\d{1,8}", v.string or "")
                                          for v in operands):
                return Value(str(math.prod(int(v.string or "0") for v in operands)))
            return merge(operands)
        if kind == "template_string" or (
                kind == "binary_expression" and text(part("operator")) == "+"):
            parts = [read(c) for c in children]
            value = merge(parts)
            if all(v.string is not None for v in parts) and sum(
                    len(v.string or "") for v in parts) < 8192:
                value.string = "".join(v.string or "" for v in parts)
            if kind == "template_string":
                for vendor in credentials.get((loc.line, loc.column), set()):
                    value.sources.add(Source("secret", loc.line, loc.column, vendor))
            return value
        return merge([read(c) for c in children])

    def variable(key: str, loc: Site) -> Value:
        value = Value(refs={key})
        if key in catalog.env or key.upper().endswith(("_KEY", "_TOKEN", "_SECRET")):
            value.sources.add(Source("secret", loc.line, loc.column, catalog.env.get(key)))
        return value

    if root.has_error:
        result.sinks.append(Sink(location(root), "unknown", set()))
    visit(root, {})
    return result
