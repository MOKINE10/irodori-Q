#!/usr/bin/env python3
"""Start/reuse or stop only this project's authoring server."""
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import httpx

ROOT = Path(__file__).resolve().parent.parent


def process_running(pid):
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
    # os.kill on Windows does not provide Unix signal semantics.
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        if ctypes.get_last_error() == 87:  # ERROR_INVALID_PARAMETER: no such PID
            return False
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        result = kernel.WaitForSingleObject(handle, 0)
        if result == 0xFFFFFFFF:
            raise ctypes.WinError(ctypes.get_last_error())
        return result == 258  # WAIT_TIMEOUT
    finally:
        kernel.CloseHandle(handle)


def health(port):
    try:
        response = httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=1, trust_env=False)
    except httpx.ConnectError:
        return None
    if response.status_code != 200:
        raise RuntimeError("このポートのサーバーを識別できません。停止・重複起動は行いません。")
    data = response.json()
    if data.get("app") != "my_tts_authoring" or data.get("project_root") != str(ROOT):
        raise RuntimeError("別のサーバーがこのポートを使用しています。")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "stop", "status"))
    parser.add_argument("--port", type=int, default=7862)
    args = parser.parse_args()
    try:
        state = health(args.port)
        if args.action == "stop":
            if state is None:
                print("サーバーは停止しています。")
                return 0
            if os.name == "nt":
                runtime = ROOT / ".my_tts"
                runtime.mkdir(exist_ok=True)
                (runtime / f"authoring-stop-{state['pid']}.request").touch()
            else:
                os.kill(state["pid"], signal.SIGINT)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if not process_running(state["pid"]):
                    print("サーバーを停止しました。")
                    return 0
                time.sleep(.1)
            print(f"停止を指示しました。生成中の処理の終了を待っています (PID {state['pid']})。")
            return 0
        if state is not None:
            print(f"起動中: http://localhost:{args.port} (PID {state['pid']})")
            return 0
        if args.action == "status":
            print("サーバーは停止しています。")
            return 0
        runtime = ROOT / ".my_tts"
        runtime.mkdir(exist_ok=True)
        log = runtime / "authoring.log"
        with log.open("ab") as stream:
            spawn_options = ({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt"
                             else {"start_new_session": True})
            child_env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
            child = subprocess.Popen(
                [sys.executable, "-B", str(ROOT / "my_tts_authoring.py"), "--port", str(args.port)],
                cwd=ROOT, stdin=subprocess.DEVNULL, stdout=stream, stderr=stream,
                env=child_env, **spawn_options,
            )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if child.poll() is not None:
                raise RuntimeError(f"起動に失敗しました。ログ: {log}")
            if health(args.port):
                print(f"起動しました: http://localhost:{args.port}\nログ: {log}")
                return 0
            time.sleep(.2)
        raise RuntimeError(f"起動を確認できませんでした。ログ: {log}")
    except (RuntimeError, OSError, ValueError, httpx.HTTPError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
