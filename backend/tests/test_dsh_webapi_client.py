"""Unit & integration tests for DshWebApiClient, DshHub space model config & runtime inspect (REQ-DSH-WEBAPI-001 ~ 004)."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app import config
from app.db import get_engine
from app.main import create_app
from app.models.agent_config import AgentConfig
from app.models.dshhub import DshHubSpace
from app.services import dsh_webapi_client
from app.services.dsh_webapi_client import DshWebApiClient, DshWebApiError


@pytest.fixture
def webapi_client(tmp_app_data, monkeypatch):
    monkeypatch.setattr(config, "AUTH_ENABLED", False)
    app = create_app()
    with TestClient(app) as client:
        yield client
    dsh_webapi_client.set_default_transport(None)


def test_dsh_webapi_client_all_endpoints_and_envelope_unwrap():
    seen: list[tuple[str, str, dict | None]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8")) if req.content else None
        seen.append((req.method, req.url.path, body))
        assert req.headers.get("authorization") == "Bearer dshk_unit_test"
        if req.url.path == "/api/v1/system/status":
            return httpx.Response(200, json={"ok": True, "data": {"version": "0.6.2", "ready": True}})
        if req.url.path == "/api/v1/models":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "data": {
                        "defaultModel": "deepseek/deepseek-chat",
                        "models": [
                            {"provider": "deepseek", "id": "deepseek-chat", "name": "DeepSeek Chat"},
                            {"provider": "custom", "id": "qwen3-32b", "name": "Qwen3 32B"},
                        ],
                    },
                },
            )
        if req.url.path == "/api/v1/models/default" and req.method == "GET":
            return httpx.Response(200, json={"ok": True, "data": {"provider": "deepseek", "model": "deepseek-chat"}})
        if req.url.path == "/api/v1/models/default" and req.method == "PUT":
            return httpx.Response(200, json={"ok": True, "data": body})
        if req.url.path == "/api/v1/providers":
            return httpx.Response(200, json={"ok": True, "data": [{"id": "deepseek", "name": "DeepSeek"}]})
        if req.url.path == "/api/v1/presets":
            return httpx.Response(200, json={"ok": True, "data": [{"id": "casegen", "name": "CaseGen"}]})
        if req.url.path == "/api/v1/skills":
            return httpx.Response(200, json={"ok": True, "data": [{"name": "api-testing-expert"}]})
        if req.url.path == "/api/v1/settings":
            return httpx.Response(200, json={"ok": True, "data": {"namespaces": ["llm"]}})
        if req.url.path == "/api/v1/settings/llm" and req.method == "PATCH":
            return httpx.Response(200, json={"ok": True, "data": body})
        return httpx.Response(404)

    cli = DshWebApiClient(
        base_url="https://demo.dshhub.test/api/v1",
        api_token="dshk_unit_test",
        transport=httpx.MockTransport(handler),
    )
    assert cli.get_system_status()["version"] == "0.6.2"
    models = cli.list_models()
    assert models["defaultModel"] == "deepseek/deepseek-chat"
    assert len(models["models"]) == 2
    assert cli.get_default_model()["model"] == "deepseek-chat"

    # set_default_model splits provider/model automatically when provider omitted
    res_put = cli.set_default_model(model="custom/qwen3-32b")
    assert res_put == {"provider": "custom", "model": "qwen3-32b"}

    assert cli.list_providers()[0]["id"] == "deepseek"
    assert cli.list_presets()[0]["id"] == "casegen"
    assert cli.list_skills()[0]["name"] == "api-testing-expert"
    assert cli.list_settings()["namespaces"] == ["llm"]
    assert cli.patch_settings("llm", {"temperature": 0.2}) == {"temperature": 0.2}


def test_dsh_webapi_client_retries_502_wakeup(monkeypatch):
    monkeypatch.setattr(dsh_webapi_client, "_WAKEUP_INITIAL_BACKOFF_SEC", 0.0)
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] <= 2:
            return httpx.Response(502, text="waking up")
        return httpx.Response(200, json={"ok": True, "data": {"version": "0.6.2"}})

    cli = DshWebApiClient(
        base_url="https://sleepy.dshhub.test/api/v1",
        api_token="dshk_wake",
        transport=httpx.MockTransport(handler),
    )
    assert cli.get_system_status()["version"] == "0.6.2"
    assert calls["n"] == 3


def test_dshhub_space_models_get_put_and_agent_config_inspect_runtime(webapi_client):
    with Session(get_engine()) as session:
        sp = DshHubSpace(
            remote_space_id="rem-webapi-1",
            name="需求分析容器",
            slug="req-agent",
            status="ready",
            base_url="https://req-agent.dshhub.test",
            api_prefix="/api/v1",
            data_token="dshk_live_token_123",
            data_token_prefix="dshk_live_to",
        )
        session.add(sp)
        session.commit()
        session.refresh(sp)
        space_id = int(sp.id or 0)

        ac = AgentConfig(
            name="需求分析 Agent",
            module_key="requirement_analysis",
            base_url="https://req-agent.dshhub.test/api/v1",
            api_token="dshk_live_token_123",
            dshhub_space_id=space_id,
        )
        session.add(ac)
        session.commit()
        session.refresh(ac)
        ac_id = int(ac.id or 0)

    put_bodies: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.headers.get("authorization") == "Bearer dshk_live_token_123"
        if req.url.path == "/api/v1/system/status":
            return httpx.Response(200, json={"ok": True, "data": {"version": "0.6.2"}})
        if req.url.path == "/api/v1/models":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "data": {
                        "defaultModel": "deepseek/deepseek-chat",
                        "models": [
                            {"provider": "deepseek", "id": "deepseek-chat", "name": "DeepSeek Chat"},
                            {"provider": "custom", "id": "qwen3-32b", "name": "Qwen3 32B"},
                        ],
                    },
                },
            )
        if req.url.path == "/api/v1/providers":
            return httpx.Response(200, json={"ok": True, "data": [{"id": "deepseek", "name": "DeepSeek"}]})
        if req.url.path == "/api/v1/presets":
            return httpx.Response(200, json={"ok": True, "data": [{"id": "casegen-req", "name": "需求分析预设"}]})
        if req.url.path == "/api/v1/models/default" and req.method == "PUT":
            body = json.loads(req.content.decode("utf-8"))
            put_bodies.append(body)
            return httpx.Response(200, json={"ok": True, "data": body})
        return httpx.Response(404)

    dsh_webapi_client.set_default_transport(httpx.MockTransport(handler))

    # 1. GET /api/dshhub/spaces/{id}/models
    r_get = webapi_client.get(f"/api/dshhub/spaces/{space_id}/models")
    assert r_get.status_code == 200, r_get.text
    data = r_get.json()
    assert data["default_model"] == "deepseek/deepseek-chat"
    assert len(data["models"]) == 2
    assert data["providers"][0]["id"] == "deepseek"
    assert data["presets"][0]["id"] == "casegen-req"

    # 2. PUT /api/dshhub/spaces/{id}/models/default -> syncs bound AgentConfig
    r_put = webapi_client.put(
        f"/api/dshhub/spaces/{space_id}/models/default",
        json={"provider": "custom", "model": "qwen3-32b", "sync_bound_configs": True},
    )
    assert r_put.status_code == 200, r_put.text
    assert r_put.json()["default_model"] == "custom/qwen3-32b"
    assert r_put.json()["updated_bindings"] == 1
    assert put_bodies == [{"provider": "custom", "model": "qwen3-32b"}]

    with Session(get_engine()) as session:
        ac_after = session.get(AgentConfig, ac_id)
        assert ac_after is not None and ac_after.default_model == "custom/qwen3-32b"

    # 3. POST /api/agent-configs/inspect-runtime
    r_insp = webapi_client.post(
        "/api/agent-configs/inspect-runtime",
        json={"config_id": ac_id},
    )
    assert r_insp.status_code == 200, r_insp.text
    insp = r_insp.json()
    assert insp["default_model"] == "deepseek/deepseek-chat"
    assert len(insp["models"]) == 2
    assert insp["presets"][0]["id"] == "casegen-req"
