"""Synthetic process helper. Never starts an external application."""

import os
import subprocess
import sys
import time
from pathlib import Path

if sys.argv[1] == "sleep":
    time.sleep(120)
elif sys.argv[1] == "flood":
    print("READY", flush=True)
    for _ in range(512):
        os.write(1, b"o" * 2048)
        os.write(2, b"e" * 2048)
    print("finished", file=sys.stderr, flush=True)
elif sys.argv[1] == "tree":
    child = subprocess.Popen([sys.executable, __file__, "sleep"])
    file = Path(sys.argv[2])
    tmp = file.with_suffix(".tmp")
    tmp.write_text(str(child.pid))
    tmp.replace(file)
    if sys.argv[3] != "normal":
        time.sleep(120)
elif sys.argv[1] == "owner":
    from recheck.adapters.process import run_process

    run_process([sys.executable, __file__, "tree", *sys.argv[2:]], timeout=90)
