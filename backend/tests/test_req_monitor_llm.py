"""Mocked unit & integration tests for AI Requirement Monitor LLM flows (TC-MON-LLM-01..07)."""

from __future__ import annotations

import io
import json
import zipfile

from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import config
from app.db import get_engine, init_db
from app.main import create_app
from app.models.entities import ModelConfig, Requirement
from app.models.req_monitor import MonitorChangeUnit, MonitorDelivery, MonitorReqChangeLink, MonitorReqSnapshot
from app.services.llm import LLMError
from app.services.req_monitor.matcher_and_synthesizer import _call_llm_json, _extract_json, _get_default_model
from app.services.req_monitor.prompts import (
    MATCH_CONFIRM_SYSTEM_PROMPT,
    SYNTHESIZE_DEFECT_SYSTEM_PROMPT,
    SYNTHESIZE_REQUIREMENT_SYSTEM_PROMPT,
)


def _make_manifest_csv(rows: list[tuple[str, str]]) -> bytes:
    lines = ["单号,备注说明"] + [f"{k},{v}" for k, v in rows]
    return "\n".join(lines).encode("utf-8")


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_tc_mon_llm_01_default_model_selection_and_protocol_forwarding(tmp_app_data, monkeypatch):
    monkeypatch.setattr(config, "REQ_MONITOR_DIR", tmp_app_data / "req_monitor")
    init_db()
    engine = get_engine()

    with Session(engine) as session:
        m1 = ModelConfig(
            name="m-chat",
            base_url="https://gw.example.invalid/v1",
            api_key="sk-1",
            model_name="deepseek-v4-chat",
            protocol="chat_completions",
            is_default=False,
        )
        m2 = ModelConfig(
            name="m-resp-default",
            base_url="https://gw.example.invalid/v1",
            api_key="sk-2",
            model_name="deepseek-v4-flash",
            protocol="responses",
            is_default=True,
        )
        m3 = ModelConfig(
            name="m-resp-latest",
            base_url="https://gw.example.invalid/v1",
            api_key="sk-3",
            model_name="gpt-latest",
            protocol="responses",
            is_default=False,
        )
        session.add(m1)
        session.add(m2)
        session.add(m3)
        session.commit()

        picked = _get_default_model(session)
        assert picked is not None
        assert picked.name == "m-resp-default"

        # Clear default flag -> fallback to latest created model (m3)
        m2.is_default = False
        session.add(m2)
        session.commit()
        fallback = _get_default_model(session)
        assert fallback is not None
        assert fallback.name == "m-resp-latest"

    calls: list[dict] = []

    def fake_chat_completion(**kwargs):
        calls.append(kwargs)
        return '{"ok": true}', {}

    monkeypatch.setattr(
        "app.services.req_monitor.matcher_and_synthesizer.chat_completion",
        fake_chat_completion,
    )

    parsed_resp, err_resp = _call_llm_json(m2, "sys", {"k": "v"})
    assert err_resp is None
    assert parsed_resp == {"ok": True}
    assert calls[0]["protocol"] == "responses"
    assert calls[0]["thinking"] is None
    assert calls[0]["max_tokens"] == 4096

    parsed_chat, err_chat = _call_llm_json(m1, "sys", {"k": "v"})
    assert err_chat is None
    assert parsed_chat == {"ok": True}
    assert calls[1]["protocol"] == "chat_completions"
    assert calls[1]["thinking"] is False


