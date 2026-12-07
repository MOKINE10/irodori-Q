import json
from pathlib import Path
import struct
import tempfile
import threading
import unittest
from unittest.mock import patch
import wave

from fastapi.testclient import TestClient
from my_tts_authoring import Store, Conflict, create_app
from my_tts_batch import Config


def wav(path, sample=100):
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(16000)
        f.writeframes(struct.pack("<h", sample) * 100)


class Backend:
    gate = None
    fail = False

    def __init__(self, config, device):
        pass

    def validate(self, lines):
        pass

    def generate(self, text, path):
        if self.gate:
            self.gate.wait(5)
        if self.fail:
            raise ValueError("生成失敗テスト")
        wav(path, 200)
        return {"sample_rate": 16000, "seconds": .00625, "seed": 321}

    def close(self):
        pass


class AuthoringTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.folder = self.root / "20261112_180500"
        self.folder.mkdir()
        self.old = self.folder / "1_こんにちは.wav"
        wav(self.old)
        wav(self.folder / "reference.wav")
        settings = Config(model="test", reference=self.folder / "reference.wav")
        config_patch = patch("my_tts_authoring.load_config", return_value=settings)
        config_patch.start()
        self.addCleanup(config_patch.stop)
        self.original = self.old.read_bytes()
        self.original_inode = self.old.stat().st_ino
        self.data = {"model": "test", "max_seconds": 120, "reference_file": "reference.wav",
                     "lines": [{"number": 1, "text": "こんにちは", "file": self.old.name, "status": "completed", "seed": 12}]}
        self.manifest = self.folder / "manifest.json"
        self.manifest.write_text(json.dumps(self.data), encoding="utf-8")
        Backend.fail = False
        Backend.gate = None
        self.store = Store(self.root, Backend)
        self.addCleanup(self.store.close)
        self.name = self.folder.name

    def view(self):
        return self.store.view(self.name)

    def regenerate(self, text):
        self.store.edit(self.name, 1, text, self.view()["etag"], True)
        self.store.executor.shutdown(wait=True)
        return self.view()

    def test_legacy_migration_and_draft_preserve_current_audio(self):
        before = self.view()
        self.assertEqual(before["lines"][0]["generated_text"], "こんにちは")
        result = self.store.edit(self.name, 1, "全部違う台本", before["etag"])
        row = result["lines"][0]
        self.assertEqual(row["file"], self.old.name)
        self.assertEqual(row["generated_text"], "こんにちは")
        self.assertTrue(row["dirty"])
        self.assertEqual(self.old.read_bytes(), self.original)
        with self.assertRaises(Conflict):
            self.store.edit(self.name, 1, "古い端末", before["etag"])

    def test_changed_name_archives_audio_and_history(self):
        result = self.regenerate("こんばんは")
        row = result["lines"][0]
        self.assertEqual(row["file"], "1_こんばんは.mp3")
        self.assertEqual(row["generated_text"], "こんばんは")
        self.assertFalse(self.old.exists())
        archives = list((self.folder / "trash").glob("*/1_こんにちは.wav"))
        self.assertEqual(len(archives), 1)
        self.assertEqual(archives[0].read_bytes(), self.original)
        self.assertEqual(archives[0].stat().st_ino, self.original_inode)
        history = json.loads((archives[0].parent / "history.json").read_text())
        self.assertEqual(history["row"]["generated_text"], "こんにちは")
        self.assertEqual(row["seed"], 321)
        self.assertFalse(row["busy"])

    def test_same_name_regeneration_also_archives(self):
        result = self.regenerate("こんにちは")
        self.assertEqual(result["lines"][0]["status"], "completed")
        self.assertFalse(self.old.exists())
        self.assertNotEqual((self.folder / result["lines"][0]["file"]).read_bytes(), self.original)
        self.assertEqual(list((self.folder / "trash").glob("*/*.wav"))[0].read_bytes(), self.original)
        self.assertEqual(list((self.folder / "trash").glob("*/*.wav"))[0].stat().st_ino, self.original_inode)

    def test_failure_keeps_draft_old_audio_and_filename(self):
        Backend.fail = True
        row = self.regenerate("新しい台本")["lines"][0]
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["text"], "新しい台本")
        self.assertEqual(row["file"], self.old.name)
        self.assertEqual(self.old.read_bytes(), self.original)
        self.assertFalse((self.folder / "trash").exists())

    def test_transaction_failure_rolls_back_both_manifest_and_audio(self):
        real_write = self.store.write
        def fail_commit(folder, data):
            if data.get("transaction_id"):
                raise OSError("書き込み失敗")
            real_write(folder, data)
        with patch.object(self.store, "write", side_effect=fail_commit):
            result = self.regenerate("別の台本")
        self.assertEqual(result["lines"][0]["file"], self.old.name)
        self.assertEqual(self.old.read_bytes(), self.original)
        self.assertFalse((self.folder / "1_別の台本.wav").exists())
        self.assertFalse((self.folder / ".authoring-transaction.json").exists())
        self.assertEqual(self.old.stat().st_ino, self.original_inode)

    def test_failed_new_audio_placement_restores_moved_original(self):
        import os
        replace = os.replace
        def fail_new_audio(source, destination):
            if Path(source).name.startswith(".authoring-") and Path(source).suffix == ".mp3":
                raise OSError("新音声の配置に失敗")
            return replace(source, destination)
        with patch("my_tts_authoring.os.replace", side_effect=fail_new_audio):
            result = self.regenerate("新しい文章")
        self.assertEqual(result["lines"][0]["status"], "failed")
        self.assertEqual(self.old.read_bytes(), self.original)
        self.assertEqual(self.old.stat().st_ino, self.original_inode)
        self.assertFalse((self.folder / "1_新しい文章.wav").exists())

    def test_busy_line_cannot_be_edited_or_submitted_twice(self):
        Backend.gate = threading.Event()
        try:
            result = self.store.edit(self.name, 1, "生成待ち", self.view()["etag"], True)
            with self.assertRaises(Conflict):
                self.store.edit(self.name, 1, "別編集", self.view()["etag"])
        finally:
            Backend.gate.set()
            self.store.executor.shutdown(wait=True)

    def test_external_edit_invalidates_browser_version(self):
        old = self.view()
        changed = json.loads(self.manifest.read_text())
        changed["lines"][0]["text"] = "Dropbox上の別編集"
        self.manifest.write_text(json.dumps(changed))
        with self.assertRaises(Conflict):
            self.store.edit(self.name, 1, "上書き不可", old["etag"])

    def test_missing_audio_can_be_regenerated(self):
        self.old.unlink()
        self.assertFalse(self.view()["lines"][0]["audio_exists"])
        self.assertTrue(self.regenerate("こんにちは")["lines"][0]["audio_exists"])

    def test_paths_and_browser_write_origin_are_restricted(self):
        client = TestClient(create_app(self.store))
        self.assertEqual(client.get("/api/folders").json()["folders"], [self.name])
        self.assertEqual(client.get("/api/project", params={"folder": ".."}).status_code, 400)
        self.assertEqual(client.get("/api/audio", params={"folder": self.name, "number": 1}).status_code, 200)
        body = {"folder": self.name, "number": 1, "text": "変更", "etag": self.view()["etag"]}
        self.assertEqual(client.post("/api/save", json=body).status_code, 403)
        self.assertEqual(client.post("/api/save", json=body, headers={"X-TTS-Editor": "1", "Origin": "http://other.test"}).status_code, 403)
        self.assertEqual(client.post("/api/save", json=body, headers={"X-TTS-Editor": "1"}).status_code, 200)
        self.data["lines"][0]["file"] = "../../outside.wav"
        self.manifest.write_text(json.dumps(self.data))
        self.assertEqual(client.get("/api/audio", params={"folder": self.name, "number": 1}).status_code, 400)

    def add_second(self):
        # Identical text makes both destination names collide with existing sources.
        data = json.loads(self.manifest.read_text())
        data["lines"].append(dict(number=2, text="こんにちは", file="2_こんにちは.wav", status="completed", seed=99))
        wav(self.folder / "2_こんにちは.wav", 300)
        self.manifest.write_text(json.dumps(data))

    def test_append_generates_at_last_number(self):
        result = self.store.append(self.name, "追加の台本", self.view()["etag"])
        self.store.executor.shutdown(wait=True)
        result = self.view()
        self.assertEqual([r["number"] for r in result["lines"]], [1, 2])
        self.assertEqual(result["lines"][1]["file"], "2_追加の台本.mp3")
        self.assertEqual(result["lines"][1]["status"], "completed")
        self.assertEqual(self.old.read_bytes(), self.original)

    def test_append_failure_preserves_new_draft_for_retry(self):
        Backend.fail = True
        self.store.append(self.name, "追加失敗", self.view()["etag"])
        self.store.executor.shutdown(wait=True)
        row = self.view()["lines"][1]
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["text"], "追加失敗")
        self.assertFalse(row["audio_exists"])

    def test_reorder_swaps_colliding_names_without_changing_audio(self):
        self.add_second()
        first_inode = self.old.stat().st_ino
        second_inode = (self.folder / "2_こんにちは.wav").stat().st_ino
        result = self.store.reorder(self.name, [2, 1], self.view()["etag"])
        self.assertEqual([r["seed"] for r in result["lines"]], [99, 12])
        self.assertEqual(self.old.stat().st_ino, second_inode)
        self.assertEqual((self.folder / "2_こんにちは.wav").stat().st_ino, first_inode)
        self.assertFalse((self.folder / ".authoring-reorder.json").exists())

    def test_reorder_rollback_after_partial_install(self):
        import os
        self.add_second()
        before = self.manifest.read_bytes()
        original_second = (self.folder / "2_こんにちは.wav").read_bytes()
        replace = os.replace
        failed = False
        def fail_second(source, destination):
            nonlocal failed
            if not failed and Path(source).parent.name.startswith(".reorder-") and Path(destination).name == "2_こんにちは.wav":
                failed = True
                raise OSError("並べ替え途中の失敗")
            return replace(source, destination)
        with patch("my_tts_authoring.os.replace", side_effect=fail_second):
            with self.assertRaises(OSError):
                self.store.reorder(self.name, [2, 1], self.view()["etag"])
        self.assertEqual(self.old.read_bytes(), self.original)
        self.assertEqual((self.folder / "2_こんにちは.wav").read_bytes(), original_second)
        fields = lambda rows: [(r["number"], r["file"], r["text"], r["seed"]) for r in rows]
        self.assertEqual(fields(json.loads(self.manifest.read_text())["lines"]), fields(json.loads(before)["lines"]))

    def test_reorder_rejects_invalid_stale_or_busy_requests(self):
        self.add_second()
        view = self.view()
        for order in ([1, 1], [1], [1, 3]):
            with self.assertRaises(ValueError):
                self.store.reorder(self.name, order, view["etag"])
        with self.assertRaises(Conflict):
            self.store.reorder(self.name, [2, 1], "stale")
        key = (str(self.folder.resolve()), 1)
        self.store.active.add(key)
        try:
            with self.assertRaises(Conflict):
                self.store.reorder(self.name, [2, 1], view["etag"])
        finally:
            self.store.active.discard(key)

    def test_reorder_manifest_failure_restores_original_numbers_and_files(self):
        self.add_second()
        original_second = (self.folder / "2_こんにちは.wav").read_bytes()
        with patch.object(self.store, "write", side_effect=OSError("一覧保存失敗")):
            with self.assertRaises(OSError):
                self.store.reorder(self.name, [2, 1], self.view()["etag"])
        self.assertEqual(self.old.read_bytes(), self.original)
        self.assertEqual((self.folder / "2_こんにちは.wav").read_bytes(), original_second)
        self.assertEqual([r["seed"] for r in self.view()["lines"]], [12, 99])

    def test_add_only_does_not_start_generation(self):
        with patch.object(self.store.executor, "submit", side_effect=AssertionError("must not generate")):
            result = self.store.append(self.name, "まだ生成しない", self.view()["etag"], generate=False)
        row = result["lines"][-1]
        self.assertEqual(row["number"], 2)
        self.assertFalse(row["audio_exists"])
        self.assertIsNone(row["generated_text"])

    def test_delete_archives_original_and_renumbers_surviving_audio(self):
        self.add_second()
        second_inode = (self.folder / "2_こんにちは.wav").stat().st_ino
        result = self.store.delete(self.name, 1, self.view()["etag"])
        self.assertEqual(len(result["lines"]), 1)
        self.assertEqual(result["lines"][0]["number"], 1)
        self.assertEqual(result["lines"][0]["seed"], 99)
        self.assertEqual(self.old.stat().st_ino, second_inode)
        archived = list((self.folder / "trash").glob("*/*.wav"))
        self.assertEqual(len(archived), 1)
        self.assertEqual(archived[0].stat().st_ino, self.original_inode)
        self.assertFalse((self.folder / "2_こんにちは.wav").exists())

    def test_delete_last_row_and_add_to_empty_project(self):
        result = self.store.delete(self.name, 1, self.view()["etag"])
        self.assertEqual(result["lines"], [])
        self.assertFalse(self.old.exists())
        result = self.store.append(self.name, "最初から", result["etag"], generate=False)
        self.assertEqual(result["lines"][0]["number"], 1)

    def test_sort_with_deletion_commits_kept_order(self):
        self.add_second()
        data = json.loads(self.manifest.read_text())
        data["lines"].append(dict(number=3, text="三番目", file="3_三番目.wav", status="completed", seed=123))
        wav(self.folder / "3_三番目.wav", 500)
        self.manifest.write_text(json.dumps(data))
        result = self.store.reorder(self.name, [3, 1], self.view()["etag"], delete_numbers=[2])
        self.assertEqual([r["seed"] for r in result["lines"]], [123, 12])
        self.assertEqual(result["lines"][0]["file"], "1_三番目.wav")
        self.assertTrue((self.folder / "2_こんにちは.wav").exists())
        self.assertEqual(len(list((self.folder / "trash").glob("*/*.wav"))), 1)

    def test_delete_failure_restores_data_and_audio(self):
        with patch.object(self.store, "write", side_effect=OSError("削除の確定失敗")):
            with self.assertRaises(OSError):
                self.store.delete(self.name, 1, self.view()["etag"])
        self.assertEqual(len(self.view()["lines"]), 1)
        self.assertEqual(self.old.stat().st_ino, self.original_inode)

    def test_repeated_same_name_deletions_never_overwrite_trash(self):
        from datetime import datetime, timezone
        with patch("my_tts_authoring.datetime") as clock:
            clock.now.return_value = datetime(2026, 11, 13, tzinfo=timezone.utc)
            empty = self.store.delete(self.name, 1, self.view()["etag"])
            row = self.store.append(self.name, "こんにちは", empty["etag"], generate=False)
            added = self.folder / row["lines"][0]["file"]
            wav(added, 400)
            second_inode = added.stat().st_ino
            self.store.delete(self.name, 1, row["etag"])
        archived = [p for p in (self.folder / "trash").glob("*/*") if p.suffix in {".wav", ".mp3"}]
        self.assertEqual(len(archived), 2)
        self.assertEqual({p.stat().st_ino for p in archived}, {self.original_inode, second_inode})

    def make_preview(self, text="試聴して選びます"):
        self.store.new_preview(self.name, text, self.view()["etag"])
        self.store.executor.shutdown(wait=True)
        return self.view()

    def test_preview_is_written_without_adding_a_list_row(self):
        result = self.make_preview()
        self.assertEqual(len(result["lines"]), 1)
        preview = result["preview"]
        self.assertEqual(preview["status"], "completed")
        self.assertTrue((self.folder / preview["file"]).is_file())
        client = TestClient(create_app(self.store))
        self.assertEqual(client.get("/api/preview/audio", params={"folder": self.name, "id": preview["id"]}).status_code, 200)
        downloaded = client.get("/api/preview/audio", params={"folder": self.name, "id": preview["id"], "download": "true"})
        self.assertEqual(downloaded.status_code, 200)
        self.assertIn("attachment", downloaded.headers["content-disposition"])
        self.assertIn(".mp3", downloaded.headers["content-disposition"])
        self.assertEqual(downloaded.content, (self.folder / preview["file"]).read_bytes())
        self.assertEqual(self.view()["preview"]["id"], preview["id"])

    def test_accept_preview_moves_existing_audio_without_regeneration(self):
        result = self.make_preview()
        preview = result["preview"]
        source = self.folder / preview["file"]
        inode = source.stat().st_ino
        result = self.store.finish_preview(self.name, preview["id"], result["etag"], True)
        self.assertNotIn("preview", result)
        self.assertEqual(len(result["lines"]), 2)
        row = result["lines"][-1]
        self.assertEqual(row["number"], 2)
        self.assertEqual(row["generated_text"], preview["text"])
        self.assertEqual((self.folder / row["file"]).stat().st_ino, inode)
        self.assertFalse(source.exists())

    def test_discard_preview_moves_audio_to_trash_without_list_changes(self):
        result = self.make_preview()
        preview = result["preview"]
        source = self.folder / preview["file"]
        inode = source.stat().st_ino
        result = self.store.finish_preview(self.name, preview["id"], result["etag"], False)
        self.assertNotIn("preview", result)
        self.assertEqual(len(result["lines"]), 1)
        self.assertFalse(source.exists())
        self.assertEqual(list((self.folder / "trash").glob("*/audio.mp3"))[0].stat().st_ino, inode)

    def test_preview_commit_failure_restores_preview_and_file(self):
        result = self.make_preview()
        preview = result["preview"]
        with patch.object(self.store, "write", side_effect=OSError("保存失敗")):
            with self.assertRaises(OSError):
                self.store.finish_preview(self.name, preview["id"], result["etag"], True)
        result = self.view()
        self.assertEqual(len(result["lines"]), 1)
        self.assertTrue((self.folder / result["preview"]["file"]).exists())

    def test_failed_preview_can_be_discarded(self):
        Backend.fail = True
        result = self.make_preview()
        preview = result["preview"]
        self.assertEqual(preview["status"], "failed")
        with self.assertRaises(ValueError):
            self.store.finish_preview(self.name, preview["id"], result["etag"], True)
        result = self.store.finish_preview(self.name, preview["id"], result["etag"], False)
        self.assertNotIn("preview", result)

    def test_preview_rejects_stale_actions_and_duplicate_generation(self):
        result = self.make_preview()
        with self.assertRaises(Conflict):
            self.store.new_preview(self.name, "別の台本", result["etag"])
        with self.assertRaises(Conflict):
            self.store.finish_preview(self.name, result["preview"]["id"], "stale", False)


if __name__ == "__main__":
    unittest.main()
