"""OpenAI-compatible gateway in front of vLLM/SGLang backends.

Request path: auth -> quota -> admission (priority scheduler) -> routing ->
proxy (streaming passthrough) -> usage/metrics accounting.

Traffic class comes from the tenant config; an ``X-Traffic-Class`` header
may override it for load-testing the scheduler. In a real deployment the
header override would be restricted to admin keys.
"""

from __future__ import annotations

import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from .auth import QuotaExceeded, QuotaManager
from .config import Settings
from .metrics import Metrics
from .router import NoHealthyBackend, Router
from .scheduler import PriorityScheduler, QueueFull, QueueTimeout, TrafficClass


def _prompt_prefix(body: dict) -> str:
    messages = body.get("messages") or []
    parts = []
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, str):
            parts.append(content)
    return "\n".join(parts)


def create_app(
    settings: Settings, transport: httpx.AsyncBaseTransport | None = None
) -> FastAPI:
    scheduler = PriorityScheduler(
        capacity=settings.capacity,
        reserved_for_interactive=settings.reserved_for_interactive,
        max_queue=settings.max_queue,
        batch_can_borrow_reserved=settings.batch_can_borrow_reserved,
    )
    router = Router(settings.backends, strategy=settings.routing)
    quotas = QuotaManager()
    metrics = Metrics()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # trust_env=False: backends are cluster-internal; never route them
        # through a proxy from the environment.
        app.state.client = httpx.AsyncClient(
            transport=transport,
            timeout=settings.backend_timeout_s,
            trust_env=False,
        )
        yield
        await app.state.client.aclose()

    app = FastAPI(title="llm-inference-platform gateway", lifespan=lifespan)
    app.state.scheduler = scheduler
    app.state.router = router
    app.state.quotas = quotas
    app.state.metrics = metrics

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz():
        healthy = [b.name for b in router.backends if b.healthy]
        if not healthy:
            return JSONResponse({"status": "no healthy backends"}, status_code=503)
        return {"status": "ready", "backends": healthy}

    @app.get("/metrics")
    async def metrics_endpoint():
        metrics.in_flight.set(scheduler.in_flight)
        metrics.queue_depth.set(scheduler.queue_depth)
        return Response(
            metrics.exposition(), media_type="text/plain; version=0.0.4"
        )

    @app.get("/v1/models")
    async def models():
        return {
            "object": "list",
            "data": [
                {"id": b.model or b.name, "object": "model", "owned_by": b.name}
                for b in router.backends
            ],
        }

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request):
        tenant = settings.api_keys.authenticate(request.headers.get("authorization"))
        if tenant is None:
            return JSONResponse(
                {"error": {"message": "invalid API key", "type": "auth_error"}},
                status_code=401,
            )
        try:
            quotas.check_request(tenant)
        except QuotaExceeded as exc:
            metrics.requests.labels(
                tenant=tenant.name,
                traffic_class=tenant.traffic_class.value,
                status="429",
            ).inc()
            return JSONResponse(
                {"error": {"message": str(exc), "type": "quota_error"}},
                status_code=429,
            )

        body = await request.json()
        traffic_class = TrafficClass.parse(
            request.headers.get("x-traffic-class"), tenant.traffic_class
        )
        stream = bool(body.get("stream"))
        prefix = _prompt_prefix(body)
        client: httpx.AsyncClient = request.app.state.client

        try:
            waited = await scheduler.acquire(
                traffic_class, timeout=settings.queue_timeout_s
            )
        except (QueueFull, QueueTimeout) as exc:
            metrics.requests.labels(
                tenant=tenant.name,
                traffic_class=traffic_class.value,
                status="429",
            ).inc()
            return JSONResponse(
                {"error": {"message": str(exc), "type": "overloaded"}},
                status_code=429,
                headers={"Retry-After": "1"},
            )
        metrics.queue_wait.labels(traffic_class=traffic_class.value).observe(waited)

        try:
            backend = router.choose(prefix)
        except NoHealthyBackend as exc:
            await scheduler.release(traffic_class)
            return JSONResponse(
                {"error": {"message": str(exc), "type": "no_backend"}},
                status_code=503,
            )
        backend.in_flight += 1
        started = time.monotonic()
        url = f"{backend.url}/v1/chat/completions"

        async def finish(status: str, tokens: int = 0) -> None:
            backend.in_flight -= 1
            await scheduler.release(traffic_class)
            metrics.requests.labels(
                tenant=tenant.name,
                traffic_class=traffic_class.value,
                status=status,
            ).inc()
            if tokens:
                quotas.record_tokens(tenant, tokens)
                metrics.tokens.labels(tenant=tenant.name).inc(tokens)

        if stream:
            async def gen():
                first = True
                status = "200"
                try:
                    async with client.stream("POST", url, json=body) as resp:
                        status = str(resp.status_code)
                        async for chunk in resp.aiter_bytes():
                            if first and chunk:
                                metrics.ttft.labels(
                                    traffic_class=traffic_class.value,
                                    backend=backend.name,
                                ).observe(time.monotonic() - started)
                                first = False
                            yield chunk
                except httpx.HTTPError:
                    status = "502"
                    yield b'data: {"error": {"message": "backend error"}}\n\n'
                finally:
                    await finish(status)

            return StreamingResponse(gen(), media_type="text/event-stream")

        try:
            resp = await client.post(url, json=body)
        except httpx.HTTPError as exc:
            await finish("502")
            return JSONResponse(
                {"error": {"message": f"backend error: {exc}", "type": "backend"}},
                status_code=502,
            )
        metrics.ttft.labels(
            traffic_class=traffic_class.value, backend=backend.name
        ).observe(time.monotonic() - started)
        tokens = 0
        try:
            usage = resp.json().get("usage") or {}
            tokens = int(usage.get("total_tokens") or 0)
        except Exception:
            pass
        await finish(str(resp.status_code), tokens)
        return Response(
            content=resp.content,
            status_code=resp.status_code,
            media_type=resp.headers.get("content-type", "application/json"),
        )

    return app


def main() -> None:  # pragma: no cover
    import uvicorn

    uvicorn.run(create_app(Settings.from_env()), host="0.0.0.0", port=8080)


if __name__ == "__main__":  # pragma: no cover
    main()
