import asyncio
from contextlib import AsyncExitStack, asynccontextmanager, suppress
import os
from pathlib import Path
import re
import sys
import webbrowser
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import BaseModel, Field, ValidationError
from backend.auth import SESSION_TTL, Throttled

from backend.storage import Store, Settings, PROMPT_FIELDS, AlertRules, MemoryLimits
from backend.alerts import AlertEngine, deliver
from backend.bot import Bot
from backend.telegram_service import SOCKET
from backend.dashboard import Overview, events, docker_snapshot
from backend.finance import Finance, account_id
from backend.operations import Operations, HostAction, Confirmation, Diagnosis
from backend.administrator import report
from backend.docker_actions import attach, bridge
from backend.presets import Template
from backend.providers import Problem, configure, models

STATIC = Path(__file__).resolve().parents[1] / "frontend" / "dist"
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


class AlertUpdate(BaseModel, extra="forbid"):
    alerts: AlertRules
    previousAlerts: AlertRules


class DockerTarget(BaseModel, extra="forbid"):
    id: str = Field(pattern=r"^[0-9a-f]{64}$")


class DockerPermission(DockerTarget):
    access: Literal["view", "panel", "both"]


class DockerCommand(DockerTarget):
    action: Literal["start", "stop", "restart"]


class DockerConfirm(BaseModel, extra="forbid"):
    code: str = Field(pattern=r"^[0-9a-f]{10}$")


class ContactPrompt(BaseModel, extra="forbid"):
    uid: str = Field(pattern=r"^[1-9][0-9]{0,15}$")
    prompt: str = Field(max_length=8000)
    previous: str = Field(max_length=8000)


class MemoryUpdate(MemoryLimits):
    previous: MemoryLimits | None = None


class ClearTarget(BaseModel, extra="forbid"):
    target: str = Field("all", pattern=r"^(all|private|business|group|(private|business):[0-9]{1,16}|group:-?[0-9]{1,16}:[0-9]{1,16})$")


AI_FIELDS = {"search_mode", "provider", "model", "base_url", "protocol", "temperature", "max_tokens", "voice_mode", "voice_minutes",
             "context", "limit", "daily_requests", "key"}
ADMIN_OPTIONS = {"admin_enabled", "admin_sources", "admin_ai", "admin_private"}


def apply_settings(current, patch):
    try:
        return Settings.model_validate(current.model_dump() | patch)
    except ValidationError:
        raise Problem("Проверьте заполнение полей и название модели.") from None


