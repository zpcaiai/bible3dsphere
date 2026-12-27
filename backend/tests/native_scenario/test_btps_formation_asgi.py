"""Exercise the actual route's ASGI envelope independently of PG-backed API tests."""
from __future__ import annotations

from fastapi import APIRouter, FastAPI, Response
from fastapi.testclient import TestClient
import pytest
from starlette.types import Message, Receive, Scope, Send

from routers.ai_formation import router


class _ChunkedResponse(Response):
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        start: Message = {"type": "http.response.start", "status": 202}
        if scope["path"] == "/multiple":
            start["headers"] = (
                (b"cache-control", b"public"),
                (b"set-cookie", b"first=1"),
                (b"cache-control", b"max-age=3600"),
                (b"set-cookie", b"second=2"),
            )
        await send(start)
        await send({"type": "http.response.body", "body": b"one", "more_body": True})
        await send({"type": "http.response.body", "body": b"two"})


@pytest.mark.parametrize("path", ["/omitted", "/multiple"])
def test_cache_headers_preserve_optional_start_headers_and_streaming_body(path):
    app = FastAPI()
    routes = APIRouter(route_class=router.route_class)

    @routes.get(path)
    async def stream() -> Response:
        return _ChunkedResponse()

    app.include_router(routes)
    with TestClient(app) as client:
        response = client.get(path)
    assert response.status_code == 202
    assert response.content == b"onetwo"
    assert response.headers.get_list("cache-control") == ["no-store"]
    cookies = ["first=1", "second=2"] if path == "/multiple" else []
    assert response.headers.get_list("set-cookie") == cookies
