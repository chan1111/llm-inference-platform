import httpx
from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.config import demo_settings

BODY = {
    "model": "mock",
    "messages": [{"role": "user", "content": "hello"}],
}


def make_client(handler):
    transport = httpx.MockTransport(handler)
    app = create_app(demo_settings(), transport=transport)
    return TestClient(app)


def ok_handler(request):
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-test",
            "choices": [{"message": {"role": "assistant", "content": "hi"}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
        },
    )


def test_chat_completion_happy_path_and_metrics():
    with make_client(ok_handler) as client:
        resp = client.post(
            "/v1/chat/completions",
            json=BODY,
            headers={"Authorization": "Bearer sk-demo-interactive"},
        )
        assert resp.status_code == 200
        assert resp.json()["choices"][0]["message"]["content"] == "hi"

        metrics = client.get("/metrics")
        assert metrics.status_code == 200
        assert "gateway_requests_total" in metrics.text
        assert client.get("/healthz").json() == {"status": "ok"}
        assert client.get("/readyz").status_code == 200


def test_invalid_api_key_rejected():
    with make_client(ok_handler) as client:
        resp = client.post(
            "/v1/chat/completions",
            json=BODY,
            headers={"Authorization": "Bearer nope"},
        )
        assert resp.status_code == 401


def test_backend_error_maps_to_502():
    def failing(request):
        raise httpx.ConnectError("refused", request=request)

    with make_client(failing) as client:
        resp = client.post(
            "/v1/chat/completions",
            json=BODY,
            headers={"Authorization": "Bearer sk-demo-batch"},
        )
        assert resp.status_code == 502


def test_streaming_passthrough():
    def streaming(request):
        return httpx.Response(
            200,
            content=b'data: {"choices": [{"delta": {"content": "hi"}}]}\n\n'
            b"data: [DONE]\n\n",
            headers={"content-type": "text/event-stream"},
        )

    with make_client(streaming) as client:
        resp = client.post(
            "/v1/chat/completions",
            json={**BODY, "stream": True},
            headers={"Authorization": "Bearer sk-demo-interactive"},
        )
        assert resp.status_code == 200
        assert "[DONE]" in resp.text
