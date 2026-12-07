#!/usr/bin/env python3
"""Local/LAN script editor. Start with .venv/bin/python my_tts_authoring.py."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from fractions import Fraction
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import socket
import tempfile
import threading
import time

if os.name == "nt":
    import msvcrt
else:
    import fcntl

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel
import uvicorn

from my_tts_batch import Config, IrodoriBackend, ROOT, ScriptLine, _write_json, parse_script, run_directory, load_config


class Conflict(ValueError):
    pass


def valid_text(text):
    if not isinstance(text, str) or not text.strip() or "\n" in text or "\r" in text:
        raise ValueError("台本は空白だけにせず、改行なしで入力してください。")
    return text


def srt_timestamp(milliseconds):
    seconds, milliseconds = divmod(milliseconds, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{milliseconds:03d}"


class Store:
    def __init__(self, root: Path, backend_factory=IrodoriBackend):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.guard = threading.RLock()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tts")
        self.active = set()
        self.backend_factory = backend_factory
        self.backend = None
        self.backend_config = None

    def folder(self, name):
        path = (self.root / name).resolve()
        if not path.is_relative_to(self.root) or not path.is_dir():
            raise ValueError("許可された出力フォルダを指定してください。")
        return path

    def asset(self, folder, name):
        if not isinstance(name, str) or Path(name).is_absolute():
            raise ValueError("音声の相対パスが不正です。")
        path = (folder / name).resolve()
        if not path.is_relative_to(folder) or path == folder:
            raise ValueError("フォルダ外のファイルは使用できません。")
        return path

    @contextmanager
    def locked(self, folder):
        with self.guard:
            with (folder / ".authoring.lock").open("a+b") as lock:
                if os.name == "nt":
                    # Lock the first byte, including when the file is empty.
                    # LK_LOCK has a ten-retry limit; use an explicit wait instead.
                    while True:
                        lock.seek(0)
                        try:
                            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                            break
                        except OSError as exc:
                            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                                raise
                            time.sleep(.1)
                else:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    if os.name == "nt":
                        lock.seek(0)
                        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(lock, fcntl.LOCK_UN)

    def folders(self):
        return sorted([p.parent.relative_to(self.root).as_posix()
                       for p in self.root.glob("*/manifest.json") if p.parent.resolve().is_relative_to(self.root)], reverse=True)

    def recover(self, folder):
        self.recover_reorder(folder)
        journal = folder / ".authoring-preview-transaction.json"
        if journal.exists():
            tx = json.loads(journal.read_text(encoding="utf-8"))
            current = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
            if current.get("transaction_id") != tx["id"]:
                source, destination = self.asset(folder, tx["source"]), self.asset(folder, tx["destination"])
                if destination.exists() and not source.exists():
                    os.replace(destination, source)
                _write_json(folder / "manifest.json", tx["manifest"])
            journal.unlink()
        journal = folder / ".authoring-transaction.json"
        if not journal.exists():
            return
        tx = json.loads(journal.read_text(encoding="utf-8"))
        # A committed manifest is the transaction's commit marker.
        current = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        if current.get("transaction_id") != tx["id"]:
            old = self.asset(folder, tx["old_file"])
            new = self.asset(folder, tx["new_file"])
            backup = self.asset(folder, tx["backup"])
            if tx["had_old"] and backup.exists():
                if tx.get("archive_method") == "move":
                    os.replace(backup, old)
                else:
                    shutil.copy2(backup, old)
            elif not tx["had_old"]:
                old.unlink(missing_ok=True)
            if new != old:
                new.unlink(missing_ok=True)
            _write_json(folder / "manifest.json", tx["manifest"])
        journal.unlink()

    def recover_reorder(self, folder):
        journal = folder / ".authoring-reorder.json"
        if not journal.exists():
            return
        tx = json.loads(journal.read_text(encoding="utf-8"))
        current = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        entries = tx["entries"]
        if current.get("transaction_id") != tx["id"]:
            if tx["phase"] == "installing":
                for entry in entries:
                    stage = self.asset(folder, entry["stage"])
                    new = self.asset(folder, entry["new"])
                    if entry["exists"] and not stage.exists() and new.exists():
                        os.replace(new, stage)
                tx["phase"] = "rolling_back"
                _write_json(journal, tx)
            for entry in entries:
                stage = self.asset(folder, entry["stage"])
                if stage.exists():
                    os.replace(stage, self.asset(folder, entry["old"]))
            _write_json(folder / "manifest.json", tx["manifest"])
        stage_dir = self.asset(folder, tx["stage_dir"])
        if stage_dir.exists():
            stage_dir.rmdir()
        journal.unlink()

    def read(self, folder):
        self.recover(folder)
        raw = (folder / "manifest.json").read_bytes()
        data = json.loads(raw)
        lines = data.get("lines")
        if not isinstance(lines, list):
            raise ValueError("一覧データの台本リストが不正です。")
        numbers = set()
        for row in lines:
            number = row.get("number")
            if not isinstance(number, int) or number < 1 or number in numbers:
                raise ValueError("一覧データの通し番号が不正です。")
            numbers.add(number)
            if not isinstance(row.get("text"), str):
                raise ValueError("一覧データの台本が不正です。")
            self.asset(folder, row.get("file"))
            row.setdefault("generated_text", row["text"] if row.get("status") == "completed" else None)
            row.setdefault("revision", 0)
            if row.get("status") in ("queued", "generating") and (str(folder), number) not in self.active:
                row["status"] = "failed"
                row["error"] = "前回の生成が中断されました。再生成できます。"
        data.setdefault("revision", 0)
        preview = data.get("preview")
        if preview:
            self.asset(folder, preview["file"])
            if preview["status"] in ("queued", "generating") and (str(folder), "preview:" + preview["id"]) not in self.active:
                preview["status"] = "failed"
                preview["error"] = "生成が中断されました。削除してやり直してください。"
        data["schema_version"] = 2
        return data, hashlib.sha256(raw).hexdigest()

    def write(self, folder, data):
        data["revision"] += 1
        data["updated_at"] = datetime.now(timezone.utc).isoformat()
        _write_json(folder / "manifest.json", data)

    def view(self, name):
        folder = self.folder(name)
        with self.locked(folder):
            data, version = self.read(folder)
            data = deepcopy(data)
            data["etag"] = version
            data["folder"] = name
            if data.get("preview"):
                data["preview"]["audio_exists"] = self.asset(folder, data["preview"]["file"]).is_file()
                data["preview"]["busy"] = (str(folder), "preview:" + data["preview"]["id"]) in self.active
            for row in data["lines"]:
                row["audio_exists"] = self.asset(folder, row["file"]).is_file()
                row["dirty"] = row["text"] != row["generated_text"]
                row["busy"] = (str(folder), row["number"]) in self.active
            data["lines"].sort(key=lambda row: row["number"])
            return data

    def row(self, data, number):
        for row in data["lines"]:
            if row["number"] == number:
                return row
        raise ValueError("台本の行が見つかりません。")

    def edit(self, name, number, text, version, regenerate=False):
        valid_text(text)
        folder = self.folder(name)
        key = (str(folder), number)
        with self.locked(folder):
            data, current = self.read(folder)
            if version != current:
                raise Conflict("別の端末または処理で更新されました。再読み込みして確認してください。")
            row = self.row(data, number)
            if key in self.active:
                raise Conflict("この行は待機中または生成中です。")
            row["text"] = text
            row["revision"] += 1
            row.pop("error", None)
            row["status"] = "queued" if regenerate else ("edited" if text != row["generated_text"] else "completed")
            self.write(folder, data)
            if regenerate:
                self.active.add(key)
                self.executor.submit(self.generate, name, number, text, row["revision"])
        return self.view(name)

    def config(self, folder, data):
        maximum = float(data.get("max_seconds", 120))
        if not math.isfinite(maximum) or maximum < .5:
            raise ValueError("max_seconds が不正です。")
        settings = load_config(ROOT / "my_tts.md")
        return replace(settings, model=data["model"], max_seconds=maximum)

    def export_srt(self, name, version, save=False):
        import soundfile as sf

        folder = self.folder(name)
        with self.locked(folder):
            data, current = self.read(folder)
            if version != current:
                raise Conflict("一覧が更新されました。再読み込みしてからSRTを書き出してください。")
            if any(key[0] == str(folder) for key in self.active):
                raise Conflict("音声の生成が完了してからSRTを書き出してください。")
            rows = sorted(data["lines"], key=lambda row: row["number"])
            if not rows:
                raise ValueError("台本がありません。")
            elapsed = Fraction(0)
            cues = []
            for index, row in enumerate(rows, 1):
                file = self.asset(folder, row["file"])
                if not file.is_file():
                    raise ValueError(f"{row['number']}番の音声がありません。生成してからSRTを書き出してください。")
                try:
                    info = sf.info(file)
                except (OSError, RuntimeError) as exc:
                    raise ValueError(f"{row['number']}番の音声の尺を取得できません。") from exc
                if info.frames <= 0 or info.samplerate <= 0:
                    raise ValueError(f"{row['number']}番の音声が空です。")
                start = round(elapsed * 1000)
                elapsed += Fraction(info.frames, info.samplerate)
                end = round(elapsed * 1000)
                if end <= start:
                    raise ValueError(f"{row['number']}番の音声が短すぎるためSRTにできません。")
                cues.append(f"{index}\n{srt_timestamp(start)} --> {srt_timestamp(end)}\n{row['text']}\n")
            content = "\n".join(cues) + "\n"
            if save:
                target = folder / "subtitle.srt"
                if target.is_symlink():
                    raise ValueError("subtitle.srtがシンボリックリンクのため書き出せません。")
                fd, temporary = tempfile.mkstemp(prefix=".subtitle-", suffix=".srt", dir=folder)
                try:
                    with os.fdopen(fd, "wb") as stream:
                        stream.write(content.encode("utf-8-sig"))
                    os.replace(temporary, target)
                finally:
                    Path(temporary).unlink(missing_ok=True)
            return content

    def get_backend(self, config):
        if self.backend is None or self.backend_config != config:
            if self.backend is not None:
                self.backend.close()
                self.backend = None
            self.backend = self.backend_factory(config, "auto")
            self.backend_config = config
        return self.backend

    def new_preview(self, name, text, version):
        valid_text(text)
        folder = self.folder(name)
        with self.locked(folder):
            data, current = self.read(folder)
            if version != current:
                raise Conflict("データが更新されました。再読み込みしてください。")
            if data.get("preview"):
                raise Conflict("生成済み音声を追加または削除してから、新規生成してください。")
            ident = os.urandom(12).hex()
            directory = folder / ".previews" / ident
            directory.mkdir(parents=True)
            data["preview"] = dict(id=ident, text=text, file=(directory / "audio.mp3").relative_to(folder).as_posix(), status="queued")
            self.write(folder, data)
            self.active.add((str(folder), "preview:" + ident))
            self.executor.submit(self.generate_preview, name, ident)
        return self.view(name)

    def generate_preview(self, name, ident):
        folder = self.folder(name)
        key = (str(folder), "preview:" + ident)
        temporary = None
        try:
            with self.locked(folder):
                data, _ = self.read(folder)
                preview = data["preview"]
                preview["status"] = "generating"
                self.write(folder, data)
                config = self.config(folder, data)
                text = preview["text"]
            backend = self.get_backend(config)
            backend.validate(parse_script(text))
            fd, tmp = tempfile.mkstemp(prefix=".audio-", suffix=Path(preview["file"]).suffix, dir=self.asset(folder, preview["file"]).parent)
            os.close(fd)
            temporary = Path(tmp)
            metadata = backend.generate(text, temporary)
            if temporary.stat().st_size <= 44:
                raise ValueError("生成された音声が空です。")
            with self.locked(folder):
                data, _ = self.read(folder)
                preview = data.get("preview")
                if not preview or preview["id"] != ident or preview["text"] != text or self.config(folder, data) != config:
                    raise Conflict("生成中にデータが変更されました。")
                os.replace(temporary, self.asset(folder, preview["file"]))
                preview.update(metadata)
                preview.update(status="completed", generated_at=datetime.now(timezone.utc).isoformat())
                self.write(folder, data)
        except Exception as exc:
            with self.locked(folder):
                data, _ = self.read(folder)
                if data.get("preview", {}).get("id") == ident:
                    data["preview"].update(status="failed", error=str(exc))
                    self.write(folder, data)
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)
            with self.guard:
                self.active.discard(key)

    def finish_preview(self, name, ident, version, accept):
        folder = self.folder(name)
        with self.locked(folder):
            data, current = self.read(folder)
            if current != version:
                raise Conflict("データが更新されました。再読み込みしてください。")
            preview = data.get("preview")
            if not preview or preview["id"] != ident:
                raise Conflict("生成済み音声が更新されました。")
            if (str(folder), "preview:" + ident) in self.active:
                raise Conflict("生成が終わるまでお待ちください。")
            source = self.asset(folder, preview["file"])
            before = deepcopy(data)
            if accept:
                if preview["status"] != "completed" or not source.is_file():
                    raise ValueError("生成完了した音声を追加してください。")
                number = max((r["number"] for r in data["lines"]), default=0) + 1
                filename = f"{number}_" + Path(parse_script(preview["text"])[0].filename.split("_", 1)[1]).with_suffix(source.suffix).name
                destination = self.asset(folder, filename)
                if destination.exists():
                    raise Conflict("追加先のファイルが既に存在します。")
                row = deepcopy(preview)
                row.pop("id")
                row.update(number=number, source_line=number, file=filename, revision=0, generated_text=preview["text"])
                data["lines"].append(row)
            else:
                archive = run_directory(folder / "trash", datetime.now(timezone.utc), create=True)
                destination = archive / ("audio" + source.suffix)
                _write_json(archive / "history.json", dict(action="discard_preview", preview=preview))
            ident_tx = os.urandom(12).hex()
            journal = folder / ".authoring-preview-transaction.json"
            _write_json(journal, dict(id=ident_tx, source=preview["file"], destination=destination.relative_to(folder).as_posix(), manifest=before))
            try:
                if source.exists():
                    os.replace(source, destination)
                data.pop("preview")
                data["transaction_id"] = ident_tx
                self.write(folder, data)
                journal.unlink()
            except BaseException:
                self.recover(folder)
                raise
        return self.view(name)

    def append(self, name, text, version, generate=True):
        valid_text(text)
        folder = self.folder(name)
        with self.locked(folder):
            data, current = self.read(folder)
            if current != version:
                raise Conflict("データが更新されました。再読み込みしてください。")
            number = max((row["number"] for row in data["lines"]), default=0) + 1
            filename = f"{number}_" + parse_script(text)[0].filename.split("_", 1)[1]
            if self.asset(folder, filename).exists():
                raise Conflict("追加先の音声ファイルが既に存在します。")
            row = dict(number=number, source_line=number, text=text, generated_text=None,
                       file=filename, revision=0, status="queued" if generate else "edited")
            data["lines"].append(row)
            self.write(folder, data)
            if generate:
                self.active.add((str(folder), number))
                self.executor.submit(self.generate, name, number, text, 0)
        return self.view(name)

    def reorder(self, name, order, version, delete_numbers=None):
        folder = self.folder(name)
        with self.locked(folder):
            data, current = self.read(folder)
            if current != version:
                raise Conflict("データが更新されました。並べ替えをやり直してください。")
            if any(key[0] == str(folder) for key in self.active):
                raise Conflict("生成がすべて終了してから並べ替えてください。")
            existing = {row["number"]: row for row in data["lines"]}
            deleted = set(delete_numbers or [])
            if not deleted.issubset(existing) or deleted & set(order):
                raise ValueError("削除する行の指定が不正です。")
            if len(order) != len(existing) - len(deleted) or set(order) != set(existing) - deleted:
                raise ValueError("すべての行を重複なしで指定してください。")
            before = deepcopy(data)
            txid = os.urandom(12).hex()
            stage_dir = folder / (".reorder-" + txid)
            entries, rows = [], []
            old_files = {self.asset(folder, row["file"]) for row in data["lines"]}
            for number, old_number in enumerate(order, 1):
                row = deepcopy(existing[old_number])
                old = self.asset(folder, row["file"])
                filename = f"{number}_" + Path(row["file"]).name.split("_", 1)[1]
                new = self.asset(folder, filename)
                if new.exists() and new not in old_files:
                    raise Conflict("並べ替え先に一覧外のファイルが存在します。")
                entries.append(dict(old=row["file"], new=filename,
                    stage=(stage_dir / f"{number}.wav").relative_to(folder).as_posix(), exists=old.exists()))
                row.update(number=number, file=filename, revision=row["revision"] + 1)
                rows.append(row)
            if deleted:
                archive = run_directory(folder / "trash", datetime.now(timezone.utc), create=True)
                deleted_rows = [deepcopy(existing[n]) for n in sorted(deleted)]
                _write_json(archive / "history.json", {
                    "action": "delete", "archived_at": datetime.now(timezone.utc).isoformat(),
                    "rows": deleted_rows, "status": "prepared", "transaction_id": txid,
                })
                for old_number in sorted(deleted):
                    row = existing[old_number]
                    old = self.asset(folder, row["file"])
                    destination = archive / old.name
                    # The archive directory is unique, so even repeated deletions never overwrite history.
                    entries.append(dict(old=row["file"], new=destination.relative_to(folder).as_posix(),
                        stage=(stage_dir / f"deleted-{old_number}.wav").relative_to(folder).as_posix(), exists=old.exists()))
            stage_dir.mkdir()
            journal = folder / ".authoring-reorder.json"
            tx = dict(id=txid, phase="staging", entries=entries, manifest=before,
                      stage_dir=stage_dir.relative_to(folder).as_posix())
            try:
                _write_json(journal, tx)
                for entry in entries:
                    if entry["exists"]:
                        os.replace(self.asset(folder, entry["old"]), self.asset(folder, entry["stage"]))
                tx["phase"] = "installing"
                _write_json(journal, tx)
                for entry in entries:
                    if entry["exists"]:
                        os.replace(self.asset(folder, entry["stage"]), self.asset(folder, entry["new"]))
                data["lines"] = rows
                data["transaction_id"] = txid
                self.write(folder, data)
                if deleted:
                    history_path = archive / "history.json"
                    history = json.loads(history_path.read_text(encoding="utf-8"))
                    history["status"] = "completed"
                    _write_json(history_path, history)
                stage_dir.rmdir()
                journal.unlink()
            except BaseException:
                if journal.exists():
                    self.recover_reorder(folder)
                elif stage_dir.exists():
                    stage_dir.rmdir()
                raise
        return self.view(name)

    def delete(self, name, number, version):
        data = self.view(name)
        self.row(data, number)
        return self.reorder(name, [r["number"] for r in data["lines"] if r["number"] != number],
                            version, delete_numbers=[number])

    def generate(self, name, number, text, revision):
        folder = self.folder(name)
        key = (str(folder), number)
        temporary = None
        try:
            with self.locked(folder):
                data, _ = self.read(folder)
                row = self.row(data, number)
                row["status"] = "generating"
                self.write(folder, data)
                config = self.config(folder, data)
                original_row = deepcopy(row)
            self.get_backend(config)
            filename = f"{number}_" + parse_script(text)[0].filename.split("_", 1)[1]
            self.backend.validate([ScriptLine(number, number, text, filename)])
            fd, name_tmp = tempfile.mkstemp(prefix=".authoring-", suffix=".mp3", dir=folder)
            os.close(fd)
            temporary = Path(name_tmp)
            metadata = self.backend.generate(text, temporary)
            if temporary.stat().st_size <= 44:
                raise ValueError("生成された音声が空です。")
            with self.locked(folder):
                data, _ = self.read(folder)
                row = self.row(data, number)
                if row != original_row or self.config(folder, data) != config:
                    raise Conflict("生成中に台本が変更されたため置き換えを中止しました。")
                self.commit(folder, data, row, filename, temporary, metadata)
        except Exception as exc:
            with self.locked(folder):
                self.recover(folder)
                data, _ = self.read(folder)
                row = self.row(data, number)
                row["status"] = "failed"
                row["error"] = str(exc)
                self.write(folder, data)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            with self.guard:
                self.active.discard(key)

    def commit(self, folder, data, row, filename, temporary, metadata):
        old = self.asset(folder, row["file"])
        new = self.asset(folder, filename)
        if new != old and new.exists():
            raise Conflict("新しいファイル名の音声が既に存在するため置き換えません。")
        archive = run_directory(folder / "trash", datetime.now(timezone.utc), create=True)
        backup = archive / old.name
        before = deepcopy(data)
        had_old = old.exists()
        history = {"archived_at": datetime.now(timezone.utc).isoformat(), "row": deepcopy(row)}
        _write_json(archive / "history.json", history)
        txid = os.urandom(12).hex()
        journal = folder / ".authoring-transaction.json"
        _write_json(journal, {"id": txid, "old_file": row["file"], "new_file": filename,
                             "backup": backup.relative_to(folder).as_posix(),
                             "had_old": had_old, "archive_method": "move", "manifest": before})
        try:
            if had_old:
                os.replace(old, backup)
            os.replace(temporary, new)
            row.update(metadata)
            row.update(file=filename, generated_text=row["text"], status="completed",
                       generated_at=datetime.now(timezone.utc).isoformat())
            row.pop("error", None)
            data["transaction_id"] = txid
            self.write(folder, data)
            journal.unlink()
        except BaseException:
            self.recover(folder)
            raise

    def close(self):
        self.executor.shutdown(wait=True)
        if self.backend is not None:
            self.backend.close()


class Edit(BaseModel):
    folder: str
    number: int
    text: str
    etag: str


class Append(BaseModel):
    folder: str
    text: str
    etag: str
    generate: bool = True


class Reorder(BaseModel):
    folder: str
    order: list[int]
    etag: str
    delete_numbers: list[int] = []


class Delete(BaseModel):
    folder: str
    number: int
    etag: str


class PreviewAction(BaseModel):
    folder: str
    id: str
    etag: str


class ExportSRT(BaseModel):
    folder: str
    etag: str


def create_app(store, initial=None):
    app = FastAPI(title="音声確認・編集", docs_url=None, redoc_url=None)

    @app.get("/api/health")
    def health():
        return {"app": "my_tts_authoring", "project_root": str(ROOT.resolve()), "pid": os.getpid()}

    @app.middleware("http")
    async def local_requests(request: Request, call_next):
        # Browser writes must originate from this app, not an unrelated website.
        if request.method == "POST":
            from urllib.parse import urlsplit
            origin = request.headers.get("origin")
            if origin and urlsplit(origin).netloc != request.headers.get("host"):
                return HTMLResponse("別サイトからの操作は受け付けません。", status_code=403)
            if request.headers.get("x-tts-editor") != "1":
                return HTMLResponse("操作ヘッダーがありません。", status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": str(exc)}, status_code=409 if isinstance(exc, Conflict) else 400)

    @app.get("/", response_class=HTMLResponse)
    def index():
        return (ROOT / "authoring_ui.html").read_text(encoding="utf-8")

    @app.get("/authoring.js")
    def javascript():
        return FileResponse(ROOT / "authoring_ui.js", media_type="application/javascript")

    @app.get("/api/folders")
    def folders():
        return {"folders": store.folders(), "initial": initial}

    @app.get("/api/project")
    def project(folder: str):
        try:
            return store.view(folder)
        except (FileNotFoundError, json.JSONDecodeError) as exc:
            raise HTTPException(400, "一覧データが見つからないか、形式が不正です。") from exc

    @app.get("/api/export/srt")
    def export_srt(folder: str, etag: str):
        from urllib.parse import quote
        content = store.export_srt(folder, etag)
        filename = "subtitle.srt"
        return Response(content.encode("utf-8-sig"), media_type="application/x-subrip",
                        headers={"Content-Disposition": f"attachment; filename=\"subtitles.srt\"; filename*=UTF-8''{quote(filename)}"})

    @app.post("/api/export/srt")
    def save_srt(body: ExportSRT):
        store.export_srt(body.folder, body.etag, save=True)
        return {"folder": body.folder, "file": "subtitle.srt"}

    @app.post("/api/save")
    def save(body: Edit):
        return store.edit(body.folder, body.number, body.text, body.etag)

    @app.post("/api/regenerate")
    def regenerate(body: Edit):
        return store.edit(body.folder, body.number, body.text, body.etag, regenerate=True)

    @app.post("/api/append")
    def append(body: Append):
        return store.append(body.folder, body.text, body.etag, generate=body.generate)

    @app.post("/api/preview/generate")
    def preview_generate(body: Append):
        return store.new_preview(body.folder, body.text, body.etag)

    @app.post("/api/preview/accept")
    def preview_accept(body: PreviewAction):
        return store.finish_preview(body.folder, body.id, body.etag, True)

    @app.post("/api/preview/discard")
    def preview_discard(body: PreviewAction):
        return store.finish_preview(body.folder, body.id, body.etag, False)

    @app.get("/api/preview/audio")
    def preview_audio(folder: str, id: str, download: bool = False):
        directory = store.folder(folder)
        with store.locked(directory):
            data, _ = store.read(directory)
            preview = data.get("preview")
            if not preview or preview["id"] != id:
                raise HTTPException(404, "試聴音声がありません。")
            path = store.asset(directory, preview["file"])
            if not path.is_file():
                raise HTTPException(404, "音声はまだ生成されていません。")
            filename = Path(parse_script(preview["text"])[0].filename.split("_", 1)[1]).with_suffix(path.suffix).name if download else None
            return FileResponse(path, media_type="audio/mpeg" if path.suffix.lower() == ".mp3" else "audio/wav", filename=filename)

    @app.post("/api/reorder")
    def reorder(body: Reorder):
        return store.reorder(body.folder, body.order, body.etag, body.delete_numbers)

    @app.post("/api/delete")
    def delete(body: Delete):
        return store.delete(body.folder, body.number, body.etag)

    @app.get("/api/audio")
    def audio(folder: str, number: int):
        path = store.folder(folder)
        with store.locked(path):
            data, _ = store.read(path)
            file = store.asset(path, store.row(data, number)["file"])
            if not file.is_file() or file.suffix.lower() not in {".wav", ".mp3"}:
                raise HTTPException(404, "音声がありません。")
            return FileResponse(file, media_type="audio/mpeg" if file.suffix.lower() == ".mp3" else "audio/wav")

    return app


def main():
    parser = argparse.ArgumentParser(description="家庭内LAN向け音声確認・編集ツール")
    parser.add_argument("--folder", type=Path, help="最初に開く生成済みフォルダ")
    parser.add_argument("--output-root", type=Path, default=ROOT / "output")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=7862)
    args = parser.parse_args()
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    store = Store(args.output_root)
    initial = None
    if args.folder:
        path = args.folder.resolve()
        if not path.is_relative_to(store.root):
            parser.error("--folder は --output-root 内を指定してください。")
        initial = path.relative_to(store.root).as_posix()
        store.view(initial)
    print(f"このPC: http://localhost:{args.port}", flush=True)
    # UDP connect determines the local interface without sending an application packet.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 80))
            print(f"家庭内LAN: http://{sock.getsockname()[0]}:{args.port}", flush=True)
    except OSError:
        print("家庭内LAN: このPCのLAN内IPアドレスで接続してください。", flush=True)
    watcher_done = threading.Event()
    stop_file = ROOT / ".my_tts" / f"authoring-stop-{os.getpid()}.request"
    try:
        if os.name == "nt":
            stop_file.parent.mkdir(exist_ok=True)
            stop_file.unlink(missing_ok=True)
            server = uvicorn.Server(uvicorn.Config(create_app(store, initial), host=args.host, port=args.port))

            def watch_stop():
                while not watcher_done.wait(.2):
                    if stop_file.exists():
                        server.should_exit = True
                        return

            watcher = threading.Thread(target=watch_stop, name="server-stop", daemon=True)
            watcher.start()
            server.run()
        else:
            uvicorn.run(create_app(store, initial), host=args.host, port=args.port)
    finally:
        watcher_done.set()
        if os.name == "nt":
            stop_file.unlink(missing_ok=True)
        store.close()


if __name__ == "__main__":
    main()
