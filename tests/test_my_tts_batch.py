"""Boundary and failure tests without model downloads or real synthesis."""
from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest import mock
import wave

import my_tts_batch as batch


def write_wav(path: Path, value: int = 100) -> None:
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(struct.pack("<h", value) * 32)


class FakeBackend:
    def __init__(self, owner):
        self.owner = owner

    def validate(self, lines):
        self.owner.events.append(("validate", tuple(line.text for line in lines)))
        if self.owner.validation_error:
            raise ValueError("台本に改行を入れてください。")

    def generate(self, text, path):
        self.owner.events.append(("generate", text))
        if text == self.owner.fail_on:
            path.write_bytes(b"unfinished audio")
            raise self.owner.failure("intentional generation failure")
        self.owner.generated += 1
        write_wav(path, self.owner.generated * 100)
        return {"sample_rate": 16000, "seconds": 0.002, "seed": self.owner.generated}

    def close(self):
        self.owner.events.append(("close",))


class FakeFactory:
    def __init__(self, *, fail_on=None, failure=RuntimeError, validation_error=False):
        self.fail_on = fail_on
        self.failure = failure
        self.validation_error = validation_error
        self.events = []
        self.generated = 0

    def __call__(self, config, device):
        self.events.append(("create", config, device))
        return FakeBackend(self)


class ParseScriptTests(unittest.TestCase):
    def test_bom_crlf_and_whitespace_lines_are_skipped(self):
        lines = batch.parse_script(
            "\ufeff一行目\r\n二行目\r\n \t　\r\n続く行\r\n"
        )
        self.assertEqual([line.text for line in lines], ["一行目", "二行目", "続く行"])
        self.assertEqual([line.number for line in lines], [1, 2, 3])
        self.assertEqual([line.source_line for line in lines], [1, 2, 4])

    def test_text_spaces_and_nonphysical_unicode_separator_are_preserved(self):
        original = "  読み上げ。\u2028そのまま。　 "
        lines = batch.parse_script(original + "\r次の行")
        self.assertEqual(lines[0].text, original)
        self.assertEqual(lines[1].text, "次の行")
        self.assertTrue(lines[0].filename.startswith("1_  読み上げ。"))

    def test_japanese_filename_uses_twenty_characters_not_bytes(self):
        first_twenty = "あいうえおかきくけこさしすせそたちつてと"
        lines = batch.parse_script(first_twenty + "末尾も読み上げる\n短文")
        self.assertEqual(lines[0].filename, "1_" + first_twenty + ".mp3")
        self.assertEqual(lines[0].text, first_twenty + "末尾も読み上げる")
        self.assertEqual(lines[1].filename, "2_短文.mp3")

    def test_filename_cannot_escape_output_directory(self):
        original = '../危険\\:*?"<>|\t台本'
        line = batch.parse_script(original)[0]
        self.assertEqual(line.text, original)
        self.assertTrue(line.filename.startswith("1_"))
        self.assertTrue(line.filename.endswith(".mp3"))
        self.assertFalse(any(char in line.filename for char in '/\\:*?"<>|\t'))
        root = Path(tempfile.gettempdir()) / "my-tts-output"
        self.assertEqual((root / line.filename).resolve().parent, root.resolve())

    def test_only_blank_lines_mean_empty_input(self):
        for script in ("", "\n", " \t\n　\r\n") :
            with self.subTest(script=script), self.assertRaises(ValueError):
                batch.parse_script(script)

    def test_leading_middle_and_trailing_blanks_preserve_nonblank_text(self):
        lines = batch.parse_script("\n \t\n  最初の台本  \n\n　\n次の台本\n\n")
        self.assertEqual([line.text for line in lines], ["  最初の台本  ", "次の台本"])
        self.assertEqual([line.number for line in lines], [1, 2])
        self.assertEqual([line.source_line for line in lines], [3, 6])
        self.assertTrue(lines[1].filename.startswith("2_"))

    def test_trigger_phrase_is_script_text_even_on_first_line(self):
        lines = batch.parse_script("読み上げ開始\n読み上げ開始\n最後")
        self.assertEqual([line.text for line in lines], ["読み上げ開始", "読み上げ開始", "最後"])
        self.assertEqual(lines[0].filename, "1_読み上げ開始.mp3")
        single = batch.parse_script("\ufeff　読み上げ開始  \r\n")
        self.assertEqual([line.text for line in single], ["　読み上げ開始  "])


class TemporaryProjectTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.reference = self.root / "assets" / "reference.wav"
        self.reference.parent.mkdir()
        write_wav(self.reference)
        self.spec = self.root / "my_tts.md"
        self.spec.write_text(
            '# 台本\n\n#　config\nmodel: default\nreference: "assets/reference.wav"\n',
            encoding="utf-8",
        )
        self.config = batch.Config(batch.DEFAULT_MODEL, self.reference.resolve())
        self.output = self.root / "output"

    def read_manifest(self):
        return json.loads((self.output / "manifest.json").read_text(encoding="utf-8"))

    def test_run_directory_uses_japan_start_time_and_preserves_previous_run(self):
        started = datetime(2026, 11, 12, 8, 38, 0, tzinfo=timezone.utc)
        planned = batch.run_directory(self.output, started, create=False)
        self.assertEqual(planned.name, "20261112_173800")
        self.assertFalse(self.output.exists())
        first = batch.run_directory(self.output, started, create=True)
        previous = first / "existing.wav"
        previous.write_bytes(b"previous run")
        second = batch.run_directory(self.output, started, create=True)
        self.assertEqual(second.name, "20261112_173800_2")
        self.assertEqual(previous.read_bytes(), b"previous run")

    def test_cli_saves_audio_and_manifest_in_separate_run_folders(self):
        script = self.root / "script.txt"
        script.write_text("こんにちは", encoding="utf-8")
        original = batch.run_batch
        def fake_run(config, lines, output_dir, device, **kwargs):
            return original(config, lines, output_dir, device, FakeFactory(), **kwargs)
        with mock.patch.object(batch, "run_batch", side_effect=fake_run), \
                contextlib.redirect_stdout(io.StringIO()):
            for _ in range(2):
                self.assertEqual(batch.main([
                    "--input", str(script), "--config", str(self.spec),
                    "--output-dir", str(self.output),
                ]), 0)
        folders = list(self.output.iterdir())
        self.assertEqual(len(folders), 2)
        for folder in folders:
            self.assertTrue(folder.is_dir())
            self.assertTrue((folder / "1_こんにちは.mp3").is_file())
            manifest = json.loads((folder / "manifest.json").read_text())
            self.assertEqual(manifest["status"], "completed")
            self.assertEqual(manifest["output_dir"], str(folder.resolve()))

    def assert_no_temporary_files_or_lock(self):
        self.assertFalse((self.output / ".my_tts.lock").exists())
        self.assertEqual(list(self.output.glob(".my-tts-*")), [])

    def test_config_reference_is_relative_to_spec_not_working_directory(self):
        elsewhere = self.root / "unrelated-working-directory"
        elsewhere.mkdir()
        previous = Path.cwd()
        try:
            os.chdir(elsewhere)
            actual = batch.load_config(self.spec)
        finally:
            os.chdir(previous)
        self.assertEqual(actual, self.config)
        self.assertEqual(actual.max_seconds, 120.0)

    def test_config_reads_duration_limit_in_seconds(self):
        for value in ("0.5", "75.5", "120"):
            with self.subTest(value=value):
                self.spec.write_text(
                    "## config\n```yaml\nmodel: default\nreference: assets/reference.wav\n"
                    f"max_seconds: {value}\n```\n", encoding="utf-8",
                )
                self.assertEqual(batch.load_config(self.spec).max_seconds, float(value))

    def test_config_rejects_invalid_duration_before_generation(self):
        for value in ("0", "-1", "0.49", "nan", "inf", "-inf", "120秒", "true", ""):
            with self.subTest(value=value):
                self.spec.write_text(
                    "## config\nmodel: default\nreference: assets/reference.wav\n"
                    f"max_seconds: {value}\n", encoding="utf-8",
                )
                with self.assertRaisesRegex(ValueError, "max_seconds"):
                    batch.load_config(self.spec)

    def test_backend_uses_config_limit_without_forcing_audio_duration(self):
        from irodori_tts import inference_runtime as runtime

        config = batch.Config(batch.DEFAULT_MODEL, self.reference, max_seconds=90.5)
        fake_runtime = mock.Mock()
        fake_runtime.synthesize.return_value = mock.Mock(
            audio=__import__("torch").zeros(1, 48000), sample_rate=48000, used_seed=42,
        )
        with mock.patch.object(batch, "check_environment"), \
                mock.patch.object(runtime, "download_hf_checkpoint", return_value="unused"), \
                mock.patch.object(runtime.InferenceRuntime, "from_key", return_value=fake_runtime), \
                mock.patch.object(runtime, "save_wav"), contextlib.redirect_stdout(io.StringIO()):
            backend = batch.IrodoriBackend(config, "cpu")
            metadata = backend.generate("短い台本です。", self.root / "audio.wav")
            backend.close()
        request = fake_runtime.synthesize.call_args.args[0]
        self.assertEqual(request.max_seconds, 90.5)
        self.assertIsNone(request.seconds)
        self.assertTrue(request.reject_truncation)
        self.assertEqual(metadata["seconds"], 1.0)
        fake_runtime.unload.assert_called_once()

    def test_config_rejects_unknown_duplicate_and_missing_entries(self):
        invalid_configs = (
            "model: default\nreference: assets/reference.wav\nreferance: wrong.wav",
            "model: default\nmodel: another\nreference: assets/reference.wav",
            "model: default",
        )
        for content in invalid_configs:
            with self.subTest(content=content):
                self.spec.write_text("# config\n" + content, encoding="utf-8")
                with self.assertRaises(ValueError):
                    batch.load_config(self.spec)

    def test_dry_run_has_no_filesystem_or_environment_side_effects(self):
        with self.spec.open("a", encoding="utf-8") as stream:
            stream.write("max_seconds: 75.5\n")
        script = self.root / "script.txt"
        script.write_text("  原文の空白  \n\n続く行", encoding="utf-8")
        before_files = {p.relative_to(self.root) for p in self.root.rglob("*")}
        before_environment = dict(os.environ)
        stdout = io.StringIO()
        with mock.patch.object(batch, "run_batch", side_effect=AssertionError("must not generate")), \
                mock.patch.object(batch, "check_environment", side_effect=AssertionError("must not load")), \
                contextlib.redirect_stdout(stdout):
            status = batch.main([
                "--input", str(script), "--config", str(self.spec),
                "--output-dir", str(self.output), "--dry-run",
            ])
        self.assertEqual(status, 0)
        plan = json.loads(stdout.getvalue())
        self.assertEqual(plan["max_seconds"], 75.5)
        self.assertEqual([line["text"] for line in plan["lines"]], ["  原文の空白  ", "続く行"])
        self.assertEqual(plan["lines"][0]["filename"], "1_  原文の空白  .mp3")
        self.assertEqual({p.relative_to(self.root) for p in self.root.rglob("*")}, before_files)
        self.assertEqual(dict(os.environ), before_environment)

    def test_one_backend_generates_sequentially_and_overwrites_completed_files(self):
        lines = batch.parse_script("最初\n二番目")
        self.output.mkdir()
        (self.output / lines[0].filename).write_bytes(b"old first audio")
        unrelated = self.output / "以前の別ファイル.wav"
        unrelated.write_bytes(b"keep this")
        factory = FakeFactory()
        with contextlib.redirect_stdout(io.StringIO()):
            result = batch.run_batch(self.config, lines, self.output, "cpu", factory)
        self.assertEqual(factory.events, [
            ("create", self.config, "cpu"), ("validate", ("最初", "二番目")),
            ("generate", "最初"), ("generate", "二番目"), ("close",),
        ])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["workers"], 1)
        self.assertEqual(result["max_seconds"], self.config.max_seconds)
        self.assertEqual([line["status"] for line in result["lines"]], ["completed", "completed"])
        self.assertEqual(self.read_manifest(), result)
        self.assertEqual(unrelated.read_bytes(), b"keep this")
        for line in lines:
            with wave.open(str(self.output / line.filename), "rb") as audio:
                self.assertEqual((audio.getnchannels(), audio.getframerate(), audio.getnframes()), (1, 16000, 32))
        self.assert_no_temporary_files_or_lock()

    def test_failure_preserves_completed_output_and_old_failed_target(self):
        lines = batch.parse_script("成功\n失敗\n未処理")
        self.output.mkdir()
        first = self.output / lines[0].filename
        second = self.output / lines[1].filename
        first.write_bytes(b"old first")
        second.write_bytes(b"old second must survive")
        factory = FakeFactory(fail_on="失敗")
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(RuntimeError, "台本2行目.*intentional"):
            batch.run_batch(self.config, lines, self.output, backend_factory=factory)
        with wave.open(str(first), "rb") as audio:
            self.assertEqual(audio.getnframes(), 32)
        self.assertEqual(second.read_bytes(), b"old second must survive")
        self.assertFalse((self.output / lines[2].filename).exists())
        manifest = self.read_manifest()
        self.assertEqual(manifest["status"], "failed")
        self.assertEqual([line["status"] for line in manifest["lines"]], ["completed", "failed", "pending"])
        self.assertIn("台本2行目", manifest["error"])
        self.assertIn("intentional", manifest["error"])
        self.assertEqual(factory.events[-1], ("close",))
        self.assertNotIn(("generate", "未処理"), factory.events)
        self.assert_no_temporary_files_or_lock()

    def test_validation_failure_generates_nothing_and_releases_resources(self):
        lines = batch.parse_script("長すぎる行\n次の行")
        factory = FakeFactory(validation_error=True)
        with self.assertRaisesRegex(ValueError, "改行"):
            batch.run_batch(self.config, lines, self.output, backend_factory=factory)
        self.assertEqual(list(self.output.glob("*.wav")), [])
        self.assertEqual(self.read_manifest()["status"], "failed")
        self.assertEqual([line["status"] for line in self.read_manifest()["lines"]], ["pending", "pending"])
        self.assertEqual([event[0] for event in factory.events], ["create", "validate", "close"])
        self.assert_no_temporary_files_or_lock()

    def test_interruption_records_interrupted_status_and_keeps_old_audio(self):
        lines = batch.parse_script("中断")
        self.output.mkdir()
        target = self.output / lines[0].filename
        target.write_bytes(b"previous completed audio")
        factory = FakeFactory(fail_on="中断", failure=KeyboardInterrupt)
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(KeyboardInterrupt):
            batch.run_batch(self.config, lines, self.output, backend_factory=factory)
        self.assertEqual(self.read_manifest()["status"], "interrupted")
        self.assertEqual(target.read_bytes(), b"previous completed audio")
        self.assertEqual(factory.events[-1], ("close",))
        self.assert_no_temporary_files_or_lock()

    def test_existing_lock_prevents_loading_and_leaves_other_run_untouched(self):
        self.output.mkdir()
        lock = self.output / ".my_tts.lock"
        lock.write_text("another process", encoding="utf-8")
        manifest = self.output / "manifest.json"
        manifest.write_text('{"status":"running"}', encoding="utf-8")
        factory = FakeFactory()
        with self.assertRaises(RuntimeError):
            batch.run_batch(self.config, batch.parse_script("台本"), self.output, backend_factory=factory)
        self.assertEqual(factory.events, [])
        self.assertEqual(lock.read_text(encoding="utf-8"), "another process")
        self.assertEqual(manifest.read_text(encoding="utf-8"), '{"status":"running"}')


if __name__ == "__main__":
    unittest.main()