def test_tc_mon_llm_02_diff_match_confirm_filters_unrelated_noise(tmp_app_data, monkeypatch):
    monkeypatch.setattr(config, "REQ_MONITOR_DIR", tmp_app_data / "req_monitor")
    client = TestClient(create_app())

    with Session(get_engine()) as session:
        session.add(
            ModelConfig(
                name="default-llm",
                base_url="https://gw.example.invalid/v1",
                api_key="sk-test",
                model_name="mock-model",
                protocol="responses",
                is_default=True,
            )
        )
        session.commit()

    v1_doc = (
        "# 规格说明\n\n"
        "## 1.1 订单风控规则\n"
        "基础限额校验与单日累计交易规则。\n\n"
        "## 1.2 风控审计报表规则\n"
        "每日导出风控触发记录规则明细。\n\n"
        "## 1.3 界面配色规则微调\n"
        "浅色主题边框对比度规则说明。\n"
    ).encode("utf-8")
    v2_doc = (
        "# 规格说明\n\n"
        "## 1.1 订单风控规则\n"
        "升级动态风控规则：支持按账户风险等级设置差异化限额规则并实时拦截。\n\n"
        "## 1.2 风控审计报表规则\n"
        "审计报表规则新增导出风控规则版本号与审核人字段。\n\n"
        "## 1.3 界面配色规则微调\n"
        "深色模式规则调整表格斑马线亮度与字体间距规则参数。\n"
    ).encode("utf-8")

    # V1.0.0 baseline
    z1 = _make_zip({"manifest.csv": _make_manifest_csv([("FIN-101", "订单风控规则")]), "spec.md": v1_doc})
    r1 = client.post(
        "/api/req-monitor/deliveries/upload?wait=true",
        data={"version": "V1.0.0", "skip_jira": "true", "use_llm": "false"},
        files={"file": ("v1.zip", z1, "application/zip")},
    )
    assert r1.status_code == 201
    d1_id = r1.json()["id"]

    def fake_chat_completion(**kwargs):
        sys_prompt = kwargs["messages"][0]["content"]
        payload = json.loads(kwargs["messages"][1]["content"])
        if sys_prompt == MATCH_CONFIRM_SYSTEM_PROMPT:
            judgments = []
            for cand in payload["candidates"]:
                hp = cand["heading_path"]
                if "订单风控" in hp:
                    rel = "IMPLEMENTS"
                elif "审计报表" in hp:
                    rel = "RELATED"
                else:
                    rel = "UNRELATED"
                judgments.append({"change_unit_id": cand["change_unit_id"], "relation": rel, "reason": rel})
            return json.dumps({"keywords": ["风控"], "judgments": judgments}, ensure_ascii=False), {}
        return json.dumps(
            {
                "title": "订单风控规则升级",
                "summary": "升级差异化风控规则",
                "functional_desc": "按风险等级执行实时限额拦截。",
                "acceptance_criteria": ["高风险账户超限被阻断"],
                "test_focus": ["风险等级阈值"],
                "confidence": 0.91,
                "gaps": [],
            },
            ensure_ascii=False,
        ), {}

    monkeypatch.setattr(
        "app.services.req_monitor.matcher_and_synthesizer.chat_completion",
        fake_chat_completion,
    )

    z2 = _make_zip({"manifest.csv": _make_manifest_csv([("FIN-101", "订单风控规则升级")]), "spec.md": v2_doc})
    r2 = client.post(
        "/api/req-monitor/deliveries/upload?wait=true",
        data={
            "version": "V1.1.0",
            "base_delivery_id": str(d1_id),
            "skip_jira": "true",
            "use_llm": "true",
        },
        files={"file": ("v2.zip", z2, "application/zip")},
    )
    assert r2.status_code == 201
    d2_id = r2.json()["id"]

    with Session(get_engine()) as session:
        snap = session.exec(
            select(MonitorReqSnapshot).where(MonitorReqSnapshot.delivery_id == d2_id)
        ).first()
        assert snap is not None
        links = list(
            session.exec(
                select(MonitorReqChangeLink).where(MonitorReqChangeLink.snapshot_id == snap.id)
            ).all()
        )
        linked_unit_ids = {lnk.change_unit_id for lnk in links}
        units = list(
            session.exec(select(MonitorChangeUnit).where(MonitorChangeUnit.delivery_id == d2_id)).all()
        )
        by_heading = {u.heading_path: u for u in units}
        assert any(u.id in linked_unit_ids for h, u in by_heading.items() if "订单风控" in h)
        assert any(u.id in linked_unit_ids for h, u in by_heading.items() if "审计报表" in h)
        color_unit = next(u for h, u in by_heading.items() if "配色" in h)
        assert color_unit.id not in linked_unit_ids
        assert color_unit.is_unclaimed is True


