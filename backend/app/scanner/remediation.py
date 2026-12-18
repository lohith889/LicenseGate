"""Review-only Python edits. Coordinates and digests refer to original UTF-8 bytes."""
import ast
import hashlib
import re

from pydantic import BaseModel, Field


class Edit(BaseModel):
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    replacement: str


class Patch(BaseModel):
    sha256: str
    edits: list[Edit]

    def preview(self, original: bytes) -> bytes:
        if hashlib.sha256(original).hexdigest() != self.sha256:
            raise ValueError("source changed")
        output = original
        boundary = len(original)
        for edit in reversed(self.edits):
            if not edit.start <= edit.end <= boundary:
                raise ValueError("invalid edit span")
            output = output[:edit.start] + edit.replacement.encode() + output[edit.end:]
            boundary = edit.start
        ast.parse(output.decode())
        return output


class Suggestions:
    def __init__(self, tree: ast.Module, data: bytes, digest: str):
        self.digest = digest
        self.lines = [0, *(m.end() for m in re.finditer(rb"\n", data))]
        self.calls = {(n.lineno, n.col_offset): n for n in ast.walk(tree)
                      if isinstance(n, ast.Call)}
        self.has_os = any(isinstance(stmt, ast.Import) and any(
            a.name == "os" and not a.asname for a in stmt.names) for stmt in tree.body)

    def suggest(self, line: int, column: int, vendor: str, host: str,
                cap: int | None = None) -> Patch | None:
        call = self.calls.get((line, column))
        if not call or not isinstance(call.func, ast.Attribute):
            return None
        if cap is not None:
            ttl = [k.value for k in call.keywords if k.arg in {"ex", "timeout"}]
            if not cap or len(ttl) != 1 or not isinstance(ttl[0], ast.Constant):
                return None
            node = ttl[0]
            if type(node.value) is not int or node.value <= cap or node.end_col_offset is None:
                return None
            offset = self.lines[node.lineno - 1]
            return Patch(sha256=self.digest, edits=[Edit(
                start=offset + node.col_offset, end=offset + node.end_col_offset,
                replacement=str(cap))])
        if (not self.has_os or not re.fullmatch("[a-z0-9_-]+", vendor)
                or not isinstance(call.func.value, ast.Name) or call.func.value.id != "requests"
                or call.func.attr != "get" or len(call.args) != 1
                or any(k.arg != "timeout" for k in call.keywords)):
            return None
        arg = call.args[0]
        if (not isinstance(arg, ast.Constant) or not isinstance(arg.value, str)
                or arg.lineno != arg.end_lineno or arg.end_col_offset is None):
            return None
        origin = "https://" + host
        if not re.fullmatch(re.escape(origin) + r"(/[a-zA-Z0-9_/-]*)?", arg.value):
            return None
        start = self.lines[arg.lineno - 1] + arg.col_offset
        end = self.lines[arg.lineno - 1] + arg.end_col_offset
        if end - start != len(arg.value.encode()) + 2:
            return None
        return Patch(sha256=self.digest, edits=[
            Edit(start=start + 1, end=start + 1 + len(origin),
                 replacement=f"https://gate.lg.localhost/proxy/{vendor}"),
            Edit(start=end, end=end, replacement=(
                ', headers={"X-LG-Key": os.environ["LG_VIRTUAL_KEY"]}'
                ', cert=(os.environ["LG_CLIENT_CERT"], os.environ["LG_CLIENT_KEY"])'))])
