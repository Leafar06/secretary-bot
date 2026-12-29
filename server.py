import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path
import re
import sys
import webbrowser
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import BaseModel, Field, ValidationError
from auth import SESSION_TTL, Throttled

from storage import Store, Settings, PROMPT_FIELDS
from bot import Bot
from presets import Template
from providers import Problem, configure, models

ROOT = Path(__file__).resolve().parent
DEFAULT_DATA = Path(os.getenv("LOCALAPPDATA") or Path.home() / ".local/share") / "SecretaryBot"
DATA = Path(os.getenv("SECRETARY_DATA_DIR") or DEFAULT_DATA)
PORT = 8765


class Login(BaseModel):
    code: str = Field(pattern=r"^[0-9]{8}$")


class PasswordLogin(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(min_length=1, max_length=256)


class PasswordChange(BaseModel):
    current: str = Field(default="", max_length=256)
    password: str = Field(min_length=4, max_length=256)


AI_FIELDS = {"provider", "model", "base_url", "protocol", "temperature", "max_tokens",
             "context", "limit", "daily_requests", "key"}


def apply_settings(current, patch):
    try:
        return Settings.model_validate(current.model_dump() | patch)
    except ValidationError:
        raise Problem("Проверьте заполнение полей и название модели.") from None


def create_app(folder=DATA, transport=None):
    public = os.getenv("SECRETARY_PUBLIC_ORIGIN", "").rstrip("/").lower()
    if public and not re.fullmatch(r"https://[a-z0-9.-]+(?::[0-9]{1,5})?", public):
        raise ValueError("SECRETARY_PUBLIC_ORIGIN должен содержать HTTPS-адрес без пути.")

    @asynccontextmanager
    async def lifespan(app):
        store = Store(folder)
        store.access.prepare_password()
        async with httpx.AsyncClient(transport=transport, trust_env=False) as client:
            app.state.bot = Bot(store, client)
            app.state.control = asyncio.Lock()
            store.event("Локальный сервер запущен", "ok")
            if store.running() and store.settings.owner and store.settings.token:
                try:
                    await app.state.bot.start()
                except Problem as exc:
                    app.state.bot.error = str(exc)
            try:
                yield
            finally:
                await app.state.bot.stop(shutdown=True)
                store.db.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def guard(request: Request, next_handler):
        host = request.headers.get("host", "").lower()
        secure = bool(public and f"https://{host}" == public)
        if secure:
            if request.headers.get("x-forwarded-proto") != "https":
                return JSONResponse({}, 403)
        elif host not in (f"127.0.0.1:{PORT}", f"localhost:{PORT}"):
            return JSONResponse({}, 403)
        path = request.scope["path"]
        if path.startswith("/api/"):
            origin = public if secure else f"http://{host}"
            if (request.headers.get("x-secretary") != "panel"
                    or request.headers.get("origin", origin) != origin
                    or request.headers.get("sec-fetch-site", "same-origin") not in {"same-origin", "none"}):
                return JSONResponse({}, 403)
            name = "__Host-secretary" if secure else "secretary_local"
            token = request.cookies.get(name)
            request.state.origin = origin
            request.state.token = token
            request.state.cookie = dict(key=name, path="/" if secure else "/api",
                                        httponly=True, secure=secure, samesite="strict")
            if path not in {"/api/login", "/api/password-login"} and not app.state.bot.store.access.valid(token, origin):
                return JSONResponse({"detail": "Войдите в панель."}, 401, headers={"Cache-Control": "no-store"})
        response = await next_handler(request)
        response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'"
        response.headers["Cache-Control"] = "no-store" if request.url.path.startswith("/api/") else "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(Throttled)
    async def blocked(request, exc):
        return JSONResponse({"detail": "Слишком много попыток. Подождите 5 минут или войдите по коду."}, 429)

    def signed_in(request, token, *, warn_password=False):
        response = JSONResponse({"ok": True, "warnPassword": warn_password})
        response.set_cookie(value=token, max_age=SESSION_TTL, **request.state.cookie)
        return response

    @app.post("/api/login")
    async def login(request: Request, data: Login):
        token = app.state.bot.store.access.exchange(data.code, request.state.origin)
        if not token:
            return JSONResponse({"detail": "Код неверный или истёк. Запросите новый код."}, 401)
        return signed_in(request, token)

    @app.post("/api/password-login")
    async def password_login(request: Request, data: PasswordLogin):
        token = await app.state.bot.store.access.sign_in(data.username, data.password, request.state.origin)
        if not token:
            return JSONResponse({"detail": "Неверный логин или пароль."}, 401)
        return signed_in(request, token, warn_password=data.password == "password")

    @app.post("/api/password")
    async def password(request: Request, data: PasswordChange):
        if not data.password.strip():
            raise Problem("Пароль не может состоять из одних пробелов.")
        token = await app.state.bot.store.access.set_password(
            request.state.token, request.state.origin, data.current, data.password)
        if not token:
            raise Problem("Проверьте текущий пароль или войдите заново по коду.")
        return signed_in(request, token)

    @app.post("/api/logout")
    async def logout(request: Request):
        app.state.bot.store.access.logout(request.state.token)
        response = JSONResponse({"ok": True})
        response.delete_cookie(**request.state.cookie)
        return response

    @app.exception_handler(Problem)
    async def problem(request, exc):
        return JSONResponse({"detail": str(exc)}, 400)

    @app.exception_handler(RequestValidationError)
    async def validation(request, exc):
        return JSONResponse({"detail": "Проверьте формат и длину полей."}, 422)

    @app.get("/health")
    async def health():
        app.state.bot.store.db.execute("SELECT 1 FROM settings LIMIT 1").fetchone()
        if not (ROOT / "dist/index.html").is_file():
            return JSONResponse({"ok": False}, 503)
        return {"ok": True}

    @app.get("/api/state")
    async def state(request: Request):
        bot = app.state.bot
        store = bot.store
        cfg = store.settings
        return {"config": cfg.model_dump(exclude={"token", "key", "owner"}),
                "hasPassword": store.access.has_password(),
                "initialPassword": store.access.initial_password(),
                "recentCode": store.access.recent_code(request.state.token),
                "pairing": bot.pairing.public() if bot.pairing else None,
                "hasKey": bool(cfg.key), "hasToken": bool(cfg.token),
                "status": bot.status, "error": bot.error, "aiError": bot.ai_error,
                "canConnect": bot.can_connect, "secretaryError": bot.secretary_error,
                "secretary": bot.secretary.public() if bot.secretary else None,
                "canJoin": bot.can_join, "canRead": bot.can_read}

    @app.post("/api/settings/{section}")
    async def save(request: Request, section: Literal["telegram", "ai", "persona"], patch: dict):
        previous = {}
        if section == "persona":
            previous = patch.pop("previousPrompts", {})
            if not isinstance(previous, dict) or not previous.keys() <= PROMPT_FIELDS:
                raise Problem("Проверьте формат промптов.")
            if "previousPrompt" in patch:
                previous["prompt"] = patch.pop("previousPrompt")
        fields = {"telegram": {"token", "owner_username"}, "ai": AI_FIELDS,
                  "persona": {"name", "welcome"} | PROMPT_FIELDS}
        if not patch or not patch.keys() <= fields[section]:
            raise Problem("Неизвестные настройки.")
        bot = app.state.bot
        async with app.state.control, bot.lock:
            current = bot.store.settings
            if any(key in patch and old != getattr(current, key) for key, old in previous.items()):
                raise Problem("Промпт изменён в другом окне или в Telegram. Сверьте текст перед сохранением.")
            cfg = apply_settings(current, patch)
            if section == "telegram":
                if bot.task:
                    raise Problem("Перед изменением токена или владельца остановите бота.")
                if patch != {"token": ""}:
                    name = cfg.owner_username.removeprefix("@")
                    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]{20,}", cfg.token):
                        raise Problem("Проверьте токен бота.")
                    if not re.fullmatch(r"[a-zA-Z0-9_]{1,32}", name) or name.isdigit():
                        raise Problem("Укажите свой @username из настроек Telegram.")
                    await bot.start(pair_token=cfg.token, owner_username=name)
                    return {"ok": True}
                cfg.username = cfg.owner = cfg.owner_username = ""
            if section == "ai":
                configure(current, cfg, patch)
                if not cfg.key and patch != {"key": ""}:
                    raise Problem("Введите API-ключ.")
                bot.ai_error = ""
            bot.store.save(cfg, keep_session=request.state.token)
        return {"ok": True}

    @app.get("/api/presets")
    async def presets():
        return list(app.state.bot.presets.items())

    @app.post("/api/presets")
    async def add_preset(template: Template):
        return app.state.bot.presets.save(template)

    @app.post("/api/presets/{key}/edit")
    async def edit_preset(key: str, template: Template):
        return app.state.bot.presets.save(template, key)

    @app.post("/api/presets/{key}/remove")
    async def remove_preset(key: str):
        app.state.bot.presets.remove(key)
        return {"ok": True}

    @app.post("/api/context/clear")
    async def clear_context(request: Request):
        bot = app.state.bot
        async with bot.lock:
            if not bot.store.access.valid(request.state.token, request.state.origin):
                return JSONResponse({"detail": "Войдите в панель."}, 401)
            bot.store.forget()
        return {"ok": True}

    @app.post("/api/models")
    async def catalog(patch: dict):
        if not patch.keys() <= {"provider", "base_url", "protocol", "key"}:
            raise Problem("Проверьте параметры провайдера.")
        bot = app.state.bot
        current = bot.store.settings
        cfg = configure(current, apply_settings(current, patch), patch)
        return await models(bot.client, cfg)

    @app.post("/api/telegram/groups")
    async def groups(action: Literal["check", "enable"]):
        async with app.state.control:
            bot = app.state.bot
            token = bot.store.settings.token
            if not token or bot.pairing:
                raise Problem("Сначала подтвердите привязку Telegram.")
            if action == "enable":
                try:
                    await bot.tg(token, "setMySettings", can_join_groups=True, can_read_all_group_messages=True)
                except Problem:
                    raise Problem("Telegram не принял настройки. Откройте @BotFather и используйте /setjoingroups и /setprivacy.") from None
            await bot.identify(token)
        return {"ok": True}

    @app.post("/api/telegram/secretary")
    async def secretary(action: Literal["check", "enable"]):
        async with app.state.control:
            bot = app.state.bot
            token = bot.store.settings.token
            if not token or bot.pairing:
                raise Problem("Сначала подтвердите привязку Telegram.")
            if action == "enable":
                try:
                    await bot.tg(token, "setMySettings", can_connect_to_business=True)
                except Problem:
                    raise Problem("Включите Secretary Mode в настройках бота в @BotFather.") from None
            await bot.identify(token)
            if bot.secretary:
                await bot.check_connection(bot.secretary.connection_id)
        return {"ok": True}

    @app.post("/api/telegram/{action}")
    async def telegram(action: Literal["start", "stop"]):
        async with app.state.control:
            bot = app.state.bot
            if action == "start":
                await bot.start()
            else:
                await bot.stop()
        return {"ok": True}

    app.mount("/", StaticFiles(directory=ROOT / "dist", html=True, check_dir=False))
    return app


