"""Tests for multi-project, multi-module Agent Config management & runtime inheritance (REQ-AGT-CFG-001 ~ 005)."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import config
from app.db import get_engine, init_db
from app.models.agent_config import AgentConfig
from app.models.entities import PromptTemplate
from app.main import create_app
from app.services import agent_gateway
from app.services.agent_config import build_agent_instruction_prefix, resolve_agent_config


@pytest.fixture
def ac_client(tmp_app_data, monkeypatch):
    monkeypatch.setattr(config, "AUTH_ENABLED", False)
    monkeypatch.setattr(config, "DSH_BASE_URL", "http://env-dsh.local:31800/api/v1")
    monkeypatch.setattr(config, "DSH_API_TOKEN", "")
    monkeypatch.setattr(config, "AGENT_PRESET", "env-preset")
    app = create_app()
    with TestClient(app) as client:
        yield client


def test_migration_0011_idempotent(tmp_app_data):
    init_db()
    init_db()
    with Session(get_engine()) as session:
        assert list(session.exec(select(AgentConfig)).all()) == []


def test_agent_config_meta_and_crud_uniqueness_and_token_masking(ac_client):
    r_meta = ac_client.get("/api/agent-configs/meta")
    assert r_meta.status_code == 200
    meta = r_meta.json()
    keys = [m["key"] for m in meta["modules"]]
    assert keys == ["global", "requirement_analysis", "case_generation"]
    assert meta["env_defaults"]["dsh_base_url"] == "http://env-dsh.local:31800/api/v1"

    # Create system global default
    r_create = ac_client.post(
        "/api/agent-configs",
        json={
            "name": "系统默认全局 Agent",
            "module_key": "global",
            "base_url": "http://sys-dsh.local/api/v1",
            "api_token": "secret-dsh-token-999",
            "agent_preset": "sys-preset",
            "default_model": "magpie/deepseek-v3",
            "skills": ["api-testing-expert"],
            "system_prompt": "系统全局指令",
        },
    )
    assert r_create.status_code == 201, r_create.text
    created = r_create.json()
    assert created["has_api_token"] is True
    assert "secret-dsh-token-999" not in r_create.text
    assert created["skills"] == ["api-testing-expert"]

    # Duplicate (project_id=None, module_key='global') -> 409
    r_dup = ac_client.post(
        "/api/agent-configs",
        json={"name": "重复全局", "module_key": "global"},
    )
    assert r_dup.status_code == 409

    # Update keeping api_token blank preserves token; clear_api_token clears it
    r_upd1 = ac_client.put(
        f"/api/agent-configs/{created['id']}",
        json={"name": "系统全局（更新）", "api_token": ""},
    )
    assert r_upd1.status_code == 200
    assert r_upd1.json()["has_api_token"] is True

    r_upd2 = ac_client.put(
        f"/api/agent-configs/{created['id']}",
        json={"clear_api_token": True},
    )
    assert r_upd2.status_code == 200
    assert r_upd2.json()["has_api_token"] is False

    # Delete
    assert ac_client.delete(f"/api/agent-configs/{created['id']}").status_code == 204
    assert ac_client.get("/api/agent-configs").json() == []


def test_four_level_inheritance_and_disabled_fallback(ac_client):
    proj = ac_client.post("/api/projects", json={"name": "量化交易", "slug": "quant"}).json()
    pid = proj["id"]

    # Layer 1: system global
    ac_client.post(
        "/api/agent-configs",
        json={
            "name": "Sys Global",
            "module_key": "global",
            "base_url": "http://sys-global.local/api/v1",
            "agent_preset": "preset-sys-global",
            "default_model": "model-sys-global",
            "skills": ["skill-a"],
            "system_prompt": "sys-global-prompt",
        },
    )
    # Layer 2: system module (requirement_analysis)
    ac_client.post(
        "/api/agent-configs",
        json={
            "name": "Sys ReqAnalysis",
            "module_key": "requirement_analysis",
            "agent_preset": "preset-sys-req",
            "skills": ["skill-req"],
        },
    )
    # Layer 3: project default global
    ac_client.post(
        "/api/agent-configs",
        json={
            "name": "Proj Global",
            "project_id": pid,
            "module_key": "global",
            "base_url": "http://proj-global.local/api/v1",
            "default_model": "model-proj-global",
        },
    )
    # Layer 4: project module (requirement_analysis)
    r_p_req = ac_client.post(
        "/api/agent-configs",
        json={
            "name": "Proj ReqAnalysis",
            "project_id": pid,
            "module_key": "requirement_analysis",
            "system_prompt": "proj-req-prompt",
            "skills": ["skill-proj-req"],
        },
    )
    p_req_id = r_p_req.json()["id"]

    # Resolve project + requirement_analysis -> merges all 4 layers in precedence order
    eff_req = ac_client.get(
        f"/api/agent-configs/effective?project_id={pid}&module_key=requirement_analysis"
    ).json()
    assert eff_req["base_url"] == "http://proj-global.local/api/v1"
    assert eff_req["agent_preset"] == "preset-sys-req"
    assert eff_req["default_model"] == "model-proj-global"
    assert eff_req["skills"] == ["skill-proj-req"]
    assert eff_req["system_prompt"] == "proj-req-prompt"
    assert [x["scope"] for x in eff_req["resolved_from"]] == [
        "system_global",
        "system_module",
        "project_global",
        "project_module",
    ]

    # Resolve project + case_generation (no module override) -> inherits project_global + system_global
    eff_case = ac_client.get(
        f"/api/agent-configs/effective?project_id={pid}&module_key=case_generation"
    ).json()
    assert eff_case["base_url"] == "http://proj-global.local/api/v1"
    assert eff_case["default_model"] == "model-proj-global"
    assert eff_case["skills"] == ["skill-a"]
    assert eff_case["system_prompt"] == "sys-global-prompt"

    # Disabling Layer 4 falls back to Layer 2 skills & Layer 1 system_prompt
    ac_client.put(f"/api/agent-configs/{p_req_id}", json={"is_enabled": False})
    eff_req_after = ac_client.get(
        f"/api/agent-configs/effective?project_id={pid}&module_key=requirement_analysis"
    ).json()
    assert eff_req_after["skills"] == ["skill-req"]
    assert eff_req_after["system_prompt"] == "sys-global-prompt"


def test_agent_config_test_connection_uses_override_url_and_token(ac_client):
    r = ac_client.post(
        "/api/agent-configs",
        json={
            "name": "Custom DSH",
            "module_key": "case_generation",
            "base_url": "http://custom-dsh.internal:39999/api/v1",
            "api_token": "tok-xyz-123",
        },
    )
    cid = r.json()["id"]

    seen: dict[str, str] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["auth"] = req.headers.get("authorization", "")
        return httpx.Response(
            200,
            json={
                "ok": True,
                "data": {
                    "defaultModel": "magpie/deepseek-v3",
                    "models": [{"provider": "magpie", "id": "deepseek-v3"}],
                },
            },
        )

    agent_gateway.set_default_transport(httpx.MockTransport(handler))
    try:
        res = ac_client.post(f"/api/agent-configs/{cid}/test")
        assert res.status_code == 200
        body = res.json()
        assert body["ok"] is True
        assert "1 个可用模型" in body["message"]
        assert seen["url"] == "http://custom-dsh.internal:39999/api/v1/models"
        assert seen["auth"] == "Bearer tok-xyz-123"
    finally:
        agent_gateway.set_default_transport(None)


def test_build_agent_instruction_prefix_with_prompt_template_and_skills(ac_client):
    with Session(get_engine()) as session:
        tpl = PromptTemplate(
            name="需求分析模板",
            type="generate",
            content="请严格输出结构化需求缺口与验收标准。",
            is_active=False,
        )
        session.add(tpl)
        session.commit()
        session.refresh(tpl)
        tpl_id = tpl.id

    ac_client.post(
        "/api/agent-configs",
        json={
            "name": "需求分析 Agent",
            "module_key": "requirement_analysis",
            "skills": ["api-testing-expert"],
            "prompt_template_id": tpl_id,
            "system_prompt": "重点检查交易风控边界条件。",
        },
    )

    with Session(get_engine()) as session:
        eff = resolve_agent_config(session, project_id=None, module_key="requirement_analysis")
        prefix = build_agent_instruction_prefix(session, eff)
        assert "请严格输出结构化需求缺口与验收标准" in prefix
        assert "重点检查交易风控边界条件" in prefix
        assert "api-testing-expert" in prefix
