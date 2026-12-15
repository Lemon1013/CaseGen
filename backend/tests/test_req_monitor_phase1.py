"""Phase 1 tests for AI Requirement Monitor platform APIs (REQ-MON-001..005)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import config
from app.db import (
    _migrate_0007_req_monitor_platform_api,
    get_applied_migrations,
    get_engine,
    init_db,
)
from app.main import create_app
from app.models.entities import Requirement, RequirementBaseline


def _setup_admin_and_projects(client: TestClient) -> tuple[int, int]:
    setup = client.post(
        "/api/auth/setup",
        json={
            "username": "admin",
            "display_name": "Admin",
            "password": "AdminPassword!123",
        },
        headers={"Origin": "http://testserver"},
    )
    assert setup.status_code in (200, 201), setup.text
    csrf = client.cookies.get(config.AUTH_CSRF_COOKIE_NAME) or ""
    headers = {"Origin": "http://testserver", "X-CSRF-Token": csrf}

    p1 = client.post(
        "/api/projects",
        json={"name": "Alpha", "slug": "alpha", "is_public": True},
        headers=headers,
    )
    assert p1.status_code == 201, p1.text
    p2 = client.post(
        "/api/projects",
        json={"name": "Beta Private", "slug": "beta-private", "is_public": False},
        headers=headers,
    )
    assert p2.status_code == 201, p2.text
    return int(p1.json()["id"]), int(p2.json()["id"])


def test_migration_0007_idempotent_and_schema_complete(tmp_app_data):
    init_db()
    engine = get_engine()
    applied = get_applied_migrations(engine)
    assert "0007_req_monitor_platform_api" in applied

    # Re-running migration must remain idempotent.
    _migrate_0007_req_monitor_platform_api(engine)

    with sqlite3.connect(config.DB_PATH) as conn:
        ver_cols = {row[1] for row in conn.execute('PRAGMA table_info("delivery_versions")').fetchall()}
        req_cols = {row[1] for row in conn.execute('PRAGMA table_info("requirements")').fetchall()}
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

    assert {"external_key", "source", "artifact_url", "monitor_delivery_id"}.issubset(ver_cols)
    assert {
        "external_key",
        "change_class",
        "confidence",
        "evidence_mode",
        "citations_json",
        "gaps_json",
        "manual_edited_fields_json",
        "extra_json",
    }.issubset(req_cols)
    assert {"service_tokens", "requirement_baselines"}.issubset(tables)


def test_version_idempotent_external_key_and_query(tmp_app_data):
    client = TestClient(create_app())

    first = client.post(
        "/api/versions",
        json={
            "name": "v1.2.0",
            "description": "Auto synced from Artifactory",
            "external_key": "cfg1:v1.2.0",
            "source": "artifactory",
            "artifact_url": "https://artifactory.example.invalid/repo/v1.2.0.zip",
        },
    )
    assert first.status_code == 201, first.text
    v1 = first.json()
    assert v1["external_key"] == "cfg1:v1.2.0"
    assert v1["source"] == "artifactory"

    # Repeat POST with same external_key returns existing version idempotently.
    second = client.post(
        "/api/versions",
        json={
            "name": "v1.2.0-renamed-ignored",
            "external_key": "cfg1:v1.2.0",
            "source": "artifactory",
        },
    )
    assert second.status_code == 201, second.text
    assert second.json()["id"] == v1["id"]
    assert second.json()["name"] == "v1.2.0"

    by_ext = client.get("/api/versions", params={"external_key": "cfg1:v1.2.0"})
    assert by_ext.status_code == 200
    assert [row["id"] for row in by_ext.json()] == [v1["id"]]

    by_name = client.get("/api/versions", params={"name": "V1.2.0"})
    assert by_name.status_code == 200
    assert [row["id"] for row in by_name.json()] == [v1["id"]]


def test_batch_upsert_manual_protection_and_timeline(tmp_app_data):
    client = TestClient(create_app())

    v1 = client.post(
        "/api/versions",
        json={"name": "v1.0.0", "external_key": "cfg1:v1.0.0", "source": "upload"},
    ).json()
    v2 = client.post(
        "/api/versions",
        json={"name": "v1.1.0", "external_key": "cfg1:v1.1.0", "source": "upload"},
    ).json()

    # Batch upsert with 2 valid items (1 feature, 1 defect) and 1 invalid item (bad URL).
    res1 = client.post(
        f"/api/versions/{v1['id']}/requirements:batchUpsert",
        json={
            "skip_manual_edited": True,
            "items": [
                {
                    "external_key": "PRJ-101",
                    "title": "告警订阅功能",
                    "description": "支持按级别订阅告警",
                    "requirement_type": "feature",
                    "focus_tags": ["告警"],
                    "change_class": "first_import",
                    "confidence": 0.88,
                    "evidence_mode": "fulltext",
                    "citations": [{"doc": "需求规格说明书", "heading_path": "3.4.2 告警订阅", "pages": [41, 43]}],
                    "gaps": ["未说明单用户订阅上限"],
                    "section_lineage_ids": ["sec_8f2a"],
                    "requirement_links": [{"label": "PRJ-101", "url": "https://jira.example.invalid/browse/PRJ-101"}],
                },
                {
                    "external_key": "PRJ-102",
                    "title": "修复重复告警推送",
                    "description": "同一事件触发两次推送",
                    "requirement_type": "bugfix",
                    "focus_tags": ["AI待确认"],
                    "change_class": "first_import",
                    "confidence": 0.45,
                    "evidence_mode": "jira_only",
                },
                {
                    "external_key": "PRJ-BAD",
                    "title": "非法链接项",
                    "requirement_links": [{"label": "bad", "url": "javascript:alert(1)"}],
                },
            ],
        },
    )
    assert res1.status_code == 200, res1.text
    body1 = res1.json()
    assert body1["created_count"] == 2
    assert body1["updated_count"] == 0
    assert body1["failed_count"] == 1
    assert set(body1["key_to_requirement_id"].keys()) == {"PRJ-101", "PRJ-102"}

    req101_id = body1["key_to_requirement_id"]["PRJ-101"]
    req102_id = body1["key_to_requirement_id"]["PRJ-102"]

    req102 = client.get(f"/api/requirements/{req102_id}").json()
    assert req102["requirement_type"] == "bugfix"
    assert "缺陷" in req102["focus_tags"]
    assert "AI待确认" in req102["focus_tags"]

    # Manual edit locks edited fields against subsequent automated batchUpsert.
    patched = client.patch(
        f"/api/requirements/{req101_id}",
        json={"title": "人工修订：告警订阅功能", "description": "人工补充的完整业务规则"},
    )
    assert patched.status_code == 200, patched.text
    assert set(patched.json()["manual_edited_fields"]) == {"title", "description"}

    res2 = client.post(
        f"/api/versions/{v1['id']}/requirements:batchUpsert",
        json={
            "skip_manual_edited": True,
            "items": [
                {
                    "external_key": "PRJ-101",
                    "title": "AI 重新生成标题（应被跳过）",
                    "description": "AI 重新生成描述（应被跳过）",
                    "focus_tags": ["告警", "已更新标签"],
                    "change_class": "modified",
                    "confidence": 0.92,
                    "evidence_mode": "diff",
                }
            ],
        },
    )
    assert res2.status_code == 200, res2.text
    body2 = res2.json()
    assert body2["updated_count"] == 1
    assert set(body2["items"][0]["skipped_fields"]) == {"title", "description"}

    req101_after = client.get(f"/api/requirements/{req101_id}").json()
    assert req101_after["title"] == "人工修订：告警订阅功能"
    assert req101_after["description"] == "人工补充的完整业务规则"
    assert "已更新标签" in req101_after["focus_tags"]
    assert req101_after["confidence"] == 0.92

    # Sync PRJ-101 into v1.1.0 and verify cross-version timeline + baseline update.
    res_v2 = client.post(
        f"/api/versions/{v2['id']}/requirements:batchUpsert",
        json={
            "items": [
                {
                    "external_key": "PRJ-101",
                    "title": "告警订阅功能（支持静默期）",
                    "description": "新增静默期配置",
                    "change_class": "modified",
                    "confidence": 0.95,
                    "evidence_mode": "diff",
                    "section_lineage_ids": ["sec_8f2a", "sec_9b1c"],
                }
            ]
        },
    )
    assert res_v2.status_code == 200, res_v2.text
    req101_v2_id = res_v2.json()["key_to_requirement_id"]["PRJ-101"]

    timeline = client.get(f"/api/requirements/{req101_v2_id}/timeline")
    assert timeline.status_code == 200, timeline.text
    tl_body = timeline.json()
    assert tl_body["external_key"] == "PRJ-101"
    assert tl_body["baseline_status"] == "active"
    assert len(tl_body["items"]) == 2
    assert {item["version_name"] for item in tl_body["items"]} == {"v1.0.0", "v1.1.0"}

    # Verify tag & change_class filtering on GET /api/requirements.
    by_tag = client.get("/api/requirements", params={"tag": "AI待确认"})
    assert by_tag.status_code == 200
    assert [r["id"] for r in by_tag.json()] == [req102_id]

    with Session(get_engine()) as session:
        bl = session.exec(
            select(RequirementBaseline).where(RequirementBaseline.jira_key == "PRJ-101")
        ).first()
        assert bl is not None
        assert bl.latest_requirement_id == req101_v2_id
        assert bl.latest_version_id == v2["id"]


def test_service_token_auth_project_isolation_and_revoke(tmp_app_data, monkeypatch):
    monkeypatch.setattr(config, "AUTH_ENABLED", True)
    app = create_app()
    admin_client = TestClient(app)
    p1_id, p2_id = _setup_admin_and_projects(admin_client)
    csrf = admin_client.cookies.get(config.AUTH_CSRF_COOKIE_NAME) or ""
    admin_headers = {"Origin": "http://testserver", "X-CSRF-Token": csrf}

    # Issue a service token bound strictly to private project p2.
    created = admin_client.post(
        f"/api/projects/{p2_id}/service-tokens?project_id={p2_id}",
        json={"name": "req-monitor-bot", "scopes": ["req_monitor"], "expires_in_days": 30},
        headers=admin_headers,
    )
    assert created.status_code == 201, created.text
    token_data = created.json()
    raw_token = token_data["token"]
    assert raw_token.startswith("cg_sa_")

    # Listing tokens must never expose the raw secret.
    listed = admin_client.get(f"/api/projects/{p2_id}/service-tokens?project_id={p2_id}")
    assert listed.status_code == 200
    assert "token" not in listed.json()[0]
    assert listed.json()[0]["token_prefix"] == raw_token[:14]

    # Programmatic client using Bearer token (no cookies, no Origin header).
    bot = TestClient(app)
    bot_headers = {"Authorization": f"Bearer {raw_token}"}

    # Allowed on its bound private project p2.
    v_ok = bot.post(
        f"/api/versions?project_id={p2_id}",
        json={"name": "v2.0.0", "external_key": "bot:v2.0.0", "source": "artifactory"},
        headers=bot_headers,
    )
    assert v_ok.status_code == 201, v_ok.text

    # Forbidden on another project p1.
    v_forbidden = bot.post(
        f"/api/versions?project_id={p1_id}",
        json={"name": "v2.0.0-p1", "external_key": "bot:v2.0.0-p1"},
        headers=bot_headers,
    )
    assert v_forbidden.status_code == 403

    # Forbidden on admin-only endpoint.
    admin_denied = bot.get("/api/users", headers=bot_headers)
    assert admin_denied.status_code == 403

    # A monitor token is not a user session, even inside its own project.
    for path in ("/api/tasks", "/api/agent/conversations", "/api/agent-configs"):
        assert bot.get(f"{path}?project_id={p2_id}", headers=bot_headers).status_code == 403

    # Revoke token -> immediate 401.
    revoked = admin_client.post(
        f"/api/projects/{p2_id}/service-tokens/{token_data['id']}/revoke?project_id={p2_id}",
        headers=admin_headers,
    )
    assert revoked.status_code == 200
    assert revoked.json()["is_active"] is False

    after_revoke = bot.get(f"/api/versions?project_id={p2_id}", headers=bot_headers)
    assert after_revoke.status_code == 401
