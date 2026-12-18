"""Labeled JS and TS ports. Parse inputs only, including deliberately throwing fixtures."""
import secrets
from pathlib import Path

import pytest
from pydantic import SecretStr

from app.scanner.catalog import Catalog, fingerprint
from app.scanner.scan import scan
from tests.unit.test_scanner_m2 import CAT, RULES, print_metrics

SECRET = SecretStr(secrets.token_hex(32))
BASE = "https://api.geoapify.com"
CATALOG = CAT.model_copy(deep=True)
CATALOG.clients["groq-sdk.Groq"] = "groq"
URLS = [
    ("'https://api.geoapify.com/a'", "bypass"),
    ("'https://' + HOST", "bypass"),
    ("`https://${HOST}/a`", "bypass"),
    ("new URL('/x', BASE).href", "bypass"),
    ("BASE", "bypass"),
    ("'https://API.GEOAPIFY.COM:443/'", "bypass"),
    ("'https://api.geoapify.com.example.org/'", ""),
    ("'https://api.geoapify.com@example.org/'", ""),
    ("'https://gate.lg.localhost/proxy/geoapify/x'", ""),
    ("dynamic()", "unresolved"),
]
SCOPES = [
    ("import Groq from 'groq-sdk'; new Groq()", "bypass"),
    ("import {Groq as G} from 'groq-sdk'; new G()", "bypass"),
    ("import Groq from 'groq-sdk'; new Groq({baseURL:'https://gate.lg.localhost'})", ""),
    ("import Groq from 'other'; new Groq()", ""),
    ("function f(fetch){fetch(BASE)}", ""),
    ("const fetch=custom();fetch(BASE)", ""),
    ("async function f(){await fetch(BASE)}", "bypass"),
    ("const c=ax.create({baseURL:BASE});c.get('/x')", "bypass"),
    ("const c=require('axios');c.get(BASE)", "bypass"),
    ("const c=ax.create({baseURL:BASE});c.get('https://example.org')", ""),
    ("import web from 'node-fetch'; web(BASE)", "bypass"),
    ("function f(){const BASE='https://example.org'; fetch(BASE)}", ""),
    ("class A { call(){return ax.get(BASE)} }", "bypass"),
    ("// fetch(BASE)", ""),
    ("fetch('https://api.geoapify.com.evil.example')", ""),
]


@pytest.mark.parametrize("ext", ["js", "ts"])
def test_calls(tmp_path: Path, ext: str) -> None:
    label = ": string" if ext == "ts" else ""
    prelude = (f"import ax from 'axios';const HOST{label}='api.geoapify.com';"
               f"const BASE{label}='https://' + HOST;\n")
    cases = list(SCOPES)
    for method in ("get", "post", "put", "delete", "patch"):
        for expr, expected in URLS:
            for request in (f"fetch({expr},{{method:'{method}'}})", f"ax.{method}({expr})",
                            f"ax({{method:'{method}',url:{expr}}})"):
                cases.append((request, expected))
    truth = {}
    for i, (source, rule) in enumerate(cases):
        path = tmp_path / f"input{i}.{ext}"
        path.write_text(prelude + source)
        if rule:
            truth[path.name] = rule
    results = scan(tmp_path, "checkout", CATALOG, SECRET)
    assert len(results) == len(truth)
    assert {f.site.file: f.rule for f in results} == truth


CONFIGS = [
    ("deploy/k8s.yaml", "env:\n  - name: SOURCE_KEY\n    value: VALUE"),
    ("values.yml", "worker:\n  env:\n    SOURCE_KEY: VALUE"),
    ("docker-compose.yml", "services:\n  app:\n    environment: [SOURCE_KEY=VALUE]"),
    (".github/workflows/run.yml", "jobs:\n  test:\n    env: {SOURCE_KEY: VALUE}"),
    ("config.json", '{"settings":{"SOURCE_KEY":"VALUE"}}'),
    ("app.ini", "[app]\nSOURCE_KEY: VALUE"),
    ("app.toml", '[app]\nSOURCE_KEY = "VALUE" # a comment'),
    ("Dockerfile", "ENV DEBUG=1 SOURCE_KEY=VALUE"),
    ("vars.tf", 'variable "SOURCE_KEY" { default = "VALUE" }'),
    (".env.local", "\nexport SOURCE_KEY='VALUE' # comment"),
]
SETTINGS = [
    ("export const KEY=process.env.SOURCE_KEY", "KEY"),
    ("export const KEY=process.env['SOURCE_KEY']", "KEY"),
    ("export const settings={MAPS_KEY:process.env.SOURCE_KEY}", "settings.MAPS_KEY"),
    ("class Settings{MAPS_KEY=process.env.SOURCE_KEY} export const settings=new Settings()",
     "settings.MAPS_KEY"),
]


