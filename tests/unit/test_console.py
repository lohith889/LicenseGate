import secrets

from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.config import Settings


def test_console(client_with_double: TestClient, settings: Settings) -> None:
    c = client_with_double
    c.headers["x-lg-console"] = "1"
    base = "https://console.lg.localhost/api/console/"
    key = secrets.token_urlsafe()
    c.app.state.lg.settings.viewer_token = SecretStr(key)
    assert c.get(base + "overview").status_code == 401
    assert c.post("/api/console/login", json={"token": key}).status_code == 403
    assert c.post(base + "login", json={"token": key}).json() == {"role": "viewer"}
    assert c.get(base + "overview").json()["forecasts"] == []
    assert c.get(base + "audit").status_code == 403
    assert c.post(base + "logout").status_code == 200
    assert c.get(base + "overview").status_code == 401
    c.post(base + "login", json={"token": settings.admin_token.get_secret_value()})
    assert c.get(base + "audit").json()["audit_log"]["ok"]
