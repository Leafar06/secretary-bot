import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
import re
import secrets

import httpx
from server import create_app
from bot import UNAVAILABLE
from storage import Store


class Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.messages = []
        self.requests = []
        self.calls = []
        self.failure = None
        self.sent = asyncio.Event()
        self.read = []
        self.connections = []
        self.connection = {"id":"owner-link", "user":{"id":123}, "is_enabled":True,
                           "rights":{"can_reply":True, "can_read_messages":True}}
        self.updates = None
        self.app = create_app(Path(self.temp.name), httpx.MockTransport(self.provider))
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            base_url="http://127.0.0.1:8765/api/",
            headers={"X-Secretary": "panel"},
            transport=httpx.ASGITransport(app=self.app)))
        self.token = "12345:" + "x" * 30
        self.access = self.app.state.bot.store.access
        await self.post("login", code=self.access.issue())

    async def test_guest_blocked(self):
        self.client.cookies.clear()
        for method,path in [("get","state"),("post","settings/ai"),("post","settings/persona"),
                            ("post","settings/telegram"),("post","models"),("post","telegram/stop"),
                            ("post","telegram/groups?action=enable"),("post","telegram/secretary?action=enable"),
                            ("get","presets"),("post","presets"),("post","presets/u1/remove"),("post","presets/u1/edit"),
                            ("post","password"),("post","context/clear")]:
            response = await self.client.request(method,path)
            self.assertEqual(response.status_code,401,path)
        self.assertEqual((await self.client.get("/../health")).status_code,200)

    async def test_telegram_signin(self):
        self.linked_owner()
        self.client.cookies.clear()
        await self.telegram("/login", user=456)
        await self.group("/login@test_bot")
        self.assertFalse(self.messages)
        await self.telegram("/login")
        self.assertEqual(len(self.messages),1)
        self.assertTrue(self.messages[0]["protect_content"])
        code = re.search(r"[0-9]{8}",self.messages[0]["text"])[0]
        auth = await self.client.post("login",json={"code":code})
        self.assertEqual(auth.status_code,200)
        self.assertIn("HttpOnly",auth.headers["set-cookie"])
        self.assertIn("SameSite=strict",auth.headers["set-cookie"])
        self.assertEqual((await self.client.post("login",json={"code":code})).status_code,401)
        self.assertEqual((await self.client.get("state")).status_code,200)
        await self.telegram("/logout",user=456)
        self.assertEqual((await self.client.get("state")).status_code,200)
        await self.telegram("/logout")
        self.assertEqual((await self.client.get("state")).status_code,401)
        self.assertEqual(self.requests,[])

    async def test_code_attempts_and_expiry(self):
        code = self.access.issue()
        invalid = "11111111" if code != "11111111" else "22222222"
        for _ in range(5):
            self.assertEqual((await self.client.post("login",json={"code":invalid})).status_code,401)
        self.assertEqual((await self.client.post("login",json={"code":code})).status_code,401)
        code = self.access.issue()
        with patch("auth.time.time",return_value=time.time()+305):
            self.assertEqual((await self.client.post("login",json={"code":code})).status_code,401)
        with patch("auth.time.time",return_value=time.time()+43201):
            self.assertEqual((await self.client.get("state")).status_code,401)

    async def test_admin_password_change_and_reset(self):
        p1, p2, p3 = [secrets.token_hex(16) for _ in range(3)]
        self.assertTrue(self.access.initial_password())
        self.assertEqual((await self.client.post("password",json={"password":"123"})).status_code,422)
        await self.post("password",password=p1)
        self.assertTrue(self.access.has_password())
        self.assertFalse(self.access.initial_password())
        self.assertNotIn(p1.encode(),(Path(self.temp.name)/"bot.db").read_bytes())
        self.assertNotIn("argon2",(await self.client.get("state")).text)
        await self.post("logout")
        self.assertEqual((await self.client.get("state")).status_code,401)
        await self.post("password-login", username="admin",password=p1)
        old = self.client.cookies.get("secretary_local")
        self.assertEqual((await self.client.post("password",json={"password":p2,"current":"wrong"})).status_code,400)
        await self.post("password",password=p2,current=p1)
        self.assertFalse(self.access.valid(old,"http://127.0.0.1:8765"))
        await self.post("logout")
        self.assertEqual((await self.client.post("password-login",json={"username":"admin","password":p1})).status_code,401)
        await self.post("password-login",username="admin",password=p2)
        await self.post("logout")
        await self.post("login",code=self.access.issue())
        await self.post("password",password=p3)
        await self.post("logout")
        await self.post("password-login",username="admin",password=p3)

    async def test_local_initial_password(self):
        self.client.cookies.clear()
        for _ in range(2):
            result = await self.post("password-login",username="admin",password="password")
            self.assertTrue(result["warnPassword"])
            await self.post("logout")
        await self.post("password-login",username="admin",password="password")
        self.assertTrue((await self.client.get("state")).json()["initialPassword"])
        new_password = secrets.token_hex(2)
        await self.post("password",current="password",password=new_password)
        self.assertFalse((await self.client.get("state")).json()["initialPassword"])
        await self.post("logout")
        credentials = {"username":"admin","password":"password"}
        self.assertEqual((await self.client.post("password-login",json=credentials)).status_code,401)
        result = await self.post("password-login",username="admin",password=new_password)
        self.assertFalse(result["warnPassword"])
        app = create_app(Path(self.temp.name),httpx.MockTransport(self.provider))
        async with app.router.lifespan_context(app):
            access = app.state.bot.store.access
            self.assertIsNone(await access.sign_in("admin","password","http://localhost:8765"))
            self.assertTrue(await access.sign_in("admin",new_password,"http://localhost:8765"))

    async def test_owner_change_disables_initial_password(self):
        self.linked_owner()
        store = self.app.state.bot.store
        store.save(store.settings.model_copy(update={"owner":"789"}))
        self.assertFalse(self.access.has_password())
        self.access.prepare_password()
        self.assertFalse(self.access.has_password())

    async def test_password_throttling(self):
        for _ in range(5):
            self.assertEqual((await self.client.post("password-login",json={"username":"admin","password":"wrong"})).status_code,401)
        self.assertEqual((await self.client.post("password-login",json={"username":"admin","password":"wrong"})).status_code,429)
        await self.post("login",code=self.access.issue())

    async def test_https_origin(self):
        with patch.dict("os.environ",SECRETARY_PUBLIC_ORIGIN="https://bot.example.org"):
            app = create_app(Path(self.temp.name)/"https",httpx.MockTransport(self.provider))
        await self.enterAsyncContext(app.router.lifespan_context(app))
        async with httpx.AsyncClient(base_url="https://bot.example.org/api/",
            headers={"X-Secretary":"panel","Origin":"https://bot.example.org"},
            transport=httpx.ASGITransport(app=app)) as client:
            self.assertEqual((await client.get("state")).status_code,403)
            client.headers["X-Forwarded-Proto"]="https"
            credentials = {"username":"admin","password":"password"}
            access = app.state.bot.store.access
            self.assertTrue(await access.sign_in("admin","password","http://localhost:8765"))
            result = await client.post("password-login",json=credentials)
            self.assertEqual(result.status_code,200)
            self.assertTrue(result.json()["warnPassword"])
            self.assertIn("__Host-secretary",result.headers["set-cookie"])
            self.assertEqual((await client.get("state")).status_code,200)
            await client.post("logout")
            result = await client.post("login",json={"code":app.state.bot.store.access.issue()})
            self.assertIn("__Host-secretary",result.headers["set-cookie"])
            self.assertIn("Secure",result.headers["set-cookie"])
            self.assertEqual((await client.get("state")).status_code,200)
            self.assertEqual((await client.get("state",headers={"Origin":"https://other.example"})).status_code,403)

    async def provider(self, request):
        method = request.url.path.split("/")[-1]
        if method in ("completions", "messages", "responses"):
            self.calls.append(request)
            if self.failure == "timeout":
                raise httpx.ReadTimeout("failure")
            if self.failure == "empty":
                return httpx.Response(200, json={"choices": []})
            if self.failure == "auth":
                return httpx.Response(401, json={"detail": "secret"})
        if method == "messages":
            return httpx.Response(200, json={"content": [{"type": "text", "text": "Claude"}]})
        if method == "responses":
            return httpx.Response(200, json={"output": [{"type": "message", "content": [{"type":"output_text","text":"OK"}]}]})
        if method == "models":
            return httpx.Response(200, json={"data": [{"id":"small-model"}]})
        if method == "key":
            if request.headers["Authorization"] == "Bearer invalid":
                return httpx.Response(401)
            return httpx.Response(200, json={"data": {"label": "ok"}})
        if method == "completions":
            self.requests.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"message": {"content": "ответ"}}],
                                             "usage": {"cost": .05, "total_tokens": 24}})
        if method == "getMe":
            result = {"username": "test_bot", "is_bot": True, "can_connect_to_business": True}
        elif method == "getBusinessConnection":
            connection_id = json.loads(request.content)["business_connection_id"]
            self.connections.append(connection_id)
            result = self.connection if connection_id == "owner-link" else (
                self.connection | {"id":connection_id,"user":{"id":333}})
        elif method == "readBusinessMessage":
            self.read.append(json.loads(request.content))
            if self.failure == "read":
                return httpx.Response(403)
            result = True
        elif method == "setMySettings":
            self.assertEqual(json.loads(request.content),{"can_connect_to_business":True})
            result = True
        elif method == "getWebhookInfo":
            result = {"url": ""}
        elif method == "getUpdates":
            self.allowed_updates = json.loads(request.content)["allowed_updates"]
            if json.loads(request.content)["offset"]:
                await asyncio.Event().wait()
            result = self.updates or [{"update_id": i, "message": {"text": "Привет", "date": int(time.time()),
                      "chat": {"id": user, "type": chat}, "from": {"id": user}}}
                      for i, (user, chat) in enumerate([(999, "private"), (123, "group"), (123, "private")])]
        elif method == "sendMessage":
            if self.failure == "send":
                return httpx.Response(403)
            self.messages.append(json.loads(request.content))
            self.sent.set()
            result = {"message_id": len(self.messages)}
        else:
            raise AssertionError(method)
        return httpx.Response(200, json={"ok": True, "result": result})

    async def post(self, path, **values):
        response = await self.client.post(path, json=values)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def incoming(self, text="Вопрос", uid=456, **data):
        return {"message_id":7, "business_connection_id":"owner-link", "date":int(time.time()),
                "from":{"id":uid}, "chat":{"type":"private","id":uid}, "text":text, **data}

    async def test_secretary_poll_and_rights(self):
        self.linked_owner()
        await self.post("settings/ai",key="test")
        self.updates = [{"update_id":1, "business_connection":self.connection},
                        {"update_id":2, "business_message":self.incoming(date=1)},
                        {"update_id":3, "business_message":self.incoming(date=int(time.time())+2)}]
        await self.post("telegram/start")
        await asyncio.wait_for(self.sent.wait(), 2)
        self.assertTrue({"message","business_message","business_connection"} <= set(self.allowed_updates))
        self.assertFalse(self.connections)
        dest = {"business_connection_id":"owner-link","chat_id":456}
        self.assertEqual(self.read, [dest | {"message_id":7}])
        self.assertEqual(self.messages, [dest | {"text":"ответ"}])
        state = (await self.client.get("state")).json()
        self.assertEqual(state["secretary"], {"enabled":True, "canRead":True, "canReply":True})
        self.assertNotIn("owner-link",str(state))
        await self.post("telegram/stop")
        self.assertIsNone((await self.client.get("state")).json()["secretary"])

    async def test_secretary_existing_connection_and_isolation(self):
        self.linked_owner()
        bot = self.app.state.bot
        await self.post("settings/ai",key="test")
        await bot.business_message(self.incoming("Входящее"))
        self.assertEqual(self.connections,["owner-link"])
        await self.telegram("Личное сообщение боту", user=456)
        self.assertNotIn("business_connection_id",self.messages[-1])
        await bot.business_message(self.incoming("Другой контакт",uid=789))
        await bot.business_message(self.incoming("Ещё"))
        self.assertEqual([len(r["messages"]) for r in self.requests],[2,2,2,4])
        self.assertEqual(self.requests[-1]["messages"][1]["content"],"Входящее")
        await self.post("context/clear")
        await bot.business_message(self.incoming("Заново"))
        self.assertEqual(len(self.requests[-1]["messages"]),2)

    async def test_secretary_permissions_and_errors(self):
        self.linked_owner()
        bot = self.app.state.bot
        await self.post("settings/ai",key="test")
        await self.post("telegram/secretary?action=enable")
        bot.update_connection(self.connection | {"rights":{"can_read_messages":True}})
        await bot.business_message(self.incoming())
        self.assertEqual(len(self.read),1)
        self.assertFalse(self.requests or self.messages)
        bot.update_connection(self.connection | {"rights":{"can_reply":True}})
        await bot.business_message(self.incoming())
        self.assertEqual(len(self.read),1)
        self.assertEqual(len(self.messages),1)
        await self.post("telegram/secretary?action=check")
        self.failure = "read"
        await bot.business_message(self.incoming())
        self.assertEqual(len(self.messages),2)
        self.assertTrue(bot.secretary_error)
        self.failure = "send"
        await bot.business_message(self.incoming(uid=888))
        self.assertEqual(len(self.messages),2)
        self.assertFalse(bot.store.context("business:123:888",0))
        self.assertTrue(bot.secretary_error)
        bot.update_connection(self.connection | {"is_enabled":False})
        await bot.business_message(self.incoming())
        self.assertEqual(len(self.requests),3)

    async def test_secretary_ignores_outgoing_and_foreign_messages(self):
        self.linked_owner()
        bot = self.app.state.bot
        await self.post("settings/ai",key="test")
        for msg in [self.incoming(uid=123), self.incoming(**{"from":{"id":123}}),
                    self.incoming(sender_business_bot={"id":12345}), self.incoming(is_from_offline=True),
                    self.incoming(**{"from":{"id":456,"is_bot":True}}),
                    self.incoming(chat={"type":"group","id":-321}),
                    self.incoming(business_connection_id="another-account")]:
            await bot.business_message(msg)
        self.assertFalse(self.read or self.messages or self.requests)
        self.assertIsNone(bot.secretary)
        for text in ("/login","/prompt новое","/logout","/clear"):
            await bot.handle(self.incoming(text))
        self.assertFalse(self.messages or self.requests)
        self.assertIsNone(bot.prompt_draft)
        self.assertEqual((await self.client.get("state")).status_code,200)

    async def test_no_key_or_failure(self):
        self.linked_owner()
        await self.telegram("Привет")
        self.assertEqual(self.messages[-1]["text"], UNAVAILABLE)
        self.assertFalse(self.calls)
        await self.post("settings/ai", key="secret-key")
        for failure in ["timeout", "auth", "empty"]:
            self.failure = failure
            await self.telegram("Привет")
            self.assertEqual(self.messages[-1]["text"], UNAVAILABLE)
        self.assertNotIn("secret-key", (await self.client.get("state")).text)
        self.assertNotIn(b"secret-key", (Path(self.temp.name)/"bot.db").read_bytes())
        self.assertEqual((await self.client.post("chat",json={})).status_code, 405)
        self.assertEqual((await self.client.get("history/tg-live")).status_code, 404)

    async def test_providers_and_key_binding(self):
        self.linked_owner()
        for provider, host in [("openai","api.openai.com"), ("gemini","generativelanguage.googleapis.com"),
                                ("deepseek","api.deepseek.com"), ("mistral","api.mistral.ai"), ("groq","api.groq.com")]:
            await self.post("settings/ai", key="secret-key", provider=provider, model="small-model")
            await self.telegram("Вопрос")
            self.assertEqual(self.calls[-1].url.host, host)
            self.assertEqual(self.calls[-1].headers["authorization"],"Bearer secret-key")
            self.assertEqual(self.messages[-1]["text"], "ответ")
        await self.post("settings/ai", key="cl", provider="anthropic", model="claude")
        await self.telegram("Привет")
        self.assertEqual(self.calls[-1].headers["x-api-key"], "cl")
        self.assertIn("system", json.loads(self.calls[-1].content))
        self.assertEqual(self.messages[-1]["text"], "Claude")
        custom = {"provider":"custom","base_url":"https://llm.example/v1/","protocol":"responses"}
        for path in ["models", "settings/ai"]:
            self.assertEqual((await self.client.post(path, json=custom)).status_code, 400)
        await self.post("settings/ai", key="test", **custom)
        await self.telegram("Вопрос")
        self.assertEqual(str(self.calls[-1].url), "https://llm.example/v1/responses")
        self.assertEqual(self.messages[-1]["text"], "OK")
        self.assertEqual(await self.post("models", **custom),["small-model"])
        self.assertEqual((await self.client.post("models",json={"base_url":"https://other.example"})).status_code,400)

    async def test_budget_and_isolation(self):
        self.linked_owner()
        await self.post("settings/ai", key="secret-key", limit=.1)
        await self.telegram("one")
        await self.telegram("two")
        await self.telegram("three")
        self.assertEqual(self.messages[-1]["text"],UNAVAILABLE)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.requests[1]["messages"][1]["content"], "one")

    async def group(self, text, uid=123, reply=None, chat=-1001, topic=42, bot_id=12345):
        msg = {"message_id": 777, "text": text, "from":{"id":uid},
               "chat":{"type":"supergroup","id":chat}, "message_thread_id":topic,"is_topic_message":True}
        if reply is not None:
            msg["reply_to_message"]={"message_id":reply,"from":{"id":bot_id,"is_bot":True},"text":"ответ"}
        await self.app.state.bot.handle(msg)

    async def test_group_reply_tree(self):
        self.linked_owner()
        await self.post("settings/ai",key="secret-key")
        for text in ("обычный разговор", "@test_bot_other вопрос", "/ask@another_bot привет", "/prompt@test_bot secret"):
            await self.group(text)
        await self.group("не нам", reply=5,bot_id=111)
        self.assertFalse(self.messages)
        await self.group("@TEST_BOT Корень")
        self.assertEqual(self.messages[-1]["reply_parameters"]["message_id"],777)
        self.assertEqual(self.messages[-1]["message_thread_id"],42)
        await self.group("ветка A",uid=456,reply=1)
        await self.group("ветка Б",uid=789,reply=1)
        await self.group("глубже",uid=123,reply=2)
        await self.group("@test_bot новая тема",uid=456,reply=2)
        await self.group("ещё @test_bot",uid=456)
        await self.group("другая группа",reply=1,chat=-22)
        await self.group("другая тема",reply=1,topic=11)
        turns=[[m["content"] for m in r["messages"] if m["role"]=="user"] for r in self.requests]
        self.assertEqual(turns[:6], [["Корень"],["Корень","ветка A"],["Корень","ветка Б"],
                                    ["Корень","ветка A","глубже"],["новая тема"],["ещё"]])
        self.assertNotIn("Корень", str(turns[6:]))
        self.assertEqual(len(turns),8)

    async def test_private_context(self):
        self.linked_owner()
        await self.post("settings/ai",key="secret-key",context=2)
        await self.telegram("Секретное сообщение")
        await self.telegram("Другой пользователь", user=222)
        await self.group("@test_bot публичное сообщение")
        await self.telegram("Помнишь?")
        self.assertEqual([len(r["messages"]) for r in self.requests],[2,2,2,4])
        store=Store(Path(self.temp.name))
        self.assertEqual(store.context("private:123",0)[0][0],"Секретное сообщение")
        store.db.close()
        self.assertNotIn("Секретное сообщение".encode(),(Path(self.temp.name)/"bot.db").read_bytes())
        await self.telegram("/clear")
        await self.telegram("Начало")
        self.assertEqual(len(self.requests[-1]["messages"]),2)

    async def test_context_clear_all(self):
        self.linked_owner()
        await self.post("settings/ai",key="secret-key")
        store = self.app.state.bot.store
        settings = store.settings.model_copy()
        await self.telegram("Первый")
        await self.telegram("Второй",user=222)
        await self.group("@test_bot Тема")
        await self.post("context/clear")
        self.assertEqual(store.settings,settings)
        self.assertEqual(store.today()["requests"],3)
        self.assertEqual(store.db.execute("SELECT count(*) FROM context_cache").fetchone()[0],0)
        await self.group("Продолжение",reply=3)
        self.assertEqual(self.requests[-1]["messages"][-1]["content"],"Продолжение")
        await self.telegram("Новый")
        await self.telegram("Другой",user=222)
        self.assertEqual([len(r["messages"]) for r in self.requests[-3:]],[2,2,2])
        await self.telegram("Ещё")
        self.assertEqual(len(self.requests[-1]["messages"]),4)

    async def test_context_clear_scopes(self):
        self.linked_owner()
        await self.post("settings/ai",key="secret-key")
        store = self.app.state.bot.store
        await self.group("@test_bot Ветка")
        await self.group("@test_bot Вторая тема",topic=22)
        await self.telegram("Личное")
        await self.telegram("Сосед",user=222)
        await self.telegram("/clear",user=222)
        self.assertFalse(store.context("private:222",0))
        await self.group("/clear@test_bot",uid=222)
        await self.group("/clear@another_bot")
        self.assertTrue(store.context("group:-1001:42",1))
        await self.group("/clear@test_bot")
        self.assertFalse(store.context("group:-1001:42",1))
        self.assertTrue(store.context("group:-1001:22",2))
        self.assertTrue(store.context("private:123",0))
        self.assertEqual(len(self.requests),4)

    async def test_clear_during_send(self):
        self.linked_owner()
        await self.post("settings/ai",key="secret-key")
        bot = self.app.state.bot
        async def send(*args, **kwargs):
            await self.post("context/clear")
            return {"message_id":1}
        with patch.object(bot, "tg", send):
            await self.telegram("Не запоминать")
        self.assertFalse(bot.store.context("private:123",0))

    def linked_owner(self):
        store = self.app.state.bot.store
        store.save(store.settings.model_copy(update={"token": self.token, "owner": "123", "username": "test_bot"}))

    async def test_telegram_filter_and_stop(self):
        self.linked_owner()
        await self.post("telegram/start")
        await asyncio.wait_for(self.sent.wait(), 2)
        self.assertEqual([item["chat_id"] for item in self.messages], [999, 123])
        self.assertNotIn(self.token, (await self.client.get("state")).text)
        await self.post("telegram/stop")
        self.assertEqual((await self.client.get("state")).json()["status"], "off")
        await self.post("settings/telegram", token="")
        self.assertFalse((await self.client.get("state")).json()["hasToken"])

    async def telegram(self, text, user=123, chat="private", username=""):
        await self.app.state.bot.handle({"text": text, "from": {"id": user, "username": username},
                                         "chat": {"type": chat, "id": user}})

    async def test_username_link_and_rename(self):
        await self.post("settings/telegram", token=self.token, owner_username=" @Alice_1 ")
        state = (await self.client.get("state")).json()
        self.assertFalse(state["hasToken"])
        self.assertNotIn("owner", state["config"])
        self.assertNotIn(self.token, str(state))
        url = state["pairing"]["url"]
        self.assertTrue(url.startswith("https://t.me/test_bot?start="))
        cmd = "/start " + url.split("=")[1]
        await self.telegram(cmd, username="someone_else")
        await self.telegram(cmd, chat="group", username="Alice_1")
        await self.telegram("/start", username="Alice_1")
        await self.telegram("/prompt", username="Alice_1")
        self.assertFalse(self.messages)
        await self.post("settings/persona", name="Бот")
        await self.telegram(cmd, username="alice_1")
        state = (await self.client.get("state")).json()
        self.assertIsNone(state["pairing"])
        self.assertEqual(state["config"]["owner_username"], "alice_1")
        self.assertEqual(state["config"]["name"], "Бот")
        self.assertTrue(state["hasToken"])
        self.assertEqual(len(self.messages), 1)
        await self.telegram("/prompt", username="renamed")
        await self.telegram(cmd, user=456, username="alice_1")
        await self.telegram("/prompt", user=456, username="alice_1")
        self.assertEqual(len(self.messages), 2)
        self.assertEqual(self.app.state.bot.store.settings.owner_username, "renamed")
        self.assertEqual(self.app.state.bot.store.settings.owner, "123")
        await self.post("telegram/stop")

    async def test_link_expiry_cancellation_and_owner_preservation(self):
        self.linked_owner()
        await self.post("settings/telegram", owner_username="Bob_123")
        pending = self.app.state.bot.pairing
        cmd = "/start " + pending.code
        with patch("bot.time.monotonic", return_value=pending.expires + 1):
            await self.telegram(cmd, user=456, username="Bob_123")
        await self.post("telegram/stop")
        self.assertIsNone(self.app.state.bot.pairing)
        await self.post("settings/telegram", owner_username="Bob_123")
        await self.telegram(cmd, user=456, username="Bob_123")
        self.assertEqual(self.app.state.bot.store.settings.owner, "123")
        self.assertFalse(self.messages)
        await self.post("telegram/stop")

    async def test_template_catalog_and_drafts(self):
        self.linked_owner()
        bot = self.app.state.bot
        catalog = (await self.client.get("presets")).json()
        self.assertEqual(catalog, [])
        await self.telegram("/presets")
        self.assertIn("пока нет шаблонов",self.messages[-1]["text"])
        await self.telegram("/preset_s1")
        self.assertIsNone(bot.prompt_draft)
        for field in ("owner_prompt","secretary_prompt","prompt"):
            catalog.append(await self.post("presets",field=field,name="Мой стиль",text="Стиль "+field))
        await self.telegram("/presets")
        menu = self.messages[-1]["text"]
        for item in catalog:
            command = "/preset_" + item["id"]
            self.assertIn(command,menu)
            before = bot.store.settings.model_dump()
            await self.telegram(command)
            self.assertIn(item["text"],self.messages[-1]["text"])
            self.assertEqual(bot.store.settings.model_dump(),before)
            await self.telegram("/save")
            self.assertEqual(bot.store.settings.model_dump(),before | {item["field"]:item["text"]})
        await self.telegram("/preset_"+catalog[0]["id"])
        await self.post("settings/persona",owner_prompt="Текст из панели")
        await self.telegram("/save")
        self.assertIn("не сохранён", self.messages[-1]["text"])
        await self.telegram("/cancel")
        self.assertEqual(bot.store.settings.owner_prompt,"Текст из панели")
        self.assertFalse(self.calls)

    async def test_template_persistence_and_removal(self):
        self.linked_owner()
        bot = self.app.state.bot
        before = bot.store.settings
        saved = await self.post("presets",field="owner_prompt",name="Выходные",text="В субботу отдыхай")
        self.assertEqual(before,bot.store.settings)
        await self.telegram("/presets")
        self.assertIn("Выходные",self.messages[-1]["text"])
        await self.telegram("/preset_"+saved["id"])
        await self.telegram("/append В воскресенье тоже")
        await self.telegram("/keep Отпуск")
        self.assertEqual(before,bot.store.settings)
        await self.telegram("/cancel")
        catalog = (await self.client.get("presets")).json()
        self.assertEqual(catalog[-1]["text"],"В субботу отдыхай\nВ воскресенье тоже")
        self.assertEqual(catalog[-1]["field"],"owner_prompt")
        app = create_app(Path(self.temp.name),httpx.MockTransport(self.provider))
        async with app.router.lifespan_context(app):
            self.assertEqual(list(app.state.bot.presets.items()),catalog)
        self.assertNotIn("В субботу отдыхай".encode(),(Path(self.temp.name)/"bot.db").read_bytes())
        await self.telegram("/preset_"+saved["id"])
        await self.telegram("/save")
        await self.post("presets/"+saved["id"]+"/remove")
        self.assertEqual(bot.store.settings.owner_prompt,saved["text"])
        await self.telegram("/preset_"+saved["id"])
        self.assertIn("не найден",self.messages[-1]["text"])
        self.assertIsNone(bot.prompt_draft)

    async def test_template_edit_and_empty_library(self):
        self.linked_owner()
        before = self.app.state.bot.store.settings
        template = await self.post("presets",field="prompt",name="Мой стиль",text="Кратко")
        path = "presets/"+template["id"]
        other = await self.post("presets",field="prompt",name="Другой",text="Иначе")
        updated = await self.post(path+"/edit",field="prompt",name="Новый стиль",text="Подробно")
        self.assertEqual(updated["id"],template["id"])
        for change in [{"field":"owner_prompt"},{"name":"Другой"},{"text":" "}]:
            data = {"field":"prompt","name":"Первый","text":"Текст"} | change
            self.assertIn((await self.client.post(path+"/edit",json=data)).status_code,[400,422])
        self.assertEqual((await self.client.get("presets")).json(),[updated,other])
        await self.telegram("/preset_"+template["id"])
        self.assertIn("Подробно",self.messages[-1]["text"])
        await self.telegram("/cancel")
        await self.post(path+"/remove")
        await self.post("presets/"+other["id"]+"/remove")
        self.assertEqual((await self.client.get("presets")).json(),[])
        self.assertEqual(self.app.state.bot.store.settings,before)

    async def test_template_access_and_validation(self):
        self.linked_owner()
        for cmd in ("/presets", "/preset_s1", "/preset m1", "/keep тест"):
            await self.telegram(cmd,user=222)
            await self.group(cmd)
            await self.app.state.bot.business_message(self.incoming(cmd))
        self.assertFalse(self.messages or self.requests)
        self.assertIsNone(self.app.state.bot.prompt_draft)
        body = {"field":"prompt","name":"Общий","text":"Один"}
        await self.post("presets",**body)
        for change in [{"field":"token"},{"name":" общий "},{"name":" "},{"name":"Смена\n/keep"},
                       {"name":"д"*49},{"text":" "},{"text":"a"*8001},{"custom":False}]:
            self.assertIn((await self.client.post("presets",json=body|change)).status_code,[400,422])
        self.assertEqual((await self.client.post("presets/s1/remove",json={})).status_code,400)
        await self.post("presets",**(body|{"field":"owner_prompt"}))

    async def test_public_prompt(self):
        self.linked_owner()
        await self.post("settings/ai", key="testing")
        await self.post("settings/persona", prompt="Из панели")
        await self.telegram("/prompt")
        self.assertIn("Из панели", self.messages[-1]["text"])
        await self.telegram("/prompt Новое правило")
        await self.telegram("/append Добавка")
        self.assertEqual(self.app.state.bot.store.settings.prompt, "Из панели")
        await self.telegram("/save")
        state = (await self.client.get("state")).json()
        self.assertEqual(state["config"]["prompt"], "Новое правило\nДобавка")
        self.assertEqual(self.app.state.bot.store.today()["requests"], 0)
        self.assertEqual(self.requests, [])
        await self.telegram("Вопрос", user=456)
        await self.group("@test_bot Другой вопрос")
        for request in self.requests:
            self.assertEqual(request["messages"][0]["role"], "system")
            self.assertIn("Новое правило\nДобавка", request["messages"][0]["content"])
        self.assertEqual(len(self.requests), 2)

    async def test_prompt_routing_and_persistence(self):
        self.linked_owner()
        bot = self.app.state.bot
        await self.post("settings/ai", key="testing")
        prompts = {"secretary_prompt":"От моего имени", "owner_prompt":"Личная инструкция",
                   "prompt":"Открытая инструкция"}
        await self.post("settings/persona", name="Помощник", **prompts)
        await self.telegram("Только мне")
        await bot.business_message(self.incoming("Клиент"))
        await self.telegram("Вопрос", user=456)
        await self.group("@test_bot Сообщение владельца в группе")
        await self.group("Уточнение",uid=456,reply=4)
        await bot.business_message(self.incoming("Продолжение"))
        await self.telegram("Следующий вопрос")
        instructions = [r["messages"][0]["content"] for r in self.requests]
        owner = "Твоё имя — Помощник.\nЛичная инструкция"
        public = "Твоё имя — Помощник.\nОткрытая инструкция"
        self.assertEqual(instructions, [owner, "От моего имени", public, public, public, "От моего имени", owner])
        self.assertNotIn("Только мне", str(self.requests[-2]))
        self.assertNotIn("Клиент", str(self.requests[-1]))
        reopened = Store(Path(self.temp.name))
        try:
            for key, text in prompts.items():
                self.assertEqual(getattr(reopened.settings,key),text)
        finally:
            reopened.db.close()

    async def test_prompt_protocols(self):
        self.linked_owner()
        bot = self.app.state.bot
        await self.post("settings/persona", owner_prompt="Для владельца", secretary_prompt="Для клиента")
        await self.post("settings/ai",provider="anthropic",key="test")
        await self.telegram("Запрос")
        self.assertIn("Для владельца",json.loads(self.calls[-1].content)["system"])
        await self.post("settings/ai",provider="custom",base_url="https://llm.example/v1",protocol="responses",key="test")
        await bot.business_message(self.incoming())
        self.assertEqual(json.loads(self.calls[-1].content)["instructions"],"Для клиента")

    async def test_legacy_prompt_migration(self):
        with TemporaryDirectory() as folder:
            store = Store(Path(folder))
            raw = {"prompt":"Старый промпт"}
            with store.db:
                store.db.execute("INSERT INTO settings VALUES (1,?)",(store.cipher.encrypt(json.dumps(raw).encode()),))
            store.db.close()
            store = Store(Path(folder))
            self.assertEqual(store.settings.secretary_prompt,raw["prompt"])
            self.assertEqual(store.settings.owner_prompt,raw["prompt"])
            store.save(store.settings.model_copy(update={"prompt":"Новая общая инструкция"}))
            store.db.close()
            store = Store(Path(folder))
            self.assertEqual(store.settings.owner_prompt,raw["prompt"])
            self.assertEqual(store.settings.secretary_prompt,raw["prompt"])
            self.assertEqual(store.settings.prompt,"Новая общая инструкция")
            store.db.close()

    async def test_scoped_prompt_commands_and_conflicts(self):
        self.linked_owner()
        bot = self.app.state.bot
        await self.post("settings/persona", prompt="Общий",owner_prompt="Личный",secretary_prompt="Секретарь")
        await self.telegram("/prompt_secretary")
        self.assertIn("Секретарь",self.messages[-1]["text"])
        await self.telegram("/prompt_me Новая инструкция")
        await self.telegram("/append Ещё строка")
        await self.post("settings/persona",secretary_prompt="Новый секретарь")
        await self.telegram("/save")
        self.assertEqual(bot.store.settings.owner_prompt,"Новая инструкция\nЕщё строка")
        await self.telegram("/prompt_secretary Отвечай кратко")
        await self.telegram("/save")
        self.assertEqual(bot.store.settings.secretary_prompt,"Отвечай кратко")
        self.assertEqual(bot.store.settings.prompt,"Общий")
        await self.telegram("/prompt_me Черновик")
        await self.post("settings/persona",owner_prompt="Сохранено в панели")
        await self.telegram("/save")
        self.assertIn("не сохранён",self.messages[-1]["text"])
        response = await self.client.post("settings/persona",json={
            "secretary_prompt":"Устаревшая версия", "owner_prompt":"Замена",
            "previousPrompts":{"secretary_prompt":"Новый секретарь"}})
        self.assertEqual(response.status_code,400)
        self.assertEqual(bot.store.settings.secretary_prompt,"Отвечай кратко")
        self.assertEqual(bot.store.settings.owner_prompt,"Сохранено в панели")
        for field in ("owner_prompt","secretary_prompt"):
            for value in ("  ","а"*8001):
                self.assertEqual((await self.client.post("settings/persona",json={field:value})).status_code,400)

    async def test_prompt_permissions_and_cancel(self):
        self.linked_owner()
        original = self.app.state.bot.store.settings.prompt
        for text in ["/prompt", "/prompt тест", "/prompt_me", "/prompt_secretary", "/prompt_me тест",
                     "/prompt_secretary тест", "/save"]:
            await self.telegram(text, user=456)
            await self.telegram(text, chat="group")
            await self.app.state.bot.business_message(self.incoming(text))
        self.assertEqual(self.messages, [])
        await self.telegram("/prompt Изменение")
        await self.telegram("/cancel")
        await self.telegram("/save")
        self.assertEqual(self.app.state.bot.store.settings.prompt, original)
        await self.telegram("/prompt " + "а"*4000)
        await self.telegram("/append " + "б"*3999)
        self.assertIn("8000/8000", self.messages[-3]["text"])
        await self.telegram("/append лишнее")
        self.assertIn("Лимит", self.messages[-1]["text"])
        self.assertTrue(all(len(m["text"])<=4000 for m in self.messages))
        await self.app.state.bot.stop()
        await self.telegram("/save")
        self.assertEqual(self.app.state.bot.store.settings.prompt, original)

    async def test_prompt_conflicts(self):
        self.linked_owner()
        await self.telegram("/prompt черновик")
        await self.post("settings/persona", prompt="Свежая версия")
        await self.telegram("/save")
        self.assertIn("не сохранён", self.messages[-1]["text"])
        await self.telegram("/prompt Новая версия")
        await self.telegram("/save")
        old = await self.client.post("settings/persona", json={
            "previousPrompt": "Свежая версия", "prompt": "Устарело"})
        self.assertEqual(old.status_code, 400)
        self.assertEqual(self.app.state.bot.store.settings.prompt, "Новая версия")

    async def test_invalid_keys_and_local_only(self):
        for header in [{"Origin": "http://other.invalid"}, {"Host": "other.invalid"}, {"X-Secretary": ""}]:
            self.assertEqual((await self.client.get("state", headers=header)).status_code, 403)
        for path, body in [("ai", {"key": "bad key"}), ("ai", {"context": -1}),
                           ("ai", {"provider":"custom", "base_url":"http://example.org", "key":"s"}),
                           ("telegram", {"token": self.token, "owner": "123"}),
                           ("telegram", {"token": self.token, "owner_username": "@test_bot"}),
                           ("telegram", {"token": self.token, "owner_username": "123456789"}),
                           ("telegram", {"token": self.token, "owner_username": "@bad name"})]:
            result = await self.client.post("settings/" + path, json=body)
            self.assertEqual(result.status_code, 400)
            self.assertNotIn(self.token, result.text)
        self.assertFalse((await self.client.get("state")).json()["hasKey"])
