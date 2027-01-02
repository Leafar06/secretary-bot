import unittest
import stat
import time
from unittest.mock import patch
from tempfile import TemporaryDirectory
from pathlib import Path
from scripts import host_agent as agent
from backend.operations import Operations as PanelOperations
from backend.providers import Problem
from unittest.mock import Mock
from scripts.monitor import fault_counts, restart_window


class Operations(unittest.TestCase):
    def test_managed_compose_checks_env_before_running_as_root(self):
        with patch.object(Path, "lstat") as info, patch.object(agent.subprocess, "run") as command:
            for uid, mode in [(1000, stat.S_IFREG | 0o600), (0, stat.S_IFREG | 0o664),
                              (0, stat.S_IFLNK | 0o600), (0, stat.S_IFDIR | 0o700)]:
                with self.subTest(uid=uid, mode=mode):
                    info.return_value = Mock(st_uid=uid, st_mode=mode)
                    with self.assertRaises(PermissionError):
                        agent.run(*agent.COMPOSE, "ps")
            command.assert_not_called()
            info.return_value = Mock(st_uid=0, st_mode=stat.S_IFREG | 0o644)
            agent.run(*agent.COMPOSE, "ps")
            command.assert_called_once()

    def test_lost_host_request_expires(self):
        panel = PanelOperations()
        host = dict(nonce="a"*32, busy=False, preview=False)
        with TemporaryDirectory() as folder, patch.dict("os.environ", SECRETARY_HOST_REQUEST=str(Path(folder)/"cmd")), \
                patch("backend.operations.host_status",return_value=host), patch("backend.operations.time.monotonic",return_value=10) as now:
            ticket = panel.prepare("user","reboot")
            panel.confirm("user",ticket["code"],Mock(),lambda _:None)
            with self.assertRaises(Problem):
                panel.prepare("user","reboot")
            now.return_value=25
            self.assertIn("code",panel.prepare("user","check"))

    def test_recovery_respects_committed_volume(self):
        old = dict(volume="old",revision="a"*40)
        new = dict(volume="new",revision="b"*40)
        with TemporaryDirectory() as directory, patch.object(agent,"ROOT",Path(directory)), \
                patch.object(agent,"activate") as activate:
            journal = agent.ROOT/"transaction.json"
            agent.write(journal,old)
            agent.write(agent.ROOT/"current.json",new)
            agent.recover()
            activate.assert_not_called()
            self.assertEqual(agent.read(agent.ROOT/"previous.json"),old)
            self.assertFalse(journal.exists())
            agent.write(journal,old)
            agent.write(agent.ROOT/"current.json",old)
            agent.recover()
            activate.assert_called_once_with(old)
            self.assertFalse(journal.exists())

    def test_refuse_switch_after_external_volume_change(self):
        old = dict(image="tag",volume="expected",revision="b"*40)
        new = dict(image="new",volume="copy",revision="c"*40)
        with TemporaryDirectory() as directory, patch.object(agent,"ROOT",Path(directory)), \
                patch.object(agent,"run",side_effect=["container","other-data"]), \
                patch.object(agent,"stop") as stop,patch.object(agent,"activate") as activate, \
                patch.object(agent,"backup") as backup:
            self.assertEqual(agent.switch(old,new),"changed")
            stop.assert_not_called()
            backup.assert_not_called()
            activate.assert_not_called()

    def test_failed_update_does_not_clear_backup_alarm(self):
        state = dict(preview=False,revision="b"*40,backupFailed=True)
        with patch.object(agent,"deploy",return_value="changed"):
            result=agent.perform(dict(action="update",target="c"*40),state)
            self.assertTrue((state|result)["backupFailed"])

    def test_operations_install_and_recheck(self):
        old = dict(revision="a"*40, image="old", volume="old_data",repository="team/repo")
        with TemporaryDirectory() as directory, patch.object(agent,"ROOT",Path(directory)), \
                patch.object(agent,"check_git",return_value={"latest":"d"*40}), \
                patch.object(agent,"stop") as stop, patch.object(agent,"run") as run:
            agent.write(agent.ROOT/"current.json",old)
            self.assertEqual(agent.deploy(old["revision"],"b"*40),"changed")
            stop.assert_not_called()
            run.assert_not_called()
            new=old | dict(revision="b"*40,image="new",volume="copy")
            run.side_effect=["container-id","old_data image-id","image-id","","container-id","healthy",
                             "container-id","copy new-image-id","new-image-id"]
            with patch.object(agent,"backup"):
                self.assertEqual(agent.switch(old,new),"updated")
            self.assertEqual(agent.read(agent.ROOT/"previous.json"),old)
            self.assertEqual(agent.read(agent.ROOT/"current.json"),new)
            self.assertEqual(agent.read(agent.ROOT/"live.json")["volumes"]["data"]["name"],"copy")

    def test_operations_refuse_changed_cleanup(self):
        with patch.object(agent,"dangling",return_value=[]), patch.object(agent,"run") as run:
            result=agent.perform(dict(action="images",target=["sha256:"+"a"*64]),dict(preview=False))
            self.assertEqual(result["result"],"changed")
            run.assert_not_called()
    def test_operations_forks_and_origin(self):
        for remote in ("git@github.com:AnotherUser/secretary.git","https://github.com/AnotherUser/secretary"):
            self.assertEqual(agent.repository(remote),"AnotherUser/secretary")
        for remote in ("https://github.com.example.org/a/b","https://secret@github.com/a/b","file:///a/b"):
            with self.assertRaises(ValueError):
                agent.repository(remote)

    def test_operations_summary(self):
        self.assertEqual(fault_counts("Timeout secret-123\nHTTP 503\nnormal"), {"timeout":1, "upstream":1})
        history = {}
        for now, count, expected in [(0,7,0),(10,11,4),(612,11,0),(620,0,0)]:
            self.assertEqual(restart_window(history,"a",count,now),expected)

    def test_operations_target_validation(self):
        state = dict(nonce="a"*32,latest="b"*40,count=1,images=["sha256:"+"d"*64],preview=False)
        job = dict(action="update",target=state["latest"],nonce=state["nonce"],created=time.time())
        self.assertTrue(agent.allowed(job,state))
        for change in (dict(action="command"),dict(created=0),dict(target="c"*40),dict(nonce="z"*32),
                       dict(action="images",target=["other"]),dict(action="reboot",target="x")):
            self.assertFalse(agent.allowed(job | change,state))
        self.assertFalse(agent.allowed(job,state|dict(preview=True)))

    def test_operations_rollback(self):
        with TemporaryDirectory() as directory:
            root=Path(directory)
            old=dict(revision="a"*40,image="old",volume="original")
            new=dict(revision="b"*40,image="new",volume="copy")
            with patch.object(agent,"ROOT",root),patch.object(agent,"activate") as activate, \
                    patch.object(agent,"running_release_matches",return_value=True), \
                    patch.object(agent,"backup") as backup, patch.object(agent,"stop") as stop:
                activate.side_effect=[RuntimeError(),None]
                self.assertEqual(agent.switch(old,new),"rollback")
                self.assertEqual(activate.call_args_list[-1].args[0],old)
                self.assertEqual(activate.call_args_list[0].args[0],new)
                stop.assert_called()
                backup.assert_called_once_with(old,new)
                backup.side_effect=RuntimeError()
                activate.side_effect=None
                self.assertEqual(agent.switch(old,new),"backup_failed")
                self.assertEqual(activate.call_args.args[0],old)
                self.assertFalse((root/"transaction.json").exists())
