from fastapi.testclient import TestClient
import json

from app.config import settings
from app.main import create_app
from app.web_automator import MockWebAutomator


def test_healthz_ok():
    app = create_app(web_client=MockWebAutomator())
    with TestClient(app) as client:
        response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_models_require_auth():
    app = create_app(web_client=MockWebAutomator())
    with TestClient(app) as client:
        response = client.get("/v1/models")
    assert response.status_code == 401


def test_chat_completion_success():
    mock = MockWebAutomator(fixed_answer="网页返回内容")
    app = create_app(web_client=mock)

    with TestClient(app) as client:
        response = client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {settings.api_key}"},
            json={
                "model": "chatgpt-web",
                "messages": [{"role": "user", "content": "你好"}],
                "stream": False,
            },
        )

    data = response.json()
    assert response.status_code == 200
    assert data["choices"][0]["message"]["content"] == "网页返回内容"
    assert mock.calls


def test_chat_completion_timeout_returns_504():
    class TimeoutMockWebAutomator:
        def startup_auth_check(self) -> None:
            return None

        def ask(self, prompt: str) -> str:
            raise TimeoutError("timeout")

        def close(self) -> None:
            return None

    app = create_app(web_client=TimeoutMockWebAutomator())
    with TestClient(app) as client:
        response = client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {settings.api_key}"},
            json={
                "model": "chatgpt-web",
                "messages": [{"role": "user", "content": "你好"}],
                "stream": False,
            },
        )
    assert response.status_code == 504


def test_chat_completion_dedupe_reuses_recent_answer():
    class CountingMockWebAutomator:
        def __init__(self):
            self.calls = 0

        def startup_auth_check(self) -> None:
            return None

        def ask(self, prompt: str) -> str:
            self.calls += 1
            return f"answer-{self.calls}"

        def close(self) -> None:
            return None

    automator = CountingMockWebAutomator()
    app = create_app(web_client=automator)
    with TestClient(app) as client:
        payload = {
            "model": "chatgpt-web",
            "messages": [{"role": "user", "content": "重复请求"}],
            "stream": False,
        }
        headers = {"Authorization": f"Bearer {settings.api_key}"}
        first = client.post("/v1/chat/completions", headers=headers, json=payload)
        second = client.post("/v1/chat/completions", headers=headers, json=payload)

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["choices"][0]["message"]["content"] == "answer-1"
    assert second.json()["choices"][0]["message"]["content"] == "answer-1"
    assert automator.calls == 1


def test_chat_completion_options_preflight_allowed():
    app = create_app(web_client=MockWebAutomator())
    with TestClient(app) as client:
        response = client.options(
            "/v1/chat/completions",
            headers={
                "Origin": "chrome-extension://test",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )
    assert response.status_code in (200, 204)


def test_clear_session_success():
    mock = MockWebAutomator()
    app = create_app(web_client=mock)
    with TestClient(app) as client:
        response = client.post(
            "/v1/sessions/clear",
            headers={"Authorization": f"Bearer {settings.api_key}"},
        )
    assert response.status_code == 200
    assert response.json() == {"status": "cleared"}


def test_chat_completion_stream_success():
    mock = MockWebAutomator(fixed_answer="这是一个流式测试响应")
    app = create_app(web_client=mock)
    with TestClient(app) as client:
        response = client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {settings.api_key}"},
            json={
                "model": "chatgpt-web",
                "messages": [{"role": "user", "content": "请流式返回"}],
                "stream": True,
            },
        )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")

    lines = [line for line in response.text.splitlines() if line.startswith("data: ")]
    assert lines[-1] == "data: [DONE]"

    chunks = [json.loads(line[6:]) for line in lines[:-1]]
    assert chunks[0]["object"] == "chat.completion.chunk"
    assert chunks[0]["choices"][0]["delta"]["role"] == "assistant"
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"

    merged = "".join(
        chunk["choices"][0]["delta"].get("content", "")
        for chunk in chunks
        if isinstance(chunk["choices"][0]["delta"], dict)
    )
    assert merged == "这是一个流式测试响应"


def test_startup_auth_check_failure_raises():
    class InvalidCookieWebAutomator:
        def startup_auth_check(self) -> None:
            raise RuntimeError("cookie 无效")

        def ask(self, prompt: str) -> str:
            return "should not run"

        def close(self) -> None:
            return None

    app = create_app(web_client=InvalidCookieWebAutomator())
    try:
        with TestClient(app):
            assert False, "不应启动成功"
    except RuntimeError as exc:
        assert "cookie 无效" in str(exc)