@pytest.mark.parametrize("ext", ["js", "ts"])
@pytest.mark.parametrize(("path", "template"), CONFIGS)
@pytest.mark.parametrize(("definition", "ref"), SETTINGS)
def test_settings(tmp_path: Path, ext: str, path: str, template: str,
                  definition: str, ref: str) -> None:
    value = secrets.token_urlsafe(32)
    catalog = Catalog(hosts=CAT.hosts, fingerprints={fingerprint(SECRET, value): "geoapify"})
    config = tmp_path / path
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(template.replace("VALUE", value))
    (tmp_path / f"settings.{ext}").write_text(definition)
    (tmp_path / f"urls.{ext}").write_text(f"export const BASE='{BASE}'")
    (tmp_path / f"service.{ext}").write_text(
        "import {BASE} from './urls';import {" + ref.split(".")[0] + "} from './settings';\n"
        "class Search{call(){const token=" + ref + ";\nreturn fetch(BASE,{headers:{key:token}})}}")
    (result,) = scan(tmp_path, "checkout", catalog, SECRET)
    assert result.rule == "bypass" and result.vault_match
    assert result.site.line == 3 and result.definition and result.definition.file == path
    assert result.definition.line == template.partition("VALUE")[0].count("\n") + 1
    assert value not in result.model_dump_json()


@pytest.mark.parametrize("ext", ["js", "ts"])
@pytest.mark.parametrize(("path", "template"), CONFIGS[:1] + CONFIGS[2:3] + CONFIGS[4:])
def test_link_and_standalone(tmp_path: Path, ext: str, path: str, template: str) -> None:
    value = secrets.token_urlsafe(24)
    catalog = Catalog(hosts=CAT.hosts, fingerprints={fingerprint(SECRET, value): "geoapify"})
    config = tmp_path / path
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(template.replace("VALUE", value))
    (standalone,) = scan(tmp_path, "svc", catalog, SECRET)
    assert standalone.rule == "credentials" and standalone.vault_match
    (tmp_path / f"service.{ext}").write_text(
        "const {SOURCE_KEY:key}=process.env;\nfetch('https://api.geoapify.com',{key})")
    (linked,) = scan(tmp_path, "svc", catalog, SECRET)
    assert linked.vault_match and linked.definition and linked.definition.file == path


@pytest.mark.parametrize("ext", ["js", "ts"])
def test_fixture(tmp_path: Path, ext: str) -> None:
    value = secrets.token_urlsafe(24)
    root = tmp_path / "deploy"
    root.mkdir()
    (root / "k8s.yaml").write_text(CONFIGS[0][1].replace("VALUE", value))
    (tmp_path / f"config.{ext}").write_text(SETTINGS[-1][0])
    (tmp_path / f"clean.{ext}").write_text(
        "throw Error('never execute');fetch('https://gate.lg.localhost/proxy/geoapify/x')")
    (tmp_path / f"service.{ext}").write_text(
        "import {settings} from './config';\nclass Checkout{ locate(){\n"
        "return fetch('https://api.geoapify.com',{headers:{key:settings.MAPS_KEY}})}}")
    catalog = Catalog(hosts=CAT.hosts, fingerprints={fingerprint(SECRET, value): "geoapify"})
    (finding,) = scan(tmp_path, "checkout", catalog, SECRET)
    assert finding.vault_match and finding.site.line == 3
    assert finding.definition and finding.definition.line == 3
    assert finding.definition.file == "deploy/k8s.yaml" and finding.service == "checkout"


