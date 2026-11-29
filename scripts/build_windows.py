"""Build, unpack and exercise the Windows release. Invoke with uv run --locked."""

import hashlib
import importlib.metadata as md
import json
import os
import platform
import struct
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def revision():
    proc = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout.strip() if not proc.returncode else "unknown"


def smoke(folder, archive):
    with tempfile.TemporaryDirectory(prefix="Recheck 배포 점검 ") as name:
        verification = Path(name)
        installed = verification / "설치 경로"
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(installed)
        cwd = verification / "별도 작업 경로"
        cwd.mkdir()
        system = Path(os.environ["SYSTEMROOT"])
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.upper().startswith(
                ("PYTHON", "PYSIDE", "QT_", "QML", "_PYI", "VIRTUAL_ENV")
            )
        }
        env["PATH"] = os.pathsep.join([str(system / "System32"), str(system)])
        report = cwd / "결과.json"
        exe = installed / folder.name / "Recheck.exe"
        result = subprocess.run(
            [str(exe), "--smoke", str(report)], cwd=cwd, env=env, timeout=95
        )
        details = json.loads(report.read_text("utf8")) if report.is_file() else {}
        if (
            result.returncode
            or not details.get("frozen")
            or details.get("qt_platform") != "windows"
            or details.get("public_verdict") != "PASS"
            or not details.get("worker_ready")
            or details.get("attempts") != 3
            or details.get("pages") != 6
        ):
            raise RuntimeError(
                f"Packaged smoke failed ({result.returncode}): {details}"
            )
        return details


def main():
    if os.name != "nt" or struct.calcsize("P") != 8 or sys.version_info[:2] != (3, 12):
        raise SystemExit("Use Windows x64 with Python 3.12.")
    build = ROOT / "build"
    release = ROOT / "release"
    release.mkdir(exist_ok=True)
    build.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc)
    output = ROOT / "dist" / stamp.strftime("%Y%m%dT%H%M%S%fZ")
    info = {
        "app_version": "0.1.0",
        "source_commit": revision(),
        "working_tree_modified": bool(
            subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT).strip()
        ),
        "python": platform.python_version(),
        "os": platform.platform(),
        "arch": platform.machine(),
        "pyinstaller": md.version("pyinstaller"),
        "pyside6_essentials": md.version("PySide6-Essentials"),
        "lock_sha256": sha256(ROOT / "uv.lock"),
        "built_at": stamp.isoformat(),
    }
    with tempfile.TemporaryDirectory(prefix="metadata-", dir=build) as temporary:
        stage = Path(temporary)
        metadata = stage / "build-info.json"
        metadata.write_text(json.dumps(info, indent=2), encoding="utf8")
        subprocess.run(
            [
                sys.executable,
                "-m",
                "PyInstaller",
                "--distpath",
                str(output),
                "--workpath",
                str(build / "pyinstaller"),
                str(ROOT / "packaging" / "Recheck.spec"),
            ],
            cwd=ROOT,
            env=os.environ | {"RECHECK_BUILD_INFO": str(metadata)},
            check=True,
        )
        folder = output / "Recheck"
        required = [folder / f for f in ("Recheck.exe", "RecheckWorker.exe")]
        for file in required:
            if not file.is_file():
                raise FileNotFoundError(file)
        archive = stage / "Recheck-windows-x64.zip"
        with zipfile.ZipFile(
            archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
        ) as bundle:
            for path in sorted(folder.rglob("*")):
                if path.is_file():
                    bundle.write(path, path.relative_to(output))
        report = smoke(folder, archive)
        checksums = {archive.name: sha256(archive)}
        checksums.update({"Recheck/" + path.name: sha256(path) for path in required})
        info.update(packaged_smoke=report, sha256=checksums)
        metadata.write_text(json.dumps(info, indent=2) + "\n", encoding="utf8")
        sums = stage / "SHA256SUMS"
        sums.write_text(
            "".join(f"{value}  {name}\n" for name, value in checksums.items()),
            encoding="ascii",
        )
        for path in (archive, metadata, sums):
            os.replace(path, release / path.name)
    print(folder)
    print(json.dumps(report))
    print(checksums[archive.name])


if __name__ == "__main__":
    main()
