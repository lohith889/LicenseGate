"""Local synthetic scanner timings. Run with python -m scripts.benchmark_scan."""
import secrets
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from pydantic import SecretStr

from app.scanner.catalog import Catalog
from app.scanner.scan import scan


def benchmark() -> None:
    catalog = Catalog(hosts={"api.geoapify.com": "geoapify"})
    secret = SecretStr(secrets.token_hex(32))
    with TemporaryDirectory() as folder:
        root = Path(folder)
        source = "import requests\n" + "".join(
            f"value_{i} = {i}\n" for i in range(998))
        for i in range(100):
            (root / f"client{i}.py").write_text(
                source + "requests.get('https://api.geoapify.com')\n", encoding="utf-8")
        for mode, changed, expected in (("full", None, 100), ("incremental", {"client1.py"}, 1)):
            start = perf_counter()
            results = scan(root, "benchmark", catalog, secret, changed)
            elapsed = perf_counter() - start
            if len(results) != expected or any(r.rule != "bypass" for r in results):
                raise RuntimeError("unexpected benchmark findings")
            print(f"{mode}: {elapsed:.3f} seconds, {len(results)} bypasses")


if __name__ == "__main__":
    benchmark()