def test_tc_mon_llm_03_feature_synthesis_citation_preservation_and_low_confidence_tag(
    tmp_app_data, monkeypatch
):
    monkeypatch.setattr(config, "REQ_MONITOR_DIR", tmp_app_data / "req_monitor")
    client = TestClient(create_app())

    with Session(get_engine()) as session:
        session.add(
            ModelConfig(
                name="synth-llm",
                base_url="https://gw.example.invalid/v1",
                api_key="sk-test",
                model_name="mock-model",
                protocol="responses",
                is_default=True,
            )
        )
        session.commit()

    def fake_chat_completion(**kwargs):
        assert kwargs["messages"][0]["content"] == SYNTHESIZE_REQUIREMENT_SYSTEM_PROMPT
        payload = json.loads(kwargs["messages"][1]["content"])
        if payload["jira_key"] == "PAY-10":
            return json.dumps(
                {
                    "title": "清算对账导出增强",
                    "summary": "支持T+1日切对账文件生成",
                    "functional_desc": "每日日终生成对账明细文件。",
                    "acceptance_criteria": ["AC1: 文件字段齐全", "AC2: 金额精度为分"],
                    "test_focus": ["TF1: 跨零点日切并发"],
                    "confidence": 1.5,  # Intentionally out of [0, 1] -> clipped to 1.0
                    "gaps": [],
                    # Intentionally omit citations to test deterministic preservation
                },
                ensure_ascii=False,
            ), {}
        return json.dumps(
            {
                "title": "模糊边界灰度需求",
                "summary": "缺少详细规则描述",
                "functional_desc": "需补充灰度比例配置边界。",
                "acceptance_criteria": ["AC: 待产品确认比例上限"],
                "test_focus": ["TF: 灰度开关回滚"],
                "confidence": 0.52,  # Below 0.6 -> auto-tag AI待确认
                "gaps": ["未定义灰度白名单优先级"],
            },
            ensure_ascii=False,
        ), {}

    monkeypatch.setattr(
        "app.services.req_monitor.matcher_and_synthesizer.chat_completion",
        fake_chat_completion,
    )

    doc_bytes = (
        "# 支付模块\n\n"
        "## 1.1 清算对账导出增强\n"
        "支持T+1日切对账文件导出功能。\n\n"
        "## 1.2 模糊边界灰度需求\n"
        "支持白名单开关配置。\n"
    ).encode("utf-8")
    z = _make_zip(
        {
            "manifest.csv": _make_manifest_csv(
                [("PAY-10", "清算对账导出增强"), ("PAY-20", "模糊边界灰度需求")]
            ),
            "spec.md": doc_bytes,
        }
    )
    res = client.post(
        "/api/req-monitor/deliveries/upload?wait=true",
        data={"version": "V1.0.0", "skip_jira": "true", "use_llm": "true"},
        files={"file": ("pay.zip", z, "application/zip")},
    )
    assert res.status_code == 201

    with Session(get_engine()) as session:
        reqs = {
            r.external_key: r
            for r in session.exec(select(Requirement)).all()
            if r.external_key
        }
        high_req = reqs["PAY-10"]
        assert high_req.confidence == 1.0
        assert len(json.loads(high_req.citations_json)) >= 1
        extra_high = json.loads(high_req.extra_json)
        assert extra_high["acceptance_criteria"] == ["AC1: 文件字段齐全", "AC2: 金额精度为分"]
        assert extra_high["test_focus"] == ["TF1: 跨零点日切并发"]

        low_req = reqs["PAY-20"]
        assert low_req.confidence == 0.52
        assert "AI待确认" in json.loads(low_req.focus_tags_json)
        assert json.loads(low_req.gaps_json) == ["未定义灰度白名单优先级"]


