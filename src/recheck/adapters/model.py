"""Ollama HTTP adapter. Availability checks never install or pull a model."""

import json
import math
import re
import socket
import threading
import time
from collections.abc import Callable
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from typing import Protocol
from urllib.parse import urlsplit

from .errors import AdapterError


class ModelAdapter(Protocol):
    def check(self, timeout: float) -> dict: ...
    def generate(
        self,
        prompt: str,
        *,
        options: dict,
        timeout: float,
        cancelled: Callable[[], bool],
    ) -> dict: ...


def _remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise AdapterError("TIMEOUT")
    return seconds


class OllamaModelAdapter:
    def __init__(self, base_url, model_id, expected_digest=None, api_key=None):
        try:
            url = urlsplit(base_url)
            valid = (
                url.scheme in ("http", "https")
                and url.hostname
                and not url.username
                and not url.password
                and not url.query
                and not url.fragment
                and model_id.strip()
            )
            self.port = url.port
        except (AttributeError, ValueError):
            valid = False
        if not valid:
            raise AdapterError("NOT_CONFIGURED")
        self.url = url
        self.model_id = model_id.strip()
        self.expected_digest = expected_digest
        self._api_key = api_key

    def _json(self, path, body, timeout, cancelled=lambda: False):
        if not math.isfinite(timeout) or timeout <= 0:
            raise AdapterError("TIMEOUT")
        if cancelled():
            raise AdapterError("CANCELLED")
        cls = HTTPSConnection if self.url.scheme == "https" else HTTPConnection
        conn = cls(self.url.hostname, self.port, timeout=timeout)
        done, abort = threading.Event(), threading.Event()
        outcome = {}
        active_socket = None
        deadline = time.monotonic() + timeout

        def exchange():
            nonlocal active_socket
            try:
                data = (
                    json.dumps(body, allow_nan=False, ensure_ascii=False).encode()
                    if body is not None
                    else None
                )
                headers = {
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                }
                if self._api_key:
                    headers["Authorization"] = f"Bearer {self._api_key}"
                conn.connect()
                active_socket = conn.sock
                if abort.is_set():
                    return
                conn.request(
                    "POST" if data is not None else "GET",
                    self.url.path.rstrip("/") + path,
                    data,
                    headers,
                )
                with conn.getresponse() as response:
                    if response.status == 404 and path in ("/api/show", "/api/chat"):
                        raise AdapterError("MODEL_NOT_INSTALLED")
                    if response.status != 200:
                        raise AdapterError("PROVIDER_ERROR")
                    payload = response.read(4 * 1024 * 1024 + 1)
                    if len(payload) > 4 * 1024 * 1024:
                        raise AdapterError("INVALID_RESPONSE")
                    value = json.loads(payload)
                    if not isinstance(value, dict):
                        raise AdapterError("INVALID_RESPONSE")
                    if "error" in value:
                        raise AdapterError("PROVIDER_ERROR")
                    outcome["value"] = value
            except AdapterError as error:
                outcome["error"] = error
            except TimeoutError:
                outcome["error"] = AdapterError("TIMEOUT")
            except (HTTPException, UnicodeError, ValueError, RecursionError):
                outcome["error"] = AdapterError("INVALID_RESPONSE")
            except OSError:
                outcome["error"] = AdapterError("CONNECTION_FAILED")
            finally:
                conn.close()
                done.set()

        thread = threading.Thread(target=exchange, name="ollama-http", daemon=True)
        thread.start()
        try:
            while not done.wait(min(0.03, _remaining(deadline))):
                if cancelled():
                    raise AdapterError("CANCELLED")
            if cancelled():
                raise AdapterError("CANCELLED")
            if "error" in outcome:
                raise outcome["error"]
            return outcome["value"]
        finally:
            if not done.is_set():
                abort.set()
                # HTTP/1.0 may detach the response stream from conn.sock.
                sock = active_socket
                if sock is not None:
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

    def _check(self, timeout, cancelled):
        models = self._json("/api/tags", None, timeout, cancelled).get("models")
        if not isinstance(models, list) or any(not isinstance(m, dict) for m in models):
            raise AdapterError("INVALID_RESPONSE")
        names = [self.model_id]
        if ":" not in self.model_id.rsplit("/", 1)[-1]:
            names.append(self.model_id + ":latest")
        selected = [
            m for m in models if m.get("name") in names or m.get("model") in names
        ]
        if not selected:
            raise AdapterError("MODEL_NOT_INSTALLED")
        if len(selected) != 1:
            raise AdapterError("INVALID_RESPONSE")
        digest = selected[0].get("digest")
        if digest is not None and (
            not isinstance(digest, str)
            or not re.fullmatch(r"(?:sha256:)?[0-9a-fA-F]{64}", digest)
        ):
            raise AdapterError("INVALID_RESPONSE")
        if self.expected_digest is not None and self.expected_digest != digest:
            raise AdapterError("MODEL_CHANGED")
        self.expected_digest = digest
        return {
            "status": "READY",
            "provider": "ollama",
            "model_id": self.model_id,
            "digest": digest,
            "seed_supported": None,
        }

    def check(self, timeout=10):
        return self._check(timeout, lambda: False)

    def show(self, timeout=10):
        return self._json("/api/show", {"model": self.model_id}, timeout)

    def generate(self, prompt, *, options, timeout, cancelled):
        start = time.monotonic()
        deadline = start + timeout
        self._check(_remaining(deadline), cancelled)
        body = {
            "model": self.model_id,
            "messages": [{"role": "user", "content": prompt}],
            "options": options,
            "stream": False,
        }
        raw = self._json("/api/chat", body, _remaining(deadline), cancelled)
        msg = raw.get("message")
        allowed = [self.model_id]
        if ":" not in self.model_id.rsplit("/", 1)[-1]:
            allowed.append(self.model_id + ":latest")
        if (
            raw.get("done") is not True
            or raw.get("model") not in allowed
            or not isinstance(msg, dict)
            or msg.get("role") != "assistant"
            or not isinstance(msg.get("content"), str)
        ):
            raise AdapterError("INVALID_RESPONSE")
        content = msg["content"].strip()
        fence = chr(96) * 3
        match = re.fullmatch(
            fence + r"[\w.+-]*[ \t]*\r?\n(.*?)\r?\n" + fence, content, re.DOTALL
        )
        source = match.group(1) if match else content
        if not source.strip():
            raise AdapterError("INVALID_RESPONSE")
        info = self._check(_remaining(deadline), cancelled)
        for key in ("eval_count", "prompt_eval_count"):
            n = raw.get(key)
            if n is not None and (type(n) is not int or n < 0):
                raise AdapterError("INVALID_RESPONSE")
        metadata = {
            **info,
            "options": dict(options),
            "input_tokens": raw.get("prompt_eval_count"),
            "output_tokens": raw.get("eval_count"),
            "latency_ms": round((time.monotonic() - start) * 1000),
        }
        return {"source": source, "raw": raw, "metadata": metadata}
