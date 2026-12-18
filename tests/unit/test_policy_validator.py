"""Table-driven tests for the schema and validator: every code in PLAN.md 4.2 has a case."""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.compiler.schema import LicensePolicy
from app.compiler.validator import Issue, has_errors, parse_policy, validate_policy

PLAN = Path(__file__).resolve().parents[2] / "PLAN.md"


def _base() -> dict[str, Any]:
    return {
        "vendor": "geo", "base_url": "https://api.geo.example.com",
        "billing": {"meter": "requests", "monthly_quota": 1000, "hard_cap": True,
                    "price_per_1k_tokens": {"large": 0.02, "small": 0.002}},
        "legal_invariants": {"allowed_environments": ["prod", "dev"], "max_cache_ttl_seconds": 60},
        "enforcement_rules": [],
        "ops": {"criticality": "standard"},
        "on_limit": {"mode": "degrade"},
    }


def _policy(mutate: Any = None, **top: Any) -> LicensePolicy:
    data = _base()
    if mutate:
        mutate(data)
    data.update(top)
    policy, issues = parse_policy(data)
    assert policy is not None, issues
    return policy


def _codes(issues: list[Issue]) -> list[str]:
    return [i.code for i in issues]


def _failover_target(**inv: Any) -> LicensePolicy:
    data = _base()
    data["vendor"] = "backup"
    data["legal_invariants"].update(inv)
    parsed, _ = parse_policy(data)
    assert parsed is not None
    return parsed


def test_clean_policy_has_no_issues() -> None:
    assert validate_policy(_policy()) == []


CASES: list[tuple[str, Any, str]] = [
    ("LG-E101", lambda d: (d["legal_invariants"].update(max_cache_ttl_seconds=0),
                           d["enforcement_rules"].append(
                               {"when": "quota_pct >= 80", "action": "enable_cache",
                                "params": {"ttl_seconds": 30}})), "caching forbidden"),
    ("LG-E101", lambda d: d["enforcement_rules"].append(
        {"when": "quota_pct >= 80", "action": "enable_cache",
         "params": {"ttl_seconds": 600}}), "ttl above maximum"),
    ("LG-E101", lambda d: d["legal_invariants"].update(
        endpoint_overrides={"/live": {"max_cache_ttl_seconds": 999}}), "override looser"),
    ("LG-E103", lambda d: (d["billing"].update(hard_cap=False),
                           d["enforcement_rules"].append(
                               {"when": "quota_pct >= 100", "action": "block"})),
     "block without hard cap"),
    ("LG-E104", lambda d: d["enforcement_rules"].append(
        {"when": "spend_usd >= 10", "action": "downgrade_model",
         "params": {"from": "large", "to": "mystery"}}), "model not in contract"),
    ("LG-E105", lambda d: d.update(base_url="http://api.geo.example.com"), "http url"),
    ("LG-E105", lambda d: d.update(base_url="ftp://api.geo.example.com"), "ftp url"),
    ("LG-E106", lambda d: d["legal_invariants"].update(transport={"min_tls": "1.0"}), "tls 1.0"),
    ("LG-E106", lambda d: d["legal_invariants"].update(transport={"require_https": False}),
     "https off"),
    ("LG-E106", lambda d: d["ops"].update(on_cert_error="fail_open"), "cert error weakened"),
    ("LG-E107", lambda d: (d["billing"].update(hard_cap=False),
                           d["on_limit"].update(mode="block")), "on_limit block, no cap"),
    ("LG-E110", lambda d: d["enforcement_rules"].append(
        {"when": "quota_pct >= 80", "action": "enable_cache", "params": {}}), "cache no ttl"),
    ("LG-E110", lambda d: d["enforcement_rules"].append(
        {"when": "quota_pct >= 80", "action": "throttle", "params": {"rate_per_second": 0}}),
     "throttle zero"),
    ("LG-E110", lambda d: d["enforcement_rules"].append(
        {"when": "quota_pct >= 80", "action": "shed", "params": {}}), "shed nothing"),
    ("LG-E110", lambda d: d["enforcement_rules"].append(
        {"when": "quota_pct >= 95", "action": "shed",
         "params": {"services": "partner-widget"}}), "shed service must be a list"),
    ("LG-E110", lambda d: d["enforcement_rules"].append(
        {"when": "quota_pct >= 80", "action": "failover", "params": {}}), "failover no target"),
    ("LG-E111", lambda d: d["enforcement_rules"].append(
        {"when": "burst_rate_pct >= 70", "action": "alert"}), "burst trigger without burst limit"),
    ("LG-E111", lambda d: d["enforcement_rules"].append(
        {"when": "spend_pct_of_budget >= 70", "action": "alert"}), "budget trigger without budget"),
    ("LG-E112", lambda d: d["legal_invariants"].update(allowed_environments=[]), "no envs"),
    ("LG-E113", lambda d: d["on_limit"].update(mode="allow_overage"), "overage without cap"),
]


