"""End-to-end verification script testing CaseGen <-> Mock WPS IM over real HTTP.

Spins up an isolated temporary CaseGen instance (so it never mutates your real data/meta/app.db)
pointing at the live Mock WPS OpenAPI server (default http://127.0.0.1:9099), and executes 7 E2E
checkpoints over real TCP/HTTP:
  1. Create global WPS IM channel & run POST /api/im-channels/{id}/test -> verifies /oauth2/token
  2. Configure project member roster (2 auto-invite + 1 excluded)
  3. Enable project MonitorConfig IM notifications
  4. Upload real delivery zip -> verifies group creation, member invite, Stage 1 & Stage 2 messages
  5. Manual resend (/im-notify) -> verifies chat_id reuse (no duplicate group)
  6. Fault injection (Mock WPS 503) -> verifies non-blocking pipeline DONE + /im-notify recovery
  7. Phase 2 callback (/api/im/callbacks/wps) -> verifies 401 bad sig, challenge, inbound & dedupe
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _make_zip(version: str, extra_text: str = "") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            f"产品说明书_{version}.md",
            f"# {version} 版本需求说明书\n\n## 1. 核心功能\n\n- REQ-201 订单撮合支持限价撤单与风控校验。{extra_text}\n",
        )
    return buf.getvalue()


def main() -> int:
    mock_url = os.getenv("MOCK_WPS_URL", "http://127.0.0.1:9099").rstrip("/")
    results: list[tuple[str, bool, str]] = []

    def record(name: str, ok: bool, detail: str) -> None:
        results.append((name, ok, detail))
        mark = "PASS" if ok else "FAIL"
        print(f"[{mark}] {name}: {detail}")

    # Reset Mock WPS server state over real HTTP
    with httpx.Client(timeout=10.0, trust_env=False) as http:
        r_reset = http.post(f"{mock_url}/debug/reset")
        r_reset.raise_for_status()

    # Run isolated CaseGen FastAPI app (temp SQLite & data dir) while talking to REAL Mock WPS HTTP!
    with tempfile.TemporaryDirectory(prefix="casegen_wps_e2e_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        os.environ["APP_DATA_DIR"] = str(tmp_path / "data")
        os.environ["CASEGEN_AUTH_ENABLED"] = "false"

        from fastapi.testclient import TestClient
        from app import config
        from app.db import reset_engine
        from app.main import create_app
        from app.services.im.wps import clear_wps_token_cache

        config.DATA_DIR = tmp_path / "data"
        config.RAW_DIR = config.DATA_DIR / "raw" / "sources"
        config.META_DIR = config.DATA_DIR / "meta"
        config.DB_PATH = config.META_DIR / "app.db"
        config.REQ_MONITOR_DIR = config.DATA_DIR / "req_monitor"
        config.AUTH_ENABLED = False
        reset_engine()
        clear_wps_token_cache()

        app = create_app()
        with TestClient(app) as client, httpx.Client(timeout=10.0, trust_env=False) as http:
            # Step 1: Create WPS channel & live test connection
            cb_secret = "wps-e2e-hmac-secret"
            r_ch = client.post(
                "/api/im-channels",
                json={
                    "name": "本机 Mock WPS 机器人",
                    "provider": "wps",
                    "base_url": mock_url,
                    "app_id": "casegen-e2e-app",
                    "app_secret": "casegen-e2e-secret",
                    "callback_secret": cb_secret,
                    "public_base_url": "http://127.0.0.1:5051",
                    "is_enabled": True,
                    "is_default": True,
                },
            )
            assert r_ch.status_code == 201, r_ch.text
            ch = r_ch.json()
            r_test = client.post(f"/api/im-channels/{ch['id']}/test")
            test_ok = r_test.status_code == 200 and r_test.json().get("ok") is True
            secret_masked = ("casegen-e2e-secret" not in r_ch.text) and ch["has_app_secret"]
            record(
                "1. IM 通道创建与实时连通性测试",
                test_ok and secret_masked,
                f"test={r_test.json().get('message')}, masked={secret_masked}",
            )

            # Step 2: Create project & member roster
            proj = client.post("/api/projects", json={"name": "撮合验证项目", "slug": "e2e-wps"}).json()
            pid = proj["id"]
            client.post(
                f"/api/projects/{pid}/members",
                json={"name": "张产品", "role": "pm", "im_user_id": "wps_pm_01", "auto_invite_to_group": True},
            )
            client.post(
                f"/api/projects/{pid}/members",
                json={"name": "李测试", "role": "qa", "im_user_id": "wps_qa_02", "auto_invite_to_group": True},
            )
            client.post(
                f"/api/projects/{pid}/members",
                json={"name": "王旁听", "role": "dev", "im_user_id": "wps_dev_03", "auto_invite_to_group": False},
            )
            members = client.get(f"/api/projects/{pid}/members").json()
            record(
                "2. 项目人员拉群名单配置",
                len(members) == 3,
                f"共配置 {len(members)} 人（2 人开启自动拉群，1 人关闭）",
            )

            # Step 3: Enable project IM monitor config
            r_cfg = client.put(
                f"/api/req-monitor/config?project_id={pid}",
                json={
                    "im_notify_enabled": True,
                    "im_channel_id": ch["id"],
                    "im_group_name_template": "[{project_name}] {version} 需求分析群",
                    "im_notify_on_manual_upload": True,
                },
            )
            record(
                "3. 项目需求监控 IM 通知开关配置",
                r_cfg.status_code == 200 and r_cfg.json()["im_notify_enabled"] is True,
                f"template={r_cfg.json().get('im_group_name_template')}",
            )

            # Step 4: Upload delivery V1.0.0 -> verify real HTTP calls to Mock WPS
            r_up = client.post(
                f"/api/req-monitor/deliveries/upload?project_id={pid}&wait=true",
                data={"version": "V1.0.0", "skip_jira": "true", "use_llm": "false"},
                files={"file": ("release_V1.0.0.zip", _make_zip("V1.0.0"), "application/zip")},
            )
            assert r_up.status_code == 201, r_up.text
            d1 = r_up.json()
            state1 = http.get(f"{mock_url}/debug/state").json()
            chat1 = client.get(f"/api/req-monitor/deliveries/{d1['id']}/im-chat?project_id={pid}").json()
            expected_link = f"http://127.0.0.1:5051/versions/{d1['platform_version_id']}?project_id={pid}"
            step4_ok = (
                d1["status"] == "DONE"
                and len(state1["chats"]) == 1
                and state1["chats"][0]["name"] == "[撮合验证项目] V1.0.0 需求分析群"
                and state1["chats"][0]["members"] == ["wps_pm_01", "wps_qa_02"]
                and len(state1["messages"]) == 2
                and "收到新版本交付" in state1["messages"][0]["text"]
                and "需求分析完成" in state1["messages"][1]["text"]
                and expected_link in state1["messages"][1]["text"]
                and chat1["status"] == "active"
            )
            record(
                "4. 收到版本自动建群拉人 + 两段式通知（含分析链接）",
                step4_ok,
                f"chat_id={chat1['chat_id']}, members={state1['chats'][0]['members']}, msgs={len(state1['messages'])}, link_ok={expected_link in state1['messages'][1]['text']}",
            )

            # Step 5: Manual resend -> reuses same chat_id (no duplicate group)
            r_resend = client.post(
                f"/api/req-monitor/deliveries/{d1['id']}/im-notify?project_id={pid}",
                json={"stage": "completed", "force": True},
            )
            state2 = http.get(f"{mock_url}/debug/state").json()
            step5_ok = (
                r_resend.status_code == 200
                and r_resend.json()["ok"] is True
                and len(state2["chats"]) == 1
                and len(state2["messages"]) == 3
            )
            record(
                "5. 手动补发群通知与幂等复用群聊",
                step5_ok,
                f"chats={len(state2['chats'])} (未重复建群), total_msgs={len(state2['messages'])}",
            )

            # Step 6: Simulate WPS 503 outage -> pipeline non-blocking DONE + recovery via /im-notify
            http.post(f"{mock_url}/debug/simulate-error", json={"fail": True, "status_code": 503})
            r_up2 = client.post(
                f"/api/req-monitor/deliveries/upload?project_id={pid}&wait=true",
                data={"version": "V1.1.0", "skip_jira": "true", "use_llm": "false"},
                files={"file": ("release_V1.1.0.zip", _make_zip("V1.1.0", " 新增熔断检查。"), "application/zip")},
            )
            d2 = r_up2.json()
            chat2_fail = client.get(f"/api/req-monitor/deliveries/{d2['id']}/im-chat?project_id={pid}").json()
            http.post(f"{mock_url}/debug/simulate-error", json={"fail": False})
            r_recover = client.post(
                f"/api/req-monitor/deliveries/{d2['id']}/im-notify?project_id={pid}",
                json={"stage": "auto", "force": True},
            )
            step6_ok = (
                d2["status"] == "DONE"
                and chat2_fail["status"] == "failed"
                and r_recover.status_code == 200
                and r_recover.json()["ok"] is True
                and r_recover.json()["chat"]["status"] == "active"
            )
            record(
                "6. WPS 故障非阻塞降级与恢复补发",
                step6_ok,
                f"delivery={d2['status']}, fail_status={chat2_fail['status']}, recovered_chat={r_recover.json()['chat']['chat_id']}",
            )

            # Step 7: Phase 2 WPS Inbound Callback (401 invalid sig, challenge, inbound + dedupe)
            def _sign(raw: bytes) -> str:
                return "sha256=" + hmac.new(cb_secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()

            ch_bytes = json.dumps({"challenge": "e2e-ok"}).encode("utf-8")
            r_bad_sig = client.post(
                "/api/im/callbacks/wps",
                content=ch_bytes,
                headers={"content-type": "application/json", "x-wps-signature": "sha256=bad"},
            )
            r_challenge = client.post(
                "/api/im/callbacks/wps",
                content=ch_bytes,
                headers={"content-type": "application/json", "x-wps-signature": _sign(ch_bytes)},
            )
            inbound_payload = {
                "event_type": "im.message.receive",
                "event": {
                    "sender": {"user_id": "wps_pm_01", "name": "张产品"},
                    "message": {
                        "chat_id": chat1["chat_id"],
                        "message_id": "ext_e2e_msg_1",
                        "content": {"text": "@需求助手 REQ-201 补充：单日撤单上限 500 笔"},
                        "mentions": [{"id": "bot"}],
                    },
                },
            }
            in_bytes = json.dumps(inbound_payload).encode("utf-8")
            r_in1 = client.post(
                "/api/im/callbacks/wps",
                content=in_bytes,
                headers={"content-type": "application/json", "x-wps-signature": _sign(in_bytes)},
            )
            r_in2 = client.post(
                "/api/im/callbacks/wps",
                content=in_bytes,
                headers={"content-type": "application/json", "x-wps-signature": _sign(in_bytes)},
            )
            step7_ok = (
                r_bad_sig.status_code == 401
                and r_challenge.status_code == 200
                and r_challenge.json() == {"challenge": "e2e-ok"}
                and r_in1.json().get("recorded") is True
                and r_in2.json().get("recorded") is False
                and r_in2.json().get("reason") == "duplicate"
            )
            record(
                "7. Phase 2 回调验签、握手与群聊消息幂等落库",
                step7_ok,
                f"bad_sig={r_bad_sig.status_code}, challenge={r_challenge.json()}, in1={r_in1.json().get('recorded')}, dup={r_in2.json().get('reason')}",
            )
        reset_engine()

    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print(f"\n=== E2E SUMMARY: {passed}/{total} PASSED ===")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
