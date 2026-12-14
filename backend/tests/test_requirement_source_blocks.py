"""Tests for 4-block structured requirement source attributes (REQ-MON-019/020)."""

from __future__ import annotations

import io
import json
import sqlite3
import zipfile
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import config
from app.db import (
    _migrate_0009_requirement_source_blocks,
    get_applied_migrations,
    get_engine,
    init_db,
)
from app.main import create_app
from app.models.entities import ModelConfig, Requirement
from app.models.req_monitor import MonitorReqSnapshot


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_migration_0009_idempotent(tmp_app_data):
    init_db()
    engine = get_engine()
    assert "0009_requirement_source_blocks" in get_applied_migrations(engine)
    # Second execution must be a safe no-op
    _migrate_0009_requirement_source_blocks(engine)

    with sqlite3.connect(config.DB_PATH) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info('requirements')").fetchall()}
    assert "source_blocks_json" in cols


def test_four_source_blocks_pipeline_llm_and_supplement_isolation(tmp_app_data, monkeypatch):
    monkeypatch.setattr(config, "REQ_MONITOR_DIR", tmp_app_data / "req_monitor")
    client = TestClient(create_app())

    with Session(get_engine()) as session:
        session.add(
            ModelConfig(
                name="sb-llm",
                base_url="https://gw.example.invalid/v1",
                api_key="sk-test",
                model_name="mock-model",
                protocol="responses",
                is_default=True,
            )
        )
        session.commit()

    # Mock 1:N external knowledge search so kb_items is populated deterministically
    fake_kb = SimpleNamespace(
        hits=[
            SimpleNamespace(
                title="撮合风控通用规则",
                source_name="交易所核心知识库",
                snippet="单笔委托超过限额必须返回风险拦截错误码。",
                score=0.92,
                path="rules/risk.md",
            )
        ]
    )
    monkeypatch.setattr(
        "app.services.req_monitor.matcher_and_synthesizer.search_project_knowledge",
        lambda *args, **kwargs: fake_kb,
    )

    captured_llm_payloads: list[dict] = []

    def fake_chat_completion(**kwargs):
        payload = json.loads(kwargs["messages"][1]["content"])
        captured_llm_payloads.append(payload)
        supp_hint = f"（含补充：{payload.get('user_supplement')}）" if payload.get("user_supplement") else ""
        return (
            json.dumps(
                {
                    "title": "订单风控限额增强",
                    "summary": f"融合四块来源的整体汇总{supp_hint}",
                    "functional_desc": f"基于文档正文、知识库与用户补充生成的完整需求描述{supp_hint}",
                    "acceptance_criteria": ["AC1: 超限委托被拦截"],
                    "test_focus": ["TF1: 动态限额边界"],
                    "confidence": 0.93,
                    "gaps": [],
                },
                ensure_ascii=False,
            ),
            {},
        )

    monkeypatch.setattr(
        "app.services.req_monitor.matcher_and_synthesizer.chat_completion",
        fake_chat_completion,
    )

    z = _make_zip(
        {
            "manifest.csv": "单号,备注说明\nFIN-201,订单风控限额增强\n".encode("utf-8"),
            "spec.md": "# 风控规格\n\n## 1.1 订单风控限额增强\n支持按客户等级动态调整单日限额并在超限时实时拦截。\n".encode(
                "utf-8"
            ),
        }
    )
    up = client.post(
        "/api/req-monitor/deliveries/upload?wait=true",
        data={"version": "V1.0.0", "skip_jira": "true", "use_llm": "true"},
        files={"file": ("v1.zip", z, "application/zip")},
    )
    assert up.status_code == 201
    delivery_id = up.json()["id"]

    # Verify LLM received full matched section content snippet & kb_items (not just headings!)
    assert len(captured_llm_payloads) == 1
    first_payload = captured_llm_payloads[0]
    assert first_payload["jira_content"]["jira_key"] == "FIN-201"
    assert len(first_payload["matched_changes"]) >= 1
    assert "动态调整单日限额" in first_payload["matched_changes"][0]["content_snippet"]
    assert len(first_payload["kb_items"]) == 1
    assert first_payload["kb_items"][0]["title"] == "撮合风控通用规则"

    with Session(get_engine()) as session:
        snap = session.exec(
            select(MonitorReqSnapshot).where(MonitorReqSnapshot.delivery_id == delivery_id)
        ).first()
        assert snap is not None and snap.platform_req_id is not None
        snap_id = int(snap.id or 0)
        req_id = int(snap.platform_req_id)

    # Check GET /api/requirements/{req_id} returns populated 4 source blocks
    detail = client.get(f"/api/requirements/{req_id}").json()
    sb = detail["source_blocks"]
    assert sb["jira_content"]["jira_key"] == "FIN-201"
    assert len(sb["diff_items"]) >= 1
    assert "动态调整单日限额" in sb["diff_items"][0]["content_snippet"]
    assert len(sb["kb_items"]) == 1
    assert sb["user_supplement"] == ""
    assert sb["summary_stale"] is False

    # Update user_supplement -> must NOT lock 'description', and must set summary_stale=True
    patched = client.patch(
        f"/api/requirements/{req_id}",
        json={"user_supplement": "评审约定：机构户默认豁免 500 万以下限额"},
    )
    assert patched.status_code == 200
    p_body = patched.json()
    assert "description" not in p_body["manual_edited_fields"]
    assert p_body["source_blocks"]["user_supplement"] == "评审约定：机构户默认豁免 500 万以下限额"
    assert p_body["source_blocks"]["summary_stale"] is True

    # Keyword search finds requirement by user_supplement text
    found = client.get("/api/requirements", params={"keyword": "机构户默认豁免"}).json()
    assert any(item["id"] == req_id for item in found)

    # Resynthesize with LLM -> feeds user_supplement into LLM, updates description, preserves supplement, clears stale flag
    resynth = client.post(
        f"/api/req-monitor/deliveries/{delivery_id}/snapshots/{snap_id}/resynthesize",
        params={"use_llm": "true", "wait": "true"},
    )
    assert resynth.status_code == 200
    assert captured_llm_payloads[-1]["user_supplement"] == "评审约定：机构户默认豁免 500 万以下限额"

    after = client.get(f"/api/requirements/{req_id}").json()
    assert "机构户默认豁免" in after["description"]
    assert after["source_blocks"]["user_supplement"] == "评审约定：机构户默认豁免 500 万以下限额"
    assert after["source_blocks"]["summary_stale"] is False
