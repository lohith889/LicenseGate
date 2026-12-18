import random
import secrets
import stat
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import httpx
import pytest
from pydantic import SecretStr

from app.scanner.cli import main
from app.scanner.intake import archive_files, github_zip
from app.scanner.report import build_report
from app.scanner.scan import scan
from tests.unit.test_scanner_m2 import CAT

SECRET = SecretStr(secrets.token_hex(32))
SHA = "a" * 40


def zipped(name: str | ZipInfo, contents: str = "raise RuntimeError()") -> bytes:
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr(name, contents)
    return buffer.getvalue()


@pytest.mark.parametrize("name", ["../bad.py", "/bad.py", "c:/bad.py", "foo\\bad.py",
                                  "con.py", "x/./y.py", "x//y.py", "x.py:stream"])
def test_bad_names(name: str) -> None:
    # The Windows ZIP writer normalizes backslashes. Preserve the hostile wire name.
    data = zipped(name.replace("\\", "/"))
    if "\\" in name:
        data = data.replace(name.replace("\\", "/").encode(), name.encode())
    with pytest.raises(ValueError):
        archive_files(data)


def test_archive_limits() -> None:
    link = ZipInfo("link.py")
    link.external_attr = stat.S_IFLNK << 16
    for raw in (zipped(link), zipped("big.py", "x" * 1_048_577), b"invalid"):
        with pytest.raises(ValueError):
            archive_files(raw)


@pytest.mark.parametrize("url", ["http://github.com/a/b", "https://127.0.0.1/a/b",
                                 "https://github.com@localhost/a/b", "https://github.com/a/..",
                                 "https://github.com/a/b?redirect=1", "https://[::1]/a/b"])
async def test_bad_origin(url: str) -> None:
    with pytest.raises(ValueError):
        await github_zip(url, SHA)


async def test_snapshot() -> None:
    def response(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == f"https://codeload.github.com/a/b/zip/{SHA}"
        return httpx.Response(200, content=zipped("src/main.py"))

    url = "https://github.com/a/b.git"
    data = await github_zip(url, SHA, transport=httpx.MockTransport(response))
    assert list(archive_files(data)) == ["src/main.py"]
    redirect = httpx.MockTransport(lambda _: httpx.Response(302, headers={"location": "https://localhost"}))
    with pytest.raises(ValueError):
        await github_zip(url, SHA, transport=redirect)


def test_patch_and_rescan(tmp_path: Path) -> None:
    source = ("import os, requests\r\n# café\r\n"
              "data=requests.get('https://api.geoapify.com/search',timeout=5).json()\r\n"
              "redis.set('clé',data,ex=600)\r\n")
    archive = tmp_path / "test.zip"
    archive.write_bytes(zipped("app.py", source))
    assert main(["scan", str(archive), "--zip", "--service", "svc",
                 "--host", "geoapify=api.geoapify.com", "--fail-on-new-high"]) == 1
    inputs = archive_files(archive.read_bytes())
    packet = build_report(scan(inputs, "svc", CAT, SECRET)).handoff()
    assert packet["review_required"] and len(packet["patches"]) == 2
    assert "café" not in str(packet)
    for rule in ("bypass", "cache_ttl"):
        (finding,) = [f for f in scan(inputs, "svc", CAT, SECRET) if f.rule == rule]
        patch = finding.patch
        assert patch
        before = inputs["app.py"].encode()
        with pytest.raises(ValueError):
            patch.preview(before + b" ")
        inputs["app.py"] = patch.preview(before).decode()
        assert not any(f.rule == rule for f in scan(inputs, "svc", CAT, SECRET))
    assert "LG_VIRTUAL_KEY" in inputs["app.py"] and "ex=60)" in inputs["app.py"]
    assert not (tmp_path / "app.py").exists()


def test_manual_only_and_fuzz() -> None:
    content = "import os, requests\nrequests.get('https://api.geoapify.com', headers=custom)"
    assert scan({"a.py": content}, "svc", CAT, SECRET)[0].patch is None
    rng = random.Random(29)
    for _ in range(50):
        source = "".join(rng.choices("a[]{}():;/+'#", k=50))
        scan({f"file.{ext}": source for ext in ("py", "ts", "yaml")}, "svc", CAT, SECRET)
