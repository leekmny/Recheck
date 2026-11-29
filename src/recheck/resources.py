import json
import platform
import subprocess
import sys
from pathlib import Path

from recheck import __version__


def resource_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parents[2]


def build_info() -> dict:
    if getattr(sys, "frozen", False):
        with (resource_root() / "build-info.json").open(encoding="utf8") as stream:
            return json.load(stream)
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=resource_root(),
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).strip()
    except (OSError, subprocess.SubprocessError):
        commit = "unknown"
    return {
        "app_version": __version__,
        "source_commit": commit,
        "python": platform.python_version(),
        "os": platform.platform(),
    }


def check_resources():
    paths = [resource_root() / "examples" / "demo.json"]
    if getattr(sys, "frozen", False):
        paths += [
            Path(sys.executable).with_name("RecheckWorker.exe"),
            resource_root() / "build-info.json",
        ]
    if any(not path.is_file() for path in paths):
        raise RuntimeError(
            "필수 파일이 없습니다. 배포 ZIP 전체를 새 폴더에 다시 풀어 주세요."
        )
    from recheck.contracts.protocol import check_bundled_schemas
    from recheck.storage.schema_files import documents

    check_bundled_schemas()
    try:
        for name, schema in documents():
            if (
                json.loads(
                    (Path(__file__).parent / "storage" / "schemas" / name).read_bytes()
                )
                != schema
            ):
                raise ValueError(name)
    except (ValueError, OSError) as exc:
        raise RuntimeError(
            "데이터 스키마를 확인할 수 없습니다. 배포 ZIP 전체를 다시 풀어 주세요."
        ) from exc