FETCH = "let data=await (await fetch('https://api.geoapify.com/search')).json();"
AI = "import Groq from 'groq-sdk';const model=new Groq();"
CHAT = "model.chat.completions.create"
FLOWS = [
    (FETCH + "redis.set('x',data,'EX',61)", "cache_ttl"),
    (FETCH + "redis.set('x',data,{EX:60})", ""),
    (FETCH + "redis.set('x',data)", "cache_ttl"),
    (FETCH + "redis.setEx('x',30,data)", ""),
    (FETCH + "redis.setex('x',90,data)", "cache_ttl"),
    (FETCH + "redis.set('x',data,{PX:60000})", ""),
    (FETCH + "const T=2*60;cache.set('x',data,T)", "cache_ttl"),
    (FETCH + "cache.set('x','public',90)", ""),
    (FETCH + "const copy=data.items;fs.writeFile('x',JSON.stringify(copy))", "cache_ttl"),
    (FETCH + "db.insert(data)", "cache_ttl"),
    (FETCH + "cache.set('x',data,{ttl:120})", "cache_ttl"),
    (FETCH + "cache.set('x',data,{ttl:60})", ""),
    (FETCH.replace("/search", "/live/x") + "cache.set('x',data,1)", "cache_ttl"),
    (FETCH + "data='public';redis.set('x',data)", ""),
    (FETCH + AI + CHAT + "({messages:[{content:data}]})", "ai_forwarding"),
    (FETCH + AI + CHAT + "({messages:['public']})", ""),
    (FETCH + "fetch('https://api.groq.com/v1/chat',{body:data})", "ai_forwarding"),
    (FETCH + "fetch('https://api.geoapify.com/x',{body:data})", ""),
    (FETCH + AI + "const msg=''+data;" + CHAT + "({messages:[msg]})", "ai_forwarding"),
    (AI + CHAT + "({messages:[user.email]})", "pii"),
    (AI + "const str=user['phone'];" + CHAT + "({messages:[str]})", "pii"),
    (AI + "import {remove_email} from 'privacy';" + CHAT + "({messages:[remove_email(email)]})", ""),
    (AI + "import {remove_email} from 'other';" + CHAT + "({messages:[remove_email(email)]})", "pii"),
    ("fetch('https://api.geoapify.com',{body:user.ssn})", "pii"),
    ("fetch('https://api.geoapify.com',{body:'public'})", ""),
    ("const key=process.env.MAPS_KEY;console.log(key)", "secret_logging"),
    ("const key=process.env['MAPS_KEY'];logger.warn('bad: '+key)", "secret_logging"),
    ("import {mask} from 'privacy';console.log(mask(process.env.MAPS_KEY))", ""),
    ("console.debug(process.env.API_KEY)", "secret_logging"),
    ("console.log('MAPS_KEY')", ""),
    ("let key=process.env.MAPS_KEY;key='safe';console.log(key)", ""),
    ("console.error('unavailable')", ""),
    ("fetch('http://api.geoapify.com/x')", "tls"),
    ("fetch('https://api.geoapify.com',{rejectUnauthorized:false})", "tls"),
    ("fetch('https://api.geoapify.com',{rejectUnauthorized:true})", ""),
    ("new https.Agent({rejectUnauthorized:false})", "tls"),
    ("process.env.NODE_TLS_REJECT_UNAUTHORIZED='0'", "tls"),
    ("tls.connect({rejectUnauthorized:false})", "tls"),
    ("import ax from 'axios';ax.create({httpsAgent:new Agent({rejectUnauthorized:false})})", "tls"),
    ("import ax from 'axios';ax.create({})", ""),
    (FETCH + AI + CHAT + "({messages:[data,user.email]})", "ai_forwarding pii"),
    (FETCH + "const result=active?data:null;db.insert(result)", "cache_ttl"),
    (FETCH.replace(BASE, "https://gate.lg.localhost/proxy/geoapify") + "redis.set('x',data)", "cache_ttl"),
    (FETCH.replace("search')", "search',{rejectUnauthorized:false})") + "db.insert(data)", "tls cache_ttl"),
    (FETCH + "function save(data){db.insert(data)}", ""),
    ("console.warn(process.env.MAPS_KEY)", "secret_logging"),
    ("let key=active?process.env.MAPS_KEY:null;logger.info(key)", "secret_logging"),
    (FETCH + "function save(){const copy=data;db.insert(copy)}", "cache_ttl"),
    ("import ax from 'axios';ax.get('https://api.geoapify.com',{rejectUnauthorized:false})", "tls"),
    (FETCH + "fetch('https://gate.lg.localhost/proxy/groq/v1/chat',{body:data})", "ai_forwarding"),
    (AI + CHAT + "({messages:[user.phoneNumber]})", "pii"),
    ("console.info('safe')", ""),
]


@pytest.mark.parametrize("ext", ["js", "ts"])
def test_flows(tmp_path: Path, ext: str) -> None:
    expected = set()
    for number, (source, rules) in enumerate(FLOWS):
        file = f"case{number}.{ext}"
        (tmp_path / file).write_text(source)
        expected.update((file, rule) for rule in rules.split())
    results = scan(tmp_path, "svc", CATALOG, SECRET)
    actual = {(f.site.file, f.rule) for f in results if f.rule in RULES
              and f.confidence != "unresolved"}
    print_metrics({"js": "JavaScript", "ts": "TypeScript"}[ext], expected, actual)
    assert actual == expected
    assert not any(f.confidence == "unresolved" for f in results)


@pytest.mark.parametrize("ext", ["jsx", "tsx", "cjs", "mjs", "mts", "cts"])
def test_other_extensions(tmp_path: Path, ext: str) -> None:
    source = "fetch('https://api.geoapify.com')"
    if ext.endswith("x"):
        source = "const view=<span>{" + source + "}</span>"
    (tmp_path / f"view.{ext}").write_text(source)
    (result,) = scan(tmp_path, "svc", CATALOG, SECRET)
    assert result.rule == "bypass"


@pytest.mark.parametrize("ext", ["js", "ts"])
def test_unresolved_and_redacted(tmp_path: Path, ext: str) -> None:
    token = secrets.token_urlsafe(32)
    catalog = CATALOG.model_copy(deep=True)
    catalog.fingerprints[fingerprint(SECRET, token)] = "geoapify"
    (tmp_path / f"broken.{ext}").write_text("const x = (")
    (tmp_path / f"secret.{ext}").write_text(f"const key='{token}';console.log(key)")
    (tmp_path / f"dynamic.{ext}").write_text(FETCH + "cache.set('x',data,runtime())")
    results = scan(tmp_path, "svc", catalog, SECRET)
    assert any(f.rule == "credentials" and f.vault_match for f in results)
    assert any(f.rule == "secret_logging" for f in results)
    assert {f.rule for f in results if f.confidence == "unresolved"} == {"unresolved", "cache_ttl"}
    assert all(token not in f.model_dump_json() for f in results)
