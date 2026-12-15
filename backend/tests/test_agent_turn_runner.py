# Tests for the agent turn runner's delta/commentary publication timing.

import json
import pytest
from sqlmodel import Session, select

from app.db import get_engine, init_db
from app.models.agent_config import AgentConfig
from app.models.entities import AgentConversation, AgentMessage, Project
from app.models.external_wiki import ProjectKnowledgeSource
from app.services import agent_gateway, agent_turn
from app.services.agent_gateway import AgentEvent
from app.services.agent_stream import AgentStreamBroker
from app.services.retrieval_scope import CHAT_SCOPE_FILE


@pytest.fixture
def runner_broker(tmp_app_data, monkeypatch):
    init_db()
    broker = AgentStreamBroker()
    monkeypatch.setattr(agent_turn, "agent_stream", broker)
    return broker


def _seed_conversation(conversation_id: str) -> None:
    with Session(get_engine()) as session:
        session.add(
            AgentConversation(
                id=conversation_id,
                project_id="1",
                title="测试会话",
                dsh_session_id="sess-test",
                status="busy",
            )
        )
        session.add(
            AgentMessage(
                conversation_id=conversation_id,
                role="user",
                content="你好",
            )
        )
        session.commit()


def _monkeypatch_stream(monkeypatch, events):
    def _stream_prompt(session_id, prompt, *, model=None, should_stop=None, stats=None, transport=None):
        for event in events:
            yield event

    monkeypatch.setattr(agent_turn.agent_gateway, "stream_prompt", _stream_prompt)


def _events_after(broker, conversation_id):
    poll = broker.poll_after(conversation_id, 0)
    assert poll.kind == "events", poll
    return list(poll.events)


def _assistant_messages(conversation_id):
    with Session(get_engine()) as session:
        return list(
            session.exec(
                select(AgentMessage)
                .where(AgentMessage.conversation_id == conversation_id)
                .where(AgentMessage.role == "assistant")
            ).all()
        )


def test_commentary_before_tool_is_not_published_as_answer(runner_broker, monkeypatch):
    conversation_id = "conv-tool"
    _seed_conversation(conversation_id)
    _monkeypatch_stream(
        monkeypatch,
        [
            AgentEvent(kind="connected", session_id="sess-test"),
            AgentEvent(kind="reasoning", text="think"),
            AgentEvent(kind="delta", text="commentary"),
            AgentEvent(kind="tool_call", text=""),
            AgentEvent(kind="delta", text="final"),
            AgentEvent(kind="completed"),
        ],
    )

    result = agent_turn.run_turn(conversation_id)

    assert result["outcome"] == "completed"
    assert result["text"] == "final"

    events = _events_after(runner_broker, conversation_id)
    deltas = [event for event in events if event.event == "delta"]
    assert [event.payload["delta"] for event in deltas] == ["final"]

    reasoning = [event for event in events if event.event == "reasoning"]
    assert any(event.payload["delta"] == "think" for event in reasoning)
    commentary_events = [
        event for event in reasoning if "commentary" in event.payload.get("delta", "")
    ]
    assert len(commentary_events) == 1

    # The final answer delta is published only after commentary is folded into
    # the reasoning stream, so the live bubble never shows commentary.
    assert deltas[0].sequence > commentary_events[0].sequence

    snapshot = runner_broker.snapshot(conversation_id)
    assert snapshot is not None
    assert snapshot["text"] == "final"
    assert "think" in snapshot["reasoning"]
    assert "commentary" in snapshot["reasoning"]

    messages = _assistant_messages(conversation_id)
    assert len(messages) == 1
    assert messages[0].content == "final"
    assert "think" in messages[0].reasoning
    assert "commentary" in messages[0].reasoning


def test_answer_without_tool_stays_out_of_reasoning(runner_broker, monkeypatch):
    conversation_id = "conv-plain"
    _seed_conversation(conversation_id)
    _monkeypatch_stream(
        monkeypatch,
        [
            AgentEvent(kind="connected", session_id="sess-test"),
            AgentEvent(kind="reasoning", text="think"),
            AgentEvent(kind="delta", text="answer"),
            AgentEvent(kind="completed"),
        ],
    )

    result = agent_turn.run_turn(conversation_id)

    assert result["outcome"] == "completed"
    assert result["text"] == "answer"

    events = _events_after(runner_broker, conversation_id)
    deltas = [event for event in events if event.event == "delta"]
    assert [event.payload["delta"] for event in deltas] == ["answer"]

    snapshot = runner_broker.snapshot(conversation_id)
    assert snapshot is not None
    assert snapshot["text"] == "answer"
    assert snapshot["reasoning"] == "think"

    messages = _assistant_messages(conversation_id)
    assert len(messages) == 1
    assert messages[0].content == "answer"
    assert messages[0].reasoning == "think"


