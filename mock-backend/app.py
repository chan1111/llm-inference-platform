"""Mock OpenAI-compatible inference backend.

Simulates TTFT + per-token decode latency so gateway scheduling, queueing
and load-testing logic can be developed and CI-tested without a GPU.

Environment:
  MOCK_TTFT_MS        base time-to-first-token (default 200)
  MOCK_TOKEN_MS       per-output-token latency (default 20)
  MOCK_OUTPUT_TOKENS  tokens per response unless max_tokens is set (default 32)
  MOCK_JITTER_MS      uniform jitter added to TTFT (default 0)
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import time
from dataclasses import dataclass

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse


@dataclass
class MockSettings:
    ttft_ms: float = 200.0
    token_ms: float = 20.0
    output_tokens: int = 32
    jitter_ms: float = 0.0

    @classmethod
    def from_env(cls) -> "MockSettings":
        return cls(
            ttft_ms=float(os.environ.get("MOCK_TTFT_MS", "200")),
            token_ms=float(os.environ.get("MOCK_TOKEN_MS", "20")),
            output_tokens=int(os.environ.get("MOCK_OUTPUT_TOKENS", "32")),
            jitter_ms=float(os.environ.get("MOCK_JITTER_MS", "0")),
        )


def _prompt_tokens(body: dict) -> int:
    text = " ".join(
        m.get("content", "")
        for m in body.get("messages", [])
        if isinstance(m.get("content"), str)
    )
    return max(1, len(text) // 4)


def create_app(settings: MockSettings | None = None) -> FastAPI:
    cfg = settings or MockSettings.from_env()
    app = FastAPI(title="mock inference backend")

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request):
        body = await request.json()
        model = body.get("model", "mock")
        n_tokens = int(body.get("max_tokens") or cfg.output_tokens)
        ttft = cfg.ttft_ms + random.uniform(0, cfg.jitter_ms)
        prompt_tokens = _prompt_tokens(body)

        if body.get("stream"):
            async def gen():
                await asyncio.sleep(ttft / 1000)
                for i in range(n_tokens):
                    chunk = {
                        "id": "chatcmpl-mock",
                        "object": "chat.completion.chunk",
                        "created": int(time.time()),
                        "model": model,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"content": f"tok{i} "},
                                "finish_reason": None,
                            }
                        ],
                    }
                    yield f"data: {json.dumps(chunk)}\n\n"
                    await asyncio.sleep(cfg.token_ms / 1000)
                yield "data: [DONE]\n\n"

            return StreamingResponse(gen(), media_type="text/event-stream")

        await asyncio.sleep((ttft + cfg.token_ms * n_tokens) / 1000)
        return {
            "id": "chatcmpl-mock",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": " ".join(f"tok{i}" for i in range(n_tokens)),
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": n_tokens,
                "total_tokens": prompt_tokens + n_tokens,
            },
        }

    return app


app = create_app()


def main() -> None:  # pragma: no cover
    import uvicorn

    uvicorn.run(create_app(), host="0.0.0.0", port=9000)


if __name__ == "__main__":  # pragma: no cover
    main()
