import json
import math
import threading
import time
from collections import deque
from typing import Iterator

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from ..config import settings
from ..database import get_db
from ..deps import get_current_user
from ..models import User
from ..schemas import ChatRequest
from ..services.ai import ai_service
from ..services.chat import build_chat_context, build_system_prompt, fallback_reply

router = APIRouter(prefix="/api/chat", tags=["Chat"])

_RATE_LOCK = threading.Lock()
_RATE_WINDOWS: dict[int, deque[float]] = {}


def _check_rate_limit(user: User) -> None:
    now = time.monotonic()
    window = max(1, settings.chat_rate_limit_window_seconds)
    limit = max(1, settings.chat_rate_limit_requests)
    with _RATE_LOCK:
        bucket = _RATE_WINDOWS.setdefault(user.id, deque())
        while bucket and now - bucket[0] >= window:
            bucket.popleft()
        if len(bucket) >= limit:
            retry_after = max(1, math.ceil(window - (now - bucket[0])))
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many chat messages. Please wait a moment and try again.",
                headers={"Retry-After": str(retry_after)},
            )
        bucket.append(now)


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _claude_messages(payload: ChatRequest) -> list[dict[str, str]]:
    raw = [
        {"role": turn.role, "content": turn.content}
        for turn in payload.history[-settings.chat_max_history :]
    ]
    raw.append({"role": "user", "content": payload.message})

    while raw and raw[0]["role"] != "user":
        raw.pop(0)

    merged: list[dict[str, str]] = []
    for item in raw:
        if merged and merged[-1]["role"] == item["role"]:
            merged[-1]["content"] = f"{merged[-1]['content']}\n{item['content']}"
        else:
            merged.append(dict(item))
    return merged


def _fallback_stream(text: str) -> Iterator[str]:
    size = 80
    for index in range(0, len(text), size):
        yield _sse("token", {"text": text[index : index + size]})


def _stream_answer(
    context: dict,
    payload: ChatRequest,
) -> Iterator[str]:
    yield _sse("start", {"message": "streaming"})

    if not ai_service.available:
        text = fallback_reply(context, payload.message)
        yield from _fallback_stream(text)
        yield _sse("done", {"generated_by": "fallback"})
        return

    messages = _claude_messages(payload)
    yielded = False
    try:
        stream = ai_service.stream_chat(
            build_system_prompt(context), messages, max_tokens=settings.chat_max_tokens
        )
        if stream is None:
            raise RuntimeError("Claude client unavailable")
        for chunk in stream:
            if not chunk:
                continue
            yielded = True
            yield _sse("token", {"text": chunk})
    except Exception as exc:
        if not yielded:
            text = fallback_reply(context, payload.message)
            yield from _fallback_stream(text)
            yield _sse("done", {"generated_by": "fallback"})
            return
        yield _sse("error", {"message": f"The assistant stopped early: {exc}"})
        yield _sse("done", {"generated_by": "claude"})
        return

    if not yielded:
        text = fallback_reply(context, payload.message)
        yield from _fallback_stream(text)
        yield _sse("done", {"generated_by": "fallback"})
        return

    yield _sse("done", {"generated_by": "claude"})


@router.post("")
def chat(
    payload: ChatRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    _check_rate_limit(user)
    context = build_chat_context(db, user)
    return StreamingResponse(
        _stream_answer(context, payload),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
