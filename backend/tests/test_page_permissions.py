"""REQ-NAV-002 / REQ-NAV-003 ordinary role settings and enforcement."""

import secrets

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app import config
from app.db import get_engine
from app.main import create_app
from app.models.entities import SystemSetting

URL = "/api/auth/page-permissions"
PAGES = ["req-monitor", "versions", "requirements", "agent", "tasks", "cases", "prompts"]


@pytest.fixture
def accounts(tmp_app_data, monkeypatch):
    monkeypatch.setattr(config, "AUTH_ENABLED", True)
    monkeypatch.setattr(config, "ALLOW_REGISTRATION", True)
    app = create_app()
    clients = []
    for action, username in [("setup", "manager"), ("register", "member"), ("register", "second")]:
        client = TestClient(app, headers={"Origin": "http://testserver"})
        result = client.post(
            f"/api/auth/{action}",
            json={"username": username, "display_name": username, "password": "Aa1!" + secrets.token_hex(10)},
        )
        assert result.status_code == (200 if action == "setup" else 201)
        clients.append(client)
    return clients


def test_admin_only_and_validation(accounts):
    admin, member, _ = accounts
    assert TestClient(admin.app).get(URL).status_code == 401
    assert member.get(URL).status_code == 403
    assert member.put(URL, json={"enabled": []}).status_code == 403
    for data in ({}, {"enabled": ["users"]}, {"enabled": ["cases", "cases"]},
                 {"enabled": "tasks"}, {"enabled": [], "role": "admin"}):
        assert admin.put(URL, json=data).status_code == 422
    assert admin.get(URL).json() == {"enabled": PAGES}


def test_role_changes_apply_to_existing_sessions_and_subpaths(accounts):
    admin, member, second = accounts
    assert member.get("/api/auth/bootstrap").json()["user"]["page_permissions"] == PAGES
    assert admin.put(URL, json={"enabled": ["prompts"]}).json() == {"enabled": ["prompts"]}
    for client in (member, second):
        assert client.get("/api/auth/me").json()["page_permissions"] == ["prompts"]
        assert client.get("/api/prompts").status_code == 200
        assert client.get("/api/tasks/1/events?project_id=1").status_code == 403
        assert client.post("/api/agent/conversations", json={}).status_code == 403
    assert admin.put(URL, json={"enabled": []}).status_code == 200
    for page in PAGES:
        assert member.get(f"/api/{page}").status_code == 403
    assert member.get("/api/auth/session").json()["user"]["page_permissions"] == []
    assert admin.get("/api/prompts").status_code == 200
    assert admin.get(URL).json() == {"enabled": []}
    assert admin.put(URL, json={"enabled": PAGES}).status_code == 200
    assert second.get("/api/prompts").status_code == 200
    assert second.get("/api/users").status_code == 403


def test_bad_setting_fails_closed_and_can_be_repaired(accounts):
    admin, member, _ = accounts
    with Session(get_engine()) as session:
        session.add(SystemSetting(key="user_page_permissions", value="invalid"))
        session.commit()
    assert member.get("/api/prompts").status_code == 403
    assert admin.put(URL, json={"enabled": ["tasks"]}).status_code == 200
    assert member.get("/api/requirements").status_code == 403
    # Shared parser reaches project validation when task creation is enabled.
    assert member.post("/api/requirements/import-doc").status_code == 422
