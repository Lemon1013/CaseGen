"""Administrator-only DSH connection and Agent chat runtime settings API tests."""

from __future__ import annotations

import httpx
from fastapi.testclient import TestClient

from app import config
from app.main import create_app
from app.services import agent_gateway


def _origin() -> dict[str, str]:
    return {"Origin": "http://testserver"}


def _setup_admin_and_member(tmp_app_data, monkeypatch) -> tuple[TestClient, TestClient]:
    monkeypatch.setattr(config, "AUTH_ENABLED", True)
    admin = TestClient(create_app())
    resp = admin.post(
        "/api/auth/setup",
        headers=_origin(),
        json={"username": "rootadmin", "display_name": "Root", "password": "CaseGen-Test1!"},
    )
    assert resp.status_code == 200, resp.text

    created = admin.post(
        "/api/users",
        headers=_origin(),
        json={
            "username": "alice",
            "display_name": "Alice",
            "password": "CaseGen-User1!",
            "role": "user",
        },
    )
    assert created.status_code == 201, created.text

    member = TestClient(create_app())
    login = member.post(
        "/api/auth/login",
        headers=_origin(),
        json={"username": "alice", "password": "CaseGen-User1!"},
    )
    assert login.status_code == 200, login.text
    return admin, member


def _snapshot_dsh_config(monkeypatch) -> None:
    """Restore runtime DSH config attributes after each test."""
    monkeypatch.setattr(config, "DSH_BASE_URL", config.DSH_BASE_URL)
    monkeypatch.setattr(config, "DSH_API_TOKEN", config.DSH_API_TOKEN)
    monkeypatch.setattr(config, "AGENT_ENABLED", config.AGENT_ENABLED)
    monkeypatch.setattr(config, "AGENT_PRESET", config.AGENT_PRESET)
    monkeypatch.setattr(config, "AGENT_FIRST_TOKEN_TIMEOUT_SEC", config.AGENT_FIRST_TOKEN_TIMEOUT_SEC)
    monkeypatch.setattr(config, "AGENT_STALL_TIMEOUT_SEC", config.AGENT_STALL_TIMEOUT_SEC)


def test_dsh_settings_requires_admin(tmp_app_data, monkeypatch):
    _snapshot_dsh_config(monkeypatch)
    admin, member = _setup_admin_and_member(tmp_app_data, monkeypatch)
    anon = TestClient(create_app())

    assert anon.get("/api/dsh-settings").status_code == 401
    assert member.get("/api/dsh-settings", headers=_origin()).status_code == 403
    assert member.put(
        "/api/dsh-settings",
        headers=_origin(),
        json={"agent_preset": "custom"},
    ).status_code == 403
    assert member.post("/api/dsh-settings/reset", headers=_origin()).status_code == 403
    assert member.post("/api/dsh-settings/test", headers=_origin(), json={}).status_code == 403

    ok = admin.get("/api/dsh-settings", headers=_origin())
    assert ok.status_code == 200, ok.text


def test_dsh_settings_update_persist_token_redaction_and_reset(tmp_app_data, monkeypatch):
    _snapshot_dsh_config(monkeypatch)
    monkeypatch.setenv("DSH_BASE_URL", "http://127.0.0.1:31800/api/v1")
    monkeypatch.setenv("DSH_API_TOKEN", "")
    monkeypatch.setenv("AGENT_ENABLED", "true")
    monkeypatch.setenv("AGENT_PRESET", "casegen-testcase")
    monkeypatch.setenv("AGENT_FIRST_TOKEN_TIMEOUT_SEC", "600")
    monkeypatch.setenv("AGENT_STALL_TIMEOUT_SEC", "300")

    client = TestClient(create_app())
    initial = client.get("/api/dsh-settings")
    assert initial.status_code == 200
    body = initial.json()
    assert body["dsh_base_url"] == "http://127.0.0.1:31800/api/v1"
    assert body["has_dsh_api_token"] is False
    assert body["has_overrides"] is False
    assert body["sources"]["dsh_base_url"] == "env"

    # Trip auth circuit beforehand to confirm updating token/URL resets it.
    agent_gateway.auth_circuit.record_failure()
    agent_gateway.auth_circuit.record_failure()
    assert agent_gateway.auth_circuit.is_open is True

    secret = "dsh-super-secret-token-123"
    updated = client.put(
        "/api/dsh-settings",
        json={
            "dsh_base_url": "http://127.0.0.1:31999/api/v1/",
            "dsh_api_token": secret,
            "agent_enabled": False,
            "agent_preset": "casegen-custom",
            "agent_first_token_timeout_sec": 420,
            "agent_stall_timeout_sec": 120,
        },
    )
    assert updated.status_code == 200, updated.text
    ubody = updated.json()
    assert ubody["dsh_base_url"] == "http://127.0.0.1:31999/api/v1"
    assert ubody["has_dsh_api_token"] is True
    assert secret not in updated.text
    assert ubody["agent_enabled"] is False
    assert ubody["agent_preset"] == "casegen-custom"
    assert ubody["agent_first_token_timeout_sec"] == 420
    assert ubody["agent_stall_timeout_sec"] == 120
    assert ubody["has_overrides"] is True
    assert ubody["sources"]["dsh_base_url"] == "database"
    assert ubody["sources"]["dsh_api_token"] == "database"

    # Runtime config updates immediately and auth circuit breaker is reset.
    assert config.DSH_BASE_URL == "http://127.0.0.1:31999/api/v1"
    assert config.DSH_API_TOKEN == secret
    assert config.AGENT_ENABLED is False
    assert config.AGENT_PRESET == "casegen-custom"
    assert config.AGENT_FIRST_TOKEN_TIMEOUT_SEC == 420
    assert config.AGENT_STALL_TIMEOUT_SEC == 120
    assert agent_gateway.auth_circuit.is_open is False

    # Simulated restart reloads database overrides onto runtime config.
    config.DSH_BASE_URL = "http://127.0.0.1:31800/api/v1"
    config.DSH_API_TOKEN = ""
    config.AGENT_ENABLED = True
    client2 = TestClient(create_app())
    assert config.DSH_BASE_URL == "http://127.0.0.1:31999/api/v1"
    assert config.DSH_API_TOKEN == secret
    assert config.AGENT_ENABLED is False

    # Explicit clear removes token while keeping other overrides.
    cleared = client2.put("/api/dsh-settings", json={"clear_dsh_api_token": True})
    assert cleared.status_code == 200
    assert cleared.json()["has_dsh_api_token"] is False
    assert config.DSH_API_TOKEN == ""

    # Reset restores env baseline and removes overrides.
    reset = client2.post("/api/dsh-settings/reset")
    assert reset.status_code == 200
    rbody = reset.json()
    assert rbody["has_overrides"] is False
    assert rbody["dsh_base_url"] == "http://127.0.0.1:31800/api/v1"
    assert rbody["agent_enabled"] is True
    assert rbody["agent_preset"] == "casegen-testcase"
    assert config.DSH_BASE_URL == "http://127.0.0.1:31800/api/v1"
    assert config.AGENT_ENABLED is True
    assert config.AGENT_FIRST_TOKEN_TIMEOUT_SEC == 600
    assert config.AGENT_STALL_TIMEOUT_SEC == 300


