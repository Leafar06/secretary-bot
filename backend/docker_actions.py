"""One-shot Docker actions for the local preview. No Docker socket or subprocesses."""
import asyncio
import json
import os
from pathlib import Path
import re
import secrets
import time

from backend.dashboard import docker_snapshot
from backend.providers import Problem

VERBS = {"start": "Запустить", "stop": "Остановить", "restart": "Перезапустить"}
DONE = {"start": "запущен", "stop": "остановлен", "restart": "перезапущен"}
COMMANDS = {"/docker_" + verb: verb for verb in VERBS}
COMMANDS.update({"/docker_manage": "list", "/docker_confirm": "confirm", "/docker_cancel": "cancel"})


def bridge():
    if (os.getenv("SECRETARY_PREVIEW") != "1" or not os.getenv("SECRETARY_COMMAND")
            or not os.getenv("SECRETARY_METRICS")):
        return None
    try:
        path = Path(os.environ["SECRETARY_METRICS"]).with_name("control.json")
        data = json.loads(path.read_bytes())
        if (isinstance(data, dict) and -2 <= time.time() - data["timestamp"] <= 8
                and re.fullmatch("[0-9a-f]{32}", data["nonce"]) and isinstance(data["targets"], dict)):
            return data
    except (KeyError, OSError, TypeError, ValueError, OverflowError):
        pass
    return None


def attach(fleet, worker, permissions):
    if "error" in fleet:
        return
    fleet["control"] = bool(worker)
    if not worker:
        return
    targets = {(uid[:12], name):uid for uid, name in worker["targets"].items()
               if re.fullmatch("[0-9a-f]{64}", uid) and isinstance(name, str)}
    for row in fleet["containers"]:
        uid = targets.get((row["id"], row["name"]))
        if uid:
            row.update(target=uid, access=permissions.get(uid, "view"))


