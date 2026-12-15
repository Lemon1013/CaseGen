"""Unit & integration tests for WPS IM Bot, Project Members, Pipeline Hooks, and Callback Skeleton (REQ-IM-001 ~ 006)."""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import config
from app.db import get_engine, init_db
from app.main import create_app
from app.models.entities import Project
from app.models.im import ImChannel, MonitorImChat, MonitorImMessage
from app.services.im import base as im_base
from app.services.im.base import CreateGroupResult, ImError, SendMessageResult
from app.services.im.wps import WpsImProvider


def _make_delivery_zip(version: str = "V1.0.0") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            f"产品说明书_{version}.md",
            f"# {version} 版本说明\n\n## 1. 核心需求\n\n- REQ-101 订单撮合支持限价撤单与异常回滚。\n",
        )
    return buf.getvalue()


@pytest.fixture
def im_client(tmp_app_data, monkeypatch):
    monkeypatch.setattr(config, "AUTH_ENABLED", False)
    app = create_app()
    with TestClient(app) as client:
        yield client


def test_migration_0010_idempotent(tmp_app_data):
    init_db()
    init_db()
    with Session(get_engine()) as session:
        assert list(session.exec(select(ImChannel)).all()) == []
        assert list(session.exec(select(MonitorImChat)).all()) == []