def test_dsh_settings_validation_rejects_invalid_values(tmp_app_data, monkeypatch):
    _snapshot_dsh_config(monkeypatch)
    client = TestClient(create_app())

    for bad_url in ["", "ftp://127.0.0.1:31800/api/v1", "http://user:pass@127.0.0.1:31800/api/v1", "not-a-url"]:
        resp = client.put("/api/dsh-settings", json={"dsh_base_url": bad_url})
        assert resp.status_code == 422, f"Expected 422 for {bad_url!r}, got {resp.status_code}"

    assert client.put("/api/dsh-settings", json={"agent_first_token_timeout_sec": 10}).status_code == 422
    assert client.put("/api/dsh-settings", json={"agent_first_token_timeout_sec": 9999}).status_code == 422
    assert client.put("/api/dsh-settings", json={"agent_stall_timeout_sec": 5}).status_code == 422
    assert client.put("/api/dsh-settings", json={"agent_preset": "bad\npreset"}).status_code == 422


def test_dsh_connection_probe_success_and_auth_failure_isolated(tmp_app_data, monkeypatch):
    _snapshot_dsh_config(monkeypatch)
    client = TestClient(create_app())
    seen: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers.get("authorization")))
        if request.headers.get("authorization") == "Bearer bad-token":
            return httpx.Response(401, json={"ok": False, "error": "unauthorized"})
        if request.url.path.endswith("/presets"):
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "data": {
                        "presets": [
                            {"id": "casegen-testcase", "name": "测试用例生产", "isDefault": False},
                            {"id": "ptc", "isDefault": True},
                        ]
                    },
                },
            )
        if request.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "data": {
                        "defaultModel": {"provider": "magpie", "model": "group/deepseek-flash"},
                        "models": [
                            {"id": "deepseek-flash", "provider": "deepseek-official", "name": "DeepSeek Flash"}
                        ],
                    },
                },
            )
        return httpx.Response(404)

    agent_gateway.auth_circuit.reset()
    agent_gateway.set_default_transport(httpx.MockTransport(handler))
    try:
        resp = client.post(
            "/api/dsh-settings/test",
            json={"dsh_base_url": "http://127.0.0.1:31900/api/v1", "dsh_api_token": "good-token"},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["ok"] is True
        assert [p["id"] for p in data["presets"]] == ["casegen-testcase", "ptc"]
        assert data["default_model"] == "magpie/group/deepseek-flash"
        assert len(data["models"]) == 1
        assert ("http://127.0.0.1:31900/api/v1/presets", "Bearer good-token") in seen

        # Probing with a bad token fails cleanly without tripping the global auth circuit breaker.
        for _ in range(3):
            bad = client.post(
                "/api/dsh-settings/test",
                json={"dsh_base_url": "http://127.0.0.1:31900/api/v1", "dsh_api_token": "bad-token"},
            )
            assert bad.status_code == 200
            bdata = bad.json()
            assert bdata["ok"] is False
            assert bdata["category"] == "unauthorized"
            assert "bad-token" not in bad.text
        assert agent_gateway.auth_circuit.is_open is False
    finally:
        agent_gateway.set_default_transport(None)
        agent_gateway.auth_circuit.reset()
