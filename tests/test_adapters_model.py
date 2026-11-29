"""Local HTTP contract server, no inference or model download."""

import json
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from recheck.adapters.errors import AdapterError
from recheck.adapters.model import OllamaModelAdapter


@contextmanager
def server():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, value, status=200):
            self.send_response(status)
            self.end_headers()
            try:
                self.wfile.write(json.dumps(value).encode())
            except (ConnectionError, OSError):
                pass

        def do_GET(self):
            assert self.path == "/api/tags"
            self.reply({"models": [{"name": "test:v1", "digest": self.server.digest}]})

        def do_POST(self):
            assert self.path == "/api/chat"
            self.server.body = json.loads(
                self.rfile.read(int(self.headers["Content-Length"]))
            )
            if self.server.delay:
                self.server.in_request.set()
                time.sleep(0.7)
            self.reply(self.server.payload, self.server.status)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.digest = "a" * 64
    httpd.delay = False
    httpd.status = 200
    httpd.in_request = threading.Event()
    httpd.payload = {
        "model": "test:v1",
        "done": True,
        "message": {"role": "assistant", "content": "one"},
    }
    thread = threading.Thread(
        target=httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
    )
    thread.start()
    try:
        yield httpd, f"http://127.0.0.1:{httpd.server_port}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(2)


def test_model_identity_request_and_extraction():
    with server() as (httpd, url):
        model = OllamaModelAdapter(url, "test:v1")
        assert model.check(2)["digest"] == "a" * 64
        httpd.payload["message"]["content"] = chr(96) * 3 + "dsl\nop\n" + chr(96) * 3
        result = model.generate(
            "hello",
            options={"num_predict": 23, "seed": 19},
            timeout=2,
            cancelled=lambda: False,
        )
        assert httpd.body == {
            "model": "test:v1",
            "stream": False,
            "messages": [{"role": "user", "content": "hello"}],
            "options": {"num_predict": 23, "seed": 19},
        }
        assert result["source"] == "op" and result["raw"] == httpd.payload
        assert (
            result["metadata"]["output_tokens"] is None
            and result["metadata"]["seed_supported"] is None
        )
        httpd.digest = "b" * 64
        with pytest.raises(AdapterError, match="MODEL_CHANGED"):
            model.check(2)


def test_failure_categories_and_cancel():
    with server() as (httpd, url):
        with pytest.raises(AdapterError, match="MODEL_NOT_INSTALLED"):
            OllamaModelAdapter(url, "missing").check(2)
        model = OllamaModelAdapter(url, "test:v1")
        for status, payload, code in [
            (500, {"error": "secret foo"}, "PROVIDER_ERROR"),
            (200, {"done": True}, "INVALID_RESPONSE"),
        ]:
            httpd.status, httpd.payload = status, payload
            with pytest.raises(AdapterError) as error:
                model.generate("hello", options={}, timeout=2, cancelled=lambda: False)
            assert error.value.code == code and "secret" not in str(error.value)
        httpd.delay = True
        with pytest.raises(AdapterError, match="CANCELLED"):
            model.generate(
                "hello", options={}, timeout=2, cancelled=httpd.in_request.is_set
            )
        with pytest.raises(AdapterError, match="TIMEOUT"):
            model.generate("hello", options={}, timeout=0.1, cancelled=lambda: False)
    with pytest.raises(AdapterError, match="CONNECTION_FAILED"):
        model.check(5)
