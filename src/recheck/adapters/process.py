"""Bounded binary-pipe transport. Call from a worker thread or another process."""

import math
import os
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .errors import AdapterError


@dataclass(frozen=True)
class ProcessResult:
    returncode: int
    stdout: str
    stderr: str


LIMIT = 128 * 1024
LINE_LIMIT = 8192


def external_environment():
    """External tools inherit OS/runtime essentials and no app credentials."""
    names = {
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "PATH",
        "PATHEXT",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PROGRAMDATA",
        "APPDATA",
        "LOCALAPPDATA",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
    }
    env = {k: v for k, v in os.environ.items() if k.upper() in names} | {
        "PYTHONUTF8": "1"
    }
    if getattr(sys, "frozen", False):
        root = Path(sys._MEIPASS).resolve()
        entries = env.get("PATH", "").split(os.pathsep)
        env["PATH"] = os.pathsep.join(
            p
            for p in entries
            if p and not Path(p.strip('"')).resolve().is_relative_to(root)
        )
    return env


def run_process(
    argv,
    *,
    cwd=None,
    timeout=60,
    cancelled=lambda: False,
    on_line=None,
    ready_line=None,
    startup_timeout=10,
    env=None,
    input_bytes=None,
    bundled_worker=False,
):
    if not argv or not Path(argv[0]).is_absolute() or os.name != "nt":
        raise AdapterError(
            "STARTUP_FAILED", "Windows의 절대 실행 파일 경로가 필요합니다."
        )
    if not all(math.isfinite(t) and t > 0 for t in (timeout, startup_timeout)):
        raise AdapterError("TIMEOUT")
    if cancelled():
        raise AdapterError("CANCELLED")
    from ._winjob import Child

    started = time.monotonic()
    try:
        child = Child(
            [os.fspath(a) for a in argv],
            os.fspath(cwd) if cwd else None,
            env,
            reset_dll_directory=bool(
                getattr(sys, "frozen", False) and not bundled_worker
            ),
        )
    except (OSError, ValueError) as error:
        raise AdapterError(
            "STARTUP_FAILED",
            f"프로세스 또는 Job Object 준비 실패 ({getattr(error, 'winerror', None)})",
        ) from None

    ready = threading.Event()
    callback_failed = threading.Event()
    callback_lock = threading.Lock()
    tails = {"stdout": bytearray(), "stderr": bytearray()}

    def drain(name):
        stream, tail = getattr(child, name), tails[name]
        pending = bytearray()
        reported_bytes = 0
        reported_lines = 0
        discard_long_line = False

        def report(line):
            nonlocal reported_bytes, reported_lines
            value = line.rstrip(b"\r").decode("utf-8", errors="replace")
            if name == "stdout" and ready_line is not None and value == ready_line:
                ready.set()
            if (
                on_line
                and reported_bytes < LIMIT
                and reported_lines < 2048
                and not callback_failed.is_set()
            ):
                reported_bytes += len(line) + 1
                reported_lines += 1
                try:
                    with callback_lock:
                        on_line(name, value)
                except Exception:
                    callback_failed.set()

        try:
            while data := stream.read(8192):
                tail.extend(data)
                del tail[:-LIMIT]
                if ready_line is None and not on_line:
                    continue
                parts = data.split(b"\n")
                for index, part in enumerate(parts):
                    complete = index < len(parts) - 1
                    if not discard_long_line:
                        pending.extend(part)
                        if len(pending) > LINE_LIMIT:
                            report(pending[:LINE_LIMIT])
                            pending.clear()
                            discard_long_line = True
                    if complete:
                        if not discard_long_line:
                            report(pending)
                        pending.clear()
                        discard_long_line = False
            if pending:
                report(pending)
        except (ValueError, OSError):
            pass

    def write_input():
        try:
            if input_bytes:
                child.stdin.write(input_bytes)
        except (OSError, ValueError):
            pass
        finally:
            child.stdin.close()

    threads = [threading.Thread(target=drain, args=(s,), daemon=True) for s in tails]
    threads.append(threading.Thread(target=write_input, daemon=True))
    try:
        for thread in threads:
            thread.start()
        while (code := child.poll()) is None:
            if cancelled():
                raise AdapterError("CANCELLED")
            elapsed = time.monotonic() - started
            if (
                ready_line is not None
                and not ready.is_set()
                and elapsed >= startup_timeout
            ):
                raise AdapterError("STARTUP_TIMEOUT")
            if elapsed >= timeout:
                raise AdapterError("TIMEOUT")
            if callback_failed.is_set():
                raise AdapterError("LOG_CALLBACK_FAILED")
            time.sleep(0.02)
    finally:
        child.end_tree()
        deadline = time.monotonic() + 2
        for thread in threads:
            if thread.ident is not None:
                thread.join(max(0, deadline - time.monotonic()))
        child.finish()
    if any(t.is_alive() for t in threads):
        raise AdapterError("CLEANUP_TIMEOUT")
    if ready_line is not None and not ready.is_set():
        raise AdapterError("STARTUP_FAILED")
    if callback_failed.is_set():
        raise AdapterError("LOG_CALLBACK_FAILED")
    return ProcessResult(
        code, *(tails[name].decode("utf-8", errors="replace") for name in tails)
    )