def test_attachment_prompt_contains_path_but_not_parsed_body(runner_broker, monkeypatch):
    conversation_id = "0123456789abcdef0123456789abcdef"
    with Session(get_engine()) as session:
        session.add(AgentConversation(id=conversation_id, project_id="1", title="附件", status="busy", dsh_session_id="sess-test"))
        session.add(AgentMessage(
            conversation_id=conversation_id,
            role="user",
            content="",
            attachments_json=json.dumps([{
                "id": "abcdef0123456789abcdef0123456789",
                "conversation_id": conversation_id,
                "project_id": "1",
                "filename": "需求.md",
                "size": 12,
                "content_type": "text/markdown",
                "char_count": 18,
                "original_path": "attachments/0123456789abcdef0123456789abcdef/abcdef0123456789abcdef0123456789/original.md",
                "parsed_path": "attachments/0123456789abcdef0123456789abcdef/abcdef0123456789abcdef0123456789/parsed.txt",
                "created_at": "2026-01-01T00:00:00+00:00",
            }], ensure_ascii=False),
        ))
        session.commit()

    captured = {}
    def fake_stream(session_id, prompt, **kwargs):
        captured["prompt"] = prompt
        yield AgentEvent(kind="connected", session_id="sess-test")
        yield AgentEvent(kind="completed")

    monkeypatch.setattr(agent_turn.agent_gateway, "stream_prompt", fake_stream)
    result = agent_turn.run_turn(conversation_id)
    assert result["outcome"] == "completed"
    assert "[本轮附件]" in captured["prompt"]
    assert "attachments/0123456789abcdef0123456789abcdef/abcdef0123456789abcdef0123456789/parsed.txt" in captured["prompt"]
    assert "UNIQUE_ATTACHMENT_BODY" not in captured["prompt"]


