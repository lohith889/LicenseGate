"""Bounded in-memory ZIP intake and immutable public GitHub snapshots."""
import asyncio
import re
import stat
import zlib
from io import BytesIO
from pathlib import PurePosixPath, PureWindowsPath
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

import httpx

from app.compiler.fetch import FetchError, _make_client
from app.scanner.inputs import CONFIG, SCRIPT, SKIP

MAX_ARCHIVE = 8 * 1024 * 1024
MAX_TOTAL = 24 * 1024 * 1024
MAX_FILES = 3000
REPO = re.compile(r"https://github\.com/([A-Za-z0-9_-]+)/([A-Za-z0-9_-][A-Za-z0-9._-]*)")


def archive_files(data: bytes) -> dict[str, str]:
    if len(data) > MAX_ARCHIVE:
        raise ValueError("oversized ZIP")
    files = {}
    seen = set()
    total = 0
    try:
        with ZipFile(BytesIO(data)) as archive:
            if len(archive.filelist) > MAX_FILES:
                raise ValueError("too many entries")
            for item in archive.infolist():
                raw = item.orig_filename.removesuffix("/")
                parts = raw.split("/")
                key = raw.casefold()
                kind = stat.S_IFMT(item.external_attr >> 16)
                if (len(raw) > 512 or len(parts) > 32 or key in seen
                        or re.search(r"[:\\\x00-\x1f]", raw)
                        or any(not p or p.endswith((" ", ".")) or PureWindowsPath(p).is_reserved()
                               for p in parts)
                        or kind not in (0, stat.S_IFREG, stat.S_IFDIR)
                        or item.flag_bits & 1
                        or item.compress_type not in (ZIP_STORED, ZIP_DEFLATED)):
                    raise ValueError("unsafe ZIP member")
                seen.add(key)
                total += item.file_size
                if total > MAX_TOTAL or item.file_size > 1_048_576:
                    raise ValueError("oversized ZIP member")
                if item.is_dir() or SKIP.intersection(parts[:-1]):
                    continue
                path = PurePosixPath(raw)
                if path.suffix in CONFIG | SCRIPT | {".py"} or path.name.startswith(
                        (".env", "Dockerfile")):
                    files[raw] = archive.read(item).decode("utf-8")
    except (BadZipFile, RuntimeError, EOFError, zlib.error) as exc:
        raise ValueError("invalid ZIP") from exc
    if not files:
        raise ValueError("no supported source files")
    return files


async def github_zip(url: str, revision: str, *,
                     transport: httpx.AsyncBaseTransport | None = None) -> bytes:
    repo = REPO.fullmatch(url.removesuffix(".git"))
    if not repo or not re.fullmatch("[a-f0-9]{40}", revision):
        raise ValueError("expected public GitHub URL and commit SHA")
    target = f"https://codeload.github.com/{repo[1]}/{repo[2]}/zip/{revision}"
    data = bytearray()
    try:
        async with asyncio.timeout(30), _make_client(10, transport) as client:
            async with client.stream("GET", target, headers={"Accept-Encoding": "identity"}) as r:
                encoding = r.headers.get("content-encoding", "identity")
                if r.status_code != 200 or encoding != "identity":
                    raise ValueError("snapshot unavailable")
                async for chunk in r.aiter_bytes(65536):
                    if len(data) + len(chunk) > MAX_ARCHIVE:
                        raise ValueError("oversized snapshot")
                    data.extend(chunk)
    except (FetchError, httpx.HTTPError, TimeoutError) as exc:
        raise ValueError("snapshot fetch failed") from exc
    return bytes(data)
