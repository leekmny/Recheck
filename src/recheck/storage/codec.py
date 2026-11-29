import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path


def canonical(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def load_json(data):
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError(f"중복 JSON 키: {key}")
            obj[key] = value
        return obj

    def invalid_number(_):
        raise ValueError("유한한 JSON 숫자가 필요합니다.")

    return json.loads(data, object_pairs_hook=unique, parse_constant=invalid_number)


def read_limited(path, limit):
    with Path(path).open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"파일 크기 한도를 넘었습니다 ({limit} bytes).")
    return data


@contextmanager
def atomic_output(path):
    path = Path(path)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".recheck-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w+b") as stream:
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)
