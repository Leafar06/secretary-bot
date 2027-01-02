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
from backend.server import create_app
from backend.bot import UNAVAILABLE
from backend.storage import Store


class Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.messages = []
        self.requests = []
        self.calls = []
        self.balances = []
        self.balance = {"is_available": True, "balance_infos": [
            {"currency": "CNY", "total_balance": "10.001234", "granted_balance": "1.00",
             "topped_up_balance": "9.001234"}]}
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
        for method,path in [("get","state"),("get","state?view=overview"),("get","state?view=events"),
                            ("get","state?view=maintenance"),("get","state?view=updates"),
                            ("post","admin/diagnose"),("post","host/prepare"),("post","host/confirm"),
                            ("get","state?view=finance"),("post","finance/refresh"),
                            ("get","state?view=monitor"),("get","state?view=docker"),
                            ("post","docker/access"),("post","docker/prepare"),("post","docker/confirm"),("post","docker/cancel"),
                            ("get","admin/report?source=all"), ("post","settings/admin"),
                            ("get","state?view=alerts"), ("post","settings/alerts"), ("post","alerts/test"),
                            ("post","settings/ai"),("post","settings/persona"),
                            ("post","settings/telegram"),("post","models"),("post","telegram/stop"),
                            ("post","telegram/groups?action=enable"),("post","telegram/secretary?action=enable"),
                            ("get","presets"),("post","presets"),("post","presets/u1/remove"),("post","presets/u1/edit"),
                            ("get","contacts"),("post","contacts"),("get","context"),("post","context/settings"),
                            ("post","password"),("post","context/clear")]:
            response = await self.client.request(method,path)
            self.assertEqual(response.status_code,401,path)
        self.assertEqual((await self.client.get("/../health")).status_code,200)

    async def test_overview_usage_and_journal(self):
        store = self.app.state.bot.store
        cfg = store.settings.model_copy(update={"key": "private-api-key", "token": self.token})
        store.save(cfg)
        store.record(cfg, 125, 0.03)
        store.record(cfg, 25, None)
        with store.db:
            store.db.execute("INSERT INTO usage(created,tokens,provider) VALUES('2001-01-01',70,'openai')")
        for i in range(105):
            store.event(f"event {i}")
        response = await self.client.get("state?view=overview")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(cfg.key, response.text)
        self.assertNotIn(cfg.token, response.text)
        overview = response.json()["overview"]
        self.assertEqual(overview["usage"], {"requests": 2, "tokens": 150})
        self.assertEqual(len(overview["events"]), 4)
        self.assertEqual(overview["events"][0]["label"], "event 104")
        self.assertGreaterEqual(overview["uptime"], 0)
        self.assertTrue(overview["samples"])
        journal = (await self.client.get("state?view=events")).json()
        self.assertEqual(len(journal["events"]), 100)
        self.assertEqual(journal["events"][-1]["label"], "event 5")
        self.assertNotIn("overview", journal)
        self.assertNotIn("overview", (await self.client.get("state")).json())
        self.assertFalse(self.requests)

    async def finance(self, days=7):
        response = await self.client.get(f"state?view=finance&days={days}")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("secret-key", response.text)
        return response.json()["finance"]

    async def test_finance_account_history(self):
        await self.post("settings/ai", provider="openai", key="secret-key")
        self.assertEqual((await self.client.post("finance/refresh")).status_code, 400)
        self.assertFalse(self.balances)
        self.balance["balance_infos"].append({"currency":"USD", "total_balance":"0.15",
                                               "topped_up_balance":"0.15", "granted_balance":"0"})
        await self.post("settings/ai", provider="deepseek", key="secret-key")
        # Saving a new key schedules the initial snapshot without opening the tab.
        initial = await self.finance()
        req = self.balances[-1]
        self.assertEqual((req.method, str(req.url)), ("GET", "https://api.deepseek.com/user/balance"))
        self.assertEqual(req.headers["authorization"], "Bearer secret-key")
        self.assertEqual(initial["balances"][0]["total_balance"], "10.001234")
        self.assertIsNone(initial["balances"][0]["change"])
        self.balance["balance_infos"][0].update(total_balance="9.990003", topped_up_balance="8.990003")
        await self.post("finance/refresh")
        count = len(self.balances)
        data = await self.finance(1)
        self.assertEqual(len(self.balances), count)
        self.assertEqual(data["balances"][0]["change"], "-0.011231")
        self.assertEqual(data["balances"][1]["change"], "0.00")
        self.assertTrue(data["available"])
        self.assertNotIn("finance", (await self.client.get("state")).json())
        self.balance["balance_infos"][0]["total_balance"] = "secret-key"
        await self.post("finance/refresh")
        stale = await self.finance()
        self.assertTrue(stale["error"])
        self.assertEqual(stale["updated"], data["updated"])
        await self.post("settings/ai", key="new-key")
        await self.post("finance/refresh")
        self.assertEqual((await self.finance())["balances"], [])
        self.assertNotIn(b"secret-key", (Path(self.temp.name)/"bot.db").read_bytes())

    async def test_finance_usage(self):
        self.linked_owner()
        store = self.app.state.bot.store
        store.record(store.settings, 500, 0.01)
        await self.post("settings/ai", provider="deepseek", key="secret-key", model="deepseek-flash")
        self.usage = {"total_tokens": 25, "prompt_tokens": 18, "completion_tokens": 7,
                      "prompt_cache_hit_tokens": 16, "prompt_cache_miss_tokens": 2,
                      "completion_tokens_details": {"reasoning_tokens": 5}}
        await self.telegram("Вопрос")
        totals = (await self.finance())["usage"]
        self.assertEqual(totals, dict(requests=1, known=1, tokens=25, prompt=18, completion=7,
                                      cached=16, uncached=2, reasoning=5))
        self.usage = {}
        await self.telegram("Ещё")
        day = (await self.finance())["today"]
        with store.db:
            store.db.execute("""INSERT INTO usage(created,tokens,provider)
                             VALUES(date(?, '-1 day'),40,'deepseek')""", (day,))
        today = (await self.finance(1))["usage"]
        self.assertEqual((today["requests"], today["known"], today["tokens"]), (2, 1, 25))
        week = await self.finance()
        self.assertEqual(week["usage"]["tokens"], 65)
        self.assertIsNone(week["usage"]["prompt"])
        self.assertEqual(len(week["daily"]), 2)
        self.assertEqual((await self.client.get("state?view=finance&days=999")).status_code, 400)

    async def test_finance_midnight_and_restart(self):
        from datetime import date, timedelta
        from backend.finance import Finance
        await self.post("settings/ai", provider="deepseek", key="secret-key")
        first = await self.finance()
        tomorrow = date.today() + timedelta(days=1)
        with patch("backend.finance.date") as clock:
            clock.today.return_value = tomorrow
            following = await self.finance(1)
            self.assertEqual(following["daily"], [])
            self.assertIsNone(following["since"])
            self.assertEqual(following["updated"], first["updated"])
        store = Store(Path(self.temp.name))
        try:
            report = Finance(store, None).report(30)
            self.assertEqual(report["balances"], first["balances"])
            self.assertEqual(report["updated"], first["updated"])
        finally:
            store.db.close()

    async def test_finance_old_response_discarded(self):
        await self.post("settings/ai", provider="deepseek", key="secret-key")
        await self.finance()
        entered, release = asyncio.Event(), asyncio.Event()
        async def delayed(client, cfg):
            if cfg.key == "secret-key":
                entered.set()
                await release.wait()
                return {"available":True, "balances":{"CNY":{"total_balance":"111.111"}}}
            return {"available":False, "balances":{"CNY":{"total_balance":"0"}}}
        with patch("backend.finance.deepseek_balance", delayed):
            task = asyncio.create_task(self.client.post("finance/refresh"))
            await asyncio.wait_for(entered.wait(), 2)
            await self.post("settings/ai", key="new-key")
            release.set()
            await task
            data = await self.finance()
            self.assertFalse(data["available"])
            self.assertNotIn("111.111", str(data))
            self.assertEqual(data["balances"][0]["total_balance"], "0")

    async def test_finance_missing_text_and_invalid_counts(self):
        self.linked_owner()
        await self.post("settings/ai", provider="deepseek", key="secret-key")
        self.usage = {"prompt_tokens": 12, "completion_tokens": 6, "total_tokens":18,
                      "prompt_tokens_details":{"cached_tokens":8},
                      "completion_tokens_details":{"reasoning_tokens":6}}
        self.failure = "no_text"
        await self.telegram("Первый вопрос")
        self.assertEqual(self.messages[-1]["text"], UNAVAILABLE)
        self.assertEqual((await self.finance())["usage"]["cached"], 8)
        self.usage = {"total_tokens":-1, "prompt_tokens":True, "completion_tokens":"abc"}
        self.failure = None
        await self.telegram("Второй вопрос")
        self.assertEqual(self.messages[-1]["text"], "ответ")
        data = (await self.finance())["usage"]
        self.assertEqual((data["tokens"], data["requests"], data["known"]), (18, 2, 1))
        self.assertIsNone(data["prompt"])

    async def test_operations_independent_installations(self):
        other = create_app(Path(self.temp.name)/"other", httpx.MockTransport(self.provider))
        await self.enterAsyncContext(other.router.lifespan_context(other))
        other_client = await self.enterAsyncContext(httpx.AsyncClient(
            base_url="http://127.0.0.1:8765/api/", headers={"X-Secretary":"panel"},
            transport=httpx.ASGITransport(app=other)))
        first = self.app.state.bot
        second = other.state.bot
        other_access = second.store.access
        foreign_cookie = self.client.cookies.get("secretary_local")
        other_client.cookies.set("secretary_local",foreign_cookie)
        for path, body in [("settings/telegram",dict(token=self.token,owner_username="Alice")),
                           ("host/prepare",dict(action="reboot")), ("admin/diagnose",{})]:
            self.assertEqual((await other_client.post(path,json=body)).status_code,401)
        other_client.cookies.clear()
        self.assertEqual((await other_client.post("login",json={"code":other_access.issue()})).status_code,200)
        await self.post("settings/telegram",token=self.token,owner_username="Alice")
        token2="987654321:"+"z"*32
        self.bot_identity = dict(id=987654321, username="different_bot",is_bot=True)
        response = await other_client.post("settings/telegram",json=dict(token=token2,owner_username="Bob"))
        self.assertEqual(response.status_code,200)
        link1,link2 = first.pairing.code,second.pairing.code
        async def message(bot,uid,name,text):
            await bot.handle({"text":text,"from":{"id":uid,"username":name},"chat":{"type":"private","id":uid}})
        await message(second,456,"Bob","/start "+link1)
        self.assertFalse(second.store.settings.owner)
        await message(first,123,"Alice","/start "+link1)
        await message(second,456,"Bob","/start "+link2)
        self.assertEqual(second.store.settings.username,"different_bot")
        await message(second,123,"Bob","/login")
        self.assertIn("недоступна",self.messages[-1]["text"])
        await message(first,123,"Alice","/login")
        code = re.search(r"[0-9]{8}",self.messages[-1]["text"])[0]
        self.assertEqual((await other_client.post("login",json={"code":code})).status_code,401)
        self.assertEqual((await self.client.post("login",json={"code":code})).status_code,200)
        self.assertNotEqual((Path(self.temp.name)/"master.key").read_bytes(),
                            (Path(self.temp.name)/"other/master.key").read_bytes())
        self.assertEqual(first.store.settings.owner,"123")
        self.assertEqual(second.store.settings.owner,"456")
        self.assertNotIn(token2,(await other_client.get("state")).text)

    async def test_operations_wrong_bot_identity(self):
        self.bot_identity = dict(id=999,username="other_bot",is_bot=True)
        result = await self.client.post("settings/telegram",json=dict(token=self.token,owner_username="Alice"))
        self.assertEqual(result.status_code,400)
        self.assertIsNone(self.app.state.bot.pairing)

    async def test_review_diagnosis_filters_login_code(self):
        self.linked_owner()
        await self.post("settings/ai",key="secret-key")
        await self.post("settings/admin", admin_enabled=True,admin_ai=True)
        code=self.access.issue()
        result=await self.client.post("admin/diagnose",json=dict(question="Что означает "+code))
        self.assertEqual(result.status_code,400)
        self.assertNotIn(code,result.text)
        self.assertFalse(self.calls)

    async def test_review_expired_proof_during_pairing(self):
        self.linked_owner()
        bot=self.app.state.bot
        async def webhook(token,method,**kwargs):
            if method=="getUpdates":
                await asyncio.Event().wait()
            with bot.store.db as db:
                db.execute("UPDATE sessions SET verified_until=0")
            return {}
        with patch.object(bot,"identify",return_value="other_bot"),patch.object(bot,"tg",webhook):
            result=await self.client.post("settings/telegram",json=dict(owner_username="Next",token=self.token))
            self.assertEqual(result.status_code,403)
            self.assertIsNone(bot.pairing)

    async def test_operations_diagnosis(self):
        self.linked_owner()
        await self.post("settings/ai", key="secret-key", daily_requests=2)
        self.assertEqual((await self.client.post("admin/diagnose",json={})).status_code,400)
        await self.post("settings/admin",admin_enabled=True,admin_ai=True)
        await self.telegram("/diagnose",user=456)
        self.assertFalse(self.calls)
        self.app.state.bot.ai_error = "secret-raw-error"
        fleet = dict(timestamp=int(time.time()), containers=[dict(name="worker",state="running",
                     status="Up",stats=None,restarts=4,faults={"timeout":3,"secret-key":1})])
        with patch("backend.administrator.docker_snapshot",return_value=fleet):
            self.assertEqual((await self.post("admin/diagnose"))["text"],"ответ")
            await self.telegram("/diagnose")
            self.assertEqual(len(self.requests),2)
            for request in self.requests:
                self.assertIn("таймаут",str(request))
                self.assertIn("перезапусков",str(request))
                self.assertNotIn("secret-",str(request))
        self.assertEqual((await self.client.post("admin/diagnose", json={"action":"reboot"})).status_code,422)
        self.assertEqual(len(self.requests),2)

    async def test_operations_actions(self):
        root = Path(self.temp.name)
        target = root/"command"
        target.touch()
        state = dict(timestamp=time.time(),nonce="a"*32,revision="b"*40,latest="c"*40,count=1,
                     checked=int(time.time()),preview=False,images=[],extra="private")
        with patch.dict("os.environ", SECRETARY_HOST=str(root/"host.json"), SECRETARY_HOST_REQUEST=str(target)):
            def publish(**changes):
                (root/"host.json").write_text(json.dumps(state | changes))
            publish()
            response = await self.client.get("state?view=updates")
            self.assertEqual(response.status_code,200)
            self.assertNotIn('"extra"',response.text)
            self.assertNotIn("a"*32,response.text)
            self.assertEqual(response.json()["host"]["latest"],"c"*40)
            self.assertEqual((await self.client.post("host/prepare",json={"action":"shell"})).status_code,422)
            ticket = await self.post("host/prepare",action="update")
            async with httpx.AsyncClient(base_url=self.client.base_url,headers={"X-Secretary":"panel"},
                        transport=httpx.ASGITransport(app=self.app)) as other:
                await other.post("login",json={"code":self.access.issue()})
                self.assertEqual((await other.post("host/confirm",json={"code":ticket["code"]})).status_code,400)
                self.assertFalse(target.read_bytes())
            publish(latest="d"*40)
            self.assertEqual((await self.client.post("host/confirm",json={"code":ticket["code"]})).status_code,400)
            self.assertEqual(target.read_bytes(),b"")
            ticket = await self.post("host/prepare",action="update")
            await self.post("host/confirm",code=ticket["code"])
            self.assertEqual(json.loads(target.read_text())["target"],"d"*40)
            self.assertEqual((await self.client.post("host/confirm",json={"code":ticket["code"]})).status_code,400)
            for changes in ({"timestamp":0},{"preview":True},{"busy":True}):
                publish(**changes)
                self.assertEqual((await self.client.post("host/prepare",json={"action":"reboot"})).status_code,400)
            publish()
            self.client.cookies.clear()
            await self.post("password-login", username="admin",password="password")
            self.assertEqual((await self.client.post("host/prepare",json={"action":"reboot"})).status_code,403)

    async def test_operations_host_proof_expiry(self):
        root = Path(self.temp.name)
        status, target = root/"state.json",root/"request"
        with patch.dict("os.environ",SECRETARY_HOST=str(status),SECRETARY_HOST_REQUEST=str(target)):
            def publish():
                status.write_text(json.dumps(dict(timestamp=time.time(),nonce="c"*32,preview=False)))
            publish()
            with patch("backend.auth.time.time",return_value=time.time()+290):
                publish()
                ticket=await self.post("host/prepare",action="reboot")
            with patch("backend.auth.time.time",return_value=time.time()+310):
                publish()
                r=await self.client.post("host/confirm",json={"code":ticket["code"]})
                self.assertEqual(r.status_code,403)
                self.assertFalse(target.exists())

    async def test_operations_alerts(self):
        await self.post("settings/ai",provider="deepseek",key="secret-key")
        engine = await self.alert_setup("all",cpu=None,memory=None,disk=None,stopped=False,unhealthy=False,
                                        missing=False,balance_cny=12,api=True,updates=True,reboot=True,
                                        backup=True,restarts=True)
        bot=self.app.state.bot
        bot.api_failed=True
        host=dict(reboot=True,count=2,latest="d"*40,backupFailed=True)
        fleet={"containers":[dict(name="db",state="running",restarts=4)]}
        with patch("backend.alerts.host_status",return_value=host),patch("backend.alerts.docker_snapshot",return_value=fleet):
            for n in (0,5,10,15,20):
                await engine.check(n)
            self.assertEqual(len(self.messages),1)
            for part in ("CNY","API","GitHub","копи","перезагруз","db"):
                self.assertIn(part,self.messages[0]["text"])
            self.assertEqual(self.messages[0]["chat_id"],123)
            self.assertFalse(self.calls)
            bot.api_failed=False
            host.update(reboot=False,count=0,backupFailed=False)
            fleet["containers"][0]["restarts"]=0
            for n in (25,30,35):
                await engine.check(n)
            self.assertEqual(len(self.messages),2)
            self.assertIn("Восстановлено",self.messages[-1]["text"])

    async def test_review_no_fresh_balance_on_failed_check(self):
        await self.post("settings/ai",provider="deepseek",key="secret-key")
        await self.post("finance/refresh")
        self.assertTrue(self.app.state.finance.fresh_balance())
        self.balance = {"is_available":False, "balance_infos":[]}
        await self.post("finance/refresh")
        self.assertFalse(self.app.state.finance.fresh_balance())
        previous = await self.finance()
        self.assertTrue(previous["error"])
        self.assertEqual(previous["balances"][0]["total_balance"],"10.001234")

    async def test_review_expired_command_result(self):
        root = Path(self.temp.name)
        status, target = root/"state.json",root/"request"
        with patch.dict("os.environ",SECRETARY_HOST=str(status),SECRETARY_HOST_REQUEST=str(target)):
            def publish(nonce):
                status.write_text(json.dumps(dict(timestamp=time.time(),nonce=nonce*32,preview=False,result="done")))
            publish("c")
            ticket = await self.post("host/prepare",action="check")
            await self.post("host/confirm",code=ticket["code"])
            async def view():
                return (await self.client.get("state?view=updates")).json()["host"]
            self.assertTrue((await view())["busy"])
            with patch("backend.operations.time.monotonic",return_value=time.monotonic()+15):
                self.assertEqual((await view())["result"],"unconfirmed")
            publish("d")
            self.assertEqual((await view())["result"],"done")

    async def test_metrics_sampling(self):
        from backend.dashboard import Overview
        monitor = Overview(Path(self.temp.name))
        with patch("backend.dashboard.read_cpu", side_effect=[(100, 60), (200, 135)]), \
                patch("backend.dashboard.read_memory", return_value=(512, 1024)):
            monitor.sample()
            self.assertEqual(monitor.samples[-1][1:], [None, 50])
            monitor.sample()
            self.assertEqual(monitor.samples[-1][1:], [25, 50])
        with patch("backend.dashboard.read_cpu", side_effect=OSError), patch("backend.dashboard.counters", return_value={}), \
                patch("backend.dashboard.read_memory", side_effect=OSError), \
                patch("backend.dashboard.shutil.disk_usage", side_effect=OSError):
            for _ in range(455):
                monitor.sample()
        self.assertIsNone(monitor.disk)
        self.assertIsNone(monitor.memory)
        self.assertEqual(monitor.samples[-1][1:], [None, None])
        self.assertEqual(len(monitor.samples), 451)

    async def test_system_view_and_counter_resets(self):
        from backend.dashboard import rates, usage
        self.assertEqual(usage((100, 20), (200, 80)), 40)
        self.assertIsNone(usage((100, 20), (50, 5)))
        self.assertEqual(rates({"eth0": (20, 30)}, {"eth0": (40, 40)}, 2), [10, 5])
        self.assertEqual(rates({"eth0": (80, 30)}, {"eth0": (2, 4)}, 2), [0, 0])
        self.assertEqual(rates({}, {"eth0": (40, 40)}, 2), [None, None])
        self.assertEqual(rates({"a": (0, 0)}, {"a": (90, 90)}, 25), [None, None])
        answer = (await self.client.get("state?view=monitor")).json()
        system = answer["monitor"]
        self.assertEqual(system["samples"][-1][0], system["network"][-1][0])
        self.assertEqual(system["samples"][-1][0], system["io"][-1][0])
        self.assertNotIn("fleet", answer)
        self.assertEqual(self.requests, [])

    async def test_docker_cli_projection_and_freshness(self):
        from scripts.monitor import listing, measure
        cid = "a" * 64
        row, stopped = listing(f"{cid}\tbot\tapp:1\trunning\tUp 3 minutes (healthy)\tdev\tbot\n"
                               f"{cid}\tother\tdb:1\texited\tExited (1) 2 days ago")
        self.assertEqual(row["project"], "dev")
        self.assertEqual(stopped["project"], "")
        row["stats"] = measure({"CPUPerc":"152.22%", "MemUsage":"1.5MiB / 2GiB",
                                "NetIO":"12.3kB / 1MB","BlockIO":"0B / 512B","PIDs":"7"})
        self.assertEqual(row["stats"]["used"], 1572864)
        self.assertEqual(row["stats"]["cpu"], 152.22)
        self.assertEqual(row["stats"]["rx"], 12300)
        self.assertEqual(row["stats"]["pids"], 7)
        self.assertIsNone(measure({"CPUPerc":"NaN%"})["cpu"])
        row["labels"] = {"secret": "not-for-panel"}
        source = Path(self.temp.name) / "sample.json"
        async def fetch():
            response = await self.client.get("state?view=docker")
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("not-for-panel", response.text)
            return response.json()["fleet"]
        with patch.dict("os.environ", SECRETARY_METRICS=""):
            self.assertEqual(await fetch(), {"error":"disabled"})
        with patch.dict("os.environ", SECRETARY_METRICS=str(source)):
            self.assertEqual(await fetch(), {"error":"missing"})
            source.write_text("{")
            self.assertEqual(await fetch(), {"error":"missing"})
            data = dict(timestamp=int(time.time()), version="29", containers=[row, stopped])
            source.write_text(json.dumps(data))
            fresh = await fetch()
            self.assertEqual(len(fresh["containers"]), 2)
            self.assertIsNone(fresh["containers"][1]["stats"])
            data["timestamp"] -= 30
            source.write_text(json.dumps(data))
            self.assertEqual(await fetch(), {"error":"stale"})

    async def test_regression_admin_start_without_key(self):
        self.linked_owner()
        await self.post("settings/admin", admin_enabled=True, admin_sources="server")
        await self.telegram("/start")
        self.assertIn("/server", self.messages[-1]["text"])
        self.assertNotIn(UNAVAILABLE, self.messages[-1]["text"])
        await self.telegram("/start", user=456)
        self.assertNotIn("/server", self.messages[-1]["text"])
        self.assertIn(UNAVAILABLE, self.messages[-1]["text"])

    async def test_regression_pairing_uses_new_owner_settings(self):
        self.linked_owner()
        await self.post("settings/admin", admin_enabled=True, admin_ai=True, admin_private=True)
        await self.post("settings/telegram", owner_username="Bob_123")
        bot = self.app.state.bot
        await self.telegram("/start " + bot.pairing.code, user=456, username="Bob_123")
        self.assertFalse(bot.store.settings.admin_enabled)
        self.assertNotIn("/docker", self.messages[-1]["text"])
        self.assertNotIn("/server", self.messages[-1]["text"])

    async def test_regression_group_ask_strips_bot_mention(self):
        self.linked_owner()
        await self.post("settings/ai", key="test")
        await self.group("/ask@test_bot @test_bot, подскажи")
        self.assertEqual(self.requests[-1]["messages"][-1]["content"], "подскажи")
        await self.group("/ask@test_bot @test_bot")
        self.assertEqual(len(self.requests), 1)

    async def test_help_public_private_and_group(self):
        self.linked_owner()
        await self.post("settings/admin",admin_enabled=True,admin_ai=True,admin_private=True)
        await self.telegram("/start",user=456)
        self.assertIn("/help",self.messages.pop()["text"])
        await self.telegram("/help",user=456)
        reply = self.messages.pop()
        self.assertEqual(reply["chat_id"],456)
        self.assertEqual(set(re.findall(r"/\w+",reply["text"])),{"/ask","/help","/start","/clear"})
        await self.group("/help",uid=456)
        await self.group("/help@other_bot",uid=456)
        await self.app.state.bot.business_message(self.incoming("/help"))
        self.assertFalse(self.messages)
        await self.group("/HELP@Test_Bot",uid=456)
        group = self.messages.pop()
        self.assertEqual(group["message_thread_id"],42)
        self.assertEqual(group["reply_parameters"]["message_id"],777)
        self.assertIn("/ask@test_bot",group["text"])
        self.assertIn("/help@test_bot",group["text"])
        self.assertIn("Ответить",group["text"])
        self.assertEqual(set(re.findall(r"/\w+",group["text"])),{"/help","/ask"})
        await self.group("/help@test_bot")
        self.assertEqual(self.messages.pop()["text"],group["text"])
        self.assertFalse(self.calls)

    async def test_help_owner_permissions_and_context(self):
        self.linked_owner()
        bot = self.app.state.bot
        await self.telegram("/help")
        reply = self.messages.pop()
        self.assertTrue(reply["protect_content"])
        for command in ("/login","/logout","/prompt_admin","/presets","/clear@test_bot","/save"):
            self.assertIn(command,reply["text"])
        self.assertNotIn("/admin",reply["text"])
        await self.post("settings/ai",key="secret-key")
        await self.post("settings/admin",admin_enabled=True,admin_sources="server")
        await self.telegram("/help")
        server = self.messages.pop()["text"]
        self.assertIn("/server",server)
        self.assertNotIn("/docker",server)
        await self.post("settings/admin",admin_sources="docker",admin_ai=True,admin_private=True)
        await self.telegram("/help")
        docker = self.messages.pop()["text"]
        self.assertIn("/docker_manage",docker)
        self.assertNotIn("/docker_stop",docker)
        self.assertNotIn("/server",docker)
        uid, _ = self.docker_fixture()
        await self.post("docker/access",id=uid,access="both")
        await self.telegram("/prompt личный черновик")
        draft = bot.prompt_draft
        await self.telegram("/help@test_bot")
        full = self.messages.pop()["text"]
        for command in ("/docker_start","/docker_stop","/docker_restart","/docker_confirm","/docker_cancel"):
            self.assertIn(command,full)
        self.assertNotIn("личный черновик",full)
        self.assertNotIn("secret-key",full)
        self.assertEqual(bot.prompt_draft,draft)
        self.assertFalse(bot.store.context("private:123",0))
        self.assertFalse(self.calls)

    async def test_group_commands_require_our_username(self):
        self.linked_owner()
        await self.post("settings/ai",key="test")
        store = self.app.state.bot.store
        store.remember("group:-1001:42", 9, [["вопрос","ответ"]])
        for uid in (123,456):
            for text in ("/login", "/admin", "/docker_stop demo", "/prompt тест", "/clear",
                         "/ask вопрос", "/ask @test_bot вопрос", "/ask@ вопрос",
                         "/ask@other_bot @test_bot вопрос", "/clear@test_bot_other"):
                await self.group(text,uid=uid,reply=9)
                await self.telegram(text,user=uid,chat="group")
        self.assertFalse(self.messages or self.calls)
        self.assertTrue(store.context("group:-1001:42",9))
        await self.group("/ask@TeSt_BoT вопрос",uid=456)
        self.assertEqual(self.requests[-1]["messages"][-1]["content"],"вопрос")
        await self.telegram("/ask личный вопрос",user=456)
        self.assertEqual(self.requests[-1]["messages"][-1]["content"],"личный вопрос")
        self.assertEqual(len(self.requests),2)

    async def test_regression_cpu_invalid_deltas(self):
        from backend.dashboard import usage
        self.assertIsNone(usage((100, 40), (110, 30)))
        self.assertIsNone(usage((100, 40), (110, 70)))

    async def test_regression_missing_metrics_not_sent_to_provider(self):
        self.linked_owner()
        await self.post("settings/ai", key="test")
        await self.post("settings/admin", admin_enabled=True, admin_ai=True, admin_sources="server")
        monitor = self.app.state.overview
        with patch("backend.dashboard.read_cpu", side_effect=OSError), patch("backend.dashboard.read_memory", side_effect=OSError), \
                patch("backend.dashboard.shutil.disk_usage", side_effect=OSError), patch("backend.dashboard.counters", return_value={}), \
                patch("backend.dashboard.Path.read_text", side_effect=OSError):
            monitor.sample()
            await self.telegram("/admin Как сервер?")
        self.assertFalse(self.calls)
        self.assertNotIn("ядер: 0", self.messages[-1]["text"])

    async def test_review_failed_reply_does_not_pause_other_chats(self):
        from backend.providers import Problem
        self.linked_owner()
        bot = self.app.state.bot
        self.updates = [{"update_id":i, "message":{"date":int(time.time())+2,
                        "text":"/login", "chat":{"id":uid,"type":"private"}, "from":{"id":uid}}}
                        for i,uid in enumerate((456,123),1)]
        original = bot.tg
        async def send(token, method, **data):
            if method == "sendMessage" and data["chat_id"] == 456:
                raise Problem("Доступ запрещён.")
            return await original(token, method, **data)
        with patch.object(bot,"tg",send):
            await self.post("telegram/start")
            await asyncio.wait_for(self.sent.wait(),2)
            self.assertEqual(bot.status,"on")
            self.assertEqual([m["chat_id"] for m in self.messages],[123])
            self.assertTrue(self.messages[0]["protect_content"])
            await self.post("telegram/stop")

    async def test_review_single_confirmation_per_target(self):
        cid, agent = self.docker_fixture()
        self.linked_owner()
        await self.post("settings/admin",admin_enabled=True)
        await self.post("docker/access",id=cid,access="both")
        bot = self.app.state.bot
        await self.telegram("/docker_restart demo")
        self.assertIn("telegram",bot.docker.pending)
        ticket = await self.post("docker/prepare",id=cid,action="restart")
        folder = Path(self.temp.name)
        async def respond():
            while not (folder/"request.json").exists():
                await asyncio.sleep(.01)
            job = json.loads((folder/"request.json").read_text())
            agent["result"] = dict(key=job["key"],status="ok")
            (folder/"control.json").write_text(json.dumps(agent))
        async with asyncio.timeout(3):
            await asyncio.gather(respond(), self.post("docker/confirm",code=ticket["code"]))
        self.assertFalse(bot.docker.pending)

    def test_review_monitor_local_context(self):
        from scripts import monitor
        with patch.dict("os.environ",DOCKER_HOST="tcp://example.invalid:1234"), \
                patch("scripts.monitor.shutil.which",return_value="docker"), \
                patch("scripts.monitor.subprocess.run",side_effect=AssertionError("unexpected Docker call")):
            with self.assertRaises(SystemExit):
                monitor.run()

    def test_review_monitor_pins_context(self):
        from scripts import monitor
        from types import SimpleNamespace
        def run(argv, **kw):
            if argv[1:3] == ["context","show"]:
                return SimpleNamespace(stdout="desktop-linux\n")
            if argv[1:3] == ["context","inspect"]:
                return SimpleNamespace(stdout="npipe:////./pipe/docker_engine\n")
            self.assertEqual(argv[1:4],["--context","desktop-linux","ps"])
            raise SystemExit(0)
        with patch.dict("os.environ",DOCKER_HOST=""), patch("scripts.monitor.shutil.which",return_value="docker"), \
                patch("scripts.monitor.subprocess.run",side_effect=run):
            with self.assertRaises(SystemExit) as stopped:
                monitor.run()
            self.assertEqual(stopped.exception.code,0)

    async def test_review_logout_during_telegram_start(self):
        self.linked_owner()
        bot = self.app.state.bot
        real = bot.tg
        async def delayed(token, method, **data):
            reply = await real(token, method, **data)
            if method == "getWebhookInfo":
                self.access.revoke_all()
            return reply
        with patch.object(bot,"tg",delayed):
            result = await self.client.post("telegram/start",json={})
        self.assertEqual(result.status_code,401)
        self.assertFalse(bot.task or bot.store.running())

    async def test_review_detached_owner_still_requires_code(self):
        self.linked_owner()
        await self.post("settings/telegram",token="")
        await self.post("logout")
        await self.post("password-login",username="admin",password="password")
        body = dict(token=self.token,owner_username="Alice")
        r = await self.client.post("settings/telegram",json=body)
        self.assertEqual(r.status_code,403)
        self.assertIsNone(self.app.state.bot.pairing)
        self.assertTrue((await self.client.get("state")).json()["telegramProofRequired"])
        await self.post("login",code=self.access.issue())
        self.assertFalse((await self.client.get("state")).json()["telegramProofRequired"])
        await self.post("settings/telegram",**body)
        await self.post("telegram/stop")

    async def test_review_context_survives_unrelated_setting_during_send(self):
        self.linked_owner()
        await self.post("settings/ai",key="test")
        bot = self.app.state.bot
        original = bot.tg
        async def send(token, method, **data):
            if method == "sendMessage":
                await self.post("settings/admin",admin_enabled=True)
            return await original(token, method, **data)
        with patch.object(bot,"tg",send):
            await self.telegram("личное")
            await bot.business_message(self.incoming("деловое"))
        self.assertEqual(bot.store.context("private:123",0),[["личное","ответ"]])
        self.assertEqual(bot.store.context("business:123:456",0),[["деловое","ответ"]])

    async def test_review_docker_target_ambiguity(self):
        cid, agent = self.docker_fixture()
        self.linked_owner()
        await self.post("settings/admin",admin_enabled=True)
        await self.post("docker/access",id=cid,access="both")
        folder = Path(self.temp.name)
        fleet = json.loads((folder/"snapshot.json").read_text())
        second = "a"*64
        fleet["containers"].append(fleet["containers"][0] | {"name":cid[:12],"id":second[:12]})
        agent["targets"][second] = cid[:12]
        (folder/"control.json").write_text(json.dumps(agent))
        (folder/"snapshot.json").write_text(json.dumps(fleet))
        await self.post("docker/access",id=second,access="both")
        await self.telegram("/docker_stop " + cid[:12])
        self.assertNotIn("/docker_confirm",self.messages[-1]["text"])
        self.assertFalse(self.app.state.bot.docker.pending)
        await self.telegram("/docker_stop " + second)
        self.assertIn("/docker_confirm",self.messages[-1]["text"])

    async def test_review_distinguish_ongoing_docker_faults(self):
        engine = await self.alert_setup("docker")
        row = dict(name="web",state="running",status="Up (unhealthy)")
        with patch("backend.alerts.docker_snapshot",return_value={"containers":[row]}):
            for t in (0,5,10):
                await engine.check(t)
            self.assertIn("не прошёл",self.messages[-1]["text"])
            row.update(state="exited",status="Exited (1)")
            for t in (12,17,22,28):
                await engine.check(t)
            self.assertEqual(len(self.messages),2)
            self.assertIn("остановлен",self.messages[-1]["text"])
            self.assertIn("остановлен",engine.public()["active"][0])
            row.update(state="running",status="Up (healthy)")
            for t in (30,35,40):
                await engine.check(t)
            self.assertEqual(len(self.messages),3)
            self.assertIn("Восстановлено",self.messages[-1]["text"])

    async def test_review_independent_fault_delay(self):
        engine = await self.alert_setup("docker")
        row = dict(name="web",state="running",status="Up (unhealthy)")
        with patch("backend.alerts.docker_snapshot",return_value={"containers":[row]}):
            await engine.check(0)
            await engine.check(8)
            row.update(state="exited",status="Exited (1)")
            await engine.check(10)
            self.assertFalse(self.messages)
            await engine.check(20)
            self.assertEqual(len(self.messages),1)

    async def test_review_alerts_without_rules_after_source_change(self):
        engine = await self.alert_setup("server",stopped=False,unhealthy=False,missing=False)
        await self.post("settings/admin",admin_sources="docker")
        await engine.check(0)
        self.assertTrue(engine.public()["error"])
        self.assertIsNone(engine.public()["checked"])
        await self.post("settings/admin",admin_sources="server")
        await engine.check(2)
        self.assertFalse(engine.public()["error"])

    async def test_regression_queued_control_after_logout(self):
        self.linked_owner()
        async with self.app.state.control:
            task = asyncio.create_task(self.client.post("telegram/start", json={}))
            for _ in range(50):
                await asyncio.sleep(0)
                if self.app.state.control._waiters:
                    break
            self.assertTrue(self.app.state.control._waiters)
            self.access.revoke_all()
        response = await task
        self.assertEqual(response.status_code, 401)
        self.assertFalse(self.app.state.bot.store.running())

    async def test_regression_provider_change_forgets_telegram_quote(self):
        self.linked_owner()
        await self.post("settings/ai", key="first")
        await self.group("@test_bot Вопрос")
        await self.post("settings/ai", key="second", provider="openai", model="small")
        await self.group("Продолжение", reply=1, quoted_at=int(time.time()) - 60)
        self.assertEqual(self.requests[-1]["messages"][-1]["content"], "Продолжение")
        await self.group("Свежая ветка", reply=99, quoted_at=int(time.time()) + 1)
        self.assertIn("«ответ»", self.requests[-1]["messages"][-1]["content"])

    async def test_regression_context_off_then_on_forgets_telegram_quote(self):
        self.linked_owner()
        await self.post("settings/ai", key="first", context=0)
        await self.group("@test_bot Без памяти")
        await self.post("settings/ai", context=2)
        await self.group("Новый вопрос", reply=1, quoted_at=int(time.time()) - 60)
        self.assertEqual(self.requests[-1]["messages"][-1]["content"], "Новый вопрос")

    async def test_regression_admin_concurrent_edits(self):
        before = dict(admin_enabled=False, admin_ai=False, admin_private=False, admin_sources="all")
        await self.post("settings/admin", **before, admin_prompt="Первая версия")
        await self.post("settings/admin", admin_sources="server")
        for version in ({}, {"previousAdmin":before}):
            response = await self.client.post("settings/admin", json={
                **before, "admin_prompt":"Вторая версия", "previousPrompts":{}, **version})
            self.assertEqual(response.status_code, 409)
        config = (await self.client.get("state")).json()["config"]
        self.assertEqual(config["admin_sources"], "server")
        self.assertEqual(config["admin_prompt"], "Первая версия")
        latest = {**before, "admin_sources":"server"}
        await self.post("settings/admin", **latest, previousAdmin=latest, previousPrompts={},
                        admin_prompt="Вторая версия")

    async def alert_setup(self, scope="all", **updates):
        self.linked_owner()
        await self.post("settings/admin", admin_enabled=True, admin_sources=scope)
        bot = self.app.state.bot
        bot.status = "on"
        old = (await self.client.get("state")).json()["config"]["alerts"]
        rules = old | {"enabled": True, "delay": 10} | updates
        await self.post("settings/alerts", alerts=rules, previousAlerts=old)
        return self.app.state.alerts

    async def test_alert_settings_and_test_message(self):
        self.assertEqual((await self.client.post("alerts/test")).status_code, 400)
        await self.alert_setup("server")
        cfg = self.app.state.bot.store.settings
        for patch_data in ({"cpu":101}, {"delay":0}, {"enabled":"yes"}, {"chat_id":456}):
            old = cfg.alerts.model_dump()
            response = await self.client.post("settings/alerts", json={"alerts":old | patch_data, "previousAlerts":old})
            self.assertEqual(response.status_code, 422)
        response = await self.client.post("settings/alerts", json={"alerts":old, "previousAlerts":old | {"cpu":30}})
        self.assertEqual(response.status_code, 409)
        await self.post("alerts/test")
        self.assertEqual(self.messages[-1]["chat_id"],123)
        self.assertTrue(self.messages[-1]["protect_content"])
        self.assertFalse(self.calls)
        await self.post("settings/admin", admin_enabled=False)
        self.assertEqual((await self.client.post("alerts/test")).status_code,400)
        await self.post("settings/telegram", token="")
        self.assertFalse(self.app.state.bot.store.settings.alerts.enabled)

    async def test_alert_server_duration_recovery_and_persistence(self):
        engine = await self.alert_setup("server", cpu=80, memory=90, disk=95)
        monitor = self.app.state.overview
        async def sample(now, cpu, ram=40, disk=50):
            monitor.samples.append([int(time.time()), cpu, ram])
            monitor.disk = [disk, 100]
            await engine.check(now)
        await sample(0, 95)
        await sample(4, 25)
        await sample(10, 85, 98, 98)
        await sample(18, 90, 96, 97)
        self.assertFalse(self.messages)
        await sample(20, 88, 90, 95)
        self.assertEqual(len(self.messages), 1)
        for name in ("CPU", "Память", "Диск"):
            self.assertIn(name, self.messages[0]["text"])
        self.assertEqual(self.messages[0]["chat_id"], 123)
        self.assertTrue(self.messages[0]["protect_content"])
        from backend.alerts import AlertEngine
        engine = AlertEngine(self.app.state.bot)
        for t in (21,27,33):
            await sample(t, 97, 94, 96)
        await sample(35, None, None, 97)
        self.assertEqual(len(self.messages), 1)
        await sample(36, 5, 20, 30)
        await sample(42, 5, 20, 30)
        await sample(46, 5, 20, 30)
        self.assertEqual(len(self.messages), 2)
        self.assertIn("Восстанов", self.messages[-1]["text"])
        self.assertFalse(self.calls)

    async def test_alert_docker_baseline_outage_and_replacement(self):
        engine = await self.alert_setup("docker")
        old = {"name":"already-off", "state":"exited", "status":"Exited (0)"}
        running = {"name":"web", "state":"running", "status":"Up (healthy)"}
        bad = {"name":"db", "state":"running", "status":"Up (unhealthy)"}
        restart = {"name":"cache", "state":"restarting", "status":"Restarting"}
        async def observe(start, fleet):
            with patch("backend.alerts.docker_snapshot", return_value=fleet):
                for t in (start, start+5, start+10):
                    await engine.check(t)
        await observe(0, {"containers":[old, running]})
        self.assertFalse(self.messages)
        await observe(12, {"containers":[old, bad, restart]})
        self.assertEqual(len(self.messages),1)
        for name in ("web","db","cache"):
            self.assertIn(name, self.messages[-1]["text"])
        self.assertNotIn("already-off",self.messages[-1]["text"])
        await observe(24, {"error":"stale"})
        self.assertEqual(len(self.messages),2)
        self.assertNotIn("Восстанов",self.messages[-1]["text"])
        await observe(36, {"containers":[running, running | {"name":"db"}, running | {"name":"cache"}]})
        self.assertIn("Восстанов", self.messages[-1]["text"])
        self.assertEqual(len(self.messages),3)
        self.assertNotIn("CPU", str(self.messages))

    async def test_alert_edit_retains_existing_incident(self):
        engine = await self.alert_setup("server", cpu=80, memory=None, disk=None)
        bot = self.app.state.bot
        bot.overview.samples.append([int(time.time()), 98, 50])
        for t in (0, 5, 10):
            await engine.check(t)
        self.assertEqual(len(self.messages),1)
        old = bot.store.settings.alerts.model_dump()
        await self.post("settings/alerts", previousAlerts=old, alerts=old | {"recovery":False, "disk":90})
        for t in (12, 17, 22):
            await engine.check(t)
        self.assertEqual(len(self.messages),1)
        self.assertEqual(len(engine.public()["active"]),1)
        await self.post("settings/admin", admin_sources="docker")
        self.assertFalse(engine.public()["active"])

    async def test_alert_ignores_old_stopped_container_until_it_runs(self):
        engine = await self.alert_setup("docker")
        row = {"name":"worker","state":"exited","status":"Exited (1)"}
        fleet = {"containers":[row]}
        with patch("backend.alerts.docker_snapshot", return_value=fleet):
            for t in (0, 5, 10):
                await engine.check(t)
            self.assertFalse(self.messages)
            row.update(state="running", status="Up")
            await engine.check(11)
            row.update(state="exited", status="Exited (0)")
            for t in (12, 17, 22):
                await engine.check(t)
            self.assertIn("worker",self.messages[-1]["text"])
            self.assertEqual(len(self.messages),1)
            old = self.app.state.bot.store.settings.alerts.model_dump()
            await self.post("settings/alerts", previousAlerts=old, alerts=old | {"stopped":False})
            self.assertFalse(engine.public()["active"])
            await self.post("settings/admin", admin_enabled=False)
            self.assertFalse(engine.public()["active"])

    async def test_alert_retry_and_owner_controls(self):
        engine = await self.alert_setup("server", memory=None, disk=None, recovery=False)
        bot = self.app.state.bot
        bot.overview.samples.append([int(time.time()), 99, 10])
        self.failure = "send"
        for t in (0, 5, 10):
            await engine.check(t)
        self.assertFalse(self.messages)
        self.assertTrue(engine.public()["error"])
        self.failure = None
        for t in range(12, 45, 2):
            await engine.check(t)
        self.assertEqual(len(self.messages),1)
        self.assertFalse(engine.public()["error"])
        bot.overview.samples.append([int(time.time()), 10, 10])
        for t in (46, 51, 56):
            await engine.check(t)
        self.assertEqual(len(self.messages),1)
        self.assertFalse(engine.public()["active"])
        bot.overview.samples.append([int(time.time()), 99, 10])
        bot.status = "off"
        await engine.check(60)
        bot.status = "on"
        await engine.check(70)
        await self.post("settings/admin", admin_sources="docker")
        with patch("backend.alerts.docker_snapshot", return_value={"error":"disabled"}):
            for t in (72, 80, 86):
                await engine.check(t)
        self.assertEqual(len(self.messages),1)

    def docker_fixture(self):
        folder = Path(self.temp.name)
        full = "b"*64
        row = dict(id=full[:12], name="demo", image="local", state="running",
                   status="Up", project="dev", service="demo", stats=None)
        stamp = int(time.time())
        (folder/"snapshot.json").write_text(json.dumps(dict(timestamp=stamp, version="29", containers=[row])))
        agent = dict(timestamp=stamp, nonce="c"*32, targets={full:"demo"})
        (folder/"control.json").write_text(json.dumps(agent))
        env = patch.dict("os.environ", SECRETARY_PREVIEW="1", SECRETARY_METRICS=str(folder/"snapshot.json"),
                         SECRETARY_COMMAND=str(folder/"request.json"))
        env.start()
        self.addCleanup(env.stop)
        return full, agent

    async def test_docker_control_panel(self):
        cid, agent = self.docker_fixture()
        action = dict(id=cid, action="restart")
        self.assertEqual((await self.client.post("docker/prepare",json=action)).status_code,400)
        await self.post("docker/access",id=cid, access="panel")
        for invalid in ("delete","exec","stop --help","start"):
            response = await self.client.post("docker/prepare",json=dict(id=cid,action=invalid))
            self.assertIn(response.status_code,(400,422))
        ticket = await self.post("docker/prepare",**action)
        path=Path(self.temp.name)/"request.json"
        self.assertFalse(path.exists())
        async def respond():
            while not path.exists():
                await asyncio.sleep(.01)
            request=json.loads(path.read_text())
            self.assertEqual(request["id"],cid)
            self.assertEqual(request["action"],"restart")
            agent.update(nonce="d"*32, result=dict(key=request["key"], status="ok"))
            (path.parent/"control.json").write_text(json.dumps(agent))
        async with asyncio.timeout(3):
            await asyncio.gather(respond(), self.post("docker/confirm",code=ticket["code"]))
        self.assertEqual((await self.client.post("docker/confirm",json={"code":ticket["code"]})).status_code,400)
        self.assertIn("demo", (await self.client.get("state?view=events")).text)

    async def test_docker_control_owner_and_expiry(self):
        cid, _ = self.docker_fixture()
        self.linked_owner()
        await self.post("settings/admin", admin_enabled=True, admin_ai=True, admin_private=True)
        await self.post("docker/access", id=cid, access="both")
        for cmd in ("/docker_stop demo", "/docker_confirm 123456", "/docker_manage"):
            await self.telegram(cmd,user=456)
            await self.group(self.addressed(cmd))
            self.check_denials(456,-1001)
            await self.app.state.bot.handle({"from":{"id":123}, "chat":{"id":123,"type":"private"},
                                             "text":cmd,"forward_origin":{"type":"user"}})
        self.assertFalse(self.messages)
        await self.telegram("/docker_stop demo")
        reply=self.messages[-1]
        self.assertTrue(reply["protect_content"])
        confirm=re.search(r"/docker_confirm (\w+)",reply["text"])[0]
        self.assertEqual(reply["reply_markup"]["keyboard"][0][0]["text"], confirm)
        await self.telegram("/docker_cancel")
        self.assertTrue(self.messages[-1]["reply_markup"]["remove_keyboard"])
        await self.telegram(confirm)
        self.assertFalse((Path(self.temp.name)/"request.json").exists())
        self.assertFalse(self.calls)
        ticket=await self.post("docker/prepare", id=cid, action="stop")
        with patch("backend.docker_actions.time") as clock:
            clock.monotonic.return_value=time.monotonic()+90
            self.assertEqual((await self.client.post("docker/confirm", json={"code":ticket["code"]})).status_code,400)
        await self.post("docker/access",id=cid,access="panel")
        await self.telegram("/docker_restart demo")
        self.assertNotIn("/docker_confirm",self.messages[-1]["text"])

    async def test_docker_control_revoked_or_replaced(self):
        cid, agent = self.docker_fixture()
        await self.post("docker/access",id=cid,access="both")
        ticket=await self.post("docker/prepare", id=cid, action="stop")
        await self.post("docker/access",id=cid,access="view")
        self.assertEqual((await self.client.post("docker/confirm",json={"code":ticket["code"]})).status_code,400)
        await self.post("docker/access",id=cid,access="panel")
        ticket=await self.post("docker/prepare", id=cid, action="stop")
        agent["targets"]={"a"*64:"demo"}
        (Path(self.temp.name)/"control.json").write_text(json.dumps(agent))
        self.assertEqual((await self.client.post("docker/confirm",json={"code":ticket["code"]})).status_code,400)
        self.assertFalse((Path(self.temp.name)/"request.json").exists())

    async def test_docker_control_cancel_and_session(self):
        cid, _ = self.docker_fixture()
        await self.post("docker/access",id=cid,access="panel")
        ticket=await self.post("docker/prepare", id=cid, action="stop")
        self.client.cookies.clear()
        await self.post("login",code=self.access.issue())
        response=await self.client.post("docker/confirm",json={"code":ticket["code"]})
        self.assertEqual(response.status_code,400)
        other=await self.post("docker/prepare", id=cid, action="stop")
        await self.post("docker/cancel",code=other["code"])
        response=await self.client.post("docker/confirm",json={"code":other["code"]})
        self.assertEqual(response.status_code,400)
        self.assertFalse((Path(self.temp.name)/"request.json").exists())

    def test_docker_control_worker_boundary(self):
        from scripts.docker_agent import targets, execute
        cid = "a"*64
        preview = "b"*64+"\tpanel\trunning\tsecretary-preview\tsecretary"
        worker = cid+"\tworker\trunning"
        live = "c"*64+"\tsecretary-bot-secretary-1\texited\tsecretary-bot\tsecretary"
        self.assertIsNone(targets(worker))
        roster = targets("\n".join((preview,worker,live)))
        self.assertEqual(roster, {cid:"worker"})
        job=dict(id=cid,name="worker",state="running",created=time.time(),action="stop")
        def no_cli(*args, **kwargs):
            self.fail("Unexpected CLI call")
        for change in ({"action":"rm"},{"action":"stop --help"},{"id":"b"*64},{"name":"panel"},{"id":"--all"}):
            self.assertEqual(execute(no_cli,roster,job | change),"denied")
        def inspect(*args):
            self.assertEqual(args[1],"inspect")
            return cid+"\t/worker\trunning\told\tdev\tweb\t"
        for suffix in ("true", None):
            def unsafe(*args, **kwargs):
                row = inspect(*args)
                return row + suffix if suffix else row.rstrip("\t")
            self.assertEqual(execute(unsafe,roster,job),"unverified")
        self.assertEqual(execute(inspect,roster,job | {"created":time.time()-20}),"expired")
        self.assertEqual(execute(inspect,roster,job | {"state":"exited"}),"changed")

    async def test_admin_only_owner_in_private(self):
        self.linked_owner()
        await self.telegram("/admin")
        self.assertIn("выключен", self.messages.pop()["text"])
        await self.post("settings/admin", admin_enabled=True, admin_ai=True, admin_private=True)
        bot = self.app.state.bot
        for text in ("/server", "/admin Помоги", "/docker", "/prompt_admin секрет"):
            await self.telegram(text, user=456)
            await self.group(self.addressed(text))
            self.check_denials(456,-1001)
            name, space, argument = text.partition(" ")
            await self.telegram(name+"@other_bot"+space+argument, user=456)
            await bot.business_message(self.incoming(text))
        for extra in ({"via_bot":{"id":1}}, {"forward_origin":{"type":"user"}},
                      {"is_from_offline": True}, {"sender_chat":{"id":123}}):
            for text in ("/admin", "Покажи мониторинг"):
                await bot.handle({"from":{"id":123}, "chat":{"type":"private","id":123},
                                  "text":text, **extra})
        self.assertFalse(self.messages)
        self.assertFalse(self.calls)
        await self.telegram("/server@test_bot")
        self.assertTrue(self.messages[-1]["protect_content"])
        self.assertIn("Диск данных", self.messages[-1]["text"])
        await self.post("settings/telegram", token="")
        self.assertFalse(bot.store.settings.admin_enabled)
        self.assertFalse(bot.store.settings.admin_ai)

    async def test_admin_report_preview_and_sources(self):
        self.linked_owner()
        stamp = int(time.time())
        fleet = {"timestamp":stamp, "containers":[
            {"name":"project-db","state":"running","status":"Up 30 seconds (unhealthy)",
             "image":"excluded-image","stats":{"cpu":121.5,"used":2097152}},
            {"name":"stopped","state":"exited","status":"Exited (1) 1 hour ago","stats":None}]}
        with patch("backend.administrator.docker_snapshot", return_value=fleet):
            preview = (await self.client.get("admin/report?source=docker")).json()["text"]
            self.assertIn("project-db", preview)
            self.assertIn("121.5%", preview)
            self.assertIn("не прошёл проверку", preview)
            self.assertIn("код 1", preview)
            self.assertNotIn("excluded-image", preview)
            self.assertFalse(self.messages)
            await self.post("settings/admin", admin_enabled=True, admin_sources="docker")
            await self.telegram("/admin")
            self.assertEqual(self.messages[-1]["text"], preview)
            await self.telegram("/server вопрос")
            self.assertIn("источник отключён",self.messages[-1]["text"])
            await self.post("settings/ai", key="secret-key")
            await self.telegram("/docker В чём проблема?")
            self.assertFalse(self.calls)
            await self.post("settings/admin", admin_ai=True)
            await self.telegram("/admin В чём проблема?")
            content = self.requests[-1]["messages"][1]["content"]
            self.assertIn(preview, content)
            self.assertNotIn("Диск данных", content)
        with patch("backend.administrator.docker_snapshot", return_value={"error":"stale"}):
            await self.telegram("/docker Что произошло?")
            self.assertIn("устарели",self.messages[-1]["text"])
            self.assertEqual(len(self.calls), 1)

    async def test_admin_isolated_model_and_limits(self):
        self.linked_owner()
        await self.post("settings/ai", key="secret-key", daily_requests=3)
        await self.post("settings/admin", admin_prompt="Анализируй нагрузку", admin_sources="server",
                        admin_enabled=True, admin_ai=True)
        await self.telegram("Личная переписка")
        with patch("backend.administrator.docker_snapshot", side_effect=AssertionError):
            await self.telegram("/admin Насколько загружен CPU?")
        messages = self.requests[-1]["messages"]
        self.assertEqual(len(messages), 2)
        self.assertIn("Анализируй нагрузку", messages[0]["content"])
        self.assertIn("Насколько загружен CPU?", messages[1]["content"])
        self.assertIn("Диск данных", messages[1]["content"])
        for secret in ("Личная переписка", self.token, "secret-key"):
            self.assertNotIn(secret, str(messages))
        self.assertEqual(self.messages[-1]["text"], "ответ")
        await self.telegram("Продолжим")
        self.assertIn("Личная переписка", str(self.requests[-1]))
        self.assertNotIn("Диск данных", str(self.requests[-1]))
        await self.telegram("/admin Объясни")
        self.assertEqual(len(self.calls), 3)
        self.assertIn("лимит", self.messages[-1]["text"])
        self.assertIn("Диск данных", self.messages[-1]["text"])
        self.assertEqual(self.app.state.bot.store.today()["requests"], 3)

    async def test_admin_private_mode_failure_and_bypass(self):
        self.linked_owner()
        await self.post("settings/admin", admin_enabled=True, admin_sources="server",
                        admin_ai=True, admin_private=True)
        await self.telegram("Как сервер?")
        self.assertIn(UNAVAILABLE, self.messages[-1]["text"])
        await self.post("settings/ai", key="x")
        self.failure = "timeout"
        await self.telegram("Как сервер?")
        self.assertIn("Диск данных", self.messages[-1]["text"])
        self.assertIn("Нет ответа", self.messages[-1]["text"])
        self.failure = None
        await self.telegram("Памяти хватает?")
        self.assertIn("Диск данных", str(self.requests[-1]))
        self.assertFalse(self.app.state.bot.store.context("private:123",0))
        await self.telegram("/ask Обычная беседа")
        await self.telegram("Как сервер?",user=456)
        await self.group("@test_bot Как сервер?")
        await self.app.state.bot.business_message(self.incoming())
        for req in self.requests[-4:]:
            self.assertNotIn("Диск данных", str(req))

    async def test_admin_prompt_and_validation(self):
        self.linked_owner()
        for patch_data in ({"owner":"123"}, {"admin_sources":"logs"}, {"admin_private":True},
                           {"admin_prompt":""}, {"admin_enabled":"false"}):
            self.assertEqual((await self.client.post("settings/admin",json=patch_data)).status_code,400)
        await self.telegram("/prompt_admin Говори кратко")
        await self.telegram("/keep Сводка")
        await self.telegram("/save")
        cfg = (await self.client.get("state")).json()["config"]
        self.assertEqual(cfg["admin_prompt"], "Говори кратко")
        self.assertEqual((await self.client.get("presets")).json()[0]["field"],"admin_prompt")
        response = await self.client.post("settings/admin", json={
            "admin_prompt":"Старый текст","previousPrompts":{"admin_prompt":"Устаревший"}})
        self.assertEqual(response.status_code,400)

    async def test_admin_poll_delivery(self):
        self.linked_owner()
        await self.post("settings/admin", admin_enabled=True, admin_ai=True, admin_sources="server")
        await self.post("settings/ai", key="secret-key")
        self.updates = [{"update_id":1, "message":{"date":int(time.time())+1, "from":{"id":123},
                        "chat":{"type":"private","id":123},"text":"/admin Как сервер?"}}]
        await self.post("telegram/start")
        await asyncio.wait_for(self.sent.wait(), 2)
        self.assertIn("Диск данных", str(self.requests[-1]))
        self.assertEqual(self.messages[-1]["chat_id"], 123)
        self.assertEqual(self.messages[-1]["text"], "ответ")
        await self.post("telegram/stop")

    @staticmethod
    def addressed(text):
        command, space, argument = text.partition(" ")
        return command + "@test_bot" + space + argument

    def check_denials(self, *chats):
        self.assertEqual([(m["chat_id"], m["text"]) for m in self.messages],
                         [(chat, "Эта команда недоступна.") for chat in chats])
        self.messages.clear()

    async def test_unavailable_command_replies(self):
        self.linked_owner()
        await self.post("settings/ai", key="test")
        bot = self.app.state.bot
        before = bot.store.settings.model_dump()
        for cmd in ("/login", "/logout", "/admin вопрос", "/server", "/docker", "/docker_manage",
                    "/docker_start demo", "/docker_stop demo", "/docker_restart demo",
                    "/docker_confirm abcd123456", "/docker_cancel", "/prompt секрет",
                    "/prompt_admin", "/prompt_me", "/prompt_secretary", "/append текст",
                    "/save", "/cancel", "/presets", "/preset_s1", "/preset s1", "/keep имя"):
            with self.subTest(cmd=cmd):
                await self.telegram(cmd, user=456)
                await self.group(self.addressed(cmd), uid=456)
                self.assertEqual(len(self.messages), 2)
                self.assertEqual(self.messages[1]["reply_parameters"]["message_id"],777)
                self.assertEqual(self.messages[1]["message_thread_id"],42)
                self.check_denials(456,-1001)
        await self.group("/LOGIN@TEST_BOT",uid=456)
        await self.group("/clear@test_bot",uid=456)
        self.check_denials(-1001,-1001)
        await self.group("/login@other_bot",uid=456)
        await self.telegram("/other",user=456)
        await bot.business_message(self.incoming("/login"))
        self.assertFalse(self.messages or self.calls or bot.docker.pending or bot.prompt_draft)
        self.assertEqual(before,bot.store.settings.model_dump())
        self.assertFalse(bot.store.context("private:456",0))
        self.assertFalse(self.access.db.execute("SELECT 1 FROM login_code").fetchone())
        self.assertEqual((await self.client.get("state")).status_code,200)

    async def test_telegram_signin(self):
        self.linked_owner()
        self.client.cookies.clear()
        await self.telegram("/login", user=456)
        await self.group("/login@test_bot")
        self.check_denials(456,-1001)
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
        self.assertEqual(self.messages[-1],{"chat_id":456,"text":"Эта команда недоступна."})
        self.assertEqual((await self.client.get("state")).status_code,200)
        await self.telegram("/logout")
        self.assertEqual((await self.client.get("state")).status_code,401)
        self.assertEqual(self.requests,[])

    async def test_security_owner_commands_require_direct_messages(self):
        self.linked_owner()
        await self.post("settings/admin", admin_enabled=True)
        bot = self.app.state.bot
        owner = {"from":{"id":123, "username":"Owner"}, "chat":{"type":"private","id":123}}
        code = self.access.issue()
        for extra in ({"is_from_offline":True}, {"via_bot":{"id":1}}, {"sender_business_bot":{"id":1}},
                      {"edit_date":1}, {"forward_origin":{"type":"user"}}, {"forward_from":{"id":5}},
                      {"guest_query_id":"guest"}, {"sender_chat":{"id":123}}, {"from":{"id":123,"is_bot":True}},
                      {"chat":{"type":"private","id":456}}, {"chat":{"type":"supergroup","id":-7}},
                      {"from":{"id":456,"username":"Owner"}, "chat":{"type":"private","id":456}}):
            for command in ("/login","/logout","/admin","/docker_manage","/prompt новый","/save","/presets"):
                await bot.handle(owner | extra | {"text":self.addressed(command)})
                if extra.get("chat",{}).get("id")==-7:
                    self.check_denials(-7)
                elif extra.get("from",{}).get("id")==456:
                    self.check_denials(456)
                else:
                    self.assertFalse(self.messages,(extra,command))
        self.assertFalse(bot.prompt_draft)
        self.assertEqual(bot.store.settings.owner_username,"")
        self.assertEqual((await self.client.get("state")).status_code,200)
        await self.post("login",code=code)

    async def test_security_login_delivery_and_stop(self):
        from backend.providers import Problem
        self.linked_owner()
        self.failure = "send"
        with self.assertRaises(Problem):
            await self.telegram("/login")
        self.assertFalse(self.access.db.execute("SELECT 1 FROM login_code").fetchone())
        self.failure = None
        await self.telegram("/login")
        code = re.search(r"[0-9]{8}", self.messages[-1]["text"])[0]
        await self.post("telegram/stop")
        self.assertEqual((await self.client.post("login",json={"code":code})).status_code,401)

    async def test_security_no_login_code_in_model_or_context(self):
        self.linked_owner()
        await self.post("settings/ai",key="test")
        await self.telegram("/login")
        code = re.search(r"[0-9]{8}", self.messages[-1]["text"])[0]
        await self.telegram(code)
        await self.telegram("/ask Мой код " + code)
        await self.post("settings/admin", admin_enabled=True, admin_ai=True, admin_private=True)
        await self.telegram("/admin " + code)
        self.assertFalse(self.requests)
        self.assertEqual(self.app.state.bot.store.context("private:123",0),[])
        self.assertNotIn(code,(await self.client.get("state?view=events")).text)
        await self.post("login",code=code)

    async def test_security_pairing_bound_to_session(self):
        await self.post("settings/telegram", token=self.token, owner_username="Alice")
        bot = self.app.state.bot
        link = bot.pairing.code
        async with httpx.AsyncClient(base_url=self.client.base_url, headers={"X-Secretary":"panel"},
                                     transport=httpx.ASGITransport(app=self.app)) as second:
            self.assertEqual((await second.post("login",json={"code":self.access.issue()})).status_code,200)
            self.assertNotIn(link,(await second.get("state")).text)
        await self.post("logout")
        await self.telegram("/start " + link, username="Alice")
        self.assertFalse(bot.store.settings.owner)
        self.assertFalse(bot.pairing)

    async def test_security_pairing_requires_direct_start(self):
        await self.post("settings/telegram",token=self.token,owner_username="Alice")
        bot = self.app.state.bot
        cmd = "/start " + bot.pairing.code
        for extra in ({"via_bot":{"id":1}}, {"is_from_offline":True}, {"edit_date":1}, {"guest_query_id":"x"}):
            await bot.handle({"from":{"id":123,"username":"Alice"},"chat":{"type":"private","id":123},
                              "text":cmd,**extra})
            self.assertFalse(bot.store.settings.owner)
        await self.post("password",password=secrets.token_hex(16))
        await self.telegram(cmd,username="Alice")
        self.assertFalse(bot.store.settings.owner)
        self.assertFalse(bot.pairing)

    async def test_security_relink_requires_fresh_code(self):
        self.linked_owner()
        await self.post("logout")
        await self.post("password-login",username="admin",password="password")
        for body in ({"owner_username":"Bob"}, {"token":""}):
            r = await self.client.post("settings/telegram",json=body)
            self.assertEqual(r.status_code,403)
        await self.telegram("/login")
        code = re.search(r"[0-9]{8}", self.messages[-1]["text"])[0]
        old = self.client.cookies.get("secretary_local")
        await self.post("login",code=code)
        self.assertFalse(self.access.valid(old,"http://127.0.0.1:8765"))
        await self.post("settings/telegram",token="")
        self.assertNotIn("detached_owner", (await self.client.get("state")).text)
        await self.post("settings/telegram",owner_username="Bob",token=self.token)
        await self.telegram("/start " + self.app.state.bot.pairing.code,user=456,username="Bob")
        self.assertFalse(self.access.has_password())
        self.assertEqual((await self.client.get("state")).status_code,401)
        await self.telegram("/login",user=123,username="Bob")
        self.assertEqual(self.messages.pop(),{"chat_id":123,"text":"Эта команда недоступна."})
        self.assertEqual(len(self.messages),2)

    async def test_security_pairing_expiry_and_same_owner(self):
        self.linked_owner()
        bot = self.app.state.bot
        with patch("backend.auth.time.time", return_value=time.time()+310):
            result = await self.client.post("settings/telegram",json={"owner_username":"Alice"})
            self.assertEqual(result.status_code,403)
        await self.post("settings/telegram", token="")
        await self.post("settings/telegram", token=self.token, owner_username="Alice")
        code = self.access.issue()
        await self.telegram("/start " + bot.pairing.code,username="Alice")
        self.assertTrue(self.access.has_password())
        self.assertEqual((await self.client.get("state")).status_code,200)
        self.assertEqual((await self.client.post("login",json={"code":code})).status_code,401)
        await self.post("telegram/stop")
        await self.post("settings/telegram", owner_username="Bob")
        target = bot.pairing.code
        self.access.revoke_all()
        await self.telegram("/start " + target,user=456,username="Bob")
        self.assertEqual(bot.store.settings.owner,"123")

    async def test_security_owner_login_from_poll_only(self):
        self.linked_owner()
        messages = [
            {"from":{"id":456,"username":"alice"},"chat":{"type":"private","id":456}},
            {"from":{"id":123},"chat":{"type":"supergroup","id":-1}},
            {"from":{"id":123},"chat":{"type":"private","id":123},"forward_origin":{"type":"user"}},
            {"from":{"id":123,"username":"renamed"},"chat":{"type":"private","id":123}},
        ]
        self.updates = [{"update_id":1,"business_message":self.incoming("/login", date=int(time.time())+2)}]
        self.updates.extend({"update_id":i, "message":{**m,"date":int(time.time())+2,"text":"/login@test_bot"}}
                            for i,m in enumerate(messages,2))
        await self.post("telegram/start")
        async with asyncio.timeout(2):
            while len(self.messages) < 3:
                self.sent.clear()
                await self.sent.wait()
        owner_reply = self.messages.pop()
        self.check_denials(456,-1)
        self.assertEqual(owner_reply["chat_id"],123)
        self.assertTrue(owner_reply["protect_content"])
        code = re.search(r"[0-9]{8}",owner_reply["text"])[0]
        await self.post("login",code=code)
        self.assertFalse(self.calls)
        await self.post("telegram/stop")

    async def test_security_logout_cancels_inflight_password_login(self):
        self.linked_owner()
        original = self.access._verify
        async def verify(*args):
            verified = await original(*args)
            await self.telegram("/logout")
            return verified
        with patch.object(self.access,"_verify",verify):
            result = await self.client.post("password-login",json={"username":"admin","password":"password"})
        self.assertEqual(result.status_code,401)
        self.assertEqual((await self.client.get("state")).status_code,401)

    async def test_code_attempts_and_expiry(self):
        code = self.access.issue()
        invalid = "11111111" if code != "11111111" else "22222222"
        for _ in range(5):
            self.assertEqual((await self.client.post("login",json={"code":invalid})).status_code,401)
        self.assertEqual((await self.client.post("login",json={"code":code})).status_code,401)
        code = self.access.issue()
        with patch("backend.auth.time.time",return_value=time.time()+305):
            self.assertEqual((await self.client.post("login",json={"code":code})).status_code,401)
        with patch("backend.auth.time.time",return_value=time.time()+43201):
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

    async def test_operations_server_enrollment(self):
        folder = Path(self.temp.name)/"new-install"
        with patch.dict("os.environ",SECRETARY_SERVER="1"):
            app = create_app(folder,httpx.MockTransport(self.provider))
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(base_url=self.client.base_url,headers={"X-Secretary":"panel"},
                                         transport=httpx.ASGITransport(app=app)) as client:
                access = app.state.bot.store.access
                self.assertFalse(access.has_password())
                self.assertEqual((await client.post("password-login",json=dict(username="admin",password="password"))).status_code,401)
                self.assertEqual((await client.post("login",json=dict(code=access.issue()))).status_code,200)
                self.assertEqual((await client.post("password",json=dict(password="password"))).status_code,400)
                self.assertEqual((await client.post("password",json=dict(password="unique-pass"))).status_code,200)
                body=dict(token=self.token,owner_username="Alice")
                self.assertEqual((await client.post("settings/telegram",json=body)).status_code,403)
                await client.post("login",json=dict(code=access.issue()))
                self.assertEqual((await client.post("settings/telegram",json=body)).status_code,200)
        with patch.dict("os.environ",SECRETARY_SERVER="1"):
            app = create_app(folder,httpx.MockTransport(self.provider))
        async with app.router.lifespan_context(app):
            self.assertTrue(await app.state.bot.store.access.sign_in("admin","unique-pass","http://localhost:8765"))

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
            self.assertIsNone(await access.sign_in("admin","password","http://localhost:8765"))
            result = await client.post("password-login",json=credentials)
            self.assertEqual(result.status_code,401)
            self.assertEqual((await client.get("state")).status_code,401)
            result = await client.post("login",json={"code":app.state.bot.store.access.issue()})
            self.assertIn("__Host-secretary",result.headers["set-cookie"])
            self.assertIn("Secure",result.headers["set-cookie"])
            self.assertEqual((await client.get("state")).status_code,200)
            self.assertEqual((await client.get("state",headers={"Origin":"https://other.example"})).status_code,403)

    async def provider(self, request):
        method = request.url.path.split("/")[-1]
        if method in ("getFile", "sample.oga", "asr"):
            self.audio_calls.append(request)
            if method == "getFile":
                return httpx.Response(200, json={"result":{"file_path":self.voice_path}})
            if method == "sample.oga":
                return httpx.Response(200, content=self.audio)
            return httpx.Response(self.asr_status, json={"text":self.transcript, "duration_ms":self.duration_ms})
        if method == "balance":
            self.balances.append(request)
            return httpx.Response(200, json=self.balance)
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
            text = "" if self.failure == "no_text" else getattr(self, "model_answer", "ответ")
            return httpx.Response(200, json={"choices": [{"message": {"content": text, **getattr(self, "model_extra", {})}}],
                                             "usage": getattr(self, "usage", {"cost": .05, "total_tokens": 24})})
        if method == "getMe":
            result = getattr(self,"bot_identity",{"id":12345,"username": "test_bot", "is_bot": True, "can_connect_to_business": True})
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
            if self.failure == "html" and json.loads(request.content).get("parse_mode") == "HTML":
                return httpx.Response(400)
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

    async def test_search_scope_sources_and_no_history(self):
        self.linked_owner()
        await self.post("settings/ai", provider="deepseek", key="test", model="deepseek-flash")
        await self.telegram("Личная информация")
        self.assertNotIn("tools", self.requests[0])
        await self.telegram("/search погода", user=456)
        await self.group("/search@test_bot погода")
        self.assertEqual(len(self.requests), 1)
        self.model_extra = {"annotations": [
            {"type": "url_citation", "url_citation": {"url": url}}
            for url in ("https://example.org/a", "https://example.org/a", "javascript:bad", "https://u:p@test")]}
        await self.telegram("/search погода")
        request = self.requests[-1]
        self.assertEqual(request["tools"], [{"type": "deepseek_web_search"}])
        self.assertEqual(request["messages"][1:], [{"role": "user", "content": "погода"}])
        self.assertEqual(self.messages[-1]["text"].count("https://example.org/a"), 1)
        self.assertNotIn("bad", self.messages[-1]["text"])
        self.assertNotIn("u:p", self.messages[-1]["text"])
        self.assertEqual(len(self.app.state.bot.store.context("private:123", 0)), 1)
        await self.post("settings/ai", search_mode="groups")
        await self.group("/search погода", uid=456)
        self.assertEqual(len(self.requests), 2)
        self.model_extra = {"server_tool_calls": [{"calls": [{"type": "deepseek_web_search",
                            "status": "completed", "sources": [{"url": "https://example.com/b"}]}]}]}
        await self.group("/search@test_bot прогноз", uid=456)
        self.assertIn("https://example.com/b", self.messages[-1]["text"])
        self.assertEqual(self.messages[-1]["message_thread_id"], 42)
        self.model_extra = {}
        await self.telegram("/search погода")
        self.assertIn("источник", self.messages[-1]["text"])
        await self.post("settings/ai", search_mode="off")
        await self.telegram("/search погода")
        self.assertEqual(len(self.requests), 4)

    async def test_search_respects_budget_and_ignores_indirect_messages(self):
        self.linked_owner()
        bot = self.app.state.bot
        await self.post("settings/ai", provider="deepseek", key="test", model="another",
                        search_mode="all", daily_requests=1)
        await self.post("settings/admin", admin_enabled=True, admin_ai=True, admin_private=True)
        await bot.business_message(self.incoming("/search вопрос"))
        await bot.handle({"from":{"id":456}, "chat":{"type":"private","id":456},
                          "text":"/search вопрос", "forward_origin":{"type":"user"}})
        await self.telegram("/login")
        code = re.search(r"[0-9]{8}", self.messages[-1]["text"])[0]
        await self.telegram("/search " + code)
        self.assertFalse(self.requests)
        await self.telegram("/search вопрос")
        self.assertEqual(self.requests[0]["model"], "deepseek-flash")
        self.assertEqual(self.requests[0]["messages"][-1]["content"], "вопрос")
        self.assertEqual(bot.store.today()["requests"], 1)
        await self.telegram("/search вопрос", user=456)
        self.assertEqual(len(self.requests), 1)
        self.assertIn("лимит", self.messages[-1]["text"])

    async def test_secretary_contact_prompt_only_in_owners_inbox(self):
        self.linked_owner()
        await self.post("settings/ai", key="test")
        bot = self.app.state.bot
        await self.telegram("привет", user=456)
        self.assertEqual((await self.client.get("contacts")).json(), [])
        self.assertNotEqual((await self.client.post("contacts", json={
            "uid":"456", "prompt":"личный стиль", "previous":""})).status_code, 200)
        await bot.business_message(self.incoming(**{"from":{"id":456,"username":"friend"}}))
        self.assertIn("@friend", (await self.client.get("contacts")).text)
        await self.post("contacts", uid="456", prompt="личный стиль", previous="")
        stale = await self.client.post("contacts", json={"uid":"456", "prompt":"старое", "previous":""})
        self.assertEqual(stale.status_code, 409)
        self.assertFalse(bot.store.context("business:123:456", 0))
        self.assertTrue(bot.store.context("private:456", 0))
        await bot.business_message(self.incoming())
        self.assertEqual(self.requests[-1]["messages"][0]["content"], "личный стиль")
        await self.telegram("тот же человек", user=456)
        await self.group("@test_bot привет", uid=456)
        await bot.business_message(self.incoming(uid=567))
        self.assertNotIn("личный стиль", str(self.requests[-3:]))
        self.assertNotIn("личный стиль", (await self.client.get("state")).text)
        await self.post("contacts", uid="456", prompt="", previous="личный стиль")
        await bot.business_message(self.incoming())
        self.assertEqual(self.requests[-1]["messages"][0]["content"], bot.store.settings.secretary_prompt)
        bot.store.save(bot.store.settings.model_copy(update={"owner": "888"}))
        self.assertFalse(bot.store.contacts())

    async def test_memory_migration_and_retention_restart(self):
        with TemporaryDirectory() as folder:
            store = Store(Path(folder))
            with store.db:
                store.db.execute("ALTER TABLE context_cache DROP COLUMN updated")
                payload = store.cipher.encrypt(json.dumps([["first", "a"], ["second", "b"]]).encode())
                store.db.execute("INSERT INTO context_cache VALUES(?,?,?)", ("private:123", 0, payload))
            store.db.close()
            store = Store(Path(folder))
            self.assertEqual(len(store.context("private:123", 0)), 2)
            store.save(store.settings.model_copy(update={"context":1,"private_hours":1}))
            store.save(store.settings.model_copy(update={"context":10}))
            self.assertEqual(store.context("private:123", 0), [["second","b"]])
            with store.db:
                store.db.execute("UPDATE context_cache SET updated=1")
            store.db.close()
            store = Store(Path(folder))
            self.assertFalse(store.db.execute("SELECT * FROM context_cache").fetchall())
            store.db.close()

    async def test_memory_contact_selection_and_clear(self):
        self.linked_owner()
        await self.post("settings/ai", key="test")
        bot = self.app.state.bot
        await bot.business_message(self.incoming("секретный текст"))
        await self.telegram("личное", user=456)
        data = (await self.client.get("context")).json()
        self.assertEqual({entry["target"] for entry in data}, {"business:456", "private:456"})
        self.assertNotIn("секретный текст", str(data))
        for invalid in ({"target":"business:*"}, {"scope":"group"}, {"target":""}):
            self.assertEqual((await self.client.post("context/clear", json=invalid)).status_code,422)
        self.assertTrue(bot.store.context("business:123:456", 0))
        await self.post("context/clear", target="business:456")
        self.assertFalse(bot.store.context("business:123:456", 0))
        self.assertTrue(bot.store.context("private:456", 0))

    async def test_publish_old_ai_panel_cannot_reenable_memory(self):
        self.linked_owner()
        await self.post("settings/ai", key="test")
        await self.post("context/settings", context=0)
        res = await self.client.post("settings/ai", json={
            "context":10, "model":"test", "temperature":0.7, "max_tokens":1024})
        self.assertEqual(res.status_code, 409)
        self.assertEqual(self.app.state.bot.store.settings.context, 0)

    async def test_publish_memory_conflict_keeps_newer_history(self):
        self.linked_owner()
        await self.post("context/settings", context=1)
        old = dict(context=1, context_chars=16000, private_hours=0, group_hours=0, business_hours=0)
        await self.post("context/settings", context=5)
        store = self.app.state.bot.store
        pairs = [["first", "one"], ["next", "two"]]
        store.remember("private:123", 0, pairs)
        legacy = await self.client.post("context/settings", json={**old, "group_hours":3})
        self.assertEqual(legacy.status_code, 409)
        stale = await self.client.post("context/settings", json={**old, "group_hours":3, "previous":old})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(store.context("private:123", 0), pairs)
        await self.post("context/settings", group_hours=3, previous={**old, "context":5})
        self.assertEqual(store.settings.group_hours, 3)

    async def test_publish_renamed_bot_preserves_concurrent_memory_changes(self):
        self.linked_owner()
        bot = self.app.state.bot
        async def renamed(token):
            await self.post("context/settings", context=0)
            return "renamed_bot"
        with patch.object(bot, "identify", renamed):
            await bot.start()
        await bot.stop()
        self.assertEqual(bot.store.settings.username, "renamed_bot")
        self.assertEqual(bot.store.settings.context, 0)

    async def test_publish_catalog_revoked_during_collection(self):
        async def collect(client, cfg):
            self.access.revoke_all()
            return ["private model"]
        with patch("backend.server.models", collect):
            result = await self.client.post("models", json={"key":"test"})
        self.assertEqual(result.status_code, 401)
        self.assertNotIn("private model", result.text)

    async def test_publish_report_revoked_during_collection(self):
        async def collect(overview, source):
            self.access.revoke_all()
            return "private report", True
        with patch("backend.server.report", collect):
            result = await self.client.get("admin/report?source=all")
        self.assertEqual(result.status_code, 401)
        self.assertNotIn("private report", result.text)

    async def test_memory_expiry_size_and_scoped_clear(self):
        self.linked_owner()
        store = self.app.state.bot.store
        self.assertEqual(store.settings.group_hours, 0)
        for channel in ("private:123", "private:456", "business:123:456", "group:-42:0"):
            store.remember(channel, 1 if channel.startswith("group") else 0, [["x"*600, "a"], ["b", "c"]])
        old = int(time.time()) - 7200
        store.db.execute("UPDATE context_cache SET updated=?", (old,))
        await self.post("context/settings", context_chars=500, group_hours=1, private_hours=3)
        self.assertFalse(store.context("group:-42:0", 1))
        self.assertFalse(store.allow_quote("group:-42:0", old))
        await self.post("context/settings", context_chars=2000, group_hours=0)
        self.assertFalse(store.allow_quote("group:-42:0", old))
        self.assertEqual(store.context("private:456", 0), [["b", "c"]])
        await self.post("context/clear", target="private:456")
        self.assertFalse(store.context("private:456", 0))
        self.assertTrue(store.context("private:123", 0))
        await self.post("context/clear", target="business")
        self.assertFalse(store.context("business:123:456", 0))
        self.assertTrue(store.context("private:123", 0))
        store.db.execute("UPDATE context_cache SET updated=?", (old - 4000,))
        self.assertFalse(store.context("private:123", 0))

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

    async def group(self, text, uid=123, reply=None, chat=-1001, topic=42, bot_id=12345, quoted_at=0):
        msg = {"message_id": 777, "text": text, "from":{"id":uid},
               "chat":{"type":"supergroup","id":chat}, "message_thread_id":topic,"is_topic_message":True}
        if reply is not None:
            msg["reply_to_message"]={"message_id":reply, "date":quoted_at,
                                     "from":{"id":bot_id,"is_bot":True},"text":"ответ"}
        await self.app.state.bot.handle(msg)

    async def test_telegram_formatting_and_raw_memory(self):
        self.linked_owner()
        await self.post("settings/ai",key="test")
        self.model_answer = "## Сводка\n\n* **Важно** и *курсив*\n* 2 * 3 = 6, `a*b` & <b>текст</b>"
        await self.telegram("вопрос")
        await self.group("@test_bot вопрос")
        await self.app.state.bot.business_message(self.incoming())
        await self.post("settings/admin", admin_enabled=True, admin_ai=True)
        await self.telegram("/admin Как дела?")
        self.assertEqual(len(self.messages),4)
        for message in self.messages:
            self.assertEqual(message["parse_mode"],"HTML")
            self.assertIn("<b>Сводка</b>",message["text"])
            self.assertIn("• <b>Важно</b> и <i>курсив</i>",message["text"])
            self.assertIn("2 * 3 = 6, <code>a*b</code> &amp; &lt;b&gt;",message["text"])
        self.assertTrue(self.messages[-1]["protect_content"])
        self.assertEqual(self.messages[1]["reply_parameters"]["message_id"],777)
        self.assertEqual(self.app.state.bot.store.context("private:123",0)[0][1],self.model_answer)
        await self.telegram("/prompt **дословно**")
        self.assertIn("**дословно**",self.messages[-1]["text"])
        self.assertNotIn("parse_mode",self.messages[-1])

    async def test_telegram_formatting_fallback_and_long_code(self):
        self.linked_owner()
        await self.post("settings/ai",key="test")
        self.failure = "html"
        self.model_answer = "**Привет** & 1 < 2"
        await self.telegram("привет")
        self.assertEqual(self.messages[-1]["text"],"Привет & 1 < 2")
        self.assertNotIn("parse_mode",self.messages[-1])
        self.failure = None
        code = "x = a ** 2 < 5  # 👋\n" * 390
        self.model_answer = "```python\n" + code + "```"
        await self.group("@test_bot код")
        from html import unescape
        parts = []
        for msg in self.messages[1:]:
            self.assertEqual(msg["parse_mode"],"HTML")
            self.assertTrue(msg["text"].startswith("<pre>") and msg["text"].endswith("</pre>"))
            part = unescape(msg["text"][5:-6])
            self.assertLessEqual(len(part.encode("utf-16-le"))//2,4096)
            parts.append(part)
        self.assertGreater(len(parts),1)
        self.assertEqual("".join(parts).rstrip(),code.rstrip())

    @staticmethod
    def opus_clip(milliseconds):
        # Single logical stream with 20 ms Opus silence packets and 312 samples of pre-skip.
        from struct import pack
        def page(number, flags, position, packets):
            return (pack("<4sBBQIIIB", b"OggS", 0, flags, position, 1, number, 0, len(packets))
                    + bytes(map(len, packets)) + b"".join(packets))
        head = b"OpusHead" + pack("<BBHIhB", 1, 1, 312, 48000, 0, 0)
        data = page(0, 2, 0, [head]) + page(1, 0, 0, [b"OpusTags" + bytes(8)])
        end = milliseconds * 48 + 312
        frames = (end + 959) // 960
        for first in range(0, frames, 50):
            count = min(frames-first, 50)
            final = first + count == frames
            data += page(2 + first//50, 4 if final else 0, end if final else (first+count)*960,
                         [b"\xf8\xff\xfe"] * count)
        return data

    async def test_publish_secretary_permission_changed_before_upload(self):
        msg = await self.setup_voice("secretary")
        bot = self.app.state.bot
        bot.update_connection(self.connection)
        original = bot.tg
        async def get_file(token, method, **data):
            result = await original(token, method, **data)
            if method == "getFile":
                bot.update_connection(self.connection | {"rights": {"can_reply": False}})
            return result
        with patch.object(bot, "tg", get_file):
            await bot.business_message(self.incoming("", voice=msg["voice"]))
        self.assertEqual(bot.store.voice_today(), 0)
        self.assertFalse(self.messages or self.requests)

    async def test_publish_secretary_permission_changed_between_chunks(self):
        self.linked_owner()
        await self.post("settings/ai", key="test")
        bot = self.app.state.bot
        self.model_answer = "длинный ответ " * 500
        original = bot.tg
        async def send(token, method, **data):
            result = await original(token, method, **data)
            if method == "sendMessage":
                bot.update_connection(self.connection | {"is_enabled": False})
            return result
        with patch.object(bot, "tg", send):
            await bot.business_message(self.incoming())
        self.assertEqual(len(self.messages), 1)
        self.assertFalse(bot.store.context("business:123:456", 0))

    async def test_publish_voice_check_duration_before_charging(self):
        msg = await self.setup_voice("all", voice_minutes=1)
        bot = self.app.state.bot
        bot.store.reserve_voice(58)
        self.audio = self.opus_clip(2300)
        await bot.handle(msg)
        self.assertEqual(bot.store.voice_today(), 58)
        self.assertEqual(len(self.audio_calls), 2)
        self.assertFalse(self.requests)
        self.audio = self.opus_clip(2000)
        self.duration_ms = 2000
        await bot.handle(msg)
        self.assertEqual(bot.store.voice_today(), 60)
        self.assertEqual(len(self.requests), 1)

    async def test_publish_incomplete_and_chained_voice_stay_local(self):
        msg = await self.setup_voice()
        for clip in (self.opus_clip(2000)[:-1], self.opus_clip(2000)*2, self.opus_clip(120001)):
            self.audio = clip
            await self.app.state.bot.handle(msg)
        self.assertEqual(self.app.state.bot.store.voice_today(), 0)
        self.assertFalse(self.requests)

    async def setup_voice(self, mode="owner", **settings):
        self.linked_owner()
        self.audio_calls = []
        self.voice_path = "voice/sample.oga"
        self.audio = self.opus_clip(2000)
        self.transcript = "Как приготовить чай?"
        self.duration_ms = 2300
        self.asr_status = 200
        await self.post("settings/ai", provider="deepseek", key="deepseek-key", voice_mode=mode, **settings)
        return {"chat":{"type":"private","id":123}, "from":{"id":123}, "message_id":17,
                "voice":{"file_id":"sample", "duration":2, "file_size":len(self.audio)}}

    async def test_voice_off_is_free_and_preserves_group_rules(self):
        from backend.media import DISABLED
        bot = self.app.state.bot
        self.assertEqual(bot.store.settings.voice_mode, "off")
        msg = await self.setup_voice("off")
        await bot.handle(msg)
        self.assertEqual(self.messages[-1]["text"], DISABLED)
        group = msg | {"chat":{"type":"supergroup", "id":-123}}
        await bot.handle(group)
        self.assertEqual(len(self.messages), 1)
        await bot.handle(group | {"reply_to_message":{"from":{"id":12345,"is_bot":True},"message_id":2}})
        self.assertEqual(self.messages[-1]["text"], DISABLED)
        self.assertEqual(self.messages[-1]["reply_parameters"]["message_id"],17)
        await bot.business_message(self.incoming("",voice=msg["voice"]))
        self.assertEqual(self.messages[-1]["text"], DISABLED)
        self.assertEqual(self.messages[-1]["business_connection_id"], "owner-link")
        self.assertFalse(self.audio_calls or self.requests)
        self.assertFalse(bot.store.context("private:123",0))
        await self.telegram("Обычный вопрос")
        self.assertEqual(len(self.requests),1)

    async def test_voice_deepseek_same_key_and_command_isolation(self):
        msg = await self.setup_voice()
        bot = self.app.state.bot
        await self.post("settings/admin", admin_enabled=True, admin_ai=True, admin_private=True)
        self.transcript = "/login"
        await bot.handle(msg)
        get, download, asr = self.audio_calls
        self.assertEqual(json.loads(get.content), {"file_id":"sample"})
        self.assertEqual(str(download.url), f"https://api.telegram.org/file/bot{self.token}/voice/sample.oga")
        self.assertNotIn("Authorization", download.headers)
        self.assertEqual(str(asr.url), "https://api.deepseek.com/v1/tools/asr")
        self.assertEqual(asr.headers["authorization"], "Bearer deepseek-key")
        self.assertIn(b'name="file"', asr.content)
        self.assertIn(self.audio, asr.content)
        self.assertNotIn(self.token.encode(),asr.content)
        self.assertIsNone(self.access.telegram_code)
        self.assertNotIn("Диск данных", str(self.requests))
        self.assertEqual(self.requests[-1]["messages"][-1]["content"],"/login")
        self.assertEqual(self.messages[-1]["text"], "ответ")
        self.assertEqual((await self.client.get("state")).json()["voiceSeconds"],3)
        self.transcript = self.access.issue()
        await bot.handle(msg)
        self.assertEqual(len(self.requests),1)
        self.assertNotIn(self.transcript, str(bot.store.context("private:123",0)))

    async def test_voice_turn_off_in_panel_stops_spending(self):
        msg = await self.setup_voice("all")
        bot = self.app.state.bot
        await bot.handle(msg)
        self.assertEqual(len(self.audio_calls),3)
        before = bot.store.context("private:123",0)
        await self.post("settings/ai",voice_mode="off")
        await bot.handle(msg)
        self.assertIn("Сейчас я не отвечаю на голосовые сообщения",self.messages[-1]["text"])
        self.assertEqual(len(self.audio_calls),3)
        self.assertEqual(len(self.requests),1)
        self.assertEqual(bot.store.context("private:123",0),before)
        self.assertEqual(bot.store.voice_today(),3)
        for values in ({"voice_minutes":0},{"voice_minutes":1441},{"voice_mode":"other"}):
            self.assertEqual((await self.client.post("settings/ai",json=values)).status_code,400)
        self.client.cookies.clear()
        self.assertEqual((await self.client.post("settings/ai",json={"voice_mode":"all"})).status_code,401)
        self.assertEqual(bot.store.settings.voice_mode,"off")

    async def test_review_voice_stale_panel_cannot_restore_paid_mode(self):
        msg = await self.setup_voice("all")
        old = {"voice_mode":"all", "voice_minutes":10}
        await self.post("settings/ai", voice_mode="off", voice_minutes=2)
        response = await self.client.post("settings/ai", json={
            **old, "model":"another", "previousVoice":old})
        self.assertEqual(response.status_code,409)
        bot = self.app.state.bot
        self.assertEqual(bot.store.settings.voice_mode,"off")
        self.assertEqual(bot.store.settings.voice_minutes,2)
        self.assertNotEqual(bot.store.settings.model,"another")
        await bot.handle(msg)
        self.assertFalse(self.audio_calls)
        await self.post("settings/ai", voice_mode="owner",
                        previousVoice={"voice_mode":"off","voice_minutes":2})
        await bot.handle(msg)
        self.assertEqual(len(self.audio_calls),3)

    async def test_review_owner_voice_and_post_keep_codes_out_of_group_context(self):
        msg = await self.setup_voice("chats")
        bot = self.app.state.bot
        code = self.access.issue()
        self.transcript = f"Мой код {code[:4]} {code[4:]}"
        chat = {"type":"group","id":-123}
        await bot.handle(msg | {"chat":chat, "reply_to_message":{
            "from":{"id":12345,"is_bot":True},"message_id":2}})
        self.assertEqual(len(self.audio_calls),3)
        await bot.handle({"chat":chat,"from":{"id":123},"text":"@test_bot ответь",
                          "reply_to_message":{"chat":chat,"text":code,"forward_origin":{"type":"channel"}}})
        self.assertFalse(self.requests)
        self.assertFalse(self.messages)
        self.assertEqual(bot.store.context("group:-123:0",1),[])
        await self.post("login", code=code)

    async def test_voice_scope_and_secretary_rights(self):
        msg = await self.setup_voice()
        bot = self.app.state.bot
        await bot.handle(msg | {"from":{"id":456},"chat":{"type":"private","id":456}})
        self.assertFalse(self.audio_calls)
        await self.post("settings/ai", voice_mode="secretary")
        await bot.handle(msg)
        bot.update_connection(self.connection | {"rights":{"can_read_messages":True}})
        await bot.business_message(self.incoming("",voice=msg["voice"]))
        self.assertFalse(self.audio_calls)
        bot.update_connection(self.connection)
        await bot.business_message(self.incoming("",voice=msg["voice"]))
        self.assertEqual(self.messages[-1]["business_connection_id"], "owner-link")
        self.assertEqual(self.requests[-1]["messages"][0]["content"], bot.store.settings.secretary_prompt)
        self.assertIn(self.transcript, str(bot.store.context("business:123:456",0)))
        await self.post("settings/ai",voice_mode="chats")
        group = msg | {"chat":{"type":"group","id":-123}}
        await bot.handle(group)
        self.assertEqual(len(self.audio_calls),3)
        await bot.handle(group | {"reply_to_message":{"from":{"id":12345,"is_bot":True},"message_id":2}})
        self.assertEqual(len(self.audio_calls),6)
        await self.post("settings/ai",provider="openai",key="other-key")
        self.assertEqual(bot.store.settings.voice_mode,"off")
        await bot.handle(msg)
        self.assertEqual(len(self.audio_calls),6)

    async def test_voice_limits_and_errors(self):
        msg = await self.setup_voice(voice_minutes=1)
        bot = self.app.state.bot
        for patch_voice in ({"duration":121},{"duration":61},{"file_size":8388609}):
            await bot.handle(msg | {"voice":msg["voice"] | patch_voice})
        self.assertFalse(self.audio_calls)
        self.voice_path = "../outside.oga"
        await bot.handle(msg)
        self.assertEqual(len(self.audio_calls),1)
        self.voice_path = "voice/sample.oga"
        self.audio = b"invalid"
        await bot.handle(msg)
        self.assertEqual(len(self.audio_calls),3)
        self.assertEqual(bot.store.voice_today(),0)
        self.audio = self.opus_clip(2000)
        self.asr_status = 503
        await bot.handle(msg)
        self.assertFalse(self.requests)
        self.assertNotIn(self.token, str(self.messages))
        self.assertEqual(bot.store.voice_today(),2)
        self.asr_status = 200
        self.duration_ms = 57800
        await bot.handle(msg | {"voice":msg["voice"] | {"duration":57}})
        self.assertEqual(bot.store.voice_today(),60)
        await bot.handle(msg)
        self.assertEqual(len(self.audio_calls),9)
        self.assertEqual(len(self.requests),1)
        other = Store(Path(self.temp.name))
        self.addCleanup(other.db.close)
        self.assertEqual(other.voice_today(),60)
        await self.post("settings/ai", voice_minutes=10,daily_requests=1)
        await bot.handle(msg)
        self.assertEqual(len(self.audio_calls),9)

    async def test_channel_post_and_caption_are_content_not_admin_commands(self):
        self.linked_owner()
        await self.post("settings/ai", key="test")
        await self.post("settings/admin", admin_enabled=True, admin_ai=True, admin_private=True)
        bot = self.app.state.bot
        msg = {"chat":{"type":"private","id":123}, "from":{"id":123}}
        post = {"forward_origin":{"type":"channel"}, "caption":"Библиотека открылась", "photo":[{}]}
        await bot.handle(msg | post)
        self.assertIn(post["caption"], self.requests[-1]["messages"][-1]["content"])
        self.assertIn("кратк", str(self.requests[-1]).lower())
        await bot.handle(msg | {"text":"Ещё новость", "forward_origin":post["forward_origin"]})
        self.assertIn("Ещё новость", self.requests[-1]["messages"][-1]["content"])
        self.assertNotIn("Диск данных", str(self.requests))
        await bot.handle(msg | {"caption":"/login", "photo":[{}]})
        self.assertIsNone(self.access.telegram_code)
        self.assertNotIn("Диск данных", str(self.requests))

    async def test_group_post_and_caption_are_explicit_and_scoped(self):
        self.linked_owner()
        await self.post("settings/ai", key="test")
        msg = {"chat":{"type":"supergroup","id":-100}, "from":{"id":456}, "message_id":10}
        original = {"chat":msg["chat"], "text":"Текст новости", "forward_origin":{"type":"channel"}}
        bot = self.app.state.bot
        await bot.handle(msg | original)
        self.assertFalse(self.requests)
        await bot.handle(msg | {"text":"@test_bot Что думаешь?", "reply_to_message":original})
        self.assertIn(original["text"], self.requests[-1]["messages"][-1]["content"])
        self.assertEqual(self.messages[-1]["reply_parameters"]["message_id"],10)
        await bot.handle(msg | {"caption":"@test_bot подпись", "photo":[{}]})
        self.assertIn("подпись", self.requests[-1]["messages"][-1]["content"])
        self.assertNotIn(original["text"], str(self.requests[-1]))
        for extra in ({"chat":{"id":-20}}, {"has_protected_content":True}, {"from":{"id":12345,"is_bot":True}}):
            await bot.handle(msg | {"text":"@test_bot вопрос", "reply_to_message":original | extra})
            self.assertNotIn(original["text"], str(self.requests[-1]))

    async def test_review_group_mention_must_be_intentional(self):
        self.linked_owner()
        await self.post("settings/ai",key="test")
        bot = self.app.state.bot
        msg = {"chat":{"type":"supergroup","id":-100}, "from":{"id":456}, "message_id":10}
        for source in ({"forward_origin":{"type":"channel"}}, {"forward_origin":{"type":"user"}},
                       {"forward_from_chat":{"type":"channel"}}):
            await bot.handle(msg | source | {"text":"Новость про @test_bot"})
            await bot.handle(msg | source | {"caption":"@test_bot в публикации"})
        self.assertFalse(self.requests or self.messages)
        await bot.handle(msg | {"text":"@test_bot мнение?", "reply_to_message":msg | {
            "text":"Новость про @test_bot", "forward_origin":{"type":"channel"}}})
        self.assertIn("Новость про @test_bot", self.requests[-1]["messages"][-1]["content"])

    async def test_review_group_quotes_respect_topic_and_protection(self):
        self.linked_owner()
        await self.post("settings/ai",key="test")
        bot = self.app.state.bot
        msg = {"chat":{"type":"supergroup","id":-100}, "from":{"id":456}, "message_id":10,
               "message_thread_id":20,"is_topic_message":True}
        original = {"text":"Старая тема","chat":msg["chat"],"message_id":3,
                    "date":int(time.time())+1,"from":{"id":12345,"is_bot":True}}
        for extra in ({"message_thread_id":19,"is_topic_message":True}, {"has_protected_content":True}):
            await bot.handle(msg | {"text":"Продолжить", "reply_to_message":original | extra})
        self.assertNotIn("Старая тема", str(self.requests))
        await bot.handle(msg | {"text":"@test_bot вопрос","reply_to_message":{
            "chat":msg["chat"],"message_thread_id":19,"is_topic_message":True,
            "forward_origin":{"type":"channel"},"text":"Пост другой темы"}})
        self.assertNotIn("Пост другой темы", str(self.requests))

    async def test_group_reply_tree(self):
        self.linked_owner()
        await self.post("settings/ai",key="secret-key")
        for text in ("обычный разговор", "@test_bot_other вопрос", "/ask@another_bot привет", "/prompt@another_bot secret"):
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

    async def test_reply_partial_delivery_does_not_save_unsent_text(self):
        from backend.providers import Problem
        self.linked_owner()
        await self.post("settings/ai", key="test")
        bot = self.app.state.bot
        await self.telegram("Старый вопрос")
        self.model_answer = "x" * 4000 + "недоставленный текст"
        original = bot.tg

        async def fail_last(token, method, **data):
            if method == "sendMessage" and "недоставленный" in data["text"]:
                raise Problem("Ошибка доставки")
            return await original(token, method, **data)

        with patch.object(bot, "tg", fail_last):
            with self.assertRaises(Problem):
                await self.telegram("Длинный ответ")
            with self.assertRaises(Problem):
                await self.group("@test_bot Длинный ответ")
        self.assertEqual(len(self.messages), 3)
        self.assertEqual(bot.store.context("private:123", 0), [["Старый вопрос", "ответ"]])
        self.assertFalse(bot.store.context("group:-1001:42", 3))
        self.model_answer = "готово"
        await self.telegram("Ещё")
        await self.group("Ещё", reply=3)
        self.assertNotIn("недоставленный", str(self.requests[-2:]))

    async def test_reply_complete_multipart_keeps_each_group_anchor(self):
        self.linked_owner()
        await self.post("settings/ai", key="test")
        self.model_answer = "a" * 4000 + "конец"
        await self.group("@test_bot вопрос")
        self.assertEqual(len(self.messages), 2)
        for anchor in (1, 2):
            self.assertEqual(self.app.state.bot.store.context("group:-1001:42", anchor),
                             [["вопрос", self.model_answer]])

    async def test_reply_oversize_pair_preserves_previous_context(self):
        self.linked_owner()
        await self.post("settings/ai", key="test")
        await self.post("context/settings", context_chars=500)
        bot = self.app.state.bot
        await self.telegram("Первый")
        await self.group("@test_bot Первый")
        await bot.business_message(self.incoming("Первый"))
        self.model_answer = "я" * 501
        await self.telegram("Второй")
        await self.group("Второй", reply=2)
        await bot.business_message(self.incoming("Второй"))
        for channel, anchor in (("private:123", 0), ("group:-1001:42", 5), ("business:123:456", 0)):
            self.assertEqual(bot.store.context(channel, anchor), [["Первый", "ответ"]])
        self.model_answer = "до лимита"
        await self.telegram("z" * 501)
        await self.telegram("Третий")
        self.assertEqual([m["content"] for m in self.requests[-1]["messages"][1:]],
                         ["Первый", "ответ", "Третий"])
        self.model_answer = "x" * 499
        await self.telegram("Q")
        self.assertEqual(bot.store.context("private:123", 0), [["Q", self.model_answer]])

    async def test_reply_reset_only_affects_pending_target(self):
        self.linked_owner()
        await self.post("settings/ai", key="test")
        bot = self.app.state.bot
        original = bot.tg

        async def clear_during_send(token, method, **data):
            if method == "sendMessage":
                await self.post("context/clear", target=target)
            return await original(token, method, **data)

        with patch.object(bot, "tg", clear_during_send):
            for target in ("group", "private:456"):
                await self.telegram("привет")
            self.assertEqual(len(bot.store.context("private:123", 0)), 2)
            for target in ("private:123", "private", "all"):
                await self.telegram("забыть")
                self.assertFalse(bot.store.context("private:123", 0))
            target = "group:-1001:41"
            await self.group("@test_bot соседняя тема")
            self.assertTrue(bot.store.context("group:-1001:42", len(self.messages)))
            target = "group"
            await self.group("@test_bot забыть")
            self.assertFalse(bot.store.context("group:-1001:42", len(self.messages)))
            target = "business:999"
            await bot.business_message(self.incoming("сохранить"))
            self.assertTrue(bot.store.context("business:123:456", 0))
            target = "business:456"
            await bot.business_message(self.incoming("забыть"))
            self.assertFalse(bot.store.context("business:123:456", 0))

    async def test_reply_secretary_slash_posts_are_content_only(self):
        self.linked_owner()
        await self.post("settings/ai", key="test")
        bot = self.app.state.bot
        await bot.business_message(self.incoming("/login"))
        await bot.business_message(self.incoming("/clear"))
        self.assertFalse(self.messages or self.requests)
        await bot.business_message(self.incoming("/login опубликовано", forward_origin={"type":"channel"}))
        await bot.business_message(self.incoming("", caption="/clear заметка", forward_from_chat={"type":"channel"}))
        self.assertEqual(len(self.requests), 2)
        for req, text in zip(self.requests, ["/login опубликовано", "/clear заметка"]):
            self.assertIn(text, req["messages"][-1]["content"])
            self.assertIn("публикаци", req["messages"][-1]["content"])
        self.assertIsNone(self.access.telegram_code)
        self.assertEqual(len(bot.store.context("business:123:456", 0)), 2)

    async def test_reply_empty_ask_gives_usage_without_model_or_memory(self):
        self.linked_owner()
        await self.post("settings/ai", key="test")
        await self.telegram("/ask   ", user=456)
        await self.group("/ask")
        await self.group("/ask@another_bot")
        await self.group("/ask@test_bot")
        self.assertEqual(len(self.messages), 2)
        self.assertIn("/ask ", self.messages[0]["text"])
        self.assertIn("/ask@test_bot ", self.messages[1]["text"])
        self.assertEqual(self.messages[1]["reply_parameters"]["message_id"], 777)
        self.assertFalse(self.requests or self.app.state.bot.store.channels())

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
        self.assertEqual(self.messages.pop(),{"chat_id":456,"text":"Эта команда недоступна."})
        self.assertEqual(len(self.messages), 2)
        self.assertEqual(self.app.state.bot.store.settings.owner_username, "renamed")
        self.assertEqual(self.app.state.bot.store.settings.owner, "123")
        await self.post("telegram/stop")

    async def test_link_expiry_cancellation_and_owner_preservation(self):
        self.linked_owner()
        await self.post("settings/telegram", owner_username="Bob_123")
        pending = self.app.state.bot.pairing
        cmd = "/start " + pending.code
        with patch("backend.bot.time.monotonic", return_value=pending.expires + 1):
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
            await self.group(self.addressed(cmd))
            self.check_denials(222,-1001)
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
            await self.telegram(self.addressed(text), chat="group")
            self.check_denials(456,123)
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
