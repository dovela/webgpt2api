from __future__ import annotations

import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from dataclasses import field
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urljoin

from playwright.sync_api import BrowserContext, Page, Playwright, sync_playwright

from app.config import settings


def _build_automator_logger() -> logging.Logger:
    logger = logging.getLogger("webgpt2api.automator")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    log_dir = Path("logs")
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        log_dir / "automator.log",
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s | %(levelname)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    )
    logger.addHandler(handler)
    logger.propagate = False
    return logger


automator_logger = _build_automator_logger()


@dataclass
class AutomatorConfig:
    chatgpt_url: str
    timeout_seconds: int
    auth_check_timeout_seconds: int
    poll_interval_seconds: float
    stable_seconds: float
    cookie_file: str
    headless: bool
    window_width: int
    window_height: int
    input_selectors: list[str]
    assistant_message_selector: str
    send_button_selectors: list[str] = field(default_factory=list)
    browser_channel: str = ""
    user_data_dir: str = ".playwright-profile"
    reset_to_home_each_request: bool = True


class ChatGPTWebAutomator:
    """用 Playwright 单实例浏览器串行处理请求，避免并发冲突。"""

    def __init__(self, config: AutomatorConfig):
        self._config = config
        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._lock = threading.Lock()
        self._cookies_loaded = False
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="playwright-worker")

    def _create_context(self) -> BrowserContext:
        # 默认把 Playwright 浏览器安装到项目目录，避免 ~/.cache 权限问题。
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path(".playwright-browsers").resolve()))
        if self._playwright is None:
            self._playwright = sync_playwright().start()
        user_data_dir = Path(self._config.user_data_dir).resolve()
        user_data_dir.mkdir(parents=True, exist_ok=True)
        launch_args = [
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--no-sandbox",
        ]
        launch_kwargs = {
            "user_data_dir": str(user_data_dir),
            "headless": self._config.headless,
            "args": launch_args,
            "viewport": {"width": self._config.window_width, "height": self._config.window_height},
        }
        channel = self._config.browser_channel.strip()
        if channel:
            launch_kwargs["channel"] = channel
        return self._playwright.chromium.launch_persistent_context(**launch_kwargs)

    def _ensure_page(self) -> Page:
        if self._context is None:
            self._context = self._create_context()
            self._context.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
            )
        if self._page is None:
            self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
            self._page.goto(self._config.chatgpt_url, wait_until="domcontentloaded", timeout=30000)
            self._load_cookies_to_context(self._context)
            self._page.goto(self._config.chatgpt_url, wait_until="domcontentloaded", timeout=30000)
        return self._page

    def _close_impl(self) -> None:
        if self._context is not None:
            try:
                self._context.close()
            except Exception:
                pass
            self._context = None
            self._page = None
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

    def close(self) -> None:
        try:
            self._executor.submit(self._close_impl).result()
        finally:
            self._executor.shutdown(wait=True, cancel_futures=True)

    def _find_input_selector(self, page: Page, timeout_seconds: int) -> str:
        deadline = time.time() + timeout_seconds
        selectors = self._config.input_selectors
        while time.time() < deadline:
            for selector in selectors:
                try:
                    locator = page.locator(selector).first
                    if locator.is_visible(timeout=250):
                        return selector
                except Exception:
                    continue
            time.sleep(0.2)

        diag = []
        for selector in selectors[:8]:
            try:
                count = page.locator(selector).count()
                diag.append(f"{selector}={count}")
            except Exception:
                diag.append(f"{selector}=ERR")
        raise RuntimeError(
            "未找到可输入控件，请检查页面结构或登录状态。"
            f" url={page.url} title={page.title()!r} selectors={';'.join(diag)}"
        )

    def _set_input_text(self, page: Page, selector: str, prompt: str, timeout_seconds: int) -> None:
        locator = page.locator(selector).first
        try:
            locator.fill(prompt, timeout=int(timeout_seconds * 1000))
            return
        except Exception:
            pass

        js = """
(el, text) => {
  if (!el) return;
  if (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT') {
    el.value = text;
    el.dispatchEvent(new Event('input', { bubbles: true }));
    return;
  }
  el.focus();
  el.textContent = text;
  el.dispatchEvent(new Event('input', { bubbles: true }));
}
"""
        locator.evaluate(js, prompt, timeout=int(timeout_seconds * 1000))

    def _wait_new_message_brief(
        self, page: Page, before_count: int, before_last_text: str, seconds: float
    ) -> bool:
        deadline = time.time() + seconds
        while time.time() < deadline:
            current_texts = self._get_assistant_messages(page)
            if not current_texts:
                time.sleep(min(0.2, self._config.poll_interval_seconds))
                continue
            latest = current_texts[-1].strip()
            # 有些页面不会立刻新增消息节点，而是复用最后一个节点更新内容。
            if len(current_texts) > before_count or latest != before_last_text:
                return True
            time.sleep(min(0.2, self._config.poll_interval_seconds))
        return False

    def _trigger_send(self, page: Page, before_count: int, before_last_text: str) -> str:
        # 优先回车发送
        page.keyboard.press("Enter")
        if self._wait_new_message_brief(page, before_count, before_last_text, 2.0):
            return "enter"

        # 回车无效时，尝试显式点击发送按钮
        for selector in self._config.send_button_selectors:
            button = page.locator(selector).first
            try:
                if not button.is_visible():
                    continue
                if not button.is_enabled():
                    continue
                button.click(timeout=2000)
                if self._wait_new_message_brief(page, before_count, before_last_text, 2.0):
                    return f"button:{selector}"
            except Exception:
                continue
        return "unknown"

    def _check_auth_session(self, context: BrowserContext) -> tuple[bool, str]:
        session_url = urljoin(self._config.chatgpt_url, "/api/auth/session")
        try:
            response = context.request.get(session_url, timeout=15000)
        except Exception as exc:
            return False, f"会话接口请求失败: {exc}"
        if not response.ok:
            return False, f"会话接口状态码异常: {response.status}"
        text = response.text()
        if "\"user\"" in text and "\"expires\"" in text:
            return True, "已检测到有效登录会话"
        return False, f"会话接口返回未登录内容: {text[:180]}"

    def _cookie_refresh_guide(self) -> str:
        cookie_path = Path(self._config.cookie_file)
        return (
            "请手动更新 ChatGPT cookie：\n"
            "1) 在可视化浏览器中登录 https://chatgpt.com 并通过验证；\n"
            "2) 使用 Cookie-Editor 导出 chatgpt.com 的 JSON cookie；\n"
            f"3) 将导出内容保存到 `{cookie_path}`（项目根目录）；\n"
            "4) 重新执行 `uvicorn app.main:app --host 127.0.0.1 --port 8000`。"
        )

    def _load_cookie_items(self) -> list[dict]:
        cookie_path = Path(self._config.cookie_file)
        if not cookie_path.exists():
            raise RuntimeError(f"未找到 cookie 文件: {cookie_path}。\n{self._cookie_refresh_guide()}")
        try:
            raw = json.loads(cookie_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise RuntimeError(
                f"cookie 文件解析失败: {cookie_path}。\n{self._cookie_refresh_guide()}\n错误: {exc}"
            ) from exc
        if not isinstance(raw, list) or not raw:
            raise RuntimeError(f"cookie 文件为空或格式错误: {cookie_path}。\n{self._cookie_refresh_guide()}")
        return raw

    def _load_cookies_to_context(self, context: BrowserContext) -> None:
        if self._cookies_loaded:
            return
        cookie_items = self._load_cookie_items()
        now_ts = int(time.time())
        accepted = 0
        skip_names = {"__cf_bm", "_cfuvid", "__cflb"}
        for item in cookie_items:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            if isinstance(name, str) and (name in skip_names or name.startswith("__cf")):
                # Cloudflare 临时挑战 cookie 具备强时效/环境绑定，跨设备导入易导致异常。
                # 跳过后让目标机自行下发新值更稳定。
                continue
            expiry_raw = item.get("expiry", item.get("expirationDate"))
            expiry: int | None = None
            if isinstance(expiry_raw, (int, float)):
                expiry = int(expiry_raw)
            if expiry is not None and expiry <= now_ts:
                continue
            value = item.get("value")
            if not name or value is None:
                continue
            cookie = {"name": name, "value": value}
            for key in ("path", "domain", "secure", "httpOnly"):
                if key in item and item[key] not in (None, ""):
                    cookie[key] = item[key]

            same_site_raw = item.get("sameSite")
            if isinstance(same_site_raw, str):
                same_site_value = same_site_raw.strip().lower()
                if same_site_value == "lax":
                    cookie["sameSite"] = "Lax"
                elif same_site_value == "strict":
                    cookie["sameSite"] = "Strict"
                elif same_site_value in {"none", "no_restriction"}:
                    cookie["sameSite"] = "None"

            if expiry is not None:
                cookie["expires"] = expiry
            try:
                context.add_cookies([cookie])
                accepted += 1
            except Exception:
                continue
        if accepted == 0:
            raise RuntimeError(f"cookie 不可用，未成功写入浏览器。\n{self._cookie_refresh_guide()}")
        self._cookies_loaded = True

    def _startup_auth_check_impl(self) -> None:
        """服务启动前鉴权检查：cookie 缺失/失效时直接抛错终止启动。"""
        with self._lock:
            self._load_cookie_items()
            try:
                page = self._ensure_page()
                assert self._context is not None
            except Exception as exc:
                raise RuntimeError(
                    "Playwright 浏览器启动失败，请检查本机 Chrome 与 Playwright 环境。"
                    f"原始错误: {exc}"
                ) from exc
            session_ok, session_detail = self._check_auth_session(self._context)
            if session_ok:
                return
            try:
                self._find_input_selector(page, self._config.auth_check_timeout_seconds)
            except RuntimeError as exc:
                cookie_path = Path(self._config.cookie_file)
                raise RuntimeError(
                    f"ChatGPT 登录态无效（cookie 文件: {cookie_path}）。"
                    f"\n会话检测结果: {session_detail}"
                    f"\n当前页面: url={page.url} title={page.title()!r}"
                    f"\n{self._cookie_refresh_guide()}\n原始错误: {exc}"
                ) from exc

    def _get_assistant_messages(self, page: Page) -> list[str]:
        script = """
(selectors) => {
  const collect = (selector) =>
    Array.from(document.querySelectorAll(selector))
      .map((el) => (el.innerText || "").trim())
      .filter((text) => text.length > 0);

  let best = [];
  for (const selector of selectors) {
    let values = [];
    try {
      values = collect(selector);
    } catch (_) {
      values = [];
    }
    if (!Array.isArray(values) || values.length === 0) continue;
    if (values.length > best.length) {
      best = values;
      continue;
    }
    if (values.length === best.length) {
      const bestLast = best.length ? best[best.length - 1].length : 0;
      const curLast = values[values.length - 1].length;
      if (curLast > bestLast) best = values;
    }
  }
  return best;
}
"""
        selectors = [self._config.assistant_message_selector]
        # 兜底选择器：ChatGPT 页面结构变动时仍尽量读取到助手回复。
        fallback_selectors = [
            "[data-testid*='conversation-turn-assistant']",
            "main article .markdown",
            "main .markdown",
        ]
        for selector in fallback_selectors:
            if selector not in selectors:
                selectors.append(selector)
        try:
            values = page.evaluate(script, selectors)
        except Exception:
            return []
        if not isinstance(values, list):
            return []
        return [str(x).strip() for x in values if isinstance(x, str) and x.strip()]

    def startup_auth_check(self) -> None:
        self._executor.submit(self._startup_auth_check_impl).result()

    def _ask_impl(self, prompt: str) -> str:
        with self._lock:
            req_id = threading.current_thread().name + "-" + str(int(time.time() * 1000))
            prep_timeout = max(5, min(self._config.timeout_seconds, 20))
            page = self._ensure_page()
            if self._config.reset_to_home_each_request:
                try:
                    page.goto(self._config.chatgpt_url, wait_until="domcontentloaded", timeout=20000)
                    automator_logger.info("ask_step req=%s step=goto_home", req_id)
                except Exception as exc:
                    automator_logger.warning("ask_step req=%s step=goto_home_failed err=%s", req_id, exc)
            before_texts = self._get_assistant_messages(page)
            before_count = len(before_texts)
            before_last_text = before_texts[-1].strip() if before_texts else ""
            automator_logger.info(
                "ask_start req=%s before_count=%d before_last=%r prompt_len=%d",
                req_id,
                before_count,
                before_last_text[:120],
                len(prompt),
            )

            automator_logger.info("ask_step req=%s step=find_input timeout=%ss", req_id, prep_timeout)
            try:
                selector = self._find_input_selector(page, prep_timeout)
            except RuntimeError:
                # 页面偶发停留在过渡态，刷新后再给一次机会。
                automator_logger.info("ask_step req=%s step=find_input_retry_after_reload", req_id)
                try:
                    page.goto(self._config.chatgpt_url, wait_until="domcontentloaded", timeout=20000)
                except Exception:
                    pass
                selector = self._find_input_selector(page, prep_timeout)
            automator_logger.info("ask_step req=%s step=input_found selector=%s", req_id, selector)
            try:
                automator_logger.info("ask_step req=%s step=set_input", req_id)
                self._set_input_text(page, selector, prompt, prep_timeout)
            except Exception as exc:
                automator_logger.error("ask_step req=%s step=set_input_failed err=%s", req_id, exc)
                raise RuntimeError(f"输入框写入失败: {exc}") from exc
            send_method = self._trigger_send(page, before_count, before_last_text)
            automator_logger.info("ask_send req=%s selector=%s method=%s", req_id, selector, send_method)

            deadline = time.time() + self._config.timeout_seconds
            last_text = ""
            last_changed_at = time.time()
            latest_seen = ""
            next_tick_log = time.time() + 3.0

            while time.time() < deadline:
                current_texts = self._get_assistant_messages(page)
                if not current_texts:
                    if time.time() >= next_tick_log:
                        automator_logger.info("ask_poll req=%s no_messages", req_id)
                        next_tick_log = time.time() + 3.0
                    time.sleep(self._config.poll_interval_seconds)
                    continue
                latest = current_texts[-1].strip()
                latest_seen = latest
                # 兼容“节点不新增，仅最后一条内容更新”的场景。
                if len(current_texts) > before_count or latest != before_last_text:
                    if latest != last_text:
                        last_text = latest
                        last_changed_at = time.time()
                        automator_logger.info(
                            "ask_poll req=%s count=%d latest=%r",
                            req_id,
                            len(current_texts),
                            latest[:120],
                        )
                    if latest and (time.time() - last_changed_at) >= self._config.stable_seconds:
                        automator_logger.info("ask_done req=%s result=%r", req_id, latest[:200])
                        return latest
                elif time.time() >= next_tick_log:
                    automator_logger.info(
                        "ask_poll req=%s unchanged count=%d latest=%r",
                        req_id,
                        len(current_texts),
                        latest[:120],
                    )
                    next_tick_log = time.time() + 3.0
                time.sleep(self._config.poll_interval_seconds)

            preview = latest_seen[:120] if latest_seen else "（未捕获到助手文本）"
            automator_logger.error("ask_timeout req=%s latest=%r", req_id, preview)
            raise TimeoutError(
                "等待 chatgpt.com 响应超时，请检查登录状态或页面结构是否变化。"
                f"最后一次捕获文本: {preview}"
            )

    def ask(self, prompt: str) -> str:
        return self._executor.submit(self._ask_impl, prompt).result()

class MockWebAutomator:
    """用于测试的替身实现。"""

    def __init__(self, fixed_answer: str = "mock answer"):
        self.fixed_answer = fixed_answer
        self.calls: list[str] = []

    def ask(self, prompt: str) -> str:
        self.calls.append(prompt)
        return self.fixed_answer

    def close(self) -> None:
        return None

    def startup_auth_check(self) -> None:
        return None


def build_default_automator() -> ChatGPTWebAutomator:
    return ChatGPTWebAutomator(
        AutomatorConfig(
            chatgpt_url=settings.chatgpt_url,
            timeout_seconds=settings.chatgpt_timeout_seconds,
            auth_check_timeout_seconds=settings.chatgpt_auth_check_timeout_seconds,
            poll_interval_seconds=settings.chatgpt_poll_interval_seconds,
            stable_seconds=settings.chatgpt_stable_seconds,
            cookie_file=settings.chatgpt_cookie_file,
            headless=settings.chatgpt_headless,
            window_width=settings.chatgpt_window_width,
            window_height=settings.chatgpt_window_height,
            browser_channel=settings.chatgpt_browser_channel,
            user_data_dir=settings.chatgpt_user_data_dir,
            reset_to_home_each_request=settings.chatgpt_reset_to_home_each_request,
            input_selectors=[x.strip() for x in settings.chatgpt_input_selectors.split(",") if x.strip()],
            send_button_selectors=[
                x.strip() for x in settings.chatgpt_send_button_selectors.split(",") if x.strip()
            ],
            assistant_message_selector=settings.chatgpt_assistant_message_selector,
        )
    )
