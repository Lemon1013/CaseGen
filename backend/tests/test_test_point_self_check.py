import json

import pytest
from sqlmodel import Session, select

from app import config
from app.db import get_engine
from app.models.entities import TaskEvent
from app.services.task_pipeline import LLMError, run_generate_test_points
from app.services.test_points import current_points, point_citation_ids


def _point(title, **fields):
    return {
        "title": title, "verification_goal": f"核对{title}的处理",
        "dimension": "positive", "priority": "P0", "citation_ids": ["[E1]"],
        **fields,
    }


PASS_ONE = json.dumps([
    _point("活动订单", stable_key="TP-009"),
    _point("外围校验", stable_key="TP-005"),
    _point("冻结状态", stable_key="TP-010"),
], ensure_ascii=False)


def _run(session, task, responses):
    seen = []
    outputs = iter(responses)

    def chat(**kwargs):
        seen.append(kwargs["messages"])
        output = next(outputs)
        if isinstance(output, Exception):
            raise output
        return output

    result = run_generate_test_points(session, task.id, chat_fn=chat)
    assert result.status == "awaiting_test_point_confirmation"
    return current_points(session, task.id), seen


@pytest.mark.parametrize(
    ("enabled", "granularity", "evidence"),
    [(False, "standard", True), (True, "compact", True), (True, "standard", False)],
)
def test_self_check_skipped_when_disabled_compact_or_missing_evidence(
    multipass_task, monkeypatch, enabled, granularity, evidence,
):
    if enabled:
        monkeypatch.setattr(config, "ENABLE_TEST_POINT_SELF_CHECK", True)
    else:
        assert config.ENABLE_TEST_POINT_SELF_CHECK is False
    with Session(get_engine()) as session:
        task, _, _ = multipass_task(
            session, status="generating_test_points", granularity=granularity, with_evidence=evidence,
        )
        points, seen = _run(session, task, [PASS_ONE])
        assert len(seen) == 1
        assert [point.stable_key for point in points] == ["TP-009", "TP-005", "TP-010"]


def test_self_check_merges_and_renumbers_valid_patches(multipass_task, monkeypatch):
    monkeypatch.setattr(config, "ENABLE_TEST_POINT_SELF_CHECK", True)
    monkeypatch.setattr(config, "TEST_POINT_SELF_CHECK_MAX_ADDED", 2)
    patch = {
        "rule_inventory": ["状态：活动、冻结、终态"],
        "drop_keys": ["TP-005", "TP-019"],
        "refine": [
            {"stable_key": "TP-009", **_point("活动订单撤回", dimension="boundary", priority="P2",
                                           citation_ids=["[E1]", "[E999]"])},
            {"stable_key": "TP-010", "title": "", "priority": "P9", "dimension": "invalid",
             "citation_ids": ["E999"]},
        ],
        "add": [
            _point("  活动订单撤回  "),
            _point("空目标", verification_goal=" "),
            _point("订单终态", citation_ids=["[E1]", "999"]),
            _point("超时回退", citation_ids=["[E999]"]),
            _point("超出新增上限"),
        ],
    }
    with Session(get_engine()) as session:
        task, _, citation_id = multipass_task(session, status="generating_test_points", granularity="detailed")
        points, seen = _run(session, task, [PASS_ONE, json.dumps(patch)])
        assert len(seen) == 2
        prompt = seen[1][1]["content"]
        assert '"citation_ids": ["E1"]' in prompt
        assert "撤回细则" in prompt and "人工确认约束" in prompt
        assert [point.title for point in points] == ["活动订单撤回", "冻结状态", "订单终态", "超时回退"]
        assert [point.stable_key for point in points] == [f"TP-{index:03d}" for index in range(1, 5)]
        assert [point.sort_order for point in points] == list(range(4))
        assert [(p.dimension, p.priority) for p in points[:2]] == [("boundary", "P2"), ("positive", "P0")]
        assert [point_citation_ids(session, p.id) for p in points] == [[citation_id]] * 3 + [[]]


@pytest.mark.parametrize("drop_keys", [["TP-009", "TP-005"], ["TP-009", "TP-005", "TP-010"]])
def test_self_check_blocks_excessive_deletion(multipass_task, monkeypatch, drop_keys):
    monkeypatch.setattr(config, "ENABLE_TEST_POINT_SELF_CHECK", True)
    with Session(get_engine()) as session:
        task, _, _ = multipass_task(session, status="generating_test_points")
        points, _ = _run(session, task, [PASS_ONE, json.dumps({"drop_keys": drop_keys})])
        assert [point.title for point in points] == ["活动订单", "外围校验", "冻结状态"]
        event = session.exec(select(TaskEvent).where(TaskEvent.message == "测试点自检完成")).one()
        assert json.loads(event.detail_json)["drop_blocked"] is True


@pytest.mark.parametrize("response", [LLMError("timeout"), "invalid JSON", "[1]", '{"add": 5}'])
def test_self_check_errors_keep_first_pass(multipass_task, monkeypatch, response):
    monkeypatch.setattr(config, "ENABLE_TEST_POINT_SELF_CHECK", True)
    with Session(get_engine()) as session:
        task, _, citation_id = multipass_task(session, status="generating_test_points")
        points, seen = _run(session, task, [PASS_ONE, response])
        assert len(seen) == 2
        assert [p.stable_key for p in points] == ["TP-009", "TP-005", "TP-010"]
        assert all(point_citation_ids(session, point.id) == [citation_id] for point in points)
        assert any("skipped_error" in (e.detail_json or "") for e in session.exec(select(TaskEvent)).all())


def test_self_check_does_not_run_on_fallback_point(multipass_task, monkeypatch):
    monkeypatch.setattr(config, "ENABLE_TEST_POINT_SELF_CHECK", True)
    with Session(get_engine()) as session:
        task, _, _ = multipass_task(session, status="generating_test_points")
        points, seen = _run(session, task, ["invalid", "still invalid"])
        assert len(seen) == 2
        assert [point.stable_key for point in points] == ["TP-001"]
        assert points[0].title.startswith("验证需求")