def test_agent_turn_syncs_project_mcp_scope_and_injects_prompt(runner_broker, monkeypatch):
    weknora_kb = "11111111-1111-4111-8111-111111111111"
    django_pid = "22222222-2222-4222-8222-222222222222"
    conversation_id = "conv-mcp-scope"

    with Session(get_engine()) as session:
        project = Project(name="核心交易", slug="core-trade", description="")
        session.add(project)
        session.commit()
        session.refresh(project)
        project_id = int(project.id)

        session.add(
            AgentConfig(
                project_id=project_id,
                module_key="case_generation",
                name="交易场景 Agent",
                system_prompt="优先检查订单状态。",
            )
        )
        session.add(
            ProjectKnowledgeSource(
                project_id=project_id,
                provider_type="weknora",
                name="交易规则库",
                base_url="http://127.0.0.1:8080",
                enabled=True,
                priority=1,
                config_json=json.dumps(
                    {
                        "external_project_id": weknora_kb,
                        "external_project_name": "交易核心",
                        "mcp_server_name": "weknora_prod",
                    }
                ),
            )
        )
        session.add(
            ProjectKnowledgeSource(
                project_id=project_id,
                provider_type="llm_wiki_django",
                name="架构文档库",
                base_url="http://127.0.0.1:8091",
                enabled=True,
                priority=2,
                config_json=json.dumps(
                    {
                        "external_project_id": django_pid,
                        "external_project_name": "系统架构",
                    }
                ),
            )
        )
        session.add(
            AgentConversation(
                id=conversation_id,
                project_id=str(project_id),
                title="知识库对话",
                dsh_session_id="sess-mcp",
                status="busy",
            )
        )
        session.add(
            AgentMessage(
                conversation_id=conversation_id,
                role="user",
                content="请帮我设计性能测试点",
            )
        )
        session.commit()

    captured = {}

    def fake_stream(session_id, prompt, **kwargs):
        captured["prompt"] = prompt
        yield AgentEvent(kind="connected", session_id=session_id)
        yield AgentEvent(kind="delta", text="已参考知识库完成拆解")
        yield AgentEvent(kind="completed")

    monkeypatch.setattr(agent_turn.agent_gateway, "stream_prompt", fake_stream)
    result = agent_turn.run_turn(conversation_id)
    assert result["outcome"] == "completed"

    ws_dir = agent_gateway.project_workspace_dir(project_id)
    scope_file = ws_dir / CHAT_SCOPE_FILE
    assert scope_file.is_file()
    scope_payload = json.loads(scope_file.read_text(encoding="utf-8"))
    assert scope_payload["version"] == 1
    assert scope_payload["project_id"] == str(project_id)
    assert scope_payload["sources"] == [
        {
            "provider_type": "weknora",
            "external_project_id": weknora_kb,
            "mcp_server_name": "weknora_prod",
        },
        {
            "provider_type": "llm_wiki_django",
            "external_project_id": django_pid,
            "mcp_server_name": "casegen_wiki",
        },
    ]

    assert captured["prompt"].count("优先检查订单状态。") == 1
    assert "[当前项目外部知识库范围]" in captured["prompt"]
    assert "mcp__weknora_prod__search_knowledge" in captured["prompt"]
    assert weknora_kb in captured["prompt"]
    assert "mcp__casegen_wiki__wiki_search" in captured["prompt"]
    assert django_pid in captured["prompt"]

    # Disable all sources and verify next turn revokes scope file & drops prompt block.
    with Session(get_engine()) as session:
        for src in session.exec(
            select(ProjectKnowledgeSource).where(ProjectKnowledgeSource.project_id == project_id)
        ).all():
            src.enabled = False
            session.add(src)
        conv = session.get(AgentConversation, conversation_id)
        conv.status = "busy"
        session.add(conv)
        session.add(
            AgentMessage(
                conversation_id=conversation_id,
                role="user",
                content="继续下一轮",
            )
        )
        session.commit()

    result2 = agent_turn.run_turn(conversation_id)
    assert result2["outcome"] == "completed"
    scope_payload2 = json.loads(scope_file.read_text(encoding="utf-8"))
    assert scope_payload2["sources"] == []
    assert captured["prompt"].count("优先检查订单状态。") == 1
    assert "[当前项目外部知识库范围]" not in captured["prompt"]


def test_agent_turn_skips_conflicting_mcp_server_name(runner_broker, monkeypatch):
    weknora_kb = "11111111-1111-4111-8111-111111111111"
    django_pid = "22222222-2222-4222-8222-222222222222"
    conversation_id = "conv-mcp-conflict"

    with Session(get_engine()) as session:
        project = Project(name="冲突测试", slug="conflict-test", description="")
        session.add(project)
        session.commit()
        session.refresh(project)
        project_id = int(project.id)

        session.add(
            ProjectKnowledgeSource(
                project_id=project_id,
                provider_type="weknora",
                name="主源",
                base_url="http://127.0.0.1:8080",
                enabled=True,
                priority=1,
                config_json=json.dumps({"external_project_id": weknora_kb, "mcp_server_name": "shared_srv"}),
            )
        )
        session.add(
            ProjectKnowledgeSource(
                project_id=project_id,
                provider_type="llm_wiki_django",
                name="冲突源",
                base_url="http://127.0.0.1:8091",
                enabled=True,
                priority=2,
                config_json=json.dumps({"external_project_id": django_pid, "mcp_server_name": "shared_srv"}),
            )
        )
        session.add(
            AgentConversation(
                id=conversation_id,
                project_id=str(project_id),
                title="冲突对话",
                dsh_session_id="sess-conflict",
                status="busy",
            )
        )
        session.add(AgentMessage(conversation_id=conversation_id, role="user", content="测试"))
        session.commit()

    _monkeypatch_stream(
        monkeypatch,
        [AgentEvent(kind="connected", session_id="sess-conflict"), AgentEvent(kind="delta", text="ok"), AgentEvent(kind="completed")],
    )
    result = agent_turn.run_turn(conversation_id)
    assert result["outcome"] == "completed"

    scope_file = agent_gateway.project_workspace_dir(project_id) / CHAT_SCOPE_FILE
    scope_payload = json.loads(scope_file.read_text(encoding="utf-8"))
    assert len(scope_payload["sources"]) == 1
    assert scope_payload["sources"][0]["provider_type"] == "weknora"
