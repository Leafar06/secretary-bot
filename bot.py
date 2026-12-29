import asyncio
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
import secrets
import time

import re

from providers import Problem, call, complete
from presets import Presets, Template
from pydantic import ValidationError

from storage import Settings, Store

UNAVAILABLE = "Бот не отвечает. Перепроверьте привязку нейросети."
PROMPT_TARGETS = {
    "/prompt_me": ("owner_prompt", "Личный чат со мной"),
    "/prompt_secretary": ("secretary_prompt", "Ответы от моего имени"),
    "/prompt": ("prompt", "Другие пользователи и группы"),
}
PROMPT_COMMANDS = set(PROMPT_TARGETS) | {"/append", "/save", "/cancel", "/presets", "/preset", "/keep"}
UPDATES = ["message", "business_connection", "business_message"]


@dataclass(frozen=True, repr=False)
class Secretary:
    connection_id: str
    enabled: bool
    can_reply: bool
    can_read: bool

    def public(self):
        return {"enabled": self.enabled, "canReply": self.can_reply, "canRead": self.can_read}


@dataclass(frozen=True, repr=False)
class Pairing:
    token: str
    bot: str
    username: str
    code: str
    expires: float

    def public(self):
        return {"bot": self.bot, "username": self.username,
                "url": f"https://t.me/{self.bot}?start={self.code}"}


