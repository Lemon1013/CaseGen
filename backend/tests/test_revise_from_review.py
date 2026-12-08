import json

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.db import get_engine
from app.main import create_app
from app.models.entities import CaseDraft, DraftTestPointLink, GenerationTask, Project, PromptTemplate, ReviewResult
from app.services.case_management import split_case_draft
from app.services.task_jobs import recover_generation_jobs
from app.services.task_pipeline import finalize_task
from app.services.task_state import InvalidTransition, transition


def _case(key, title, point="TP-001", citation="[E2]", priority="P1"):
    return f"## {key} {title}\n- 优先级：{priority}\n- 关联测试点：{point}\n- 规则引用：{citation}"


TARGET = _case("TC-001", "活动订单撤回")
PRESERVED = _case("TC-REV-01", "冻结订单\t保持原状").replace("\n", "\r\n")
BASE = "# 草稿导言 \t\r\n\r\n" + TARGET + " \t\r\n\r\n\n" + PRESERVED + "\r\n \t\r\n"
UPDATED = _case("TC-001", "活动订单撤回后不可再确认")


def _reviewed(
    session, multipass_task, *, issues=None, missing=None, base=BASE, confirmed_points=True,
):
    task, _, _ = multipass_task(session, status="reviewed", confirmed_points=confirmed_points)
    draft = CaseDraft(task_id=task.id, content_md=base, version=1)
    session.add(draft)
    session.flush()
    review = ReviewResult(
        task_id=task.id, draft_id=draft.id, score=65, verdict="revise",
        payload_json=json.dumps({
            "issues": issues if issues is not None else [
                "[严重]核对tc-001的预期结果", "[建议] TC-REV-01 调整格式",
            ],
            "missing_scenarios": missing if missing is not None else [],
        }),
    )
    session.add(review)
    session.commit()
    return task.id, review.id


def _mock_review_chat(monkeypatch, outputs, *, background=False):
    seen = []
    responses = iter(outputs)

    def chat(**kwargs):
        seen.append(kwargs["messages"])
        return next(responses)

    path = "app.services.task_pipeline" if background else "app.api.tasks"
    monkeypatch.setattr(path + "._REVISE_CHAT_FN", chat)
    return seen


def test_revising_status_transitions():
    for initial in ("reviewed", "failed"):
        assert transition(initial, "revising") == "revising"
    for terminal in ("generated", "failed"):
        assert transition("revising", terminal) == terminal
    with pytest.raises(InvalidTransition):
        transition("finalized", "revising")


def test_targeted_revision_preserves_every_untargeted_byte(multipass_task, monkeypatch):
    client = TestClient(create_app())
    with Session(get_engine()) as session:
        task_id, review_id = _reviewed(session, multipass_task)
    seen = _mock_review_chat(monkeypatch, [UPDATED + "\n\n" + _case("TC-REV-01", "禁止修改的场景")])
    result = client.post(f"/api/tasks/{task_id}/revise-from-review?wait=true", json={})
    assert result.status_code == 200 and result.json()["status"] == "generated", result.text
    assert len(seen) == 1
    user_prompt = seen[0][1]["content"]
    assert "核对tc-001的预期结果" in user_prompt
    assert "冻结订单" not in user_prompt
    assert "人工确认约束" in user_prompt
    with Session(get_engine()) as session:
        drafts = session.exec(select(CaseDraft).order_by(CaseDraft.version)).all()
        assert drafts[0].content_md.encode() == BASE.encode()
        assert drafts[1].content_md.encode() == BASE.replace(TARGET, UPDATED).encode()
        assert drafts[1].prompt_version_ref == f"revise:review#{review_id}:from_v1"


@pytest.mark.parametrize("mixed", [False, True])
def test_completion_checks_citations_test_points_and_collision(multipass_task, monkeypatch, mixed):
    client = TestClient(create_app())
    missing = ["缺少终态订单撤回分支"]
    with Session(get_engine()) as session:
        task_id, review_id = _reviewed(session, multipass_task, missing=missing)
    addition = "\n\n".join([
        _case("TC-100", "未知测试点", point="TP-X"),
        _case("TC-101", "未选择的引用", citation="[E1]"),
        _case("TC-102", "错误优先级", priority="P3"),
        _case("TS-103", "终态订单撤回"),
    ])
    seen = _mock_review_chat(monkeypatch, ([UPDATED] if mixed else []) + [addition], background=True)
    response = client.post(f"/api/tasks/{task_id}/revise-from-review", json={
        "review_id": review_id, "selected_issue_indices": [0] if mixed else [],
    })
    assert response.status_code == 200 and response.json()["status"] == "revising", response.text
    assert client.get(f"/api/tasks/{task_id}").json()["status"] == "generated"
    assert len(seen) == (2 if mixed else 1)
    assert missing[0] in seen[-1][1]["content"]
    if mixed:
        assert "活动订单撤回后不可再确认" in seen[-1][1]["content"]
    with Session(get_engine()) as session:
        old, new = session.exec(select(CaseDraft).order_by(CaseDraft.version)).all()
        assert (old.version, new.version) == (1, 2)
        assert old.content_md == BASE
        expected = BASE.replace(TARGET, UPDATED) if mixed else BASE
        assert new.content_md == expected + "\n\n" + _case("TC-REV-02", "终态订单撤回")
        assert session.get(ReviewResult, review_id).draft_id == old.id
        assert [item["case_key"] for item in split_case_draft(new.content_md)] == [
            "TC-001", "TC-REV-01", "TC-REV-02",
        ]
        links = session.exec(select(DraftTestPointLink).where(DraftTestPointLink.draft_id == new.id)).all()
        assert {link.case_key for link in links} == {"TC-001", "TC-REV-01", "TC-REV-02"}
        assert finalize_task(session, task_id, draft_id=new.id).status == "finalized"


