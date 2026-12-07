import threading
import unittest

from my_tts_batch import BatchProgress, format_duration


class ProgressTests(unittest.TestCase):
    def test_elapsed_includes_loading_but_eta_uses_generation_only(self):
        now = [0]
        logs = []
        progress = BatchProgress(3, clock=lambda: now[0], emit=logs.append)
        now[0] = 60
        progress.begin_line(1)
        self.assertIn("経過 01:00", logs[-1])
        self.assertIn("計算中", logs[-1])
        now[0] = 70
        progress.complete_line()
        self.assertIn("完了 1/3", logs[-1])
        self.assertIn("約00:20", logs[-1])
        progress.begin_line(2)
        now[0] = 75
        progress.report()
        self.assertIn("約00:15", logs[-1])
        self.assertIn("現在 2行目を生成中", logs[-1])
        now[0] = 100
        progress.report()
        self.assertIn("再計算中", logs[-1])
        progress.close("failed")
        self.assertIn("完了 1/3｜失敗｜残り目安 —", logs[-1])

    def test_heartbeat_runs_during_blocking_work_and_stops_on_close(self):
        reported = threading.Event()
        logs = []

        def emit(message):
            logs.append(message)
            if threading.current_thread().name == "tts-progress":
                reported.set()

        progress = BatchProgress(1, interval=.01, emit=emit)
        progress.start()
        try:
            self.assertTrue(reported.wait(2), "heartbeat did not report while main thread waited")
            progress.begin_line(1)
            progress.complete_line()
        finally:
            progress.close("completed")
        self.assertFalse(progress.thread.is_alive())
        self.assertIn("完了 1/1｜完了｜残り目安 00:00", logs[-1])

    def test_interrupt_does_not_report_unfinished_line_as_completed(self):
        logs = []
        progress = BatchProgress(2, emit=logs.append)
        progress.begin_line(1)
        progress.close("interrupted")
        self.assertIn("完了 0/2｜中断", logs[-1])

    def test_duration_over_one_hour(self):
        self.assertEqual(format_duration(3661), "01:01:01")

