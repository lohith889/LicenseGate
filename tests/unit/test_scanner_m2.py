"""Per-file labels. A rule that fires on the wrong file counts as a false positive."""
import secrets
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.compiler.schema import Invariants
from app.scanner.catalog import Catalog, fingerprint
from app.scanner.scan import scan, scan_repository
from tests.unit.test_enforcement_proxy import policy_doc

RULES = ("cache_ttl", "ai_forwarding", "pii", "secret_logging", "tls")
SECRET = SecretStr(secrets.token_hex(32))
HOST = "https://api.geoapify.com"
CAT = Catalog(
    hosts={"api.geoapify.com": "geoapify", "api.groq.com": "groq"},
    clients={"groq.Groq": "groq"},
    env={"MAPS_KEY": "geoapify"},
    sanitizers={"privacy.remove_email": "pii", "privacy.mask": "secret"},
    invariants={
        "geoapify": Invariants.model_validate({
            "max_cache_ttl_seconds": 60,
            "endpoint_overrides": {"/live/*": {"max_cache_ttl_seconds": 0}},
        }),
        "groq": Invariants(pii_allowed=False),
    },
)
FETCH = "data = requests.get('https://api.geoapify.com/search').json()\n"
AI = "from groq import Groq\nmodel = Groq()\n"
CHAT = "model.chat.completions.create"
PRELUDE = "import os, requests, httpx, ssl, logging\n"
# Each scenario is independent. Empty labels mean no M2 violation.
CASES = [
    (FETCH + "redis.set('x', data, ex=61)", "cache_ttl"),
    (FETCH + "redis.set('x', data, ex=60)", ""),
    (FETCH + "redis.set('x', data)", "cache_ttl"),
    (FETCH + "redis.setex('x', 30, data)", ""),
    (FETCH + "redis.setex('x', 90, data)", "cache_ttl"),
    (FETCH + "redis.set('x', data, px=60000)", ""),
    (FETCH + "T = 2 * 60\ncache.set('x', data, timeout=T)", "cache_ttl"),
    (FETCH + "cache.set('x', 'public', timeout=90)", ""),
    (FETCH + "copy = data['items']\nopen('x','w').write(str(copy))", "cache_ttl"),
    (FETCH + "db.insert(data)", "cache_ttl"),
    (FETCH + "from cachetools import TTLCache\nc=TTLCache(10, 120)\nc['x']=data", "cache_ttl"),
    (FETCH + "from cachetools import TTLCache\nc=TTLCache(10, ttl=60)\nc['x']=data", ""),
    (FETCH.replace("/search", "/live/x") + "cache.set('x',data,timeout=1)", "cache_ttl"),
    (FETCH + "data = 'public'\nredis.set('x', data)", ""),
    (FETCH + AI + CHAT + "(messages=[{'content': data}])", "ai_forwarding"),
    (FETCH + AI + CHAT + "(messages=['public'])", ""),
    (FETCH + "httpx.post('https://api.groq.com/v1/chat',json=data)", "ai_forwarding"),
    (FETCH + "requests.post('https://api.geoapify.com/x',json=data)", ""),
    (FETCH + AI + "msg=f'{data}'\n" + CHAT + "(messages=[msg])", "ai_forwarding"),
    (AI + CHAT + "(messages=[user.email])", "pii"),
    (AI + "text = user['phone']\n" + CHAT + "(messages=[text])", "pii"),
    (AI + "from privacy import remove_email\n" + CHAT + "(messages=[remove_email(email)])", ""),
    (AI + "from other import remove_email\n" + CHAT + "(messages=[remove_email(email)])", "pii"),
    ("requests.post('https://api.geoapify.com',json={'contact': user.ssn})", "pii"),
    ("requests.post('https://api.geoapify.com',json={'contact': 'public'})", ""),
    ("key=os.getenv('MAPS_KEY')\nlogging.info('key %s', key)", "secret_logging"),
    ("key=os.environ['MAPS_KEY']\nlogger.warning(f'bad: {key}')", "secret_logging"),
    ("from privacy import mask\nprint(mask(os.getenv('MAPS_KEY')))", ""),
    ("def f(api_key):\n print(api_key)", "secret_logging"),
    ("print('MAPS_KEY')", ""),
    ("key=os.getenv('MAPS_KEY')\nkey='safe'\nprint(key)", ""),
    ("logging.error('unavailable')", ""),
    ("requests.get('http://api.geoapify.com/x')", "tls"),
    ("requests.get('https://api.geoapify.com',verify=False)", "tls"),
    ("requests.get('https://api.geoapify.com',verify=True)", ""),
    ("ssl._create_unverified_context()", "tls"),
    ("ctx=ssl.create_default_context()\nctx.check_hostname=False", "tls"),
    ("ctx=ssl.create_default_context()\nctx.verify_mode=ssl.CERT_NONE", "tls"),
    ("httpx.Client(verify=False)", "tls"),
    ("httpx.Client()", ""),
    (FETCH + AI + CHAT + "(messages=[data, user.email])", "ai_forwarding pii"),
    (FETCH + "if active:\n result=data\nelse:\n result=None\ndb.add(result)", "cache_ttl"),
    (FETCH.replace(HOST, "https://gate.lg.localhost/proxy/geoapify") +
     "redis.set('x', data)", "cache_ttl"),
    (FETCH.replace("search')", "search',verify=False)") + "db.insert(data)", "tls cache_ttl"),
    (FETCH + "def save(data):\n db.insert(data)", ""),
    ("from logging import warning as warn\nwarn(os.getenv('MAPS_KEY'))", "secret_logging"),
    ("if active:\n key=os.getenv('MAPS_KEY')\nelse:\n key=None\nlogger.info(key)", "secret_logging"),
    (FETCH + "def save():\n copy=data\n db.insert(copy)", "cache_ttl"),
    ("import aiohttp\naiohttp.request('GET','https://api.geoapify.com',ssl=False)", "tls"),
    (FETCH + "httpx.post('https://gate.lg.localhost/proxy/groq/v1/chat',json=data)", "ai_forwarding"),
    (AI + CHAT + "(messages=[f'phone: {user.phone_number}'])", "pii"),
    ("import logging as lg\nlg.info('safe')", ""),
]


