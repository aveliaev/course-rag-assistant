"""Общий локальный HTTP-транспорт. Авторизация и ограничения до разбора тела."""

import hmac
import json
from http.server import BaseHTTPRequestHandler

import psycopg

MAX_BODY = 16_384


def handler_for(gateway, token):
    """Создаёт класс обработчика для заданного шлюза и локального bearer-токена."""
    expected = ("Bearer " + token).encode()

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            """Ограничивает время ожидания данных от клиента на открытом соединении."""
            self.request.settimeout(3)
            super().setup()

        def log_message(self, *_):
            """Отключает стандартный журнал HTTP-запросов с пользовательскими данными."""
            pass

        def send_json(self, status, value):
            """Отправляет UTF-8 JSON с явной длиной и запретом кэширования ответа."""
            body = json.dumps(value, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            """Проверяет токен, размер и тип тела перед вызовом шлюза. Сбои базы и тайм-ауты
            возвращает как HTTP 503.
            """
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
