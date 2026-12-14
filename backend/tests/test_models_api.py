from fastapi.testclient import TestClient

from app.main import create_app


def test_create_model_and_list_masks_key(tmp_app_data):
    client = TestClient(create_app())
    r = client.post(
        "/api/models",
        json={
            "name": "local",
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-abcdefghijkl",
            "model_name": "gpt-test",
            "is_default": True,
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "local"
    assert body["api_key"] == "***ijkl"
    assert "sk-abcd" not in body["api_key"]

    listed = client.get("/api/models").json()
    assert len(listed) >= 1
    match = next(item for item in listed if item["id"] == body["id"])
    assert match["api_key"] == "***ijkl"

    detail = client.get(f"/api/models/{body['id']}")
    assert detail.status_code == 200
    assert detail.json()["api_key"] == "***ijkl"


def test_ping_model_success(tmp_app_data, monkeypatch):
    client = TestClient(create_app())
    created = client.post(
        "/api/models",
        json={
            "name": "ping-model",
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-test-key",
            "model_name": "gpt-test",
        },
    ).json()

    def fake_chat_completion(**kwargs):
        assert kwargs["messages"] == [{"role": "user", "content": "ping"}]
        assert kwargs["api_key"] == "sk-test-key"
        assert kwargs["stream"] is True
        assert kwargs["max_tokens"] == 32
        assert kwargs["max_retries"] == 1
        assert kwargs["thinking"] is None
        return "pong", {"prompt_tokens": 1}

    monkeypatch.setattr("app.api.models_cfg.chat_completion", fake_chat_completion)
    r = client.post(f"/api/models/{created['id']}/ping")
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert r.json()["content"] == "pong"


def test_ping_model_failure(tmp_app_data, monkeypatch):
    from app.services.llm import LLMError

    client = TestClient(create_app())
    created = client.post(
        "/api/models",
        json={
            "name": "bad-model",
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-bad",
            "model_name": "gpt-test",
        },
    ).json()

    def fake_chat_completion(**kwargs):
        raise LLMError("connection refused")

    monkeypatch.setattr("app.api.models_cfg.chat_completion", fake_chat_completion)
    r = client.post(f"/api/models/{created['id']}/ping")
    assert r.status_code == 400
    assert "connection refused" in r.json()["detail"]


def test_build_models_url_normalization():
    from app.services.llm import build_models_url

    assert build_models_url("https://api.example.com") == "https://api.example.com/v1/models"
    assert build_models_url("https://api.example.com/v1/") == "https://api.example.com/v1/models"
    assert (
        build_models_url("https://api.example.com/v1/chat/completions")
        == "https://api.example.com/v1/models"
    )
    assert (
        build_models_url("https://api.example.com/v1/responses")
        == "https://api.example.com/v1/models"
    )
    assert build_models_url("https://ark.example.com/api/v3") == "https://ark.example.com/api/v3/models"
    assert (
        build_models_url("https://gemini.example.com/v1beta/openai")
        == "https://gemini.example.com/v1beta/openai/models"
    )
    assert build_models_url("https://api.example.com/v1/models") == "https://api.example.com/v1/models"


def test_discover_models_formats_and_errors(tmp_app_data, monkeypatch):
    import httpx

    from app.services.llm import list_remote_models

    # 1. Direct list_remote_models via MockTransport: OpenAI data format with slash IDs & dedup
    def openai_handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert str(request.url) == "https://gw.example.com/v1/models"
        assert request.headers.get("Authorization") == "Bearer sk-mock-1"
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "deepseek-ai/DeepSeek-V3", "owned_by": "deepseek"},
                    {"id": "deepseek-ai/DeepSeek-V3", "owned_by": "deepseek"},
                    {"id": "gpt-4o", "owned_by": "openai"},
                ]
            },
        )

    items = list_remote_models(
        base_url="https://gw.example.com",
        api_key="sk-mock-1",
        transport=httpx.MockTransport(openai_handler),
    )
    assert items == [
        {"id": "deepseek-ai/DeepSeek-V3", "owned_by": "deepseek"},
        {"id": "gpt-4o", "owned_by": "openai"},
    ]

    # 2. Alternative {"models": [...]} shape with "models/" prefix fallback
    def models_key_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "models": [
                    {"name": "models/gemini-2.5-flash", "provider": "google"},
                    "qwen-max",
                ]
            },
        )

    alt_items = list_remote_models(
        base_url="https://gemini.example.com/v1beta/openai",
        api_key="sk-mock-2",
        transport=httpx.MockTransport(models_key_handler),
    )
    assert alt_items == [
        {"id": "gemini-2.5-flash", "owned_by": "google"},
        {"id": "qwen-max", "owned_by": ""},
    ]

    # 3. API route /api/models/discover success & failure -> 400
    client = TestClient(create_app())
    monkeypatch.setattr(
        "app.api.models_cfg.list_remote_models",
        lambda **kwargs: [{"id": "deepseek-chat", "owned_by": "deepseek"}],
    )
    ok_resp = client.post(
        "/api/models/discover",
        json={"base_url": "https://api.example.com/v1", "api_key": "sk-ok"},
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json() == {
        "models": [{"id": "deepseek-chat", "owned_by": "deepseek"}],
        "total": 1,
    }

    from app.services.llm import LLMError

    def fail_discover(**kwargs):
        raise LLMError("LLM HTTP 401: invalid api key")

    monkeypatch.setattr("app.api.models_cfg.list_remote_models", fail_discover)
    err_resp = client.post(
        "/api/models/discover",
        json={"base_url": "https://api.example.com/v1", "api_key": "sk-bad"},
    )
    assert err_resp.status_code == 400
    assert "401" in err_resp.json()["detail"]


def test_discover_models_reuses_saved_key_when_editing(tmp_app_data, monkeypatch):
    client = TestClient(create_app())
    created = client.post(
        "/api/models",
        json={
            "name": "saved-gw",
            "base_url": "https://gw.example.com/v1",
            "api_key": "sk-persisted-secret-9999",
            "model_name": "gpt-4o",
        },
    ).json()

    seen = {}

    def fake_list_remote_models(*, base_url: str, api_key: str, **kwargs):
        seen["base_url"] = base_url
        seen["api_key"] = api_key
        return [{"id": "gpt-4o", "owned_by": "openai"}, {"id": "o3-mini", "owned_by": "openai"}]

    monkeypatch.setattr("app.api.models_cfg.list_remote_models", fake_list_remote_models)
    resp = client.post(
        "/api/models/discover",
        json={"model_id": created["id"], "base_url": "https://gw.example.com/v1"},
    )
    assert resp.status_code == 200
    assert seen["api_key"] == "sk-persisted-secret-9999"
    assert resp.json()["total"] == 2


def test_batch_create_models_skip_existing_and_single_default(tmp_app_data):
    client = TestClient(create_app())
    existing = client.post(
        "/api/models",
        json={
            "name": "existing-gpt",
            "base_url": "https://gw.example.com/v1",
            "api_key": "sk-persisted-secret-8888",
            "model_name": "gpt-4o",
            "is_default": True,
        },
    ).json()

    # Reuse source_model_id key, skip existing gpt-4o, import 2 new models with 2 is_default flags -> only first stays default
    resp = client.post(
        "/api/models/batch",
        json={
            "source_model_id": existing["id"],
            "base_url": "https://gw.example.com/v1/",
            "protocol": "responses",
            "skip_existing": True,
            "items": [
                {"name": "gpt-4o", "model_name": "gpt-4o", "is_default": False},
                {"name": "O3 Mini", "model_name": "o3-mini", "is_default": True},
                {"name": "", "model_name": "gpt-4.1", "is_default": True},
            ],
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["skipped"] == ["gpt-4o"]
    assert len(body["created"]) == 2
    assert [m["model_name"] for m in body["created"]] == ["o3-mini", "gpt-4.1"]
    assert [m["name"] for m in body["created"]] == ["O3 Mini", "gpt-4.1"]
    assert all(m["api_key"] == "***8888" for m in body["created"])
    assert body["created"][0]["is_default"] is True
    assert body["created"][1]["is_default"] is False
    assert body["created"][0]["protocol"] == "responses"

    # Global list has exactly one default model
    all_models = client.get("/api/models").json()
    defaults = [m for m in all_models if m["is_default"]]
    assert [m["model_name"] for m in defaults] == ["o3-mini"]


def test_discover_and_batch_require_admin_when_auth_enabled(tmp_app_data, monkeypatch):
    from app import config

    monkeypatch.setattr(config, "AUTH_ENABLED", True)
    origin_headers = {"Origin": "http://testserver"}

    anon = TestClient(create_app())
    assert (
        anon.post(
            "/api/models/discover",
            headers=origin_headers,
            json={"base_url": "https://api.example.com/v1", "api_key": "sk-1"},
        ).status_code
        == 401
    )

    # Bootstrap admin & create normal user
    admin_client = TestClient(create_app())
    setup_res = admin_client.post(
        "/api/auth/setup",
        headers=origin_headers,
        json={"username": "adm", "display_name": "Admin", "password": "CaseGen-Admin1!"},
    )
    assert setup_res.status_code == 200
    create_user_res = admin_client.post(
        "/api/users",
        headers=origin_headers,
        json={"username": "normal", "display_name": "User", "password": "CaseGen-User1!", "role": "user"},
    )
    assert create_user_res.status_code in (200, 201)

    user_client = TestClient(create_app())
    login_res = user_client.post(
        "/api/auth/login",
        headers=origin_headers,
        json={"username": "normal", "password": "CaseGen-User1!"},
    )
    assert login_res.status_code == 200

    assert (
        user_client.post(
            "/api/models/discover",
            headers=origin_headers,
            json={"base_url": "https://api.example.com/v1", "api_key": "sk-1"},
        ).status_code
        == 403
    )
    assert (
        user_client.post(
            "/api/models/batch",
            headers=origin_headers,
            json={
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-1",
                "items": [{"model_name": "gpt-4o"}],
            },
        ).status_code
        == 403
    )

    monkeypatch.setattr(
        "app.api.models_cfg.list_remote_models",
        lambda **kwargs: [{"id": "gpt-4o", "owned_by": "openai"}],
    )
    assert (
        admin_client.post(
            "/api/models/discover",
            headers=origin_headers,
            json={"base_url": "https://api.example.com/v1", "api_key": "sk-1"},
        ).status_code
        == 200
    )
    assert (
        admin_client.post(
            "/api/models/batch",
            headers=origin_headers,
            json={
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-1",
                "items": [{"model_name": "gpt-4o"}],
            },
        ).status_code
        == 200
    )