def test_tc_mon_llm_04_defect_prompt_routing_and_jira_only_mode(tmp_app_data, monkeypatch):
    monkeypatch.setattr(config, "REQ_MONITOR_DIR", tmp_app_data / "req_monitor")
    client = TestClient(create_app())

    with Session(get_engine()) as session:
        session.add(
            ModelConfig(
                name="defect-llm",
                base_url="https://gw.example.invalid/v1",
                api_key="sk-test",
                model_name="mock-model",
                protocol="responses",
                is_default=True,
            )
        )
        session.commit()

    prompts_used: list[str] = []

    def fake_chat_completion(**kwargs):
        prompts_used.append(kwargs["messages"][0]["content"])
        payload = json.loads(kwargs["messages"][1]["content"])
        return json.dumps(
            {
                "title": f"缺陷分析-{payload['jira_key']}",
                "summary": "问题现象与回归验证要点",
                "functional_desc": "修复边界空值处理。",
                "acceptance_criteria": ["缺陷回归通过"],
                "test_focus": ["空值回归"],
                "confidence": 0.88,
                "gaps": [],
            },
            ensure_ascii=False,
        ), {}

    monkeypatch.setattr(
        "app.services.req_monitor.matcher_and_synthesizer.chat_completion",
        fake_chat_completion,
    )

    doc_bytes = "# 登录模块\n\n## 1.1 登录验证码校验\n验证码错误三次后刷新。\n".encode("utf-8")
    z = _make_zip(
        {
            "manifest.csv": _make_manifest_csv(
                [
                    ("BUG-101", "修复登录验证码校验失效缺陷"),
                    ("BUG-102", "修复夜间批处理空指针偶发异常"),  # Zero doc overlap -> jira_only
                ]
            ),
            "spec.md": doc_bytes,
        }
    )
    res = client.post(
        "/api/req-monitor/deliveries/upload?wait=true",
        data={"version": "V1.0.0", "skip_jira": "true", "use_llm": "true"},
        files={"file": ("bugs.zip", z, "application/zip")},
    )
    assert res.status_code == 201
    assert len(prompts_used) == 2
    assert all(p == SYNTHESIZE_DEFECT_SYSTEM_PROMPT for p in prompts_used)

    with Session(get_engine()) as session:
        snaps = {
            s.jira_key: s
            for s in session.exec(select(MonitorReqSnapshot)).all()
        }
        assert snaps["BUG-102"].evidence_mode == "jira_only"
        reqs = {
            r.external_key: r
            for r in session.exec(select(Requirement)).all()
            if r.external_key
        }
        assert reqs["BUG-101"].requirement_type == "bugfix"
        assert reqs["BUG-102"].requirement_type == "bugfix"
        assert "缺陷" in json.loads(reqs["BUG-101"].focus_tags_json)
        assert "缺陷" in json.loads(reqs["BUG-102"].focus_tags_json)


def test_tc_mon_llm_05_extract_json_wrappers_tolerance():
    assert _extract_json('{"title": "plain"}') == {"title": "plain"}
    assert _extract_json('```json\n{"title": "fenced"}\n```') == {"title": "fenced"}
    assert _extract_json('分析结论如下：\n```\n{"title": "wrapped", "confidence": 0.9}\n```\n以上。') == {
        "title": "wrapped",
        "confidence": 0.9,
    }
    assert _extract_json('非Markdown前后缀 {"title": "inline"} 结束') == {"title": "inline"}
    assert _extract_json("completely invalid text") is None
    assert _extract_json('["array", "not", "dict"]') is None


def test_tc_mon_llm_06_llm_failure_graceful_fallback_and_redacted_audit_log(
    tmp_app_data, monkeypatch
):
    monkeypatch.setattr(config, "REQ_MONITOR_DIR", tmp_app_data / "req_monitor")
    client = TestClient(create_app())

    with Session(get_engine()) as session:
        session.add(
            ModelConfig(
                name="flaky-llm",
                base_url="https://secret-gw.internal/v1",
                api_key="sk-secret",
                model_name="mock-model",
                protocol="responses",
                is_default=True,
            )
        )
        session.commit()

    def flaky_chat_completion(**kwargs):
        payload = json.loads(kwargs["messages"][1]["content"])
        if payload["jira_key"] == "CASE-1":
            raise LLMError("LLM HTTP 502 (https://secret-gw.internal/v1/responses): bad gateway")
        return "抱歉，暂时无法输出 JSON 结构", {}

    monkeypatch.setattr(
        "app.services.req_monitor.matcher_and_synthesizer.chat_completion",
        flaky_chat_completion,
    )

    z = _make_zip(
        {
            "manifest.csv": _make_manifest_csv(
                [("CASE-1", "下单校验"), ("CASE-2", "撤单重算")]
            ),
            "spec.md": "# 交易\n\n## 1.1 下单校验\n校验保证金余额。\n\n## 1.2 撤单重算\n释放冻结资金。\n".encode(
                "utf-8"
            ),
        }
    )
    res = client.post(
        "/api/req-monitor/deliveries/upload?wait=true",
        data={"version": "V1.0.0", "skip_jira": "true", "use_llm": "true"},
        files={"file": ("trade.zip", z, "application/zip")},
    )
    assert res.status_code == 201
    body = res.json()
    assert body["status"] == "DONE"
    logs_text = "\n".join(body["parse_logs"])
    assert "降级" in logs_text
    assert "<gateway>" in logs_text
    assert "secret-gw.internal" not in logs_text


