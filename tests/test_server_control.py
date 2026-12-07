import contextlib
import importlib.util
import io
from pathlib import Path
import signal
import tempfile
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location("server_control", Path(__file__).parents[1] / "scripts/manage_authoring.py")
control = importlib.util.module_from_spec(spec)
spec.loader.exec_module(control)


class ServerControlTests(unittest.TestCase):
    def run_command(self, action):
        with patch("sys.argv", ["manage_authoring.py", action]), contextlib.redirect_stdout(io.StringIO()):
            return control.main()

    def test_start_reuses_existing_server(self):
        with patch.object(control, "health", return_value={"pid": 123}), patch.object(control.subprocess, "Popen") as spawn:
            self.assertEqual(self.run_command("start"), 0)
            spawn.assert_not_called()

    def test_stop_signals_only_verified_server(self):
        with patch.object(control, "health", return_value={"pid": 123}), patch.object(control.os, "kill", side_effect=[None, ProcessLookupError()]) as kill:
            self.assertEqual(self.run_command("stop"), 0)
            self.assertEqual(kill.call_args_list[0].args, (123, signal.SIGINT))
            self.assertTrue(all(call.args[0] == 123 for call in kill.call_args_list))

    def test_stop_is_idempotent(self):
        with patch.object(control, "health", return_value=None), patch.object(control.os, "kill") as kill:
            self.assertEqual(self.run_command("stop"), 0)
            kill.assert_not_called()

    def test_health_rejects_foreign_server(self):
        response = Mock(status_code=200)
        response.json.return_value = {"app": "other", "project_root": str(control.ROOT), "pid": 123}
        with patch.object(control.httpx, "get", return_value=response):
            with self.assertRaises(RuntimeError):
                control.health(7862)

    def test_start_detaches_and_verifies_child(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(control, "ROOT", Path(tmp)), \
                patch.object(control, "health", side_effect=[None, {"pid": 123}]), \
                patch.object(control.subprocess, "Popen") as spawn:
            spawn.return_value.poll.return_value = None
            self.assertEqual(self.run_command("start"), 0)
            self.assertTrue(spawn.call_args.kwargs["start_new_session"])


if __name__ == "__main__":
    unittest.main()
