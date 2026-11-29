# PyInstaller spec. Both executables share one onedir runtime.
from pathlib import Path
from os import environ
from importlib.metadata import distribution
import sys

repo = Path(SPECPATH).parent
src = repo / "src"
data = [(str(repo / "examples" / "demo.json"), "examples"),
        (environ["RECHECK_BUILD_INFO"], ".")]
for directory in ("contracts", "storage"):
    data.append((str(src / "recheck" / directory / "schemas" / "*.json"),
                 "recheck/" + directory + "/schemas"))
data.append((str(repo / "packaging" / "licenses" / "*.txt"), "licenses/Qt"))
for package in ("PySide6-Essentials", "shiboken6", "pydantic", "pydantic-core", "pywin32",
                "annotated-types", "typing-extensions", "typing-inspection"):
    dist_info = distribution(package)
    for item in dist_info.files or ():
        if ".dist-info/licenses/" in str(item).replace("\\", "/"):
            data.append((str(dist_info.locate_file(item)), "licenses/" + package + "/" + str(Path(item).parent)))
python_license = Path(sys.base_prefix) / "LICENSE.txt"
if python_license.is_file():
    data.append((str(python_license), "licenses/CPython"))


def analyze(entry, datas):
    return Analysis([str(repo / "packaging" / entry)], pathex=[str(src)], datas=datas,
                    excludes=["tkinter","pytest","PySide6.QtWebEngineCore","PySide6.QtQml"],
                    hiddenimports=[])


gui = analyze("gui_entry.py", data)
worker = analyze("worker_entry.py", [])
gui_exe = EXE(PYZ(gui.pure), gui.scripts, [], exclude_binaries=True, name="Recheck",
              console=False, upx=False)
worker_exe = EXE(PYZ(worker.pure), worker.scripts, [], exclude_binaries=True,
                 name="RecheckWorker", console=True, upx=False)
dist = COLLECT(gui_exe, worker_exe, gui.binaries, worker.binaries, gui.datas, worker.datas,
               upx=False, name="Recheck")
