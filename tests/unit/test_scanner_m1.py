import hashlib
import secrets
import shutil
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.scanner.catalog import DIRECTORY, Catalog, fingerprint, reviewed_catalog
from app.scanner.scan import scan, scan_repository
from tests.unit.test_enforcement_proxy import policy_doc

SECRET = SecretStr(secrets.token_hex(32))
CAT = Catalog(hosts={"api.geoapify.com": "geoapify", "api.groq.com": "groq"},
              clients={"groq.Groq": "groq", "groq.AsyncGroq": "groq"})
BASE = "https://api.geoapify.com"


@pytest.mark.parametrize(("source", "expected"), [
    ("import groq as g\ng.Groq()", "groq"),
    ("from groq import AsyncGroq as Client\nClient()", "groq"),
    ("from groq import Groq\nGroq(base_url='https://gate.lg.localhost')", None),
    ("from other import Groq\nGroq()", None),
    ("import requests\ndef fn(requests): requests.get(BASE)", None),
    ("import requests as r\nr = custom()\nr.get(BASE)", None),
    ("def f():\n import httpx as h\n h.get(BASE)", "geoapify"),
    ("import httpx\nwith httpx.Client(base_url=BASE) as c:\n c.get('/x')", "geoapify"),
    ("import requests\ns = requests.Session()\ns.get(BASE)", "geoapify"),
    ("import httpx\nc = httpx.Client(base_url=BASE)\nc.get('https://example.org')", None),
    ("from requests import get as fetch\nfetch(url=BASE)", "geoapify"),
    ("import requests\ndef f():\n BASE='https://example.org'\n requests.get(BASE)", None),
    ("import httpx\nclass A:\n def __init__(self):\n  self.c=httpx.Client(base_url=BASE)\n"
     " def fetch(self):\n  self.c.get('/v1')", "geoapify"),
    ("import requests\n# requests.get(BASE)", None),
    ("import requests\nrequests.get('https://api.geoapify.com.evil.example')", None),
])
def test_scope(tmp_path: Path, source: str, expected: str | None) -> None:
    (tmp_path / "service.py").write_text(f"BASE = '{BASE}'\n" + source)
    results = scan(tmp_path, "svc", CAT, SECRET)
    assert [(r.rule, r.vendor) for r in results] == ([("bypass", expected)] if expected else [])


@pytest.mark.parametrize(("file", "source"), [
    ("deploy/deploy.yaml", "spec: {env: [{name: SOURCE_KEY, value: VALUE}]}"),
    ("values.yml", "worker:\n  env:\n    SOURCE_KEY: VALUE"),
    ("docker-compose.yml", "services:\n  app:\n    environment: [SOURCE_KEY=VALUE]"),
    (".github/workflows/run.yml", "jobs:\n  test:\n    env: {SOURCE_KEY: VALUE}"),
    ("config.json", '{"settings":{"SOURCE_KEY":"VALUE"}}'),
    ("app.ini", "[app]\nSOURCE_KEY: VALUE"),
    ("app.toml", '[app]\nSOURCE_KEY = "VALUE" # a comment'),
    ("Dockerfile", "ENV DEBUG=1 SOURCE_KEY=VALUE"),
    ("vars.tf", 'variable "SOURCE_KEY" { default = "VALUE" }'),
    (".env.local", "\nexport SOURCE_KEY='VALUE' # comment"),
])
@pytest.mark.parametrize(("config", "use"), [
    ("import os\nKEY = os.environ['SOURCE_KEY']", "from .settings import KEY"),
    ("from os import getenv as read\nKEY = read('SOURCE_KEY')", "from .settings import KEY"),
    ("from pydantic_settings import BaseSettings\nclass Settings(BaseSettings):\n"
     " SOURCE_KEY: str\nsettings = Settings()", "from .settings import settings\nKEY=settings.SOURCE_KEY"),
    ("import os\nclass Settings:\n KEY=os.environ.get('SOURCE_KEY')\nsettings=Settings()",
     "from .settings import settings as cfg\nKEY=cfg.KEY"),
])
def test_cross_module(tmp_path: Path, file: str, source: str, config: str, use: str) -> None:
    key = secrets.token_urlsafe(28)
    path = tmp_path / file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source.replace("VALUE", key))
    pkg = tmp_path / "app"
    pkg.mkdir()
    (pkg / "settings.py").write_text(config)
    (pkg / "urls.py").write_text(f"ENDPOINT='{BASE}'")
    (pkg / "constants.py").write_text("from .urls import ENDPOINT as BASE")
    (pkg / "service.py").write_text(
        f"import httpx\nfrom .constants import BASE\n{use}\nclass Lookup:\n"
        " def call(self):\n  token=KEY\n  httpx.get(BASE, params={'apiKey':token})")
    catalog = Catalog(hosts=CAT.hosts, fingerprints={fingerprint(SECRET, key): "geoapify"})
    (result,) = scan(tmp_path, "lookup", catalog, SECRET)
    assert result.rule == "bypass" and result.vault_match
    assert result.definition and result.definition.file == file
    assert result.definition.line == source.partition("VALUE")[0].count("\n") + 1
    assert key not in result.model_dump_json()


