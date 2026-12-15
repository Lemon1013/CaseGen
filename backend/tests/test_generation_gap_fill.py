import json

import pytest
from sqlmodel import Session, select

from app import config
from app.db import get_engine
from app.models.entities import CaseDraft, DraftTestPointLink, GenerationTask, TaskEvent
from app.services.case_management import split_case_draft
from app.services.pipeline.generation import run_point_by_point_generation
from app.services.task_pipeline import LLMError, finalize_task
from app.services.task_stream import task_stream


def _case(key, title, point="TP-001", citation="[E2]", priority="P0"):
    return (
        f"## {key} {title}\n"
        + (f"- 优先级：{priority}\n" if priority else "")
        + f"- 关联测试点：{point}\n- 规则引用：{citation}\n- 验证目标：核对撤回结果"
    )


MAIN = _case("TC-001-01", "活动订单撤回")
GAP = _case("TS-002", "活动订单撤回时序")


@pytest.mark.parametrize(
    ("enabled", "granularity", "has_evidence", "count"),
    [(False, "standard", True, 1), (True, "compact", True, 1), (True, "standard", False, 1),
     (True, "standard", True, 2), (True, "detailed", True, 2)],
)
def test_gap_fill_triggers_and_finalizes(
    multipass_task, monkeypatch, enabled, granularity, has_evidence, count,
):
    if enabled:
        monkeypatch.setattr(config, "ENABLE_GENERATION_GAP_FILL", True)
    else:
        assert config.ENABLE_GENERATION_GAP_FILL is False
    messages_seen = []
    deltas = []
    monkeypatch.setattr(task_stream, "delta", lambda _, delta: deltas.append(delta))

    def chat(**kwargs):
        messages_seen.append(kwargs["messages"])
        return MAIN if len(messages_seen) == 1 else GAP

    with Session(get_engine()) as session:
        task, requirement, _ = multipass_task(
            session, status="generating", confirmed_points=True,
            granularity=granularity, with_evidence=has_evidence,
        )
        result = run_point_by_point_generation(
            session, task, requirement, stream_task_id=task.id, chat_fn=chat, supplemental_text="人工说明",
        )
        assert result.status == "generated"
        assert len(messages_seen) == count
        draft = session.exec(select(CaseDraft)).one()
        assert draft.content_md.startswith(MAIN)
        keys = {link.case_key for link in session.exec(select(DraftTestPointLink)).all()}
        if count == 2:
            gap_prompt = messages_seen[1][1]["content"]
            assert "[E2] 撤回细则" in gap_prompt and "[E1]" not in gap_prompt
            assert "TC-001-01 [TP-001]" in gap_prompt and "人工说明" in gap_prompt
            assert keys == {"TC-001-01", "TC-GAP-01"}
            assert deltas == [MAIN, "\n\n" + draft.content_md.split("\n\n", 1)[1]]
            assert "## TC-GAP-01 活动订单撤回时序" in draft.content_md
        else:
            assert keys == {"TC-001-01"}
            assert draft.content_md == MAIN
        assert finalize_task(session, task.id).status == "finalized"


@pytest.mark.parametrize(
    ("response", "expected_status", "dropped"),
    [
        (" ```\nNO_GAP\n``` ", "no_gap", {}),
        ("NO_GAP\n说明", "no_gap", {}),
        ("无场景标题\n- 优先级：P0", "all_dropped", {"missing_heading": 1}),
        (
            "\n\n".join([
                _case("TC-2", "未知测试点", point="TP-999"),
                _case("TC-3", "未确认引用", citation="[E1]"),
                _case("TC-4", "未知引用") + "\n- 规则引用：[E999]",
                _case("TC-5", "没有优先级", priority=""),
                _case("TC-6", "错误优先级", priority="P9"),
            ]),
            "all_dropped", {"invalid_test_points": 1, "invalid_citations": 2, "invalid_priority": 2},
        ),
        (LLMError("gateway unavailable"), "skipped_error", {}),
    ],
)
def test_gap_fill_keeps_primary_result_for_empty_invalid_or_failed_output(
    multipass_task, monkeypatch, response, expected_status, dropped,
):
    monkeypatch.setattr(config, "ENABLE_GENERATION_GAP_FILL", True)
    outputs = iter([MAIN, response])

    def chat(**_):
        raw = next(outputs)
        if isinstance(raw, Exception):
            raise raw
        return raw

    with Session(get_engine()) as session:
        task, requirement, _ = multipass_task(session, status="generating", confirmed_points=True)
        result = run_point_by_point_generation(session, task, requirement, stream_task_id=task.id, chat_fn=chat)
        assert result.status == "generated"
        assert session.exec(select(CaseDraft)).one().content_md == MAIN
        details = [
            json.loads(event.detail_json) for event in session.exec(select(TaskEvent)).all()
            if event.detail_json and "gap_fill_status" in event.detail_json
        ]
        assert len(details) == 1
        assert details[0]["gap_fill_status"] == expected_status
        assert details[0]["gap_fill_dropped"] == dropped


def test_gap_fill_limit_and_collision(multipass_task, monkeypatch):
    monkeypatch.setattr(config, "ENABLE_GENERATION_GAP_FILL", True)
    monkeypatch.setattr(config, "GENERATION_GAP_FILL_MAX_CASES", 2)
    outputs = iter([
        _case("TC-GAP-01", "已有编号"),
        "\n\n".join(_case(f"TC-temp-{index}", f"增补场景 {index}") for index in range(5)),
    ])
    with Session(get_engine()) as session:
        task, requirement, _ = multipass_task(session, status="generating", confirmed_points=True)
        run_point_by_point_generation(session, task, requirement, stream_task_id=task.id, chat_fn=lambda **_: next(outputs))
        sections = split_case_draft(session.exec(select(CaseDraft)).one().content_md)
        assert [section["case_key"] for section in sections] == ["TC-GAP-01", "TC-GAP-02", "TC-GAP-03"]


@pytest.mark.parametrize("stop_on_call", [1, 2])
def test_stopping_generation_discards_gap_fill_and_draft(multipass_task, monkeypatch, stop_on_call):
    monkeypatch.setattr(config, "ENABLE_GENERATION_GAP_FILL", True)
    calls = 0
    with Session(get_engine()) as session:
        task, requirement, _ = multipass_task(session, status="generating", confirmed_points=True)
        task_id = task.id

        def chat(**_):
            nonlocal calls
            calls += 1
            if calls == stop_on_call:
                with Session(get_engine()) as stop_session:
                    stopped = stop_session.get(GenerationTask, task_id)
                    stopped.status = "failed"
                    stopped.error_message = "已手动停止"
                    stop_session.commit()
            return MAIN if calls == 1 else GAP

        result = run_point_by_point_generation(session, task, requirement, stream_task_id=task_id, chat_fn=chat)
        assert calls == stop_on_call
        assert result.status == "failed" and result.error_message == "已手动停止"
        assert not session.exec(select(CaseDraft)).all()
