"""Общий локальный HTTP-транспорт. Авторизация и ограничения до разбора тела."""

import hmac
import json
from http.server import BaseHTTPRequestHandler

import psycopg

MAX_BODY = 16_384


def handler_for(gateway, token):
    expected = ("Bearer " + token).encode()

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(3)
            super().setup()

        def log_message(self, *_):
            pass

        def send_json(self, status, value):
            body = json.dumps(value, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            auth = self.headers.get("Authorization", "").encode()
            if not hmac.compare_digest(auth, expected):
                self.send_json(401, {"code": "unauthorized"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if not 0 < length <= MAX_BODY:
                self.send_json(422, {"code": "invalid_body_size"})
                return
            if self.headers.get_content_type() != "application/json":
                self.send_json(422, {"code": "invalid_content_type"})
                return
            try:
                status, value = gateway.post(self.path, self.rfile.read(length))
            except psycopg.Error:
                status, value = 503, {"code": "sandbox_unavailable"}
            except TimeoutError:
                status, value = 503, {"code": "request_timeout"}
            self.send_json(status, value)

    return Handler