def test_reviewed_vault(tmp_path: Path, client_with_double: TestClient,
                        register: Any, lg: Any) -> None:
    state = client_with_double.app.state.lg
    root = tmp_path / "repo"
    shutil.copytree(Path("tests/fixtures/sample_bad_repo"), root)
    secret = secrets.token_urlsafe(30)
    config = root / "deploy/k8s.yaml"
    config.write_text(config.read_text().replace("FAKE_PLACEHOLDER", secret))
    register(client_with_double, slug="geoapify", base_url=BASE,
             auth_style="query", auth_name="apiKey", api_key=secret)
    assert not reviewed_catalog(state).hosts
    for vendor, host in (("geoapify", BASE), ("groq", "https://api.groq.com")):
        digest = hashlib.sha256((DIRECTORY / f"{vendor}.yaml").read_bytes()).hexdigest()
        lg.activate(policy_doc(vendor, host, catalog_sha256=digest))
    assert reviewed_catalog(state).clients["groq.AsyncGroq"] == "groq"
    (result,) = scan_repository(root, "checkout", state)
    assert result.rule == "bypass" and result.vault_match and result.service == "checkout"
    assert result.site.file == "service.py" and result.site.line == 7
    assert result.definition and result.definition.line == 3
    assert secret not in result.model_dump_json()


def test_digest_mismatch(client_with_double: TestClient, lg: Any) -> None:
    lg.activate(policy_doc("geoapify", BASE, catalog_sha256="0" * 64))
    with pytest.raises(ValueError, match="digest"):
        reviewed_catalog(client_with_double.app.state.lg)


def test_same_line_different_field(tmp_path: Path) -> None:
    token = secrets.token_urlsafe(32)
    (tmp_path / "config.json").write_text('{"USED":"FAKE","OTHER":"' + token + '"}')
    (tmp_path / "app.py").write_text(
        f"import requests, os\nrequests.get('{BASE}', params={{'key':os.getenv('USED')}})")
    catalog = Catalog(hosts=CAT.hosts, fingerprints={fingerprint(SECRET, token): "geoapify"})
    bypass, leak = scan(tmp_path, "svc", catalog, SECRET)
    assert not bypass.vault_match and leak.rule == "credentials" and leak.vault_match


def test_ambiguous_config_is_unresolved(tmp_path: Path) -> None:
    for env in ("dev", "prod"):
        (tmp_path / f".env.{env}").write_text("MAPS_KEY=FAKE")
    (tmp_path / "app.py").write_text(
        f"from django.conf import settings\nimport requests\nrequests.get('{BASE}', "
        "params={'key':settings.MAPS_KEY})")
    bypass, issue = scan(tmp_path, "svc", CAT, SECRET)
    assert bypass.definition is None and issue.rule == "unresolved"


def test_sdk_probable_and_proven_credentials(tmp_path: Path) -> None:
    secret = secrets.token_urlsafe(32)
    catalog = Catalog(hosts=CAT.hosts, clients=CAT.clients, prefixes={"FAKE_": "groq"},
                      fingerprints={fingerprint(SECRET, secret): "groq"})
    (tmp_path / "sdk.py").write_text(
        "import groq\ngroq.Groq(api_key='FAKE_PLACEHOLDER_ONLY')\n"
        f"token = '{secret}'")
    bypass, probable, verified = scan(tmp_path, "svc", catalog, SECRET)
    assert bypass.vendor == "groq" and probable.confidence == "probable"
    assert verified.vault_match and verified.site.line == 3
    assert secret not in verified.model_dump_json()