def test_tc_mon_llm_07_resynthesize_enables_llm_and_respects_manual_edits(
    tmp_app_data, monkeypatch
):
    monkeypatch.setattr(config, "REQ_MONITOR_DIR", tmp_app_data / "req_monitor")
    client = TestClient(create_app())

    with Session(get_engine()) as session:
        session.add(
            ModelConfig(
                name="resynth-llm",
                base_url="https://gw.example.invalid/v1",
                api_key="sk-test",
                model_name="mock-model",
                protocol="responses",
                is_default=True,
            )
        )
        session.commit()

    # Step 1: initial upload without LLM
    z = _make_zip(
        {
            "manifest.csv": _make_manifest_csv([("ORD-1", "限价委托校验")]),
            "spec.md": "# 委托\n\n## 1.1 限价委托校验\n价格步长合法性校验。\n".encode("utf-8"),
        }
    )
    up = client.post(
        "/api/req-monitor/deliveries/upload?wait=true",
        data={"version": "V1.0.0", "skip_jira": "true", "use_llm": "false"},
        files={"file": ("ord.zip", z, "application/zip")},
    )
    assert up.status_code == 201
    delivery_id = up.json()["id"]
    assert up.json()["use_llm"] is False

    # Step 2: manually edit Requirement title (locks 'title' in manual_edited_fields)
    with Session(get_engine()) as session:
        snap = session.exec(
            select(MonitorReqSnapshot).where(MonitorReqSnapshot.delivery_id == delivery_id)
        ).first()
        assert snap is not None and snap.platform_req_id is not None
        snap_id = int(snap.id or 0)
        req_id = int(snap.platform_req_id)

    patch_res = client.patch(
        f"/api/requirements/{req_id}",
        json={"title": "人工锁定：限价委托校验"},
    )
    assert patch_res.status_code == 200
    assert "title" in patch_res.json()["manual_edited_fields"]

    # Step 3: resynthesize with use_llm=true
    monkeypatch.setattr(
        "app.services.req_monitor.matcher_and_synthesizer.chat_completion",
        lambda **kwargs: (
            json.dumps(
                {
                    "title": "AI尝试覆盖的标题",
                    "summary": "AI精炼摘要",
                    "functional_desc": "AI重跑生成的完整限价步长校验说明。",
                    "acceptance_criteria": ["非法价格步长返回422"],
                    "test_focus": ["最小变动价位边界"],
                    "confidence": 0.95,
                    "gaps": [],
                },
                ensure_ascii=False,
            ),
            {},
        ),
    )

    re_res = client.post(
        f"/api/req-monitor/deliveries/{delivery_id}/snapshots/{snap_id}/resynthesize",
        params={"use_llm": "true"},
    )
    assert re_res.status_code == 200
    assert re_res.json()["use_llm"] is True

    with Session(get_engine()) as session:
        refreshed = session.get(Requirement, req_id)
        assert refreshed is not None
        assert refreshed.title == "人工锁定：限价委托校验"
        assert refreshed.description == "AI重跑生成的完整限价步长校验说明。"
        assert refreshed.confidence == 0.95
        extra = json.loads(refreshed.extra_json)
        assert extra["acceptance_criteria"] == ["非法价格步长返回422"]