async def run():
    import uvicorn
    address = f"http://127.0.0.1:{PORT}/"
    marker = DATA / "stop.request"
    existing = False
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
            result = await client.get(address + "health")
            existing = result.is_success and result.json().get("ok")
    except httpx.ConnectError:
        pass
    if "--stop" in sys.argv:
        if existing:
            marker.touch()
            print("Остановка локального сервера…")
        else:
            print("Сервер уже остановлен.")
        return
    if existing:
        if "--open" in sys.argv:
            webbrowser.open(address)
        print("Сервер уже работает.", address)
        return
    if not (ROOT / "dist/index.html").is_file():
        raise SystemExit("Сначала выполните npm.cmd run build")
    config = uvicorn.Config(create_app(), host="127.0.0.1", port=PORT,
                            access_log=False, proxy_headers=False)
    server = uvicorn.Server(config)
    marker.unlink(missing_ok=True)
    task = asyncio.create_task(server.serve())
    while not server.started and not task.done():
        await asyncio.sleep(.1)
    if server.started and "--open" in sys.argv:
        webbrowser.open(address)
    while not task.done():
        if marker.exists():
            server.should_exit = True
            marker.unlink(missing_ok=True)
            break
        await asyncio.sleep(.8)
    await task


if __name__ == "__main__":
    asyncio.run(run())