def create_app(folder=DATA, transport=None):
    api_only = os.getenv("SECRETARY_API_ONLY") == "1"
    use_worker = os.getenv("SECRETARY_TELEGRAM_WORKER") == "1"
    public = os.getenv("SECRETARY_PUBLIC_ORIGIN", "").rstrip("/").lower()
    secured = bool(public or os.getenv("SECRETARY_SERVER")=="1" or os.getenv("SECRETARY_HOST")
                   and os.getenv("SECRETARY_PREVIEW")!="1")
    if public and not re.fullmatch(r"https://[a-z0-9.-]+(?::[0-9]{1,5})?", public):
        raise ValueError("SECRETARY_PUBLIC_ORIGIN должен содержать HTTPS-адрес без пути.")

    @asynccontextmanager
    async def lifespan(app):
        store = Store(folder)
        store.access.prepare_password(server=secured)
        async with AsyncExitStack() as stack:
            client = await stack.enter_async_context(httpx.AsyncClient(transport=transport, trust_env=False))
            telegram = None
            if use_worker:
                telegram = await stack.enter_async_context(httpx.AsyncClient(
                    base_url="http://telegram", transport=httpx.AsyncHTTPTransport(uds=SOCKET), trust_env=False))
            app.state.overview = Overview(folder)
            app.state.overview.sample()
            app.state.bot = Bot(store, client, app.state.overview, telegram=telegram)
            app.state.control = asyncio.Lock()
            store.event("Панель управления запущена", "ok")
            collector = asyncio.create_task(app.state.overview.collect())
            app.state.alerts = AlertEngine(app.state.bot)
            watcher = asyncio.create_task(app.state.alerts.run())
            app.state.finance = Finance(store, client)
            app.state.bot.finance = app.state.finance
            app.state.operations = Operations()
            app.state.bot.resume()

            async def expire_history():
                while True:
                    await asyncio.sleep(300)
                    async with app.state.bot.lock:
                        store.expire_context()

            cleanup = asyncio.create_task(expire_history())
            balances = asyncio.create_task(app.state.finance.collect())
            try:
                yield
            finally:
                cleanup.cancel()
                with suppress(asyncio.CancelledError):
                    await cleanup
                balances.cancel()
                with suppress(asyncio.CancelledError):
                    await balances
                watcher.cancel()
                with suppress(asyncio.CancelledError):
                    await watcher
                collector.cancel()
                with suppress(asyncio.CancelledError):
                    await collector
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

    async def stop_revoked_pairing():
        bot = app.state.bot
        if bot.pairing:
            async with app.state.control:
                if bot.pairing and not bot.pairing.valid(bot.store.access):
                    await bot.stop()

    async def signed_in(request, token, *, warn_password=False):
        access = app.state.bot.store.access
        if access.valid(request.state.token, request.state.origin):
            access.logout(request.state.token)
        await stop_revoked_pairing()
        response = JSONResponse({"ok": True, "warnPassword": warn_password})
        response.set_cookie(value=token, max_age=SESSION_TTL, **request.state.cookie)
        return response

    @app.post("/api/login")
    async def login(request: Request, data: Login):
        token = app.state.bot.store.access.exchange(data.code, request.state.origin)
        if not token:
            return JSONResponse({"detail": "Код неверный или истёк. Запросите новый код."}, 401)
        app.state.bot.store.event("Вход в панель по коду", "ok")
        return await signed_in(request, token)

    @app.post("/api/password-login")
    async def password_login(request: Request, data: PasswordLogin):
        token = await app.state.bot.store.access.sign_in(data.username, data.password, request.state.origin)
        if not token:
            return JSONResponse({"detail": "Неверный логин или пароль."}, 401)
        app.state.bot.store.event("Вход в панель по паролю", "ok")
        return await signed_in(request, token, warn_password=data.password == "password")

    @app.post("/api/password")
    async def password(request: Request, data: PasswordChange):
        if secured and data.password.strip().lower()=="password":
            raise Problem("Задайте собственный пароль для этой установки.")
        if not data.password.strip():
            raise Problem("Пароль не может состоять из одних пробелов.")
        token = await app.state.bot.store.access.set_password(
            request.state.token, request.state.origin, data.current, data.password)
        if not token:
            raise Problem("Проверьте текущий пароль или войдите заново по коду.")
        app.state.bot.store.event("Пароль панели изменён", "ok")
        return await signed_in(request, token)

    @app.post("/api/logout")
    async def logout(request: Request):
        app.state.bot.store.access.logout(request.state.token)
        await stop_revoked_pairing()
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
        # Check the local transport only. Telegram and model outages must not block the UI.
        worker = app.state.bot.telegram
        if worker is not None:
            try:
                response = await worker.get("/health", timeout=1.5)
                if not response.is_success or response.json() != {"ok": True}:
                    return JSONResponse({"ok": False}, 503)
            except (httpx.HTTPError, ValueError):
                return JSONResponse({"ok": False}, 503)
        if not api_only and not (STATIC / "index.html").is_file():
            return JSONResponse({"ok": False}, 503)
        return {"ok": True}

    @app.get("/api/state")
    async def state(request: Request, view: Literal["overview", "events", "monitor", "docker", "alerts", "finance",
                                                   "maintenance", "updates"] | None = None,
                    days: int = 7):
        bot = app.state.bot
        store = bot.store
        cfg = store.settings
        extra = {}
        if view == "overview":
            extra["overview"] = app.state.overview.snapshot(store.db)
        elif view == "events":
            extra["events"] = events(store.db, 100)
        elif view == "finance":
            extra["finance"] = app.state.finance.report(days)
        elif view in ("maintenance", "updates"):
            extra["host"] = app.state.operations.status()
        elif view == "monitor":
            extra["monitor"] = app.state.overview.system_snapshot()
        elif view == "docker":
            fleet, worker = await asyncio.to_thread(lambda: (docker_snapshot(), bridge()))
            check_session(request)
            cfg = store.settings
            attach(fleet, worker, cfg.docker_access)
            extra["fleet"] = fleet
        elif view == "alerts":
            extra["alertStatus"] = app.state.alerts.public()
        recent_code = store.access.recent_code(request.state.token)
        return {**extra, "config": cfg.model_dump(exclude={"token", "key", "owner", "detached_owner", "docker_access"}),
                "preview": os.getenv("SECRETARY_PREVIEW") == "1",
                "hasPassword": store.access.has_password(),
                "initialPassword": store.access.initial_password(),
                "recentCode": recent_code,
                "telegramProofRequired": cfg.needs_telegram_proof(recent_code) or (secured and not recent_code),
                "pairing": bot.pairing.public(store.access.digest(request.state.token)) if bot.pairing else None,
                "hasKey": bool(cfg.key), "hasToken": bool(cfg.token), "voiceSeconds": store.voice_today(),
                "status": bot.status, "error": bot.error, "aiError": bot.ai_error,
                "canConnect": bot.can_connect, "secretaryError": bot.secretary_error,
                "secretary": bot.secretary.public() if bot.secretary else None,
                "canJoin": bot.can_join, "canRead": bot.can_read}

    @app.get("/api/admin/report")
    async def preview_report(request: Request, source: Literal["all", "server", "docker"]):
        text, _ = await report(app.state.overview, source)
        check_session(request)
        return {"text": text}

    def check_session(request: Request):
        # A queued request may outlive the session checked by the middleware.
        if not app.state.bot.store.access.valid(request.state.token, request.state.origin):
            raise HTTPException(status_code=401, detail="Войдите в панель.")

    def authorize_host(request, action):
        check_session(request)
        if action != "check" and not app.state.bot.store.access.recent_code(request.state.token):
            raise HTTPException(403, "Для обслуживания войдите по одноразовому коду в течение последних пяти минут.")

    @app.post("/api/host/prepare")
    async def host_prepare(request: Request, data: HostAction):
        authorize_host(request, data.action)
        return app.state.operations.prepare(actor(request), data.action)

    @app.post("/api/host/confirm")
    async def host_confirm(request: Request, data: Confirmation):
        check_session(request)
        app.state.operations.confirm(actor(request), data.code, app.state.bot.store,
                                     lambda action: authorize_host(request, action))
        return {"ok": True}

    @app.post("/api/admin/diagnose")
    async def diagnose(request: Request, data: Diagnosis):
        bot = app.state.bot
        cfg = bot.store.settings
        if not (cfg.admin_enabled and cfg.admin_ai and cfg.key):
            raise Problem("Включите администратора, разбор с нейросетью и подключите API-ключ.")
        def validate():
            check_session(request)
            if bot.store.access.contains_code(data.question):
                raise Problem("Код входа нельзя отправлять нейросети. Введите его в форме авторизации.")

        text = await bot.admin_answer(cfg, "all", data.question or "Проведи диагностику.", validate=validate)
        check_session(request)
        return {"text":text}

    @app.post("/api/finance/refresh")
    async def refresh_balance(request: Request):
        await app.state.finance.refresh(lambda: check_session(request))
        check_session(request)
        return {"ok": True}

    @app.post("/api/docker/access")
    async def docker_access(request: Request, data: DockerPermission):
        bot = app.state.bot
        async with app.state.control, bot.lock:
            check_session(request)
            await bot.docker.access(data.id, data.access, lambda: check_session(request))
        return {"ok": True}

    def actor(request):
        return "panel:" + app.state.bot.store.access.digest(request.state.token).hex()

    @app.post("/api/docker/prepare")
    async def prepare_docker(request: Request, data: DockerCommand):
        return await app.state.bot.docker.prepare(actor(request), data.id, data.action)

    @app.post("/api/docker/confirm")
    async def confirm_docker(request: Request, data: DockerConfirm):
        message = await app.state.bot.docker.confirm(actor(request), data.code, lambda: check_session(request))
        return {"message": message}

    @app.post("/api/docker/cancel")
    async def cancel_docker(request: Request, data: DockerConfirm):
        app.state.bot.docker.cancel(actor(request), data.code)
        return {"ok": True}

    @app.post("/api/settings/alerts")
    async def save_alerts(request: Request, data: AlertUpdate):
        bot = app.state.bot
        async with app.state.control, bot.lock:
            check_session(request)
            cfg = bot.store.settings
            if cfg.alerts != data.previousAlerts:
                raise HTTPException(status_code=409, detail="Правила изменились. Обновите форму.")
            rules = data.alerts
            updated = cfg.model_copy(update={"alerts": rules})
            if rules.enabled and not updated.has_alert_rules():
                raise Problem("Выберите хотя бы одно доступное правило.")
            if rules != cfg.alerts:
                bot.store.save(updated)
                bot.store.event("Обновлены правила уведомлений")
        return {"ok": True}

    @app.post("/api/alerts/test")
    async def test_alert(request: Request):
        async with app.state.control:
            check_session(request)
            await deliver(app.state.bot, "🔔 Проверка уведомлений\nБот-администратор может отправлять вам сообщения.")
            app.state.bot.store.event("Отправлено проверочное уведомление в Telegram", "ok")
        return {"ok": True}

    @app.post("/api/settings/{section}")
    async def save(request: Request, section: Literal["telegram", "ai", "persona", "admin"], patch: dict):
        previous = {}
        admin_base = None
        voice_base = None
        if section == "ai" and "previousVoice" in patch:
            voice_base = patch.pop("previousVoice")
            if not isinstance(voice_base, dict):
                raise Problem("Проверьте настройки голосовых сообщений.")
        if section == "admin":
            # Full forms in an old browser tab lack a baseline. Don't let them reset permissions.
            if "previousAdmin" in patch or ("previousPrompts" in patch and ADMIN_OPTIONS <= patch.keys()):
                admin_base = patch.pop("previousAdmin", {})
                if not isinstance(admin_base, dict):
                    raise Problem("Проверьте настройки администратора.")
        if section in ("persona", "admin"):
            allowed = PROMPT_FIELDS if section == "persona" else {"admin_prompt"}
            previous = patch.pop("previousPrompts", {})
            if not isinstance(previous, dict) or not previous.keys() <= allowed:
                raise Problem("Проверьте формат промптов.")
            if section == "persona" and "previousPrompt" in patch:
                previous["prompt"] = patch.pop("previousPrompt")
        fields = {"telegram": {"token", "owner_username"}, "ai": AI_FIELDS,
                  "admin": ADMIN_OPTIONS | {"admin_prompt"},
                  "persona": {"name", "welcome"} | PROMPT_FIELDS}
        if not patch or not patch.keys() <= fields[section]:
            raise Problem("Неизвестные настройки.")
        bot = app.state.bot
        async with app.state.control, bot.lock:
            check_session(request)
            current = bot.store.settings
            # The former AI form included the memory limit on every save, even when untouched.
            if section == "ai" and {"model", "context"} <= patch.keys() and patch["context"] != current.context:
                raise HTTPException(status_code=409, detail="Настройки памяти изменились. Обновите страницу.")
            if voice_base is not None and "search_mode" in voice_base:
                if voice_base.pop("search_mode") != current.search_mode:
                    raise HTTPException(status_code=409, detail="Настройки поиска изменились. Обновите форму.")
            if voice_base is not None and voice_base != current.model_dump(include={"voice_mode","voice_minutes"}):
                raise HTTPException(status_code=409, detail="Настройки голосовых изменились. Обновите форму.")
            if admin_base is not None and admin_base != current.model_dump(include=ADMIN_OPTIONS):
                raise HTTPException(status_code=409, detail="Настройки администратора изменились. Обновите форму.")
            if any(key in patch and old != getattr(current, key) for key, old in previous.items()):
                raise Problem("Промпт изменён в другом окне или в Telegram. Сверьте текст перед сохранением.")
            cfg = apply_settings(current, patch)
            if section == "admin" and cfg.admin_private and not cfg.admin_ai:
                raise Problem("Для разбора личных сообщений включите нейросеть.")
            if section == "telegram":
                if bot.task:
                    raise Problem("Перед изменением токена или владельца остановите бота.")
                def verify_owner():
                    check_session(request)
                    recent = bot.store.access.recent_code(request.state.token)
                    if current.needs_telegram_proof(recent) or (secured and not recent):
                        raise HTTPException(status_code=403, detail="Для привязки или отключения Telegram войдите заново по одноразовому коду.")

                verify_owner()
                if patch != {"token": ""}:
                    name = cfg.owner_username.removeprefix("@")
                    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]{20,}", cfg.token):
                        raise Problem("Проверьте токен бота.")
                    if not re.fullmatch(r"[a-zA-Z0-9_]{1,32}", name) or name.isdigit():
                        raise Problem("Укажите свой @username из настроек Telegram.")
                    await bot.start(pair_token=cfg.token, owner_username=name, validate=verify_owner,
                                    session=bot.store.access.digest(request.state.token), origin=request.state.origin)
                    return {"ok": True}
                cfg.username = cfg.owner = cfg.owner_username = ""
            if section == "ai":
                configure(current, cfg, patch)
                if not cfg.key and patch != {"key": ""}:
                    raise Problem("Введите API-ключ.")
                if cfg.provider != "deepseek" or not cfg.key:
                    cfg.voice_mode = "off"
                    cfg.search_mode = "owner"
                bot.ai_error = ""
                bot.api_failed = None
            bot.store.save(cfg, keep_digest=bot.store.access.digest(request.state.token))
            if account_id(current) != account_id(cfg):
                app.state.finance.error = ""
                app.state.finance.observed = None
                app.state.finance.available = None
                app.state.finance.changed.set()
            if section in ("admin", "telegram"):
                bot.docker.clear()
            bot.store.event({"telegram": "Telegram отключён", "ai": "Изменены настройки нейросети",
                             "admin": "Изменены настройки администратора",
                             "persona": "Изменено поведение бота"}[section])
        return {"ok": True}

    @app.get("/api/presets")
    async def presets():
        return list(app.state.bot.presets.items())

    @app.post("/api/presets")
    async def add_preset(request: Request, template: Template):
        check_session(request)
        return app.state.bot.presets.save(template)

    @app.post("/api/presets/{key}/edit")
    async def edit_preset(request: Request, key: str, template: Template):
        check_session(request)
        return app.state.bot.presets.save(template, key)

    @app.post("/api/presets/{key}/remove")
    async def remove_preset(request: Request, key: str):
        check_session(request)
        app.state.bot.presets.remove(key)
        return {"ok": True}

    @app.get("/api/contacts")
    async def contacts(request: Request):
        check_session(request)
        return app.state.bot.store.contacts()

    @app.post("/api/contacts")
    async def contact(request: Request, data: ContactPrompt):
        bot = app.state.bot
        async with bot.lock:
            check_session(request)
            if not bot.store.set_contact(data.uid, data.prompt.strip(), data.previous):
                raise HTTPException(status_code=409, detail="Контакт или промпт изменился. Обновите список.")
        return {"ok": True}

    @app.get("/api/context")
    async def context_list(request: Request):
        check_session(request)
        store = app.state.bot.store
        names = {item["uid"]: item["name"] for item in store.contacts()}
        result = []
        for channel in store.channels():
            kind, _, ident = channel.partition(":")
            if kind == "business":
                uid = ident.split(":")[-1]
                result.append({"target": "business:" + uid, "label": f"Секретарь · {names.get(uid, '')} ({uid})"})
            elif kind == "group":
                chat, _, topic = ident.partition(":")
                label = f"Группа {chat}" + (f" · тема {topic}" if topic and topic != "0" else "")
                result.append({"target": channel, "label": label})
            elif kind == "private":
                label = "Моя личка с ботом" if ident == store.settings.owner else f"Личный чат · {ident}"
                result.append({"target": channel, "label": label})
        return result

    @app.post("/api/context/settings")
    async def memory_settings(request: Request, data: MemoryUpdate):
        bot = app.state.bot
        async with bot.lock:
            check_session(request)
            current = bot.store.settings
            changes = data.model_dump(exclude_unset=True, exclude={"previous"})
            # Old full forms had no baseline. A stale save could permanently trim history.
            fields = set(MemoryLimits.model_fields)
            if ((data.previous is None and fields <= changes.keys())
                    or (data.previous is not None and data.previous.model_dump() != current.model_dump(include=fields))):
                raise HTTPException(status_code=409, detail="Настройки памяти изменились. Обновите форму.")
            bot.store.save(apply_settings(current, changes))
        return {"ok": True}

    @app.post("/api/context/clear")
    async def clear_context(request: Request, data: ClearTarget | None = None):
        bot = app.state.bot
        async with bot.lock:
            check_session(request)
            target = data.target if data else "all"
            if target.startswith("business:"):
                target = f"business:{bot.store.settings.owner}:{target.split(':')[1]}"
            bot.store.forget(None if target == "all" else target)
            bot.store.event("Контекст бота очищен")
        return {"ok": True}

    @app.post("/api/models")
    async def catalog(request: Request, patch: dict):
        check_session(request)
        if not patch.keys() <= {"provider", "base_url", "protocol", "key"}:
            raise Problem("Проверьте параметры провайдера.")
        bot = app.state.bot
        current = bot.store.settings
        cfg = configure(current, apply_settings(current, patch), patch)
        catalog = await models(bot.client, cfg)
        check_session(request)
        return catalog

    @app.post("/api/telegram/groups")
    async def groups(request: Request, action: Literal["check", "enable"]):
        async with app.state.control:
            check_session(request)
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
    async def secretary(request: Request, action: Literal["check", "enable"]):
        async with app.state.control:
            check_session(request)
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
    async def telegram(request: Request, action: Literal["start", "stop"]):
        async with app.state.control:
            check_session(request)
            bot = app.state.bot
            if action == "start":
                await bot.start(validate=lambda: check_session(request))
            else:
                await bot.stop()
        return {"ok": True}

    if not api_only:
        app.mount("/", StaticFiles(directory=STATIC, html=True, check_dir=False))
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
    if not (STATIC / "index.html").is_file():
        raise SystemExit("Сначала выполните npm --prefix frontend run build")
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
