import secrets
from pathlib import Path

import pytest
from pydantic import SecretStr

from app.scanner.scan import Catalog, fingerprint, scan

HOST = "api.geoapify.com"
CATALOG = Catalog(hosts={HOST: "geoapify"})
SECRET = SecretStr(secrets.token_hex(32))


@pytest.mark.parametrize("client", ["requests", "httpx", "aiohttp"])
@pytest.mark.parametrize("method", ["get", "post", "put", "delete", "patch"])
@pytest.mark.parametrize(("expr", "expected"), [
    ("'https://api.geoapify.com/a'", "bypass"),
    ("'https://' + HOST", "bypass"),
    ("f'https://{HOST}/a'", "bypass"),
    ("urljoin(BASE, '/x')", "bypass"),
    ("BASE", "bypass"),
    ("'https://API.GEOAPIFY.COM:443/'", "bypass"),
    ("'https://api.geoapify.com.example.org/'", None),
    ("'https://api.geoapify.com@example.org/'", None),
    ("'https://gate.lg.localhost/proxy/geoapify/x'", None),
    ("dynamic()", "unresolved"),
])
def test_calls(tmp_path: Path, client: str, method: str, expr: str, expected: str | None) -> None:
    call = (f"web.request('{method.upper()}', {expr})" if client == "aiohttp"
            else f"web.{method}({expr})")
    source = (f"import {client} as web\nfrom urllib.parse import urljoin\n"
              f"HOST = '{HOST}'\nBASE = 'https://' + HOST\n{call}\n")
    (tmp_path / "client.py").write_text(source)
    results = scan(tmp_path, "checkout", CATALOG, SECRET)
    assert [r.rule for r in results] == ([expected] if expected else [])


@pytest.mark.parametrize(("path", "template"), [
    ("deploy/k8s.yaml", "env:\n  - name: SOURCE_KEY\n    value: VALUE"),
    ("settings.toml", 'SOURCE_KEY = "VALUE"'),
    ("settings.ini", "[settings]\nSOURCE_KEY=VALUE"),
    ("Dockerfile", "ENV SOURCE_KEY=VALUE"),
    ("docker-compose.yaml", "environment:\n  - SOURCE_KEY=VALUE"),
    ("settings.json", '{\n  "SOURCE_KEY": "VALUE"\n}'),
    ("main.tf", 'locals {\n  SOURCE_KEY = "VALUE"\n}'),
    (".env.prod", "export SOURCE_KEY=VALUE"),
])
def test_link(tmp_path: Path, path: str, template: str) -> None:
    value = secrets.token_urlsafe(24)
    catalog = Catalog(hosts=CATALOG.hosts, fingerprints={fingerprint(SECRET, value): "geoapify"})
    config = tmp_path / path
    config.parent.mkdir(exist_ok=True)
    config.write_text(template.replace("VALUE", value))
    (tmp_path / "config.py").write_text(
        "import os\nclass Settings:\n    MAPS_KEY = os.getenv('SOURCE_KEY')\nsettings = Settings()")
    (tmp_path / "service.py").write_text(
        "from config import settings\nimport requests\nclass Checkout:\n"
        "    def locate(self):\n"
        "        requests.get('https://api.geoapify.com', params={'apiKey': settings.MAPS_KEY})")
    (result,) = scan(tmp_path, "checkout", catalog, SECRET)
    assert result.service == "checkout" and result.rule == "bypass" and result.vault_match
    assert result.site.file == "service.py" and result.site.line == 5
    assert result.definition and result.definition.file == path
    assert result.definition.line == template.split("VALUE")[0].count("\n") + 1
    assert value not in result.model_dump_json()
    (tmp_path / "service.py").unlink()
    (credential,) = scan(tmp_path, "checkout", catalog, SECRET)
    assert credential.rule == "credentials" and value not in credential.model_dump_json()


def test_discovery(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text("ignored.py\n")
    (tmp_path / "ignored.py").write_text("invalid syntax")
    (tmp_path / "broken.py").write_text("invalid syntax")
    (tmp_path / "safe.py").write_text("raise RuntimeError('must never run')")
    (result,) = scan(tmp_path, "checkout", CATALOG, SECRET)
    assert result.site.file == "broken.py" and result.rule == "unresolved"