def test_im_channels_crud_secret_masking_and_mock_test(im_client, monkeypatch):
    # Create channel
    r = im_client.post(
        "/api/im-channels",
        json={
            "name": "WPS 主机器人",
            "provider": "wps",
            "base_url": "https://openapi.wps.test",
            "app_id": "app-001",
            "app_secret": "super-secret-token",
            "callback_secret": "cb-secret-123",
            "public_base_url": "https://casegen.company.test",
            "is_enabled": True,
            "is_default": True,
        },
    )
    assert r.status_code == 201, r.text
    ch = r.json()
    assert ch["has_app_secret"] is True
    assert ch["has_callback_secret"] is True
    assert "super-secret-token" not in r.text
    assert "cb-secret-123" not in r.text
    assert ch["callback_endpoint"] == "/api/im/callbacks/wps"

    # Unsupported provider rejected with 422
    r_bad = im_client.post(
        "/api/im-channels",
        json={"name": "WeCom", "provider": "wecom"},
    )
    assert r_bad.status_code == 422

    # Mock WPS token endpoint for /test
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"access_token": "tok-abc", "expires_in": 3600})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        "app.api.im.get_im_provider",
        lambda row: WpsImProvider(channel=row, transport=transport),
    )
    r_test = im_client.post(f"/api/im-channels/{ch['id']}/test")
    assert r_test.status_code == 200
    assert r_test.json()["ok"] is True

    # Update keeping secret blank preserves has_app_secret
    r_upd = im_client.put(
        f"/api/im-channels/{ch['id']}",
        json={"name": "WPS 机器人（已改名）", "app_secret": ""},
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["name"] == "WPS 机器人（已改名）"
    assert r_upd.json()["has_app_secret"] is True

    # Delete channel
    r_del = im_client.delete(f"/api/im-channels/{ch['id']}")
    assert r_del.status_code == 204
    assert im_client.get("/api/im-channels").json() == []


def test_project_members_crud_and_project_isolation(im_client):
    p1 = im_client.post("/api/projects", json={"name": "Alpha", "slug": "alpha"}).json()
    p2 = im_client.post("/api/projects", json={"name": "Beta", "slug": "beta"}).json()

    m1 = im_client.post(
        f"/api/projects/{p1['id']}/members",
        json={
            "name": "张三",
            "role": "pm",
            "im_provider": "wps",
            "im_user_id": "wps_u_1",
            "im_account": "zhangsan@corp.test",
            "auto_invite_to_group": True,
        },
    )
    assert m1.status_code == 201, m1.text
    member = m1.json()
    assert member["project_id"] == p1["id"]

    # Cross-project update/delete rejected with 404
    assert (
        im_client.put(
            f"/api/projects/{p2['id']}/members/{member['id']}",
            json={"name": "篡改"},
        ).status_code
        == 404
    )
    assert im_client.delete(f"/api/projects/{p2['id']}/members/{member['id']}").status_code == 404

    # Same-project update & list
    upd = im_client.put(
        f"/api/projects/{p1['id']}/members/{member['id']}",
        json={"auto_invite_to_group": False},
    )
    assert upd.status_code == 200
    assert upd.json()["auto_invite_to_group"] is False
    assert len(im_client.get(f"/api/projects/{p1['id']}/members").json()) == 1
    assert len(im_client.get(f"/api/projects/{p2['id']}/members").json()) == 0

    assert im_client.delete(f"/api/projects/{p1['id']}/members/{member['id']}").status_code == 204


def test_pipeline_creates_group_sends_two_stage_notices_and_reuses_chat(im_client, monkeypatch):
    proj = im_client.post("/api/projects", json={"name": "核心交易", "slug": "core-trade"}).json()
    pid = proj["id"]

    # Configure global WPS channel
    ch = im_client.post(
        "/api/im-channels",
        json={
            "name": "WPS Bot",
            "provider": "wps",
            "base_url": "https://openapi.wps.test",
            "app_id": "app-1",
            "app_secret": "sec-1",
            "public_base_url": "https://casegen.internal.test",
            "is_enabled": True,
            "is_default": True,
        },
    ).json()

    # Add two members: one auto-invite, one excluded
    im_client.post(
        f"/api/projects/{pid}/members",
        json={"name": "王测试", "role": "qa", "im_user_id": "u_qa_1", "auto_invite_to_group": True},
    )
    im_client.post(
        f"/api/projects/{pid}/members",
        json={"name": "李旁听", "role": "dev", "im_user_id": "u_dev_2", "auto_invite_to_group": False},
    )

    # Enable IM notifications (including manual upload for test)
    cfg_res = im_client.put(
        f"/api/req-monitor/config?project_id={pid}",
        json={
            "im_notify_enabled": True,
            "im_channel_id": ch["id"],
            "im_group_name_template": "[{project_name}] {version} 需求分析群",
            "im_notify_on_manual_upload": True,
        },
    )
    assert cfg_res.status_code == 200
    assert cfg_res.json()["im_notify_enabled"] is True

    # Fake WPS provider recording calls
    created_groups: list[tuple[str, list[str]]] = []
    sent_messages: list[dict] = []

    class FakeWpsProvider:
        provider_name = "wps"

        def __init__(self, *, channel, transport=None):
            self.channel = channel

        def create_group(self, *, name, member_ids, description=""):
            created_groups.append((name, list(member_ids)))
            return CreateGroupResult(
                chat_id="wps_chat_v100",
                chat_name=name,
                invited_member_ids=list(member_ids),
            )

        def send_message(self, *, chat_id, title, content_md, links=()):
            sent_messages.append(
                {"chat_id": chat_id, "title": title, "content_md": content_md, "links": list(links)}
            )
            return SendMessageResult(external_msg_id=f"msg_{len(sent_messages)}")

    monkeypatch.setattr(
        "app.services.im.notifier.get_im_provider",
        lambda channel: FakeWpsProvider(channel=channel),
    )

    # Upload delivery synchronously (skip_jira=true, use_llm=false for deterministic offline run)
    r_up = im_client.post(
        f"/api/req-monitor/deliveries/upload?project_id={pid}&wait=true",
        data={"version": "V1.0.0", "skip_jira": "true", "use_llm": "false"},
        files={"file": ("release_V1.0.0.zip", _make_delivery_zip("V1.0.0"), "application/zip")},
    )
    assert r_up.status_code == 201, r_up.text
    delivery = r_up.json()
    assert delivery["status"] == "DONE"

    # Exactly 1 group created inviting only auto_invite_to_group=True members
    assert len(created_groups) == 1
    assert created_groups[0][0] == "[核心交易] V1.0.0 需求分析群"
    assert created_groups[0][1] == ["u_qa_1"]

    # Two messages sent: received + analysis_ready with clickable URL
    assert len(sent_messages) == 2
    assert "收到新版本交付" in sent_messages[0]["title"]
    assert "需求分析完成" in sent_messages[1]["title"]
    expected_url = f"https://casegen.internal.test/versions/{delivery['platform_version_id']}?project_id={pid}"
    assert expected_url in sent_messages[1]["content_md"]

    # Inspect /im-chat endpoint
    r_chat = im_client.get(f"/api/req-monitor/deliveries/{delivery['id']}/im-chat?project_id={pid}")
    assert r_chat.status_code == 200
    chat = r_chat.json()
    assert chat["chat_id"] == "wps_chat_v100"
    assert chat["status"] == "active"
    assert chat["invited_members"] == ["u_qa_1"]
    assert len(chat["messages"]) == 2

    # Manual resend reuses the same chat_id (no duplicate group creation)
    r_resend = im_client.post(
        f"/api/req-monitor/deliveries/{delivery['id']}/im-notify?project_id={pid}",
        json={"stage": "completed", "force": True},
    )
    assert r_resend.status_code == 200
    assert r_resend.json()["ok"] is True
    assert len(created_groups) == 1
    assert len(sent_messages) == 3


def test_im_failure_is_non_blocking_and_recoverable_via_manual_notify(im_client, monkeypatch):
    proj = im_client.post("/api/projects", json={"name": "容错测试", "slug": "resilient"}).json()
    pid = proj["id"]

    im_client.post(
        "/api/im-channels",
        json={
            "name": "WPS Bot",
            "provider": "wps",
            "base_url": "https://openapi.wps.internal",
            "app_id": "a",
            "app_secret": "s",
            "is_enabled": True,
            "is_default": True,
        },
    )
    im_client.put(
        f"/api/req-monitor/config?project_id={pid}",
        json={"im_notify_enabled": True, "im_notify_on_manual_upload": True},
    )

    state = {"fail": True}

    class FlakyProvider:
        def create_group(self, *, name, member_ids, description=""):
            if state["fail"]:
                raise ImError("Connect timeout to https://openapi.wps.internal/v7/chats")
            return CreateGroupResult(chat_id="recovered_chat", chat_name=name, invited_member_ids=[])

        def send_message(self, *, chat_id, title, content_md, links=()):
            return SendMessageResult(external_msg_id="m_recovered")

    monkeypatch.setattr("app.services.im.notifier.get_im_provider", lambda ch: FlakyProvider())

    r_up = im_client.post(
        f"/api/req-monitor/deliveries/upload?project_id={pid}&wait=true",
        data={"version": "V2.0.0", "skip_jira": "true", "use_llm": "false"},
        files={"file": ("v2.zip", _make_delivery_zip("V2.0.0"), "application/zip")},
    )
    assert r_up.status_code == 201
    delivery = r_up.json()
    # Main pipeline MUST succeed despite IM failure
    assert delivery["status"] == "DONE"

    chat = im_client.get(f"/api/req-monitor/deliveries/{delivery['id']}/im-chat?project_id={pid}").json()
    assert chat["status"] == "failed"
    assert "https://openapi.wps.internal" not in (chat["last_error"] or "")
    assert "<im-gateway>" in (chat["last_error"] or "")

    # Recover via manual notify
    state["fail"] = False
    r_fix = im_client.post(
        f"/api/req-monitor/deliveries/{delivery['id']}/im-notify?project_id={pid}",
        json={"stage": "auto", "force": True},
    )
    assert r_fix.status_code == 200
    assert r_fix.json()["ok"] is True
    assert r_fix.json()["chat"]["status"] == "active"
    assert r_fix.json()["chat"]["chat_id"] == "recovered_chat"


def test_im_callback_challenge_signature_and_idempotent_inbound(im_client):
    proj = im_client.post("/api/projects", json={"name": "回调项目", "slug": "cb-proj"}).json()
    pid = proj["id"]
    secret = "wps-webhook-hmac-key"

    ch = im_client.post(
        "/api/im-channels",
        json={
            "name": "WPS Callback Bot",
            "provider": "wps",
            "base_url": "https://openapi.wps.test",
            "app_id": "a",
            "app_secret": "s",
            "callback_secret": secret,
            "is_enabled": True,
            "is_default": True,
        },
    ).json()

    # Seed a delivery + active chat row directly
    r_up = im_client.post(
        f"/api/req-monitor/deliveries/upload?project_id={pid}&wait=true",
        data={"version": "V3.0.0", "skip_jira": "true", "use_llm": "false"},
        files={"file": ("v3.zip", _make_delivery_zip("V3.0.0"), "application/zip")},
    )
    delivery_id = r_up.json()["id"]
    with Session(get_engine()) as session:
        session.add(
            MonitorImChat(
                delivery_id=delivery_id,
                project_id=pid,
                version="V3.0.0",
                channel_id=ch["id"],
                provider="wps",
                chat_id="wps_chat_cb_1",
                chat_name="[回调项目] V3.0.0 需求分析群",
                status="active",
            )
        )
        session.commit()

    def _sign(body_bytes: bytes) -> str:
        return "sha256=" + hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()

    # 1. Invalid signature -> 401
    bad_body = json.dumps({"challenge": "ping-123"}).encode("utf-8")
    assert (
        im_client.post(
            "/api/im/callbacks/wps",
            content=bad_body,
            headers={"content-type": "application/json", "x-wps-signature": "sha256=deadbeef"},
        ).status_code
        == 401
    )

    # 2. Valid challenge handshake
    r_ch = im_client.post(
        "/api/im/callbacks/wps",
        content=bad_body,
        headers={"content-type": "application/json", "x-wps-signature": _sign(bad_body)},
    )
    assert r_ch.status_code == 200
    assert r_ch.json() == {"challenge": "ping-123"}

    # 3. Valid inbound group message recorded as pending for Phase 2 Agent
    msg_payload = {
        "event_type": "im.message.receive",
        "event": {
            "sender": {"user_id": "u_pm_1", "name": "陈产品"},
            "message": {
                "chat_id": "wps_chat_cb_1",
                "message_id": "ext_msg_9001",
                "content": {"text": "@需求助手 REQ-101 补充：撤单超时阈值改为 30 秒"},
                "mentions": [{"id": "bot"}],
            },
        },
    }
    msg_bytes = json.dumps(msg_payload).encode("utf-8")
    r_in1 = im_client.post(
        "/api/im/callbacks/wps",
        content=msg_bytes,
        headers={"content-type": "application/json", "x-wps-signature": _sign(msg_bytes)},
    )
    assert r_in1.status_code == 200
    assert r_in1.json()["recorded"] is True

    # 4. Duplicate delivery is idempotently ignored
    r_in2 = im_client.post(
        "/api/im/callbacks/wps",
        content=msg_bytes,
        headers={"content-type": "application/json", "x-wps-signature": _sign(msg_bytes)},
    )
    assert r_in2.status_code == 200
    assert r_in2.json()["recorded"] is False
    assert r_in2.json()["reason"] == "duplicate"

    # Verify DB record
    with Session(get_engine()) as session:
        msgs = list(session.exec(select(MonitorImMessage)).all())
        assert len(msgs) == 1
        assert msgs[0].direction == "inbound"
        assert msgs[0].agent_status == "pending"
        assert msgs[0].mentioned_bot is True
        assert "30 秒" in msgs[0].content