def test_m2_metrics(tmp_path: Path) -> None:
    truth = set()
    for number, (source, labels) in enumerate(CASES):
        file = f"case_{number}.py"
        (tmp_path / file).write_text(PRELUDE + source)
        truth.update((file, label) for label in labels.split())
    results = scan(tmp_path, "metrics", CAT, SECRET)
    predicted = {(f.site.file, f.rule) for f in results
                 if f.rule in RULES and f.confidence != "unresolved"}
    print_metrics("Python", truth, predicted)
    assert predicted == truth
    assert all(f.clause for f in results if f.rule in RULES)


def print_metrics(language: str, truth: set[tuple[str, str]],
                  predicted: set[tuple[str, str]]) -> None:
    print(f"\n### {language} scanner labeled corpus\n")
    print("| Rule | TP | FP | FN | Precision | Recall |")
    print("|---|---:|---:|---:|---:|---:|")
    for rule in RULES:
        actual = {file for file, label in truth if label == rule}
        found = {file for file, label in predicted if label == rule}
        tp = len(actual & found)
        print(f"| {rule} | {tp} | {len(found - actual)} | {len(actual - found)} | "
              f"{tp / max(len(found), 1):.1%} | {tp / len(actual):.1%} |")


def test_uncertainty_and_policy_changes(tmp_path: Path) -> None:
    path = tmp_path / "app.py"
    path.write_text(PRELUDE + FETCH + "cache.set('x', data, timeout=runtime())\n"
                    "requests.get('https://api.geoapify.com',verify=setting)")
    issues = scan(tmp_path, "svc", CAT, SECRET)
    assert {i.rule for i in issues if i.confidence == "unresolved"} == {"cache_ttl", "tls"}
    path.write_text(PRELUDE + FETCH + AI + CHAT + "(messages=[data, email])")
    allowed = CAT.model_copy(deep=True)
    allowed.invariants["geoapify"].allow_ai_forwarding = True
    allowed.invariants["groq"].pii_allowed = True
    assert not any(i.rule in RULES for i in scan(tmp_path, "svc", allowed, SECRET))


def test_unknown_destination_and_external_credential(tmp_path: Path) -> None:
    (tmp_path / "config.py").write_text("import os\nKEY=os.getenv('MAPS_KEY')")
    (tmp_path / "client.py").write_text(
        PRELUDE + "from config import KEY\nlogger.info(KEY)\n"
        "requests.post('https://unlisted.example',json=[KEY, user.email])")
    results = scan(tmp_path, "svc", CAT, SECRET)
    assert {(f.rule, f.confidence) for f in results} == {
        ("secret_logging", "probable"), ("credentials", "proven"), ("pii", "unresolved")}


def test_bounded_and_dynamic_flows(tmp_path: Path) -> None:
    deep = "wrapper(" * 30 + "data" + ")" * 30
    (tmp_path / "client.py").write_text(
        PRELUDE + FETCH + f"db.add({deep})\nunknown.chat.completions.create(messages=[data])")
    findings = scan(tmp_path, "svc", CAT, SECRET)
    assert {i.site.line for i in findings if i.confidence == "unresolved"} == {3, 4}


def test_vault_literal_redacted(tmp_path: Path) -> None:
    token = secrets.token_urlsafe(32)
    cat = CAT.model_copy(deep=True)
    cat.fingerprints[fingerprint(SECRET, token)] = "geoapify"
    (tmp_path / "example.py").write_text(f"key='{token}'\nprint(key)")
    results = scan(tmp_path, "svc", cat, SECRET)
    assert any(r.rule == "secret_logging" and r.vendor == "geoapify" for r in results)
    assert all(token not in r.model_dump_json() for r in results)


def test_policy_ceiling_from_review(tmp_path: Path, lg: Any, client_with_double: TestClient) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "app.py").write_text(PRELUDE + FETCH + "redis.set('x',data,ex=20)")
    state = client_with_double.app.state.lg
    assert scan_repository(root, "web", state) == []
    lg.activate(policy_doc("geoapify", HOST, legal_invariants={"max_cache_ttl_seconds": 10}))
    issues = scan_repository(root, "web", state)
    (issue,) = [r for r in issues if r.rule == "cache_ttl"]
    assert issue.vendor == "geoapify" and issue.site.line == 3
    assert issue.definition and issue.definition.line == 2