@pytest.mark.parametrize("legacy", [False, True])
def test_global_issues_and_instruction_only_complete_without_rewriting(multipass_task, monkeypatch, legacy):
    client = TestClient(create_app())
    with Session(get_engine()) as session:
        base = "旧版场景正文" if legacy else BASE
        task_id, _ = _reviewed(
            session, multipass_task, base=base, confirmed_points=not legacy,
            issues=["[建议] 请补齐 TC-NOT-FOUND 情况"],
        )
    scenario = _case("TC-NEW", "跨状态撤回", citation="[REQ]")
    if legacy:
        scenario = scenario.replace("- 关联测试点：TP-001\n", "")
    seen = _mock_review_chat(monkeypatch, [scenario])
    response = client.post(f"/api/tasks/{task_id}/revise-from-review?wait=true", json={
        "extra_instruction": "关注订单状态", **({"selected_issue_indices": []} if legacy else {}),
    })
    assert response.status_code == 200 and response.json()["status"] == "generated", response.text
    assert "关注订单状态" in seen[0][1]["content"]
    if not legacy:
        assert "TC-NOT-FOUND" in seen[0][1]["content"]
    with Session(get_engine()) as session:
        new = session.exec(select(CaseDraft).where(CaseDraft.version == 2)).one()
        assert base in new.content_md
        expected_key = "TC-REV-01" if legacy else "TC-REV-02"
        assert f"## {expected_key}" in new.content_md
        assert len(split_case_draft(new.content_md)) == (2 if legacy else 3)


@pytest.mark.parametrize("selection", [
    {"selected_issue_indices": [], "selected_missing_indices": [], "extra_instruction": " "},
    {"selected_issue_indices": [-1]},
    {"selected_issue_indices": [2]},
    {"selected_missing_indices": [0]},
    {"review_id": 999},
])
def test_revise_rejects_invalid_requests(multipass_task, selection):
    client = TestClient(create_app())
    with Session(get_engine()) as session:
        task_id, _ = _reviewed(session, multipass_task)
    response = client.post(f"/api/tasks/{task_id}/revise-from-review?wait=true", json=selection)
    assert response.status_code == 400, response.text
    assert client.get(f"/api/tasks/{task_id}").json()["status"] == "reviewed"


@pytest.mark.parametrize("invalid", [TARGET, _case("TC-001", "未知关联", point="TP-X"), "没有标准标题"])
def test_zero_effective_change_keeps_draft_and_allows_retry(multipass_task, monkeypatch, invalid):
    client = TestClient(create_app())
    with Session(get_engine()) as session:
        task_id, review_id = _reviewed(session, multipass_task)
    _mock_review_chat(monkeypatch, [invalid, UPDATED])
    endpoint = f"/api/tasks/{task_id}/revise-from-review?wait=true"
    failed = client.post(endpoint, json={}).json()
    assert failed["status"] == "failed"
    assert failed["latest_draft_version"] == 1 and failed["latest_review"]["id"] == review_id
    assert "原草稿已保留" in failed["error_message"]
    assert client.post(endpoint, json={}).json()["latest_draft_version"] == 2


def test_recovery_fails_interrupted_revision_without_replaying(multipass_task):
    with Session(get_engine()) as session:
        task_id, review_id = _reviewed(session, multipass_task)
        task = session.get(GenerationTask, task_id)
        task.status = "revising"
        session.commit()
    assert task_id not in recover_generation_jobs()
    with Session(get_engine()) as session:
        task = session.get(GenerationTask, task_id)
        assert task.status == "failed"
        assert "服务重启导致定向修订中断" in task.error_message
        assert session.get(ReviewResult, review_id) and session.exec(select(CaseDraft)).one().version == 1


def test_revision_respects_private_prompt_and_project_scope(multipass_task, monkeypatch):
    from test_prompt_permissions import _create_user_and_login, _origin, _setup_auth_env

    admin, project_id = _setup_auth_env(monkeypatch)
    owner, owner_id = _create_user_and_login("revision_owner", project_id)
    with Session(get_engine()) as session:
        task_id, _ = _reviewed(session, multipass_task)
        prompt = PromptTemplate(
            name="private revision", type="generate", content="Private revision format",
            visibility="private", owner_user_id=owner_id,
        )
        other = Project(name="Other revision project", slug="other-revision")
        session.add_all([prompt, other])
        session.flush()
        session.get(GenerationTask, task_id).prompt_template_id = prompt.id
        session.commit()
        other_id = other.id
    seen = _mock_review_chat(monkeypatch, [UPDATED])
    endpoint = f"/api/tasks/{task_id}/revise-from-review"
    forbidden = admin.post(endpoint, params={"wait": "true"}, headers=_origin(), json={})
    assert forbidden.status_code == 403 and not seen
    wrong_project = admin.post(endpoint, params={"project_id": other_id}, headers=_origin(), json={})
    assert wrong_project.status_code == 404 and not seen
    accepted = owner.post(endpoint, params={"wait": "true"}, headers=_origin(), json={})
    assert accepted.status_code == 200 and accepted.json()["status"] == "generated", accepted.text
    assert "Private revision format" in seen[0][0]["content"]
