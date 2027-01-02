from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx

from scripts import docker_agent, host_agent, monitor


class LayoutTests(unittest.TestCase):
    def test_workers_share_the_compose_directory(self):
        root = Path(__file__).resolve().parents[2]
        self.assertEqual(host_agent.PROJECT, root)
        self.assertEqual(host_agent.STATUS.parent, monitor.FOLDER)
        self.assertEqual(docker_agent.METRICS, monitor.FOLDER)
        self.assertEqual(monitor.FOLDER, root / ".local" / "metrics")
        self.assertIn("deploy/compose.host.yaml", host_agent.COMPOSE)

    def test_update_builds_from_the_root_of_the_git_archive(self):
        current, target = "a"*40, "b"*40
        old = dict(revision=current, repository="team/repo")
        with patch.object(host_agent, "read", return_value=old), \
                patch.object(host_agent, "check_git", return_value={"latest": target}), \
                patch.object(host_agent.subprocess, "run") as command, \
                patch.object(host_agent, "switch", return_value="updated"):
            self.assertEqual(host_agent.deploy(current, target), "updated")
            builds = [call.args[0] for call in command.call_args_list if call.args[0][:2] == ("docker", "build")]
            self.assertEqual({build[build.index("--target")+1] for build in builds}, {"api","web","telegram"})
            for build in builds:
                self.assertEqual(build[build.index("-f")+1], "backend/Dockerfile")
                self.assertIn(target,build[build.index("-t")+1])
                self.assertEqual(build[-1], "-")


class PanelTests(unittest.IsolatedAsyncioTestCase):
    async def test_panel_serves_built_frontend(self):
        from backend.server import create_app
        with TemporaryDirectory() as folder:
            app = create_app(Path(folder))
            async with app.router.lifespan_context(app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765"
            ) as client:
                self.assertEqual((await client.get("/health")).status_code, 200)
                index = await client.get("/")
                self.assertIn('id="root"', index.text)
                self.assertEqual((await client.get("/logo.svg")).status_code, 200)
                self.assertEqual((await client.get("/backend/server.py")).status_code, 404)