@pytest.mark.parametrize("code,mutate,label", CASES, ids=[c[2] for c in CASES])
def test_validator_codes(code: str, mutate: Any, label: str) -> None:
    issues = validate_policy(_policy(mutate))
    assert code in _codes(issues), issues
    assert has_errors([i for i in issues if i.code == code])


def test_e102_failover_target_rules() -> None:
    def with_failover(d: dict[str, Any]) -> None:
        d["enforcement_rules"].append({"when": "quota_pct >= 95", "action": "failover",
                                       "params": {"target_vendor": "backup"}})

    policy = _policy(with_failover)
    assert "LG-E102" in _codes(validate_policy(policy, {}))                      # unknown target
    assert "LG-E102" in _codes(validate_policy(policy, {"backup": _failover_target(
        max_cache_ttl_seconds=3600)}))                                           # longer caching
    assert "LG-E102" in _codes(validate_policy(policy, {"backup": _failover_target(
        allow_ai_forwarding=True)}))
    assert "LG-E102" in _codes(validate_policy(policy, {"backup": _failover_target(
        pii_allowed=True)}))
    assert validate_policy(policy, {"backup": _failover_target()}) == []         # equal terms ok
    insecure = _failover_target()
    insecure.base_url = "http://backup.example.com"
    assert "LG-E105" in _codes(validate_policy(policy, {"backup": insecure}))


def test_w201_redundant_rule_is_a_warning() -> None:
    def twice(d: dict[str, Any]) -> None:
        for pct in (80, 90):
            d["enforcement_rules"].append({"when": f"quota_pct >= {pct}", "action": "alert",
                                           "params": {"channels": ["x"]}})

    issues = validate_policy(_policy(twice))
    w = [i for i in issues if i.code == "LG-W201"]
    assert len(w) == 1 and w[0].severity == "warning" and not has_errors(issues)


def test_w203_block_on_critical_vendor_warns() -> None:
    issues = validate_policy(_policy(lambda d: (d["ops"].update(criticality="critical"),
                                                d["on_limit"].update(mode="block"))))
    assert "LG-W203" in _codes(issues) and not has_errors(issues)


def test_block_without_cap_allowed_when_acknowledged() -> None:
    def ack(d: dict[str, Any]) -> None:
        d["billing"]["hard_cap"] = False
        d["on_limit"].update(mode="block", acknowledge_block_without_cap=True)

    assert "LG-E107" not in _codes(validate_policy(_policy(ack)))


def test_block_in_fallback_chain_is_checked_too() -> None:
    def chain(d: dict[str, Any]) -> None:
        d["billing"]["hard_cap"] = False
        d["on_limit"].update(mode="degrade", then=[{"mode": "block"}])

    assert "LG-E107" in _codes(validate_policy(_policy(chain)))


def test_schema_errors_are_e100_and_do_not_echo_input() -> None:
    data = _base()
    data["billing"]["meter"] = "carrier-pigeons-SECRET123"
    data["enforcement_rules"] = [{"when": "nonsense", "action": "alert"}]
    data["unexpected"] = "x"
    policy, issues = parse_policy(data)
    assert policy is None and set(_codes(issues)) == {"LG-E100"}
    assert "SECRET123" not in " ".join(i.message for i in issues)


@pytest.mark.parametrize("when", ["quota_pct >= 80", "spend_usd > 1.5", "forecast_days_to_limit <= 2"])
def test_when_expression_accepts(when: str) -> None:
    assert _policy(lambda d: d["enforcement_rules"].append({"when": when, "action": "alert"}))


@pytest.mark.parametrize("when", ["quota_pct", "quota_pct >=", "bogus >= 3", "quota_pct >= x",
                                  "quota_pct >= 80; drop"])
def test_when_expression_rejects(when: str) -> None:
    data = _base()
    data["enforcement_rules"] = [{"when": when, "action": "alert"}]
    assert parse_policy(data)[0] is None


def test_validator_is_deterministic() -> None:
    p = _policy(lambda d: d["enforcement_rules"].append(
        {"when": "quota_pct >= 80", "action": "block"}))
    assert validate_policy(p) == validate_policy(copy.deepcopy(p))


# ---- the example policies printed in PLAN.md must parse and validate (spec = code) ----

def _plan_examples() -> list[dict[str, Any]]:
    text = PLAN.read_text(encoding="utf-8")
    blocks = re.findall(r"```yaml\n(.*?)```", text, re.S)
    docs = []
    for b in blocks:
        b = b.replace('"<hash>"', '"' + "ab" * 32 + '"')
        docs.append(yaml.safe_load(b))
    return docs


def test_plan_has_four_examples() -> None:
    assert len(_plan_examples()) == 4


@pytest.mark.parametrize("idx", range(4))
def test_plan_examples_validate(idx: int) -> None:
    doc = _plan_examples()[idx]
    doc.setdefault("base_url", "https://api.example.com")
    policy, issues = parse_policy(doc)
    assert policy is not None, issues
    others = {"open_geo_backup": _failover_target()}
    problems = [i for i in validate_policy(policy, others) if i.severity == "error"]
    assert problems == [], problems
