"""No real configuration, startup registrations or external connections."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import bot
import fable
import windows_secrets
import windows_setup


class WindowsTests(unittest.TestCase):
    def test_scheduler_missing_task_direct_or_wrapped(self):
        for err in (
            Mock(hresult=-2147024894, excepinfo=None),
            Mock(hresult=-2147352567, excepinfo=(0, None, None, None, 0, -2147024894)),
        ):
            self.assertEqual(windows_setup.scheduler_error(err), 0x80070002)
        denied = Mock(hresult=-2147352567, excepinfo=(0, None, None, None, 0, -2147024891))
        self.assertEqual(windows_setup.scheduler_error(denied), 0x80070005)

    def test_task_only_for_interactive_owner(self):
        service = Mock()
        job = windows_setup.definition(service, "S-1-test")
        self.assertEqual(job.Principal.LogonType, 3)
        self.assertEqual(job.Principal.RunLevel, 0)
        self.assertEqual(job.Triggers.Create(9).UserId, "S-1-test")
        self.assertEqual(job.Settings.ExecutionTimeLimit, "PT0S")
        self.assertEqual(job.Settings.MultipleInstances, 2)
        self.assertEqual(job.Actions.Create(0).WorkingDirectory, str(windows_setup.ROOT))
        self.assertEqual(job.Actions.Create(0).Arguments, '-X utf8 "app.py"')

    def test_encryption_failure_does_not_replace_credentials(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "credentials.dpapi"
            path.write_bytes(b"sealed")
            with patch.object(windows_secrets, "protect", side_effect=OSError):
                with self.assertRaises(OSError):
                    windows_secrets.save(path, {"test": "dummy"})
            self.assertEqual(path.read_bytes(), b"sealed")
            self.assertEqual(list(path.parent.iterdir()), [path])

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_encrypted_configuration_and_tamper(self):
        cfg = dict(app_id="cli_sample", app_secret="fixture-only", open_id="ou_sample")
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.dict(os.environ, {}, clear=False),
            patch.object(fable, "CONFIG", Path(folder) / "模型.dpapi"),
            patch.object(bot, "CONFIG", Path(folder) / "飞书.dpapi"),
        ):
            for key in (fable.KEY, "GUTAN_FEISHU_ENABLED", "GUTAN_OFFLINE", "GUTAN_FABLE_ENABLED"):
                os.environ.pop(key, None)
            bot._save(cfg)
            self.assertEqual(bot._credentials(), cfg)
            with patch("getpass.getpass", return_value="fixture-only"):
                windows_setup.configure_key()
            self.assertEqual(fable._credential(), "fixture-only")
            for path in (bot.CONFIG, fable.CONFIG):
                self.assertNotIn(b"fixture-only", path.read_bytes())
                path.write_bytes(b"corrupt")
            with self.assertRaises(OSError):
                bot._credentials()
            with self.assertRaises(fable.Unavailable):
                fable._credential()

    @unittest.skipUnless(os.name == "nt", "Windows Task Scheduler")
    def test_windows_task_definition_without_installing(self):
        from win32com.client import Dispatch

        service = Dispatch("Schedule.Service")
        service.Connect()
        sid = windows_setup.identity()
        self.assertTrue(sid.startswith("S-1-"))
        task = windows_setup.definition(service, sid)
        self.assertIn("app.py", task.XmlText)
        self.assertTrue(windows_setup.PYTHONW.is_file())


if __name__ == "__main__":
    unittest.main()
