"""Bounded local discovery and config references with source locations."""
import os
import re
import shlex
import tomllib
from collections.abc import Iterator
from io import StringIO
from pathlib import Path

import yaml
from dotenv.parser import parse_stream
from pathspec import GitIgnoreSpec

SKIP = {".git", ".venv", "venv", "build", "dist", "node_modules", "vendor", "__pycache__"}
SCRIPT = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}
CONFIG = {".yaml", ".yml", ".toml", ".ini", ".env", ".json", ".tf", ".cfg"}
PAIR = re.compile(r"""^\s*(?:-\s*|export\s+|ENV\s+)?["']?([\w.-]+)["']?\s*[:=]\s*(.*?)\s*$""")


def read(path: Path) -> str:
    with path.open("rb") as stream:
        data = stream.read(1_048_577)
    if len(data) > 1_048_576:
        raise ValueError("file size limit")
    return data.decode("utf-8")


def discover(root: Path) -> Iterator[tuple[str, str | None]]:
    def walk(folder: Path, rules: list[tuple[Path, GitIgnoreSpec]]
             ) -> Iterator[tuple[str, str | None]]:
        ignore = folder / ".gitignore"
        try:
            if not ignore.is_symlink() and ignore.is_file():
                rules = [*rules, (folder, GitIgnoreSpec.from_lines(read(ignore).splitlines()))]
            entries = sorted(folder.iterdir())
        except (OSError, ValueError):
            yield folder.relative_to(root).as_posix(), None
            return
        for path in entries:
            if path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0) & 0x400:
                continue
            directory = path.is_dir()
            if directory and path.name in SKIP:
                continue
            if any(spec.match_file(path.relative_to(base).as_posix() + ("/" if directory else ""))
                   for base, spec in rules):
                continue
            if directory:
                yield from walk(path, rules)
            elif path.is_file() and (path.suffix in CONFIG | SCRIPT | {".py"}
                                     or path.name.startswith((".env", "Dockerfile"))):
                name = path.relative_to(root).as_posix()
                try:
                    yield name, read(path)
                except (ValueError, OSError):
                    yield name, None

    if (root.is_symlink() or not os.path.isdir(root)
            or getattr(root.lstat(), "st_file_attributes", 0) & 0x400):
        raise ValueError("expected a local repository directory")
    yield from walk(root, [])


def structured(source: str) -> Iterator[tuple[str, str, int]]:
    """Walk YAML/JSON syntax nodes without constructing objects or expanding aliases."""
    seen: set[int] = set()

    def walk(node: yaml.Node, key: str = "", depth: int = 0
             ) -> Iterator[tuple[str, str, int]]:
        if depth > 64 or id(node) in seen:
            raise ValueError("unsupported alias or depth")
        seen.add(id(node))
        if isinstance(node, yaml.MappingNode):
            fields = [(k.value, v) for k, v in node.value if isinstance(k, yaml.ScalarNode)]
            label = next((v.value for k, v in fields if k == "name"
                          and isinstance(v, yaml.ScalarNode)), "")
            for field, child in fields:
                yield from walk(child, label if label and field == "value" else field, depth + 1)
        elif isinstance(node, yaml.SequenceNode):
            for child in node.value:
                yield from walk(child, key, depth + 1)
        elif isinstance(node, yaml.ScalarNode):
            line = node.start_mark.line + 1
            if key == "environment" and "=" in node.value:
                variable, value = node.value.split("=", 1)
                yield variable, value, line
            else:
                yield key, node.value, line

    for root in yaml.compose_all(source, Loader=yaml.SafeLoader):
        if root is not None:
            yield from walk(root)


def assignments(file: str, source: str) -> Iterator[tuple[str, str, int]]:
    path = Path(file)
    if path.suffix == ".toml":
        # Parse the whole document so arrays and multiline values stay intact.
        document = tomllib.loads(source)
        locations: dict[str, list[int]] = {}
        for number, line in enumerate(source.splitlines(), 1):
            if pair := PAIR.match(line):
                locations.setdefault(pair[1].split(".")[-1], []).append(number)
        positions = {k: iter(v) for k, v in locations.items()}

        def strings(key: str, obj: object, line: int) -> Iterator[tuple[str, str, int]]:
            if isinstance(obj, dict):
                for field, item in obj.items():
                    at = next(positions[field], line) if field in positions else line
                    yield from strings(field, item, at)
            elif isinstance(obj, list):
                for child in obj:
                    yield from strings(key, child, line)
            elif isinstance(obj, str):
                yield key, obj, line

        yield from strings("", document, 1)
        return
    if path.suffix in {".yaml", ".yml", ".json"}:
        yield from structured(source)
        return
    if path.name.startswith(".env") or path.suffix == ".env":
        for binding in parse_stream(StringIO(source)):
            if binding.error:
                raise ValueError("invalid dotenv")
            if binding.key and binding.value is not None:
                yield binding.key, binding.value, binding.original.line + (
                    binding.original.string.count("\n") -
                    binding.original.string.lstrip().count("\n"))
        return
    section = ""
    for number, line in enumerate(source.splitlines(), 1):
        if path.name.startswith("Dockerfile") and line.lstrip().startswith("ENV "):
            tokens = shlex.split(line)[1:]
            if tokens and "=" not in tokens[0]:
                yield tokens[0], " ".join(tokens[1:]), number
            else:
                for token in tokens:
                    key, _, value = token.partition("=")
                    yield key, value, number
            continue
        if path.suffix == ".tf":
            if variable := re.match(r'\s*variable\s+"(\w+)"\s*{', line):
                section = variable[1]
                line = line[variable.end():]
            elif line.strip() == "}":
                section = ""
            line = line.rstrip().removesuffix("}")
        if match := PAIR.match(line):
            key, raw = match.groups()
            parts = shlex.split(raw, comments=True)
            if parts:
                yield section if key == "default" and section else key, " ".join(parts), number
