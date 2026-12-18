import io
import secrets
from pathlib import Path
from time import perf_counter

import pytest
from pydantic import SecretStr

from app.scanner.catalog import Catalog, fingerprint
from app.scanner.cli import main
from app.scanner.incremental import paths
from app.scanner.scan import scan

SECRET = SecretStr(secrets.token_hex(32))
CAT = Catalog(hosts={"api.geoapify.com": "geoapify"})
URL = "https://api.geoapify.com"


@pytest.mark.parametrize("ext", ["py", "js", "ts"])
def test_importers(tmp_path: Path, ext: str) -> None:
    py = ext == "py"
    source = f"BASE='{URL}'" if py else f"export const BASE='{URL}'"
    middle = "from config import BASE" if py else (
        "import {BASE} from './config'; export const endpoint=BASE")
    caller = "import requests\nfrom middle import BASE\nrequests.get(BASE)" if py else (
        "import {endpoint} from './middle'; fetch(endpoint)")
    for stem, content in (("config", source), ("middle", middle), ("caller", caller),
                          ("other", "import requests\nrequests.get(url)" if py else "fetch(url)")):
        (tmp_path / f"{stem}.{ext}").write_text(content)
    expected = [r for r in scan(tmp_path, "svc", CAT, SECRET) if r.site.file == f"caller.{ext}"]
    assert len(expected) == 1 and expected[0].rule == "bypass"
    for stem in ("caller", "config", "middle"):
        assert scan(tmp_path, "svc", CAT, SECRET, {f"{stem}.{ext}"}) == expected
    (tmp_path / f"config.{ext}").unlink()
    (missing,) = scan(tmp_path, "svc", CAT, SECRET, {f"config.{ext}"})
    assert missing.rule == "unresolved" and missing.site.file == f"caller.{ext}"


def test_config_fallback(tmp_path: Path) -> None:
    value = secrets.token_urlsafe(32)
    (tmp_path / ".env").write_text(f"KEY={value}")
    cat = Catalog(hosts=CAT.hosts, fingerprints={fingerprint(SECRET, value): "geoapify"})
    full = scan(tmp_path, "svc", cat, SECRET)
    assert full[0].vault_match
    assert scan(tmp_path, "svc", cat, SECRET, {"deleted.py"}) == full
    assert scan(tmp_path, "svc", cat, SECRET, {".env"}) == full
    assert scan(tmp_path, "svc", cat, SECRET, set()) == []


def test_paths() -> None:
    assert paths(b"a b.py\0x\n.js\0") == {"a b.py", "x\n.js"}
    for bad in (b"../x\0", b"x", b"/absolute\0", b"C:/x\0"):
        with pytest.raises(ValueError):
            paths(bad)


def test_timing(tmp_path: Path) -> None:
    for i in range(100):
        (tmp_path / f"service{i}.py").write_text(f"import requests\nrequests.get('{URL}')")
    start = perf_counter()
    results = scan(tmp_path, "svc", CAT, SECRET, {"service1.py"})
    print(f"One changed file in 100 Python files: {perf_counter() - start:.3f} s")
    assert len(results) == 1 and results[0].site.file == "service1.py"


def test_diff_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "client.js").write_text(f"fetch('{URL}')")
    args = ["scan", str(tmp_path), "--service", "web", "--host", "geoapify=api.geoapify.com",
            "--diff-stdin", "--fail-on-new-high"]
    for data, code in ((b"client.js\0", 1), (b"other.js\0", 0), (b"../bad\0", 2)):
        monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(data)))
        assert main(args) == code