class Bot:
    def __init__(self, store: Store, client):
        self.store = store
        self.presets = Presets(store)
        self.client = client
        self.ai_error = ""
        self.can_join = None
        self.can_read = None
        self.can_connect = None
        self.secretary: Secretary | None = None
        self.secretary_error = ""
        self.task = None
        self.lock = asyncio.Lock()
        self.status = "off"
        self.error = ""
        self.prompt_draft = None
        self.pairing: Pairing | None = None

    async def tg(self, token, method, **data):
        response = await call(self.client, f"https://api.telegram.org/bot{token}/{method}",
                              data=data, timeout=40)
        if "result" not in response:
            raise Problem("Неожиданный ответ Telegram.")
        return response["result"]

    async def identify(self, token):
        user = await self.tg(token, "getMe")
        if not user.get("is_bot") or not user.get("username"):
            raise Problem("Проверьте токен бота.")
        self.can_join = user.get("can_join_groups")
        self.can_read = user.get("can_read_all_group_messages")
        self.can_connect = user.get("can_connect_to_business")
        return user["username"]

    def update_connection(self, connection):
        cfg = self.store.settings
        if (self.pairing or not cfg.owner or not connection.get("id")
                or str(connection.get("user", {}).get("id")) != cfg.owner):
            return
        enabled = connection.get("is_enabled") is True
        if not enabled and self.secretary and self.secretary.connection_id != connection["id"]:
            return
        rights = connection.get("rights") or {}
        self.secretary = Secretary(connection["id"], enabled,
                                   enabled and rights.get("can_reply") is True,
                                   enabled and rights.get("can_read_messages") is True)
        self.secretary_error = ""
        if enabled:
            self.can_connect = True

    async def check_connection(self, connection_id):
        connection = await self.tg(self.store.settings.token, "getBusinessConnection",
                                   business_connection_id=connection_id)
        if connection.get("id") == connection_id:
            self.update_connection(connection)

    async def business_message(self, message):
        # Business inboxes are separate from direct conversations with the bot.
        cfg = self.store.settings
        connection_id = message.get("business_connection_id")
        sender = message.get("from", {})
        chat = message.get("chat", {})
        uid = sender.get("id")
        if (self.pairing or not cfg.owner or not cfg.token or not connection_id
                or chat.get("type") != "private" or not isinstance(uid, int) or uid <= 0
                or uid != chat.get("id") or str(uid) == cfg.owner or sender.get("is_bot")
                or message.get("sender_business_bot") or message.get("sender_chat")
                or message.get("is_from_offline") or not message.get("message_id")):
            return
        # Existing connections don't emit a new connection update after a restart.
        if not self.secretary or self.secretary.connection_id != connection_id:
            try:
                await self.check_connection(connection_id)
            except Problem:
                self.secretary_error = "Не удалось проверить подключение секретаря в Telegram."
                return
        conn = self.secretary
        if not conn or conn.connection_id != connection_id or not conn.enabled:
            return
        destination = {"business_connection_id": connection_id, "chat_id": uid}
        self.secretary_error = ""
        if conn.can_read:
            try:
                await self.tg(cfg.token, "readBusinessMessage", **destination, message_id=message["message_id"])
            except Problem:
                self.secretary_error = "Telegram не дал отметить сообщение прочитанным."
        text = (message.get("text") or message.get("caption") or "").strip()
        if not conn.can_reply or not text or text.startswith("/"):
            return
        channel = f"business:{cfg.owner}:{uid}"
        version = self.store.context_version
        cfg = self.store.settings
        answer, pairs = await self.reply(channel, 0, text)
        try:
            for i in range(0, len(answer), 4000):
                await self.tg(cfg.token, "sendMessage", **destination, text=answer[i:i+4000])
        except Problem:
            self.secretary_error = "Telegram отклонил ответ. Проверьте доступ к чату и право отвечать."
            return
        if pairs and cfg is self.store.settings and version == self.store.context_version:
            self.store.remember(channel, 0, pairs)

    async def reply(self, channel, anchor, text, quoted="", quoted_at=0):
        try:
            return await self.generate(channel, anchor, text, quoted, quoted_at)
        except Problem as exc:
            self.ai_error = str(exc)
            return UNAVAILABLE, []

    async def generate(self, channel, anchor, text, quoted, quoted_at):
        async with self.lock:
            cfg = self.store.settings
            if not cfg.key:
                return UNAVAILABLE, []
            usage = self.store.today()
            if ((cfg.daily_requests and usage["requests"] >= cfg.daily_requests)
                    or (cfg.provider == "openrouter" and cfg.limit
                        and (usage["cost"] >= cfg.limit or usage["unknown"]))):
                raise Problem("Исчерпан дневной лимит или неизвестна стоимость запроса.")
            prev = self.store.context(channel, anchor)
            messages = []
            for question, answer in prev:
                messages.extend([{"role": "user", "content": question},
                                 {"role": "assistant", "content": answer}])
            if quoted and not prev and cfg.context and self.store.allow_quote(channel, quoted_at):
                text = f"Ответ на сообщение бота «{quoted}»\n{text}"
            messages.append({"role": "user", "content": text})
            answer, tokens, cost = await complete(self.client, cfg, messages, instruction=cfg.instruction_for(channel))
            self.ai_error = ""
            self.store.record(cfg, tokens, cost)
            return answer, prev + [[text, answer]]

    def preset_menu(self):
        items = list(self.presets.items())
        if not items:
            return ("У вас пока нет шаблонов. Отправьте команду и текст промпта в одном сообщении.\n\n"
                    "/prompt_secretary — ответы от моего имени\n/prompt_me — личный чат со мной\n"
                    "/prompt — другие пользователи и группы\n\n"
                    "Затем отправьте /keep название, чтобы сохранить шаблон. Для применения отправьте /save.")
        lines = ["Мои шаблоны\nНажмите команду рядом с названием, чтобы вставить текст в черновик. Для применения отправьте /save."]
        if self.prompt_draft:
            lines.append("Выбор шаблона заменит текущий черновик. Для сохранения копии отправьте /keep название.")
        for field, label in PROMPT_TARGETS.values():
            entries = [f"/preset_{item['id']} — {item['name']}" for item in items if item["field"] == field]
            if entries:
                lines.extend([f"\n{label}", *entries])
        return "\n".join(lines)

    async def edit_prompt(self, command, argument):
        # Only explicit commands participate, so a normal message is never a prompt edit.
        async with self.lock:
            cfg = self.store.settings
            if command == "/presets":
                return self.preset_menu()
            if command == "/preset":
                item = next((i for i in self.presets.items() if i["id"] == argument), None)
                if not item:
                    return "Шаблон не найден. Откройте /presets."
                command = next(c for c, (field, _) in PROMPT_TARGETS.items() if field == item["field"])
                argument = item["text"]
            if command == "/cancel":
                self.prompt_draft = None
                return "Изменения отменены. Системный промпт остался прежним."
            if command in PROMPT_TARGETS:
                target = command
                field, label = PROMPT_TARGETS[target]
                original = getattr(cfg, field)
                if not argument:
                    return (
                        f"{label}\n\n{original}\n\nДля замены отправьте {target} и новый текст одним сообщением. "
                        "Мои шаблоны — /presets. Добавьте строки через /append текст. "
                        "Сохраните через /save или отмените через /cancel."
                    )
                draft = argument
            else:
                if not self.prompt_draft:
                    return "Черновика нет. Отправьте /prompt_me, /prompt_secretary или /prompt вместе с новым текстом."
                target, original, draft = self.prompt_draft
                field, label = PROMPT_TARGETS[target]
                if command == "/keep":
                    try:
                        saved = self.presets.save(Template(field=field, name=argument, text=draft))
                    except ValidationError:
                        return "Отправьте /keep и название шаблона от 1 до 48 символов в одну строку без знака /."
                    except Problem as exc:
                        return str(exc)
                    return (f"Шаблон «{saved['name']}» добавлен в «{label}». Для применения отправьте /save. "
                            f"Чтобы использовать его позже, нажмите /preset_{saved['id']}.")
                if command == "/save":
                    if argument:
                        return "Для подтверждения отправьте /save без дополнительного текста."
                    if original != getattr(cfg, field):
                        return (f"Промпт «{label}» изменился в панели. Черновик не сохранён. "
                                f"Проверьте {target} и заново отправьте {target} с новым текстом.")
                    updated = Settings.model_validate(cfg.model_dump() | {field: draft})
                    self.store.save(updated)
                    self.prompt_draft = None
                    self.store.event("Обновлён системный промпт через Telegram", "ok")
                    return f"Промпт «{label}» сохранён. Он применяется со следующего сообщения."
                if not argument:
                    return "Укажите продолжение после /append через пробел."
                draft += "\n" + argument
            if len(draft) > 8000:
                return "Лимит — 8000 символов. Черновик не изменён."
            self.prompt_draft = (target, original, draft)
            return (f"Черновик «{label}» ({len(draft)}/8000)\n\n{draft}\n\n"
                    "/save — применить\n/keep название — сохранить как шаблон\n"
                    "/append текст — продолжить с новой строки\n/cancel — отменить")

    async def handle(self, message):
        if message.get("business_connection_id"):
            await self.business_message(message)
            return
        cfg = self.store.settings
        chat = message.get("chat", {})
        sender = message.get("from", {})
        uid = sender.get("id")
        private = chat.get("type") == "private"
        if (not isinstance(uid, int) or uid <= 0 or sender.get("is_bot") or message.get("sender_chat")
                or (private and uid != chat.get("id"))
                or chat.get("type") not in {"private", "group", "supergroup"}):
            return
        username = sender.get("username") or ""
        text = message.get("text", "").strip()
        if self.pairing:
            pending = self.pairing
            if (not private or username.lower() != pending.username.lower()
                    or text != f"/start {pending.code}" or message.get("forward_origin")):
                return
            async with self.lock:
                if pending is not self.pairing or time.monotonic() >= pending.expires:
                    return
                # Keep unrelated settings changed while the link was open.
                cfg = Settings.model_validate(self.store.settings.model_dump() | {
                    "owner": str(uid), "owner_username": username,
                    "token": pending.token, "username": pending.bot})
                self.store.save(cfg)
                self.store.set_running(True)
                self.pairing = None
                self.store.event("Аккаунт Telegram привязан", "ok")
        elif not cfg.owner or not cfg.token:
            return
        elif private and str(uid) == cfg.owner and username != cfg.owner_username:
            # A renamed account keeps its access. Never grant it by username alone.
            async with self.lock:
                cfg = self.store.settings.model_copy(update={"owner_username": username})
                self.store.save(cfg)
        admin = private and str(uid) == cfg.owner
        parts = text.split(maxsplit=1)
        first = parts[0].lower() if parts else ""
        command, _, target = first.partition("@") if first.startswith("/") else ("", "", "")
        if target and target != cfg.username.lower():
            return
        argument = parts[1] if len(parts) > 1 else ""
        if command.startswith("/preset_") and not argument:
            command, argument = "/preset", command.removeprefix("/preset_")
        if command in {"/login", "/logout"}:
            if not admin or argument or message.get("forward_origin") or message.get("via_bot"):
                return
            if command == "/login":
                code = self.store.access.issue()
                response = (f"Код входа в панель — {code}\n\nОн действует 5 минут и только один раз. "
                            "Никому не сообщайте код. Вводите его только в своей панели.")
            else:
                self.store.access.revoke_all()
                response = "Все сеансы панели завершены. Коды входа отменены."
            await self.tg(cfg.token, "sendMessage", chat_id=uid, text=response, protect_content=True)
            return
        if command in PROMPT_COMMANDS and (not admin or message.get("forward_origin") or message.get("via_bot")):
            return
        if command == "/clear" and (argument or message.get("forward_origin") or message.get("via_bot")
                                    or (not private and str(uid) != cfg.owner)):
            return
        original = message.get("reply_to_message", {})
        author = original.get("from", {})
        reply_to_bot = (author.get("is_bot") and str(author.get("id")) == cfg.token.partition(":")[0]
                        and original.get("chat", chat).get("id") == chat["id"])
        anchor = 0  # One rolling context for each private conversation.
        quoted = ""
        if not private and command != "/clear":
            if not text or (command and command != "/ask"):
                return
            mention = re.compile(r"(?<!\w)@" + re.escape(cfg.username) + r"(?!\w)", re.I)
            if not (command == "/ask" or reply_to_bot or mention.search(text)):
                return
            # Explicit mentions start over, even if the message is also a reply.
            if reply_to_bot and not mention.search(text) and not command:
                anchor = original.get("message_id")
                quoted = original.get("text", "")
            else:
                anchor = None
            text = mention.sub("", text).strip(" \n,:")
        thread = message.get("message_thread_id") if message.get("is_topic_message") else None
        channel = f"private:{uid}" if private else f"group:{chat['id']}:{thread or 0}"
        pairs = []
        context_version = self.store.context_version
        if command in PROMPT_COMMANDS:
            answer = await self.edit_prompt(command, argument)
        elif command == "/start":
            if argument and not admin:
                return
            answer = cfg.welcome if cfg.key else UNAVAILABLE
            if admin:
                answer += ("\n\n/login — вход в панель\n/logout — выйти на всех устройствах"
                           "\n/presets — шаблоны промптов"
                           "\n/prompt_me — личный чат со мной"
                           "\n/prompt_secretary — ответы от моего имени"
                           "\n/prompt — другие пользователи и группы")
            answer += "\n/clear — очистить контекст этого диалога"
        elif command == "/clear":
            async with self.lock:
                self.store.forget(channel)
            answer = "Контекст этой темы очищен." if thread else "Контекст этого чата очищен."
        elif command and command != "/ask":
            return
        elif not text and private:
            if not any(k in message for k in ("photo", "document", "voice", "video", "sticker", "audio")):
                return
            answer = "Пока я принимаю только текст."
        else:
            if command == "/ask":
                text = argument
            if not text:
                answer = "Напишите вопрос рядом с упоминанием бота."
            else:
                answer, pairs = await self.reply(channel, anchor, text, quoted, original.get("date", 0))
        for i in range(0, len(answer), 4000):
            extra = {}
            if not private and message.get("message_id"):
                extra["reply_parameters"] = {"message_id": message["message_id"], "allow_sending_without_reply": True}
            if thread:
                extra["message_thread_id"] = thread
            if command in PROMPT_COMMANDS:
                extra["link_preview_options"] = {"is_disabled": True}
                if self.prompt_draft and i + 4000 >= len(answer):
                    extra["reply_markup"] = {
                        "keyboard": [[{"text": "/save"}, {"text": "/cancel"}]],
                        "resize_keyboard": True, "one_time_keyboard": True,
                    }
                elif command in ("/save", "/cancel"):
                    extra["reply_markup"] = {"remove_keyboard": True}
            sent = await self.tg(cfg.token, "sendMessage", chat_id=chat["id"], text=answer[i:i+4000], **extra)
            if (pairs and cfg is self.store.settings and context_version == self.store.context_version
                    and (private or sent.get("message_id"))):
                self.store.remember(channel, 0 if private else sent["message_id"], pairs)

    async def poll(self, token):
        offset = 0
        since = int(time.time())
        while True:
            if self.pairing and time.monotonic() >= self.pairing.expires:
                self.pairing = None
                self.task = None
                self.status = "off"
                self.error = "Срок действия ссылки истёк. Создайте новую привязку."
                return
            try:
                updates = await self.tg(token, "getUpdates", offset=offset, timeout=20, allowed_updates=UPDATES)
                self.status, self.error = "on", ""
                for update in updates:
                    offset = update["update_id"] + 1
                    if "business_connection" in update:
                        self.update_connection(update["business_connection"])
                    elif "business_message" in update:
                        msg = update["business_message"]
                        if msg.get("date", 0) >= since:
                            await self.business_message(msg)
                    elif update.get("message", {}).get("date", 0) >= since:
                        await self.handle(update["message"])
            except Exception as exc:
                message = str(exc) if isinstance(exc, Problem) else "Ошибка обработки сообщения."
                if self.error != message:
                    self.store.event(message, "error")
                self.status, self.error = "retry", message
                await asyncio.sleep(8)

    async def start(self, *, pair_token=None, owner_username=None):
        if self.task:
            return
        cfg = self.store.settings
        if not pair_token and (not cfg.token or not cfg.owner):
            raise Problem("Сначала привяжите свой аккаунт Telegram.")
        token = pair_token or cfg.token
        bot_name = await self.identify(token)
        if (await self.tg(token, "getWebhookInfo")).get("url"):
            raise Problem("У бота уже настроен webhook. Используйте отдельного бота для теста.")
        if not pair_token and cfg.username != bot_name:
            self.store.save(cfg.model_copy(update={"username": bot_name}))
        if pair_token:
            if owner_username.lower() == bot_name.lower():
                raise Problem("Введите @username своего аккаунта, а не имя бота.")
            self.pairing = Pairing(token, bot_name, owner_username,
                                   secrets.token_urlsafe(24), time.monotonic() + 600)
        self.status, self.error = "on", ""
        self.task = asyncio.create_task(self.poll(token))
        if not pair_token:
            self.store.set_running(True)
        self.store.event("Ожидается подтверждение Telegram" if pair_token else "Бот запущен в Telegram", "ok")

    async def stop(self, *, shutdown=False):
        if not shutdown:
            self.store.set_running(False)
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
            self.task = None
            self.store.event("Бот остановлен")
        self.prompt_draft = None
        self.pairing = None
        self.secretary = None
        self.secretary_error = ""
        self.can_connect = None
        self.status, self.error = "off", ""