class DockerActions:
    def __init__(self, bot):
        self.bot = bot
        self.pending = {}
        self.busy = False

    def clear(self):
        self.pending.clear()

    def permitted(self):
        cfg = self.bot.store.settings
        return (cfg.owner and cfg.token and cfg.admin_enabled and cfg.admin_sources != "server"
                and not self.bot.pairing)

    async def rows(self):
        fleet, worker = await asyncio.to_thread(lambda: (docker_snapshot(), bridge()))
        if "error" in fleet or not worker:
            raise Problem("Нет свежих данных управления Docker. Проверьте запуск scripts/preview.cmd.")
        attach(fleet, worker, self.bot.store.settings.docker_access)
        return fleet["containers"], worker["nonce"]

    async def access(self, uid, level, validate):
        if level != "view":
            rows, _ = await self.rows()
            row = next((r for r in rows if r.get("target") == uid), None)
            if not row:
                raise Problem("Контейнер защищён или был заменён.")
        validate()
        if self.busy:
            raise Problem("Дождитесь завершения текущего действия.")
        store = self.bot.store
        permissions = dict(store.settings.docker_access)
        if level == "view":
            permissions.pop(uid, None)
        else:
            permissions[uid] = level
        store.save(store.settings.model_copy(update={"docker_access": permissions}))
        self.clear()
        store.event(f"Docker · доступ для {uid[:12]} · " +
                    {"both":"панель и Telegram", "panel":"панель", "view":"только просмотр"}[level])

    async def resolve(self, actor, target, action):
        rows, nonce = await self.rows()
        tg = actor == "telegram"
        if tg and not self.permitted():
            raise Problem("Включите администратора и доступ к Docker в панели.")
        matches = [r for r in rows if target == r.get("target") or
                   (tg and target in (r["id"], r["name"]))]
        if len(matches) > 1:
            raise Problem("Найдено несколько контейнеров. Укажите уникальное имя или полный ID.")
        row = matches[0] if matches else None
        if not row or row.get("access") not in (("both",) if tg else ("panel","both")):
            raise Problem("Контейнер недоступен. Проверьте права в разделе Docker.")
        expected = ("created", "exited") if action == "start" else ("running",)
        if action not in VERBS or row["state"] not in expected:
            raise Problem("Действие недоступно в текущем состоянии контейнера.")
        return dict(id=row["target"], name=row["name"], action=action, state=row["state"]), nonce

    async def prepare(self, actor, target, action):
        job, _ = await self.resolve(actor, target, action)
        if self.busy:
            raise Problem("Дождитесь завершения текущего действия.")
        now = time.monotonic()
        self.pending = {k:v for k,v in self.pending.items() if v[0] > now}
        code = secrets.token_hex(5)
        self.pending[actor] = (now + 60, code, job)
        return dict(code=code, name=job["name"], id=job["id"][:12], action=action)

    def cancel(self, actor, code):
        entry = self.pending.get(actor)
        if entry and entry[1] == code:
            return self.pending.pop(actor)

    async def confirm(self, actor, code, validate):
        entry = self.cancel(actor, code)
        if not entry or entry[0] <= time.monotonic():
            raise Problem("Подтверждение недействительно. Запросите действие заново.")
        if self.busy:
            raise Problem("Другое действие уже выполняется.")
        self.busy = True
        try:
            original = entry[2]
            job, nonce = await self.resolve(actor, original["id"], original["action"])
            validate()
            if original != job or entry[0] <= time.monotonic():
                raise Problem("Контейнер изменился или истёк срок подтверждения.")
            # A different session or Telegram may have prepared the same restart.
            self.pending = {k:v for k,v in self.pending.items() if v[2]["id"] != job["id"]}
            origin = "Telegram" if actor == "telegram" else "Панель"
            event = f"{origin} · Docker · {VERBS[job['action']]} {job['name']}"
            self.bot.store.event(event)
            key = secrets.token_hex(16)
            payload = dict(**job, nonce=nonce, key=key, created=time.time())
            try:
                Path(os.environ["SECRETARY_COMMAND"]).write_text(json.dumps(payload), encoding="utf-8")
            except OSError:
                self.bot.store.event(event + " · ошибка передачи", "error")
                raise Problem("Не удалось передать запрос локальному обработчику.") from None
            for _ in range(180):
                await asyncio.sleep(.25)
                worker = await asyncio.to_thread(bridge)
                result = (worker or {}).get("result") or {}
                if result.get("key") == key:
                    if result.get("status") == "ok":
                        self.bot.store.event(event + " · выполнено", "ok")
                        return f"Контейнер {job['name']} {DONE[job['action']]}."
                    break
            self.bot.store.event(event + " · результат не подтверждён", "error")
            raise Problem("Docker не подтвердил результат. Проверьте состояние контейнера перед повтором.")
        finally:
            self.busy = False

    async def telegram(self, command, argument):
        if not self.permitted():
            return "Включите администратора и доступ к Docker в панели."
        action = COMMANDS[command]
        if action == "cancel":
            self.pending.pop("telegram", None)
            return "Запрос отменён."
        if action == "confirm":
            return await self.confirm("telegram", argument, lambda: None)
        if action == "list":
            rows, _ = await self.rows()
            items = [f"• {r['name']} ({r['id']}) · {r['state']}" for r in rows if r.get("access") == "both"]
            return ("Управление Docker\n" + ("\n".join(items) or "Разрешите управление через Telegram в разделе Docker.") +
                    "\n\n/docker_start имя\n/docker_stop имя\n/docker_restart имя\nВместо имени можно указать ID.")
        if not argument:
            return f"Укажите контейнер после {command}. Список — /docker_manage."
        ticket = await self.prepare("telegram", argument, action)
        return (f"{VERBS[action]} контейнер {ticket['name']} ({ticket['id']})?\n"
                f"В течение 60 секунд отправьте:\n/docker_confirm {ticket['code']}\n"
                "/docker_cancel — отменить")
