from pathlib import Path
import json

import pytest

from app.web_automator import AutomatorConfig, ChatGPTWebAutomator


def test_startup_auth_check_should_fail_fast_when_cookie_missing(tmp_path: Path):
    missing_cookie = tmp_path / "missing_cookies.json"
    automator = ChatGPTWebAutomator(
        AutomatorConfig(
            chatgpt_url="https://chatgpt.com/",
            timeout_seconds=5,
            auth_check_timeout_seconds=2,
            poll_interval_seconds=0.2,
            stable_seconds=0.5,
            cookie_file=str(missing_cookie),
            headless=True,
            window_width=800,
            window_height=600,
            input_selectors=["textarea"],
            assistant_message_selector="[data-message-author-role='assistant']",
        )
    )

    # 若启动时先尝试启动浏览器上下文，会抛出此异常；我们用它保护调用顺序。
    automator._create_context = lambda: (_ for _ in ()).throw(AssertionError("不应先启动浏览器"))  # type: ignore[method-assign]

    with pytest.raises(RuntimeError) as exc_info:
        automator.startup_auth_check()

    message = str(exc_info.value)
    assert "未找到 cookie 文件" in message
    assert "Cookie-Editor" in message
    assert str(missing_cookie) in message


def test_edge_export_cookie_format_should_be_accepted(tmp_path: Path):
    cookie_file = tmp_path / "cookies.json"
    cookie_file.write_text(
        json.dumps(
            [
                {
                    "domain": ".chatgpt.com",
                    "expirationDate": 1893456000.123,
                    "httpOnly": True,
                    "name": "__Secure-next-auth.session-token",
                    "path": "/",
                    "sameSite": "lax",
                    "secure": True,
                    "value": "token",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    automator = ChatGPTWebAutomator(
        AutomatorConfig(
            chatgpt_url="https://chatgpt.com/",
            timeout_seconds=5,
            auth_check_timeout_seconds=2,
            poll_interval_seconds=0.2,
            stable_seconds=0.5,
            cookie_file=str(cookie_file),
            headless=True,
            window_width=800,
            window_height=600,
            input_selectors=["textarea"],
            assistant_message_selector="[data-message-author-role='assistant']",
        )
    )

    class DummyContext:
        def __init__(self):
            self.cookies: list[dict] = []

        def add_cookies(self, cookies: list[dict]) -> None:
            self.cookies.extend(cookies)

    context = DummyContext()
    automator._load_cookies_to_context(context)  # type: ignore[arg-type]

    assert len(context.cookies) == 1
    cookie = context.cookies[0]
    assert cookie["name"] == "__Secure-next-auth.session-token"
    assert cookie["sameSite"] == "Lax"
    assert cookie["expires"] == 1893456000


def test_cloudflare_cookies_should_be_skipped(tmp_path: Path):
    cookie_file = tmp_path / "cookies.json"
    cookie_file.write_text(
        json.dumps(
            [
                {
                    "name": "__cf_bm",
                    "value": "cf-token",
                    "domain": ".chatgpt.com",
                    "path": "/",
                    "secure": True,
                },
                {
                    "name": "__Secure-next-auth.session-token",
                    "value": "auth-token",
                    "domain": ".chatgpt.com",
                    "path": "/",
                    "secure": True,
                },
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    automator = ChatGPTWebAutomator(
        AutomatorConfig(
            chatgpt_url="https://chatgpt.com/",
            timeout_seconds=5,
            auth_check_timeout_seconds=2,
            poll_interval_seconds=0.2,
            stable_seconds=0.5,
            cookie_file=str(cookie_file),
            headless=True,
            window_width=800,
            window_height=600,
            input_selectors=["textarea"],
            assistant_message_selector="[data-message-author-role='assistant']",
        )
    )

    class DummyContext:
        def __init__(self):
            self.cookies: list[dict] = []

        def add_cookies(self, cookies: list[dict]) -> None:
            self.cookies.extend(cookies)

    context = DummyContext()
    automator._load_cookies_to_context(context)  # type: ignore[arg-type]

    assert len(context.cookies) == 1
    assert context.cookies[0]["name"] == "__Secure-next-auth.session-token"
