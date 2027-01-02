import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json

import httpx

from backend.bot import Bot
from backend.media import download
from backend.storage import Store
from backend.providers import BadRequest
from backend.server import create_app
from scripts import host_agent, docker_agent


class Services(unittest.IsolatedAsyncioTestCase):
    def stored_bot(self, transport):
        folder = Path(self.enterContext(TemporaryDirectory()))
        store = Store(folder)
        try:
            store.save(store.settings.model_copy(update={"token":"12345:" + "x"*30,
                                                         "owner":"456", "username":"test_bot"}))
            store.set_running(True)
        finally:
            store.db.close()
        return create_app(folder, httpx.MockTransport(transport))

    async def test_restart_retries_temporary_telegram_outage(self):
        polling = asyncio.Event()
        calls = []
        async def transport(request):
            method = request.url.path.rsplit("/",1)[-1]
            calls.append(method)
            if len(calls) == 1:
                return httpx.Response(502)
            if method == "getMe":
                result = {"id":12345, "is_bot":True, "username":"test_bot"}
            elif method == "getWebhookInfo":
                result = {"url":""}
            else:
                polling.set()
                await asyncio.Event().wait()
            return httpx.Response(200,json={"ok":True,"result":result})

        app = self.stored_bot(transport)
        async with app.router.lifespan_context(app):
            self.assertIsNotNone(app.state.bot.task)
            await asyncio.wait_for(polling.wait(),5)
            self.assertEqual(calls,["getMe","getMe","getWebhookInfo","getUpdates"])
            self.assertEqual(app.state.bot.status,"on")

    async def test_startup_outage_does_not_block_panel_or_manual_stop(self):
        connect = asyncio.Event()
        async def unavailable(request):
            connect.set()
            await asyncio.Event().wait()
        app = self.stored_bot(unavailable)
        async with asyncio.timeout(3), app.router.lifespan_context(app):
            await connect.wait()
            bot = app.state.bot
            self.assertEqual(bot.status,"retry")
            await bot.stop()
            self.assertIsNone(bot.task)
            self.assertFalse(bot.store.running())

    async def test_restart_rejects_wrong_token_without_polling(self):
        called = asyncio.Event()
        async def denied(request):
            called.set()
            return httpx.Response(401)
        app = self.stored_bot(denied)
        async with app.router.lifespan_context(app):
            await asyncio.wait_for(called.wait(),1)
            await asyncio.sleep(0)
            self.assertEqual(app.state.bot.status,"off")
            self.assertIsNone(app.state.bot.task)
            self.assertTrue(app.state.bot.error)

    async def test_readiness_requires_a_working_private_socket(self):
        tmp = self.enterContext(TemporaryDirectory())
        with patch.dict("os.environ", SECRETARY_TELEGRAM_WORKER="1", SECRETARY_API_ONLY="1"):
            app = create_app(Path(tmp))
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765"
        ) as client:
            async def disconnected(request):
                raise httpx.ConnectError("No socket")
            async with httpx.AsyncClient(transport=httpx.MockTransport(disconnected),base_url="http://telegram") as ipc:
                app.state.bot.telegram = ipc
                self.assertEqual((await client.get("/health")).status_code,503)
                self.assertEqual((await client.get("/api/state",headers={"X-Secretary":"panel"})).status_code,401)
            async with httpx.AsyncClient(transport=httpx.MockTransport(
                    lambda r:httpx.Response(200,json={"ok":True})),base_url="http://telegram") as ipc:
                app.state.bot.telegram = ipc
                self.assertEqual((await client.get("/health")).status_code,200)

    async def test_api_only_works_without_ui_and_keeps_auth(self):
        with TemporaryDirectory() as tmp, patch.dict("os.environ", SECRETARY_API_ONLY="1"):
            app = create_app(Path(tmp))
            async with app.router.lifespan_context(app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765",
                headers={"X-Secretary": "panel"}
            ) as client:
                self.assertEqual((await client.get("/health")).status_code, 200)
                self.assertEqual((await client.get("/")).status_code, 404)
                self.assertEqual((await client.get("/api/state")).status_code, 401)

    async def test_telegram_worker_poll_send_and_voice(self):
        from backend.telegram_service import create_worker
        token = "12345:" + "x"*30
        requests = []

        async def telegram(request):
            self.assertEqual(request.url.host, "api.telegram.org")
            self.assertNotIn("authorization", request.headers)
            requests.append(request)
            method = request.url.path.split("/")[-1]
            if method == "getUpdates":
                return httpx.Response(200, json={"ok":True, "result":[{"update_id":8}]})
            if method == "getFile":
                return httpx.Response(200, json={"ok":True, "result":{"file_path":"voice/1.oga"}})
            if method == "1.oga":
                return httpx.Response(200, content=b"voice")
            if method == "sendMessage":
                return httpx.Response(400, text=token)
            self.fail(method)

        worker = create_worker(httpx.MockTransport(telegram))
        tmp = self.enterContext(TemporaryDirectory())
        store = Store(Path(tmp))
        self.addCleanup(store.db.close)
        async with worker.router.lifespan_context(worker), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=worker), base_url="http://telegram"
        ) as ipc:
            bot = Bot(store, None, None, telegram=ipc)
            self.assertEqual(await bot.tg(token,"getUpdates",offset=8), [{"update_id":8}])
            poll = json.loads(requests[0].content)
            self.assertEqual(poll["offset"],8)
            self.assertIn("business_message",poll["allowed_updates"])
            self.assertEqual(await download(bot,token,{"file_id":"file"}), b"voice")
            with self.assertRaises(BadRequest) as error:
                await bot.tg(token,"sendMessage",chat_id=1,text="test")
            self.assertNotIn(token,str(error.exception))
            auth = {"Authorization": "Bearer " + token}
            self.assertEqual((await ipc.post("/bot/getMe")).status_code,403)
            self.assertEqual((await ipc.post("/bot/deleteWebhook",headers=auth)).status_code,404)
            self.assertEqual((await ipc.post("/file",headers=auth,json={"path":"../other"})).status_code,400)
            self.assertEqual(len(requests),4)

    def test_backend_marks_preview_running_and_protects_own_services(self):
        rows = [("a"*64 + "\t"+name+"\trunning\tsecretary-preview\t"+name)
                for name in ("backend","frontend","telegram")]
        self.assertEqual(docker_agent.targets("\n".join(rows)), {})

    def test_release_pins_all_three_images_and_the_data_volume(self):
        images = {"backend":"api:v1","frontend":"web:v1","telegram":"bot:v1"}
        config = host_agent.compose_file({"images":images, "volume":"production"})
        self.assertEqual(config["volumes"]["data"]["name"], "production")
        self.assertEqual({k:v["image"] for k,v in config["services"].items()}, images)

    def test_split_release_rollback_stops_new_workers_before_legacy(self):
        release = {"images":host_agent.release_images("a"*40),"volume":"new"}
        prior = {"image":"old","volume":"prior"}
        with TemporaryDirectory() as root, patch.object(host_agent,"ROOT",Path(root)), \
                patch.object(host_agent, "run") as run:
            host_agent.write(Path(root)/"live.json",host_agent.compose_file(release))
            run.side_effect = ["", "", "old-container", "healthy", "old-container", "prior img0", "img0"]
            host_agent.activate(prior)
            shutdown, startup = [call.args for call in run.call_args_list[:2]]
            self.assertIn("stop",shutdown)
            self.assertTrue({"telegram","backend","frontend"} <= set(shutdown))
            self.assertIn("deploy/compose.legacy.yaml",startup)
            self.assertEqual(host_agent.read(Path(root)/"current.json"),prior)

    def test_split_release_checks_each_image_before_switch(self):
        release = {"images":host_agent.release_images("b"*40),"volume":"active"}
        with patch.object(host_agent,"run") as run:
            results = ["backend-id","active img1","img1","tg-id","img2","img2","web-id","img3"]
            run.side_effect = results+["img3"]
            self.assertTrue(host_agent.running_release_matches(release))
            run.side_effect = results+["stale"]
            self.assertFalse(host_agent.running_release_matches(release))

    def test_split_release_does_not_commit_if_one_service_is_unhealthy(self):
        release = {"images":host_agent.release_images("d"*40),"volume":"new"}
        with TemporaryDirectory() as root, patch.object(host_agent,"ROOT",Path(root)), \
                patch.object(host_agent, "run") as run:
            run.side_effect = ["", "backend-id", "healthy", "telegram-id", "healthy", "web-id", "unhealthy"]
            with self.assertRaises(RuntimeError):
                host_agent.activate(release)
            self.assertFalse((Path(root)/"current.json").exists())

    def test_protect_app_with_custom_compose_project(self):
        preview = "a"*64 + "\tpanel\trunning\tsecretary-preview\tbackend\ttrue"
        custom = "b"*64 + "\tprivate-bot\trunning\tcustom\ttelegram\ttrue"
        unrelated = "c"*64 + "\toutside\trunning\tanother\ttelegram\t"
        self.assertEqual(docker_agent.targets("\n".join((preview,custom,unrelated))),{"c"*64:"outside"})

    def test_healthy_release_with_wrong_volume_is_not_committed(self):
        release = {"images":host_agent.release_images("d"*40),"volume":"new"}
        with TemporaryDirectory() as root, patch.object(host_agent,"ROOT",Path(root)), \
                patch.object(host_agent, "run") as run, \
                patch.object(host_agent, "running_release_matches",return_value=False):
            run.side_effect = ["", "backend-id", "healthy", "telegram-id", "healthy", "web-id", "healthy"]
            with self.assertRaises(RuntimeError):
                host_agent.activate(release)
            self.assertFalse((Path(root)/"current.json").exists())
