"""Tests for Version Delivery List (Feature 0) and Requirement Management (Feature 1)."""

from __future__ import annotations

import json
import sqlite3

from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import config
from app.db import get_applied_migrations, get_engine, init_db, reset_engine
from app.main import create_app
from app.models.entities import (
    AgentConversation,
    AgentMessage,
    CaseDraft,
    DeliveryVersion,
    ExampleVariant,
    GenerationTask,
    PlatformArtifact,
    PlatformProfile,
    PlatformRenderRun,
    Project,
    Requirement,
    ReviewResult,
    TestCase as _TestCaseRow,
    TestCaseOperationLog as _TestCaseOpLogRow,
    User,
    WikiSpace,
)
from app.services.agent_draft import AgentDraftError, save_message_cases_to_requirement
from app.services.auth import hash_password


def _origin() -> dict[str, str]:
    return {"Origin": "http://testserver"}


def _default_project_id() -> int:
    with Session(get_engine()) as session:
        project = session.exec(select(Project).order_by(Project.id.asc())).first()
        assert project is not None and project.id is not None
        return int(project.id)


# ---------------------------------------------------------------------------
# 1. Migration 0006 tests (fresh DB + legacy pre-0006 DB + idempotency)
# ---------------------------------------------------------------------------


def test_migration_0006_fresh_and_legacy_db_idempotent(tmp_app_data):
    db_path = tmp_app_data / "meta" / "app.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)

    # Simulate a legacy pre-0006 database (without delivery_versions or new requirement cols)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE schema_migrations (
                version TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        for ver in (
            "0001_v2_refactor_baseline",
            "0002_project_knowledge_sources",
            "0003_prompt_visibility",
            "0004_remove_legacy_wiki_prompts",
            "0005_checkpoint_coverage_metadata",
        ):
            conn.execute(
                "INSERT INTO schema_migrations (version, name) VALUES (?, ?)",
                (ver, ver),
            )
        conn.execute(
            """
            CREATE TABLE projects (
                id INTEGER PRIMARY KEY,
                name VARCHAR NOT NULL,
                slug VARCHAR NOT NULL UNIQUE,
                description VARCHAR NOT NULL DEFAULT '',
                status VARCHAR NOT NULL DEFAULT 'active',
                is_public BOOLEAN NOT NULL DEFAULT 1,
                default_wiki_space_id INTEGER,
                dsh_workspace_id VARCHAR,
                workspace_dir VARCHAR NOT NULL DEFAULT '',
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "INSERT INTO projects (id, name, slug) VALUES (1, 'Default', 'default')"
        )
        conn.execute(
            """
            CREATE TABLE requirements (
                id INTEGER PRIMARY KEY,
                project_id INTEGER,
                title VARCHAR NOT NULL,
                description TEXT NOT NULL,
                focus_tags_json TEXT NOT NULL DEFAULT '[]',
                source_filename VARCHAR,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "INSERT INTO requirements (id, project_id, title, description) "
            "VALUES (1, 1, 'Legacy Req', 'Legacy Desc')"
        )
        conn.commit()

    reset_engine()
    init_db()

    applied = get_applied_migrations(get_engine())
    assert "0006_delivery_versions_and_requirements" in applied

    backup = db_path.with_name(
        f"{db_path.name}.pre-migration-0006_delivery_versions_and_requirements.bak"
    )
    assert backup.is_file()

    with sqlite3.connect(db_path) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "delivery_versions" in tables
        req_cols = {
            row[1] for row in conn.execute('PRAGMA table_info("requirements")').fetchall()
        }
        for col_name in (
            "version_id",
            "requirement_type",
            "status",
            "requirement_links_json",
            "defect_links_json",
            "archived_at",
        ):
            assert col_name in req_cols
        legacy_row = conn.execute(
            "SELECT version_id, requirement_type, status, requirement_links_json, defect_links_json "
            "FROM requirements WHERE id = 1"
        ).fetchone()
        assert legacy_row == (None, "feature", "active", "[]", "[]")

    # Running init_db again must be 100% idempotent
    reset_engine()
    init_db()
    assert "0006_delivery_versions_and_requirements" in get_applied_migrations(get_engine())


# ---------------------------------------------------------------------------
# 2. Version CRUD, duplicate 409, bind/unbind, delete version, project guard
# ---------------------------------------------------------------------------


def test_version_crud_bind_unbind_and_delete(tmp_app_data):
    client = TestClient(create_app())
    pid = _default_project_id()

    # Create requirements first
    r1 = client.post(
        "/api/requirements",
        json={"title": "需求A", "description": "新功能描述", "requirement_type": "feature"},
    )
    assert r1.status_code == 200
    r2 = client.post(
        "/api/requirements",
        json={"title": "缺陷修复B", "description": "修复余额并发问题", "requirement_type": "bugfix"},
    )
    assert r2.status_code == 200
    r1_id = r1.json()["id"]
    r2_id = r2.json()["id"]

    # Create version binding r1
    created = client.post(
        "/api/versions",
        params={"project_id": pid},
        json={
            "name": "v2.4.0",
            "description": "余额与风控迭代",
            "status": "in_progress",
            "target_date": "2026-12-15",
            "requirement_links": [{"label": "", "url": "https://jira.example.com/browse/REL-240"}],
            "defect_links": [{"label": "缺陷池", "url": "https://jira.example.com/issues/?jql=v240"}],
            "requirement_ids": [r1_id],
        },
    )
    assert created.status_code == 201, created.text
    vdata = created.json()
    vid = vdata["id"]
    assert vdata["name"] == "v2.4.0"
    assert vdata["status"] == "in_progress"
    assert vdata["target_date"] == "2026-12-15"
    assert vdata["released_at"] is None
    assert vdata["requirement_links"][0]["label"] == "jira.example.com/REL-240"
    assert vdata["summary"]["requirement_count"] == 1
    assert vdata["summary"]["feature_count"] == 1
    assert vdata["summary"]["bugfix_count"] == 0

    # Duplicate version name (case/whitespace insensitive) -> 409
    dup = client.post(
        "/api/versions",
        params={"project_id": pid},
        json={"name": "  V2.4.0  "},
    )
    assert dup.status_code == 409

    # Invalid target_date -> 422
    bad_date = client.post(
        "/api/versions",
        params={"project_id": pid},
        json={"name": "v2.5.0", "target_date": "2026/12/15"},
    )
    assert bad_date.status_code == 422

    # Bind r2
    bound = client.post(
        f"/api/versions/{vid}/requirements/bind",
        params={"project_id": pid},
        json={"requirement_ids": [r2_id]},
    )
    assert bound.status_code == 200
    assert bound.json()["summary"]["requirement_count"] == 2
    assert bound.json()["summary"]["feature_count"] == 1
    assert bound.json()["summary"]["bugfix_count"] == 1

    # Unbind r1
    unbound = client.post(
        f"/api/versions/{vid}/requirements/{r1_id}/unbind",
        params={"project_id": pid},
    )
    assert unbound.status_code == 200
    assert unbound.json() == {"ok": True, "version_id": vid, "requirement_id": r1_id}
    assert client.get(f"/api/requirements/{r1_id}").json()["version_id"] is None

    # Patch status to released sets released_at
    patched = client.patch(
        f"/api/versions/{vid}",
        params={"project_id": pid},
        json={"status": "released", "target_date": None},
    )
    assert patched.status_code == 200
    assert patched.json()["status"] == "released"
    assert patched.json()["released_at"] is not None
    assert patched.json()["target_date"] is None

    # List filter by status & keyword
    listed = client.get("/api/versions", params={"project_id": pid, "status": "released", "keyword": "2.4"})
    assert listed.status_code == 200
    assert len(listed.json()) == 1

    # Delete version unbinds r2 and preserves r2 intact
    deleted = client.delete(f"/api/versions/{vid}", params={"project_id": pid})
    assert deleted.status_code == 200
    assert deleted.json() == {"ok": True, "id": vid, "unbound_requirement_count": 1}
    r2_after = client.get(f"/api/requirements/{r2_id}")
    assert r2_after.status_code == 200
    assert r2_after.json()["version_id"] is None


def test_project_delete_blocked_when_version_exists(tmp_app_data):
    client = TestClient(create_app())
    p2 = client.post("/api/projects", json={"name": "Second Project", "slug": "second-proj"})
    assert p2.status_code == 201
    p2_id = p2.json()["id"]

    v = client.post("/api/versions", params={"project_id": p2_id}, json={"name": "v1.0"})
    assert v.status_code == 201

    blocked = client.delete(f"/api/projects/{p2_id}", params={"project_id": p2_id})
    assert blocked.status_code == 409

    # Deleting the version unblocks project deletion
    assert client.delete(f"/api/versions/{v.json()['id']}", params={"project_id": p2_id}).status_code == 200
    assert client.delete(f"/api/projects/{p2_id}", params={"project_id": p2_id}).status_code == 204


# ---------------------------------------------------------------------------
# 3. Requirement CRUD, links validation, archive/restore, delete guard, task preservation
# ---------------------------------------------------------------------------


def test_requirement_management_lifecycle_and_link_validation(tmp_app_data):
    client = TestClient(create_app())
    pid = _default_project_id()

    v = client.post("/api/versions", params={"project_id": pid}, json={"name": "v3.0"}).json()
    vid = v["id"]

    # Reject unsafe URLs (javascript:, data:) with 422
    for bad_url in ("javascript:alert(1)", "data:text/html,hi", "ftp://files.example.com/a"):
        resp = client.post(
            "/api/requirements",
            json={
                "title": "Bad Link",
                "description": "Desc",
                "requirement_links": [{"label": "bad", "url": bad_url}],
            },
        )
        assert resp.status_code == 422

    # Valid requirement with auto-derived label and version binding
    created = client.post(
        "/api/requirements",
        json={
            "project_id": pid,
            "version_id": vid,
            "title": "订单退款并发修复",
            "description": "修复重复点击导致重复退款",
            "requirement_type": "bugfix",
            "focus_tags": ["退款", "幂等"],
            "requirement_links": [{"label": "", "url": "https://docs.example.com/prd/refund-fix"}],
            "defect_links": [{"label": "BUG-101", "url": "https://jira.example.com/browse/BUG-101"}],
        },
    )
    assert created.status_code == 200, created.text
    req = created.json()
    rid = req["id"]
    assert req["version_id"] == vid
    assert req["version_name"] == "v3.0"
    assert req["requirement_type"] == "bugfix"
    assert req["status"] == "active"
    assert req["requirement_links"][0]["label"] == "docs.example.com/refund-fix"
    assert req["defect_links"][0]["label"] == "BUG-101"
    assert req["workflow_summary"]["stage"] == "requirement"

    # PATCH with explicit version_id: null unbinds version
    patched = client.patch(
        f"/api/requirements/{rid}",
        json={"version_id": None, "requirement_type": "feature", "title": "订单退款优化"},
    )
    assert patched.status_code == 200
    assert patched.json()["version_id"] is None
    assert patched.json()["version_name"] is None
    assert patched.json()["requirement_type"] == "feature"
    assert patched.json()["title"] == "订单退款优化"

    # Filter unassigned_version=true
    unassigned = client.get("/api/requirements", params={"project_id": pid, "unassigned_version": True})
    assert unassigned.status_code == 200
    assert any(item["id"] == rid for item in unassigned.json())

    # Archive requirement -> hidden from default list, shown with include_archived=true
    archived = client.post(f"/api/requirements/{rid}/archive")
    assert archived.status_code == 200
    assert archived.json()["status"] == "archived"
    assert archived.json()["archived_at"] is not None
    assert all(item["id"] != rid for item in client.get("/api/requirements", params={"project_id": pid}).json())
    assert any(
        item["id"] == rid
        for item in client.get("/api/requirements", params={"project_id": pid, "include_archived": True}).json()
    )

    # Creating a task on an archived requirement returns 409
    blocked_task = client.post("/api/tasks", json={"requirement_id": rid, "project_id": pid})
    assert blocked_task.status_code == 409

    # Restore requirement -> task creation succeeds
    restored = client.post(f"/api/requirements/{rid}/restore")
    assert restored.status_code == 200
    assert restored.json()["status"] == "active"
    assert restored.json()["archived_at"] is None

    task = client.post("/api/tasks", json={"requirement_id": rid, "project_id": pid})
    assert task.status_code == 200
    tid = task.json()["id"]

    # Hard-delete blocked (409) while task exists
    del_blocked = client.delete(f"/api/requirements/{rid}")
    assert del_blocked.status_code == 409

    # Deleting the task MUST preserve the managed Requirement
    assert client.delete(f"/api/tasks/{tid}").status_code == 200
    assert client.get(f"/api/requirements/{rid}").status_code == 200

    # Now requirement has no tasks or cases -> hard-delete allowed
    del_ok = client.delete(f"/api/requirements/{rid}")
    assert del_ok.status_code == 200
    assert del_ok.json() == {"ok": True, "id": rid}
    assert client.get(f"/api/requirements/{rid}").status_code == 404


# ---------------------------------------------------------------------------
# 4. End-to-end Workflow Traceability, Export, Filters, and Agent Save
# ---------------------------------------------------------------------------


def test_workflow_trace_export_filters_and_agent_save(tmp_app_data):
    client = TestClient(create_app())
    pid = _default_project_id()

    v = client.post("/api/versions", params={"project_id": pid}, json={"name": "v2026.12"}).json()
    vid = v["id"]

    # Create inline task with version_id and requirement_type
    task_resp = client.post(
        "/api/tasks",
        json={
            "project_id": pid,
            "title": "余额充值限额校验",
            "description": "单笔与单日充值限额规则",
            "version_id": vid,
            "requirement_type": "feature",
            "requirement_links": [{"label": "PRD", "url": "https://wiki.example.com/prd/1"}],
        },
    )
    assert task_resp.status_code == 200, task_resp.text
    task_json = task_resp.json()
    tid = task_json["id"]
    rid = task_json["requirement_id"]
    assert task_json["version_id"] == vid
    assert task_json["version_name"] == "v2026.12"
    assert task_json["requirement_type"] == "feature"

    # Seed draft, review, cases (pipeline + manual), and a PlatformRenderRun + PlatformArtifact
    with Session(get_engine()) as session:
        space = session.exec(
            select(WikiSpace).where(WikiSpace.project_id == pid, WikiSpace.scope == "project")
        ).first()
        assert space is not None and space.id is not None

        draft = CaseDraft(task_id=tid, version=2, content_md="## TC-001 限额校验\n- 优先级：P0")
        session.add(draft)
        session.flush()

        review = ReviewResult(task_id=tid, draft_id=draft.id, score=92, verdict="pass", payload_json="{}")
        session.add(review)

        task_row = session.get(GenerationTask, tid)
        assert task_row is not None
        task_row.status = "finalized"
        task_row.finalized_draft_id = draft.id
        session.add(task_row)

        c1 = _TestCaseRow(
            requirement_id=rid,
            case_key="TC-001",
            title="单笔超限拦截",
            content_md="## TC-001 单笔超限拦截\n- 优先级：P0\n### 测试步骤\n1. 充值超限",
            priority="P0",
            status="active",
            source_task_id=tid,
            source_draft_id=draft.id,
            source_case_key="TC-001",
        )
        c2 = _TestCaseRow(
            requirement_id=rid,
            case_key="TC-002",
            title="正常充值成功",
            content_md="## TC-002 正常充值成功\n- 优先级：P1\n### 测试步骤\n1. 正常充值",
            priority="P1",
            status="active",
            source_task_id=None,
        )
        session.add(c1)
        session.add(c2)
        session.flush()

        platform = PlatformProfile(wiki_space_id=space.id, name="MeterSphere", description="MS")
        session.add(platform)
        session.flush()
        variant = ExampleVariant(platform_id=platform.id, name="HTTP JSON")
        session.add(variant)
        session.flush()

        snapshot = {
            "platform_id": platform.id,
            "variant_id": variant.id,
            "semantic_case_refs": [{"id": c1.id, "content_hash": "abc"}],
        }
        render_run = PlatformRenderRun(
            wiki_space_id=space.id,
            platform_id=platform.id,
            variant_id=variant.id,
            status="completed",
            input_snapshot_json=json.dumps(snapshot),
        )
        session.add(render_run)
        session.flush()

        artifact = PlatformArtifact(
            run_id=render_run.id,
            kind="script",
            filename="tc_001_limit.json",
            media_type="application/json",
            content='{"huge": "body-that-must-not-be-returned"}',
            content_hash="hash-001",
        )
        session.add(artifact)
        session.commit()
        c1_id = int(c1.id)
        c2_id = int(c2.id)

    # Check Requirement workflow endpoint
    req_wf = client.get(f"/api/requirements/{rid}/workflow")
    assert req_wf.status_code == 200, req_wf.text
    rwf = req_wf.json()
    assert rwf["summary"]["stage"] == "rendered"
    assert rwf["summary"]["task_count"] == 1
    assert rwf["summary"]["latest_review_score"] == 92
    assert rwf["summary"]["active_case_count"] == 2
    assert rwf["summary"]["platform_render_count"] == 1
    assert rwf["summary"]["platform_artifact_count"] == 1
    assert len(rwf["tasks"]) == 1
    assert rwf["tasks"][0]["latest_draft_version"] == 2
    assert rwf["tasks"][0]["latest_review_verdict"] == "pass"
    cases_by_key = {item["case_key"]: item for item in rwf["cases"]}
    assert cases_by_key["TC-001"]["source_type"] == "pipeline"
    assert cases_by_key["TC-002"]["source_type"] == "agent_or_manual"
    assert len(rwf["platform_renders"]) == 1
    assert rwf["platform_renders"][0]["platform_name"] == "MeterSphere"
    assert rwf["platform_renders"][0]["variant_name"] == "HTTP JSON"
    assert rwf["platform_renders"][0]["matched_case_ids"] == [c1_id]
    assert len(rwf["platform_artifacts"]) == 1
    assert rwf["platform_artifacts"][0]["filename"] == "tc_001_limit.json"
    assert "content" not in rwf["platform_artifacts"][0]

    # Check Version workflow endpoint
    ver_wf = client.get(f"/api/versions/{vid}/workflow", params={"project_id": pid})
    assert ver_wf.status_code == 200, ver_wf.text
    vwf = ver_wf.json()
    assert vwf["version"]["summary"]["requirement_count"] == 1
    assert vwf["version"]["summary"]["covered_requirement_count"] == 1
    assert vwf["version"]["summary"]["finalized_task_count"] == 1
    assert vwf["version"]["summary"]["active_case_count"] == 2
    assert vwf["version"]["summary"]["p0_case_count"] == 1
    assert vwf["version"]["summary"]["p1_case_count"] == 1
    assert vwf["version"]["summary"]["platform_render_count"] == 1
    assert vwf["version"]["summary"]["platform_artifact_count"] == 1
    assert len(vwf["requirements"]) == 1
    assert len(vwf["tasks"]) == 1
    assert len(vwf["cases"]) == 2
    assert len(vwf["platform_renders"]) == 1
    assert len(vwf["platform_artifacts"]) == 1

    # Check GET /api/tasks filters
    t_by_ver = client.get("/api/tasks", params={"project_id": pid, "version_id": vid})
    assert t_by_ver.status_code == 200
    assert [t["id"] for t in t_by_ver.json()] == [tid]
    assert t_by_ver.json()[0]["version_name"] == "v2026.12"
    t_by_req = client.get("/api/tasks", params={"project_id": pid, "requirement_id": rid})
    assert [t["id"] for t in t_by_req.json()] == [tid]

    # Check GET /api/cases?version_id=... and /api/cases/export?version_id=...
    c_by_ver = client.get("/api/cases", params={"project_id": pid, "version_id": vid})
    assert c_by_ver.status_code == 200
    assert {c["id"] for c in c_by_ver.json()} == {c1_id, c2_id}

    exp_cases = client.get("/api/cases/export", params={"version_id": vid})
    assert exp_cases.status_code == 200
    assert "TC-001" in exp_cases.text and "TC-002" in exp_cases.text

    # Check Version Markdown export + audit log
    ver_export = client.get(f"/api/versions/{vid}/export-cases", params={"project_id": pid})
    assert ver_export.status_code == 200
    assert "attachment;" in ver_export.headers["content-disposition"]
    assert "TC-001" in ver_export.text and "TC-002" in ver_export.text
    with Session(get_engine()) as session:
        logs = session.exec(
            select(_TestCaseOpLogRow).where(
                _TestCaseOpLogRow.test_case_id == c1_id,
                _TestCaseOpLogRow.operation == "export",
            )
        ).all()
        assert any("Version Markdown export" in (log.reason or "") for log in logs)

    # Empty version export returns 404
    empty_v = client.post("/api/versions", params={"project_id": pid}, json={"name": "v-empty"}).json()
    assert client.get(f"/api/versions/{empty_v['id']}/export-cases", params={"project_id": pid}).status_code == 404

    # Agent save cases with version_id & requirement_type
    with Session(get_engine()) as session:
        conv = AgentConversation(project_id=str(pid), title="Agent Chat")
        session.add(conv)
        session.flush()
        msg_body = (
            "```json\n"
            + json.dumps(
                [
                    {
                        "title": "退款测试点",
                        "cases": [
                            {
                                "case_key": "TC-901",
                                "title": "Agent 生成用例",
                                "priority": "P0",
                                "steps": [{"step_no": 1, "action": "发起退款", "expected": "退款成功"}],
                            }
                        ],
                    }
                ],
                ensure_ascii=False,
            )
            + "\n```"
        )
        msg = AgentMessage(conversation_id=conv.id, role="assistant", content=msg_body)
        session.add(msg)
        session.commit()

        saved = save_message_cases_to_requirement(
            session,
            conv,
            message_id=msg.id,
            target_mode="new_requirement",
            requirement_title="Agent 缺陷回归需求",
            requirement_description="由 Agent 沉淀",
            version_id=vid,
            requirement_type="bugfix",
        )
        assert saved["created_requirement"] is True
        new_req = session.get(Requirement, saved["requirement_id"])
        assert new_req is not None
        assert new_req.version_id == vid
        assert new_req.requirement_type == "bugfix"


# ---------------------------------------------------------------------------
# 5. Auth & Cross-Project Isolation (AUTH_ENABLED=True)
# ---------------------------------------------------------------------------


def test_auth_and_cross_project_isolation(tmp_app_data, monkeypatch):
    monkeypatch.setattr(config, "AUTH_ENABLED", True)
    admin = TestClient(create_app())
    setup = admin.post(
        "/api/auth/setup",
        headers=_origin(),
        json={"username": "admin", "display_name": "Admin", "password": "CaseGen-Test1!"},
    )
    assert setup.status_code == 200

    pub_proj = admin.post(
        "/api/projects",
        headers=_origin(),
        json={"name": "Public Project", "slug": "pub-proj"},
    ).json()
    priv_proj = admin.post(
        "/api/projects",
        headers=_origin(),
        json={"name": "Private Project", "slug": "priv-proj"},
    ).json()
    pub_pid = pub_proj["id"]
    priv_pid = priv_proj["id"]

    # Mark private project hidden
    assert (
        admin.put(
            f"/api/projects/{priv_pid}",
            headers=_origin(),
            params={"project_id": priv_pid},
            json={"is_public": False},
        ).status_code
        == 200
    )

    # Admin creates a version & requirement in private project
    priv_ver = admin.post(
        "/api/versions",
        headers=_origin(),
        params={"project_id": priv_pid},
        json={"name": "v-secret"},
    )
    assert priv_ver.status_code == 201
    priv_vid = priv_ver.json()["id"]

    priv_req = admin.post(
        "/api/requirements",
        headers=_origin(),
        params={"project_id": priv_pid},
        json={"title": "Secret Req", "description": "Secret", "version_id": priv_vid},
    )
    assert priv_req.status_code == 200
    priv_rid = priv_req.json()["id"]

    # Seed an active test case in the private project for export IDOR tests
    with Session(get_engine()) as session:
        priv_case = _TestCaseRow(
            requirement_id=priv_rid,
            case_key="TC-SECRET-1",
            title="Secret Case",
            content_md="## TC-SECRET-1 Secret Case\nconfidential",
            priority="P0",
            status="active",
        )
        session.add(priv_case)
        session.commit()
        session.refresh(priv_case)
        priv_case_id = int(priv_case.id)

    # Create non-admin user & login
    with Session(get_engine()) as session:
        session.add(
            User(
                username="member",
                display_name="Member",
                password_hash=hash_password("CaseGen-Test1!"),
                role="user",
                is_active=True,
            )
        )
        session.commit()

    member = TestClient(create_app())
    assert (
        member.post(
            "/api/auth/login",
            headers=_origin(),
            json={"username": "member", "password": "CaseGen-Test1!"},
        ).status_code
        == 200
    )

    # Non-admin member CAN CRUD versions & requirements in public project
    pub_ver = member.post(
        "/api/versions",
        headers=_origin(),
        params={"project_id": pub_pid},
        json={"name": "v-public-1"},
    )
    assert pub_ver.status_code == 201
    pub_vid = pub_ver.json()["id"]

    pub_req = member.post(
        "/api/requirements",
        headers=_origin(),
        params={"project_id": pub_pid},
        json={"title": "Public Req", "description": "Public Desc", "version_id": pub_vid},
    )
    assert pub_req.status_code == 200
    pub_rid = pub_req.json()["id"]

    assert (
        member.patch(
            f"/api/requirements/{pub_rid}",
            headers=_origin(),
            params={"project_id": pub_pid},
            json={"title": "Public Req Updated"},
        ).status_code
        == 200
    )

    # Member is BLOCKED (404) on private project paths
    assert member.get("/api/versions", params={"project_id": priv_pid}).status_code == 404
    assert member.get(f"/api/versions/{priv_vid}", params={"project_id": priv_pid}).status_code == 404
    assert member.get(f"/api/requirements/{priv_rid}", params={"project_id": priv_pid}).status_code == 404

    # Cross-project ID mismatch (accessing private version/req while passing public project_id) -> 404
    assert member.get(f"/api/versions/{priv_vid}", params={"project_id": pub_pid}).status_code == 404
    assert member.get(f"/api/requirements/{priv_rid}", params={"project_id": pub_pid}).status_code == 404
    assert (
        member.patch(
            f"/api/requirements/{priv_rid}",
            headers=_origin(),
            params={"project_id": pub_pid},
            json={"title": "Hijack"},
        ).status_code
        == 404
    )

    # Cross-project IDOR guard on GET /api/cases/export -> all must return 404
    assert (
        member.get(
            "/api/cases/export",
            params={"project_id": pub_pid, "version_id": priv_vid},
        ).status_code
        == 404
    )
    assert (
        member.get(
            "/api/cases/export",
            params={"project_id": pub_pid, "requirement_id": priv_rid},
        ).status_code
        == 404
    )
    assert (
        member.get(
            "/api/cases/export",
            params={"project_id": pub_pid, "ids": str(priv_case_id)},
        ).status_code
        == 404
    )


def test_agent_save_cases_blocks_archived_requirement_and_long_title_alignment(tmp_app_data, monkeypatch):
    monkeypatch.setattr(config, "AGENT_ENABLED", True)
    client = TestClient(create_app())
    pid = _default_project_id()

    # 150-char title works in both POST /api/requirements and POST /api/tasks
    long_title = "长标题需求校验" * 21  # 147 chars (>120, <=200)
    req_resp = client.post(
        "/api/requirements",
        json={"project_id": pid, "title": long_title, "description": "长标题需求描述"},
    )
    assert req_resp.status_code == 200, req_resp.text
    rid = req_resp.json()["id"]

    task_resp = client.post(
        "/api/tasks",
        json={"project_id": pid, "title": long_title, "description": "内联长标题任务"},
    )
    assert task_resp.status_code == 200, task_resp.text

    # Archive the requirement and verify Agent save-cases rejects it with 409
    assert client.post(f"/api/requirements/{rid}/archive").status_code == 200

    with Session(get_engine()) as session:
        conv = AgentConversation(project_id=str(pid), title="Agent Archived Test")
        session.add(conv)
        session.flush()
        msg_body = (
            "```json\n"
            + json.dumps(
                [
                    {
                        "title": "归档测试点",
                        "cases": [
                            {
                                "case_key": "TC-999",
                                "title": "不应入库",
                                "priority": "P1",
                                "steps": [{"step_no": 1, "action": "执行", "expected": "成功"}],
                            }
                        ],
                    }
                ],
                ensure_ascii=False,
            )
            + "\n```"
        )
        msg = AgentMessage(conversation_id=conv.id, role="assistant", content=msg_body)
        session.add(msg)
        session.commit()
        conv_id = conv.id
        msg_id = msg.id

        try:
            save_message_cases_to_requirement(
                session,
                conv,
                message_id=msg_id,
                target_mode="existing_requirement",
                requirement_id=rid,
            )
            assert False, "Expected AgentDraftError for archived requirement"
        except AgentDraftError as exc:
            assert exc.code == "conflict"

    http_resp = client.post(
        f"/api/agent/conversations/{conv_id}/save-cases",
        params={"project_id": pid},
        json={
            "message_id": msg_id,
            "target_mode": "existing_requirement",
            "requirement_id": rid,
        },
    )
    assert http_resp.status_code == 409, http_resp.text

