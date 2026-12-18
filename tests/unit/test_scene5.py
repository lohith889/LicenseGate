"""Scene 5 onboarding rehearsal. All terms, keys and requests are test-only."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.scanner import catalog
from tests.conftest import double_factory, make_helpers
from tests.doubles.vendor import EchoVendor
from tests.unit.test_extractor import ScriptedLLM, cited


def test_geocoder_onboarding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                             settings: Settings, admin: dict[str, str],
                             echo_vendor: EchoVendor) -> None:
    slug = "open-meteo-geocoding"
    entry = tmp_path / f"{slug}.yaml"
    entry.write_bytes((catalog.DIRECTORY / entry.name).read_bytes())
    monkeypatch.setattr(catalog, "DIRECTORY", tmp_path)
    host = "geocoding-api.open-meteo.com"
    url = f"https://{host}"
    quota = "Free accounts can make 100 requests per day."
    cap = "The API returns a 429 error after the quota is exceeded."
    llm = ScriptedLLM({"meter": cited("requests", quota), "daily_quota": cited(100, quota),
                       "hard_cap": cited(True, cap)})
    app = create_app(settings, llm_factory=lambda: llm, client_factory=double_factory(echo_vendor))
    with TestClient(app) as client:
        lg = make_helpers(client, admin)
        lg.vendor(slug, url)
        draft = client.post("/api/licenses/compile", headers=admin, json={
            "vendor_slug": slug, "base_url": url, "source_text": quota + " " + cap})
        assert draft.status_code == 201
        view = draft.json()
        assert view["policy"]["catalog_sha256"] == catalog.draft_digest(slug, url)
        pending = view["low_confidence_unconfirmed"]
        assert "catalog_sha256" in pending
        path = f"/api/licenses/{view['id']}/"
        reviewer = {**admin, "x-lg-actor": "reviewer"}
        assert client.post(path + "submit", headers=admin).status_code == 200
        fields = [field for field in pending if field != "catalog_sha256"]
        assert client.post(path + "confirm", headers=reviewer,
                           json={"fields": fields}).status_code == 200
        ack = {"acknowledge_warnings": [f"{i['code']}@{i['path']}" for i in view["issues"]
                                        if i["severity"] == "warning"]}
        assert client.post(path + "approve", headers=reviewer, json=ack).status_code == 422
        assert client.post(path + "confirm", headers=reviewer,
                           json={"fields": ["catalog_sha256"]}).status_code == 200
        assert client.post(path + "approve", headers=reviewer, json=ack).status_code == 200
        assert host not in catalog.reviewed_catalog(app.state.lg).hosts
        assert slug not in app.state.lg.policies
        assert client.post(path + "activate", headers=admin).status_code == 200
        assert catalog.reviewed_catalog(app.state.lg).hosts[host] == slug
        key = lg.key(service="search-service")
        response = lg.call(key, "/v1/search?name=London", vendor=slug)
        assert response.status_code == 200
        assert len(echo_vendor.requests) == 1
        entry.write_text(entry.read_text() + "env: [MAPS_KEY]\n")
        with pytest.raises(ValueError, match="digest"):
            catalog.reviewed_catalog(app.state.lg)
