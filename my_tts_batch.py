#!/usr/bin/env python3
"""Generate one MP3 per script line using the configuration in my_tts.md."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import importlib.metadata
import json
import math
import os
from pathlib import Path
import platform
import re
import sys
import tempfile
import threading
import time
from typing import Callable


ROOT = Path(__file__).resolve().parent
DEFAULT_MODEL = "Aratako/Irodori-TTS-v4.1-Small"
DEFAULT_MAX_SECONDS = 120.0
DEFAULT_MP3_BITRATE_KBPS = 320
DEFAULT_BATCH_SIZE = 2
MP3_BITRATES = {32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320}


def format_duration(seconds):
    seconds = max(0, int(seconds))
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"


class BatchProgress:
    """Append flushed snapshots without depending on terminal cursor controls."""

    def __init__(self, total, interval=5, clock=time.monotonic, emit=None):
        self.total = total
        self.interval = interval
        self.clock = clock
        self.emit = emit or (lambda message: print(message, flush=True))
        self.started = clock()
        self.completed = 0
        self.generation_seconds = 0
        self.current_started = None
        self.phase = "モデル準備中"
        self.finished_status = None
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._heartbeat, name="tts-progress", daemon=True)

    def report(self):
        with self.lock:
            now = self.clock()
            remaining = "計算中"
            if self.finished_status in {"failed", "interrupted"}:
                remaining = "—"
            elif self.completed == self.total:
                remaining = "00:00"
            elif self.completed and self.current_started is not None:
                estimate = self.generation_seconds / self.completed * (self.total - self.completed)
                estimate -= now - self.current_started
                remaining = "約" + format_duration(estimate) if estimate > 0 else "再計算中"
            self.emit(f"[進捗] 経過 {format_duration(now - self.started)}｜完了 {self.completed}/{self.total}"
                      f"｜{self.phase}｜残り目安 {remaining}")

    def start(self):
        self.report()
        self.thread.start()

    def _heartbeat(self):
        while not self.stop_event.wait(self.interval):
            self.report()

    def set_phase(self, phase):
        with self.lock:
            self.phase = phase
            self.report()

    def begin_line(self, number):
        with self.lock:
            self.phase = f"現在 {number}行目を生成中"
            self.current_started = self.clock()
            self.report()

    def begin_lines(self, numbers):
        self.begin_line(numbers[0])
        if len(numbers) > 1:
            self.set_phase(f"現在 {numbers[0]}〜{numbers[-1]}行目をまとめて生成中（{len(numbers)}行）")

    def complete_line(self):
        with self.lock:
            self.generation_seconds += self.clock() - self.current_started
            self.completed += 1
            self.current_started = self.clock()
            self.phase = "次の行を準備中" if self.completed < self.total else "生成完了・終了処理中"
            self.report()

    def close(self, status):
        self.stop_event.set()
        if self.thread.ident is not None:
            self.thread.join()
        self.finished_status = status
        self.set_phase({"completed": "完了", "interrupted": "中断", "failed": "失敗"}.get(status, "終了"))


@dataclass(frozen=True)
class Config:
    model: str
    reference: Path | None
    max_seconds: float = DEFAULT_MAX_SECONDS
    mp3_bitrate_kbps: int = DEFAULT_MP3_BITRATE_KBPS
    batch_size: int = DEFAULT_BATCH_SIZE
    model_precision: str = "fp16"
    trim_leading_silence: bool = True
    silence_threshold_db: float = -50.0
    leading_padding_ms: int = 120


@dataclass(frozen=True)
class ScriptLine:
    number: int
    source_line: int
    text: str
    filename: str


def load_config(path: Path) -> Config:
    """Read scalar settings; reject typos, duplicates, and invalid duration limits."""
    values = {}
    in_config = False
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if re.fullmatch(r"\s*#{1,6}\s*config\s*", line, re.IGNORECASE):
            if in_config:
                raise ValueError("config セクションが重複しています。")
            in_config = True
            continue
        if not in_config:
            continue
        if re.match(r"\s*#", line):
            break
        raw = line.strip()
        if not raw or raw.startswith("```"):
            continue
        key, separator, value = raw.partition(":")
        key, value = key.strip(), value.strip()
        if not separator or key not in {"model", "reference", "max_seconds", "mp3_bitrate_kbps", "batch_size", "model_precision", "trim_leading_silence", "silence_threshold_db", "leading_padding_ms"} or key in values:
            raise ValueError(f"config の項目が不正です: {line}")
        if value.startswith(('"', "'")):
            if len(value) < 2 or value[-1] != value[0]:
                raise ValueError(f"config の引用符が閉じられていません: {line}")
            value = value[1:-1]
        if not value:
            raise ValueError(f"config の {key} が空です。")
        values[key] = value
    if not {"model", "reference"}.issubset(values):
        raise ValueError("my_tts.md の config に model と reference が必要です。")
    try:
        max_seconds = float(values.get("max_seconds", DEFAULT_MAX_SECONDS))
    except ValueError as exc:
        raise ValueError("config の max_seconds は0.5以上の有限な秒数を指定してください。") from exc
    if not math.isfinite(max_seconds) or max_seconds < 0.5:
        raise ValueError("config の max_seconds は0.5以上の有限な秒数を指定してください。")
    reference = Path(values["reference"]).expanduser()
    if not reference.is_absolute():
        reference = path.resolve().parent / reference
    if reference.exists() and not reference.is_file():
        raise ValueError(f"参照音声はファイルを指定してください: {reference}")
    reference = reference.resolve() if reference.is_file() else None
    model = DEFAULT_MODEL if values["model"] == "default" else values["model"]
    bitrate = validate_mp3_bitrate(values.get("mp3_bitrate_kbps", DEFAULT_MP3_BITRATE_KBPS))
    size = values.get("batch_size", DEFAULT_BATCH_SIZE)
    if str(size) not in {"1", "2", "3", "4"}:
        raise ValueError("batch_size は1〜4の整数を指定してください。")
    precision = values.get("model_precision", "fp16")
    if precision not in {"fp16", "fp32"}:
        raise ValueError("model_precision は fp16 または fp32 を指定してください。")
    trim = values.get("trim_leading_silence", "true").lower()
    if trim not in {"true", "false"}:
        raise ValueError("trim_leading_silence は true または false を指定してください。")
    try:
        threshold = float(values.get("silence_threshold_db", -50))
        padding = int(values.get("leading_padding_ms", 120))
    except ValueError as exc:
        raise ValueError("silence_threshold_dbは数値、leading_padding_msは整数で指定してください。") from exc
    if not math.isfinite(threshold) or not -90 <= threshold <= -20 or not 0 <= padding <= 1000:
        raise ValueError("silence_threshold_dbは-90〜-20、leading_padding_msは0〜1000で指定してください。")
    return Config(model=model, reference=reference, max_seconds=max_seconds, mp3_bitrate_kbps=bitrate, batch_size=int(size), model_precision=precision,
                  trim_leading_silence=trim == "true", silence_threshold_db=threshold, leading_padding_ms=padding)


def validate_mp3_bitrate(value):
    if str(value) not in {str(v) for v in MP3_BITRATES}:
        raise ValueError("mp3_bitrate_kbps は32〜320のMP3対応ビットレート（例: 128、192、256、320）を指定してください。")
    return int(value)


def trim_audio_start(audio, sample_rate, threshold_db=-50, padding_ms=120):
    """Detect sustained activity using 10ms RMS frames; preserve pre-speech margin."""
    import numpy as np

    samples = audio.detach().float().cpu().numpy()
    if not np.isfinite(samples).all():
        raise ValueError("生成音声にNaN/Infが含まれます。")
    if samples.ndim == 1:
        samples = samples[None, :]
    if not samples.shape[-1]:
        return audio, 0.0
    frame = max(1, round(sample_rate * .01))
    envelope = np.max(np.abs(samples), axis=0)
    padded = np.pad(envelope, (0, (-len(envelope)) % frame))
    rms = np.sqrt(np.mean(padded.reshape(-1, frame) ** 2, axis=1))
    active = rms >= 10 ** (threshold_db / 20)
    starts = np.flatnonzero(active[:-1] & active[1:])
    if not len(starts):
        return audio, 0.0
    cut = max(0, int(starts[0]) * frame - round(sample_rate * padding_ms / 1000))
    return audio[..., cut:], cut / sample_rate


def save_mp3(path, audio, sample_rate, bitrate):
    import lameenc
    import numpy as np
    # LAME expects interleaved signed little-endian 16-bit PCM.
    samples = audio.detach().float().cpu().numpy()
    if not np.isfinite(samples).all():
        raise ValueError("生成音声にNaN/Infが含まれるため保存を中止しました。model_precision: fp32 での再試行を検討してください。")
    if samples.ndim == 1:
        samples = samples[None, :]
    pcm = (np.clip(samples.T, -1, 1) * 32767).astype("<i2").tobytes()
    encoder = lameenc.Encoder()
    encoder.set_bit_rate(validate_mp3_bitrate(bitrate))
    encoder.set_in_sample_rate(sample_rate)
    encoder.set_channels(samples.shape[0])
    encoder.set_quality(2)
    Path(path).write_bytes(encoder.encode(pcm) + encoder.flush())


def parse_script(text: str) -> list[ScriptLine]:
    # Only physical CR/LF line breaks delimit a script item. Do not strip its text.
    if text.startswith("\ufeff"):
        text = text[1:]
    raw_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    result = []
    for source_index, line in enumerate(raw_lines, start=1):
        if not line.strip():
            continue
        number = len(result) + 1
        prefix = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]', "_", line[:20])
        result.append(ScriptLine(number, source_index, line, f"{number}_{prefix}.mp3"))
    if not result:
        raise ValueError("台本が空です。空白だけではない台本を入力してください。")
    return result


def configure_cache() -> None:
    # Keep downloaded models and compiled caches alongside this installation.
    cache = ROOT / ".cache"
    os.environ.setdefault("HF_HOME", str(cache / "huggingface"))
    os.environ.setdefault("TORCH_HOME", str(cache / "torch"))
    os.environ.setdefault("XDG_CACHE_HOME", str(cache))
    os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")


def check_environment(config: Config) -> dict:
    if sys.version_info < (3, 10):
        raise RuntimeError("Python 3.10以上が必要です。bash scripts/setup_my_tts.sh を実行してください。")
    configure_cache()
    import soundfile
    from irodori_tts.inference_runtime import default_runtime_device

    info = soundfile.info(str(config.reference)) if config.reference is not None else None
    if info is not None and (info.frames <= 0 or info.samplerate <= 0):
        raise ValueError(f"参照音声が空または不正です: {config.reference}")
    return {
        "python": sys.executable,
        "architecture": platform.machine(),
        "device": default_runtime_device(),
        "model_precision": config.model_precision,
        "batch_size": config.batch_size,
        "model": config.model,
        "max_seconds": config.max_seconds,
        "mp3_bitrate_kbps": config.mp3_bitrate_kbps,
        "trim_leading_silence": config.trim_leading_silence,
        "silence_threshold_db": config.silence_threshold_db,
        "leading_padding_ms": config.leading_padding_ms,
        "reference": str(config.reference) if config.reference is not None else None,
        "reference_seconds": round(info.duration, 3) if info is not None else None,
        "voice_mode": "reference" if info is not None else "no_reference",
        "versions": {name: importlib.metadata.version(name) for name in (
            "torch", "torchaudio", "transformers", "dacvae", "soundfile", "lameenc"
        )},
        "note": ("依存ライブラリと参照音声を確認しました。" if info is not None else
                 "依存ライブラリを確認しました。参照音声なしで生成します。") + "モデルのロード・音声生成は行っていません。",
    }


def select_model_device(device):
    from irodori_tts.inference_runtime import default_runtime_device, resolve_runtime_device

    if device == "auto":
        # A sandbox can hide MPS. Do not silently start a long CPU run on Apple Silicon.
        device = "mps" if platform.system() == "Darwin" and platform.machine() == "arm64" else default_runtime_device()
    try:
        return str(resolve_runtime_device(device))
    except ValueError as exc:
        if device == "mps":
            raise RuntimeError(
                "MPSを利用できません。Codexのサンドボックス内ではGPUを検出できない場合があります。"
                "正規の権限昇格でMPSの利用可否を確認してください。"
                "CPUで実行する場合のみ --device cpu を明示してください。"
            ) from exc
        raise


class IrodoriBackend:
    def __init__(self, config: Config, device: str):
        self.config = config
        check_environment(config)
        from irodori_tts.inference_runtime import (
            InferenceRuntime, RuntimeKey, download_hf_checkpoint,
        )

        self.reference = config.reference
        if self.reference is None:
            print("参照音声がないため、Irodori-TTS UIと同じ参照なしモード（no_ref=True）で生成します。", flush=True)
        self.max_seconds = config.max_seconds
        model_device = select_model_device(device)
        print(f"モデルを準備します: {config.model}（実行デバイス: {model_device}）", flush=True)
        checkpoint = download_hf_checkpoint(config.model)
        print("モデルを読み込んでいます。初回は関連モデルの取得も行います。", flush=True)
        self.runtime = InferenceRuntime.from_key(RuntimeKey(
            checkpoint=checkpoint,
            model_device=model_device,
            model_precision=config.model_precision,
            codec_device="cpu",
            codec_precision="fp32",
        ))

    def validate(self, lines: list[ScriptLine]) -> None:
        from irodori_tts.text_normalization import normalize_text

        for line in lines:
            normalized = normalize_text(line.text).strip()
            if not normalized:
                raise ValueError(f"台本{line.number}行目が正規化後に空になります。内容を確認してください。")
            length = self.runtime.tokenizer.encode(normalized).numel()
            limit = self.runtime.default_text_max_len
            if length > limit:
                raise ValueError(
                    f"台本{line.number}行目がテキスト上限を超えています "
                    f"({length} / {limit} tokens)。この行に改行を入れて再実行してください。"
                )

    def generate(self, text: str, path: Path) -> dict:
        from irodori_tts.inference_runtime import SamplingRequest

        result = self.runtime.synthesize(SamplingRequest(
            text=text, ref_wav=str(self.reference) if self.reference is not None else None,
            no_ref=self.reference is None, max_seconds=self.max_seconds,
            reject_truncation=True,
        ), log_fn=lambda message: print(message, flush=True))
        return self.save_result(result, path)

    def save_result(self, result, path):
        from irodori_tts.inference_runtime import save_wav
        audio = result.audio
        removed = 0.0
        if self.config.trim_leading_silence:
            audio, removed = trim_audio_start(audio, result.sample_rate,
                                              self.config.silence_threshold_db, self.config.leading_padding_ms)
        if path.suffix.lower() == ".mp3":
            save_mp3(path, audio, result.sample_rate, self.config.mp3_bitrate_kbps)
        else:
            save_wav(path, audio, result.sample_rate)
        return {
            "reference": str(self.config.reference) if self.config.reference is not None else None,
            "voice_mode": "reference" if self.config.reference is not None else "no_reference",
            "leading_trim_seconds": round(removed, 6),
            "model_precision": self.config.model_precision,
            "mp3_bitrate_kbps": self.config.mp3_bitrate_kbps,
            "sample_rate": result.sample_rate,
            "seed": result.used_seed,
            "seconds": round(audio.shape[-1] / result.sample_rate, 3),
        }

    def generate_batch(self, texts, paths):
        from irodori_tts.inference_runtime import SamplingRequest
        import torch

        if len(texts) != len(paths) or not texts:
            raise ValueError("生成する台本と保存先の件数が一致しません。")
        if len(texts) == 1 or getattr(self, "batch_disabled", False):
            return [self.generate(text, path) for text, path in zip(texts, paths)]
        try:
            results = self.runtime.synthesize_batch([
                SamplingRequest(text=text, ref_wav=str(self.reference) if self.reference is not None else None,
                                no_ref=self.reference is None, max_seconds=self.max_seconds,
                                reject_truncation=True) for text in texts
            ], log_fn=lambda message: print(message, flush=True))
        except RuntimeError as exc:
            if not isinstance(exc, torch.OutOfMemoryError) and "out of memory" not in str(exc).lower():
                raise
            print("[バッチ] GPUメモリ不足のため、この組と以降を1行ずつ同じデバイスで生成します。", flush=True)
            self.batch_disabled = True
            results = None
        if results is None:
            import gc
            gc.collect()
            if torch.backends.mps.is_available():
                torch.mps.empty_cache()
            return [self.generate(text, path) for text, path in zip(texts, paths)]
        if len(results) != len(paths):
            raise RuntimeError("まとめ生成の結果件数が一致しません。")
        return [self.save_result(result, path) for result, path in zip(results, paths)]

    def close(self) -> None:
        self.runtime.unload()


def _write_json(path: Path, value: dict) -> None:
    fd, name = tempfile.mkstemp(prefix=".my-tts-", suffix=".json", dir=str(path.parent))
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def run_directory(root: Path, started_at: datetime, *, create: bool) -> Path:
    """Reserve a new run folder; simultaneous starts never reuse an old folder."""
    name = started_at.astimezone(timezone(timedelta(hours=9))).strftime("%Y%m%d_%H%M%S")
    if create:
        root.mkdir(parents=True, exist_ok=True)
    suffix = 1
    while True:
        candidate = root / (name if suffix == 1 else f"{name}_{suffix}")
        if create:
            try:
                candidate.mkdir()
                return candidate
            except FileExistsError:
                pass
        elif not candidate.exists():
            return candidate
        suffix += 1


def group_script_lines(lines, batch_size):
    """Keep script order; avoid padding short lines to very long neighbours."""
    if batch_size not in {1, 2, 3, 4}:
        raise ValueError("batch_size は1〜4の整数を指定してください。")
    group = []
    for line in lines:
        lengths = [len(item.text.strip()) for item in group] + [len(line.text.strip())]
        if group and (len(group) >= batch_size or max(lengths) > 80 or max(lengths) > min(lengths) * 2):
            yield group
            group = []
        group.append(line)
    if group:
        yield group


def run_batch(
    config: Config,
    lines: list[ScriptLine],
    output_dir: Path,
    device: str = "auto",
    backend_factory: Callable = IrodoriBackend,
    started_at: datetime | None = None,
) -> dict:
    """Use one model with small batches; commit files in script order."""
    output_dir.mkdir(parents=True, exist_ok=True)
    lock_path = output_dir / ".my_tts.lock"
    try:
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise RuntimeError(
            f"別の生成処理が実行中、または前回のロックが残っています: {lock_path}。"
            "プロセスの終了を確認してから再実行してください。"
        ) from exc
    with os.fdopen(lock_fd, "w") as stream:
        stream.write(str(os.getpid()))
    manifest_path = output_dir / "manifest.json"
    manifest = {
        "schema_version": 2,
        "revision": 0,
        "status": "running",
        "started_at": (started_at or datetime.now(timezone.utc)).isoformat(),
        "output_dir": str(output_dir.resolve()),
        "model": config.model,
        "max_seconds": config.max_seconds,
        "mp3_bitrate_kbps": config.mp3_bitrate_kbps,
        "trim_leading_silence": config.trim_leading_silence,
        "silence_threshold_db": config.silence_threshold_db,
        "leading_padding_ms": config.leading_padding_ms,
        "reference": str(config.reference) if config.reference is not None else None,
        "workers": 1,
        "model_precision": config.model_precision,
        "batch_size": config.batch_size,
        "lines": [dict(number=line.number, source_line=line.source_line, text=line.text,
                       generated_text=None, revision=0,
                       file=line.filename, status="pending") for line in lines],
    }
    backend = None
    current = None
    active_records = []
    progress = BatchProgress(len(lines))
    try:
        progress.start()
        _write_json(manifest_path, manifest)
        backend = backend_factory(config, device)
        progress.set_phase("台本の入力上限を確認中")
        backend.validate(lines)
        size = config.batch_size if hasattr(backend, "generate_batch") else 1
        for group in group_script_lines(lines, size):
            active_records = [manifest["lines"][line.number - 1] for line in group]
            current = active_records[0]
            progress.begin_lines([line.number for line in group])
            temporary_paths = []
            try:
                for line in group:
                    print(f"[{line.number}/{len(lines)}] {line.filename}", flush=True)
                    fd, name = tempfile.mkstemp(prefix=".my-tts-", suffix=".mp3", dir=str(output_dir))
                    os.close(fd)
                    temporary_paths.append(Path(name))
                try:
                    if len(group) > 1:
                        metadata_rows = backend.generate_batch([line.text for line in group], temporary_paths)
                    else:
                        metadata_rows = [backend.generate(group[0].text, temporary_paths[0])]
                except Exception as exc:
                    label = str(group[0].number) if len(group) == 1 else f"{group[0].number}〜{group[-1].number}"
                    raise RuntimeError(f"台本{label}行目: {exc}") from exc
                if len(metadata_rows) != len(group):
                    raise RuntimeError("生成結果の件数が一致しません。")
                if any(path.stat().st_size <= 44 for path in temporary_paths):
                    raise RuntimeError("生成された音声が空です。")
                for line, record, temporary, metadata in zip(group, active_records, temporary_paths, metadata_rows):
                    current = record
                    os.replace(temporary, output_dir / line.filename)
                    record.update(metadata)
                    record["generated_text"] = line.text
                    record["generated_at"] = datetime.now(timezone.utc).isoformat()
                    record["status"] = "completed"
                    _write_json(manifest_path, manifest)
                    progress.complete_line()
            finally:
                for temporary in temporary_paths:
                    temporary.unlink(missing_ok=True)
        manifest["status"] = "completed"
        manifest["finished_at"] = datetime.now(timezone.utc).isoformat()
        _write_json(manifest_path, manifest)
        return manifest
    except BaseException as exc:
        manifest["status"] = "interrupted" if isinstance(exc, KeyboardInterrupt) else "failed"
        manifest["error"] = str(exc) or type(exc).__name__
        for record in active_records:
            if record["status"] != "completed":
                record["status"] = "failed"
        _write_json(manifest_path, manifest)
        raise
    finally:
        try:
            if backend is not None:
                backend.close()
        finally:
            try:
                lock_path.unlink(missing_ok=True)
            finally:
                progress.close(manifest["status"])


def main(argv: list[str] | None = None) -> int:
    started_at = datetime.now(timezone.utc)
    parser = argparse.ArgumentParser(description="台本の各行をIrodori TTSでMP3にします。")
    parser.add_argument("--input", help="UTF-8の台本ファイル。標準入力は -。")
    parser.add_argument("--config", type=Path, default=ROOT / "my_tts.md")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "output", help="日時付きフォルダを作る親フォルダ。")
    parser.add_argument("--device", choices=("auto", "mps", "cpu", "cuda"), default="auto")
    parser.add_argument("--dry-run", action="store_true", help="モデルを起動せず、行と出力名を確認。")
    parser.add_argument("--check", action="store_true", help="依存ライブラリと参照音声を確認。")
    args = parser.parse_args(argv)
    if args.check and (args.input is not None or args.dry_run):
        parser.error("--check は --input / --dry-run と同時には使用できません。")
    if not args.check and args.input is None:
        parser.error("--input に台本ファイルを指定してください。")
    try:
        config = load_config(args.config)
        if args.check:
            print(json.dumps(check_environment(config), ensure_ascii=False, indent=2))
            return 0
        text = sys.stdin.read() if args.input == "-" else Path(args.input).read_text(encoding="utf-8-sig")
        lines = parse_script(text)
        output_dir = run_directory(args.output_dir.resolve(), started_at, create=not args.dry_run)
        if args.dry_run:
            print(json.dumps({
                "model": config.model, "reference": str(config.reference) if config.reference is not None else None,
                "max_seconds": config.max_seconds,
                "mp3_bitrate_kbps": config.mp3_bitrate_kbps,
                "batch_size": config.batch_size,
                "output_dir": str(output_dir),
                "lines": [line.__dict__ for line in lines],
                "note": "出力計画のみ。モデルのトークン上限・音声長上限は生成時に検査します。",
            }, ensure_ascii=False, indent=2))
            return 0
        print(f"保存先: {output_dir}", flush=True)
        manifest = run_batch(config, lines, output_dir, args.device, started_at=started_at)
        print(f"完了: {len(manifest['lines'])}ファイル → {output_dir}")
        return 0
    except KeyboardInterrupt:
        print("生成を中断しました。完了済みファイルはmanifest.jsonで確認できます。", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
