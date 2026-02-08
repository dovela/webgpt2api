from __future__ import annotations

import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import threading
import time
import uuid
from contextlib import asynccontextmanager
from typing import Protocol

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from app.config import settings
from app.schemas import (
    ChatCompletionChoice,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatCompletionUsage,
    ChatMessage,
    ModelsResponse,
)
from app.web_automator import ChatGPTWebAutomator, build_default_automator


class WebClientProtocol(Protocol):
    def ask(self, prompt: str) -> str:
        ...

    def close(self) -> None:
        ...

    def startup_auth_check(self) -> None:
        ...


def _build_logger() -> logging.Logger:
    logger = logging.getLogger("webgpt2api.api")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    log_dir = Path("logs")
    log_dir.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(
        log_dir / "api.log",
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    logger.propagate = False
    return logger


def _truncate_text(text: str, limit: int = 1200) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}...(truncated,{len(text)} chars)"


logger = _build_logger()


def _format_prompt(messages: list[ChatMessage]) -> str:
    lines = ["你将收到一段对话历史，请基于完整上下文继续回答最后一个 user 问题。"]
    for message in messages:
        lines.append(f"[{message.role}] {message.content}")
    return "\n".join(lines)


def _estimate_tokens(text: str) -> int:
    # 粗略估算，便于兼容 usage 字段。
    return max(1, len(text) // 4)


def _split_content_for_stream(text: str, chunk_size: int = 24) -> list[str]:
    if not text:
        return [""]
    return [text[i : i + chunk_size] for i in range(0, len(text), chunk_size)]


def verify_api_key(authorization: str | None = Header(default=None)) -> None:
    expected = f"Bearer {settings.api_key}"
    if authorization != expected:
        logger.warning("auth_failed authorization_header=%r", authorization)
        raise HTTPException(status_code=401, detail="Unauthorized")


def create_app(web_client: WebClientProtocol | None = None) -> FastAPI:
    dedupe_lock = threading.Lock()
    dedupe_cache: dict[str, tuple[float, str]] = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        client = web_client or build_default_automator()
        client.startup_auth_check()
        app.state.web_client = client
        yield
        app.state.web_client.close()

    app = FastAPI(title="webgpt2api", version="0.1.0", lifespan=lifespan)
    # 浏览器扩展会先发 OPTIONS 预检（含 Authorization 头），需要在路由前放行。
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/models", dependencies=[Depends(verify_api_key)])
    async def list_models() -> ModelsResponse:
        return ModelsResponse(data=[{"id": settings.webgpt_model, "object": "model"}])

    @app.post("/v1/chat/completions", dependencies=[Depends(verify_api_key)], response_model=None)
    async def chat_completions(payload: ChatCompletionRequest) -> ChatCompletionResponse | StreamingResponse:
        req_id = uuid.uuid4().hex[:12]
        started_at = time.time()
        input_preview = " | ".join(f"[{m.role}] {m.content}" for m in payload.messages)
        logger.info(
            "chat_in req_id=%s model=%s stream=%s messages=%d input=%s",
            req_id,
            payload.model,
            payload.stream,
            len(payload.messages),
            _truncate_text(input_preview),
        )
        if payload.model != settings.webgpt_model:
            logger.warning(
                "chat_reject req_id=%s reason=model_mismatch expected=%s got=%s",
                req_id,
                settings.webgpt_model,
                payload.model,
            )
            raise HTTPException(status_code=400, detail=f"仅支持模型: {settings.webgpt_model}")
        if not payload.messages:
            logger.warning("chat_reject req_id=%s reason=empty_messages", req_id)
            raise HTTPException(status_code=400, detail="messages 不能为空")

        prompt = _format_prompt(payload.messages)
        dedupe_key = hashlib.sha1(f"{payload.model}\n{prompt}".encode("utf-8")).hexdigest()
        dedupe_window = max(0, settings.request_dedupe_window_seconds)
        if dedupe_window > 0:
            now = time.time()
            with dedupe_lock:
                cached = dedupe_cache.get(dedupe_key)
                if cached and (now - cached[0]) <= dedupe_window:
                    answer = cached[1]
                    elapsed_ms = int((time.time() - started_at) * 1000)
                    logger.info(
                        "chat_dedupe_hit req_id=%s key=%s elapsed_ms=%d",
                        req_id,
                        dedupe_key[:12],
                        elapsed_ms,
                    )
                    if payload.stream:
                        stream_id = f"chatcmpl-{uuid.uuid4().hex[:18]}"
                        created = int(time.time())
                        logger.info(
                            "chat_out req_id=%s mode=stream response_id=%s elapsed_ms=%d output=%s",
                            req_id,
                            stream_id,
                            elapsed_ms,
                            _truncate_text(answer),
                        )

                        def event_stream():
                            first_chunk = {
                                "id": stream_id,
                                "object": "chat.completion.chunk",
                                "created": created,
                                "model": settings.webgpt_model,
                                "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
                            }
                            yield f"data: {json.dumps(first_chunk, ensure_ascii=False)}\n\n"
                            for part in _split_content_for_stream(answer):
                                content_chunk = {
                                    "id": stream_id,
                                    "object": "chat.completion.chunk",
                                    "created": created,
                                    "model": settings.webgpt_model,
                                    "choices": [{"index": 0, "delta": {"content": part}, "finish_reason": None}],
                                }
                                yield f"data: {json.dumps(content_chunk, ensure_ascii=False)}\n\n"
                            end_chunk = {
                                "id": stream_id,
                                "object": "chat.completion.chunk",
                                "created": created,
                                "model": settings.webgpt_model,
                                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                            }
                            yield f"data: {json.dumps(end_chunk, ensure_ascii=False)}\n\n"
                            yield "data: [DONE]\n\n"

                        return StreamingResponse(
                            event_stream(),
                            media_type="text/event-stream",
                            headers={"Cache-Control": "no-cache"},
                        )

                    prompt_tokens = _estimate_tokens(prompt)
                    completion_tokens = _estimate_tokens(answer)
                    usage = ChatCompletionUsage(
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        total_tokens=prompt_tokens + completion_tokens,
                    )
                    digest = hashlib.sha1(answer.encode("utf-8")).hexdigest()[:10]
                    logger.info(
                        "chat_out req_id=%s mode=json response_id=chatcmpl-%s elapsed_ms=%d output=%s",
                        req_id,
                        digest,
                        elapsed_ms,
                        _truncate_text(answer),
                    )
                    return ChatCompletionResponse(
                        id=f"chatcmpl-{digest}-{uuid.uuid4().hex[:8]}",
                        created=int(time.time()),
                        model=settings.webgpt_model,
                        choices=[
                            ChatCompletionChoice(
                                index=0,
                                message=ChatMessage(role="assistant", content=answer),
                            )
                        ],
                        usage=usage,
                    )
        try:
            answer = app.state.web_client.ask(prompt)
        except TimeoutError as exc:
            elapsed_ms = int((time.time() - started_at) * 1000)
            logger.error("chat_error req_id=%s type=timeout elapsed_ms=%d err=%s", req_id, elapsed_ms, exc)
            raise HTTPException(status_code=504, detail="网页端响应超时，请稍后重试") from exc
        except RuntimeError as exc:
            # 典型场景：未登录 chatgpt.com 或页面选择器已变化。
            elapsed_ms = int((time.time() - started_at) * 1000)
            logger.error("chat_error req_id=%s type=runtime elapsed_ms=%d err=%s", req_id, elapsed_ms, exc)
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        if dedupe_window > 0:
            with dedupe_lock:
                dedupe_cache[dedupe_key] = (time.time(), answer)

        if payload.stream:
            stream_id = f"chatcmpl-{uuid.uuid4().hex[:18]}"
            created = int(time.time())
            elapsed_ms = int((time.time() - started_at) * 1000)
            logger.info(
                "chat_out req_id=%s mode=stream response_id=%s elapsed_ms=%d output=%s",
                req_id,
                stream_id,
                elapsed_ms,
                _truncate_text(answer),
            )

            def event_stream():
                first_chunk = {
                    "id": stream_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": settings.webgpt_model,
                    "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
                }
                yield f"data: {json.dumps(first_chunk, ensure_ascii=False)}\n\n"

                for part in _split_content_for_stream(answer):
                    content_chunk = {
                        "id": stream_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": settings.webgpt_model,
                        "choices": [{"index": 0, "delta": {"content": part}, "finish_reason": None}],
                    }
                    yield f"data: {json.dumps(content_chunk, ensure_ascii=False)}\n\n"

                end_chunk = {
                    "id": stream_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": settings.webgpt_model,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                }
                yield f"data: {json.dumps(end_chunk, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"

            return StreamingResponse(
                event_stream(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache"},
            )

        prompt_tokens = _estimate_tokens(prompt)
        completion_tokens = _estimate_tokens(answer)
        usage = ChatCompletionUsage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
        )

        digest = hashlib.sha1(answer.encode("utf-8")).hexdigest()[:10]
        elapsed_ms = int((time.time() - started_at) * 1000)
        logger.info(
            "chat_out req_id=%s mode=json response_id=chatcmpl-%s elapsed_ms=%d output=%s",
            req_id,
            digest,
            elapsed_ms,
            _truncate_text(answer),
        )
        return ChatCompletionResponse(
            id=f"chatcmpl-{digest}-{uuid.uuid4().hex[:8]}",
            created=int(time.time()),
            model=settings.webgpt_model,
            choices=[
                ChatCompletionChoice(
                    index=0,
                    message=ChatMessage(role="assistant", content=answer),
                )
            ],
            usage=usage,
        )

    @app.post("/v1/sessions/clear", dependencies=[Depends(verify_api_key)])
    async def clear_session() -> dict[str, str]:
        app.state.web_client.close()
        return {"status": "cleared"}

    return app


app = create_app()
