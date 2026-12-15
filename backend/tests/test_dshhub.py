"""Unit & integration tests for DshHub dynamic Agent spaces, binding, keys and 502 wake-up retry (REQ-DSHHUB-001 ~ 005)."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import config
from app.db import get_engine, init_db
from app.main import create_app
from app.models.agent_config import AgentConfig
from app.models.dshhub import DshHubSpace
from app.models.entities import ModelConfig
from app.services import agent_gateway, dshhub_client


@pytest.fixture
def dh_client(tmp_app_data, monkeypatch):
    monkeypatch.setattr(config, "AUTH_ENABLED", False)
    app = create_app()
    with TestClient(app) as client:
        yield client
    dshhub_client.set_default_transport(None)
    agent_gateway.set_default_transport(None)


def test_migration_0012_idempotent(tmp_app_data):
    init_db()
    init_db()
    with Session(get_engine()) as session:
        assert list(session.exec(select(DshHubSpace)).all()) == []


def test_dshhub_settings_crud_masking_and_connection_test(dh_client):
    r_upd = dh_client.put(
        "/api/dshhub/settings",
        json={
            "console_url": "https://console.dshhub.test/",
            "management_token": "dshm_abcdefghijklmnopqrstuvwxyz123456789012345",
            "default_image": "ghcr.io/org/dsh-instance:latest",
        },
    )
    assert r_upd.status_code == 200, r_upd.text
    body = r_upd.json()
    assert body["console_url"] == "https://console.dshhub.test"
    assert body["has_management_token"] is True
    assert body["management_token_prefix"] == "dshm_abcdefg"
    assert "dshm_abcdefghijklmnopqrstuvwxyz123456789012345" not in r_upd.text

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/api/service/v1/spaces"
        assert req.headers.get("authorization") == "Bearer dshm_abcdefghijklmnopqrstuvwxyz123456789012345"
        return httpx.Response(200, json={"spaces": [{"id": "sp-1", "slug": "demo", "status": "ready"}]})

    dshhub_client.set_default_transport(httpx.MockTransport(handler))
    r_test = dh_client.post("/api/dshhub/settings/test")
    assert r_test.status_code == 200
    assert r_test.json()["ok"] is True
    assert "1 个服务空间" in r_test.json()["message"]


def test_dshhub_create_model_modes_poll_bind_keys_and_delete_unbind(dh_client):
    # Configure DshHub console
    dh_client.put(
        "/api/dshhub/settings",
        json={
            "console_url": "https://console.dshhub.test",
            "management_token": "dshm_master_token_1234567890",
        },
    )
    proj = dh_client.post("/api/projects", json={"name": "撮合系统", "slug": "matching"}).json()
    pid = proj["id"]

    # Seed a CaseGen ModelConfig to test model_mode='model_config'
    with Session(get_engine()) as session:
        mc = ModelConfig(
            name="内网 Qwen3",
            base_url="http://10.0.0.8:8000/v1",
            api_key="sk-intranet-secret-key-999",
            model_name="qwen3-32b",
            protocol="chat_completions",
        )
        session.add(mc)
        session.commit()
        session.refresh(mc)
        mc_id = mc.id

    captured_create_payloads: list[dict] = []
    remote_status = {"status": "provisioning", "deleted": False}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST" and req.url.path == "/api/service/v1/spaces":
            payload = json.loads(req.content.decode("utf-8"))
            captured_create_payloads.append(payload)
            return httpx.Response(
                202,
                json={
                    "space": {
                        "id": "rem-uuid-100",
                        "slug": payload.get("slug") or "req-bot",
                        "status": "pending",
                        "base_url": "https://req-bot.dshhub.test",
                        "api_prefix": "/api/v1",
                        "status_url": "/api/service/v1/spaces/rem-uuid-100",
                    },
                    "token": "dshk_initial_secret_token_abc123",
                    "token_prefix": "dshk_initial",
                    "poll_after_ms": 2000,
                },
            )
        if req.method == "GET" and req.url.path == "/api/service/v1/spaces/rem-uuid-100":
            return httpx.Response(
                200,
                json={
                    "space": {
                        "id": "rem-uuid-100",
                        "slug": "req-bot",
                        "name": "需求分析实例",
                        "status": remote_status["status"],
                        "base_url": "https://req-bot.dshhub.test",
                        "api_prefix": "/api/v1",
                        "poll_after_ms": 0 if remote_status["status"] == "ready" else 2000,
                        "ready": remote_status["status"] == "ready",
                    },
                    "instance": {"status": "running", "image": "ghcr.io/org/dsh:1.0"},
                },
            )
        if req.method == "POST" and req.url.path == "/api/service/v1/spaces/rem-uuid-100/keys":
            return httpx.Response(
                201,
                json={
                    "token": "dshk_rotated_secret_token_xyz999",
                    "token_prefix": "dshk_rotated",
                },
            )
        if req.method == "GET" and req.url.path == "/api/service/v1/spaces/rem-uuid-100/keys":
            return httpx.Response(
                200,
                json={"keys": [{"id": "k-1", "label": "casegen", "prefix": "dshk_rotated"}]},
            )
        if req.method == "DELETE" and req.url.path == "/api/service/v1/spaces/rem-uuid-100/keys/k-1":
            return httpx.Response(204)
        if req.method == "DELETE" and req.url.path == "/api/service/v1/spaces/rem-uuid-100":
            remote_status["deleted"] = True
            return httpx.Response(204)
        return httpx.Response(404)

    dshhub_client.set_default_transport(httpx.MockTransport(handler))

    # 1. Create space importing CaseGen ModelConfig + auto-bind to project requirement_analysis
    r_create = dh_client.post(
        "/api/dshhub/spaces",
        json={
            "name": "需求分析实例",
            "slug": "req-bot",
            "model_mode": "model_config",
            "model_config_id": mc_id,
            "bind_project_id": pid,
            "bind_module_key": "requirement_analysis",
        },
    )
    assert r_create.status_code == 202, r_create.text
    sp = r_create.json()
    assert sp["has_data_token"] is True
    assert "dshk_initial_secret_token_abc123" not in r_create.text
    assert sp["endpoint_url"] == "https://req-bot.dshhub.test/api/v1"
    assert len(sp["bindings"]) == 1
    assert sp["bindings"][0]["module_key"] == "requirement_analysis"

    # Verify CaseGen ModelConfig was mapped properly in outgoing DshHub request
    sent_model = captured_create_payloads[0]["model"]
    assert sent_model["provider"] == "custom"
    assert sent_model["protocol"] == "openai"
    assert sent_model["model"] == "qwen3-32b"
    assert sent_model["api_key"] == "sk-intranet-secret-key-999"

    # Verify AgentConfig row has endpoint_url, dshk_ token, and exposes dshhub_space_slug
    ac_rows = dh_client.get(f"/api/agent-configs?scope=project&project_id={pid}").json()
    assert len(ac_rows) == 1
    assert ac_rows[0]["base_url"] == "https://req-bot.dshhub.test/api/v1"
    assert ac_rows[0]["has_api_token"] is True
    assert ac_rows[0]["dshhub_space_slug"] == "req-bot"

    # 2. Poll refresh -> transitions to ready
    remote_status["status"] = "ready"
    r_ref = dh_client.get(f"/api/dshhub/spaces/{sp['id']}/refresh")
    assert r_ref.status_code == 200
    assert r_ref.json()["status"] == "ready"
    assert r_ref.json()["instance_status"] == "running"

    # 3. Rotate data key with set_as_default=True -> propagates to bound AgentConfig
    r_key = dh_client.post(
        f"/api/dshhub/spaces/{sp['id']}/keys",
        json={"label": "rotated", "set_as_default": True},
    )
    assert r_key.status_code == 201
    assert r_key.json()["token"] == "dshk_rotated_secret_token_xyz999"
    assert r_key.json()["updated_bindings"] == 1
    with Session(get_engine()) as session:
        ac_db = session.get(AgentConfig, ac_rows[0]["id"])
        assert ac_db is not None and ac_db.api_token == "dshk_rotated_secret_token_xyz999"

    # List & revoke key
    assert len(dh_client.get(f"/api/dshhub/spaces/{sp['id']}/keys").json()) == 1
    assert dh_client.delete(f"/api/dshhub/spaces/{sp['id']}/keys/k-1").status_code == 204

    # 4. Delete space -> deletes remote container AND unbinds AgentConfig
    r_del = dh_client.delete(f"/api/dshhub/spaces/{sp['id']}")
    assert r_del.status_code == 204
    assert remote_status["deleted"] is True

    with Session(get_engine()) as session:
        ac_after = session.get(AgentConfig, ac_rows[0]["id"])
        assert ac_after is not None
        assert ac_after.dshhub_space_id is None
        assert ac_after.base_url == ""
        assert ac_after.api_token == ""


def test_agent_gateway_retries_502_503_wakeup_and_succeeds(monkeypatch):
    monkeypatch.setattr(agent_gateway, "_WAKEUP_INITIAL_BACKOFF_SEC", 0.0)
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] <= 2:
            return httpx.Response(502, text="Bad Gateway (waking up)")
        return httpx.Response(
            200,
            json={"ok": True, "data": {"defaultModel": "m1", "models": [{"provider": "p", "id": "m1"}]}},
        )

    ok, msg = agent_gateway.test_connection(
        base_url="https://sleepy.dshhub.test/api/v1",
        api_token="dshk_test",
        transport=httpx.MockTransport(handler),
    )
    assert ok is True
    assert calls["n"] == 3
    assert "1 个可用模型" in msg


def test_prepare_loopback_request_rewrites_lvh_me_with_sni_and_host():
    from app.services.llm_http import prepare_loopback_request

    eff_url, eff_headers, ext, verify = prepare_loopback_request(
        "https://console.lvh.me/api/service/v1/spaces",
        {"Authorization": "Bearer dshm_123"},
        using_custom_transport=False,
    )
    assert eff_url == "https://127.0.0.1/api/service/v1/spaces"
    assert eff_headers["Host"] == "console.lvh.me"
    assert ext == {"sni_hostname": "console.lvh.me"}
    assert verify is False

    # Public domains remain untouched with full TLS verification
    pub_url, pub_headers, pub_ext, pub_verify = prepare_loopback_request(
        "https://console.example.com/api/service/v1/spaces",
        {"Authorization": "Bearer dshm_123"},
        using_custom_transport=False,
    )
    assert pub_url == "https://console.example.com/api/service/v1/spaces"
    assert "Host" not in pub_headers
    assert pub_ext == {}
    assert pub_verify is True
