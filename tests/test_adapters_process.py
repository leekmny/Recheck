import ctypes
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from recheck.adapters.errors import AdapterError
from recheck.adapters.process import external_environment, run_process

HELPER = str(Path(__file__).with_name("helpers") / "process_tree.py")


@unittest.skipUnless(os.name == "nt", "Windows Job Object")
class ProcessTests(unittest.TestCase):
    def test_frozen_parent_isolates_external_loader_paths_and_restores_its_own(self):
        from unittest.mock import patch

        kernel = ctypes.windll.kernel32
        original = ctypes.create_unicode_buffer(32768)
        kernel.GetDllDirectoryW(len(original), original)
        probe = (
            "import ctypes,os; b=ctypes.create_unicode_buffer(32768); "
            "ctypes.windll.kernel32.GetDllDirectoryW(len(b),b); print(b.value); print(os.environ['PATH'])"
        )
        with tempfile.TemporaryDirectory() as bundle:
            old_path = os.environ["PATH"]
            fake_path = str(Path(bundle) / "qt") + os.pathsep + old_path
            with (
                patch.object(sys, "frozen", True, create=True),
                patch.object(sys, "_MEIPASS", bundle, create=True),
                patch.dict(os.environ, PATH=fake_path),
            ):
                self.assertTrue(kernel.SetDllDirectoryW(bundle))
                try:
                    result = run_process(
                        [sys.executable, "-c", probe], env=external_environment()
                    )
                    self.assertEqual(result.returncode, 0)
                    inherited, path = result.stdout.splitlines()
                    self.assertEqual(inherited, "")
                    self.assertNotIn(bundle.lower(), path.lower())
                    restored = ctypes.create_unicode_buffer(32768)
                    kernel.GetDllDirectoryW(len(restored), restored)
                    self.assertEqual(restored.value, bundle)
                finally:
                    kernel.SetDllDirectoryW(original.value or None)

    def test_both_pipes_are_bounded_and_drained(self):
        result = run_process(
            [sys.executable, HELPER, "flood"], ready_line="READY", timeout=8
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("finished", result.stderr)
        self.assertLess(len(result.stdout), 140000)
        self.assertLess(len(result.stderr), 140000)

    def test_silent_start_has_a_deadline(self):
        start = time.monotonic()
        with self.assertRaises(AdapterError) as error:
            run_process(
                [sys.executable, HELPER, "sleep"],
                ready_line="READY",
                startup_timeout=0.25,
            )
        self.assertEqual(error.exception.code, "STARTUP_TIMEOUT")
        self.assertLess(time.monotonic() - start, 4)

    def test_child_tree_cleanup(self):
        with tempfile.TemporaryDirectory() as root:
            for mode in ("normal", "cancel", "timeout", "owner-killed"):
                with self.subTest(mode=mode):
                    pidfile = Path(root) / mode
                    argv = [sys.executable, HELPER, "tree", str(pidfile), mode]
                    if mode == "owner-killed":
                        # A real owner dies without calling Python cleanup.
                        env = {
                            **os.environ,
                            "PYTHONPATH": str(
                                Path(__file__).resolve().parents[1] / "src"
                            ),
                        }
                        owner = subprocess.Popen(
                            [sys.executable, HELPER, "owner", str(pidfile), mode],
                            env=env,
                        )
                        try:
                            until = time.monotonic() + 8
                            while not pidfile.exists() and time.monotonic() < until:
                                time.sleep(0.02)
                        finally:
                            owner.kill()
                            owner.wait(5)
                    elif mode == "normal":
                        self.assertEqual(run_process(argv).returncode, 0)
                    else:
                        with self.assertRaises(AdapterError) as error:
                            run_process(
                                argv,
                                timeout=1.5,
                                cancelled=pidfile.exists
                                if mode == "cancel"
                                else lambda: False,
                            )
                        self.assertEqual(
                            error.exception.code,
                            "CANCELLED" if mode == "cancel" else "TIMEOUT",
                        )
                    pid = int(pidfile.read_text())
                    k32 = ctypes.windll.kernel32
                    k32.OpenProcess.restype = ctypes.c_void_p
                    handle = k32.OpenProcess(0x100000, False, pid)
                    if handle:
                        try:
                            self.assertEqual(
                                k32.WaitForSingleObject(ctypes.c_void_p(handle), 2500),
                                0,
                            )
                        finally:
                            k32.CloseHandle(ctypes.c_void_p(handle))
