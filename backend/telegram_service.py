"""Telegram Bot API worker. In Compose only the backend can open its Unix socket."""
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import re

from fastapi import FastAPI, HTTPException, Request, Response
import httpx

SOCKET = "/ipc/private/telegram.sock"
UPDATES = ["message", "business_connection", "business_message"]
METHODS = {"getMe", "getWebhookInfo", "getUpdates", "getBusinessConnection", "readBusinessMessage",
           "sendMessage", "getFile", "setMySettings"}
MAX_BYTES = 8 * 1024 * 1024
FILE_PATH = re.compile(r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.[a-zA-Z0-9]+")


def authorization(request):
    match = re.fullmatch(r"Bearer ([0-9]+:[A-Za-z0-9_-]{20,})", request.headers.get("authorization", ""))
    if not match:
        raise HTTPException(403)
    return match[1]


async def poll(request, client, url, offset):
    # Stop the upstream long poll as soon as the backend cancels it (stop/rebind).
    async def disconnected():
        while (await request.receive())["type"] != "http.disconnect":
            pass

    payload = {"offset": offset, "timeout": 20, "allowed_updates": UPDATES}
    tasks = [asyncio.create_task(client.post(url, json=payload)), asyncio.create_task(disconnected())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if tasks[0] in done:
            return tasks[0].result()
        raise HTTPException(499)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def create_worker(transport=None):
    @asynccontextmanager
    async def lifespan(app):
        async with httpx.AsyncClient(transport=transport, trust_env=False, timeout=40,
                                     follow_redirects=False) as client:
            app.state.client = client
            yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/health")
    async def health():
        return {"ok": True}

    @app.post("/bot/{method}")
    async def method_call(method: str, request: Request):
        token = authorization(request)
        if method not in METHODS:
            raise HTTPException(404)
        try:
            data = await request.json()
            if not isinstance(data, dict):
                raise HTTPException(400)
            url = f"https://api.telegram.org/bot{token}/{method}"
            client = app.state.client
            if method == "getUpdates":
                result = await poll(request, client, url, data.get("offset", 0))
            else:
                result = await client.post(url, json=data)
            # Preserve rejection status for Telegram HTML fallback without forwarding diagnostics.
            if not result.is_success:
                return Response(status_code=result.status_code)
            return Response(result.content, media_type="application/json")
        except (httpx.HTTPError, ValueError):
            raise HTTPException(502) from None

    @app.post("/file")
    async def file(request: Request):
        token = authorization(request)
        try:
            payload = await request.json()
            path = payload.get("path") if isinstance(payload, dict) else None
            if not isinstance(path, str) or not FILE_PATH.fullmatch(path):
                raise HTTPException(400)
            url = f"https://api.telegram.org/file/bot{token}/{path}"
            async with app.state.client.stream("GET", url, headers={"Accept-Encoding":"identity"},
                                               timeout=15) as result:
                if not result.is_success or result.headers.get("content-encoding", "identity") != "identity":
                    raise HTTPException(502)
                data = bytearray()
                async for chunk in result.aiter_bytes(65536):
                    if len(data) + len(chunk) > MAX_BYTES:
                        raise HTTPException(413)
                    data.extend(chunk)
                return Response(bytes(data), media_type="application/octet-stream")
        except (httpx.HTTPError, ValueError):
            raise HTTPException(502) from None

    return app


if __name__ == "__main__":
    import uvicorn
    path = Path(SOCKET)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    if path.is_socket():
        path.unlink()
    uvicorn.run(create_worker(), uds=SOCKET, access_log=False, proxy_headers=False, log_level="warning")
